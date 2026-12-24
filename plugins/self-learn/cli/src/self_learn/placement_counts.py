"""Where lessons have been going, counted (S-246, health check 2026-12-07).

The facts report's one line "live routed rules by destination: 115 →
claude-md, …" lumped the user's always-loaded CLAUDE.md, path-scoped rules
files and every project's own file under ``claude-md``, so it could not
answer the user's question: how often do things end up in the file every
session loads? This module counts by :data:`always_loaded.PLACEMENT_CLASSES`
from what the ledger already records -- no new store:

- the live split: each live routed lesson's current routing;
- placed in the window: every routing block whose ``routed_at`` falls in it,
  the lesson's current one and each one a later re-route displaced into its
  ``history`` (``event: routing``), so a lesson placed and then moved counts
  in both places;
- the flow (:func:`flow`): every lesson once, by where it came from and
  what became of it;
- left the always-loaded file in the window, one count per lesson:
  a re-route away (a displaced ``always`` routing block whose displacement
  falls in the window, the lesson now placed elsewhere), and a removal the
  steward or the overseer applied (their run manifests' ``attention_effects``
  rows: ``retire``, ``reject``, ``replace``, ``supersede``), read against the
  lesson's routing, which a removal keeps. A removal a person made by hand
  at the CLI records no time on the lesson, so it is not counted here; a
  lesson that is back in the file now is not counted as having left.

Read-only and model-free.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Iterable

from .always_loaded import PLACEMENT_CLASSES, placement_class
from .records import Record, is_retirement

__all__ = ["WINDOW_DAYS", "LEFT_REASONS", "flow", "live_split", "window_counts"]

#: The window of the "last 30 days" line.
WINDOW_DAYS = 30

#: How a lesson left the always-loaded file.
LEFT_REASONS = ("moved", "retired", "rejected")

_REMOVAL_VERBS = frozenset({"retire", "grad" + "uate", "supersede", "reject", "replace"})


def _class_of(record: Record, routing: object) -> str | None:
    if not isinstance(routing, dict) or not routing.get("destination"):
        return None
    return placement_class(record.scope, routing.get("destination"), routing.get("variant"))


def _in_window(value: object, today: date, days: int) -> bool:
    try:
        then = date.fromisoformat(str(value)[:10])
    except ValueError:
        return False
    return 0 <= today.toordinal() - then.toordinal() < days


def _zero() -> dict[str, int]:
    return dict.fromkeys(PLACEMENT_CLASSES, 0)


def live_split(live: Iterable[Record]) -> dict[str, int]:
    """Live routed lessons per placement class (every class present)."""
    out = _zero()
    for record in live:
        klass = _class_of(record, record.routing)
        if klass is not None:
            out[klass] += 1
    return out


def flow(records: Iterable[Record]) -> dict:
    """``{"total", "cells": [{"source", "outcome", "placement_class", "n"}]}``:
    each lesson counted in exactly one cell, so the cells sum to the total.
    ``outcome`` is the library's state (:func:`library_page.category`);
    ``placement_class`` is null unless the lesson is in use (``active``)."""
    from .library_page import category  # deferred: it imports this module

    cells: Counter = Counter()
    for record in records:
        outcome = category(record)
        cells[record.source, outcome, _class_of(record, record.routing) if outcome == "active" else None] += 1
    return {"total": cells.total(), "cells": [
        dict(source=source, outcome=outcome, placement_class=klass, n=n)
        for (source, outcome, klass), n in sorted(cells.items(), key=lambda c: (-c[1], str(c[0])))]}


def _manifest_rows(home: Path) -> Iterable[dict]:
    for path in sorted((home / "cases" / "runs").glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rows = data.get("attention_effects") if isinstance(data, dict) else None
        for row in rows if isinstance(rows, list) else ():
            if isinstance(row, dict) and isinstance(row.get("lesson"), str):
                yield row


def window_counts(home: Path, records: Iterable[Record], today: date,
                  days: int = WINDOW_DAYS) -> dict:
    """``{"days", "placed": {class: n}, "left_always": {"total", "moved":
    {class: n}, "retired", "rejected"}}`` for the *days* up to *today*."""
    by_id = {r.id: r for r in records if isinstance(r.id, str)}
    placed = _zero()
    left: dict[str, tuple[str, str | None]] = {}
    for record in by_id.values():
        current = _class_of(record, record.routing)
        if current is not None and _in_window((record.routing or {}).get("routed_at"), today, days):
            placed[current] += 1
        for event in record.history:
            if not isinstance(event, dict) or event.get("event") != "routing":
                continue
            old = event.get("routing")
            klass = _class_of(record, old)
            if klass is not None and _in_window((old or {}).get("routed_at"), today, days):
                placed[klass] += 1
            if (klass == "always" and record.status == "routed" and current not in (None, "always")
                    and _in_window(event.get("at"), today, days)):
                left[record.id] = ("moved", current)
    for row in _manifest_rows(home):
        verb = row.get("verb")
        record = by_id.get(row["lesson"])
        if verb not in _REMOVAL_VERBS or record is None or not _in_window(row.get("at"), today, days):
            continue
        if _class_of(record, record.routing) != "always" or record.status == "routed":
            continue  # never in the file, or back in it now
        successor = by_id.get(str(record.superseded_by)) if record.superseded_by else None
        if record.status == "rejected":
            left[record.id] = ("rejected", None)
        elif is_retirement(record.superseded_by):
            left[record.id] = ("retired", None)
        elif successor is not None:
            moved_to = _class_of(successor, successor.routing) if successor.status == "routed" else None
            if moved_to == "always":
                left.pop(record.id, None)  # rewritten in place: still in the file
                continue
            left[record.id] = ("moved", moved_to or "not placed yet")
    moved: Counter = Counter(where for reason, where in left.values() if reason == "moved")
    return {
        "days": days,
        "placed": placed,
        "left_always": {
            "total": len(left),
            "moved": dict(moved),
            "retired": sum(1 for reason, _ in left.values() if reason == "retired"),
            "rejected": sum(1 for reason, _ in left.values() if reason == "rejected"),
        },
    }
