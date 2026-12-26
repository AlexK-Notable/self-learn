"""The model as agents read it (the steward's and overseer's inputs)."""

from __future__ import annotations

import json
from collections.abc import Collection
from pathlib import Path
from typing import Any

from .. import user_model
from . import moments, places

#: What a belief is about. Closed, so the page can group them.
SUBJECTS = {
    "agents": "Working with agents",
    "talk": "How you like to be spoken to",
    "quality": "What good work looks like to you",
    "risk": "Money, privacy and risk",
    "attention": "Your time and attention",
    "machine": "Your machines and tools",
    "taste": "Taste",
    "person": "You, generally",
}

HOW_TO_USE = """\
This is what is known about the one person you act for. Decide as they would, which is not the same
as applying a rule that mentions the subject. It is written to them, so "you" below means that person.

- Ask what they would want here, and why. The reasons and the limits matter more than the titles.
- Their own words come first, and newer words come before older ones.
- Principles are in order: when two pull apart the earlier usually wins, unless an entry says what
  it gives way to. The situation in front of you can still outweigh the order; say so when it does.
- Look at how much stands behind an entry, and how predictions that went by it came out. One remark on a bad evening is not a way of life, and
  "not yet seen by them" means it is our reading, which they may not recognise.
- People change and contradict themselves. Where the record is split, or marked unsure, take the
  course that is easiest for them to undo, and say plainly in your reasons that you were unsure.
- Nothing here asks you to check with them more often. When it does not settle a question, use your
  judgement and report what you did.
- In your reasons, name the entry you leaned on (its um- id, in `dependencies.user_model`) and say
  in a few words how it applies. Do not cite one that did not change your mind."""


def portrait_path(home: Path) -> Path:
    return home / "user-portrait.json"


def portrait(home: Path) -> dict[str, Any]:
    try:
        found = json.loads(portrait_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(found, dict):
        return {}
    order = found.get("order") or []
    if "order_kept" in found or (order and isinstance(order[0], str)):
        # Either legacy list can still name a predecessor. Resolve both
        # before matching the choices to the displayed places.
        found["order"] = places.current(found, user_model.show(home)["containers"])
        found.pop("order_kept", None)
    return found


def stored(doc: dict) -> dict:
    """Older jobs read ids. Derive both lists from the same rows on every write."""
    rows = doc.get("order") or []
    return {**doc, "order": places.ids(rows), "order_kept": places.ids(rows, fixed=True)}


def render(doc: dict) -> str:
    return json.dumps(stored(doc), ensure_ascii=False, indent=1) + "\n"


def readable(question: Any) -> bool:
    """Whoever writes the list of questions back leaves one that is not as it was."""
    return isinstance(question, dict) and isinstance(question.get("text"), str) and bool(question["text"].strip())


def questions(doc: dict) -> list[dict]:
    """The waiting questions that can be read. A place in the list is a place
    among these, for the page and for whoever opens a conversation from it."""
    return [u for u in doc.get("unsure") or [] if readable(u)]


def paragraphs(doc: dict) -> list[str]:
    """The paragraphs of the portrait that can be read, counted the same way."""
    return [p for p in doc.get("portrait") or [] if isinstance(p, str) and p.strip()]


def in_order(principles: list[dict], order: list[str]) -> list[dict]:
    """The CURRENT principles, the distiller's order first."""
    place = {entry_id: n for n, entry_id in enumerate(order)}
    held = [e for e in principles if e.get("status") == "CURRENT"]
    return sorted(held, key=lambda e: place.get(e["id"], len(place)))


def _evidence(entry: dict, known: dict[str, dict], show: int) -> list[str]:
    lines: list[str] = []
    for key, label in (("moments", "e.g."), ("against", "but")) if show else ():
        rows = [known[m] for m in entry.get(key) or [] if m in known]
        for m in rows[-show:]:
            words = f'"{m["quote"]}"' if m.get("quote") else f"chose: {m.get('picked')}"
            lines.append(f"    {label} {str(m.get('at'))[:10]}, {m.get('project')}"
                         + (f", {m['mood']}" if m.get("mood") not in (None, "plain") else "")
                         + f": {words} ({m.get('situation')})")
    return lines


def standing(containers: dict[str, list[dict]]) -> set[str]:
    return {e["id"] for entries in containers.values() for e in entries if e.get("status") == "CURRENT"}


def entry_text(entry: dict, known: dict[str, dict], stands: Collection[str], *, show: int = 1, record: str = "") -> str:
    """One entry with its reason, its limits and what stands behind it. Of what
    it gives way to, only what *stands*: nobody can weigh it against a dropped
    line. *record* is how the predictions that went by it came out."""
    seen = ("" if entry.get("source") == "own-words"
            else "they have confirmed this" if entry.get("confirmed_at")
            else "not yet seen by them" if entry.get("provisional") is not False else "shown to them")
    lines = [f"{entry['id']}@r{entry['r']}  {entry['title']}", f"    why: {entry.get('because')}"]
    if entry.get("limits"):
        lines.append(f"    limits: {entry['limits']}")
    if entry.get("conditions"):
        lines.append(f"    holds while: {', '.join(entry['conditions'])}")
    if ways := [i for i in entry.get("yields_to") or [] if i in stands]:
        lines.append(f"    gives way to: {', '.join(ways)}")
    lines.append(f"    behind it: {moments.strength(entry, known, 'they')}" + f" Held since {entry.get('held_since')}."
                 + (f" {record}" if record else "") + (f" ({seen})" if seen else ""))
    return "\n".join(lines + _evidence(entry, known, show))


#: Questions shown at most, the newest, and how much of each.
QUESTIONS, QUESTION_CHARS = 20, 300


def for_agents(home: Path, *, predictions: bool = True) -> str:
    """The whole model as one text. Raises when the store cannot be read;
    the caller says so in the prompt instead of going without silently.
    Without *predictions*, nothing that came of testing or using it."""
    containers = user_model.show(home)["containers"]
    known = moments.load(home).moments
    doc = portrait(home)
    from . import foresight, misses, outcomes  # they build on this module

    gone_by = misses.by_line(foresight.rows(home)) if predictions else {}
    used = outcomes.by_line(home) if predictions else {}

    def record(entry_id: str) -> str:
        return " ".join(filter(None, (misses.record(gone_by.get(entry_id, [])), outcomes.record(used.get(entry_id, [])))))

    def held(letters: str) -> list[dict]:
        return [e for c in letters for e in containers.get(c, []) if e.get("status") == "CURRENT"]

    stands, parts = standing(containers), [HOW_TO_USE]
    if prose := paragraphs(doc):
        parts.append("WHO THEY ARE (written to them)\n" + "\n\n".join(prose))
    for title, entries, show in (
        ("IN THEIR OWN WORDS", held("A"), 1),
        ("FACTS ABOUT THEIR SETUP, FROM THEM", held("E"), 1),
        ("HOW THEY DECIDE, most important first", in_order(containers.get("F", []), places.ids(doc.get("order") or [])), 2),
        ("WHAT ELSE HAS BEEN NOTICED", held("BCD"), 1),
    ):
        if entries:
            parts.append(title + "\n" + "\n\n".join(entry_text(e, known, stands, show=show, record=record(e["id"])) for e in entries))
    if unsure := [u["text"] for u in questions(doc) if predictions or not u.get("misses")]:
        parts.append("NOT SURE\n" + "\n".join(
            f"- {t if len(t) <= QUESTION_CHARS else t[:QUESTION_CHARS].rstrip() + '...'}" for t in unsure[-QUESTIONS:])
            + (f"\n({len(unsure) - QUESTIONS:,} more are not shown.)" if len(unsure) > QUESTIONS else ""))
    titles = [e["title"] for c in containers.values() for e in c if e["status"] == "CURRENT"]
    gone = [e for c in containers.values() for e in c if e.get("status") == "LAPSED"
            and not str(e.get("changed_condition")).startswith("consolidated-into:")
            and not any(user_model.reads_the_same(e["title"], t) for t in titles)]
    if gone:
        parts.append("NO LONGER HELD (do not act on these)\n" + "\n".join(
            f"{e['id']}@r{e['r']}  {e['title']}: {e.get('changed_condition')}" for e in gone[-20:]))
    return "\n\n".join(parts) if len(parts) > 1 else "(nothing is known about them yet)"
