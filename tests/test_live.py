"""Live connectivity check (spends quota): .venv/Scripts/python -m pytest tests/test_live.py --run-live

One structured-output request to the configured Gemini model, without fallback, capped at two attempts.
It proves that the key works, that the response schema is accepted and that usage metadata is reported and
charged to the budget. Skipped without --run-live; never part of the default suite.
"""
from __future__ import annotations

import pytest
from pydantic import BaseModel, Field

from reqsentinel.config import load_settings
from reqsentinel.llm.base import Budget, StructuredClient
from reqsentinel.llm.gemini import GeminiProvider


class _Probe(BaseModel):
    verdict: str = Field(pattern="^(consistent|inconsistent)$")
    reason: str = Field(min_length=3)


@pytest.mark.live
def test_live_structured_output_and_usage_accounting(tmp_path):
    settings = load_settings()
    settings.fallback_models = []
    settings.max_retries = 1
    settings.max_output_tokens = 2048  # the answer allowance is reserved before the attempt and must fit the 20 000 cap
    provider = GeminiProvider(settings)
    budget = Budget(max_requests=2, max_total_tokens=20_000)
    client = StructuredClient(provider=provider, budget=budget, min_interval_s=0, trace_dir=tmp_path)
    answer = client.call(
        "live_probe", "You check arithmetic in requirement texts. Answer in JSON only.",
        "Rule: the fee is 2% of the amount. Example: an amount of 5000 gives a fee of 100. "
        "Is the example consistent with the rule? Give a one-sentence reason.", _Probe)
    assert answer.verdict == "consistent"
    assert 1 <= budget.requests <= 2 and budget.attempts[-1].outcome == "ok"
    assert budget.observed_tokens > 0 and budget.usage_known  # usage metadata came from the service
    assert provider.fallback_events == [] and client.records[-1].model == settings.model
