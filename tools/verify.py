"""One command that checks the repository:  python tools/verify.py [--release <report.json>]

Default: linter, the full deterministic test suite (it includes the organizer-hash check, the secret scan of
tracked files and the harness tests) and the dependency lock check. No model requests are made.

--release additionally checks a generated result file: it must come from a LIVE, completed run of the current
clean commit on the byte-identical organizer document.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
OFFICIAL = "inputs/official/docs/requirements.md"


def clean_env() -> dict[str, str]:
    """The checks never see the developer's model credentials or settings, and never read `.env`."""
    env = {key: value for key, value in os.environ.items() if not key.startswith(("GEMINI_", "REQSENTINEL_", "GOOGLE_"))}
    env["REQSENTINEL_NO_DOTENV"] = "1"
    return env


def step(title: str, command: list[str]) -> bool:
    print(f"\n=== {title}\n$ {' '.join(command)}", flush=True)
    result = subprocess.run(command, cwd=ROOT, env=clean_env())
    print(f"--> {'OK' if result.returncode == 0 else f'FAILED (exit {result.returncode})'}", flush=True)
    return result.returncode == 0


def release_checks(result_file: Path) -> list[str]:
    problems: list[str] = []
    try:
        run = json.loads(result_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"cannot read {result_file}: {exc}"]
    passport = run.get("passport", {})
    if passport.get("mode") != "LIVE":
        problems.append(f"report mode is {passport.get('mode')}, a submitted report must be LIVE")
    if passport.get("status") != "COMPLETED":
        problems.append(f"run status is {passport.get('status')}: {passport.get('incomplete_reasons')}")
    if passport.get("resumed_calls"):
        problems.append(f"{passport['resumed_calls']} answers were reused from an interrupted run; submit a single clean run")
    head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short=12", "HEAD"], capture_output=True, text=True).stdout.strip()
    if passport.get("git_commit") != head:
        problems.append(f"report was produced by commit {passport.get('git_commit')}, HEAD is {head}")
    if passport.get("git_dirty"):
        problems.append("report was produced from a working tree with uncommitted changes")
    expected = json.loads((ROOT / ".claude/hooks/official_hashes.json").read_text(encoding="utf-8"))[OFFICIAL]
    if passport.get("document_sha256") != expected:
        problems.append("report input is not the byte-identical organizer document")
    local = ROOT / OFFICIAL
    if local.exists() and hashlib.sha256(local.read_bytes()).hexdigest() != expected:
        problems.append("local organizer document differs from the recorded hash")
    summary = run.get("summary", {})
    if summary.get("evidence_verified", 0) < sum(len([e for e in f.get("evidence", []) if e.get("verified")]) for f in run.get("findings", [])):
        problems.append("summary counts do not match the findings")
    if not run.get("requirements"):
        problems.append("the result contains no requirements")
    not_done = [record.get("id") for record in run.get("passes", []) if record.get("status") in ("failed", "skipped")]
    if not_done:
        problems.append(f"analysis passes not completed: {', '.join(not_done)}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--release", type=Path, metavar="REPORT_JSON", help="also validate a generated result for submission")
    args = parser.parse_args()
    if not PYTHON.exists():
        print("Project environment not found. Run `uv sync` first.", file=sys.stderr)
        return 1
    results = [
        step("lint", [str(PYTHON), "-m", "ruff", "check", "src", "tests", "tools", "eval", ".claude/hooks", ".claude/launch.py"]),
        step("tests (no model requests)", [str(PYTHON), "-m", "pytest", "-q"]),
    ]
    if shutil.which("uv"):
        results.append(step("dependency lock is up to date", ["uv", "lock", "--check"]))
    if args.release:
        print(f"\n=== release checks for {args.release}")
        problems = release_checks(args.release)
        for problem in problems:
            print(f"  - {problem}")
        print(f"--> {'OK' if not problems else 'FAILED'}")
        results.append(not problems)
    print("\n" + ("ALL CHECKS PASSED" if all(results) else "SOME CHECKS FAILED"))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
