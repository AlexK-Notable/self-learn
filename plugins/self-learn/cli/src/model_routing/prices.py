"""Prices from 02 §3a.22. A booking keeps its own immutable copy of the rates."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

#: USD per million tokens: input, 5-minute cache write, 1-hour cache write,
#: cache read, output. The one price table; from
#: https://platform.claude.com/docs/en/about-claude/pricing, read on the day below.
PRICES_OF = "2026-12-26"
_PRICES = {
    "sonnet": (2.0, 2.5, 4.0, 0.10, 10.0),
    "opus": (4.0, 5.0, 8.0, 0.20, 20.0),
    "fable": (8.0, 10.0, 16.0, 0.20, 40.0),
    "haiku": (0.10, 0.125, 0.20, 0.01, 0.50),
}
_CURRENT = {
    "claude-sonnet-5-6": "sonnet",
    "claude-opus-5-6": "opus",
    "claude-fable-5-2": "fable",
    "claude-haiku-5-5": "haiku",
}
_IDS = {family: name for name, family in _CURRENT.items()}
#: The models before these, at what the same page lists for them. Only for an
#: estimate of what a call made on one would have cost: the key never pays
#: for one (`_no_price`).
_EARLIER = {
    "claude-sonnet-5": (2.0, 2.5, 4.0, 0.20, 10.0),
    "claude-sonnet-5-5": (2.0, 2.5, 4.0, 0.10, 10.0),
    "claude-opus-5-5": (4.0, 5.0, 8.0, 0.20, 20.0),
    "claude-fable-5-1": (10.0, 12.5, 20.0, 0.25, 50.0),
}
#: Haiku 5.5 costs five times as much once a prompt is over 100,000 tokens.
_LONG_PROMPT = {"haiku": (100_000, 5)}


def _bare(model: str) -> str:
    return re.sub(r"\[[^\]]*\]$|-\d{8}$", "", model.strip().lower())


def _family(model: str) -> str | None:
    name = _bare(model)
    return name if name in _PRICES else _CURRENT.get(name)


def _full_name(model: str) -> str:
    """The exact model for an alias, so that no setting of Claude Code can
    turn it into one with another price."""
    name = model.strip().lower()
    family = _family(name)
    return name.replace(family, _IDS[family], 1) if family and name.startswith(family) else name


# First effective day, UTC. These requests never ask for an extended cache lifetime.
_MODELS = {
    "openai": {"small": "gpt-6-luna", "standard": "gpt-6.2-sol", "strong": "gpt-6.3-astra"},
    "gemini": {"small": "gemini-3.5-flash-lite", "standard": "gemini-helium", "strong": "gemini-4-carbon"},
}
# USD per million: ordinary input, default write, cached read, output.
# OpenAI Standard, 30-minute writes. Effective PRICES_OF, rechecked 2026-12-28
# against https://developers.openai.com/api/docs/pricing.
_WEB = {
    "gpt-6-luna": (0.10, 0.125, 0.01, 0.50),
    "gpt-6.1-terra": (1.0, 1.25, 0.05, 5.0),
    "gpt-6.2-sol": (2.0, 2.50, 0.10, 10.0),
    "gpt-6.3-astra": (8.0, 10.0, 0.40, 40.0),
    "gemini-3.5-flash-lite": (0.30, 0.0, 0.03, 2.50),
    "gemini-helium": (1.50, 1.875, 0.075, 7.50),
    "gemini-4-neon": (3.0, 3.75, 0.15, 15.0),
    "gemini-4-carbon": (4.0, 5.0, 0.20, 20.0),
}
# One model at one serving company behind OpenRouter. The pair is the key, so a
# price read for one company is never used for another. First effective day,
# UTC, then USD per million: input, cached read, output. No cache write price
# is listed. From https://openrouter.ai/api/v1/models/<model>/endpoints, where
# the company's endpoint is the row's `tag`.
OPENROUTER_PRICES_OF = "2027-01-02"
_ENDPOINTS = {
    ("meta/muse-ember-1.1", "google-vertex/global"): (OPENROUTER_PRICES_OF, 0.07, 0.002, 0.35),
}
OUTPUT = 60_000


def tier(model: str) -> str | None:
    match = re.fullmatch(r"(?:claude-)?(haiku|sonnet|opus|fable)(?:-[0-9]+)*", _bare(model))
    return {"haiku": "small", "sonnet": "standard", "opus": "strong", "fable": "strong"}[match[1]] if match else None


def candidate(account: str, level: str) -> str:
    return _MODELS[account][level]


def long_prompt(model: str) -> float:
    if model in _WEB and model.startswith("gpt-"):
        return 272_000
    return _LONG_PROMPT.get(_family(model) or "", (math.inf, 1))[0]


@dataclass(frozen=True)
class Price:
    account: str
    model: str
    normal: tuple[float, ...]
    threshold: float = math.inf
    multiplier: float = 1
    endpoint: str | None = None

    def rates(self, size: int) -> tuple[float, ...]:
        if size <= self.threshold:
            return self.normal
        output = 1.5 if self.account == "openai" else self.multiplier
        return tuple(r * self.multiplier for r in self.normal[:4]) + (self.normal[4] * output,)

    def worst(self, size: int) -> float:
        if size < 0:
            raise ValueError("negative request size")
        claude = self.account == "anthropic-key"
        total = 0.0
        for i in range(4 if claude else 1):
            prompt = size + (20_000 if claude else 1_000) + i * OUTPUT
            rates = self.rates(prompt)
            total += prompt * max(rates[:4]) + OUTPUT * rates[4]
        return total / 1_000_000

    def cost(self, counts: tuple[int, ...]) -> float:
        return sum(n * r for n, r in zip(counts, self.rates(sum(counts[:4])), strict=True)) / 1_000_000


def price(model: str, now: datetime | None = None, endpoint: str | None = None) -> Price:
    """With *endpoint*, only the price of exactly this model there."""
    if endpoint is not None:
        day = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date().isoformat()
        since, base, read, out = _ENDPOINTS.get((model, endpoint), ("", 0, 0, 0))
        if not since or day < since:
            raise ValueError(f"no price is known for the model {model} at {endpoint}")
        return Price("openrouter", model, (base, base, base, read, out), endpoint=endpoint)
    family = _family(model)
    if family:
        return Price("anthropic-key", _full_name(model), _PRICES[family], *_LONG_PROMPT.get(family, (math.inf, 1)))
    day = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date().isoformat()
    if model not in _WEB or day < PRICES_OF:
        raise ValueError(f"no price is known for the model {model}")
    base, write, read, out = _WEB[model]
    if model.startswith("gpt-"):
        if not all(type(r) in (int, float) and math.isfinite(r) and r > 0 for r in (base, write, read, out)):
            raise ValueError(f"no complete price is known for the model {model}")
        return Price("openai", model, (base, write, write, read, out), 272_000, 2)
    if day < "2027-01-12":
        write = 0.0
    return Price("gemini", model, (base, write, write, read, out))


def worst(model: str, size: int, now: datetime | None = None, endpoint: str | None = None) -> float:
    return price(model, now, endpoint).worst(size)


def count(source: Mapping[str, Any], name: str, default: object = None) -> int:
    value = source.get(name, default)
    if type(value) is not int or value < 0:
        raise ValueError(f"invalid {name}")
    return value


def tokens(usage: Mapping[str, Any], *, strict: bool = False, account: str = "anthropic-key") -> tuple[int, ...]:
    """Use strict counts to settle a booking. Historical plan estimates
    can use the dearer rate when only the total written is known."""
    written = count(usage, "cache_creation_input_tokens", None if strict else 0)
    read = count(usage, "cache_read_input_tokens", None if strict else 0)
    split = usage.get("cache_creation", {})
    if not isinstance(split, Mapping):
        raise ValueError("invalid cache creation")
    check_split = strict and (written > 0 or "cache_creation" in usage)
    if account == "openai":
        # OpenAI has one allowed write lifetime. Keep it out of Claude's
        # 5m/1h breakdown, so the usage database puts it in cache_write_other.
        if check_split and (set(split) != {"ttl_30m_tokens"} or count(split, "ttl_30m_tokens") != written):
            raise ValueError("cache writes disagree")
        return (count(usage, "input_tokens"), written, 0, read, count(usage, "output_tokens"))
    five = count(split, "ephemeral_5m_input_tokens", None if check_split else 0)
    if check_split and five + count(split, "ephemeral_1h_input_tokens") != written:
        raise ValueError("cache writes disagree")
    return (count(usage, "input_tokens"), five, written - five, read, count(usage, "output_tokens"))


def estimate(model: str, usage: Mapping[str, Any], now: datetime | None = None, endpoint: str | None = None) -> float:
    old = _EARLIER.get(_bare(model)) if endpoint is None else None
    rates = Price("plan", model, old) if old else price(model, now, endpoint)
    return rates.cost(tokens(usage, account=rates.account))
