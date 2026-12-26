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
          extra: Iterable[str] = (), proposed: list[str] | None = None, choose: bool = False) -> list[Row]:
    """Substitute in place, then fit the old places around a proposed order.

    Only a choice by the person can move fixed rows past one another. A split
    passes the mark to both parts. A merge inherits the first fixed place,
    even if an unfixed source came earlier. Empty substitutions undo additions.
    """
    changes = replace or {}
    inherited = [(i, r["fixed"]) for r in rows for i in changes.get(r["id"], [r["id"]])]
    fixed = list(dict.fromkeys(i for i, kept in inherited if kept))
    marks = set(fixed)
    names = [i for i, kept in inherited if kept or i not in marks]
    before = list(dict.fromkeys([*names, *extra]))
    if proposed is None:
        return [Row(id=i, fixed=i in marks) for i in before]

    order = list(dict.fromkeys(proposed))
    if choose:
        marks.update(order)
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
    """Also read old discussion snapshots. The chosen order takes precedence
    if the two lists disagreed. Follow a replacement before comparing them."""
    order = doc.get("order") or []
    if order and isinstance(order[0], dict):
        rows = [Row(id=r["id"], fixed=bool(r.get("fixed"))) for r in order if isinstance(r, dict) and isinstance(r.get("id"), str)]
        return place(rows, replace={i: [j] for i, j in successors.items()})
    chosen = [Row(id=successors.get(i, i), fixed=True) for i in doc.get("order_kept") or [] if isinstance(i, str)]
    return place(chosen, proposed=[successors.get(i, i) for i in order if isinstance(i, str)])


def current(doc: dict, containers: dict[str, list[dict]]) -> list[Row]:
    """Follow the surviving principles and include implicit file order."""
    principles = [e["id"] for e in containers["F"] if e["status"] == "CURRENT"]
    successors = {i: j for i, j in user_model.became(containers).items() if j in principles}
    return place(read(doc, successors), extra=principles)


def unapply(current: list[Row], before: list[Row], after: list[Row], restored: dict[str, list[str]]) -> list[Row]:
    """Take back a draft in today's names. Compare its rows only, so adding
    a new perspective need not keep an order the person is undoing."""
    prior = ids(before)
    # A merge can restore several names. Use their original order, not JSON key order.
    for group in restored.values():
        group.sort(key=lambda i: prior.index(i) if i in prior else len(prior))
    later = place(current, replace=restored)
    known = set(ids(after))
    if [r for r in current if r["id"] in known] != after or ids(current, fixed=True) != ids(after, fixed=True):
        return later  # someone moved them again
    return place(before, proposed=_in_slots(ids(later), prior))
