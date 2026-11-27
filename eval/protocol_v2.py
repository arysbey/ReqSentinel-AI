"""Evaluation scoring protocol v2 (stage 5З) — the standard entry point for every new score. Usage:

    .venv/Scripts/python -I eval/protocol_v2.py artifacts/eval/<run folder>     # writes score_v2.json and score_v2.md

Why a new version. `eval/score.py` (frozen with the held-out set, protocol v1) takes the systems from the predictions
it finds and has no notion of the documents a run was meant to cover: a requested system with no prediction, or a
document that was never run, silently shrinks the "paired set", and a single system's numbers read like a comparison.
`eval/paired.py` (5Ж) closed only the first gap and only when it was the entry point used. v2 makes the preconditions
part of the protocol and stamps its result, so consumers (`eval/export_summary.py`) can refuse unstamped scores for new
comparative claims.

What v2 changes — preconditions and reporting only:
1. The run's manifest must declare the requested systems (`systems`) and the document set (`declared_documents`,
   written by `eval/run_eval.py` since stage 5З before any document is run). Otherwise no v2 score is written.
2. Every prediction must belong to a declared system and a declared document; one prediction per system and document.
3. Every (system, document) cell of the declared grid is reported: COMPLETED, INCOMPLETE, FAILED or MISSING.
4. A comparison needs at least two requested systems; its paired set is the declared documents that every requested
   system COMPLETED, reported with explicit denominators (paired / declared) and the excluded documents with reasons.
5. The claim is `complete` only when every declared cell is COMPLETED; otherwise `partial` (with denominators),
   `single-system` (one system: its own metrics, never a comparison) or `none` (nothing completed).
6. Documents of the held-out split listed in `eval/exposure.json` are reported as potentially exposed: a held-out
   result is then not a blind result, whatever its numbers.

What v2 does not change: matching, the one-to-one rule, type families, the width guard, optional labels, lenient and
strict modes, clean documents, the bootstrap — all are `score.py` functions called unchanged (`score_document`,
`_summary_row`, `paired_bootstrap`, `load_labels`, `verify_freeze`). Historical v1 results stay as they were.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

EVAL = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL))

import score  # noqa: E402  (frozen protocol v1 code, imported unchanged)

PROTOCOL = "reqsentinel-eval-v2"
STATUSES = ("COMPLETED", "INCOMPLETE", "FAILED", "MISSING")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()  # as check_labels.content_digest


def exposed_documents() -> dict[str, str]:
    """Held-out documents classified as potentially exposed, with the reason (eval/exposure.json; no label is read)."""
    path = EVAL / "exposure.json"
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {item["document"]: item["reason"] for item in data.get("potentially_exposed", [])}


def preconditions(folder: Path) -> tuple[dict, list[dict], list[str]]:
    """(manifest, predictions, problems). Any problem refuses the v2 score."""
    manifest_path = folder / "manifest.json"
    if not manifest_path.is_file():
        return {}, [], ["нет manifest.json: заявленные системы и документы неизвестны"]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    problems = []
    systems, declared = manifest.get("systems"), manifest.get("declared_documents")
    if not isinstance(systems, list) or not systems or not all(isinstance(name, str) for name in systems):
        problems.append("manifest.json не записывает заявленные системы (`systems`)")
    if not isinstance(declared, list) or not declared or not all(isinstance(name, str) for name in declared):
        problems.append("manifest.json не записывает заявленный набор документов (`declared_documents`, с этапа 5З): "
                        "знаменатели неизвестны")
    if problems:
        return manifest, [], problems
    if len(set(systems)) != len(systems) or len(set(declared)) != len(declared):
        problems.append("заявленные системы или документы повторяются")
    predictions = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(folder.glob("*/*.prediction.json"))]
    seen: set[tuple[str, str]] = set()
    for item in predictions:
        cell = (item.get("system"), f"{item.get('split')}/{item.get('name')}")
        if cell[0] not in systems:
            problems.append(f"предсказание незаявленной системы {cell[0]}")
        if cell[1] not in declared:
            problems.append(f"предсказание по незаявленному документу {cell[1]}")
        if cell in seen:
            problems.append(f"два предсказания системы {cell[0]} для {cell[1]}")
        seen.add(cell)
    return manifest, predictions, problems


def score_v2(folder: Path) -> dict:
    manifest, predictions, problems = preconditions(folder)
    if problems:
        raise SystemExit(f"оценка по протоколу {PROTOCOL} невозможна: " + "; ".join(dict.fromkeys(problems)))
    systems, declared = list(manifest["systems"]), list(manifest["declared_documents"])
    if any(item["split"] == "heldout" for item in predictions):
        frozen = score.verify_freeze()
        if frozen:
            raise SystemExit("held-out set is not the frozen one: " + "; ".join(frozen))
    entries: dict[tuple[str, str], dict] = {}
    for item in predictions:
        document = f"{item['split']}/{item['name']}"
        entries[(item["system"], document)] = score._entry(item, score.load_labels(item["split"], item["name"]))
    grid = {system: {document: (entries[(system, document)]["status"] if (system, document) in entries else "MISSING")
                     for document in declared} for system in systems}
    for system in systems:
        for document, status in grid[system].items():
            if status not in STATUSES:
                grid[system][document] = "INCOMPLETE"
    paired = [document for document in declared if all(grid[system][document] == "COMPLETED" for system in systems)]
    excluded = [{"document": document, "reasons": [f"{system}: {grid[system][document]}" for system in systems
                                                   if grid[system][document] != "COMPLETED"]}
                for document in declared if document not in paired]
    complete = not excluded
    comparison = len(systems) >= 2
    claim = ("none" if not paired else "single-system" if not comparison else "complete" if complete else "partial")
    summary: dict = {}
    bootstrap: list[dict] = []
    if paired:
        for system in systems:
            by_split: dict[str, list[dict]] = {}
            for document in paired:
                by_split.setdefault(document.split("/", 1)[0], []).append(entries[(system, document)])
            summary[system] = {split: score._summary_row(rows) for split, rows in by_split.items()}
        if "pipeline" in systems and "baseline" in systems:
            for split in sorted({document.split("/", 1)[0] for document in paired}):
                per_document = {document: {system: entries[(system, document)] for system in systems}
                                for document in paired if document.startswith(f"{split}/")}
                for mode in score.MODES:
                    interval = score.paired_bootstrap(per_document, "pipeline", "baseline", mode)
                    if interval:
                        bootstrap.append({"split": split, **interval})
    exposure = exposed_documents()
    exposed = sorted(document for document in declared if document in exposure)
    return {
        "protocol": PROTOCOL, "protocol_sha256": _sha256(Path(__file__)), "matching": "eval/score.py (v1), unchanged",
        "matching_sha256": _sha256(EVAL / "score.py"),
        "requested_systems": systems, "declared_documents": declared, "grid": grid,
        "denominators": {"declared": len(declared), "paired": len(paired), "excluded": len(excluded),
                         "cells": len(declared) * len(systems),
                         "cells_completed": sum(status == "COMPLETED" for row in grid.values() for status in row.values())},
        "paired": paired, "excluded": excluded, "complete": complete, "comparison": comparison and bool(paired),
        "claim": claim, "summary": summary, "bootstrap": bootstrap if comparison else [],
        "exposed": [{"document": document, "reason": exposure[document]} for document in exposed],
        "blind": not exposed and all(not document.startswith("dev/") for document in declared),
        "documents": {f"{system}|{document}": entry for (system, document), entry in sorted(entries.items())},
    }


CLAIM_RU = {
    "complete": "полный результат: все заявленные системы завершили все заявленные документы",
    "partial": "частичный результат: сравнение только на парном наборе, знаменатели и исключения указаны ниже; "
               "полным бенчмарком это не является",
    "single-system": "результат одной системы: это не сравнение систем",
    "none": "ни один заявленный документ не завершён всеми системами: метрик нет",
}


def render(result: dict, folder: Path) -> str:
    d = result["denominators"]
    lines = [f"# Оценка по протоколу {PROTOCOL}: {folder.name}", "",
             f"Итог: {CLAIM_RU[result['claim']]}.", "",
             f"Заявлено систем: {len(result['requested_systems'])} ({', '.join(result['requested_systems'])}); документов: "
             f"{d['declared']}. Ячеек система × документ: {d['cells']}, завершено {d['cells_completed']}. Парный набор: "
             f"{d['paired']} из {d['declared']} документов; исключено {d['excluded']}.",
             f"Сопоставление — функции `eval/score.py` без изменений (SHA-256 {result['matching_sha256'][:16]}…); "
             f"протокол v2 — SHA-256 {result['protocol_sha256'][:16]}….", ""]
    if result["exposed"]:
        lines += ["**Не слепой результат.** Документы, классифицированные как потенциально раскрытые:"]
        lines += [f"- {item['document']}: {item['reason']}" for item in result["exposed"]]
        lines.append("")
    elif not result["blind"]:
        lines += ["Документы набора разработки (dev): результат не является слепой оценкой.", ""]
    lines += ["## Сетка прогонов", "", "| Документ | " + " | ".join(result["requested_systems"]) + " |",
              "| :--- | " + " | ".join(":---:" for _ in result["requested_systems"]) + " |"]
    for document in result["declared_documents"]:
        lines.append(f"| {document} | " + " | ".join(result["grid"][system][document]
                                                    for system in result["requested_systems"]) + " |")
    if result["excluded"]:
        lines += ["", "Исключены из сводки:"]
        lines += [f"- {item['document']}: {'; '.join(item['reasons'])}" for item in result["excluded"]]
    lines.append("")
    titles = {"lenient": "Мягкий учёт (дефекты и вопросы владельцу)", "strict": "Строгий учёт (только дефекты)"}
    for mode in score.MODES:
        if not result["summary"]:
            break
        lines += [f"## {titles[mode]} — на {d['paired']} из {d['declared']} документов", "",
                  "| Система | Выборка | Док. | TP | FP (дубли / прочие) | FN | Precision | Recall | F1 | FP на ловушках |",
                  "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |"]
        for system, splits in result["summary"].items():
            for split, row in splits.items():
                m = row[mode]
                lines.append(f"| {system} | {split} | {row['documents']} | {m['tp']} | {m['fp']} ({m['fp_duplicates']} / "
                             f"{m['fp_other']}) | {m['fn']} | {score._fmt(m['precision'])} | {score._fmt(m['recall'])} "
                             f"| {score._fmt(m['f1'])} | {m['trap_hits']} |")
        lines.append("")
    if result["bootstrap"]:
        lines += ["## Парный бутстреп (F1 конвейер − F1 базовый)", ""]
        lines += [f"- {item['split']}, {item['mode']}: {item['f1_difference']:+.3f}, 95 % [{item['ci95'][0]:+.3f}; "
                  f"{item['ci95'][1]:+.3f}], документов {item['documents']}" for item in result["bootstrap"]]
        lines.append("")
    lines.append("Числа вычислены скриптом из сохранённых предсказаний; вручную не правились.")
    return "\n".join(lines) + "\n"


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    folder = Path(sys.argv[1])
    result = score_v2(folder)
    (folder / "score_v2.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (folder / "score_v2.md").write_text(render(result, folder), encoding="utf-8")
    print((folder / "score_v2.md").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
