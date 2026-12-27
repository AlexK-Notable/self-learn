"""Temporary account or model holds. A lost hold never removes a booking."""

from __future__ import annotations

import json
import math
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from . import prices
from ..primitives import fsops, locks, names


@dataclass(frozen=True)
class Rest:
    account: str
    reason: str
    until: float
    model: str | None = None


def _path(home: Path | str) -> Path:
    return names.home_cache_for(names.cache_root(), Path(home)) / "accounts" / "rests.json"


def _read(path: Path) -> list[Rest]:
    try:
        rows = [Rest(**r) for r in json.loads(path.read_bytes())]
        return [r for r in rows if math.isfinite(r.until) and isinstance(r.reason, str)]
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        return []


def active(home: Path | str, account: str, model: str, now: float) -> Rest | None:
    return max(
        (r for r in _read(_path(home)) if r.account == account and r.until > now
         and (r.model in (None, model) or (r.reason == 'out-of-usage' and r.model == prices._family(model))
              or (r.reason == 'no-model' and r.model == prices._full_name(model)))),
        key=lambda r: r.until,
        default=None,
    )


def _change(path: Path, add: Rest | None, account: str | None, refused_keys: bool, deadline: float | None = None,
            *, tested: Rest | None = None, login: bool = False) -> None:
    lock = path.with_suffix(".lock")
    try:
        if add is None and not path.exists():
            return
        fsops.ensure_private_parent(path.parent)
        wait = 5 if deadline is None else max(0., min(5., deadline - time.monotonic()))
        with locks.open_lock(lock, purpose="private") as fh, locks.acquire(fh.fileno(), path=lock, wait=wait):
            rows = _read(path)
            if add:

                def same(r: Rest) -> bool:
                    return (r.account, r.model, r.reason) == (add.account, add.model, add.reason)

                longest = max([add, *filter(same, rows)], key=lambda r: r.until)
                rows = [r for r in rows if not same(r)] + [longest]
            else:
                rows = [r for r in rows if r.account != account and r != tested
                        and not (refused_keys and r.reason == "refused-key")
                        and not (login and r.account == "plan" and r.reason == "no-login")]
            fsops.private_write(path, json.dumps([asdict(r) for r in rows]))
    except OSError:
        pass


def leave(home: Path | str, account: str, reason: str, until: float, *, model: str | None = None,
          deadline: float | None = None) -> None:
    _change(_path(home), Rest(account, reason, until, model), None, False, deadline)


def recovered(home: Path | str, *, tested: Rest | None = None, login: bool = False,
              deadline: float | None = None) -> None:
    """Do not erase a new or unrelated hold written during the probe."""
    _change(_path(home), None, None, False, deadline, tested=tested, login=login)


def clear(home: Path | str, *, account: str | None = None, refused_keys: bool = False) -> None:
    _change(_path(home), None, account, refused_keys)
