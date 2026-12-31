"""Private, rebuildable evidence. Only the reader changes a piece to read."""

from __future__ import annotations

import json
import os
import sqlite3
from array import array
from contextlib import closing
from dataclasses import astuple, dataclass, fields
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import rule_evidence
from ..mining import uuids
from ..primitives import chrono, fsops, locks, names
from .pieces import Piece


@dataclass(frozen=True)
class Occasion:
    lesson: str
    piece_id: str
    line: int
    uuid: str | None
    at: str
    what: str
    result: str
    found_by: str
    presence: str
    hook_silent: bool
    checked: bool
    status: str


@dataclass(frozen=True)
class Search:
    lesson: str
    at: str
    pieces: int
    found: int
    text_sha: str


@dataclass(frozen=True)
class Coverage:
    due: int
    read: int
    waiting: int
    failed: int
    expired: int
    skipped: int
    share: float | None
    since: str | None
    reader_checked: int
    reader_missed: int
    held: int = 0


_TABLES = {
    "files": "source TEXT PRIMARY KEY, session, stamp, settled, own",
    "pieces": """id TEXT PRIMARY KEY, source, path, session, agent, kind, start, end, at, cwd, text, moments,
        state CHECK(state IN ('new','waiting','failed','expired','read','skipped','duplicate')), changed""",
    "moments": "uuid TEXT, source TEXT, piece_id, PRIMARY KEY(uuid, source)",
    "answers": "call TEXT PRIMARY KEY, piece_ids, answer, at, landed DEFAULT 0",
    "occasions": """lesson, piece_id, line, uuid, at, what, result, found_by, presence, hook_silent, checked,
        status, session, agent, PRIMARY KEY(lesson, piece_id)""",
    "search_hits": "lesson, piece_id, PRIMARY KEY(lesson, piece_id)",
    "vectors": "model, id, data BLOB, at, PRIMARY KEY(model, id)",
    "clues": "lesson, text_sha, clue, PRIMARY KEY(lesson, text_sha)",
    "searches": "lesson TEXT PRIMARY KEY, at, pieces, found, text_sha",
    "meta": "key TEXT PRIMARY KEY, value",
}


def cache_dir(home) -> Path:
    return names.home_cache_for(names.cache_root(), Path(home)) / "occasions"


def _path(home) -> Path:
    return cache_dir(home) / "occasions.sqlite3"


def _iso(value):
    return chrono.now_iso(value.astimezone(timezone.utc)) if isinstance(value, datetime) else value


def _values(items):
    return json.dumps([items] if isinstance(items, str) else list(items))


class Store:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    @classmethod
    def open(cls, home) -> Store:
        path = _path(home)
        fsops.ensure_private_parent(path.parent)
        lock = path.with_suffix(".lock")
        # Do not race another opener between file creation and schema commit.
        with locks.open_lock(lock, purpose="private") as fh, locks.acquire(fh.fileno(), path=lock, wait=5):
            if not path.exists():
                os.close(fsops.open_private_new(path))
            else:
                try:
                    damaged = rule_evidence._broken(path, frozenset(_TABLES))
                except sqlite3.OperationalError as exc:
                    if uuids.is_lock_timeout(exc):
                        raise sqlite3.OperationalError("The occasions database is busy. Try again later.") from exc
                    raise
                if damaged:
                    fsops.private_write(path, b"")
            db = sqlite3.connect(path, timeout=5)
            try:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    for name, columns in _TABLES.items():
                        db.execute(f"CREATE TABLE IF NOT EXISTS {name} ({columns})")
                    # Optional on upgrade. A missing table in _TABLES would erase the old cache.
                    db.execute("""CREATE TABLE IF NOT EXISTS questions (
                        lesson, text_sha, question, PRIMARY KEY(lesson, text_sha))""")
                    db.execute("""CREATE TABLE IF NOT EXISTS question_refusals (
                        lesson, text_sha, attempts INTEGER, PRIMARY KEY(lesson, text_sha))""")
                    # Zero refusals marks a checked question written with this method.
                    db.execute("""CREATE TABLE IF NOT EXISTS question_methods (
                        lesson, text_sha, method, refusals INTEGER, PRIMARY KEY(lesson, text_sha))""")
                return cls(db)
            except BaseException:
                db.close()
                raise

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc):
        self.db.close()

    def pieces(self, *, states=None, since=None, ids=None) -> list[Piece]:
        clauses, args = [], []
        if states is None:
            clauses.append("state!='duplicate'")
        for field, items in (("state", states), ("id", ids)):
            if items is not None:
                clauses.append(f"{field} IN (SELECT value FROM json_each(?))")
                args.append(_values(items))
        if since is not None:
            clauses.append("julianday(at) >= julianday(?)")
            args.append(_iso(since))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        return [Piece(*row[:-2]) for row in self.db.execute("SELECT * FROM pieces" + where, args)]

    def set_state(self, ids, state, *, now):
        with self.db:
            self.db.executemany("UPDATE pieces SET state=?, changed=? WHERE id=? AND state!='duplicate'",
                                ((state, _iso(now), key) for key in ids))

    def save_answer(self, call: str, piece_ids, answer: dict, *, now):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO answers(call,piece_ids,answer,at) VALUES (?,?,?,?)",
                            (call, _values(piece_ids), json.dumps(answer), _iso(now)))

    def answers(self, *, landed: bool | None = None) -> list[dict]:
        rows = self.db.execute("SELECT call,piece_ids,answer,at FROM answers WHERE ? IS NULL OR landed=?",
                               (landed, landed))
        return [dict(call=call, piece_ids=json.loads(ids), answer=json.loads(answer), at=at)
                for call, ids, answer, at in rows]

    def mark_answer_landed(self, call: str):
        """After applying all checked rows and state changes, including a zero-hit answer."""
        with self.db:
            self.db.execute("UPDATE answers SET landed=1 WHERE call=?", (call,))

    def set_answer_aside(self, call: str):
        """It can never be applied. Kept for its month, and not tried again."""
        with self.db:
            self.db.execute("UPDATE answers SET landed=-1 WHERE call=?", (call,))

    def add_occasions(self, rows: list[Occasion], *, now) -> int:
        added = 0
        with self.db:
            for row in rows:
                if row.found_by == "search":
                    # Preserve overlap even when the reader's earlier finding wins.
                    self.db.execute("""INSERT OR IGNORE INTO search_hits SELECT ?,id FROM pieces
                        WHERE id=? AND state='read'""", (row.lesson, row.piece_id))
                # Keep the origin beyond the shorter retention of the text.
                added += self.db.execute("""INSERT OR IGNORE INTO occasions
                    SELECT ?,?,?,?,?,?,?,?,?,?,?,?,session,agent FROM pieces WHERE id=? AND state!='duplicate'""",
                    (*astuple(row), row.piece_id)).rowcount
        return added

    def occasions(self, *, status=None, since=None) -> list[Occasion]:
        statuses = None if status is None else _values(status)
        rows = self.db.execute("""SELECT * FROM occasions WHERE
            (? IS NULL OR status IN (SELECT value FROM json_each(?))) AND
            (? IS NULL OR julianday(at)>=julianday(?))""",
            (statuses, statuses, _iso(since), _iso(since)))
        result = []
        names = [f.name for f in fields(Occasion)]
        for row in rows:
            values = dict(zip(names, row))
            for key in ("checked", "hook_silent"):
                values[key] = bool(values[key])
            result.append(Occasion(**values))
        return result

    def set_occasion(self, lesson, piece_id, **changes):
        if not changes.keys() <= {f.name for f in fields(Occasion)[2:]}:
            raise ValueError("Unknown occasion field.")
        columns = ", ".join(f"{key}=?" for key in changes)
        with self.db:
            self.db.execute(f"UPDATE occasions SET {columns} WHERE lesson=? AND piece_id=?",
                            (*changes.values(), lesson, piece_id))
            if changes.get("status") == "cannot-tell":
                # Neither a hit nor a clean negative search.
                self.db.execute("DELETE FROM searches WHERE lesson=?", (lesson,))

    def coverage(self, *, days=30, now) -> Coverage:
        bounds = (_iso(now - timedelta(days=days)), _iso(now))
        counts = dict(self.db.execute("""SELECT state,count(*) FROM pieces
            WHERE julianday(at) BETWEEN julianday(?) AND julianday(?) GROUP BY state""", bounds))
        first = self.db.execute("""SELECT at FROM pieces WHERE state!='duplicate'
            AND julianday(at) BETWEEN julianday(?) AND julianday(?) ORDER BY julianday(at) LIMIT 1""", bounds).fetchone()
        checked, missed = self.db.execute("""SELECT count(*), count(*) FILTER(WHERE found_by='search')
            FROM search_hits JOIN occasions USING(lesson,piece_id) JOIN pieces ON pieces.id=piece_id
            WHERE status IN ('ready','landed') AND state='read'
            AND julianday(pieces.at) BETWEEN julianday(?) AND julianday(?)""", bounds).fetchone()
        read = counts.get("read", 0)
        waiting = counts.get("new", 0) + counts.get("waiting", 0)
        failed, expired = counts.get("failed", 0), counts.get("expired", 0)
        due = read + waiting + failed + expired
        # Held files have unknown piece counts. Even one could change the
        # denominator enough to change a decision about an unused lesson.
        held = int(self.meta("held_files") or 0)
        return Coverage(due, read, waiting, failed, expired, counts.get("skipped", 0),
                        read / due if due and not held else None, first[0] if first else None, checked, missed, held)

    def vectors(self, model_id, ids) -> dict[str, list[float]]:
        rows = self.db.execute("""SELECT id,data FROM vectors WHERE model=?
            AND id IN (SELECT value FROM json_each(?))""", (model_id, _values(ids)))
        return {key: array("f", data).tolist() for key, data in rows}

    def save_vectors(self, model_id, vectors: dict[str, list[float]]):
        with self.db:
            self.db.executemany("""INSERT OR REPLACE INTO vectors VALUES
                (?,?,?,coalesce((SELECT at FROM pieces WHERE id=?),?))""",
                ((model_id, key, array("f", data).tobytes(), key, chrono.now_iso()) for key, data in vectors.items()))

    def clue(self, lesson, writer_key) -> str | None:
        """Reuse the text_sha column. Old lesson-only hashes cannot match writer keys."""
        row = self.db.execute("SELECT clue FROM clues WHERE lesson=? AND text_sha=?", (lesson, writer_key)).fetchone()
        return row[0] if row else None

    def save_clue(self, lesson, writer_key, clue):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO clues VALUES (?,?,?)", (lesson, writer_key, clue))

    def searches(self) -> dict[str, Search]:
        return {row[0]: Search(*row) for row in self.db.execute("SELECT * FROM searches")}

    def save_search(self, search: Search):
        with self.db:
            self.db.execute("""INSERT INTO searches VALUES (?,?,?,?,?) ON CONFLICT(lesson) DO UPDATE SET
                at=excluded.at, pieces=excluded.pieces, found=excluded.found, text_sha=excluded.text_sha
                WHERE julianday(excluded.at)>=julianday(searches.at)""", tuple(map(_iso, astuple(search))))

    def meta(self, key) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key, value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, _iso(value)))

    def prune(self, now):
        """Work an answer still to be applied, or a finding still to be
        checked, speaks of is kept with it, for as long as findings are. A
        time nobody can read counts as long ago."""
        waiting = {
            "answers": " AND landed!=0",
            "pieces": """ AND id NOT IN (SELECT value FROM answers, json_each(piece_ids) WHERE landed=0)
                AND id NOT IN (SELECT piece_id FROM occasions WHERE status='needs-check')""",
        }
        with self.db:
            for table, days in (("occasions", 60), ("answers", 60), ("answers", 30), ("pieces", 30), ("vectors", 30)):
                self.db.execute(f"DELETE FROM {table} WHERE coalesce(julianday(at),0)<julianday(?)"
                                + (waiting.get(table, "") if days == 30 else ""), (_iso(now - timedelta(days=days)),))
            for table in ("moments", "search_hits"):
                self.db.execute(f"DELETE FROM {table} WHERE piece_id NOT IN (SELECT id FROM pieces)")


def _reader(home):
    return sqlite3.connect(_path(home).absolute().as_uri() + "?mode=ro", uri=True, timeout=1)


def coverage(home, *, days=30, now=None) -> Coverage | None:
    try:
        with closing(_reader(home)) as db:
            db.execute("BEGIN")
            return Store(db).coverage(days=days, now=now or datetime.now(timezone.utc))
    except (OSError, sqlite3.Error):
        return None


def searches(home) -> dict[str, Search]:
    try:
        with closing(_reader(home)) as db:
            return Store(db).searches()
    except (OSError, sqlite3.Error):
        return {}


def undecided(home, *, since, now) -> dict[str, datetime]:
    """Latest unresolved sighting per lesson. These never produce fires."""
    try:
        with closing(_reader(home)) as db:
            return {lesson: at for lesson, stamp in db.execute("""
                SELECT lesson, max(at) FROM occasions WHERE status='cannot-tell'
                AND julianday(at) BETWEEN julianday(?) AND julianday(?) GROUP BY lesson""", (_iso(since), _iso(now)))
                    if (at := chrono.to_dt(stamp)) is not None}
    except (OSError, sqlite3.Error):
        return {}


def comparison(home, now: datetime) -> dict | None:
    """Use the time of the reading, even after its older source text expires.
    The second look may change the result, and a later retirement or failure
    to record can set 'refuted' without the checker ever saying 'no'."""
    try:
        with closing(_reader(home)) as db:
            db.execute("BEGIN")
            return _compare(db, now)
    except (OSError, sqlite3.Error, ValueError, TypeError, LookupError, AttributeError):
        return None


def _compare(db: sqlite3.Connection, now: datetime) -> dict:
    groups = {kind: dict(pieces=0, recorded=0, checked=0, confirmed=0, mistaken=0, outside=0)
              for kind in ("short", "held", "trial")}
    reasons: dict[str, int] = {}
    # Both sets of answers already have the required 30-day lifetime. Count
    # zero-hit pieces too, and never attribute a weekly search to the reader.
    choices, original, verdicts = {}, {}, {}
    setups = set()
    for ids, raw in db.execute("""SELECT piece_ids,answer FROM answers WHERE landed != -1
            AND julianday(at) BETWEEN julianday(?) AND julianday(?)""", (_iso(now - timedelta(days=30)), _iso(now))):
        answer = json.loads(raw)
        if answer.get("part") == "reader":
            for key in json.loads(ids):
                choice = answer.get("lists", {}).get(key, {"kind": "full", "why": "the reading predates short lists"})
                setup = answer.get("setup") or {}
                # A night that held every ranked piece back has no short-list pieces to set
                # them against, and its work can differ from other nights' (a backlog, say).
                # Readings saved before the share was recorded were all such nights.
                if choice["kind"] == "held" and setup.get("hold_back", 100) >= 100:
                    choice = {**choice, "kind": "trial"}
                choices[key] = choice
                if choice["kind"] in ("short", "held") and setup:
                    setups.add((setup["keep"], setup["command_hash"], setup.get("hold_back")))
            for item in answer.get("items", []):
                original[item["lesson"], item["piece_id"]] = item["result"]
        elif answer.get("part") == "checker":
            for lesson, key, result in answer["verdicts"]:
                verdicts[lesson, key] = result
    for key, choice in choices.items():
        kind = choice["kind"]
        if kind == "full":
            why = choice["why"]
            reasons[why] = reasons.get(why, 0) + 1
        else:
            groups[kind]["pieces"] += 1
            groups[kind]["outside"] += choice.get("outside", 0)
    for lesson, key, status, checked in db.execute(
            "SELECT lesson,piece_id,status,checked FROM occasions WHERE found_by='reader'"):
        if key not in choices or (lesson, key) not in original or choices[key]["kind"] == "full":
            continue
        group = groups[choices[key]["kind"]]
        group["recorded"] += status == "landed"
        if checked and (lesson, key) in verdicts:
            result = verdicts[lesson, key]
            group["checked"] += 1
            group["confirmed"] += result == original[lesson, key]
            group["mistaken"] += result is None
    return {**groups, "full": sum(reasons.values()), "reasons": reasons, "setups": len(setups)}
