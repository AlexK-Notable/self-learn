"""Presentation of a committed answer use on this host, shared by local tabs."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from . import attention, report_impacts
from .primitives import fsops, locks

LEASE_SECONDS = 30


def _state(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def pending(home: Path) -> list[str]:
    rows = report_impacts.history(home)
    state = _state(attention.seen_path(home).with_name("answer-delivery.json")) if rows else {}
    return [row["delivery_key"] for row in rows if row["first_use"]
            and not state.get(row["delivery_key"], {}).get("seen")]


def deliver(home: Path, operation: str, key: str, client: str) -> dict:
    if (not re.fullmatch(r"[a-f0-9]{24}", key) or not re.fullmatch(r"[a-f0-9-]{32,36}", client)
            or operation not in ("claim", "ack")):
        raise ValueError("Invalid notice or client.")
    notice = next((r for r in report_impacts.history(home) if r["delivery_key"] == key and r["first_use"]), None)
    if notice is None:
        return {"state": "unknown"}
    path = attention.seen_path(home).with_name("answer-delivery.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_suffix(".lock")
    with locks.open_lock(lock, purpose="private") as handle, locks.acquire(handle.fileno(), path=lock, wait=5):
        state = _state(path)
        row = state.get(key, {})
        now = time.time()
        if row.get("seen"):
            return {"state": "seen"}
        if operation == "ack":
            if row.get("client") != client or row.get("until", 0) <= now:
                return {"state": "expired"}
            state[key] = {"seen": True}
            result = {"state": "seen"}
        elif row.get("client") != client and row.get("until", 0) > now:
            return {"state": "busy", "retry_seconds": max(1, int(row["until"] - now) + 1)}
        else:
            state[key] = {"client": client, "until": now + LEASE_SECONDS}
            result = {"state": "claimed", "notice": notice, "lease_seconds": LEASE_SECONDS}
        fsops.atomic_write(path, json.dumps(state) + "\n", fsync=True)
        return result
