"""Stage 5Ж live check of the bounded repeat check (`pipeline/consolidate.py`) on synthetic accepted findings.

The document and the findings are generated here and have nothing to do with the official document or the evaluation
set. The ground truth is known by construction:
- 6 pairs state the same problem about one field in different words (should merge);
- 6 pairs cite the same field but state different problems (format vs. mandatory flag: must not merge);
- 16 single findings about other fields (nothing to merge).

Usage (paid; one process; the cumulative ceiling comes from REQSENTINEL_PAID_BUDGET_USD):

    .venv/Scripts/python tools/live_consolidate_stress.py --allow-paid --max-cost-usd 0.40

The result (no prompts, answers or keys) goes to artifacts/live/5zh-consolidate-stress/<time>.json; traces to
artifacts/runs/<run id>/.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from reqsentinel.config import load_settings  # noqa: E402
from reqsentinel.ingest import load_document  # noqa: E402
from reqsentinel.llm.base import Budget, StructuredClient  # noqa: E402
from reqsentinel.llm.factory import create_provider, paid_guard  # noqa: E402
from reqsentinel.models import (  # noqa: E402
    Category,
    Evidence,
    Finding,
    FindingType,
    Impact,
    Scope,
    SemanticCheck,
    SemanticVerdict,
    Severity,
    SourceSpan,
    Verification,
)
from reqsentinel.pipeline.consolidate import consolidate  # noqa: E402

FIELDS = 34


def _document(folder: Path):
    lines = ["# Реестр полей заявки", "", "## Требования", ""]
    for number in range(1, FIELDS + 1):
        lines += [f"* **FR-{number}.** Поле `field_{number}` передаётся в заявке и хранится в журнале операции {number}.", ""]
    path = folder / "fields.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return load_document(path)


def _item(document, number: int, field: int, title: str, explanation: str) -> Finding:
    block = next(block for block in document.blocks if f"FR-{field}." in block.text)
    quote = f"Поле `field_{field}` передаётся в заявке"
    quote = quote if quote in block.text else f"field_{field}"
    span = SourceSpan(block_id=block.id, quote=quote, location=block.location(), line_start=block.line_start,
                      line_end=block.line_end)
    return Finding(scope=Scope.SET, criterion="set_complete", type=FindingType.INCOMPLETE, severity=Severity.MINOR,
                   candidate_id=f"C{number:03d}", title=title, explanation=explanation,
                   evidence=[Evidence(block_id=block.id, claimed_quote=quote, verified=True, span=span)],
                   category=Category.DEFECT, verification=Verification.VERIFIED,
                   impact_flags=Impact(blocks_testing=True),
                   semantic=SemanticCheck(verdict=SemanticVerdict.SUPPORTED, method="llm_critic"))


def build(document):
    items, truth = [], {"same": [], "different": []}
    number = 0

    def add(field, title, explanation):
        nonlocal number
        number += 1
        items.append(_item(document, number, field, title, explanation))
        return items[-1].candidate_id

    for field in range(1, 7):  # the same problem in other words
        a = add(field, f"Не задан формат поля field_{field}",
                f"Для поля field_{field} не указан формат значения: длина и допустимые символы не определены.")
        b = add(field, f"Формат значения field_{field} не определён",
                f"Требование FR-{field} не говорит, в каком формате передаётся field_{field}, поэтому проверку формата "
                "нельзя написать.")
        truth["same"].append(sorted((a, b)))
    for field in range(7, 13):  # one field, two different problems
        a = add(field, f"Не задан формат поля field_{field}",
                f"Для поля field_{field} не указан формат значения: длина и допустимые символы не определены.")
        b = add(field, f"Не указано, обязательно ли поле field_{field}",
                f"FR-{field} не говорит, может ли заявка прийти без field_{field} и что делать в этом случае.")
        truth["different"].append(sorted((a, b)))
    for field in range(13, 29):  # singles
        add(field, f"Не задан диапазон значения field_{field}",
            f"Для поля field_{field} не указаны минимальное и максимальное значения.")
    return items, truth


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--allow-paid", action="store_true")
    parser.add_argument("--max-cost-usd", type=float, required=True)
    args = parser.parse_args()
    settings = load_settings(provider="anthropic", model="claude-sonnet-5-5")
    guard = paid_guard(settings, allow_paid=args.allow_paid, max_cost_usd=args.max_cost_usd)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    run_id = f"{stamp}-5zh-consolidate-stress"
    work = ROOT / "artifacts" / "live" / "5zh-consolidate-stress"
    work.mkdir(parents=True, exist_ok=True)
    document = _document(work)
    items, truth = build(document)
    provider = create_provider(settings, cost_guard=guard, notify=print)
    provider.bind_run(run_id)
    client = StructuredClient(provider=provider, budget=Budget(12, 0), min_interval_s=settings.min_interval_s,
                              trace_dir=ROOT / "artifacts" / "runs" / run_id)
    outcome = consolidate(client, document, items)
    merged = {item.candidate_id: (item.semantic.duplicate_of if item.semantic else None) for item in outcome.merged}
    kept = {item.candidate_id for item in items if not item.duplicate}
    together = lambda a, b: (a in merged and merged[a] == b) or (b in merged and merged[b] == a)  # noqa: E731
    result = {
        "run_id": run_id, "model": settings.anthropic_model, "items": len(items),
        "pass": {"status": str(outcome.record.status), "reason": outcome.record.reason, "notes": outcome.record.notes,
                 "units_total": outcome.record.units_total, "units_checked": outcome.record.units_checked,
                 "units_failed": outcome.record.units_failed, "units_excluded": outcome.record.units_excluded,
                 "unconfirmed": outcome.record.unconfirmed},
        "merged": merged, "kept": len(kept), "narrowed": [item.candidate_id for item in outcome.narrowed],
        "truth": truth,
        "measured": {
            "same_merged": sum(together(a, b) for a, b in truth["same"]),
            "same_total": len(truth["same"]),
            "different_merged_wrongly": sum(together(a, b) for a, b in truth["different"]),
            "different_total": len(truth["different"]),
            "other_merges": sorted(name for name in merged
                                   if not any(name in pair for pair in truth["same"] + truth["different"])),
        },
        "error": f"{outcome.error.code}: {outcome.error.message}" if outcome.error else None,
        "calls": [record.model_dump(include={"stage", "attempts", "failed", "error", "prompt_tokens", "output_tokens",
                                             "total_tokens", "cost_usd", "max_output_tokens", "duration_s", "diagnostics"})
                  for record in client.records],
        "cost": guard.summary(),
    }
    out = work / f"{stamp}.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(result["measured"], ensure_ascii=False))
    print(f"pass {result['pass']['status']}; calls {len(result['calls'])}; written {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
