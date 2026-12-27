"""What self-learn puts in front of the user: the inbox's items (attention
round, design r2 §1, §3.1, §3.5; contracts §4.1, §4.2, §4.4).

Every way self-learn reaches the user is one **item** in one of three
classes: NEEDS YOU (only the user can supply it: a login, sudo, money, a
change to their system, another repo's history, a conflict between two of
their statements, self-learn broken past its own repair -- the user's
answer 2, closed), DECIDED FOR YOU (self-learn acted; look when you like,
undo where an undo exists), or SILENT (machinery, never shown). An
**approved** item is a needs-you change the user approved that is not done
yet.

Code classifies every fixed event kind from one table, :data:`KINDS`. The
overseer classifies its own asks (``needs``/``because``, §3.8); this module
only reads them. ``attention.class.<kind-key>`` (tier A, set by a "didn't
need me" click, answer 7) moves a code kind to another class.

:func:`read` builds the ``self-learn attention --json`` document from file
reads only: no git, no model call, no ledger write. Its only subprocess is
one bounded ``systemctl --user is-active``, and only when the host unit is
installed and its heartbeat is stale. Its only writes are cache files
(:func:`mark_seen`'s ``seen.json``, the registration snapshot).

Item ids are ``att-`` plus 12 hex of ``sha256(kind + "\\0" + subject)``
(:func:`item_id`). The subject never holds text the overseer may reword, so
an id is stable across reads and across an ask's text changes; hold and
broken subjects carry the episode start, so a new episode is a new item.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from . import settings
from .invocation import failure_class
from .primitives import chrono, fsops

__all__ = [
    "ASK_KEYS",
    "CLASSES",
    "KEY_ORDER",
    "KINDS",
    "KindRow",
    "VERSION",
    "cache_dir",
    "classify",
    "collect",
    "find",
    "item_id",
    "mark_seen",
    "read",
    "seen_path",
]

VERSION = 2
CLASSES = ("needs-you", "decided", "approved")
#: The needs-you keys in the order the inbox lists them (§2.1 item 1).
KEY_ORDER = (
    "credentials", "broken", "money", "sudo", "conflict", "system-change", "foreign-history",
)
#: The keys the overseer may give its own asks (`credentials` and `broken`
#: are code's, §3.8).
ASK_KEYS = ("system-change", "foreign-history", "conflict", "money", "sudo")
#: The key in words, for the tooltip and the packet's `why_you`.
KEY_WORDS = {
    "credentials": "log in",
    "broken": "self-learn is broken",
    "money": "spending money",
    "sudo": "a sudo step",
    "conflict": "two of your statements disagree",
    "system-change": "a change to your system",
    "foreign-history": "another repository's history",
}
#: Why each key needs the user, in plain words (the packet's `why_you`).
KEY_WHY = {
    "credentials": "Only you can log in to Claude.",
    "broken": "self-learn stopped and its own repair has not fixed it.",
    "money": "It would spend real money, and you decide every spend.",
    "sudo": "It needs root, and only you run sudo.",
    "conflict": "Two of your own recorded statements disagree, and choosing silently would "
    "overrule you with your own words.",
    "system-change": "It changes how your computer or tools behave, outside self-learn.",
    "foreign-history": "It writes into another repository's git history, which is hard to "
    "undo and visible to others.",
}

DECIDED_WINDOW_DAYS = 30
SOURCE_BUDGET_SECS = 0.5
SYSTEMCTL_TIMEOUT_SECS = 1.0
HEARTBEAT_BROKEN_SECS = 15 * 60
STOPPED_BROKEN_SECS = 24 * 60 * 60
JOB_BROKEN_SECS = 72 * 60 * 60
CLAIM_TTL_SECS = 2 * 60 * 60
_TAIL_BYTES = 262144
HOST_UNIT = "self-learn-host.service"


# ------------------------------------------------------------------ the table


def _option(
    id_: str, label: str, effect: str, *, via: str, recommended: bool = False,
    confirm: bool = False, note: str | None = None,
) -> dict[str, Any]:
    return {
        "id": id_, "label": label, "effect": effect, "confirm": confirm, "note": note,
        "recommended": recommended, "via": via,
    }


#: §3.4.8: the code-written plan a `broken.stopped` "Have an agent look at
#: it" click carries out in a session the user can see.
PLAN_BROKEN_STOPPED: dict[str, Any] = {
    "summary": "Look at the stopped ledger transaction, decide from what it shows, and clear "
    "it only after inspecting it.",
    "cwd": None,
    "checks": [
        {"say": "The intent is still STOPPED (self-learn reconcile lists it)",
         "command": "self-learn reconcile"},
    ],
    "steps": [
        {"say": "Read what self-learn reconcile prints for the intent, and the files it names; "
         "decide from that whether its writes should stand", "command": "self-learn reconcile",
         "sudo": False},
        {"say": "Only after inspecting it, clear the intent",
         "command": "self-learn reconcile --clear-intent <intent id>", "sudo": False},
        {"say": "Report what you found and what you did", "command": None, "sudo": False},
    ],
    "files": [],
    "sudo": False,
    "money": False,
    "conditions": None,
    "written_at": None,
    "by": "code",
}

#: §3.4.8: the code-written plan for `broken.job`.
PLAN_BROKEN_JOB: dict[str, Any] = {
    "summary": "Find why the job keeps failing and cure the cause inside self-learn.",
    "cwd": None,
    "checks": [
        {"say": "The job still has no completed run since the failures began",
         "command": "self-learn status --json --fast"},
    ],
    "steps": [
        {"say": "Read the job's journal and its last failure (self-learn doctor invocation, "
         "the journal under self-learn's cache)", "command": "self-learn doctor invocation",
         "sudo": False},
        {"say": "Cure the cause inside self-learn's code or configuration; never by "
         "hand-maintaining the ledger (fix self-learn so it does it unaided)", "command": None,
         "sudo": False},
        {"say": "Report what the cause was and what you changed", "command": None, "sudo": False},
    ],
    "files": [],
    "sudo": False,
    "money": False,
    "conditions": None,
    "written_at": None,
    "by": "code",
}

_AGENT_OPTION = _option(
    "opt-agent", "Have an agent look at it", "approve", via="answer", recommended=True,
)


@dataclass(frozen=True)
class KindRow:
    """One row of the kind table (contract §4.2)."""

    klass: str
    because: str | None
    flagged: bool = False
    popup: bool = False
    subject: str = ""
    ends: str = "–"
    undo: dict[str, Any] | None = None
    options: tuple[dict[str, Any], ...] = ()
    plan: dict[str, Any] | None = field(default=None, hash=False, compare=False)


_ASK_ENDS = "answered (§3.8's rule) or withdrawn"
KINDS: dict[str, KindRow] = {
    "hold.credentials": KindRow(
        "needs-you", "credentials", popup=True, subject="credentials@<episode start>",
        ends="a later model call on any surface succeeded, or login-ok.json is newer than the hold",
        options=(
            _option("opt-login", "Open a login terminal", "other", via="run --login",
                    recommended=True),
            _option("opt-check", "Check now", "other", via="check-login"),
        ),
    ),
    "hold.money": KindRow(
        "needs-you", "money", subject="money@<episode start>", ends="the same",
        options=(_option("opt-check", "Check now", "other", via="check-login"),),
    ),
    "broken.host": KindRow(
        "needs-you", "broken", subject="host@<episode start>", ends="heartbeat fresh again",
        options=(_option("opt-restart", "Restart self-learn", "other", via="fix",
                         recommended=True),),
    ),
    "broken.stopped": KindRow(
        "needs-you", "broken", subject="intent id", ends="intent cleared",
        options=(_AGENT_OPTION,), plan=PLAN_BROKEN_STOPPED,
    ),
    "broken.job": KindRow(
        "needs-you", "broken",
        subject="job:<steward|overseer|miner|user-model|occasions>@<episode start>",
        ends="a completed run", options=(_AGENT_OPTION,), plan=PLAN_BROKEN_JOB,
    ),
    "host.commit-refused": KindRow(
        "needs-you", "foreign-history", subject="registered project path",
        ends="the refused changes are in place",
        options=(_option("opt-check", "Check again", "other", via="--json"),),
    ),
    "conflict.case-tampered": KindRow(
        "needs-you", "conflict", subject="case id",
        ends="case refreeze ran, or the case was superseded",
        options=(
            _option("opt-keep", "I edited it on purpose: keep my edit", "other",
                    via="refreeze --keep"),
            _option("opt-restore", "I didn't: restore it", "other", via="refreeze --restore"),
        ),
    ),
    **{
        f"ask.{key}": KindRow("needs-you", key, subject="question id", ends=_ASK_ENDS)
        for key in ASK_KEYS
    },
    "approved.pending": KindRow(
        "approved", None, subject="the ask's subject", ends="outcome row, or withdrawal",
    ),
    "decided.overseer-run": KindRow("decided", None, flagged=True, subject="run id"),
    "decided.steward-run": KindRow("decided", None, subject="run id"),
    "decided.always-loaded": KindRow("decided", None, flagged=True, subject="case id"),
    # S-245: a line of a path-scoped rules file or a project's own file
    # changed. Only some sessions load it, so it does not light the icon
    # (answer 5 names always-loaded changes), and it never reads as one.
    "decided.instruction-line": KindRow("decided", None, subject="case id"),
    "decided.hook-activated": KindRow(
        "decided", None, flagged=True, subject="record id + activation time",
        undo={"label": "Turn it off", "redo_label": "Turn it back on"},
    ),
    "decided.ask-default": KindRow("decided", None, subject="question id + run id"),
    "decided.reading": KindRow("decided", None, subject="um-…@r<n>"),
    "decided.grant-use": KindRow(
        "decided", None, subject="the grant-use row id (gu-…)",
        undo={"label": "Undo it", "redo_label": "Do it again"},
    ),
    "decided.registration": KindRow(
        "decided", None, subject="path + at",
        undo={"label": "Remove the registration", "redo_label": "Register it again (plain)"},
    ),
    "decided.skill": KindRow(
        "decided", None, subject="skill + action + at",
        undo={"label": "Undo it", "redo_label": None},
    ),
    "decided.notice": KindRow("decided", None, subject="notice id"),
    "decided.withdrawn": KindRow(
        "decided", None, subject="question id",
        undo={"label": "Ask me anyway", "redo_label": None},
    ),
    "decided.approved-done": KindRow("decided", None, flagged=True, subject="the ask's subject"),
    "decided.ledger-paths": KindRow(
        "decided", None, subject="sorted path set hash", ends="paths committed",
    ),
}


def item_id(kind: str, subject: str) -> str:
    """``att-`` plus the first 12 hex of ``sha256(kind + "\\0" + subject)``."""
    digest = hashlib.sha256(f"{kind}\0{subject}".encode("utf-8")).hexdigest()
    return f"att-{digest[:12]}"


def classify(row: dict) -> tuple[str, str | None]:
    """The kind and key of one overseer ask row (§3.8, legacy inference
    included): ``needs: user`` with a valid ``because`` is ``ask.<because>``;
    with none, ``system: true`` reads as ``system-change`` and ``register``
    as ``foreign-history``; anything else (``needs: stead``, or a ``user``
    ask whose ``because`` is not one of :data:`ASK_KEYS`) is decided in the
    user's stead: ``decided.ask-default``."""
    needs = row.get("needs")
    because = row.get("because")
    if needs is None:
        if row.get("system"):
            needs, because = "user", "system-change"
        elif row.get("register"):
            needs, because = "user", "foreign-history"
        else:
            needs = "stead"
    if needs == "user" and because in ASK_KEYS:
        return f"ask.{because}", because
    return "decided.ask-default", None


# ------------------------------------------------------------------ the cache


def cache_dir(home: Path | str) -> Path:
    """The per-home cache directory, without creating it."""
    from . import serve  # lazy: serve imports most of the package

    return serve.cache_dir_readonly(Path(home))


def seen_path(home: Path | str) -> Path:
    return cache_dir(home) / "attention" / "seen.json"


def _read_seen(home: Path | str) -> dict[str, str]:
    """``{item id: the updated_at seen}``; empty when the file is missing or
    corrupt (a lost cache only shows items once more)."""
    try:
        data = json.loads(seen_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    seen = data.get("seen") if isinstance(data, dict) else None
    if not isinstance(seen, dict):
        return {}
    return {str(k): str(v) for k, v in seen.items() if isinstance(v, str)}


def _write_seen(home: Path | str, seen: dict[str, str]) -> None:
    """``<cache>/attention/seen.json``: cache only, never ledger truth."""
    target = seen_path(home)
    target.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(target, json.dumps({"seen": seen}, sort_keys=True) + "\n", fsync=False)


def mark_seen(
    home: Path | str, ids: list[str] | None = None, *, all_decided: bool = False
) -> tuple[list[str], list[str]]:
    """Mark items seen at their current ``updated_at``. Returns ``(marked,
    unknown)``. Seen only clears the "new" dot; it never takes a needs-you
    item out of the count (§3.5)."""
    items = {item["id"]: item for item in collect(home, all_items=True)}
    seen = _read_seen(home)
    marked: list[str] = []
    unknown: list[str] = []
    wanted = list(ids or [])
    if all_decided:
        wanted += [i for i, item in items.items() if item["class"] == "decided"]
    for wanted_id in dict.fromkeys(wanted):
        item = items.get(wanted_id)
        if item is None:
            unknown.append(wanted_id)
            continue
        seen[wanted_id] = str(item.get("updated_at") or "")
        marked.append(wanted_id)
    if marked:
        _write_seen(home, seen)
    return marked, unknown


# ------------------------------------------------------------------ small readers


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return chrono.now_iso(value)


def _dt(value: object) -> datetime | None:
    return chrono.to_dt(value)


def _tail_jsonl(path: Path, limit: int = _TAIL_BYTES) -> list[dict]:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - limit))
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    out: list[dict] = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def _jsonl(path: Path) -> list[dict]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    out: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def _yaml(path: Path) -> Any:
    from ruamel.yaml import YAML

    try:
        return YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 -- an unreadable file is no items, never a crash
        return None


def _mtime_iso(path: Path) -> str | None:
    try:
        return _iso(datetime.fromtimestamp(int(path.stat().st_mtime), tz=timezone.utc))
    except OSError:
        return None


def _first_line(text: object, limit: int = 140) -> str:
    line = " ".join(str(text or "").split())
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def plural(count: int, noun: str) -> str:
    """``"1 lesson"``, ``"27 lessons"``: never ``"lesson(s)"`` (humane UI
    lane 3, proposal §10)."""
    return f"{count} {noun}{'' if count == 1 else 's'}"


def day_words(day: str) -> str:
    """``"2026-11-01"`` -> ``"1 November"``; anything that is not such a
    date comes back unchanged."""
    try:
        parsed = datetime.strptime(day[:10], "%Y-%m-%d")
    except ValueError:
        return day
    return f"{parsed.day} {parsed.strftime('%B')}"


def _local_day(at: object) -> str | None:
    """The machine's local calendar day of ISO instant *at* ("2026-10-31"
    for 03:52Z on 1 November in a UTC-7 zone), so a title names the day
    the person lived it; ``None`` when *at* does not parse."""
    if not isinstance(at, str) or not at:
        return None
    try:
        parsed = datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone().strftime("%Y-%m-%d")


def _within(at: object, days: int, now: datetime) -> bool:
    when = _dt(at)
    return when is not None and now - when <= timedelta(days=days)


# ------------------------------------------------------------------ item builder


def _new_item(
    kind: str,
    subject: str,
    *,
    title: str,
    since: str | None,
    updated_at: str | None = None,
    by: str = "code",
    run: str | None = None,
    report: str | None = None,
    refs: list[str] | None = None,
    meanwhile: str | None = None,
    state: str | None = None,
    because: str | None = None,
    options: list[dict] | None = None,
    lesson_title: dict[str, str | int] | None = None,
    **private: Any,
) -> dict[str, Any]:
    """One item: the §4.1 fields, plus private ``_``-prefixed fields the
    packet builder reads (never printed by :func:`read`). A decided item's
    state is ``done`` (``withdrawn`` for a withdrawal), a needs-you item's
    ``open``, unless given."""
    row = KINDS[kind]
    if state is None:
        state = (
            "withdrawn" if kind == "decided.withdrawn"
            else "done" if row.klass == "decided" else "open"
        )
    item: dict[str, Any] = {
        "id": item_id(kind, subject),
        "class": row.klass,
        "kind": kind,
        "because": because if because is not None else row.because,
        "subject": subject,
        "title": title,
        "meanwhile": meanwhile,
        "state": state,
        "flagged": row.flagged,
        "seen": False,
        "partial": False,
        "since": since,
        "updated_at": updated_at or since,
        "source": {"by": by, "run": run, "report": report},
        "refs": list(refs or []),
        "options": [dict(o) for o in (options if options is not None else row.options)],
        "undo": (
            {"label": row.undo["label"], "redo_label": row.undo.get("redo_label"), "redo": False}
            if row.undo else None
        ),
        "conversation": {"turns": 0, "last_at": None},
        "answer": None,
        "run": None,
    }
    if lesson_title is not None:
        item["lesson_title"] = lesson_title
    for key, value in private.items():
        item[f"_{key}"] = value
    return item


# ------------------------------------------------------------------ sources


def _load_questions(home: Path) -> list[dict]:
    """The overseer's committed index of open questions, through the
    overseer's own loader (which validates every row). Monkeypatched by
    tests with r2 §4.5 rows."""
    from .overseer import conversation

    return conversation._load_questions(home)  # noqa: SLF001


def _withdrawn(home: Path) -> list[dict]:
    data = _yaml(home / "overseer" / "withdrawn.yaml")
    rows = data.get("withdrawn") if isinstance(data, dict) else None
    return [r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)] if isinstance(
        rows, list) else []


def _statements(home: Path) -> list[dict]:
    from . import statements

    try:
        return statements.list_statements(home)
    except (OSError, ValueError):
        return []


def _choices(home: Path) -> list[dict]:
    return _jsonl(home / "attention" / "choices.jsonl")


def _outcomes(home: Path) -> list[dict]:
    # A new row is published when its write intent is finished (including
    # recovery); every outcome reader shares this view (F-03).
    from . import intents

    return intents.published_rows(home, lambda: _jsonl(home / "attention" / "outcomes.jsonl"))


def _plan_has_sudo(plan: object) -> bool:
    steps = plan.get("steps") if isinstance(plan, dict) else None
    return isinstance(steps, list) and any(
        isinstance(step, dict) and step.get("sudo") is True for step in steps
    )


def conditions_provenance(choice: dict) -> str:
    """Walk 2 (D5, C6): whose words an approval's note (its conditions)
    is, from the choice row that recorded it. ``typed`` when the person
    typed them (a click with their words, or words they sent before,
    both citing their statement), ``relayed`` when an agent relayed them
    from the person's session, ``draft-accepted`` / ``draft-edited`` when
    they are the agent's draft; never the person's words otherwise."""
    how = str(choice.get("how") or "")
    if how in ("draft-accepted", "draft-edited", "relayed"):
        return how
    if how == "clicked" and choice.get("statement"):
        return "typed"
    return "unknown"


def _answer_of(statement: dict | None, choice: dict | None) -> dict | None:
    """The §4.1 ``answer`` object for the latest statement and/or choice."""
    if statement is None and choice is None:
        return None
    latest = max(
        [r for r in (statement, choice) if r is not None], key=lambda r: str(r.get("at") or "")
    )
    if latest is choice and choice is not None:
        how = str(choice.get("how") or "clicked")
        label = choice.get("label") or choice.get("option")
        summary = (
            f"chose «{label}»" if how == "clicked" and label
            else f"the agent's draft, {'accepted' if how == 'draft-accepted' else 'edited and sent'} by you"
            if how.startswith("draft-") else how
        )
        return {
            "at": choice.get("at"), "how": how, "summary": summary,
            "statement": choice.get("statement"), "choice": choice.get("id"),
        }
    assert statement is not None
    # Gate r1 MINOR 4: a statement an agent recorded (with a `transcript:`
    # ref, design r2 §3.4.1) is the person's words relayed by the agent,
    # never "typed" here.
    return {
        "at": statement.get("at"),
        "how": "relayed" if statement.get("recorded_by") == "agent" else "typed",
        "summary": _first_line(statement.get("verbatim"), 200),
        "statement": statement.get("id"), "choice": None,
    }


def _matches(row: dict, refs: set[str]) -> bool:
    answers = row.get("answers")
    return isinstance(answers, dict) and answers.get("ref") in refs


def _claim(home: Path, approved_id: str, now: datetime) -> dict | None:
    try:
        data = json.loads(
            (cache_dir(home) / "attention" / "claims" / f"{approved_id}.json").read_text("utf-8")
        )
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    at = _dt(data.get("at"))
    if at is None or (now - at).total_seconds() > CLAIM_TTL_SECS:
        return None
    return data


def _run_record(home: Path, approved_id: str) -> dict | None:
    try:
        data = json.loads(
            (cache_dir(home) / "attention" / "runs" / f"{approved_id}.json").read_text("utf-8")
        )
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _counts_from(row: dict, since: datetime | None) -> bool:
    """Whether the choice or outcome *row* counts against the floor *since*
    (``None``: every row counts). A row with no readable time counts only
    when there is no floor."""
    if since is None:
        return True
    when = _dt(row.get("at"))
    return when is not None and when >= since


def _ask_answer_floor(row: dict, index_floor: str | None) -> datetime | None:
    """From when an answer, a choice or an outcome counts for the ask *row*:
    its `reopened_at` when "Ask me anyway" put it back, else its `asked_at`,
    else the index's last write. The same floor as the overseer's own walk
    (`overseer.conversation._answer_floor`), so the inbox and the runner
    agree on a reopened ask (integration of the 2026-10-31c round, the
    overseer-asks gate r3 cross-lane item): a withdrawn approval comes back
    as a question, not as "Being carried out", and a click made before the
    reopen is no longer shown as its answer."""
    for key in ("reopened_at", "asked_at"):
        when = _dt(row.get(key)) if isinstance(row.get(key), str) else None
        if when is not None:
            return when
    return _dt(index_floor)


def _approval_track(
    home: Path, base: dict, plan: dict | None, choices: list[dict], outcomes: list[dict],
    now: datetime, *, since: datetime | None = None, failed_at: datetime | None = None,
) -> list[dict]:
    """The needs-you item *base* (an ask with a plan, or a code item with an
    agent option) after its choices and outcomes (§1.3, §3.4.7): the item
    as it stands (open, awaiting-sudo), or the approved item that replaced
    it, or the done item, or nothing (declined). Events are matched by the
    item's subject and taken in time order; a failed outcome returns the item
    to open and the approval no longer stands. With *since* (an ask's
    :func:`_ask_answer_floor`), only events at or after it count. With
    *failed_at* (a job's last failure), a ``done`` reported before it did
    not cure the job: the item is open again and says what was reported."""
    subject = base["subject"]
    events: list[tuple[str, str, dict]] = []
    for choice in choices:
        if (choice.get("subject") == subject or choice.get("item") == base["id"]) and _counts_from(
            choice, since
        ):
            events.append((str(choice.get("at") or ""), "choice", choice))
    for outcome in outcomes:
        if outcome.get("subject") == subject and _counts_from(outcome, since):
            events.append((str(outcome.get("at") or ""), "outcome", outcome))
    events.sort(key=lambda e: e[0])
    state = "open"
    approved_at: str | None = None
    conditions: str | None = None
    conditions_how: str | None = None
    failed: dict | None = None
    done: dict | None = None
    last_choice: dict | None = None
    for _at, what, row in events:
        if what == "choice":
            last_choice = row
            how = row.get("how")
            effect = row.get("effect")
            if how == "ran-sudo":
                if state == "awaiting-sudo":
                    state = "approved"
                continue
            if effect == "approve":
                state = "awaiting-sudo" if _plan_has_sudo(plan) else "approved"
                approved_at = str(row.get("at") or "")
                conditions = row.get("text") if isinstance(row.get("text"), str) else None
                # Walk 2 (D5, C6): whose words the conditions are, from the
                # approval's own record, so the page never labels the
                # agent's draft as the person's conditions.
                conditions_how = conditions_provenance(row) if conditions is not None else None
                done = None
            elif effect in ("decline", "other", "register") and state in (
                "open", "awaiting-sudo", "approved",
            ):
                # answers lane, fix round 1 (gate r1 MAJOR 1): an approval
                # stays changeable until carried out (§0 call 3, §1.3); the
                # answer verb refuses a new answer while a live claim holds it.
                state = "answered"
        else:
            if row.get("result") == "done" and state == "approved":
                state, done = "done", row
            elif row.get("result") == "failed" and state == "approved":
                state, failed = "open", row
    answer = _answer_of(None, last_choice) if last_choice is not None else None
    disproved: dict | None = None
    if state == "done" and done is not None and failed_at is not None:
        done_at = _dt(done.get("at"))
        if done_at is None or done_at < failed_at:
            state, disproved = "open", done
    if state == "answered":
        return []
    if state == "open" or state == "awaiting-sudo":
        out = dict(base)
        out["state"] = state
        if state == "awaiting-sudo":
            out["because"] = "sudo"
        if answer is not None:
            out["answer"] = answer
        if failed is not None:
            out["_failed"] = failed
            out["updated_at"] = failed.get("at") or out["updated_at"]
        if disproved is not None:
            day = _local_day(disproved.get("at"))
            out["_why"] = (
                f"An agent reported this done{f' on {day_words(day)}' if day else ''} "
                f"(\u201c{_first_line(disproved.get('note'), 300)}\u201d), but the job failed again "
                f"after that: {base.get('_why')}"
            )
        return [out]
    title = base["title"]
    if state == "done":
        assert done is not None
        item = _new_item(
            "decided.approved-done", subject,
            title=f"Done by an agent: {_first_line(done.get('note') or title, 120)}",
            since=approved_at, updated_at=str(done.get("at") or approved_at), by="agent",
            refs=base["refs"], decided={
                "what": _first_line(done.get("note") or title, 400), "by": "agent",
                "at": done.get("at"), "because": "you approved it in the inbox",
                "changes_now": None,
            },
            plan=plan, question=base.get("_question"), source_item=base["id"],
        )
        item["answer"] = answer
        return [item]
    item = _new_item(
        "approved.pending", subject, title=title, since=approved_at or base["since"],
        updated_at=approved_at, by=base["source"]["by"], refs=base["refs"],
        meanwhile="You approved it; an agent carries it out in a terminal you can see.",
        state="approved", plan=plan, conditions=conditions, conditions_how=conditions_how,
        question=base.get("_question"),
        source_item=base["id"], why=base.get("_why"), evidence=base.get("_evidence", []),
    )
    item["answer"] = answer
    record = _run_record(home, item["id"])
    claim = _claim(home, item["id"], now)
    # Follow-ups 2 (gap 2): a launch the person stopped from the page
    # (`attention stop`) no longer counts as running.
    launched = (record is not None and str(record.get("at") or "") >= str(approved_at or "")
                and not record.get("stopped_at"))
    if launched or claim is not None:
        item["state"] = "running"
        item["run"] = {
            "unit": (record or {}).get("unit"), "at": (record or {}).get("at"),
            "claimed_by": (claim or {}).get("session"),
        }
    item["options"] = change_options(base.get("options") or [], record, claim,
                                     item_id=item["id"], approved_at=approved_at)
    item["_approved_at"] = approved_at
    return [item]


#: Follow-ups 2 (gap 2): the page's "Stop it" on approved work a session
#: claimed in a terminal this page opened (`attention stop`).
STOP_OPTION_ID = "opt-stop"
STOP_LABEL = "Stop it"
#: The transient unit `attention run` launches an approved item's terminal
#: in: this prefix plus the item id's 12 hex (`attention_answers.run`).
RUN_UNIT_PREFIX = "self-learn-run-"
#: Gate r1 F1: what the page says when the claim is not the terminal it
#: opened for this approval.
NOT_OURS_REASON = "it is running in a session self-learn did not open; tell it in its own terminal"


def run_unit(item_id: str) -> str:
    """The unit name `attention run` gives approved item *item_id*'s
    terminal."""
    return RUN_UNIT_PREFIX + item_id[len("att-"):]


def stoppable(record: dict | None, claim: dict | None, *, item_id: str,
              approved_at: str | None) -> bool:
    """Whether ``attention stop`` may act on approved work (gate r1 F1,
    F2): only when the live *claim* was made from inside the very unit the
    page launched for THIS approval. All of these must hold:

    - the run record names this item's own unit (:func:`run_unit`), not
      another item's and not any other unit;
    - that launch belongs to the current approval (at or after
      *approved_at*) and is not already stopped;
    - the claim names the same unit (``attention claim`` records the
      systemd unit the claiming process runs in, from its cgroup), and was
      made at or after the launch.

    Any other claim -- an agent in the person's own terminal, a claim from
    before the launch, one recorded without a unit -- is a session
    self-learn did not open, which the page can neither stop nor release."""
    if claim is None or record is None or record.get("stopped_at"):
        return False
    unit = run_unit(item_id)
    if record.get("unit") != unit or claim.get("unit") != unit:
        return False
    launched_at = _dt(record.get("at"))
    claimed_at = _dt(claim.get("at"))
    approved = _dt(approved_at) if approved_at else None
    if launched_at is None or claimed_at is None:
        return False
    if approved is not None and launched_at < approved:
        return False
    return claimed_at >= launched_at


def change_options(options: list[dict], record: dict | None, claim: dict | None, *,
                   item_id: str, approved_at: str | None) -> list[dict]:
    """Follow-ups 2 (gap 2): the one-click changes of mind on approved
    work. The originally offered options other than an approval (decline,
    other), each answered by ``attention answer`` like the first click;
    while a session holds a live claim they are off (``disabled``, in
    words), since the answer verb refuses a new answer then, and ``Stop
    it`` is offered only when the claiming session runs in the unit this
    page launched for this approval (:func:`stoppable`). An approval is
    not repeated here: "Run it now" is the page's relaunch."""
    out = [dict(o) for o in options
           if isinstance(o, dict) and o.get("id") and o.get("effect") != "approve"]
    if claim is not None:
        session = claim.get("session")
        ours = stoppable(record, claim, item_id=item_id, approved_at=approved_at)
        if ours:
            reason = (f"a session ({session}) is carrying it out now and a different answer "
                      "cannot reach it; Stop it first")
        else:
            reason = f"{NOT_OURS_REASON} (session {session})"
        for option in out:
            option["disabled"] = reason
        if ours:
            out.append(_option(STOP_OPTION_ID, STOP_LABEL, "other", via="stop", confirm=True))
    return out


def _src_asks(home: Path, ctx: "_Ctx") -> list[dict]:
    """Open questions from the overseer's index (§3.1), with their answers,
    approvals and withdrawals."""
    rows = _load_questions(home)
    index = home / "overseer" / "open-questions.yaml"
    floor = _mtime_iso(index)
    withdrawn = {row["id"] for row in ctx.withdrawn}
    statements = ctx.statements
    choices = ctx.choices
    out: list[dict] = []
    for row in rows:
        q_id = row.get("id")
        if not isinstance(q_id, str) or q_id in withdrawn:
            continue
        if row.get("kind") == "reading":
            out.extend(_reading_item(home, row, floor))
            continue
        if row.get("kind") != "ask":
            continue
        kind, key = classify(row)
        asked_at = row.get("asked_at") if isinstance(row.get("asked_at"), str) else floor
        refs_answering = {q_id}
        if key == "conflict" and isinstance(row.get("statements"), list) and len(row["statements"]) == 2:
            refs_answering.add(f"conflict:{row['statements'][0]}+{row['statements'][1]}")
        floor_dt = _ask_answer_floor(row, floor)
        said = [
            s for s in statements if _matches(s, refs_answering)
            and (floor_dt is None or (_dt(s.get("at")) or floor_dt) >= floor_dt)
        ]
        chose = [
            c for c in choices
            if (_matches(c, refs_answering) or c.get("subject") == q_id) and _counts_from(c, floor_dt)
        ]
        latest_said = max(said, key=lambda r: str(r.get("at") or ""), default=None)
        latest_chose = max(chose, key=lambda r: str(r.get("at") or ""), default=None)
        plan = row.get("plan") if isinstance(row.get("plan"), dict) else None
        options = [
            {
                "id": o.get("id"), "label": o.get("label"), "effect": o.get("effect", "other"),
                "confirm": bool(o.get("confirm", False)),
                "note": "required" if o.get("note") == "required" else None,
                "recommended": bool(
                    isinstance(row.get("recommend"), dict)
                    and row["recommend"].get("option") == o.get("id")
                ),
                "via": "answer",
            }
            for o in (row.get("options") or []) if isinstance(o, dict) and o.get("id")
        ]
        cases = [c for c in row.get("cases") or [] if isinstance(c, str)]
        stmt_refs = [s for s in row.get("statements") or [] if isinstance(s, str)]
        common: dict[str, Any] = dict(
            title=_first_line(row.get("text"), 200), since=asked_at, by="overseer",
            refs=[q_id, *cases, *stmt_refs], options=options,
            question=row.get("text"), why=row.get("why"), plan=plan,
            recommend=row.get("recommend"), look_at=row.get("look_at") or [],
            ask=row,
        )
        if kind == "decided.ask-default":
            default = row.get("default")
            item = _new_item(
                kind, q_id, meanwhile=default if isinstance(default, str) else
                "No default was recorded; the overseer reads your answer on its next run.",
                decided={
                    "what": default or "nothing was decided yet", "by": "overseer",
                    "at": asked_at, "because": row.get("why"), "changes_now": default,
                },
                **common,
            )
            item["answer"] = _answer_of(latest_said, latest_chose)
            # An ask in the current index is current: with no date of its
            # own it is as new as this read.
            item["updated_at"] = (item["answer"] or {}).get("at") or asked_at or _iso(ctx.now)
            out.append(item)
            continue
        default = row.get("default")
        meanwhile = default if isinstance(default, str) and default.strip() else (
            "The newer statement holds until you say otherwise." if key == "conflict"
            else "Nothing is done until you answer."
        )
        item = _new_item(kind, q_id, meanwhile=meanwhile, **common)
        has_plan = plan is not None
        if has_plan:
            # Only an option click decides an item with a plan (§1.3).
            produced = _approval_track(
                home, item, plan, choices, ctx.outcomes, ctx.now, since=floor_dt,
            )
            for still_open in produced:
                if still_open.get("kind") == kind and still_open.get("answer") is None and latest_said:
                    # Words alone are recorded, and the item stays open.
                    still_open["answer"] = _answer_of(latest_said, None)
            out.extend(produced)
            continue
        if latest_said is not None or latest_chose is not None:
            continue  # answered: closed
        out.append(item)
    return out


def _reading_item(home: Path, row: dict, floor: str | None) -> list[dict]:
    reading = str(row.get("id"))
    title = f"A reading of you: {reading}"
    try:
        from . import user_model

        entry_id = reading.split("@", 1)[0]
        _fm, containers = user_model._load(home)  # noqa: SLF001
        entry = next(
            (e for rows in containers.values() for e in rows if e.get("id") == entry_id), None
        )
        if isinstance(entry, dict) and entry.get("title"):
            title = f"A reading of you: {_first_line(entry['title'], 160)}"
    except Exception:  # noqa: BLE001 -- a title is a courtesy
        pass
    return [_new_item(
        "decided.reading", reading, title=title, since=floor, by="overseer",
        refs=[reading, *[c for c in row.get("cases") or [] if isinstance(c, str)]],
        meanwhile="The overseer acts on this reading; correct it in your own words if it is wrong.",
        decided={"what": title, "by": "overseer", "at": floor, "because": None,
                 "changes_now": None},
    )]


def _src_withdrawn(home: Path, ctx: "_Ctx") -> list[dict]:
    out: list[dict] = []
    for row in ctx.withdrawn:
        at = row.get("withdrawn_at") or row.get("asked_at")
        if not ctx.all_items and not _within(at, DECIDED_WINDOW_DAYS, ctx.now):
            continue
        out.append(_new_item(
            "decided.withdrawn", row["id"],
            title=f"I stopped asking: {_first_line(row.get('text'), 160)}",
            since=row.get("asked_at"), updated_at=at, by="overseer", run=row.get("run"),
            refs=[row["id"], *[c for c in row.get("cases") or [] if isinstance(c, str)]],
            meanwhile=_first_line(row.get("why"), 300) or None,
            decided={"what": f"withdrew the question: {row.get('text')}", "by": "overseer",
                     "at": at, "because": row.get("why"), "changes_now": None},
            question=row.get("text"),
        ))
    return out


# -- holds and broken


def _hold_events(home: Path, cache: Path) -> list[tuple[str, str, str, str]]:
    """``(at, surface, "held"|"ok", cause)`` from the runners' journals, the
    You page's (its calls, and the host's row for each of its nights) and
    ``login-ok.json``."""
    from . import serve

    events: list[tuple[str, str, str, str]] = []
    for row in _tail_jsonl(cache / "steward" / "journal.jsonl"):
        if row.get("dry_run"):
            continue
        at = str(row.get("ts") or "")
        status = row.get("status")
        if status == "held-environment":
            events.append((at, "steward", "held", str(row.get("cause") or "")))
        elif "decided" in row and not row.get("held") and _count(row, "calls") > _count(row, "failed_calls"):
            # Only a model call that succeeded shows the login or the credit
            # works again: a run that made none, or whose calls all failed,
            # says nothing about it.
            events.append((at, "steward", "ok", ""))
    for row in _tail_jsonl(cache / "overseer.journal"):
        if row.get("dry_run"):
            continue
        at = str(row.get("at") or "")
        status = str(row.get("status") or "")
        if status == "held-environment":
            events.append((at, "overseer", "held", str(row.get("cause") or "")))
        elif status.endswith("-returned") and row.get("ok") is True:
            events.append((at, "overseer", "ok", ""))
    for row in _tail_jsonl(cache / "miner" / "journal.jsonl"):
        at = str(row.get("ts") or "")
        status = row.get("status")
        if status == "failed" and failure_class.hold_fix(str(row.get("reason") or "")):
            events.append((at, "miner", "held", str(row.get("reason") or "")))
        elif status == "ok" and (row.get("sessions_called") or row.get("sessions_scanned")):
            events.append((at, "miner", "ok", ""))
    for row in _tail_jsonl(cache / "portrait" / "journal.jsonl"):
        if row.get("ok") is True:  # one row per model call
            events.append((str(row.get("at") or ""), "You page", "ok", ""))
    for row in _tail_jsonl(cache / serve.SERVE_JOURNAL_FILENAME):
        # A night that ended well may have made no call: only one that failed
        # says anything about the login.
        if row.get("job") == "user-model" and row.get("result") == "failed":
            events.append((str(row.get("at") or ""), "You page", "held", _held_cause(row)))
    try:
        login = json.loads((cache / "attention" / "login-ok.json").read_text("utf-8"))
        if isinstance(login, dict) and isinstance(login.get("at"), str):
            events.append((login["at"], "ask", "ok", ""))
    except (OSError, ValueError):
        pass
    events.sort(key=lambda e: e[0])
    return events


def _count(row: dict, key: str) -> int:
    value = row.get(key)
    return value if isinstance(value, int) else 0


def _steward_closing(row: dict) -> tuple[bool, str | None]:
    """What a steward run's closing journal row (the one with ``decided``,
    whatever its value) says: ``(completed, why it failed)``. Completed is a
    run that left nothing unfinished. Failed is a run that could not do its
    work at all, whatever it did with the lessons it gave up on. A run can be
    neither: one that only waits on a decision the ledger refused, one that
    left part of its lessons for the next night, one that made no call and
    only parked what earlier runs gave up on, or one held by a login or by
    credit (its own item, ``hold.*``)."""
    if row.get("stopped"):
        return False, "a commit to the ledger failed, so the run stopped"
    if row.get("close_out_error"):
        return False, f"lessons it gave up on could not be parked: {row['close_out_error']}"
    held = row.get("held")
    calls, failed = _count(row, "calls"), _count(row, "failed_calls")
    if calls and failed >= calls:
        if held and _hold_key(str(held)):
            return False, None
        return False, f"every model call failed ({failed} of {calls})" + (f": {held}" if held else "")
    if not calls and (row.get("abandoned") or row.get("abandoned_units")):
        return False, None
    return not held and not row.get("unfinished"), None


def _overseer_ending(row: dict) -> tuple[bool, str | None]:
    """What an overseer journal row says of its run: ``(completed, why it
    failed)``, neither for a row that ends no run. The row with ``code`` and
    ``model_calls`` ends a run that got as far as the ledger; every other
    ending is a failure."""
    status = row.get("status")
    if "code" in row and "model_calls" in row:
        if status != "closed":
            return True, None
        # The week was given up at the attempt cap. Code 1: nothing landed.
        return False, ("it gave up on the week after its last attempt; nothing was decided"
                       if row["code"] == 1 else None)
    why = row.get("reason") or row.get("error")
    if status in ("timed-out", "refused", "a-incomplete", "runaway"):
        phase = f"phase {str(row['phase']).upper()}: " if row.get("phase") else ""
        return False, f"{phase}{why or row.get('failure_tag') or status}"
    if status == "held-environment":
        # A login or credit cause is the hold's own item.
        cause = str(row.get("cause") or "the model call cannot run here")
        return False, None if _hold_key(cause) else cause
    # A failed phase S costs the run nothing but its skill candidates.
    if status in _JOB_FAILURES and status != "phase-s-failed":
        return False, str(why or status)
    return False, None


def _in_hold(events: list[tuple[str, str, str, str]], at: str) -> bool:
    """Whether a login or credit hold was open at *at*: met by then, with no
    successful model call (of any job) since. What came later says nothing
    about a run that had already failed."""
    held = False
    for when, _surface, what, cause in events:
        if when > at:
            break
        held = what != "ok" and (held or _hold_key(cause) is not None)
    return held


def _held_cause(row: dict) -> str:
    """New host rows carry only a known next step beside the generic reason."""
    if row.get("job") == "user-model" and row.get("fix") in failure_class.ROUTED_FIXES:
        return row["fix"]
    return str(row.get("reason") or "failed")


def _hold_fix(cause: str) -> str | None:
    return cause if cause in failure_class.ROUTED_FIXES else failure_class.hold_fix(cause)


def _hold_key(cause: str) -> str | None:
    fix = _hold_fix(cause)
    if fix in (failure_class.LOGIN_FIX, failure_class.API_KEY_FIX, failure_class.DEDICATED_KEY_FIX):
        return "credentials"
    if fix is not None and "credit" in fix:
        return "money"
    return None


def _src_holds(home: Path, ctx: "_Ctx") -> list[dict]:
    """``hold.credentials`` / ``hold.money``: the current episode, if any.
    An episode starts at the first held row of its key after the last
    success on any surface, and ends at the next success (§4.2)."""
    episodes: dict[str, dict[str, Any]] = {}
    for at, surface, what, cause in _hold_events(home, ctx.cache):
        if what == "ok":
            episodes.clear()
            continue
        key = _hold_key(cause)
        if key is None:
            continue
        episode = episodes.setdefault(key, {"start": at, "surfaces": [], "cause": cause, "at": at})
        if surface not in episode["surfaces"]:
            episode["surfaces"].append(surface)
        episode["cause"], episode["at"] = cause, at
    out: list[dict] = []
    for key, episode in episodes.items():
        kind = f"hold.{key}"
        fix = _hold_fix(episode["cause"])
        held = ", ".join(episode["surfaces"])
        title = (
            "Log in to Claude: self-learn can't use the model" if key == "credentials"
            else "self-learn's model calls are held: the account needs credit"
        )
        options = [dict(o) for o in KINDS[kind].options]
        if fix == failure_class.DEDICATED_KEY_FIX:
            title = "Check the Anthropic key in the host service environment"
            options = []
        if key == "money":
            reason = _billing_reason()
            for option in options:
                option["disabled"] = reason
        out.append(_new_item(
            kind, f"{key}@{episode['start']}", title=title, since=episode["start"],
            updated_at=episode["at"], options=options,
            meanwhile=f"Held: the {held} job(s). Each retries on its schedule; nothing is lost.",
            hold={"surfaces": episode["surfaces"], "cause": episode["cause"], "fix": fix,
                  "since": episode["start"], "held": f"the {held} job(s) wait for this"},
            why=episode["cause"],
        ))
    return out


def _billing_reason() -> str | None:
    """``ask.billing_route`` over this process's environment: why "Check
    now" would bill money."""
    try:
        from . import ask  # lazy: ask imports this module

        return ask.billing_route(dict(os.environ))
    except Exception:  # noqa: BLE001 -- a disabled-reason is a courtesy
        return None


def _systemctl_active(unit: str) -> bool | None:
    """``systemctl --user is-active <unit>``, bounded; ``None`` when it
    cannot be asked."""
    if os.name == "nt":
        # Never a `systemctl` on Windows (CreateProcess would also search
        # the current folder for it): the host check there is the
        # supervisor's, in `_src_broken`'s Windows branch.
        return None
    try:
        proc = subprocess.run(
            ["systemctl", "--user", "is-active", unit], capture_output=True, text=True,
            timeout=SYSTEMCTL_TIMEOUT_SECS, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.strip() == "active"


STOPPED_TITLE = "A ledger write stopped half-way and self-learn could not repair it"


def _src_broken(home: Path, ctx: "_Ctx") -> list[dict]:
    from . import intents, serve

    out: list[dict] = []
    if os.name == "nt":
        # Windows: the host is this ledger's Task Scheduler task, asked
        # through the supervisor (`attention_windows.broken_host_items`).
        from . import attention_windows

        out.extend(attention_windows.broken_host_items(home, ctx))
    # broken.host: the heartbeat stale past the bound while the unit is not
    # active (systemd gave up). Asked only when the unit is installed.
    if serve.is_configured(HOST_UNIT):
        record = serve.read_heartbeat(ctx.cache)
        age = serve.heartbeat_age_secs(ctx.cache)
        if age is None or age > HEARTBEAT_BROKEN_SECS:
            active = _systemctl_active(HOST_UNIT)
            if active is False:
                ts = (record or {}).get("ts")
                start = (
                    _iso(datetime.fromtimestamp(float(ts), tz=timezone.utc))
                    if isinstance(ts, (int, float)) else "never"
                )
                out.append(_new_item(
                    "broken.host", f"host@{start}",
                    title="self-learn's host service has stopped",
                    since=None if start == "never" else start,
                    meanwhile="No nightly job runs until it is back; nothing is lost.",
                    why=f"{HOST_UNIT} is not active and its heartbeat is "
                    + ("missing" if age is None else f"{int(age // 60)} minutes old"),
                    facts=[{"label": "heartbeat age (s)", "value": None if age is None else int(age)}],
                ))
    # broken.stopped: a STOPPED intent older than the bound.
    for intent in intents.stopped_on_disk(home):
        started = _dt(intent["started"])
        if started is not None and (ctx.now - started).total_seconds() < STOPPED_BROKEN_SECS:
            continue
        intent_id = intent["id"]
        base = _new_item(
            "broken.stopped", intent_id, title=STOPPED_TITLE,
            since=intent["started"], updated_at=intent["at"],
            meanwhile="Every ledger write waits until the intent is cleared; nothing is lost.",
            why=_first_line(intent["reason"], 400),
            plan=(_plan_for(PLAN_BROKEN_STOPPED, intent_id) if intent["clearable"]
                  else _inspect_entry_plan(intent["entry"], intent["reason"])),
            facts=[{"label": "intent", "value": intent_id},
                   {"label": "file", "value": f".intents/{intent['entry']}"},
                   {"label": "operation", "value": intent["op"]},
                   {"label": "commit", "value": intent["commit_subject"]}],
        )
        out.extend(_approval_track(home, base, base["_plan"], ctx.choices, ctx.outcomes, ctx.now))
    out.extend(_broken_jobs(home, ctx))
    out.extend(_repaired(home, ctx, {i["subject"] for i in out}))
    return out


def _repaired(home: Path, ctx: "_Ctx", shown: set[str]) -> list[dict]:
    """What an agent did about a ``broken.stopped`` or ``broken.job`` item
    whose cause is gone, so no source names it any more: its "Done by an
    agent" item, and the approved item while the session that repaired it
    still holds its claim (``attention done`` needs it to record how it
    ended). *shown* are the subjects that still have an item."""
    out: list[dict] = []
    for choice in ctx.choices:
        subject = choice.get("subject")
        if not isinstance(subject, str) or subject in shown:
            continue
        is_job = subject.startswith("job:")
        kind = "broken.job" if is_job else "broken.stopped"
        if choice.get("item") != item_id(kind, subject):
            continue
        shown.add(subject)
        job = subject[len("job:"):].partition("@")[0]
        plan = _plan_for(PLAN_BROKEN_JOB if is_job else PLAN_BROKEN_STOPPED, subject)
        base = _new_item(kind, subject, title=_job_title(job) if is_job else STOPPED_TITLE,
                         since=choice.get("at"), plan=plan)
        out.extend(
            item for item in _approval_track(home, base, plan, ctx.choices, ctx.outcomes, ctx.now)
            if item["kind"] == "decided.approved-done" or (item["run"] or {}).get("claimed_by")
        )
    return out


def _inspect_entry_plan(entry: str, reason: object) -> dict[str, Any]:
    """The plan for an entry of ``.intents/`` that clearing by id would miss,
    or take for another transaction: look and report, and no clear step."""
    return {
        **json.loads(json.dumps(PLAN_BROKEN_STOPPED)),
        "summary": f"Look at .intents/{entry} in the ledger and report what it is; change nothing.",
        "checks": [{"say": f"The ledger still has .intents/{entry}", "command": None}],
        "steps": [
            {"say": f"Look at .intents/{entry}: its name, what it points to and what it holds. "
             f"What is wrong with it: {_first_line(reason, 400)}", "command": None, "sudo": False},
            {"say": "Leave it in place. Clearing it by its id does not work for this entry: it "
             "would do nothing, fail, or act on another transaction", "command": None, "sudo": False},
            {"say": "Report what the entry is and what you would do with it", "command": None,
             "sudo": False},
        ],
    }


def _plan_for(plan: dict, subject: str) -> dict:
    out = json.loads(json.dumps(plan))
    for step in out.get("steps", []):
        if isinstance(step.get("command"), str):
            step["command"] = step["command"].replace("<intent id>", subject)
    return out


_JOB_FAILURES = frozenset({
    "due-check-error", "crashed", "failed", "stopped", "dirty-refused", "partial-handler-error",
    "a-incomplete", "phase-s-failed",
})


#: The job names of the host's own journal, as the inbox names them.
_HOST_JOURNAL_JOBS = {
    "mine": "miner", "steward": "steward", "overseer": "overseer", "user-model": "user-model",
    "occasions": "occasions",
}


def _job_title(job: str) -> str:
    return {"user-model": "The nightly reading for the You page keeps failing",
            "occasions": "Finding when lessons applied keeps failing"}.get(job, f"The {job} job keeps failing")


@dataclass(frozen=True)
class _JobRow:
    """A journal row that says how a run of a job ended: ``failure`` is why
    it failed, ``None`` when the run completed."""

    at: str
    failure: str | None
    journal: Path


def _job_rows(home: Path, cache: Path) -> dict[str, list[_JobRow]]:
    """Each job's completed and failed runs, oldest first, from the job's
    own journal and the host's (where a crash of a job with no journal of
    its own, and every night of the You page's reading, is recorded). A row
    that says neither is left out, and so is a failure that a login or
    credit hold explains: the hold has its own item."""
    from . import serve

    holds: list[tuple[str, str, str, str]] | None = None
    closings: set[str] = set()
    rows: dict[str, list[_JobRow]] = {job: [] for job in _HOST_JOURNAL_JOBS.values()}
    for job, name, key in (
        ("steward", "steward/journal.jsonl", "ts"), ("overseer", "overseer.journal", "at"),
        ("miner", "miner/journal.jsonl", "ts"),
    ):
        path = cache / name
        for row in _tail_jsonl(path):
            if row.get("dry_run"):  # a rehearsal's rows all say so
                continue
            at, status = str(row.get(key) or ""), row.get("status")
            done, failure = False, None
            if job == "steward" and "decided" in row:
                closings.add(at)
                done, failure = _steward_closing(row)
            elif job == "overseer":
                done, failure = _overseer_ending(row)
            elif job == "miner" and (
                status == "ok" or (status == "idle" and not row.get("deferred_files"))
            ):
                done = True
            elif status in _JOB_FAILURES:
                failure = str(row.get("reason") or row.get("error") or status)
                if job == "miner" and status == "failed":
                    if _hold_key(failure) is not None:
                        continue
                    if 0 < _count(row, "sessions_called") <= _count(row, "sessions_failed"):
                        # Its row never says why the calls failed.
                        holds = _hold_events(home, cache) if holds is None else holds
                        if _in_hold(holds, at):
                            continue
            if done or failure is not None:
                rows[job].append(_JobRow(at, failure, path))
    # The steward's own marker of the last run it closed, for when that run's
    # row is past the part of the journal read here. The row, when it is
    # there, says more: a run that gave up on every lesson is closed too.
    try:
        marked = (cache / "steward" / "steward.last-run").read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        marked = ""
    if _dt(marked) is not None and marked not in closings:
        rows["steward"].append(_JobRow(marked, None, cache / "steward" / "journal.jsonl"))
    path = cache / serve.SERVE_JOURNAL_FILENAME
    for row in _tail_jsonl(path):
        job = _HOST_JOURNAL_JOBS.get(str(row.get("job")))
        if job is None:
            continue
        at, status = str(row.get("at") or ""), row.get("status")
        if status == "crashed":
            rows[job].append(_JobRow(at, str(row.get("error") or status), path))
        elif job in ("user-model", "occasions") and status == "job-finished" and row.get("ok"):
            # Any other result says nothing: a night skipped because another
            # reading was going on, or one from before the job said `ok`.
            if row.get("result") == "ok":
                rows[job].append(_JobRow(at, None, path))
            elif row.get("result") == "failed" and _hold_key(_held_cause(row)) is None:
                reason = str(row.get("reason") or "failed")
                if row.get("fix") == failure_class.QUOTA_FIX:
                    reason += " " + failure_class.QUOTA_FIX
                rows[job].append(_JobRow(at, reason, path))
    for found in rows.values():
        found.sort(key=lambda r: r.at)
    return rows


def _broken_jobs(home: Path, ctx: "_Ctx") -> list[dict]:
    """``broken.job``: a job with no completed run for the bound and failures
    since its last one that no hold explains (:func:`_job_rows`)."""
    out: list[dict] = []
    for job, rows in _job_rows(home, ctx.cache).items():
        last_done = max((r.at for r in rows if r.failure is None), default=None)
        failures = [r for r in rows if r.failure is not None and r.at > (last_done or "")]
        if not failures:
            continue
        last_dt = _dt(last_done)
        if last_dt is not None and (ctx.now - last_dt).total_seconds() < JOB_BROKEN_SECS:
            continue
        first, last = failures[0].at, failures[-1]
        subject = f"job:{job}@{first}"
        base = _new_item(
            "broken.job", subject, title=_job_title(job),
            since=first, updated_at=last.at or first,
            meanwhile=("It tries again every night; until then the You page stays as it is, and "
                       "nothing is lost." if job == "user-model" else
                       "It tries again every night. Until then no new moments when a lesson applied are "
                       "found, and work not read within a week counts as unread."
                       if job == "occasions" else
                       "It retries on its schedule; lessons wait meanwhile, nothing is lost."),
            why=_first_line(last.failure, 400), plan=_plan_for(PLAN_BROKEN_JOB, subject),
            facts=[{"label": "last completed run", "value": last_done},
                   {"label": "failures since", "value": len(failures)},
                   {"label": "journal", "value": str(last.journal)}],
        )
        out.extend(_approval_track(home, base, base["_plan"], ctx.choices, ctx.outcomes, ctx.now,
                                   failed_at=_dt(last.at)))
    return out


@dataclass(frozen=True)
class _Refusal:
    at: str
    reason: str
    ids: frozenset[str] | None = None  # older journals did not name the changed lines


def _host_refusals(cache: Path) -> dict[Path, _Refusal]:
    """The latest evidence for each file, including pre-inbox installations.
    A run about another file says nothing about this one. Scan past the usual
    tail, decoding only relevant rows, even if a later line was torn."""
    from . import verbs
    from .attention_packet import redact_text

    latest: dict[Path, _Refusal] = {}
    landed: dict[Path, str] = {}
    for path in (cache / "steward/journal.jsonl", cache / "overseer.journal"):
        try:
            with path.open("rb") as journal:
                for line in journal:
                    if b'"recompile"' not in line and b'"host-refused-told"' not in line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(row, dict) or row.get("dry_run"):
                        continue
                    at = str(row.get("ts") or row.get("at") or "")
                    if row.get("status") == "host-refused-told":
                        causes = [str(row.get("cause") or "")]
                    elif row.get("status") == "recompile":
                        if isinstance(row.get("changed"), list):
                            for name in row["changed"]:
                                try:
                                    target = Path(str(name)).resolve()
                                except (OSError, RuntimeError, ValueError):
                                    continue
                                landed[target] = max(landed.get(target, ""), at)
                        skipped = row.get("skipped")
                        causes = verbs.host_refusal_causes(skipped) if isinstance(skipped, list) else []
                    else:
                        continue
                    for cause in causes:
                        name, sep, reason = cause.partition(": ")
                        try:
                            target = Path(name).resolve()
                        except (OSError, RuntimeError, ValueError):
                            continue
                        if sep and (target not in latest or latest[target].at <= at):
                            latest[target] = _Refusal(at, redact_text(reason)[:300])
        except OSError:
            continue
    # A journaled change closes older journal evidence. The writer's
    # receipt is more precise: a managed write can leave a pointer owed.
    latest = {t: r for t, r in latest.items() if landed.get(t, "") <= r.at}
    for path in (cache / "attention/host-refusals").glob("*.json"):
        try:
            row = json.loads(path.read_bytes())
            target = Path(row["target"]).resolve()
            at = str(row["at"])
            if "pending" not in row and landed.get(target, "") > at:
                continue  # original managed-only receipt
            current = latest.get(target)
            pending = row.get("pending", {"file": row})
            if not pending:
                if current is not None and current.at <= at:
                    del latest[target]
                continue
            last = max(reversed(pending.values()), key=lambda entry: entry["at"])
            ids = frozenset(str(rid) for entry in pending.values() for rid in entry["ids"])
            reason = redact_text(str(last["reason"]))[:300]
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
            continue
        if current is None or current.at <= at:
            latest[target] = _Refusal(str(last["at"]), reason, ids)
        elif current.reason == reason:
            # The runner can journal this same failure a second later.
            latest[target] = _Refusal(current.at, reason, ids)
    return latest


def _owed_lines(
    home: Path, root: Path, files: dict[Path, _Refusal], *, skills: bool,
) -> tuple[dict[Path, set[str]], list[Path], set[str]]:
    """Compare only refused targets. A file may carry both a managed
    section and a pointer to a reference file."""
    from . import compiled, compilers, domain, hosts, ledger_ops, selfcheck, verbs
    from .ledger import discover_buckets
    from .records import Record

    actual: dict[Path, dict[str, str]] = {}
    text: dict[Path, str | None] = {}
    for target in files:
        try:
            if target.exists() and not target.is_file():
                continue
            text[target] = target.read_text(encoding="utf-8") if target.exists() else None
            actual[target] = verbs.managed_lines(text[target] or "")
        except (OSError, UnicodeError, compiled.CompiledRecordError):
            continue  # an unreadable or broken region cannot establish drift
    records: dict[Path, list[Record]] = {target: [] for target in actual}
    owed: dict[Path, set[str]] = {}
    retired_refs: set[str] = set()
    known = {rid for t in actual for rid in files[t].ids or ()}
    legacy = any(files[t].ids is None for t in actual)
    other_records = []
    for bucket in discover_buckets(home):
        # A new-skill record in any bucket can share the skills root's file.
        if not skills and (
            bucket.scope not in ("project", "skill") or ledger_ops.bucket_project_path(bucket.path) != root
        ):
            continue
        for path in (bucket.path / "resolved").glob("lrn-*.md"):
            if not legacy and path.stem not in known:
                other_records.append((bucket, path))
                continue
            try:
                record = Record.from_path(path)
                target = selfcheck._target_for(home, bucket, record)
                if target is not None and target in records:
                    records[target].append(record)
                routing = record.routing or {}
                live = domain.is_canon_live(record)
                if routing.get("destination") == "hook" and skills:
                    hook = routing.get("hook") or {}
                    if not hook.get("script_path") or not hook.get("script"):
                        continue
                    script = (root / hook["script_path"]).resolve()
                    if script not in text:
                        continue
                    ids = files[script].ids
                    if ids is not None and record.id not in ids:
                        continue
                    if live:
                        behind = not verbs.hook_script_in_place(script, hook["script"])
                    else:
                        behind = script.is_file()
                    if behind:
                        owed.setdefault(script, set()).add(record.id)
                elif routing.get("destination") == "reference":
                    shelf = selfcheck._reference_target_for(home, bucket, record)
                    if shelf is None:
                        continue
                    shelf = shelf.resolve()
                    for file in [shelf, *selfcheck._loaded_surface(home, bucket, record)[:1]]:
                        file = file.resolve()
                        if file not in text:
                            continue
                        ids = files[file].ids
                        if (ids is None and not live) or (ids is not None and record.id not in ids):
                            continue
                        if file == shelf:
                            present = record.id in (text[file] or "")
                        else:
                            present = text[file] is not None and compilers.surface_names_target(file, shelf)
                        if present != live:
                            owed.setdefault(file, set()).add(record.id)
                            if not live:
                                retired_refs.add(record.id)
            except (*ledger_ops.UNREADABLE_RECORD_ERRORS, hosts.HostsError, compilers.CompileError,
                    OSError, RuntimeError, ValueError):
                # A damaged record cannot prove that its line should go.
                for lines in actual.values():
                    lines.pop(path.stem, None)
    moved: list[Path] = []
    for target, lines in actual.items():
        wanted = verbs.managed_lines(compilers.compile_managed_text("", records[target]).text)
        ids = files[target].ids
        changes = verbs.changed_lines(lines, wanted)
        if ids is not None:
            changes.intersection_update(ids)
        if changes:
            owed.setdefault(target, set()).update(changes)
            if not records[target] and lines.keys() <= changes:
                moved.append(target)
    # Only a possible orphan needs the wider search. Even a retired
    # lesson naming this file makes an ordinary recompile revisit it.
    for bucket, path in other_records:
        if not moved:
            break
        try:
            target = selfcheck._target_for(home, bucket, Record.from_path(path))
        except (*ledger_ops.UNREADABLE_RECORD_ERRORS, hosts.HostsError, OSError, RuntimeError):
            continue
        if target is not None and target in moved:
            moved.remove(target)
    return owed, moved, retired_refs


def _src_host_refusals(home: Path, ctx: "_Ctx") -> list[dict]:
    from . import hosts

    refusals = _host_refusals(ctx.cache)
    if not refusals:
        return []
    try:
        registry = hosts.load_hosts(home)
    except hosts.HostsError:
        return []
    roots = set(registry.projects)
    if registry.skills_root:
        roots.add(registry.skills_root)
    grouped: dict[Path, dict[Path, _Refusal]] = {}
    for target, refusal in refusals.items():
        root = next((parent for parent in target.parents if parent in roots), None)
        try:
            if root is None or not root.is_dir() or not target.resolve().is_relative_to(root):
                continue
        except (OSError, RuntimeError, ValueError):
            continue
        grouped.setdefault(root, {})[target] = refusal

    items = []
    for root, files in grouped.items():
        owed, moved, retired_refs = _owed_lines(home, root, files, skills=root == registry.skills_root)
        if not owed:
            continue
        ids = sorted({rid for changes in owed.values() for rid in changes})
        latest = max((files[t] for t in owed), key=lambda r: r.at)
        advice = "Fix what blocked the commit."
        if any(changes - retired_refs for t, changes in owed.items() if t not in moved):
            advice += " Run self-learn recompile to retry the changes."
        if retired_refs:
            old = ", ".join(sorted(retired_refs))
            advice += (f" Remove the retired entries for {old} and any obsolete pointers by hand. "
                       "Follow the retirement warning to commit and adopt the edits.")
        for target in moved:
            old = ", ".join(sorted(owed[target]))
            advice += (f" No lesson points to {target.relative_to(root)} anymore. "
                       f"Please remove the old lines marked {old} there and commit the change.")
        items.append(_new_item(
            "host.commit-refused", str(root), refs=ids,
            title=(f"{root.name} refused self-learn's commit. "
                   f"Changes for {plural(len(ids), 'lesson')} are pending."),
            since=min(files[t].at for t in owed), updated_at=latest.at,
            meanwhile=f"The project reported “{latest.reason}”. {advice}",
            facts=[{"label": "file", "value": str(t)} for t in owed],
        ))
    return items


def _src_tampered(home: Path, ctx: "_Ctx") -> list[dict]:
    from . import cases

    out: list[dict] = []
    for row in cases.tampered_parked(home):
        case_id = str(row.get("case"))
        out.append(_new_item(
            "conflict.case-tampered", case_id,
            title="A parked case file was edited by hand after it was decided",
            since=row.get("opened_at"), refs=[case_id, *(row.get("records") or [])],
            meanwhile="Its lessons are held: nobody decides them until you say whether the edit was meant.",
            why="Only the person who edited the file knows whether the edit was meant.",
            facts=[{"label": "case", "value": case_id}],
        ))
    return out


# -- run manifests


def _effect_cases(manifest: dict) -> dict[tuple[str, str], set[str]]:
    """Index exact applied lines in legacy steward and overseer recipes."""
    origins: dict[tuple[str, str], set[str]] = {}
    recipes = manifest.get("cases")
    for case, recipe in recipes.items() if isinstance(recipes, dict) else ():
        if not isinstance(recipe, dict):
            continue
        result = recipe.get("result")
        if isinstance(result, dict):
            lines = result.get("items") or []
        else:
            states = {d.get("n"): d.get("state") for d in recipe.get("dispositions") or []
                      if isinstance(d, dict)}
            lines = [{**item, "state": states.get(item.get("n"))}
                     for item in recipe.get("items") or [] if isinstance(item, dict)]
        for line in lines:
            if isinstance(line, dict) and line.get("state") in ("applied", "already-applied"):
                rid, verb = line.get("id"), line.get("verb")
                if isinstance(rid, str) and isinstance(verb, str):
                    origins.setdefault((rid, verb), set()).add(case)
    return origins


def _lesson_paths(home: Path) -> dict[str, Path]:
    """Every lesson's file by id, from one listing of each bucket's
    ``pending`` and ``resolved`` folders, with the precedence of
    ``ledger_ops.find_record_path`` (pending before resolved, buckets in
    discovery order). The run summaries name hundreds of lessons; looking
    each one up on its own searched every bucket again each time."""
    from .ledger import discover_buckets
    from .records import RECORD_ID_RE

    paths: dict[str, Path] = {}
    buckets = discover_buckets(home)
    for sub in ("pending", "resolved"):
        for bucket in buckets:
            try:
                with os.scandir(bucket.path / sub) as entries:
                    for entry in entries:
                        name = entry.name
                        if not name.endswith(".md") or not RECORD_ID_RE.match(name[:-3]):
                            continue
                        try:
                            if name[:-3] not in paths and entry.is_file():
                                paths[name[:-3]] = Path(entry.path)
                        except OSError:  # one unreadable entry loses only itself
                            continue
            except OSError:
                continue
    return paths


def _lesson_display(home: Path, lesson: str, ctx: "_Ctx | None" = None) -> dict[str, str | int] | None:
    """Read the current label by ID, retaining wording for damaged records."""
    from .lesson_titles import fallback_title, resolve_title
    from .records import Record, RecordError, body_text

    if ctx is not None and lesson in ctx.lesson_titles:
        return ctx.lesson_titles[lesson]
    display: dict[str, str | int] | None = None
    try:
        if ctx is None:
            path = _lesson_paths(home).get(lesson)
        else:
            if ctx.lesson_paths is None:
                ctx.lesson_paths = _lesson_paths(home)
            path = ctx.lesson_paths.get(lesson)
        if path is not None:
            text = path.read_text(encoding="utf-8")
            if ctx is not None:
                ctx.lesson_texts[lesson] = text
            body = body_text(text)
            words = fallback_title(body)
            if words:
                display = {"display_title": words, "title_revision": 0, "title_origin": "fallback"}
            # Avoid parsing hundreds of legacy headers just to show a line
            # of wording. A damaged title header still leaves that line.
            header_end = len(text) - len(body)
            if "display_title" in text[:header_end]:
                if display is not None:
                    display.pop("title_revision")
                record = Record.from_cached_text(text)
                if record.id == lesson:
                    display = resolve_title(record)
    except (RecordError, OSError, ValueError):
        pass
    if ctx is not None:
        ctx.lesson_titles[lesson] = display
    return display


def _lesson_facts(home: Path, lesson: str, ctx: "_Ctx") -> dict | None:
    """S-245: what the lesson's file says about where it is placed
    (:func:`effects.header_facts`), from the text `_lesson_display` already
    read: no second read and no header parse, so a damaged lesson gives no
    facts instead of breaking the inbox. A project lesson's facts carry its
    folder's name (one ``meta.yaml`` read per project for this read)."""
    from . import effects as effects_mod

    if lesson in ctx.lesson_facts:
        return ctx.lesson_facts[lesson]
    _lesson_display(home, lesson, ctx)
    text = ctx.lesson_texts.get(lesson)
    facts = effects_mod.header_facts(text) if text is not None else None
    path = (ctx.lesson_paths or {}).get(lesson)
    if facts is not None and facts.get("scope") == "project" and path is not None:
        bucket = path.parent.parent
        if bucket not in ctx.project_names:
            try:
                ctx.project_names[bucket] = effects_mod._project_name(bucket)  # noqa: SLF001
            except Exception:  # noqa: BLE001 -- a name is a nicety, never a failure
                ctx.project_names[bucket] = None
        facts["project"] = ctx.project_names[bucket]
    ctx.lesson_facts[lesson] = facts or None
    return ctx.lesson_facts[lesson]


def _lesson_words(home: Path, lesson: str, ctx: "_Ctx | None" = None) -> str | None:
    """Compatibility view for callers that only need the label."""
    display = _lesson_display(home, lesson, ctx)
    return str(display["display_title"]) if display and display["display_title"] else None


def _src_runs(home: Path, ctx: "_Ctx") -> list[dict]:
    """Decided items from the committed run manifests (``cases/runs/*.json``)
    completed in the window: one digest per run, and one item per
    ``attention_effects`` row that changed an always-loaded line or turned
    on a hook, whichever runner wrote it (answer 5). S-245: a row that
    changed a path-scoped rules file or a project's file is its own item,
    ``decided.instruction-line``, naming the file and who loads it."""
    from . import effects as effects_mod  # deferred: effects reaches ledger_ops

    def lookup(lesson: str) -> dict | None:
        return _lesson_facts(home, lesson, ctx)

    out: list[dict] = []
    runs_dir = home / "cases" / "runs"
    try:
        paths = sorted(runs_dir.glob("*.json"))
    except OSError:
        return out
    for path in paths:
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(manifest, dict):
            continue
        actor = manifest.get("actor")
        run_id = str(manifest.get("run_id") or path.stem)
        if actor == "steward":
            done_at = manifest.get("completed_at")
            if not done_at:
                continue
        elif actor == "overseer":
            if manifest.get("status") not in ("complete", "closed"):
                continue
            done_at = (
                manifest.get("progress_at") or manifest.get("last_attempt_at")
                or manifest.get("started")
            )
        else:
            continue
        if not ctx.all_items and not _within(done_at, DECIDED_WINDOW_DAYS, ctx.now):
            continue
        day = str(done_at)[:10]
        raw_decided = manifest.get("decided")
        decided: list[Any] = raw_decided if isinstance(raw_decided, list) else []
        # Gate r1 MAJOR 1: the run's cases hold the reasoning ("why was this
        # decided?"), so they lead; the packet expands each case into its
        # lessons and statements, and the decided lessons follow, deduped.
        recipes = manifest.get("cases")
        run_cases = [
            str(c) for c in (recipes if isinstance(recipes, dict) else {})
            if isinstance(c, str) and c.startswith("case-")
        ]
        # Humane UI lane 3 (proposal §4, §10; gate r1 MAJOR 2): titles in
        # words, never "lesson(s)" or a bare ISO date. A nightly review
        # counts its decisions -- the run's cases, one per decision line on
        # the page, so the title and the page's split always agree; a run
        # recorded without cases counts its decided lessons.
        if actor == "steward":
            day_text = day_words(_local_day(done_at) or day)
            title = (f"Nightly review, {day_text}: {plural(len(run_cases), 'decision')}"
                     if run_cases else
                     f"Nightly review, {day_text}: {plural(len(decided), 'lesson')} decided")
            kind = "decided.steward-run"
        else:
            title = f"Weekly report, {day_words(str(manifest.get('week') or day))}"
            kind = "decided.overseer-run"
        refs = list(dict.fromkeys([*run_cases, *(str(d) for d in decided)]))
        out.append(_new_item(
            kind, run_id, title=title, since=manifest.get("started_at") or manifest.get("started"),
            updated_at=str(done_at), by=str(actor), run=run_id,
            report=str(manifest.get("date") or manifest.get("week") or "") or None,
            refs=refs[:50],
            decided={"what": title, "by": actor, "at": done_at,
                     "because": None, "changes_now": None},
            manifest_path=str(path),
        ))
        effects = manifest.get("attention_effects")
        origins = _effect_cases(manifest) if effects else {}
        # One decision can change several lines: its item (the subject is the
        # case) names every one of them.
        lines: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for effect in effects if isinstance(effects, list) else []:
            if not isinstance(effect, dict) or not isinstance(effect.get("lesson"), str):
                continue
            lesson = effect["lesson"]
            at = str(effect.get("at") or done_at)
            matches = origins.get((lesson, str(effect.get("verb"))), set())
            case_id = effect.get("case") or (next(iter(matches)) if len(matches) == 1 else None)
            lesson_title = _lesson_display(home, lesson, ctx)
            about = lesson_title["display_title"] if lesson_title else None
            if effect.get("hook_activated"):
                hook = _hook_kind_words(lookup(lesson))
                out.append(_new_item(
                    "decided.hook-activated", f"{lesson}@{at}",
                    title=(f"The {actor} turned on {hook}: {about}" if about
                           else f"The {actor} turned on {hook} for {lesson}"),
                    since=at, by=str(actor),
                    run=run_id, refs=[lesson, *([case_id] if case_id else [])],
                    meanwhile=("The hook is registered for every new Claude Code session; it "
                               "runs only on the tool calls it matches."),
                    decided={"what": (f"turned on the hook for this lesson: {about}" if about
                                     else f"turned on the hook compiled from {lesson}"),
                             "by": actor,
                             "at": at, "because": None, "changes_now": "the hook runs on matching tool calls"},
                    lesson=lesson, case=case_id, lesson_title=lesson_title,
                ))
            # S-245: the line's file decides the wording. Only the user's
            # own CLAUDE.md is "a line every session loads"; a path-scoped
            # rules file or a project's file is named as what it is (an
            # older row's stored flag is read again, effects.row_*).
            line = {
                "lesson": lesson, "about": about, "at": at, "case": case_id,
                "lesson_title": lesson_title, "did": f"{effect.get('verb')} {lesson}",
            }
            if effects_mod.row_always_loaded(home, effect, lookup):
                lines.setdefault(("decided.always-loaded", case_id or lesson), []).append({
                    **line, "what": "a line every session loads",
                    "meanwhile": "The line is in your CLAUDE.md, which every new session loads.",
                    "changes_now": "every new session loads it",
                })
                continue
            place = effects_mod.row_some_sessions(home, effect, lookup)
            if place is not None:
                where = effects_mod.placement_words(place)
                if place.get("class") == "rules":
                    what = (f"a rule in the rules file {place['topic']}" if place.get("topic")
                            else "a path-scoped rule")
                    changes_now = "a session loads it only when it reads a file the rule names"
                else:
                    name = "CLAUDE.local.md" if place.get("local") else "CLAUDE.md"
                    what = (f"a line in the {place['project']} project's {name}"
                            if place.get("project") else f"a line in a project's {name}")
                    changes_now = "only new sessions in that project load it"
                lines.setdefault(("decided.instruction-line", case_id or lesson), []).append({
                    **line, "what": what, "changes_now": changes_now, "placement": place,
                    "meanwhile": f"The line is in {where}; it is not loaded in every session.",
                })
        out.extend(_lines_item(kind, subject, rows, actor=str(actor), run_id=run_id)
                   for (kind, subject), rows in lines.items())
    return out


def _lines_item(
    kind: str, subject: str, rows: list[dict[str, Any]], *, actor: str, run_id: str
) -> dict[str, Any]:
    """The one item for the instruction lines (*rows*, in the order they were
    applied) that one decision changed."""
    first = rows[0]
    updated_at = max(r["at"] for r in rows)
    rows = list({(r["lesson"], r["what"]): r for r in rows}.values())
    if len(rows) == 1:
        title = (f"The {actor} changed {first['what']}: {first['about']}" if first["about"]
                 else f"The {actor} changed {first['what']} ({first['lesson']})")
    elif kind == "decided.always-loaded":
        title = (f"The {actor} changed {len(rows)} lines every session loads: "
                 + "; ".join(r["about"] or r["lesson"] for r in rows))
    else:
        title = (f"The {actor} changed {len(rows)} instruction lines: "
                 + "; ".join(f"{r['what']}: {r['about'] or r['lesson']}" for r in rows))

    def each(key: str) -> str:
        return " ".join(dict.fromkeys(r[key] for r in rows))

    return _new_item(
        kind, subject, title=title, since=first["at"], updated_at=updated_at,
        by=actor, run=run_id,
        refs=list(dict.fromkeys([*(r["lesson"] for r in rows),
                                 *([first["case"]] if first["case"] else [])])),
        meanwhile=each("meanwhile"),
        decided={"what": "; ".join(dict.fromkeys(r["did"] for r in rows)), "by": actor,
                 "at": first["at"], "because": None,
                 "changes_now": "; ".join(dict.fromkeys(r["changes_now"] for r in rows))},
        lesson=first["lesson"], case=first["case"],
        # The one lesson's label, which a list may show in place of the
        # title: none when the title names several.
        lesson_title=first["lesson_title"] if len(rows) == 1 else None,
        **({"placement": first["placement"]} if "placement" in first else {}),
    )


def _hook_kind_words(facts: dict | None) -> str:
    """S-245: what kind of hook a lesson's is, in words: "a warning hook"
    (it lets the call run and warns), "a blocking hook" (it denies the
    call; a hook block that names no mode is a deny guard), or "a hook"
    when the lesson's file does not say it is placed as a hook."""
    if not facts or facts.get("destination") != "hook":
        return "a hook"
    return "a warning hook" if facts.get("hook_mode") == "warn" else "a blocking hook"


def _src_grant_uses(home: Path, ctx: "_Ctx") -> list[dict]:
    from . import grant_uses

    out: list[dict] = []
    for row in grant_uses.read(home):
        at = row.get("at")
        if not ctx.all_items and not _within(at, DECIDED_WINDOW_DAYS, ctx.now):
            continue
        verb = str(row.get("verb") or "")
        args = [str(a) for a in row.get("args") or []]
        undo = _grant_use_undo(row)
        item = _new_item(
            "decided.grant-use", str(row["id"]),
            title=f"An agent ran `self-learn {verb} {' '.join(args)}`".rstrip() + " in your name",
            since=at, by="agent", refs=[r for r in (row.get("statement"), row.get("proof")) if r],
            meanwhile=_first_line(row.get("note"), 300) or None,
            decided={"what": f"self-learn {verb} {' '.join(args)}".strip(), "by": "agent",
                     "at": at, "because": row.get("note"), "changes_now": None},
            grant_use=row, undo_verb=undo,
        )
        if undo is None:
            item["undo"] = None
        out.append(item)
    return out


def _grant_use_undo(row: dict) -> list[str] | None:
    """The inverse verb of a grant use (§3.4.6), as argv after
    ``self-learn``; ``None`` when it has none."""
    verb = row.get("verb")
    args = [str(a) for a in row.get("args") or []]
    prior = row.get("prior")
    if verb == "host add" and args:
        return ["host", "remove", args[0], *(["--skills-root"] if "--skills-root" in args else
                                              ["--project"])]
    if verb == "host set-mode" and args and isinstance(prior, dict) and prior.get("mode"):
        return ["host", "set-mode", args[0], str(prior["mode"]),
                f"--{prior.get('kind') or 'project'}"]
    if verb in ("config set", "config unset") and args:
        if prior is None:
            return ["config", "unset", args[0]]
        return ["config", "set", args[0], "--", str(prior)]
    if verb == "skill write" and args:
        return ["skill", "retire", args[0]]
    return None


def _registration_snapshot_path(home: Path) -> Path:
    return cache_dir(home) / "attention" / "registrations.json"


def _write_registration_snapshot(home: Path, known: dict[str, str | None]) -> None:
    """``<cache>/attention/registrations.json``: the plain registrations
    seen before and when each first appeared (hosts.yaml has no times, and
    this reader runs no git). Cache only, never ledger truth."""
    target = _registration_snapshot_path(home)
    target.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(target, json.dumps({"known": known}, sort_keys=True) + "\n", fsync=False)


def _src_registrations(home: Path, ctx: "_Ctx") -> list[dict]:
    """``decided.registration``: a plain registration that appeared since
    the inbox last looked. The first read only learns what is there."""
    from . import hosts

    try:
        registry = hosts.load_hosts(home)
    except Exception:  # noqa: BLE001 -- an unreadable registry is no items here
        return []
    current: list[tuple[str, str]] = []
    for path in registry.projects:
        try:
            if hosts.host_mode(home, path, registration="project") == "plain":
                current.append(("project", str(path)))
        except Exception:  # noqa: BLE001
            continue
    if registry.skills_root is not None:
        try:
            if hosts.host_mode(home, registry.skills_root, registration="skills-root") == "plain":
                current.append(("skills-root", str(registry.skills_root)))
        except Exception:  # noqa: BLE001
            pass
    try:
        data = json.loads(_registration_snapshot_path(home).read_text("utf-8"))
        known = data.get("known") if isinstance(data, dict) else None
        known = dict(known) if isinstance(known, dict) else None
    except (OSError, ValueError):
        known = None
    first_read = known is None
    known = known or {}
    changed = False
    now = _iso(ctx.now)
    for kind, path in current:
        key = f"{kind}:{path}"
        if key not in known:
            known[key] = None if first_read else now
            changed = True
    # Fix round 1: the first read records that it has looked even when it
    # found no plain registration, or the first one made after it would be
    # "learned" by the next read instead of shown.
    if changed or first_read:
        try:
            _write_registration_snapshot(home, known)
        except OSError:
            pass
    agent_added = {
        str((row.get("args") or [""])[0]) for row in ctx.grant_uses if row.get("verb") == "host add"
    }
    # Older undo receipts have no registration payload, but the observation
    # snapshot still binds the original item to its path, kind and time.
    for key, at in known.items():
        kind, _, path = key.partition(":")
        if not at or (kind, path) in current or kind not in {"skills-root", "project"}:
            continue
        old_id = item_id("decided.registration", f"{path}@{at}")
        if _conversation(home, old_id)[1]:
            current.append((kind, path))
    out: list[dict] = []
    for kind, path in current:
        at = known.get(f"{kind}:{path}")
        if at is None or path in agent_added:
            continue
        if not ctx.all_items and not _within(at, DECIDED_WINDOW_DAYS, ctx.now):
            continue
        # Gate r1 MINOR 5: who made the registration is unknown here (no
        # grant-use row names it; hosts.yaml keeps no actor and the reader
        # runs no git), and it may well be the person's own `host add` in
        # their terminal. So the item names no actor: the source is the
        # code that noticed it, never "the overseer decided it for you".
        out.append(_new_item(
            "decided.registration", f"{path}@{at}",
            title=f"{path} is now registered as a plain {kind} host", since=at, by="code",
            meanwhile="self-learn writes its lines there uncommitted and never commits or pushes.",
            decided={"what": f"{path} became a plain {kind} host", "by": "code", "at": at,
                     "because": ("self-learn noticed the new registration; no record says who "
                                 "made it (an agent's registration under your grant shows as "
                                 "its own item), so it may have been you, in your own terminal"),
                     "changes_now": "lessons can compile into it"},
            registration={"kind": kind, "path": path},
        ))
    return out


#: The past tense each skill event reads as in a title ("The overseer wrote
#: the skill X"); the event names themselves stay as the registry has them.
_SKILL_VERB = {"written": "wrote", "updated": "updated", "retired": "retired", "renamed": "renamed"}


def _src_skills(home: Path, ctx: "_Ctx") -> list[dict]:
    from . import skill_registry

    try:
        registry = skill_registry.load(home)
    except Exception:  # noqa: BLE001
        return []
    skills = getattr(registry, "skills", None)
    out: list[dict] = []
    for name, row in (skills or {}).items():
        if not isinstance(row, dict):
            continue
        events: list[tuple[str, dict]] = []
        created = row.get("created")
        if isinstance(created, dict):
            events.append(("written", created))
        last, renamed = row.get("last_write"), row.get("renamed")
        if (
            renamed is None and row.get("renamed_from") and isinstance(last, dict)
            and isinstance(created, dict) and last.get("at") != created.get("at")  # a rename keeps `created`
            and (ctx.all_items or _within(last.get("at"), DECIDED_WINDOW_DAYS, ctx.now))
        ):
            # A row renamed before the rename left its own stamp.
            from . import skill_writer

            if skill_writer.last_write_was_rename(home, name):
                renamed = {**last, "from": row["renamed_from"][-1]}
        own = {s.get("at") for s in (created, renamed) if isinstance(s, dict)}
        if isinstance(last, dict) and isinstance(created, dict) and last.get("at") not in own:
            events.append(("updated", last))
        if isinstance(row.get("retired"), dict):
            events.append(("retired", row["retired"]))
        if isinstance(renamed, dict):
            events.append(("renamed", renamed))
        for action, stamp in events:
            by = stamp.get("by")
            at = stamp.get("at")
            if by not in ("overseer", "agent"):
                continue
            if not ctx.all_items and not _within(at, DECIDED_WINDOW_DAYS, ctx.now):
                continue
            undo_verb = (
                None if row.get("status") != "live"
                else ["skill", "retire", str(name)] if action == "written"
                else ["skill", "rename", str(name), str(stamp["from"])] if action == "renamed"
                else None
            )
            item = _new_item(
                "decided.skill", f"{name}:{action}@{at}",
                title=f"The {by} {_SKILL_VERB[action]} the skill {name}", since=at, by=str(by),
                refs=[r for r in (stamp.get("case"),) if isinstance(r, str)],
                decided={"what": f"{_SKILL_VERB[action].capitalize()} the skill {name}", "by": by, "at": at,
                         "because": None, "changes_now": None},
                undo_verb=undo_verb,
            )
            if undo_verb is None:
                item["undo"] = None
            out.append(item)
    return out


def _src_notices(home: Path, ctx: "_Ctx") -> list[dict]:
    from . import notices

    out: list[dict] = []
    for notice in notices.all_notices(home):
        if not notices.is_live(notice, ctx.now):
            continue
        out.append(_new_item(
            "decided.notice", notice.id,
            title=f"Handed to the next agent in {Path(notice.project).name}: "
            f"{_first_line(notice.text, 120)}",
            since=notice.created_at, by="overseer" if notice.source == "overseer" else "code",
            run=notice.run, refs=[r for r in (notice.case,) if r],
            meanwhile="An agent working in that project carries it out; you need do nothing.",
            decided={"what": notice.text, "by": notice.source, "at": notice.created_at,
                     "because": None, "changes_now": None},
        ))
    return out


def _src_ledger_paths(home: Path, ctx: "_Ctx") -> list[dict]:
    """``decided.ledger-paths``: the steward's latest dispatch refused over
    unexplained ledger paths, and no later run completed."""
    rows = [r for r in _tail_jsonl(ctx.cache / "steward" / "journal.jsonl") if not r.get("dry_run")]
    latest: dict | None = None
    for row in rows:
        if row.get("status") == "dirty-refused" and isinstance(row.get("paths"), list):
            latest = row
        elif (latest is not None and "decided" in row and _steward_closing(row)[0]
              and str(row.get("ts") or "") > str(latest.get("ts") or "")):
            latest = None
    if latest is None:
        return []
    paths = sorted(str(p) for p in latest["paths"])
    digest = hashlib.sha256("\n".join(paths).encode("utf-8")).hexdigest()[:12]
    return [_new_item(
        "decided.ledger-paths", digest,
        title=f"{len(paths)} ledger file(s) changed outside self-learn; the steward waited",
        since=latest.get("ts"), by="steward",
        meanwhile="The steward skips the affected lessons until the paths are committed or "
        "removed; an agent can inspect them.",
        decided={"what": "held the dispatch over unexplained ledger paths", "by": "steward",
                 "at": latest.get("ts"), "because": _first_line(latest.get("error"), 300),
                 "changes_now": None},
        facts=[{"label": "paths", "value": paths}],
    )]


# ------------------------------------------------------------------ assembly


@dataclass
class _Ctx:
    home: Path
    cache: Path
    now: datetime
    all_items: bool
    statements: list[dict]
    choices: list[dict]
    outcomes: list[dict]
    withdrawn: list[dict]
    grant_uses: list[dict]
    holds: list[dict] = field(default_factory=list)
    partial: list[str] = field(default_factory=list)
    #: Filled on first use by `_lesson_display`, for this one read.
    lesson_paths: dict[str, Path] | None = None
    lesson_titles: dict[str, dict[str, str | int] | None] = field(default_factory=dict)
    #: S-245: each named lesson's text, kept by `_lesson_display`'s one
    #: read, and the placement facts read from it (`_lesson_facts`).
    lesson_texts: dict[str, str] = field(default_factory=dict)
    lesson_facts: dict[str, dict | None] = field(default_factory=dict)
    project_names: dict[Path, str | None] = field(default_factory=dict)


def _timed(ctx: _Ctx, name: str, fn: Callable[[Path, _Ctx], list[dict]]) -> list[dict]:
    """One source, timed: a source slower than its budget keeps its items
    but marks them ``partial: true`` and is named in ``ctx.partial``."""
    started = time.monotonic()
    items = fn(ctx.home, ctx)
    if time.monotonic() - started > SOURCE_BUDGET_SECS:
        ctx.partial.append(name)
        for item in items:
            item["partial"] = True
    return items


def _class_overrides(home: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for kind in settings.ATTENTION_CODE_KINDS:
        name = f"attention.class.{settings.attention_kind_key(kind)}"
        try:
            value, _source = settings.resolve_setting(home, settings.by_name(name))
        except Exception:  # noqa: BLE001 -- an unreadable config keeps the table's class
            continue
        if isinstance(value, str) and value != "table":
            out[kind] = value
    return out


def _apply_override(item: dict, wanted: str) -> dict | None:
    """``attention.class.<kind-key>`` on one item (§4.2): ``silent`` hides
    it; ``needs-you`` on a decided kind shows it under needs-you with
    ``because: null``; ``decided`` on a needs-you kind makes it decided and
    unflagged."""
    if wanted == "silent":
        return None
    if wanted == item["class"] or item["class"] == "approved":
        return item
    out = dict(item)
    if wanted == "needs-you":
        out["class"] = "needs-you"
        out["because"] = None
    elif wanted == "decided":
        out["class"] = "decided"
        out["flagged"] = False
    return out


#: Walk fixes, item 5: what a decided item changes now once the person
#: undid it (its transcript's last undo/redo row is an undo), so the page's
#: "What it changes now" says so instead of describing the undone act.
UNDONE_NOW = {
    "decided.hook-activated": ("Nothing now: you turned the hook off, so it does not run in new "
                               "sessions. Turn it back on below if you want it again."),
    "decided.registration": ("Nothing now: you removed the registration, so self-learn writes "
                             "nothing into that repository."),
    "decided.grant-use": "Nothing now: you undid what the agent did under your grant.",
    "decided.skill": "Nothing now: you undid the change to the skill.",
}
UNDONE_NOW_DEFAULT = "Nothing now: you undid it."


def _conversation(home: Path, item_id_: str) -> tuple[dict, bool]:
    """The item's conversation summary (§4.1 `conversation`) and whether a
    redo is what its undo offers next: its transcript's last undo/redo row
    is an undo (§4.1 `undo.redo`). Before the integration of 2026-10-31c
    `undo.redo` was always false."""
    from . import workspace

    try:
        rows = workspace.rows(home, item_id_)
    except Exception:  # noqa: BLE001
        return {"turns": 0, "last_at": None}, False
    turns = sum(1 for r in rows if r.get("role") == "user" and r.get("kind") == "question")
    last = max((str(r.get("at") or "") for r in rows if r.get("kind") != "header"), default="")
    acts = [r.get("kind") for r in rows if r.get("kind") in ("undo", "redo")]
    return {"turns": turns, "last_at": last or None}, bool(acts) and acts[-1] == "undo"


def _configured_item(item: dict, overrides: dict) -> dict | None:
    wanted = overrides.get(item["kind"])
    if wanted is None or item["kind"].startswith("ask."):
        return item
    return _apply_override(item, wanted)


def question_items(home: Path) -> list[dict]:
    """All question bindings and successors, regardless of the Inbox display window."""
    ctx = _Ctx(home, cache_dir(home), _now(), True, _statements(home), _choices(home),
               _outcomes(home), _withdrawn(home), [])
    overrides = _class_overrides(home)
    return [configured for item in _src_asks(home, ctx) + _src_withdrawn(home, ctx)
            if (configured := _configured_item(item, overrides)) is not None]


def collect(home: Path | str, *, all_items: bool = False) -> list[dict]:
    """Every item, with its private ``_`` fields, unsorted and with ``seen``
    filled. Raises on a source that fails outright (the reader's error)."""
    from . import grant_uses

    home = Path(home)
    now = _now()
    ctx = _Ctx(
        home=home, cache=cache_dir(home), now=now, all_items=all_items,
        statements=_statements(home), choices=_choices(home), outcomes=_outcomes(home),
        withdrawn=_withdrawn(home), grant_uses=grant_uses.read(home),
    )
    items: list[dict] = []
    ctx.holds = _timed(ctx, "holds", _src_holds)
    items += ctx.holds
    for name, fn in (
        ("broken", _src_broken), ("asks", _src_asks), ("withdrawn", _src_withdrawn),
        ("tampered", _src_tampered), ("runs", _src_runs), ("grant-uses", _src_grant_uses),
        ("host-refusals", _src_host_refusals),
        ("registrations", _src_registrations), ("skills", _src_skills),
        ("notices", _src_notices), ("ledger-paths", _src_ledger_paths),
    ):
        items += _timed(ctx, name, fn)
    overrides = _class_overrides(home)
    seen = _read_seen(home)
    out: list[dict] = []
    ids: set[str] = set()
    for item in items:
        if item["id"] in ids:
            continue
        item = _configured_item(item, overrides)
        if item is None:
            continue
        ids.add(item["id"])
        seen_at = seen.get(item["id"])
        item["seen"] = seen_at is not None and seen_at >= str(item.get("updated_at") or "")
        item["conversation"], redo = _conversation(home, item["id"])
        if isinstance(item.get("undo"), dict):
            item["undo"] = {**item["undo"], "redo": redo}
            if redo:
                undone = UNDONE_NOW.get(item["kind"], UNDONE_NOW_DEFAULT)
                item["meanwhile"] = undone
                if isinstance(item.get("_decided"), dict):
                    item["_decided"] = {**item["_decided"], "changes_now": undone}
        out.append(item)
    return out


def _sort_key(item: dict) -> tuple:
    klass = item["class"]
    since = str(item.get("since") or "")
    if klass == "needs-you":
        because = item.get("because")
        rank = KEY_ORDER.index(because) if because in KEY_ORDER else len(KEY_ORDER)
        return (0, rank, since)
    if klass == "approved":
        return (1, 0, since)
    group = 2 if (not item["seen"] and item["flagged"]) else 3 if not item["seen"] else 4
    # Newest first within a decided group: invert the timestamp's order.
    updated = str(item.get("updated_at") or "")
    return (group, 0, "".join(chr(0x10FFFF - ord(c)) for c in updated))


def _tooltip(items: list[dict], counts: dict[str, int]) -> str:
    needs = [i for i in items if i["class"] == "needs-you"]
    parts: list[str] = []
    if needs:
        words = list(dict.fromkeys(
            KEY_WORDS.get(str(i.get("because")), "something only you can do") for i in needs
        ))
        parts.append(f"{len(needs)} need{'s' if len(needs) == 1 else ''} you ({'; '.join(words)})")
    if counts["new"]:
        parts.append(f"{counts['new']} new")
    if counts["approved"]:
        parts.append(f"{counts['approved']} being carried out")
    return "self-learn: " + (" · ".join(parts) if parts else "nothing needs you")


def public(item: dict) -> dict:
    """*item* without its private fields: the §4.1 object."""
    return {k: v for k, v in item.items() if not k.startswith("_")}


def read(home: Path | str, *, all_items: bool = False) -> dict:
    """The ``self-learn attention --json`` document (contract §4.1). Never
    raises: a failed reader gives ``state: broken``, ``error`` set and no
    items."""
    return read_with_items(home, all_items=all_items)[0]


def read_with_items(home: Path | str, *, all_items: bool = False) -> tuple[dict, list[dict]]:
    """:func:`read`'s document and the items it was made from, as
    :func:`collect` gave them (private fields kept, before the list's own
    window and order; ``[]`` when the reader failed). For the host
    service's ``inbox-item`` read (02 §3a.10b), which builds an item's
    packet from the same items instead of reading the inbox a second time:
    a packet's item, the open ``conflict.case-tampered`` items and the
    holds come from sources that apply no window, so they are the same
    here as in ``collect(all_items=True)``. Never raises."""
    home = Path(home)
    generated = _iso(_now())
    try:
        directory = str(cache_dir(home))
    except Exception:  # noqa: BLE001
        directory = None
    try:
        collected = collect(home, all_items=all_items)
    except Exception as exc:  # noqa: BLE001 -- the reader's failure is the broken state
        return {
            "version": VERSION, "generated_at": generated, "cache_dir": directory,
            "state": "broken",
            "counts": {"needs_you": 0, "new": 0, "decided_unseen": 0, "approved": 0},
            "tooltip": f"self-learn: the inbox could not be read ({type(exc).__name__})",
            "error": f"{type(exc).__name__}: {exc}", "items": [],
        }, []
    items = list(collected)
    now = _now()
    if not all_items:
        items = [
            i for i in items
            if i["class"] != "decided" or _within(i.get("updated_at"), DECIDED_WINDOW_DAYS, now)
        ]
    items.sort(key=_sort_key)
    counts = {
        "needs_you": sum(1 for i in items if i["class"] == "needs-you"),
        "new": sum(1 for i in items if i["class"] == "decided" and i["flagged"] and not i["seen"]),
        "decided_unseen": sum(1 for i in items if i["class"] == "decided" and not i["seen"]),
        "approved": sum(1 for i in items if i["class"] == "approved"),
    }
    if any(i["kind"].startswith("broken.") and i["class"] == "needs-you" for i in items):
        state = "broken"
    elif counts["needs_you"]:
        state = "needs-you"
    elif counts["new"]:
        state = "new"
    else:
        state = "idle"
    return {
        "version": VERSION, "generated_at": generated, "cache_dir": directory,
        "state": state, "counts": counts, "tooltip": _tooltip(items, counts), "error": None,
        "items": [public(i) for i in items],
    }, collected


def find(home: Path | str, wanted: str) -> dict | None:
    """The item *wanted* (any class, any age) with its private fields, or
    ``None``."""
    for item in collect(home, all_items=True):
        if item["id"] == wanted:
            return item
    return None
