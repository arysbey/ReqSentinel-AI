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

import re

from ..models import (
    Block,
    Document,
    Evidence,
    Finding,
    FindingType,
    MergedCandidate,
    Origin,
    OwnerQuestion,
    Requirement,
    Scope,
    Severity,
    SourceSpan,
    Verification,
)
from ..textnorm import expand_to_markup, expand_to_sentence, locate, normalize
from .extract import span_for
from .wire import WireEvidence, WireFinding, WireOwnerQuestion, WireSetFinding

PAIR_TYPES = {FindingType.CONTRADICTION, FindingType.INCONSISTENCY}

# Stage 5Р. Two findings are one problem only when the same edit of the document fixes both. Code cannot judge that in
# general, but it can refuse the cases that are never one edit: a wording that cannot be measured is fixed by rewriting
# the requirement, a missing element by adding it, a conflict by choosing one of two statements. A common requirement,
# a common place or common words do not make such findings repeats of each other.
_KINDS = {
    "vague": (FindingType.AMBIGUITY, FindingType.UNVERIFIABLE),
    "missing": (FindingType.OMISSION, FindingType.INCOMPLETE, FindingType.TRACEABILITY_GAP),
    "conflict": (FindingType.CONTRADICTION, FindingType.INCONSISTENCY, FindingType.INCORRECT, FindingType.NONCONFORMING,
                 FindingType.INFEASIBLE),
}
KIND_RU = {"vague": "неясная или непроверяемая формулировка", "missing": "отсутствующий элемент",
           "conflict": "конфликт утверждений", "form": "оформление требования"}


def kind_of(finding_type: FindingType) -> str:
    return next((name for name, types in _KINDS.items() if finding_type in types), "form")


INDEPENDENT_KINDS = frozenset({"vague", "missing"})


def same_kind(first: Finding, second: Finding) -> bool:
    """Whether two findings may be one problem as far as their kinds go. Refused is the pair shown to be independent on
    two prospective documents: a wording that cannot be measured or read one way, and a missing element (a requirement
    with no acceptance row, a reference to an absent appendix). Rewriting the wording does not add the element, and
    adding the element does not make the wording measurable. Every other combination is left to the model's judgement
    and the other guards, as before — a rule finding and a model finding about one conflict still merge."""
    return {kind_of(first.type), kind_of(second.type)} != INDEPENDENT_KINDS
MIN_QUOTE = 6  # normalised characters; shorter quotes are accepted only as a whole block or table cell
MIN_FALLBACK_QUOTE = 12  # normalised characters needed before a quote may be re-attached to another block
RUN_WORDS = 5  # stage 5К: words in a row of an inexact quote that must occur verbatim in the cited block
RUN_SHARE = 0.6  # ... and the share of the quote's words that this run must cover
LOW_CONFIDENCE = 0.5


def _specific_enough(block: Block, quote: str) -> bool:
    """A quote must be long enough to identify a place, unless it is the whole block or a whole table cell."""
    normalised = normalize(quote)
    if len(normalised) >= MIN_QUOTE:
        return True
    return normalised == normalize(block.text) or any(normalised == normalize(cell) for cell in block.cells or [])


def _published_span(document: Document, block: Block, found: tuple[int, int]) -> SourceSpan:
    """The printed quote is the full sentence around the match, cut from the source text."""
    start, end = expand_to_sentence(block.text, *found)
    start, end = expand_to_markup(block.text, start, end)
    return span_for(document, block, start, end)


def _verbatim_run(text: str, quote: str) -> tuple[int, int] | None:
    """Stage 5К: the place of the longest run of consecutive words of `quote` that occurs verbatim in `text`, when the
    run has at least RUN_WORDS words and covers RUN_SHARE of the quote. A model that retells the edges of a sentence
    («передаёт в push последние четыре цифры карты…» for «…→ push: передать последние четыре цифры карты…») still points
    at a real place; nothing of its own wording is printed — the published quotation is cut from the source around the
    run. A fabricated fragment has no such run and is rejected as before."""
    tokens = quote.split()
    for size in range(len(tokens) - 1, RUN_WORDS - 1, -1):
        if size < RUN_SHARE * len(tokens):
            break
        for start in range(len(tokens) - size + 1):
            found = locate(text, " ".join(tokens[start:start + size]))
            if found:
                return found
    return None


def verify_evidence(document: Document, item: WireEvidence) -> Evidence:
    block_id = item.block_id.strip().strip("[]")[:60]
    evidence = Evidence(block_id=block_id, claimed_quote=item.quote)
    block = document.block(block_id)
    if block is not None:
        found = locate(block.text, item.quote)
        if found and not _specific_enough(block, item.quote):
            evidence.reason = (f"Цитата из блока {block_id} слишком короткая, чтобы однозначно указывать на место "
                               f"(меньше {MIN_QUOTE} знаков и не целая ячейка или блок).")
            return evidence
        if found:
            evidence.verified, evidence.span = True, _published_span(document, block, found)
            return evidence
    # The fragment is not in the cited block. Accept it only if it occurs in exactly one block of the document.
    if len(normalize(item.quote)) >= MIN_FALLBACK_QUOTE:
        matches = [(candidate, locate(candidate.text, item.quote)) for candidate in document.blocks]
        matches = [(candidate, found) for candidate, found in matches if found]
        if len(matches) == 1:
            candidate, found = matches[0]
            evidence.block_id = candidate.id
            evidence.verified, evidence.span = True, _published_span(document, candidate, found)
            evidence.reason = f"Фрагмент найден в блоке {candidate.id}, а не в указанном моделью {block_id}; ссылка исправлена."
            return evidence
    if block is not None:
        found = _verbatim_run(block.text, item.quote)
        if found:
            evidence.verified, evidence.span = True, _published_span(document, block, found)
            evidence.reason = (f"Цитата модели из блока {block_id} не дословная: в блоке найдена её дословная часть, ссылка "
                               "поставлена на неё; напечатан текст документа, слова модели в отчёт не попали.")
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


ONE_PLACE_NOTE = ("Тип замечания изменён на «неоднозначность»: все его цитаты взяты из одного места документа (одной "
                  "строки или одного блока), а противоречие и несогласованность в отчёте подтверждаются двумя разными "
                  "местами. Замечание говорит о том, что это место нельзя прочитать однозначно.")


def places(finding: Finding) -> int:
    """Stage 5К: different places as the independent audit counts them (`tools/evidence_audit.py`) — different blocks,
    or line ranges of one block that do not overlap. Two sentences of one line are one place. Until 5К the pipeline
    counted different quotations of one block as two places (and let a rule cite one), so a finding it published as a
    contradiction could fail the audit; now one definition serves both."""
    kept: list[SourceSpan] = []
    for span in finding.primary_spans:  # stage 5М: a duplicate's quotation does not give the claim a second place
        def same(other: SourceSpan, span: SourceSpan = span) -> bool:
            if other.block_id != span.block_id:
                return False
            lines = (span.line_start, span.line_end, other.line_start, other.line_end)
            return None in lines or not (span.line_end < other.line_start or other.line_end < span.line_start)

        if not any(same(other) for other in kept):
            kept.append(span)
    return len(kept)


def settle_single_place(finding: Finding) -> bool:
    """A contradiction or inconsistency whose quotations are all in one place states that this place cannot be read
    one way: it is published as an ambiguity, with a note. Returns whether the type was changed."""
    if finding.type not in PAIR_TYPES or places(finding) >= 2:
        return False
    finding.type = FindingType.AMBIGUITY
    if ONE_PLACE_NOTE not in finding.verification_notes:
        finding.verification_notes.append(ONE_PLACE_NOTE)
    return True


BlockOwners = dict[str, list[tuple[str, str]]]  # block id -> [(requirement id, normalised quote of its span)]


def block_owners(requirements: list[Requirement]) -> BlockOwners:
    owners: BlockOwners = {}
    for requirement in requirements:
        for span in requirement.spans:
            owners.setdefault(span.block_id, []).append((requirement.id, normalize(span.quote)))
    return owners


def owners_of(owners: BlockOwners, span: SourceSpan) -> list[str]:
    """Requirements whose own text contains (or is contained in) the cited span; all owners of the block otherwise."""
    entries = owners.get(span.block_id, [])
    quote = normalize(span.quote)
    precise = [req_id for req_id, text in entries if quote in text or text in quote]
    return precise or [req_id for req_id, _ in entries]


def _finalise(document: Document, finding: Finding, requirements: dict[str, Requirement],
              block_owner: BlockOwners) -> Finding:
    notes = finding.verification_notes
    unknown = [req_id for req_id in finding.requirement_ids if req_id not in requirements]
    if unknown:
        notes.append(f"Неизвестные идентификаторы требований отброшены: {', '.join(unknown)}.")
    known = [req_id for req_id in finding.requirement_ids if req_id in requirements]
    for span in finding.verified_spans:  # traceability: requirements that own the cited blocks
        for owner in owners_of(block_owner, span):
            if owner not in known:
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
    if finding.type in PAIR_TYPES and finding.origin is not Origin.RULE and _distinct_places(finding) < 2:
        finding.verification = Verification.REJECTED
        notes.append("Противоречие должно подтверждаться двумя разными местами документа; подтверждено меньше — кандидат не опубликован.")
        return finding
    settle_single_place(finding)  # two quotations of one line, or a rule's single quotation: one place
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
                               block_owner: BlockOwners) -> Finding:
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
        finding.verification = Verification.REJECTED
        finding.verification_notes.append(
            f"Ни одна подтверждённая цитата не относится к тексту требования {requirement.id}: замечание к требованию "
            "должно опираться на его собственную формулировку — кандидат не опубликован.")
    return finding


def out_of_scope_candidate(wire: WireFinding, reason: str) -> Finding:
    """Audit record for an answer the model gave about something it was not asked about."""
    return Finding(
        scope=Scope.REQUIREMENT, criterion=wire.criterion.value, type=wire.type, severity=wire.severity,
        title=" ".join(wire.title.split()), explanation=wire.explanation.strip(),
        requirement_ids=[], evidence=[Evidence(block_id=item.block_id[:60], claimed_quote=item.quote, reason="Не проверялась.")
                                      for item in wire.evidence],
        confidence=wire.confidence, verification=Verification.REJECTED, verification_notes=[reason],
    )


def verify_set_finding(document: Document, wire: WireSetFinding, requirements: dict[str, Requirement],
                       block_owner: BlockOwners) -> Finding:
    finding = Finding(
        scope=Scope.SET, criterion=wire.criterion.value, type=wire.type, severity=wire.severity,
        title=" ".join(wire.title.split()), explanation=wire.explanation.strip(), impact=wire.impact.strip() or None,
        suggestion=wire.suggestion.strip() or None, requirement_ids=[req_id.strip() for req_id in wire.requirement_ids],
        evidence=[verify_evidence(document, item) for item in wire.evidence],
        inspected_scope=(wire.inspected_scope or "").strip() or None,
        owner_question=_question(wire.owner_question, wire.impact), confidence=wire.confidence,
    )
    return _finalise(document, finding, requirements, block_owner)


def rule_finding(document: Document, candidate, requirements: dict[str, Requirement], block_owner: BlockOwners) -> Finding:
    """A rule candidate passes the same anchor verification as a model candidate (its quotes are source substrings)."""
    finding = Finding(
        scope=candidate.scope, criterion=candidate.criterion, type=candidate.type, severity=Severity.MINOR,
        title=candidate.title, explanation=candidate.explanation, impact=candidate.impact_text,
        suggestion=candidate.suggestion, requirement_ids=list(candidate.requirement_ids),
        evidence=[verify_evidence(document, WireEvidence(block_id=block_id, quote=quote)) for block_id, quote in candidate.evidence],
        origin=Origin.RULE, rule_id=candidate.rule_id, category=candidate.category, impact_flags=candidate.impact,
    )
    if candidate.reference:
        finding.verification_notes.append(f"Источник правила: {candidate.reference}.")
    return _finalise(document, finding, requirements, block_owner)


FAMILY = {
    FindingType.CONTRADICTION: "conflict", FindingType.INCONSISTENCY: "conflict",
    FindingType.OMISSION: "missing", FindingType.INCOMPLETE: "missing", FindingType.TRACEABILITY_GAP: "missing",
    FindingType.AMBIGUITY: "vague", FindingType.UNVERIFIABLE: "vague",
    FindingType.NOT_SINGULAR: "structure", FindingType.NONCONFORMING: "structure", FindingType.REDUNDANCY: "structure",
    FindingType.TERMINOLOGY: "structure",
    FindingType.DESIGN_CONSTRAINT: "design", FindingType.INFEASIBLE: "design", FindingType.INCORRECT: "design",
    FindingType.UNNECESSARY: "design", FindingType.OTHER: "other",
}
_CATEGORY_RANK = {"defect": 0, "question": 1, "recommendation": 2}


_TITLE_WORD = re.compile(r"\w{3,}", re.UNICODE)
TITLE_OVERLAP = 0.5


def _title_words(title: str) -> frozenset[str]:
    return frozenset(word.casefold().replace("ё", "е") for word in _TITLE_WORD.findall(title))


def _loose_match(first: tuple, second: tuple) -> bool:
    """Same criterion, same type and the same set of verified blocks; one block is enough only if the titles also overlap.

    Two different problems that cite one and the same block («no timeout» and «no retry» on one rule) are not merged.
    """
    (criterion_a, type_a, blocks_a, words_a), (criterion_b, type_b, blocks_b, words_b) = first, second
    if (criterion_a, type_a, blocks_a) != (criterion_b, type_b, blocks_b):
        return False
    if len(blocks_a) >= 2:
        return True
    union = words_a | words_b
    return bool(union) and len(words_a & words_b) / len(union) >= TITLE_OVERLAP


def absorb(target: Finding, other: Finding, reason: str) -> None:
    """Fold `other` into `target` without losing evidence: its verified quotations that `target` lacks are carried over and
    it is recorded in `target.merged`. Requirement ids are united only for set-level targets — a requirement-level finding
    stays about its own requirement (the absorbed ids remain visible in `merged` and count for status settlement)."""
    have = {(span.block_id, normalize(span.quote)) for span in target.verified_spans}
    for item in other.evidence:
        if item.verified and item.span is not None and (item.span.block_id, normalize(item.span.quote)) not in have:
            copy = item.model_copy(deep=True)
            # stage 5М: carried over for provenance, never presented as proof of the kept claim (`Finding.primary_spans`)
            copy.inherited_from = item.inherited_from or other.candidate_id or other.id or other.rule_id or "объединённый повтор"
            target.evidence.append(copy)
            have.add((item.span.block_id, normalize(item.span.quote)))
    if target.scope is Scope.SET:
        target.requirement_ids = sorted(dict.fromkeys([*target.requirement_ids, *other.requirement_ids]))
    target.merged.append(MergedCandidate(
        candidate_id=other.candidate_id, title=other.title, scope=other.scope, criterion=other.criterion, type=other.type,
        found_by=other.found_by or other.rule_id, requirement_ids=list(other.requirement_ids), reason=reason))
    target.merged.extend(other.merged)
    other.merged = []


def deduplicate(findings: list[Finding]) -> tuple[list[Finding], list[Finding]]:
    """Merge candidates that make the same claim about the same places. Returns (kept, dropped duplicates).

    Same claim = (1) same criterion and defect type about the same quoted places, or (2) for set-level items,
    the same criterion and type about the same set of blocks (at least two blocks, or one block and similar titles).
    The pipeline and the single-pass baseline use this one rule, so their counts are comparable.
    """
    rank = {Severity.CRITICAL: 0, Severity.MAJOR: 1, Severity.MINOR: 2, Severity.INFO: 3}
    kept: list[Finding] = []
    keys: list[tuple[tuple, tuple | None]] = []
    dropped: list[Finding] = []
    for finding in findings:
        exact = (finding.scope, finding.criterion, finding.type,
                 tuple(sorted({(span.block_id, normalize(span.quote)) for span in finding.verified_spans})),
                 tuple(finding.requirement_ids) if finding.scope is Scope.REQUIREMENT else ())
        blocks = tuple(sorted({span.block_id for span in finding.verified_spans}))
        loose = (finding.criterion, finding.type, blocks, _title_words(finding.title)) \
            if finding.scope is Scope.SET and len(blocks) >= 1 else None
        match = next((index for index, (other_exact, other_loose) in enumerate(keys)
                      if other_exact == exact or (loose is not None and other_loose is not None and _loose_match(loose, other_loose))),
                     None)
        if match is None:
            kept.append(finding)
            keys.append((exact, loose))
            continue
        current = kept[match]

        def order(item: Finding):
            return (_CATEGORY_RANK[item.category.value], rank[item.severity], item.origin is not Origin.RULE)

        better, worse = (finding, current) if order(finding) < order(current) else (current, finding)
        better.requirement_ids = sorted(dict.fromkeys([*better.requirement_ids, *worse.requirement_ids]))
        absorb(better, worse, "совпадают критерий, вид дефекта и места документа")
        worse.verification = Verification.REJECTED
        worse.duplicate = True
        worse.verification_notes.append(f"Дубликат: то же замечание по тем же местам документа, что и «{better.title}»; "
                                        "его цитаты перенесены туда, итог проверки у них общий.")
        kept[match] = better
        dropped.append(worse)
    return kept, dropped
