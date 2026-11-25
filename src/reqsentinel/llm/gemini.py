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
from ..errors import ConfigError, LLMError, LLMOutputError, LLMQuotaError, LLMUnavailable, ReqSentinelError
from ..models import RunMode
from .base import RawResponse

API_ROOT = "https://generativelanguage.googleapis.com/v1beta"
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
MAX_BACKOFF_S = 60.0


class GeminiProvider:
    name = "Google Gemini API"
    mode = RunMode.LIVE

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep, notify: Callable[[str], None] = lambda message: None):
        settings.require_key()
        self.model = settings.model
        self.models = [settings.model, *[name for name in settings.fallback_models if name != settings.model]]
        self._active = 0
        self._settings = settings
        self._sleep = sleep
        self._notify = notify
        self._client = httpx.Client(
            timeout=httpx.Timeout(settings.timeout_s, connect=20.0),
            headers={"x-goog-api-key": settings.api_key, "Content-Type": "application/json"},
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def _body(self, system: str, prompt: str, schema: dict) -> dict:
        generation: dict = {
            "temperature": 0,
            "responseMimeType": "application/json",
            "responseJsonSchema": schema,
            "maxOutputTokens": self._settings.max_output_tokens,
        }
        if self._settings.thinking_level:
            generation["thinkingConfig"] = {"thinkingLevel": self._settings.thinking_level}
        return {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": generation,
        }

    def generate(self, *, stage: str, system: str, prompt: str, schema: dict) -> RawResponse:
        body = self._body(system, prompt, schema)
        attempts = 0
        failure: LLMError | None = None
        while self._active < len(self.models):
            model = self.models[self._active]
            try:
                response = self._generate_with(model, body, stage)
            except (LLMUnavailable, LLMQuotaError) as exc:
                attempts += getattr(exc, "attempts", 1)
                failure = exc
                if self._active + 1 < len(self.models):
                    self._notify(f"Модель {model} недоступна ({exc.code}); переключение на резервную "
                                 f"{self.models[self._active + 1]}.")
                self._active += 1  # sticky: the rest of the run stays on the model that works
                continue
            response.attempts += attempts
            return response
        self._active = len(self.models) - 1
        assert failure is not None
        tried = ", ".join(self.models)
        raise type(failure)(f"{failure.message} Перебраны модели: {tried}.", failure.hint)

    def _generate_with(self, model: str, body: dict, stage: str) -> RawResponse:
        url = f"{API_ROOT}/models/{model}:generateContent"
        attempts = 0
        last_problem = ""
        quota = False
        while True:
            attempts += 1
            retry_after: float | None = None
            try:
                response = self._client.post(url, json=body)
            except httpx.TimeoutException:
                last_problem, quota = f"таймаут {self._settings.timeout_s:.0f} с", False
            except httpx.TransportError as exc:
                last_problem, quota = f"сетевая ошибка ({type(exc).__name__})", False
            else:
                if response.status_code == 200:
                    return self._parse(response, attempts, stage, model)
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
                    "Повторите запуск позже (с --resume уже полученные ответы не запрашиваются заново) или укажите "
                    "другую модель в GEMINI_MODEL / GEMINI_FALLBACK_MODELS. Отчёт не сформирован.",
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
            raise LLMOutputError(
                f"Ответ модели на этапе «{stage}» обрезан по лимиту длины.",
                "Увеличьте REQSENTINEL_MAX_OUTPUT_TOKENS или уменьшите REQSENTINEL_REVIEW_BATCH.",
            )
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
        message = " ".join(message.replace(self._settings.api_key, "<скрыто>").split())[:300]
        if status in (401, 403) or (status == 400 and "API key" in message):
            return ConfigError(
                f"Сервис Gemini отклонил ключ (HTTP {status}): {message}",
                "Проверьте GEMINI_API_KEY в .env: ключ должен быть действующим ключом Google AI Studio.",
            )
        if status == 404:
            return ConfigError(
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


def _retry_delay(details: list) -> float | None:
    for detail in details:
        if isinstance(detail, dict) and "retryDelay" in detail:
            match = re.fullmatch(r"(\d+(?:\.\d+)?)s", str(detail["retryDelay"]))
            if match:
                return float(match.group(1))
    return None
