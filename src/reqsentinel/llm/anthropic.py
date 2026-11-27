"""Anthropic Claude adapter: the Messages API over HTTPS with server-sent events, native structured outputs, bounded
retries, the run's hard attempt budget and a money guard.

- The key travels only in the `x-api-key` header. It is read only from REQSENTINEL_ANTHROPIC_API_KEY (`config.py`) and
  is never placed in URLs, logs, traces, reports or error messages.
- One model for the whole run: no fallback model, no server-side fallbacks, never a switch to another provider.
- Native structured outputs (`output_config.format`, type `json_schema`). `wire_schema` transforms the pydantic schema
  mechanically: constraints the API cannot express (string lengths, numeric bounds) move into the field description
  and stay enforced by the local pydantic validation in `StructuredClient`; nothing is weakened locally. A construct
  the API would reject, or a schema over its complexity limits, stops the run before any request is sent.
- No sampling parameters (this API version rejects temperature/top_p/top_k); the depth of adaptive thinking is
  `output_config.effort`, recorded in the run passport.
- Streaming: long answers over a non-streaming connection risk idle-connection drops. A stream that ends without
  `message_stop` is a failed attempt, never a partial answer.
- Before every attempt: `Budget.reserve` (attempt cap, token cap) and `CostGuard.reserve` (money). After it: both are
  settled with what the service reported; an attempt with an unknown outcome is charged its whole reservation.
"""
from __future__ import annotations

import json
import random
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

import httpx

from ..config import Settings
from ..errors import (
    BudgetExceeded,
    ConfigError,
    LLMAccessLost,
    LLMError,
    LLMOutputError,
    LLMOutputTruncated,
    LLMQuotaError,
    LLMUnavailable,
    ReqSentinelError,
)
from ..models import RunMode
from .base import RawResponse, answer_shape
from .budget import AttemptLog, Budget, estimate_tokens
from .cost import CostGuard, TokenUsage

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2026-10-21"
RETRYABLE_STATUS = {429, 500, 502, 503, 504, 529}
RETRYABLE_STREAM_ERRORS = {"overloaded_error", "api_error", "rate_limit_error", "timeout_error"}
MAX_BACKOFF_S = 90.0
STREAM_DEADLINE_S = 1200.0  # whole-attempt ceiling on top of the per-read timeout
SECRET_PATTERN = re.compile(r"sk-ant-[A-Za-z0-9_\-]+")

# JSON Schema support of structured outputs (https://platform.claude.com/docs/en/build-with-claude/structured-outputs,
# checked 2026-11-26): these constraints are not supported and are moved into the description.
MOVED_CONSTRAINTS = ("minLength", "maxLength", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
                     "multipleOf", "maxItems", "uniqueItems", "minProperties", "maxProperties")
# These cannot be expressed at all: refusing them keeps the wire schema from silently meaning something else.
REJECTED_KEYWORDS = ("oneOf", "not", "if", "then", "else", "patternProperties", "dependentSchemas", "dependentRequired",
                     "prefixItems", "$ref", "$defs", "definitions")
SUPPORTED_FORMATS = {"date-time", "time", "date", "duration", "email", "hostname", "uri", "ipv4", "ipv6", "uuid"}
MAX_OPTIONAL_PROPERTIES = 24
MAX_UNION_PROPERTIES = 16


class _DeadlineExceeded(Exception):
    pass


class _MalformedStream(Exception):
    pass


def wire_schema(schema: dict) -> dict:
    """The schema sent to the API. Pure and deterministic; raises ConfigError before any request when the schema
    cannot be represented faithfully."""
    counts = {"optional": 0, "union": 0}

    def refuse(path: str, what: str) -> ConfigError:
        return ConfigError(f"Схему ответа нельзя передать в Anthropic structured outputs: {what} ({path}).",
                           "Это ошибка схемы агента, а не документа; запрос не отправлялся.")

    def convert(node, path: str) -> dict:
        if not isinstance(node, dict):
            raise refuse(path, "узел схемы не является объектом")
        out: dict = {}
        moved: list[str] = []
        for key, value in node.items():
            if key in REJECTED_KEYWORDS:
                raise refuse(path, f"ключевое слово {key} не поддерживается")
            if key in MOVED_CONSTRAINTS or (key == "minItems" and value not in (0, 1)) or (
                    key == "format" and value not in SUPPORTED_FORMATS):
                moved.append(f"{key}={json.dumps(value, ensure_ascii=False)}")
            elif key == "properties":
                if not isinstance(value, dict):
                    raise refuse(path, "properties не является объектом")
                out[key] = {name: convert(sub, f"{path}.{name}") for name, sub in value.items()}
            elif key == "items":
                out[key] = convert(value, f"{path}[]")
            elif key in ("anyOf", "allOf"):
                if not isinstance(value, list) or not value:
                    raise refuse(path, f"{key} должен быть непустым списком")
                out[key] = [convert(sub, f"{path}|{index}") for index, sub in enumerate(value)]
            elif key == "additionalProperties":
                if value is not False:
                    raise refuse(path, "объект с произвольными ключами (additionalProperties) не поддерживается")
            elif key in ("enum", "const"):
                options = value if key == "enum" else [value]
                if any(isinstance(option, (dict, list)) for option in options):
                    raise refuse(path, f"{key} со сложными значениями не поддерживается")
                out[key] = value
            else:
                out[key] = value
        if "anyOf" in out and {"type", "properties", "items", "enum", "const"} & out.keys():
            raise refuse(path, "anyOf вместе с type/properties в одном узле не поддерживается")
        if out.get("type") == "object" or "properties" in out:
            out["additionalProperties"] = False
            properties = out.get("properties", {})
            required = set(out.get("required", []))
            counts["optional"] += sum(name not in required for name in properties)
            counts["union"] += sum("anyOf" in sub or isinstance(sub.get("type"), list) for sub in properties.values())
        if moved:
            note = "Constraints checked by the client: " + ", ".join(moved) + "."
            out["description"] = f"{out['description']} {note}" if out.get("description") else note
        return out

    result = convert(schema, "$")
    if counts["optional"] > MAX_OPTIONAL_PROPERTIES or counts["union"] > MAX_UNION_PROPERTIES:
        raise refuse("$", f"необязательных полей {counts['optional']} (предел {MAX_OPTIONAL_PROPERTIES}), полей с "
                          f"объединением типов {counts['union']} (предел {MAX_UNION_PROPERTIES})")
    return result


@dataclass
class _Attempt:
    """What one HTTP attempt produced: an error status, or a (possibly incomplete) streamed message."""

    status: int
    headers: httpx.Headers
    error: dict = field(default_factory=dict)
    error_text: str = ""
    request_id: str | None = None
    started: bool = False  # message_start received: generation began, so the attempt may be billed
    stopped: bool = False  # message_stop received: the message is complete
    model: str | None = None
    texts: dict[int, str] = field(default_factory=dict)
    usage: dict = field(default_factory=dict)
    final_usage: bool = False  # the closing usage report (output tokens) was received
    stop_reason: str | None = None
    stop_details: dict | None = None
    stream_error: dict | None = None
    thinking_chars: int = 0  # length of the thinking the stream showed; the thinking text itself is never kept
    block_types: dict[str, int] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return "".join(self.texts[index] for index in sorted(self.texts))


class AnthropicProvider:
    name = "Anthropic Claude API"
    provider_id = "anthropic"
    mode = RunMode.LIVE

    def __init__(self, settings: Settings, cost_guard: CostGuard, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep, notify: Callable[[str], None] = lambda message: None,
                 clock: Callable[[], float] = time.monotonic):
        settings.require_anthropic_key()
        if not settings.anthropic_model:
            raise ConfigError("Не выбрана модель Anthropic.", "Укажите --model или REQSENTINEL_ANTHROPIC_MODEL.")
        self.model = settings.anthropic_model
        self.models = [self.model]  # no fallback: one model answers the whole run
        self.fallback_events: list[dict] = []  # always empty; kept for the shared usage summary
        self.answered = 0
        self.cost_guard = cost_guard
        self._settings = settings
        self._key = settings.anthropic_api_key
        self._sleep = sleep
        self._notify = notify
        self._clock = clock
        self._client = httpx.Client(
            timeout=httpx.Timeout(settings.timeout_s, connect=20.0),
            headers={"x-api-key": settings.anthropic_api_key, "anthropic-version": API_VERSION,
                     "content-type": "application/json", "accept": "text/event-stream"},
            transport=transport,
        )

    @property
    def generation(self) -> dict[str, str | int | None]:
        return {"effort": self._settings.anthropic_effort, "max_output_tokens": self._settings.max_output_tokens,
                "prompt_cache": self._settings.anthropic_prompt_cache, "api_version": API_VERSION}

    def bind_run(self, run_id: str) -> None:
        self.cost_guard.bind_run(run_id)

    def close(self) -> None:
        self._client.close()

    def body(self, system: str, prompt: str, schema: dict, max_tokens: int | None = None) -> dict:
        block: dict = {"type": "text", "text": system}
        if self._settings.anthropic_prompt_cache == "system":
            block["cache_control"] = {"type": "ephemeral"}  # 5-minute cache of the shared instruction (experiment)
        output: dict = {"format": {"type": "json_schema", "schema": wire_schema(schema)}}
        if self._settings.anthropic_effort:
            output["effort"] = self._settings.anthropic_effort
        return {"model": self.model, "max_tokens": max_tokens or self._settings.max_output_tokens, "stream": True,
                "system": [block],
                "messages": [{"role": "user", "content": prompt}], "output_config": output}

    def generate(self, *, stage: str, system: str, prompt: str, schema: dict, budget: Budget | None = None,
                 max_tokens: int | None = None) -> RawResponse:
        """`max_tokens`: the stage's own answer limit (thinking included); the money reserve of every attempt follows it."""
        budget = budget if budget is not None else Budget(0, 0)
        max_tokens = max_tokens or self._settings.max_output_tokens
        payload = json.dumps(self.body(system, prompt, schema, max_tokens), ensure_ascii=False).encode("utf-8")
        estimate = estimate_tokens(system, prompt)
        caching = self._settings.anthropic_prompt_cache != "off"
        attempts = 0
        charged = 0.0
        last_problem, quota = "", False
        while True:
            budget.reserve(stage, estimate, max_tokens)  # hard attempt cap, soft token cap
            try:
                ticket = self.cost_guard.reserve(stage, len(payload), max_tokens, caching)  # money: written before sending
            except BudgetExceeded:
                budget.exhausted = True
                raise
            attempts += 1
            retry_after: float | None = None
            started = self._clock()
            try:
                result = self._send(payload, started + STREAM_DEADLINE_S)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:  # never reached the service: not billed
                charged += self.cost_guard.settle(ticket, "connect_failed", None, "not_billed")
                budget.record(AttemptLog(stage, self.model, "network", round(self._clock() - started, 2)))
                last_problem, quota = f"нет соединения ({type(exc).__name__})", False
            except (httpx.TimeoutException, _DeadlineExceeded):
                charged += self.cost_guard.settle(ticket, "timeout", None, "unknown")
                budget.record(AttemptLog(stage, self.model, "timeout", round(self._clock() - started, 2)))
                last_problem, quota = f"таймаут ({self._settings.timeout_s:.0f} с без данных или {STREAM_DEADLINE_S:.0f} с всего)", False
            except (httpx.RequestError, _MalformedStream) as exc:  # dropped or corrupted stream: outcome unknown
                charged += self.cost_guard.settle(ticket, "network", None, "unknown")
                budget.record(AttemptLog(stage, self.model, "network", round(self._clock() - started, 2)))
                last_problem, quota = f"обрыв потока ({type(exc).__name__})", False
            else:
                elapsed = round(self._clock() - started, 2)
                if result.status != 200:
                    charged += self.cost_guard.settle(ticket, f"http_{result.status}", None, "not_billed")
                    budget.record(AttemptLog(stage, self.model, f"http_{result.status}", elapsed))
                    problem, retryable, retry_after = self._problem(result)
                    if not retryable:
                        problem.attempts = attempts  # type: ignore[attr-defined]
                        problem.cost_usd = round(charged, 6)  # type: ignore[attr-defined]
                        raise problem
                    last_problem, quota = problem.message, isinstance(problem, LLMQuotaError)
                elif result.stream_error is not None or not result.stopped:
                    usage = _token_usage(result.usage)
                    charged += self.cost_guard.settle(ticket, "stream_error" if result.stream_error else "stream_incomplete",
                                                      usage, "unknown" if result.started else "not_billed")
                    budget.record(AttemptLog(stage, self.model, "stream_error", elapsed))
                    kind = str((result.stream_error or {}).get("type") or "incomplete")
                    message = self._clean(str((result.stream_error or {}).get("message") or "поток закрыт без message_stop"))
                    if result.stream_error is not None and kind not in RETRYABLE_STREAM_ERRORS:
                        error = LLMError(f"Сервис Anthropic прервал ответ на этапе «{stage}» ({kind}): {message}",
                                         "Повторите запуск позже.")
                        error.attempts = attempts  # type: ignore[attr-defined]
                        error.cost_usd = round(charged, 6)  # type: ignore[attr-defined]
                        raise error
                    last_problem, quota = f"ответ прерван ({kind}): {message}", kind == "rate_limit_error"
                else:
                    usage = _token_usage(result.usage)
                    charged += self.cost_guard.settle(ticket, f"answer:{result.stop_reason}", usage,
                                                      "observed" if result.final_usage and usage.complete else "unknown")
                    try:
                        answer = self._answer(result, stage, attempts, usage, max_tokens)
                    except LLMError as exc:  # a refused or truncated answer was still generated and billed
                        budget.record(AttemptLog(stage, self.model, f"invalid_answer:{exc.code}", elapsed,
                                                 *_attempt_tokens(usage, result.final_usage)), estimate)
                        exc.attempts = attempts  # type: ignore[attr-defined]
                        exc.cost_usd = round(charged, 6)  # type: ignore[attr-defined]
                        exc.diagnostics = _diagnostics(result, usage, max_tokens, round(elapsed, 2))  # type: ignore[attr-defined]
                        raise
                    budget.record(AttemptLog(stage, self.model, "ok", elapsed, answer.prompt_tokens, answer.output_tokens,
                                             None, answer.total_tokens, answer.cached_tokens), estimate)
                    answer.failed_attempts = attempts - 1
                    answer.cost_usd = round(charged, 6)
                    self.answered += 1
                    return answer
            if attempts > self._settings.max_retries:
                error = (LLMQuotaError if quota else LLMUnavailable)(
                    f"Модель {self.model} не ответила после {attempts} попыток на этапе «{stage}»: {last_problem}.",
                    "Повторите запуск позже: резервная модель и другой провайдер не подставляются автоматически. Для "
                    "итогового отчёта нужен новый чистый прогон без --resume.",
                )
                error.attempts = attempts  # type: ignore[attr-defined]
                error.cost_usd = round(charged, 6)  # type: ignore[attr-defined]
                raise error
            delay = min(MAX_BACKOFF_S, 3.0 * 2 ** (attempts - 1)) + random.uniform(0, 1.0)
            if retry_after is not None:
                delay = min(MAX_BACKOFF_S, max(delay, retry_after + 0.5))
            self._sleep(delay)

    # ------------------------------------------------------------------ transport

    def _send(self, payload: bytes, deadline: float) -> _Attempt:
        with self._client.stream("POST", API_URL, content=payload) as response:
            result = _Attempt(status=response.status_code, headers=response.headers,
                              request_id=response.headers.get("request-id"))
            if response.status_code != 200:
                raw = response.read()
                try:
                    body = json.loads(raw)
                except ValueError:
                    body = None
                if isinstance(body, dict):
                    result.error = body.get("error") if isinstance(body.get("error"), dict) else {}
                    result.request_id = result.request_id or body.get("request_id")
                else:
                    result.error_text = raw.decode("utf-8", "replace")[:200]
                return result
            if "text/event-stream" not in response.headers.get("content-type", ""):
                try:  # a complete JSON message (a proxy may buffer the stream): same rules as a finished stream
                    _apply_message(result, json.loads(response.read()))
                except ValueError as exc:
                    raise _MalformedStream("ответ не является JSON") from exc
                return result
            for event in _events(response.iter_lines()):
                if self._clock() > deadline:
                    raise _DeadlineExceeded
                _apply_event(result, event)
                if result.stream_error is not None:
                    break
            return result

    # ------------------------------------------------------------------ interpretation

    def _answer(self, result: _Attempt, stage: str, attempts: int, usage: TokenUsage, limit: int) -> RawResponse:
        reason = result.stop_reason
        if reason == "refusal":
            category = (result.stop_details or {}).get("category")
            raise LLMError(
                f"Модель отказалась отвечать на этапе «{stage}» (stop_reason refusal"
                + (f", категория {category}" if category else "") + "). Ответ не использован.",
                "Повтор того же запроса, скорее всего, даст тот же отказ; см. docs/LIVE_EVAL_PLAN.md, этап B.")
        if reason == "max_tokens":
            raise LLMOutputTruncated(
                f"Ответ модели на этапе «{stage}» обрезан по лимиту длины (max_tokens {limit}; в лимит входят и "
                "размышления модели).",
                "Форма обрезанного ответа записана в diagnostics вызова (без текста ответа). Этапы со своим лимитом "
                "делят работу на части сами; для остальных — REQSENTINEL_MAX_OUTPUT_TOKENS или REQSENTINEL_REVIEW_BATCH.")
        if reason == "model_context_window_exceeded":
            raise LLMOutputError(f"Ответ модели на этапе «{stage}» остановлен: исчерпано контекстное окно модели.",
                                 "Сократите документ или пакет проверки.")
        if reason != "end_turn":
            raise LLMError(f"Модель завершила ответ с причиной {reason} на этапе «{stage}».", "Повторите запуск.")
        prompt_tokens, output_tokens, total = (None, None, None)
        if result.final_usage:
            prompt_tokens, output_tokens = usage.prompt_total, usage.output_tokens
            total = prompt_tokens + output_tokens if prompt_tokens is not None and output_tokens is not None else None
        return RawResponse(text=result.text, model=self.model, model_version=result.model, prompt_tokens=prompt_tokens,
                           output_tokens=output_tokens, thinking_tokens=None, total_tokens=total,
                           cached_tokens=usage.cache_read_tokens if result.final_usage else None,
                           cache_write_tokens=usage.cache_creation_tokens if result.final_usage else None,
                           attempts=attempts)

    def _problem(self, result: _Attempt) -> tuple[ReqSentinelError, bool, float | None]:
        """(error, retry?, seconds to wait) for an HTTP error status."""
        status = result.status
        error = result.error or {}
        kind = str(error.get("type") or "")
        message = self._clean(str(error.get("message") or result.error_text))
        details = error.get("details") if isinstance(error.get("details"), dict) else {}
        code = str(details.get("error_code") or "")
        where = f" (request-id {result.request_id})" if result.request_id else ""
        retry_after = _seconds(result.headers.get("retry-after"))
        console = "Проверьте ключ, организацию и баланс в консоли Anthropic; платёжные действия выполняет только пользователь."
        if status in (401, 403) or kind in ("authentication_error", "permission_error"):
            if self.answered:
                return LLMAccessLost(f"Сервис Anthropic перестал принимать ключ посреди прогона (HTTP {status}): {message}{where}",
                                     "Полученные ответы сохранены в отчёте со статусом «анализ не завершён». " + console), False, None
            return ConfigError(f"Сервис Anthropic отклонил ключ или доступ (HTTP {status}): {message}{where}", console), False, None
        if status == 402 or kind == "billing_error":
            text = f"Сервис Anthropic отклонил запрос из-за оплаты (HTTP {status}): {message}{where}"
            if self.answered:
                return LLMQuotaError(text, "Полученные ответы сохранены. " + console), False, None
            return ConfigError(text, console), False, None
        if (status == 429 and code == "enforced_spend_limit_reached") or (status == 400 and "usage limit" in message.lower()):
            text = f"Достигнут лимит расходов организации Anthropic (HTTP {status}): {message}{where}"
            if self.answered:
                return LLMQuotaError(text, "Повторы не помогут до снятия лимита. " + console), False, None
            return ConfigError(text, console), False, None
        if status == 404 or kind == "not_found_error":
            text = f"Модель «{self.model}» не найдена или недоступна для этого ключа (HTTP {status}): {message}{where}"
            if self.answered:
                return LLMUnavailable(text, "Полученные ответы сохранены; другая модель не подставляется."), False, None
            return ConfigError(text, "Укажите доступную модель в --model или REQSENTINEL_ANTHROPIC_MODEL."), False, None
        if status == 400 or kind == "invalid_request_error":
            text = f"Сервис Anthropic отклонил запрос (HTTP {status}): {message}{where}"
            if self.answered:
                return LLMError(text, "Этап отмечен как невыполненный; проверьте размер документа и параметры."), False, None
            return ConfigError(text, "Проверьте модель, REQSENTINEL_ANTHROPIC_EFFORT и REQSENTINEL_MAX_OUTPUT_TOKENS. "
                                     "Запрос, отклонённый с HTTP 400, не тарифицируется."), False, None
        if status == 413:
            return LLMError(f"Запрос слишком велик для сервиса Anthropic (HTTP 413){where}.",
                            "Сократите документ или пакет проверки."), False, None
        retryable = status in RETRYABLE_STATUS
        header = (result.headers.get("x-should-retry") or "").strip().lower()
        if header in ("true", "false"):
            retryable = header == "true"
        if status == 429:
            problem: ReqSentinelError = LLMQuotaError(f"HTTP 429: превышен лимит скорости запросов к {self.model}. {message}{where}",
                                                      "Дождитесь сброса лимита скорости и повторите запуск.")
        elif status >= 500:
            problem = LLMUnavailable(f"HTTP {status}: сервис Anthropic временно недоступен ({kind or 'ошибка сервиса'}). "
                                     f"{message}{where}", "Повторите запуск позже.")
        else:
            problem = LLMError(f"Сервис Anthropic отклонил запрос (HTTP {status}): {message}{where}", "Повторите запуск.")
        return problem, retryable, retry_after

    def _clean(self, text: str) -> str:
        if self._key:
            text = text.replace(self._key, "<скрыто>")
        return " ".join(SECRET_PATTERN.sub("<скрыто>", text).split())[:300]


# ---------------------------------------------------------------------- stream parsing (pure functions)

def _events(lines: Iterator[str]) -> Iterator[dict]:
    """Server-sent events → decoded `data` objects. Comments and `event:` lines are ignored: `data.type` decides."""
    data: list[str] = []
    for line in lines:
        if line == "":
            if data:
                yield _decode("\n".join(data))
                data = []
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        if name == "data":
            data.append(value[1:] if value.startswith(" ") else value)
    if data:
        yield _decode("\n".join(data))


def _decode(text: str) -> dict:
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise _MalformedStream("событие потока не является JSON") from exc
    if not isinstance(value, dict):
        raise _MalformedStream("событие потока не является объектом")
    return value


def _merge_usage(target: dict, source) -> None:
    if isinstance(source, dict):
        target.update({key: value for key, value in source.items() if value is not None})


def _apply_event(result: _Attempt, event: dict) -> None:
    kind = event.get("type")
    if kind == "message_start":
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        result.started = True
        result.model = message.get("model") if isinstance(message.get("model"), str) else None
        _merge_usage(result.usage, message.get("usage"))
    elif kind == "content_block_start":
        block = event.get("content_block") if isinstance(event.get("content_block"), dict) else {}
        name = str(block.get("type") or "unknown")[:30]
        result.block_types[name] = result.block_types.get(name, 0) + 1
        if block.get("type") == "text":
            result.texts[int(event.get("index", 0))] = str(block.get("text") or "")
    elif kind == "content_block_delta":
        delta = event.get("delta") if isinstance(event.get("delta"), dict) else {}
        if delta.get("type") == "text_delta":  # thinking and signature deltas are not part of the answer
            index = int(event.get("index", 0))
            result.texts[index] = result.texts.get(index, "") + str(delta.get("text") or "")
        elif delta.get("type") == "thinking_delta":  # only its length is kept, for the diagnostics of a cut answer
            result.thinking_chars += len(str(delta.get("thinking") or ""))
    elif kind == "message_delta":
        delta = event.get("delta") if isinstance(event.get("delta"), dict) else {}
        if delta.get("stop_reason"):
            result.stop_reason = str(delta["stop_reason"])
        details = delta.get("stop_details") or event.get("stop_details")
        if isinstance(details, dict):
            result.stop_details = details
        if isinstance(event.get("usage"), dict):
            _merge_usage(result.usage, event["usage"])
            result.final_usage = result.final_usage or "output_tokens" in event["usage"]
    elif kind == "message_stop":
        result.stopped = True
    elif kind == "error":
        result.stream_error = event.get("error") if isinstance(event.get("error"), dict) else {"type": "unknown"}
    # "ping" and event types added later are ignored, as the API documentation asks


def _apply_message(result: _Attempt, message) -> None:
    if not isinstance(message, dict) or message.get("type") != "message":
        raise ValueError("not a message")
    result.started = result.stopped = True
    result.model = message.get("model") if isinstance(message.get("model"), str) else None
    for index, block in enumerate(message.get("content") or []):
        if not isinstance(block, dict):
            continue
        name = str(block.get("type") or "unknown")[:30]
        result.block_types[name] = result.block_types.get(name, 0) + 1
        if block.get("type") == "text":
            result.texts[index] = str(block.get("text") or "")
        elif block.get("type") == "thinking":
            result.thinking_chars += len(str(block.get("thinking") or ""))
    result.stop_reason = message.get("stop_reason")
    result.stop_details = message.get("stop_details") if isinstance(message.get("stop_details"), dict) else None
    _merge_usage(result.usage, message.get("usage"))
    result.final_usage = "output_tokens" in result.usage


def _diagnostics(result: _Attempt, usage: TokenUsage, limit: int, seconds: float) -> dict:
    """Safe facts about a refused or cut answer: no answer text and no thinking text, only sizes and structure."""
    return {"stop_reason": result.stop_reason, "provider_reason": result.stop_reason, "max_tokens": limit,
            "seconds": seconds,
            "input_tokens": usage.prompt_total if result.final_usage else None,
            "output_tokens": usage.output_tokens if result.final_usage else None,
            "thinking_chars": result.thinking_chars, "blocks": dict(result.block_types),
            "answer": answer_shape(result.text)}


def _token_usage(usage: dict) -> TokenUsage:
    def count(value) -> int | None:
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None

    written = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
    return TokenUsage(input_tokens=count(usage.get("input_tokens")),
                      cache_creation_tokens=count(usage.get("cache_creation_input_tokens")),
                      cache_write_5m=count(written.get("ephemeral_5m_input_tokens")),
                      cache_write_1h=count(written.get("ephemeral_1h_input_tokens")),
                      cache_read_tokens=count(usage.get("cache_read_input_tokens")),
                      output_tokens=count(usage.get("output_tokens")))


def _attempt_tokens(usage: TokenUsage, final: bool) -> tuple:
    """(prompt, output, thinking, total, cached) for the budget log; unknown unless the final usage arrived."""
    if not final or not usage.complete:
        return None, None, None, None, None
    prompt = usage.prompt_total
    return prompt, usage.output_tokens, None, (prompt or 0) + (usage.output_tokens or 0), usage.cache_read_tokens


def _seconds(value: str | None) -> float | None:
    try:
        seconds = float(value) if value is not None else None
    except ValueError:
        return None
    return seconds if seconds is not None and 0 <= seconds < 86_400 else None
