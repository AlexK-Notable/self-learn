"""Claude Code session evidence, collected by the nightly skill sweep.

The cache keeps a single row per (session, lesson). Keep the times of
individual deliveries inside it: a resumed session can straddle the
requested window. Contributions are keyed by source so a truncated file
can be replaced without losing its siblings or counting a warning twice.
No transcript text, commands or file paths go into the database.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .primitives import chrono, names

# Match the compiler's line ending, never an id mentioned in the prose.
_LINE = re.compile(r"\(lrn-([0-9a-f]{8})\)\*{0,2}[ \t\r]*$", re.MULTILINE)
_WARNING = re.compile(r"^self-learn (lrn-[0-9a-f]{8}):")
_BLOCK = re.compile(r"^PreToolUse:\S+ hook error: \[[^\]]*\]: self-learn (lrn-[0-9a-f]{8}):")


def _texts(content: object) -> list[str]:
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        raise ValueError
    return [block["text"] for block in content if block.get("type") == "text"]


@dataclass
class Scan:
    """New complete rows from one file. Unknown shapes never supply a zero."""

    session: str
    offset: int
    position: int = 0
    first_load: str | None = None
    last_at: str | None = None
    bad_rows: int = 0
    hits: dict[str, list[tuple[str, str]]] = field(default_factory=dict)

    def _hit(self, lesson: str, how: str, stamp: str | None) -> None:
        if not stamp:
            raise ValueError
        self.hits.setdefault(lesson, []).append((how, stamp))

    def _lines(self, text: str, how: str, stamp: str | None) -> None:
        for suffix in set(_LINE.findall(text)):
            self._hit(f"lrn-{suffix}", how, stamp)

    def observe(self, row: dict, stamp: str | None, *, skill: bool) -> None:
        """Recognize evidence only in its own envelope. The caller counts
        any decoding or shape exception and advances to the next row."""
        if stamp and (not self.last_at or self.last_at < stamp):
            self.last_at = stamp
        if not isinstance(row["type"], str):
            raise ValueError
        if row["type"] == "attachment":
            item = row["attachment"]
            kind = item["type"]
            if not isinstance(kind, str):
                raise ValueError
            if kind == "instructions":
                if not isinstance(item["files"], list) or not stamp:
                    raise ValueError
                for file in item["files"]:
                    if file.get("type") != "AutoMem":
                        self._lines(file["content"], "start", stamp)
                self.first_load = min(self.first_load or stamp, stamp)
            elif kind == "nested_memory":
                content = item["content"]
                if isinstance(content, dict):
                    content = content["content"]
                self._lines(content, "on_demand", stamp)
            elif kind == "hook_additional_context":
                content = item["content"]
                for text in content if isinstance(content, list) else [content]:
                    if match := _WARNING.match(text):
                        self._hit(match[1], "warned", stamp)
        elif row["type"] == "user":
            content = row["message"]["content"]
            if not isinstance(content, (list, str)):
                raise ValueError
            if skill:
                self._lines("\n".join(_texts(content)), "skill", stamp)
            if isinstance(content, list):
                for block in content:
                    if block.get("type") == "tool_result" and block.get("is_error") is True:
                        if match := _BLOCK.match(" ".join(_texts(block["content"]))):
                            self._hit(match[1], "blocked", stamp)


def _path(cache: Path) -> Path:
    return cache / "skill-loads" / "rule-evidence.sqlite3"


def _reader(cache: Path) -> sqlite3.Connection:
    return sqlite3.connect(_path(cache).absolute().as_uri() + "?mode=ro", uri=True, timeout=1)


def source_key(path: Path) -> str:
    return hashlib.sha256(bytes(path)).hexdigest()


def offsets(cache: Path) -> dict[str, int]:
    """Independent of skill spooling. Missing cache means backfill, even
    when the skill sweep's state already points to the end of every file."""
    if not _path(cache).is_file():
        return {}
    with closing(_reader(cache)) as db:
        return dict(db.execute("SELECT source, position FROM files"))


# A session with no recognized inventory, or any undecodable rows, cannot
# establish absence. A subagent contributes to its parent's inventory.
_COVERAGE = """
    SELECT session, min(first_load) AS first_load, max(last_at) AS last_at,
           sum(bad_rows) AS bad_rows FROM files GROUP BY session
"""
_KNOWN = "first_load IS NOT NULL AND bad_rows = 0"


def _save_session(db: sqlite3.Connection, session: str, scans: dict[str, Scan]) -> int:
    """Merge the main file and every changed subagent before writing a
    lesson. A rescan replaces only the corresponding file's deliveries."""
    reset = {source for source, scan in scans.items() if not scan.offset}
    updates: dict[str, dict[str, list[tuple[str, str]]]] = {}
    for source, scan in scans.items():
        if source in reset:
            db.execute("DELETE FROM files WHERE source=?", (source,))
        db.execute("""INSERT INTO files VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(source) DO UPDATE SET position=excluded.position,
            first_load=coalesce(files.first_load, excluded.first_load),
            last_at=max(coalesce(files.last_at,''), coalesce(excluded.last_at,'')),
            bad_rows=files.bad_rows + excluded.bad_rows""",
            (source, session, scan.position, scan.first_load, scan.last_at, scan.bad_rows))
        for lesson, hits in scan.hits.items():
            updates.setdefault(lesson, {})[source] = hits

    if not updates and not reset:
        return 0
    previous = dict(db.execute("SELECT lesson, traces FROM rules WHERE session=?", (session,)))
    changed = 0
    for lesson in updates.keys() | (previous.keys() if reset else set()):
        traces = json.loads(previous.get(lesson, "{}"))
        if lesson not in updates and reset.isdisjoint(traces):
            continue
        for source in reset.intersection(traces):
            del traces[source]
        for source, hits in updates.get(lesson, {}).items():
            traces.setdefault(source, []).extend(hits)
        if traces:
            db.execute("INSERT OR REPLACE INTO rules VALUES (?, ?, ?)",
                       (session, lesson, json.dumps(traces, separators=(",", ":"))))
        else:
            db.execute("DELETE FROM rules WHERE session=? AND lesson=?", (session, lesson))
        changed += 1
    return changed


def save(cache: Path, scans: dict[str, Scan], excluded: set[str]) -> tuple[int, int]:
    """Commit observations and their byte offsets together. Return distinct
    lesson/session rows touched and sessions with unknown coverage this run."""
    path = _path(cache)
    path.parent.mkdir(parents=True, exist_ok=True)
    sessions: dict[str, dict[str, Scan]] = {}
    for source, scan in scans.items():
        if scan.session not in excluded:
            sessions.setdefault(scan.session, {})[source] = scan
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS files (
            source TEXT PRIMARY KEY, session TEXT, position INTEGER,
            first_load TEXT, last_at TEXT, bad_rows INTEGER)""")
        db.execute("CREATE INDEX IF NOT EXISTS by_session ON files(session)")
        db.execute("""CREATE TABLE IF NOT EXISTS rules (
            session TEXT, lesson TEXT, traces TEXT, PRIMARY KEY(session, lesson))""")
        for session in excluded:
            db.execute("DELETE FROM files WHERE session=?", (session,))
            db.execute("DELETE FROM rules WHERE session=?", (session,))
        changed = sum(_save_session(db, session, files) for session, files in sessions.items())
        known = {row[0] for row in db.execute(f"SELECT session FROM ({_COVERAGE}) WHERE {_KNOWN}")}
    return changed, len(sessions.keys() - known)


def presence(home: Path | str, session: str) -> set[str] | None:
    """Return lesson ids observed in this session (including its subagents).
    An empty set means a readable inventory with no lessons. None means
    presence could not be observed, including missing or damaged evidence."""
    try:
        with closing(_reader(names.home_cache(home))) as db:
            rows = db.execute(f"""SELECT lesson FROM ({_COVERAGE})
                LEFT JOIN rules USING(session) WHERE session=? AND {_KNOWN}""", (session,)).fetchall()
            return {lesson for (lesson,) in rows if lesson} if rows else None
    except (sqlite3.Error, OSError):
        return None


@dataclass
class Counts:
    sessions: int = 0
    last_at: str | None = None
    how: Counter[str] = field(default_factory=Counter)
    last_by_way: dict[str, str] = field(default_factory=dict)
    warned: int = 0
    blocked: int = 0
    hook_sessions: int = 0
    last_hook_at: str | None = None


@dataclass
class Window:
    observed_since: str | None = None
    observed_sessions: int = 0
    unobserved_sessions: int = 0
    lessons: dict[str, Counts] = field(default_factory=dict)

    def for_lesson(self, lesson: str) -> Counts | None:
        """Distinct sessions, last delivery, sessions per way, and hook
        totals in this window. None if no session could be observed."""
        return self.lessons.get(lesson, Counts()) if self.observed_sessions else None


def window(home: Path | str, *, days: int = 30, now: datetime | None = None) -> Window:
    """One read for all lessons, from *days* ago through *now* (UTC).
    Call .for_lesson(id) for each rule. No replacement credit for delivery."""
    now = now.astimezone(timezone.utc) if now else datetime.now(timezone.utc)
    start, end = chrono.now_iso(now - timedelta(days=days)), chrono.now_iso(now)
    result = Window()
    try:
        with closing(_reader(names.home_cache(home))) as db:
            db.execute("BEGIN")
            result.observed_since, result.observed_sessions, result.unobserved_sessions = db.execute(f"""
                SELECT min(first_load) FILTER (WHERE {_KNOWN} AND first_load <= :end),
                       count(*) FILTER (WHERE {_KNOWN} AND last_at BETWEEN :start AND :end),
                       count(*) FILTER (WHERE NOT ({_KNOWN}) AND last_at BETWEEN :start AND :end)
                FROM ({_COVERAGE})""", {"start": start, "end": end}).fetchone()
            for lesson, raw in db.execute(f"""
                SELECT lesson, traces FROM ({_COVERAGE}) JOIN rules USING(session)
                WHERE {_KNOWN} AND last_at BETWEEN ? AND ?""", (start, end)):
                hits = [(way, at) for source in json.loads(raw).values()
                        for way, at in source if start <= at <= end]
                if not hits:
                    continue
                counts = result.lessons.setdefault(lesson, Counts())
                counts.sessions += 1
                counts.how.update({way for way, _ in hits})
                for way, at in hits:
                    counts.last_by_way[way] = max(counts.last_by_way.get(way, ""), at)
                counts.last_at = max(counts.last_by_way.values())
                hooks = [(way, at) for way, at in hits if way in ("warned", "blocked")]
                if hooks:
                    counts.hook_sessions += 1
                    counts.last_hook_at = max(counts.last_hook_at or "", max(at for _, at in hooks))
                    counts.warned += sum(way == "warned" for way, _ in hooks)
                    counts.blocked += sum(way == "blocked" for way, _ in hooks)
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError):
        return Window()
    return result
