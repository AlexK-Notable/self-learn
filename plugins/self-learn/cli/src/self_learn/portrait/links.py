"""Which principles each conclusion goes with (S-NEXT-perspectives, 02 §3a.19).

A conclusion is a current entry of containers A to D, a principle one of F; the
person reads "perspective". A conclusion **supports** a principle when it is a
case of it, and **limits** it where following the principle would be the wrong
thing to do. A stretch, where only the subject is close, is kept as that and is
never told as support. Standing alone is as good an answer.

A tie is an opinion about two lines and never evidence for either. Nothing here
writes ``user-model.md``, nothing that counts moments reads this, and no prompt
but the sorting's own is told of it.

Rows stand in ``<ledger>/user-challenges.jsonl``, append only: ``links``, what a
night answered about one conclusion, and ``placed``, what the person decided
about one pair. Which of them count is worked out by :func:`now` each time they
are read, so nothing that ends or rewords an entry has to know of them."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

from .. import user_model
from . import challenge, moments

ID_RE = re.compile(r"^tie-[0-9a-f]{8}$")
HOWS = ("supports", "limits")
#: A conclusion supports at most this many principles, and limits as many.
MOST = 2


# -------------------------------------------------------------------- the rows


def _mark(entry: dict, *keys: str) -> str:
    text = "\n".join(user_model.one_line(str(entry.get(k) or "")).casefold().rstrip(" .") for k in keys)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def conclusion_mark(entry: dict) -> str:
    """What a conclusion said when a tie was decided. As for
    `user_model.reads_the_same`, capitals and the full stop make no difference."""
    return _mark(entry, "title", "because", "limits")


def principle_mark(entry: dict) -> str:
    return _mark(entry, "title", "limits")


def _is_tie(t: Any) -> bool:
    return (isinstance(t, dict) and all(isinstance(t.get(k), str) for k in ("id", "reads", "mark", "why"))
            and (t.get("how") == "supports" and isinstance(t.get("stretch"), bool)
                 or t.get("how") == "limits" and isinstance(t.get("said"), bool)))


def _is_answer(row: dict) -> bool:
    to, alone = row.get("to"), row.get("alone")
    return (all(isinstance(row.get(k), str) for k in ("of", "reads", "mark", "at")) and isinstance(row.get("among"), dict)
            and isinstance(to, list) and all(map(_is_tie, to)) and (alone is None if to else isinstance(alone, str)))


def _is_decision(row: dict) -> bool:
    return (ID_RE.match(str(row.get("id"))) is not None and row.get("how") in (*HOWS, "none")
            and all(isinstance(row.get(k), str) for k in ("of", "reads", "mark", "under", "under_reads", "at"))
            and all(row.get(k) is None or isinstance(row[k], str) for k in ("why", "under_mark"))
            and isinstance(row.get("cancels"), list) and all(isinstance(i, str) for i in row["cancels"]))


def _rows(home: Path) -> tuple[dict[str, dict], list[dict]]:
    """The last answer about each conclusion, and the person's decisions that
    were not cancelled since, each with its place in the file. A damaged row is
    left out."""
    answers: dict[str, dict] = {}
    decisions: list[dict] = []
    for n, row in enumerate(moments.jsonl(challenge.path(home))):
        if row.get("op") == "links" and _is_answer(row):
            answers[row["of"]] = {**row, "n": n}
        elif row.get("op") == "placed" and _is_decision(row):
            decisions.append({**row, "n": n})
    made = {row["id"]: row for row in decisions}
    # What a cancelled row cancelled stays cancelled: only a new decision brings a pair back.
    cancelled = {i for row in decisions for i in row["cancels"]}

    def over(row: dict) -> list[dict]:
        """The decisions that *row* took the place of, back to the first."""
        found, todo = {}, list(row["cancels"])
        while todo:
            if (i := todo.pop()) in made and i not in found:
                found[i] = made[i]
                todo += made[i]["cancels"]
        return list(found.values())

    return answers, [{**row, "over": over(row)} for row in decisions if row["id"] not in cancelled]


# ------------------------------------------------------------------ what counts


class Tie(NamedTuple):
    of: str
    under: str
    how: str
    why: str | None
    by: str               #: "you" or "self-learn"
    at: str
    stretch: bool
    said: bool | None     #: whether the principle names this exception; None when nobody looked
    row: str | None       #: the decision this is, when it is theirs
    reworded: bool        #: one of the two lines reads differently since they decided it

    @property
    def firm(self) -> bool:
        return not self.stretch


class Told(NamedTuple):
    """Something about a conclusion that is not a tie which counts."""
    reason: str
    text: str
    under: str | None = None


class State(NamedTuple):
    entries: dict[str, dict]
    reach: Callable[[str], list[str]]      #: the current entries a line is today (:func:`_reaches`)
    conclusions: dict[str, dict]
    principles: dict[str, dict]
    ties: list[Tie]
    decided: dict[tuple[str, str], dict]   #: the decision of theirs that holds for a pair, "none" included
    placed: list[tuple[dict, str, str]]    #: every placement of theirs and the pair it is today, also one that another took over from
    asleep: list[tuple[dict, list[str]]]   #: placements of theirs with nowhere to go, and the conclusions they are about
    lost: dict[str, list[dict]]            #: ties of the last answer that stopped counting
    alone: dict[str, str]                  #: why nothing fits, for those where that answer still holds
    due: dict[str, int]                    #: what waits to be sorted, and how urgent it is: 0 before 1 before 2
    any: bool                              #: whether anything was ever stored

    def of(self, conclusion: str) -> list[Tie]:
        return [t for t in self.ties if t.of == conclusion]


def _reaches(home: Path, entries: dict[str, dict]) -> Callable[[str], list[str]]:
    """The current entries a line is today: itself, or whatever it ended in
    favour of, through as many as it takes. A line that a draft of theirs split
    is all of its parts, which only the conversation it was split in knows."""
    parts: dict[str, list[list[str]]] | None = None

    def split(entry: str, into: str) -> list[str]:
        nonlocal parts
        if parts is None:
            from . import discuss  # it builds on `page`, which builds on this module

            parts = discuss.splits(home)
        return next((made for made in parts.get(entry, []) if into in made), [into])

    def reach(entry: str) -> list[str]:
        found: list[str] = []
        todo, passed = [entry], set()
        while todo:
            i = todo.pop(0)
            if i in passed or i not in entries:
                continue
            passed.add(i)
            into = str(entries[i].get("changed_condition"))
            if entries[i]["status"] == "CURRENT":
                found.append(i)
            elif into.startswith("consolidated-into:"):
                todo += split(i, into.removeprefix("consolidated-into:"))
        return found

    return reach


def now(home: Path, containers: dict[str, list[dict]]) -> State:
    """Which ties count for *containers* as they are at this moment.

    One of the job's counts while both lines stand and read as they did when it
    was decided. A decision of theirs holds for its pair whatever the job says,
    before or after it, and for no other pair. It goes along to what a line was
    replaced by; a placement only when that is exactly one line, or it sleeps
    until they say more or the line is put back."""
    entries = {e["id"]: e for held in containers.values() for e in held}
    conclusions = {e["id"]: e for c in "ABCD" for e in containers[c] if e["status"] == "CURRENT"}
    principles = {e["id"]: e for e in containers["F"] if e["status"] == "CURRENT"}
    answers, decisions = _rows(home)
    reach = _reaches(home, entries)

    decided: dict[tuple[str, str], dict] = {}
    placed: list[tuple[dict, str, str]] = []
    asleep: list[tuple[dict, list[str]]] = []
    for row in decisions:
        of, under = reach(row["of"]), reach(row["under"])
        if row["how"] == "none":
            # The pair they saw and the one they had placed it as: putting the older line back must not bring it up again.
            # One that no longer stood when they took it off is cleared away; what it was split into is another matter.
            for r in (row, *row["over"]):
                of += [i for i in (r["of"],) if i in conclusions]
                under = (under if row["under_mark"] else []) + [i for i in (r["under"],) if i in principles]
                decided |= {(c, p): row for c in of for p in under}
            decided[row["of"], row["under"]] = row
        elif len(of) == 1 == len(under) and of[0] in conclusions and under[0] in principles:
            decided[of[0], under[0]] = row
            placed.append((row, of[0], under[0]))
        else:
            asleep.append((row, of))

    ties = [Tie(c, p, row["how"], row["why"], "you", row["at"], False, None, row["id"],
                (row["mark"], row["under_mark"]) != (conclusion_mark(conclusions[c]), principle_mark(principles[p])))
            for (c, p), row in decided.items() if row["how"] != "none" and c in conclusions and p in principles]
    # A question they have answered since: another placement on one of the lines it became, or all of those ruled out.
    asleep = [(row, about) for row, of in asleep if (about := [
        c for c in ([i for i in of if i in conclusions] or [row["of"]])
        if not (later := [d["how"] for p in reach(row["under"]) if (d := decided.get((c, p))) and d["n"] > row["n"]])
        or (set(later) == {"none"} and len(later) < len(reach(row["under"])))])]

    lost: dict[str, list[dict]] = {}
    alone: dict[str, str] = {}
    due: dict[str, int] = {}
    marks = {i: principle_mark(p) for i, p in principles.items()}
    vetoed = {c: row["n"] for (c, _p), row in sorted(decided.items(), key=lambda d: d[1]["n"]) if row["how"] == "none"}
    for c, entry in conclusions.items():
        answer = answers.get(c)
        if answer is None:
            due[c] = 0
            continue
        same = answer["mark"] == conclusion_mark(entry)
        for t in answer["to"]:
            if (c, t["id"]) in decided:
                continue
            if same and marks.get(t["id"]) == t["mark"]:
                ties.append(Tie(c, t["id"], t["how"], t["why"], "self-learn", answer["at"], t.get("stretch") is True, t.get("said"), None, False))
            else:
                lost.setdefault(c, []).append({**t, "gone": reach(t["id"]) == [] and t["id"] in entries})
        if same and answer["alone"]:
            alone[c] = answer["alone"]
        if not same or c in lost:
            due[c] = 1
        elif not any(t.firm for t in ties if t.of == c):
            if vetoed.get(c, -1) > answer["n"] or not (alone.get(c) or any(t.of == c for t in ties)):
                due[c] = 1
            elif any(answer["among"].get(p) != mark for p, mark in marks.items()):
                due[c] = 2  # a principle that is new or reworded since may be the one it goes with
    return State(entries, reach, conclusions, principles, ties, decided, placed, asleep, lost, alone, due, bool(answers or decisions))


# ------------------------------------------------------------------ for the page


def _name(title: str) -> str:
    return f"“{title.rstrip(' .')}”"


def _asleep(row: dict, conclusion: str, state: State) -> Told:
    name = _name(row["under_reads"])
    of, under = state.reach(row["of"]), state.reach(row["under"])
    if conclusion not in state.conclusions:
        text = f"You had put this under {name}. That counts again if you put this conclusion back."
    elif len(of) > 1:
        text = (f"You put {_name(row['reads'])} under {name}. That conclusion has become several since, this one included. "
                "Self-learn did not choose for you which one you meant.")
    elif len(under) > 1:
        text = (f"You put this under {name}, which has become {' and '.join(_name(state.entries[i]['title']) for i in under)} since. "
                "Self-learn did not choose one for you.")
    elif under:
        text = f"You put this under {name}, which is no longer a perspective."
    else:
        text = f"You put this under {name}, which no longer stands. Your choice counts again if you put that back."
    return Told("yours_sleeps", text, row["under"])


def _lost(tie: dict, entries: dict[str, dict], again: bool) -> Told:
    name = _name(tie["reads"])
    if tie["gone"]:
        day = moments.day_words(entries[tie["id"]].get("lapsed_at"))
        return Told("perspective_gone", f"This was under {name}, which was dropped on {day}."
                    + (" Self-learn will look at this one again." if again else ""), tie["id"])
    return Told("reworded", f"This was under {name} before one of the two was reworded."
                + (" Self-learn will look at this one again." if again else ""), tie["id"])


def for_page(home: Path, containers: dict[str, list[dict]], order: list[str]) -> dict[str, Any]:
    """The new part of `page.data`: each perspective with what goes with it, each
    conclusion that has none with the reason, and what else there is to tell of
    a conclusion. The entries themselves stand elsewhere on the page, so only
    their ids are here."""
    from . import view

    state = now(home, containers)
    if not state.any:
        return {"perspectives": None, "unplaced": [], "tie_notices": [], "placing": None}
    entries = state.entries

    def told(t: Tie) -> dict[str, Any]:
        row = {"id": t.of, "by": t.by, "at": t.at, "sentence": t.why or "You put this here.",
               "note": "You put this here before one of the two was reworded." if t.reworded else None}
        if t.how == "limits":
            return {**row, "said": t.said}
        against = {*(entries[t.of].get("moments") or [])} & {*(entries[t.under].get("against") or [])}
        return {**row, "counts_against": len(against)}

    held: dict[str, str] = {}
    for t in state.ties:
        held[t.of] = "placed" if t.firm or held.get(t.of) == "placed" else "loosely"
    unplaced: list[dict] = []
    notices: list[dict] = []
    asleep = [(c, _asleep(row, c, state)) for row, about in state.asleep for c in about]
    placing: dict[str, int] = {"placed": 0, "loosely": 0, "alone": 0, "waiting": 0}
    for c in state.conclusions:
        notes = [n for i, n in asleep if i == c] + [_lost(t, entries, True) for t in state.lost.get(c, [])]
        if c not in held:
            if not notes and c in state.alone and state.due.get(c) != 1:
                notes = [Told("alone", f"Self-learn found no perspective that this belongs under. {state.alone[c]}")]
            elif not notes:
                taken = [r for (i, _p), r in state.decided.items() if i == c and r["how"] == "none"]
                notes = [Told("taken_off", f"You took this off {_name(max(taken, key=lambda r: r['n'])['under_reads'])}. "
                              "Self-learn will look for another perspective.") if taken
                         else Told("reworded", "This was reworded since self-learn last looked for a perspective. Self-learn will look again.")
                         if c in state.due and state.due[c] == 1
                         else Told("waiting", "Self-learn has not looked for a perspective for this one yet.")]
            held[c] = "alone" if notes[0].reason == "alone" else "waiting"
            unplaced.append({"id": c, "reason": notes[0].reason, "text": notes[0].text, "under": notes[0].under})
            notes = notes[1:]
        placing[held[c]] += 1
        notices += [{"id": c, **n._asdict()} for n in notes]
    notices += [{"id": c, **n._asdict()} for c, n in asleep if c not in state.conclusions]
    return {
        "perspectives": [{"id": p["id"], **{
            side: [told(t) for t in state.ties if t.under == p["id"] and ("stretches" if t.stretch else t.how) == side]
            for side in (*HOWS, "stretches")}} for p in view.in_order(containers["F"], order)],
        "unplaced": unplaced, "tie_notices": notices, "placing": placing,
    }
