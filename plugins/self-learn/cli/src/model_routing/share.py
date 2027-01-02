"""The share-out: how much of each allowance one night may use, and which route
a block of work is dealt to.

Only arithmetic. Nothing here reads a file, a clock or a setting, and every
amount is an exact fraction, so the same inputs always give the same answer.

Each allowance is a *limit* with a :class:`Budget` for the night. The names of
limits begin with their pool, the one allowance or credit that pays:
``plan/week``, ``agy/short``, ``openai/credit``. Two routes that are paid from
the same pool name the same limits.

:func:`place` answers for one request. :func:`again` answers for a whole
recorded night under other estimates of what a request costs.
"""

from __future__ import annotations

import calendar
import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from fractions import Fraction

__all__ = ["ALGORITHM", "Ask", "Budget", "Deal", "Left", "Offer", "Rates", "Used", "again", "credit", "next_renewal",
           "nights_left", "period_start", "place", "window"]

ALGORITHM = "share-v1"
ZERO = Fraction(0)
#: The unit of each kind of limit: a credit is counted in dollars, every other
#: limit in percentage points of its allowance.
CREDIT = "credit"


# ------------------------------------------------------------ one allowance


@dataclass(frozen=True)
class Used:
    """One reading of a subscription's window: points used out of 100."""

    points: Fraction
    renews: datetime | None = None
    #: The provider says it takes no more work now.
    blocked: bool = False


@dataclass(frozen=True)
class Left:
    """One reading of a credit: dollars left, and when it renews."""

    usd: Fraction
    renews: date | None = None
    blocked: bool = False


@dataclass(frozen=True)
class Budget:
    """What one limit may give tonight."""

    #: The most this night may take, worked out from the first reading.
    tonight: Fraction = ZERO
    #: The largest use seen since that reading, whoever caused it.
    risen: Fraction = ZERO
    #: Why the limit gives nothing (more) tonight.
    closed: str | None = None
    #: The first and the last reading, for whoever looks at the record.
    opened: Fraction | None = None
    latest: Fraction | None = None

    def left(self, dealt: Fraction) -> Fraction:
        """What remains after *dealt* was given out on paper. The observed rise
        may include the same work, so the larger of the two counts, not both."""
        if self.closed:
            return ZERO
        return max(ZERO, self.tonight - max(self.risen, dealt))

    def whole(self, dealt: Fraction) -> Fraction | None:
        """What a credit itself still holds by the same count, tonight's part or
        not. ``None``: there was no first reading."""
        return None if self.opened is None else self.opened - max(self.risen, dealt)


def window(readings: Sequence[Used], *, share: Fraction | None, floor: Fraction, tolerance: Fraction,
           same_within: timedelta) -> Budget:
    """A subscription's window, from tonight's readings in order, the night's
    first one foremost. *share* is the night's part in points; ``None`` means
    that only the *floor* holds. A window that began again, or whose use went
    down by more than *tolerance*, gives nothing more tonight: otherwise one
    night could take two shares."""
    if not readings:
        return Budget(closed="no-reading")
    first = peak = readings[0].points
    closed = None
    for before, now in zip(readings, readings[1:]):
        # A window nobody has used yet has not begun: providers then give a
        # renewal time that moves along with the clock.
        if before.points and not _same(before.renews, now.renews, same_within):
            closed = "renewed"
        elif now.points < peak - tolerance:
            closed = "went-down"
        if closed:
            break
        peak = max(peak, now.points)
    if closed is None and any(r.blocked for r in readings):
        closed = "provider-limit"
    above_floor = max(ZERO, 100 - first - floor)
    tonight = above_floor if share is None else min(share, above_floor)
    if closed is None and not tonight:
        closed = "at-floor" if not above_floor else "no-share"
    return Budget(tonight, peak - first, closed, first, readings[-1].points)


def _same(one: datetime | None, other: datetime | None, within: timedelta) -> bool:
    if one is None or other is None:
        return one is other
    return abs(one - other) <= within


def credit(readings: Sequence[Left], tonight: Fraction) -> Budget:
    """A credit, from tonight's readings in order. *tonight* is the night's part
    of it, never more than the first reading, so what remains of it is never
    more than the lowest one. A credit that renewed gives nothing more."""
    if not readings:
        return Budget(closed="no-reading")
    first, latest = readings[0], readings[-1]
    tonight = max(ZERO, min(tonight, first.usd))
    closed = ("renewed" if any(r.renews != first.renews for r in readings) else
              "provider-limit" if any(r.blocked for r in readings) else
              "spent" if first.usd <= 0 else "no-share" if not tonight else None)
    return Budget(tonight, max(ZERO, first.usd - min(r.usd for r in readings)), closed, first.usd, latest.usd)


# ----------------------------------------------------------- credit and time


def _on(year: int, month: int, day: int) -> date:
    """That day of the month, or the month's last day in a shorter one."""
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def next_renewal(today: date, day: int) -> date:
    """The first renewal after *today*."""
    here = _on(today.year, today.month, day)
    if here > today:
        return here
    return _on(today.year + today.month // 12, today.month % 12 + 1, day)


def period_start(today: date, day: int) -> date:
    """The latest renewal up to and including *today*."""
    here = _on(today.year, today.month, day)
    if here <= today:
        return here
    last = today.replace(day=1) - timedelta(days=1)
    return _on(last.year, last.month, day)


def nights_left(today: date, renews: date) -> int:
    """Nights from *today*, which counts, to the renewal, which does not."""
    return max(1, (renews - today).days)


# ----------------------------------------------------------------- the deal


@dataclass(frozen=True)
class Offer:
    """One route that may do the work, the limits it draws on, and for a credit
    the most the work can cost. ``None``: nobody knows. *each*: the most that the
    dearest single request of it can cost, where the work is several."""

    route: str
    pool: str
    limits: tuple[str, ...]
    usd: Fraction | None = None
    model: str | None = None
    each: Fraction | None = None


@dataclass(frozen=True)
class Rates:
    """What work is expected to take. *points*: points of a subscription's
    allowance for one request, by pool. *cost*: the part of the highest
    possible cost that is expected to be charged, above 0 and at most 1, by
    route (all of it when not named)."""

    points: Mapping[str, Fraction]
    cost: Mapping[str, Fraction] = field(default_factory=dict)


@dataclass(frozen=True)
class Ask:
    """Work with everything the arithmetic needs: a whole block, or what joins
    one. *identity* names the block: seed, scope, night, project, job, step and
    the block's own id."""

    identity: tuple[str, ...]
    requests: int
    offers: tuple[Offer, ...]
    budgets: Mapping[str, Budget]


@dataclass(frozen=True)
class Deal:
    #: The route, and whose allowance and which model it was chosen with.
    chosen: str | None
    #: Why nothing was chosen.
    reason: str | None = None
    pool: str | None = None
    model: str | None = None
    #: What the chosen route's limits are charged on paper.
    takes: Mapping[str, Fraction] = field(default_factory=dict)
    #: ``(route, pool, weight)`` in the order of the draw.
    weights: tuple[tuple[str, str, Fraction], ...] = ()
    #: Why each other route was left out.
    refused: Mapping[str, str] = field(default_factory=dict)
    digest: str | None = None


def _takes(offer: Offer, requests: int, rates: Rates) -> dict[str, Fraction] | None:
    """What the work is expected to take from each limit."""
    takes = {}
    for limit in offer.limits:
        if limit.endswith("/" + CREDIT):
            need = None if offer.usd is None else offer.usd * rates.cost.get(offer.route, Fraction(1))
        else:
            points = rates.points.get(offer.pool)
            need = None if points is None else points * requests
        if need is None or need <= 0:
            return None
        takes[limit] = need
    return takes or None


def _weigh(offer: Offer, ask: Ask, dealt: Mapping[str, Fraction], rates: Rates) -> tuple[Fraction, dict[str, Fraction]] | str:
    """How many such pieces of work the route can still take, or why none."""
    takes = _takes(offer, ask.requests, rates)
    if takes is None:
        return "no-estimate"
    weight = None
    for limit, need in takes.items():
        budget = ask.budgets.get(limit)
        if budget is None:
            return "no-reading"
        if budget.closed:
            return budget.closed
        left = budget.left(dealt.get(limit, ZERO))
        if left < need:
            return "too-large" if left else "used-up"
        if limit.endswith("/" + CREDIT):
            # However little a call is expected to cost, its highest cost is booked.
            worst, whole = offer.usd if offer.each is None else offer.each, budget.whole(dealt.get(limit, ZERO))
            if worst is not None and whole is not None and worst > whole:
                return "too-large"
        weight = left / need if weight is None else min(weight, left / need)
    assert weight is not None
    return weight, takes


def place(ask: Ask, dealt: Mapping[str, Fraction], rates: Rates, *, pinned: Deal | None = None) -> Deal:
    """Where the work would go, given what was already *dealt* tonight.

    A block draws among the routes that can take all of it, each weighted by how
    many such blocks it still has room for. What joins it later follows that
    draw (*pinned*), to the same route, pool and model, or goes nowhere."""
    if pinned is not None:
        if pinned.chosen is None:
            return Deal(None, pinned.reason or "wait")
        for offer in ask.offers:
            same = (offer.route, offer.pool, offer.model) == (pinned.chosen, pinned.pool, pinned.model)
            if same and not isinstance(found := _weigh(offer, ask, dealt, rates), str):
                return Deal(offer.route, None, offer.pool, offer.model, found[1])
        return Deal(None, "pin-lost")
    fits: dict[str, tuple[Offer, Fraction, dict[str, Fraction]]] = {}
    refused: dict[str, str] = {}
    for offer in ask.offers:
        if offer.pool in fits:
            refused[offer.route] = "same-pool"  # one credit counts once, by its first route
        elif isinstance(found := _weigh(offer, ask, dealt, rates), str):
            refused[offer.route] = found
        else:
            fits[offer.pool] = (offer, *found)
    if not fits:
        return Deal(None, "wait", refused=refused)
    rows = sorted(fits.values(), key=lambda row: (row[0].route, row[0].pool))
    said = json.dumps([ALGORITHM, *ask.identity], ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(said.encode("utf-8")).hexdigest()
    mark = Fraction(int(digest, 16), 2**256) * sum((row[1] for row in rows), ZERO)
    upto = ZERO
    chosen, takes = rows[-1][0], rows[-1][2]
    for offer, weight, needs in rows:
        upto += weight
        if upto > mark:
            chosen, takes = offer, needs
            break
    return Deal(chosen.route, None, chosen.pool, chosen.model, takes, tuple((row[0].route, row[0].pool, row[1]) for row in rows), refused, digest)


def again(asks: Iterable[tuple[Ask, Rates]]) -> list[Deal]:
    """A recorded night, in its order, dealt again, each block under the rates
    beside it."""
    dealt: dict[str, Fraction] = {}
    first: dict[tuple[str, ...], Deal] = {}
    deals = []
    for ask, rates in asks:
        deal = place(ask, dealt, rates, pinned=first.get(ask.identity))
        first.setdefault(ask.identity, deal)
        for limit, need in deal.takes.items():
            dealt[limit] = dealt.get(limit, ZERO) + need
        deals.append(deal)
    return deals
