"""Blind worksheet for the independent qualitative audit (eval/AUDIT.md). Stdlib only; reads predictions, never labels.

Usage (from the project root):
    .venv/Scripts/python -I eval/audit_sheet.py make artifacts/eval/<run> [--sample 30] [--seed 20261126]
        → <run>/audit/sheet.csv (for the auditor) and <run>/audit/key.json (keep closed until the sheet is filled)
    .venv/Scripts/python -I eval/audit_sheet.py summarise artifacts/eval/<run>
        → shares of «настоящий дефект» per system from the filled sheet, printed and saved to <run>/audit/summary.json
"""
from __future__ import annotations

import csv
import json
import random
import sys
from pathlib import Path

COLUMNS = ("item", "document", "lines", "category", "type", "severity", "title",
           "quote_in_place (да/нет)", "real_defect (да/нет/спорно)", "severity_reasonable (да/нет)",
           "duplicate (да/нет)", "suggestion_invents (да/нет)", "comment")
YES = {"да", "yes", "y", "1", "true"}


def make(folder: Path, sample: int, seed: int) -> None:
    items = []
    for path in sorted(folder.glob("*/*.prediction.json")):
        result = json.loads(path.read_text(encoding="utf-8"))
        if result.get("mode") != "LIVE":
            continue
        for prediction in result["predictions"]:
            if prediction["category"] == "recommendation":
                continue
            items.append({"system": result["system"], "id": prediction["id"],
                          "document": f"eval/{result['split']}/{result['name']}.md",
                          "lines": "; ".join(f"{start}–{end}" for start, end in prediction["lines"]),
                          "category": prediction["category"], "type": prediction["type"],
                          "severity": prediction["severity"], "title": prediction["title"]})
    if not items:
        raise SystemExit("в прогоне нет опубликованных замечаний живого режима — аудит невозможен")
    rng = random.Random(seed)
    chosen = rng.sample(items, min(sample, len(items)))
    out = folder / "audit"
    out.mkdir(exist_ok=True)
    key = {}
    with (out / "sheet.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(COLUMNS)
        for number, item in enumerate(chosen, start=1):
            code = f"A{number:03d}"
            key[code] = {"system": item["system"], "id": item["id"]}
            writer.writerow([code, item["document"], item["lines"], item["category"], item["type"], item["severity"],
                             item["title"], "", "", "", "", "", ""])
    (out / "key.json").write_text(json.dumps({"seed": seed, "sample": len(chosen), "key": key}, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
    print(f"лист аудита: {out / 'sheet.csv'} ({len(chosen)} из {len(items)} замечаний); ключ: {out / 'key.json'}")


def summarise(folder: Path) -> None:
    out = folder / "audit"
    key = json.loads((out / "key.json").read_text(encoding="utf-8"))["key"]
    per_system: dict[str, dict[str, int]] = {}
    with (out / "sheet.csv").open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream, delimiter=";"):
            verdict = (row["real_defect (да/нет/спорно)"] or "").strip().lower()
            if not verdict:
                continue
            system = key[row["item"]]["system"]
            counts = per_system.setdefault(system, {"judged": 0, "real": 0, "disputed": 0, "quote_ok": 0})
            counts["judged"] += 1
            counts["real"] += verdict in YES
            counts["disputed"] += verdict == "спорно"
            counts["quote_ok"] += (row["quote_in_place (да/нет)"] or "").strip().lower() in YES
    summary = {system: {**counts, "real_share": round(counts["real"] / counts["judged"], 3) if counts["judged"] else None}
               for system, counts in per_system.items()}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[0] not in ("make", "summarise"):
        print(__doc__)
        return 2
    folder = Path(argv[1])
    if argv[0] == "make":
        sample = int(argv[argv.index("--sample") + 1]) if "--sample" in argv else 30
        seed = int(argv[argv.index("--seed") + 1]) if "--seed" in argv else 20261126
        make(folder, sample, seed)
    else:
        summarise(folder)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
