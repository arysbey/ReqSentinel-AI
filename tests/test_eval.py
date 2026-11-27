"""Evaluation tooling: label isolation, the frozen matching protocol, the baseline and the offline runner.

Only the dev split is used to build examples here; held-out documents are read solely by the leakage guard.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from reqsentinel.llm.mock import MockProvider
from reqsentinel.models import Verification
from reqsentinel.pipeline.baseline import run_baseline

from .conftest import FIXTURES
from .test_milestone2 import _settings, scripted

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "eval"


def _module(name: str):
    spec = importlib.util.spec_from_file_location(f"eval_{name}", EVAL / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


score = _module("score")


# --------------------------------------------------------------------------- isolation of the answer key


def test_application_code_never_reads_labels_or_contains_their_text():
    sources = {path: path.read_text(encoding="utf-8") for path in (ROOT / "src").rglob("*.py")}
    paths = [path for path, text in sources.items()
             if any(marker in text.replace("\\", "/") for marker in ("eval/labels", '"eval"', "heldout"))]
    assert paths == []  # no application module refers to the evaluation folder
    snippets = []
    for path in (EVAL / "labels").rglob("*.json"):
        label = json.loads(path.read_text(encoding="utf-8"))
        snippets += [item["summary"] for item in [*label["defects"], *label["traps"]]]
        snippets += [location["quote"] for item in [*label["defects"], *label["traps"]] for location in item["locations"]
                     if len(location["quote"]) >= 25]
    leaked = [snippet for snippet in snippets if any(snippet in text for text in sources.values())]
    assert leaked == []  # no label summary or labelled quote is embedded in prompts, rules or report templates


def test_runner_does_not_read_labels():
    code = (EVAL / "run_eval.py").read_text(encoding="utf-8").split('"""', 2)[2]  # without the module docstring
    assert code.count('"labels"') == code.count('"heldout.sha256"') == 1  # only the freeze hashes go into the manifest
    assert "load_labels" not in code and "import score" not in code and "from score" not in code


def test_heldout_set_matches_its_freeze():
    assert score.verify_freeze() == []


def test_freeze_covers_the_scoring_code():
    frozen = {line.split("  ", 1)[1] for line in (EVAL / "labels" / "heldout.sha256").read_text(encoding="utf-8").splitlines() if line}
    assert {"score.py", "check_labels.py"} <= frozen  # the matching protocol cannot change silently after the freeze


# --------------------------------------------------------------------------- matching protocol (dev label p2p-limits)


@pytest.fixture(scope="module")
def p2p():
    return score.load_labels("dev", "p2p-limits")


def _prediction(pid: str, type_: str, lines: list[tuple[int, int]], category: str = "defect", severity: str = "major") -> dict:
    return {"id": pid, "category": category, "type": type_, "severity": severity, "lines": [list(pair) for pair in lines]}


def _perfect(label) -> list[dict]:
    return [_prediction(f"P{index}", defect["types"][0], [location["lines"] for location in defect["locations"]])
            for index, defect in enumerate(label["defects"]) if not defect["optional"]]


def test_predictions_at_every_labelled_place_score_perfectly(p2p):
    result = score.score_document(p2p, {"predictions": _perfect(p2p)}, "strict")
    assert (result["tp"], result["fp"], result["fn"]) == (5, 0, 0)


def test_matching_is_one_to_one_and_needs_both_places_of_a_conflict(p2p):
    perfect = _perfect(p2p)
    duplicate = dict(perfect[0], id="DUP")
    one_place = _prediction("HALF", "contradiction", [p2p["defects"][1]["locations"][0]["lines"]])
    result = score.score_document(p2p, {"predictions": [perfect[0], duplicate, one_place]}, "strict")
    assert result["tp"] == 1 and "DUP" in result["false_positives"] and "HALF" in result["false_positives"]
    assert "D2" in result["missed"]


def test_wrong_family_and_trap_hits_are_false_positives(p2p):
    vague_at_conflict = _prediction("FAM", "ambiguity", [location["lines"] for location in p2p["defects"][0]["locations"]])
    trap = _prediction("TRAP", "inconsistency", [p2p["traps"][0]["locations"][0]["lines"]])
    result = score.score_document(p2p, {"predictions": [vague_at_conflict, trap]}, "strict")
    assert result["tp"] == 0 and result["fp"] == 2 and result["trap_hits"] == 1


def test_questions_count_only_in_lenient_mode_and_recommendations_never(p2p):
    defect = p2p["defects"][3]  # D4, a missing-information defect
    question = _prediction("Q", defect["types"][0], [defect["locations"][0]["lines"]], category="question")
    advice = _prediction("R", "other", [p2p["traps"][1]["locations"][0]["lines"]], category="recommendation")
    strict = score.score_document(p2p, {"predictions": [question, advice]}, "strict")
    lenient = score.score_document(p2p, {"predictions": [question, advice]}, "lenient")
    assert (strict["tp"], strict["fp"]) == (0, 0) and (lenient["tp"], lenient["fp"]) == (1, 0)


def test_clean_document_contributes_only_false_positives():
    clean = score.load_labels("dev", "library-loans-en")
    anywhere = _prediction("X", "ambiguity", [clean["traps"][0]["locations"][0]["lines"]])
    result = score.score_document(clean, {"predictions": [anywhere]}, "strict")
    assert (result["tp"], result["fn"], result["fp"], result["trap_hits"]) == (0, 0, 1, 1)


def test_a_citation_of_the_whole_document_matches_nothing(p2p):
    conflict = p2p["defects"][0]
    last = max(end for _, end in score.labelled_places(p2p))
    shotgun = _prediction("WIDE", conflict["types"][0], [(1, last)])
    for mode in ("strict", "lenient"):
        result = score.score_document(p2p, {"predictions": [shotgun]}, mode)
        assert result["tp"] == 0 and result["tp_by_location"] == 0 and result["false_positives"] == ["WIDE"]


def test_false_positives_are_split_into_duplicates_and_others(p2p):
    perfect = _perfect(p2p)
    duplicate = dict(perfect[0], id="DUP")
    elsewhere = _prediction("OTHER", "ambiguity", [p2p["traps"][0]["locations"][0]["lines"]])
    result = score.score_document(p2p, {"predictions": [*perfect, duplicate, elsewhere]}, "strict")
    assert (result["tp"], result["fp"], result["fp_duplicates"], result["fp_other"]) == (5, 2, 1, 1)
    assert result["duplicates"] == ["DUP"]


def test_location_only_diagnostic_ignores_the_type(p2p):
    conflict = p2p["defects"][0]
    wrong_family = _prediction("FAM", "ambiguity", [location["lines"] for location in conflict["locations"]])
    result = score.score_document(p2p, {"predictions": [wrong_family]}, "strict")
    assert (result["tp"], result["tp_by_location"]) == (0, 1)


# --------------------------------------------------------------------------- run-level scoring


def _write(folder: Path, system: str, name: str, predictions: list[dict], status: str = "COMPLETED") -> None:
    (folder / system).mkdir(parents=True, exist_ok=True)
    prediction = {"system": system, "split": "dev", "name": name, "status": status, "mode": "MOCK", "model": "m",
                  "predictions": predictions, "candidates_total": len(predictions), "anchored_total": len(predictions),
                  "readiness": None, "attempts": 1, "failed_attempts": 0, "tokens": None, "usage_complete": False,
                  "duration_s": 0.1}
    (folder / system / f"dev__{name}.prediction.json").write_text(json.dumps(prediction), encoding="utf-8")


def test_systems_are_compared_only_on_documents_all_of_them_completed(tmp_path, p2p):
    _write(tmp_path, "pipeline", "p2p-limits", _perfect(p2p))
    _write(tmp_path, "pipeline", "fx-conversion", [])
    _write(tmp_path, "baseline", "p2p-limits", [])
    _write(tmp_path, "baseline", "loan-application", [], status="INCOMPLETE")
    result = score.score_run(tmp_path)
    assert result["paired"]["dev"] == ["dev/p2p-limits"]
    assert result["summary"]["pipeline"]["dev"]["documents"] == result["summary"]["baseline"]["dev"]["documents"] == 1
    assert result["summary"]["pipeline"]["dev"]["strict"]["tp"] == 5
    assert {item["document"] for item in result["excluded"]} == {"dev/fx-conversion", "dev/loan-application"}
    assert "Исключены из сводки" in score.render(result, tmp_path)


def _manifest(folder: Path, systems: list[str] | None) -> None:
    manifest = {"documents": [], "stopped": None, **({"systems": systems} if systems is not None else {})}
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_a_requested_system_without_any_prediction_refuses_the_paired_score(tmp_path, p2p):
    """Stage 5Ж: the manifest requests pipeline and baseline, but only pipeline results exist."""
    paired = _module("paired")
    _manifest(tmp_path, ["pipeline", "baseline"])
    _write(tmp_path, "pipeline", "p2p-limits", _perfect(p2p))
    with pytest.raises(SystemExit, match="заявленная система baseline не оставила ни одного предсказания"):
        paired.score_paired(tmp_path)
    assert not (tmp_path / "score.json").exists()
    _manifest(tmp_path, None)  # a manifest written before stage 5Ж cannot establish what was requested
    with pytest.raises(SystemExit, match="не записывает заявленные системы"):
        paired.score_paired(tmp_path)
    _manifest(tmp_path, ["pipeline", "baseline"])
    _write(tmp_path, "baseline", "p2p-limits", [])
    assert paired.score_paired(tmp_path)["paired"]["dev"] == ["dev/p2p-limits"]  # both present: delegated unchanged


@pytest.mark.xfail(strict=True, reason=(
    "Known defect of the frozen eval/score.py (stage 5Ж): systems are taken from the predictions present, so a requested "
    "system with no prediction is silently dropped from the paired set. score.py is not changed after the held-out "
    "exposure without a recorded re-freeze approved by the user; eval/paired.py refuses such a score instead."))
def test_the_frozen_scorer_alone_does_not_treat_a_single_system_as_a_paired_set(tmp_path, p2p):
    _manifest(tmp_path, ["pipeline", "baseline"])
    _write(tmp_path, "pipeline", "p2p-limits", _perfect(p2p))
    result = score.score_run(tmp_path)
    assert result["paired"]["dev"] == []


def test_two_predictions_for_one_system_and_document_stop_the_scoring(tmp_path, p2p):
    _write(tmp_path, "pipeline", "p2p-limits", [])
    copy = json.loads((tmp_path / "pipeline" / "dev__p2p-limits.prediction.json").read_text(encoding="utf-8"))
    (tmp_path / "pipeline" / "again.prediction.json").write_text(json.dumps(copy), encoding="utf-8")
    with pytest.raises(SystemExit, match="duplicate prediction"):
        score.score_run(tmp_path)


def test_paired_bootstrap_is_deterministic_and_needs_two_documents():
    def counts(tp, fp, fn):
        return {"lenient": {"tp": tp, "fp": fp, "fn": fn}}

    documents = {f"d{index}": {"pipeline": counts(2, 0, index % 2), "baseline": counts(1, 1, 1)} for index in range(5)}
    first = score.paired_bootstrap(documents, "pipeline", "baseline", "lenient")
    assert first == score.paired_bootstrap(documents, "pipeline", "baseline", "lenient")
    assert first["ci95"][0] <= first["f1_difference"] <= first["ci95"][1] and first["seed"] == score.BOOTSTRAP_SEED
    assert score.paired_bootstrap({"d0": documents["d0"]}, "pipeline", "baseline", "lenient") is None


# --------------------------------------------------------------------------- baseline and runner (offline)


def test_baseline_citations_are_anchor_verified_like_the_pipeline():
    def handler(stage, system, prompt):
        assert stage == "baseline"
        return {"requirements_found": 7, "findings": [
            {"scope": "set", "criterion": "set_consistent", "type": "contradiction", "severity": "critical",
             "title": "Лимит задан и отменён", "explanation": "FR-3 вводит лимит, FR-4 его отменяет.",
             "evidence": [{"block_id": "B008", "quote": "Максимальный кэшбэк за календарный месяц"},
                          {"block_id": "B009", "quote": "Кэшбэк за месяц не ограничен"}], "confidence": 0.9},
            {"scope": "requirement", "criterion": "correct", "type": "incorrect", "severity": "major",
             "title": "Выдуманная цитата", "explanation": "Этого текста в документе нет.",
             "evidence": [{"block_id": "B006", "quote": "кэшбэк составляет 15 % от суммы"}], "confidence": 0.9},
            {"scope": "set", "criterion": "set_consistent", "type": "contradiction", "severity": "major",
             "title": "Противоречие с одним местом", "explanation": "Указано только одно место документа.",
             "evidence": [{"block_id": "B006", "quote": "1 % от суммы каждой покупки"}], "confidence": 0.9},
        ]}

    result = run_baseline(FIXTURES / "loyalty_cashback.md", _settings(), MockProvider(handler))
    assert [finding.title for finding in result.findings] == ["Лимит задан и отменён"]
    assert all(finding.verification is Verification.REJECTED for finding in result.rejected) and len(result.rejected) == 2
    assert result.attempts == 1 and result.requirements_found == 7


def test_offline_runner_writes_predictions_that_the_scorer_reads(tmp_path):
    from reqsentinel.ingest import load_document

    run_eval = _module("run_eval")
    document = load_document(EVAL / "dev" / "p2p-limits.md")

    def make_provider(system, split, name):
        if system == "pipeline":
            return MockProvider(scripted(document))
        return MockProvider(lambda *_: {"requirements_found": 0, "findings": []})

    manifest = run_eval.evaluate([("dev", "p2p-limits")], ["pipeline", "baseline"], make_provider, _settings(), tmp_path,
                                 progress=lambda *_: None)
    assert [entry["system"] for entry in manifest["documents"]] == ["pipeline", "baseline"]
    prediction = json.loads((tmp_path / "pipeline" / "dev__p2p-limits.prediction.json").read_text(encoding="utf-8"))
    assert prediction["mode"] == "MOCK" and prediction["requirement_lines"]
    result = score.score_run(tmp_path)
    row = result["summary"]["pipeline"]["dev"]
    assert row["strict"]["fn"] == 5 and row["extraction_coverage"] is not None
    assert "# Оценка" in score.render(result, tmp_path)


def test_runner_stops_at_the_total_request_cap(tmp_path):
    run_eval = _module("run_eval")
    manifest = run_eval.evaluate([("dev", "p2p-limits"), ("dev", "fx-conversion")], ["baseline"],
                                 lambda *_: MockProvider(lambda *_: {"requirements_found": 0, "findings": []}), _settings(),
                                 tmp_path, max_total_requests=1, progress=lambda *_: None)
    assert len(manifest["documents"]) == 1 and "лимит" in manifest["stopped"]
    assert json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))["stopped"] == manifest["stopped"]


def test_runner_does_not_start_a_document_that_all_systems_cannot_finish(tmp_path):
    run_eval = _module("run_eval")
    manifest = run_eval.evaluate([("dev", "p2p-limits")], ["pipeline", "baseline"],
                                 lambda *_: MockProvider(lambda *_: {"requirements_found": 0, "findings": []}), _settings(),
                                 tmp_path, max_total_requests=5, progress=lambda *_: None)
    assert manifest["documents"] == [] and "не начат" in manifest["stopped"]  # default estimate 9 + 1 does not fit into 5


def test_a_crashing_run_is_recorded_and_the_manifest_is_still_written(tmp_path, monkeypatch):
    run_eval = _module("run_eval")

    def explode(*_, **__):
        raise RuntimeError("engine fell over")

    monkeypatch.setattr(run_eval, "run_baseline", explode)
    manifest = run_eval.evaluate([("dev", "p2p-limits"), ("dev", "fx-conversion")], ["baseline"],
                                 lambda *_: MockProvider(lambda *_: {}), _settings(), tmp_path, progress=lambda *_: None)
    assert [entry["status"] for entry in manifest["documents"]] == ["FAILED"] and "сбой" in manifest["stopped"]
    prediction = json.loads((tmp_path / "baseline" / "dev__p2p-limits.prediction.json").read_text(encoding="utf-8"))
    assert prediction["status"] == "FAILED" and prediction["predictions"] == []
    assert json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))["documents"][0]["status"] == "FAILED"


def test_an_incomplete_run_ends_the_evaluation(tmp_path):
    run_eval = _module("run_eval")

    def explode(*_):
        raise RuntimeError("provider fell over")

    manifest = run_eval.evaluate([("dev", "p2p-limits"), ("dev", "fx-conversion")], ["baseline"],
                                 lambda *_: MockProvider(explode), _settings(), tmp_path, progress=lambda *_: None)
    assert [entry["status"] for entry in manifest["documents"]] == ["INCOMPLETE"] and "не завершён" in manifest["stopped"]
