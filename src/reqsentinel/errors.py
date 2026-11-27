"""Typed failures with Russian diagnostics and stable process exit codes."""
from __future__ import annotations

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_INPUT = 3
EXIT_CONFIG = 4
EXIT_LLM = 5
EXIT_OUTPUT = 6
EXIT_INCOMPLETE = 10


class ReqSentinelError(Exception):
    """Base class: `message` is shown to the user in Russian, `hint` says what to do next."""

    exit_code = 1
    code = "ERROR"

    def __init__(self, message: str, hint: str | None = None):
        super().__init__(message)
        self.message = message
        self.hint = hint

    def render(self) -> str:
        text = f"[{self.code}] {self.message}"
        return f"{text}\nЧто сделать: {self.hint}" if self.hint else text


class InputError(ReqSentinelError):
    exit_code = EXIT_INPUT
    code = "INPUT"


class InputNotFound(InputError):
    code = "INPUT_NOT_FOUND"


class UnsupportedFormat(InputError):
    code = "INPUT_UNSUPPORTED_FORMAT"


class EmptyDocument(InputError):
    code = "INPUT_EMPTY"


class EncodingFailure(InputError):
    code = "INPUT_ENCODING"


class CorruptedDocument(InputError):
    code = "INPUT_CORRUPTED"


class ProtectedDocument(InputError):
    code = "INPUT_PASSWORD_PROTECTED"


class NoExtractableText(InputError):
    code = "INPUT_NO_TEXT"


class InputTooLarge(InputError):
    code = "INPUT_TOO_LARGE"


class ConfigError(ReqSentinelError):
    exit_code = EXIT_CONFIG
    code = "CONFIG"


class LLMError(ReqSentinelError):
    exit_code = EXIT_LLM
    code = "LLM"


class LLMQuotaError(LLMError):
    code = "LLM_QUOTA"


class LLMUnavailable(LLMError):
    code = "LLM_UNAVAILABLE"


class LLMAccessLost(LLMUnavailable):
    """The service rejected the key (HTTP 401/403) after it had already answered in this run. On the first request a
    rejected key is a configuration error (exit 4, nothing to save); in the middle of a run it is a stop like quota
    exhaustion, so the answers already paid for end up in an INCOMPLETE report instead of being lost."""

    code = "LLM_ACCESS_LOST"


class LLMOutputError(LLMError):
    code = "LLM_INVALID_OUTPUT"


class LLMOutputTruncated(LLMOutputError):
    """The answer stopped at the output limit (Anthropic `stop_reason: max_tokens`, Gemini `finishReason: MAX_TOKENS`).

    Provider-neutral since stage 5З: the orchestration (bounded retry and split of the repeat check) recognises a cut
    answer by this type, not by one provider's diagnostic field. `diagnostics` carries the same safe keys for every
    provider: stop_reason ("max_tokens"), provider_reason, max_tokens, input_tokens, output_tokens, and the answer
    shape without its text. The code stays LLM_INVALID_OUTPUT, as before."""


class BudgetExceeded(LLMError):
    code = "LLM_BUDGET_EXHAUSTED"


class OutputError(ReqSentinelError):
    exit_code = EXIT_OUTPUT
    code = "OUTPUT"
