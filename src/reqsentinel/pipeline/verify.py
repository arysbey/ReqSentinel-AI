"""Evidence verification: a candidate finding is published only if its citations exist in the source.

Deterministic checks performed here:
1. the cited block exists;
2. the quoted fragment is found inside that block (markup, whitespace and typography are neutralised);
3. the published quote is cut from the source text — the model's wording is never printed as a citation;
4. referenced requirement identifiers exist;
5. contradictions and inconsistencies keep at least two verified citations at different places;
6. omissions keep a verified anchor and an inspected scope.
Candidates that fail are kept in the audit list with the reason and are not published as defects.
"""
from __future__ import annotations

from ..models import (
    Document,
    Evidence,
    Finding,
    FindingType,
    OwnerQuestion,
    Requirement,
    Scope,
    Severity,
    Verification,
)
from ..textnorm import expand_to_markup, locate, normalize
from .extract import span_for
from .wire import WireEvidence, WireFinding, WireOwnerQuestion, WireSetFinding

PAIR_TYPES = {FindingType.CONTRADICTION, FindingType.INCONSISTENCY}
MIN_FALLBACK_QUOTE = 12  # normalised characters needed before a quote may be re-attached to another block
LOW_CONFIDENCE = 0.5


def verify_evidence(document: Document, item: WireEvidence) -> Evidence:
    block_id = item.block_id.strip().strip("[]")
    evidence = Evidence(block_id=block_id, claimed_quote=item.quote)
    block = document.block(block_id)
    if block is not None:
        found = locate(block.text, item.quote)
        if found:
            start, end = expand_to_markup(block.text, *found)
            evidence.verified, evidence.span = True, span_for(document, block, start, end)
            return evidence
    # The fragment is not in the cited block. Accept it only if it occurs in exactly one block of the document.
    if len(normalize(item.quote)) >= MIN_FALLBACK_QUOTE:
        matches = [(candidate, locate(candidate.text, item.quote)) for candidate in document.blocks]
        matches = [(candidate, found) for candidate, found in matches if found]
        if len(matches) == 1:
            candidate, found = matches[0]
            start, end = expand_to_markup(candidate.text, *found)
            evidence.block_id = candidate.id
            evidence.verified, evidence.span = True, span_for(document, candidate, start, end)
            evidence.reason = f"Фрагмент найден в блоке {candidate.id}, а не в указанном моделью {block_id}; ссылка исправлена."
            return evidence
    evidence.reason = (f"Блок {block_id} отсутствует в документе." if block is None
                       else f"Фрагмент не найден в блоке {block_id}.")
    return evidence


def _question(wire: WireOwnerQuestion | None, impact: str) -> OwnerQuestion | None:
    if wire is None:
        return None
    return OwnerQuestion(question=wire.question.strip(), why_it_matters=impact.strip() or None,
                         options=[option.strip() for option in wire.options if option.strip()],
                         acceptance_scenario=(wire.acceptance_scenario or "").strip() or None)


def _distinct_places(finding: Finding) -> int:
    seen: list[tuple[str, str]] = []
    for span in finding.verified_spans:
        key = (span.block_id, normalize(span.quote))
        if not any(key[0] == other[0] and (key[1] in other[1] or other[1] in key[1]) for other in seen):
            seen.append(key)
    return len(seen)


def _finalise(document: Document, finding: Finding, requirements: dict[str, Requirement],
              block_owner: dict[str, str]) -> Finding:
    notes = finding.verification_notes
    unknown = [req_id for req_id in finding.requirement_ids if req_id not in requirements]
    if unknown:
        notes.append(f"Неизвестные идентификаторы требований отброшены: {', '.join(unknown)}.")
    known = [req_id for req_id in finding.requirement_ids if req_id in requirements]
    for span in finding.verified_spans:  # traceability: requirements that own the cited blocks
        owner = block_owner.get(span.block_id)
        if owner and owner not in known:
            known.append(owner)
    finding.requirement_ids = sorted(dict.fromkeys(known))
    for item in finding.evidence:
        if item.reason:
            notes.append(item.reason)

    verified = len(finding.verified_spans)
    total = len(finding.evidence)
    if verified == 0:
        finding.verification = Verification.REJECTED
        notes.append("Ни одна цитата не подтверждена исходным текстом — кандидат не опубликован.")
        return finding
    if finding.scope is Scope.REQUIREMENT and not finding.requirement_ids:
        finding.verification = Verification.REJECTED
        notes.append("Требование, к которому относится замечание, не найдено — кандидат не опубликован.")
        return finding
    if finding.type in PAIR_TYPES and _distinct_places(finding) < 2:
        finding.verification = Verification.REJECTED
        notes.append("Противоречие должно подтверждаться двумя разными местами документа; подтверждено меньше — кандидат не опубликован.")
        return finding
    if finding.type is FindingType.OMISSION and not (finding.inspected_scope or "").strip():
        finding.inspected_scope = f"Документ целиком ({len(document.blocks)} блоков)."
    finding.verification = Verification.VERIFIED if verified == total else Verification.PARTIAL
    if finding.verification is Verification.PARTIAL:
        notes.append(f"Подтверждено цитат: {verified} из {total}; неподтверждённые в отчёт не включены.")
    capped = finding.verification is Verification.PARTIAL or (finding.confidence is not None and finding.confidence < LOW_CONFIDENCE)
    if capped and finding.severity is Severity.CRITICAL:
        finding.severity = Severity.MAJOR
        notes.append("Критичность снижена до «существенная»: низкая уверенность или частичное подтверждение.")
    return finding


def verify_requirement_finding(document: Document, wire: WireFinding, requirements: dict[str, Requirement],
                               block_owner: dict[str, str]) -> Finding:
    finding = Finding(
        scope=Scope.REQUIREMENT, criterion=wire.criterion.value, type=wire.type, severity=wire.severity,
        title=" ".join(wire.title.split()), explanation=wire.explanation.strip(), impact=wire.impact.strip() or None,
        suggestion=wire.suggestion.strip() or None, requirement_ids=[wire.requirement_id.strip()],
        evidence=[verify_evidence(document, item) for item in wire.evidence],
        owner_question=_question(wire.owner_question, wire.impact), confidence=wire.confidence,
    )
    requirement = requirements.get(wire.requirement_id.strip())
    if requirement is None:
        finding.requirement_ids = []
        finding.verification_notes.append(f"Требование {wire.requirement_id} не существует.")
        return _finalise(document, finding, requirements, {})
    finding = _finalise(document, finding, requirements, {})
    finding.requirement_ids = [requirement.id]
    if finding.published and not any(span.block_id in requirement.block_ids for span in finding.verified_spans):
        finding.verification_notes.append("Цитаты взяты не из текста самого требования, а из других мест документа.")
    return finding


def verify_set_finding(document: Document, wire: WireSetFinding, requirements: dict[str, Requirement],
                       block_owner: dict[str, str]) -> Finding:
    finding = Finding(
        scope=Scope.SET, criterion=wire.criterion.value, type=wire.type, severity=wire.severity,
        title=" ".join(wire.title.split()), explanation=wire.explanation.strip(), impact=wire.impact.strip() or None,
        suggestion=wire.suggestion.strip() or None, requirement_ids=[req_id.strip() for req_id in wire.requirement_ids],
        evidence=[verify_evidence(document, item) for item in wire.evidence],
        inspected_scope=(wire.inspected_scope or "").strip() or None,
        owner_question=_question(wire.owner_question, wire.impact), confidence=wire.confidence,
    )
    return _finalise(document, finding, requirements, block_owner)


def deduplicate(findings: list[Finding]) -> tuple[list[Finding], list[Finding]]:
    """Merge candidates that make the same claim about the same places. Returns (kept, dropped duplicates)."""
    rank = {Severity.CRITICAL: 0, Severity.MAJOR: 1, Severity.MINOR: 2, Severity.INFO: 3}
    kept: dict[tuple, Finding] = {}
    dropped: list[Finding] = []
    for finding in findings:
        key = (finding.scope, finding.criterion, tuple(sorted({span.block_id for span in finding.verified_spans})),
               tuple(finding.requirement_ids) if finding.scope is Scope.REQUIREMENT else ())
        current = kept.get(key)
        if current is None:
            kept[key] = finding
            continue
        better, worse = (finding, current) if rank[finding.severity] < rank[current.severity] else (current, finding)
        better.requirement_ids = sorted(dict.fromkeys([*better.requirement_ids, *worse.requirement_ids]))
        worse.verification = Verification.REJECTED
        worse.verification_notes.append(f"Дубликат: то же замечание по тем же местам документа уже учтено («{better.title}»).")
        kept[key] = better
        dropped.append(worse)
    return list(kept.values()), dropped
