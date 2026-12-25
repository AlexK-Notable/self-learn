"""UTC monthly embedding charges, independent of the rebuildable cache."""

import json
import re
from datetime import timezone

from .. import settings
from ..primitives import fsops, locks
from .store import cache_dir

_USD_PER_MILLION = 0.20


def _month(now):
    return now.astimezone(timezone.utc).strftime("%Y-%m")


def _read(path, *, first=False):
    marker = path.with_suffix(".lock")
    if path.is_symlink() or (marker.exists() and marker.stat().st_size):
        raise ValueError("Cannot verify the last embedding charge.")
    try:
        data = json.loads(path.read_bytes())
    except FileNotFoundError:
        if not first and marker.exists():
            raise ValueError("The embedding spend record is missing.") from None
        return {}
    if not isinstance(data, dict) or not data or any(
        not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", key) or type(n) is not int or not 0 <= n < 2**63
        for key, n in data.items()
    ):
        raise ValueError("Cannot read the embedding spend record.")
    return data


def record(home, tokens, now):
    """Serialize updates. An interrupted charge must stop further spending."""
    if type(tokens) is not int or tokens < 0:
        raise ValueError("Token counts must be nonnegative integers.")
    path = cache_dir(home) / "embedding-spend.json"
    fsops.ensure_private_parent(path.parent)
    lock = path.with_suffix(".lock")
    first = not lock.exists()
    with locks.open_lock(lock, purpose="private") as fh, locks.acquire(fh.fileno(), path=lock, wait=5):
        data = _read(path, first=first)
        month = _month(now)
        data[month] = data.get(month, 0) + tokens
        # Never mistake yesterday's valid total for a successful update.
        fh.write(b"pending")
        fsops.flush_file(fh.fileno())
        fsops.private_write(path, json.dumps(data))
        fh.truncate(0)
        fsops.flush_file(fh.fileno())


def status(home, now) -> dict:
    month = _month(now)
    cap = settings.resolve_float(home, "occasions.embed_monthly_usd")
    why = None
    try:
        tokens = _read(cache_dir(home) / "embedding-spend.json").get(month, 0)
        usd = tokens * _USD_PER_MILLION / 1_000_000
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
