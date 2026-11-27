"""Aggregate evaluation summary for the workspace's Benchmark Lab (stdlib only; the application never imports it).

Usage (from the project root):
    .venv/Scripts/python -I eval/export_summary.py            # writes artifacts/benchmark/benchmark.json

The file holds AGGREGATES only: dataset sizes, protocol state, per evaluation run its status, request and token use,
and the scorer's strict and lenient totals when `score.json` exists. It never contains label texts, quotes, label
locations or per-label matches, so the web server that shows it cannot leak the answer key into anything.
Nothing is computed here that the scorer did not compute: scores are copied from `score_v2.json` (protocol v2, stage
5З) or, for runs scored before it, from `score.json` (protocol v1, historical), and a run without either is reported
as "not scored". Only a v2 score can support a comparison or a final claim: a v1 score is shown as historical. The
frozen protocol and labels are only read (freeze check), never changed.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

EVAL = Path(__file__).resolve().parent
ROOT = EVAL.parent
sys.path.insert(0, str(EVAL))
from paired import requested_problems  # noqa: E402
from protocol_v2 import PROTOCOL  # noqa: E402
from score import verify_freeze  # noqa: E402

RUNS = ROOT / "artifacts" / "eval"
OUT = ROOT / "artifacts" / "benchmark" / "benchmark.json"
SCORE_KEYS = ("precision", "recall", "f1", "tp", "fp", "fn", "fp_duplicates", "fp_other", "precision_without_duplicates",
              "recall_by_location", "trap_hits", "clean_doc_fp")
AUDIT_PROCEDURE = [
    "Аудитор — не автор разметки и не автор промптов; разметку не видит.",
    "Из живого прогона на отложенном наборе случайно (фиксированное зерно) отбираются до 30 опубликованных замечаний "
    "конвейера и базовой системы; принадлежность к системе скрыта (обезличенные номера).",
    "По каждому замечанию аудитор открывает документ по ссылке на строки и отвечает: цитата на месте; это настоящий "
    "дефект по критерию ISO/IEC/IEEE 29148; критичность разумна; это не дубликат; предложение не выдумывает требований.",
    "Отдельно аудитор просматривает документ целиком и записывает существенные дефекты, которых нет ни у одной системы.",
    "Доли «настоящий дефект» считаются по системам после раскрытия ключа; при двух аудиторах — согласие (каппа Коэна).",
    "Лист аудита и ключ хранятся рядом с прогоном; результаты аудита не меняют замороженные метрики и показываются отдельно.",
]


def _documents(split: str) -> int:
    return len(list((EVAL / split).glob("*.md")))


def _dataset() -> dict:
    counts = {"defects_required": 0, "defects_optional": 0, "questions": 0, "traps": 0, "clean_documents": 0}
    for split in ("dev", "heldout"):
        for path in sorted((EVAL / "labels" / split).glob("*.json")):
            label = json.loads(path.read_text(encoding="utf-8"))
            for item in label["defects"]:
                if item.get("category") == "question":
                    counts["questions"] += 1
                elif item.get("optional"):
                    counts["defects_optional"] += 1
                else:
                    counts["defects_required"] += 1
            counts["traps"] += len(label["traps"])
            counts["clean_documents"] += bool(label.get("clean"))
    return {"dev_documents": _documents("dev"), "heldout_documents": _documents("heldout"), "labels": counts,
            "labels_total": counts["defects_required"] + counts["defects_optional"],
            "labels_by_type": {"обязательных дефектов": counts["defects_required"],
                               "необязательных дефектов": counts["defects_optional"],
                               "вопросов владельцу": counts["questions"], "ловушек (ложных срабатываний)": counts["traps"],
                               "чистых документов": counts["clean_documents"]}}


def _run(folder: Path) -> dict:
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    documents = manifest.get("documents", [])
    durations = []
    for path in folder.glob("*/*.run.json"):
        try:
            durations.append(json.loads(path.read_text(encoding="utf-8"))["passport"]["duration_s"] or 0)
        except (OSError, ValueError, KeyError):
            continue
    entry = {
        "id": folder.name, "split": manifest.get("split"), "mode": manifest.get("mode"),
        # one row per evaluation run; a run uses one provider and one model (manifests before 4B were all Gemini)
        "provider": manifest.get("provider") or ("gemini" if manifest.get("mode") == "LIVE" else None),
        "model": manifest.get("model"), "cost_usd": (manifest.get("cost") or {}).get("charged_usd"),
        "git_commit": manifest.get("git_commit"), "git_dirty": manifest.get("git_dirty"),
        "started_at": manifest.get("started_at"), "finished_at": manifest.get("finished_at"),
        "systems": sorted({document["system"] for document in documents}),
        "documents_total": len(documents),
        "documents_completed": sum(document["status"] == "COMPLETED" for document in documents),
        "documents_incomplete": sum(document["status"] != "COMPLETED" for document in documents),
        "status": "COMPLETED" if documents and all(document["status"] == "COMPLETED" for document in documents)
        else "INCOMPLETE",
        "system_pairs": None,
        "attempts": manifest.get("attempts_total"),
        "tokens": sum(document.get("tokens") or 0 for document in documents),
        "latency_s": round(sum(durations), 1) if durations else None,
        "stopped": manifest.get("stopped"), "scores": None, "paired_documents": None, "excluded": [], "bootstrap": [],
        "notes": [], "paired_valid": None, "protocol": None, "claim": None, "denominators": None, "exposed": [],
        "blind": None,
    }
    if entry["mode"] != "LIVE":
        entry["notes"].append(f"Режим прогона {entry['mode']}: это не живой вывод модели, метрики (если есть) "
                              "не характеризуют качество и в итоговую оценку не входят.")
    if entry["git_dirty"]:
        entry["notes"].append("Прогон выполнен на дереве с незакоммиченными изменениями: код не воспроизводится по коммиту.")
    v2_path, score_path = folder / "score_v2.json", folder / "score.json"
    if v2_path.is_file():
        score = json.loads(v2_path.read_text(encoding="utf-8"))
        if score.get("protocol") != PROTOCOL:
            entry["notes"].append("score_v2.json без отметки протокола v2: метрики не принимаются.")
            return entry
        entry.update(protocol=PROTOCOL, claim=score["claim"], denominators=score["denominators"],
                     exposed=[item["document"] for item in score.get("exposed", [])], blind=score.get("blind"))
        entry["paired_valid"] = score["claim"] in ("complete", "partial") and score.get("comparison") is True
        if score["claim"] != "complete":
            d = score["denominators"]
            entry["notes"].append(f"Протокол v2: итог «{score['claim']}» — парный набор {d['paired']} из {d['declared']} "
                                  f"заявленных документов; полным бенчмарком не является.")
        if entry["exposed"]:
            entry["notes"].append("Не слепой результат: потенциально раскрытые документы — "
                                  + ", ".join(entry["exposed"]) + ".")
    elif score_path.is_file():
        score = json.loads(score_path.read_text(encoding="utf-8"))
        entry["protocol"] = "v1 (eval/score.py, исторический)"
        unpaired = requested_problems(folder)
        if unpaired:  # stage 5Ж: a score of fewer systems than requested is not a paired comparison
            entry["notes"].append("Парное сравнение не установлено: " + "; ".join(unpaired) + ".")
        entry["paired_valid"] = False  # stage 5З: a v1 score supports no new comparative claim
        entry["notes"].append("Подсчёт по историческому протоколу v1 (score.json без отметки v2): для нового "
                              "сравнительного вывода не принимается; пересчёт — eval/protocol_v2.py.")
    else:
        entry["notes"].append("Метрики не вычислялись: нет ни score_v2.json, ни score.json.")
        return entry
    scores: dict = {}
    for system, splits in score.get("summary", {}).items():
        for split, row in splits.items():  # one evaluation run covers one split
            scores[system] = {
                "split": split, "documents": row["documents"],
                **{mode: {**{key: row[mode].get(key) for key in SCORE_KEYS}, "documents": row["documents"]}
                   for mode in ("strict", "lenient")},
                "attempts": row.get("attempts"), "tokens": row.get("tokens"), "duration_s": row.get("duration_s"),
                "anchor_rate": row.get("anchor_rate"), "semantic_verdicts": row.get("semantic_verdicts"),
            }
    entry["scores"] = scores or None
    paired = score.get("paired", {})
    if isinstance(paired, list):  # protocol v2: one list of declared documents ("split/name")
        counts: dict[str, int] = {}
        for document in paired:
            counts[document.split("/", 1)[0]] = counts.get(document.split("/", 1)[0], 0) + 1
        entry["paired_documents"] = counts
    else:
        entry["paired_documents"] = {split: len(names) for split, names in paired.items()}
    entry["system_pairs"] = sum(entry["paired_documents"].values())
    entry["excluded"] = [{"document": item["document"], "reasons": item["reasons"]} for item in score.get("excluded", [])]
    entry["bootstrap"] = score.get("bootstrap", [])
    if not scores:
        entry["notes"].append("Ни один документ не завершён всеми системами: парный набор пуст, метрик нет.")
    return entry


def build() -> dict:
    problems = verify_freeze()
    runs = [_run(folder) for folder in sorted(RUNS.glob("*")) if (folder / "manifest.json").is_file()] if RUNS.is_dir() else []
    # Only a LIVE run on the held-out split, from a committed tree, is the evaluation; anything else stays "partial".
    # Stage 5З: also protocol v2 with a complete grid and no potentially exposed document.
    final = [run for run in runs if run["split"] == "heldout" and run["scores"] and run["mode"] == "LIVE"
             and not run["git_dirty"] and run.get("paired_valid") and run.get("protocol") == PROTOCOL
             and run.get("claim") == "complete" and not run.get("exposed")]
    status = "complete" if final else ("partial" if any(run["scores"] for run in runs) else "pending")
    message = {"pending": "Метрик пока нет: живая оценка на отложенном наборе не выполнена или не завершена.",
               "partial": "Есть метрики только по части прогонов (или не по живому прогону на закоммиченном коде); "
                          "итоговой оценки на отложенном наборе нет.",
               "complete": "Метрики живого прогона на отложенном наборе вычислены по протоколу v2 (сопоставление "
                           "замороженного eval/score.py) на полном наборе слепых документов."}[status]
    return {
        "status": status, "message": message, "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "protocol": {
            "frozen": not problems, "labels_digest_ok": not problems, "problems": problems,
            "description": "Сопоставление один к одному по типу (семейству) и строкам цитат с защитой от широких цитат; "
                           "сравнение систем только на парном наборе завершённых документов (eval/README.md, eval/score.py).",
            "version": PROTOCOL,
            "version_rule": "Новые оценки — eval/protocol_v2.py: заявленные системы и документы, сетка прогонов, явные "
                            "знаменатели; оценка v1 (score.json) показывается как историческая.",
            "heldout_exposure": "Все шесть документов отложенной выборки классифицированы как потенциально "
                                "раскрытые (eval/EXPOSURE.md, п. 6): слепой оценки на них нет.",
            "lenient_rule": "Мягкий учёт (основная метрика протокола): дефекты и вопросы владельцу против размеченных "
                            "дефектов и вопросов. Не является точностью подтверждённых дефектов.",
            "strict_rule": "Строгий учёт: только дефекты против размеченных дефектов.",
        },
        "dataset": _dataset(),
        "runs": runs,
        "audit": {"procedure": AUDIT_PROCEDURE, "status": "не выполнялся: нет завершённого живого прогона на отложенном наборе",
                  "document": "eval/AUDIT.md"},
    }


def main() -> int:
    summary = build()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{OUT.relative_to(ROOT)}: статус {summary['status']}, прогонов {len(summary['runs'])}, "
          f"протокол заморожен: {summary['protocol']['frozen']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
