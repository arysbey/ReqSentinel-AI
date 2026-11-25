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

from ..errors import LLMError, LLMOutputError
from ..models import LLMCallRecord, RunMode
from .budget import Budget
from .schema import response_schema

T = TypeVar("T", bound=BaseModel)

__all__ = ["Budget", "Provider", "RawResponse", "StructuredClient", "load_resume", "request_hash", "usable_trace"]


@dataclass
class RawResponse:
    text: str
    model: str | None = None
    model_version: str | None = None
    from_cache: bool = False
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    total_tokens: int | None = None
    cached_tokens: int | None = None
    attempts: int = 1  # attempts sent to the service for this answer, failed ones included
    failed_attempts: int = 0


class Provider(Protocol):
    """One request → one raw text answer. Transport retries live inside the provider.

    A provider that sends requests must call `budget.reserve()` before EVERY attempt and `budget.record()` after it.
    """

    name: str
    model: str
    mode: RunMode

    def generate(self, *, stage: str, system: str, prompt: str, schema: dict, budget: Budget) -> RawResponse: ...


@dataclass
class StructuredClient:
    """Wraps a provider: every call returns a validated pydantic object or raises a typed error."""

    provider: Provider
    budget: Budget
    min_interval_s: float = 0.0
    max_repairs: int = 1
    trace_dir: Path | None = None
    resume: dict[str, dict] = field(default_factory=dict)
    resumed_calls: int = 0
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    records: list[LLMCallRecord] = field(default_factory=list)
    model_versions: list[str] = field(default_factory=list)
    trace_problems: list[str] = field(default_factory=list)  # a trace that could not be written never stops the analysis
    run_started: float | None = None  # `clock` value at the start of the run: each call records when it ended
    _last_call: float | None = None
    _sequence: int = 0

    def call(self, stage: str, system: str, prompt: str, response_model: type[T]) -> T:
        schema = response_schema(response_model)
        current_prompt = prompt
        last_error = ""
        for repair in range(self.max_repairs + 1):
            response = self._cached(system, current_prompt)
            started = self.clock()
            if response is None:
                self._pace()
                started = self.clock()
                before = self.budget.requests
                try:
                    response = self.provider.generate(stage=stage, system=system, prompt=current_prompt, schema=schema,
                                                      budget=self.budget)
                except LLMError as exc:
                    self._last_call = self.clock()
                    attempts = self.budget.requests - before
                    self.records.append(LLMCallRecord(
                        stage=stage, model=self.provider.model, source=self._source(), attempts=attempts,
                        failed_attempts=attempts, duration_s=round(self.clock() - started, 2), repaired=repair > 0,
                        failed=True, error=f"{exc.code}: {exc.message}"[:300], ended_at_s=self._offset(),
                    ))
                    raise
                self._last_call = self.clock()
            duration = self.clock() - started
            used = response.model or self.provider.model
            if used not in self.model_versions:
                self.model_versions.append(used)
            self.records.append(LLMCallRecord(
                stage=stage, model=used, source="resumed" if response.from_cache else self._source(),
                attempts=0 if response.from_cache else response.attempts,
                failed_attempts=0 if response.from_cache else response.failed_attempts, resumed=response.from_cache,
                duration_s=round(duration, 2), prompt_tokens=response.prompt_tokens, output_tokens=response.output_tokens,
                thinking_tokens=response.thinking_tokens, total_tokens=response.total_tokens,
                cached_tokens=response.cached_tokens, repaired=repair > 0,
                response_sha256=hashlib.sha256(response.text.encode("utf-8")).hexdigest(), ended_at_s=self._offset(),
            ))
            try:
                parsed = response_model.model_validate(_load_json(response.text))
            except (ValueError, ValidationError) as exc:
                last_error = _describe(exc)
                self.records[-1].error = f"schema: {last_error}"[:300]
                self._trace(stage, system, current_prompt, response, error=last_error)
                feedback = last_error.replace("<", "‹")  # the error text may quote model output: it cannot form a tag
                current_prompt = (
                    f"{prompt}\n\n<validation_feedback>\nYour previous answer was rejected by the schema validator:\n"
                    f"{feedback}\nReturn the complete corrected JSON object only.\n</validation_feedback>"
                )
                continue
            self._trace(stage, system, current_prompt, response, error=None)
            return parsed
        raise LLMOutputError(
            f"Модель {self.max_repairs + 1} раз(а) вернула ответ, не прошедший проверку схемы, на этапе «{stage}»: {last_error}",
            "Повторите запуск; если ошибка повторяется, выберите другую модель в GEMINI_MODEL.",
        )

    def _offset(self) -> float | None:
        return None if self.run_started is None else round(self.clock() - self.run_started, 2)

    def _source(self) -> str:
        return {RunMode.LIVE: "live", RunMode.MOCK: "mock", RunMode.REPLAY: "replay"}[self.provider.mode]

    def _cached(self, system: str, prompt: str) -> RawResponse | None:
        """Answer recorded by an earlier, interrupted LIVE run for a byte-identical request (opt-in via --resume)."""
        for model in getattr(self.provider, "models", [self.provider.model]):
            record = self.resume.get(request_hash(model, system, prompt))
            if record is not None:
                usage = record.get("usage") or {}
                self.resumed_calls += 1
                return RawResponse(text=record["response_text"], model=model, model_version=record.get("model_version"),
                                   prompt_tokens=usage.get("prompt"), output_tokens=usage.get("output"),
                                   thinking_tokens=usage.get("thinking"), total_tokens=usage.get("total"),
                                   cached_tokens=usage.get("cached"), from_cache=True, attempts=0)
        return None

    def _pace(self) -> None:
        if self.min_interval_s and self._last_call is not None:
            wait = self.min_interval_s - (self.clock() - self._last_call)
            if wait > 0:
                self.sleep(wait)

    def _trace(self, stage: str, system: str, prompt: str, response: RawResponse, error: str | None) -> None:
        if self.trace_dir is None:
            return
        self._sequence += 1
        payload = {
            "sequence": self._sequence, "stage": stage, "mode": str(self.provider.mode), "provider": self.provider.name,
            "model": response.model or self.provider.model, "model_version": response.model_version,
            "resumed": response.from_cache,
            "request_sha256": request_hash(response.model or self.provider.model, system, prompt),
            "system": system, "prompt": prompt, "response_text": response.text,
            "response_sha256": hashlib.sha256(response.text.encode("utf-8")).hexdigest(), "validation_error": error,
            "usage": {"prompt": response.prompt_tokens, "output": response.output_tokens,
                      "thinking": response.thinking_tokens, "total": response.total_tokens, "cached": response.cached_tokens},
            "attempts": response.attempts, "failed_attempts": response.failed_attempts,
        }
        target = self.trace_dir / f"{self._sequence:02d}_{stage}.json"
        try:
            self.trace_dir.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:  # the answer was received and is used; only its record is missing, which is disclosed
            self.trace_problems.append(f"{target.name}: {exc.strerror or exc}")


def load_resume(trace_root: Path) -> dict[str, dict]:
    """Index validated LIVE answers of all earlier runs under a trace directory by request hash."""
    answers: dict[str, dict] = {}
    for file in sorted(trace_root.glob("*/*.json")) if trace_root.is_dir() else []:
        try:
            record = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if usable_trace(record):
            answers[record["request_sha256"]] = record
    return answers


USAGE_KEYS = ("prompt", "output", "thinking", "total", "cached")


def usable_trace(record) -> bool:
    """A recorded LIVE answer that passed validation, whose text still matches its recorded hash and whose metadata has
    the shape the run writes (a damaged usage block is refused here instead of crashing the resumed run)."""
    if not isinstance(record, dict) or record.get("mode") != str(RunMode.LIVE) or record.get("validation_error"):
        return False
    text = record.get("response_text")
    if not isinstance(text, str) or not text or not isinstance(record.get("request_sha256"), str):
        return False
    usage = record.get("usage")
    if usage is not None and (not isinstance(usage, dict) or any(
            not (usage.get(key) is None or (isinstance(usage.get(key), int) and not isinstance(usage.get(key), bool)
                                             and usage.get(key) >= 0)) for key in USAGE_KEYS)):
        return False
    if record.get("model_version") is not None and not isinstance(record.get("model_version"), str):
        return False
    recorded = record.get("response_sha256")
    return recorded is None or recorded == hashlib.sha256(text.encode("utf-8")).hexdigest()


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
