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
            rule: bool = False, owner_question: dict | None = None, strict: bool = False, final: bool = True):
    document = _document(tmp_path, 3)
    finding = _item(document, 1, title="Замечание к полю field_1", explanation="Для поля field_1 не указано нужное.")
    finding.type, finding.semantic = kind, None
    if rule:
        finding.origin, finding.rule_id = Origin.RULE, "money.mixed_units"
    entry = {"candidate_id": "C001", "verdict": verdict, "category": "defect", "reasoning": "Проверено по документу.",
             "impact": impact or FACTS}
    if materiality is not None:
        entry["materiality"] = materiality
    if owner_question is not None:
        entry["owner_question"] = owner_question
    critic._apply(document, [finding], WireCritique.model_validate({"verdicts": [entry]}), strict=strict, final=final)
    if finding.semantic is not None and finding.semantic.verdict in critic.KEPT:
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


def test_a_materially_blocking_omission_stays_a_defect_at_one_place_and_is_major(tmp_path):
    document, finding = _judged(tmp_path, FindingType.OMISSION, _record())
    record = finding.materiality
    assert finding.category is Category.DEFECT and record.established and record.blocking
    source = next(block.text for block in document.blocks if "FR-1." in block.text)
    assert len(record.depends_on) == 1 and record.depends_on[0].span.quote in source  # cut from the source
    assert finding.severity is Severity.MAJOR and len(finding.primary_spans) == 1  # stage 5П: a gap or an ambiguity is at most major — only a demonstrated conflict is critical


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
    question = {"question": "В каком формате хранится значение поля field_1?", "options": ["Целое число", "Строка"]}
    _, shown = _judged(tmp_path, FindingType.AMBIGUITY, _record(disposition="material_question", blocking=False),
                       owner_question=question)
    assert shown.category is Category.QUESTION and shown.materiality.established
    assert shown.owner_question.question == question["question"]
    _, bare = _judged(tmp_path, FindingType.AMBIGUITY, _record(disposition="material_question", depends_on=[], blocking=False),
                      owner_question=question)
    assert bare.category is Category.RECOMMENDATION and bare.owner_question is None  # no basis: not a question either
    _, unasked = _judged(tmp_path, FindingType.AMBIGUITY, _record(disposition="material_question", blocking=False))
    # stage 5Т: an established material question without a question text is not an optional improvement — the question
    # is rebuilt from the critic's own record (its readings become the options), and the card says so
    assert unasked.category is Category.QUESTION and unasked.materiality.established
    assert unasked.owner_question is not None and unasked.owner_question.question.endswith("?")
    assert unasked.owner_question.options == unasked.materiality.interpretations[:3]
    assert unasked.owner_question.why_it_matters == unasked.materiality.consequence
    assert any("составлен программой" in note for note in unasked.verification_notes)


# --------------------------------------------------------------------------- what is not published as a finding


@pytest.mark.parametrize("disposition", ["valid_design_decision", "refuted", "insufficient_evidence"])
def test_an_intentional_decision_or_a_refuted_claim_is_not_published(tmp_path, disposition):
    _, finding = _judged(tmp_path, FindingType.INCONSISTENCY, _record(disposition=disposition))
    assert finding.semantic.verdict is SemanticVerdict.INSUFFICIENT_EVIDENCE  # rejected, with the critic's reason kept
    assert finding.semantic.reasoning.endswith("Проверено по документу.")


def test_a_live_answer_that_accepts_without_the_record_is_asked_again_and_then_stays_unverified(tmp_path):
    """Stage 5О: no bypass through a missing record. In the first answer the candidate is left without a verdict (the
    existing bounded follow-up asks once more); after the follow-up it is published as an unverified candidate — neither
    a confirmed defect nor discarded."""
    _, first = _judged(tmp_path, FindingType.OMISSION, None, strict=True, final=False)
    assert first.semantic is None  # goes to the follow-up request
    _, last = _judged(tmp_path, FindingType.OMISSION, None, strict=True, final=True)
    assert last.semantic.verdict is SemanticVerdict.NOT_CHECKED and "записи существенности" in last.semantic.reasoning
    assert last.assurance.value == "unverified" and last.severity is not Severity.CRITICAL
    _, refuted = _judged(tmp_path, FindingType.OMISSION, None, verdict="INSUFFICIENT_EVIDENCE", strict=True)
    assert refuted.semantic.verdict is SemanticVerdict.INSUFFICIENT_EVIDENCE  # a refuting verdict needs no record


@pytest.mark.parametrize("kind", [FindingType.TERMINOLOGY, FindingType.REDUNDANCY, FindingType.NOT_SINGULAR,
                                  FindingType.NONCONFORMING, FindingType.DESIGN_CONSTRAINT, FindingType.INCORRECT])
def test_a_type_label_does_not_exempt_a_claim_from_showing_what_depends_on_it(tmp_path, kind):
    _, bare = _judged(tmp_path, kind, _record(depends_on=[], interpretations=[]))
    assert bare.category is Category.RECOMMENDATION and not bare.materiality.established
    _, shown = _judged(tmp_path, kind, _record(blocking=False))
    assert shown.category is Category.DEFECT and shown.materiality.established


def test_a_heuristic_rule_candidate_needs_the_basis_too_and_a_mechanical_rule_conflict_stays_critical(tmp_path):
    from reqsentinel.models import Impact, SemanticCheck

    _, heuristic = _judged(tmp_path, FindingType.AMBIGUITY, _record(depends_on=[], interpretations=[]), rule=True)
    assert heuristic.category is Category.RECOMMENDATION  # the rule's origin is not a demonstration
    document = _document(tmp_path, 3)
    proven = _item(document, 1)
    proven.type, proven.origin, proven.rule_id = FindingType.CONTRADICTION, Origin.RULE, "state.transition_conflict"
    proven.semantic = SemanticCheck(verdict=SemanticVerdict.SUPPORTED, method="rule")
    proven.impact_flags = Impact(conflicting_obligations=True, customer_or_money_impact=True, core_business_flow=True)
    assign_severity(proven)
    assert proven.severity is Severity.CRITICAL  # a conflict a mechanical rule proved from the text, no critic involved
    proven.semantic = SemanticCheck(verdict=SemanticVerdict.SUPPORTED, method="llm_critic")
    assign_severity(proven)
    assert proven.severity is Severity.MAJOR  # judged by the critic without a record: the origin alone is not enough


def test_an_optional_improvement_carries_no_owner_question_and_no_blocker(tmp_path):
    question = {"question": "Нужно ли описывать формат поля field_1?", "options": ["Да", "Нет"]}
    _, finding = _judged(tmp_path, FindingType.OMISSION, _record(disposition="optional_improvement"), owner_question=question)
    assert finding.category is Category.RECOMMENDATION and finding.owner_question is None
    assert not finding.materiality.blocking and finding.severity is Severity.INFO
    assert any("Вопрос владельцу снят" in note for note in finding.verification_notes)  # kept for the audit trail


def test_a_narrowing_that_removes_what_the_record_spoke_about_invalidates_the_record(tmp_path):
    from reqsentinel.pipeline.narrowing import STALE_RECORD, narrow
    from reqsentinel.pipeline.wire import WireRestatement

    record = _record(obligation="Система хранит значение поля field_1 и уведомляет по e-mail",
                     consequence="Без канала e-mail уведомление о поле field_1 нельзя отправить и проверить.")
    document = _document(tmp_path, 3)
    finding = _item(document, 1, title="Формат поля и канал уведомления не заданы",
                    explanation="Не указан формат хранения значения поля field_1. Не указан канал e-mail уведомления.")
    finding.type, finding.semantic = FindingType.OMISSION, None
    entry = {"candidate_id": "C001", "verdict": "SUPPORTED", "category": "defect", "reasoning": "Часть про e-mail не доказана.",
             "impact": FACTS, "materiality": record,
             "restatement": {"title": "Формат поля не задан",
                             "explanation": "Не указан формат хранения значения поля field_1.",
                             "removed": ["Не указан канал e-mail уведомления."]}}
    critic._apply(document, [finding], WireCritique.model_validate({"verdicts": [entry]}))
    assign_severity(finding)
    assert finding.explanation == "Не указан формат хранения значения поля field_1."  # the supported part is kept
    assert not finding.materiality.established and not finding.materiality.blocking
    assert finding.materiality.reason == STALE_RECORD and finding.severity is Severity.INFO
    # gate 1 of stage 5О: what is left was never shown material — neither a defect nor an owner question
    assert finding.category is Category.RECOMMENDATION and finding.owner_question is None
    conflict = _item(document, 3, title="Формат поля и канал уведомления заданы по-разному",
                     explanation="Формат значения поля field_3 задан по-разному. Канал e-mail уведомления задан по-разному.")
    conflict.type, conflict.category = FindingType.CONTRADICTION, Category.DEFECT
    from reqsentinel.models import Materiality as _Record

    conflict.materiality = _Record(obligation="Система хранит значение поля field_3 и уведомляет по e-mail",
                                   consequence="Канал e-mail уведомления задан двумя несовместимыми способами.",
                                   disposition="confirmed_defect", established=True, blocking=True)
    assert narrow(conflict, WireRestatement(explanation="Формат значения поля field_3 задан по-разному.",
                                            removed=["Канал e-mail уведомления задан по-разному."]), "критик", "Заметка.") is None
    assert not conflict.materiality.established and conflict.category is Category.DEFECT  # its two places still show it
    kept = _item(document, 2, title="Формат поля и канал уведомления не заданы",
                 explanation="Не указан формат хранения значения поля field_2. Не указан канал e-mail уведомления.")
    kept.type = FindingType.OMISSION
    from reqsentinel.models import Materiality

    kept.materiality = Materiality(obligation="Система хранит значение поля field_2",
                                   consequence="Без формата значение поля нельзя сохранить и сравнить.",
                                   disposition="confirmed_defect", established=True, blocking=True)
    assert narrow(kept, WireRestatement(explanation="Не указан формат хранения значения поля field_2.",
                                        removed=["Не указан канал e-mail уведомления."]), "критик", "Заметка.") is None
    assert kept.materiality.established and kept.materiality.blocking  # the record never spoke about the removed part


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
    assert decide(_decision_run(blocker, optional)).verdict is Readiness.READY_WITH_CONDITIONS  # stage 5П: a gap or an ambiguity is at most major — only a demonstrated conflict is critical
    from reqsentinel.models import Impact

    blocker.type = FindingType.CONTRADICTION  # the same established record on a conflict of two obligations
    blocker.impact_flags = Impact(conflicting_obligations=True, customer_or_money_impact=True, core_business_flow=True)
    assign_severity(blocker)
    assert blocker.severity is Severity.CRITICAL
    assert decide(_decision_run(blocker, optional)).verdict is Readiness.NOT_READY
