"""you_talk_view.py -- one conversation about the model (``/you/talk/<id>``),
shaped for the page from the ``user-discussion`` read (S-254, 02 §3a.15)
and from what the ask runner knows of the turns still running.

The read is untrusted, as on the "You" page itself (:mod:`you_view`):
every field may be missing or of another shape, and is dropped rather
than trusted. Text stays text; the templates escape it.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from typing import Any

from . import you_links
from .you_view import _day, _dict, _list, _text, in_words, part_key

__all__ = ["ABOUT", "build", "card", "marked", "moves", "outcomes"]

#: What the conversation is about, said to the person.
ABOUT = {
    "entry": "About this",
    "portrait": "About this paragraph self-learn wrote about you",
    "unsure": "About this open question",
    "guess": "About this prediction",
    "finding": "About this finding",
    "all": "About everything on your page",
}
NUMBERS = {2: "two", 3: "three", 4: "four", 5: "five"}
EFFECTS = {"too far": "Goes too far", "changes": "Would change", "same": "Stays the same"}


def _short(text: str, most: int = 80) -> str:
    return text if len(text) <= most else text[:most].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def _ordinal(n: int) -> str:
    tail = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{tail}"


def _side(raw: object) -> dict | None:
    raw = _dict(raw)
    title = _text(raw.get("title"))
    if title is None:
        return None
    return {"id": raw.get("id") if isinstance(raw.get("id"), str) else None, "title": title,
            "because": _text(raw.get("because")), "limits": _text(raw.get("limits")),
            "principle": raw.get("principle") is True}


def moves(before: list[dict], after: list[dict]) -> list[dict]:
    """What an order change moves: the lines whose place among the others
    changed (those outside the longest run kept in the same order), and the
    new ones, each with its place before and after (1-based)."""
    old = [b["title"] for b in before]
    new = [a["title"] for a in after]
    common = [t for t in new if t in old]
    keep = [t for t in old if t in common]
    # The longest common subsequence of the two orders stays put.
    table = [[0] * (len(common) + 1) for _ in range(len(keep) + 1)]
    for i in range(len(keep) - 1, -1, -1):
        for j in range(len(common) - 1, -1, -1):
            table[i][j] = (table[i + 1][j + 1] + 1 if keep[i] == common[j]
                           else max(table[i + 1][j], table[i][j + 1]))
    stays, i, j = set(), 0, 0
    while i < len(keep) and j < len(common):
        if keep[i] == common[j]:
            stays.add(keep[i])
            i, j = i + 1, j + 1
        elif table[i + 1][j] >= table[i][j + 1]:
            i += 1
        else:
            j += 1
    out = []
    for at, title in enumerate(new, 1):
        if title not in old:
            out.append({"title": title, "to": at, "from": None, "words": f"New, in {_ordinal(at)} place"})
        elif title not in stays:
            was = old.index(title) + 1
            way = "up" if at < was else "down"
            out.append({"title": title, "to": at, "from": was,
                        "words": f"Moves {way} from {_ordinal(was)} to {_ordinal(at)}"})
    return out


def marked(old: str | None, new: str | None) -> tuple[list[tuple[str, bool]], list[tuple[str, bool]]]:
    """*old* and *new* as runs of words, each run marked when it is not in
    the other: what a rewording takes out, and what it puts in."""
    a, b = re.findall(r"\S+\s*", old or ""), re.findall(r"\S+\s*", new or "")
    out: list[tuple[str, bool]] = []
    into: list[tuple[str, bool]] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if a[i1:i2]:
            out.append(("".join(a[i1:i2]), tag != "equal"))
        if b[j1:j2]:
            into.append(("".join(b[j1:j2]), tag != "equal"))
    return out, into


def card(raw: dict) -> dict | None:
    kind = raw.get("kind")
    before = [s for s in map(_side, _list(raw.get("before"))) if s]
    after = [s for s in map(_side, _list(raw.get("after"))) if s]
    if kind not in ("reword", "split", "merge", "new", "drop", "order", "portrait", "settle") or not (before or after):
        return None
    label = {
        "reword": "Reworded", "new": "Something new", "drop": "Let go", "settle": "A question settled",
        "split": f"Split into {NUMBERS.get(len(after), str(len(after)))}",
        "merge": f"{NUMBERS.get(len(before), str(len(before))).capitalize()} become one",
        "order": "A new order for how you decide",
        "portrait": ("A paragraph rewritten" if before and after else
                     "A paragraph added" if after else "A paragraph taken out"),
    }[kind]
    shaped: dict[str, Any] = {"kind": kind, "label": label, "before": before, "after": after,
                              "why": _text(raw.get("why"))}
    if kind in ("reword", "portrait") and len(before) == len(after) == 1:
        # A rewording shows which words go and which come.
        for key in ("title", "limits"):
            was, now = marked(before[0][key], after[0][key])
            before[0] = {**before[0], f"{key}_marked": was if before[0][key] else None}
            after[0] = {**after[0], f"{key}_marked": now if after[0][key] else None}
    if kind == "order":
        shaped["moves"] = moves(before, after)
        if not shaped["moves"]:
            return None
    # Which change this is (the same lines touched), and how it reads now:
    # the page marks what is new or different since the draft before.
    ident = [kind, *[b.get("id") or b["title"] for b in before]] if kind not in ("new", "order") else [
        kind, *[a["title"] for a in after]] if kind == "new" else [kind]
    shaped["key"] = hashlib.sha1(json.dumps(ident).encode()).hexdigest()[:12]
    shaped["sig"] = hashlib.sha1(json.dumps([before, after, shaped["why"]], sort_keys=True)
                                 .encode()).hexdigest()[:12]
    shaped["name"] = f"{label}: {_short((before or after)[0]['title'])}" if kind != "order" else label
    return shaped


def outcomes(raw: object) -> dict | None:
    raw = _dict(raw)
    examples = []
    for x in _list(raw.get("examples")):
        situation, now, then = (_text(x.get(k)) for k in ("situation", "now", "then"))
        if not (situation and now and then):
            continue
        effect = _text(x.get("effect")) or "changes"
        effect = effect if effect in EFFECTS else "changes"
        real = isinstance(x.get("source"), str) and x.get("source")
        examples.append({"situation": situation, "now": now, "then": then, "effect": effect,
                         "effect_words": EFFECTS[effect], "when": _day(x.get("date")) if real else None,
                         "made_up": not real})
    examples.sort(key=lambda x: list(EFFECTS).index(x["effect"]))
    if not examples:
        return None
    return {"examples": examples, "note": _text(raw.get("note")),
            "too_far": sum(x["effect"] == "too far" for x in examples)}


def _paras(text: str) -> list[str]:
    return [p.strip() for p in text.split("\n\n") if p.strip()]


def build(data: object, say: dict | None, predicting: dict | None) -> dict[str, Any]:
    """The page's view of one conversation. *say* and *predicting* are the
    ask runner's views of this conversation's reply and prediction turns
    (``summary_view``), or None."""
    data = _dict(data)
    about = _dict(data.get("about"))
    kind = _text(about.get("kind")) or "all"
    kind = kind if kind in ABOUT else "all"
    ref = about.get("ref") if isinstance(about.get("ref"), str) else None
    said = []
    for row in _list(data.get("said")):
        who, text = row.get("who"), _text(row.get("text"))
        if who in ("you", "agent") and text:
            said.append({"who": who, "text": text, "paras": _paras(text), "problem": _text(row.get("problem")),
                         "when": _day(row.get("at"))})
        elif who in ("applied", "undone"):
            label = "You applied the draft" if who == "applied" else "You undid it"
            if who == "undone" and text and text != "Undone":
                label = text
            said.append({"who": who, "text": label, "when": _day(row.get("at"))})
    last_you = said[-1]["text"] if said and said[-1]["who"] == "you" else None

    # The reply: being written, or owed (their words are in, no answer came).
    turn: dict[str, Any] | None = None
    if say and say.get("running"):
        message = str(say.get("message") or "")
        turn = {"running": True, "seconds": say.get("seconds") or 0, "text": say.get("text") or "",
                "drafting": bool(say.get("drafting")),
                "message": message if message and message.strip() != (last_you or "").strip() else None}
    elif last_you is not None:
        result = _dict((say or {}).get("result"))
        mine = say is not None and str(say.get("message") or "").strip() == last_you.strip()
        error = (result.get("message") if mine and result.get("ev") == "error" else None)
        lines = [ln.strip() for ln in str(error or "").splitlines() if ln.strip()]
        turn = {"owed": True, "error": lines[-1][:600] if lines else None,
                "stopped": mine and result.get("code") == "interrupted"}

    raw_draft = data.get("draft")
    draft = None
    if isinstance(raw_draft, dict) and isinstance(raw_draft.get("n"), int):
        cards = [c for c in (card(r) for r in _list(raw_draft.get("cards"))) if c]
        if cards:
            draft = {"n": raw_draft["n"], "summary": _text(raw_draft.get("summary")), "cards": cards,
                     "fits": raw_draft.get("fits") is not False}

    # What the draft would do: ready, being worked out, failed, stopped to
    # make room for a reply ("aside"), or not asked for yet as far as anyone
    # knows ("pending": the page asks when it has not done so before).
    predicted: dict[str, Any] = {"state": "none"}
    if draft:
        n = str(draft["n"])
        found = outcomes(data.get("outcomes"))
        running = bool(predicting and predicting.get("running"))
        result = _dict((predicting or {}).get("result"))
        mine = predicting is not None and str(predicting.get("message")) == n
        if found:
            predicted = {"state": "ready", **found}
        elif running and mine:
            predicted = {"state": "running", "seconds": (predicting or {}).get("seconds") or 0}
        elif mine and result.get("code") == "interrupted":
            predicted = {"state": "aside"}
        elif mine and result.get("ev") == "error":
            lines = [ln.strip() for ln in str(result.get("message") or "").splitlines() if ln.strip()]
            predicted = {"state": "failed", "error": lines[-1][:600] if lines else None}
        else:
            predicted = {"state": "pending"}
        predicted["n"] = draft["n"]
    return {
        "id": data.get("id"),
        "about": {"kind": kind, "ref": ref, "text": in_words(_text(about.get("text")) or "", {}), "label": ABOUT[kind],
                  "link": you_links.about(kind, ref, part_key(about.get("text"), about.get("id"))),
                  "home": you_links.finding(ref) if kind == "finding" and ref else you_links.MODEL, "when": _day(data.get("started"))},
        "said": said, "turn": turn, "draft": draft, "outcomes": predicted,
        "can_undo": data.get("can_undo") is True,
        "in_use": [a for c in map(card, _list(data.get("applied"))) if c and c["kind"] != "order" for a in c["after"]],
    }
