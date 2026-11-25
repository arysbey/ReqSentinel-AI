"""Per-token prices of the paid models this project may call, with their source and the date they were checked.

Only models listed here can be used with a paid provider: an unknown model is refused before any request, because its
cost could not be reserved. Prices change; re-check the source page before every paid stage and update
`PRICING_VERIFIED` together with the numbers.

All prices are USD per million tokens (MTok) for the standard (global) Claude API endpoint, without batch discounts,
fast mode or data-residency multipliers, none of which this project uses.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

PRICING_SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing"
PRICING_VERIFIED = "2026-11-26"
MTOK = 1_000_000


@dataclass(frozen=True)
class Price:
    """USD per million tokens. Cache writes are billed instead of plain input for the tokens they write."""

    input: float
    cache_write_5m: float
    cache_write_1h: float
    cache_read: float
    output: float  # adaptive-thinking tokens are billed as output and are part of `output_tokens`

    def as_dict(self) -> dict[str, float]:
        return asdict(self)


PRICES: dict[str, Price] = {
    "claude-opus-5-5": Price(input=4.0, cache_write_5m=5.0, cache_write_1h=8.0, cache_read=0.20, output=20.0),
    "claude-sonnet-5-5": Price(input=2.0, cache_write_5m=2.50, cache_write_1h=4.0, cache_read=0.10, output=10.0),
    "claude-opus-5": Price(input=5.0, cache_write_5m=6.25, cache_write_1h=10.0, cache_read=0.50, output=25.0),
    "claude-sonnet-5": Price(input=2.0, cache_write_5m=2.50, cache_write_1h=4.0, cache_read=0.20, output=10.0),
}


def price_of(model: str) -> Price | None:
    return PRICES.get(model)


def usd(tokens: int | float, rate_per_mtok: float) -> float:
    return tokens * rate_per_mtok / MTOK
