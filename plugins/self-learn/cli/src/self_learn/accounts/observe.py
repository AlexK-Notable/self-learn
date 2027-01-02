"""What the nightly share-out would have chosen, written down beside what really
happened (02 §3a.22, "Watching a share-out").

It only watches. The fixed order decides every real call; nothing here books
money, counts toward a limit, sends a request to a model or answers a caller.
Two things are called from outside:

    with observe.night(home, work_date):        # around a pass of scheduled jobs
        for job in due:
            with observe.night(home, work_date):    # and around each job in it
                job.run()

The outer one reads the allowances as the night's work begins and ends. The
inner one only reads them again when the last look has become old, so that the
job's first request finds a current one. Put none around an idle pass.

    observe.block(home, job="occasions", step="occasions.read", request=tag.request,
                  routes=lambda: [observe.Route("plan", model),
                                  observe.Route("openai", other, usd=prices.worst(other, size, now))])
    ...                                         # the real call, as always
    observe.block(home, job="occasions", step="occasions.read", request=tag.request, answered="openai")

:func:`block` is the one function for the call path: once before the send, with
the routes that qualify in the owner's order and the most each would cost in US
dollars (a subscription has no cost), and once after it with the route that
answered, or ``"none"``. It returns nothing and raises nothing. *routes* is a
function so that working them out cannot fail the call either, and so that
nothing is worked out when there is no night to watch: outside
:func:`night`, in a command typed by a person, or with ``accounts.share_mode``
at ``off``, it does nothing at all. Use *part* 2, 3 ... for a further send of
the same request, such as a correction; a lost connection tried again is not
one. Use *group* where requests must go to one account together; any text will
do, and only its hash is kept. Asking twice about the same request and part
changes nothing.

Reading the allowances takes seconds, so it happens in a process of its own,
which runs the owner's program (``accounts.share_reader``) inside a time limit
and saves the result. Nobody waits for it: a block is dealt with the readings
that have arrived by then, and a reading that fails or never comes back stays
in the record as missing, with the reason.

Each request is kept with all the arithmetic used, so that a finished night can
be dealt again under a measured figure:

    python -m self_learn.accounts.observe again --points plan=0.02 --cost openai=0.3
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import threading
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any

from model_routing import allowances, share
from model_routing.allowances import Amount

from .. import settings
from ..ledger import resolve_home
from ..primitives import fsops, procs
from ..usage import context, db as usage_db
from . import keys, money

__all__ = ["Route", "block", "night"]

#: The longest a job may be held up by another writer of the record.
_BUSY_SECS = 0.5
#: The reading process has nobody waiting for it.
_PATIENT_SECS = 20.0
#: The parts of a draw's identity that do not vary here.
_SEED, _SCOPE, _PROJECT = "night", "local", "self-learn"
#: One step that is always one block for the whole night, corrections included:
#: its requests build on one another.
_WHOLE_NIGHT = frozenset({"user-model.distil"})
#: All that the reading program gets of our environment. A key under any name
#: stays out.
_HELPER_ENV = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR", "XDG_RUNTIME_DIR", "XDG_CACHE_HOME",
    "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "HERMES_HOME",
    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERPROFILE", "USERNAME", "APPDATA", "LOCALAPPDATA",
})

_TABLES = """
CREATE TABLE nights (
  work_date TEXT PRIMARY KEY, began_at TEXT NOT NULL,
  ended_at TEXT,                 -- NULL: still going, or it was interrupted
  settings TEXT NOT NULL,        -- as they were when the night began; they hold for all of it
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
  PRIMARY KEY (reading, limit_name)
);
CREATE TABLE requests (
  id INTEGER PRIMARY KEY, work_date TEXT NOT NULL REFERENCES nights ON DELETE CASCADE,
  job TEXT NOT NULL, step TEXT NOT NULL, block TEXT NOT NULL, counted INTEGER NOT NULL,
  request TEXT NOT NULL, part INTEGER NOT NULL, at TEXT NOT NULL,
  reading INTEGER,               -- the newest reading asked for by then
  inputs TEXT NOT NULL,          -- everything the arithmetic used: `_ask` turns it back
  chosen TEXT, reason TEXT,      -- where it would have gone, or why nowhere
  deal TEXT NOT NULL,            -- weights, routes left out, what it was charged, the draw's digest
  uncalibrated INTEGER NOT NULL, -- 1: a subscription was weighed by an assumed cost
  answered TEXT, answered_at TEXT,
  UNIQUE (request, part)
);
CREATE INDEX requests_by_block ON requests (work_date, job, step, block, id);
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
class _Night:
    home: Path
    work_date: str


_guard = threading.Lock()
_open: _Night | None = None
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
def _record(home: Path, work_date: str | None = None, *, wait: float = _BUSY_SECS) -> Iterator[sqlite3.Connection]:
    """The record, in one short transaction. With *work_date* it also says how
    much of that night could not be saved before. A damaged record is put
    aside: it is a cache, and the next use begins a new one."""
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


def _settings(home: Path) -> dict[str, Any]:
    """The share-out's numbers, by their names after ``accounts.share_``. Where
    the program lies is nobody's business in a record."""
    start = "accounts.share_"
    return {s.name.removeprefix(start): settings.resolve_setting(home, s)[0] for s in settings.REGISTRY
            if s.name.startswith(start) and s.name != "accounts.share_reader"}


def _watching(home: Path) -> bool:
    return settings.resolve_setting(home, settings.by_name("accounts.share_mode"))[0] == "observe"


# --------------------------------------------------------------- the readings


def _since(home: Path, account: str, start: date) -> Fraction | None:
    """What *account* was charged since *start*, by the usage database; ``None``
    when that does not reach back so far."""
    first = f"{start.isoformat()}T00:00:00.000Z"
    try:
        with closing(usage_db.read_only(home)) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] < 2 or usage_db.began_at(db) > first:
                return None
            spent = db.execute("SELECT sum(m.estimated_usd) FROM call_routes r JOIN call_models m ON m.call_id = r.call_id "
                               "WHERE r.account = ? AND r.at >= ?", (account, first)).fetchone()[0]
            return Fraction(str(spent or 0))
    except (sqlite3.Error, OSError, TypeError):
        return None


def _credit(home: Path, account: str, renewal_day: int, now: datetime) -> Amount:
    """What is left of one key's monthly limit, from self-learn's own books,
    which are only read. With a renewal day, spending counts from that day where
    the usage database knows all of it; the month's limit holds besides."""
    limit, today = f"{account}/{share.CREDIT}", now.astimezone(timezone.utc).date()
    try:
        row = money._row(money._read(money._path(home, account)), money._month(now))
        cap = Fraction(str(money._cap(home, account)))
        left = cap - Fraction(str(money._counted(row)))
        day = 1
        if renewal_day > 1:
            spent = _since(home, account, share.period_start(today, renewal_day))
            if spent is not None:
                day = renewal_day
                left = min(left, cap - spent - sum((Fraction(str(v)) for v in row["open"].values()), Fraction(0)))
    except money._UNREADABLE:
        return Amount(limit, reason="no-record")
    renews = share.next_renewal(today, day)
    return Amount(limit, left=max(Fraction(0), left), renews=datetime(renews.year, renews.month, renews.day, tzinfo=timezone.utc),
                  observed=now, blocked=bool(row.get("provider_limit")))


def _keep(db: sqlite3.Connection, reading: int, amounts: Iterable[Amount]) -> None:
    text = lambda value: None if value is None else str(value)  # noqa: E731
    when = lambda value: None if value is None else _stamp(value)  # noqa: E731
    db.executemany("INSERT OR IGNORE INTO amounts VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   [(reading, a.limit, text(a.used), text(a.left), when(a.renews), when(a.observed), int(a.blocked), a.reason)
                    for a in amounts])


def _look(home: Path, db: sqlite3.Connection, work_date: str, rules: Mapping[str, Any], phase: str, now: datetime) -> int | None:
    """Ask for a reading. What self-learn's own books say is saved at once;
    returns the reading's id when the owner's program is to be run for the rest."""
    db.execute("UPDATE readings SET status = 'missing', reason = 'never-came-back' WHERE status = 'asked' AND asked_at < ?",
               (_stamp(now - timedelta(seconds=allowances.HELPER_SECS + 2 * _PATIENT_SECS)),))
    command = settings.resolve_setting(home, settings.by_name("accounts.share_reader"))[0]
    reading = db.execute("INSERT INTO readings (work_date, phase, asked_at, done_at, status, reason) VALUES (?, ?, ?, ?, ?, ?)",
                         (work_date, phase, _stamp(now), *((None, "asked", None) if command else
                                                           (_stamp(now), "missing", "no-program")))).lastrowid
    assert reading is not None
    _keep(db, reading, [_credit(home, account, rules[f"{'anthropic' if account == money.CLAUDE else account}_renewal_day"], now)
                        for account in money.LIMITS])
    return reading if command else None


def _old(db: sqlite3.Connection, work_date: str, rules: Mapping[str, Any], now: datetime) -> bool:
    last = db.execute("SELECT max(asked_at) FROM readings WHERE work_date = ?", (work_date,)).fetchone()[0]
    return last is None or last < _stamp(now - timedelta(seconds=rules["refresh_secs"]))


def _launch(home: Path, reading: int | None) -> None:
    """Run the owner's program in a process that nobody waits for."""
    if reading is None:
        return
    try:
        procs.spawn_detached([sys.executable, "-P", "-m", "self_learn.accounts.observe", "read", str(home), str(reading)],
                             env=keys.child(dict(os.environ), embed=False))
    except Exception:
        with _record(home) as db:
            db.execute("UPDATE readings SET status = 'missing', reason = 'could-not-start', done_at = ? WHERE id = ?",
                       (_stamp(_now()), reading))


def _read(home: Path, reading: int) -> None:
    """In that process: one run of the program, and its answer into the record."""
    command = settings.resolve_setting(home, settings.by_name("accounts.share_reader"))[0]
    amounts: tuple[Amount, ...] = ()
    reason: str | None = None
    try:
        done = procs.run_bounded([str(command), "--fresh"], timeout=allowances.HELPER_SECS, binary=True,
                                 max_output_bytes=allowances.HELPER_BYTES, cwd=str(_path(home).parent),
                                 env={k: v for k, v in os.environ.items() if k.upper() in _HELPER_ENV})
        amounts = allowances.read(done.stdout, _now())  # its exit code is 1 when one service of several failed
    except procs.BoundedTimeout:
        reason = "time-limit"
    except procs.OutputLimitExceeded:
        reason = "too-much-output"
    except OSError:
        reason = "could-not-start"
    except ValueError as exc:
        reason = str(exc) if str(exc) in ("not-json", "unknown-shape") else "unknown-shape"
    with _record(home, wait=_PATIENT_SECS) as db:
        if db.execute("UPDATE readings SET status = ?, reason = ?, done_at = ? WHERE id = ? AND status = 'asked'",
                      ("missing" if reason else "read", reason, _stamp(_now()), reading)).rowcount:
            _keep(db, reading, amounts)


# ------------------------------------------------------------------ the night


def _begin(home: Path, work_date: str, *, inside: bool) -> None:
    now = _now()
    with _record(home, work_date) as db:
        row = db.execute("SELECT settings FROM nights WHERE work_date = ?", (work_date,)).fetchone()
        rules = json.loads(row["settings"]) if row else _settings(home)
        if row is None:
            db.execute("INSERT INTO nights (work_date, began_at, settings) VALUES (?, ?, ?)",
                       (work_date, _stamp(now), json.dumps(rules)))
            db.execute("DELETE FROM nights WHERE work_date NOT IN (SELECT work_date FROM nights ORDER BY work_date DESC LIMIT ?)",
                       (allowances.HISTORY_NIGHTS,))
        elif not inside:
            db.execute("UPDATE nights SET ended_at = NULL WHERE work_date = ?", (work_date,))
        ask = (_look(home, db, work_date, rules, "refresh" if inside else "start", now)
               if _old(db, work_date, rules, now) else None)
    _launch(home, ask)


def _end(home: Path, work_date: str) -> None:
    now = _now()
    with _record(home, work_date) as db:
        rules = json.loads(db.execute("SELECT settings FROM nights WHERE work_date = ?", (work_date,)).fetchone()["settings"])
        db.execute("UPDATE nights SET ended_at = ? WHERE work_date = ?", (_stamp(now), work_date))
        ask = _look(home, db, work_date, rules, "end", now)
    _launch(home, ask)


@contextmanager
def night(home: Path | str, work_date: str) -> Iterator[None]:
    """A pass of scheduled jobs that belongs to the night of *work_date*. Inside
    another one it only sees to it that the last look is not old. Nothing that
    goes wrong here reaches the jobs, and what they raise passes through."""
    global _open
    mine = False
    try:
        place = Path(home)
        with _guard:
            outer = _open
        if outer is not None:
            if _watching(outer.home):
                _begin(outer.home, outer.work_date, inside=True)
        elif _watching(place):
            _begin(place, work_date, inside=False)
            with _guard:
                _open, mine = _Night(place, work_date), True
    except Exception:  # noqa: BLE001 -- watching never fails a job
        _gone()
    try:
        yield
    finally:
        if mine:
            with _guard:
                _open = None
            try:
                _end(Path(home), work_date)
            except Exception:  # noqa: BLE001
                _gone()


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
    return share.Offer(route.route, pool, tuple(limits), None if route.usd is None else Fraction(str(route.usd)), route.model)


def _amount(row: sqlite3.Row) -> Amount:
    fraction = lambda value: None if value is None else Fraction(value)  # noqa: E731
    when = lambda value: None if value is None else datetime.fromisoformat(value)  # noqa: E731
    return Amount(row["limit_name"], fraction(row["used"]), fraction(row["left_usd"]), when(row["renews_at"]),
                  when(row["observed_at"]), bool(row["blocked"]), row["reason"])


def _budget(limit: str, rows: list[tuple[str, Amount]], rules: Mapping[str, Any], now: datetime) -> share.Budget:
    """Tonight's budget of one limit, from what has been read by now."""
    pool, kind = limit.split("/")
    good = [(phase, a) for phase, a in rows if a.reason is None]
    number = lambda name: Fraction(str(rules[name]))  # noqa: E731
    if kind in ("week", "fable"):  # a night's part is counted from the night's own first reading
        while good and good[0][0] != "start":
            good.pop(0)
    if not good:
        return share.Budget(closed=next((a.reason for _p, a in reversed(rows) if a.reason), "no-reading"))
    amounts = [a for _p, a in good]
    last = amounts[-1].observed
    if last is None or now - last > max(allowances.MAX_AGE, 2 * timedelta(seconds=rules["refresh_secs"])):
        return share.Budget(closed="stale")
    if kind != share.CREDIT:
        name = "fable" if kind == "fable" else pool
        return share.window([a.as_used() for a in amounts],
                            share=None if kind == "short" else number(f"{name}_points"),
                            floor=allowances.SHORT_FLOOR_POINTS if kind == "short" else number(f"{name}_floor"),
                            tolerance=allowances.TOLERANCE_POINTS, same_within=allowances.SAME_RENEWAL)
    first = amounts[0]
    assert first.left is not None and first.observed is not None
    if pool == "openrouter":
        tonight = number("openrouter_nightly_usd")
    else:
        name = "anthropic" if pool == money.CLAUDE else pool
        if rules[f"{name}_pace"] == "fixed":
            tonight = number(f"{name}_nightly_usd")
        else:
            assert first.renews is not None
            tonight = first.left / share.nights_left(first.observed.date(), first.renews.date())
    return share.credit([a.as_left() for a in amounts], tonight)


def _rates() -> share.Rates:
    return share.Rates(dict.fromkeys(allowances.SUBSCRIPTIONS, allowances.POINTS_PER_REQUEST))


def _name(value: Fraction | None) -> str | None:
    return None if value is None else str(value)


def _written(ask: share.Ask, dealt: Mapping[str, Fraction], rates: share.Rates) -> str:
    """Everything the arithmetic used. :func:`_ask` is the way back."""
    return json.dumps({
        "algorithm": share.ALGORITHM, "identity": ask.identity, "requests": ask.requests,
        "offers": [dict(route=o.route, pool=o.pool, limits=o.limits, usd=_name(o.usd), model=o.model) for o in ask.offers],
        "budgets": {limit: dict(tonight=_name(b.tonight), risen=_name(b.risen), closed=b.closed, opened=_name(b.opened), latest=_name(b.latest)) for limit, b in ask.budgets.items()},
        "dealt_before": {limit: str(n) for limit, n in dealt.items()},
        "points_per_request": {pool: str(n) for pool, n in rates.points.items()},
    })


def _ask(written: str) -> share.Ask:
    data = json.loads(written)
    number = lambda value: None if value is None else Fraction(value)  # noqa: E731
    return share.Ask(
        tuple(data["identity"]), data["requests"],
        tuple(share.Offer(o["route"], o["pool"], tuple(o["limits"]), number(o["usd"]), o["model"]) for o in data["offers"]),
        {limit: share.Budget(Fraction(b["tonight"]), Fraction(b["risen"]), b["closed"], number(b["opened"]), number(b["latest"])) for limit, b in data["budgets"].items()})


def _which(db: sqlite3.Connection, where: tuple[str, str, str], request: str, group: str | None, size: int) -> tuple[str, bool]:
    """The block a request belongs to, and whether it was found by counting."""
    here = db.execute("SELECT block FROM requests WHERE request = ? AND work_date = ? ORDER BY part LIMIT 1",
                      (request, where[0])).fetchone()
    if here:
        return here["block"], False
    if where[2] in _WHOLE_NIGHT:
        return "night", False
    if group is not None:
        return "group-" + hashlib.sha256(group.encode("utf-8", "surrogatepass")).hexdigest()[:16], False
    before = db.execute("SELECT count(*) FROM requests WHERE work_date = ? AND job = ? AND step = ? AND counted = 1", where)
    return str(before.fetchone()[0] // size), True


def _deal(db: sqlite3.Connection, work_date: str, rules: Mapping[str, Any], now: datetime, *, job: str, step: str, request: str,
          part: int, requests: int, group: str | None, offered: list[Route], answered: str | None) -> None:
    where = (work_date, job, step)
    name, counted = _which(db, where, request, group, rules["block_requests"])
    seen: dict[str, list[tuple[str, Amount]]] = {}
    for row in db.execute("SELECT r.phase, a.* FROM amounts a JOIN readings r ON r.id = a.reading WHERE r.work_date = ? "
                          "ORDER BY r.id", (work_date,)):
        seen.setdefault(row["limit_name"], []).append((row["phase"], _amount(row)))
    offers = tuple(_offer(route, frozenset(seen)) for route in offered)
    wanted = {limit for offer in offers for limit in offer.limits}
    ask = share.Ask((_SEED, _SCOPE, work_date, _PROJECT, job, step, name), requests, offers,
                    {limit: _budget(limit, seen.get(limit, []), rules, now) for limit in sorted(wanted)})
    dealt: dict[str, Fraction] = {}
    pinned = None
    for row in db.execute("SELECT job, step, block, chosen, reason, deal FROM requests WHERE work_date = ? ORDER BY id", (work_date,)):
        for limit, need in json.loads(row["deal"])["takes"].items():
            dealt[limit] = dealt.get(limit, Fraction(0)) + Fraction(need)
        if pinned is None and (row["job"], row["step"], row["block"]) == (job, step, name):
            pinned = share.Deal(row["chosen"], row["reason"])
    rates = _rates()
    deal = share.place(ask, dealt, rates, pinned=pinned)
    db.execute(
        "INSERT INTO requests (work_date, job, step, block, counted, request, part, at, reading, inputs, chosen, reason, deal, "
        "uncalibrated, answered, answered_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, (SELECT max(id) FROM readings WHERE work_date = ?), "
        "?, ?, ?, ?, ?, ?, ?)",
        (*where, name, int(counted), request, part, _stamp(now), work_date, _written(ask, dealt, rates), deal.chosen, deal.reason,
         json.dumps({"weights": [[route, pool, str(weight)] for route, pool, weight in deal.weights], "refused": dict(deal.refused),
                     "takes": {limit: str(need) for limit, need in deal.takes.items()}, "digest": deal.digest}),
         int(any(offer.pool in allowances.SUBSCRIPTIONS for offer in offers)), answered, _stamp(now) if answered else None))


def block(home: Path | str, *, job: str, step: str, request: str, routes: Callable[[], Iterable[Route]] | None = None,
          part: int = 1, requests: int = 1, group: str | None = None, answered: str | None = None) -> None:
    """Write down where this work would have gone, and where it went. See the
    top of this module."""
    try:
        with _guard:
            here = _open
        if here is None or not context.same_ledger(here.home, Path(home)) or not _watching(here.home):
            return
        offered = None if routes is None else list(routes())
        now, ask = _now(), None
        with _record(here.home, here.work_date) as db:
            known = db.execute("SELECT 1 FROM requests WHERE request = ? AND part = ?", (request, part)).fetchone()
            if not known:
                if offered is None:
                    raise LookupError("an answer to a request nobody mentioned")
                rules = json.loads(db.execute("SELECT settings FROM nights WHERE work_date = ?",
                                              (here.work_date,)).fetchone()["settings"])
                if _old(db, here.work_date, rules, now):
                    ask = _look(here.home, db, here.work_date, rules, "refresh", now)
                _deal(db, here.work_date, rules, now, job=job, step=step, request=request, part=part, requests=requests,
                      group=group, offered=offered, answered=answered)
            elif answered:
                db.execute("UPDATE requests SET answered = ?, answered_at = ? WHERE request = ? AND part = ?",
                           (answered, _stamp(now), request, part))
        _launch(here.home, ask)
    except Exception:  # noqa: BLE001 -- watching never fails a call
        _gone()


# ------------------------------------------------------------- a night again


def again(home: Path, points: Mapping[str, Fraction], cost: Mapping[str, Fraction], *, since: str = "", until: str = "9999") -> list[dict]:
    """The recorded nights dealt again. Only reads the record."""
    old = _rates()
    rates = share.Rates({**old.points, **points}, cost)
    nights = []
    with closing(sqlite3.connect(f"{_path(home).absolute().as_uri()}?mode=ro", uri=True, timeout=_PATIENT_SECS)) as db:
        db.row_factory = sqlite3.Row
        for night_ in db.execute("SELECT * FROM nights WHERE work_date BETWEEN ? AND ? ORDER BY work_date", (since, until)).fetchall():
            rows = db.execute("SELECT * FROM requests WHERE work_date = ? ORDER BY id", (night_["work_date"],)).fetchall()
            deals = share.again([_ask(row["inputs"]) for row in rows], rates)
            count = lambda names: dict(sorted(Counter(names).items()))  # noqa: E731
            nights.append({
                "night": night_["work_date"], "ended": night_["ended_at"] is not None, "requests": len(rows), "lost": night_["lost"],
                "answered": count(row["answered"] or "unknown" for row in rows),
                "recorded": count(row["chosen"] or row["reason"] for row in rows),
                "again": count(deal.chosen or deal.reason or "wait" for deal in deals),
                "left_out": {route: count(reasons) for route, reasons in _reasons(deals).items()},
                "readings": count(row["reason"] or row["status"] for row in db.execute(
                    "SELECT status, reason FROM readings WHERE work_date = ?", (night_["work_date"],))),
            })
    return nights


def _reasons(deals: Iterable[share.Deal]) -> dict[str, list[str]]:
    reasons: dict[str, list[str]] = {}
    for deal in deals:
        for route, why in deal.refused.items():
            reasons.setdefault(route, []).append(why)
    return reasons


def _rate(text: str) -> tuple[str, Fraction]:
    pool, _, number = text.partition("=")
    try:
        value = Fraction(number)
    except (ValueError, ZeroDivisionError):
        value = Fraction(0)
    if not pool or value <= 0:
        raise argparse.ArgumentTypeError("use pool=number, with a number above zero")
    return pool, value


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
    more.add_argument("--cost", type=_rate, action="append", default=[], metavar="openai=0.3",
                      help="part of the highest possible cost that a credit really pays")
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
    print(json.dumps(again(home, dict(args.points), dict(args.cost), since=args.since, until=args.until), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
