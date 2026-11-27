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

__all__ = ["Budget", "Provider", "RawResponse", "StructuredClient", "answer_shape", "load_resume", "provider_id_of",
           "request_hash", "usable_trace"]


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
    cache_write_tokens: int | None = None
    cost_usd: float | None = None  # paid providers: token-based cost estimate of all attempts behind this answer
    attempts: int = 1  # attempts sent to the service for this answer, failed ones included
    failed_attempts: int = 0


LEGACY_HASH_PROVIDERS = (None, "gemini", "mock")  # their request hashes keep the pre-4B form: old traces stay usable


def provider_id_of(provider) -> str:
    """Stable identifier of the service behind a provider object; providers written before 4B were all Gemini."""
    return getattr(provider, "provider_id", None) or "gemini"


class Provider(Protocol):
    """One request → one raw text answer. Transport retries live inside the provider.

    A provider that sends requests must call `budget.reserve()` before EVERY attempt and `budget.record()` after it.
    `provider_id` (gemini | anthropic | mock) is part of every request hash and trace: answers of one service are never
    replayed or resumed as answers of another.
    """

    name: str
    model: str
    mode: RunMode

    def generate(self, *, stage: str, system: str, prompt: str, schema: dict, budget: Budget,
                 max_tokens: int | None = None) -> RawResponse: ...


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

    def call(self, stage: str, system: str, prompt: str, response_model: type[T],
             max_output_tokens: int | None = None) -> T:
        """`max_output_tokens`: this stage's own answer length limit (thinking included) instead of the run's global
        one; it bounds what a runaway answer can cost and is recorded with the call."""
        schema = response_schema(response_model)
        limit = {"max_tokens": max_output_tokens} if max_output_tokens else {}
        current_prompt = prompt
        last_error = ""
        for repair in range(self.max_repairs + 1):
            response = self._cached(system, current_prompt, max_output_tokens)
            started = self.clock()
            if response is None:
                self._pace()
                started = self.clock()
                before = self.budget.requests
                try:
                    response = self.provider.generate(stage=stage, system=system, prompt=current_prompt, schema=schema,
                                                      budget=self.budget, **limit)
                except LLMError as exc:
                    self._last_call = self.clock()
                    attempts = self.budget.requests - before
                    diagnostics = getattr(exc, "diagnostics", None)
                    seen = diagnostics if isinstance(diagnostics, dict) else {}
                    # stage 5Ж: the tokens the failed attempt consumed (provider usage) are on its record, so the per-call
                    # sums agree with the usage summary, which always counted them
                    used_in, used_out = seen.get("input_tokens"), seen.get("output_tokens")
                    used_in = used_in if isinstance(used_in, int) and not isinstance(used_in, bool) else None
                    used_out = used_out if isinstance(used_out, int) and not isinstance(used_out, bool) else None
                    self.records.append(LLMCallRecord(
                        stage=stage, model=self.provider.model, source=self._source(), attempts=attempts,
                        failed_attempts=attempts, duration_s=round(self.clock() - started, 2), repaired=repair > 0,
                        failed=True, error=f"{exc.code}: {exc.message}"[:300], ended_at_s=self._offset(),
                        cost_usd=getattr(exc, "cost_usd", None), max_output_tokens=max_output_tokens,
                        diagnostics=diagnostics if isinstance(diagnostics, dict) else None,
                        prompt_tokens=used_in, output_tokens=used_out,
                        total_tokens=(used_in or 0) + (used_out or 0) if used_in is not None or used_out is not None else None,
                    ))
                    self._trace_failure(stage, system, current_prompt, exc, max_output_tokens)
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
                cached_tokens=response.cached_tokens, cache_write_tokens=response.cache_write_tokens,
                cost_usd=None if response.from_cache else response.cost_usd, repaired=repair > 0,
                response_sha256=hashlib.sha256(response.text.encode("utf-8")).hexdigest(), ended_at_s=self._offset(),
                max_output_tokens=max_output_tokens,
            ))
            try:
                parsed = response_model.model_validate(_load_json(response.text))
            except (ValueError, ValidationError) as exc:
                last_error = _describe(exc)
                self.records[-1].error = f"schema: {last_error}"[:300]
                self._trace(stage, system, current_prompt, response, error=last_error, limit=max_output_tokens)
                feedback = last_error.replace("<", "‹")  # the error text may quote model output: it cannot form a tag
                current_prompt = (
                    f"{prompt}\n\n<validation_feedback>\nYour previous answer was rejected by the schema validator:\n"
                    f"{feedback}\nReturn the complete corrected JSON object only.\n</validation_feedback>"
                )
                continue
            self._trace(stage, system, current_prompt, response, error=None, limit=max_output_tokens)
            return parsed
        raise LLMOutputError(
            f"Модель {self.max_repairs + 1} раз(а) вернула ответ, не прошедший проверку схемы, на этапе «{stage}»: {last_error}",
            "Повторите запуск; если ошибка повторяется, выберите другую модель в GEMINI_MODEL.",
        )

    def _offset(self) -> float | None:
        return None if self.run_started is None else round(self.clock() - self.run_started, 2)

    def _source(self) -> str:
        return {RunMode.LIVE: "live", RunMode.MOCK: "mock", RunMode.REPLAY: "replay"}[self.provider.mode]

    def _cached(self, system: str, prompt: str, limit: int | None = None) -> RawResponse | None:
        """Answer recorded by an earlier, interrupted LIVE run for a byte-identical request (opt-in via --resume).

        Only an answer of the same provider is reused: the provider is part of the hash, and the recorded provider id
        is checked as well, so a Gemini answer can never stand in for an Anthropic one (or the other way round)."""
        current = provider_id_of(self.provider)
        for model in getattr(self.provider, "models", [self.provider.model]):
            record = self.resume.get(request_hash(model, system, prompt, current, limit))
            if record is not None and (record.get("provider_id") or "gemini") == current:
                usage = record.get("usage") or {}
                self.resumed_calls += 1
                return RawResponse(text=record["response_text"], model=model, model_version=record.get("model_version"),
                                   prompt_tokens=usage.get("prompt"), output_tokens=usage.get("output"),
                                   thinking_tokens=usage.get("thinking"), total_tokens=usage.get("total"),
                                   cached_tokens=usage.get("cached"), cache_write_tokens=usage.get("cache_write"),
                                   from_cache=True, attempts=0)
        return None

    def _pace(self) -> None:
        if self.min_interval_s and self._last_call is not None:
            wait = self.min_interval_s - (self.clock() - self._last_call)
            if wait > 0:
                self.sleep(wait)

    def _trace(self, stage: str, system: str, prompt: str, response: RawResponse, error: str | None,
               limit: int | None = None) -> None:
        if self.trace_dir is None:
            return
        self._sequence += 1
        current = provider_id_of(self.provider)
        payload = {
            "sequence": self._sequence, "stage": stage, "mode": str(self.provider.mode), "provider": self.provider.name,
            "provider_id": current,
            "model": response.model or self.provider.model, "model_version": response.model_version,
            "resumed": response.from_cache,
            "request_sha256": request_hash(response.model or self.provider.model, system, prompt, current, limit),
            "max_output_tokens": limit,
            "system": system, "prompt": prompt, "response_text": response.text,
            "response_sha256": hashlib.sha256(response.text.encode("utf-8")).hexdigest(), "validation_error": error,
            "usage": {"prompt": response.prompt_tokens, "output": response.output_tokens,
                      "thinking": response.thinking_tokens, "total": response.total_tokens, "cached": response.cached_tokens,
                      "cache_write": response.cache_write_tokens},
            "cost_usd": None if response.from_cache else response.cost_usd,
            "attempts": response.attempts, "failed_attempts": response.failed_attempts,
        }
        target = self.trace_dir / f"{self._sequence:02d}_{stage}.json"
        try:
            self.trace_dir.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:  # the answer was received and is used; only its record is missing, which is disclosed
            self.trace_problems.append(f"{target.name}: {exc.strerror or exc}")


    def _trace_failure(self, stage: str, system: str, prompt: str, exc: LLMError, limit: int | None) -> None:
        """A failed call leaves a record next to the answers: what was asked (its hash and size, not its text), why it
        failed and the safe diagnostics. It has no answer, so resume, replay and the release check never use it."""
        if self.trace_dir is None:
            return
        self._sequence += 1
        current = provider_id_of(self.provider)
        diagnostics = getattr(exc, "diagnostics", None)
        payload = {
            "sequence": self._sequence, "stage": stage, "mode": str(self.provider.mode), "provider": self.provider.name,
            "provider_id": current, "model": self.provider.model, "failed": True,
            "request_sha256": request_hash(self.provider.model, system, prompt, current, limit),
            "system_chars": len(system), "prompt_chars": len(prompt), "max_output_tokens": limit,
            "error": f"{exc.code}: {exc.message}"[:300], "attempts": getattr(exc, "attempts", None),
            "cost_usd": getattr(exc, "cost_usd", None),
            "diagnostics": diagnostics if isinstance(diagnostics, dict) else None,
        }
        target = self.trace_dir / f"{self._sequence:02d}_{stage}.failed.json"
        try:
            self.trace_dir.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as error:
            self.trace_problems.append(f"{target.name}: {error.strerror or error}")


def answer_shape(text: str) -> dict:
    """The structure of a JSON answer, complete or cut off, without any of its content: length, SHA-256, nesting depth,
    the longest string, and for every top-level list the number of elements and how many repeat an earlier element
    exactly. Enough to tell a runaway list (many repeats) from a long answer or from thinking, and safe to keep."""
    shape: dict = {"chars": len(text), "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                   "complete_json": False, "max_depth": 0, "longest_string": 0, "lists": {}}
    stack: list[str] = []
    in_string = escape = False
    run = 0
    last_key: str | None = None
    key_chars: list[str] | None = None
    list_key: str | None = None
    element: list[str] | None = None
    seen: dict[str, list[str]] = {}
    partial: dict[str, bool] = {}

    def close_element() -> None:
        nonlocal element
        if element is not None and list_key is not None:
            body = "".join(element).strip()
            if body:
                seen.setdefault(list_key, []).append(hashlib.sha256(body.encode("utf-8")).hexdigest())
        element = None

    for char in text:
        if element is not None:
            element.append(char)
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
                shape["longest_string"] = max(shape["longest_string"], run)
                if key_chars is not None:
                    last_key, key_chars = "".join(key_chars)[:40], None
            else:
                run += 1
                if key_chars is not None:
                    key_chars.append(char)
            continue
        if char == '"':
            in_string, run = True, 0
            key_chars = [] if stack == ["{"] else None
            if stack == ["{", "["] and element is None:
                element = ['"']
            continue
        if char in "{[":
            if stack == ["{", "["] and element is None:
                element = [char]
            stack.append(char)
            shape["max_depth"] = max(shape["max_depth"], len(stack))
            if stack == ["{", "["]:
                list_key = last_key or "?"
                seen.setdefault(list_key, [])
            continue
        if char in "}]":
            if stack:
                stack.pop()
            if stack == ["{", "["] and element is not None:
                close_element()
            elif stack == ["{"] and char == "]":
                close_element()
                list_key = None
            continue
        if stack == ["{", "["]:
            if char == ",":
                close_element()
            elif not char.isspace() and element is None:
                element = [char]
    if element is not None and list_key is not None and "".join(element).strip():
        partial[list_key] = True
    for key, digests in seen.items():
        shape["lists"][key] = {"items": len(digests), "distinct": len(set(digests)), "cut_element": partial.get(key, False)}
    try:
        json.loads(text)
    except ValueError:
        pass
    else:
        shape["complete_json"] = True
    return shape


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


USAGE_KEYS = ("prompt", "output", "thinking", "total", "cached", "cache_write")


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
    if record.get("provider_id") is not None and not isinstance(record.get("provider_id"), str):
        return False
    limit = record.get("max_output_tokens")
    if limit is not None and (not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0):
        return False
    recorded = record.get("response_sha256")
    return recorded is None or recorded == hashlib.sha256(text.encode("utf-8")).hexdigest()


def request_hash(model: str, system: str, prompt: str, provider_id: str | None = None,
                 max_tokens: int | None = None) -> str:
    """SHA-256 of the request. Gemini (and offline mocks) keep the original form, so traces written before the
    provider id existed still resume and replay; any other provider is part of the hashed bytes, so a recording of one
    provider can never match a request to another even when model, system and prompt coincide. A stage's own answer
    limit (stage 5Ж) is part of the request too: an answer recorded under one limit never stands in for a request with
    another. Requests without a stage limit keep their earlier hash, so earlier traces still resume and replay."""
    digest = hashlib.sha256()
    parts = (model, system, prompt) if provider_id in LEGACY_HASH_PROVIDERS else (f"provider:{provider_id}", model, system, prompt)
    if max_tokens:
        parts = (f"max_tokens:{int(max_tokens)}", *parts)
    for part in parts:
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
