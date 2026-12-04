"""Current report questions and receipts, projected from the existing answer journals.

The host supplies the questions in publication order, with their original wording.
Only the index and the attention verb determine whether they still take an answer.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from . import attention, intents, statements, user_model, workspace
from .overseer import conversation
from .weekly_facts import QUESTION_ID_RE


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, separators=(",", ":"), sort_keys=True,
                                     ensure_ascii=False).encode()).hexdigest()


def journal(path: Path) -> list[dict]:
    """An absent journal is empty. A damaged or inaccessible one is unavailable."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    rows = [json.loads(line) for line in lines if line.strip()]
    if not all(isinstance(row, dict) for row in rows):
        raise ValueError(f"{path.name} contains an invalid row")
    return rows


def _message(row: dict) -> str:
    source = row.get("source") or {}
    return source.get("workspace_ref") or source.get("message_ref") or ""


def _receipt(row: dict, *, choice: bool, linked: dict | None = None) -> dict:
    from .attention_answers import recorded_as_words

    origin = row.get("how") if choice else None
    reused = False
    if choice and linked and origin == "clicked":
        reused = bool(row.get("words_from")) or _message(linked) != _message(row)
        if not reused:
            origin = "typed"
    if not choice:
        recorder = row.get("recorded_by")
        origin = ("relayed" if recorder in {"agent", "steward", "overseer"} else
                  "typed" if recorder == "human" else "unknown")
    if choice and row.get("how") not in conversation.CHOICE_HOWS:
        raise ValueError("unrecognized choice provenance")
    if choice and row.get("statement") and not linked:
        raise ValueError("missing statement cited by a choice")
    return {
        "answer_ref": row["id"], "at": row["at"], "option_id": row.get("option"),
        "option_label": row.get("label"), "exact_text": row.get("text" if choice else "verbatim"),
        "origin": origin, "effect": row.get("effect"),
        "recorded_as": (recorded_as_words(str(origin), with_choice=choice, words_from=reused)
                        if origin != "unknown" else "as a recorded statement of unknown origin"),
    }


class _Sources:
    def __init__(self, home: Path):
        if not home.is_dir():
            raise FileNotFoundError("Ledger directory unavailable")
        self.home = home
        self.readings: dict[str, int] | None = None
        self.index = {row["id"]: row for row in conversation._load_questions(home)}
        try:
            stamp = (home / "overseer" / "open-questions.yaml").stat().st_mtime
            self.floor = datetime.fromtimestamp(int(stamp), timezone.utc)
        except FileNotFoundError:
            self.floor = None
        self.withdrawn = {r["id"]: r for r in conversation.load_withdrawn(home)}
        self.said = statements.list_statements(home)
        self.chose = journal(conversation.choices_path(home))
        # F-03: the published view, as the Inbox reads it.
        self.outcomes = intents.published_rows(home, lambda: journal(home / "attention" / "outcomes.jsonl"))
        self.by_id = {s["id"]: s for s in self.said}
        if any(not row.get("id") for row in self.chose):
            raise ValueError("choice missing its ID")

        # A correction can name only its predecessor. Follow the append order
        # so a second correction follows the first back to the original ask.
        self.refs: dict[str, str | None] = {}
        for row in self.said:
            self.refs[row["id"]] = ((row.get("source") or {}).get("question_id")
                                    or (row.get("answers") or {}).get("ref")
                                    or self.refs.get(row.get("amends", "")))

    def history(self, subject: str, index: dict) -> list[dict]:
        conflict = conversation.conflict_ref(index)
        refs = {subject, conflict} - {None}
        choices = [row for row in self.chose if row.get("how") != "ran-sudo"
                   and row.get("item_kind") not in ("decided.withdrawn", "decided.approved-done") and (
            row.get("subject") == subject or
            (not row.get("subject") and (row.get("answers") or {}).get("ref") in refs))]
        # A choice with freshly typed words is one answer. A choice reusing
        # earlier words is a second answer, even though it cites the same statement.
        paired = set()
        events = []
        for row in choices:
            linked = self.by_id.get(row.get("statement"))
            if linked and not row.get("words_from") and (
                _message(row) == _message(linked) or
                (row.get("how") == "relayed" and not (linked.get("source") or {}).get("workspace_ref")
                 and row.get("at") == linked.get("at"))
            ):
                paired.add(linked["id"])
            events.append((row, _receipt(row, choice=True, linked=linked)))
        for row in self.said:
            if row["id"] in paired:
                continue
            if self.refs[row["id"]] not in refs:
                # Legacy conflict words cite the statement pair. After index
                # rotation their workspace item still identifies the original ask.
                message = workspace.REF_RE.fullmatch(_message(row))
                if not (str(self.refs[row["id"]]).startswith("conflict:") and message and
                        message[1] == attention.item_id("ask.conflict", subject)):
                    continue
            events.append((row, _receipt(row, choice=False)))

        # T numbers order two sends on the same item within the clock's one
        # second resolution. Same-journal ties retain their append order.
        def order(event):
            row, _ = event
            when = conversation._utc(row.get("at"))
            if when is None:
                raise ValueError("answer has no readable timestamp")
            match = workspace.REF_RE.fullmatch(_message(row))
            return when, int(match[2]) if match else 0

        # Guarded and current CLI writes stamp their ordinal while holding
        # the ledger lock. Keep those positions even across a clock change.
        pinned: dict[int, dict] = {}
        legacy = []
        for row, receipt in events:
            number = row.get("answer_revision") or (row.get("source") or {}).get("answer_revision")
            if number is None:
                legacy.append((row, receipt))
            elif type(number) is int and 1 <= number <= len(events) and number not in pinned:
                pinned[number] = receipt
            else:
                raise ValueError("inconsistent answer revisions")
        legacy.sort(key=order)
        # Older cross-store events can share a second with no common
        # transcript clock. There is no evidence for choosing one as latest.
        if legacy and len(events) not in pinned:
            latest = legacy[-1][0]
            for other, _ in reversed(legacy[:-1]):
                if conversation._utc(other["at"]) != conversation._utc(latest["at"]):
                    break
                if ("verbatim" in other) == ("verbatim" in latest):
                    continue
                left = workspace.REF_RE.fullmatch(_message(other))
                right = workspace.REF_RE.fullmatch(_message(latest))
                if not left or not right or left[1] != right[1]:
                    raise ValueError("legacy answers have no recorded order within this second")
        remaining = iter(receipt for _, receipt in legacy)
        return [dict(pinned[n] if n in pinned else next(remaining), revision=n)
                for n in range(1, len(events) + 1)]


def _projection(subject: str | None, prompt: str, report_id: str | None) -> dict[str, Any]:
    return dict(subject_id=subject, report_id=report_id, prompt=prompt, kind=None, options=[],
                item_id=None, state="unknown", receipt=None, revision=None, question_version=None,
                can_change=False, successor_id=None, unavailable_reason=None)


def _question(sources: _Sources, question: dict, items: Sequence[dict] | None,
              published_row: Mapping[str, Any] | None = None, published_at: str | None = None) -> None:
    subject = question["subject_id"]
    row = sources.index.get(subject)
    withdrawn = sources.withdrawn.get(subject)
    history = sources.history(subject, row or (withdrawn or {}).get("row") or {})
    receipt = history[-1] if history else None
    question.update(receipt=receipt, revision=len(history))
    if withdrawn:
        question.update(state="closed", unavailable_reason=withdrawn.get("why") or
                        "The overseer withdrew this question.")
    elif row is None:
        question.update(state="answered" if receipt else "closed",
                        unavailable_reason="The question is no longer in the current index.")
    else:
        floor = conversation._answer_floor(row, sources.floor)
        at = conversation._utc(receipt["at"]) if receipt else None
        if at and floor and at < floor:
            receipt = None
        if conversation.has_plan(row):
            track = conversation.approval_track(row, sources.chose, sources.outcomes, since=floor)
            answered = track.state != "open"
            if answered:
                # Words sent about approved work do not overturn its decision.
                receipt = next((r for r in reversed(history) if r["option_id"]), None)
        else:
            answered = receipt is not None
        question.update(state="answered" if answered else "open", receipt=receipt)
    if row and not withdrawn and row.get("kind") == "reading":
        if sources.readings is None:
            doc = user_model.show(sources.home)
            sources.readings = {e["id"]: e["r"] for group in doc["containers"].values() for e in group}
        entry, revision = subject.split("@r")
        if sources.readings.get(entry) != int(revision):
            question.update(state="closed", unavailable_reason="This reading revision is no longer current.")
            return
    if row and not withdrawn and question["report_id"]:
        try:
            published = date.fromisoformat(question["report_id"])
        except ValueError:
            published = None
        asked = conversation._utc(row.get("asked_at"))
        instant = conversation._utc(published_at)
        if asked and (asked > instant if instant else published and asked.astimezone(timezone.utc).date() > published):
            previous = next((r for r in reversed(history)
                             if (when := conversation._utc(r["at"])) and when < asked), None)
            question.update(state="answered" if previous else "closed", receipt=previous,
                            unavailable_reason="The current question was first asked after this report.")
            return
        if row.get("kind") == "ask":
            # Subject ID establishes the relationship. The publication can
            # disprove that its old wording/options still describe this act.
            if published_row is None:
                changed = bool(question["prompt"] and question["prompt"].strip() != row.get("text"))
            else:
                fields = ("id", "text", "kind", "options", "plan", "register", "statements", "cases")
                changed = any(published_row.get(k) != row.get(k) for k in fields)
            if changed:
                question.update(state="closed", receipt=None,
                                unavailable_reason="The indexed question differs from this publication.")
                return
    if items is None:
        return

    if row is None or withdrawn:
        successor = next((i for i in items if i.get("subject") == subject
                          and i.get("kind") == "decided.withdrawn"), None)
        if successor:
            question["successor_id"] = successor["id"]
        return
    kind = "decided.reading" if row.get("kind") == "reading" else attention.classify(row)[0]
    item_id = attention.item_id(kind, subject)
    current = [i for i in items if i.get("subject") == subject]
    item = next((i for i in current if i["id"] == item_id), None)
    if current and item is None:
        question.update(successor_id=current[0]["id"],
                        unavailable_reason="This question has moved to another Inbox item.")
        return
    if item is None and (question["state"] != "answered" or row.get("kind") != "ask"):
        question["unavailable_reason"] = "No current Inbox item offers this question."
        return
    # The answer verb accepts an answered indexed ask even after it leaves
    # the attention list. Use exactly its original options in that case.
    options = item.get("options", []) if item else row.get("options", [])
    offered = [dict(id=o["id"], label=o["label"], effect=o.get("effect", "other"),
                    note_required=o.get("note") == "required", disabled=o.get("disabled", False),
                    confirm=bool(o.get("confirm") or o.get("effect") in ("approve", "register")))
               for o in options if o.get("via", "answer") == "answer"]
    question.update(item_id=item_id, kind=kind, options=offered,
                    can_change=question["state"] == "answered",
                    question_version=digest([row, str(conversation._answer_floor(row, sources.floor)),
                                             item_id, offered, question["state"],
                                             (question["receipt"] or {}).get("answer_ref")]))


def project_questions(home: Path | str, report_id: str | None,
                      questions: Sequence[Mapping[str, Any]], *,
                      items: Sequence[dict] | None = None, bindings: bool = True,
                      published: Sequence[Mapping[str, Any]] | None = None, published_at: str | None = None) -> list[dict]:
    """Project {subject_id, prompt} rows; preserve unbound historical wording.

    Pass a collected attention batch to reuse it, or bindings=False for
    archival counts. A failed source cannot advertise an actionable binding.
    """
    home = Path(home)
    result = [_projection(q.get("subject_id"), str(q.get("prompt") or ""), report_id)
              for q in questions]
    recognized = []
    for q in result:
        if isinstance(q["subject_id"], str) and QUESTION_ID_RE.fullmatch(q["subject_id"]):
            recognized.append(q)
        else:
            q["unavailable_reason"] = "This report question has no recorded subject ID."
    if not recognized:
        return result
    try:
        sources = _Sources(home)
        if bindings and items is None:
            items = attention.collect(home, all_items=True)
    except Exception as exc:  # reader boundary: an unavailable batch supplies no controls
        for q in recognized:
            q.update(_projection(q["subject_id"], q["prompt"], report_id))
            q["unavailable_reason"] = f"Question records could not be read ({type(exc).__name__})."
        return result
    snapshots = {r.get("id"): r for r in published or []}
    for q in recognized:
        try:
            _question(sources, q, items if bindings else None, snapshots.get(q["subject_id"]), published_at)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, user_model.UserModelError) as exc:
            q.update(_projection(q["subject_id"], q["prompt"], report_id))
            q["unavailable_reason"] = f"This question's records could not be read ({type(exc).__name__})."
    return result


def recorded_receipt(home: Path, subject: str, answer_ref: str | None, index: dict) -> dict | None:
    """Read back the actual committed statement or choice, including its position."""
    if not answer_ref:
        return None
    try:
        history = _Sources(home).history(subject, index)
        return next((r for r in history if r["answer_ref"] == answer_ref), None)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, conversation.ConversationError):
        return None


def receipt_by_ref(home: Path, ref: str | None, revision: int) -> dict:
    """Reconstruct a completed submission even after withdrawal, amendment, or index rotation."""
    if not ref:
        raise ValueError("receipt missing its answer reference")
    if ref.startswith("chc-"):
        row = next((r for r in journal(conversation.choices_path(home)) if r["id"] == ref), None)
        if row:
            linked = None
            if row.get("statement"):
                linked = next((s for s in statements.list_statements(home)
                               if s["id"] == row["statement"]), None)
            return dict(_receipt(row, choice=True, linked=linked), revision=revision)
    else:
        row = next((s for s in statements.list_statements(home) if s["id"] == ref), None)
        if row:
            return dict(_receipt(row, choice=False), revision=revision)
    raise ValueError("receipt refers to a missing answer")
