"""Stage 5Р: the whole-document reading is the source of findings; a repeat is the same kind of defect fixed by the same
edit; a gap is critical only when two independent judgements agree."""
from __future__ import annotations

from dataclasses import replace

from reqsentinel.llm.mock import MockProvider
from reqsentinel.models import (
    Category,
    Evidence,
    FindingType,
    Impact,
    Materiality,
    PassStatus,
    SemanticCheck,
    SemanticVerdict,
    Severity,
)
from reqsentinel.pipeline import critic
from reqsentinel.pipeline.critic import CriticOutcome
from reqsentinel.pipeline.run import analyse
from reqsentinel.pipeline.severity import assign_severity
from reqsentinel.pipeline.stages import WHOLE_ID
from reqsentinel.pipeline.verify import kind_of, same_kind

from .conftest import FIXTURES, cashback_answers
from .test_stage_5zh import _document, _item

# --------------------------------------------------------------------------- conservative merging


def _claimed(document, number: int, kind: FindingType, title: str, target: str = "C001"):
    """A candidate about the same place the critic called a repeat of `target`."""
    item = _item(document, number, block=1, title=title, explanation=f"{title}: пояснение кандидата {number}.")
    item.type = kind
    item.semantic = SemanticCheck(verdict=SemanticVerdict.DUPLICATE, method="llm_critic", duplicate_of=target,
                                  reasoning="Та же проблема, что в основном замечании.")
    return item


def test_kinds_of_defect_follow_the_edit_that_fixes_them():
    assert kind_of(FindingType.UNVERIFIABLE) == kind_of(FindingType.AMBIGUITY) == "vague"
    assert kind_of(FindingType.OMISSION) == kind_of(FindingType.INCOMPLETE) == "missing"
    assert kind_of(FindingType.CONTRADICTION) == kind_of(FindingType.INCORRECT) == "conflict"
    assert kind_of(FindingType.NOT_SINGULAR) == kind_of(FindingType.REDUNDANCY) == "form"


def test_an_unmeasurable_requirement_is_not_folded_into_a_missing_acceptance_criterion(tmp_path):
    """Before (5П, prospective document): three candidates «the wording cannot be measured» were merged into «the
    requirement has no acceptance criterion» as repeats, and the independent defect disappeared from the report."""
    document = _document(tmp_path, 1)
    target = _item(document, 1, title="Для FR-1 нет критерия приёмки")
    target.type = FindingType.OMISSION
    vague = _claimed(document, 2, FindingType.UNVERIFIABLE, "FR-1: слово «быстро» не измеримо")
    again = _claimed(document, 3, FindingType.AMBIGUITY, "Субъективная формулировка «быстро»")
    repeat = _claimed(document, 4, FindingType.INCOMPLETE, "Для FR-1 нет строки в таблице приёмки")
    editorial = _claimed(document, 5, FindingType.NOT_SINGULAR, "FR-1 объединяет два требования")
    outcome = CriticOutcome()
    critic._resolve_duplicates([target, vague, again, repeat, editorial], [], outcome, final=True)
    # the true repeat (the same kind of defect) and the editorial remark are folded into the target, history kept
    assert [item.candidate_id for item in target.merged] == ["C004", "C005"] and same_kind(repeat, target)
    # the different kind of defect stays an independent confirmed defect, linked to the target in its notes
    assert vague.semantic.verdict is SemanticVerdict.SUPPORTED and vague.category is Category.DEFECT
    assert vague.assurance.value == "critic_supported" and not vague.duplicate
    assert any("опубликовано отдельно" in note and "нет критерия приёмки" in note for note in vague.verification_notes)
    # two candidates of one kind about the same item are one finding, not two
    assert [item.candidate_id for item in vague.merged] == ["C003"]
    # only «vague» against «missing» is kept apart: the editorial remark is still a repeat of its target
    assert editorial.semantic.verdict is SemanticVerdict.DUPLICATE and same_kind(editorial, target)
    assert outcome.merged == 3
    assign_severity(vague)
    assert vague.severity is not Severity.CRITICAL  # no impact assessment of its own: never critical


def test_a_claimed_repeat_of_an_optional_improvement_does_not_become_a_defect(tmp_path):
    document = _document(tmp_path, 1)
    target = _item(document, 1, title="Можно добавить пример значения", category=Category.RECOMMENDATION)
    target.type = FindingType.OMISSION
    vague = _claimed(document, 2, FindingType.AMBIGUITY, "Формулировку можно уточнить")
    critic._resolve_duplicates([target, vague], [], CriticOutcome(), final=True)
    assert vague.category is Category.RECOMMENDATION and target.merged == []


# --------------------------------------------------------------------------- severity


def test_a_gap_is_critical_only_when_the_whole_reading_and_the_critic_agree(tmp_path):
    document = _document(tmp_path, 1)

    def graded(found_by: str, finder: Severity, established: bool = True, blocking: bool = True):
        item = _item(document, 1)
        item.type, item.found_by, item.severity, item.confidence = FindingType.OMISSION, found_by, finder, 0.9
        own = item.evidence[0]
        item.materiality = Materiality(
            obligation="Формат хранения значения поля", consequence="Без формата значение нельзя ни сохранить, ни проверить.",
            depends_on=[Evidence(block_id=own.block_id, claimed_quote=own.span.quote, verified=True, span=own.span)],
            blocking=blocking, disposition="confirmed_defect", established=established)
        item.impact_flags = Impact(blocks_implementation=True, blocks_testing=True, customer_or_money_impact=True,
                                   core_business_flow=True)
        assign_severity(item)
        return item.severity

    assert graded(WHOLE_ID, Severity.CRITICAL) is Severity.CRITICAL  # both judgements, and the dependent place is quoted
    assert graded(WHOLE_ID, Severity.MAJOR) is Severity.MAJOR  # the reading itself did not call it critical
    assert graded("set_review", Severity.CRITICAL) is Severity.MAJOR  # one judgement is not an agreement
    assert graded(WHOLE_ID, Severity.CRITICAL, established=False) is Severity.MAJOR  # the critic did not establish it
    assert graded(WHOLE_ID, Severity.CRITICAL, blocking=False) is Severity.MAJOR  # the critic does not call it blocking


# --------------------------------------------------------------------------- the run


def _whole(blocks_quote: str = "Кэшбэк начисляется быстро после покупки"):
    return {"requirements_found": 6, "findings": [
        {"scope": "requirement", "criterion": "verifiable", "type": "unverifiable", "severity": "major",
         "title": "Срок начисления кэшбэка не измерим", "explanation": "Слово «быстро» не задаёт проверяемого срока начисления.",
         "evidence": [{"block_id": "B007", "quote": blocks_quote}], "confidence": 0.9}]}


def _run(settings, whole_answer):
    calls = []

    def handler(stage, system, prompt):
        calls.append(stage)
        if stage == "set_whole":
            return whole_answer
        return cashback_answers(stage, system, prompt)

    run = analyse(FIXTURES / "loyalty_cashback.md", replace(settings, whole_document=True), MockProvider(handler))
    return run, calls


def test_with_the_whole_reading_on_it_is_the_source_of_findings_and_the_focused_set_passes_are_not_requested(settings):
    run, calls = _run(settings, _whole())
    assert "set_acceptance" not in calls and "set_logic" not in calls and "set_interface" not in calls
    passes = {record.id: record for record in run.passes}
    assert passes["set_acceptance"].status is passes["set_logic"].status is PassStatus.NOT_APPLICABLE
    assert "целостным чтением" in passes["set_logic"].reason
    assert passes["review_each"].status is PassStatus.DONE  # every requirement is still assessed against the criteria
    assert any("В отчёт они не передаются" in note for note in passes["review_each"].notes)
    assert run.reviews and all(review.reviewed for review in run.reviews)
    published = [*run.findings, *run.rejected_findings]
    assert not any(item.found_by == "review_each" for item in published)  # neither published nor adjudicated
    (finding,) = [item for item in run.findings if item.found_by == WHOLE_ID]
    assert finding.title == "Срок начисления кэшбэка не измерим" and finding.requirement_ids
    assert "Кэшбэк начисляется быстро после покупки" in finding.verified_spans[0].quote
    assert run.passport.status == "COMPLETED"


def test_when_the_whole_reading_fails_the_per_requirement_candidates_are_used_instead(settings):
    run, calls = _run(settings, {"requirements_found": "много"})
    passes = {record.id: record for record in run.passes}
    assert passes[WHOLE_ID].status is PassStatus.FAILED
    assert any("переданы кандидаты прохода" in note for note in passes[WHOLE_ID].notes)
    assert any(item.found_by == "review_each" for item in [*run.findings, *run.rejected_findings])


def test_the_repeat_check_does_not_merge_back_a_different_kind_of_defect(tmp_path):
    """Found by the prospective run of stage 5Р: the critic's cross-kind repeat was kept apart, and the repeat check then
    merged it into the same item as «the same problem» — the unmeasurable requirement was lost a second way."""
    from reqsentinel.pipeline.consolidate import consolidate

    from .test_stage_5zh import Script, _client

    document = _document(tmp_path, 1)
    missing = _item(document, 1, title="Для FR-1 нет критерия приёмки")
    missing.type = FindingType.OMISSION
    vague = _item(document, 2, block=1, title="FR-1: слово «быстро» не измеримо",
                  explanation="Слово «быстро» не задаёт проверяемого значения для поля field_1.")
    vague.type = FindingType.UNVERIFIABLE
    same = _item(document, 3, block=1, title="В таблице приёмки нет строки для FR-1",
                 explanation="Для поля field_1 не указан критерий приёмки в таблице.")
    same.type = FindingType.INCOMPLETE

    def decide(stage, ids, prompt):
        if stage.startswith("consolidate_restate"):
            return {"items": []}
        return {"groups": [{"keep": missing.candidate_id, "same": [vague.candidate_id, same.candidate_id],
                            "reasoning": "Все три говорят о проверяемости FR-1."}],
                "overlaps": [{"item": vague.candidate_id, "covered_by": [missing.candidate_id], "whole": True,
                              "reasoning": "Неизмеримость уже упомянута в первом замечании."}]}

    client, _ = _client(Script(decide))
    consolidate(client, document, [missing, vague, same])
    assert not vague.duplicate and vague.category is Category.DEFECT  # a different kind of defect stays its own finding
    assert same.duplicate and [item.candidate_id for item in missing.merged] == [same.candidate_id]  # a true repeat merges

