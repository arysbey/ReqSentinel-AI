"""Counts and the readiness gate. Everything here is computed from validated results — nothing is model-authored.

Readiness methodology (documented in docs/ARCHITECTURE.md and printed in the report):
- INCOMPLETE_ANALYSIS — part of the input or of the analysis is missing (unreadable pages, a stage that
  did not finish, requirements without a model assessment). No readiness claim is made.
- NOT_READY — at least one verified critical finding.
- READY_WITH_CONDITIONS — no critical findings, at least one verified major finding.
- READY — only minor/info findings or none, and nothing left unproven. If the model flagged problems that
  could not be verified (UNCERTAIN statuses, rejected candidates) the verdict is READY_WITH_CONDITIONS instead.
"""
from __future__ import annotations

from collections import Counter

from ..models import (
    AnalysisRun,
    BlockRole,
    Finding,
    Readiness,
    ReadinessDecision,
    Scope,
    Severity,
    Status,
    Summary,
)

SEVERITY_ORDER = {Severity.CRITICAL: 0, Severity.MAJOR: 1, Severity.MINOR: 2, Severity.INFO: 3}
FIX_FIRST_LIMIT = 10


def order_and_number(document, findings: list[Finding]) -> list[Finding]:
    position = {block.id: index for index, block in enumerate(document.blocks)}

    def key(finding: Finding):
        first = min((position.get(span.block_id, len(position)) for span in finding.verified_spans), default=len(position))
        return (SEVERITY_ORDER[finding.severity], 0 if finding.scope is Scope.SET else 1, first, finding.title)

    ordered = sorted(findings, key=key)
    for number, finding in enumerate(ordered, start=1):
        finding.id = f"F-{number:03d}"
    return ordered


def summarise(run: AnalysisRun) -> Summary:
    findings = run.findings
    candidates = [*findings, *run.rejected_findings]
    with_violations = {req_id for finding in findings for req_id in finding.requirement_ids}
    tokens = [record.total_tokens for record in run.llm_calls]
    return Summary(
        requirements_total=len(run.requirements),
        requirements_with_violations=len(with_violations & {requirement.id for requirement in run.requirements}),
        findings_total=len(findings),
        findings_by_severity=dict(Counter(finding.severity.value for finding in findings)),
        findings_by_type=dict(Counter(finding.type.value for finding in findings)),
        findings_requirement_scope=sum(finding.scope is Scope.REQUIREMENT for finding in findings),
        findings_set_scope=sum(finding.scope is Scope.SET for finding in findings),
        critical_finding_ids=[finding.id for finding in findings if finding.severity is Severity.CRITICAL],
        candidates_total=len(candidates),
        candidates_rejected=len(run.rejected_findings),
        evidence_total=sum(len(finding.evidence) for finding in candidates),
        evidence_verified=sum(len(finding.verified_spans) for finding in candidates),
        blocks_total=len(run.document.blocks),
        blocks_in_requirements=sum(role is BlockRole.REQUIREMENT for role in run.block_roles.values()),
        blocks_unclassified=sum(role is BlockRole.UNCLASSIFIED for role in run.block_roles.values()),
        llm_requests=sum(record.attempts for record in run.llm_calls),
        llm_total_tokens=None if any(value is None for value in tokens) else sum(tokens),
    )


def decide(run: AnalysisRun) -> ReadinessDecision:
    findings = run.findings
    critical = [finding for finding in findings if finding.severity is Severity.CRITICAL]
    major = [finding for finding in findings if finding.severity is Severity.MAJOR]
    fix_first = [finding.id for finding in [*critical, *major]][:FIX_FIRST_LIMIT]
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
        return ReadinessDecision(
            verdict=Readiness.NOT_READY, fix_first=fix_first,
            reasons=[f"Подтверждено критичных дефектов: {len(critical)}. Пока они не устранены, разработка и "
                     "тестирование по документу приведут к неверной или непроверяемой реализации."],
        )
    if major:
        return ReadinessDecision(
            verdict=Readiness.READY_WITH_CONDITIONS, fix_first=fix_first,
            reasons=[f"Критичных дефектов нет, но подтверждено существенных: {len(major)}. Начинать можно при условии, "
                     "что они будут устранены или по ним будет принято решение до реализации затронутых требований."],
        )
    unproven = sum(assessment.status is Status.UNCERTAIN for review in run.reviews for assessment in review.assessments)
    unproven += sum(assessment.status is Status.UNCERTAIN for assessment in run.set_assessments)
    rejected = sum(not finding.duplicate for finding in run.rejected_findings)
    if unproven or rejected:
        return ReadinessDecision(
            verdict=Readiness.READY_WITH_CONDITIONS, fix_first=[],
            reasons=[f"Критичных и существенных дефектов не подтверждено, но остались замечания без подтверждения: статусов "
                     f"«требует уточнения» — {unproven}, отклонённых проверкой кандидатов — {rejected}. Перед стартом их должен "
                     "просмотреть человек (раздел 4, раздел 5 и приложение В)."],
        )
    return ReadinessDecision(
        verdict=Readiness.READY, fix_first=[],
        reasons=["Критичных и существенных дефектов не подтверждено. Вывод относится только к качеству формулировок "
                 "и основан на автоматической проверке; решение о старте принимает владелец документа."],
    )
