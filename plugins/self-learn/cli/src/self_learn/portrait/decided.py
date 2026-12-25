"""What a decision was about and what was decided, as a sentence (S-264).

The case file gives the lessons, the outcome, and what became of each line of
its sheet. Where a lesson went is in the run's record or, for a move between
projects, in the lesson's own history, both under the case's id. Nothing is
taken from where the lesson is today, which a later decision may have changed,
and nothing is said to be done that no receipt shows: what the records leave
open, the sentence leaves out or calls a decision."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from .. import attention, cases, effects, execution_evidence, record_page
from .. import attention_packet as packet

#: What each outcome did, done and as a plan: ``{}`` is the lesson.
_DID = {
    "route": ("put {} to use", "put {} to use"),
    "rehome": ("moved {} to another place", "move {} to another place"),
    "revise": ("reworded {}", "reword {}"),
    "replaced": ("replaced {} with a new version", "replace {} with a new version"),
    "reject": ("turned down {}", "turn down {}"),
    "retire": ("retired {}", "retire {}"),
    "defer": ("left {} for later", "leave {} for later"),
}
#: Outcomes that are carried out by being written down.
_STANDS = {"parked": "left {} for the weekly check", "no-action": "looked at {} and left it as it was"}
#: The sheet lines that carry an outcome out, where they have another name.
_LINES = {"replaced": ("replace", "restate", "supersede"), "rehome": ("rehome", "rescope")}
#: What the lines of a decision that kept a lesson did with it.
_KEPT = {
    "note": ("added a note to {}", "add a note to {}"),
    "premises": ("wrote down what {} rests on", "write down what {} rests on"),
    "confirm-held": ("confirmed that {} still holds", "confirm that {} still holds"),
    "confirm-recurrence": ("confirmed that the problem behind {} came up again",
                           "confirm that the problem behind {} came up again"),
    "dismiss-suspect": ("set aside a suspected repeat of the problem behind {}",
                        "set aside a suspected repeat of the problem behind {}"),
}
_ANY = ("made a change to {}", "make a change to {}")
_LINE = re.compile(r"^- .* (lrn-[0-9a-f]{8}) (\S+) → ([a-z-]+)")
_UNTITLED = "a lesson whose title is unavailable"

_runs: dict[str, tuple[int, dict]] = {}
_lessons: dict[str, tuple[int, dict]] = {}


def facts(text: str) -> dict[str, Any]:
    """What a case file says about its decision, or ``{}`` when it cannot be
    read."""
    try:
        header, body = cases._split_frontmatter(text)  # noqa: SLF001
        sections = cases._parse_sections(body)  # noqa: SLF001
    except (cases.CaseError, TypeError, ValueError):
        return {}
    case, outcome, lessons, run = (header.get(k) for k in ("case", "outcome", "records", "run_id"))
    if not isinstance(case, str) or not isinstance(lessons, list) or not all(
            isinstance(i, str) for i in lessons):
        return {}
    receipts = sections.get("Application", "")
    verb = packet._line_value(sections.get("Decision"), "verb")  # noqa: SLF001
    return {"case": case, "outcome": str(outcome), "lessons": list(dict.fromkeys(lessons)),
            "run": run if isinstance(run, str) else None,
            "scope": packet._line_value(sections.get("Identity and scope"), "scope") or "",  # noqa: SLF001
            "verb": "premises" if verb == "premises set" else verb,
            "lines": [m.groups() for line in receipts.splitlines() if (m := _LINE.match(line))],
            "refused": "refused before item 1" in receipts}


def _stamped(path: Path, kept: dict[str, tuple[int, dict]], read: Callable[[Path], dict]) -> dict:
    """*read* of *path*, done again only when the file has changed. What
    could not be read is tried again each time."""
    try:
        stamp = path.stat().st_mtime_ns
        found = kept.get(str(path))
        if found is None or found[0] != stamp:
            found = (stamp, read(path))
            if found[1]:
                kept[str(path)] = found
    except (OSError, ValueError, TypeError, AttributeError):
        return {}
    return found[1]


def _run(path: Path) -> dict:
    found = json.loads(path.read_text(encoding="utf-8"))
    rows = found.get("attention_effects")
    return {"effects": [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else [],
            "origins": attention._effect_cases(found)}  # noqa: SLF001


def _lesson(path: Path) -> dict:
    record = record_page._read_record(path)  # noqa: SLF001
    if record is None:
        return {}
    title = record_page.title_fields(record).get("display_title")
    return {"title": packet.redact_text(str(title)) if title else None,
            "moves": {str(h["case"]): str(h.get("to")) for h in record.history if h.get("event") == "moved" and h.get("case")}}


def _place(row: dict, scope: str) -> str | None:
    """Where a run's record says a lesson was put, in words. *scope* is the
    case's own, from the day it was decided."""
    place = row.get("placement")
    place = place if isinstance(place, dict) else {}
    head, _, rest = str(row.get("destination") or place.get("destination") or "").partition(":")
    if head == "hook":
        return "a hook"
    if head == "reference":
        return "a reference file"
    if head == "new-skill":
        return f"a new skill, {rest}" if rest else "a new skill"
    if head == "skill-md":
        return f"the {scope.partition(':')[2]} skill" if scope.startswith("skill:") else "a skill"
    return effects.placement_words(place)


def _bucket(home: Path, to: str) -> str | None:
    """A place in the ledger, as a move wrote it down, in words."""
    kind, _, name = to.partition("/")
    if kind == "user":
        return "the lessons for every project"
    if kind == "skills" and name:
        return f"the {name} skill"
    project = effects._project_name(home / to) if kind == "projects" and name else None  # noqa: SLF001
    return f"the {project} project" if project else None


def _places(home: Path, found: dict[str, Any], verbs: tuple[str, ...], lessons: dict[str, dict]) -> dict[str, str]:
    """Where this decision put each lesson, for those its records name."""
    case, out = found["case"], {}
    if found["outcome"] == "rehome":
        moves = {i: _bucket(home, x["moves"][case]) for i, x in lessons.items() if case in x.get("moves", {})}
        return {i: place for i, place in moves.items() if place}
    if found["outcome"] not in ("route", "replaced") or not found["run"]:
        return {}
    try:
        path = execution_evidence.manifest_path(home, found["run"])
    except (execution_evidence.ExecutionEvidenceError, OSError):
        return {}
    run = _stamped(path, _runs, _run)
    for i in found["lessons"]:
        # A row from before rows named their case is this one's only when no other case applied such a line.
        rows = [r for r in run.get("effects", []) if r.get("verb") in verbs and (
            r["case"] == case if r.get("case")
            else run["origins"].get((str(r.get("lesson")), str(r.get("verb")))) == {case})]
        mine = [r for r in rows if r.get("lesson") == i]
        if found["outcome"] == "replaced" and not mine:
            mine = rows  # the row of a new version names the new lesson
        where = {_place(r, found["scope"]) for r in mine}
        if len(where) == 1 and (place := next(iter(where))):
            out[i] = place
    return out


def _named(ids: list[str], lessons: dict[str, dict]) -> str:
    titles = [f'"{t}"' if (t := lessons.get(i, {}).get("title")) else None for i in ids]
    names = [f"the lesson {t}" if t else _UNTITLED for t in titles]
    if len(ids) > 2:
        return f"{names[0]} and {len(ids) - 1} others"
    if len(ids) == 2 and all(titles):
        return f"the lessons {titles[0]} and {titles[1]}"
    return " and ".join(names) if any(titles) or len(ids) == 1 else "two lessons whose titles are unavailable"


def _split(found: dict[str, Any], verbs: tuple[str, ...], about: list[str]) -> tuple[list[str], list[str], list[str]]:
    """*about* as the receipts have it for these lines: applied, not applied,
    and nothing said."""
    done, undone, unsaid = [], [], []
    for i in about:
        states = [state for lesson, verb, state in found["lines"] if lesson == i and verb in verbs]
        (done if {"applied", "already-applied"} & set(states) else undone if states or found["refused"] else unsaid).append(i)
    if found["outcome"] == "replaced" and bool(done) != bool(undone):  # merged into the lesson that has the line
        (done or undone).extend(unsaid)
        unsaid = []
    return done, undone, unsaid


def tell(home: Path, found: dict[str, Any], paths: dict[str, Path]) -> dict[str, Any]:
    """``about`` (the lesson's title), ``decided`` (words that follow
    "self-learn", or None when the case does not say) and ``carried_out``
    (None when that is not recorded, or true of a part only). *paths* is where
    each lesson's file is."""
    outcome, ids = str(found.get("outcome")), found.get("lessons")
    if not ids or outcome not in (*_DID, *_STANDS):
        return {"about": None, "decided": None, "carried_out": None}
    lessons = {i: _stamped(paths[i], _lessons, _lesson) for i in ids if i in paths}
    about = next((x["title"] for x in lessons.values() if x.get("title")), None)
    acts: list[tuple[tuple[str, str], tuple[str, ...], list[str]]] = []
    if outcome in _DID:
        acts.append((_DID[outcome], _LINES.get(outcome, (outcome,)), ids))
    elif outcome == "no-action":
        meant = str(found["verb"])
        given: list[str] = list(dict.fromkeys(line[1] for line in found["lines"]))
        if meant in _KEPT:
            acts.append((_KEPT[meant], (meant,), ids))
        if meant not in _KEPT or meant not in given:
            of: dict[str, str] = {line: name for name, lines in _LINES.items() for line in lines}
            acts += [(_KEPT.get(v) or _DID.get(of.get(v, v)) or _ANY, (v,),
                      [i for i in ids if any(x[0] == i and x[1] == v for x in found["lines"])]) for v in given if v != meant]
    if not any(on for _words, _verbs, on in acts):
        return {"about": about, "decided": _STANDS[outcome].format(_named(ids, lessons)), "carried_out": None}

    said, results = [], set()
    for (past, plan), verbs, on in acts:
        done, undone, unsaid = _split(found, verbs, on)
        places = _places(home, found, verbs, lessons)
        for place in dict.fromkeys(places.get(i) for i in done):
            name = _named([i for i in done if places.get(i) == place], lessons)
            if place is None:
                said.append(past.format(name))
            elif outcome == "replaced":
                said.append(f"{past.format(name)}, in {place}")
            else:
                said.append(f"put {name} into {place}" if outcome == "route" else f"moved {name} to {place}")
        if undone:
            said.append(f"decided to {plan.format(_named(undone, lessons))}, but that was not carried out")
        if unsaid:
            said.append(f"decided to {plan.format(_named(unsaid, lessons))}")
        results |= {True} if done else set()
        results |= {False} if undone else set()
        results |= {None} if unsaid else set()
    return {"about": about, "decided": "; ".join(said), "carried_out": results.pop() if len(results) == 1 else None}


def where_lessons_are(home: Path) -> dict[str, Path]:
    return attention._lesson_paths(home)  # noqa: SLF001
