"""Browser tests of the Milestone 3B interface: themes, motion, search, keyboard, panels, 2D/3D graph, fallbacks,
responsive layouts and the integrity of the numbers shown on the redesigned screens.

They reuse the in-process server and the headless Edge of `test_e2e` (copies of historical runs plus one MockProvider
run; live mode off, no API key), so nothing here can reach a model. WebGL checks run only when the browser really
offers WebGL; otherwise the test is skipped with the reason instead of passing silently.
"""
from __future__ import annotations

import json
import re
import time

import pytest

from . import test_e2e as e2e
from .test_e2e import MOCK, OFFICIAL, _api, _needs_historical, _open, sync_api

# The same fixtures as the end-to-end module (module scope: this file gets its own server over its own copies).
server = e2e.server
browser = e2e.browser
ctx = e2e.ctx
expect = sync_api.expect
PREFS = "reqsentinel.prefs"


def _prefs(page) -> dict:
    raw = page.evaluate(f"() => window.localStorage.getItem('{PREFS}')")
    return json.loads(raw) if raw else {}


def _new_page(ctx, **options):
    """A second browser context with its own options (colour scheme, reduced motion, viewport, init scripts)."""
    context = ctx["page"].context.browser.new_context(locale="ru-RU", **{"viewport": {"width": 1440, "height": 900}, **options})
    page = context.new_page()
    page.set_default_timeout(15000)
    return context, page


def _no_horizontal_scroll(page) -> bool:
    return page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1")


def _overflowing(page) -> list[str]:
    """The deepest visible elements that stick out past the right edge of the window (for the failure message)."""
    return page.evaluate("""() => {
      const w = window.innerWidth, out = [];
      for (const el of document.querySelectorAll('body *')) {
        const r = el.getBoundingClientRect();
        if (r.width && r.right > w + 1 && ![...el.children].some(c => c.getBoundingClientRect().right > w + 1))
          out.push(el.tagName.toLowerCase() + (el.className && typeof el.className === 'string' ? '.' + el.className.trim().split(/\\s+/).join('.') : '')
                   + ' right=' + Math.round(r.right));
      }
      return out.slice(0, 8);
    }""")


# --------------------------------------------------------------------------- themes and preferences


def test_theme_toggle_persists_and_storage_holds_only_presentation_settings(ctx):
    page = _open(ctx, "/", MOCK)
    root = page.locator("html")
    before = root.get_attribute("data-theme")
    assert before in {"dark", "light"}
    page.get_by_test_id("theme-toggle").click()
    after = "light" if before == "dark" else "dark"
    expect(root).to_have_attribute("data-theme", after)
    assert _prefs(page)["theme"] == after
    page.reload()
    expect(root).to_have_attribute("data-theme", after)
    stored = page.evaluate("() => Object.fromEntries(Object.keys(localStorage).map(k => [k, localStorage.getItem(k)]))")
    assert all(key.startswith("reqsentinel.") for key in stored), stored
    blob = json.dumps(stored).lower()
    assert not re.search(r"api[_-]?key|token|secret|password|gemini_", blob), "в браузере не должно быть учётных данных"
    assert set(json.loads(stored[PREFS])) == {"theme", "motion", "density", "graphMode", "evidenceSplit", "navCollapsed",
                                              "present", "tourSeen"}
    assert ctx["console"].unexpected() == []


def test_system_theme_follows_the_operating_system_and_settings_override_it(ctx):
    context, page = _new_page(ctx, color_scheme="light")
    try:
        page.goto(ctx["base"] + "/#/")
        expect(page.locator("html")).to_have_attribute("data-theme", "light")
        page.get_by_test_id("open-settings").click()
        page.get_by_test_id("pref-theme-dark").click()
        expect(page.get_by_test_id("pref-theme-dark")).to_have_attribute("aria-checked", "true")
        expect(page.locator("html")).to_have_attribute("data-theme", "dark")
        page.get_by_test_id("pref-theme-system").click()
        expect(page.locator("html")).to_have_attribute("data-theme", "light")
    finally:
        context.close()


def test_reduced_motion_from_the_system_and_from_the_in_app_setting(ctx):
    context, page = _new_page(ctx, reduced_motion="reduce")
    try:
        page.goto(ctx["base"] + "/#/")
        root = page.locator("html")
        expect(root).to_have_attribute("data-motion", "reduced")
        duration = page.evaluate("() => getComputedStyle(document.querySelector('.btn')).transitionDuration")
        assert duration in {"0.01ms", "1e-05s"}, duration
        page.get_by_test_id("open-settings").click()
        page.get_by_test_id("pref-motion-full").click()
        expect(root).to_have_attribute("data-motion", "full")
    finally:
        context.close()
    page = _open(ctx, "/")
    page.get_by_test_id("open-settings").click()
    page.get_by_test_id("pref-motion-reduced").click()
    expect(page.locator("html")).to_have_attribute("data-motion", "reduced")
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-motion", "reduced")
    assert _prefs(page)["motion"] == "reduced"


# --------------------------------------------------------------------------- global search and keyboard


def test_ctrl_k_palette_finds_requirements_findings_and_screens(ctx):
    run = _api(ctx, f"/api/runs/{MOCK}")["run"]
    requirement = run["requirements"][0]["id"]
    finding = run["findings"][0]["id"]
    page = _open(ctx, "/", MOCK)
    page.keyboard.press("Control+k")
    box = page.get_by_test_id("palette-input")
    expect(box).to_be_focused()
    box.fill(requirement)
    expect(page.get_by_test_id("palette-item").first).to_contain_text(requirement)
    page.keyboard.press("Enter")
    expect(page.get_by_test_id("req-drawer")).to_be_visible()
    assert f"r={requirement}" in page.url
    page.keyboard.press("Escape")
    page.keyboard.press("Control+k")
    page.get_by_test_id("palette-input").fill(finding)
    page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile(r"#/evidence\?f=" + re.escape(finding)))
    page.keyboard.press("Control+k")
    page.get_by_test_id("palette-input").fill("монитор")
    page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile(r"#/monitor"))
    assert ctx["console"].unexpected() == []


def test_palette_keyboard_navigation_and_slash_shortcut(ctx):
    page = _open(ctx, "/", MOCK)
    # the run is still loading right after it is selected: until its page is drawn, the top bar covers this point of main
    expect(page.get_by_test_id("hero-verdict")).to_be_visible()
    page.locator("main").click(position={"x": 5, "y": 5})
    page.keyboard.press("/")
    box = page.get_by_test_id("palette-input")
    expect(box).to_be_focused()
    items = page.get_by_test_id("palette-item")
    expect(items.first).to_have_attribute("aria-selected", "true")
    page.keyboard.press("ArrowDown")
    expect(items.nth(1)).to_have_attribute("aria-selected", "true")
    page.keyboard.press("End")
    expect(items.last).to_have_attribute("aria-selected", "true")
    page.keyboard.press("Escape")
    expect(box).to_have_count(0)


def test_tour_is_optional_dismissible_and_restartable(ctx):
    page = _open(ctx, "/", MOCK)
    expect(page.get_by_test_id("tour-invite")).to_be_visible()
    page.get_by_test_id("open-settings").click()
    page.get_by_test_id("start-tour").click()
    tour = page.get_by_test_id("tour")
    expect(tour).to_contain_text("шаг 1 из")
    page.get_by_test_id("tour-next").click()
    expect(tour).to_contain_text("шаг 2 из")
    page.keyboard.press("Escape")
    expect(tour).to_have_count(0)
    assert _prefs(page)["tourSeen"] is True
    page.reload()
    expect(page.get_by_test_id("tour-invite")).to_have_count(0)


# --------------------------------------------------------------------------- evidence inspector


def test_resizable_split_works_from_the_keyboard_and_is_remembered(ctx):
    run = _api(ctx, f"/api/runs/{MOCK}")["run"]
    page = _open(ctx, f"/evidence?f={run['findings'][0]['id']}", MOCK)
    handle = page.get_by_test_id("resizer")
    expect(handle).to_have_attribute("aria-valuenow", "42")
    handle.focus()
    page.keyboard.press("ArrowRight")
    expect(handle).to_have_attribute("aria-valuenow", "44")
    page.keyboard.press("Shift+ArrowLeft")
    expect(handle).to_have_attribute("aria-valuenow", "36")
    page.keyboard.press("Home")
    expect(handle).to_have_attribute("aria-valuenow", "28")
    page.reload()
    expect(page.get_by_test_id("resizer")).to_have_attribute("aria-valuenow", "28")
    assert _prefs(page)["evidenceSplit"] == 28
    page.get_by_test_id("resizer").dblclick()
    expect(page.get_by_test_id("resizer")).to_have_attribute("aria-valuenow", "42")


def test_evidence_on_a_phone_switches_between_finding_and_document_tabs(ctx):
    run = _api(ctx, f"/api/runs/{MOCK}")["run"]
    context, page = _new_page(ctx, viewport={"width": 390, "height": 844})
    try:
        page.goto(ctx["base"] + f"/#/evidence?f={run['findings'][0]['id']}")
        page.get_by_test_id("run-select").select_option(MOCK)
        inspector = page.get_by_test_id("inspector")
        expect(page.get_by_test_id("ev-tab-finding")).to_be_visible()
        expect(page.get_by_test_id("resizer")).to_be_hidden()
        page.get_by_test_id("ev-tab-source").click()
        expect(inspector).to_have_attribute("data-tab", "source")
        expect(page.locator("#doc-pane")).to_be_visible()
        page.get_by_test_id("ev-tab-finding").click()
        expect(inspector).to_have_attribute("data-tab", "finding")
        assert _no_horizontal_scroll(page)
    finally:
        context.close()


# --------------------------------------------------------------------------- graph: 2D, 3D, fallback, fullscreen


def _graph_3d(ctx, run_id: str):
    page = _open(ctx, "/graph", run_id)
    page.get_by_test_id("graph-mode-3d").click()
    fallback = page.get_by_test_id("webgl-fallback")
    view = page.get_by_test_id("graph-3d")
    expect(fallback.or_(view)).to_be_visible()
    if fallback.is_visible():
        pytest.skip("WebGL в этом браузере недоступен: " + fallback.inner_text())
    expect(view).to_have_attribute("data-frames", re.compile(r"^[1-9]\d*$"))
    return page, view


def test_switching_between_2d_and_3d_keeps_the_same_data_and_is_remembered(ctx):
    graph = _api(ctx, f"/api/runs/{MOCK}/graph")
    page, view = _graph_3d(ctx, MOCK)
    assert _prefs(page)["graphMode"] == "3d"
    expect(view).to_have_attribute("data-requirements", str(len(graph["nodes"])))
    expect(page.get_by_test_id("conflict-graph")).to_have_count(0)
    page.reload()
    expect(page.get_by_test_id("graph-3d")).to_be_visible()
    page.get_by_test_id("graph-mode-2d").click()
    expect(page.get_by_test_id("graph-3d")).to_have_count(0)  # the WebGL scene is unmounted and disposed
    expect(page.locator('[data-testid^="graph-node-"]')).to_have_count(len(graph["nodes"]))
    assert _prefs(page)["graphMode"] == "2d"
    assert ctx["console"].unexpected() == []


def test_3d_selection_by_search_and_by_pointer_opens_the_requirement_panel(ctx):
    page, view = _graph_3d(ctx, MOCK)
    page.get_by_test_id("open-settings").click()
    page.get_by_test_id("pref-motion-reduced").click()  # camera moves instantly, so the click lands on a still scene
    page.keyboard.press("Escape")
    graph = _api(ctx, f"/api/runs/{MOCK}/graph")
    linked = sorted({member for edge in graph["edges"] for member in (edge.get("members") or [edge["source"], edge["target"]])})
    target = linked[0] if linked else graph["nodes"][0]["id"]
    page.get_by_test_id("graph-search").fill(target)
    page.get_by_test_id("graph-search-go").click()
    expect(view).to_have_attribute("data-selected", target)
    panel = page.get_by_test_id("graph-panel")
    expect(panel).to_contain_text(target)
    view.focus()
    page.keyboard.press("Escape")
    expect(view).to_have_attribute("data-selected", "")
    box = view.bounding_box()
    assert box
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)  # the focused node sits at the centre
    expect(view).to_have_attribute("data-selected", target)
    expect(panel).to_contain_text(target)
    assert ctx["console"].unexpected() == []


def _settled_frames(page, view, quiet_s: float = 0.6, limit_s: float = 10.0) -> int:
    """The frame counter once it has stopped changing for `quiet_s` (initial render and camera damping are over)."""
    frames = lambda: int(view.get_attribute("data-frames") or "0")  # noqa: E731
    last, still_since, deadline = frames(), time.monotonic(), time.monotonic() + limit_s
    while time.monotonic() < deadline:
        page.wait_for_timeout(100)
        now = frames()
        if now != last:
            last, still_since = now, time.monotonic()
        elif time.monotonic() - still_since >= quiet_s:
            return last
    pytest.fail(f"счётчик кадров не остановился за {limit_s:.0f} с: сцена рисует без остановки")


def test_3d_scene_renders_on_demand_and_stays_idle(ctx):
    page, view = _graph_3d(ctx, MOCK)
    first = _settled_frames(page, view)
    page.wait_for_timeout(1500)
    assert int(view.get_attribute("data-frames") or "0") == first, "в покое кадры не должны рисоваться"
    view.focus()
    page.keyboard.press("ArrowLeft")
    expect(view).not_to_have_attribute("data-frames", str(first))


def test_3d_renders_with_software_webgl_as_on_a_machine_without_a_gpu(ctx):
    """SwiftShader is Chromium's CPU-only WebGL; the constellation must draw with it, only slower."""
    edge = ctx["page"].context.browser.browser_type.launch(
        channel="msedge", headless=True, args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    try:
        page = edge.new_page(viewport={"width": 1440, "height": 900})
        page.set_default_timeout(30000)
        page.goto(ctx["base"] + "/#/graph")
        renderer = page.evaluate("""() => { const gl = document.createElement('canvas').getContext('webgl');
          const info = gl && gl.getExtension('WEBGL_debug_renderer_info');
          return gl ? String(info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER)) : 'none'; }""")
        if "swiftshader" not in renderer.lower():
            pytest.skip(f"программный WebGL не включился (рендерер: {renderer})")
        page.get_by_test_id("run-select").select_option(MOCK)
        page.get_by_test_id("graph-mode-3d").click()
        view = page.get_by_test_id("graph-3d")
        expect(view).to_have_attribute("data-frames", re.compile(r"^[1-9]\d*$"))
        expect(page.get_by_test_id("webgl-fallback")).to_have_count(0)
    finally:
        edge.close()


def test_without_webgl_the_graph_falls_back_to_2d_with_a_reason(ctx):
    graph = _api(ctx, f"/api/runs/{MOCK}/graph")
    context, page = _new_page(ctx)
    try:
        context.add_init_script("""(() => {
          const original = HTMLCanvasElement.prototype.getContext;
          HTMLCanvasElement.prototype.getContext = function (type, ...rest) {
            return /webgl/i.test(String(type)) ? null : original.call(this, type, ...rest);
          };
        })()""")
        page.goto(ctx["base"] + "/#/graph")
        page.get_by_test_id("run-select").select_option(MOCK)
        page.get_by_test_id("graph-mode-3d").click()
        expect(page.get_by_test_id("webgl-fallback")).to_contain_text("3D-режим недоступен")
        expect(page.get_by_test_id("graph-3d")).to_have_count(0)
        expect(page.locator('[data-testid^="graph-node-"]')).to_have_count(len(graph["nodes"]))
    finally:
        context.close()


def test_graph_fullscreen_toggles_on_and_off(ctx):
    page = _open(ctx, "/graph", MOCK)
    button = page.get_by_test_id("graph-fullscreen")
    button.click()
    expect(button).to_have_attribute("aria-pressed", "true")
    state = page.evaluate("""() => {
      const stage = document.querySelector('[data-testid="graph-stage"]');
      return { native: document.fullscreenElement === stage, css: stage.classList.contains('fs') };
    }""")
    assert state["native"] or state["css"], state
    button.click()
    expect(button).to_have_attribute("aria-pressed", "false")


# --------------------------------------------------------------------------- responsive layouts


@pytest.mark.parametrize("viewport", [(390, 844), (1280, 800), (1920, 1080)])
def test_every_screen_fits_the_viewport_without_horizontal_scrolling(ctx, viewport):
    width, height = viewport
    context, page = _new_page(ctx, viewport={"width": width, "height": height})
    try:
        page.goto(ctx["base"] + "/#/")
        page.get_by_test_id("run-select").select_option(MOCK)
        for route in ("/", "/studio", "/requirements", "/evidence", "/graph", "/decisions", "/reports", "/benchmark",
                      "/value", "/monitor"):
            page.goto(ctx["base"] + "/#" + route)
            page.locator("main h1").first.wait_for()
            assert _no_horizontal_scroll(page), f"{route} шире окна {width}px: {_overflowing(page)}"
        if width < 768:
            expect(page.get_by_label("Открыть меню")).to_be_visible()
    finally:
        context.close()


# --------------------------------------------------------------------------- data integrity of the new screens


def test_command_center_numbers_equal_the_saved_result(ctx):
    meta = _api(ctx, f"/api/runs/{MOCK}")["meta"]
    counts = meta["counts"]
    page = _open(ctx, "/", MOCK)
    expect(page.get_by_test_id("kpi-confirmed")).to_have_text(str(counts["confirmed"]))
    expect(page.get_by_test_id("kpi-unverified")).to_have_text(str(counts["unverified"]))
    expect(page.get_by_test_id("kpi-questions")).to_have_text(str(counts["questions"]))
    expect(page.get_by_test_id("kpi-risks")).to_have_text(str(counts["critical"] + counts["major"]))
    expect(page.get_by_test_id("hero-verdict")).to_be_visible()
    expect(page.get_by_test_id("chart-stages").locator(".sstep")).to_have_count(8)
    body = page.get_by_test_id("kpis").inner_text() + page.get_by_test_id("hero").inner_text()
    assert "балл" not in body.lower() and "score" not in body.lower(), "синтетического балла быть не должно"


def test_monitor_labels_saved_stages_as_a_historical_record(ctx):
    _needs_historical(ctx, OFFICIAL)
    page = _open(ctx, "/monitor", OFFICIAL)
    pipeline = page.get_by_test_id("stage-pipeline")
    expect(pipeline).to_have_attribute("data-source", "saved")
    expect(pipeline.locator("li")).to_have_count(8)
    expect(page.get_by_test_id("playback-label")).to_contain_text("Историческая запись")
    expect(page.locator(".telemetry-note").first).to_contain_text("а не наблюдаются вживую")
    calls = _api(ctx, f"/api/runs/{OFFICIAL}")["run"]["llm_calls"]
    extract = sum(call["attempts"] for call in calls if call["stage"].startswith("extract"))
    expect(pipeline.locator('li[data-stage="extract"]')).to_contain_text(f"{extract} попыт.")


def test_live_job_panel_shows_eight_stages_from_server_events(ctx):
    page = _open(ctx, "/studio")
    page.get_by_test_id("upload-input").set_input_files(str(_fixture("loyalty_cashback.md")))
    expect(page.get_by_test_id("upload-result")).to_be_visible()
    page.get_by_test_id("mode-dry_run").check()
    page.get_by_test_id("start-analysis").click()
    expect(page.get_by_test_id("job-status")).to_have_attribute("data-status", "done", timeout=60000)
    expect(page.get_by_test_id("job-result")).to_contain_text("не живой анализ")
    # A finished job is shown from its saved result, so a stage that ran only partly is not reported as complete.
    stages = page.get_by_test_id("job-stages")
    expect(stages).to_have_attribute("data-source", "saved")
    note = page.get_by_test_id("job-stages-note")
    expect(note).to_contain_text("по сохранённому результату")
    expect(stages.locator("li")).to_have_count(8)
    run = _api(ctx, "/api/runs/" + note.locator("strong").inner_text())["run"]
    passes = {p["id"]: p for p in run["passes"]}
    for stage, pass_id in (("extract", "extract"), ("review", "review_each"), ("rules", "rules"), ("critic", "critic")):
        expect(stages.locator(f'li[data-stage="{stage}"]')).to_have_attribute("data-state", _pass_state(passes.get(pass_id)))


def _pass_state(record: dict | None) -> str:
    """The stage state the interface must derive from a pass record (no cancellation in this test)."""
    if record is None:
        return "skipped"
    status = record["status"]
    if status in {"done", "not_applicable"}:
        return "completed"
    if status == "failed":
        return "incomplete" if record.get("units_checked") else "failed"
    return status


def test_reports_and_benchmark_disclose_provenance_and_pending_gates(ctx):
    page = _open(ctx, "/reports", MOCK)
    for fmt in ("md", "json", "html", "pdf"):
        expect(page.get_by_test_id("export-" + fmt)).to_have_attribute("download", "")
    expect(page.locator('[data-tour="export"]')).to_contain_text("Отпечаток движка")
    page = _open(ctx, "/benchmark")
    gates = page.get_by_test_id("bench-gates")
    expect(gates.locator("li")).to_have_count(5)
    assert "%" not in page.get_by_test_id("benchmark-pending").inner_text()
    expect(gates.locator('li[data-gate="scored"]')).not_to_have_attribute("data-state", "done")


def _fixture(name: str):
    from .conftest import FIXTURES

    return FIXTURES / name
