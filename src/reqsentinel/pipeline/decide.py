"""Counts and the readiness gate. Everything here is computed from validated results — nothing is model-authored.

Readiness methodology (documented in docs/ARCHITECTURE.md and printed in the report):
- INCOMPLETE_ANALYSIS — part of the input or of the analysis is missing (unreadable pages, a stage or pass that
  did not run, requirements without an assessment, semantic check missing for many candidates). No claim is made.
- NOT_READY — at least one verified CRITICAL defect (severity computed by code from impact facts).
- READY_WITH_CONDITIONS — no critical defects, but at least one of: a major defect; an open question for the owner;
  a published item that was not semantically checked; a model doubt that could not be checked at all (a candidate
  whose citation was not found, or a FAIL/UNCERTAIN status without a finding); a coverage gap (`coverage_gaps`:
  required units of a set pass not confirmed, content blocks left unclassified, obligations outside requirements).
- READY — only minor defects and recommendations, or nothing; candidates refuted by the semantic check do not block.
"""
from __future__ import annotations

import re
from collections import Counter

from ..models import (
    CONFIRMED,
    AnalysisPass,
    AnalysisRun,
    Assurance,
    BlockKind,
    BlockRole,
    Category,
    Finding,
    PassStatus,
    Readiness,
    ReadinessDecision,
    Scope,
    ScopeCheck,
    SemanticVerdict,
    Severity,
    Status,
    Summary,
)
from .severity import serious_consequence

SEVERITY_ORDER = {Severity.CRITICAL: 0, Severity.MAJOR: 1, Severity.MINOR: 2, Severity.INFO: 3}
CATEGORY_ORDER = {Category.DEFECT: 0, Category.QUESTION: 1, Category.RECOMMENDATION: 2}
FIX_FIRST_LIMIT = 10


def order_and_number(document, findings: list[Finding]) -> list[Finding]:
    position = {block.id: index for index, block in enumerate(document.blocks)}

    def key(finding: Finding):
        first = min((position.get(span.block_id, len(position)) for span in finding.verified_spans), default=len(position))
        return (CATEGORY_ORDER[finding.category], SEVERITY_ORDER[finding.severity], 0 if finding.scope is Scope.SET else 1,
                first, finding.title)

    ordered = sorted(findings, key=key)
    for number, finding in enumerate(ordered, start=1):
        finding.id = f"F-{number:03d}"
    return ordered


_QUESTION_WORD = re.compile(r"\w{4,}", re.UNICODE)
SAME_QUESTION = 0.5  # word overlap above which two owner questions about a common place are one decision


def _question_words(finding: Finding) -> frozenset[str]:
    text = finding.owner_question.question if finding.owner_question else finding.title
    return frozenset(word.casefold().replace("ё", "е")[:6] for word in _QUESTION_WORD.findall(text))


def _same_decision(first: Finding, second: Finding) -> bool:
    """Two owner questions are one decision when their words overlap and they concern a common place of the document."""
    a, b = _question_words(first), _question_words(second)
    overlap = len(a & b) / len(a | b) if a | b else 0.0
    shared = {span.block_id for span in first.verified_spans} & {span.block_id for span in second.verified_spans}
    return (overlap >= SAME_QUESTION and bool(shared)) or overlap >= 0.8


def consequence_weight(finding: Finding) -> int:
    """Order within one severity: how much of the business the consequence reaches (from the impact facts)."""
    impact = finding.impact_flags
    if impact is None:
        return 0
    weight = (4 * impact.core_business_flow + 3 * impact.customer_or_money_impact + 2 * impact.conflicting_obligations
              + impact.blocks_implementation + impact.blocks_testing)
    edge = impact.boundary_only and not serious_consequence(impact)
    return weight - 3 * edge - 4 * impact.non_behavioural - 2 * impact.local_wording_only


def decision_queue(findings: list[Finding]) -> list[tuple[Finding, list[Finding]]]:
    """Everything the document owner has to act on — every published defect (to fix) and question (to decide) — by
    importance: severity, then the reach of the consequence, then defect before question, then report order. A question
    that repeats an earlier one about the same place is listed under it, not as a new item."""
    items = [finding for finding in findings if finding.category in (Category.QUESTION, Category.DEFECT)]
    position = {id(finding): index for index, finding in enumerate(findings)}
    items.sort(key=lambda finding: (SEVERITY_ORDER[finding.severity], -consequence_weight(finding),
                                    CATEGORY_ORDER[finding.category], position[id(finding)]))
    queue: list[tuple[Finding, list[Finding]]] = []
    for finding in items:
        entry = next((entry for entry in queue if _same_decision(entry[0], finding)), None)
        if entry is None:
            queue.append((finding, []))
        else:
            entry[1].append(finding)
    return queue


def _blocks_of(finding: Finding, claimed: bool = False) -> set[str]:
    blocks = {span.block_id for span in finding.verified_spans}
    if claimed:
        blocks |= {item.block_id.strip().strip("[]") for item in finding.evidence}
    return blocks


SCOPE_KINDS = ("confirmed", "question", "unverified", "recommendation")  # strongest first


def scope_kind(finding: Finding) -> str:
    """What a published item establishes about a scope place. Only a defect proven by a rule or supported by the critic
    confirms a gap; an owner question leaves it open, a candidate without a semantic verdict leaves it unverified."""
    if finding.assurance is Assurance.UNVERIFIED:
        return "unverified"
    verdict = finding.semantic.verdict if finding.semantic else None
    if finding.category is Category.DEFECT and finding.assurance in CONFIRMED and verdict is SemanticVerdict.SUPPORTED:
        return "confirmed"
    if finding.category is Category.QUESTION or verdict is SemanticVerdict.REQUIRES_CLARIFICATION:
        return "question"
    return "recommendation"


def scope_strongest(check: ScopeCheck) -> str | None:
    """The strongest kind among the place's items; an item of unknown kind (a result written before stage 5Ж, or an id
    missing from the map) counts as unverified, never as confirmed."""
    kinds = {check.finding_kinds.get(name, "unverified") for name in check.finding_ids}
    return next((kind for kind in SCOPE_KINDS if kind in kinds), None)


_GAP_OUTCOME = {"confirmed": "gap_confirmed", "question": "gap_question", "unverified": "gap_unverified",
                "recommendation": "gap_recommendation"}
_COVERED_OUTCOME = {"confirmed": "covered_with_findings", "question": "covered_with_question",
                    "unverified": "covered_with_unverified", "recommendation": "covered_with_recommendation"}


def scope_outcome(check: ScopeCheck) -> str:
    """The final state of a scope place after every check: the pass's first answer reconciled with what was published
    and what the critic rejected, so the table never calls a refuted gap a gap or a place with findings "covered".
    Stage 5Ж: a gap is confirmed only by a confirmed defect; an open question or an unverified candidate about the place
    gives its own outcome, so neither is read as a proven gap."""
    if check.status == "not_answered":
        return "not_answered"
    strongest = scope_strongest(check)
    if check.status == "not_needed" or check.applicable == "no":
        return "not_needed_with_findings" if strongest else "not_needed"
    if check.status == "gap":
        if strongest:
            return _GAP_OUTCOME[strongest]
        return "gap_refuted" if check.rejected_ids else "gap_unreported"
    return _COVERED_OUTCOME[strongest] if strongest else "covered"


def settle_scope(run: AnalysisRun, links: dict[str, list[str]] | None = None) -> None:
    """Link every scope place to the published items about it (citing it, or linked to its topic by the repeat check,
    through the item a candidate was merged into) and to the rejected candidates citing it; then compute its outcome."""
    holder: dict[str, Finding] = {}
    for finding in run.findings:
        if finding.candidate_id:
            holder.setdefault(finding.candidate_id, finding)
        for item in finding.merged:
            if item.candidate_id:
                holder.setdefault(item.candidate_id, finding)
    order = {id(finding): index for index, finding in enumerate(run.findings)}
    for check in run.scope_checks:
        found = [finding for finding in run.findings if check.block_id in _blocks_of(finding)]
        found += [holder[name] for name in (links or {}).get(check.block_id, []) if name in holder]
        unique = sorted({id(finding): finding for finding in found}.values(), key=lambda finding: order[id(finding)])
        check.finding_ids = [finding.id for finding in unique]
        check.finding_kinds = {finding.id: scope_kind(finding) for finding in unique}
        check.rejected_ids = [finding.id for finding in run.rejected_findings if not finding.duplicate
                              and finding.hypothesis_of is None and check.block_id in _blocks_of(finding, claimed=True)]
        check.outcome = scope_outcome(check)


def duplicate_holder(run: AnalysisRun, finding: Finding) -> Finding | None:
    """The item a merged duplicate ended up in: the one whose `merged` list records it, else the item its duplicate
    verdict names (followed while that one is itself a merged duplicate)."""
    everything = [*run.findings, *run.rejected_findings]
    by_candidate = {item.candidate_id: item for item in everything if item.candidate_id}
    current, seen = finding, set()
    while id(current) not in seen:
        seen.add(id(current))
        holder = next((item for item in everything if item is not current and any(
            (merged.candidate_id and merged.candidate_id == current.candidate_id)
            or (not merged.candidate_id and (merged.title, merged.found_by) == (current.title, current.found_by))
            for merged in item.merged)), None)
        if holder is None and current.semantic is not None and current.semantic.duplicate_of:
            holder = by_candidate.get(current.semantic.duplicate_of)
        if holder is None or holder is current:
            return None if current is finding else current
        if not holder.duplicate or any(holder is item for item in run.findings):
            return holder
        current = holder
    return None


def defects(run: AnalysisRun) -> list[Finding]:
    return [finding for finding in run.findings if finding.category is Category.DEFECT]


def summarise(run: AnalysisRun) -> Summary:
    found = defects(run)
    candidates = [finding for finding in [*run.findings, *run.rejected_findings] if finding.hypothesis_of is None]
    with_violations = {req_id for finding in found
                       for req_id in [*finding.requirement_ids, *(rid for item in finding.merged for rid in item.requirement_ids)]}
    tokens = [record.total_tokens for record in run.llm_calls if not record.failed]
    return Summary(
        requirements_total=len(run.requirements),
        requirements_with_violations=len(with_violations & {requirement.id for requirement in run.requirements}),
        findings_total=len(found),
        defects_established=sum(finding.assurance is Assurance.ESTABLISHED_BY_RULE for finding in found),
        defects_critic_supported=sum(finding.assurance is Assurance.CRITIC_SUPPORTED for finding in found),
        defects_unverified=sum(finding.assurance is Assurance.UNVERIFIED for finding in found),
        questions_total=sum(finding.category is Category.QUESTION for finding in run.findings),
        recommendations_total=sum(finding.category is Category.RECOMMENDATION for finding in run.findings),
        findings_by_severity=dict(Counter(finding.severity.value for finding in found)),
        findings_by_type=dict(Counter(finding.type.value for finding in found)),
        findings_requirement_scope=sum(finding.scope is Scope.REQUIREMENT for finding in found),
        findings_set_scope=sum(finding.scope is Scope.SET for finding in found),
        critical_finding_ids=[finding.id for finding in found if finding.severity is Severity.CRITICAL],
        candidates_total=len(candidates),
        candidates_rejected=sum(not finding.duplicate and finding.hypothesis_of is None for finding in run.rejected_findings),
        hypotheses_total=sum(finding.hypothesis_of is not None for finding in run.rejected_findings),
        candidates_merged=sum(finding.duplicate for finding in run.rejected_findings),
        evidence_total=sum(len(finding.evidence) for finding in candidates),
        evidence_verified=sum(len(finding.verified_spans) for finding in candidates),
        blocks_total=len(run.document.blocks),
        blocks_in_requirements=sum(role is BlockRole.REQUIREMENT for role in run.block_roles.values()),
        blocks_unclassified=sum(role is BlockRole.UNCLASSIFIED for role in run.block_roles.values()),
        llm_requests=sum(record.attempts for record in run.llm_calls),
        llm_total_tokens=None if any(value is None for value in tokens) else sum(tokens),
    )


GAP_ITEMS_SHOWN = 8


def unit_breakdown(record: AnalysisPass) -> str:
    """The units a pass did not check, by cause (stage 5Ж): given to the model and not answered, lost to a failed
    request, or not sent at all (beyond a per-request limit). Empty when the pass does not count causes."""
    if record.units_total is None or record.units_checked is None or (
            record.units_failed is None and record.units_excluded is None):
        return ""
    failed, excluded = record.units_failed or 0, record.units_excluded or 0
    unanswered = max(record.units_total - record.units_checked - failed - excluded, 0)
    parts = [f"без ответа модели — {unanswered}" if unanswered else "",
             f"сбой запроса — {failed}" if failed else "",
             f"не передано модели сверх лимита — {excluded}" if excluded else ""]
    return "; ".join(part for part in parts if part)


def pass_reach(record: AnalysisPass) -> str:
    """The coverage cell of the pass table, the same in every report format."""
    if record.units_total is None or not record.unit_name:
        return "—"
    causes = unit_breakdown(record)
    return f"{record.units_checked} из {record.units_total} {record.unit_name}" + (f" ({causes})" if causes else "")


def coverage_gaps(run: AnalysisRun) -> list[str]:
    """Analysis gaps that forbid an unconditional READY even when nothing was found.

    - set passes whose answer did not confirm every required unit (pairs, logic dimensions, interface aspects, set or
      acceptance criteria) — a schema-valid but incomplete answer;
    - content blocks the model classified as neither requirement nor supporting text (below the INCOMPLETE threshold
      of the pipeline, but still unexamined text);
    - sentences with obligation wording that no extracted requirement covers.
    """
    gaps: list[str] = []
    for record in run.passes:
        if not record.id.startswith("set_") or record.status is not PassStatus.DONE:
            continue
        partial = bool(record.units_total and record.units_checked is not None and record.units_checked < record.units_total)
        if not partial and not record.unconfirmed:
            continue
        causes = unit_breakdown(record)
        head = (f"Модель подтвердила проверку {record.units_checked} из {record.units_total} {record.unit_name or 'единиц'} "
                f"на этапе «{record.title}»{f' ({causes})' if causes else ''}" if partial else
                f"На этапе «{record.title}» модель не подтвердила часть обязательной проверки")
        more = len(record.unconfirmed) - GAP_ITEMS_SHOWN
        tail = (f"; не подтверждено: {', '.join(record.unconfirmed[:GAP_ITEMS_SHOWN])}{f' и ещё {more}' if more > 0 else ''}"
                if record.unconfirmed else "")
        gaps.append(f"{head}{tail}. Эти места должен просмотреть человек.")
    unclassified = sum(role is BlockRole.UNCLASSIFIED for role in run.block_roles.values())
    if unclassified:
        content = sum(block.kind is not BlockKind.HEADING and not block.is_blank for block in run.document.blocks)
        gaps.append(f"Модель не отнесла {unclassified} из {content} содержательных блоков ни к требованиям, ни к "
                    "вспомогательному тексту: эти блоки не проверялись по критериям качества (раздел «Покрытие анализа»).")
    if run.uncovered_normative:
        gaps.append(f"{len(run.uncovered_normative)} нормативных фрагментов не выделены как требования и не проверялись "
                    "по критериям качества (раздел «Покрытие анализа»).")
    return gaps


def unchecked_critical(run: AnalysisRun) -> list[Finding]:
    """Published items without a semantic verdict that their finder proposed as critical (model_severity). An item the
    critic checked and supported only in part (`unconfirmed_parts`) is not pending a check: the part that could have made
    it critical was not supported, so it does not hold the verdict back (stage 5И)."""
    return [finding for finding in run.findings if finding.assurance is Assurance.UNVERIFIED
            and not finding.unconfirmed_parts and finding.category is not Category.RECOMMENDATION
            and (finding.model_severity or finding.severity) is Severity.CRITICAL]


def decide(run: AnalysisRun) -> ReadinessDecision:
    found = defects(run)
    critical = [finding for finding in found if finding.severity is Severity.CRITICAL]
    major = [finding for finding in found if finding.severity is Severity.MAJOR]
    questions = [finding for finding in run.findings if finding.category is Category.QUESTION]
    urgent = [finding for finding in questions if finding.severity in (Severity.CRITICAL, Severity.MAJOR)]
    fix_first = [finding.id for finding in [*critical, *major, *urgent]][:FIX_FIRST_LIMIT]
    if run.passport.incomplete_reasons:
        return ReadinessDecision(
            verdict=Readiness.INCOMPLETE,
            reasons=["Анализ выполнен не полностью, поэтому вывод о готовности не делается.", *run.passport.incomplete_reasons],
            fix_first=fix_first,
        )
    if not run.requirements:
        return ReadinessDecision(verdict=Readiness.NOT_READY, fix_first=fix_first,
                                 reasons=["В документе не найдено ни одного требования — начинать разработку не с чем."])
    if critical:
        critical_confirmed = sum(finding.assurance in CONFIRMED for finding in critical)
        blocking: list[str] = []
        if critical_confirmed:
            blocking.append(f"Подтверждено критичных дефектов: {critical_confirmed}. Пока они не устранены, разработка и "
                            "тестирование по документу приведут к неверной или непроверяемой реализации.")
        if critical_confirmed < len(critical):
            blocking.append(f"Критичных замечаний без семантической проверки: {len(critical) - critical_confirmed}. Это "
                            "кандидаты, а не подтверждённые дефекты, но до их просмотра человеком документ считается неготовым.")
        # the gaps are listed here too: once the critical defects are fixed, nobody should assume the rest was checked
        return ReadinessDecision(verdict=Readiness.NOT_READY, fix_first=fix_first, reasons=blocking + coverage_gaps(run))
    # Stage 5Ж: an unchecked candidate its finder proposed as critical cannot be critical in the report (severity needs a
    # semantic verdict), yet confirmed it would make the document not ready. Below the incomplete-analysis threshold the
    # run may still have such items; the verdict then depends on them and is not made.
    pending = [finding for finding in unchecked_critical(run) if finding.severity is not Severity.CRITICAL]
    if pending:
        return ReadinessDecision(verdict=Readiness.INCOMPLETE, fix_first=fix_first, reasons=[
            f"Вывод о готовности зависит от замечаний без семантической проверки, предложенных как критичные: "
            f"{len(pending)} ({', '.join(finding.id for finding in pending[:GAP_ITEMS_SHOWN])}"
            f"{' и др.' if len(pending) > GAP_ITEMS_SHOWN else ''}). Подтверждённое, любое из них сделало бы документ "
            "неготовым; пока их не просмотрит человек или повторная проверка, вывод о готовности не делается.",
            *coverage_gaps(run)])
    reasons: list[str] = []
    major_confirmed = [finding for finding in major if finding.assurance in CONFIRMED]
    if major_confirmed:
        reasons.append(f"Критичных дефектов нет, но подтверждено существенных: {len(major_confirmed)}. Начинать можно при условии, "
                       "что они будут устранены или по ним будет принято решение до реализации затронутых требований.")
    if questions:
        reasons.append(f"Открытых вопросов к владельцу документа: {len(questions)} (из них важных: {len(urgent)}); "
                       "ответы нужны до реализации затронутых требований (Приложение Б).")
    unverified = [finding for finding in run.findings if finding.assurance is Assurance.UNVERIFIED
                  and not finding.unconfirmed_parts]
    if unverified:
        reasons.append(f"Опубликованных замечаний без семантической проверки: {len(unverified)} — это кандидаты, а не "
                       "подтверждённые дефекты; их должен просмотреть человек.")
    partial = [finding for finding in run.findings if finding.assurance is Assurance.UNVERIFIED and finding.unconfirmed_parts]
    if partial:
        reasons.append(f"Замечаний, которые критик подтвердил лишь частично, а неподтверждённую часть отделить не удалось: "
                       f"{len(partial)} ({', '.join(finding.id for finding in partial[:GAP_ITEMS_SHOWN])}"
                       f"{' и др.' if len(partial) > GAP_ITEMS_SHOWN else ''}) — подтверждёнными дефектами они не "
                       "считаются; их должен просмотреть человек.")
    unproven = sum(assessment.status is Status.UNCERTAIN and not assessment.finding_ids
                   for review in run.reviews for assessment in review.assessments)
    unproven += sum(assessment.status is Status.UNCERTAIN and not assessment.finding_ids for assessment in run.set_assessments)
    unchecked = sum(not finding.duplicate and finding.semantic is None for finding in run.rejected_findings)
    if unproven or unchecked:
        reasons.append(f"Остались сомнения модели без подтверждения: статусов «требует уточнения» без замечания — {unproven}, "
                       f"кандидатов с ненайденной цитатой — {unchecked}. Перед стартом их должен просмотреть человек "
                       "(разделы 4–5 и Приложение Г).")
    # Coverage gaps are always disclosed among the reasons; with nothing else found they alone make the result
    # conditional, because the model did not confirm that it looked everywhere and "READY" would overstate it.
    reasons += coverage_gaps(run)
    if reasons:
        return ReadinessDecision(verdict=Readiness.READY_WITH_CONDITIONS, fix_first=fix_first, reasons=reasons)
    return ReadinessDecision(
        verdict=Readiness.READY, fix_first=[],
        reasons=["Критичных и существенных дефектов и открытых вопросов не подтверждено. Вывод относится только к качеству "
                 "формулировок и основан на автоматической проверке; решение о старте принимает владелец документа."],
    )
