"""Stage 5Н: the materiality protocol of the critic (the primary failure of the fixed-suite evaluation — true statements
that a detail is absent were published as confirmed defects). Each test is a generic failure class on a synthetic
document; the critic's answer is scripted. These tests establish what the PROGRAM does with a materiality record; they
say nothing about how well a live model fills it.
"""
from __future__ import annotations

import json

import pytest

from reqsentinel.llm.schema import response_schema
from reqsentinel.models import Category, FindingType, Origin, Readiness, SemanticVerdict, Severity
from reqsentinel.pipeline import critic
from reqsentinel.pipeline.decide import decide
from reqsentinel.pipeline.severity import assign_severity
from reqsentinel.pipeline.wire import WireCritique, WireVerdict

from .test_stage_5zh import _decision_run, _document, _item

FACTS = {"blocks_implementation": True, "blocks_testing": True, "customer_or_money_impact": True, "core_business_flow": True}
OWN = "field_1"  # the quotation of the fixture requirement FR-1


def _judged(tmp_path, kind: FindingType, materiality: dict | None, verdict: str = "SUPPORTED", impact: dict | None = None,
            rule: bool = False):
    document = _document(tmp_path, 3)
    finding = _item(document, 1, title="Замечание к полю field_1", explanation="Для поля field_1 не указано нужное.")
    finding.type, finding.semantic = kind, None
    if rule:
        finding.origin, finding.rule_id = Origin.RULE, "money.mixed_units"
    entry = {"candidate_id": "C001", "verdict": verdict, "category": "defect", "reasoning": "Проверено по документу.",
             "impact": impact or FACTS}
    if materiality is not None:
        entry["materiality"] = materiality
    critic._apply(document, [finding], WireCritique.model_validate({"verdicts": [entry]}))
    if finding.semantic.verdict in critic.KEPT:
        assign_severity(finding)
    return document, finding


def _record(**changes) -> dict:
    block = {"obligation": "Система хранит значение поля field_1", "in_scope": True,
             "consequence": "Без формата значение поля нельзя сохранить и сравнить с ожидаемым в критерии приёмки.",
             "depends_on": [{"block_id": "B999", "quote": "Поле `field_1` хранит значение 1001 для операции 1"}],
             "interpretations": [], "blocking": True, "disposition": "confirmed_defect"}
    return {**block, **changes}


# --------------------------------------------------------------------------- absence is not a defect by itself


def test_a_missing_optional_detail_is_published_as_an_optional_improvement_not_as_a_defect_or_a_question(tmp_path):
    _, finding = _judged(tmp_path, FindingType.OMISSION, _record(disposition="optional_improvement", depends_on=[], blocking=False))
    assert finding.category is Category.RECOMMENDATION and finding.severity is Severity.INFO
    assert critic.OPTIONAL_NOTE in finding.verification_notes


def test_a_confirmed_absence_without_a_dependent_place_or_two_readings_is_not_material(tmp_path):
    """The critic says «confirmed defect» and sets every impact fact, but shows nothing that depends on the missing
    detail: generic consequences do not establish a defect, and the item does not become a question either."""
    _, finding = _judged(tmp_path, FindingType.OMISSION, _record(depends_on=[], interpretations=[]))
    assert finding.category is Category.RECOMMENDATION and not finding.materiality.established
    assert "не показано ни цитатой" in finding.materiality.reason
    assert any("Существенность не показана" in note for note in finding.verification_notes)


def test_a_dependent_place_that_is_not_in_the_document_does_not_count(tmp_path):
    _, finding = _judged(tmp_path, FindingType.INCOMPLETE,
                         _record(depends_on=[{"block_id": "B999", "quote": "Сервис обязан пересчитывать комиссию ежедневно"}]))
    assert finding.materiality.depends_on == [] and finding.category is Category.RECOMMENDATION


@pytest.mark.parametrize("changes, reason", [
    ({"obligation": ""}, "не названо обязательство"),
    ({"in_scope": False}, "вне заявленной области"),
    ({"consequence": "Риск."}, "не названо конкретное последствие"),
])
def test_a_record_without_an_obligation_scope_or_concrete_consequence_is_not_material(tmp_path, changes, reason):
    _, finding = _judged(tmp_path, FindingType.OMISSION, _record(**changes))
    assert finding.category is Category.RECOMMENDATION and reason in finding.materiality.reason


# --------------------------------------------------------------------------- what stays a defect


def test_a_materially_blocking_omission_stays_a_defect_and_is_critical_at_one_place(tmp_path):
    document, finding = _judged(tmp_path, FindingType.OMISSION, _record())
    record = finding.materiality
    assert finding.category is Category.DEFECT and record.established and record.blocking
    source = next(block.text for block in document.blocks if "FR-1." in block.text)
    assert len(record.depends_on) == 1 and record.depends_on[0].span.quote in source  # cut from the source
    assert finding.severity is Severity.CRITICAL and len(finding.primary_spans) == 1


def test_a_genuine_ambiguity_is_a_defect_by_two_diverging_readings_and_critical_only_with_a_blocker(tmp_path):
    readings = ["Значение хранится как целое число: 1001 и 1001,0 считаются равными.",
                "Значение хранится как строка: 1001 и 1001,0 считаются разными."]
    _, finding = _judged(tmp_path, FindingType.AMBIGUITY, _record(depends_on=[], interpretations=readings, blocking=False))
    assert finding.category is Category.DEFECT and finding.materiality.established
    assert finding.severity is Severity.MAJOR  # material, but no blocker is shown by the source
    _, single = _judged(tmp_path, FindingType.AMBIGUITY, _record(depends_on=[], interpretations=readings[:1], blocking=False))
    assert single.category is Category.RECOMMENDATION  # one reading is not an ambiguity


def test_a_contradiction_needs_neither_a_dependent_place_nor_two_readings(tmp_path):
    conflict = {"conflicting_obligations": True, "customer_or_money_impact": True, "core_business_flow": True}
    _, finding = _judged(tmp_path, FindingType.CONTRADICTION, _record(depends_on=[], interpretations=[], blocking=False),
                         impact=conflict)
    assert finding.category is Category.DEFECT and finding.materiality.established
    assert finding.severity is Severity.CRITICAL  # shown by its own quotations


def test_a_material_question_stays_a_question_only_when_its_basis_is_shown(tmp_path):
    _, shown = _judged(tmp_path, FindingType.AMBIGUITY, _record(disposition="material_question", blocking=False))
    assert shown.category is Category.QUESTION and shown.materiality.established
    _, bare = _judged(tmp_path, FindingType.AMBIGUITY, _record(disposition="material_question", depends_on=[], blocking=False))
    assert bare.category is Category.RECOMMENDATION  # an unnecessary question is not published as a question


# --------------------------------------------------------------------------- what is not published as a finding


@pytest.mark.parametrize("disposition", ["valid_design_decision", "refuted", "insufficient_evidence"])
def test_an_intentional_decision_or_a_refuted_claim_is_not_published(tmp_path, disposition):
    _, finding = _judged(tmp_path, FindingType.INCONSISTENCY, _record(disposition=disposition))
    assert finding.semantic.verdict is SemanticVerdict.INSUFFICIENT_EVIDENCE  # rejected, with the critic's reason kept
    assert finding.semantic.reasoning.endswith("Проверено по документу.")


def test_a_rule_candidate_is_not_removed_by_a_disposition_without_a_quotation(tmp_path):
    _, finding = _judged(tmp_path, FindingType.AMBIGUITY, _record(disposition="valid_design_decision"), rule=True)
    assert finding.semantic.verdict is SemanticVerdict.SUPPORTED and finding.category is Category.QUESTION


# --------------------------------------------------------------------------- compatibility, schema, readiness


def test_an_answer_without_the_record_is_read_as_not_assessed_and_is_never_critical_by_facts(tmp_path):
    _, finding = _judged(tmp_path, FindingType.OMISSION, None)
    assert finding.materiality is None and finding.category is Category.DEFECT  # as before the protocol
    assert finding.severity is Severity.MAJOR


def test_the_critic_schema_requires_the_record_and_fits_the_provider_limits():
    from reqsentinel.llm.anthropic import wire_schema
    from reqsentinel.pipeline.wire import WireMateriality

    schema = response_schema(WireVerdict)
    assert "materiality" in schema["required"]
    assert set(response_schema(WireMateriality)["required"]) == {"obligation", "in_scope", "consequence", "depends_on",
                                                                 "interpretations", "blocking", "disposition"}
    json.dumps(wire_schema(response_schema(WireCritique)))  # raises when the provider's limits are exceeded


def test_readiness_follows_material_findings_in_both_directions(tmp_path):
    _, optional = _judged(tmp_path, FindingType.OMISSION, _record(disposition="optional_improvement", depends_on=[], blocking=False))
    optional.id = "F-001"
    clean = decide(_decision_run(optional))
    assert clean.verdict is Readiness.READY  # optional improvements are not conditions
    _, blocker = _judged(tmp_path, FindingType.OMISSION, _record())
    blocker.id = "F-002"
    assert decide(_decision_run(blocker, optional)).verdict is Readiness.NOT_READY
