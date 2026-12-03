"""Static USD prices per million tokens, without network lookups."""

import re
from dataclasses import dataclass

from burndiff.ir.models import Usage


@dataclass(frozen=True)
class Price:
    input: float
    cached_read: float
    cache_write_5m: float
    cache_write_1h: float
    output: float


PRICES = {
    "gpt-4o": Price(2.50, 1.25, 2.50, 2.50, 10.00),
    "gpt-4o-mini": Price(0.15, 0.075, 0.15, 0.15, 0.60),
    "gpt-4.1": Price(2.00, 0.50, 2.00, 2.00, 8.00),
    "gpt-4.1-mini": Price(0.40, 0.10, 0.40, 0.40, 1.60),
    "gpt-4.1-nano": Price(0.10, 0.025, 0.10, 0.10, 0.40),
    "gpt-5": Price(1.25, 0.125, 1.25, 1.25, 10.00),
    "gpt-5-mini": Price(0.25, 0.025, 0.25, 0.25, 2.00),
    "gpt-5-nano": Price(0.05, 0.005, 0.05, 0.05, 0.40),
    "gpt-5.3-codex": Price(1.75, 0.175, 1.75, 1.75, 14.00),
    "o3": Price(2.00, 0.50, 2.00, 2.00, 8.00),
    "o4-mini": Price(1.10, 0.275, 1.10, 1.10, 4.40),
    "claude-3-5-sonnet": Price(3, 0.30, 3.75, 6, 15),
    "claude-3-7-sonnet": Price(3, 0.30, 3.75, 6, 15),
    "claude-3-5-haiku": Price(0.80, 0.08, 1, 1.60, 4),
    "claude-sonnet-4": Price(3, 0.30, 3.75, 6, 15),
    "claude-sonnet-4-5": Price(3, 0.30, 3.75, 6, 15),
    "claude-sonnet-4-6": Price(3, 0.30, 3.75, 6, 15),
    "claude-opus-4": Price(15, 1.50, 18.75, 30, 75),
    "claude-opus-4-1": Price(15, 1.50, 18.75, 30, 75),
    "claude-opus-4-5": Price(5, 0.50, 6.25, 10, 25),
    "claude-opus-4-6": Price(5, 0.50, 6.25, 10, 25),
    "claude-haiku-4-5": Price(1, 0.10, 1.25, 2, 5),
    "gemini-2.0-flash": Price(0.10, 0.025, 0.10, 0.10, 0.40),
    "gemini-2.5-flash": Price(0.30, 0.03, 0.30, 0.30, 2.50),
    "gemini-2.5-flash-lite": Price(0.10, 0.01, 0.10, 0.10, 0.40),
    "gemini-2.5-pro": Price(1.25, 0.125, 1.25, 1.25, 10),
}

_DATE = re.compile(
    r"-(?:\d{4}-\d{2}-\d{2}|\d{8}|(?:preview|exp)-\d{2}-\d{2})(?:-v\d+:\d+)?$"
)
_GEMINI_PRO_LONG = Price(2.50, 0.25, 2.50, 2.50, 15)


def price_for(model: str | None, input_tokens: int = 0) -> Price | None:
    name = _DATE.sub("", (model or "").lower().removeprefix("models/"))
    if name == "gemini-2.5-pro" and input_tokens > 200_000:
        return _GEMINI_PRO_LONG
    return PRICES.get(name)


def cost_usd(model: str | None, usage: Usage, write_1h: int = 0) -> float | None:
    price = price_for(model, usage.input_tokens)
    if price is None or usage.source == "truncated":
        return None
    uncached = usage.input_tokens - usage.cached_read_tokens - usage.cache_write_tokens
    write_1h = min(write_1h, usage.cache_write_tokens)
    return (
        uncached * price.input
        + usage.cached_read_tokens * price.cached_read
        + (usage.cache_write_tokens - write_1h) * price.cache_write_5m
        + write_1h * price.cache_write_1h
        + usage.output_tokens * price.output
    ) / 1_000_000


def wasted_usd(model: str | None, usage: Usage, lost: int) -> float | None:
    price = price_for(model, usage.input_tokens)
    return lost * (price.input - price.cached_read) / 1_000_000 if price else None
