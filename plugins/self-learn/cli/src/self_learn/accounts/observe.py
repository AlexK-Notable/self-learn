"""What the nightly share-out would have chosen, written down beside what really
happened (02 §3a.22, "Watching a share-out").

It only watches. The fixed order decides every real call; nothing here books
money, counts toward a limit, sends a request to a model or answers a caller.
The background service puts a night around its scheduled work (`serve.py`):

    with observe.passing():                     # around a pass over the jobs
        for job in due:
            with observe.night(home, work_date):    # and around each job in it
                job.run()

The first job opens the night and the end of the pass closes it; the allowances
are read at both. Each later job only has them read again when the last look has
become old, so that its first request finds a current one. A pass in which
nothing is due leaves no trace.

The entry point of every one-answer call (`route.py`) puts :func:`asking` around
the call, which asks the router for the routes that qualify (`bridge.preview`).
It holds the call up for 50 ms at most, before and after it together; what cannot
be written down in that time is left out and counted. It works like this:

    observe.block(home, job="occasions", step="occasions.read", request=tag.request,
                  routes=lambda: [observe.Route("plan", model),
                                  observe.Route("openai", other, usd=prices.worst(other, size, now))])
    ...                                         # the real call, as always
    observe.block(home, job="occasions", step="occasions.read", request=tag.request, answered="openai", paid=0.04)

:func:`block` is called twice: once before the send, with
the routes that qualify in the owner's order and the most each would cost in US
dollars (a subscription has no cost), and once after it with the route that
answered, or ``"none"``, and in *paid* what that route really charged for the
call, where the caller knows. It returns nothing and raises nothing. *routes* is
a function so that working them out cannot fail the call either, and so that
nothing is worked out when there is no night to watch: outside :func:`night`, in
a command typed by a person, or with ``accounts.share_mode`` at ``off``, it does
nothing at all. Use *part* 2, 3 ... for a further send of the same request, such
as a correction; a lost connection tried again is not one. Asking twice about
the same request and part changes nothing.

A caller that sends a list of requests, perhaps several at once, says where each
one sits:

    observe.block(home, ..., seat=observe.Seat(position=3, total=45, batch=first_id),
                  routes=lambda position: [...the routes for the request at that position...])

The list is then cut into blocks of ``accounts.share_block_requests``, and each
block is weighed as a whole, by the routes that all its requests can take. Blocks
are dealt in the order of the list, whichever request comes first, so *routes*
must answer for any position up to the end of this request's block, and always the
same. Positions start at zero. *batch* is the list's name: the same for all its
requests, and another one for every other list, since two lists of one step with the
same name in a night would share their blocks. With
``together=True`` the whole list is one block, as for requests that share a cached
opening. A caller that cannot say where a request sits leaves *seat* out: its
requests are then counted as they come, or belong together by *group*. Of *batch*
and *group* only a hash is kept.

Reading the allowances takes seconds, so it happens in a process of its own,
which runs the owner's program (``accounts.share_reader``) inside a time limit
and saves the result. Nobody waits for it: a block is dealt with the readings
that have arrived by then, and a reading that fails or never comes back stays
in the record as missing, with the reason.

Each request is kept with all the arithmetic used, so that a finished night can
be dealt again under a measured figure:

    python -m self_learn.accounts.observe again --points plan=0.02 --cost measured
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sqlite3
import stat
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from model_routing import allowances, share
from model_routing.allowances import Amount

from .. import settings
from ..ledger import resolve_home
from ..primitives import fsops, procs
from ..usage import context, db as usage_db
from . import money

if TYPE_CHECKING:
    from model_routing import Attempt

    from .route import Ask, Sending

__all__ = ["Route", "Seat", "asking", "block", "look_over", "night", "passing"]

#: The longest a job may be held up by another writer of the record.
_BUSY_SECS = 0.5
#: The longest the record may hold up one request, before and after it together;
#: what is kept of that for after it; and what a write takes once it has its turn.
_CALL_SECS, _AFTER_SECS, _WRITE_SECS = 0.05, 0.02, 0.005
#: The reading process has nobody waiting for it.
_PATIENT_SECS = 20.0
#: How long somebody who only wants to know how it goes waits.
_GLANCE_SECS = 0.25
#: After this a reading that was asked for will not come any more.
_OVERDUE = timedelta(seconds=allowances.HELPER_SECS + 2 * _PATIENT_SECS)
#: The parts of a draw's identity that do not vary here.
_SEED, _SCOPE, _PROJECT = "night", "local", "self-learn"
#: One step that is always one block for the whole night, corrections included:
#: its requests build on one another.
_WHOLE_NIGHT = frozenset({"user-model.distil"})
#: All that the reading process and the program it runs get of our environment.
#: A key under any name stays out.
_HELPER_ENV = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR", "XDG_RUNTIME_DIR", "XDG_CACHE_HOME",
    "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "HERMES_HOME",
    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERPROFILE", "USERNAME", "APPDATA", "LOCALAPPDATA",
})

_TABLES = """
CREATE TABLE nights (
  work_date TEXT PRIMARY KEY, began_at TEXT NOT NULL,
  ended_at TEXT,                 -- NULL: still going, interrupted, or switched off on the way
  settings TEXT NOT NULL,        -- as they were when the night began; they hold for all of it
  off TEXT,                      -- why nothing could be recorded, when a setting was unusable
  lost INTEGER NOT NULL DEFAULT 0 -- things that should be here and could not be saved
);
CREATE TABLE readings (
  id INTEGER PRIMARY KEY, work_date TEXT NOT NULL REFERENCES nights ON DELETE CASCADE,
  phase TEXT NOT NULL CHECK (phase IN ('start', 'refresh', 'end')),
  asked_at TEXT NOT NULL, done_at TEXT,
  status TEXT NOT NULL CHECK (status IN ('asked', 'read', 'missing')), reason TEXT
);
CREATE INDEX readings_by_night ON readings (work_date, id);
CREATE TABLE amounts (           -- one limit at one reading: points used out of 100, or dollars left
  reading INTEGER NOT NULL REFERENCES readings ON DELETE CASCADE, limit_name TEXT NOT NULL,
  used TEXT, left_usd TEXT, renews_at TEXT, observed_at TEXT, blocked INTEGER NOT NULL, reason TEXT,
  basis TEXT,                    -- of a credit: counted since its renewal-day, or over the calendar-month
  PRIMARY KEY (reading, limit_name)
);
CREATE TABLE deals (             -- one for each block, and one for whatever joined a block later
  id INTEGER PRIMARY KEY, work_date TEXT NOT NULL REFERENCES nights ON DELETE CASCADE,
  job TEXT NOT NULL, step TEXT NOT NULL, block TEXT NOT NULL, at TEXT NOT NULL,
  reading INTEGER,               -- the newest reading asked for by then
  inputs TEXT NOT NULL,          -- everything the arithmetic used: `_ask` turns it back
  chosen TEXT, pool TEXT, model TEXT, reason TEXT, -- where it would have gone, or why nowhere
  deal TEXT NOT NULL,            -- weights, routes left out, what it was charged, the draw's digest
  uncalibrated INTEGER NOT NULL  -- 1: a subscription was weighed by an assumed cost
);
CREATE INDEX deals_by_block ON deals (work_date, job, step, block, id);
CREATE TABLE requests (
  id INTEGER PRIMARY KEY, work_date TEXT NOT NULL REFERENCES nights ON DELETE CASCADE,
  deal INTEGER NOT NULL REFERENCES deals ON DELETE CASCADE,
  counted INTEGER NOT NULL,      -- 1: its block was found by counting, as the caller could not say
  request TEXT NOT NULL, part INTEGER NOT NULL, at TEXT NOT NULL,
  highest TEXT NOT NULL,         -- the most this one request could cost, by route
  answered TEXT, answered_at TEXT,
  paid_usd TEXT,                 -- what the route that answered charged for it
  UNIQUE (request, part)
);
CREATE INDEX requests_by_night ON requests (work_date, id);
PRAGMA user_version = 1;
"""


@dataclass(frozen=True)
class Route:
    """One route that may do this work. *usd*: the most it can cost on a key.
    *pool*: whose allowance pays, when that is not the route's own."""

    route: str
    model: str | None = None
    usd: float | None = None
    pool: str | None = None


@dataclass(frozen=True)
class Seat:
    """Where a request sits in the list its caller sends. See the top of this
    module."""

    position: int
    total: int
    batch: str = ""
    together: bool = False


@dataclass(frozen=True)
class _Night:
    home: Path
    work_date: str


@dataclass(frozen=True)
class Text:
    """What the record needs of a prompt: how long it is, and whether it may hold a
    secret. By its digest the same text is known again and need not be searched twice."""

    size: int
    digest: bytes
    suspicious: bool


@dataclass
class Seen:
    """What passes between the record and the one request it watches. The router
    puts its *attempts* here. *suspicious*: whether the request's text may hold a
    secret, when that was looked at already, so that it need not be again."""

    attempts: list[Attempt] = field(default_factory=list)
    suspicious: bool | None = None


class _TooLate(Exception):
    """The record has held up this request for as long as it may."""


_guard = threading.Lock()
_open: _Night | None = None
#: Inside :func:`passing`: the night its first job opened, if one did.
_passing: list[_Night] | None = None
_lost = 0


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def _gone() -> None:
    global _lost
    with _guard:
        _lost += 1


# --------------------------------------------------------------- the record


def _path(home: Path) -> Path:
    return money._host_cache(home) / "accounts" / "share.sqlite3"


@contextmanager
def _record(home: Path, work_date: str | None = None, *, wait: float = _BUSY_SECS,
            tidy: bool = True) -> Iterator[sqlite3.Connection]:
    """The record, in one short transaction. With *work_date* it also says how
    much of that night could not be saved before. A damaged record is put
    aside: it is a cache, and the next use begins a new one. Without *tidy* the
    slow part of SQLite's housekeeping is left to somebody who has the time."""
    global _lost
    path = _path(home)
    fsops.ensure_private_parent(path.parent)
    if not path.exists():
        with suppress(FileExistsError):
            os.close(fsops.open_private_new(path))
    try:
        with closing(sqlite3.connect(path, timeout=wait, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                db.execute("PRAGMA journal_mode = WAL")
            if not tidy:
                db.execute("PRAGMA wal_autocheckpoint = 0")
                if sys.version_info >= (3, 12):
                    db.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
            db.execute("PRAGMA synchronous = NORMAL")
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE")
            try:
                if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                    for statement in _TABLES.split(";\n"):
                        db.execute(statement)
                yield db
                with _guard:
                    lost = _lost if work_date else 0
                if lost:
                    db.execute("UPDATE nights SET lost = lost + ? WHERE work_date = ?", (lost, work_date))
                db.execute("COMMIT")
                with _guard:
                    _lost -= lost
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
    except sqlite3.DatabaseError as exc:
        if (getattr(exc, "sqlite_errorcode", None) or 0) & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            for tail in ("-wal", "-shm", ""):
                with suppress(FileNotFoundError):
                    os.replace(f"{path}{tail}", f"{path}.damaged{tail}")
        raise


@contextmanager
def _reading(home: Path, wait: float = _PATIENT_SECS) -> Iterator[sqlite3.Connection]:
    """The record as it is at one moment, for a look that changes nothing."""
    with closing(sqlite3.connect(f"{_path(home).absolute().as_uri()}?mode=ro", uri=True, timeout=wait)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        yield db


def _watching(home: Path) -> bool:
    rules, bad = settings.share_rules(home)
    return "mode" not in bad and rules["mode"] == "observe"


# --------------------------------------------------------------- the readings


def _since(home: Path, account: str, start: date) -> Fraction | None:
    """What *account* was charged since *start*, by the usage database. ``None``
    unless that is certain to be all of it: the list of routes was kept by then,
    nothing was lost since or still waits to be added, and every call has an
    estimate."""
    first = f"{start.isoformat()}T00:00:00.000Z"
    with closing(usage_db.read_only(home)) as db:
        began = db.execute("SELECT applied_at FROM schema_history WHERE version = 2").fetchone()
        if began is None or began[0] > first or usage_db.waiting(home) or db.execute(
                "SELECT 1 FROM gaps WHERE last_at >= ? LIMIT 1", (first,)).fetchone():
            return None
        spent, unknown = db.execute(
            "SELECT coalesce(sum(m.estimated_usd), 0), coalesce(sum(m.estimated_usd IS NULL), 0) FROM call_routes r "
            "LEFT JOIN call_models m ON m.call_id = r.call_id WHERE r.account = ? AND r.at >= ? AND r.call_id IS NOT NULL",
            (account, first)).fetchone()
    return None if unknown else Fraction(str(spent))


_BY_MONTH, _BY_RENEWAL = "calendar-month", "renewal-day"


def _credit(home: Path, account: str, renewal_day: int, now: datetime, basis: str | None = None) -> Amount:
    """What is left of one key's monthly limit, from self-learn's own books,
    which are only read. With a renewal day, spending counts from that day if the
    books are complete since then, and else over the calendar month. The night's
    first reading settles which (*basis*); when a later one counts from the renewal
    day and finds the books no longer complete, what is left is unknown. The month's limit holds either way, and
    so does every booking nobody has settled since the month of the last renewal."""
    limit, today = f"{account}/{share.CREDIT}", now.astimezone(timezone.utc).date()
    usd = lambda value: Fraction(str(value))  # noqa: E731
    try:
        books, month = money._read(money._path(home, account)), money._month(now)
        row = money._row(books, month)
        cap, day, chosen = usd(money._cap(home, account)), 1, _BY_MONTH
        left = cap - usd(money._counted(row))
        if renewal_day > 1:
            start = share.period_start(today, renewal_day)
            held = sum((usd(v) for name, other in books.items() if start.isoformat()[:7] <= name < month
                        for v in other["open"].values()), Fraction(0))
            left -= held
            if basis == _BY_RENEWAL or basis is None and not held:
                spent = _spent(home, account, start)
                if spent is not None:
                    day, chosen = renewal_day, _BY_RENEWAL
                    left = min(left, cap - spent - held - sum((usd(v) for v in row["open"].values()), Fraction(0)))
                elif basis == _BY_RENEWAL:
                    return Amount(limit, reason="no-record", basis=basis)
    except money._UNREADABLE:
        return Amount(limit, reason="no-record", basis=basis)
    renews = share.next_renewal(today, day)
    return Amount(limit, left=max(Fraction(0), left), renews=datetime(renews.year, renews.month, renews.day, tzinfo=timezone.utc),
                  observed=now, blocked=bool(row.get("provider_limit")), basis=chosen)


def _spent(home: Path, account: str, start: date) -> Fraction | None:
    """:func:`_since`, or ``None`` when the usage database cannot be asked."""
    try:
        return _since(home, account, start)
    except (sqlite3.Error, OSError):
        return None


def _keep(db: sqlite3.Connection, reading: int, amounts: Iterable[Amount]) -> None:
    text = lambda value: None if value is None else str(value)  # noqa: E731
    when = lambda value: None if value is None else _stamp(value)  # noqa: E731
    db.executemany("INSERT OR IGNORE INTO amounts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   [(reading, a.limit, text(a.used), text(a.left), when(a.renews), when(a.observed), int(a.blocked), a.reason,
                     a.basis)
                    for a in amounts])


def _setting_of(pool: str) -> str:
    """What the settings call a pool."""
    return "anthropic" if pool == money.CLAUDE else pool


def _program(home: Path) -> tuple[str | None, str | None]:
    """The owner's program, or why there is none to run."""
    rules, bad = settings.share_rules(home)
    return (None, "bad-setting") if "reader" in bad else (str(rules["reader"]), None) if rules["reader"] else (None, "no-program")


def _distrust(path: str) -> str | None:
    """Why the file a program's path leads to is not run."""
    here = os.stat(path)
    if not stat.S_ISREG(here.st_mode):
        return "not-a-file"
    if os.name != "nt":
        if here.st_uid != os.getuid():
            return "not-yours"
        if here.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            return "others-can-change-it"
    return None


def _environment() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k.upper() in _HELPER_ENV}


def _look(db: sqlite3.Connection, work_date: str, phase: str, now: datetime) -> int:
    """Note that a reading is asked for. Nothing is read while the record is locked."""
    db.execute("UPDATE readings SET status = 'missing', reason = 'never-came-back' WHERE status = 'asked' AND asked_at < ?",
               (_stamp(now - _OVERDUE),))
    reading = db.execute("INSERT INTO readings (work_date, phase, asked_at, status) VALUES (?, ?, ?, 'asked')",
                         (work_date, phase, _stamp(now))).lastrowid
    assert reading is not None
    return reading


def _look_now(home: Path, reading: int) -> None:
    """Between requests, when none waits: what self-learn's own
    books say at once, and the owner's program, if there is one, on its own."""
    try:
        _read_books(home, reading)
    except Exception:  # noqa: BLE001 -- the process started below tries again
        _gone()
    command, why = _program(home)
    if command:
        _launch(home, reading)
    else:
        _finish(home, reading, why, ())


def _read_books(home: Path, reading: int, wait: float = _BUSY_SECS) -> None:
    """What is left of each key, by self-learn's own books."""
    with _reading(home) as db:
        here = {row["limit_name"] for row in db.execute("SELECT limit_name FROM amounts WHERE reading = ?", (reading,))}
        work_date = db.execute("SELECT work_date FROM readings WHERE id = ?", (reading,)).fetchone()[0]
        rules, bases = json.loads(_night_settings(db, work_date)), _bases(db, work_date)
    accounts = [account for account in money.LIMITS if f"{account}/{share.CREDIT}" not in here]
    if accounts:
        amounts = _books(home, accounts, rules, bases, _now())
        with _record(home, wait=wait) as db:
            _keep(db, reading, amounts)


def _bases(db: sqlite3.Connection, work_date: str) -> dict[str, str]:
    """How each credit is counted tonight, as far as that is settled."""
    return dict(db.execute("SELECT a.limit_name, a.basis FROM amounts a JOIN readings r ON r.id = a.reading "
                           "WHERE r.work_date = ? AND a.basis IS NOT NULL AND a.reason IS NULL ORDER BY r.id DESC",
                           (work_date,)).fetchall())


def _books(home: Path, accounts: Iterable[str], rules: Mapping[str, Any], bases: Mapping[str, str], now: datetime) -> list[Amount]:
    return [_credit(home, account, rules[f"{_setting_of(account)}_renewal_day"], now, bases.get(f"{account}/{share.CREDIT}"))
            for account in accounts]


def _quick_books(here: _Night, until: float, now: datetime) -> list[Amount]:
    """For a request that finds the last look old: the credits that one small file
    tells of. One counted from its renewal day needs the usage database, which may
    be busy, so that is left to the process."""
    with _reading(here.home, _left(until)) as db:
        rules = json.loads(_night_settings(db, here.work_date))
        if not _old(db, here.work_date, rules, now):
            return []
        bases = _bases(db, here.work_date)
    return _books(here.home, [account for account in money.LIMITS if rules[f"{_setting_of(account)}_renewal_day"] <= 1
                         or bases.get(f"{account}/{share.CREDIT}") == _BY_MONTH], rules, bases, now)


def _finish(home: Path, reading: int, reason: str | None, amounts: Iterable[Amount], wait: float = _BUSY_SECS) -> None:
    with _record(home, wait=wait) as db:
        if db.execute("UPDATE readings SET status = ?, reason = ?, done_at = ? WHERE id = ? AND status = 'asked'",
                      ("missing" if reason else "read", reason, _stamp(_now()), reading)).rowcount:
            _keep(db, reading, amounts)


def _old(db: sqlite3.Connection, work_date: str, rules: Mapping[str, Any], now: datetime) -> bool:
    last = db.execute("SELECT max(asked_at) FROM readings WHERE work_date = ?", (work_date,)).fetchone()[0]
    return last is None or last < _stamp(now - timedelta(seconds=rules["refresh_secs"]))


def _launch(home: Path, reading: int | None, wait: float = _BUSY_SECS) -> None:
    """Read the books and run the owner's program in a process that nobody waits for."""
    if reading is None:
        return
    try:
        procs.spawn_detached([sys.executable, "-P", "-m", "self_learn.accounts.observe", "read", str(home), str(reading)],
                             env=_environment())
    except Exception:
        _finish(home, reading, "could-not-start", (), wait)


def _read(home: Path, reading: int) -> None:
    """In that process: the books, one run of the program, and what they say into the record."""
    with suppress(Exception):  # without them the credits keep what the last reading said
        _read_books(home, reading, _PATIENT_SECS)
    amounts: tuple[Amount, ...] = ()
    command, reason = _program(home)
    try:
        if command:
            command = os.path.realpath(command)
            reason = _distrust(command)
        if command and not reason:
            done = procs.run_bounded([command, "--fresh"], timeout=allowances.HELPER_SECS, binary=True,
                                     max_output_bytes=allowances.HELPER_BYTES, cwd=str(_path(home).parent), env=_environment())
            amounts = allowances.read(done.stdout, _now())  # its exit code is 1 when one service of several failed
    except procs.BoundedTimeout:
        reason = "time-limit"
    except procs.OutputLimitExceeded:
        reason = "too-much-output"
    except OSError:
        reason = "could-not-start"
    except ValueError as exc:
        reason = str(exc) if str(exc) in ("not-json", "unknown-shape") else "unknown-shape"
    _finish(home, reading, reason, amounts, _PATIENT_SECS)


# ------------------------------------------------------------------ the night


def _begin(home: Path, work_date: str, *, inside: bool) -> bool:
    """Whether the night can be watched."""
    now = _now()
    found, bad = settings.share_rules(home)
    # Where the program lies is nobody's business in a record.
    written = json.dumps({**{name: value for name, value in found.items() if name != "reader"}, "unusable": bad})
    off = ", ".join(name for name in bad if name in settings.SHARE_WHOLE)
    off = f"unusable setting: {off}" if off else None
    with _record(home, work_date) as db:
        row = db.execute("SELECT settings, off FROM nights WHERE work_date = ?", (work_date,)).fetchone()
        if row is None:
            db.execute("INSERT INTO nights (work_date, began_at, settings, off) VALUES (?, ?, ?, ?)",
                       (work_date, _stamp(now), written, off))
            db.execute("DELETE FROM nights WHERE work_date NOT IN (SELECT work_date FROM nights ORDER BY work_date DESC LIMIT ?)",
                       (allowances.HISTORY_NIGHTS,))
        elif row["off"] is not None:  # nothing of it was recorded, so a corrected setting may begin it
            db.execute("UPDATE nights SET settings = ?, off = ? WHERE work_date = ?", (written, off, work_date))
        else:
            written, off = row["settings"], None
            if not inside:
                db.execute("UPDATE nights SET ended_at = NULL WHERE work_date = ?", (work_date,))
        if off is not None:
            return False
        rules = json.loads(written)
        reading = _look(db, work_date, "refresh" if inside else "start", now) if _old(db, work_date, rules, now) else None
    if reading is not None:
        _look_now(home, reading)
    return True


def _end(home: Path, work_date: str) -> None:
    if not _watching(home):  # switched off on the way: nothing more is written or run
        return
    now = _now()
    with _record(home, work_date) as db:
        db.execute("UPDATE nights SET ended_at = ? WHERE work_date = ?", (_stamp(now), work_date))
        reading = _look(db, work_date, "end", now)
    _look_now(home, reading)


@contextmanager
def passing() -> Iterator[None]:
    """One pass over the scheduled jobs. The first :func:`night` inside stays
    open until the pass is over, so a pass that runs no job leaves no trace."""
    global _open, _passing
    opened: list[_Night] = []
    with _guard:
        _passing = opened
    try:
        yield
    finally:
        with _guard:
            _passing = None
            _open = None if opened else _open
        for here in opened:
            _close(here)


def _close(here: _Night) -> None:
    try:
        _end(here.home, here.work_date)
    except Exception:  # noqa: BLE001 -- watching never fails a job
        _gone()


@contextmanager
def night(home: Path | str, work_date: str) -> Iterator[None]:
    """One scheduled job, or several, that belong to the night of *work_date*.
    Inside another one it only sees to it that the last look is not old. Nothing
    that goes wrong here reaches the jobs, and what they raise passes through."""
    global _open
    mine = False
    try:
        place = Path(home)
        with _guard:
            outer = _open
        if outer is not None:
            if _watching(outer.home):
                _begin(outer.home, outer.work_date, inside=True)
        elif _watching(place) or "mode" in settings.share_rules(place)[1]:  # an unusable mode is off, and says so
            if _begin(place, work_date, inside=False):
                with _guard:
                    _open = _Night(place, work_date)
                    mine = _passing is None
                    if _passing is not None:
                        _passing.append(_open)
    except Exception:  # noqa: BLE001 -- watching never fails a job
        _gone()
    try:
        yield
    finally:
        if mine:
            with _guard:
                _open = None
            _close(_Night(Path(home), work_date))


# ------------------------------------------------------------------ the block


def _offer(route: Route, short: frozenset[str]) -> share.Offer:
    pool = route.pool or route.route
    if pool in allowances.SUBSCRIPTIONS:
        limits = [f"{pool}/week"]
        if pool == "plan" and "fable" in (route.model or "").lower():
            limits.append("plan/fable")
        if f"{pool}/short" in short:
            limits.append(f"{pool}/short")
    elif pool in money.LIMITS or f"{pool}/{share.CREDIT}" == allowances.OPENROUTER:
        limits = [f"{pool}/{share.CREDIT}"]
    else:
        limits = []
    usd = None if route.usd is None else Fraction(str(route.usd))
    return share.Offer(route.route, pool, tuple(limits), usd, route.model, usd)


def _common(members: list[tuple[share.Offer, ...]]) -> tuple[share.Offer, ...]:
    """What a whole block can be offered: the routes, by pool and model, that all
    of its requests can take, each with the sum of what they can cost."""
    kind = lambda o: (o.route, o.pool, o.model)  # noqa: E731
    found = []
    for offer in members[0]:
        same = [next((o for o in offers if kind(o) == kind(offer)), None) for offers in members]
        costs = [o.usd for o in same if o is not None and o.usd is not None]
        if None not in same:
            known = len(costs) == len(members)
            found.append(replace(offer, usd=sum(costs, Fraction(0)) if known else None, each=max(costs) if known else None))
    return tuple(found)


def _amount(row: sqlite3.Row) -> Amount:
    fraction = lambda value: None if value is None else Fraction(value)  # noqa: E731
    when = lambda value: None if value is None else datetime.fromisoformat(value)  # noqa: E731
    return Amount(row["limit_name"], fraction(row["used"]), fraction(row["left_usd"]), when(row["renews_at"]),
                  when(row["observed_at"]), bool(row["blocked"]), row["reason"], row["basis"])


_ALWAYS = ("plan/week", "codex/week", "agy/week", "agy/short", allowances.OPENROUTER)


def _history(db: sqlite3.Connection, work_date: str) -> tuple[dict[str, list[Amount]], frozenset[str]]:
    """Every attempt to read each limit tonight, in order, failed ones included,
    and the five-hour windows that hold now. A reading still being waited for is
    no attempt yet. One that was seen used up holds for the whole night, also when
    a later reading leaves it out."""
    found: dict[str, dict[str, Amount]] = {}
    for row in db.execute("SELECT r.id AS number, a.* FROM amounts a JOIN readings r ON r.id = a.reading WHERE r.work_date = ?",
                          (work_date,)):
        found.setdefault(row["number"], {})[row["limit_name"]] = _amount(row)
    seen: dict[str, list[Amount]] = {}
    short = frozenset({"agy/short"})
    used_up: set[str] = set()
    for row in db.execute("SELECT id, status, reason FROM readings WHERE work_date = ? ORDER BY id", (work_date,)):
        here = found.get(row["id"], {})
        if row["status"] == "missing":  # the program said nothing at all
            here |= {limit: Amount(limit, reason=row["reason"]) for limit in (*_ALWAYS, "plan/fable")}
        elif row["status"] == "read":
            here.setdefault("plan/fable", Amount("plan/fable", reason="missing"))
            # Claude and Codex may leave this window out, and then it does not hold.
            short = frozenset({"agy/short", *(limit for limit in here if limit.endswith("/short"))})
            used_up |= {limit for limit in short & here.keys() if _used_up(here[limit])}
        for limit, amount in here.items():
            seen.setdefault(limit, []).append(amount)
    return seen, short | used_up


def _used_up(amount: Amount) -> bool:
    return amount.reason is None and (amount.blocked or amount.used is not None
                                      and amount.used >= 100 - allowances.SHORT_FLOOR_POINTS)


def _budget(limit: str, tries: list[Amount], rules: Mapping[str, Any], now: datetime) -> share.Budget:
    """Tonight's budget of one limit, from what has been read by now."""
    pool, kind = limit.split("/")
    name = "fable" if kind == "fable" else _setting_of(pool)
    if any(bad.startswith(f"{name}_") for bad in rules["unusable"]):
        return share.Budget(closed="bad-setting")
    # The night is counted from its first good reading, and only the latest try
    # says what there is now: a good figure does not outlive a failed look.
    good = [a for a in tries if a.reason is None]
    if not good:
        return share.Budget(closed="no-baseline")
    if tries[-1].reason is not None:
        return share.Budget(closed=tries[-1].reason)
    last = good[-1].observed
    allowed = max(allowances.MAX_AGE, min(allowances.OLDEST, 2 * timedelta(seconds=rules["refresh_secs"])))
    if last is None or now - last > allowed:
        return share.Budget(closed="stale")
    number = lambda what: Fraction(str(rules[f"{name}_{what}"]))  # noqa: E731
    if kind != share.CREDIT:
        return share.window([a.as_used() for a in good], share=None if kind == "short" else number("points"),
                            floor=allowances.SHORT_FLOOR_POINTS if kind == "short" else number("floor"),
                            tolerance=allowances.TOLERANCE_POINTS, same_within=allowances.SAME_RENEWAL)
    first = good[0]
    assert first.left is not None and first.observed is not None
    if limit == allowances.OPENROUTER or rules[f"{name}_pace"] == "fixed":
        tonight = number("nightly_usd")
    else:
        assert first.renews is not None
        tonight = first.left / share.nights_left(first.observed.date(), first.renews.date())
    return share.credit([a.as_left() for a in good], tonight)


def _rates() -> share.Rates:
    return share.Rates(dict.fromkeys(allowances.SUBSCRIPTIONS, allowances.POINTS_PER_REQUEST))


def _name(value: Fraction | None) -> str | None:
    return None if value is None else str(value)


def _written(ask: share.Ask, dealt: Mapping[str, Fraction], rates: share.Rates, bases: Mapping[str, str | None]) -> str:
    """Everything the arithmetic used. :func:`_ask` is the way back."""
    return json.dumps({
        "algorithm": share.ALGORITHM, "identity": ask.identity, "requests": ask.requests,
        "offers": [dict(route=o.route, pool=o.pool, limits=o.limits, usd=_name(o.usd), model=o.model, each=_name(o.each))
                   for o in ask.offers],
        "budgets": {limit: dict(tonight=_name(b.tonight), risen=_name(b.risen), closed=b.closed, opened=_name(b.opened),
                                latest=_name(b.latest), basis=bases.get(limit)) for limit, b in ask.budgets.items()},
        "dealt_before": {limit: str(n) for limit, n in dealt.items()},
        "points_per_request": {pool: str(n) for pool, n in rates.points.items()},
        "part_of_highest_cost": {route: str(n) for route, n in rates.cost.items()},
    })


def last_night(home: Path, tonight: str, working: bool = False) -> tuple[bool, str]:
    """Whether all is well with the record of the newest night, *tonight* at the
    latest, and a line about it. *working*: the background service runs a job now,
    so that a night without an end is no trouble. Only reads, and waits for nobody."""
    rules, bad = settings.share_rules(home)
    if "mode" in bad:
        return False, "Not recording: accounts.share_mode holds something else than off or observe."
    if rules["mode"] != "observe":
        return True, "Switched off (accounts.share_mode)."
    try:
        if not _path(home).exists():
            return True, "No night has been recorded yet."
        with _reading(home, _GLANCE_SECS) as db:
            night_ = db.execute("SELECT * FROM nights ORDER BY work_date DESC LIMIT 1").fetchone()
            if night_ is None:
                return True, "No night has been recorded yet."
            day = night_["work_date"]
            requests = db.execute("SELECT count(*) FROM requests WHERE work_date = ?", (day,)).fetchone()[0]
            gone = _stamp(_now() - _OVERDUE)
            readings = Counter("never-came-back" if row["status"] == "asked" and row["asked_at"] < gone else row["reason"] or row["status"]
                               for row in db.execute("SELECT status, reason, asked_at FROM readings WHERE work_date = ?", (day,)))
    except (sqlite3.Error, OSError) as exc:
        busy = (getattr(exc, "sqlite_errorcode", None) or 0) & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
        return False, "The record is busy just now. Ask again in a moment." if busy else "The record cannot be read."
    late = day < tonight
    said = [f"The night of {tonight} has no record. The last one that has:"] if late else []
    if night_["off"] is not None:
        return False, " ".join([*said, f"Night of {day} not recorded: {night_['off']}."])
    missing = {why.replace("-", " "): n for why, n in readings.items() if why not in ("read", "asked")}
    why = f" ({', '.join(f'{name}: {n}' for name, n in sorted(missing.items()))})" if missing else ""
    unfinished = night_["ended_at"] is None and not working
    state = "recorded" if night_["ended_at"] is not None else "left unfinished" if unfinished else "still being recorded"
    said.append(f"Night of {day} {state}, {requests} request{'' if requests == 1 else 's'}. "
                f"{sum(missing.values())} of {readings.total()} allowance readings missing{why}.")
    if readings["asked"]:
        said.append(f"{readings['asked']} still on the way.")
    if night_["lost"]:
        said.append(f"{night_['lost']} thing{'' if night_['lost'] == 1 else 's'} could not be saved.")
    # Without a program of the owner's there is nothing that could have been read.
    return not late and not unfinished and not night_["lost"] and not missing.keys() - {"no program"}, " ".join(said)


class Unknown(ValueError):
    """A record that this version cannot deal again."""


def _ask(written: str) -> tuple[share.Ask, share.Rates]:
    data = json.loads(written)
    if data.get("algorithm") != share.ALGORITHM:
        raise Unknown(f"it was dealt by {data.get('algorithm')!r}, and this version knows only {share.ALGORITHM}")
    number = lambda value: None if value is None else Fraction(value)  # noqa: E731
    offers = tuple(share.Offer(o["route"], o["pool"], tuple(o["limits"]), number(o["usd"]), o["model"], number(o["each"]))
                   for o in data["offers"])
    budgets = {limit: share.Budget(Fraction(b["tonight"]), Fraction(b["risen"]), b["closed"], number(b["opened"]), number(b["latest"]))
               for limit, b in data["budgets"].items()}
    return (share.Ask(tuple(data["identity"]), data["requests"], offers, budgets),
            share.Rates(*({name: Fraction(n) for name, n in data[what].items()} for what in ("points_per_request", "part_of_highest_cost"))))


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:16]


@dataclass(frozen=True)
class _Work:
    """What a call of :func:`block` is about."""

    job: str
    step: str
    request: str
    part: int
    requests: int
    group: str | None
    seat: Seat | None

    def blocks(self, size: int) -> list[tuple[str, range]]:
        """With a seat: the blocks of its list up to its own, each with the
        positions in it."""
        seat = self.seat
        assert seat is not None
        if seat.total < 1 or not 0 <= seat.position < seat.total:
            raise ValueError("no such seat")
        size = seat.total if seat.together else size
        return [(f"list-{_hash(seat.batch)}-{n}", range(n * size, min((n + 1) * size, seat.total)))
                for n in range(seat.position // size + 1)]


def _dealt(db: sqlite3.Connection, work_date: str, work: _Work, name: str) -> sqlite3.Row | None:
    """The draw that settled a block."""
    return db.execute("SELECT * FROM deals WHERE work_date = ? AND job = ? AND step = ? AND block = ? ORDER BY id LIMIT 1",
                      (work_date, work.job, work.step, name)).fetchone()


def _deal(db: sqlite3.Connection, work_date: str, rules: Mapping[str, Any], now: datetime, work: _Work, name: str,
          members: list[list[Route]], first: sqlite3.Row | None = None) -> int:
    """Deal a whole block, or what joins one that was dealt before; the number
    of the new deal. *first*: the deal of the block it joins, when that is known.
    A correction may run under another step than the request it corrects: it is
    written down under its own, and dealt as part of that request's block."""
    if first is not None and (first["job"], first["step"]) != (work.job, work.step):
        name = f"{first['step']}/{first['block']}"  # never taken for a block of its own step
    first = first or _dealt(db, work_date, work, name)
    seen, short = _history(db, work_date)
    offers = _common([tuple(_offer(route, short) for route in routes) for routes in members])
    block_ = (work.job, work.step, name) if first is None else (first["job"], first["step"], first["block"])
    ask = share.Ask((_SEED, _SCOPE, work_date, _PROJECT, *block_), work.requests * len(members), offers,
                    {limit: _budget(limit, seen.get(limit, []), rules, now)
                     for limit in sorted({limit for offer in offers for limit in offer.limits})})
    dealt: dict[str, Fraction] = {}
    for row in db.execute("SELECT deal FROM deals WHERE work_date = ? ORDER BY id", (work_date,)):
        for limit, need in json.loads(row["deal"])["takes"].items():
            dealt[limit] = dealt.get(limit, Fraction(0)) + Fraction(need)
    pinned = None if first is None else share.Deal(first["chosen"], first["reason"], first["pool"], first["model"])
    rates = _rates()
    deal = share.place(ask, dealt, rates, pinned=pinned)
    bases = {limit: next((a.basis for a in reversed(seen.get(limit, [])) if a.reason is None), None) for limit in ask.budgets}
    number = db.execute(
        "INSERT INTO deals (work_date, job, step, block, at, reading, inputs, chosen, pool, model, reason, deal, uncalibrated) "
        "VALUES (?, ?, ?, ?, ?, (SELECT max(id) FROM readings WHERE work_date = ?), ?, ?, ?, ?, ?, ?, ?)",
        (work_date, work.job, work.step, name, _stamp(now), work_date, _written(ask, dealt, rates, bases),
         deal.chosen, deal.pool, deal.model, deal.reason,
         json.dumps({"weights": [[route, pool, str(weight)] for route, pool, weight in deal.weights], "refused": dict(deal.refused),
                     "takes": {limit: str(need) for limit, need in deal.takes.items()}, "digest": deal.digest}),
         int(any(offer.pool in allowances.SUBSCRIPTIONS for offer in offers)))).lastrowid
    assert number is not None
    return number


def _place(db: sqlite3.Connection, work_date: str, rules: Mapping[str, Any], now: datetime, work: _Work,
           offered: Mapping[int, list[Route]]) -> tuple[int, int]:
    """The deal that a request belongs to, and 1 if its block was counted out.
    *offered*: the routes by position, its own under -1."""
    own = [offered[-1]]
    earlier = db.execute("SELECT d.* FROM requests r JOIN deals d ON d.id = r.deal WHERE r.request = ? AND r.work_date = ? "
                         "ORDER BY r.part LIMIT 1", (work.request, work_date)).fetchone()
    if earlier:  # a further send of a request stays with it
        first = _dealt(db, work_date, replace(work, job=earlier["job"], step=earlier["step"]), earlier["block"])
        return _deal(db, work_date, rules, now, work, earlier["block"], own, first), 0
    if work.seat is not None:
        number = 0
        for name, positions in work.blocks(rules["block_requests"]):
            known = _dealt(db, work_date, work, name)
            number = known["id"] if known else _deal(db, work_date, rules, now, work, name, [offered[n] for n in positions])
        return number, 0
    if work.step in _WHOLE_NIGHT:
        return _deal(db, work_date, rules, now, work, "night", own), 0
    if work.group is not None:
        return _deal(db, work_date, rules, now, work, "group-" + _hash(work.group), own), 0
    before = db.execute("SELECT count(*) FROM requests r JOIN deals d ON d.id = r.deal WHERE r.work_date = ? AND d.job = ? "
                        "AND d.step = ? AND r.counted = 1", (work_date, work.job, work.step)).fetchone()[0]
    return _deal(db, work_date, rules, now, work, str(before // rules["block_requests"]), own), 1


def _offered(here: _Night, work: _Work, routes: Callable[..., Iterable[Route]], until: float) -> dict[int, list[Route]]:
    """Ask the caller for the routes, before the record is locked: of this request,
    and of the whole list up to the end of its block as far as it is not dealt yet."""
    if work.seat is None:
        return {-1: list(routes())}
    offered = {-1: list(routes(work.seat.position))}
    if work.part == 1:
        with _reading(here.home, _left(until)) as db:
            size = json.loads(_night_settings(db, here.work_date))["block_requests"]
            for name, positions in work.blocks(size):
                if _dealt(db, here.work_date, work, name) is None:
                    for n in positions:
                        _left(until)
                        offered[n] = offered[-1] if n == work.seat.position else list(routes(n))
    return offered


def _left(until: float) -> float:
    """How long there is still to wait for a turn."""
    left = until - _WRITE_SECS - time.monotonic()
    if left <= 0:
        raise _TooLate
    return left


def _night_settings(db: sqlite3.Connection, work_date: str) -> str:
    return db.execute("SELECT settings FROM nights WHERE work_date = ?", (work_date,)).fetchone()[0]


def block(home: Path | str, *, job: str, step: str, request: str, routes: Callable[..., Iterable[Route]] | None = None,
          part: int = 1, requests: int = 1, group: str | None = None, seat: Seat | None = None,
          answered: str | None = None, paid: float | None = None) -> None:
    """Write down where this work would have gone, and where it went. See the
    top of this module."""
    _tell(home, _BUSY_SECS, job=job, step=step, request=request, routes=routes, part=part, requests=requests, group=group,
          seat=seat, answered=answered, paid=paid)


def _tell(home: Path | str, within: float, *, job: str, step: str, request: str, routes: Callable[..., Iterable[Route]] | None = None,
          part: int = 1, requests: int = 1, group: str | None = None, seat: Seat | None = None,
          answered: str | None = None, paid: float | None = None) -> bool:
    """:func:`block` in *within* seconds or not at all: whatever takes longer is
    left out and counted. Whether it was written down."""
    until = time.monotonic() + within
    try:
        with _guard:
            here = _open
        if here is None or not context.same_ledger(here.home, Path(home)) or not _watching(here.home):
            return False
        if seat is not None and step in _WHOLE_NIGHT:  # one block whatever the list says
            routes, seat = routes and partial(routes, seat.position), None
        work = _Work(job, step, request, part, requests, group, seat)
        offered = None if routes is None else _offered(here, work, routes, until)
        now, ask = _now(), None
        books = [] if routes is None else _quick_books(here, until, now)
        with _record(here.home, here.work_date, wait=_left(until), tidy=False) as db:
            known = db.execute("SELECT 1 FROM requests WHERE request = ? AND part = ?", (request, part)).fetchone()
            if not known:
                if offered is None:
                    raise LookupError("an answer to a request nobody mentioned")
                rules = json.loads(_night_settings(db, here.work_date))
                if _old(db, here.work_date, rules, now):
                    ask = _look(db, here.work_date, "refresh", now)
                    _keep(db, ask, books)
                number, counted = _place(db, here.work_date, rules, now, work, offered)
                highest = {route.route: str(Fraction(str(route.usd))) for route in reversed(offered[-1]) if route.usd is not None}
                db.execute("INSERT INTO requests (work_date, deal, counted, request, part, at, highest) VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (here.work_date, number, counted, request, part, _stamp(now), json.dumps(highest)))
            if answered:
                charged = paid is not None and math.isfinite(paid) and paid >= 0
                # The same answer told again without an amount leaves the one that is known.
                db.execute("UPDATE requests SET paid_usd = coalesce(?, CASE WHEN answered = ? THEN paid_usd END), answered = ?, answered_at = ? "
                           "WHERE request = ? AND part = ?",
                           (str(Fraction(str(paid))) if charged else None, answered, answered, _stamp(now), request, part))
        _launch(here.home, ask, max(0.0, until - time.monotonic()))
        return True
    except Exception:  # noqa: BLE001 -- watching never fails a call
        _gone()
        return False


def _text(prompt: str, known: Text | None = None) -> Text:
    from .bridge import suspect  # late: it needs this module

    written = prompt.encode()
    digest = hashlib.sha256(written).digest()
    return known if known is not None and known.digest == digest else Text(len(written), digest, suspect(prompt))


def look_over(home: Path, total: int, prompt: Callable[[int], str]) -> list[Text]:
    """What the record needs of every prompt of a list. Called before the first is
    sent, so that none of them waits while the others' texts are searched: blocks
    are dealt in the order of the list, also when a later request comes first."""
    try:
        with _guard:
            here = _open
        if here is None or not context.same_ledger(here.home, home) or not _watching(here.home):
            return []
        return [_text(prompt(n)) for n in range(total)]
    except Exception:  # noqa: BLE001 -- watching never fails a job
        _gone()
        return []


@contextmanager
def asking(home: Path, req: Ask, listed: tuple[Sending, int] | None = None) -> Iterator[Seen]:
    """Around one real request on its way through the fixed order
    (:func:`.route.answer`): :func:`block` before it and after it, which together
    hold it up for ``_CALL_SECS`` at most. The search for secrets in its text is not
    counted, because the router then does without its own. What a person asked for
    and a trial are no part of a night."""
    seen = Seen()
    with _guard:
        here = _open
    run = context.current()
    if here is None or run is None or req.trial or req.by_hand:
        yield seen
        return
    from . import bridge  # late: it needs this module

    try:
        told = bridge.suspect(req.instructions)
        own = _text(req.prompt, listed[0].texts[listed[1]] if listed is not None and listed[0].texts else None)
    except Exception:  # noqa: BLE001 -- the router looks at the text itself then
        _gone()
        yield seen
        return
    seen.suspicious = told or own.suspicious
    began = time.monotonic()
    found: dict[bool, Any] = {}

    def routes(position: int | None = None) -> list[Route]:
        text = own if listed is None or position is None or position == listed[1] else listed[0].texts[position]
        suspicious = told or text.suspicious
        if suspicious not in found:
            found[suspicious] = bridge.preview(home, req, suspicious)
        return bridge.priced(found[suspicious], text.size, req.now())

    seat = None if listed is None else Seat(listed[1], listed[0].total, listed[0].batch)
    # A correction is a further send under the number the router goes on from.
    work = dict[str, Any](job=run.job, step=req.step, request=req.tag.request, part=req.tag.progress.attempts + 1, seat=seat)
    written = _tell(home, _CALL_SECS - _AFTER_SECS, **work, routes=routes)
    left = _CALL_SECS - (time.monotonic() - began)
    try:
        yield seen
    finally:
        last = seen.attempts[-1] if seen.attempts and seen.attempts[-1].disposition == "answered" else None
        if written:  # else it is lost already, and there is nothing to add an answer to
            _tell(home, left, **work, answered=last.route if last else "none",
                  paid=None if last is None or last.charged_usd is None else float(last.charged_usd))


# ------------------------------------------------------------- a night again


@dataclass(frozen=True)
class Measured:
    """How much of the highest possible cost one route really charged in one step."""

    route: str
    step: str
    ratio: Fraction
    calls: int


def _measure(rows: Iterable[sqlite3.Row]) -> list[Measured]:
    """From the requests of which both are known, dollar for dollar."""
    sums: dict[tuple[str, str], list[Any]] = {}
    for row in rows:
        most = Fraction(json.loads(row["highest"]).get(row["answered"], 0))
        if row["paid_usd"] is not None and most:
            total = sums.setdefault((row["answered"], row["step"]), [Fraction(0), Fraction(0), 0])
            total[0] += Fraction(row["paid_usd"])
            total[1] += most
            total[2] += 1
    return [Measured(route, step, paid / most, calls) for (route, step), (paid, most, calls) in sorted(sums.items())]


def again(home: Path, points: Mapping[str, Fraction], cost: Mapping[str, Fraction], *, measured: bool = False,
          since: str = "", until: str = "9999") -> dict[str, Any]:
    """The recorded nights dealt again. Only reads the record. Each block starts
    from the rates saved with it; *measured* ratios replace its costs, and *points*
    and *cost* replace whatever they name."""
    with _reading(home) as db:
        nights = db.execute("SELECT * FROM nights WHERE work_date BETWEEN ? AND ? ORDER BY work_date", (since, until)).fetchall()
        rows = db.execute("SELECT r.*, d.step, d.chosen, d.reason FROM requests r JOIN deals d ON d.id = r.deal "
                          "WHERE r.work_date BETWEEN ? AND ? ORDER BY r.id", (since, until)).fetchall()
        deals = db.execute("SELECT id, work_date, step, inputs FROM deals WHERE work_date BETWEEN ? AND ? ORDER BY id", (since, until)).fetchall()
        readings = db.execute("SELECT work_date, status, reason FROM readings WHERE work_date BETWEEN ? AND ?", (since, until)).fetchall()
    ratios = _measure(rows)
    count = lambda names: dict(sorted(Counter(names).items()))  # noqa: E731
    shown = []
    used: dict[tuple[str, str], set[Fraction]] = {}
    for night_ in nights:
        mine = lambda table, day=night_["work_date"]: [row for row in table if row["work_date"] == day]  # noqa: E731
        asks = []
        for row in mine(deals):
            try:
                ask, rates = _ask(row["inputs"])
            except Unknown as exc:
                raise Unknown(f"The night of {night_['work_date']} cannot be dealt again: {exc}.") from None
            found = {m.route: min(Fraction(1), m.ratio) for m in ratios if measured and m.ratio and m.step == row["step"]}
            asks.append((ask, share.Rates({**rates.points, **points}, {**rates.cost, **found, **cost})))
            for m in ratios:
                if m.step == row["step"]:
                    used.setdefault((m.route, m.step), set()).add(asks[-1][1].cost.get(m.route, Fraction(1)))
        new = dict(zip((row["id"] for row in mine(deals)), share.again(asks)))
        here = [(row, new[row["deal"]]) for row in mine(rows)]
        shown.append({
            "night": night_["work_date"], "ended": night_["ended_at"] is not None, "off": night_["off"], "requests": len(here),
            "lost": night_["lost"], "answered": count(row["answered"] or "unknown" for row, _deal in here),
            "recorded": count(row["chosen"] or row["reason"] for row, _deal in here),
            "again": count(deal.chosen or deal.reason or "wait" for _row, deal in here),
            "left_out": {route: count(reasons) for route, reasons in _reasons(deal for _row, deal in here).items()},
            "readings": count(row["reason"] or row["status"] for row in mine(readings)),
        })
    def dealt_by(m: Measured) -> dict[str, Any]:
        """The rate the nights were really dealt by, and why it is not the measured one."""
        rates = sorted(used[m.route, m.step])
        if rates == [m.ratio]:
            return {"used": round(float(m.ratio), 4), "why": None}
        why = ("another rate was given with --cost" if m.route in cost else "not asked for with --cost measured" if not measured
               else "nothing was charged, which is no rate to deal by" if not m.ratio else "more was charged than the highest cost")
        return {"used": [round(float(rate), 4) for rate in rates] if len(rates) > 1 else round(float(rates[0]), 4), "why": why}

    return {"measured": [dict(route=m.route, step=m.step, part_of_highest_cost=round(float(m.ratio), 4), calls=m.calls, **dealt_by(m))
                         for m in ratios],
            "nights": shown}


def _reasons(deals: Iterable[share.Deal]) -> dict[str, list[str]]:
    reasons: dict[str, list[str]] = {}
    for deal in deals:
        for route, why in deal.refused.items():
            reasons.setdefault(route, []).append(why)
    return reasons


def _rate(text: str) -> tuple[str, Fraction]:
    name, _, number = text.partition("=")
    try:
        value = Fraction(number)
    except (ValueError, ZeroDivisionError):
        value = Fraction(0)
    if not name or value <= 0:
        raise argparse.ArgumentTypeError("use name=number, with a number above 0")
    return name, value


def _part(text: str) -> tuple[str, Fraction] | None:
    if text == "measured":
        return None
    name, value = _rate(text)
    if value > 1:
        raise argparse.ArgumentTypeError("a part of the highest possible cost is above 0 and at most 1")
    return name, value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m self_learn.accounts.observe", description="The record of the nightly share-out.")
    verbs = parser.add_subparsers(dest="verb", required=True)
    one = verbs.add_parser("read", help="take one reading (started by self-learn itself)")
    one.add_argument("home", type=Path)
    one.add_argument("reading", type=int)
    more = verbs.add_parser("again", help="deal the recorded nights again under other estimates; changes nothing")
    more.add_argument("--home", type=Path, default=None)
    more.add_argument("--points", type=_rate, action="append", default=[], metavar="plan=0.02",
                      help="points of a subscription's weekly allowance that one request takes")
    more.add_argument("--cost", type=_part, action="append", default=[], metavar="measured|openai=0.3",
                      help="part of the highest possible cost that a route is expected to charge (above 0, at most 1); "
                           "'measured' takes it, for each route and step, from what the recorded calls really cost")
    more.add_argument("--from", dest="since", default="", metavar="YYYY-MM-DD")
    more.add_argument("--to", dest="until", default="9999", metavar="YYYY-MM-DD")
    args = parser.parse_args(argv)
    if args.verb == "read":
        _read(args.home, args.reading)
        return 0
    home = args.home or resolve_home()
    if not _path(home).exists():
        print("No night has been recorded yet.", file=sys.stderr)
        return 1
    try:
        found = again(home, dict(args.points), dict(c for c in args.cost if c), measured=None in args.cost,
                      since=args.since, until=args.until)
    except Unknown as exc:
        print(exc, file=sys.stderr)
        return 1
    print(json.dumps(found, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
