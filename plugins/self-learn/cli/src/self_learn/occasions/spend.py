"""UTC monthly embedding charges, independent of the rebuildable cache."""

import json
import re
from datetime import timezone

from .. import settings, usage
from ..primitives import fsops, locks
from .store import cache_dir

_USD_PER_MILLION = 0.20
#: The day that price was read.
PRICE_OF = "2026-12-24"
#: What the lock file holds once a charge is finished. An empty one was only
#: just made: no charge has been recorded yet, so no record is missing.
_DONE = b"1"


def _month(now):
    return now.astimezone(timezone.utc).strftime("%Y-%m")


def _decode(raw):
    data = json.loads(raw)
    if not isinstance(data, dict) or not data or any(
        not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", key) or type(n) is not int or not 0 <= n < 2**63
        for key, n in data.items()
    ):
        raise ValueError("Cannot read the embedding spend record.")
    return data


def _finish(path, fh, data):
    fsops.private_write(path, json.dumps(data))
    fh.seek(0)
    fh.truncate(0)
    fh.write(_DONE)
    fsops.flush_file(fh.fileno())


def _read(path, fh=None):
    if path.is_symlink():
        raise ValueError("Cannot verify the last embedding charge.")
    pending = fh.read() if fh else b""
    first = not pending
    if pending == _DONE:
        pending = b""
    try:
        data = _decode(path.read_bytes())
    except FileNotFoundError:
        if not first and not pending:
            raise ValueError("The embedding spend record is missing.") from None
        data = {}
    if pending:
        # Replay the target totals, never a delta. A crash after replace
        # leaves exactly the same charge as a crash before it.
        target = _decode(pending)
        if any(target.get(key, -1) < total for key, total in data.items()):
            raise ValueError("Cannot verify the last embedding charge.")
        _finish(path, fh, target)
        return target
    return data


def record(home, tokens, now, *, replacing=0):
    """Serialize updates, completing an interrupted charge first."""
    if any(type(n) is not int or n < 0 for n in (tokens, replacing)):
        raise ValueError("Token counts must be nonnegative integers.")
    path = cache_dir(home) / "embedding-spend.json"
    fsops.ensure_private_parent(path.parent)
    lock = path.with_suffix(".lock")
    with locks.open_lock(lock, purpose="private") as fh, locks.acquire(fh.fileno(), path=lock, wait=5):
        data = _read(path, fh)
        month = _month(now)
        if replacing > data.get(month, 0):
            raise ValueError("No such embedding charge.")
        data[month] = data.get(month, 0) + tokens - replacing
        if tokens < replacing:
            # A refund is safe on either side of the atomic replace. A crash
            # before it leaves the full estimate on the books.
            _finish(path, fh, data)
            return
        # Never mistake yesterday's valid total for a successful update.
        raw = json.dumps(data).encode()
        fh.seek(0)
        if fh.write(raw) != len(raw):
            raise OSError("Could not record the pending embedding charge.")
        fsops.flush_file(fh.fileno())
        _finish(path, fh, data)


def status(home, now) -> dict:
    month = _month(now)
    cap = settings.resolve_float(home, "occasions.embed_monthly_usd")
    why = None
    try:
        path = cache_dir(home) / "embedding-spend.json"
        lock = path.with_suffix(".lock")
        if lock.exists():
            with locks.open_lock(lock, purpose="private") as fh, locks.acquire(fh.fileno(), path=lock, wait=5):
                data = _read(path, fh)
        else:
            data = _read(path)
        tokens = data.get(month, 0)
        usd = tokens * _USD_PER_MILLION / 1_000_000
        usage.limit("occasions.embed_monthly_usd", usd, reached=usd >= cap, home=home, **usage.this_month(now))
        if cap == 0:
            why = "Search embeddings are switched off."
        elif usd >= cap:
            why = "Search embeddings have reached this month's limit."
    except (ValueError, OSError, RecursionError):
        usd = None
        why = "Cannot read this month's embedding spend."
    return dict(month=month, usd=usd, cap=cap, stopped=why is not None, why=why)


def remaining(home, now) -> float:
    row = status(home, now)
    return 0.0 if row["stopped"] else row["cap"] - row["usd"]
