"""``self-learn batch`` — apply a decision sheet in one locked run
(U-verbs §3.3/§4.4). The review skill's apply path; no review session
ever hand-writes another bash script (S-54).

Public surface:

    load_sheet(path, *, home=None) -> Sheet  # BAT1: validated WHOLE, or raises
    classify(home, item, *, actor="human", hook_activation=False) -> bool
        # True iff already-applied (§3.3b); the two keyword-only params
        # matter only for a route item resolving to `hook` (fold r1, F4)
    run(home, items, *, no_push=False, actor="human",
        hook_activation=False) -> BatchResult
    dry_run(home, items, *, actor="human",
            hook_activation=False) -> DryRunResult
    write_receipt(home, result, sheet_name, *, no_push=False) -> dict | None

``run`` holds the sentinel ONCE (the owning hold), dispatches each item to
the SAME ``verbs.*`` function the CLI dispatches to (``no_push=True``,
inside that verb's own ``_ledger_write`` span), classifies
already-applied items as a STATE READ and skips them without calling the
verb, stops on the first ledger-level failure (5/6/7), flushes exactly
once through ``cli._mutating_epilogue`` (§3.3c — the ONE remaining call
site), and pushes once at the end. ``actor``/``hook_activation`` (O-2b,
13 §7.4) are set by the overseer's own runner call, never by sheet text
or a CLI flag — see :func:`_dispatch`'s own docstring for exactly what
each does. ``write_receipt`` (O-2b) is the case-receipt extraction: the
block ``cli._cmd_batch`` used to build inline, now a plain function any
caller (the CLI, or O-3's own runner) can call after ``run`` returns.
"""

from __future__ import annotations

import hashlib
import sys
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

from ruamel.yaml import YAML

from . import cases, execution_evidence, gitops, intents, sentinel, verbs
from .cases import CASE_ID_RE
from .compilers import CompileError, DEFAULT_REFERENCE_BASENAME
from .scan import refusal_text
from .ledger_ops import (
    LIVE_STATUSES,
    LedgerOpsError,
    ProposalError,
    RecordNotFound,
    SheetLineRefusal,
    StatusRefusal,
    Preview,
    UnreadableRecord,
    acting_as,
    current_record,
    defer_in_memory,
    defer_until,
    find_record_path,
    leave_in_preview,
    move_in_memory,
    previewing,
    read_record_or_refuse,
    reopen_in_memory,
    reroute_in_memory,
    resolve_in_memory,
    routing_block,
    undefer_in_memory,
)
from .records import (
    RECORD_ID_RE,
    MutationError,
    Record,
    RecordError,
    ValidationError as RecordValidationError,
    build_covered_by,
)

__all__ = [
    "NEW_SKILL_OWNED_ONLY_ACTORS",
    "PERMITTED_KEYS",
    "PERMITTED_VERBS",
    "REFUSAL_KINDS",
    "REFUSED_HOOK_DESTINATION",
    "REGION_WRITE_ACTORS",
    "REPLACE_REFUSED_ACTORS",
    "RESTATE_REFUSED_ACTORS",
    "BatchError",
    "BatchContinuation",
    "BookkeepingHalt",
    "BatchResult",
    "DryRunItem",
    "DryRunResult",
    "ItemResult",
    "Sheet",
    "SheetItem",
    "UnreadableRecord",
    "agent_refused_keys",
    "agent_refused_verbs",
    "classify",
    "decision_code",
    "dry_run",
    "load_sheet",
    "refusal_kind",
    "replace_made",
    "run",
    "write_receipt",
]

#: U-verbs §4.4 — the 16 permitted verbs (15 Phase-1 plus U4's `revise`)
#: and the item keys each accepts beyond ``id``/``verb``. Phase 2 is NOT
#: in this build (PH1: a Phase-1 module names no Phase-2 symbol) — a
#: sheet naming a Phase-2 verb is refused the same as any other unknown
#: verb, exit 64.
#:
#: U3 (S-54 as amended / 02-schema.md §3a.1 rule 5): ``by`` is added to
#: every STATUS-changing (resolution) verb's set -- ``route`` already
#: had it, ``revise`` (U4) already carries it -- widened here to
#: ``reject``/``defer``/``undefer``/``reopen``/``retire``/
#: ``supersede``/``rehome``/``rescope``. The six ANNOTATION verbs
#: (``note``, ``confirm-recurrence``, ``dismiss-suspect``,
#: ``confirm-held``, ``link-contradicts``, ``followup-done``) never
#: change a record's status and stay as they were -- 02-schema.md's
#: ``by`` line (§1) is about who RESOLVED a record, not who annotated
#: one. Fold r1 (F3): the other eight verbs (`verbs.reject` et al.)
#: now DO take a ``by`` parameter too and validate it against the same
#: ``verbs.ROUTING_BY_VALUES`` closed set `route`/`revise` already
#: enforce (`load_sheet` validates every item's `by` up front, so a
#: bad value is refused before item 1 like any other malformed key,
#: not at dispatch) -- but `Record.set_routing` (records.py:479-487)
#: still REQUIRES ``{routed_at, destination, by}`` together and is
#: read as "this record was ROUTED" by ~15 call sites across
#: compilers.py/selfcheck.py/report.py/reachability.py/verbs.py/
#: batch.py itself, so repurposing it for a reject/defer's bare ``by``
#: would misreport every one of those. Its durable home is the commit
#: body instead: each of the eight now writes ``By: <actor>`` as its
#: own final paragraph of the ledger commit (git trailer semantics) --
#: not `Record.set_routing`, and not `resolve_record`'s `note` (a
#: schema change S-54 did not authorize; gate-u3-r1.md F3(c)).
PERMITTED_KEYS: dict[str, frozenset[str]] = {
    "route": frozenset(
        {
            "dest", "collapse", "by", "follow_up", "unblocks_on",
            "follow_up_note", "allow_empty_glob", "note",
            # U3b (S-72): a hook's compile input, carried by the line; a
            # path-scoped rule's globs, named by the line.
            "hook", "rules_paths",
        }
    ),
    "reject": frozenset({"note", "by"}),
    "defer": frozenset({"until", "note", "by"}),
    "undefer": frozenset({"note", "by"}),
    "reopen": frozenset({"note", "by"}),
    # S-67: `retire`'s own key set requires `covered_by` (REQUIRED_KEYS,
    # below — refused before item 1 runs, like `supersede`'s `new_id`).
    "retire": frozenset({"covered_by", "note", "by"}),
    "supersede": frozenset({"new_id", "note", "by"}),
    "rehome": frozenset({"to", "note", "by"}),
    "rescope": frozenset({"to", "note", "by"}),
    "note": frozenset({"append", "key"}),
    "confirm-recurrence": frozenset({"event", "tolerate", "note"}),
    "dismiss-suspect": frozenset({"event", "why", "note"}),
    "confirm-held": frozenset({"note"}),
    "link-contradicts": frozenset({"target", "note"}),
    "followup-done": frozenset({"note"}),
    # U4 (revise) -- S-54 as amended, 2026-09-13: "the one verb this
    # build adds to the sheet grammar, and PERMITTED_KEYS gains it
    # together with the by: key" (03-decisions.md S-54). Dispatch
    # wiring (`_dispatch`/`classify`/`_STATUS_GATE` -- the last replaced
    # by S-71 §6's `_PREVIEW_CHECKS`) is U3's own
    # (lane so-batch, this build).
    "revise": frozenset({"section", "text", "because", "by"}),
    # E1 (D-AUTHOR §2.2, SP-E): a new lesson that takes over from the line's
    # lesson and every lesson in `also` (any bucket). The text keys, or
    # `text_from` to copy a replaced lesson's text exactly (undo); `to` in
    # the rehome grammar; `dest` and `rules_paths` as on `route`.
    "replace": frozenset(
        {
            "also", "trigger", "instruction", "fact", "context", "text_from",
            "type", "kind", "to", "dest", "rules_paths", "because", "note", "by",
            # S-104 (02 §3a.10.7): `adopt_region: true` folds a
            # person's hand edit in the lesson's managed block into the
            # new lesson -- the steward's only (`REGION_WRITE_ACTORS`).
            "adopt_region",
            # S-243: with `dest: hook`, the hook's compile input, as on a
            # route line: the new lesson goes to the hook in the same motion.
            "hook",
        }
    ),
    # S-108 (C4): a corrected version of a CLOSED lesson (rejected or
    # retired), written as a new pending lesson; the closed lesson stays as it
    # is. The text keys as on `replace`; `to` in the rehome grammar names the
    # new lesson's bucket (default: the closed lesson's own). No `dest`: the
    # steward places it. The overseer's verb (`RESTATE_REFUSED_ACTORS`).
    "restate": frozenset(
        {
            "trigger", "instruction", "fact", "context", "type", "kind", "to",
            "because", "note", "by",
        }
    ),
    # S-104 (02 §3a.10.7): a lesson's `premises` -- `action:
    # set` writes the whole list (`premises`), `action: rebaseline` re-records
    # the premises named in `ids`. An annotation, like `note`: no `by` (the
    # runner's execution trailer names who ran it). The line's shape is
    # `verbs.premises_line_problem`'s, checked with the rest of the sheet.
    "premises": frozenset({"action", "premises", "ids", "because", "note"}),
}
PERMITTED_VERBS = frozenset(PERMITTED_KEYS)
#: No sheet aliases remain after graduate was removed on 2026-10-24.
#: Prompt readers retain this empty alias set.
SHEET_VERB_ALIASES: frozenset[str] = frozenset()

#: The subset of each verb's permitted keys that must actually be PRESENT
#: on a sheet item -- caught at BAT1's whole-sheet validation, same as an
#: unknown key or a malformed id (nothing runs). Every other permitted
#: key is optional (defer's ``until`` falls back to the default +30
#: days; ``route``'s ``dest`` falls back to the proposal sibling; etc).
#: ``route``'s ``dest`` is deliberately NOT required (code gate r2,
#: MAJ-r2-1): §4.4's own example sheet carries a dest-less
#: ``{verb: route, collapse: merge-...}`` line, and §4.4's permitted-key
#: rule is "exactly the keys that verb's CLI accepts" -- the CLI's
#: ``--dest`` is optional. `classify`'s own ``if f.get("dest") is None:
#: return False`` (below) already closes the N7 gap this once tried to
#: close by requiring the key: a dest-less route item against an
#: ALREADY-routed record is never silently marked already-applied --
#: it reaches the verb at dispatch and refuses there, naming the actual
#: status.
REQUIRED_KEYS: dict[str, frozenset[str]] = {
    "retire": frozenset({"covered_by"}),
    "supersede": frozenset({"new_id"}),
    "rehome": frozenset({"to"}),
    "rescope": frozenset({"to"}),
    "note": frozenset({"append"}),
    "confirm-recurrence": frozenset({"event"}),
    "dismiss-suspect": frozenset({"event", "why"}),
    "link-contradicts": frozenset({"target"}),
    # U4 (revise): `because` is required unlike every other verb's
    # optional `note` -- it plays `note`'s exact role (commit body) for
    # this verb and has no optional counterpart, so it is never absent.
    "revise": frozenset({"section", "text", "because"}),
    # E1: `because` plays revise's role (the commit body); the one-of check
    # on the text keys is the verb's (`verbs._replace_text_sections`).
    "replace": frozenset({"because"}),
    # S-108: `because` plays `replace`'s role (the commit body and the
    # two notes); the one-of check on the text keys is the verb's.
    "restate": frozenset({"because"}),
    # S-104: which list the line carries depends on the action.
    "premises": frozenset({"action"}),
}

#: S-29 / Y-17: never accepted inside a sheet, by name — a hook route
#: replays examples and writes an executable, and host registration is a
#: disclosed-consent event; neither rides a bulk apply.
REFUSED_VERBS_LITERAL = frozenset(
    {
        "teach", "import", "mine", "worker", "push", "sentinel",
        "recompile", "init", "proposal validate",
    }
)
REFUSED_HOOK_DESTINATION = "hook"
#: U3b (S-72, 2026-09-28): the actors a hook route is not refused for --
#: the overseer (S-66) and, since S-72, the steward. `_dispatch`,
#: `classify` and `dry_run` all read this ONE set, so the real run and its
#: preview cannot disagree about who may route a hook. Activation stays
#: behind the human's `overseer.hook_activation` for both.
HOOK_ROUTING_ACTORS = frozenset({"overseer", "steward"})
#: 2026-10-06 (the user's direction; S-23 kept a shelf only for lessons
#: not tied to files): the actors a route to the `reference` destination
#: is refused for. The steward and the overseer never put a lesson on a
#: reference shelf (a project's or a skill's `references/LEARNINGS.md`,
#: reached through one pointer line no task can match) -- not by a fresh
#: route, not by a reroute, not by a reconsider's correcting route. Seven
#: shelves held 40 lessons on 2026-10-05 and none had ever been read. A
#: person still may: a review session's sheet runs as `human`, and
#: `self-learn route --dest reference` never passes through here.
#: `_dispatch` and `dry_run` both read this ONE set, so a run and its
#: preview cannot disagree; the overseer's formats list what it refuses.
#: 2026-10-07 (the user: "yes, makes sense"): the SAME set refuses a
#: `retire` whose `covered_by` names a shelf
#: (`reference:<file>`) -- the same two actors, for the same measurement:
#: a shelf nothing reads covers no lesson (`_refuse_agent_shelf_cover`).
REFERENCE_REFUSED_ACTORS = frozenset({"overseer", "steward"})
#: E1 fold 1 (2026-10-11, gate R1): the actors a `replace` line is refused
#: for by name, and for whom it is hidden from the generated contract (the
#: steward's sheet-verb list, the overseer's `closed-sets.yaml`), which read
#: this ONE set through :func:`agent_refused_verbs`. E1 closed it to both
#: agents until their instructions existed; E3b (2026-10-11) wrote them --
#: the steward's and the overseer's limits under D-AUTHOR §2.8, the
#: runners' "rewrite required" and records checks -- and emptied it. The
#: mechanism stays: a name put back here closes the verb to that agent
#: again, in the run, the preview and the contract alike. A person's sheet
#: (`human`) and `self-learn replace` never pass through here.
REPLACE_REFUSED_ACTORS: frozenset[str] = frozenset()
#: S-108 (C4): the actors a `restate` line is refused for by name,
#: and for whom it is hidden from the generated contract. The steward decides
#: pending lessons and never writes one: a restated lesson is the overseer's to
#: write (or a person's, through a sheet run as `human`) and the steward's to
#: decide, so no actor both writes and decides it. `_dispatch` and `dry_run`
#: both read this ONE set.
RESTATE_REFUSED_ACTORS: frozenset[str] = frozenset({"steward"})

#: SK2 (S-107, 2026-10-31; skill-writing plan D5 and §1.3 fact 1):
#: the actors whose route into `new-skill:<name>` is accepted only when
#: <name> is owned (with a managed section) or registered (with a SKILL.md)
#: (:func:`verbs.owned_skill_refusal`). Before this, nothing in the batch,
#: the steward's runner or the overseer's runner refused such a route -- only
#: their instructions said never -- so a steward sheet could scaffold a new
#: skill in the skills root. A route into an owned skill adds a line to a
#: skill that exists; `self-learn skill write` is the only way an agent
#: creates one. A person's sheet (`human`) and `self-learn route --dest
#: new-skill:<name>` still scaffold. `_dispatch` and `dry_run` both read
#: this ONE set, as for the shelf.
NEW_SKILL_OWNED_ONLY_ACTORS = frozenset({"overseer", "steward"})

#: S-109 (cures CU-2; gate r2 finding 1): the sheet verbs whose
#: line ``by:`` says who CHOSE (``routing.by`` for a route, and a reroute,
#: which is a ``route`` line under a reconsider case; the chooser a
#: ``replace`` or a ``revise`` records), never who ran the sheet (that is the
#: commit's ``By:`` trailer, the runner's actor).
CHOOSER_VERBS = frozenset({"route", "replace", "revise"})
#: What an agent's shell may say chose, on a sheet line as with the command
#: line's ``--by``: the person accepted the proposal as shown (``analyst``),
#: the person chose it (``human``), or the agent chose it (``agent``).
#: ``steward`` and ``overseer`` are the sheet runners' own identities.
AGENT_CHOOSER_VALUES = frozenset({"agent", "analyst", "human"})


def agent_chooser_problem(items: list["SheetItem"], actor: str) -> str | None:
    """Why a sheet run from an agent's shell (*actor* ``agent``) cannot run
    as written, or ``None``. Every :data:`CHOOSER_VERBS` line must name who
    chose with a ``by:`` from :data:`AGENT_CHOOSER_VALUES`: without it the
    runner's actor would be recorded as the chooser, so a placement the
    person accepted in a review session would read as the agent's own
    choice. Checked for the whole sheet before item 1 (``self-learn batch``
    refuses it, exit 64, with nothing written), the same rule the command
    line's ``--by`` follows. Any other actor: ``None`` (a person's sheet
    keeps the verb's own default; a sheet runner is the chooser)."""
    if actor != "agent":
        return None
    for item in items:
        if item.verb not in CHOOSER_VERBS:
            continue
        by = item.fields.get("by")
        if by in AGENT_CHOOSER_VALUES:
            continue
        return (
            f"item {item.n} ({item.verb} {item.id}): from an agent shell every "
            f"{'/'.join(sorted(CHOOSER_VERBS))} line says who chose: `by: analyst` "
            "(the person accepted the proposal as shown), `by: human` (the person "
            "chose it), `by: agent` (you chose it)"
            + (f"; {by!r} is a sheet runner's identity, not yours" if by else "")
        )
    return None


def _refuse_agent_new_skill(
    home: Path, record_id: str, resolved: tuple[str, str | None] | None, actor: str
) -> None:
    """Raise the refusal of a route that resolves to ``new-skill`` when
    *actor* is one :data:`NEW_SKILL_OWNED_ONLY_ACTORS` names and the skill
    is neither owned nor registered (or its required files are missing).
    Registered SKILL.md files bootstrap their section on first compile.
    The class carries
    the S-71 kind (``bad-line`` for a skill self-learn does not own, so the
    line is sent back). Keyed on the runner's *actor*, never on the line's
    own ``by:``. The ONE sentence `_dispatch` and `dry_run` both show.

    A ``new-skill`` with no name is left to the verb, which refuses it as
    before ("new-skill needs a name"): it can scaffold nothing, and its
    refusal kind (``unclassified``, which parks) is one the steward's
    runner already relies on."""
    if actor not in NEW_SKILL_OWNED_ONLY_ACTORS or resolved is None:
        return
    destination, name = resolved
    if destination != "new-skill" or not name:
        return
    refusal = verbs.owned_skill_refusal(home, name)
    if refusal is not None:
        raise type(refusal)(
            f"{record_id}: a route to new-skill:{name} is refused for the {actor} — {refusal}"
        ) from refusal


def agent_refused_verbs(actor: str) -> frozenset[str]:
    """The sheet verbs refused for *actor* by name, and so left out of the
    contract its runner shows it: ``replace`` while
    :data:`REPLACE_REFUSED_ACTORS` names the actor (E1 fold 1), and
    ``restate`` while :data:`RESTATE_REFUSED_ACTORS` does (S-108)."""
    refused: set[str] = set()
    if actor in REPLACE_REFUSED_ACTORS:
        refused.add("replace")
    if actor in RESTATE_REFUSED_ACTORS:
        refused.add("restate")
    return frozenset(refused)


def _refuse_agent_restate(item: "SheetItem", actor: str) -> None:
    """Raise the refusal of a ``restate`` line for an actor
    :data:`RESTATE_REFUSED_ACTORS` names -- a :class:`verbs.SheetLineError`,
    kind ``bad-line``. Keyed on the runner's *actor*, never the line's
    ``by:``. The ONE sentence `_dispatch` and `dry_run` both show."""
    if item.verb == "restate" and actor in RESTATE_REFUSED_ACTORS:
        raise verbs.SheetLineError(
            f"{item.id}: `restate` is refused for the {actor} "
            "(batch.RESTATE_REFUSED_ACTORS); decide this lesson with route, revise, "
            "reject, defer or replace, or park it"
        )


#: S-104 (02 §3a.10.7): the actors a line that writes a
#: lesson's whole managed block over a person's hand edit is open to -- a
#: `replace` with `adopt_region: true` (fold the edit into the lesson) and a
#: `premises` line `action: restore-region` (put the ledger's text back).
#: Only the steward, and only on an `@intact` `premise-moved` input for that
#: lesson, which its runner checks before anything is applied
#: (`steward._placement_decision_problem`). The overseer and a person's
#: sheet are refused it by name: a person has `recompile --adopt` and
#: `recompile` for the same two answers.
REGION_WRITE_ACTORS = frozenset({"steward"})


def _region_line(item: "SheetItem") -> str | None:
    """Which block-writing line *item* is (`adopt_region` or
    `restore-region`), or ``None``."""
    if item.verb == "replace" and item.fields.get("adopt_region"):
        return "adopt_region"
    if item.verb == "premises" and item.fields.get("action") == "restore-region":
        return "restore-region"
    return None


def _refuse_region_lines(item: "SheetItem", actor: str) -> None:
    """Raise the refusal (kind ``bad-line``) of a block-writing line for an
    actor :data:`REGION_WRITE_ACTORS` does not name. Keyed on the runner's
    *actor*; `_dispatch` and `dry_run` both run it before the verb reads
    anything."""
    which = _region_line(item)
    if which is not None and actor not in REGION_WRITE_ACTORS:
        raise verbs.SheetLineError(
            f"{item.id}: `{which}` is the steward's alone, on a hand edit in the lesson's "
            f"managed block that its daily check confirmed; refused for the {actor}"
        )


def agent_refused_keys(actor: str) -> dict[str, frozenset[str]]:
    """The sheet keys refused for *actor* by name, per verb, and so left out
    of the contract its runner shows it (S-104):
    ``adopt_region`` on ``replace`` for every actor but the steward."""
    return {} if actor in REGION_WRITE_ACTORS else {"replace": frozenset({"adopt_region"})}


def _refuse_agent_replace(item: "SheetItem", actor: str) -> None:
    """Raise the refusal of a ``replace`` line for an actor
    :data:`REPLACE_REFUSED_ACTORS` names -- a :class:`verbs.SheetLineError`,
    kind ``bad-line``, so the line is sent back to be decided another way.
    Keyed on the runner's *actor*, never the line's ``by:``. The ONE
    sentence `_dispatch` and `dry_run` both show, before the verb reads
    anything."""
    if item.verb == "replace" and actor in REPLACE_REFUSED_ACTORS:
        raise verbs.SheetLineError(
            f"{item.id}: `replace` is refused for the {actor} "
            "(batch.REPLACE_REFUSED_ACTORS); decide this lesson with route, revise, "
            "supersede, retire, reject or defer, or park it"
        )


def _refuse_agent_reference(
    record_id: str, resolved: tuple[str, str | None] | None, actor: str
) -> None:
    """Raise the refusal of a route that resolves to `reference` when
    *actor* is one :data:`REFERENCE_REFUSED_ACTORS` names -- a
    :class:`verbs.SheetLineError`, so the refusal's kind is `bad-line`: the
    line is the mistake, and the steward is sent it back to choose again.
    The ONE sentence both `_dispatch` and `dry_run` show."""
    if actor in REFERENCE_REFUSED_ACTORS and resolved is not None and resolved[0] == "reference":
        raise verbs.SheetLineError(
            f"{record_id}: a route to a reference shelf is refused for the {actor} "
            "(2026-10-06) — no agent puts a lesson on a shelf; choose a path-scoped "
            "rule (claude-md:rules:<topic>) when it is tied to files, an existing "
            "skill, a warning hook when it is tied to a command, or park or reject it"
        )


def _refuse_agent_shelf_cover(item: "SheetItem", actor: str) -> None:
    """Raise the refusal of a `retire` line whose `covered_by`
    names a reference shelf (`reference:<file>`, or a bare `reference`)
    when *actor* is one :data:`REFERENCE_REFUSED_ACTORS` names -- a
    :class:`verbs.SheetLineError`, so the kind is `bad-line` and the steward
    is sent the line back. Keyed on the runner's *actor*, never on the
    line's own `by:`, which the sheet writes. The kind is read the way
    `records.build_covered_by` reads it (the text before the first colon),
    so a line the parser would read as a shelf is refused by name here
    first. The ONE sentence `_dispatch` and `dry_run` both show."""
    if actor not in REFERENCE_REFUSED_ACTORS or item.verb != "retire":
        return
    covered_by = item.fields.get("covered_by")
    if isinstance(covered_by, str) and covered_by.partition(":")[0] == "reference":
        raise verbs.SheetLineError(
            f"{item.id}: a {item.verb} covered by a reference shelf is refused for the "
            f"{actor} (2026-10-07) — nothing reads a shelf, so it covers no lesson; name "
            "the loaded surface that covers it (claude-md:<file>, skill-md:<skill>, "
            "output-style:<style>), or route, park or reject the lesson"
        )


def _hook_refused_detail(record_id: str) -> str:
    """Fold r1 (F8): the ONE S-29 refusal sentence both `_dispatch`
    (the real run) and `dry_run` (the preview) show for a hook route at
    any non-overseer actor — a single definition so the two copies can
    never drift (gate-o2b-r1.md F8 measured them byte-identical today
    but only one of the two carried a test pinning its text)."""
    if sys.platform == "win32":
        from ._windows_integration import hook_refusal

        refusal = hook_refusal(record_id)
        if refusal is not None:
            return refusal
    return (
        f"{record_id}: a hook route is refused inside a batch (S-29) — "
        "route it by hand"
    )


#: S-71 (`03-decisions.md`; the table is `02-schema.md` §3a): the closed set
#: of refusal KINDS. Every failed item carries exactly one, decided by
#: :func:`refusal_kind` from the exception type at the raise site — never by
#: reading the refusal's text.
REFUSAL_KINDS = frozenset(
    {
        "git", "target-busy", "status", "destination-unavailable",
        "needs-person", "bad-line", "secret-record", "unclassified",
    }
)

#: The refusal kinds a runner dispatches again instead of treating the
#: refusal as final (S-71 §4.2 / §7): git or lock trouble, and a target
#: file with uncommitted edits unrelated to self-learn. The ONE definition
#: the steward (`steward._KIND_ACTIONS`) and the overseer
#: (`overseer.run._RETRIED_REFUSAL_KINDS`) both read (2026-09-26, N14).
RETRIED_REFUSAL_KINDS = frozenset({"git", "target-busy"})

#: The same kinds, most severe first — the steward's action precedence
#: (S-71). Used where ONE item carries several refusals at once (a route
#: preview reports every failed preflight, not only the first) and still
#: needs a single kind.
_KIND_PRECEDENCE = (
    "secret-record", "git", "target-busy", "needs-person", "unclassified",
    "bad-line", "destination-unavailable", "status",
)


def _typed_kind(exc: BaseException) -> str | None:
    """The kind ONE exception's own type names, or ``None`` when its type
    names none. Most specific first."""
    if isinstance(exc, verbs.SecretRefusal):
        # S-68: a hit in the record itself is refused and never parked; a
        # hit only in the line's own text is the line's mistake.
        return "secret-record" if exc.where == "record" else "bad-line"
    if isinstance(exc, verbs.DirtyTargetError):
        return "needs-person" if exc.cause == "region" else "target-busy"
    if isinstance(exc, gitops.GitOpsError):  # HalfWrittenError, LedgerStoppedError
        return "git"
    if isinstance(exc, verbs.NeedsPerson):
        return "needs-person"
    if isinstance(exc, verbs.DestinationUnavailable):
        return "destination-unavailable"
    if isinstance(exc, (verbs.SheetLineError, SheetLineRefusal)):
        return "bad-line"
    if isinstance(exc, UnreadableRecord):
        return "needs-person"
    if isinstance(exc, ProposalError):
        return "needs-person"
    if isinstance(exc, (StatusRefusal, RecordNotFound)):
        return "status"
    return None


def refusal_kind(exc: BaseException | None, *, rc: int, state: str) -> str:
    """S-71: the ONE place a refusal is given its kind (the table lives here
    and nowhere else). A ``stopped`` item, or any ledger stop code
    (5/6/7), is ``git``. Otherwise the exception is read by TYPE: the
    exception itself first, then the exception it was raised from
    (``raise … from exc``), and so on — because most verbs re-raise the
    ledger's typed refusal as a plain :class:`verbs.VerbError` for the CLI's
    exit code, and the type that says what happened is the one underneath.
    A raise site no type names is ``unclassified``: that parks, it is never
    silent."""
    if state == "stopped" or rc in _STOP_CODES:
        return "git"
    seen: set[int] = set()
    current = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        kind = _typed_kind(current)
        if kind is not None:
            return kind
        current = current.__cause__
    return "unclassified"


def _most_severe_kind(kinds) -> str:
    """One kind for an item that carries several (see
    :data:`_KIND_PRECEDENCE`)."""
    present = set(kinds)
    for kind in _KIND_PRECEDENCE:
        if kind in present:
            return kind
    return "unclassified"


def _preview_kind(errors) -> str:
    """The kind a ``would-refuse`` preview item carries: each refusal the
    preview found is classified exactly as the real run would classify it
    (a refused item, not a stop), and the most severe wins."""
    return _most_severe_kind(
        refusal_kind(exc, rc=1, state="refused") for exc in errors
    )


class BatchError(Exception):
    """Whole-sheet validation failure (BAT1) — exit 64, nothing runs."""


@dataclass(frozen=True)
class SheetItem:
    n: int
    id: str
    verb: str
    fields: dict


class Sheet(list):
    """``list[SheetItem]`` carrying the sheet's own top-level ``case:``
    key (S-54 as amended, 02-schema.md §3a.1 rule 5, U3) as ``.case`` --
    what :func:`load_sheet` returns in place of a bare list, so every
    existing ``for item in items`` / ``run(home, items, ...)`` /
    ``dry_run(home, items)`` caller needs NO change (``Sheet`` IS a
    ``list``, so ``batch.run(env2.home, items, no_push=True)`` — the
    shape U4's own carried test (`test_revise_then_route_sheet_applies_
    both`) already uses — keeps working unchanged). :func:`run` and
    :func:`dry_run` read ``getattr(items, "case", None)`` to populate
    their own result's ``case`` field without a new required
    parameter -- a caller that hands either function a plain
    ``list[SheetItem]`` (as every existing test still may) simply gets
    ``case=None``, exactly today's behaviour.

    Fold r1 (F1, N4): also carries ``.sheet_sha`` -- a short sha256 of
    the sheet's own raw bytes, computed once by :func:`load_sheet` --
    the identity `cases.receipt` keys a receipt line on (F1's ruling:
    "a receipt line's key is (sheet sha256 short, item index)", never
    the sheet's bare filename, which two differently-named-but-same-
    named sheets against one case could collide on). Kept as a second
    attribute on the same ``list`` subclass rather than a new required
    parameter, for the identical reason ``.case`` is: every existing
    plain-``list[SheetItem]`` caller gets ``sheet_sha=None`` and is
    unaffected. N4 (named, not fixed): a caller that turns a ``Sheet``
    into a plain ``list`` (``list(sheet)``, a slice, a comprehension)
    silently loses both attributes -- today's only caller is
    `cli._cmd_batch`, which never does that (grepped across `cli/src`,
    `ui/src`, `scripts`)."""

    def __init__(
        self,
        iterable=(),
        *,
        case: str | None = None,
        sheet_sha: str | None = None,
        sheet_digest: str | None = None,
    ) -> None:
        super().__init__(iterable)
        self.case = case
        self.sheet_sha = sheet_sha
        self.sheet_digest = sheet_digest


@dataclass
class ItemResult:
    n: int
    id: str
    verb: str
    rc: int
    sha: str | None = None
    #: U3: ``not-attempted`` joins the set -- one sheet item, after a
    #: mid-sheet STOP, that `run` never dispatched at all (02-schema.md
    #: §3a.1 rule 5 / §3a.2 §5's own tail format;
    #: `commands/review.md` "a sheet item after a stop point is
    #: reported with `state: not-attempted` rather than being silently
    #: dropped from the output"). Fold r1 (F9): ``stopped`` also joins
    #: the set -- 02-schema.md §3a.2 §5 names a receipt state the
    #: executor never emitted ("applied | already-applied | refused |
    #: stopped"); `run` now sets it on the ONE item whose rc actually
    #: triggered the mid-sheet STOP (rc in 5/6/7), in place of the
    #: generic ``refused`` `_dispatch` gives every non-stopping refusal
    #: -- the receipt line for that item now reads ``stopped (exit N)``
    #: instead of being indistinguishable from an ordinary refusal.
    state: str = "applied"  # applied | already-applied | unresolved-host | refused | stopped | not-attempted
    detail: str | None = None
    #: S-67 fold r1: verb warnings survive the sheet adapter just as
    #: commit/detail facts do. Additive and empty for every existing item.
    warnings: list[str] = field(default_factory=list)
    #: Trusted provenance for an established outcome whose source matters
    #: on recovery (for example, a host result established by recompile).
    evidence: str | None = None
    #: S-71: the refusal's kind (:data:`REFUSAL_KINDS`, from
    #: :func:`refusal_kind`), set only when the item failed; ``None`` for an
    #: applied, already-applied or not-attempted item.
    kind: str | None = None
    # Only this dispatch counts. A continuation can carry an older SHA.
    committed_before_refusal: bool = False


@dataclass(frozen=True)
class BatchContinuation:
    """Trusted committed prefix for one immutable case/sheet pair.

    A completed item with ``evidence is None`` came from an existing
    committed Application line. A completed item carrying ``evidence`` was
    reconstructed from mutation/host proof and is checkpointed before the
    next item. ``state="unresolved-host"`` instead names a ledger-proven host
    obligation in ``detail``; it is receipted and halts the dependent tail.
    """

    run_id: str
    case_id: str
    sheet_digest: str
    completed: Mapping[int, ItemResult]


class BookkeepingHalt(Exception):
    """An opted-in durability checkpoint failed after an item outcome."""

    def __init__(
        self,
        message: str,
        result: "BatchResult",
        untouched_tail: list[SheetItem],
    ) -> None:
        super().__init__(message)
        self.result = result
        self.untouched_tail = untouched_tail


@dataclass
class BatchResult:
    items: list[ItemResult] = field(default_factory=list)
    stopped_at: int | None = None
    flush_sha: str | None = None
    pushed: bool = False
    process_code: int = 0
    #: U3 (S-54 as amended, S-65): the sheet's own top-level ``case:``
    #: key, threaded through from :class:`Sheet` unchanged -- ``None``
    #: for a sheet that names no case (old sheets parse and run exactly
    #: as before) or when *items* is a plain ``list[SheetItem]`` rather
    #: than a :class:`Sheet`. `cli._cmd_batch` reads this to decide
    #: whether to call `cases.receipt` after this run's own locked
    #: section has closed.
    case: str | None = None
    #: Fold r1 (F1, N4): the sheet's own ``.sheet_sha``, threaded
    #: through from :class:`Sheet` the same way ``case`` is -- ``None``
    #: for a plain ``list[SheetItem]`` caller. `cli._cmd_batch` reads
    #: this to key the receipt call's identity (F1).
    sheet_sha: str | None = None
    #: S-62 (§7.2a.5(3)): the sheet-level preflight's own recovery
    #: outcome — "a batch item's outcome rides the --json envelope"
    #: means the WHOLE run's, here, since this recovery runs before
    #: any item, not per-item.
    recovered_rolled_forward: list[str] = field(default_factory=list)
    recovered_restored: list[str] = field(default_factory=list)
    #: §7.2a.5(5): the STOP refusal's own message, when the sheet-level
    #: preflight refuses the whole sheet before any item runs — a batch
    #: that returns 6 must still say WHICH intent and why, the same as
    #: every other surface's refusal; `process_code == 6` with this
    #: `None` never happens together.
    stop_message: str | None = None
    #: Fold r1 (F2): who ran this sheet -- always present (`"human"` by
    #: default, since every pre-O-2b caller, the CLI included, passes
    #: no `actor`), threaded straight from `run`'s own validated
    #: `actor=` parameter. The ONE ledger surface that already knew
    #: this (the `By: <actor>` commit trailer, on the eight
    #: commit-trailer verbs only) still exists unchanged; this is the
    #: field a `--json`/receipt READER can consult without parsing a
    #: git log.
    actor: str = "human"
    #: Internal receipt-owner state. These original ordinals already have
    #: committed Application lines and are omitted from later prefix writes.
    #: It is intentionally absent from ``to_json`` and every CLI envelope.
    preserved_receipt_items: set[int] = field(default_factory=set, repr=False)

    @property
    def summary(self) -> dict:
        applied = sum(1 for i in self.items if i.state == "applied")
        already = sum(1 for i in self.items if i.state == "already-applied")
        refused = sum(1 for i in self.items if i.state == "refused")
        # Fold r1 (F9): counted separately from `refused` for the same
        # reason `not_attempted` already is -- the one item whose rc
        # actually stopped the sheet is a distinct fact from an
        # ordinary per-verb refusal.
        stopped = sum(1 for i in self.items if i.state == "stopped")
        # U3: counted separately so `applied + already_applied + refused
        # + stopped + not_attempted == total` always holds -- folding
        # these into `refused` would misreport an item `run` never even
        # dispatched (or the one that stopped it) as an ordinary
        # per-verb refusal.
        not_attempted = sum(1 for i in self.items if i.state == "not-attempted")
        return {
            "applied": applied,
            "already_applied": already,
            "refused": refused,
            "stopped": stopped,
            "not_attempted": not_attempted,
            "total": len(self.items),
        }

    def to_json(self) -> dict:
        return {
            "summary": self.summary,
            "items": [
                {
                    "n": i.n, "id": i.id, "verb": i.verb, "rc": i.rc,
                    "sha": i.sha, "state": i.state, "detail": i.detail,
                    "warnings": list(i.warnings),
                    **({"evidence": i.evidence} if i.evidence is not None else {}),
                    **({"kind": i.kind} if i.kind is not None else {}),
                }
                for i in self.items
            ],
            "stopped_at": self.stopped_at,
            "case": self.case,
            "sheet_sha": self.sheet_sha,
            "pushed": self.pushed,
            "process_code": self.process_code,
            "recovered_rolled_forward": self.recovered_rolled_forward,
            "recovered_restored": self.recovered_restored,
            "stop_message": self.stop_message,
            "actor": self.actor,
        }


#: The sheet's own known top-level keys (U3, S-54 as amended): ``case``
#: joins ``version``/``items``. Anything else -- ``actor:`` included --
#: is refused before item 1, the same as an unknown ITEM key
#: (02-schema.md §3a.1: "An unknown top-level key — including a
#: hand-written `actor:` — is refused before item 1 runs, the same way
#: an unknown item key is refused today"). NOTE: the plan draft this
#: build was cut from (`plan-steward-2026-09-12.md:399`) says the
#: opposite -- "unknown top-level keys stay ignored so older sheets
#: still parse" -- but the spec is later and wins (common-builder-
#: rules.md); see this build's report for both quotes side by side.
#: Older sheets (no `case:`, no other extra key) parse unchanged either
#: way -- this refusal only ever fires on a NEW unknown key.
_KNOWN_TOP_LEVEL_KEYS = frozenset({"version", "items", "case"})


def load_sheet(path: Path | str, *, home: Path | str | None = None) -> Sheet:
    """Parse + validate a sheet WHOLE (BAT1): an unknown verb, an unknown
    item key, an unknown TOP-LEVEL key, a malformed id, a malformed
    ``case:`` id, a ``case:`` naming no case that EXISTS (fold r1, F2 --
    only when *home* is given), a ``by:`` value outside
    ``verbs.ROUTING_BY_VALUES`` (fold r1, F3), or ``version != 1``
    raises — nothing runs. Returns a :class:`Sheet` (a
    ``list[SheetItem]`` subclass carrying the sheet's own ``case`` and
    ``sheet_sha`` as attributes) -- every existing ``list[SheetItem]``
    caller is unaffected (see :class:`Sheet`'s own docstring).

    *home* is optional and keyword-only (fold r1): every pre-existing
    caller (every test file, plus this module's own carried tests) calls
    ``load_sheet(path)`` and gets exactly today's behaviour -- the
    case-EXISTENCE check below only runs when a caller can name a home
    to check it against. `cli._cmd_batch` is the one caller that does
    (F2's ruling: "a case id that does not exist is refused at
    load_sheet time, before item 1 (usage, 64), so it can never fail
    after a commit" -- the receipt call can then assume the case it was
    given exists)."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise BatchError(f"batch: cannot read {path}: {exc}") from exc
    return parse_sheet(text, source=path, home=home)


def parse_sheet(text: str, *, source: Path | str, home: Path | str | None = None) -> Sheet:
    """Validate YAML sheet text in memory, using *source* in diagnostics."""
    path = source
    # Fold r1 (F1, N4): a short content-addressed identity for this
    # sheet -- the key `cases.receipt` dedupes a receipt line on, never
    # the bare filename (two differently-run sheets sharing a basename
    # would otherwise collide, and a re-run of the SAME sheet must key
    # identically even if the CLI's `args.sheet` path differs, e.g. a
    # relative vs. absolute invocation).
    sheet_digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    sheet_sha = sheet_digest[:8]
    try:
        data = YAML(typ="safe").load(text)
    except Exception as exc:  # noqa: BLE001 — any YAML parse failure is a sheet error
        raise BatchError(f"batch {path}: unreadable YAML — {exc}") from exc
    if not isinstance(data, dict):
        raise BatchError(f"batch {path}: sheet must be a mapping")
    unknown_top = set(data) - _KNOWN_TOP_LEVEL_KEYS
    if unknown_top:
        raise BatchError(
            f"batch {path}: unknown top-level key(s): {sorted(unknown_top)}"
        )
    if data.get("version") != 1:
        raise BatchError(
            f"batch {path}: version must be 1, got {data.get('version')!r}"
        )
    raw_items = data.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise BatchError(f"batch {path}: items must be a non-empty list")
    case = data.get("case")
    if case is not None and (not isinstance(case, str) or not CASE_ID_RE.match(case)):
        raise BatchError(f"batch {path}: malformed case id: {case!r}")
    if case is not None and home is not None:
        try:
            cases._case_path_for_id(Path(home), case)
        except cases.CaseError as exc:
            raise BatchError(f"batch {path}: {exc}") from exc

    items: list[SheetItem] = []
    for n, raw in enumerate(raw_items, start=1):
        if not isinstance(raw, dict):
            raise BatchError(f"batch {path}: item {n} must be a mapping")
        rid = raw.get("id")
        if not isinstance(rid, str) or not RECORD_ID_RE.match(rid):
            raise BatchError(f"batch {path}: item {n} has a malformed id: {rid!r}")
        verb = raw.get("verb")
        if not isinstance(verb, str) or (
            verb in REFUSED_VERBS_LITERAL or verb.startswith("host ")
        ):
            raise BatchError(
                f"batch {path}: item {n} verb {verb!r} is refused inside a "
                "sheet — not a record resolution, or disclosed-consent "
                "registration (S-29/Y-17); sequence it by hand"
            )
        if verb not in PERMITTED_VERBS:
            raise BatchError(
                f"batch {path}: item {n} has an unknown/unpermitted verb: {verb!r}"
            )
        allowed_keys = PERMITTED_KEYS[verb] | {"id", "verb"}
        unknown = set(raw) - allowed_keys
        if unknown:
            raise BatchError(
                f"batch {path}: item {n} ({verb}) has unknown key(s): "
                f"{sorted(unknown)}"
            )
        missing = {
            k for k in REQUIRED_KEYS.get(verb, frozenset())
            if raw.get(k) in (None, "")
        }
        if missing:
            raise BatchError(
                f"batch {path}: item {n} ({verb}) is missing required "
                f"key(s): {sorted(missing)}"
            )
        for flag in ("allow_empty_glob", "tolerate"):
            if raw.get(flag) is not None and not isinstance(raw[flag], bool):
                raise BatchError(f"batch {path}: item {n} ({verb}): {flag} must be a boolean")
        # Fold r1 (F3): `by`, where permitted, is validated against the
        # SAME closed set `route`/`revise` already enforce at dispatch --
        # a sheet naming `by: bogus` on ANY resolution verb is refused
        # BEFORE item 1, exactly like a malformed id or an unknown key,
        # never silently accepted and dropped at dispatch (gate-u3-r1.md
        # F3's own measurement: "reject by=bogus rc = 0 (applied; the
        # value is discarded)" -- closed here).
        by_val = raw.get("by")
        if by_val is not None and by_val not in verbs.ROUTING_BY_VALUES:
            raise BatchError(
                f"batch {path}: item {n} ({verb}) has by={by_val!r}, must "
                f"be one of {sorted(verbs.ROUTING_BY_VALUES)}"
            )
        shape = (
            _route_shape_problem(raw) if verb == "route"
            else _replace_shape_problem(raw) if verb in ("replace", "restate")
            else verbs.premises_line_problem(raw.get("action"), raw.get("premises"), raw.get("ids"))
            if verb == "premises"
            else None
        )
        if shape is not None:
            raise BatchError(f"batch {path}: item {n} ({verb}): {shape}")
        fields = {k: v for k, v in raw.items() if k not in ("id", "verb")}
        items.append(SheetItem(n=n, id=rid, verb=verb, fields=fields))
    return Sheet(
        items, case=case, sheet_sha=sheet_sha, sheet_digest=sheet_digest
    )


#: U3b: what a route line's `hook` mapping holds -- the compile input
#: `ledger_ops.validate_proposal` checks for a hook proposal, minus the
#: bookkeeping the verb fills in (`hook_compiler` generates the script).
HOOK_INPUT_KEYS = frozenset({"rationale", "hook", "examples", "alternates"})
HOOK_INPUT_REQUIRED = frozenset({"rationale", "hook", "examples"})


def _route_shape_problem(raw: dict) -> str | None:
    """U3b: the SHAPE of a route line's new keys, checked with the rest of
    the sheet (BAT1) -- the verb validates their content."""
    if raw.get("rules_paths") is not None:
        problem = verbs.sheet_rules_paths_problem(raw.get("dest"), raw.get("rules_paths"))
        if problem is not None:
            return problem
    return _hook_shape_problem(raw)


def _hook_shape_problem(raw: dict) -> str | None:
    """The SHAPE of a line's `hook` compile input (a `route` line's, and
    since S-243 a `replace` line's): it needs `dest: hook` and holds
    :data:`HOOK_INPUT_KEYS`."""
    hook = raw.get("hook")
    if hook is not None:
        if raw.get("dest") != REFUSED_HOOK_DESTINATION:
            return "`hook` (a compile input) needs dest: hook"
        if not isinstance(hook, dict):
            return "`hook` must be a mapping of rationale, hook, examples"
        unknown = sorted(set(hook) - HOOK_INPUT_KEYS)
        missing = sorted(HOOK_INPUT_REQUIRED - set(hook))
        if unknown or missing:
            return (
                f"`hook` has unknown key(s) {unknown} / is missing {missing}; "
                f"it holds {sorted(HOOK_INPUT_KEYS)} ({sorted(HOOK_INPUT_REQUIRED)} required)"
            )
    return None


def _replace_shape_problem(raw: dict) -> str | None:
    """E1: the SHAPE of a replace line's keys, checked with the rest of the
    sheet (BAT1) -- the verb checks their content."""
    also = raw.get("also")
    if also is not None and (
        not isinstance(also, list) or not all(isinstance(r, str) and RECORD_ID_RE.match(r) for r in also)
    ):
        return f"`also` must be a list of lesson ids, got {also!r}"
    for key in ("trigger", "instruction", "fact", "context", "text_from", "type", "kind", "to", "dest"):
        value = raw.get(key)
        if value is not None and not isinstance(value, str):
            return f"`{key}` must be text, got {value!r}"
    if "adopt_region" in raw:
        # S-104: a fold keeps the lesson where it sits.
        if raw.get("adopt_region") is not True:
            return f"`adopt_region` is `true` or absent, got {raw.get('adopt_region')!r}"
        mixed = sorted(
            key for key in ("also", "to", "dest", "rules_paths", "hook") if raw.get(key) is not None
        )
        if mixed:
            return (
                f"`adopt_region` folds a hand edit into the lesson where it sits; it takes "
                f"no {mixed}"
            )
    if raw.get("rules_paths") is not None:
        problem = verbs.sheet_rules_paths_problem(raw.get("dest"), raw.get("rules_paths"))
        if problem is not None:
            return problem
    return _hook_shape_problem(raw)


def _resolved_route_dest(home: Path, path: Path, item: SheetItem):
    """The (destination, ref_name) a ``route`` item resolves to — the
    SAME resolver ``route`` itself calls, over the SAME proposal sibling
    when the item names no explicit ``dest`` — used by both the
    hook-destination sheet-level check and the already-applied
    classifier. ``None`` when it cannot be resolved (a missing/invalid
    proposal with no explicit ``dest`` — the item's own business, left
    to redden at dispatch)."""
    bucket_dir = path.parent.parent
    dest = item.fields.get("dest")
    try:
        resolved = verbs._resolve_destination(
            bucket_dir, item.id, dest, item.fields.get("rules_paths")
        )
    except Exception:  # noqa: BLE001 — any resolution failure: unknown here
        return None
    return resolved.destination, resolved.ref_name


def _claude_md_qualifier(routing: dict) -> str | None:
    """A stored claude-md routing block in `verbs._parse_dest`'s qualifier
    spelling: ``None`` (the plain file), ``"local"``, ``"rules:<topic>"``."""
    variant = routing.get("variant")
    if variant == "local":
        return "local"
    if variant == "rules":
        return f"rules:{routing.get('rules_topic')}"
    return None


def _hook_activation_registered(record: Record) -> bool | None:
    """Fold r1 (F4): what the record's OWN LAST ``hook-activated``
    history entry says about registration -- ``True`` (a full
    activation: registered + activation-checked), ``False`` (F1's
    delegated/placed-only note -- the ONE marker durably distinguishing
    the two on the ledger, since a history entry carries only ``event``/
    ``note``), or ``None`` (no ``hook-activated`` entry at all -- never
    activated, successfully or not, e.g. after F5's undo)."""
    entries = [h for h in (record.history or []) if h.get("event") == "hook-activated"]
    if not entries:
        return None
    note = entries[-1].get("note") or ""
    return "delegated" not in note


def hook_input_changes_placed(record: Record, fields: Mapping) -> bool:
    """2026-11-14 (W-294): whether a hook route line's compile input
    (``fields["hook"]["hook"]``) asks for a different guard than the one the
    lesson already has placed: another mode, event, tool list, match or
    message. Such a line is a correction of the placed hook, never "already
    applied": the overseer's run of 2026-11-13 (0e8a885d) widened
    lrn-a5b96978's match in a reconsider case, the line read as
    already-applied because the lesson was a registered hook, and the
    report said the widening had landed when nothing had changed. A line
    with no compile input, or one whose block matches the placed one, is
    not a change."""
    from .hook_compiler import hook_event, hook_mode

    hook_input = fields.get("hook")
    wanted = hook_input.get("hook") if isinstance(hook_input, Mapping) else None
    placed = (record.routing or {}).get("hook")
    if not isinstance(wanted, Mapping) or not isinstance(placed, Mapping):
        return False
    if hook_mode(dict(wanted)) != hook_mode(dict(placed)):
        return True
    if hook_event(dict(wanted)) != hook_event(dict(placed)):
        return True
    for key in ("tools", "path_regex", "warn_message", "deny_message"):
        if key in wanted and wanted.get(key) != placed.get(key):
            return True
    # S-247: an optional key, so dropping it is a change too.
    return wanted.get("field") != placed.get("field")


def replace_made(home: Path | str, record_id: str, fields: dict) -> Record | None:
    """The lesson a ``replace`` line made, iff the line is fully applied
    (E1, D-AUTHOR §2.2) -- else ``None``. Applied means: *record_id* reads
    ``superseded_by`` a lesson that ``supersedes`` it with this line's text
    (:func:`verbs.replace_applied_as`), and every ``also`` lesson reads
    ``superseded_by`` that same lesson. A half-applied merge is not
    applied: re-dispatched, the verb finishes it. The ONE state read
    :func:`classify` makes, and the steward's and the overseer's recovery
    readers make (E1 fold 1, gate D1), so the three cannot disagree."""
    home = Path(home)
    made = verbs.replace_applied_as(home, record_id, fields)
    if made is None:
        return None
    for also_id in fields.get("also") or []:
        try:
            also_record = read_record_or_refuse(find_record_path(home, also_id))
        except LedgerOpsError:
            return None
        if also_record.superseded_by != made.id:
            return None
    return made


def classify(
    home: Path, item: SheetItem, *, actor: str = "human",
    hook_activation: bool = False,
) -> bool:
    """True iff *item* is ALREADY-APPLIED (§3.3b) — a STATE READ, never
    a parse of a refusal message. An unresolvable record id is never
    already-applied — it surfaces as the item's own refusal at dispatch.
    A record file that exists but does not read back raises
    :class:`ledger_ops.UnreadableRecord` (S-71 §8.2; re-exported here).

    ``actor``/``hook_activation`` (fold r1, F4): read ONLY for a
    ``route`` item resolving to the ``hook`` destination under
    ``actor == "overseer"`` -- every other verb, and every OTHER actor
    (including the default), is byte-unchanged by these two parameters;
    see the ``route`` branch below for what they change.

    In a preview (E0b, W-316) the lesson read is the one the earlier lines
    of the sheet would leave, so a second ``revise`` of the same text
    classifies already-applied there exactly as it does in the run."""
    try:
        path = find_record_path(home, item.id)
    except LedgerOpsError:
        return False
    record = read_record_or_refuse(path)
    verb = item.verb
    f = item.fields

    if verb == "route":
        if record.status != "routed":
            return False
        # `dest` is OPTIONAL on a route sheet item (code gate r2,
        # MAJ-r2-1 -- §4.4's own example sheet carries a dest-less
        # `{verb: route, collapse: merge-...}` line). But already-
        # applied is decided ONLY against a destination the sheet
        # itself named, never a guess: a dest-less item against an
        # ALREADY-routed record gets the SAME treatment §3.3b gives any
        # other unresolvable comparison -- not already-applied, so it
        # reaches the verb at dispatch and refuses there naming the
        # actual state, never a silent skip (code gate r1 N7). A
        # dest-less item against a PENDING record still classifies
        # False here (status != "routed" above) and applies normally,
        # resolving its destination from the proposal sibling exactly
        # as `route` itself would without `--dest`.
        if f.get("dest") is None:
            return False
        resolved = _resolved_route_dest(home, path, item)
        if resolved is None:
            return False
        want_dest, want_ref = resolved
        routing = record.routing or {}
        if routing.get("destination") != want_dest:
            return False
        if sys.platform == "win32" and want_dest == REFUSED_HOOK_DESTINATION:
            from ._windows_integration import hooks_off

            if hooks_off():  # never "already applied": dispatch refuses it for the platform
                return False
        if want_dest == REFUSED_HOOK_DESTINATION and actor in HOOK_ROUTING_ACTORS:
            # Fold r1 (F4): the route leg landed (status/destination
            # already matched above), but for the OVERSEER's own path
            # "already applied" also means the ACTIVATION leg matches
            # the CURRENT gate -- a failed or never-attempted
            # activation, or one parked under a gate that has since
            # flipped, is NOT already-applied: `_dispatch` re-attempts
            # the activation leg only (the route leg is skipped there,
            # since `verbs.route` itself would refuse a second attempt
            # against an already-routed record).
            if hook_input_changes_placed(record, f):
                # W-294: a new match or message for a placed hook is a
                # change to make (a reroute under the line's case), not a
                # line that already landed.
                return False
            registered = _hook_activation_registered(record)
            if registered is None:
                return False
            # Orchestrator residual after the fold (merge fdab290): a
            # FULLY registered hook is complete whatever the CURRENT
            # gate says -- the gate governs whether a re-run may
            # register, never whether a registered hook should be
            # re-placed as "delegated" (that would write a false
            # placed-only note over a live registration on every
            # re-run once the human switches the gate off; the human's
            # rollback is `hook deactivate`, not the gate). A placed-only
            # hook is at the gate's state only while the gate is off.
            return registered or not hook_activation
        if want_dest == "reference":
            # A forbidden shelf decision must reach the actor's refusal even
            # when the lesson already occupies exactly that shelf.
            if actor in REFERENCE_REFUSED_ACTORS:
                return False
            return (routing.get("reference_file") or DEFAULT_REFERENCE_BASENAME) == (
                want_ref or DEFAULT_REFERENCE_BASENAME
            )
        if want_dest == "new-skill":
            return routing.get("new_skill") == want_ref
        if want_dest == "claude-md":
            # U3b: a re-decision may move a lesson between claude-md's own
            # variants (a CLAUDE.md line -> a path-scoped rule); the same
            # destination word is not the same place.
            if _claude_md_qualifier(routing) != want_ref:
                return False
            return f.get("rules_paths") is None or list(routing.get("rules_paths") or ()) == f["rules_paths"]
        return True
    if verb == "reject":
        return record.status == "rejected"
    if verb == "defer":
        if record.status != "deferred":
            return False
        until = f.get("until")
        if until is not None:
            return str(record.deferred_until) == str(until)
        du = record.deferred_until
        if du is None:
            return False
        try:
            return date.fromisoformat(str(du)) >= datetime.now(timezone.utc).date()
        except ValueError:
            return False
    if verb == "undefer":
        return record.status == "pending" and (record.deferred_count or 0) >= 1
    if verb == "reopen":
        if record.status != "pending":
            return False
        return any(h.get("event") == "resolution" for h in record.history)
    if verb == "retire":
        # S-67: `covered_by` is REQUIRED (REQUIRED_KEYS), so `f["covered_by"]`
        # is always present by the time classify reaches here -- already-
        # applied iff the record is superseded by EXACTLY that surface (a
        # second run naming a DIFFERENT surface is not "already applied";
        # it reaches `_dispatch` and `verbs.retire` refuses it there, same
        # precedent as a dest-less `route` against an already-routed
        # record above).
        if record.status != "superseded":
            return False
        try:
            surface = build_covered_by(f["covered_by"])
        except RecordValidationError:
            return False  # malformed sheet value: not this function's refusal
        return record.superseded_by == surface
    if verb == "supersede":
        return (
            record.status == "superseded"
            and record.superseded_by == f["new_id"]
        )
    if verb in ("rehome", "rescope"):
        to = f["to"]
        try:
            _target_scope, target_bucket, _project_path = verbs._resolve_move_target(
                home, to
            )
        except verbs.VerbError:
            return False
        return path.parent.parent == target_bucket
    if verb == "note":
        key = f.get("key")
        if key is None:
            # a human `note` has no key — never derivable from state
            # (§3.3b row 10: the one verb whose effect is not derivable
            # from record state), so it is NEVER already-applied.
            return False
        return record.note_has_key(key)
    if verb == "confirm-recurrence":
        event = f["event"]
        return any(r.get("ref") == event for r in record.recurrences)
    if verb == "dismiss-suspect":
        event = f["event"]
        return any(d.get("ref") == event for d in record.dismissed_suspects)
    if verb == "confirm-held":
        return record.last_confirmed is not None
    if verb == "link-contradicts":
        target = f["target"]
        return target in record.contradicts
    if verb == "followup-done":
        return record.follow_up is None and record.follow_up_done is not None
    if verb == "premises" and f.get("action") == "restore-region":
        # S-104: applied iff the lesson's managed block is
        # `clean` and holds exactly the ledger's rendering -- so a re-run
        # after an earlier line of the same case put the block right is
        # never refused, and a crash after the ledger commit is finished by
        # the post-run recompile, not by a second restore.
        return verbs.region_restored(home, item.id)
    if verb == "premises":
        # S-104: every `set` or `rebaseline` runs its probes
        # and records what they saw NOW, so its effect is not derivable from
        # state (like a key-less `note`), with one exception: `set` of `[]`
        # on a lesson that already records `[]` has nothing left to write.
        return (
            f.get("action") == "set" and f.get("premises") == []
            and record.premises == []
        )
    if verb == "replace":
        # E1 (D-AUTHOR §2.2): applied iff the line's lesson reads
        # `superseded_by` a lesson that `supersedes` it with this line's
        # text, and every `also` lesson reads `superseded_by` that same lesson. A
        # half-applied merge is not applied: the verb finishes it.
        made = replace_made(home, item.id, f)
        if made is None:
            return False
        if (
            f.get("dest") == REFUSED_HOOK_DESTINATION and actor in HOOK_ROUTING_ACTORS
            and (made.routing or {}).get("destination") == REFUSED_HOOK_DESTINATION
        ):
            # S-243: as for a hook route (Fold r1 F4 above): the hook the
            # replace placed is applied only when its activation leg matches
            # the current gate; otherwise `_dispatch_replace` re-attempts the
            # activation alone on the lesson the replace made.
            if hook_input_changes_placed(made, f):
                # Fix round (blind review MINOR-1, as W-294 for a route
                # line): another block than the placed one is not applied.
                return False
            registered = _hook_activation_registered(made)
            if registered is None:
                return False
            return registered or not hook_activation
        return True
    if verb == "restate":
        # S-108 (C4): applied iff the closed lesson already carries
        # the note this line's text leaves (`verbs.restate_applied`). The state
        # is the old lesson's, not the new one's: the new lesson may be decided
        # (or rejected again) by now, and the line is still applied.
        return verbs.restate_applied(home, item.id, f)
    if verb == "revise":
        # U3 (carried from the U4 gate, gate-u4-r1.md F5): `revise` was
        # added to PERMITTED_VERBS by U4 without a `classify` branch, so
        # this line WAS reachable for a `revise` item until now. Status
        # first: `verbs.revise` admits only LIVE_STATUSES (pending/
        # deferred; `records.DRAFT_STATUSES` — the same two values under
        # a different module's name), so a revise item against anything
        # else is never "already applied" here -- it reaches `_dispatch`
        # and refuses there, naming the real status, same precedent as
        # `rehome`/`rescope` above. Otherwise: already-applied iff the
        # named section's text already matches -- the SAME
        # `new_body == record.body` comparison `verbs.revise` itself
        # uses to refuse "nothing to revise" (verbs.py:8093-8097) — so a
        # second run of an already-applied revise sheet classifies
        # already-applied (S-54's idempotence guarantee) instead of
        # reaching `verbs.revise` and getting THAT refusal instead.
        if record.status not in LIVE_STATUSES:
            return False
        try:
            new_body = verbs._revise_body(record, f["section"], f["text"])
        except verbs.VerbError:
            return False
        return new_body == record.body
    return False  # pragma: no cover — unreachable: every PERMITTED_VERBS
    # member has its own branch above (revise included, U3) — load_sheet
    # already gated the verb set to PERMITTED_VERBS, so no OTHER value
    # can reach this function at all.


def _classify_or_refuse(
    home: Path, item: SheetItem, *, actor: str, hook_activation: bool,
) -> tuple[bool, ItemResult | None]:
    """:func:`classify`, or -- when the item's record file does not read
    back (S-71 §8.2) -- ``(False, <that item's refused result>)``, so the
    caller receipts it and moves on to the next item."""
    try:
        applied = classify(
            home, item, actor=actor, hook_activation=hook_activation,
        )
    except UnreadableRecord as exc:
        # rc 64: the code `_dispatch` gives every LedgerOpsError refusal.
        return False, ItemResult(
            n=item.n, id=item.id, verb=item.verb, rc=64,
            state="refused", detail=refusal_text(exc),
            kind=refusal_kind(exc, rc=64, state="refused"),
        )
    return applied, None


#: U5 fold r1 (F1): the ONLY verbs `_dispatch` ever forwards
#: `reconsider_case` to — one set, consulted by BOTH
#: `_reconsider_case_for` (below), which `_dispatch` and `dry_run`'s
#: preview (`_preview_checks`) both call, so the two can never drift
#: apart again. Before this fix
#: `_reconsider_case_for` decided purely on the RECORD's status, never
#: the VERB — `dry_run` previewed `would-apply` for `revise`/`rescope`/
#: `rehome` against a routed record under a valid reconsider case even
#: though `_dispatch` never forwards `reconsider_case` to any of the
#: three (they gained no such parameter) and the real run refused.
_RECONSIDER_FORWARDING_VERBS = frozenset(
    # U3b (S-72): `route` joins -- under a valid reconsider case over a
    # ROUTED lesson, a route line is that lesson's re-decision, and
    # `_dispatch_reroute` moves it (`verbs.reroute`).
    {"reject", "defer", "retire", "supersede", "route"}
)


def _reconsider_case_for(
    home: Path,
    record_id: str,
    case: str | None,
    verb: str,
    reconsidered: frozenset[str] = frozenset(),
) -> str | None:
    """U5: forward the sheet's own top-level ``case:`` into a resolution
    verb's ``reconsider_case`` ONLY when it could genuinely apply —
    *verb* is one of :data:`_RECONSIDER_FORWARDING_VERBS` (fold r1,
    F1) AND the record's CURRENT status (read fresh, before dispatch)
    is ``routed`` AND *case* actually validates as a ``kind:
    reconsider`` case over THIS record (:func:`cases.
    require_reconsider_case`, pre-checked here, read-only). A record
    not currently ``routed`` never needs the widening at all:
    `reject`/`defer`'s own unwidened gate already admits
    `pending`/`deferred` on its own, and `graduate`/`supersede`'s
    admits `routed` UNCONDITIONALLY regardless of any case — ``None``
    changes nothing about what any of the four verbs do next in either
    case. A verb outside the forwarding set (`revise`/`rescope`/
    `rehome`/…) never gained a `reconsider_case` parameter at all —
    forwarding one to `_dispatch`'s own branch for it would be a
    ``TypeError``, not a refusal, so this returns ``None`` before ever
    reading the record.

    This is a STRICTER pre-check than a literal "pass `case` through
    unconditionally" would be, and deliberately so: a sheet's top-level
    ``case:`` threads receipts to that case's Application section
    (S-65) independent of its ``kind`` — an ordinary ``kind:
    resolution`` case (U3's own shape, and the everyday hand-weave
    graduate/supersede of an already-routed record) would otherwise
    trip a resolution verb's reconsider-only refusal for a record the
    case was never about, for reasons that have nothing to do with U5.
    A genuinely WRONG reconsider case over a routed record still
    refuses either way: `reject`/`defer` fall back to their ordinary
    unwidened "record ... is 'routed'" refusal (the verb never learns a
    case was even in play) rather than the more specific "wrong kind /
    wrong record" wording `_reconsider_case_check` would have produced
    — reported here, not silently matched, since `build-u5.md` does not
    test this edge and this repo has no sheet combining a non-reconsider
    case with an already-routed record's item either way.

    *reconsidered* (S-73 item 6, :func:`dry_run` only): the record ids a
    staged ``kind: reconsider`` case covers, for a preview run WITHOUT
    that case (it is not in the ledger yet). A covered record that is
    routed gets :class:`verbs.PreviewReconsiderCase` -- the widening the
    real case will give it at apply time -- under the same verb and
    status gates; the placeholder is never written. :func:`run` never
    passes it."""
    if verb not in _RECONSIDER_FORWARDING_VERBS:
        return None
    if case is None and record_id not in reconsidered:
        return None
    try:
        record = current_record(find_record_path(home, record_id))
    except (LedgerOpsError, RecordError, OSError):
        return None
    if record.status != "routed":
        return None
    if case is None:
        return verbs.PreviewReconsiderCase(verbs.PREVIEW_RECONSIDER_CASE_ID)
    try:
        cases.require_reconsider_case(home, case, record_id)
    except cases.CaseError:
        return None
    return case


#: Who may move a placed lesson no case covers, and under which case kind
#: (:func:`_resolution_reroute_for`): the steward under a resolution case
#: (S-104), the overseer under a maintenance case (W-296, 2026-11-14).
_UNCOVERED_MOVE_CASE_KIND: dict[str, str] = {
    "steward": "resolution",
    "overseer": "maintenance",
}


def uncovered_placed(home: Path, record_id: str) -> bool:
    """Whether *record_id* is placed (routed) and no case a reconsider could
    supersede covers it -- the lessons :func:`_resolution_reroute_for` lets
    the overseer move under a maintenance case. Read only."""
    try:
        record = current_record(find_record_path(home, record_id))
    except (LedgerOpsError, RecordError, OSError):
        return False
    return record.status == "routed" and not _covered_by_another_case(home, record_id, None)


def _resolution_reroute_for(
    home: Path,
    record_id: str,
    case: str | None,
    verb: str,
    actor: str,
    rerouted: frozenset[str] = frozenset(),
) -> bool:
    """S-104 (02 §3a.10.7, "`route`: the lesson moves (`batch`
    applies it as `reroute`)"): a steward's `route` line on a ROUTED lesson
    under a `kind: resolution` case that names the lesson and supersedes
    nothing is that lesson's move, applied as :func:`_dispatch_reroute`. It
    is the case-less half of the `premise-moved` input: a placed lesson no
    case covers has no case for a `kind: reconsider` to supersede, so its
    decision is a resolution case (S-88's rule, extended), and without this
    its `route` line reached `verbs.route`, which refuses a routed lesson.

    Only the steward, only for a resolution case, and only while no OTHER
    case covers the lesson (one a `kind: reconsider` could supersede,
    :func:`_covered_by_another_case`): a covered placed lesson moves through
    a reconsider case and nothing else, as U3b pinned
    (`test_a_route_on_a_routed_lesson_without_a_reconsider_case_is_still_refused`).
    The steward's stage check (`steward._steward_move_problem`) also refuses
    such a line on every placed lesson but a `premise-moved` input no case
    covers, before the case is recorded. A person's or the overseer's sheet
    is unchanged (a person reroutes with `self-learn reroute`). *rerouted*
    (:func:`dry_run` only, like ``reconsidered``): the record ids a staged
    resolution case covers when it is not recorded yet; :func:`run` never
    passes it and reads the recorded case instead.

    2026-11-14 (W-296): the overseer gets the same move under its own
    case kind for a lesson no case covers, a ``kind: maintenance`` case
    that names the lesson and supersedes nothing (the kind its brief
    already gives "a lesson no correctable case covers"). Before, a placed
    lesson that a person or an agent routed by hand before decisions were
    recorded could never be moved by the overseer at all: it has no case
    for a reconsider to supersede, so the 2026-11-13 runs deferred the
    Hyprland display skill twice ("no placing decision for any of them
    could be identified"). A covered lesson still moves only through a
    reconsider of the case that covers it."""
    if verb != "route" or actor not in _UNCOVERED_MOVE_CASE_KIND:
        return False
    if case is None and record_id not in rerouted:
        return False
    try:
        record = current_record(find_record_path(home, record_id))
    except (LedgerOpsError, RecordError, OSError):
        return False
    if record.status != "routed":
        return False
    if case is not None:
        try:
            view = cases.show(home, case, evidence_only=True)
        except (cases.CaseError, OSError, ValueError):
            return False
        front = view.frontmatter
        if (
            front.get("kind") != _UNCOVERED_MOVE_CASE_KIND[actor] or front.get("supersedes")
            or record_id not in [str(rid) for rid in front.get("records") or []]
        ):
            return False
    return not _covered_by_another_case(home, record_id, case)


def _covered_by_another_case(home: Path, record_id: str, case: str | None) -> bool:
    """Whether a case other than *case* covers *record_id* the way a `kind:
    reconsider` case could supersede it: not superseded, passes its
    freeze-hash check, names the lesson (`cases.require_reconsider_predecessor`,
    the test `steward._covering_cases` uses). An unreadable case index errs
    toward "covered", which keeps the reroute refused."""
    try:
        rows = cases.list_cases(home, record_id=record_id, only_ok=True)
    except (cases.CaseError, OSError, ValueError):
        return True
    for row in rows:
        other = row.get("case")
        if not isinstance(other, str) or other == case or row.get("superseded_by"):
            continue
        try:
            predecessor = cases.require_reconsider_predecessor(home, other, [record_id])
        except (cases.CaseError, OSError):
            continue
        if not predecessor.get("superseded_by"):
            return True
    return False


def _dispatch_hook_activation(
    home: Path,
    item: SheetItem,
    *,
    actor: str,
    hook_activation: bool,
    route_result: "verbs.VerbResult | None",
    record_id: str | None = None,
) -> "ItemResult":
    """Fold r1 (F4, F5, F9): the activation leg of an overseer hook
    route, factored out of :func:`_dispatch` (pyright's own complexity
    limit flagged `_dispatch` once this logic was inlined there too).

    *record_id*: the lesson whose hook is activated when it is not the
    line's own id -- the lesson a ``replace`` line made (S-243).

    *route_result* is the FRESH route's own :class:`verbs.VerbResult`
    when this call just landed a NEW route commit, or ``None`` when the
    record was ALREADY routed to ``hook`` and only the activation leg
    is being re-attempted (F4 — `verbs.route` itself would refuse a
    second attempt against an already-routed record, so `_dispatch`'s
    route branch never calls it in that shape).

    Any exception from the activation call — not only
    :class:`verbs.VerbError` — refuses THIS item rather than escaping
    :func:`run` (F5); the runtime undo, if any, has already run inside
    :func:`hook_activation.activate` itself by the time this catches
    it. On success, F9: both commits' worth of post-notes ride the ONE
    item result when *route_result* is given — route's own (the
    exact-bytes preview a human reviewing this route sees today; its
    manual-steps text is dropped, S-102, because the activation
    right after it already did those steps) alongside hook_activate's; route's own commit sha
    rides `detail` since :class:`ItemResult` has only one `sha` slot
    and hook_activate's is the more RECENT of the two commits."""
    verb = item.verb
    f = item.fields
    rid = record_id or item.id
    try:
        hook_result = verbs.hook_activate(
            home, rid, register=hook_activation, no_push=True,
            unchanged_registration=bool(route_result and route_result.hook_registration_unchanged),
            by=(f.get("by") or actor),
        )
    except Exception as exc:  # noqa: BLE001 — F5: nothing escapes `run`
        if route_result is None:
            detail = (
                f"{rid}: already routed; the activation re-attempt "
                f"failed — {exc}"
            )
        else:
            detail = (
                f"{rid}: routed (commit {route_result.commit_sha}) "
                f"but activation failed — {exc}"
            )
        return ItemResult(
            n=item.n, id=item.id, verb=verb, rc=1, state="refused",
            sha=route_result.commit_sha if route_result is not None else None,
            committed_before_refusal=route_result is not None,
            detail=detail,
            warnings=(list(route_result.warnings) if route_result is not None else []),
            kind=refusal_kind(exc, rc=1, state="refused"),
        )
    if route_result is None:
        notes = list(hook_result.post_notes)
        detail = "already routed — re-attempting activation only" + (
            "; " + "; ".join(notes) if notes else ""
        )
    else:
        # S-102: the route's own "two manual steps remain" text is
        # dropped here. The activation that ran after it either did both
        # steps (registered) or says, in its own receipt, the one step it
        # left (placed only). Joining the two printed advice that was
        # already done -- or never needed.
        notes = verbs.without_hook_manual_steps(
            list(route_result.post_notes)
        ) + list(hook_result.post_notes)
        detail = f"route commit {route_result.commit_sha}" + (
            "; " + "; ".join(notes) if notes else ""
        )
    return ItemResult(
        n=item.n, id=item.id, verb=verb, rc=0,
        sha=hook_result.commit_sha, state="applied", detail=detail,
        warnings=(
            (list(route_result.warnings) if route_result is not None else [])
            + list(hook_result.warnings)
        ),
    )


def _dispatch_reroute(
    home: Path,
    item: SheetItem,
    *,
    actor: str,
    hook_activation: bool,
    is_hook_dest: bool,
    execution: execution_evidence.ExecutionRef | None = None,
    why: str = "reconsider",
) -> "ItemResult":
    """U3b (S-72, 2026-09-28): a `route` line under a valid `kind:
    reconsider` case over a ROUTED lesson re-decides where it lives (*why*,
    the receipt's word for it: S-104's case-less
    `premise-moved` move, :func:`_resolution_reroute_for`, says so) --
    `verbs.reroute`, which retires the old placement and writes the new
    one in one motion. Factored out of :func:`_dispatch` for the same
    complexity reason as its siblings. A reroute INTO a hook needs the
    line's compile input and, for the steward or the overseer, runs the
    activation leg exactly as a fresh hook route does (the gate decides
    placed-only or activated). Which destinations the old placement can
    be retired FROM is `verbs._retirement_preflight`'s business: a lesson
    it cannot undo refuses here, before any lock."""
    f = item.fields
    by = f.get("by") or (actor if actor != "human" else None)
    if is_hook_dest:
        # Fix round (blind review MAJOR-3): the replace's rule, for the
        # reroute that has the same shape.
        _refuse_inert_hook_move(home, item, [item.id], hook_activation=hook_activation)
    result = verbs.reroute(
        home, item.id, dest=_reroute_dest(item), by=by, note=f.get("note"),
        no_push=True, hook_input=f.get("hook"), rules_paths=f.get("rules_paths"),
        register_hook=hook_activation,
        allow_empty_glob=f.get("allow_empty_glob") is True,
        execution=execution,
    )
    if is_hook_dest and actor in HOOK_ROUTING_ACTORS:
        return _dispatch_hook_activation(
            home, item, actor=actor, hook_activation=hook_activation,
            route_result=result,
        )
    return ItemResult(
        n=item.n, id=item.id, verb=item.verb, rc=0, sha=result.commit_sha,
        state="applied", detail=f"rerouted ({why}): {result.commit_message}",
        warnings=list(result.warnings),
    )


def _dispatch_reroute_if_moved(
    home: Path,
    item: SheetItem,
    *,
    case: str | None,
    verb: str,
    actor: str,
    hook_activation: bool,
    is_hook_dest: bool,
    execution: execution_evidence.ExecutionRef | None,
) -> "ItemResult | None":
    """The `route` line that MOVES a routed lesson, applied as
    :func:`_dispatch_reroute`: under a valid `kind: reconsider` case (U3b,
    S-72), or under the `kind: resolution` case of a `premise-moved` input
    no case covers (S-104, :func:`_resolution_reroute_for`);
    ``None`` for every other route, which :func:`_dispatch` applies as a
    route. Factored out of :func:`_dispatch` (S-104 fix
    round 1): with cures-a's execution trailer and u4's resolution reroute
    both merged in, pyright found that function too complex to analyse."""
    if _reconsider_case_for(home, item.id, case, verb) is not None:
        return _dispatch_reroute(
            home, item, actor=actor, hook_activation=hook_activation,
            is_hook_dest=is_hook_dest, execution=execution,
        )
    if _resolution_reroute_for(home, item.id, case, verb, actor):
        return _dispatch_reroute(
            home, item, actor=actor, hook_activation=hook_activation,
            is_hook_dest=is_hook_dest, execution=execution,
            why="premise moved" if actor == "steward" else "a lesson no case covers",
        )
    return None


def _dispatch_retire(
    home: Path,
    item: SheetItem,
    f: dict,
    actor: str,
    case: str | None,
    verb: str,
    execution: execution_evidence.ExecutionRef | None,
) -> "verbs.VerbResult":
    """Dispatch retirement with its required covering surface and actor checks.
    Kept separate to bound the parent dispatcher's type-checking complexity."""
    _refuse_agent_shelf_cover(item, actor)
    return verbs.retire(
        home, item.id, covered_by=f["covered_by"],
        note=f.get("note"), by=(f.get("by") or actor), no_push=True,
        reconsider_case=_reconsider_case_for(home, item.id, case, verb),
        execution=execution,
    )


def _fold_context(home: Path, item: SheetItem) -> AbstractContextManager[object]:
    """S-104: :func:`verbs.fold_region` for a ``replace`` line
    with ``adopt_region: true`` (its checks, then the approval of exactly the
    hand-edited block the daily check confirmed), else nothing. The run and
    its preview both wrap the replace in it."""
    f = item.fields
    if item.verb != "replace" or not f.get("adopt_region"):
        return nullcontext()
    return verbs.fold_region(
        home, item.id, also=f.get("also"), to=f.get("to"), dest=f.get("dest"),
        rules_paths=f.get("rules_paths"),
    )


def _dispatch_replace(
    home: Path,
    item: SheetItem,
    *,
    actor: str,
    execution: execution_evidence.ExecutionRef | None,
    hook_activation: bool = False,
) -> "ItemResult":
    """E1: the ``replace`` leg of :func:`_dispatch`, factored out for the
    same reason its siblings were (pyright's per-function complexity
    ceiling: even building its own result inline there tripped it). The
    actor's refusal of a reference shelf runs first, on the destination the
    new lesson would take (S-77), as for a route. ``by`` defaults to the
    runner's actor for a non-human runner, as on `route`. A refusal raises
    to :func:`_dispatch`, which maps it like every other verb's."""
    _refuse_agent_replace(item, actor)
    _refuse_region_lines(item, actor)
    f = item.fields
    _refuse_agent_reference(
        item.id, verbs.replace_destination(home, item.id, f.get("dest")), actor
    )
    if f.get("dest") == REFUSED_HOOK_DESTINATION:
        made = _replace_to_hook_gate(home, item, actor=actor, hook_activation=hook_activation)
        if made is not None:
            retried = _dispatch_hook_activation(
                home, item, actor=actor, hook_activation=hook_activation,
                route_result=None, record_id=made.id,
            )
            retried.detail = f"{_replace_detail(made.id, None)}; {retried.detail}"
            return retried
    try:
        # S-104: a fold (`adopt_region: true`) runs inside
        # `verbs.fold_region`, which checks the block and lets the replace
        # compile over exactly the hand edit the daily check confirmed.
        with _fold_context(home, item):
            result = verbs.replace_lesson(
                home, item.id, because=f["because"], also=f.get("also"),
                trigger=f.get("trigger"), instruction=f.get("instruction"),
                fact=f.get("fact"), context=f.get("context"), text_from=f.get("text_from"),
                type=f.get("type"), kind=f.get("kind"), to=f.get("to"), dest=f.get("dest"),
                rules_paths=f.get("rules_paths"), note=f.get("note"),
                by=(f.get("by") or (actor if actor != "human" else None)),
                no_push=True, execution=execution, actor=actor, hook_input=f.get("hook"),
            )
    except (verbs.VerbError, LedgerOpsError) as exc:
        made = getattr(exc, "replace_made", None)
        if not isinstance(made, str):
            raise
        # E3b fold (gate R3): an `also` leg refused after the primary
        # commit landed. The refusal is the leg's, as before; the detail
        # (the report) and the receipt's evidence also say that the new
        # lesson exists, where it is, and which lessons it did not
        # supersede -- before, the case said only `refused`.
        rc = exc.exit_code if isinstance(exc, verbs.VerbError) else 64
        return ItemResult(
            n=item.n, id=item.id, verb=item.verb, rc=rc, state="refused",
            detail=f"{refusal_text(exc)} -- {made}", evidence=made,
            committed_before_refusal=getattr(exc, "committed_before_refusal", False),
            kind=refusal_kind(exc, rc=rc, state="refused"),
        )
    if f.get("dest") == REFUSED_HOOK_DESTINATION and result.new_record_id:
        # S-243: the hook the replace placed runs the same activation leg
        # as a hook route by the steward or the overseer.
        activated = _dispatch_hook_activation(
            home, item, actor=actor, hook_activation=hook_activation,
            route_result=result, record_id=result.new_record_id,
        )
        if activated.state == "applied":
            activated.detail = (
                f"{_replace_detail(result.new_record_id, None)}; {activated.detail}"
            )
        return activated
    return ItemResult(
        n=item.n, id=item.id, verb=item.verb, rc=0, sha=result.commit_sha,
        state="applied", warnings=list(result.warnings),
        detail=_replace_detail(result.new_record_id, result.compiled_line),
    )


def _refuse_inert_hook_move(
    home: Path, item: SheetItem, record_ids: list[str], *, hook_activation: bool,
) -> None:
    """S-243 fix round (blind review MAJOR-3): with hook activation off
    (`overseer.hook_activation`), a hook placed now is not registered and
    runs in no session. A line that takes a PLACED lesson (a CLAUDE.md
    line, a rule, a skill line) off its placement onto a hook -- a `replace`
    into a hook, or a reroute into one -- would therefore leave it loaded
    nowhere until a person switches activation on. It is refused, the same
    in the preview and the run, as `destination-unavailable`, which the
    steward's repair turn sends back to the model: keep the lesson where it
    is. A lesson already on a hook (correcting its block) and a lesson not
    yet placed (a fresh hook route, which stays placed-only as before) are
    not refused."""
    if hook_activation:
        return
    for rid in record_ids:
        try:
            record = read_record_or_refuse(find_record_path(home, rid))
        except LedgerOpsError:
            continue  # the verb refuses an unreadable lesson by name
        destination = (record.routing or {}).get("destination")
        if record.status == "routed" and destination != REFUSED_HOOK_DESTINATION:
            raise verbs.DestinationUnavailable(
                f"{item.verb} {item.id}: hook activation is off (`overseer.hook_activation`), "
                f"so a hook placed now runs in no session; moving {rid} off its {destination} "
                "placement onto a hook would leave it loaded nowhere. Keep the lesson where it "
                "is (outcome no-action, or another destination); it can move to a hook once "
                "hook activation is on"
            )


def _replace_to_hook_gate(
    home: Path, item: SheetItem, *, actor: str, hook_activation: bool,
) -> Record | None:
    """S-243: the gates a ``replace`` line into a hook passes before the
    verb runs, the same a hook ``route`` line passes in
    :func:`_dispatch_route`: refused on a platform where hooks are off,
    refused for any runner but the steward and the overseer (S-29, the one
    :func:`_hook_refused_detail` sentence). The run and the preview share
    it. Returns the lesson an earlier run of this very line already made and
    placed as its hook, when only the activation leg does not match the gate
    (:func:`classify` said so): the activation alone is then attempted on
    that lesson. ``None``: go on to the verb."""
    if sys.platform == "win32":
        from ._windows_integration import refuse_hook

        refuse_hook(item.id)
    if actor not in HOOK_ROUTING_ACTORS:
        raise verbs.VerbError(_hook_refused_detail(item.id))
    made = replace_made(home, item.id, item.fields)
    if made is not None and made.status == "routed" and (
        (made.routing or {}).get("destination") == REFUSED_HOOK_DESTINATION
    ):
        if hook_input_changes_placed(made, item.fields):
            # Fix round (blind review MINOR-1): the line asks for another
            # guard than the one its earlier run placed; a replace cannot
            # re-place it (its lesson is already superseded), so it says how.
            raise verbs.SheetLineError(
                f"replace {item.id}: the hook this line already placed for {made.id} has "
                f"another block than the line now carries -- correct it with a reconsider "
                f"`route` on {made.id} (dest: hook, the whole new `hook` input)"
            )
        return made
    _refuse_inert_hook_move(
        home, item, [item.id, *(item.fields.get("also") or [])],
        hook_activation=hook_activation,
    )
    return None


def _dispatch_restate(
    home: Path,
    item: SheetItem,
    *,
    actor: str,
    execution: execution_evidence.ExecutionRef | None,
) -> "ItemResult":
    """S-108 (C4): the ``restate`` leg of :func:`_dispatch`, factored
    out like its siblings. The actor's by-name refusal runs first
    (:data:`RESTATE_REFUSED_ACTORS`). ``by`` defaults to the runner's actor for
    a non-human runner (it names the author of the new lesson's note). A
    refusal raises to :func:`_dispatch`, which maps it like every other
    verb's. The receipt line names the lesson it made, as a replace's does."""
    _refuse_agent_restate(item, actor)
    f = item.fields
    result = verbs.restate_lesson(
        home, item.id, because=f["because"],
        trigger=f.get("trigger"), instruction=f.get("instruction"),
        fact=f.get("fact"), context=f.get("context"),
        type=f.get("type"), kind=f.get("kind"), to=f.get("to"), note=f.get("note"),
        by=(actor if actor != "human" else f.get("by")),
        no_push=True, execution=execution, actor=actor,
    )
    return ItemResult(
        n=item.n, id=item.id, verb=item.verb, rc=0, sha=result.commit_sha,
        state="applied", warnings=list(result.warnings),
        detail=_replace_detail(result.new_record_id, None),
    )


def _dispatch_record_metadata(
    home: Path, item: SheetItem, execution: execution_evidence.ExecutionRef | None
) -> "verbs.VerbResult":
    """The ``followup-done`` and ``premises`` legs of :func:`_dispatch`
    (S-104), kept out of it for pyright's per-function
    complexity ceiling, as its siblings were: adding the ``premises`` branch
    inline tipped it over. Both write a placed lesson's metadata and take no
    ``by``. A refusal raises to :func:`_dispatch`, which maps it."""
    f = item.fields
    if item.verb == "followup-done":
        return verbs.followup_done(
            home, item.id, note=f.get("note"), no_push=True,
            execution=execution,
        )
    return verbs.premises(
        home, item.id, action=f["action"], premises=f.get("premises"),
        ids=f.get("ids"), because=f.get("because"), note=f.get("note"),
        no_push=True, execution=execution,
    )


def _sheet_follow_up(f: dict) -> dict | None:
    """A route line's follow-up keys as the verb's ``follow_up`` mapping
    (moved out of :func:`_dispatch` unchanged, E1: its `replace` branch
    put that function over pyright's per-function complexity ceiling)."""
    if f.get("follow_up") is None:
        return None
    follow_up = {"action": f["follow_up"]}
    if f.get("unblocks_on") is not None:
        follow_up["unblocks_on"] = f["unblocks_on"]
    if f.get("follow_up_note") is not None:
        follow_up["note"] = f["follow_up_note"]
    return follow_up


def _replace_detail(new_id: str | None, line: str | None) -> str | None:
    """E1 (D-AUTHOR §2.4): what a replace item's receipt line carries -- the
    lesson it made and, for a managed destination, the line the compiler
    wrote -- so the case shows the after-text the program rendered."""
    if new_id is None:
        return None
    return f"made {new_id}" + (f"; line: {line}" if line else "")


def _replace_applied_detail(home: Path, item: SheetItem) -> str | None:
    """The same detail for a replace item found already applied, by the
    same state read `classify` made: a re-run of the sheet re-renders the
    case's receipt line (S-65 F1), and it keeps naming the lesson."""
    if item.verb != "replace":
        return None
    made = verbs.replace_applied_as(home, item.id, item.fields)
    if made is None:
        return None
    destination = (made.routing or {}).get("destination") if made.status == "routed" else None
    from .compilers import entry_line

    line = entry_line(made) if destination in ("claude-md", "skill-md", "new-skill") else None
    return _replace_detail(made.id, line)


def _only_switches_on(home: Path, item: SheetItem, *, is_hook_dest: bool, actor: str) -> bool:
    """Whether a hook `route` line has nothing left but its activation
    (fold r1, F4): the lesson is already placed as that hook, and only its
    activation does not match the current gate -- it failed, or it was
    placed while the gate was off. :func:`classify` said the line is not
    applied yet; `verbs.route` would refuse a routed lesson and a move would
    ask for a new hook block, so the run and the preview both ask this
    before either.

    W-294: a line carrying a different guard for a placed hook is not an
    activation retry. It goes on to the reroute (under a reconsider case, or
    the moves :func:`_resolution_reroute_for` admits), which re-places the
    hook from the line's compile input; without such a case `verbs.route`
    refuses it by name."""
    if not is_hook_dest or actor not in HOOK_ROUTING_ACTORS:
        return False
    record = current_record(find_record_path(home, item.id))
    return (
        record.status == "routed"
        and (record.routing or {}).get("destination") == REFUSED_HOOK_DESTINATION
        and not hook_input_changes_placed(record, item.fields)
    )


def _dispatch_route(
    home: Path,
    item: SheetItem,
    *,
    case: str | None,
    actor: str,
    hook_activation: bool,
    execution: execution_evidence.ExecutionRef | None,
) -> "ItemResult | verbs.VerbResult":
    """The ``route`` leg of :func:`_dispatch`: an :class:`ItemResult` when
    the line is finished here (a hook activation, a reroute), else the
    route's :class:`verbs.VerbResult` for :func:`_dispatch` to receipt.
    Factored out at the 2026-10-31 integration: with SK2's new-skill
    refusal, U8's reroute helper and the restate and premises branches all
    merged, pyright found :func:`_dispatch` too complex to analyse. Its
    refusals raise to :func:`_dispatch`, which maps them as before."""
    verb = item.verb
    f = item.fields
    route_path = find_record_path(home, item.id)
    resolved = _resolved_route_dest(home, route_path, item)
    # 2026-10-06: before the reconsider branch below, so a fresh
    # route, a reroute and a reconsider's correcting route are
    # all refused alike.
    _refuse_agent_reference(item.id, resolved, actor)
    # SK2: likewise, before the reconsider branch.
    _refuse_agent_new_skill(home, item.id, resolved, actor)
    is_hook_dest = resolved == (REFUSED_HOOK_DESTINATION, None)
    if sys.platform == "win32":
        from ._windows_integration import refuse_hook, wanted_hook

        if is_hook_dest or (resolved is None and wanted_hook(home, item.id, f.get("dest"))):
            refuse_hook(item.id)
    if is_hook_dest and actor not in HOOK_ROUTING_ACTORS:
        raise verbs.VerbError(_hook_refused_detail(item.id))
    if _only_switches_on(home, item, is_hook_dest=is_hook_dest, actor=actor):
        # Only the activation leg runs, through the SAME idempotent
        # `verbs.hook_activate`: a placed symlink is re-verified, not
        # re-placed.
        return _dispatch_hook_activation(
            home, item, actor=actor, hook_activation=hook_activation,
            route_result=None,
        )
    rerouted = _dispatch_reroute_if_moved(
        home, item, case=case, verb=verb, actor=actor,
        hook_activation=hook_activation, is_hook_dest=is_hook_dest,
        execution=execution,
    )
    if rerouted is not None:
        return rerouted
    follow_up = _sheet_follow_up(f)
    result = verbs.route(
        home, item.id,
        dest=f.get("dest"),
        # Fold r1 (F3, ruling 6): the actor is the default `by`
        # here TOO, but only for a non-human caller -- a
        # default-`"human"` run keeps `route`'s own
        # dest-is-not-None heuristic byte-for-byte (S-29's
        # `resolved_by` fallback below still decides it), since
        # `route`/`revise` are the two verbs excluded from the
        # EIGHT-verb widening above (their own `by` feeds a
        # DIFFERENT mechanism — `Record.set_routing`'s schema
        # field, never the commit trailer).
        by=(f.get("by") or (actor if actor != "human" else None)),
        note=f.get("note"), no_push=True, follow_up=follow_up,
        collapse=f.get("collapse"),
        allow_empty_glob=f.get("allow_empty_glob") is True,
        execution=execution,
        hook_input=f.get("hook"),
        rules_paths=f.get("rules_paths"),
    )
    if is_hook_dest and actor in HOOK_ROUTING_ACTORS:
        # 13 §7.4 "The path" — the overseer's own runner call is
        # the ONE caller that carries a hook route through to
        # activation: route's own commit above is unchanged from
        # the human path (the script it commits is identical
        # either way); `_dispatch_hook_activation` runs the SAME
        # `hook_activation` module O-2a built, inside
        # `verbs.hook_activate`'s own lock/handoff/undo, and
        # (F5) wraps any failure so it refuses THIS item rather
        # than escaping `run` — route's own commit stands
        # (exactly the state a human's own two-step sequence —
        # route now, `hook activate` later — already leaves it
        # in) either way.
        return _dispatch_hook_activation(
            home, item, actor=actor, hook_activation=hook_activation,
            route_result=result,
        )
    return result


def _dispatch(
    home: Path,
    item: SheetItem,
    *,
    case: str | None = None,
    actor: str = "human",
    hook_activation: bool = False,
    execution: execution_evidence.ExecutionRef | None = None,
) -> ItemResult:
    """Call the SAME ``verbs.*`` function the CLI calls, with
    ``no_push=True``, inside that verb's own ``_ledger_write`` span,
    catching the SAME exception set ``cli._cmd_verb`` catches and mapping
    it to the SAME integer.

    ``case`` (U5): the sheet's own top-level ``case:`` (``run``/
    ``dry_run`` pass ``items.case``) — threaded into
    ``reject``/``defer``/``graduate``/``supersede``'s own
    ``reconsider_case`` via :func:`_reconsider_case_for`, which decides
    PER ITEM whether forwarding it could matter. A ``kind: reconsider``
    case naming a wrong record, or one whose ``kind`` is not
    ``reconsider`` at all, refuses inside the verb itself
    (:func:`self_learn.verbs._reconsider_case_check`) with a message
    naming which check failed — no separate refusal lives here.

    ``actor``/``hook_activation`` (O-2b, 13 §7.4): *actor* is validated
    once, up front, by :func:`run`/:func:`dry_run` — never here — and
    serves two roles on every item this function dispatches: (1) it is
    the default ``by`` for any item whose sheet text names none, on the
    EIGHT resolution verbs that write a ``By: <actor>`` git commit
    trailer (reject/defer/undefer/reopen/graduate/supersede/rehome/
    rescope) — every existing caller passes no ``actor`` and gets the
    unwidened default ``"human"``, so a by-less item on one of those
    eight now carries ``By: human`` where it carried nothing before
    (build-o2b.md's own line: "it is the default `by` for every item
    that names none" — see this build's report for the carried test
    this widens); ``route``/``revise`` never join this EIGHT-verb
    trailer widening — their own ``by`` parameter feeds a DIFFERENT
    mechanism (``route``'s resolves ``Record.set_routing``'s schema
    field via its own dest-is-not-None heuristic; ``revise``'s rides
    the proposal's ``revised_by`` stamp; neither ever writes the commit
    trailer this widening is about) — but fold r1 (F3, ruling 6) gives
    each its OWN narrower actor default at its own call site below:
    ``by = f.get("by") or (actor if actor != "human" else None)`` —
    a default-``"human"`` caller keeps each verb's existing heuristic
    byte-for-byte; a non-human runner is named; (2) it is the ONE
    condition (``actor == "overseer"``) under which a ``route`` item
    resolving to the ``hook`` destination is not refused outright
    (S-29) — the sheet text itself can never request either value
    (``actor``/``activate`` stay unknown ITEM keys; a top-level
    ``actor:`` stays a refused unknown top-level key, both unchanged by
    this build). Fold r1 (F4): a hook-dest item under ``actor==
    "overseer"`` reaching this function with the record ALREADY routed
    to ``hook`` (``classify`` decided the route leg landed but the
    activation leg does not match the CURRENT gate) skips the route
    leg entirely and only re-attempts activation, through the same
    idempotent :func:`verbs.hook_activate`. Fold r1 (F5): either
    activation call (fresh-route or re-attempt) is wrapped broadly —
    any exception, not only :class:`verbs.VerbError` — so nothing ever
    escapes :func:`run`; the runtime undo (if any) has already run
    inside :func:`hook_activation.activate` itself by the time this
    catches it."""
    verb = item.verb
    f = item.fields
    try:
        if sys.platform == "win32":  # a line moving a hook lesson, refused before its verb's hold
            from ._windows_integration import refuse_sheet_line

            refuse_sheet_line(home, verb, item.id, f)
        if verb == "route":
            routed = _dispatch_route(
                home, item, case=case, actor=actor,
                hook_activation=hook_activation, execution=execution,
            )
            if isinstance(routed, ItemResult):
                return routed
            result = routed
        elif verb == "reject":
            result = verbs.reject(
                home, item.id, note=f.get("note"), by=(f.get("by") or actor),
                no_push=True,
                reconsider_case=_reconsider_case_for(home, item.id, case, verb),
                execution=execution,
                runner=actor,  # S-109: who rejects is the runner, not the line
            )
        elif verb == "defer":
            until = f.get("until")
            result = verbs.defer(
                home, item.id, until=until, note=f.get("note"),
                by=(f.get("by") or actor),
                no_push=True,
                reconsider_case=_reconsider_case_for(home, item.id, case, verb),
                execution=execution,
            )
        elif verb == "undefer":
            result = verbs.undefer(
                home, item.id, note=f.get("note"), by=(f.get("by") or actor),
                no_push=True,
                execution=execution,
            )
        elif verb == "reopen":
            result = verbs.reopen(
                home, item.id, note=f.get("note"), by=(f.get("by") or actor),
                no_push=True,
                execution=execution,
                # S-108: the runner's actor (never the line's `by:`)
                # decides whether a person's rejection may be reopened.
                actor=actor,
            )
        elif verb == "retire":
            # Keep retirement dispatch in a helper to stay within pyright's
            # per-function control-flow complexity limit.
            result = _dispatch_retire(
                home, item, f, actor, case, verb, execution
            )
        elif verb == "supersede":
            result = verbs.supersede(
                home, item.id, f["new_id"], note=f.get("note"),
                by=(f.get("by") or actor),
                no_push=True,
                reconsider_case=_reconsider_case_for(home, item.id, case, verb),
                execution=execution,
            )
        elif verb == "rehome":
            result = verbs.rehome(
                home, item.id, to=f["to"], note=f.get("note"),
                by=(f.get("by") or actor),
                no_push=True,
                execution=execution,
            )
        elif verb == "rescope":
            result = verbs.rescope(
                home, item.id, to=f["to"], note=f.get("note"),
                by=(f.get("by") or actor),
                no_push=True,
                execution=execution,
            )
        elif verb == "note":
            # S-244: the entry names the sheet's runner (the steward,
            # the overseer, an agent's shell), not `human` by default; a
            # person's sheet adds no `By:` paragraph, as before.
            result = verbs.note(
                home, item.id, append=f["append"], key=f.get("key"),
                by=(actor if actor != "human" else None),
                no_push=True,
                execution=execution,
            )
        elif verb == "confirm-recurrence":
            result = verbs.confirm_recurrence(
                home, item.id, event_ref=f["event"],
                tolerate=f.get("tolerate") is True, note=f.get("note"),
                no_push=True,
                execution=execution,
            )
        elif verb == "dismiss-suspect":
            result = verbs.dismiss_suspect(
                home, item.id, event_ref=f["event"], why=f["why"],
                note=f.get("note"), no_push=True,
                execution=execution,
            )
        elif verb == "confirm-held":
            result = verbs.confirm_held(
                home, item.id, note=f.get("note"), no_push=True,
                execution=execution,
            )
        elif verb == "link-contradicts":
            result = verbs.link_contradicts(
                home, item.id, f["target"], note=f.get("note"), no_push=True,
                execution=execution,
            )
        elif verb in ("followup-done", "premises"):
            _refuse_region_lines(item, actor)  # S-104: restore-region
            result = _dispatch_record_metadata(home, item, execution)
        elif verb == "replace":
            return _dispatch_replace(
                home, item, actor=actor, execution=execution, hook_activation=hook_activation,
            )
        elif verb == "restate":
            return _dispatch_restate(home, item, actor=actor, execution=execution)
        elif verb == "revise":
            # U3 (carried from the U4 gate): U4 added `revise` to
            # PERMITTED_VERBS/PERMITTED_KEYS/REQUIRED_KEYS but this
            # ladder had no branch for it, so a sheet naming `revise`
            # crashed HERE on the `else: raise AssertionError` below --
            # a mid-sheet abort (whatever ran before it stayed
            # committed), not a per-item refusal. `because` is
            # REQUIRED (batch.REQUIRED_KEYS["revise"]) so `f["because"]`
            # is always present by the time `run`/`_dispatch` reach it.
            result = verbs.revise(
                home, item.id, section=f["section"], text=f["text"],
                because=f["because"],
                # Fold r1 (F3, ruling 6): same non-human-only actor
                # default `route` gets above -- `revise`'s own `by`
                # rides the proposal's `revised_by` stamp, not a commit
                # trailer, but the SAME "default-human is unchanged,
                # a non-human runner is named" rule applies to it.
                by=(f.get("by") or (actor if actor != "human" else None)),
                no_push=True,
                execution=execution,
            )
        else:  # pragma: no cover — load_sheet already gated the verb set
            raise AssertionError(f"unreachable: unpermitted verb {verb!r}")
    except verbs.VerbError as exc:  # incl. SecretRefusal
        return ItemResult(n=item.n, id=item.id, verb=verb, rc=exc.exit_code,
                           state="refused", detail=refusal_text(exc),
                           kind=refusal_kind(exc, rc=exc.exit_code, state="refused"))
    except LedgerOpsError as exc:
        return ItemResult(n=item.n, id=item.id, verb=verb, rc=64,
                           state="refused", detail=refusal_text(exc),
                           kind=refusal_kind(exc, rc=64, state="refused"))
    except CompileError as exc:
        return ItemResult(n=item.n, id=item.id, verb=verb, rc=1,
                           state="refused", detail=refusal_text(exc),
                           kind=refusal_kind(exc, rc=1, state="refused"))
    except MutationError as exc:
        # U5 fold r1 (F2 leg i): a resolution verb's own write-once
        # field collision (`resolve_record`'s `resolution_note`, e.g.
        # `graduate --note` over an already-routed record that already
        # carries one — pre-existing at base, unrelated to this diff)
        # used to propagate a bare `records.MutationError` out of
        # `batch.run` entirely, aborting the WHOLE sheet mid-run —
        # whatever landed before this item stayed committed, the rest
        # got no receipt (the exact mid-sheet-abort shape U4 closed for
        # other exception types, `batch.py`'s own comment above the
        # `revise` branch). A per-item refusal instead, same rc as
        # `CompileError`'s — the record itself is provably untouched
        # (the raise happens before any `record.write`, gate probe Q1).
        return ItemResult(n=item.n, id=item.id, verb=verb, rc=1,
                           state="refused", detail=refusal_text(exc),
                           kind=refusal_kind(exc, rc=1, state="refused"))
    except gitops.HalfWrittenError as exc:
        return ItemResult(n=item.n, id=item.id, verb=verb,
                           rc=gitops.EXIT_HALF_WRITTEN, state="refused",
                           detail=refusal_text(exc),
                           kind=refusal_kind(
                               exc, rc=gitops.EXIT_HALF_WRITTEN, state="refused"
                           ))
    except gitops.GitOpsError as exc:
        return ItemResult(n=item.n, id=item.id, verb=verb,
                           rc=gitops.EXIT_GIT_FAILED, state="refused",
                           detail=refusal_text(exc),
                           kind=refusal_kind(
                               exc, rc=gitops.EXIT_GIT_FAILED, state="refused"
                           ))
    return ItemResult(
        n=item.n, id=item.id, verb=verb, rc=0, sha=result.commit_sha,
        state="applied", warnings=list(result.warnings),
        # S-104: a `premises` line's subject names its action,
        # which tells the post-run recompile a restore-region's host write
        # may be owed (`verbs.host_result_ids`).
        detail=result.commit_message if verb == "premises" else None,
    )


#: A ledger-level failure that stops the sheet (§3.3: "the ledger is unsafe
#: to keep writing into"). 5 (no ledger home) and 6 (git failed before any
#: mutation) wrote nothing. 7 (`gitops.EXIT_HALF_WRITTEN`) left a write
#: uncommitted; a later attempt is safe only because every ledger write
#: first runs intent recovery (`intents.ledger_write`, S-62), which rolls
#: that write forward, restores it, or stops.
_STOP_CODES = frozenset({5, 6, 7})

# These verbs can return only after a ledger commit and one or more host
# effects. Their owner-returned result must be receipted before a dependent
# item starts; a mutation trailer proves only the ledger leg.
_HOST_OUTCOME_VERBS = frozenset(
    {"route", "reject", "defer", "retire", "supersede", "replace"}
)


def _host_outcome(item: "SheetItem") -> bool:
    """Whether *item* commits the ledger and then writes a host file: a
    :data:`_HOST_OUTCOME_VERBS` line, or (S-104, fix round 1)
    a `premises` line `action: restore-region` -- its ledger commit lands
    first and its block is written after (`verbs.restore_region`), so one
    that fails after the commit is the same half-state a route's is and
    halts the sheet the same way. Every other `premises` action writes the
    ledger alone."""
    return item.verb in _HOST_OUTCOME_VERBS or _region_line(item) == "restore-region"


def _validate_continuation(
    items: list[SheetItem], continuation: BatchContinuation
) -> tuple[str, str, str]:
    case = getattr(items, "case", None)
    sheet_sha = getattr(items, "sheet_sha", None)
    sheet_digest = getattr(items, "sheet_digest", None)
    if case != continuation.case_id:
        raise BatchError("batch continuation case id does not match the sheet")
    if sheet_digest != continuation.sheet_digest:
        raise BatchError("batch continuation full sheet digest does not match the sheet")
    if not isinstance(sheet_sha, str):
        raise BatchError("batch continuation requires the original short sheet sha")
    by_n = {item.n: item for item in items}
    for n, completed in continuation.completed.items():
        item = by_n.get(n)
        if item is None:
            raise BatchError(f"batch continuation names unknown original item {n}")
        if (completed.n, completed.id, completed.verb) != (item.n, item.id, item.verb):
            raise BatchError(f"batch continuation item {n} does not match the sheet")
        successful = completed.state in {"applied", "already-applied"} and completed.rc == 0
        unresolved_host = (
            completed.state == "unresolved-host"
            and isinstance(completed.detail, str)
            and bool(completed.detail.strip())
        )
        if not successful and not unresolved_host:
            raise BatchError(
                f"batch continuation item {n} is neither a proven completion "
                "nor a named unresolved host obligation"
            )
    # ExecutionRef applies its strict run/case/digest validation before item 1.
    if items:
        first = items[0]
        execution_evidence.ExecutionRef(
            run_id=continuation.run_id,
            case_id=continuation.case_id,
            sheet_sha=sheet_sha,
            sheet_digest=continuation.sheet_digest,
            item=first.n,
            record_id=first.id,
            verb=first.verb,
            actor="steward",
        )
    return continuation.case_id, sheet_sha, continuation.sheet_digest


def _checkpoint_or_halt(
    checkpoint: Callable[[BatchResult], dict | None],
    result: BatchResult,
    tail: list[SheetItem],
) -> None:
    try:
        outcome = checkpoint(result)
    except Exception as exc:  # noqa: BLE001 — durability owner failures halt uniformly
        result.process_code = decision_code(result.items)
        raise BookkeepingHalt(
            f"ordered receipt checkpoint raised: {exc}", result, tail
        ) from exc
    if outcome is None or outcome.get("state") != "ok":
        result.process_code = decision_code(result.items)
        reason = "ordered receipt checkpoint returned no result"
        if isinstance(outcome, dict) and outcome.get("reason"):
            reason = f"ordered receipt checkpoint failed: {outcome['reason']}"
        raise BookkeepingHalt(reason, result, tail)
    result.preserved_receipt_items.update(item.n for item in result.items)


def _record_ledger_stop(
    result: BatchResult,
    item: SheetItem,
    tail: list[SheetItem],
    exc: intents.LedgerStoppedError,
) -> None:
    """Convert a continuation-span STOP to the ordinary stopped-item shape."""
    result.recovered_rolled_forward.extend(exc.result.rolled_forward)
    result.recovered_restored.extend(exc.result.restored)
    result.stop_message = str(exc)
    result.stopped_at = item.n
    result.items.append(
        ItemResult(
            n=item.n,
            id=item.id,
            verb=item.verb,
            rc=gitops.EXIT_GIT_FAILED,
            state="stopped",
            detail=refusal_text(exc),
            kind=refusal_kind(exc, rc=gitops.EXIT_GIT_FAILED, state="stopped"),
        )
    )
    for remaining in tail:
        result.items.append(
            ItemResult(
                n=remaining.n,
                id=remaining.id,
                verb=remaining.verb,
                rc=-1,
                state="not-attempted",
            )
        )


def decision_code(results: list[ItemResult]) -> int:
    """§3.3a's decision procedure — a PROCEDURE, never a raw ``max()``.

    1. a ledger-level failure occurred (an item returned 3, 4 or 7) →
       the WORST of those three, under ``7 > 4 > 3`` — UNCHANGED by
       S-62;
    2. an item returned 6 →  6 if NOTHING in the sheet committed, else
       8 — the S-62 amendment (13 §5, amending this row's own rule 3):
       a mid-sheet 6 (a live intent STOP, checked at each item's own
       lock) must not override commits that already landed the same
       way 7/3/4 legitimately do, or the sheet's own exit code would
       claim "nothing was written" (6's ratified meaning) over a sheet
       that plainly wrote something;
    3. every item applied or already-applied → 0;
    4. ≥1 refusal AND ≥1 commit landed → 8 (EXIT_BATCH_PARTIAL);
    5. ≥1 refusal, ZERO commits → 1 — `1`'s ratified meaning (refused,
       nothing written) is never emitted after a write."""
    landed = any(r.state == "applied" or r.committed_before_refusal for r in results)
    ledger_level_high = [r.rc for r in results if r.rc in (3, 4, 7)]
    if ledger_level_high:
        for code in (7, 4, 3):
            if code in ledger_level_high:
                return code
    if any(r.rc == 6 for r in results):
        return 8 if landed else 6
    # Fold r1 (F9): a `stopped` item (rc 5/6/7, the one that actually
    # halted the sheet) counts as a refusal here too -- an rc=5 stop
    # with nothing landed must still decide 1 ("refused, nothing
    # written"), not 0, now that `run` gives that item `state=
    # "stopped"` instead of the generic `"refused"` every other
    # per-verb refusal gets.
    refused = any(r.state in ("refused", "stopped") for r in results)
    if not refused:
        return 0
    if landed:
        return 8
    return 1


#: S-71 §6: what `dry_run` checks for each non-`route` verb — the verb's
#: OWN pre-lock checks (``verbs._preflight_*``), plus the checks the verb
#: runs later from the same functions (``defer``'s date, a retirement's
#: host-side preflight). Never a second implementation: a check that
#: changes in the verb changes here too. Each entry takes (home, item,
#: by, reconsider_case) — computed exactly as `_dispatch` computes them —
#: and raises the verb's own refusal, or returns.
#:
#: A check that passes also leaves in the open preview what the verb would
#: leave in the ledger (W-316), through the verb's own in-memory half, so the
#: sheet's next line is checked against it.


def _preview_reject(
    home: Path, item: SheetItem, by: str | None, rc: str | None, actor: str = "human",
) -> None:
    path, _body, extra_allowed = verbs._preflight_reject_or_defer(
        home, item.id, verb="reject", note=item.fields.get("note"), by=by,
        reconsider_case=rc,
    )
    # The verb runs this under its hold (a routed lesson under a reconsider case).
    verbs._reconsider_retirement_if_routed(home, path, extra_allowed, verb="reject")
    record = current_record(path)
    resolve_in_memory(
        record, "rejected", note=item.fields.get("note"), reconsidered=bool(extra_allowed),
        resolution_by=verbs._rejecter(by, None, actor),
    )
    leave_in_preview(path, record)


def _preview_defer(
    home: Path, item: SheetItem, by: str | None, rc: str | None
) -> None:
    path, _body, extra_allowed = verbs._preflight_reject_or_defer(
        home, item.id, verb="defer", note=item.fields.get("note"), by=by,
        reconsider_case=rc,
    )
    # The verb runs these under its hold, in this order.
    verbs._reconsider_retirement_if_routed(home, path, extra_allowed, verb="defer")
    until = defer_until(item.id, item.fields.get("until"))
    record = current_record(path)
    defer_in_memory(record, until, reconsidered=bool(extra_allowed))
    leave_in_preview(path, record, sweeps=False)


def _preview_undefer(
    home: Path, item: SheetItem, by: str | None, rc: str | None
) -> None:
    path, _body = verbs._preflight_undefer(home, item.id, note=item.fields.get("note"), by=by)
    record = current_record(path)
    undefer_in_memory(record)
    leave_in_preview(path, record, sweeps=False)


def _preview_reopen(
    home: Path, item: SheetItem, by: str | None, rc: str | None,
    actor: str = "human",
) -> None:
    """`reopen`'s own pre-lock checks. *actor* as `_dispatch` passes it
    (:func:`_preview_checks` gives it): the overseer is refused a lesson a
    person rejected, in the preview as in the run (S-108)."""
    record = verbs._preflight_reopen(
        home, item.id, note=item.fields.get("note"), by=by, actor=actor
    )
    reopen_in_memory(record)
    leave_in_preview(find_record_path(home, item.id), record)


def _preview_retire(
    home: Path, item: SheetItem, by: str | None, rc: str | None
) -> None:
    surface = verbs._covered_by_surface(item.fields["covered_by"])
    verb_word = "retire"
    path, record, warnings = verbs._preflight_retire(
        home, item.id, verb_word=verb_word, note=item.fields.get("note"),
        by=by, reconsider_case=rc,
    )
    verbs._retirement_preflight(home, record, path.parent.parent, warnings)
    resolve_in_memory(record, "superseded", superseded_by=surface, note=item.fields.get("note"))
    leave_in_preview(path, record)


def _preview_supersede(
    home: Path, item: SheetItem, by: str | None, rc: str | None
) -> None:
    old_path, old_record, warnings = verbs._preflight_supersede(
        home, item.id, item.fields["new_id"], note=item.fields.get("note"),
        by=by, reconsider_case=rc,
    )
    # `supersede` resolves the same host-side cleanup inline (a duplicate
    # of this helper its own comment names); the helper is the shared one.
    verbs._retirement_preflight(home, old_record, old_path.parent.parent, warnings)
    resolve_in_memory(
        old_record, "superseded", superseded_by=item.fields["new_id"],
        note=item.fields.get("note"),
    )
    leave_in_preview(old_path, old_record)


def _preview_move(
    home: Path, item: SheetItem, by: str | None, rc: str | None
) -> None:
    scope, bucket, project_path, _label = verbs._preflight_move(
        home, item.id, to=item.fields["to"], verb=item.verb,
        note=item.fields.get("note"), by=by,
    )
    path = find_record_path(home, item.id)
    record = current_record(path)
    move_in_memory(home, record, path.parent.parent, scope, bucket, by=by or "human")
    leave_in_preview(path, record, bucket_dir=bucket, project_path=project_path)


def _preview_note(
    home: Path, item: SheetItem, by: str | None, rc: str | None
) -> None:
    append, key = item.fields["append"], item.fields.get("key")
    path = verbs._preflight_note(home, item.id, append=append, key=key)
    record = current_record(path)
    record.append_note(append, by=verbs.note_author(by), key=key)
    leave_in_preview(path, record, sweeps=False)


def _preview_confirm_recurrence(
    home: Path, item: SheetItem, by: str | None, rc: str | None
) -> None:
    event, path, record = verbs._preflight_confirm_recurrence(
        home, item.id, event_ref=item.fields["event"],
        tolerate=item.fields.get("tolerate") is True,
        note=item.fields.get("note"),
    )
    verbs._confirm_recurrence_in_memory(
        record, event, item.fields["event"], item.fields.get("note")
    )
    leave_in_preview(path, record, sweeps=False)


def _preview_dismiss_suspect(
    home: Path, item: SheetItem, by: str | None, rc: str | None
) -> None:
    event, path, record = verbs._preflight_dismiss_suspect(
        home, item.id, event_ref=item.fields["event"], note=item.fields.get("note"),
        why=item.fields.get("why"),
    )
    verbs._dismiss_suspect_in_memory(
        record, event, item.fields["event"], item.fields.get("why"), item.fields.get("note")
    )
    leave_in_preview(path, record, sweeps=False)


def _preview_confirm_held(
    home: Path, item: SheetItem, by: str | None, rc: str | None
) -> None:
    path, record = verbs._preflight_confirm_held(home, item.id, note=item.fields.get("note"))
    record.set_last_confirmed(datetime.now(timezone.utc).date().isoformat())
    leave_in_preview(path, record, sweeps=False)


def _preview_link_contradicts(
    home: Path, item: SheetItem, by: str | None, rc: str | None
) -> None:
    path, record = verbs._preflight_link_contradicts(
        home, item.id, item.fields["target"], note=item.fields.get("note")
    )
    verbs._link_contradicts_in_memory(record, item.fields["target"])
    leave_in_preview(path, record, sweeps=False)


def _preview_followup_done(
    home: Path, item: SheetItem, by: str | None, rc: str | None
) -> None:
    note = item.fields.get("note")
    path, record = verbs._preflight_followup_done(home, item.id, note=note)
    verbs._followup_done_in_memory(record, note)
    leave_in_preview(path, record, sweeps=False)


def _preview_premises(
    home: Path, item: SheetItem, by: str | None, rc: str | None
) -> None:
    """S-104: the verb's own pre-lock checks, which run the
    line's probes (read-only by construction) -- so a probe that cannot
    observe is a `would-refuse` here exactly as it is a refusal at apply."""
    f = item.fields
    if f.get("action") == "restore-region":
        # S-104: the restore's own checks (the block, its
        # writability, the daily check's confirmation); nothing is written.
        verbs._preflight_restore_region(
            home, item.id, because=f.get("because"), note=f.get("note"),
        )
        return
    path, record, entries, _lines = verbs._preflight_premises(
        home, item.id, action=f.get("action"), premises=f.get("premises"),
        ids=f.get("ids"), because=f.get("because"), note=f.get("note"),
    )
    record.set_premises(entries)
    leave_in_preview(path, record, sweeps=False)


def _preview_revise(
    home: Path, item: SheetItem, by: str | None, rc: str | None
) -> None:
    """The revise's own checks; the later lines of the sheet are previewed
    against the lesson it would leave (E0b)."""
    path, revised = verbs._preflight_revise(
        home, item.id, section=item.fields["section"], text=item.fields["text"],
        because=item.fields["because"], by=by,
    )
    leave_in_preview(path, revised, sweeps=False)


def _preview_replace(
    home: Path, item: SheetItem, by: str | None, rc: str | None,
    actor: str = "human", hook_activation: bool = False,
) -> None:
    """E1: the replace's own pre-lock checks (`verbs._preflight_replace`),
    the S-81 gates on every lesson it rewrites included. *actor* as
    `_dispatch_replace` passes it (:func:`_preview_checks` gives it)."""
    f = item.fields
    # S-104: a fold previews inside the same approval its run
    # gets (`_fold_context`), so the preview neither refuses the confirmed
    # hand edit nor lets a newer one through.
    if f.get("dest") == REFUSED_HOOK_DESTINATION:
        made = _replace_to_hook_gate(home, item, actor=actor, hook_activation=hook_activation)
        if made is not None:
            _leave_hook_activated(home, made.id, hook_activation)
            return
    with _fold_context(home, item):
        plan = verbs._preflight_replace(
            home, item.id, also=f.get("also"), trigger=f.get("trigger"),
            instruction=f.get("instruction"), fact=f.get("fact"), context=f.get("context"),
            text_from=f.get("text_from"), type=f.get("type"), kind=f.get("kind"),
            to=f.get("to"), dest=f.get("dest"), rules_paths=f.get("rules_paths"),
            because=f["because"], note=f.get("note"), by=by, actor=actor,
            hook_input=f.get("hook"),
        )
    if plan.record is not None:
        bucket = verbs._replace_bucket(home, find_record_path(home, item.id), f.get("to"))[1]
        if plan.spec is not None:
            fields = verbs._routing_fields(plan.spec, plan.hook_route)
            plan.record.set_routing(routing_block(
                fields.pop("destination"), by=by or "human", **fields
            ))
            plan.record.set_status("routed")
        leave_in_preview(bucket / "pending" / f"{plan.new_id}.md", plan.record, sweeps=False)
        if f.get("dest") == REFUSED_HOOK_DESTINATION:
            _leave_hook_activated(home, plan.new_id, hook_activation)
    # Each lesson the new one takes over from is closed for the lines after.
    for rid in ([] if plan.primary_done else [item.id]) + plan.also_todo:
        path = find_record_path(home, rid)
        record = current_record(path)
        resolve_in_memory(record, "superseded", superseded_by=plan.new_id)
        leave_in_preview(path, record)


def _preview_restate(
    home: Path, item: SheetItem, by: str | None, rc: str | None,
    actor: str = "human",
) -> None:
    """S-108: the restate's own pre-lock checks
    (`verbs._preflight_restate`), the closed lesson's status among them.
    *actor* as `_dispatch_restate` passes it."""
    f = item.fields
    plan = verbs._preflight_restate(
        home, item.id, trigger=f.get("trigger"), instruction=f.get("instruction"),
        fact=f.get("fact"), context=f.get("context"), type=f.get("type"),
        kind=f.get("kind"), to=f.get("to"), because=f["because"], note=f.get("note"),
        by=by, actor=actor,
    )
    if not plan.done:
        path = find_record_path(home, item.id)
        record = current_record(path)
        verbs._note_restatement(record, plan, f["because"])
        leave_in_preview(path, record, sweeps=False)


#: Each check raises the verb's refusal or returns.
_PreviewCheck = Callable[[Path, SheetItem, str | None, str | None], None]

_PREVIEW_CHECKS: dict[str, _PreviewCheck] = {
    "reject": _preview_reject,
    "defer": _preview_defer,
    "undefer": _preview_undefer,
    "reopen": _preview_reopen,
    "retire": _preview_retire,
    "supersede": _preview_supersede,
    "rehome": _preview_move,
    "rescope": _preview_move,
    "note": _preview_note,
    "confirm-recurrence": _preview_confirm_recurrence,
    "dismiss-suspect": _preview_dismiss_suspect,
    "confirm-held": _preview_confirm_held,
    "link-contradicts": _preview_link_contradicts,
    "followup-done": _preview_followup_done,
    "premises": _preview_premises,
    "revise": _preview_revise,
    "replace": _preview_replace,
    "restate": _preview_restate,
}

#: What `_dispatch` turns into a refused item — a preview check raising one
#: of these is a `would-refuse`. Anything else escapes, as it would at apply.
_PREVIEW_REFUSALS = (
    verbs.VerbError, LedgerOpsError, CompileError, MutationError, gitops.GitOpsError,
)


def _preview_checks(
    home: Path,
    item: SheetItem,
    *,
    actor: str,
    sheet_case: str | None,
    reconsidered: frozenset[str] = frozenset(),
    hook_activation: bool = False,
) -> None:
    """Run the checks the verb would run for a non-`route` *item*, with
    the same `by` and `reconsider_case` `_dispatch` would pass it -- after
    the actor's own refusal of a `covered_by` shelf, as `_dispatch` runs it
    (2026-10-07)."""
    _refuse_agent_shelf_cover(item, actor)
    _refuse_agent_replace(item, actor)
    _refuse_agent_restate(item, actor)
    _refuse_region_lines(item, actor)
    f = item.fields
    if item.verb == "replace":
        _refuse_agent_reference(
            item.id, verbs.replace_destination(home, item.id, f.get("dest")), actor
        )
    if item.verb in ("revise", "replace", "restate"):
        by = f.get("by") or (actor if actor != "human" else None)
    else:
        by = f.get("by") or actor
    reconsider_case = _reconsider_case_for(
        home, item.id, sheet_case, item.verb, reconsidered
    )
    if item.verb == "replace":
        return _preview_replace(
            home, item, by, reconsider_case, actor=actor, hook_activation=hook_activation,
        )
    if item.verb == "restate":
        return _preview_restate(home, item, by, reconsider_case, actor=actor)
    if item.verb == "reopen":
        return _preview_reopen(home, item, by, reconsider_case, actor=actor)
    if item.verb == "reject":
        return _preview_reject(home, item, by, reconsider_case, actor=actor)
    return _PREVIEW_CHECKS[item.verb](home, item, by, reconsider_case)


def _reroute_dest(item: SheetItem) -> str:
    dest = item.fields.get("dest")
    if not isinstance(dest, str) or not dest:
        raise verbs.SheetLineError(
            f"route {item.id}: re-deciding a routed lesson needs an explicit dest"
        )
    return dest


def _preview_reroute(
    home: Path, item: SheetItem, actor: str, is_hook_dest: bool, hook_activation: bool = False,
) -> "DryRunItem":
    """U3b: the preview of `_dispatch_reroute` -- the SAME checks the verb
    runs before any lock (`verbs._reroute_plan`), nothing written."""
    if is_hook_dest and actor not in HOOK_ROUTING_ACTORS:
        detail = _hook_refused_detail(item.id)
        return DryRunItem(n=item.n, id=item.id, verb=item.verb, state="would-refuse",
                          detail=detail, kind=_preview_kind([verbs.VerbError(detail)]))
    f = item.fields
    try:
        if is_hook_dest:
            _refuse_inert_hook_move(home, item, [item.id], hook_activation=hook_activation)
        by = f.get("by") or (actor if actor != "human" else None)
        plan = verbs._reroute_plan(
            home, item.id, dest=_reroute_dest(item), by=by,
            note=f.get("note"), user_claude_md=None, hook_input=f.get("hook"),
            rules_paths=f.get("rules_paths"),
            register_hook=hook_activation,
            allow_empty_glob=f.get("allow_empty_glob") is True,
        )
    except _PREVIEW_REFUSALS as exc:
        return DryRunItem(n=item.n, id=item.id, verb=item.verb, state="would-refuse",
                          detail=refusal_text(exc), kind=_preview_kind([exc]))
    fields = verbs._routing_fields(plan.spec, plan.hook_route)
    reroute_in_memory(plan.record, routing_block(
        fields.pop("destination"), by=by or "human", **fields
    ))
    leave_in_preview(plan.path, plan.record, sweeps=False)
    if is_hook_dest:
        _leave_hook_activated(home, item.id, hook_activation)
    return DryRunItem(n=item.n, id=item.id, verb=item.verb, state="would-apply",
                      detail="reconsider: reroute")


def _route_dry_run(home: Path, item: SheetItem) -> "verbs.RouteDryRunResult":
    f = item.fields
    return verbs.route_dry_run(
        home, item.id, dest=f.get("dest"), note=f.get("note"),
        follow_up=_sheet_follow_up(f), hook_input=f.get("hook"),
        rules_paths=f.get("rules_paths"),
        allow_empty_glob=f.get("allow_empty_glob") is True, collapse=f.get("collapse"),
    )


def _preview_into_unwritten(
    home: Path, item: SheetItem, name: str, actor: str, refusal: "verbs.VerbError",
    *, moves: bool,
) -> "DryRunItem":
    """A route into the skill *name*, which the overseer's run writes before
    this sheet applies (:func:`_dry_run_items`' ``building``). *refusal* is
    SK2's, set aside here and nothing else: a fresh route meets its own
    checks, which need no skill file. A placed lesson that *moves* in by
    reroute meets the checks on its OLD side (S-110, SK-F), so a line doomed
    there is dropped before the skill is written; the rest needs the skill
    and runs when the line applies."""
    once = f"previewed before {name} is written; checked when it applies"
    if not moves:
        dr = _route_dry_run(home, item)
        return DryRunItem(
            n=item.n, id=item.id, verb=item.verb,
            state="would-refuse" if dr.would_refuse else "would-apply",
            detail="; ".join(dr.would_refuse) or once,
            kind=_preview_kind(dr.refusal_errors) if dr.would_refuse else None,
        )
    problem = verbs.reroute_old_side_problem(home, item.id, note=item.fields.get("note"))
    if problem is not None:
        return DryRunItem(
            n=item.n, id=item.id, verb=item.verb, state="would-refuse",
            detail=f"reconsider: reroute refused on its old side: {problem}",
            kind=_preview_kind([refusal]),
        )
    path = find_record_path(home, item.id)
    record = current_record(path)
    reroute_in_memory(record, routing_block(
        "new-skill", by=item.fields.get("by") or actor, new_skill=name
    ))
    leave_in_preview(path, record, sweeps=False)
    return DryRunItem(n=item.n, id=item.id, verb=item.verb, state="would-apply",
                      detail=f"reconsider: reroute; {once}")


def _leave_hook_activated(home: Path, record_id: str, hook_activation: bool) -> None:
    """The activation leg a hook line runs after its route, in the preview:
    the history entry :func:`_hook_activation_registered` reads."""
    path = find_record_path(home, record_id)
    record = current_record(path)
    record.append_history("hook-activated", {"note": "" if hook_activation else "delegated"})
    leave_in_preview(path, record, sweeps=False)


@dataclass
class DryRunItem:
    n: int
    id: str
    verb: str
    state: str  # "already-applied" | "would-apply" | "would-refuse"
    detail: str | None = None
    route_preview: dict | None = None
    #: S-71: the refusal's kind, set only on a ``would-refuse`` item — the
    #: kind the real run would give the same refusal.
    kind: str | None = None


@dataclass
class DryRunResult:
    items: list[DryRunItem] = field(default_factory=list)
    hook_items: list[str] = field(default_factory=list)
    #: U3: the sheet's own top-level `case:`, same as `BatchResult.case`
    #: -- a `--dry-run` preview names the case it WOULD receipt into,
    #: same as it names every other would-happen detail.
    case: str | None = None
    #: Fold r1: the sheet's own `.sheet_sha`, same as `BatchResult.
    #: sheet_sha` -- `None` for a plain `list[SheetItem]` caller.
    sheet_sha: str | None = None
    #: Fold r1 (F2): same field, same default, as `BatchResult.actor` --
    #: a preview names the actor it would run as, same as it names
    #: every other would-happen detail.
    actor: str = "human"

    @property
    def ok(self) -> bool:
        return not any(i.state == "would-refuse" for i in self.items)

    def to_json(self) -> dict:
        return {
            "items": [
                {
                    "n": i.n, "id": i.id, "verb": i.verb, "state": i.state,
                    "detail": i.detail, "route_preview": i.route_preview,
                    **({"kind": i.kind} if i.kind is not None else {}),
                }
                for i in self.items
            ],
            "hook_items": self.hook_items,
            "case": self.case,
            "sheet_sha": self.sheet_sha,
            "ok": self.ok,
            "actor": self.actor,
        }


def dry_run(
    home: Path | str,
    items: list[SheetItem],
    *,
    actor: str = "human",
    hook_activation: bool = False,
    reconsidered: frozenset[str] | set[str] = frozenset(),
    rerouted: frozenset[str] | set[str] = frozenset(),
    building: frozenset[str] | set[str] = frozenset(),
) -> DryRunResult:
    """:func:`_dry_run_items` under an actor scope for *actor*
    (:func:`ledger_ops.acting_as`, S-81): the preview runs the verbs' own
    checks, so it refuses what the run would -- a lesson the overseer
    holds, when the steward previews."""
    with acting_as(actor, home), previewing(Preview()):
        return _dry_run_items(
            home, items, actor=actor, hook_activation=hook_activation,
            reconsidered=reconsidered, rerouted=rerouted, building=frozenset(building),
        )


def _dry_run_items(
    home: Path | str,
    items: list[SheetItem],
    *,
    actor: str = "human",
    hook_activation: bool = False,
    reconsidered: frozenset[str] | set[str] = frozenset(),
    rerouted: frozenset[str] | set[str] = frozenset(),
    building: frozenset[str] = frozenset(),
) -> DryRunResult:
    """BAT9: writes nothing at all — ledger AND hosts (O-2b: this
    includes the runtime directory — a hook item's preview below never
    calls :func:`self_learn.hook_activation.activate`, only labels what
    :func:`_dispatch` WOULD do). For a `route` item this is EXACTLY
    `route --dry-run`'s own payload, called as a function (the
    delegation leg) — no second preflight implementation. Every other
    verb runs that verb's own pre-lock checks (:data:`_PREVIEW_CHECKS`, S-71 §6)
    with nothing written. `hook_items` names the sheet-level
    prerequisite the two hand scripts (§2.4) had to sequence by hand: a
    route item whose resolved destination is `hook` — populated
    unconditionally, regardless of *actor*, exactly as before this
    build (`test_bat6_refuses_hook_routes`'s own dry-run leg pins this
    at the default ``actor="human"``).

    ``actor``/``hook_activation`` (O-2b, 13 §7.4): same two keyword-only
    parameters :func:`run` takes, previewing the SAME per-actor
    decision `_dispatch` would make for a hook item WITHOUT touching
    anything — refused (``actor != "overseer"``), placed only
    (``actor == "overseer"`` and the gate is ``False``), or activated
    (``actor == "overseer"`` and the gate is ``True``).

    ``reconsidered`` (S-73 item 6): the record ids a ``kind: reconsider``
    case covers when that case is staged but not yet recorded (the
    steward's repair preview runs without it). Those lines preview as
    apply time will run them with the real case: the reconsider widening
    applies, so a re-decision's route is previewed as the reroute it
    will be -- hook shape, replay, destination -- rather than stopping at
    the routed-status refusal. Nothing is written.

    ``rerouted`` (S-104): the same for a staged ``kind:
    resolution`` case on a ``premise-moved`` input no case covers -- its
    ``route`` line on a routed lesson previews as the reroute
    :func:`_resolution_reroute_for` will make of it at apply time.

    ``building`` (S-107, S-110 SK-F): the skills the overseer's run writes
    before it applies this sheet. A route into one meets SK2's "not a skill
    self-learn owns" (:class:`verbs.SkillNotOwned`) only because the preview
    comes first, so that one refusal is set aside and the line goes on to the
    route's own checks, or, for a placed lesson that moves in by reroute, to
    the checks on its old side (:func:`verbs.reroute_old_side_problem`; the
    new side needs the skill, and runs when the line applies).

    E0b (S-79 as amended), W-316: each line is previewed against the ledger
    as the EARLIER lines of the same sheet would leave it, when those lines
    would apply. A line that previews ``would-apply`` leaves its result in
    memory (:class:`ledger_ops.Preview`): the lesson with its new status,
    text and routing, the lessons it supersedes, the bucket a move takes it
    to, and the proposal files the verb deletes. The checks of the later
    lines read the ledger through that, so `[reopen X, retire X, route X]`
    refuses its route here as the run does. A line the preview refuses, or
    one already applied, changes nothing. :func:`run` reads the disk, where
    the earlier lines have already landed, so both see the same ledger.

    What is not carried is a change to a HOST file: a route's ``diff`` is
    against the file as it is now, and a line after a ``premises`` line with
    ``action: restore-region`` is checked against the block before it was
    put back."""
    if actor not in verbs.ROUTING_BY_VALUES:
        raise BatchError(
            f"batch: actor={actor!r} must be one of "
            f"{sorted(verbs.ROUTING_BY_VALUES)}"
        )
    home = Path(home)
    sheet_case = getattr(items, "case", None)
    reconsidered = frozenset(reconsidered)
    rerouted = frozenset(rerouted)
    result = DryRunResult(
        case=sheet_case,
        sheet_sha=getattr(items, "sheet_sha", None),
        actor=actor,
    )
    for item in items:
        applied, unreadable = _classify_or_refuse(
            home, item, actor=actor, hook_activation=hook_activation,
        )
        if unreadable is not None:
            result.items.append(
                DryRunItem(n=item.n, id=item.id, verb=item.verb,
                           state="would-refuse", detail=unreadable.detail,
                           kind=unreadable.kind)
            )
            continue
        if applied:
            result.items.append(
                DryRunItem(n=item.n, id=item.id, verb=item.verb,
                           state="already-applied")
            )
            continue
        if sys.platform == "win32":  # as the apply path refuses it
            from ._windows_integration import sheet_line_refusal

            if (moved := sheet_line_refusal(home, item.verb, item.id, item.fields)) is not None:
                result.items.append(DryRunItem(
                    n=item.n, id=item.id, verb=item.verb, state="would-refuse", detail=moved,
                    kind=_preview_kind([verbs.DestinationUnavailable(moved)])))
                continue
        if item.verb == "route":
            try:
                path = find_record_path(home, item.id)
            except LedgerOpsError as exc:
                result.items.append(
                    DryRunItem(n=item.n, id=item.id, verb=item.verb,
                               state="would-refuse", detail=refusal_text(exc),
                               kind=_preview_kind([exc]))
                )
                continue
            resolved = _resolved_route_dest(home, path, item)
            try:
                # 2026-10-06: the SAME refusal `_dispatch` raises, before
                # the reconsider branch, as there.
                _refuse_agent_reference(item.id, resolved, actor)
                # SK2: the same, for a skill self-learn does not own. Its
                # refusal may be any VerbError kind, so the catch is wider.
                _refuse_agent_new_skill(home, item.id, resolved, actor)
            except verbs.VerbError as exc:
                if isinstance(exc, verbs.SkillNotOwned) and resolved and resolved[1] in building:
                    result.items.append(_preview_into_unwritten(
                        home, item, str(resolved[1]), actor, exc,
                        moves=_reconsider_case_for(
                            home, item.id, sheet_case, item.verb, reconsidered
                        ) is not None or _resolution_reroute_for(
                            home, item.id, sheet_case, item.verb, actor, rerouted
                        ),
                    ))
                    continue
                result.items.append(
                    DryRunItem(n=item.n, id=item.id, verb=item.verb,
                               state="would-refuse", detail=refusal_text(exc),
                               kind=_preview_kind([exc]))
                )
                continue
            is_hook_dest = resolved is not None and resolved[0] == REFUSED_HOOK_DESTINATION
            if _only_switches_on(home, item, is_hook_dest=is_hook_dest, actor=actor):
                # Asked where `_dispatch_route` asks it: before the move and
                # before the fresh route, which would each refuse the line.
                result.hook_items.append(item.id)
                _leave_hook_activated(home, item.id, hook_activation)
                result.items.append(DryRunItem(
                    n=item.n, id=item.id, verb=item.verb, state="would-apply",
                    detail=f"{actor} path: already routed; hook "
                           + ("activated" if hook_activation else "placed only"),
                ))
                continue
            if _reconsider_case_for(
                home, item.id, sheet_case, item.verb, reconsidered
            ) is not None or _resolution_reroute_for(
                home, item.id, sheet_case, item.verb, actor, rerouted
            ):
                result.items.append(
                    _preview_reroute(home, item, actor, is_hook_dest, hook_activation)
                )
                continue
            if is_hook_dest:
                result.hook_items.append(item.id)
                if actor not in HOOK_ROUTING_ACTORS:
                    # Fold r1 (F8): the SAME shared sentence `_dispatch`
                    # raises for real — previewed here, nothing touched,
                    # never a second hand-copied literal to drift. S-71:
                    # the kind is the one `_dispatch`'s plain `VerbError`
                    # gets.
                    hook_detail = _hook_refused_detail(item.id)
                    result.items.append(
                        DryRunItem(
                            n=item.n, id=item.id, verb=item.verb,
                            state="would-refuse",
                            detail=hook_detail,
                            kind=_preview_kind([verbs.VerbError(hook_detail)]),
                        )
                    )
                    continue
            dr = _route_dry_run(home, item)
            state = "would-refuse" if dr.would_refuse else "would-apply"
            detail = "; ".join(dr.would_refuse) or None
            if is_hook_dest and not dr.would_refuse:
                _leave_hook_activated(home, item.id, hook_activation)
                label = "activated" if hook_activation else "placed only"
                detail = f"{actor} path: route, then hook {label}"
            result.items.append(
                DryRunItem(n=item.n, id=item.id, verb=item.verb, state=state,
                           detail=detail,
                           route_preview=dr.to_json(),
                           kind=(_preview_kind(dr.refusal_errors)
                                 if dr.would_refuse else None))
            )
            continue
        try:
            _preview_checks(
                home, item, actor=actor, sheet_case=sheet_case,
                reconsidered=reconsidered, hook_activation=hook_activation,
            )
        except _PREVIEW_REFUSALS as exc:
            result.items.append(
                DryRunItem(n=item.n, id=item.id, verb=item.verb,
                           state="would-refuse", detail=refusal_text(exc),
                           kind=_preview_kind([exc]))
            )
            continue
        result.items.append(
            DryRunItem(n=item.n, id=item.id, verb=item.verb, state="would-apply")
        )
    return result


def run(
    home: Path | str,
    items: list[SheetItem],
    *,
    no_push: bool = False,
    actor: str = "human",
    hook_activation: bool = False,
    continuation: BatchContinuation | None = None,
    checkpoint: Callable[[BatchResult], dict | None] | None = None,
) -> BatchResult:
    """:func:`_run_items` under an actor scope for *actor*
    (:func:`ledger_ops.acting_as`, S-81, 2026-10-08): the runner's own
    validated actor -- never a sheet line's ``by`` -- is who the ledger
    sees acting, so a steward run is refused a lesson the overseer holds
    at the ledger itself, whichever verb or key reaches it."""
    with acting_as(actor, home):
        return _run_items(
            home, items, no_push=no_push, actor=actor,
            hook_activation=hook_activation, continuation=continuation,
            checkpoint=checkpoint,
        )


def _check_continuation_record(
    home: Path, items: list[SheetItem], idx: int, result: BatchResult
) -> None:
    """Look up the path afresh in both the classification and dispatch spans."""
    item = items[idx]
    try:
        path = find_record_path(home, item.id)
    except LedgerOpsError:
        return
    dirty = gitops.dirty_paths(home, path)
    if dirty:
        raise BookkeepingHalt(
            "batch continuation refuses uncommitted record "
            f"state before item {item.n}: {dirty}",
            result,
            list(items[idx:]),
        )


def _run_items(
    home: Path | str,
    items: list[SheetItem],
    *,
    no_push: bool = False,
    actor: str = "human",
    hook_activation: bool = False,
    continuation: BatchContinuation | None = None,
    checkpoint: Callable[[BatchResult], dict | None] | None = None,
) -> BatchResult:
    """Apply *items* in one locked run (§4.4's procedure): ONE owning
    sentinel hold → heartbeat → per item, classify (skip if
    already-applied) or dispatch → stop on the first 5/6/7 → flush
    exactly once through ``cli._mutating_epilogue`` (§3.3c, the seventh
    and last call site) → one push unless ``no_push`` → release.

    ``actor``/``hook_activation`` (O-2b, 13 §7.4 "The path"): two
    keyword-only parameters ONLY the overseer's own runner call (O-3)
    sets — the CLI `batch` verb never exposes either as a flag, and
    sheet text can never set them (``actor``/``activate`` stay unknown
    ITEM keys; a top-level ``actor:`` stays a refused unknown top-level
    key). *actor* is validated here, before item 1, against the SAME
    closed set every sheet item's own ``by:`` already validates against
    (:data:`verbs.ROUTING_BY_VALUES`) — a bad value refuses the WHOLE
    run before any lock is taken, the same shape :func:`load_sheet`'s
    own BAT1 validation uses. Both are threaded to :func:`_dispatch` for
    every item: *actor* is the default ``by`` for an item naming none,
    on the EIGHT commit-trailer verbs only (route/revise excluded —
    see :func:`_dispatch`'s own docstring for why), and the ONE
    condition (``actor == "overseer"``) under which a hook route is not
    refused outright — *hook_activation* is read only on that path,
    forwarded to ``verbs.hook_activate``'s own ``register`` keyword
    (default ``True`` there — the human path, and every OTHER caller of
    this function, are unaffected)."""
    if actor not in verbs.ROUTING_BY_VALUES:
        raise BatchError(
            f"batch: actor={actor!r} must be one of "
            f"{sorted(verbs.ROUTING_BY_VALUES)}"
        )
    # Lazy import: `cli` imports THIS module for `_cmd_batch`, so a
    # module-level import here would be circular. `_mutating_epilogue`
    # is only ever needed once execution actually reaches this point.
    from . import cli as cli_mod

    home = Path(home)
    flush_epilogue = lambda: cli_mod._mutating_epilogue(home, no_push=True)
    # U3: `items` is a `Sheet` when it came from `load_sheet`; a plain
    # `list[SheetItem]` (every pre-existing caller, incl. U4's own
    # `test_revise_then_route_sheet_applies_both`) has no `.case` and
    # gets `None` here, exactly today's behaviour.
    case = getattr(items, "case", None)
    sheet_sha = getattr(items, "sheet_sha", None)
    sheet_digest = getattr(items, "sheet_digest", None)
    if continuation is not None:
        case, sheet_sha, sheet_digest = _validate_continuation(items, continuation)
        if checkpoint is None:
            raise BatchError(
                "batch continuation requires an ordered receipt checkpoint"
            )
        checkpoint_required = True
    else:
        checkpoint_required = False
    # S-62 (13 §5): the sheet-level check, once, before item 1 — a
    # pre-existing STOP refuses the WHOLE sheet before anything lands,
    # the same way a sheet-invalid (64) or home-gate (5) refusal does.
    # `with intents.ledger_write(home): pass` runs recovery (if this is
    # the outermost acquisition in-process) and raises before yielding
    # on a STOP; a clean pass silently heals whatever it could and
    # changes nothing else about the run below. Each item's own verb
    # still runs its own check at its own lock — this is the backstop
    # for a STOP that appears MID-sheet (§7.2a.5(4)), not a replacement
    # for it.
    try:
        with intents.ledger_write(home) as recovered:
            pass
    except intents.LedgerStoppedError as exc:
        # §7.2a.5(5): the message names the offending intent — a 6 with
        # no message would say "refused" without saying WHICH intent or
        # why, unlike every other surface's refusal.
        return BatchResult(
            case=case,
            sheet_sha=sheet_sha,
            process_code=gitops.EXIT_GIT_FAILED,
            recovered_rolled_forward=list(exc.result.rolled_forward),
            recovered_restored=list(exc.result.restored),
            stop_message=str(exc),
            actor=actor,
        )
    result = BatchResult(
        case=case,
        sheet_sha=sheet_sha,
        recovered_rolled_forward=list(recovered.rolled_forward),
        recovered_restored=list(recovered.restored),
        actor=actor,
        preserved_receipt_items={
            n
            for n, completed in (continuation.completed.items() if continuation else [])
            if completed.evidence is None and completed.state != "unresolved-host"
        },
    )
    push_exit: int | None = None
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        for idx, item in enumerate(items):
            if continuation is not None and item.n in continuation.completed:
                completed = continuation.completed[item.n]
                result.items.append(
                    ItemResult(
                        n=completed.n,
                        id=completed.id,
                        verb=completed.verb,
                        rc=completed.rc,
                        sha=completed.sha,
                        state=completed.state,
                        detail=completed.detail,
                        warnings=list(completed.warnings),
                        evidence=completed.evidence,
                    )
                )
                # A recovered ledger-only completion carries explicit
                # reconstruction evidence. Its Application line must land
                # before a dependent item starts. Entries reconstructed from
                # an existing committed receipt omit ``evidence`` and need no
                # redundant checkpoint.
                if completed.state == "unresolved-host":
                    assert checkpoint is not None
                    _checkpoint_or_halt(
                        checkpoint, result, list(items[idx + 1:])
                    )
                    result.process_code = decision_code(result.items)
                    raise BookkeepingHalt(
                        f"unresolved host obligation for item {item.n}: "
                        f"{completed.detail}",
                        result,
                        list(items[idx + 1:]),
                    )
                if completed.evidence is not None:
                    assert checkpoint is not None
                    _checkpoint_or_halt(
                        checkpoint, result, list(items[idx + 1:])
                    )
                continue
            already_applied = False
            unreadable: ItemResult | None = None
            if continuation is not None:
                # Bind present-state classification and its ordered receipt to
                # one ledger span. Otherwise a manual/intervening edit could
                # make a dirty working file look like a committed no-op.
                try:
                    with intents.ledger_write(home) as item_recovered:
                        intents.announce_recovered(item_recovered)
                        result.recovered_rolled_forward.extend(
                            item_recovered.rolled_forward
                        )
                        result.recovered_restored.extend(item_recovered.restored)
                        _check_continuation_record(home, items, idx, result)
                        already_applied, unreadable = _classify_or_refuse(
                            home,
                            item,
                            actor=actor,
                            hook_activation=hook_activation,
                        )
                        if unreadable is not None:
                            # S-71 §8.2: receipted like any other refusal,
                            # inside the same span, before the next item.
                            result.items.append(unreadable)
                            assert checkpoint is not None
                            _checkpoint_or_halt(
                                checkpoint, result, list(items[idx + 1:])
                            )
                        if already_applied:
                            result.items.append(
                                ItemResult(
                                    n=item.n,
                                    id=item.id,
                                    verb=item.verb,
                                    rc=0,
                                    state="already-applied",
                                    detail=_replace_applied_detail(home, item),
                                )
                            )
                            assert checkpoint is not None
                            _checkpoint_or_halt(
                                checkpoint, result, list(items[idx + 1:])
                            )
                except intents.LedgerStoppedError as exc:
                    _record_ledger_stop(result, item, list(items[idx + 1:]), exc)
                    break
            else:
                already_applied, unreadable = _classify_or_refuse(
                    home, item, actor=actor, hook_activation=hook_activation
                )
                if unreadable is not None:
                    result.items.append(unreadable)
            if unreadable is not None:
                continue
            if already_applied:
                if continuation is None:
                    result.items.append(
                        ItemResult(n=item.n, id=item.id, verb=item.verb, rc=0,
                                   state="already-applied",
                                   detail=_replace_applied_detail(home, item))
                    )
                continue
            dispatch_span = (
                intents.ledger_write(home)
                if continuation is not None
                else nullcontext(None)
            )
            try:
                with dispatch_span as dispatch_recovered:
                    if continuation is not None:
                        assert dispatch_recovered is not None
                        intents.announce_recovered(dispatch_recovered)
                        result.recovered_rolled_forward.extend(
                            dispatch_recovered.rolled_forward
                        )
                        result.recovered_restored.extend(
                            dispatch_recovered.restored
                        )
                        _check_continuation_record(home, items, idx, result)
                    head_before = (
                        gitops.head_sha(home) if continuation is not None else None
                    )
                    execution = None
                    if continuation is not None:
                        assert case is not None and sheet_sha is not None
                        execution = execution_evidence.ExecutionRef(
                            run_id=continuation.run_id,
                            case_id=case,
                            sheet_sha=sheet_sha,
                            sheet_digest=continuation.sheet_digest,
                            item=item.n,
                            record_id=item.id,
                            verb=item.verb,
                            actor=actor,
                        )
                    item_result = _dispatch(
                        home,
                        item,
                        case=case,
                        actor=actor,
                        hook_activation=hook_activation,
                        execution=execution,
                    )
                    # Read HEAD right after the dispatch, before anything
                    # else can move it: the evidence line below and the
                    # host-outcome halt further down both turn on whether
                    # this ONE dispatch committed anything.
                    no_mutation = (
                        head_before == gitops.head_sha(home)
                        if checkpoint_required
                        else False
                    )
                    if continuation is not None and _host_outcome(item):
                        item_result.evidence = (
                            f"host result returned by {item.verb}"
                            if item_result.rc == 0
                            else f"refused by {item.verb} before its ledger commit; nothing written"
                            if no_mutation
                            else f"host failure returned by {item.verb}"
                        )
                    if item_result.rc in _STOP_CODES:
                        # Fold r1 (F9): this is the ONE item whose rc actually
                        # halted the sheet -- 02-schema.md §3a.2 §5 names
                        # `stopped` as its own receipt state, distinct from an
                        # ordinary per-verb `refused`; `_dispatch` cannot know
                        # at dispatch time whether ITS OWN refusal is the one
                        # that stops the sheet, so `run` (the only place that
                        # DOES know) overrides here, before the item ever joins
                        # `result.items`.
                        item_result.state = "stopped"
                        item_result.kind = refusal_kind(
                            None, rc=item_result.rc, state="stopped"
                        )
                    result.items.append(item_result)
                    if checkpoint_required:
                        assert checkpoint is not None
                        if (
                            no_mutation
                            or item_result.rc != 0
                            or _host_outcome(item)
                        ):
                            _checkpoint_or_halt(
                                checkpoint, result, list(items[idx + 1:])
                            )
                        # A host-outcome verb that failed AFTER its ledger
                        # leg committed leaves a real half-state (the ledger
                        # says routed, the host file may not), and only a
                        # runner can report that obligation -- so the sheet
                        # halts. One that failed with HEAD still where it was
                        # wrote nothing at all: these verbs commit the ledger
                        # before touching the host. An unchanged HEAD proves
                        # the host was never reached. That is an ordinary refusal, and
                        # it is already receipted above; the rest of the sheet
                        # runs. (The steward's first real run, 2026-09-21,
                        # lost five prepared cases to a halt over a route
                        # that had refused at preflight.)
                        if (
                            _host_outcome(item)
                            and item_result.rc != 0
                            and not no_mutation
                        ):
                            result.process_code = decision_code(result.items)
                            raise BookkeepingHalt(
                                f"host outcome failed for item {item.n} ({item.verb}) "
                                "after its ledger commit landed",
                                result,
                                list(items[idx + 1:]),
                            )
            except intents.LedgerStoppedError as exc:
                _record_ledger_stop(result, item, list(items[idx + 1:]), exc)
                break
            sentinel.heartbeat()
            if item_result.rc in _STOP_CODES:
                result.stopped_at = item.n
                # U3 (02-schema.md §3a.1 rule 5 / §3a.2 §5; plan
                # `plan-steward-2026-09-12.md:401-404`): the WHOLE
                # sheet rides the result, not just what ran -- one
                # `not-attempted` `ItemResult` per item this stop left
                # undispatched, so a `--json` consumer (and
                # `cases.receipt`'s own tail loop, `cases.py:1002-1006`,
                # which keys off `n > stopped_at` regardless of any
                # `state` a caller supplies) has a line for every sheet
                # item rather than a silently truncated list. `rc=-1`
                # is a sentinel never used by a real verb outcome
                # (`decision_code` only inspects `rc in (3, 4, 6, 7)`,
                # so it cannot change the sheet's own process_code).
                for remaining in items[idx + 1:]:
                    result.items.append(
                        ItemResult(
                            n=remaining.n, id=remaining.id, verb=remaining.verb,
                            rc=-1, state="not-attempted",
                        )
                    )
                break
        # 11 §4.2's flush — the ONE place that rule is written; `batch`
        # is call site #7 of `cli._mutating_epilogue` (§3.3c). Inside the
        # hold, before the push, always `no_push=True`: the batch owns
        # the single push, so the flush's own commit rides it rather
        # than publishing itself.
        flush_epilogue()
        if not no_push:
            push = verbs.push_pending(home)
            result.pushed = True
            if not push.ok:
                push_exit = push.exit_code
    except BookkeepingHalt:
        flush_epilogue()
        raise
    finally:
        hold.release()
    result.process_code = decision_code(result.items)
    if push_exit is not None:
        # §8: "push failed after the batch's commits" (3) / "rebase
        # conflict after the batch's commits" (4) — discovered AFTER
        # every item's own code, so it outranks the item-derived
        # decision the same way it does for a single verb.
        result.process_code = push_exit
    return result


def write_receipt(
    home: Path | str,
    result: BatchResult,
    sheet_name: str,
    *,
    no_push: bool = False,
    prefix: bool = False,
) -> dict | None:
    """O-2b: the case-receipt block moved verbatim out of
    ``cli._cmd_batch`` — a SECOND, non-nested ``intents.ledger_write``
    acquisition (``cases.receipt`` opens its own; ``run``'s own locked
    section is already closed by the time a caller has a
    :class:`BatchResult` to hand this), so this is a plain function, not
    a continuation of ``run``'s own lock span. ``None`` when *result*
    names no case (``result.case is None`` — every sheet with no
    top-level ``case:`` key, unchanged from before this move: nothing
    receipted, nothing printed). Otherwise returns exactly the dict
    ``cli._cmd_batch`` used to build inline and rides in the ``--json``
    envelope's ``"receipt"`` key: ``{"state": "ok", "pushed": bool |
    None}`` on success, ``{"state": "failed", "reason": str(exc)}`` on a
    ``cases.CaseError``/``gitops.GitOpsError`` — the SAME breadth the
    original inline ``except`` clause caught (``GitOpsError`` is the
    shared base of ``HalfWrittenError``/``intents.LedgerStoppedError``
    too). A receipt failure prints to stderr here, unconditionally
    (json or text mode — matching the original call site, which printed
    before either output branch), and NEVER raises: the batch's own
    ``process_code`` is already decided by the time a caller reaches
    this, and a bookkeeping append failing afterward must never rewrite
    it (F2, `03-decisions.md` S-54 as amended). *no_push* mirrors the
    sheet's own ``--no-push``: the receipt's own commit is pushed
    separately, strictly AFTER ``run``'s single push already returned,
    under the same rule. A direct call from a non-CLI caller (O-3's own
    runner) writes the SAME Application section `cases.receipt` always
    has — this function has no CLI-specific behaviour left in it.

    ``prefix=True`` is the delegated continuation form. It omits ordinals
    already known to have committed Application lines, and after each
    successful checkpoint :func:`run` marks that prefix as preserved. Thus a
    later checkpoint submits only missing or legitimately advanced keys and
    never refreshes an earlier receipt line's timestamp."""
    if result.case is None:
        return None
    home = Path(home)
    # F1: EVERY item rides the receipt, including `already-applied` —
    # `cases.receipt` is idempotent BY KEY now (a re-run of the SAME
    # sheet REPLACES a key's line rather than appending), so the OLD
    # "exclude already-applied, skip the call once nothing remains"
    # filter — the CLI's own former (broken) idempotence mechanism,
    # gate-u3-r1.md F1 — is gone; the real one lives in `cases.receipt`
    # itself now.
    batch_result = {
        "sheet": sheet_name,
        "sheet_sha": result.sheet_sha,
        "stopped_at": result.stopped_at,
        "code": result.process_code,
        "stop_message": result.stop_message,
        "items": [
            item
            for item in result.to_json()["items"]
            if not prefix or item["n"] not in result.preserved_receipt_items
        ],
        # Fold r1 (F2): threaded through for future readers -- `cases.
        # receipt` reads only the keys named in its own docstring and
        # ignores this one, so the section-5 line format is unchanged.
        "actor": result.actor,
        "prefix": prefix,
    }
    if prefix and result.items and not batch_result["items"]:
        # Every ordinal already carries its committed Application line (the
        # ordered checkpoint receipted each one as it landed), so the final
        # prefix receipt has nothing to append. Returning here matters: an
        # empty item list is also the shape `cases.receipt` renders as a
        # whole-sheet "refused before item 1" line, and a completed sheet
        # must never gain that line (observed by hand 2026-09-14, O-3).
        return {"state": "ok", "pushed": None}
    try:
        cases.receipt(home, result.case, batch_result)
    except (cases.CaseError, gitops.GitOpsError) as exc:
        # F2: a receipt failure is a bookkeeping append failing AFTER
        # the batch's own decision already landed — it must NEVER
        # rewrite the batch's own documented exit code (S-54: "1 is
        # emitted only when nothing landed"; by the time this can fail,
        # the batch has already decided its own code).
        print(f"self-learn batch: case receipt: {refusal_text(exc)}", file=sys.stderr)
        return {"state": "failed", "reason": refusal_text(exc)}
    pushed = None
    if not no_push:
        # F6: the receipt's own commit rides OUTSIDE `run`'s single
        # push — it lands strictly AFTER that push already returned, so
        # it is never published by it. Publish it under the SAME
        # `--no-push` rule the sheet's own commits already followed.
        # `push_pending` takes no sentinel/lock of its own (read-only
        # w.r.t. records — the same call `run` itself makes).
        pushed = verbs.push_pending(home).ok
    return {"state": "ok", "pushed": pushed}
