"""``<ledger>/user-moments.jsonl``: the evidence, append only.

Two kinds of row. A ``moment`` is one thing the person said or chose that
shows something about them; a later row with the same id takes its place. A ``read`` row says how far a chunk got
(``through``, the time of its last turn, even when passed over). The
furthest timestamp is the bookmark for transcripts without a pending retry."""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any, NamedTuple

from .. import intents, user_model

MOODS = ("plain", "warm", "joking", "tired", "frustrated", "unsure")


class Skipped(NamedTuple):
    turns: int
    sessions: int
    first: str | None
    last: str | None


class Store(NamedTuple):
    moments: dict[str, dict]   #: by id, oldest first
    through: str               #: "" before the first reading
    turns: int
    sessions: int
    skipped: Skipped
    read_ids: set[str]          #: handled turn ids in the requested retry window


def path(home: Path) -> Path:
    return home / "user-moments.jsonl"


def jsonl(file: Path) -> list[dict]:
    """The rows of a ledger JSONL file. A damaged row is left out: one bad
    line must not take away everything known about the person."""
    try:
        lines = file.read_text(encoding="utf-8").split("\n")
    except FileNotFoundError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line) if line.strip() else None
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def load(home: Path, *, retry_after: str | None = None) -> Store:
    found: dict[str, dict] = {}
    sessions: set[str] = set()
    skipped_sessions: set[str] = set()
    read_ids: set[str] = set()
    skipped_from, skipped_to = "", ""
    missing_start = False
    skipped_turns = 0
    through, turns = "", 0
    for row in jsonl(path(home)):
        if row.get("op") == "read":
            end = str(row.get("through") or "")
            through = max(through, end)
            if retry_after is not None and end > retry_after:
                read_ids.update(row.get("turn_ids") or [])
            if row.get("passed_over"):
                start = str(row.get("from") or "")
                missing_start |= not start
                if start:
                    skipped_from = min(skipped_from or start, start)
                skipped_to = max(skipped_to, end)
                skipped_turns += int(row.get("turns") or 0)
                skipped_sessions.update(row.get("sessions") or [])
            else:
                turns += int(row.get("turns") or 0)
                sessions.update(row.get("sessions") or [])
        elif row.get("op") == "moment" and row.get("id"):
            found[row["id"]] = row
    ordered = dict(sorted(found.items(), key=lambda kv: str(kv[1].get("at"))))
    first = local_day(skipped_from) if not missing_start else None
    last = local_day(skipped_to)
    skipped = Skipped(skipped_turns, len(skipped_sessions),
                      first.isoformat() if first else None, last.isoformat() if last else None)
    return Store(ordered, through, turns, len(sessions), skipped, read_ids)


def new_id() -> str:
    return "mo-" + uuid.uuid4().hex[:8]


def as_row(row: dict[str, Any]) -> str:
    """*row* exactly as its file will hold it."""
    return json.dumps(row, ensure_ascii=False, sort_keys=True)


def with_rows(file: Path, rows: list[dict[str, Any]]) -> str:
    """The text of *file* with *rows* added."""
    old = file.read_text(encoding="utf-8") if file.exists() else ""
    if old and not old.endswith("\n"):
        old += "\n"
    return old + "".join(as_row(r) + "\n" for r in rows)


def append(home: Path, file: Path, rows: list[dict[str, Any]], *, subject: str) -> None:
    """Add rows to a ledger JSONL file in one commit."""
    with intents.ledger_write(home) as recovered:
        intents.announce_recovered(recovered)
        user_model.commit_files(home, {file: with_rows(file, rows)}, op="user-model", subject=subject)


def session_of(moment: dict) -> str:
    return str(moment.get("ref") or "").removeprefix("transcript:").partition("#")[0]


def local_day(at: str | None) -> date | None:
    """The calendar day in the same local time zone as the moment list."""
    if not at:
        return None
    try:
        return datetime.fromisoformat(str(at)).astimezone().date()
    except ValueError:
        return None


def day_words(at: str | None) -> str:
    """``2026-12-03T...`` as ``3 December``."""
    day = local_day(at)
    return f"{day.day} {day.strftime('%B')}" if day else str(at or "")[:10]


_COUNT = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")


def times(n: int) -> str:
    return {1: "once", 2: "twice"}.get(n, f"{_COUNT[n] if n < len(_COUNT) else n} times")


def nights(n: int) -> str:
    return f"{_COUNT[n] if n < len(_COUNT) else n} night{'' if n == 1 else 's'}"


def strength(entry: dict, known: dict[str, dict], who: str = "you") -> str:
    """How much stands behind an entry, in a sentence, counted afresh each
    time from the evidence itself."""
    seen = [known[m] for m in entry.get("moments") or [] if m in known]
    against = [m for m in entry.get("against") or [] if m in known]
    if entry.get("source") == "own-words":
        text = "You told me this yourself." if who == "you" else "The person's own words."
    elif not seen and str(entry.get("ref")).startswith("discussion:"):
        text = f"{'You' if who == 'you' else 'They'} worked this out in a conversation about this model."
    elif not seen:
        text = "Noticed while going over decisions, not from a conversation read in full."
    else:
        talks = len({session_of(m) for m in seen})
        last = day_words(max(str(m.get("at")) for m in seen))
        if len(seen) == 1:
            text = f"Seen once, on {last}."
        else:
            text = (f"Seen {times(len(seen))}, "
                    + ("all in one conversation" if talks == 1 else f"in {talks} conversations")
                    + f", last on {last}.")
    if against:
        text += f" {times(len(against)).capitalize()} {who} did the opposite."
    return text
