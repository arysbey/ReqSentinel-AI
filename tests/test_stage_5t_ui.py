"""Stage 5Т: the evaluation page shows the measured results of the submitted engine from one tracked file."""
from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from reqsentinel.config import Settings
from reqsentinel.web import app as web_app
from reqsentinel.web.app import WebConfig, create_app

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "reports" / "measured-results-5r.json"
DIST = ROOT / "ui" / "dist"


def _client(tmp_path: Path) -> TestClient:
    config = WebConfig(artifacts=tmp_path / "artifacts", ui_dist=None, settings=Settings(api_key="", min_interval_s=0))
    return TestClient(create_app(config), base_url="http://127.0.0.1")


def test_measured_results_file_holds_the_measured_facts():
    data = json.loads(RESULTS.read_text(encoding="utf-8"))
    systems = {s["key"]: s for s in data["defective"]["systems"]}
    assert data["defective"]["labelled_defects"] == 5
    assert systems["pipeline_live"]["mode"] == "LIVE"
    assert systems["pipeline_live"]["strict"] == {"precision": 1.0, "recall": 0.8, "f1": 0.89, "tp": 4, "fp": 0, "fn": 1}
    assert systems["pipeline_replay"]["mode"] == "REPLAY"
    assert systems["pipeline_replay"]["strict"] == {"precision": 1.0, "recall": 1.0, "f1": 1.0, "tp": 5, "fp": 0, "fn": 0}
    assert systems["single_live"]["strict"] == {"precision": 0.42, "recall": 1.0, "f1": 0.59, "tp": 5, "fp": 7, "fn": 0}
    assert systems["pipeline_live"]["lenient"] == {"precision": 0.8, "recall": 0.8, "f1": 0.8}
    assert systems["pipeline_replay"]["lenient"] == {"precision": 0.83, "recall": 1.0, "f1": 0.91}
    assert systems["single_live"]["lenient"] == {"precision": 0.42, "recall": 1.0, "f1": 0.59}
    for s in systems.values():  # the counts and the rounded metrics agree with each other
        m = s["strict"]
        assert m["tp"] + m["fn"] == 5
        assert round(m["tp"] / (m["tp"] + m["fp"]), 2) == m["precision"]
        assert round(m["tp"] / (m["tp"] + m["fn"]), 2) == m["recall"]
    assert data["clean"]["pipeline"] == {"defects": 0, "unnecessary_questions": 1, "verdict": "готов с условиями"}
    assert data["clean"]["single"] == {"findings": 0}
    cost = {c["key"]: c for c in data["defective"]["cost"]}
    assert (cost["pipeline"]["usd"], cost["pipeline"]["seconds"]) == (0.49, 275)
    assert (cost["single"]["usd"], cost["single"]["seconds"]) == (0.05, 24)
    assert data["model"] == {"provider": "Anthropic", "name": "claude-sonnet-5-5"}
    assert len(data["limitations"]) == 4 and any("REPLAY" in x for x in data["limitations"])


def test_endpoint_serves_the_tracked_file_unchanged(tmp_path):
    response = _client(tmp_path).get("/api/measured-results")
    assert response.status_code == 200
    body = response.json()
    assert body.pop("status") == "ok"
    assert body == json.loads(RESULTS.read_text(encoding="utf-8"))


def test_endpoint_is_read_only_and_takes_no_path(tmp_path):
    client = _client(tmp_path)
    assert client.post("/api/measured-results", headers={"x-reqsentinel": "1"}).status_code in (404, 405)
    other = client.get("/api/measured-results", params={"path": "../pyproject.toml", "file": "uv.lock"})
    assert other.json() == client.get("/api/measured-results").json()
    assert client.get("/api/measured-results/../../pyproject.toml").status_code in (404, 405)


def test_missing_or_damaged_file_is_reported_not_invented(tmp_path, monkeypatch):
    monkeypatch.setattr(web_app, "MEASURED_RESULTS", tmp_path / "absent.json")
    assert _client(tmp_path).get("/api/measured-results").json()["status"] == "missing"
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(web_app, "MEASURED_RESULTS", broken)
    assert _client(tmp_path).get("/api/measured-results").status_code == 422


def test_benchmark_endpoint_is_unchanged_without_a_summary(tmp_path):
    assert _client(tmp_path).get("/api/benchmark").json()["status"] == "pending"


def test_ui_source_takes_numbers_from_the_endpoint_and_marks_the_historical_block():
    source = (ROOT / "ui" / "src" / "pages" / "Benchmark.tsx").read_text(encoding="utf-8")
    assert "/api/measured-results" in source
    assert "Историческое сравнение: прежний движок" in source
    assert "measured-limitations" in source
    for literal in ("0.89", "0,89", "0.42", "0,42", "0.49", "0,49", "275"):  # measured values are not hard-coded
        assert literal not in source


def test_built_bundle_contains_the_new_page():
    bundle = "".join(p.read_text(encoding="utf-8") for p in (DIST / "assets").glob("*.js"))
    assert "/api/measured-results" in bundle
    assert "Историческое сравнение: прежний движок" in bundle


def test_value_page_has_the_labour_calculation_with_guarded_roi():
    source = (ROOT / "ui" / "src" / "pages" / "Value.tsx").read_text(encoding="utf-8")
    assert "(num(v.n) * (num(v.t_manual) - num(v.t_assisted))) / 60" in source
    assert "num(v.n) * num(v.c_ai) + num(v.c_fixed)" in source
    assert "costs > 0 ? (net / costs) * 100 : null" in source
    assert "annual: net * 12" in source
    bundle = "".join(p.read_text(encoding="utf-8") for p in (DIST / "assets").glob("*.js"))
    assert "Экономия трудозатрат: расчёт" in bundle and "не определён: расходы равны нулю" in bundle
