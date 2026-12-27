"""Ledger file operations and queue semantics (T3).

Scope: the FILE-OP halves of the resolution verbs plus queue computation.
Commit/push/sentinel live in T7, which wraps these ops and stages exactly
the returned touched paths (08 §1 Resolution-verbs pin: never ``-A``).

Staging contract for callers (T7): every path this module deletes is either
``git rm``-ed / ``git mv``-ed (deletion already staged) or was untracked
(nothing to stage), so staging = ``git add -- <touched paths that still
exist>``. The returned list is exact and exhaustive either way.

The two single-definition functions (08 §1 ``--json``-stubs pin, §7.1
worker-run-sequence step 2 / P2-4):

- :func:`queue` — THE queue computation: pending records minus
  future-``deferred_until`` (membership is computed, never read off
  ``status`` — 02 §2). ``include_deferred=True`` returns the superset.
- :func:`is_unanalyzed` — THE eligibility predicate: pending, non-deferred,
  and lacking a schema-valid proposal, or proposal ``record_sha`` ≠ the
  current normalized-body hash (content identity, never mtime).

``list``/``status``/the M2 worker all call these; no second definitions.
"""

from __future__ import annotations

import contextlib
import glob as glob_mod
import hashlib
import io
import json
import os
import re
import time
from collections.abc import Iterable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import cast

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from . import hosts as hosts_mod, project_skills
from . import attribution, cache_gc, gitops, intents, lesson_titles
from . import settings
from . import domain
from .primitives import chrono, fsops, names, text, yamlio
from .compilers import BEGIN_MARKER, END_MARKER
from .ledger import Bucket, discover_buckets, home_state, home_state_message, resolve_home
from .normalize import sha_anchor
from .primitives import procs
from .records import RECORD_ID_RE, Record, RecordError, is_retirement
from .skill_scaffold import SkillScaffoldError, validate_skill_name

__all__ = [
    "DEFAULT_DEFER_DAYS",
    "DEFAULT_GLOB_PROBE_BUDGET_S",
    "GLOB_PROBE_BUDGET_ENV",
    "HeldLessonRefusal",
    "LedgerOpsError",
    "ProposalError",
    "PROPOSAL_DESTINATIONS",
    "QueueEntry",
    "RecordNotFound",
    "SheetLineRefusal",
    "StatusRefusal",
    "UNREADABLE_RECORD_ERRORS",
    "UnreadableRecord",
    "acting_as",
    "held_text",
    "refuse_held",
    "steward_acting_home",
    "TRACE_FLAGS",
    "TRACE_FS_VERDICTS",
    "TRACE_OUTCOMES",
    "TRACE_RECOMMENDATIONS",
    "TRACE_REQUIRED",
    "bucket_dir_for_scope",
    "bucket_project_path",
    "create_record",
    "ensure_project_meta",
    "defer_record",
    "defer_until",
    "find_record_path",
    "glob_reaches",
    "globs_may_intersect",
    "is_unanalyzed",
    "list_items",
    "DEFERRED_ONLY",
    "LIVE_STATUSES",
    "proposal_info",
    "queue",
    "read_proposal",
    "record_title",
    "read_record_or_refuse",
    "reopen_record",
    "reroute_record",
    "move_record",
    "carry_skill_bucket",
    "carried_from_blob",
    "carried_version",
    "skill_bucket_carry_plan",
    "SKILL_RENAMED_EVENT",
    "require_status",
    "resolve_record",
    "REOPENABLE_STATUSES",
    "RESOLVABLE_STATUSES",
    "ROUTED_ONLY",
    "stamp_proposal",
    "status_infos",
    "supersede_cycle_check",
    "supersede_record",
    "unparseable_pending",
    "validate_merge_proposal",
    "validate_proposal",
    "write_proposal",
]

#: 02 §1's destination enum, verbatim (list --json surfaces it as-is).
PROPOSAL_DESTINATIONS = ("skill-md", "claude-md", "reference", "new-skill", "hook")

#: Statuses a record may resolve INTO (02 §2; deferral is not a resolution).
RESOLUTION_STATUSES = frozenset({"routed", "rejected", "superseded"})

#: FW-51 (2026-08-26 verb assessment) / 02 §2 "refusals... checked on
#: status, never mere existence" — the statuses a record may legally be
#: acted on FROM, keyed by the terminal status a resolution verb is moving
#: it TO. `resolve_record` used to skip this precondition entirely, so
#: e.g. `graduate` after `reject` silently inverted a human's denial into
#: "the lesson won" — :func:`require_status` closes that at the one
#: place every resolution verb (and `resolve_record` itself) now consults.
LIVE_STATUSES = frozenset({"pending", "deferred"})
#: `superseded` is also reachable from a ROUTED record — corrective
#: supersession of live canon (02 §2) — but never from an already-
#: terminal one (rejected, or already superseded/graduated).
RESOLVABLE_STATUSES = LIVE_STATUSES | frozenset({"routed"})
_RESOLVE_ALLOWED_SOURCE: dict[str, frozenset[str]] = {
    "routed": LIVE_STATUSES,
    "rejected": LIVE_STATUSES,
    "superseded": RESOLVABLE_STATUSES,
}
#: The `confirm-held` / `confirm-recurrence` / `dismiss-suspect` /
#: `followup-done` family: LIVE routed coverage ONLY (11 §2.1/§2.2/§2.5)
#: — a superseded/rejected/pending record has no live coverage for a
#: human to confirm, dismiss a suspect against, or clear a follow-up on.
ROUTED_ONLY = frozenset({"routed"})

#: `reopen` (U-verbs §3.1): only a REJECTED record returns to the draft
#: plane. A SUPERSEDED one has a live successor (or is a merge-collapse
#: loser whose evidence was merged into a survivor) — reopening it would
#: orphan that link; a ROUTED one is `supersede`/a later correcting-
#: destination verb's territory.
REOPENABLE_STATUSES = frozenset({"rejected"})
#: `undefer` (U-verbs §3.1): the exact inverse of `defer`'s own write.
DEFERRED_ONLY = frozenset({"deferred"})

#: U5 (`self-learn reconsider`, `commands/review.md` ~160-186): the
#: statuses a PRIOR decision may have left a record in, over which a
#: successor decision may be recorded — `pending` is excluded (nothing
#: to reconsider yet) and `superseded` is excluded (a live successor
#: already exists; that correction runs through a fresh record, never a
#: reconsider of the superseded one). Not `RESOLVABLE_STATUSES` (which
#: omits `rejected`) and not `RESOLUTION_STATUSES` (which omits
#: `deferred` and includes `superseded`) — a genuinely new set.
RECONSIDERABLE_STATUSES = frozenset({"routed", "rejected", "deferred"})

DEFAULT_DEFER_DAYS = 30  # 02 §2: defer default +30 days

MERGE_ID_RE = re.compile(r"^merge-[0-9a-f]{8}$")
SHA_ANCHOR_RE = re.compile(r"^sha256:[0-9a-f]{12}$")

#: u-schema-decision-trace §3.1 Schema-1: the `gates` mapping's closed key
#: set — every key required, no others admitted (D1). Not exported: it is
#: Schema-1's structural spine, not one of the four Set-F/R/O/V constants
#: (§3.3, §6-D2).
TRACE_GATE_KEYS = ("g0", "t1", "t2", "t3", "t3a", "t4", "tn", "e1", "outcome")

#: Set-F (§3.2): the closed decision-trace flag set (its length is
#: pinned by test_decision_trace.py's own `len(TRACE_FLAGS)` assertion,
#: not restated here as a second hardcoded count -- code gate r1 N11).
#: `pathed-unbuilt` is required by r2 §1.6's PATHED transition rule even
#: though r2 §1.2 omits it — resolved in favour of the rule that has to
#: run (§8-C1). U-ancestry adds the last two (§6.2/§6.1): `canon-hand-
#: written` marks a `g0.canon` "yes" resolved from a HAND-WRITTEN region
#: rather than the compiler's managed section (HW-1); `unregistered-
#: ancestor` marks a directory on the ancestor path that carries a
#: `CLAUDE.md` but is not a registered host (doctrine §3 — a fact told
#: to the human, never registered by the analyst). Tests iterate this
#: tuple; they never hardcode a copy.
TRACE_FLAGS = (
    "near-cluster",
    "cluster-indeterminate",
    "evidence-gap",
    "rehome-suggested",
    "no-cheap-surface",
    "scope-mismatch",
    "consider-local",
    "pathed-unbuilt",
    "canon-hand-written",
    "unregistered-ancestor",
)

#: Set-R (§3.3): the `recommendation` enum. S-67: the fourth value is the
#: human verb `retire` — the decision-trace OUTCOME token stays `GRADUATE`
#: (an internal machine token, orchestrator ruling 2026-09-13), but the
#: recommendation string a proposal writes now names the verb that
#: actually applies it.
TRACE_RECOMMENDATIONS = ("route", "reject", "defer", "retire")

#: Set-O (§3.3): the `gates.outcome` enum. Defined HERE, not in the future
#: `gates.py` (U-table) — the validator needs the set before that module
#: exists; U-table imports TRACE_OUTCOMES rather than redefining `CLS`
#: (§8-O1).
TRACE_OUTCOMES = (
    "HOOK",
    "ALWAYS",
    "PATHED",
    "SKILL",
    "DEMAND",
    "NEW_SKILL",
    "REJECT",
    "DEFER",
    "GRADUATE",
)

#: Set-V (§3.3): the `*.fs.verdict` enum.
TRACE_FS_VERDICTS = ("SILENT", "COSTLY", "LOUD_CHEAP", "INDETERMINATE")

#: §3.4: the quote-containment floor, measured on the FLATTENED quote (not
#: raw length — E5's whitespace twin pins this). Calibrated on `"no error"`
#: (8 chars), the shortest marker in r2 §3's silence lexicon (§6-D6).
_QUOTE_MIN_CHARS = 8

#: X3 / C4 (§3.1a, §3.4a): the literal `roster_sha` value the T3
#: degradation path writes when no roster composer exists yet.
ROSTER_UNAVAILABLE = "unavailable"

#: S-26 (03-decisions.md): the decision trace is MANDATORY. Flipped WITH
#: U-composer, the unit that makes the analyst emit traces by
#: construction (both the worker's model pass and the one-shot analyst
#: now compose the roster/candidate/path-roster ingredients and instruct
#: the producer to emit `gates:`/`flags:`/`recommendation:` on every
#: proposal) — flipping before a producer existed would have refused
#: every proposal and wedged the pipeline (S-26's own "binding constraint
#: is the producer"). Read as a module global AT CALL TIME inside
#: `_validate_gates`, never bound at import — a test's positive control
#: (monkeypatch this to False) must be able to move the outcome (§6
#: builder decision 14).
TRACE_REQUIRED = True

_TITLE_SECTION = {"behavior": "Trigger", "knowledge": "Fact"}
_HEADING_RE = text.HEADING_RE


class LedgerOpsError(Exception):
    """A ledger file operation could not be performed."""


class ProposalError(LedgerOpsError):
    """A proposal sibling is unparseable or violates the 02 §1 schema."""


# S-71: typed refusals, so a runner can tell WHY the ledger refused a
# decision without reading the message. `batch.refusal_kind` is the one
# place these map to a kind; the messages are unchanged.


class RecordNotFound(LedgerOpsError):
    """No record with this id exists in any bucket (S-71 kind ``status``:
    a selected lesson that no longer exists has moved on)."""

    def __init__(self, message: str, *, record_id: str) -> None:
        super().__init__(message)
        self.record_id = record_id


class StatusRefusal(LedgerOpsError):
    """:func:`require_status` refused: the record's status does not fit the
    verb (S-71 kind ``status``). Carries what a runner needs to tell a lesson
    that moved on from its own wrong verb, without parsing the message."""

    def __init__(
        self,
        message: str,
        *,
        record_id: str,
        current_status: str | None,
        allowed: frozenset[str],
    ) -> None:
        super().__init__(message)
        self.record_id = record_id
        self.current_status = current_status
        self.allowed = frozenset(allowed)


class UnreadableRecord(LedgerOpsError):
    """S-71: a record file that exists but does not read back as a record.
    Only a person can repair it, so a sheet item that needs it is refused
    (kind ``needs-person``) and the rest of the sheet goes on."""


#: What a record read raises when the file is not a readable record — the
#: same four types the ledger scan below treats as "not a record". Not a
#: catch-all: anything else still escapes. Since sweep 2's R4 (2026-09-27)
#: a frontmatter that does not load arrives as `RecordError`
#: (`records.FrontmatterLoadError`); `YAMLError` stays as defence in depth.
UNREADABLE_RECORD_ERRORS = (RecordError, OSError, UnicodeDecodeError, YAMLError)


@dataclass
class Preview:
    """What the earlier lines of a previewed sheet would have changed in the
    ledger (``batch.dry_run``), kept in memory. The reads below that a verb's
    checks go through ask it first, so a later line is checked against the
    ledger the run would find (W-316). Filled by :func:`leave_in_preview`."""

    #: record id -> the lesson as those lines leave it, and the file it is in.
    records: dict[str, Record] = field(default_factory=dict)
    paths: dict[str, Path] = field(default_factory=dict)
    #: The proposal files those lines would have deleted.
    swept: set[Path] = field(default_factory=set)
    #: Bucket -> project path, for a bucket a move would have created.
    projects: dict[Path, Path] = field(default_factory=dict)


#: The open preview, ``None`` outside one. A ContextVar for the reasons
#: :data:`_ACTING` is one.
_PREVIEW: ContextVar[Preview | None] = ContextVar("self_learn_preview", default=None)


@contextlib.contextmanager
def previewing(preview: Preview) -> Iterator[None]:
    """While open, a lesson, its file and its proposals are read as *preview*
    has them (W-316). For a preview only: a write must start from the disk."""
    token = _PREVIEW.set(preview)
    try:
        yield
    finally:
        _PREVIEW.reset(token)


def in_preview() -> bool:
    """Whether a sheet's preview is open."""
    return _PREVIEW.get() is not None


def _previewed(record_id: str) -> Record | None:
    """A copy of the lesson as the open preview has it, else ``None``."""
    preview = _PREVIEW.get()
    record = preview.records.get(record_id) if preview is not None else None
    return None if record is None else Record.from_text(record.to_text())


def current_record(path: Path) -> Record:
    """:meth:`Record.from_path`; in a preview, the lesson as it would be."""
    return _previewed(path.stem) or Record.from_path(path)


def record_file_text(path: Path) -> str:
    """The text of *path*; in a preview, a lesson's as it would be. A proposal
    (``<id>.yaml``) is read from the disk."""
    record = _previewed(path.stem) if path.suffix == ".md" else None
    return path.read_text(encoding="utf-8") if record is None else record.to_text()


def record_file_exists(path: Path) -> bool:
    """Whether *path* is a lesson's file, or in a preview would be."""
    preview = _PREVIEW.get()
    if preview is not None and path.stem in preview.paths:
        return preview.paths[path.stem] == path
    return path.exists()


def proposal_file_exists(path: Path) -> bool:
    """Whether the proposal file *path* exists, or in a preview still would."""
    preview = _PREVIEW.get()
    return path.is_file() and (preview is None or path not in preview.swept)


def leave_in_preview(
    path: Path, record: Record, *, sweeps: bool = True,
    bucket_dir: Path | None = None, project_path: Path | None = None,
) -> None:
    """Record in the open preview what a verb that would apply leaves behind:
    *record* is the lesson at *path* after it. *sweeps*: the verb deletes the
    lesson's proposal files (:func:`remove_proposal_siblings`). *bucket_dir*:
    the bucket a move takes it to, with the *project_path* it is stamped with.
    Writes nothing; does nothing outside a preview.

    A file whose frontmatter names another id (hand-corrupted) is left out:
    its later lines are previewed against the disk (E0b gate F1)."""
    preview = _PREVIEW.get()
    if preview is None or record.id != path.stem:
        return
    source = path.parent.parent
    if sweeps:
        preview.swept.update(proposal_siblings(source, record.id))
    target = bucket_dir if bucket_dir is not None else source
    if project_path is not None and not (target / "meta.yaml").is_file():
        preview.projects[target] = Path(project_path).expanduser().resolve()
    plane = "pending" if record.status in LIVE_STATUSES else "resolved"
    preview.records[record.id] = record
    preview.paths[record.id] = target / plane / path.name


def read_record_or_refuse(path: Path) -> Record:
    """:meth:`Record.from_path`, or :class:`UnreadableRecord` naming the file
    when it does not read back (S-71 §8.2 and its fold: the item's own file
    in ``batch.classify``, and every SECOND record a sheet verb reads).
    In a preview, the lesson as :func:`previewing` has it."""
    try:
        return current_record(path)
    except UNREADABLE_RECORD_ERRORS as exc:
        raise UnreadableRecord(
            f"record file {path} cannot be read as a record — a person must "
            f"repair it by hand: {exc}"
        ) from exc


class SheetLineRefusal(LedgerOpsError):
    """The request itself is wrong and fails the same way every time (S-71
    kind ``bad-line``): a defer date in the past, a supersession onto itself
    or into a cycle, a link to a record that does not exist. A
    :class:`LedgerOpsError` so every existing exit code is unchanged."""


class HeldLessonRefusal(SheetLineRefusal):
    """S-81 (2026-10-08, the ledger-level fix): the steward asked the ledger
    to change a lesson the overseer holds -- one an open parked case names
    (``cases.held_lessons``). Raised by :func:`refuse_held`, before anything
    is written, whichever verb or sheet key led there. S-71 kind
    ``bad-line``: the steward's own request is the mistake."""

    def __init__(self, message: str, *, record_id: str, cases: Iterable[str]) -> None:
        super().__init__(message)
        self.record_id = record_id
        self.cases = tuple(cases)


# ------------------------------------------------- who is acting (S-81)

#: S-81 (2026-10-08): who is acting on the ledger right now, innermost
#: last, as ``(actor, home)`` pairs. A runner that knows its actor opens a
#: scope (:func:`acting_as`): the steward's whole run (`steward.run`) and
#: every batch run or preview (`batch.run` / `batch.dry_run`, from their
#: own validated ``actor``). Never read off a verb's ``by`` -- a sheet line
#: may name its own ``by``. A ContextVar, not a module flag, so a scope
#: never outlives its run and never reaches another thread.
_ACTING: ContextVar[tuple[tuple[str, str], ...]] = ContextVar(
    "self_learn_acting", default=()
)


@contextlib.contextmanager
def acting_as(actor: str, home: Path | str) -> Iterator[None]:
    """Open an actor scope for *home* (see :data:`_ACTING`). Scopes nest
    and only add: a scope opened inside the steward's never lifts its
    hold, whatever actor it names."""
    token = _ACTING.set(_ACTING.get() + ((actor, str(home)),))
    try:
        yield
    finally:
        _ACTING.reset(token)


def steward_acting_home() -> Path | None:
    """The ledger home of the innermost steward scope, or ``None`` when
    the steward is not acting (a person, the overseer, the miner)."""
    for actor, home in reversed(_ACTING.get()):
        if actor == "steward":
            return Path(home)
    return None


def held_text(record_id: str, rows: Iterable[dict]) -> str:
    """S-81: the one sentence for a lesson the overseer holds, naming each
    parked case that holds it with that case's reason -- the ledger's
    refusal and the steward's own (`steward._held_sentence`) alike. It
    names the lesson once, after "holds", so a caller that prefixes the
    line's own id does not repeat it at the start (gate S1c nit)."""
    named = ", ".join(
        f"{row.get('case')} ({row.get('parked_reason') or 'no reason given'}"
        + ("; its file fails its freeze-hash check" if row.get("frozen_ok") is False else "")
        + ")"
        for row in rows
    )
    return (
        f"the overseer holds {record_id} (parked case {named}); the steward may change "
        "nothing of it until the overseer decides -- it may add a note to that case in "
        "overseer-notes.yaml"
    )


def refuse_held(home: Path | str | None, record_ids: Iterable[str], *, model_title: bool = False) -> None:
    """S-81, the ledger refuses (2026-10-08, the user's "a, go ahead with
    the ledger-level fix"): while the steward is acting
    (:func:`steward_acting_home`), raise :class:`HeldLessonRefusal` for the
    first of *record_ids* the overseer holds (``cases.held_lessons`` --
    the one definition the overseer's queue reads too). A no-op for every
    other actor: a person and the overseer are never refused here.

    Called from the two gates every write to a lesson record passes before
    anything is written: :func:`require_status` (each record a verb
    changes the status of, or names as a replacement) and
    ``verbs._scan_or_refuse`` (P2-7: every record file a verb rewrites --
    a collapse's losers, a completed ``supersedes:``, a note). *home*
    ``None`` reads the steward scope's own home."""
    acting = steward_acting_home()
    if acting is None and not model_title:
        return
    ids = [str(rid) for rid in record_ids if rid]
    if not ids:
        return
    from . import cases  # deferred: `cases` imports this module

    ledger = home if home is not None else acting
    assert ledger is not None
    held = cases.held_lessons(ledger)
    for record_id in ids:
        rows = held.get(record_id)
        if rows:
            raise HeldLessonRefusal(
                held_text(record_id, rows),
                record_id=record_id,
                cases=[str(row.get("case")) for row in rows],
            )


# --------------------------------------------------------------------- yaml


def _yaml() -> YAML:
    return yamlio.rt_yaml(preserve_quotes=True, width=4096, sequence_indent=(2, 4, 2))


def _load_yaml_map(path: Path) -> dict:
    try:
        data = _yaml().load(path.read_text(encoding="utf-8"))
    except (YAMLError, OSError, UnicodeDecodeError) as exc:
        raise ProposalError(f"unparseable YAML at {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ProposalError(f"{path} is not a YAML mapping")
    return data


def _dumps_yaml(data: dict) -> str:
    """The serialization half of `_dump_yaml`, split out in fold r1
    (Finding 10) so `worker._install_staged`'s merge branch can write
    its OWN temp file (`.install-<rid>.tmp`) the same one-step way its
    non-merge branch two lines below already does (`tmp.write_text`) --
    instead of nesting a SECOND temp-file-plus-rename (`_dump_yaml`,
    now `fsops.atomic_write`) inside the first. That nesting was
    harmless on an ordinary exception (`atomic_write`'s own cleanup
    runs) but left an orphaned INNER temp file un-sweepable by
    `_clean_stale_install_temps`'s glob on a SIGKILL between the inner
    write and its rename -- see `primitives/fsops.py`'s module
    docstring for the full analysis. No other caller of `_dump_yaml`
    needed this split; `worker.py`'s one OTHER `_dump_yaml` call site
    (`_run_stage0`, writing a merge verdict straight to its own live
    proposal path, not to a swept temp name) is unaffected and
    unchanged."""
    buf = io.StringIO()
    _yaml().dump(data, buf)
    return buf.getvalue()


def _dump_yaml(data: dict, path: Path) -> None:
    """Sprint 2 M-I (D6): the ledger-content class (proposals, project
    meta -- and, via `hosts._dump_meta`'s own delegation to this
    function, host bucket meta too) -- atomic + fsync'd, symlinks
    refused. Was a bare `Path.write_text`."""
    fsops.atomic_write(path, _dumps_yaml(data), preserve_mode=True, fsync=True)


# ---------------------------------------------------------------------- git


def _is_tracked(home: Path, path: Path) -> bool:
    """M-D: routes through the bounded seam (:func:`gitops.is_tracked`)
    instead of shelling ``git`` out directly (closes A8/C12a)."""
    from . import gitops

    return gitops.is_tracked(home, path)


def _git_mv(home: Path, src: Path, dest: Path) -> None:
    """``git mv`` *src* -> *dest*, bounded. M-G: this module's own
    ``_git``/``_git_ok`` (a bare, unbounded ``subprocess.run`` — the same
    "blocking with a sane timeout was fiction" defect ``gitops.py``'s
    docstring names for ITS pre-fix ``_git``) are retired once this, the
    last direct caller of either, is migrated onto the shared bounded
    primitive instead. Raises :class:`LedgerOpsError` on a non-zero exit
    OR a timeout — same failure surface callers already handle, one more
    way to reach it. M-G fold r1 MINOR 1: ``procs`` is a module-level
    import (the pinned slot after ``from .normalize import sha_anchor``)
    — no cycle (``primitives`` is a leaf); local import dropped."""
    from . import gitops

    try:
        proc = procs.run_bounded(
            ["git", "-C", str(home), "mv", names.git_arg(home, src), names.git_arg(home, dest)],
            timeout=gitops.GIT_LOCAL_TIMEOUT,
        )
    except procs.BoundedTimeout as exc:
        raise LedgerOpsError(f"git mv {src} {dest} did not finish: {exc}") from exc
    if proc.returncode != 0:
        raise LedgerOpsError(f"git mv {src} {dest} failed: {proc.stderr.strip()}")


def _remove_file(home: Path, path: Path) -> bool:
    """``git rm --quiet`` (only when tracked — :func:`gitops.remove` has
    no ``--ignore-unmatch``, unlike this function's pre-M-D direct ``_git``
    call) + fs remove (the file may be untracked mid-review — 08 §1
    Proposal-lifecycle pin). True iff the file existed.

    M-D: routes through :func:`gitops.is_tracked` / :func:`gitops.remove`
    instead of this module's own ``_git`` (closes A8/C12a).

    Raises :class:`gitops.GitOpsError` on a failed ``git rm`` — NOT
    :class:`gitops.HalfWrittenError`. M-D fold r2 (BLOCKER) had this
    function catch and convert itself, naming only the ONE path it was
    working on; M-D fold r3 (MINOR) undid that, because every one of
    this function's four callers (``remove_proposal_siblings``'s two
    call sites; ``verbs.route``'s belt-and-braces merge-path cleanup;
    ``verbs.bucket_prune``'s per-bucket ``meta.yaml`` loop) calls this
    AFTER an earlier mutation in the same sequence — a ``git mv``, an
    earlier ``supersede_record``, or an earlier loop iteration's own
    successful removal — and only the CALLER holds that accumulated
    ``touched`` list. A bare :class:`gitops.GitOpsError` reaching
    ``cli.py``'s dispatch (~:1899-1906) is fine ONLY when nothing was
    mutated yet; every caller here is past that point, so every caller
    converts to :class:`gitops.HalfWrittenError` via ``.for_commit(...)``
    built with its own enclosing ``touched`` — see
    :func:`remove_proposal_siblings`, :func:`verbs.bucket_prune`,
    :func:`verbs.route`."""
    from . import gitops

    if not path.exists():
        return False
    if gitops.is_tracked(home, path):
        gitops.remove(home, path)
    if path.exists():  # untracked (or no git repo): git rm left it in place
        path.unlink()
    return True


# --------------------------------------------------------------------- time


def _now(now: datetime | None) -> datetime:
    return now if now is not None else datetime.now(timezone.utc)


def _now_iso() -> str:
    return chrono.now_iso()


def _ts_str(value) -> str | None:
    """Render a frontmatter timestamp for JSON output."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).strftime(chrono.ISO_FORMAT)
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _age_days(created_at, now: datetime) -> int:
    # M-B: ``_to_dt`` moved to ``primitives.chrono`` (domain.py's clock) —
    # this call site is repointed, not a new domain consumer.
    return chrono.age_days(chrono.to_dt(created_at), now)


# ---------------------------------------------------------- bucket routing


def bucket_dir_for_scope(
    home: Path, scope: str, *, project_path: Path | None = None
) -> Path:
    """Map a record scope to its bucket dir (doc 13 §3 layout):
    ``skill:<name>`` → ``<home>/skills/<name>`` — but the name is
    validity-gated against registered projects and the skills root first (H-3:
    capture may be open, but a skill bucket that no host skill backs is a
    typo, not a bucket); ``user`` → ``<home>/user``; ``project`` →
    ``<home>/projects/<slug_for(project_path)>`` (the path is REQUIRED —
    project buckets are per-project now, doc 13 §0 point 2)."""
    from .hosts import HostsError, load_hosts, skill_dir_for, slug_for

    if scope == "user":
        return home / "user"
    if scope == "project":
        if project_path is None:
            raise LedgerOpsError(
                "project scope needs a project_path — per-project buckets "
                "(doc 13 §3) cannot be resolved without the project's path"
            )
        return names.component_path(home / "projects", slug_for(project_path))
    if isinstance(scope, str) and scope.startswith("skill:"):
        name = scope[len("skill:") :]
        try:
            if project_skills.resolve(home, name, capture=True) is None:
                skill_dir_for(load_hosts(home), name)  # root skill
        except HostsError as exc:
            raise LedgerOpsError(str(exc)) from exc
        return names.component_path(home / "skills", name)
    raise LedgerOpsError(
        f"scope must be skill:<name>, project, or user, got {scope!r}"
    )


def ensure_project_meta(bucket_dir: Path, project_path: Path | str) -> Path:
    """Write ``meta.yaml`` ({"path": <resolved project path>}) beside a
    project bucket on first creation (doc 13 §3: the slug alone is lossy).
    Existing meta is never rewritten — but a MISMATCH is refused, never
    silently accepted (audit 2026-07-16 BLOCKER 1): if the bucket already
    claims a different project, this caller's records would compile into
    that other project's canon. Two paths can only meet here through a
    slug collision or a hand-edit, and both are bugs, not routine.
    Re-pointing a bucket at a moved repo is ``host rebind``'s job.
    Returns the meta path."""
    bucket_dir.mkdir(parents=True, exist_ok=True)
    meta = bucket_dir / "meta.yaml"
    wanted = Path(project_path).expanduser().resolve()
    if not meta.is_file():
        _dump_yaml({"path": str(wanted)}, meta)
        return meta
    recorded = bucket_project_path(bucket_dir)
    if recorded is None:
        raise LedgerOpsError(
            f"{meta} is unreadable or has no path — a project bucket "
            "without its recorded path cannot be trusted to compile "
            "anywhere (doc 13 §3); repair it or re-capture"
        )
    if names.registration_key(Path(recorded).expanduser().resolve()) != names.registration_key(wanted):
        raise LedgerOpsError(
            f"project bucket {bucket_dir} belongs to {recorded}, not "
            f"{wanted} — refusing to file this project's records in "
            "another project's bucket (they would compile into ITS "
            "CLAUDE.md); if that repo MOVED, run `self-learn host rebind "
            f"{recorded} {wanted}`"
        )
    return meta


def bucket_project_path(bucket_dir: Path) -> Path | None:
    """Read a project bucket's recorded absolute path from its
    ``meta.yaml`` (None when missing/unparseable — callers refuse)."""
    meta = Path(bucket_dir) / "meta.yaml"
    if not meta.is_file():
        preview = _PREVIEW.get()
        return preview.projects.get(Path(bucket_dir)) if preview is not None else None
    try:
        data = _load_yaml_map(meta)
    except ProposalError:
        return None
    value = data.get("path")
    if os.name == "nt" and isinstance(value, str) and not Path(value).is_absolute():
        return None  # For example a Unix path in a historical checkout.
    return Path(value) if isinstance(value, str) and value else None


def require_writable_home(home: Path | str) -> Path:
    """The WRITE-surface home gate (audit 2026-07-16 BLOCKER 11): refuse
    BEFORE writing anything when the home is missing or is not a git repo.

    Without it, ``teach`` into a nonexistent home happily created the
    bucket dirs, wrote the record, and THEN failed its commit ("record
    written but uncommitted") — leaving the lesson in an untracked
    directory that nothing will ever push, in a home the user probably
    did not mean. A missing bucket dir inside a VALID home is different
    and still auto-creates: that is ordinary."""
    state = home_state(home)
    if state in ("missing", "not-a-repo"):
        raise LedgerOpsError(home_state_message(state, home))
    return Path(home)


def create_record(
    home: Path, record: Record, *, project_path: Path | None = None
) -> Path:
    """Write a Record into its bucket's ``pending/``, creating bucket dirs
    on demand. Project-scoped records need ``project_path`` and get a
    ``meta.yaml`` written beside the bucket on first creation (doc 13 §3).
    Returns the created path."""
    require_writable_home(home)  # nothing is written into a broken home
    if os.name == "nt" and record.scope == "project" and project_path is not None:
        from .primitives._capture_windows import verify_project

        verify_project(home, project_path)
    bucket_dir = bucket_dir_for_scope(home, record.scope, project_path=project_path)
    if os.name == "nt":
        from .primitives._capture_windows import checked_path

        try:
            checked_path(home, bucket_dir / "meta.yaml")
            checked_path(home, bucket_dir / "pending" / f"{record.id}.md")
        except ValueError as exc:
            raise LedgerOpsError(str(exc)) from exc
    if record.scope == "project":
        ensure_project_meta(bucket_dir, project_path)
    elif record.scope.startswith("skill:"):
        project_skills.ensure(home, bucket_dir.name)
    pending = bucket_dir / "pending"
    pending.mkdir(parents=True, exist_ok=True)
    path = pending / f"{record.id}.md"
    if path.exists() or (bucket_dir / "resolved" / f"{record.id}.md").exists():
        raise LedgerOpsError(f"record {record.id} already exists in {bucket_dir}")
    record.write(path)
    return path


def find_record_path(
    home: Path, record_id: str, statuses: tuple[str, ...] = ("pending", "resolved")
) -> Path:
    """Locate ``lrn-<id>.md`` across every bucket (pending first). In a
    preview, where the earlier lines of the sheet would have put it."""
    if not RECORD_ID_RE.match(record_id or ""):
        raise LedgerOpsError(f"not a record id: {record_id!r}")
    preview = _PREVIEW.get()
    if preview is not None and record_id in preview.paths:
        path = preview.paths[record_id]
        if path.parent.name in statuses:
            return path
        raise RecordNotFound(
            f"record {record_id} not found under {home}", record_id=record_id
        )
    for sub in statuses:
        for bucket in discover_buckets(home):
            p = bucket.path / sub / f"{record_id}.md"
            if p.is_file():
                return p
    raise RecordNotFound(
        f"record {record_id} not found under {home}", record_id=record_id
    )


class TitleConflict(LedgerOpsError):
    """The record changed since a title edit or generation began."""


def title_record_paths(home: Path) -> dict[str, list[Path]]:
    paths: dict[str, list[Path]] = {}
    for bucket in discover_buckets(home):
        for slot in ("pending", "resolved"):
            for path in (bucket.path / slot).glob("lrn-*.md"):
                if RECORD_ID_RE.fullmatch(path.stem):
                    paths.setdefault(path.stem, []).append(path)
    return paths


def _title_record(home: Path, record_id: str, paths: list[Path]) -> tuple[Path, Record, bytes]:
    if not paths:
        raise RecordNotFound(f"lesson {record_id} could not be found", record_id=record_id)
    if len(paths) != 1:
        raise LedgerOpsError(f"lesson {record_id} appears more than once")
    path = paths[0]
    if path.resolve() != home.resolve() / path.relative_to(home):
        raise LedgerOpsError(f"lesson {record_id} has a redirected path")
    try:
        original = path.read_bytes()
        record = Record.from_text(original.decode("utf-8").replace("\r\n", "\n"))
    except (OSError, UnicodeError, RecordError) as exc:
        raise LedgerOpsError(f"lesson {record_id} is unreadable") from exc
    if record.id != record_id:
        raise LedgerOpsError(f"lesson {record_id} has a different ID in its file")
    return path, record, original


def _write_title(home: Path, path: Path, record: Record, original: bytes,
                 *, title: str, origin: str) -> None:
    if gitops.paths_dirty(home, path):
        raise LedgerOpsError(f"lesson {record.id} has uncommitted changes")
    refuse_held(home, [record.id], model_title=origin == "model")
    actor = attribution.current_actor() or "human"
    record.set_display_title(title, origin=origin, actor=actor)
    record.validate()

    # Preserve the exact bytes after the frontmatter, even on a CRLF
    # ledger. Title edits cannot invalidate proposal or target hashes.
    delimiter = b"\r\n" if original.startswith(b"---\r\n") else b"\n"
    lines = original.splitlines(keepends=True)
    closing = next(i for i, line in enumerate(lines[1:], 1) if line in (b"---\n", b"---\r\n"))
    original_body = b"".join(lines[closing + 1:])
    header = record.to_text().split("\n---\n", 1)[0].encode("utf-8")
    updated = header.replace(b"\n", delimiter) + delimiter + b"---" + delimiter + original_body

    subject = f"self-learn: title {record.id} ({origin})"
    intent = intents.begin(home, "title", [path], subject)
    try:
        fsops.atomic_write(path, updated)
        intents.complete(intent)
        gitops.stage_and_commit(home, [path], subject)
    except (OSError, gitops.GitOpsError) as exc:
        raise gitops.HalfWrittenError(
            "The title update was interrupted. Its ledger transaction can be recovered.",
            repair="self-learn reconcile",
        ) from exc
    intents.finish(intent)


def update_lesson_title(home: Path, record_id: str, expected_revision: int, title: str,
                        *, model_source: str | None = None) -> dict[str, str | int]:
    """The authority for both owner and model updates. Re-read after recovery."""
    if not RECORD_ID_RE.fullmatch(record_id):
        raise LedgerOpsError("Use a valid lesson ID.")
    origin = "model" if model_source is not None else "owner"
    error = lesson_titles.title_error(title, model=origin == "model")
    if error:
        raise LedgerOpsError(error)
    title = title.strip()
    home = require_writable_home(home)
    with intents.ledger_write(home) as recovered:
        intents.announce_recovered(recovered)
        path, record, original = _title_record(home, record_id, title_record_paths(home).get(record_id, []))
        revision = record.title_revision
        same = record.title_origin == origin and record.display_title == title
        if model_source is not None and (
            record.title_origin == "owner" or lesson_titles.source_digest(record) != model_source
        ):
            raise TitleConflict("The lesson changed while its title was being written.")
        if revision != expected_revision and (not same or revision != expected_revision + 1):
            raise TitleConflict("The title changed. Review the current title before saving.")
        if not same:
            _write_title(home, path, record, original, title=title, origin=origin)
        return {"id": record.id, "title": title, "revision": record.title_revision, "origin": origin}


#: Preferred human-facing order for a status list in a refusal message —
#: never a bare ``sorted()`` (which would read "deferred/pending/routed",
#: burying the common case last).
_STATUS_DISPLAY_ORDER = ("pending", "deferred", "routed", "rejected", "superseded")


def _status_phrase(allowed) -> str:
    ordered = [s for s in _STATUS_DISPLAY_ORDER if s in allowed]
    ordered += sorted(set(allowed) - set(_STATUS_DISPLAY_ORDER))
    return "/".join(ordered)


def require_status(
    home: Path,
    record_id: str,
    allowed: frozenset[str],
    *,
    verb: str,
    reason: str | None = None,
) -> tuple[Path, Record]:
    """Terminal-state precondition helper (02 §2: refusals are checked
    **on status, never mere existence** — the pin ``rehome``/``rescope``
    already followed, generalized here as the ONE place every resolution
    verb, plus :func:`resolve_record` itself, now consults — closing
    FW-51's root cause).

    Resolves *record_id* across BOTH ``pending/`` AND ``resolved/``
    (:func:`find_record_path`'s default statuses) — an existing record is
    never reported "not found" merely because its CURRENT status makes
    *verb* illegal; that used to surface as a lying exit 64 for `route` /
    `reject` / `defer` on an already-resolved record (FW-51). When the
    record's status is not in *allowed*, raises :class:`LedgerOpsError`
    naming the record and its actual status — BEFORE any lock or
    mutation; nothing is written on refusal. Returns ``(path, record)``
    so callers need not re-read the file.

    *reason* (FW-51 code gate r1, root-cause extra (i)): when given,
    REPLACES the generic ``"{verb} needs status ..."`` tail with this
    exact text — the one door that lets `confirm-held` / `confirm-
    recurrence` / `dismiss-suspect` route through this SAME helper while
    keeping their pre-existing, differently-worded refusal messages
    byte-identical (pinned verbatim by `test_dismiss_suspect.py`).
    Absent, the tail is generic and names *verb* itself.

    S-81 (2026-10-08): while the steward acts, a lesson the overseer holds
    is refused here first (:func:`refuse_held`), whatever its status --
    this is one of the two gates the ledger-level hold sits on.

    In a preview the status is the one :func:`previewing` has (W-316)."""
    path = find_record_path(home, record_id)
    refuse_held(home, [record_id])
    record = current_record(path)
    if record.status not in allowed:
        detail = (
            reason
            if reason is not None
            else f"{verb} needs status {_status_phrase(allowed)} (02 §2)"
        )
        raise StatusRefusal(
            f"record {record_id} is {record.status!r} — {detail}",
            record_id=record_id,
            current_status=record.status,
            allowed=allowed,
        )
    return path, record


# ----------------------------------------------------------- proposal I/O


def _proposal_path(bucket_dir: Path, record_id: str) -> Path:
    return bucket_dir / "proposals" / f"{record_id}.yaml"


def read_proposal(path: Path) -> dict:
    """Parse a proposal sibling (no schema validation — see
    :func:`validate_proposal`). S-67's one read-side compatibility
    normalization maps an already-stored ``recommendation: graduate``
    to ``retire`` before any reader branches on the value."""
    data = _load_yaml_map(path)
    _normalize_legacy_recommendation(data)
    return data


def _normalize_legacy_recommendation(data: dict) -> None:
    """Read S-67's legacy recommendation spelling as ``retire``.

    This is the one normalizer shared by stored proposal reads and direct
    validation. New analyses remain constrained by
    :data:`TRACE_RECOMMENDATIONS` and therefore never write ``graduate``.
    """
    if data.get("recommendation") == "graduate":
        data["recommendation"] = "retire"


def _validate_card(data: dict) -> None:
    """02 §1 `card:` map — human-facing review sections. Optional; shape
    only (mapping of non-empty str → non-empty str). The section SET is
    governed by the skill's card-sections.yaml registry, deliberately
    not enforced here: required-section strictness is revisited at T13."""
    card = data.get("card")
    if card is None:
        return
    if not isinstance(card, dict) or not card:
        raise ProposalError("card must be a non-empty mapping of sections")
    for key, text in card.items():
        if not isinstance(key, str) or not key.strip():
            raise ProposalError("card section keys must be non-empty strings")
        if not isinstance(text, str) or not text.strip():
            raise ProposalError(f"card section {key!r} must be non-empty text")


#: FW-31/Y-22 lint block: enum, never a numeric score (counted-not-modeled,
#: worker-ecology §4.3; routing-doctrine.md lint subsection is the source
#: of judgment for these three fields).
_LINT_TRIGGER_RECOGNIZABLE_VALUES = ("yes", "partial", "no")


def _validate_lint(data: dict) -> None:
    """02 §1 / FW-31 optional ``lint:`` block (behavior records only —
    knowledge records have no firing moment to recognize). Symmetric with
    :func:`_validate_hook_extension`: absence is always valid; presence is
    shape-checked field by field and any malformed field is a
    :class:`ProposalError`. ``trigger_recognizable`` is an enum,
    ``why_present`` a bool, ``sharpening`` an optional non-empty string —
    never a numeric/confidence score (14 §6; worker-ecology §4.3)."""
    lint = data.get("lint")
    if lint is None:
        return
    if not isinstance(lint, dict):
        raise ProposalError("lint must be a mapping")
    trigger = lint.get("trigger_recognizable")
    if trigger not in _LINT_TRIGGER_RECOGNIZABLE_VALUES:
        raise ProposalError(
            "lint.trigger_recognizable must be one of "
            f"{list(_LINT_TRIGGER_RECOGNIZABLE_VALUES)}, got {trigger!r}"
        )
    why_present = lint.get("why_present")
    if not isinstance(why_present, bool):
        raise ProposalError(f"lint.why_present must be a bool, got {why_present!r}")
    sharpening = lint.get("sharpening")
    if sharpening is not None and (
        not isinstance(sharpening, str) or not sharpening.strip()
    ):
        raise ProposalError("lint.sharpening must be non-empty text when present")


#: 08 §4 replay row: 2–3 allow + 2–3 deny examples per hook proposal.
_HOOK_EXAMPLES_MIN, _HOOK_EXAMPLES_MAX = 2, 3
_HOOK_KEYS = ("tools", "path_regex", "deny_message")
#: S-73: a block's keys are a closed set PER MODE. `mode` and `event` are
#: optional in both (absent = deny, PreToolUse); a warn block carries
#: `warn_message` where a deny block carries `deny_message`.
#: S-247: `field` is optional too -- the tool_input key read for the
#: block's MCP tools (`hook_compiler.tools_problem`).
_HOOK_OPTIONAL_KEYS = ("mode", "event", "field")
_HOOK_REQUIRED_KEYS = {
    "deny": _HOOK_KEYS,
    "warn": ("tools", "path_regex", "warn_message"),
}


@lru_cache(maxsize=256)
def _ere_problem(pattern: str) -> str | None:
    """Memoized :func:`hook_compiler.validate_ere` — validation runs on
    every eligibility computation (``list``/``status --fast`` freshness),
    and each uncached check is a grep subprocess."""
    from .hook_compiler import validate_ere

    return validate_ere(pattern)


def _validate_hook_extension(data: dict) -> None:
    """02 §1 hook-destination extension (M3): ``hook:`` structured compile
    input + analyst-authored replay ``examples``; ``script`` is optional
    at validation — the CLI stamps it (:func:`stamp_proposal`), the model's
    emitted value is never trusted with executable bytes."""
    from .hook_compiler import (
        HOOK_EVENTS,
        HOOK_MODES,
        MODE_EVENTS,
        MODE_MESSAGE_KEY,
        MODE_VERDICTS,
        WARN_MESSAGE_MAX,
        tool_covers,
        tools_problem,
    )

    dest = data.get("destination")
    present = [k for k in ("hook", "examples", "script") if data.get(k) is not None]
    if dest != "hook":
        if present:
            raise ProposalError(
                f"{'/'.join(present)} only belong on a destination: hook "
                f"proposal, got destination {dest!r}"
            )
        return

    hook = data.get("hook")
    if not isinstance(hook, dict):
        raise ProposalError(
            "a hook proposal carries the structured compile input — "
            "hook: {tools, path_regex, deny_message} for a deny hook, or "
            "{mode: warn, event, tools, path_regex, warn_message} for a "
            "warning hook (02 §1 hook extension; S-73)"
        )
    # key=repr (S6): YAML mapping keys need not be strings — a `hook:`
    # block with 2+ unknown keys of mutually incomparable types (e.g.
    # `{1: x, zzz: y}`) makes bare `sorted()` raise `TypeError`, which is
    # neither `ProposalError` nor `LedgerOpsError` and escapes every
    # caller's `except ProposalError` (FW-63). `repr()` is total on any
    # object and stable enough for a deterministic error message; the
    # sort order itself carries no semantic meaning here.
    # S-73: the mode decides the block's closed key set, so it is read
    # first. Absent = deny (every block written before S-73).
    mode = hook.get("mode", "deny")
    if mode not in HOOK_MODES:
        raise ProposalError(f"hook.mode must be one of {list(HOOK_MODES)}, got {mode!r}")
    event = hook.get("event", "PreToolUse")
    if event not in HOOK_EVENTS:
        raise ProposalError(f"hook.event must be one of {list(HOOK_EVENTS)}, got {event!r}")
    if event not in MODE_EVENTS[mode]:
        raise ProposalError(
            f"hook.event {event} needs mode: warn — a {mode} hook runs on "
            f"{' or '.join(MODE_EVENTS[mode])} only (a deny after the call has "
            "run means nothing)"
        )
    required = _HOOK_REQUIRED_KEYS[mode]
    allowed = (*_HOOK_OPTIONAL_KEYS, *required)
    wrong_mode = sorted(
        key for other, key in MODE_MESSAGE_KEY.items() if other != mode and key in hook
    )
    if wrong_mode:
        raise ProposalError(
            f"hook key(s) {wrong_mode} belong to another mode — a mode: {mode} "
            f"block carries {MODE_MESSAGE_KEY[mode]}"
        )
    unknown = sorted(set(hook) - set(allowed), key=repr)
    if unknown:
        raise ProposalError(f"unknown hook key(s) {unknown} — allowed: {list(allowed)}")
    # Paired with `unknown` above: currently safe (both operands are
    # `str`-only, drawn from the key tuples), but the pairing invites the
    # same bug if this ever sorts a set with a non-`str` operand — same
    # `key=repr` fix applied defensively.
    missing = sorted(set(required) - set(hook), key=repr)
    if missing:
        raise ProposalError(f"hook block missing {missing}")
    tools = hook.get("tools")
    # S-247: one rule with the compiler (built-in tools with a pinned
    # field, Read among them, or MCP tools, and `field` only beside one).
    problem = tools_problem(tools, hook.get("field"))
    if problem is not None or not isinstance(tools, list):
        raise ProposalError(f"{problem} (got {tools!r})")
    regex = hook.get("path_regex")
    if not isinstance(regex, str) or not regex.strip():
        raise ProposalError("hook.path_regex must be non-empty text")
    problem = _ere_problem(regex)
    if problem is not None:
        raise ProposalError(f"hook.path_regex is not a valid ERE regex: {problem}")
    if mode == "deny":
        deny = hook.get("deny_message")
        if not isinstance(deny, str) or not deny.strip() or "\n" in deny:
            raise ProposalError(
                "hook.deny_message must be non-empty and one line (the pinned "
                "deny is a ONE-line stderr message, 08 §8.1)"
            )
    else:
        warn = hook.get("warn_message")
        if not isinstance(warn, str) or not warn.strip() or len(warn) > WARN_MESSAGE_MAX:
            raise ProposalError(
                f"hook.warn_message must be non-empty text of at most "
                f"{WARN_MESSAGE_MAX} characters (newlines allowed; S-73)"
            )

    verdicts = MODE_VERDICTS[mode]
    examples = data.get("examples")
    if not isinstance(examples, dict) or set(examples) != set(verdicts):
        raise ProposalError(
            "a hook proposal carries replay examples: "
            f"examples: {{{verdicts[0]}: […], {verdicts[1]}: […]}} for a "
            f"mode: {mode} hook (M3-12)"
        )
    for verdict in verdicts:
        cases = examples[verdict]
        if (
            not isinstance(cases, list)
            or not _HOOK_EXAMPLES_MIN <= len(cases) <= _HOOK_EXAMPLES_MAX
        ):
            raise ProposalError(
                f"examples.{verdict} must list {_HOOK_EXAMPLES_MIN}–"
                f"{_HOOK_EXAMPLES_MAX} example inputs (08 §4 replay row)"
            )
        for i, case in enumerate(cases):
            if (
                not isinstance(case, dict)
                or not isinstance(case.get("tool_input"), dict)
                or not any(tool_covers(t, case.get("tool_name")) for t in tools)
            ):
                raise ProposalError(
                    f"examples.{verdict}[{i}] must be "
                    "{tool_name: <one of hook.tools>, tool_input: {…}} — an "
                    "example naming an unguarded tool_name is vacuous (the "
                    "guard allows unguarded tools by design)"
                )

    script = data.get("script")
    if script is not None and (
        not isinstance(script, str) or not script.startswith("#!")
    ):
        raise ProposalError(
            "script must be the full shebang'd guard text (CLI-stamped; "
            "leave it out and run `self-learn proposal validate`)"
        )


# --------------------------------------------------- decision trace (§3)


def _flatten_quote(text: str) -> str:
    """§3.4's COMPARISON normalization (never `normalize.normalize_body`,
    which HASHES and is line-based by design): collapse every run of
    whitespace, including newlines, to a single space, then strip. A quote
    copied out of a wrapped record body and re-wrapped by the model must
    still be found — a validator that refuses honest evidence is worse
    than none. Local to this module; not exported (§6-D4)."""
    return re.sub(r"\s+", " ", text).strip()


def _translate_glob_segment(seg: str) -> str:
    """One `/`-delimited, non-`**` segment → its regex piece. `*` → any run
    of non-separator chars, `?` → one non-separator char, `[...]` → a
    passed-through character class (only a leading `!` negates; a leading
    `^` is a literal member and is actively escaped to `\\^`, because
    Python's `re` negates on `^` unaided — §3.4a), an unbalanced `[` → an
    escaped literal, never an exception; everything else `re.escape`d.

    The class BODY is also sanitized before being passed through (code
    gate F1/F2, r3 delta): a literal backslash is escaped so a body
    ending in `\\` cannot leave the class unterminated (a *balanced*
    glob class whose body ends in `\\` — `[a\\]` — would otherwise emit
    an unterminated `re` class and `re.compile` would raise something
    that is not a :class:`ProposalError`, which is exactly the escape S6
    forbids), and `&`/`~`/`|` are escaped because `re` has announced
    those will gain set-operation meaning inside a class — both are
    plain literal members to `glob`/`fnmatch`, so leaving them unescaped
    is the false-refusal direction (F2) this section exists to avoid."""
    out: list[str] = []
    i, n = 0, len(seg)
    while i < n:
        c = seg[i]
        if c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            j = i + 1
            if j < n and seg[j] == "!":
                j += 1
            if j < n and seg[j] == "]":
                j += 1
            while j < n and seg[j] != "]":
                j += 1
            if j >= n:
                # Unbalanced `[` — an escaped literal, never an exception.
                out.append(re.escape("["))
                i += 1
                continue
            stuff = seg[i + 1 : j]
            stuff = stuff.replace("\\", "\\\\")
            stuff = re.sub(r"([&~|])", r"\\\1", stuff)
            if stuff.startswith("!"):
                stuff = "^" + stuff[1:]
            elif stuff.startswith("^") or stuff.startswith("["):
                stuff = "\\" + stuff
            out.append(f"[{stuff}]")
            i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    return "".join(out)


@lru_cache(maxsize=256)
def _compile_glob_pattern_cached(pattern: str) -> tuple[re.Pattern[str] | None, str | None]:
    """§3.4a's hand-rolled `**`-aware translator — `re` only, never
    `fnmatch`/`glob` (S3/S4/D10/D11; both stdlib alternatives that would
    get this right, `glob.translate`/`PurePath.full_match`, are Python
    3.13-only and this project's floor is 3.11). A `**` segment becomes
    `(?:[^/]+/)*` (zero or more levels) when non-final — which already
    supplies its own trailing separator, so none is emitted after it — and
    `.*` when final.

    Consecutive `**` segments are collapsed to one BEFORE translation, the
    way the oracle (`glob.translate`) does it. This is language-preserving
    — `(?:X)*(?:X)*` matches exactly what `(?:X)*` matches (Kleene-star
    idempotence) — but not backtracking-cost-preserving: left uncollapsed,
    `re` explores every way of splitting a span across N adjacent
    `(?:[^/]+/)*` groups before concluding a non-match, which is
    exponential in N. Measured (FW-57): 12 consecutive `**` segments
    against a 24-segment non-matching path took ~40s uncollapsed vs. ~2µs
    through `glob.translate`; collapsed here, the same call is
    microseconds. Scoped narrowly to the inter-segment case — the
    analogous intra-segment blowup (`*a*a*a…*` against a long non-matching
    string) is NOT touched, because `glob.translate` is equally slow on
    that pattern shape (measured, not assumed): it is not a divergence
    from the oracle, so it is not this function's bug to fix.

    Memoized, including the failure case (both returned, never raised —
    see `_compile_glob_pattern` below): the `re.Pattern` CONSTRUCTION runs
    on the eligibility hot path (S4) and is what this caches. It does
    NOT make `_glob_match` itself fast on repeat calls: `.match()` runs
    fresh every time regardless of the cache, so a pattern whose match is
    itself slow (the intra-segment blowup this docstring declines to fix,
    above) stays exactly as slow on every call — measured, three
    identical `_glob_match` calls against such a pattern: 0.516s / 0.495s
    / 0.491s, not the ~0s a reader could assume "memoized" promises.
    Before this fix, an `lru_cache`d function that raises was not
    memoized even on the COMPILE side of the raising path —
    `cache_info()` after N identical failing calls previously read
    `hits=0, misses=N, currsize=0`, so a broken pattern on one record was
    re-translated on every `list` for every record, every time. `re.error`
    is caught here (code gate F1, r3 delta) — not because
    `_translate_glob_segment`'s own sanitizing is known to still be
    incomplete, but because S6 must hold for ANY future defect in this
    translator, not just the one measured today: a malformed trace on
    somebody else's record must never traceback `self-learn list` with
    something other than ProposalError."""
    segments = pattern.split("/")
    collapsed: list[str] = []
    for seg in segments:
        if seg == "**" and collapsed and collapsed[-1] == "**":
            continue
        collapsed.append(seg)
    segments = collapsed
    n = len(segments)
    pieces: list[tuple[str, bool]] = []  # (regex, already_supplies_sep)
    for idx, seg in enumerate(segments):
        if seg == "**":
            if idx == n - 1:
                pieces.append((".*", False))
            else:
                pieces.append(("(?:[^/]+/)*", True))
        else:
            pieces.append((_translate_glob_segment(seg), False))
    parts: list[str] = []
    for idx, (piece, _supplies) in enumerate(pieces):
        if idx > 0 and not pieces[idx - 1][1]:
            parts.append("/")
        parts.append(piece)
    try:
        return re.compile(f"(?s:{''.join(parts)})\\Z"), None
    except re.error as exc:
        return None, str(exc)


def _compile_glob_pattern(pattern: str) -> re.Pattern[str]:
    """Thin raising wrapper over :func:`_compile_glob_pattern_cached` (see
    its docstring for the translation rules and the `**`-collapsing fix).
    Kept as a separate, un-memoized function so the `raise` — needed for
    the public `ProposalError`-only contract (S6) — never sits inside the
    `lru_cache`d call and defeats memoization on the failure path."""
    compiled, error = _compile_glob_pattern_cached(pattern)
    if error is not None:
        raise ProposalError(f"rules_paths pattern {pattern!r} is not translatable: {error}")
    # `_compile_glob_pattern_cached` always pairs a non-None `compiled`
    # with a None `error` — the type checker can't see that correlation
    # through the tuple return, so this is the narrowing, not a runtime
    # possibility.
    assert compiled is not None
    return compiled


def _glob_match(path: str, pattern: str) -> bool:
    """§3.4a: a PURE string relation — no filesystem, no `root_dir`, no cwd
    — measured equivalent to `glob.glob(pattern, root_dir=…,
    recursive=True, include_hidden=True)` over files (not directories)
    across 13 patterns, 0 mismatches (F1b). Deliberately does NOT inherit
    `glob`'s absolute-path `root_dir`-ignoring fail-open (§8-O6)."""
    return _compile_glob_pattern(pattern).match(path) is not None


# --------------------------------------------------------- U-glob §4/§5

#: U-glob §4.3/§6.1: the anchored-probe budget, per pattern (not per
#: call — a rule with N patterns costs up to `budget_s * N` worst case,
#: §4.3). Overridable so tests never wait on a real timeout.
GLOB_PROBE_BUDGET_ENV = "SELF_LEARN_GLOB_PROBE_BUDGET_S"
DEFAULT_GLOB_PROBE_BUDGET_S = 30.0


def _glob_probe_budget_s(home: Path | str | None = None) -> float:
    """M-5 (review 2026-09-01): resolves through the registry's
    `ledger.glob_probe_budget_s` entry (override > config.yaml
    `ledger.glob_probe_budget_s` > env `GLOB_PROBE_BUDGET_ENV` >
    `DEFAULT_GLOB_PROBE_BUDGET_S`) rather than a bare env read --
    reclassified operator-facing because `verbs.py`'s own refusal text
    already tells a human to raise this var. `home` defaults to
    :func:`resolve_home`, matching this module's other home-optional
    readers (mirrors `_glob_probe_budget_display`'s own rewire in
    `verbs.py`, which MUST agree with this function's answer -- the
    refusal text must never disagree with the probe that produced it,
    this function's own prior docstring's own invariant)."""
    value, _source = settings.resolve_setting(
        home if home is not None else resolve_home(), settings.by_name("ledger.glob_probe_budget_s")
    )
    return cast(float, value)


# Positive witnesses only, bounded for long-lived callers. Revalidate on
# every use: route/selfcheck may run again after a filesystem mutation.
_GLOB_WITNESSES: dict[Path, tuple[Path, Path]] = {}


def _glob_probe_parts(pattern: str) -> tuple[bool, list[str], str]:
    segs = [s for s in pattern.split("/") if s]
    floating = False
    while segs and segs[0] == "**":
        segs.pop(0)
        floating = True
    literal: list[str] = []
    while segs and segs[0] != "**" and not any(c in segs[0] for c in "*?["):
        literal.append(segs.pop(0))
    rem = "/".join(segs)

    return floating, literal, rem


def _glob_witness_cache_path(roots: tuple[Path, ...], pattern: str) -> Path:
    cache = cache_gc.cache_root().absolute()
    key = json.dumps(([str(r.absolute()) for r in roots], pattern))
    digest = names.path_fingerprint(key, length=64)
    return cache / cache_gc.GLOB_WITNESS_DIR / f"{digest}.json"


def _glob_witness_valid(
    roots: tuple[Path, ...], pattern: str, witness: tuple[Path, Path]
) -> bool:
    """Re-prove the same anchored hit, without enumerating directories.

    The base must be one the probe would visit; its hit uses the existing
    glob string matcher (§3.4a), measured against include_hidden iglob.
    Conservatively decline unusual dot segments and symlinks, including
    ancestors above a root. These cases still use the original probe.
    """
    base, hit = witness
    try:
        if not base.is_absolute() or not hit.is_absolute():
            return False
        if any(s in (".", "..") for s in pattern.split("/")):
            return False
        if ".." in hit.parts or ".." in base.parts:
            return False
        if not hit.exists() or any(p.is_symlink() for p in (hit, *hit.parents)):
            return False
        relative_hit = hit.relative_to(base).as_posix()
        floating, literal, rem = _glob_probe_parts(pattern)
        if rem:
            # iglob skips the initial empty-string expansion of '**'.
            if hit == base or not _glob_match(relative_hit, rem):
                return False
        elif hit != base:
            return False
        for root in roots:
            root = root.absolute()
            if ".." in root.parts or not base.is_relative_to(root):
                continue
            # A stat-able path may still be hidden from scandir/iglob:
            # execute-only directories allow lookup but forbid listing.
            if any(
                not os.access(directory, os.R_OK | os.X_OK)
                for directory in hit.parents
                if directory.is_relative_to(root)
            ):
                continue
            if base == root.joinpath(*literal):
                return True
            if not floating:
                continue
            parts = base.relative_to(root).parts
            if literal:
                if tuple(parts[-len(literal):]) != tuple(literal):
                    continue
                if not base.is_dir() and (rem or not base.is_file()):
                    continue
            elif not base.is_dir():
                continue
            return True
    except (OSError, ValueError, ProposalError):
        pass
    return False


def glob_reaches(
    roots: tuple[Path, ...], pattern: str, *, budget_s: float | None = None
) -> str:
    """Prove reachability using a revalidated witness or the anchored probe.

    Only matches are memoized, in process and in the disposable XDG cache.
    Explicit budgets retain the original probing behavior. Negative and
    undecided results are always fresh; cache failures never fail a call.
    """
    if budget_s is not None:
        return _probe_glob_reaches(roots, pattern, budget_s=budget_s)[0]
    budget_s = _glob_probe_budget_s()
    if budget_s <= 0:
        return _probe_glob_reaches(roots, pattern, budget_s=budget_s)[0]
    try:
        cache = _glob_witness_cache_path(roots, pattern)
    except Exception:  # noqa: BLE001 -- optional cache must not break the probe
        return _probe_glob_reaches(roots, pattern, budget_s=budget_s)[0]
    witness = _GLOB_WITNESSES.get(cache)
    if witness is None:
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            if (
                isinstance(data, dict)
                and isinstance(data.get("base"), str)
                and isinstance(data.get("path"), str)
            ):
                witness = (Path(data["base"]), Path(data["path"]))
        except (OSError, ValueError, RecursionError):
            pass
    if witness is not None and _glob_witness_valid(roots, pattern, witness):
        _remember_glob_witness(cache, witness)
        return "match"
    _GLOB_WITNESSES.pop(cache, None)
    verdict, witness = _probe_glob_reaches(roots, pattern, budget_s=budget_s)
    if witness is not None:
        try:
            witness = (witness[0].absolute(), witness[1].absolute())
        except (OSError, ValueError, RuntimeError):
            return verdict
    if (
        verdict == "match"
        and witness is not None
        and _glob_witness_valid(roots, pattern, witness)
    ):
        _remember_glob_witness(cache, witness)
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            fsops.atomic_write(
                cache,
                json.dumps({"base": str(witness[0]), "path": str(witness[1])}),
                mode=0o600,
                fsync=False,
            )
        except OSError:
            pass
    return verdict


def _remember_glob_witness(cache: Path, witness: tuple[Path, Path]) -> None:
    if len(_GLOB_WITNESSES) >= 4096:
        _GLOB_WITNESSES.pop(next(iter(_GLOB_WITNESSES)))
    _GLOB_WITNESSES[cache] = witness


def _first_hit(base: Path, rem: str) -> Path | None:
    """§4.3 step 4: `base.exists()` when `rem` is empty, else the first
    hit of `glob.iglob(rem, root_dir=base, recursive=True,
    include_hidden=True)` — `include_hidden=True` is mandatory (it is
    what `_glob_match` is measured equivalent to, §2.2). `OSError` reads
    as no hit, never raises."""
    if rem == "":
        return base if base.exists() else None
    try:
        hit = next(
            glob_mod.iglob(rem, root_dir=base, recursive=True, include_hidden=True),
            None,
        )
        return base / hit if hit is not None else None
    except OSError:
        return None


def _probe_glob_reaches(
    roots: tuple[Path, ...], pattern: str, *, budget_s: float | None = None
) -> tuple[str, tuple[Path, Path] | None]:
    """U-glob §4.3: the anchored probe. Proves a `rules_paths` pattern
    CAN match under at least one of `roots` WITHOUT ever pointing
    `glob.glob`/`glob.iglob` at a root directly (which does not
    terminate against a `$HOME`-scale tree — measured M1-M3). Returns
    a verdict plus its (base, hit) witness: ``"match"``, ``"none"``, or
    ``"budget"`` (the probe could not decide
    within `budget_s` seconds — a REFUSAL, never read as a pass, §7.2).

    `budget_s=None` reads `GLOB_PROBE_BUDGET_ENV`
    (`DEFAULT_GLOB_PROBE_BUDGET_S` on an absent/unparseable value)."""
    if budget_s is None:
        budget_s = _glob_probe_budget_s()
    deadline = time.monotonic() + budget_s

    floating, literal, rem = _glob_probe_parts(pattern)

    for root in roots:
        if time.monotonic() > deadline:
            return "budget", None
        base = root.joinpath(*literal) if literal else root
        if not floating:
            if base.exists() and (hit := _first_hit(base, rem)) is not None:
                return "match", (base, hit)
            continue
        # Floating: the zero-directory expansion first, then a
        # symlink-refusing DFS under this root (§4.3 step 5).
        if base.exists() and (hit := _first_hit(base, rem)) is not None:
            return "match", (base, hit)
        stack = [root]
        while stack:
            if time.monotonic() > deadline:
                return "budget", None
            current = stack.pop()
            try:
                entries = list(os.scandir(current))
            except OSError:
                continue
            for entry in entries:
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    is_symlink = entry.is_symlink()
                except OSError:
                    is_dir = False
                    is_symlink = True
                entry_path = Path(entry.path)
                # The literal tail is tested against EVERY entry, files
                # included, BEFORE the directory filter below: a
                # one-segment literal tail with nothing after it
                # (`**/.gitignore`, `**/notes.md`) is satisfied by a FILE
                # of that name at any depth. Until 2026-09-21 only
                # directory entries reached this test, so such a pattern
                # matched only at the root's own zero-directory expansion
                # and reported `none` for every real file below it — the
                # steward's first real run had a `.gitignore` rule route
                # refused for a pattern that matched three files under
                # $HOME. A directory is needed only when a glob
                # remains. A newly accepted file after several literal
                # segments must not depend on following a symlink.
                if literal and entry.name == literal[0] and not is_symlink:
                    cand = entry_path.joinpath(*literal[1:])
                    if len(literal) == 1 or cand.is_dir() or (
                        not rem and cand.is_file()
                        and not any(entry_path.joinpath(*literal[1:i]).is_symlink()
                                    for i in range(2, len(literal) + 1))
                    ):
                        if (hit := _first_hit(cand, rem)) is not None:
                            return "match", (cand, hit)
                if not is_dir:
                    continue
                if not literal:
                    if (hit := _first_hit(entry_path, rem)) is not None:
                        return "match", (entry_path, hit)
                stack.append(entry_path)
    return "none", None


def _class_extent(seg: str, i: int) -> int:
    """§5.2: the index one past a bracket class's closing ``]``,
    starting at ``seg[i] == "["`` — scanned EXACTLY as
    `_translate_glob_segment` does (skip a leading ``!``, skip a leading
    ``]``, then scan to the next ``]``). ``-1`` for an unbalanced class
    (degrades to a literal ``[``, never raises)."""
    n = len(seg)
    j = i + 1
    if j < n and seg[j] == "!":
        j += 1
    if j < n and seg[j] == "]":
        j += 1
    while j < n and seg[j] != "]":
        j += 1
    if j >= n:
        return -1
    return j + 1


def _next_token(seg: str, i: int) -> tuple[str, int]:
    """One token starting at ``seg[i]``: a bracket class (its full raw
    source text), or a single character (``?`` or a literal)."""
    c = seg[i]
    if c == "[":
        end = _class_extent(seg, i)
        if end == -1:
            return "[", i + 1
        return seg[i:end], end
    return c, i + 1


def _tokens_may_share(a_tok: str, b_tok: str) -> bool:
    """§5.2: `True` whenever either token is a bracket class or ``?``
    (the over-approximating step) — otherwise literal equality.

    A REAL class token is at least 2 chars (`_class_extent` only returns
    a balanced extent when it spans from `[` to a matching `]`, minimum
    `[x]` = 3, or `[]x]`-style leading-`]` member = 3+); the single-char
    `"["` `_next_token` returns for an UNBALANCED class (gate NIT-1) is
    the literal-`[` degradation §5.2 specifies — `len(...) > 1` is what
    tells the two apart, so an unbalanced `[` compares as the literal
    character it degrades to, not as "matches anything"."""
    if (len(a_tok) > 1 and a_tok.startswith("[")) or (
        len(b_tok) > 1 and b_tok.startswith("[")
    ):
        return True
    if a_tok == "?" or b_tok == "?":
        return True
    return a_tok == b_tok


@lru_cache(maxsize=4096)
def _segment_may_intersect(a: str, i: int, b: str, j: int) -> bool:
    """§5.2 segment level (no ``/``), positions `i`/`j` into `a`/`b`."""
    if i == len(a) and j == len(b):
        return True
    if i < len(a) and a[i] == "*":
        if _segment_may_intersect(a, i + 1, b, j):
            return True
        return j < len(b) and _segment_may_intersect(a, i, b, j + 1)
    if j < len(b) and b[j] == "*":
        if _segment_may_intersect(a, i, b, j + 1):
            return True
        return i < len(a) and _segment_may_intersect(a, i + 1, b, j)
    if i == len(a) or j == len(b):
        return False
    a_tok, a_next = _next_token(a, i)
    b_tok, b_next = _next_token(b, j)
    if not _tokens_may_share(a_tok, b_tok):
        return False
    return _segment_may_intersect(a, a_next, b, b_next)


@lru_cache(maxsize=4096)
def _path_may_intersect(
    a: tuple[str, ...], i: int, b: tuple[str, ...], j: int
) -> bool:
    """§5.2 path level, positions `i`/`j` into the `/`-split segment
    lists `a`/`b`."""
    if i == len(a) and j == len(b):
        return True
    if i < len(a) and a[i] == "**":
        if _path_may_intersect(a, i + 1, b, j):
            return True
        return j < len(b) and _path_may_intersect(a, i, b, j + 1)
    if j < len(b) and b[j] == "**":
        if _path_may_intersect(a, i, b, j + 1):
            return True
        return i < len(a) and _path_may_intersect(a, i + 1, b, j)
    if i == len(a) or j == len(b):
        return False
    return _segment_may_intersect(a[i], 0, b[j], 0) and _path_may_intersect(
        a, i + 1, b, j + 1
    )


def globs_may_intersect(a: str, b: str) -> bool:
    """U-glob §5.2: `True` iff some path could match BOTH `a` and `b` —
    a symbolic, filesystem-free over-approximation. `False` is a
    guarantee no path can match both; `True` means "may co-fire". Two
    over-approximating steps, both directional and deliberate (never the
    direction that hides a real collision): `?`/a bracket class is
    treated as matching anything, and a trailing ``**`` may consume zero
    segments (which the shipped matcher does not always agree with,
    §5.2)."""
    return _path_may_intersect(tuple(a.split("/")), 0, tuple(b.split("/")), 0)


def _check_evidence(
    evidence,
    path: str,
    *,
    required: bool,
    quote_source: str,
    record_text: str | None,
) -> None:
    """One `evidence` leaf (§3.1 Schema-1a): null/absent iff not required;
    otherwise a non-empty string whose flattened form is at least
    `_QUOTE_MIN_CHARS` long (measured on both required and optional
    fields — the floor is a shape rule, not a required-ness rule). `""` is
    never valid — only `None` encodes "absent" (§3.4). RECORD-sourced
    quotes are containment-checked against `record_text` when supplied;
    TARGET-sourced quotes are shape-only in this unit (§3.7 item 1)."""
    if evidence is None:
        if required:
            raise ProposalError(f"{path} is required here and is missing")
        return
    if not isinstance(evidence, str) or not evidence:
        raise ProposalError(f"{path} must be non-empty text or null, got {evidence!r}")
    flattened = _flatten_quote(evidence)
    if len(flattened) < _QUOTE_MIN_CHARS:
        raise ProposalError(
            f"{path} is shorter than the _QUOTE_MIN_CHARS ({_QUOTE_MIN_CHARS}) "
            f"floor once flattened: {evidence!r}"
        )
    if quote_source == "RECORD" and record_text is not None:
        if flattened not in _flatten_quote(record_text):
            raise ProposalError(
                f"{path} is not contained in the record it claims to quote: "
                f"{evidence!r}"
            )


def _mapping(value, path: str) -> dict:
    """Type-check-before-index (S6): every level of the trace is verified
    a mapping before anything is read out of it, so a malformed shape
    raises :class:`ProposalError` and never a bare `TypeError`/`KeyError`
    (A7) — `proposal_info` catches only `ProposalError` and `queue()`
    catches nothing at all."""
    if not isinstance(value, dict):
        raise ProposalError(f"{path} must be a mapping, got {value!r}")
    return value


def _check_fs_verdict(
    fs: dict, path: str, record_text: str | None
) -> None:
    """Shared by `t3a.fs` and `t4.fs`: verdict in the closed Set-V, evidence
    required unless the verdict is `INDETERMINATE` (D3)."""
    verdict = fs.get("verdict")
    if verdict not in TRACE_FS_VERDICTS:
        raise ProposalError(
            f"{path}.verdict must be one of {list(TRACE_FS_VERDICTS)}, "
            f"got {verdict!r}"
        )
    _check_evidence(
        fs.get("evidence"),
        f"{path}.evidence",
        required=(verdict != "INDETERMINATE"),
        quote_source="RECORD",
        record_text=record_text,
    )


def _validate_gates(
    data: dict, *, record_text: str | None = None, scope: str | None = None
) -> None:
    """u-schema-decision-trace §3: the decision trace — `gates`, `flags`,
    `recommendation` — validated together (D3: X3 couples the flag set to
    a gate answer, so splitting them invites a caller that runs one and
    not the others). Absent-is-valid was U-schema's shipped posture (S1);
    U-composer's S-26 flip (`TRACE_REQUIRED`, below) supersedes it: all
    three top-level keys are now REQUIRED — U-schema's own shape/enum
    rules still govern each key once present.

    Containment (§3.4) runs iff `record_text` is supplied — this function
    performs NO filesystem I/O itself (S4); callers decide whether/what to
    load. `scope` (u-table §3.2, §8-O3) closes the one presence window a
    scope-free validator cannot resolve — see the `t4` block below; when
    `scope` is None that window is left exactly as U-schema shipped it
    (the ACCEPTED §7.2 residual). Raises only :class:`ProposalError`, on
    every input including malformed ones (S6) — never mutates `data`
    (C3)."""

    # ---- S-26: the decision trace is MANDATORY (first statement — a
    # trace-less proposal never reaches the absent-is-valid rules below
    # at all) -------------------------------------------------------------
    if TRACE_REQUIRED:
        for key in ("gates", "flags", "recommendation"):
            if data.get(key) is None:
                raise ProposalError(
                    f"proposal is missing the required decision-trace key "
                    f"{key!r} — this proposal predates the decision trace "
                    "(S-26). The next worker run re-analyzes it; "
                    "`self-learn worker kick` starts one. To route it as "
                    "it stands, pass --dest. A trace is never hand-written."
                )

    # ---- flags (Set-F, §3.2) -------------------------------------------
    flags = data.get("flags")
    if flags is not None:
        if not isinstance(flags, list):
            raise ProposalError(f"flags must be a list, got {flags!r}")
        for flag in flags:
            if not isinstance(flag, str) or flag not in TRACE_FLAGS:
                raise ProposalError(
                    f"flag {flag!r} is outside the closed set {list(TRACE_FLAGS)}"
                )
        if len(set(flags)) != len(flags):
            raise ProposalError(f"flags must not contain duplicates: {flags!r}")

    # ---- recommendation (Set-R, §3.3) ----------------------------------
    recommendation = data.get("recommendation")
    if recommendation is not None and recommendation not in TRACE_RECOMMENDATIONS:
        raise ProposalError(
            f"recommendation must be one of {list(TRACE_RECOMMENDATIONS)}, "
            f"got {recommendation!r}"
        )

    # ---- gates (Schema-1, §3.1) -----------------------------------------
    gates = data.get("gates")
    if gates is None:
        return
    if not isinstance(gates, dict):
        raise ProposalError(f"gates must be a mapping, got {gates!r}")
    gate_keys = set(gates)
    # key=repr (S6): YAML mapping keys need not be strings — a `gates:`
    # block with 2+ unknown keys of mutually incomparable types (e.g.
    # `{1: x, zzz: y}`) makes bare `sorted()` raise `TypeError`, which is
    # neither `ProposalError` nor `LedgerOpsError` and escapes every
    # caller's `except ProposalError` (FW-63: `self-learn list` tracebacks
    # for every record, not just the malformed one). `repr()` is total on
    # any object and stable enough for a deterministic error message; the
    # sort order itself carries no semantic meaning here.
    unknown = sorted(gate_keys - set(TRACE_GATE_KEYS), key=repr)
    if unknown:
        raise ProposalError(
            f"gates has unknown key(s) {unknown} — allowed: {list(TRACE_GATE_KEYS)}"
        )
    # Paired with `unknown` above: currently safe (both operands are
    # `str`-only, drawn from `TRACE_GATE_KEYS`), but the pairing invites
    # the same bug if this ever sorts a set with a non-`str` operand —
    # same `key=repr` fix applied defensively.
    missing = sorted(set(TRACE_GATE_KEYS) - gate_keys, key=repr)
    if missing:
        raise ProposalError(
            f"gates is missing key(s) {missing} — required: {list(TRACE_GATE_KEYS)}"
        )

    # -- g0 ---------------------------------------------------------------
    g0 = _mapping(gates["g0"], "gates.g0")
    for leg in ("reject", "defer"):
        leg_path = f"gates.g0.{leg}"
        node = _mapping(g0.get(leg), leg_path)
        answer = node.get("answer")
        if answer not in ("yes", "no"):
            raise ProposalError(
                f"{leg_path}.answer must be 'yes' or 'no', got {answer!r}"
            )
        _check_evidence(
            node.get("evidence"),
            f"{leg_path}.evidence",
            required=(answer == "yes"),
            quote_source="RECORD",
            record_text=record_text,
        )
    canon_path = "gates.g0.canon"
    canon = _mapping(g0.get("canon"), canon_path)
    canon_answer = canon.get("answer")
    if canon_answer not in ("yes", "no"):
        raise ProposalError(
            f"{canon_path}.answer must be 'yes' or 'no', got {canon_answer!r}"
        )
    _check_evidence(
        canon.get("evidence"),
        f"{canon_path}.evidence",
        required=(canon_answer == "yes"),
        quote_source="TARGET",
        record_text=record_text,
    )
    canon_target = canon.get("target")
    if canon_answer == "yes" and (
        not isinstance(canon_target, str) or not canon_target
    ):
        raise ProposalError(
            f"{canon_path}.target must be non-empty text when answer is yes"
        )

    # -- t1 -----------------------------------------------------------
    t1 = _mapping(gates["t1"], "gates.t1")
    attempted = t1.get("attempted")
    if not isinstance(attempted, bool):
        raise ProposalError(
            f"gates.t1.attempted must be a bool, got {attempted!r}"
        )

    fs_shaped_path = "gates.t1.field_shaped"
    field_shaped = _mapping(t1.get("field_shaped"), fs_shaped_path)
    fs_answer = field_shaped.get("answer")
    if fs_answer not in ("yes", "no"):
        raise ProposalError(
            f"{fs_shaped_path}.answer must be 'yes' or 'no', got {fs_answer!r}"
        )
    _check_evidence(
        field_shaped.get("evidence"),
        f"{fs_shaped_path}.evidence",
        required=True,  # required BOTH ways (§3.1 Schema-1a)
        quote_source="RECORD",
        record_text=record_text,
    )

    sep_path = "gates.t1.separable"
    separable = _mapping(t1.get("separable"), sep_path)
    sep_answer = separable.get("answer")
    if sep_answer not in ("yes", "no", None):
        raise ProposalError(
            f"{sep_path}.answer must be 'yes', 'no' or null, got {sep_answer!r}"
        )
    _check_evidence(
        separable.get("evidence"),
        f"{sep_path}.evidence",
        required=False,
        quote_source="RECORD",
        record_text=record_text,
    )

    cb_path = "gates.t1.cost_bearing"
    cost_bearing = _mapping(t1.get("cost_bearing"), cb_path)
    cb_answer = cost_bearing.get("answer")
    if cb_answer not in ("yes", "no", None):
        raise ProposalError(
            f"{cb_path}.answer must be 'yes', 'no' or null, got {cb_answer!r}"
        )
    _check_evidence(
        cost_bearing.get("evidence"),
        f"{cb_path}.evidence",
        required=(cb_answer == "yes"),
        quote_source="RECORD",
        record_text=record_text,
    )

    # -- t2 -----------------------------------------------------------
    t2_path = "gates.t2"
    t2 = _mapping(gates["t2"], t2_path)
    t2_answer = t2.get("answer")
    if t2_answer not in ("yes", "no"):
        raise ProposalError(
            f"{t2_path}.answer must be 'yes' or 'no', got {t2_answer!r}"
        )
    _check_evidence(
        t2.get("evidence"),
        f"{t2_path}.evidence",
        required=True,  # required BOTH ways (§3.1 Schema-1a)
        quote_source="RECORD",
        record_text=record_text,
    )
    match_path_value = t2.get("match_path")
    if t2_answer == "yes":
        if not isinstance(match_path_value, str) or not match_path_value:
            raise ProposalError(
                f"{t2_path}.match_path must be non-empty text when answer is yes"
            )
        # X1: the t2 positive control — match_path's whole semantic
        # content is "a path the proposed globs actually match", so
        # requiring rules_paths is a shape requirement of the trace
        # (§3.1, X1), and the check must never pass vacuously (F2).
        rules_paths = data.get("rules_paths")
        if (
            not isinstance(rules_paths, list)
            or not rules_paths
            or any(not isinstance(p, str) or not p for p in rules_paths)
        ):
            raise ProposalError(
                f"{t2_path}.answer is 'yes' but rules_paths is missing/empty "
                "— match_path cannot be checked against zero globs (X1)"
            )
        if not any(_glob_match(match_path_value, p) for p in rules_paths):
            raise ProposalError(
                f"{t2_path}.match_path {match_path_value!r} matches none of "
                f"rules_paths {rules_paths!r} (X1)"
            )

    # -- t3 -----------------------------------------------------------
    t3_path = "gates.t3"
    t3 = _mapping(gates["t3"], t3_path)
    t3_answer = t3.get("answer")
    if t3_answer not in ("yes", "no"):
        raise ProposalError(
            f"{t3_path}.answer must be 'yes' or 'no', got {t3_answer!r}"
        )
    owner = t3.get("owner")
    if t3_answer == "yes":
        if not isinstance(owner, str) or not owner:
            raise ProposalError(
                f"{t3_path}.owner must be non-empty text when answer is yes"
            )
    elif owner is not None:
        raise ProposalError(f"{t3_path}.owner must be null when answer is no")
    scan_terms = t3.get("scan_terms")
    if t3_answer == "no":
        if (
            not isinstance(scan_terms, list)
            or not scan_terms
            or any(not isinstance(s, str) or not s for s in scan_terms)
        ):
            raise ProposalError(
                f"{t3_path}.scan_terms must be a non-empty list of "
                "non-empty text when answer is no"
            )
    elif scan_terms is not None:
        raise ProposalError(
            f"{t3_path}.scan_terms must be null when answer is yes"
        )
    roster_sha = t3.get("roster_sha")
    if roster_sha != ROSTER_UNAVAILABLE and not (
        isinstance(roster_sha, str) and SHA_ANCHOR_RE.match(roster_sha)
    ):
        raise ProposalError(
            f"{t3_path}.roster_sha must match sha256:<12hex> or be "
            f"{ROSTER_UNAVAILABLE!r}, got {roster_sha!r}"
        )
    if roster_sha == ROSTER_UNAVAILABLE:
        # X3 — roster honesty: a missing roster cannot support a "yes"
        # judgment, and the admission must be visible on the card.
        if t3_answer != "no":
            raise ProposalError(
                f"{t3_path}.roster_sha is {ROSTER_UNAVAILABLE!r} but answer "
                f"is {t3_answer!r} — a missing roster cannot support a "
                "'yes' judgment (X3)"
            )
        if not flags or "evidence-gap" not in flags:
            raise ProposalError(
                f"{t3_path}.roster_sha is {ROSTER_UNAVAILABLE!r} — flags "
                "must include 'evidence-gap' to admit the degraded roster "
                "(X3)"
            )

    # -- t3a ------------------------------------------------------------
    t3a_path = "gates.t3a"
    t3a_raw = gates["t3a"]
    if t3_answer == "yes":
        if t3a_raw is None:
            raise ProposalError(
                f"{t3a_path} must be non-null when gates.t3.answer is 'yes'"
            )
    elif t3a_raw is not None:
        raise ProposalError(
            f"{t3a_path} must be null when gates.t3.answer is 'no'"
        )
    if t3a_raw is not None:
        t3a = _mapping(t3a_raw, t3a_path)
        dbr_path = f"{t3a_path}.depth_behind_rule"
        dbr = _mapping(t3a.get("depth_behind_rule"), dbr_path)
        dbr_answer = dbr.get("answer")
        if dbr_answer not in ("yes", "no"):
            raise ProposalError(
                f"{dbr_path}.answer must be 'yes' or 'no', got {dbr_answer!r}"
            )
        _check_evidence(
            dbr.get("evidence"),
            f"{dbr_path}.evidence",
            required=(dbr_answer == "yes"),
            quote_source="TARGET",
            record_text=record_text,
        )
        dbr_target = dbr.get("target")
        if dbr_answer == "yes" and (
            not isinstance(dbr_target, str) or not dbr_target
        ):
            raise ProposalError(
                f"{dbr_path}.target must be non-empty text when answer is yes"
            )
        _check_fs_verdict(
            _mapping(t3a.get("fs"), f"{t3a_path}.fs"),
            f"{t3a_path}.fs",
            record_text,
        )

    # -- tn (validated before t4: t4's presence rule reads tn.answer) ---
    tn_path = "gates.tn"
    tn = _mapping(gates["tn"], tn_path)
    tn_answer = tn.get("answer")
    if tn_answer not in ("yes", "no", "indeterminate"):
        raise ProposalError(
            f"{tn_path}.answer must be 'yes', 'no' or 'indeterminate', "
            f"got {tn_answer!r}"
        )
    terms = tn.get("terms")
    if not isinstance(terms, list) or any(
        not isinstance(t, str) or not t for t in terms
    ):
        raise ProposalError(
            f"{tn_path}.terms must be a list of non-empty text (may be empty)"
        )
    members = tn.get("members")
    if not isinstance(members, list) or any(
        not isinstance(m, str) or not RECORD_ID_RE.match(m) for m in members
    ):
        raise ProposalError(
            f"{tn_path}.members must be a list of record ids matching "
            f"{RECORD_ID_RE.pattern}"
        )
    n_members = len(members)
    if tn_answer == "yes" and n_members < 2:
        raise ProposalError(
            f"{tn_path}.members must have ≥2 entries when answer is "
            f"'yes', got {n_members}"
        )
    if tn_answer == "no" and n_members > 1:
        raise ProposalError(
            f"{tn_path}.members must have ≤1 entry when answer is "
            f"'no', got {n_members}"
        )
    proposed_name = tn.get("proposed_name")
    if tn_answer == "yes":
        if not isinstance(proposed_name, str) or not proposed_name:
            raise ProposalError(
                f"{tn_path}.proposed_name is required when answer is yes"
            )
        try:
            validate_skill_name(proposed_name)
        except SkillScaffoldError as exc:
            raise ProposalError(
                f"{tn_path}.proposed_name {proposed_name!r}: {exc}"
            ) from exc
    elif proposed_name is not None:
        raise ProposalError(
            f"{tn_path}.proposed_name must be null unless answer is 'yes'"
        )

    # -- t4 -----------------------------------------------------------
    t4_path = "gates.t4"
    t4_raw = gates["t4"]
    tn_is_yes = tn_answer == "yes"
    if t2_answer == "yes" or tn_is_yes:
        if t4_raw is not None:
            raise ProposalError(
                f"{t4_path} must be null when t2.answer is 'yes' or "
                "tn.answer is 'yes'"
            )
    elif t2_answer == "no" and t3_answer == "no" and not tn_is_yes:
        if t4_raw is None:
            raise ProposalError(
                f"{t4_path} must be non-null when t2 and t3 both answered "
                "'no' and tn did not answer 'yes'"
            )
    elif scope is not None:
        # u-table §3.2 — the window t3.answer == "yes" AND t2.answer ==
        # "no" AND tn.answer != "yes" is the one case a scope-free
        # validator cannot resolve (§6-D5's own residual): whether `t4`
        # is read at all depends on whether the t3 route is taken, which
        # needs `scope`. With `scope` in hand the window closes BOTH ways
        # — additions only, never a relaxation (§3.2, BD3).
        from .gates import t3_route_taken

        if t3_route_taken(gates, scope):
            if t4_raw is not None:
                raise ProposalError(
                    f"{t4_path} must be null when the t3 route is taken "
                    f"(scope {scope!r} matches gates.t3.owner)"
                )
        elif t4_raw is None:
            raise ProposalError(
                f"{t4_path} must be non-null when the t3 route is not "
                f"taken (scope {scope!r} does not match gates.t3.owner)"
            )
    # else: scope is None and t3.answer == "yes" (t2 == "no", tn != "yes")
    # — scope-free residual (§6-D5, §7.2 ACCEPTED / S-27): t4 is free
    # either way; the scope this validator does not have decides which
    # table row actually applies.
    if t4_raw is not None:
        t4 = _mapping(t4_raw, t4_path)
        dbr_path = f"{t4_path}.depth_behind_rule"
        dbr = _mapping(t4.get("depth_behind_rule"), dbr_path)
        dbr_answer = dbr.get("answer")
        if dbr_answer not in ("yes", "no"):
            raise ProposalError(
                f"{dbr_path}.answer must be 'yes' or 'no', got {dbr_answer!r}"
            )
        _check_evidence(
            dbr.get("evidence"),
            f"{dbr_path}.evidence",
            required=(dbr_answer == "yes"),
            quote_source="TARGET",
            record_text=record_text,
        )
        dbr_target = dbr.get("target")
        if dbr_answer == "yes" and (
            not isinstance(dbr_target, str) or not dbr_target
        ):
            raise ProposalError(
                f"{dbr_path}.target must be non-empty text when answer is yes"
            )

        cm_path = f"{t4_path}.conduct_mode"
        cm = _mapping(t4.get("conduct_mode"), cm_path)
        cm_answer = cm.get("answer")
        if cm_answer not in ("yes", "no"):
            raise ProposalError(
                f"{cm_path}.answer must be 'yes' or 'no', got {cm_answer!r}"
            )
        _check_evidence(
            cm.get("evidence"),
            f"{cm_path}.evidence",
            required=(cm_answer == "yes"),
            quote_source="RECORD",
            record_text=record_text,
        )
        _check_fs_verdict(
            _mapping(t4.get("fs"), f"{t4_path}.fs"),
            f"{t4_path}.fs",
            record_text,
        )

    # -- e1 -----------------------------------------------------------
    e1_path = "gates.e1"
    e1 = _mapping(gates["e1"], e1_path)
    sightings = e1.get("sightings")
    if (
        not isinstance(sightings, int)
        or isinstance(sightings, bool)
        or sightings < 1
    ):
        raise ProposalError(
            f"{e1_path}.sightings must be an int ≥ 1, got {sightings!r}"
        )
    post_demand = e1.get("post_demand_recurrence")
    if not isinstance(post_demand, bool):
        raise ProposalError(
            f"{e1_path}.post_demand_recurrence must be a bool, got {post_demand!r}"
        )

    # -- outcome --------------------------------------------------------
    outcome = gates.get("outcome")
    if outcome not in TRACE_OUTCOMES:
        raise ProposalError(
            f"gates.outcome must be one of {list(TRACE_OUTCOMES)}, got {outcome!r}"
        )


#: u-table Render-1 (§3.3): each of Table-1's six ROUTING renderings maps
#: to exactly one schema destination (PATHED and ALWAYS share `claude-md`
#: — they are discriminated by load semantics, not by destination, BD7).
#: Never covers REJECT/DEFER/GRADUATE — those are not routings (R-FALL).
_RENDER_DESTINATIONS = {
    "HOOK": "hook",
    "ALWAYS": "claude-md",
    "PATHED": "claude-md",
    "SKILL": "skill-md",
    "DEMAND": "reference",
    "NEW_SKILL": "new-skill",
}

#: u-table §3.3: outcome -> the R-FALL `recommendation` it renders. S-67:
#: the GRADUATE key is the unchanged machine token; the value it renders
#: is the human verb, `retire`.
_FALLBACK_RECOMMENDATIONS = {
    "REJECT": "reject",
    "DEFER": "defer",
    "GRADUATE": "retire",
}


def _routable(rendered: str, scope) -> bool:
    """u-table §3.4 — whether `rendered`'s Render-1 destination has a
    resolvable target at `scope`. Normative for all six route rows (M16
    mutates this to return True unconditionally). Only two cells are
    False: DEMAND at `user` (r2 §1.6's transition rule, made permanent by
    S-23 (2)) and PATHED at `skill:*` (`_resolve_rules_target`'s P-A13
    gap, unnamed in r2). Every other cell — including both `skill-md`
    cells, which Table-1 can never reach at a refusing scope (A6) — is
    True.

    `scope` is typed loosely on the same grounds as `gates.t3_route_taken`
    (C2): a non-string scope must degrade, never crash `.startswith`."""
    if rendered == "DEMAND":
        return scope != "user"
    if rendered == "PATHED":
        return not (isinstance(scope, str) and scope.startswith("skill:"))
    return True


def _validate_derivation(data: dict, *, scope: str | None = None) -> None:
    """u-table §3.3/§3.4 (Render-1): recompute Table-1 over
    ``data["gates"]`` and refuse (C1) a stated ``gates.outcome`` that does
    not follow from its own answers; then check the proposal's rendered
    fields against Render-1's map (D1-D10, R-SCOPE, R-FALL).

    Two independent early returns, deliberately not merged (§5 M12): a
    no-op when ``gates`` is absent (nothing to derive) and a no-op when
    ``scope`` is not supplied — the derivation runs iff `scope` IS
    supplied (§3.5); a scope-free caller gets no derivation at all, never
    a partial one (BD4)."""
    gates = data.get("gates")
    if gates is None:
        return
    if scope is None:
        return

    from . import gates as gates_mod

    stated_outcome = gates.get("outcome")
    derived_outcome = gates_mod.expected_outcome(gates, scope)

    # R-ALWAYS-EV (u-always spec §4.2): an ALWAYS outcome — stated or
    # derived — over a barren t4 (no promoting signal anywhere in its own
    # trace) is refused, naming the missing evidence and the cheaper
    # alternatives. Both disjuncts are load-bearing (§1.1 item 2):
    # `stated_outcome` makes the rule reachable today, intercepting the
    # case Table-1's own mismatch check already catches; `derived_outcome`
    # keeps the rule independent of Table-1 — reachable even if L5, L6,
    # or `_PROMOTING_FS_VERDICTS` is ever loosened so a barren trace
    # starts deriving ALWAYS on its own (T5).
    if stated_outcome == "ALWAYS" or derived_outcome == "ALWAYS":
        t4 = gates.get("t4")
        if isinstance(t4, dict):
            fs = t4.get("fs") or {}
            cm = t4.get("conduct_mode") or {}
            cm_answer = cm.get("answer")
            e1 = gates.get("e1") or {}
            # `promoting_e1` MUST come from `e1_promote` itself (§4.1) —
            # never a second inline copy of its >= 2 threshold.
            barren = (
                fs.get("verdict") == "INDETERMINATE"
                and cm_answer != "yes"
                and not gates_mod.e1_promote(gates)
            )
            if barren:
                raise ProposalError(
                    "gates.outcome ALWAYS has no promoting evidence in its own trace: "
                    "gates.t4.fs.verdict is 'INDETERMINATE' (needs 'SILENT' or 'COSTLY'), "
                    f"gates.t4.conduct_mode.answer is {cm_answer!r} (needs 'yes'), and gates.e1 shows "
                    f"no recurrence (sightings={e1.get('sightings')!r}, "
                    f"post_demand_recurrence={e1.get('post_demand_recurrence')!r}; needs "
                    "sightings >= 2 AND post_demand_recurrence true). Any ONE of those three "
                    f"promotes. Table-1 derives {derived_outcome!r} for scope {scope!r}. The always-on "
                    "shelf is not the fallback for a missing cheap one — route PATHED "
                    "(variant: rules with rules_paths) if the lesson has a path trigger, "
                    "SKILL if an owning skill holds it, or defer with flag 'no-cheap-surface' "
                    "if neither has a surface at this scope."
                )

    if stated_outcome != derived_outcome:
        raise ProposalError(
            f"gates.outcome is {stated_outcome!r} but Table-1 derives "
            f"{derived_outcome!r} for scope {scope!r} — the stated "
            "outcome does not follow from the trace's own answers"
        )

    # R-HOOK's `alternates` requirement and R-FALL's rendered destination
    # both need the load class even when a g0 leg or H already decided
    # the outcome (§3.1 note 1) — computed unconditionally, once.
    load_class = gates_mod.load_class(gates, scope)

    recommendation = data.get("recommendation") or "route"  # D10
    flags = data.get("flags") or []
    destination = data.get("destination")

    if derived_outcome in _FALLBACK_RECOMMENDATIONS:
        # R-FALL — never touched by R-SCOPE (D7a); the destination is the
        # LOAD CLASS's, never the outcome's own (there isn't one — REJECT/
        # DEFER/GRADUATE are not routings).
        expected_recommendation = _FALLBACK_RECOMMENDATIONS[derived_outcome]
        if recommendation != expected_recommendation:
            raise ProposalError(
                f"recommendation must be {expected_recommendation!r} for "
                f"outcome {derived_outcome!r}, got {recommendation!r}"
            )
        expected_dest = _RENDER_DESTINATIONS[load_class]
        if destination != expected_dest:
            raise ProposalError(
                f"destination must be {expected_dest!r} (the load "
                f"class's destination, {load_class!r}) for outcome "
                f"{derived_outcome!r}, got {destination!r}"
            )
        if derived_outcome == "GRADUATE" and data.get("already_canon") is not True:
            raise ProposalError(
                "a GRADUATE proposal must carry already_canon: true"
            )
        return

    # The six route rows — R-HOOK, R-ALWAYS, R-PATHED, R-SKILL, R-DEMAND,
    # R-NEW. `rendered` is the outcome itself (it IS a load-class value
    # whenever no g0 leg and no H fired, and HOOK is handled by its own
    # branch below).
    rendered = derived_outcome
    if _routable(rendered, scope):
        if recommendation != "route":
            raise ProposalError(
                f"recommendation must be 'route' for outcome {rendered!r} "
                f"at scope {scope!r} (a routable surface exists), got "
                f"{recommendation!r}"
            )
    else:
        # R-SCOPE — the honest-degradation row. The destination stays the
        # outcome's honest target regardless (checked below, unmodified)
        # — R-SCOPE only ever touches recommendation/flags.
        if recommendation != "defer":
            raise ProposalError(
                f"outcome {rendered!r} has no routable surface at scope "
                f"{scope!r} — recommendation must be 'defer', got "
                f"{recommendation!r}"
            )
        if "no-cheap-surface" not in flags:
            raise ProposalError(
                f"outcome {rendered!r} has no routable surface at scope "
                f"{scope!r} — flags must include 'no-cheap-surface'"
            )

    if rendered == "HOOK":
        if destination != "hook":
            raise ProposalError(
                f"destination must be 'hook' for outcome HOOK, got "
                f"{destination!r}"
            )
        alternates = data.get("alternates") or []
        expected_alt = _RENDER_DESTINATIONS[load_class]
        if expected_alt not in alternates:
            raise ProposalError(
                f"a HOOK proposal's alternates must contain {expected_alt!r} "
                f"(the load class {load_class!r}'s destination), got "
                f"{alternates!r}"
            )
    elif rendered == "ALWAYS":
        if destination != "claude-md":
            raise ProposalError(
                f"destination must be 'claude-md' for outcome ALWAYS, got "
                f"{destination!r}"
            )
        # R-ALWAYS-FLAG (u-always spec §4.4): ALWAYS is routable at every
        # scope (`_routable`), so R-SCOPE can never legitimately attach
        # `no-cheap-surface` to an ALWAYS proposal — mechanizes the
        # doctrine's "never a silent upgrade to ALWAYS" sentence (§3).
        # Coverage is ALWAYS-only by deliberate scoping (§4.4) — a HOOK
        # proposal carrying the flag stays accepted, an accepted residual.
        if "no-cheap-surface" in flags:
            raise ProposalError(
                "gates.outcome ALWAYS must not carry the 'no-cheap-surface' flag. ALWAYS "
                "is routable at every scope, so the flag can only mean the always-on "
                "shelf was chosen because a cheaper one was missing — and Table-1 derives "
                "'ALWAYS' here on the trace's own answers. routing-doctrine §3: the two "
                "no-surface corners (DEMAND at user scope, PATHED at skill scope) render "
                "recommendation: defer with this flag; they never render ALWAYS. Drop the "
                "flag if the ALWAYS evidence is real, or defer on the honest destination."
            )
        if data.get("variant") == "rules" and data.get("rules_paths"):
            raise ProposalError(
                "ALWAYS outcome must not carry variant: rules with "
                "non-empty rules_paths — that shape renders PATHED"
            )
    elif rendered == "PATHED":
        if destination != "claude-md":
            raise ProposalError(
                f"destination must be 'claude-md' for outcome PATHED, got "
                f"{destination!r}"
            )
        if data.get("variant") != "rules" or not data.get("rules_paths"):
            raise ProposalError(
                "PATHED outcome requires variant: rules with non-empty "
                "rules_paths"
            )
    elif rendered == "SKILL":
        if destination != "skill-md":
            raise ProposalError(
                f"destination must be 'skill-md' for outcome SKILL, got "
                f"{destination!r}"
            )
    elif rendered == "DEMAND":
        if destination != "reference":
            raise ProposalError(
                f"destination must be 'reference' for outcome DEMAND, got "
                f"{destination!r}"
            )
    else:  # rendered == "NEW_SKILL"
        if destination != "new-skill":
            raise ProposalError(
                f"destination must be 'new-skill' for outcome NEW_SKILL, "
                f"got {destination!r}"
            )
        proposed_name = gates["tn"]["proposed_name"]
        new_skill = data.get("new_skill")
        if new_skill != proposed_name:
            raise ProposalError(
                "new_skill must equal gates.tn.proposed_name "
                f"({proposed_name!r}), got {new_skill!r}"
            )


#: U-ancestry SCAN6/CARD4 — the HW-1 target shape the doctrine amendment
#: teaches: `<absolute path>:<line>`. A `g0.canon.target` in any other
#: shape (a managed-section citation, `"SKILL.md rule X"`, ...) is simply
#: not matched here and neither refusal below can fire on it.
_CANON_TARGET_RE = re.compile(r"^(?P<path>/.+):(?P<line>\d+)$")
#: The same, spelled as Windows spells a path. Only Windows judges one: a
#: ledger is shared, and what Linux answers for a stored proposal must not
#: change because Windows learned to read it.
_WINDOWS_CANON_TARGET_RE = re.compile(r"^(?P<path>(?:[A-Za-z]:[\\/]|[\\/]{2}).+):(?P<line>\d+)$")
#: Whether this machine's own paths are Windows paths.
WINDOWS = os.name == "nt"


def _canon_lines(path: str) -> list[str] | None:
    """The lines of the file a proposal cites, or ``None`` when it cannot
    be read or may not be opened. The path comes from a model or from
    another machine's ledger, so on Windows only a file on this machine's
    own disks is opened: opening a network path sends the sign-in to the
    server (docs/windows.md, Premises)."""
    if WINDOWS:
        import ntpath

        from . import premises

        path = ntpath.normpath(premises._windows_strip_long(path))  # noqa: SLF001
        if (premises.windows_drive_path_problem(path) is not None
                or premises._windows_local_problem(path) is not None):  # noqa: SLF001
            return None
    try:
        return Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None


def _validate_canon_target(data: dict, *, home: Path | None) -> None:
    """U-ancestry SCAN6 (HW-1) / CARD4: two refusals over
    `gates.g0.canon.target`, both scoped to the case where
    `gates.g0.canon.answer` is "yes" and the target is shaped
    `<absolute path>:<line>` (:data:`_CANON_TARGET_RE`) — the format the
    doctrine amendment teaches for an ancestor or hand-written hit; a
    managed-section citation in any other free-form shape is untouched by
    either check.

    **CARD4 — unconditional, no filesystem access.** A target resolving
    inside a `references/` directory (project OR skill scope: both are
    literally named `references`) is refused outright, purely lexically
    (a path component check, never a read): `selfcheck._loaded_surface`
    never returns a references/ file, and the compiled pointer block
    says so verbatim ("Captured lessons that are NOT loaded into this
    context"). A references hit is a shelf-evidence signal (§7), never
    `g0.canon` evidence — note this function never names the card
    section's key: per card-sections.yaml's own contract, nothing
    downstream of the registry may hardcode a section name, and this
    validator is downstream too.

    **SCAN6 (HW-1) — opt-in via `home`**, the same idiom as
    `record_text`/`scope` above (S4: this module performs no filesystem
    I/O unless a caller hands it something to read, and `home` is that
    hand-off here). When supplied, the cited target file is read to
    locate the managed region — the SAME `BEGIN_MARKER`/`END_MARKER` pair
    `worker.canon_blocks` retains, matched case-sensitively — and when
    the cited line falls OUTSIDE it (or the markers are altogether
    absent — every line is then hand-written), the proposal must carry
    BOTH a non-empty `card` section (any shelf-evidence entry — the SET
    of section keys is card-sections.yaml's business, never this
    module's) AND the `canon-hand-written` flag; either alone is refused
    (a mention is not a rule, and the conjunction is the point). An
    unreadable/nonexistent target — the live case for most fixtures that
    never opt into `home` — cannot be classified and is silently
    skipped: this leg only ever ADDS a refusal, never removes one a
    caller already gets from `_check_evidence`'s shape rules."""
    gates = data.get("gates")
    if not isinstance(gates, dict):
        return
    g0 = gates.get("g0")
    if not isinstance(g0, dict):
        return
    canon = g0.get("canon")
    if not isinstance(canon, dict) or canon.get("answer") != "yes":
        return
    target = canon.get("target")
    if not isinstance(target, str) or not target:
        return
    windows = _WINDOWS_CANON_TARGET_RE.match(target) if WINDOWS else None
    match = windows or _CANON_TARGET_RE.match(target)
    if match is None:
        return
    if windows:
        # Windows ignores case, and a dot or space at the end of a name.
        shelf = any(part.rstrip(". ").casefold() == "references"
                    for part in PureWindowsPath(match.group("path")).parts)
    else:
        shelf = "references" in PurePosixPath(match.group("path")).parts

    if shelf:
        raise ProposalError(
            f"gates.g0.canon.target {target!r} resolves inside a "
            "references/ directory — a references file is captured, NOT "
            "loaded (CARD4); write the shelf-evidence card section "
            "instead of a g0.canon 'yes'"
        )

    if home is None:
        return
    lines = _canon_lines(match.group("path"))
    if lines is None:
        return

    line_no = int(match.group("line"))
    begin = next((i for i, ln in enumerate(lines) if BEGIN_MARKER in ln), None)
    end = next((i for i, ln in enumerate(lines) if END_MARKER in ln), None)
    inside_managed = (
        begin is not None
        and end is not None
        and end >= begin
        and (begin + 1) <= line_no <= (end + 1)
    )
    if inside_managed:
        return

    flags = data.get("flags")
    card = data.get("card")
    has_flag = isinstance(flags, list) and "canon-hand-written" in flags
    has_card = isinstance(card, dict) and any(
        isinstance(v, str) and v.strip() for v in card.values()
    )
    if not (has_flag and has_card):
        raise ProposalError(
            f"gates.g0.canon.target {target!r} names a region outside a "
            "managed section (HW-1) — the proposal must carry BOTH a "
            "shelf-evidence card section and the 'canon-hand-written' "
            "flag; a hand-written mention is not a rule"
        )


def validate_proposal(
    data: dict,
    *,
    record_text: str | None = None,
    scope: str | None = None,
    home: Path | None = None,
) -> None:
    """02 §1 single-record proposal schema (incl. the M3 hook-destination
    extension), plus the optional u-schema-decision-trace (§3): `gates`,
    `flags`, `recommendation`. ``record_text`` is keyword-only with a
    ``None`` default (S2 — every existing positional call site,
    ``validate_proposal(data)``, keeps working verbatim) and is used ONLY
    to containment-check RECORD-sourced trace quotes (§3.4); when omitted,
    trace shape/enums/required-ness still validate but containment does
    not run (§3.5). ``scope`` is keyword-only with a ``None`` default too
    (u-table §3.5/E2): when supplied, `gates.outcome` and the proposal's
    rendered fields are recomputed against Table-1/Render-1 and refused
    on mismatch (`_validate_derivation`); when omitted, no derivation
    runs at all — never a partial one (BD4). ``home`` is keyword-only
    with a ``None`` default too (U-ancestry SCAN6/HW-1): when supplied,
    :func:`_validate_canon_target` reads the cited `g0.canon.target` file
    to enforce HW-1's card+flag requirement; when omitted, only CARD4's
    lexical references/ refusal runs (no filesystem I/O at all — S4).
    Raises :class:`ProposalError`."""
    if not isinstance(data, dict):
        raise ProposalError("proposal is not a mapping")
    _normalize_legacy_recommendation(data)
    dest = data.get("destination")
    if dest not in PROPOSAL_DESTINATIONS:
        raise ProposalError(
            f"destination must be one of {list(PROPOSAL_DESTINATIONS)}, got {dest!r}"
        )
    if os.name == "nt" and dest == "hook":  # its pattern check runs Unix grep
        from ._windows_integration import refuse_hook_proposal

        refuse_hook_proposal()
    _validate_hook_extension(data)
    for key in ("rationale", "model"):
        value = data.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ProposalError(f"proposal needs non-empty {key}")
    if data.get("analyzed_at") is None:
        raise ProposalError("proposal needs analyzed_at")
    alternates = data.get("alternates")
    if alternates is not None:
        if not isinstance(alternates, list) or any(
            a not in PROPOSAL_DESTINATIONS for a in alternates
        ):
            raise ProposalError(
                f"alternates must be a list from {list(PROPOSAL_DESTINATIONS)}"
            )
    canon = data.get("already_canon")
    if canon is not None and not isinstance(canon, bool):
        raise ProposalError(f"already_canon must be a bool, got {canon!r}")
    reason = data.get("already_canon_reason")
    if reason is not None and not isinstance(reason, str):
        raise ProposalError("already_canon_reason must be text")
    sha = data.get("record_sha")
    if sha is not None and not (isinstance(sha, str) and SHA_ANCHOR_RE.match(sha)):
        raise ProposalError(f"record_sha must match sha256:<12 hex>, got {sha!r}")
    contradicts = data.get("contradicts")
    if contradicts is not None:
        # 11 §2.4/§8: structured field, never parsed out of rationale prose
        # (the already_canon precedent). Targets: record ids or canon
        # anchors; the human applies them via `link contradicts`.
        if (
            not isinstance(contradicts, list)
            or not contradicts
            or any(not isinstance(t, str) or not t.strip() for t in contradicts)
        ):
            raise ProposalError(
                "contradicts must be a non-empty list of record ids / "
                "canon anchors (11 §2.4)"
            )
    _validate_rules_fields(data)
    _validate_lint(data)
    _validate_card(data)
    _validate_gates(data, record_text=record_text, scope=scope)
    _validate_derivation(data, scope=scope)
    _validate_canon_target(data, home=home)


def _validate_rules_fields(data: dict) -> None:
    """A2 §4.3: the ``variant``/``rules_topic``/``rules_paths`` proposal
    fields — optional, validated only when present (P-A6: a
    variant-absent proposal validates unchanged). ``variant`` is
    meaningful only on a ``claude-md`` destination (R-2: rules/local are
    a SCOPE PARAMETERIZATION of claude-md, never a fifth destination)."""
    variant = data.get("variant")
    if variant is None:
        return
    if variant not in ("rules", "local"):
        raise ProposalError(
            f"variant must be 'rules' or 'local', got {variant!r}"
        )
    if data.get("destination") != "claude-md":
        raise ProposalError(
            "variant only applies to a claude-md destination (R-2: rules "
            "is a scope parameterization of claude-md, not a new "
            "destination)"
        )
    rules_topic = data.get("rules_topic")
    rules_paths = data.get("rules_paths")
    if variant == "rules":
        if not isinstance(rules_topic, str) or not rules_topic:
            raise ProposalError(
                "variant: rules needs a non-empty rules_topic (kebab slug)"
            )
        try:
            validate_skill_name(rules_topic)
        except SkillScaffoldError as exc:
            # Y-9 (A2 §4.1/§4.3): "rules topic", never "new-skill name" —
            # the same wording discipline as _parse_dest's rules branch.
            raise ProposalError(
                f"rules topic {rules_topic!r} must be kebab-case "
                "([a-z0-9-], starting alphanumeric) — it names the "
                "rules file"
            ) from exc
    else:  # variant == "local"
        if rules_topic is not None or rules_paths is not None:
            raise ProposalError(
                "variant: local takes no rules_topic and no rules_paths "
                "— a personal project file has no topic and no globs"
            )
    if rules_paths is not None:
        # Deep glob validation (zero-match, per pattern) is route-time
        # only (§5) — the target tree is not known at `proposal
        # validate`; this checks shape only.
        if not isinstance(rules_paths, list) or not rules_paths or any(
            not isinstance(p, str) or not p for p in rules_paths
        ):
            raise ProposalError(
                "rules_paths must be a non-empty list of non-empty glob "
                "strings"
            )


def validate_merge_proposal(data: dict) -> None:
    """02 §1 merge-proposal schema. Raises :class:`ProposalError`."""
    if not isinstance(data, dict):
        raise ProposalError("merge proposal is not a mapping")
    cid = data.get("cluster_id")
    if not (isinstance(cid, str) and MERGE_ID_RE.match(cid)):
        raise ProposalError(f"cluster_id must match merge-<8 hex>, got {cid!r}")
    records = data.get("records")
    if (
        not isinstance(records, list)
        or len(records) < 2
        or any(not (isinstance(r, str) and RECORD_ID_RE.match(r)) for r in records)
    ):
        raise ProposalError("records must list ≥2 record ids")
    survivor = data.get("suggested_survivor")
    if survivor not in records:
        raise ProposalError(f"suggested_survivor {survivor!r} not in records")
    for key in ("rationale", "model"):
        value = data.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ProposalError(f"merge proposal needs non-empty {key}")
    if data.get("analyzed_at") is None:
        raise ProposalError("merge proposal needs analyzed_at")
    shas = data.get("record_shas")
    if not isinstance(shas, dict) or set(shas) != set(records):
        raise ProposalError("record_shas must map exactly the records listed")
    for rid, sha in shas.items():
        if not (isinstance(sha, str) and SHA_ANCHOR_RE.match(sha)):
            raise ProposalError(f"record_shas[{rid}] must match sha256:<12 hex>")
    _validate_card(data)  # collapse cards carry human-facing sections too


def write_proposal(home: Path, record_id: str, data: dict) -> Path:
    """Validate + write ``proposals/lrn-<id>.yaml`` beside the record.

    §3.5: the record is resolved BEFORE validating, so a trace carrying
    ``gates:`` gets its RECORD-sourced quotes containment-checked against
    ``Record.from_path(record_path).to_text()`` (frontmatter + body, not
    just body — E4), and the SAME ``Record`` supplies ``scope`` for
    u-table's derivation check (§3.5 — one ``Record.from_path`` call now
    serves both). The ``data.get("gates") is not None`` guard is
    load-bearing for cost, not correctness: it keeps the ruamel re-dump
    off the path for every trace-less proposal, which today is all of
    them (M2/M3 are the mutations that catch a weakened guard)."""
    record_path = find_record_path(home, record_id)
    record = (
        Record.from_path(record_path) if data.get("gates") is not None else None
    )
    record_text = record.to_text() if record is not None else None
    scope = record.scope if record is not None else None
    validate_proposal(data, record_text=record_text, scope=scope, home=home)
    path = _proposal_path(record_path.parent.parent, record_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    _dump_yaml(data, path)
    return path


def stamp_proposal(home: Path, record_id: str) -> Path:
    """Overwrite the proposal's ``record_sha`` with the sha-anchor of the
    record's CURRENT normalized body (T2's single normalization fn) — the
    CLI stamps, the model's emitted value is never trusted (08 §7.1).

    Hook proposals get a second stamp on the same principle (M2-21
    applied to executable bytes): ``script`` is GENERATED here from the
    structured compile input (``hook:`` block + the record's Trigger),
    overwriting anything the model wrote. Both attended validation
    (``proposal validate``) and the worker's run-sequence step (4) flow
    through this one function, so no path ships model-authored script
    text. Hand-tuning a guard = edit the hook block, re-validate; the
    route verb then applies the stamped bytes VERBATIM (M3-2)."""
    record_path = find_record_path(home, record_id)
    record = Record.from_path(record_path)
    path = _proposal_path(record_path.parent.parent, record_id)
    if not path.is_file():
        raise ProposalError(f"no proposal sibling for {record_id} at {path}")
    data = _load_yaml_map(path)
    if os.name == "nt" and data.get("destination") == "hook":  # the snapshot being stamped
        from ._windows_integration import refuse_hook_proposal

        refuse_hook_proposal()
    data["record_sha"] = sha_anchor(record.body)
    if data.get("destination") == "hook":
        data["script"] = _generate_hook_script(record, data)
    _dump_yaml(data, path)
    return path


def _generate_hook_script(record: Record, data: dict) -> str:
    """The CLI-owned script generation for a hook proposal: structured
    input in, deterministic bash out (hook_compiler). The Trigger's first
    line seeds the M3-6 slug — hook routes therefore require a behavior
    record (a guard's firing condition IS the trigger, doctrine §6)."""
    from .hook_compiler import HookCompileError, script_for_hook

    if record.type != "behavior":
        raise ProposalError(
            f"hook destination needs a behavior record with a ## Trigger — "
            f"{record.id} is type {record.type!r}"
        )
    hook = data.get("hook")
    if not isinstance(hook, dict):
        raise ProposalError(
            f"proposal for {record.id} has destination hook but no hook "
            "block — nothing to compile (02 §1 hook extension)"
        )
    trigger = record_title(record)
    try:
        # S-73: the block's mode and event pick the script; a block with
        # neither is a deny PreToolUse guard, byte-identical to before.
        return script_for_hook(record.id, trigger, hook)
    except HookCompileError as exc:
        raise ProposalError(str(exc)) from exc


def proposal_siblings(bucket_dir: Path, record_id: str) -> list[Path]:
    """The proposal files a resolution of *record_id* deletes: its own
    ``.yaml`` and ``.diff``, and every ``merge-*.yaml`` naming it."""
    pdir = bucket_dir / "proposals"
    found = [p for p in (pdir / f"{record_id}.yaml", pdir / f"{record_id}.diff") if p.exists()]
    for path in sorted(pdir.glob("merge-*.yaml")) if pdir.is_dir() else ():
        try:
            records = _load_yaml_map(path).get("records")
        except ProposalError:
            continue  # unparseable → cannot name the id; worker policy owns it
        if isinstance(records, list) and record_id in records:
            found.append(path)
    return found


def remove_proposal_siblings(
    home: Path, bucket_dir: Path, record_id: str, *, touched: list[Path] | None = None
) -> list[Path]:
    """08 §1 Proposal-lifecycle pin: at resolution, remove the record's own
    ``lrn-<id>.{yaml,diff}`` AND every ``merge-*.yaml`` whose ``records``
    list names it (a partial cluster is invalid). Returns removed paths.

    ``touched``: paths the CALLER has already staged before this sweep
    (e.g. the record's own ``git mv``, an ``ensure_project_meta`` write).
    M-D fold r3 (MINOR): a failed removal here is converted to
    :class:`gitops.HalfWrittenError` naming ``touched`` + this sweep's
    own progress + the failing path, per :func:`_remove_file`'s docstring
    — the caller's mutations are just as half-written as this sweep's."""
    from . import gitops

    removed: list[Path] = []
    already = list(touched) if touched else []
    message = f"self-learn: remove proposal siblings of {record_id}"

    # M-D fold r3 (MINOR): `_remove_file` is called directly, never from a
    # local closure -- test_lock_invariant.py's walker reads a nested
    # function as its OWN reachable node
    # (`remove_proposal_siblings._remove`) rather than inheriting the
    # enclosing function's already-verified lock reachability.
    for path in proposal_siblings(bucket_dir, record_id):
        try:
            if _remove_file(home, path):
                removed.append(path)
        except gitops.GitOpsError as exc:
            raise gitops.HalfWrittenError.for_commit(
                home, message, [*already, *removed, path], exc
            ) from exc
    return removed


# ----------------------------------------------------- mutation operations


def routing_block(
    destination: str,
    *,
    by: str,
    routed_at: str | None = None,
    follow_up: dict | None = None,
    reference_file: str | None = None,
    hook: dict | None = None,
    new_skill: str | None = None,
    variant: str | None = None,
    rules_topic: str | None = None,
    rules_paths: list[str] | None = None,
    allow_empty_glob: bool = False,
    glob_bypass_reason: str | None = None,
    rules_paths_from: str | None = None,
) -> dict[str, object]:
    """The ``routing`` a route or a reroute writes. The one copy
    :func:`resolve_record`, :func:`reroute_record` and the preview of a
    sheet share."""
    # dict[str, object]: the block mixes str/dict/list values below
    # (follow_up/hook are dicts, rules_paths is a list) — a narrower
    # inferred type makes every one of those a pyright error.
    routing: dict[str, object] = {
        "routed_at": routed_at if routed_at is not None else _now_iso(),
        "destination": destination,
        "by": by,
    }
    if reference_file is not None:
        # WHICH references file this landed in (audit 2026-07-16
        # BLOCKER 2): ``destination: reference`` alone is lossy, and
        # recompile / the drift check cannot repair a file they cannot
        # name. Absent on old records ⇒ the default LEARNINGS.md.
        routing["reference_file"] = reference_file
    if follow_up is not None:
        routing["follow_up"] = dict(follow_up)
    if hook is not None:
        # The APPROVED compile artifacts (M3-2): the exact script
        # bytes + their host-relative path, so drift checks and
        # `recompile` can re-apply what the human saw — never
        # regenerate from changed inputs.
        routing["hook"] = dict(hook)
    if new_skill is not None:
        routing["new_skill"] = new_skill
    if variant is not None:
        # A2 §4.3: the claude-md scope parameterization. Absent ⇒
        # today's routing block, byte-identical (P-A6).
        routing["variant"] = variant
        if rules_topic is not None:
            routing["rules_topic"] = rules_topic
        if rules_paths is not None:
            routing["rules_paths"] = list(rules_paths)
        if rules_paths_from is not None:
            # the globs were INHERITED from the record this one
            # supersedes (same rules topic) -- name where they came
            # from, so the routing block explains its own paths
            routing["rules_paths_from"] = rules_paths_from
        if allow_empty_glob:
            # A2 §5.1 test obligation §13 item 3: the --allow-empty-
            # glob bypass, recorded so a later reader knows the rule
            # was routed unverified.
            routing["allow_empty_glob"] = True
        if glob_bypass_reason is not None:
            # U-glob §6.5: WHAT was bypassed — "zero-match" (a
            # positive determination of unreachability) vs "budget"
            # (the probe could not decide). A bare boolean cannot
            # tell those apart, and §6.6's drift exemption keys on
            # this field, never on `allow_empty_glob` alone.
            routing["glob_bypass_reason"] = glob_bypass_reason
    return routing


def resolve_in_memory(
    record: Record,
    new_status: str,
    *,
    superseded_by: str | None = None,
    note: str | None = None,
    reconsidered: bool = False,
    resolution_by: str | None = None,
) -> None:
    """What a resolution changes in the lesson itself, its routing block
    aside; writes nothing. The one copy :func:`resolve_record` and the
    preview of a sheet share. *reconsidered*: a reconsider case admitted it
    (``extra_allowed_source``)."""
    if superseded_by is not None:
        record.set_superseded_by(superseded_by)
    # U5 fold r1 (F2 leg i/ii): a record admitted here only via
    # `extra_allowed_source` (a validated reconsider case widening
    # `reject`/`defer` onto an already-`routed` record) may already
    # carry a resolution note from ITS OWN routing — displace it into
    # `history` (the SAME writer `reopen_record` uses) BEFORE the
    # status flip below, so `record.status` in the history entry still
    # names the status being corrected. Without this: a *note* given
    # here crashed on the write-once field below (leg i — a
    # `MutationError` `batch._dispatch` now also catches, see its own
    # comment); no *note* given here silently kept the STALE note from
    # the resolution being corrected (leg ii). Every pre-U5 caller
    # passes `extra_allowed_source=None` and is unaffected.
    #
    # 2026-09-23 (the refusal catalogue behind S-71): the SAME displacement
    # when a later resolution brings a note of its own to a record that
    # already carries one — a `retire` or `supersede` of a routed record,
    # written with `note:` as the steward writes every line. Before this,
    # `set_resolution_note` below refused every such resolution (write-once),
    # retried three nights for nothing. The old note lands in `history`
    # (`event: "resolution"`, with the status it was written under); the
    # field stays write-once per resolution.
    if record.resolution_note is not None and (
        reconsidered or note is not None
    ):
        _displace_resolution_note(record)
    record.set_status(new_status)
    record.set_resolution_by(resolution_by if new_status == "rejected" else None)
    if note is not None:
        record.set_resolution_note(note)


def resolve_record(
    home: Path,
    record_id: str,
    new_status: str,
    *,
    destination: str | None = None,
    by: str = "human",
    routed_at: str | None = None,
    superseded_by: str | None = None,
    note: str | None = None,
    follow_up: dict | None = None,
    reference_file: str | None = None,
    hook: dict | None = None,
    new_skill: str | None = None,
    variant: str | None = None,
    rules_topic: str | None = None,
    rules_paths: list[str] | None = None,
    allow_empty_glob: bool = False,
    glob_bypass_reason: str | None = None,
    rules_paths_from: str | None = None,
    verb: str | None = None,
    extra_allowed_source: frozenset[str] | None = None,
    resolution_by: str | None = None,
) -> list[Path]:
    """File-op half of a resolution: update frontmatter via T2's mutation
    API, ``git mv`` pending→resolved (fs move when untracked), and remove
    proposal siblings. Returns the exact touched-path list; deletions among
    them are pre-staged (git mv/rm) or were untracked.

    A record already in ``resolved/`` (corrective supersession of a routed
    lesson, 02 §2) is updated in place — no move.

    ``verb`` names the caller for :func:`require_status`'s refusal message
    (FW-51) — defaults to *new_status* itself when the caller does not say
    (every current caller does).

    ``extra_allowed_source`` (U5): callers other than ``supersede`` widen
    :data:`_RESOLVE_ALLOWED_SOURCE`\\ [*new_status*] on a per-call basis
    here — ``reject``/``defer`` union in ``{"routed"}`` ONLY after their
    own caller has already validated a ``kind: reconsider`` case naming
    this record (``verbs.reject``/``verbs.defer``, never a raw call).
    ``None`` (every pre-U5 caller) leaves the closed-set gate exactly as
    it was — no widening by default.

    ``resolution_by`` (S-109, cures CU-5): who made a
    rejection (the sheet runner's actor, or the shell's: ``human`` /
    ``agent``), written to the record's ``resolution_by`` for ``rejected``
    only; ``None`` (unknown) leaves the field absent, and any other status
    clears it, so it always describes the current rejection or nothing."""
    if new_status not in RESOLUTION_STATUSES:
        raise LedgerOpsError(
            f"resolution status must be one of {sorted(RESOLUTION_STATUSES)}, "
            f"got {new_status!r} (defer via defer_record)"
        )
    if new_status == "routed" and not destination:
        raise LedgerOpsError("routing needs a destination")
    if new_status == "superseded" and superseded_by is None:
        raise LedgerOpsError(
            "supersession needs superseded_by (<record-id>, "
            "covered_by:<kind>:<name>, or legacy 'canon')"
        )

    if follow_up is not None and new_status != "routed":
        raise LedgerOpsError(
            "a follow-up rides the routing block (11 §2.1) — routed only"
        )
    if hook is not None and (new_status != "routed" or destination != "hook"):
        raise LedgerOpsError(
            "routing.hook rides a hook routing only (08 §8.1 apply pin)"
        )
    if new_skill is not None and (
        new_status != "routed" or destination != "new-skill"
    ):
        raise LedgerOpsError(
            "routing.new_skill rides a new-skill routing only (08 §8.1)"
        )
    if destination == "new-skill" and new_skill is None:
        raise LedgerOpsError(
            "a new-skill routing must name the skill (routing.new_skill) — "
            "recompile and the drift check read it to find the target"
        )
    allowed_source = _RESOLVE_ALLOWED_SOURCE[new_status]
    if extra_allowed_source:
        allowed_source = allowed_source | extra_allowed_source
    path, record = require_status(
        home, record_id, allowed_source, verb=verb or new_status
    )
    if new_status == "routed":
        assert destination is not None  # refused above
        record.set_routing(routing_block(
            destination, by=by, routed_at=routed_at, follow_up=follow_up,
            reference_file=reference_file, hook=hook, new_skill=new_skill, variant=variant,
            rules_topic=rules_topic, rules_paths=rules_paths, allow_empty_glob=allow_empty_glob,
            glob_bypass_reason=glob_bypass_reason, rules_paths_from=rules_paths_from,
        ))
    resolve_in_memory(
        record, new_status, superseded_by=superseded_by, note=note,
        reconsidered=bool(extra_allowed_source), resolution_by=resolution_by,
    )

    bucket_dir = path.parent.parent
    touched: list[Path] = []
    if path.parent.name == "pending":
        resolved_dir = bucket_dir / "resolved"
        resolved_dir.mkdir(parents=True, exist_ok=True)
        dest_path = resolved_dir / path.name
        if _is_tracked(home, path):
            _git_mv(home, path, dest_path)
        else:
            path.rename(dest_path)
        touched.append(path)
    else:
        dest_path = path
    record.write(dest_path)
    touched.append(dest_path)
    touched.extend(remove_proposal_siblings(home, bucket_dir, record_id, touched=touched))
    return touched


def _ledger_relative(home: Path, path: Path) -> str:
    """*path* as a ledger-relative POSIX string (``projects/<slug>``,
    ``skills/<name>``, ``user``); the absolute path when it lies outside."""
    try:
        return path.resolve().relative_to(Path(home).resolve()).as_posix()
    except ValueError:
        return str(path)


def move_in_memory(
    home: Path, record: Record, source_bucket: Path, target_scope: str, target_bucket: Path,
    *, by: str = "human", case: str | None = None,
) -> None:
    """What a move changes in the lesson itself; writes nothing. The one
    copy :func:`move_record` and the preview of a sheet share."""
    record.set_scope(target_scope)  # written unconditionally (§3.2a step 5)
    moved: dict = {
        "from": _ledger_relative(home, source_bucket),
        "to": _ledger_relative(home, target_bucket),
        "by": by,
    }
    if case is not None:
        moved["case"] = case
    record.append_history("moved", moved)


def move_record(
    home: Path,
    record_id: str,
    *,
    target_scope: str,
    target_bucket: Path,
    project_path: Path | None = None,
    by: str = "human",
    case: str | None = None,
) -> tuple[list[Path], list[Path]]:
    """The ONE file-op behind both ``rehome`` and ``rescope`` (U-verbs
    §3.2a, ruling R1 — replaces the two half-complete
    the predecessor `rehome_record` / `rescope_record`, deleted wholesale
    rather than kept as wrappers): a PENDING record's ``git mv`` into
    *target_bucket*'s ``pending/``, its ``scope:`` rewritten
    UNCONDITIONALLY to *target_scope* (§3.2a step 5 — ``Record.write`` is
    a byte-perfect round-trip, so an unconditional write and one
    conditioned on a field/bucket comparison are behaviourally
    equivalent; the simpler, unconditional form is the one that ships),
    ``meta.yaml`` stamped IFF *project_path* is not ``None`` (i.e. the
    target is a project bucket — §3.2b: only a project scope carries a
    path a bucket cannot derive from its own name), and the source
    bucket's proposal siblings swept and returned alongside the touched
    paths (u-rescope's ``(touched, swept)`` shape — only the pair makes
    the disclosure implementable, R-DISCLOSE-1/2).

    Ordering is mv-first (u-rescope §6.4, the stricter of the two
    predecessor orderings, adopted for every leg): ``git mv`` THEN
    ``record.write`` at the destination — a kill between the two leaves a
    STAGED rename (`reconcile` blocks it, visibly stuck) rather than a
    merely MODIFIED tracked file at the source (`reconcile` would
    silently auto-commit a scope/bucket mismatch).

    Destination-collision refusal (the F4 ``create_record`` precedent)
    runs BEFORE any dir/meta creation: a duplicated id is corruption to
    surface, never to merge into. Callers resolve *record_id* themselves
    (``find_record_path(..., statuses=("pending",))``) — this function
    trusts the path it is handed.

    Every move appends one ``moved`` history entry to the record
    (2026-10-06, L8): ``from``/``to`` (the ledger-relative buckets), ``by``
    (the actor) and ``case`` when the caller knows the sheet's case. The
    entry is written in the same ``record.write`` as the scope, so a move
    always changes the record's bytes and the moved lesson is a new
    version for the steward to decide in its new bucket; a bucket rename
    (``host rebind``) writes no record and leaves a decided lesson
    decided.

    Returns ``(touched, swept)`` — ``touched`` is the exact path list
    :func:`_commit_ledger` should stage; ``swept`` is the subset
    :func:`remove_proposal_siblings` removed (a strict subset of
    ``touched``)."""
    path = find_record_path(home, record_id, statuses=("pending",))
    source_bucket = path.parent.parent
    for sub in ("pending", "resolved"):
        if (target_bucket / sub / path.name).exists():
            raise LedgerOpsError(
                f"record {record_id} already exists in {target_bucket} — a "
                "duplicated id is corruption to surface, never to merge "
                "into; inspect both files by hand"
            )
    meta_path: Path | None = None
    if project_path is not None:
        meta_path = ensure_project_meta(target_bucket, project_path)
    elif target_scope.startswith("skill:"):
        meta_path = project_skills.ensure(home, target_bucket.name)
    for sub in ("pending", "resolved", "proposals"):
        (target_bucket / sub).mkdir(parents=True, exist_ok=True)
    record = Record.from_path(path)
    move_in_memory(home, record, source_bucket, target_scope, target_bucket, by=by, case=case)
    dest_path = target_bucket / "pending" / path.name
    if _is_tracked(home, path):
        _git_mv(home, path, dest_path)
    else:
        path.rename(dest_path)
    record.write(dest_path)  # rewrite AT THE DESTINATION — mv-first (§6.4)
    touched: list[Path] = [path, dest_path]
    if meta_path is not None:
        touched.append(meta_path)
    swept = remove_proposal_siblings(home, source_bucket, record_id, touched=touched)
    touched.extend(swept)
    return touched, swept


#: The history event a skill rename writes on every record it carries
#: from ``skills/<old>/`` to ``skills/<new>/`` (S-110).
SKILL_RENAMED_EVENT = "skill-renamed"


def _head_blob(home: Path, rel: str) -> str | None:
    """The blob of *rel* (ledger-relative) at HEAD, or ``None``."""
    from . import gitops

    proc = gitops._git(home, "rev-parse", "--verify", "--quiet", f"HEAD:{rel}")  # noqa: SLF001
    blob = proc.stdout.strip() if proc.returncode == 0 else ""
    return blob or None


def carried_from_blob(record: Record) -> str | None:
    """The ``from_blob`` of the record's newest history entry when that
    entry is a skill rename's carry (S-110); ``None``
    otherwise."""
    history = record.history if isinstance(record.history, (list, tuple)) else ()
    if not history:
        return None
    last = history[-1]
    if not isinstance(last, dict) or last.get("event") != SKILL_RENAMED_EVENT:
        return None
    blob = last.get("from_blob")
    return blob if isinstance(blob, str) and blob else None


def _git_blob_sha(data: bytes) -> str:
    import hashlib

    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def carried_version(record: Record) -> str | None:
    """The version a lesson had before skill renames carried it, when it
    is unchanged since (S-110, SK-C1): the trailing run of
    ``skill-renamed`` history entries is taken back off, the scope set to
    the first of them's ``from``, and the result must hash to that entry's
    ``from_blob``. ``None`` for a record no rename carried last, or one
    edited after the carry (a new version the steward decides afresh).
    The steward reads a carried lesson's identity through this."""
    blob = carried_from_blob(record)
    if blob is None:
        return None
    try:
        copy_record = Record.from_text(record.to_text())
        fm = copy_record._fm  # noqa: SLF001 -- undoing this module's own carry
        history = list(fm.get("history") or [])
        first: dict | None = None
        while history and isinstance(history[-1], dict) and history[-1].get("event") == SKILL_RENAMED_EVENT:
            first = history.pop()
        if first is None:
            return None
        origin = str(first.get("from") or "")
        if not origin.startswith("skills/"):
            return None
        if history:
            fm["history"] = history
        else:
            del fm["history"]
        copy_record.set_scope(f"skill:{origin[len('skills/'):]}")
        before = copy_record.to_text().encode("utf-8")
    except (*UNREADABLE_RECORD_ERRORS, ValueError, KeyError):
        return None
    return blob if _git_blob_sha(before) == blob else None


def skill_bucket_carry_plan(home: Path, old: str, new: str) -> list[tuple[Path, Path]]:
    """``(source, destination)`` of every file a rename of skill *old* to
    *new* still has to carry: each file under ``skills/<old>/`` to the same
    place under ``skills/<new>/``, and each record already under
    ``skills/<new>/`` that still says ``scope: skill:<old>`` (an earlier run
    moved the file and stopped before rewriting it; its source is then its
    destination). Reads only."""
    old_root = names.component_path(home / "skills", old)
    new_root = names.component_path(home / "skills", new)
    plan: list[tuple[Path, Path]] = []
    if old_root.is_dir():
        for path in sorted(p for p in old_root.rglob("*") if p.is_file()):
            plan.append((path, new_root / path.relative_to(old_root)))
    if new_root.is_dir():
        for path in sorted(new_root.glob("*/lrn-*.md")):
            try:
                record = Record.from_path(path)
            except UNREADABLE_RECORD_ERRORS:
                continue
            if record.scope == f"skill:{old}":
                plan.append((path, path))
    return plan


def carry_skill_bucket(
    home: Path, old: str, new: str, *, by: str, case: str | None,
) -> list[Path]:
    """The file-op half of a skill rename's bucket move (S-110,
    skills.md SK-C1): every file under ``skills/<old>/`` is ``git mv``ed to
    the same place under ``skills/<new>/``; each record among them
    (``<sub>/lrn-*.md``) gets ``scope: skill:<new>`` and one history entry
    ``{event: skill-renamed, from, to, from_blob, by, case}``, where
    ``from_blob`` is the record's committed blob before the move -- or, for
    a record a rename already carried, the ``from_blob`` that rename
    recorded, so a chain of renames keeps naming the version the steward
    decided. Mv-first, as :func:`move_record`: a kill between the move and
    the rewrite leaves the file at the destination still saying ``skill:<old>``,
    which :func:`skill_bucket_carry_plan` finds and the next run finishes.

    A destination that already exists for a different source is corruption
    to surface (:class:`LedgerOpsError`), never merged into. Returns the
    paths to stage (sources and destinations); commits nothing (the caller
    holds the ledger lock and commits)."""
    touched: list[Path] = []
    for source, dest in skill_bucket_carry_plan(home, old, new):
        if source != dest:
            if dest.exists():
                raise LedgerOpsError(
                    f"{_ledger_relative(home, dest)} already exists while "
                    f"{_ledger_relative(home, source)} is still to be carried there -- a "
                    "duplicated file is corruption to surface, never to merge into; inspect "
                    "both by hand"
                )
            dest.parent.mkdir(parents=True, exist_ok=True)
            if _is_tracked(home, source):
                _git_mv(home, source, dest)
            else:
                source.rename(dest)
            touched += [source, dest]
        else:
            touched.append(dest)
        if not (dest.name.startswith("lrn-") and dest.suffix == ".md"
                and dest.parent.parent == names.component_path(home / "skills", new)):
            continue
        record = Record.from_path(dest)
        if record.scope != f"skill:{old}":
            continue
        prior = carried_from_blob(record)
        rel_before = _ledger_relative(
            home, names.component_path(home / "skills", old)
            / dest.relative_to(names.component_path(home / "skills", new)),
        )
        entry: dict = {"from": f"skills/{old}", "to": f"skills/{new}"}
        before = prior or _head_blob(home, rel_before)
        if before is None and source == dest:
            # Moved by an earlier run and committed so: the file is as it was.
            before = _head_blob(home, _ledger_relative(home, dest))
        if before is not None:
            entry["from_blob"] = before
        entry["by"] = by
        if case is not None:
            entry["case"] = case
        record.set_scope(f"skill:{new}")
        record.append_history(SKILL_RENAMED_EVENT, entry)
        record.write(dest)
    for directory in sorted(
        (p for p in names.component_path(home / "skills", old).rglob("*") if p.is_dir()),
        key=lambda p: len(p.parts), reverse=True,
    ) if names.component_path(home / "skills", old).is_dir() else []:
        try:
            directory.rmdir()
        except OSError:
            pass
    try:
        names.component_path(home / "skills", old).rmdir()
    except OSError:
        pass
    return touched


def _displace_resolution_note(record: Record) -> None:
    """U5 fold r1 (F2): the ONE shared writer for a resolution-note
    displacement — :func:`reopen_record` (below) has always done this
    unconditionally on every call, and `resolve_record`/`defer_record`
    now call it too, gated on their own `extra_allowed_source` path
    (a validated reconsider case widening a record already carrying a
    resolution note). Appends the record's CURRENT `resolution_note`
    (possibly ``None`` — `reopen_record`'s own pre-U5 behaviour never
    skipped this even when there was nothing to displace) into
    ``history`` as an ``event: "resolution"`` entry naming the
    record's status AT THE MOMENT OF DISPLACEMENT (the caller must
    call this BEFORE its own `record.set_status(...)`, matching
    `reopen_record`'s existing order), then clears the note
    (:meth:`Record.clear_resolution_note` is idempotent when there is
    nothing to clear, and refuses unless the note it would clear is
    already the one just appended — never a silent second writer)."""
    payload: dict = {"status": record.status, "note": record.resolution_note}
    if record.resolution_by is not None:
        # S-109: who made the displaced rejection goes with it.
        payload["by"] = record.resolution_by
    record.append_history("resolution", payload)
    record.clear_resolution_note()
    record.set_resolution_by(None)


def reopen_in_memory(record: Record) -> None:
    """What ``reopen`` changes in the lesson itself; writes nothing. The
    one copy :func:`reopen_record` and the preview of a sheet share."""
    _displace_resolution_note(record)  # fold r1 (F2): shared writer, see its docstring
    if record.superseded_by is not None:
        record.set_superseded_by(None)
    record.set_status("pending")


def reopen_record(home: Path, record_id: str) -> tuple[list[Path], list[Path]]:
    """File-op half of ``reopen`` (U-verbs §4.2): a REJECTED record's old
    resolution is DISPLACED into ``history`` (never destroyed —
    :meth:`Record.clear_resolution_note` refuses unless it is already
    there), ``status`` returns to ``pending``, and the file moves
    ``resolved/`` → ``pending/`` — mv-first (u-rescope §6.4, the
    stricter ordering, adopted here too): ``git mv`` THEN
    ``record.write`` at the destination, so a kill between the two
    leaves a STAGED rename (`reconcile` blocks it) rather than a
    silently-committable modified file at the OLD path. Proposal
    siblings are swept, same shape as the move verbs. Trusts the caller
    to have already gated on status (:func:`require_status`, widened by
    the caller for a retirement — same trust boundary :func:`move_record`
    has toward its own caller). Returns ``(touched, swept)``.

    S-67: a SUPERSEDED record admitted here is a retirement the caller
    has already confirmed is not a replacement (`verbs.reopen`'s own
    record-level check, never re-checked here — same trust boundary as
    the status gate). Its `superseded_by` is cleared back to ``None`` —
    the displaced resolution is still recorded into ``history`` exactly
    as the rejected-record path always has
    (:func:`_displace_resolution_note`, unchanged); the covering
    surface itself is not additionally threaded into that payload — it
    stays recoverable from the commit this reopen displaces, the same
    way a displaced ``resolution_note``'s prior TEXT is (nothing new
    here reads it back out of ``history``)."""
    path = find_record_path(home, record_id, statuses=("resolved",))
    record = Record.from_path(path)
    bucket_dir = path.parent.parent
    reopen_in_memory(record)
    pending_dir = bucket_dir / "pending"
    pending_dir.mkdir(parents=True, exist_ok=True)
    dest_path = pending_dir / path.name
    if _is_tracked(home, path):
        _git_mv(home, path, dest_path)
    else:
        path.rename(dest_path)
    record.write(dest_path)  # rewrite AT THE DESTINATION — mv-first (§6.4)
    touched_so_far: list[Path] = [path, dest_path]
    swept = remove_proposal_siblings(home, bucket_dir, record_id, touched=touched_so_far)
    touched: list[Path] = [*touched_so_far, *swept]
    return touched, swept


def reroute_in_memory(record: Record, routing: dict[str, object]) -> None:
    """What ``reroute`` changes in the lesson itself; writes nothing. The one
    copy :func:`reroute_record` and the preview of a sheet share."""
    record.append_history("routing", {"routing": dict(record.routing or {})})
    record.set_routing(routing)


def reroute_record(
    home: Path,
    record_id: str,
    *,
    destination: str,
    by: str,
    routed_at: str | None = None,
    reference_file: str | None = None,
    variant: str | None = None,
    rules_topic: str | None = None,
    rules_paths: list[str] | None = None,
    rules_paths_from: str | None = None,
    allow_empty_glob: bool = False,
    glob_bypass_reason: str | None = None,
    hook: dict | None = None,
    new_skill: str | None = None,
) -> list[Path]:
    """File-op half of ``reroute`` (U-verbs S-54 / §4.5, Phase 2):
    correct a wrong routing DESTINATION on an already-ROUTED record. The
    OLD routing block is DISPLACED into ``history`` (``event="routing"``,
    never destroyed — the SAME discipline :func:`reopen_record` already
    gives ``resolution_note``), and the new one is written; ``status``
    stays ``routed`` and the file stays in ``resolved/`` — no move, no
    plane change (only ``routed → routed`` reroutes an already-resolved
    record).

    Trusts the caller to have already gated on status
    (:func:`require_status` with :data:`ROUTED_ONLY`) — same trust
    boundary :func:`move_record`/:func:`reopen_record` have toward
    theirs; re-reads the record fresh here (the state THIS write is
    based on, never the caller's pre-lock read)."""
    path, record = require_status(home, record_id, ROUTED_ONLY, verb="reroute")
    reroute_in_memory(record, routing_block(
        destination, by=by, routed_at=routed_at, reference_file=reference_file,
        variant=variant, rules_topic=rules_topic, rules_paths=rules_paths,
        rules_paths_from=rules_paths_from, allow_empty_glob=allow_empty_glob,
        glob_bypass_reason=glob_bypass_reason, hook=hook, new_skill=new_skill,
    ))
    record.write(path)
    return [path]


def supersede_cycle_check(home: Path, old_id: str, new_id: str) -> None:
    """Refuses (:class:`LedgerOpsError`) when marking *old_id*
    ``superseded_by`` *new_id* would close a cycle: walks *new_id*'s OWN
    ``superseded_by`` chain (never *old_id*'s — that direction is
    irrelevant) and raises if *old_id* is reachable (FW-51's two-record
    cycle: ``supersede C D`` then ``supersede D C``, and its longer-chain
    generalization).

    Under normal CLI operation this is provably redundant with
    :func:`require_status`'s liveness check on *new_id* alone —
    :func:`resolve_record` only ever sets ``superseded_by`` in the SAME
    call that terminalizes ``status``, so a live (pending/deferred/
    routed) *new_id* always has ``superseded_by: null`` and the walk
    below stops at hop zero. It earns its place as an independent,
    genuinely graph-shaped check anyway: ``superseded_by`` is documented
    mutable "in every status" (02 §2), so nothing STRUCTURALLY stops a
    hand-edited or migrated ledger from carrying a live-status record
    with a stale ``superseded_by`` pointer — the exact drift this walk
    catches that a bare status check cannot. Bounded by a visited-set,
    never loops on a pre-existing cycle it did not create."""
    seen: set[str] = set()
    current = new_id
    while True:
        if current in seen:
            return  # a pre-existing cycle elsewhere in the ledger — not this call's corruption to raise
        seen.add(current)
        try:
            path = find_record_path(home, current)
        except LedgerOpsError:
            return  # dangling id: not this check's problem
        # S-71 fold: a record on the chain that does not read back refuses
        # this supersede by name instead of raising out of the whole sheet.
        record = read_record_or_refuse(path)
        nxt = record.superseded_by
        if not nxt or is_retirement(nxt):
            # S-67: a retirement (`covered_by:<kind>:<name>`, or the
            # legacy literal "canon") is terminal, exactly like "canon"
            # always was — never a hop to another record.
            return
        if nxt == old_id:
            raise SheetLineRefusal(
                f"supersede {old_id} → {new_id} would create a cycle: "
                f"{new_id} already (transitively) traces back to "
                f"{old_id} via superseded_by"
            )
        current = nxt


def supersede_record(
    home: Path,
    old_id: str,
    superseded_by: str,
    *,
    note: str | None = None,
    verb: str = "supersede",
) -> list[Path]:
    """Resolve the old record under *superseded_by* and move it to
    ``resolved/``. Current callers pass a successor record id; the legacy
    ``"canon"`` bypass remains behaviorally unchanged for compatibility,
    while S-67 retirement writes go through :func:`resolve_record` with a
    ``covered_by:<kind>:<name>`` value instead. For a successor id, refuses
    a direct self-cycle
    (``old_id == superseded_by``) — root-cause extra, code gate r1:
    :func:`supersede_cycle_check` alone does NOT catch this degenerate
    case, since the walk starts at *superseded_by*'s OWN
    ``superseded_by`` field, which for a live record is always ``None``
    (the walk finds nothing to hop to and returns clean) — then refuses
    a longer cycle, see :func:`supersede_cycle_check`."""
    if old_id == superseded_by:
        raise SheetLineRefusal(f"record {old_id} cannot supersede itself")
    if superseded_by != "canon":  # legacy retirement sentinel; current callers pass ids
        supersede_cycle_check(home, old_id, superseded_by)
    return resolve_record(
        home, old_id, "superseded", superseded_by=superseded_by, note=note, verb=verb
    )


def open_followups(home: Path) -> list[dict]:
    """Every OPEN follow-up (11 §2.1): resolved records whose routing block
    still carries ``follow_up``. Walks ``resolved/`` only — follow-ups ride
    routing, so pending records can never have one. NOT part of
    ``status --json --fast`` (that path is pinned pending/-only, 08 §7.1)."""
    out: list[dict] = []
    for bucket in discover_buckets(home):
        resolved = bucket.path / "resolved"
        if not resolved.is_dir():
            continue
        for path in sorted(resolved.glob("lrn-*.md")):
            try:
                record = Record.from_path(path)
            except RecordError:
                continue
            fu = record.follow_up
            # status gate (audit 2026-07-15): a superseded/graduated record
            # may still CARRY the block, but its lifecycle ended — the
            # successor owns any surviving upgrade plan.
            if fu is None or record.status != "routed":
                continue
            out.append(
                {
                    "id": record.id,
                    "bucket": bucket.name,
                    "action": fu.get("action"),
                    "unblocks_on": fu.get("unblocks_on"),
                    "note": fu.get("note"),
                    "routed_at": _ts_str((record.routing or {}).get("routed_at")),
                }
            )
    return out


def closed_followups(home: Path) -> list[Record]:
    """Every ROUTED record whose follow-up was closed (``follow_up_done``
    present), as the parsed records, in bucket and file order (S-104).

    The mirror of :func:`open_followups`: ``resolved/`` only, the same status
    gate (a superseded or graduated record may still carry the block, but
    the successor owns what survives). It reads the file text first and
    parses only a file that names the block, because the steward's due
    check calls this on every scheduler tick and nearly every routed
    record has none. An unreadable file is skipped, as there."""
    out: list[Record] = []
    for bucket in discover_buckets(home):
        resolved = bucket.path / "resolved"
        if not resolved.is_dir():
            continue
        for path in sorted(resolved.glob("lrn-*.md")):
            try:
                if "follow_up_done:" not in path.read_text(encoding="utf-8"):
                    continue
                record = Record.from_path(path)
            except (RecordError, OSError, UnicodeDecodeError):
                continue
            if record.status == "routed" and record.follow_up_done is not None:
                out.append(record)
    return out


def defer_until(record_id: str, until=None, *, now: datetime | None = None) -> str:
    """The date a ``defer`` of *record_id* would write, as ``YYYY-MM-DD`` —
    the default (+:data:`DEFAULT_DEFER_DAYS`) when *until* is ``None`` —
    or a :class:`SheetLineRefusal` when an explicit *until* is in the past
    or is not a date. :func:`defer_record` calls it under the lock and
    ``batch.dry_run`` calls it for its preview (S-71 §6), so the two can
    never disagree. A value that is not a date used to raise a bare
    ``ValueError`` out of ``defer_record`` (and out of a whole ``batch``
    run); it is the line's own mistake, so it refuses like the past date
    does (2026-09-23)."""
    clock = _now(now)
    if until is None:
        return (clock + timedelta(days=DEFAULT_DEFER_DAYS)).strftime("%Y-%m-%d")
    if isinstance(until, datetime):
        until_date = until.date()
    elif isinstance(until, date):
        until_date = until
    else:
        try:
            until_date = date.fromisoformat(str(until))
        except ValueError as exc:
            raise SheetLineRefusal(
                f"defer {record_id}: --until {until!r} is not a date "
                f"(YYYY-MM-DD): {exc}"
            ) from exc
    today = clock.date()
    if until_date < today:
        raise SheetLineRefusal(
            f"defer {record_id}: --until {until_date.isoformat()} is in "
            f"the past (today is {today.isoformat()} UTC) — a defer must "
            f"name a future date; `self-learn undefer {record_id}` is "
            "the verb for bringing a deferred record back now"
        )
    return until_date.strftime("%Y-%m-%d")


def defer_in_memory(record: Record, until, *, reconsidered: bool = False) -> None:
    """What ``defer`` changes in the lesson itself; writes nothing. The one
    copy :func:`defer_record` and the preview of a sheet share. *until* is
    :func:`defer_until`'s answer."""
    # U5 fold r1 (F2): same displacement `resolve_in_memory` makes, same
    # reason — a record admitted here only by a reconsider case may still
    # carry a resolution note from its own prior routing; BEFORE the status
    # below, so the record does not sit in a LIVE status with a stale
    # RESOLUTION-only field. `defer` takes no `note` of its own (the note
    # rides the commit body only — see its verb docstring), so there is
    # never a NEW note to set afterward, only the old one to clear.
    if reconsidered and record.resolution_note is not None:
        _displace_resolution_note(record)
    record.set_status("deferred")
    record.set_deferred_until(until)
    record.set_deferred_count((record.deferred_count or 0) + 1)


def undefer_in_memory(record: Record) -> None:
    """What ``undefer`` changes in the lesson; writes nothing. Shared by the
    verb and the preview of a sheet."""
    record.set_status("pending")
    record.set_deferred_until(None)


def defer_record(
    home: Path,
    record_id: str,
    until=None,
    *,
    now: datetime | None = None,
    extra_allowed_source: frozenset[str] | None = None,
) -> list[Path]:
    """Set deferral metadata in place — the record STAYS in ``pending/``;
    queue membership is computed from ``deferred_until`` (02 §2). FW-51:
    the old ``find_record_path(..., statuses=("pending",))`` restriction
    only ever gated on the DIRECTORY (deferred records already live in
    ``pending/`` too) — it never checked status, and lied "not found"
    (exit 64) for a record resolved into ``resolved/``. Routed through
    :func:`require_status` now, same as every other resolution verb.

    U-verbs §4.2: an explicit ``until`` strictly BEFORE today refuses —
    nothing written — naming today's date and pointing at ``undefer`` as
    the real verb for "bring it back now". "Today" is the UTC date from
    ONE clock (``now``, injectable like every sibling verb's) — the same
    clock :data:`DEFAULT_DEFER_DAYS` counts from, every ledger timestamp
    is written in, and ``list``'s eligibility compares against. It is
    NOT the caller's local date: 2026-08-28 17:00 PDT is already 08-29
    UTC, and a check on a second clock went red at exactly that hour.
    ``until == today`` is ACCEPTED: a same-day re-queue is meaningful and
    ``list``'s eligibility is ``deferred_until <= now``. The default
    (+30 d) can never be in the past, so this check only ever runs for
    an EXPLICIT ``until``.

    ``extra_allowed_source`` (U5): same per-call widening
    :func:`resolve_record` takes — ``verbs.defer`` unions in
    ``{"routed"}`` only after its own caller has validated a ``kind:
    reconsider`` case naming this record. A record admitted this way
    currently lives in ``resolved/`` (a routed record's own directory),
    so — unlike every pre-U5 caller, which only ever lands here from
    ``pending/`` — the move to ``pending/`` below is no longer a no-op:
    this docstring's own "STAYS in pending/" is only true starting from
    THIS write; the file itself may need to arrive there first."""
    allowed_source = LIVE_STATUSES
    if extra_allowed_source:
        allowed_source = allowed_source | extra_allowed_source
    path, record = require_status(home, record_id, allowed_source, verb="defer")
    defer_in_memory(
        record, defer_until(record_id, until, now=now), reconsidered=bool(extra_allowed_source)
    )
    if path.parent.name != "pending":
        # U5: reached only via `extra_allowed_source` (a validated
        # reconsider case) — the record currently lives in `resolved/`
        # (its prior `routed` status's own directory). Move it to
        # `pending/` BEFORE the write, mv-first (§6.4), the same
        # ordering `reopen_record`/`resolve_record` already use for
        # every other plane change: a kill between the `git mv` and the
        # write leaves a STAGED rename (`reconcile` blocks it, visibly
        # stuck) rather than a silently-committable modified file at
        # the OLD path.
        bucket_dir = path.parent.parent
        pending_dir = bucket_dir / "pending"
        pending_dir.mkdir(parents=True, exist_ok=True)
        dest_path = pending_dir / path.name
        if _is_tracked(home, path):
            _git_mv(home, path, dest_path)
        else:
            path.rename(dest_path)
        record.write(dest_path)
        return [path, dest_path]
    record.write(path)
    return [path]


# ------------------------------------------------- queue + eligibility (THE)


@dataclass(frozen=True)
class QueueEntry:
    """One pending record on disk."""

    path: Path
    record: Record

    @property
    def bucket_dir(self) -> Path:
        return self.path.parent.parent

    @property
    def proposal_path(self) -> Path:
        return _proposal_path(self.bucket_dir, self.record.id)


def _load_pending(bucket: Bucket) -> tuple[list[QueueEntry], list[Path]]:
    good: list[QueueEntry] = []
    bad: list[Path] = []
    for path in bucket.pending_files():
        try:
            good.append(QueueEntry(path=path, record=Record.from_path(path)))
        # 09 §5 unreadable-record row (FW-18): the skip set is EVERY
        # read/parse failure class, not RecordError alone — an I/O error
        # (vanished mid-scan, permissions), undecodable bytes, or a ruamel
        # YAML parse error must never crash a status/list walk. It is
        # excluded-and-surfaced exactly like a schema-invalid record, and
        # counted through `unparseable_pending` → `status --json`'s
        # `unreadable` field.
        except (RecordError, OSError, UnicodeDecodeError, YAMLError):
            bad.append(path)
    return good, bad


def queue(
    bucket: Bucket, *, include_deferred: bool = False, now: datetime | None = None
) -> list[QueueEntry]:
    """THE queue computation (02 §2, 08 §7.1 step 2): pending records minus
    future-``deferred_until``. ``include_deferred=True`` = the superset.
    Unparseable pending files are excluded (see :func:`unparseable_pending`)."""
    now = _now(now)
    entries, _bad = _load_pending(bucket)
    if include_deferred:
        return entries
    return [e for e in entries if domain.is_queued(e.record, now)]


def unparseable_pending(bucket: Bucket) -> list[Path]:
    """Pending files that fail record parsing — excluded from the queue;
    surfaced so CLI layers can warn instead of hiding corruption."""
    return _load_pending(bucket)[1]


def proposal_info(entry: QueueEntry) -> dict:
    """Proposal-sibling facts for one record: existence, freshness
    (CLI-computed hash match via the shared normalization fn), and the
    surfaced ``destination``/``already_canon`` fields (null/false when the
    sibling is absent; destination null when it is unparseable)."""
    info = {
        "has_proposal": False,
        "proposal_fresh": False,
        "destination": None,
        "already_canon": False,
    }
    path = entry.proposal_path
    if not path.is_file():
        return info
    info["has_proposal"] = True
    try:
        data = _load_yaml_map(path)
    except ProposalError:
        return info
    dest = data.get("destination")
    info["destination"] = dest if dest in PROPOSAL_DESTINATIONS else None
    info["already_canon"] = data.get("already_canon") is True
    try:
        # §3.5: entry.record is already in memory (queue() loaded it) — no
        # new I/O (S4). This is the site that makes containment
        # unavoidable: a fabricated quote makes the proposal
        # schema-invalid → proposal_fresh: False → is_unanalyzed: True →
        # the worker re-analyzes it (E7). `scope` is threaded
        # UNCONDITIONALLY below (u-table §3.5) — unlike `record_text`, it
        # costs nothing (an attribute read on a Record already in
        # memory), so it runs even on a trace-less proposal;
        # `_validate_derivation` itself is what stays a no-op there
        # (BD4).
        record_text = (
            entry.record.to_text() if data.get("gates") is not None else None
        )
        validate_proposal(data, record_text=record_text, scope=entry.record.scope)
    except ProposalError:
        return info  # schema-invalid: never fresh (08 §7.1 step 2)
    info["proposal_fresh"] = data.get("record_sha") == sha_anchor(entry.record.body)
    return info


def is_unanalyzed(entry: QueueEntry, *, now: datetime | None = None) -> bool:
    """THE eligibility predicate (08 §7.1 run-sequence step 2 / P2-4):
    pending, non-deferred, AND (no proposal file, or schema-invalid /
    unparseable proposal, or ``record_sha`` ≠ current normalized-body hash).
    ``list``/``status``/the worker all call this — never a second definition."""
    if not domain.is_queued(entry.record, _now(now)):
        return False
    return not proposal_info(entry)["proposal_fresh"]


# -------------------------------------------------------- CLI-facing views


def record_title(record: Record) -> str:
    """First line of the Trigger (behavior) / Fact (knowledge) section."""
    want = _TITLE_SECTION.get(record.type)
    in_section = False
    for line in record.body.split("\n"):
        m = _HEADING_RE.match(line)
        if m:
            in_section = m.group(1).strip() == want
            continue
        if in_section and line.strip():
            return line.strip()
    return ""


def _sort_key(entry: QueueEntry):
    dt = chrono.to_dt(entry.record.created_at)
    return (dt or datetime.fromtimestamp(0, tz=timezone.utc), entry.record.id)


def _bucket_host_registered(hosts: hosts_mod.Hosts, bucket: Bucket) -> bool:
    """09 §11 Y-2/Y-11 predicate (built at 10 U0): project scope is
    registered iff the bucket's OWN recorded path (its ``meta.yaml``) is a
    registered project host. Bound skills use their project. Other skills
    and user scope follow the existing skills-root check."""
    if bucket.scope == "project" or (bucket.scope == "skill" and (bucket.path / "meta.yaml").exists()):
        recorded = bucket_project_path(bucket.path)
        if recorded is None:
            return False
        return hosts_mod.is_project_host(hosts, recorded)
    return hosts.skills_root is not None


def list_items(
    home: Path, *, include_deferred: bool = False, now: datetime | None = None
) -> list[dict]:
    """`list --json` items in the pinned shape (08 §1 `--json`-stubs pin,
    G-3 hardening + the 2026-07-17 G-3-surface-substrate fields included),
    oldest first."""
    now = _now(now)
    hosts = hosts_mod.load_hosts(home)
    entries: list[tuple[Bucket, QueueEntry]] = []
    for bucket in discover_buckets(home):
        entries.extend(
            (bucket, e) for e in queue(bucket, include_deferred=include_deferred, now=now)
        )
    entries.sort(key=lambda be: _sort_key(be[1]))
    items = []
    for bucket, entry in entries:
        record = entry.record
        info = proposal_info(entry)
        items.append(
            {
                "id": record.id,
                "type": record.type,
                "scope": record.scope,
                "kind": record.kind,
                "status": record.status,
                "created_at": _ts_str(record.created_at),
                "age_days": _age_days(record.created_at, now),
                "deferred_until": _ts_str(record.deferred_until),
                "sightings": record.sightings,
                "has_proposal": info["has_proposal"],
                "title": record_title(record),
                **lesson_titles.resolve_title(record),
                "proposal_fresh": info["proposal_fresh"],
                "destination": info["destination"],
                "already_canon": info["already_canon"],
                "bucket": bucket.name,
                "host_registered": _bucket_host_registered(hosts, bucket),
                "source": record.source,
            }
        )
    return items


def status_infos(home: Path, *, now: datetime | None = None) -> list[dict]:
    """`status --json` bucket rows: pending/oldest computed over the queue
    (deferred excluded from all counts, 02 §2); ``unanalyzed`` = the shared
    eligibility count; ``unreadable`` = the count of pending files that
    fail to read or parse (09 §5 FW-18), sourced from the SAME
    :func:`unparseable_pending` skip computation `list`/`status` already
    warn on — never a second definition."""
    from .places import bucket_places  # deferred: places imports this module

    now = _now(now)
    infos = []
    buckets = discover_buckets(home)
    places = bucket_places(buckets)
    for bucket in buckets:
        entries = queue(bucket, now=now)
        ages = [_age_days(e.record.created_at, now) for e in entries]
        infos.append(
            {
                "bucket": bucket.name,
                "scope": bucket.scope,
                # S-135 (w33-humane lane 0): a name a person reads,
                # the compiled-into path from `~`, and whether it exists.
                **places[(bucket.scope, bucket.name)],
                "pending": len(entries),
                "oldest_days": max(ages) if ages else None,
                "unanalyzed": sum(1 for e in entries if is_unanalyzed(e, now=now)),
                "unreadable": len(unparseable_pending(bucket)),
            }
        )
    return infos
