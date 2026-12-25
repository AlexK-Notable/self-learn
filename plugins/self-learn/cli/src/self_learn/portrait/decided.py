"""What a decision was about and what was decided, as a sentence (S-264).

The case file gives the lesson, the outcome and whether it was carried out.
Where a lesson went is in the run's record or, for a move between projects, in
the lesson's own history, both under the case's id. Nothing is taken from where the lesson is
today, which a later decision may have changed: when neither says, the
sentence leaves the place out."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .. import attention, cases, effects, record_page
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
    "parked": ("left {} for the weekly check", "leave {} for the weekly check"),
    "no-action": ("looked at {} and left it as it was", "leave {} as it was"),
}
#: What a decision that kept a lesson did with it, by the case's own verb.
_KEPT = {
    "note": ("added a note to {}", "add a note to {}"),
    "premises": ("wrote down what {} rests on", "write down what {} rests on"),
    "premises set": ("wrote down what {} rests on", "write down what {} rests on"),
    "confirm-held": ("confirmed that {} still holds", "confirm that {} still holds"),
    "confirm-recurrence": ("confirmed that the problem behind {} came up again",
                           "confirm that the problem behind {} came up again"),
    "dismiss-suspect": ("set aside a suspected repeat of the problem behind {}",
                        "set aside a suspected repeat of the problem behind {}"),
}

#: The sheet lines that carry an outcome out, where they have another name.
_LINES = {"replaced": ("replace", "restate", "supersede"), "rehome": ("rehome", "rescope")}
_LINE = re.compile(r"^- .* (\S+) → ([a-z-]+)")

_runs: dict[str, tuple[int, dict]] = {}
_lessons: dict[str, tuple[int, dict]] = {}


def facts(text: str) -> dict[str, Any]:
    """What a case file says about its decision, or ``{}`` when it cannot be
    read."""
    try:
        header, body = cases._split_frontmatter(text)  # noqa: SLF001
        sections = cases._parse_sections(body)  # noqa: SLF001
    except cases.CaseError:
        return {}
    outcome = str(header.get("outcome"))
    lines = [m.groups() for line in sections.get("Application", "").splitlines() if (m := _LINE.match(line))]
    lines = [x for x in lines if x[0] in _LINES.get(outcome, (outcome,))] or lines
    done = any(state in ("applied", "already-applied") for _verb, state in lines) if lines else (
        False if "refused before item 1" in sections.get("Application", "") else None)
    return {"case": header.get("case"), "carried_out": done, "run": header.get("run_id"), "outcome": outcome,
            "lessons": [r for r in header.get("records") or [] if isinstance(r, str)],
            "verb": packet._line_value(sections.get("Decision"), "verb")}  # noqa: SLF001


def _stamped(path: Path, kept: dict[str, tuple[int, dict]], read: Any) -> dict:
    """*read* of *path*, done again only when the file has changed."""
    try:
        stamp = path.stat().st_mtime_ns
        found = kept.get(str(path))
        if found is None or found[0] != stamp:
            found = kept[str(path)] = (stamp, read(path))
    except (OSError, ValueError):
        return {}
    return found[1]


def _run(path: Path) -> dict:
    found = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(found, dict):
        return {}
    rows = found.get("attention_effects")
    return {"effects": [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []}


def _lesson(path: Path) -> dict:
    record = record_page._read_record(path)  # noqa: SLF001
    if record is None:
        return {}
    title = record_page.title_fields(record).get("display_title")
    return {"title": packet.redact_text(title) if title else None, "scope": record.scope,
            "moves": {h["case"]: str(h.get("to")) for h in record.history if h.get("event") == "moved" and h.get("case")}}


def _place(row: dict, lesson: dict) -> str | None:
    """Where a run's record says a lesson was put, in words."""
    place = row.get("placement")
    place = place if isinstance(place, dict) else {}
    head, _, rest = str(row.get("destination") or place.get("destination") or "").partition(":")
    scope = str(lesson.get("scope") or "")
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


def _named(titles: list[str]) -> str:
    if not titles:
        return "a lesson that is no longer kept"
    if len(titles) == 1:
        return f'the lesson "{titles[0]}"'
    if len(titles) == 2:
        return f'the lessons "{titles[0]}" and "{titles[1]}"'
    return f'the lesson "{titles[0]}" and {len(titles) - 1} others'


def tell(home: Path, found: dict[str, Any], paths: dict[str, Path]) -> dict[str, Any]:
    """``about`` (the lesson's title), ``decided`` (a sentence that follows
    "self-learn", or None when the case does not say) and ``carried_out``
    (None when the case has no word on it). *paths* is where each lesson's
    file is."""
    outcome = str(found.get("outcome"))
    words = _DID.get(outcome)
    if words is None:
        return {"about": None, "decided": None, "carried_out": None}
    lessons = {i: _stamped(paths[i], _lessons, _lesson) for i in found["lessons"] if i in paths}
    titles = [str(x["title"]) for x in lessons.values() if x.get("title")]
    run = _stamped(home / "cases" / "runs" / f"{found['run']}.json", _runs, _run) if found.get("run") else {}
    case = found["case"]
    where: set[str | None] = set()
    if outcome == "no-action":
        words = _KEPT.get(str(found.get("verb")), words)
    elif outcome == "rehome":
        where = {_bucket(home, x["moves"][case]) for x in lessons.values() if case in x.get("moves", {})}
        words = ("moved {} to", "move {} to") if where and None not in where and len(where) == 1 else words
    elif outcome in ("route", "replaced"):
        verb = "route" if outcome == "route" else "replace"
        rows = [r for r in run.get("effects", []) if r.get("verb") == verb and (
            r["case"] == case if r.get("case") else r.get("lesson") in found["lessons"])]
        where = {_place(r, lessons.get(str(r.get("lesson")), {})) for r in rows}
        if outcome == "route" and where and None not in where and len(where) == 1:
            words = ("put {} into", "put {} into")
    place = next(iter(where)) if len(where) == 1 else None
    done = found["carried_out"]
    planned = done is False or (done is None and outcome not in ("no-action", "parked"))
    text = words[planned].format(_named(titles))
    if place:
        text += f", in {place}" if outcome == "replaced" else f" {place}"
    if planned:
        text = f"decided to {text}" + (", but that was not carried out" if done is False else "")
    return {"about": titles[0] if titles else None, "decided": text, "carried_out": done}


def where_lessons_are(home: Path) -> dict[str, Path]:
    return attention._lesson_paths(home)  # noqa: SLF001
