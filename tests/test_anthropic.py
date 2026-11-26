"""Anthropic provider, provider factory and money guard — offline only, through a controlled httpx transport.

Nothing here reaches the network (see conftest: httpx's real transport and every non-loopback socket are refused).
The key used here is a dummy that cannot be mistaken for a real credential.
"""
from __future__ import annotations

import json
import socket
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel, Field

from reqsentinel import cli
from reqsentinel.config import Settings, load_settings
from reqsentinel.errors import (
    EXIT_CONFIG,
    BudgetExceeded,
    ConfigError,
    LLMAccessLost,
    LLMError,
    LLMOutputError,
    LLMQuotaError,
    LLMUnavailable,
)
from reqsentinel.llm import anthropic as anthropic_module
from reqsentinel.llm.anthropic import API_VERSION, AnthropicProvider, wire_schema
from reqsentinel.llm.base import Budget, StructuredClient, load_resume, request_hash
from reqsentinel.llm.cost import CostGuard, TokenUsage, ledger_entries, ledger_total, observed_cost
from reqsentinel.llm.factory import create_provider, paid_guard
from reqsentinel.llm.gemini import GeminiProvider
from reqsentinel.llm.mock import MockProvider, ReplayProvider
from reqsentinel.llm.pricing import PRICES
from reqsentinel.llm.probe import probe_settings, run_probe
from reqsentinel.llm.schema import response_schema
from reqsentinel.models import AnalysisRun, RunPassport
from reqsentinel.pipeline import wire
from reqsentinel.pipeline.run import analyse
from reqsentinel.report.markdown import render_markdown

from .conftest import FIXTURES, cashback_answers

KEY = "test-anthropic-key-7f3a"  # dummy; never shaped like a real credential
LOOKALIKE = "-".join(("sk", "ant", "abcdefghijklmnopqrstuvwxyz"))  # credential-shaped, assembled at run time
MODEL = "claude-sonnet-5-5"
CASHBACK = FIXTURES / "loyalty_cashback.md"


class Answer(BaseModel):
    verdict: str = Field(min_length=3)
    score: float = Field(ge=0, le=1)


def make_settings(tmp_path: Path, **changes) -> Settings:
    values = dict(api_key="", provider="anthropic", anthropic_api_key=KEY, anthropic_model=MODEL, min_interval_s=0,
                  max_retries=2, review_batch_size=4, fallback_models=[], paid_budget_usd=5.0,
                  cost_ledger=tmp_path / "ledger.jsonl", max_output_tokens=8_000)
    values.update(changes)
    return Settings(**values)


def sse(events: list[dict]) -> bytes:
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n" for event in events).encode()


def message_events(text: str, *, stop: str = "end_turn", input_tokens: int = 1000, output_tokens: int = 500,
                   cache_read: int = 0, cache_write: int = 0, details: dict | None = None, stopped: bool = True,
                   final_usage: bool = True) -> list[dict]:
    events = [
        {"type": "message_start", "message": {"id": "msg_test", "type": "message", "role": "assistant", "model": MODEL,
                                              "content": [], "stop_reason": None,
                                              "usage": {"input_tokens": input_tokens, "cache_read_input_tokens": cache_read,
                                                        "cache_creation_input_tokens": cache_write, "output_tokens": 1}}},
        {"type": "ping"},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "not part of the answer"}},
        {"type": "content_block_stop", "index": 0},
        {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
    ]
    middle = len(text) // 2
    events += [{"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": part}}
               for part in (text[:middle], text[middle:]) if part]
    events += [{"type": "content_block_stop", "index": 1},
               {"type": "some_future_event", "detail": "ignored"},
               {"type": "message_delta", "delta": {"stop_reason": stop, "stop_details": details},
                **({"usage": {"output_tokens": output_tokens}} if final_usage else {})}]
    if stopped:
        events.append({"type": "message_stop"})
    return events


def stream(text: str = '{"verdict": "fine", "score": 0.5}', **kwargs) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(message_events(text, **kwargs)))


def error(status: int, kind: str, message: str = "problem", headers: dict | None = None, **details) -> httpx.Response:
    body = {"type": "error", "error": {"type": kind, "message": message, **({"details": details} if details else {})},
            "request_id": "req_test"}
    return httpx.Response(status, json=body, headers=headers or {})


class Recorder:
    """A controlled transport: `answers(n, request)` returns the response to the n-th request, or raises."""

    def __init__(self, answers):
        self.answers = answers
        self.sent: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(request)
        result = self.answers(len(self.sent), request)
        if isinstance(result, Exception):
            raise result
        return result

    def bodies(self) -> list[dict]:
        return [json.loads(request.content) for request in self.sent]


def build(tmp_path, answers, *, max_cost_usd: float = 1.0, **changes):
    recorder = Recorder(answers)
    sleeps: list[float] = []
    provider = create_provider(make_settings(tmp_path, **changes), allow_paid=True, max_cost_usd=max_cost_usd,
                               transport=httpx.MockTransport(recorder), sleep=sleeps.append)
    return provider, recorder, sleeps


def call(provider, budget: Budget | None = None, **kwargs):
    client = StructuredClient(provider=provider, budget=budget or Budget(20, 0), min_interval_s=0, **kwargs)
    return client.call("stage_x", "system text", "prompt text", Answer), client


# ---------------------------------------------------------------------------------------------- request and success

def test_a_streamed_structured_answer_is_parsed_accounted_and_priced(tmp_path):
    provider, recorder, _ = build(tmp_path, lambda n, r: stream(input_tokens=1000, output_tokens=500))
    answer, client = call(provider)
    assert answer == Answer(verdict="fine", score=0.5)
    request = recorder.sent[0]
    assert request.url == httpx.URL("https://api.anthropic.com/v1/messages")
    assert request.headers["x-api-key"] == KEY and request.headers["anthropic-version"] == API_VERSION
    assert KEY not in str(request.url)
    body = recorder.bodies()[0]
    assert body["model"] == MODEL and body["stream"] is True and body["max_tokens"] == 8_000
    assert not {"temperature", "top_p", "top_k", "thinking", "fallbacks"} & body.keys()  # rejected by this API version
    assert body["system"] == [{"type": "text", "text": "system text"}]
    assert body["messages"] == [{"role": "user", "content": "prompt text"}]
    assert body["output_config"]["format"]["type"] == "json_schema" and "effort" not in body["output_config"]
    record = client.records[0]
    assert (record.prompt_tokens, record.output_tokens, record.total_tokens, record.thinking_tokens) == (1000, 500, 1500, None)
    assert record.cost_usd == pytest.approx(1000 * 2 / 1e6 + 500 * 10 / 1e6)
    assert client.model_versions == [MODEL]
    entries = ledger_entries(tmp_path / "ledger.jsonl")
    assert [entry["event"] for entry in entries] == ["reserve", "settle"]
    assert entries[1]["basis"] == "observed" and entries[1]["charged_usd"] == pytest.approx(0.007)
    assert entries[0]["reserved_usd"] > entries[1]["charged_usd"]


def test_effort_and_prompt_cache_are_sent_only_when_configured(tmp_path):
    provider, recorder, _ = build(tmp_path, lambda n, r: stream(cache_read=200, cache_write=300),
                                  anthropic_effort="high", anthropic_prompt_cache="system")
    _, client = call(provider)
    body = recorder.bodies()[0]
    assert body["output_config"]["effort"] == "high"
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert client.records[0].prompt_tokens == 1000 + 200 + 300  # input + cache reads + cache writes
    assert client.records[0].cached_tokens == 200 and client.records[0].cache_write_tokens == 300
    assert provider.generation == {"effort": "high", "max_output_tokens": 8_000, "prompt_cache": "system",
                                   "api_version": API_VERSION}


def test_observed_cost_uses_every_usage_field_without_double_counting_thinking():
    price = PRICES[MODEL]
    usage = TokenUsage(input_tokens=100, cache_creation_tokens=1000, cache_write_5m=1000, cache_write_1h=0,
                       cache_read_tokens=2000, output_tokens=100)
    assert observed_cost(price, usage) == pytest.approx((100 * 2 + 1000 * 2.5 + 2000 * 0.1 + 100 * 10) / 1e6)
    unexplained = TokenUsage(input_tokens=0, cache_creation_tokens=1000, cache_read_tokens=0, output_tokens=0)
    assert observed_cost(price, unexplained) == pytest.approx(1000 * 4.0 / 1e6)  # no TTL breakdown: dearer 1-hour rate


# ---------------------------------------------------------------------------------------------- structured outputs

def test_the_wire_schema_moves_unsupported_constraints_and_the_local_check_still_enforces_them(tmp_path):
    schema = wire_schema(response_schema(Answer))
    assert schema["additionalProperties"] is False
    assert "minLength" not in schema["properties"]["verdict"] and "minLength=3" in schema["properties"]["verdict"]["description"]
    assert "minimum" not in schema["properties"]["score"] and "maximum=1" in schema["properties"]["score"]["description"]
    answers = ['{"verdict": "no", "score": 0.5}', '{"verdict": "fine", "score": 1.5}', '{"verdict": "fine", "score": 0.9}']
    provider, recorder, _ = build(tmp_path, lambda n, r: stream(answers[n - 1]))
    client = StructuredClient(provider=provider, budget=Budget(20, 0), min_interval_s=0, max_repairs=2)
    assert client.call("stage_x", "s", "p", Answer).score == 0.9  # both schema violations were refused locally
    assert len(recorder.sent) == 3 and "validation_feedback" in recorder.bodies()[1]["messages"][0]["content"]


def test_every_wire_schema_of_the_pipeline_converts_within_the_documented_limits():
    for name in ("WireExtraction", "WireReview", "WireSetReview", "WireAcceptanceReview", "WireLogicReview",
                 "WireInterfaceReview", "WireCritique", "WireBaseline"):
        converted = json.dumps(wire_schema(response_schema(getattr(wire, name))))
        for keyword in ('"minLength"', '"minimum"', '"maximum"', '"$ref"', '"oneOf"'):
            assert keyword not in converted, (name, keyword)


@pytest.mark.parametrize("schema, problem", [
    ({"type": "object", "properties": {"a": {"oneOf": [{"type": "string"}, {"type": "null"}]}}}, "oneOf"),
    ({"type": "object", "additionalProperties": {"type": "string"}}, "additionalProperties"),
    ({"type": "object", "properties": {f"p{i}": {"type": "string"} for i in range(25)}}, "необязательных полей 25"),
    ({"type": "object", "properties": {"a": {"$ref": "#/$defs/A"}}}, "$ref"),
    ({"type": "string", "enum": [{"a": 1}]}, "enum"),
])
def test_a_schema_the_api_cannot_express_stops_before_any_request(tmp_path, schema, problem):
    with pytest.raises(ConfigError) as caught:
        wire_schema(schema)
    assert problem in caught.value.message


# ---------------------------------------------------------------------------------------------- bad answers

@pytest.mark.parametrize("text", ["not json at all", "", '{"verdict": "fine"'])
def test_malformed_empty_or_cut_json_is_repaired_once_inside_the_budget(tmp_path, text):
    provider, recorder, _ = build(tmp_path, lambda n, r: stream(text) if n == 1 else stream())
    answer, client = call(provider)
    assert answer.verdict == "fine" and len(recorder.sent) == 2 and client.records[0].error.startswith("schema")


def test_a_truncated_answer_is_an_output_error_charged_by_its_usage_and_not_retried(tmp_path):
    provider, recorder, _ = build(tmp_path, lambda n, r: stream('{"verdict": "fi', stop="max_tokens", output_tokens=8000))
    budget = Budget(20, 0)
    with pytest.raises(LLMOutputError, match="обрезан"):
        call(provider, budget)
    assert len(recorder.sent) == 1 and budget.attempts[0].outcome.startswith("invalid_answer")
    assert provider.cost_guard.observed_usd == pytest.approx(1000 * 2 / 1e6 + 8000 * 10 / 1e6)


def test_a_refusal_is_reported_with_its_category_and_not_retried(tmp_path):
    provider, recorder, _ = build(tmp_path, lambda n, r: stream("{}", stop="refusal", details={"category": "cyber"}))
    with pytest.raises(LLMError, match="refusal, категория cyber") as caught:
        call(provider)
    assert not isinstance(caught.value, (LLMQuotaError, LLMUnavailable)) and len(recorder.sent) == 1


def test_a_complete_json_message_without_streaming_is_accepted(tmp_path):
    message = {"type": "message", "model": MODEL, "content": [{"type": "text", "text": '{"verdict": "fine", "score": 0.1}'}],
               "stop_reason": "end_turn", "usage": {"input_tokens": 10, "output_tokens": 5}}
    provider, _, _ = build(tmp_path, lambda n, r: httpx.Response(200, json=message))
    assert call(provider)[0].score == 0.1


# ---------------------------------------------------------------------------------------------- service errors

@pytest.mark.parametrize("status, kind", [(401, "authentication_error"), (403, "permission_error"),
                                          (402, "billing_error"), (404, "not_found_error"), (400, "invalid_request_error")])
def test_a_rejected_first_request_is_a_configuration_error_without_retry(tmp_path, status, kind):
    provider, recorder, _ = build(tmp_path, lambda n, r: error(status, kind))
    with pytest.raises(ConfigError):
        call(provider)
    assert len(recorder.sent) == 1
    assert ledger_entries(tmp_path / "ledger.jsonl")[-1]["basis"] == "not_billed_assumed"


@pytest.mark.parametrize("status, kind, expected", [(401, "authentication_error", LLMAccessLost),
                                                    (402, "billing_error", LLMQuotaError),
                                                    (404, "not_found_error", LLMUnavailable)])
def test_access_or_credit_lost_mid_run_is_a_stop_that_keeps_the_answers(tmp_path, status, kind, expected):
    provider, recorder, _ = build(tmp_path, lambda n, r: stream() if n == 1 else error(status, kind))
    call(provider)
    with pytest.raises(expected):
        call(provider)
    assert len(recorder.sent) == 2


def test_the_spend_limit_429_is_never_retried(tmp_path):
    spend = error(429, "rate_limit_error", "spend limit", error_code="enforced_spend_limit_reached")
    provider, recorder, sleeps = build(tmp_path, lambda n, r: stream() if n == 1 else spend)
    call(provider)
    with pytest.raises(LLMQuotaError, match="лимит расходов"):
        call(provider)
    assert len(recorder.sent) == 2 and sleeps == []
    provider, recorder, _ = build(tmp_path / "first", lambda n, r: spend)
    with pytest.raises(ConfigError, match="лимит расходов"):
        call(provider)


def test_rate_limits_and_overload_are_retried_with_the_advised_wait_then_succeed(tmp_path):
    answers = [error(429, "rate_limit_error", headers={"retry-after": "7"}), error(529, "overloaded_error"), stream()]
    provider, recorder, sleeps = build(tmp_path, lambda n, r: answers[n - 1])
    answer, client = call(provider)
    assert answer.verdict == "fine" and len(recorder.sent) == 3
    assert sleeps[0] >= 7.5 and len(sleeps) == 2
    assert client.records[0].attempts == 3 and client.records[0].failed_attempts == 2


def test_overload_that_persists_ends_after_the_retry_budget_and_never_switches_model(tmp_path):
    provider, recorder, _ = build(tmp_path, lambda n, r: error(529, "overloaded_error"))
    budget = Budget(20, 0)
    with pytest.raises(LLMUnavailable, match="после 3 попыток"):
        call(provider, budget)
    assert len(recorder.sent) == 3 and {body["model"] for body in recorder.bodies()} == {MODEL}
    assert provider.models == [MODEL] and provider.fallback_events == []


def test_the_should_retry_header_overrides_the_status(tmp_path):
    provider, recorder, _ = build(tmp_path, lambda n, r: error(500, "api_error", headers={"x-should-retry": "false"}))
    with pytest.raises(LLMUnavailable):
        call(provider)
    assert len(recorder.sent) == 1


def test_an_error_event_in_the_stream_is_retried_and_charged_at_its_reservation(tmp_path):
    broken = message_events('{"verdict": "fi', stopped=False, final_usage=False)[:7] + [
        {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}]
    answers = [httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(broken)), stream()]
    provider, recorder, _ = build(tmp_path, lambda n, r: answers[n - 1])
    call(provider)
    settled = [entry for entry in ledger_entries(tmp_path / "ledger.jsonl") if entry["event"] == "settle"]
    assert [entry["basis"] for entry in settled] == ["upper_bound", "observed"]
    assert provider.cost_guard.unknown_upper_usd == pytest.approx(settled[0]["charged_usd"]) and len(recorder.sent) == 2


def test_a_stream_without_message_stop_is_a_failed_attempt_not_a_partial_answer(tmp_path):
    provider, recorder, _ = build(tmp_path, lambda n, r: stream(stopped=False) if n == 1 else stream())
    _, client = call(provider)
    assert len(recorder.sent) == 2 and client.records[0].failed_attempts == 1


class _DroppingStream(httpx.SyncByteStream):
    def __iter__(self):
        yield sse(message_events("x")[:3])
        raise httpx.RemoteProtocolError("peer closed connection")


def test_timeouts_and_dropped_streams_are_charged_as_unknown_and_retried_but_a_refused_connection_is_not(tmp_path):
    answers = [httpx.ReadTimeout("slow"), httpx.Response(200, headers={"content-type": "text/event-stream"},
                                                         stream=_DroppingStream()),
               httpx.ConnectError("refused"), stream()]
    provider, recorder, _ = build(tmp_path, lambda n, r: answers[n - 1], max_retries=3)
    call(provider)
    settled = [entry["basis"] for entry in ledger_entries(tmp_path / "ledger.jsonl") if entry["event"] == "settle"]
    assert settled == ["upper_bound", "upper_bound", "not_billed_assumed", "observed"] and len(recorder.sent) == 4


def test_the_key_is_redacted_from_service_messages(tmp_path):
    provider, _, _ = build(tmp_path, lambda n, r: error(401, "authentication_error", f"invalid x-api-key {KEY} {LOOKALIKE}"))
    with pytest.raises(ConfigError) as caught:
        call(provider)
    assert KEY not in caught.value.message and LOOKALIKE[:10] not in caught.value.message
    assert "<скрыто>" in caught.value.message


# ---------------------------------------------------------------------------------------------- money guard

def test_an_attempt_that_does_not_fit_the_run_limit_is_never_sent(tmp_path):
    provider, recorder, _ = build(tmp_path, lambda n, r: stream(), max_cost_usd=0.081)  # answer reserve 0.08 + input
    budget = Budget(20, 0)
    with pytest.raises(BudgetExceeded, match="Лимит прогона"):
        call(provider, budget)
    assert recorder.sent == [] and budget.exhausted and provider.cost_guard.refused == 1
    assert ledger_entries(tmp_path / "ledger.jsonl") == []


def test_the_cumulative_budget_spans_runs_and_an_interrupted_attempt_counts_as_spent(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    # 0.082 left: one answer (8000 tokens x $10/MTok = 0.08) fits, but not together with its input estimate
    ledger.write_text(json.dumps({"event": "reserve", "id": "crashed", "reserved_usd": 4.918}) + "\n", encoding="utf-8")
    provider, recorder, _ = build(tmp_path, lambda n, r: stream())
    assert provider.cost_guard.spent_before_usd == pytest.approx(4.918)  # never settled: counted in full
    with pytest.raises(BudgetExceeded, match="Общий платный бюджет"):
        call(provider)
    assert recorder.sent == []
    ledger.write_text(json.dumps({"event": "reserve", "id": "x", "reserved_usd": 5.0}) + "\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="исчерпан"):
        build(tmp_path, lambda n, r: stream())


def test_a_damaged_or_unwritable_ledger_stops_paid_requests(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("{not json\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="не читается"):
        build(tmp_path, lambda n, r: stream())
    ledger.unlink()
    provider, recorder, _ = build(tmp_path, lambda n, r: stream())
    ledger.mkdir()  # the ledger can no longer be read back: unknown spending is never taken as zero
    with pytest.raises(BudgetExceeded, match="не отправлен"):
        call(provider)
    with pytest.raises(BudgetExceeded, match="остановлены"):  # and the guard stays closed for the rest of the run
        call(provider)
    assert recorder.sent == []
    ledger.rmdir()


def test_a_reservation_that_cannot_be_written_is_never_followed_by_a_request(tmp_path, monkeypatch):
    from reqsentinel.llm import cost

    provider, recorder, _ = build(tmp_path, lambda n, r: stream())

    def full_disk(path, entry):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(cost, "_append", full_disk)
    with pytest.raises(BudgetExceeded, match="не записывается"):
        call(provider)
    assert recorder.sent == [] and provider.cost_guard.reservations == 0


def test_a_settled_run_reports_its_cost_and_the_ledger_balances(tmp_path):
    provider, _, _ = build(tmp_path, lambda n, r: stream())
    call(provider)
    call(provider)
    summary = provider.cost_guard.summary()
    assert summary["observed_usd"] == pytest.approx(2 * 0.007) and summary["charged_usd"] == pytest.approx(0.014)
    assert summary["open_reservations"] == 0 and summary["reservations"] == 2
    assert ledger_total(tmp_path / "ledger.jsonl") == pytest.approx(0.014)


# ---------------------------------------------------------------------------------------------- factory and settings

def test_paid_execution_is_off_by_default_and_needs_every_explicit_piece(tmp_path):
    settings = make_settings(tmp_path)
    with pytest.raises(ConfigError, match="платные запросы не разрешены"):
        create_provider(settings)
    with pytest.raises(ConfigError, match="лимит стоимости"):
        create_provider(settings, allow_paid=True)
    for bad in (0, -1, float("nan"), float("inf")):
        with pytest.raises(ConfigError):
            create_provider(settings, allow_paid=True, max_cost_usd=bad)
    for budget in (0.0, float("nan"), float("inf")):
        with pytest.raises(ConfigError, match="общий платный бюджет"):
            create_provider(make_settings(tmp_path, paid_budget_usd=budget), allow_paid=True, max_cost_usd=1.0)
    with pytest.raises(ConfigError, match="нет проверенной цены"):
        create_provider(make_settings(tmp_path, anthropic_model="claude-imaginary-9"), allow_paid=True, max_cost_usd=1.0)
    with pytest.raises(ConfigError, match="Не выбрана модель"):
        create_provider(make_settings(tmp_path, anthropic_model=None), allow_paid=True, max_cost_usd=1.0)
    with pytest.raises(ConfigError, match="REQSENTINEL_ANTHROPIC_API_KEY"):
        create_provider(make_settings(tmp_path, anthropic_api_key=""), allow_paid=True, max_cost_usd=1.0)
    with pytest.raises(ConfigError, match="резерв одного ответа"):
        create_provider(make_settings(tmp_path, max_output_tokens=128_000), allow_paid=True, max_cost_usd=1.0)
    assert not (tmp_path / "ledger.jsonl").exists()


def test_gemini_stays_the_default_and_never_falls_back_to_the_paid_provider(tmp_path, monkeypatch):
    monkeypatch.setenv("REQSENTINEL_ANTHROPIC_API_KEY", KEY)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    settings = load_settings()
    assert settings.provider == "gemini" and settings.active_model == "gemini-3.6-flash"
    provider = create_provider(settings, allow_paid=True, max_cost_usd=5.0)
    assert isinstance(provider, GeminiProvider) and not hasattr(provider, "cost_guard")
    assert all(not name.startswith("claude") for name in provider.models)


def test_only_the_project_key_name_is_read_never_the_global_one(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "global-key-must-not-be-used")
    settings = load_settings(provider="anthropic", model=MODEL)
    assert settings.anthropic_api_key == "" and "global-key" not in repr(settings)
    env = tmp_path / "local.env"
    env.write_text(f"ANTHROPIC_API_KEY=global-key-must-not-be-used\nREQSENTINEL_ANTHROPIC_API_KEY={KEY}\n", encoding="utf-8")
    settings = load_settings(env, provider="anthropic", model=MODEL)
    assert settings.anthropic_api_key == KEY and KEY not in repr(settings)


def test_the_model_option_applies_to_the_selected_provider_only(monkeypatch):
    monkeypatch.setenv("REQSENTINEL_ANTHROPIC_MODEL", "claude-opus-5-5")
    gemini = load_settings(model="gemini-3.5-flash-lite")
    assert gemini.model == "gemini-3.5-flash-lite" and gemini.anthropic_model == "claude-opus-5-5"
    claude = load_settings(model=MODEL, provider="anthropic")
    assert claude.anthropic_model == MODEL and claude.model == "gemini-3.6-flash"
    with pytest.raises(ConfigError):
        load_settings(provider="openai")
    with pytest.raises(ConfigError):
        load_settings(provider="anthropic", effort="extreme")


# ---------------------------------------------------------------------------------------------- traces and replay

def test_provider_identity_is_part_of_hashes_traces_and_resume(tmp_path):
    assert request_hash("m", "s", "p") == request_hash("m", "s", "p", "gemini")  # historical hashes unchanged
    assert request_hash("m", "s", "p", "anthropic") != request_hash("m", "s", "p", "gemini")
    provider, _, _ = build(tmp_path, lambda n, r: stream())
    call(provider, trace_dir=tmp_path / "runs" / "run-a")
    trace = json.loads(next((tmp_path / "runs" / "run-a").glob("*.json")).read_text(encoding="utf-8"))
    assert trace["provider_id"] == "anthropic" and trace["model"] == MODEL and trace["cost_usd"] == pytest.approx(0.007)
    assert trace["request_sha256"] == request_hash(MODEL, "system text", "prompt text", "anthropic")
    assert KEY not in json.dumps(trace)

    resumed, recorder, _ = build(tmp_path / "again", lambda n, r: pytest.fail("a resumed answer must not be requested"))
    answer, client = call(resumed, resume=load_resume(tmp_path / "runs"))
    assert answer.verdict == "fine" and client.resumed_calls == 1 and recorder.sent == []


def test_answers_of_one_provider_are_never_resumed_or_replayed_as_another(tmp_path):
    gemini_trace = tmp_path / "runs" / "gemini-run"
    gemini_trace.mkdir(parents=True)
    text = '{"verdict": "gemini said", "score": 0.3}'
    import hashlib
    record = {"sequence": 1, "stage": "stage_x", "mode": "LIVE", "provider": "Google Gemini API", "model": MODEL,
              "request_sha256": request_hash(MODEL, "system text", "prompt text"), "response_text": text,
              "response_sha256": hashlib.sha256(text.encode()).hexdigest(), "validation_error": None, "usage": {}}
    (gemini_trace / "01_stage_x.json").write_text(json.dumps(record), encoding="utf-8")  # same model name, other provider
    provider, recorder, _ = build(tmp_path, lambda n, r: stream())
    answer, client = call(provider, resume=load_resume(tmp_path / "runs"))
    assert answer.verdict == "fine" and client.resumed_calls == 0 and len(recorder.sent) == 1

    record["request_sha256"] = request_hash(MODEL, "system text", "prompt text", "anthropic")  # forged hash, old provider
    (gemini_trace / "01_stage_x.json").write_text(json.dumps(record), encoding="utf-8")
    provider, recorder, _ = build(tmp_path / "b", lambda n, r: stream())
    assert call(provider, resume=load_resume(tmp_path / "runs"))[1].resumed_calls == 0

    replay = ReplayProvider(gemini_trace)
    assert replay.provider_id == "gemini"
    with pytest.raises(LLMError):  # the forged hash is not a Gemini request hash: no silent substitution
        replay.generate(stage="stage_x", system="system text", prompt="prompt text", schema={})
    other = dict(record, provider_id="anthropic", response_text="{}", response_sha256=hashlib.sha256(b"{}").hexdigest())
    (gemini_trace / "02_other.json").write_text(json.dumps(other), encoding="utf-8")
    with pytest.raises(LLMError, match="смешаны ответы разных провайдеров"):
        ReplayProvider(gemini_trace)


def test_an_anthropic_recording_replays_offline(tmp_path):
    provider, _, _ = build(tmp_path, lambda n, r: stream())
    call(provider, trace_dir=tmp_path / "run")
    replay = ReplayProvider(tmp_path / "run")
    assert replay.provider_id == "anthropic" and replay.model == MODEL
    answer, _ = call(replay)
    assert answer.verdict == "fine"


# ---------------------------------------------------------------------------------------------- whole runs

def _pipeline_answers(n, request):
    body = json.loads(request.content)
    properties = body["output_config"]["format"]["schema"]["properties"]
    stage = next(stage for key, stage in (("requirements", "extract"), ("reviews", "review_01"), ("assessments", "set_review"),
                                          ("checks", "set_acceptance"), ("pairs", "set_logic"), ("verdicts", "critic_01"),
                                          ("groups", "consolidate"))
                 if key in properties)
    answer = cashback_answers(stage, body["system"][0]["text"], body["messages"][0]["content"])
    return stream(json.dumps(answer, ensure_ascii=False), input_tokens=3000, output_tokens=800)


def test_a_whole_analysis_through_the_cli_records_provider_cost_and_no_secret(tmp_path, monkeypatch, capsys):
    recorder = Recorder(_pipeline_answers)
    real = AnthropicProvider

    def offline(settings, guard, **kwargs):
        kwargs.update(transport=httpx.MockTransport(recorder), sleep=lambda _: None)
        return real(settings, guard, **kwargs)

    monkeypatch.setattr(anthropic_module, "AnthropicProvider", offline)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("REQSENTINEL_ANTHROPIC_API_KEY", KEY)
    monkeypatch.setenv("REQSENTINEL_PAID_BUDGET_USD", "2")
    monkeypatch.setenv("REQSENTINEL_COST_LEDGER", str(tmp_path / "ledger.jsonl"))
    monkeypatch.setenv("REQSENTINEL_MIN_INTERVAL_S", "0")
    code = cli.main(["review", "--input", str(CASHBACK), "--output", "report.md", "--html-output", "report.html",
                     "--trace-dir", "runs", "--provider", "anthropic", "--model", MODEL, "--effort", "medium",
                     "--allow-paid", "--max-cost-usd", "1.5"])
    assert code in (0, 10)
    run = AnalysisRun.model_validate_json((tmp_path / "report.json").read_text(encoding="utf-8"))
    passport = run.passport
    assert (passport.mode, passport.provider, passport.provider_id, passport.model) == ("LIVE", "Anthropic Claude API",
                                                                                       "anthropic", MODEL)
    assert passport.generation["effort"] == "medium"
    cost = passport.usage.cost
    assert cost.reservations == len(recorder.sent) == passport.usage.fresh_attempts and cost.open_reservations == 0
    assert cost.charged_usd == pytest.approx(len(recorder.sent) * (3000 * 2 + 800 * 10) / 1e6)
    assert ledger_total(tmp_path / "ledger.jsonl") == pytest.approx(cost.charged_usd)
    assert {entry.get("run_id") for entry in ledger_entries(tmp_path / "ledger.jsonl") if entry["event"] == "reserve"} == {passport.run_id}
    markdown = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "Стоимость (оценка по токенам, не счёт провайдера)" in markdown and "effort" in markdown
    produced = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert produced and all(KEY not in path.read_text(encoding="utf-8", errors="replace") for path in produced)
    assert KEY not in capsys.readouterr().err


def test_the_cli_refuses_the_paid_provider_without_explicit_permission(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("REQSENTINEL_ANTHROPIC_API_KEY", KEY)
    monkeypatch.setattr(anthropic_module, "AnthropicProvider", lambda *a, **k: pytest.fail("no provider may be created"))
    for extra in ([], ["--allow-paid"], ["--max-cost-usd", "1"]):
        assert cli.main(["review", "--input", str(CASHBACK), "--output", "r.md", "--provider", "anthropic",
                         "--model", MODEL, *extra]) == EXIT_CONFIG
    assert not (tmp_path / "r.md").exists() and KEY not in capsys.readouterr().err


@pytest.mark.parametrize("answers", [
    [error(529, "overloaded_error")], [error(429, "rate_limit_error", headers={"retry-after": "1"})],
    [httpx.ReadTimeout("slow")], [stream('{"verdict": "maybe"}')], [stream('{"verdict": "consistent", "reason": "ok"}')],
])
def test_the_probe_sends_exactly_one_request_whatever_happens(tmp_path, answers):
    recorder = Recorder(lambda n, r: answers[min(n, len(answers)) - 1])
    settings = probe_settings(make_settings(tmp_path, max_retries=4), 4096)
    provider = create_provider(settings, allow_paid=True, max_cost_usd=0.5, transport=httpx.MockTransport(recorder),
                               sleep=lambda _: pytest.fail("the probe never waits to retry"))
    result = run_probe(provider, tmp_path / "probe")
    assert len(recorder.sent) == 1 and result.budget.requests == 1
    assert recorder.bodies()[0]["max_tokens"] == 4096
    assert result.ok == ("consistent" in answers[0].text if isinstance(answers[0], httpx.Response) and answers[0].status_code == 200 else False)
    assert provider.cost_guard.summary()["open_reservations"] == 0


def test_the_benchmark_shares_one_money_limit_across_documents(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("run_eval", Path(__file__).parents[1] / "eval" / "run_eval.py")
    run_eval = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(run_eval)
    settings = make_settings(tmp_path, max_output_tokens=2_000)
    guard = paid_guard(settings, allow_paid=True, max_cost_usd=0.03)  # room for one or two attempts, not for 2 documents
    recorder = Recorder(lambda n, r: stream('{"requirements_found": 0, "findings": []}', input_tokens=3000, output_tokens=800))
    created = []

    def make_provider(system, split, name):
        provider = create_provider(settings, cost_guard=guard, transport=httpx.MockTransport(recorder), sleep=lambda _: None)
        created.append(provider)
        return provider

    manifest = run_eval.evaluate([("dev", name) for name in sorted(p.stem for p in (run_eval.EVAL / "dev").glob("*.md"))[:3]],
                                 ["baseline"], make_provider, settings, tmp_path / "out",
                                 extra={"provider": "anthropic"}, on_finish=lambda m: m.update(cost=guard.summary()))
    assert all(provider.cost_guard is guard for provider in created)
    assert guard.charged_usd <= 0.03 and guard.refused >= 1 and manifest["stopped"]
    assert manifest["provider"] == "anthropic" and manifest["cost"]["refused_reservations"] >= 1
    predictions = [json.loads(path.read_text(encoding="utf-8")) for path in (tmp_path / "out" / "baseline").glob("*.prediction.json")]
    assert {prediction["provider_id"] for prediction in predictions} == {"anthropic"}


# ---------------------------------------------------------------------------------------------- reports and web

def test_a_historical_result_without_the_new_fields_renders_exactly_as_before():
    run = analyse(CASHBACK, Settings(api_key="", min_interval_s=0, review_batch_size=4, fallback_models=[]),
                  MockProvider(cashback_answers))
    data = json.loads(run.model_dump_json())
    for key in ("provider_id", "generation"):
        data["passport"].pop(key)
    data["passport"]["usage"].pop("cost")
    data["passport"]["usage"].pop("fresh_cache_write_tokens")
    for record in data["llm_calls"]:
        record.pop("cost_usd")
        record.pop("cache_write_tokens")
    old = AnalysisRun.model_validate(data)
    assert old.passport.provider_id is None and old.passport.usage.cost is None
    rendered = render_markdown(old)
    assert "Параметры генерации" not in rendered and "Стоимость" not in rendered and "рассуждение" in rendered
    assert RunPassport.model_validate(data["passport"]).generation is None


def test_the_web_status_is_provider_aware_and_never_exposes_the_key(tmp_path):
    from fastapi.testclient import TestClient

    from reqsentinel.web.app import WebConfig, create_app

    settings = make_settings(tmp_path)
    for allow_paid, max_cost, enabled in ((False, None, False), (True, None, False), (True, 2.0, True)):
        app = create_app(WebConfig(artifacts=tmp_path / "artifacts", settings=settings, allow_live=True,
                                   allow_paid=allow_paid, max_cost_usd=max_cost, trace_dir=None,
                                   allowed_hosts=("testserver",)))
        status = TestClient(app).get("/api/status")
        body = status.json()
        assert body["live"]["enabled"] is enabled and body["provider"] == "anthropic" and body["model"] == MODEL
        assert body["fallback_models"] == [] and "Anthropic" in body["data_notice"]
        assert KEY not in status.text


def test_unit_tests_cannot_reach_the_network():
    with pytest.raises(AssertionError, match="must not"):
        socket.create_connection(("203.0.113.10", 443), timeout=1)
    with pytest.raises(AssertionError, match="must not"):
        socket.getaddrinfo("api.anthropic.com", 443)
    with pytest.raises(AssertionError, match="must not"):
        httpx.get("https://api.anthropic.com/v1/messages")
    assert CostGuard is not None
