"""One command that checks the repository:  python tools/verify.py [--release <report.json> [--write-manifest]]

Default: linter, the full deterministic test suite (it includes the organizer-hash check, the secret scan of
tracked files and the harness tests) and the dependency lock check. No model requests are made.

--release additionally checks a generated result file for submission:
  * the run is LIVE and COMPLETED, used one model (no fallback switch) and reused no answers of an interrupted run;
  * the input is the byte-identical organizer document, and the saved document text equals a fresh parse of it;
  * every quotation in the result is cut from that text, the counts match the findings, no pass failed;
  * the Markdown and HTML next to the JSON are exactly what the report generator renders from it;
  * provenance: the run started from a clean working tree; either its analysis commit is HEAD, or it is an ancestor
    of HEAD, Git shows no change to any analysis-engine path since then (reqsentinel.provenance) and the engine
    fingerprint recorded in the passport equals the fingerprint of the current files. A later commit that only adds
    the report, slides or documentation is therefore accepted; any change to the engine rejects the report.
  * report identity: `<name>.provenance.json` next to the result lists the SHA-256 of every report file. It is
    required once HEAD differs from the analysis commit, and every listed file must still match it.

--write-manifest writes (or refreshes) that provenance file, only when every release check passes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
OFFICIAL = "inputs/official/docs/requirements.md"
MANIFEST_SUFFIX = ".provenance.json"
REPORT_SUFFIXES = (".md", ".html", ".pdf")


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


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest_path(result_file: Path) -> Path:
    return result_file.with_name(result_file.stem + MANIFEST_SUFFIX)


def _report_files(result_file: Path) -> list[Path]:
    return [result_file, *[result_file.with_suffix(s) for s in REPORT_SUFFIXES if result_file.with_suffix(s).is_file()]]


def _status_paths(root: Path) -> set[str]:
    """Every path `git status` reports as changed, staged or untracked — both sides of a rename or copy."""
    raw = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all").stdout
    entries = raw.split("\0")
    paths: set[str] = set()
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if len(entry) < 4:
            continue
        code, path = entry[:2], entry[3:]
        paths.add(path)
        if "R" in code or "C" in code:  # "-z" puts the original path in the next entry
            if index < len(entries) and entries[index]:
                paths.add(entries[index])
            index += 1
    return paths


def _provenance(passport: dict, root: Path, notes: list[str]) -> list[str]:
    from reqsentinel.provenance import engine_files, engine_fingerprint, is_engine_path

    problems: list[str] = []
    head = _git(root, "rev-parse", "--short=12", "HEAD").stdout.strip()
    commit = passport.get("git_commit")
    recorded = passport.get("engine_fingerprint")
    current = engine_fingerprint(root)
    if passport.get("git_dirty") is not False:
        problems.append("report was produced from a working tree with uncommitted changes (or the state is unknown)")
    uncommitted = sorted(path for path in _status_paths(root) if is_engine_path(path))
    if uncommitted:
        problems.append("analysis-engine files have uncommitted changes now: " + ", ".join(uncommitted))
    links = [path for path in engine_files(root) if (root / path).is_symlink()]
    if links:
        problems.append("the analysis engine contains a symbolic link (its target is outside the fingerprint): " + ", ".join(links))
    if not commit:
        return problems + ["report records no analysis commit"]
    if commit == head:
        if recorded and recorded != current:
            problems.append(f"engine fingerprint of the report ({recorded}) differs from the current files ({current})")
        notes.append(f"analysis commit {commit} is HEAD")
        return problems
    if not recorded:
        problems.append(f"report was produced by commit {commit}, HEAD is {head}, and the report records no engine "
                        "fingerprint: a later submission commit is accepted only for reports that record one")
    if _git(root, "cat-file", "-e", f"{commit}^{{commit}}").returncode != 0:
        return problems + [f"analysis commit {commit} is not in this repository"]
    if _git(root, "merge-base", "--is-ancestor", commit, "HEAD").returncode != 0:
        problems.append(f"analysis commit {commit} is not an ancestor of HEAD {head}")
    # --no-renames: a file moved out of (or into) the engine shows up as a deletion plus an addition, both paths listed
    changed = [line.strip() for line in _git(root, "diff", "--name-only", "--no-renames", commit, "HEAD").stdout.splitlines()
               if line.strip()]
    engine_changed = [path for path in changed if is_engine_path(path)]
    if engine_changed:
        problems.append(f"analysis engine changed since commit {commit}: " + ", ".join(engine_changed))
    if recorded and recorded != current:
        problems.append(f"engine fingerprint of the report ({recorded}) differs from the current files ({current})")
    if not problems:
        notes.append(f"analysis commit {commit}, submission HEAD {head}: {len(changed)} file(s) changed since, none of "
                     f"them in the analysis engine; engine fingerprint {current} matches")
    return problems


def _identity(result_file: Path, data: dict, root: Path, notes: list[str]) -> list[str]:
    """The files next to the JSON are what the generator renders from it, and match the provenance manifest."""
    from reqsentinel.models import AnalysisRun
    from reqsentinel.report.html import render_html
    from reqsentinel.report.markdown import render_markdown
    from reqsentinel.web.registry import integrity_problems

    problems: list[str] = []
    try:
        run = AnalysisRun.model_validate(data)
    except ValueError as exc:
        return [f"result does not match the result schema: {str(exc)[:300]}"]
    problems += integrity_problems(run)
    markdown, html = result_file.with_suffix(".md"), result_file.with_suffix(".html")
    if markdown.is_file() and markdown.read_text(encoding="utf-8") != render_markdown(run):
        problems.append(f"{markdown.name} is not the Markdown rendered from {result_file.name} (edited after generation?)")
    if html.is_file() and html.read_text(encoding="utf-8") != render_html(run):
        problems.append(f"{html.name} is not the HTML rendered from {result_file.name} (edited after generation?)")

    passport = data.get("passport", {})
    manifest = manifest_path(result_file)
    head = _git(root, "rev-parse", "--short=12", "HEAD").stdout.strip()
    if not manifest.is_file():
        if passport.get("git_commit") != head:
            problems.append(f"{manifest.name} is missing: write it with --write-manifest before committing the report")
        return problems
    try:
        recorded = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return problems + [f"cannot read {manifest.name}: {exc}"]
    for key, value in (("run_id", passport.get("run_id")), ("analysis_commit", passport.get("git_commit")),
                       ("engine_fingerprint", passport.get("engine_fingerprint")),
                       ("document_sha256", passport.get("document_sha256"))):
        if recorded.get(key) != value:
            problems.append(f"{manifest.name}: {key} is {recorded.get(key)!r}, the report says {value!r}")
    files = recorded.get("files") or {}
    if result_file.name not in files:
        problems.append(f"{manifest.name} does not list {result_file.name}")
    for name, digest in files.items():
        target = manifest.parent / name
        if "/" in name or "\\" in name or not target.is_file():
            problems.append(f"{manifest.name}: listed file {name} is missing")
        elif _sha256(target) != digest:
            problems.append(f"{name} changed after {manifest.name} was written")
    for path in _report_files(result_file):
        if path.name not in files:
            problems.append(f"{path.name} is not listed in {manifest.name}")
    if not problems:
        notes.append(f"{manifest.name}: {len(files)} report file(s) match their recorded SHA-256")
    return problems


def release_report(result_file: Path, root: Path = ROOT) -> tuple[list[str], list[str]]:
    """(problems, notes) for a generated result; no problems means it may be submitted."""
    problems: list[str] = []
    notes: list[str] = []
    try:
        data = json.loads(result_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"cannot read {result_file}: {exc}"], notes
    passport = data.get("passport", {})
    if passport.get("mode") != "LIVE":
        problems.append(f"report mode is {passport.get('mode')}, a submitted report must be LIVE")
    if passport.get("status") != "COMPLETED":
        problems.append(f"run status is {passport.get('status')}: {passport.get('incomplete_reasons')}")
    if passport.get("resumed_calls"):
        problems.append(f"{passport['resumed_calls']} answers were reused from an interrupted run; submit a single clean run")
    models = sorted({call.get("model") for call in data.get("llm_calls", []) if call.get("model")})
    if models and models != [passport.get("model")]:
        problems.append(f"answers came from {', '.join(models)}; the submitted report must use one model ({passport.get('model')})")
    fallback = (passport.get("usage") or {}).get("fallback_events") or []
    if fallback:
        problems.append("the run switched to a fallback model: " + "; ".join(fallback))
    expected = json.loads((root / ".claude/hooks/official_hashes.json").read_text(encoding="utf-8"))[OFFICIAL]
    if passport.get("document_sha256") != expected:
        problems.append("report input is not the byte-identical organizer document")
    local = root / OFFICIAL
    if local.exists() and _sha256(local) != expected:
        problems.append("local organizer document differs from the recorded hash")
    if local.exists() and passport.get("document_sha256") == expected:
        from reqsentinel.ingest import load_document

        fresh = [(block.id, block.text) for block in load_document(local).blocks]
        saved = [(block.get("id"), block.get("text")) for block in data.get("document", {}).get("blocks", [])]
        if fresh != saved:
            problems.append("the document text saved in the result differs from a fresh parse of the organizer document")
    summary = data.get("summary", {})
    if summary.get("evidence_verified", 0) < sum(len([e for e in f.get("evidence", []) if e.get("verified")]) for f in data.get("findings", [])):
        problems.append("summary counts do not match the findings")
    if not data.get("requirements"):
        problems.append("the result contains no requirements")
    not_done = [record.get("id") for record in data.get("passes", []) if record.get("status") in ("failed", "skipped")]
    if not_done:
        problems.append(f"analysis passes not completed: {', '.join(not_done)}")
    problems += _provenance(passport, root, notes)
    problems += _identity(result_file, data, root, notes)
    return problems, notes


def release_checks(result_file: Path, root: Path = ROOT) -> list[str]:
    return release_report(result_file, root)[0]


def write_manifest(result_file: Path, root: Path = ROOT) -> Path:
    """Record the identity of the generated report files; call only after every release check passed."""
    data = json.loads(result_file.read_text(encoding="utf-8"))
    passport = data.get("passport", {})
    target = manifest_path(result_file)
    body = {
        "schema": 1,
        "purpose": "identity of the generated report files; checked by tools/verify.py --release",
        "run_id": passport.get("run_id"),
        "analysis_commit": passport.get("git_commit"),
        "engine_fingerprint": passport.get("engine_fingerprint"),
        "document_sha256": passport.get("document_sha256"),
        "mode": passport.get("mode"),
        "model": passport.get("model"),
        "status": passport.get("status"),
        "verified_at_head": _git(root, "rev-parse", "--short=12", "HEAD").stdout.strip(),
        "verified_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "files": {path.name: _sha256(path) for path in _report_files(result_file)},
    }
    target.write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--release", type=Path, metavar="REPORT_JSON", help="also validate a generated result for submission")
    parser.add_argument("--write-manifest", action="store_true",
                        help="with --release: write <name>.provenance.json when every release check passes")
    args = parser.parse_args()
    if args.write_manifest and not args.release:
        parser.error("--write-manifest needs --release REPORT_JSON")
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
        problems, notes = release_report(args.release)
        for note in notes:
            print(f"  · {note}")
        for problem in problems:
            print(f"  - {problem}")
        if not problems and args.write_manifest:
            print(f"  · written: {write_manifest(args.release)}")
        print(f"--> {'OK' if not problems else 'FAILED'}")
        results.append(not problems)
    print("\n" + ("ALL CHECKS PASSED" if all(results) else "SOME CHECKS FAILED"))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
