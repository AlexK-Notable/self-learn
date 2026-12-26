"""Where a run stood against a limit on model use (S-NEXT-usage).

:func:`limit` is called at each place a job compares a count with one of the
settings that bound its model work. It only takes note: nothing here decides
whether work goes on, waits for a file or raises. The rows are saved with the
next call of the run, or with its end.
"""

from __future__ import annotations

import hashlib
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import shape
from .context import Run, current, same_ledger

__all__ = ["AT_ONCE_ENV", "brought", "held", "limit", "row", "this_month"]

When = datetime | float | None
#: Set by the web pages for a command they start: how many answers of theirs
#: are being written, this one included (``ask.at_once``).
AT_ONCE_ENV = "SELF_LEARN_USAGE_AT_ONCE"


def _at(when: datetime | float) -> datetime:
    return when if isinstance(when, datetime) else datetime.fromtimestamp(when, timezone.utc)


def this_month(now: datetime) -> dict[str, Any]:
    """The calendar month of *now*, as the limits on real money count it."""
    start = now.astimezone(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return {"since": start, "until": (start + timedelta(days=32)).replace(day=1)}


def row(run: Run, name: str, before: float | None = None, after: float | None = None, *, left: int | None = None,
        left_as: str = "waits", reached: bool | None = None, value: float | None = None, item: object = None,
        step: str | None = None, call_id: str | None = None, since: When = None, until: When = None, of: str | None = None,
        home: Path | str | None = None) -> dict[str, Any]:
    from .. import settings  # late, as `db` is: both need modules that import this one
    from . import db

    known = shape.LIMITS[name]
    held, source = settings.resolve_setting(home or run.home or Path(), settings.by_name(name))
    whence = {"config": "config", "env": "env", "override": "override"}.get(source.partition(":")[0], "default")
    if value is not None and value != held:
        held, whence = value, "fixed"
    if not isinstance(held, (int, float)):
        held = None  # `auto`, or none is set
    after = before if after is None else after
    if item is not None and not shape.RULES["limit_checks"]["item_id"](item):
        item = hashlib.md5(str(item).encode()).hexdigest()
    at = datetime.now(timezone.utc)
    start, end = (None, None) if since is None else (_at(since), at if until is None else _at(until))
    whole = start is not None and end is not None and start < end
    return {
        "id": hashlib.md5(f"{run.id} {name} {step} {item} {call_id}".encode()).hexdigest(),
        "run_id": run.id, "limit_name": name, "step": step, "call_id": call_id, "item_id": item, "at": db.stamp(at),
        "period_start": db.stamp(start) if whole else None, "period_end": db.stamp(end) if whole else None,
        "value": held, "value_from": whence, "used_before": before, "used_after": after,
        "filled": held is not None and after is not None and after >= held,
        "reached": bool(left) if reached is None else reached,
        "left_undone": left, "left_unit": (of or known.left) if left is not None else None, "left_as": left_as if left else None,
    }


def brought(run: Run) -> None:
    """Take over what the web pages counted before they started this command."""
    try:
        said = os.environ.pop(AT_ONCE_ENV, "")
        if said.isdecimal() and 0 < int(said) < 1000:
            run.checks.append(row(run, "ask.at_once", int(said) - 1, int(said)))
    except Exception:  # noqa: BLE001 -- see the module
        pass


def held(job: str, home: Path | str, key: object, name: str, before: float, *, started_by: str,
         work_date: str | None = None, **more: Any) -> None:
    """Save the run of *job* that the limit *name* kept from starting: one for
    each *key*, however often it is said."""
    try:
        from . import record

        run = Run(job, started_by, id=hashlib.md5(f"{job} {name} {key}".encode()).hexdigest(), home=Path(home), status="held")
        run.work_date, run.ended_at = work_date or run.work_date, run.started_at
        run.checks.append(row(run, name, before, reached=True, **more))
        record.run_row(run)
    except Exception as exc:  # noqa: BLE001 -- see the module
        from . import db

        db._say(f"a run that did not start could not be recorded ({type(exc).__name__})")  # noqa: SLF001


def limit(name: str, before: float | None = None, after: float | None = None, *, home: Path | str | None = None, **more: Any) -> None:
    """The setting *name* was compared with a count of *before*, which this
    part of the run brings to *after*. What more can be said:

    - ``left``: how much was not done because of it, ``of`` what kind where
      it is not the usual one, and ``left_as`` whether that ``waits``, is
      ``dropped`` or was ``shortened``; ``reached`` where how much is not known;
    - ``value``: the limit that held, where it was not the setting's own;
    - ``item``: the one lesson, finding or stretch it is a limit on, and
      ``step`` the work, for a limit that more than one kind of work has;
    - ``since`` and ``until``: the time the count belongs to, up to now.

    Asking again about the same thing in the same run changes its row: the
    highest count stays, and so does that it was reached. Outside a run there
    is nothing to note it for."""
    try:
        here = current()
        if here is not None and same_ledger(here.home, None if home is None else Path(home)):
            here.checks.append(row(here, name, before, after, home=home, **more))
    except Exception as exc:  # noqa: BLE001 -- see the module
        from . import db

        db._say(f"a limit could not be recorded ({type(exc).__name__})")  # noqa: SLF001
