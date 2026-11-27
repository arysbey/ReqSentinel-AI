"""Stage 5Ж: review and audit archives never carry the held-out set, credentials or the user's home path.

Root cause covered here: bundles before 5Ж packed `eval/heldout/` and `eval/labels/heldout/` (`eval/EXPOSURE.md`, item 5).
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


audit = _load("make_audit_bundle")
review = _load("make_review_bundle")


def test_the_held_out_descriptions_are_cut_from_the_bundled_eval_readme():
    text = (ROOT / "eval" / "README.md").read_text(encoding="utf-8")
    assert text.count("- `heldout/") >= 6  # the source still documents the set for the team
    redacted = audit.redact_eval_readme(text)
    assert "- `heldout/" not in redacted
    assert "- `dev/" in redacted  # the development set stays visible


def test_the_redaction_refuses_to_guess_when_the_list_is_not_found():
    try:
        audit.redact_eval_readme("# no list here\n")
    except SystemExit as stop:
        assert "exactly once" in str(stop)
    else:
        raise AssertionError("a README without the held-out list must stop the build")


def test_held_out_files_and_private_paths_are_never_admitted():
    for name in ("eval/heldout/x.md", "eval/labels/heldout/x.json", "inputs/official/a.md", ".env", "a/.env.local",
                 ".venv/x.py", "ui/node_modules/x.js", "artifacts/runs/r/01.json", ".cache/x.txt", "x/.git/config"):
        assert not audit._allowed(name) or name.startswith(audit.EXCLUDED_PREFIXES), name
    for name in ("src/reqsentinel/models.py", "eval/labels/dev/parcel-lockers.json", "docs/STATUS.md"):
        assert audit._allowed(name) and not name.startswith(audit.EXCLUDED_PREFIXES), name


def test_the_old_review_bundle_leaves_the_held_out_set_out_as_well():
    assert "repository/eval/heldout/" in review.HELDOUT_PREFIXES
    assert "repository/eval/labels/heldout/" in review.HELDOUT_PREFIXES


def test_project_and_home_paths_are_replaced():
    project = str(audit.ROOT)
    samples = [project + "\\src\\a.py", audit.ROOT.as_posix() + "/src/a.py", "C:\\Users\\someone\\x", "C:/Users/other/y",
               "C:\\\\Users\\\\third\\\\z"]
    for sample in samples:
        cleaned = audit.sanitize(sample)
        assert "Users" not in cleaned, sample
        assert cleaned.startswith(("<project>", "<home>")), cleaned


def test_only_placeholder_and_project_addresses_pass_the_e_mail_scan():
    assert audit._personal_emails("t@example.invalid a@example.com noreply@anthropic.com b@x.test") == []
    real, lookalike = "someone" + "@" + "realmail.com", "x" + "@" + "example.com.evil.org"  # kept out of this file's text
    assert audit._personal_emails(real) == [real]
    assert audit._personal_emails(lookalike) == [lookalike]


def test_organizer_files_come_from_the_allowlist_and_are_hash_checked(tmp_path, monkeypatch):
    """Stage 5З: the organizer materials return to the archive, but only allowlisted and only byte-identical.

    Stage 5К: the organizer files are not part of the repository, so in a clean clone the first half has nothing to
    read (the test used to fail there with FileNotFoundError, `tools/clean_clone_check.py`); the allowlist, the
    exclusions and the refusal of a changed file are checked everywhere."""
    assert set(audit.ORGANIZER_ALLOWLIST) == {"inputs/official/README.md", "inputs/official/docs/requirements.md",
                                             "inputs/official/.gitignore"}
    if all((audit.ROOT / name).exists() for name in audit.ORGANIZER_ALLOWLIST):
        entries = audit.organizer_entries()
        assert set(entries) == {"organizer/official/README.md", "organizer/official/docs/requirements.md",
                                "organizer/official/.gitignore"}
    text = audit.exclusions_text()
    for name in ("inputs/official/.env.example", "inputs/kickoff-transcript.txt", "inputs/chatgpt-work/**",
                 "eval/labels/heldout/**"):
        assert name in text, name
    (tmp_path / ".claude" / "hooks").mkdir(parents=True)
    for name in audit.ORGANIZER_ALLOWLIST:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(b"changed")
    import json

    (tmp_path / ".claude" / "hooks" / "official_hashes.json").write_text(json.dumps(
        {name: "0" * 64 for name in audit.ORGANIZER_ALLOWLIST}), encoding="utf-8")
    monkeypatch.setattr(audit, "ROOT", tmp_path)
    with pytest.raises(SystemExit, match="differs from its recorded hash"):  # a changed file always stops the build
        audit.organizer_entries()


def test_traces_of_held_out_runs_or_with_held_out_text_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "ROOT", tmp_path)
    clean = tmp_path / "artifacts" / "runs" / "r1"
    clean.mkdir(parents=True)
    (clean / "01.json").write_text('{"prompt": "dev text"}', encoding="utf-8")
    assert set(audit.trace_entries(clean, ["# Held-out heading of a document"])) == {"traces/runs/r1/01.json"}
    (clean / "02.json").write_text('{"prompt": "# Held-out heading of a document"}', encoding="utf-8")
    held = tmp_path / "artifacts" / "eval" / "20261127-heldout-live" / "traces"
    held.mkdir(parents=True)
    (held / "01.json").write_text("{}", encoding="utf-8")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    for folder, message in ((clean, "carries the text of a held-out document"), (held, "held-out run"),
                            (outside, "under artifacts/")):
        try:
            audit.trace_entries(folder, ["# Held-out heading of a document"])
        except SystemExit as stop:
            assert message in str(stop), (folder, stop)
        else:
            raise AssertionError(f"{folder} must stop the build")


def test_the_spend_summary_holds_totals_without_request_identifiers(tmp_path):
    import json

    ledger = tmp_path / "ledger.jsonl"
    rows = [{"event": "reserve", "id": "a1b2c3d4e5", "run_id": "run-1", "model": "m", "reserved_usd": 0.5},
            {"event": "settle", "id": "a1b2c3d4e5", "outcome": "answer:end_turn", "charged_usd": 0.25,
             "usage": {"input_tokens": 1000, "output_tokens": 10}},
            {"event": "reserve", "id": "f6g7h8i9j0", "run_id": "run-1", "model": "m", "reserved_usd": 0.5}]
    ledger.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    text = audit.spend_summary(ledger).decode("utf-8")
    summary = json.loads(text)
    assert summary["charged_usd"] == 0.25 and summary["open_reservations"] == 1
    assert summary["by_run"]["run-1"] == {"requests": 1, "charged_usd": 0.25, "input_tokens": 1000, "output_tokens": 10}
    assert "a1b2c3d4e5" not in text and "f6g7h8i9j0" not in text
