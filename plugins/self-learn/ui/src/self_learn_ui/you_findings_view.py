"""you_findings_view.py -- the findings on the "You" page, shaped for the
templates from the ``user-findings`` read (09 §2.8).

The read is untrusted, as on every page of the section (:mod:`you_view`): a
field that is missing or of another shape leaves its part of the page out.
Text stays text; the templates escape it. Nothing is counted or reworded here:
the numbers and the sentences are the ones the finding was approved with.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import datetime
from typing import Any

from markupsafe import Markup, escape

from .rendering import _parse_iso
from .you_view import DISC_ID, FINDING_ID, _count, _dict, _id, _list, _text

__all__ = ["FULL", "NO_TALK", "STATES", "build", "earlier", "pie"]

#: What a finding is called once it no longer simply stands.
STATES = {
    "settled": "Settled",
    "put_away": "You put this away",
    "withdrawn": "Withdrawn",
    "made_way": "Made way for another",
}
#: A slice's colour (static/you-findings.css), by what it says of the conclusion.
COLOURS = {"for": "with", "same": "with", "partly": "partly", "against": "against", "different": "against"}
#: The three ways a prediction comes out; a pie of these is the predictions'.
RESULTS = {"same", "partly", "different"}
#: Said of a finding taken back to a page with no room for it.
FULL = "You took this back, but four other findings are on the page."
#: A name this short is read whole on its button, so it is not said again below.
SHORT = 80
#: A conversation nobody has begun, as ``you_talk_view.build`` would give it.
NO_TALK: dict[str, Any] = {"id": None, "said": [], "turn": None, "draft": None, "outcomes": {"state": "none"},
                           "can_undo": False, "in_use": []}


def day(value: object) -> str | None:
    """``8 December``, on this machine's calendar; the year when it is not this one."""
    if not isinstance(value, str):
        return None
    try:
        at = _parse_iso(value)
    except ValueError:
        return None
    if at.tzinfo is not None:
        at = at.astimezone()
    return f"{at.day} {at:%B}" + (f" {at.year}" if at.year != datetime.now().year else "")


def _some(shape: Callable[[dict], dict | None], value: object) -> list[dict]:
    return [x for x in map(shape, _list(value)) if x]


# ------------------------------------------------------------------ evidence


def _quote(raw: dict) -> dict | None:
    text = _text(raw.get("text"))
    return {"text": text, "when": day(raw.get("at")), "picked": raw.get("picked") is True} if text else None


def _reading(raw: object) -> dict | None:
    """What most of one side has in common, the ones that are otherwise, and
    which side of a pie it was judged on: a slice's key, or None when not told."""
    raw = _dict(raw)
    text = _text(raw.get("text"))
    return {"text": text, "others": _some(_quote, raw.get("exceptions")), "side": _text(raw.get("side"))} if text else None


def _without(quotes: list[dict], others: list[dict]) -> list[dict]:
    """*quotes* less one for each of *others*: two may read the same."""
    left = list(quotes)
    for q in others:
        if q in left:
            left.remove(q)
    return left


def _quoted(shown: int, of: int | None, examples: object) -> str | None:
    if examples is not True or not of or not shown:
        return None
    return f"{shown} of the {of} {'is' if shown == 1 else 'are'} quoted here."


def _slice(raw: dict) -> dict | None:
    n, words = _count(raw.get("n")), _text(raw.get("words"))
    if not n or not words:
        return None
    quotes = _some(_quote, raw.get("quotes"))
    return {"n": n, "words": words, "key": _text(raw.get("key")), "colour": COLOURS.get(str(raw.get("key")), "against"), "quotes": quotes,
            "heading": f"The {words}" if n == 1 else f"The {n} {words}",
            "quoted": _quoted(len(quotes), n, raw.get("examples")), "reading": None}


def pie(slices: list[dict], size: int = 156) -> Markup:
    """The pie of *slices*, from twelve o'clock on. The legend beside it holds
    the same facts and the keys; a slice only takes a click."""
    total, r = sum(s["n"] for s in slices), size / 2
    said = "; ".join(f"{s['n']} {s['words']}" for s in slices)
    out = [Markup('<svg class="pie" width="{0}" height="{0}" viewBox="0 0 {0} {0}" role="img" aria-label="{1}">').format(size, said)]

    def at(turn: float, reach: float) -> str:
        angle = 2 * math.pi * turn
        return f"{r + reach * math.sin(angle):.1f},{r - reach * math.cos(angle):.1f}"

    start = 0.0
    for i, s in enumerate(slices):
        share = s["n"] / total
        end = start + share
        shape = (f'<circle cx="{r}" cy="{r}" r="{r - 1}"/>' if len(slices) == 1 else
                 f'<path d="M{r},{r} L{at(start, r - 1)} A{r - 1},{r - 1} 0 {int(share > .5)} 1 {at(end, r - 1)} Z"/>')
        # A number needs room; in a thin slice only the legend has it.
        x, y = at((start + end) / 2, r * .6).split(",") if len(slices) > 1 else (r, r)
        number = f'<text x="{x}" y="{float(y) + 6:.1f}" text-anchor="middle">{s["n"]}</text>' if share >= .06 else ""
        out.append(Markup(f'<g class="slice pie-{escape(s["colour"])}" data-slice="{i}">{shape}{number}</g>'))
        start = end
    return Markup("").join([*out, Markup("</svg>")])


def _case(raw: dict) -> dict | None:
    """A prediction, what they did, and what came of it: without one of the
    three it says nothing."""
    case = {k: _text(raw.get(k)) for k in ("topic", "expected", "did", "now")}
    return {**case, "when": day(raw.get("at"))} if case["expected"] and case["did"] and case["now"] else None


def _exhibit(raw: dict) -> dict | None:
    kind, name = raw.get("kind"), _text(raw.get("name"))
    shaped: dict[str, Any] = {"kind": kind, "name": name, "note": _text(raw.get("note")), "slices": [], "chosen": 0,
                              "quotes": [], "cases": [], "cases_note": None, "reading": _reading(raw.get("reading"))}
    if kind == "pie":
        slices = shaped["slices"] = _some(_slice, raw.get("slices"))
        if not slices:
            return None
        shaped["pie"] = pie(slices)
        # A reading is about the side it was judged on. Not told which, it
        # stands apart from both: that its exceptions read alike proves nothing.
        reading = shaped["reading"]
        mine = [i for i, s in enumerate(slices) if reading and reading["side"] and s["key"] == reading["side"]]
        if len(mine) == 1:
            s = slices[mine[0]]
            s["reading"], shaped["reading"] = reading, None
            s["quotes"] = _without(s["quotes"], reading["others"])
        quoted = [i for i, s in enumerate(slices) if s["quotes"]]
        shaped["chosen"] = (mine if len(mine) == 1 else quoted or [0])[0]
    elif kind == "one_side":
        shaped.update(words=_text(raw.get("words")), quotes=_some(_quote, raw.get("quotes")))
        shaped["quoted"] = _quoted(len(shaped["quotes"]), _count(raw.get("of")), raw.get("examples"))
        reading = shaped["reading"]
        if reading:
            shaped["quotes"] = _without(shaped["quotes"], reading["others"])
        if not (shaped["words"] or shaped["quotes"]):
            return None
    elif kind == "cases":
        shaped.update(cases=_some(_case, raw.get("cases")), of=_count(raw.get("of")), result=_text(raw.get("result")),
                      cases_name=name, cases_note=shaped["note"], note=None)
        if not shaped["cases"]:
            return None
    else:
        return None
    return shaped


def _exhibits(raw: object) -> list[dict]:
    """The evidence. The pie of how the predictions came out takes in the cases
    picked from one of its results: apart, neither says much. Which result is
    told by its key; with none, the cases stand by themselves."""
    all_of_it = _some(_exhibit, raw)
    pies = [x for x in all_of_it if x["slices"] and {s["key"] for s in x["slices"]} <= RESULTS]
    out: list[dict] = []
    for x in all_of_it:
        of = [s for s in pies[0]["slices"] if s["key"] == x["result"] and s["n"] == x["of"]] if x["kind"] == "cases" and len(pies) == 1 else []
        if of and not pies[0]["cases"]:
            pies[0].update(cases=x["cases"], cases_note=x["cases_note"], cases_name=f"{x['name']} {of[0]['words']}" if x["name"] else None)
        else:
            out.append(x)
    for x in out:
        x["wide"] = x["kind"] == "cases"
        if x["wide"]:
            x["cases_name"] = None  # "One of the 9": without the pie nobody could tell which nine
        x["name"] = "What self-learn expected, and what you did" if x["wide"] else x["name"] or "The evidence"
        x["short"] = len(x["name"]) <= SHORT
    return out


# ---------------------------------------------------------------- the finding


def _open(raw: object) -> dict | None:
    raw = _dict(raw)
    finding, headline = _id(raw.get("id"), FINDING_ID), _text(raw.get("headline"))
    if not finding or not headline:
        return None
    settle, can, talk = _dict(raw.get("settle")), _dict(raw.get("can")), _dict(raw.get("conversation"))
    question, lead, exhibits = _text(settle.get("text")), _text(raw.get("lead")), _exhibits(raw.get("exhibits"))
    if len(exhibits) == 1:
        exhibits[0]["said"] = exhibits[0]["name"] in (lead or "")  # its name was read a line above
    return {
        "id": finding, "headline": headline, "version": _count(raw.get("version")), "when": day(raw.get("at")),
        "consequence": _text(raw.get("consequence")), "lead": lead, "exhibits": exhibits,
        # A sentence and a few quotations need less room than a pie or a case.
        "low": len(exhibits) <= 1 and not any(x["slices"] or x["cases"] or len(x["quotes"]) > 3 for x in exhibits),
        "settle": {"text": question, "question": settle.get("question")} if question else None,
        "on_page": raw.get("on_page") is not False,
        "changed": _text(raw.get("changed")), "came_of": _text(raw.get("came_of")),
        "disc": _id(talk.get("id"), DISC_ID),
        "put_away": can.get("put_away") is True, "back": can.get("back") is True,
    }


def _head(raw: dict) -> dict | None:
    finding, headline = _id(raw.get("id"), FINDING_ID), _text(raw.get("headline"))
    if not finding or not headline:
        return None
    state = raw.get("state")
    return {"id": finding, "headline": headline, "when": day(raw.get("at")), "talking": raw.get("talking") is True,
            "state": STATES.get(state) if isinstance(state, str) else None,
            "at": raw.get("at") if isinstance(raw.get("at"), str) else ""}


def build(data: object) -> dict[str, Any]:
    """The page: the headlines, the open finding, and what to say when there is none."""
    data = _dict(data)
    heads, opened = _some(_head, data.get("findings")), _open(data.get("open"))
    state = data.get("state") if isinstance(data.get("state"), str) else None
    days = [h["when"] for h in sorted(heads, key=lambda h: h["at"]) if h["when"]]
    return {
        "state": state,
        "message": _text(data.get("message")), "notice": _text(data.get("notice")),
        "findings": heads, "open": opened,
        # They have talked about it, and it is in the list no more.
        "talked": opened if opened and opened["disc"] and all(h["id"] != opened["id"] for h in heads) else None,
        "earlier": data.get("has_earlier") is True if state == "nothing" else state not in ("waiting", "unread"),
        # Written in one night, or each on its own day.
        "first": days[0] if days else None, "last": days[-1] if days else None,
    }


def earlier(data: object) -> dict[str, Any]:
    """The findings that have left the page, the latest first."""
    data = _dict(data)
    rows = [{**head, "ended": day(raw.get("ended_at")), "came_of": _text(raw.get("came_of")),
             # A settled one says it already: what settled it came from the talk.
             "talked": raw.get("talked") is True and raw.get("state") != "settled"}
            for raw in _list(data.get("rows")) if (head := _head(raw))]
    return {"rows": rows, "next": _text(data.get("next"))}
