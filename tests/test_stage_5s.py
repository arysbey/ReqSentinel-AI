"""Stage 5S: the official report kept in the repository is shown by the web interface after a clean clone.

The file is one fixed path chosen by the server configuration; a request can never name a path. No model is called.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from reqsentinel.config import Settings
from reqsentinel.web.app import OFFICIAL_REPORT, ROOT, WebConfig, create_app
from reqsentinel.web.registry import OFFICIAL_ID, OFFICIAL_SOURCE

HOSTS = ("testserver", "127.0.0.1", "localhost")


def _client(artifacts: Path, **config) -> TestClient:
    return TestClient(create_app(WebConfig(artifacts=artifacts, ui_dist=None, settings=Settings(api_key=""),
                                           trace_dir=None, allowed_hosts=HOSTS, **config)))


def _official_copy(tmp_path: Path) -> Path:
    target = tmp_path / "reports" / "official-report.json"
    target.parent.mkdir(parents=True)
    shutil.copy(OFFICIAL_REPORT, target)
    return target


def _ids(client: TestClient) -> list[str]:
    return [run["id"] for run in client.get("/api/runs").json()["runs"]]


def test_the_fixed_path_is_the_report_in_the_repository_and_is_the_default_only_for_the_project_artifacts(tmp_path):
    assert OFFICIAL_REPORT == ROOT / "reports" / "official-report.json"
    assert OFFICIAL_REPORT.is_file()
    assert WebConfig().official_report == OFFICIAL_REPORT  # what `serve` builds
    assert WebConfig(artifacts=tmp_path / "artifacts").official_report is None  # another folder: only by opting in
    assert _ids(_client(tmp_path / "artifacts")) == []


def test_official_report_is_listed_without_an_artifacts_folder_and_is_labelled(tmp_path):
    official = _official_copy(tmp_path)
    client = _client(tmp_path / "no-artifacts-here", official_report=official)
    assert client.get("/api/status").json()["runs"] == 1
    runs = client.get("/api/runs").json()["runs"]
    assert [run["id"] for run in runs] == [OFFICIAL_ID]
    card = runs[0]
    saved = json.loads(official.read_text(encoding="utf-8"))
    assert card["official"] is True and card["kind"] == "historical" and card["error"] is None
    assert card["source"] == OFFICIAL_SOURCE and card["title"].startswith("Официальный отчёт: ")
    assert card["mode"] == saved["passport"]["mode"] == "LIVE"
    assert card["counts"]["requirements"] == len(saved["requirements"])

    detail = client.get(f"/api/runs/{OFFICIAL_ID}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["run"]["passport"]["run_id"] == saved["passport"]["run_id"]
    note = body["meta"]["provenance"]
    assert "Официальный отчёт из репозитория" in note and "анализ не повторялся" in note
    assert "не итоговый официальный отчёт" not in note
    assert str(tmp_path) not in detail.text  # the server path is not revealed

    assert client.get(f"/api/runs/{OFFICIAL_ID}/graph").status_code == 200
    exported = client.get(f"/api/runs/{OFFICIAL_ID}/export/json")
    assert exported.status_code == 200
    assert exported.json()["findings"] == body["run"]["findings"]


def test_a_request_cannot_name_a_path(tmp_path):
    official = _official_copy(tmp_path)
    other = tmp_path / "elsewhere" / "report.json"  # a valid result outside every registered location
    other.parent.mkdir()
    shutil.copy(official, other)
    client = _client(tmp_path / "artifacts", official_report=official)
    for attempt in ("reports/official-report.json", "..%2Freports%2Fofficial-report.json", "official-report.json",
                    "%2e%2e%2felsewhere%2freport.json", "elsewhere", "..%5Celsewhere%5Creport.json",
                    str(other).replace("\\", "%5C").replace("/", "%2F"), other.as_uri()):
        response = client.get(f"/api/runs/{attempt}")
        assert response.status_code == 404, attempt
        assert "passport" not in response.text, attempt
    for query in ({"path": str(other)}, {"file": str(other)}, {"official_report": str(other)}):
        assert _ids(TestClient(client.app)) == [OFFICIAL_ID]
        listed = client.get("/api/runs", params=query).json()["runs"]
        assert [run["id"] for run in listed] == [OFFICIAL_ID]
        assert client.get(f"/api/runs/{OFFICIAL_ID}", params=query).json()["meta"]["source"] == OFFICIAL_SOURCE


def test_a_damaged_or_missing_official_report_is_ignored_without_a_crash(tmp_path):
    official = _official_copy(tmp_path)
    client = _client(tmp_path / "artifacts", official_report=official)
    assert _ids(client) == [OFFICIAL_ID]

    official.write_text(official.read_text(encoding="utf-8")[:2000], encoding="utf-8")  # cut in the middle
    assert _ids(client) == []
    assert client.get("/api/status").json()["runs"] == 0
    assert client.get(f"/api/runs/{OFFICIAL_ID}").status_code == 404
    assert client.get(f"/api/runs/{OFFICIAL_ID}/export/md").status_code == 404

    official.write_text('{"passport": 1}', encoding="utf-8")  # JSON, but not a result
    assert _ids(client) == []

    official.unlink()
    assert _ids(client) == []
    assert client.get(f"/api/runs/{OFFICIAL_ID}").status_code == 404
    assert _ids(_client(tmp_path / "artifacts", official_report=tmp_path / "reports")) == []  # a folder, not a file


def test_an_official_report_with_an_edited_quotation_is_not_shown(tmp_path):
    official = _official_copy(tmp_path)
    data = json.loads(official.read_text(encoding="utf-8"))
    data["requirements"][0]["spans"][0]["quote"] = "текст, которого нет в документе"
    official.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    client = _client(tmp_path / "artifacts", official_report=official)
    assert _ids(client) == []
    assert client.get(f"/api/runs/{OFFICIAL_ID}").status_code == 404


def test_the_same_run_saved_in_artifacts_is_listed_once(tmp_path):
    official = _official_copy(tmp_path)
    artifacts = tmp_path / "artifacts"
    saved = artifacts / "live" / "final"
    saved.mkdir(parents=True)
    shutil.copy(official, saved / "report.json")
    client = _client(artifacts, official_report=official)
    assert _ids(client) == ["live-final"]
    assert client.get("/api/status").json()["runs"] == 1

    shutil.rmtree(saved)  # the saved copy is gone: the official report is shown again, still once
    assert _ids(client) == [OFFICIAL_ID]
