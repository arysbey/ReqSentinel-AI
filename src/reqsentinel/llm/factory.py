"""One place that turns settings into a live provider, for the CLI, the web interface and the benchmark alike.

- Gemini (free tier) stays the default; nothing switches provider silently, and there is no fallback from one provider
  to another: a run is answered by the provider and model it started with, or it stops.
- Anthropic is paid. It is created only with an explicit `allow_paid`, a priced model, a per-run limit and a
  cumulative budget (both finite and above zero), a key, and a readable ledger with budget left. Any missing piece is a
  configuration error raised BEFORE a request could be sent.
"""
from __future__ import annotations

import math
import time
from collections.abc import Callable

import httpx

from ..config import PAID_PROVIDERS, PROVIDERS, Settings
from ..errors import ConfigError
from .cost import CostGuard, default_ledger_path
from .pricing import PRICING_SOURCE, PRICING_VERIFIED, price_of

PAID_HINT = ("Платные запросы выполняются только по явному решению пользователя: --allow-paid, лимит прогона "
             "--max-cost-usd и общий бюджет REQSENTINEL_PAID_BUDGET_USD (см. docs/LIVE_EVAL_PLAN.md).")


def is_paid(settings: Settings) -> bool:
    return settings.provider in PAID_PROVIDERS


def paid_guard(settings: Settings, *, allow_paid: bool, max_cost_usd: float | None) -> CostGuard:
    """Every precondition of a paid run, checked in a fixed order; returns the money guard of the run."""
    if not allow_paid:
        raise ConfigError(f"Провайдер {settings.provider} платный, а платные запросы не разрешены.", PAID_HINT)
    model = settings.anthropic_model
    if not model:
        raise ConfigError("Не выбрана модель Anthropic.", "Укажите --model или REQSENTINEL_ANTHROPIC_MODEL явно.")
    price = price_of(model)
    if price is None:
        raise ConfigError(f"Для модели «{model}» нет проверенной цены: стоимость запроса нельзя зарезервировать, "
                          "поэтому запрос не отправляется.",
                          f"Выберите модель из таблицы llm/pricing.py (источник {PRICING_SOURCE}, сверено {PRICING_VERIFIED}).")
    if max_cost_usd is None or not math.isfinite(max_cost_usd) or max_cost_usd <= 0:
        raise ConfigError("Не задан лимит стоимости прогона.", "Укажите --max-cost-usd (в долларах США, больше нуля). " + PAID_HINT)
    budget = settings.paid_budget_usd
    if not math.isfinite(budget) or budget <= 0:
        raise ConfigError("Не задан общий платный бюджет.", "Задайте REQSENTINEL_PAID_BUDGET_USD (одобренная пользователем "
                                                             "сумма в долларах США). " + PAID_HINT)
    settings.require_anthropic_key()
    guard = CostGuard.open(provider_id=settings.provider, model=model, price=price, max_run_usd=max_cost_usd,
                           budget_usd=budget, ledger=settings.cost_ledger or default_ledger_path())
    remaining = guard.run_limit_usd
    if remaining <= 0:
        raise ConfigError(f"Общий платный бюджет ${budget:.2f} исчерпан: по журналу учтено ${guard.spent_before_usd:.4f}.",
                          "Новый бюджет назначает только пользователь.")
    answer_reserve = settings.max_output_tokens * price.output / 1_000_000
    if answer_reserve >= remaining:
        raise ConfigError(f"Доступно ${remaining:.4f}, а резерв одного ответа ({settings.max_output_tokens} токенов по "
                          f"${price.output}/MTok) — ${answer_reserve:.4f}: ни один запрос не поместится в лимит.",
                          "Увеличьте --max-cost-usd или уменьшите REQSENTINEL_MAX_OUTPUT_TOKENS.")
    return guard


def create_provider(settings: Settings, *, allow_paid: bool = False, max_cost_usd: float | None = None,
                    cost_guard: CostGuard | None = None, notify: Callable[[str], None] = lambda message: None,
                    transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep):
    """A live provider for `settings.provider`. `cost_guard` lets several runs (a benchmark) share one money limit."""
    if settings.provider not in PROVIDERS:
        raise ConfigError(f"Неизвестный провайдер «{settings.provider}».", f"Допустимые значения: {', '.join(PROVIDERS)}.")
    if settings.provider == "gemini":
        from . import gemini

        options: dict = {"notify": notify}  # the call shape the CLI always used; test doubles rely on it
        if transport is not None:
            options["transport"] = transport
        if sleep is not time.sleep:
            options["sleep"] = sleep
        return gemini.GeminiProvider(settings, **options)
    from .anthropic import AnthropicProvider

    if cost_guard is not None and (cost_guard.provider_id, cost_guard.model) != (settings.provider, settings.anthropic_model):
        raise ConfigError("Денежный лимит выдан для другого провайдера или модели.", "Один прогон — один провайдер и одна модель.")
    guard = cost_guard or paid_guard(settings, allow_paid=allow_paid, max_cost_usd=max_cost_usd)
    return AnthropicProvider(settings, guard, transport=transport, sleep=sleep, notify=notify)
