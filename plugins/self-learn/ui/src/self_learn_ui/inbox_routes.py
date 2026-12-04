"""inbox_routes.py — the inbox and its decision workspace (attention
round, design r2 §2, §3.5-§3.7; routes contract §4.7; the user's answer 10
and decision C4).

The page one click from the tray: the item list beside the selected item's
workspace, which holds everything needed to decide in one place — the
question in plain words, why it needs the person, what happens meanwhile,
the recommendation and the alternatives, every piece of evidence readable
in place, one-click options plus a reply box, and an "ask about this"
conversation with an agent that already holds the item's context.

The rules this module keeps (the same as :mod:`self_learn_ui.routes`):

- every read goes through :mod:`self_learn_ui.ledger` (``attention --json``,
  ``attention packet <id> --json``, the workspace transcript);
- every mutation goes through the app's :class:`VerbRunner`
  (``attention answer|undo|feedback|seen|run|fix|stop``, ``case refreeze``);
- ask turns and ``attention check-login`` go through the app's
  :class:`self_learn_ui.ask_runner.AskRunner`, never the verb runner, so a
  click never waits behind a model call;
- the reply text reaches the verb as ``--text-file`` (0600, deleted after
  the run), never as argv;
- the server decides nothing the verbs decide: which origin a reply has
  (typed, a draft accepted or edited) is the answer verb's call from the
  ``draft_id`` and the text; this module only forwards them.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, Response

import self_learn.primitives.chrono as chrono
import self_learn.primitives.fsops as fsops

from . import ledger, report_view, summary_routes, uilog
from .ask_runner import AskRunner, build_ask_runner
from .keymap import ARMED_HOW, INBOX_HELP_INTRO, inbox_keymap_as_dicts, inbox_keymap_json
from .runner import RunResult

router = APIRouter()

__all__ = [
    "KEY_ORDER",
    "NAVIGATE_PREFIXES",
    "inbox_order",
    "publish_attention",
    "router",
    "starter_chips",
]

#: §2.1 item 1: needs-you by key, in this order.
KEY_ORDER = ("credentials", "broken", "money", "sudo", "conflict", "system-change",
             "foreign-history")
#: The key in words (the chip and the list): mirrors the CLI's own
#: ``attention.KEY_WORDS``; the CLI's sentence is used whenever the packet
#: carries one.
KEY_CHIP = {
    "credentials": "log in",
    "broken": "self-learn is broken",
    "money": "spending money",
    "sudo": "a sudo step",
    "conflict": "two of your statements disagree",
    "system-change": "a change to your system",
    "foreign-history": "another repository's history",
}
CLASS_WORDS = {"needs-you": "Needs you", "decided": "Decided", "approved": "Being carried out"}
#: §4.7 /navigate: the only pages a navigate envelope may send a window to.
NAVIGATE_PREFIXES = ("/inbox", "/overseer-report")
_NAVIGATE_RE = re.compile(r"^/(inbox|overseer-report)(/[A-Za-z0-9._~-]*)*/?$")
_ITEM_ID_RE = re.compile(r"^att-[0-9a-f]{12}$")
_OPTION_ID_RE = re.compile(r"^opt-[a-z0-9-]{1,48}$")
_DRAFT_ID_RE = re.compile(r"^drf-[0-9a-f]{8}$")
#: The approve-with-sudo arming and the "pick an option" line need the plan.
#: Walk fixes, item 2: this line says only what words alone do; how the
#: box's text is recorded is the provenance line's, which never repeats it.
PLAN_LINE = ("Words alone do not decide this: to decide, pick an option. Words in the box go "
             "with the option you click, as its note.")
#: Walk fixes, item 2: the provenance line under the reply box, before
#: anything is typed. It promises nothing the record may not keep.
PROVENANCE_EMPTY = ("Words you write yourself are recorded as your words. Text taken from the "
                    "agent's answers or drafts is recorded as the agent's, not as yours.")
PROVENANCE_CHECKING = "Checking how this would be recorded…"
#: Walk fixes, item 7: a launch no session has claimed after this long is
#: treated as failed (the terminal did not open, or was closed before it
#: started), and the page offers a new terminal.
UNCLAIMED_LAUNCH_SECS = 120
WORDS_ALONE_LINE = ("Recorded as your words. The overseer reads them on its next run. "
                    "To decide, pick an option.")
#: §2.2: the starter chips, fixed per class by code, never by the model.
_CHIPS_NEEDS = ("What happens if I say no?", "Why does this need me?",
                "What exactly would change?", "Draft a reply for me")
_CHIPS_DECIDED = ("Why was this decided?", "What would undo change?")
_CHIPS_APPROVED = ("What will the agent do?", "Can I still change my answer?")


# ------------------------------------------------------------------ pure helpers


def _parse(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def inbox_order(item: dict) -> tuple:
    """§2.1 item 1, re-applied here so the page never depends on the order
    the reader happened to print: needs-you by key, oldest first; then
    unseen flagged decided items; then other unseen decided items; then
    the work being carried out; then everything already seen, newest first."""
    klass = item.get("class")
    since = str(item.get("since") or item.get("updated_at") or "")
    updated = _parse(item.get("updated_at") or item.get("since"))
    newest_first = -updated.timestamp() if updated is not None else 0.0
    if klass == "needs-you":
        because = item.get("because")
        rank = KEY_ORDER.index(because) if because in KEY_ORDER else len(KEY_ORDER)
        return (0, rank, since, str(item.get("id")))
    if klass == "decided" and not item.get("seen"):
        return (1 if item.get("flagged") else 2, 0, newest_first, str(item.get("id")))
    if klass == "approved":
        return (3, 0, since, str(item.get("id")))
    return (4, 0, newest_first, str(item.get("id")))


def starter_chips(item: dict) -> tuple[str, ...]:
    klass = item.get("class")
    if klass == "decided":
        return _CHIPS_DECIDED
    if klass == "approved":
        return _CHIPS_APPROVED
    return _CHIPS_NEEDS


def _age_words(since: object, now: datetime | None = None) -> str:
    when = _parse(since)
    if when is None:
        return ""
    days = chrono.age_days(when, now or datetime.now(timezone.utc))
    if days < 1:
        return "today"
    if days < 14:
        return f"{days} day{'s' if days != 1 else ''}"
    weeks = days // 7
    return f"{weeks} weeks"


def no_terminal(run: dict, *, login: bool = False) -> dict[str, str | None]:
    """The copy block and its prose for ``attention run``'s exit 5 (no
    terminal found), from the verb's machine-readable fields
    (``RunResult.to_json()``: ``command``, ``brief``; follow-ups 2, gap 3)
    -- never parsed from its sentence. The copy block holds only the
    command (gate r1 finding 3); with no command, the sentence itself is
    the prose and nothing is offered to copy."""
    command = run.get("command")
    command = command.strip() if isinstance(command, str) and command.strip() else None
    brief = run.get("brief")
    if command is None:
        message = str(run.get("message") or "").strip()
        return {"command": None, "lead": message or None}
    if isinstance(brief, str) and brief.strip():
        return {"command": command, "lead": f"The brief it follows is at {brief.strip()}."}
    if login:
        return {"command": command, "lead": "Then type /login in that session, and press Check now."}
    return {"command": command, "lead": None}


def _with_command(run: object, exit_code: int | None = None) -> object:
    """A run result (``{exit, message, command, brief}``) with
    ``command``/``lead`` set for the page when it is the no-terminal
    refusal."""
    if not isinstance(run, dict):
        return run
    code = run.get("exit") if exit_code is None else exit_code
    if code != 5:
        return run
    return {**run, **no_terminal(run)}


def _run_json(result: RunResult) -> dict | None:
    """``attention run --json``'s object (printed on every exit), or
    ``None`` when stdout holds none (an older CLI, or a crash)."""
    try:
        data = json.loads((result.stdout or "").strip() or "null")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def provenance_line(preview: dict) -> dict[str, Any]:
    """Walk fixes, item 2: the ONE line under the reply box saying how the
    box's text would be recorded, from the answer verb's own rule
    (the ``preview`` of the item's ``inbox-item`` read, made by
    ``attention_answers.preview``). ``{line, origin, matched}``."""
    problem = preview.get("problem")
    origin = preview.get("origin")
    matched = preview.get("matched")
    if problem:
        line = f"This would not be recorded: {problem}."
    elif origin is None:
        line = PROVENANCE_EMPTY
    elif origin == "typed":
        line = f"Sending this records it {preview.get('recorded_as') or 'as your words'}."
    else:
        line = f"Sending this records it {preview.get('recorded_as')}, not as your words"
        if origin == "draft-edited" and isinstance(matched, str) and matched:
            shown = matched if len(matched) <= 120 else matched[:119].rstrip() + "…"
            line += (f": it contains the agent's text “{shown}”. To be quoted as your own words, "
                     "say it in your own words.")
        elif origin.startswith("draft-"):
            line += (": it started as the agent's draft. To be quoted as your own words, clear "
                     "the box and write your own.")
        else:
            line += "."
    return {"line": line, "origin": origin, "matched": matched}


#: Walk fixes, item 5: what an undo or a redo did, in plain words, by
#: kind; the verb's own line goes in a small details fold.
UNDO_WORDS = {
    "decided.hook-activated": ("Turned off: the hook no longer runs in new Claude Code sessions.",
                               "Turned back on: the hook runs in every new Claude Code session "
                               "again."),
    "decided.registration": ("Removed: self-learn no longer writes into that repository.",
                             "Registered again, in plain mode: self-learn writes its lines there "
                             "and never commits."),
    "decided.grant-use": ("Undone: what the agent did under your grant is reversed.",
                          "Done again: the agent's act is back in place."),
    "decided.skill": ("Undone: the change to the skill is reversed.", "Done again."),
    "decided.withdrawn": ("Asked again: the question is back under Needs you.", ""),
}


def undo_words(kind: object, *, redo: bool, label: object = None) -> str:
    pair = UNDO_WORDS.get(str(kind))
    if pair is not None and pair[1 if redo else 0]:
        return pair[1 if redo else 0]
    return f"Done: {label}." if label else ("Done again." if redo else "Undone.")


def feedback_words(item: dict, wanted: str) -> str:
    """Walk fixes, item 5: what a "didn't need me" / "should have asked me"
    click changed, in plain words. A code kind's class changes at once
    (answer 7), so the item moves in the list and the line says so; an
    overseer ask's click is evidence the overseer weighs."""
    if str(item.get("kind") or "").startswith("ask."):
        return ("Noted for the overseer: it weighs this when it decides what to ask you. "
                "Nothing else changes now.")
    if wanted == "needs-you":
        return ("Noted: items like this one now wait for you under Needs you, so this one has "
                "moved there in the list. You can change this on the settings page.")
    if wanted == "decided":
        return ("Noted: items like this one no longer wait for you; self-learn decides them and "
                "shows them under Decided for you, so this one has moved there in the list. You "
                "can change this on the settings page.")
    return ("Noted: items like this one no longer show in the inbox. You can change this on the "
            "settings page.")


def launch_unclaimed(item: dict, now: datetime | None = None) -> bool:
    """Walk fixes, item 7: approved work shown as running whose launch no
    session has claimed for :data:`UNCLAIMED_LAUNCH_SECS` (the brief's
    first step is the claim, seconds after the terminal opens): the
    terminal did not open, or was closed before it started."""
    run = item.get("run") if isinstance(item.get("run"), dict) else None
    if item.get("class") != "approved" or item.get("state") != "running" or run is None:
        return False
    if run.get("claimed_by"):
        return False
    at = _parse(run.get("at"))
    if at is None:
        return False
    return ((now or datetime.now(timezone.utc)) - at).total_seconds() >= UNCLAIMED_LAUNCH_SECS


def key_hints(options: list[dict]) -> list[dict]:
    """Walk fixes, item 1: the number key of each option and what it does,
    in words; an option that approves or registers says "approve" or
    "register" plainly. Walk 2 (D2): every key only arms its option (the
    line under the hints says so once, in :data:`ARMED_HOW`'s steps)."""
    out: list[dict] = []
    for index, option in enumerate(options[:4], start=1):
        if option.get("disabled"):
            continue
        effect = option.get("effect")
        if effect == "approve":
            does = f"approve: {option.get('label')}"
        elif effect == "register":
            does = f"register: {option.get('label')}"
        else:
            does = str(option.get("label"))
        out.append({"key": str(index), "does": does})
    return out


#: Walk 2 (D1): decided kinds whose undo turns something off or reverses
#: an applied change, with what the undo and the redo do, in words. Both
#: directions ask once more (a redo re-applies the change: a hook back on,
#: a registration, the agent's act). The one other undo, a withdrawn ask's
#: "ask me anyway", only puts a question back, and stays one click.
UNDO_ARMS = {
    "decided.hook-activated": (
        "turns the hook off: it no longer runs in new Claude Code sessions",
        "turns the hook back on: it runs in every new Claude Code session again"),
    "decided.registration": (
        "removes the registration: self-learn no longer writes into that repository",
        "registers that repository again, in plain mode: self-learn writes its lines there "
        "and never commits"),
    "decided.grant-use": ("reverses what the agent did under your grant",
                          "does what the agent did under your grant again"),
    "decided.skill": ("reverses the change to the skill", "makes the change to the skill again"),
}


def undo_arms(kind: object) -> bool:
    """Walk 2 (D1): whether an undo (or redo) of *kind* asks once more
    whatever input sent it."""
    return str(kind) in UNDO_ARMS


def undo_arm_line(kind: object, *, redo: bool, label: object, keyed: bool) -> str:
    """The armed undo's words: what it will do, plainly (walk 2, D1, D3)."""
    pair = UNDO_ARMS.get(str(kind))
    if pair is not None:
        does = pair[1 if redo else 0]
    else:
        does = undo_words(kind, redo=redo, label=label).rstrip(".")
        does = does[:1].lower() + does[1:] if does else "undoes it"
    line = f"“{label}” {does}." if label else f"This {does}."
    if keyed:
        line += " You pressed a key, and a key never acts on its own."
    return line + " Confirm?"


#: Walk 2 (D3): the receipt's and the armed line's "what happens next",
#: by what the answer is. Lower-case, to follow "You answered “X”: ".
#: Walk 2 gate r1 F3: a sentence about the words sent names whose they are
#: (`{words}`: "your words", or "the agent's draft" by the recorded or
#: previewed provenance), never "your words" for the agent's draft.
NEXT_APPROVE = "it approves this change, and an agent then carries it out in a terminal you can see"
NEXT_WITHDRAW = ("your approval is withdrawn, so nothing will be carried out, and a session that "
                 "tries to claim the work is refused")
NEXT_DECLINE = "nothing will be changed; the overseer reads this on its next run"
NEXT_OTHER = "the overseer reads this on its next run"
NEXT_WORDS_PLAN = ("nothing is decided yet, and the overseer reads {words} on its next run. To "
                   "decide, pick an option")
NEXT_WORDS_RUNNING = ("{words} {are} kept for the overseer and {do} not reach the session carrying it "
                      "out")
NEXT_WORDS_DECIDED = ("the cases behind this decision are told, so the steward decides it again "
                      "with {words}")
NEXT_WORDS_ANSWER = "this answers it, and the overseer reads the answer on its next run"
NEXT_WORDS_CONFLICT = ("this settles it, and the cases that relied on either statement are decided "
                       "again with {words}")
NEXT_RAN_SUDO = "an agent then does the rest in a terminal you can see"
NEXT_CONFLICT = {
    "newer": ("the newer of your two statements holds, and the cases that relied on the older one "
              "are decided again"),
    "older": ("the older of your two statements holds, and the cases that relied on the newer one "
              "are decided again"),
    "both": ("both statements hold as the note says, and the cases that relied on either are "
             "decided again"),
}
#: Walk 2 (D3): what approved work is doing once the approval is recorded.
APPROVED_NOW = {
    "running": "an agent is carrying it out in a terminal you can see",
    "approved": "it is approved, and no terminal is carrying it out yet",
    "awaiting-sudo": ("it waits for its sudo steps, which only you can run: run them, then click "
                      "I ran it"),
    "done": "it is done",
}
#: Walk 2 gate r1 F3: whose words, by provenance.
YOUR_WORDS = "your words"
AGENT_DRAFT = "the agent's draft"


def whose_words(provenance: object) -> str:
    """Walk 2 gate r1 F3: "the agent's draft" when the recorded (or
    previewed) provenance is the agent's draft (`recorded_as` "as the
    agent's draft …", or an origin `draft-accepted`/`draft-edited`),
    else "your words"."""
    text = str(provenance or "")
    return AGENT_DRAFT if (text.startswith("as the agent's draft")
                           or text.startswith("draft-")) else YOUR_WORDS


def _words_in(sentence: str, words: str) -> str:
    agent = words == AGENT_DRAFT
    return sentence.format(words=words, are="is" if agent else "are", do="does" if agent else "do")


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _conflict_side(option: dict | None) -> str:
    from self_learn import attention_answers as sl_answers

    return sl_answers.conflict_side(option)


def answer_next(item: dict, chosen: dict | None, *, has_plan: bool,
                words: str = YOUR_WORDS) -> str:
    """Walk 2 (D1, D3): what an answer does next, in plain words, from the
    item and the option it carries (``None``: words alone or a draft with
    no option). The same sentence is the armed panel's (before) and the
    receipt's (after), so the page says one thing about an answer.
    *words* names whose words were sent (gate r1 F3)."""
    klass = item.get("class")
    if chosen is not None and chosen.get("id") == RAN_SUDO_OPTION:
        return NEXT_RAN_SUDO
    if chosen is None:
        if klass == "approved":
            return _words_in(NEXT_WORDS_RUNNING, words)
        if klass == "decided":
            return _words_in(NEXT_WORDS_DECIDED, words)
        if has_plan:
            return _words_in(NEXT_WORDS_PLAN, words)
        return (_words_in(NEXT_WORDS_CONFLICT, words) if item.get("because") == "conflict"
                else NEXT_WORDS_ANSWER)
    effect = chosen.get("effect")
    if effect == "approve":
        return NEXT_APPROVE
    if klass == "approved":
        return NEXT_WITHDRAW
    via = str(chosen.get("via") or "")
    if via == "refreeze --keep":
        return "your edit stays, and becomes what was decided"
    if via == "refreeze --restore":
        return "the case file goes back to what was decided"
    if effect == "register":
        return "it registers that repository, as the question says"
    if item.get("because") == "conflict":
        return NEXT_CONFLICT[_conflict_side(chosen)]
    if klass == "decided":
        return _words_in(NEXT_WORDS_DECIDED, "the answer")
    if effect == "decline":
        return NEXT_DECLINE
    return NEXT_OTHER


def answer_receipt(item: dict, chosen: dict | None, *, has_plan: bool, state: object,
                   recorded_as: str) -> str:
    """Walk 2 (D3): the receipt names the decision and what happens next,
    in plain words ("You answered “No, keep the manual note”: nothing will
    be changed; the overseer reads this on its next run."). Gate r1 F3:
    the agent's draft is said to be the agent's, by `recorded_as`."""
    effect = (chosen or {}).get("effect")
    label = (chosen or {}).get("label")
    words = whose_words(recorded_as)
    drafted = words == AGENT_DRAFT
    if chosen is None:
        lead = "You sent the agent's draft" if drafted else "You answered in your own words"
    elif chosen.get("id") == RAN_SUDO_OPTION:
        lead = "You said you ran the sudo steps"
    elif effect == "approve":
        lead = (f"You approved “{label}”, with the agent's draft" if drafted
                else f"You approved “{label}”")
    elif item.get("class") == "approved":
        lead = f"You withdrew your approval and answered “{label}”"
    else:
        lead = (f"You sent the agent's draft as “{label}”" if drafted
                else f"You answered “{label}”")
    if effect == "approve" or (chosen or {}).get("id") == RAN_SUDO_OPTION:
        then = APPROVED_NOW.get(str(state), NEXT_APPROVE)
    else:
        then = answer_next(item, chosen, has_plan=has_plan, words=words)
    return f"{lead}: {then}."


def arm_line(item: dict, chosen: dict | None, *, has_plan: bool, by_key: bool, by_draft: bool,
             note: str | None = None, words: str = YOUR_WORDS) -> str:
    """Walk 2 (D1, D2): the armed panel's words: what will happen, plainly,
    with the note that goes with it quoted back (walk 2 #036). Gate r1 F3:
    *words* is whose words the box holds, by the answer verb's preview."""
    label = (chosen or {}).get("label")
    effect = (chosen or {}).get("effect")
    drafted = words == AGENT_DRAFT
    if effect == "approve":
        line = (DRAFT_APPROVE_LINE if by_draft and not by_key else APPROVE_LINE).format(label=label)
    elif chosen is not None and item.get("class") == "approved":
        line = WITHDRAW_LINE.format(label=label)
    elif chosen is None:
        then = answer_next(item, None, has_plan=has_plan, words=words)
        line = (f"Send the agent's draft? {_cap(then)}." if drafted
                else f"Send your words? {_cap(then)}.")
    else:
        then = answer_next(item, chosen, has_plan=has_plan, words=words)
        line = (f"The agent's draft is sent as “{label}”: {then}." if drafted
                else f"“{label}”: {then}.")
    if note and chosen is not None:
        shown = note if len(note) <= 300 else note[:299].rstrip() + "…"
        line += (f" The agent's draft goes with it as its note: “{shown}”." if drafted
                 else f" Your note goes with it: “{shown}”.")
    if by_key:
        line += (" You pressed a key, and a key never approves on its own." if effect == "approve"
                 else " You pressed a key, and a key never answers on its own.")
    return line + " Confirm?"


def redo_next(item: dict, rows: list[dict]) -> bool:
    """Whether the decided item's next one-click act is redo (gate r1
    finding 4): the reader's ``undo.redo`` when it says so, else the
    item's transcript, whose last undo/redo row is the last act (the
    CLI's own ``attention_answers.redo_offered`` reads the same rows)."""
    undo = item.get("undo") if isinstance(item.get("undo"), dict) else None
    if undo is None:
        return False
    if undo.get("redo"):
        return True
    acts = [r.get("kind") for r in rows if r.get("kind") in ("undo", "redo")]
    return bool(acts) and acts[-1] == "undo"


def _sudo_steps(packet: dict | None) -> list[dict]:
    plan = (packet or {}).get("plan") or {}
    return [s for s in plan.get("steps") or [] if isinstance(s, dict) and s.get("sudo")]


def _chip(item: dict) -> str:
    klass = item.get("class")
    if klass == "needs-you":
        words = KEY_CHIP.get(str(item.get("because")))
        return f"Needs you · {words}" if words else "Needs you"
    return CLASS_WORDS.get(str(klass), str(klass))


def _group(items: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {"needs-you": [], "approved": [], "decided": []}
    for item in sorted(items, key=inbox_order):
        out.setdefault(str(item.get("class")), []).append(item)
    return out


# ------------------------------------------------------------------ the list in time groups
#
# Humane UI lane 3 (proposal §4): under "Needs you" and "Being carried out",
# the decided items stand in time groups -- Today, Earlier this week, Older --
# and the nightly reviews already seen fold into one row per group. The
# order inside a group is still :func:`inbox_order`'s (unseen flagged, then
# unseen, then seen newest first), and the item that opens first is still
# the first by :func:`inbox_order` over the whole inbox.

#: The time groups of decided items, in page order: (key, heading).
TIME_GROUPS = (("today", "Today"), ("week", "Earlier this week"), ("older", "Older"))
#: Who did it, in the list's meta line (``source.by``).
BY_WORDS = {"steward": "steward", "overseer": "overseer", "agent": "an agent",
            "code": "self-learn", "human": "you"}
#: The fewest seen nightly reviews a group folds into one row.
FOLD_MIN = 2


def _now() -> datetime:
    """The reference instant for the time groups (a seam for the tests)."""
    return datetime.now(timezone.utc)


def _when(item: dict) -> datetime | None:
    return _parse(item.get("updated_at") or item.get("since"))


def _time_group(item: dict, now: datetime) -> str:
    when = _when(item)
    if when is None:
        return "older"
    local_now, local = now.astimezone(), when.astimezone()
    if local.date() == local_now.date():
        return "today"
    if chrono.age_days(when, now) < 7:
        return "week"
    return "older"


def _when_words(item: dict, now: datetime) -> str:
    """The list's time: "03:52" today, "Sat 31 Oct" before."""
    when = _when(item)
    if when is None:
        return ""
    local = when.astimezone()
    if local.date() == now.astimezone().date():
        return local.strftime("%H:%M")
    return f"{local.strftime('%a')} {local.day} {local.strftime('%b')}"


def _day_span(items: list[dict]) -> str:
    """"26–31 Oct", "28 Sep – 3 Oct", or "1 Nov" for one day."""
    days = sorted({w.astimezone().date() for w in (_when(i) for i in items) if w is not None})
    if not days:
        return ""
    first, last = days[0], days[-1]
    if first == last:
        return f"{first.day} {first.strftime('%b')}"
    if (first.year, first.month) == (last.year, last.month):
        return f"{first.day}–{last.day} {last.strftime('%b')}"
    return f"{first.day} {first.strftime('%b')} – {last.day} {last.strftime('%b')}"


def _list_row(item: dict, now: datetime) -> dict:
    by = (item.get("source") or {}).get("by") if isinstance(item.get("source"), dict) else None
    return {**item, "by_words": BY_WORDS.get(str(by), str(by or "")),
            "when_words": _when_words(item, now)}


def _fold_rows(items: list[dict], selected: str | None, now: datetime) -> list[dict]:
    """The rows of one time group: each item, except that the nightly
    reviews (``decided.steward-run``) not flagged for attention, when there
    are at least :data:`FOLD_MIN` of them, become one fold row where the
    first of them stood. Seen or not: on the live inbox of 1 November all 30
    nightly reviews were unseen, so folding only the seen ones folded
    nothing. The fold says how many are not seen yet, and each row inside
    keeps its own mark. A fold holding the selected item is drawn open."""
    folded = [i for i in items if i.get("kind") == "decided.steward-run" and not i.get("flagged")]
    if len(folded) < FOLD_MIN:
        return [{"item": _list_row(i, now)} for i in items]
    folded_ids = {str(i.get("id")) for i in folded}
    unseen = sum(1 for i in folded if not i.get("seen"))
    count = len(folded)
    rows: list[dict] = []
    placed = False
    for item in items:
        if str(item.get("id")) in folded_ids:
            if not placed:
                placed = True
                rows.append({"fold": {
                    "label": f"Nightly reviews, {_day_span(folded)}",
                    "meta": (f"{count} reviews, all seen" if not unseen
                             else f"{count} reviews, {unseen} not seen yet"),
                    "unseen": unseen,
                    "items": [_list_row(i, now) for i in folded],
                    "open": any(i.get("id") == selected for i in folded),
                }})
            continue
        rows.append({"item": _list_row(item, now)})
    return rows


def list_sections(items: list[dict], selected: str | None, now: datetime | None = None) -> list[dict]:
    """The list's sections in page order: ``needs-you`` (always, so an
    empty one can say so), ``approved`` (when any), then the time groups
    that hold an item. Each section has ``key``, ``title`` and ``rows``
    (``{"item": …}`` or ``{"fold": …}``)."""
    now = now or _now()
    ordered = sorted(items, key=inbox_order)
    needs = [i for i in ordered if i.get("class") == "needs-you"]
    approved = [i for i in ordered if i.get("class") == "approved"]
    rest = [i for i in ordered if i.get("class") not in ("needs-you", "approved")]
    out: list[dict] = [{"key": "needs-you", "title": "Needs you",
                        "rows": [{"item": _list_row(i, now)} for i in needs]}]
    if approved:
        out.append({"key": "approved", "title": "Being carried out",
                    "rows": [{"item": _list_row(i, now)} for i in approved]})
    for key, title in TIME_GROUPS:
        group = [i for i in rest if _time_group(i, now) == key]
        if group:
            out.append({"key": key, "title": title, "rows": _fold_rows(group, selected, now)})
    return out


# ------------------------------------------------------------------ words for the item page
#
# Humane UI lane 3 (proposal §4): a case is told once -- Question, Decision
# in words, Because -- and a nightly review lists each decision on one line.
# The groups are ``self_learn.series.OUTCOME_GROUPS`` (the charts' groups);
# the words for them are contract §4's.

#: A case's outcome verb in words.
VERB_WORDS = {
    "route": "Put to use", "replaced": "Replaced with a new version", "rehome": "Moved",
    "revise": "Reworded", "reject": "Turned down", "retire": "Retired",
    "defer": "Left for later", "parked": "Left for the weekly check",
    "no-action": "Looked at, kept as is",
    # The Decision section's own verbs (a case's frontmatter `outcome` uses
    # the words above; its "- verb:" line sometimes these).
    "replace": "Replaced with a new version", "rescope": "Moved to another place",
    "note": "A note added", "premises": "Recorded what it rests on",
    "premises set": "Recorded what it rests on", "confirm-held": "Confirmed it still holds",
    "confirm-recurrence": "Confirmed it came up again",
    "dismiss-suspect": "A suspected repeat set aside", "supersede": "Replaced with a new version",
    "propose a skill": "A skill proposed",
}
#: An outcome group in words (contract §4).
GROUP_WORDS = {"use": "Put to use", "no": "Turned down", "later": "Left for later",
               "kept": "Looked at, kept as is"}
#: A nightly review's groups: the four above, plus the decisions that were
#: not carried out (gate r1 MAJOR 1: what the steward meant is never counted
#: as done; gate r2 NIT E: refused is only one of the reasons).
RUN_GROUP_WORDS = {**GROUP_WORDS, "refused": "Not carried out, nothing changed"}
#: Why one decision was not carried out (the CLI row's ``not_done``), in
#: words; each says nothing changed, which is what the run record shows.
NOT_DONE_WORDS = {
    "refused": "Refused by the ledger, nothing changed",
    "unfinished": "Not finished yet, it will be tried again",
    "failed": "Failed when it was applied, nothing changed",
    "stopped": "Stopped before it was applied, nothing changed",
    "not-attempted": "Never attempted, nothing changed",
}
#: A decision not carried out whose reason is not one of the above.
NOT_DONE_FALLBACK = "Not carried out, nothing changed"
#: A case's ``confidence`` in words.
CONFIDENCE_WORDS = {"settled": "held firmly", "firm": "held firmly", "provisional": "provisional",
                    "moderate": "held moderately", "tentative": "tentative"}
#: A lesson's status in words.
STATUS_WORDS = {"pending": "Waiting for a decision", "routed": "In use", "rejected": "Turned down",
                "deferred": "Left for later", "superseded": "Replaced", "retired": "Retired"}
#: Where a lesson is placed, in words (unknown values show as recorded).
PLACEMENT_WORDS = {"claude-md": "in your instructions", "skill-md": "in a skill",
                   "new-skill": "in a new skill", "hook": "as a warning hook",
                   "rules": "in a rules file", "reference": "in a reference file",
                   "user": "in your instructions"}
#: The most decision lines a nightly review shows before "Show all".
RUN_LINES_SHOWN = 6


def run_view(packet: dict | None) -> dict | None:
    """The page's view of a nightly review's ``run`` block (built by the CLI's
    packet, counted there): the decision lines, and the split bar's segments
    as fractions of 1,000 for a server-drawn SVG, in group order, with a 2-unit
    gap between segments. Nothing is counted here; the counts are the CLI's."""
    run = (packet or {}).get("run")
    if not isinstance(run, dict):
        return None
    raw_counts = run.get("counts")
    counts: dict = raw_counts if isinstance(raw_counts, dict) else {}
    groups = [(g, int(counts.get(g) or 0)) for g in RUN_GROUP_WORDS
              if g in GROUP_WORDS or int(counts.get(g) or 0)]
    total = sum(n for _, n in groups)
    segments: list[dict] = []
    x = 0.0
    shown = [(g, n) for g, n in groups if n]
    gap = 4.0
    width_all = 1000.0 - gap * max(0, len(shown) - 1)
    for g, n in shown:
        width = width_all * n / total
        segments.append({"group": g, "count": n, "x": round(x, 2), "width": round(width, 2),
                         "words": RUN_GROUP_WORDS[g]})
        x += width + gap
    decisions = [d for d in run.get("decisions") or [] if isinstance(d, dict)]
    return {
        "decisions": decisions, "shown": decisions[:RUN_LINES_SHOWN],
        "rest": decisions[RUN_LINES_SHOWN:], "groups": groups, "total": total,
        "other": int(run.get("other") or 0), "segments": segments, "error": run.get("error"),
        "omitted": int(run.get("omitted") or 0),
        "omitted_words": _omitted_words(run.get("omitted_groups")),
    }


def _omitted_words(groups: object) -> str:
    """"12 put to use and 3 turned down": the rows the CLI left out of the
    packet, by group, in the groups' order (gate r2 MINOR B)."""
    counts = groups if isinstance(groups, dict) else {}
    short = {"refused": "not carried out", "use": "put to use", "no": "turned down",
             "later": "left for later", "kept": "kept as is"}
    parts = []
    for group, words in short.items():
        n = counts.get(group)
        if isinstance(n, int) and n > 0:
            parts.append(f"{n} {words}")
    if len(parts) > 1:
        return ", ".join(parts[:-1]) + " and " + parts[-1]
    return parts[0] if parts else ""


def more_words(more: object) -> str:
    """"12 more lessons, 30 cases and 7 of your statements": the kinds in
    ``packet.more``, counted for the sentence that folds their ids away."""
    rows = [m for m in more if isinstance(m, dict)] if isinstance(more, list) else []
    nouns = {"lesson": ("lesson", "lessons"), "case": ("case", "cases"),
             "statement": ("of your statements", "of your statements")}
    counts: dict[str, int] = {}
    for row in rows:
        counts[str(row.get("kind"))] = counts.get(str(row.get("kind")), 0) + 1
    parts = []
    for kind, n in counts.items():
        one, many = nouns.get(kind, (kind, kind))
        parts.append(f"{n} {one if n == 1 else many}")
    if len(parts) > 1:
        return ", ".join(parts[:-1]) + " and " + parts[-1]
    return parts[0] if parts else ""


def _view_item(item: dict) -> dict:
    """The item plus the words the templates need."""
    return {**item, "row_title": item.get("display_title") or item.get("title"),
            "chip": _chip(item), "age": _age_words(item.get("since"))}


# ------------------------------------------------------------------ app state


def _home(request: Request) -> Path:
    return request.app.state.env.self_learn_home


def ask_runner(request: Request) -> AskRunner:
    """The app's ask runner (``app.py`` builds it; this fallback keeps a
    bare app working)."""
    runner = getattr(request.app.state, "ask_runner", None)
    if runner is None:
        runner = build_ask_runner(home=_home(request),
                                  publish=request.app.state.app_hub.publish_nowait)
        request.app.state.ask_runner = runner
    return runner


def _templates(request: Request):
    return request.app.state.templates


def _render(request: Request, name: str, ctx: dict[str, Any], status_code: int = 200) -> HTMLResponse:
    context = {
        "request": request,
        "keymap_json": inbox_keymap_json(),
        "keymap_entries": inbox_keymap_as_dicts(),
        "class_words": CLASS_WORDS,
        "plan_line": PLAN_LINE,
        # Walk 2 (D4): the armed panels, the `?` overlay and the footer say
        # the same steps (keymap.ARMED_HOW is the one string).
        "armed_how": ARMED_HOW,
        "inbox_help_intro": INBOX_HELP_INTRO,
        "verb_words": VERB_WORDS,
        "group_words": RUN_GROUP_WORDS,
        "not_done_words": NOT_DONE_WORDS,
        "not_done_fallback": NOT_DONE_FALLBACK,
        "confidence_words": CONFIDENCE_WORDS,
        "status_words": STATUS_WORDS,
        "placement_words": PLACEMENT_WORDS,
        "more_words": more_words,
        **ctx,
    }
    return _templates(request).TemplateResponse(request, name, context, status_code=status_code)


def _count_cache(request: Request) -> dict:
    from .routes import _jobs_line_cache

    # The two header fragments share a 30-second TTL and refresh invalidation.
    return _jobs_line_cache(request)


def _seed_count(request: Request, read: ledger.CliRead) -> None:
    link = inbox_link(read)
    cache = _count_cache(request)
    if link["label"] == "?":
        cache.pop("inbox", None)
    else:
        cache["inbox"] = (time.monotonic(), link)


async def _doc(request: Request) -> ledger.CliRead:
    cache = _count_cache(request)
    generation = cache["generation"]
    from .routes import _read

    home = _home(request)
    # Never stored (ttl=0: the answer depends on state outside the ledger's
    # git HEAD), but a read already running for this same ledger state is
    # shared: Home asks for the inbox count and the "Needs your answer" tile
    # at the same moment, and the CLI reads it once for both.
    read = await asyncio.to_thread(
        _read, request, "attention", lambda: ledger.attention(home), ttl=0
    )
    if _count_cache(request)["generation"] == generation:
        _seed_count(request, read)
    return read


async def _packet(request: Request, item_id: str, *, command: bool = False) -> ledger.PacketRead:
    """The item's packet: the host service's, unless the item exceeds the transcript budget or names
    files to look at (``look_at``), else the ``attention packet``
    command (*command*: the service already said it leaves this one to the
    command)."""
    home = _home(request)
    if command:
        return await asyncio.to_thread(lambda: ledger.attention_packet(home, item_id, command=True))
    return await asyncio.to_thread(ledger.attention_packet, home, item_id)


async def _item_data(request: Request, item_id: str, **parts: Any) -> ledger.InboxItem:
    """ONE read of what an item's page or an action on it needs
    (:func:`ledger.inbox_item`; *parts* are its keywords), on a worker
    thread. Raises :class:`ledger.ReadFailed` when it could not be made.
    The list, when asked for, seeds the header's inbox count as
    :func:`_doc` does."""
    generation = _count_cache(request)["generation"]
    home = _home(request)
    # Older UI read clients have neither the optional keyword nor the result field.
    if parts.pop("question", False) and hasattr(ledger.InboxItem, "report_question"):
        parts["report_question"] = True
    try:
        data = await asyncio.to_thread(ledger.inbox_item, home, item_id, **parts)
    except ledger.ReadFailed as exc:
        if "report_question" not in parts or "unknown argument report_question" not in str(exc):
            raise
        del parts["report_question"]
        data = await asyncio.to_thread(ledger.inbox_item, home, item_id, **parts)

    if data.list is not None and _count_cache(request)["generation"] == generation:
        _seed_count(request, data.list)
    return data


def _items(read: ledger.CliRead | None) -> list[dict]:
    data = read.data if read is not None and isinstance(read.data, dict) else {}
    return [i for i in data.get("items") or [] if isinstance(i, dict)]


def _find(read: ledger.CliRead | None, item_id: str) -> dict | None:
    return next((i for i in _items(read) if i.get("id") == item_id), None)


def _unread(read: ledger.CliRead | None) -> str | None:
    """Why the inbox could not be read (the read failed, or the reader
    itself is broken), or ``None`` when it was read: an item missing from
    an inbox that was not read is never "gone"."""
    if read is None:
        return "the inbox was not read"
    data = read.data if isinstance(read.data, dict) else None
    if read.error or data is None or not isinstance(data.get("items"), list):
        return read.error or "the inbox could not be read"
    error = data.get("error")
    return str(error) if error else None


#: What an inbox page says when the item could not be read (never "it is
#: no longer open").
UNREAD_LINE = "The inbox could not be read just now, so this item is not shown and nothing was done."
#: The answer bar's place when the item could not be read before an action
#: (the same words as the lesson pages' bar, `routes._NOT_READ_SENTENCE`).
UNREAD_BAR = ("The ledger could not be read just now, so nothing was done. "
              "Reload the page and try again.")


def _unread_bar(request: Request) -> HTMLResponse:
    """The answer bar's place when the item could not be read before an
    action: nothing ran, so no controls are offered from a guess (the
    lesson pages' `read_failed_bar`, in ``#ws-answer``'s place)."""
    return _render(request, "partials/read_failed_bar.html", {"dom_id": "ws-answer", "error": UNREAD_BAR})


def _unread_response(request: Request, item_id: str, reason: str) -> HTMLResponse:
    """The workspace's place when the item could not be read: said so, with
    the reason, and a way to try again (503: never "gone")."""
    return _render(request, "partials/workspace_gone.html",
                   {"gone": item_id, "unread": reason, "unread_line": UNREAD_LINE}, status_code=503)


def _list_ctx(read: ledger.CliRead | None, selected: str | None) -> dict[str, Any]:
    if read is None:
        read = ledger.CliRead(data=None, error="the inbox was not read")
    data = read.data if isinstance(read.data, dict) else {}
    items = [_view_item(i) for i in _items(read)]
    groups = _group(items)
    queue = groups["needs-you"] + groups["approved"]
    reader_error = _unread(read)
    return {
        "groups": groups,
        "sections": list_sections(queue, selected),
        "selected_id": selected,
        "counts": data.get("counts") or {},
        "reader_error": reader_error,
        "ids": [i["id"] for i in queue],
    }


def _conversation_ctx(request: Request, item: dict, rows: tuple[dict, ...] | list[dict]) -> dict[str, Any]:
    """The conversation's view, from *rows* already read (the item's
    ``inbox-item`` read): this builds, it reads nothing."""
    rows = list(rows)
    visible = [r for r in rows if r.get("kind") != "header"]
    return {
        "rows": visible,
        "redo_next": redo_next(item, rows),
        "in_flight": ask_runner(request).in_flight(str(item.get("id"))),
        "options_by_id": {o.get("id"): o for o in item.get("options") or []},
    }


def _ask_state(packet: dict | None) -> dict[str, Any]:
    conv = (packet or {}).get("conversation") or {}
    unavailable = conv.get("agent_unavailable")
    return {"unavailable": unavailable if unavailable in ("login", "money") else None}


def _question(data: ledger.InboxItem, item: dict | None) -> dict | None:
    """The dated question from the read, also accepted embedded in an attention item."""
    row = getattr(data, "report_question", None) or (item or {}).get("report_question")
    return row if isinstance(row, dict) else None


async def _full_workspace(request: Request, item: dict, packet_read: ledger.PacketRead | None, *,
                          deferred: bool, data: ledger.InboxItem) -> dict[str, Any]:
    ctx = _workspace_ctx(request, item, packet_read, deferred=deferred, data=data, full=True)
    if item.get("kind") not in summary_routes.REPORT_ITEM_KINDS:
        return ctx
    packet = ctx["packet"] or {}
    kind, ref = "inbox-item", item["id"]
    date = (item.get("source") or {}).get("report") or item.get("report")
    if (item.get("kind") == "decided.overseer-run" and isinstance(date, str)
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date)):
        kind, ref = "overseer-report", date
    state = getattr(data, "summary", None) or packet.get("summary")
    reader = getattr(ledger, "summary_state", None)
    if state is None and reader and not deferred:
        try:
            state = await asyncio.to_thread(reader, _home(request), kind, ref, packet=packet or None)
        except ledger.ReadFailed as exc:
            state = {"error": str(exc)}
    if isinstance(state, dict):
        if state.get("availability") == "unavailable" or state.get("error"):
            ctx["summary_error"] = state.get("error") or "The summary is unavailable."
        state = {"summary": state.get("saved"), "sha256": state.get("source_hash"), **state}
        ctx["in_short"] = summary_routes._box(request, kind, ref, state=state,
                                              scheduled=state.get("scheduled"), counted=state.get("counted"))
    else:
        # Older readers serve the existing summary fragment and its start/stop controls.
        ctx["in_short"] = {"lazy": True, "url": f"/summary/{kind}/{ref}"}
    return ctx


_INSTANCE = re.compile(r"(?:ws-answer|qa-[A-Za-z0-9_-]{1,90})")


def _question_fragment(request: Request, question: dict, instance: str, **ctx: Any) -> HTMLResponse:
    return _render(request, "partials/question_fragment.html", {
        "question": question, "instance_id": instance, **ctx,
    })


def _previous_answer(item: dict, rows: tuple[dict, ...]) -> dict:
    """An old reader can confirm the ask is answered and supply its recorded reply."""
    row = next((r for r in reversed(rows) if r.get("role") == "user" and r.get("kind") == "reply"), {})
    if row.get("redacted"):
        return {"state": "legacy-receipt", "label": "The saved answer was redacted.", "closed": True}
    option = next((o for o in item.get("options") or [] if o.get("id") == row.get("option")), {})
    return {"state": "legacy-receipt", "label": option.get("label") or row.get("option"),
            "sent_text": row.get("text"), "origin": row.get("origin"), "at": row.get("at"),
            "closed": True}


def _workspace_ctx(
    request: Request, item: dict, packet_read: ledger.PacketRead | None, *, deferred: bool,
    data: ledger.InboxItem, answer: dict | None = None, full: bool = False,
) -> dict[str, Any]:
    """The workspace's view of *item*, built from what was already read
    (*data*, the item's ``inbox-item`` read, and *packet_read*): this
    reads nothing, so it never blocks the event loop. *full*: the whole
    workspace is drawn, with its "In short" box."""
    packet = packet_read.data if packet_read is not None else None
    options = item.get("options") or []
    packet_options = {o.get("id"): o for o in (packet or {}).get("options") or []}
    view_options = [{**o, "does": (packet_options.get(o.get("id")) or {}).get("does")}
                    for o in options]
    has_plan = bool((packet or {}).get("plan")) or any(o.get("effect") == "approve" for o in options)
    # Walk fixes, item 2: a bar drawn with text in the box (a refused send,
    # an armed option) says how that text would be recorded, by the verb's
    # own rule (the preview the handler's one read asked for, with this
    # same text and draft); an empty box gets the general line, and the
    # page asks again as the person types.
    question = _question(data, item)
    if full and not answer and item.get("state") == "answered" and not (question or {}).get("receipt"):
        answer = _previous_answer(item, data.rows)
    kept_text = (answer or {}).get("text") if isinstance((answer or {}).get("text"), str) else None
    kept_draft = (answer or {}).get("draft_id") or None
    if kept_text or kept_draft:
        provenance = (provenance_line(data.preview) if data.preview is not None
                      else {"line": PROVENANCE_CHECKING, "origin": None, "matched": None})
    else:
        provenance = provenance_line({})
    return {
        "item": _view_item(item),
        "question": question,
        "provenance": provenance,
        "key_hints": key_hints(view_options) if item.get("state") != "awaiting-sudo" else [],
        "launch_unclaimed": launch_unclaimed(item),
        "packet": packet,
        "run": run_view(packet),
        # Humane UI lane 5: the "In short" box of a report item (read only),
        # drawn only with the whole workspace (partials/workspace.html).
        "in_short": None,
        "packet_error": None if packet_read is None or packet_read.data is not None else packet_read.error,
        "deferred": deferred,
        "options": view_options,
        "option_labels": {o.get("id"): o.get("label") for o in options},
        "has_plan": has_plan,
        "sudo_steps": _sudo_steps(packet),
        "chips": starter_chips(item),
        "ask": {"unavailable": "login"} if item.get("kind") == "hold.credentials" else _ask_state(packet),
        "answer_result": answer,
        **_conversation_ctx(request, item, data.rows),
    }


async def publish_attention(request: Request, read: ledger.CliRead | None = None) -> None:
    """§4.8: an ``attention`` envelope after any attention verb (the page
    refreshes its list from it; the tray reads the same state itself).
    *read*: the list as the action's own read after the verb gave it, so
    the inbox is not gathered a second time for the envelope; without one,
    it is read here."""
    if read is None:
        read = await _doc(request)
    data = read.data if isinstance(read.data, dict) else {}
    request.app.state.app_hub.publish_nowait({
        "type": "attention", "state": data.get("state", "broken"),
        "counts": data.get("counts") or {}, "ids": [i.get("id") for i in _items(read)],
    })


async def attention_ticker(app, *, interval: float = 30.0) -> None:
    """§4.8: every 30 s while a client is connected, the attention state.
    Started by ``app.py``'s lifespan; it reads nothing while no page is open."""
    hub = app.state.app_hub
    home = app.state.env.self_learn_home
    while True:
        await asyncio.sleep(interval)
        if hub.subscriber_count == 0:
            continue
        try:
            read = await asyncio.to_thread(ledger.attention, home)
        except Exception as exc:  # noqa: BLE001 - a tick never kills the ticker
            uilog.log(f"attention ticker: read failed: {exc}")
            continue
        data = read.data if isinstance(read.data, dict) else {}
        hub.publish_nowait({"type": "attention", "state": data.get("state", "broken"),
                            "counts": data.get("counts") or {},
                            "ids": [i.get("id") for i in _items(read)]})


async def _run_verb(request: Request, argv: list[str], *, publish: bool = True) -> RunResult:
    """Run an attention verb, then publish the ``attention`` envelope.
    *publish* false: the caller reads the item again after the verb and
    publishes from that read (:func:`_publish_after`), one read for both."""
    result = await request.app.state.runner.run(argv)
    if publish:
        await _publish_after(request, None)
    return result


async def _publish_after(request: Request, after: ledger.InboxItem | None) -> None:
    """The envelope after a verb, from the list *after* holds when its read
    was made, else from a read of its own. Never raises: the verb's outcome
    stands regardless."""
    listed = after.list if after is not None else None
    try:
        await publish_attention(request, listed)
    except Exception as exc:  # noqa: BLE001 - the verb's outcome stands regardless
        uilog.log(f"inbox: attention envelope not published: {exc}")


def _reply_file(request: Request, text: str) -> Path:
    """``<cache>/ui/reply-<random>.txt``, 0600 (§4.7): the reply reaches the
    verb as a file, never argv. Deleted by the caller after the run."""
    from self_learn import attention as sl_attention

    folder = Path(sl_attention.cache_dir(_home(request))) / "ui"
    if os.name == "nt":
        # A private file there needs a private folder (a protected access
        # list); a plain one is refused by open_private_new.
        fsops.ensure_private_parent(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"reply-{secrets.token_hex(8)}.txt"
    fd = fsops.open_private_new(path)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    if os.name == "nt":
        # The folder was checked by name before the file was made in it;
        # check the file's own access list now, and never hand on a file
        # others could open.
        from .middleware import verify_private_file_windows

        try:
            verify_private_file_windows(path)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
    return path


def _verb_message(result: RunResult) -> str:
    text = (result.stderr or "").strip() or (result.stdout or "").strip()
    return text or f"the verb exited {result.exit_code}"


# ------------------------------------------------------------------ pages


@router.get("/inbox", response_class=HTMLResponse)
async def inbox(request: Request) -> Response:
    read = await _doc(request)
    ctx = _list_ctx(read, None)
    items = ctx["groups"]["needs-you"] + ctx["groups"]["approved"]
    if items and not ctx["reader_error"]:
        # §2.1 item 1: the list beside the most pressing item, already
        # open. Walk fixes, item 8: the page says that is what happened
        # (the list is on the left, or above on a narrow window), and the
        # address stays /inbox, so a reload opens whatever is most pressing
        # then.
        first = sorted(items, key=inbox_order)[0]
        try:
            read2, item, packet_read, deferred, data = await _workspace_for(
                request, first["id"], budget=1.5, read=read
            )
        except ledger.ReadFailed as exc:
            return _render(request, "inbox.html", {
                **_list_ctx(read, first["id"]), "item": None, "gone": first["id"],
                "unread": str(exc) or "the item could not be read", "unread_line": UNREAD_LINE,
            }, status_code=503)
        if item is not None:
            ctx = _list_ctx(read2, item["id"])
            return _render(request, "inbox.html", {
                **ctx, **await _full_workspace(request, item, packet_read, deferred=deferred, data=data),
                "opened_first": True,
            })
    return _render(request, "inbox.html", {**ctx, "item": None})


@router.get("/inbox/list", response_class=HTMLResponse)
async def inbox_list(request: Request, selected: str | None = None) -> HTMLResponse:
    """The list alone (the page refreshes it on an ``attention`` envelope)."""
    read = await _doc(request)
    return _render(request, "partials/workspace_list.html", _list_ctx(read, selected))


def inbox_link(read: ledger.CliRead) -> dict[str, Any]:
    """The front page's "Inbox (N)" (design r2 §4.7): N is the items that
    need you plus the new decisions made for you; "?" when the inbox could
    not be read (the inbox page then says why)."""
    data = read.data if isinstance(read.data, dict) else None
    if data is None or read.error or data.get("error"):
        return {"count": 0, "label": "?"}
    counts = data.get("counts") or {}
    count = int(counts.get("needs_you") or 0) + int(counts.get("new") or 0)
    return {"count": count, "label": str(count)}


@router.get("/inbox/count", response_class=HTMLResponse)
async def inbox_count(request: Request) -> HTMLResponse:
    """The front page's link, filled in after the page loaded, so the front
    page itself never waits on ``attention --json`` (gate r1 NIT 2)."""
    from .routes import _JOBS_LINE_TTL_SECS

    cached = _count_cache(request).get("inbox")
    if cached is not None and time.monotonic() - cached[0] < _JOBS_LINE_TTL_SECS:
        link = cached[1]
    else:
        link = inbox_link(await _doc(request))
    return _render(request, "partials/workspace_inbox_link.html", {"inbox": link})


_PACKET_HANDOFF_SECONDS = 5.0
_PACKET_HANDOFF_CAP = 16


async def _workspace_packet(request: Request, item_id: str, *, late: bool) -> asyncio.Task:
    """Share the page's work with its late fragment, including the gap between requests."""
    from .routes import _ledger_state

    cache = getattr(request.app.state, "workspace_packets", None)
    if cache is None:
        cache = request.app.state.workspace_packets = {"state": None, "lock": asyncio.Lock(), "pending": {}, "finished": {}}
    async with cache["lock"]:
        state = await asyncio.to_thread(_ledger_state, request)
        pending, finished = cache["pending"], cache["finished"]
        if cache["state"] != state:
            for _, expiry in finished.values():
                expiry.cancel()
            finished.clear()
            pending.clear()
            cache["state"] = state
    key = (_home(request), item_id)
    if key in pending:
        return pending[key]
    if late and key in finished:
        return finished[key][0]

    task = asyncio.create_task(_packet(request, item_id))
    pending[key] = task

    def completed(done: asyncio.Task) -> None:
        failed = done.cancelled() or done.exception() is not None
        if pending.get(key) is not done:
            return  # its ledger state changed while the read was running
        del pending[key]
        if failed:
            return
        previous = finished.pop(key, None)
        if previous:
            previous[1].cancel()
        if len(finished) >= _PACKET_HANDOFF_CAP:
            _, handle = finished.pop(next(iter(finished)))
            handle.cancel()
        expiry = asyncio.get_running_loop().call_later(_PACKET_HANDOFF_SECONDS, finished.pop, key, None)
        finished[key] = (done, expiry)

    task.add_done_callback(completed)
    return task


async def _workspace_for(
    request: Request, item_id: str, *, budget: float | None, read: ledger.CliRead | None = None,
    full: bool = True,
):
    """``(list, item, packet, deferred, data)`` for an item's workspace:
    ONE ``inbox-item`` read (the list, the item's conversation, and with
    *full* the weekly report an overseer run's "In short" box needs) and
    the item's packet as a read of its own (``packet``: the host service's,
    unless transcript limits or named files require the ``attention packet``
    command), started beside the item's. *read*: the list,
    already read by the caller, which then is not read again (the item's
    weekly report is then asked for by its date).

    With a *budget* (the item's page and its workspace) the page waits for
    the packet at most *budget* seconds after the item's read is back, and
    is drawn without it when it is late (``deferred``: the page fetches
    its evidence afterwards, `/inbox/<id>/evidence`), as it always was. A
    packet the service builds is bound by that budget exactly like one the
    command builds. Without a budget (that late evidence) it is waited for.
    A packet that timed out or failed is the packet's own error block,
    never a page that could not be read. Raises :class:`ledger.ReadFailed`
    only when the item's read could not be made."""
    given = read
    if given is not None and _find(given, item_id) is None:
        return given, None, None, False, ledger.InboxItem(list=given)
    task = await _workspace_packet(request, item_id, late=budget is None)
    listed = _find(given, item_id)
    needs_binding = str((listed or {}).get("subject") or "").startswith(("q-", "um-"))
    if given is None or (needs_binding and hasattr(ledger.InboxItem, "report_question")):
        # The dated question is joined to the current list in the same host read.
        data = await _item_data(request, item_id, rows=True, answered=True, report=full, question=True)
        read = data.list
    else:
        data = await _item_data(request, item_id, with_list=False, rows=True)
    item = (_find(read, item_id) or data.answered) if not _unread(read) else None
    if item is None:
        return read, None, None, False, data
    try:
        packet_read = await (asyncio.wait_for(asyncio.shield(task), timeout=budget)
                             if budget is not None else asyncio.shield(task))
        deferred = False
    except TimeoutError:
        packet_read, deferred = None, True
    return read, item, packet_read, deferred, data


@router.get("/inbox/{item_id}", response_class=HTMLResponse)
async def inbox_item(request: Request, item_id: str) -> HTMLResponse:
    try:
        read, item, packet_read, deferred, data = await _workspace_for(request, item_id, budget=1.5)
    except ledger.ReadFailed as exc:
        return _render(request, "inbox.html", {
            **_list_ctx(ledger.CliRead(data=None, error=str(exc)), item_id), "item": None,
            "gone": item_id, "unread": str(exc) or "the item could not be read",
            "unread_line": UNREAD_LINE,
        }, status_code=503)
    ctx = _list_ctx(read, item_id)
    if item is None:
        unread = _unread(read)
        return _render(request, "inbox.html",
                       {**ctx, "item": None, "gone": item_id, "unread": unread,
                        "unread_line": UNREAD_LINE, "successor": data.successor},
                       status_code=503 if unread else 404)
    return _render(request, "inbox.html",
                   {**ctx, **await _full_workspace(request, item, packet_read, deferred=deferred, data=data)})


@router.get("/inbox/{item_id}/workspace", response_class=HTMLResponse)
async def inbox_workspace(request: Request, item_id: str) -> HTMLResponse:
    try:
        read, item, packet_read, deferred, data = await _workspace_for(request, item_id, budget=1.5)
    except ledger.ReadFailed as exc:
        return _unread_response(request, item_id, str(exc))
    if item is None:
        if (unread := _unread(read)) is not None:
            return _unread_response(request, item_id, unread)
        return _render(request, "partials/workspace_gone.html", {"gone": item_id, "successor": data.successor}, status_code=404)
    return _render(request, "partials/workspace.html",
                   await _full_workspace(request, item, packet_read, deferred=deferred, data=data))


@router.get("/inbox/{item_id}/evidence", response_class=HTMLResponse)
async def inbox_evidence(request: Request, item_id: str) -> HTMLResponse:
    try:
        read, item, packet_read, _deferred, data = await _workspace_for(
            request, item_id, budget=None, full=False)
    except ledger.ReadFailed as exc:
        return _unread_response(request, item_id, str(exc))
    if item is None:
        if (unread := _unread(read)) is not None:
            return _unread_response(request, item_id, unread)
        return _render(request, "partials/workspace_gone.html", {"gone": item_id}, status_code=404)
    ctx = _workspace_ctx(request, item, packet_read, deferred=False, data=data)
    return _render(request, "partials/workspace_packet.html", {**ctx, "late_packet": True})


@router.get("/inbox/{item_id}/conversation", response_class=HTMLResponse)
async def inbox_conversation(request: Request, item_id: str) -> Response:
    try:
        data = await _item_data(request, item_id, rows=True)
    except ledger.ReadFailed as exc:
        # A refresh of a conversation already on screen: a 503 swaps
        # nothing, so what is shown stays, never an empty conversation.
        return Response(f"the conversation could not be read: {exc}", status_code=503,
                        media_type="text/plain")
    item = _find(data.list, item_id) or {"id": item_id, "options": []}
    return _render(request, "partials/workspace_conversation.html",
                   {"item": _view_item(item), **_conversation_ctx(request, item, data.rows)})


_CASE_ID_RE = re.compile(r"case-[0-9a-f]{8}")


@router.get("/inbox/case/{case_id}", response_class=HTMLResponse)
async def inbox_case(request: Request, case_id: str, not_done: str | None = None) -> HTMLResponse:
    """One case, told once, for a nightly review's "Why?" (humane UI lane 3,
    gate r1 MAJOR 3: the packet's decision rows carry only a short reason, so
    the full reason is read here when asked). Read-only: ``cases.show``'s
    full view, which re-checks the freeze hash and refuses a tampered case.

    Gate r2: everything shown passes ``attention_packet.redact_text``, as
    every packet path does (MINOR A); the decision is worded as its line
    words it -- the frontmatter ``outcome`` first, and ``not_done`` (one of
    the CLI's reasons, passed by the line) says it was not carried out (NIT
    C); "Because" reads without ids or line references, and an error is said
    in words with the raw text folded for an agent (NIT D). The id must match
    whole (NIT G)."""
    if not _CASE_ID_RE.fullmatch(case_id):
        return _render(request, "partials/workspace_case.html",
                       {"case": None, "case_error": "no such case"}, status_code=404)
    reason = not_done if not_done in NOT_DONE_WORDS else None

    def read() -> tuple[dict | None, str | None]:
        from self_learn import cases
        from self_learn.attention_packet import plain_reason, redact_text

        try:
            view = cases.show(_home(request), case_id, evidence_only=False)
        except Exception as exc:  # noqa: BLE001 -- a missing or tampered case says so
            return None, redact_text(str(exc))
        sections = view.sections
        decision = sections.get("Decision") or ""

        def line(text: str, key: str) -> str | None:
            for row in text.splitlines():
                if row.strip().startswith(f"- {key}:"):
                    return redact_text(row.strip()[len(key) + 3:].strip()) or None
            return None

        outcome = view.frontmatter.get("outcome")
        body = "\n\n".join(f"## {k}\n{v}" for k, v in sections.items())
        return {"id": case_id, "question": line(sections.get("Identity and scope") or "", "question"),
                "verb": (outcome if isinstance(outcome, str) and outcome else None) or line(decision, "verb"),
                "not_done": reason,
                "confidence": line(decision, "confidence"), "because": plain_reason(line(decision, "because")),
                "excerpt": redact_text(body)}, None

    case, error = await asyncio.to_thread(read)
    return _render(request, "partials/workspace_case.html", {"case": case, "case_error": error},
                   status_code=200 if case else 404)


@router.get("/overseer-report", response_class=HTMLResponse)
@router.get("/overseer-report/{date}", response_class=HTMLResponse)
async def overseer_report(request: Request, date: str | None = None) -> HTMLResponse:
    # ONE read (the host service's `weekly-report`): the report's text and
    # the dates of the others, off the event loop. Remembered while the
    # ledger is unchanged (the reports are committed to it); a read that
    # could not be made, or a report file that could not be read, is never
    # kept (only a text, or "there is no such report", is).
    from self_learn.inbox_page import NO_REPORT

    from .routes import _read

    home = _home(request)
    found = await asyncio.to_thread(
        _read, request, ("weekly-report", date), lambda: ledger.weekly_report(home, date),
        keep=lambda r: r.read and (r.text is not None or r.error in NO_REPORT))
    text = found.text
    # The run's facts beside the report (`report_view.build` still reads
    # them from the ledger in this process; docs/ui-data-flow.md lists it),
    # off the event loop too.
    view = await asyncio.to_thread(report_view.build, text, home) if text is not None else None
    if not found.read:
        status = 503  # could not be read: never "no such report"
    else:
        status = 200 if text is not None or date is None else 404
    return _render(request, "overseer_report.html", {
        "report_text": text, "report_error": found.error, "date": date, "view": view,
        # Humane UI lane 5: the "In short" box (read only).
        "in_short": summary_routes.box_for_report(request, text, date),
        "dates": list(found.dates),
    }, status_code=status)


# ------------------------------------------------------------------ mutations


@router.post("/inbox/seen-all", response_class=HTMLResponse)
async def inbox_seen_all(request: Request, selected: str | None = Form(None)) -> HTMLResponse:
    await _run_verb(request, ["attention", "seen", "--all-decided"])
    read = await _doc(request)
    return _render(request, "partials/workspace_list.html", _list_ctx(read, selected))


@router.post("/inbox/{item_id}/seen")
async def inbox_seen(request: Request, item_id: str) -> Response:
    if not _ITEM_ID_RE.match(item_id):
        return Response(status_code=400)
    await request.app.state.runner.run(["attention", "seen", item_id])
    return Response(status_code=204)


def _answer_partial(request: Request, item: dict, packet_read: ledger.PacketRead | None,
                    answer: dict, *, data: ledger.InboxItem, list_read: ledger.CliRead | None = None,
                    status_code: int = 200) -> HTMLResponse:
    """The answer bar after an action, built from what the handler's read
    gave (*data*): reads nothing."""
    ctx = _workspace_ctx(request, item, packet_read, deferred=False, data=data, answer=answer)
    # Walk fixes, item 5: after an undo or a redo, "What it changes now"
    # is drawn again (out of band) from the fresh read; not when that read
    # could not be made (`unread`): the old words would be drawn as new.
    ctx["oob_meanwhile"] = (answer.get("state") == "undone" and not answer.get("closed")
                            and not answer.get("unread"))
    if answer.get("state") == "recorded" and not answer.get("unread"):
        # Walk 2 (D3): the top of the page re-reads after an answer: the
        # chip says where the item is now, and an item the answer moved on
        # says so under "Meanwhile" too, so nothing at the top still shows
        # the state before the answer.
        successor = answer.get("successor")
        if answer.get("closed"):
            ctx["oob_chips"] = successor or {"class": "answered", "chip": "Answered: nothing waits "
                                             "on you here"}
            ctx["meanwhile_override"] = ((successor or {}).get("meanwhile")
                                         or f"Nothing waits on you here now. {answer.get('receipt')}")
            ctx["oob_meanwhile"] = True
        else:
            ctx["oob_chips"] = _view_item(item)
    if list_read is not None:
        ctx.update({"oob_list": True, **_list_ctx(list_read, item.get("id"))})
    instance = getattr(request.state, "answer_instance", None)
    if instance:
        fresh = getattr(request.state, "readback_question", ctx["question"])
        committed = answer.get("committed") or {}
        lagged = (fresh and isinstance(committed.get("revision"), int)
                  and fresh.get("revision") != committed["revision"])
        if answer.get("state") == "recorded" and (not fresh or lagged):
            fresh = {**request.state.question, "state": "unknown", "can_change": False,
                     "receipt": answer.get("committed"), "unavailable_reason":
                     "Reload to see where this question stands."}
        return _question_fragment(request, fresh or request.state.question, instance,
                                  result=answer, token=request.state.answer_token,
                                  workspace=ctx if instance == "ws-answer" else None)
    return _render(request, "partials/workspace_answer.html", ctx, status_code=status_code)


_ROW_T_RE = re.compile(r"^\d{1,6}$")


def _row_t(value: str | None) -> int | None:
    value = (value or "").strip()
    return int(value) if _ROW_T_RE.match(value) else None


#: Walk 2 (D6): the origins of words sent alone that a note-required
#: option may take as its note: the person's own typed words (cited, never
#: recorded twice: `--words-from`), and the agent's draft they sent (sent
#: again with its draft id, so it stays recorded as the agent's draft).
_REUSABLE_ORIGINS = ("typed", "draft-accepted", "draft-edited")


def _reusable(row: dict | None) -> dict | None:
    """Walk 2 gate r1 F4 (the orchestrator's ruling): words sent WITH an
    option are offered too (after "Change my answer"): the person's typed
    words by reference (their statement), the agent's draft only with its
    draft id, so it stays the agent's."""
    if (row is None or row.get("role") != "user" or row.get("kind") != "reply"
            or row.get("origin") not in _REUSABLE_ORIGINS
            or not isinstance(row.get("t"), int)):
        return None
    words = row.get("text")
    if not isinstance(words, str) or not words.strip():
        return None
    draft = row.get("draft_id") if isinstance(row.get("draft_id"), str) else None
    draft = draft if draft and _DRAFT_ID_RE.match(draft) else None
    if row.get("option") and row.get("origin") != "typed" and draft is None:
        return None
    return {"t": row["t"], "text": words, "origin": row.get("origin"), "draft_id": draft}


def _sent_words(rows: tuple[dict, ...], t: int | None) -> str | None:
    """Walk fixes, item 3: the words the person typed and sent on this item
    as transcript row *t* (a reply with no option), or ``None``, from the
    item's *rows* (already read). The same test the answer verb's
    ``--words-from`` applies."""
    if t is None:
        return None
    row = next((r for r in rows if r.get("t") == t), None)
    if (row is None or row.get("role") != "user" or row.get("origin") != "typed"
            or row.get("kind") != "reply"):
        return None
    words = row.get("text")
    return words if isinstance(words, str) and words.strip() else None


def _last_sent(rows: tuple[dict, ...] | list[dict], t: int | None) -> dict | None:
    """Walk 2 (D6): the words last sent alone on this item, whatever sent
    them (Send, Ctrl+Enter, a draft card, a visit before a reload): row *t*
    when the bar carried it, else the item's newest answer row when it
    holds words (gate r1 F4: with an option too, e.g. before "Change my
    answer"). From the item's *rows* (already read). ``{t, text, origin,
    draft_id}`` or ``None``."""
    rows = list(rows)
    if t is not None:
        hit = _reusable(next((r for r in rows if r.get("t") == t), None))
        if hit is not None:
            return hit
    answers = [r for r in rows if r.get("role") == "user" and r.get("kind") in ("reply", "ran-sudo")]
    # Gate r2 R2-F2: the newest answer row that holds words, walking back
    # past a plain click (or a ran-sudo row), which holds none; a row that
    # reused words stands for the typed row it cites. The first row with
    # words decides: an agent's relayed words are never passed over.
    for row in reversed(answers):
        words = row.get("text")
        if isinstance(words, str) and words.strip():
            return _reusable(_cited(rows, row))
    return None


def _cited(rows: list[dict], row: dict | None) -> dict | None:
    """Gate r2 R2-F2: a row that took its words by ``--words-from`` (origin
    ``clicked``, the same text) stands for the typed row it cites, so the
    offer cites that row's statement again, never a second one."""
    cited = (row or {}).get("words_from")
    if row is None or row.get("origin") != "clicked" or not isinstance(cited, int):
        return row
    return next((r for r in rows if r.get("t") == cited), None)


def _draft_option(rows: tuple[dict, ...], item: dict, draft_id: str | None) -> dict | None:
    """Walk fixes gate r2 N1: the offered option the agent's draft
    *draft_id* carries, from the item's own transcript (*rows*, read on the
    server), so a page that forgot it (blocked browser storage) still arms
    an approval that comes with the draft. ``None`` when the draft carries
    no offered option."""
    if draft_id is None:
        return None
    row = next((r for r in rows
                if r.get("kind") == "draft" and r.get("draft_id") == draft_id), None)
    wanted = (row or {}).get("option")
    return next((o for o in item.get("options") or [] if o.get("id") == wanted), None) if wanted else None


def _needs_draft_confirm(message: str) -> bool:
    """Gate r2 N1: the answer verb refused an approval sent with the
    agent's draft until it is confirmed (its own words, not re-typed)."""
    from self_learn.attention_answers import DRAFT_NEEDS_CONFIRM

    return DRAFT_NEEDS_CONFIRM in message


#: Gate r2 N1: what the page says when the verb asked for a confirmation
#: the page could not arm itself (it could not tell which option it was).
DRAFT_CONFIRM_UNARMED = ("The agent's draft carries an option that approves this change, so it "
                         "is confirmed first; nothing was recorded. Click that option's own button "
                         "to choose it, then confirm.")


#: Walk 2 (D1): an approve option always asks once more, whatever sent it
#: (a click, a key, a draft): this approves a change outside self-learn.
APPROVE_LINE = ("“{label}” approves this change: an agent then carries it out in a terminal you "
                "can see.")
#: Walk fixes gate r1 F2: an approve option that rides with the agent's
#: draft (Send, Ctrl+Enter, or the card's "Send the draft as is"), not with
#: a click on that option's own button.
DRAFT_APPROVE_LINE = ("The agent's draft is sent as “{label}”, and that approves this change: an "
                      "agent then carries it out in a terminal you can see. Sending a draft never "
                      "approves on its own.")
#: Walk 2 (D1): withdrawing approved work (a change of mind on an item
#: being carried out) asks once more.
WITHDRAW_LINE = ("“{label}” withdraws your approval: nothing will be carried out, and a session "
                 "that tries to claim the work is refused.")
#: "I ran it" (the sudo steps), the one answer option not in the item's own
#: list; it arms only when a key sent it (walk 2, D2).
RAN_SUDO_OPTION = "opt-ran-sudo"
_RAN_SUDO = {"id": RAN_SUDO_OPTION, "label": "I ran it", "effect": "ran-sudo"}


def consequential(item: dict, option: dict | None) -> bool:
    """Walk 2 (D1): an answer option that asks once more whatever input
    sent it, a mouse click included: one marked ``confirm``, one that
    registers or approves, and any answer that withdraws or declines
    approved work (an item being carried out)."""
    if option is None:
        return False
    return bool(option.get("confirm") or option.get("effect") in ("approve", "register")
                or (item.get("class") == "approved" and option.get("via", "answer") == "answer"))


def _words_settle(item: dict, has_plan: bool) -> bool:
    """Walk 2 (D2): whether words sent alone settle something (answer the
    item, overturn a decision), so Ctrl+Enter arms them; words on an item
    with a plan or on work being carried out decide nothing."""
    if item.get("class") == "approved":
        return False
    return not (item.get("class") == "needs-you" and has_plan)


def _has_plan(item: dict) -> bool:
    return any(o.get("effect") == "approve" for o in item.get("options") or [])


#: Walk 2 gate r1 F1: what a stale page (an old tab, an old link) is told
#: when the question it shows has moved on; nothing is recorded.
MOVED_APPROVED = ("This question has moved on: you approved it, and it is being carried out, so "
                  "nothing was recorded and nothing was started again. Its own options are "
                  "below; while a session holds the work they are off.")
MOVED_DONE = ("This change was already carried out by an agent, so nothing was recorded: a new "
              "answer here would start it over. To overturn it, say so in your own words below.")
#: Gate r2 R2-F1: a note offered on the old question cannot go with an
#: answer on the item that took it over (its rows are numbered apart).
MOVED_WORDS = ("This question has moved on: you approved it, and it is being carried out, so "
               "the note offered with this answer, sent on the old question, cannot go with it. "
               "Nothing was recorded. Its own options are below: pick one again, with a note "
               "written here.")
#: ... and what "Change my answer" (a read, nothing sent) shows for it.
MOVED_APPROVED_VIEW = ("This question has moved on: you approved it, and it is being carried out. "
                       "Its own options are below; while a session holds the work they are off.")
MOVED_DONE_VIEW = ("This change was already carried out by an agent. A new answer here would start "
                   "it over; to overturn it, say so in your own words below.")


def _item_or_answered(data: ledger.InboxItem, item_id: str) -> dict | None:
    """The listed item, or (walk 2, D3, "Change my answer") the answered
    ask whose answer can still change, by the CLI's own rule, from the
    item's ``inbox-item`` read with ``answered``. Walk 2 gate r1 F1: an
    answered ask whose subject moved on to a listed item (approved, being
    carried out, carried out) is that item, marked `moved_from`, so its
    own rules answer: never the ask's old options."""
    read = data.list
    found = _find(read, item_id)
    if found is not None or not _ITEM_ID_RE.match(item_id):
        return found
    if data.answered is not None:
        return data.answered
    moved = data.successor
    if moved is None:
        return None
    return {**(_find(read, str(moved.get("id"))) or moved), "moved_from": item_id}


def _reply_of(text: str | None, draft_id: str | None) -> dict | None:
    """The reply whose recording the item's read previews: the box's text
    and draft, or ``None`` when there is neither (the general line needs
    no read)."""
    if text is None and draft_id is None:
        return None
    return {"text": text, "draft_id": draft_id}


def _gone_or_unread(request: Request, data: ledger.InboxItem, item_id: str) -> HTMLResponse:
    """An item an action could not find. When the inbox itself could not
    be read (its reader is broken) that is said and nothing is done
    (:class:`ledger.ReadFailed`, the app's read-failed bar in the answer
    bar's place); otherwise the item is gone."""
    unread = _unread(data.list)
    if unread is not None:
        raise ledger.ReadFailed(unread)
    return _render(request, "partials/workspace_gone.html", {"gone": item_id}, status_code=404)


@router.post("/inbox/{item_id}/answer", response_class=HTMLResponse)
async def inbox_answer(
    request: Request,
    item_id: str,
    option: str | None = Form(None),
    text: str | None = Form(None),
    draft_id: str | None = Form(None),
    confirm: str | None = Form(None),
    keyed: str | None = Form(None),
    from_draft: str | None = Form(None),
    words_from: str | None = Form(None),
    sent_t: str | None = Form(None),
    instance_id: str | None = Form(None),
    report_id: str | None = Form(None),
    subject_id: str | None = Form(None),
    expected_revision: str | None = Form(None),
    question_version: str | None = Form(None),
    submission_token: str | None = Form(None),
    intent: str | None = Form(None),
) -> HTMLResponse:
    option = (option or "").strip() or None
    draft_id = (draft_id or "").strip() or None
    text = text if text is not None and text.strip() else None
    guards: list[str] = []
    if instance_id is not None and not _INSTANCE.fullmatch(instance_id):
        return HTMLResponse("Unknown answer form.", status_code=400)
    if report_id and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", report_id):
        return HTMLResponse("Unknown report date.", status_code=400)
    def read_problem(message: str) -> HTMLResponse:
        if instance_id:
            return _question_fragment(request, {"item_id": item_id, "state": "unknown"},
                                      instance_id, result={"state": "error", "text": text,
                                                           "message": message})
        return _unread_bar(request)

    # ONE read before anything is decided (S-210): the list,
    # the answered ask an unlisted id names (or the item that took it
    # over), the item's conversation (the draft's option, words reused or
    # last sent) and how the box's text would be recorded. A read that
    # could not be made puts its bar in the answer bar's place, and
    # nothing is sent.
    try:
        data = await _item_data(request, item_id, rows=True, answered=True,
                                question=True, report_date=report_id, reply=_reply_of(text, draft_id))
        item = _item_or_answered(data, item_id)
        if _unread(data.list):
            return read_problem(UNREAD_BAR)
        question = _question(data, item)
        if instance_id:
            if not question:
                return read_problem("The report question could not be verified. Reopen its workspace.")
            current = (question.get("item_id") == item_id and item and item.get("id") == item_id
                       and question.get("subject_id") == subject_id == item.get("subject")
                       and question.get("report_id") == report_id
                       and question.get("question_version") == question_version and question_version
                       and str(question.get("revision")) == expected_revision
                       and (question.get("state") == "open" or
                            (question.get("state") == "answered" and question.get("can_change"))))
            if not current or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", submission_token or ""):
                return _question_fragment(request, question, instance_id, result={
                    "state": "review", "text": text, "draft_id": draft_id, "message":
                    "This form is out of date. Review the current answer before submitting again."})
            request.state.question = question
            request.state.answer_instance = instance_id
            request.state.answer_token = submission_token
            guards = ["--expected-revision", str(expected_revision), "--question-version",
                      str(question_version), "--submission-token", str(submission_token)]
            if intent == "words" and from_draft != "1":
                option = None
            elif intent == "choice" and not option:
                return read_problem("Choose an option before confirming.")
        elif (question and question.get("question_version") and item
              and item.get("id") == question.get("item_id") and item.get("class") != "approved"
              and item.get("state") != "awaiting-sudo" and not item.get("undo")):
            return read_problem("Reopen this question to review the current answer.")
        if item is None:
            return _gone_or_unread(request, data, item_id)
    except ledger.ReadFailed:
        return read_problem(UNREAD_BAR)
    reuse_t = _row_t(words_from)
    # Walk fixes, item 3: the row of words sent alone earlier in this visit
    # (the bar carries it after a words-only send), kept across a refusal.
    last_sent = _row_t(sent_t)
    packet_read: ledger.PacketRead | None = None
    has_plan = _has_plan(item)

    def fail(message: str, status: int = 200, **extra: Any) -> HTMLResponse:
        return _answer_partial(request, item, packet_read,
                               {"state": "error", "message": message, "text": text,
                                "draft_id": draft_id, "sent_t": last_sent, **extra},
                               data=data, status_code=status)

    if item.get("moved_from"):
        # Walk 2 gate r1 F1: the page showed a question that has moved on;
        # the answer belongs to the item that took it over, by its rules.
        item_id = str(item["id"])
        # Gate r2 R2-F1: the old tab's row numbers (a reused note, the
        # words sent alone) and its draft id are the ASK's; the item that
        # took it over numbers its own rows, so they are never read there.
        moved_words = reuse_t is not None or draft_id is not None
        last_sent = None
        offered = option is None or any(o.get("id") == option for o in item.get("options") or [])
        keeps_draft = item.get("class") == "decided" or not offered
        if not keeps_draft and moved_words:
            draft_id = None
        # That item's own conversation and preview (a second read, only for
        # a page that showed a question which has moved on).
        try:
            data = await _item_data(request, item_id, with_list=False, rows=True,
                                    reply=_reply_of(text, draft_id))
        except ledger.ReadFailed:
            return _unread_bar(request)
        if item.get("class") == "decided":
            return fail(MOVED_DONE)
        if not offered:
            return fail(MOVED_APPROVED)
        if moved_words:
            return fail(MOVED_WORDS)
    bound_option = None
    if instance_id and option and question:
        bound_option = next((o for o in question.get("options") or [] if o.get("id") == option), None)
        if bound_option is None or bound_option.get("disabled"):
            return fail("This report question no longer offers that choice.")
    if option is not None and not _OPTION_ID_RE.match(option):
        return fail("That option is not one this item offers.", 400)
    if draft_id is not None and not _DRAFT_ID_RE.match(draft_id):
        return fail("That draft is not one this item holds.", 400)
    if option is None and text is None and draft_id is None:
        return fail("Pick an option or write your answer first.")
    chosen = next((o for o in item.get("options") or [] if o.get("id") == option), None)
    if option is not None and chosen is None and option != RAN_SUDO_OPTION:
        return fail("That option is not one this item offers.", 400)
    # Walk 2 gate r1 F2: the option the agent's draft carries, read from
    # the server's transcript whatever its effect, so a keyed send whose
    # page lost the draft's option is still armed by what it would settle.
    carried = _draft_option(data.rows, item, draft_id) if option is None else None
    if carried is not None and consequential(item, carried):
        # Gate r2 N1: an approval or register the draft carries arms like
        # any other (walk 2, D1: so does any option that withdraws
        # approved work).
        chosen = carried
    if chosen is not None and chosen.get("disabled"):
        # Follow-ups 2 (gap 2): a change of mind is off while a session
        # holds the work; the reason says what to do instead.
        return fail(f"“{chosen.get('label')}” is off: {chosen.get('disabled')}.")
    reused: str | None = None
    if reuse_t is not None:
        reused = _sent_words(data.rows, reuse_t)
        if chosen is None or text is not None or draft_id is not None or reused is None:
            return fail("Those words are not ones you sent on this item; write the note in the "
                        "box instead.", 400)
    note_required = chosen and (chosen.get("note") == "required" or
                                (bound_option and bound_option.get("note_required")))
    if note_required and chosen and text is None and reused is None:
        # Walk fixes, item 3; walk 2 (D6): the words last sent alone on this
        # item, by any send path, are offered as the note in one click, so
        # the person never types them twice.
        offer = _last_sent(data.rows, last_sent)
        return fail(f"“{chosen.get('label')}” needs a note: write it in the box, then click it "
                    "again.", reuse={**offer, "option": chosen} if offer is not None else None)
    armed = confirm == "1"
    by_key = keyed == "1"
    # Gate r1 F2 / r2 N1: any approval that goes with the agent's draft
    # (the page's mark, or a draft id on the request) asks once more; the
    # answer verb refuses it without --confirm anyway.
    by_draft = from_draft == "1" or draft_id is not None
    shown_option = chosen if chosen is not None else (_RAN_SUDO if option == RAN_SUDO_OPTION else None)
    if shown_option is None and by_key and carried is not None:
        # Walk 2 gate r1 F2: a key sent the agent's draft and the page lost
        # its option; the server's read of the draft names what it settles.
        shown_option = carried

    def arm(message: str, **extra: Any) -> HTMLResponse:
        return _answer_partial(request, item, packet_read, {
            "state": "armed", "option": shown_option, "text": text, "draft_id": draft_id,
            "words_from": reuse_t, "sent_t": last_sent, "message": message, **extra,
        }, data=data)

    if not armed:
        if chosen is not None and (chosen.get("confirm") or chosen.get("effect") == "register"):
            # §3.7 "This registers <path> in git mode. Confirm?": the path
            # and mode are in the question itself (the overseer's validator
            # refuses an ask whose text does not name the register path
            # exactly and its mode), so the armed line repeats the question
            # rather than a path field §4.1/§4.3 do not carry. The packet's
            # full question, not the list title: the title is cut at 200
            # characters and the path can sit past the cut (gate r2 NIT A).
            packet_read = await _packet(request, item_id)
            packet_q = (packet_read.data or {}).get("question") if isinstance(
                packet_read.data, dict) else None
            question = packet_q if isinstance(packet_q, str) and packet_q.strip() else item.get("title")
            return arm(f"“{chosen.get('label')}” answers “{question}”, and it acts outside "
                       "self-learn once you confirm it. Confirm?")
        if chosen is not None and chosen.get("effect") == "approve":
            packet_read = await _packet(request, item_id)
            sudo = _sudo_steps(packet_read.data)
            if sudo:
                return arm("You run these yourself; the agent does the rest after you click "
                           "I ran it.", sudo=sudo)
        if (bound_option and bound_option.get("confirm")) or consequential(item, chosen) or (by_key and (
                shown_option is not None or _words_settle(item, has_plan))):
            # Walk 2 (D1): an approval, or withdrawing approved work, asks
            # once more whatever sent it, a mouse click included (this
            # revises design r2 §0 call 3 and S-130's "a click sends at
            # once"). Walk 2 (D2): a key never settles anything: any option
            # a key pressed, and words Ctrl+Enter sent that would settle the
            # item, are armed; only the panel's Confirm sends. Gate r1 F2: an
            # approval carried by the agent's draft says so.
            note = text if text is not None else reused
            # Gate r1 F3: whose words the box holds, by the verb's own rule
            # (the read's preview of this text, with no draft).
            if draft_id is not None:
                words = AGENT_DRAFT
            elif text is not None:
                words = whose_words((data.preview or {}).get("origin"))
            else:
                words = YOUR_WORDS
            return arm(arm_line(item, chosen if chosen is not None else shown_option,
                                has_plan=has_plan, by_key=by_key, by_draft=by_draft, note=note,
                                words=words))
    argv = ["attention", "answer", item_id]
    if option is not None:
        argv += ["--option", option]
    reply_path: Path | None = None
    try:
        if text is not None:
            reply_path = _reply_file(request, text)
            argv += ["--text-file", str(reply_path)]
        if draft_id is not None:
            argv += ["--draft", draft_id]
        if reuse_t is not None:
            argv += ["--words-from", str(reuse_t)]
        if armed and chosen is not None and (
                chosen.get("confirm") or chosen.get("effect") == "register"
                or (bound_option and bound_option.get("confirm"))
                or ((draft_id is not None or instance_id) and chosen.get("effect") == "approve")):
            argv.append("--confirm")
        argv.extend([*guards, "--json"])
        result = await _run_verb(request, argv, publish=False)
    finally:
        if reply_path is not None:
            try:
                reply_path.unlink()
            except OSError:
                pass
    if not result.ok:
        await _publish_after(request, None)
        message = _verb_message(result)
        if _needs_draft_confirm(message):
            # Gate r2 N1: the verb asked for the confirmation the page
            # could not arm (it could not read which option the draft
            # carries); say so in words, never the verb's flag.
            return fail(DRAFT_CONFIRM_UNARMED)
        return fail(message, keep_token=True)
    evidence = result.evidence or {}
    state = evidence.get("state")
    # No option chosen (typed words, or an agent draft sent without one):
    # on an item with a plan that decides nothing (§1.3), and the page says so.
    no_option = option is None
    # ONE read after the verb: the list as it is now, the item's
    # conversation, and the answered ask whose answer can still change (by
    # its id, or, for approved work, by its subject). A read that could not
    # be made never turns the recorded answer into an error: the receipt
    # comes from the verb's own evidence, and nothing is claimed about
    # where the item is now (`unread`).
    subject = item.get("subject") if item.get("class") == "approved" else None
    try:
        after: ledger.InboxItem | None = await _item_data(
            request, item_id, rows=True, answered=True, question=True, report_date=report_id,
            subject=subject if isinstance(subject, str) else None)
    except ledger.ReadFailed as exc:
        uilog.log(f"inbox: the read after an answer failed: {exc}")
        after = None
    await _publish_after(request, after)
    unread = after is None or _unread(after.list) is not None
    list_read = None if unread or after is None else after.list
    fresh = item if unread else _find(list_read, item_id)
    # The answer can move the item on: an approval becomes a "Being carried
    # out" item with its own id, an answered ask leaves the list. Its old
    # options are then not offered again on this page.
    successor = None if fresh is not None else next(
        (_view_item(i) for i in _items(list_read)
         if i.get("subject") == item.get("subject") and i.get("id") != item_id), None)
    row_t = evidence.get("transcript_row")
    words_alone = (no_option and text is not None and draft_id is None
                   and evidence.get("recorded_as") == "as your words" and isinstance(row_t, int))
    recorded_as = str(evidence.get("recorded_as") or "")
    # Walk 2 (D3): the receipt names the decision and what happens next;
    # the option is the one the record took (named, or the draft's own,
    # from the conversation read before the verb: a draft is never changed
    # by an answer).
    took = shown_option
    if took is None and draft_id is not None:
        took = _draft_option(data.rows, item, draft_id)
    receipt = answer_receipt(item, took, has_plan=has_plan, state=state, recorded_as=recorded_as)
    # Walk 2 (D3): while the answer can still change, one click goes back
    # to the options: approved work's own options (until a session claims
    # it), or the answered ask's, which a later answer replaces.
    change: dict | None = None
    if fresh is None and after is not None:
        if successor is not None and successor.get("class") == "approved":
            if any(not o.get("disabled") and o.get("via", "answer") == "answer"
                   for o in successor.get("options") or []):
                change = {"id": successor["id"], "where": "successor"}
        else:
            again = after.answered
            if again is None and item.get("class") == "approved":
                again = after.answered_for_subject
            if again is not None and again.get("options"):
                change = {"id": again["id"], "where": "answered"}
    if instance_id:
        # An old item passed on for its receipt cannot re-enable its stale form.
        request.state.readback_question = _question(after, fresh or after.answered) if after and not unread else None
    return _answer_partial(request, fresh or item, packet_read, {
        "state": "recorded",
        "recorded_as": recorded_as,
        "receipt": receipt,
        "committed": evidence.get("receipt"),
        "sent_text": text if text is not None else None,
        "item_state": state,
        "closed": fresh is None,
        "unread": unread,
        "successor": successor,
        "change": change,
        "words_alone_on_plan": no_option and state == "open" and (
            any(o.get("effect") == "approve" for o in item.get("options") or [])
        ),
        "run": _with_command(evidence.get("run")),
        "warnings": evidence.get("warnings") or [],
        "registration": evidence.get("registration"),
        "sent_t": row_t if words_alone else (None if option is not None else last_sent),
    }, data=after if after is not None else data, list_read=list_read)


@router.get("/inbox/{item_id}/change", response_class=HTMLResponse)
async def inbox_change(request: Request, item_id: str, instance_id: str | None = None,
                       report_id: str | None = None, view: str = "change") -> HTMLResponse:
    """Walk 2 (D3): "Change my answer": the answer bar again, with the
    item's options, for an answer that can still change (an answered ask
    stays answerable until the overseer's next weekly run; the newest
    answer counts)."""
    # ONE read: the list, the answered ask (or the item that took it over)
    # and the conversation the bar's undo/redo offer reads. A read that
    # could not be made says so in the answer bar's place (a GET, so the
    # app's own handler would answer a 503 that swaps nothing).
    if instance_id:
        if not _INSTANCE.fullmatch(instance_id):
            return HTMLResponse("Unknown answer form.", status_code=400)
        try:
            current = await _item_data(request, item_id, answered=True, question=True, report_date=report_id)
            q = _question(current, _item_or_answered(current, item_id)) if not _unread(current.list) else None
        except ledger.ReadFailed:
            q = None
        return _question_fragment(request, q or {"item_id": item_id, "state": "unknown"},
                                  instance_id, result={"state": "changing"} if view == "change" else None)
    try:
        data = await _item_data(request, item_id, rows=True, answered=True, question=True)
        item = _item_or_answered(data, item_id)
        if item is None:
            return _gone_or_unread(request, data, item_id)
        moved = (await _item_data(request, str(item["id"]), with_list=False, rows=True)
                 if item.get("moved_from") else None)
    except ledger.ReadFailed:
        return _unread_bar(request)
    if moved is not None:
        # Walk 2 gate r1 F1: never the answered ask's old options once its
        # subject moved on; the item that took it over, by its own rules
        # (and its own conversation: a second read, only here).
        return _answer_partial(request, item, None, {
            "state": "error",
            "message": MOVED_DONE_VIEW if item.get("class") == "decided" else MOVED_APPROVED_VIEW},
            data=moved)
    return _answer_partial(request, item, None, {"state": "changing"}, data=data)


@router.post("/inbox/{item_id}/undo", response_class=HTMLResponse)
async def inbox_undo(request: Request, item_id: str, redo: str | None = Form(None),
                     confirm: str | None = Form(None),
                     keyed: str | None = Form(None)) -> HTMLResponse:
    # ONE read before the verb: the item, and the conversation its undo or
    # redo offer reads. One that could not be made runs nothing.
    try:
        data = await _item_data(request, item_id, rows=True)
        item = _find(data.list, item_id)
        if item is None:
            return _gone_or_unread(request, data, item_id)
    except ledger.ReadFailed:
        return _unread_bar(request)
    again = redo == "1"
    label = (item.get("undo") or {}).get("redo_label" if again else "label")
    if confirm != "1" and (undo_arms(item.get("kind")) or keyed == "1"):
        # Walk 2 (D1): an undo that turns something off or reverses an
        # applied change (and its redo) asks once more, whatever sent it;
        # walk 2 (D2): `u` only arms any undo. The panel says what it does.
        return _answer_partial(request, item, None, {
            "state": "armed-undo", "redo": again, "label": label,
            "message": undo_arm_line(item.get("kind"), redo=again, label=label,
                                     keyed=keyed == "1"),
        }, data=data)
    argv = ["attention", "undo", item_id] + (["--redo"] if again else [])
    result = await _run_verb(request, argv, publish=False)
    if not result.ok:
        await _publish_after(request, None)
        return _answer_partial(request, item, None,
                               {"state": "error", "message": _verb_message(result)}, data=data)
    # ONE read after the verb: the list, the conversation and the packet
    # ("What it changes now" is drawn again from it). One that could not be
    # made never turns the undo into an error: the page says what was done
    # and claims nothing about where the item is now.
    try:
        after: ledger.InboxItem | None = await _item_data(request, item_id, rows=True, packet=True)
    except ledger.ReadFailed as exc:
        uilog.log(f"inbox: the read after an undo failed: {exc}")
        after = None
    await _publish_after(request, after)
    unread = after is None or _unread(after.list) is not None
    list_read = None if unread or after is None else after.list
    # An undo can move the item on (reopening a withdrawn ask makes it a
    # needs-you item again, under its own id): the page then says so, so
    # its own click is never reported as "resolved elsewhere".
    fresh = item if unread else _find(list_read, item_id)
    successor = None if fresh is not None else next(
        (_view_item(i) for i in _items(list_read)
         if i.get("subject") == item.get("subject") and i.get("id") != item_id), None)
    # Walk fixes, item 5: plain words for what it did (the verb's own line
    # sits in a details fold), and "What it changes now" is drawn again
    # from a fresh read, so it describes the item after the undo.
    answer = {"state": "undone", "redo": again,
              "words": undo_words(item.get("kind"), redo=again, label=label),
              "message": (result.stdout or "").strip(),
              "closed": fresh is None, "successor": successor, "unread": unread}
    packet_read: ledger.PacketRead | None = None
    if after is not None and not unread and fresh is not None:
        packet_read = (await _packet(request, item_id, command=True) if after.packet_by_command
                       else after.packet)
    return _answer_partial(request, fresh or item, packet_read, answer,
                           data=after if after is not None else data, list_read=list_read)


@router.post("/inbox/{item_id}/feedback", response_class=HTMLResponse)
async def inbox_feedback(request: Request, item_id: str, wanted: str = Form(...)) -> HTMLResponse:
    if wanted not in ("needs-you", "decided", "silent"):
        return HTMLResponse("unknown feedback", status_code=400)
    read = await _doc(request)
    item = _find(read, item_id) or {"id": item_id}
    result = await _run_verb(request, ["attention", "feedback", item_id, "--wanted", wanted])
    return _render(request, "partials/workspace_feedback.html", {
        "ok": result.ok,
        # Walk fixes, item 5: plain words; the verb's line (ids) in a fold.
        "words": feedback_words(item, wanted) if result.ok else None,
        "message": (result.stdout if result.ok else _verb_message(result)).strip(),
        "item_id": item_id,
    })


@router.post("/inbox/{item_id}/provenance")
async def inbox_provenance(request: Request, item_id: str, text: str = Form(""),
                           draft_id: str = Form("")) -> Response:
    """Walk fixes, item 2: how the reply box's text would be recorded, by
    the answer verb's own rule, as the person types (``{line, origin}``
    JSON for ``inbox.js``). Read-only; never records anything."""
    if not _ITEM_ID_RE.match(item_id):
        return Response(status_code=400)
    draft = draft_id.strip() or None
    if draft is not None and not _DRAFT_ID_RE.match(draft):
        line = provenance_line({'problem': 'that draft is not one this item holds'})
        return Response(json.dumps(line), media_type='application/json')
    try:
        data = await _item_data(request, item_id, with_list=False,
                                reply={"text": text if text.strip() else None, "draft_id": draft})
    except ledger.ReadFailed as exc:
        # Claims nothing: the line says it could not be checked.
        preview: dict = {"problem": f"how it would be recorded could not be read ({exc})"}
    else:
        preview = data.preview or {}
    return Response(json.dumps(provenance_line(preview)), media_type="application/json")


@router.post("/inbox/{item_id}/run", response_class=HTMLResponse)
async def inbox_run(request: Request, item_id: str, login: str | None = Form(None)) -> HTMLResponse:
    read = await _doc(request)
    item = _find(read, item_id)
    if item is None:
        return _render(request, "partials/workspace_gone.html", {"gone": item_id}, status_code=404)
    argv = ["attention", "run", item_id] + (["--login"] if login == "1" else []) + ["--json"]
    result = await _run_verb(request, argv)
    data = _run_json(result)
    if data is not None and isinstance(data.get("message"), str) and data["message"].strip():
        message = data["message"].strip()
    else:
        message = ((result.stdout if result.ok else result.stderr) or "").strip() or _verb_message(result)
    split = (no_terminal({**(data or {}), "message": message}, login=login == "1")
             if result.exit_code == 5 else {"command": None, "lead": None})
    return _render(request, "partials/workspace_run.html", {
        "item": _view_item(item), "exit": result.exit_code, "login": login == "1",
        "message": message, "already_open": bool((data or {}).get("already_open")), **split,
    })


#: Follow-ups 2 (gap 2): what "Stop it" does, said before the person
#: confirms it (the same facts the verb's own sentence states after).
STOP_ARMED_LINE = (
    "Stop it closes the terminal carrying this out, so its session changes nothing more. A step "
    "it is in the middle of stops there and is not undone, and anything it already changed "
    "stays changed. Your approval stands until you choose a different answer. Stop it?"
)


@router.post("/inbox/{item_id}/stop", response_class=HTMLResponse)
async def inbox_stop(request: Request, item_id: str, confirm: str | None = Form(None)) -> HTMLResponse:
    """Follow-ups 2 (gap 2): "Stop it" on approved work a session claimed in
    the terminal this page opened. The first click arms it (what stopping
    does and does not do, in words); the confirm runs ``attention stop``.
    Afterwards the answer bar is drawn again from a fresh read, so the
    person's other options are clickable at once."""
    # ONE read before the verb (the item, and the conversation its bar
    # reads); one that could not be made runs nothing.
    try:
        data = await _item_data(request, item_id, rows=True)
        item = _find(data.list, item_id)
        if item is None:
            return _gone_or_unread(request, data, item_id)
    except ledger.ReadFailed:
        return _unread_bar(request)
    offered = any(o.get("via") == "stop" for o in item.get("options") or [])
    if not offered:
        return _answer_partial(request, item, None, {
            "state": "stop-error",
            "message": "There is nothing this page can stop on this item now.",
        }, data=data, status_code=400)
    if confirm != "1":
        return _answer_partial(request, item, None, {"state": "armed-stop",
                                                     "message": STOP_ARMED_LINE}, data=data)
    result = await _run_verb(request, ["attention", "stop", item_id], publish=False)
    if not result.ok:
        await _publish_after(request, None)
        return _answer_partial(request, item, None,
                               {"state": "stop-error", "message": _verb_message(result)}, data=data)
    # ONE read after the verb; one that could not be made never turns the
    # stop into an error (the page claims nothing about the item now).
    try:
        after: ledger.InboxItem | None = await _item_data(request, item_id, rows=True)
    except ledger.ReadFailed as exc:
        uilog.log(f"inbox: the read after a stop failed: {exc}")
        after = None
    await _publish_after(request, after)
    unread = after is None or _unread(after.list) is not None
    list_read = None if unread or after is None else after.list
    fresh = item if unread else _find(list_read, item_id)
    return _answer_partial(request, fresh or item, None, {
        "state": "stopped", "message": (result.stdout or "").strip(), "closed": fresh is None,
        "unread": unread,
    }, data=after if after is not None else data, list_read=list_read)


@router.post("/inbox/{item_id}/fix", response_class=HTMLResponse)
async def inbox_fix(request: Request, item_id: str, option: str = Form(...)) -> HTMLResponse:
    read = await _doc(request)
    item = _find(read, item_id)
    if item is None:
        return _render(request, "partials/workspace_gone.html", {"gone": item_id}, status_code=404)
    offered = {o.get("id") for o in item.get("options") or [] if o.get("via") == "fix"}
    if option not in offered:
        return _render(request, "partials/workspace_run.html", {
            "item": _view_item(item), "exit": 3, "login": False,
            "message": "That option is not one this item offers."}, status_code=400)
    argv = ["attention", "fix", item_id, "--option", option]
    result = await _run_verb(request, argv)
    return _render(request, "partials/workspace_run.html", {
        "item": _view_item(item), "exit": result.exit_code, "login": False, "fix": True,
        "message": ((result.stdout if result.ok else result.stderr) or "").strip()
        or _verb_message(result),
    })


@router.post("/inbox/{item_id}/check-login", response_class=HTMLResponse)
async def inbox_check_login(request: Request, item_id: str) -> HTMLResponse:
    outcome = await ask_runner(request).check_login()
    # One read of the list after the check: the envelope to the other tabs
    # and, when the login works, the list redrawn below.
    list_read = await _doc(request)
    try:
        await publish_attention(request, list_read)
    except Exception as exc:  # noqa: BLE001
        uilog.log(f"inbox: attention envelope not published: {exc}")
    next_jobs = ((await asyncio.to_thread(ledger.host_state, _home(request))).next_job
                 if outcome.ok else None)
    ctx: dict[str, Any] = {
        "ok": outcome.ok, "exit": outcome.exit_code, "message": outcome.message,
        "item_id": item_id, "next_jobs": next_jobs,
    }
    if outcome.ok:
        # Walk fixes, item 4: the outcome goes to the top of the page in
        # plain words (out of band), the list is redrawn with it (so the
        # item leaving it is the click's own, explained result), and the
        # ask panel's "login is broken" note is replaced.
        remaining = [i for i in _items(list_read) if i.get("class") == "needs-you"]
        ctx.update({"oob_list": True, **_list_ctx(list_read, item_id),
                    "still_open": _find(list_read, item_id) is not None,
                    "next_item": sorted(remaining, key=inbox_order)[0] if remaining else None})
    return _render(request, "partials/workspace_login.html", ctx)


@router.post("/inbox/{item_id}/ask", response_class=HTMLResponse)
async def inbox_ask(request: Request, item_id: str, message: str = Form("")) -> HTMLResponse:
    if not _ITEM_ID_RE.match(item_id):
        return HTMLResponse("unknown item", status_code=400)
    message = message.strip()
    if not message:
        return _render(request, "partials/workspace_ask_refused.html",
                       {"message": "Write a question first."}, status_code=400)
    runner = ask_runner(request)
    refused = runner.refusal(item_id)
    if refused is not None:
        return _render(request, "partials/workspace_ask_refused.html", {"message": refused},
                       status_code=409)
    read = await _doc(request)
    item = _find(read, item_id) or {}
    header = {"item_kind": item.get("kind"), "subject": item.get("subject"),
              "title": item.get("title")}
    refused = await runner.start(item_id, message, header=header)
    if refused is not None:
        return _render(request, "partials/workspace_ask_refused.html", {"message": refused},
                       status_code=409)
    return _render(request, "partials/workspace_ask_turn.html",
                   {"item_id": item_id, "message": message})


@router.post("/inbox/{item_id}/ask/stop", response_class=HTMLResponse)
async def inbox_ask_stop(request: Request, item_id: str) -> HTMLResponse:
    stopped = await ask_runner(request).stop(item_id)
    return _render(request, "partials/workspace_ask_refused.html", {
        "message": "Stopping the agent's answer…" if stopped else "Nothing was being answered.",
    })


# ------------------------------------------------------------------ navigate


@router.post("/navigate")
async def navigate(request: Request, path: str = Form("")) -> Response:
    """§4.7 (critique 10): ``self-learn-ui-open --page <path>`` tells an open
    window where to go. 204 when at least one connected page got it; 409
    when none is connected (the launcher then opens a window itself); 400
    for anything but an inbox or weekly-report path."""
    if not _NAVIGATE_RE.match(path) or "//" in path or ".." in path:
        return Response("navigate: only /inbox and /overseer-report paths", status_code=400)
    hub = request.app.state.app_hub
    if hub.subscriber_count == 0:
        return Response(status_code=409)
    await hub.publish({"type": "navigate", "path": path})
    return Response(status_code=204)
