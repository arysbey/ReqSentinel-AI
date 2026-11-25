"""Check a fresh clone of the committed tree:  python tools/clean_clone_check.py [--install]

What it proves (no model requests):
1. the committed tree contains no `.env`, no credentials and no local profiles;
2. the unit tests of the CLONE pass with an environment stripped of every GEMINI_/REQSENTINEL_/GOOGLE_/ANTHROPIC_
   variable;
3. the CLI of the clone, started without a key, stops with the configuration error and writes no report —
   i.e. a reviewer who clones the project cannot trigger a live call by accident; the paid provider without
   --allow-paid stops the same way, before any key or request is involved;
4. an unreadable document gets the diagnostic report (exit 3) without a key, the README command shape with explicit
   paths works, and the web application of the clone can be created, serves its built interface and /api/status,
   and reports live analysis as unavailable without a key.

Without --install the clone uses this project's .venv interpreter with the clone's `src` first on the import path.
With --install it follows the README instead: `uv sync --frozen` creates the clone's OWN .venv from uv.lock (offline,
from this project's uv cache, so no network is needed) and every step uses that fresh interpreter. The clone lives in
.cache/clean-clone-* and is deleted afterwards.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
EXIT_CONFIG = 4  # reqsentinel.errors.EXIT_CONFIG
EXIT_INPUT = 3  # reqsentinel.errors.EXIT_INPUT
FORBIDDEN = (".env", ".claude/settings.local.json", ".claude-profile", ".venv")


def _env(clone: Path, installed: bool = False) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("GEMINI_", "REQSENTINEL_", "GOOGLE_", "ANTHROPIC_", "VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT"))}
    env["REQSENTINEL_NO_DOTENV"] = "1"
    if not installed:  # an installed clone imports its own package from its own .venv
        env["PYTHONPATH"] = str(clone / "src")
    else:
        env.pop("PYTHONPATH", None)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _install(repo: Path) -> tuple[Path | None, str]:
    """`uv sync --frozen` in the clone, as the README says, offline from this project's cache: (interpreter, problem)."""
    uv = shutil.which("uv")
    if uv is None:
        return None, "uv is not installed: the README installation could not be reproduced"
    env = _env(repo, installed=True) | {"UV_CACHE_DIR": str(ROOT / ".cache" / "uv"), "UV_OFFLINE": "1"}
    result = subprocess.run([uv, "sync", "--frozen", "--offline"], cwd=repo, env=env, capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    python = repo / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if result.returncode != 0 or not python.exists():
        return None, f"uv sync --frozen failed in the clone (exit {result.returncode}): {(result.stderr or '')[-400:]}"
    return python, ""


def _remove(path: Path) -> None:
    def unlock(function, target, _):  # git marks pack files read-only on Windows
        os.chmod(target, stat.S_IWRITE)
        function(target)

    shutil.rmtree(path, onerror=unlock)


WEB_CHECK = """
from fastapi.testclient import TestClient
from reqsentinel.config import Settings
from reqsentinel.web.app import WebConfig, create_app
import pathlib, tempfile
app = create_app(WebConfig(artifacts=pathlib.Path(tempfile.mkdtemp()), settings=Settings(api_key="", min_interval_s=0),
                           allow_live=False, trace_dir=None, allowed_hosts=("testserver",)))
client = TestClient(app)
status, page = client.get("/api/status"), client.get("/")
live = status.json().get("live", {}).get("enabled") if status.status_code == 200 else None
print(status.status_code, page.status_code, "<div id=\\"root\\"" in page.text, live)
"""
WEB_EXPECTED = ["200", "200", "True", "False"]  # status, built interface, live analysis disabled without a key


def main() -> int:
    install = "--install" in sys.argv[1:]
    if not PYTHON.exists():
        print("Project environment not found. Run `uv sync` first.", file=sys.stderr)
        return 1
    (ROOT / ".cache").mkdir(exist_ok=True)
    clone = Path(tempfile.mkdtemp(prefix="clean-clone-", dir=ROOT / ".cache"))
    problems: list[str] = []
    try:
        subprocess.run(["git", "clone", "--quiet", "--no-hardlinks", str(ROOT), str(clone / "repo")], check=True)
        repo = clone / "repo"
        head = subprocess.run(["git", "-C", str(repo), "rev-parse", "--short=12", "HEAD"], capture_output=True, text=True).stdout.strip()
        print(f"clone of commit {head} in {repo}")
        for name in FORBIDDEN:
            if (repo / name).exists():
                problems.append(f"the committed tree contains {name}")
        python = PYTHON
        if install:
            python, problem = _install(repo)
            if python is None:
                raise RuntimeError(problem)
            print(f"installed from uv.lock into the clone's own environment: {python}")
        env = _env(repo, installed=install)
        imported = subprocess.run([str(python), "-c", "import reqsentinel, pathlib; print(pathlib.Path(reqsentinel.__file__).resolve())"],
                                  cwd=repo, env=env, capture_output=True, text=True)
        if not imported.stdout.strip().startswith(str(repo.resolve())):
            problems.append(f"the clone's package was not the one imported: {imported.stdout.strip() or imported.stderr.strip()}")
        tests = subprocess.run([str(python), "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rs"], cwd=repo, env=env)
        if tests.returncode != 0:
            problems.append(f"unit tests of the clone failed (exit {tests.returncode})")
        report = repo / "no-key-report.md"
        cli = subprocess.run([str(python), "-m", "reqsentinel", "review", "--input", "tests/fixtures/loyalty_cashback.md",
                              "--output", str(report)], cwd=repo, env=env, capture_output=True, text=True,
                             encoding="utf-8", errors="replace")  # the CLI writes UTF-8; the console code page may differ
        if cli.returncode != EXIT_CONFIG or "GEMINI_API_KEY" not in (cli.stderr or ""):
            problems.append(f"CLI without a key: exit {cli.returncode}, expected {EXIT_CONFIG} with a key hint")
        if report.exists():
            problems.append("CLI without a key wrote a report")
        paid = subprocess.run([str(python), "-m", "reqsentinel", "review", "--input", "tests/fixtures/loyalty_cashback.md",
                               "--output", str(report), "--provider", "anthropic", "--model", "claude-sonnet-5-5"],
                              cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if paid.returncode != EXIT_CONFIG or "--allow-paid" not in (paid.stderr or "") or report.exists():
            problems.append(f"paid provider without --allow-paid: exit {paid.returncode}, expected {EXIT_CONFIG}, no report")
        (repo / "broken.pdf").write_bytes(b"%PDF-1.4\n%not a pdf body\n")
        diagnostic = repo / "reports" / "broken-report.md"
        cli = subprocess.run([str(python), "-m", "reqsentinel", "review", "--input", "broken.pdf", "--output", str(diagnostic)],
                             cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if cli.returncode != EXIT_INPUT or not diagnostic.is_file() or "ПРОВЕРКА НЕ ВЫПОЛНЯЛАСЬ" not in diagnostic.read_text(encoding="utf-8"):
            problems.append(f"unreadable input without a key: exit {cli.returncode}, expected {EXIT_INPUT} and a diagnostic report")
        web = subprocess.run([str(python), "-c", WEB_CHECK], cwd=repo, env=env, capture_output=True, text=True,
                             encoding="utf-8", errors="replace")
        if web.stdout.split() != WEB_EXPECTED:
            problems.append(f"web application of the clone: {web.stdout.strip() or web.stderr.strip()[-300:]}")
        else:
            print("web application of the clone serves /api/status and the built interface; live analysis is off without a key")
    except (OSError, subprocess.CalledProcessError, RuntimeError) as exc:
        problems.append(f"clean clone could not be prepared: {exc}")
    finally:
        _remove(clone)
    for problem in problems:
        print(f"  - {problem}")
    print("CLEAN CLONE CHECK " + ("PASSED" if not problems else "FAILED"))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
