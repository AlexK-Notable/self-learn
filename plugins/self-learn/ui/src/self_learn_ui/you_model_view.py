"""you_model_view.py -- what each page behind the findings shows
(``/you/model/…``), chosen from the whole view :mod:`you_view` builds.

Every page is short: a list and the one thing chosen from it. What is chosen
stands in the address (``?open=``, ``?side=``, ``?show=``, ``?result=``,
``?case=``), so each state is a link, and anything unknown there falls back to
the first. Nothing here reads the ledger."""

from __future__ import annotations

import math
import re
from typing import Any
from urllib.parse import urlencode

from . import you_links
from .you_view import _text, in_words, plural

__all__ = ["conclusion", "conversations", "dropped", "index", "nav", "one_of", "pie", "predictions", "question_of", "worded"]

#: The words of each result of a prediction, after its number.
RESULT_WORDS = {
    "same": ("time you chose what self-learn predicted", "times you chose what self-learn predicted"),
    "partly": ("time it was a wash: the right choice, with part of what you wanted missed",
               "times it was a wash: the right choice, with part of what you wanted missed"),
    "different": ("time you chose something else", "times you chose something else"),
}
FATE_WORDS = {
    "stood": ("decision that stood", "decisions that stood"),
    "reversed": ("decision that was reversed", "decisions that were reversed"),
    "not known": ("decision whose result is not known", "decisions whose result is not known"),
}
#: The headings of what goes with a perspective.
HOW_WORDS = {
    "supports": ("conclusion that goes with it", "conclusions that go with it"),
    "limits": ("conclusion where it stops: an exception to it", "conclusions where it stops: exceptions to it"),
    "stretches": ("conclusion that goes with it only loosely", "conclusions that go with it only loosely"),
}
NO_PERSPECTIVE = "Conclusions without a perspective yet"
#: What the read's sentence for such a one says that this page says itself, or cannot offer.
SAID_ABOVE = ("Self-learn found no perspective that this belongs under.", "You can still choose a perspective for it yourself.")


def url(base: str, **asked: str | None) -> str:
    query = urlencode({k: v for k, v in asked.items() if v})
    return base + ("?" + query if query else "")


def pie(parts: list[dict], size: int = 168) -> dict | None:
    """A pie of *parts* (``key``, ``n``, ``words``, and ``href`` when its slice
    can be chosen), from twelve o'clock on. A slice too thin for its number goes
    without; the words beside the pie have it."""
    total = sum(p["n"] for p in parts)
    if not total:
        return None
    r, slices, before = size / 2, [], 0
    for p in parts:
        if not p["n"]:
            continue
        start, end = (2 * math.pi * x / total for x in (before, before + p["n"]))
        before += p["n"]
        (x1, y1), (x2, y2) = ((r + r * math.sin(a), r - r * math.cos(a)) for a in (start, end))
        middle, out = (start + end) / 2, 0 if p["n"] == total else r * .58
        slices.append({**p, "whole": p["n"] == total,
                       "d": f"M{r:g},{r:g} L{x1:.2f},{y1:.2f} A{r:g},{r:g} 0 {int(end - start > math.pi)} 1 {x2:.2f},{y2:.2f} Z",
                       "x": f"{r + out * math.sin(middle):.1f}", "y": f"{r - out * math.cos(middle) + 6:.1f}",
                       "numbered": size > 100 and p["n"] / total >= .06})
    return {"size": size, "r": r, "slices": slices, "words": "; ".join(f"{p['n']:,} {p['words']}" for p in parts if p["n"])}


def _worded(words: dict[str, tuple[str, str]], key: str, n: int) -> str:
    return words[key][n != 1]


def _sides(b: dict) -> list[dict]:
    """Both sides of a conclusion, as parts of a pie; one with nothing on it is
    left out, and the other says so."""
    parts = [{"key": key, "n": b[key]["n"], "words": b[key]["words"], "line": b[key]["line"]} for key in ("for", "against") if b[key]["n"]]
    if len(parts) == 1:
        parts[0]["alone"] = f"Self-learn has recorded nothing {'against' if parts[0]['key'] == 'for' else 'for'} it."
    return parts


def _pie_of(sides: list[dict], size: int = 168) -> dict | None:
    """The pie of a conclusion's two sides: only where each says in the
    conclusion's own words what it counts."""
    return pie(sides, size) if all(p["words"] for p in sides) else None


def row(b: dict, sentence: str | None = None, note: str | None = None, source: str | None = None, at: str | None = None) -> dict:
    """A conclusion in a list: its sentence, its two sides, and the way to it.
    *source* is the list it is opened from, to come back to; *at* the one they
    come back from."""
    sides = _sides(b)
    return {"b": b, "href": url(you_links.conclusion(b["id"]), **{"from": source}) if b["id"] else None, "sides": sides, "pie": _pie_of(sides, 60),
            "sentence": sentence, "note": note, "here": bool(at) and b["id"] == at}


def worded(rows: list[dict]) -> str | None:
    """Whether self-learn had seen the choice when it put *rows* into words: it
    stands wherever they are counted."""
    n = len(rows)

    def these(k: int) -> str:
        return "this prediction" if n == 1 else f"all {n:,} predictions" if k == n else f"{k:,} of these {n:,} predictions"

    seen, blind = (sum(r["blind"] is was for r in rows) for was in (False, True))
    told = [f"Self-learn put {these(seen)} into words after seeing what you chose."] if seen else []
    if blind and not seen:
        told.append(f"Self-learn put {these(blind)} into words before seeing what you chose.")
    if unknown := n - seen - blind:
        told.append(f"Whether self-learn put {these(unknown)} into words before or after seeing what you chose was not written down.")
    return " ".join(told) or None


# ------------------------------------------------------------------ the index


def nav(view: dict | None) -> list[dict]:
    """The parts of the model, for the line at the top of each of its pages."""
    parts = [("conclusions", "Conclusions", you_links.MODEL), ("portrait", "How self-learn describes you", None),
             ("questions", "Open questions", None), ("predictions", "Predictions", None),
             ("changed", "Waiting for your word", None), ("told", "What you told self-learn", None),
             ("dropped", "Dropped", None), ("conversations", "Conversations", None)]
    return [{"name": n, "label": label, "href": href or you_links.part(n)} for n, label, href in parts
            if n != "changed" or (view and view["argued"])]


def index(view: dict, chosen: str | None, at: str | None = None) -> dict[str, Any]:
    """The list on the left (the perspectives, or the subjects while self-learn
    has not sorted the conclusions) and what goes with the chosen one."""
    entries: list[dict] = []
    groups = view["groups"]
    if chosen and (by_place := re.fullmatch(r"noticed-(\d{1,3})", chosen)):  # an old link to a subject
        n = int(by_place[1]) - 1
        chosen = groups[n]["about"] if 0 <= n < len(groups) else chosen
    if chosen == "noticed" and groups:  # or to all of them: the first that has something
        chosen = groups[0]["about"]

    def section(title: str | None, rows: list[dict], ordered: bool = False) -> dict:
        return {"title": title, "rows": rows, "ordered": ordered}

    def subject(g: dict) -> dict:
        return {"key": g["about"], "n": None, "title": g["label"], "b": None, "lead": None, "under": plural(len(g["items"]), "conclusion"),
                "sections": [section(None, [row(b, source=g["about"], at=at) for b in g["items"]])]}

    if view["perspectives"] is not None:
        for n, p in enumerate(view["perspectives"], 1):
            key = p["p"]["id"] or f"p{n}"
            entries.append({"key": key, "n": n, "title": p["p"]["title"], "b": p["p"],
                            "sections": [section(f"{len(p[how])} {HOW_WORDS[how][len(p[how]) != 1]}",
                                                 [row(t["b"], t["sentence"], t["note"], key, at) for t in p[how]]) for how in HOW_WORDS if p[how]]})
        if view["alone"]:
            rows = []
            for t in view["alone"]:
                sentence = t["sentence"] or ""
                for said in SAID_ABOVE:
                    sentence = sentence.replace(said, "")
                rows.append(row(t["b"], sentence.strip() or None, None, "none", at))
            entries.append({"key": "none", "n": None, "title": NO_PERSPECTIVE, "b": None,
                            "lead": "Self-learn has not tied these to any of your perspectives. Agents go by them all the same.",
                            "sections": [section(None, rows)]})
        # A link to a subject still opens it.
        entries += [subject(g) for g in groups if g["about"] == chosen]
        if chosen == "perspectives":
            chosen = None
    else:
        if view["principles"]:
            entries.append({"key": "perspectives", "n": None, "title": "How you decide", "b": None,
                            "lead": "Your perspectives: the most general things self-learn has concluded. When two of them pull different ways, "
                                    "the one higher up usually wins.",
                            "sections": [section(None, [row(b, source="perspectives", at=at) for b in view["principles"]], True)],
                            "under": plural(len(view["principles"]), "perspective")})
        entries += [subject(g) for g in groups]
    for e in entries:
        e["href"] = url(you_links.MODEL, open=e["key"])
    held = len(view["principles"])
    rest = sum(len(g["items"]) for g in groups) + len(view["yours"])
    # Nothing here is answered, so the index begins with its first list; a link to one that is gone does not.
    found = one_of(entries, chosen)
    return {"entries": entries, "open": found if chosen else next(iter(entries), None), "lost": _lost(found, chosen),
            "counts": " and ".join([plural(held, "perspective")] * bool(held) + [plural(rest, "conclusion")] * bool(rest))}


def one_of(entries: list[dict], chosen: str | None) -> dict | None:
    """The chosen one. None when none was asked for or it is not there: another one is
    never shown for it, since what they say would go with that."""
    return next((e for e in entries if e["key"] == chosen), None)


def _lost(found: dict | None, chosen: str | None) -> str | None:
    """Why there is nothing at the address: ``place`` when a link of old gave only a
    place in the list, ``gone`` when what it named is not there."""
    return None if found or not chosen else "place" if chosen.isdigit() else "gone"


# --------------------------------------------------------------- one conclusion


def _where(view: dict, b: dict, source: str | None) -> dict:
    """The list to go back to: the one they came from (*source*, a list on the
    index that this is in), or the first it is in; and to its own row there."""
    at = b["id"]
    if b in view["dropped"]:
        return {"title": "Conclusions self-learn has dropped", "href": url(you_links.part("dropped"), at=at)}
    if b in view["yours"]:
        return {"title": "What you told self-learn", "href": url(you_links.part("told"), at=at)}
    if view["perspectives"] is None:
        lists = {g["about"]: g["label"] for g in view["groups"] if b in g["items"]} or {"perspectives": "Your perspectives"}
    else:
        lists = {i: "Everything self-learn has concluded about you" for i in b["listed"]}
        if b in view["principles"]:
            lists[b["id"]] = "Your perspectives"
        for g in view["groups"]:
            if b in g["items"] and (g["about"] == source or not lists):
                lists.update({g["about"]: g["label"]} if g["about"] == source else {"none": NO_PERSPECTIVE})
    key = source if source in lists else next(iter(lists))
    return {"title": lists[key], "href": url(you_links.MODEL, open=key, at=at), "source": key if key == source else None}


def conclusion(view: dict, b: dict, *, side: str | None = None, show: str | None = None, case: str | None = None,
               at: str | None = None, source: str | None = None, told: dict | None = None, file: bool = False) -> dict[str, Any]:
    """One conclusion: its two sides with the moments of one of them, or the
    decisions that went by it, or the predictions linked to it, or what
    self-learn changed in it. *told* is what the agent wrote about the *case*."""
    where = _where(view, b, source)

    def here(**asked: str | None) -> str:
        return url(you_links.conclusion(b["id"]), **asked, **{"from": where.get("source")})

    sides = _sides(b)
    for p in sides:
        p["href"] = here(side=p["key"])
    shown = next((p for p in sides if p["key"] == side), sides[0] if sides else None)
    tabs = [{"key": "moments", "label": "What you said and did", "href": here()}]
    if b["used_count"]:
        tabs.append({"key": "decisions", "label": f"{plural(b['used_count'], 'decision')} that went by this", "href": here(show="decisions")})
    if b["predictions"]:
        tabs.append({"key": "predictions", "label": "Predictions linked to this", "href": here(show="predictions")})
    if b["changes"]:
        tabs.append({"key": "changes", "label": f"{plural(len(b['changes']), 'change')} self-learn made to this", "href": here(show="changes")})
    # Of one that ended long ago the read has only what went by it.
    default = "moments" if sides or len(tabs) == 1 else tabs[1]["key"]
    show = show if show in {t["key"] for t in tabs} else default
    v: dict[str, Any] = {"b": b, "where": where, "tabs": tabs if len(tabs) > 1 else [], "show": show, "here": here(),
                         "gone": b in view["dropped"], "side": shown, "at": at, "parts": [], "pie": None, "notes": []}
    if show == "moments":
        v["parts"], v["moments"], v["pie"] = sides, b[shown["key"]]["moments"] if shown else [], _pie_of(sides)
        v["notes"] = [_spread(b)]
    elif show == "decisions":
        rows, total = b["decisions"], b["used_count"]
        counts = {key: sum(d["result"] == key for d in rows) for key in FATE_WORDS}
        v["parts"] = [{"key": key.replace(" ", "-"), "n": n, "words": _worded(FATE_WORDS, key, n)} for key, n in counts.items() if n]
        v["pie"] = pie(v["parts"])
        v["notes"] = [f"{len(rows) or 'None'} of the {plural(total, 'decision')} can be shown." if len(rows) < total else None,
                      "Agents took these decisions about your lessons without asking you."]
        v["decisions"] = [{**d, "href": here(show="decisions", case=d["case"])} for d in rows]
        v["case"] = next((d for d in rows if d["case"] == case), None)
        v["back"], v["again"] = here(show="decisions", at=case), here(show="decisions", case=case)
        v["file_href"] = here(show="decisions", case=case, file="1")
        titles = view["titles"]
        v["told"] = told and {"question": in_words(_text(told.get("question")), titles), "because": in_words(_text(told.get("because")), titles),
                              "file": _text(told.get("excerpt")), "confidence": _text(told.get("confidence"))}
        v["file"] = file and bool(v["told"])
    elif show == "predictions":
        rows = b["predictions"]
        v["parts"] = [{"key": key, "n": n, "words": _worded(RESULT_WORDS, key, n)} for key in RESULT_WORDS
                      if (n := sum(r["verdict"] == key for r in rows))]
        v["pie"] = pie(v["parts"])
        later = sum(r["link"] == "later" for r in rows)
        v["notes"] = [worded(rows), f"Self-learn worked out afterwards that {'this prediction' if len(rows) == 1 else 'all of them' if later == len(rows) else f'{later:,} of them'} "
                      "had to do with this conclusion." if later else None]
        v["mixed"] = len({r["link"] for r in rows}) > 1  # else the note says it for all
        v["predictions"] = [{**r, "href": url(you_links.part("predictions"), case=r["key"]) if r["key"] else None} for r in rows]
    v["notes"] = [note for note in v["notes"] if note]
    return v


def _spread(b: dict) -> str | None:
    """How the moments are spread: over how many conversations, from when to when."""
    moments = [m for key in ("for", "against") for m in b[key]["moments"]]
    days = sorted((m["at"], m["when"]) for m in moments if m["at"] and m["when"])
    talks, total = len(b["for"]["talks"] | b["against"]["talks"]), b["for"]["n"] + b["against"]["n"]
    if len(moments) < 2 or not days:
        return b["strength"]
    line = f"{len(moments)} moments" if len(moments) == total else f"{len(moments)} of the {total} moments can be shown"
    line += f" from {plural(talks, 'conversation')}" if talks and len(moments) == total else f", from {plural(talks, 'conversation')}" if talks else ""
    return line + (f", all on {days[0][1]}." if days[0][1] == days[-1][1] else f", the first on {days[0][1]} and the last on {days[-1][1]}.")


# ----------------------------------------------------------------- the short pages


def question_of(text: str) -> str:
    """The question itself, out of what leads up to it."""
    sentences = re.split(r"(?<=[.!?])\s+", text)
    return next((s for s in reversed(sentences) if s.endswith("?")), sentences[0])


def _parts_page(name: str, parts: list[dict], chosen: str | None, title) -> dict[str, Any]:
    entries = [{**p, "n": n, "part": p["key"], "key": p["name"], "title": title(p["text"]), "href": url(you_links.part(name), open=p["name"])}
               for n, p in enumerate(parts, 1)]
    found = one_of(entries, chosen)
    return {"entries": entries, "open": found, "lost": _lost(found, chosen)}


def portrait(view: dict, chosen: str | None) -> dict[str, Any]:
    return _parts_page("portrait", view["portrait"], chosen, lambda text: re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0])


def questions(view: dict, chosen: str | None) -> dict[str, Any]:
    return _parts_page("questions", view["unsure"], chosen, question_of)


def predictions(view: dict, result: str | None, case: str | None, at: str | None) -> dict[str, Any] | None:
    """The three results, and the cases of one of them or one case in full."""
    f = view["foresight"]
    if not f:
        return None
    here, guesses = you_links.part("predictions"), f["guesses"]
    one = next((g for g in guesses if case and g["key"] == case), None)
    if one:
        result = one["verdict"]
    if result not in RESULT_WORDS or not f[result]:
        result = next((k for k in ("different", "partly", "same") if f[k]), "same")
    counted = f["unread"] < f["total"]
    parts = [{"key": key, "n": f[key], "words": _worded(RESULT_WORDS, key, f[key]), "href": url(here, result=key)} for key in RESULT_WORDS] if counted else []
    rows = [{**g, "href": url(here, case=g["key"])} for g in guesses if g["verdict"] == result]
    notes = [f"{len(guesses) or 'None'} of the {plural(f['total'], 'prediction')} can be shown here." if len(guesses) < f["total"] else None,
             "The totals self-learn gave do not match these predictions, so this chart counts the predictions themselves." if f["clash"] else
             f"How {'it' if f['total'] == 1 else plural(f['unread'], 'prediction')} came out could not be read." if f["unread"] else None, worded(guesses)]
    return {"parts": parts, "pie": pie(parts), "result": result, "rows": rows, "n": f[result], "one": one, "at": at,
            "notes": [n for n in notes if n], "total": f["total"], "lost": bool(case) and one is None,
            "back": url(here, result=result, at=one["key"] if one else None)}


def dropped(view: dict, at: str | None) -> dict[str, Any]:
    rows, total = view["dropped"], view["dropped_total"]
    return {"rows": rows, "at": at, "note": f"This list has {len(rows):,} of the {total:,} conclusions self-learn has dropped. "
            "No decision or prediction went by the others, and they cannot be shown here." if total > len(rows) else None}


def argued(view: dict, chosen: str | None) -> dict[str, Any]:
    entries = [{"key": a["id"], "title": a["was"], "a": a, "href": url(you_links.part("changed"), open=a["id"])} for a in view["argued"]]
    # The only one there is needs no choosing.
    found = one_of(entries, chosen) or (entries[0] if len(entries) == 1 and not chosen else None)
    return {"entries": entries, "open": found, "lost": _lost(found, chosen)}


def conversations(view: dict, chosen: str | None) -> dict[str, Any]:
    """The conversations, and the questions asked before there were any."""
    asked = [{"key": str(n), "title": t["question"] or "A question you asked", "t": t, "href": url(you_links.part("conversations"), open=str(n))}
             for n, t in enumerate(view["talk"], 1)]
    found = one_of(asked, chosen)
    return {"talks": view["talks"], "entries": asked, "open": found, "lost": bool(chosen) and found is None}
