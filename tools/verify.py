"""One command that checks the repository:  python tools/verify.py [--release <report.json> [--write-manifest]]

Default: linter, the full deterministic test suite (it includes the organizer-hash check, the secret scan of
tracked files and the harness tests) and the dependency lock check. No model requests are made.

--release additionally checks a generated result file for submission:
  * the run is LIVE and COMPLETED, used one model (no fallback switch) and reused no answers of an interrupted run;
  * the input is the byte-identical organizer document, and the saved document text equals a fresh parse of it;
  * every quotation in the result is cut from that text;
  * evidence instead of self-description: every required pass is present with an allowed status; every model call is
    a live, non-resumed answer whose SHA-256 is found in the LIVE trace files of the run (artifacts/runs/<run_id>) or,
    when they are not present, in the provenance manifest written while they were; the usage summary matches the call
    log; each requirement has exactly one model assessment; the summary counts and the readiness verdict are
    recomputed by the code and must be equal to the saved ones. This is a consistency check against the recorded
    traces, not a cryptographic proof: someone who rewrites the traces and the result together is not detected;
  * the Markdown and HTML next to the JSON exist and are exactly what the report generator renders from it; a PDF, if
    present, names this run and document in its text (its exact bytes are pinned by the manifest);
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
TRACE_ROOT = "artifacts/runs"  # where `review --trace-dir artifacts/runs` keeps every answer of a run
# Every pass a submitted report must contain, with the statuses it may have. "not_applicable" needs a stated reason
# (no acceptance criteria, fewer than two rules, no interface, no candidates for the critic).
REQUIRED_PASSES = {
    "extract": {"done"}, "review_each": {"done"}, "set_acceptance": {"done", "not_applicable"},
    "set_logic": {"done", "not_applicable"}, "set_interface": {"done", "not_applicable"}, "set_review": {"done"},
    "rules": {"done"}, "critic": {"done", "not_applicable"},
}
# A model pass marked "done" must have at least one recorded model call of its stage.
LIVE_PROVIDERS = {"gemini": "Google Gemini API", "anthropic": "Anthropic Claude API"}  # provider_id → passport name
PASS_STAGES = {"extract": ("extract",), "review_each": ("review_",), "set_acceptance": ("set_acceptance",),
               "set_logic": ("set_logic",), "set_interface": ("set_interface",), "set_review": ("set_review",),
               "critic": ("critic_",)}


def clean_env() -> dict[str, str]:
    """The checks never see the developer's model credentials or settings, and never read `.env`."""
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("GEMINI_", "REQSENTINEL_", "GOOGLE_", "ANTHROPIC_"))}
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
    from reqsentinel.provenance import engine_files, engine_fingerprint, is_engine_path, is_link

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
    links = [path for path in engine_files(root) if is_link(root / path)]
    if links:
        problems.append("the analysis engine contains a symbolic link or junction (its target is outside the "
                        "fingerprint): " + ", ".join(links))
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


def _trace_answers(root: Path, run_id: str, provider_id: str = "gemini") -> tuple[set[str], list[str]] | None:
    """SHA-256 of every answer in the LIVE trace files of a run, plus the files that could not be used; None if the
    run has no trace folder here. Schema-rejected answers are traced too, so they are included. A trace of another
    provider than the passport's is not usable (traces written before 4B carry no provider id and are Gemini)."""
    folder = root / TRACE_ROOT / run_id
    if not run_id or not folder.is_dir():
        return None
    answers: set[str] = set()
    unusable: list[str] = []
    for file in sorted(folder.glob("*.json")):
        try:
            record = json.loads(file.read_text(encoding="utf-8"))
            digest = hashlib.sha256(record["response_text"].encode("utf-8")).hexdigest()
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            unusable.append(file.name)
            continue
        if (record.get("mode") != "LIVE" or record.get("resumed") or record.get("response_sha256") not in (None, digest)
                or (record.get("provider_id") or "gemini") != provider_id):
            unusable.append(file.name)
            continue
        answers.add(digest)
    return answers, unusable


def _analysis_evidence(run, root: Path, notes: list[str], manifest: dict | None) -> list[str]:
    """What the result claims, checked against what it contains: required passes, live calls tied to trace files,
    one assessment per requirement, and counts and verdict recomputed by the code instead of read from the file."""
    from reqsentinel.pipeline.decide import decide, summarise

    problems: list[str] = []
    passport = run.passport
    if (passport.status == "COMPLETED") == bool(passport.incomplete_reasons):
        problems.append(f"passport status {passport.status} contradicts its incomplete reasons {passport.incomplete_reasons}")
    passes = {record.id: record for record in run.passes}
    for pass_id, allowed in REQUIRED_PASSES.items():
        record = passes.get(pass_id)
        if record is None:
            problems.append(f"required analysis pass {pass_id} is missing from the result")
        elif str(record.status) not in allowed:
            problems.append(f"analysis pass {pass_id} is {record.status}; a submitted report needs {' or '.join(sorted(allowed))}")
        elif str(record.status) == "not_applicable" and not record.reason:
            problems.append(f"analysis pass {pass_id} is marked not applicable without a reason")

    calls = run.llm_calls
    if not calls:
        problems.append("the result records no model calls: it was not produced by the model")
    sources = sorted({call.source for call in calls if call.source != "live"})
    if sources:
        problems.append(f"model calls that are not live answers: {', '.join(sources)}")
    if any(call.resumed for call in calls):
        problems.append("the call log contains answers reused from an earlier run")
    if any(call.failed for call in calls):
        problems.append("the call log contains failed model calls, which a completed run cannot have")
    usage = passport.usage
    attempts = sum(call.attempts for call in calls)
    if usage is None:
        problems.append("the passport has no usage summary")
    else:
        if usage.mock_calls or usage.replayed_calls or usage.resumed_calls:
            problems.append("the usage summary counts mock, replayed or resumed answers")
        if usage.fresh_successful_calls != len(calls) or usage.fresh_attempts != attempts:
            problems.append(f"usage summary ({usage.fresh_successful_calls} answers, {usage.fresh_attempts} attempts) does "
                            f"not match the call log ({len(calls)} answers, {attempts} attempts)")
    for pass_id, prefixes in PASS_STAGES.items():
        record = passes.get(pass_id)
        if record is not None and str(record.status) == "done" and not any(call.stage.startswith(prefixes) for call in calls):
            problems.append(f"pass {pass_id} is marked done, but no model call of that stage is recorded")

    hashes = [call.response_sha256 for call in calls]
    if any(digest is None for digest in hashes):
        problems.append("model calls without an answer hash: the result cannot be tied to its recorded answers "
                        "(produced by an engine older than this check)")
    elif calls:
        traces = _trace_answers(root, passport.run_id, passport.provider_id or "gemini")
        if traces is not None:
            answers, unusable = traces
            missing = [call.stage for call in calls if call.response_sha256 not in answers]
            if missing:
                problems.append(f"{len(missing)} recorded answer(s) are not in the LIVE trace files under "
                                f"{TRACE_ROOT}/{passport.run_id} (stages: {', '.join(missing[:6])})")
            else:
                notes.append(f"{len(calls)} model answer(s) match LIVE trace files in {TRACE_ROOT}/{passport.run_id}"
                             + (f"; {len(unusable)} other trace file(s) not used" if unusable else ""))
        elif manifest is not None and sorted(manifest.get("answers") or []) == sorted(hashes):
            notes.append("trace files are not present here; the answer hashes equal those checked against the trace "
                         "files when the provenance manifest was written")
        else:
            problems.append(f"trace files of the run are missing ({TRACE_ROOT}/{passport.run_id}): the live answers "
                            "cannot be tied to the result")

    requirement_ids = [requirement.id for requirement in run.requirements]
    reviews = {review.requirement_id: review for review in run.reviews}
    if sorted(reviews) != sorted(requirement_ids) or len(run.reviews) != len(requirement_ids):
        problems.append("the requirement assessments do not correspond one-to-one to the extracted requirements")
    unreviewed = [req_id for req_id in requirement_ids if not (reviews.get(req_id) and reviews[req_id].reviewed)]
    if unreviewed:
        problems.append(f"requirements without a model assessment: {', '.join(unreviewed[:10])}")
    if run.summary != summarise(run):
        problems.append("the summary counts differ from the counts recomputed from the findings")
    if run.readiness != decide(run):
        problems.append("the readiness verdict differs from the verdict recomputed by the code")
    return problems


def _pdf_matches(pdf: Path, run) -> list[str]:
    """A PDF cannot be re-rendered byte for byte on another machine (fonts differ), so its text must at least name this
    run and its document; the manifest then pins its exact bytes."""
    try:
        from pypdf import PdfReader

        text = " ".join((page.extract_text() or "") for page in PdfReader(str(pdf)).pages)
    except Exception as exc:  # noqa: BLE001 - an unreadable PDF is a problem to report, not a crash
        return [f"{pdf.name} cannot be read as PDF ({type(exc).__name__})"]
    flat = "".join(text.split())
    expected = {"run id": run.passport.run_id, "document SHA-256": run.passport.document_sha256}
    missing = [name for name, value in expected.items() if value and "".join(str(value).split()) not in flat]
    return [f"{pdf.name} does not belong to this result (its text lacks the {', '.join(missing)})"] if missing else []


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
    manifest = manifest_path(result_file)
    recorded: dict | None = None
    if manifest.is_file():
        try:
            recorded = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return problems + [f"cannot read {manifest.name}: {exc}"]
        if not isinstance(recorded, dict):
            return problems + [f"{manifest.name} is not a provenance manifest"]
    problems += _analysis_evidence(run, root, notes, recorded)
    markdown, html, pdf = (result_file.with_suffix(suffix) for suffix in REPORT_SUFFIXES)
    for path, render, kind in ((markdown, render_markdown, "Markdown"), (html, render_html, "HTML")):
        if not path.is_file():
            problems.append(f"{path.name} is missing: the {kind} report must be submitted next to {result_file.name}")
        elif path.read_text(encoding="utf-8") != render(run):
            problems.append(f"{path.name} is not the {kind} rendered from {result_file.name} (edited after generation?)")
    if pdf.is_file():
        problems += _pdf_matches(pdf, run)

    passport = data.get("passport", {})
    head = _git(root, "rev-parse", "--short=12", "HEAD").stdout.strip()
    if recorded is None:
        if passport.get("git_commit") != head:
            problems.append(f"{manifest.name} is missing: write it with --write-manifest before committing the report")
        return problems
    for key, value in (("run_id", passport.get("run_id")), ("analysis_commit", passport.get("git_commit")),
                       ("engine_fingerprint", passport.get("engine_fingerprint")),
                       ("document_sha256", passport.get("document_sha256"))):
        if recorded.get(key) != value:
            problems.append(f"{manifest.name}: {key} is {recorded.get(key)!r}, the report says {value!r}")
    provider_id = passport.get("provider_id") or "gemini"
    if "provider_id" in recorded and recorded["provider_id"] != provider_id:  # manifests before 4B have no provider id
        problems.append(f"{manifest.name}: provider_id is {recorded['provider_id']!r}, the report says {provider_id!r}")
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
    """(problems, notes) for a generated result; no problems means it may be submitted. A malformed or internally
    inconsistent file yields a problem, never a traceback: a self-declared COMPLETED status proves nothing."""
    notes: list[str] = []
    try:
        data = json.loads(result_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"cannot read {result_file}: {exc}"], notes
    if not isinstance(data, dict) or not isinstance(data.get("passport"), dict):
        return ["the file is not an analysis result (no passport object)"], notes
    try:
        return _release_report(result_file, data, root, notes), notes
    except Exception as exc:  # noqa: BLE001 - every malformed shape must end in a verdict
        return [f"the result is malformed or internally inconsistent ({type(exc).__name__}: {str(exc)[:200]})"], notes


def _release_report(result_file: Path, data: dict, root: Path, notes: list[str]) -> list[str]:
    problems: list[str] = []
    passport = data["passport"]
    if passport.get("mode") != "LIVE":
        problems.append(f"report mode is {passport.get('mode')}, a submitted report must be LIVE")
    if passport.get("status") != "COMPLETED":
        problems.append(f"run status is {passport.get('status')}: {passport.get('incomplete_reasons')}")
    if passport.get("resumed_calls"):
        problems.append(f"{passport['resumed_calls']} answers were reused from an interrupted run; submit a single clean run")
    provider_id = passport.get("provider_id") or "gemini"  # results written before 4B carry no id and are Gemini runs
    if provider_id not in LIVE_PROVIDERS:
        problems.append(f"provider {provider_id!r} is not a live model service ({', '.join(LIVE_PROVIDERS)})")
    elif passport.get("provider") != LIVE_PROVIDERS[provider_id]:
        problems.append(f"passport names the provider {passport.get('provider')!r}, which is not {provider_id}")
    cost = (passport.get("usage") or {}).get("cost")
    if provider_id == "anthropic" and not cost:
        problems.append("a paid run must carry its cost accounting (passport.usage.cost)")
    if cost and (cost.get("open_reservations") or cost.get("ledger_problem")):
        problems.append(f"the cost accounting of the run is not closed: {cost.get('open_reservations')} open "
                        f"reservation(s), ledger problem {cost.get('ledger_problem')!r}")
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
    if not local.exists():
        problems.append(f"the organizer document {OFFICIAL} is missing: the saved text cannot be compared with a fresh parse")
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
    return problems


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
        "provider_id": passport.get("provider_id") or "gemini",
        "model": passport.get("model"),
        "generation": passport.get("generation"),
        "status": passport.get("status"),
        "verified_at_head": _git(root, "rev-parse", "--short=12", "HEAD").stdout.strip(),
        "verified_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "files": {path.name: _sha256(path) for path in _report_files(result_file)},
        # answer hashes that matched the LIVE trace files when this manifest was written (traces stay outside Git)
        "answers": sorted(call["response_sha256"] for call in data.get("llm_calls", []) if call.get("response_sha256")),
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
