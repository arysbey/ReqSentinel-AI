"""Local workspace API: saved runs, uploads, jobs, live-mode gating, security boundaries. No model is ever called."""
from __future__ import annotations

import io
import json
import shutil
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from reqsentinel.config import Settings
from reqsentinel.llm.mock import MockProvider
from reqsentinel.models import AnalysisRun, Readiness
from reqsentinel.web.app import WebConfig, create_app

from .conftest import FIXTURES, cashback_answers

ROOT = Path(__file__).resolve().parents[1]
HISTORICAL = ROOT / "artifacts" / "live" / "cashback" / "report.json"
HEADERS = {"X-ReqSentinel": "1"}
KEY = "test-key-not-real"


def _artifacts(tmp_path: Path) -> Path:
    artifacts = tmp_path / "artifacts"
    if HISTORICAL.is_file():
        (artifacts / "live" / "cashback").mkdir(parents=True)
        shutil.copy(HISTORICAL, artifacts / "live" / "cashback" / "report.json")
    else:  # a clean clone has no artifacts: build a saved run with the scripted mock instead
        from reqsentinel.pipeline.run import analyse

        run = analyse(FIXTURES / "loyalty_cashback.md", Settings(api_key=KEY, min_interval_s=0, fallback_models=[]),
                      MockProvider(cashback_answers))
        (artifacts / "replay" / "cashback").mkdir(parents=True)
        (artifacts / "replay" / "cashback" / "report.json").write_text(run.model_dump_json(), encoding="utf-8")
    return artifacts


def _client(tmp_path: Path, **config) -> TestClient:
    settings = config.pop("settings", Settings(api_key=KEY, min_interval_s=0, fallback_models=[], review_batch_size=4))
    app = create_app(WebConfig(artifacts=_artifacts(tmp_path), ui_dist=None, settings=settings, trace_dir=None,
                               allowed_hosts=("testserver", "127.0.0.1", "localhost"), **config))
    return TestClient(app)


def _saved_id(client: TestClient) -> str:
    return client.get("/api/runs").json()["runs"][0]["id"]


def _wait(client: TestClient, job_id: str, timeout: float = 30) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = client.get(f"/api/jobs/{job_id}").json()
        if state["status"] not in ("queued", "running"):
            return state
        time.sleep(0.05)
    raise AssertionError("job did not finish")


# --------------------------------------------------------------------------- status and saved runs


def test_status_shows_live_mode_off_and_never_the_key(tmp_path):
    client = _client(tmp_path)
    response = client.get("/api/status")
    status = response.json()
    assert status["live"]["enabled"] is False and "--allow-live" in status["live"]["reason"]
    assert status["live"]["key_configured"] is True and KEY not in response.text
    assert status["quota"]["probed"] is False and status["quota"]["next_reset"]["almaty"].endswith("(Алматы)")
    assert "жёсткий" in status["limits"]["semantics"] and "мягкий" in status["limits"]["semantics"]
    assert response.headers["content-security-policy"].startswith("default-src 'self'")
    assert response.headers["x-frame-options"] == "DENY" and response.headers["cache-control"] == "no-store"


def test_saved_run_is_labelled_with_its_mode_commit_and_provenance(tmp_path):
    client = _client(tmp_path)
    card = client.get("/api/runs").json()["runs"][0]
    assert card["mode"] in ("LIVE", "MOCK") and card["kind"] == "historical"
    counts = card["counts"]
    assert counts["confirmed"] == counts["established"] + counts["critic_supported"]
    assert counts["defects"] == counts["confirmed"] + counts["unverified"]
    detail = client.get(f"/api/runs/{card['id']}").json()
    assert "Исторический прогон" in detail["meta"]["provenance"] and "анализ не повторялся" in detail["meta"]["provenance"]
    run = AnalysisRun.model_validate(detail["run"])
    assert all(finding.assurance.value in ("established_by_rule", "critic_supported", "unverified") for finding in run.findings)


def test_unknown_runs_and_path_tricks_are_not_found(tmp_path):
    client = _client(tmp_path)
    for path in ("/api/runs/nope", "/api/runs/..%2F..%2Fpyproject.toml", "/api/runs/live-cashback/export/exe",
                 "/api/no-such-method"):
        assert client.get(path).status_code == 404, path


def test_graph_contains_only_requirements_of_the_run(tmp_path):
    client = _client(tmp_path)
    run_id = _saved_id(client)
    run = AnalysisRun.model_validate(client.get(f"/api/runs/{run_id}").json()["run"])
    graph = client.get(f"/api/runs/{run_id}/graph").json()
    ids = {requirement.id for requirement in run.requirements}
    assert {node["id"] for node in graph["nodes"]} == ids
    findings = {finding.id for finding in [*run.findings, *run.rejected_findings]}
    for edge in [*graph["edges"], *graph["relations"]]:
        assert edge["source"] in ids and edge["target"] in ids
    for edge in [*graph["edges"], *graph["groups"]]:
        assert edge["finding_id"] in findings
        assert edge["status"] != "established" or edge["assurance"] in ("established_by_rule", "critic_supported")
    for group in graph["groups"]:
        assert len(group["members"]) >= 3 and set(group["members"]) <= ids


def test_an_item_about_many_requirements_is_one_group_not_a_clique_of_pairs():
    from reqsentinel.web.views import graph_view

    run = AnalysisRun.model_validate_json(HISTORICAL.read_text(encoding="utf-8")) if HISTORICAL.is_file() else None
    if run is None or len(run.requirements) < 4:
        pytest.skip("нужен сохранённый прогон с четырьмя требованиями и больше")
    finding = run.findings[0].model_copy(update={"requirement_ids": [r.id for r in run.requirements[:4]], "id": "F-900"})
    pair = run.findings[0].model_copy(update={"requirement_ids": [r.id for r in run.requirements[:2]], "id": "F-901"})
    graph = graph_view(run.model_copy(update={"findings": [finding, pair], "rejected_findings": []}))
    assert [edge["finding_id"] for edge in graph["edges"]] == ["F-901"]
    assert [(group["finding_id"], len(group["members"])) for group in graph["groups"]] == [("F-900", 4)]


def test_every_export_comes_from_the_same_saved_run(tmp_path):
    client = _client(tmp_path)
    run_id = _saved_id(client)
    run = AnalysisRun.model_validate(client.get(f"/api/runs/{run_id}").json()["run"])
    markdown = client.get(f"/api/runs/{run_id}/export/md")
    assert markdown.status_code == 200 and "attachment" in markdown.headers["content-disposition"]
    assert "Происхождение отчёта" in markdown.text and f"Требований выделено: **{run.summary.requirements_total}**" in markdown.text
    exported = AnalysisRun.model_validate_json(client.get(f"/api/runs/{run_id}/export/json").content)
    assert exported.summary == run.summary and len(exported.findings) == len(run.findings)
    html = client.get(f"/api/runs/{run_id}/export/html").text
    assert html.startswith("<!doctype html>") and "<script" not in html and "Происхождение отчёта" in html
    pdf = client.get(f"/api/runs/{run_id}/export/pdf")
    assert pdf.headers["content-type"] == "application/pdf" and pdf.content.startswith(b"%PDF")
    text = " ".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf.content)).pages)
    assert "Паспорт прогона" in text and "стр. 1 из" in text and "исторический прогон" in text


# --------------------------------------------------------------------------- request boundaries


def test_state_changing_requests_need_the_interface_header_and_a_local_origin(tmp_path):
    client = _client(tmp_path)
    files = {"file": ("doc.md", b"# T\n\nThe system shall work.\n")}
    assert client.post("/api/uploads", files=files).status_code == 403
    assert client.post("/api/uploads", files=files, headers={**HEADERS, "Origin": "https://evil.example"}).status_code == 403
    assert client.post("/api/uploads", files=files, headers={**HEADERS, "Origin": "http://127.0.0.1:8765"}).status_code == 200


def test_requests_for_a_foreign_host_name_are_refused(tmp_path):
    client = _client(tmp_path)
    assert client.get("/api/status", headers={"Host": "rebind.evil.example"}).status_code == 400


@pytest.mark.parametrize(("name", "data", "status", "code"), [
    ("tool.exe", b"MZ binary", 422, "INPUT_UNSUPPORTED_FORMAT"),
    ("spec.pdf", b"# not a pdf", 422, "INPUT"),
    ("spec.md", b"%PDF-1.7 fake", 422, "INPUT"),
    ("spec.md", b"   \n", 422, "INPUT_EMPTY"),
    ("spec.md", b"\x00\x01\x02binary\x00", 422, "INPUT_CORRUPTED"),
    ("spec.md", b"# x\n" + b"a" * (2 * 1024 * 1024 + 10), 413, "INPUT_TOO_LARGE"),
])
def test_upload_validation_explains_the_problem_in_russian(tmp_path, name, data, status, code):
    client = _client(tmp_path)
    response = client.post("/api/uploads", files={"file": (name, data)}, headers=HEADERS)
    assert response.status_code == status
    error = response.json()["error"]
    assert error["code"] == code and error["message"] and any("а" <= char <= "я" for char in error["message"].lower())


def test_upload_name_cannot_escape_the_upload_folder(tmp_path):
    client = _client(tmp_path)
    response = client.post("/api/uploads", files={"file": ("../../..\\evil<name>.md", (FIXTURES / "loyalty_cashback.md").read_bytes())},
                           headers=HEADERS)
    info = response.json()
    assert response.status_code == 200 and "/" not in info["name"] and "\\" not in info["name"] and "<" not in info["name"]
    stored = list((tmp_path / "artifacts" / "web" / "uploads").rglob("*.md"))
    assert len(stored) == 1 and stored[0].parent.parent == tmp_path / "artifacts" / "web" / "uploads"
    assert info["blocks"] > 0 and info["estimate"]["requests_low"] >= 7


@pytest.mark.parametrize("name", ["CON.md", "nul.txt", "com1.markdown", "LPT9.md"])
def test_windows_device_names_are_stored_as_ordinary_files(tmp_path, name):
    from reqsentinel.web.jobs import safe_name

    assert safe_name(name).startswith("_")
    client = _client(tmp_path)
    response = client.post("/api/uploads", files={"file": (name, b"# T\n\nThe system shall work.\n")}, headers=HEADERS)
    assert response.status_code == 200, response.text
    assert list((tmp_path / "artifacts" / "web" / "uploads").rglob("_*"))


def test_upload_errors_never_reveal_server_paths(tmp_path):
    client = _client(tmp_path)
    response = client.post("/api/uploads", files={"file": ("broken.pdf", b"%PDF-1.7\nnot really a pdf")}, headers=HEADERS)
    assert response.status_code == 422
    text = json.dumps(response.json(), ensure_ascii=False)
    assert "uploads" not in text and str(tmp_path) not in text and "artifacts" not in text


def test_malformed_requests_get_a_russian_error_and_security_headers(tmp_path):
    client = _client(tmp_path)
    missing = client.post("/api/uploads", headers=HEADERS)  # no file field
    assert missing.status_code == 422 and missing.json()["error"]["code"] == "INPUT_INVALID"
    assert "detail" not in missing.json()
    refused = client.post("/api/uploads", files={"file": ("doc.md", b"# T")})  # no interface header
    assert refused.status_code == 403
    for response in (missing, refused):
        assert "default-src 'self'" in response.headers["content-security-policy"]
        assert response.headers["x-frame-options"] == "DENY" and response.headers["cache-control"] == "no-store"


def test_unexpected_server_errors_are_reported_without_internals(tmp_path, monkeypatch):
    import reqsentinel.web.app as web_app

    monkeypatch.setattr(web_app, "graph_view", lambda run: (_ for _ in ()).throw(RuntimeError(r"C:\secret\path")))
    client = TestClient(create_app(WebConfig(artifacts=_artifacts(tmp_path), ui_dist=None, settings=Settings(api_key=""),
                                             trace_dir=None, allowed_hosts=("testserver",))), raise_server_exceptions=False)
    response = client.get(f"/api/runs/{_saved_id(client)}/graph")
    assert response.status_code == 500 and response.json()["error"]["code"] == "INTERNAL"
    assert "secret" not in response.text and "Traceback" not in response.text


def test_a_saved_result_with_an_edited_quotation_is_refused(tmp_path):
    artifacts = _artifacts(tmp_path)
    report = next(artifacts.rglob("report.json"))
    data = json.loads(report.read_text(encoding="utf-8"))
    finding = next(item for item in data["findings"] if any(evidence["verified"] for evidence in item["evidence"]))
    evidence = next(item for item in finding["evidence"] if item["verified"])
    evidence["span"]["quote"] = "Кэшбэк составляет 50 % от суммы"  # not in the document
    report.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    client = TestClient(create_app(WebConfig(artifacts=artifacts, ui_dist=None, settings=Settings(api_key=""), trace_dir=None,
                                             allowed_hosts=("testserver",))))
    entry_id = client.get("/api/runs").json()["runs"][0]["id"]
    response = client.get(f"/api/runs/{entry_id}")
    assert response.status_code == 422 and "целостности" in response.json()["error"]["message"]
    assert client.get(f"/api/runs/{entry_id}/export/pdf").status_code == 422


# --------------------------------------------------------------------------- jobs


def _upload(client: TestClient) -> str:
    response = client.post("/api/uploads", files={"file": ("loyalty_cashback.md", (FIXTURES / "loyalty_cashback.md").read_bytes())},
                           headers=HEADERS)
    return response.json()["upload_id"]


def test_dry_run_job_runs_the_real_pipeline_without_a_model_and_is_labelled_mock(tmp_path):
    client = _client(tmp_path)
    job = client.post("/api/analyses", data={"upload_id": _upload(client), "mode": "dry_run"}, headers=HEADERS).json()
    state = _wait(client, job["id"])
    assert state["status"] == "done" and state["verdict"] == Readiness.INCOMPLETE.value
    stages = [event["stage"] for event in state["events"]]
    assert "parse" in stages and "extract" in stages and stages[-1] == "done"
    detail = client.get(f"/api/runs/{state['entry_id']}").json()
    assert detail["meta"]["mode"] == "MOCK" and detail["meta"]["kind"] == "workspace"
    assert "не является анализом" in " ".join(detail["meta"]["incomplete_reasons"])
    assert not list((tmp_path / "artifacts" / "web" / "uploads").rglob("*.md"))  # the uploaded file is not kept


def test_live_mode_is_refused_unless_the_server_allows_it(tmp_path):
    client = _client(tmp_path)
    response = client.post("/api/analyses", data={"upload_id": _upload(client), "mode": "live", "confirm_live": "true",
                                                  "no_confidential_data": "true"}, headers=HEADERS)
    assert response.status_code == 409 and response.json()["error"]["code"] == "LIVE_DISABLED"


def test_live_mode_needs_both_confirmations(tmp_path):
    used: list[str] = []

    def factory(mode: str):
        used.append(mode)
        return MockProvider(cashback_answers)  # stands in for Gemini: the test checks gating, not the model

    client = _client(tmp_path, allow_live=True, provider_factory=factory)
    upload_id = _upload(client)
    refused = client.post("/api/analyses", data={"upload_id": upload_id, "mode": "live", "confirm_live": "true"}, headers=HEADERS)
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "LIVE_NOT_CONFIRMED" and used == []
    job = client.post("/api/analyses", data={"upload_id": upload_id, "mode": "live", "confirm_live": "true",
                                             "no_confidential_data": "true"}, headers=HEADERS).json()
    assert _wait(client, job["id"])["status"] == "done" and used == ["live"]


def test_cancel_stops_the_job_before_the_next_model_request(tmp_path):
    reached, release = threading.Event(), threading.Event()
    calls: list[str] = []

    def handler(stage, system, prompt):
        calls.append(stage)
        if stage == "extract":
            reached.set()
            release.wait(10)
        return cashback_answers(stage, system, prompt)

    client = _client(tmp_path, provider_factory=lambda mode: MockProvider(handler))
    job = client.post("/api/analyses", data={"upload_id": _upload(client), "mode": "dry_run"}, headers=HEADERS).json()
    assert reached.wait(10)
    assert client.post(f"/api/jobs/{job['id']}/cancel", headers=HEADERS).json()["cancel_requested"] is True
    release.set()
    state = _wait(client, job["id"])
    assert state["status"] == "cancelled" and calls == ["extract"]
    run = AnalysisRun.model_validate(client.get(f"/api/runs/{state['entry_id']}").json()["run"])
    assert run.readiness.verdict is Readiness.INCOMPLETE and run.passport.usage.cancelled
    assert run.requirements  # what was obtained before the stop is kept


def test_only_one_job_runs_at_a_time(tmp_path):
    release = threading.Event()

    def handler(stage, system, prompt):
        release.wait(10)
        return cashback_answers(stage, system, prompt)

    client = _client(tmp_path, provider_factory=lambda mode: MockProvider(handler))
    first = client.post("/api/analyses", data={"upload_id": _upload(client), "mode": "dry_run"}, headers=HEADERS).json()
    second = client.post("/api/analyses", data={"upload_id": _upload(client), "mode": "dry_run"}, headers=HEADERS)
    assert second.status_code == 409 and second.json()["error"]["code"] == "BUSY"
    release.set()
    assert _wait(client, first["id"])["status"] == "done"


# --------------------------------------------------------------------------- benchmark


def test_benchmark_is_pending_without_a_summary_and_passes_the_file_through(tmp_path):
    client = _client(tmp_path)
    assert client.get("/api/benchmark").json()["status"] == "pending"
    path = tmp_path / "artifacts" / "benchmark" / "benchmark.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"status": "partial", "runs": []}), encoding="utf-8")
    assert client.get("/api/benchmark").json() == {"status": "partial", "runs": []}
