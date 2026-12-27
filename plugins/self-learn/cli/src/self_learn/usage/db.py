"""The usage database's file: making it, saving to it, and what happens when
that cannot be done (S-291).

It lies in the ledger's folder, at ``.usage/usage.sqlite3``, where the owner's
backups reach and a cache wipe does not, in a folder git ignores as a whole.

:func:`save` never raises. On a call's own path it makes one short attempt
(``soon``) and does nothing that can take long. A row that cannot be saved
waits in a file of its own beside the database and is added later, by the end
of any run, :func:`drain`, the daily copy or the import, by the same rules as
any row; one that cannot even wait is counted, and the count becomes a row of
``gaps``. No save asks whether the file is damaged: the daily copy does, and
begins a new one. Nothing here goes through a link. The live file may be copied
in the middle of a save, so it is not what a restore should use: that is
``usage.snapshot.sqlite3``, which :func:`snapshot` writes whole and checked
once a day.
"""

from __future__ import annotations

import atexit
import functools
import json
import os
import re
import sqlite3
import stat
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..primitives import fsops, locks
from . import schema, shape
from .context import JOBS, STARTERS, STEPS, fits

__all__ = ["DEADLINE_SECS", "began_at", "damaged", "drain", "filling", "flush", "folder", "path", "read_only", "save", "snapshot",
           "stamp", "takes_part", "waiting"]

#: The longest one save may hold up what called it, and the longest one on
#: the path of a call may, which does not wait for anybody.
DEADLINE_SECS = 2.0
SOON_SECS = 0.05
#: The longest the daily copy may take.
COPY_SECS = 20.0
#: Waiting files taken up by one save, and the largest one that is read.
_AT_ONCE = 200
_LARGEST = 8 * 2**20
#: How long a row waits for the one it belongs to.
_PATIENCE = timedelta(days=7)
_CORRUPT = (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
#: What the tables, or SQLite's binding, say of a row that they do not take.
_REFUSED = (OverflowError, sqlite3.IntegrityError, sqlite3.DataError, sqlite3.ProgrammingError, sqlite3.InterfaceError, KeyError)
_WAITING = re.compile(r"\d{20}-[0-9a-f]{8}\.json")

Row = tuple[str, dict[str, Any]]


class _Later(Exception):
    """Not now: another process is at it, or it knows a newer version."""


class _Linked(OSError):
    """Something here is a link and could lead out of the ledger."""


class _Unusable(Exception):
    """A waiting file that can never be added."""


class _Unmet(Exception):
    """A row whose call or run is not there yet."""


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
    if not rows:
        return
    try:
        place = folder(home) / "waiting"
        _make_folder(home)
        _no_link(place)
        fsops.ensure_private_parent(place)
        name = f"{time.time_ns():020d}-{uuid.uuid4().hex[:8]}.json"
        fsops.private_write(place / name, json.dumps({"version": schema.VERSION, "rows": rows}))
    except Exception as exc:  # noqa: BLE001 -- recording never fails a job
        _count_lost(home, rows)
        _say(f"rows could be neither saved nor kept for later ({type(exc).__name__})")


def waiting(home: Path | str) -> list[str]:
    """The names of the files this module left to be added, oldest first."""
    place = folder(home) / "waiting"
    if fsops.is_link(folder(home)) or fsops.is_link(place):
        return []
    try:
        with os.scandir(place) as entries:
            return sorted(e.name for e in entries if _WAITING.fullmatch(e.name) and e.is_file(follow_symlinks=False))
    except OSError:
        return []


# -------------------------------------------------------------- the file


def _no_link(*places: Path) -> None:
    for place in places:
        if fsops.is_link(place):
            raise _Linked("a link is not written through")


def _make_folder(home: Path) -> None:
    place, file = folder(home), path(home)
    ignore = place / ".gitignore"
    _no_link(place, file, file.with_name(file.name + "-journal"), place / "usage.lock", place / "began", ignore)
    fsops.ensure_private_parent(place)
    if not ignore.exists():
        fsops.atomic_write(ignore, "*\n", fsync=False)


class _Clock:
    def __init__(self, seconds: float) -> None:
        self._end = time.monotonic() + seconds

    def over(self) -> bool:
        return time.monotonic() >= self._end

    def left(self) -> float:
        left = self._end - time.monotonic()
        if left <= 0:
            raise _Later("no time left")
        return left


@contextmanager
def _alone(home: Path, clock: _Clock, *, soon: bool = False) -> Iterator[None]:
    """One opener at a time, so that a file is never renamed, made or brought
    to a new version under another's hands."""
    lock = folder(home) / "usage.lock"
    with locks.open_lock(lock, purpose="private") as fh:
        try:
            lease = locks.acquire(fh.fileno(), path=lock, wait=0 if soon else clock.left())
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
         ident: str | None = None, **lost: int | None) -> None:
    now = stamp()
    db.execute("INSERT INTO gaps (id, first_at, last_at, noticed_at, reason, runs_lost, calls_lost, other_lost) "
               "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO NOTHING",
               (ident or uuid.uuid4().hex, first_at, last_at or now, now, reason,
                lost.get("runs_lost"), lost.get("calls_lost"), lost.get("other_lost")))


def _tables(db: sqlite3.Connection) -> set[str]:
    return {n for n, in db.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}


def _copy(db: sqlite3.Connection, part: Path, clock: _Clock, *, version: int) -> None:
    """A closed copy of the whole file as *part*, given up when the time is
    over, and checked: sound, of *version*, with every table of it."""
    def on_time(_status: int, _left: int, _total: int) -> None:
        clock.left()  # asked after each step, also after one that found the file busy

    part.unlink(missing_ok=True)
    db.execute("PRAGMA busy_timeout = 50")
    with closing(sqlite3.connect(part)) as copy:
        db.backup(copy, pages=256, progress=on_time, sleep=0.02)
        copy.set_progress_handler(clock.over, 20_000)
        names = set(re.findall(r"^CREATE (?:TABLE|VIEW) (\w+)", "\n".join(s for v in schema.VERSIONS[:version] for s in v), re.M))
        if copy.execute("PRAGMA quick_check(1)").fetchone() != ("ok",) or copy.execute(
                "PRAGMA foreign_key_check").fetchone() is not None or _version(copy) != version or not names <= _tables(copy):
            raise sqlite3.DatabaseError("the copy did not pass its check")


def _bring_up(db: sqlite3.Connection, home: Path, clock: _Clock, *, lost: str | None) -> None:
    """Bring the file to this version, each version whole or not at all.
    *lost*: what became of the file this one is begun in place of."""
    have = _version(db)
    if have > schema.VERSION:
        raise _Later("the file is of a newer version")
    if 0 < have < schema.VERSION:  # copied before BEGIN: after it, the copy would wait for itself
        clock = _Clock(COPY_SECS)  # once for each version, at the end of a run; what called it then finds its rows waiting
        target = folder(home) / f"usage.before-v{schema.VERSION}.sqlite3"
        part = target.with_name(f"{target.name}.{os.getpid()}.part")
        try:
            _copy(db, part, clock, version=have)
            os.replace(part, target)
        finally:
            part.unlink(missing_ok=True)
    for number in range(have + 1, schema.VERSION + 1):
        with _whole(db, clock):
            if _version(db) != number - 1:
                raise _Later("another process changed the version")
            for statement in schema.VERSIONS[number - 1]:
                db.execute(statement)
            db.execute("INSERT INTO schema_history VALUES (?, ?)", (number, stamp()))
            # The gap belongs to the transaction that first creates its table.
            # An interruption before a later upgrade must not hide the loss.
            if lost is not None and number == 1:
                _gap(db, lost)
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
                       {(job, name) for name in STEPS for job in JOBS if fits(name, job)})
        put("starters", "started_by", ((n, h, w) for n, (h, w) in STARTERS.items()))
        put("payers", "payer", ((n, r, w) for n, (r, w) in shape.PAYERS.items()))
        put("endings", "ending", shape.ENDINGS.items())
        from ..settings_plain import plain_for  # late: it is above this module

        put("limits", "limit_name", ((n, k.unit, k.per, plain_for(n).label) for n, k in shape.LIMITS.items()))


def _open(home: Path, clock: _Clock, *, lost: str, soon: bool = False) -> sqlite3.Connection:
    """The file, made when there is none. *lost* is what became of the one
    there was, when there was one. *soon*: only a file that is ready."""
    file, began = path(home), folder(home) / "began"
    if soon and not file.exists():
        raise _Later("there is no file yet")
    db = _connect(file, clock)
    try:
        have = _version(db)
        if have != schema.VERSION:
            if soon:
                raise _Later("the file is not of this version")
            _bring_up(db, home, clock, lost=lost if have == 0 and began.exists() and not _tables(db) else None)
        if not began.exists():
            fsops.private_write(began, stamp() + "\n")
        key = (str(file), file.stat().st_ino)
        if have == 0 or key not in _seeded:
            _seed(db, clock)
            _seeded.add(key)
        return db
    except BaseException:
        db.close()
        raise


def _code(exc: BaseException) -> int:
    return (getattr(exc, "sqlite_errorcode", None) or 0) & 0xFF


def _damaged(home: Path, clock: _Clock) -> bool:
    """Whether the file itself is broken, asked of the file: a disk error, a
    lock, a missing permission or too little time is none of that."""
    try:
        with closing(read_only(home, clock)) as db:
            return db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",)
    except sqlite3.DatabaseError as exc:
        return _code(exc) in _CORRUPT


def damaged(home: Path | str) -> bool:
    """For ``doctor usage``. It reads the whole file, within a deadline."""
    return _damaged(Path(home), _Clock(COPY_SECS))


def _set_aside(home: Path) -> None:
    """Keep the damaged file, and whatever of a transaction lies beside it,
    under another name. The caller holds the lock every opener takes."""
    file = path(home)
    name = f"usage.damaged-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:4]}.sqlite3"
    for tail in ("-journal", "-wal", "-shm", ""):
        if (old := file.with_name(file.name + tail)).exists():
            os.replace(old, file.with_name(name + tail))
    _say("the file was damaged; it was kept under another name and a new one was started")


# ---------------------------------------------------------------- saving

_KEYS = {"call_routes": ("request_id", "seq"), "runs": ("id",), "calls": ("id",), "call_models": ("call_id", "slot"), "limit_checks": ("id",),
         "plan_windows": ("id",), "period_totals": ("id",), "imports": ("id",), "imported_sessions": ("claude_session_id",)}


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


def _apply(db: sqlite3.Connection, rows: Iterable[Row]) -> list[Row]:
    """Add *rows*; the ones about a call that is not there come back."""
    unmet = []
    for table, row in rows:
        if table == "usable":
            if not db.execute("UPDATE calls SET usable = :usable WHERE request_id = :request_id AND attempt = :attempt",
                              row).rowcount:
                unmet.append((table, row))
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
    return unmet


def _batch(raw: bytes) -> list[Row] | None:
    """The rows of a waiting file, held to the same rules as when they were
    made: it may have been restored, or changed. None: of a newer version."""
    try:
        kept = json.loads(raw)
    except (ValueError, RecursionError):
        raise _Unusable from None
    if not isinstance(kept, dict) or type(kept.get("version")) is not int or not isinstance(kept.get("rows"), list):
        raise _Unusable
    if kept["version"] > schema.VERSION:
        return None
    out: list[Row] = []
    for one in kept["rows"]:
        if not isinstance(one, list) or len(one) != 2 or not isinstance(one[1], dict) or not isinstance(one[0], str):
            raise _Unusable
        table, row = one
        if table not in shape.RULES or not row or not set(row) <= set(shape.RULES[table]) or shape.fitting(table, row)[1]:
            raise _Unusable
        out.append((table, row))
    return out


def _read(file: Path) -> bytes:
    fd = fsops.open_regular(file, policy="premise")
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > _LARGEST:
            raise _Unusable
        return stream.read(_LARGEST + 1)


def _of_nothing(exc: BaseException) -> bool:
    """Whether a row was refused because the run or call it is about is not there."""
    return getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY


def _take(db: sqlite3.Connection, place: Path, name: str, clock: _Clock) -> bool:
    """Add one waiting file. False: it has to wait longer."""
    try:
        rows = _batch(_read(place / name))
        if rows is None:
            return False
        with _whole(db, clock):
            # A file that was added and could not be removed is not added again.
            if db.execute("INSERT INTO taken_up VALUES (?) ON CONFLICT DO NOTHING", (name,)).rowcount and _apply(db, rows):
                raise _Unmet
    except OSError:
        return False
    except (_Unmet, _Unusable, *_REFUSED) as exc:
        missing = isinstance(exc, _Unmet) or _of_nothing(exc)
        since = time.time() - int(name[:20]) / 1e9
        if missing and since < _PATIENCE.total_seconds():
            return False
        os.rename(place / name, place / f"{name}.{uuid.uuid4().hex[:8]}.unusable")
        with _whole(db, clock):
            _gap(db, "refused-row")
        return True
    (place / name).unlink(missing_ok=True)
    return True


def _take_up(db: sqlite3.Connection, home: Path, clock: _Clock, *, most: int = _AT_ONCE) -> None:
    """Add what waited, oldest first, each file whole. One that cannot be
    added at all is kept under another name and noted; one whose call or run
    is still missing stays, and those behind it go on."""
    place = folder(home) / "waiting"
    if fsops.is_link(place):
        with _whole(db, clock):  # once a day
            _gap(db, "linked-file", ident=uuid.uuid5(uuid.NAMESPACE_OID, "linked" + stamp()[:10]).hex)
        return
    names = waiting(home)
    if (known := [n for n, in db.execute("SELECT name FROM taken_up")]) and set(known) - set(names):
        with _whole(db, clock):
            db.executemany("DELETE FROM taken_up WHERE name = ?", [(n,) for n in set(known) - set(names)])
    for _round in range(2):  # what came before the row it belongs to finds it the second time
        left = []
        for name in names:
            if most <= 0:
                return
            if _take(db, place, name, clock):
                most -= 1
            else:
                left.append(name)
        if not left or len(left) == len(names):
            return
        names = left


def _settle(db: sqlite3.Connection, home: Path) -> None:
    """Give the calls that went on with an earlier session their own part of
    its running total. Only when the turn before is surely the last recorded:
    with rows still waiting or lost since then, the part stays unknown."""
    open_ = db.execute("SELECT id, goes_on_with, started_at, session_total_usd FROM calls WHERE goes_on_with IS NOT NULL AND "
                       "cost_known = 'none' AND session_total_usd IS NOT NULL AND import_id IS NULL AND started_at > ?",
                       (stamp(datetime.now(timezone.utc) - timedelta(days=2)),)).fetchall()
    if not open_ or waiting(home) or home in _lost or any(where == home for where, _rows in _held):
        return
    for ident, session, start, total in open_:
        last = db.execute("SELECT session_total_usd, started_at, ended_at FROM calls WHERE claude_session_id = ? AND id <> ? AND "
                          "started_at <= ? AND ending IS NOT 'not-started' ORDER BY started_at DESC LIMIT 1", (session, ident, start)).fetchone()
        if last is None or last[0] is None or last[2] is None or last[2] > start or last[0] > total:
            continue
        if db.execute("SELECT 1 FROM gaps WHERE last_at >= ? AND calls_lost IS NOT 0", (last[1],)).fetchone():
            continue
        db.execute("UPDATE calls SET reported_usd = ?, cost_known = 'complete' WHERE id = ?", (round(total - last[0], 9), ident))


def _save(home: Path, rows: list[Row], clock: _Clock, *, soon: bool) -> list[Row]:
    """Save *rows*; the ones that have to wait for their call come back."""
    _make_folder(home)
    with _alone(home, clock, soon=soon), closing(_open(home, clock, lost="missing-file", soon=soon)) as db:
        if not soon:
            with suppress(_Later):
                _take_up(db, home, _Clock(clock.left() / 2))  # the rest is for the rows in hand
        with _guard:
            gone = _lost.pop(home, None)
        try:
            with _whole(db, clock):
                if gone:
                    _gap(db, "not-saved", **gone)
                unmet = _apply(db, rows)
                if not soon:
                    _settle(db, home)
        except BaseException:
            if gone:
                with _guard:
                    _lost.setdefault(home, gone)
            raise
        return unmet


@functools.lru_cache(maxsize=16)
def _lock_of(home: Path) -> Path:
    git = home / ".git"
    if not git.is_dir():  # a linked worktree: a file that says where
        git = home / git.read_text(encoding="utf-8").removeprefix("gitdir:").strip()
    if (common := git / "commondir").is_file():
        git = git / common.read_text(encoding="utf-8").strip()
    return (git / "self-learn.commit.lock").resolve()


def _ledger_lock(home: Path) -> Path | None:
    """Where ``gitops.commit_lock_path`` finds the ledger's lock, read from
    the files: to ask git would start a process on every call's path."""
    try:
        return _lock_of(home)
    except (OSError, ValueError):
        return None


def _held_back(home: Path) -> bool:
    lock = _ledger_lock(home)
    return lock is not None and locks.held_here(lock)


def save(home: Path | str, rows: Iterable[tuple[str, Mapping[str, Any]]], *, soon: bool = False) -> None:
    """Save *rows* together, parents first. Never raises, never waits longer
    than :data:`DEADLINE_SECS`, and never while this process holds the
    ledger's lock: then they are kept until it is released. *soon*: on the
    path of a call, one attempt that waits for nobody."""
    try:
        home = Path(home).absolute()
        if not takes_part(home):
            return
        ready: list[Row] = []
        for table, row in rows:
            kept, refused = shape.fitting(table, row)
            ready.append((table, kept))
            ready += [("refused_values", {"column_name": name, "last_at": stamp()}) for name in refused]
        if _held_back(home):
            with _guard:
                _held.append((home, ready))
            return
        _keep(home, _due(home) + ready, _Clock(SOON_SECS if soon else DEADLINE_SECS), soon=soon)
    except Exception as exc:  # noqa: BLE001 -- recording never fails a job
        _say(f"a row was not saved ({type(exc).__name__})")


def _due(home: Path) -> list[Row]:
    """The rows kept back for *home*, which are the caller's now."""
    with _guard:
        mine = [row for where, kept in _held if where == home for row in kept]
        _held[:] = [item for item in _held if item[0] != home]
    return mine


def _keep(home: Path, rows: list[Row], clock: _Clock, *, soon: bool) -> None:
    try:
        _wait(home, _save(home, rows, clock, soon=soon))
    except sqlite3.IntegrityError as exc:
        if soon or _of_nothing(exc):  # its run may be waiting itself; what never fits is found out when it is taken up
            _wait(home, rows)
            return
        # No later save would do better: something here broke a rule of the tables.
        _count_lost(home, rows)
        _say("a row did not fit the tables and was left out")
    except _Linked:
        _count_lost(home, rows)
        _say("a link stands where the record should be; nothing is written through it")
    except (_Later, OSError, sqlite3.Error):
        _wait(home, rows)


def drain(home: Path | str) -> None:
    """Add all that waits and can be added. Never raises."""
    left = len(waiting(home)) + 1
    while 0 < (now := len(waiting(home))) < left:
        left = now
        save(home, [])


def flush(*, secs: float | None = None) -> None:
    """Save all that was kept back, within one deadline for all of it. For the
    end of a process, and before it is replaced by another. Never raises."""
    clock = _Clock(DEADLINE_SECS if secs is None else secs)
    for home in dict.fromkeys(where for where, _rows in list(_held)):
        try:
            _keep(home, _due(home), clock, soon=False)
        except Exception:  # noqa: BLE001 -- the process is ending
            pass


@atexit.register
def _last_chance() -> None:
    flush()


def _released(lock: Path) -> None:
    """A lock was let go: what was kept back for its ledger is saved, or
    waits in a file, without holding up who held it."""
    for home in dict.fromkeys(where for where, _rows in list(_held)):
        if _ledger_lock(home) == lock:
            _keep(home, _due(home), _Clock(SOON_SECS), soon=True)


locks.after_release.append(_released)


# --------------------------------------------------------- copy and read


def began_at(db: sqlite3.Connection) -> str:
    """Since when calls are recorded here: rows can be older than the file,
    having waited for it."""
    return db.execute("SELECT min(at) FROM (SELECT min(applied_at) AS at FROM schema_history UNION ALL SELECT min(started_at) FROM runs "
                      "WHERE import_id IS NULL UNION ALL SELECT min(started_at) FROM calls WHERE import_id IS NULL)").fetchone()[0]


def _copy_all(home: Path, aside: Path) -> None:
    """The file and what waits beside it, copied for a dry run."""
    _make_folder(aside)
    place = folder(aside) / "waiting"
    place.mkdir()
    for name in waiting(home):  # first: what is added meanwhile is in both, and counts once
        with suppress(OSError, _Unusable):
            fsops.private_write(place / name, _read(folder(home) / "waiting" / name))
    if path(home).exists():
        _no_link(folder(home), path(home))
        clock = _Clock(COPY_SECS)
        with closing(read_only(home, clock)) as source:
            _copy(source, path(aside), clock, version=_version(source))


@contextmanager
def filling(home: Path | str, *, really: bool = True) -> Iterator[tuple[sqlite3.Connection, Callable[[Iterable[Row]], bool], Path]]:
    """One long transaction for an import: the connection, what adds rows to
    it, and where the database lies. All that waited is added first. Raises,
    unlike :func:`save`. *really* False: it is done to a copy elsewhere, and
    nothing is changed or made in the ledger."""
    home, clock = Path(home).absolute(), _Clock(120)

    @contextmanager
    def filled(where: Path) -> Iterator[tuple[sqlite3.Connection, Callable[[Iterable[Row]], bool], Path]]:
        with closing(_open(where, clock, lost="missing-file")) as db:
            _take_up(db, where, clock, most=sys.maxsize)

            def add(rows: Iterable[Row]) -> bool:
                """All of *rows*, or none and False where the tables refuse one."""
                db.execute("SAVEPOINT these")
                try:
                    for table, row in rows:
                        kept, refused = shape.fitting(table, row)
                        _apply(db, [(table, kept), *(("refused_values", {"column_name": n, "last_at": stamp()}) for n in refused)])
                except _REFUSED:
                    db.execute("ROLLBACK TO these")
                    return False
                finally:
                    db.execute("RELEASE these")
                return True

            with _whole(db, clock):
                yield db, add, where

    if not really:
        with tempfile.TemporaryDirectory(prefix="self-learn-usage-") as scratch:
            _copy_all(home, Path(scratch))
            with filled(Path(scratch)) as all_:
                yield all_
        return
    _make_folder(home)
    with _alone(home, clock), filled(home) as all_:
        yield all_


def snapshot(home: Path | str) -> bool:
    """The day's closed and checked copy, for the backups, with all that
    waited. False when there is no database yet. Raises when it could not be
    made: the one from before then stays. When a history was lost since, that
    one is also kept. A file found damaged is set aside for a new one."""
    home = Path(home).absolute()
    if not path(home).exists() and not waiting(home):
        return False
    clock = _Clock(COPY_SECS)
    target = folder(home) / "usage.snapshot.sqlite3"
    part = target.with_name(f"{target.name}.{os.getpid()}.part")
    _make_folder(home)
    with _alone(home, clock):
        try:
            for again in (False, True):
                try:
                    if again or waiting(home):
                        with suppress(_Later, sqlite3.OperationalError):  # busy, say: then the copy is without them
                            some = _Clock(clock.left() / 2)
                            with closing(_open(home, some, lost="damaged-file" if again else "missing-file")) as db:
                                _take_up(db, home, some, most=sys.maxsize)
                    with closing(_connect(path(home), clock)) as db:
                        _copy(db, part, clock, version=schema.VERSION)
                    break
                except sqlite3.DatabaseError as exc:
                    if again or isinstance(exc, sqlite3.OperationalError) or not _damaged(home, clock):
                        raise
                    _set_aside(home)
            if target.exists() and _says_more(target, part, clock):
                os.replace(target, target.with_name(f"usage.snapshot.before-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}.sqlite3"))
            os.replace(part, target)
        finally:
            part.unlink(missing_ok=True)
    return True


def _says_more(old: Path, new: Path, clock: _Clock) -> bool:
    """Whether *old* holds a history that *new* does not: rows are never
    removed, so fewer of them, or a loss noted since, means another file.
    Raises when *old* is busy for too long to tell."""
    def told(file: Path) -> tuple[int, int, set[str]]:
        with closing(_only_read(file, clock)) as db:
            runs, calls = db.execute("SELECT (SELECT count(*) FROM runs), (SELECT count(*) FROM calls)").fetchone()
            return runs, calls, {i for i, in db.execute("SELECT id FROM gaps WHERE reason IN ('missing-file', 'damaged-file')")}

    try:
        before = told(old)
    except sqlite3.Error as exc:
        if _code(exc) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_INTERRUPT):
            raise _Later("the copy from before is in use") from None
        return True
    now = told(new)
    return before[0] > now[0] or before[1] > now[1] or bool(now[2] - before[2])


def _only_read(file: Path, clock: _Clock | None) -> sqlite3.Connection:
    db = sqlite3.connect(file.absolute().as_uri() + "?mode=ro", uri=True, timeout=1 if clock is None else min(1, clock.left()))
    if clock is not None:
        db.set_progress_handler(clock.over, 20_000)
    return db


def read_only(home: Path | str, clock: _Clock | None = None) -> sqlite3.Connection:
    """The database for reading, until *clock* is over. Raises
    ``sqlite3.OperationalError`` when there is none."""
    return _only_read(path(home), clock)
