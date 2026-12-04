"""Static USD prices per million tokens, without network lookups."""

import json
import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from types import MappingProxyType

from burndiff.ir.models import Usage


@dataclass(frozen=True)
class Price:
    input: float
    cached_read: float
    cache_write_5m: float
    cache_write_1h: float
    output: float


@dataclass
class CostAccumulator:
    turns: int = 0
    cost_usd: float | None = 0.0
    unpriced_turns: int = 0
    cost_partial: bool = False

    def add_cost(self, cost: float | None, *, turns: int = 1) -> None:
        """Add the known cost for one or more turns, or count them as unpriced."""
        if not turns:
            return
        self.turns += turns
        if cost is None:
            self.unpriced_turns += turns
            if self.unpriced_turns == self.turns:
                self.cost_usd = None
        else:
            self.cost_usd = (self.cost_usd or 0.0) + cost
        self.cost_partial = 0 < self.unpriced_turns < self.turns


PRICES = {
    "gpt-4o": Price(2.50, 1.25, 2.50, 2.50, 10.00),
    "gpt-4o-mini": Price(0.15, 0.075, 0.15, 0.15, 0.60),
    "gpt-4.1": Price(2.00, 0.50, 2.00, 2.00, 8.00),
    "gpt-4.1-mini": Price(0.40, 0.10, 0.40, 0.40, 1.60),
    "gpt-4.1-nano": Price(0.10, 0.025, 0.10, 0.10, 0.40),
    "gpt-5": Price(1.25, 0.125, 1.25, 1.25, 10.00),
    "gpt-5-mini": Price(0.25, 0.025, 0.25, 0.25, 2.00),
    "gpt-5-nano": Price(0.05, 0.005, 0.05, 0.05, 0.40),
    "gpt-5.1": Price(1.25, 0.125, 1.25, 1.25, 10.00),
    "gpt-5.2": Price(1.75, 0.175, 1.75, 1.75, 14.00),
    "gpt-5.3-codex": Price(1.75, 0.175, 1.75, 1.75, 14.00),
    "gpt-5.4": Price(2.50, 0.25, 2.50, 2.50, 15.00),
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
    "claude-opus-5-5": Price(4, 0.20, 5, 8, 20),
    "claude-haiku-4-5": Price(1, 0.10, 1.25, 2, 5),
    "gemini-2.0-flash": Price(0.10, 0.025, 0.10, 0.10, 0.40),
    "gemini-2.5-flash": Price(0.30, 0.03, 0.30, 0.30, 2.50),
    "gemini-2.5-flash-lite": Price(0.10, 0.01, 0.10, 0.10, 0.40),
    "gemini-2.5-pro": Price(1.25, 0.125, 1.25, 1.25, 10),
    "gemini-3-flash": Price(0.50, 0.05, 0.50, 0.50, 3.00),
    "gemini-3-pro": Price(2, 0.20, 2, 2, 12),
    "gemini-3.1-pro": Price(2, 0.20, 2, 2, 12),
}

ESTIMATED_ALIAS_PRICES = {
    **dict.fromkeys(
        (
            "gemini-4-neon",
            "gemini-4-hydrogen",
            "gemini-4-argon",
            "neon",
            "hydrogen",
            "argon",
        ),
        "gemini-3.1-pro",
    ),
    **dict.fromkeys(
        (
            "gpt-6.1-sol",
            "gpt-6.2-sol",
            "gpt-6.2-astra",
            "gpt-6.1-terra",
            "sol",
            "astra",
            "terra",
        ),
        "gpt-5.2",
    ),
}

_LONG_CONTEXT = {
    "gpt-5.4": (272_000, Price(5, 0.50, 5, 5, 22.50)),
    "gemini-2.5-pro": (200_000, Price(2.50, 0.25, 2.50, 2.50, 15)),
    **dict.fromkeys(
        ("gemini-3-pro", "gemini-3.1-pro"), (200_000, Price(4, 0.40, 4, 4, 18))
    ),
}
_PREFIX = re.compile(r"^(?:(?:models|anthropic|openai|google|gemini|vertex_ai)/)+")
_SUFFIX = re.compile(
    r"(?:-(?:\d{4}-\d{2}-\d{2}|\d{8}|(?:preview|exp)-\d{2}-\d{2})(?:-v\d+:\d+)?"
    r"|@\d{8}|-v\d+:\d+|[-:](?:low|medium|high|xhigh|max|thinking|latest|preview))$"
)
_LOCAL_PRICE = Price(0, 0, 0, 0, 0)
_LOCAL_MODEL = re.compile(r"^(?:qwen|redhatai/|ollama/|vllm/|local/)|-nvfp4$|-oq4")


def _normalize(model: str | None) -> str:
    name = _PREFIX.sub("", (model or "").strip().lower())
    while (shorter := _SUFFIX.sub("", name)) != name:
        name = shorter
    separator = "-" if name.startswith("claude-") else "."
    return re.sub(r"(?<=\d)[.-](?=\d)", separator, name, count=1)


@dataclass(frozen=True)
class PricingCatalog:
    models: Mapping[str, Price]
    aliases: Mapping[str, str]

    def resolve(
        self, model: str | None, input_tokens: int
    ) -> tuple[Price | None, bool]:
        name = original = _normalize(model)
        visited = set()
        overridden = False
        while name not in visited:
            if name in self.models:
                return self.models[name], True
            visited.add(name)
            if name in self.aliases:
                overridden = True
                name = self.aliases[name]
            elif name in ESTIMATED_ALIAS_PRICES:
                name = ESTIMATED_ALIAS_PRICES[name]
            else:
                return _built_in_price(name, input_tokens), overridden
        return _built_in_price(
            ESTIMATED_ALIAS_PRICES.get(original, original), input_tokens
        ), False


def _built_in_price(name: str, input_tokens: int) -> Price | None:
    if name in _LONG_CONTEXT:
        threshold, price = _LONG_CONTEXT[name]
        if input_tokens > threshold:
            return price
    if name in PRICES:
        return PRICES[name]
    return _LOCAL_PRICE if _LOCAL_MODEL.search(name) else None


def _parse_price(fields: dict) -> Price:
    input_rate = fields["input"]
    rates = (
        input_rate,
        fields["cached_read"],
        fields.get("cache_write_5m", input_rate),
        fields.get("cache_write_1h", input_rate),
        fields["output"],
    )
    if any(
        type(rate) not in (int, float) or not isfinite(rate) or rate < 0
        for rate in rates
    ):
        raise ValueError("Invalid price")
    return Price(*map(float, rates))


def load_pricing() -> PricingCatalog:
    """Read one offline snapshot, falling back to built-ins for invalid files."""
    try:
        override = os.environ.get("BURNDIFF_PRICING_PATH")
        if override:
            content = Path(override).expanduser().read_text(encoding="utf-8-sig")
        else:
            directory = Path("~/.burndiff").expanduser()
            try:
                content = (directory / "pricing.json").read_text(encoding="utf-8-sig")
            except FileNotFoundError:
                content = (directory / "pricing.toml").read_text(encoding="utf-8-sig")
        data = (
            json.loads(content)
            if content.lstrip().startswith("{")
            else tomllib.loads(content)
        )
        models = {
            _normalize(name): _parse_price(fields)
            for name, fields in data.get("models", {}).items()
        }
        aliases = {
            _normalize(name): _normalize(target)
            for name, target in data.get("aliases", {}).items()
        }
        if "" in models or "" in aliases or "" in aliases.values():
            raise ValueError("Empty model name")
    except (
        OSError,
        RuntimeError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        models, aliases = {}, {}
    return PricingCatalog(MappingProxyType(models), MappingProxyType(aliases))


def price_for(
    model: str | None, input_tokens: int = 0, catalog: PricingCatalog | None = None
) -> Price | None:
    return (catalog if catalog is not None else load_pricing()).resolve(
        model, input_tokens
    )[0]


def _cost(price: Price | None, usage: Usage, write_1h: int) -> float | None:
    if price is None or usage.source == "truncated":
        return None
    uncached = usage.input_tokens - usage.cached_read_tokens - usage.cache_write_tokens
    write_1h = min(max(0, write_1h), usage.cache_write_tokens)
    return (
        uncached * price.input
        + usage.cached_read_tokens * price.cached_read
        + (usage.cache_write_tokens - write_1h) * price.cache_write_5m
        + write_1h * price.cache_write_1h
        + usage.output_tokens * price.output
    ) / 1_000_000


def cost_usd(
    model: str | None,
    usage: Usage,
    write_1h: int = 0,
    catalog: PricingCatalog | None = None,
) -> float | None:
    return _cost(price_for(model, usage.input_tokens, catalog), usage, write_1h)


def _wasted(price: Price | None, lost: int) -> float | None:
    return (
        lost * (price.input - price.cached_read) / 1_000_000
        if price is not None
        else None
    )


def wasted_usd(
    model: str | None, usage: Usage, lost: int, catalog: PricingCatalog | None = None
) -> float | None:
    if usage.source == "truncated":
        return None
    return _wasted(price_for(model, usage.input_tokens, catalog), lost)


def turn_usage(turn) -> Usage:
    return Usage(
        turn["input_tokens"],
        turn["output_tokens"],
        turn["cached_read_tokens"],
        turn["cache_write_tokens"],
        turn["usage_source"],
    )


def resolve_turn_cost(turn, catalog: PricingCatalog) -> float | None:
    usage = turn_usage(turn)
    if usage.source == "truncated":
        return None
    price, overridden = catalog.resolve(turn["model"], usage.input_tokens)
    if not overridden and turn["cost_usd"] is not None:
        return turn["cost_usd"]
    return _cost(price, usage, turn["cache_write_1h"])


def resolve_bust_cost(turn, catalog: PricingCatalog) -> float | None:
    if turn["usage_source"] == "truncated":
        return None
    price, overridden = catalog.resolve(turn["model"], turn["input_tokens"])
    if not overridden and turn["cache_bust_cost_usd"] is not None:
        return turn["cache_bust_cost_usd"]
    lost = turn["cache_bust_wasted_tokens"]
    return _wasted(price, lost) if lost is not None else None
