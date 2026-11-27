"""Stage 5М regressions (after the fixed-suite evaluation of stage D): the mechanisms, on independent synthetic cases,
in both directions.

- Severity: impact facts stated by the critic do not make an item critical by themselves; the source has to show the
  blocker at two places of the document. A blocking omission shown that way is still critical.
- Readiness: a document whose only items are single-place gaps is not «not ready»; a document with a demonstrated
  blocker is.
- Evidence: quotations carried over from merged duplicates are provenance, never proof of the kept claim.
- Critic: a rule's candidate is not removed by an opinion without a quotation, and is removed by verified
  counter-evidence; a model's candidate without evidence is rejected as before.
Synthetic documents and model answers only; nothing reaches the network.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from reqsentinel.models import (
    Category,
    Evidence,
    FindingType,
    Impact,
    Origin,
    Readiness,
    SemanticCheck,
    SemanticVerdict,
    Severity,
    SourceSpan,
)
from reqsentinel.pipeline import critic
from reqsentinel.pipeline.decide import decide
from reqsentinel.pipeline.severity import UNDEMONSTRATED_CAP, assign_severity
from reqsentinel.pipeline.verify import absorb
from reqsentinel.pipeline.wire import WireCritique
from reqsentinel.report.markdown import _finding_card

from .test_stage_5zh import _block, _decision_run, _document, _item

ROOT = Path(__file__).parents[1]
GENERIC = {"blocks_implementation": True, "blocks_testing": True, "customer_or_money_impact": True,
           "core_business_flow": True}
CONFLICT = {"conflicting_obligations": True, "customer_or_money_impact": True, "core_business_flow": True}


def _own(document, finding, number: int):
    """A further quotation of the item's own, at the place of another requirement of the fixture document."""
    block = _block(document, number)
    span = SourceSpan(block_id=block.id, quote=f"field_{number}", location=block.location(), line_start=block.line_start,
                      line_end=block.line_end)
    finding.evidence.append(Evidence(block_id=block.id, claimed_quote=span.quote, verified=True, span=span))
    return finding


def _graded(finding, flags=GENERIC, kind: FindingType = FindingType.OMISSION, material: bool = False):
    finding.type = kind
    if material:  # stage 5Н: an established, blocking materiality record whose dependent place is a quotation of the source
        from reqsentinel.models import Materiality

        own = finding.evidence[0]
        finding.materiality = Materiality(
            obligation="Формат хранения значения поля", consequence="Без формата значение нельзя ни сохранить, ни проверить.",
            depends_on=[Evidence(block_id=own.block_id, claimed_quote=own.span.quote, verified=True, span=own.span)],
            blocking=True, disposition="confirmed_defect", established=True)
    finding.semantic = SemanticCheck(verdict=SemanticVerdict.SUPPORTED, method="llm_critic", reasoning="Подтверждено.")
    finding.impact_flags = Impact(**flags)
    finding.confidence = 0.9
    assign_severity(finding)
    return finding


# --------------------------------------------------------------------------- severity


def test_generic_impact_facts_do_not_make_a_gap_shown_at_one_place_critical(tmp_path):
    document = _document(tmp_path, 3)
    gap = _graded(_item(document, 1))  # every fact the critic can state, one place in the document
    assert gap.severity is Severity.MAJOR and UNDEMONSTRATED_CAP in gap.severity_basis
    assert gap.impact_flags == Impact(**GENERIC)  # no fact is dropped or invented: only the rule changed


def test_a_blocking_omission_or_ambiguity_with_a_quoted_dependent_place_is_critical_at_one_place(tmp_path):
    """Stage 5Н: one place is enough when the materiality record shows what depends on the missing decision; two
    unrelated places without such a record are not (the 5М place count is gone)."""
    document = _document(tmp_path, 3)
    for kind in (FindingType.OMISSION, FindingType.AMBIGUITY, FindingType.INCOMPLETE):
        blocker = _graded(_item(document, 1), kind=kind, material=True)
        # stage 5П: a gap or an ambiguity is at most major — only a demonstrated conflict is critical (the «blocking» of a gap is the critic's own judgement; gate 2 of stage 5О showed it is inflated)
        assert blocker.severity is Severity.MAJOR and UNDEMONSTRATED_CAP in blocker.severity_basis, kind
    unrelated = _graded(_own(document, _item(document, 1), 2))  # two places, every flag, no materiality record
    assert unrelated.severity is Severity.MAJOR and UNDEMONSTRATED_CAP in unrelated.severity_basis
    facts = {"conflicting_obligations": True, "customer_or_money_impact": True, "core_business_flow": True}
    conflict = _graded(_item(document, 1), kind=FindingType.CONTRADICTION, flags=facts, material=True)
    assert conflict.severity is Severity.CRITICAL  # a contradiction with an established record: shown by its quotations
    unjudged = _graded(_item(document, 2), kind=FindingType.CONTRADICTION, flags=facts)
    assert unjudged.severity is Severity.MAJOR  # stage 5О: the type label and the flags alone do not make it critical


def test_untestable_only_harm_only_or_off_core_is_not_critical_even_at_two_places(tmp_path):
    document = _document(tmp_path, 3)
    for flags in ({"blocks_testing": True, "customer_or_money_impact": True, "core_business_flow": True},
                  {"customer_or_money_impact": True, "core_business_flow": True},
                  {"blocks_implementation": True, "blocks_testing": True, "customer_or_money_impact": True}):
        item = _graded(_own(document, _item(document, 1), 2), flags=flags, material=True)
        assert item.severity is not Severity.CRITICAL, flags


def test_an_item_its_own_finder_rates_at_the_threshold_is_not_critical(tmp_path):
    document = _document(tmp_path, 3)
    unsure = _graded(_item(document, 1), kind=FindingType.CONTRADICTION, flags=CONFLICT, material=True)
    assert unsure.severity is Severity.CRITICAL  # confidence 0.9, and the conflict is shown by the source
    unsure.confidence = 0.5
    assign_severity(unsure)
    assert unsure.severity is Severity.MAJOR and "низкую уверенность" in unsure.severity_basis  # confidence only lowers
    bare = _graded(_item(document, 2))  # stage 5Н: neither 0.99 nor a missing confidence stands in for evidence
    for value in (0.99, None):
        bare.confidence = value
        assign_severity(bare)
        assert bare.severity is Severity.MAJOR, value


def test_a_quotation_inherited_from_a_merged_duplicate_is_not_a_second_place(tmp_path):
    document = _document(tmp_path, 3)
    keeper, duplicate = _item(document, 1), _item(document, 2)
    absorb(keeper, duplicate, "та же проблема")
    assert len(keeper.verified_spans) == 2 and len(keeper.primary_spans) == 1  # kept in the result, not counted as proof
    assert _graded(keeper).severity is Severity.MAJOR


# --------------------------------------------------------------------------- readiness, both directions


def _numbered(*findings):
    for number, finding in enumerate(findings, start=1):
        finding.id = f"F-{number:03d}"
    return findings


def test_a_document_with_only_single_place_gaps_is_not_declared_not_ready(tmp_path):
    document = _document(tmp_path, 4)
    gaps = _numbered(*[_graded(_item(document, number)) for number in (1, 2, 3)])
    decision = decide(_decision_run(*gaps))
    assert all(gap.severity is Severity.MAJOR for gap in gaps)
    assert decision.verdict is Readiness.READY_WITH_CONDITIONS  # conditions are stated; development is not forbidden
    assert any("существенных: 3" in reason for reason in decision.reasons)


def test_a_document_with_a_demonstrated_blocker_is_still_not_ready(tmp_path):
    document = _document(tmp_path, 4)
    blocker = _graded(_item(document, 1), kind=FindingType.CONTRADICTION, flags=CONFLICT, material=True)
    gap = _graded(_item(document, 3))
    decision = decide(_decision_run(*_numbered(blocker, gap)))
    assert blocker.severity is Severity.CRITICAL and decision.verdict is Readiness.NOT_READY
    assert decision.fix_first[0] == blocker.id


# --------------------------------------------------------------------------- evidence of merged duplicates


def test_merged_quotations_are_kept_as_provenance_and_shown_apart_from_the_proof(tmp_path):
    document = _document(tmp_path, 3)
    keeper, duplicate = _item(document, 1), _item(document, 2)
    keeper.id, duplicate.id = "F-001", "F-002"
    absorb(keeper, duplicate, "та же проблема")
    inherited = [item for item in keeper.evidence if item.inherited_from]
    assert [item.inherited_from for item in inherited] == [duplicate.candidate_id]
    assert [span.quote for span in keeper.primary_spans] == ["field_1"]
    assert [span.quote for span in keeper.inherited_spans] == ["field_2"]
    card = "\n".join(_finding_card(None, keeper))
    proof = card.split("Доказательства из документа")[1].split("Места объединённых повторов")[0]
    assert "field_1" in proof and "field_2" not in proof  # the duplicate's quotation is not presented as proof
    assert "Места объединённых повторов" in card and _block(document, 2).location() in card
    spec = importlib.util.spec_from_file_location("run_eval_5m", ROOT / "eval" / "run_eval.py")
    run_eval = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(run_eval)
    assert run_eval._lines(keeper.primary_spans) == [[_block(document, 1).line_start, _block(document, 1).line_end]]
    third = _item(document, 3)  # a chain of merges keeps the first origin of every quotation
    absorb(third, keeper, "та же проблема")
    assert sorted(item.inherited_from for item in third.evidence if item.inherited_from) == sorted(
        [keeper.candidate_id, duplicate.candidate_id])


# --------------------------------------------------------------------------- critic and rule candidates


def _verdict(kind: str, counter=None):
    entry = {"candidate_id": "C001", "verdict": kind, "category": "defect", "reasoning": "Единицы названы явно.",
             "impact": {"customer_or_money_impact": True}, "counter_evidence": counter or []}
    return WireCritique.model_validate({"verdicts": [entry]})


def _candidate(tmp_path, rule: bool):
    document = _document(tmp_path, 3)
    finding = _item(document, 1, title="Суммы заданы в разных единицах", explanation="Сумма в одних единицах, порог в других.")
    finding.semantic = None
    if rule:
        finding.origin, finding.rule_id = Origin.RULE, "money.mixed_units"
        finding.impact_flags = Impact(customer_or_money_impact=True)
    return document, finding


def test_a_rule_candidate_is_not_removed_by_an_opinion_without_a_quotation(tmp_path):
    document, finding = _candidate(tmp_path, rule=True)
    critic._apply(document, [finding], _verdict("INSUFFICIENT_EVIDENCE"))
    assert finding.semantic.verdict is SemanticVerdict.REQUIRES_CLARIFICATION and finding.category is Category.QUESTION
    assert finding.semantic.reasoning.startswith(critic.RULE_KEPT_NOTE) and "Единицы названы явно." in finding.semantic.reasoning
    # stage 5Т: a published question always says what has to be decided — built from the rule finding itself
    assert finding.owner_question is not None and finding.title.rstrip(".") in finding.owner_question.question
    assert any("составлен программой из замечания правила" in note for note in finding.verification_notes)


def test_a_rule_candidate_is_still_rejected_by_verified_counter_evidence_from_another_place(tmp_path):
    document, finding = _candidate(tmp_path, rule=True)
    other = _block(document, 2)
    counter = [{"block_id": other.id, "quote": "field_2"}]
    critic._apply(document, [finding], _verdict("CONTRADICTED_BY_SOURCE", counter))
    assert finding.semantic.verdict is SemanticVerdict.CONTRADICTED_BY_SOURCE  # not immune to a refutation with a quotation


def test_a_model_candidate_without_evidence_is_rejected_as_before(tmp_path):
    document, finding = _candidate(tmp_path, rule=False)
    critic._apply(document, [finding], _verdict("INSUFFICIENT_EVIDENCE"))
    assert finding.semantic.verdict is SemanticVerdict.INSUFFICIENT_EVIDENCE and finding.category is Category.DEFECT
