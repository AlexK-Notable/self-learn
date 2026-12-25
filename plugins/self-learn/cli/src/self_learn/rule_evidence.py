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
from collections.abc import Mapping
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


# Way, sweep second, exact delivery time, and optional tool ID hash
# (replaced by the call time when saved). Older traces have only two fields.
_Trace = tuple[str, str, str | None, str | None]
_HOOKS = ("warned", "blocked")
# Old traces lack a tool ID. The longest measured delay was 1,193 seconds.
_UNLINKED_DELAY = timedelta(minutes=20)


def _tool_key(value: object) -> str | None:
    if isinstance(value, str) and value:
        return hashlib.sha256(value.encode()).hexdigest()
    return None


@dataclass
class Scan:
    """New complete rows from one file. Unknown shapes never supply a zero."""

    session: str
    offset: int
    position: int = 0
    history_at: int = 0
    history_end: int | None = None
    reset: bool = False
    first_load: str | None = None
    last_at: str | None = None
    bad_rows: int = 0
    guard_errors: int = 0
    hits: dict[str, list[_Trace]] = field(default_factory=dict)
    calls: dict[str, str] = field(default_factory=dict)
    results: set[str] = field(default_factory=set)
    _at: str | None = None

    def _hit(self, lesson: str, how: str, stamp: str | None, tool=None) -> None:
        if not stamp:
            raise ValueError
        self.hits.setdefault(lesson, []).append((how, stamp, self._at, _tool_key(tool)))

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
        self._at = row.get("timestamp") if stamp else None
        if row["type"] == "assistant" and self._at:
            content = (row.get("message") or {}).get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        if key := _tool_key(block.get("id")):
                            self.calls[key] = self._at
        elif row["type"] == "attachment":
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
                        self._hit(match[1], "warned", stamp, item.get("toolUseID"))
        elif row["type"] == "user":
            content = row["message"]["content"]
            if not isinstance(content, (list, str)):
                raise ValueError
            if skill:
                self._lines("\n".join(_texts(content)), "skill", stamp)
            if isinstance(content, list):
                for block in content:
                    if block.get("type") != "tool_result":
                        continue
                    if key := _tool_key(block.get("tool_use_id")):
                        self.results.add(key)
                    if block.get("is_error") is True:
                        message = " ".join(_texts(block["content"])).rstrip()
                        if match := _BLOCK.match(message):
                            if message.endswith("failing closed"):
                                self.guard_errors += 1
                            else:
                                self._hit(match[1], "blocked", stamp, block.get("tool_use_id"))


def _path(cache: Path) -> Path:
    return cache / "skill-loads" / "rule-evidence.sqlite3"


def _reader(cache: Path) -> sqlite3.Connection:
    return sqlite3.connect(_path(cache).absolute().as_uri() + "?mode=ro", uri=True, timeout=1)


def source_key(path: Path) -> str:
    return hashlib.sha256(bytes(path)).hexdigest()


@dataclass
class Cursor:
    """The live tail and, while catching up, a separate older byte range."""

    position: int = 0
    history_at: int = 0
    history_end: int | None = None


def _discard_broken(cache: Path) -> None:
    """Only the rebuildable rule cache, never the skill-event cursors."""
    _path(cache).unlink(missing_ok=True)


def _broken(path: Path, required=frozenset({"rules", "files"})) -> bool:
    """Rebuild only on confirmed damage. Busy, permissions and I/O errors
    must propagate to the sweep's unavailable-cache branch."""
    try:
        with closing(sqlite3.connect(path, timeout=1)) as db:
            db.execute("BEGIN IMMEDIATE")
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            return not required <= tables or db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",)
    except sqlite3.DatabaseError as exc:
        if getattr(exc, "sqlite_errorcode", 0) & 255 in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            return True
        raise


def prepare(cache: Path, candidates: dict[str, tuple[str, int, int]]) -> tuple[dict[str, Cursor], bool]:
    """Freeze the initial backlog before reading any history. The existing
    skill cursor, when present, separates history from new appends. A file
    discovered after initialization is new work, outside the time budget."""
    path = _path(cache)
    path.parent.mkdir(parents=True, exist_ok=True)
    rebuilt = path.is_file() and _broken(path)
    if rebuilt:
        _discard_broken(cache)
    fresh = not path.exists()
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS files (
            source TEXT PRIMARY KEY, session TEXT, position INTEGER,
            first_load TEXT, last_at TEXT, bad_rows INTEGER,
            history_at INTEGER DEFAULT 0, history_end INTEGER)""")
        columns = {row[1] for row in db.execute("PRAGMA table_info(files)")}
        if "open_tools" not in columns:
            db.execute("ALTER TABLE files ADD COLUMN open_tools TEXT DEFAULT '{}'")
        if "history_at" not in columns:
            db.execute("ALTER TABLE files ADD COLUMN history_at INTEGER DEFAULT 0")
            db.execute("ALTER TABLE files ADD COLUMN history_end INTEGER")
        db.execute("CREATE INDEX IF NOT EXISTS by_session ON files(session)")
        db.execute("""CREATE TABLE IF NOT EXISTS rules (
            session TEXT, lesson TEXT, traces TEXT, PRIMARY KEY(session, lesson))""")
        cursors = {key: Cursor(position, at, end) for key, position, at, end in db.execute(
            "SELECT source, position, history_at, history_end FROM files")}
        for key, cursor in cursors.items():
            if cursor.history_end is not None and key not in candidates:
                # A vanished file cannot complete its inventory.
                db.execute("UPDATE files SET history_end=NULL, bad_rows=bad_rows+1 WHERE source=?", (key,))
        for key, (session, size, skill_offset) in candidates.items():
            if key in cursors or not (fresh or skill_offset):
                continue
            end = skill_offset or size
            db.execute("""INSERT INTO files(source, session, position, bad_rows, history_end)
                          VALUES (?, ?, ?, 0, ?)""", (key, session, end, end))
            cursors[key] = Cursor(end, 0, end)
    return cursors, rebuilt


# A session with no recognized inventory, or any undecodable rows, cannot
# establish absence. A subagent contributes to its parent's inventory.
_COVERAGE = """
    SELECT session, min(first_load) AS first_load, max(last_at) AS last_at,
           sum(bad_rows) + count(history_end) AS bad_rows FROM files GROUP BY session
"""
_KNOWN = "first_load IS NOT NULL AND bad_rows = 0"


def _save_session(db: sqlite3.Connection, session: str, scans: dict[str, Scan]) -> int:
    """Merge the main file and every changed subagent before writing a
    lesson. A rescan replaces only the corresponding file's deliveries."""
    reset = {source for source, scan in scans.items() if scan.reset}
    updates: dict[str, dict[str, list[_Trace]]] = {}
    for source, scan in scans.items():
        if source in reset:
            db.execute("DELETE FROM files WHERE source=?", (source,))
        # Join a PreToolUse answer to its exact call across incremental sweeps.
        # Only unanswered calls survive the transaction, keyed by hashed tool ID.
        old = db.execute("SELECT open_tools FROM files WHERE source=?", (source,)).fetchone()
        calls = json.loads(old[0]) if old else {}
        calls.update(scan.calls)
        for lesson, hits in scan.hits.items():
            updates.setdefault(lesson, {})[source] = [
                (way, at, exact, calls.get(key)) for way, at, exact, key in hits]
        for key in scan.results:
            calls.pop(key, None)
        db.execute("""INSERT INTO files(source,session,position,first_load,last_at,bad_rows,
            history_at,history_end,open_tools) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source) DO UPDATE SET position=excluded.position,
            history_at=excluded.history_at, history_end=excluded.history_end, open_tools=excluded.open_tools,
            first_load=coalesce(min(files.first_load, excluded.first_load), files.first_load, excluded.first_load),
            last_at=max(coalesce(files.last_at,''), coalesce(excluded.last_at,'')),
            bad_rows=files.bad_rows + excluded.bad_rows""",
            (source, session, scan.position, scan.first_load, scan.last_at, scan.bad_rows,
             scan.history_at, scan.history_end, json.dumps(calls)))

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


def save(cache: Path, scans: dict[str, Scan], excluded: set[str]) -> int:
    """Commit a batch of observations and both cursors together."""
    sessions: dict[str, dict[str, Scan]] = {}
    for source, scan in scans.items():
        if scan.session not in excluded:
            sessions.setdefault(scan.session, {})[source] = scan
    with closing(sqlite3.connect(_path(cache), timeout=1)) as db, db:
        for session in excluded:
            db.execute("DELETE FROM files WHERE session=?", (session,))
            db.execute("DELETE FROM rules WHERE session=?", (session,))
        return sum(_save_session(db, session, files) for session, files in sessions.items())


def coverage(cache: Path, sessions: set[str]) -> tuple[int, int]:
    """Remaining historical files and changed sessions of unknown coverage."""
    with closing(_reader(cache)) as db:
        remaining = db.execute("SELECT count(history_end) FROM files").fetchone()[0]
        known = {row[0] for row in db.execute(f"SELECT session FROM ({_COVERAGE}) WHERE {_KNOWN}")}
    return remaining, len(sessions - known)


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


def delivered(home: Path | str, source: str, session: str, lesson: str, before) -> bool | None:
    """A positive trace speaks for itself. Absence needs this file's complete
    inventory, already loaded at the cited moment. The sweep records seconds."""
    limit = chrono.to_dt(before)
    if limit is None:
        return None
    try:
        with closing(_reader(names.home_cache(home))) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("""SELECT files.*, traces FROM files
                LEFT JOIN rules ON rules.session=files.session AND rules.lesson=?
                WHERE files.session=? AND source=?""", (lesson, session, source)).fetchone()
        if row is None:
            return None
        second = limit.replace(microsecond=0)
        uncertain = False
        for way, at, *detail in json.loads(row["traces"] or "{}").get(source, []):
            stamp = chrono.to_dt(at)
            if stamp is None:
                return None
            exact = chrono.to_dt(detail[0]) if detail else None
            if way in _HOOKS:
                call = chrono.to_dt(detail[1]) if len(detail) > 1 else None
                if (exact or stamp) <= limit or call == limit:
                    return True
                if call is None and stamp - limit <= _UNLINKED_DELAY:
                    uncertain = True
            elif exact is not None:
                if exact < limit:
                    return True
            elif stamp < second:
                return True
            elif stamp == second:
                uncertain = True
        if "open_tools" in row.keys():
            if any(chrono.to_dt(at) == limit for at in json.loads(row["open_tools"]).values()):
                return None
        start, end = chrono.to_dt(row["first_load"]), chrono.to_dt(row["last_at"])
        if uncertain or row["bad_rows"] != 0 or row["history_end"] is not None:
            return None
        return False if start and end and start <= second <= end else None
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError):
        return None


def lesson_presence(inventory: set[str] | None, lesson: str, destination: str | None) -> str:
    """A silent hook or reference read leaves no delivery in the inventory."""
    if inventory is None:
        return "unknown"
    if lesson in inventory:
        return "present"
    return "unknown" if destination in ("hook", "reference") else "absent"


def credits_fire(event: Mapping[str, object]) -> bool:
    """Keep unknown and legacy fires in unattended decisions. Only proven absence disqualifies a fire."""
    return event.get("kind") == "fire" and event.get("presence") != "absent"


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
    files_left: int | None = None

    @property
    def look_back(self) -> dict:
        return {"complete": self.files_left == 0, "files_left": self.files_left}

    def for_lesson(self, lesson: str) -> Counts | None:
        """Distinct sessions, last delivery, sessions per way, and hook
        totals in this window. Any delivery proves presence. Zero requires
        a known session and a completed look-back. Otherwise return None."""
        if lesson in self.lessons:
            return self.lessons[lesson]
        return Counts() if self.observed_sessions and self.files_left == 0 else None


def window(home: Path | str, *, days: int = 30, now: datetime | None = None) -> Window:
    """One read for all lessons, from *days* ago through *now* (UTC).
    Call .for_lesson(id) for each rule. No replacement credit for delivery."""
    now = now.astimezone(timezone.utc) if now else datetime.now(timezone.utc)
    start, end = chrono.now_iso(now - timedelta(days=days)), chrono.now_iso(now)
    result = Window()
    try:
        with closing(_reader(names.home_cache(home))) as db:
            db.execute("BEGIN")
            result.files_left = db.execute("SELECT count(history_end) FROM files").fetchone()[0]
            result.observed_since, result.observed_sessions, result.unobserved_sessions = db.execute(f"""
                SELECT min(first_load) FILTER (WHERE {_KNOWN} AND first_load <= :end),
                       count(*) FILTER (WHERE {_KNOWN} AND last_at BETWEEN :start AND :end),
                       count(*) FILTER (WHERE NOT ({_KNOWN}) AND last_at BETWEEN :start AND :end)
                FROM ({_COVERAGE})""", {"start": start, "end": end}).fetchone()
            for lesson, raw in db.execute(f"""
                SELECT lesson, traces FROM ({_COVERAGE}) JOIN rules USING(session)
                WHERE last_at >= ?""", (start,)):
                hits = [(way, at) for source in json.loads(raw).values()
                        for way, at, *_ in source if start <= at <= end]
                if not hits:
                    continue
                counts = result.lessons.setdefault(lesson, Counts())
                counts.sessions += 1
                counts.how.update({way for way, _ in hits})
                for way, at in hits:
                    counts.last_by_way[way] = max(counts.last_by_way.get(way, ""), at)
                counts.last_at = max(counts.last_by_way.values())
                hooks = [(way, at) for way, at in hits if way in _HOOKS]
                if hooks:
                    counts.hook_sessions += 1
                    counts.last_hook_at = max(counts.last_hook_at or "", max(at for _, at in hooks))
                    counts.warned += sum(way == "warned" for way, _ in hooks)
                    counts.blocked += sum(way == "blocked" for way, _ in hooks)
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError):
        return Window()
    return result
