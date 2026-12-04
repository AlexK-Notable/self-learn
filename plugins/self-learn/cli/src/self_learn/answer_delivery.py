"""Presentation of a committed answer use on this host, shared by local tabs.

The state lives in the cache (``answer-delivery.json``): per delivery key,
a tab's lease or ``seen``, and ``baseline``, the keys already in the
committed history when the file was started, which count as delivered. A
file that is missing or damaged cannot tell what was delivered, so nothing
old is announced (review B m1, 2026-12-04); the next publication of a use
starts the file again (:func:`ensure_baseline`), with every earlier use
counted as delivered, and a damaged file is set aside under a dated name,
never repaired by hand.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

from . import attention, report_impacts
from .primitives import fsops, locks

LEASE_SECONDS = 30
BASELINE = "baseline"


def _path(home: Path) -> Path:
    return attention.seen_path(home).with_name("answer-delivery.json")


def _state(path: Path) -> dict | None:
    """The state, or None when the file is missing or does not read as one."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def _delivered(state: dict, key: str) -> bool:
    base = state.get(BASELINE)
    row = state.get(key)
    return (isinstance(base, list) and key in base) or (isinstance(row, dict) and bool(row.get("seen")))


def _history(home: Path) -> list[dict] | None:
    try:
        return report_impacts.history(home)
    except (OSError, ValueError) as exc:
        print(f"self-learn: answer-use notices skipped: {exc}", file=sys.stderr)
        return None


def pending(home: Path) -> list[str]:
    """Delivery keys of first uses this host has not shown yet. Reads only."""
    rows = _history(home)
    if not rows:
        return []
    state = _state(_path(home))
    if state is None:
        return []  # cannot tell what was delivered: announce nothing old
    return [row["delivery_key"] for row in rows if row["first_use"] and not _delivered(state, row["delivery_key"])]


def _set_aside(path: Path) -> None:
    """Move a damaged state file aside under a dated name, kept for reading."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return
    stamp = time.strftime("%Y%m%d", time.gmtime())
    os.replace(path, path.with_name(f"{path.name}.damaged-{stamp}-{hashlib.sha256(raw).hexdigest()[:8]}"))


def _fresh(path: Path, keys: list[str]) -> dict:
    """Start the file again: a damaged one is set aside, every key in
    ``keys`` counts as delivered."""
    if path.exists():
        _set_aside(path)
    return {BASELINE: sorted(set(keys))}


def ensure_baseline(home: Path, delivered: list[str]) -> None:
    """After a publication of new uses: when this host's file is missing or
    damaged, start it with ``delivered`` (the uses published before this
    one) counted as delivered, so only the new uses are announced. A file
    that reads is left alone."""
    path = _path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_suffix(".lock")
    with locks.open_lock(lock, purpose="private") as handle, locks.acquire(handle.fileno(), path=lock, wait=5):
        if _state(path) is not None:
            return
        fsops.atomic_write(path, json.dumps(_fresh(path, delivered)) + "\n", fsync=True)


def deliver(home: Path, operation: str, key: str, client: str) -> dict:
    if (not re.fullmatch(r"[a-f0-9]{24}", key) or not re.fullmatch(r"[a-f0-9-]{32,36}", client)
            or operation not in ("claim", "ack")):
        raise ValueError("Invalid notice or client.")
    rows = _history(home) or []
    notice = next((r for r in rows if r["delivery_key"] == key and r["first_use"]), None)
    if notice is None:
        return {"state": "unknown"}
    path = _path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_suffix(".lock")
    with locks.open_lock(lock, purpose="private") as handle, locks.acquire(handle.fileno(), path=lock, wait=5):
        state = _state(path)
        if state is None:
            # Missing or damaged: nothing here can say this use was not
            # shown before, so it and every use now committed count as
            # delivered, and the file starts again from them.
            state = _fresh(path, [r["delivery_key"] for r in rows])
            fsops.atomic_write(path, json.dumps(state) + "\n", fsync=True)
            return {"state": "seen"}
        if _delivered(state, key):
            return {"state": "seen"}
        row = state.get(key)
        row = row if isinstance(row, dict) else {}
        now = time.time()
        until = row.get("until", 0)
        until = until if isinstance(until, (int, float)) else 0
        if operation == "ack":
            if row.get("client") != client or until <= now:
                return {"state": "expired"}
            state[key] = {"seen": True}
            result = {"state": "seen"}
        elif row.get("client") != client and until > now:
            return {"state": "busy", "retry_seconds": max(1, int(until - now) + 1)}
        else:
            state[key] = {"client": client, "until": now + LEASE_SECONDS}
            result = {"state": "claimed", "notice": notice, "lease_seconds": LEASE_SECONDS}
        fsops.atomic_write(path, json.dumps(state) + "\n", fsync=True)
        return result
