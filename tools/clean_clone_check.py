"""Check a fresh clone of the committed tree:  python tools/clean_clone_check.py

What it proves (no model requests, no network):
1. the committed tree contains no `.env`, no credentials and no local profiles;
2. the unit tests of the CLONE pass with an environment stripped of every GEMINI_/REQSENTINEL_/GOOGLE_ variable;
3. the CLI of the clone, started without a key, stops with the configuration error and writes no report —
   i.e. a reviewer who clones the project cannot trigger a live call by accident.

The clone is made with `git clone` from this local repository into .cache/clean-clone-*, uses this project's
.venv interpreter with the clone's `src` first on the import path, and is deleted afterwards.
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
FORBIDDEN = (".env", ".claude/settings.local.json", ".claude-profile", ".venv")


def _env(clone: Path) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith(("GEMINI_", "REQSENTINEL_", "GOOGLE_"))}
    env["REQSENTINEL_NO_DOTENV"] = "1"
    env["PYTHONPATH"] = str(clone / "src")
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _remove(path: Path) -> None:
    def unlock(function, target, _):  # git marks pack files read-only on Windows
        os.chmod(target, stat.S_IWRITE)
        function(target)

    shutil.rmtree(path, onerror=unlock)


def main() -> int:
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
        env = _env(repo)
        imported = subprocess.run([str(PYTHON), "-c", "import reqsentinel, pathlib; print(pathlib.Path(reqsentinel.__file__).resolve())"],
                                  cwd=repo, env=env, capture_output=True, text=True)
        if not imported.stdout.strip().startswith(str(repo.resolve())):
            problems.append(f"the clone's package was not the one imported: {imported.stdout.strip() or imported.stderr.strip()}")
        tests = subprocess.run([str(PYTHON), "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=repo, env=env)
        if tests.returncode != 0:
            problems.append(f"unit tests of the clone failed (exit {tests.returncode})")
        report = repo / "no-key-report.md"
        cli = subprocess.run([str(PYTHON), "-m", "reqsentinel", "review", "--input", "tests/fixtures/loyalty_cashback.md",
                              "--output", str(report)], cwd=repo, env=env, capture_output=True, text=True,
                             encoding="utf-8", errors="replace")  # the CLI writes UTF-8; the console code page may differ
        if cli.returncode != EXIT_CONFIG or "GEMINI_API_KEY" not in (cli.stderr or ""):
            problems.append(f"CLI without a key: exit {cli.returncode}, expected {EXIT_CONFIG} with a key hint")
        if report.exists():
            problems.append("CLI without a key wrote a report")
    except (OSError, subprocess.CalledProcessError) as exc:
        problems.append(f"clean clone could not be prepared: {exc}")
    finally:
        _remove(clone)
    for problem in problems:
        print(f"  - {problem}")
    print("CLEAN CLONE CHECK " + ("PASSED" if not problems else "FAILED"))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
