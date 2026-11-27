"""Runtime configuration from the process environment and an optional local `.env` file.

API keys are held only in memory, are never logged and are masked in `repr`.

Only `GEMINI_*` and `REQSENTINEL_*` names are read. The Anthropic key is `REQSENTINEL_ANTHROPIC_API_KEY`: the global
`ANTHROPIC_API_KEY` (which other Anthropic tools pick up automatically) is deliberately never read, so a key set up for
this project cannot leak into, or be taken from, any other tool on the machine.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .errors import ConfigError

DEFAULT_MODEL = "gemini-3.6-flash"
DEFAULT_FALLBACK_MODELS = ("gemini-4-hydrogen", "gemini-3.5-flash-lite")
THINKING_LEVELS = {"minimal", "low", "medium", "high", "xhigh"}
PROVIDERS = ("gemini", "anthropic")
PAID_PROVIDERS = {"anthropic"}
ANTHROPIC_EFFORTS = {"low", "medium", "high", "xhigh", "max"}
PROMPT_CACHE_MODES = {"off", "system"}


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
    # stage 5П: one whole-document reading as a further source of candidates. On for every real entry point
    # (`load_settings`); a Settings object built in code (tests scripted before this pass) leaves it off.
    whole_document: bool = False
    provider: str = "gemini"  # which service answers; Gemini stays the default, nothing switches it silently
    anthropic_api_key: str = field(default="", repr=False)
    anthropic_model: str | None = None  # no default: a paid model is always chosen explicitly
    anthropic_effort: str | None = None  # None = the model's own default effort
    anthropic_prompt_cache: str = "off"  # "system": cache the shared system instruction (measurement experiment)
    paid_budget_usd: float = 0.0  # cumulative paid budget across runs; 0 = paid execution impossible
    cost_ledger: Path | None = None  # None = artifacts/cost/paid-ledger.jsonl in the current directory

    @property
    def active_model(self) -> str:
        """The model of the selected provider (Gemini's `model` or Anthropic's `anthropic_model`)."""
        return (self.anthropic_model or "") if self.provider == "anthropic" else self.model

    def require_key(self) -> None:
        if not self.api_key or self.api_key.startswith("your_"):
            raise ConfigError(
                "Не задан ключ GEMINI_API_KEY.",
                "Получите бесплатный ключ в https://aistudio.google.com/ и запишите его в файл .env "
                "рядом с проектом (образец — .env.example) либо в переменную окружения GEMINI_API_KEY.",
            )

    def require_anthropic_key(self) -> None:
        if not self.anthropic_api_key or self.anthropic_api_key.startswith("your_"):
            raise ConfigError(
                "Не задан ключ REQSENTINEL_ANTHROPIC_API_KEY.",
                "Запишите ключ в локальный файл .env этого проекта строкой REQSENTINEL_ANTHROPIC_API_KEY=… "
                "(инструкция — README, раздел «Провайдер Anthropic»). Не используйте глобальную переменную "
                "ANTHROPIC_API_KEY: приложение её не читает.",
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


def _choice(values: dict[str, str], key: str, allowed: set[str] | tuple[str, ...], override: str | None = None) -> str | None:
    raw = (override if override is not None else values.get(key, "")).strip().lower() or None
    if raw is not None and raw not in allowed:
        raise ConfigError(f"Недопустимое значение {key}: «{raw}».", f"Допустимые значения: {', '.join(sorted(allowed))}.")
    return raw


def load_settings(env_file: Path | None = None, model: str | None = None, provider: str | None = None,
                  effort: str | None = None) -> Settings:
    """Process environment wins over `.env`; `.env` is looked up in the current directory by default.

    `REQSENTINEL_NO_DOTENV=1` disables the implicit lookup (tests and clean-clone checks use it so that a developer's
    local key is never picked up); an explicit `env_file` is still read.

    `provider` and `model` come from the command line and win over the environment; `model` applies to the selected
    provider only (a Gemini model name is never sent to Anthropic, or the other way round).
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
    selected = _choice(values, "REQSENTINEL_PROVIDER", PROVIDERS, provider) or "gemini"
    anthropic_model = (model if selected == "anthropic" and model else values.get("REQSENTINEL_ANTHROPIC_MODEL", "")).strip()
    ledger = values.get("REQSENTINEL_COST_LEDGER", "").strip()
    return Settings(
        api_key=values.get("GEMINI_API_KEY", "").strip(),
        model=((model if selected == "gemini" else None) or values.get("GEMINI_MODEL", "").strip()
               or DEFAULT_MODEL).removeprefix("models/"),
        provider=selected,
        anthropic_api_key=values.get("REQSENTINEL_ANTHROPIC_API_KEY", "").strip(),
        anthropic_model=anthropic_model or None,
        anthropic_effort=_choice(values, "REQSENTINEL_ANTHROPIC_EFFORT", ANTHROPIC_EFFORTS, effort),
        anthropic_prompt_cache=_choice(values, "REQSENTINEL_ANTHROPIC_PROMPT_CACHE", PROMPT_CACHE_MODES) or "off",
        paid_budget_usd=_number(values, "REQSENTINEL_PAID_BUDGET_USD", 0.0, float),
        cost_ledger=Path(ledger) if ledger else None,
        fallback_models=fallbacks,
        thinking_level=thinking,
        timeout_s=_number(values, "REQSENTINEL_TIMEOUT_S", 120.0, float),
        max_retries=_number(values, "REQSENTINEL_MAX_RETRIES", 4, int),
        max_requests=_number(values, "REQSENTINEL_MAX_REQUESTS", 40, int),
        max_total_tokens=_number(values, "REQSENTINEL_MAX_TOTAL_TOKENS", 800_000, int),
        min_interval_s=_number(values, "REQSENTINEL_MIN_INTERVAL_S", 4.0, float),
        review_batch_size=max(1, _number(values, "REQSENTINEL_REVIEW_BATCH", 12, int)),
        max_output_tokens=_number(values, "REQSENTINEL_MAX_OUTPUT_TOKENS", 32_000, int),
        whole_document=(values.get("REQSENTINEL_WHOLE_DOCUMENT") or "1").strip().lower() not in ("0", "false", "no", "off"),
    )
