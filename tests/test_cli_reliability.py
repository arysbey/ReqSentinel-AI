"""Milestone 4A: functional reliability of the `review` command around failures.

- an unreadable document gets a diagnostic report at --output (exit 3), even without a key, and stale files of an
  earlier run at the requested paths are removed instead of sitting next to the diagnosis;
- a failing renderer never loses the analysis result: the JSON is saved first and the error says how to rebuild;
- a missing Cyrillic PDF font stops the command before any model request;
- a key rejected after the first answer stops the run like a quota stop (INCOMPLETE report, exit 10, no further
  requests), while a key rejected on the first request stays a configuration error (exit 4, nothing written);
- a trace file that cannot be written does not stop the analysis and is disclosed;
- Ctrl+C names what was kept and that the official report needs a fresh run.
All model traffic goes through a recorded httpx transport or the scripted MockProvider; nothing reaches the network.
"""
from __future__ import annotations

import json

import httpx
import pytest

from reqsentinel import errors
from reqsentinel.cli import main, save_reports
from reqsentinel.config import Settings
from reqsentinel.llm import gemini
from reqsentinel.llm.mock import MockProvider
from reqsentinel.models import AnalysisRun
from reqsentinel.pipeline.run import analyse

from .conftest import FIXTURES, cashback_answers

CASHBACK = FIXTURES / "loyalty_cashback.md"
KEY = "k" * 30


def _cli(monkeypatch, tmp_path, *arguments: str, key: str | None = KEY) -> int:
    monkeypatch.chdir(tmp_path)
    if key:
        monkeypatch.setenv("GEMINI_API_KEY", key)
    monkeypatch.setenv("REQSENTINEL_MIN_INTERVAL_S", "0")
    monkeypatch.setenv("REQSENTINEL_MAX_RETRIES", "0")
    return main(list(arguments))


def _answer(payload: dict) -> httpx.Response:
    return httpx.Response(200, json={
        "candidates": [{"content": {"parts": [{"text": json.dumps(payload, ensure_ascii=False)}]}, "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 50, "totalTokenCount": 150}})


def _recorded_gemini(monkeypatch, responses) -> list[httpx.Request]:
    """GeminiProvider as the CLI builds it, with a recorded transport: `responses(n, system, prompt)` answers request n."""
    sent: list[httpx.Request] = []
    real = gemini.GeminiProvider

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        body = json.loads(request.content)
        return responses(len(sent), body["systemInstruction"]["parts"][0]["text"], body["contents"][0]["parts"][0]["text"])

    def factory(settings, notify=lambda message: None):
        return real(settings, transport=httpx.MockTransport(handler), sleep=lambda _: None, notify=notify)

    monkeypatch.setattr(gemini, "GeminiProvider", factory)
    return sent


@pytest.fixture(scope="module")
def cashback_run() -> AnalysisRun:
    settings = Settings(api_key="test-key-not-real", min_interval_s=0, max_retries=2, review_batch_size=4, fallback_models=[])
    return analyse(CASHBACK, settings, MockProvider(cashback_answers))


@pytest.mark.parametrize("name, content, code", [
    ("broken.pdf", b"%PDF-1.4\n%garbage that is not a PDF body\n", "INPUT_"),
    ("empty.md", b"", "INPUT_EMPTY"),
    ("binary.md", bytes(range(0, 32)) * 8, "INPUT_CORRUPTED"),  # control bytes: binary data, not a text document
])
def test_an_unreadable_document_gets_a_diagnostic_report_even_without_a_key(monkeypatch, tmp_path, capsys, name, content, code):
    (tmp_path / name).write_bytes(content)
    report = tmp_path / "report.md"
    for stale in ("report.json", "report.html"):  # an earlier run's files at the paths of this run
        (tmp_path / stale).write_text("old result", encoding="utf-8")
    exit_code = _cli(monkeypatch, tmp_path, "review", "--input", name, "--output", str(report),
                     "--html-output", "report.html", key=None)
    assert exit_code == errors.EXIT_INPUT
    text = report.read_text(encoding="utf-8")
    assert "ПРОВЕРКА НЕ ВЫПОЛНЯЛАСЬ" in text and code in text and name in text
    assert "Обращений к модели не было" in text and "ГОТОВ" not in text
    assert not (tmp_path / "report.json").exists() and not (tmp_path / "report.html").exists()
    assert "report.json" in text and "report.html" in text  # the removal is disclosed
    assert "ОШИБКА" in capsys.readouterr().err


def test_a_document_name_cannot_inject_markup_into_the_diagnostic(monkeypatch, tmp_path):
    name = "x](javascript:alert(1)) <img src=x> | col.md"
    try:
        (tmp_path / name).write_bytes(b"")
    except OSError:
        pytest.skip("this file system does not allow such a name")
    report = tmp_path / "report.md"
    assert _cli(monkeypatch, tmp_path, "review", "--input", name, "--output", str(report)) == errors.EXIT_INPUT
    text = report.read_text(encoding="utf-8")
    assert "<img" not in text and "](javascript" not in text


def test_the_output_equal_to_the_input_is_refused_without_a_diagnostic(monkeypatch, tmp_path):
    source = tmp_path / "requirements.md"
    source.write_bytes(b"")
    assert _cli(monkeypatch, tmp_path, "review", "--input", str(source), "--output", str(source)) == errors.EXIT_OUTPUT
    assert source.read_bytes() == b""  # the input is never overwritten, not even by a diagnosis


def test_a_renderer_failure_keeps_the_result_and_removes_stale_reports(monkeypatch, tmp_path, cashback_run):
    from reqsentinel.report import markdown

    output, json_output, html_output = tmp_path / "r.md", tmp_path / "r.json", tmp_path / "r.html"
    output.write_text("old report", encoding="utf-8")
    html_output.write_text("old html", encoding="utf-8")
    real = markdown.render_markdown
    monkeypatch.setattr(markdown, "render_markdown", lambda run, note=None: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(errors.OutputError) as caught:
        save_reports(cashback_run, output, json_output, html_output)
    assert "render --from" in caught.value.hint and str(json_output) in caught.value.message
    assert AnalysisRun.model_validate_json(json_output.read_text(encoding="utf-8")).passport.run_id == cashback_run.passport.run_id
    assert not output.exists() and not html_output.exists()

    monkeypatch.setattr(markdown, "render_markdown", real)  # the recovery the message names works, without the model
    assert main(["render", "--from", str(json_output), "--output", str(output)]) == errors.EXIT_OK
    assert cashback_run.passport.run_id in output.read_text(encoding="utf-8")


def test_a_renderer_failure_without_json_writes_a_rescue_copy(monkeypatch, tmp_path, cashback_run):
    from reqsentinel.report import html

    monkeypatch.setattr(html, "render_html", lambda run, note=None: (_ for _ in ()).throw(ValueError("bad html")))
    output = tmp_path / "r.md"
    with pytest.raises(errors.OutputError) as caught:
        save_reports(cashback_run, output, None, tmp_path / "r.html")
    rescue = tmp_path / "r.rescue.json"
    assert rescue.is_file() and str(rescue) in caught.value.message and "ValueError" in caught.value.message
    assert not output.exists()


def test_a_missing_pdf_font_stops_before_any_model_request(monkeypatch, tmp_path):
    from reqsentinel.report import pdf

    def no_font():
        raise errors.OutputError("Для PDF не найден шрифт с кириллицей.", "Установите шрифт.")

    monkeypatch.setattr(pdf, "load_fonts", no_font)
    sent = _recorded_gemini(monkeypatch, lambda number, system, prompt: pytest.fail("no request may be sent"))
    assert _cli(monkeypatch, tmp_path, "review", "--input", str(CASHBACK), "--output", "r.md",
                "--pdf-output", "r.pdf") == errors.EXIT_OUTPUT
    assert sent == [] and not (tmp_path / "r.md").exists()


def test_a_key_rejected_mid_run_gives_an_incomplete_report_and_no_further_requests(monkeypatch, tmp_path, capsys):
    def responses(number, system, prompt):
        if number == 1:
            return _answer(cashback_answers("extract", system, prompt))
        return httpx.Response(401, json={"error": {"code": 401, "message": "API key expired", "status": "UNAUTHENTICATED"}})

    sent = _recorded_gemini(monkeypatch, responses)
    report = tmp_path / "r.md"
    assert _cli(monkeypatch, tmp_path, "review", "--input", str(CASHBACK), "--output", str(report),
                "--no-fallback") == errors.EXIT_INCOMPLETE
    assert len(sent) == 2  # the stop is final: nothing is sent after the rejected request
    run = AnalysisRun.model_validate_json((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert run.passport.status == "INCOMPLETE" and len(run.requirements) > 0  # the extraction already paid for is kept
    assert any("перестал принимать ключ" in reason for reason in run.passport.incomplete_reasons)
    assert "АНАЛИЗ НЕ ЗАВЕРШЁН" in report.read_text(encoding="utf-8")


def test_a_model_not_found_gives_an_incomplete_report_not_a_crash(monkeypatch, tmp_path):
    """README, exit codes: a model failure during `review` never returns 5; it ends in a report with exit 10."""
    sent = _recorded_gemini(monkeypatch, lambda number, system, prompt: httpx.Response(
        404, json={"error": {"code": 404, "message": "models/x is not found", "status": "NOT_FOUND"}}))
    report = tmp_path / "r.md"
    assert _cli(monkeypatch, tmp_path, "review", "--input", str(CASHBACK), "--output", str(report), "--model", "x",
                "--no-fallback") == errors.EXIT_INCOMPLETE
    assert len(sent) == 1 and "АНАЛИЗ НЕ ЗАВЕРШЁН" in report.read_text(encoding="utf-8")


def test_a_key_rejected_on_the_first_request_is_a_configuration_error(monkeypatch, tmp_path, capsys):
    sent = _recorded_gemini(monkeypatch, lambda number, system, prompt: httpx.Response(
        403, json={"error": {"code": 403, "message": "permission denied", "status": "PERMISSION_DENIED"}}))
    assert _cli(monkeypatch, tmp_path, "review", "--input", str(CASHBACK), "--output", "r.md",
                "--no-fallback") == errors.EXIT_CONFIG
    assert len(sent) == 1 and not (tmp_path / "r.md").exists()
    assert "отклонил ключ" in capsys.readouterr().err


def test_an_unwritable_trace_does_not_stop_the_analysis_and_is_disclosed(tmp_path):
    blocked = tmp_path / "traces"
    blocked.write_text("a file where the trace folder should be", encoding="utf-8")
    messages: list[str] = []
    settings = Settings(api_key="test-key-not-real", min_interval_s=0, max_retries=2, review_batch_size=4, fallback_models=[])
    run = analyse(CASHBACK, settings, MockProvider(cashback_answers), trace_dir=blocked, progress=messages.append)
    assert run.passport.status == "COMPLETED"
    assert any("не записано файлов трассировки" in message for message in messages)


def test_every_call_records_when_it_ended_for_the_live_timeline(cashback_run):
    """Live instrumentation: time to the requirement list (extract), to the first assessments and stage latencies come
    from `ended_at_s`, measured from the start of the run; the offline run only proves the field is filled and ordered."""
    ends = [call.ended_at_s for call in cashback_run.llm_calls]
    assert all(end is not None for end in ends) and ends == sorted(ends)
    assert cashback_run.llm_calls[0].stage == "extract"
    assert ends[-1] <= cashback_run.passport.duration_s + 0.1


def test_ctrl_c_names_the_kept_answers_and_the_need_for_a_fresh_run(monkeypatch, tmp_path, capsys):
    from reqsentinel.pipeline import run as pipeline_run

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(pipeline_run, "analyse", interrupted)
    _recorded_gemini(monkeypatch, lambda number, system, prompt: pytest.fail("no request may be sent"))
    assert _cli(monkeypatch, tmp_path, "review", "--input", str(CASHBACK), "--output", "r.md",
                "--trace-dir", "traces") == 130
    message = capsys.readouterr().err
    assert "--resume" in message and "новый чистый прогон" in message
