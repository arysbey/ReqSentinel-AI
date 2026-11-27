"""Severity is computed by code from impact facts, not taken from a model label.

Impact facts (answered literally by the semantic critic, or fixed per deterministic rule):
- conflicting_obligations — two places demand incompatible behaviour in the same situation;
- blocks_implementation — the behaviour cannot be implemented correctly without an owner decision;
- blocks_testing — an acceptance test cannot be written or its verdict depends on which text is followed;
- customer_or_money_impact — wrong amounts, wrong or missing customer communication, security/compliance exposure;
- local_wording_only — the meaning is recoverable from context;
- core_business_flow — the consequence hits the main scenario the specification exists for in ordinary use (not only
  an error branch, a rare boundary case, an integrator's handling of a response or the wording of a message);
- boundary_only — the consequence occurs only for rare edge inputs that ordinary use seldom reaches (a value hit exactly,
  a time-zone or calendar edge) or a rare combination of conditions; a boundary every customer crosses in ordinary use
  (each period change, the threshold the feature exists for) belongs to the core flow;
- non_behavioural — the consequence concerns metadata, layout, headings, naming or an environment/configuration value,
  not what the system does.

Rule (also printed in the report):
- recommendation → info;
- critical — a SUPPORTED defect with all citations verified, at least one of {conflicting obligations, blocks
  implementation, blocks testing} AND customer/money impact AND the consequence hits the core business flow AND it is
  not limited to boundary inputs — unless the consequence is serious (customer/money impact together with conflicting
  obligations or a blocked implementation): a boundary never lowers that; self-reported model confidence below 0.5 caps
  it at major;
- major — any of {conflicting obligations, blocks implementation, blocks testing, customer/money impact};
- minor — otherwise, when only the wording is affected, or when the consequence is not behavioural (metadata, layout,
  naming, configuration values) and touches neither customers, money nor conflicting obligations;
- an item that was not semantically checked is never critical;
- stage 5И: neither is an item whose wording keeps a part the critic refuted or did not prove (`unconfirmed_parts`),
  nor one that code shortened itself after its impact facts were given: those facts describe the wording before the
  cut, and code does not re-judge them (no flag is invented or dropped). The cap is stated in the severity basis.
Stage 5Н (after stage D: five of nine critical items were not defects by the annotation, and a control document
without labelled defects was declared not ready; the place count tried in 5М was neither sufficient nor necessary).
The impact facts are assertions of the critic; alone they never make an item critical, and neither does a confidence
value. Critical needs a consequence the SOURCE demonstrates (`demonstrated_blocker`):
- a conflict: a contradiction or inconsistency whose own quotations are the conflicting statements, with the critic's
  fact «conflicting obligations»; or
- a blocker: an established materiality record (`models.Materiality`, filled by the critic and checked by code) that is
  marked blocking and quotes the place of the document that cannot be implemented or verified without the missing
  decision — one place is enough, and it may be the requirement the item is about.
Customer or money impact and the core flow stay necessary, as before; they are never sufficient. The finder's own
confidence can only lower a severity (at or below 0.5), never establish one. Critical is not reserved for
contradictions: an omission or an ambiguity with a demonstrated blocker is critical.
"""
from __future__ import annotations

from ..models import Category, Finding, FindingType, Impact, Origin, SemanticVerdict, Severity, Verification

PROGRAM_CUT_MARK = "сокращено программой"  # narrowing.PROGRAM_CUT, without importing the narrowing module
PARTIAL_CAP = ("часть утверждения критик счёл опровергнутой или не доказанной, а отделить её от формулировки не удалось "
               "— подтверждённым дефектом замечание не считается")
STALE_CAP = ("формулировку сократила программа, а признаки последствий относятся к формулировке до сокращения и не "
             "перепроверялись — оставшаяся часть может не обосновывать критичность")
UNDEMONSTRATED_CAP = ("блокирующее последствие названо критиком, но не показано самим документом: критичной считается "
                      "противоречие обязательств, подтверждённое двумя местами документа, либо пробел или неоднозначность, "
                      "которые критичными независимо назвали и целостное чтение документа, и критик с цитатой зависящего "
                      "места")

LOW_CONFIDENCE = 0.5
_FLAG_RU = {
    "conflicting_obligations": "части документа требуют несовместимого поведения",
    "blocks_implementation": "без решения владельца реализовать нельзя",
    "blocks_testing": "критерий приёмки нельзя проверить однозначно",
    "customer_or_money_impact": "возможны неверные суммы, уведомления клиенту или риски безопасности",
    "local_wording_only": "смысл восстанавливается из контекста",
    "core_business_flow": "последствие затрагивает основной бизнес-сценарий",
    "boundary_only": "последствие возникает только в редком крайнем случае или в редком сочетании условий",
    "non_behavioural": "последствие касается оформления, метаданных или значений конфигурации, а не поведения системы",
}


def serious_consequence(impact: Impact) -> bool:
    """Harm to customers or money together with conflicting obligations or a blocked implementation: an edge condition
    does not make such a consequence less important."""
    return impact.customer_or_money_impact and (impact.conflicting_obligations or impact.blocks_implementation)


CONFLICT_TYPES = (FindingType.CONTRADICTION, FindingType.INCONSISTENCY)


def demonstrated_blocker(finding: Finding, impact: Impact) -> bool:
    """Stage 5Н (replaces the place count of 5М: two places are neither sufficient nor necessary). A consequence is
    demonstrated in one of two ways, and never by impact flags or a confidence value alone:
    - a conflict: the item is a contradiction or inconsistency — its own quotations are the conflicting statements,
      wherever they stand — the critic states conflicting obligations, and the materiality record, when there is one,
      does not withdraw it;
    - a blocker: the materiality record is established, the critic marks it blocking, and the place of the document
      that cannot be implemented or verified without the missing decision is quoted and found in the source (one place
      is enough: it may be the very requirement the item is about).
    An item without a materiality record is never critical, unless a mechanical rule proved a conflict (stage 5О)."""
    record = finding.materiality
    # stage 5О: a missing record or a rule's origin does not stand in for the demonstration. A conflict the critic
    # judged needs its established record; a conflict a mechanical rule proved from the text (no critic involved) is
    # established by that rule.
    mechanical = finding.origin is Origin.RULE and finding.semantic is not None and finding.semantic.method == "rule"
    if impact.conflicting_obligations and finding.type in CONFLICT_TYPES and (
            mechanical or (record is not None and record.established)):
        return True
    # stage 5П found that the critic's «blocking» alone is inflated (three gaps became critical on a prospective
    # document, one of them outside the labels). Stage 5Р: a gap or an ambiguity is critical when two independent
    # judgements agree — the whole-document reading itself rated the item critical, and the critic established the
    # record, marked it blocking and quoted the place that cannot be built without the missing decision.
    agreed = finding.found_by == "whole_document" and finding.model_severity is Severity.CRITICAL
    return bool(agreed and record is not None and record.established and record.blocking and record.depends_on
                and record.disposition == "confirmed_defect" and impact.blocks_implementation)


def assign_severity(finding: Finding) -> None:
    finding.model_severity = finding.model_severity or finding.severity
    if finding.category is Category.RECOMMENDATION:
        finding.severity = Severity.INFO
        finding.severity_basis = "Рекомендация: в документе нет ошибки, предлагается улучшение."
        return
    impact = finding.impact_flags or Impact()
    flags = [name for name, value in impact.model_dump().items() if value]
    strong = impact.conflicting_obligations or impact.blocks_implementation or impact.blocks_testing
    harm = impact.customer_or_money_impact
    verdict = finding.semantic.verdict if finding.semantic else SemanticVerdict.NOT_CHECKED
    proven = verdict is SemanticVerdict.SUPPORTED and finding.verification is Verification.VERIFIED
    # stage 5М: the threshold itself is not confidence — an item its own finder rates at exactly 0.5 was critical
    confident = finding.confidence is None or finding.confidence > LOW_CONFIDENCE
    serious = serious_consequence(impact)
    core = impact.core_business_flow and (not impact.boundary_only or serious)
    partial = bool(finding.unconfirmed_parts)
    stale = cut_by_code(finding)
    demonstrated = demonstrated_blocker(finding, impact)
    if (impact.local_wording_only or impact.non_behavioural) and not harm and not impact.conflicting_obligations:
        severity = Severity.MINOR
    elif strong and harm and core and proven and confident and not partial and not stale and demonstrated:
        severity = Severity.CRITICAL
    elif strong or harm:
        severity = Severity.MAJOR
    else:
        severity = Severity.MINOR
    reasons = "; ".join(_FLAG_RU[name] for name in flags) or "влияние ограничено формулировкой"
    caps = []
    if strong and harm and severity is not Severity.CRITICAL:
        if impact.boundary_only and not serious:
            caps.append("последствие возникает только в редком крайнем случае или в редком сочетании условий")
        elif not core:
            caps.append("последствие ограничено частным сценарием, а не основным бизнес-процессом")
        if verdict is not SemanticVerdict.SUPPORTED:
            caps.append("не подтверждено семантической проверкой")
        if finding.verification is not Verification.VERIFIED:
            caps.append("подтверждена только часть цитат")
        if not confident:
            caps.append("модель сама указала низкую уверенность")
        if partial:
            caps.append(PARTIAL_CAP)
        if stale:
            caps.append(STALE_CAP)
        if core and proven and confident and not partial and not stale and not demonstrated:
            caps.append(UNDEMONSTRATED_CAP)
    finding.severity = severity
    finding.severity_basis = f"Основание: {reasons}." + (f" Не критичная, потому что {', '.join(caps)}." if caps else "")


def cut_by_code(finding: Finding) -> bool:
    """Whether code shortened the wording itself (a verbatim cut after a refused restatement) at any point."""
    record = finding.original_wording
    return record is not None and any(PROGRAM_CUT_MARK in by for by in record.narrowed_by)
