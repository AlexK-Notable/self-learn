"""What a lesson's occasions say about it.

An occasion is a ``fire`` event carrying ``result``: the reader or the weekly
search saw the lesson's situation come up. Silence says nothing by itself. A
lesson with no occasion is ``not-needed`` only when enough of the last 30
days' work was read and this lesson was searched for; otherwise we have not
looked enough. An occasion or a placement with no usable date counts for
nothing: it cannot be told whether the one belongs to the other.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import sqlite3
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone
from functools import cached_property
from pathlib import Path
from typing import Any

from .. import settings, skill_loads, telemetry
from ..compilers import _body_sections
from ..primitives import chrono
from ..records import Record

# Starting choices, not measured (the design's "What each lesson can say").
#: The days "did not come up" is always about, whatever window is asked for.
WINDOW_DAYS = 30
#: Checked occasions where the trouble happened and the lesson was not there.
MISPLACED_OCCASIONS = 1
#: Different sessions where the lesson was there and was not followed.
TOO_WEAK_SESSIONS = 2
HOOK_GAP_OCCASIONS = 1
WITHOUT_IT_OCCASIONS = 5
WITHOUT_IT_SESSIONS = 3
#: What "looked for and did not come up" needs.
ENOUGH_READ = 0.80
SEARCH_DAYS = 30
IN_PLACE_DAYS = 30

RESULTS = ("followed", "ignored", "problem", "unclear")
#: The states that ask for the lesson to be changed: the steward's.
TO_CHANGE = ("misplaced", "too-weak", "hook-gap")
#: What became of work in state ``skipped``. No piece is put in that state since S-309;
#: the ones from before it are counted until they are thirty days old.
EARLIER_RULE = "left unread under the earlier rule, which read only half of what agents did on their own"


def is_occasion(event: Mapping[str, Any]) -> bool:
    """The miner's own rule checks are fires too, and carry no ``result``."""
    return event.get("kind") == "fire" and event.get("result") in RESULTS


def text_sha(record: Record) -> str:
    """Both lesson sections judged in a search. A rewording needs another search."""
    sections = _body_sections(record)
    words = ([sections.get("Trigger", ""), sections.get("Instruction", "")] if record.type == "behavior"
             else [sections.get("Fact", ""), sections.get("Context", "")])
    return hashlib.sha256(json.dumps(words).encode("utf-8")).hexdigest()[:16]


def _times(n: int) -> str:
    return "once" if n == 1 else f"{n} times"


def _switched_on(home: Path, name: str) -> bool:
    value, _source = settings.resolve_setting(home, settings.by_name(name))
    return bool(value)


@dataclasses.dataclass
class Summary:
    """Occasions grouped by lesson in one pass, going back *days* or
    :data:`WINDOW_DAYS`, whichever is more. The caches are read once each,
    and only when something asks."""

    home: Path
    days: int
    now: datetime
    found: dict[str, list[tuple[datetime, dict]]]
    _reads: dict[int, Any] = dataclasses.field(default_factory=dict)

    @cached_property
    def coverage(self) -> dict | None:
        """How much was read, or None when nothing was ever recorded. A busy
        or damaged cache reads the same way. Never about more than
        :data:`WINDOW_DAYS`: older work is not kept."""
        from . import spend

        days = min(self.days, WINDOW_DAYS)
        counts = self._read(days)
        if counts is None:
            return None
        out = dataclasses.asdict(counts)
        out["reader_enabled"] = _switched_on(self.home, "occasions.reader_enabled")
        out["search_enabled"] = _switched_on(self.home, "occasions.search_enabled")
        out["embedding"] = spend.status(self.home, self.now)
        out["sentence"] = _coverage_sentence(out, days)
        return out

    def _read(self, days: int) -> Any:
        from . import store

        if days not in self._reads:
            try:
                self._reads[days] = store.coverage(self.home, days=days, now=self.now)
            except (sqlite3.Error, OSError):
                self._reads[days] = None
        return self._reads[days]

    @cached_property
    def _searches(self) -> dict:
        from . import store

        try:
            return store.searches(self.home)
        except (sqlite3.Error, OSError):
            return {}

    @cached_property
    def _undecided(self) -> dict[str, datetime]:
        from . import store

        return store.undecided(self.home, since=self.now - timedelta(days=WINDOW_DAYS), now=self.now)

    def _counted(self, record: Record, days: int | None = None) -> list[tuple[datetime, dict]]:
        """This lesson's occasions since its current placement, without those
        somebody looked at and set aside as mistaken."""
        placed = _placed_at(record)
        if placed is None:
            return []
        since = max(placed, self.now - timedelta(days=days or self.days))
        aside = {str(entry.get("ref")) for entry in record.dismissed_suspects}
        return [(at, event) for at, event in self.found.get(record.id, ())
                if at >= since and str(event.get("nonce")) not in aside]

    def to_change(self, record: Record) -> list[tuple[str, list[dict]]]:
        """Each state in :data:`TO_CHANGE` that holds, first match first, with
        the events behind it, oldest first."""
        return _to_change([event for _at, event in self._counted(record)])

    def might_change(self) -> list[str]:
        """The lessons :meth:`to_change` can hold for, before their records
        are read: leaving events out never adds a state."""
        return sorted(rid for rid, found in self.found.items()
                      if _to_change([event for _at, event in found]))

    def came_up(self, record: Record) -> str:
        """How often it came up, and how often the agent had it."""
        events = [event for _at, event in self._counted(record)]
        placed = _placed_at(record)
        span = f"in {self.days} days"
        if placed is not None and placed > self.now - timedelta(days=self.days):
            in_place = max(1, chrono.calendar_days(placed.date(), self.now.date()))
            span = f"in the {in_place} day{'s' if in_place != 1 else ''} since it was placed"
        there = [event for event in events if event.get("presence") == "present"]
        if there:
            seen = (f"In front of the agent {_times(len(there))}, "
                    f"followed {sum(event['result'] == 'followed' for event in there)}.")
        elif all(event.get("presence") == "absent" for event in events):
            seen = "Never in front of the agent."
        else:
            seen = "Not known to have been in front of the agent."
        return f"Came up {_times(len(events))} {span}. {seen}"

    def lesson(self, record: Record) -> dict:
        found = self._counted(record)
        events = [event for _at, event in found]

        def count(**wanted: object) -> int:
            return sum(all(event.get(k) == v for k, v in wanted.items()) for event in events)

        search = self._search(record)
        if search is not None and search.text_sha != text_sha(record):
            search = None
        row: dict[str, Any] = {
            "state": "came-up", "came_up": len(events), "sessions": len(_sessions(events)),
            "present": count(presence="present"), "absent": count(presence="absent"),
            "hook_silent": count(hook_silent=True),
            **{result: count(result=result) for result in RESULTS},
            "present_followed": count(presence="present", result="followed"),
            "checked": count(checked=True),
            "last_at": chrono.now_iso(found[-1][0]) if found else None,
            "searched_at": search.at if search is not None else None, "reason": None,
        }
        row["unknown"] = row["came_up"] - row["present"] - row["absent"]
        wrong = _to_change(events)
        # One that does not show how it went is no sign that the lesson is not needed.
        shown = [event for event in events if event["result"] != "unclear"]
        if not events:
            row["reason"] = self._not_enough(record, row["searched_at"])
            row["state"] = "not-looked-enough" if row["reason"] else "not-needed"
        elif wrong:
            row["state"] = wrong[0][0]
        elif (len(shown) >= WITHOUT_IT_OCCASIONS and len(_sessions(shown)) >= WITHOUT_IT_SESSIONS
              and row["absent"] == row["came_up"] and not row["problem"]):
            row["state"] = "fine-without-it"
        elif row["present_followed"]:
            row["state"] = "working"
        row["sentence"] = self._sentence(record, row, len(wrong[0][1]) if wrong else 0)
        return row

    def _search(self, record: Record) -> Any:
        """The lesson's newest search, unless its date is unusable or still
        to come."""
        search = self._searches.get(record.id)
        at = chrono.to_dt(search.at) if search is not None else None
        return search if at is not None and at <= self.now else None

    def _not_enough(self, record: Record, searched_at: str | None) -> str | None:
        """Why silence proves nothing about this lesson, or None when it does."""
        placed = _placed_at(record)
        if placed is None:
            return "no-placement-date"
        if self._counted(record, WINDOW_DAYS):
            return "came-up-earlier"
        search = self._search(record)
        if (uncertain := self._undecided.get(record.id)) and uncertain >= placed:
            return "cannot-tell"
        if search is not None and search.found:
            return "found-not-counted"
        read = self._read(WINDOW_DAYS)
        if read is None or not (read.due or read.held):
            return "nothing-recorded"
        # With files held the share is unknown, and at most what is known.
        share = read.share if read.share is not None or not read.due else read.read / read.due
        if share is not None and share < ENOUGH_READ:
            return "too-little-read" if _switched_on(self.home, "occasions.reader_enabled") else "reader-off"
        if read.held:
            return "files-held"
        if placed > self.now - timedelta(days=IN_PLACE_DAYS):
            return "too-new"
        searched = chrono.to_dt(searched_at)
        if searched is None or searched < self.now - timedelta(days=SEARCH_DAYS):
            return "not-searched"
        return None

    def _sentence(self, record: Record, row: dict, behind: int) -> str:
        if row["state"] == "not-needed":
            return f"Looked for in {WINDOW_DAYS} days of work, did not come up."
        if row["reason"]:
            plain = {
                "cannot-tell": "Self-learn could not tell whether this lesson came up.",
                "no-placement-date": "We do not know when this lesson was put in place, so its moments cannot be "
                                     "counted.",
                "came-up-earlier": f"Did not come up in {self.days} days, but it did earlier in the last "
                                   f"{WINDOW_DAYS}.",
                "found-not-counted": "A search found a moment for this lesson, but it is not among the counted "
                                     "ones, so we cannot say it did not come up.",
            }.get(row["reason"])
            if plain:
                return plain
            why = {
                "nothing-recorded": "no work has been recorded for this yet",
                "reader-off": "the nightly reader is off, so too little of the work was read",
                "too-little-read": "too little of the work was read",
                "files-held": "some of the work could not be read yet",
                "too-new": f"it has been in place for less than {IN_PLACE_DAYS} days",
                "not-searched": "it has not been searched for in its current wording lately",
            }[row["reason"]]
            return f"Not seen to come up, but we have not looked enough to say: {why}."
        return self.came_up(record) + {
            "misplaced": f" The trouble it warns of happened {_times(behind)} while the agent did not have it.",
            "too-weak": f" The agent had it and did not follow it {_times(behind)}.",
            "hook-gap": f" The hook said nothing {_times(behind)}.",
            "fine-without-it": f" It went as the lesson wants {_times(row['followed'])} without it, "
                               "and no trouble was seen.",
        }.get(row["state"], "")


def _placed_at(record: Record) -> datetime | None:
    placed = chrono.to_dt((record.routing or {}).get("routed_at"))
    return placed.astimezone(timezone.utc) if placed is not None else None


def _sessions(events: Iterable[dict]) -> set[str]:
    return {session for event in events if (session := skill_loads.fire_session(event))}


def _to_change(events: list[dict]) -> list[tuple[str, list[dict]]]:
    missed = [e for e in events if e.get("presence") == "absent"
              and e["result"] == "problem" and e.get("checked") is True]
    unheeded = [e for e in events if e.get("presence") == "present"
                and e["result"] in ("ignored", "problem") and e.get("checked") is True]
    silent = [e for e in events if e.get("hook_silent") is True]
    holds = (len(missed) >= MISPLACED_OCCASIONS, len(_sessions(unheeded)) >= TOO_WEAK_SESSIONS,
             len(silent) >= HOOK_GAP_OCCASIONS)
    return [(state, behind) for state, behind, held
            in zip(TO_CHANGE, (missed, unheeded, silent), holds) if held]


def _coverage_sentence(read: Mapping[str, Any], days: int) -> str:
    """One plain line on how much was read, and roughly how much is missed."""
    held = read["held"]
    unread = f"{held} transcript{'s' if held != 1 else ''} could not be read yet"
    if not read["due"]:
        return (f"How much work there was in the last {days} days is not known: {unread}." if held
                else f"No work from the last {days} days was due to be read.")
    text = (f"Read {read['read']} of the {read['due']} pieces of work due to be read from the last "
            f"{days} days")
    if read["share"] is not None:
        # Rounded down: 79.6% must not read as the 80% that would have been enough.
        text += f" ({int(read['share'] * 100)}%)"
    if read["skipped"]:
        text += f", and {read['skipped']} more were {EARLIER_RULE}"
    text += "." if read["reader_enabled"] else "; the nightly reader is off."
    if held:
        text += f" {unread[0].upper()}{unread[1:]}, so the real share is not known."
    if read["reader_checked"]:
        text += (f" The weekly search went over some of that work again and found {_moments(read['reader_checked'])}; "
                 f"the reader had missed {read['reader_missed']}.")
    else:
        text += " How much the reader misses is not measured yet."
    return text


def _moments(n: int) -> str:
    return f"{n} moment{'s' if n != 1 else ''} when a lesson came up"


def summary(home: Path | str, *, days: int = WINDOW_DAYS, now: datetime | None = None,
            events: Iterable[dict] | None = None) -> Summary:
    """Every lesson's occasions in the last *days*, from one pass over the
    telemetry (*events*, when the caller has read it already)."""
    home = Path(home)
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    since = now - timedelta(days=max(days, WINDOW_DAYS))
    found: dict[str, list[tuple[datetime, dict]]] = {}
    for event in telemetry.read_events(home) if events is None else events:
        if not is_occasion(event) or not isinstance(event.get("record"), str):
            continue
        at = chrono.to_dt(event.get("occurred_at"))
        if at is not None and since <= at <= now:
            found.setdefault(event["record"], []).append((at.astimezone(timezone.utc), event))
    for rows in found.values():
        rows.sort(key=lambda row: row[0])
    return Summary(home, days, now, found)
