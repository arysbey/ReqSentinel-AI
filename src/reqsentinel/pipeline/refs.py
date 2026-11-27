"""Internal working identifiers in report text are replaced with references a reader can use.

The model addresses the document by block identifiers ([B033]) and other candidates by working identifiers (C26, R01,
group labels G03/K01); in a report these mean nothing. After numbering, block identifiers become source locations
(«строка 33») and candidate identifiers become the published (F-004) or rejected (X-012) ids. A block reference takes
the case its preposition needs («в строке 33», «из строк 142–144»), and a location word the model already wrote is not
repeated («строка [B190]» → «строка 190»). Verdict names of the method (SUPPORTED, DUPLICATE…) become Russian words. A
token that also occurs in the document text itself is left unchanged, so a document's own codes are never rewritten.
Quotations (evidence spans) are never touched: they are cut from the source.
"""
from __future__ import annotations

import re
from collections.abc import Callable

from ..models import AnalysisRun, Finding

_BLOCK = re.compile(r"(?:\b(?P<word>[А-Яа-яЁё]+)(?P<space>\s+))?\[?\b(?P<id>B\d{3,4})\b\]?")
_CANDIDATE = re.compile(r"\b([CR]\d{2,3})\b")
_GROUP = re.compile(r"(?:\b(?P<word>[Гг]рупп[а-яё]*)\s+)?\b(?P<id>[GK]\d{2})\b")
_TOKEN = re.compile(r"\b[A-Z]\d{2,4}\b")
_VERDICT = re.compile(r"\b(SUPPORTED|DUPLICATE|INSUFFICIENT_EVIDENCE|CONTRADICTED_BY_SOURCE|REQUIRES_CLARIFICATION|NOT_CHECKED)\b")
VERDICT_WORDS = {"SUPPORTED": "«подтверждено»", "DUPLICATE": "«дубликат»", "INSUFFICIENT_EVIDENCE": "«недостаточно доказательств»",
                 "CONTRADICTED_BY_SOURCE": "«опровергнуто текстом»", "REQUIRES_CLARIFICATION": "«нужно уточнение»",
                 "NOT_CHECKED": "«не проверено»"}
# Case of «строка N» / «строки N–M» after a preposition: (one line, a range of lines).
_CASES = {
    **dict.fromkeys(("в", "во", "на", "о", "об", "при"), ("строке", "строках")),
    **dict.fromkeys(("из", "для", "до", "от", "у", "около", "после", "вне", "без", "кроме", "возле", "среди", "напротив",
                     "вместо", "из-за", "помимо"), ("строки", "строк")),
    **dict.fromkeys(("к", "ко", "по", "согласно"), ("строке", "строкам")),
    **dict.fromkeys(("с", "со", "между", "над", "под", "перед", "за"), ("строкой", "строками")),
}
_LINE_WORD = re.compile(r"^(строк[а-яё]*|стр\.?)$", re.IGNORECASE)
_PLAIN_LOCATION = re.compile(r"^(строка|строки) (\d+(?:–\d+)?)$")


def _place(location: str, word: str | None) -> str:
    """`location` as it should read after `word` (the word before the reference, or None)."""
    plain = _PLAIN_LOCATION.match(location)
    if not plain or not word:
        return location
    if _LINE_WORD.match(word):  # «строка [B190]»: the model already wrote the location word
        return plain.group(2)
    case = _CASES.get(word.lower())
    if case is None:
        return location
    return f"{case[0] if plain.group(1) == 'строка' else case[1]} {plain.group(2)}"


def rewriter(run: AnalysisRun) -> Callable[[str | None], str | None]:
    source = "\n".join(block.text for block in run.document.blocks)
    present = set(_TOKEN.findall(source))
    present_words = set(_VERDICT.findall(source))
    locations = {block.id: block.location() for block in run.document.blocks}
    final = {finding.candidate_id: finding.id for finding in [*run.findings, *run.rejected_findings]
             if finding.candidate_id and finding.id}

    def block(match: re.Match) -> str:
        name, word = match.group("id"), match.group("word")
        if name not in locations or name in present:
            return match.group(0)
        place = _place(locations[name], word)
        if word in ("с", "С") and place.startswith("стр"):
            word += "о"  # «со строкой», not «с строкой»
        return (f"{word}{match.group('space')}" if word else "") + place

    def candidate(match: re.Match) -> str:
        name = match.group(1)
        return final[name] if name in final and name not in present else match.group(0)

    def group(match: re.Match) -> str:
        if match.group("id") in present:
            return match.group(0)
        word = match.group("word")
        return f"{word} похожих кандидатов" if word else "группа похожих кандидатов"

    def verdict(match: re.Match) -> str:
        return VERDICT_WORDS[match.group(1)] if match.group(1) not in present_words else match.group(0)

    def rewrite(text: str | None) -> str | None:
        if not text:
            return text
        return _VERDICT.sub(verdict, _GROUP.sub(group, _CANDIDATE.sub(candidate, _BLOCK.sub(block, text))))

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
    if finding.original_wording is not None:
        original = finding.original_wording
        original.title, original.explanation = rewrite(original.title), rewrite(original.explanation)
        original.impact, original.suggestion = rewrite(original.impact), rewrite(original.suggestion)
        original.removed = [rewrite(item) for item in original.removed]
        if original.owner_question is not None:
            question = original.owner_question
            question.question = rewrite(question.question)
            question.why_it_matters = rewrite(question.why_it_matters)
            question.acceptance_scenario = rewrite(question.acceptance_scenario)
            question.options = [rewrite(option) for option in question.options]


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
    for check in run.scope_checks:
        check.note = rewrite(check.note)
    for record in run.passes:
        record.reason = rewrite(record.reason)
        record.notes = [rewrite(note) for note in record.notes]
        record.unconfirmed = [rewrite(item) for item in record.unconfirmed]
    run.passport.incomplete_reasons = [rewrite(reason) for reason in run.passport.incomplete_reasons]
