"""Single-pass baseline for the benchmark: one request, same model, same criteria, same quote verification.

The baseline is deliberately strong and fair: it gets the whole document, the full rubric, the domain lenses and
the same evidence rules as the pipeline, and its citations are anchor-verified by the same code. It does not get
the deterministic fact base, the focused passes, the relationship model or the semantic critic — those are what the
benchmark measures. Its severities are the model's own (there is no impact check).
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ..config import Settings
from ..ingest import load_document
from ..llm.base import Budget, Provider, StructuredClient, provider_id_of
from ..models import Document, Finding, LLMCallRecord, Scope
from .prompts import SYSTEM, baseline_prompt
from .verify import _finalise, deduplicate, verify_evidence
from .wire import WireBaseline


@dataclass
class BaselineResult:
    document: Document
    mode: str
    model: str
    provider_id: str | None = None
    requirements_found: int = 0
    findings: list[Finding] = field(default_factory=list)  # anchored (published) findings
    rejected: list[Finding] = field(default_factory=list)  # claims whose citations were not found
    llm_calls: list[LLMCallRecord] = field(default_factory=list)
    attempts: int = 0
    failed_attempts: int = 0
    observed_tokens: int = 0
    usage_complete: bool = True
    duration_s: float = 0.0
    error: str | None = None
    fallback_events: list[dict] = field(default_factory=list)


def run_baseline(input_path: str | Path, settings: Settings, provider: Provider, *, trace_dir: Path | None = None,
                 sleep=time.sleep) -> BaselineResult:
    clock = time.monotonic()
    document = load_document(input_path)
    run_id = f"{datetime.now().astimezone().strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}-baseline"
    budget = Budget(settings.max_requests, settings.max_total_tokens)
    client = StructuredClient(provider=provider, budget=budget, min_interval_s=settings.min_interval_s,
                              trace_dir=(trace_dir / run_id) if trace_dir else None, sleep=sleep)
    result = BaselineResult(document=document, mode=str(provider.mode), model=provider.model,
                            provider_id=provider_id_of(provider))
    try:
        wire = client.call("baseline", SYSTEM, baseline_prompt(document), WireBaseline)
    except Exception as exc:  # noqa: BLE001 - the benchmark records the failure instead of crashing
        result.error = f"{type(exc).__name__}: {getattr(exc, 'message', exc)}"
        wire = None
    if wire is not None:
        result.requirements_found = wire.requirements_found
        candidates = []
        for item in wire.findings:
            # The baseline does not extract requirements, so every claim is anchored like a set-level finding.
            finding = Finding(scope=Scope.SET, criterion=item.criterion.value, type=item.type, severity=item.severity,
                              title=" ".join(item.title.split()), explanation=" ".join(item.explanation.split()),
                              impact=item.impact or None, suggestion=item.suggestion or None, confidence=item.confidence,
                              evidence=[verify_evidence(document, evidence) for evidence in item.evidence],
                              found_by="baseline")
            candidates.append(_finalise(document, finding, {}, {}))
        anchored = [finding for finding in candidates if finding.anchored]
        result.findings, duplicates = deduplicate(anchored)
        result.rejected = [finding for finding in candidates if not finding.anchored] + duplicates
    result.llm_calls = client.records
    result.attempts = budget.requests
    result.failed_attempts = budget.failed_attempts
    result.observed_tokens = budget.observed_tokens
    result.usage_complete = budget.usage_known
    result.fallback_events = list(getattr(provider, "fallback_events", []))
    result.duration_s = round(time.monotonic() - clock, 1)
    return result
