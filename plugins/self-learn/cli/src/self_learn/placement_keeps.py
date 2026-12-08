"""placement_keeps.py — a kept placement holds until something it was kept on changes (S-HC-B1, S-HC-B2).

Two placement premises judge a lesson's CONTENT against something else,
not whether its placement works:

* ``@canon`` (S-148): text the user wrote by hand in their own instruction
  files resembles the lesson; the steward decides whether that text covers
  it.
* ``@budget`` (S-147): the lesson's line in the user's always-loaded
  ``CLAUDE.md`` is ranked past the word budget; the steward decides whether
  it moves somewhere cheaper or stays.

Before this module, a decision to KEEP such a lesson was recorded only as a
decided input version in the steward's committed run record. The daily
sweep went on deriving the same failing fact (``@canon`` for the 21 days a
change stays active, ``@budget`` for as long as the file stayed over), so:
the overseer's health packet listed the kept pair as a failing placement
every week (and read it as "the check will ask again"); any later move of
another placement premise of the lesson made a new combined input that
carried the kept pair back to the steward; and ``@budget``'s failing value
changed with the calendar month, so a line kept on the 30th was asked about
again on the 3rd with nothing changed (live: lrn-fefa56c1, case-8f64d5bc
then case-b4b4b1c3).

Here a keep is read from the same committed run records (no new store): an
APPLIED steward decision of a ``premise-moved`` input whose case kept the
lesson where it is (:data:`KEEP_OUTCOMES`). The sweep then reports the
premise as holding ("kept by <case>") for as long as the keep STANDS:

* ``@canon``: the same hand-written change (its short hash) and the same
  lesson text (a short hash of the lesson's body). Either side changing is
  a new question. A keep of one change never covers another.
* ``@budget``: the newest keep only, while the budget is the same, the
  lesson is still the placement that was kept (``routing.routed_at``), its
  line in the file is the same text, and the lesson lines of the file hold
  no more words than when it was kept. A new cheaper destination appearing
  is not something the code can observe; the overseer is handed each kept
  line once instead (``overseer.health.user_always_loaded_budget``).

When a keep no longer stands, the failing value carries ``:after:<case>``,
so the new failure is a new input version even when the plain value is one
the steward decided before.

Run records written before this module carry no structured ``marks`` on
their movers; :func:`marks_of` reads the same facts from the mover's
``now`` text (``change:<hash>``; ``<total> of <budget> words; this line
<n> words``) and its ``basis``. What those cannot tell (the lesson's text
hash, the line's text hash) is taken as unchanged.

Nothing here calls a model or writes anything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

__all__ = [
    "KEEP_OUTCOMES",
    "KEPT_PREMISES",
    "Keep",
    "budget_marks",
    "canon_marks",
    "keeps",
    "kept_since",
    "marks_of",
    "short_sha",
    "standing",
    "why_not",
]

#: The placement premises a keep is remembered for.
KEPT_PREMISES = ("@canon", "@budget")
#: Case outcomes that leave the lesson placed with the words it had: kept
#: where it is (``no-action``, a note), or moved elsewhere as it is
#: (``route``, a reroute). A ``replaced`` / ``retire`` / ``reject`` outcome
#: made the lesson something else or took it away; a park decides nothing.
KEEP_OUTCOMES = frozenset({"no-action", "route"})

_CHANGE_RE = re.compile(r"change:([0-9a-f]{6,64})")
_BUDGET_RE = re.compile(r"(\d+) of (\d+) words; this line (\d+) words")


def short_sha(text: str) -> str:
    """12 hex of sha256: enough to tell texts apart, short enough for a
    committed run record (the secret scan's hex rule)."""
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def canon_marks(change_sha: str, lesson_body: str) -> dict[str, str]:
    """What an ``@canon`` fact is about: the change and the lesson's text."""
    return {"change": str(change_sha), "lesson": short_sha(str(lesson_body or ""))}


def budget_marks(
    *, budget: int, total: int, words: int, line: str, placed: object
) -> dict[str, str]:
    """What an ``@budget`` fact is about: the budget, the file's lesson
    words, the line's words and text, and the placement (``routed_at``)."""
    return {
        "budget": str(budget), "total": str(total), "words": str(words),
        "line": short_sha(line), "placed": str(placed or ""),
    }


@dataclass(frozen=True)
class Keep:
    """One steward decision that kept a lesson on a content premise."""

    record_id: str
    premise_id: str
    case: str
    at: str
    marks: Mapping[str, str] = field(default_factory=dict)


def marks_of(item: Mapping[str, Any]) -> dict[str, str]:
    """A mover's marks: the structured ``marks`` the sweep records since
    S-HC-B1, else what its ``now`` text and ``basis`` say (older run
    records). Missing facts are simply absent."""
    marks = item.get("marks")
    if isinstance(marks, Mapping) and marks:
        return {str(k): str(v) for k, v in marks.items()}
    out: dict[str, str] = {}
    now = str(item.get("now") or "")
    if item.get("premise") == "@canon":
        found = _CHANGE_RE.search(now)
        if found:
            out["change"] = found.group(1)
    elif item.get("premise") == "@budget":
        found = _BUDGET_RE.search(now)
        if found:
            out.update(total=found.group(1), budget=found.group(2), words=found.group(3))
        basis = str(item.get("basis") or "")
        if basis.startswith("routed:"):
            out["placed"] = basis[len("routed:"):]
    return out


def _case_outcome(recipe: object) -> str | None:
    """The outcome a committed case recipe names (its staged YAML)."""
    text = recipe.get("case") if isinstance(recipe, Mapping) else None
    if not isinstance(text, str):
        return None
    try:
        from ruamel.yaml import YAML

        data = YAML(typ="safe").load(text)
    except Exception:  # noqa: BLE001 -- an unreadable recipe keeps nothing
        return None
    outcome = data.get("outcome") if isinstance(data, Mapping) else None
    return str(outcome) if outcome is not None else None


def _input_rows(manifest: Mapping, packet: Mapping) -> list[Mapping]:
    rows = [r for r in (packet.get("inputs") or []) if isinstance(r, Mapping)]
    return rows or [r for r in (manifest.get("inputs") or []) if isinstance(r, Mapping)]


def keeps(
    home: Path | str, *, manifests: Iterable[Mapping] | None = None
) -> dict[tuple[str, str], list[Keep]]:
    """``(record id, premise id) -> [Keep, ...]``, oldest first, from the
    committed steward run records (*manifests*, else read at the ledger's
    HEAD). A keep is an ``applied`` disposition of a ``premise-moved``
    input carrying a ``@canon`` or ``@budget`` mover, whose case outcome is
    one of :data:`KEEP_OUTCOMES`."""
    if manifests is None:
        from . import steward  # late: steward is a large module

        manifests = steward.committed_manifests(Path(home))
    out: dict[tuple[str, str], list[Keep]] = {}
    for manifest in manifests:
        if not isinstance(manifest, Mapping):
            continue
        recipes = manifest.get("cases") or {}
        at = str(manifest.get("started_at") or "")
        for packet in manifest.get("packets") or []:
            if not isinstance(packet, Mapping):
                continue
            rows = {
                (str(r.get("record")), str(r.get("version"))): r for r in _input_rows(manifest, packet)
            }
            for rid, disposition in (packet.get("dispositions") or {}).items():
                if not isinstance(disposition, Mapping) or disposition.get("state") != "applied":
                    continue
                row = rows.get((str(rid), str(disposition.get("input_version"))))
                if row is None or row.get("kind") != "premise-moved":
                    continue
                movers = [
                    m for m in row.get("moved") or []
                    if isinstance(m, Mapping) and m.get("source") == "placement"
                    and m.get("premise") in KEPT_PREMISES
                ]
                if not movers:
                    continue
                case = str(disposition.get("case") or "")
                if _case_outcome(recipes.get(case) if isinstance(recipes, Mapping) else None) not in KEEP_OUTCOMES:
                    continue
                for mover in movers:
                    pid = str(mover.get("premise"))
                    out.setdefault((str(rid), pid), []).append(
                        Keep(str(rid), pid, case, at, marks_of(mover))
                    )
    for found in out.values():
        found.sort(key=lambda keep: keep.at)
    return out


def _stands(keep: Keep, marks: Mapping[str, str]) -> bool:
    kept = keep.marks
    if keep.premise_id == "@canon":
        if not kept.get("change") or kept.get("change") != marks.get("change"):
            return False
        return not kept.get("lesson") or kept.get("lesson") == marks.get("lesson")
    if keep.premise_id == "@budget":
        if not kept.get("budget") or kept.get("budget") != marks.get("budget"):
            return False
        if kept.get("placed") and kept.get("placed") != marks.get("placed"):
            return False
        if kept.get("line"):
            if kept.get("line") != marks.get("line"):
                return False
        elif kept.get("words") != marks.get("words"):
            return False
        try:
            return int(marks.get("total", "")) <= int(kept.get("total", ""))
        except ValueError:
            return False
    return False


def standing(found: list[Keep], premise_id: str, marks: Mapping[str, str]) -> Keep | None:
    """The keep that still covers a fact with *marks*, or ``None``. Any
    ``@canon`` keep of this same pair; only the NEWEST ``@budget`` keep (it
    is the line's latest verdict, and the word count it was made at is the
    ratchet)."""
    if not found or not marks:
        return None
    if premise_id == "@budget":
        return found[-1] if _stands(found[-1], marks) else None
    return next((keep for keep in reversed(found) if _stands(keep, marks)), None)


def why_not(keep: Keep, marks: Mapping[str, str]) -> str:
    """In words, what changed since *keep* (for the brief and the sweep's
    detail)."""
    kept = keep.marks
    if keep.premise_id == "@canon":
        if kept.get("change") != marks.get("change"):
            return f"the user's hand-written text is a different change from the one {keep.case} kept it against"
        return f"the lesson's text changed since {keep.case} kept it"
    if kept.get("budget") != marks.get("budget"):
        return f"the budget changed since {keep.case} kept it ({kept.get('budget')} then)"
    if kept.get("placed") and kept.get("placed") != marks.get("placed"):
        return f"the lesson was placed again since {keep.case} kept it"
    if (kept.get("line") and kept.get("line") != marks.get("line")) or (
        not kept.get("line") and kept.get("words") != marks.get("words")
    ):
        return f"its line changed since {keep.case} kept it"
    return (
        f"the lesson lines grew from {kept.get('total')} to {marks.get('total')} words since "
        f"{keep.case} kept it"
    )


def kept_since(
    home: Path | str, since: str, *, premise_id: str = "@budget",
    manifests: Iterable[Mapping] | None = None,
) -> list[Keep]:
    """The newest keep of each lesson on *premise_id* made after *since*
    (an ISO time; ``""`` for all), oldest first: what the overseer is handed
    once, in the week after the steward kept it."""
    found = keeps(home, manifests=manifests)
    out = [
        rows[-1] for (rid, pid), rows in found.items()
        if pid == premise_id and rows and rows[-1].at > since
    ]
    return sorted(out, key=lambda keep: (keep.at, keep.record_id))
