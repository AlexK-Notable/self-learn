"""The usage database's file: making it, saving to it, and what happens when
that cannot be done (S-NEXT-usage).

It lies in the ledger's folder, at ``.usage/usage.sqlite3``, where the owner's
backups reach and a cache wipe does not, in a folder git ignores as a whole.

:func:`save` never raises. A row that cannot be saved waits in a file of its
own beside the database and is added by a later save, in this process or
another; one that cannot even wait is counted, and the count becomes a row of
``gaps``. The live file may be copied in the middle of a save, so it is not
what a restore should use: that is ``usage.snapshot.sqlite3``, which
:func:`snapshot` writes whole and checked once a day.
"""

from __future__ import annotations

import atexit
import functools
import json
import os
import sqlite3
import sys
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..primitives import fsops, locks
from . import schema, shape
from .context import JOBS, SHARED, STARTERS, STEPS

__all__ = ["DEADLINE_SECS", "filling", "folder", "path", "read_only", "save", "snapshot", "stamp", "takes_part"]

#: The longest one save may hold up what called it.
DEADLINE_SECS = 2.0
#: Waiting files taken up by one save.
_AT_ONCE = 200
_CORRUPT = (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)

Row = tuple[str, dict[str, Any]]


class _Later(Exception):
    """Not now: another process is at it, or it knows a newer version."""


class _Undone(Exception):
    """A dry run's transaction is given up on purpose."""


def folder(home: Path | str) -> Path:
    return Path(home) / ".usage"


def path(home: Path | str) -> Path:
    return folder(home) / "usage.sqlite3"


def takes_part(home: Path | str) -> bool:
    """Only a ledger has one. Anything else may be a folder that ``init`` will
    want to find empty."""
    return (Path(home) / ".git").exists()


def stamp(at: datetime | None = None) -> str:
    at = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return at.strftime("%Y-%m-%dT%H:%M:%S.") + f"{at.microsecond // 1000:03d}Z"


# ------------------------------------------------------------ what waits

_guard = threading.Lock()
#: Rows kept back while this process holds the ledger's lock.
_held: list[tuple[Path, list[Row]]] = []
#: What could not be saved anywhere, by ledger, since the last save that worked.
_lost: dict[Path, dict[str, Any]] = {}
_told: set[str] = set()


def _say(what: str) -> None:
    """One line for each kind of trouble in a process, naming only the kind."""
    with _guard:
        if what in _told:
            return
        _told.add(what)
    try:
        print(f"self-learn: usage record: {what}", file=sys.stderr)
    except (OSError, ValueError):
        pass


def _kinds(rows: Sequence[Row]) -> Counter[str]:
    return Counter("runs_lost" if t == "runs" else "calls_lost" if t == "calls" else "other_lost" for t, _r in rows)


def _count_lost(home: Path, rows: Sequence[Row]) -> None:
    now = stamp()
    with _guard:
        gone = _lost.setdefault(home, {"first_at": now, "runs_lost": 0, "calls_lost": 0, "other_lost": 0})
        gone["last_at"] = now
        for name, n in _kinds(rows).items():
            gone[name] += n


def _wait(home: Path, rows: list[Row]) -> None:
    """Keep *rows* in a file of their own until a save works."""
    try:
        place = folder(home) / "waiting"
        _make_folder(home)
        fsops.ensure_private_parent(place)
        name = f"{time.time_ns():020d}-{uuid.uuid4().hex[:8]}.json"
        fsops.private_write(place / name, json.dumps({"version": schema.VERSION, "rows": rows}))
    except Exception as exc:  # noqa: BLE001 -- recording never fails a job
        _count_lost(home, rows)
        _say(f"rows could be neither saved nor kept for later ({type(exc).__name__})")


# -------------------------------------------------------------- the file


def _make_folder(home: Path) -> None:
    place = folder(home)
    fsops.ensure_private_parent(place)
    ignore = place / ".gitignore"
    if not ignore.exists():
        fsops.atomic_write(ignore, "*\n", fsync=False)


class _Clock:
    def __init__(self, seconds: float) -> None:
        self._end = time.monotonic() + seconds

    def left(self) -> float:
        left = self._end - time.monotonic()
        if left <= 0:
            raise _Later("no time left")
        return left


@contextmanager
def _alone(home: Path, clock: _Clock) -> Iterator[None]:
    """One opener at a time, so that a file is never renamed, made or brought
    to a new version under another's hands."""
    lock = folder(home) / "usage.lock"
    with locks.open_lock(lock, purpose="private") as fh:
        try:
            lease = locks.acquire(fh.fileno(), path=lock, wait=clock.left())
        except BlockingIOError as exc:
            raise _Later("another process is saving") from exc
        with lease:
            yield


def _patience(db: sqlite3.Connection, clock: _Clock) -> None:
    db.execute(f"PRAGMA busy_timeout = {max(1, int(clock.left() * 1000))}")


def _connect(file: Path, clock: _Clock) -> sqlite3.Connection:
    db = sqlite3.connect(file, timeout=clock.left(), isolation_level=None)
    try:
        db.execute("PRAGMA foreign_keys = ON")  # inside a transaction it would do nothing, and say nothing
        if db.execute("PRAGMA foreign_keys").fetchone() != (1,):
            raise _Later("this SQLite does not check foreign keys")
        return db
    except BaseException:
        db.close()
        raise


@contextmanager
def _whole(db: sqlite3.Connection, clock: _Clock) -> Iterator[None]:
    """All of what is done inside, or none of it."""
    _patience(db, clock)
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        _patience(db, clock)
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def _version(db: sqlite3.Connection) -> int:
    return db.execute("PRAGMA user_version").fetchone()[0]


def _gap(db: sqlite3.Connection, reason: str, *, first_at: str | None = None, last_at: str | None = None,
         **lost: int | None) -> None:
    now = stamp()
    db.execute("INSERT INTO gaps (id, first_at, last_at, noticed_at, reason, runs_lost, calls_lost, other_lost) "
               "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
               (uuid.uuid4().hex, first_at, last_at or now, now, reason,
                lost.get("runs_lost"), lost.get("calls_lost"), lost.get("other_lost")))


def _copy(db: sqlite3.Connection, target: Path) -> None:
    """A closed copy of the whole file under *target*, checked before it gets
    that name."""
    part = target.with_name(f"{target.name}.{os.getpid()}.part")
    part.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(part)) as copy:
            db.backup(copy)
            if copy.execute("PRAGMA quick_check(1)").fetchone() != ("ok",) or copy.execute(
                    "PRAGMA foreign_key_check").fetchone() is not None:
                raise sqlite3.DatabaseError("the copy did not pass its check")
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)


def _bring_up(db: sqlite3.Connection, home: Path, clock: _Clock) -> None:
    """Bring the file to this version, each version whole or not at all."""
    have = _version(db)
    if have > schema.VERSION:
        raise _Later("the file is of a newer version")
    if 0 < have < schema.VERSION:
        _copy(db, folder(home) / f"usage.before-v{schema.VERSION}.sqlite3")  # before BEGIN: after it, it would stall
    for number in range(have + 1, schema.VERSION + 1):
        with _whole(db, clock):
            if _version(db) != number - 1:
                raise _Later("another process changed the version")
            for statement in schema.VERSIONS[number - 1]:
                db.execute(statement)
            db.execute("INSERT INTO schema_history VALUES (?, ?)", (number, stamp()))
            db.execute(f"PRAGMA user_version = {number}")


#: Files whose lists this process has filled.
_seeded: set[tuple[str, int]] = set()


def _seed(db: sqlite3.Connection, clock: _Clock) -> None:
    """Fill the lists of names from the code."""
    def put(table: str, key: str, rows: Iterable[Sequence[Any]]) -> None:
        names = [c[1] for c in db.execute(f"PRAGMA table_info({table})")]
        changed = ", ".join(f"{n} = excluded.{n}" for n in names if n != key)
        db.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(names))}) ON CONFLICT ({key}) DO UPDATE "
                       f"SET {changed}", rows)

    with _whole(db, clock):
        put("jobs", "job", JOBS.items())
        put("steps", "step", ((name, s.words) for name, s in STEPS.items()))
        db.executemany("INSERT INTO job_steps VALUES (?, ?) ON CONFLICT DO NOTHING",
                       {(job, name) for name, s in STEPS.items() for job in (JOBS if name in SHARED else (s.job,))})
        put("starters", "started_by", ((n, h, w) for n, (h, w) in STARTERS.items()))
        put("payers", "payer", ((n, r, w) for n, (r, w) in shape.PAYERS.items()))
        put("endings", "ending", shape.ENDINGS.items())


def _open(home: Path, clock: _Clock, *, lost: str) -> sqlite3.Connection:
    """The file, made when there is none. *lost* is what became of the one
    there was, when there was one."""
    file, began = path(home), folder(home) / "began"
    db = _connect(file, clock)
    try:
        fresh = _version(db) == 0 and db.execute("SELECT count(*) FROM sqlite_master").fetchone() == (0,)
        if _version(db) != schema.VERSION:
            _bring_up(db, home, clock)
        if fresh:
            if began.exists():
                with _whole(db, clock):
                    _gap(db, lost)
            else:
                fsops.private_write(began, stamp() + "\n")
        key = (str(file), file.stat().st_ino)
        if fresh or key not in _seeded:
            _seed(db, clock)
            _seeded.add(key)
        return db
    except BaseException:
        db.close()
        raise


def _damaged(exc: sqlite3.Error, file: Path) -> bool:
    """Whether *file* itself is broken, asked of the file once more: a disk
    error, a lock or a missing permission is none of that."""
    if (getattr(exc, "sqlite_errorcode", None) or 0) & 0xFF not in _CORRUPT:
        return False
    try:
        with closing(sqlite3.connect(file, timeout=1)) as db:
            return db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",)
    except sqlite3.DatabaseError as again:
        return (getattr(again, "sqlite_errorcode", None) or 0) & 0xFF in _CORRUPT


def _set_aside(home: Path) -> None:
    """Keep the damaged file, and whatever of a transaction lies beside it,
    under another name. The caller holds the lock every opener takes."""
    file = path(home)
    name = f"usage.damaged-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}.sqlite3"
    for tail in ("-journal", "-wal", "-shm", ""):
        if (old := file.with_name(file.name + tail)).exists():
            os.replace(old, file.with_name(name + tail))
    _say("the file was damaged; it was kept under another name and a new one was started")


# ---------------------------------------------------------------- saving

_KEYS = {"runs": ("id",), "calls": ("id",), "call_models": ("call_id", "slot"), "limit_checks": ("id",),
         "plan_windows": ("id",), "period_totals": ("id",), "imports": ("id",)}


@functools.lru_cache(maxsize=256)
def _put(table: str, names: tuple[str, ...]) -> str:
    """One row in, or changed where it is there. Never ``INSERT OR REPLACE``:
    it deletes first, and with a call go the models and windows it owns."""
    keys = _KEYS[table]
    sets = []
    for name in (n for n in names if n not in keys):
        new, old = f"excluded.{name}", f"{table}.{name}"
        if table == "limit_checks" and name in ("used_after", "filled", "reached", "left_undone"):
            sets.append(f"{name} = max(coalesce({new}, {old}), coalesce({old}, {new}))")
        elif table == "limit_checks" and name == "used_before":
            sets.append(f"{name} = coalesce({old}, {new})")
        else:
            sets.append(f"{name} = coalesce({new}, {old})")
    text = (f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))}) "
            f"ON CONFLICT ({', '.join(keys)}) DO ")
    if not sets:
        return text + "NOTHING"
    text += "UPDATE SET " + ", ".join(sets)
    if table in ("runs", "calls"):  # a start that comes late takes nothing from an end
        text += f" WHERE {table}.ended_at IS NULL OR excluded.ended_at IS NOT NULL"
    return text


def _apply(db: sqlite3.Connection, rows: Iterable[Row]) -> None:
    for table, row in rows:
        if table == "usable":
            db.execute("UPDATE calls SET usable = :usable WHERE request_id = :request_id AND attempt = :attempt", row)
            continue
        if table == "refused_values":
            db.execute("INSERT INTO refused_values VALUES (:column_name, 1, :last_at) ON CONFLICT (column_name) DO "
                       "UPDATE SET times = times + 1, last_at = excluded.last_at", row)
            continue
        if table == "calls":
            taken = db.execute("SELECT 1 FROM calls WHERE request_id = ? AND attempt = ? AND id <> ?",
                               (row["request_id"], row["attempt"], row["id"])).fetchone()
            if taken:  # the same session sent twice by who did not count
                there = db.execute("SELECT attempt FROM calls WHERE id = ?", (row["id"],)).fetchone()
                last = db.execute("SELECT max(attempt) FROM calls WHERE request_id = ?", (row["request_id"],)).fetchone()
                row = {**row, "attempt": there[0] if there else last[0] + 1}
        names = tuple(row)
        db.execute(_put(table, names), [row[n] for n in names])


def _take_up(db: sqlite3.Connection, home: Path, clock: _Clock) -> None:
    """Add what waited, oldest first, each file whole. One that cannot be
    added at all is kept under another name and noted."""
    place = folder(home) / "waiting"
    if not place.is_dir():
        return
    for file in sorted(place.glob("*.json"))[:_AT_ONCE]:
        try:
            kept = json.loads(file.read_text(encoding="utf-8"))
            if kept["version"] > schema.VERSION:
                continue
            rows = [(str(table), dict(row)) for table, row in kept["rows"]]
            with _whole(db, clock):
                _apply(db, rows)
        except (ValueError, TypeError, KeyError, sqlite3.IntegrityError, sqlite3.ProgrammingError):
            with _whole(db, clock):
                _gap(db, "refused-row")
            os.replace(file, file.with_suffix(".unusable"))
        else:
            file.unlink(missing_ok=True)


def _save(home: Path, rows: list[Row]) -> None:
    clock = _Clock(DEADLINE_SECS)
    _make_folder(home)
    with _alone(home, clock):
        for again in (False, True):
            try:
                with closing(_open(home, clock, lost="damaged-file" if again else "missing-file")) as db:
                    _take_up(db, home, clock)
                    with _guard:
                        gone = _lost.pop(home, None)
                    try:
                        with _whole(db, clock):
                            if gone:
                                _gap(db, "not-saved", **gone)
                            _apply(db, rows)
                    except BaseException:
                        if gone:
                            with _guard:
                                _lost.setdefault(home, gone)
                        raise
                    return
            except sqlite3.DatabaseError as exc:
                if again or not _damaged(exc, path(home)):
                    raise
                _set_aside(home)


@functools.lru_cache(maxsize=16)
def _ledger_lock(home: Path) -> Path | None:
    from .. import gitops

    try:
        return gitops.commit_lock_path(home)
    except Exception:  # noqa: BLE001 -- no git, no lock to wait for
        return None


def save(home: Path | str, rows: Iterable[tuple[str, Mapping[str, Any]]]) -> None:
    """Save *rows* together, parents first. Never raises, never waits longer
    than :data:`DEADLINE_SECS`, and never while this process holds the
    ledger's lock: then they are kept for the next save."""
    try:
        home = Path(home).absolute()
        if not takes_part(home):
            return
        ready: list[Row] = []
        for table, row in rows:
            kept, refused = shape.fitting(table, row)
            ready.append((table, kept))
            ready += [("refused_values", {"column_name": name, "last_at": stamp()}) for name in refused]
        lock = _ledger_lock(home)
        if lock is not None and locks.held_here(lock):
            with _guard:
                _held.append((home, ready))
            return
        with _guard:
            mine = [kept for where, kept in _held if where == home]
            _held[:] = [item for item in _held if item[0] != home]
        _keep(home, [row for kept in mine for row in kept] + ready)
    except Exception as exc:  # noqa: BLE001 -- recording never fails a job
        _say(f"a row was not saved ({type(exc).__name__})")


def _keep(home: Path, rows: list[Row]) -> None:
    try:
        _save(home, rows)
    except sqlite3.IntegrityError:
        # No later save would do better: something here broke a rule of the tables.
        _count_lost(home, rows)
        _say("a row did not fit the tables and was left out")
    except (_Later, OSError, sqlite3.Error):
        _wait(home, rows)


@atexit.register
def _last_chance() -> None:
    with _guard:
        left, _held[:] = list(_held), []
    for home, rows in left:
        try:
            _keep(home, rows)
        except Exception:  # noqa: BLE001 -- the process is ending
            pass


# --------------------------------------------------------- copy and read


@contextmanager
def filling(home: Path | str, *, really: bool = True) -> Iterator[tuple[sqlite3.Connection, Callable[[Iterable[Row]], None]]]:
    """One long transaction for an import: the connection, and what adds rows
    to it. Raises, unlike :func:`save`. *really* False: nothing of it stays."""
    home, clock = Path(home).absolute(), _Clock(120)
    _make_folder(home)
    with _alone(home, clock), closing(_open(home, clock, lost="missing-file")) as db:
        def add(rows: Iterable[Row]) -> None:
            for table, row in rows:
                kept, refused = shape.fitting(table, row)
                _apply(db, [(table, kept), *(("refused_values", {"column_name": n, "last_at": stamp()}) for n in refused)])

        try:
            with _whole(db, clock):
                yield db, add
                if not really:
                    raise _Undone
        except _Undone:
            pass


def snapshot(home: Path | str) -> bool:
    """The day's closed and checked copy, for the backups. False when there is
    no database yet. Raises when it could not be made."""
    home = Path(home).absolute()
    if not path(home).exists():
        return False
    clock = _Clock(60)
    with _alone(home, clock), closing(_connect(path(home), clock)) as db:
        _copy(db, folder(home) / "usage.snapshot.sqlite3")
    return True


def read_only(home: Path | str) -> sqlite3.Connection:
    """The database for reading. Raises ``sqlite3.OperationalError`` when there is none."""
    return sqlite3.connect(path(home).absolute().as_uri() + "?mode=ro", uri=True, timeout=1)
