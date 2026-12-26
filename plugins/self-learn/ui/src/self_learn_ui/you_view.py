"""you_view.py -- the "You" page's view of the ``user-model`` read.

The read is untrusted and may be older or newer than this page: every
field may be missing or of another shape. Each builder here takes what it
can use and drops the rest, so the page degrades and never fails. Text
stays text: the templates escape it (autoescape is on for the whole app).

Ids that end up in a URL or on a command line (``um-…`` beliefs,
``case-…`` decisions) are kept only when they match their pattern; a
belief whose id does not is still shown, without its actions.
"""

from __future__ import annotations

import re
from typing import Any

from .rendering import calendar_words

__all__ = ["ARGUED_ID", "BELIEF_ID", "DISC_ID", "FINDING_ID", "build", "find", "foresight_sentence", "plural"]

BELIEF_ID = re.compile(r"um-[0-9a-z]{4,32}")
CASE_ID = re.compile(r"case-[0-9a-f]{8}")
MOMENT_ID = re.compile(r"mo-[0-9a-z]{4,32}")
DISC_ID = re.compile(r"disc-[0-9a-f]{8}")
ARGUED_ID = re.compile(r"chal-[0-9a-f]{8}")
FINDING_ID = re.compile(r"find-[0-9a-f]{8}")
#: What a conversation's ``about.kind`` may be (``discuss start --about``).
TALK_KINDS = ("entry", "portrait", "unsure", "guess", "finding", "all")
#: How a conversation stands, in the list on the page.
TALK_STATES = {"draft": "Changes not applied yet", "applied": "Applied", "talk": "Talked it over"}
STANDINGS = ("yours", "confirmed", "unreviewed")
VERDICTS = ("same", "partly", "different")
#: The mood said in words; "plain" says nothing.
MOOD_WORDS = {
    "warm": "You were warm about it.",
    "joking": "You were joking.",
    "tired": "You sounded tired.",
    "frustrated": "You sounded frustrated.",
    "unsure": "You weren't sure.",
}


def _text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _count(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _id(value: object, pattern: re.Pattern[str]) -> str | None:
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


def _day(value: object) -> str | None:
    words = calendar_words(value) if isinstance(value, str) else ""
    return words or None


def moment(raw: dict) -> dict | None:
    quote, picked = _text(raw.get("quote")), _text(raw.get("picked"))
    situation, shows = _text(raw.get("situation")), _text(raw.get("shows"))
    if not (quote or picked or situation or shows):
        return None
    mood = raw.get("mood")
    return {
        "id": _id(raw.get("id"), MOMENT_ID),
        "at": raw.get("at") if isinstance(raw.get("at"), str) else None,
        "when": _day(raw.get("at")),
        "project": _text(raw.get("project")),
        "quote": quote, "picked": picked, "situation": situation,
        # What it took from the moment: said only when there is nothing
        # of the person's own to show.
        "shows": shows if not (quote or picked) else None,
        "mood": MOOD_WORDS.get(mood) if isinstance(mood, str) else None,
    }


def _moments(value: object) -> list[dict]:
    return [m for m in (moment(r) for r in _list(value)) if m is not None]


def _refs(value: object) -> list[dict]:
    refs = []
    for raw in _list(value):
        title = _text(raw.get("title"))
        if title:
            refs.append({"id": _id(raw.get("id"), BELIEF_ID), "title": title})
    return refs


def belief(raw: dict) -> dict | None:
    title = _text(raw.get("title"))
    if title is None:
        return None
    used_raw = _dict(raw.get("used"))
    recent = []
    for use in _list(used_raw.get("recent")):
        case = _id(use.get("case"), CASE_ID)
        if case:
            recent.append({"case": case, "when": _day(use.get("date")) or case})
    standing = raw.get("standing")
    more = _count(raw.get("more_moments")) or 0
    return {
        "id": _id(raw.get("id"), BELIEF_ID),
        "title": title,
        "because": _text(raw.get("because")),
        "limits": _text(raw.get("limits")),
        "yields_to": _refs(raw.get("yields_to")),
        "strength": _text(raw.get("strength")),
        "standing": standing if standing in STANDINGS else "unreviewed",
        "moments": _moments(raw.get("moments")),
        "more_moments": more,
        "against": _moments(raw.get("against")),
        "used_count": _count(used_raw.get("count")) or len(recent),
        "used_recent": recent,
        "held_since": _day(raw.get("held_since")),
        "lapsed_at": _day(raw.get("lapsed_at")),
        "dropped_because": _text(raw.get("dropped_because")),
        "joined": raw.get("joined") is True,
        "went_into": next(iter(_refs([raw.get("went_into") or {}])), None),
    }


def _beliefs(value: object) -> list[dict]:
    return [b for b in (belief(r) for r in _list(value)) if b is not None]


def foresight_sentence(total: int, same: int, partly: int, different: int) -> str:
    """"Before learning from your last 30 decisions, it guessed 22 of them right." """
    head = ("Before learning from your last "
            + ("decision" if total == 1 else plural(total, "decision")) + ", it guessed ")
    if total == 1:
        return head + {"same": "it right.", "partly": "it partly right.",
                       "different": "it wrong."}[
            "same" if same else "partly" if partly else "different"]
    parts = [f"{same:,} of them right"]
    if partly:
        parts.append(f"{partly:,} partly")
    if different:
        parts.append(f"got {different:,} wrong")
    if len(parts) == 1:
        return head + parts[0] + "."
    return head + ", ".join(parts[:-1]) + (", and " if len(parts) > 2 else " and ") + parts[-1] + "."


def _foresight(raw: object) -> dict | None:
    if not isinstance(raw, dict):
        return None
    counts = {k: _count(raw.get(k)) for k in ("total", *VERDICTS)}
    total = counts["total"]
    if not total:
        return None
    same, partly, different = (counts[k] or 0 for k in VERDICTS)
    guesses = []
    for row in _list(raw.get("recent")):
        verdict = row.get("verdict")
        if verdict not in VERDICTS:
            continue
        guesses.append({
            "verdict": verdict, "when": _day(row.get("at")), "moment": _id(row.get("moment"), MOMENT_ID),
            "situation": _text(row.get("situation")), "guessed": _text(row.get("guessed")),
            "did": _text(row.get("did")), "why": _text(row.get("why")),
        })
    # Misses first, then the partly right, then the right ones.
    guesses.sort(key=lambda g: VERDICTS[::-1].index(g["verdict"]))
    return {"sentence": foresight_sentence(total, same, partly, different),
            "guesses": guesses, "missed": different}


def _reading_line(raw: object) -> str | None:
    if not isinstance(raw, dict):
        return None
    conversations = _count(raw.get("conversations"))
    through = _day(raw.get("through"))
    if not conversations:
        return f"Read through {through}." if through else None
    line = f"From {plural(conversations, 'conversation')} you have had with coding agents"
    return line + (f", read through {through}." if through else ".")


def build(data: object) -> dict[str, Any]:
    """The page's whole view. ``state`` is ``ok`` or ``empty``."""
    data = _dict(data)
    portrait_raw = _dict(data.get("portrait"))
    raw_paragraphs = portrait_raw.get("paragraphs")
    paragraphs = [p for p in map(_text, raw_paragraphs if isinstance(raw_paragraphs, list) else [])
                  if p]
    reading = _dict(data.get("reading"))
    groups = []
    for raw in _list(data.get("groups")):
        items = _beliefs(raw.get("items"))
        if items:
            groups.append({"label": _text(raw.get("label")) or _text(raw.get("about")) or "Other things",
                           "items": items})
    unsure = []
    for raw in _list(data.get("unsure")):
        text = _text(raw.get("text"))
        if text:
            unsure.append({"text": text, "beliefs": _refs(raw.get("beliefs")),
                           "moments": _moments(raw.get("moments"))})
    talk = []
    for raw in _list(data.get("talk")):
        question, answer = _text(raw.get("question")), _text(raw.get("answer"))
        if question or answer:
            talk.append({"at": raw.get("at") if isinstance(raw.get("at"), str) else "",
                         "when": _day(raw.get("at")), "question": question, "answer": answer,
                         "about": _id(raw.get("about"), BELIEF_ID)})
    talk.sort(key=lambda t: t["at"], reverse=True)
    view = {
        "portrait": paragraphs,
        "reading_line": _reading_line(reading),
        "problem": _text(reading.get("problem")),
        "principles": _beliefs(data.get("principles")),
        "groups": groups,
        "yours": _beliefs(data.get("yours")),
        "dropped": _beliefs(data.get("dropped")),
        "unsure": unsure,
        "foresight": _foresight(data.get("foresight")),
        "talk": talk,
        "argued": [a for a in map(_argued, _list(data.get("argued"))) if a],
    }
    held = view["principles"] or view["groups"] or view["yours"] or paragraphs
    view["state"] = "ok" if data.get("state") != "empty" or held else "empty"
    view["titles"] = {b["id"]: b["title"] for b in _all(view) if b["id"]}
    _talks(view, data.get("discussions"))
    return view


def _argued(raw: dict) -> dict | None:
    """Something they had settled that a case has since changed (S-255)."""
    was, case = _text(raw.get("was")), _id(raw.get("id"), ARGUED_ID)
    if was is None or case is None:
        return None
    return {"id": case, "was": was, "now": _text(raw.get("now")), "limits": _text(raw.get("limits")),
            "not_them": raw.get("kind") == "not them", "since": _day(raw.get("since")), "why": _text(raw.get("why")),
            "argument": _text(raw.get("argument")), "for_keeping": _text(raw.get("for_keeping")),
            "new": _id(raw.get("new"), BELIEF_ID), "moments": _moments(raw.get("moments"))}


def talk(raw: dict) -> dict | None:
    """One conversation in the read's ``discussions`` list, or None."""
    disc, about = _id(raw.get("id"), DISC_ID), _dict(raw.get("about"))
    kind, state = about.get("kind"), raw.get("state")
    if disc is None or kind not in TALK_KINDS:
        return None
    ref = about.get("ref")
    return {"id": disc, "kind": kind, "ref": str(ref) if isinstance(ref, (str, int)) else None,
            "text": _text(about.get("text")) or "", "at": raw.get("at") if isinstance(raw.get("at"), str) else "",
            "when": _day(raw.get("at")), "state": state if state in TALK_STATES else "talk",
            "state_words": TALK_STATES.get(str(state)) or TALK_STATES["talk"]}


def _talks(view: dict, raw: object) -> None:
    """The recent conversations, unfinished drafts first; and on each part
    of the page, whether a conversation about it is still open (``talking``),
    so its button can say it picks that one up."""
    talks = [t for t in (talk(r) for r in _list(raw)) if t is not None]
    talks.sort(key=lambda t: t["at"], reverse=True)
    talks.sort(key=lambda t: t["state"] != "draft")
    view["talks"] = talks
    open_ = {(t["kind"], t["ref"]) for t in talks if t["state"] != "applied"}
    for b in _all(view):
        b["talking"] = ("entry", b["id"]) in open_
    view["all_talking"] = ("all", None) in open_
    view["portrait_talking"] = [("portrait", str(n)) in open_ for n in range(len(view["portrait"]))]
    for n, u in enumerate(view["unsure"]):
        u["talking"] = ("unsure", str(n)) in open_
    for g in (view["foresight"] or {}).get("guesses", []):
        g["talking"] = bool(g["moment"]) and ("guess", g["moment"]) in open_


def _all(view: dict) -> list[dict]:
    return [*view["principles"], *(b for g in view["groups"] for b in g["items"]),
            *view["yours"], *view["dropped"]]


def find(view: dict, belief_id: str | None) -> tuple[str | None, dict | None]:
    """Where *belief_id* sits now: ``("principle"|"group"|"yours"|"dropped", belief)``."""
    if not belief_id:
        return None, None
    for kind, items in (("principle", view["principles"]),
                        ("group", [b for g in view["groups"] for b in g["items"]]),
                        ("yours", view["yours"]), ("dropped", view["dropped"])):
        for item in items:
            if item["id"] == belief_id:
                return kind, item
    return None, None
