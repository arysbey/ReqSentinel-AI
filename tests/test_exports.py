"""Report exports with hostile content, the CLI `render` / `serve` guards, and the Benchmark Lab summary export."""
from __future__ import annotations

import importlib
import io
import json
import sys
from pathlib import Path

import pytest
from pypdf import PdfReader

from reqsentinel.cli import main
from reqsentinel.models import AnalysisRun
from reqsentinel.pipeline.run import analyse
from reqsentinel.report.html import render_html
from reqsentinel.report.markdown import render_markdown
from reqsentinel.report.pdf import render_pdf

from .conftest import FIXTURES

ROOT = Path(__file__).resolve().parents[1]
HOSTILE = '<script>alert("x")</script> & <b>жирный</b> <img src=x onerror=alert(1)>'


@pytest.fixture
def run(settings, cashback_provider) -> AnalysisRun:
    return analyse(FIXTURES / "loyalty_cashback.md", settings, cashback_provider)


def _hostile(run: AnalysisRun) -> AnalysisRun:
    first = run.findings[0].model_copy(update={"title": HOSTILE, "explanation": HOSTILE, "suggestion": HOSTILE})
    return run.model_copy(update={"findings": [first, *run.findings[1:]]})


def test_html_export_escapes_text_from_the_document_and_the_model(run):
    page = render_html(_hostile(run), note=HOSTILE)
    assert "<script" not in page.lower() and "<img" not in page.lower()
    assert "<b>жирный</b>" not in page  # the generator's own <b> labels are fine; text from the run never becomes markup
    assert "&lt;script&gt;" in page and "&lt;img src=x onerror=alert(1)&gt;" in page
    assert "default-src 'none'" in page  # the saved page cannot load or run anything even if opened from disk


def test_pdf_export_prints_markup_characters_literally(run):
    pdf = render_pdf(_hostile(run), note=HOSTILE)
    text = "".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)
    assert "<script>alert" in text.replace("\n", "")
    assert "стр. 1 из" in text


def test_markdown_export_keeps_hostile_text_inside_the_report_structure(run):
    markdown = render_markdown(_hostile(run), note=HOSTILE)
    assert markdown.startswith("# ")
    assert "Происхождение отчёта" in markdown


def test_render_command_redraws_a_saved_run_in_every_format(run, tmp_path):
    source = tmp_path / "saved" / "report.json"
    source.parent.mkdir()
    source.write_text(run.model_dump_json(), encoding="utf-8")
    outputs = [tmp_path / f"out.{suffix}" for suffix in ("md", "html", "pdf", "json")]
    argv = ["render", "--from", str(source)]
    for output in outputs:
        argv += ["-o", str(output)]
    assert main(argv) == 0
    assert outputs[2].read_bytes().startswith(b"%PDF")
    assert json.loads(outputs[3].read_text(encoding="utf-8"))["passport"]["run_id"] == run.passport.run_id
    assert "MOCK" in outputs[0].read_text(encoding="utf-8")


def test_render_command_refuses_unknown_formats_and_missing_sources(run, tmp_path, capsys):
    source = tmp_path / "report.json"
    source.write_text(run.model_dump_json(), encoding="utf-8")
    assert main(["render", "--from", str(source), "-o", str(tmp_path / "out.exe")]) != 0
    assert not (tmp_path / "out.exe").exists()
    assert main(["render", "--from", str(tmp_path / "missing.json"), "-o", str(tmp_path / "out.md")]) != 0
    assert "ОШИБКА" in capsys.readouterr().err


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10", "example.com", "::", "::1"])
def test_serve_refuses_any_address_other_than_this_computer(host, capsys, monkeypatch):
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: pytest.fail("сервер не должен запускаться"))
    assert main(["serve", "--host", host]) != 0
    assert "не разрешён" in capsys.readouterr().err


# --------------------------------------------------------------------------- Benchmark Lab summary


@pytest.fixture
def export_summary(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "eval"))
    sys.modules.pop("export_summary", None)
    return importlib.import_module("export_summary")


def _strings(value, found: set[str]) -> set[str]:
    if isinstance(value, str):
        if len(value) >= 12:
            found.add(value)
    elif isinstance(value, dict):
        for item in value.values():
            _strings(item, found)
    elif isinstance(value, list):
        for item in value:
            _strings(item, found)
    return found


def test_benchmark_summary_holds_aggregates_only_never_label_texts(export_summary, monkeypatch, tmp_path):
    monkeypatch.setattr(export_summary, "RUNS", tmp_path / "none")
    summary = json.dumps(export_summary.build(), ensure_ascii=False)
    label_texts: set[str] = set()
    for path in (ROOT / "eval" / "labels").rglob("*.json"):
        _strings(json.loads(path.read_text(encoding="utf-8")), label_texts)
    assert label_texts, "разметка должна существовать, иначе проверка ничего не доказывает"
    leaked = [text for text in label_texts if text in summary]
    assert leaked == []
    data = json.loads(summary)
    assert data["status"] == "pending" and data["runs"] == []
    assert data["protocol"]["frozen"] is True


def test_benchmark_summary_copies_scores_from_the_scorer_and_never_computes_its_own(export_summary, monkeypatch, tmp_path):
    folder = tmp_path / "20261126-heldout"
    folder.mkdir()
    documents = [{"system": system, "status": "COMPLETED", "tokens": 100} for system in ("pipeline", "baseline")]
    # since stage 5Ж the manifest names the requested systems and each of them must have left predictions
    (folder / "manifest.json").write_text(json.dumps({"split": "heldout", "mode": "LIVE", "model": "m", "documents": documents,
                                                      "systems": ["pipeline", "baseline"], "attempts_total": 7}),
                                          encoding="utf-8")
    for system in ("pipeline", "baseline"):
        (folder / system).mkdir()
        (folder / system / "heldout__d1.prediction.json").write_text(json.dumps({"system": system}), encoding="utf-8")
    row = {"documents": 1, "strict": {"precision": 0.123, "recall": 0.456, "f1": 0.189, "tp": 1, "fp": 7, "fn": 2},
           "lenient": {"precision": 0.5, "recall": 0.6, "f1": 0.545, "tp": 3, "fp": 3, "fn": 2}}
    (folder / "score.json").write_text(json.dumps({"summary": {"pipeline": {"heldout": row}}, "paired": {"heldout": ["d1"]},
                                                   "excluded": [], "bootstrap": []}), encoding="utf-8")
    monkeypatch.setattr(export_summary, "RUNS", tmp_path)
    summary = export_summary.build()
    # Stage 5З (was: "complete"): a v1 score.json is historical — its numbers are copied, but it supports neither a
    # comparison nor the final status; only a protocol v2 score can (eval/PROTOCOL.md).
    assert summary["status"] == "partial"
    scored = summary["runs"][0]
    assert scored["paired_valid"] is False and scored["protocol"].startswith("v1")
    assert any("историческому протоколу v1" in note for note in scored["notes"])
    assert scored["scores"]["pipeline"]["strict"]["precision"] == 0.123
    assert scored["scores"]["pipeline"]["lenient"]["f1"] == 0.545
    assert scored["system_pairs"] == 1 and scored["attempts"] == 7 and scored["tokens"] == 200
    v2 = {"protocol": export_summary.PROTOCOL, "claim": "complete", "comparison": True, "blind": True, "exposed": [],
          "denominators": {"declared": 1, "paired": 1, "excluded": 0, "cells": 2, "cells_completed": 2},
          "summary": {"pipeline": {"heldout": row}}, "paired": ["heldout/d1"], "excluded": [], "bootstrap": []}
    (folder / "score_v2.json").write_text(json.dumps(v2), encoding="utf-8")
    final = export_summary.build()  # the same numbers under v2, complete grid, no exposed document: the evaluation
    assert final["status"] == "complete" and final["runs"][0]["paired_valid"] is True
    assert final["runs"][0]["scores"]["pipeline"]["strict"]["precision"] == 0.123
    assert final["runs"][0]["system_pairs"] == 1
    exposed = {**v2, "blind": False, "exposed": [{"document": "heldout/d1", "reason": "archive shown outside"}]}
    (folder / "score_v2.json").write_text(json.dumps(exposed), encoding="utf-8")
    shown = export_summary.build()
    assert shown["status"] == "partial", "потенциально раскрытый документ не даёт итоговой оценки"
    assert any("Не слепой результат" in note for note in shown["runs"][0]["notes"])
    (folder / "score_v2.json").write_text(json.dumps({**v2, "claim": "partial"}), encoding="utf-8")
    assert export_summary.build()["status"] == "partial"
    (folder / "score_v2.json").unlink()
    (folder / "baseline" / "heldout__d1.prediction.json").unlink()  # a requested system without predictions
    unpaired = export_summary.build()
    assert unpaired["status"] == "partial" and unpaired["runs"][0]["paired_valid"] is False
    assert any("Парное сравнение не установлено" in note for note in unpaired["runs"][0]["notes"])
    (folder / "baseline" / "heldout__d1.prediction.json").write_text(json.dumps({"system": "baseline"}), encoding="utf-8")
    (folder / "manifest.json").write_text(json.dumps({"split": "heldout", "mode": "REPLAY", "model": "m",
                                                      "systems": ["pipeline", "baseline"], "documents": documents}),
                                          encoding="utf-8")
    replayed = export_summary.build()
    assert replayed["status"] == "partial", "метрики по REPLAY не могут быть итоговой оценкой"
    assert any("не живой вывод" in note for note in replayed["runs"][0]["notes"])
    (folder / "score.json").unlink()
    unscored = export_summary.build()
    assert unscored["status"] == "pending" and unscored["runs"][0]["scores"] is None
