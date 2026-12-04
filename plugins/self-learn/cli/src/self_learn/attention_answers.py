"""What the person's answer in the inbox does (attention round, design r2
§3.4; contracts §4.4, §4.6).

The verbs the inbox's buttons and reply box run, and their library halves:

* :func:`answer` (``self-learn attention answer``): an option click, words
  typed in the reply box, an agent's draft sent from the page, or (from an
  agent's shell) the person's words relayed with the transcript line they
  were typed on. Every form is recorded honestly (§3.4.1): typed words are a
  statement citing the item's workspace transcript row (``workspace:<id>#T<n>``);
  a click, an agent draft (sent as is or edited) and a reply that holds 40
  or more characters of the agent's own text are **choices**
  (``attention/choices.jsonl``), never the person's words. Only a click on
  an option whose ``effect`` is ``approve`` approves a plan (critique 1).
* :func:`run` (``attention run``): an approved plan is carried out by an
  interactive Claude Code session in a terminal the person can see, launched
  with ``systemd-run --user`` and handed :data:`RUN_BRIEF`. Never from an
  agent's shell, never when the session would bill money.
* :func:`fix` (``attention fix``): "Restart self-learn" on a ``broken.host``
  item: ``systemctl --user reset-failed`` then ``restart`` of
  ``self-learn-host.service`` only.
* :func:`stop` (``attention stop``, follow-ups 2): "Stop it" on approved
  work a session claimed in the terminal the page opened: stops that unit
  and clears the claim, so the person can change their answer.
* :func:`claim` / :func:`done` (``attention claim|done``): the carrying-out
  session's own verbs.
* :func:`undo` (``attention undo [--redo]``): the one-step inverse of a
  decided item (§3.4.6).

Agent shells (``settings.agent_caller()``) are held to §3.4.1's Trust rules:
nothing an agent's shell records may read as the person's own act.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import time
import uuid
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from . import attention, attribution, cases, consent, gitops, intents, settings, statements, workspace
from . import report_answers
from .primitives import chrono, fsops, locks

__all__ = [
    "AnswerError",
    "AnswerResult",
    "PASTE_MATCH_CHARS",
    "RAN_SUDO_OPTION",
    "RUN_BRIEF",
    "RunResult",
    "answer",
    "append_outcome",
    "billing_route",
    "claim",
    "done",
    "fix",
    "outcomes_path",
    "preview",
    "recorded_as_words",
    "redo_offered",
    "resolve_terminal",
    "run",
    "stop",
    "undo",
]

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_UNKNOWN = 2
EXIT_REFUSED = 3
EXIT_MONEY = 4
EXIT_NO_TERMINAL = 5
EXIT_HELD = 10
EXIT_USAGE = 64

#: §3.4.1: a reply holding a whitespace-normalised run of this many
#: characters that also appears in one of the item's agent rows is the
#: agent's draft, edited and sent by the person (critique 21).
PASTE_MATCH_CHARS = 40
#: The "I ran it" button on an ``awaiting-sudo`` item, sent as an option.
RAN_SUDO_OPTION = "opt-ran-sudo"
RAN_SUDO_LABEL = "I ran it"
#: The unit name prefix of a launched session (``self-learn-run-<12 hex>``).
RUN_UNIT_PREFIX = attention.RUN_UNIT_PREFIX
LAUNCH_TIMEOUT_SECS = 10
FIX_TIMEOUT_SECS = 10
STOP_TIMEOUT_SECS = 10
HOST_UNIT = attention.HOST_UNIT
#: §3.4.7's terminal fallbacks, in order: the binary and the argv that
#: follows it before the command.
TERMINAL_FALLBACKS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("alacritty", ("-e",)),
    ("ghostty", ("-e",)),
    ("kitty", ()),
    ("foot", ()),
    ("wezterm", ("start", "--")),
)

#: §3.4.7, frozen. ``{id}`` is the approved item's id, ``{title}`` its title.
RUN_BRIEF = """\
self-learn: the user approved this change in self-learn's inbox ({id}, "{title}") and opened this session to carry it out. They can see this terminal.
1. Claim it: self-learn attention claim {id} --session "$CLAUDE_CODE_SESSION_ID"
2. Read the plan: self-learn attention packet {id} --json   (its checks, steps, files and the user's conditions)
3. Run every check first. If any check fails, change nothing and run:
   self-learn attention done {id} --failed --session "$CLAUDE_CODE_SESSION_ID" --note "<what you found>"
4. Never run sudo. Any sudo steps were the user's, and they are already done.
5. Carry out the steps, honouring the user's conditions. If a step fails, stop and report it with --failed as in 3.
6. When finished: self-learn attention done {id} --session "$CLAUDE_CODE_SESSION_ID" --note "<what you did>"
"""

_TRANSCRIPT_REF_RE = re.compile(r"^transcript:.+#L\d+$")
_OWN_SESSION_ENV = "CLAUDE_CODE_SESSION_ID"
#: Decided kinds with a one-click inverse (§3.4.6).
UNDO_KINDS = frozenset({
    "decided.hook-activated", "decided.registration", "decided.skill", "decided.grant-use",
    "decided.withdrawn",
})


class AnswerError(Exception):
    """A verb here refused; nothing was recorded unless the message says so."""

    def __init__(self, message: str, exit_code: int) -> None:
        super().__init__(message)
        self.exit_code = exit_code


@dataclass
class AnswerResult:
    """What :func:`answer` recorded (the ``--json`` object, §4.6)."""

    item: str
    statement: str | None = None
    choice: str | None = None
    state: str | None = None
    transcript_row: int | None = None
    run: dict[str, Any] | None = None
    recorded_as: str = ""
    warnings: list[str] = field(default_factory=list)
    registration: str | None = None

    receipt: dict | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "item": self.item, "statement": self.statement, "choice": self.choice,
            "state": self.state, "transcript_row": self.transcript_row, "run": self.run,
            "recorded_as": self.recorded_as, "warnings": list(self.warnings),
            "registration": self.registration, "receipt": self.receipt,
        }


@dataclass
class RunResult:
    """What :func:`run` did: its exit code and the sentence for the page."""

    exit: int
    message: str
    unit: str | None = None
    brief: str | None = None
    argv: list[str] | None = None
    #: Follow-ups 2 (gap 3): the command a person runs in a terminal of
    #: their own when none was found (exit 5), alone, so a page copies it
    #: without parsing :attr:`message`; ``None`` otherwise.
    command: str | None = None
    #: Walk fixes gate r1 F4: the terminal launched for this approval is
    #: still open (its unit is active), so no second one was opened.
    already_open: bool = False

    def to_json(self) -> dict[str, Any]:
        """``attention run --json`` and the answer verb's ``run``:
        ``{exit, message, command, brief}``, plus ``already_open: true``
        only when this approval's terminal is still open (gate r1 F4)."""
        out: dict[str, Any] = {"exit": self.exit, "message": self.message,
                               "command": self.command, "brief": self.brief}
        if self.already_open:
            out["already_open"] = True
        return out


# ------------------------------------------------------------------ helpers


def _agent() -> bool:
    return settings.agent_caller()


def _actor() -> str:
    """Who is acting: ``agent`` in an agent's shell, else ``human`` (the
    page's verb runner runs in the person's UI service)."""
    return "agent" if _agent() else "human"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _norm(text: str) -> str:
    return " ".join(text.split())


def _cache(home: Path) -> Path:
    return attention.cache_dir(home)


def _ledger_stopped(home: Path) -> bool:
    """Whether a ledger write stopped half-way (an intent marked STOPPED):
    every ledger write is refused until it is cleared, so an answer is
    refused before anything is written (exit 10) rather than half-kept."""
    folder = home / ".intents"
    try:
        paths = sorted(folder.glob("*.json")) if folder.is_dir() else []
    except OSError:
        return False
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("stopped"), dict):
            return True
    return False


def _held() -> AnswerError:
    return AnswerError(
        "a ledger write stopped half-way and is not repaired yet, so nothing can be recorded "
        "now; nothing was written (the inbox's 'self-learn is broken' item says what to do)",
        EXIT_HELD,
    )


def outcomes_path(home: Path | str) -> Path:
    return Path(home) / "attention" / "outcomes.jsonl"


def _ensure_outcome_committed(home: Path, row: dict) -> None:
    """Recover an older writer's lone uncommitted receipt on an exact retry."""
    target = outcomes_path(home)
    with intents.ledger_write(home) as recovered:
        intents.announce_recovered(recovered)
        if not gitops.paths_dirty(home, target):
            return
        rel = target.relative_to(home).as_posix()
        tracked = gitops._git_ok(home, "ls-tree", "HEAD", "--", rel).stdout.strip()
        committed = intents._head_show(home, rel) if tracked else b""
        if committed is None:
            raise AnswerError("could not verify committed attention outcomes", EXIT_REFUSED)
        for line in committed.splitlines():
            try:
                if json.loads(line) == row:
                    return
            except ValueError:
                continue
        try:
            owner = json.loads(_claim_path(home, row["item"]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            owner = None
        legacy_fields = {"id", "at", "item", "subject", "result", "note", "session", "by"}
        if (row.keys() != legacy_fields or not re.fullmatch(r"out-[0-9a-f]{8}", str(row.get("id")))
                or row.get("by") not in ("human", "agent") or workspace.secret_rule(row["note"])):
            raise AnswerError("the uncommitted row is not a recoverable completion", EXIT_REFUSED)
        if committed and not committed.endswith(b"\n"):
            committed += b"\n"
        receipt = (json.dumps(row, sort_keys=True) + "\n").encode("utf-8")
        if (not isinstance(owner, dict) or owner.get("session") != row["session"]
                or target.read_bytes() != committed + receipt):
            raise AnswerError("the completion has uncommitted edits outside this receipt", EXIT_REFUSED)
        subject = f"self-learn: attention outcome {row['id']} ({row['result']} on {row['item']})"
        intent = intents.begin(home, "attention-outcome", [target], subject)
        intents.complete(intent)
        gitops.stage_and_commit(home, [target], subject, row.get("note"))
        intents.finish(intent)


def append_outcome(home: Path | str, row: dict) -> str:
    """Append one ``attention/outcomes.jsonl`` row (§4.4: approved work done
    or failed) under the ledger lock and commit it. Returns its id."""
    home = Path(home)
    if row.get("result") not in ("done", "failed"):
        raise AnswerError(f"an outcome is done or failed, got {row.get('result')!r}", EXIT_USAGE)
    rule = workspace.secret_rule(row.get("note")) if isinstance(row.get("note"), str) else None
    if rule is not None:
        raise AnswerError(f"the note matched the secret scan ({rule}); nothing was recorded",
                          EXIT_USAGE)
    target = outcomes_path(home)
    full = {"id": "out-" + uuid.uuid4().hex[:8], "at": chrono.now_iso(), **row}
    # review B m8 (2026-12-04): an uncommitted change refuses only when it
    # touches this item; one that cannot be read as outcome rows (a hand
    # edit) is waited on a bounded number of times, then refused
    for attempt in range(OUTCOME_DIRTY_RETRIES + 1):
        with intents.ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            carried: list[dict] | None = (
                _uncommitted_outcomes(home, target) if gitops.paths_dirty(home, target) else [])
            if carried is None and attempt == OUTCOME_DIRTY_RETRIES:
                raise AnswerError(
                    "attention/outcomes.jsonl has uncommitted changes that are not outcome rows; "
                    "commit or undo them in the ledger, then record this again", EXIT_REFUSED)
            if carried and any(r.get("item") in (full.get("item"), full.get("source_item")) for r in carried):
                raise AnswerError(
                    "attention/outcomes.jsonl already holds an uncommitted outcome for this item; "
                    "commit or undo that row first", EXIT_REFUSED)
            if carried is not None:  # None: released below, then tried again
                prior = target.read_text(encoding="utf-8") if target.exists() else ""
                if prior and not prior.endswith("\n"):
                    prior += "\n"
                target.parent.mkdir(parents=True, exist_ok=True)
                subject = f"self-learn: attention outcome {full['id']} ({full['result']} on {full.get('item')})"
                body = full.get("note")
                if carried:
                    # the other items' receipts an older writer left uncommitted
                    # are committed with this one; they were already on disk
                    body = (f"{body}\n\n" if body else "") + "Also commits the uncommitted outcome rows " + ", ".join(
                        str(r.get("id")) for r in carried) + "."
                intent = intents.begin(home, "attention-outcome", [target], subject)
                full["intent"] = intent.id
                fsops.atomic_write(target, prior + json.dumps(full, sort_keys=True) + "\n", fsync=True)
                intents.complete(intent)
                gitops.stage_and_commit(home, [target], subject, body)
                intents.finish(intent)
                return str(full["id"])
        time.sleep(OUTCOME_DIRTY_WAIT_SECS)
    raise AssertionError("unreachable")  # pragma: no cover


#: Review B m8: how often, and how far apart, a completion waits on an
#: uncommitted change to the outcomes file it cannot read as outcome rows.
OUTCOME_DIRTY_RETRIES = 3
OUTCOME_DIRTY_WAIT_SECS = 1.0


def _uncommitted_outcomes(home: Path, target: Path) -> list[dict] | None:
    """The uncommitted change to ``target`` as the whole outcome rows it
    appends to the committed file, or None when it is anything else (an
    edit, a removal, a row that does not read as a receipt)."""
    rel = target.relative_to(home).as_posix()
    tracked = gitops._git_ok(home, "ls-tree", "HEAD", "--", rel).stdout.strip()
    committed = intents._head_show(home, rel) if tracked else b""
    if committed is None:
        return None
    try:
        current = target.read_bytes()
    except OSError:
        return None
    if not current.startswith(committed):
        return None
    extra = current[len(committed):]
    if committed and not committed.endswith(b"\n"):
        if not extra.startswith(b"\n"):
            return None
        extra = extra[1:]
    if not extra.endswith(b"\n"):
        return None
    rows: list[dict] = []
    try:
        for line in extra.decode("utf-8").splitlines():
            row = json.loads(line)
            if (not isinstance(row, dict) or not re.fullmatch(r"out-[0-9a-f]{8}", str(row.get("id")))
                    or row.get("result") not in ("done", "failed") or not isinstance(row.get("item"), str)
                    or (isinstance(row.get("note"), str) and workspace.secret_rule(row["note"]))):
                return None
            rows.append(row)
    except (UnicodeDecodeError, ValueError):
        return None
    return rows


def _seal(home: Path, item: dict, row: dict) -> int:
    """One workspace row for *item*; its ``t``. A STOPPED ledger keeps it on
    this machine (``workspace.append``'s pending file) and is refused here,
    because the statement and the choice that cite it could not be written."""
    sealed = workspace.append(
        home, item["id"], [row],
        header={"item_kind": item.get("kind"), "subject": item.get("subject"),
                "title": item.get("title")},
    )
    if not sealed:
        raise _held()
    return sealed[0]


def _ask_rows(home: Path) -> list[dict]:
    from .overseer import conversation

    try:
        return conversation._load_questions(home)  # noqa: SLF001
    except Exception:  # noqa: BLE001 -- an unreadable index is no ask here
        return []


def _ask_row(home: Path, subject: object) -> dict | None:
    if not isinstance(subject, str) or not subject.startswith("q-"):
        return None
    return next((row for row in _ask_rows(home) if row.get("id") == subject), None)


def _option_view(option: dict, recommend: object) -> dict:
    return {
        "id": option.get("id"), "label": option.get("label"),
        "effect": option.get("effect", "other"), "confirm": bool(option.get("confirm", False)),
        "note": "required" if option.get("note") == "required" else None,
        "recommended": isinstance(recommend, dict) and recommend.get("option") == option.get("id"),
        "via": "answer",
    }


def _items(home: Path) -> list[dict]:
    return attention.collect(home, all_items=True)


def _answered_ask_item(home: Path, item_id: str) -> dict | None:
    """An ask the person already answered is no longer listed, but it stays
    in the overseer's index until its next weekly run: until then a later
    answer still appends ("change my answer", §3.4.4, latest wins)."""
    for row in _ask_rows(home):
        if row.get("kind") != "ask" or not isinstance(row.get("id"), str):
            continue
        kind, key = attention.classify(row)
        if attention.item_id(kind, row["id"]) != item_id:
            continue
        options = [_option_view(o, row.get("recommend")) for o in row.get("options") or []
                   if isinstance(o, dict) and o.get("id")]
        plan = row.get("plan") if isinstance(row.get("plan"), dict) else None
        return {
            "id": item_id, "kind": kind, "class": "needs-you" if key else "decided",
            "because": key, "subject": row["id"], "title": " ".join(str(row.get("text")).split()),
            "state": "answered", "refs": [row["id"], *(row.get("cases") or [])],
            "options": options, "_plan": plan, "_ask": row, "_question": row.get("text"),
        }
    return None


def answered_item(home: Path | str, *, item_id: str | None = None,
                  subject: str | None = None) -> dict | None:
    """Walk 2 (D3, "Change my answer"): an ask the person already answered
    that a later answer still changes (:func:`_answered_ask_item`: it stays
    in the overseer's index until its next weekly run, and the latest
    answer wins), found by its item id or by its subject (the ask id an
    approved item shares). Read-only; the public fields only (never the
    private ``_`` ones), or ``None`` when no answer of it is changeable."""
    home = Path(home)
    found: dict | None = None
    if item_id is not None:
        found = _answered_ask_item(home, item_id)
    elif isinstance(subject, str) and subject.startswith("q-"):
        row = _ask_row(home, subject)
        if row is not None and isinstance(row.get("id"), str):
            kind, _key = attention.classify(row)
            found = _answered_ask_item(home, attention.item_id(kind, row["id"]))
    if found is None:
        return None
    # Still open, or (walk 2 gate r1 F1) moved on to an item that is listed
    # under the same subject (approved, being carried out, or carried out):
    # that item's own rules answer it, never the answered ask's options.
    if any(i.get("subject") == found.get("subject") for i in _items(home)):
        return None
    return {k: v for k, v in found.items() if not k.startswith("_")}


def ask_successor(home: Path | str, item_id: str) -> dict | None:
    """Walk 2 gate r1 F1: the listed item that took over an answered ask
    *item_id* (its approved item, the work being carried out, or what was
    carried out), public fields only; ``None`` when the id is no answered
    ask or nothing under its subject is listed. A stale page names it
    instead of answering the ask's old options."""
    home = Path(home)
    if _answered_ask_item(home, item_id) is None:
        return None
    items = _items(home)
    if any(i["id"] == item_id for i in items):
        return None
    found = _successor_of(_answered_ask_item(home, item_id), items)
    return {k: v for k, v in found.items() if not k.startswith("_")} if found else None


def _successor_of(asked: dict | None, items: list[dict]) -> dict | None:
    """The listed item under an answered ask's subject (gate r1 F1)."""
    if asked is None:
        return None
    return next((i for i in items if i.get("subject") == asked.get("subject")
                 and i["id"] != asked.get("id")), None)


#: Walk 2 gate r1 F1: an answer sent to an ask whose approval was already
#: carried out (an old tab, an old link): it would start the work again.
ALREADY_CARRIED_OUT = (
    "this change was already carried out by an agent (it is under Decided for you as {done}); a "
    "new answer here would start it over, so nothing was recorded. To overturn it, say so in your "
    "own words on that item"
)
#: ... and an approval sent again to an ask whose approval stands.
ALREADY_APPROVED = (
    "«{label}» is already approved: it is being carried out as {approved}, so nothing was "
    "recorded and nothing was started again"
)
#: Walk 2 gate r2 R2-F1: a reused note (``--words-from``) or the agent's
#: draft (``--draft``) offered on the old ask names a row of the ASK's
#: transcript; the item that took it over numbers its own rows from 1, so
#: the same number there is other words. Refused, never re-read there.
MOVED_WORDS = (
    "{asked} has moved on: it is now {moved}, and the note offered with this answer was sent on "
    "{asked}, so it cannot go with an answer on {moved}; nothing was recorded. Answer {moved} "
    "with a note written there"
)


def conflict_side(option: dict | None) -> str:
    """Walk 2 (D3): which statement a conflict option keeps (``newer``,
    ``older`` or ``both``), the rule the answer verb rules by, so the
    page's receipt names the side the record took."""
    return _conflict_side(option)


def _find(home: Path, item_id: str, items: list[dict] | None = None) -> dict | None:
    items = _items(home) if items is None else items
    found = next((item for item in items if item["id"] == item_id), None)
    if found is not None:
        return found
    return _answered_ask_item(home, item_id)


def _approved_for(items: list[dict], item_id: str, home: Path | None = None) -> dict | None:
    """The approved item *item_id* names: itself, or the approved item that
    replaced the needs-you item *item_id* when it was approved; or, while
    the ledger is STOPPED, a ``broken.stopped`` item whose approval is held
    on this machine (:func:`_held_approval`)."""
    for item in items:
        if item["kind"] == "approved.pending" and (
            item["id"] == item_id or item.get("_source_item") == item_id
        ):
            return item
    held = _held_approval(home, item_id) if home is not None else None
    if held is not None:
        found = next((i for i in items if i["id"] == item_id and i["kind"] == "broken.stopped"), None)
        if found is not None:
            return found
        # Once the session cleared the intent the item is gone (its condition
        # ended); `done` still needs it, to commit the held click and the
        # outcome.
        subject = str(held.get("subject") or "")
        return {
            "id": item_id, "kind": "broken.stopped", "class": "needs-you", "subject": subject,
            "title": "A ledger write stopped half-way and self-learn could not repair it",
            "state": "approved", "refs": [],
            "_plan": attention._plan_for(attention.PLAN_BROKEN_STOPPED, subject),  # noqa: SLF001
        }
    return None


def _held_path(home: Path, item_id: str) -> Path:
    return _cache(home) / "attention" / "held-approvals" / f"{item_id}.json"


def _held_approval(home: Path, item_id: str) -> dict | None:
    try:
        data = json.loads(_held_path(home, item_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_held_approval(home: Path, item_id: str, choice_row: dict) -> None:
    """``<cache>/attention/held-approvals/<id>.json``: the person's approve
    click on a ``broken.stopped`` item, kept on this machine because the
    ledger is STOPPED and no choice can be committed. ``done`` commits it
    (before its outcome) once the intent is cleared. Cache, never ledger
    truth."""
    target = _held_path(home, item_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(target, json.dumps(choice_row, sort_keys=True) + "\n", fsync=False)


def _clear_held_approval(home: Path, item_id: str) -> None:
    """Remove a held approval once ``done`` committed it (cache only)."""
    _held_path(home, item_id).unlink(missing_ok=True)


def _code_kind_for_subject(subject: str) -> str:
    return "broken.job" if subject.startswith("job:") else "broken.stopped"


def _options_for(item: dict, ask_row: dict | None) -> list[dict]:
    options = [dict(o) for o in item.get("options") or []]
    if item["kind"] == "approved.pending":
        # Follow-ups 2 (gap 2): the approved item's own options are the
        # page's changes of mind (no approval, `disabled` while claimed,
        # "Stop it"); what an answer may choose is still every option the
        # ask offered, and a live claim is checked in `answer` itself.
        if ask_row is not None:
            options = [_option_view(o, ask_row.get("recommend"))
                       for o in ask_row.get("options") or [] if isinstance(o, dict) and o.get("id")]
        else:
            options = [dict(o) for o in attention.KINDS[_code_kind_for_subject(
                str(item.get("subject")))].options]
    if item.get("state") == "awaiting-sudo":
        options.append({
            "id": RAN_SUDO_OPTION, "label": RAN_SUDO_LABEL, "effect": "ran-sudo",
            "confirm": False, "note": None, "recommended": False, "via": "answer",
        })
    return options


def _plan_of(item: dict, ask_row: dict | None) -> dict | None:
    plan = item.get("_plan")
    if isinstance(plan, dict):
        return plan
    if ask_row is not None and isinstance(ask_row.get("plan"), dict):
        return ask_row["plan"]
    return None


def _sudo_steps(plan: dict | None) -> tuple[list[dict], list[dict]]:
    steps = [s for s in (plan or {}).get("steps") or [] if isinstance(s, dict)]
    return [s for s in steps if s.get("sudo") is True], [s for s in steps if s.get("sudo") is not True]


def _paste_run(text: str, agent_texts: list[str]) -> tuple[str, str] | None:
    """``(the agent row's text, the shared run)`` for the first agent row
    whose text shares a whitespace-normalised run of
    :data:`PASTE_MATCH_CHARS` characters with *text*, or ``None``. The run
    is grown to the longest shared stretch from where it was found, so the
    page can show the person which words made the match (walk fixes,
    item 2)."""
    reply = _norm(text)
    if len(reply) < PASTE_MATCH_CHARS:
        return None
    for original in agent_texts:
        theirs = _norm(original)
        if len(theirs) < PASTE_MATCH_CHARS:
            continue
        for start in range(len(reply) - PASTE_MATCH_CHARS + 1):
            end = start + PASTE_MATCH_CHARS
            if reply[start:end] in theirs:
                while end < len(reply) and reply[start:end + 1] in theirs:
                    end += 1
                return original, reply[start:end]
    return None


def _paste_match(text: str, agent_texts: list[str]) -> str | None:
    """The agent row whose text shares a whitespace-normalised run of
    :data:`PASTE_MATCH_CHARS` characters with *text*, or ``None``."""
    hit = _paste_run(text, agent_texts)
    return hit[0] if hit is not None else None


def recorded_as_words(origin: str, *, with_choice: bool, words_from: bool = False) -> str:
    """How an answer of *origin* is recorded, in the page's words: the
    answer verb's ``recorded_as`` and the page's preview line before
    sending (:func:`preview`) both read this one table, so the page can
    never say more than the record does (walk fixes, item 2; C6)."""
    if words_from:
        return "as your choice of the offered option, with the words you sent before"
    if origin == "typed":
        return "as your choice of the offered option, with your words" if with_choice else "as your words"
    if origin == "clicked":
        return "as your choice of the offered option"
    if origin == "draft-accepted":
        return "as the agent's draft, accepted by you"
    if origin == "draft-edited":
        return "as the agent's draft, edited and sent by you"
    return "as your words, relayed by an agent from your session"


def _origin_of(home: Path, item_id: str, text: str | None, draft_id: str | None) -> dict[str, Any]:
    """§3.4.1's order for a reply that is the person's own act (the page,
    or their own shell): a ``draft_id`` naming no sealed draft of the item
    is refused; with one, equal text is ``draft-accepted`` and different
    text ``draft-edited``; with none, a :data:`PASTE_MATCH_CHARS` match
    against an agent row is ``draft-edited``; otherwise ``typed``; no text
    at all is ``clicked``. The ONE rule :func:`answer` records by and
    :func:`preview` reports. Returns ``{origin, text, draft_text,
    draft_option, matched}``."""
    if draft_id is not None:
        draft_row = next(
            (row for row in workspace.rows(home, item_id, pending=False)
             if row.get("kind") == "draft" and row.get("role") == "agent"
             and row.get("draft_id") == draft_id and isinstance(row.get("t"), int)),
            None,
        )
        if draft_row is None or not isinstance(draft_row.get("text"), str):
            raise AnswerError(f"--draft {draft_id} names no sealed draft of {item_id}", EXIT_USAGE)
        sealed_text: str = draft_row["text"]
        sent = sealed_text if text is None else text
        return {
            "origin": "draft-accepted" if sent.strip() == sealed_text.strip() else "draft-edited",
            "text": sent, "draft_text": sealed_text,
            "draft_option": draft_row["option"] if isinstance(draft_row.get("option"), str) else None,
            "matched": None,
        }
    if text is None:
        return {"origin": "clicked", "text": None, "draft_text": None, "draft_option": None,
                "matched": None}
    agent_texts = [
        str(row["text"]) for row in workspace.rows(home, item_id, pending=False)
        if row.get("role") == "agent" and row.get("kind") in ("answer", "draft")
        and isinstance(row.get("text"), str)
    ]
    hit = _paste_run(text, agent_texts)
    return {
        "origin": "draft-edited" if hit is not None else "typed", "text": text,
        "draft_text": hit[0] if hit is not None else None, "draft_option": None,
        "matched": hit[1] if hit is not None else None,
    }


def preview(home: Path | str, item_id: str, *, text: str | None = None,
            draft_id: str | None = None, option: str | None = None) -> dict[str, Any]:
    """What :func:`answer` would record for this reply, read-only (walk
    fixes, item 2): the page shows it under the reply box before anything
    is sent, from the same rule (:func:`_origin_of`) and the same words
    (:func:`recorded_as_words`). Returns ``{origin, recorded_as, matched,
    problem}``; ``origin`` is ``None`` when nothing would be sent or the
    reply would be refused (``problem`` then says why)."""
    home = Path(home)
    if isinstance(text, str) and not text.strip():
        text = None
    empty = {"origin": None, "recorded_as": None, "matched": None, "problem": None}
    if text is None and draft_id is None:
        return empty
    if text is not None and (rule := workspace.secret_rule(text)) is not None:
        return {**empty, "problem": f"it matches the secret scan ({rule}), so it would be refused"}
    try:
        found = _origin_of(home, item_id, text, draft_id)
    except AnswerError as exc:
        return {**empty, "problem": str(exc)}
    origin = found["origin"]
    with_choice = (option is not None or found["draft_option"] is not None
                   or origin.startswith("draft-"))
    return {"origin": origin, "recorded_as": recorded_as_words(origin, with_choice=with_choice),
            "matched": found["matched"], "problem": None}


def _reused_words(home: Path, item_id: str, t: int) -> tuple[str, str | None]:
    """Walk fixes, item 3: the words the person typed and sent on this item
    as row ``T<t>`` (a reply with no option), and the statement that
    already records them, so a note-required option can take them as its
    note without the person typing them again and without a second
    statement of the same words."""
    row = next((r for r in workspace.rows(home, item_id, pending=False) if r.get("t") == t), None)
    # Walk 2 gate r1 F4 (the orchestrator's ruling): words the person typed
    # WITH an option are theirs too (that answer recorded them as their
    # statement), so after "Change my answer" they are reusable as well;
    # only the person's own typed rows ever are.
    if (row is None or row.get("role") != "user" or row.get("origin") != "typed"
            or row.get("kind") != "reply"
            or not isinstance(row.get("text"), str) or not row["text"].strip()):
        raise AnswerError(f"--words-from T{t} names no reply you typed and sent on {item_id}",
                          EXIT_USAGE)
    ref = f"workspace:{item_id}#T{t}"
    statement = next(
        (str(s.get("id")) for s in statements.list_statements(home)
         if (s.get("source") or {}).get("message_ref") == ref),
        None,
    )
    return row["text"], statement


def _conflict_statements(ask_row: dict | None) -> list[str]:
    named = (ask_row or {}).get("statements")
    if isinstance(named, list) and len(named) == 2 and all(isinstance(s, str) for s in named):
        return list(named)
    return []


def _answers_for(item: dict, ask_row: dict | None, *, for_choice: bool) -> dict:
    """What an answer to *item* answers (``answers`` on its statement or
    choice; §3.4.4)."""
    kind = item["kind"]
    subject = str(item.get("subject"))
    question = (ask_row or {}).get("text") or item.get("_question")
    named = _conflict_statements(ask_row)
    if ask_row is not None and ask_row.get("because") == "conflict" and named:
        return {"kind": "conflict" if for_choice else "instruction",
                "ref": f"conflict:{named[0]}+{named[1]}", "text": question}
    if ask_row is not None or kind.startswith("ask.") or kind == "decided.ask-default":
        return {"kind": "question", "ref": subject, "text": question}
    if kind == "decided.reading":
        return {"kind": "proposition", "ref": subject, "text": None}
    if kind.startswith("decided."):
        case = next((r for r in item.get("refs") or [] if isinstance(r, str)
                     and r.startswith("case-")), None)
        return {"kind": "instruction", "ref": case or subject, "text": item.get("title")}
    return {"kind": "instruction", "ref": subject, "text": item.get("title")}


def _prove(home: Path, item: dict, option: dict, session: str | None) -> str:
    """§3.4.1: from an agent's shell an approve or register option needs the
    person's typed yes, proved in the agent's own session: the last row they
    typed there is a plain yes, and the assistant's visible text just before
    it names the item id and the option's label. Returns the transcript
    line of the yes; raises (exit 64) when it is not proved."""
    own = (os.environ.get(_OWN_SESSION_ENV) or "").strip()
    named = (session or "").strip()
    if own and named and named != own:
        raise AnswerError(
            "--session names a session other than this shell's own, and a yes is proved only "
            "in the session it was typed in", EXIT_USAGE,
        )
    chosen = named or own
    if not chosen:
        raise AnswerError(
            "this is an agent's shell with no session to check the person's yes in; pass "
            "--session <the session id they typed the yes in>", EXIT_USAGE,
        )
    label = str(option.get("label") or "")
    proof = consent.prove_typed_yes(
        home, chosen,
        must_name=[
            (item["id"], lambda asked: consent.names_id(asked, item["id"])),
            (f"the option «{label}»",
             lambda asked: bool(label) and _norm(label).casefold() in _norm(asked).casefold()),
        ],
    )
    if not proof.ok or proof.ref is None:
        raise AnswerError(
            f"{option.get('effect')} option {option.get('id')} from an agent's shell needs the "
            f"person's typed yes: {proof.problem or 'no transcript line'}. Nothing was "
            "recorded; ask them in one message that names the item id and the option, and "
            "answer again once they typed yes, or have them click it in the inbox",
            EXIT_USAGE,
        )
    return proof.ref


def _current_cases(home: Path, case_ids: list[str]) -> list[str]:
    from .overseer import conversation

    links = conversation.superseded_links(home)
    out: list[str] = []
    for case_id in case_ids:
        current = conversation.current_case(home, case_id, links)
        if current not in out:
            out.append(current)
    return out


def _observe_all(home: Path, case_ids: list[str], text: str, ref: str, warnings: list[str]) -> list[str]:
    observed: list[str] = []
    for case_id in case_ids:
        try:
            cases.observe(home, case_id, "statement", text=text, by=_actor(), ref=ref)
            observed.append(case_id)
        except (cases.CaseError, gitops.GitOpsError, OSError) as exc:
            warnings.append(f"the answer is recorded, but {case_id} could not be told: {exc}")
    return observed


def _conflict_side(option: dict | None) -> str:
    """Which statement a conflict option keeps: ``newer``, ``older`` or
    ``both``. The overseer is told to label a conflict's options "Keep the
    newer one: …" / "Keep the older one: …" (``overseer.run``'s prompt), so
    the side is read from the option's id and label; anything else is
    both."""
    if option is None:
        return "both"
    words = f"{option.get('id')} {option.get('label')}".casefold()
    newer, older = "newer" in words, "older" in words
    if newer and not older:
        return "newer"
    if older and not newer:
        return "older"
    return "both"


def _conflict_losers(home: Path, named: list[str], side: str) -> list[str]:
    """The statements the person ruled against: the newer one when the
    older holds, the older one when the newer is right, both otherwise."""
    rows = {row.get("id"): row for row in statements.list_statements(home)}
    first, second = named
    a_at, b_at = str((rows.get(first) or {}).get("at") or ""), str((rows.get(second) or {}).get("at") or "")
    newer, older = (first, second) if a_at > b_at else (second, first)
    if side == "older":
        return [newer]
    if side == "newer":
        return [older]
    return [first, second]


def _cases_citing(home: Path, statement_ids: list[str]) -> list[str]:
    out: list[str] = []
    for row in cases.list_cases(home, only_ok=True):
        if row.get("superseded_by"):
            continue
        refs = row.get("dependency_refs") or []
        if any(sid in refs for sid in statement_ids) and row.get("case") not in out:
            out.append(str(row["case"]))
    return out


# ------------------------------------------------------------------ answer


#: Walk fixes gate r2 N1: the words of the refusal :func:`answer` gives an
#: approval sent with the agent's draft and no ``confirm``; the page finds
#: them in the verb's message and arms the option instead of showing an error.
DRAFT_NEEDS_CONFIRM = ("comes with the agent's draft and approves this change: confirm it first, "
                       "nothing is approved until you do")


def answer(
    home: Path | str,
    item_id: str,
    *,
    option: str | None = None,
    text: str | None = None,
    draft_id: str | None = None,
    ref: str | None = None,
    session: str | None = None,
    confirm: bool = False,
    note: str | None = None,
    launch: bool = True,
    words_from: int | None = None,
    expected_revision: int | None = None,
    question_version: str | None = None,
    submission_token: str | None = None,
) -> AnswerResult:
    """Record an answer under the commit lock. The two screens use the same
    optional form precondition and submission key. Legacy callers still use
    the current binding and the original answer rules."""
    home = Path(home)
    guarded = any(v is not None for v in (expected_revision, question_version, submission_token))
    token_key = fingerprint = None
    if guarded:
        if (type(expected_revision) is not int or expected_revision < 0
                or not re.fullmatch(r"[a-f0-9]{64}", question_version or "")
                or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", submission_token or "")
                or not workspace.ITEM_ID_RE.fullmatch(item_id)):
            raise AnswerError("a report answer needs its item, revision, question version and "
                              "submission token", EXIT_USAGE)
        token_key = report_answers.digest(submission_token)
        fingerprint = report_answers.digest([item_id, expected_revision, question_version, option,
                                             text, draft_id, ref, session, confirm, note, words_from,
                                             _actor()])
    try:
        # A retry may arrive while the terminal is opening. Serialize sends
        # for this item without tying up unrelated ledger writers.
        key = report_answers.digest(item_id)
        path = _cache(home) / "attention" / "answer-locks" / (key + ".lock")
        with locks.repo_section(path, gitops.COMMIT_LOCK_TIMEOUT, "another answer",
                                timeout_error=gitops.GitOpsError), ExitStack() as writes:
            if token_key:
                previous = _previous_submission(home, item_id, token_key, fingerprint)
                if previous is not None:
                    return previous
            if intents.classify_status(home).stopped:
                # Recover or raise the standard stopped-ledger refusal before preflight.
                with intents.ledger_write(home) as recovered:
                    intents.announce_recovered(recovered)
            return _record_answer(
                home, item_id, writes=writes, option=option, text=text, draft_id=draft_id,
                ref=ref, session=session, confirm=confirm, note=note, launch=launch,
                words_from=words_from, expected_revision=expected_revision,
                question_version=question_version, token_key=token_key, fingerprint=fingerprint,
            )
    except intents.LedgerStoppedError:
        # Outside the ledger lock, workspace.append can keep this one repair
        # click pending on the host. No other stopped answer may be held.
        if (not guarded and not _agent() and option and not (text or "").strip()
                and draft_id is None and ref is None and words_from is None):
            item = _find(home, item_id)
            if item and item["kind"] == "broken.stopped":
                return _approve_while_stopped(home, item, option)
        raise _held() from None


def _previous_submission(home: Path, item_id: str, token_key: str,
                         fingerprint: str | None) -> AnswerResult | None:
    # A missing journal is the first submission. Fail closed on damage:
    # best-effort workspace.rows could silently skip the first submission.
    try:
        rows = report_answers.journal(workspace.transcript_path(home, item_id))
    except (OSError, ValueError) as exc:
        raise AnswerError("Cannot verify the previous submission. Refresh before answering.",
                          EXIT_REFUSED) from exc
    for row in reversed(rows):
        if row.get("submission_key") != token_key:
            continue
        if row.get("request_hash") != fingerprint:
            raise AnswerError("This submission token was used for a different answer.", EXIT_REFUSED)
        if row.get("kind") == "answer-receipt":
            try:
                result = AnswerResult(**row["result"])
                result.receipt = report_answers.receipt_by_ref(
                    home, result.choice or result.statement, row["answer_revision"])
                return result
            except (OSError, ValueError, TypeError, KeyError) as exc:
                raise AnswerError("The original receipt cannot be read. No answer was retried.",
                                  EXIT_REFUSED) from exc
        raise AnswerError("This submission started but has no completion receipt. Check the "
                          "workspace before making another decision.", EXIT_REFUSED)
    return None


def _record_answer(
    home: Path,
    item_id: str,
    *,
    writes: ExitStack,
    option: str | None = None,
    text: str | None = None,
    draft_id: str | None = None,
    ref: str | None = None,
    session: str | None = None,
    confirm: bool = False,
    note: str | None = None,
    launch: bool = True,
    words_from: int | None = None,
    expected_revision: int | None,
    question_version: str | None,
    token_key: str | None,
    fingerprint: str | None,
) -> AnswerResult:
    agent = _agent()
    if isinstance(text, str) and not text.strip():
        text = None
    if words_from is not None:
        if agent:
            raise AnswerError("--words-from is the person's click on the page; refused from an "
                              "agent's shell", EXIT_USAGE)
        if option is None or text is not None or draft_id is not None:
            raise AnswerError("--words-from goes with --option alone (no --text-file, no --draft)",
                              EXIT_USAGE)
    if option is None and text is None and draft_id is None:
        raise AnswerError("answer needs --option, --text-file or --draft", EXIT_USAGE)
    if agent:
        markers = ", ".join(settings.agent_caller_markers())
        if draft_id is not None:
            raise AnswerError(
                "--draft is refused from an agent's shell: an agent's draft is accepted only "
                f"by the person, on the page (agent shell detected: {markers})", EXIT_USAGE,
            )
        if ref is None or text is None:
            raise AnswerError(
                "from an agent's shell every answer is the person's own words relayed: pass "
                "--ref transcript:<session>#L<n> (the line they typed them on) and --text-file "
                f"holding those words (agent shell detected: {markers})", EXIT_USAGE,
            )
        if _TRANSCRIPT_REF_RE.fullmatch(ref) is None:
            raise AnswerError(f"--ref must be transcript:<session>#L<n>, got {ref!r}", EXIT_USAGE)
        if not (note or "").strip():
            raise AnswerError(
                "from an agent's shell this verb needs --note TEXT saying why; the ledger "
                f"records it as By: agent (agent shell detected: {markers})", EXIT_USAGE,
            )
    elif ref is not None:
        raise AnswerError(
            "--ref is for an agent relaying the person's words from its own session; in your "
            "own terminal or on the page your words are recorded as typed", EXIT_USAGE,
        )
    if text is not None and (rule := workspace.secret_rule(text)) is not None:
        raise AnswerError(
            f"the reply matched the secret scan ({rule}); nothing was recorded. Leave the "
            "secret out and send it again", EXIT_USAGE,
        )
    from .report import ledger_head
    head = ledger_head(home)
    try:
        items = _items(home)
        item = _find(home, item_id, items)
    except Exception as exc:  # a failed preflight must never fall through to a write
        raise AnswerError("Cannot read the current Inbox item. Refresh before answering.",
                          EXIT_REFUSED) from exc
    if item is None:
        raise AnswerError(f"unknown or closed item {item_id}", EXIT_REFUSED if token_key else EXIT_UNKNOWN)
    subject = str(item.get("subject") or "")
    is_question = (report_answers.QUESTION_ID_RE.fullmatch(subject) is not None and
                   (item["kind"].startswith("ask.") or item["kind"] in
                    ("decided.ask-default", "decided.reading", "approved.pending")))
    if not any(i["id"] == item["id"] for i in items):
        # Walk 2 gate r1 F1: an answer to an answered ask (an old tab, an old
        # link, "Change my answer") whose subject has moved on to a listed
        # item is that item's answer: approved work keeps its own rules (a
        # live claim refuses a different answer; an approval is not sent
        # twice), and work already carried out is never started over.
        successor = _successor_of(item, items)
        if successor is not None and successor["kind"] == "decided.approved-done":
            raise AnswerError(ALREADY_CARRIED_OUT.format(done=successor["id"]), EXIT_REFUSED)
        if successor is not None and successor["kind"] == "approved.pending":
            asked = next((o for o in item.get("options") or [] if o.get("id") == option), None)
            if asked is not None and asked.get("effect") == "approve":
                raise AnswerError(ALREADY_APPROVED.format(label=asked.get("label"),
                                                          approved=successor["id"]), EXIT_REFUSED)
            if words_from is not None or draft_id is not None:
                # Gate r2 R2-F1: checked before the redirect, while the
                # row number still means the ask's row.
                raise AnswerError(MOVED_WORDS.format(asked=item_id, moved=successor["id"]),
                                  EXIT_REFUSED)
            item = successor
        elif successor is not None:
            raise AnswerError(
                f"{item_id} has moved on: it is now {successor['id']}; answer it there. Nothing "
                "was recorded", EXIT_REFUSED,
            )
    ask_row = item.get("_ask") if isinstance(item.get("_ask"), dict) else _ask_row(
        home, item.get("subject"))
    if item["kind"].startswith("decided.") and item["kind"] != "decided.ask-default":
        # A decided item's subject can still name an indexed ask (an approved
        # plan the agent finished, a withdrawn ask): words on it are an
        # overturn of the decision (§3.4.4, "After an approved item is done,
        # a new answer is an overturn"), never an answer to the ask.
        ask_row = None
    options = _options_for(item, ask_row)

    # -- the origin (§3.4.1's order; one rule with the page's preview)
    draft_text: str | None = None
    reused_statement: str | None = None
    if words_from is not None:
        text, reused_statement = _reused_words(home, item["id"], words_from)
        origin = "clicked"
    elif agent:
        origin = "relayed"
    else:
        found = _origin_of(home, item["id"], text, draft_id)
        origin, text, draft_text = found["origin"], found["text"], found["draft_text"]
        if option is None and found["draft_option"] is not None:
            option = found["draft_option"]

    # -- the option
    chosen: dict | None = None
    if option is not None:
        chosen = next((o for o in options if o.get("id") == option), None)
        if chosen is None:
            offered = ", ".join(str(o.get("id")) for o in options) or "none"
            raise AnswerError(
                f"{item['id']} offers no option {option!r} (it offers: {offered})", EXIT_REFUSED,
            )
        if chosen.get("disabled"):
            raise AnswerError(f"{option} is not available now: {chosen['disabled']}", EXIT_REFUSED)
        via = str(chosen.get("via") or "answer")
        if via not in ("answer", "refreeze --keep", "refreeze --restore"):
            raise AnswerError(
                f"{option} ({chosen.get('label')}) is not an answer: the page runs it "
                f"(`self-learn attention {via.split()[0]}`)", EXIT_REFUSED,
            )
        if chosen.get("note") == "required" and not (text or "").strip():
            raise AnswerError(
                f"«{chosen.get('label')}» needs a note saying what you want; nothing was "
                "recorded", EXIT_REFUSED,
            )
        # A register option always asks once more (§0 call 3: it writes
        # another repo's history or registers a host), whatever the ask says.
        needs_confirm = (chosen.get("confirm") or chosen.get("effect") == "register" or
                         (token_key and chosen.get("effect") == "approve"))
        if needs_confirm and not confirm:
            raise AnswerError(
                f"«{chosen.get('label')}» asks once more before it acts; send it again with "
                "--confirm", EXIT_REFUSED,
            )
        # Walk fixes gate r2 N1: an approval that comes with the agent's
        # draft (its option named here, or taken from the draft) is never
        # sent in one step, whatever the page remembered: the verb itself
        # asks once more, so the confirmation does not depend on browser
        # storage. (A register option is refused above already.)
        if draft_id is not None and chosen.get("effect") == "approve" and not confirm:
            raise AnswerError(
                f"«{chosen.get('label')}» {DRAFT_NEEDS_CONFIRM}; nothing was recorded. Send it "
                "again with --confirm", EXIT_REFUSED,
            )
        if item["kind"] == "approved.pending" and chosen.get("effect") != "approve":
            # "The answer stays changeable until it is carried out" (design
            # r2 §0 call 3, §1.3): only a session that claimed the work is
            # carrying it out. Unclaimed (not launched, refused, or a
            # terminal closed before it claimed), the new answer stands and
            # a later claim is refused.
            holder = attention._claim(home, item["id"], _now())  # noqa: SLF001
            if holder is not None:
                raise AnswerError(
                    f"session {holder.get('session')} claimed this change at {holder.get('at')} "
                    "and is carrying it out now, so a different answer cannot stop it from "
                    "here; tell that session in its terminal. Nothing was recorded",
                    EXIT_REFUSED,
                )
        if chosen.get("effect") == "ran-sudo" and item.get("state") != "awaiting-sudo":
            raise AnswerError(f"{item['id']} is not waiting for sudo steps", EXIT_REFUSED)
        if via.startswith("refreeze") and agent:
            raise AnswerError(
                "keeping or restoring a hand-edited case is the person's own click; refused "
                "from an agent's shell", EXIT_USAGE,
            )
    effect = (chosen or {}).get("effect")
    if effect == "ran-sudo":
        if token_key:
            raise AnswerError("The report form cannot confirm sudo steps. Use the approved item.", EXIT_REFUSED)
        is_question = False
        origin = "clicked" if origin == "typed" else origin

    # -- the proof (an agent relaying an approve or register click)
    proof_ref: str | None = None
    if agent and effect in ("approve", "register") and chosen is not None:
        proof_ref = _prove(home, item, chosen, session)
    authority = (
        attribution.Authority("typed-yes", proof_ref, f"Answers: {item['id']}")
        if proof_ref is not None else None
    )

    recovered = writes.enter_context(intents.ledger_write(home))
    intents.announce_recovered(recovered)
    if ledger_head(home) != head:
        raise AnswerError("The Inbox changed while reading it. Refresh before answering.", EXIT_REFUSED)
    if token_key or item["kind"] == "decided.reading":
        binding = report_answers.project_questions(home, None, [{"subject_id": subject}],
                                                   items=items)[0]
        if (not is_question or binding["item_id"] != item_id or
                (token_key and (binding["revision"] != expected_revision or
                                binding["question_version"] != question_version))):
            raise AnswerError("This question or answer has changed or is unavailable. Refresh "
                              "and review the current receipt before sending.", EXIT_REFUSED)
    next_revision = None
    if is_question:
        if expected_revision is None:
            state = report_answers.project_questions(home, None, [{"subject_id": subject}],
                                                     bindings=False)[0]
            expected_revision = state["revision"]
        if expected_revision is not None:
            next_revision = expected_revision + 1

    result = AnswerResult(item=item["id"])

    # -- what the option does before anything is recorded (a refused act
    #    leaves the question open, nothing recorded: S-103's order)
    submission = {"submission_key": token_key, "request_hash": fingerprint} if token_key else {}
    if effect == "register":
        if ask_row is None or not ask_row.get("register"):
            raise AnswerError(f"{option} registers nothing: the ask carries no register",
                              EXIT_REFUSED)
        from .overseer import conversation

        if submission:
            _seal(home, item, {"role": "system", "kind": "answer-started", **submission})
        writes.close()
        try:
            sentence, _registered = conversation._register_core(  # noqa: SLF001
                home, ask_row, consent=authority,
            )
        except conversation.ConversationError as exc:
            raise AnswerError(str(exc).replace("overseer respond: ", ""), EXIT_REFUSED) from exc
        result.registration = sentence
        intents.announce_recovered(writes.enter_context(intents.ledger_write(home)))
    if chosen is not None and str(chosen.get("via")).startswith("refreeze"):
        writes.close()
        try:
            cases.refreeze(
                home, str(item.get("subject")), keep=chosen.get("via") == "refreeze --keep",
                note=f"From the inbox: {chosen.get('label')}",
            )
        except cases.RefreezeError as exc:
            raise AnswerError(str(exc), EXIT_REFUSED) from exc

    # -- the transcript row
    row: dict[str, Any] = {
        "role": "user", "origin": origin,
        "kind": "ran-sudo" if effect == "ran-sudo" else "reply",
        "text": text if effect != "ran-sudo" else None,
        "option": chosen.get("id") if chosen else None,
        "draft_id": draft_id, "draft_text": draft_text if origin.startswith("draft-") else None,
        "ref": ref, **submission,
    }
    if words_from is not None:
        row["words_from"] = words_from
    t = _seal(home, item, row)
    result.transcript_row = t
    message_ref = f"workspace:{item['id']}#T{t}"

    # -- the person's words (typed, or relayed by an agent)
    if text is not None and origin in ("typed", "relayed") and effect != "ran-sudo":
        source: dict[str, Any] = {"message_ref": message_ref if origin == "typed" else ref, "surface": "inbox"}
        if is_question:
            source.update(question_id=subject, workspace_ref=message_ref)
            if next_revision is not None:
                source["answer_revision"] = next_revision
        result.statement = statements.add(
            home, verbatim=text, source=source, recorded_by=_actor(),
            answers=_answers_for(item, ask_row, for_choice=False), scope={"level": "user", "host": None},
        )

    # -- the choice (a click, a draft, a relayed click, "I ran it")
    if chosen is not None or origin.startswith("draft-"):
        how = (
            "ran-sudo" if effect == "ran-sudo" else
            origin if origin in ("draft-accepted", "draft-edited", "relayed") else "clicked"
        )
        offered_by = (
            "agent" if how.startswith("draft-") and draft_id is not None
            else "overseer" if ask_row is not None else "system"
        )
        choice_row = {
            "item": item["id"], "item_kind": item["kind"], "subject": item.get("subject"),
            "how": how, "option": chosen.get("id") if chosen else None,
            "label": chosen.get("label") if chosen else None,
            "effect": effect if effect in ("approve", "decline", "other", "register") else None,
            "text": text if effect != "ran-sudo" else None,
            "draft_id": draft_id, "draft_text": draft_text if how.startswith("draft-") else None,
            "offered_by": offered_by, "answers": _answers_for(item, ask_row, for_choice=True),
            "source": {"message_ref": message_ref},
            "statement": result.statement or reused_statement,
            "proof": proof_ref, "recorded_by": _actor(), "note": note,
        }
        if next_revision is not None:
            choice_row["answer_revision"] = next_revision
        if words_from is not None:
            choice_row["words_from"] = words_from
        from .overseer import conversation

        with attribution.acting(authority):
            result.choice = conversation.record_choice(home, choice_row)
        if item["kind"] == "approved.pending" and effect != "approve":
            # Gate r2 NIT 2: the claim was read before this commit, and a
            # launched session may have claimed in between. `claim` reads
            # the items again after writing its claim, so at least one side
            # sees the other: if this one does, say so and name the session.
            late = attention._claim(home, item["id"], _now())  # noqa: SLF001
            if late is not None:
                result.warnings.append(
                    f"session {late.get('session')} claimed this change at {late.get('at')}, "
                    "just as your answer was recorded. If it saw your answer when it "
                    "claimed, it has already let go and changes nothing; if its terminal "
                    "shows it carrying out the earlier approval, tell it there"
                )

    # -- what it does downstream (§3.4.4)
    decided_by = result.choice or result.statement
    plan = _plan_of(item, ask_row)
    if is_question:
        result.receipt = report_answers.recorded_receipt(home, subject, result.choice or result.statement,
                                                         ask_row or {})
    writes.close()  # Observation, systemctl and terminal launch have their own write boundaries.
    result.state = _downstream(home, item, ask_row, chosen, plan, decided_by, result,
                               launch=launch, origin=origin)
    result.recorded_as = recorded_as_words(
        origin, with_choice=result.choice is not None, words_from=words_from is not None,
    )
    if token_key:
        if result.receipt is None:
            raise AnswerError("The answer was written but its receipt could not be verified. "
                              "Refresh the workspace.", EXIT_FAILED)
        completion = result.to_json()
        del completion["receipt"]
        _seal(home, item, {"role": "system", "kind": "answer-receipt",
                           "answer_revision": result.receipt["revision"], "result": completion,
                           **submission})
    return result


def _downstream(
    home: Path, item: dict, ask_row: dict | None, chosen: dict | None, plan: dict | None,
    decided_by: str | None, result: AnswerResult, *, launch: bool, origin: str,
) -> str:
    """Case observations, approval and launch; returns the item's state."""
    kind = item["kind"]
    effect = (chosen or {}).get("effect")
    warnings = result.warnings
    if decided_by is None:
        return str(item.get("state") or "open")
    # A conflict between two statements (§3.4.4): the losing side's cases.
    named = _conflict_statements(ask_row)
    if ask_row is not None and ask_row.get("because") == "conflict" and named:
        side = _conflict_side(chosen)
        losers = _conflict_losers(home, named, side)
        conflict = f"conflict:{named[0]}+{named[1]}"
        _observe_all(home, _cases_citing(home, losers),
                     f"user ruled on {conflict} in the inbox", decided_by, warnings)
        return "answered"
    if effect in ("approve", "ran-sudo") and plan is not None:
        return _approve(home, item, plan, result, launch=launch, ran_sudo=effect == "ran-sudo")
    if kind == "approved.pending" and effect is None:
        # Words on approved work change nothing; a different option (no live
        # claim, checked in `answer`) falls through and answers the ask.
        return str(item.get("state"))
    if _overturns(kind, ask_row):
        # A decided item, overturned (§3.4.4): every case it cites is told,
        # so the steward re-decides it (§3.4.5). Checked before the plan
        # rule below: a finished approval keeps its plan, and a new answer
        # on it is an overturn, not an undecided reply.
        refs = [r for r in item.get("refs") or [] if isinstance(r, str) and r.startswith("case-")]
        if not refs and isinstance(item.get("_case"), str):
            refs = [item["_case"]]
        _observe_all(home, _current_cases(home, refs),
                     f"user overturned {item['id']} in the inbox", decided_by, warnings)
        return str(item.get("state") or "done")
    if plan is not None and effect is None:
        # Words alone, an agent draft sent with no option, or a reply that
        # pastes the agent's text, on an item with a plan, decide nothing
        # (§1.3, §2.3(b)): recorded, the overseer reads them, the item stays
        # open, and no case is told (nothing was decided to re-decide on).
        return "open"
    if ask_row is not None:
        q_id = str(ask_row["id"])
        stead = kind == "decided.ask-default"
        text = f"user answered {q_id}" + (" after its default was applied" if stead else "")
        _observe_all(home, _current_cases(home, [c for c in ask_row.get("cases") or []
                                                 if isinstance(c, str)]),
                     text, decided_by, warnings)
        return "done" if stead else "answered"
    if kind == "conflict.case-tampered":
        return "resolved"
    return str(item.get("state") or "done")


def _overturns(kind: str, ask_row: dict | None) -> bool:
    """Whether an answer on a *kind* item is an overturn in words (§3.4.4):
    every decided kind except a reading (corrected as a proposition) and a
    stead ask whose ask is still indexed (answered as the question)."""
    if not kind.startswith("decided.") or kind == "decided.reading":
        return False
    return kind != "decided.ask-default" or ask_row is None


def _approve(home: Path, item: dict, plan: dict | None, result: AnswerResult, *,
             launch: bool, ran_sudo: bool) -> str:
    """An approve click (or "I ran it") on an item with a plan (§3.4.7):
    ``awaiting-sudo`` when sudo steps are the person's to run first;
    otherwise approved, and launched from a person's shell."""
    sudo, rest = _sudo_steps(plan)
    approved_id = attention.item_id("approved.pending", str(item.get("subject")))
    if sudo and not ran_sudo:
        return "awaiting-sudo"
    if ran_sudo and not rest:
        append_outcome(home, {
            "item": approved_id, "subject": item.get("subject"), "result": "done",
            "note": "you ran the sudo steps", "session": None, "by": "human" if not _agent() else "agent",
        })
        return "done"
    if _agent():
        brief = _write_brief(home, approved_id, str(item.get("title") or ""))
        result.run = {
            "exit": None,
            "message": (
                "approved; nothing was launched from an agent's shell. The session the person "
                f"typed the yes in may carry it out itself by following {brief}, or they click "
                "Run it now in the inbox"
            ),
        }
        return "approved"
    if not launch:
        return "approved"
    outcome = _run_item(home, approved_id)
    result.run = outcome.to_json()
    return "running" if outcome.exit == EXIT_OK else "approved"


def _approve_while_stopped(home: Path, item: dict, option: str) -> AnswerResult:
    """A ``broken.stopped`` item's agent option, clicked while the ledger is
    STOPPED: the choice row is held in the cache, the transcript row is kept
    pending by ``workspace.append``, and the session is launched on the
    item itself. Its ``claim`` is a cache write and its ``done`` commits the
    held choice, then the outcome, once the session cleared the intent."""
    chosen = next((o for o in _options_for(item, None) if o.get("id") == option), None)
    if chosen is None or chosen.get("effect") != "approve":
        raise _held()
    choice_row = {
        "id": "chc-" + uuid.uuid4().hex[:8], "at": chrono.now_iso(), "item": item["id"],
        "item_kind": item["kind"], "subject": item.get("subject"), "how": "clicked",
        "option": option, "label": chosen.get("label"), "effect": "approve", "text": None,
        "draft_id": None, "draft_text": None, "offered_by": "system",
        "answers": {"kind": "instruction", "ref": item.get("subject"), "text": item.get("title")},
        "source": {"message_ref": None}, "statement": None, "proof": None,
        "recorded_by": "human", "note": "held on this machine while the ledger was STOPPED",
    }
    _write_held_approval(home, item["id"], choice_row)
    _try_seal(home, item, {"role": "user", "origin": "clicked", "kind": "reply", "text": None,
                           "option": option})
    result = AnswerResult(item=item["id"], choice=choice_row["id"],
                          recorded_as="as your choice of the offered option")
    outcome = _run_item(home, item["id"])
    result.run = outcome.to_json()
    result.state = "running" if outcome.exit == EXIT_OK else "approved"
    result.warnings.append(
        "the ledger is STOPPED, so your click is kept on this machine; it is committed when "
        "the agent clears the stopped write and reports done"
    )
    return result


# ------------------------------------------------------------------ run


def billing_route(env: Mapping[str, str], *, provider: str = "anthropic") -> str | None:
    """Whether a session started with *env* would bill money (C8), through
    the ask lane's ``ask.billing_route`` when that module is present, else
    the same rules here (§3.3): a provider other than anthropic, a set
    ``ANTHROPIC_API_KEY``/``ANTHROPIC_AUTH_TOKEN``, or Bedrock/Vertex
    switched on. ``None`` means the person's subscription."""
    import importlib

    try:
        route = getattr(importlib.import_module("self_learn.ask"), "billing_route", None)
    except ImportError:
        route = None
    if callable(route):
        reason = route(env)
        if isinstance(reason, str):
            return reason
    if provider != "anthropic":
        return f"the model provider is {provider}, which bills an account, not your subscription"
    for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        if str(env.get(key) or "").strip():
            return f"{key} is set, and Claude Code bills that key before it uses your login"
    for key in ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"):
        if str(env.get(key) or "").strip().lower() not in ("", "0", "false", "no", "off"):
            return f"{key} is set, so Claude Code would bill that cloud account"
    return None


def _provider(home: Path) -> str:
    from . import provider as provider_mod

    try:
        return provider_mod.resolve(home, "steward").provider
    except Exception:  # noqa: BLE001 -- an unreadable provider is checked by the env rules
        return "anthropic"


def resolve_terminal(home: Path) -> list[str] | None:
    """§3.4.7: the terminal argv prefix: ``attention.terminal``, else
    ``$TERMINAL -e``, else the first of :data:`TERMINAL_FALLBACKS` on PATH."""
    try:
        value, _source = settings.resolve_setting(home, settings.by_name("attention.terminal"))
    except Exception:  # noqa: BLE001 -- an unreadable setting falls through to the rest
        value = ""
    if isinstance(value, str) and value.strip():
        try:
            words = shlex.split(value)
        except ValueError:
            words = []
        if words and shutil.which(words[0]):
            return words
    terminal = (os.environ.get("TERMINAL") or "").strip()
    if terminal:
        try:
            words = shlex.split(terminal)
        except ValueError:
            words = []
        if words and shutil.which(words[0]):
            return [*words, "-e"]
    for binary, rest in TERMINAL_FALLBACKS:
        if shutil.which(binary):
            return [binary, *rest]
    return None


def _brief_text(approved_id: str, title: str) -> str:
    return RUN_BRIEF.format(id=approved_id, title=" ".join(title.split()).replace('"', "'"))


def _write_brief(home: Path, approved_id: str, title: str) -> Path:
    """``<cache>/attention/runs/<id>/brief.md`` (cache, never ledger truth)."""
    target = _cache(home) / "attention" / "runs" / approved_id / "brief.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(target, _brief_text(approved_id, title), fsync=False)
    return target


def _write_run_record(home: Path, item_id: str, unit: str) -> None:
    """``<cache>/attention/runs/<id>.json`` ``{unit, at}`` (cache only)."""
    target = _cache(home) / "attention" / "runs" / f"{item_id}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(target, json.dumps({"unit": unit, "at": chrono.now_iso()}) + "\n", fsync=False)


def _launch(home: Path, argv: list[str]) -> tuple[bool, str]:
    """Run ``systemd-run`` with *argv* after it; ``(ok, detail)``."""
    binary = shutil.which("systemd-run")
    if binary is None:
        return False, "systemd-run is not on PATH"
    try:
        proc = subprocess.run(
            [binary, *argv], capture_output=True, text=True, timeout=LAUNCH_TIMEOUT_SECS,
            check=False, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"systemd-run failed: {exc}"
    if proc.returncode != 0:
        return False, f"systemd-run exited {proc.returncode}: {str(proc.stderr or proc.stdout or '').strip()[:400]}"
    return True, ""


def _working_directory(plan: dict | None) -> str:
    home_dir = os.path.expanduser("~")
    cwd = (plan or {}).get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        expanded = os.path.expanduser(cwd.strip())
        if os.path.isabs(expanded) and os.path.isdir(expanded):
            return expanded
    return home_dir


def run(home: Path | str, item_id: str, *, login: bool = False) -> RunResult:
    """``self-learn attention run <id> [--login]`` (§3.4.7, §3.4.8). Never
    raises for a refusal: the exit code and the page's sentence come back."""
    return _run_item(home, item_id, login=login)


def _run_item(home: Path | str, item_id: str, *, login: bool = False) -> RunResult:
    """:func:`run`'s body. This module's own launches (an approve click,
    an agent option clicked while STOPPED) call it by this name: a bare
    ``run(...)`` reads to the bounded-children gate as ``from subprocess
    import run`` (``test_bounded_children.py``), which it cannot tell apart."""
    home = Path(home)
    if _agent():
        return RunResult(EXIT_USAGE, (
            "refused from an agent's shell: a launch acts on the person's click. An agent the "
            "person approved the change in carries it out in its own session, by the brief"
        ))
    items = _items(home)
    if login:
        item = next((i for i in items if i["id"] == item_id), None)
        if item is None:
            return RunResult(EXIT_UNKNOWN, f"unknown item {item_id}")
        if item["kind"] != "hold.credentials" or item.get("class") != "needs-you":
            return RunResult(EXIT_REFUSED, "--login opens a login terminal only for an open "
                                           "log-in item")
        if os.name == "nt":
            from . import attention_windows

            return attention_windows.run_item(home, item, item_id, args=[], plan=None,
                                              login=True, brief=None)
        terminal = resolve_terminal(home)
        if terminal is None:
            return RunResult(EXIT_NO_TERMINAL, "no terminal found: open one yourself, run "
                                               "`claude`, then type /login", command="claude")
        unit = RUN_UNIT_PREFIX + item_id[len("att-"):]
        argv = ["--user", "--collect", "--quiet", f"--unit={unit}",
                f"--working-directory={_working_directory(None)}", "--", *terminal, "claude"]
        ok, detail = _launch(home, argv)
        if not ok:
            return RunResult(EXIT_REFUSED, f"the login terminal did not open: {detail}")
        _write_run_record(home, item_id, unit)
        _try_seal(home, item, {"role": "user", "origin": "clicked", "kind": "run", "text": None,
                               "option": "opt-login"})
        return RunResult(EXIT_OK, "A terminal is open running claude: type /login there.",
                         unit=unit, argv=argv)
    item = _approved_for(items, item_id, home)
    if item is None:
        other = next((i for i in items if i["id"] == item_id), None)
        finished = _done_for(items, item_id)
        if other is None and finished is not None:
            # Contract §4.6: 3 is "not approved (... done ...)". The approved
            # item's id is gone once its work is done (the done item has its
            # own id), so the done item is looked up by where it came from.
            return RunResult(EXIT_REFUSED, (
                f"{item_id} is already done ({finished['id']}); there is nothing to run. To "
                "change what was done, answer on that item in your own words"
            ))
        if other is None:
            return RunResult(EXIT_UNKNOWN, f"unknown item {item_id}")
        state = other.get("state")
        return RunResult(EXIT_REFUSED, (
            "the sudo steps come first: run them, then click I ran it" if state == "awaiting-sudo"
            else f"{item_id} is not approved (it is {state}); approve it first"
        ))
    claim_row = attention._claim(home, item["id"], _now())  # noqa: SLF001
    if claim_row is not None:
        return RunResult(EXIT_REFUSED, (
            f"a session ({claim_row.get('session')}) is carrying it out now"
        ))
    reason = billing_route(dict(os.environ), provider=_provider(home))
    if reason is not None:
        return RunResult(EXIT_MONEY, f"not launched: it would spend money ({reason}); nothing was sent")
    brief = _write_brief(home, item["id"], str(item.get("title") or ""))
    first_line = _brief_text(item["id"], str(item.get("title") or "")).splitlines()[0]
    message = f"{first_line} Read {brief} and follow it."
    if os.name == "nt":
        from . import attention_windows

        return attention_windows.run_item(home, item, item["id"], args=[message],
                                          plan=item.get("_plan"), login=False, brief=brief)
    terminal = resolve_terminal(home)
    if terminal is None:
        command = f"claude {shlex.quote(message)}"
        return RunResult(EXIT_NO_TERMINAL, (
            f"no terminal found. The brief is at {brief}; open a terminal and run: {command}"
        ), brief=str(brief), command=command)
    unit = attention.run_unit(item["id"])
    # Walk fixes gate r1 F4: a terminal launched for this approval before
    # (a run record exists) may still be open and waiting for the person;
    # then no second one is opened and the person is told so in words.
    if attention._run_record(home, item["id"]) is not None and _unit_still_open(unit):  # noqa: SLF001
        return RunResult(EXIT_REFUSED, ALREADY_OPEN_MESSAGE, unit=unit, brief=str(brief),
                         already_open=True)
    plan = item.get("_plan") if isinstance(item.get("_plan"), dict) else None
    argv = ["--user", "--collect", "--quiet", f"--unit={unit}",
            f"--working-directory={_working_directory(plan)}", "--", *terminal, "claude", message]
    ok, detail = _launch(home, argv)
    if not ok:
        return RunResult(EXIT_REFUSED, f"the terminal did not open: {detail}", brief=str(brief))
    _write_run_record(home, item["id"], unit)
    _try_seal(home, item, {"role": "user", "origin": "clicked", "kind": "run", "text": None,
                           "option": None})
    return RunResult(EXIT_OK, f"Running in a terminal (started {chrono.now_iso()}).",
                     unit=unit, brief=str(brief), argv=argv)


def _done_for(items: list[dict], item_id: str) -> dict | None:
    """The ``decided.approved-done`` item that *item_id* (the done item,
    the approved item it replaced, or the needs-you item before that)
    names, or ``None``."""
    for item in items:
        if item["kind"] != "decided.approved-done":
            continue
        approved_id = attention.item_id("approved.pending", str(item.get("subject")))
        if item_id in (item["id"], approved_id, item.get("_source_item")):
            return item
    return None


def _try_seal(home: Path, item: dict, row: dict) -> int | None:
    """A transcript row that records an act already done: a STOPPED ledger
    keeps it on this machine instead of failing the act."""
    try:
        sealed = workspace.append(
            home, item["id"], [row],
            header={"item_kind": item.get("kind"), "subject": item.get("subject"),
                    "title": item.get("title")},
        )
    except (gitops.GitOpsError, OSError):
        return None
    return sealed[0] if sealed else None


# ------------------------------------------------------------------ fix


def fix(home: Path | str, item_id: str, option: str) -> str:
    """``self-learn attention fix <id> --option opt-restart`` (§3.4.8):
    ``systemctl --user reset-failed`` then ``restart``, for
    ``self-learn-host.service`` only, each bounded to 10 s."""
    home = Path(home)
    if _agent():
        raise AnswerError(
            "refused from an agent's shell: restarting self-learn from the inbox is the "
            "person's click", EXIT_USAGE,
        )
    item = _find(home, item_id)
    if item is None:
        raise AnswerError(f"unknown item {item_id}", EXIT_UNKNOWN)
    if item["kind"] != "broken.host" or option != "opt-restart":
        raise AnswerError(f"{item_id} has no option {option!r} to fix with", EXIT_REFUSED)
    if os.name == "nt":
        from . import attention_windows

        try:
            said = attention_windows.fix(home)
        except attention_windows.SessionError as exc:
            raise AnswerError(str(exc), EXIT_REFUSED) from exc
        _try_seal(home, item, {"role": "user", "origin": "clicked", "kind": "fix", "text": None,
                               "option": option})
        return said
    binary = shutil.which("systemctl")
    if binary is None:
        raise AnswerError("systemctl is not on PATH", EXIT_REFUSED)
    for verb in ("reset-failed", "restart"):
        try:
            proc = subprocess.run(
                [binary, "--user", verb, HOST_UNIT], capture_output=True, text=True,
                timeout=FIX_TIMEOUT_SECS, check=False, stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise AnswerError(f"systemctl --user {verb} {HOST_UNIT} failed: {exc}", EXIT_REFUSED) from exc
        if proc.returncode != 0:
            raise AnswerError(
                f"systemctl --user {verb} {HOST_UNIT} exited {proc.returncode}: "
                f"{str(proc.stderr or proc.stdout or '').strip()[:400]}", EXIT_REFUSED,
            )
    _try_seal(home, item, {"role": "user", "origin": "clicked", "kind": "fix", "text": None,
                           "option": option})
    return f"{HOST_UNIT} restarted; the item ends when its heartbeat is fresh again"


# ------------------------------------------------------------------ stop


#: A unit `attention run` launched, as a cgroup path segment
#: (``RUN_UNIT_PREFIX`` + 12 hex + ``.service``).
_RUN_UNIT_SEGMENT_RE = re.compile(r"^(self-learn-run-[0-9a-f]{12})\.service$")
#: Where the claiming process's cgroup is read (a test points it elsewhere).
_CGROUP_PATH = Path("/proc/self/cgroup")
#: ``systemctl is-active`` answers that mean the unit still runs.
_STILL_RUNNING = frozenset({"active", "activating", "deactivating", "reloading", "refreshing"})
STOPPED_MESSAGE = (
    "Stopped. The terminal opened for this work is closed, so its session can change nothing "
    "more. A step it was in the middle of stopped where it was and was not undone, and "
    "anything it had already changed stays changed. Your approval still stands but nothing is "
    "carrying it out: choose a different answer, or Run it now to start again."
)
ALREADY_CLOSED_MESSAGE = (
    "The terminal opened for this work had already closed, so its session could change "
    "nothing more; its hold on the work is cleared. Anything it changed before it closed "
    "stays changed. Your approval still stands but nothing is carrying it out: choose a "
    "different answer, or Run it now to start again."
)


#: Walk fixes gate r1 F4: what `attention run` says when this approval's
#: terminal (its unit) is still open: it may be waiting for the person.
ALREADY_OPEN_MESSAGE = (
    "A terminal for this is already open: the one opened for it earlier is still running, and "
    "no session in it has started the work yet. It may be waiting for you to answer a question "
    "or allow a permission there: answer it in that terminal and the work starts. If you would "
    "rather start again, close that terminal first, then open a new one here."
)


def _unit_still_open(unit: str) -> bool:
    """Whether *unit* (this approval's own run unit, `attention.run_unit`)
    still runs: one bounded ``systemctl --user is-active``. ``False`` when
    systemctl is missing or cannot answer: the launch then goes ahead and
    systemd itself refuses a second unit of the same name."""
    binary = shutil.which("systemctl")
    if binary is None:
        return False
    try:
        return _unit_state(binary, unit) in _STILL_RUNNING
    except AnswerError:
        return False


def _unit_state(binary: str, unit: str) -> str:
    try:
        proc = subprocess.run(
            [binary, "--user", "is-active", unit], capture_output=True, text=True,
            timeout=STOP_TIMEOUT_SECS, check=False, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AnswerError(f"systemctl --user is-active {unit} failed: {exc}", EXIT_REFUSED) from exc
    state = str(proc.stdout or "").strip()
    if ((state in _STILL_RUNNING and proc.returncode in (0, 3))
            or (state in {"inactive", "failed"} and proc.returncode in (0, 3))):
        return state
    diagnostic = str(proc.stderr or "").strip() or state or "no state returned"
    raise AnswerError(f"systemctl could not verify {unit} (exit {proc.returncode}): {diagnostic}",
                      EXIT_REFUSED)


def _mark_run_stopped(home: Path, item_id: str, record: dict) -> None:
    """The run record (cache) gains ``stopped_at``: the reader then counts
    the launch as stopped, not running."""
    target = _cache(home) / "attention" / "runs" / f"{item_id}.json"
    fsops.atomic_write(target, json.dumps({**record, "stopped_at": chrono.now_iso()}) + "\n",
                       fsync=False)


def stop(home: Path | str, item_id: str) -> str:
    """``self-learn attention stop <id>`` (follow-ups 2, gap 2): the page's
    "Stop it" on approved work a session has claimed. A new answer is
    refused while a live claim holds the work (:func:`answer`), because a
    different answer cannot reach a session already carrying it out; this
    is the one honest way to change course then. It acts only on a claim
    made in the terminal this page launched (``attention.stoppable``): it
    stops that unit (``systemctl --user stop``, bounded), checks it no
    longer runs, marks the launch stopped and clears the claim (both
    cache), and seals a workspace row ``kind: stop``. It undoes nothing the
    session already did, and the approval stands until the person answers
    otherwise. Refused from an agent's shell (64): it acts on the person's
    click. Exits 2 when *item_id* is not approved work, 3 when nothing
    holds a claim, the claim is a session the page did not open, or the
    unit would not stop."""
    home = Path(home)
    if _agent():
        raise AnswerError(
            "refused from an agent's shell: stopping work the person approved is the person's "
            "click", EXIT_USAGE,
        )
    item = _approved_for(_items(home), item_id)
    if item is None or item["kind"] != "approved.pending":
        raise AnswerError(f"{item_id} is not approved work being carried out", EXIT_UNKNOWN)
    with _claim_lock(home, item["id"]):
        return _stop_claimed(home, item)


def _stop_claimed(home: Path, item: dict) -> str:
    claim_row = attention._claim(home, item["id"], _now())  # noqa: SLF001
    if claim_row is None:
        raise AnswerError(
            "no session has claimed it, so there is nothing to stop: a different answer is "
            "taken now, and a session that tries to claim the work afterwards is refused and "
            "changes nothing", EXIT_REFUSED,
        )
    record = attention._run_record(home, item["id"])  # noqa: SLF001
    # Gate r1 F1/F2: only a claim made from inside the unit the page
    # launched for THIS approval (this item's own unit name) is stoppable.
    # Any other claim is left exactly as it is: the page cannot stop that
    # session, so it never releases its hold either.
    if record is None or not attention.stoppable(
        record, claim_row, item_id=item["id"], approved_at=item.get("_approved_at"),
    ):
        raise AnswerError(
            f"{attention.NOT_OURS_REASON} (session {claim_row.get('session')}); the page cannot "
            "stop it, and its hold on the work stays", EXIT_REFUSED,
        )
    unit = attention.run_unit(item["id"])
    if os.name == "nt":
        from . import attention_windows

        # Under the item's lock: the record and claim read again, the same
        # launch on both, then that session ended, the record marked
        # stopped and that claim (only) cleared.
        try:
            ended = attention_windows.stop_session(home, item["id"], unit)
        except attention_windows.SessionError as exc:
            raise AnswerError(str(exc), EXIT_REFUSED) from exc
        _try_seal(home, item, {"role": "user", "origin": "clicked", "kind": "stop", "text": None,
                               "option": None})
        return STOPPED_MESSAGE if ended else ALREADY_CLOSED_MESSAGE
    binary = shutil.which("systemctl")
    if binary is None:
        raise AnswerError("systemctl is not on PATH", EXIT_REFUSED)
    message = ALREADY_CLOSED_MESSAGE
    if _unit_state(binary, unit) in _STILL_RUNNING:
        try:
            subprocess.run(
                [binary, "--user", "stop", unit], capture_output=True, text=True,
                timeout=STOP_TIMEOUT_SECS, check=False, stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise AnswerError(f"systemctl --user stop {unit} failed: {exc}", EXIT_REFUSED) from exc
        state = _unit_state(binary, unit)
        if state in _STILL_RUNNING:
            raise AnswerError(
                f"{unit} did not stop (systemd says it is {state}); nothing else was changed",
                EXIT_REFUSED,
            )
        message = STOPPED_MESSAGE
    _mark_run_stopped(home, item["id"], record)
    _clear_claim(home, item["id"], claim_row["session"])
    _try_seal(home, item, {"role": "user", "origin": "clicked", "kind": "stop", "text": None,
                           "option": None})
    return message


# ------------------------------------------------------------------ claim and done


def _claim_path(home: Path, item_id: str) -> Path:
    return _cache(home) / "attention" / "claims" / f"{item_id}.json"


def caller_unit() -> str | None:
    """Gate r1 F1: the ``self-learn-run-<12 hex>`` unit this process runs
    in, read from its cgroup (``/proc/self/cgroup``: a session ``attention
    run`` launched, and every command it runs, live in that transient
    unit's cgroup), or ``None`` when it runs anywhere else or the file
    cannot be read. A claim records it, so "Stop it" can tell the terminal
    the page opened from any other session."""
    try:
        # Gate r2 R2-1: a path that is not UTF-8 never fails the claim;
        # a run unit name is ASCII, so a replaced byte cannot fake one.
        text = _CGROUP_PATH.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        path = line.split(":", 2)[-1]
        for segment in reversed(path.split("/")):
            match = _RUN_UNIT_SEGMENT_RE.fullmatch(segment)
            if match is not None:
                return match.group(1)
    return None


def _write_claim(home: Path, item_id: str, session: str) -> None:
    """``<cache>/attention/claims/<id>.json`` (cache only; 2-hour TTL):
    ``{session, at, unit}``, ``unit`` the caller's own run unit or null
    (gate r1 F1)."""
    if os.name == "nt":
        # Windows: the caller's run unit is the item's own, when this
        # process is in the job its run record names (no cgroup there); the
        # claim records that job. A process of a launch the record does not
        # cover is refused.
        from . import attention_windows

        unit = attention.run_unit(item_id)
        try:
            job = attention_windows.caller_job(home, attention._run_record(home, item_id), unit)  # noqa: SLF001
        except attention_windows.SessionError as exc:
            raise AnswerError(str(exc), EXIT_REFUSED) from exc
        attention_windows.write_claim(home, item_id, session, unit if job else None, job)
        return
    target = _claim_path(home, item_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(
        target,
        json.dumps({"session": session, "at": chrono.now_iso(), "unit": caller_unit()}) + "\n",
        fsync=False,
    )


@contextmanager
def _claim_lock(home: Path, item_id: str):
    if os.name == "nt":
        # The Windows claim writer and stop verb lock the named job.
        yield
        return
    path = _claim_path(home, item_id).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with locks.open_lock(path, purpose="private") as fh:
        try:
            lease = locks.acquire(fh.fileno(), path=path, wait=gitops.COMMIT_LOCK_TIMEOUT)
        except BlockingIOError as exc:
            raise AnswerError("another session is updating this claim", EXIT_REFUSED) from exc
        try:
            yield
        finally:
            lease.release()


def _clear_claim(home: Path, item_id: str, session: str) -> None:
    """Remove a claim once its work is done (cache only)."""
    target = _claim_path(home, item_id)
    try:
        owner = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(owner, dict) and owner.get("session") == session:
        target.unlink(missing_ok=True)


def _approved_or_refuse(home: Path, item_id: str, code: int = EXIT_UNKNOWN) -> dict:
    item = _approved_for(_items(home), item_id, home)
    if item is None:
        raise AnswerError(
            f"{item_id} is not an approved change waiting to be carried out (it is done, or the "
            "person changed their answer before it was claimed); change nothing", code,
        )
    return item


def claim(home: Path | str, item_id: str, session: str) -> dict:
    """``attention claim <id> --session ID`` (§3.4.7): the carrying-out
    session says it is on it. Another session's live claim refuses (3)."""
    home = Path(home)
    session = (session or "").strip()
    if not session:
        raise AnswerError("claim needs --session (your $CLAUDE_CODE_SESSION_ID)", EXIT_USAGE)
    item = _approved_or_refuse(home, item_id)
    with _claim_lock(home, item["id"]):
        current = attention._claim(home, item["id"], _now())  # noqa: SLF001
        if current is not None and current.get("session") != session:
            raise AnswerError(
                f"{item['id']} is claimed by session {current.get('session')} (since "
                f"{current.get('at')}); one session carries it out", EXIT_REFUSED,
            )
        _write_claim(home, item["id"], session)
        # Gate r2 NIT 2: the person may have changed their answer between the
        # read above and the write. `answer` reads the claim again after its
        # commit; reading the items again here means one side always sees the
        # other. Changed: the claim goes, and the session changes nothing.
        try:
            _approved_or_refuse(home, item["id"])
        except AnswerError:
            _clear_claim(home, item["id"], session)
            raise
        return item


def done(home: Path | str, item_id: str, *, session: str, note: str | None,
         failed: bool = False) -> str:
    """``attention done <id> --note TEXT --session ID [--failed]`` (§3.4.7):
    only the session holding the live claim closes the work. Appends an
    ``attention/outcomes.jsonl`` row; ``--failed`` returns the item to the
    person with the reason first among its evidence, and the approval no
    longer stands."""
    home = Path(home)
    if not (note or "").strip():
        raise AnswerError("done needs --note saying what you did or found", EXIT_USAGE)
    # Accept the id of the originating ask as well as the approval itself.
    active = _approved_for(_items(home), item_id, home)
    canonical = active["id"] if active else next(
        (r["item"] for r in reversed(attention._outcomes(home)) if r.get("source_item") == item_id),
        item_id)
    if not workspace.ITEM_ID_RE.fullmatch(canonical):
        raise AnswerError("unknown approval", EXIT_UNKNOWN)
    with _claim_lock(home, canonical):
        return _finish_claim(home, item_id, session=session, note=note, failed=failed)


def _finish_claim(home: Path, item_id: str, *, session: str, note: str | None, failed: bool) -> str:
    stopped = _ledger_stopped(home)
    if stopped and not (failed and _held_approval(home, item_id) is not None):
        raise _held()
    session = (session or "").strip()
    if not stopped:
        # Finish an interrupted append before deciding whether this is a
        # new completion or a retry after the original commit.
        with intents.ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
    try:
        item = _approved_or_refuse(home, item_id)
    except AnswerError:
        for row in reversed(attention._outcomes(home)):
            if item_id not in (row.get("item"), row.get("source_item")):
                continue
            if (session and row.get("session") == session and row.get("note") == note
                    and row.get("result") == ("failed" if failed else "done")):
                _ensure_outcome_committed(home, row)
                prior_id = row["item"]
                current = attention._claim(home, prior_id, _now())
                if current and current.get("session") == session:
                    _clear_claim(home, prior_id, session)
                return row["id"]
            break
        raise
    current = attention._claim(home, item["id"], _now())
    if current is None or current.get("session") != session:
        claimant = (
            f"session {current.get('session')} holds the claim" if current is not None
            else "no session holds a live claim (run `attention claim` first)"
        )
        raise AnswerError(f"{item['id']}: {claimant}; nothing was recorded", EXIT_REFUSED)
    if stopped:
        # Gate r1 NIT 8: "Have an agent look at it" on a STOPPED ledger, and
        # the session decided not to clear the intent. Nothing can be
        # committed, and nothing was: the click was only held on this
        # machine. The held click and the claim are dropped, so the item is
        # the person's again at once (not "running" until the claim lapses),
        # and the session's finding is kept as a pending transcript row.
        _clear_held_approval(home, item["id"])
        _clear_claim(home, item["id"], session)
        _try_seal(home, item, {
            "role": "system", "origin": "system", "kind": "note",
            "text": "The agent stopped and changed nothing more: " + str(note),
        })
        return "nothing committed (the ledger is STOPPED); the item is yours again"
    held = _held_approval(home, item["id"])
    if held is not None:
        from .overseer import conversation

        conversation.record_choice(home, held)
        _clear_held_approval(home, item["id"])
    outcome = append_outcome(home, {
        "item": item["id"], "subject": item.get("subject"),
        "source_item": item.get("_source_item"), "approved_at": item.get("_approved_at"),
        "result": "failed" if failed else "done", "note": note, "session": session,
        "by": _actor(),
    })
    _clear_claim(home, item["id"], session)
    _try_seal(home, item, {
        "role": "system", "origin": "system", "kind": "note",
        "text": ("The agent stopped and changed nothing more: " if failed
                 else "Carried out by an agent: ") + str(note),
    })
    return outcome


# ------------------------------------------------------------------ undo


def redo_offered(home: Path | str, item_id: str) -> bool:
    """Whether the item's last undo/redo row is an undo (so redo is what the
    page offers next)."""
    try:
        rows = workspace.rows(home, item_id)
    except Exception:  # noqa: BLE001
        return False
    acts = [r.get("kind") for r in rows if r.get("kind") in ("undo", "redo")]
    return bool(acts) and acts[-1] == "undo"


def _authorized(home: Path, surface: str, note: str | None) -> attribution.Authority | None:
    from . import grants

    try:
        return grants.authorize(home, surface, note=note)
    except grants.GrantError as exc:
        raise AnswerError(f"{surface}: {exc}", exc.exit_code) from exc


def _run_argv(home: Path, argv: list[str], *, note: str, no_push: bool) -> str:
    """Run one inverse (or redo) of a decided item, given as the argv after
    ``self-learn`` (``attention._grant_use_undo``'s form), through the
    library function of that verb. Person-only verbs run under
    ``grants.authorize`` from an agent's shell, and are themselves a grant
    use then."""
    from . import grant_uses, hosts, skill_writer
    from .skill_writer import rename as rename_skill  # as skill_cli: not a Path.rename

    words = [w for w in argv]
    if words[:2] == ["config", "set"] and len(words) >= 3:
        name = words[2]
        value = words[4] if len(words) >= 5 and words[3] == "--" else (words[3] if len(words) >= 4 else "")
        verb, args = "config set", [name, value]
    elif words[:2] == ["config", "unset"] and len(words) >= 3:
        name, verb, args = words[2], "config unset", [words[2]]
    elif words[:2] == ["host", "remove"] and len(words) >= 3:
        verb, args = "host remove", words[2:]
    elif words[:2] == ["host", "add"] and len(words) >= 3:
        verb, args = "host add", words[2:]
    elif words[:2] == ["host", "set-mode"] and len(words) >= 4:
        verb, args = "host set-mode", words[2:]
    elif words[:2] == ["skill", "retire"] and len(words) >= 3:
        verb, args = "skill retire", words[2:]
    elif words[:2] == ["skill", "rename"] and len(words) >= 4:
        verb, args = "skill rename", words[2:]
    elif words[:2] == ["skill", "write"] and len(words) >= 5 and words[3] == "--from":
        # The redo of a written skill (gate r1 MINOR 6): its grant-use row
        # keeps `<name> --from <folder>` (`skill_cli._use_args`).
        verb, args = "skill write", words[2:5]
    elif words[:2] == ["skill", "veto"] and len(words) >= 3:
        verb, args = "skill veto", words[2:]
    else:
        raise AnswerError(f"no inverse can be run for `self-learn {' '.join(words)}`", EXIT_REFUSED)
    granted = _authorized(home, verb, note)
    prior: Any = None
    if verb.startswith("config"):
        from . import cli as cli_mod  # lazy: cli imports this module through attention_cli

        prior = cli_mod._config_prior(home, args[0])  # noqa: SLF001
    use = grant_uses.GrantUse(home, verb, list(args), prior=prior) if granted is not None else None
    kind = "skills-root" if "--skills-root" in args else "project"
    path = args[0] if args else ""
    by = "agent" if granted else "human"
    files: Any = None
    if verb == "skill write":
        if not Path(args[2]).is_absolute():
            # Gate r2 NIT 4: `skill_cli._use_args` keeps `--from` as typed;
            # a relative folder would resolve against this process's working
            # directory, not the one the write ran in, and could name a
            # different folder of the same name.
            raise AnswerError(
                f"the skill cannot be written again: its draft folder was recorded as "
                f"{args[2]}, relative to a shell this page cannot know; nothing was run. Say "
                "in your own words what you want instead", EXIT_REFUSED,
            )
        try:
            files = skill_writer.read_draft_dir(args[2])
        except (ValueError, OSError) as exc:
            raise AnswerError(
                f"the skill cannot be written again: its draft folder {args[2]} cannot be read "
                f"({exc}); nothing was run. Say in your own words what you want instead",
                EXIT_REFUSED,
            ) from exc
    try:
        with attribution.acting(granted, use=use):
            if verb == "config set":
                settings.config_set(home, args[0], args[1], note=note)
            elif verb == "config unset":
                settings.config_unset(home, args[0], note=note)
            elif verb == "host remove":
                hosts.host_remove(home, path, registration=kind, note=note)
            elif verb == "host add":
                mode = args[args.index("--mode") + 1] if "--mode" in args else "plain"
                hosts.host_add(home, path, kind, mode=mode, note=note)
            elif verb == "host set-mode":
                hosts.host_set_mode(home, path, args[1], registration=kind, note=note)
            elif verb == "skill retire":
                outcome = skill_writer.retire(home, args[0], case=None, by=by, no_push=no_push)
                if not outcome.ok:
                    if use is not None:
                        use.applies = False
                    raise AnswerError(f"skill retire refused: {'; '.join(outcome.problems)}",
                                      EXIT_REFUSED)
            elif verb == "skill write":
                written = skill_writer.write(home, args[0], files, case=None, by=by,
                                             no_push=no_push)
                if not written.ok:
                    if use is not None:
                        use.applies = False
                    raise AnswerError(f"skill write refused: {'; '.join(written.problems)}",
                                      EXIT_REFUSED)
            elif verb == "skill veto":
                from . import skill_requests

                rename_to = args[args.index("--rename-to") + 1] if "--rename-to" in args[:-1] else None
                vetoed = skill_requests.veto(
                    home, args[0], by=by, rename_to=rename_to, no_push=no_push,
                    grant=granted.ref if granted is not None and granted.kind == "grant" else None,
                )
                if not vetoed.ok:
                    if use is not None:
                        use.applies = False
                    raise AnswerError(f"skill veto refused: {'; '.join(vetoed.problems)}",
                                      EXIT_REFUSED)
            else:
                outcome2 = rename_skill(home, args[0], args[1], case=None,
                                               by=by, no_push=no_push)
                if not outcome2.ok:
                    if use is not None:
                        use.applies = False
                    raise AnswerError(f"skill rename refused: {'; '.join(outcome2.problems)}",
                                      EXIT_REFUSED)
    except (hosts.HostsError, settings.SettingsError) as exc:
        raise AnswerError(f"{verb} refused: {exc}", EXIT_REFUSED) from exc
    return f"self-learn {verb} {' '.join(args)}".strip()


def undo(home: Path | str, item_id: str, *, redo: bool = False, note: str | None = None,
         no_push: bool = False) -> str:
    """``self-learn attention undo <id> [--redo]`` (§3.4.6). Returns what
    was run. From an agent's shell it needs ``--note`` and is stamped ``By:
    agent`` (its own act); from the page it is the person's, noted "undone
    from the inbox"."""
    from . import ledger_ops, verbs
    from .overseer import conversation

    home = Path(home)
    agent = _agent()
    if agent and not (note or "").strip():
        raise AnswerError(
            "from an agent's shell undo needs --note TEXT saying why; the ledger records it as "
            f"By: agent (agent shell detected: {', '.join(settings.agent_caller_markers())})",
            EXIT_USAGE,
        )
    reason = (note or "").strip() or ("redone from the inbox" if redo else "undone from the inbox")
    if _ledger_stopped(home):
        raise _held()
    item = _find(home, item_id)
    if item is None and redo and workspace.ITEM_ID_RE.fullmatch(item_id):
        rows = workspace.rows(home, item_id)
        action = next((r for r in reversed(rows) if r.get("kind") in {"undo", "redo"}), {})
        reg = action.get("registration")
        if (action.get("kind") == "undo" and isinstance(reg, dict) and reg.get("item") == item_id
                and reg.get("kind") in {"project", "skills-root"} and isinstance(reg.get("path"), str)):
            item = attention._new_item("decided.registration", reg["subject"], title=reg["path"],
                                       since=action.get("at"), registration=reg)
            if item["id"] != item_id:
                item = None
    if item is None:
        raise AnswerError(f"unknown item {item_id}", EXIT_UNKNOWN)
    kind = item["kind"]
    if kind not in UNDO_KINDS:
        raise AnswerError(
            f"{item_id} ({kind}) has no one-click inverse; tell it in your own words instead",
            EXIT_REFUSED,
        )
    try:
        if kind == "decided.hook-activated":
            lesson = str(item.get("_lesson") or "")
            verb_fn = verbs.hook_activate if redo else verbs.hook_deactivate
            verb_fn(home, lesson, no_push=no_push, by="agent" if agent else None, note=reason)
            did = f"hook {'activate' if redo else 'deactivate'} {lesson}"
        elif kind == "decided.registration":
            registration = item.get("_registration") or {}
            path, reg_kind = str(registration.get("path")), str(registration.get("kind"))
            flag = "--skills-root" if reg_kind == "skills-root" else "--project"
            argv = (["host", "add", path, *(["--skills-root"] if reg_kind == "skills-root" else []),
                     "--mode", "plain"] if redo else ["host", "remove", path, flag])
            did = _run_argv(home, argv, note=reason, no_push=no_push)
        elif kind == "decided.skill":
            argv_raw = item.get("_undo_verb")
            if redo or not isinstance(argv_raw, list):
                raise AnswerError("a skill decision is redone in words only", EXIT_REFUSED)
            did = _run_argv(home, [str(a) for a in argv_raw], note=reason, no_push=no_push)
        elif kind == "decided.grant-use":
            row = item.get("_grant_use") or {}
            if redo:
                argv = [*str(row.get("verb") or "").split(), *[str(a) for a in row.get("args") or []]]
                if argv[:2] == ["config", "set"] and len(argv) == 4:
                    argv = [*argv[:3], "--", argv[3]]
            else:
                raw = item.get("_undo_verb")
                if not isinstance(raw, list):
                    raise AnswerError(f"{item_id} has no recorded inverse", EXIT_REFUSED)
                argv = [str(a) for a in raw]
            did = _run_argv(home, argv, note=reason, no_push=no_push)
        else:  # decided.withdrawn
            if redo:
                raise AnswerError("a reopened question has no redo", EXIT_REFUSED)
            conversation.reopen(home, str(item.get("subject")))
            did = f"reopened {item.get('subject')}"
    except verbs.VerbError as exc:
        raise AnswerError(f"{exc}", EXIT_REFUSED) from exc
    except conversation.ConversationError as exc:
        raise AnswerError(f"{exc}", EXIT_REFUSED) from exc
    except ledger_ops.LedgerOpsError as exc:
        # Integration of 2026-10-31c (found by the ui-workspace lane in its
        # walk world): an inverse whose record is gone (RecordNotFound) is
        # refused in words, never an unhandled traceback.
        raise AnswerError(f"the inverse could not be run: {exc}", EXIT_REFUSED) from exc
    _try_seal(home, item, {"role": "user" if not agent else "agent",
                           "origin": "clicked" if not agent else "agent",
                           "kind": "redo" if redo else "undo", "text": None, "option": None,
                           **({"registration": {**item["_registration"], "item": item_id,
                                                "subject": item["subject"]}}
                              if kind == "decided.registration" else {})})
    return did
