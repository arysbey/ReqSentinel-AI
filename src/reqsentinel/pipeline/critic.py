"""Semantic verification of candidate findings whose citations were already found in the source.

Anchor verification (verify.py) proves that the cited text exists. It does not prove that the text means
what the candidate claims. This module adds:
1. a deterministic arithmetic guard — a contradiction whose only numbers form a worked example that agrees
   with the stated rate is refuted by code (CONTRADICTED_BY_SOURCE, method "arithmetic");
2. an independent LLM critic, in batches, that sees the whole document, the cited places, places that may
   resolve the claim (lexical retrieval) and facts checked by code, and must try to refute each candidate.
   Its counter-evidence is anchor-verified like any other citation. It can disagree with the primary review.

Mapping of verdicts (see docs/ARCHITECTURE.md):
SUPPORTED → published in the critic's category; CONTRADICTED_BY_SOURCE with verified counter-evidence →
rejected; CONTRADICTED_BY_SOURCE without verified counter-evidence → a question (the dispute is unresolved);
INSUFFICIENT_EVIDENCE → rejected; REQUIRES_CLARIFICATION → question; DUPLICATE → folded into its target only if the
target is published (following a chain of duplicate claims), shares a verified block with it, and the claim survives
reconciliation; the duplicate's verified quotations and requirement ids are carried over to the target (`merged`);
no verdict, a duplicate claim the code cannot confirm even after reconciliation, or no impact assessment →
NOT_CHECKED (published, never critical). Counter-evidence refutes only when it lies outside the candidate's own spans.

Consistency (Stage E): candidates that cite the same places or use similar words are grouped by code and judged in one
batch with a shared `group` label. Related candidates that still got opposite verdicts in different batches, and
duplicate claims the code could not confirm, get ONE bounded reconciliation call. A disagreement that stays unsettled
(the call failed or did not fit) is never published as a confirmed defect: the accepted side becomes a question.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from ..analysis.graph import BlockIndex
from ..analysis.rules import Relation, quote_values, stems
from ..errors import BudgetExceeded, LLMError, LLMQuotaError, LLMUnavailable, ReqSentinelError
from ..llm.base import StructuredClient
from ..models import (
    Category,
    Document,
    Evidence,
    Finding,
    FindingType,
    Impact,
    Materiality,
    Origin,
    OwnerQuestion,
    Requirement,
    RunMode,
    SemanticCheck,
    SemanticVerdict,
    SourceSpan,
)
from ..textnorm import shorten
from .narrowing import TWO_PLACES, flag_disputed, flag_unconfirmed, narrow, without_labels
from .prompts import CRITIC_SYSTEM, _inert, critic_prompt, inert_line, reconcile_prompt
from .verify import KIND_RU, PAIR_TYPES, absorb, kind_of, same_kind, verify_evidence
from .wire import CriticVerdict, Disposition, WireCritique, WireMateriality

CRITIC_BATCH = 12
RECONCILE_LIMIT = 16  # candidates in the single reconciliation call; the rest is settled conservatively and disclosed
GROUP_SHARED_SIMILARITY = 0.2  # word similarity enough to relate two candidates that cite a common block
GROUP_TEXT_SIMILARITY = 0.5  # word similarity that relates two candidates without a common block
NO_IMPACT_NOTE = "Семантический вердикт не установлен: критик не оценил влияние, серьёзность не определена, нужен просмотр человеком."
UNCONFIRMED_DUPLICATE_NOTE = ("Критик назвал кандидата дубликатом другого замечания, но программа это не подтвердила (то замечание "
                              "не опубликовано или относится к другим местам документа), а сверка не дала собственного вердикта: "
                              "дубликат не принят, замечание опубликовано без семантического подтверждения.")
STOP_ERRORS = (LLMQuotaError, LLMUnavailable, BudgetExceeded)
_ACCEPTED = (SemanticVerdict.SUPPORTED, SemanticVerdict.REQUIRES_CLARIFICATION)
_REFUTED = (SemanticVerdict.INSUFFICIENT_EVIDENCE, SemanticVerdict.CONTRADICTED_BY_SOURCE)


@dataclass
class CriticOutcome:
    total: int = 0
    checked: int = 0
    calls: int = 0
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    failed_batches: int = 0  # batches that got no usable answer (blocked, schema failure, HTTP 400/413...) but did not stop the run
    merged: int = 0
    reconcile_candidates: int = 0
    unresolved: int = 0
    error: ReqSentinelError | None = None


# A claim about dates, deadlines, statuses, units, currencies or periods is not settled by arithmetic on a worked example.
_NON_NUMERIC_CONFLICT = ("дат", "срок", "статус", "единиц", "валют", "период", "date", "deadline", "status", "unit",
                         "currency", "period")
_NUMBER = re.compile(r"\d+(?:[  ]\d{3})*(?:[.,]\d+)?")


def _claim_numbers(text: str) -> set[Decimal]:
    values: set[Decimal] = set()
    for match in _NUMBER.finditer(text):
        try:
            values.add(Decimal(re.sub(r"[  ]", "", match.group(0)).replace(",", ".")))
        except InvalidOperation:
            continue
    return values


def _claim_is_numeric(finding: Finding, relation: Relation) -> bool:
    """Rule-sourced arithmetic findings qualify; a model claim qualifies only if it is about the example's own numbers
    and names no non-numeric conflict (dates, deadlines, statuses, units, currencies, periods)."""
    if (finding.rule_id or "").startswith("arith."):
        return True
    claim = f"{finding.title} {finding.explanation}"
    if any(marker in claim.lower() for marker in _NON_NUMERIC_CONFLICT):
        return False
    return bool(_claim_numbers(claim) & set(relation.values))


def arithmetic_guard(finding: Finding, relations: list[Relation]) -> Relation | None:
    """A consistent worked example refutes a claimed contradiction that rests only on its numbers.

    Anything else is passed to the critic as context (`checked_by_code` in the candidate) and not decided by code.
    """
    if finding.type not in PAIR_TYPES:
        return None
    blocks = {span.block_id for span in finding.verified_spans}
    values = set().union(*(quote_values(span.quote) for span in finding.verified_spans)) if finding.verified_spans else set()
    for relation in relations:
        if (relation.consistent and blocks and blocks <= set(relation.block_ids) and values and values <= set(relation.values)
                and _claim_is_numeric(finding, relation)):
            return relation
    return None


def _outside_own_spans(document: Document, counter: SourceSpan, own: list[SourceSpan]) -> bool:
    """Counter-evidence counts only if it is a different place than the cited ones (other block or other offsets)."""
    block = document.block(counter.block_id)
    for span in own:
        if span.block_id != counter.block_id:
            continue
        if block is None:
            return False
        first, second = block.text.find(span.quote), block.text.find(counter.quote)
        if first < 0 or second < 0:
            if span.quote == counter.quote:
                return False
            continue
        if first < second + len(counter.quote) and second < first + len(span.quote):
            return False
    return True


# --------------------------------------------------------------------------- grouping of related candidates


PLACE_GAP = 2  # blocks of one section at most this far apart count as neighbouring places


def place_index(document: Document) -> dict[str, tuple[int, str | None]]:
    return {block.id: (number, block.section_id) for number, block in enumerate(document.blocks)}


def near_places(a: Finding, b: Finding, places: dict[str, tuple[int, str | None]], any_distance: bool = False) -> bool:
    """Code's side of a duplicate decision; the model decides whether the two items state the same problem.

    Always allowed: a common verified block or a common requirement. Never allowed: both items are tied to requirements
    and share none of them (and no block) — they are about different obligations of the document, and one model claim
    must not remove either. Otherwise (at least one item is about the set, a table or a checklist rather than a
    requirement): a neighbouring place of the same section, or — with `any_distance`, for the dedicated repeat check —
    any place."""
    first, second = _blocks(a), _blocks(b)
    if first & second or set(a.requirement_ids) & set(b.requirement_ids):
        return True
    if a.requirement_ids and b.requirement_ids:
        return False
    if any_distance:
        return True
    return any(x in places and y in places and places[x][1] == places[y][1] and abs(places[x][0] - places[y][0]) <= PLACE_GAP
               for x in first for y in second)


def _blocks(finding: Finding) -> set[str]:
    return {span.block_id for span in finding.verified_spans}


def candidate_links(findings: list[Finding]) -> dict[tuple[int, int], float]:
    """Pairs of candidates that may state the same problem, with a link strength (deterministic, no model).

    Related = they cite a common verified block and their words overlap (or they share most of their blocks), or their
    words overlap strongly without a common block. Used only to decide which candidates the critic sees side by side
    and which opposite verdicts need reconciliation — never to publish or reject anything by itself.
    """
    terms = [Counter(stems(f"{finding.title} {finding.explanation}")) for finding in findings]
    frequency = Counter(term for counter in terms for term in counter)
    total = max(len(findings), 1)
    idf = {term: math.log(1 + total / count) for term, count in frequency.items()}
    vectors = [{term: count * idf[term] for term, count in counter.items()} for counter in terms]
    norms = [math.sqrt(sum(value * value for value in vector.values())) or 1.0 for vector in vectors]
    blocks = [_blocks(finding) for finding in findings]
    links: dict[tuple[int, int], float] = {}
    for first in range(len(findings)):
        for second in range(first + 1, len(findings)):
            a, b = vectors[first], vectors[second]
            cosine = sum(value * b[term] for term, value in a.items() if term in b) / (norms[first] * norms[second])
            shared = blocks[first] & blocks[second]
            overlap = len(shared) / len(blocks[first] | blocks[second]) if shared else 0.0
            if (shared and (cosine >= GROUP_SHARED_SIMILARITY or overlap >= 0.5)) or cosine >= GROUP_TEXT_SIMILARITY:
                links[(first, second)] = round(cosine + overlap, 4)
    return links


def group_candidates(findings: list[Finding], cap: int = CRITIC_BATCH) -> list[list[Finding]]:
    """Single-link groups over the strongest links first, never larger than one critic batch."""
    parent = list(range(len(findings)))
    size = [1] * len(findings)

    def root(item: int) -> int:
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    for (first, second), _ in sorted(candidate_links(findings).items(), key=lambda entry: (-entry[1], entry[0])):
        a, b = root(first), root(second)
        if a != b and size[a] + size[b] <= cap:
            parent[b] = a
            size[a] += size[b]
    groups: dict[int, list[Finding]] = {}
    for index, finding in enumerate(findings):
        groups.setdefault(root(index), []).append(finding)
    return list(groups.values())


def pack_batches(groups: list[list[Finding]], cap: int = CRITIC_BATCH) -> list[list[Finding]]:
    """First-fit decreasing: a group is never split across batches."""
    batches: list[list[Finding]] = []
    for group in sorted(groups, key=lambda members: -len(members)):  # stable: equal sizes keep document order
        target = next((batch for batch in batches if len(batch) + len(group) <= cap), None)
        if target is None:
            batches.append(list(group))
        else:
            target.extend(group)
    return batches


def _render(finding: Finding, requirements: dict[str, Requirement], index: BlockIndex, relations: list[Relation],
            group: str | None = None, extra: list[str] | None = None) -> str:
    label = f' group="{group}"' if group else ""
    lines = [f'<candidate id="{finding.candidate_id}"{label} scope="{finding.scope}" type="{finding.type}" '
             f'criterion="{finding.criterion}" source="{finding.found_by or finding.rule_id or "review"}">',
             f"title: {_inert(finding.title)}", f"claim: {_inert(' '.join(finding.explanation.split()))}"]
    if finding.impact:
        lines.append(f"consequence: {_inert(shorten(' '.join(finding.impact.split()), 240))}")
    if finding.suggestion:
        lines.append(f"proposal: {_inert(shorten(' '.join(finding.suggestion.split()), 200))}")
    if finding.owner_question is not None:
        lines.append(f"owner_question: {_inert(shorten(' '.join(finding.owner_question.question.split()), 200))}")
    lines += extra or []
    for req_id in finding.requirement_ids[:6]:
        requirement = requirements.get(req_id)
        if requirement:
            label = f" ({inert_line(requirement.original_id)})" if requirement.original_id else ""
            lines.append(f"requirement: {req_id}{label} — {_inert(shorten(requirement.statement, 160))}")
    lines.append("evidence:")
    lines += [f"  - [{span.block_id}] «{_inert(shorten(span.quote, 300))}»" for span in finding.verified_spans]
    if finding.inspected_scope:
        lines.append(f"inspected_scope: {_inert(finding.inspected_scope)}")
    cited = {span.block_id for span in finding.verified_spans}
    related = index.search(f"{finding.title} {finding.explanation}", exclude=cited, limit=3)
    if related:
        lines.append("possibly_related: " + "; ".join(f"[{block.id}] «{_inert(shorten(block.text, 110))}»" for block, _ in related))
    for relation in relations:
        if cited & set(relation.block_ids):
            lines.append(f"checked_by_code: {_inert(relation.text)}")
    lines.append("</candidate>")
    return "\n".join(lines)


NARROWED_NOTE = ("Формулировка сокращена по итогам проверки критика: опровергнутая или не доказанная часть исходного "
                 "утверждения убрана (что именно — в строке семантической проверки; исходная формулировка сохранена в "
                 "JSON-результате, поле original_wording).")
RULE_KEPT_NOTE = ("Замечание составлено детерминированным правилом по тексту документа. Критик счёл его недоказанным, но не "
                  "привёл текста из другого места документа, который бы его опровергал, поэтому оно не отклонено, а "
                  "передано владельцу документа как вопрос.")
# Stage 5О: the only claim shown by its own quotations is a conflict — two statements the pipeline already requires
# at two places. Every other type the model may choose (terminology, redundancy, design constraint, formatting, …) and
# every heuristic rule candidate has to show what depends on it, like a claim of absence: a type label is not evidence.
DIRECT_TYPES = (FindingType.CONTRADICTION, FindingType.INCONSISTENCY)
MATERIALITY_MISSING_NOTE = ("Критик принял замечание, но не привёл записи существенности (обязательство, область, последствие, "
                            "зависящее место) ни в основном ответе, ни в дозапросе. Без неё замечание не считается "
                            "подтверждённым: оно опубликовано как непроверенный кандидат для просмотра человеком.")
REBUILT_QUESTION_NOTE = ("Критик признал вопрос существенным, но не сформулировал его текст: вопрос владельцу составлен программой "
                         "из записи критика (обязательство, последствие, прочтения); формулировку стоит проверить человеку.")
RULE_QUESTION_NOTE = ("Вопрос владельцу составлен программой из замечания правила: критик не подтвердил и не опроверг его "
                      "цитатой документа.")


def rebuilt_question(finding: Finding, record: Materiality | None) -> OwnerQuestion:
    """Stage 5Т: a structured owner question built only from what is already established — the finding's own title and,
    when there is a materiality record, the critic's readings and consequence. No decision is proposed on the owner's
    behalf: the options are the readings the critic itself listed."""
    subject = finding.title.strip().rstrip(".?!")
    options = [text.strip() for text in (record.interpretations if record is not None else []) if text.strip()][:3]
    if len(options) >= 2:
        question = f"Какое прочтение верно и должно быть записано в документе: {subject}?"
    else:
        options = []
        question = f"Какое решение должен принять владелец документа: {subject}?"
    why = (record.consequence if record is not None and record.consequence else finding.impact or finding.explanation)
    return OwnerQuestion(question=question, why_it_matters=(why or "").strip() or None, options=options)


NO_QUESTION_NOTE = ("Критик назвал это вопросом владельцу, но самого вопроса не сформулировал: опубликовано как необязательное "
                    "улучшение.")
NOT_MATERIAL_NOTE = ("Существенность не показана ({reason}). То, что детали в документе нет или формулировку можно уточнить, "
                     "само по себе не дефект требований: замечание опубликовано как необязательное улучшение.")
OPTIONAL_NOTE = "По решению критика это необязательное улучшение: реализация и проверка заявленных обязательств от него не зависят."
WITHDRAWN_NOTE = {
    Disposition.VALID_DESIGN_DECISION: "Критик установил, что это намеренное и допустимое решение документа:",
    Disposition.REFUTED: "Проверка существенности: утверждение опровергнуто документом:",
    Disposition.INSUFFICIENT_EVIDENCE: "Проверка существенности: цитаты не показывают нарушенного обязательства:",
}


def settle_materiality(document: Document, finding: Finding, wire: WireMateriality, reasoning: str) -> None:
    """Stage 5Н: apply the critic's materiality record to a candidate its verdict accepted. Code keeps only what it can
    check: the dependent place has to be a quotation of the document, and a claim of absence or vagueness is a defect
    (or a material question) only when the record names the obligation, is in scope, states a concrete consequence and
    shows it — by the place of the document that depends on the missing decision, or by two readings that diverge.
    Anything less is an optional improvement, not a question: an unnecessary question is noise too."""
    depends = [verify_evidence(document, item) for item in wire.depends_on]
    readings = list(dict.fromkeys(" ".join(item.split()) for item in wire.interpretations if len(item.split()) >= 2))
    record = Materiality(obligation=" ".join(wire.obligation.split()), in_scope=wire.in_scope,
                         consequence=" ".join(wire.consequence.split()), depends_on=[item for item in depends if item.verified],
                         interpretations=readings, blocking=wire.blocking, disposition=wire.disposition.value)
    finding.materiality = record
    if wire.disposition in WITHDRAWN_NOTE:
        if finding.origin is Origin.RULE:  # a rule matched the text: only a quotation removes it (stage 5М)
            finding.category = Category.QUESTION
            record.reason = "критик считает замечание правила несущественным, но контрдоказательства не привёл"
            return
        finding.semantic = SemanticCheck(verdict=SemanticVerdict.INSUFFICIENT_EVIDENCE, method="llm_critic",
                                         reasoning=f"{WITHDRAWN_NOTE[wire.disposition]} {reasoning}",
                                         counter_evidence=finding.semantic.counter_evidence if finding.semantic else [])
        return
    if wire.disposition is Disposition.OPTIONAL_IMPROVEMENT:
        _as_improvement(finding, OPTIONAL_NOTE)
        return
    direct = finding.type in DIRECT_TYPES
    missing: list[str] = []
    if len(record.obligation) < 8:
        missing.append("не названо обязательство, которого касается замечание")
    if not record.in_scope:
        missing.append("вопрос лежит вне заявленной области документа")
    if len(record.consequence) < 15:
        missing.append("не названо конкретное последствие")
    if not direct and not record.depends_on and len(record.interpretations) < 2:
        missing.append("последствие не показано ни цитатой места, которое зависит от решения, ни двумя расходящимися прочтениями")
    record.established, record.reason = not missing, "; ".join(missing) or None
    if missing:
        _as_improvement(finding, NOT_MATERIAL_NOTE.format(reason=record.reason))
    elif wire.disposition is Disposition.MATERIAL_QUESTION:
        if finding.owner_question is None or len(finding.owner_question.question.strip()) < 10:
            # stage 5Т: the record is established — the critic named the obligation, the consequence and what depends on
            # the decision — so the matter IS an owner question. A missing question text is a gap of the answer's form,
            # not a reason to call an undefined mandatory behaviour an optional improvement (the official report of 5Р
            # lost two such gaps this way). The question is rebuilt from the critic's own record, nothing is invented.
            finding.owner_question = rebuilt_question(finding, record)
            finding.verification_notes.append(REBUILT_QUESTION_NOTE)
        finding.category = Category.QUESTION
    # a confirmed defect keeps the category its verdict set: the record never upgrades a recommendation to a defect


def _as_improvement(finding: Finding, note: str) -> None:
    """Stage 5О: an optional improvement states no requirement failure and asks the owner nothing — the fields that would
    say otherwise leave with the category (the question is kept in the notes for the audit trail)."""
    finding.category = Category.RECOMMENDATION
    if finding.materiality is not None:
        finding.materiality.blocking = False
    if finding.owner_question is not None:
        finding.verification_notes.append(f"Вопрос владельцу снят вместе с категорией: «{finding.owner_question.question}».")
        finding.owner_question = None
    finding.verification_notes.append(note)


RETYPED_NOTE = ("Тип замечания изменён на «неоднозначность»: критик не подтвердил, что требования несовместимы, и "
                "сократил формулировку; остаётся вопрос о том, как эти требования сочетаются.")
REFUSED_NOTE = ("Критик счёл часть утверждения опровергнутой или не доказанной, но его переформулировку программа не "
                "приняла ({reason}) и не нашла в формулировке дословно названной убранной части, поэтому не может ни "
                "вырезать её, ни пометить дословно: опубликована исходная формулировка целиком, включая оспоренную "
                "часть. Поэтому замечание целиком помечено как не подтверждённое: подтверждённым дефектом оно не "
                "считается и критичным быть не может; что именно оспорил критик, сказано в строке семантической "
                "проверки.")


def _not_checked(finding: Finding, note: str) -> None:
    finding.semantic = SemanticCheck(verdict=SemanticVerdict.NOT_CHECKED, method="not_run", reasoning=note)


_ACCEPTED_RU = {CriticVerdict.SUPPORTED: "подтвердил замечание", CriticVerdict.REQUIRES_CLARIFICATION: "счёл нужным уточнение"}


RESIDUAL_NOTE = ("Критик не нашёл в документе подтверждения замечанию, но и прямого ответа документ не даёт: вывод "
                 "критика опирается на толкование, а не на текст, поэтому решение остаётся за владельцем.")


def _owner_question(finding: Finding, verdict) -> None:
    if verdict.owner_question is not None:
        finding.owner_question = OwnerQuestion(
            question=verdict.owner_question.question.strip(),
            options=[option.strip() for option in verdict.owner_question.options if option.strip()],
            acceptance_scenario=(verdict.owner_question.acceptance_scenario or "").strip() or None,
            why_it_matters=finding.impact)


def _ungraded(finding: Finding, verdict: CriticVerdict, reasoning: str) -> None:
    """Accepted by the critic without the impact assessment: no severity can be computed, so it stays unverified, keeping
    the critic's own words for the reader and for the reconciliation step."""
    _not_checked(finding, f"{NO_IMPACT_NOTE} Критик {_ACCEPTED_RU[verdict]}: {reasoning}")


def _is_ungraded(finding: Finding) -> bool:
    return (finding.semantic is not None and finding.semantic.verdict is SemanticVerdict.NOT_CHECKED
            and (finding.semantic.reasoning or "").startswith(NO_IMPACT_NOTE))


def critique(client: StructuredClient, document: Document, requirements: list[Requirement], candidates: list[Finding],
             established: list[Finding], relations: list[Relation], stop_before: bool = False) -> CriticOutcome:
    outcome = CriticOutcome()
    by_req = {requirement.id: requirement for requirement in requirements}
    pending: list[Finding] = []
    for finding in candidates:
        relation = arithmetic_guard(finding, relations)
        if relation is not None:
            finding.semantic = SemanticCheck(
                verdict=SemanticVerdict.CONTRADICTED_BY_SOURCE, method="arithmetic", reasoning=relation.text,
                counter_evidence=[item for item in finding.evidence if item.verified])
            continue
        pending.append(finding)
    outcome.total = len(pending)
    for number, finding in enumerate(pending, start=1):
        finding.candidate_id = f"C{number:02d}"
    if stop_before:
        for finding in pending:
            _not_checked(finding, "Семантическая проверка не выполнялась: обращения к модели остановлены раньше.")
        return outcome
    index = BlockIndex.build(document)
    established_lines = [
        f'<established id="{finding.candidate_id}">{_inert(finding.title)}; места: '
        f'{", ".join(span.block_id for span in finding.verified_spans)}</established>' for finding in established]
    groups = group_candidates(pending)
    labels = {finding.candidate_id: f"G{number:02d}"
              for number, group in enumerate([group for group in groups if len(group) > 1], start=1) for finding in group}
    batches = pack_batches(groups)
    batch_of: dict[str, int] = {}
    omitted: list[Finding] = []
    for number, batch in enumerate(batches, start=1):
        for finding in batch:
            batch_of[finding.candidate_id] = number
        lines = [_render(finding, by_req, index, relations, labels.get(finding.candidate_id)) for finding in batch]
        if established_lines:
            lines.append("Already established by deterministic checks (for DUPLICATE detection only; do not judge them):")
            lines += established_lines
        try:
            wire = client.call(f"critic_{number:02d}", CRITIC_SYSTEM, critic_prompt(document, requirements, lines), WireCritique)
            outcome.calls += 1
        except STOP_ERRORS as exc:
            outcome.error = exc
            for rest in batches[number - 1:]:
                for finding in rest:
                    if finding.semantic is None:
                        _not_checked(finding, f"Семантическая проверка не выполнена: {exc.code}.")
            break
        except LLMError as exc:  # blocked prompt, SAFETY/RECITATION, HTTP 400/413, schema failure after repair: this batch only
            outcome.failed_batches += 1
            outcome.problems.append(f"Семантическая проверка группы {number} не выполнена: {exc.message}")
            for finding in batch:
                _not_checked(finding, "Ответ критика по этой группе не получен или не прошёл проверку схемы.")
            continue
        _apply(document, batch, wire, strict=requires_record(client), final=False)
        for finding in batch:
            if finding.semantic is None:
                _not_checked(finding, "Критик не вернул вердикт по этому кандидату.")
                omitted.append(finding)
    if omitted and outcome.error is None:
        _ask_omitted(client, document, requirements, by_req, index, relations, established_lines, omitted, outcome)
    if len(groups) < len(pending):
        outcome.notes.append(f"Похожие кандидаты (общие места и слова) сгруппированы программой: групп из двух и более — "
                             f"{sum(len(group) > 1 for group in groups)}; каждая группа проверялась критиком в одном пакете.")
    places = place_index(document)
    _reconcile(client, document, requirements, pending, established, relations, index, batch_of, outcome, places)
    _resolve_duplicates(pending, established, outcome, final=True, places=places)
    outcome.checked = sum(finding.semantic is not None and finding.semantic.verdict is not SemanticVerdict.NOT_CHECKED
                          for finding in pending)
    return outcome


MISSING_BATCH = 12  # candidates per follow-up request for verdicts the first answer left out


def _ask_omitted(client: StructuredClient, document: Document, requirements: list[Requirement], by_req, index,
                 relations, established_lines: list[str], omitted: list[Finding], outcome: CriticOutcome) -> None:
    """Stage 5Ж: candidates a schema-valid critic answer left without a verdict are asked for once more, on their own
    (bounded: MISSING_BATCH per request, one attempt each). Still without a verdict they stay NOT_CHECKED, and the pass
    notes say how many were recovered — an omission is never read as a check."""
    recovered = 0
    chunks = [omitted[start:start + MISSING_BATCH] for start in range(0, len(omitted), MISSING_BATCH)]
    for number, chunk in enumerate(chunks, start=1):
        stage = "critic_missing" if len(chunks) == 1 else f"critic_missing_{number:02d}"
        lines = [_render(finding, by_req, index, relations, None) for finding in chunk]
        if established_lines:
            lines.append("Already established by deterministic checks (for DUPLICATE detection only; do not judge them):")
            lines += established_lines
        saved = {id(finding): finding.semantic for finding in chunk}
        try:
            wire = client.call(stage, CRITIC_SYSTEM, critic_prompt(document, requirements, lines), WireCritique)
            outcome.calls += 1
        except STOP_ERRORS as exc:
            outcome.error = exc
            outcome.problems.append(f"Дозапрос вердиктов критика не выполнен: {exc.code}.")
            break
        except LLMError as exc:  # the earlier NOT_CHECKED stands; the follow-up failure is disclosed
            outcome.problems.append(f"Дозапрос вердиктов критика (группа {number}) не выполнен: {exc.message}")
            continue
        for finding in chunk:
            finding.semantic = None
        _apply(document, chunk, wire, strict=requires_record(client), final=True)
        for finding in chunk:
            if finding.semantic is None:
                finding.semantic = saved[id(finding)]
                finding.semantic.reasoning = "Критик не вернул вердикт ни в основном ответе, ни в дозапросе."
            else:
                recovered += 1
    outcome.notes.append(f"Кандидатов без вердикта в основном ответе критика: {len(omitted)}; дозапрос дал вердикт по "
                         f"{recovered}, остальные остались непроверенными.")


def _published_target(finding: Finding) -> bool:
    return finding.semantic is not None and finding.semantic.verdict in _ACCEPTED


def _duplicate_target(finding: Finding, targets: dict[str, Finding], established: list[Finding],
                      places: dict[str, tuple[int, str | None]] | None = None) -> Finding | None:
    """The published item a claimed duplicate folds into: follows a chain of duplicate claims (no cycles); the end of the
    chain must be published (an established rule finding, SUPPORTED / REQUIRES_CLARIFICATION, or accepted by the critic
    without an impact assessment — published unverified) and share a verified block with the candidate. None when the
    claim cannot be confirmed by code. With `places`, a common requirement, or a neighbouring place of the same section
    when the two are not about different requirements, is enough (see near_places)."""
    seen = {finding.candidate_id}
    target = targets.get((finding.semantic.duplicate_of or "").strip())
    while (target is not None and target.candidate_id not in seen and target.semantic is not None
           and target.semantic.verdict is SemanticVerdict.DUPLICATE):
        seen.add(target.candidate_id)
        target = targets.get((target.semantic.duplicate_of or "").strip())
    if target is None or target.candidate_id in seen:
        return None
    if not (_blocks(target) & _blocks(finding) or (places is not None and near_places(target, finding, places))):
        return None
    if not (any(target is item for item in established) or _published_target(target) or _is_ungraded(target)):
        return None
    return target


def _resolve_duplicates(pending: list[Finding], established: list[Finding], outcome: CriticOutcome,
                        final: bool, places: dict[str, tuple[int, str | None]] | None = None) -> list[Finding]:
    """Duplicate claims are decided only after every batch (and the reconciliation) has been judged.

    final=False: returns the claims the code cannot confirm, so that they are reconciled; nothing is changed.
    final=True: confirmed claims are folded into their target (evidence and requirement ids carried over, `merged`);
    a claim still unconfirmed is published as NOT_CHECKED — a candidate is never discarded on the critic's word alone.
    """
    claimed = [finding for finding in pending
               if finding.semantic is not None and finding.semantic.verdict is SemanticVerdict.DUPLICATE]
    targets = {finding.candidate_id: finding for finding in [*pending, *established] if finding.candidate_id}
    resolved = {finding.candidate_id: _duplicate_target(finding, targets, established, places) for finding in claimed}
    unconfirmed = [finding for finding in claimed if resolved[finding.candidate_id] is None]
    if not final:
        return unconfirmed
    apart: dict[tuple[str, str], Finding] = {}
    for finding in claimed:
        target = resolved[finding.candidate_id]
        if target is None:
            _not_checked(finding, UNCONFIRMED_DUPLICATE_NOTE)
            continue
        if not same_kind(finding, target):
            _keep_apart(finding, target, apart, outcome)
            continue
        finding.semantic.duplicate_of = target.candidate_id
        absorb(target, finding, f"критик: то же замечание ({_inert(shorten(finding.semantic.reasoning or '', 200))})")
        outcome.merged += 1
    return unconfirmed


KEPT_APART_NOTE = ("Критик счёл это замечание повтором замечания «{title}», но это дефекты разного вида ({own} и {other}): "
                   "исправление одного не устраняет другой. Замечание опубликовано отдельно и связано с тем замечанием.")


def _keep_apart(finding: Finding, target: Finding, apart: dict[tuple[str, str], Finding], outcome: CriticOutcome) -> None:
    """Stage 5Р: a claimed repeat of a different kind of defect is not folded into its target (on the prospective document
    of stage 5П an unmeasurable requirement disappeared inside «no acceptance criterion», and the labelled defect was
    lost). The critic did not refute the claim — it called it part of an accepted item — so the claim is published on
    its own, linked to that item. Claims of one kind about the same item are still one finding. An editorial claim, or a
    claim whose target is itself only an improvement, is published as an improvement."""
    own = kind_of(finding.type)
    first = apart.get((target.candidate_id, own))
    if first is not None:
        finding.semantic.duplicate_of = first.candidate_id
        absorb(first, finding, "критик: то же замечание (тот же вид дефекта о том же месте)")
        outcome.merged += 1
        return
    apart[(target.candidate_id, own)] = finding
    note = KEPT_APART_NOTE.format(title=shorten(target.title, 90), own=KIND_RU[own], other=KIND_RU[kind_of(target.type)])
    finding.semantic = SemanticCheck(verdict=SemanticVerdict.SUPPORTED, method="llm_critic",
                                     reasoning=f"{finding.semantic.reasoning or ''} {note}".strip())
    finding.verification_notes.append(note)
    if own == "form" or target.category is not Category.DEFECT:
        finding.category = Category.RECOMMENDATION
        finding.owner_question = None
    else:
        finding.category = Category.DEFECT


def _conflict_sets(pending: list[Finding], batch_of: dict[str, int]) -> list[list[Finding]]:
    """Related candidates judged in different batches with opposite outcomes (one published, one refuted by the critic)."""
    links = candidate_links(pending)
    parent = {finding.candidate_id: finding.candidate_id for finding in pending}

    def root(item: str) -> str:
        while parent[item] != item:
            item = parent[item]
        return item

    involved: set[str] = set()
    for first, second in links:
        a, b = pending[first], pending[second]
        if a.semantic is None or b.semantic is None or batch_of.get(a.candidate_id) == batch_of.get(b.candidate_id):
            continue
        if a.semantic.method != "llm_critic" or b.semantic.method != "llm_critic":
            continue
        verdicts = {a.semantic.verdict, b.semantic.verdict}
        if verdicts & set(_ACCEPTED) and verdicts & set(_REFUTED):
            involved |= {a.candidate_id, b.candidate_id}
            parent[root(b.candidate_id)] = root(a.candidate_id)
    sets: dict[str, list[Finding]] = {}
    for finding in pending:
        if finding.candidate_id in involved:
            sets.setdefault(root(finding.candidate_id), []).append(finding)
    return list(sets.values())


def _leave_open(finding: Finding, others: list[Finding], why: str) -> None:
    """An unsettled disagreement is never a confirmed defect: the published side becomes a question for the owner."""
    if finding.semantic is None or finding.semantic.verdict not in _ACCEPTED:
        return
    names = ", ".join(f"«{shorten(other.title, 80)}»" for other in others if other is not finding)
    finding.semantic = SemanticCheck(
        verdict=SemanticVerdict.REQUIRES_CLARIFICATION, method="llm_critic", counter_evidence=finding.semantic.counter_evidence,
        reasoning=f"{finding.semantic.reasoning or ''} Похожий кандидат по тем же местам ({names}) получил у критика "
                  f"противоположный вердикт, а сверка {why}: замечание оставлено вопросом владельцу, а не подтверждённым "
                  "дефектом.".strip())
    finding.category = Category.QUESTION


def _reconcile(client: StructuredClient, document: Document, requirements: list[Requirement], pending: list[Finding],
               established: list[Finding], relations: list[Relation], index: BlockIndex, batch_of: dict[str, int],
               outcome: CriticOutcome, places: dict[str, tuple[int, str | None]] | None = None) -> None:
    if outcome.error is not None:
        return
    conflicts = _conflict_sets(pending, batch_of)
    unconfirmed = _resolve_duplicates(pending, established, outcome, final=False, places=places)
    by_id = {finding.candidate_id: finding for finding in pending}
    units: list[tuple[str, list[Finding]]] = [("conflict", members) for members in conflicts]
    for finding in unconfirmed:
        target = by_id.get((finding.semantic.duplicate_of or "").strip())
        units.append(("unconfirmed_duplicate", [finding, *([target] if target is not None and target is not finding else [])]))
    for finding in pending:  # accepted without impact: asked again together with the candidates called its duplicates
        if _is_ungraded(finding):
            claims = [other for other in pending if other is not finding and other.semantic is not None
                      and other.semantic.verdict is SemanticVerdict.DUPLICATE
                      and (other.semantic.duplicate_of or "").strip() == finding.candidate_id]
            units.append(("missing_impact", [finding, *claims]))
    if not units:
        return
    chosen: list[tuple[str, list[Finding]]] = []
    seen: set[str] = set()
    for reason, members in units:
        fresh = [member for member in members if member.candidate_id not in seen]
        if not fresh:
            continue
        if len(seen) + len(fresh) > RECONCILE_LIMIT:
            _settle_without_reconciliation(reason, members, "не уместилась в лимит одного запроса сверки")
            continue
        chosen.append((reason, fresh))
        seen |= {member.candidate_id for member in fresh}
    if not chosen:
        outcome.notes.append("Сверка расхождений критика не выполнялась: кандидаты не уместились в лимит запроса.")
        return
    reasons = {member.candidate_id: reason for reason, members in chosen for member in members}
    group_of = {member.candidate_id: f"K{number:02d}" for number, (_, members) in enumerate(chosen, start=1) for member in members}
    members = [member for _, group in chosen for member in group]
    lines = []
    for member in members:
        earlier = member.semantic
        extra = [f"why_listed: {reasons[member.candidate_id]}",
                 f"earlier_verdict: {earlier.verdict if earlier else 'none'}"
                 + (f" (duplicate_of {earlier.duplicate_of})" if earlier and earlier.duplicate_of else ""),
                 f"earlier_reasoning: {_inert(' '.join((earlier.reasoning or '').split()) if earlier else '')}"]
        lines.append(_render(member, {r.id: r for r in requirements}, index, relations, group_of[member.candidate_id], extra))
    outcome.reconcile_candidates = len(members)
    try:
        wire = client.call("critic_reconcile", CRITIC_SYSTEM, reconcile_prompt(document, requirements, lines), WireCritique)
        outcome.calls += 1
    except STOP_ERRORS as exc:
        outcome.error = exc
        for reason, group in chosen:
            _settle_without_reconciliation(reason, group, f"не выполнена ({exc.code})")
        outcome.unresolved += len(members)
        return
    except LLMError as exc:  # counted like a failed critic batch: the semantic check is not complete
        outcome.failed_batches += 1
        outcome.problems.append(f"Сверка расхождений критика не выполнена: {exc.message}")
        for reason, group in chosen:
            _settle_without_reconciliation(reason, group, "не выполнена (ответ не получен или не прошёл проверку схемы)")
        outcome.unresolved += len(members)
        return
    earlier = {member.candidate_id: member.semantic for member in members}
    for member in members:
        member.semantic = None
    _apply(document, members, wire, strict=requires_record(client), final=True)
    missing = [member for member in members if member.semantic is None]
    unanswered = {member.candidate_id for member in missing}
    for member in missing:  # no new verdict: the earlier one stands, but a disagreement is not settled by silence
        member.semantic = earlier[member.candidate_id]
    for reason, group in chosen:
        if reason == "conflict" and any(member.candidate_id in unanswered for member in group):
            _settle_without_reconciliation(reason, group, "не дала вердикта по всем похожим кандидатам")
    outcome.unresolved += len(missing)
    outcome.notes.append(
        f"Сверка расхождений критика: кандидатов {len(members)} (противоположные вердикты похожих кандидатов: "
        f"{sum(len(group) for reason, group in chosen if reason == 'conflict')}; неподтверждённые дубликаты: "
        f"{sum(reason == 'unconfirmed_duplicate' for reason, _ in chosen)}; принятые без оценки влияния: "
        f"{sum(reason == 'missing_impact' for reason, _ in chosen)}); без нового вердикта: {len(missing)}.")


def _settle_without_reconciliation(reason: str, members: list[Finding], why: str) -> None:
    if reason == "conflict":
        for member in members:
            _leave_open(member, members, why)
    # an unconfirmed duplicate keeps its DUPLICATE claim here and is published as NOT_CHECKED by the final resolution;
    # an item accepted without impact stays published unverified, and its duplicates still fold into it


def _flags(prior: Impact | None, given: Impact | None, union: bool) -> Impact | None:
    if not union or prior is None or given is None:
        return given if given is not None else prior
    return Impact(**{name: bool(getattr(prior, name) or getattr(given, name)) for name in Impact.model_fields})


def requires_record(client: StructuredClient) -> bool:
    """Stage 5О: a live answer (and a replay of one) has to carry the materiality record of every accepted candidate.
    Scripted answers of the offline provider (tests written before the protocol) are read as before."""
    return getattr(client.provider, "mode", None) is not RunMode.MOCK


def _apply(document: Document, batch: list[Finding], wire: WireCritique, strict: bool = False, final: bool = True) -> None:
    by_id = {finding.candidate_id: finding for finding in batch}
    for verdict in wire.verdicts:
        finding = by_id.get(verdict.candidate_id.strip())
        if finding is None or finding.semantic is not None:
            continue
        accepting = verdict.verdict in (CriticVerdict.SUPPORTED, CriticVerdict.REQUIRES_CLARIFICATION) or (
            verdict.verdict in (CriticVerdict.CONTRADICTED_BY_SOURCE, CriticVerdict.INSUFFICIENT_EVIDENCE)
            and bool(verdict.residual_ambiguity))
        if strict and accepting and verdict.materiality is None:
            # stage 5О: neither published as confirmed nor discarded. In the first answer the candidate is left without
            # a verdict, so the existing bounded follow-up asks for it once more; after that it stays unverified.
            if final:
                _not_checked(finding, MATERIALITY_MISSING_NOTE)
            continue
        counter: list[Evidence] = [verify_evidence(document, item) for item in verdict.counter_evidence]
        verified_counter = [item for item in counter if item.verified]
        # counter-evidence must be a different place than the candidate's own citations, or it refutes nothing
        own = finding.verified_spans
        foreign_counter = [item for item in verified_counter if item.span is not None and _outside_own_spans(document, item.span, own)]
        reasoning = " ".join(verdict.reasoning.split())
        given = Impact(**verdict.impact.model_dump()) if verdict.impact is not None else None
        # a rule's flags are established by code: the critic can add flags but never remove them
        merged = _flags(finding.impact_flags, given, union=finding.origin is Origin.RULE)
        if verdict.verdict is CriticVerdict.SUPPORTED:
            finding.semantic = SemanticCheck(verdict=SemanticVerdict.SUPPORTED, method="llm_critic", reasoning=reasoning,
                                             counter_evidence=verified_counter)
            finding.category = Category(verdict.category.value)
            finding.impact_flags = merged
            if merged is None:
                _ungraded(finding, verdict.verdict, reasoning)
        elif verdict.verdict in (CriticVerdict.CONTRADICTED_BY_SOURCE, CriticVerdict.INSUFFICIENT_EVIDENCE) \
                and verdict.residual_ambiguity:
            # not refuted by the text, only by the critic's inference: a material uncertainty is the owner's decision
            finding.semantic = SemanticCheck(
                verdict=SemanticVerdict.REQUIRES_CLARIFICATION, method="llm_critic", counter_evidence=verified_counter,
                reasoning=f"{RESIDUAL_NOTE} {reasoning}")
            finding.category = Category.QUESTION
            finding.impact_flags = merged
            _owner_question(finding, verdict)
            if merged is None:
                _ungraded(finding, CriticVerdict.REQUIRES_CLARIFICATION, finding.semantic.reasoning)
        elif verdict.verdict is CriticVerdict.CONTRADICTED_BY_SOURCE and foreign_counter:
            finding.semantic = SemanticCheck(verdict=SemanticVerdict.CONTRADICTED_BY_SOURCE, method="llm_critic",
                                             reasoning=reasoning, counter_evidence=foreign_counter)
        elif verdict.verdict in (CriticVerdict.CONTRADICTED_BY_SOURCE, CriticVerdict.REQUIRES_CLARIFICATION):
            note = ("" if verdict.verdict is CriticVerdict.REQUIRES_CLARIFICATION else
                    " Критик возразил, но не привёл подтверждённого текста из другого места — спор оставлен владельцу документа.")
            finding.semantic = SemanticCheck(verdict=SemanticVerdict.REQUIRES_CLARIFICATION, method="llm_critic",
                                             reasoning=reasoning + note, counter_evidence=verified_counter)
            finding.category = Category.QUESTION
            finding.impact_flags = merged
            _owner_question(finding, verdict)
            if merged is None:
                _ungraded(finding, CriticVerdict.REQUIRES_CLARIFICATION, finding.semantic.reasoning or reasoning)
        elif verdict.verdict is CriticVerdict.INSUFFICIENT_EVIDENCE and finding.origin is Origin.RULE and not foreign_counter:
            # stage 5М: a rule matched the text mechanically; an opinion without a quotation from another place of the
            # document does not remove it (the official run of 5К lost a rule's finding this way). It is not made
            # immune either: it is published as a question, and verified counter-evidence still rejects it.
            finding.semantic = SemanticCheck(verdict=SemanticVerdict.REQUIRES_CLARIFICATION, method="llm_critic",
                                             reasoning=f"{RULE_KEPT_NOTE} {reasoning}", counter_evidence=verified_counter)
            finding.category = Category.QUESTION
            finding.impact_flags = merged
            _owner_question(finding, verdict)
            if finding.owner_question is None:  # stage 5Т: a published question always says what has to be decided
                finding.owner_question = rebuilt_question(finding, None)
                finding.verification_notes.append(RULE_QUESTION_NOTE)
        elif verdict.verdict is CriticVerdict.INSUFFICIENT_EVIDENCE:
            finding.semantic = SemanticCheck(verdict=SemanticVerdict.INSUFFICIENT_EVIDENCE, method="llm_critic",
                                             reasoning=reasoning, counter_evidence=verified_counter)
        else:  # DUPLICATE: tentative until _resolve_duplicates has seen every batch
            finding.semantic = SemanticCheck(verdict=SemanticVerdict.DUPLICATE, method="llm_critic", reasoning=reasoning,
                                             duplicate_of=(verdict.duplicate_of or "").strip() or None)
        if verdict.materiality is not None and finding.semantic.verdict in _ACCEPTED_SEMANTIC:
            if finding.owner_question is None:  # the critic's question, when the candidate brought none of its own
                _owner_question(finding, verdict)
            settle_materiality(document, finding, verdict.materiality, reasoning)
        if verdict.restatement is not None and finding.semantic.verdict in KEPT:
            restatement = without_labels(verdict.restatement, set(by_id))
            refused = narrow(finding, restatement, "критик", NARROWED_NOTE)  # the reasoning is no source of facts (5З)
            if refused and not flag_unconfirmed(finding, restatement, refused):
                flag_disputed(finding)  # stage 5И: the disputed extent is unknown — the whole wording is unconfirmed
                finding.verification_notes.append(REFUSED_NOTE.format(reason=refused))
            # stage 5К: the type follows the claim that is left. A contradiction or inconsistency the critic turned into
            # a question, denying that the obligations conflict, and whose wording was narrowed accordingly, is no longer
            # a statement of conflict — it asks how two rules combine (the official run of 5И kept «противоречие» there)
            if refused is None and finding.type in TWO_PLACES and finding.category is Category.QUESTION \
                    and finding.semantic.verdict is SemanticVerdict.REQUIRES_CLARIFICATION \
                    and given is not None and not given.conflicting_obligations:
                finding.type = FindingType.AMBIGUITY
                finding.verification_notes.append(RETYPED_NOTE)


KEPT = (SemanticVerdict.SUPPORTED, SemanticVerdict.REQUIRES_CLARIFICATION, SemanticVerdict.NOT_CHECKED)
_ACCEPTED_SEMANTIC = (SemanticVerdict.SUPPORTED, SemanticVerdict.REQUIRES_CLARIFICATION)
