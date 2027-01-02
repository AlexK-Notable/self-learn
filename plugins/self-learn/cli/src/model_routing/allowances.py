"""What the allowance helper printed, turned into values that can be trusted.

The helper is a program the owner names. It prints one JSON object with
``schema_version`` 1 and a list of ``services``, each with a status, the time
it was observed and its pools. Here each figure the share-out needs becomes one
:class:`Amount`. Whatever is missing, old, from the future, out of range or at
odds with itself becomes an amount with a reason and no value: unknown, never
zero and never free.

Nothing here runs the helper.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from typing import Any

from .share import Left, Used

# Operating constants: nobody tunes these, so they are not settings.

#: How long one run of the helper may take. It asks several services, each with
#: a limit of its own; nothing waits for it.
HELPER_SECS = 90.0
#: The most it may print.
HELPER_BYTES = 1 << 20
#: How old a reading may be and still decide. A slower refresh setting allows
#: twice its own length, but never more than OLDEST.
MAX_AGE = timedelta(minutes=10)
OLDEST = timedelta(hours=1)
#: How far a helper's clock may be ahead of ours.
AHEAD = timedelta(minutes=1)
#: Providers round the time a window renews a little differently each time.
SAME_RENEWAL = timedelta(minutes=5)
#: A drop in points up to this is rounding. It is never credited.
TOLERANCE_POINTS = Fraction(1)
#: Points to keep in a five-hour window.
SHORT_FLOOR_POINTS = Fraction(0)
#: Points of a subscription's allowance that one request is assumed to take.
#: Nobody has measured it: every block decided with it is marked uncalibrated.
POINTS_PER_REQUEST = Fraction(1, 20)
#: Nights of records to keep.
HISTORY_NIGHTS = 90

#: The subscriptions, by route, as the helper names them: service and pool.
SUBSCRIPTIONS = {"plan": ("claude", "claude"), "codex": ("codex", "codex"), "agy": ("agy", "gemini")}
#: The helper's windows: our name, and how many minutes each must say it lasts.
_WINDOWS = {"seven_day": ("week", 10080), "five_hour": ("short", 300), "seven_day_fable": ("fable", 10080)}
#: Windows that must be there. Claude and Codex may leave the short one out.
_REQUIRED = {"plan": ("week",), "codex": ("week",), "agy": ("week", "short")}
OPENROUTER = "openrouter/credit"


@dataclass(frozen=True)
class Amount:
    """One limit at one reading. *used*: points out of 100; *left*: dollars."""

    limit: str
    used: Fraction | None = None
    left: Fraction | None = None
    renews: datetime | None = None
    observed: datetime | None = None
    blocked: bool = False
    #: Why there is no value.
    reason: str | None = None
    #: What a credit's amount was counted over, where there is a choice.
    basis: str | None = None

    def as_used(self) -> Used:
        assert self.used is not None
        return Used(self.used, self.renews, self.blocked)

    def as_left(self) -> Left:
        assert self.left is not None
        return Left(self.left, None if self.renews is None else self.renews.date(), self.blocked)


class _Unknown(Exception):
    """A figure that cannot be used; its text is the reason."""


def _number(value: object) -> Fraction:
    if type(value) is int:
        return Fraction(value)
    if type(value) is not float or not math.isfinite(value):
        raise _Unknown("bad-number")
    return Fraction(str(value))


def _time(value: object, reason: str) -> datetime:
    try:
        if isinstance(value, str) and (at := datetime.fromisoformat(value.replace("Z", "+00:00"))).tzinfo:
            return at.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    raise _Unknown(reason)


def _service(services: list[Any], name: str, now: datetime) -> tuple[Mapping[str, Any], datetime]:
    found = [s for s in services if isinstance(s, dict) and s.get("provider") == name]
    if len(found) != 1:
        raise _Unknown("missing" if not found else "ambiguous")
    service = found[0]
    if service.get("status") != "ok":
        raise _Unknown("stale" if service.get("status") == "stale" else "helper-error")
    observed = _time(service.get("observed_at"), "no-time")
    if observed > now + AHEAD:
        raise _Unknown("from-the-future")
    if now - observed > MAX_AGE:
        raise _Unknown("stale")
    if not isinstance(service.get("pools"), list):
        raise _Unknown("bad-shape")
    return service, observed


def _pool(service: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    found = [p for p in service["pools"] if isinstance(p, dict) and p.get("id") == name]
    if len(found) != 1:
        raise _Unknown("missing" if not found else "ambiguous")
    return found[0]


def _window(limit: str, row: Mapping[str, Any], minutes: int, observed: datetime, now: datetime, blocked: bool) -> Amount:
    used, remaining = _number(row.get("used_percent")), _number(row.get("remaining_percent"))
    if not 0 <= used <= 100 or abs(100 - used - remaining) > Fraction(1, 100) or row.get("duration_minutes") != minutes:
        raise _Unknown("inconsistent")
    # A window that has not begun may have no renewal time.
    renews = None if row.get("resets_at") is None and not used else _time(row.get("resets_at"), "no-renewal-time")
    if renews is not None and not now - AHEAD <= renews <= now + timedelta(minutes=minutes) + SAME_RENEWAL:
        raise _Unknown("inconsistent")
    return Amount(limit, used=used, renews=renews, observed=observed, blocked=blocked)


def _subscription(route: str, services: list[Any], now: datetime) -> list[Amount]:
    service_name, pool_name = SUBSCRIPTIONS[route]
    try:
        service, observed = _service(services, service_name, now)
        pool = _pool(service, pool_name)
        rows = pool.get("windows")
        if not isinstance(rows, list):
            raise _Unknown("bad-shape")
    except _Unknown as exc:
        return [Amount(f"{route}/{name}", reason=str(exc)) for name in _REQUIRED[route]]
    blocked = bool(pool.get("spend_control_reached") or pool.get("rate_limit_reached_type"))
    amounts = []
    for theirs, (ours, minutes) in _WINDOWS.items():
        found = [r for r in rows if isinstance(r, dict) and r.get("name") == theirs]
        limit = f"{route}/{ours}"
        if not found:
            if ours in _REQUIRED[route]:
                amounts.append(Amount(limit, reason="missing"))
            continue
        try:
            if len(found) != 1:
                raise _Unknown("ambiguous")
            amounts.append(_window(limit, found[0], minutes, observed, now, blocked))
        except _Unknown as exc:
            amounts.append(Amount(limit, reason=str(exc)))
    return amounts


def _openrouter(services: list[Any], now: datetime) -> Amount:
    """What the account holds, or what its key may still spend if that is less."""
    try:
        account, observed = _service(services, "openrouter_account", now)
        key, key_observed = _service(services, "openrouter_key", now)
        money, cap = _pool(account, "credits").get("spending"), _pool(key, "key").get("spending")
        if not isinstance(money, dict) or not isinstance(cap, dict):
            raise _Unknown("bad-shape")
        left = _number(money.get("balance"))
        if abs(_number(money.get("total_credits")) - _number(money.get("total_usage")) - left) > Fraction(1, 100):
            raise _Unknown("inconsistent")
        # No limit on the key says nothing about the account, which still counts.
        if cap.get("limit") is not None:
            left = min(left, _number(cap.get("limit_remaining")))
        expired = cap.get("expires_at") is not None and _time(cap["expires_at"], "no-time") <= now
        return Amount(OPENROUTER, left=max(Fraction(0), left), observed=min(observed, key_observed),
                      blocked=expired or bool(cap.get("is_management_key")))
    except _Unknown as exc:
        return Amount(OPENROUTER, reason=str(exc))


def read(printed: bytes, now: datetime) -> tuple[Amount, ...]:
    """Every allowance in what the helper printed. ``ValueError`` when it is not
    the helper's answer at all. The helper may say that one service failed, and
    then only that one is unknown."""
    try:
        data = json.loads(printed.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ValueError("not-json") from None
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError("unknown-shape")
    services = data.get("services")
    if not isinstance(services, list):
        raise ValueError("unknown-shape")
    amounts = [a for route in SUBSCRIPTIONS for a in _subscription(route, services, now)]
    return (*amounts, _openrouter(services, now))
