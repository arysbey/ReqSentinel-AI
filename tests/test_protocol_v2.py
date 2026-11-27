"""Scoring protocol v2 (eval/protocol_v2.py, stage 5З): declared systems and documents, explicit denominators, no
comparison from one system, no "complete" claim with missing cells — on top of the frozen v1 matching, unchanged.

Only dev labels are scored here; the held-out labels are never loaded by these tests.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

from .test_eval import EVAL, _module, _perfect, _write, score

v2 = _module("protocol_v2")


def _manifest(folder: Path, systems, documents) -> None:
    manifest = {"documents": [], "stopped": None}
    if systems is not None:
        manifest["systems"] = systems
    if documents is not None:
        manifest["declared_documents"] = documents
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


@pytest.fixture(scope="module")
def p2p():
    return score.load_labels("dev", "p2p-limits")


def test_a_run_without_declared_systems_or_documents_is_refused(tmp_path, p2p):
    _write(tmp_path, "pipeline", "p2p-limits", _perfect(p2p))
    with pytest.raises(SystemExit, match="нет manifest.json"):
        v2.score_v2(tmp_path)
    _manifest(tmp_path, ["pipeline"], None)  # a 5Ж manifest: systems, but no document set
    with pytest.raises(SystemExit, match="declared_documents"):
        v2.score_v2(tmp_path)
    _manifest(tmp_path, None, ["dev/p2p-limits"])
    with pytest.raises(SystemExit, match="заявленные системы"):
        v2.score_v2(tmp_path)


def test_predictions_outside_the_declared_grid_or_twice_are_refused(tmp_path, p2p):
    _manifest(tmp_path, ["pipeline"], ["dev/p2p-limits"])
    _write(tmp_path, "pipeline", "p2p-limits", _perfect(p2p))
    _write(tmp_path, "baseline", "p2p-limits", [])
    with pytest.raises(SystemExit, match="незаявленной системы baseline"):
        v2.score_v2(tmp_path)
    (tmp_path / "baseline" / "dev__p2p-limits.prediction.json").unlink()
    _write(tmp_path, "pipeline", "fx-conversion", [])
    with pytest.raises(SystemExit, match="незаявленному документу dev/fx-conversion"):
        v2.score_v2(tmp_path)
    (tmp_path / "pipeline" / "dev__fx-conversion.prediction.json").unlink()
    copy = (tmp_path / "pipeline" / "dev__p2p-limits.prediction.json").read_text(encoding="utf-8")
    (tmp_path / "pipeline" / "again.prediction.json").write_text(copy, encoding="utf-8")
    with pytest.raises(SystemExit, match="два предсказания системы pipeline"):
        v2.score_v2(tmp_path)


def test_a_single_system_gives_its_own_metrics_never_a_comparison(tmp_path, p2p):
    """Before (v1): a requested system with no prediction was dropped and the other system's numbers formed the
    "paired set" (the strict xfail in test_eval.py). v2 reports the cell as MISSING and makes no comparison."""
    _manifest(tmp_path, ["pipeline", "baseline"], ["dev/p2p-limits"])
    _write(tmp_path, "pipeline", "p2p-limits", _perfect(p2p))
    result = v2.score_v2(tmp_path)
    assert result["grid"]["baseline"]["dev/p2p-limits"] == "MISSING"
    assert result["paired"] == [] and result["claim"] == "none" and result["comparison"] is False
    assert result["summary"] == {} and result["bootstrap"] == []
    _manifest(tmp_path, ["pipeline"], ["dev/p2p-limits"])
    alone = v2.score_v2(tmp_path)
    assert alone["claim"] == "single-system" and alone["comparison"] is False and alone["bootstrap"] == []
    assert alone["summary"]["pipeline"]["dev"]["strict"]["tp"] == 5
    assert "это не сравнение систем" in v2.render(alone, tmp_path)


def test_a_missing_document_makes_the_result_partial_with_explicit_denominators(tmp_path, p2p):
    _manifest(tmp_path, ["pipeline", "baseline"], ["dev/p2p-limits", "dev/fx-conversion", "dev/loan-application"])
    _write(tmp_path, "pipeline", "p2p-limits", _perfect(p2p))
    _write(tmp_path, "baseline", "p2p-limits", [])
    _write(tmp_path, "pipeline", "fx-conversion", [])  # baseline never ran it; loan-application never started
    result = v2.score_v2(tmp_path)
    assert result["claim"] == "partial" and result["complete"] is False and result["comparison"] is True
    assert result["denominators"] == {"declared": 3, "paired": 1, "excluded": 2, "cells": 6, "cells_completed": 3}
    assert {item["document"]: item["reasons"] for item in result["excluded"]} == {
        "dev/fx-conversion": ["baseline: MISSING"], "dev/loan-application": ["pipeline: MISSING", "baseline: MISSING"]}
    text = v2.render(result, tmp_path)
    assert "полным бенчмарком это не является" in text and "на 1 из 3 документов" in text


def test_a_complete_grid_is_complete_and_the_matching_is_the_frozen_one(tmp_path, p2p):
    _manifest(tmp_path, ["pipeline", "baseline"], ["dev/p2p-limits"])
    _write(tmp_path, "pipeline", "p2p-limits", _perfect(p2p))
    _write(tmp_path, "baseline", "p2p-limits", [])
    result = v2.score_v2(tmp_path)
    assert result["claim"] == "complete" and result["comparison"] is True and result["blind"] is False  # dev split
    v1 = score.score_run(tmp_path)
    assert result["summary"] == v1["summary"]  # same matching, same totals as the frozen scorer on a full grid
    assert result["matching_sha256"] == hashlib.sha256((EVAL / "score.py").read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def test_potentially_exposed_held_out_documents_are_named_and_never_blind():
    exposed = v2.exposed_documents()
    assert set(exposed) == {f"heldout/{path.stem}" for path in (EVAL / "heldout").glob("*.md")}
    assert all(reason for reason in exposed.values())


def test_the_summary_accepts_only_a_v2_score_for_a_comparison(tmp_path, p2p, monkeypatch):
    sys.path.insert(0, str(EVAL))
    export = _module("export_summary")
    _manifest(tmp_path, ["pipeline", "baseline"], ["dev/p2p-limits"])
    _write(tmp_path, "pipeline", "p2p-limits", _perfect(p2p))
    _write(tmp_path, "baseline", "p2p-limits", [])
    v1 = score.score_run(tmp_path)
    (tmp_path / "score.json").write_text(json.dumps(v1), encoding="utf-8")
    entry = export._run(tmp_path)
    assert entry["paired_valid"] is False and entry["protocol"].startswith("v1")
    (tmp_path / "score_v2.json").write_text(json.dumps(v2.score_v2(tmp_path)), encoding="utf-8")
    entry = export._run(tmp_path)
    assert entry["paired_valid"] is True and entry["protocol"] == v2.PROTOCOL and entry["claim"] == "complete"
    assert entry["paired_documents"] == {"dev": 1}


def test_the_v2_protocol_files_match_their_recorded_hashes():
    recorded = {line.split("  ", 1)[1]: line.split("  ", 1)[0]
                for line in (EVAL / "protocol_v2.sha256").read_text(encoding="utf-8").splitlines() if line.strip()}
    assert set(recorded) == {"protocol_v2.py", "score.py", "check_labels.py"}
    for name, digest in recorded.items():
        assert hashlib.sha256((EVAL / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest() == digest, name
