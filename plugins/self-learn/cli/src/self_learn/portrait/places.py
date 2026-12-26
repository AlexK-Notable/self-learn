"""The one order of perspectives. A dropped perspective keeps a hidden place."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TypedDict

from .. import user_model


class Row(TypedDict):
    id: str
    fixed: bool


def ids(rows: list[Row], *, fixed: bool = False) -> list[str]:
    return [r["id"] for r in rows if not fixed or r["fixed"]]


def _in_slots(order: list[str], sequence: list[str]) -> list[str]:
    """Restore the relative order of these names, leaving other slots alone."""
    agreed = iter(i for i in sequence if i in order)
    return [next(agreed) if i in sequence else i for i in order]


def place(rows: list[Row], *, replace: dict[str, list[str]] | None = None,
          extra: Iterable[str] = (), proposed: list[str] | None = None,
          choose: bool = False, follows: dict[str, str] | None = None) -> list[Row]:
    """Insert replacements beside their sources, then fit the old places around a proposed order.

    Only a choice by the person can move fixed rows past one another. A split
    passes the mark to both parts. A merge inherits the first fixed place,
    even if an unfixed source came earlier. No source loses its own row.
    """
    changes = replace or {}
    inherited = [(i, r["fixed"]) for r in rows for i in [*changes.get(r["id"], []), r["id"]]]
    fixed = list(dict.fromkeys(i for i, kept in inherited if kept))
    marks = set(fixed)
    names = [i for i, kept in inherited if kept or i not in marks]
    before = list(dict.fromkeys([*names, *extra]))
    if proposed is None:
        return [Row(id=i, fixed=i in marks) for i in before]

    order = list(dict.fromkeys(proposed))
    if choose:
        marks.update(order, before)
        # Older readers resolve each source to its successor, then keep
        # the first occurrence. Move sources behind their chosen successor
        # together, in the order they previously occupied.
        sources: dict[str, list[str]] = {}
        for i in before:
            if (target := (follows or {}).get(i)) and target in order:
                sources.setdefault(target, []).append(i)
        order = [j for i in order for j in [i, *sources.get(i, [])]]
    else:
        # A later choice wins over the parts of the answer that contradict
        # it. Keep every other place the answer gave, including new ones.
        order = _in_slots(order, fixed)

    previous = None
    for i in before:
        if i not in order:
            at = order.index(previous) + 1 if previous else 0
            if not choose and i in marks:
                # The neighbor may itself have moved across a fixed place.
                n = fixed.index(i)
                at = max([at, *(order.index(j) + 1 for j in fixed[:n] if j in order)])
                at = min([at, *(order.index(j) for j in fixed[n + 1:] if j in order)])
            order.insert(at, i)
        previous = i
    return [Row(id=i, fixed=i in marks) for i in order]


def read(doc: dict, successors: dict[str, str]) -> list[Row]:
    """Combine saved ids and marks, also for old discussion snapshots.
    A missing successor inherits once. When both ids already have places,
    the hidden predecessor must never pull its successor back to it."""
    order = doc.get("order") or []
    if order and isinstance(order[0], dict):
        rows = [Row(id=r["id"], fixed=bool(r.get("fixed"))) for r in order if isinstance(r, dict) and isinstance(r.get("id"), str)]
    else:
        order = [i for i in order if isinstance(i, str)]
        chosen = [Row(id=i, fixed=True) for i in doc.get("order_kept") or [] if isinstance(i, str)]
        # An old job may have updated only the display list.
        kept = set(ids(chosen))
        heirs = {i: [j] for i, j in _next_rows(successors, kept | set(order)).items()
                 if i not in order and j in order and j not in kept}
        rows = place(place(chosen, replace=heirs), proposed=order)
    present = set(ids(rows))
    return place(rows, replace={i: [j] for i, j in _next_rows(successors, present).items() if j not in present})


def _next_rows(successors: dict[str, str], present: set[str]) -> dict[str, str]:
    """Follow a chain only up to the next saved row. That row, wherever
    the person moved it, places the next wording in turn."""
    found = {}
    for i in present.intersection(successors):
        j = successors[i]
        while j not in present and j in successors:
            j = successors[j]
        found[i] = j
    return found


def successors(containers: dict[str, list[dict]]) -> dict[str, str]:
    principles = {e["id"] for e in containers["F"] if e["status"] == "CURRENT"}
    # became excludes cycles and chains ending outside the standing
    # perspectives. Retain each hop so a snapshot can stop at its own rows.
    live = {i for i, j in user_model.became(containers).items() if j in principles}
    return {e["id"]: user_model.went_into(e) for entries in containers.values() for e in entries if e["id"] in live}


def current(doc: dict, containers: dict[str, list[dict]]) -> list[Row]:
    """Follow the surviving principles and include implicit file order."""
    principles = [e["id"] for e in containers["F"] if e["status"] == "CURRENT"]
    return place(read(doc, successors(containers)), extra=principles)


def unapply(current: list[Row], before: list[Row], after: list[Row],
            restored: dict[str, list[str]], principles: list[dict]) -> tuple[list[Row], bool]:
    """Return the rows after undo and whether a later order had to stand.
    Compare only the rows and marks the draft actually saved. A join can
    still sit beside a source that no longer points to it after a put-back."""
    prior = ids(before)
    # A merge can restore several names. Use their original order, not JSON key order.
    for group in restored.values():
        group.sort(key=lambda i: prior.index(i) if i in prior else len(prior))
    known = set(ids(after))
    if [row for row in current if row["id"] in known] != after:
        # Keep a later order. Older drafts did not leave hidden source rows.
        return place(current, replace={i: [i, *group] for i, group in restored.items()}), True
    # Restore only the slots the draft knew. Even a reword whose source
    # came back keeps the source's pre-draft mark. Its forward link is
    # gone by then, but the new wording still records what it rewrote.
    result = place(before, proposed=_in_slots(ids(current), prior))
    fixed = set(ids(before, fixed=True))
    fixed.update(made for made, group in restored.items() if fixed.intersection(group))
    # A replacement included in the restored order already inherited its mark.
    later_marks = set(ids(current, fixed=True)) - known - set(prior)
    for e in principles:  # entries are appended in creation order
        if e["id"] in later_marks and (not e.get("rewrote") or e["rewrote"] in fixed):
            fixed.add(e["id"])
    return [Row(id=i, fixed=i in fixed) for i in ids(result)], False
