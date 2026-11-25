"""Connectivity probe (`reqsentinel probe`): exactly ONE request to the selected provider and model.

No retry after any failure, no schema repair, no fallback model, a hard budget of one attempt and a small answer
allowance. It proves that the key works, that the model accepts a structured-output schema and that usage (and, for a
paid provider, cost) is reported and accounted. If that single request fails, nothing is re-sent.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from ..config import Settings
from ..errors import LLMError
from .base import Budget, StructuredClient

PROBE_REQUESTS = 1
PROBE_TOKEN_CAP = 50_000  # soft cap; the answer allowance and, for paid providers, the money guard bound it too
PROBE_SYSTEM = "You check arithmetic in requirement texts. Answer in JSON only."
PROBE_PROMPT = ("Rule: the fee is 2% of the amount. Example: an amount of 5000 gives a fee of 100. "
                "Is the example consistent with the rule? Give a one-sentence reason.")


class ProbeAnswer(BaseModel):
    verdict: Literal["consistent", "inconsistent"]
    reason: str = Field(min_length=3)


@dataclass
class ProbeResult:
    answer: ProbeAnswer | None
    error: LLMError | None
    budget: Budget
    client: StructuredClient

    @property
    def ok(self) -> bool:
        return self.answer is not None and self.answer.verdict == "consistent"


def probe_settings(settings: Settings, max_output_tokens: int) -> Settings:
    """The probe's own limits: one attempt, no fallback, a small answer allowance."""
    settings.fallback_models = []
    settings.max_retries = 0
    settings.max_output_tokens = max_output_tokens
    settings.min_interval_s = 0
    return settings


def run_probe(provider, trace_dir: Path | None = None) -> ProbeResult:
    budget = Budget(max_requests=PROBE_REQUESTS, max_total_tokens=PROBE_TOKEN_CAP)
    run_id = f"probe-{datetime.now().strftime('%Y%m%dT%H%M%S')}"
    bind_run = getattr(provider, "bind_run", None)
    if bind_run is not None:
        bind_run(run_id)
    client = StructuredClient(provider=provider, budget=budget, min_interval_s=0, max_repairs=0,
                              trace_dir=(trace_dir / run_id) if trace_dir else None)
    try:
        answer = client.call("live_probe", PROBE_SYSTEM, PROBE_PROMPT, ProbeAnswer)
    except LLMError as exc:
        return ProbeResult(None, exc, budget, client)
    return ProbeResult(answer, None, budget, client)
