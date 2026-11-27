"""Non-live providers. They are for tests and replays only and are always labelled as such in the report."""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from ..errors import LLMError
from ..models import RunMode
from .base import RawResponse, request_hash, usable_trace
from .budget import AttemptLog, Budget

Handler = Callable[[str, str, str], "str | dict"]


class MockProvider:
    """Answers come from a Python callable `(stage, system, prompt) -> dict | str`. Never used for real reports."""

    name = "mock (тестовая заглушка, не LLM)"
    provider_id = "mock"
    mode = RunMode.MOCK

    def __init__(self, handler: Handler, model: str = "mock-model"):
        self.model = model
        self._handler = handler
        self.calls: list[tuple[str, str, str]] = []
        self.limits: list[int | None] = []  # the answer limit each call asked for (None: global)

    def generate(self, *, stage: str, system: str, prompt: str, schema: dict, budget: Budget | None = None,
                 max_tokens: int | None = None) -> RawResponse:
        """Accounts one attempt per call exactly like a live provider, so budget logic is testable offline."""
        if budget is not None:
            budget.reserve(stage)
        self.calls.append((stage, system, prompt))
        self.limits.append(max_tokens)
        try:
            answer = self._handler(stage, system, prompt)
        except LLMError as exc:
            if budget is not None:
                budget.record(AttemptLog(stage, self.model, f"error:{exc.code}", 0.0))
            raise
        text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        if budget is not None:
            budget.record(AttemptLog(stage, self.model, "ok", 0.0, 0, 0, None, 0))
        return RawResponse(text=text, model_version=self.model, prompt_tokens=0, output_tokens=0, total_tokens=0)


class ReplayProvider:
    """Replays the raw answers recorded in a trace directory of an earlier LIVE run.

    A recorded answer is used only when the request (model, system prompt, user prompt) is byte-identical
    to the recorded one; anything else is an error, never a silent substitution.
    """

    mode = RunMode.REPLAY

    def __init__(self, trace_dir: Path):
        self._answers: dict[str, dict] = {}
        self.model = "unknown"
        providers: set[str] = set()
        files = sorted(trace_dir.glob("*.json")) if trace_dir.is_dir() else []
        if not files:
            raise LLMError(f"В каталоге трассировки нет записей: {trace_dir}", "Укажите каталог трассировки живого прогона.")
        for file in files:
            try:
                record = json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue  # a damaged trace file is skipped; the missing answer is reported when it is needed
            if not usable_trace(record):
                continue
            self._answers[record["request_sha256"]] = record
            self.model = record.get("model", self.model)
            providers.add(record.get("provider_id") or "gemini")  # traces written before 4B are Gemini answers
        if not self._answers:
            raise LLMError(
                f"В каталоге {trace_dir} нет пригодных записей живого прогона (файлы повреждены, изменены или относятся к другому режиму).",
                "Укажите каталог трассировки успешного живого прогона или выполните живой прогон заново.",
            )
        if len(providers) > 1:
            raise LLMError(f"В каталоге {trace_dir} смешаны ответы разных провайдеров ({', '.join(sorted(providers))}).",
                           "Replay возможен только для записи одного живого прогона одного провайдера.")
        self.provider_id = providers.pop()  # the recorded provider: its request hashes are the ones to match
        self.name = f"replay записи живого прогона ({trace_dir.name}; провайдер {self.provider_id})"

    def generate(self, *, stage: str, system: str, prompt: str, schema: dict, budget: Budget | None = None,
                 max_tokens: int | None = None) -> RawResponse:
        """No request is sent, so no attempt is charged; replayed usage is reported separately."""
        record = self._answers.get(request_hash(self.model, system, prompt, self.provider_id, max_tokens))
        if record is None:
            raise LLMError(
                f"В записи нет ответа для этапа «{stage}»: запрос отличается от записанного.",
                "Replay возможен только для того же документа, той же версии агента и тех же параметров "
                "(например, REQSENTINEL_REVIEW_BATCH). Выполните живой прогон.",
            )
        usage = record.get("usage") or {}
        return RawResponse(text=record["response_text"], model_version=record.get("model_version"),
                           prompt_tokens=usage.get("prompt"), output_tokens=usage.get("output"),
                           thinking_tokens=usage.get("thinking"), total_tokens=usage.get("total"),
                           cached_tokens=usage.get("cached"), cache_write_tokens=usage.get("cache_write"), attempts=0)
