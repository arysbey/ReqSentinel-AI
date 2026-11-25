"""Live connectivity check (spends quota): .venv/Scripts/python -m pytest tests/test_live.py --run-live

Exactly ONE HTTP request to the configured Gemini model: no retry after 429/503/timeouts, no schema repair, no
fallback, a hard budget of one attempt. It proves that the key works, that the response schema is accepted and that
usage metadata is reported and charged to the budget. If that single request fails, the test fails and nothing is
re-sent: the plan counts the probe as one request, and this file guarantees it.

The live test is skipped without --run-live and never runs in the default suite. The offline tests below run the same
probe set-up against a recorded transport and prove the one-request bound without touching the network.
"""
from __future__ import annotations

import httpx
import pytest
from pydantic import BaseModel, Field

from reqsentinel.config import Settings, load_settings
from reqsentinel.errors import LLMError
from reqsentinel.llm.base import Budget, StructuredClient
from reqsentinel.llm.gemini import GeminiProvider

PROBE_REQUESTS = 1  # the quota plan (docs/LIVE_EVAL_PLAN.md, step 3) books exactly this many


class _Probe(BaseModel):
    verdict: str = Field(pattern="^(consistent|inconsistent)$")
    reason: str = Field(min_length=3)


def probe(settings: Settings, tmp_path, transport: httpx.BaseTransport | None = None):
    """The probe set-up shared by the live test and its offline guard: (answer or error, budget, client, provider)."""
    settings.fallback_models = []
    settings.max_retries = 0  # a failed attempt is not repeated
    settings.max_output_tokens = 2048  # the answer allowance is reserved before the attempt and must fit the 20 000 cap
    provider = GeminiProvider(settings, transport=transport, sleep=lambda _: None)
    budget = Budget(max_requests=PROBE_REQUESTS, max_total_tokens=20_000)
    client = StructuredClient(provider=provider, budget=budget, min_interval_s=0, trace_dir=tmp_path, max_repairs=0)
    try:
        answer = client.call(
            "live_probe", "You check arithmetic in requirement texts. Answer in JSON only.",
            "Rule: the fee is 2% of the amount. Example: an amount of 5000 gives a fee of 100. "
            "Is the example consistent with the rule? Give a one-sentence reason.", _Probe)
    except LLMError as exc:
        answer = exc
    return answer, budget, client, provider


@pytest.mark.live
def test_live_structured_output_and_usage_accounting(tmp_path):
    settings = load_settings()
    answer, budget, client, provider = probe(settings, tmp_path)
    assert not isinstance(answer, LLMError), f"probe failed after its single request: {answer}"
    assert answer.verdict == "consistent"
    assert budget.requests == PROBE_REQUESTS and budget.attempts[-1].outcome == "ok"
    assert budget.observed_tokens > 0 and budget.usage_known  # usage metadata came from the service
    assert provider.fallback_events == [] and client.records[-1].model == settings.model


def _recorded(responses: list[httpx.Response]):
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return responses[min(len(sent), len(responses)) - 1]

    return httpx.MockTransport(handler), sent


def _answer(text: str) -> httpx.Response:
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}],
                                     "usageMetadata": {"promptTokenCount": 40, "candidatesTokenCount": 9, "totalTokenCount": 49}})


def _offline_settings() -> Settings:
    return Settings(api_key="test-key-not-real", min_interval_s=0, max_retries=4, fallback_models=["other-model"])


@pytest.mark.parametrize("responses", [
    [httpx.Response(503, json={"error": {"code": 503, "message": "overloaded", "status": "UNAVAILABLE"}})],
    [httpx.Response(429, json={"error": {"code": 429, "message": "rate", "status": "RESOURCE_EXHAUSTED"}})],
    [_answer('{"verdict": "maybe", "reason": "no"}')],  # schema-invalid: no repair request is sent
    [_answer('{"verdict": "consistent", "reason": "2% of 5000 is 100."}')],
])
def test_the_probe_never_sends_more_than_one_request(tmp_path, responses):
    """Offline guard of the quota plan: whatever the service answers, the probe costs exactly one request."""
    transport, sent = _recorded(responses)
    answer, budget, _, provider = probe(_offline_settings(), tmp_path, transport)
    assert len(sent) == PROBE_REQUESTS and budget.requests == PROBE_REQUESTS
    assert provider.models == [provider.models[0]]  # the fallback list of the settings is ignored by the probe
    if responses[0].status_code == 200 and "consistent" in responses[0].text:
        assert answer.verdict == "consistent"
    else:
        assert isinstance(answer, LLMError)
