"""Repeat check over the items accepted for publication: bounded requests, compact decisions, no document text.

Separate checks (per requirement, per set pass, critic batches) can accept the same problem twice when it is cited at
different places. The model is shown only the accepted items (claim, category, places, short quotations) and answers
with compact decisions — ids and one short sentence each: sets of items that state the same problem (`groups`), items
that repeat part of others (`overlaps`, `whole` true or false) and links between items and scope places. Rewritten text
is never part of that answer: an item that keeps a distinct part is restated by a separate, small request (`restate`),
whose result code accepts only through `narrowing.narrow` (traced removed part, nothing new, every derived field
consistent).

Bounds (stage 5Ж, after a decision request ran to the 32 000-token limit on 10 items):
- at most BATCH_ITEMS items per request and MAX_BATCHES requests; items that may state the same problem (a common
  quoted block, a common requirement, similar words — `critic.candidate_links`) are kept in one request;
- every request has its own answer limit sized to its input (`decision_tokens`, `restate_tokens`), far below the global
  one, so a runaway answer costs little; the cut answer's shape is recorded in the call's diagnostics, never its text;
- a cut answer is retried once; a second cut answer splits the request into two halves, once. Nothing else is retried.

Code validates every decision before it acts: unknown ids, repeated ids, an item in two groups or both merged and
partly repeated, an item covering itself — ignored and counted. Code, not the model, chooses which item stays: a defect
never folds into a question, a checked item never into an unchecked one, items tied to different requirements with no
common block or requirement are never merged (`critic.near_places`), and neither are items about different fields or
values (different identifiers, no common place). Each item changes at most once, and an item that covers another is not
changed after it, so a shared part is never removed from both.

A failed request merges nothing of its items: they stay published as they are. Coverage stays explicit: the pass is
FAILED (the run INCOMPLETE) when any eligible item was not compared, when items that may state the same problem ended
up in different requests and were never compared, or when a partial repeat could not be restated.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from ..errors import LLMError, LLMOutputError, LLMOutputTruncated, ReqSentinelError
from ..llm.base import StructuredClient
from ..models import (
    AnalysisPass,
    Category,
    Document,
    Finding,
    Impact,
    Origin,
    PassStatus,
    ScopeCheck,
    SemanticCheck,
    SemanticVerdict,
    Severity,
)
from ..textnorm import shorten
from .critic import STOP_ERRORS, _inert, candidate_links, near_places, place_index
from .narrowing import NOTHING_LEFT, keys, narrow, without_labels, words
from .prompts import SYSTEM, consolidate_prompt, restate_prompt
from .severity import assign_severity
from .verify import absorb, same_kind
from .wire import WireConsolidation, WireRestatements

BATCH_ITEMS = 48  # items per decision request (32 until stage 5К: recommendations are now compared too, and the 33
#                    items of the official document would have been cut into two requests whose pairs need bridging)
MAX_BATCHES = 6  # decision requests per run (before recovery); items beyond are not compared and the pass says so
MAX_BRIDGES = 2  # extra requests that compare linked pairs a large group left in different requests (stage 5З)
RESTATE_BATCH = 6  # partial repeats per restatement request
SAME_QUESTION = 0.6  # word overlap above which a restated item's owner question repeats its cover's question
TITLE = "Проверка повторов среди принятых замечаний"
RULE_SOURCE = "Источник правила:"  # the note `verify.rule_finding` writes for a rule with a normative reference
_CATEGORY = {Category.DEFECT: 0, Category.QUESTION: 1, Category.RECOMMENDATION: 2}
_VERDICT = {SemanticVerdict.SUPPORTED: 0, SemanticVerdict.REQUIRES_CLARIFICATION: 1, SemanticVerdict.NOT_CHECKED: 2}
_SEVERITY = {Severity.CRITICAL: 0, Severity.MAJOR: 1, Severity.MINOR: 2, Severity.INFO: 3}


def decision_tokens(items: int, places: int) -> int:
    """Answer limit of a decision request (thinking included): about four times what a normal answer needed (the 5Е
    official run: 3 091 output tokens for 29 items and 17 places), never more than 16 000."""
    return min(16000, 4000 + 250 * items + 100 * places)


def restate_tokens(items: int) -> int:
    return min(12000, 3000 + 1500 * items)


@dataclass
class ConsolidationOutcome:
    record: AnalysisPass
    merged: list[Finding] = field(default_factory=list)
    narrowed: list[Finding] = field(default_factory=list)
    scope_links: dict[str, list[str]] = field(default_factory=dict)  # block id of a scope place -> candidate ids
    error: ReqSentinelError | None = None
    requests: int = 0
    recovered: list[str] = field(default_factory=list)  # what the bounded recovery did, for the pass notes
    ignored: Counter = field(default_factory=Counter)  # decisions code refused as inconsistent, by reason


def _line(document: Document, finding: Finding) -> str:
    locations = sorted({document.block(span.block_id).location() for span in finding.verified_spans
                        if document.block(span.block_id) is not None})
    quotes = "; ".join(f"«{shorten(span.quote, 90)}»" for span in finding.verified_spans[:3])
    return (f"[{finding.candidate_id}] {finding.category.value} | {finding.title} | {shorten(finding.explanation or '', 320)} | "
            f"места: {', '.join(locations) or '—'} | цитаты: {quotes or '—'}")


def _place(name: str, check: ScopeCheck) -> str:
    return (f"[{name}] {check.location} | {shorten(check.item, 140)} | первичная оценка прохода полноты: нужна — "
            f"{check.applicable}, {check.status} | {shorten(check.note, 200) or '—'}")


def _restate_item(document: Document, finding: Finding, cover: list[Finding], reason: str) -> str:
    lines = [f"[{finding.candidate_id}] {finding.category.value} | title: {finding.title}",
             f"  claim: {' '.join(finding.explanation.split())}"]
    if finding.impact:
        lines.append(f"  consequence: {' '.join(finding.impact.split())}")
    if finding.suggestion:
        lines.append(f"  proposal: {' '.join(finding.suggestion.split())}")
    if finding.owner_question is not None:
        question = finding.owner_question
        lines.append(f"  owner_question: {question.question}")
        lines += [f"    option: {option}" for option in question.options]
        if question.acceptance_scenario:
            lines.append(f"    acceptance_scenario: {question.acceptance_scenario}")
    locations = sorted({document.block(span.block_id).location() for span in finding.verified_spans
                        if document.block(span.block_id) is not None})
    lines.append(f"  places: {', '.join(locations) or '—'}")
    lines.append(f"  shared part (repeat check): {reason}")
    for other in cover:
        lines.append(f"  covered_by [{other.candidate_id}] {other.title} | {shorten(other.explanation, 240)}"
                     + (f" | owner_question: {shorten(other.owner_question.question, 160)}" if other.owner_question else ""))
    return "\n".join(lines)


def _merge(keeper: Finding, other: Finding, reason: str, note: str, outcome: ConsolidationOutcome) -> None:
    if keeper.owner_question is None and other.owner_question is not None:
        keeper.owner_question = other.owner_question
    absorb(keeper, other, f"проверка повторов: {_inert(shorten(reason, 200))}")
    if other.origin is Origin.RULE:  # stage 5К: the rule's normative basis stays visible on the item that is kept
        source = next((note for note in other.verification_notes if note.startswith(RULE_SOURCE)), None)
        basis = (f"Сюда объединено замечание детерминированного правила `{other.rule_id}` о том же месте: "
                 f"{other.title}. {' '.join(other.explanation.split())}" + (f" {source}" if source else ""))
        if basis not in keeper.verification_notes:
            keeper.verification_notes.append(basis)
    other.duplicate = True
    other.semantic = SemanticCheck(verdict=SemanticVerdict.DUPLICATE, method="llm_consolidate", reasoning=reason,
                                   duplicate_of=keeper.candidate_id)
    other.verification_notes.append(note)
    outcome.merged.append(other)


def _rank(finding: Finding, preferred: str) -> tuple:
    verdict = 0 if finding.origin is Origin.RULE and finding.semantic and finding.semantic.method == "rule" \
        else _VERDICT.get(finding.semantic.verdict if finding.semantic else SemanticVerdict.NOT_CHECKED, 2)
    return (_CATEGORY[finding.category], verdict, _SEVERITY[finding.severity], finding.candidate_id != preferred,
            -len(finding.verified_spans))


def _blocks(finding: Finding) -> set[str]:
    return {span.block_id for span in finding.verified_spans}


def _linked(first: Finding, second: Finding) -> bool:
    return bool(_blocks(first) & _blocks(second) or set(first.requirement_ids) & set(second.requirement_ids))


def _claim_keys(finding: Finding) -> set[str]:
    return keys(f"{finding.title} {finding.explanation}")


def keeps_distinct_values(item: Finding, keeper: Finding, known: set[str] | None = None) -> bool:
    """Stage 5З guard: folding `item` into `keeper` would drop numbers or identifiers only `item` names (another field,
    value or code) — then it is not wholly the same problem, whatever the model says, and it is restated as a partial
    repeat instead of merged.

    Stage 5К: only values of the document count (`known` — the numbers and identifiers of its text). The number of an
    external standard or of its section («RFC 9110», «9.2.1») names no field, value or code of the document: the
    official run of 5И kept a rule's finding apart from the model's finding about the same place only because of them,
    and published the same problem twice. A normative reference is carried over to the kept item by `_merge`."""
    own = _claim_keys(item) - _claim_keys(keeper)
    return bool(own if known is None else own & known)


def document_keys(document: Document) -> set[str]:
    """Numbers and identifiers that occur in the document: the values an item can name as its own."""
    return keys(" ".join(block.text for block in document.blocks))


def different_subjects(first: Finding, second: Finding) -> bool:
    """Code's guard for distinct obligations worded alike: no common block or requirement, and each item names its own
    fields or values (identifiers, numbers) with none in common — two problems, whatever the model says."""
    if _linked(first, second):
        return False
    a, b = keys(f"{first.title} {first.explanation}"), keys(f"{second.title} {second.explanation}")
    return bool(a) and bool(b) and not (a & b)


def link_pairs(items: list[Finding], places: dict | None = None) -> set[tuple[str, str]]:
    """Pairs of items that may state the same problem and that code would allow to merge: a common block or requirement,
    or similar words (`critic.candidate_links`) without a code guard against the merge (different requirements,
    different fields or values). They must be compared in one request; a pair compared nowhere is incomplete coverage."""
    places = places or {}
    found = {(a, b) for a, b in candidate_links(items)}
    for a, first in enumerate(items):
        for b in range(a + 1, len(items)):
            if _linked(first, items[b]):
                found.add((a, b))
    return {tuple(sorted((items[a].candidate_id, items[b].candidate_id))) for a, b in found  # type: ignore[misc]
            if near_places(items[a], items[b], places, any_distance=True) and not different_subjects(items[a], items[b])}


def plan_batches(items: list[Finding], pairs: set[tuple[str, str]]) -> tuple[list[list[Finding]], list[Finding]]:
    """Items in at most MAX_BATCHES requests of at most BATCH_ITEMS: linked items (a connected group of `pairs`) stay in
    one request; a group larger than a request is cut in report order. Returns (batches, items left uncompared)."""
    if len(items) <= BATCH_ITEMS:
        return ([list(items)] if items else []), []
    parent = {item.candidate_id: item.candidate_id for item in items}

    def root(name: str) -> str:
        while parent[name] != name:
            parent[name] = parent[parent[name]]
            name = parent[name]
        return name

    for a, b in sorted(pairs):
        parent[root(a)] = root(b)
    groups: dict[str, list[Finding]] = {}
    for item in items:
        groups.setdefault(root(item.candidate_id), []).append(item)
    batches: list[list[Finding]] = []
    for members in sorted(groups.values(), key=len, reverse=True):  # largest first, stable for equal sizes
        for start in range(0, len(members), BATCH_ITEMS):
            chunk = members[start:start + BATCH_ITEMS]
            target = next((batch for batch in batches if len(batch) + len(chunk) <= BATCH_ITEMS), None)
            if target is None:
                batches.append(list(chunk))
            else:
                target.extend(chunk)
    order = {item.candidate_id: index for index, item in enumerate(items)}
    batches = [sorted(batch, key=lambda item: order[item.candidate_id]) for batch in batches]
    kept, left = batches[:MAX_BATCHES], [item for batch in batches[MAX_BATCHES:] for item in batch]
    return kept, left


def plan_bridges(batches: list[list[Finding]], pairs: set[tuple[str, str]], by_id: dict[str, Finding]) -> list[list[Finding]]:
    """Stage 5З: linked pairs a large group left in different requests are compared in at most MAX_BRIDGES extra
    requests of at most BATCH_ITEMS items (pairs in report order, both items of a pair in one bridge). Pairs that do not
    fit stay uncompared and the pass says so — no exhaustive comparison is attempted."""
    where = {item.candidate_id: number for number, batch in enumerate(batches) for item in batch}
    split = sorted(pair for pair in pairs if pair[0] in where and pair[1] in where and where[pair[0]] != where[pair[1]])
    bridges: list[list[str]] = []
    for a, b in split:
        if any(a in bridge and b in bridge for bridge in bridges):
            continue
        target = next((bridge for bridge in bridges if len(bridge) + (a not in bridge) + (b not in bridge) <= BATCH_ITEMS), None)
        if target is None:
            if len(bridges) == MAX_BRIDGES:
                continue
            bridges.append([])
            target = bridges[-1]
        target += [name for name in (a, b) if name not in target]
    return [[by_id[name] for name in bridge] for bridge in bridges]


def _halves(batch: list[Finding], pairs: set[tuple[str, str]]) -> tuple[list[Finding], list[Finding]]:
    """Two halves of a request, cut where the fewest linked pairs are separated."""
    best, cut = None, len(batch) // 2
    members = {item.candidate_id for item in batch}
    inside = [(a, b) for a, b in pairs if a in members and b in members]
    for point in range(1, len(batch)):
        left = {item.candidate_id for item in batch[:point]}
        separated = sum((a in left) != (b in left) for a, b in inside)
        score = (separated, abs(point - len(batch) / 2))
        if best is None or score < best:
            best, cut = score, point
    return batch[:cut], batch[cut:]


def truncated(error: Exception) -> bool:
    """A cut answer, whichever provider produced it (stage 5З: the type, not one provider's diagnostic field; the
    diagnostic form is still recognised for errors built before it)."""
    if isinstance(error, LLMOutputTruncated):
        return True
    diagnostics = getattr(error, "diagnostics", None)
    return isinstance(error, LLMOutputError) and isinstance(diagnostics, dict) and diagnostics.get("stop_reason") == "max_tokens"


def _ask(client: StructuredClient, stage: str, prompt: str, model, limit: int, outcome: ConsolidationOutcome):
    """One request with its own limit and one retry of a cut answer. Returns the answer, or raises the last error."""
    outcome.requests += 1
    try:
        return client.call(stage, SYSTEM, prompt, model, max_output_tokens=limit)
    except LLMError as exc:
        if isinstance(exc, STOP_ERRORS) or not truncated(exc):
            raise
    outcome.requests += 1
    outcome.recovered.append(f"{stage}: ответ обрезан по лимиту {limit} токенов — запрос повторён один раз")
    return client.call(f"{stage}_retry", SYSTEM, prompt, model, max_output_tokens=limit)


@dataclass
class _Answer:
    items: list[Finding]
    wire: WireConsolidation


def _decide(client: StructuredClient, document: Document, batch: list[Finding], places: list[str], stage: str,
            pairs: set[tuple[str, str]], outcome: ConsolidationOutcome, failures: list[tuple[list[Finding], str]]) -> list[_Answer]:
    prompt = consolidate_prompt([_line(document, item) for item in batch], places)
    limit = decision_tokens(len(batch), len(places))
    try:
        return [_Answer(batch, _ask(client, stage, prompt, WireConsolidation, limit, outcome))]
    except LLMError as exc:
        if isinstance(exc, STOP_ERRORS):
            raise
        if not truncated(exc) or len(batch) < 2:
            failures.append((batch, exc.message))
            return []
    first, second = _halves(batch, pairs)
    outcome.recovered.append(f"{stage}: ответ обрезан и при повторе — запрос разделён на две части ({len(first)} и "
                             f"{len(second)} замечаний)")
    answers: list[_Answer] = []
    for suffix, half in (("a", first), ("b", second)):
        outcome.requests += 1
        try:
            wire = client.call(f"{stage}{suffix}", SYSTEM, consolidate_prompt([_line(document, item) for item in half], places),
                               WireConsolidation, max_output_tokens=decision_tokens(len(half), len(places)))
        except LLMError as exc:
            if isinstance(exc, STOP_ERRORS):
                raise
            failures.append((half, exc.message))
            continue
        answers.append(_Answer(half, wire))
    return answers


def _norm_id(raw: str) -> str:
    return raw.strip().strip("[]").strip()


def _validated(answer: _Answer, ignored: Counter) -> tuple[list, list, list]:
    """Code's check of the decisions of one answer: only ids of this request, each id in one group at most, an item of
    a group never also an overlap item, no item covering itself, no decision twice."""
    known = {item.candidate_id for item in answer.items}
    grouped: set[str] = set()
    groups = []
    for group in answer.wire.groups:
        names = list(dict.fromkeys(_norm_id(name) for name in [group.keep, *group.same]))
        unknown = [name for name in names if name not in known]
        ignored["неизвестный номер замечания"] += len(unknown)
        names = [name for name in names if name in known]
        clash = [name for name in names if name in grouped]
        ignored["замечание уже в другой группе"] += len(clash)
        names = [name for name in names if name not in grouped]
        if len(names) < 2:
            ignored["группа меньше двух замечаний"] += 1
            continue
        grouped.update(names)
        keep = _norm_id(group.keep)
        groups.append((keep if keep in names else names[0], names, " ".join(group.reasoning.split())))
    overlaps, listed = [], set()
    for overlap in answer.wire.overlaps:
        name = _norm_id(overlap.item)
        if name not in known:
            ignored["неизвестный номер замечания"] += 1
            continue
        if name in grouped:
            ignored["замечание и в группе, и в частичных повторах"] += 1
            continue
        if name in listed:
            ignored["повтор решения"] += 1
            continue
        cover = [other for other in dict.fromkeys(_norm_id(raw) for raw in overlap.covered_by) if other in known]
        ignored["неизвестный номер замечания"] += len(overlap.covered_by) - len(cover)
        if name in cover:
            ignored["замечание покрывает само себя"] += 1
            cover = [other for other in cover if other != name]
        if not cover:
            continue
        listed.add(name)
        overlaps.append((name, cover, overlap.whole, " ".join(overlap.reasoning.split())))
    links = [(_norm_id(link.place), [_norm_id(raw) for raw in link.items]) for link in answer.wire.scope_links]
    return groups, overlaps, links


def _question_overlap(first: str, second: str) -> float:
    a, b = words(first), words(second)
    return len(a & b) / len(a | b) if a | b else 0.0


def consolidate(client: StructuredClient, document: Document, published: list[Finding],
                stop_before: bool = False, scope_checks: list[ScopeCheck] | None = None) -> ConsolidationOutcome:
    # stage 5К: recommendations are compared too — two recommendations, or a recommendation and a defect, can state the
    # same problem (the official run of 5И published such pairs); a defect or a question never folds into one (`_rank`)
    eligible = [finding for finding in published if finding.candidate_id]
    known = document_keys(document)
    record = AnalysisPass(id="consolidate", title=TITLE, method="llm+rules", status=PassStatus.DONE, stage="consolidate",
                          unit_name="принятых замечаний", units_total=len(eligible), units_checked=0)
    outcome = ConsolidationOutcome(record)
    if len(eligible) < 2 and not (eligible and scope_checks):  # one item can still concern a scope place
        record.status, record.reason = PassStatus.NOT_APPLICABLE, "Меньше двух принятых замечаний — сравнивать нечего."
        return outcome
    if stop_before:
        record.status, record.reason = PassStatus.SKIPPED, "Не выполнялся: обращения к модели остановлены."
        return outcome
    place_of = {f"S{number:02d}": check for number, check in enumerate(scope_checks or [], start=1)}
    places = [_place(name, check) for name, check in place_of.items()]
    pairs = link_pairs(eligible, place_index(document))
    batches, left = plan_batches(eligible, pairs)
    failures: list[tuple[list[Finding], str]] = []
    bridge_failures: list[tuple[list[Finding], str]] = []  # their items were compared elsewhere: only pairs are lost
    answers: list[_Answer] = []
    problems: list[str] = []
    try:
        for number, batch in enumerate(batches, start=1):
            stage = "consolidate" if len(batches) == 1 else f"consolidate_{number:02d}"
            answers += _decide(client, document, batch, places, stage, pairs, outcome, failures)
        bridges = plan_bridges([answer.items for answer in answers], pairs, {item.candidate_id: item for item in eligible})
        for number, bridge in enumerate(bridges, start=1):
            outcome.recovered.append(f"consolidate_bridge_{number:02d}: связанные пары из разных запросов сравниваются "
                                     f"отдельно ({len(bridge)} замечаний)")
            answers += _decide(client, document, bridge, [], f"consolidate_bridge_{number:02d}", pairs, outcome,
                               bridge_failures)
    except STOP_ERRORS as exc:
        outcome.error = exc
        problems.append(f"Обращение к модели не выполнено ({exc.code}): {exc.message}")
    by_id = {item.candidate_id: item for item in eligible}
    compared = {item.candidate_id for answer in answers for item in answer.items}
    together = {tuple(sorted((a.candidate_id, b.candidate_id))) for answer in answers
                for index, a in enumerate(answer.items) for b in answer.items[index + 1:]}
    record.units_checked = len(compared)
    failed_items = {item.candidate_id for batch, _ in failures for item in batch} - compared
    record.units_failed = len(failed_items)
    record.units_excluded = len(left)
    places_index = place_index(document)
    used: set[str] = set()
    keeper_of: dict[str, str] = {}
    refused = weaker = distinct = kept_values = 0
    pending: list[tuple[Finding, list[Finding], str]] = []
    changed: set[str] = set()
    anchors: set[str] = set()
    for answer in answers:
        groups, overlaps, links = _validated(answer, outcome.ignored)
        for keep, names, reason in groups:
            members = [by_id[name] for name in names if name not in used]
            if len(members) < 2:
                continue
            keeper = min(members, key=lambda item: _rank(item, keep))
            for other in members:
                if other is keeper:
                    continue
                if not near_places(keeper, other, places_index, any_distance=True):
                    refused += 1
                    continue
                if different_subjects(keeper, other) or not same_kind(keeper, other):
                    # stage 5Р (found on the prospective document): the critic's cross-kind repeat was kept apart, and
                    # this check merged it back — a different kind of defect is not the same problem here either
                    distinct += 1
                    continue
                if keeps_distinct_values(other, keeper, known):  # not wholly the same: its own values must survive
                    pending.append((other, [keeper], reason))
                    changed.add(other.candidate_id)
                    anchors.add(keeper.candidate_id)
                    used.add(other.candidate_id)
                    kept_values += 1
                    continue
                _merge(keeper, other, reason, f"Проверка повторов: та же проблема, что в замечании {keeper.candidate_id}, — "
                                              f"объединено, цитаты перенесены туда. {reason}", outcome)
                used.add(other.candidate_id)
                keeper_of[other.candidate_id] = keeper.candidate_id
            used.add(keeper.candidate_id)
        for name, raw_cover, whole, reason in overlaps:
            item = by_id[name]
            if item.duplicate or name in changed or name in anchors:
                outcome.ignored["замечание уже изменено другим решением"] += 1
                continue
            cover: list[Finding] = []
            for raw in raw_cover:
                other = by_id.get(keeper_of.get(raw, raw))
                if other is not None and other is not item and not other.duplicate and other.candidate_id not in changed \
                        and all(other is not chosen for chosen in cover) and same_kind(other, item):
                    cover.append(other)  # stage 5Р: only the same kind of defect can cover another item
            if not cover:
                continue
            names = ", ".join(other.candidate_id for other in cover)
            if whole:  # wholly stated by the cover: merged like a group, with the same guards
                allowed = [other for other in cover if near_places(other, item, places_index, any_distance=True)
                           and not different_subjects(other, item)]
                target = next((other for other in allowed if _rank(other, "")[:2] <= _rank(item, "")[:2]), None)
                if target is None:
                    refused += not allowed
                    weaker += bool(allowed)
                    continue
                if keeps_distinct_values(item, target, known):  # «whole» per the model, but it names its own values
                    pending.append((item, cover, reason))
                    anchors.update(other.candidate_id for other in cover)
                    changed.add(name)
                    kept_values += 1
                    continue
                _merge(target, item, reason, f"Проверка повторов: всё сказанное в замечании уже есть в замечаниях {names} — "
                                             f"объединено с {target.candidate_id}, цитаты перенесены туда. {reason}", outcome)
                keeper_of[name] = target.candidate_id
                anchors.add(target.candidate_id)
            else:
                pending.append((item, cover, reason))
                anchors.update(other.candidate_id for other in cover)
            changed.add(name)
        for place, names in links:
            check = place_of.get(place)
            if check is None:
                outcome.ignored["неизвестное место объёма"] += 1
                continue
            linked = outcome.scope_links.setdefault(check.block_id, [])
            mapped = [keeper_of.get(raw, raw) for raw in names]
            linked += [name for name in dict.fromkeys(mapped) if name in by_id and name not in linked]
    groups_merged = len(outcome.merged)
    if pending and outcome.error is None:
        try:
            _restate(client, document, pending, outcome, problems, places_index, known)
        except STOP_ERRORS as exc:
            outcome.error = exc
            problems.append(f"Сокращение частичных повторов не выполнено ({exc.code}): {exc.message}")
    elif pending:
        problems.append(f"Частичных повторов не сокращено: {len(pending)} (обращения к модели остановлены).")
    for batch, message in failures:
        problems.append(f"Не сравнивались на повторы {len(batch)} замечаний ({', '.join(item.candidate_id for item in batch[:8])}"
                        f"{'…' if len(batch) > 8 else ''}): ответ не получен или не прошёл проверку — {message}")
    if left:
        problems.append(f"Не сравнивались на повторы {len(left)} замечаний сверх предела {MAX_BATCHES} запросов по "
                        f"{BATCH_ITEMS} замечаний.")
    lost = sorted(pair for pair in pairs if pair not in together and pair[0] in compared and pair[1] in compared)
    unreached = sum(pair not in together and not (pair[0] in compared and pair[1] in compared) for pair in pairs)
    record.notes.append(f"Пары замечаний, которые могут описывать одну проблему (общее место, требование или слова): "
                        f"{len(pairs)}; сравнены в одном запросе — {len(pairs) - len(lost) - unreached}; не сравнены — "
                        f"{len(lost) + unreached} (в разных запросах — {len(lost)}, замечание вне запросов из-за сбоя "
                        f"или предела — {unreached}). Охват по замечаниям и охват по парам считаются отдельно.")
    for batch, message in bridge_failures:
        problems.append(f"Не выполнено сравнение связанных пар из разных запросов ({len(batch)} замечаний): ответ не "
                        f"получен или не прошёл проверку — {message}")
    if lost:
        problems.append(f"Не сравнивались между собой {len(lost)} пар замечаний, которые могут описывать одну проблему "
                        f"(общее место, требование или слова), — они оказались в разных запросах, и дополнительных "
                        f"запросов (не более {MAX_BRIDGES}) не хватило или они не выполнены: "
                        + ", ".join(f"{a}–{b}" for a, b in lost[:8]) + ("…" if len(lost) > 8 else "") + ".")
    record.notes.append(f"Запросов к модели: {outcome.requests} (решения — по номерам замечаний; лимит длины ответа — свой у "
                        f"каждого запроса). Сравнивались в одном запросе: {len(compared)} из {len(eligible)} замечаний.")
    record.notes += [f"Восстановление: {event}." for event in outcome.recovered]
    record.notes.append(f"Объединено замечаний, описывающих ту же проблему: {groups_merged} (цитаты и связи с "
                        "требованиями перенесены в оставшееся замечание).")
    if len(outcome.merged) > groups_merged or pending:
        record.notes.append(f"Частичные повторы: объединено замечаний, целиком повторявших другие, — "
                            f"{len(outcome.merged) - groups_merged}; сокращено до отличающейся части — "
                            f"{len(outcome.narrowed)} из {len(pending)}.")
    if refused:
        record.notes.append(f"Не объединено по решению программы: {refused} (замечания относятся к разным требованиям).")
    if distinct:
        record.notes.append(f"Не объединено по решению программы: {distinct} (замечания называют разные поля или значения "
                            "и не имеют общего места).")
    if kept_values:
        record.notes.append(f"Не объединено целиком по решению программы: {kept_values} (замечание называет значения или "
                            "поля, которых нет в оставшемся, — сокращается как частичный повтор).")
    if weaker:
        record.notes.append(f"Не объединено по решению программы: {weaker} (оставшееся замечание было бы слабее: вопрос "
                            "вместо дефекта или непроверенное вместо проверенного).")
    ignored = sorted((reason, count) for reason, count in outcome.ignored.items() if count > 0)
    if ignored:
        record.notes.append("Решения проверки повторов, отброшенные программой как несогласованные: "
                            + "; ".join(f"{reason} — {count}" for reason, count in ignored) + ".")
    if place_of:
        record.notes.append(f"Связано мест объёма с принятыми замечаниями: {len(outcome.scope_links)} из {len(place_of)}.")
    if problems:
        record.status = PassStatus.FAILED
        record.reason = " ".join(problems)
        record.unconfirmed = [*(item.candidate_id for batch, _ in failures for item in batch),
                              *(item.candidate_id for item in left)]
    return outcome


def _restatements(client: StructuredClient, document: Document, chunk: list[tuple[Finding, list[Finding], str]],
                  stage: str, outcome: ConsolidationOutcome, problems: list[str]) -> dict:
    """The restatements of one chunk by item id; items the answer left out are asked for once more, alone."""
    answers: dict = {}
    todo = chunk
    for attempt in (stage, f"{stage}_missing"):
        prompt = restate_prompt([_restate_item(document, item, cover, reason) for item, cover, reason in todo])
        try:
            wire = _ask(client, attempt, prompt, WireRestatements, restate_tokens(len(todo)), outcome)
        except LLMError as exc:
            if isinstance(exc, STOP_ERRORS):
                raise
            problems.append(f"Частичные повторы не сокращены ({', '.join(item.candidate_id for item, _, _ in todo)}): "
                            f"ответ не получен или не прошёл проверку — {exc.message}")
            return answers
        names = {item.candidate_id for item, _, _ in todo}
        for entry in wire.items:
            if _norm_id(entry.item) in names:
                answers.setdefault(_norm_id(entry.item), entry)
        todo = [entry for entry in todo if entry[0].candidate_id not in answers]
        if not todo:
            return answers
        outcome.recovered.append(f"{attempt}: в ответе нет переформулировки для {len(todo)} замечаний — они запрошены ещё "
                                 "раз отдельно" if attempt == stage else
                                 f"{attempt}: переформулировки нет и при повторном запросе ({len(todo)})")
    problems.append(f"Частичные повторы не сокращены ({', '.join(item.candidate_id for item, _, _ in todo)}): модель не "
                    "вернула переформулировку и при повторном запросе.")
    return answers


def _restate(client: StructuredClient, document: Document, pending: list[tuple[Finding, list[Finding], str]],
             outcome: ConsolidationOutcome, problems: list[str], places_index: dict | None = None,
             known: set[str] | None = None) -> None:
    """Restate the items that partly repeat others, RESTATE_BATCH per request; code accepts each restatement only
    through `narrow`. An item without an answer leaves the pass incomplete; an item whose restatement code refuses stays
    published in full with a note (a decision about quality, not a gap in coverage)."""
    chunks = [pending[start:start + RESTATE_BATCH] for start in range(0, len(pending), RESTATE_BATCH)]
    refused: list[str] = []
    whole = 0
    for number, chunk in enumerate(chunks, start=1):
        stage = "consolidate_restate" if len(chunks) == 1 else f"consolidate_restate_{number:02d}"
        answers = _restatements(client, document, chunk, stage, outcome, problems)
        labels = {item.candidate_id for item, _, _ in chunk} | {other.candidate_id for _, cover, _ in chunk for other in cover}
        for item, cover, reason in chunk:
            entry = answers.get(item.candidate_id)
            names = ", ".join(other.candidate_id for other in cover)
            if entry is None:
                continue  # already reported as a problem of the pass
            restatement = without_labels(entry.restatement, labels)
            failure = "" if restatement.nothing_distinct else narrow(
                item, restatement, "проверка повторов",
                f"Проверка повторов: общая часть с замечаниями {names} описана там, здесь оставлено только "
                f"отличие (исходная формулировка — в JSON-результате, поле original_wording). {reason}")
            if failure is not None and (restatement.nothing_distinct or failure == NOTHING_LEFT):
                target = next((other for other in cover if near_places(other, item, places_index or {}, any_distance=True)
                               and not different_subjects(other, item) and not keeps_distinct_values(item, other, known)
                               and same_kind(other, item)  # stage 5Р: different kinds of defect are not one problem
                               and _rank(other, "")[:2] <= _rank(item, "")[:2] and not other.duplicate), None)
                if target is not None:
                    why = ("модель указала, что собственной части нет" if restatement.nothing_distinct
                           else "после удаления общей части собственного утверждения не осталось")
                    _merge(target, item, reason, f"Проверка повторов: всё сказанное в замечании уже есть в замечаниях "
                                                 f"{names} ({why}) — объединено с {target.candidate_id}, цитаты "
                                                 f"перенесены туда. {reason}", outcome)
                    for linked in outcome.scope_links.values():
                        linked[:] = list(dict.fromkeys(target.candidate_id if name == item.candidate_id else name
                                                       for name in linked))
                    whole += 1
                    continue
                failure = failure or "модель указала, что собственной части нет, но объединение не позволено правилами"
            if failure:
                refused.append(f"{item.candidate_id} — {failure}")
                item.verification_notes.append(f"Проверка повторов: замечание частично повторяет {names}, но "
                                               f"переформулировку программа не приняла ({failure}); опубликовано целиком.")
                continue
            by_model = item.original_wording is not None and not item.original_wording.narrowed_by[-1].endswith("программой)")
            if entry.impact is not None and by_model:  # the flags describe the model's text, not code's own cut
                item.impact_flags = Impact(**entry.impact.model_dump())
            # stage 5И: after code's own cut the old flags stay (none is invented), but the severity is recomputed:
            # flags given for the longer wording cannot make the shortened one critical (`severity.cut_by_code`)
            assign_severity(item)
            question = item.owner_question
            for other in cover:
                if question is not None and other.owner_question is not None and \
                        _question_overlap(question.question, other.owner_question.question) >= SAME_QUESTION:
                    item.owner_question = None
                    item.verification_notes.append(f"Проверка повторов: вопрос владельцу совпадал с вопросом замечания "
                                                   f"{other.candidate_id} — он задан там.")
                    break
            outcome.narrowed.append(item)
    if refused:
        outcome.record.notes.append("Частичные повторы, переформулировку которых программа не приняла (замечание "
                                    "опубликовано целиком, повтор общей части остаётся): " + "; ".join(refused) + ".")
    if whole:
        outcome.record.notes.append(f"Частичные повторы, оказавшиеся полными после проверки переформулировки: {whole} "
                                    "(объединены с покрывающим замечанием).")
