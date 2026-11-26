"""Repeat check over the items accepted for publication: one request, no document text.

Separate checks (per requirement, per set pass, critic batches) can accept the same problem twice when it is cited at
different places. The model is shown only the accepted items (claim, category, places, short quotations) and names the
sets that state the same problem; code refuses to merge items tied to different requirements with no common block or
requirement (different obligations, critic.near_places), and carries every quotation and requirement link over
(verify.absorb). Code, not the model, chooses which item stays: a defect never folds into a question and a checked item
never folds into an unchecked one. Nothing is merged when the request fails — the items stay published as they are.

The same request names partial overlaps: an item whose claim is wholly stated by other items is merged into one of them
(with the same guards); an item that adds a distinct part keeps only that part (critic.narrow: shorter text, nothing new,
original kept). Each item changes at most once, and an item that serves as the cover of another is not changed after it,
so a shared part is never removed from both. The request also links accepted items to the scope places (checklist items,
process descriptions) whose topic they say is missing or wrong, so the scope table agrees with what was published.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..errors import LLMError, ReqSentinelError
from ..llm.base import StructuredClient
from ..models import (
    AnalysisPass,
    Category,
    Document,
    Finding,
    Origin,
    PassStatus,
    ScopeCheck,
    SemanticCheck,
    SemanticVerdict,
    Severity,
)
from ..textnorm import shorten
from .critic import STOP_ERRORS, _inert, narrow, near_places, place_index
from .prompts import SYSTEM, consolidate_prompt
from .verify import absorb
from .wire import WireConsolidation

MAX_ITEMS = 40  # one request; items beyond this are not compared and the pass says so
TITLE = "Проверка повторов среди принятых замечаний"
_CATEGORY = {Category.DEFECT: 0, Category.QUESTION: 1, Category.RECOMMENDATION: 2}
_VERDICT = {SemanticVerdict.SUPPORTED: 0, SemanticVerdict.REQUIRES_CLARIFICATION: 1, SemanticVerdict.NOT_CHECKED: 2}
_SEVERITY = {Severity.CRITICAL: 0, Severity.MAJOR: 1, Severity.MINOR: 2, Severity.INFO: 3}


@dataclass
class ConsolidationOutcome:
    record: AnalysisPass
    merged: list[Finding] = field(default_factory=list)
    narrowed: list[Finding] = field(default_factory=list)
    scope_links: dict[str, list[str]] = field(default_factory=dict)  # block id of a scope place -> candidate ids
    error: ReqSentinelError | None = None


def _line(document: Document, finding: Finding) -> str:
    locations = sorted({document.block(span.block_id).location() for span in finding.verified_spans
                        if document.block(span.block_id) is not None})
    quotes = "; ".join(f"«{shorten(span.quote, 90)}»" for span in finding.verified_spans[:3])
    return (f"[{finding.candidate_id}] {finding.category.value} | {finding.title} | {shorten(finding.explanation or '', 320)} | "
            f"места: {', '.join(locations) or '—'} | цитаты: {quotes or '—'}")


def _place(name: str, check: ScopeCheck) -> str:
    return (f"[{name}] {check.location} | {shorten(check.item, 140)} | первичная оценка прохода полноты: нужна — "
            f"{check.applicable}, {check.status} | {shorten(check.note, 200) or '—'}")


def _merge(keeper: Finding, other: Finding, reason: str, note: str, outcome: ConsolidationOutcome) -> None:
    if keeper.owner_question is None and other.owner_question is not None:
        keeper.owner_question = other.owner_question
    absorb(keeper, other, f"проверка повторов: {_inert(shorten(reason, 200))}")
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


def consolidate(client: StructuredClient, document: Document, published: list[Finding],
                stop_before: bool = False, scope_checks: list[ScopeCheck] | None = None) -> ConsolidationOutcome:
    eligible = [finding for finding in published if finding.category is not Category.RECOMMENDATION and finding.candidate_id]
    record = AnalysisPass(id="consolidate", title=TITLE, method="llm+rules", status=PassStatus.DONE, stage="consolidate",
                          unit_name="принятых замечаний", units_total=len(eligible), units_checked=0)
    outcome = ConsolidationOutcome(record)
    if len(eligible) < 2 and not (eligible and scope_checks):  # one item can still concern a scope place
        record.status, record.reason = PassStatus.NOT_APPLICABLE, "Меньше двух принятых замечаний — сравнивать нечего."
        return outcome
    if stop_before:
        record.status, record.reason = PassStatus.SKIPPED, "Не выполнялся: обращения к модели остановлены."
        return outcome
    shown = eligible[:MAX_ITEMS]
    if len(eligible) > len(shown):
        record.notes.append(f"Сравнивались {len(shown)} из {len(eligible)} замечаний; остальные на повторы не проверялись.")
        record.unconfirmed = [f"{len(eligible) - len(shown)} замечаний сверх лимита {MAX_ITEMS}"]
    place_of = {f"S{number:02d}": check for number, check in enumerate(scope_checks or [], start=1)}
    try:
        wire = client.call("consolidate", SYSTEM, consolidate_prompt([_line(document, item) for item in shown],
                                                                     [_place(name, check) for name, check in place_of.items()]),
                           WireConsolidation)
    except STOP_ERRORS as exc:
        record.status, record.reason = PassStatus.FAILED, f"Обращение к модели не выполнено ({exc.code}): {exc.message}"
        outcome.error = exc
        return outcome
    except LLMError as exc:  # nothing is merged: every accepted item stays published
        record.status, record.reason = PassStatus.FAILED, f"Ответ не получен или не прошёл проверку схемы: {exc.message}"
        return outcome
    record.units_checked = len(shown)
    by_id = {item.candidate_id: item for item in shown}
    places = place_index(document)
    used: set[str] = set()
    keeper_of: dict[str, str] = {}
    refused = weaker = 0
    for group in wire.groups:
        members = [by_id[name] for name in dict.fromkeys([group.keep.strip(), *(item.strip() for item in group.same)])
                   if name in by_id and name not in used]
        if len(members) < 2:
            continue
        keeper = min(members, key=lambda item: _rank(item, group.keep.strip()))
        reason = " ".join(group.reasoning.split())
        for other in members:
            if other is keeper:
                continue
            if not near_places(keeper, other, places, any_distance=True):
                refused += 1
                continue
            _merge(keeper, other, reason, f"Проверка повторов: та же проблема, что в замечании {keeper.candidate_id}, — "
                                          f"объединено, цитаты перенесены туда. {reason}", outcome)
            used.add(other.candidate_id)
            keeper_of[other.candidate_id] = keeper.candidate_id
        used.add(keeper.candidate_id)
    groups_merged = len(outcome.merged)
    changed: set[str] = set()
    anchors: set[str] = set()
    for overlap in wire.overlaps:
        name = overlap.item.strip()
        item = by_id.get(name)
        if item is None or item.duplicate or name in changed or name in anchors:
            continue
        cover = []
        for raw in overlap.covered_by:
            other = by_id.get(keeper_of.get(raw.strip(), raw.strip()))
            if other is not None and other is not item and not other.duplicate and other.candidate_id not in changed \
                    and all(other is not chosen for chosen in cover):
                cover.append(other)
        if not cover:
            continue
        reason = " ".join(overlap.reasoning.split())
        names = ", ".join(other.candidate_id for other in cover)
        if overlap.remainder is None:  # wholly stated by the cover: merged like a group, with the same guards
            allowed = [other for other in cover if near_places(other, item, places, any_distance=True)]
            target = next((other for other in allowed if _rank(other, "")[:2] <= _rank(item, "")[:2]), None)
            if target is None:
                refused += not allowed
                weaker += bool(allowed)
                continue
            _merge(target, item, reason, f"Проверка повторов: всё сказанное в замечании уже есть в замечаниях {names} — "
                                         f"объединено с {target.candidate_id}, цитаты перенесены туда. {reason}", outcome)
            keeper_of[name] = target.candidate_id
            anchors.add(target.candidate_id)
        elif narrow(item, overlap.remainder, "проверка повторов",
                    f"Проверка повторов: общая часть с замечаниями {names} описана там, здесь оставлено только "
                    f"отличие (исходная формулировка — в JSON-результате, поле original_wording). {reason}"):
            outcome.narrowed.append(item)
            anchors.update(other.candidate_id for other in cover)
        else:
            continue
        changed.add(name)
    for link in wire.scope_links:
        check = place_of.get(link.place.strip().strip("[]"))
        if check is None:
            continue
        names = [keeper_of.get(raw.strip(), raw.strip()) for raw in link.items]
        linked = outcome.scope_links.setdefault(check.block_id, [])
        linked += [name for name in dict.fromkeys(names) if name in by_id and name not in linked]
    record.notes.append(f"Объединено замечаний, описывающих ту же проблему: {groups_merged} (цитаты и связи с "
                        "требованиями перенесены в оставшееся замечание).")
    if len(outcome.merged) > groups_merged or outcome.narrowed:
        record.notes.append(f"Частичные повторы: объединено замечаний, целиком повторявших другие, — "
                            f"{len(outcome.merged) - groups_merged}; сокращено до отличающейся части — "
                            f"{len(outcome.narrowed)}.")
    if refused:
        record.notes.append(f"Не объединено по решению программы: {refused} (замечания относятся к разным требованиям).")
    if weaker:
        record.notes.append(f"Не объединено по решению программы: {weaker} (оставшееся замечание было бы слабее: вопрос "
                            "вместо дефекта или непроверенное вместо проверенного).")
    if place_of:
        record.notes.append(f"Связано мест объёма с принятыми замечаниями: {len(outcome.scope_links)} из {len(place_of)}.")
    return outcome
