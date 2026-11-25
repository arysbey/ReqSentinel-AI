"""Desktop and mobile screenshots of every workspace screen (Playwright + the installed Microsoft Edge, headless).

Usage (from the project root, after `python tools/node.py npm run build`):
    .venv/Scripts/python tools/screenshots.py [--run live-official-b366ec8] [--out artifacts/screenshots]

The server runs in-process on a free loopback port over a temporary COPY of the saved runs (artifacts/live, replay,
benchmark), so taking screenshots never changes the real artifacts. Live mode is off and no API key is passed: no model
is called. The Studio screen is captured after a real upload of a test fixture, without starting an analysis.
"""
from __future__ import annotations

import argparse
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
    ("05-graph", "/graph"), ("06-decisions", "/decisions"), ("07-reports", "/reports"), ("08-benchmark", "/benchmark"),
    ("09-value", "/value"), ("10-monitor", "/monitor"),
)
VIEWPORTS = {"desktop": {"width": 1440, "height": 900}, "mobile": {"width": 390, "height": 844}}


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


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
    args = parser.parse_args()
    if not (ROOT / "ui" / "dist" / "index.html").is_file():
        print("Интерфейс не собран: python tools/node.py npm run build", file=sys.stderr)
        return 2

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
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel="msedge", headless=True)
                for name, viewport in VIEWPORTS.items():
                    context = browser.new_context(viewport=viewport, device_scale_factor=1, locale="ru-RU",
                                                  is_mobile=name == "mobile", has_touch=name == "mobile")
                    page = context.new_page()
                    page.goto(base + "/#/")
                    page.get_by_test_id("run-select").select_option(args.run)
                    evidence = _evidence_target(base, page.request, args.run)
                    out = args.out / name
                    out.mkdir(parents=True, exist_ok=True)
                    for shot, route in SCREENS:
                        page.goto(base + "/#" + (evidence if route == "/evidence" else route))
                        page.wait_for_load_state("networkidle")
                        if route == "/studio":
                            page.get_by_test_id("upload-input").set_input_files(
                                str(ROOT / "tests" / "fixtures" / "loyalty_cashback.md"))
                            page.get_by_test_id("upload-result").wait_for()
                        if route == "/graph":
                            page.get_by_test_id("conflict-graph").wait_for()
                        page.wait_for_timeout(300)
                        path = out / f"{shot}.png"
                        page.screenshot(path=str(path), full_page=True)
                        written.append(path)
                    context.close()
                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=10)
    for path in written:
        print(path.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
