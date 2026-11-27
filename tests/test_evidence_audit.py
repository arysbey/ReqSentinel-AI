"""The independent evidence audit (tools/evidence_audit.py, stage 5З).

Before (5Ж): the ad-hoc check used in the audit archive selected contradictions by `category` (defect, question,
recommendation) instead of `type`, so it examined no contradiction at all and still printed a clean line. Each test
below fails if the audit lets the corresponding defect through.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

from reqsentinel.report.markdown import render_markdown

from .test_stage_5d import _three
from .test_stage_5e import _review

ROOT = Path(__file__).resolve().parents[1]


def _tool():
    spec = importlib.util.spec_from_file_location("evidence_audit", ROOT / "tools" / "evidence_audit.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["evidence_audit"] = module  # its dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


def _clean(tmp_path):
    run = _review(tmp_path, _three)
    return json.loads(run.model_dump_json()), tmp_path / "doc.md", render_markdown(run)


def _two_place(data):
    return next(finding for finding in data["findings"] if finding["type"] in ("contradiction", "inconsistency"))


def test_a_clean_result_passes_and_every_class_is_examined(tmp_path):
    tool = _tool()
    data, source, report = _clean(tmp_path)
    result = tool.audit(data, source, report)
    assert result.errors == []
    expected = sum(finding["type"] in tool.TWO_PLACES for finding in data["findings"])
    assert expected >= 1  # selected by type, as the result records it (the 5Ж check used category and found none)
    assert result.classes["противоречия и несогласованности"] == [expected, expected]
    assert result.classes["проверенные цитаты"][0] == data["summary"]["evidence_verified"] > 0
    assert result.classes["цитаты в Markdown-отчёте"][0] > 0
    assert "Ошибок целостности: 0" in tool.render(result)


def test_a_contradiction_with_a_single_place_is_an_error(tmp_path):
    tool = _tool()
    data, source, _ = _clean(tmp_path)
    finding = _two_place(data)
    verified = [item for item in finding["evidence"] if item["verified"]]
    finding["evidence"] = [verified[0], copy.deepcopy(verified[0])]  # two quotations, one place
    data["summary"]["evidence_verified"] = None
    result = tool.audit(data, source)
    assert any("меньше чем на два разных места" in error for error in result.errors)


def test_an_invalid_evidence_reference_is_an_error(tmp_path):
    tool = _tool()
    data, source, _ = _clean(tmp_path)
    _two_place(data)["evidence"][0]["span"]["block_id"] = "B999"
    assert any("несуществующий блок B999" in error for error in tool.audit(data, source).errors)


def test_a_quotation_not_at_its_stated_lines_is_an_error(tmp_path):
    tool = _tool()
    data, source, _ = _clean(tmp_path)
    span = _two_place(data)["evidence"][0]["span"]
    span["line_start"] = span["line_end"] = 1
    assert any("не найдена в строках 1–1" in error for error in tool.audit(data, source).errors)


def test_a_changed_input_file_is_an_error(tmp_path):
    tool = _tool()
    data, source, _ = _clean(tmp_path)
    source.write_text(source.read_text(encoding="utf-8") + "\nДобавленная строка.\n", encoding="utf-8")
    assert any("SHA-256" in error for error in tool.audit(data, source).errors)


def test_a_report_quotation_absent_from_the_result_is_an_error(tmp_path):
    tool = _tool()
    data, source, report = _clean(tmp_path)
    report += "\n- «Платёж всегда проходит без подтверждения» — строка 3\n"
    assert any("Платёж всегда проходит без подтверждения" in error for error in tool.audit(data, source, report).errors)


def test_a_report_quotation_escaped_by_the_renderer_still_matches_and_a_forged_one_does_not(tmp_path):
    """Found by the stage 5З live dev run: the report writes «<token>» as «&lt;token>», and the audit called the
    quotation missing. Only the renderer's own escapes are undone; a changed word is still an error."""
    from reqsentinel.report.markdown import _text

    tool = _tool()
    data, source, report = _clean(tmp_path)
    span = next(item for finding in data["findings"] for item in finding["evidence"] if item.get("verified"))
    span["span"]["quote"] += " Authorization: Bearer <token> ![x](y)"
    shown = _text("Authorization: Bearer <token> ![x](y)")
    assert "&lt;token>" in shown and "!\\[x]\\(y)" in shown
    escaped = report + f"\n- «{shown}» — строка 3\n"
    assert [e for e in tool.audit(data, source, escaped).errors if e.startswith("в отчёте цитата")] == []
    forged = escaped + f"\n- «{_text('Authorization: Bearer <forged> ![x](y)')}» — строка 3\n"
    errors = [e for e in tool.audit(data, source, forged).errors if e.startswith("в отчёте цитата")]
    assert len(errors) == 1 and "forged" in errors[0]


def test_a_quotation_that_does_not_establish_the_claim_is_only_a_warning(tmp_path):
    """Semantic correctness is not decided by code: a real quotation under an unrelated claim is flagged for a person,
    and integrity still passes (the two are reported apart)."""
    tool = _tool()
    data, source, _ = _clean(tmp_path)
    finding = _two_place(data)
    finding["title"], finding["explanation"] = "Цвет кнопки", "Цвет кнопки на экране входа не задан."
    result = tool.audit(data, source)
    assert result.errors == [] and any(finding["id"] in warning for warning in result.warnings)


def test_a_class_examined_less_than_it_claims_is_an_error():
    tool = _tool()
    result = tool.Audit()
    result.count("противоречия и несогласованности", 2, 1)
    result.close()
    assert result.errors == ["класс «противоречия и несогласованности»: проверено 1 из 2 — проверка пропустила элементы"]


def test_a_pdf_line_check_is_reported_as_skipped_not_passed(tmp_path):
    tool = _tool()
    data, source, _ = _clean(tmp_path)
    data["document"]["format"] = "pdf"
    result = tool.audit(data, source)
    assert result.skipped["сверка цитат с PDF по строкам"] == data["summary"]["evidence_verified"]
    assert "ПРОПУЩЕНО: сверка цитат с PDF по строкам" in tool.render(result)


def test_an_empty_class_is_reported_as_absent_not_as_passed(tmp_path):
    tool = _tool()
    data, source, _ = _clean(tmp_path)
    data["findings"] = [finding for finding in data["findings"] if finding["type"] != "omission"]
    text = tool.render(tool.audit(data, source))
    assert "- пропуски: нет таких" in text
