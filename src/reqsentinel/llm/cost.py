"""Money guard for a paid provider: a conservative reservation before every attempt, the observed cost after it, and
an append-only ledger shared by all paid runs of this checkout.

Three different numbers, never mixed:
- reservation — an upper ESTIMATE made before an attempt is sent: every byte of the request body counted as one input
  token (byte-level tokenizers never produce more tokens than bytes) plus a fixed allowance for the service's own
  framing, at the most expensive input rate the request can incur, plus the full answer allowance (`max_tokens`, which
  on Claude includes adaptive thinking) at the output rate;
- observed cost — computed after the attempt from the usage the service reported and the price table in `pricing.py`;
- provider billing — what Anthropic actually charges. Only the Console shows it; the observed cost estimates it.

Rules:
- paid execution needs an explicit opt-in, a per-run limit and a cumulative budget, both above zero (`factory.py`);
- before every attempt: ledger total (settled charges + reservations not yet settled) + this reservation must not
  exceed the cumulative budget, and this run's charges + this reservation must not exceed the per-run limit; otherwise
  the attempt is refused with `BudgetExceeded` and nothing is sent;
- the reservation is appended to the ledger BEFORE the request leaves: if the process dies mid-request, the open
  reservation keeps counting as spent;
- after the attempt it is settled: the observed cost when the service reported final usage; the whole reservation when
  the outcome is unknown (timeout, dropped stream, stream without final usage); zero for an HTTP error status returned
  before any content and for a connection that was never established (assumed not billed — recorded as an assumption);
- a ledger that cannot be read or written stops paid execution: an unreadable line is never skipped.

Limitations (stated, not hidden): the guard bounds the ESTIMATE, not the invoice; concurrent paid runs of two processes
can both pass the check before either writes its reservation (run one paid run at a time).
"""
from __future__ import annotations

import json
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ..errors import BudgetExceeded, ConfigError
from .pricing import PRICING_SOURCE, PRICING_VERIFIED, Price, usd

FRAMING_TOKENS = 2_000  # role markers, the structured-output grammar preamble and other service-side framing
LEDGER_SCHEMA = 1


def default_ledger_path(root: Path | None = None) -> Path:
    return (root or Path.cwd()) / "artifacts" / "cost" / "paid-ledger.jsonl"


@dataclass
class TokenUsage:
    """Usage as the Messages API reports it. Total input = input + cache writes + cache reads."""

    input_tokens: int | None = None
    cache_creation_tokens: int | None = None
    cache_write_5m: int | None = None
    cache_write_1h: int | None = None
    cache_read_tokens: int | None = None
    output_tokens: int | None = None

    @property
    def complete(self) -> bool:
        return self.input_tokens is not None and self.output_tokens is not None

    @property
    def prompt_total(self) -> int | None:
        if self.input_tokens is None:
            return None
        return self.input_tokens + (self.cache_creation_tokens or 0) + (self.cache_read_tokens or 0)

    def as_dict(self) -> dict[str, int | None]:
        return {"input_tokens": self.input_tokens, "cache_creation_input_tokens": self.cache_creation_tokens,
                "cache_write_5m": self.cache_write_5m, "cache_write_1h": self.cache_write_1h,
                "cache_read_input_tokens": self.cache_read_tokens, "output_tokens": self.output_tokens}


def observed_cost(price: Price, usage: TokenUsage) -> float:
    """Token-based cost of one answer. Cache writes without a TTL breakdown are priced at the dearer 1-hour rate."""
    written = usage.cache_creation_tokens or 0
    known_5m, known_1h = usage.cache_write_5m or 0, usage.cache_write_1h or 0
    unexplained = max(0, written - known_5m - known_1h)
    return (usd(usage.input_tokens or 0, price.input) + usd(known_5m, price.cache_write_5m)
            + usd(known_1h + unexplained, price.cache_write_1h) + usd(usage.cache_read_tokens or 0, price.cache_read)
            + usd(usage.output_tokens or 0, price.output))


@dataclass
class Ticket:
    id: str
    stage: str
    reserved_usd: float
    settled: bool = False
    charged_usd: float = 0.0


@dataclass
class CostGuard:
    provider_id: str
    model: str
    price: Price
    max_run_usd: float
    budget_usd: float
    ledger: Path
    spent_before_usd: float = 0.0
    run_id: str | None = None
    charged_usd: float = 0.0  # observed + unknown-outcome upper bounds of this run's attempts
    observed_usd: float = 0.0
    unknown_upper_usd: float = 0.0
    reservations: int = 0
    refused: int = 0
    max_reservation_usd: float = 0.0
    broken: str | None = None
    open_tickets: dict[str, Ticket] = field(default_factory=dict)
    now: Callable[[], str] = lambda: datetime.now().astimezone().isoformat(timespec="seconds")

    @classmethod
    def open(cls, *, provider_id: str, model: str, price: Price, max_run_usd: float, budget_usd: float,
             ledger: Path) -> CostGuard:
        guard = cls(provider_id=provider_id, model=model, price=price, max_run_usd=max_run_usd, budget_usd=budget_usd,
                    ledger=ledger)
        try:
            guard.spent_before_usd = ledger_total(ledger)
        except LedgerError as exc:
            raise ConfigError(f"Журнал платных расходов не читается: {exc}",
                              f"Проверьте файл {ledger.name} вручную. Пока журнал повреждён, платные запросы не "
                              "отправляются: неизвестный расход нельзя считать нулевым.") from exc
        return guard

    @property
    def run_limit_usd(self) -> float:
        """What this run may still commit: the per-run limit, capped by what remains of the cumulative budget."""
        return min(self.max_run_usd, self.budget_usd - self.spent_before_usd)

    def bind_run(self, run_id: str) -> None:
        self.run_id = run_id

    def reservation_usd(self, request_bytes: int, max_tokens: int, cache_write: bool) -> float:
        input_rate = max(self.price.input, self.price.cache_write_5m if cache_write else 0.0)
        return usd(request_bytes + FRAMING_TOKENS, input_rate) + usd(max_tokens, self.price.output)

    def reserve(self, stage: str, request_bytes: int, max_tokens: int, cache_write: bool = False) -> Ticket:
        """Called immediately before a paid attempt. Raises `BudgetExceeded` (nothing is sent) when it does not fit."""
        amount = self.reservation_usd(request_bytes, max_tokens, cache_write)
        if self.broken:
            self.refused += 1
            raise BudgetExceeded(f"Платные запросы остановлены перед этапом «{stage}»: {self.broken}",
                                 "Проверьте журнал расходов; полученные ответы сохранены.")
        try:
            total = ledger_total(self.ledger)
        except LedgerError as exc:
            self.refused += 1
            self.broken = f"журнал расходов не читается ({exc})"
            raise BudgetExceeded(f"Платный запрос этапа «{stage}» не отправлен: журнал расходов не читается ({exc}).",
                                 "Неизвестный расход нельзя считать нулевым; проверьте журнал вручную.") from exc
        if total + amount > self.budget_usd + 1e-9:
            self.refused += 1
            raise BudgetExceeded(
                f"Общий платный бюджет ${self.budget_usd:.2f} не позволяет отправить запрос этапа «{stage}»: уже учтено "
                f"${total:.4f}, резерв запроса ${amount:.4f}. Запрос не отправлен.",
                "Новый бюджет назначает только пользователь (REQSENTINEL_PAID_BUDGET_USD).")
        if self.charged_usd + amount > self.max_run_usd + 1e-9:
            self.refused += 1
            raise BudgetExceeded(
                f"Лимит прогона ${self.max_run_usd:.2f} не позволяет отправить запрос этапа «{stage}»: прогон уже учёл "
                f"${self.charged_usd:.4f}, резерв запроса ${amount:.4f}. Запрос не отправлен.",
                "Полученные ответы сохранены; лимит прогона задаётся параметром --max-cost-usd.")
        ticket = Ticket(id=uuid.uuid4().hex, stage=stage, reserved_usd=round(amount, 6))
        try:
            _append(self.ledger, {"schema": LEDGER_SCHEMA, "event": "reserve", "id": ticket.id, "time": self.now(),
                                  "run_id": self.run_id, "provider": self.provider_id, "model": self.model,
                                  "stage": stage, "reserved_usd": ticket.reserved_usd})
        except OSError as exc:
            self.refused += 1
            self.broken = f"журнал расходов не записывается ({exc.strerror or exc})"
            raise BudgetExceeded(f"Платный запрос этапа «{stage}» не отправлен: {self.broken}.",
                                 "Без записи резерва в журнал платный запрос не отправляется.") from exc
        self.reservations += 1
        self.max_reservation_usd = max(self.max_reservation_usd, ticket.reserved_usd)
        self.open_tickets[ticket.id] = ticket
        return ticket

    def settle(self, ticket: Ticket, outcome: str, usage: TokenUsage | None, billed: str) -> float:
        """`billed`: "observed" (final usage reported), "unknown" (charge the reservation) or "not_billed" (assumed).
        Returns the amount charged to the run. Never raises: a failed ledger write stops further paid attempts."""
        if billed == "observed" and usage is not None and usage.complete:
            observed = observed_cost(self.price, usage)
            charged, basis = observed, "observed"
            self.observed_usd += observed
        elif billed == "not_billed":
            observed, charged, basis = None, 0.0, "not_billed_assumed"
        else:
            observed, charged, basis = None, ticket.reserved_usd, "upper_bound"
            self.unknown_upper_usd += charged
        ticket.settled, ticket.charged_usd = True, round(charged, 6)
        self.charged_usd += charged
        self.open_tickets.pop(ticket.id, None)
        try:
            _append(self.ledger, {"schema": LEDGER_SCHEMA, "event": "settle", "id": ticket.id, "time": self.now(),
                                  "outcome": outcome, "basis": basis, "charged_usd": ticket.charged_usd,
                                  "observed_usd": None if observed is None else round(observed, 6),
                                  "usage": usage.as_dict() if usage is not None else None})
        except OSError as exc:  # the reservation stays open in the ledger and keeps counting as spent (conservative)
            self.broken = f"журнал расходов не записывается ({exc.strerror or exc})"
        return ticket.charged_usd

    def summary(self) -> dict:
        return {
            "currency": "USD", "provider_id": self.provider_id, "model": self.model,
            "pricing_source": PRICING_SOURCE, "pricing_verified": PRICING_VERIFIED,
            "prices_per_mtok": self.price.as_dict(),
            "run_limit_usd": round(self.max_run_usd, 6), "budget_usd": round(self.budget_usd, 6),
            "spent_before_usd": round(self.spent_before_usd, 6),
            "observed_usd": round(self.observed_usd, 6), "unknown_outcome_upper_usd": round(self.unknown_upper_usd, 6),
            "charged_usd": round(self.charged_usd, 6), "max_reservation_usd": round(self.max_reservation_usd, 6),
            "reservations": self.reservations, "refused_reservations": self.refused,
            "open_reservations": len(self.open_tickets), "ledger": self.ledger.name, "ledger_problem": self.broken,
        }


class LedgerError(ValueError):
    pass


def ledger_entries(ledger: Path) -> list[dict]:
    if not ledger.exists():
        return []
    try:
        text = ledger.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise LedgerError(str(exc)) from exc
    entries = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except ValueError as exc:
            raise LedgerError(f"строка {number} не является JSON") from exc
        if not isinstance(entry, dict) or entry.get("event") not in ("reserve", "settle") or not isinstance(entry.get("id"), str):
            raise LedgerError(f"строка {number} не является записью журнала")
        amount = entry.get("reserved_usd" if entry["event"] == "reserve" else "charged_usd")
        if isinstance(amount, bool) or not isinstance(amount, (int, float)) or amount < 0:
            raise LedgerError(f"строка {number}: сумма не является неотрицательным числом")
        entries.append(entry)
    return entries


def ledger_total(ledger: Path) -> float:
    """Settled charges plus reservations that were never settled (an interrupted attempt counts as fully spent)."""
    reserved: dict[str, float] = {}
    settled: dict[str, float] = {}
    for entry in ledger_entries(ledger):
        if entry["event"] == "reserve":
            reserved[entry["id"]] = float(entry["reserved_usd"])
        else:
            settled[entry["id"]] = float(entry["charged_usd"])
    return sum(settled.values()) + sum(amount for key, amount in reserved.items() if key not in settled)


def _append(ledger: Path, entry: dict) -> None:
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        handle.flush()
        try:
            os.fsync(handle.fileno())
        except OSError:
            pass
