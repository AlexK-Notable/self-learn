"""What a model says it found, held against the work it was shown.

The reader and the weekly search both ask "where did a lesson's moment come
up?" and get the same items back. Code decides which of them stand; the time,
the uuid and whether the lesson was there never come from the model.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import refs, usage
from ..mining import tools
from ..mining.check import _shown_match
from ..portrait.call import CallFailed
from ..primitives import chrono
from ..records import Record
from . import presence
from .pieces import Piece
from .store import Occasion, Store

#: The weightiest first: of two answers about one lesson in one piece, the one
#: that says something went wrong is kept.
RESULTS = ("problem", "ignored", "followed", "unclear")
QUOTE_MAX = 200
WHAT_MAX = 160
_FENCE = re.compile(r"```(?:json)?\s*\n(.*)\n\s*```", re.S | re.I)
#: The words a row starts with to say who is speaking.
_SPEAKERS = {"user", "brief", "agent", "tool", "result", "failed"}


def whole(text: str) -> dict[str, Any] | None:
    """The JSON object a reply consists of, at most with a code fence around
    all of it. A reply with other words may be a refusal that repeats the
    format it was asked for, and a refusal is not a reading."""
    text = text.strip()
    fenced = _FENCE.fullmatch(text)
    try:
        value = json.loads(fenced.group(1) if fenced else text, parse_int=lambda n: int(n) if len(n) < 10 else None)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def label(n: int) -> str:
    """How the *n*-th piece of a call (from 0) is named to the model."""
    return f"P{n + 1}"


def _number(value: object, letter: str) -> int | None:
    if isinstance(value, str):
        value = value.strip().removeprefix(letter)
        return int(value) if value.isdecimal() and len(value) < 10 else None
    return value if type(value) is int else None


def kept(text: str) -> bool:
    """Can it be written down at all? JSON can hold half a character."""
    try:
        text.encode()
    except UnicodeEncodeError:
        return False
    return True


def check_items(items: Iterable[object], pieces: Sequence[Piece], lessons: Mapping[str, Collection[str]],
                placed: Mapping[str, datetime | None] | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """``(good, dropped)``. An item is ``{lesson, piece, line, quote, result,
    what}``. *pieces* are in the order the call showed them, named by
    :func:`label`; *lessons* gives, for each piece's id, the lessons asked
    about for that piece; with *placed*, a line from before its lesson was
    placed is left out. A good item is ``{piece_id, lesson, line, at, uuid,
    result, what}``, one for each lesson and piece; *dropped* holds one short
    reason for each item left out."""
    good: dict[tuple[str, str], dict[str, Any]] = {}
    dropped: list[str] = []
    rows = [dict(row.removeprefix("L").split(" ", 1) for row in piece.text.split("\n")) for piece in pieces]
    for item in items:
        if not isinstance(item, dict):
            dropped.append("not an item")
            continue
        n, line = _number(item.get("piece"), "P"), _number(item.get("line"), "L")
        if n is None or not 1 <= n <= len(pieces):
            dropped.append("no such piece")
            continue
        piece, lesson, quote, what = pieces[n - 1], item.get("lesson"), item.get("quote"), item.get("what")
        shown = rows[n - 1].get(str(line))
        moment = None if line is None else piece.moment(line)
        when = chrono.to_dt(moment[0]) if moment else None
        since = (placed or {}).get(lesson) if isinstance(lesson, str) else None
        if isinstance(quote, str):
            quote = quote.removeprefix(f"L{line} ")
        if not isinstance(lesson, str) or lesson not in lessons.get(piece.id, ()):
            dropped.append("no such lesson")
        elif line is None or shown is None:
            dropped.append("no such line")
        elif (not isinstance(quote, str) or not set(refs.fold(quote).split()) - _SPEAKERS or len(quote) > QUOTE_MAX
              or not _shown_match(quote, shown)):
            dropped.append("quote not on the line")
        elif item.get("result") not in RESULTS:
            dropped.append("no such result")
        elif isinstance(what, str) and not kept(what):
            dropped.append("text that cannot be kept")
        elif moment is None or when is None:
            dropped.append("no time for the line")
        elif since is not None and when < since:
            dropped.append("before the lesson was placed")
        else:
            found = dict(piece_id=piece.id, lesson=lesson, line=line, at=moment[0], uuid=moment[1], result=item["result"],
                         what=tools.clip(what, WHAT_MAX) if isinstance(what, str) else "")
            earlier = good.get((lesson, piece.id))
            if earlier:
                dropped.append("said twice")
            if not earlier or RESULTS.index(found["result"]) < RESULTS.index(earlier["result"]):
                good[lesson, piece.id] = found
    return list(good.values()), dropped


def occasion(home: Path, piece: Piece, record: Record, item: Mapping[str, Any], found_by: str) -> Occasion:
    """A good item as the store keeps it. What would change a lesson waits
    for the second look."""
    there, hook_silent = presence.judge(home, piece, record, item["at"])
    return Occasion(
        lesson=record.id, piece_id=piece.id, line=item["line"], uuid=item["uuid"], at=item["at"], what=item["what"],
        result=item["result"], found_by=found_by, presence=there, hook_silent=hook_silent, checked=False,
        status="needs-check" if item["result"] in ("ignored", "problem", "unclear") else "ready",
    )


def finish(store: Store, part: str, apply: Callable[[dict[str, Any]], int]) -> dict[str, int]:
    """Apply the answers *part* saved and did not get to. One that can never
    be applied is set aside, and the others go on; trouble with the disk or
    the store itself is no fault of the answer and is raised."""
    done = {"found": 0, "set_aside": 0}
    for saved in store.answers(landed=False):
        if saved["answer"].get("part") != part:
            continue
        try:
            done["found"] += apply(saved)
        except (ValueError, TypeError, LookupError, AttributeError, OverflowError,
                sqlite3.DataError, sqlite3.IntegrityError, sqlite3.InterfaceError):
            store.set_answer_aside(saved["call"])
            done["set_aside"] += 1
    return done


@dataclass
class Tally:
    """What a group of calls came to. *calls* counts every request that was
    sent, a second try too; each brought a usable answer or failed. *stopped*
    is why no further call was started, in plain words."""

    calls: int = 0
    usable: int = 0
    failed_calls: int = 0
    usage: Counter[str] = field(default_factory=Counter)
    cost_usd: float = 0.0
    stopped: str | None = None

    def add(self, outcome: Any, usable: bool) -> None:
        """*outcome* is an answer or the failure in place of one."""
        if not getattr(outcome, "sent", True):
            return
        sends = getattr(outcome, "sends", 1)
        self.calls += sends
        self.usable += usable
        self.failed_calls += sends - usable
        self.usage.update({k: n for k, n in (outcome.usage or {}).items() if type(n) is int})
        cost = outcome.cost_usd
        self.cost_usd += (getattr(outcome, "estimated_usd", None) if cost is None else cost) or 0.0

    def report(self) -> dict[str, Any]:
        """The shape every part of a run gives back; *note* is what a person
        should know about how it was done."""
        return {"calls": self.calls, "usable": self.usable, "failed_calls": self.failed_calls, "stopped": self.stopped,
                "usage": dict(self.usage), "cost_usd": round(self.cost_usd, 6), "note": None}


def ask_all(tasks: Iterable[Any], ask: Callable[[Any], Any], take: Callable[[Any, Any], bool | None], *,
            parallel: int, calls: int | None = None, prime: Collection[int] = ()) -> Tally:
    """Ask for every task, the first alone (it fills the prompt cache for the
    others), then *parallel* at once. A task is drawn from *tasks* only when
    its call is about to start. *take* gets each answer as it arrives, on the
    caller's own thread, and returns False for one that was of no use.

    At each zero-based position in *prime*, wait for the OpenAI write
    before starting more. If the router chooses another account first,
    resume submissions immediately. Keep taking other answers meanwhile.
    The router owns retries. Reserve each send under one lock across the
    workers and retain the costs of earlier tries if the last place ran out."""
    from ..accounts import route

    halt = threading.Event()
    guard = threading.Lock()
    remaining = calls

    class Exhausted(Exception):
        pass

    def take_call():
        nonlocal remaining
        with guard:
            if halt.is_set() or remaining == 0:
                raise Exhausted
            if remaining is not None:
                remaining -= 1

        def undo():
            nonlocal remaining
            with guard:
                if remaining is not None:
                    remaining += 1
        return undo

    def tries(task: Any, release: Future[None] | None) -> Any:
        try:
            with route.allowance(take_call, halt, release=release):
                return ask(task)
        except CallFailed as exc:
            if exc.environment:
                halt.set()
            return exc
        except Exhausted as exc:
            halt.set()
            return exc

    tally, error, width, last = Tally(), None, 1, object()
    left, wide = iter(tasks), max(1, min(8, parallel))
    drawn = 0
    with ThreadPoolExecutor(max_workers=wide) as pool:
        running: dict[Future, Any] = {}
        warming = None
        release: Future[None] | None = None
        while True:
            try:
                while warming is None and not halt.is_set() and len(running) < width:
                    if (task := next(left, last)) is last:
                        break
                    # The initial call always runs alone, on every account.
                    release = Future() if drawn and drawn in prime else None
                    future = pool.submit(usage.carry(tries), task, release)
                    running[future] = task
                    if release is not None:
                        warming = future
                    drawn += 1
            except Exception as exc:  # noqa: BLE001 -- raised below
                error = error or exc
                halt.set()
            if not running:
                break
            pending = [*running, release] if release is not None else list(running)
            done = wait(pending, return_when=FIRST_COMPLETED).done
            if release is not None and (release in done or warming in done):
                done.discard(release)
                warming = release = None
            for future in done:
                task = running.pop(future)
                try:
                    outcome = future.result()
                    if isinstance(outcome, Exhausted):
                        if getattr(outcome, "sent", False):
                            tally.add(outcome, False)
                        continue
                    if isinstance(outcome, CallFailed):
                        tally.add(outcome, False)
                        if outcome.environment:
                            tally.stopped = tally.stopped or str(outcome)
                    else:
                        usable = False
                        try:
                            usable = take(task, outcome) is not False
                        finally:
                            tally.add(outcome, usable)
                            if (say := getattr(outcome, "used", None)) is not None:
                                say(usable)
                except Exception as exc:  # noqa: BLE001 -- raised below
                    error = error or exc
                    halt.set()
            width = wide
    if drawn:
        usage.limit("occasions.parallel", 0, min(drawn, wide), reached=drawn > wide, value=wide)
    if error:
        raise error
    return tally
