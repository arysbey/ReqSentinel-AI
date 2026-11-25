"""Request-attempt and token budget, enforced before EVERY HTTP attempt (retries and fallbacks included).

Accounting rules:
- one *attempt* is one request sent to the model service, successful or not; the cap applies to attempts;
- observed tokens come only from the service's own usage metadata; when it is missing the attempt is
  counted as "usage unknown" and a character-based estimate is kept apart, never mixed with observed usage;
- answers reused from an earlier trace (--resume) or replayed from a trace are not attempts and are accounted
  separately by the client.
"""
from __future__ import annotations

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
    max_requests: int  # hard cap on attempts; 0 = unlimited
    max_total_tokens: int  # hard cap on observed + estimated tokens; 0 = unlimited
    attempts: list[AttemptLog] = field(default_factory=list)
    observed_tokens: int = 0
    estimated_tokens: int = 0  # estimates for successful attempts that returned no usage metadata
    exhausted: bool = False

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

    def reserve(self, stage: str, estimated_prompt_tokens: int = 0) -> None:
        """Called immediately before an attempt is sent; raises if the attempt would exceed a cap."""
        if self.max_requests and len(self.attempts) >= self.max_requests:
            self.exhausted = True
            raise BudgetExceeded(
                f"Исчерпан бюджет попыток обращения к модели ({self.max_requests}) на этапе «{stage}». "
                "Новые запросы не отправляются.",
                "Увеличьте REQSENTINEL_MAX_REQUESTS или продолжите позже с --resume: полученные ответы сохранены.",
            )
        planned = self.observed_tokens + self.estimated_tokens + estimated_prompt_tokens
        if self.max_total_tokens and planned > self.max_total_tokens:
            self.exhausted = True
            raise BudgetExceeded(
                f"Бюджет токенов ({self.max_total_tokens}) не позволяет отправить запрос этапа «{stage}» "
                f"(уже израсходовано {self.observed_tokens + self.estimated_tokens}, запрос ≈{estimated_prompt_tokens}).",
                "Увеличьте REQSENTINEL_MAX_TOTAL_TOKENS или сократите документ.",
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
