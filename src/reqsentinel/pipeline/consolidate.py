"""Repeat check over the items accepted for publication: one request, no document text.

Separate checks (per requirement, per set pass, critic batches) can accept the same problem twice when it is cited at
different places. The model is shown only the accepted items (claim, category, places, short quotations) and names the
sets that state the same problem; code refuses to merge items tied to different requirements with no common block or
requirement (different obligations, critic.near_places), and carries every quotation and requirement link over
(verify.absorb). Code, not the model, chooses which item stays: a defect never folds into a question and a checked item
never folds into an unchecked one. Nothing is merged when the request fails — the items stay published as they are.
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
    SemanticCheck,
    SemanticVerdict,
    Severity,
)
from ..textnorm import shorten
from .critic import STOP_ERRORS, _inert, near_places, place_index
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
    error: ReqSentinelError | None = None


def _line(document: Document, finding: Finding) -> str:
    locations = sorted({document.block(span.block_id).location() for span in finding.verified_spans
                        if document.block(span.block_id) is not None})
    quotes = "; ".join(f"«{shorten(span.quote, 90)}»" for span in finding.verified_spans[:3])
    return (f"[{finding.candidate_id}] {finding.category.value} | {finding.title} | {shorten(finding.explanation or '', 320)} | "
            f"места: {', '.join(locations) or '—'} | цитаты: {quotes or '—'}")


def _rank(finding: Finding, preferred: str) -> tuple:
    verdict = 0 if finding.origin is Origin.RULE and finding.semantic and finding.semantic.method == "rule" \
        else _VERDICT.get(finding.semantic.verdict if finding.semantic else SemanticVerdict.NOT_CHECKED, 2)
    return (_CATEGORY[finding.category], verdict, _SEVERITY[finding.severity], finding.candidate_id != preferred,
            -len(finding.verified_spans))


def consolidate(client: StructuredClient, document: Document, published: list[Finding],
                stop_before: bool = False) -> ConsolidationOutcome:
    eligible = [finding for finding in published if finding.category is not Category.RECOMMENDATION and finding.candidate_id]
    record = AnalysisPass(id="consolidate", title=TITLE, method="llm+rules", status=PassStatus.DONE, stage="consolidate",
                          unit_name="принятых замечаний", units_total=len(eligible), units_checked=0)
    outcome = ConsolidationOutcome(record)
    if len(eligible) < 2:
        record.status, record.reason = PassStatus.NOT_APPLICABLE, "Меньше двух принятых замечаний — сравнивать нечего."
        return outcome
    if stop_before:
        record.status, record.reason = PassStatus.SKIPPED, "Не выполнялся: обращения к модели остановлены."
        return outcome
    shown = eligible[:MAX_ITEMS]
    if len(eligible) > len(shown):
        record.notes.append(f"Сравнивались {len(shown)} из {len(eligible)} замечаний; остальные на повторы не проверялись.")
        record.unconfirmed = [f"{len(eligible) - len(shown)} замечаний сверх лимита {MAX_ITEMS}"]
    try:
        wire = client.call("consolidate", SYSTEM, consolidate_prompt([_line(document, item) for item in shown]),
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
    refused = 0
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
            if keeper.owner_question is None and other.owner_question is not None:
                keeper.owner_question = other.owner_question
            absorb(keeper, other, f"проверка повторов: {_inert(shorten(reason, 200))}")
            other.duplicate = True
            other.semantic = SemanticCheck(verdict=SemanticVerdict.DUPLICATE, method="llm_consolidate",
                                           reasoning=reason, duplicate_of=keeper.candidate_id)
            other.verification_notes.append(f"Проверка повторов: та же проблема, что в замечании {keeper.candidate_id}, — "
                                            f"объединено, цитаты перенесены туда. {reason}")
            used.add(other.candidate_id)
            outcome.merged.append(other)
        used.add(keeper.candidate_id)
    record.notes.append(f"Объединено замечаний, описывающих ту же проблему: {len(outcome.merged)} (цитаты и связи с "
                        "требованиями перенесены в оставшееся замечание).")
    if refused:
        record.notes.append(f"Не объединено по решению программы: {refused} (замечания относятся к разным требованиям).")
    return outcome
