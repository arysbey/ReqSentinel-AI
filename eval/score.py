"""Score saved predictions against the frozen labels (stdlib only; the application never imports this file).

Usage (from the project root):
    .venv/Scripts/python -I eval/score.py artifacts/eval/<run>        # writes score.json and score.md there

Matching protocol (fixed before any live evaluation run; this file is part of the held-out freeze, see eval/README.md):
* A prediction is one PUBLISHED item of the system, with its category, finding type and the source lines of its
  verified citations. Unverified claims have no location and are counted only in the anchor rate.
* A prediction matches a labelled defect when (a) its type belongs to the label's family or is listed in the
  label's `types`, (b) its citation lines overlap at least `min_locations` distinct label locations (both places
  of a conflict when the label requires two), and (c) width guard: it overlaps at most len(label locations) + 1
  distinct labelled places of the document (defect and trap locations), so a citation of a whole section cannot
  match whatever lies inside it.
* Matching is one-to-one (maximum bipartite matching): two predictions of the same defect give one TP and one FP;
  one prediction cannot satisfy two labels.
* Required labels are matched first. Remaining predictions may then be absorbed by `optional` labels — neither
  rewarded nor penalised. Any remaining prediction is a false positive. A false positive that would have matched
  an already matched label is a duplicate; the others are reported separately. A false positive overlapping a trap
  location is also counted as "FP on a trap line".
* lenient (headline): predictions `defect`+`question` against labels `defect`+`question`.
  strict: predictions `defect` against labels `defect` (labels of category `question` absorb like optional ones).
* Recommendations are never positives and never false positives; they are counted separately.
* Clean documents (`clean: true`) contribute only false positives; precision is micro-averaged over documents.
* Systems are compared only on the paired set: documents that every scored system completed. Unpaired or
  incomplete runs are listed and excluded from the summary. Two predictions for the same (system, document) stop
  the scoring.
* Diagnostics (not part of the headline): recall by location only (type ignored), mean cited lines per
  prediction, share of true positives at or above `severity_at_least`, and a paired bootstrap over documents
  (fixed seed) of the F1 difference between two systems.
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

EVAL = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL))
from check_labels import FAMILIES, collapse, content_digest, norm  # noqa: E402

TYPE_FAMILY = {kind: family for family, kinds in FAMILIES.items() for kind in kinds}
SEVERITY_RANK = {"info": 0, "minor": 1, "major": 2, "critical": 3}
MODES = ("lenient", "strict")
BOOTSTRAP_RESAMPLES = 2000
BOOTSTRAP_SEED = 20261125


def verify_freeze() -> list[str]:
    """Held-out documents, labels and the scoring code must be byte-identical to the frozen hashes."""
    problems = []
    for line in (EVAL / "labels" / "heldout.sha256").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, name = line.split("  ", 1)
        path = EVAL / name
        if not path.exists() or content_digest(path) != digest:
            problems.append(f"{name} differs from the frozen hash")
    return problems


def quote_lines(document_text: str, quote: str) -> tuple[int, int]:
    text, line_map = collapse(document_text)
    needle = norm(quote)
    start = text.find(needle)
    if start < 0:
        raise ValueError(f"label quote not found in the document: {needle[:60]!r}")
    return line_map[start], line_map[start + len(needle) - 1]


def _overlaps(lines: list[list[int]], target: tuple[int, int]) -> bool:
    return any(start <= target[1] and target[0] <= end for start, end in lines)


def _compatible(prediction: dict, label: dict) -> bool:
    return prediction["type"] in label["types"] or TYPE_FAMILY.get(prediction["type"]) == label["family"]


def labelled_places(label: dict) -> list[tuple[int, int]]:
    """Distinct line ranges of every labelled defect and trap location of one document."""
    places = {tuple(location["lines"]) for item in [*label["defects"], *label["traps"]] for location in item["locations"]}
    return sorted(places)


def _located(prediction: dict, label: dict, places: list[tuple[int, int]]) -> bool:
    hits = sum(_overlaps(prediction["lines"], location["lines"]) for location in label["locations"])
    if hits < min(label["min_locations"], len(label["locations"])):
        return False
    return sum(_overlaps(prediction["lines"], place) for place in places) <= len(label["locations"]) + 1


def _matching(predictions: list[dict], labels: list[dict], places: list[tuple[int, int]], typed: bool = True) -> dict[int, int]:
    """Maximum bipartite matching (Kuhn's algorithm): label index -> prediction index."""
    edges = {index: [p for p, prediction in enumerate(predictions)
                     if (not typed or _compatible(prediction, label)) and _located(prediction, label, places)]
             for index, label in enumerate(labels)}
    owner: dict[int, int] = {}

    def augment(label_index: int, seen: set[int]) -> bool:
        for prediction_index in edges[label_index]:
            if prediction_index in seen:
                continue
            seen.add(prediction_index)
            if prediction_index not in owner or augment(owner[prediction_index], seen):
                owner[prediction_index] = label_index
                return True
        return False

    for label_index in edges:
        augment(label_index, set())
    return {label_index: prediction_index for prediction_index, label_index in owner.items()}


def load_labels(split: str, name: str) -> dict:
    label = json.loads((EVAL / "labels" / split / f"{name}.json").read_text(encoding="utf-8"))
    text = (EVAL / split / f"{name}.md").read_text(encoding="utf-8")
    for item in [*label["defects"], *label["traps"]]:
        for location in item["locations"]:
            location["lines"] = quote_lines(text, location["quote"])
    for requirement in label["requirements"]:
        requirement["lines"] = quote_lines(text, requirement["quote"])
    return label


def _cited_lines(prediction: dict) -> int:
    return sum(end - start + 1 for start, end in prediction["lines"])


def score_document(label: dict, result: dict, mode: str) -> dict:
    categories = {"strict": {"defect"}, "lenient": {"defect", "question"}}[mode]
    places = labelled_places(label)
    predictions = [item for item in result["predictions"] if item["category"] in categories]
    required = [item for item in label["defects"] if not item["optional"] and item["category"] in categories]
    absorbing = [item for item in label["defects"] if item not in required]
    matched = _matching(predictions, required, places)
    used = set(matched.values())
    rest = [index for index in range(len(predictions)) if index not in used]
    absorbed_map = _matching([predictions[index] for index in rest], absorbing, places)
    absorbed = {rest[index] for index in absorbed_map.values()}
    false_positive = [index for index in rest if index not in absorbed]
    duplicates = [index for index in false_positive
                  if any(_compatible(predictions[index], item) and _located(predictions[index], item, places)
                         for item in [*required, *absorbing])]
    traps = [index for index in false_positive
             if any(_overlaps(predictions[index]["lines"], location["lines"]) for trap in label["traps"] for location in trap["locations"])]
    severity_ok = sum(SEVERITY_RANK.get(predictions[p]["severity"], 0) >= SEVERITY_RANK[required[label_index]["severity_at_least"]]
                      for label_index, p in matched.items())
    by_location = _matching(predictions, required, places, typed=False)
    return {
        "tp": len(matched), "fp": len(false_positive), "fn": len(required) - len(matched), "absorbed": len(absorbed),
        "fp_duplicates": len(duplicates), "fp_other": len(false_positive) - len(duplicates),
        "trap_hits": len(traps), "severity_ok": severity_ok, "tp_by_location": len(by_location),
        "predictions": len(predictions), "cited_lines": sum(_cited_lines(item) for item in predictions),
        "matched": {required[label_index]["id"]: predictions[p]["id"] for label_index, p in matched.items()},
        "missed": [item["id"] for index, item in enumerate(required) if index not in matched],
        "false_positives": [predictions[index]["id"] for index in false_positive],
        "duplicates": [predictions[index]["id"] for index in duplicates],
    }


def _ratio(numerator: float, denominator: float) -> float | None:
    return round(numerator / denominator, 3) if denominator else None


def _f1(precision, recall):
    return round(2 * precision * recall / (precision + recall), 3) if precision and recall else (0.0 if precision is not None and recall is not None else None)


def _micro_f1(tp: int, fp: int, fn: int) -> float | None:
    if tp + fp == 0 or tp + fn == 0:
        return None
    return 2 * tp / (2 * tp + fp + fn)


def extraction_coverage(label: dict, result: dict) -> tuple[int, int] | None:
    spans = result.get("requirement_lines")
    if spans is None:
        return None
    covered = sum(_overlaps(spans, requirement["lines"]) for requirement in label["requirements"])
    return covered, len(label["requirements"])


def _entry(result: dict, label: dict) -> dict:
    entry = {"document": f"{result['split']}/{result['name']}", "clean": label["clean"], "status": result["status"],
             "readiness": result.get("readiness"), "mode": result["mode"], "model": result["model"],
             "fallback_events": result.get("fallback_events", []), "error": result.get("error")}
    for mode in MODES:
        entry[mode] = score_document(label, result, mode)
    entry["recommendations"] = sum(item["category"] == "recommendation" for item in result["predictions"])
    entry["candidates_total"] = result["candidates_total"]
    entry["anchored_total"] = result["anchored_total"]
    entry["semantic"] = result.get("semantic", {})
    entry["coverage"] = extraction_coverage(label, result)
    entry["requirements_found"] = result.get("requirements_found")
    entry["requirements_labelled"] = len(label["requirements"])
    for key in ("attempts", "failed_attempts", "tokens", "usage_complete", "duration_s"):
        entry[key] = result.get(key)
    return entry


def _summary_row(entries: list[dict]) -> dict:
    row: dict = {"documents": len(entries), "fallback_runs": sum(bool(entry["fallback_events"]) for entry in entries)}
    for mode in MODES:
        total = {key: sum(entry[mode][key] for entry in entries)
                 for key in ("tp", "fp", "fn", "fp_duplicates", "fp_other", "trap_hits", "severity_ok", "tp_by_location",
                             "predictions", "cited_lines")}
        precision, recall = _ratio(total["tp"], total["tp"] + total["fp"]), _ratio(total["tp"], total["tp"] + total["fn"])
        row[mode] = {**total, "precision": precision, "recall": recall, "f1": _f1(precision, recall),
                     "precision_without_duplicates": _ratio(total["tp"], total["tp"] + total["fp_other"]),
                     "recall_by_location": _ratio(total["tp_by_location"], total["tp"] + total["fn"]),
                     "mean_cited_lines": _ratio(total["cited_lines"], total["predictions"]),
                     "clean_doc_fp": sum(entry[mode]["fp"] for entry in entries if entry["clean"])}
    row["anchor_rate"] = _ratio(sum(entry["anchored_total"] for entry in entries), sum(entry["candidates_total"] for entry in entries))
    covered = [entry["coverage"] for entry in entries if entry["coverage"]]
    row["extraction_coverage"] = _ratio(sum(c for c, _ in covered), sum(t for _, t in covered)) if covered else None
    verdicts: dict[str, int] = {}
    for entry in entries:
        for verdict, count in entry["semantic"].items():
            verdicts[verdict] = verdicts.get(verdict, 0) + count
    row["semantic_verdicts"] = verdicts
    row["recommendations"] = sum(entry["recommendations"] for entry in entries)
    for key in ("attempts", "failed_attempts", "tokens", "duration_s"):
        values = [entry[key] for entry in entries if entry[key] is not None]
        row[key] = round(sum(values), 1) if values else None
    row["usage_complete"] = all(entry["usage_complete"] for entry in entries)
    return row


def paired_bootstrap(per_document: dict[str, dict[str, dict]], first: str, second: str, mode: str,
                     resamples: int = BOOTSTRAP_RESAMPLES, seed: int = BOOTSTRAP_SEED) -> dict | None:
    """Resample documents with replacement; F1(first) - F1(second) on the same resampled documents."""
    documents = sorted(per_document)
    if len(documents) < 2:
        return None

    def f1(system: str, sample: list[str]) -> float | None:
        return _micro_f1(*(sum(per_document[document][system][mode][key] for document in sample) for key in ("tp", "fp", "fn")))

    observed_first, observed_second = f1(first, documents), f1(second, documents)
    rng = random.Random(seed)
    differences = []
    for _ in range(resamples):
        sample = [rng.choice(documents) for _ in documents]
        a, b = f1(first, sample), f1(second, sample)
        if a is not None and b is not None:
            differences.append(a - b)
    if not differences or observed_first is None or observed_second is None:
        return None
    differences.sort()
    low = differences[int(0.025 * len(differences))]
    high = differences[min(len(differences) - 1, int(0.975 * len(differences)))]
    return {"systems": [first, second], "mode": mode, "documents": len(documents), "seed": seed, "resamples": resamples,
            "resamples_used": len(differences), "f1_difference": round(observed_first - observed_second, 3),
            "ci95": [round(low, 3), round(high, 3)]}


def score_run(folder: Path) -> dict:
    results = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(folder.glob("*/*.prediction.json"))]
    if not results:
        raise SystemExit(f"no predictions in {folder}")
    seen: set[tuple[str, str, str]] = set()
    for result in results:
        key = (result["system"], result["split"], result["name"])
        if key in seen:
            raise SystemExit(f"duplicate prediction for {key[0]} {key[1]}/{key[2]}: one run per system and document")
        seen.add(key)
    if any(result["split"] == "heldout" for result in results):
        problems = verify_freeze()
        if problems:
            raise SystemExit("held-out set is not the frozen one: " + "; ".join(problems))

    table: dict = {}
    for result in results:
        entry = _entry(result, load_labels(result["split"], result["name"]))
        table.setdefault(result["system"], {}).setdefault(result["split"], []).append(entry)

    systems = sorted(table)
    splits = sorted({split for system in systems for split in table[system]})
    summary: dict = {}
    paired: dict = {}
    excluded: list[dict] = []
    bootstrap: list[dict] = []
    for split in splits:
        by_document: dict[str, dict[str, dict]] = {}
        for system in systems:
            for entry in table[system].get(split, []):
                by_document.setdefault(entry["document"], {})[system] = entry
        complete = {document: runs for document, runs in by_document.items()
                    if set(runs) == set(systems) and all(run["status"] == "COMPLETED" for run in runs.values())}
        for document, runs in sorted(by_document.items()):
            if document in complete:
                continue
            reasons = [f"{system}: нет прогона" for system in systems if system not in runs]
            reasons += [f"{system}: {run['status']}" for system, run in runs.items() if run["status"] != "COMPLETED"]
            excluded.append({"document": document, "reasons": reasons})
        paired[split] = sorted(complete)
        for system in systems:
            entries = [complete[document][system] for document in sorted(complete)]
            if entries:
                summary.setdefault(system, {})[split] = _summary_row(entries)
        if "pipeline" in systems and "baseline" in systems:
            for mode in MODES:
                interval = paired_bootstrap(complete, "pipeline", "baseline", mode)
                if interval:
                    bootstrap.append({"split": split, **interval})
    return {"documents": table, "summary": summary, "paired": paired, "excluded": excluded, "bootstrap": bootstrap}


def _fmt(value) -> str:
    return "—" if value is None else f"{value:.2f}" if isinstance(value, float) else str(value)


def render(score: dict, folder: Path) -> str:
    lines = [f"# Оценка: {folder.name}", "",
             "Сопоставление по протоколу `eval/score.py` (один к одному, тип по семейству, места по строкам, защита от "
             "широких цитат). Числа вычислены скриптом из сохранённых предсказаний; вручную не правились. Сравнение "
             "систем — только на парном наборе документов, которые завершили все системы.", ""]
    for split, documents in score["paired"].items():
        lines.append(f"Парный набор ({split}): {len(documents)} — {', '.join(documents) or 'нет'}.")
    if score["excluded"]:
        lines += ["", "Исключены из сводки:"]
        lines += [f"- {item['document']}: {'; '.join(item['reasons'])}" for item in score["excluded"]]
    lines.append("")
    titles = {"lenient": "Основная метрика — мягкий учёт (дефекты и вопросы владельцу)", "strict": "Строгий учёт (только дефекты)"}
    for mode in MODES:
        lines += [f"## {titles[mode]}", "",
                  "| Система | Выборка | Док. | TP | FP (дубли / прочие) | FN | Precision | Precision без дублей | Recall | F1 "
                  "| FP на строке ловушки | FP на чистых | Recall по местам (без типа) | Строк в цитатах (сред.) |",
                  "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |"]
        for system, splits in score["summary"].items():
            for split, row in splits.items():
                m = row[mode]
                lines.append(f"| {system} | {split} | {row['documents']} | {m['tp']} | {m['fp']} ({m['fp_duplicates']} / {m['fp_other']}) "
                             f"| {m['fn']} | {_fmt(m['precision'])} | {_fmt(m['precision_without_duplicates'])} | {_fmt(m['recall'])} "
                             f"| {_fmt(m['f1'])} | {m['trap_hits']} | {m['clean_doc_fp']} | {_fmt(m['recall_by_location'])} "
                             f"| {_fmt(m['mean_cited_lines'])} |")
        lines.append("")
    if score["bootstrap"]:
        lines += ["## Парный бутстреп по документам", "",
                  "| Выборка | Учёт | Док. | F1 конвейер − F1 базовый | 95 % интервал | Выборок (использовано) |",
                  "| :--- | :--- | :---: | :---: | :---: | :---: |"]
        for item in score["bootstrap"]:
            lines.append(f"| {item['split']} | {item['mode']} | {item['documents']} | {item['f1_difference']:+.3f} "
                         f"| [{item['ci95'][0]:+.3f}; {item['ci95'][1]:+.3f}] | {item['resamples']} ({item['resamples_used']}) |")
        lines += ["", f"Зерно {BOOTSTRAP_SEED}. Интервал, содержащий 0, означает, что различие не доказано на этой выборке.", ""]
    lines += ["## Доказательства, покрытие и расход", "",
              "| Система | Выборка | Доля цитат-подтверждённых кандидатов | Покрытие извлечения | Вердикты критика | Рекомендаций "
              "| Попыток (неудачных) | Токенов | Время, с | С резервной моделью |",
              "| :--- | :--- | :---: | :---: | :--- | :---: | :---: | :---: | :---: | :---: |"]
    for system, splits in score["summary"].items():
        for split, row in splits.items():
            verdicts = ", ".join(f"{name}: {count}" for name, count in sorted(row["semantic_verdicts"].items())) or "—"
            tokens = _fmt(row["tokens"]) + ("" if row["usage_complete"] else " (неполные)")
            lines.append(f"| {system} | {split} | {_fmt(row['anchor_rate'])} | {_fmt(row['extraction_coverage'])} | {verdicts} "
                         f"| {row['recommendations']} | {_fmt(row['attempts'])} ({_fmt(row['failed_attempts'])}) | {tokens} "
                         f"| {_fmt(row['duration_s'])} | {row['fallback_runs']} |")
    lines += ["", "## По документам (все прогоны, включая исключённые)", "",
              "| Система | Документ | Статус | Готовность | Мягкий TP/FP/FN | Строгий TP/FP/FN | Пропущено (мягкий) | Ложные (мягкий) |",
              "| :--- | :--- | :--- | :--- | :---: | :---: | :--- | :--- |"]
    for system, splits in score["documents"].items():
        for entries in splits.values():
            for entry in entries:
                strict, lenient = entry["strict"], entry["lenient"]
                lines.append(f"| {system} | {entry['document']}{' (чистый)' if entry['clean'] else ''} | {entry['status']} "
                             f"| {entry['readiness'] or '—'} | {lenient['tp']}/{lenient['fp']}/{lenient['fn']} "
                             f"| {strict['tp']}/{strict['fp']}/{strict['fn']} | {', '.join(lenient['missed']) or '—'} "
                             f"| {', '.join(lenient['false_positives']) or '—'} |")
    lines += ["", "Ограничения: выборка синтетическая и маленькая; разметка одного автора; результаты модели меняются от "
              "прогона к прогону. Различие в несколько находок статистически не значимо."]
    return "\n".join(lines) + "\n"


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    folder = Path(sys.argv[1])
    score = score_run(folder)
    (folder / "score.json").write_text(json.dumps(score, ensure_ascii=False, indent=2), encoding="utf-8")
    (folder / "score.md").write_text(render(score, folder), encoding="utf-8")
    print((folder / "score.md").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
