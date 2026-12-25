"""What a model says it found, held against the work it was shown.

The reader and the weekly search both ask "where did a lesson's moment come
up?" and get the same items back. Code decides which of them stand; the time,
the uuid and whether the lesson was there never come from the model.
"""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import miner, refs
from ..mining import tools
from ..mining.check import _shown_match
from ..portrait.call import CallFailed
from ..records import Record
from . import pieces as cutting, presence
from .pieces import Piece
from .store import Occasion

#: The weightiest first: of two answers about one lesson in one piece, the one
#: that says something went wrong is kept.
RESULTS = ("problem", "ignored", "followed", "unclear")
QUOTE_MAX = 200
WHAT_MAX = 160


def label(n: int) -> str:
    """How the *n*-th piece of a call (from 0) is named to the model."""
    return f"P{n + 1}"


def _number(value: object, letter: str) -> int | None:
    if isinstance(value, str):
        value = value.strip().removeprefix(letter)
        return int(value) if value.isdecimal() else None
    return value if type(value) is int else None


def _moment(piece: Piece, line: int, shown: str) -> tuple[str, str | None]:
    """The entry's own time and uuid. When the file no longer holds what the
    piece was cut from: the piece's time, and no uuid."""
    try:
        entry = refs._entry(refs._lines(Path(piece.path))[line - 1])
        if entry and shown in (cutting._text(entry, True), cutting._text(entry, False)):
            return str(entry["timestamp"]), miner._ref_uuid(entry)
    except (OSError, IndexError, RecursionError):
        pass
    return piece.at, None


def check_items(items: Iterable[object], pieces: Sequence[Piece],
                lessons: Mapping[str, Collection[str]]) -> tuple[list[dict[str, Any]], list[str]]:
    """``(good, dropped)``. An item is ``{lesson, piece, line, quote, result,
    what}``. *pieces* are in the order the call showed them, named by
    :func:`label`; *lessons* gives, for each piece's id, the lessons asked
    about for that piece. A good item is ``{piece_id, lesson, line, at, uuid,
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
        piece, lesson, quote = pieces[n - 1], item.get("lesson"), item.get("quote")
        shown = rows[n - 1].get(str(line))
        if isinstance(quote, str):
            quote = quote.removeprefix(f"L{line} ")
        if not isinstance(lesson, str) or lesson not in lessons.get(piece.id, ()):
            dropped.append("no such lesson")
        elif line is None or shown is None:
            dropped.append("no such line")
        elif not isinstance(quote, str) or not refs.fold(quote) or len(quote) > QUOTE_MAX or not _shown_match(quote, shown):
            dropped.append("quote not on the line")
        elif item.get("result") not in RESULTS:
            dropped.append("no such result")
        else:
            what = item.get("what")
            at, uuid = _moment(piece, line, shown)
            found = dict(piece_id=piece.id, lesson=lesson, line=line, at=at, uuid=uuid, result=item["result"],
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
        status="needs-check" if item["result"] in ("ignored", "problem") else "ready",
    )


@dataclass
class Tally:
    """What a group of calls came to. *stopped* is why no further call was
    started, in plain words."""

    calls: int = 0
    failed_calls: int = 0
    usage: Counter[str] = field(default_factory=Counter)
    cost_usd: float = 0.0
    stopped: str | None = None

    def add(self, answer: Any) -> None:
        self.calls += 1
        self.usage.update({k: n for k, n in (answer.usage or {}).items() if type(n) is int})
        self.cost_usd += answer.cost_usd or 0.0


def ask_all(tasks: Iterable[Any], ask: Callable[[Any], Any], take: Callable[[Any, Any], None], *, parallel: int) -> Tally:
    """Ask for every task, the first alone (it fills the prompt cache for the
    others), then *parallel* at once. *take* gets each answer as it arrives,
    on the caller's own thread. A passing failure is tried once more; one of
    the environment (no login, a limit reached) ends the run."""
    def twice(task: Any) -> Any:
        try:
            return ask(task)
        except CallFailed as exc:
            if not exc.transient:
                raise
        return ask(task)

    tally, queue, width = Tally(), deque(tasks), 1
    with ThreadPoolExecutor(max_workers=max(1, min(8, parallel))) as pool:
        running: dict[Future, Any] = {}
        while queue or running:
            while queue and tally.stopped is None and len(running) < width:
                task = queue.popleft()
                running[pool.submit(twice, task)] = task
            if not running:
                break
            for future in wait(running, return_when=FIRST_COMPLETED).done:
                task = running.pop(future)
                try:
                    answer = future.result()
                except CallFailed as exc:
                    if exc.environment:
                        tally.stopped = str(exc)
                    else:
                        tally.failed_calls += 1
                    continue
                tally.add(answer)
                take(task, answer)
            width = max(1, min(8, parallel))
    return tally
