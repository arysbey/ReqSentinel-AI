"""Request-attempt and token budget, checked before EVERY HTTP attempt (retries and fallbacks included).

Two different guarantees:
- the attempt cap is HARD: an attempt is never sent once `max_requests` attempts have been made;
- the token cap is SOFT (a pre-flight limit): before an attempt the budget reserves the tokens already used plus an
  estimate of the prompt (3 characters per token) plus the largest answer the request allows (`maxOutputTokens`), and
  refuses the attempt if that would pass `max_total_tokens`. The real total can still differ: the prompt estimate is
  approximate and the service may count reasoning tokens outside `maxOutputTokens`. Any overrun is recorded
  (`token_overrun`) and shown in the report; after it no further attempt is sent.

Accounting rules:
- one *attempt* is one request sent to the model service, successful or not; the cap applies to attempts;
- observed tokens come only from the service's own usage metadata; when it is missing the attempt is
  counted as "usage unknown" and a character-based estimate is kept apart, never mixed with observed usage;
- answers reused from an earlier trace (--resume) or replayed from a trace are not attempts and are accounted
  separately by the client.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from ..errors import BudgetExceeded

CHARS_PER_TOKEN_ESTIMATE = 3  # conservative for mixed Russian/English text; used only for the pre-check


def estimate_tokens(*texts: str) -> int:
    return sum(len(text) for text in texts) // CHARS_PER_TOKEN_ESTIMATE + 1


@dataclass
class AttemptLog:
    stage: str
    model: str
    outcome: str  # "ok" or the failure: "http_503", "timeout", "network", ...
    duration_s: float
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    total_tokens: int | None = None
    cached_tokens: int | None = None


def _produced_answer(attempt: AttemptLog) -> bool:
    """An HTTP 200 answer: accepted ("ok") or rejected afterwards (MAX_TOKENS, safety, parse failure)."""
    return attempt.outcome == "ok" or attempt.outcome.startswith("invalid_answer")


@dataclass
class Budget:
    max_requests: int  # HARD cap on attempts; 0 = unlimited
    max_total_tokens: int  # SOFT pre-flight cap on tokens (see the module docstring); 0 = unlimited
    attempts: list[AttemptLog] = field(default_factory=list)
    observed_tokens: int = 0
    estimated_tokens: int = 0  # estimates for successful attempts that returned no usage metadata
    exhausted: bool = False
    cancelled: str | None = None  # why the run was stopped by the user; the next attempt is refused (graceful INCOMPLETE)
    cancel_check: Callable[[], str | None] | None = None  # polled before every attempt (the web UI's "Остановить")

    @property
    def used_tokens(self) -> int:
        return self.observed_tokens + self.estimated_tokens

    @property
    def token_overrun(self) -> int:
        """Tokens above the soft cap after the fact (0 when within the cap or uncapped)."""
        return max(0, self.used_tokens - self.max_total_tokens) if self.max_total_tokens else 0

    @property
    def requests(self) -> int:
        return len(self.attempts)

    @property
    def failed_attempts(self) -> int:
        return sum(attempt.outcome != "ok" for attempt in self.attempts)

    @property
    def usage_known(self) -> bool:
        """False if any attempt that produced an answer (accepted or rejected) came without usage metadata."""
        return all(attempt.total_tokens is not None for attempt in self.attempts if _produced_answer(attempt))

    def reserve(self, stage: str, estimated_prompt_tokens: int = 0, output_allowance: int = 0) -> None:
        """Called immediately before an attempt is sent; raises if the attempt would exceed a cap.

        `output_allowance` is the largest answer the request may produce (maxOutputTokens); reserving it keeps a
        long or reasoning-heavy answer from silently pushing the run past the token cap.
        """
        if not self.cancelled and self.cancel_check is not None:
            self.cancelled = self.cancel_check()
        if self.cancelled:
            self.exhausted = True
            raise BudgetExceeded(f"Анализ остановлен пользователем перед этапом «{stage}»: {self.cancelled}",
                                 "Полученные ответы сохранены; запустите анализ заново, когда будете готовы.")
        if self.max_requests and len(self.attempts) >= self.max_requests:
            self.exhausted = True
            raise BudgetExceeded(
                f"Исчерпан бюджет попыток обращения к модели ({self.max_requests}) на этапе «{stage}». "
                "Новые запросы не отправляются.",
                "Увеличьте REQSENTINEL_MAX_REQUESTS или продолжите позже с --resume: полученные ответы сохранены. Для "
                "итогового отчёта нужен новый чистый прогон без --resume.",
            )
        planned = self.used_tokens + estimated_prompt_tokens + output_allowance
        if self.max_total_tokens and planned > self.max_total_tokens:
            self.exhausted = True
            raise BudgetExceeded(
                f"Бюджет токенов ({self.max_total_tokens}) не позволяет отправить запрос этапа «{stage}» "
                f"(уже израсходовано {self.used_tokens}, запрос ≈{estimated_prompt_tokens}, резерв на ответ {output_allowance}).",
                "Увеличьте REQSENTINEL_MAX_TOTAL_TOKENS, уменьшите REQSENTINEL_MAX_OUTPUT_TOKENS или сократите документ.",
            )

    def record(self, attempt: AttemptLog, estimated_prompt_tokens: int = 0) -> None:
        self.attempts.append(attempt)
        if attempt.total_tokens is not None:
            self.observed_tokens += attempt.total_tokens
        elif _produced_answer(attempt):
            self.estimated_tokens += estimated_prompt_tokens

    # Backwards-compatible helpers for providers that do not account attempts themselves.
    def check(self, stage: str) -> None:
        self.reserve(stage)
