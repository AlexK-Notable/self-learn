"""Issue an approval against a completed trial. Only the private copy is used at call time."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import NamedTuple

from ..primitives import fsops
from ..usage import db
from ..usage.context import ONE_TURN
from . import destinations, keys, money


class Entry(NamedTuple):
    step: str
    tier: str
    account: str
    model: str
    run: str


def parse(value: object) -> list[Entry]:
    if value == "":
        return []
    if not isinstance(value, str):
        raise ValueError
    entries: list[Entry] = []
    seen = set()
    for item in value.split(","):
        match = re.fullmatch(
            r"([a-z.-]+):(small|standard|strong)=(openai|gemini|codex|agy|openrouter):([a-z0-9./~-]+)@([0-9a-f]{32})", item.strip()
        )
        if not match:
            raise ValueError
        entry = Entry(*match.groups())
        if entry.step not in ONE_TURN or entry[:3] in seen or not destinations.valid(entry.account, entry.model):
            raise ValueError
        entries.append(entry)
        seen.add(entry[:3])
    return entries


def valid(value: object) -> bool:
    try:
        parse(value)
        return True
    except ValueError:
        return False


def verify(home: Path, value: object, note: str | None) -> tuple[list[Entry], list[str]]:
    from ..settings import InvalidSettingValueError

    if value == "":
        return [], []
    if not note or not note.strip():
        raise InvalidSettingValueError("accounts.opened needs --note saying how you judged the answers.")
    entries = parse(value)
    lines = []
    for entry in entries:
        lines.append(evidence(home, entry))
    return entries, lines


def evidence(home: Path, entry: Entry) -> str:
    """The issuer and the doctor use exactly the same evidence."""
    from ..settings import InvalidSettingValueError
    from .trials import summary

    try:
        with closing(db.read_only(home)) as base:
            rows = base.execute(
                """
                SELECT r.request_id,r.result,r.reason,r.step,r.tier,r.account,r.model,
                       c.model_asked,c.ending,c.payer,c.step,c.request_id,t.ending
                FROM runs t JOIN call_routes r ON r.run_id=t.id
                LEFT JOIN calls c ON c.run_id=t.id AND c.id=r.call_id
                WHERE t.id=? AND t.job='trials' AND t.ended_at IS NOT NULL
                ORDER BY r.seq
            """,
                (entry.run,),
            ).fetchall()
    except sqlite3.Error:
        raise InvalidSettingValueError("Could not read the trial record. Check usage status.") from None
    last = {r[0]: r for r in rows}
    if not any(
        r[1] == "answered"
        and r[3:7] == entry[:4]
        and r[7:12] == (entry.model.partition("~")[0], "answered", entry.account, entry.step, r[0])
        for r in last.values()
    ):
        raise InvalidSettingValueError(
            f"Trial {entry.run} has no matching answer for {entry.step} at {entry.tier} on {entry.account}:{entry.model}."
        )
    failures = Counter(r[2] or "unknown" for r in last.values() if r[1] != "answered")
    stopped = " Trial cut short." if rows[0][-1] == "interrupted" else ""
    return f"Trial {entry.run}." + stopped + " " + summary(len(last) - sum(failures.values()), failures) + "."


def _path(home: Path) -> Path:
    return money._host_cache(home) / "accounts" / "approved.json"


def publish(home: Path, entries: list[Entry], *, note: str | None = None) -> None:
    from ..settings import InvalidSettingValueError

    path = _path(home)
    try:
        if entries:
            fsops.ensure_private_parent(path.parent)
            proof = dict(note=keys.clean(note or ""), entries=[entry._asdict() for entry in entries])
            fsops.private_write(path, json.dumps(proof))
        else:
            path.unlink(missing_ok=True)
    except OSError:
        raise InvalidSettingValueError(
            "Could not save the local approval. Check accounts.opened and set it again."
        ) from None


def opened(home: Path, value: object) -> list[Entry]:
    """Require the whole setting to agree, including every trial id."""
    entries = parse(value)
    if entries:
        path = _path(home)
        if path.is_symlink():
            raise ValueError
        proof = json.loads(path.read_bytes())
        if (
            not isinstance(proof, dict)
            or not isinstance(proof.get("note"), str)
            or not proof["note"].strip()
            or proof.get("entries") != [entry._asdict() for entry in entries]
        ):
            raise ValueError
    return entries
