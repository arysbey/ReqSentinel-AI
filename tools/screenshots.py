"""Screenshots of every workspace screen (Playwright + the installed Microsoft Edge, headless).

Usage (from the project root, after `python tools/node.py npm run build`):
    .venv/Scripts/python tools/screenshots.py [--run live-official-b366ec8] [--out artifacts/screenshots]
        [--viewports 1440x900,390x844] [--theme dark|light|system] [--full-page] [--screens 01-command,05-graph]
        [--software-gl]

Each viewport gets its own folder (`1440x900`, `390x844`, ...). By default the picture is the visible viewport, as a
person sees it on that screen; --full-page captures the whole scrollable page instead. --theme stores the theme
preference in the page before it loads (the interface reads it at start; older builds ignore it).

The server runs in-process on a free loopback port over a temporary COPY of the saved runs (artifacts/live, replay,
benchmark), so taking screenshots never changes the real artifacts. Live mode is off and no API key is passed: no model
is called. The Studio screen is captured after a real upload of a test fixture, without starting an analysis.
The 3D graph (05b-graph-3d) is captured after switching the graph to 3D and focusing the first linked requirement by its
ID; --software-gl renders it with SwiftShader (CPU only), as on a machine without a GPU.
"""
from __future__ import annotations

import argparse
import json
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCREENS = (
    ("01-command", "/"), ("02-studio", "/studio"), ("03-requirements", "/requirements"), ("04-evidence", "/evidence"),
    ("05-graph", "/graph"), ("05b-graph-3d", "/graph"), ("06-decisions", "/decisions"), ("07-reports", "/reports"), ("08-benchmark", "/benchmark"),
    ("09-value", "/value"), ("10-monitor", "/monitor"),
)
PREFS_KEY = "reqsentinel.prefs"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _viewports(spec: str) -> list[tuple[int, int]]:
    out = []
    for item in spec.split(","):
        width, height = item.lower().strip().split("x")
        out.append((int(width), int(height)))
    return out


def _evidence_target(base: str, request, run_id: str) -> str:
    """The first published finding quoted in two or more places, so the inspector shows place navigation."""
    run = request.get(f"{base}/api/runs/{run_id}").json()["run"]
    for finding in run["findings"]:
        if sum(evidence["verified"] for evidence in finding["evidence"]) >= 2:
            return f"/evidence?f={finding['id']}"
    return f"/evidence?f={run['findings'][0]['id']}" if run["findings"] else "/evidence"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run", default="live-official-b366ec8", help="прогон, который делается текущим")
    parser.add_argument("--out", type=Path, default=ROOT / "artifacts" / "screenshots")
    parser.add_argument("--viewports", default="1440x900,390x844", help="размеры окна через запятую, например 1440x900,390x844")
    parser.add_argument("--theme", choices=("dark", "light", "system"), default=None)
    parser.add_argument("--full-page", action="store_true", help="снимать всю страницу, а не видимую область")
    parser.add_argument("--screens", default="", help="только эти экраны (имена через запятую, например 01-command)")
    parser.add_argument("--software-gl", action="store_true", help="WebGL через SwiftShader (только процессор, без видеокарты)")
    args = parser.parse_args()
    if not (ROOT / "ui" / "dist" / "index.html").is_file():
        print("Интерфейс не собран: python tools/node.py npm run build", file=sys.stderr)
        return 2
    wanted = {s.strip() for s in args.screens.split(",") if s.strip()}
    screens = [s for s in SCREENS if not wanted or s[0] in wanted]

    import uvicorn
    from playwright.sync_api import sync_playwright

    from reqsentinel.config import Settings
    from reqsentinel.web.app import WebConfig, create_app

    with tempfile.TemporaryDirectory(prefix="reqsentinel-screens-") as temp:
        artifacts = Path(temp) / "artifacts"
        for folder in ("live", "replay", "benchmark"):
            if (ROOT / "artifacts" / folder).is_dir():
                shutil.copytree(ROOT / "artifacts" / folder, artifacts / folder,
                                ignore=shutil.ignore_patterns("*.pdf", "*.png", "pages", "traces"))
        config = WebConfig(artifacts=artifacts, ui_dist=ROOT / "ui" / "dist", settings=Settings(api_key=""),
                           allow_live=False, trace_dir=None)
        port = _free_port()
        server = uvicorn.Server(uvicorn.Config(create_app(config), host="127.0.0.1", port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        while not server.started:
            time.sleep(0.05)
        base = f"http://127.0.0.1:{port}"
        written = []
        prefs = {"theme": args.theme, "tourSeen": True} if args.theme else {"tourSeen": True}
        init = f"try {{ localStorage.setItem({json.dumps(PREFS_KEY)}, {json.dumps(json.dumps(prefs))}); }} catch (e) {{}}"
        try:
            with sync_playwright() as playwright:
                gl = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"] if args.software_gl else []
                browser = playwright.chromium.launch(channel="msedge", headless=True, args=gl)
                for width, height in _viewports(args.viewports):
                    mobile = width < 768
                    context = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=1,
                                                  locale="ru-RU", is_mobile=mobile, has_touch=mobile,
                                                  color_scheme="dark" if args.theme != "light" else "light")
                    context.add_init_script(init)
                    page = context.new_page()
                    page.goto(base + "/#/")
                    page.get_by_test_id("run-select").select_option(args.run)
                    evidence = _evidence_target(base, page.request, args.run)
                    out = args.out / f"{width}x{height}"
                    out.mkdir(parents=True, exist_ok=True)
                    for shot, route in screens:
                        page.goto(base + "/#" + (evidence if route == "/evidence" else route))
                        page.wait_for_load_state("networkidle")
                        if route == "/studio":
                            page.get_by_test_id("upload-input").set_input_files(
                                str(ROOT / "tests" / "fixtures" / "loyalty_cashback.md"))
                            page.get_by_test_id("upload-result").wait_for()
                        if shot == "05b-graph-3d":
                            page.get_by_test_id("graph-mode-3d").click()
                            if page.get_by_test_id("webgl-fallback").count() == 0:
                                page.locator('[data-testid="graph-3d"][data-frames]').wait_for(timeout=20000)
                                first = page.locator('[data-testid^="g3d-pick-"]').first
                                if first.count():
                                    target = (first.get_attribute("data-testid") or "").removeprefix("g3d-pick-")
                                    page.get_by_test_id("graph-search").fill(target)
                                    page.get_by_test_id("graph-search-go").click()
                                page.wait_for_timeout(1200)
                        elif route == "/graph":
                            page.get_by_test_id("conflict-graph").wait_for()
                        page.wait_for_timeout(500)
                        path = out / f"{shot}.png"
                        page.screenshot(path=str(path), full_page=args.full_page)
                        written.append(path)
                        if shot == "05b-graph-3d":
                            page.get_by_test_id("graph-mode-2d").click()  # the preference is stored; restore the default
                    context.close()
                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=10)
    for path in written:
        print(path.relative_to(ROOT) if ROOT in path.parents else path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
