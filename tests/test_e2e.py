"""Browser end-to-end tests of the local workspace (Playwright driving the installed Microsoft Edge, headless).

The server runs in-process on a free loopback port with a temporary artifacts folder: copies of genuine historical
runs when they exist locally, plus one run produced by the scripted `MockProvider`. Live mode is off and no API key is
configured, so nothing here can reach a model. Playwright never downloads a browser: without Edge or without a built
interface (`ui/dist`) the module is skipped, and the skip reason says why.
"""
from __future__ import annotations

import json
import shutil
import socket
import threading
import time
from pathlib import Path

import pytest

from reqsentinel.config import Settings
from reqsentinel.llm.mock import MockProvider
from reqsentinel.web.app import WebConfig, create_app

from .conftest import FIXTURES, cashback_answers

ROOT = Path(__file__).resolve().parents[1]
UI_DIST = ROOT / "ui" / "dist"
HISTORICAL = {"live": ("official-b366ec8", "cashback-pdf"), "replay": ("official-min6",)}
OFFICIAL = "live-official-b366ec8"
MOCK = "web-mock-cashback"
ROUTES = ("/", "/studio", "/requirements", "/evidence", "/graph", "/decisions", "/reports", "/benchmark", "/value",
          "/monitor")

sync_api = pytest.importorskip("playwright.sync_api", reason="Playwright не установлен (uv sync --group dev)")
if not (UI_DIST / "index.html").is_file():
    pytest.skip("интерфейс не собран: python tools/node.py npm run build", allow_module_level=True)


# --------------------------------------------------------------------------- server and browser


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _artifacts(base: Path) -> tuple[Path, list[str]]:
    from reqsentinel.pipeline.run import analyse

    artifacts = base / "artifacts"
    copied = []
    for folder, names in HISTORICAL.items():
        for name in names:
            source = ROOT / "artifacts" / folder / name / "report.json"
            if source.is_file():
                (artifacts / folder / name).mkdir(parents=True)
                shutil.copy(source, artifacts / folder / name / "report.json")
                copied.append(f"{folder}-{name}")
    run = analyse(FIXTURES / "loyalty_cashback.md", Settings(api_key="test-key-not-real", min_interval_s=0,
                                                            fallback_models=[], review_batch_size=4),
                  MockProvider(cashback_answers))
    (artifacts / "web" / "runs" / "mock-cashback").mkdir(parents=True)
    (artifacts / "web" / "runs" / "mock-cashback" / "report.json").write_text(run.model_dump_json(), encoding="utf-8")
    return artifacts, copied


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    import uvicorn

    artifacts, copied = _artifacts(tmp_path_factory.mktemp("e2e"))
    config = WebConfig(artifacts=artifacts, ui_dist=UI_DIST, settings=Settings(api_key="", min_interval_s=0),
                       allow_live=False, trace_dir=None)
    port = _free_port()
    uv = uvicorn.Server(uvicorn.Config(create_app(config), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=uv.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not uv.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert uv.started, "сервер не запустился"
    yield {"base": f"http://127.0.0.1:{port}", "artifacts": artifacts, "historical": copied}
    uv.should_exit = True
    thread.join(timeout=10)


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as playwright:
        try:
            edge = playwright.chromium.launch(channel="msedge", headless=True)
        except Exception as error:  # noqa: BLE001 - any launch failure means "no usable Edge here"
            pytest.skip(f"Microsoft Edge недоступен для Playwright: {error}")
        yield edge
        edge.close()


class Console:
    """Collects browser console errors and page exceptions; requests a test expects to fail are listed explicitly."""

    def __init__(self, page):
        self.errors: list[str] = []
        page.on("console", lambda message: message.type == "error" and self.errors.append(message.text))
        page.on("pageerror", lambda error: self.errors.append(f"pageerror: {error}"))

    def unexpected(self, *allowed_statuses: int) -> list[str]:
        """Errors other than "Failed to load resource: ... status of N (...)" for the HTTP statuses a test provokes."""
        allowed = tuple(f"status of {status} " for status in allowed_statuses)
        return [text for text in self.errors
                if not (text.startswith("Failed to load resource") and any(marker in text for marker in allowed))]


@pytest.fixture
def ctx(browser, server):
    context = browser.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True, locale="ru-RU")
    page = context.new_page()
    page.set_default_timeout(15000)
    console = Console(page)
    yield {"page": page, "base": server["base"], "console": console, "server": server, "context": context}
    context.close()


def _open(ctx, route: str, run_id: str | None = None):
    page = ctx["page"]
    page.goto(ctx["base"] + "/#" + route)
    if run_id:
        page.get_by_test_id("run-select").select_option(run_id)
        sync_api.expect(page.get_by_test_id("run-select")).to_have_value(run_id)
    return page


def _api(ctx, path: str) -> dict:
    response = ctx["page"].request.get(ctx["base"] + path)
    assert response.ok, f"{path}: {response.status}"
    return response.json()


def _needs_historical(ctx, entry_id: str) -> None:
    if entry_id not in ctx["server"]["historical"]:
        pytest.skip(f"в artifacts нет исторического прогона {entry_id} (каталог artifacts не входит в Git)")


def _subject(ctx) -> str:
    """The genuine official run when it exists locally, otherwise the scripted mock run."""
    return OFFICIAL if OFFICIAL in ctx["server"]["historical"] else MOCK


expect = sync_api.expect


# --------------------------------------------------------------------------- historical reports


def test_command_center_labels_every_saved_run_with_its_mode_and_origin(ctx):
    page = _open(ctx, "/")
    expect(page.get_by_test_id("live-state")).to_have_text("недоступен")
    expect(page.get_by_test_id("live-reason")).not_to_be_empty()
    expect(page.get_by_test_id("quota-reset")).not_to_be_empty()
    mock_card = page.get_by_test_id("run-card-" + MOCK)
    expect(mock_card).to_contain_text("MOCK: модель не вызывалась")
    expect(mock_card).to_contain_text("Прогон рабочего пространства")
    for entry_id in ctx["server"]["historical"]:
        card = page.get_by_test_id("run-card-" + entry_id)
        expect(card).to_contain_text("Исторический прогон")
        expect(card).to_contain_text("коммит ")
        if entry_id.startswith("replay-"):
            expect(card).to_contain_text("REPLAY: воспроизведение записанных ответов")
    assert ctx["console"].unexpected() == []


def test_historical_report_shows_provenance_and_candidates_not_confirmed_defects(ctx):
    _needs_historical(ctx, OFFICIAL)
    page = _open(ctx, "/reports", OFFICIAL)
    meta = _api(ctx, f"/api/runs/{OFFICIAL}")["meta"]
    banner = page.get_by_test_id("run-banner")
    expect(banner).to_contain_text("LIVE")
    expect(banner).to_contain_text("Исторический прогон")
    expect(banner).to_contain_text("коммит " + meta["git_commit"][:7])
    expect(page.get_by_test_id("provenance")).to_contain_text("Это не итоговый официальный отчёт для сдачи")
    expect(page.get_by_test_id("count-confirmed").first).to_have_text("0")  # the historical version had no critic
    expect(page.get_by_test_id("count-unverified").first).to_have_text(str(meta["counts"]["unverified"]))
    expect(page.get_by_test_id("reasons")).to_contain_text("без семантической проверки")
    assert ctx["console"].unexpected() == []


# --------------------------------------------------------------------------- requirements, evidence, cross-references


def test_requirement_filters_narrow_the_table_and_a_row_opens_its_evidence(ctx):
    run_id = _subject(ctx)
    page = _open(ctx, "/requirements", run_id)
    run = _api(ctx, f"/api/runs/{run_id}")["run"]
    total = len(run["requirements"])
    with_defects = {rid for finding in run["findings"] if finding["category"] == "defect" for rid in finding["requirement_ids"]}
    expected = sum(requirement["id"] in with_defects for requirement in run["requirements"])
    expect(page.get_by_test_id("req-count")).to_have_text(f"Показано {total} из {total}")
    page.get_by_test_id("filter-defects").select_option("yes")
    expect(page.get_by_test_id("req-count")).to_have_text(f"Показано {expected} из {total}")
    page.get_by_test_id("filter-defects").select_option("")
    first = run["requirements"][0]
    page.get_by_test_id("filter-search").fill(first["id"])
    expect(page.get_by_test_id("req-row-" + first["id"])).to_be_visible()
    page.get_by_test_id("filter-search").fill("строка, которой нет ни в одном требовании")
    expect(page.get_by_test_id("req-count")).to_have_text(f"Показано 0 из {total}")
    page.get_by_test_id("filter-search").fill("")
    page.get_by_test_id("req-row-" + first["id"]).click()
    expect(page).to_have_url(f"{ctx['base']}/#/evidence?r={first['id']}")
    expect(page.get_by_test_id("requirement-" + first["id"])).to_contain_text(first["statement"][:40])
    assert ctx["console"].unexpected() == []


def test_evidence_inspector_steps_through_every_quoted_place_and_cross_references(ctx):
    run_id = _subject(ctx)
    run = _api(ctx, f"/api/runs/{run_id}")["run"]
    finding = next(item for item in run["findings"] if sum(evidence["verified"] for evidence in item["evidence"]) >= 2)
    places = sum(evidence["verified"] and evidence["span"] is not None for evidence in finding["evidence"])
    page = _open(ctx, "/requirements", run_id)
    page.goto(f"{ctx['base']}/#/evidence?f={finding['id']}")
    position = page.get_by_test_id("evidence-pos")
    expect(position).to_contain_text(f"Место 1 из {places}")
    first_place = position.inner_text()
    page.get_by_test_id("evidence-next").click()
    expect(position).to_contain_text(f"Место 2 из {places}")
    assert position.inner_text() != first_place
    page.get_by_test_id("evidence-prev").click()
    expect(position).to_have_text(first_place)
    marks = page.get_by_test_id("evidence-mark")
    assert marks.count() >= 1
    quote = next(evidence["span"]["quote"] for evidence in finding["evidence"] if evidence["verified"])
    expect(page.get_by_test_id("doc-viewer")).to_contain_text(quote[:30])
    linked = [rid for rid in finding["requirement_ids"] if any(r["id"] == rid for r in run["requirements"])]
    if linked:  # cross-reference: finding → requirement → the same finding listed back
        page.locator(f'a[href="#/evidence?r={linked[0]}"]').first.click()
        card = page.get_by_test_id("requirement-" + linked[0])
        expect(card).to_contain_text(finding["id"])
        card.get_by_role("link", name=finding["id"]).first.click()
        expect(page.get_by_test_id("evidence-pos")).to_contain_text(f"из {places}")
    assert ctx["console"].unexpected() == []


def test_switching_runs_never_shows_the_previous_runs_result_while_the_new_one_loads(ctx):
    """Regression (stage 5Ж): after a run was selected, the workspace kept the previously loaded run on screen until the
    new one arrived, so a page could show run A's findings under run B's selection. This was the cause of the
    intermittent failure of the evidence-inspector test above: the default run and the selected run both have an F-002
    with two quoted places, and the outcome depended on which server answer arrived first. The selected run's answer
    is held here, so the check is deterministic."""
    runs = [run for run in _api(ctx, "/api/runs")["runs"] if not run.get("error")]
    page = _open(ctx, "/reports")
    banner = page.get_by_test_id("run-banner")
    expect(banner).to_be_visible()
    first = page.get_by_test_id("run-select").input_value()
    shown = next(run for run in runs if run["id"] == first)
    other = next((run for run in runs if run["id"] != first
                  and (run.get("started_at") or "")[:16] != (shown.get("started_at") or "")[:16]), None)
    if other is None:
        pytest.skip("нужно минимум два различимых сохранённых прогона")
    before = banner.inner_text()
    held = []
    page.route(f"**/api/runs/{other['id']}", lambda route: held.append(route))  # the selected run's answer is held
    page.get_by_test_id("run-select").select_option(other["id"])
    expect(page.get_by_test_id("run-select")).to_have_value(other["id"])
    expect(page.get_by_text("Загрузка результата…").first).to_be_visible(timeout=5000)
    expect(banner).to_have_count(0, timeout=5000)  # nothing of the previous run while the selected one loads
    assert held, "запрос выбранного прогона не был отправлен"
    for route in held:
        route.continue_()
    expect(banner).to_be_visible()
    expect(banner).not_to_have_text(before)
    assert ctx["console"].unexpected() == []


def test_an_error_of_the_previous_run_is_not_shown_under_the_newly_selected_run(ctx):
    """Regression (stage 5Ж review of the fix above): the error and the loading flag were not tied to the run they
    belong to, so after a failed load the next selection could show the previous run's error while its own result loaded."""
    runs = [run for run in _api(ctx, "/api/runs")["runs"] if not run.get("error")]
    if len(runs) < 2:
        pytest.skip("нужно минимум два сохранённых прогона")
    first, second = runs[0]["id"], runs[1]["id"]
    page = ctx["page"]
    page.route(f"**/api/runs/{first}", lambda route: route.fulfill(status=500, content_type="application/json",
                                                                     body='{"detail": "сбой для теста"}'))
    _open(ctx, "/reports", first)
    expect(page.get_by_role("alert").first).to_be_visible()
    held = []
    page.route(f"**/api/runs/{second}", lambda route: held.append(route))
    page.get_by_test_id("run-select").select_option(second)
    expect(page.get_by_test_id("run-select")).to_have_value(second)
    expect(page.get_by_text("Загрузка результата…").first).to_be_visible(timeout=5000)
    expect(page.get_by_role("alert")).to_have_count(0, timeout=5000)  # the first run's error is not shown for the second
    assert held, "запрос выбранного прогона не был отправлен"
    for route in held:
        route.continue_()
    expect(page.get_by_test_id("run-banner")).to_be_visible()
    expect(page.get_by_role("alert")).to_have_count(0)
    assert ctx["console"].unexpected(500) == []


def test_rejected_candidates_are_shown_apart_and_marked_as_not_defects(ctx):
    run_id = next((entry for entry in ("live-cashback-pdf", OFFICIAL) if entry in ctx["server"]["historical"]), MOCK)
    run = _api(ctx, f"/api/runs/{run_id}")["run"]
    if not run["rejected_findings"]:
        pytest.skip("в выбранном прогоне нет отклонённых кандидатов")
    page = _open(ctx, "/evidence", run_id)
    page.get_by_test_id("view-rejected").click()
    expect(page.get_by_test_id("view-rejected")).to_have_attribute("aria-selected", "true")
    expect(page.locator(".alert.warn").first).to_contain_text("не являются дефектами")
    options = page.get_by_test_id("evidence-select").locator("option")
    expect(options).to_have_count(len(run["rejected_findings"]) + 1)
    assert ctx["console"].unexpected() == []


# --------------------------------------------------------------------------- graph and decision queue


def test_graph_has_one_node_per_requirement_and_filters_change_the_edges(ctx):
    run_id = _subject(ctx)
    graph = _api(ctx, f"/api/runs/{run_id}/graph")
    run = _api(ctx, f"/api/runs/{run_id}")["run"]
    page = _open(ctx, "/graph", run_id)
    nodes = page.locator('[data-testid^="graph-node-"]')
    expect(nodes).to_have_count(len(run["requirements"]))
    assert {node["id"] for node in graph["nodes"]} == {requirement["id"] for requirement in run["requirements"]}
    edges = page.get_by_test_id("graph-edge")
    links = [*graph["edges"], *graph["groups"]]
    shown = sum(edge["status"] in ("established", "candidate") for edge in links)
    expect(edges).to_have_count(shown)
    groups = sum(group["status"] in ("established", "candidate") for group in graph["groups"])
    expect(page.locator('[data-testid="graph-edge"][data-kind="group"]')).to_have_count(groups)  # one hub, not a clique
    if graph["relations"]:
        page.get_by_test_id("filter-relation").check()
        expect(edges).to_have_count(shown + len(graph["relations"]))
        page.get_by_test_id("filter-relation").uncheck()
    page.get_by_test_id("filter-candidate").uncheck()
    page.get_by_test_id("filter-established").uncheck()
    expect(edges).to_have_count(0)
    node = graph["nodes"][0]
    page.get_by_test_id("graph-node-" + node["id"]).focus()
    page.keyboard.press("Enter")
    expect(page.get_by_test_id("graph-panel")).to_contain_text(node["id"])
    assert ctx["console"].unexpected() == []


def test_decision_queue_lists_owner_questions_and_keeps_local_marks(ctx):
    run_id = _subject(ctx)
    run = _api(ctx, f"/api/runs/{run_id}")["run"]
    queue = [finding for finding in run["findings"] if finding["category"] == "question" or finding["owner_question"]]
    page = _open(ctx, "/decisions", run_id)
    cards = page.locator('article[data-testid^="decision-"]')
    expect(cards).to_have_count(len(queue))
    if not queue:
        return
    first = queue[0]["id"]
    page.get_by_test_id(f"decision-{first}-progress").click()
    expect(page.get_by_test_id(f"decision-{first}-progress")).to_have_attribute("aria-pressed", "true")
    page.reload()
    expect(page.get_by_test_id(f"decision-{first}-progress")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id(f"decision-{first}")).to_contain_text("локальная отметка, в отчёт не попадает")
    assert ctx["console"].unexpected() == []


# --------------------------------------------------------------------------- downloads


def test_every_download_comes_from_the_selected_run(ctx, tmp_path):
    run_id = _subject(ctx)
    page = _open(ctx, "/reports", run_id)
    passport = _api(ctx, f"/api/runs/{run_id}")["run"]["passport"]
    files = {}
    for fmt in ("md", "json", "html", "pdf"):
        with page.expect_download() as info:
            page.get_by_test_id("export-" + fmt).click()
        download = info.value
        assert download.suggested_filename == f"reqsentinel-{run_id}.{fmt}"
        target = tmp_path / download.suggested_filename
        download.save_as(target)
        files[fmt] = target.read_bytes()
    assert files["pdf"].startswith(b"%PDF")
    assert json.loads(files["json"])["passport"]["run_id"] == passport["run_id"]
    markdown = files["md"].decode("utf-8")
    assert markdown.startswith("# ") and "Происхождение отчёта" in markdown
    html = files["html"].decode("utf-8")
    assert html.lower().startswith("<!doctype html") and "<script" not in html.lower()
    assert passport["run_id"] in markdown and passport["run_id"] in html
    expect(page.get_by_test_id("provenance-note")).not_to_be_empty()
    assert ctx["console"].unexpected() == []


# --------------------------------------------------------------------------- upload, dry run, incomplete state


def test_upload_is_validated_and_a_dry_run_is_labelled_mock_and_incomplete(ctx):
    page = _open(ctx, "/studio")
    upload = page.get_by_test_id("upload-input")
    upload.set_input_files({"name": "virus.exe", "mimeType": "application/octet-stream", "buffer": b"MZ\x90\x00"})
    expect(page.get_by_test_id("upload-error")).to_contain_text("Формат «.exe» не поддерживается")
    upload.set_input_files({"name": "empty.md", "mimeType": "text/markdown", "buffer": b""})
    expect(page.get_by_test_id("upload-error")).to_be_visible()
    upload.set_input_files(str(FIXTURES / "loyalty_cashback.md"))
    result = page.get_by_test_id("upload-result")
    expect(result).to_contain_text("loyalty_cashback.md")
    expect(page.get_by_test_id("upload-error")).to_have_count(0)
    expect(page.get_by_test_id("mode-live")).to_be_disabled()
    expect(page.get_by_test_id("live-disabled-reason")).not_to_be_empty()
    expect(page.get_by_test_id("mode-dry_run")).to_be_checked()
    page.get_by_test_id("start-analysis").click()
    expect(page.get_by_test_id("job-status")).to_have_attribute("data-status", "done", timeout=60000)
    expect(page.get_by_test_id("job-result")).to_contain_text("не живой анализ")
    page.get_by_test_id("open-result").click()
    expect(page).to_have_url(f"{ctx['base']}/#/reports")
    expect(page.get_by_test_id("run-banner")).to_contain_text("MOCK")
    expect(page.get_by_test_id("report-verdict")).to_have_text("Анализ не завершён")
    page.get_by_test_id("nav-monitor").click()
    expect(page.get_by_test_id("incomplete-reasons")).not_to_be_empty()
    expect(page.get_by_test_id("passport")).to_contain_text("MOCK")
    assert not list((ctx["server"]["artifacts"] / "web" / "uploads").rglob("*.md")), "загрузка должна удаляться"
    assert ctx["console"].unexpected(413, 422) == []


# --------------------------------------------------------------------------- errors, value, benchmark


def test_api_errors_are_shown_to_the_user_in_russian(ctx):
    page = ctx["page"]
    page.route("**/api/benchmark", lambda route: route.fulfill(
        status=500, content_type="application/json",
        body=json.dumps({"error": {"code": "INTERNAL", "message": "Сводка оценки повреждена.", "hint": "Пересоберите её."}})))
    page.goto(ctx["base"] + "/#/benchmark")
    expect(page.get_by_role("alert")).to_contain_text("Сводка оценки повреждена.")
    page.unroute("**/api/benchmark")
    page.route("**/api/runs/*", lambda route: route.abort())
    page.goto(ctx["base"] + "/#/requirements")
    page.reload()
    expect(page.get_by_role("alert").first).to_be_visible()
    assert all("500" in text or "ERR_FAILED" in text or "Failed to load" in text for text in ctx["console"].errors)


def test_business_value_counts_only_confirmed_defects_by_default(ctx):
    run_id = MOCK  # the scripted critic confirms its defects, so the default calculation is not zero
    counts = _api(ctx, f"/api/runs/{run_id}")["meta"]["counts"]
    page = _open(ctx, "/value", run_id)
    expect(page.locator(".alert.warn").first).to_contain_text("Иллюстративные допущения, не измерения")
    expect(page.get_by_test_id("value-confirmed")).to_have_text(str(counts["confirmed"]))
    expect(page.get_by_test_id("value-items")).to_have_text(str(counts["confirmed"]))
    page.get_by_test_id("value-include_unverified").check()
    expect(page.get_by_test_id("value-items")).to_have_text(str(counts["confirmed"] + counts["unverified"]))
    page.get_by_test_id("value-include_unverified").uncheck()
    expect(page.get_by_test_id("value-defaults-note")).to_contain_text("значениях-примерах")
    page.get_by_test_id("value-rate").fill("0")
    expect(page.get_by_test_id("value-per-doc")).to_have_text("0 у. е.")
    expect(page.get_by_test_id("value-defaults-note")).to_have_count(0)
    assert ctx["console"].unexpected() == []


def test_benchmark_without_a_summary_shows_an_honest_pending_state(ctx):
    page = _open(ctx, "/benchmark")
    pending = page.get_by_test_id("benchmark-pending")
    expect(pending).to_contain_text("Метрик пока нет")
    expect(page.get_by_test_id("score-lenient")).to_have_count(0)
    expect(page.get_by_test_id("score-strict")).to_have_count(0)
    assert "%" not in pending.inner_text()
    assert ctx["console"].unexpected() == []


def test_benchmark_shows_strict_and_lenient_side_by_side_with_their_meaning(ctx):
    """Rendering check with a synthetic summary served by the test itself; the numbers exist only in this test."""
    synthetic = {
        "status": "complete", "message": "тест", "generated_at": "2026-11-25T12:00:00+05:00",
        "protocol": {"frozen": True, "labels_digest_ok": True, "description": "d", "strict_rule": "s", "lenient_rule": "l"},
        "dataset": {"dev_documents": 1, "heldout_documents": 1, "labels_total": 2, "labels_by_type": {}},
        "runs": [{"id": "synthetic", "split": "heldout", "mode": "LIVE", "git_commit": "0123456789", "git_dirty": False,
                  "status": "COMPLETED", "documents_total": 2, "documents_completed": 2,
                  "documents_incomplete": 0, "system_pairs": 1, "systems": ["baseline", "pipeline"],
                  "scores": {"pipeline": {"strict": {"precision": 0.5, "recall": 0.25, "f1": 0.3333, "tp": 1, "fp": 1, "fn": 3},
                                          "lenient": {"precision": 0.75, "recall": 0.5, "f1": 0.6, "tp": 3, "fp": 1, "fn": 3}}}},
                 {"id": "replayed", "split": "heldout", "mode": "REPLAY", "status": "COMPLETED",
                  "scores": {"pipeline": {"strict": {"precision": 0.91, "recall": 0.91, "f1": 0.91, "tp": 9, "fp": 1, "fn": 1}}}}],
        "audit": {"procedure": ["шаг"], "status": "не выполнялся"},
    }
    page = ctx["page"]
    page.route("**/api/benchmark", lambda route: route.fulfill(status=200, content_type="application/json",
                                                               body=json.dumps(synthetic)))
    page.goto(ctx["base"] + "/#/benchmark")
    lenient = page.get_by_test_id("score-lenient").first
    strict = page.get_by_test_id("score-strict").first
    expect(lenient).to_contain_text("Не является точностью подтверждённых дефектов")
    expect(strict).to_contain_text("только дефекты")
    expect(strict).to_contain_text("TP 1 · FP 1 · FN 3")
    expect(page.get_by_test_id("bench-run-synthetic")).to_contain_text("Базовая линия")
    expect(page.get_by_test_id("bench-run-synthetic").get_by_test_id("bench-not-live")).to_have_count(0)
    replayed = page.get_by_test_id("bench-run-replayed")
    expect(replayed.get_by_test_id("bench-not-live")).to_contain_text("не живой вывод")
    # Scores of a non-LIVE run only test the scoring wiring: they are not shown next to real ones.
    expect(replayed.get_by_test_id("bench-scores-hidden")).to_be_visible()
    expect(replayed.get_by_test_id("score-strict")).to_have_count(0)
    assert "91" not in replayed.inner_text()
    expect(page.get_by_test_id("audit")).to_contain_text("не выполнялся")
    assert ctx["console"].unexpected() == []


# --------------------------------------------------------------------------- responsive layout and keyboard


@pytest.mark.parametrize("route", ROUTES)
def test_every_screen_fits_a_phone_without_horizontal_scrolling(browser, server, route):
    context = browser.new_context(viewport={"width": 375, "height": 812}, is_mobile=True, has_touch=True)
    page = context.new_page()
    console = Console(page)
    try:
        page.goto(server["base"] + "/#" + route)
        page.get_by_test_id("run-select").wait_for()
        page.wait_for_load_state("networkidle")
        overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        assert overflow <= 1, f"{route}: страница шире экрана на {overflow} px"
        expect(page.get_by_role("button", name="Открыть меню")).to_be_visible()
        assert console.unexpected() == []
    finally:
        context.close()


def test_keyboard_reaches_content_and_navigation_with_a_visible_focus(ctx):
    run_id = _subject(ctx)
    page = _open(ctx, "/requirements", run_id)
    page.reload()  # the chosen run is remembered; after a fresh load the focus starts at the top of the page
    page.get_by_test_id("req-count").wait_for()
    page.keyboard.press("Tab")
    skip = page.get_by_role("link", name="К содержимому")
    expect(skip).to_be_focused()
    outline = page.evaluate("() => getComputedStyle(document.activeElement).outlineStyle")
    assert outline != "none", "фокус клавиатуры должен быть виден"
    page.keyboard.press("Enter")
    expect(page.locator("main#main")).to_be_focused()
    page.keyboard.press("Tab")  # the first focusable element inside the content
    assert page.evaluate("() => document.getElementById('main').contains(document.activeElement)")
    first = _api(ctx, f"/api/runs/{run_id}")["run"]["requirements"][0]["id"]
    page.get_by_test_id("req-row-" + first).focus()
    page.keyboard.press("Enter")
    expect(page).to_have_url(f"{ctx['base']}/#/evidence?r={first}")
    page.get_by_test_id("nav-graph").focus()
    page.keyboard.press("Enter")
    expect(page.get_by_test_id("nav-graph")).to_have_attribute("aria-current", "page")
    assert ctx["console"].unexpected() == []
