"""A bounded page of a stable projection, also usable in a fresh CLI process."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .report import ledger_head


def page(home: Path, rows: list, selection: dict, cursor: str | None, limit: int) -> tuple[list, str | None, bool]:
    stamp = hashlib.sha256(json.dumps([str(home.resolve()), ledger_head(home), selection, rows], sort_keys=True,
                                      separators=(",", ":")).encode()).hexdigest()[:24]
    restart = False
    offset = 0
    if cursor is not None:
        match = re.fullmatch(r"([0-9a-f]{24}):([0-9]{1,10})", cursor)
        if match is None:
            raise ValueError("invalid page cursor")
        restart = match[1] != stamp or int(match[2]) > len(rows)
        if not restart:
            offset = int(match[2])
    end = offset + limit
    return rows[offset:end], f"{stamp}:{end}" if end < len(rows) else None, restart
