"""you_view.py -- the ``user-model`` read, shaped for the pages of the You
section (:mod:`you_model_view` lays it out page by page).

The read is untrusted and may be older or newer than this page: every
field may be missing or of another shape. Each builder here takes what it
can use and drops the rest, so a page degrades and never fails. Text
stays text: the templates escape it (autoescape is on for the whole app).

Ids that end up in a URL or on a command line (``um-…`` beliefs,
``case-…`` decisions) are kept only when they match their pattern; a
belief whose id does not is still shown, without its actions.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from .rendering import calendar_prose, calendar_words

__all__ = ["ARGUED_ID", "BELIEF_ID", "CASE_ID", "DISC_ID", "FINDING_ID", "MOMENT_ID", "PART_KEY", "build", "find", "in_words",
           "original", "part_key", "place", "plural", "reads"]

BELIEF_ID = re.compile(r"um-[0-9a-z]{4,32}")
CASE_ID = re.compile(r"case-[0-9a-f]{8}")
MOMENT_ID = re.compile(r"mo-[0-9a-z]{4,32}")
DISC_ID = re.compile(r"disc-[0-9a-f]{8}")
QUESTION_ID = re.compile(r"ask-[0-9a-z]{4,32}")
#: How a question or a paragraph is named to the server: by its id, or by its text
#: when it has none. Never by its place, which another one can take.
PART_KEY = re.compile(r"ask-[0-9a-z]{4,32}|text-[0-9a-f]{12}")
ARGUED_ID = re.compile(r"chal-[0-9a-f]{8}")
FINDING_ID = re.compile(r"find-[0-9a-f]{8}")
SUBJECT = re.compile(r"[a-z][a-z0-9-]{0,40}")
#: What a conversation's ``about.kind`` may be (``discuss start --about``).
TALK_KINDS = ("entry", "portrait", "unsure", "guess", "finding", "all")
#: How a conversation stands, in the list on the page.
TALK_STATES = {"draft": "Changes not applied yet", "applied": "Applied", "talk": "Talked it over"}
STANDINGS = ("yours", "confirmed", "unreviewed")
VERDICTS = ("same", "partly", "different")
#: What became of a decision, as the read says it.
RESULTS = ("stood", "reversed", "not known")
#: How a conclusion goes with a perspective.
HOWS = ("supports", "limits", "stretches")
#: The mood said in words; "plain" says nothing.
MOOD_WORDS = {
    "warm": "You were warm about it.",
    "joking": "You were joking.",
    "tired": "You sounded tired.",
    "frustrated": "You sounded frustrated.",
    "unsure": "You weren't sure.",
}


#: An id inside a sentence, with the noun or the brackets it stands with, and what a
#: person reads in its place when self-learn has no title for it.
_ID = r"(?:um|case|mo|lrn|ask|disc|chal|find|stmt|grant)-[0-9a-f]{4,16}(?:@r\d+)?"
_IDS = re.compile(rf"\s*\((?:{_ID}(?:, and |, | and |; )?)+\)"
                  rf"|(?P<noun>\b(?:case|decision|lesson|moment|conclusion|perspective|entry|question|conversation|finding|statement) )?\b(?P<id>{_ID})\b", re.I)
_NOUNS = {"um": "another conclusion", "case": "a decision", "mo": "a moment", "lrn": "a lesson", "ask": "an open question", "disc": "a conversation",
          "chal": "a change", "find": "a finding", "stmt": "something you said", "grant": "a permission you gave"}
#: What the person said is shown as they said it.
_THEIRS = ("quote", "picked", "question")
#: Where :func:`in_words` keeps a row as it came.
_ORIGINAL = " original"


def in_words(value: Any, titles: dict[str, str]) -> Any:
    """*value* (a read, or a text of one) with the ids inside its sentences said in
    words. A text that is nothing but an id is one, and stays; so does what the
    person wrote themselves. A row keeps its original (:func:`original`)."""
    if isinstance(value, dict):
        theirs = (*_THEIRS, "title", "was") if value.get("standing") == "yours" else _THEIRS
        return {**{k: v if k in theirs and isinstance(v, str) else in_words(v, titles) for k, v in value.items()}, _ORIGINAL: value}
    if isinstance(value, list):
        return [in_words(v, titles) for v in value]
    if not isinstance(value, str) or "-" not in value or re.fullmatch(_ID, value.strip()):
        return value

    def said(m: re.Match[str]) -> str:
        if not (found := m["id"]):
            return ""
        if title := titles.get(found.partition("@")[0]):
            return f"{m['noun'] or ''}“{title.rstrip('.')}”"
        return m["noun"].rstrip() if m["noun"] else _NOUNS[found.partition("-")[0].lower()]

    return _IDS.sub(said, value)


def original(row: dict) -> dict:
    """A row of the read as it came, for what is edited, sent or compared."""
    return _dict(row.get(_ORIGINAL)) or row


def reads(text: object) -> str:
    """A mark of how a text reads, to tell whether it still does."""
    return hashlib.sha256(" ".join(str(text).split()).encode()).hexdigest()[:12]


def part_key(text: object, part_id: object = None) -> str:
    """The name of a question or a paragraph (:data:`PART_KEY`)."""
    return _id(part_id, QUESTION_ID) or f"text-{reads(text)}"


def place(view: dict, about: str, key: str, mark: str | None) -> tuple[str | None, bool]:
    """Where the paragraph or question named *key* stands in self-learn's own list
    now, and whether that is sure. No place when it is gone, or no longer reads as
    *mark* says it did; none that is sure when it could be another one."""
    parts = view["portrait" if about == "portrait" else "unsure"]
    found = next((p for p in parts if p["key"] == key and p["reads"] == mark), None)
    if found is None or not found["sure"]:
        return None, found is None
    return str(found["place"]), True


def _placed(rows: list[tuple[int, str, dict]], damaged: int | None) -> list[dict]:
    """The parts named by a place in self-learn's list, *rows* of (place, key, part).
    ``sure`` is off for two of one key, which nothing tells apart, and for all that
    follows a *damaged* row, which the command may count or leave out. ``name`` tells
    also those of one key apart, but only here, to be read."""
    parts: list[dict] = []
    for n, key, part in rows:
        same = sum(p["key"] == key for p in parts)
        parts.append({**part, "place": n, "key": key, "name": f"{key}.{same + 1}" if same else key})
    for p in parts:
        p["sure"] = sum(q["key"] == p["key"] for q in parts) == 1 and (damaged is None or p["place"] < damaged)
    return parts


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
        "conversation": _text(raw.get("conversation")),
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


def _side(raw: object, older: object, more: object, which: str) -> dict:
    """One side of a conclusion: how many moments, what the person did in them
    in the conclusion's own words, and the moments. A read without the sides
    (*older*, with *more* left out) has no words of its own for them: then it is
    said when they were."""
    if isinstance(raw, dict):
        moments, left = _moments(raw.get("moments")), 0
    else:
        raw, moments, left = {}, _moments(older), _count(more) or 0
    n = len(moments) + left
    phrase = _text(raw.get("phrase"))
    words = f"{'time' if n == 1 else 'times'} you {phrase}" if phrase else None
    talks = {m["conversation"] for m in moments if m["conversation"]}
    return {"n": n, "words": words, "line": _dated(n, moments, which), "moments": moments, "talks": talks}


def _dated(n: int, moments: list[dict], which: str) -> str:
    """How many moments a side has and from when, in a sentence."""
    goes = ("fits this" if n == 1 else "fit this") if which == "for" else ("goes against it" if n == 1 else "go against it")
    line, days = f"{plural(n, 'moment')} {goes}", sorted((m["at"], m["when"]) for m in moments if m["at"] and m["when"])
    if len(moments) < n:
        line += f". {len(moments) or 'None'} of them can be shown"
    if not days:
        return line + "."
    first, last = days[0][1], days[-1][1]
    return line + (f", on {first}." if first == last else f", from {first} to {last}.")


def _decision(raw: dict) -> dict | None:
    """One decision an agent took by a conclusion, and what became of it."""
    case = _id(raw.get("case"), CASE_ID)
    if case is None:
        return None
    result, actor = raw.get("result"), _text(raw.get("actor"))
    decided, about = _text(raw.get("decided")), _text(raw.get("about"))
    who = f"The {actor}" if actor in ("steward", "overseer") else "Self-learn"
    result = result if result in RESULTS else "not known"
    return {"case": case, "at": raw.get("date") if isinstance(raw.get("date"), str) else None, "when": _day(raw.get("date")),
            "result": result,
            "text": f"{who} {decided.rstrip('.')}." if decided else f"{who} decided about “{about}”." if about
            else f"{who} took a decision about a lesson.",
            "fate": _text(_dict(raw.get("answer")).get("text")) or (
                "What came of it is not known." if result == "not known" else "It stood." if result == "stood" else "It was reversed."),
            "came_of": _text(_dict(raw.get("came_of")).get("text"))}


def _headed(topic: str | None) -> str | None:
    """A topic as it stands at the head of a row."""
    return topic[:1].upper() + topic[1:] if topic else None


def _went_by(raw: object) -> list[dict]:
    """The predictions a conclusion is linked to, newest first."""
    raw = _dict(raw)
    rows = [{"moment": _id(r.get("moment"), MOMENT_ID), "at": r.get("at") if isinstance(r.get("at"), str) else "", "when": _day(r.get("at")),
             "topic": _headed(_text(r.get("topic")) or _text(r.get("situation"))) or "A choice you made", "verdict": r.get("verdict"),
             "blind": None, "link": None, "key": None}
            for key in ("right", "missed") for r in _list(raw.get(key)) if r.get("verdict") in VERDICTS]
    return sorted(rows, key=lambda r: r["at"], reverse=True)


def _changes(raw: object) -> list[dict]:
    """What self-learn did to a conclusion because of a prediction or a decision."""
    return [{"when": _day(r.get("at")), "text": text, "topic": _headed(_text(r.get("topic")) or _text(r.get("situation")))}
            for r in _list(raw) if (text := _text(r.get("text")))]


def belief(raw: dict) -> dict | None:
    title = _text(raw.get("title"))
    if title is None:
        return None
    used_raw = _dict(raw.get("used"))
    rows = used_raw.get("decisions") if isinstance(used_raw.get("decisions"), list) else used_raw.get("recent")
    decisions = [d for d in map(_decision, _list(rows)) if d]
    standing = raw.get("standing")
    # The read says "Became: …" of one that was put in other words.
    why = _text(raw.get("dropped_because")) or ""
    reworded = _text(why.removeprefix("Became:")) if why.startswith("Became:") else None
    return {
        "id": _id(raw.get("id"), BELIEF_ID),
        "title": title,
        "written": _text(original(raw).get("title")) or title,  # for the box, and for what is posted
        "because": calendar_prose(_text(raw.get("because")) or "") or None,
        "limits": _text(raw.get("limits")),
        "yields_to": _refs(raw.get("yields_to")),
        "standing": standing if standing in STANDINGS else "unreviewed",
        "for": _side(raw.get("acted_on"), raw.get("moments"), raw.get("more_moments"), "for"),
        "against": _side(raw.get("acted_against"), raw.get("against"), 0, "against"),
        "out_of_date": (_count(raw.get("against_in_a_row")) or 0) if raw.get("looks_out_of_date") is True else 0,
        "decisions": decisions,
        "used_count": max(_count(used_raw.get("count")) or 0, len(decisions)),
        "predictions": _went_by(raw.get("predictions")),
        "changes": _changes(raw.get("changed_by")),
        "strength": _seen(raw.get("strength")),
        "held": _dict(raw.get("draft_hold")).get("held") is True,
        "held_since": _day(raw.get("held_since")),
        "lapsed_at": _day(raw.get("lapsed_at")),
        "dropped_because": None if reworded else calendar_prose(why) or None,
        "reworded": reworded,
        "joined": raw.get("joined") is True,
        "went_into": next(iter(_refs([raw.get("went_into")])), None),
        "now": next(iter(_refs([raw.get("now")])), None),
    }


def _seen(value: object) -> str | None:
    """How often self-learn saw a conclusion hold, as the read says it."""
    text = _text(value)
    return f"Self-learn has seen this {text[5:]}" if text and text.startswith("Seen ") else text


def _beliefs(value: object) -> list[dict]:
    return [b for b in (belief(r) for r in _list(value)) if b is not None]


def _foresight(raw: object) -> dict | None:
    if not isinstance(raw, dict):
        return None
    guesses = []
    for row in _list(raw.get("all") if isinstance(raw.get("all"), list) else raw.get("recent")):
        verdict = row.get("verdict")
        if verdict not in VERDICTS:
            continue
        came_of = _dict(row.get("outcome"))
        asked = _dict(came_of.get("question"))
        guesses.append({
            "verdict": verdict, "at": row.get("at") if isinstance(row.get("at"), str) else "", "when": _day(row.get("at")),
            "moment": _id(row.get("moment"), MOMENT_ID), "situation": _text(row.get("situation")), "guessed": _text(row.get("guessed")),
            "topic": _headed(_text(row.get("topic")) or _text(row.get("situation"))) or "A choice you made",
            "did": _text(row.get("did")), "why": _text(row.get("why")), "quote": _text(row.get("quote")), "picked": _text(row.get("picked")),
            "from": _refs(row.get("from")), "came_of": _text(came_of.get("text")), "asked": _text(asked.get("text")),
            "blind": row["blind"] if isinstance(row.get("blind"), bool) else None,
            # Said when the prediction was made, or worked out by a later reader.
            "link": "said" if row.get("from_known") is True else "later" if row.get("from_inferred") is True else None,
        })
        # A row that cannot be talked about can still be read.
        g = guesses[-1]
        g["key"] = g["moment"] or "row-" + reads((g["at"], g["topic"], g["situation"], g["guessed"], g["did"]))
    guesses.sort(key=lambda g: g["at"], reverse=True)
    total = max(_count(raw.get("total")) or 0, len(guesses))
    if not total:
        return None
    counts, seen = {k: _count(raw.get(k)) or 0 for k in VERDICTS}, {k: sum(g["verdict"] == k for g in guesses) for k in VERDICTS}
    told, whole = any(counts.values()), len(guesses) == total
    # Both cannot be right: more of a result is here than there is said to be, or all are here and are others.
    clash = told and (any(seen[k] > counts[k] for k in VERDICTS) or (whole and seen != counts))
    if whole or clash or sum(counts.values()) != total:  # what can be seen is counted instead
        counts = seen
    return {"total": total, **counts, "unread": total - sum(counts.values()), "clash": clash, "guesses": guesses}


def _reading_line(raw: object) -> str | None:
    if not isinstance(raw, dict):
        return None
    conversations = _count(raw.get("conversations"))
    through = _day(raw.get("through"))
    if not conversations:
        return f"Self-learn has read your conversations through {through}." if through else None
    return f"So far that is {plural(conversations, 'conversation')}" + (f", read through {through}." if through else ".")


def build(data: object) -> dict[str, Any]:
    """The page's whole view. ``state`` is ``ok`` or ``empty``."""
    raw_data = _dict(data)
    titles = _titles(raw_data)
    data = _dict(in_words(raw_data, titles))
    listed = _paragraphs(raw_data)
    paragraphs = _placed([(n, part_key(own), {"text": text, "reads": reads(own)})
                          for n, (p, own) in enumerate(zip(_paragraphs(data), listed)) if (text := _text(p))], _damaged(listed, str))
    reading = _dict(data.get("reading"))
    groups = []
    for raw in _list(data.get("groups")):
        items = _beliefs(raw.get("items"))
        if items:
            groups.append({"label": _text(raw.get("label")) or _text(raw.get("about")) or "Other things",
                           "about": _id(raw.get("about"), SUBJECT) or f"subject-{len(groups) + 1}", "items": items})
    listed = raw_data["unsure"] if isinstance(raw_data.get("unsure"), list) else []
    unsure = _placed([(n, part_key((own := original(raw))["text"], own.get("id")),
                       {"text": text, "beliefs": _refs(raw.get("beliefs")), "moments": _moments(raw.get("moments")), "reads": reads(own["text"])})
                      for n, raw in enumerate(data["unsure"] if listed else []) if isinstance(raw, dict) and (text := _text(raw.get("text")))],
                     _damaged(listed, dict))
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
        "dropped": _dropped(data),
        "dropped_total": _count(data.get("dropped_total")) or 0,
        "unsure": unsure,
        "foresight": _foresight(data.get("foresight")),
        "talk": talk,
        "argued": [a for a in map(_argued, _list(data.get("argued"))) if a],
    }
    held = view["principles"] or view["groups"] or view["yours"] or paragraphs
    view["state"] = "ok" if data.get("state") != "empty" or held else "empty"
    view["titles"] = {b["id"]: b["title"] for b in _all(view) if b["id"]}
    known = {g["moment"]: g for g in (view["foresight"] or {}).get("guesses", []) if g["moment"]}
    for b in _all(view):
        for p in b["predictions"]:
            if g := known.get(p["moment"]):
                p.update(blind=g["blind"], link=g["link"], key=g["key"])
    _talks(view, raw_data.get("discussions"), titles)
    _ties(view, data)
    return view


def _paragraphs(data: dict) -> list:
    found = _dict(data.get("portrait")).get("paragraphs")
    return found if isinstance(found, list) else []


def _damaged(rows: list, kind: type) -> int | None:
    """Where the first row that is not a *kind* stands in a list of the read."""
    return next((n for n, row in enumerate(rows) if not isinstance(row, kind)), None)


def _titles(data: dict) -> dict[str, str]:
    """Every conclusion's sentence by its id, those that ended included, to be read."""
    rows = [*_list(data.get("principles")), *(b for g in _list(data.get("groups")) for b in _list(g.get("items"))), *_list(data.get("yours")),
            *_list(data.get("dropped")), *({**row, "id": i} for i, row in _dict(data.get("past")).items() if isinstance(row, dict))]
    return {i: in_words(title, {}) for row in rows if (i := _id(row.get("id"), BELIEF_ID)) and (title := _text(row.get("title")))}


def _dropped(data: dict) -> list[dict]:
    """The latest that ended, then the older ones that a decision or a prediction
    once went by, which the read keeps apart (``past``)."""
    latest = _beliefs(data.get("dropped"))
    have = {b["id"] for b in latest}
    return latest + _beliefs([{**row, "id": i} for i, row in _dict(data.get("past")).items()
                              if isinstance(row, dict) and _id(i, BELIEF_ID) and i not in have])


def _ties(view: dict, data: dict) -> None:
    """What goes with each perspective, and all that goes with none: every
    conclusion that stands is in one of the two, whatever the read left out.
    ``perspectives`` is None while self-learn has not sorted them."""
    at = {b["id"]: b for b in _all(view, gone=False) if b["id"]}
    notes: dict[str, list[str]] = {}
    for row in _list(data.get("tie_notices")):
        if text := _text(row.get("text")):
            notes.setdefault(str(row.get("id")), []).append(text)
    for b in _all(view):
        b["notes"], b["under"], b["listed"] = notes.get(b["id"] or "", []), [], []
    view["perspectives"], view["alone"] = None, []
    if not isinstance(data.get("perspectives"), list):
        return
    tied: set[str | None] = set()
    rows = {_id(row.get("id"), BELIEF_ID): row for row in _list(data["perspectives"])}
    view["perspectives"] = []
    for p in view["principles"]:
        row, sides = (rows.get(p["id"]) if p["id"] else None) or {}, {}
        for how in HOWS:
            sides[how] = [{"b": at[i], "sentence": _text(t.get("sentence")), "note": _text(t.get("note"))}
                          for t in _list(row.get(how)) if (i := _id(t.get("id"), BELIEF_ID)) in at and i != p["id"]]
            for t in sides[how]:
                tied.add(t["b"]["id"])
                t["b"]["under"].append({"id": p["id"], "title": p["title"], "how": how, "sentence": t["sentence"], "note": t["note"]})
        view["perspectives"].append({"p": p, **sides})
    for b in at.values():  # the firm ones first; a loose one counts only where there is no other
        b["under"].sort(key=lambda u: HOWS.index(u["how"]))
        b["listed"] = [u["id"] for u in b["under"]]  # it has a row under each of them
        firm = [u for u in b["under"] if u["how"] != "stretches"]
        b["under"] = firm or b["under"][:1]
    why = {_id(row.get("id"), BELIEF_ID): _text(row.get("text")) for row in _list(data.get("unplaced"))}
    view["alone"] = [{"b": b, "sentence": why.get(b["id"]), "note": None}
                     for g in view["groups"] for b in g["items"] if b["id"] not in tied]


def _argued(raw: dict) -> dict | None:
    """Something they had settled that a case has since changed (S-255)."""
    was, case = _text(raw.get("was")), _id(raw.get("id"), ARGUED_ID)
    written = _text(original(raw).get("was"))
    if was is None or case is None:
        return None
    return {"id": case, "was": was, "written": written or was, "now": _text(raw.get("now")), "limits": _text(raw.get("limits")),
            "not_them": raw.get("kind") == "not them", "since": _day(raw.get("since")), "why": _text(raw.get("why")),
            "argument": _text(raw.get("argument")), "for_keeping": _text(raw.get("for_keeping")),
            "new": _id(raw.get("new"), BELIEF_ID), "moments": _moments(raw.get("moments"))}


def talk(raw: dict, titles: dict[str, str]) -> dict | None:
    """One conversation in the read's ``discussions`` list, or None. What it is about
    is compared as it was written, and shown as every sentence is."""
    disc, about = _id(raw.get("id"), DISC_ID), _dict(raw.get("about"))
    kind, state = about.get("kind"), _text(raw.get("state")) or "talk"
    if disc is None or kind not in TALK_KINDS:
        return None
    ref = about.get("ref")
    return {"id": disc, "kind": kind, "ref": str(ref) if isinstance(ref, (str, int)) else None,
            "text": in_words(_text(about.get("text")) or "", titles), "key": part_key(about.get("text"), about.get("id")), "reads": reads(about.get("text")), "at": raw.get("at") if isinstance(raw.get("at"), str) else "",
            "when": _day(raw.get("at")), "state": state if state in TALK_STATES else "talk",
            "state_words": TALK_STATES.get(state) or TALK_STATES["talk"]}


def _talks(view: dict, raw: object, titles: dict[str, str]) -> None:
    """The recent conversations, unfinished drafts first; and on each part
    of the page, the conversation about it that is still open (``talking``), so
    its button leads back to that one."""
    talks = [t for t in (talk(r, titles) for r in _list(raw)) if t is not None]
    talks.sort(key=lambda t: t["at"], reverse=True)
    talks.sort(key=lambda t: t["state"] != "draft")
    view["talks"] = talks
    # A question or a paragraph by its text: another can have its place by now.
    open_ = {(t["kind"], (t["key"], t["reads"]) if t["kind"] in ("portrait", "unsure") else t["ref"]): t
             for t in reversed(talks) if t["state"] != "applied"}
    drafts = [t for t in talks if t["state"] == "draft"]
    for b in _all(view):
        b["talking"] = open_.get(("entry", b["id"])) if b["id"] else None
        # A draft about something else can hold it too; which one is known only when there is one.
        b["draft"] = b["talking"] if b["talking"] in drafts else drafts[0] if b["held"] and len(drafts) == 1 else None
    for kind, parts in (("portrait", view["portrait"]), ("unsure", view["unsure"])):
        for p in parts:
            p["talking"] = open_.get((kind, (p["key"], p["reads"]))) if p["sure"] else None
    for g in (view["foresight"] or {}).get("guesses", []):
        g["talking"] = open_.get(("guess", g["moment"])) if g["moment"] else None


def _all(view: dict, gone: bool = True) -> list[dict]:
    return [*view["principles"], *(b for g in view["groups"] for b in g["items"]),
            *view["yours"], *(view["dropped"] if gone else [])]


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
