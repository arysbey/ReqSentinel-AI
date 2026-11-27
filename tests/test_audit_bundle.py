"""Stage 5Ж: review and audit archives never carry the held-out set, credentials or the user's home path.

Root cause covered here: bundles before 5Ж packed `eval/heldout/` and `eval/labels/heldout/` (`eval/EXPOSURE.md`, item 5).
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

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
