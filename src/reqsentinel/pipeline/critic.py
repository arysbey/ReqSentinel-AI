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
INSUFFICIENT_EVIDENCE → rejected; REQUIRES_CLARIFICATION → question; DUPLICATE → rejected as duplicate only if the
target is published, is not itself a duplicate and shares a verified block (decided after all batches);
no verdict, an unconfirmed duplicate claim or no impact assessment → NOT_CHECKED (published, never critical).
Counter-evidence refutes only when it lies outside the candidate's own cited spans.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from ..analysis.graph import BlockIndex
from ..analysis.rules import Relation, quote_values
from ..errors import BudgetExceeded, LLMError, LLMQuotaError, LLMUnavailable, ReqSentinelError
from ..llm.base import StructuredClient
from ..models import (
    Category,
    Document,
    Evidence,
    Finding,
    Impact,
    Origin,
    OwnerQuestion,
    Requirement,
    SemanticCheck,
    SemanticVerdict,
    SourceSpan,
)
from ..textnorm import shorten
from .prompts import CRITIC_SYSTEM, _inert, critic_prompt, inert_line
from .verify import PAIR_TYPES, verify_evidence
from .wire import CriticVerdict, WireCritique

CRITIC_BATCH = 12
NO_IMPACT_NOTE = "Семантический вердикт не установлен: критик не оценил влияние, серьёзность не определена, нужен просмотр человеком."
STOP_ERRORS = (LLMQuotaError, LLMUnavailable, BudgetExceeded)


@dataclass
class CriticOutcome:
    total: int = 0
    checked: int = 0
    calls: int = 0
    problems: list[str] = field(default_factory=list)
    failed_batches: int = 0  # batches that got no usable answer (blocked, schema failure, HTTP 400/413...) but did not stop the run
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


def _render(finding: Finding, requirements: dict[str, Requirement], index: BlockIndex, relations: list[Relation]) -> str:
    lines = [f'<candidate id="{finding.candidate_id}" scope="{finding.scope}" type="{finding.type}" '
             f'criterion="{finding.criterion}" source="{finding.found_by or finding.rule_id or "review"}">',
             f"title: {_inert(finding.title)}", f"claim: {_inert(' '.join(finding.explanation.split()))}"]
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


def _not_checked(finding: Finding, note: str) -> None:
    finding.semantic = SemanticCheck(verdict=SemanticVerdict.NOT_CHECKED, method="not_run", reasoning=note)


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
    batches = [pending[start:start + CRITIC_BATCH] for start in range(0, len(pending), CRITIC_BATCH)]
    for number, batch in enumerate(batches, start=1):
        lines = [_render(finding, by_req, index, relations) for finding in batch]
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
        _apply(document, batch, wire, outcome)
        for finding in batch:
            if finding.semantic is None:
                _not_checked(finding, "Критик не вернул вердикт по этому кандидату.")
    _resolve_duplicates(pending, established, outcome)
    return outcome


def _published_target(finding: Finding) -> bool:
    return finding.semantic is not None and finding.semantic.verdict in (SemanticVerdict.SUPPORTED,
                                                                         SemanticVerdict.REQUIRES_CLARIFICATION)


def _resolve_duplicates(pending: list[Finding], established: list[Finding], outcome: CriticOutcome) -> None:
    """Accept a claimed duplicate only once every batch is judged, and only if its target really is published.

    The target must be an established rule finding or a candidate whose final verdict is SUPPORTED/REQUIRES_CLARIFICATION,
    must not be a claimed duplicate itself (no chains, no cycles) and must share a verified block with the candidate.
    Otherwise the claim is not trusted: the candidate stays published as NOT_CHECKED.
    """
    claimed = [finding for finding in pending
               if finding.semantic is not None and finding.semantic.verdict is SemanticVerdict.DUPLICATE]
    if not claimed:
        return
    targets = {finding.candidate_id: finding for finding in [*pending, *established] if finding.candidate_id}
    claimed_ids = {finding.candidate_id for finding in claimed}  # evaluated against the state before any resolution
    for finding in claimed:
        target_id = (finding.semantic.duplicate_of or "").strip()
        target = targets.get(target_id)
        shared = target is not None and ({span.block_id for span in target.verified_spans}
                                         & {span.block_id for span in finding.verified_spans})
        valid = (target is not None and target is not finding and target_id not in claimed_ids and bool(shared)
                 and (any(target is item for item in established) or _published_target(target)))
        if not valid:
            outcome.checked -= 1
            _not_checked(finding, "Критик назвал кандидата дубликатом другого замечания, но это не подтвердилось "
                                  "(замечание не опубликовано или относится к другим местам): дубликат не принят.")


def _flags(prior: Impact | None, given: Impact | None, union: bool) -> Impact | None:
    if not union or prior is None or given is None:
        return given if given is not None else prior
    return Impact(**{name: bool(getattr(prior, name) or getattr(given, name)) for name in Impact.model_fields})


def _apply(document: Document, batch: list[Finding], wire: WireCritique, outcome: CriticOutcome) -> None:
    by_id = {finding.candidate_id: finding for finding in batch}
    for verdict in wire.verdicts:
        finding = by_id.get(verdict.candidate_id.strip())
        if finding is None or finding.semantic is not None:
            continue
        outcome.checked += 1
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
                outcome.checked -= 1
                _not_checked(finding, NO_IMPACT_NOTE)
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
            if verdict.owner_question is not None:
                finding.owner_question = OwnerQuestion(
                    question=verdict.owner_question.question.strip(),
                    options=[option.strip() for option in verdict.owner_question.options if option.strip()],
                    acceptance_scenario=(verdict.owner_question.acceptance_scenario or "").strip() or None,
                    why_it_matters=finding.impact)
            if merged is None:
                outcome.checked -= 1
                _not_checked(finding, NO_IMPACT_NOTE)
        elif verdict.verdict is CriticVerdict.INSUFFICIENT_EVIDENCE:
            finding.semantic = SemanticCheck(verdict=SemanticVerdict.INSUFFICIENT_EVIDENCE, method="llm_critic",
                                             reasoning=reasoning, counter_evidence=verified_counter)
        else:  # DUPLICATE: tentative until _resolve_duplicates has seen every batch
            finding.semantic = SemanticCheck(verdict=SemanticVerdict.DUPLICATE, method="llm_critic", reasoning=reasoning,
                                             duplicate_of=(verdict.duplicate_of or "").strip() or None)
