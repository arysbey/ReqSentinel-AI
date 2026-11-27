"""Run the pipeline and the single-pass baseline on evaluation documents and save normalised predictions.

Usage (from the project root; the quota-budget skill applies before any live run):
    .venv/Scripts/python eval/run_eval.py --split heldout --docs qr-acquiring,deposit-interest --systems pipeline,baseline \
        --mode live --max-total-requests 30
    .venv/Scripts/python eval/run_eval.py --mode replay --replay-from artifacts/eval/<earlier run> ...
    .venv/Scripts/python -I eval/protocol_v2.py artifacts/eval/<run>   # scoring protocol v2 (stage 5З)

This runner NEVER reads eval/labels: scoring is a separate step (eval/protocol_v2.py, which uses the frozen matching
of eval/score.py unchanged) after all runs have finished. The manifest declares the requested systems and the
document set before any document is run, so a score can always state its denominators.
One evaluation run = one provider and one model for every system and document (`--provider`, default gemini), so the
pipeline and the baseline are always compared on the same configuration; another provider is a separate run with its
own folder and its own row in the summary. A paid provider needs --allow-paid and --max-cost-usd: that limit is shared
by the whole evaluation and every attempt is reserved against it (and the cumulative REQSENTINEL_PAID_BUDGET_USD).
Fallback to another model is disabled unless --allow-fallback is given (Gemini only); any fallback is recorded.
Each document run is capped by REQSENTINEL_MAX_REQUESTS and by what is left of --max-total-requests. Before a
document is started, the estimated cost of all systems on it is compared with what is left: if it does not fit,
no further document is started and the manifest says so, so every started document is run by every system.
A run that raises is recorded as a FAILED prediction; a FAILED or INCOMPLETE run (most often a quota or budget stop)
ends the evaluation, because further documents would only spend failed attempts. The manifest is always written.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "eval"
sys.path.insert(0, str(ROOT / "src"))

from reqsentinel.config import load_settings  # noqa: E402
from reqsentinel.models import CONFIRMED, AnalysisRun, SemanticVerdict  # noqa: E402
from reqsentinel.pipeline.baseline import BaselineResult, run_baseline  # noqa: E402
from reqsentinel.pipeline.run import analyse  # noqa: E402
from reqsentinel.report.markdown import render_markdown  # noqa: E402

SYSTEMS = ("pipeline", "baseline")
# Requests one document is expected to cost before any run has been observed (README: pipeline 7-9, baseline 1).
DEFAULT_COST = {"pipeline": 9, "baseline": 1}


def _lines(spans) -> list[list[int]]:
    return [[span.line_start, span.line_end] for span in spans if span.line_start is not None]


def pipeline_prediction(run: AnalysisRun, split: str, name: str) -> dict:
    candidates = [finding for finding in [*run.findings, *run.rejected_findings] if finding.hypothesis_of is None]
    usage = run.passport.usage
    verdicts: dict[str, int] = {}
    for finding in candidates:
        if finding.semantic is not None:
            key = finding.semantic.verdict.value + ("" if finding.semantic.method == "llm_critic" else f"/{finding.semantic.method}")
            verdicts[key] = verdicts.get(key, 0) + 1
    return {
        "system": "pipeline", "split": split, "name": name, "mode": str(run.passport.mode), "model": run.passport.model,
        "provider_id": run.passport.provider_id, "cost_usd": usage.cost.charged_usd if usage and usage.cost else None,
        "models_used": run.passport.model_versions, "status": run.passport.status, "error": None,
        "incomplete_reasons": run.passport.incomplete_reasons, "readiness": run.readiness.verdict.value,
        "fallback_events": usage.fallback_events if usage else [],
        "predictions": [{"id": finding.id, "category": finding.category.value, "type": finding.type.value,
                         "severity": finding.severity.value, "rule_id": finding.rule_id, "found_by": finding.found_by,
                         "not_checked": bool(finding.semantic and finding.semantic.verdict is SemanticVerdict.NOT_CHECKED),
                         # stage 5И: whether the item counts as a confirmed defect, and whether a part the critic did
                         # not support stays inseparably in it (such an item is never a confirmed prediction)
                         "confirmed": finding.assurance in CONFIRMED, "unconfirmed": bool(finding.unconfirmed_parts),
                         "title": finding.title, "lines": _lines(finding.verified_spans)} for finding in run.findings],
        "candidates_total": len(candidates), "anchored_total": sum(finding.anchored for finding in candidates),
        "semantic": verdicts,
        "requirement_lines": [pair for requirement in run.requirements for pair in _lines(requirement.spans)],
        "requirements_found": len(run.requirements),
        "attempts": (usage.fresh_attempts if usage and run.passport.mode.value == "LIVE" else sum(r.attempts for r in run.llm_calls)),
        "failed_attempts": usage.fresh_failed_attempts if usage else 0,
        "tokens": usage.fresh_total_tokens if usage and run.passport.mode.value == "LIVE" else None,
        "usage_complete": bool(usage and usage.fresh_usage_complete), "duration_s": run.passport.duration_s,
    }


def baseline_prediction(result: BaselineResult, split: str, name: str) -> dict:
    candidates = [*result.findings, *result.rejected]
    return {
        "system": "baseline", "split": split, "name": name, "mode": result.mode, "model": result.model,
        "provider_id": result.provider_id,
        "cost_usd": round(sum(record.cost_usd or 0 for record in result.llm_calls), 6)
        if any(record.cost_usd is not None for record in result.llm_calls) else None,
        "models_used": sorted({record.model for record in result.llm_calls}),
        "status": "COMPLETED" if result.error is None else "INCOMPLETE", "error": result.error, "readiness": None,
        "fallback_events": [f"{event['stage']}: {event['from']} → {event['to']} ({event['reason']})" for event in result.fallback_events],
        "predictions": [{"id": f"B-{number:03d}", "category": "defect", "type": finding.type.value,
                         "severity": finding.severity.value, "rule_id": None, "found_by": "baseline", "not_checked": False,
                         "confirmed": False, "unconfirmed": False,
                         "title": finding.title, "lines": _lines(finding.verified_spans)}
                        for number, finding in enumerate(result.findings, start=1)],
        "candidates_total": len(candidates), "anchored_total": sum(finding.anchored for finding in candidates),
        "semantic": {}, "requirement_lines": None, "requirements_found": result.requirements_found,
        "attempts": result.attempts, "failed_attempts": result.failed_attempts,
        "tokens": result.observed_tokens if result.mode == "LIVE" else None, "usage_complete": result.usage_complete,
        "duration_s": result.duration_s,
    }


def failed_prediction(system: str, split: str, name: str, mode: str, model: str, error: BaseException) -> dict:
    """A run that raised: no predictions, excluded from the paired comparison by the scorer."""
    return {"system": system, "split": split, "name": name, "mode": mode, "model": model, "models_used": [],
            "status": "FAILED", "error": f"{type(error).__name__}: {str(error)[:300]}", "readiness": None,
            "fallback_events": [], "predictions": [], "candidates_total": 0, "anchored_total": 0, "semantic": {},
            "requirement_lines": None, "requirements_found": None, "attempts": None, "failed_attempts": None,
            "tokens": None, "usage_complete": False, "duration_s": None}


def _git() -> tuple[str | None, bool | None]:
    try:
        commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short=12", "HEAD"], capture_output=True, text=True,
                                check=True).stdout.strip()
        dirty = bool(subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain"],
                                    capture_output=True, text=True, check=True).stdout.strip())
        return commit, dirty
    except (OSError, subprocess.SubprocessError):
        return None, None


def _estimate(systems: list[str], observed: dict[str, list[int]]) -> int:
    return sum(max(observed[system]) if observed.get(system) else DEFAULT_COST[system] for system in systems)


def evaluate(documents: list[tuple[str, str]], systems: list[str], make_provider, settings, out: Path,
             max_total_requests: int = 0, trace_root: Path | None = None, progress=print, extra: dict | None = None,
             on_finish=None) -> dict:
    """Run every system on every document; `make_provider(system, split, name)` returns a fresh provider.

    manifest.json is written to `out` even when a run raises; `on_finish(manifest)` may add to it first (cost).
    """
    out.mkdir(parents=True, exist_ok=True)
    spent = 0
    observed: dict[str, list[int]] = {}
    # "systems": what the run was asked to evaluate (stage 5Ж) — eval/paired.py refuses a paired score when one of them
    # left no prediction, which eval/score.py (frozen) cannot tell from the predictions alone
    # "declared_documents" (stage 5З): the document set the run was meant to cover, written before any run, so that
    # protocol v2 reports every (system, document) cell — a document never started is MISSING, not silently absent
    manifest = {"started_at": datetime.now().astimezone().isoformat(timespec="seconds"), "systems": list(systems),
                "declared_documents": [f"{split}/{name}" for split, name in documents],
                "documents": [], "stopped": None, **(extra or {})}
    try:
        for split, name in documents:
            if max_total_requests:
                needed = _estimate(systems, observed)
                if spent + needed > max_total_requests:
                    manifest["stopped"] = (f"общий лимит запросов {max_total_requests}: потрачено {spent}, на {split}/{name} "
                                           f"нужно около {needed}; документ не начат")
                    progress(manifest["stopped"])
                    break
            path = EVAL / split / f"{name}.md"
            halt = False
            for system in systems:
                run_settings = settings
                if max_total_requests:
                    left = max_total_requests - spent
                    if left <= 0:  # an earlier system overran its estimate; this document stays unpaired and is listed
                        manifest["stopped"] = f"общий лимит запросов {max_total_requests} исчерпан перед {system} {split}/{name}"
                        progress(manifest["stopped"])
                        halt = True
                        break
                    # max_requests == 0 means "no cap" in Budget, so the remaining allowance is always at least 1 here
                    run_settings = dataclasses.replace(settings, max_requests=min(settings.max_requests or left, left))
                provider = make_provider(system, split, name)
                traces = (trace_root / system / f"{split}__{name}") if trace_root else None
                progress(f"{system}: {split}/{name} ({provider.mode})…")
                folder = out / system
                folder.mkdir(exist_ok=True)
                try:
                    if system == "pipeline":
                        run = analyse(path, run_settings, provider, trace_dir=traces)
                        prediction = pipeline_prediction(run, split, name)
                        (folder / f"{split}__{name}.report.md").write_text(render_markdown(run), encoding="utf-8")
                        (folder / f"{split}__{name}.run.json").write_text(run.model_dump_json(indent=2), encoding="utf-8")
                    else:
                        prediction = baseline_prediction(run_baseline(path, run_settings, provider, trace_dir=traces), split, name)
                except Exception as error:  # noqa: BLE001 — recorded in the prediction and the manifest, then the evaluation stops
                    prediction = failed_prediction(system, split, name, str(provider.mode), provider.model, error)
                    halt = True
                (folder / f"{split}__{name}.prediction.json").write_text(json.dumps(prediction, ensure_ascii=False, indent=2),
                                                                         encoding="utf-8")
                attempts = prediction["attempts"] or 0
                spent += attempts
                if prediction["status"] == "COMPLETED":
                    observed.setdefault(system, []).append(attempts)
                manifest["documents"].append({"system": system, "document": f"{split}/{name}", "status": prediction["status"],
                                              "attempts": prediction["attempts"], "tokens": prediction["tokens"],
                                              "fallback_events": prediction["fallback_events"], "error": prediction["error"]})
                if halt:
                    manifest["stopped"] = f"сбой прогона {system} {split}/{name}: {prediction['error']}"
                    progress(manifest["stopped"])
                    break
                if prediction["status"] != "COMPLETED":
                    # Most often a quota or budget stop: further documents would only spend failed attempts.
                    reasons = prediction.get("incomplete_reasons") or [prediction["error"]]
                    manifest["stopped"] = f"прогон {system} {split}/{name} не завершён ({'; '.join(map(str, reasons))[:300]})"
                    progress(manifest["stopped"])
                    halt = True
                    break
            if halt:
                break
    finally:
        manifest["finished_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        manifest["attempts_total"] = spent
        if on_finish is not None:
            on_finish(manifest)
        (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--split", choices=("dev", "heldout"), required=True)
    parser.add_argument("--docs", required=True, help="имена документов через запятую или all")
    parser.add_argument("--systems", default="pipeline,baseline")
    parser.add_argument("--mode", choices=("live", "replay"), required=True)
    parser.add_argument("--replay-from", type=Path, default=None, help="каталог прежнего оценочного прогона (для replay)")
    parser.add_argument("--allow-fallback", action="store_true", help="разрешить резервные модели (каждое переключение записывается)")
    parser.add_argument("--max-total-requests", type=int, default=0, help="общий лимит попыток на всю оценку (0 — без лимита)")
    parser.add_argument("--provider", choices=("gemini", "anthropic"), default=None,
                        help="один провайдер на всю оценку (иначе REQSENTINEL_PROVIDER, по умолчанию gemini)")
    parser.add_argument("--model", default=None, help="модель выбранного провайдера; одна на все системы и документы")
    parser.add_argument("--effort", choices=("low", "medium", "high", "xhigh", "max"), default=None,
                        help="Anthropic: глубина размышлений (иначе REQSENTINEL_ANTHROPIC_EFFORT)")
    parser.add_argument("--allow-paid", action="store_true", help="разрешить платные запросы этой оценки")
    parser.add_argument("--max-cost-usd", type=float, default=None,
                        help="платный провайдер: денежный лимит на всю оценку (все системы и документы вместе)")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()

    names = sorted(path.stem for path in (EVAL / args.split).glob("*.md")) if args.docs == "all" else args.docs.split(",")
    for name in names:
        if not (EVAL / args.split / f"{name}.md").exists():
            parser.error(f"нет документа eval/{args.split}/{name}.md")
    systems = [system for system in args.systems.split(",") if system]
    if set(systems) - set(SYSTEMS):
        parser.error(f"системы: {', '.join(SYSTEMS)}")
    settings = load_settings(model=args.model, provider=args.provider, effort=args.effort)
    if not args.allow_fallback or settings.provider != "gemini":
        settings.fallback_models = []
    commit, dirty = _git()
    label = settings.provider if args.mode == "live" else "replay"
    out = args.out or ROOT / "artifacts" / "eval" / f"{datetime.now().strftime('%Y%m%dT%H%M%S')}-{args.split}-{args.mode}-{label}"
    guard = None

    if args.mode == "live":
        from reqsentinel.llm.factory import create_provider, is_paid, paid_guard

        if is_paid(settings):  # one money guard for the whole evaluation: every attempt of every run is reserved on it
            guard = paid_guard(settings, allow_paid=args.allow_paid, max_cost_usd=args.max_cost_usd)
        elif args.allow_paid or args.max_cost_usd is not None:
            parser.error("--allow-paid и --max-cost-usd относятся только к платному провайдеру")

        def make_provider(system, split, name):
            provider = create_provider(settings, cost_guard=guard, notify=print)
            if guard is not None:
                provider.bind_run(f"eval-{system}-{split}__{name}")
            return provider
    else:
        if args.replay_from is None:
            parser.error("--mode replay требует --replay-from")
        from reqsentinel.llm.mock import ReplayProvider

        settings.min_interval_s = 0

        def make_provider(system, split, name):
            runs = sorted((args.replay_from / "traces" / system / f"{split}__{name}").iterdir())
            return ReplayProvider(runs[-1])

    extra = {"split": args.split, "mode": args.mode.upper(), "git_commit": commit, "git_dirty": dirty,
             "provider": settings.provider if args.mode == "live" else None,
             "model": settings.active_model,
             "thinking_level": settings.thinking_level if settings.provider == "gemini" else None,
             "effort": settings.anthropic_effort if settings.provider == "anthropic" else None,
             "max_output_tokens": settings.max_output_tokens,
             "fallback_allowed": args.allow_fallback and settings.provider == "gemini",
             "max_requests_per_document": settings.max_requests, "max_total_requests": args.max_total_requests,
             "heldout_freeze": (EVAL / "labels" / "heldout.sha256").read_text(encoding="utf-8") if args.split == "heldout" else None}

    def add_cost(manifest: dict) -> None:
        if guard is not None:
            manifest["cost"] = guard.summary()

    evaluate([(args.split, name) for name in names], systems, make_provider, settings, out, args.max_total_requests,
             trace_root=out / "traces", extra=extra, on_finish=add_cost)
    print(f"Предсказания записаны в {out}. Подсчёт (протокол v2): .venv/Scripts/python -I eval/protocol_v2.py {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
