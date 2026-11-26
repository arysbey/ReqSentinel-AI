"""Milestone 4A: a schema-valid answer that omits required analytical coverage is detected and disclosed.

Run completion (every stage ran), assessment coverage (every required unit was confirmed) and document readiness are
separate things. These tests use synthetic documents and scripted model answers only; nothing reaches a model.
"""
from __future__ import annotations

import re

from reqsentinel.analysis.facts import collect
from reqsentinel.analysis.graph import build_model
from reqsentinel.ingest import load_document
from reqsentinel.llm.mock import MockProvider
from reqsentinel.models import BlockRole, Finding, FindingType, PassStatus, Readiness, Scope, Severity
from reqsentinel.pipeline.decide import coverage_gaps, decide
from reqsentinel.pipeline.run import analyse
from reqsentinel.pipeline.stages import MAX_PAIRS
from reqsentinel.report.html import render_html
from reqsentinel.report.markdown import completion_text, render_markdown

from .test_milestone2 import _settings, scripted

PAIR = re.compile(r"(REQ-\d+)[^\n]*? ↔ (REQ-\d+)")
REQUESTS = """# Учёт заявок

## Требования

Заявка сохраняется с номером и датой подачи.

Оператор видит список заявок за текущий день.

Номер заявки уникален в пределах календарного года.

Заявка без даты подачи отклоняется с сообщением об ошибке.

Список заявок сортируется по дате подачи, новые сверху.
"""


def _doc(tmp_path, text: str = REQUESTS, name: str = "requests.md"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path, load_document(path)


def _complete(document, *, drop: str | None = None, logic: dict | None = None, extract_roles: dict | None = None,
              acceptance: dict | None = None, kinds: dict | None = None):
    """A model that confirms every unit it is given, unless a test removes part of that confirmation."""
    base = scripted(document, kinds=kinds)

    def handler(stage, system, prompt):
        answer = base(stage, system, prompt)
        if stage == "extract":
            if drop:  # this block is left out of the answer entirely: neither requirement nor declared supporting text
                answer["requirements"] = [item for item in answer["requirements"] if item["block_ids"] != [drop]]
            for block_id, role in (extract_roles or {}).items():
                answer["requirements"] = [item for item in answer["requirements"] if item["block_ids"] != [block_id]]
                answer["other_blocks"].append({"block_id": block_id, "role": role})
        if stage == "set_logic":
            answer["pairs"] = [{"first": first, "second": second, "relation": "consistent", "reasoning": "ok"}
                               for first, second in PAIR.findall(prompt)]
            answer.update(logic or {})
        if stage == "set_acceptance" and acceptance is not None:
            answer.update(acceptance)
        return answer

    return handler


def _block(document, fragment: str) -> str:
    return next(block.id for block in document.blocks if fragment in block.text)


def test_complete_answer_on_a_clean_document_is_ready(tmp_path):
    """Control case: without it, the gap tests below could pass for an unrelated reason."""
    path, document = _doc(tmp_path)
    run = analyse(path, _settings(), MockProvider(_complete(document)))
    assert run.passport.status == "COMPLETED" and coverage_gaps(run) == []
    assert run.readiness.verdict is Readiness.READY
    assert completion_text(run) == "прогон завершён полностью"


def test_logic_answer_without_dimensions_is_a_disclosed_gap(tmp_path):
    """Old behaviour: the missing dimensions went to a note only, and a clean result was READY."""
    path, document = _doc(tmp_path)
    run = analyse(path, _settings(), MockProvider(_complete(document, logic={"dimensions": []})))
    logic = next(record for record in run.passes if record.id == "set_logic")
    assert logic.status is PassStatus.DONE and "измерение «время и сроки»" in logic.unconfirmed
    assert run.passport.status == "COMPLETED"  # every stage ran ...
    assert run.readiness.verdict is Readiness.READY_WITH_CONDITIONS  # ... but the coverage is not confirmed
    assert any("измерение «числа и единицы»" in reason for reason in run.readiness.reasons)
    assert "покрытие проверки неполное" in completion_text(run)
    report = render_markdown(run)
    assert "покрытие проверки неполное" in report and "измерение «статусы и состояния»" in report
    assert "покрытие проверки неполное" in render_html(run)  # the HTML and PDF views share the wording


def test_partially_checked_dimensions_name_only_the_missing_ones(tmp_path):
    path, document = _doc(tmp_path)
    dimensions = [{"dimension": "rules", "checked": True, "note": ""}, {"dimension": "time", "checked": False, "note": ""}]
    run = analyse(path, _settings(), MockProvider(_complete(document, logic={"dimensions": dimensions})))
    logic = next(record for record in run.passes if record.id == "set_logic")
    assert "измерение «правила»" not in logic.unconfirmed and "измерение «время и сроки»" in logic.unconfirmed


def test_unclassified_block_below_the_incomplete_threshold_still_forbids_ready(tmp_path):
    """1 of 5 content blocks (20 %) left unclassified: below the 25 % INCOMPLETE threshold, so the run completes,
    but the block was never examined, and an unconditional READY would claim otherwise."""
    path, document = _doc(tmp_path)
    left_out = _block(document, "сортируется")
    run = analyse(path, _settings(), MockProvider(_complete(document, drop=left_out)))
    assert run.block_roles[left_out] is BlockRole.UNCLASSIFIED
    assert run.passport.status == "COMPLETED"
    assert run.readiness.verdict is Readiness.READY_WITH_CONDITIONS
    assert any("не отнесла 1 из 5 содержательных блоков" in reason for reason in run.readiness.reasons)


def test_unclassified_share_above_the_threshold_makes_the_run_incomplete(tmp_path):
    path, document = _doc(tmp_path)
    handler = _complete(document, drop=_block(document, "сортируется"))

    def two_missing(stage, system, prompt):
        answer = handler(stage, system, prompt)
        if stage == "extract":
            answer["requirements"] = [item for item in answer["requirements"]
                                      if item["block_ids"] != [_block(document, "отклоняется")]]
        return answer

    run = analyse(path, _settings(), MockProvider(two_missing))
    assert run.passport.status == "INCOMPLETE" and run.readiness.verdict is Readiness.INCOMPLETE


def test_obligation_marked_as_metadata_is_listed_for_a_human(tmp_path):
    """The role comes from the model; a block with obligation wording that it calls metadata is not silently trusted."""
    text = REQUESTS + "\nОператор должен подтвердить заявку в течение одного рабочего дня.\n"
    path, document = _doc(tmp_path, text)
    hidden = _block(document, "подтвердить заявку")
    run = analyse(path, _settings(), MockProvider(_complete(document, extract_roles={hidden: "metadata"})))
    extract = next(record for record in run.passes if record.id == "extract")
    # Stage E: the block is named by its place in the document (the internal block id means nothing to a reader)
    where = document.block(hidden).location()
    assert any("отнесла к шаблону или служебным данным: 1" in note and where in note and hidden not in note
               for note in extract.notes)


def test_template_rows_without_obligations_are_not_listed(tmp_path):
    """Valid input stays quiet: a checklist row that is really a template produces no note and no gap."""
    text = REQUESTS + "\n| Проверка | Отметка |\n| :--- | :--- |\n| Требование проверено | Да / Нет |\n"
    path, document = _doc(tmp_path, text)
    row = _block(document, "Требование проверено")
    run = analyse(path, _settings(), MockProvider(_complete(document, extract_roles={row: "template_placeholder"})))
    extract = next(record for record in run.passes if record.id == "extract")
    assert not any("служебным данным" in note for note in extract.notes)
    assert run.readiness.verdict is Readiness.READY


def test_acceptance_check_with_an_empty_identifier_does_not_count(tmp_path):
    """An empty `acceptance_id` must not match an acceptance criterion that has no identifier of its own."""
    text = REQUESTS + "\nЗаявка с датой 1 января сохраняется и видна оператору в тот же день.\n"
    path, document = _doc(tmp_path, text)
    criterion = _block(document, "1 января")
    empty = {"checks": [{"acceptance_id": "", "rule_ids": [], "follows": "yes", "reasoning": "ok"}]}
    run = analyse(path, _settings(), MockProvider(_complete(document, acceptance=empty, kinds={criterion: "acceptance_criterion"})))
    record = next(record for record in run.passes if record.id == "set_acceptance")
    assert record.units_checked == 0 and len(record.unconfirmed) == 1
    assert run.readiness.verdict is Readiness.READY_WITH_CONDITIONS


def test_candidate_pairs_beyond_the_limit_are_disclosed(tmp_path):
    lines = [f"Лимит перевода по карте клиента для операции типа {index} задаётся в тенге." for index in range(1, 15)]
    text = "# Лимиты переводов\n\n## Требования\n\n" + "\n\n".join(lines) + "\n"
    path, document = _doc(tmp_path, text, "limits.md")
    run = analyse(path, _settings(), MockProvider(_complete(document)))
    model = build_model(document, run.requirements, collect(document))
    total = len(model.edges)
    assert total > MAX_PAIRS, "the fixture must produce more candidate pairs than the per-pass limit"
    logic = next(record for record in run.passes if record.id == "set_logic")
    assert any("сверх лимита" in item for item in logic.unconfirmed)
    assert any("не сопоставлялись попарно" in note for note in logic.notes)
    assert run.readiness.verdict is Readiness.READY_WITH_CONDITIONS


def test_gaps_are_disclosed_next_to_critical_defects(tmp_path):
    """NOT_READY used to list only the critical defects; the unexamined parts must still be named."""
    path, document = _doc(tmp_path)
    run = analyse(path, _settings(), MockProvider(_complete(document, logic={"dimensions": []})))
    gaps = coverage_gaps(run)
    assert gaps
    with_critical = run.model_copy(deep=True)
    with_critical.findings = [Finding(id="F-001", scope=Scope.SET, criterion="set_consistent", type=FindingType.AMBIGUITY,
                                      severity=Severity.CRITICAL, title="Критичное замечание", explanation="—")]
    decision = decide(with_critical)
    assert decision.verdict is Readiness.NOT_READY and decision.reasons[-len(gaps):] == gaps
