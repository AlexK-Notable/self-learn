"""Private comparisons. Only a trial reads the contents of a kept exchange."""

from __future__ import annotations

import json
import math
import time
import uuid
from pathlib import Path
from typing import Any

from .. import session_copies
from ..primitives import fsops, locks
from ..scan import scan
from ..usage.context import ONE_TURN
from . import keys, money, prices

DAYS = 30 * 86400
KEEP = 30


def _dir(home: Path, *parts: str) -> Path:
    folder = money._host_cache(home)
    for part in ("accounts", *parts):
        folder /= part
        if folder.is_symlink():
            raise OSError("Linked exchange directory")
    return folder


def _recent(folder: Path, now: float, *, trim: bool = False) -> list[Path]:
    """Retention needs only names and times, never the conversation."""
    if not folder.is_dir():
        return []
    keep = []
    for file in sorted(folder.glob("*.json"), reverse=True):
        try:
            if file.is_symlink() or not file.is_file():
                continue
            if file.stat().st_mtime <= now - DAYS or (trim and len(keep) >= KEEP):
                file.unlink(missing_ok=True)
            else:
                keep.append(file)
        except OSError:
            continue
    return keep


def prune(home: Path, *, now: float | None = None) -> None:
    at = time.time() if now is None else now
    for parts in [("trials",), *(("samples", step) for step in ONE_TURN)]:
        try:
            _recent(_dir(home, *parts), at, trim=len(parts) == 2)
        except OSError:
            continue


def keep(home: Path, req: Any, answer: str, wants_json: bool) -> None:
    """An unavailable cache must not turn an answer into another paid call."""
    if req.step not in ONE_TURN or not session_copies.enabled(home) or scan(answer):
        return
    try:
        data = dict(
            step=req.step,
            tier=prices.tier(req.model),
            options=dict(wants_json=wants_json, timeout=req.timeout),
            instructions=keys.clean(req.instructions),
            prompt=keys.clean(req.prompt),
            answer=keys.clean(answer),
        )
        folder = _dir(home, "samples", req.step)
        fsops.ensure_private_parent(folder)
        lock = folder / "keep.lock"
        with locks.open_lock(lock, purpose="private") as handle, locks.acquire(handle.fileno(), path=lock, wait=1):
            path = folder / f"{time.time_ns():020d}-{uuid.uuid4().hex}.json"
            fsops.private_write(path, json.dumps(data, ensure_ascii=False))
            _recent(folder, time.time(), trim=True)
    except (OSError, ValueError):
        pass


def _checked(item: Any, step: str) -> dict[str, Any]:
    if (
        not isinstance(item, dict)
        or item.get("step") != step
        or item.get("tier") not in ("small", "standard", "strong")
        or not isinstance(options := item.get("options"), dict)
        or type(options.get("wants_json")) is not bool
        or not isinstance(seconds := options.get("timeout"), (float, int))
        or isinstance(seconds, bool)
        or not (0 < seconds < math.inf)
    ):
        raise ValueError
    for name in ("instructions", "prompt", "answer"):
        value = item.get(name)
        if not isinstance(value, str) or scan(value) or keys.contains(value):
            raise ValueError
        value.encode()
    return dict(
        step=step,
        tier=item["tier"],
        options=dict(wants_json=options["wants_json"], timeout=seconds),
        instructions=item["instructions"],
        prompt=item["prompt"],
        answer=item["answer"],
    )


def select(home: Path, step: str, count: int, file: Path | None) -> list[dict[str, Any]]:
    """The only reader of sample bodies. Validate the entire batch before sending."""
    if step not in ONE_TURN or not 1 <= count <= KEEP:
        raise ValueError
    if file is None:
        paths = _recent(_dir(home, "samples", step), time.time(), trim=True)[:count]
        raw = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    else:
        value = json.loads(file.read_text(encoding="utf-8"))
        raw = value if isinstance(value, list) else [value]
    if not 1 <= len(raw) <= KEEP:
        raise ValueError
    return [_checked(item, step) for item in raw]


def save(home: Path, run: str, data: dict[str, Any]) -> Path:
    folder = _dir(home, "trials")
    fsops.ensure_private_parent(folder)
    path = folder / f"{run}.json"
    fsops.private_write(path, json.dumps(keys.cleaned(data), ensure_ascii=False, indent=2))
    return path
