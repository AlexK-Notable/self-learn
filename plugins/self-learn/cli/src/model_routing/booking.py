"""Pure booking and settlement rules. Storage and the launch token belong to the host."""

from collections.abc import Mapping
from datetime import datetime
from typing import Any, cast

from . import prices


def valid_amount(value: object) -> bool:
    return type(value) in (int, float) and 0 <= cast(float, value) < 1e9


def over_limit(cap: float, counted: float, more: float) -> bool:
    return cap == 0 or counted >= cap or counted + more > cap


def bound(account: str, model: str, size: int, now: datetime,
          endpoint: str | None = None) -> tuple[prices.Price, float]:
    price = prices.price(model, now, endpoint)
    if account != price.account:
        raise ValueError
    return price, price.worst(size)


def refundable(account: str, sent: bool, status: int | None, *, first_refusal: bool = False) -> bool:
    return (not sent or (account == "gemini" and 400 <= (status or 0) < 600)
            or (account == "anthropic-key" and first_refusal))


def settlement(account: str, model: str, price: prices.Price | None, paid: bool,
               usage: Mapping[str, Any] | None, reported_usd: float | None) -> tuple[tuple[int, ...], float] | None:
    """Missing proof leaves the entire reservation outstanding."""
    try:
        counts = prices.tokens(usage or {}, strict=paid, account=account)
        if not any(counts) or (paid and (price is None or not counts[-1])):
            raise ValueError
        if price:
            usd = price.cost(counts)
        else:
            try:
                usd = prices.estimate(model, usage or {})
            except ValueError:
                usd = 0.0
        if reported_usd is not None:
            if not valid_amount(reported_usd):
                raise ValueError
            usd = max(usd, reported_usd)
        if not valid_amount(usd):
            raise ValueError
    except (ValueError, TypeError, OverflowError):
        return None
    return counts, usd
