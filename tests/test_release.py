"""Release provenance: analysis-engine commit, generated-report identity and submission commit (tools/verify.py).

Each test builds a small throw-away Git repository with the same layout as the project (engine under src/reqsentinel,
the web interface under src/reqsentinel/web, dependency files, the organizer hash file and document). The result is
produced by the real pipeline with the scripted MockProvider; its passport is then set to the values a live run at the
temporary commit would record. No model is called.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from reqsentinel.models import AnalysisRun, RunPassport
from reqsentinel.pipeline.run import analyse
from reqsentinel.provenance import engine_files, engine_fingerprint, is_engine_path, loaded_engine_fingerprint
from reqsentinel.report.html import render_html
from reqsentinel.report.markdown import render_markdown

from .conftest import FIXTURES

ROOT = Path(__file__).resolve().parents[1]
OFFICIAL = "inputs/official/docs/requirements.md"


def _verify():
    spec = importlib.util.spec_from_file_location("project_verify", ROOT / "tools" / "verify.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


verify = _verify()


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@localhost",
                             "-c", "core.hooksPath=", "-c", "commit.gpgsign=false", *args],
                            capture_output=True, text=True, check=True)
    return result.stdout.strip()


def commit(repo: Path, message: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "--short=12", "HEAD")


@pytest.fixture(scope="module")
def base_run(tmp_path_factory) -> AnalysisRun:
    from reqsentinel.config import Settings
    from reqsentinel.llm.mock import MockProvider

    from .conftest import cashback_answers

    settings = Settings(api_key="test-key-not-real", min_interval_s=0, max_retries=2, review_batch_size=4, fallback_models=[])
    return analyse(FIXTURES / "loyalty_cashback.md", settings, MockProvider(cashback_answers))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "src/reqsentinel/web").mkdir(parents=True)
    (root / "src/reqsentinel/engine.py").write_text("PROMPT = 'review each requirement'\n", encoding="utf-8")
    (root / "src/reqsentinel/web/app.py").write_text("TITLE = 'workspace'\n", encoding="utf-8")
    (root / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
    (root / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (root / "requirements.txt").write_text("pydantic==2\n", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs/notes.md").write_text("# Notes\n", encoding="utf-8")
    document = (FIXTURES / "loyalty_cashback.md").read_bytes()
    (root / "inputs/official/docs").mkdir(parents=True)
    (root / OFFICIAL).write_bytes(document)
    (root / ".claude/hooks").mkdir(parents=True)
    (root / ".claude/hooks/official_hashes.json").write_text(
        json.dumps({OFFICIAL: hashlib.sha256(document).hexdigest()}), encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    commit(root, "engine")
    return root


def publish(repo: Path, run: AnalysisRun, *, live_calls: bool = True, **passport) -> Path:
    """Write the report files as `review` does, with the passport of a clean live run at the current commit.

    With `live_calls` the scripted answers are also turned into what a live run records: each call is a live answer
    whose SHA-256 is in a LIVE trace file under artifacts/runs/<run_id>, and the usage summary counts them. Without it
    only the passport says LIVE, which is exactly the forgery the release check must refuse."""
    values = {"mode": "LIVE", "provider": "Google Gemini API", "provider_id": "gemini", "status": "COMPLETED",
              "git_commit": git(repo, "rev-parse", "--short=12", "HEAD"),
              "git_dirty": False, "engine_fingerprint": engine_fingerprint(repo), "resumed_calls": 0,
              "document_sha256": hashlib.sha256((repo / OFFICIAL).read_bytes()).hexdigest(), **passport}
    report = run.model_copy(deep=True)
    report.passport = RunPassport.model_validate(report.passport.model_dump() | values)
    if live_calls:
        traces = repo / "artifacts/runs" / report.passport.run_id
        shutil.rmtree(traces, ignore_errors=True)
        traces.mkdir(parents=True)
        for number, call in enumerate(report.llm_calls, start=1):
            text = json.dumps({"answer": number, "stage": call.stage})
            call.source, call.response_sha256 = "live", hashlib.sha256(text.encode("utf-8")).hexdigest()
            (traces / f"{number:02d}_{call.stage}.json").write_text(json.dumps({
                "sequence": number, "stage": call.stage, "mode": "LIVE", "provider_id": report.passport.provider_id,
                "resumed": False, "response_text": text, "response_sha256": call.response_sha256,
                "validation_error": None}), encoding="utf-8")
        report.passport.usage = report.passport.usage.model_copy(update={
            "mock_calls": 0, "fresh_successful_calls": len(report.llm_calls),
            "fresh_attempts": sum(call.attempts for call in report.llm_calls)})
    return write_report(repo, report)


def write_report(repo: Path, report: AnalysisRun) -> Path:
    target = repo / "reports"
    target.mkdir(exist_ok=True)
    (target / "official-report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8", newline="\n")
    (target / "official-report.md").write_text(render_markdown(report), encoding="utf-8", newline="\n")
    (target / "official-report.html").write_text(render_html(report), encoding="utf-8", newline="\n")
    return target / "official-report.json"


def tamper(repo: Path, result: Path, change) -> Path:
    """Edit the saved result as a person could, then regenerate MD and HTML from it, so that only the edited
    claim is inconsistent (the renderers faithfully show whatever the JSON says)."""
    data = json.loads(result.read_text(encoding="utf-8"))
    change(data)
    return write_report(repo, AnalysisRun.model_validate(data))


def check(repo: Path, result: Path) -> tuple[list[str], list[str]]:
    return verify.release_report(result, repo)


def test_the_fingerprint_covers_the_engine_and_nothing_else(repo):
    assert engine_files(repo) == ["pyproject.toml", "requirements.txt", "src/reqsentinel/engine.py", "uv.lock"]
    assert is_engine_path("src/reqsentinel/pipeline/stages.py") and is_engine_path("uv.lock")
    assert not is_engine_path("src/reqsentinel/web/app.py") and not is_engine_path("docs/STATUS.md")
    assert not is_engine_path("reports/official-report.md") and not is_engine_path("ui/src/App.tsx")
    assert not is_engine_path("src/reqsentinel/__pycache__/cli.cpython-314.pyc")
    before = engine_fingerprint(repo)
    (repo / "src/reqsentinel/web/app.py").write_text("TITLE = 'other'\n", encoding="utf-8")
    (repo / "docs/notes.md").write_text("changed\n", encoding="utf-8")
    assert engine_fingerprint(repo) == before
    (repo / "src/reqsentinel/engine.py").write_bytes(b"PROMPT = 'review each requirement'\r\n")
    assert engine_fingerprint(repo) == before  # line endings of a checkout do not matter
    (repo / "src/reqsentinel/engine.py").write_text("PROMPT = 'review each requirement!'\n", encoding="utf-8")
    assert engine_fingerprint(repo) != before


def test_engine_paths_are_matched_case_insensitively_and_only_by_a_real_prefix():
    assert is_engine_path("SRC/ReqSentinel/Engine.py") and is_engine_path("./src/reqsentinel/x.py")
    assert is_engine_path("src\\reqsentinel\\pipeline\\run.py") and is_engine_path("UV.LOCK")
    assert not is_engine_path("SRC/ReqSentinel/Web/app.py")
    assert not is_engine_path(".src/reqsentinel/x.py") and not is_engine_path("../src/reqsentinel/x.py")


def test_a_new_analysis_records_the_engine_fingerprint(base_run):
    assert base_run.passport.engine_fingerprint == engine_fingerprint(ROOT)
    assert base_run.passport.engine_fingerprint.startswith("sha256:")
    assert base_run.passport.engine_fingerprint == loaded_engine_fingerprint()


def test_engine_files_changed_after_the_process_loaded_the_engine_make_the_state_unknown(monkeypatch):
    """A long-running server keeps the engine it imported; if the files changed since, provenance is not claimed."""
    from reqsentinel.config import Settings
    from reqsentinel.llm.mock import MockProvider
    from reqsentinel.pipeline import run as pipeline_run

    from .conftest import cashback_answers

    monkeypatch.setattr(pipeline_run, "loaded_engine_fingerprint", lambda: "sha256:" + "1" * 64)
    messages: list[str] = []
    settings = Settings(api_key="test-key-not-real", min_interval_s=0, max_retries=2, review_batch_size=4, fallback_models=[])
    run = analyse(FIXTURES / "loyalty_cashback.md", settings, MockProvider(cashback_answers), progress=messages.append)
    assert run.passport.git_dirty is None
    assert run.passport.engine_fingerprint == "sha256:" + "1" * 64
    assert any("файлы движка изменились" in message for message in messages)


def test_the_report_is_accepted_at_its_analysis_commit_and_the_manifest_records_its_files(repo, base_run):
    result = publish(repo, base_run)
    problems, notes = check(repo, result)
    assert problems == []
    assert any("is HEAD" in note for note in notes)
    manifest = json.loads(verify.write_manifest(result, repo).read_text(encoding="utf-8"))
    assert set(manifest["files"]) == {"official-report.json", "official-report.md", "official-report.html"}
    assert manifest["analysis_commit"] == git(repo, "rev-parse", "--short=12", "HEAD") == manifest["verified_at_head"]
    assert manifest["engine_fingerprint"] == engine_fingerprint(repo)
    assert check(repo, result)[0] == []


def test_the_files_written_by_review_are_reproducible_from_their_json(tmp_path, base_run):
    from reqsentinel.cli import save_reports

    output = tmp_path / "official-report.md"
    save_reports(base_run, output, output.with_suffix(".json"), output.with_suffix(".html"))
    reloaded = AnalysisRun.model_validate_json(output.with_suffix(".json").read_text(encoding="utf-8"))
    assert output.read_text(encoding="utf-8") == render_markdown(reloaded)
    assert output.with_suffix(".html").read_text(encoding="utf-8") == render_html(reloaded)


def test_a_later_commit_with_only_the_report_and_documentation_is_accepted(repo, base_run):
    result = publish(repo, base_run)
    verify.write_manifest(result, repo)
    analysis = git(repo, "rev-parse", "--short=12", "HEAD")
    (repo / "docs/slides.md").write_text("# Slides\n", encoding="utf-8")
    (repo / "src/reqsentinel/web/app.py").write_text("TITLE = 'polished workspace'\n", encoding="utf-8")  # not the engine
    submission = commit(repo, "report, slides, interface")
    assert submission != analysis
    problems, notes = check(repo, result)
    assert problems == []
    assert any(analysis in note and "none of them in the analysis engine" in note for note in notes)


@pytest.mark.parametrize("path, text", [
    ("src/reqsentinel/engine.py", "PROMPT = 'review each requirement, but differently'\n"),
    ("src/reqsentinel/new_rule.py", "RULE = True\n"),
    ("uv.lock", "version = 2\n"),
    ("pyproject.toml", "[project]\nname = 'demo'\nversion = '2'\n"),
    ("requirements.txt", "pydantic==3\n"),
])
def test_any_engine_change_after_the_analysis_rejects_the_report(repo, base_run, path, text):
    result = publish(repo, base_run)
    verify.write_manifest(result, repo)
    (repo / path).write_text(text, encoding="utf-8")
    commit(repo, "change " + path)
    problems, _ = check(repo, result)
    assert any("analysis engine changed" in p and path in p for p in problems), problems
    assert any("fingerprint" in p for p in problems), problems


def test_an_engine_change_that_was_reverted_leaves_the_same_engine(repo, base_run):
    result = publish(repo, base_run)
    verify.write_manifest(result, repo)
    original = (repo / "src/reqsentinel/engine.py").read_text(encoding="utf-8")
    (repo / "src/reqsentinel/engine.py").write_text("PROMPT = 'temporary'\n", encoding="utf-8")
    commit(repo, "experiment")
    (repo / "src/reqsentinel/engine.py").write_text(original, encoding="utf-8")
    commit(repo, "revert experiment")
    assert check(repo, result)[0] == []


def test_uncommitted_engine_edits_reject_the_report(repo, base_run):
    result = publish(repo, base_run)
    (repo / "src/reqsentinel/engine.py").write_text("PROMPT = 'edited, not committed'\n", encoding="utf-8")
    problems, _ = check(repo, result)
    assert any("uncommitted changes now" in p and "src/reqsentinel/engine.py" in p for p in problems)
    assert any("fingerprint" in p for p in problems)


def test_renamed_and_untracked_engine_files_count_as_uncommitted_engine_changes(repo, base_run):
    result = publish(repo, base_run, engine_fingerprint=None)  # no fingerprint: only Git can catch this
    git(repo, "mv", "docs/notes.md", "src/reqsentinel/notes_rule.py")  # a staged rename from outside into the engine
    (repo / "src/reqsentinel/brand_new.py").write_text("NEW = 1\n", encoding="utf-8")
    problems, _ = check(repo, result)
    uncommitted = next((p for p in problems if "uncommitted changes now" in p), "")
    for path in ("src/reqsentinel/notes_rule.py", "src/reqsentinel/brand_new.py"):
        assert path in uncommitted, problems
    assert "docs/notes.md ->" not in uncommitted  # paths are listed one by one, not as "a -> b"


def test_an_engine_file_moved_out_of_the_engine_after_the_analysis_is_detected_by_git(repo, base_run):
    result = publish(repo, base_run)
    verify.write_manifest(result, repo)
    git(repo, "mv", "src/reqsentinel/engine.py", "docs/engine.py")  # Git would report this as a rename into docs/
    commit(repo, "move engine file")
    problems, _ = check(repo, result)
    assert any("analysis engine changed" in p and "src/reqsentinel/engine.py" in p for p in problems), problems


def test_a_symbolic_link_inside_the_engine_rejects_the_report(repo, base_run, tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("X = 1\n", encoding="utf-8")
    try:
        (repo / "src/reqsentinel/linked.py").symlink_to(outside)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"символические ссылки здесь создавать нельзя: {error}")
    before = engine_fingerprint(repo)
    outside.write_text("X = 2\n", encoding="utf-8")
    assert engine_fingerprint(repo) == before  # the link text is hashed, the target is not followed
    commit(repo, "link")
    result = publish(repo, base_run)
    problems, _ = check(repo, result)
    assert any("symbolic link" in p and "src/reqsentinel/linked.py" in p for p in problems), problems


def test_a_directory_junction_inside_the_engine_rejects_the_report(repo, base_run, tmp_path):
    """Windows junctions need no administrator rights, so this link case runs for real; `Path.is_symlink()` is False for
    them, which is why the old check (is_symlink only) let one through and the fingerprint followed it outside."""
    winapi = pytest.importorskip("_winapi", reason="junctions exist only on Windows")
    outside = tmp_path / "outside_rules"
    outside.mkdir()
    (outside / "rule.py").write_text("RULE = 1\n", encoding="utf-8")
    link = repo / "src/reqsentinel/linked_rules"
    try:
        winapi.CreateJunction(str(outside), str(link))
    except OSError as error:
        pytest.skip(f"junction could not be created here: {error}")
    assert link.is_junction() and not link.is_symlink()
    assert "src/reqsentinel/linked_rules" in engine_files(repo)
    assert "src/reqsentinel/linked_rules/rule.py" not in engine_files(repo)  # the junction is not followed
    before = engine_fingerprint(repo)
    (outside / "rule.py").write_text("RULE = 2\n", encoding="utf-8")
    assert engine_fingerprint(repo) == before  # content outside the tree cannot move the fingerprint either way
    result = publish(repo, base_run)
    problems, _ = check(repo, result)
    assert any("symbolic link or junction" in p and "src/reqsentinel/linked_rules" in p for p in problems), problems


def test_a_forged_fingerprint_is_rejected_even_when_git_shows_no_engine_change(repo, base_run):
    result = publish(repo, base_run, engine_fingerprint="sha256:" + "0" * 64)
    verify.write_manifest(result, repo)
    commit(repo, "report")
    problems, _ = check(repo, result)
    assert any("fingerprint of the report" in p for p in problems)


def test_a_report_without_a_fingerprint_must_match_head_exactly(repo, base_run):
    result = publish(repo, base_run, engine_fingerprint=None)
    assert check(repo, result)[0] == []  # same commit: accepted as before this policy
    verify.write_manifest(result, repo)
    commit(repo, "report")
    problems, _ = check(repo, result)
    assert any("records no engine fingerprint" in p for p in problems)


def test_an_unknown_or_unrelated_analysis_commit_is_rejected(repo, base_run):
    unknown = publish(repo, base_run, git_commit="deadbeef0000")
    assert any("not in this repository" in p for p in check(repo, unknown)[0])

    shutil.rmtree(repo / "reports")
    main = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    git(repo, "checkout", "-q", "-b", "side")
    (repo / "docs/side.md").write_text("side branch\n", encoding="utf-8")
    side = commit(repo, "side")
    git(repo, "checkout", "-q", main)
    (repo / "docs/main.md").write_text("main branch\n", encoding="utf-8")
    commit(repo, "main")
    result = publish(repo, base_run, git_commit=side)
    verify.write_manifest(result, repo)
    problems, _ = check(repo, result)
    assert any("not an ancestor of HEAD" in p for p in problems)


def test_report_files_edited_after_generation_are_rejected(repo, base_run):
    result = publish(repo, base_run)
    markdown = result.with_suffix(".md")
    markdown.write_text(markdown.read_text(encoding="utf-8").replace("Готов", "Полностью готов", 1) + "\nРучная правка.\n",
                        encoding="utf-8", newline="\n")
    assert any("is not the Markdown rendered" in p for p in check(repo, result)[0])

    result = publish(repo, base_run)
    verify.write_manifest(result, repo)
    html = result.with_suffix(".html")
    html.write_text(html.read_text(encoding="utf-8") + "<!-- edit -->", encoding="utf-8", newline="\n")
    problems, _ = check(repo, result)
    assert any("is not the HTML rendered" in p for p in problems)
    assert any("changed after official-report.provenance.json" in p for p in problems)


def test_a_later_commit_needs_the_manifest_and_every_report_file_in_it(repo, base_run):
    result = publish(repo, base_run)
    commit(repo, "report without manifest")
    assert any("provenance.json is missing" in p for p in check(repo, result)[0])

    verify.write_manifest(result, repo)
    result.with_suffix(".pdf").write_bytes(b"%PDF-1.4 added later")
    commit(repo, "manifest and an unlisted pdf")
    assert any("official-report.pdf is not listed" in p for p in check(repo, result)[0])


def test_a_changed_quotation_or_document_text_is_rejected(repo, base_run):
    run = base_run.model_copy(deep=True)
    finding = next(f for f in run.findings if any(e.verified for e in f.evidence))
    evidence = next(e for e in finding.evidence if e.verified)
    evidence.span = evidence.span.model_copy(update={"quote": evidence.span.quote + " (дописано)"})
    result = publish(repo, run)
    assert any("не найдена в тексте документа" in p for p in check(repo, result)[0])

    run = base_run.model_copy(deep=True)
    run.document.blocks[0] = run.document.blocks[0].model_copy(update={"text": "Подменённый текст"})
    result = publish(repo, run)
    assert any("differs from a fresh parse" in p for p in check(repo, result)[0])


@pytest.mark.parametrize("passport, expected", [
    ({"git_dirty": True}, "uncommitted changes"),
    ({"git_dirty": None}, "state is unknown"),
    ({"mode": "REPLAY"}, "must be LIVE"),
    ({"status": "INCOMPLETE"}, "run status is INCOMPLETE"),
    ({"resumed_calls": 2}, "reused from an interrupted run"),
])
def test_live_completed_clean_runs_only(repo, base_run, passport, expected):
    result = publish(repo, base_run, **passport)
    assert any(expected in p for p in check(repo, result)[0])


def test_the_official_report_must_come_from_one_model_without_fallback(repo, base_run):
    run = base_run.model_copy(deep=True)
    assert run.llm_calls, "the scripted run makes model calls"
    run.llm_calls[-1] = run.llm_calls[-1].model_copy(update={"model": "other-model"})
    result = publish(repo, run)
    assert any("must use one model" in p for p in check(repo, result)[0])

    run = base_run.model_copy(deep=True)
    run.passport.usage = run.passport.usage.model_copy(update={"fallback_events": ["critic: a → b (quota)"]})
    result = publish(repo, run)
    assert any("switched to a fallback model" in p for p in check(repo, result)[0])


# --- Milestone 4A: the release check verifies evidence, not the self-description of the result ---------------------


def test_a_mock_run_relabelled_live_is_rejected(repo, base_run):
    """Before 4A this passed: only the passport was checked, and the scripted answers became a "LIVE" report."""
    problems, _ = check(repo, publish(repo, base_run, live_calls=False))
    assert any("not live answers: mock" in p for p in problems), problems
    assert any("counts mock, replayed or resumed" in p for p in problems), problems


def test_the_plausible_live_result_is_tied_to_its_trace_files(repo, base_run):
    problems, notes = check(repo, publish(repo, base_run))
    assert problems == []
    assert any(f"{len(base_run.llm_calls)} model answer(s) match LIVE trace files" in note for note in notes)


def _trace_dir(repo: Path, base_run: AnalysisRun) -> Path:
    return repo / "artifacts/runs" / base_run.passport.run_id


ANTHROPIC = {"provider": "Anthropic Claude API", "provider_id": "anthropic", "model": "claude-sonnet-5-5"}
COST = {"provider_id": "anthropic", "model": "claude-sonnet-5-5", "pricing_source": "https://example.invalid/pricing",
        "pricing_verified": "2026-11-26", "prices_per_mtok": {"input": 2.0, "output": 10.0}, "run_limit_usd": 3.0,
        "budget_usd": 10.0, "spent_before_usd": 0.5, "observed_usd": 0.42, "charged_usd": 0.42, "reservations": 13}


def _with_cost(cost: dict):
    def change(data):
        data["passport"]["usage"]["cost"] = cost
    return change


def test_a_genuine_anthropic_live_run_is_accepted_like_a_gemini_one(repo, base_run):
    run = base_run.model_copy(deep=True)
    for call in run.llm_calls:
        call.model = ANTHROPIC["model"]
    result = tamper(repo, publish(repo, run, **ANTHROPIC), _with_cost(COST))
    problems, notes = check(repo, result)
    assert problems == []
    assert any(f"{len(run.llm_calls)} model answer(s) match LIVE trace files" in note for note in notes)


def test_release_refuses_a_foreign_provider_a_mock_posing_as_live_and_open_money_accounting(repo, base_run):
    run = base_run.model_copy(deep=True)
    for call in run.llm_calls:
        call.model = ANTHROPIC["model"]
    result = tamper(repo, publish(repo, run, **ANTHROPIC), _with_cost(COST))
    for trace in _trace_dir(repo, run).glob("*.json"):  # the recorded answers came from another provider
        record = json.loads(trace.read_text(encoding="utf-8"))
        record["provider_id"] = "gemini"
        trace.write_text(json.dumps(record), encoding="utf-8")
    assert any("not in the LIVE trace files" in p for p in check(repo, result)[0])

    result = publish(repo, run, **ANTHROPIC)  # a paid run without its cost accounting
    assert any("must carry its cost accounting" in p for p in check(repo, result)[0])
    result = tamper(repo, publish(repo, run, **ANTHROPIC), _with_cost({**COST, "open_reservations": 1}))
    assert any("cost accounting of the run is not closed" in p for p in check(repo, result)[0])

    result = publish(repo, base_run, provider="mock (тестовая заглушка, не LLM)", provider_id="mock")
    assert any("provider 'mock' is not a live model service" in p for p in check(repo, result)[0])
    result = publish(repo, base_run, provider="Google Gemini API", provider_id="anthropic")
    assert any("which is not anthropic" in p for p in check(repo, result)[0])


def test_a_historical_gemini_result_without_provider_ids_is_still_accepted(repo, base_run):
    """Results and traces written before 4B carry no provider id: they are Gemini runs and stay valid."""
    result = publish(repo, base_run)
    for trace in _trace_dir(repo, base_run).glob("*.json"):
        record = json.loads(trace.read_text(encoding="utf-8"))
        record.pop("provider_id")
        trace.write_text(json.dumps(record), encoding="utf-8")
    result = tamper(repo, result, lambda data: (data["passport"].pop("provider_id"), data["passport"].pop("generation")))
    saved = json.loads(result.read_text(encoding="utf-8"))
    assert "provider_id" not in json.dumps(saved["passport"]) or saved["passport"]["provider_id"] is None
    assert check(repo, result)[0] == []


def test_missing_or_mismatching_trace_files_reject_the_report(repo, base_run):
    result = publish(repo, base_run)
    shutil.rmtree(_trace_dir(repo, base_run))
    assert any("trace files of the run are missing" in p for p in check(repo, result)[0])

    result = publish(repo, base_run)
    trace = sorted(_trace_dir(repo, base_run).glob("*_critic_*.json"))[0]
    record = json.loads(trace.read_text(encoding="utf-8"))
    record["response_text"] += " "  # the answer in the trace is not the one the result was built from
    record["response_sha256"] = hashlib.sha256(record["response_text"].encode("utf-8")).hexdigest()
    trace.write_text(json.dumps(record), encoding="utf-8")
    problems, _ = check(repo, result)
    assert any("not in the LIVE trace files" in p and "critic_01" in p for p in problems), problems

    result = publish(repo, base_run)
    trace = sorted(_trace_dir(repo, base_run).glob("*_extract.json"))[0]
    trace.write_text(trace.read_text(encoding="utf-8").replace('"LIVE"', '"MOCK"'), encoding="utf-8")
    assert any("not in the LIVE trace files" in p and "extract" in p for p in check(repo, result)[0])


def test_the_manifest_carries_the_answer_hashes_when_the_traces_are_not_committed(repo, base_run):
    result = publish(repo, base_run)
    manifest = json.loads(verify.write_manifest(result, repo).read_text(encoding="utf-8"))
    saved = AnalysisRun.model_validate_json(result.read_text(encoding="utf-8"))
    assert manifest["answers"] == sorted(call.response_sha256 for call in saved.llm_calls)
    shutil.rmtree(_trace_dir(repo, base_run))  # traces live in a git-ignored folder: a clean clone has none
    problems, notes = check(repo, result)
    assert problems == [] and any("trace files are not present here" in note for note in notes)

    manifest["answers"] = manifest["answers"][1:]  # a manifest that does not list every answer proves nothing
    verify.manifest_path(result).write_text(json.dumps(manifest), encoding="utf-8")
    assert any("trace files of the run are missing" in p for p in check(repo, result)[0])


def _pass(data: dict, pass_id: str) -> dict:
    return next(record for record in data["passes"] if record["id"] == pass_id)


@pytest.mark.parametrize("change, expected", [
    (lambda d: d["summary"].update(findings_total=d["summary"]["findings_total"] + 1), "summary counts differ"),
    (lambda d: d["summary"].update(critical_finding_ids=[]), "summary counts differ"),
    (lambda d: d["readiness"].update(verdict="READY", reasons=["Готов."]), "readiness verdict differs"),
    (lambda d: d.update(passes=[p for p in d["passes"] if p["id"] != "critic"]), "required analysis pass critic is missing"),
    (lambda d: d.update(passes=[p for p in d["passes"] if p["id"] != "set_review"]), "required analysis pass set_review"),
    (lambda d: _pass(d, "set_interface").update(reason=None), "without a reason"),
    (lambda d: _pass(d, "review_each").update(status="not_applicable", reason="—"), "analysis pass review_each is"),
    (lambda d: d.update(llm_calls=[c for c in d["llm_calls"] if not c["stage"].startswith("review_")]),
     "pass review_each is marked done, but no model call"),
    (lambda d: d["reviews"][0].update(reviewed=False), "requirements without a model assessment"),
    (lambda d: d.update(reviews=d["reviews"][1:]), "do not correspond one-to-one"),
    (lambda d: d["passport"].update(incomplete_reasons=["этап не выполнен"]), "contradicts its incomplete reasons"),
    (lambda d: d["llm_calls"][0].update(resumed=True), "reused from an earlier run"),
    (lambda d: d["llm_calls"][0].update(failed=True), "failed model calls"),
    (lambda d: d["llm_calls"][0].update(response_sha256=None), "without an answer hash"),
    (lambda d: d["passport"]["usage"].update(fresh_attempts=99), "does not match the call log"),
    (lambda d: d.update(llm_calls=[]), "records no model calls"),
])
def test_internally_inconsistent_results_are_rejected(repo, base_run, change, expected):
    result = tamper(repo, publish(repo, base_run), change)
    problems, _ = check(repo, result)
    assert any(expected in p for p in problems), problems


def test_a_pass_not_applicable_with_a_reason_is_accepted(repo, base_run):
    """Valid input stays valid: "not applicable" with a stated reason is a legitimate status of a set pass."""
    from reqsentinel.pipeline.decide import decide, summarise

    def no_logic(data):
        _pass(data, "set_logic").update(status="not_applicable", reason="В документе меньше двух правил.")
        data["llm_calls"] = [call for call in data["llm_calls"] if call["stage"] != "set_logic"]
        data["passport"]["usage"].update(fresh_successful_calls=len(data["llm_calls"]),
                                         fresh_attempts=sum(call["attempts"] for call in data["llm_calls"]))
        run = AnalysisRun.model_validate(data)  # counts and verdict as the engine computes them for such a run
        data["summary"] = summarise(run).model_dump(mode="json")
        data["readiness"] = decide(run).model_dump(mode="json")
    result = tamper(repo, publish(repo, base_run), no_logic)
    assert check(repo, result)[0] == []


@pytest.mark.parametrize("content", [
    '{"passport": null}', "[1, 2, 3]", '{"passport": {"mode": "LIVE", "status": "COMPLETED"}}', '{"passport": [], "x": 1}',
    "{не json", "",
])
def test_malformed_result_files_produce_a_verdict_not_a_traceback(repo, content):
    result = repo / "reports" / "official-report.json"
    result.parent.mkdir(exist_ok=True)
    result.write_text(content, encoding="utf-8")
    problems, _ = check(repo, result)
    assert problems  # never empty, never an exception


@pytest.mark.parametrize("change", [
    lambda d: d.update(readiness=None),
    lambda d: d.update(findings={"F-001": "a mapping instead of a list"}),
    lambda d: d["passport"].update(usage=[1, 2]),
    lambda d: d.update(llm_calls="none"),
])
def test_results_with_wrong_shapes_are_refused(repo, base_run, change):
    result = publish(repo, base_run)
    data = json.loads(result.read_text(encoding="utf-8"))
    change(data)
    result.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    problems, _ = check(repo, result)
    assert problems and any("schema" in p or "malformed" in p for p in problems), problems


def test_markdown_and_html_are_required(repo, base_run):
    result = publish(repo, base_run)
    result.with_suffix(".md").unlink()
    assert any("official-report.md is missing" in p for p in check(repo, result)[0])
    result = publish(repo, base_run)
    result.with_suffix(".html").unlink()
    assert any("official-report.html is missing" in p for p in check(repo, result)[0])


def test_a_missing_organizer_document_is_a_problem_not_a_silent_skip(repo, base_run):
    result = publish(repo, base_run)
    (repo / OFFICIAL).unlink()
    assert any("organizer document" in p and "is missing" in p for p in check(repo, result)[0])


def test_a_pdf_must_belong_to_the_result(repo, base_run):
    from reqsentinel.report.pdf import render_pdf

    result = publish(repo, base_run)
    run = AnalysisRun.model_validate_json(result.read_text(encoding="utf-8"))
    result.with_suffix(".pdf").write_bytes(render_pdf(run))
    assert check(repo, result)[0] == []

    other = run.model_copy(deep=True)
    other.passport.run_id = "20990101T000000-000000"
    result.with_suffix(".pdf").write_bytes(render_pdf(other))
    assert any("does not belong to this result" in p and "run id" in p for p in check(repo, result)[0])

    result.with_suffix(".pdf").write_bytes(b"%PDF-1.4 not really a pdf")
    assert any("cannot be read as PDF" in p for p in check(repo, result)[0])
