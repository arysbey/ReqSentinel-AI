"""Provider-agnostic LLM access: typed structured calls, budgets, pacing, bounded repair, traces."""
from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from ..errors import BudgetExceeded, LLMOutputError
from ..models import LLMCallRecord, RunMode
from .schema import response_schema

T = TypeVar("T", bound=BaseModel)


@dataclass
class RawResponse:
    text: str
    model_version: str | None = None
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    total_tokens: int | None = None
    attempts: int = 1


class Provider(Protocol):
    """One request → one raw text answer. Transport retries live inside the provider."""

    name: str
    model: str
    mode: RunMode

    def generate(self, *, stage: str, system: str, prompt: str, schema: dict) -> RawResponse: ...


@dataclass
class Budget:
    max_requests: int
    max_total_tokens: int
    requests: int = 0
    total_tokens: int = 0
    tokens_known: bool = True

    def check(self, stage: str) -> None:
        if self.max_requests and self.requests >= self.max_requests:
            raise BudgetExceeded(
                f"Исчерпан бюджет запросов к модели ({self.max_requests}) на этапе «{stage}». Прогон остановлен.",
                "Увеличьте REQSENTINEL_MAX_REQUESTS или сократите документ.",
            )
        if self.max_total_tokens and self.total_tokens >= self.max_total_tokens:
            raise BudgetExceeded(
                f"Исчерпан бюджет токенов ({self.max_total_tokens}) на этапе «{stage}». Прогон остановлен.",
                "Увеличьте REQSENTINEL_MAX_TOTAL_TOKENS или сократите документ.",
            )

    def spend(self, response: RawResponse) -> None:
        self.requests += response.attempts
        if response.total_tokens is None:
            self.tokens_known = False
        else:
            self.total_tokens += response.total_tokens


@dataclass
class StructuredClient:
    """Wraps a provider: every call returns a validated pydantic object or raises a typed error."""

    provider: Provider
    budget: Budget
    min_interval_s: float = 0.0
    max_repairs: int = 1
    trace_dir: Path | None = None
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    records: list[LLMCallRecord] = field(default_factory=list)
    model_versions: list[str] = field(default_factory=list)
    _last_call: float | None = None
    _sequence: int = 0

    def call(self, stage: str, system: str, prompt: str, response_model: type[T]) -> T:
        schema = response_schema(response_model)
        current_prompt = prompt
        last_error = ""
        for repair in range(self.max_repairs + 1):
            self.budget.check(stage)
            self._pace()
            started = self.clock()
            response = self.provider.generate(stage=stage, system=system, prompt=current_prompt, schema=schema)
            duration = self.clock() - started
            self._last_call = self.clock()
            self.budget.spend(response)
            if response.model_version and response.model_version not in self.model_versions:
                self.model_versions.append(response.model_version)
            self.records.append(LLMCallRecord(
                stage=stage, model=response.model_version or self.provider.model, attempts=response.attempts,
                duration_s=round(duration, 2), prompt_tokens=response.prompt_tokens, output_tokens=response.output_tokens,
                thinking_tokens=response.thinking_tokens, total_tokens=response.total_tokens, repaired=repair > 0,
            ))
            try:
                parsed = response_model.model_validate(_load_json(response.text))
            except (ValueError, ValidationError) as exc:
                last_error = _describe(exc)
                self._trace(stage, system, current_prompt, response, error=last_error)
                current_prompt = (
                    f"{prompt}\n\n<validation_feedback>\nYour previous answer was rejected by the schema validator:\n"
                    f"{last_error}\nReturn the complete corrected JSON object only.\n</validation_feedback>"
                )
                continue
            self._trace(stage, system, current_prompt, response, error=None)
            return parsed
        raise LLMOutputError(
            f"Модель {self.max_repairs + 1} раз(а) вернула ответ, не прошедший проверку схемы, на этапе «{stage}»: {last_error}",
            "Повторите запуск; если ошибка повторяется, выберите другую модель в GEMINI_MODEL.",
        )

    def _pace(self) -> None:
        if self.min_interval_s and self._last_call is not None:
            wait = self.min_interval_s - (self.clock() - self._last_call)
            if wait > 0:
                self.sleep(wait)

    def _trace(self, stage: str, system: str, prompt: str, response: RawResponse, error: str | None) -> None:
        if self.trace_dir is None:
            return
        self._sequence += 1
        self.trace_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "sequence": self._sequence, "stage": stage, "mode": str(self.provider.mode), "provider": self.provider.name,
            "model": self.provider.model, "model_version": response.model_version,
            "request_sha256": request_hash(self.provider.model, system, prompt),
            "system": system, "prompt": prompt, "response_text": response.text, "validation_error": error,
            "usage": {"prompt": response.prompt_tokens, "output": response.output_tokens,
                      "thinking": response.thinking_tokens, "total": response.total_tokens},
            "attempts": response.attempts,
        }
        target = self.trace_dir / f"{self._sequence:02d}_{stage}.json"
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def request_hash(model: str, system: str, prompt: str) -> str:
    digest = hashlib.sha256()
    for part in (model, system, prompt):
        digest.update(part.encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()


def _load_json(text: str):
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else ""
        cleaned = cleaned.rsplit("```", 1)[0]
    if not cleaned.strip():
        raise ValueError("empty response")
    return json.loads(cleaned)


def _describe(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        problems = [f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}" for error in exc.errors()[:8]]
        return "; ".join(problems)
    return f"invalid JSON ({exc})"[:300]
