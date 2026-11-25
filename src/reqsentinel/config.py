"""Runtime configuration from the process environment and an optional local `.env` file.

The API key is held only in memory, is never logged and is masked in `repr`.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .errors import ConfigError

DEFAULT_MODEL = "gemini-3.6-flash"
DEFAULT_FALLBACK_MODELS = ("gemini-4-hydrogen", "gemini-3.5-flash-lite")
THINKING_LEVELS = {"minimal", "low", "medium", "high", "xhigh"}


def read_env_file(path: Path) -> dict[str, str]:
    """Minimal `.env` reader: KEY=VALUE lines, `#` comments, optional quotes. No shell expansion."""
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeDecodeError):
        return values
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            values[key] = value
    return values


@dataclass
class Settings:
    api_key: str = field(default="", repr=False)
    model: str = DEFAULT_MODEL
    fallback_models: list[str] = field(default_factory=lambda: list(DEFAULT_FALLBACK_MODELS))
    thinking_level: str | None = None
    timeout_s: float = 120.0
    max_retries: int = 4
    max_requests: int = 40
    max_total_tokens: int = 800_000
    min_interval_s: float = 4.0
    review_batch_size: int = 12
    max_output_tokens: int = 32_000

    def require_key(self) -> None:
        if not self.api_key or self.api_key.startswith("your_"):
            raise ConfigError(
                "Не задан ключ GEMINI_API_KEY.",
                "Получите бесплатный ключ в https://aistudio.google.com/ и запишите его в файл .env "
                "рядом с проектом (образец — .env.example) либо в переменную окружения GEMINI_API_KEY.",
            )


def _number(values: dict[str, str], key: str, default, cast):
    raw = values.get(key, "").strip()
    if not raw:
        return default
    try:
        value = cast(raw)
    except ValueError as exc:
        raise ConfigError(f"Параметр {key} должен быть числом, получено «{raw}».", "Исправьте значение в .env.") from exc
    if value < 0:
        raise ConfigError(f"Параметр {key} не может быть отрицательным.", "Исправьте значение в .env.")
    return value


def load_settings(env_file: Path | None = None, model: str | None = None) -> Settings:
    """Process environment wins over `.env`; `.env` is looked up in the current directory by default.

    `REQSENTINEL_NO_DOTENV=1` disables the implicit lookup (tests and clean-clone checks use it so that a developer's
    local key is never picked up); an explicit `env_file` is still read.
    """
    values: dict[str, str] = {}
    implicit = os.environ.get("REQSENTINEL_NO_DOTENV", "").strip() not in ("1", "true", "yes")
    candidate = env_file if env_file is not None else (Path.cwd() / ".env" if implicit else None)
    if candidate is not None and candidate.is_file():
        values.update(read_env_file(candidate))
    elif env_file is not None:
        raise ConfigError(f"Файл конфигурации не найден: {env_file}", "Проверьте параметр --env-file.")
    values.update({key: value for key, value in os.environ.items() if key.startswith(("GEMINI_", "REQSENTINEL_"))})

    thinking = values.get("GEMINI_THINKING_LEVEL", "").strip().lower() or None
    if thinking and thinking not in THINKING_LEVELS:
        raise ConfigError(
            f"Недопустимое значение GEMINI_THINKING_LEVEL: «{thinking}».",
            f"Допустимые значения: {', '.join(sorted(THINKING_LEVELS))} или пусто.",
        )
    fallback_raw = values.get("GEMINI_FALLBACK_MODELS")
    fallbacks = (list(DEFAULT_FALLBACK_MODELS) if fallback_raw is None
                 else [name.strip().removeprefix("models/") for name in fallback_raw.split(",") if name.strip()])
    return Settings(
        api_key=values.get("GEMINI_API_KEY", "").strip(),
        model=(model or values.get("GEMINI_MODEL", "").strip() or DEFAULT_MODEL).removeprefix("models/"),
        fallback_models=fallbacks,
        thinking_level=thinking,
        timeout_s=_number(values, "REQSENTINEL_TIMEOUT_S", 120.0, float),
        max_retries=_number(values, "REQSENTINEL_MAX_RETRIES", 4, int),
        max_requests=_number(values, "REQSENTINEL_MAX_REQUESTS", 40, int),
        max_total_tokens=_number(values, "REQSENTINEL_MAX_TOTAL_TOKENS", 800_000, int),
        min_interval_s=_number(values, "REQSENTINEL_MIN_INTERVAL_S", 4.0, float),
        review_batch_size=max(1, _number(values, "REQSENTINEL_REVIEW_BATCH", 12, int)),
        max_output_tokens=_number(values, "REQSENTINEL_MAX_OUTPUT_TOKENS", 32_000, int),
    )
