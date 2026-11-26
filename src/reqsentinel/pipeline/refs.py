"""Internal working identifiers in report text are replaced with references a reader can use.

The model addresses the document by block identifiers ([B033]) and other candidates by working identifiers (C26, R01,
group labels G03/K01); in a report these mean nothing. After numbering, block identifiers become source locations
(«строка 33») and candidate identifiers become the published (F-004) or rejected (X-012) ids. A token that also occurs in
the document text itself is left unchanged, so a document's own codes are never rewritten. Quotations (evidence spans) are
never touched: they are cut from the source.
"""
from __future__ import annotations

import re
from collections.abc import Callable

from ..models import AnalysisRun, Finding

_BLOCK = re.compile(r"\[?\b(B\d{3,4})\b\]?")
_CANDIDATE = re.compile(r"\b([CR]\d{2,3})\b")
_GROUP = re.compile(r"\b([GK]\d{2})\b")
_TOKEN = re.compile(r"\b[A-Z]\d{2,4}\b")


def rewriter(run: AnalysisRun) -> Callable[[str | None], str | None]:
    present = set(_TOKEN.findall("\n".join(block.text for block in run.document.blocks)))
    locations = {block.id: block.location() for block in run.document.blocks}
    final = {finding.candidate_id: finding.id for finding in [*run.findings, *run.rejected_findings]
             if finding.candidate_id and finding.id}

    def block(match: re.Match) -> str:
        name = match.group(1)
        return locations[name] if name in locations and name not in present else match.group(0)

    def candidate(match: re.Match) -> str:
        name = match.group(1)
        return final[name] if name in final and name not in present else match.group(0)

    def group(match: re.Match) -> str:
        return "группа похожих кандидатов" if match.group(1) not in present else match.group(0)

    def rewrite(text: str | None) -> str | None:
        if not text:
            return text
        return _GROUP.sub(group, _CANDIDATE.sub(candidate, _BLOCK.sub(block, text)))

    return rewrite


def _finding(finding: Finding, rewrite) -> None:
    for name in ("title", "explanation", "impact", "suggestion", "inspected_scope", "severity_basis"):
        setattr(finding, name, rewrite(getattr(finding, name)))
    finding.verification_notes = [rewrite(note) for note in finding.verification_notes]
    if finding.owner_question is not None:
        question = finding.owner_question
        question.question = rewrite(question.question)
        question.why_it_matters = rewrite(question.why_it_matters)
        question.acceptance_scenario = rewrite(question.acceptance_scenario)
        question.options = [rewrite(option) for option in question.options]
    if finding.semantic is not None:  # structured identifiers (duplicate_of, candidate_id) stay as recorded
        finding.semantic.reasoning = rewrite(finding.semantic.reasoning)
    for item in finding.merged:
        item.title, item.reason = rewrite(item.title), rewrite(item.reason)


def humanize_references(run: AnalysisRun) -> None:
    """Rewrite model- and code-written text of a finished run in place (findings, assessments, passes, reasons)."""
    rewrite = rewriter(run)
    for finding in [*run.findings, *run.rejected_findings]:
        _finding(finding, rewrite)
    for review in run.reviews:
        for assessment in review.assessments:
            assessment.note = rewrite(assessment.note)
    for assessment in run.set_assessments:
        assessment.note = rewrite(assessment.note)
    for record in run.passes:
        record.reason = rewrite(record.reason)
        record.notes = [rewrite(note) for note in record.notes]
        record.unconfirmed = [rewrite(item) for item in record.unconfirmed]
    run.passport.incomplete_reasons = [rewrite(reason) for reason in run.passport.incomplete_reasons]
