"""Speaking to the person, not about them (S-264, 02 §3a.14).

Their page prints what was stored for the agents to read, and some of that
says "they" where the person expects "you". Three rewrites put it right for
what is already stored (`fit.py` runs them): what was going on in a moment, an
older line's wording, and how a past prediction missed. Each says the same
thing as before, and code checks what it can of that."""

from __future__ import annotations

import re
from typing import Any

from .. import user_model
from ..scan import scan as secret_scan
from . import foresight

#: Any of these may mean the person. On their page nobody is "they": the
#: person is "you", and anyone else is named.
THIRD = re.compile(r"\b(?:they|them|their|theirs|themself|themselves|the (?:user|person|owner))\b", re.IGNORECASE)
_YOU = re.compile(r"\byou(?:r|rs|rself)?\b", re.IGNORECASE)
_QUOTED = re.compile(r"`[^`]+`|\"[^\"]+\"|“[^”]+”")
ID = re.compile(r"\b(?:um-[0-9a-f]{4}|(?:mo|lrn|case|stmt|chal|disc)-[0-9a-f]{8})\b")
TITLE_MAX = 160

NOBODY_IS_THEY = """\
The person is "you" and "your" throughout. Do not use "they", "them" or "their" for anyone or anything: name
who or what is meant, "the agent", "the files". Not every "they" in the old text is the person, so read it with
the words beside it. Call self-learn "self-learn", never "it"."""

TOLD = f"""\
"told" says what the situation says, to the person instead of about them: "They shut the machine down
themselves" becomes "You shut the machine down yourself".
{NOBODY_IS_THEY}
Change nothing else: every fact,
name, number and quoted word stays, nothing is added, and it is about as long as it was."""

TELL = f"""\
A person will read what was going on at certain moments in their conversations with agents, under their own
words from that moment. The descriptions were written about them. Rewrite each one so that it speaks to them.

{TOLD}

Answer with one JSON object and nothing else, with every moment you were given:
{{"moments": [{{"id": "mo-...", "told": "..."}}]}}"""

REWORD = f"""\
self-learn keeps a model of a person, one line for each conclusion about them, with the reason and sometimes the
limits. The person reads all of it, so all of it speaks to them: "You would rather fix the cause once than tend
the symptom." Some older lines speak about them instead: "Wants the cause fixed once." You are given the lines
that may do so.

Where a line, its reason and its limits already speak to the person, or do not mention them at all, leave it
alone and answer {{"id": "um-...", "as_is": true}}. "They" for agents or things is no reason to change a line.

Where any part speaks about the person in the third person, give all three parts, changing only that.
{NOBODY_IS_THEY}
The title is one short sentence of at most {TITLE_MAX} characters that says "you". Limits stay one
sentence beginning "Except", and null where there were none. What each part claims stays exactly the same, as
narrow and as strong as it was, with its names and numbers. No ids, no praise, and never the words "ruled",
"ratified", "stated" or "contradicted".

Answer with one JSON object and nothing else, with every line you were given:
{{"conclusions": [{{"id": "um-...", "title": "...", "because": "...", "limits": "..." or null}},
  {{"id": "um-...", "as_is": true}}]}}"""

SORT = f"""\
self-learn predicted what a person would decide, and a comparison was written of the prediction with what they
did. Sort each one, from what it says here and nothing else.

{foresight.SORTING}

Answer with one JSON object and nothing else, with every prediction you were given:
{{"predictions": [{{"id": "mo-...", "missed": "more | less | other", or null when the verdict is "same",
  "topic": "..."}}]}}"""


def about_them(text: str | None) -> bool:
    """Whether *text* may speak of the person as somebody else. What stands in
    quotation marks is somebody's own wording and is not asked about."""
    return bool(THIRD.search(_QUOTED.sub(" ", text or "")))


_IGNORED = {"they", "them", "thei", "your", "user", "pers", "owne"}


def _stems(text: str) -> set[str]:
    """The longer words of *text* by their first letters, so that "shuts" and
    "shut" are one."""
    return {w[:4] for w in re.findall(r"[^\W\d_]{4,}", text.lower())} - _IGNORED


def _numbers(text: str) -> list[str]:
    return sorted(re.findall(r"\d+(?:[.,:]\d+)*", text))


def drift(old: str, new: str) -> str | None:
    """How *new* says something else than *old*, as far as code can tell."""
    if not 0.6 * len(old) - 40 <= len(new) <= 1.5 * len(old) + 40:
        return "is much longer or shorter than it was"
    if _numbers(old) != _numbers(new):
        return "changes the numbers"
    if lost := [q for q in _QUOTED.findall(old) if q not in new]:
        return f"changes quoted words: {lost[0]}"
    was, now = _stems(old), _stems(new)
    room = max(3, len(was) // 4)
    if len(was - now) > room or len(now - was) > room:
        return "says more, or less, than it did; change only who it speaks to"
    return None


def _faults(what: str, old: str, new: str) -> list[str]:
    wrong = []
    if about_them(new):
        wrong.append(f'{what} says "they", "them", "their" or "the user"; the person is "you", and anyone else is named')
    if change := drift(old, new):
        wrong.append(f"{what} {change}")
    if ID.search(new) and not ID.search(old):
        wrong.append(f"{what} names an id")
    if secret_scan(new):
        wrong.append(f"{what} holds something that looks like a secret")
    return wrong


def _line(item: dict, key: str) -> str:
    value = item.get(key)
    return user_model.one_line(value) if isinstance(value, str) else ""


# -------------------------------------------------------- what was going on


def told(item: dict, situation: str) -> tuple[str, list[str]]:
    """The told-to-you text in *item*, and what is wrong with it."""
    text = _line(item, "told")
    return text, _faults("told", situation, text) if text else ["told is needed"]


def situation(moment: dict) -> str | None:
    """What was going on, as their page says it."""
    text = moment.get("told")
    return text if text and not about_them(text) else moment.get("situation")


def untold(moment: dict) -> bool:
    return about_them(situation(moment))


# ------------------------------------------------------------------ a line


def may_speak_about_them(entry: dict) -> bool:
    """Whether somebody should read *entry* for this. A title without "you"
    may be a plain saying, and a "they" may be the agents, so code cannot tell."""
    return not entry.get("addressed") and (
        not _YOU.search(entry["title"]) or any(about_them(entry.get(key)) for key in ("title", "because", "limits")))


def reworded(item: dict, entry: dict) -> tuple[dict[str, Any], list[str]]:
    """What to change in *entry* (nothing when it already speaks to them),
    and what is wrong with it."""
    if item.get("as_is") is True:
        return {}, []
    new = {key: _line(item, key) or None for key in ("title", "because", "limits")}
    wrong = []
    for key, text in new.items():
        old = str(entry.get(key) or "")
        if bool(text) != bool(old):
            wrong.append(f"{key} is {'needed' if old else 'to stay empty'}")
        elif text:
            wrong += _faults(key, old, text)
            if user_model._FORBIDDEN_RE.search(text):  # noqa: SLF001
                wrong.append(f"{key} uses one of the words that are never used")
    if new["title"] and (len(new["title"]) > TITLE_MAX or not _YOU.search(new["title"])):
        wrong.append(f'title must say "you", in at most {TITLE_MAX} characters')
    return new, wrong


# ------------------------------------------------------------- a prediction


def unsorted(guess: dict) -> bool:
    return not guess.get("topic") or (guess["verdict"] != "same" and guess.get("missed") not in foresight.MISSES)


def sorting(item: dict, guess: dict) -> tuple[dict[str, Any], list[str]]:
    """How *guess* missed and its heading, and what is wrong with them."""
    topic, wrong = _line(item, "topic").rstrip("."), []
    if not topic or len(topic) > foresight.TOPIC_MAX or about_them(topic) or ID.search(topic) or secret_scan(topic):
        wrong.append('topic must be a heading of two to eight plain words, with no id and no "they"')
    missed = item.get("missed") if guess["verdict"] != "same" else None
    if guess["verdict"] != "same" and missed not in foresight.MISSES:
        wrong.append('missed must be "more", "less" or "other"')
    return {"topic": topic, "missed": missed}, wrong
