"""Google Gemini adapter (REST `generateContent`) with timeouts, bounded retries and quota handling.

The API key travels only in the `x-goog-api-key` header; it is never placed in URLs, logs,
traces or error messages.

Model fallback is explicit: when the configured model stays unavailable (HTTP 5xx, timeouts, exhausted
quota) after the bounded retries, the adapter moves to the next model from `GEMINI_FALLBACK_MODELS`.
Every answer carries the model that actually produced it, and the report lists it per call.
"""
from __future__ import annotations

import random
import re
import time
from collections.abc import Callable

import httpx

from ..config import Settings
from ..errors import (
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

API_ROOT = "https://generativelanguage.googleapis.com/v1beta"
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
MAX_BACKOFF_S = 60.0


class GeminiProvider:
    name = "Google Gemini API"
    provider_id = "gemini"
    mode = RunMode.LIVE

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep, notify: Callable[[str], None] = lambda message: None):
        settings.require_key()
        self.model = settings.model
        self.models = [settings.model, *[name for name in settings.fallback_models if name != settings.model]]
        self._active = 0
        self.answered = 0  # successful answers in this run: after the first one, a rejected key is a stop, not a config error
        self._settings = settings
        self._sleep = sleep
        self._notify = notify
        self.fallback_events: list[dict] = []
        self._client = httpx.Client(
            timeout=httpx.Timeout(settings.timeout_s, connect=20.0),
            headers={"x-goog-api-key": settings.api_key, "Content-Type": "application/json"},
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    @property
    def generation(self) -> dict[str, str | int | None]:
        return {"thinking_level": self._settings.thinking_level, "max_output_tokens": self._settings.max_output_tokens}

    def _body(self, system: str, prompt: str, schema: dict, max_tokens: int | None = None) -> dict:
        generation: dict = {
            "temperature": 0,
            "responseMimeType": "application/json",
            "responseJsonSchema": schema,
            "maxOutputTokens": max_tokens or self._settings.max_output_tokens,
        }
        if self._settings.thinking_level:
            generation["thinkingConfig"] = {"thinkingLevel": self._settings.thinking_level}
        return {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": generation,
        }

    def generate(self, *, stage: str, system: str, prompt: str, schema: dict, budget: Budget | None = None,
                 max_tokens: int | None = None) -> RawResponse:
        budget = budget if budget is not None else Budget(0, 0)
        body = self._body(system, prompt, schema, max_tokens)
        self._limit = max_tokens or self._settings.max_output_tokens
        estimate = estimate_tokens(system, prompt)
        attempts = failed = 0
        failure: LLMError | None = None
        while self._active < len(self.models):
            model = self.models[self._active]
            try:
                response = self._generate_with(model, body, stage, budget, estimate)
            except (LLMUnavailable, LLMQuotaError) as exc:
                if isinstance(exc, LLMAccessLost):
                    raise  # the same key would be rejected by every fallback model
                attempts += getattr(exc, "attempts", 1)
                failed += getattr(exc, "attempts", 1)
                failure = exc
                if self._active + 1 < len(self.models):
                    reason = f"{exc.code} после {getattr(exc, 'attempts', 1)} попыт."
                    self.fallback_events.append({"stage": stage, "from": model, "to": self.models[self._active + 1],
                                                 "reason": reason})
                    self._notify(f"Модель {model} недоступна ({exc.code}); переключение на резервную "
                                 f"{self.models[self._active + 1]}.")
                self._active += 1  # sticky: the rest of the run stays on the model that works
                continue
            response.attempts += attempts
            response.failed_attempts += failed
            return response
        self._active = len(self.models) - 1
        assert failure is not None
        tried = ", ".join(self.models)
        error = type(failure)(f"{failure.message} Перебраны модели: {tried}.", failure.hint)
        error.attempts = attempts  # type: ignore[attr-defined]
        raise error

    def _generate_with(self, model: str, body: dict, stage: str, budget: Budget, estimate: int) -> RawResponse:
        url = f"{API_ROOT}/models/{model}:generateContent"
        attempts = 0
        last_problem = ""
        quota = False
        while True:
            # before every single HTTP attempt: hard attempt cap; soft token cap with the answer allowance reserved
            budget.reserve(stage, estimate, getattr(self, "_limit", self._settings.max_output_tokens))
            attempts += 1
            retry_after: float | None = None
            started = time.monotonic()
            try:
                response = self._client.post(url, json=body)
            except httpx.TimeoutException:
                budget.record(AttemptLog(stage, model, "timeout", round(time.monotonic() - started, 2)))
                last_problem, quota = f"таймаут {self._settings.timeout_s:.0f} с", False
            except httpx.RequestError as exc:  # TransportError and the other request-level failures: charged and retried
                budget.record(AttemptLog(stage, model, "network", round(time.monotonic() - started, 2)))
                last_problem, quota = f"сетевая ошибка ({type(exc).__name__})", False
            else:
                elapsed = round(time.monotonic() - started, 2)
                if response.status_code == 200:
                    try:
                        parsed = self._parse(response, attempts, stage, model)
                    except LLMError as exc:
                        usage = _usage_of(response)  # a rejected answer was still generated and billed
                        budget.record(AttemptLog(stage, model, f"invalid_answer:{exc.code}", elapsed, usage.get("promptTokenCount"),
                                                 usage.get("candidatesTokenCount"), usage.get("thoughtsTokenCount"),
                                                 usage.get("totalTokenCount"), usage.get("cachedContentTokenCount")), estimate)
                        raise
                    budget.record(AttemptLog(stage, model, "ok", elapsed, parsed.prompt_tokens, parsed.output_tokens,
                                             parsed.thinking_tokens, parsed.total_tokens, parsed.cached_tokens), estimate)
                    parsed.failed_attempts = attempts - 1
                    self.answered += 1
                    return parsed
                budget.record(AttemptLog(stage, model, f"http_{response.status_code}", elapsed))
                problem = self._error(response, model)
                if response.status_code not in RETRYABLE_STATUS:
                    raise problem
                if isinstance(problem, LLMQuotaError) and getattr(problem, "daily", False):
                    problem.attempts = attempts  # type: ignore[attr-defined]
                    raise problem
                last_problem, quota = problem.message, isinstance(problem, LLMQuotaError)
                retry_after = getattr(problem, "retry_after", None)
            if attempts > self._settings.max_retries:
                error = (LLMQuotaError if quota else LLMUnavailable)(
                    f"Модель {model} не ответила после {attempts} попыток на этапе «{stage}»: {last_problem}.",
                    "Повторите запуск позже (с --resume уже полученные ответы не запрашиваются заново, но для итогового "
                    "отчёта нужен новый чистый прогон без --resume) или укажите другую модель в GEMINI_MODEL / "
                    "GEMINI_FALLBACK_MODELS.",
                )
                error.attempts = attempts  # type: ignore[attr-defined]
                raise error
            delay = min(MAX_BACKOFF_S, 3.0 * 2 ** (attempts - 1)) + random.uniform(0, 1.0)
            if retry_after is not None:
                delay = min(MAX_BACKOFF_S, max(delay, retry_after + 0.5))
            self._sleep(delay)

    def _parse(self, response: httpx.Response, attempts: int, stage: str, model: str) -> RawResponse:
        try:
            data = response.json()
        except ValueError as exc:
            raise LLMOutputError("Сервис модели вернул ответ, который не является JSON.", "Повторите запуск.") from exc
        feedback = data.get("promptFeedback") or {}
        if feedback.get("blockReason"):
            raise LLMError(
                f"Модель отклонила запрос на этапе «{stage}» (причина: {feedback['blockReason']}).",
                "Проверьте содержимое документа или выберите другую модель.",
            )
        candidates = data.get("candidates") or []
        if not candidates:
            raise LLMOutputError(f"Модель не вернула ни одного варианта ответа на этапе «{stage}».", "Повторите запуск.")
        candidate = candidates[0]
        finish = candidate.get("finishReason")
        parts = (candidate.get("content") or {}).get("parts") or []
        text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
        if finish == "MAX_TOKENS":
            limit = getattr(self, "_limit", self._settings.max_output_tokens)
            error = LLMOutputTruncated(
                f"Ответ модели на этапе «{stage}» обрезан по лимиту длины (maxOutputTokens {limit}; в лимит входят и "
                "размышления модели).",
                "Форма обрезанного ответа записана в diagnostics вызова (без текста ответа). Этапы со своим лимитом "
                "делят работу на части сами; для остальных — REQSENTINEL_MAX_OUTPUT_TOKENS или REQSENTINEL_REVIEW_BATCH.",
            )
            error.diagnostics = _cut_diagnostics(data, text, limit)  # type: ignore[attr-defined]
            raise error
        if finish not in (None, "STOP") and not text:
            raise LLMError(f"Модель завершила ответ с причиной {finish} на этапе «{stage}».", "Повторите запуск.")
        usage = data.get("usageMetadata") or {}
        return RawResponse(
            text=text,
            model=model,
            model_version=data.get("modelVersion"),
            prompt_tokens=usage.get("promptTokenCount"),
            output_tokens=usage.get("candidatesTokenCount"),
            thinking_tokens=usage.get("thoughtsTokenCount"),
            total_tokens=usage.get("totalTokenCount"),
            cached_tokens=usage.get("cachedContentTokenCount"),
            attempts=attempts,
        )

    def _error(self, response: httpx.Response, model: str) -> ReqSentinelError:
        status = response.status_code
        message = ""
        details: list = []
        try:
            error = response.json().get("error", {})
            message = str(error.get("message", ""))
            details = error.get("details") or []
        except (ValueError, AttributeError):
            message = response.text[:200]
        if self._settings.api_key:  # replacing an empty string would insert the marker between every character
            message = message.replace(self._settings.api_key, "<скрыто>")
        message = " ".join(message.split())[:300]
        if (status in (401, 403) or (status == 400 and "API key" in message)) and self.answered:
            return LLMAccessLost(
                f"Сервис Gemini перестал принимать ключ посреди прогона (HTTP {status}): {message}",
                "Полученные ответы сохранены в отчёте со статусом «анализ не завершён». Проверьте ключ в Google AI Studio "
                "и запустите новый чистый прогон: для итогового отчёта ответы прерванного прогона не используются.",
            )
        if status in (401, 403) or (status == 400 and "API key" in message):
            return ConfigError(
                f"Сервис Gemini отклонил ключ (HTTP {status}): {message}",
                "Проверьте GEMINI_API_KEY в .env: ключ должен быть действующим ключом Google AI Studio.",
            )
        if status == 404:  # not a configuration stop: the fallback chain (or the stop logic) decides what happens next
            return LLMUnavailable(
                f"Модель «{model}» не найдена или недоступна для этого ключа (HTTP 404).",
                "Укажите в GEMINI_MODEL доступную модель; список — в Google AI Studio.",
            )
        if status == 429:
            problem = LLMQuotaError(
                f"HTTP 429: превышен лимит запросов к модели {model}. {message}",
                "Дождитесь восстановления квоты бесплатного тарифа или выберите другую модель в GEMINI_MODEL.",
            )
            quota_ids = " ".join(
                str(violation.get("quotaId", "")) for detail in details if isinstance(detail, dict)
                for violation in detail.get("violations", []) if isinstance(violation, dict)
            )
            problem.daily = "PerDay" in quota_ids  # type: ignore[attr-defined]
            problem.retry_after = _retry_delay(details)  # type: ignore[attr-defined]
            return problem
        if status in RETRYABLE_STATUS:
            return LLMUnavailable(f"HTTP {status}: сервис модели временно недоступен. {message}", "Повторите запуск позже.")
        return LLMError(
            f"Сервис Gemini отклонил запрос (HTTP {status}): {message}",
            "Проверьте имя модели и параметры; при ошибке схемы сообщите разработчикам агента.",
        )


def _usage_of(response: httpx.Response) -> dict:
    try:
        data = response.json()
    except ValueError:
        return {}
    usage = data.get("usageMetadata") if isinstance(data, dict) else None
    return usage if isinstance(usage, dict) else {}


def _retry_delay(details: list) -> float | None:
    for detail in details:
        if isinstance(detail, dict) and "retryDelay" in detail:
            match = re.fullmatch(r"(\d+(?:\.\d+)?)s", str(detail["retryDelay"]))
            if match:
                return float(match.group(1))
    return None


def _count(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _cut_diagnostics(data: dict, text: str, limit: int) -> dict:
    """The same safe keys the Anthropic adapter records for a cut answer (stage 5З): no answer or thinking text, only the
    normalised stop reason, the limit, the provider's usage and the answer's shape. Output tokens include thinking, as
    the limit does."""
    usage = data.get("usageMetadata") or {}
    candidates, thoughts = _count(usage.get("candidatesTokenCount")), _count(usage.get("thoughtsTokenCount"))
    output = None if candidates is None and thoughts is None else (candidates or 0) + (thoughts or 0)
    return {"stop_reason": "max_tokens", "provider_reason": "MAX_TOKENS", "max_tokens": limit,
            "input_tokens": _count(usage.get("promptTokenCount")), "output_tokens": output, "thinking_tokens": thoughts,
            "answer": answer_shape(text)}
