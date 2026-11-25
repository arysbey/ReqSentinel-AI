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


def publish(repo: Path, run: AnalysisRun, **passport) -> Path:
    """Write the report files as `review` does, with the passport of a clean live run at the current commit."""
    values = {"mode": "LIVE", "status": "COMPLETED", "git_commit": git(repo, "rev-parse", "--short=12", "HEAD"),
              "git_dirty": False, "engine_fingerprint": engine_fingerprint(repo), "resumed_calls": 0,
              "document_sha256": hashlib.sha256((repo / OFFICIAL).read_bytes()).hexdigest(), **passport}
    report = run.model_copy(deep=True)
    report.passport = RunPassport.model_validate(report.passport.model_dump() | values)
    target = repo / "reports"
    target.mkdir(exist_ok=True)
    (target / "official-report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8", newline="\n")
    (target / "official-report.md").write_text(render_markdown(report), encoding="utf-8", newline="\n")
    (target / "official-report.html").write_text(render_html(report), encoding="utf-8", newline="\n")
    return target / "official-report.json"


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
