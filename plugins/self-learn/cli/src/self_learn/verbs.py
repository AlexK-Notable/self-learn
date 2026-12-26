"""Resolution verbs (T7): route / reject / defer / retire / supersede —
plus the non-resolution filing moves `rehome` (02 §2, added 2026-07-18)
and `rescope` (u-rescope, added 2026-08-23 — the `user <-> skill:<name>`
sibling; `rehome` stays project<->project only).

S-67 (2026-09-14): `graduate` is renamed `retire` — a lesson is retired
because guidance already loaded elsewhere covers it, and the covering
surface is named (`--covered-by <kind>:<name>`). The one-release
`graduate` alias was removed on 2026-10-24. Historical `canon` retirements
remain readable. `supersede` displays as `replaced`
(:func:`self_learn.records.supersession_display`).

Function layer only — T8 wires these into the CLI. Public signatures:

    route(home, record_id, *, dest=None, note=None, no_push=False,
          user_claude_md=None) -> VerbResult
    reject(home, record_id, *, note=None, no_push=False) -> VerbResult
    defer(home, record_id, *, until=None, note=None, no_push=False) -> VerbResult
    retire(home, record_id, *, covered_by, note=None, no_push=False) -> VerbResult
    supersede(home, old_id, new_id, *, note=None, no_push=False) -> VerbResult
    rehome(home, record_id, *, to, note=None, no_push=False) -> VerbResult
    rescope(home, record_id, *, to, note=None, no_push=False) -> VerbResult
    push_pending(home) -> PushReport                 # bare `self-learn push`

Every verb runs the pinned sequence (08 §1 Resolution-verbs / Secret-scan /
Sentinel-scoping pins; 02 §2 commit formats; doc 13 §4 two-phase revision):

(a) FULL-record-file secret scan (P2-7): the verb scans every record file
    it will rewrite (plus the ``--note`` text, which is published via the
    record and the commit message). A hit refuses the verb — span + rule in
    the error, nothing written, no bypass.
(b) Sentinel self-hold: take the autosync-pause sentinel unless another
    LIVE holder exists (skip-if-held-by-other), then heartbeat. Released in
    a ``finally`` — but only if this verb created it. The sentinel is
    GLOBAL (doc 13 §4.4): it pauses HOST autosync during the canon apply.
(c) PRE-FLIGHT (canon-touching verbs): resolve the compile target through
    hosts.yaml — H-3: skills root / project host registration is checked
    HERE, and an unregistered project host refuses with ``host not
    registered — self-learn host add <path>`` so the review card says why
    (doc 13 §1 Q2). Dirty-compile-target aborts run against the HOST repo;
    user scope runs the same compile-record predicate every plain host
    uses (§4.5a). All refusals land
    BEFORE any commit — the record stays pending.
(d) LEDGER commit: the ledger op via ledger_ops (record move + proposal
    sweeps), staged surgically in the LEDGER repo, pinned subject.
(e) HOST phase: compile the target from the now-committed ledger state
    and commit the HOST repo — pinned subject ``self-learn: apply lrn-… →
    <relative target> (<destination>)``. A failure HERE is loud and names
    ``self-learn recompile`` — the ledger is truth, canon is stale-not-
    lost (H-2); NO rollback is attempted.
(f) Push ledger, then push host (pinned retry) unless ``no_push``; a
    failed push is loud but the commit is kept.
(g) Release the sentinel iff owned.

Ledger-only verbs (reject, defer, retire/graduate — the managed-section
line drops at the target's next recompile) stay single-commit in the
ledger repo. ``supersede`` of a ROUTED record is canon-touching: its
entry must drop, so the host phase recompiles the target.

Compile-set note (doc 13): because the ledger op now commits FIRST, the
compile set is read straight off disk — no shadow copies. skill-md
compiles from the record's own skill bucket; claude-md splits by scope:
``user`` → the user-scope canon file (all user-scoped records),
``project`` → that project bucket's records into the registered host's
CLAUDE.md, ``skill:*`` → the skills-root host's own CLAUDE.md (doc 13 §2:
the skills root hosts its own CLAUDE.md canon).
"""

from __future__ import annotations

import contextlib
import contextvars
import difflib
import hashlib
import json
import os
import re
import sys
import tempfile
import uuid
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any, cast

from . import cases
from . import config as policy_config
from . import (
    domain,
    execution_evidence,
    gitops,
    hook_activation,
    hook_pending,
    intents,
    ledger_ops,
    model_failures,
    notices,
    sentinel,
    telemetry,
)
from .primitives import chrono, fsops, names, text as text_mod
from .hook_compiler import (
    MODE_MESSAGE_KEY,
    HookCompileError,
    deny_guard_problem,
    hook_event,
    hook_mode,
    previous_blank_test_script,
    replay_examples,
    script_for_hook,
    script_name,
    settings_snippet,
    updated_deny_script,
)
from .normalize import sha_anchor
from .skill_scaffold import (
    SkillScaffoldError,
    marketplace_with_entry,
    plugin_manifest_text,
    scaffold_description,
    skill_md_seed,
    validate_skill_name,
    validate_seed_name,
)
from . import compiled
from .compilers import (
    BEGIN_MARKER,
    END_MARKER,
    DEFAULT_REFERENCE_BASENAME,
    FORBIDDEN_REFERENCE_BASENAME,
    CompileError,
    PathsResult,
    SectionResult,
    ShelfRetirement,
    apply_paths_frontmatter,
    apply_pointer,
    compile_managed_file,
    compile_managed_text,
    compile_pointer_text,
    compile_reference,
    compile_rules_text,
    has_paths_key,
    loaded_text_problem,
    plan_empty_rules_file,
    plan_shelf_retirement,
    pointer_line,
    pointer_token,
    read_paths_frontmatter,
    reference_target_path,
    retire_empty_shelf,
    retire_reference,
    surface_names_target,
)
# REC7: reference/pointer prediction reuses compilers.py's own private
# helpers directly (never reimplemented) so this module's prediction and
# the real write cannot drift apart.
from .compilers import (
    _LEARNINGS_HEADER,
    _body_sections,
    _reference_block,
    _text_names_target,
)
from . import project_skills
from .hosts import (
    HostsError,
    ancestors_of,
    host_marker_path,
    host_mode,
    host_slug,
    is_project_host,
    load_hosts,
    skill_dir_for,
    slug_for,
    validate_host_path,
)
from .ledger import Bucket, discover_buckets, resolve_home
from .ledger_ops import (
    read_record_or_refuse,
    PROPOSAL_DESTINATIONS,
    ROSTER_UNAVAILABLE,
    DEFERRED_ONLY,
    LedgerOpsError,
    LIVE_STATUSES,
    ProposalError,
    QueueEntry,
    RECONSIDERABLE_STATUSES,
    REOPENABLE_STATUSES,
    RESOLVABLE_STATUSES,
    ROUTED_ONLY,
    StatusRefusal,
    bucket_dir_for_scope,
    bucket_project_path,
    create_record,
    current_record,
    defer_record,
    ensure_project_meta,
    find_record_path,
    glob_reaches,
    globs_may_intersect,
    move_record,
    proposal_file_exists,
    proposal_info,
    read_proposal,
    reopen_record,
    record_title,
    remove_proposal_siblings,
    reroute_record,
    require_status,
    require_writable_home,
    resolve_record,
    supersede_cycle_check,
    supersede_record,
    validate_merge_proposal,
    validate_proposal,
)
# U4 (revise): reuses ledger_ops.py's own proposal-stamp primitive
# directly (never reimplemented) -- the same REC7 precedent as the
# compilers.py private imports above. `_dump_yaml` is the ONE
# atomic+fsync'd YAML writer `stamp_proposal` itself uses to overwrite
# a single field without re-validating the whole proposal (a revised
# body's trace quotes need not still containment-check against the new
# wording -- that is `validate_proposal`'s job at analysis time, not a
# wording-fix stamp's). This extends the tree's existing private-import
# precedent (the compilers names above) deliberately; a public
# `stamp_proposal_fields` wrapper is the alternative if it spreads.
from .ledger_ops import _dump_yaml
from .ledger_ops import _compile_glob_pattern, _validate_rules_fields
from . import premises as premises_mod
from . import records as records_mod
from .records import (
    HOOK_SILENT_BASIS,
    RECORD_ID_RE,
    FrontmatterLoadError,
    Record,
    RecordError,
    _validate_follow_up,
)
from .scan import format_refusal, refusal_text
from .scan import scan as secret_scan

__all__ = [
    "COMMIT_DRIFT_SUBJECT",
    "DEFAULT_USER_CLAUDE_MD",
    "DISMISS_REASONS",
    "GITOPS_DIRTY_MARKER",
    "NO_PROPOSAL_MARKER",
    "NOTHING_TO_COMMIT",
    "ROUTING_BY_VALUES",
    "SURFACE_FILL_PROBED_DESTINATIONS",
    "CommitDriftResult",
    "DestinationUnavailable",
    "DirtyTargetError",
    "NeedsPerson",
    "NoProposalError",
    "PushReport",
    "RecompileEntry",
    "RecompileResult",
    "RouteDryRunResult",
    "SecretRefusal",
    "SheetLineError",
    "SheetLineUsageError",
    "TargetSpec",
    "VerbError",
    "VerbResult",
    "VerbUsageError",
    "commit_drift",
    "confirm_held",
    "confirm_recurrence",
    "defer",
    "dismiss_suspect",
    "one_motion_allowed",
    "followup_done",
    "link_contradicts",
    "managed_target_for",
    "note",
    "premises",
    "push_pending",
    "recompile",
    "rehome",
    "reopen",
    "replace_destination",
    "replace_lesson",
    "replace_applied_as",
    "restate_applied",
    "restate_key_of",
    "restate_lesson",
    "reroute",
    "rescope",
    "reject",
    "retire",
    "route",
    "route_direct",
    "route_dry_run",
    "show",
    "supersede",
    "surface_fill",
    "undefer",
]

DEFAULT_USER_CLAUDE_MD = Path("~/.claude/CLAUDE.md")

#: U-pointer §3.5: the pointer block's <label> free text, threaded from
#: the caller and keyed by TargetSpec.scope_kind -- compilers.py has no
#: notion of scope, so giving it one to write two words would be the
#: wrong seam (§6-D5).
POINTER_LABELS = {
    "skill": "captured lessons for this skill",
    "project": "captured lessons for this project",
}

#: Destinations the one-motion path (``teach --route`` /
#: :func:`route_direct`) refuses BY DEFAULT: a ``hook`` route applies
#: human-approved executable bytes (M3-2 — a one-motion capture has no
#: proposal to review), and a ``new-skill`` route creates a plugin
#: directory. (Its NAME is the analyst's proposal, validated by the CLI
#: and confirmed by the human — S-21, ratified 2026-07-27; what the
#: default refusal guards here is the scaffold, not the naming.)
#: *S-10 amendment 2026-07-16 (user ruling): the
#: refusal is a DEFAULT, not a hard-code — a committed
#: ``<home>/config.yaml`` ``one_motion_route: {hook: true, …}`` opts a
#: destination in per :func:`one_motion_allowed`; parsing is fail-closed,
#: and the enabled hook path still runs the full integrity chain and
#: prints the applied bytes. settings.json registration stays manual
#: either way — no guard fires without a human edit.*
ONE_MOTION_UNROUTABLE = frozenset({"new-skill", "hook"})

#: 09 §11 Y-20 / 08 §1 `surface_fill` field (renamed by U-cap §6.3 — the
#: word "capped" is false after this unit; there is nothing to cap). The ONLY two
#: destinations a managed-section COMPILE PROBE ever covers. ``reference``
#: is never compile-probed — feeding ``LEARNINGS.md`` to
#: ``compile_managed_text`` would bootstrap a marker pair that does not
#: belong there (08 §1 F1; that prohibition survives verbatim). U-cap adds
#: a `reference` KEY to the payload (§6.3) sourced from
#: `report.reference_read_verdict`, never from a compile probe — no
#: builder may invent a reference compile probe.
SURFACE_FILL_PROBED_DESTINATIONS: tuple[str, ...] = ("skill-md", "claude-md")

#: FW-64: the closed value set for ``routing.by`` — the actor that CHOSE
#: THE DESTINATION. U-reach shipped v1 as an unenumerated two-value
#: convention (``"human"`` | ``"analyst"``); FW-64 found it wrong on
#: every live write site (the review UI always sends ``--dest``, so
#: `route()`'s own dest-is-not-None heuristic read "human" even on an
#: unmodified approve-as-proposed) and added a genuine third chooser:
#: the SDK pane's own `propose_verb` route proposals are neither the
#: deterministic `analyst.analyze()` heuristic nor a human's own
#: decision — a real LLM choosing a destination in a chat turn, distinct
#: from both. Enumerated here (previously nothing validated the value at
#: all) so a future call site cannot silently mistype it. This is a
#: value-set addition inside the EXISTING `route` telemetry kind, never a
#: new `EVENT_KINDS` member — SCHEMA_VERSION's own contract ("extending
#: the CLOSED KIND SET is a version bump", telemetry.py) does not cover
#: it, and 16-ecology-spec.md §10 (FW-65) already warns that constant is
#: double-booked for an unrelated future bump; this change does not
#: touch it.
#: S-65 (2026-09-13, 02-schema.md §1/§3a.1 rule 5): "steward" and
#: "overseer" widen the same list — the two new delegated deciders join
#: the three actors above as values every sheet item's `by:` and a
#: case's `actor` field also draw from (02-schema.md §1's `by:` comment;
#: `resolve_record` itself performs no `by` validation of its own — see
#: ``ledger_ops.py``).
ROUTING_BY_VALUES = frozenset({"human", "analyst", "agent", "steward", "overseer"})


def one_motion_allowed(home: Path | str, destination: str) -> bool:
    """The S-10 policy gate: True when ``destination`` may route in one
    motion — either it never needed review (not in the set) or the
    operator opted in via the committed config (fail-closed parse)."""
    if destination not in ONE_MOTION_UNROUTABLE:
        return True
    return policy_config.one_motion_enabled(home, destination)


class VerbError(Exception):
    """A resolution verb refused or failed before committing."""

    exit_code = 1


class VerbUsageError(VerbError):
    """A verb refused a MALFORMED invocation before touching any state
    -- sysexits EX_USAGE, distinct from VerbError's normal exit_code=1
    domain refusal (U-verbs S-54 META5): ``reclassify`` with neither
    ``--kind``/``--type``, or an out-of-enum value for either, is a
    usage error, never a business-rule one -- the SAME distinction
    cli.py's own EXIT_USAGE=64 comment draws for argparse's flag
    errors, mirrored here for the one verb whose usage gate lives
    inside the verbs layer (a direct :func:`reclassify` call bypasses
    argparse's own ``choices=`` entirely)."""

    exit_code = 64


# S-71: typed refusals. The raise site says what KIND of refusal it is by
# the class it raises; `batch.refusal_kind` is the one place a class maps to
# a kind. Each is a plain `VerbError` in every other respect — same message,
# same exit code — so nothing that catches `VerbError` changes.


class DestinationUnavailable(VerbError):
    """The chosen destination cannot take this lesson on this machine (no
    SKILL.md, no skills root, no marketplace, a rules glob that matches
    nothing, a `CLAUDE.local.md` that is not git-ignored); another
    destination might (S-71 kind ``destination-unavailable``)."""


class NeedsPerson(VerbError):
    """Only a person can fix this: an unsound or unregistered host, an
    unreadable `hosts.yaml`, a pointer surface that is not UTF-8, a hook
    proposal that no longer matches its record (S-71 kind
    ``needs-person``)."""


class SheetLineError(VerbError):
    """The request itself is wrong and fails the same way every time — a
    malformed destination, a verb the scope does not allow, a revise that
    names no such section (S-71 kind ``bad-line``)."""


class SheetLineUsageError(SheetLineError, VerbUsageError):
    """A :class:`SheetLineError` whose raise site was a usage error (exit
    64) before S-71 gave it a kind; the exit code is kept."""


class SecretRefusal(VerbError):
    """P2-7: the full-record-file scan hit — nothing written, no bypass.

    ``where`` (S-71): ``"record"`` when any hit is in a file the verb would
    rewrite or publish (the lesson's record, or a proposal), ``"item"`` only
    when every hit is in text the caller supplied (a note, a revise text, a
    link target). The default is ``"record"``: a secret-scan block is never
    retried or parked (S-68), so an unknown location reads as the one that
    is refused outright."""

    def __init__(self, message: str, hits: list, *, where: str = "record") -> None:
        super().__init__(message)
        self.hits = hits
        self.where = where


#: U20 gate R1 (F5-5 guided commit-first): the pinned, stable substring of
#: the gitops-side dirty-target refusal — extracted so the UI's marker
#: match and the tests import the SAME constant this raise site uses
#: (never a hand-copied substring — the dotfiles-sync module that used
#: to carry a twin for the user-scope leg is gone, Phase 2).
GITOPS_DIRTY_MARKER = "has unrelated uncommitted changes"


class DirtyTargetError(VerbError):
    """The compile target has unrelated uncommitted changes.

    ``cause`` (S-71): ``"dirty"`` — uncommitted edits in the host repo,
    which often clear on their own (kind ``target-busy``); ``"region"`` —
    the managed region was hand-edited outside self-learn, which only a
    person can settle (kind ``needs-person``). The region predicate's raise
    passes ``cause="region"``; :func:`_abort_if_dirty`'s raise takes the
    default, ``"dirty"``, because that function's body is pinned byte-for-
    byte (UN2, ``tests/test_hostmode.py``) — as does the settings writer's
    own dirty check."""

    def __init__(self, message: str, *, cause: str = "dirty") -> None:
        super().__init__(message)
        self.cause = cause


#: The stable substring self-learn-ui's action_confirm matches on to
#: rewrite this CLI-voice message into plain words for the human surface
#: (self_learn_ui.routes) — a pinned marker, mirroring GITOPS_DIRTY_MARKER
#: above, so the UI's match and this message can never drift apart
#: silently the way a hand-copied substring could.
NO_PROPOSAL_MARKER = "no proposal for"


class NoProposalError(VerbError):
    """route without ``--dest`` and without a proposal sibling."""


@dataclass
class VerbResult:
    """What one verb did — T8 renders this."""

    action: str
    record_id: str
    commit_message: str
    commit_sha: str
    staged: list[Path] = field(default_factory=list)
    push: gitops.PushResult | None = None  # None = --no-push
    compile_result: object | None = None  # SectionResult | ReferenceResult | UserScopeResult

    def budget_note(self) -> str | None:
        """U-cap §6.2: the post-route budget FACT — never imperative, never
        the token 'WARNING'. `None` when there is no managed-section
        compile result to describe (e.g. `defer`, `reject`, a `reference`
        or `hook` route). Printed to stderr at the same two call sites the
        predecessor of this method used (`cli.py`, `teach.py`)."""
        cr = self.compile_result
        if cr is None:
            return None
        section = getattr(cr, "section", cr)  # UserScopeResult/NewSkillApplyResult wrap one
        entry_count = getattr(section, "entry_count", None)
        word_count = getattr(section, "word_count", None)
        if entry_count is None or word_count is None:
            return None

        from .report import TOKENS_PER_WORD_EST

        dest = self.destination or "target"
        parts = [
            f"budget: {dest} section now holds {entry_count} entries / "
            f"{word_count} words"
        ]
        file_words: int | None = None
        target_str: str | None = None
        target = self.target
        if target is not None:
            try:
                file_words = len(target.read_text(encoding="utf-8").split())
            # NIT N5 (u-cap code gate r1): a whole-file read can fail
            # either way -- an unreadable file (OSError) or one that
            # exists but is not valid UTF-8 (UnicodeDecodeError). T11.3
            # names this the same "degrades to the managed half alone"
            # leg either way; the note must not raise on the second form.
            except (OSError, UnicodeDecodeError):
                file_words = None
            # NIT N4: sec 6.2's own example prints the tilde form
            # (`~/.claude/CLAUDE.md`), never the expanded absolute path
            # (the note is pasted into public issues, same reasoning as
            # the budget row `key` in report.py). Falls back to the
            # absolute path for a project-scope target, which is never
            # under $HOME. Computed inside the SAME `target is not None`
            # guard as `file_words` above (pyright cleanup, code gate
            # r1) -- `target_str` is only ever consulted below when
            # `file_words is not None`, which can only be true when this
            # branch ran.
            try:
                target_str = "~/" + str(target.relative_to(names.user_home()))
                if os.name == "nt":  # `~/.claude/CLAUDE.md`, as on POSIX
                    target_str = "~/" + target.relative_to(names.user_home()).as_posix()
            except ValueError:
                target_str = str(target)
                if os.name == "nt":  # `D:/repos/project/CLAUDE.md`
                    target_str = target.as_posix()
        if file_words is not None:
            tokens_est = round(file_words * TOKENS_PER_WORD_EST)
            parts.append(f"{target_str} is {file_words} words (~{tokens_est} tokens est)")
            if file_words > 0:
                share = round(100 * word_count / file_words)
                parts.append(f"managed share {share}%")
        else:
            parts.append("surface size unavailable")

        if self.destination == "new-skill":
            scaffolded = bool(getattr(cr, "scaffolded", False))
            desc_words = getattr(cr, "description_words", None)
            if scaffolded and desc_words is not None:
                desc_tokens = round(desc_words * TOKENS_PER_WORD_EST)
                parts.append(
                    f"new-skill scaffolded: +{desc_words} always-on description "
                    f"words (~{desc_tokens} tokens est)"
                )
            else:
                parts.append(
                    "new-skill: +0 always-on words (existing description unchanged)"
                )

        return " · ".join(parts)

    sentinel_owned: bool = False
    diff: str | None = None  # route_direct: staged diff · hook route: the
    #   ENTIRE generated script (08 §8.1 approval flow — never a summary)
    warnings: list[str] = field(default_factory=list)  # callers MUST print
    post_notes: list[str] = field(default_factory=list)  # required manual
    #   steps (M3-11: settings.json snippet, ./install.sh) — callers print
    #   to stdout; the hook is inert by design until the human does them
    # doc 13 §4 two-phase: the HOST half of a canon-touching verb. All None
    # for ledger-only verbs, for a plain host (no host commit exists
    # there — PLAIN3), and after a host-phase failure (drift warning set).
    host_commit_sha: str | None = None
    host_push: gitops.PushResult | None = None
    target: Path | None = None  # the compiled canon file (host side)
    # Resolution-evidence unit (§2.1): three genuinely new fields. All
    # `route`-only (`None` on every other verb) EXCEPT `deferred_until`,
    # which is `defer`-only — never derived by re-parsing `commit_message`
    # (that is what `cli.py`'s `_routed_destination` / the `" until "`
    # split used to do; those still exist for the plain-text summary
    # line, which is unrelated and unchanged). `destination`/`variant`
    # are `spec.destination`/`spec.variant` verbatim — `variant` is what
    # lets a `claude-md:local` route be told apart from a managed
    # `claude-md` route: nothing else on this dataclass does.
    destination: str | None = None
    variant: str | None = None
    deferred_until: str | None = None
    #: U-hostmode PLAIN3: the resolved TargetSpec's mode, when a spec was
    #: resolved (route/route_direct/supersede) — `cli._outcome_state`
    #: reads this to widen the `wrote_uncommitted` branch to every plain
    #: host.
    #: `None` for ledger-only verbs (reject/defer/graduate).
    mode: str | None = None
    # Fold r1, D-f (Astra 9 — exact bytes shown): `hook-activate`-only.
    # The exact PreToolUse entry `hook_activation.activate` wrote (or
    # found already registered), the ledger-side script path, and its
    # sha256 — carried into BOTH the human CLI's post_notes text and
    # the `--json` envelope (`cli._verb_envelope`), never the full
    # script body (that stays the route/Apply step's and the
    # overseer's O-5 display's job). `None` for every other verb, and
    # for a delegated (`register=False`) activation.
    hook_registered_entry: str | None = None
    hook_script_path: str | None = None
    hook_script_sha256: str | None = None
    # Fold r2, item G (Astra 8): the STRUCTURED replay status and the
    # FW-154 reload caveat, carried separately from `post_notes`'
    # prose so a `--json` consumer can read them without parsing a
    # receipt string. `hook-activate`-only; `None` for a delegated
    # activation (never reached here — this is the human verb) and for
    # every other verb, `hook-deactivate` included (no replay step
    # exists there).
    hook_replay: str | None = None
    hook_reload_caveat: str | None = None
    # E1 (D-AUTHOR §2.4): `replace`-only. The lesson the verb made, and the
    # line the compiler wrote for it (a managed destination only) -- the
    # batch receipt carries both into the case's Application section, so
    # the case shows the after-text without a model retyping it. `None`
    # for every other verb.
    new_record_id: str | None = None
    compiled_line: str | None = None


# ------------------------------------------------------------------ helpers


def _now_iso() -> str:
    return chrono.now_iso()


def _date_str(value) -> str:
    if isinstance(value, (datetime, date)):
        return value.isoformat()[:10]
    return str(value)


def _scan_or_refuse(
    paths: list[Path],
    note: str | None,
    *,
    texts: tuple[tuple[str, str | None], ...] = (),
) -> None:
    """(a) Full-record-file secret scan (P2-7) + the note text + any other
    caller text the verb writes (``texts``: ``(label, text)`` pairs, e.g.
    dismiss-suspect's ``--why``). A hit refuses the verb with span + rule;
    nothing has been written yet.

    S-81 (2026-10-08): *paths* is the set of record files this verb is
    about to rewrite, so it is also where the ledger refuses the steward a
    lesson the overseer holds (:func:`ledger_ops.refuse_held`) -- a
    collapse's losers, a predecessor a route supersedes, a note -- before
    the scan and before anything is written. Kind ``bad-line``."""
    try:
        ledger_ops.refuse_held(
            None, [path.stem for path in paths if RECORD_ID_RE.fullmatch(path.stem)]
        )
    except ledger_ops.HeldLessonRefusal as exc:
        raise SheetLineError(str(exc)) from exc
    findings: list[tuple[str, list]] = []
    for path in paths:
        hits = secret_scan(ledger_ops.record_file_text(path))
        if hits:
            findings.append((str(path), hits))
    caller_labels = {"--note"}
    for label, text in (("--note", note), *texts):
        caller_labels.add(label)
        if text:
            hits = secret_scan(str(text))
            if hits:
                findings.append((label, hits))
    if not findings:
        return
    parts = [f"{label}:\n{format_refusal(hits)}" for label, hits in findings]
    all_hits = [h for _, hits in findings for h in hits]
    # S-71: a hit in ANY file is a hit in the record (refused, never
    # parked); only when the caller's own text is the sole source is it
    # the item's.
    in_file = any(label not in caller_labels for label, _ in findings)
    raise SecretRefusal(
        "secret scan hit — refusing this verb (P2-7; no bypass):\n"
        + "\n".join(parts),
        all_hits,
        where="record" if in_file else "item",
    )


def _orphaned_followup_warning(path: Path, record_id: str) -> list[str]:
    """A record leaving 'routed' with an OPEN follow-up drops off the
    open-follow-up list (status gate) — say so loudly instead of letting
    the planned upgrade dead-letter (E-2; audit 2026-07-15)."""
    try:
        record = current_record(path)
    except RecordError:
        return []
    fu = record.follow_up
    if fu is None or record.status != "routed":
        return []
    return [
        f"WARNING: {record_id} carries an open follow-up "
        f"({fu.get('action')!r}) — this resolution retires it from the "
        "open list; if the upgrade is still wanted, put it on the "
        "successor (route --follow-up) or a fresh capture"
    ]


def _abort_if_dirty(repo: Path, target: Path) -> None:
    """(c) dirty-compile-target abort — against the HOST repo (doc 13 §4:
    the target lives in a host now, so the dirty check must too)."""
    if gitops.paths_dirty(repo, target):
        raise DirtyTargetError(
            f"compile target {target} {GITOPS_DIRTY_MARKER} — "
            "commit/stash first, then re-run"
        )


#: U-hostmode REC2's own text: what a refusing region-predicate verdict
#: names, distinct from GITOPS_DIRTY_MARKER (a committed in-marker hand
#: edit is invisible to `git status`, so this refusal must read
#: differently from "uncommitted changes").
REGION_VERDICT_MARKER = "was hand-edited outside self-learn"

#: S-104 (02 §3a.10.7, folding a hand edit into the lesson):
#: the ``(region key, sha256 of the block on disk)`` pairs a steward fold
#: approved for the call it wraps (:func:`fold_region`). An ``edited``
#: block whose key AND bytes are named here passes the pre-flight below as
#: a ``stale`` one does, so the ``replace`` that folds the edit compiles
#: over it; its compile-record entry, written in the replace's own ledger
#: commit, records those bytes as ``based_on_sha256`` (REC9), so a crash
#: before the host write leaves a ``stale`` block that any recompile
#: finishes. Keyed on the exact bytes: a block edited again since the fold
#: was approved is ``edited`` with another hash and still refuses. Empty
#: outside :func:`fold_region`, so nothing else changes.
_APPROVED_EDITED_REGIONS: contextvars.ContextVar[frozenset[tuple[str, str]]] = (
    contextvars.ContextVar("self_learn_approved_edited_regions", default=frozenset())
)


def _abort_if_region_unsound(
    home: Path,
    host_path: Path,
    mode: str,
    target: Path,
    region_kind: str,
    *,
    scope_kind: str,
    spec: "TargetSpec | None" = None,
) -> None:
    """U-hostmode §4.5a's six-case predicate, run at PRE-FLIGHT (before
    any ledger mutation), for BOTH modes (REC2/REC4: the record is
    written for git hosts too, and it is the ONLY instrument that sees a
    committed in-marker hand edit — a real hazard on a git host as well,
    which ``gitops.paths_dirty`` cannot see because ``git status`` is
    clean). Refuses on ``edited`` in EITHER mode; ``unknown provenance``
    (no record at all yet) refuses ONLY on a plain host —
    :func:`compiled.refuses` is the mode split, and its own docstring is
    the reasoning: a git host's existing content is provenanced by its
    commit history, and an uncommitted foreign edit is already caught by
    :func:`_abort_if_dirty` (UN2, byte-unchanged). Every other verdict
    (fresh/clean/missing/stale) proceeds silently.

    ``spec`` (M-3, code gate r2 fold — REC5's seventh row): when the
    verdict is ``unknown`` on a ``managed`` target, an ``unknown``
    provenance is not automatically foreign — it is the state of EVERY
    registered host the moment this unit first ships (no compile record
    has ever existed for anything routed before it). Given a ``spec``,
    this compiles what the LEDGER'S CURRENT records (this call's own new
    record not yet among them — pre-flight runs before ``resolve_record``
    marks it routed) would render for this exact target; a byte-for-byte
    match also permits recovery when an obsolete receipt says ``edited``:
    the incoming write will replace only bytes the current ledger already
    renders. Unmatched bytes keep their normal provenance verdict. Callers that
    omit ``spec`` (or the non-``managed`` region kinds — REC5's row 2 is
    a ``managed``-only compiler comparison; ``reference``/``pointer``/
    ``script`` have no equivalent single-target render to compile
    against) keep the pre-M-3 behaviour byte-unchanged."""
    slug = host_slug(home, host_path, scope_kind=scope_kind)
    try:
        record = compiled.load_record(home, slug)
    except compiled.CompiledRecordError as exc:
        # Even a fresh target must update this host's shared receipt file.
        raise NeedsPerson(f"cannot read compile receipt: {exc}") from exc
    if not target.is_file():
        return  # nothing to hash yet — "fresh" or "missing", both proceed
    try:
        text = target.read_text(encoding="utf-8")
        region = compiled.region_bytes(text, region_kind)
    except (OSError, UnicodeDecodeError, compiled.CompiledRecordError):
        # let the ordinary compile path raise its own, more specific error
        return
    if region is None:
        return  # region absent on disk — "fresh"/"missing", proceeds
    entry = compiled.entry_for(
        record,
        compiled.region_key(host_path, target, region_kind),
        region=region_kind,
    )
    observed_hash = compiled.sha256_hex(region)
    verdict = compiled.verdict_for(entry, observed_hash)
    if verdict == "edited" and (
        compiled.region_key(host_path, target, region_kind), observed_hash
    ) in _APPROVED_EDITED_REGIONS.get():
        # S-104: the steward's fold of exactly these bytes
        # (`fold_region`); the caller's write records them as based_on.
        return
    if verdict in ("unknown", "edited") and region_kind == "managed" and spec is not None:
        try:
            expected = _expected_managed_region(home, spec)
        except (OSError, UnicodeDecodeError, compiled.CompiledRecordError, CompileError):
            expected = None
        if expected is not None and region == expected:
            # M-3: adopt — the caller's own normal REC9 resync (in the
            # SAME ledger commit as always) writes the record entry with
            # `based_on_sha256=observed_hash`, exactly the entry a real
            # first `route` was always going to write. Nothing extra to
            # write HERE; this function only decides refuse-vs-proceed.
            print(
                f"self-learn: adopting {target} — self-learn-compiled "
                f"content matches the ledger render ({verdict} receipt)",
                file=sys.stderr,
            )
            return
    if compiled.refuses(verdict, mode):
        raise DirtyTargetError(
            f"compile target {target} {REGION_VERDICT_MARKER} ({verdict}) "
            f"— the {'pointer' if region_kind == 'pointer' else 'managed'} region "
            "no longer matches what self-learn last "
            f"wrote; run `self-learn recompile --adopt {target}"
            f"{'#pointer' if region_kind == 'pointer' else ''}` to accept "
            "the on-disk region as authoritative, or restore self-learn's "
            "last write",
            cause="region",
        )


def _preflight_user_compile_registry(home: Path) -> None:
    """Validate the registry once if a routed skill's CLAUDE.md needs it."""
    for path in (home / "skills").glob("*/resolved/lrn-*.md"):
        try:
            record = Record.from_path(path)
        except ledger_ops.UNREADABLE_RECORD_ERRORS:
            continue
        routing = record.routing or {}
        if (
            record.status == "routed"
            and record.scope.startswith("skill:")
            and routing.get("destination") == "claude-md"
            and routing.get("variant") not in ("local", "rules")
        ):
            load_hosts(home)
            return


def _abort_if_unsound(
    home: Path,
    host_path: Path,
    mode: str,
    target: Path,
    region_kind: str,
    *,
    scope_kind: str,
    spec: "TargetSpec | None" = None,
) -> None:
    """The (c) dirty/edited gate, mode-composed: git mode keeps
    :func:`_abort_if_dirty` byte-unchanged (UN2) AND additionally runs
    the region predicate (REC2/REC4); plain mode has ONLY the predicate
    (§4.5a — there is no git status to consult).

    ``spec`` (M-3, code gate r2 fold): threaded straight through to
    :func:`_abort_if_region_unsound` — see its own docstring. ``None``
    (the default) is byte-identical to pre-M-3 behaviour.

    N-9 (code gate r1 fold): master guarded EACH of its three original
    call sites with ``target.is_file()`` before calling
    ``_abort_if_dirty`` — consolidating them into this one function
    dropped that guard, so a not-yet-created target now runs an extra
    ``git status``/``git diff`` per resolve in git mode (harmless, but a
    behaviour delta under a UN group that promises byte-identity).
    Restored here, in the ONE place both legs now live."""
    if os.name == "nt" and mode == "git" and target.is_file():
        # Git refuses a path outside the repository on Linux (GitOpsError);
        # on Windows the operand check refuses it first, with ValueError
        # (another drive, or outside the tree). Report it the same way.
        try:
            names.git_arg(host_path, target)
        except ValueError as exc:
            raise gitops.GitOpsError(
                f"{target} is outside repository at {host_path} ({exc})"
            ) from exc
    if mode == "git" and target.is_file():
        _abort_if_dirty(host_path, target)
    try:
        _abort_if_region_unsound(
            home, host_path, mode, target, region_kind, scope_kind=scope_kind, spec=spec
        )
        if spec is not None and spec.scope_kind == "user" and region_kind == "managed":
            # A fresh user target has no region to check. Probe only for a
            # skill placement that makes this compile read the registry.
            _preflight_user_compile_registry(home)
    except HostsError as exc:
        # N8 (2026-09-26): the unknown-provenance adoption check compiles
        # the expected region, and `managed_target_for` reads hosts.yaml
        # for every routed skill-scope claude-md lesson it meets -- even on
        # a USER-scope route. A malformed registry refuses THIS item, like
        # every other route-time hosts.yaml read, instead of escaping
        # `batch._dispatch` and ending the whole sheet.
        raise _hosts_unreadable(exc) from exc


def _region_kind_for(spec: TargetSpec) -> str | None:
    """Which of the four compile-record region kinds this spec's
    PRIMARY target is via the ``managed``-only, self-computing
    convenience path (:func:`_write_compile_record_entry`) — ``None``
    when the destination is explicitly OUT of the record's scope
    (``new-skill`` before its scaffold exists, §8 OUT-7: a whole file
    created once, already covered by its own collision rule) OR when the destination's real
    write target resolves OUTSIDE ``spec.target`` entirely
    (``reference`` — see below) or needs externally-supplied bytes this
    function cannot derive on its own (``hook`` — the APPROVED script
    rides the routing block, not the ledger's compile set).

    REC7 (the four region kinds ARE all covered, D-3 completion, code
    gate r1 fold): every verb that writes ANY of the four kinds —
    ``route``, ``route_direct``, ``supersede``, ``graduate``,
    ``recompile`` — resyncs the compile record for it, in the SAME
    ledger commit as whatever ledger-side work that write does. This
    function stays ``managed``-only by DESIGN, not by gap: ``reference``/
    ``pointer``/``script`` are always written through the generic,
    ``spec.target``-independent :func:`_resync_region_entry`, by name,
    at each write site — see ``route``'s block right before its own
    ``_commit_ledger`` call for the canonical shape every other site
    mirrors."""
    if spec.destination in ("skill-md", "claude-md"):
        return "managed"
    # S-157: an existing skill's managed section is shared by skill-md and
    # new-skill routes. Both must advance the same compile record; only a
    # brand-new scaffold remains outside the record before its first write.
    if spec.destination == "new-skill" and spec.target is not None and spec.target.is_file():
        return "managed"
    return None


def _expected_managed_region(
    home: Path, spec: TargetSpec, *, extra_record: Record | None = None
) -> bytes | None:
    """U-hostmode §4.5/§4.5a: the ``managed`` region THIS write will leave
    behind, computed from the ledger's NOW-UPDATED record set —
    independent of the target's current on-disk bytes (the compiler
    regenerates the whole region from ``_eligible(records)`` alone, per
    ``compilers.compile_managed_text``'s own contract), so an empty
    starting string is exactly as accurate as reading the real file and
    is used here to avoid a second read of a possibly-large file.

    ``extra_record`` (U-verbs §4.3, DRY1/DRY2): `route --dry-run`'s ONE
    hook into this function — an in-memory, AS-IF-ROUTED copy of the
    record being previewed (never written to disk). ``compilers.
    _eligible`` sorts by ``(routing.routed_at, id)``, so appending it
    anywhere in the list is enough; its final position is exactly where
    a real route would place it. Every other caller passes nothing, and
    the byte-identical default keeps the real `route`/`recompile`/
    `supersede` paths untouched (UN1)."""
    records = _compile_set(home, spec)
    if extra_record is not None and extra_record.id not in {r.id for r in records}:
        records = [*records, extra_record]
    text = compile_managed_text("", records).text
    return compiled.region_bytes(text, "managed")


def _rules_file_goes(home: Path, spec: TargetSpec) -> bool:
    """S-87: whether a host write of *spec* removes its rules file instead
    of writing it -- the one decision the ledger's same-commit prediction
    (:func:`_write_compile_record_entry`) and the host write
    (:func:`_apply_target`) both make, from the file's text as it is now
    and the ledger's compile set (:func:`compilers.plan_empty_rules_file`).
    Only a ``rules`` variant target (``.claude/rules/<topic>.md``, either
    scope) can go -- never a ``CLAUDE.md`` or ``CLAUDE.local.md`` -- and
    never a symlink (deleting a person's link would end their arrangement,
    as for a shelf, S-77 (3)). Nor, in a ``plain`` host, a file git tracks
    (S-89): self-learn may take its lines out of one, never delete it, so
    even a file left empty stays. Anything this cannot read plans
    "stays", so the ordinary write raises its own error."""
    if spec.destination != "claude-md" or spec.variant != "rules" or spec.target is None:
        return False
    target = spec.target
    try:
        if target.is_symlink():
            return False
        if spec.mode == "plain" and _git_tracked(target):
            return False
        text = target.read_text(encoding="utf-8") if target.is_file() else None
        return plan_empty_rules_file(text, _compile_set(home, spec))
    except (OSError, UnicodeDecodeError):
        return False


@dataclass(frozen=True)
class _CompileReceiptRetry:
    observed_hash: str | None
    by: str


def _write_compile_record_entry(
    home: Path,
    spec: TargetSpec,
    observed_hash: str | None,
    *,
    by: str,
    intent: "intents.Intent | None" = None,
    predict_removal: bool = True,
    warnings: list[str],
    receipt_retries: dict[Path, _CompileReceiptRetry] | None = None,
) -> Path | None:
    """U-hostmode REC1/REC9: write (but do not commit) the compile-record
    entry for ``spec``'s primary target, if it is a region kind this
    build tracks (:func:`_region_kind_for`). The caller adds the
    returned path to its OWN ``touched`` list and commits it in the SAME
    ledger commit as the resolution (REC9) — this function never opens a
    lock and never commits anything itself.

    Returns ``None`` when the destination has no managed target yet
    (including a new skill before its scaffold exists) or the target could not be
    resolved into region bytes (defensive: a compile-record failure must
    never break the resolution it is meant to make safer).

    *intent* (gate r1 MAJOR-1, ``None`` for every caller outside a
    collapse route): registered via :func:`intents.add_step` right
    before the write below, at the ONE place this function's compile-
    record path (``home/compiled/<slug>.yaml``) becomes known — a
    collapse's intent cannot cover this path at :func:`intents.begin`
    time, since the slug depends on ``spec``, which is not resolved
    until deep inside ``_execute_route``. A no-op for every other
    caller, since :func:`intents.add_step` itself no-ops on
    ``intent=None``.

    S-87: a rules file this write REMOVES (:func:`_rules_file_goes`,
    decided from the file as it stands before the host write) keeps no
    entry -- it is deleted (:func:`_resync_region_entry`'s ``delete``), so
    the next route to that topic reads ``fresh``, never ``edited``.
    A restore-region write keeps the rules file and passes ``predict_removal=False``."""
    region_kind = _region_kind_for(spec)
    if region_kind is None or spec.target is None:
        return None
    try:
        if predict_removal and spec.marker_removal is None and _rules_file_goes(home, spec):
            return _resync_region_entry(
                home,
                host_path=spec.host_path,
                scope_kind=spec.scope_kind,
                mode=spec.mode,
                target=spec.target,
                region_kind=region_kind,
                expected=None,
                observed_hash=observed_hash,
                by=by,
                delete=True,
                intent=intent,
                strict=receipt_retries is not None,
            )
        plan = spec.marker_removal if predict_removal else None
        if plan is not None:
            # The checked region is still on disk. Keep its receipt in
            # the resolution commit and authorize only this retirement.
            expected = plan.region
        elif region_kind == "managed":
            expected = _expected_managed_region(home, spec)
        else:
            return None
        if expected is None:
            return None
        key = compiled.region_key(spec.host_path, plan.real if plan else spec.target, region_kind)
        slug = host_slug(home, spec.host_path, scope_kind=spec.scope_kind)
        host_label = "(user scope — ~/.claude)" if spec.scope_kind == "user" else str(spec.host_path)
        intents.add_step(intent, compiled.compiled_record_path(home, slug))
        return compiled.write_entry(
            home,
            slug,
            key,
            region=region_kind,
            sha256=compiled.sha256_hex(expected),
            based_on_sha256=None if plan else observed_hash,
            nbytes=len(expected),
            retiring=_pending_retirement(spec) if plan else None,
            by=by,
            host=host_label,
            mode=spec.mode,
        )
    except (OSError, UnicodeDecodeError, compiled.CompiledRecordError, CompileError, HostsError) as exc:
        if receipt_retries is not None:
            receipt_retries[spec.target] = _CompileReceiptRetry(observed_hash, by)
        elif isinstance(exc, HostsError):
            _warn_compile_receipt(spec.target, exc, warnings)
        return None


def _warn_compile_receipt(target: Path, exc: Exception, warnings: list[str]) -> None:
    warning = (
        f"could not update the compile receipt for {target} ({exc}) — "
        "fix the receipt error and review the target before accepting its managed "
        "region with `self-learn recompile --adopt`"
    )
    print(f"self-learn: {warning}", file=sys.stderr)
    warnings.append(warning)


def _canonical_region_needs_receipt(
    home: Path, spec: TargetSpec, observed_hash: str | None, rendered: bytes | None,
) -> bool:
    """A no-op render can repair provenance when disk already matches its output."""
    if spec.target is None or rendered is None or compiled.sha256_hex(rendered) != observed_hash:
        return False
    slug = host_slug(home, spec.host_path, scope_kind=spec.scope_kind)
    key = compiled.region_key(spec.host_path, spec.target, "managed")
    try:
        entry = compiled.entry_for(compiled.load_record(home, slug), key, region="managed")
    except compiled.CompiledRecordError:
        return False
    return compiled.verdict_for(entry, observed_hash) != "clean"


def _adopt_list(adopt: "Path | str | Iterable[Path | str] | None") -> list[Path | str]:
    if adopt is None:
        return []
    if isinstance(adopt, (str, Path)):
        return [adopt]
    return list(adopt)


def _observe_region_hash_at(target: Path, region_kind: str) -> str | None:
    """The generic twin of :func:`_observe_region_hash`, decoupled from
    ``TargetSpec`` — REC7's ``reference``/``pointer``/``script`` kinds
    resolve their real target OUTSIDE ``spec.target`` (a reference
    file's path lives at :func:`compilers.reference_target_path`, a
    pointer surface at ``spec.pointer_surface``), so the observer
    cannot be keyed off ``spec.target`` for those. Same contract as the
    ``spec``-keyed version: read BEFORE the caller's first mutation of
    THIS target."""
    if not target.is_file():
        return None
    try:
        region = compiled.region_bytes(target.read_text(encoding="utf-8"), region_kind)
    except (OSError, UnicodeDecodeError, compiled.CompiledRecordError):
        return None
    return compiled.sha256_hex(region) if region is not None else None


def _observe_region_hash(spec: TargetSpec) -> str | None:
    """U-hostmode §4.5a: the region hash OBSERVED ON DISK at pre-flight —
    ``based_on_sha256``. Must be read BEFORE the caller's first ledger
    mutation (REC12/REC13: this is "the state this write is based on",
    never the previous expectation)."""
    region_kind = _region_kind_for(spec)
    if region_kind is None or spec.target is None:
        return None
    return _observe_region_hash_at(spec.target, region_kind)


def _resync_region_entry(
    home: Path,
    *,
    host_path: Path,
    scope_kind: str,
    mode: str,
    target: Path,
    region_kind: str,
    expected: bytes | None,
    observed_hash: str | None,
    by: str,
    delete: bool = False,
    intent: "intents.Intent | None" = None,
    strict: bool = False,
) -> Path | None:
    """THE single place, for every verb and every region kind, that
    writes (or clears) a compile-record entry after a region write —
    coordinator ruling (code gate r1 fold, D-3 completion): "the
    compile record is a fact about bytes self-learn wrote, independent
    of both host mode and region kind — and independent of which verb
    wrote them." ``expected`` is the region's bytes as of THIS write,
    supplied by the caller either PREDICTED (route/route_direct, before
    the host write, riding the ledger's own commit — REC9) or OBSERVED
    for real off disk after the write already happened (recompile,
    supersede/graduate's retirement legs, and any hook-script repair —
    D-2/D-3's "standalone resync commit, same subject convention"
    shape). Decoupled from ``TargetSpec`` because REC7's ``reference``/
    ``pointer``/``script`` kinds resolve their real target OUTSIDE
    ``spec.target`` — see :func:`_observe_region_hash_at`.

    ``delete=True`` (code gate r2 fold, D-2) is the ONLY way this
    clears an existing entry (:func:`compiled.delete_entry`) — a
    caller that POSITIVELY knows the region is gone (a hook script just
    removed) passes it explicitly. A stale entry left behind for a
    region that is legitimately gone would misread as ``edited`` the
    next time anything checks this key (REC5's "entry present + region
    absent" row), refusing a future write over content that was never
    a hand edit — ``delete=True`` is what closes that gap.

    ``expected=None`` WITHOUT ``delete=True`` is a true no-op — nothing
    written, nothing cleared. Before this fold, ``expected=None`` alone
    deleted the entry, which conflated two different callers: a
    deliberate removal (the case above) and a predictive leg with
    genuinely nothing to predict yet (:func:`_expected_reference_region`
    /:func:`_expected_pointer_region` returning ``None`` for a NAMED
    reference file that does not exist YET — a first route to it). The
    latter must leave any existing entry untouched, not erase it: D-2's
    own finding was that this path was reachable and untested.

    *intent* (gate r1 MAJOR-1): same shape as
    :func:`_write_compile_record_entry`'s own — registered via
    :func:`intents.add_step` right before whichever real mutation below
    is about to run, never for the two no-op returns above (nothing
    mutates there)."""
    try:
        key = compiled.region_key(host_path, target, region_kind)
        slug = host_slug(home, host_path, scope_kind=scope_kind)
        step_path = compiled.compiled_record_path(home, slug)
        if delete:
            intents.add_step(intent, step_path)
            return compiled.delete_entry(home, slug, key)
        if expected is None:
            return None
        intents.add_step(intent, step_path)
        host_label = "(user scope — ~/.claude)" if scope_kind == "user" else str(host_path)
        return compiled.write_entry(
            home,
            slug,
            key,
            region=region_kind,
            sha256=compiled.sha256_hex(expected),
            based_on_sha256=observed_hash,
            nbytes=len(expected),
            by=by,
            host=host_label,
            mode=mode,
        )
    except (OSError, UnicodeDecodeError, compiled.CompiledRecordError, CompileError):
        if strict:
            raise
        # Defensive only, matching `_write_compile_record_entry` (never
        # let record bookkeeping break a resolution that would
        # otherwise succeed).
        return None


def _expected_reference_region(
    spec: TargetSpec, routed_record: Record, ref_path: Path
) -> bytes | None:
    """REC7: predict :func:`compilers.compile_reference`'s final bytes
    for THIS write, without writing — calls the SAME pure piece
    (``compilers._reference_block``) ``compile_reference`` itself
    calls, over the file's CURRENT (pre-write) text, so prediction and
    the real write independently compute from identical inputs and
    cannot drift. ``routed_record`` must be the record AS RESOLVED (its
    ``routing.routed_at`` already set) — ``_reference_block`` reads
    that field, so predicting from the pre-resolve record would drift
    on the ``day`` heading whenever the wall-clock date has since
    ticked over (a real, if narrow, race the pre-resolve record cannot
    close)."""
    if ref_path.name == FORBIDDEN_REFERENCE_BASENAME:
        return None
    if spec.ref_name is not None:
        if not ref_path.is_file():
            return None
        text = ref_path.read_text(encoding="utf-8")
    else:
        text = ref_path.read_text(encoding="utf-8") if ref_path.is_file() else _LEARNINGS_HEADER
    if routed_record.id in text:
        return text.encode("utf-8")
    block = _reference_block(routed_record)
    new_text = text.rstrip("\n") + "\n\n" + block + "\n"
    return new_text.encode("utf-8")


def _expected_pointer_region(spec: TargetSpec, reference_path: Path) -> bytes | None:
    """REC7: predict :func:`compilers.apply_pointer`'s final bytes for
    the pointer surface without writing — mirrors its own idempotence
    leg (``surface_names_target``) and pure block arithmetic
    (``compile_pointer_text``) exactly, over the surface's CURRENT
    text, then slices out just the pointer region the same way
    :func:`compiled.region_bytes` does for the real write (the pointer
    region is NOT the whole surface file, unlike ``reference``/
    ``script``)."""
    surface = spec.pointer_surface
    if surface is None or not surface.is_file():
        return None  # apply_pointer creates an absent surface; nothing to predict pre-write
    original_text = surface.read_text(encoding="utf-8")
    if surface_names_target(surface, reference_path):
        return compiled.region_bytes(original_text, "pointer")
    token = pointer_token(surface, reference_path)
    line = pointer_line(token, POINTER_LABELS[spec.scope_kind])
    new_text, _bootstrapped = compile_pointer_text(original_text, line)
    return compiled.region_bytes(new_text, "pointer")


def _observe_retirement_region(retire: _Retirement) -> str | None:
    """The retirement-side twin of :func:`_observe_region_hash`, read at
    the SAME pre-mutation point as the retirement preflight itself
    (before ``resolve_record``/``supersede_record`` runs) — ``None`` when
    this retirement has no doc-target spec (a hook removal, or nothing to
    retire)."""
    if retire.spec is None:
        return None
    return _observe_region_hash(retire.spec)


def _write_retirement_compile_record(
    home: Path,
    retire: _Retirement,
    observed_hash: str | None,
    *,
    by: str,
    warnings: list[str],
    skip_target: Path | None = None,
    intent: "intents.Intent | None" = None,
    receipt_retries: dict[Path, _CompileReceiptRetry] | None = None,
) -> Path | None:
    """The retirement-side twin of :func:`_write_compile_record_entry`.

    A retirement's own host phase (:func:`_retirement_host_phase`)
    REWRITES its doc target's managed region (the retiring record's
    entry drops out) — when that target differs from the caller's own
    (``skip_target``), the compile record has no other way to learn the
    file changed, and the NEXT ``check_dirty=True`` resolve against it
    would misread the retirement's own repair as a hand edit it never
    made (found live: ``graduate`` regenerating a shared skill-md file
    left the record pointing at the pre-graduation region, and the very
    next ``supersede`` against that same file refused with ``edited``).
    Skipped, like the host write itself, when the retirement's target IS
    ``skip_target`` — one compile, one record entry, never two racing
    writes for the same key."""
    if retire.spec is None or retire.spec.target is None:
        return None
    if skip_target is not None and retire.spec.target == skip_target:
        return None
    return _write_compile_record_entry(
        home, retire.spec, observed_hash, by=by, intent=intent, warnings=warnings,
        receipt_retries=receipt_retries,
    )


def _ledger_write(home: Path, *, earlier_commits: list[str] | None = None):
    """THE ledger critical section: hold :func:`gitops.commit_lock` from a
    verb's first ledger mutation through its commit (audit 2026-07-16
    round 3; see the ``gitops`` module docstring for the probe that fixed
    this scope).

    It must open before the first mutation, not at ``commit()``:
    ``resolve_record`` ``git mv``s (staging a rename instantly) and
    rewrites record files in the worktree, and a racing producer entering
    ``pull --rebase --autostash`` in that window stashes both away — probed
    to leave the record in pending/ AND resolved/ at once, exit 0, `git
    status` clean.

    **U-hostmode §4.5b widens the CLOSE.** It used to close at the ledger
    commit; it now stays open through the compile-record's pre-flight
    OBSERVATION (before ``resolve_record``), the record WRITE (riding
    this same commit, REC9), and — nested with :func:`gitops.host_lock`
    — the HOST write itself, because a concurrent producer's ledger
    commit landing in that window would make ``_compile_set`` re-read a
    record set our own expectation did not account for, and the next
    route would misread the result as a hand edit (§4.5b's defect trace).
    The push still sits OUTSIDE both locks — the reason the whole-verb
    decorator was retired in round 3 (a wedged remote blocking every
    other producer) does not apply to the compile/host-write span, which
    is local file I/O plus one local ``git commit``, no network.

    Re-entrant, so a verb may hold it across helpers that take it again.

    S-62 (§7.2a.5(1)): promoted to a thin delegate onto the shared
    ledger-write wrapper, :func:`intents.ledger_write` — every one of
    this name's ~25 call sites across this module converts with this
    ONE edit, and the wrapper's own recover-or-refuse check runs on
    whichever of them is the OUTERMOST acquisition (§7.2a.5(2)). The
    name stays (both here and in ``tests/test_lock_invariant.py``'s
    ``_LOCKS``) — a callee's lock never discharges a caller's
    obligation, and every existing ``with _ledger_write(home):`` site
    is a bare ``Name`` the walker must keep recognising.

    ``earlier_commits`` (§7.2a.5(4), MAJOR-1): threaded straight through
    to :func:`intents.ledger_write` -- see its own docstring. Only
    ``recompile``'s multi-span loop passes it; every other call site
    keeps the default."""
    return intents.ledger_write(home, earlier_commits=earlier_commits)


def _by_trailer(by: str | None) -> str | None:
    """Fold r1 (F3, U3's own ruling): validates *by* against the SAME
    closed set `route`/`revise` already enforce at their own call sites
    (``ROUTING_BY_VALUES``), and renders it as ``By: <actor>`` — its own
    commit-body PARAGRAPH, git trailer semantics. Returns ``None`` when
    *by* is ``None`` — every pre-existing single-verb commit body stays
    byte-identical to before this fold (no trailer paragraph at all)."""
    if by is None:
        return None
    if by not in ROUTING_BY_VALUES:
        raise VerbError(f"by must be one of {sorted(ROUTING_BY_VALUES)}, got {by!r}")
    return f"By: {by}"


def _body_with_by_trailer(
    body: str | None,
    by: str | None,
    execution: execution_evidence.ExecutionRef | None = None,
) -> str | None:
    """Appends :func:`_by_trailer`'s result to *body* as its OWN FINAL
    paragraph — a blank line always separates it from whatever *body*
    already was, so a ``--note`` whose own last line already looks
    trailer-shaped (``Key: value``) can never merge into the ``By:``
    block: git's trailer scan stops at the first paragraph break
    scanning up from the end, and the blank line here always puts one
    between the two (gate-u3-r1.md F3(b))."""
    if execution is not None:
        # The delegated runner, not a model-controlled sheet field, owns
        # execution attribution. Existing ``by`` state/proposal semantics
        # stay separate; the commit evidence names the actual runner.
        _by_trailer(by)  # retain the verb's existing by-value refusal
        return execution_evidence.append_trailers(body, execution)
    trailer = _by_trailer(by)
    if trailer is None:
        return body
    if body is None or not body.strip():
        return trailer
    return f"{body.rstrip()}\n\n{trailer}"


def _stage_and_commit(
    home: Path,
    touched: list[Path],
    message: str,
    note: str | None,
) -> tuple[list[Path], str]:
    """Stage → pinned commit. **Callers must already hold**
    :func:`_ledger_write` (it is re-entrant, and taken here too so a future
    caller that forgets still gets the commit half).

    ``paths=touched`` — NOT ``paths=staged``: :func:`gitops.stage` returns
    only paths that still EXIST, but a resolution's touched list also names
    the ``git mv``-ed old path, which must ride the pathspec or the commit
    splits the rename in half (see :func:`gitops.known_paths`, which
    filters the list git cannot match).

    S-62: this nested take converts too (§7.2a.5(1) names it
    explicitly) — on the common path it is a pass-through (the caller
    already holds the lock), so this changes nothing observable; it
    matters only for a caller that forgot :func:`_ledger_write`, which
    now gets the SAME recover-or-refuse check rather than a bare lock."""
    with intents.ledger_write(home) as recovered:
        intents.announce_recovered(recovered)
        return _commit_ledger(home, touched, message, note)


def _commit_ledger(
    home: Path, touched: list[Path], message: str, note: str | None = None
) -> tuple[list[Path], str]:
    """Stage → pinned commit, INSIDE the caller's :func:`_ledger_write` —
    now the thin `verbs` face of :func:`gitops.stage_and_commit` (audit
    2026-09-02 sprint-1 M-O). The try/except this docstring used to
    describe moved there verbatim; what stays HERE is `_commit_ledger`'s
    own contract — the ``(staged, sha)`` tuple every one of its call
    sites unpacks, which :func:`gitops.stage_and_commit` (pinned to
    return only ``str | None``) does not itself carry.

    Everything this function does is post-mutation by construction — the
    caller has already run ``resolve_record`` (a ``git mv`` + a record
    rewrite) — and by the time control reaches HERE, any earlier
    ``GitOpsError`` from a ledger_ops mutation (e.g. ``_remove_file``) has
    already been caught and converted by THAT call's own caller (see
    ``_remove_file``'s docstring). So a ``GitOpsError`` from
    ``stage``/``commit`` means the ledger is mutated and the commit did
    not land — that is :class:`gitops.HalfWrittenError`, which
    :func:`gitops.stage_and_commit` now raises directly (audit
    2026-07-16 round 7 BLOCKER 2; the gitops docstring already said
    "that is the verb's fact to state, not this module's", and the verb
    used to state the opposite fact unconditionally — the seam function
    inherits that same posture, not a new one).

    Fold r1 MINOR 1: ``staged`` is the same existence-filter
    :func:`gitops.stage` itself applies (``[p for p in touched if
    p.exists()]``) — computed here directly rather than by calling
    ``gitops.stage`` a second time, since :func:`gitops.stage_and_commit`
    below already stages every one of ``touched`` for real. Two ``git
    add`` calls for the same paths were harmless (idempotent) but
    redundant."""
    staged = [p for p in touched if p.exists()]
    sha = gitops.stage_and_commit(home, touched, message, note)
    if sha is None:
        # D-3 (code-gate r2 fold on this lane): an `assert` here is
        # STRIPPED under `python -O` (D-3's own finding, applied
        # verbatim to this guard's Fold r1 version, matching the same
        # fix at verbs.py's own ~:4026 and settings.py's
        # NoConfigRungError) -- an explicit raise stays load-bearing
        # regardless of interpreter flags. Provably unreachable in
        # practice: `allow_empty` defaults False, and `_commit_ledger`
        # never passes `allow_empty=True`, so `gitops.stage_and_commit`
        # cannot return `None` here unless that changes.
        raise VerbError(
            "internal invariant violated: stage_and_commit returned "
            f"None without allow_empty=True (commit {message!r})"
        )
    return staged, sha


def _push_ledger(home: Path, no_push: bool) -> gitops.PushResult | None:
    """The ledger push — OUTSIDE the commit lock (no index involvement)
    and behind the no-remote guard (audit 2026-07-16 MAJOR E: seven verbs
    still called ``push_with_retry`` unguarded, so on a remote-less ledger
    — the state doc 13 §7.1 step 5 creates on purpose — every one of them
    exited 3 with a false "PUSH FAILED" over a perfect commit)."""
    return None if no_push else gitops.push_pending(home)


def _parse_dest(dest: str) -> tuple[str, str | None]:
    """Parse an explicit ``--dest`` value. Returns (destination,
    qualifier) — ``reference:<file>`` names an existing references file
    (08 §1 References-compiler pin), ``new-skill:<name>`` names the skill
    to scaffold (08 §8.1 — the name slot is the human's call), and (A2
    §4.1) ``claude-md:local`` / ``claude-md:rules:<topic>`` carry the
    ``variant`` a bare ``--dest`` selects — ``"local"`` / ``"rules:
    <topic>"`` in the qualifier slot, decoded at
    :func:`_resolve_target`."""
    if dest.startswith("reference:"):
        name = dest.split(":", 1)[1]
        if not name:
            raise SheetLineError("reference:<file> needs a file name")
        return "reference", name
    if dest.startswith("new-skill:"):
        name = dest.split(":", 1)[1]
        try:
            return "new-skill", validate_skill_name(name)
        except SkillScaffoldError as exc:
            raise SheetLineError(str(exc)) from exc
    if dest.startswith("claude-md:"):
        qualifier = dest[len("claude-md:") :]
        if qualifier == "local":
            return "claude-md", "local"
        if qualifier.startswith("rules:"):
            topic = qualifier[len("rules:") :]
            if not topic:
                raise SheetLineError(
                    "claude-md:rules:<topic> needs a topic — "
                    "claude-md:rules:<topic-slug>"
                )
            try:
                validate_skill_name(topic)
            except SkillScaffoldError as exc:
                # Y-9 (A2 §4.1 obligation): a rules topic slug error must
                # name "rules topic", never validate_skill_name's own
                # "new-skill name … must be kebab-case" — that misnames
                # what the user got wrong (it names a rules file, not a
                # skill).
                raise SheetLineError(
                    f"rules topic {topic!r} must be kebab-case "
                    "([a-z0-9-], starting alphanumeric) — it names the "
                    "rules file"
                ) from exc
            return "claude-md", f"rules:{topic}"
        raise SheetLineError(
            f"claude-md qualifier {qualifier!r} not recognized — use "
            "claude-md:local or claude-md:rules:<topic>"
        )
    if dest not in PROPOSAL_DESTINATIONS:
        raise SheetLineError(
            f"--dest must be one of {list(PROPOSAL_DESTINATIONS)} "
            f"(or reference:<file> / new-skill:<name> / claude-md:local / "
            f"claude-md:rules:<topic>), got {dest!r}"
        )
    return dest, None


def sheet_rules_paths_problem(dest: object, rules_paths: object) -> str | None:
    """U3b (S-72): what is wrong with a sheet line's own ``rules_paths``,
    or `None` -- the SAME shape rule an analyst proposal's globs meet
    (`ledger_ops._validate_rules_fields`) plus the glob translation the
    gate procedure uses (`ledger_ops._compile_glob_pattern`), reused, not
    copied. Only an explicit ``claude-md:rules:<topic>`` takes globs."""
    if not isinstance(dest, str) or not dest.startswith("claude-md:rules:"):
        return "rules_paths only go with dest: claude-md:rules:<topic>"
    topic = dest[len("claude-md:rules:"):]
    try:
        _validate_rules_fields({
            "destination": "claude-md", "variant": "rules",
            "rules_topic": topic, "rules_paths": rules_paths,
        })
        for pattern in rules_paths:  # type: ignore[union-attr] -- shape checked above
            _compile_glob_pattern(pattern)
    except ProposalError as exc:
        return str(exc)
    if os.name == "nt" and (problem := _windows_globs_problem(rules_paths)):  # type: ignore[arg-type]
        return problem
    return None


def _windows_globs_problem(patterns: Iterable[str]) -> str | None:
    """Windows only: a ``rules_paths`` glob must be relative, with forward
    slashes, no drive, no leading separator and no ``..`` part. Python's
    glob on Windows reads a backslash as a separator and joins a rooted
    pattern onto the drive, so such a glob could be probed outside the
    tree and then written into ``paths:``, where Claude Code reads ``\\``
    as an escape and the rule never fires."""
    from pathlib import PureWindowsPath

    bad = []
    for pattern in patterns:
        native = PureWindowsPath(pattern)
        if ("\\" in pattern or native.drive or native.root or pattern.startswith("~")
                or ".." in pattern.split("/")):
            bad.append(pattern)
    if not bad:
        return None
    return (
        f"rules_paths pattern(s) {', '.join(repr(p) for p in bad)} are not relative "
        "forward-slash globs -- write each relative to the project or user tree, "
        "with '/' between parts, no drive, no leading '/' and no '..' (e.g. src/*.py)"
    )


@dataclass(frozen=True)
class _Destination:
    """A2 §4.4A — the route-time INPUT seam. What a route resolves to,
    structured: ``ref_name`` is the pre-A2 qualifier slot (``reference:``
    file name, ``new-skill:`` name, or an undecoded claude-md qualifier
    string from a bare ``--dest``); ``variant``/``rules_topic``/
    ``rules_paths`` are the A2 fields, sourced from a proposal's own
    keys on the proposal branch. Both branches carry all fields — the
    proposal branch used to return ``data["destination"], None``,
    silently dropping variant/rules_topic/rules_paths (the misroute
    hazard §4.4 names)."""

    destination: str
    ref_name: str | None = None
    variant: str | None = None
    rules_topic: str | None = None
    rules_paths: list[str] | None = None
    #: Set by :func:`_inherit_rules_paths` when ``rules_paths`` came from
    #: the record this one supersedes (that record's id).
    rules_paths_from: str | None = None


def _inherit_rules_paths(
    home: Path, record: Record, dest: _Destination, bucket_dir: Path
) -> _Destination:
    """A rules route of a record that SUPERSEDES a record routed to the
    SAME rules topic (same scope) inherits that record's ``rules_paths``
    when the route names none of its own (no sheet/``--rules-path`` globs,
    no proposal globs). Without this, the replacement was compiled as an
    UNPATHED lesson, and the compiler's absorbing rule (union with
    "always" is "always") rewrote the whole topic file's ``paths:``
    frontmatter away -- the file then loaded unconditionally instead of
    only for the files it names (live, 2026-10-03, ``gtk-user-css``).

    Anything that does not fit returns *dest* unchanged: no predecessor, an
    unreadable one, a different scope, a non-rules or different-topic
    routing, or a predecessor that was itself unpathed. The inherited
    globs are the predecessor's STORED routing block, so a chain of
    supersessions carries them forward."""
    if dest.rules_paths or dest.destination != "claude-md" or not record.supersedes:
        return dest
    variant, topic = dest.variant, dest.rules_topic
    if variant is None and dest.ref_name is not None:
        try:
            variant, topic = _decode_claude_md_qualifier(dest.ref_name)
        except SheetLineError:
            return dest
    if variant != "rules" or topic is None:
        return dest
    own = record.routing or {}
    if (
        own.get("variant") == "rules"
        and own.get("rules_topic") == topic
        and own.get("rules_paths")
    ):
        # a reroute onto the topic the record already sits in keeps the
        # globs it already has -- never swaps them for its predecessor's
        return replace(dest, rules_paths=list(own["rules_paths"]))
    try:
        old_path = find_record_path(home, record.supersedes)
        old = read_record_or_refuse(old_path)
    except (LedgerOpsError, VerbError, *ledger_ops.UNREADABLE_RECORD_ERRORS):
        return dest
    if old_path.parent.parent != bucket_dir:
        return dest  # another project's (or scope's) bucket: its globs are not ours
    old_routing = old.routing or {}
    old_paths = old_routing.get("rules_paths")
    if (
        old.scope != record.scope
        or old_routing.get("destination") != "claude-md"
        or old_routing.get("variant") != "rules"
        or old_routing.get("rules_topic") != topic
        or not isinstance(old_paths, list)
        or not old_paths
    ):
        return dest
    return replace(dest, rules_paths=list(old_paths), rules_paths_from=old.id)


def _abort_if_unscopes_rules_file(
    spec: "TargetSpec", record_id: str, *, allow_unpathed: bool
) -> None:
    """Refuses a rules route that would turn a PATH-SCOPED topic file into
    an unscoped one. The compiler's absorbing rule makes ANY routed lesson
    without ``rules_paths`` widen the file's ``paths:`` to nothing (loaded
    at launch, every session) -- it used to do so with one stderr note
    after the commit. Exact, not heuristic: the file on disk carries a
    non-empty ``paths:`` and this route supplies no globs, so the union
    is empty. ``--allow-unpathed`` is the deliberate way through."""
    if (
        allow_unpathed
        or spec.variant != "rules"
        or spec.rules_paths
        or spec.target is None
        or not spec.target.is_file()
    ):
        return
    try:
        existing = read_paths_frontmatter(spec.target.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return
    if existing:
        raise VerbError(
            f"route {record_id}: {spec.target} is path-scoped (paths: "
            f"{list(existing)}) and this lesson carries no rules_paths -- "
            "routing it would make the whole file load unconditionally. "
            "Give it globs (`rules_paths` on a sheet line, --rules-path GLOB "
            "on the CLI), supersede a record that has them, or (CLI only) "
            "pass --allow-unpathed to unscope the file deliberately"
        )


def _abort_if_loaded_text_cut(record: Record, destination: str) -> None:
    """Refuses a route whose lesson would head into a managed line with a
    multi-line Trigger, Instruction or Fact (:func:`loaded_text_problem`).
    A :class:`SheetLineError`, so an agent's refusal is a ``bad-line`` and
    the steward is sent the line back to correct."""
    problem = loaded_text_problem(record, destination)
    if problem is not None:
        raise SheetLineError(problem)


def _resolve_destination(
    bucket_dir: Path, record_id: str, dest: str | None,
    rules_paths: list[str] | None = None,
) -> _Destination:
    """Destination for a route: ``--dest`` overrides; else the proposal
    sibling; neither → error.

    U-demand-user §3.2: an explicit ``--dest claude-md:rules:<topic>``
    inherits the proposal sibling's ``rules_paths`` — but ONLY when the
    sibling is schema-valid and names the SAME destination/variant/topic
    (a bare ``claude-md`` never inherits; a different topic never
    inherits). This is the review UI's only entrypoint (every route it
    issues carries an explicit ``--dest``), and closes D2: an explicit
    rules route silently dropping the human-reviewed globs. A missing,
    unparseable, or schema-invalid sibling never raises here — the read
    is guarded, not trusted (A6); it degrades to no inheritance, exactly
    like today's ``--dest`` branch with no sibling at all.

    U3b (S-72): *rules_paths*, when given, are the deciding agent's own
    globs from its sheet line, for an explicit ``claude-md:rules:<topic>``
    only; they win over the sibling's (shape-checked by
    :func:`sheet_rules_paths_problem`; reachability is checked where every
    rules route's globs are, :func:`_resolve_rules_target`)."""
    if rules_paths is not None:
        problem = sheet_rules_paths_problem(dest, rules_paths)
        if problem is not None:
            raise SheetLineError(f"route {record_id}: {problem}")
    if dest is not None:
        destination, qualifier = _parse_dest(dest)
        if rules_paths is not None:
            return _Destination(destination, qualifier, rules_paths=list(rules_paths))
        if (
            destination == "claude-md"
            and qualifier is not None
            and qualifier.startswith("rules:")
        ):
            topic = qualifier[len("rules:") :]
            sibling_path = bucket_dir / "proposals" / f"{record_id}.yaml"
            if proposal_file_exists(sibling_path):
                try:
                    sibling = read_proposal(sibling_path)
                    validate_proposal(sibling)
                except ProposalError:
                    sibling = None
                if (
                    sibling is not None
                    and sibling.get("destination") == "claude-md"
                    and sibling.get("variant") == "rules"
                    and sibling.get("rules_topic") == topic
                ):
                    rules_paths = sibling.get("rules_paths")
        return _Destination(destination, qualifier, rules_paths=rules_paths)
    proposal_path = bucket_dir / "proposals" / f"{record_id}.yaml"
    if not proposal_file_exists(proposal_path):
        raise NoProposalError(
            f"{NO_PROPOSAL_MARKER} {record_id} — pass --dest or run review"
        )
    data = read_proposal(proposal_path)
    validate_proposal(data)
    return _Destination(
        data["destination"],
        None,
        data.get("variant"),
        data.get("rules_topic"),
        data.get("rules_paths"),
    )


def _routed_to(
    bucket_dirs: list[Path],
    destination: str,
    *,
    scope_pred=None,
    exclude: frozenset[str] | set[str] = frozenset(),
    variant: str | None = None,
    rules_topic: str | None = None,
) -> list[Record]:
    """Resolved records routed to ``destination`` — the compile set.

    A2 §4.5A: ``variant``/``rules_topic`` partition the set so a rules
    topic file, a ``local`` file, and plain ``claude-md`` never
    cross-contaminate — in EITHER direction. Because ``routing.destination``
    stays ``"claude-md"`` for every rules/local record (R-2), the default
    ``variant=None`` here means "no variant on the record" (a record
    whose routing carries no ``variant`` key, i.e. every plain-claude-md
    / skill-md / new-skill record already routed pre-A2) — the byte-
    identical, P-A6 default. A caller resolving a specific topic passes
    ``variant="rules", rules_topic=<topic>``; a ``local`` target passes
    ``variant="local"``."""
    out: list[Record] = []
    for bdir in bucket_dirs:
        resolved = bdir / "resolved"
        if not resolved.is_dir():
            continue
        for path in sorted(resolved.glob("lrn-*.md")):
            try:
                record = Record.from_path(path)
            except ledger_ops.UNREADABLE_RECORD_ERRORS:
                # unparseable resolved file: never a compile input -- incl.
                # frontmatter that is not YAML at all (N9, 2026-09-26)
                continue
            if record.id in exclude or record.status != "routed":
                continue
            routing = record.routing or {}
            if routing.get("destination") != destination:
                continue
            if routing.get("variant") != variant:
                continue
            if variant == "rules" and routing.get("rules_topic") != rules_topic:
                continue
            if scope_pred is not None and not scope_pred(record.scope):
                continue
            out.append(record)
    return out


def _all_bucket_dirs(home: Path) -> list[Path]:
    return [b.path for b in discover_buckets(home)]


@dataclass(frozen=True)
class _MarkerRemoval:
    before: fsops.FileVersion
    after: bytes
    real: Path
    retiring: str | None

    @property
    def region(self) -> bytes:
        # Like read_text(), with universal newlines, but from the exact
        # checked version, never a second read that could approve a save.
        text = self.before.data.decode().replace("\r\n", "\n").replace("\r", "\n")
        region = compiled.region_bytes(text, "managed")
        assert region is not None
        return region

    @property
    def markers_only(self) -> bool:
        return self.retiring is None


@dataclass(frozen=True)
class TargetSpec:
    """A pre-flighted compile target (doc 13 §4): where the canon lands,
    which HOST commits it (or not — U-hostmode), and how to gather the
    compile set.

    U-hostmode §4.1: ``host_repo`` is renamed ``host_path`` and is NEVER
    ``None`` after Phase 1 — user scope became a first-class PLAIN host
    (``~/.claude``, §4.8) rather than the sentinel this field used to
    carry for the old dotfiles-managed user flow. ``mode`` (``"git"`` |
    ``"plain"``)
    is the NEW field that carries the posture; no site may infer one from
    ``host_path`` (MODE9)."""

    destination: str  # skill-md | claude-md | reference | hook | new-skill
    scope_kind: str  # "skill" | "project" | "skill-root" | "user"
    bucket_dir: Path
    target: Path | None  # None for a default (created-on-demand) reference
    host_path: Path
    refs_dir: Path | None = None
    ref_name: str | None = None
    new_skill: str | None = None  # new-skill only: analyst-proposed, CLI-validated, human-confirmed (S-21)
    #: A2 §2.1/§4.3: the claude-md scope parameterization — ``None`` (the
    #: byte-identical P-A6 default), ``"rules"``, or ``"local"``. Only
    #: ever set when ``destination == "claude-md"``.
    variant: str | None = None
    rules_topic: str | None = None  # variant == "rules" only
    rules_paths: tuple[str, ...] | None = None  # variant == "rules" only
    #: A2 §5.1: True iff a zero-match/budget refusal was bypassed via
    #: ``--allow-empty-glob`` (the routing-metadata bypass record, test
    #: obligation §13 item 3). Kept for byte-compatibility with existing
    #: readers; U-glob §6.4's ``glob_bypass_reason`` is what the ledger
    #: actually reasons from.
    glob_bypass: bool = False
    #: U-glob §6.4: WHAT was bypassed — ``"zero-match"`` | ``"budget"`` |
    #: ``None``. Set only when ``glob_bypass`` is True.
    glob_bypass_reason: str | None = None
    #: The record id whose ``rules_paths`` this route INHERITED (the new
    #: record supersedes a record routed to the same rules topic and
    #: carries no globs of its own) -- written to the routing block as
    #: ``rules_paths_from`` so a reader can see where the globs came from.
    rules_paths_from: str | None = None
    #: U-pointer §3.4: the ALWAYS-loaded surface (SKILL.md / CLAUDE.md) a
    #: `reference` route must ALSO write a pointer into -- set only in
    #: `_resolve_target`'s reference branch; ``None`` for every other
    #: destination.
    pointer_surface: Path | None = None
    #: U-xscope §3.1(1): the SAME route-time/test override
    #: :func:`_resolve_target` accepted for a user-scope claude-md target
    #: (plain or ``rules``) -- carried on the spec so :func:`managed_target_for`
    #: can be called with the override that produced THIS spec's target,
    #: never re-derived from ``spec.target`` (a bare-target re-derivation
    #: would desync the moment either side's resolution logic changes).
    #: ``None`` for every non-user-scope spec.
    user_claude_md: Path | str | None = None
    #: U-hostmode §4.1: the ONE field that carries a host's posture.
    #: ``"git"`` (default; byte-identical to pre-unit behaviour) or
    #: ``"plain"``. Always set explicitly by every ``TargetSpec(...)``
    #: construction site via ``hosts.host_mode(home, host_path,
    #: registration=...)`` (S-82: the registration the write goes through) — the
    #: default here exists only so a stray positional-only construction
    #: fails LOUD elsewhere (a wrong host write) rather than crashing at
    #: import time; MODE9's AST sweep is what actually enforces "every
    #: site threads it".
    mode: str = "git"
    project_skill: project_skills.Binding | None = None
    marker_removal: _MarkerRemoval | None = None

    def __post_init__(self) -> None:
        # U-hostmode USER4: host_path is NEVER None after Phase 1 — the
        # root-cause fix for the retired `host_repo is None` overload
        # (§2.5a). A frozen dataclass's __post_init__ may still validate
        # (it just may not reassign a field via plain attribute set).
        if self.host_path is None:
            raise TypeError(
                "TargetSpec.host_path must never be None (U-hostmode "
                "USER4) — user scope now carries a real plain host path"
            )


def _gate_host(home: Path, path: Path | str, kind: str) -> Path:
    """PREFLIGHT the host itself (audit 2026-07-16 MAJOR 5b/6): registered
    is not the same as sound. hosts.yaml is data — a hand edit, or a repo
    that MOVED since registration, can name a path that does not exist, is
    not a git repo, or IS the ledger home. Unchecked, the old code sailed
    past preflight (``target.is_file()`` is False for a vanished host, so
    even the dirty check was skipped), COMMITTED THE LEDGER, and only then
    failed at ``write_text`` — drift with no repair, or canon written
    outside any repo. This raises before any commit."""
    try:
        return validate_host_path(home, path, kind)
    except HostsError as exc:
        # S-71: a host that moved, lost its marker, is not a repo, or IS
        # the ledger — only a person can re-point it.
        raise NeedsPerson(str(exc)) from exc


def _hosts_unreadable(exc: HostsError) -> NeedsPerson:
    """The one refusal for a ``hosts.yaml`` a sheet verb cannot read (S-71:
    only a person can fix the registry, so kind ``needs-person``)."""
    return NeedsPerson(
        f"hosts.yaml cannot be read — fix the host registry by hand: {exc}"
    )


def _load_hosts_or_refuse(home: Path):
    """``load_hosts`` for a route-time gate: a malformed ``hosts.yaml``
    refuses THIS item (S-71 kind ``needs-person``) instead of escaping
    ``batch._dispatch`` and ending the whole sheet. ``load_hosts`` itself
    is unchanged — serve, doctor, report and selfcheck rely on its
    ``HostsError``."""
    try:
        return load_hosts(home)
    except HostsError as exc:
        raise _hosts_unreadable(exc) from exc


def _hosts_skill_dir(home: Path, name: str) -> tuple[Path, Path]:
    """(skills_root, host skill dir) via the registry — HostsError →
    VerbError. The root is gate-validated (MAJOR 6: a typo'd
    ``skills_root`` must never reach a compiler)."""
    hosts = _load_hosts_or_refuse(home)
    if hosts.skills_root is None:
        # S-71: the same sentence `skill_dir_for` raises for this case,
        # raised here with its kind — no skills root on this machine means
        # a skill destination cannot take the lesson; another might.
        raise DestinationUnavailable(
            "no skills root registered — self-learn host add <path> --skills-root"
        )
    try:
        skill_dir = skill_dir_for(hosts, name)
    except HostsError as exc:
        raise VerbError(str(exc)) from exc
    # `skill_dir_for` above raises HostsError when `hosts.skills_root is
    # None` (same immutable `hosts` object, no reassignment in between)
    # — provably not None here, but pyright cannot see across that
    # function-call boundary; the assert documents the invariant
    # instead of leaving a live false-positive.
    assert hosts.skills_root is not None
    return _gate_host(home, hosts.skills_root, "skills-root"), skill_dir


def _project_host_or_refuse(
    home: Path, bucket_dir: Path, project_path: Path | None = None
) -> Path:
    """The doc 13 Q2 gate: a project bucket compiles into its recorded
    host ONLY when that host is registered at route time AND that host is
    sound on disk. The refusal messages are pinned so the review card can
    show the one command that unblocks it — ``host add`` for a host that
    was never registered, ``host rebind`` for one whose repo moved (audit
    2026-07-16 MAJOR 5: the old refusal named ``host add /old/path``,
    which then refused because /old/path no longer exists — an impossible
    command)."""
    host = project_path if project_path is not None else bucket_project_path(bucket_dir)
    if host is None:
        raise NeedsPerson(
            f"project bucket {bucket_dir} has no meta.yaml — its project "
            "path is unknown; re-capture, or write meta.yaml by hand"
        )
    if not is_project_host(_load_hosts_or_refuse(home), host):
        raise NeedsPerson(f"host not registered — self-learn host add {host}")
    return _gate_host(home, host, "project")


def _decode_claude_md_qualifier(qualifier: str) -> tuple[str, str | None]:
    """A2 §4.4B: the ONE decode point for a bare ``--dest``'s claude-md
    qualifier (``_parse_dest``'s ``"local"`` / ``"rules:<topic>"``
    strings) into ``(variant, rules_topic)``. Both fresh-route paths —
    ``route`` (via ``_resolve_destination``'s ``--dest`` branch, which
    passes the qualifier through undecoded) and ``route_direct`` (which
    calls ``_parse_dest`` directly) — funnel through here because it
    lives INSIDE :func:`_resolve_target`'s claude-md branch, the single
    site both callers reach. A naive build that skips this decode
    silently resolves a bare ``--dest claude-md:rules:<topic>`` to plain
    ``~/.claude/CLAUDE.md`` (the misroute hazard §4.4 names)."""
    if qualifier == "local":
        return "local", None
    if qualifier.startswith("rules:"):
        return "rules", qualifier[len("rules:") :]
    raise SheetLineError(f"unrecognized claude-md qualifier {qualifier!r}")


def _user_rules_dir(user_claude_md_target: Path) -> Path:
    """§2.1: ``~/.claude/rules/`` sits beside ``~/.claude/CLAUDE.md`` —
    resolved off the SAME (possibly test-overridden) user target every
    other user-scope call site uses, never a second ``~/.claude`` guess."""
    return user_claude_md_target.parent / "rules"


def _project_rules_dir(host_repo: Path) -> Path:
    """§2.1: ``<host repo>/.claude/rules/``."""
    return host_repo / ".claude" / "rules"


def _glob_probe_budget_display(home: Path | str | None = None) -> str:
    """U-glob §7.4: the active reachability budget, formatted with
    ``:g`` so ``30.0`` renders ``30`` — resolved through the SAME
    `ledger.glob_probe_budget_s` registry entry
    :func:`ledger_ops._glob_probe_budget_s` itself reads (M-5, review
    2026-09-01), so the refusal text never disagrees with the probe
    that produced it. `home` defaults to :func:`resolve_home`."""
    value = ledger_ops._glob_probe_budget_s(home if home is not None else resolve_home())
    return f"{value:g}"


def managed_target_for(
    home: Path,
    bucket: Bucket,
    record: Record,
    *,
    user_claude_md: Path | str | None = None,
) -> Path | None:
    """U-xscope §3.1: the compiled canon file ONE record's routing
    resolves to — the SAME resolution :func:`_resolve_target` applies at
    route time, re-derived read-only from a resolved record's stored
    ``routing`` block. Single implementation, two callers:
    :func:`self_learn.selfcheck._target_for` delegates here for its
    read-only enumeration, and :func:`_compile_set` calls it per candidate
    record to detect a skill-md/new-skill target collision (below).

    Every live plugin under a registered skills root lays out
    ``plugins/<name>/skills/<name>/`` — so :func:`~self_learn.hosts.
    skill_dir_for`'s glob (the skill-md leg) and the new-skill formula
    ``<skills_root>/plugins/<name>/skills/<name>/SKILL.md`` (the new-skill
    leg) resolve to the SAME file for every one of them. A skill-md route
    and a new-skill route naming that skill therefore compile the SAME
    physical target from two different ``routing.destination`` values —
    comparing this function's output across both is how :func:`_compile_set`
    tells they must union rather than overwrite each other.

    ``user_claude_md`` threads the SAME test/route-time override
    :func:`_resolve_target` accepts for a user-scope claude-md target
    (plain or ``rules``) — never re-derived from anything on ``record`` or
    ``bucket``, which carry no memory of it. Re-deriving the default here
    would return ``~/.claude/CLAUDE.md`` for every override-based caller —
    every sandboxed test, and a real user-scope route — silently emptying
    every
    user-scope compile set (and, read-only, aiming selfcheck's checks at
    the operator's REAL file instead of the sandbox under test).

    Normalizes via ``.resolve()`` exactly once, here, on the return value
    — nothing downstream re-normalizes a value this function already
    returned. A caller comparing against a target NOT produced by this
    function (:func:`_compile_set`'s own ``spec.target``) must resolve it
    the same way at the comparison site.

    ``None`` = unresolvable (unregistered/missing host, or a scope this
    destination never routes) or a destination with no marker-bearing
    file at all (``reference``/``hook``)."""
    destination = (record.routing or {}).get("destination")
    if destination == "skill-md" and bucket.scope == "skill":
        try:
            # A tracked entry can vanish while the private file still
            # carries several live records. Include them all during cleanup.
            skill = project_skills.resolve(home, bucket.name, removal=True)
            if skill is not None:
                return skill.target
            return (skill_dir_for(load_hosts(home), bucket.name) / "SKILL.md").resolve()
        except HostsError:
            return None
    if destination == "new-skill":
        name = (record.routing or {}).get("new_skill")
        try:
            root = load_hosts(home).skills_root
        except HostsError:
            return None
        if not name or root is None:
            return None
        return (root / "plugins" / name / "skills" / name / "SKILL.md").resolve()
    if destination == "claude-md":
        routing = record.routing or {}
        variant = routing.get("variant")
        if variant == "local":
            host = bucket_project_path(bucket.path)
            return None if host is None else (Path(host) / "CLAUDE.local.md").resolve()
        if variant == "rules":
            topic = routing.get("rules_topic")
            if not topic:
                return None
            if record.scope == "user":
                base = (
                    Path(user_claude_md).expanduser() if user_claude_md is not None
                    else names.user_claude_file(Path(DEFAULT_USER_CLAUDE_MD))
                )
                return (_user_rules_dir(base) / f"{topic}.md").resolve()
            if record.scope == "project":
                host = bucket_project_path(bucket.path)
                return (
                    None
                    if host is None
                    else (_project_rules_dir(Path(host)) / f"{topic}.md").resolve()
                )
            return None  # skill-scope rules: deferred (§9), never routed
        if record.scope == "user":
            target = (
                Path(user_claude_md).expanduser() if user_claude_md is not None
                else names.user_claude_file(Path(DEFAULT_USER_CLAUDE_MD))
            )
            return target.resolve()
        if record.scope == "project":
            host = bucket_project_path(bucket.path)
            return None if host is None else (Path(host) / "CLAUDE.md").resolve()
        root = load_hosts(home).skills_root  # skill-scoped claude-md
        return None if root is None else (root / "CLAUDE.md").resolve()
    return None  # reference/hook: no managed markers


def _user_reachability_roots(home: Path, user_claude_md_target: Path) -> tuple[Path, ...]:
    """U-glob §4.1: the anchored-probe root set for a USER-scope glob —
    ``$HOME`` (derived from the already-overridable user CLAUDE.md
    target's ``.parent.parent``, NEVER ``Path.home()``, so every
    existing test that overrides ``user_claude_md`` also relocates the
    root set with no second override handle invented) plus any
    registered project host or ``skills_root`` that sits OUTSIDE
    ``$HOME`` (M4: the registered hosts alone would refuse the only live
    pathed user rule on this host). De-duplicated, ``$HOME`` first, the
    remainder sorted. ``HostsError`` is not fatal here — it yields just
    ``($HOME,)``, exactly like a missing ``hosts.yaml``."""
    home_root = user_claude_md_target.parent.parent
    try:
        hosts = load_hosts(home)
    except HostsError:
        return (home_root,)
    candidates = list(hosts.projects)
    if hosts.skills_root is not None:
        candidates.append(hosts.skills_root)
    home_resolved = home_root.resolve()
    extra: dict[str, Path] = {}
    for candidate in candidates:
        try:
            candidate_resolved = candidate.resolve()
        except OSError:
            candidate_resolved = candidate
        if candidate_resolved == home_resolved or home_resolved in candidate_resolved.parents:
            continue
        extra.setdefault(str(candidate_resolved), candidate_resolved)
    remainder = sorted(extra.values(), key=str)
    return (home_root, *remainder)


def _validate_rules_globs(
    roots: tuple[Path, ...], patterns: tuple[str, ...], allow_empty_glob: bool
) -> str | None:
    """U-glob §6.2: scope-general per-pattern reachability check — the
    ANCHORED PROBE (:func:`ledger_ops.glob_reaches`) against `roots`,
    never a bare ``glob.glob`` pointed at a root (which does not
    terminate against a ``$HOME``-scale tree, measured M1-M3).

    Returns ``None`` when every pattern reached (``"match"``); when at
    least one pattern did NOT reach and ``allow_empty_glob`` was passed,
    returns the bypass reason — ``"zero-match"`` (more actionable, and
    wins when both kinds are present, §6.2/§7.5) or ``"budget"``.
    Raises :class:`VerbError` naming every dead/undecided pattern
    otherwise (P-A7: a rule-level "did any match?" would pass a partial
    failure — this refuses per pattern, and both failure kinds are
    collected before either raising or bypassing)."""
    dead: list[str] = []
    undecided: list[str] = []
    for pattern in patterns:
        verdict = glob_reaches(roots, pattern)
        if verdict == "none":
            dead.append(pattern)
        elif verdict == "budget":
            undecided.append(pattern)
    if not dead and not undecided:
        return None
    if allow_empty_glob:
        return "zero-match" if dead else "budget"
    roots_str = ", ".join(str(r) for r in roots)
    messages: list[str] = []
    if dead:
        listed = ", ".join(repr(p) for p in dead)
        messages.append(
            f"rules_paths pattern(s) match nothing under {roots_str}: {listed} — "
            "a rule with a non-matching pattern never fires; fix the "
            "pattern(s), or pass --allow-empty-glob to route unverified "
            "(the write-the-rule-before-the-files case)"
        )
    if undecided:
        listed = ", ".join(repr(p) for p in undecided)
        budget = _glob_probe_budget_display()
        messages.append(
            f"rules_paths pattern(s) could not be checked within the "
            f"{budget}s reachability budget under {roots_str}: {listed} — "
            "self-learn refuses rather than route a glob it could not "
            "verify; anchor the pattern with a literal directory segment "
            "(e.g. '**/<dir>/...'), raise SELF_LEARN_GLOB_PROBE_BUDGET_S, "
            "or pass --allow-empty-glob to route unverified"
        )
    # S-71: a pattern that matches nothing is this destination failing for
    # this lesson (another destination, or another pattern, might work); a
    # probe that ran out of time is the machine's budget, which only a
    # person changes. When both are present the zero-match reading wins,
    # the same order the bypass reason above uses.
    if dead:
        raise DestinationUnavailable(" ... and ".join(messages))
    raise NeedsPerson(" ... and ".join(messages))


def _resolve_local_target(
    home: Path,
    bucket_dir: Path,
    scope: str,
    project_path: Path | None,
    *,
    check_dirty: bool,
) -> TargetSpec:
    """A2 §6: ``CLAUDE.local.md`` — project scope ONLY, via a POSITIVE
    guard (never the ``else``-fallthrough discipline §9 forbids), and
    gitignore-verified (P-A3, the privacy guard) before it is ever routed
    into."""
    if scope != "project":
        raise SheetLineError(
            "CLAUDE.local.md exists only per project — route to project "
            "scope, or use claude-md/rules"
        )
    host = _project_host_or_refuse(home, bucket_dir, project_path)
    target = host / "CLAUDE.local.md"
    mode = host_mode(home, host, registration="project")
    # N-4 (code gate r3 fold): ONE `TargetSpec` for both the check_dirty
    # and no-check_dirty legs — r1/r2 built it twice, byte-identically,
    # once inside the `if check_dirty:` branch and once again as the
    # bare fallthrough return; the only difference was whether
    # `_abort_if_unsound` ran on the way out.
    spec = TargetSpec(
        "claude-md", "project", bucket_dir, target, host, variant="local", mode=mode
    )
    if check_dirty:
        # U-hostmode PLAIN9/§4.11: check_ignore is a GIT-tracking privacy
        # guard (P-A3), skipped for plain and unchanged (still refusing)
        # for git. Its old premise for skipping -- "a plain host tracks
        # NOTHING" -- stopped being true once plain hosts were git repos;
        # a plain host's target is now held by the plain-host write guard
        # (`_refuse_unsafe_plain_write`, run by `_resolve_target`), which
        # also writes the ignore line this check could only demand.
        if mode == "git" and not gitops.check_ignore(host, target):
            raise DestinationUnavailable(
                f"{target} is not gitignored in {host} — add "
                "`CLAUDE.local.md` to .gitignore, then re-route (routing "
                "a personal lesson into a tracked file publishes it to "
                "the team)"
            )
        _abort_if_unsound(home, host, mode, target, "managed", scope_kind="project", spec=spec)
    return spec


def _resolve_rules_target(
    home: Path,
    bucket_dir: Path,
    scope: str,
    rules_topic: str | None,
    rules_paths: list[str] | tuple[str, ...] | None,
    *,
    user_claude_md: Path | str | None,
    project_path: Path | None,
    check_dirty: bool,
    allow_empty_glob: bool,
) -> TargetSpec:
    """A2 §2.1/§9: ``rules:<topic>`` — user or project scope only.
    Skill scope is the P-A13 deferral, raised via a POSITIVE guard (the
    same anti-fallthrough discipline as :func:`_resolve_local_target`) —
    never the unguarded ``claude-md`` ``else`` this replaces for the
    rules case."""
    if rules_topic is None:
        raise SheetLineError(
            "a rules route needs a topic — claude-md:rules:<topic>"
        )
    if scope not in ("user", "project"):
        raise SheetLineError(
            f"claude-md:rules:{rules_topic} is not available for scope "
            f"{scope!r} yet — plugin-shipped rules is an unresolved "
            "documentation gap (P-A13); route to user or project scope"
        )
    paths_tuple = tuple(rules_paths) if rules_paths else None
    if paths_tuple and os.name == "nt" and (problem := _windows_globs_problem(paths_tuple)):
        raise SheetLineError(problem)
    # U-pathed §3.4(1): an absolute or ``~``-leading glob never fires
    # against a project/user tree (canary measurement 1.2) — and it is a
    # live fail-open in shipped code: ``glob.glob(pattern, root_dir=host)``
    # IGNORES ``root_dir`` for an absolute pattern, so
    # ``_validate_rules_globs`` today happily passes (and would emit) a
    # pattern that provably can never match. Shape-only — no filesystem, no
    # ``check_dirty`` gate — so it is deterministic and covers user scope
    # too.
    if paths_tuple:
        _bad_globs = [
            p for p in paths_tuple if p.startswith("~") or Path(p).is_absolute()
        ]
        if _bad_globs:
            _listed = ", ".join(repr(p) for p in _bad_globs)
            raise SheetLineError(
                f"rules_paths pattern(s) are absolute or home-relative, "
                f"which never fire as a glob against a project/user tree: "
                f"{_listed} — make the pattern(s) relative"
            )
    if scope == "user":
        base = (
            Path(user_claude_md).expanduser() if user_claude_md is not None
            else names.user_claude_file(Path(DEFAULT_USER_CLAUDE_MD))
        )
        target = _user_rules_dir(base) / f"{rules_topic}.md"
        bypassed_reason: str | None = None
        if check_dirty and paths_tuple:
            # U-glob §6.3: the glob check comes FIRST — before the
            # plain-host region-predicate refusal below (§4.5a) —
            # because it is the cheaper and more common refusal, and a
            # target with a dead glob should name the dead glob (the
            # thing the human can actually fix), not the pre-flight
            # gate.
            bypassed_reason = _validate_rules_globs(
                _user_reachability_roots(home, base), paths_tuple, allow_empty_glob
            )
        user_host = base.parent
        spec = TargetSpec(
            "claude-md", "user", bucket_dir, target, user_host,
            variant="rules", rules_topic=rules_topic, rules_paths=paths_tuple,
            glob_bypass=bool(bypassed_reason), glob_bypass_reason=bypassed_reason,
            user_claude_md=user_claude_md, mode="plain",
        )
        if check_dirty:
            # U-hostmode §4.8.1: user scope is a first-class PLAIN host —
            # the write goes through the same ordinary plain path every
            # other plain host uses, so the pre-flight gate is the SAME
            # region predicate every plain host gets (§4.5a), not a
            # dotfiles-management "managed" check. USER2/CHEZ0: this
            # route calls no dotfiles-management function at all.
            _abort_if_unsound(
                home, user_host, "plain", target, "managed",
                scope_kind="user", spec=spec,
            )
        return spec
    host = _project_host_or_refuse(home, bucket_dir, project_path)
    target = _project_rules_dir(host) / f"{rules_topic}.md"
    mode = host_mode(home, host, registration="project")
    bypassed_reason = None
    if check_dirty and paths_tuple:
        bypassed_reason = _validate_rules_globs((host,), paths_tuple, allow_empty_glob)
    spec = TargetSpec(
        "claude-md", "project", bucket_dir, target, host, mode=mode,
        variant="rules", rules_topic=rules_topic, rules_paths=paths_tuple,
        glob_bypass=bool(bypassed_reason), glob_bypass_reason=bypassed_reason,
    )
    if check_dirty:
        _abort_if_unsound(
            home, host, mode, target, "managed", scope_kind="project", spec=spec
        )
    return spec


def _owned_skills(home: Path):
    """The ledger's owned-skills registry (:mod:`self_learn.skill_registry`),
    or :class:`NeedsPerson` when ``owned-skills.yaml`` does not read back --
    a damaged registry is a person's to fix, and no route guesses past it
    (SK2, S-107)."""
    from . import skill_registry  # local: kept off verbs' import-time graph

    try:
        return skill_registry.load(home)
    except skill_registry.SkillRegistryError as exc:
        raise NeedsPerson(
            f"{skill_registry.REGISTRY_FILENAME} cannot be read ({exc}) -- a person "
            "must repair it before a lesson can be routed into a skill self-learn owns"
        ) from exc


class SkillNotOwned(SheetLineError):
    """`new-skill:<name>` names a skill self-learn neither owns nor may edit
    (SK2). The one refusal a preview sets aside for a skill the same overseer
    run is about to write (`batch.dry_run`'s *building*)."""


def owned_skill_refusal(home: Path | str, name: str | None) -> VerbError | None:
    """SK2 (S-107; skill-writing plan D5): why ``new-skill:<name>``
    cannot take a lesson from the steward or the overseer, or by a
    ``reroute`` -- or ``None`` when it can.

    It can when *name* is owned or registered and its SKILL.md exists.
    Owned skills must also retain their managed section; registered skills
    bootstrap that section on first compile, preserving the user's prose.
    A route never scaffolds either kind of editable skill.
    ``self-learn skill write`` is the only way an agent creates a skill.

    The refusal is returned, not raised, so each caller can name itself in
    the message (the batch's actor, ``reroute``'s RER4). Its class is its
    S-71 kind: :class:`SheetLineError` (``bad-line``) for no name or a
    skill self-learn neither owns nor is registered to edit -- the line
    is the mistake; :class:`DestinationUnavailable` for a missing SKILL.md
    or an owned skill missing its managed section (an interrupted
    ``skill write``, which a rerun finishes);
    :class:`NeedsPerson` for an unreadable registry or ``hosts.yaml``."""
    home = Path(home)
    if not name:
        return SheetLineError(
            "new-skill needs a name -- new-skill:<name>, naming a skill self-learn owns"
        )
    try:
        registry = _owned_skills(home)
    except VerbError as exc:
        return exc
    if not registry.may_edit(name):
        return SkillNotOwned(
            f"new-skill:{name} is not a skill self-learn owns or is registered to edit (no live row in "
            "owned-skills.yaml), and a route never creates a skill for an agent: "
            "`self-learn skill write` does. A lesson for a skill self-learn does not "
            "own goes to that skill's skill-md; a group of lessons that should become "
            "a skill is a proposal for the overseer"
        )
    try:
        hosts = _load_hosts_or_refuse(home)
    except VerbError as exc:
        return exc
    if hosts.skills_root is None:
        return DestinationUnavailable(
            "no skills root registered — self-learn host add <path> --skills-root"
        )
    target = hosts.skills_root / "plugins" / name / "skills" / name / "SKILL.md"
    try:
        deployed = target.is_file() and (
            not registry.is_owned(name)
            or BEGIN_MARKER in target.read_text(encoding="utf-8")
        )
    except (OSError, UnicodeDecodeError):
        deployed = False
    if not deployed:
        if not registry.is_owned(name):
            return DestinationUnavailable(
                f"new-skill:{name} is registered to edit, but {target} is missing "
                "or unreadable -- a route never scaffolds a registered skill"
            )
        return DestinationUnavailable(
            f"new-skill:{name} is a skill self-learn owns, but {target} is missing or "
            "has no self-learn managed section -- an interrupted `skill write` is "
            "finished by running it again (the selftest names the skill); a route "
            "never scaffolds a skill self-learn owns"
        )
    return None


def _refuse_rescaffolding_an_owned_skill(home: Path, name: str) -> None:
    """SK2: a ``new-skill`` write about to SCAFFOLD (its ``SKILL.md`` is not
    there) under an owned or registered name refuses instead. The
    scaffold's seed text would stand in for the skill's authored text and
    its ``skill write`` could no longer finish; a person's scaffold of any
    other name goes ahead as before (D5). Raises
    :class:`DestinationUnavailable`, or :class:`NeedsPerson` for a registry
    that does not read back."""
    registry = _owned_skills(home)
    if registry.is_registered(name) and not registry.is_owned(name):
        raise DestinationUnavailable(
            f"new-skill:{name} is registered to edit and its SKILL.md is missing "
            "-- a route never scaffolds a registered skill"
        )
    if registry.is_owned(name):
        raise DestinationUnavailable(
            f"new-skill:{name} is a skill self-learn owns and its SKILL.md is missing "
            "-- a route never scaffolds it; run its `skill write` again to finish the "
            "interrupted write"
        )


def _resolve_target(
    home: Path,
    bucket_dir: Path,
    scope: str,
    destination: str,
    ref_name: str | None,
    *,
    user_claude_md: Path | str | None = None,
    project_path: Path | None = None,
    check_dirty: bool = True,
    variant: str | None = None,
    rules_topic: str | None = None,
    rules_paths: list[str] | tuple[str, ...] | None = None,
    allow_empty_glob: bool = False,
    removal: bool = False,
) -> TargetSpec:
    """PRE-FLIGHT target resolution: :func:`_resolve_target_unguarded`
    (see it for the registry and dirty gates), then -- whenever
    ``check_dirty`` asks for the write-time gates -- the plain-host write
    guard (G1, D-DEPLOY §1.1): a plain host's files must be ones git
    ignores (:func:`_refuse_unsafe_plain_write`). ``removal`` says the
    write only takes a lesson's lines OUT of the target (a retirement),
    which lets it rewrite a file git tracks (S-89) and makes any
    plain-host refusal a ``needs-person``; it also lets a lesson leave the skills root's own
    ``claude-md`` while that destination refuses additions (S-82). Pure —
    writes nothing; ``check_dirty=False`` (recompile, ``list --json``,
    commit-drift) resolves exactly as before and runs its own checks. One
    gate runs in both modes (SK2, S-107): a ``new-skill``
    target that would scaffold the name of a skill self-learn owns is
    refused, with ``check_dirty`` or without."""
    spec = _resolve_target_unguarded(
        home, bucket_dir, scope, destination, ref_name,
        user_claude_md=user_claude_md, project_path=project_path,
        check_dirty=check_dirty, variant=variant, rules_topic=rules_topic,
        rules_paths=rules_paths, allow_empty_glob=allow_empty_glob,
        removal=removal,
    )
    if check_dirty:
        _refuse_unsafe_plain_write(spec, removal=removal)
    return spec


def _project_skill(home: Path, scope: str, destination: str, *, removal: bool = False) -> project_skills.Binding | None:
    if not scope.startswith("skill:"):
        return None
    try:
        skill = project_skills.resolve(home, scope.partition(":")[2], removal=removal)
    except HostsError as exc:
        raise DestinationUnavailable(str(exc)) from exc
    if skill and destination != "skill-md":
        raise DestinationUnavailable(
            "A project skill accepts only skill-md. To change the audience, change the lesson's scope."
        )
    return skill


def _check_project_skill(spec: TargetSpec, *, removal: bool, writing: bool = False) -> None:
    if spec.project_skill:
        try:
            if writing:
                home = spec.bucket_dir.parent.parent
                if project_skills.resolve(home, spec.bucket_dir.name, removal=removal) != spec.project_skill:
                    raise HostsError(f"Project skill binding changed: {spec.bucket_dir}")
            project_skills.check_write(spec.project_skill, removal=removal, writing=writing)
        except (HostsError, OSError, ValueError, gitops.GitOpsError) as exc:
            raise DestinationUnavailable(str(exc)) from exc


def _resolve_target_unguarded(
    home: Path,
    bucket_dir: Path,
    scope: str,
    destination: str,
    ref_name: str | None,
    *,
    user_claude_md: Path | str | None = None,
    project_path: Path | None = None,
    check_dirty: bool = True,
    variant: str | None = None,
    rules_topic: str | None = None,
    rules_paths: list[str] | tuple[str, ...] | None = None,
    allow_empty_glob: bool = False,
    removal: bool = False,
) -> TargetSpec:
    """PRE-FLIGHT target resolution (doc 13 §4 step c): registry gates
    (H-3) + dirty checks against the HOST repo, all raising BEFORE any
    commit. Pure — writes nothing. ``removal``: see
    :func:`_resolve_target` (the S-82 refusal below spares a removal).

    A2 §4.4: ``variant``/``rules_topic``/``rules_paths`` are the
    structured params a proposal-sourced route carries (threaded by
    ``_resolve_destination``'s callers); when ``variant`` is left
    ``None`` and ``ref_name`` carries a bare-``--dest`` claude-md
    qualifier (``"local"`` / ``"rules:<topic>"``), it is decoded here via
    :func:`_decode_claude_md_qualifier` — the single decode point both
    fresh-route entrypoints reach. ``variant=None`` and a plain
    ``ref_name`` (or none) reproduces today's three-scope claude-md
    resolution byte-identically (P-A6)."""
    skill = _project_skill(home, scope, destination, removal=removal)
    if skill:
        spec = TargetSpec("skill-md", "skill", bucket_dir, skill.target, skill.host,
                          mode=skill.mode, project_skill=skill)
        if check_dirty:
            _check_project_skill(spec, removal=removal)
            _abort_if_unsound(home, skill.host, skill.mode, skill.target, "managed",
                              scope_kind="skill", spec=spec)
        return spec
    if destination == "skill-md":
        if not scope.startswith("skill:"):
            raise SheetLineError(
                "skill-md destination needs skill:<name> scope, "
                f"got {scope!r} — use claude-md or reference"
            )
        name = scope.partition(":")[2]
        root, skill_dir = _hosts_skill_dir(home, name)
        if _owned_skills(home).is_owned(name):
            refusal = owned_skill_refusal(home, name)
            if refusal is not None:
                raise refusal
        target = skill_dir / "SKILL.md"
        if not target.is_file():
            raise DestinationUnavailable(
                f"no SKILL.md at {target} — the compiler never creates "
                "target files, only the section inside an existing one"
            )
        mode = host_mode(home, root, registration="skills-root")
        spec = TargetSpec("skill-md", "skill", bucket_dir, target, root, mode=mode)
        if check_dirty:
            _abort_if_unsound(
                home, root, mode, target, "managed", scope_kind="skill", spec=spec
            )
        return spec

    if destination == "claude-md":
        eff_variant, eff_topic = variant, rules_topic
        if eff_variant is None and ref_name is not None:
            eff_variant, eff_topic = _decode_claude_md_qualifier(ref_name)
        if eff_variant == "local":
            return _resolve_local_target(
                home, bucket_dir, scope, project_path, check_dirty=check_dirty
            )
        if eff_variant == "rules":
            return _resolve_rules_target(
                home, bucket_dir, scope, eff_topic, rules_paths,
                user_claude_md=user_claude_md,
                project_path=project_path,
                check_dirty=check_dirty,
                allow_empty_glob=allow_empty_glob,
            )
        if scope == "user":
            target = (
                Path(user_claude_md).expanduser() if user_claude_md is not None
                else names.user_claude_file(Path(DEFAULT_USER_CLAUDE_MD))
            )
            user_host = target.parent
            spec = TargetSpec(
                "claude-md", "user", bucket_dir, target, user_host,
                user_claude_md=user_claude_md, mode="plain",
            )
            if check_dirty:
                # U-hostmode §4.8.1: user scope is a first-class PLAIN
                # host — the same region predicate every plain host gets
                # (§4.5a), no dotfiles-management call (USER2/CHEZ0).
                _abort_if_unsound(
                    home, user_host, "plain", target, "managed",
                    scope_kind="user", spec=spec,
                )
            return spec
        if scope == "project":
            host = _project_host_or_refuse(home, bucket_dir, project_path)
            target = host / "CLAUDE.md"
            mode = host_mode(home, host, registration="project")
            spec = TargetSpec("claude-md", "project", bucket_dir, target, host, mode=mode)
            if check_dirty:
                _abort_if_unsound(
                    home, host, mode, target, "managed", scope_kind="project", spec=spec
                )
            return spec
        # skill:<name> scope → the skills-root host's own CLAUDE.md
        # (doc 13 §2: claude-skills hosts SKILL.md sections + its own
        # CLAUDE.md; the old <home>/CLAUDE.md target maps here).
        hosts = _load_hosts_or_refuse(home)
        if hosts.skills_root is None:
            raise DestinationUnavailable(
                "no skills root registered — self-learn host add <path> --skills-root"
            )
        root = _gate_host(home, hosts.skills_root, "skills-root")
        target = root / "CLAUDE.md"
        mode = host_mode(home, root, registration="skills-root")
        if is_project_host(hosts, root):
            # S-82: the same repo is also a registered project host, and
            # the project's `claude-md` leg writes this very file -- one
            # managed section compiled from both legs' lessons
            # (`_compile_set`). Under two modes, a git-mode commit of it
            # would commit the plain registration's lessons too, and a
            # plain write would leave the root's uncommitted. Refused by
            # name for every write that ADDS to it (a route; a recompile
            # warns and skips the section), never for a REMOVAL (retire,
            # supersede, a reroute's old placement, a reconsider's
            # reject/defer: `_retirement_preflight` passes `removal`), so
            # a lesson already there can always be moved off it. Same
            # mode both ways (one coherent posture) still resolves.
            project_mode = host_mode(home, root, registration="project")
            if project_mode != mode and not removal:
                raise DestinationUnavailable(
                    f"the skills root's own claude-md ({target}) is refused: "
                    f"{root} is also registered as a project host "
                    f"({project_mode} mode) while the skills root is "
                    f"{mode} mode, and both registrations' claude-md would "
                    "write that one file under two modes. A lesson about "
                    "one skill goes to its SKILL.md (skill-md); a lesson "
                    "about the whole repo belongs to that project (project "
                    "scope, claude-md:local)"
                )
        spec = TargetSpec("claude-md", "skill-root", bucket_dir, target, root, mode=mode)
        if check_dirty:
            _abort_if_unsound(
                home, root, mode, target, "managed", scope_kind="skill-root", spec=spec
            )
        return spec

    if destination == "new-skill":
        if ref_name is None:
            raise VerbError(
                "new-skill needs a name — the name slot is the human's "
                "call (08 §8.1): route --dest new-skill:<name>"
            )
        try:
            name = validate_skill_name(ref_name)
        except SkillScaffoldError as exc:
            raise VerbError(str(exc)) from exc
        if (home / "skills" / name / "meta.yaml").exists():
            raise DestinationUnavailable(f"{name} belongs to a project skill. Use skill:{name} and skill-md.")
        hosts = _load_hosts_or_refuse(home)
        if hosts.skills_root is None:
            raise DestinationUnavailable(
                "no skills root registered — the scaffold lands under it; "
                "self-learn host add <path> --skills-root"
            )
        root = _gate_host(home, hosts.skills_root, "skills-root")
        marketplace = root / ".claude-plugin" / "marketplace.json"
        if not marketplace.is_file():
            raise DestinationUnavailable(
                f"skills root {root} has no .claude-plugin/marketplace.json "
                "— the scaffold appends an entry to an EXISTING marketplace "
                "(08 §8.1); it never creates one"
            )
        plugin_dir = root / "plugins" / name
        target = plugin_dir / "skills" / name / "SKILL.md"
        if not removal and not target.parent.exists():
            # S-159 R1: existing names are user settings. Full authoring
            # rules belong only to a fresh scaffold, before ledger commit.
            try:
                validate_seed_name(name)
            except SkillScaffoldError as exc:
                raise VerbError(str(exc)) from exc
        if not removal and not target.is_file():
            # SK2 (S-107): this write would scaffold. Ahead of
            # M3-9, so an owned skill that lost its SKILL.md is named as
            # such, not as a foreign plugin. Not gated on `check_dirty`
            # (fix round 1, 2026-10-31): `recompile` resolves with
            # `check_dirty=False`, and must skip such a target with this
            # sentence (its resolve-time `except VerbError` does), never
            # reach `_apply_new_skill` with it. The read-only callers that
            # also pass `check_dirty=False` (`replace_route_preview`,
            # `commit-drift`) already treat a refusal here as "cannot
            # resolve", as they do M3-9's.
            _refuse_rescaffolding_an_owned_skill(home, name)
        if plugin_dir.exists():
            # S-157: registration permits bootstrapping a managed section
            # in the user's existing file. Owned skills still require theirs.
            registry = _owned_skills(home)
            if not (
                target.is_file()
                and (
                    (registry.is_registered(name) and not registry.is_owned(name))
                    or BEGIN_MARKER in target.read_text(encoding="utf-8")
                )
            ):
                raise VerbError(
                    f"plugins/{name} already exists and is a foreign "
                    "authored plugin (no self-learn managed section in its "
                    "SKILL.md) — refusing to inject (M3-9); pick another "
                    "name or route to its skill-md through review"
                )
        new_skill_mode = host_mode(home, root, registration="skills-root")
        spec = TargetSpec(
            "new-skill", "skill-root", bucket_dir, target, root,
            new_skill=name, mode=new_skill_mode,
        )
        if check_dirty:
            # Only the initial scaffold lacks a managed target to check.
            # Later new-skill and skill-md writes share the same receipt.
            if target.is_file():
                _abort_if_unsound(
                    home, root, spec.mode, target, "managed", scope_kind=spec.scope_kind, spec=spec,
                )
            if spec.mode == "git":
                _abort_if_dirty(root, marketplace)
        return spec

    if destination == "reference":
        if scope.startswith("skill:"):
            root, skill_dir = _hosts_skill_dir(home, scope.partition(":")[2])
            host, refs_dir, kind = root, skill_dir / "references", "skill"
            pointer_surface = skill_dir / "SKILL.md"
        elif scope == "project":
            host = _project_host_or_refuse(home, bucket_dir, project_path)
            refs_dir, kind = host / "references", "project"
            pointer_surface = host / "CLAUDE.md"
        else:
            # S-23 (2), §3.1: the dotfiles-management tool this repo used
            # to depend on was retired 2026-07-24 — that ground is dead.
            # The condition below stays byte-identical (the
            # refusal's EFFECT is what S-23 mandates); only the reason
            # changed. Item 3 is deliberately conditional (F6, cross-unit
            # with U-composer's D4): naming a rules topic unconditionally
            # would steer a non-file-scoped lesson to an UNPATHED rules
            # file — ALWAYS-tier cost under a different filename, the
            # silent upgrade D4 forbids.
            raise SheetLineError(
                "reference destination needs skill:<name> or project "
                "scope — user scope has no references dir. S-23 (2): a "
                "user-level reference file would have no SKILL.md to "
                "hang a pointer off, so it would be unreachable canon, "
                "exactly the failure mode S-23 exists to close. If this "
                "lesson is file-scoped, route it to a pathed rules topic "
                "instead (claude-md:rules:<topic>); if it is not, route "
                "it to project scope, or defer"
            )
        # The compiler owns this mapping — "the one place that mapping
        # lives" (compilers.reference_target_path's docstring). This site
        # re-implemented it with its own "LEARNINGS.md" literal (audit
        # 2026-07-16 MINOR 7): two copies of one rule, free to drift.
        ref_mode = host_mode(
            home, host, registration="project" if kind == "project" else "skills-root"
        )
        probe = reference_target_path(refs_dir, ref_name)
        if check_dirty:
            _abort_if_unsound(home, host, ref_mode, probe, "reference", scope_kind=kind)
        # U-pointer §3.9: three preflight refusals over `pointer_surface`,
        # all gated on `check_dirty` (the same parameter that already
        # gates `_abort_if_dirty` above) — `recompile` calls this with
        # `check_dirty=False` and reaches its own warn-and-skip handling
        # instead (§3.7). Ungating these would make an unregistered/
        # missing SKILL.md `continue` past the ENTIRE ref_work entry at
        # recompile, losing the record appends too (r2 MAJOR 7).
        if check_dirty:
            if kind == "skill" and not pointer_surface.is_file():
                # L2: a skill-scope reference route with no SKILL.md to
                # hang a pointer off would write unreachable canon — the
                # exact defect FW-40 exists to close. Refuse before the
                # ledger commit rather than create it.
                raise DestinationUnavailable(
                    f"no SKILL.md at {pointer_surface} — self-learn cannot "
                    "write a reference route with nowhere to point a "
                    "pointer at; run `self-learn host rebind` or repair "
                    "the skill first"
                )
            if pointer_surface.is_file():
                # L4: dirty pointer surface — same call already made for
                # `probe` above.
                _abort_if_unsound(home, host, ref_mode, pointer_surface, "pointer", scope_kind=kind)
                # L5: an undecodable pointer surface can't be searched by
                # the reachability predicate either — refuse here rather
                # than committing the ledger and dying in the host phase.
                try:
                    pointer_surface.read_text(encoding="utf-8")
                except UnicodeDecodeError as exc:
                    raise NeedsPerson(
                        f"pointer surface {pointer_surface} is not valid "
                        f"UTF-8 ({exc}) — refusing before the ledger commit"
                    ) from exc
        return TargetSpec(
            "reference", kind, bucket_dir, None, host, refs_dir=refs_dir,
            ref_name=ref_name, pointer_surface=pointer_surface, mode=ref_mode,
        )

    raise VerbError(f"unroutable destination {destination!r}")


# ---------------------------------------------------------------- hooks (T17)


@dataclass(frozen=True)
class HookApplyResult:
    """Host-phase outcome for a hook script write (mirrors the compile
    results' duck type: ``changed`` gates the host commit)."""

    path: Path
    changed: bool
    applied: bool = True


@dataclass(frozen=True)
class _HookRoute:
    """Everything a hook route pre-flights before any commit."""

    spec: TargetSpec
    meta: dict  # the routing.hook payload (approved compile artifacts)
    snippet: str
    script: str


def _hooks_dir_for(home: Path, scope: str) -> tuple[Path, Path]:
    """M3-7 script placement, via the hosts registry, AS AMENDED by the
    D1 ratification (doc 13 §7.3, 2026-07-17): skill-scoped →
    ``plugins/<p>/hooks/`` (the plugin owning the skill — canon in ITS
    plugin dir, unchanged); project/user-scoped → ``hooks/self-learn/``
    (a canon dir of the skills-root host itself, NOT the product's own
    plugin dir — guard scripts are host canon, and the product repo
    receives nothing but its own development work, doc 13 §7.3's
    governing principle). Both live under the gated skills root (the
    hooks ride install.sh's ``hooks/self-learn/*.sh`` +
    ``plugins/*/hooks/*.sh`` deploy surfaces). Returns
    (host_repo, hooks_dir).

    The two live pre-D1 guards (lrn-dd9489b2, lrn-4f5971c8) were migrated
    by hand at the D1 runbook step 1 — their ``routing.hook.script_path``
    is the truth for THEM; readers of an already-routed hook location use
    that stored path (:func:`_hook_script_location`), never re-derive it
    here. This function only matters for a NEW route."""
    if scope.startswith("skill:"):
        root, skill_dir = _hosts_skill_dir(home, scope.partition(":")[2])
        return root, skill_dir.parent.parent / "hooks"
    hosts = _load_hosts_or_refuse(home)
    if hosts.skills_root is None:
        raise DestinationUnavailable(
            "no skills root registered — hook scripts land under it; "
            "self-learn host add <path> --skills-root"
        )
    root = _gate_host(home, hosts.skills_root, "skills-root")
    return root, root / "hooks" / "self-learn"


def _owns_hook_script(record: Record, root: Path, target: Path) -> bool:
    """W-294 (2026-11-14): whether *target* is the script *record* itself
    has placed -- the lesson is routed to a hook whose stored
    ``script_path`` is that file. Re-placing a lesson's own hook with a new
    match or message (a reconsider's hook-to-hook reroute) rewrites that
    file; any other existing file at the path is still refused."""
    routing = record.routing or {}
    meta = routing.get("hook") if isinstance(routing.get("hook"), dict) else {}
    rel = meta.get("script_path") if isinstance(meta, dict) else None
    return (
        record.status == "routed"
        and routing.get("destination") == "hook"
        and isinstance(rel, str)
        and (root / rel) == target
    )


def _resolve_hook_target(home: Path, record: Record, bucket_dir: Path) -> TargetSpec:
    """PRE-FLIGHT the hook script path (raises before any commit)."""
    _project_skill(home, record.scope, "hook")
    root, hooks_dir = _hooks_dir_for(home, record.scope)
    trigger = record_title(record)
    try:
        name = script_name(record.id, trigger)
    except Exception as exc:  # HookCompileError: unsluggable trigger
        raise VerbError(str(exc)) from exc
    target = hooks_dir / name
    if target.exists() and not _owns_hook_script(record, root, target):
        raise NeedsPerson(
            f"hook script already exists at {target} — refusing to "
            "overwrite; supersede the record that owns it first"
        )
    scope_kind = _hook_scope_kind(record)
    spec = TargetSpec(
        "hook", scope_kind, bucket_dir, target, root,
        mode=host_mode(home, root, registration="skills-root"),
    )
    _refuse_unsafe_plain_write(spec)  # G1: a plain host's new script must be ignorable
    return spec


def _refuse_broad_deny(hook: dict, examples: dict) -> None:
    """S-247 fix round: a new deny guard too broad to place
    (`hook_compiler.deny_breadth_problem`) is refused before its replay, on
    every path that places a guard (a one-motion or sheet route, a replace
    into a hook, a reviewed proposal). A placed guard is never re-judged."""
    from .hook_compiler import deny_breadth_problem

    problem = deny_breadth_problem(hook, examples)
    if problem is not None:
        raise VerbError(f"hook refused: {problem}")


def _replay_hook_examples(
    script: str, examples: dict, hook: dict | None = None, record_id: str | None = None,
    *, refresh: bool = False,
) -> None:
    """M3-12: replay the analyst's allow/deny examples against the exact
    bytes the route will commit — BEFORE anything commits. Any mismatch
    aborts. (The scratch copy lives in a TemporaryDirectory and is never
    committed anywhere.) S-73: *hook* is the block, so a warning hook
    replays as one (allow prints nothing, warn prints its message).
    *refresh*: the script is a routed hook's new one, not a route's. The
    error then names only what failed, and a deny guard, which may store no
    examples, is proven by :func:`hook_compiler.deny_guard_problem` first."""
    with tempfile.TemporaryDirectory(prefix="self-learn-hook-replay-") as scratch:
        probe = Path(scratch) / "guard.sh"
        probe.write_text(script, encoding="utf-8", newline="\n")
        fsops.finish_mode(probe, 0o700)
        problem = (
            deny_guard_problem(probe, record_id or "")
            if refresh and hook_mode(hook or {}) != "warn" else None
        )
        mismatches = (
            replay_examples(probe, examples, hook, record_id) if problem is None
            else [f"the guard {problem}"]
        )
    if mismatches:
        if refresh:
            raise VerbError("; ".join(mismatches))
        raise VerbError(
            "guard replay failed — aborting the route (M3-12; the record "
            "stays pending):\n  " + "\n  ".join(mismatches)
        )


#: Genuine RECORD-sourced quote for the one-motion hook trace's t1/t2
#: evidence (`import_backlog.py`'s `_RECORD_QUOTE` sibling pattern — gate
#: FOLD 4 caught the PREVIOUS version of this trace pointing at a
#: fabricated string, "a human supplied --hook-input: this is a hook
#: route by construction", that appears nowhere in any record and would
#: be REFUSED the instant a caller supplied `record_text=`). The record
#: this trace accompanies is composed in memory by `Record.create`
#: (`records.py:203` stamps `status: pending` unconditionally) and is
#: not re-stamped `routed` until `route_direct`'s own
#: `record.set_status("routed")` — well after `_prepare_one_motion_hook`
#: returns (`verbs.py` around the `hook_route = _prepare_one_motion_hook`
#: call, itself before the `set_status` call) — so "status: pending" is
#: always, genuinely contained in `record.to_text()` at the point this
#: trace is built. It carries no reasoning of its own (t1's actual
#: judgment — a human explicitly chose --hook-input, which this pre-
#: flight treats as field-shaped/separable/cost-bearing by construction —
#: lives in the CLI's control flow, not in the record's bytes; there is
#: no genuinely record-sourced quote that would ALSO read as an argument
#: for "yes", so this one is honest about being a placeholder rather than
#: fabricating one that reads as more than it is).
_ONE_MOTION_HOOK_QUOTE = "status: pending"


#: A schema-valid decision trace for the one-motion hook path (S-26:
#: `ledger_ops.TRACE_REQUIRED` made the trace mandatory here too — this
#: call site is a real producer, not a test fixture). `validate_proposal`
#: is currently called (below, in `_prepare_one_motion_hook`) WITHOUT
#: `record_text=`/`scope=`, so today neither containment nor Table-1/
#: Render-1 derivation runs against it in production — but this trace no
#: longer merely ASSUMES it would survive both if a future caller started
#: threading them through:
#: `tests/test_one_motion_config.py::TestOneMotionHookGatesSurviveContainmentAndDerivation`
#: calls `validate_proposal` on this exact skeleton with `record_text=`,
#: `scope=`, and both together, and asserts each is ACCEPTED — closing
#: the gap between the claim and the proof. Concretely: t1's H row
#: (field_shaped/separable/cost_bearing all "yes") points at a genuine
#: record-contained quote (`_ONE_MOTION_HOOK_QUOTE`, never fabricated
#: prose); t2/t3/tn all answer "no" and t4's own legs are "no"/
#: INDETERMINATE, which is `gates.load_class`'s "otherwise" branch —
#: DEMAND — whose Render-1 destination is "reference"; R-HOOK requires
#: the proposal's `alternates` contain that destination, which
#: `_prepare_one_motion_hook` now MERGES in alongside this trace (never
#: silently overwriting a caller-supplied `alternates`, and never
#: silently leaving one short) — that same test class's
#: `test_production_call_site_actually_merges_reference_in` proves the
#: real call site does this, not a hand-mirrored copy.
def _one_motion_hook_gates() -> dict:
    evidence = _ONE_MOTION_HOOK_QUOTE
    return {
        "g0": {
            "reject": {"answer": "no"},
            "defer": {"answer": "no"},
            "canon": {"answer": "no"},
        },
        "t1": {
            "attempted": True,
            "field_shaped": {"answer": "yes", "evidence": evidence},
            "separable": {"answer": "yes", "evidence": evidence},
            "cost_bearing": {"answer": "yes", "evidence": evidence},
        },
        "t2": {"answer": "no", "evidence": evidence, "match_path": None},
        "t3": {
            "answer": "no",
            "owner": None,
            "scan_terms": ["one-motion", "hook-input"],
            "roster_sha": ROSTER_UNAVAILABLE,
        },
        "t3a": None,
        "tn": {"answer": "no", "terms": [], "members": [], "proposed_name": None},
        "t4": {
            "depth_behind_rule": {"answer": "no", "evidence": None},
            "conduct_mode": {"answer": "no", "evidence": None},
            "fs": {"verdict": "INDETERMINATE", "evidence": None},
        },
        "e1": {"sightings": 1, "post_demand_recurrence": False},
        "outcome": "HOOK",
    }


def _hook_route_meta(hook: dict, rel: str, script: str, examples: dict) -> dict:
    """The routing.hook payload (the APPROVED compile artifacts, M3-2).
    S-73: ``mode``/``event`` are copied only when the block states them,
    and the message rides under its mode's key, so a deny block's payload
    is exactly what it was before; a reader of an old payload with
    neither reads deny + PreToolUse (``hook_compiler.hook_mode``)."""
    meta: dict = {"tools": list(hook["tools"]), "path_regex": hook["path_regex"]}
    # S-247: `field` (the tool_input key an MCP tool's regex reads) is
    # copied the same way, so a block that names none keeps its payload.
    for key in ("mode", "event", "field"):
        if key in hook:
            meta[key] = hook[key]
    message_key = MODE_MESSAGE_KEY[hook_mode(hook)]
    meta[message_key] = hook[message_key]
    meta["script_path"] = rel
    meta["script"] = script
    meta["examples"] = examples
    return meta


def _prepare_one_motion_hook(
    home: Path, record: Record, bucket_dir: Path, hook_input: dict | None
) -> _HookRoute:
    """The S-10-amended one-motion hook pre-flight: same integrity chain
    as the review-gated path — CLI-generated script (never caller-authored
    bytes), full schema validation, secret scan over every byte the route
    will publish, placement gates, and the M3-12 replay — all BEFORE the
    record or the script land anywhere. The only thing the config opt-in
    removed is the pending-record review pause; visibility survives (the
    caller prints the applied bytes) and activation stays manual."""
    if hook_input is None:
        raise VerbError(
            "one-motion hook route needs the compile input — pass "
            "--hook-input <yaml> carrying {rationale, hook: {tools, "
            "path_regex, deny_message}, examples: {allow, deny}} — or, for "
            "a warning hook, hook: {mode: warn, event, tools, path_regex, "
            "warn_message} with examples {allow, warn} (routing-doctrine §5.1)"
        )
    data = dict(hook_input)
    data.setdefault("destination", "hook")
    if data["destination"] != "hook":
        raise VerbError(
            f"--hook-input names destination {data['destination']!r} — "
            "one-motion hook input must be hook-destined"
        )
    # bookkeeping fields the schema requires but that carry no judgment;
    # rationale is NOT defaulted — the over-block statement is the §4
    # judgment and must come from the author.
    data.setdefault("model", "one-motion-cli")
    data.setdefault("analyzed_at", _now_iso())
    # S-26 (ledger_ops.TRACE_REQUIRED): every proposal now needs a trace —
    # `evidence-gap` names t3's ROSTER_UNAVAILABLE honestly (X3), same
    # posture as the backlog importer's own GRADUATE trace.
    data.setdefault("gates", _one_motion_hook_gates())
    data.setdefault("flags", ["evidence-gap"])
    data.setdefault("recommendation", "route")
    # u-table §3.3 R-HOOK: alternates must name the FALLBACK load class's
    # own Render-1 destination. `_one_motion_hook_gates`'s t2/t3/tn/t4
    # answers all fall through to `gates.load_class`'s final "otherwise"
    # branch — DEMAND — whose destination is "reference"
    # (`ledger_ops._RENDER_DESTINATIONS["DEMAND"]`). MERGED in, never
    # merely defaulted (`setdefault` would leave a caller-supplied list —
    # e.g. `--hook-input`'s own `alternates: [skill-md]` — silently
    # inconsistent with what the trace it ships alongside actually
    # derives): "reference" is a property of the TRACE's own math, not
    # something a human authoring the compile input should have to know
    # to name. Order-preserving, duplicate-free.
    alternates = list(dict.fromkeys(data.get("alternates") or []))
    if "reference" not in alternates:
        alternates.append("reference")
    data["alternates"] = alternates
    # CLI-generated bytes, exactly like stamp_proposal (M2-21 for
    # executables): anything the caller wrote in `script` is overwritten.
    from .ledger_ops import _generate_hook_script  # same module family

    try:
        data["script"] = _generate_hook_script(record, data)
    except ProposalError as exc:
        raise VerbError(str(exc)) from exc
    data["record_sha"] = sha_anchor(record.body)
    try:
        validate_proposal(data)
    except ProposalError as exc:
        raise VerbError(f"hook compile input invalid: {exc}") from exc

    # P2-7: scan EVERY byte this route publishes — the whole compile
    # input (rationale, regex, messages, examples) plus the generated
    # script (the record text is scanned by the caller).
    import json as _json

    findings = secret_scan(_json.dumps(data, default=str))
    if findings:
        raise SecretRefusal(
            "secret scan hit in the hook compile input — refusing this "
            "route (P2-7; no bypass):\n" + format_refusal(findings),
            findings,
        )

    spec = _resolve_hook_target(home, record, bucket_dir)
    # `_resolve_hook_target` always constructs its TargetSpec with a
    # real `target` (`hooks_dir / name`) -- `TargetSpec.target` is
    # `Path | None` generically (a default reference route's own
    # created-on-demand case), but this constructor never takes that
    # branch; the assert documents the invariant for this call site
    # instead of leaving a live pyright false-positive.
    assert spec.target is not None
    hook = data["hook"]
    _refuse_broad_deny(hook, data["examples"])
    _replay_hook_examples(data["script"], data["examples"], hook, record.id)

    rel = spec.target.relative_to(spec.host_path).as_posix()
    # Fold r1, D-e (Opus S4 / Astra 8 — swept-proposal gap): the
    # proposal sibling `data["examples"]` came from never survives
    # routing (`remove_proposal_siblings` sweeps it), so activation-
    # time replay would otherwise have nothing to replay for EVERY
    # one-motion-routed record. Persisted in the payload, same class as
    # `script` — `hook_activation._examples_for` reads it first, falling
    # back to a still-present proposal sibling only for the narrow case
    # one happens to exist.
    meta = _hook_route_meta(hook, rel, data["script"], data["examples"])
    snippet = settings_snippet(list(hook["tools"]), spec.target.name, event=hook_event(hook))
    if os.name == "nt":
        snippet = _native_snippet(hook, spec.target.name, record.id)
    return _HookRoute(
        spec=spec, meta=meta, snippet=snippet, script=data["script"]
    )


def _prepare_hook_route(
    home: Path, bucket_dir: Path, record: Record
) -> _HookRoute:
    """The hook route's pre-flight: proposal-carried compile input
    (M3-2), CLI-stamped script, record_sha freshness, replay — every
    refusal lands before any commit."""
    proposal_path = bucket_dir / "proposals" / f"{record.id}.yaml"
    if not proposal_file_exists(proposal_path):
        raise NeedsPerson(
            f"hook routes apply a proposal-carried, approved script — no "
            f"proposal for {record.id}; author proposals/{record.id}.yaml "
            "with the hook block (routing-doctrine §5.1), then "
            f"`self-learn proposal validate {record.id}`"
        )
    # P2-7: this verb publishes proposal-derived bytes into canon — scan
    # the proposal file itself, not only the record.
    _scan_or_refuse([proposal_path], None)
    data = read_proposal(proposal_path)
    try:
        validate_proposal(data)
    except ProposalError as exc:
        raise NeedsPerson(f"hook proposal invalid: {exc}") from exc
    if data.get("destination") != "hook":
        raise NeedsPerson(
            f"proposal for {record.id} proposes "
            f"{data.get('destination')!r}, not hook — a hook route needs "
            "the §5.1 compile input; re-analyze or author a hook proposal"
        )
    script = data.get("script")
    if not script:
        raise NeedsPerson(
            f"hook proposal for {record.id} has no stamped script — run "
            f"`self-learn proposal validate {record.id}` (the CLI "
            "generates the bytes; they are never model-authored)"
        )
    if data.get("record_sha") != sha_anchor(record.body):
        raise NeedsPerson(
            f"record {record.id} changed since analysis (record_sha "
            "mismatch) — aborting (M3-2: re-analysis + fresh approval, "
            "never silent regeneration); re-review the proposal, then "
            f"`self-learn proposal validate {record.id}` restamps it"
        )
    # m-5 defense-in-depth (review 2026-07-16, accepted follow-up):
    # record_sha binds the RECORD, not the script bytes — a hand edit of
    # the stamped script (or its hook block) after `proposal validate`
    # would otherwise route bytes nobody re-generated. Generation is
    # deterministic, so re-derive and compare. A deny guard stamped and
    # approved before UI-B10 holds the older blank-input test and is still
    # the generator's own: it routes verbatim, as approved (M3-2), and the
    # next recompile or maintenance run replaces that one line. (One stamped
    # before the locale pin is refused, as before: a fresh review pins it.)
    from .ledger_ops import _generate_hook_script  # same module family

    try:
        rederived = _generate_hook_script(record, data)
    except ProposalError as exc:
        raise NeedsPerson(str(exc)) from exc
    if script != rederived and script != previous_blank_test_script(
        rederived, record.id, hook_mode(data["hook"])
    ):
        raise NeedsPerson(
            f"stamped script for {record.id} does not match its "
            "re-derived bytes — the proposal's script or hook block "
            "changed after validation; re-review the hook block, then "
            f"`self-learn proposal validate {record.id}` restamps it "
            "(m-5: what routes is always what the generator produces)"
        )

    spec = _resolve_hook_target(home, record, bucket_dir)
    # `_resolve_hook_target` always constructs its TargetSpec with a
    # real `target` (`hooks_dir / name`) -- `TargetSpec.target` is
    # `Path | None` generically (a default reference route's own
    # created-on-demand case), but this constructor never takes that
    # branch; the assert documents the invariant for this call site
    # instead of leaving a live pyright false-positive.
    assert spec.target is not None
    hook = data["hook"]
    _refuse_broad_deny(hook, data["examples"])
    _replay_hook_examples(script, data["examples"], hook, record.id)

    rel = spec.target.relative_to(spec.host_path).as_posix()
    # Fold r1, D-e (Opus S4 / Astra 8 — the swept-proposal gap):
    # `route()` sweeps `proposals/<id>.yaml` on every successful route
    # (`ledger_ops.remove_proposal_siblings`), so without the persisted
    # examples `hook_activation._examples_for` would have nothing to
    # replay for ANY normally-routed record.
    meta = _hook_route_meta(hook, rel, script, data["examples"])
    snippet = settings_snippet(list(hook["tools"]), spec.target.name, event=hook_event(hook))
    if os.name == "nt":
        snippet = _native_snippet(hook, spec.target.name, record.id)
    return _HookRoute(spec=spec, meta=meta, snippet=snippet, script=script)


def _prepare_sheet_hook(
    home: Path, bucket_dir: Path, record: Record, hook_input: object, *, by: str | None
) -> _HookRoute:
    """U3b (2026-09-28): a hook route whose compile input rides the sheet
    item (the steward's or the overseer's own decision, S-72) instead of an
    analyst proposal. The SAME integrity chain the one-motion path runs,
    reused, not copied (:func:`_prepare_one_motion_hook`): the script bytes
    are generated by the CLI from the hook block (anything the caller wrote
    as ``script`` is overwritten), the whole input is schema-validated and
    secret-scanned, and the examples are replayed against the exact bytes
    before anything commits. A refusal that says the input itself is wrong
    (a failed replay, an invalid hook block) is a :class:`SheetLineError`:
    the line is the deciding agent's to fix."""
    if not isinstance(hook_input, dict):
        raise SheetLineError(
            f"route {record.id}: `hook` must be a mapping with rationale, "
            "hook {tools, path_regex, deny_message} and examples {allow, deny} "
            "(or, for a warning hook, hook {mode: warn, event, tools, path_regex, "
            "warn_message} and examples {allow, warn})"
        )
    data = {"model": f"{by or 'human'}-sheet", **hook_input}
    try:
        return _prepare_one_motion_hook(home, record, bucket_dir, data)
    except (SecretRefusal, NeedsPerson, SheetLineError, DestinationUnavailable):
        raise
    except VerbError as exc:
        raise SheetLineError(str(exc)) from exc


#: The lines a hook ROUTE prints about what is left. The prefixes are
#: shared with :func:`without_hook_manual_steps`, which removes them from a
#: route's notes when the activation that follows has already done the work
#: (S-102): one place renders the text and one place recognises it,
#: so the two cannot drift.
#:
#: Congruence M4 (attention round, design r2 §3.9): the route no longer hands
#: anyone two manual steps (./install.sh, then a settings.json edit). One
#: verb does all three -- place the symlink, register settings.json, verify
#: -- and an agent may run it (with --note from its shell), so the text
#: names `self-learn hook activate <id>`.
_HOOK_MANUAL_HEADER = (
    "hook routed — the guard is INERT until it is activated:"
)
_HOOK_MANUAL_STEP1 = "  run: self-learn hook activate"
_HOOK_MANUAL_STEP2 = "  the registration it writes to ~/.claude/settings.json"
_HOOK_PLACED_HEADER = (
    "hook placed — one manual step remains (the guard is INERT until it is done):"
)
_HOOK_PLACED_STEP = "  add this to ~/.claude/settings.json"


def _hook_manual_steps(
    snippet: str, name: str, *, placed: bool = False, record_id: str | None = None
) -> list[str]:
    """M3-11: the route ends by printing what is left before the hook acts --
    the hook is inert by design until activated. M4 (attention round): that
    is one command, ``self-learn hook activate <record_id>``, which places the
    ``~/.claude/hooks/<name>`` symlink, registers it and verifies it; the
    snippet it registers is shown for reference. S-73: the line names the
    event the snippet registers under (a warning hook may be
    ``PostToolUse``), read back from the snippet itself so the two can never
    disagree.

    ``placed=True`` (S-102): the symlink is already in place (an activation
    ran with ``overseer.hook_activation`` off), so only the settings.json
    registration is still owed — the text says one step, never asks for
    ``./install.sh``."""
    event = next(iter(json.loads("{" + snippet + "}")))
    if placed:
        return [
            _HOOK_PLACED_HEADER,
            f"{_HOOK_PLACED_STEP} (hooks, under {event}):\n     {snippet}",
        ]
    target = record_id or "<id>"
    if os.name == "nt":
        # Native Windows (fix round 1, w5-activation n1): activation there
        # writes a rule file and registers self-learn-hook.exe for it.
        rule = name.removesuffix(".sh") + ".rule.json"
        return [
            _HOOK_MANUAL_HEADER,
            f"{_HOOK_MANUAL_STEP1} {target} — it writes the ~/.claude/hooks/{rule} "
            "rule file, registers self-learn-hook.exe to run it and verifies it "
            '(from an agent\'s shell add --note "<why>")',
            f"{_HOOK_MANUAL_STEP2} (hooks, under {event}):\n     {snippet}",
        ]
    return [
        _HOOK_MANUAL_HEADER,
        f"{_HOOK_MANUAL_STEP1} {target} — it places the ~/.claude/hooks/{name} "
        "symlink, registers it and verifies it (from an agent's shell add "
        '--note "<why>")',
        f"{_HOOK_MANUAL_STEP2} (hooks, under {event}):\n     {snippet}",
    ]


def _native_snippet(hook: dict, name: str, record_id: str) -> str:
    """The settings.json entry native Windows activation registers for this
    route (fix round 1, w5-activation n1), in :func:`settings_snippet`'s
    shape: the exec-form handler running ``self-learn-hook.exe evaluate``
    on the rule file, never a shell command naming the script."""
    from . import hook_activation, selfcheck

    rule = selfcheck.claude_runtime_dir() / "hooks" / hook_activation.rule_file_name(name)
    entry = hook_activation.rule_hook_entry(
        hook_activation.hook_program(), rule, hook_mode(hook), record_id
    )
    item = {"matcher": hook_activation.registered_matcher(hook), "hooks": [entry]}
    return f"{json.dumps(hook_event(hook))}: [{json.dumps(item)}]"


def without_hook_manual_steps(notes: list[str]) -> list[str]:
    """*notes* minus the route's manual-steps lines (S-102).

    A hook route that an activation follows in the same item has nothing
    left for a person to do that the activation's own receipts do not say:
    when the activation registered the hook, nothing; when it only placed
    it (``overseer.hook_activation`` off), its own "delegated" receipt names
    the one step left. Printing the route's "two manual steps remain" next
    to that was false output (the 2026-10-18 overseer report said it after
    doing both). Every other note line is kept."""
    return [
        n
        for n in notes
        if not n.startswith(
            (_HOOK_MANUAL_HEADER, _HOOK_MANUAL_STEP1, _HOOK_MANUAL_STEP2)
        )
    ]


def _hook_scope_kind(record: Record) -> str:
    """The compile-record ``scope_kind`` a hook-routed record's script
    resolves under — same derivation :func:`_resolve_hook_target` has
    always used inline (D-3 completion, code gate r1 fold: pulled out
    here so every OTHER site that needs a hook's ``scope_kind`` for a
    record resync — a removal, a repair — computes it the SAME way,
    never a second, drifting copy of the rule)."""
    return "skill" if record.scope.startswith("skill:") else record.scope


def hook_script_in_place(target: Path, script: str) -> bool:
    """The approved script is present and executable where required."""
    current = (
        target.read_text(encoding="utf-8") if target.is_file() else None
    )
    executable = target.is_file() and bool(target.stat().st_mode & 0o100)
    if os.name == "nt":
        # Windows keeps no execute bit (``st_mode`` shows one only for .exe,
        # .bat, .cmd and .com), and the guard runs there through its rule
        # file, never this script (lane w5-activation): byte-identical text
        # is unchanged, or every recompile would rewrite every guard.
        executable = True
    return current == script and executable


def _write_hook_script(target: Path, script: str) -> HookApplyResult:
    """Write the APPROVED bytes (verbatim — M3-2) + executable bit.
    Idempotent: byte-identical executable content reports unchanged.

    Sprint 2 M-I (D6): the hook-script class — ``fsops.atomic_write``
    with an explicit ``mode=0o755`` (every rwx bit set regardless of
    umask or whatever the PREVIOUS script's mode was), atomic and
    fsync'd, symlinks refused (the default)."""
    if hook_script_in_place(target, script):
        return HookApplyResult(path=target, changed=False)
    target.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(target, script, mode=0o755)
    return HookApplyResult(path=target, changed=True)


def _hook_script_location(
    home: Path, record: Record, warnings: list[str]
) -> tuple[Path, Path, str, str] | None:
    """PRE-FLIGHT the M3-4 rollback: where the routed record's script
    lives. Returns (host_repo, script_path, rel, mode), or None (with a
    loud warning) when the record carries no script_path."""
    meta = (record.routing or {}).get("hook") or {}
    rel = meta.get("script_path")
    if not rel:
        warnings.append(
            f"{record.id} is hook-routed but carries no routing.hook."
            "script_path — remove its guard script by hand"
        )
        return None
    hosts = load_hosts(home)
    if hosts.skills_root is None:
        raise VerbError(
            "no skills root registered — cannot locate the hook script to "
            "remove; self-learn host add <path> --skills-root"
        )
    root = _gate_host(home, hosts.skills_root, "skills-root")
    return root, root / rel, rel, host_mode(home, root, registration="skills-root")


def _residual_notes(exc: BaseException) -> list[str]:
    """Fold r3, S1: every note attached to ``exc`` (e.g. by
    :func:`hook_activation._undo` via ``add_note``) and to
    ``exc.__cause__`` — ``str(exc)`` never includes ``__notes__``, so a
    caller that builds its message from ``str(exc)`` alone silently
    drops exactly the residual-effect reporting fold r2 built (gate
    round-3 SHOULD-FIX 1). Order: ``exc``'s own notes first, then its
    cause's."""
    notes: list[str] = list(getattr(exc, "__notes__", None) or [])
    cause = exc.__cause__
    if cause is not None:
        notes.extend(getattr(cause, "__notes__", None) or [])
    return notes


def _residual_message(exc: BaseException) -> str:
    """``str(exc)`` joined with every line :func:`_residual_notes`
    finds — the single place :func:`hook_activate`/
    :func:`hook_deactivate` build a ``VerbError`` message from a caught
    :class:`hook_activation.HookActivationError` so the residual text
    reaches ``_cmd_hook``'s stderr (and the ``--json`` error envelope,
    which prints this same string)."""
    return "\n".join([str(exc), *_residual_notes(exc)])


def _hook_commit_or_undo(
    home: Path,
    record_id: str,
    result: "hook_activation.ActivationResult",
    event: str,
    message: str,
    *,
    by: str | None = None,
    note: str | None = None,
) -> tuple[list[Path], str]:
    """Fold r1, F2(b): *by* — pre-validated by the caller
    (:func:`hook_activate`, before any lock) — rides the commit body as
    its own final ``By: <actor>`` paragraph, through the SAME
    :func:`_body_with_by_trailer` every other resolution verb already
    uses; ``None`` (a person's own terminal) leaves the body exactly as
    before this fold. S-102: :func:`hook_deactivate` takes *by*
    too, so an agent shell's call is stamped ``By: agent`` like the rest.

    Fold r2, item B: wraps the ledger-side write
    (``Record.write``/:func:`_commit_ledger`) around a runtime
    activation/deactivation that has ALREADY landed. A raise here calls
    :func:`hook_activation._undo` against ``result.progress`` — exactly
    what THIS call did — and re-raises the ORIGINAL exception (with any
    residual-effect notes attached), UNLESS the ledger's own ``HEAD``
    advanced despite the raise (read via :func:`gitops.head_sha`, once
    right before the commit attempt and again inside the ``except``):
    when it did, the commit may have actually landed (e.g. ``git
    commit`` created the object and moved ``HEAD`` before something in
    the calling process's OWN bookkeeping raised), so the runtime change
    is KEPT — an activated hook a ledger record fails to fully describe
    is a smaller problem than silently deactivating a guard the record
    says is live — and the uncertain outcome is raised as its own
    :class:`VerbError` instead of being undone.

    Fold r3, S2: the ``try`` now starts above ``find_record_path`` — a
    raise from ``find_record_path``/``Record.from_path``/
    ``append_history`` used to sit OUTSIDE it entirely, so it skipped
    :func:`hook_activation._undo` altogether and left the runtime change
    live with no ledger record at all (gate round-3 SHOULD-FIX 2, probe
    PF). The ``except``-side ``head_sha`` read is now its OWN inner
    ``try``: if reading the post-failure ``HEAD`` itself raises, this
    falls through to the undo rather than skip it (probe PH2) — treating
    an unreadable ``HEAD`` as "uncertain, assume the commit did not
    land" is the over-cautious direction; treating it as "the commit
    landed, keep the runtime change" on nothing more than a failed read
    would be the dangerous one."""
    # S-109 (cures CU-2): the stated reason, when given, opens
    # the body; the receipts follow.
    commit_body = _body_with_by_trailer(
        "\n\n".join(part for part in (note, "\n".join(result.receipts)) if part), by
    )
    head_before = gitops.head_sha(home)
    try:
        path = ledger_ops.find_record_path(home, record_id)
        record = Record.from_path(path)
        # S-203, W-453: which system and which machine did it, so a shared
        # ledger can tell another machine's guard from one this machine lost
        # (`os_fit.guard_history_reason`).
        from . import os_fit

        installation = os_fit.this_installation()
        record.append_history(event, {
            "note": result.backup_note, os_fit.PLATFORM_KEY: os_fit.this_platform(),
            os_fit.MACHINE_KEY: telemetry.actor(),
            **({os_fit.INSTALLATION_KEY: installation} if installation is not None else {}),
        })
        record.write(path)
        return _commit_ledger(home, [path], message, commit_body)
    except BaseException as exc:
        try:
            head_after = gitops.head_sha(home)
        except Exception:  # noqa: BLE001 - fold r3, S2: uncertain -> undo
            head_after = head_before
        if head_after != head_before:
            raise VerbError(
                f"{message}: the ledger commit landed ({head_before[:7]} -> "
                f"{head_after[:7]}) but a later step failed — KEEPING the "
                f"runtime change (uncertain receipt, verify by hand): {exc}"
            ) from exc
        assert result.progress is not None
        residual = hook_activation._undo(result.progress)  # noqa: SLF001
        for line in residual:
            exc.add_note(line)
        raise


def _prune_hook_backups(
    claude_dir: Path, result: "hook_activation.ActivationResult"
) -> str | None:
    """Fold r2, item A: backup pruning moves OUT of
    :func:`hook_activation.activate` entirely — run here, in the verb,
    only AFTER :func:`_commit_ledger` has succeeded (still inside the
    SAME ``_ledger_write`` span, so ``tests/test_lock_invariant.py``'s
    walker still sees the removal as lock-reachable, through the one raw
    writer). A pruning failure is its OWN receipt line, never an
    activation failure — the activation already committed successfully
    by the time this runs, and disk cleanup afterward failing must never
    read as though the activation itself had."""
    if result.backup_path is None:
        return None
    try:
        # Fold r3, N8: sort by the backup's own INTEGER suffix, not by
        # the path's string form — a plain `sorted()` only agrees with
        # numeric order while every `time.time_ns()` suffix has the
        # same digit count (true until ~2286; gate round-3 NIT 8), after
        # which "oldest first" silently inverts.
        existing = sorted(
            claude_dir.glob("settings.json.self-learn-bak.*"),
            key=lambda p: int(p.name.rsplit(".", 1)[-1]) if p.name.rsplit(".", 1)[-1].isdigit() else 0,
        )
        keep = hook_activation._BACKUP_KEEP  # noqa: SLF001
        stale = tuple(existing[: max(0, len(existing) - keep)])
        if not stale:
            return None
        hook_activation._write_claude_runtime(prune_backups=stale)  # noqa: SLF001
        return f"pruned {len(stale)} old settings.json backup(s)"
    except OSError as exc:
        return f"backup pruning failed (not an activation failure): {exc}"


def hook_activate(
    home: Path | str,
    record_id: str,
    *,
    register: bool = True,
    no_push: bool = False,
    by: str | None = None,
    note: str | None = None,
) -> VerbResult:
    """13 §7.4 — the human path: ``self-learn hook activate <id>``
    always performs every step (placed, registered, activation-
    checked) regardless of ``overseer.hook_activation``; only the
    overseer's own call (O-2b, ``batch._dispatch``) ever passes
    ``register=False`` — it reads the ``overseer.hook_activation`` gate
    itself and forwards it here as this keyword; this verb's own
    default (``True``) keeps the human path exactly as it was before
    O-2b, and the CLI's ``self-learn hook activate`` never passes
    anything but the default either. ``register=False`` performs step 1
    (placed) only and returns the delegated-and-switched-off receipt —
    see :func:`hook_activation.activate`'s own docstring for the three
    steps. Fold r1, D-b (Opus B2 / Astra 3, 5): the runtime-dir write
    (:func:`hook_activation.activate`) happens INSIDE the ledger lock
    span, right after :func:`intents.announce_recovered` — exactly
    where :func:`route` performs its own host writes — so a live STOP
    refuses BEFORE this call ever runs, never after it has already
    mutated the user's Claude runtime directory. A concurrent editor
    that is not self-learn (a human hand-editing settings.json in an
    editor at the same moment) cannot be serialised by this lock —
    ``hook_activation``'s own module docstring states that bound
    plainly. Fold r2: the ledger write itself is now wrapped by
    :func:`_hook_commit_or_undo` (item B — a later failure undoes the
    runtime change, unless the commit landed anyway) and backup
    pruning runs AFTER the commit via :func:`_prune_hook_backups`
    (item A).

    ``by`` (fold r1, F2(b)): validated against the SAME closed set
    every other verb's ``by`` uses (:func:`_by_trailer`), BEFORE any
    lock is taken — the human path (the CLI's own ``hook activate``)
    passes none and is unaffected; only ``batch._dispatch``'s overseer
    path ever names one, rendered as the ``hook-activated`` ledger
    commit's own final ``By:`` paragraph (git trailer semantics) by
    :func:`_hook_commit_or_undo`."""
    home = Path(home)
    from . import selfcheck  # deferred: selfcheck imports verbs at its own top

    _by_trailer(by)  # validates *by*; raises before any lock is taken
    _scan_or_refuse([], note)  # S-109: the stated reason rides the body
    claude_dir = selfcheck.claude_runtime_dir()
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            try:
                result = hook_activation.activate(
                    home, record_id, claude_dir=claude_dir, register=register
                )
            except hook_activation.HookActivationError as exc:
                # Fold r3, S1: fold the residual-effect notes in, or a
                # cleanup that itself failed reads to the person running
                # this as though nothing happened at all.
                raise VerbError(_residual_message(exc)) from exc
            message = f"self-learn: hook activate {record_id}"
            staged, sha = _hook_commit_or_undo(
                home, record_id, result, "hook-activated", message, by=by, note=note,
            )
            prune_note = _prune_hook_backups(claude_dir, result)
        push = _push_ledger(home, no_push)
        receipts = list(result.receipts)
        if prune_note is not None:
            receipts.append(f"pruned: {prune_note}")
        return VerbResult(
            action="hook-activate",
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
            post_notes=receipts,
            hook_registered_entry=result.hook_registered_entry,
            hook_script_path=result.hook_script_path,
            hook_script_sha256=result.hook_script_sha256,
            hook_replay=result.replay,
            hook_reload_caveat=result.reload_caveat,
        )
    finally:
        hold.release()


def hook_deactivate(
    home: Path | str,
    record_id: str,
    *,
    no_push: bool = False,
    by: str | None = None,
    note: str | None = None,
) -> VerbResult:
    """13 §7.4: reverses :func:`hook_activate` — removes the symlink
    (only if it points at the expected target) and surgically removes
    only this hook's own settings.json registration (fold r1, D-a: a
    whole-file backup restore would silently roll back every OTHER
    registration made since — never done), then writes
    ``hook-deactivated``. Unattended-callable under the same §7.2a.5
    contract as every other ledger-write verb. Fold r1, D-b: the
    runtime-dir write (:func:`hook_activation.deactivate`) happens
    INSIDE the ledger lock span, right after
    :func:`intents.announce_recovered` — exactly like
    :func:`hook_activate` above — so a live STOP refuses before this
    call ever runs. Fold r2: the same :func:`_hook_commit_or_undo` wrap
    as ``hook_activate`` (item B/C)."""
    home = Path(home)
    from . import selfcheck  # deferred: selfcheck imports verbs at its own top

    _by_trailer(by)  # S-102: validates before any lock is taken
    _scan_or_refuse([], note)

    claude_dir = selfcheck.claude_runtime_dir()
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            try:
                result = hook_activation.deactivate(
                    home, record_id, claude_dir=claude_dir
                )
            except hook_activation.HookActivationError as exc:
                # Fold r3, S1: same join as hook_activate above.
                raise VerbError(_residual_message(exc)) from exc
            message = f"self-learn: hook deactivate {record_id}"
            staged, sha = _hook_commit_or_undo(
                home, record_id, result, "hook-deactivated", message, by=by, note=note,
            )
        push = _push_ledger(home, no_push)
        return VerbResult(
            action="hook-deactivate",
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
            post_notes=list(result.receipts),
        )
    finally:
        hold.release()


def _remove_hook_script(
    home: Path,
    removal: tuple[Path, Path, str, str],
    record_id: str,
    note: str | None,
    warnings: list[str],
    post_notes: list[str],
) -> str | None:
    """M3-4 host phase, mode-branched (U-hostmode PLAIN11): git mode
    ``git rm``s the script (same resolution flow — ledger committed
    first, host commit pinned ``… (hook removed)``); plain mode DEGRADES
    to ``Path.unlink`` — no ``git rm``, no commit (H-j, §2.3). Either way
    prints the un-registration reminder. A failure is loud, never a
    rollback (the ledger stays truth). Takes its OWN host lock (REC12:
    this call site is not lexically inside a caller's ``_ledger_write``
    block by the time it runs)."""
    host_repo, script, rel, mode = removal
    name = script.name
    post_notes.append(
        f"hook retired — finish by hand: remove the settings.json "
        f"hook entry for {name} (PreToolUse, or PostToolUse for a warning "
        f"hook) and the dead ~/.claude/hooks/{name} "
        "symlink (install.sh only adds links, it never removes them)"
    )
    if os.name == "nt":
        # Native Windows (lane w5-activation): an activated guard there is a
        # rule file and an exec-form entry, not a symlink.
        rule = name.removesuffix(".sh") + ".rule.json"
        post_notes[-1] = (
            "hook retired — finish by hand: remove the settings.json hook entry "
            f"that runs self-learn-hook.exe evaluate --rule <claude dir>\\hooks\\{rule} "
            "(PreToolUse, or PostToolUse for a warning hook) and that rule file"
        )
    if not script.is_file():
        warnings.append(
            f"hook script {script} already absent — nothing to remove"
        )
        return None
    try:
        path_scope = (gitops.literal_pathspecs() if os.name == "nt" and mode == "git"
                      else contextlib.nullcontext())
        with gitops.host_lock(host_repo, mode), path_scope:
            if mode != "git":
                # G1: never delete a file git tracks in a plain host (the
                # pre-flight refused it; its tracking may have changed).
                _refuse_unsafe_plain_paths(
                    [script], removal=True, deleting=True, skills_root=host_repo
                )
                script.unlink()
                return None
            snapshot = _snapshot_host_files([script])
            gitops._git(  # noqa: SLF001 — same module family
                host_repo, "rm", "-q", "--ignore-unmatch", "--", names.git_arg(host_repo, script)
            )
            if script.exists():
                # untracked script: plain unlink — nothing tracked changed,
                # so there is nothing to commit
                script.unlink()
                _record_host_result(home, script)
                return None
            try:
                sha = gitops.commit(
                    host_repo,
                    f"self-learn: apply {record_id} → {rel} (hook removed)",
                    body=note,
                    paths=[script],
                )
            except gitops.GitOpsError as exc:
                # 2026-09-28 (sweep 2 R3's rule, for a removal): a refused
                # commit (a pre-commit hook, a stale index.lock) must not
                # leave a staged deletion in the user's repo. The script is
                # put back and unstaged; the removal stays owed -- a
                # retired hook record whose script is still on disk is
                # exactly what `recompile` removes (m-4).
                undone = _undo_host_write(host_repo, snapshot, [script])
                _record_host_result(home, script, exc, ids=[record_id])
                warning = (
                    f"HOOK REMOVAL REFUSED after the ledger commit ({exc}) — "
                    f"{undone}; the removal of {script} is owed: run "
                    "`self-learn recompile` once the commit can land "
                    "(the ledger stays truth, H-2)"
                )
                print(f"self-learn: {warning}", file=sys.stderr)
                warnings.append(warning)
                return None
            _record_host_result(home, script)
            return sha
    except (gitops.GitOpsError, OSError, VerbError) as exc:
        warning = (
            f"HOOK REMOVAL FAILED after the ledger commit ({exc}) — remove "
            f"{script} by hand; the ledger stays truth (H-2)"
        )
        print(f"self-learn: {warning}", file=sys.stderr)
        warnings.append(warning)
        return None


def _target_matched_records(
    home: Path,
    target: Path | None,
    destinations: tuple[str, ...],
    *,
    user_claude_md: Path | str | None,
) -> list[Record]:
    """§3.2's C(T): every ROUTED record, across every bucket, whose
    ``managed_target_for`` resolution equals ``target`` — restricted to
    ``destinations`` (a candidate-pruning filter only; MEMBERSHIP itself
    is decided by target equality alone, never by destination or bucket,
    per §3.2 items 1-2). ``user_claude_md`` threads the caller's own
    resolution context into every candidate's resolution (§3.1(1)) — the
    SAME override that produced ``target`` in the first place, so a
    user-scope union built through a sandboxed override sees exactly the
    records that ALSO resolve through that override, never the operator's
    real default."""
    if target is None:
        return []
    records: list[Record] = []
    seen: set[str] = set()
    skill_targets: dict[str, Path | None] = {}
    for bucket in discover_buckets(home):
        resolved = bucket.path / "resolved"
        if not resolved.is_dir():
            continue
        for path in sorted(resolved.glob("lrn-*.md")):
            try:
                record = Record.from_path(path)
            except ledger_ops.UNREADABLE_RECORD_ERRORS:
                # unparseable resolved file: never a compile input -- incl.
                # frontmatter that is not YAML at all (N9, 2026-09-26)
                continue
            if record.id in seen or record.status != "routed":
                continue
            if (record.routing or {}).get("destination") not in destinations:
                continue
            if bucket.scope == "skill" and (record.routing or {}).get("destination") == "skill-md":
                if bucket.name not in skill_targets:
                    skill_targets[bucket.name] = managed_target_for(home, bucket, record)
                actual = skill_targets[bucket.name]
            else:
                actual = managed_target_for(home, bucket, record, user_claude_md=user_claude_md)
            if actual != target:
                continue
            seen.add(record.id)
            records.append(record)
    return records


def _compile_set(home: Path, spec: TargetSpec) -> list[Record]:
    """The compile set, read straight off disk (the ledger op commits
    FIRST now — no shadow copies; superseded old records already dropped
    out via the compiler's status filter)."""
    if spec.destination in ("skill-md", "new-skill"):
        # U-xscope: a skill-md route and a new-skill route can name the
        # SAME physical SKILL.md (every live plugin lays out
        # `plugins/<name>/skills/<name>/`, so skill_dir_for's glob and
        # new-skill's `plugins/<name>/skills/<name>/SKILL.md` formula
        # collide byte-for-byte) — filtering the compile set by
        # `spec.destination`/`spec.bucket_dir`/`spec.new_skill` alone (the
        # pre-fix shape) built DISJOINT sets for the two destinations, and
        # `compile_managed_text` regenerates the WHOLE section, so each
        # destination's compile DELETED the other's entries. The compile
        # set here is the UNION of every ROUTED record, across EITHER
        # destination and every bucket, whose `managed_target_for`
        # resolution is THIS spec's target — a single-role skill
        # degenerates to exactly the old per-destination set.
        target = spec.target.resolve() if spec.target is not None else None
        return _target_matched_records(
            home, target, ("skill-md", "new-skill"),
            user_claude_md=spec.user_claude_md,
        )
    if spec.scope_kind == "user":
        # U-xscope MAJOR 5 fold: target-matching here too (not a
        # `_routed_to` scope_pred filter), so `spec.user_claude_md` is
        # genuinely load-bearing on this leg exactly like the union
        # above — B1's blanking route ran through an un-threaded
        # override, and this is the other place one could hide.
        # `variant`/`rules_topic` need no separate filter: each
        # candidate's OWN `managed_target_for` resolution already varies
        # by its own variant/topic, so only records whose target equals
        # THIS spec's target (already variant-specific) ever match —
        # the partition survives for free, per §3.5.
        target = spec.target.resolve() if spec.target is not None else None
        return _target_matched_records(
            home, target, ("claude-md",), user_claude_md=spec.user_claude_md,
        )
    # project / skill-root claude-md: ONE file can serve BOTH roles — a
    # repo registered as project host AND skills root (the shipped
    # claude-skills shape). The compile set must be the UNION of every
    # scope that resolves to this file, or each route of one scope
    # ERASES the other scope's lines and recompile cannot restore them
    # (adversarial review 2026-07-17 finding 3; latent since M1). A
    # single-role host degenerates to exactly the old per-scope set.
    # U-hostmode MODE9/USER4: host_path is NEVER None after Phase 1 — the
    # highest-consequence of the retired 17-site overload (a wrong `None`
    # here silently blanked this UNION, which decides which records
    # compile into this target).
    host = spec.host_path.resolve()
    records: list[Record] = []
    seen: set[str] = set()
    for bucket in discover_buckets(home):
        if bucket.scope != "project":
            continue
        project = bucket_project_path(bucket.path)
        if project is None:
            continue
        if Path(project).resolve() != host:
            continue
        for r in _routed_to(
            [bucket.path], "claude-md", scope_pred=lambda s: s == "project",
            variant=spec.variant, rules_topic=spec.rules_topic,
        ):
            if r.id not in seen:
                seen.add(r.id)
                records.append(r)
    hosts = load_hosts(home)
    if (
        hosts.skills_root is not None
        and host is not None
        and Path(hosts.skills_root).resolve() == host
    ):
        skill_dirs = [
            b.path for b in discover_buckets(home) if b.scope == "skill"
        ]
        for r in _routed_to(
            skill_dirs, "claude-md", scope_pred=lambda s: s.startswith("skill:"),
            variant=spec.variant, rules_topic=spec.rules_topic,
        ):
            if r.id not in seen:
                seen.add(r.id)
                records.append(r)
    return records


def _rules_cofire(rules_dir: Path | None) -> dict[str, object]:
    """U-glob §5.3: the co-firing datum for one resolved rules directory
    — which topic globs COULD match the same file, decided SYMBOLICALLY
    (:func:`ledger_ops.globs_may_intersect`, §5.2), no filesystem access
    beyond reading the topic files' own text. `max_fanin` is an UPPER
    BOUND (pairwise intersection does not compose), not a guarantee some
    single real file matches every counted topic.

    Membership of ``unpathed`` is decided by ``has_paths_key`` returning
    False — the RAW-KEY predicate, never :func:`read_paths_frontmatter`
    (which normalizes ``paths: []`` / ``paths: null`` / a scalar all
    down to the same falsy ``()`` as "no key at all") — so a topic that
    DOES carry a (possibly malformed) ``paths:`` key lands in ``topics``
    with an empty pattern set, never in ``unpathed`` (§5.3)."""
    topics: dict[str, tuple[str, ...]] = {}
    unpathed: list[str] = []
    if rules_dir is not None and rules_dir.is_dir():
        for topic_file in sorted(rules_dir.glob("*.md")):
            try:
                text = topic_file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                # §6.7: an unreadable/undecodable topic file is skipped
                # — its stem lands in neither list, the same degradation
                # discipline surface_fill already applies elsewhere.
                continue
            stem = topic_file.stem
            if has_paths_key(text):
                topics[stem] = read_paths_frontmatter(text)
            else:
                unpathed.append(stem)
    topic_names = sorted(topics)
    pairs: list[list[str]] = []
    fanin = dict.fromkeys(topic_names, 0)
    for idx, a in enumerate(topic_names):
        for b in topic_names[idx + 1 :]:
            if any(
                globs_may_intersect(p, q) for p in topics[a] for q in topics[b]
            ):
                pairs.append([a, b])
                fanin[a] += 1
                fanin[b] += 1
    if topic_names:
        max_fanin = len(unpathed) + max(1 + fanin[name] for name in topic_names)
    else:
        max_fanin = len(unpathed)
    return {
        "topics": topic_names,
        "unpathed": sorted(unpathed),
        "pairs": pairs,
        "max_fanin": max_fanin,
    }


def surface_fill(
    home: Path,
    bucket_dir: Path,
    scope: str,
    *,
    user_claude_md: Path | str | None = None,
    cache: dict | None = None,
) -> dict[str, dict]:
    """09 §11 Y-20 / 08 §1 `surface_fill` field: a READ-ONLY loaded-surface
    fill probe over the two PROBED managed-section destinations
    (:data:`SURFACE_FILL_PROBED_DESTINATIONS`) — ``reference`` is never
    COMPILE-probed (F1); U-cap §6.3 adds it as a separate read-rate KEY,
    sourced from `report.reference_read_verdict`, never from a compile.

    For each probed destination: resolve the target through the existing
    :func:`_resolve_target` in E-17 read-only mode (``check_dirty=False``
    — no dirty-abort, no host-mutation preflight; the SAME scope rules the
    `o`-cycle honors, no second scope definition). ANY :class:`VerbError`
    — scope-invalid, missing ``SKILL.md``, unregistered host, an unsound
    registered host, no skills root registered — omits that destination's
    key entirely (never a zero, never a guess; F5). A target that exists
    on disk but carries no managed-section markers yet (bootstrap) or does
    not exist on disk yet (first route to a fresh CLAUDE.md) reads as
    empty text, which :func:`compilers.compile_managed_text` reports as
    ``entries: 0`` / ``words: 0`` — a fully-available surface.

    The compile set is the records ALREADY routed to that target
    (:func:`_compile_set`); :func:`compilers.compile_managed_text` filters
    to ``status == "routed"`` internally (``_eligible``), so a still-
    pending record — including the one this probe is being computed for
    — is never counted (no builder-side pending-exclusion filter needed,
    F8). Nothing here is capped, and there is no per-target override
    mechanism (U-cap).

    ``user_claude_md`` overrides the user-scope target the same way
    :func:`route` accepts it (defaults to :data:`DEFAULT_USER_CLAUDE_MD`,
    the real user-scope canon file — the correct real destination to
    report fill for; test callers override it, same idiom as every other
    ``_resolve_target`` call site).

    ``cache`` memoizes one ``(SectionResult, whole_file_word_count)`` pair
    per resolved target path — pass the SAME dict across every record in
    one CLI invocation so records sharing a target (e.g. every record in
    one skill bucket, or every user-scoped record) pay for the compile
    exactly once (08 §1 (e)). The `reference` read-rate verdict (U-cap
    §6.3) is memoized in the SAME dict under the key
    ``("refread", home.resolve())`` — a shape that cannot collide with a
    target path, mirroring the existing ``("cofire", rules_dir.resolve())``
    key — so it too is computed once per CLI invocation."""
    if cache is None:
        cache = {}
    from .report import TOKENS_PER_WORD_EST  # deferred: same-family reuse

    result: dict[str, dict] = {}
    for destination in SURFACE_FILL_PROBED_DESTINATIONS:
        try:
            spec = _resolve_target(
                home,
                bucket_dir,
                scope,
                destination,
                None,
                user_claude_md=user_claude_md,
                check_dirty=False,
            )
            target = spec.target
            if target is None:  # reference-shaped spec — never reached
                continue  # here, kept defensive (TargetSpec.target is Optional)
            key = target.resolve()
            if key not in cache:
                # blind-review F2: the read + compile step is inside the
                # SAME try as the resolve — a corrupted managed-section
                # marker pair (CompileError) or an unreadable/undecodable
                # target (OSError/UnicodeDecodeError) is exactly as
                # degradable as a VerbError (scope-invalid, missing
                # SKILL.md, unregistered host): omit this destination's
                # key and move on, never let one broken target's read
                # crash the WHOLE `list --json` call for every record —
                # that would blank the Detail page's entire proposal/why
                # region for every OTHER record sharing that target too.
                text = target.read_text(encoding="utf-8") if target.is_file() else ""
                section = compile_managed_text(text, _compile_set(home, spec))
                cache[key] = (section, len(text.split()))
        except (VerbError, CompileError, OSError, UnicodeDecodeError):
            continue
        section, file_words = cache[key]
        file_tokens_est = round(file_words * TOKENS_PER_WORD_EST)
        managed_share = (
            round(section.word_count / file_words, 3) if file_words else None
        )
        entry = {
            "entries": section.entry_count,
            "words": section.word_count,
            "load_class": (
                "unconditional" if destination == "claude-md" else "conditional"
            ),
            "file_words": file_words,
            "file_tokens_est": file_tokens_est,
            "managed_share": managed_share,
        }
        if destination == "claude-md":
            # A2 §8/P-A9 + U-glob §5.3/§5.4: `spec` here is the PLAIN
            # (variant=None) claude-md target (this probe never threads
            # a variant), so its rules dir is derived off that target's
            # own parent (§2.1) — a missing directory counts 0 (no
            # builder-side special case needed: a skill-root scope's
            # rules dir never exists, since skill-scope rules are
            # deferred, §9).
            if scope == "user":
                rules_dir = _user_rules_dir(target)
            else:
                # U-hostmode MODE9: host_path is never None — this used
                # to be the `is not None` branch-select; "skill-root"
                # never had one anyway (deferred, §9), so this stays the
                # unconditional project/skill-root leg.
                rules_dir = _project_rules_dir(spec.host_path)
            entry["rules_topic_count"] = (
                len(list(rules_dir.glob("*.md")))
                if rules_dir is not None and rules_dir.is_dir()
                else 0
            )
            # U-glob §6.7: memoized per RESOLVED rules directory in the
            # same cache dict surface_fill already threads, under a key
            # that cannot collide with a target path — otherwise
            # `list --json` recomputes the whole co-firing graph once
            # per record.
            cofire_key = (
                ("cofire", rules_dir.resolve()) if rules_dir is not None else None
            )
            if cofire_key is not None and cofire_key not in cache:
                cache[cofire_key] = _rules_cofire(rules_dir)
            cofire = cache[cofire_key] if cofire_key is not None else _rules_cofire(None)
            entry["rules_cofire"] = cofire
            # U-cap §4.6/§6.1: the escalation is now its own report-only
            # field, never an OR-in onto a cap that no longer exists.
            # NIT N3 (code gate r1): this used to be its OWN constant
            # (`_COFIRE_CROWDED_THRESHOLD`), duplicating report.py's
            # `_COFIRE_MAX_FANIN_ADVISORY` -- same number (5), two names,
            # a drift risk if only one were ever tuned. Deferred import,
            # same-family reuse convention as `reference_read_verdict`
            # a few lines below.
            from .report import _COFIRE_MAX_FANIN_ADVISORY

            entry["cofire_crowded"] = cofire["max_fanin"] > _COFIRE_MAX_FANIN_ADVISORY
        result[destination] = entry

    # U-cap §6.3: the `reference` key — the ONE place this probe widens,
    # and deliberately NOT a compile probe (08 §1 F1 stands verbatim).
    try:
        from .report import reference_read_verdict  # deferred: same-family reuse

        refread_key = ("refread", home.resolve())
        if refread_key not in cache:
            cache[refread_key] = reference_read_verdict(
                home, datetime.now(timezone.utc).date()
            )
        verdict = cache[refread_key]
        result["reference"] = {
            "read_rate_state": verdict["read_rate_state"],
            "safe_overflow": verdict["safe_overflow"],
            "why": verdict["why"],
            "targets_zero_read": verdict["targets_zero_read"],
            "targets_total": verdict["targets_total"],
            # additive (beyond §6.3's minimal field list): the UI's "ok"
            # state phrasing (§6.6) needs the read count; sourced straight
            # from the verdict, never recomputed.
            "reads_30d_total": verdict["reads_30d_total"],
        }
    except Exception:
        # F5 posture, generalized: ANY failure computing the verdict omits
        # the `reference` key entirely — never a zero, never a guess, and
        # never a crash of the whole `list --json` call.
        pass

    return result


@dataclass(frozen=True)
class _Retirement:
    """Pre-flighted host-side cleanup for a ROUTED record being retired
    (standalone supersede, supersede-completion-at-route, graduate, and
    Phase 2's ``reroute``): the doc target whose compiled entry must
    drop, the hook script to remove (M3-4), or the references FILE
    whose ``## <day> — <id>`` block must be removed (U-verbs S-54 /
    §3.5 / §4.5 — reference retirement made real; RER1-RER7). At most
    one of the THREE is set; all None means the record has no host
    presence to clean (pending, or a destination this build does not
    track)."""

    spec: TargetSpec | None = None
    removal: tuple[Path, Path, str, str] | None = None
    #: U-verbs: the resolved references FILE whose ``## <day> — <id>``
    #: block must be removed, plus the spec that resolved it (the host
    #: phase needs ``host_path``/``mode`` for ``gitops.host_lock`` and
    #: the compile record). Set ONLY for ``destination == "reference"``.
    reference: tuple[Path, TargetSpec] | None = None


def _retirement_preflight(
    home: Path,
    record: Record,
    bucket_dir: Path,
    warnings: list[str],
    *,
    user_claude_md: Path | str | None = None,
    after_route: "tuple[TargetSpec, Record] | None" = None,
) -> _Retirement:
    """Resolve a retiring record's host-side cleanup BEFORE any commit
    (doc 13 §4 step c — the standalone supersede verb has always done
    this; route's ``teach --supersedes`` completion, graduate and
    ``reroute`` now share it, closing the stale-line gap found live
    2026-07-16: a cross-surface supersede left the old advisory in
    canon with no repair path). Raises (refusal, nothing committed)
    when the old record's host is unsound.

    U-verbs S-54 (RER6): the ``reference`` branch is the one this build
    used to skip entirely — a bare ``_Retirement()`` for every
    reference-routed record, "references are append-only". They are no
    longer append-only for their own lifetime (§3.5): a
    graduate/supersede/reroute now retires the record's own entry block
    through the SAME shared path every other destination already used,
    never a per-verb branch (the M46 mutation's own wrong shape).

    SH2 + S-80: that branch's tracked-file check is the shelf retirement's
    own (:func:`_refuse_unsafe_shelf_retirement`), on the plan the ledger's
    prediction and the host write share (:func:`_shelf_retirement_plan`):
    it refuses here, before the ledger commit, exactly when the host write
    would -- the pointer file whose pointer an emptied shelf loses
    included. *after_route* is the route completing a ``teach
    --supersedes`` (its spec and record), whose own write lands first."""
    if record.status != "routed":
        return _Retirement()
    routing = record.routing or {}
    destination = routing.get("destination")
    if destination == "skill-md" and record.scope.startswith("skill:") and (bucket_dir / "meta.yaml").is_file():
        try:
            if project_skills.nothing_to_remove(home, bucket_dir / "meta.yaml", record.id):
                return _Retirement()
        except (HostsError, OSError, ValueError) as exc:
            raise DestinationUnavailable(str(exc)) from exc
    if destination in ("skill-md", "claude-md", "new-skill"):
        retiring = _Retirement(
            spec=_resolve_target(
                home,
                bucket_dir,
                record.scope,
                destination,
                routing.get("new_skill") if destination == "new-skill" else None,
                user_claude_md=user_claude_md,
                # A2 §4.4B note: this is a RETIREMENT read of the STORED
                # routing block (not a fresh route), so only variant/
                # rules_topic thread through — they are needed to resolve
                # the correct target PATH. rules_paths is deliberately
                # NOT threaded here: re-running the §5.1 zero-match
                # refusal against an OLD record's globs at retirement
                # time would risk blocking a legitimate supersede/
                # graduate over an unrelated stale glob — that
                # re-assertion is selfcheck's job (§5.2), not a
                # retirement preflight's.
                variant=routing.get("variant"),
                rules_topic=routing.get("rules_topic"),
                removal=True,  # G1: taking lines out is still a write
            )
        )
        assert retiring.spec is not None
        removal = _refuse_unsafe_tracked_removal(home, retiring.spec, record.id)
        if removal is not None:
            return _Retirement(spec=replace(retiring.spec, marker_removal=removal))
        return retiring
    if os.name == "nt" and destination == "hook":
        from ._windows_integration import refuse_hook

        refuse_hook(record.id)
    if destination == "hook":
        # S-71 fold: the first hosts.yaml read on this path. Wrapped HERE,
        # not inside `_hook_script_location`, whose other callers (hook
        # activation, recompile) handle its `HostsError` themselves.
        try:
            removal = _hook_script_location(home, record, warnings)
        except HostsError as exc:
            raise _hosts_unreadable(exc) from exc
        if removal is not None and removal[3] == "plain":
            # G1: deleting a file git tracks in a plain host is a change
            # git shows; deleting an untracked one is not.
            _refuse_unsafe_plain_paths(
                [removal[1]], removal=True, deleting=True, skills_root=removal[0]
            )
        return _Retirement(removal=removal)
    if destination == "reference":
        # Unguarded: the registry and region gates only. Its G1 step would
        # judge the shelf alone; the shelf retirement's own check, below,
        # judges exactly what this retirement changes.
        ref_spec = _resolve_target_unguarded(
            home,
            bucket_dir,
            record.scope,
            "reference",
            routing.get("reference_file"),
            user_claude_md=user_claude_md,
            # Same A2 §4.4B note as the managed branch above:
            # variant/rules_topic only — never rules_paths.
            variant=routing.get("variant"),
            rules_topic=routing.get("rules_topic"),
        )
        # `TargetSpec.target` is None for a reference spec (the file is
        # resolved through `refs_dir`/`ref_name` — see `_resolve_target`'s
        # own reference branch); the retirement's own file identity comes
        # from `reference_target_path`, the ONE mapping the write leg,
        # recompile and the drift check all share (audit 2026-07-16
        # BLOCKER 2, quoted again here so this is not a second lookup).
        # `refs_dir` is `Path | None` generically (TargetSpec's other
        # destinations never set it), but `_resolve_target`'s OWN
        # `destination == "reference"` branch always resolves a concrete
        # dir before returning -- never None here. Same invariant
        # `assert spec.target is not None` documents nearby for the
        # managed branches; this documents the reference one.
        assert ref_spec.refs_dir is not None
        ref_path = reference_target_path(ref_spec.refs_dir, ref_spec.ref_name)
        reference = (ref_path, ref_spec)
        _refuse_unsafe_shelf_retirement(
            reference,
            _shelf_retirement_plan(home, reference, record.id, after_route=after_route),
        )
        return _Retirement(reference=reference)
    return _Retirement()


def _default_shelf(ref_path: Path, spec: TargetSpec) -> bool:
    """Whether *ref_path* is the shelf :func:`compilers.compile_reference`
    creates itself (``references/LEARNINGS.md``, the destination a bare
    ``reference`` resolves to) rather than a named one a person made."""
    return spec.refs_dir is not None and ref_path == reference_target_path(spec.refs_dir, None)


def _read_text_or_none(path: Path | None) -> str | None:
    return path.read_text(encoding="utf-8") if path is not None and path.is_file() else None


def _predicted_pointer_text(
    home: Path, spec: TargetSpec, reference_path: Path, text: str | None
) -> str:
    """:func:`compilers.apply_pointer`'s final text for *spec*'s surface,
    computed over *text* (``None``: the surface does not exist yet, which
    apply_pointer creates empty) without writing -- its idempotence leg,
    then the same block arithmetic, with the ANC8 preamble choice the real
    write makes (:func:`_pointer_names_base`). Used only where a pointer
    write and an emptied shelf's pointer removal land on ONE surface in one
    motion, so the compile record can hold what the two leave together."""
    assert spec.pointer_surface is not None
    current = text or ""
    if _text_names_target(current, spec.pointer_surface, reference_path):
        return current
    line = pointer_line(
        pointer_token(spec.pointer_surface, reference_path), POINTER_LABELS[spec.scope_kind]
    )
    return compile_pointer_text(current, line, names_base=_pointer_names_base(home, spec))[0]


def _shelf_retirement_plan(
    home: Path,
    reference: tuple[Path, TargetSpec],
    record_id: str,
    *,
    after_route: "tuple[TargetSpec, Record] | None" = None,
    then_route: "tuple[TargetSpec, Path] | None" = None,
) -> ShelfRetirement:
    """THE decision of a shelf retirement (REC7/REC9, S-77 (3) as amended,
    S-80): what taking *record_id*'s entry off its shelf writes -- the
    shelf's bytes afterwards, its pointer, its file -- over the shelf and its
    pointer surface as they are now (:func:`compilers.plan_shelf_retirement`,
    the same pure transforms the host write applies). Three callers, which
    must agree: the retirement pre-flight judges the files it changes before
    any lock (:func:`_retirement_preflight`), the ledger's prediction records
    them (:func:`_plan_shelf_retirement`), and the host phase judges them
    again and writes them (:func:`_retire_reference_host_phase`).

    Two callers write the SAME region in the same motion as the retirement,
    and the plan must hold what both writes leave:

    - *after_route* ``(spec, routed_record)``: the route that completes a
      ``teach --supersedes`` writes its own target FIRST (its host phase
      runs before the old record's retirement): onto the same shelf, its
      entry is appended before this one leaves -- so that shelf is never
      emptied, and its pointer file is never changed; onto the same pointer
      surface, its line is added before this one's goes. The pre-flight
      passes it too, so it judges what the host write will really change.
    - *then_route* ``(spec, reference_path)``: ``reroute`` retires the old
      placement FIRST and writes the new one after; when the new one is a
      shelf behind the same pointer surface, its line is added to the
      surface this removal leaves. That changes only the bytes recorded,
      never WHICH files the retirement changes, so the pre-flight (run
      before the new spec resolves) does without it.
    """
    ref_path, spec = reference
    surface = spec.pointer_surface
    shelf_text = _read_text_or_none(ref_path)
    surface_text = _read_text_or_none(surface)
    if after_route is not None:
        new_spec, routed = after_route
        if new_spec.destination == "reference" and new_spec.refs_dir is not None:
            new_ref = reference_target_path(new_spec.refs_dir, new_spec.ref_name)
            if new_ref == ref_path:
                appended = _expected_reference_region(new_spec, routed, new_ref)
                if appended is not None:
                    shelf_text = appended.decode("utf-8")
            if surface is not None and new_spec.pointer_surface == surface:
                surface_text = _predicted_pointer_text(home, new_spec, new_ref, surface_text)
    retirement = plan_shelf_retirement(
        ref_path,
        shelf_text,
        record_id,
        surface,
        surface_text,
        default_shelf=_default_shelf(ref_path, spec),
        shelf_is_link=ref_path.is_symlink(),
    )
    if then_route is not None and retirement.empty.surface_changed:
        new_spec, new_ref = then_route
        if surface is not None and new_spec.pointer_surface == surface:
            composed = _predicted_pointer_text(
                home, new_spec, new_ref, retirement.empty.surface_text
            )
            retirement = replace(
                retirement, empty=replace(retirement.empty, surface_text=composed)
            )
    return retirement


def _plan_shelf_retirement(
    home: Path,
    reference: tuple[Path, TargetSpec],
    record_id: str,
    *,
    after_route: "tuple[TargetSpec, Record] | None" = None,
    then_route: "tuple[TargetSpec, Path] | None" = None,
) -> ShelfRetirement:
    """The ledger-side PREDICTION of a shelf retirement's host write, made
    inside the leg's ledger write under the shelf host's lock (REC12):
    :func:`_shelf_retirement_plan`, the one decision the pre-flight and the
    host phase make too. Its own name, so a test can tell the prediction
    from those two."""
    return _shelf_retirement_plan(
        home, reference, record_id, after_route=after_route, then_route=then_route
    )


def _refuse_unsafe_shelf_retirement(
    reference: tuple[Path, TargetSpec], retirement: ShelfRetirement
) -> list[tuple[Path, str]]:
    """S-80 for a shelf retirement, judged on exactly the files it CHANGES
    (:meth:`compilers.ShelfRetirement.changes`): the shelf it rewrites and
    the pointer file whose pointer it removes must be files git ignores --
    each gets its line first, and is refused when git tracks it or the
    repo re-admits it; the shelf it DELETES is asked only whether git
    tracks it, since an untracked file's deletion publishes nothing. Every
    refusal is a removal (``needs-person``): no choice of destination moves
    lines that already sit in a file. A ``git`` host is not judged. Pure;
    returns the ``(repo, line)`` pairs the write needs first."""
    ref_path, spec = reference
    if spec.mode != "plain":
        return []
    rewritten, deleted = retirement.changes(ref_path, spec.pointer_surface)
    return _refuse_unsafe_plain_paths(
        rewritten, removal=True, deleted=deleted, skills_root=_skills_root_of(spec)
    )


def _shelf_retirement_records(
    home: Path,
    reference: tuple[Path, TargetSpec],
    record_id: str,
    *,
    by: str,
    intent: "intents.Intent | None" = None,
    after_route: "tuple[TargetSpec, Record] | None" = None,
    then_route: "tuple[TargetSpec, Path] | None" = None,
) -> list[Path]:
    """The compile-record entries a shelf retirement owes, written into the
    caller's ledger commit (REC9) before the host write, for every leg that
    takes an entry off a shelf (retire/graduate, supersede, reroute, a
    route completing ``teach --supersedes``, a reconsider's reject/defer).
    Both regions follow :func:`_plan_shelf_retirement`: the shelf's entry is
    rewritten to its new bytes, or DELETED when the shelf file goes; the
    pointer surface's entry is rewritten when the pointer changes, or
    DELETED when the whole block goes (a region that is gone keeps no
    entry, so the next write reads ``fresh``, never ``missing``/``edited``
    -- :func:`_resync_region_entry`'s ``delete``). Recorded in either host
    mode (a plain host's files are changed and recorded, never committed).

    S-80 (the gate's handoff note): the prediction applies the host write's
    own tracked-file check (:func:`_refuse_unsafe_shelf_retirement`) to the
    same plan. The pre-flight already refused every file it saw tracked;
    one tracked between the pre-flight and this prediction is refused here
    as the host write will refuse it -- the host write writes nothing -- so
    nothing is recorded either, and record and disk still agree. (A git
    failure while checking records nothing too: raising here, inside the
    ledger write, would strand its half-made commit.)

    One window is left (gate SH2b F4): a file tracked AFTER this prediction,
    between the ledger commit and the host write. The record already says
    the new state while the host write's check keeps every file as it was,
    so a region whose entry was dropped here reads ``unknown`` -- refused by
    every later write in a plain host -- and one re-recorded reads
    ``stale``, which passes. The repair is ``self-learn recompile --adopt
    <shelf>`` (``#pointer`` for the pointer surface), which accepts the
    region as it stands; the failure warning names each refused region
    (:func:`_refused_regions`)."""
    ref_path, spec = reference
    ref_observed = _observe_region_hash_at(ref_path, "reference")
    retirement = _plan_shelf_retirement(
        home, reference, record_id, after_route=after_route, then_route=then_route
    )
    try:
        _refuse_unsafe_shelf_retirement(reference, retirement)
    except (VerbError, gitops.GitOpsError):
        return []
    plan = retirement.empty
    post = retirement.shelf_text.encode("utf-8") if retirement.shelf_text is not None else None
    touched: list[Path] = []
    path = _resync_region_entry(
        home,
        host_path=spec.host_path,
        scope_kind=spec.scope_kind,
        mode=spec.mode,
        target=ref_path,
        region_kind="reference",
        expected=post,
        observed_hash=ref_observed,
        by=by,
        delete=plan.delete_shelf,
        intent=intent,
    )
    if path is not None:
        touched.append(path)
    surface = spec.pointer_surface
    if plan.surface_changed and surface is not None and plan.surface_text is not None:
        region = compiled.region_bytes(plan.surface_text, "pointer")
        path = _resync_region_entry(
            home,
            host_path=spec.host_path,
            scope_kind=spec.scope_kind,
            mode=spec.mode,
            target=surface,
            region_kind="pointer",
            expected=region,
            observed_hash=_observe_region_hash_at(surface, "pointer"),
            by=by,
            delete=region is None,
            intent=intent,
        )
        if path is not None and path not in touched:
            touched.append(path)
    return touched


def _retire_reference_host_phase(
    home: Path,
    reference: tuple[Path, TargetSpec],
    record_id: str,
    *,
    note: str | None,
    warnings: list[str],
) -> str | None:
    """Host phase of a REFERENCE retirement (U-verbs S-54 / RER2): takes
    the record's own entry block off its references file (the ledger
    commit already carried the SAME-commit compile-record prediction,
    :func:`_shelf_retirement_records`). When that leaves the shelf EMPTY --
    nothing but self-learn's header on it (S-77 (3) as amended,
    2026-10-07) -- its pointer line leaves the pointer surface, the whole
    block when no line is left, and a default shelf named by nothing is
    deleted outright, in the same host lock and the same host commit. What
    it writes is decided first (:func:`_shelf_retirement_plan`, the
    decision the pre-flight and the prediction made), then judged (S-80,
    :func:`_refuse_unsafe_shelf_retirement`: a plain host's rewritten files
    get their ignore lines, a tracked one refuses the whole write), then
    written. Self-contained (REC12: takes its OWN host lock, like
    :func:`_remove_hook_script` — this call site is not lexically inside
    the caller's :func:`_ledger_write` block by the time it runs). git mode
    commits (pinned subject `... (reference retired)`; a deleted shelf is
    committed as a deletion by the pathspec commit); plain mode degrades to
    an uncommitted write, the same posture every other plain-host write
    takes (PLAIN11/H-j).

    A refused git commit (a pre-commit hook, a stale ``index.lock``) is
    undone the way :func:`_host_phase` undoes its own (Sweep 2, R3,
    :func:`_undo_host_write`): every file this write touched is put back and
    unstaged, so nothing a person did not make is left in their tree and no
    later write reads the file as busy (``target-busy``, retried forever).
    That leaves the compile record -- committed with the ledger, before
    this -- describing the retired state while the host holds the old one.
    For a retirement run by itself that is the safer of the two wrong
    states: a region whose entry was dropped reads ``unknown`` and one
    re-recorded reads ``stale`` (its ``based_on_sha256`` is the restored
    bytes), and :func:`compiled.refuses` lets both through in git mode;
    leaving the write staged instead blocks every later write to the file
    and rides the person's next commit. It is NOT harmless when the
    retirement completes a ``teach --supersedes`` route (gate SH2b F2): the
    ``based_on_sha256`` hashes were observed before that route's own write,
    so the restored bytes -- which hold the route's write -- match neither
    hash and the region reads ``edited``, refused by every later write in
    either mode: the pointer when the old and new lessons sit on two
    shelves behind one CLAUDE.md, the shelf when they share it. ``self-learn
    recompile --adopt <shelf>`` (``#pointer`` for the pointer surface)
    accepts such a region as it stands, and the failure warning names each
    refused one (:func:`_refused_regions`). Re-recording the regions after
    the undo would avoid the refusal, but needs a ledger write after the
    host phase; that is not done here. Neither state is repaired by plain
    ``recompile``, which never takes a retired lesson out (it re-adds routed
    ones) -- the warning says so, and how to finish by hand."""
    ref_path, spec = reference
    # `refs_dir` is `Path | None` generically; this function only ever
    # receives a reference-destination `TargetSpec` (the caller's own
    # `_Retirement.reference` leg), so it is never None here -- same
    # invariant as `_retirement_preflight`'s own reference branch.
    assert spec.refs_dir is not None
    surface = spec.pointer_surface
    changed: list[Path] = []
    leaves_pointer = False
    step = "check"  # how far the host write got, for the failure warning
    try:
        with gitops.host_lock(spec.host_path, spec.mode):
            retirement = _shelf_retirement_plan(home, reference, record_id)
            rewritten, deleted = retirement.changes(ref_path, surface)
            changed = rewritten + deleted
            leaves_pointer = retirement.empty.surface_changed
            if spec.mode == "plain":
                # S-80: judged again under the lock (a file's tracking can
                # change since the pre-flight), each rewritten file's line
                # first; a refusal here writes nothing at all.
                _ensure_plain_excludes(
                    rewritten, removal=True, deleted=deleted, skills_root=_skills_root_of(spec)
                )
            # S-89: a tracked shelf or pointer file may lose lines, nothing more.
            tracked = _snapshot_tracked_removals(rewritten) if spec.mode == "plain" else {}
            touched: _TrackedSnapshot = (
                {p: e for p, e in _snapshot_host_files(changed).items() if e is not None}
                if tracked
                else {}
            )  # a retirement creates no file, so every file it touches existed
            snapshot = _snapshot_host_files(changed) if spec.mode == "git" else {}
            step = "write"
            if ref_path in rewritten:
                retire_reference(spec.refs_dir, record_id, dest=spec.ref_name)
            retire_empty_shelf(ref_path, surface, retirement.empty)
            if retirement.empty.note is not None:
                warnings.append(retirement.empty.note)
            if leaves_pointer and surface is not None:
                warnings.append(
                    f"reference pointer to {ref_path.name} removed from {surface} "
                    "(nothing but its header is left on the shelf)"
                )
            if deleted:
                warnings.append(f"removed {ref_path} (it held only its header)")
            if tracked:
                try:
                    _notice_tracked_removals(
                        home, spec,
                        _settle_tracked_removals(tracked, warnings, restore=touched),
                        tracked,
                    )
                except NeedsPerson:
                    step = "check"  # every touched file is back as it was
                    raise
            if spec.mode != "git" or not gitops.known_paths(spec.host_path, changed):
                return None
            step = "commit"
            try:
                gitops.stage(spec.host_path, changed)  # a deleted shelf is skipped here ...
                rel = ref_path.relative_to(spec.host_path)
                if os.name == "nt":  # the commit subject names it with slashes
                    rel = rel.as_posix()
                sha = gitops.commit(  # ... and its deletion committed by the pathspec
                    spec.host_path,
                    f"self-learn: apply {record_id} → {rel} (reference retired)",
                    body=note,
                    paths=changed,
                )
            except gitops.GitOpsError as exc:
                undone = _undo_host_write(spec.host_path, snapshot, changed)
                for path in changed:
                    _record_host_result(home, path, exc, ids=[record_id], reference=True)
                raise gitops.GitOpsError(f"{exc} — {undone}") from exc
            for path in changed:
                _record_host_result(home, path, ids=[record_id], reference=True)
            return sha
    except (gitops.GitOpsError, OSError, VerbError) as exc:
        warning = _reference_retirement_failure(
            exc, record_id, ref_path, surface if leaves_pointer else None,
            changed, step=step, git=spec.mode == "git",
            blocked=_refused_regions(
                home, spec,
                [(ref_path, "reference")]
                + ([(surface, "pointer")] if surface is not None else []),
            ),
        )
        print(f"self-learn: {warning}", file=sys.stderr)
        warnings.append(warning)
        return None


def _refused_regions(
    home: Path, spec: TargetSpec, regions: list[tuple[Path, str]]
) -> list[tuple[Path, str, str]]:
    """Which of *regions* (``(file, region kind)``) the compile-record check
    would refuse right now in *spec*'s host -- ``(file, kind, verdict)``
    each -- read the way :func:`_abort_if_region_unsound` reads them. Only
    a failure warning asks this, after its host lock is released: a region
    it cannot read or judge, for any reason, is left out, so the warning
    itself never fails."""
    refused: list[tuple[Path, str, str]] = []
    for target, kind in regions:
        try:
            if not target.is_file():
                continue
            region = compiled.region_bytes(target.read_text(encoding="utf-8"), kind)
            if region is None:
                continue
            entry = compiled.entry_for(
                compiled.load_record(
                    home, host_slug(home, spec.host_path, scope_kind=spec.scope_kind)
                ),
                compiled.region_key(spec.host_path, target, kind),
                region=kind,
            )
            verdict = compiled.verdict_for(entry, compiled.sha256_hex(region))
        except Exception:  # noqa: BLE001 -- the failure path must still warn
            continue
        if compiled.refuses(verdict, spec.mode):
            refused.append((target, kind, verdict))
    return refused


def _adopt_argument(target: Path, kind: str) -> str:
    """The ``recompile --adopt`` argument that names this region."""
    return f"--adopt {target}#pointer" if kind == "pointer" else f"--adopt {target}"


def _reference_retirement_failure(
    exc: BaseException,
    record_id: str,
    shelf: Path,
    surface: Path | None,
    changed: list[Path],
    *,
    step: str,
    git: bool,
    blocked: list[tuple[Path, str, str]] | None = None,
) -> str:
    """The warning a failed shelf-retirement host phase leaves (gate SH2
    finding 2, gate SH2b F1). It names every file the write touched, and
    then only repairs measured to work (``test_empty_shelf_pointer.py``,
    one test per failure shape):

    - the retirement itself cannot be run again -- the lesson is already
      retired, so any "re-run" in the cause's own text does not apply --
      and ``recompile`` never takes a retired lesson out;
    - *blocked* is each region the compile-record check refuses NOW
      (:func:`_refused_regions`): a refused commit's undo can leave one
      ``edited``, and a file tracked after the prediction leaves one
      ``unknown`` in a plain host. ``recompile --adopt`` accepts exactly
      those, as they stand on disk; with none, nothing later is blocked;
    - the retired entry (and its pointer line, when the shelf was to go
      empty) is taken out by hand, committed in a git host, and the edited
      files are then adopted the same way.

    It never advises deleting a shelf: one may hold a person's text."""
    blocked = blocked or []
    files = ", ".join(str(p) for p in changed) or str(shelf)
    lesson = f"{record_id}'s entry is still on {shelf}" + (
        f", and its pointer in {surface}" if surface is not None else ""
    )
    if step == "check":
        happened = f"nothing was written; {lesson}"
    elif step == "commit":
        happened = (
            f"{files} were put back as they were and unstaged; {lesson}"
            if "NOT fully undone" not in str(exc)
            else f"{files} could not all be put back -- check them; {lesson} or partly removed"
        )
    else:
        happened = f"the write stopped part-way through {files} -- check them"
    if blocked:
        named = " and ".join(
            f"{target}{'#pointer' if kind == 'pointer' else ''} reads `{verdict}`"
            for target, kind, verdict in blocked
        )
        adopt_now = " ".join(_adopt_argument(target, kind) for target, kind, _v in blocked)
        now = (
            f"Blocked now: {named}, so every later write to "
            f"{'it' if len(blocked) == 1 else 'them'} is refused until accepted as "
            f"{'it stands' if len(blocked) == 1 else 'they stand'}: "
            f"`self-learn recompile {adopt_now}`."
        )
    else:
        now = (
            "Nothing later is blocked: the compile-record check lets every later write "
            "to these files through."
        )
    by_hand = [(shelf, "reference")] + ([(surface, "pointer")] if surface is not None else [])
    for target, kind, _v in blocked:
        if (target, kind) not in by_hand:
            by_hand.append((target, kind))
    adopt_after = " ".join(_adopt_argument(target, kind) for target, kind in by_hand)
    pointer_line = f" and its pointer line from {surface}" if surface is not None else ""
    commit = " and commit" if git else ""
    return (
        f"REFERENCE RETIREMENT FAILED after the ledger commit ({exc}) — {happened}. "
        f"{record_id} stays retired in the ledger, so this retirement cannot be run "
        "again and no \"re-run\" above applies; `self-learn recompile` never takes a "
        f"retired lesson out. {now} To take the entry out as well, once the cause is "
        f"fixed: remove {record_id}'s entry block from {shelf}{pointer_line} by "
        f"hand{commit}, then run `self-learn recompile {adopt_after}`."
    )


def _retirement_host_phase(
    home: Path,
    retirement: _Retirement,
    record_id: str,
    *,
    note: str | None,
    message: str,
    warnings: list[str],
    post_notes: list[str],
    skip_target: Path | None = None,
    user_push: bool = True,
    receipt_retries: dict[Path, _CompileReceiptRetry] | None = None,
) -> tuple[str | None, Path | None]:
    """HOST phase of a retirement: recompile the doc target (the entry
    drops — the ledger already committed the resolution), ``git rm`` the
    hook script, or retire the record's entry from its references file
    (U-verbs S-54). ``skip_target`` short-circuits when the successor's
    own compile just regenerated the same file (same-target supersede:
    one compile is the whole story). Returns (host_sha, host_repo)."""
    if retirement.spec is not None:
        if skip_target is not None and retirement.spec.target == skip_target:
            return None, None
        _, host_sha = _host_phase(
            home,
            retirement.spec,
            record_id,
            routed_record=None,
            note=note,
            message=message,
            warnings=warnings,
            user_push=user_push,
            removal=True,
            receipt_retries=receipt_retries,
        )
        return host_sha, retirement.spec.host_path
    if retirement.removal is not None:
        if skip_target is not None and retirement.removal[1] == skip_target:
            # W-294: a hook re-placed with a new match or message (a reroute
            # from hook to hook) writes its new script at the same path; the
            # successor's write is the whole story, as for a same-target
            # managed file above. Removing it first would also print a
            # "remove the settings.json entry by hand" step that is wrong:
            # the entry still names the same, rewritten script.
            return None, None
        host_sha = _remove_hook_script(
            home, retirement.removal, record_id, note, warnings, post_notes
        )
        return host_sha, retirement.removal[0]
    if retirement.reference is not None:
        host_sha = _retire_reference_host_phase(
            home, retirement.reference, record_id, note=note, warnings=warnings
        )
        return host_sha, retirement.reference[1].host_path
    return None, None


def _pointer_names_base(home: Path, spec: "TargetSpec") -> bool:
    """U-ancestry ANC8: does ``spec``'s pointer surface's host have a
    registered ancestor OR a registered descendant? Project scope only —
    skill scope has no path-ancestry relation to a project host. Read at
    APPLY time (never inside `_resolve_target`, which ANC4 pins
    byte-identical) — this influences only the pointer block's
    surrounding prose, never a write TARGET."""
    if spec.scope_kind != "project" or spec.pointer_surface is None:
        return False
    host = spec.pointer_surface.parent
    try:
        hosts = load_hosts(home)
    except HostsError:
        return False
    if ancestors_of(hosts, host):
        return True
    if os.name == "nt":
        # A registered descendant, compared as Windows compares names.
        from .hosts import windows_strictly_under

        return any(windows_strictly_under(host.resolve(), Path(p).resolve()) for p in hosts.projects)
    resolved_prefix = str(host.resolve()) + os.sep
    return any(str(Path(p).resolve()).startswith(resolved_prefix) for p in hosts.projects)


def _apply_target(
    home: Path,
    spec: TargetSpec,
    routed_record: Record | None,
    *,
    message: str | None = None,
    user_push: bool = True,
    notes: list[str] | None = None,
    keep_empty_rules: bool = False,
    scaffold_owner: str | None = None,
) -> tuple[object, list[Path]]:
    """HOST-phase compile (doc 13 §4 step e): write the target from the
    committed ledger state. Returns (compile_result, host paths to stage —
    empty for a plain host, which commits nothing there).

    U-pathed: for a ``rules`` variant, a ``paths:`` frontmatter pre-pass
    (:func:`compilers.apply_paths_frontmatter`) runs immediately before
    the section compile, over the SAME compile set (`_compile_set` bound
    once per branch — the register is read once, never twice). Its notes
    (absorption / widening / drift-repaired) append to ``notes`` when the
    caller passes a list; its `changed` flag folds into the returned
    result on the project branch only (user scope commits via
    ``UserScopeResult.committed``, which never gates on `changed`).

    S-87: a ``rules`` target the write would leave holding nothing but
    self-learn's empty region (:func:`_rules_file_goes`, decided before
    anything is written) is deleted outright, never rewritten first, and
    an absent one is not created; the result reads ``changed`` when a file
    went. A git host commits the deletion through the pathspec commit (the
    target stays in the returned paths; :func:`gitops.known_paths` carries
    a tracked path that is gone). *keep_empty_rules* is ``recompile``'s,
    for a file whose region its compile record does not accept as it
    stands: that file is rewritten as before, never removed."""
    if spec.marker_removal is not None:
        assert spec.target is not None
        plan = spec.marker_removal
        text = plan.after.decode("utf-8")
        fsops.atomic_write(plan.real, plan.after, expected=plan.before)
        return SectionResult(text, True, False, 0, 0), []
    if spec.destination == "new-skill":
        compile_result, host_paths = _apply_new_skill(home, spec, owner=scaffold_owner)
    elif spec.destination == "hook":
        # M3-2 verbatim apply: the APPROVED bytes ride the routing block
        # (copied there at the ledger phase), so the host phase — and any
        # later recompile repair — re-applies exactly what the human saw.
        meta = (
            (routed_record.routing or {}).get("hook") if routed_record else None
        ) or {}
        script = meta.get("script")
        if not script:
            raise VerbError(
                "hook record carries no routing.hook.script — nothing to apply"
            )
        compile_result = _write_hook_script(spec.target, script)
        host_paths = [spec.target] if compile_result.changed else []
    elif spec.destination == "reference":
        if routed_record is None:  # supersede/recompile never touch references
            raise VerbError("reference targets are append-only — nothing to apply")
        compile_result = compile_reference(
            spec.refs_dir, routed_record, dest=spec.ref_name
        )
        host_paths = [compile_result.path]
        if spec.pointer_surface is not None:
            # U-pointer §3.4/§3.5: the ALWAYS-surface write. `create` is
            # True only at project scope (an absent CLAUDE.md is already
            # created empty by this same posture for claude-md routes,
            # §6-D6); skill scope refuses missing SKILL.md at preflight
            # instead (§3.9 L2), so `apply_pointer` never needs to create
            # one. The pointer's target is `compile_result.path` — the
            # file `compile_reference` ACTUALLY wrote — never a
            # re-derived probe (§3.5).
            pointer = apply_pointer(
                spec.pointer_surface,
                compile_result.path,
                label=POINTER_LABELS[spec.scope_kind],
                create=spec.scope_kind == "project",
                names_base=_pointer_names_base(home, spec),
            )
            if pointer.changed:
                compile_result = replace(compile_result, pointer_changed=True)
                host_paths.append(spec.pointer_surface)
                if notes is not None:
                    notes.append(
                        f"reference pointer written to {spec.pointer_surface}"
                    )
    # U-hostmode §4.8.1: user scope is no longer a special branch here —
    # it is a first-class PLAIN host now, so it falls into the SAME
    # general branch below every other plain/git host uses
    # (`compile_managed_file`, the same as every other plain host —
    # USER2/CHEZ0). `host_paths` still ends up unused for it: `_host_phase`
    # only stages/commits when `spec.mode == "git"`, and user scope's mode
    # is always "plain".
    elif not keep_empty_rules and _rules_file_goes(home, spec):
        assert spec.target is not None  # _rules_file_goes needs one
        existed = spec.target.is_file()
        if existed:
            spec.target.unlink()
            if notes is not None:
                notes.append(
                    f"removed {spec.target} (no live lesson is left in it, and it "
                    "held nothing but self-learn's empty managed region)"
                )
        compile_result = SectionResult(
            text="", changed=existed, bootstrapped=False, entry_count=0, word_count=0
        )
        host_paths = [spec.target] if existed else []
    else:
        assert spec.target is not None  # skill-md/claude-md/new-skill always resolve one
        if spec.variant in ("rules", "local") and not spec.target.is_file():
            # A2 §4.5B: the host leg's bare write_text below also fails
            # for a project rule/local file whose `.claude/rules/` (or
            # the repo root, for local — always present) parent does not
            # yet exist — mkdir the parent first, scoped to the new
            # variants only.
            spec.target.parent.mkdir(parents=True, exist_ok=True)
        if not spec.target.is_file():
            # Judgment call (T7 brief, carried over): first route to a host
            # with no CLAUDE.md creates it empty and lets the managed-
            # section bootstrap (08 §1 pin) append the marker pair.
            # skill-md never reaches here — preflight refuses.
            # Sprint 3 M-I wave 3 (D6): host canon -- follow_symlinks=True.
            fsops.atomic_write(spec.target, "", preserve_mode=True, fsync=True, follow_symlinks=True)
        records = _compile_set(home, spec)
        paths_changed = False
        if spec.variant == "rules":
            paths_result = apply_paths_frontmatter(spec.target, records)
            if notes is not None:
                notes.extend(paths_result.notes)
            paths_changed = paths_result.changed
        compile_result = compile_managed_file(spec.target, records)
        if paths_changed and not compile_result.changed:
            # §3.3's "changed fold": the pre-pass wrote the frontmatter
            # but the managed section is byte-identical — without this,
            # the write happens but the caller's `changed is not False`
            # commit-gate never fires, so the repair sits UNCOMMITTED —
            # drift created by the drift repair. SectionResult is frozen;
            # this is one expression, no new field.
            compile_result = replace(compile_result, changed=True)
        # A2 §6/P-A3: a `local` target is GITIGNORED BY DESIGN (the
        # privacy guard already refused the route otherwise) — it must
        # never be staged/committed to the host repo (git itself refuses
        # `git add` on an ignored path, which is the point: the file
        # stays written on disk, outside git, forever). Every other
        # claude-md/skill-md/new-skill target stages as before.
        host_paths = [] if spec.variant == "local" else [spec.target]

    # surface-budget event (11 §4.3: compilers, inside verb flow) — the
    # attention-tax ledger. Spooled here, flushed by the calling verb.
    # U-cap §6.1: the `overflow` payload key is DROPPED — nothing here can
    # overflow any more; `spool_quiet` already omits `None` values, so passing
    # nothing is the whole change. Historical events retain `overflow`;
    # nothing in this unit reads it back.
    telemetry.spool_quiet(
        "surface-budget",
        target=spec.destination,
        words=getattr(compile_result, "word_count", None),
    )
    return compile_result, host_paths


@dataclass(frozen=True)
class NewSkillApplyResult:
    """Host-phase outcome for a new-skill scaffold/recompile (duck-typed
    like the other compile results: ``changed`` gates the host commit)."""

    path: Path
    changed: bool
    scaffolded: bool  # plugin.json/SKILL.md/marketplace entry created now
    section: object | None = None  # the inner SectionResult
    applied: bool = True
    #: U-cap §5.2: the word count of the description JUST minted by THIS
    #: scaffold — `None` on a route into an EXISTING skill (charges 0,
    #: §5.2's dedup rule; the description is never rewritten there).
    description_words: int | None = None
    #: SK2 (S-107, D7): what the route did to the skill's
    #: ``~/.claude/skills/<name>`` link once its host write landed --
    #: ``created`` / ``replaced`` / ``unchanged`` (:func:`skill_writer.link_skill`)
    #: -- or ``None`` when no link was attempted (a removal, a recompile, a
    #: failed host write) or it was refused (``link_problem`` says why).
    linked: str | None = None
    link_problem: str | None = None
    #: S-110 (SK-G): the ``metadata.self-learn`` stamp this
    #: scaffold wrote into SKILL.md -- ``{authored_by, case: None,
    #: created}`` -- when a person's (or an agent's) route created a skill
    #: under a name nothing used, so it becomes self-learn's to maintain.
    #: ``None`` for every other apply. :func:`_own_routed_scaffold` adds the
    #: registry row from it once the host write stood.
    owned_stamp: dict | None = None
    #: Whether that registry row was added (``False`` with a warning when
    #: the registry write failed; the SKILL.md then reads as a stray stamp).
    owned: bool = False

    @property
    def word_count(self):
        return getattr(self.section, "word_count", None)


def _empty_new_skill_section(spec: TargetSpec) -> tuple[NewSkillApplyResult, list[Path]]:
    """SK-D: the host apply of a ``new-skill`` target no routed lesson
    resolves to any more (:func:`_apply_new_skill`)."""
    target = spec.target
    assert target is not None  # a new-skill target always resolves one
    if not target.is_file():
        return NewSkillApplyResult(path=target, changed=False, scaffolded=False), []
    section = compile_managed_file(target, [])
    return (
        NewSkillApplyResult(path=target, changed=section.changed, scaffolded=False, section=section),
        [target],
    )


def _apply_new_skill(
    home: Path, spec: TargetSpec, *, owner: str | None = None
) -> tuple[NewSkillApplyResult, list[Path]]:
    """The T18 host apply: deterministic scaffold on first route (M3-9 —
    plugin.json + SKILL.md, marketplace entry appended exactly once),
    ordinary managed-section recompile ever after. Idempotent: a second
    run over unchanged records writes nothing.

    S-110 (SK-D): when the last lesson has left the skill
    (retired, superseded, rerouted away), an existing SKILL.md gets an
    empty managed section -- its lines would otherwise stay stale until
    something else rewrote it -- and a missing one is left missing: no
    error, no scaffold (a scaffold's description is seeded from a first
    lesson, and there is none).

    S-110 (SK-G): *owner* (``human`` or ``agent``,
    :func:`_scaffold_owner`) is set on a person's route. When this apply
    scaffolds the whole skill -- neither plugin.json nor SKILL.md was there
    -- the seed SKILL.md carries the runner's stamp (``case: null``,
    authored by *owner*) and the result's ``owned_stamp`` says so; the
    registry row follows the host write (:func:`_own_routed_scaffold`)."""
    records = _compile_set(home, spec)
    if not records:
        return _empty_new_skill_section(spec)
    name = spec.new_skill
    if not name:
        raise VerbError("new-skill needs a name")
    root = spec.host_path
    target = spec.target
    plugin_dir = root / "plugins" / name
    manifest = plugin_dir / ".claude-plugin" / "plugin.json"
    marketplace = root / ".claude-plugin" / "marketplace.json"
    # deterministic description: seeded from the FIRST routed lesson.
    # U-xscope §4.3/NIT 13: `records` is NOT sorted here -- `_eligible`
    # (compilers.py) owns the (routed_at, id) order and is applied only
    # inside `compile_managed_file` below; `_compile_set` returns
    # bucket-walk/glob order, so `records[0]` is whichever candidate this
    # target's union happened to enumerate first. Safe regardless: this
    # value is read only when plugin.json/SKILL.md do not yet exist (the
    # guarded block below), and `marketplace_with_entry` no-ops on an
    # existing name (skill_scaffold.py:117-120) -- confirmed by T15.
    description = scaffold_description(records[0])

    changed = False
    scaffolded = False
    owned_stamp: dict | None = None
    if name and target is not None and not target.is_file():
        # SK2: also checked when the target is resolved (route and recompile
        # alike); here it is the last stop, for a SKILL.md that went missing
        # between that check and this write, so no path re-seeds an owned
        # skill. Recompile's git leg catches the refusal per target.
        _refuse_rescaffolding_an_owned_skill(home, name)
    if not target.is_file():
        # Compute at the write boundary: an earlier existence check can race.
        _refuse_rescaffolding_an_owned_skill(home, name)
        try:
            seed_text = skill_md_seed(name, description)
        except SkillScaffoldError as exc:
            raise VerbError(str(exc)) from exc
        if owner is not None and not manifest.is_file():
            from . import skill_writer

            stamp = {"authored_by": owner, "case": None, "created": chrono.now_iso()}
            try:
                seed_text = skill_writer.stamp_skill_md(
                    seed_text, by=owner, case=None, created=stamp["created"]
                )
                owned_stamp = stamp
            except ValueError:
                owned_stamp = None
        target.parent.mkdir(parents=True, exist_ok=True)
        fsops.atomic_write(
            target,
            seed_text,
            preserve_mode=True,
            fsync=True,
            follow_symlinks=True,
        )
        changed = scaffolded = True
    if not manifest.is_file():
        manifest.parent.mkdir(parents=True, exist_ok=True)
        # Sprint 3 M-I wave 3 (D6): host canon -- follow_symlinks=True.
        fsops.atomic_write(
            manifest,
            plugin_manifest_text(name, description),
            preserve_mode=True,
            fsync=True,
            follow_symlinks=True,
        )
        changed = scaffolded = True
    section = compile_managed_file(target, records)
    changed = changed or section.changed

    try:
        market_text, market_changed = marketplace_with_entry(
            marketplace.read_text(encoding="utf-8"), name, description
        )
    except SkillScaffoldError as exc:
        raise VerbError(str(exc)) from exc
    if market_changed and os.name == "nt":  # the file keeps its own line endings
        from .compilers import keep_line_endings

        market_text = keep_line_endings(marketplace, market_text)
    if market_changed:
        # Sprint 3 M-I wave 3 (D6): host canon -- follow_symlinks=True.
        fsops.atomic_write(
            marketplace, market_text, preserve_mode=True, fsync=True, follow_symlinks=True
        )
        changed = True

    result = NewSkillApplyResult(
        path=target,
        changed=changed,
        scaffolded=scaffolded,
        section=section,
        # §5.2: charge the always-on budget ONLY on a scaffold (a fresh
        # description was just minted) — 0 on a route into an existing
        # skill, where the description is untouched and only the managed
        # BODY (Class B) grew.
        description_words=len(description.split()) if scaffolded else None,
        owned_stamp=owned_stamp,
    )
    # SKILL.md first: the pinned apply subject names host_paths[0].
    return result, [target, manifest, marketplace]


def _tilde(path: Path) -> str:
    """*path* as ``~/…`` when it is under the home directory (a note may be
    pasted into a public issue, NIT N4's reason), else as it is."""
    if os.name == "nt":  # `~/.claude/skills/<name>`, slashes as on POSIX
        try:
            return "~/" + path.relative_to(names.user_home()).as_posix()
        except ValueError:
            return path.as_posix()
    try:
        return "~/" + str(path.relative_to(names.user_home()))
    except ValueError:
        return str(path)


def _link_routed_skill(spec: TargetSpec, compile_result: object, warnings: list[str]) -> object:
    """SK2 (S-107; skill-writing plan D7): after a route into a
    ``new-skill`` destination has written (and, in git mode, committed) the
    skill, make ``~/.claude/skills/<name>`` the link
    ``claude-skills/install.sh`` would make, so the skill loads without
    anyone running that script (:func:`skill_writer.link_skill`, which takes
    the skills root's lock -- re-entrant here). Idempotent: a link already
    in place reads ``unchanged``. A link it may not make (a real folder or
    another skill's link already at that path) is a warning naming it, never
    a failure: the lesson is routed and its line written either way.

    Returns *compile_result* with ``linked`` / ``link_problem`` set; any
    other result type comes back unchanged."""
    from . import skill_writer  # local: skill_writer reads verbs lazily too

    name = spec.new_skill
    if not name or not isinstance(compile_result, NewSkillApplyResult):
        return compile_result
    try:
        outcome = skill_writer.link_skill(spec.host_path, name)
    except Exception as exc:  # noqa: BLE001 -- the write stood; nothing here may undo it
        # Broad on purpose: this runs inside `_host_phase`'s try, AFTER the
        # host commit, and an error escaping here would be reported as a
        # failed host phase and drop the commit's sha (and so its push).
        warnings.append(
            f"new skill {name}: {_tilde(skill_writer.link_path(name))} was not linked "
            f"({exc}); the skill does not load until that path links to "
            f"{_tilde(skill_writer.skill_dir(spec.host_path, name))}"
        )
        return replace(compile_result, link_problem=str(exc))
    return replace(compile_result, linked=outcome)


def _scaffold_owner(home: Path, spec: TargetSpec) -> str | None:
    """S-110 (SK-G; decision 2 of the 2026-10-31b round): who
    a route's new-skill scaffold is owned by -- ``human`` for a person's
    shell (or a library call, which no job makes), ``agent`` for an agent's
    -- or ``None`` when the scaffold stays the person's unowned skill as
    before: a job routing (the overseer's own builds go through
    ``skill write``), a name the registry already has a row for (a retired
    skill's name stays retired), a vetoed name (a person's veto is never
    turned into a rename of the person's own skill), or a registry that
    does not read back (no stamp is written that no row could follow)."""
    from . import attribution, skill_registry  # local: kept off verbs' import-time graph

    actor = attribution.current_actor()
    if actor is None or actor == "human":
        by = "human"
    elif actor == "agent":
        by = "agent"
    else:
        return None
    name = spec.new_skill
    if not name:
        return None
    try:
        registry = skill_registry.load(home)
    except skill_registry.SkillRegistryError:
        return None
    if name in registry.skills or name in registry.registrations or name in registry.vetoed_names():
        return None
    return by


def _add_owned_scaffold_row(
    registry, *, name: str, sha: str, stamp: dict
) -> None:
    """SK-G's registry change: a live row for the person's scaffold, with
    the stamp's ``created`` and its authored hash as the last write. A row
    that exists by now (a race with another writer) is left alone."""
    if name in registry.skills or name in registry.registrations:
        return
    from .skill_reference import VERSION
    step = {"at": stamp["created"], "case": None, "by": stamp["authored_by"]}
    registry.skills[name] = {
        "status": "live",
        "plugin": f"plugins/{name}",
        "created": dict(step),
        "last_write": {**step, "authored_sha256": sha,
                       "reference_pack": VERSION},
    }


def _own_routed_scaffold(
    home: Path, spec: TargetSpec, compile_result: object, warnings: list[str]
) -> object:
    """SK-G: after a person's route scaffolded a skill under a fresh name
    (``owned_stamp`` set by :func:`_apply_new_skill`) and the host write
    stood, add its live registry row (``created: {case: null, by:
    human|agent}``), so the overseer maintains its text from its next run
    that writes skills. One ledger commit, through
    :func:`skill_registry.with_update` (the route already holds the ledger
    lock: a re-entrant pass-through). A failure is a warning, never a
    failed route: the lesson is routed either way, and the selftest then
    names the stamped SKILL.md that has no row.

    Returns *compile_result* with ``owned`` set; any other result type, or
    one with no stamp, comes back unchanged."""
    from . import attribution, skill_registry, skill_writer  # local, as above

    if not isinstance(compile_result, NewSkillApplyResult) or compile_result.owned_stamp is None:
        return compile_result
    name = spec.new_skill or ""
    stamp = compile_result.owned_stamp
    granted = attribution.authority()
    body = (
        granted.trailer()
        if stamp["authored_by"] == "agent" and granted is not None
        else f"By: {stamp['authored_by']}"
    )
    try:
        sha = skill_writer.authored_sha256_at(spec.host_path, name)
        if sha is None:
            raise OSError(f"no SKILL.md under {skill_writer.skill_dir(spec.host_path, name)}")
        skill_registry.with_update(
            home,
            partial(_add_owned_scaffold_row, name=name, sha=sha, stamp=stamp),
            subject=f"skill owned {name} (scaffolded by a route)",
            body=body,
        )
    except Exception as exc:  # noqa: BLE001 -- the write stood; nothing here may undo it
        warnings.append(
            f"new skill {name}: its registry row was not added ({exc}); the skill is "
            "stamped as self-learn's but is not in the registry -- `self-learn --selftest` "
            "names it"
        )
        return compile_result
    return replace(compile_result, owned=True)


def _new_skill_scaffold_note(spec: TargetSpec, compile_result: object) -> str:
    """The one line a person's ``new-skill`` scaffold prints (M3-11, as SK2
    changed it): where the skill is and whether it is linked. No manual
    step: the route made the link itself (D7); a link it could not make is
    in the warnings, with its reason."""
    from . import skill_writer  # local, as above

    name = spec.new_skill or ""
    link = _tilde(skill_writer.link_path(name))
    if getattr(compile_result, "linked", None) is not None:
        where = f"linked at {link}, so new sessions load it"
    else:
        where = f"NOT linked at {link} (see the warning)"
    if getattr(compile_result, "owned", False):
        # SK-G: the overseer writes its text from now on.
        return (
            f"new skill scaffolded at plugins/{name}, {where}; self-learn maintains it "
            "from now on: the overseer writes its text around its lessons, and reads any "
            "edit of yours before its next write"
        )
    return (
        f"new skill scaffolded at plugins/{name}, {where}; enrich the prose "
        "post-hoc whenever you like"
    )


#: Host-phase failure classes: loud drift warning, never a LEDGER rollback
#: (H-2). A refused HOST commit is undone on the host side only (sweep 2,
#: R3): see :func:`_undo_host_write`.
_HOST_PHASE_ERRORS = (
    CompileError,
    gitops.GitOpsError,
    VerbError,
    HostsError,
    OSError,
)

#: What :func:`_snapshot_host_files` keeps per path: its bytes and mode
#: bits, or ``None`` when the path did not exist.
_HostSnapshot = dict[Path, tuple[bytes, int] | None]


def _host_write_candidates(spec: TargetSpec) -> list[Path]:
    """Every host file a compile of *spec* can write, computed BEFORE the
    compile runs (the compile itself only reports what it wrote after
    the fact): the target, a reference route's references file and
    pointer surface, a new skill's plugin manifest and marketplace."""
    paths: list[Path] = []
    if spec.target is not None:
        paths.append(spec.target)
    if spec.pointer_surface is not None:
        paths.append(spec.pointer_surface)
    if spec.destination == "reference" and spec.refs_dir is not None:
        try:
            paths.append(reference_target_path(spec.refs_dir, spec.ref_name))
        except (CompileError, OSError):
            pass
    if spec.destination == "new-skill" and spec.new_skill:
        paths.append(
            spec.host_path / "plugins" / spec.new_skill / ".claude-plugin" / "plugin.json"
        )
        paths.append(spec.host_path / ".claude-plugin" / "marketplace.json")
    return paths


def _pointer_write_needed(spec: TargetSpec) -> bool:
    """Gate G1 D1: whether a reference route's host phase will write its
    pointer surface. Mirrors :func:`compilers.apply_pointer`'s first two
    legs: an absent surface is created (a write); a surface that already
    names the references file (``surface_names_target`` -- a hand-written
    mention counts) is left alone, ``changed=False``. Anything this
    cannot read answers "a write" -- the guard then judges the surface,
    as before."""
    surface = spec.pointer_surface
    if surface is None:
        return False
    if not surface.is_file() or spec.refs_dir is None:
        return True
    try:
        return not surface_names_target(
            surface, reference_target_path(spec.refs_dir, spec.ref_name)
        )
    except (CompileError, OSError, UnicodeDecodeError):
        return True


def _plain_guard_candidates(spec: TargetSpec, *, removal: bool = False) -> list[Path]:
    """Gate G1 D1: the host files a write of *spec* will actually CHANGE --
    what the plain-host guard judges and gives ignore lines. That is
    :func:`_host_write_candidates` less a reference spec's pointer
    surface when the write leaves it alone: a reference ROUTE writes no
    pointer when the surface already names the shelf. (*removal* drops the
    surface too; a reference RETIREMENT is no longer judged here but on
    its own plan, which knows whether the shelf empties and the pointer
    goes -- :func:`_refuse_unsafe_shelf_retirement`, SH2.)
    (:func:`_host_write_candidates` itself stays whole: the git-mode
    snapshot wants every file the compile COULD touch.)"""
    paths = _host_write_candidates(spec)
    surface = spec.pointer_surface
    if surface is not None and (removal or not _pointer_write_needed(spec)):
        paths = [p for p in paths if p != surface]
    return paths


# ------------------------------------- G1: a plain host receives ignored files


def _plain_write_check(
    path: Path, *, deleting: bool = False, removal: bool = False
) -> tuple[Path | None, str | None, str | None]:
    """D-DEPLOY §1.1's check for ONE file a plain-host write touches,
    asked of the file's REAL path (a write through a symlink lands, and is
    judged, where the link points). Returns ``(repo, ignore line,
    problem)``: ``(None, None, None)`` outside every git work tree (nothing
    there can be published, so it passes and needs no line -- user scope,
    ``~/.claude``, is this case); otherwise the problem is ``None`` when
    the file may be written, and the line is the one its repo's
    ``info/exclude`` must carry first.

    Refused: a file git tracks (index or ``HEAD``, so a renamed-away path
    still counts) -- except that a *removal* (S-89: a write that only takes
    self-learn's own lines out) may REWRITE a tracked file, needing no
    line, and leaves the change uncommitted for a person (the pre-flight
    predicts that it takes lines out and adds none,
    :func:`_refuse_unsafe_tracked_removal`, and the write checks it,
    :func:`_settle_tracked_removals`) -- unless the tracked file is not on
    disk, which the write would re-create;
    and a file the repo's own ignore rules would still re-admit with its
    line in place (§0.5's probe). *deleting* (a file being removed, never
    rewritten) asks only the first, and a tracked file's deletion stays
    refused, removal or not: an untracked file's deletion changes nothing
    git shows. Writes nothing anywhere."""
    real = Path(os.path.realpath(path))
    repo = gitops.work_tree_of(real)
    if repo is None:
        return None, None, None
    rel = real.relative_to(repo).as_posix()
    shown = str(path) if real == Path(path).absolute() else f"{path} (really {real})"
    if gitops.in_index_or_head(repo, rel):
        if removal and not deleting:
            if not real.is_file():  # S-89: taking lines out must not re-create it
                return repo, None, (
                    f"{shown} is tracked by git in {repo} but is not on disk, so "
                    "taking a lesson out would re-create it"
                )
            return repo, None, None  # S-89: lines out of a tracked file
        return repo, None, f"{shown} is tracked by git in {repo}"
    if deleting:
        return repo, None, None
    if "\n" in rel or "\r" in rel:
        return repo, None, f"{shown} has a line break in its name, which no ignore line can name"
    # Even the project itself may move inside a larger Git worktree.
    line = project_skills.LOCAL if real.name == project_skills.LOCAL else gitops.exclude_pattern(rel)
    if not gitops.ignored_with_line(repo, rel, line):
        return repo, line, (
            f"{shown} would still not be ignored by git in {repo} with the line "
            f"{line!r} in {gitops.git_path(repo, 'info/exclude')} -- the repo's "
            "own ignore rules re-admit it"
        )
    return repo, line, None


_PLAIN_RULE = (
    "a plain-mode host receives only files git ignores (self-learn writes the "
    "file's ignore line first), so nothing was written"
)

_PLAIN_REMOVAL_RULE = (
    "in a plain-mode host self-learn may take its own lines out of a file git "
    "tracks (leaving the commit to the next agent working there) but never deletes a tracked file, "
    "and rewrites any other file only when git ignores it, so nothing was written"
)


def _git_tracked(path: Path) -> bool:
    """S-89: whether git tracks *path*'s REAL file (index or ``HEAD``, the
    plain-host guard's own meaning of "tracked"). Outside every work tree,
    ``False``."""
    real = Path(os.path.realpath(path))
    repo = gitops.work_tree_of(real)
    return repo is not None and gitops.in_index_or_head(
        repo, real.relative_to(repo).as_posix()
    )


_TrackedSnapshot = dict[Path, tuple[bytes, int]]


def _snapshot_tracked_removals(paths: Iterable[Path]) -> _TrackedSnapshot:
    """S-89, before a plain host's removal writes: the bytes and mode of
    each of *paths* git tracks, for :func:`_settle_tracked_removals`. A
    tracked path that is absent is left out (the write cannot remove lines
    from a file that is not there)."""
    return {
        path: entry
        for path, entry in _snapshot_host_files(
            [p for p in paths if _git_tracked(p)]
        ).items()
        if entry is not None
    }


def _only_lines_removed(old: bytes, new: bytes) -> bool:
    """S-89: whether *new*'s lines are *old*'s lines with some taken out --
    every line of *new*, in order, found among *old*'s, nothing added,
    nothing altered, nothing moved."""
    remaining = iter(old.splitlines(keepends=True))
    return all(
        any(line == candidate for candidate in remaining)
        for line in new.splitlines(keepends=True)
    )


def _settle_tracked_removals(
    snapshot: _TrackedSnapshot,
    warnings: list[str],
    *,
    restore: _TrackedSnapshot | None = None,
    expected: _MarkerRemoval | None = None,
) -> list[Path]:
    """S-89, after a plain host's removal writes -- the backstop behind
    :func:`_refuse_unsafe_tracked_removal`'s prediction: every tracked file
    in *snapshot* must still exist and hold its old lines with some taken
    out (:func:`_only_lines_removed`). Otherwise every file in *restore*
    (default: *snapshot*; a shelf retirement passes every file it touched,
    a shelf it deleted included) is put back byte for byte and
    :class:`NeedsPerson` is raised -- a plain host never gains a line in,
    or loses, a tracked file. Each tracked file the write did change is
    named in *warnings*: self-learn never commits in a plain host, so the next
    agent working there commits it (the project notice says how). Answers those changed files, so the caller can
    leave the person a project notice (:func:`_notice_tracked_removals`)."""
    problems: list[str] = []
    changed: list[Path] = []
    for path, (old, _mode) in snapshot.items():
        try:
            new = path.read_bytes()
        except FileNotFoundError:
            if expected is not None:
                raise NeedsPerson(f"{path} disappeared during the removal") from None
            problems.append(f"{path} would be deleted")
            continue
        if expected is not None and (new != expected.after or not _only_lines_removed(old, new)):
            # Another save is never ours to roll back.
            raise NeedsPerson(f"{path} changed during the removal")
        if new == old:
            continue
        if not _only_lines_removed(old, new):
            problems.append(f"{path} would gain or change lines")
        changed.append(path)
    if problems:
        for path, (data, mode) in (snapshot if restore is None else restore).items():
            fsops.atomic_write(path, data, mode=mode, fsync=True, follow_symlinks=True)
        raise NeedsPerson(
            f"{'; '.join(problems)}, and git tracks it -- in a plain-mode host "
            "self-learn only takes its own lines out of a tracked file; every "
            "file this write touched was put back as it was"
        )
    for path in changed:
        warnings.append(
            f"{path} is tracked by git: self-learn took its own lines out of it "
            "and left the change uncommitted -- the project's notice carries the "
            "commit line for the next agent working there"
        )
    return changed


def _notice_tracked_removals(
    home: Path, spec: TargetSpec, changed: list[Path], snapshot: _TrackedSnapshot
) -> None:
    """S-106 (M6 part 3): whoever S-89 leaves a commit to is told
    where they will be looking -- one project notice per tracked file the
    removal left changed, shown at the start of a session inside that host
    (:mod:`notices`). Cache only: no ledger write, no host write, so it needs
    no lock of its own and runs inside the host's. Never raises, never refuses
    the removal it follows."""
    for path in changed:
        notices.add_uncommitted(
            home, project=spec.host_path, file=path,
            before=snapshot[path][0] if path in snapshot else None,
            markers_only=bool(spec.marker_removal and spec.marker_removal.markers_only),
            written=spec.marker_removal.after if spec.marker_removal else None,
        )


def _refuse_unsafe_plain_paths(
    paths: Iterable[Path],
    *,
    removal: bool = False,
    deleting: bool = False,
    skills_root: Path | None = None,
    deleted: Iterable[Path] = (),
) -> list[tuple[Path, str]]:
    """G1: run :func:`_plain_write_check` over every path ONE write
    touches; raise when any is refused, naming every refused path. Returns
    the ``(repo, line)`` pairs the write needs in place first.

    *deleting* asks the deletion's question (tracked?) of every one of
    *paths*; *deleted* names the files a write that ALSO rewrites others
    deletes (an emptied shelf, SH2), each asked that question alone and
    needing no line, in the same one refusal.

    The refusal's kind (S-71) follows what could fix it. An ADDITION is
    :class:`DestinationUnavailable` -- another destination, or another
    rules topic name, can take the lesson the same night (the steward's
    repair turn, D-DEPLOY §1.1). A REMOVAL (*removal*: a retirement only
    takes a lesson's lines out of a file that stays where it is) is
    :class:`NeedsPerson` -- no choice of destination changes where the
    lines already sit. Since S-89 a removal REWRITES a tracked file (its
    commit left to a person), so what still refuses it is a tracked file
    it would DELETE (a hook script, an emptied shelf) or an untracked one
    the repo's ignore rules re-admit; a person moves or untracks it.

    *skills_root* (gate G1 R1) names the skills root the file lives in
    when no destination OUTSIDE it can take the lesson -- a skill lesson
    (skill-md, new-skill, a skill-scope reference or claude-md, a skill's
    hook script) -- and, for a removal, any file under the skills root.
    While that root is registered plain, every skill file in it is
    tracked, so "choose another destination" has no right answer there:
    an addition is :class:`NeedsPerson` too (the steward parks it at
    once), and the advice names the two real ways out."""
    problems: list[str] = []
    lines: list[tuple[Path, str]] = []
    for path in paths:
        repo, line, problem = _plain_write_check(
            path, deleting=deleting, removal=removal
        )
        if problem is not None:
            problems.append(problem)
        elif repo is not None and line is not None:
            lines.append((repo, line))
    for path in deleted:
        problem = _plain_write_check(path, deleting=True)[2]
        if problem is not None:
            problems.append(problem)
    if not problems:
        return lines
    found = "; ".join(problems)
    if removal:
        way_out = (
            f"a person switches the skills root at {skills_root} to git mode, or "
            "moves or untracks that file, then re-runs"
            if skills_root is not None
            else "move or untrack it first, then re-run"
        )
        raise NeedsPerson(
            f"{found} -- {_PLAIN_REMOVAL_RULE}. Taking this lesson out would change "
            f"that file; {way_out}"
        )
    if skills_root is not None:
        raise NeedsPerson(
            f"{found} -- {_PLAIN_RULE}. The skills root at {skills_root} is "
            "registered plain, and a skill's files there are tracked by git, so "
            "no other destination for this skill lesson is free either. The "
            "lesson waits for a person: switch that skills root to git mode "
            "(self-learn then commits its own changes there), or untrack the file"
        )
    raise DestinationUnavailable(
        f"{found} -- {_PLAIN_RULE}. Choose a destination whose file git does not "
        "track (a project lesson: claude-md:local; a rules lesson: a topic name "
        "with no tracked file), or untrack the file first"
    )


def _pending_retirement(spec: TargetSpec) -> dict[str, str] | None:
    plan = spec.marker_removal
    if plan is None or plan.retiring is None:
        return None
    assert spec.target is not None
    return {
        "id": plan.retiring,
        "registration": "project" if spec.scope_kind == "project" else "skills-root",
        "target": spec.target.relative_to(spec.host_path).as_posix(),
    }


def _guard_marker_host(home: Path, spec: TargetSpec) -> None:
    """Check the registration, the host marker and the actual destination again under lock."""
    host, target = spec.host_path, spec.target
    assert target is not None
    hosts = _load_hosts_or_refuse(home)
    project = spec.scope_kind == "project"
    registration = "project" if project else "skills-root"
    registered = host in hosts.projects if project else host == hosts.skills_root
    if not registered or host_mode(home, host, registration=registration) != "plain":
        raise NeedsPerson(f"{target} no longer belongs to this plain registration")
    _gate_host(home, host, registration)
    real = target.resolve()
    if (host.resolve() != host or fsops.is_link(host_marker_path(host))
            or not target.is_relative_to(host) or not real.is_relative_to(host)
            or any(fsops.is_link(p) for p in target.parents if p.is_relative_to(host))
            or (spec.marker_removal is not None and real != spec.marker_removal.real)):
        raise NeedsPerson(f"{target} is linked or outside the registered host")
    repo = gitops.work_tree_of(target)
    if repo is None or not host.is_relative_to(repo) or not _git_tracked(target):
        raise NeedsPerson(f"{target} is not tracked in the host's work tree")


def _marker_removal(home: Path, spec: TargetSpec, leaving: str | None) -> _MarkerRemoval:
    """S-89 with zero survivors. Only exact whole marker lines and, at
    retirement, the departing lesson line can go. Keep even interior blanks."""
    target = spec.target
    assert target is not None
    _guard_marker_host(home, spec)
    real = target.resolve()
    before = fsops.FileVersion.read(real)
    raw = before.data
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise NeedsPerson(f"{target} is not UTF-8") from exc
    retiring = leaving
    begin, end = BEGIN_MARKER.encode(), END_MARKER.encode()
    lines = re.findall(rb"[^\n]*\n|[^\n]+$", raw)
    bodies = [line.removesuffix(b"\r\n").removesuffix(b"\n") for line in lines]
    if (raw.count(begin) != 1 or raw.count(end) != 1 or begin not in bodies
            or end not in bodies or bodies.index(begin) >= bodies.index(end)):
        raise NeedsPerson(f"{target} does not have one exact pair of marker lines")
    start, stop = bodies.index(begin), bodies.index(end)
    remove = {start, stop}
    for i in range(start + 1, stop):
        if not bodies[i].strip(b" \t"):
            continue
        if (leaving is not None and bodies[i].startswith(b"- ")
                and bodies[i].endswith(f" *({leaving})*".encode())):
            remove.add(i)
            leaving = None
            continue
        raise NeedsPerson(f"{target} has other text between the marker lines")
    after = b"".join(line for i, line in enumerate(lines) if i not in remove)
    if not _only_lines_removed(raw, after):
        raise NeedsPerson(f"{target} would change other lines")
    return _MarkerRemoval(before, after, real, retiring)


def _refuse_unsafe_tracked_removal(
    home: Path, spec: TargetSpec, leaving: str | None
) -> _MarkerRemoval | None:
    """S-89, the pre-flight half. With no survivors, return the exact
    deletion, including the markers (leaving=None for a legacy pair).
    Otherwise predict what taking *leaving* out of the file leaves -- the same
    regeneration the host write runs (``compile_managed_text`` over the
    file as it stands and the compile set without *leaving*; for a rules
    file ``compile_rules_text``, its ``paths:`` pre-pass first) -- and, when
    git tracks that file in a ``plain`` host, refuse (``needs-person``)
    unless the prediction is the file's lines with some taken out. The
    regeneration rewrites the whole region, so a region a person edited
    and adopted (S-75), or a compiler change since the last write, would
    rewrite other lessons' lines too. Pure; a ``git`` host, an untracked
    file, a missing file (the plain-host guard's own refusal), and a file
    this cannot read pass, leaving the write's own checks to answer."""
    if spec.mode != "plain" or spec.target is None or spec.destination == "new-skill":
        return
    target = spec.target
    if not _git_tracked(target):
        return
    try:
        records = [r for r in _compile_set(home, spec) if r.id != leaving]
        if not records and spec.scope_kind != "user" and not spec.project_skill:
            try:
                return _marker_removal(home, spec, leaving)
            except OSError as exc:
                raise NeedsPerson(f"{target}: {exc}") from exc
        if leaving is None:
            raise NeedsPerson(f"{target} still has a lesson")
        old = target.read_text(encoding="utf-8")
        new = (
            compile_rules_text(old, records)  # the paths: pre-pass first, as the write runs it
            if spec.variant == "rules"
            else compile_managed_text(old, records).text
        )
    except (OSError, UnicodeDecodeError, CompileError):
        return
    if _only_lines_removed(old.encode("utf-8"), new.encode("utf-8")):
        return
    raise NeedsPerson(
        f"{target} is tracked by git, and taking {leaving} out of it would also "
        "rewrite lines that are not its own (self-learn regenerates the whole "
        "managed region, and a line in it no longer reads as self-learn would "
        "write it -- edited by hand and adopted, or written by an older "
        "version) -- in a plain-mode host self-learn only takes its own lines "
        "out of a tracked file, so nothing was written. A person takes the "
        "line out by hand and commits it, or untracks the file, then re-runs"
    )


def _skills_root_of(spec: TargetSpec) -> Path | None:
    """Gate G1 R1: the skills root a write of *spec* lands in when the
    lesson has no destination outside it -- a skill-scope spec (skill-md,
    a skill reference, a skill's hook script), the skills root's own
    ``claude-md``, or a new skill -- else ``None``. Keyed off the spec's
    scope, never the path: claude-skills' PROJECT registration writes
    into the same repo, and a project lesson has ``claude-md:local``."""
    if spec.project_skill:
        return None
    if spec.destination == "new-skill" or spec.scope_kind in ("skill", "skill-root"):
        return spec.host_path
    return None


def _refuse_unsafe_plain_write(spec: TargetSpec, *, removal: bool = False) -> None:
    """G1, the pre-flight half (D-DEPLOY §1.1): for a ``plain``-mode
    spec, every file its write will change (:func:`_plain_guard_candidates`)
    must pass :func:`_plain_write_check`. Pure -- writes nothing in the
    host or the ledger. A ``git``-mode spec is unaffected: git mode
    commits its targets. The mode is the spec's, so the check keys off
    the REGISTRATION the write goes through, never the repo's path."""
    if spec.mode != "plain":
        return
    _check_project_skill(spec, removal=removal)
    _refuse_unsafe_plain_paths(
        _plain_guard_candidates(spec, removal=removal),
        removal=removal,
        skills_root=_skills_root_of(spec),
    )


def _ensure_plain_excludes(
    paths: Iterable[Path],
    *,
    removal: bool = False,
    skills_root: Path | None = None,
    deleted: Iterable[Path] = (),
) -> None:
    """G1, the write half: re-run the check (a file's tracking can change
    between pre-flight and write), then put each file's line in its repo's
    self-learn ``info/exclude`` block (:func:`gitops.ensure_excluded`,
    which takes that repo's lock). Called for plain hosts only, under the
    host lock, just before the files are written. A file the write deletes
    (*deleted*) is checked too, and needs no line."""
    by_repo: dict[Path, list[str]] = {}
    for repo, line in _refuse_unsafe_plain_paths(
        paths, removal=removal, skills_root=skills_root, deleted=deleted
    ):
        by_repo.setdefault(repo, []).append(line)
    for repo, lines in by_repo.items():
        gitops.ensure_excluded(repo, lines)


def _snapshot_host_files(paths: list[Path]) -> _HostSnapshot:
    """The bytes and mode of each of *paths* right now (``None`` = absent),
    so a host write whose commit is refused can be put back exactly."""
    snapshot: _HostSnapshot = {}
    for path in paths:
        try:
            snapshot[path] = (path.read_bytes(), path.stat().st_mode & 0o7777)
        except FileNotFoundError:
            snapshot[path] = None
        except OSError:
            continue  # unreadable now: nothing we could restore it to
    return snapshot


def _undo_host_write(
    repo: Path, snapshot: _HostSnapshot, paths: list[Path]
) -> str:
    """Sweep 2, R3 (2026-09-27): a host commit refused (a pre-commit hook
    such as the machine-wide gitleaks guard, a stale ``index.lock``) used
    to leave the freshly compiled file written AND staged in the user's
    repo -- every later route to that file was then refused as "unrelated
    uncommitted changes", and the user's own next commit would carry our
    change. Undo it on the HOST side only: unstage *paths* and put back
    the bytes (and mode) :func:`_snapshot_host_files` saw before the
    compile; a path that did not exist is removed. The LEDGER commit
    stands (H-2: canon is stale, never lost), and the compile record's
    ``based_on_sha256`` still matches the restored region, so the next
    ``recompile`` reads it ``stale`` and retries the write.

    Returns a short clause for the caller's warning; never raises."""
    problems: list[str] = []
    try:
        gitops.unstage(repo, paths)
    except gitops.GitOpsError as exc:
        problems.append(f"could not unstage ({exc})")
    for path in paths:
        if path not in snapshot:
            problems.append(f"no snapshot of {path}")
            continue
        before = snapshot[path]
        try:
            if before is None:
                if path.exists():
                    path.unlink()
                continue
            data, mode = before
            if path.is_file() and path.read_bytes() == data:
                continue
            # `git rm` of a directory's last file removes the directory
            # too (a refused hook-script removal, 2026-09-28).
            path.parent.mkdir(parents=True, exist_ok=True)
            fsops.atomic_write(path, data, mode=mode, fsync=True, follow_symlinks=True)
        except OSError as exc:
            problems.append(f"could not put back {path} ({exc})")
    if problems:
        return "the host write was NOT fully undone: " + "; ".join(problems)
    return "the host file was put back as it was and unstaged"


def _pending_receipt_retry(
    spec: TargetSpec, receipt_retries: dict[Path, _CompileReceiptRetry] | None,
) -> _CompileReceiptRetry | None:
    if receipt_retries is None or spec.target is None:
        return None
    return receipt_retries.get(spec.target)


def _receipt_retry_ledger_lock(
    home: Path, spec: TargetSpec, receipt_retries: dict[Path, _CompileReceiptRetry] | None,
):
    """The ledger lock a receipt retry or marker removal needs, before the host lock
    (ledger→host order); a no-op when no receipt is owed."""
    if spec.marker_removal is None and _pending_receipt_retry(spec, receipt_retries) is None:
        return contextlib.nullcontext()
    return _ledger_write(home)


def _retry_compile_receipt(
    home: Path,
    spec: TargetSpec,
    record_id: str,
    result: object,
    retry: _CompileReceiptRetry,
    warnings: list[str],
) -> None:
    """Record the compiler's actual output while both write locks are held."""
    assert spec.target is not None
    try:
        if isinstance(result, NewSkillApplyResult):
            result = result.section
        if not isinstance(result, SectionResult):
            raise CompileError("host compiler did not return the managed bytes")
        expected = compiled.region_bytes(result.text, "managed")
        removed = (
            spec.variant == "rules" and result.text == "" and not spec.target.is_file()
        )
        if expected is None and not removed:
            raise CompileError("host compiler did not return a managed region")
        path = _resync_region_entry(
            home, host_path=spec.host_path, scope_kind=spec.scope_kind,
            mode=spec.mode, target=spec.target, region_kind="managed",
            expected=expected, observed_hash=retry.observed_hash, by=retry.by,
            delete=removed, strict=True,
        )
    except (OSError, UnicodeDecodeError, compiled.CompiledRecordError, CompileError,
            HostsError, gitops.GitOpsError) as exc:
        _warn_compile_receipt(spec.target, exc, warnings)
        return
    if path is not None:
        try:
            _commit_ledger(home, [path], f"self-learn: resync compile receipt for {record_id}")
        except gitops.HalfWrittenError as exc:
            raise gitops.HalfWrittenError(
                f"host write landed; compile receipt {path} is written but uncommitted "
                f"({exc}). Ledger reconciliation will commit it.",
                repair="self-learn reconcile",
            ) from exc


def _host_phase(
    home: Path,
    spec: TargetSpec,
    record_id: str,
    *,
    routed_record: Record | None,
    note: str | None,
    message: str,
    warnings: list[str],
    user_push: bool = True,
    removal: bool = False,
    keep_empty_rules: bool = False,
    marker_commit_note: str | None = None,
    receipt_retries: dict[Path, _CompileReceiptRetry] | None = None,
) -> tuple[object | None, str | None]:
    """Steps (e): compile + HOST commit under the sentinel hold. On ANY
    failure after the ledger commit: loud drift warning naming
    ``self-learn recompile``; the ledger stays truth (doc 13 §4.2).

    Sweep 2, R3 (2026-09-27): when the HOST commit itself is refused (a
    pre-commit hook, a stale ``index.lock``) in a git host, the files
    this compile wrote are put back as they were and unstaged
    (:func:`_undo_host_write`) before the warning — the ledger commit is
    never rolled back, only the host's half of this one write.

    The HOST's commit lock spans compile→commit, for the same reason the
    ledger's spans mutation→commit: the compile WRITES the managed file
    into the host worktree, and a racing self-learn producer rebasing that
    host (``push_with_retry`` → ``pull --rebase --autostash``) would stash
    the freshly compiled file away mid-flight. Always ledger→host, the one
    ordering, so composing them cannot deadlock. Note the lock is partial
    by design for hosts — a human's own ``git add`` in their repo takes no
    lock of ours, which is exactly why the commit is ALSO pathspec-scoped
    to ``host_paths``.

    U-hostmode §4.3/§4.5b: the lock is now :func:`gitops.host_lock` — a
    REAL lock in both modes, never a ``nullcontext()`` for a plain host
    (REC12/PLAIN5). Opened HERE as this function's first statement
    (REC12a); when a caller (``route``/``route_direct``/``supersede``/
    ``recompile``) already holds the SAME lock (keyed by the same
    resolved path), this is a re-entrant pass-through
    (``gitops._held_locks``)."""
    try:
        with (_receipt_retry_ledger_lock(home, spec, receipt_retries) as recovered,
              gitops.host_lock(spec.host_path, spec.mode)):
            retry = _pending_receipt_retry(spec, receipt_retries)
            if recovered is not None:
                intents.announce_recovered(recovered)
            if spec.marker_removal is not None:
                _guard_marker_host(home, spec)
            if spec.mode == "plain":
                _check_project_skill(spec, removal=removal)
                # G1 (D-DEPLOY §1.1): the ignore line goes in first, under
                # this lock, just before the file is written -- and the
                # guard runs once more here, since the file's tracking can
                # change between the pre-flight and this write. *removal*
                # (a retirement's recompile) keeps a file tracked since the
                # pre-flight on the removal wording and kind (gate G1 N1).
                _ensure_plain_excludes(
                    _plain_guard_candidates(spec, removal=removal),
                    removal=removal,
                    skills_root=_skills_root_of(spec),
                )
            _check_project_skill(spec, removal=removal, writing=True)
            # S-89: a removal may take lines out of a tracked file; its bytes
            # are kept first, so a write that would do more is put back.
            tracked = (
                _snapshot_tracked_removals(_plain_guard_candidates(spec, removal=True))
                if spec.mode == "plain" and removal
                else {}
            )
            if spec.marker_removal is not None:
                target = spec.target
                assert target is not None
                _guard_marker_host(home, spec)
                if (not removal or target not in tracked or _compile_set(home, spec)
                        or tracked[target][0] != spec.marker_removal.before.data
                        or not spec.marker_removal.before.matches(spec.marker_removal.real)):
                    raise NeedsPerson(f"{target} changed since the removal check")
            snapshot = (
                _snapshot_host_files(_host_write_candidates(spec))
                if spec.mode == "git"
                else {}
            )
            compile_result, host_paths = _apply_target(
                home,
                spec,
                routed_record,
                message=message,
                user_push=user_push,
                notes=warnings,
                keep_empty_rules=keep_empty_rules,
                scaffold_owner=(
                    _scaffold_owner(home, spec)
                    if spec.destination == "new-skill"
                    and routed_record is not None
                    and not removal
                    else None
                ),
            )
            if tracked:
                _notice_tracked_removals(
                    home, spec, _settle_tracked_removals(tracked, warnings, expected=spec.marker_removal), tracked
                )
            host_sha = None
            if spec.mode == "git" and host_paths:
                changed = getattr(compile_result, "changed", None)
                applied = getattr(compile_result, "applied", None)
                # U-pointer §3.6: a reference route whose append is a
                # no-op (record id already present) but whose pointer was
                # JUST written must still commit — the pointer would
                # otherwise be written-but-uncommitted, the same "changed
                # fold" hazard `verbs.py:1940-1947` already names one
                # destination over. `pointer_changed` is False for every
                # other destination's compile-result type, so this leaves
                # every other gate byte-identical (criterion D2).
                pointer_changed = bool(
                    getattr(compile_result, "pointer_changed", False)
                )
                if pointer_changed or (changed is not False and applied is not False):
                    try:
                        gitops.stage(spec.host_path, host_paths)
                        rel = host_paths[0].relative_to(spec.host_path)
                        if os.name == "nt":  # the commit subject names it with slashes
                            rel = rel.as_posix()
                        host_sha = gitops.commit(
                            spec.host_path,
                            f"self-learn: apply {record_id} → {rel} ({spec.destination})",
                            body=note,
                            paths=host_paths,
                        )
                    except gitops.GitOpsError as exc:
                        # Sweep 2, R3: this one host write is what the
                        # refusal costs -- never the user's repo state.
                        undone = _undo_host_write(spec.host_path, snapshot, host_paths)
                        if spec.destination == "reference":
                            for path in host_paths:
                                _record_host_result(home, path, exc, ids=[record_id], reference=True)
                        elif spec.target is not None:
                            _record_host_result(home, spec.target, exc, snapshot=snapshot,
                                                rendered=compile_result, ids=[record_id])
                        raise gitops.GitOpsError(f"{exc} — {undone}") from exc
            if spec.mode == "git":
                if spec.destination == "reference":
                    for path in host_paths:
                        _record_host_result(home, path, ids=[record_id], reference=True)
                elif spec.target is not None:
                    _record_host_result(home, spec.target)
            if spec.destination == "new-skill" and routed_record is not None and not removal:
                # SK2 (D7): only after the write (and its commit) stood, so a
                # refused commit, whose undo removes a fresh scaffold, never
                # leaves a link to a missing folder.
                compile_result = _link_routed_skill(spec, compile_result, warnings)
                # SK-G: likewise only once the write stood -- a refused
                # commit's undo removed the stamped scaffold, and no row
                # may name a folder that is not there.
                compile_result = _own_routed_scaffold(home, spec, compile_result, warnings)
            if spec.marker_removal is not None:
                _finish_marker_removal(home, spec, marker_commit_note)
            elif retry is not None:
                _retry_compile_receipt(home, spec, record_id, compile_result, retry, warnings)
        return compile_result, host_sha
    except gitops.HalfWrittenError:
        # The ledger receipt commit failed after the host write landed.
        raise
    except (*_HOST_PHASE_ERRORS, compiled.CompiledRecordError) as exc:
        if spec.marker_removal and record_id == "recompile":
            raise  # recompile reports the refusal before any ledger commit
        detail = str(exc)
        if spec.marker_removal and str(spec.target) not in detail:
            detail = f"{spec.target}: {detail}"
        warning = (
            f"HOST PHASE FAILED after the ledger commit ({detail}) — canon is "
            "stale, never lost (H-2); run `self-learn recompile` to repair"
        )
        print(f"self-learn: {warning}", file=sys.stderr)
        warnings.append(warning)
        return None, None


# -------------------------------------------------------------------- verbs


def _load_cluster(
    home: Path, bucket_dir: Path, record_id: str, cluster_id: str
) -> tuple[Path, list[str]]:
    """Collapse preflight (08 §7.1 Merge-proposals pin): the merge proposal
    must exist, be schema-valid, name the survivor, and every member must
    still be pending in THIS bucket (any member resolved ⇒ the cluster is
    invalidated — the worker sweeps it; refuse here)."""
    merge_path = bucket_dir / "proposals" / f"{cluster_id}.yaml"
    if not proposal_file_exists(merge_path):
        raise SheetLineError(f"no merge proposal {cluster_id} in {bucket_dir}")
    data = read_proposal(merge_path)
    validate_merge_proposal(data)
    members = list(data["records"])
    if record_id not in members:
        raise SheetLineError(
            f"survivor {record_id} is not a member of {cluster_id} "
            f"({', '.join(members)})"
        )
    for rid in members:
        if not ledger_ops.record_file_exists(bucket_dir / "pending" / f"{rid}.md"):
            raise SheetLineError(
                f"cluster {cluster_id} is invalidated: member {rid} is no "
                "longer pending — the worker sweeps it; nothing to collapse"
            )
    return merge_path, [rid for rid in members if rid != record_id]


@dataclass(frozen=True)
class RouteDryRunResult:
    """U-verbs §4.3: the outcome of `route --dry-run` — writes nothing,
    takes no lock, holds no sentinel (`DRY3`). `would_refuse` is a LIST
    (`DRY4`) — every preflight failure found, not just the first."""

    id: str
    destination: str | None = None
    variant: str | None = None
    scope: str | None = None
    host: str | None = None
    mode: str | None = None
    target: str | None = None
    region: str | None = None
    already_present: bool | None = None
    added_lines: int = 0
    removed_lines: int = 0
    unified_diff: str = ""
    managed_share: float | None = None
    budget_flagged: bool = False
    would_refuse: list[str] = field(default_factory=list)
    #: S-71: the exceptions behind ``would_refuse``, in the same order, so
    #: ``batch.dry_run`` can give the preview item its refusal KIND from the
    #: exception type. Never serialized (``to_json`` is unchanged).
    refusal_errors: list[BaseException] = field(
        default_factory=list, repr=False, compare=False
    )

    @property
    def ok(self) -> bool:
        return not self.would_refuse

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "verb": "route",
            "dry_run": True,
            "destination": self.destination,
            "variant": self.variant,
            "scope": self.scope,
            "host": self.host,
            "mode": self.mode,
            "target": self.target,
            "region": self.region,
            "already_present": self.already_present,
            "diff": {
                "added_lines": self.added_lines,
                "removed_lines": self.removed_lines,
                "unified": self.unified_diff,
            },
            "budget": {
                "managed_share": self.managed_share,
                "flagged": self.budget_flagged,
            },
            "would_refuse": list(self.would_refuse),
        }


def _unified_diff_stats(before: bytes, after: bytes) -> tuple[str, int, int]:
    """A small ``difflib`` unified diff plus its added/removed line
    counts — U-verbs §4.3's ``diff`` envelope. Decodes leniently
    (``errors="replace"``): a preview must never crash on bytes the
    compiler itself would have written cleanly as UTF-8; a genuine
    encoding problem surfaces at the REAL write, not here."""
    import difflib

    before_lines = before.decode("utf-8", errors="replace").splitlines(keepends=True)
    after_lines = after.decode("utf-8", errors="replace").splitlines(keepends=True)
    diff = list(
        difflib.unified_diff(before_lines, after_lines, lineterm="", n=2)
    )
    added = sum(1 for line in diff if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in diff if line.startswith("-") and not line.startswith("---"))
    return "\n".join(diff), added, removed


def _supersede_completion_preflight(
    home: Path, record_id: str, record: Record
) -> tuple[str | None, Record | None, Path | None]:
    """The `teach --supersedes` completion-at-route preflight, shared by
    :func:`route`, :func:`route_direct` and :func:`route_dry_run` (one
    implementation, so the preview cannot disagree with the real verb —
    it did on 2026-09-21, see below). Returns ``(old_id, old_record,
    old_path)`` for :func:`_execute_route` to complete the supersession
    in the SAME commit, or ``(None, None, None)`` when the record names
    no predecessor.

    A predecessor that is ALREADY superseded BY THIS RECORD is a
    completed obligation, not a refusal, and also returns the ``None``
    triple: the standalone `supersede` verb ran first and left nothing
    for the route to do. The steward's first real run (2026-09-21,
    `run-3dfa8bebd36b`, case-0f95cb50) wrote exactly that sheet —
    `supersede old → new`, then `route new` — and item 2 was refused
    with *"record old is 'superseded' — route needs status
    pending/deferred/routed"*, halting the packet with five other
    prepared cases behind it. A predecessor superseded by any OTHER
    record still refuses, naming its real status (FW-51), as does a
    rejected one."""
    old_id = record.supersedes
    if old_id is None:
        return None, None, None
    old_path = find_record_path(home, old_id)
    _scan_or_refuse([old_path], None)  # this call rewrites it too (P2-7)
    # S-71 fold: the predecessor is a SECOND record this route reads; a
    # file that does not read back refuses this item, naming the file.
    old_record = read_record_or_refuse(old_path)
    if old_record.status == "superseded" and old_record.superseded_by == record_id:
        return None, None, None
    try:
        _, old_record = require_status(
            home, old_id, RESOLVABLE_STATUSES, verb="route"
        )
    except LedgerOpsError as exc:
        raise VerbError(str(exc)) from exc
    return old_id, old_record, old_path


def _route_follow_up_texts(follow_up: dict | None) -> tuple[tuple[str, str | None], ...]:
    if follow_up is None:
        return ()
    try:
        _validate_follow_up(follow_up)
    except RecordError as exc:
        raise SheetLineError(str(exc)) from exc
    return (
        ("--follow-up", follow_up["action"]),
        ("--unblocks-on", follow_up.get("unblocks_on")),
        ("--follow-up-note", follow_up.get("note")),
    )


def route_dry_run(
    home: Path | str,
    record_id: str,
    *,
    dest: str | None = None,
    by: str | None = None,
    user_claude_md: Path | str | None = None,
    allow_empty_glob: bool = False,
    note: str | None = None,
    follow_up: dict | None = None,
    hook_input: dict | None = None,
    rules_paths: list[str] | None = None,
    allow_unpathed: bool = False,
    collapse: str | None = None,
) -> RouteDryRunResult:
    """U-verbs §4.3: runs every preflight the real `route` runs, in the
    SAME order, and computes the bytes the compiler would write instead
    of writing them. Reuses U-hostmode's own `_expected_*_region`
    helpers verbatim (`DRY2`) — nothing here recomputes canon bytes a
    second way. Takes NO lock, holds NO sentinel, mutates nothing
    (`DRY3`) — every record touched is a fresh in-memory copy.

    In a sheet's preview (``ledger_ops.previewing``; S-79 as amended, E0b,
    W-316) every check reads the lesson, its proposals and a merge's members
    as the earlier lines of the sheet would leave them, exactly as the real
    `route` reads the files once those lines have run; and a route that would
    apply leaves its own result there for the lines after it."""
    home = Path(home)
    path = find_record_path(home, record_id)  # unknown id: bare LedgerOpsError, 64

    # DRY4: every failed preflight is REPORTED, not just the first — so
    # none of the checks below early-return on its own failure. Each is
    # independent of the others' success (the scan reads raw bytes, the
    # status check reads frontmatter, destination/target resolution
    # reads hosts.yaml — none needs a PRIOR check to have passed), so a
    # record that both trips the secret scan and names an unregistered
    # host reports two entries.
    # Each entry is `scan.refusal_text`: a secret-scan span is withheld,
    # because a runner's model is shown this preview (2026-09-26).
    would_refuse: list[str] = []
    errors: list[BaseException] = []

    try:
        _scan_or_refuse([path], note, texts=_route_follow_up_texts(follow_up))
    except VerbError as exc:
        would_refuse.append(refusal_text(exc))
        errors.append(exc)

    record: Record | None = None
    try:
        _, record = require_status(home, record_id, LIVE_STATUSES, verb="route")
    except LedgerOpsError as exc:
        would_refuse.append(refusal_text(exc))
        errors.append(exc)
        record = current_record(path)  # still needed below (scope)

    # The predecessor preflight the real `route` runs — previewed through
    # the SAME helper, so a `teach --supersedes` record whose predecessor
    # is rejected, or already superseded by a third record, reports
    # `would-refuse` here instead of `would-apply` followed by a real
    # refusal (that gap is what let the steward's 2026-09-21 sheet past
    # `batch --dry-run`).
    old_id: str | None = None
    old_record: Record | None = None
    old_path: Path | None = None
    try:
        old_id, old_record, old_path = _supersede_completion_preflight(home, record_id, record)
    except (VerbError, LedgerOpsError) as exc:
        would_refuse.append(refusal_text(exc))
        errors.append(exc)

    bucket_dir = path.parent.parent
    supersedes = [old_id] if old_id is not None else []
    if collapse is not None:
        # The real route's merge checks, in its place in the order (W-316).
        try:
            _merge_path, losers = _load_cluster(home, bucket_dir, record_id, collapse)
            _scan_or_refuse([bucket_dir / "pending" / f"{rid}.md" for rid in losers], None)
            supersedes += losers
        except (VerbError, LedgerOpsError, ProposalError) as exc:
            would_refuse.append(refusal_text(exc))
            errors.append(exc)
    resolved_by = by if by is not None else ("human" if dest is not None else "analyst")
    resolved_dest: _Destination | None = None
    try:
        resolved_dest = _resolve_destination(bucket_dir, record_id, dest, rules_paths)
        _project_skill(home, record.scope, resolved_dest.destination)
    except (VerbError, LedgerOpsError, ProposalError) as exc:
        resolved_dest = None
        would_refuse.append(refusal_text(exc))
        errors.append(exc)

    if resolved_dest is None:
        return RouteDryRunResult(
            id=record_id, scope=record.scope, would_refuse=would_refuse,
            refusal_errors=errors,
        )
    destination = resolved_dest.destination
    ref_name = resolved_dest.ref_name

    if hook_input is not None and destination != "hook":
        exc = SheetLineError(
            f"route {record_id}: a hook compile input needs dest: hook, not {destination!r}"
        )
        would_refuse.append(refusal_text(exc))
        errors.append(exc)
    if os.name == "nt" and destination == "hook":
        # The preview refuses as the route would, before the example replay
        # (which runs the generated Bash script) is reached.
        try:
            from ._windows_integration import refuse_hook

            refuse_hook(record_id)
        except VerbError as exc:
            would_refuse.append(refusal_text(exc))
            errors.append(exc)
            return RouteDryRunResult(
                id=record_id, destination=destination, scope=record.scope,
                would_refuse=would_refuse, refusal_errors=errors,
            )
    if destination == "hook":
        # A hook route is a one-motion approval flow (M3: the whole
        # generated script IS the preview) — a dry run over the
        # registration gate that guards every OTHER destination has
        # nothing to add here; report the destination and any refusal
        # already collected (the ALWAYS gate still applies to a hook).
        # U3b: the compile chain itself -- generation, validation, the
        # secret scan and the example replay, all read-only (the replay
        # runs in a scratch directory) -- is previewed as `route` runs it,
        # so a line whose replay fails previews as refused.
        try:
            hook_route = (
                _prepare_sheet_hook(home, bucket_dir, record, hook_input, by=by)
                if hook_input is not None
                else _prepare_hook_route(home, bucket_dir, record)
            )
            if not would_refuse:
                _leave_routed(
                    home, path, record, hook_route.spec, hook_route, by=resolved_by,
                    note=note, follow_up=follow_up, supersedes=supersedes,
                )
        except (VerbError, LedgerOpsError, ProposalError) as exc:
            would_refuse.append(refusal_text(exc))
            errors.append(exc)
        return RouteDryRunResult(
            id=record_id, destination=destination, scope=record.scope,
            would_refuse=would_refuse, refusal_errors=errors,
        )

    # Its own try (E0 gate F7): a dry run reports every failed check, so a
    # lesson that would be cut is named even when the target cannot resolve.
    try:
        _abort_if_loaded_text_cut(record, destination)
    except VerbError as exc:
        would_refuse.append(refusal_text(exc))
        errors.append(exc)

    spec: TargetSpec | None = None
    resolved_dest = _inherit_rules_paths(home, record, resolved_dest, bucket_dir)
    try:
        spec = _resolve_target(
            home,
            bucket_dir,
            record.scope,
            destination,
            ref_name,
            user_claude_md=user_claude_md,
            variant=resolved_dest.variant,
            rules_topic=resolved_dest.rules_topic,
            rules_paths=resolved_dest.rules_paths,
            # inherited globs may have gone dead since they were routed;
            # the lesson is meant to fire if the files come back
            allow_empty_glob=allow_empty_glob or resolved_dest.rules_paths_from is not None,
        )
        spec = replace(spec, rules_paths_from=resolved_dest.rules_paths_from)
        _abort_if_unscopes_rules_file(spec, record_id, allow_unpathed=allow_unpathed)
    except VerbError as exc:
        would_refuse.append(refusal_text(exc))
        errors.append(exc)

    if spec is None:
        return RouteDryRunResult(
            id=record_id, destination=destination, scope=record.scope,
            would_refuse=would_refuse, refusal_errors=errors,
        )

    # The AS-IF-ROUTED record the byte prediction is computed from — a
    # fresh in-memory copy; the file on disk is never touched.
    simulated = Record.from_text(record.to_text())
    routed_at = _now_iso()
    routing: dict = {
        "routed_at": routed_at,
        "destination": destination,
        "by": resolved_by,
    }
    if destination == "reference" and ref_name is not None:
        routing["reference_file"] = ref_name
    if resolved_dest.variant is not None:
        routing["variant"] = resolved_dest.variant
    simulated.set_routing(routing)
    simulated.set_status("routed")

    # Gate SH2b F3(a): the predecessor's retirement pre-flight, run as the
    # real route runs it (`_execute_route`, with this route's own write as
    # `after_route`), so a predecessor whose shelf or pointer file the
    # retirement cannot change -- tracked by git in a plain host -- refuses
    # here exactly as it refuses the run. Reads only, like every check here.
    if old_record is not None and old_path is not None:
        try:
            _retirement_preflight(
                home, old_record, old_path.parent.parent, [],
                user_claude_md=user_claude_md, after_route=(spec, simulated),
            )
        except (VerbError, LedgerOpsError) as exc:
            would_refuse.append(refusal_text(exc))
            errors.append(exc)

    region_kind = _region_kind_for(spec)
    unified, added, removed = "", 0, 0
    already_present: bool | None = None

    if region_kind == "managed":
        current = (
            compiled.region_bytes(
                spec.target.read_text(encoding="utf-8"), "managed"
            )
            if spec.target is not None and spec.target.is_file()
            else None
        ) or b""
        expected = _expected_managed_region(home, spec, extra_record=simulated) or b""
        already_present = current == expected
        unified, added, removed = _unified_diff_stats(current, expected)
    elif destination == "reference":
        ref_path = (
            spec.target
            if spec.target is not None
            else reference_target_path(spec.refs_dir, ref_name)
            if spec.refs_dir is not None
            else None
        )
        if ref_path is not None:
            current = (
                ref_path.read_bytes() if ref_path.is_file() else b""
            )
            if os.name == "nt" and current:
                # The expectation is the text as read (LF); the write keeps
                # the file's own endings, so compare like with like.
                try:
                    current = ref_path.read_text(encoding="utf-8").encode("utf-8")
                except UnicodeDecodeError:
                    pass
            expected = _expected_reference_region(spec, simulated, ref_path) or current
            already_present = simulated.id in current.decode("utf-8", errors="replace")
            unified, added, removed = _unified_diff_stats(current, expected)
    # new-skill: scaffolds a directory, not a single region — no diff to
    # preview; destination/target/host are still reported below.
    if not would_refuse:
        _leave_routed(
            home, path, record, spec, None, by=resolved_by, note=note,
            follow_up=follow_up, supersedes=supersedes,
        )

    return RouteDryRunResult(
        id=record_id,
        destination=destination,
        variant=resolved_dest.variant,
        scope=record.scope,
        host=str(spec.host_path),
        mode=spec.mode,
        target=str(spec.target) if spec.target is not None else None,
        region=region_kind,
        already_present=already_present,
        added_lines=added,
        removed_lines=removed,
        unified_diff=unified,
        would_refuse=would_refuse, refusal_errors=errors,
    )


def _show_bucket_of(home: Path, path: Path):
    """Reconstruct the :class:`Bucket` a record path lives under, without
    a second `discover_buckets` scan — `show` already has the path."""
    bucket_dir = path.parent.parent
    if bucket_dir == home / "user":
        return Bucket(path=bucket_dir, scope="user", name="user")
    if bucket_dir.parent == home / "skills":
        return Bucket(path=bucket_dir, scope="skill", name=bucket_dir.name)
    return Bucket(path=bucket_dir, scope="project", name=bucket_dir.name)


def _show_canon_info(home: Path, bucket, record: Record) -> dict:
    """`show`'s ``canon`` block (U-verbs §4.3) — resolved READ-ONLY off
    the record's stored ``routing`` block (never invents a target for an
    unrouted record). ``present`` is computed from the TARGET FILE'S
    ACTUAL CONTENT — never from ``routing`` (``SHOW1``'s own
    discriminator: a hand-deleted entry must read ``present: false``
    while ``routing.destination`` stays unchanged)."""
    info: dict = {
        "destination": None,
        "target": None,
        "host": None,
        "mode": None,
        "present": False,
    }
    routing = record.routing
    if routing is None:
        return info
    destination = routing.get("destination")
    info["destination"] = destination
    target: Path | None = None
    host: Path | None = None
    if destination in ("skill-md", "claude-md", "new-skill"):
        target = managed_target_for(home, bucket, record)
        try:
            if bucket.scope == "skill":
                root = bucket_project_path(bucket.path) or load_hosts(home).skills_root
                host = Path(root) if root is not None else None
            elif record.scope == "project":
                h = bucket_project_path(bucket.path)
                host = Path(h) if h is not None else None
            else:
                host = names.user_claude_file(DEFAULT_USER_CLAUDE_MD).parent
        except HostsError:
            host = None
    elif destination == "reference":
        try:
            if bucket.scope == "skill":
                refs = skill_dir_for(load_hosts(home), bucket.name) / "references"
                root = load_hosts(home).skills_root
                host = Path(root) if root is not None else None
            elif record.scope == "project":
                h = bucket_project_path(bucket.path)
                refs = Path(h) / "references" if h is not None else None
                host = Path(h) if h is not None else None
            else:
                refs = None
        except HostsError:
            refs = None
        if refs is not None:
            target = reference_target_path(refs, routing.get("reference_file"))
    elif destination == "hook":
        hook_meta = routing.get("hook") or {}
        rel = hook_meta.get("path")
        if rel is not None and record.scope == "project":
            h = bucket_project_path(bucket.path)
            if h is not None:
                host = Path(h)
                target = Path(h) / rel
    if host is not None:
        info["host"] = str(host)
        try:
            info["mode"] = host_mode(
                home, host,
                registration="skills-root" if bucket.scope == "skill" and not (bucket.path / "meta.yaml").exists() else "project",
            )
        except Exception:  # noqa: BLE001 — a resolution problem here must
            info["mode"] = None  # never break a read-only detail view
    if target is not None:
        info["target"] = str(target)
        if target.is_file():
            try:
                text = target.read_text(encoding="utf-8")
                info["present"] = record.id in text
            except (OSError, UnicodeDecodeError):
                info["present"] = False
    return info


def _show_lifecycle(home: Path, record_id: str) -> list[dict]:
    """The record's commit history — ``git -C <home> log --grep=<id>
    --oneline``, newest-first as git itself orders it. M-G: a LOCAL,
    read-only git call — bounded the same as every other one
    (``gitops.GIT_LOCAL_TIMEOUT``) via the shared primitive rather than a
    bare, unbounded ``subprocess.run``. A wedged git here is a detail-view
    surface, not a mutation: it degrades to an empty history rather than
    raising and taking the whole ``show`` verb down with it."""
    from .primitives import procs

    try:
        proc = procs.run_bounded(
            [
                "git", "-C", str(home), "log",
                f"--grep={record_id}", "--fixed-strings",
                "--pretty=format:%H%x09%ad%x09%s", "--date=short",
            ],
            timeout=gitops.GIT_LOCAL_TIMEOUT,
        )
    except procs.BoundedTimeout:
        return []
    out: list[dict] = []
    for line in proc.stdout.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        sha, date_str, subject = parts
        out.append({"sha": sha[:7], "date": date_str, "subject": subject})
    return out


def show(home: Path | str, record_id: str) -> dict:
    """Read-only record detail (U-verbs §4.3). Mutates nothing, takes no
    lock, holds no sentinel — every field is a read. ``canon.present`` is
    computed from the target file's ACTUAL content, never from
    ``routing`` (``SHOW1``)."""
    home = Path(home)
    path = find_record_path(home, record_id)  # pending OR resolved
    record = Record.from_path(path)
    bucket = _show_bucket_of(home, path)
    bucket_label = (
        "user" if bucket.scope == "user"
        else f"skills/{bucket.name}" if bucket.scope == "skill"
        else f"projects/{bucket.name}"
    )
    entry = QueueEntry(path=path, record=record)
    prop = proposal_info(entry)
    routing = record.routing
    return {
        "id": record.id,
        "status": record.status,
        "scope": record.scope,
        "kind": record.kind,
        "type": record.type,
        "bucket": bucket_label,
        "created_at": record.created_at,
        "sightings": record.sightings,
        "deferred_until": record.deferred_until,
        "deferred_count": record.deferred_count,
        "superseded_by": record.superseded_by,
        # S-67: the ONE display helper's rendering of the raw field
        # above -- "replaced by lrn-…" / "retired, covered by
        # <kind>:<name>" / "retired, covering surface unrecorded" --
        # additive (never removes `superseded_by`, so a `--json`
        # consumer reading the raw field is unaffected). The field is
        # mutable in every status: a merge-collapse loser can remain
        # pending while naming its survivor (02-schema §2), so status
        # must not gate the helper. It already returns "" for None.
        "supersession": records_mod.supersession_display(record),
        "resolution_note": record.resolution_note,
        "routing": (
            {
                "destination": routing.get("destination"),
                "routed_at": routing.get("routed_at"),
                "by": routing.get("by"),
                "variant": routing.get("variant"),
                "follow_up": routing.get("follow_up"),
                # a path-scoped rule's scope: what a successor's route
                # (or a steward/overseer sheet line) needs to see to
                # reuse the globs
                "rules_topic": routing.get("rules_topic"),
                "rules_paths": routing.get("rules_paths"),
                "rules_paths_from": routing.get("rules_paths_from"),
            }
            if routing is not None
            else None
        ),
        "canon": _show_canon_info(home, bucket, record),
        "proposal": {
            "present": prop["has_proposal"],
            "fresh": prop["proposal_fresh"] if prop["has_proposal"] else None,
            "destination": prop["destination"],
            "already_canon": prop["already_canon"] if prop["has_proposal"] else None,
        },
        "recurrences": list(record.recurrences),
        "dismissed_suspects": list(record.dismissed_suspects),
        "last_confirmed": record.last_confirmed,
        "history": list(record.history),
        "notes": list(record.notes),
        "lifecycle": _show_lifecycle(home, record_id),
    }


@dataclass(frozen=True)
class _CollapseCtx:
    """Collapse's raw materials, resolved by :func:`_load_cluster` (disk-
    shape-specific — reads ``bucket_dir/proposals/<cluster_id>.yaml`` and
    every member's pending file — so it stays in the ``route`` adapter,
    never in :func:`_execute_route`). The core owns the MUTATIONS
    (M-W: collapse's transaction intent is recorded here); this struct is
    just the plumbing between them. ``route_direct`` has no cluster to
    read (no proposal, no pending siblings) and never constructs one —
    the core's ``collapse=None`` path is what ``route_direct`` always
    takes."""

    cluster_id: str
    pending_path: Path  # survivor's ON-DISK pending file (merge target)
    merge_path: Path  # the merge proposal, removed after a clean route
    losers: list[str]


def _complete_old_retirement(
    home: Path,
    spec: TargetSpec,
    old_retire: "_Retirement | None",
    old_id: str | None,
    old_record: Record | None,
    old_observed_hash: str | None,
    *,
    verb_label: str,
    record_id: str,
    warnings: list[str],
    receipt_retries: dict[Path, _CompileReceiptRetry],
    intent: "intents.Intent | None" = None,
) -> list[Path]:
    """D-3 completion (code gate r1 fold, coordinator ruling 2026-08-28):
    a `teach --supersedes` completion's host-side cleanup is functionally
    the same retirement `supersede()` does standalone. Was a near-verbatim
    duplicate between `route` (verbs.py 4033-4085) and `route_direct`
    (4489-4539) before this move (census §2) — one copy now, called from
    inside :func:`_execute_route`'s lock for either adapter.

    Returns the touched-path addendum (a compile-record entry, or a hook
    script removal record) — empty when there is nothing to retire, or
    the successor's own compile already regenerated the same target
    (``_write_retirement_compile_record`` returning ``None`` for a reason
    OTHER than "no removal needed" is handled by its own return contract:
    see its docstring)."""
    if old_retire is None:
        return []
    touched: list[Path] = []
    old_record_path = _write_retirement_compile_record(
        home,
        old_retire,
        old_observed_hash,
        by=f"{verb_label} {record_id} (supersedes {old_id})",
        skip_target=spec.target,
        intent=intent,
        warnings=warnings,
        receipt_retries=receipt_retries,
    )
    if old_record_path is not None:
        touched.append(old_record_path)
    elif old_retire.removal is not None:
        if old_record is None:
            # D-3 (code gate r2 fold): an `assert` here is STRIPPED under
            # `python -O` — an explicit raise stays load-bearing
            # regardless of interpreter flags. Provably unreachable in
            # practice: `old_retire` is only ever set when `old_record is
            # not None` (M-R: `_execute_route`'s old-id preflight gates
            # this the same way for both adapters before calling this
            # helper) — pyright just cannot connect the two names'
            # narrowing across the call boundary on its own.
            raise VerbError(
                "internal invariant violated: old_retire is set but "
                f"old_record is None ({verb_label} {record_id} "
                f"supersedes {old_id})"
            )
        old_host_repo, old_script_abs, _old_rel, old_removal_mode = old_retire.removal
        old_removal_record_path = _resync_region_entry(
            home,
            host_path=old_host_repo,
            scope_kind=_hook_scope_kind(old_record),
            mode=old_removal_mode,
            target=old_script_abs,
            region_kind="script",
            expected=None,
            observed_hash=None,
            delete=True,
            by=f"{verb_label} {record_id} (supersedes {old_id})",
            intent=intent,
        )
        if old_removal_record_path is not None:
            touched.append(old_removal_record_path)
    return touched


def _resync_three_regions(
    home: Path,
    spec: TargetSpec,
    record_id: str,
    *,
    hook_route: "_HookRoute | None",
    routed_record: Record,
    verb_label: str,
    intent: "intents.Intent | None" = None,
) -> list[Path]:
    """REC7: the compile record covers the two region kinds
    ``_write_compile_record_entry`` never resolves — ``reference`` (which
    also writes a ``pointer``) and ``script`` (hook) — by name, rather
    than through that generic managed-region dispatch. Was a near-
    verbatim duplicate between `route` (verbs.py 4096-4159) and
    `route_direct` (4550-4607) before this move (census §2).

    ``routed_record`` is the record AS IT LOOKS after the first write —
    for the git-mv adapter this is a fresh ``Record.from_path`` re-read
    (the pre-lock ``record`` object's ``routing`` is stale, mutated only
    on disk by ``resolve_record``); for the direct-write adapter it is
    the SAME in-memory object the caller already mutated
    (``set_routing``/``set_status``) before the write. Passing the wrong
    one silently reads a stale/absent ``routing`` block for the
    ``reference`` region's expected-bytes computation — callers build
    this value explicitly, right after the first-write dispatch, rather
    than the core guessing which shape it is."""
    touched: list[Path] = []
    if spec.destination == "reference" and spec.refs_dir is not None:
        ref_path = reference_target_path(spec.refs_dir, spec.ref_name)
        if ref_path.name != FORBIDDEN_REFERENCE_BASENAME:
            ref_observed = _observe_region_hash_at(ref_path, "reference")
            ref_expected = _expected_reference_region(spec, routed_record, ref_path)
            ref_record_path = _resync_region_entry(
                home,
                host_path=spec.host_path,
                scope_kind=spec.scope_kind,
                mode=spec.mode,
                target=ref_path,
                region_kind="reference",
                expected=ref_expected,
                observed_hash=ref_observed,
                by=f"{verb_label} {record_id}",
                intent=intent,
            )
            if ref_record_path is not None:
                touched.append(ref_record_path)
            if spec.pointer_surface is not None:
                ptr_observed = _observe_region_hash_at(spec.pointer_surface, "pointer")
                ptr_expected = _expected_pointer_region(spec, ref_path)
                ptr_record_path = _resync_region_entry(
                    home,
                    host_path=spec.host_path,
                    scope_kind=spec.scope_kind,
                    mode=spec.mode,
                    target=spec.pointer_surface,
                    region_kind="pointer",
                    expected=ptr_expected,
                    observed_hash=ptr_observed,
                    by=f"{verb_label} {record_id}",
                    intent=intent,
                )
                if ptr_record_path is not None:
                    touched.append(ptr_record_path)
    elif (
        spec.destination == "hook"
        and hook_route is not None
        and spec.target is not None
    ):
        script_observed = _observe_region_hash_at(spec.target, "script")
        script_expected = hook_route.script.encode("utf-8")
        script_record_path = _resync_region_entry(
            home,
            host_path=spec.host_path,
            scope_kind=spec.scope_kind,
            mode=spec.mode,
            target=spec.target,
            region_kind="script",
            expected=script_expected,
            observed_hash=script_observed,
            by=f"{verb_label} {record_id}",
            intent=intent,
        )
        if script_record_path is not None:
            touched.append(script_record_path)
    return touched


def _supersede_precheck(home: Path, old_id: str, new_id: str, *, verb: str) -> None:
    """E3b (the E1 gate's D2): every refusal :func:`ledger_ops.supersede_record`
    would give *old_id* -- a self-cycle, a longer cycle, its status, and,
    while the steward acts, the overseer's hold (``require_status`` runs
    ``refuse_held``) -- asked with nothing written. A caller that writes a
    new record before it supersedes the old one asks this first, under the
    same lock, so a refusal there leaves nothing on disk. Pure."""
    if old_id == new_id:
        raise ledger_ops.SheetLineRefusal(f"record {old_id} cannot supersede itself")
    supersede_cycle_check(home, old_id, new_id)
    require_status(home, old_id, RESOLVABLE_STATUSES, verb=verb)


def _routing_fields(spec: TargetSpec, hook_route: "_HookRoute | None") -> dict[str, Any]:
    """The routing a route or a reroute into *spec* stores, as keywords for
    `ledger_ops` -- persisted FROM the RESOLVED spec, not a pre-resolve
    value: the one source that can never diverge from what was actually
    written (A2 §4.3/§4.4). The preview of a sheet reads it too."""
    return {
        "destination": spec.destination,
        "reference_file": spec.ref_name if spec.destination == "reference" else None,
        "hook": hook_route.meta if hook_route is not None else None,
        "new_skill": spec.new_skill if spec.destination == "new-skill" else None,
        "variant": spec.variant,
        "rules_topic": spec.rules_topic,
        "rules_paths": list(spec.rules_paths) if spec.rules_paths else None,
        "rules_paths_from": spec.rules_paths_from,
        "allow_empty_glob": spec.glob_bypass,
        "glob_bypass_reason": spec.glob_bypass_reason,
    }


def _leave_routed(
    home: Path, path: Path, record: Record, spec: TargetSpec, hook_route: "_HookRoute | None",
    *, by: str, note: str | None, follow_up: dict | None, supersedes: list[str],
) -> None:
    """W-316: leave in the open preview what a route that would apply leaves
    in the ledger: the lesson routed, and *supersedes* -- the predecessor it
    completes and the lessons a merge takes in -- superseded by it. Nothing
    outside a preview (`route --dry-run`)."""
    if not ledger_ops.in_preview():
        return
    fields = _routing_fields(spec, hook_route)
    record.set_routing(ledger_ops.routing_block(
        fields.pop("destination"), by=by, follow_up=follow_up, **fields
    ))
    ledger_ops.resolve_in_memory(record, "routed", note=note)
    ledger_ops.leave_in_preview(path, record)
    for old_id in supersedes:
        old_path = find_record_path(home, old_id)
        old = current_record(old_path)
        ledger_ops.resolve_in_memory(old, "superseded", superseded_by=record.id)
        ledger_ops.leave_in_preview(old_path, old)


def _execute_route(
    home: Path,
    record: Record,
    spec: TargetSpec,
    *,
    by: str,
    hook_route: "_HookRoute | None",
    note: str | None,
    no_push: bool,
    on_first_write: str,
    bucket_dir: Path,
    sentinel_owned: bool,
    old_id: str | None,
    old_record: "Record | None",
    old_path: "Path | None",
    verb_label: str = "route",
    project_path: Path | None = None,
    user_claude_md: Path | str | None = None,
    follow_up: dict | None = None,
    collapse: "_CollapseCtx | None" = None,
    capture_diff: bool = False,
    execution: execution_evidence.ExecutionRef | None = None,
    subject: str | None = None,
    stamp_by: str | None = None,
) -> VerbResult:
    """THE pinned route sequence (M-R, lane L7): every step `route`
    (pending-file input, git-mv) and `route_direct` (in-memory record,
    direct write) share, in order — old-record retirement preflight
    (the supersede SCAN-and-status-check half stays adapter-side, pre-
    sentinel; see the ``old_id``/``old_record``/``old_path`` paragraph
    below), collapse's in-memory merge, the first write
    (``on_first_write``: ``"resolve"`` calls :func:`resolve_record`
    (git-mv pending→resolved + frontmatter rewrite) — ``"direct"`` writes
    *record* straight into ``resolved/``), old_id/losers supersession,
    the merge-proposal cleanup, the compile-record entry (REC9: same
    ledger commit), D-3 retirement completion
    (:func:`_complete_old_retirement`), the three-region resync
    (:func:`_resync_three_regions`), the pinned commit, `route` telemetry
    (spooled BEFORE the host phase — a host-phase failure must not
    undercount it), the host phase, the retirement host phase, and the
    push+:class:`VerbResult` assembly.

    ``on_first_write`` is a STRING flag, not a callable: `test_lock_
    invariant.py`'s call-graph walker only resolves same-module/imported
    ``ast.Name`` callees — a parameter-bound callable is invisible to it,
    which would misclassify ``resolve_record``/``Record.write`` as
    unreachable roots (no caller the walker can see) and flag them
    unlocked. An in-core ``if`` keeps both mutations statically,
    resolvably under this function's own `with _ledger_write(home),
    gitops.host_lock(...)` block.

    ``capture_diff`` is the ONE step that is genuinely present-or-absent
    rather than shaped-the-same: `route_direct`'s `VerbResult.diff` has
    always carried the staged ledger diff + host diff (+ the hook script,
    prefixed) — T8's invocation-is-approval contract needs it printed;
    `route`'s has always been the hook script alone, or `None` — the CLI
    verb's own diff story is separate (`route --dry-run`'s unified diff).
    Unifying the TEXT would silently change one adapter's printed output;
    parametrizing whether the extra pre-commit ``gitops.stage`` +
    ``gitops.staged_diff`` capture runs preserves both byte-for-byte.

    ``verb_label`` (``"route"`` | ``"route-direct"``) is the OTHER
    deliberate, adapter-owned divergence (census §2): it never appears in
    the commit SUBJECT (always literally ``"route"``, both adapters) —
    only in the compile-record's internal ``by=`` provenance trace, which
    has always told the two callers apart. `sentinel_owned` is threaded
    in rather than recomputed: the sentinel hold wraps this ENTIRE call
    (`try`/`finally: hold.release()`) in the adapter, which is the only
    place that knows whether it took ownership.

    ``old_id``/``old_record``/``old_path`` are threaded in, PRE-COMPUTED
    by the caller, rather than derived here from ``record.supersedes``:
    the module docstring pins "(a) scan, THEN (b) sentinel self-hold",
    and both predecessors ran the OLD record's own scan-and-status-check
    as part of that same pre-sentinel (a) step (`route` at the original
    verbs.py 3812-3821, `route_direct` at 4363-4372, both before their
    `hold = sentinel.hold()`). Computing it inside this function instead
    would run it AFTER the adapter's `sentinel.hold()` in both callers —
    harmless in practice (the hold is released in the adapter's `finally`
    regardless of where inside the `try` a refusal fires) but a real
    ordering deviation from a documented invariant; each adapter keeps
    doing this preflight itself, at the same pre-sentinel point it always
    did, and simply hands the three results through.

    ``subject`` (E1): the commit subject in place of the pinned ``route``
    one, for :func:`replace_lesson`, whose commit is the old lesson's correction
    (``self-learn: replace lrn-old → lrn-new (<dest>)``): a steward
    re-drive finds a line's proof commit by ``self-learn: <verb> <id>``
    (`execution_evidence._subject_matches`). ``None`` keeps the route
    subject byte-for-byte."""
    home = Path(home)
    record_id = record.id

    warnings: list[str] = []
    old_retire: _Retirement | None = None
    old_observed_hash: str | None = None
    if old_record is not None:
        # narrowing aid for pyright, not a runtime-load-bearing check:
        # `old_path` is set in the same `if old_id is not None:` branch
        # that produces `old_record` a few lines above, so `old_record
        # is not None` already implies `old_path is not None` — an
        # `assert` here is STRIPPED under `python -O` (D-3), but nothing
        # downstream can silently misbehave on a stale `None`: the next
        # line's `old_path.parent.parent` would raise `AttributeError`
        # regardless of interpreter flags.
        assert old_path is not None
        old_retire = _retirement_preflight(
            home,
            old_record,
            old_path.parent.parent,
            warnings,
            user_claude_md=user_claude_md,
            # S-80: this route's own write lands first (onto the same shelf,
            # it keeps that shelf from emptying), so the old shelf's check
            # judges what the retirement will really change.
            after_route=(spec, record),
        )
        old_observed_hash = _observe_retirement_region(old_retire)

    losers: list[str] = collapse.losers if collapse is not None else []
    if collapse is not None:
        superseded = losers + ([old_id] if old_id else [])
        suffix = f" (collapse {collapse.cluster_id}, supersedes {', '.join(superseded)})"
    else:
        suffix = f" (supersedes {old_id})" if old_id else ""
    message_target = (
        f"new-skill:{spec.new_skill}" if spec.destination == "new-skill" else spec.destination
    )
    message = subject or f"self-learn: route {record_id} → {message_target}{suffix}"
    routed_at = _now_iso()

    merged: Record | None = None
    if collapse is not None:
        # Merge the losers into an IN-MEMORY survivor (route only —
        # `route_direct` never sets `collapse`): evidence gains their
        # provenance plus one merged_from marker per loser, sightings
        # becomes the cluster total. Nothing touches disk until preflight
        # has passed; the merged_from markers make a crash-window retry
        # idempotent (an already-folded loser is skipped).
        merged = Record.from_path(collapse.pending_path)
        already_folded = {
            e.get("merged_from") for e in merged.evidence if e.get("merged_from")
        }
        total_sightings = merged.sightings
        for rid in losers:
            if rid in already_folded:
                continue
            lr = Record.from_path(collapse.pending_path.parent / f"{rid}.md")
            for entry in lr.evidence:
                merged.append_evidence(entry)
            merged.append_evidence(
                {"merged_from": rid, "sightings": lr.sightings, "ts": routed_at}
            )
            total_sightings += lr.sightings
        merged.set_sightings(total_sightings)

    with _ledger_write(home) as recovered, gitops.host_lock(spec.host_path, spec.mode):
        intents.announce_recovered(recovered)
        if record.scope.startswith("skill:"):
            if _project_skill(home, record.scope, spec.destination) != spec.project_skill:
                raise DestinationUnavailable("Skill registration changed during routing. Retry the route.")
            _check_project_skill(spec, removal=False)
        # Observe the region NOW — before anything below mutates the
        # ledger — so the compile record's `based_on_sha256` is the state
        # THIS write is based on, never a later re-read (U-hostmode
        # §4.5b/REC12/REC13).
        observed_hash = _observe_region_hash(spec)

        if old_id is not None:
            # E3b (the E1 gate's D2): the predecessor's own refusals --
            # status, cycle and the S-81 hold -- are read HERE, under the
            # lock and before the first write. `supersede_record` below
            # makes the same checks, but only after the new record is on
            # disk, so a hold appearing after the pre-lock checks used to
            # leave an uncommitted, live record behind. E3b fold (gate N5):
            # before the collapse intent opens too, so a refusal here
            # leaves no open intent behind.
            _supersede_precheck(home, old_id, record_id, verb="route")

        # M-W (D7): collapse folds several files (the survivor's merge
        # write, its git-mv into resolved/, a supersede-git-mv per
        # old_id/loser, the merge-proposal removal) into ONE commit — a
        # SIGKILL between any two of them leaves a staged rename or a
        # staged deletion, and `reconcile._BLOCKING_CODES` refuses to
        # touch either shape forever (a half-committed `git mv`/`git rm`
        # must never be completed one file at a time). The intent
        # brackets exactly that span: opened here, before the first
        # mutation, closed by `intents.finish` right after the ledger
        # commit below.
        #
        # Gate r1 MAJOR-1 (supersedes the original M-W design, which left
        # this section covering only the paths above): the compile-record
        # writes further down (`_write_compile_record_entry`,
        # `_complete_old_retirement`, `_resync_three_regions`) are now
        # covered TOO — not by listing them here (their host/slug is not
        # resolved yet at this point), but via `intents.add_step`, called
        # from inside each of those three right before its own write, at
        # the moment its target path (`home/compiled/<slug>.yaml`)
        # becomes known. `reconcile._RECONCILABLE_HOME` still heals a
        # LEFTOVER compile-record orphan on its own (path-shape + M-C
        # content validation) regardless of which operation orphaned it —
        # that redundancy is fine — but relying on it ALONE let a kill in
        # this specific window commit a compile record for a route the
        # SAME `reconcile()` call had just rolled back (gate r1 measured
        # this live: `compiled/<host>.yaml` ended up naming a route that
        # no longer existed). Every step this intent now covers lands in
        # ONE commit on roll-forward — the two-commit split the original
        # design accepted (a separate `reconcile()` orphan-scan commit
        # for the leftover compile records) no longer happens, because
        # there is nothing left uncovered for that scan to pick up. A
        # plain (non-collapse) route is out of D7's scope entirely:
        # `intent` stays `None` throughout, so every `add_step` call
        # above no-ops, exactly the pre-existing behavior.
        intent: intents.Intent | None = None
        if collapse is not None:
            intent_paths: list[Path] = [
                collapse.pending_path,
                bucket_dir / "resolved" / f"{record_id}.md",
            ]
            if old_id is not None:
                assert old_path is not None  # see the narrowing note above
                if old_path.parent.name == "pending":
                    intent_paths += [
                        old_path,
                        old_path.parent.parent / "resolved" / f"{old_id}.md",
                    ]
                else:
                    intent_paths.append(old_path)
            for loser_id in losers:
                intent_paths += [
                    collapse.pending_path.parent / f"{loser_id}.md",
                    bucket_dir / "resolved" / f"{loser_id}.md",
                ]
            if collapse.merge_path.exists():
                intent_paths.append(collapse.merge_path)
            intent = intents.begin(home, "collapse", intent_paths, message)

        if merged is not None:
            merged.write(collapse.pending_path)  # type: ignore[union-attr]

        if on_first_write == "resolve":
            touched = resolve_record(
                home,
                record_id,
                "routed",
                by=by,
                routed_at=routed_at,
                note=note,
                follow_up=follow_up,
                verb="route",
                **_routing_fields(spec, hook_route),
            )
            routed_record = Record.from_path(
                bucket_dir / "resolved" / f"{record_id}.md"
            )
        elif on_first_write == "direct":
            resolved_path = bucket_dir / "resolved" / f"{record_id}.md"
            touched = [resolved_path]
            if record.scope.startswith("skill:"):
                meta = project_skills.ensure(home, bucket_dir.name, expected=spec.project_skill)
                if meta:
                    touched.append(meta)
            resolved_path.parent.mkdir(parents=True, exist_ok=True)
            record.write(resolved_path)
            if record.scope == "project":
                touched.append(ensure_project_meta(bucket_dir, project_path))
            routed_record = record
        else:
            raise ValueError(f"_execute_route: unknown on_first_write {on_first_write!r}")

        if old_id is not None:
            # teach --supersedes completion-at-route: SAME commit (08 §1
            # Corrective-supersession pin).
            touched = touched + supersede_record(home, old_id, record_id, verb="route")
        for loser_id in losers:
            # collapse: losers superseded by the survivor, SAME commit.
            touched = touched + supersede_record(home, loser_id, record_id, verb="route")
        if collapse is not None and collapse.merge_path.exists():
            # belt-and-braces: the sibling sweep removes it when it names
            # the survivor; an inconsistent leftover is removed here.
            from .ledger_ops import _remove_file

            try:
                if _remove_file(home, collapse.merge_path):
                    touched = touched + [collapse.merge_path]
            except gitops.GitOpsError as exc:
                raise gitops.HalfWrittenError.for_commit(
                    home, message, [*touched, collapse.merge_path], exc
                ) from exc

        # U-hostmode REC1/REC9: the compile record's EXPECTATION can only
        # be computed now — the record file rides THIS SAME ledger commit.
        # Gate r1 MAJOR-1: `intent=intent` threads through to every
        # compile-record write below (this call, `_complete_old_
        # retirement`, `_resync_three_regions`) so each one registers
        # its own path via `intents.add_step` right before its write —
        # closing the gap where a kill between any of these three and
        # `intents.complete` used to land a compile record for a route
        # that intent recovery then rolled BACK, and vice versa.
        receipt_retries: dict[Path, _CompileReceiptRetry] = {}
        record_path = _write_compile_record_entry(
            home, spec, observed_hash, by=f"{verb_label} {record_id}", intent=intent,
            warnings=warnings, receipt_retries=receipt_retries,
        )
        if record_path is not None:
            touched = touched + [record_path]

        touched = touched + _complete_old_retirement(
            home,
            spec,
            old_retire,
            old_id,
            old_record,
            old_observed_hash,
            verb_label=verb_label,
            record_id=record_id,
            warnings=warnings,
            receipt_retries=receipt_retries,
            intent=intent,
        )
        touched = touched + _resync_three_regions(
            home,
            spec,
            record_id,
            hook_route=hook_route,
            routed_record=routed_record,
            verb_label=verb_label,
            intent=intent,
        )
        if old_retire is not None and old_retire.reference is not None and old_id is not None:
            # The superseded record's shelf (S-77 (3) as amended): its
            # entry leaves at the retirement host phase below, AFTER this
            # route's own host write -- so these entries are written after
            # `_resync_three_regions`'s and predict what both writes leave
            # when they share the shelf or its pointer surface.
            #
            # Gate SH2 finding 3: the old shelf may live in ANOTHER host
            # (a project lesson superseding a skill lesson), whose files
            # are read here for the prediction -- so under THAT host's
            # lock, as its removal below is. Taken last, inside the ledger
            # lock and this route's host lock: ledger before host, the one
            # order (re-entrant when both hosts share a repository). The
            # two host locks nest under the ledger lock, which one process
            # holds at a time, so no other route can hold them the other way
            # round; a host phase run without the ledger lock takes one host
            # lock (plus, under G1, the lock of another repository only for
            # a file a symlink takes there -- bounded by the lock timeout).
            # `_ledger_write` is already held here (a re-entrant
            # pass-through); naming it first in the same `with` keeps the
            # order written down where §4.5b's pin reads it.
            old_ref_spec = old_retire.reference[1]
            with _ledger_write(home), gitops.host_lock(
                old_ref_spec.host_path, old_ref_spec.mode
            ):
                touched = touched + _shelf_retirement_records(
                    home,
                    old_retire.reference,
                    old_id,
                    by=f"{verb_label} {record_id} (supersedes {old_id})",
                    intent=intent,
                    after_route=(spec, routed_record),
                )

        if intent is not None and execution is not None:
            # Collapse roll-forward commits use the intent's pinned subject
            # without a body. Register and mutate the manifest before
            # ``complete`` so the mutation and its first proof are restored
            # or committed together by existing intent recovery.
            proof_path = execution_evidence.write_compound_proof(intent, execution)
            if proof_path not in touched:
                touched.append(proof_path)

        if intent is not None:
            # M-W (D7): every collapse mutation has now landed on disk —
            # record each step's REAL final state in one pass. A crash
            # before this line leaves every step's `new_sha` unrecorded
            # (`recover()` restores); a crash after it (commit included)
            # leaves every step verified (`recover()` rolls forward).
            intents.complete(intent)

        if capture_diff:
            try:
                staged = gitops.stage(home, touched)
                diff_text: str | None = gitops.staged_diff(home, staged)
            except gitops.GitOpsError as exc:
                raise gitops.HalfWrittenError.for_commit(
                    home, message, touched, exc
                ) from exc
            _, sha = _commit_ledger(
                home, touched, message,
                _body_with_by_trailer(note, stamp_by, execution),
            )
        else:
            diff_text = None
            staged, sha = _commit_ledger(
                home, touched, message,
                _body_with_by_trailer(note, stamp_by, execution),
            )

        if intent is not None:
            # The commit landed — this intent's job is done.
            intents.finish(intent)

        # `route` telemetry (11 §4.3, U-reach §2.2): placed immediately
        # after the ledger commit closes — the ledger commit IS the
        # routing (doc 13 §4.1) — so a host-phase failure below must
        # still leave this event spooled.
        telemetry.spool_quiet(
            "route",
            record=record_id,
            destination=spec.destination,
            scope=record.scope,
            by=by,
            variant=spec.variant,
        )

        # (e) HOST phase: compile from the committed ledger state + host
        # commit, still under the sentinel hold AND both locks — only the
        # push (below) sits outside.
        host_note = note
        if hook_route is not None:
            snippet_block = f"settings.json snippet:\n{hook_route.snippet}"
            host_note = f"{note}\n\n{snippet_block}" if note else snippet_block
        compile_result, host_sha = _host_phase(
            home,
            spec,
            record_id,
            routed_record=routed_record,
            note=host_note,
            message=message,
            warnings=warnings,
            user_push=not no_push,
            receipt_retries=receipt_retries,
        )

    # (e2) retirement HOST phase for the superseded old record.
    retire_notes: list[str] = []
    old_host_sha = None
    old_host_repo = None
    if old_retire is not None:
        old_host_sha, old_host_repo = _retirement_host_phase(
            home,
            old_retire,
            old_id,
            note=note,
            message=message,
            warnings=warnings,
            post_notes=retire_notes,
            skip_target=spec.target,
            user_push=not no_push,
            receipt_retries=receipt_retries,
        )

    if capture_diff and host_sha is not None and spec.mode == "git":
        host_diff = gitops._git(  # noqa: SLF001 — same module family
            spec.host_path, "show", "--format=", host_sha
        ).stdout
        diff_text = (diff_text or "") + host_diff
    if hook_route is not None:
        # The applied script bytes lead the printed diff, in full (08
        # §8.1 approval flow: visibility without a confirmation gate).
        if capture_diff:
            # always a `str` here: the `if capture_diff:` branch inside
            # the lock above always sets it — the assert is a narrowing
            # aid for pyright, not a runtime-load-bearing check (a stale
            # `None` would fail the `+` right below regardless).
            assert diff_text is not None
            diff_text = hook_route.script + "\n--- ledger ---\n" + diff_text
        else:
            diff_text = hook_route.script

    post_notes = (
        _hook_manual_steps(hook_route.snippet, spec.target.name, record_id=record_id)
        if hook_route is not None
        # SK2 (D7): no "run ./install.sh" step any more -- the route made
        # the ~/.claude/skills link itself.
        else [_new_skill_scaffold_note(spec, compile_result)]
        if spec.destination == "new-skill" and getattr(compile_result, "scaffolded", False)
        else []
    ) + retire_notes

    # (f) push ledger, then push host (pinned retry, has_remote-guarded).
    push = None if no_push else gitops.push_pending(home)
    host_push = None
    if not no_push and host_sha is not None and spec.mode == "git":
        host_push = gitops.push_if_remote(spec.host_path)
    if not no_push and old_host_sha is not None and old_host_repo is not None:
        # possibly the same repo as the successor's — a second push is a
        # no-op, and skipping it would strand the retirement commit
        # whenever the successor's own host commit didn't happen.
        gitops.push_if_remote(old_host_repo)

    return VerbResult(
        action="route",
        record_id=record_id,
        commit_message=message,
        commit_sha=sha,
        staged=staged,
        push=push,
        compile_result=compile_result,
        sentinel_owned=sentinel_owned,
        diff=diff_text,
        warnings=warnings,
        post_notes=post_notes,
        host_commit_sha=host_sha,
        host_push=host_push,
        target=spec.target,
        destination=spec.destination,
        variant=spec.variant,
        mode=spec.mode,
    )


def route(
    home: Path | str,
    record_id: str,
    *,
    dest: str | None = None,
    by: str | None = None,
    note: str | None = None,
    no_push: bool = False,
    user_claude_md: Path | str | None = None,
    follow_up: dict | None = None,
    collapse: str | None = None,
    allow_empty_glob: bool = False,
    execution: execution_evidence.ExecutionRef | None = None,
    hook_input: dict | None = None,
    rules_paths: list[str] | None = None,
    allow_unpathed: bool = False,
    stamp_by: str | None = None,
) -> VerbResult:
    """Route a pending record into canon. See the module docstring for the
    pinned sequence (M-R: the post-preflight half now lives once, in
    :func:`_execute_route`, shared with :func:`route_direct` — this
    function is the pending-file, git-mv ADAPTER: preflight the on-disk
    record + collapse cluster, resolve the destination/spec, then hand
    off); commit message ``self-learn: route lrn-… → <target>``
    (+ `` (supersedes lrn-…)`` when the record completes a
    ``teach --supersedes`` capture — old record superseded in the SAME
    commit). ``follow_up`` (11 §2.1: {action, unblocks_on?, note?}) rides
    the routing block — known-partial coverage, status stays terminal.
    ``allow_empty_glob`` (A2 §5.1 / U-glob) is the sanctioned escape past
    a rules route's zero-match or budget-exhausted glob refusal, EITHER
    scope — the write-the-rule-before-the-files case; the bypass and its
    reason are recorded in the routing block (§13 item 3, U-glob §6.5).

    ``hook_input`` (U3b, S-72): a hook route's compile input carried by the
    sheet item itself -- ``{rationale, hook: {tools, path_regex,
    deny_message}, examples: {allow, deny}}``, or a warning hook's
    ``{mode: warn, event, …, warn_message}`` with ``{allow, warn}`` (S-73)
    -- in place of an analyst
    proposal (:func:`_prepare_sheet_hook`). Only with a ``hook``
    destination.

    ``rules_paths`` (U3b, S-72): a path-scoped rule's globs named by the
    sheet line itself, for ``claude-md:rules:<topic>`` only; they win over
    the proposal's and are checked exactly as its globs are.

    ``by`` (FW-64, defaulted ``None``): names the actor that CHOSE THE
    DESTINATION, when the CALLER already knows and the ``dest``-is-not-
    None heuristic below would guess wrong — the review UI's own subprocess
    call is the one live case (it always sends an explicit ``--dest``, even
    on an unmodified approve-as-proposed, so the heuristic alone cannot
    distinguish "the analyst's proposal, displayed and accepted" from "the
    human cycled to a different one"). Terminal/bare-CLI callers leave this
    ``None`` and get the unchanged heuristic (an explicit ``--dest`` typed
    at a terminal IS the human's own choice).

    ``stamp_by`` (S-102, M5.2): the actor to name in the commit's
    ``By:`` trailer -- who RAN the verb, which is not what *by* means
    (*by* is who chose the destination, so the review UI sends the
    analyst there while a person clicks approve). Only the CLI sets it,
    and only from an agent shell. Left ``None`` the body is unchanged."""
    home = Path(home)
    _by_trailer(stamp_by)  # a bad value refuses before any lock
    if by is not None and by not in ROUTING_BY_VALUES:
        raise VerbError(
            f"by must be one of {sorted(ROUTING_BY_VALUES)}, got {by!r}"
        )
    follow_up_texts = _route_follow_up_texts(follow_up)
    # pending OR resolved (FW-51: no longer lies "not found" for a
    # resolved record whose status makes `route` illegal).
    path = find_record_path(home, record_id)

    # (a) scan the record file BEFORE trusting its contents — same order
    # as every other resolution verb: raw-bytes scan, THEN parse.
    _scan_or_refuse([path], note, texts=follow_up_texts)
    try:
        _, record = require_status(home, record_id, LIVE_STATUSES, verb="route")
    except LedgerOpsError as exc:
        raise VerbError(str(exc)) from exc

    # Old-record supersede preflight stays pre-sentinel, HERE, matching
    # the module docstring's pinned "(a) scan, THEN (b) sentinel" order
    # (verbs.py 3812-3821 at 7d95705, the cut point) — `_execute_route`
    # takes the three results as parameters rather than re-deriving them
    # post-hold (see its own docstring for why that split is load-bearing,
    # not cosmetic).
    old_id, old_record, old_path = _supersede_completion_preflight(
        home, record_id, record
    )

    # Collapse preflight is disk-shape-specific (reads the proposal +
    # every member's pending file) and stays HERE — `route_direct` has no
    # cluster to read and never sets `collapse` (`_execute_route`'s
    # `collapse=None` path is what it always takes).
    collapse_ctx: _CollapseCtx | None = None
    if collapse is not None:
        merge_path, losers = _load_cluster(
            home, path.parent.parent, record_id, collapse
        )
        # every loser file is rewritten by this verb (P2-7)
        _scan_or_refuse([path.parent / f"{rid}.md" for rid in losers], None)
        collapse_ctx = _CollapseCtx(
            cluster_id=collapse, pending_path=path, merge_path=merge_path, losers=losers
        )

    # (b) sentinel self-hold + heartbeat.
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        bucket_dir = path.parent.parent
        resolved_dest = _inherit_rules_paths(
            home, record, _resolve_destination(bucket_dir, record_id, dest, rules_paths),
            bucket_dir,
        )
        destination = resolved_dest.destination
        _project_skill(home, record.scope, destination)
        ref_name = resolved_dest.ref_name

        # (c) PRE-FLIGHT: registry gates (H-3 / doc 13 Q2) + host-repo
        # dirty checks + the compile-record predicate for user scope
        # (§4.5a). Every refusal lands HERE — before any commit; the
        # record stays pending. Hook routes additionally pre-flight the
        # proposal-carried script: stamp presence, record_sha freshness
        # (M3-2), and the M3-12 example replay against the exact bytes.
        hook_route: _HookRoute | None = None
        if hook_input is not None and destination != "hook":
            raise SheetLineError(
                f"route {record_id}: a hook compile input needs dest: hook, "
                f"not {destination!r}"
            )
        if os.name == "nt" and destination == "hook":
            from ._windows_integration import refuse_hook

            refuse_hook(record_id)
        if destination == "hook":
            hook_route = (
                _prepare_sheet_hook(home, bucket_dir, record, hook_input, by=by)
                if hook_input is not None
                else _prepare_hook_route(home, bucket_dir, record)
            )
            spec = hook_route.spec
        else:
            # A2 §4.4A: the proposal's variant/rules_topic/rules_paths
            # (or the bare --dest qualifier's decode) thread through here
            # — never `None`-dropped between _resolve_destination and
            # _resolve_target.
            spec = _resolve_target(
                home,
                bucket_dir,
                record.scope,
                destination,
                ref_name,
                user_claude_md=user_claude_md,
                variant=resolved_dest.variant,
                rules_topic=resolved_dest.rules_topic,
                rules_paths=resolved_dest.rules_paths,
                # inherited globs may have gone dead since they were
                # routed; the lesson is meant to fire if the files return
                allow_empty_glob=allow_empty_glob or resolved_dest.rules_paths_from is not None,
            )
            spec = replace(spec, rules_paths_from=resolved_dest.rules_paths_from)
            _abort_if_unscopes_rules_file(spec, record_id, allow_unpathed=allow_unpathed)
            _abort_if_loaded_text_cut(record, destination)

        # §2.3, corrected by FW-64: `routing.by` names the actor that CHOSE
        # THE DESTINATION. The premise this comment used to state — "the
        # review UI's approve-as-proposed argv omits --dest entirely" —
        # was FALSE: driven end to end, the review UI's action bar always
        # carries an explicit `dest` hidden field (`destination_default`,
        # scope-corrected), so the old dest-is-not-None heuristic alone
        # read "human" on EVERY UI approval, including an unmodified
        # accept of the analyst's own proposal. The heuristic below is
        # still correct for a caller that genuinely has no better
        # knowledge (a bare terminal `route <id>` vs. `route <id> --dest
        # X` — an explicit --dest typed at a shell IS the human's own
        # choice); what changed is that a caller who DOES know better (the
        # review UI's own subprocess call, via `--by`) may now say so
        # explicitly instead of being guessed at.
        resolved_by = by if by is not None else ("human" if dest is not None else "analyst")

        return _execute_route(
            home,
            record,
            spec,
            by=resolved_by,
            hook_route=hook_route,
            note=note,
            no_push=no_push,
            on_first_write="resolve",
            bucket_dir=bucket_dir,
            sentinel_owned=hold.owned,
            old_id=old_id,
            old_record=old_record,
            old_path=old_path,
            verb_label="route",
            user_claude_md=user_claude_md,
            follow_up=follow_up,
            collapse=collapse_ctx,
            capture_diff=False,
            execution=execution,
            stamp_by=stamp_by,
        )
    finally:
        hold.release()  # (g) release iff owned


def route_direct(
    home: Path | str,
    record: Record,
    *,
    dest: str,
    by: str = "human",
    note: str | None = None,
    no_push: bool = False,
    user_claude_md: Path | str | None = None,
    project_path: Path | None = None,
    hook_input: dict | None = None,
    follow_up: dict | None = None,
    allow_empty_glob: bool = False,
    rules_paths: list[str] | None = None,
    allow_unpathed: bool = False,
    one_motion_gate: bool = True,
    subject: str | None = None,
    execution: execution_evidence.ExecutionRef | None = None,
    stamp_by: str | None = None,
    sheet_hook: bool = False,
) -> VerbResult:
    """``teach --route``'s writer (02 §2 lifecycle note): the composed,
    not-yet-on-disk record is written DIRECTLY into its bucket's
    ``resolved/`` as ``status: routed`` — never transiting ``pending/``.

    Same pinned sequence as :func:`route` (:func:`_execute_route`; scan,
    sentinel self-hold + heartbeat, dirty-target abort, compile, targeted
    stage, pinned commit ``self-learn: route lrn-… → <target>``, per-verb
    push, release-iff-owned), same ``--supersedes`` completion in the SAME
    commit. The destination is required — the caller (structured
    ``--dest``, or the one-shot analyst) supplies it; there is no
    proposal sibling to read. ``VerbResult.diff`` carries the staged
    pre-commit diff (``git diff --cached`` of the touched paths) for T8
    to print — invocation is the approval, so the diff is informational,
    never a prompt.

    ``follow_up`` (M-R: previously absent — census §2 — `teach --route`
    had no way to open one) and ``allow_empty_glob`` (M-R: threaded into
    :func:`_resolve_target` for structural parity with `route`; a no-op
    in practice today — the analyst proposal never carries
    ``rules_paths``, P-A5, so the zero-match refusal this flag bypasses
    can only fire on `route`'s proposal-sourced path) follow the SAME
    validation/persistence shape `route` already gives them.

    ``by`` (§2.3, defaulted "human" — not required, so ``teach.py``'s
    existing call keeps working unmodified): names the actor that CHOSE
    THE DESTINATION. FW-64 completed the follow-up §6/§7 flagged: the
    bare-analyst ``teach --route`` path (destination from
    ``analyst.analyze()``) now threads ``by="analyst"`` explicitly at its
    call site (``teach.py``) — this default only still covers
    ``teach --route --dest X``, where an explicit --dest typed at the
    terminal genuinely is the human's own choice.

    E1 (D-AUTHOR §2.2): :func:`replace_lesson` is this function's second
    caller -- "the same function ``teach --route`` uses" -- and passes the
    three keyword-only parameters no other caller sets.
    ``one_motion_gate=False`` skips the S-10 one-motion gate only: replace
    refuses a hook itself and admits ``new-skill:<name>`` only into a skill
    self-learn already made, so that gate, which guards a person's
    one-motion capture from scaffolding a skill or writing a hook script
    unreviewed, would only stop the merge of lessons already living in
    such a skill. ``teach`` and the CLI never pass it, so for them the
    committed config.yaml opt-in stays the only door. ``subject`` replaces
    the route commit subject (``self-learn: replace lrn-old → lrn-new
    (<dest>)``) and ``execution`` threads the steward's execution ref to
    :func:`_execute_route`; every other gate runs, in the same order."""
    home = Path(home)
    if by not in ROUTING_BY_VALUES:
        raise VerbError(
            f"by must be one of {sorted(ROUTING_BY_VALUES)}, got {by!r}"
        )
    follow_up_texts = _route_follow_up_texts(follow_up)
    # BLOCKER 11 (audit 2026-07-16): this path writes a record straight
    # into resolved/ — gate the home BEFORE anything lands on disk.
    try:
        require_writable_home(home)
    except LedgerOpsError as exc:
        raise VerbError(str(exc)) from exc
    destination, ref_name = _parse_dest(dest)
    if one_motion_gate and not one_motion_allowed(home, destination):
        # The DEFAULT posture (S-10 amendment 2026-07-16): refuse with the
        # pinned message; a committed config.yaml opt-in is the only door.
        hint = (
            "the hook flow is capture → analyst proposal (compile input + "
            "examples) → human approval of the exact script: teach WITHOUT "
            "--route, then `self-learn route <id> --dest hook`"
            if destination == "hook"
            else "capture first, then `self-learn route <id> --dest "
            "new-skill:<name>` — the name is a route-time human call"
        )
        raise VerbError(
            f"destination {destination!r} cannot be routed in one motion — "
            + hint
        )

    # (a) P2-7 rider: scan every byte this call publishes — the FULL record
    # text, frontmatter included, exactly like the on-disk verbs' whole-file
    # scan (audit 2026-07-15: body-only scanning let frontmatter metadata
    # — env values, evidence session ids — reach a pushed commit unscanned).
    findings = secret_scan(record.to_text())
    if findings:
        raise SecretRefusal(
            "secret scan hit — refusing this route (P2-7; no bypass):\n"
            + format_refusal(findings),
            findings,
        )
    _scan_or_refuse([], None, texts=follow_up_texts)
    if note:
        note_hits = secret_scan(note)
        if note_hits:
            raise SecretRefusal(
                "secret scan hit in --note — refusing this route (P2-7; "
                "no bypass):\n" + format_refusal(note_hits),
                note_hits,
            )

    # Old-record supersede preflight stays pre-sentinel, HERE, matching
    # the module docstring's pinned "(a) scan, THEN (b) sentinel" order
    # (verbs.py 4363-4372 at 7d95705, the cut point) — `_execute_route`
    # takes the three results as parameters rather than re-deriving them
    # post-hold (see its own docstring for why that split is load-bearing,
    # not cosmetic).
    old_id, old_record, old_path = _supersede_completion_preflight(
        home, record.id, record
    )

    # (b) sentinel self-hold + heartbeat.
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        bucket_dir = bucket_dir_for_scope(
            home, record.scope, project_path=project_path
        )
        resolved_path = bucket_dir / "resolved" / f"{record.id}.md"
        if resolved_path.exists() or (
            bucket_dir / "pending" / f"{record.id}.md"
        ).exists():
            raise VerbError(f"record {record.id} already exists in {bucket_dir}")

        # (c) PRE-FLIGHT — registry gates + host dirty checks, before any
        # write (the composed record is still only in memory). One-motion
        # hook (config-enabled) runs the FULL integrity chain here:
        # CLI-generated script, schema validation, whole-input secret
        # scan, and the M3-12 replay — every refusal lands before any
        # write.
        hook_route: _HookRoute | None = None
        _project_skill(home, record.scope, destination)
        if destination == "hook" and sheet_hook:
            # S-243 fix round: a replace line's hook block, classed as a
            # route line's is (`_prepare_sheet_hook`).
            hook_route = _prepare_sheet_hook(home, bucket_dir, record, hook_input, by=by)
            spec = hook_route.spec
        elif destination == "hook":
            hook_route = _prepare_one_motion_hook(
                home, record, bucket_dir, hook_input
            )
            spec = hook_route.spec
        else:
            if rules_paths is not None:
                problem = sheet_rules_paths_problem(dest, rules_paths)
                if problem is not None:
                    raise SheetLineError(f"route {record.id}: {problem}")
            direct_dest = _inherit_rules_paths(
                home, record,
                _Destination(
                    destination, ref_name,
                    rules_paths=list(rules_paths) if rules_paths is not None else None,
                ),
                bucket_dir,
            )
            spec = _resolve_target(
                home,
                bucket_dir,
                record.scope,
                destination,
                ref_name,
                user_claude_md=user_claude_md,
                project_path=project_path,
                rules_paths=direct_dest.rules_paths,
                allow_empty_glob=allow_empty_glob or direct_dest.rules_paths_from is not None,
            )
            spec = replace(spec, rules_paths_from=direct_dest.rules_paths_from)
            _abort_if_unscopes_rules_file(spec, record.id, allow_unpathed=allow_unpathed)
            _abort_if_loaded_text_cut(record, destination)

        # dict[str, object]: mixes str/dict/list values below (hook is a
        # dict, rules_paths is a list) — a narrower inferred type makes
        # every one of those a pyright error.
        #
        # §2.3: `by` is the caller's `by` keyword (defaulted "human", never
        # a literal here) — `teach --route --dest X` is the human's flag;
        # the bare-analyst `teach --route` path threads its own value in
        # (§6/§7: that call site is teach.py, outside this unit's files).
        routing: dict[str, object] = {
            "routed_at": _now_iso(), "destination": destination, "by": by
        }
        if destination == "reference" and ref_name is not None:
            routing["reference_file"] = ref_name  # BLOCKER 2: name the file
        if destination == "new-skill":
            routing["new_skill"] = ref_name
        if hook_route is not None:
            routing["hook"] = hook_route.meta
        if follow_up is not None:
            routing["follow_up"] = dict(follow_up)
        # A2 §4.4B (test obligation §13 item 16): read back off the
        # RESOLVED spec, not `ref_name` — the qualifier is decoded inside
        # _resolve_target, so `spec` is the one place that can never
        # diverge from what was actually written. A bare
        # `--dest claude-md:rules:<topic>` therefore persists its variant
        # even though route_direct never threads rules_paths (P-A5: globs
        # are proposal-only, and route_direct has no proposal to read).
        if spec.variant is not None:
            routing["variant"] = spec.variant
            if spec.rules_topic is not None:
                routing["rules_topic"] = spec.rules_topic
            if spec.rules_paths:
                routing["rules_paths"] = list(spec.rules_paths)
            if spec.rules_paths_from is not None:
                routing["rules_paths_from"] = spec.rules_paths_from
            if spec.glob_bypass:
                routing["allow_empty_glob"] = True
            if spec.glob_bypass_reason is not None:
                routing["glob_bypass_reason"] = spec.glob_bypass_reason
        record.set_routing(routing)
        record.set_status("routed")
        if note is not None:
            record.set_resolution_note(note)

        # nit-3 (gate r1): no `follow_up=` below, deliberately -- the
        # "direct" branch above already owns and sets its own routing
        # block (`record.set_routing(routing)`, `follow_up` included
        # when given), so the core's own `follow_up` parameter (which
        # `route` relies on to reach `resolve_record`) would be
        # redundant here, not omitted by oversight.
        return _execute_route(
            home,
            record,
            spec,
            by=by,
            hook_route=hook_route,
            note=note,
            no_push=no_push,
            on_first_write="direct",
            bucket_dir=bucket_dir,
            sentinel_owned=hold.owned,
            old_id=old_id,
            old_record=old_record,
            old_path=old_path,
            verb_label="route-direct",
            project_path=project_path,
            user_claude_md=user_claude_md,
            capture_diff=True,
            execution=execution,
            stamp_by=stamp_by,
            subject=subject,
        )
    finally:
        hold.release()  # (g) release iff owned


# ------------------------------------------------------------- E1 replace
#
# D-AUTHOR §2.2-2.11 (build plan E1 / SP-E): `replace` writes a NEW lesson
# that takes over from one or more named lessons. The first named lesson is
# superseded in the route's own commit (the swap `teach --supersedes --route`
# already makes, through the route core's direct path); each further one
# (`also`) by the existing `supersede`, each its own transaction, after the
# new line is placed (D-AUTHOR §2.3 M2: duplicate guidance for the seconds
# between commits, never missing guidance). The old lessons stay in the
# ledger, byte for byte, as replaced. Undo is a further `replace` with
# `text_from`.

#: The text keys of a `replace` line (D-AUTHOR §2.2): the new loaded text,
#: each one line, and the optional Context (kept, never loaded).
REPLACE_TEXT_KEYS = ("trigger", "instruction", "fact", "context")


@dataclass
class _ReplacePlan:
    """What :func:`_preflight_replace` resolved, for :func:`replace_lesson` (and
    `batch.dry_run`, which stops here). ``record`` is the composed new
    lesson, in memory only, or ``None`` when an earlier run already placed
    it (``primary_done``; ``new_id`` is then that lesson's id). ``dest`` is
    the destination the new lesson routes to, or ``None`` when it lands
    pending (D-AUTHOR §2.2: the first lesson is pending or deferred and no
    ``dest`` is named). ``also_todo`` are the ``also`` lessons not yet
    superseded by ``new_id``."""

    first_id: str
    first: Record
    new_id: str
    record: Record | None
    dest: str | None
    destination: str | None
    ref_name: str | None
    project_path: Path | None
    follow_up: dict | None
    primary_done: bool
    also_todo: list[str]
    warnings: list[str] = field(default_factory=list)
    #: S-243: the line's hook compile input when ``dest`` is ``hook``.
    hook_input: dict | None = None
    #: Where the pre-flight resolved ``dest``, and the hook it prepared: what
    #: a preview gives the new lesson as its routing (W-316).
    spec: TargetSpec | None = None
    hook_route: "_HookRoute | None" = None


def _replace_text_sections(
    home: Path,
    *,
    trigger: str | None,
    instruction: str | None,
    fact: str | None,
    context: str | None,
    text_from: str | None,
    type: str | None,
    verb: str = "replace",
) -> tuple[str, dict[str, str], Record | None]:
    """The new lesson's type and its sections (heading -> stripped text) as
    the line names them, or -- with ``text_from`` -- as the named lesson
    holds them, plus that lesson (the runner copies its body byte for byte,
    D-AUTHOR §2.7). Refuses a line whose text keys are missing, mixed with
    ``text_from``, or of two types at once. Reads only."""
    given = {
        key: value for key, value in (
            ("trigger", trigger), ("instruction", instruction),
            ("fact", fact), ("context", context),
        ) if value is not None
    }
    for key, value in given.items():
        if not isinstance(value, str) or not value.strip():
            raise SheetLineUsageError(f"{verb}: {key} must be non-empty text")
    if text_from is not None:
        if given:
            raise SheetLineUsageError(
                "replace: text_from copies a lesson's text exactly; it cannot be "
                f"mixed with {sorted(given)}"
            )
        if not isinstance(text_from, str) or not RECORD_ID_RE.match(text_from):
            raise SheetLineUsageError(f"replace: text_from must be a lesson id, got {text_from!r}")
        source = read_record_or_refuse(find_record_path(home, text_from))
        if type is not None and type != source.type:
            raise SheetLineError(
                f"replace: text_from {text_from} is a {source.type} lesson, not {type}"
            )
        return source.type, _body_sections(source), source
    behavior = "trigger" in given or "instruction" in given
    if behavior and "fact" in given:
        raise SheetLineUsageError(
            f"{verb}: a lesson is behavior (trigger + instruction) or knowledge "
            "(fact), never both"
        )
    if behavior:
        if "trigger" not in given or "instruction" not in given:
            raise SheetLineUsageError(f"{verb}: a behavior lesson needs both trigger and instruction")
        new_type = "behavior"
        sections = {"Trigger": given["trigger"].strip(), "Instruction": given["instruction"].strip()}
    elif "fact" in given:
        new_type = "knowledge"
        sections = {"Fact": given["fact"].strip()}
    else:
        raise SheetLineUsageError(
            f"{verb} needs the new text (trigger + instruction, or fact)"
            + (" or text_from" if verb == "replace" else "")
        )
    if type is not None and type != new_type:
        raise SheetLineError(f"{verb}: the text given is a {new_type} lesson, not {type}")
    if "context" in given:
        sections["Context"] = given["context"].strip()
    return new_type, sections, None


def _replaced_by_this_text(
    home: Path, first: Record, sections: dict[str, str], source: Record | None
) -> Record | None:
    """The idempotence read (D-AUTHOR §2.2, S-54 "total, by a state read"):
    the lesson that already replaced *first* with this line's text, or
    ``None``. It qualifies when *first* reads ``superseded_by`` it, it reads
    ``supersedes`` *first*, and its text equals the line's (sections
    compared stripped; with ``text_from``, the whole body byte for byte).
    Reads only; never raises for a missing or unreadable successor."""
    successor_id = first.superseded_by
    if first.status != "superseded" or not isinstance(successor_id, str):
        return None
    if not RECORD_ID_RE.match(successor_id):
        return None
    try:
        successor = read_record_or_refuse(find_record_path(home, successor_id))
    except (LedgerOpsError, VerbError):
        return None
    if successor.supersedes != first.id:
        return None
    if source is not None:
        return successor if successor.body == source.body else None
    return successor if _body_sections(successor) == sections else None


def replace_applied_as(home: Path | str, record_id: str, fields: dict) -> Record | None:
    """``batch.classify``'s state read for a ``replace`` line: the lesson
    that already replaced *record_id* with the line's text, or ``None``.
    Never raises for a line whose text is malformed (that is the verb's
    refusal, at dispatch)."""
    home = Path(home)
    try:
        first = read_record_or_refuse(find_record_path(home, record_id))
        _type, sections, source = _replace_text_sections(
            home, trigger=fields.get("trigger"), instruction=fields.get("instruction"),
            fact=fields.get("fact"), context=fields.get("context"),
            text_from=fields.get("text_from"), type=fields.get("type"),
        )
    except (LedgerOpsError, VerbError):
        return None
    return _replaced_by_this_text(home, first, sections, source)


def _refuse_hook_lesson(record: Record) -> None:
    if (record.routing or {}).get("destination") == "hook" and record.status == "routed":
        raise SheetLineError(
            f"replace: {record.id} is routed to a hook -- a hook lesson is corrected "
            "through its hook route, not its text"
        )


def _human_case_on(home: Path, record_id: str) -> str | None:
    """S-76 / D-AUTHOR §2.10: an open (not superseded) case a person
    recorded that names *record_id*, or ``None``. A ``replace`` of such a
    lesson keeps its placement; moving it is asked of the user."""
    try:
        rows = cases.list_cases(home, record_id=record_id)
    except (cases.CaseError, OSError, ValueError):
        return None
    for row in rows:
        if row.get("actor") == "human" and not row.get("superseded_by"):
            return str(row.get("case"))
    return None


def _inherited_dest(routing: dict) -> str:
    """The ``dest`` a ``replace`` inherits from a placed lesson's stored
    routing. As :func:`_routing_dest_label`, except that a lesson on its
    bucket's default reference shelf (``reference_file: None``) gives a bare
    ``reference``, so the new lesson stores ``reference_file: None`` as a
    route there does (E1 fold 1, gate N1)."""
    if routing.get("destination") == "reference" and not routing.get("reference_file"):
        return "reference"
    return _routing_dest_label(routing)


def _placement_key(dest: str | None) -> tuple[str, str | None] | None:
    """A ``dest`` as ``(destination, qualifier)``, the default reference
    shelf spelled out, so ``reference`` and ``reference:LEARNINGS.md``
    compare equal. ``None`` for no dest."""
    if dest is None:
        return None
    destination, ref_name = _parse_dest(dest)
    if destination == "reference" and ref_name is None:
        ref_name = DEFAULT_REFERENCE_BASENAME
    return destination, ref_name


def _refuse_moving_a_person_s_lesson(
    home: Path,
    lessons: "list[tuple[Record, Path]]",
    *,
    dest: str | None,
    bucket_dir: Path,
    actor: str,
) -> None:
    """S-76 / D-AUTHOR §2.10, on every lesson the replace moves (E1 fold 1,
    gate R2: the first lesson AND each ``also`` lesson). When an agent runs
    the replace, a placed lesson covered by an open case a person recorded
    keeps its placement: the new lesson must land where that lesson is now
    (the same destination, in the same bucket), or the replace is refused
    as :class:`NeedsPerson` before anything is written. A person's own
    replace (``actor == "human"``) is never refused here, and neither is one
    typed into an agent's shell (``actor == "agent"``, S-109):
    that shell acts in the person's session (cures CU-5), and before a
    command-line ``batch`` named its runner it ran here as ``human``; naming
    who ran it changes the record, not what it may do."""
    if actor in ("human", "agent"):
        return
    for lesson, path in lessons:
        if lesson.status != "routed":
            continue
        human_case = _human_case_on(home, lesson.id)
        if human_case is None:
            continue
        inherited = _inherited_dest(lesson.routing or {})
        if _placement_key(dest) != _placement_key(inherited) or bucket_dir != path.parent.parent:
            raise NeedsPerson(
                f"replace: {lesson.id} is covered by {human_case}, a case a person "
                f"recorded; its replacement keeps its placement ({inherited}, "
                f"{path.parent.parent.name}) -- moving it is the user's call (S-76)"
            )


def _replace_bucket(
    home: Path, first_path: Path, to: str | None
) -> tuple[str, Path, Path | None]:
    """``(scope, bucket, project_path)`` for the new lesson: ``to`` in the
    rehome/rescope grammar, or by default the first lesson's own bucket."""
    if to is not None:
        return _resolve_move_target(home, to)
    bucket = first_path.parent.parent
    literal = _bucket_scope_literal(home, bucket)
    if literal == "project":
        project_path = bucket_project_path(bucket)
        if project_path is None:
            raise NeedsPerson(
                f"replace: the project bucket {bucket.name} has no readable meta.yaml "
                "-- name `to:` or repair the bucket"
            )
        return "project", bucket, project_path
    return literal, bucket, None


def _merged_follow_up(records: list[Record]) -> dict | None:
    """The one open follow-up the merged lessons carry, or ``None``
    (D-AUTHOR §2.11). Two different open ones refuse by name: close one
    first."""
    open_ups: list[tuple[str, dict]] = []
    for rec in records:
        fu = rec.follow_up if rec.status == "routed" else None
        if fu and all(dict(fu) != dict(other) for _rid, other in open_ups):
            open_ups.append((rec.id, dict(fu)))
    if len(open_ups) > 1:
        named = ", ".join(rid for rid, _fu in open_ups)
        raise SheetLineError(
            f"replace: the merged lessons carry different open follow-ups ({named}); "
            "close all but one first (`followup-done`)"
        )
    return open_ups[0][1] if open_ups else None


def _create_from_line(verb: str, **fields) -> Record:
    """`Record.create` for a lesson a sheet line words (S-144): a lesson the
    record schema refuses -- a fact rewritten as a behavior lesson with no
    `kind`, an empty section -- is the LINE's mistake, so it is refused as
    one (`bad-line`: the writer's to fix in its repair turn) instead of
    escaping as a bare `records.ValidationError`. Live 2026-11-07: that
    escape ended the steward job three times over one `replace` line and
    parked the whole packet of five lessons at the attempt cap."""
    try:
        return Record.create(**fields)
    except records_mod.ValidationError as exc:
        hint = (
            " (a behavior lesson needs `kind:` on the line when the lesson it "
            "rewrites is a fact)"
            if fields.get("type") == "behavior" and fields.get("kind") is None
            else ""
        )
        raise SheetLineError(f"{verb}: the new lesson is not valid -- {exc}{hint}") from exc


def _compose_replacement(
    first: Record,
    also: list[Record],
    *,
    scope: str,
    new_type: str,
    kind: str | None,
    sections: dict[str, str],
    source: Record | None,
    record_id: str,
) -> Record:
    """The new lesson, in memory (D-AUTHOR §2.11): ``source: rewrite``,
    ``supersedes`` the first lesson, its text, and what carries over --
    every merged lesson's evidence (a union, append-only), the first
    lesson's grounding fields, and the merged sightings (the collapse
    precedent). Never written here."""
    evidence: list[dict] = []
    for rec in (first, *also):
        for entry in rec.evidence:
            plain = dict(entry)
            if plain not in evidence:
                evidence.append(plain)
    if new_type == "behavior":
        if kind is None and first.type == "behavior":
            kind = first.kind
        record = _create_from_line(
            "replace",
            type="behavior", scope=scope, source="rewrite", kind=kind,
            trigger=sections.get("Trigger"), instruction=sections.get("Instruction"),
            context=sections.get("Context"), evidence=evidence, record_id=record_id,
        )
    else:
        if kind is not None:
            raise SheetLineError("replace: kind applies to behavior lessons only")
        record = _create_from_line(
            "replace",
            type="knowledge", scope=scope, source="rewrite", fact=sections.get("Fact"),
            context=sections.get("Context"), evidence=evidence, record_id=record_id,
        )
    if source is not None:
        # D-AUTHOR §2.7: an undo copies the original's text byte for byte.
        record.set_body(source.body)
    record.set_supersedes(first.id)
    if first.verified is not None:
        record.set_verified(first.verified, first.verified_how)
    if first.incident_cost is not None:
        record.set_incident_cost(first.incident_cost)
    if first.generality is not None:
        record.set_generality(first.generality)
    if first.env is not None:
        record.set_env(dict(first.env))
    if first.premises is not None:
        # S-104: premises (with their baselines) belong to the
        # lesson, not to one wording of it. A ledger probe on the new id
        # itself cannot occur: the id is fresh.
        record.set_premises(first.premises)
    record.set_sightings(sum(rec.sightings for rec in (first, *also)))
    return record


def _preflight_replace(
    home: Path,
    record_id: str,
    *,
    also: list[str] | None,
    trigger: str | None,
    instruction: str | None,
    fact: str | None,
    context: str | None,
    text_from: str | None,
    type: str | None,
    kind: str | None,
    to: str | None,
    dest: str | None,
    rules_paths: list[str] | None,
    because: str,
    note: str | None,
    by: str | None,
    user_claude_md: Path | str | None = None,
    actor: str = "human",
    hook_input: dict | None = None,
) -> _ReplacePlan:
    """Every check `replace` makes before any lock, in the order the verb
    runs them -- shared with ``batch.dry_run`` (S-71 §6), so the preview
    refuses what the run would. Writes nothing.

    1. The line itself: ``because``, ``by``, ``also``, the text keys
       (:func:`_replace_text_sections`), a ``dest`` that names a hook with
       no ``hook`` compile input (S-243: with one, the new lesson goes
       to a hook in this same motion; its whole one-motion hook pre-flight,
       script generation and example replay included, runs at step 5).
    2. The line's own text is secret-scanned FIRST (D-AUTHOR §2.6): a hit
       is the line's (``SecretRefusal(where="item")``, kind ``bad-line``).
    3. Every record this call rewrites -- the first lesson and each
       ``also`` lesson -- passes the two S-81 gates before anything is
       written: ``_scan_or_refuse`` (its file's secret scan) and
       ``require_status`` (pending, deferred or routed). While the steward
       acts, a lesson the overseer holds is refused here, as the main id
       or as an ``also`` id alike.
    4. A hook lesson is refused by name; a lesson already superseded by a
       different lesson is refused by status; one already superseded by this
       very text is the idempotence read, and its successor is reused.
    5. The composed record, its whole-record scan (kind ``secret-record``),
       and the destination's own pre-flight: the target, the rules globs,
       the loaded-text check, the S-76 placement rule, and each old
       placement's retirement pre-flight.

    *actor* is the runner's own validated actor (``batch.run``'s, never a
    sheet line's ``by``, which the line writes): the S-76 placement rule
    binds the steward and the overseer, not the person whose case it is."""
    if not isinstance(because, str) or not because.strip():
        raise SheetLineUsageError("replace needs `because` (it rides the commit body)")
    if by is not None and by not in ROUTING_BY_VALUES:
        raise VerbUsageError(f"by must be one of {sorted(ROUTING_BY_VALUES)}, got {by!r}")
    also_ids = list(also or [])
    if not all(isinstance(rid, str) and RECORD_ID_RE.match(rid) for rid in also_ids):
        raise SheetLineUsageError(f"replace: also must be a list of lesson ids, got {also!r}")
    if record_id in also_ids or len(set(also_ids)) != len(also_ids):
        raise SheetLineUsageError(
            "replace: each lesson is named once -- the first as the line's id, the rest in also"
        )
    if dest is not None:
        if not isinstance(dest, str) or not dest:
            raise SheetLineUsageError(f"replace: dest must be a destination, got {dest!r}")
        if _parse_dest(dest)[0] == "hook" and hook_input is None:
            raise SheetLineError(
                "replace: a hook is written from a hook route's compile input, never "
                "from lesson text -- a sheet line with dest: hook carries it as its `hook` "
                "block (rationale, hook, examples, as on a route line), and the new lesson "
                "goes to the hook in the same motion"
            )
    if hook_input is not None and (dest is None or _parse_dest(dest)[0] != "hook"):
        raise SheetLineUsageError("replace: `hook` (a compile input) needs dest: hook")
    if rules_paths is not None:
        problem = sheet_rules_paths_problem(dest, rules_paths)
        if problem is not None:
            raise SheetLineError(f"replace {record_id}: {problem}")
    new_type, sections, source = _replace_text_sections(
        home, trigger=trigger, instruction=instruction, fact=fact, context=context,
        text_from=text_from, type=type,
    )
    # (2) The line's own text, first: a hit is the line's mistake.
    _scan_or_refuse([], note, texts=(
        *((key, value) for key, value in (
            ("trigger", trigger), ("instruction", instruction),
            ("fact", fact), ("context", context),
        )), ("because", because),
    ))

    # (3) The S-81 gates, on every record this call rewrites, before any write.
    first_path = find_record_path(home, record_id)
    also_paths = [find_record_path(home, rid) for rid in also_ids]
    _scan_or_refuse([first_path, *also_paths], None)
    first = read_record_or_refuse(first_path)
    warnings: list[str] = []

    # (4) The first lesson: the idempotence read, else the status gate.
    done = _replaced_by_this_text(home, first, sections, source)
    if done is None:
        if first.status == "superseded" and first.superseded_by:
            raise VerbError(
                f"replace: {record_id} was already superseded by {first.superseded_by} "
                "-- replace that lesson instead"
            ) from StatusRefusal(
                f"record {record_id} is 'superseded'", record_id=record_id,
                current_status="superseded", allowed=RESOLVABLE_STATUSES,
            )
        try:
            _, first = require_status(home, record_id, RESOLVABLE_STATUSES, verb="replace")
        except LedgerOpsError as exc:
            raise VerbError(str(exc)) from exc
        _refuse_hook_lesson(first)
    new_id = done.id if done is not None else records_mod.generate_id()

    also_records: list[Record] = []
    also_moved: list[tuple[Record, Path]] = []
    also_todo: list[str] = []
    for rid, path in zip(also_ids, also_paths):
        rec = read_record_or_refuse(path)
        if rec.status == "superseded" and rec.superseded_by == new_id:
            continue  # an earlier run of this line already replaced it
        try:
            _, rec = require_status(home, rid, RESOLVABLE_STATUSES, verb="replace")
        except LedgerOpsError as exc:
            raise VerbError(str(exc)) from exc
        _refuse_hook_lesson(rec)
        also_records.append(rec)
        also_moved.append((rec, path))
        also_todo.append(rid)
        # Each later `supersede` retires its old placement; its host-side
        # pre-flight runs now, so a refusal lands before the first commit.
        _retirement_preflight(
            home, rec, path.parent.parent, warnings, user_claude_md=user_claude_md
        )

    if done is not None:
        # A retry: the new lesson is placed already; each `also` lesson still
        # to retire keeps a person's placement, as on the first run.
        done_path = find_record_path(home, done.id)
        _refuse_moving_a_person_s_lesson(
            home, also_moved,
            dest=_inherited_dest(done.routing or {}) if done.status == "routed" else None,
            bucket_dir=done_path.parent.parent, actor=actor,
        )
        return _ReplacePlan(
            first_id=record_id, first=first, new_id=new_id, record=None, dest=None,
            destination=None, ref_name=None, project_path=None, follow_up=None,
            primary_done=True, also_todo=also_todo, warnings=warnings,
        )

    # (5) The new lesson and where it goes.
    scope, bucket_dir, project_path = _replace_bucket(home, first_path, to)
    record = _compose_replacement(
        first, also_records, scope=scope, new_type=new_type, kind=kind,
        sections=sections, source=source, record_id=new_id,
    )
    follow_up = _merged_follow_up([first, *also_records])
    if dest is None and first.status == "routed":
        dest = _inherited_dest(first.routing or {})
    placed = [rec.id for rec in (first, *also_records) if rec.status == "routed"]
    if dest is None and placed:
        raise SheetLineError(
            f"replace: the new lesson would land pending while {', '.join(placed)} is "
            "placed -- name a dest, so its line is never left unloaded"
        )
    _refuse_moving_a_person_s_lesson(
        home, [(first, first_path), *also_moved],
        dest=dest, bucket_dir=bucket_dir, actor=actor,
    )
    findings = secret_scan(record.to_text())
    if findings:
        raise SecretRefusal(
            "secret scan hit in the composed lesson -- refusing this replace "
            "(P2-7; no bypass):\n" + format_refusal(findings),
            findings,
        )
    destination: str | None = None
    ref_name: str | None = None
    spec: TargetSpec | None = None
    hook_route: _HookRoute | None = None
    if dest is not None and _parse_dest(dest)[0] == "hook":
        # S-243: a lesson (a fact, say) that becomes a hook-delivered
        # warning in one motion. The composed lesson must be a behavior
        # lesson with a Trigger (`ledger_ops._generate_hook_script` refuses
        # any other, by name); the hook pre-flight `route_direct` will run
        # -- the CLI-generated script, the schema, the secret scan over the
        # compile input, the replay of every example -- runs here first,
        # writing nothing, so a preview refuses what the run would.
        destination, ref_name = "hook", None
        # Fix round (blind review MAJOR-1): through the route line's own
        # wrapper, so a mistake in the line's hook block (a failed replay,
        # an invalid block, a lesson with no Trigger) is the line's
        # `bad-line`, sent back to the deciding agent, exactly as on a route
        # line -- never `unclassified` or a question for a person.
        hook_route = _prepare_sheet_hook(home, bucket_dir, record, hook_input, by=by)
        spec = hook_route.spec
        _retirement_preflight(
            home, first, first_path.parent.parent, warnings,
            user_claude_md=user_claude_md, after_route=(spec, record),
        )
    elif dest is not None:
        destination, ref_name = _parse_dest(dest)
        _abort_if_loaded_text_cut(record, destination)
        resolved = _inherit_rules_paths(
            home, record,
            _Destination(destination, ref_name,
                         rules_paths=list(rules_paths) if rules_paths is not None else None),
            bucket_dir,
        )
        spec = _resolve_target(
            home, bucket_dir, record.scope, destination, ref_name,
            user_claude_md=user_claude_md, project_path=project_path,
            rules_paths=resolved.rules_paths,
            allow_empty_glob=resolved.rules_paths_from is not None,
        )
        spec = replace(spec, rules_paths_from=resolved.rules_paths_from)
        if destination == "new-skill" and not (
            spec.target is not None and spec.target.is_file()
            and BEGIN_MARKER in spec.target.read_text(encoding="utf-8")
        ):
            raise DestinationUnavailable(
                f"replace: new-skill:{spec.new_skill} does not exist as a skill self-learn "
                "made -- replace never scaffolds one; create it first"
            )
        _abort_if_unscopes_rules_file(spec, new_id, allow_unpathed=False)
        # The first lesson's retirement pre-flight, with this replace's own
        # write landing first (`after_route`), as `_execute_route` runs it at
        # its predecessor pre-flight. The composed record goes in unrouted:
        # the shelf's prediction reads its routing only for the day heading,
        # which no refusal depends on (E1 fold 1, gate R3).
        _retirement_preflight(
            home, first, first_path.parent.parent, warnings,
            user_claude_md=user_claude_md, after_route=(spec, record),
        )
    else:
        _abort_if_loaded_text_cut(record, "claude-md")
    return _ReplacePlan(
        first_id=record_id, first=first, new_id=new_id, record=record, dest=dest,
        destination=destination, ref_name=ref_name, project_path=project_path,
        follow_up=follow_up, primary_done=False, also_todo=also_todo, warnings=warnings,
        hook_input=hook_input, spec=spec, hook_route=hook_route,
    )


def replace_destination(home: Path | str, record_id: str, dest: str | None) -> tuple[str, str | None] | None:
    """The ``(destination, qualifier)`` a ``replace`` line's new lesson
    takes -- its ``dest``, or the first lesson's placement -- or ``None``
    when it lands pending or cannot be read. ``batch`` reads it for the
    actor's refusal of a reference shelf (S-77), as it does a route's."""
    if dest is not None:
        try:
            return _parse_dest(dest)
        except VerbError:
            return None
    try:
        first = read_record_or_refuse(find_record_path(Path(home), record_id))
    except (LedgerOpsError, VerbError):
        return None
    if first.status != "routed":
        return None
    try:
        return _parse_dest(_inherited_dest(first.routing or {}))
    except VerbError:
        return None


def replace_route_preview(
    home: Path | str, record_id: str, *, dest: str | None, to: str | None
) -> dict | None:
    """Where a ``replace`` line's new lesson would be written, in the three
    keys a route's preview carries for it (``RouteDryRunResult.to_json``:
    ``host``, ``mode``, ``target``), or ``None`` when it lands pending or
    the place cannot be resolved. Read-only: the target is resolved without
    the write-time gates (``check_dirty=False``), so a file those gates
    refuse is still named, as a refused route's preview names it. The
    steward's forced parking reads it (E3b: a replace into a file a plain
    host's git tracks is parked as a route into one is)."""
    home = Path(home)
    resolved = replace_destination(home, record_id, dest)
    if resolved is None:
        return None
    destination, ref_name = resolved
    try:
        scope, bucket_dir, project_path = _replace_bucket(
            home, find_record_path(home, record_id), to
        )
        spec = _resolve_target(
            home, bucket_dir, scope, destination, ref_name,
            project_path=project_path, check_dirty=False,
        )
    except (VerbError, LedgerOpsError, OSError, ValueError):
        return None
    if spec.target is None:
        return None
    return {"host": str(spec.host_path), "mode": spec.mode, "target": str(spec.target)}


def _replace_subject(first_id: str, new_id: str, where: str) -> str:
    """The commit subject (D-AUTHOR §6.2, as built): ``self-learn: replace
    lrn-old → lrn-new (<where>)``. The old id is followed by a space, so a
    re-drive finds the proof commit by ``self-learn: replace <id>``
    (`execution_evidence._subject_matches`); the ``also`` lessons each get
    their own ``supersede`` commit."""
    return f"self-learn: replace {first_id} → {new_id} ({where})"


def _replace_pending(
    home: Path,
    plan: _ReplacePlan,
    *,
    body: str,
    no_push: bool,
    execution: execution_evidence.ExecutionRef | None,
    stamp_by: str | None = None,
) -> VerbResult:
    """D-AUTHOR §2.2 step 4: the first lesson is a draft and no ``dest`` is
    named -- the new lesson is captured to ``pending/`` and the first one is
    superseded, in ONE ledger commit, under the ledger lock from the first
    write (the merge-collapse loser's shape, `02-schema.md` §2)."""
    assert plan.record is not None
    record = plan.record
    # E1 fold 1 (gate N3): `because` (+ `note`) is the new lesson's
    # resolution_note on this path too, as on the routed one.
    record.set_resolution_note(body)
    message = _replace_subject(plan.first_id, record.id, "pending")
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            # E3b (the E1 gate's D2): the first lesson's refusals, under the
            # lock, before the new record is created (see `_execute_route`).
            _supersede_precheck(home, plan.first_id, record.id, verb="replace")
            path = create_record(home, record, project_path=plan.project_path)
            touched = [path]
            meta = path.parent.parent / "meta.yaml"
            if meta.is_file():
                touched.append(meta)
            touched = touched + supersede_record(home, plan.first_id, record.id, verb="replace")
            staged, sha = _commit_ledger(
                home, touched, message, _body_with_by_trailer(body, stamp_by, execution)
            )
        push = _push_ledger(home, no_push)
        return VerbResult(
            action="replace", record_id=plan.first_id, commit_message=message,
            commit_sha=sha, staged=staged, push=push, sentinel_owned=hold.owned,
        )
    finally:
        hold.release()


def replace_lesson(
    home: Path | str,
    record_id: str,
    *,
    because: str,
    also: list[str] | None = None,
    trigger: str | None = None,
    instruction: str | None = None,
    fact: str | None = None,
    context: str | None = None,
    text_from: str | None = None,
    type: str | None = None,
    kind: str | None = None,
    to: str | None = None,
    dest: str | None = None,
    rules_paths: list[str] | None = None,
    note: str | None = None,
    by: str | None = None,
    no_push: bool = False,
    user_claude_md: Path | str | None = None,
    execution: execution_evidence.ExecutionRef | None = None,
    actor: str = "human",
    stamp_by: str | None = None,
    hook_input: dict | None = None,
) -> VerbResult:
    """``self-learn replace`` (D-AUTHOR §2.2, E1): write a new lesson that
    takes over from *record_id* (and every ``also`` lesson), in one motion.

    S-243: with ``dest: hook`` and *hook_input* (a route line's compile
    input), the new lesson -- a behavior lesson with a Trigger, typically a
    placed fact rewritten as the rule about one call -- is routed straight
    to a hook through the same one-motion hook path :func:`route_direct`
    takes, and the old lesson's line leaves its file in that same commit.
    The one-motion opt-in is not asked, as for every replace: a sheet's
    hook route is already the steward's and the overseer's only
    (``batch.HOOK_ROUTING_ACTORS``), and activation stays a separate leg.

    * With a destination -- ``dest``, or by default the place the first
      lesson has now -- the new lesson is written straight into
      ``resolved/`` as routed through the route core's direct path
      (:func:`route_direct`, every gate but the
      one-motion gate), and the first lesson is superseded in that same
      commit: the old line goes and the new one comes in one locked step.
    * Without one (the first lesson is pending or deferred), the new lesson
      is captured to ``pending/`` and the first is superseded, in one
      ledger commit (:func:`_replace_pending`).
    * Each ``also`` lesson is then superseded by the existing
      :func:`supersede`, one transaction each, which retires its line. A
      refusal there leaves the merged line and the not-yet-retired old line
      both loaded -- never neither -- and a re-run finishes the merge: the
      idempotence read finds the new lesson and reuses it.

    ``because`` rides the primary commit's body and the new lesson's
    ``resolution_note`` (with ``note``, when given, after it). ``by`` names
    who chose the placement (``routing.by``, default ``human``); *actor* is
    the runner's (``batch.run``'s), for the S-76 placement rule. The
    returned :class:`VerbResult` names the new lesson (``new_record_id``)
    and, for a managed destination, the line the compiler wrote
    (``compiled_line``) -- the case's after-text (D-AUTHOR §2.4)."""
    home = Path(home)
    _by_trailer(stamp_by)  # S-102: refuses before any lock
    plan = _preflight_replace(
        home, record_id, also=also, trigger=trigger, instruction=instruction,
        fact=fact, context=context, text_from=text_from, type=type, kind=kind,
        to=to, dest=dest, rules_paths=rules_paths, because=because, note=note,
        by=by, user_claude_md=user_claude_md, actor=actor, hook_input=hook_input,
    )
    if plan.primary_done and not plan.also_todo:
        raise VerbError(
            f"replace: {record_id} is already superseded by {plan.new_id} with this text, "
            "and every lesson in also with it -- nothing to do"
        )
    body = because.strip() + (f"\n\n{note.strip()}" if note and note.strip() else "")
    warnings = list(plan.warnings)
    result: VerbResult | None = None
    if not plan.primary_done:
        assert plan.record is not None
        if plan.dest is not None:
            result = route_direct(
                home, plan.record, dest=plan.dest, by=by or "human", note=body,
                no_push=no_push, user_claude_md=user_claude_md,
                project_path=plan.project_path, hook_input=plan.hook_input,
                sheet_hook=plan.hook_input is not None,
                follow_up=plan.follow_up, allow_empty_glob=False,
                rules_paths=rules_paths, allow_unpathed=False, one_motion_gate=False,
                subject=_replace_subject(record_id, plan.new_id, plan.dest),
                execution=execution, stamp_by=stamp_by,
            )
        else:
            result = _replace_pending(
                home, plan, body=body, no_push=no_push, execution=execution,
                stamp_by=stamp_by,
            )
        warnings += result.warnings
    for n, also_id in enumerate(plan.also_todo):
        # E3b (the E1 gate's R1 item 3): each leg carries the line's own
        # execution trailers, so each leg's commit is attributable to it.
        try:
            merged = supersede(
                home, also_id, plan.new_id,
                note=f"merged into {plan.new_id} by replace {record_id}",
                # S-109 (cures CU-2): supersede's `by` IS its
                # trailer, so the leg carries the runner the main commit does.
                by=stamp_by if stamp_by is not None else by,
                no_push=no_push, user_claude_md=user_claude_md, execution=execution,
            )
        except (VerbError, LedgerOpsError) as exc:
            # E3b fold (gate R3): the new lesson exists and is live; say so
            # where the refusal is reported (`batch._dispatch_replace`).
            setattr(exc, "replace_made", _half_merge_note(
                home, plan.new_id, plan.also_todo[n:]
            ))
            # A retry may have found the primary commit already in place.
            setattr(exc, "committed_before_refusal", result is not None)
            raise
        warnings += merged.warnings
        result = result or merged
    assert result is not None
    new_path = find_record_path(home, plan.new_id)
    made = Record.from_path(new_path)
    destination = (made.routing or {}).get("destination") if made.status == "routed" else None
    return replace_result(result, record_id=record_id, made=made, destination=destination,
                          warnings=warnings)


def _half_merge_note(home: Path, new_id: str, not_superseded: list[str]) -> str:
    """E3b fold (gate R3): what a refused ``also`` leg leaves, in words: the
    new lesson was made and where it is placed, and the lessons not yet
    superseded by it. A re-run of the line finishes the merge."""
    try:
        made = Record.from_path(find_record_path(home, new_id))
        where = (made.routing or {}).get("destination") if made.status == "routed" else None
    except (LedgerOpsError, RecordError, OSError):
        where = None
    return (
        f"made {new_id} ({'placed: ' + str(where) if where else 'pending'}) before this "
        f"refusal; not superseded by it: {', '.join(not_superseded)}"
    )


def replace_result(
    result: VerbResult,
    *,
    record_id: str,
    made: Record,
    destination: str | None,
    warnings: list[str],
) -> VerbResult:
    """The returned :class:`VerbResult`, carrying the new lesson's id and,
    for a managed destination, its compiled line."""
    from .compilers import entry_line

    line = entry_line(made) if destination in ("claude-md", "skill-md", "new-skill") else None
    return replace(
        result, action="replace", record_id=record_id, warnings=warnings,
        new_record_id=made.id, compiled_line=line,
    )


# ------------------------------------------------------- cures-f restate
#
# S-108 (the 2026-10-30 hand-maintenance cures, C4): the overseer may
# write a corrected lesson as a NEW PENDING lesson, which the steward then
# decides the way it decides a mined one. `restate` names a lesson that is
# closed -- rejected, or retired -- and leaves it exactly as it is: a
# rejection a person made stands, and nothing here reopens it. The new lesson
# is `source: rewrite`, carries the old lesson's evidence, and holds one note
# written by the actor (`by: overseer`) that names the lesson it restates and
# the reason. The old lesson gets one note back (`restated as lrn-new`), whose
# key is the state read `batch.classify` and the overseer's crash recovery use.
# A lesson that is still open (pending, deferred) or placed (routed) is
# corrected with `replace`, which takes over from it; `restate` refuses those
# by name. Only the overseer and a person's own sheet may write one
# (`batch.RESTATE_REFUSED_ACTORS`).

#: The text keys of a `restate` line: the same four as a `replace` line.
RESTATE_TEXT_KEYS = REPLACE_TEXT_KEYS


@dataclass
class _RestatePlan:
    """What :func:`_preflight_restate` resolved. ``record`` is the composed new
    lesson, in memory only, or ``None`` when the closed lesson already carries
    this restatement (``done``)."""

    anchor_id: str
    key: str
    record: Record | None
    project_path: Path | None
    done: bool
    note_by: str


def _restate_key(
    new_type: str, kind: str | None, sections: dict[str, str], to: str | None
) -> str:
    """The idempotence token of a `restate` line: a digest of the new lesson's
    type, kind, bucket and text, so the same line applied twice writes one
    lesson. Stored as the `key` of the closed lesson's note."""
    payload = json.dumps(
        [new_type, kind, to, sorted(sections.items())], ensure_ascii=False
    )
    return "restate-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def restate_key_of(home: Path | str, fields: dict) -> str | None:
    """The idempotence token for a `restate` line's own fields, or ``None``
    when its text is malformed (that is the verb's refusal, at dispatch)."""
    try:
        new_type, sections, _source = _replace_text_sections(
            Path(home), trigger=fields.get("trigger"),
            instruction=fields.get("instruction"), fact=fields.get("fact"),
            context=fields.get("context"), text_from=None, type=fields.get("type"),
            verb="restate",
        )
    except VerbError:
        return None
    return _restate_key(new_type, fields.get("kind"), sections, fields.get("to"))


def restate_applied(home: Path | str, record_id: str, fields: dict) -> bool:
    """``batch.classify``'s state read for a ``restate`` line: the closed
    lesson already carries the note this line's text would leave. Never
    raises."""
    key = restate_key_of(home, fields)
    if key is None:
        return False
    try:
        anchor = read_record_or_refuse(find_record_path(Path(home), record_id))
    except (LedgerOpsError, VerbError):
        return False
    return anchor.note_has_key(key)


def _compose_restatement(
    anchor: Record,
    *,
    scope: str,
    new_type: str,
    kind: str | None,
    sections: dict[str, str],
    record_id: str,
    note_by: str,
    because: str,
    key: str,
) -> Record:
    """The restated lesson, in memory: ``source: rewrite``, pending, no
    ``supersedes`` (the old lesson is left alone), the old lesson's evidence
    (so the steward's pack has real material to check), and one note by
    *note_by* naming the lesson it restates. Never written here."""
    evidence = [dict(entry) for entry in anchor.evidence]
    if new_type == "behavior":
        if kind is None and anchor.type == "behavior":
            kind = anchor.kind
        record = _create_from_line(
            "restate",
            type="behavior", scope=scope, source="rewrite", kind=kind,
            trigger=sections.get("Trigger"), instruction=sections.get("Instruction"),
            context=sections.get("Context"), evidence=evidence, record_id=record_id,
        )
    else:
        if kind is not None:
            raise SheetLineError("restate: kind applies to behavior lessons only")
        record = _create_from_line(
            "restate",
            type="knowledge", scope=scope, source="rewrite", fact=sections.get("Fact"),
            context=sections.get("Context"), evidence=evidence, record_id=record_id,
        )
    record.append_note(
        f"restates {anchor.id} ({anchor.status}): {' '.join(because.split())}",
        by=note_by, key=key,
    )
    return record


def _restated_words(sections: dict[str, str]) -> dict[str, str]:
    """The words of a lesson that decide whether a restatement is a new
    version: trigger, instruction and fact, with each run of white space read
    as one space. Context is left out: a lesson with the same trigger and
    instruction and a new context is still the same lesson."""
    return {
        key: " ".join(str(sections[key]).split())
        for key in ("Trigger", "Instruction", "Fact")
        if sections.get(key)
    }


def _preflight_restate(
    home: Path,
    record_id: str,
    *,
    trigger: str | None,
    instruction: str | None,
    fact: str | None,
    context: str | None,
    type: str | None,
    kind: str | None,
    to: str | None,
    because: str,
    note: str | None,
    by: str | None,
    actor: str = "human",
) -> _RestatePlan:
    """Every check `restate` makes before any lock, in the order the verb runs
    them -- shared with ``batch.dry_run`` (S-71 §6), so the preview refuses
    what the run would. Writes nothing.

    1. The line: ``because``, ``by``, the text keys (one type), the line's own
       text secret-scanned.
    2. The closed lesson: its file scanned, read, and the idempotence read (it
       already carries this line's note: ``done``).
    3. Its status: a rejected or retired lesson only. An open or placed lesson
       is corrected with ``replace``; a replaced one with its successor.
    4. The text: it must differ from the closed lesson's own words (the same
       words back in the queue are a reopen by another route).
    5. The composed lesson, its bucket (``to``, else the closed lesson's own),
       its whole-record secret scan, and the loaded-text check."""
    if not isinstance(because, str) or not because.strip():
        raise SheetLineUsageError("restate needs `because` (it rides the commit body)")
    if by is not None and by not in ROUTING_BY_VALUES:
        raise VerbUsageError(f"by must be one of {sorted(ROUTING_BY_VALUES)}, got {by!r}")
    new_type, sections, _source = _replace_text_sections(
        home, trigger=trigger, instruction=instruction, fact=fact, context=context,
        text_from=None, type=type, verb="restate",
    )
    _scan_or_refuse([], note, texts=(
        *((key, value) for key, value in (
            ("trigger", trigger), ("instruction", instruction),
            ("fact", fact), ("context", context),
        )), ("because", because),
    ))
    anchor_path = find_record_path(home, record_id)
    _scan_or_refuse([anchor_path], None)
    anchor = read_record_or_refuse(anchor_path)
    key = _restate_key(new_type, kind, sections, to)
    # An agent's note names the agent: the runner's actor, never the line's own
    # `by:` (the steward's brief and the By: trailer read it; a line cannot
    # sign a restatement as a person's). A person's own sheet may name `by`.
    note_by = actor if actor != "human" else (by or "human")
    if anchor.note_has_key(key):
        return _RestatePlan(record_id, key, None, None, True, note_by)
    if anchor.status in RESOLVABLE_STATUSES:
        raise SheetLineError(
            f"restate: {record_id} is {anchor.status!r}, not closed -- an open or placed "
            "lesson is corrected with `replace`, which takes over from it; `restate` is "
            "for a lesson that was rejected or retired and must stay as it is"
        )
    if anchor.status == "superseded" and records_mod.is_replacement(anchor.superseded_by):
        raise SheetLineError(
            f"restate: {record_id} was replaced by {anchor.superseded_by} -- restate or "
            "replace that lesson instead"
        )
    if new_type == anchor.type and _restated_words(sections) == _restated_words(
        _body_sections(anchor)
    ):
        raise SheetLineError(
            f"restate: the text given for {record_id} is the same as the lesson's own "
            f"({anchor.status}); that would put the same words back in the queue, which "
            "is a reopen by another route. Write a version that answers what the "
            "evidence shows, or leave the lesson closed"
        )
    scope, _bucket_dir, project_path = _replace_bucket(home, anchor_path, to)
    record = _compose_restatement(
        anchor, scope=scope, new_type=new_type, kind=kind, sections=sections,
        record_id=records_mod.generate_id(), note_by=note_by, because=because, key=key,
    )
    findings = secret_scan(record.to_text())
    if findings:
        raise SecretRefusal(
            "secret scan hit in the composed lesson -- refusing this restate "
            "(P2-7; no bypass):\n" + format_refusal(findings),
            findings,
        )
    _abort_if_loaded_text_cut(record, "claude-md")
    return _RestatePlan(record_id, key, record, project_path, False, note_by)


def _note_restatement(anchor: Record, plan: _RestatePlan, because: str) -> None:
    """What a restate changes in the closed lesson; shared with a sheet's
    preview."""
    assert plan.record is not None
    anchor.append_note(
        f"restated as {plan.record.id}: {' '.join(because.split())}",
        by=plan.note_by, key=plan.key,
    )


def restate_lesson(
    home: Path | str,
    record_id: str,
    *,
    because: str,
    trigger: str | None = None,
    instruction: str | None = None,
    fact: str | None = None,
    context: str | None = None,
    type: str | None = None,
    kind: str | None = None,
    to: str | None = None,
    note: str | None = None,
    by: str | None = None,
    no_push: bool = False,
    execution: execution_evidence.ExecutionRef | None = None,
    actor: str = "human",
) -> VerbResult:
    """The sheet verb ``restate`` (S-108, C4): write a corrected
    version of the closed lesson *record_id* as a new PENDING lesson, and
    leave *record_id* as it is (status, resolution and text untouched; it only
    gains one note naming the new lesson). One ledger commit, subject
    ``self-learn: restate lrn-old → lrn-new (pending)``, under the ledger lock
    from the first write. ``because`` rides the commit body and both notes.
    The returned :class:`VerbResult` names the new lesson (``new_record_id``)."""
    home = Path(home)
    plan = _preflight_restate(
        home, record_id, trigger=trigger, instruction=instruction, fact=fact,
        context=context, type=type, kind=kind, to=to, because=because, note=note,
        by=by, actor=actor,
    )
    if plan.done or plan.record is None:
        raise VerbError(
            f"restate: {record_id} already carries this restatement -- nothing to do"
        )
    record = plan.record
    body = because.strip() + (f"\n\n{note.strip()}" if note and note.strip() else "")
    message = f"self-learn: restate {record_id} → {record.id} (pending)"
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            anchor_path = find_record_path(home, record_id)
            anchor = Record.from_path(anchor_path)
            if anchor.note_has_key(plan.key):
                raise VerbError(
                    f"restate: {record_id} already carries this restatement -- nothing to do"
                )
            # Reconcile must never pick up just the new lesson as an orphan.
            bucket = bucket_dir_for_scope(home, record.scope, project_path=plan.project_path)
            touched = [bucket / "pending" / f"{record.id}.md"]
            meta = bucket / "meta.yaml"
            if record.scope == "project" or meta.is_file() or (
                record.scope.startswith("skill:") and project_skills.resolve(home, bucket.name)
            ):
                touched.append(meta)
            touched.append(anchor_path)
            intent = intents.begin(home, "restate", touched, message)
            create_record(home, record, project_path=plan.project_path)
            _note_restatement(anchor, plan, because)
            anchor.write(anchor_path)
            intent.commit_body = _body_with_by_trailer(body, None, execution)
            intents.complete(intent)
            staged, sha = _commit_ledger(home, touched, message, intent.commit_body)
            intents.finish(intent)
        push = _push_ledger(home, no_push)
        return VerbResult(
            action="restate", record_id=record_id, commit_message=message,
            commit_sha=sha, staged=staged, push=push, sentinel_owned=hold.owned,
            new_record_id=record.id,
        )
    finally:
        hold.release()


# --------------------------------------------------------- U20 commit-drift
#
# F5-5 guided commit-first (ruled 2026-07-19): the dirty-target refusal
# (DirtyTargetError above) stays fully intact — no override, no force, no
# bypass anywhere in this verb. This is the GUIDED path a human takes
# instead: commit the TARGET repo's OWN pending changes first (their
# commit, separate from ours, pinned subject below), then the UI retries
# the original route once. It serves the DIRTY case only, and only for a
# git-mode host (CD1: commit-drift refuses a plain host outright) — a
# plain host's equivalent is the compile-record predicate's own
# "edited"/"unknown provenance" refusal (§4.5a), which names
# `recompile --adopt` instead; a commit cannot repair that (it is a
# ledger-side record, not a git state).

#: Pinned commit subject (§2.1) — never a push, never the ledger, never
#: our own compile; the commit is theirs, in their repo, of their changes.
COMMIT_DRIFT_SUBJECT = "chore: commit drift before self-learn route"

#: The clean-repo refusal (§2.1: "never an empty commit").
NOTHING_TO_COMMIT = "nothing to commit — the target repo is clean"


@dataclass(frozen=True)
class CommitDriftResult:
    """One ``commit_drift`` outcome. ``commit_sha`` is ``None`` only for
    ``dry_run=True`` — nothing was written."""

    repo: Path
    files: list[str]
    commit_sha: str | None
    commit_message: str
    dry_run: bool


def _commit_drift_targets(spec: TargetSpec) -> list[Path]:
    """Every file this verb's dirty check and scoped commit cover — the
    SAME probe set ``_resolve_target``'s own dirty check used (never a
    second definition of it). Two shapes need more than ``spec.target``:

    - ``new-skill`` dirty-checks BOTH ``target`` (the scaffolded
      SKILL.md) AND ``marketplace.json`` (verbs.py's new-skill branch,
      ``for probe in (target, marketplace)``) — the SAME two paths,
      recomputed the same way (``root / ".claude-plugin" /
      "marketplace.json"``), so a marketplace-only dirt (the scaffold's
      appended entry, uncommitted) is coverable, not a dead-end refusal.
    - ``reference``'s ``TargetSpec.target`` is ``None`` for a default
      (created-on-demand) reference — the same
      :func:`compilers.reference_target_path` call ``_resolve_target``
      itself used recomputes it (never a second implementation of that
      mapping)."""
    if spec.destination == "new-skill":
        if spec.target is None:
            raise VerbError("commit-drift: new-skill target unresolved")
        marketplace = spec.host_path / ".claude-plugin" / "marketplace.json"
        return [spec.target, marketplace]
    if spec.target is not None:
        return [spec.target]
    if spec.destination == "reference" and spec.refs_dir is not None:
        return [reference_target_path(spec.refs_dir, spec.ref_name)]
    raise VerbError(
        f"commit-drift: {spec.destination!r} has no compile-target file(s) "
        "to commit"
    )


def commit_drift(
    home: Path | str,
    record_id: str,
    *,
    dest: str | None = None,
    user_claude_md: Path | str | None = None,
    dry_run: bool = False,
) -> CommitDriftResult:
    """``self-learn host commit-drift`` (§2.1): commit the compile
    target's OWN pending changes — the SAME target-resolution a failed
    ``route <record_id> [--dest dest]`` used (:func:`_resolve_target`,
    ``check_dirty=False`` — the E-17 read-only mode; never a second
    resolver), so this verb refuses any path outside a registered host by
    construction.

    U-hostmode §4.7 (CD1/CD2): mode-branched, not scope-branched. A
    **plain**-mode host — user scope included — REFUSES at exit 64: there
    is no commit to make, because self-learn commits nothing there and the
    human's own file is their own to manage. The dotfiles-management
    user leg this verb used to run is DELETED (not rewritten) — there is
    no such leg left to take, on ANY plain host.

    **git**-mode host (skill-md / claude-md project·skill-root /
    reference / new-skill), byte-unchanged: :func:`gitops.paths_dirty` is
    already target-path scoped, so the commit is too — ``git commit --
    <target(s)>`` (never ``add -A``, gate m8: a repo-wide add would
    sweep unrelated pending work into the pinned-subject commit).
    ``new-skill`` is the one COMPOUND target — ``_resolve_target``'s
    own new-skill branch dirty-checks BOTH the scaffolded SKILL.md
    AND ``marketplace.json`` (its ``for probe in (target,
    marketplace)``), so this verb probes and commits the same two
    paths, scoped to exactly whichever of them is actually dirty.

    ``--dry-run`` (§2.1 gate R3) runs every precondition and refusal
    (incl. the drift refusal) and writes nothing — the UI's armed display
    has no other file-list source (gate m6). ``dry_run=True`` skips the
    sentinel self-hold too (08 §1 Sentinel-scoping pin: a read that
    writes nothing has no host autosync window to pause).

    **No secret scan (P2-7) runs here, deliberately.** Every OTHER verb
    scans because it is AUTHORING content this process composes (a
    record body, a `--note`, a compiled managed section) before writing
    it. This verb authors nothing — it commits bytes that ALREADY sit in
    the human's own working tree, written by their own hand outside
    self-learn entirely. The scan gate exists to catch OUR generated
    text; it has no jurisdiction over content we never touched, and
    running it here would be security theater over someone else's file,
    not a guard on anything this process produced. **No push, ever**
    (the commit is theirs, in their repo — publishing it is not this
    verb's call to make), and **no override/force path anywhere** — the
    dirty-target refusal this verb serves stays fully intact everywhere
    else; this is the guided alternative to it, never a bypass of it."""
    home = Path(home)
    path = find_record_path(home, record_id, statuses=("pending",))
    record = Record.from_path(path)
    bucket_dir = path.parent.parent
    resolved_dest = _resolve_destination(bucket_dir, record_id, dest)
    destination = resolved_dest.destination
    if destination == "hook":
        raise VerbError(
            "commit-drift: hook routes carry no dirty-target gate "
            "(_resolve_hook_target never dirty-checks) — nothing to commit"
        )
    # A2 §4.4A: thread the resolved variant/rules_topic/rules_paths
    # through the SAME as `route`'s caller does — commit-drift is the
    # OTHER fresh-route-shaped `_resolve_destination` caller.
    spec = _resolve_target(
        home,
        bucket_dir,
        record.scope,
        destination,
        resolved_dest.ref_name,
        user_claude_md=user_claude_md,
        check_dirty=False,
        variant=resolved_dest.variant,
        rules_topic=resolved_dest.rules_topic,
        rules_paths=resolved_dest.rules_paths,
    )

    hold = sentinel.hold() if not dry_run else None
    if hold is not None:
        sentinel.heartbeat()
    try:
        if spec.mode != "git":
            # U-hostmode CD1: a plain host (user scope included) has
            # nothing to commit — self-learn commits nothing there, and
            # the human's own file is their own to manage. Exit 64,
            # matching every other `host`-family refusal.
            raise VerbError(
                f"commit-drift: {spec.host_path} is a PLAIN host — "
                "self-learn commits nothing there, so there is nothing "
                "for this verb to commit; the file is yours to manage"
            )

        # git-mode host: target-path-scoped dirty check + scoped
        # commit, under the host's OWN commit lock (mirrors _host_phase:
        # the window between reading dirty state and committing it is
        # exactly what a racing self-learn producer's `pull --rebase
        # --autostash` could stash away mid-flight — doc 13 §4's
        # rebase-autostash race). `targets` may be more than one path
        # (new-skill: SKILL.md + marketplace.json, gate M2-fold-1) — the
        # commit's pathspec is scoped to exactly the DIRTY subset, never
        # the full candidate set (a clean sibling stays untouched).
        targets = _commit_drift_targets(spec)
        with gitops.commit_lock(spec.host_path):
            dirty_targets = [
                t for t in targets if gitops.paths_dirty(spec.host_path, t)
            ]
            if not dirty_targets:
                raise VerbError(NOTHING_TO_COMMIT)
            files = [
                f
                for t in dirty_targets
                for f in gitops.dirty_paths(spec.host_path, t)
            ]
            if dry_run:
                return CommitDriftResult(
                    repo=spec.host_path,
                    files=files,
                    commit_sha=None,
                    commit_message=COMMIT_DRIFT_SUBJECT,
                    dry_run=True,
                )
            sha = gitops.commit(
                spec.host_path, COMMIT_DRIFT_SUBJECT, paths=dirty_targets
            )
        return CommitDriftResult(
            repo=spec.host_path,
            files=files,
            commit_sha=sha,
            commit_message=COMMIT_DRIFT_SUBJECT,
            dry_run=False,
        )
    finally:
        if hold is not None:
            hold.release()


#: U5 (`self-learn reconsider`): the ONLY destinations a routed record's
#: `reject`/`defer` retirement leg (below) will retire a placement from —
#: `_retirement_preflight`'s managed-doc-target branch (`skill-md`/
#: `claude-md`/`new-skill`) and, since 2026-10-06, its `reference`
#: branch: a lesson can be taken off a reference shelf, its entry block
#: leaving the references file in the SAME locked section the status
#: flips in (the leg `retire`/`graduate` already take, `_retire_impl`;
#: tested under reject and defer, both host modes, in
#: `tests/test_reconsider_off_shelf.py`). When nothing but self-learn's
#: header is left, the shelf loses its pointer line, as after every other
#: retirement (S-77 (3) as amended, 2026-10-07; `_retire_reference_host_phase`). A
#: hook-routed record's reconsider correction still refuses by name: its
#: removal leg is untested under a non-graduating resolution (U5's own
#: gate tested only the managed-target shape, `build-u5.md` test 3).
_RECONSIDER_RETIREABLE_DESTINATIONS = frozenset(
    {"skill-md", "claude-md", "new-skill", "reference"}
)


def _wrap_case_error(exc: cases.CaseError) -> VerbError:
    """Fold r1 (F5): preserve a :class:`cases.CaseUsageError`'s
    EX_USAGE exit code (64) across the wrap into :class:`VerbError` —
    the same discipline `commands/review.md` already promises for an
    unknown RECORD id ("An unknown record id is 64 (usage), not 1").
    Before this, both call sites below raised a bare ``VerbError``
    unconditionally, which discards `CaseUsageError.exit_code` and
    substitutes `VerbError`'s own default of 1 — an unknown/malformed
    CASE id came back exit 1 instead of 64, the one thing every other
    surface's unknown-id refusal promises. A plain
    :class:`cases.CaseError` (exit_code 1, e.g. a corrupt multi-match)
    stays an ordinary :class:`VerbError`."""
    if getattr(exc, "exit_code", VerbError.exit_code) == VerbUsageError.exit_code:
        return VerbUsageError(str(exc))
    return VerbError(str(exc))


class PreviewReconsiderCase(str):
    """S-73 item 6: the placeholder case id :func:`batch.dry_run` hands a
    line covered by a ``kind: reconsider`` case that is staged but not yet
    in the ledger (the steward's repair preview). It widens exactly as the
    real case will at apply time, and :func:`_reconsider_case_check` skips
    the case-file read for it -- there is no file yet.

    It is a TYPE, not a value: no sheet text, CLI argument or YAML load can
    produce an instance (a string equal to its value is a plain ``str``
    and is checked like any other case id), and it is never written: only
    the preview constructs one, and a preview writes nothing."""


#: The placeholder's value, as a preview names it.
PREVIEW_RECONSIDER_CASE_ID = "case-preview"


def _reconsider_case_check(
    home: Path, reconsider_case: str | None, record_id: str
) -> dict | None:
    """The one call site `reject`/`defer`/`graduate`/`supersede` each
    use to validate a caller-supplied `reconsider_case` BEFORE any lock
    (U5's brief: "when the check fails the verb refuses before any
    lock, even if the record is live") — a thin wrap of
    :func:`cases.require_reconsider_case` that turns every
    :class:`cases.CaseError` into a :class:`VerbError`, the exception
    type every one of these verbs' callers already catches
    (:func:`_wrap_case_error`, fold r1 F5, preserves a
    `CaseUsageError`'s exit_code 64 across the wrap). Returns the
    reconsider case's own frontmatter (unused by reject/defer/graduate/
    supersede today — only :func:`reconsider` itself consults
    `outcome`) or ``None`` when *reconsider_case* is ``None`` (the
    default, every pre-U5 call site, behaviour unchanged)."""
    if reconsider_case is None:
        return None
    if isinstance(reconsider_case, PreviewReconsiderCase):
        return None  # a preview of a staged case: no file to read yet
    try:
        case_fm, _old_fm = cases.require_reconsider_case(
            home, reconsider_case, record_id
        )
    except cases.CaseError as exc:
        raise _wrap_case_error(exc) from exc
    return case_fm


def _reconsider_retirement_preflight(
    home: Path,
    record: Record,
    path: Path,
    *,
    verb: str,
    user_claude_md: Path | str | None = None,
) -> tuple["_Retirement", list[str]]:
    """U5: the read-only preflight half of dropping a ROUTED record's
    compiled entry (or, since 2026-10-06, its reference-shelf entry) when
    `reject`/`defer` admit it only via a validated reconsider case — MUST
    run before any status-flip mutation (``record.status`` must still be
    ``"routed"``, the same precondition :func:`_retirement_preflight`
    itself checks). Reuses that shared preflight verbatim (the same one
    `graduate`/`supersede` use for their own retirements) rather than a
    second implementation of "what host presence does this routed record
    have"."""
    destination = (record.routing or {}).get("destination")
    if destination not in _RECONSIDER_RETIREABLE_DESTINATIONS:
        raise SheetLineError(
            f"{verb} {record.id}: a reconsider correction of a routed "
            f"{destination!r}-destination record is not supported here "
            "— a hook route is corrected by hand"
        )
    warnings: list[str] = []
    retire = _retirement_preflight(
        home, record, path.parent.parent, warnings, user_claude_md=user_claude_md
    )
    return retire, warnings


def _preflight_reject_or_defer(
    home: Path,
    record_id: str,
    *,
    verb: str,
    note: str | None,
    by: str | None,
    reconsider_case: str | None,
    execution: execution_evidence.ExecutionRef | None = None,
) -> tuple[Path, str | None, frozenset[str] | None]:
    """S-71 §6: `reject`'s and `defer`'s checks before any lock (the two were
    identical) — moved here verbatim so the verb and `batch.dry_run` run the
    SAME checks, in the same order."""
    path = find_record_path(home, record_id)  # pending OR resolved
    _scan_or_refuse([path], note)
    body = _body_with_by_trailer(note, by, execution)  # validates before any lock
    _reconsider_case_check(home, reconsider_case, record_id)
    extra_allowed = frozenset({"routed"}) if reconsider_case is not None else None
    try:
        require_status(
            home, record_id, LIVE_STATUSES | (extra_allowed or frozenset()),
            verb=verb,
        )
    except LedgerOpsError as exc:
        raise VerbError(str(exc)) from exc
    return path, body, extra_allowed


def _reconsider_retirement_if_routed(
    home: Path, path: Path, extra_allowed: frozenset[str] | None, *, verb: str
) -> tuple["_Retirement | None", list[str]]:
    """`reject`'s and `defer`'s retirement leg: only a ROUTED lesson admitted
    by a reconsider case has one (its compiled entry drops in the same
    locked section). The verbs run it under their hold; `batch.dry_run`
    calls it too (S-71 fold), so a hook-routed lesson, which
    `_reconsider_retirement_preflight` refuses, previews as refused."""
    pre_record = current_record(path)
    if extra_allowed is not None and pre_record.status == "routed":
        return _reconsider_retirement_preflight(home, pre_record, path, verb=verb)
    return None, []


def _reconsider_retirement_lock(
    retire: "_Retirement | None",
) -> contextlib.AbstractContextManager[object]:
    """The host lock `reject`/`defer`'s retirement leg holds from its region
    observation through its host write (only the push sits outside): the
    managed target's host, or — 2026-10-06 — the reference shelf's host,
    the same discipline `_retire_impl` already follows for both. No lock
    when nothing is retired."""
    if retire is not None and retire.spec is not None:
        return gitops.host_lock(retire.spec.host_path, retire.spec.mode)
    if retire is not None and retire.reference is not None:
        ref_spec = retire.reference[1]
        return gitops.host_lock(ref_spec.host_path, ref_spec.mode)
    return contextlib.nullcontext()


def _reconsider_retirement_records(
    home: Path,
    retire: "_Retirement",
    observed_hash: str | None,
    record_id: str,
    *,
    by: str,
    warnings: list[str],
    receipt_retries: dict[Path, _CompileReceiptRetry],
) -> list[Path]:
    """The compile-record entry `reject`/`defer`'s retirement leg owes,
    written into the SAME ledger commit as the status flip (REC9) — before
    the host phase rewrites the file, so the next write against it does not
    read the retirement's own change as a hand edit. A managed target goes
    through :func:`_write_retirement_compile_record`; a reference shelf
    (2026-10-06) through the same prediction `_retire_impl` makes for it,
    :func:`_shelf_retirement_records` — the pure transforms the real
    removal applies (its emptied pointer included, 2026-10-07), so
    prediction and write cannot drift. Recorded in
    either host mode: a plain host's file is changed and recorded, never
    committed there (PLAIN11/H-j)."""
    record_path = _write_retirement_compile_record(
        home, retire, observed_hash, by=by, warnings=warnings, receipt_retries=receipt_retries,
    )
    if record_path is not None:
        return [record_path]
    if retire.reference is None:
        return []
    return _shelf_retirement_records(home, retire.reference, record_id, by=by)


#: The verbs whose reconsider form retires a placed lesson's host entry
#: after their ledger commit (:func:`_reconsider_retirement_if_routed`).
RECONSIDER_RETIRING_VERBS = frozenset({"reject", "defer"})


class EarlierRecordUnreadable(VerbError):
    """The commit changed the lesson, but no copy of it from before that
    commit could be read, so its earlier placement is unknown."""


def _record_before_commit(home: Path, record_id: str, sha: str) -> tuple[str, Record] | None:
    """The lesson's ledger path and record as they stood just before the
    commit *sha* changed it, or ``None`` when the commit did not touch it.
    A commit that touched it whose earlier bytes cannot be read raises
    :class:`EarlierRecordUnreadable` (general review 2026-12-04 m3): the
    two used to share ``None``, and recovery then called a retirement
    finished that it had never looked at."""
    changed = gitops.git_path_list(home, "diff-tree", "--no-commit-id", "--name-only", "-r", "-z", sha)
    problems: list[str] = []
    for rel in changed:
        if not rel.endswith(f"/{record_id}.md"):
            continue
        if gitops._git(home, "cat-file", "-e", f"{sha}^:{rel}").returncode != 0:  # noqa: SLF001
            # A path the commit created has no earlier copy; the path it
            # moved the lesson from, also listed, has.
            continue
        shown = gitops._git(home, "show", f"{sha}^:{rel}")  # noqa: SLF001
        if shown.returncode != 0:
            problems.append(f"{rel}: {(shown.stderr or '').strip() or 'git show failed'}")
            continue
        try:
            return rel, Record.from_text(shown.stdout)
        except RecordError as exc:
            problems.append(f"{rel}: {exc}")
            continue
    if problems:
        raise EarlierRecordUnreadable(
            f"commit {sha[:12]} changed it, but its record from before that commit "
            f"could not be read ({'; '.join(problems)})"
        )
    return None


def finish_reconsider_retirement(home: Path | str, record_id: str, sha: str, *, verb: str) -> list[str]:
    """Crash recovery for a reconsider ``reject``/``defer`` (a-apply
    hand-off, general review 2026-12-04): the verb commits the ledger
    first -- a deferred lesson moves back to ``pending/`` -- and only then
    takes the placed lesson's entry out of its host file. A process that
    died in between left the host holding a lesson the ledger no longer
    places, and an ordinary or narrowed recompile cannot find that
    placement any more (it walks ``resolved/``). This reads the lesson as
    it stood before the verb's commit *sha* and, when it was placed, runs
    the verb's own retirement host phase for that placement, under the
    same ledger and host locks. It is idempotent: a host whose entry
    already left compiles to the same bytes, and a reference shelf no
    longer naming the lesson is left alone. Returns the refusals that keep
    the host result unestablished (empty when the host now holds what the
    commit implies)."""
    home = Path(home)
    try:
        before = _record_before_commit(home, record_id, sha)
    except gitops.GitOpsError as exc:
        return [f"{record_id}: its earlier placement could not be read ({exc})"]
    except EarlierRecordUnreadable as exc:
        # Never "finished": the placed line may still be in the host file,
        # and the refusal keeps the item unresolved so the next run retries.
        return [
            f"{record_id}: {exc}; its placed line may still be in its host file, "
            "so the retirement is not finished and is retried"
        ]
    if before is None or before[1].status != "routed":
        return []
    rel, record = before
    message = gitops._git(home, "log", "-1", "--format=%s", sha).stdout.strip()  # noqa: SLF001
    warnings: list[str] = []
    post_notes: list[str] = []
    try:
        retire, preflight_warnings = _reconsider_retirement_preflight(
            home, record, home / rel, verb=verb,
        )
        warnings.extend(preflight_warnings)
        if retire.reference is not None:
            shelf = retire.reference[0]
            if not shelf.is_file() or record_id not in shelf.read_text(encoding="utf-8"):
                return []
        with _ledger_write(home) as recovered, _reconsider_retirement_lock(retire):
            intents.announce_recovered(recovered)
            _retirement_host_phase(
                home, retire, record_id, note=None,
                message=message or f"self-learn: {verb} {record_id}",
                warnings=warnings, post_notes=post_notes, user_push=False,
            )
    except (VerbError, SheetLineError, HostsError, gitops.GitOpsError, OSError) as exc:
        return [f"{record_id}: {exc}"]
    return []


def reject(
    home: Path | str,
    record_id: str,
    *,
    note: str | None = None,
    by: str | None = None,
    no_push: bool = False,
    reconsider_case: str | None = None,
    execution: execution_evidence.ExecutionRef | None = None,
    runner: str | None = None,
) -> VerbResult:
    """Reject a pending (or deferred) record. Commit: ``self-learn:
    reject lrn-…``. FW-51: refuses BEFORE any lock/mutation, naming the
    record's actual status, when it is already resolved — never the old
    lying "not found" (:func:`require_status`). A genuinely UNKNOWN id
    stays a bare :class:`LedgerOpsError` (exit 64, unwrapped) —
    `find_record_path` runs first, outside the wrap, exactly as
    `test_unknown_record_id_is_usage_error` pins.

    Fold r1 (F3): *by*, when given, is validated (:func:`_by_trailer`)
    and rides the commit body ONLY, as its own trailing ``By:``
    paragraph — never `resolve_record`'s *note* (the record's own
    `resolution.note` is unaffected; F3(c) — that is not an attribution
    slot and adding one is a schema change this fold does not make).

    U5 (`reconsider_case`, default ``None``): when given, validated
    BEFORE any lock (:func:`_reconsider_case_check`) and widens the
    admitted status set to include ``routed`` — a wrong route or reject
    corrected without a reopen (`commands/review.md` ~160-186). A
    record that WAS routed drops its compiled entry in the SAME locked
    section the status flips in (the retirement leg every
    `graduate`/`supersede` retirement already takes, reused here for a
    resolution that does not graduate the record — it just stops being
    live canon; `_reconsider_retirement_preflight` scopes this to a
    managed doc target or, since 2026-10-06, a reference shelf, whose
    entry block leaves the references file). The CLI's single-verb parser never gains a
    `--reconsider-case` flag — only `batch._dispatch` passes this,
    naming the sheet's own top-level `case:`."""
    home = Path(home)
    path, body, extra_allowed = _preflight_reject_or_defer(
        home, record_id, verb="reject", note=note, by=by,
        reconsider_case=reconsider_case, execution=execution,
    )
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        message = f"self-learn: reject {record_id}"
        retire, warnings = _reconsider_retirement_if_routed(
            home, path, extra_allowed, verb="reject"
        )
        with _ledger_write(home) as recovered, _reconsider_retirement_lock(retire):
            intents.announce_recovered(recovered)
            observed_hash = _observe_retirement_region(retire) if retire else None
            touched = resolve_record(
                home, record_id, "rejected", note=note, verb="reject",
                extra_allowed_source=extra_allowed,
                resolution_by=_rejecter(by, execution, runner),
            )
            receipt_retries: dict[Path, _CompileReceiptRetry] = {}
            if retire is not None:
                touched = touched + _reconsider_retirement_records(
                    home, retire, observed_hash, record_id, by=f"reject {record_id}",
                    warnings=warnings, receipt_retries=receipt_retries,
                )
            staged, sha = _stage_and_commit(home, touched, message, body)
            post_notes: list[str] = []
            host_sha = host_repo = None
            if retire is not None:
                host_sha, host_repo = _retirement_host_phase(
                    home, retire, record_id, note=note, message=message,
                    warnings=warnings, post_notes=post_notes, user_push=not no_push,
                    receipt_retries=receipt_retries,
                )
        push = _push_ledger(home, no_push)
        host_push = None
        if (
            retire is not None and not no_push
            and host_sha is not None and host_repo is not None
        ):
            host_push = gitops.push_if_remote(host_repo)
        return VerbResult(
            action="reject",
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
            warnings=warnings,
            post_notes=post_notes,
            host_commit_sha=host_sha,
            host_push=host_push,
        )
    finally:
        hold.release()


def defer(
    home: Path | str,
    record_id: str,
    *,
    until=None,
    note: str | None = None,
    note_by: str | None = None,
    by: str | None = None,
    no_push: bool = False,
    reconsider_case: str | None = None,
    execution: execution_evidence.ExecutionRef | None = None,
) -> VerbResult:
    """Defer a pending (or already-deferred) record (default +30 d).
    Commit: ``self-learn: defer lrn-… until <date>``. The note rides the
    commit body only — ``resolution_note`` is reserved for resolutions
    (02 §2), and deferral is not one. FW-51: refuses BEFORE any
    lock/mutation, naming the record's actual status, when it is already
    resolved — never the old lying "not found" (:func:`require_status`).
    A genuinely UNKNOWN id stays a bare :class:`LedgerOpsError` (exit 64,
    unwrapped) — `find_record_path` runs first, outside the wrap, same
    contract `reject`/`route` pin.

    Fold r1 (F3): *by*, when given, rides the commit body as its own
    trailing ``By:`` paragraph — see :func:`reject`'s docstring. *note_by*
    says who WROTE the note (``human``/``agent``, :func:`attribution.
    words_writer`) in the same block; without it the steward is told the
    writer is not recorded (:func:`steward_inputs.deferral_note`).

    U5 (`reconsider_case`, default ``None``): same widening `reject`
    gains, and the same reasoning — see its docstring. A record admitted
    here only via a validated reconsider case may currently live in
    ``resolved/`` (a routed record's own directory); :func:`defer_record`
    moves it to ``pending/`` as part of the same write (deferred records
    live there — 02 §2), and its compiled entry drops through the SAME
    retirement leg `reject` takes, in the SAME locked section."""
    from . import attribution  # local: kept off verbs' import-time graph

    home = Path(home)
    if by is None and attribution.current_actor() in attribution.SHELL_ACTORS:
        # The verb signs for the shell itself, so the final block is never one
        # the note brought along (`attribution.stamp` would keep that one).
        by = attribution.current_actor()
    path, body, extra_allowed = _preflight_reject_or_defer(
        home, record_id, verb="defer", note=note, by=by,
        reconsider_case=reconsider_case, execution=execution,
    )
    if note and note.strip() and by is not None and execution is None and note_by is not None:
        body = f"{body}\n{attribution.WORDS_BY}: {note_by}"
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        retire, warnings = _reconsider_retirement_if_routed(
            home, path, extra_allowed, verb="defer"
        )
        with _ledger_write(home) as recovered, _reconsider_retirement_lock(retire):
            intents.announce_recovered(recovered)
            observed_hash = _observe_retirement_region(retire) if retire else None
            try:
                touched = defer_record(
                    home, record_id, until, extra_allowed_source=extra_allowed
                )
            except LedgerOpsError as exc:
                # U-verbs §4.2: a past `--until` is a REFUSAL (exit 1,
                # nothing written), never a usage error (64) — the flag
                # parsed fine and it is the record's target STATE that
                # makes it illegal (02 §2's own distinction). Nothing has
                # been written yet at this point.
                raise VerbError(str(exc)) from exc
            # `touched[-1]` (not `[0]`): the FINAL/current path -- byte-
            # identical to `touched[0]` when nothing moved, but a U5
            # retirement leaves `touched[0]` pointing at the now-vacated
            # `resolved/` location (`defer_record`'s own mv-first order).
            deferred_until = _date_str(Record.from_path(touched[-1]).deferred_until)
            message = f"self-learn: defer {record_id} until {deferred_until}"
            receipt_retries: dict[Path, _CompileReceiptRetry] = {}
            if retire is not None:
                touched = touched + _reconsider_retirement_records(
                    home, retire, observed_hash, record_id, by=f"defer {record_id}",
                    warnings=warnings, receipt_retries=receipt_retries,
                )
            staged, sha = _stage_and_commit(home, touched, message, body)
            post_notes: list[str] = []
            host_sha = host_repo = None
            if retire is not None:
                host_sha, host_repo = _retirement_host_phase(
                    home, retire, record_id, note=note, message=message,
                    warnings=warnings, post_notes=post_notes, user_push=not no_push,
                    receipt_retries=receipt_retries,
                )
        push = _push_ledger(home, no_push)
        host_push = None
        if (
            retire is not None and not no_push
            and host_sha is not None and host_repo is not None
        ):
            host_push = gitops.push_if_remote(host_repo)
        return VerbResult(
            action="defer",
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
            deferred_until=deferred_until,
            warnings=warnings,
            post_notes=post_notes,
            host_commit_sha=host_sha,
            host_push=host_push,
        )
    finally:
        hold.release()


def _resolve_rehome_target(home: Path, to: str) -> Path:
    """``--to`` accepts a registered project's path or its bucket slug
    (the ``host rebind`` naming precedent — the two things a human can
    say). hosts.yaml is the only authority (H-3); an unregistered target
    refuses with ``host add`` named as the human's repair (02 §2 —
    the verb registers nothing)."""
    hosts = _load_hosts_or_refuse(home)
    try:
        candidate_key = names.registration_key(Path(to).expanduser().resolve())
    except (OSError, ValueError):
        candidate_key = None
    for project in hosts.projects:
        registered = Path(project).expanduser()
        if (slug_for(registered) == to
                or (candidate_key is not None
                    and names.registration_key(registered.resolve()) == candidate_key)):
            return registered.resolve()
    raise VerbError(
        f"target {to!r} is not a registered project — "
        "self-learn host add <path> is the human's repair"
    )


def _resolve_move_target(home: Path, to: str) -> tuple[str, Path, Path | None]:
    """The ONE target resolver behind both ``rehome --to`` and ``rescope
    --to`` (U-verbs §4.1, ruling R1 — one grammar, one resolver, matched
    in this order, first match wins):

    | ``--to``                         | resolves to                                  |
    |-----------------------------------|-----------------------------------------------|
    | exactly ``user``                  | ``("user", home/"user", None)``                |
    | ``skill:<name>``, non-empty       | ``(f"skill:{name}", home/"skills"/name, None)`` |
    | ``project:<rest>``                | as the bare form below, over ``<rest>``        |
    | anything else                     | ``("project", home/"projects"/slug, resolved)`` |

    The reserved literals ``user`` and ``skill:...`` are matched as
    LITERALS before any path resolution, so a registered project host
    whose directory is literally named ``user`` is unreachable by the
    bare form — the escapes are ``project:user``, ``./user``, or the
    absolute path. Returns ``(target_scope, target_bucket,
    project_path)`` — ``project_path`` is the resolved host path, set
    IFF the target is a project bucket (§3.2b: only project scope
    carries a path a bucket cannot derive from its own name)."""
    if to == "user":
        return "user", home / "user", None
    if isinstance(to, str) and to.startswith("skill:") and len(to) > len("skill:"):
        name = to[len("skill:") :]
        hosts = _load_hosts_or_refuse(home)
        try:
            bucket = names.component_path(home / "skills", name)
            if project_skills.resolve(home, name, capture=True) is None:
                skill_dir_for(hosts, name)  # root skill
        except (HostsError, ValueError) as exc:
            raise VerbError(str(exc)) from exc
        return f"skill:{name}", bucket, None
    rest = to[len("project:") :] if isinstance(to, str) and to.startswith("project:") else to
    project_path = _resolve_rehome_target(home, rest)
    slug = slug_for(project_path)
    return "project", names.component_path(home / "projects", slug), project_path


def _bucket_scope_literal(home: Path, bucket: Path) -> str:
    """The scope LITERAL a bucket dir's own IDENTITY implies — never the
    record's ``scope:`` field (U-verbs §4.1 step 5: a record whose
    frontmatter disagrees with its bucket is what the move verbs repair,
    so the field cannot be trusted to answer "is this a move at all")."""
    if bucket == home / "user":
        return "user"
    if bucket.parent == home / "skills":
        return f"skill:{bucket.name}"
    return "project"


def _move_dest_label(target_scope: str, target_bucket: Path) -> str:
    """The commit-subject/disclosure-line spelling of a move target
    (U-verbs §4.1 — widens the predecessor ``_rescope_dest_label`` by one
    arm): ``projects/<slug>`` | ``skills/<name>`` | ``user`` — never the
    raw scope literal. The project arm is byte-identical to `rehome`'s
    pre-existing subject shape (``target_bucket.name`` IS the slug)."""
    if target_scope == "user":
        return "user"
    if target_scope.startswith("skill:"):
        return f"skills/{target_scope[len('skill:') :]}"
    return f"projects/{target_bucket.name}"


def _rescope_sweep_note(record_id: str, swept: list[Path], dest_label: str) -> str:
    """R-DISCLOSE-1 (u-rescope §5.5, widened to `rehome` too — U-verbs
    §3.2): one human-facing line naming the count of each swept
    component and the fact of re-analysis, e.g. ``swept 1 proposal + 2
    merge clusters — lrn-… will be re-analyzed in skills/bitwarden-cli``.
    Lists ONLY the non-zero components — a merge-cluster-only sweep must
    not print "swept 0 proposal". Called only when ``swept`` is
    non-empty (empty means no note at all — never "swept 0")."""
    has_proposal = any(
        p.name in (f"{record_id}.yaml", f"{record_id}.diff") for p in swept
    )
    n_merge = sum(1 for p in swept if p.name.startswith("merge-"))
    parts = []
    if has_proposal:
        parts.append("1 proposal")
    if n_merge:
        parts.append(f"{n_merge} merge cluster" + ("" if n_merge == 1 else "s"))
    counts = " + ".join(parts)
    return f"swept {counts} — {record_id} will be re-analyzed in {dest_label}"


def _rescope_commit_body(note: str | None, swept: list[Path]) -> str | None:
    """Compose the commit body: ``note`` (or nothing) followed, when
    ``swept`` is non-empty, by one ``swept: <relpath>`` line per swept
    file — R-DISCLOSE-2 (§5.5/§6.2 step 8). This is the ONLY body
    channel: :func:`_commit_ledger` passes it straight through to
    ``gitops.commit(..., body=note, ...)`` (`verbs.py:460`)."""
    parts: list[str] = []
    if note:
        parts.append(note)
    if swept and os.name == "nt":  # ledger paths with slashes, as on POSIX
        parts.append("\n".join(f"swept: {Path(p).as_posix()}" for p in swept))
    elif swept:
        parts.append("\n".join(f"swept: {p}" for p in swept))
    return "\n\n".join(parts) if parts else None


def _preflight_move(
    home: Path,
    record_id: str,
    *,
    to: str,
    verb: str,
    note: str | None,
    by: str | None,
) -> tuple[str, Path, Path | None, str]:
    """S-71 §6: `rehome`'s and `rescope`'s checks before any lock — moved here
    verbatim so the verb and `batch.dry_run` run the SAME checks, in the
    same order."""
    path = find_record_path(home, record_id)  # pending OR resolved

    # (a) scan the record file BEFORE trusting its contents — plus the
    # note (P2-7): `rescope`/project legs genuinely rewrite the file
    # (`scope:` changes), so this is load-bearing, not a formality.
    _scan_or_refuse([path], note)
    # Fold r1 (F3): validates `by` before any lock/mutation, same as
    # every other refusal in this function.
    _by_trailer(by)

    try:
        require_status(home, record_id, LIVE_STATUSES, verb=verb)
    except LedgerOpsError as exc:
        raise VerbError(str(exc)) from exc

    target_scope, target_bucket, project_path = _resolve_move_target(home, to)

    # Source scope from the BUCKET, never the record's `scope:` field
    # (u-rescope §6.2 step 5 — a record whose frontmatter disagrees with
    # its bucket is what this verb repairs).
    source_bucket = path.parent.parent
    source_scope = _bucket_scope_literal(home, source_bucket)
    if source_scope == target_scope and target_bucket == source_bucket:
        raise VerbError(
            f"record {record_id} already lives in "
            f"{_move_dest_label(target_scope, target_bucket)} — nothing to move"
        )

    # Destination collision (F4 — the create_record precedent), checked
    # BEFORE any target-dir/meta.yaml creation — belt: the verb has
    # already refused before taking the lock; :func:`move_record` checks
    # again inside, since a duplicated id is corruption to surface,
    # never to merge into.
    for sub in ("pending", "resolved"):
        if ledger_ops.record_file_exists(target_bucket / sub / f"{record_id}.md"):
            raise NeedsPerson(
                f"record {record_id} already exists in {target_bucket} — "
                "a duplicated id is corruption to surface, never to merge "
                "into; inspect both files by hand"
            )

    dest_label = _move_dest_label(target_scope, target_bucket)
    return target_scope, target_bucket, project_path, dest_label


def _move(
    home: Path | str,
    record_id: str,
    *,
    to: str,
    verb: str,
    note: str | None = None,
    by: str | None = None,
    no_push: bool = False,
    execution: execution_evidence.ExecutionRef | None = None,
) -> VerbResult:
    """The ONE verb body behind both ``rehome`` and ``rescope`` (U-verbs
    §4.1, ruling R1 / criterion ``MOVE10``): neither entry point may
    contain a file-op of its own — every byte reaches disk only through
    :func:`ledger_ops.move_record`, called from HERE. Step order is
    ``rescope``'s, the stricter of the two predecessor orderings.

    Refusals — each on STATUS, never mere existence (``find_record_path``
    also sees ``resolved/``), all BEFORE any commit or dir creation:
    unknown id (64, bare ``LedgerOpsError``) · not pending/deferred (1,
    :func:`require_status`) · ``--to`` unparseable / unregistered project
    / unknown skill (1, named repair) · same bucket (1) · id already
    present in the target bucket, ``pending/`` OR ``resolved/`` (1, the
    F4 create-record collision precedent)."""
    home = Path(home)
    target_scope, target_bucket, project_path, dest_label = _preflight_move(
        home, record_id, to=to, verb=verb, note=note, by=by
    )

    # 2026-10-06 (L8): who moved it, for the record's `moved` history
    # entry -- the delegated runner's own identity when there is one (as
    # for the commit's attribution, never a sheet field), else `by`, else
    # a person at the CLI.
    actor = execution.actor if execution is not None else (by or "human")
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        message = f"self-learn: {verb} {record_id} → {dest_label}"
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            touched, swept = move_record(
                home,
                record_id,
                target_scope=target_scope,
                target_bucket=target_bucket,
                project_path=project_path,
                by=actor,
                case=execution.case_id if execution is not None else None,
            )
            relswept = [
                p.relative_to(home) if p.is_relative_to(home) else p for p in swept
            ]
            body = _rescope_commit_body(note, relswept)  # R-DISCLOSE-2
            body = _body_with_by_trailer(body, by, execution)
            staged, sha = _commit_ledger(home, touched, message, body)
        push = _push_ledger(home, no_push)
        return VerbResult(
            action=verb,
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
            post_notes=(
                [_rescope_sweep_note(record_id, swept, dest_label)] if swept else []
            ),
        )
    finally:
        hold.release()


def rehome(
    home: Path | str,
    record_id: str,
    *,
    to: str,
    note: str | None = None,
    by: str | None = None,
    no_push: bool = False,
    execution: execution_evidence.ExecutionRef | None = None,
) -> VerbResult:
    """Move a PENDING (or ``deferred``) record to any registered scope —
    ``user`` | ``skill:<name>`` | a registered project (02 §2 verb pin;
    09 §11 Y-18; widened U-verbs §3.2, ruling R1). ``--to`` accepts the
    UNION grammar :func:`_resolve_move_target` parses; a bare path/slug
    is byte-compatible with every existing project-only call. Ledger-only
    (one commit; ``--note`` rides the commit body only — rehome is not a
    resolution, ``resolution_note`` stays untouched). The record's bytes
    are otherwise untouched apart from ``scope:`` (§3.2b: a project→
    project move rewrites no ``scope:``, since both read the literal
    ``"project"``) and one appended ``moved`` history entry naming the
    two buckets and the actor (2026-10-06, L8 -- so every move is a new
    version of the lesson); a
    deferred record moves and stays deferred. Proposal siblings are
    swept and the sweep DISCLOSED (u-rescope's shape — `rehome`'s own
    sweep used to be silent; §3.2 closes that).

    All work is delegated to :func:`_move` — this function contains no
    file-op of its own (``MOVE10``)."""
    return _move(
        home, record_id, to=to, verb="rehome", note=note, by=by,
        no_push=no_push, execution=execution,
    )


def rescope(
    home: Path | str,
    record_id: str,
    *,
    to: str,
    note: str | None = None,
    by: str | None = None,
    no_push: bool = False,
    execution: execution_evidence.ExecutionRef | None = None,
) -> VerbResult:
    """Move a PENDING (or ``deferred``) record to any registered scope —
    ``user`` | ``skill:<name>`` | a registered project (u-rescope spec
    §6; widened U-verbs §3.2, ruling R1). Argv and commit-subject
    grammar are RETAINED unchanged from the shipped verb — ``--to``
    additionally accepts the project forms `rehome` always took.
    ``scope:`` is rewritten whenever the target scope literal differs
    from the source bucket's own (§3.2b); a project→project move
    rewrites no ``scope:`` (both read ``"project"``). Every move appends
    one ``moved`` history entry (2026-10-06, L8). Ledger-only (one
    commit; ``--note`` rides the commit body only — rescope is not a
    resolution, ``resolution_note`` stays untouched). A deferred record
    re-scopes and stays deferred. Proposal siblings are swept and the
    sweep DISCLOSED (R-DISCLOSE-1/2, u-rescope §5.5).

    All work is delegated to :func:`_move` — this function contains no
    file-op of its own (``MOVE10``)."""
    return _move(
        home, record_id, to=to, verb="rescope", note=note, by=by,
        no_push=no_push, execution=execution,
    )


def _preflight_undefer(
    home: Path,
    record_id: str,
    *,
    note: str | None,
    by: str | None,
    execution: execution_evidence.ExecutionRef | None = None,
) -> tuple[Path, str | None]:
    """S-71 §6: `undefer`'s checks before any lock — moved here verbatim so the
    verb and `batch.dry_run` run the SAME checks, in the same order."""
    path = find_record_path(home, record_id)  # pending OR resolved
    _scan_or_refuse([path], note)
    body = _body_with_by_trailer(note, by, execution)  # validates before any lock
    try:
        require_status(home, record_id, DEFERRED_ONLY, verb="undefer")
    except LedgerOpsError as exc:
        raise VerbError(str(exc)) from exc
    return path, body


def undefer(
    home: Path | str,
    record_id: str,
    *,
    note: str | None = None,
    by: str | None = None,
    no_push: bool = False,
    execution: execution_evidence.ExecutionRef | None = None,
) -> VerbResult:
    """Bring a deferred record back to the queue NOW (U-verbs §4.2) — the
    exact inverse of `defer`'s own write: `status: pending`, clears
    `deferred_until`, KEEPS `deferred_count` (the "at 2 the card
    suggests reject" signal is history, not state — `undefer` never
    clears it). The record already lives in `pending/` (deferred records
    never leave it), so this is a frontmatter rewrite in place, no
    `git mv`. Ledger-only, one commit `self-learn: undefer lrn-…`;
    `--note` rides the commit body only (`resolution_note` untouched —
    an un-defer is not a resolution). Re-running it refuses naming
    'pending' (GUARD3/GUARD4). Fold r1 (F3): *by*, when given, rides the
    commit body as its own trailing ``By:`` paragraph."""
    home = Path(home)
    path, body = _preflight_undefer(
        home, record_id, note=note, by=by, execution=execution
    )

    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        message = f"self-learn: undefer {record_id}"
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            record = Record.from_path(path)
            ledger_ops.undefer_in_memory(record)
            record.write(path)
            staged, sha = _commit_ledger(home, [path], message, body)
        push = _push_ledger(home, no_push)
        return VerbResult(
            action="undefer",
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
        )
    finally:
        hold.release()


#: U5: which record status(es) a reconsider case's `outcome` may
#: correct — the intersection of :data:`RECONSIDERABLE_STATUSES` with
#: each outcome's own resolution verb's admitted-status set, AFTER this
#: build's widening (`reject`/`defer`/`graduate`/`supersede` admit
#: `routed` only under a validated reconsider case; `route`/`rehome`/
#: `revise` are NOT widened by this build — a routed record's status is
#: never applicable through those three here). `no-action`/`parked`
#: name no correcting verb at all — the steward examined and did
#: nothing, or handed the record to the overseer — so both are
#: applicable from any reconsiderable status.
_RECONSIDER_WIDENED_STATUSES = frozenset({"routed", "deferred"})  # ROUTED_ONLY | DEFERRED_ONLY
#: Fold r1 (F3, the orchestrator's ruling): a WRONG REJECT is corrected
#: through `reopen` (already legal on a `rejected` record —
#: `REOPENABLE_STATUSES`, no reconsider case needed for THAT step) as
#: the sheet's FIRST item, receipted to the same reconsider case, with
#: the corrective verb (`route`/`defer`/`graduate`/…) AFTER it — by the
#: time the corrective verb runs, `reopen` has already moved the record
#: to `pending`, so the verb itself needs no widening at all (`route`'s
#: own unwidened gate already admits `pending`). This is NOT a new
#: widening of `route`/`rehome`/`revise` to admit `rejected` directly —
#: none of the three ever gain it. What DOES need to admit `rejected`
#: is `reconsider` itself: the verb that records the "this was wrong"
#: history entry is called BEFORE that corrective sheet ever runs,
#: while the record is STILL `rejected` — so the corresponding outcome
#: must already be applicable to a `rejected` record for that call to
#: succeed at all. `reject`'s own outcome is deliberately excluded
#: (correcting a reject into ANOTHER reject is not a correction).
#: `REOPENABLE_STATUSES` (`ledger_ops.py` — the rejected-only set) is
#: reused below rather than a fresh inline set literal — it names
#: EXACTLY what this fold means (GUARD2, `test_guard2_new_status_sets_
#: are_constants`, pins that `verbs.py` never re-derives that constant
#: — or `DEFERRED_ONLY`'s — own literal by hand).
_RECONSIDER_WIDENED_STATUSES_INCL_REJECTED = (
    _RECONSIDER_WIDENED_STATUSES | REOPENABLE_STATUSES
)
_OUTCOME_APPLICABLE_STATUSES: dict[str, frozenset[str]] = {
    # U3b (S-72): a routed lesson may be re-decided to another destination
    # (`batch` turns the case's `route` line into `reroute`).
    "route": DEFERRED_ONLY | REOPENABLE_STATUSES | ROUTED_ONLY,
    "reject": _RECONSIDER_WIDENED_STATUSES,
    "defer": _RECONSIDER_WIDENED_STATUSES_INCL_REJECTED,
    "retire": _RECONSIDER_WIDENED_STATUSES_INCL_REJECTED,
    "replaced": _RECONSIDER_WIDENED_STATUSES_INCL_REJECTED,
    "rehome": DEFERRED_ONLY,
    "revise": DEFERRED_ONLY,
    "no-action": RECONSIDERABLE_STATUSES,
    "parked": RECONSIDERABLE_STATUSES,
}


def reconsider(
    home: Path | str,
    record_id: str,
    *,
    case: str,
    by: str | None = None,
    note: str | None = None,
    no_push: bool = False,
    any_status: bool = False,
    stamp_by: str | None = None,
) -> VerbResult:
    """U5 (`commands/review.md` ~160-186, `02-schema.md` §2/§3a): record
    a successor decision against a record whose prior resolution (route,
    reject, or defer) turned out wrong — never a reset. Requires an
    EXISTING case whose ``kind`` is ``reconsider`` and whose
    ``supersedes`` names a case that already covers *record_id*
    (:func:`cases.require_reconsider_case` — the SAME check
    `reject`/`defer`/`graduate`/`supersede`'s own ``reconsider_case``
    widening performs).

    This verb does NOT itself change the record's status, and does NOT
    write the old case's ``superseded_by`` — :func:`cases.record`
    already wrote that link atomically when *case* itself was created
    (naming the predecessor in ``supersedes``; a second write through
    that same path is refused outright — a case is superseded once).
    What lands here is the record's own ``reconsidered`` history entry —
    the pointer FROM the record TO the case that reconsidered it
    (``02-schema.md`` §2's five-kind ``history`` set). The actual
    correction is an ordinary sheet item run afterwards, naming *case*
    at the sheet's own top level — THAT is what makes a resolution verb
    legal again on an already-routed record (``batch._dispatch``'s own
    widening, beside this verb, never duplicated here).

    Refuses, nothing written, when: *case* fails
    :func:`cases.require_reconsider_case`'s checks (no case / wrong kind
    / wrong record / tampered / predecessor link broken); *record_id*'s
    current status is not one of ``routed``/``rejected``/``deferred``
    (:data:`RECONSIDERABLE_STATUSES` — nothing to reconsider about a
    pending record, and a superseded one already has a live successor);
    or the case's own ``outcome`` does not apply to the record's current
    status (:data:`_OUTCOME_APPLICABLE_STATUSES`). A genuinely UNKNOWN
    id stays a bare :class:`LedgerOpsError` (exit 64, unwrapped) —
    `find_record_path` runs first, outside every wrap, the same
    contract `reject`/`defer`/`reopen` pin.

    S-108 (C8): *any_status* skips the two status checks above and
    writes the pointer for a lesson in any status. The overseer applies its own
    ``kind: reconsider`` successor's sheet, and that sheet may re-decide a
    lesson whose earlier decision failed to apply (still ``pending``), which
    the status checks refuse; the pointer is a trace, and whether the sheet's
    line then changes the lesson is that line's own preview. The case check
    (:func:`cases.require_reconsider_case`) and the idempotence read still run.

    Integration 2026-10-31 (decision 7): *note* is the stated reason an agent
    shell must give (`cli._agent_attribution`); it rides the commit body
    only, secret-scanned like every verb's note.

    S-109 (cures CU-2): *by* is who DECIDED the
    reconsideration and is kept in the ``reconsidered`` history entry;
    *stamp_by* is who RAN the verb and is the commit's ``By:`` trailer
    (``None``: the trailer is *by*, as before)."""
    home = Path(home)
    path = find_record_path(home, record_id)  # pending OR resolved
    _by_trailer(by)  # validates `by` before any lock/mutation
    _by_trailer(stamp_by)
    _scan_or_refuse([], note)  # the note only; a clean or absent note passes
    if not cases.CASE_ID_RE.match(case or ""):
        raise VerbError(f"reconsider: not a case id: {case!r}")
    try:
        case_fm, _old_fm = cases.require_reconsider_case(home, case, record_id)
    except cases.CaseError as exc:
        raise _wrap_case_error(exc) from exc  # fold r1 (F5): preserve exit 64
    existing_record = Record.from_path(path)
    if any(
        event.get("event") == "reconsidered" and event.get("case") == case
        for event in existing_record.history
    ):
        return VerbResult(
            action="reconsider", record_id=record_id,
            commit_message=f"self-learn: reconsider {record_id} (case {case})",
            commit_sha=gitops.head_sha(home), staged=[], push=None,
        )
    if any_status:
        record = existing_record
    else:
        try:
            _, record = require_status(
                home, record_id, RECONSIDERABLE_STATUSES, verb="reconsider"
            )
        except LedgerOpsError as exc:
            raise VerbError(str(exc)) from exc
        outcome = str(case_fm.get("outcome") or "")
        applicable = _OUTCOME_APPLICABLE_STATUSES.get(outcome, frozenset())
        if record.status not in applicable:
            raise VerbError(
                f"reconsider {record_id}: {case}'s outcome {outcome!r} does not "
                f"apply to a {record.status!r} record"
            )

    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        message = f"self-learn: reconsider {record_id} (case {case})"
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            entry = {"case": case, "supersedes": case_fm.get("supersedes")}
            if by is not None:
                entry["by"] = by
            record.append_history("reconsidered", entry)
            record.write(path)
            staged, sha = _commit_ledger(
                home, [path], message,
                _body_with_by_trailer(note, stamp_by if stamp_by is not None else by),
            )
        push = _push_ledger(home, no_push)
        return VerbResult(
            action="reconsider",
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
        )
    finally:
        hold.release()


#: S-67: `reopen`'s own widened admission — a mistaken RETIREMENT joins
#: the always-admitted REJECTED record. Deliberately NOT folded into the
#: shared `REOPENABLE_STATUSES` constant (`ledger_ops.py`): that name is
#: reused verbatim elsewhere (it was also `batch._STATUS_GATE`'s dry-run
#: mirror until S-71 §6 replaced that mirror with the verbs' own checks)
#: and, unlike here, a "superseded" status
#: alone is not sufficient there either — a REPLACED record (a record-id
#: `superseded_by`) must stay refused, checked one level down once the
#: record is in hand (`is_replacement`), never by widening the status
#: set itself.
REOPEN_ADMITTED_STATUSES = REOPENABLE_STATUSES | frozenset({"superseded"})
#: The pre-2026-09-22 private name, kept for any caller that bound it.
_REOPEN_ADMITTED_STATUSES = REOPEN_ADMITTED_STATUSES


#: S-108 (C4): the actors a `reopen` of a lesson a PERSON rejected is
#: refused for. The overseer may not put a person's rejection back in the
#: queue; it writes a corrected lesson with `restate`, or asks the user a
#: question that names the reject. The steward is not listed: its inputs
#: never include a rejected lesson, and it reopens only ones it or the
#: overseer rejected. Keyed on the runner's actor, never the line's `by:`.
REOPEN_PERSON_REJECT_REFUSED_ACTORS = frozenset({"overseer"})


def _rejecter(
    by: str | None,
    execution: execution_evidence.ExecutionRef | None,
    runner: str | None = None,
) -> str | None:
    """Who is rejecting (S-109, cures CU-5): a sheet runner's
    own actor when a sheet line runs (*execution*'s, or *runner*, which
    ``batch`` passes; never the line's ``by``), else a ``by`` naming an
    actor, else the process's (:mod:`attribution`: ``human`` or ``agent``
    for a command line, the job's name inside one). ``None`` when none of
    them is an actor a rejection can record."""
    from . import attribution

    if execution is not None:
        actor: str | None = execution.actor
    elif runner is not None:
        actor = runner
    elif by in records_mod.RESOLUTION_BY_VALUES:
        actor = by
    else:
        actor = attribution.current_actor()
    return actor if actor in records_mod.RESOLUTION_BY_VALUES else None


#: A case's receipt line saying a ``reject`` of the lesson took effect.
def _reject_applied_re(record_id: str) -> re.Pattern[str]:
    return re.compile(
        rf"item=[1-9][0-9]* {re.escape(record_id)} reject → (?:applied|already-applied)\b"
    )


def person_reject_case(
    home: Path, record_id: str, *, history: Iterable[dict] | None = None
) -> str:
    """Why a rejected lesson counts as a person's decision, in words, or the
    empty string when the steward or the overseer decided it.

    The ledger does not store who rejected a lesson, so this reads the cases.
    A case speaks for the lesson's CURRENT rejection when all of these hold:

    * its OUTCOME is `reject` and it names the lesson (any other case that
      merely names it, such as a `no-action` case the overseer writes beside a
      `restate`, a `defer` or a `parked` case, says nothing about who rejected
      it);
    * it is open, or every case after it in its supersede chain is a
      `reconsider` case whose own outcome is not `reject`. That is the S-76
      way the overseer corrects a steward's wrong reject: its reconsider case
      supersedes the steward's reject case and its sheet is [reopen, route].
      The reconsider case is recorded before the sheet applies, so at the
      moment of the reopen the steward's case is already superseded but the
      lesson is still the one that case rejected. A chain that runs through
      any other case (or through a reconsider whose outcome is another
      reject) is not followed: that case is no longer behind the rejection;
    * it was opened AFTER the lesson's latest displaced rejection. A `reopen`
      (or a reconsider-widened `defer`/`retire`/`replaced`) displaces the
      rejection into `history` as a `resolution` entry whose status is
      `rejected`, with the time it happened; a reject case opened at or before
      that time belongs to the rejection that entry displaced, not to a later
      one. (So an agent's reject, a reopen, then a person's hand reject leaves
      the agent's old case out, and the hand reject stands as a person's.)
      *history* is the lesson's own, read from the record when not passed.

    Of the cases left the newest decides: one a person recorded is the
    person's decision; one the steward or the overseer recorded is the
    agent's. With none left (a hand reject through the CLI, which writes no
    case) the ledger cannot show that an agent decided it, so it is the
    person's. A tie in time between a person's reject case and an agent's goes
    to the person; so does a case opened in the same second as the latest
    displacement (times have second precision). A lesson an agent rejected is
    the overseer's to reconsider (S-76); only a person's is protected here.

    S-109 (cures CU-5): the ledger now stores who rejected a
    lesson (``resolution_by``), and that is read FIRST: ``human`` or
    ``agent`` (a shell; an agent's shell acts in a person's session, as a
    CLI reject always read) is a person's decision, ``steward`` or
    ``overseer`` the agent's. Only a lesson rejected before the field existed
    falls back to the cases above, and there a reject case counts only when
    its own receipt shows this lesson's ``reject`` line ``applied`` or
    ``already-applied`` (a steward case whose line was refused is not behind
    the rejection), and a supersede chain is followed through every case,
    not only those naming the lesson."""
    hand = "no case an agent recorded covers it, so it was rejected by hand"
    try:
        record = current_record(find_record_path(home, record_id))
    except (LedgerOpsError, RecordError, OSError, ValueError):
        record = None
    recorded = record.resolution_by if record is not None else None
    if recorded in ("human", "agent"):
        return f"the ledger records it was rejected from a {'person' if recorded == 'human' else 'agent'}'s shell"
    if recorded in ("steward", "overseer"):
        return ""
    try:
        if history is None:
            if record is None:
                return hand
            history = record.history
        rows = cases.list_cases(home, record_id=record_id)
        every = cases.list_cases(home)
    except (cases.CaseError, LedgerOpsError, RecordError, OSError, ValueError):
        return hand
    by_id = {str(row.get("case")): row for row in every}
    applied = _reject_applied_re(record_id)

    def took_effect(row: dict) -> bool:
        try:
            application = cases.show(
                home, str(row.get("case")), evidence_only=False
            ).sections.get("Application", "")
        except cases.CaseError:
            return False
        return applied.search(application) is not None
    displaced = max(
        (
            str(entry.get("at") or "")
            for entry in history
            if entry.get("event") == "resolution" and entry.get("status") == "rejected"
        ),
        default="",
    )

    def behind_the_rejection(row: dict) -> bool:
        if row.get("outcome") != "reject":
            return False
        if row.get("actor") in ("steward", "overseer") and not took_effect(row):
            return False
        if displaced and str(row.get("opened_at") or "") <= displaced:
            return False
        seen = {str(row.get("case"))}
        current = row
        while current.get("superseded_by"):
            successor = by_id.get(str(current["superseded_by"]))
            if (
                successor is None
                or str(successor.get("case")) in seen
                or successor.get("kind") != "reconsider"
                or successor.get("outcome") == "reject"
            ):
                return False
            seen.add(str(successor.get("case")))
            current = successor
        return True

    standing = [row for row in rows if behind_the_rejection(row)]
    if not standing:
        return hand
    newest = max(str(row.get("opened_at") or "") for row in standing)
    latest = [row for row in standing if str(row.get("opened_at") or "") == newest]
    for row in latest:
        if row.get("actor") == "human":
            return f"case {row.get('case')}, which a person recorded"
    if any(row.get("actor") in ("steward", "overseer") for row in latest):
        return ""
    return hand


def _preflight_reopen(
    home: Path,
    record_id: str,
    *,
    note: str | None,
    by: str | None,
    actor: str = "human",
) -> Record:
    """S-71 §6: `reopen`'s checks before any lock (status, then the replacement
    gate) — moved here verbatim so the verb and `batch.dry_run` run the SAME
    checks, in the same order. *actor* is the runner's own (`batch.run`'s,
    never a sheet line's `by`): an actor in
    :data:`REOPEN_PERSON_REJECT_REFUSED_ACTORS` may not reopen a lesson a
    person rejected (S-108), checked after the status gate so its
    words name a rejected lesson. Returns the lesson as it is, still closed."""
    path = find_record_path(home, record_id)  # pending OR resolved
    _scan_or_refuse([path], note)
    _by_trailer(by)  # validates `by` before any lock/mutation
    try:
        _, record = require_status(
            home, record_id, _REOPEN_ADMITTED_STATUSES, verb="reopen"
        )
    except LedgerOpsError as exc:
        raise VerbError(str(exc)) from exc
    if record.status == "superseded" and records_mod.is_replacement(
        record.superseded_by
    ):
        # Same "record X is 'status' — reason" shape `require_status`
        # itself uses (ledger_ops.py) — this refusal is a SECOND gate,
        # one level below the status check above (which now admits
        # `superseded` unconditionally), so it has to build that shape
        # by hand rather than get it from `require_status` for free.
        raise SheetLineError(
            f"record {record_id} is {record.status!r} — superseded by "
            f"a replacement ({record.superseded_by}); a live successor "
            f"exists, use reconsider instead of reopen"
        )
    if record.status == "rejected" and actor in REOPEN_PERSON_REJECT_REFUSED_ACTORS:
        why = person_reject_case(home, record_id, history=record.history)
        if why:
            raise NeedsPerson(
                f"record {record_id} is 'rejected' by a person ({why}); the {actor} "
                "does not reopen a person's rejection. Write the corrected lesson "
                "with `restate` (a new pending lesson; this one stays rejected), or "
                "ask the user a question in questions.yaml that names "
                f"{record_id} and its reject"
            )
    return record


def reopen(
    home: Path | str,
    record_id: str,
    *,
    note: str | None = None,
    by: str | None = None,
    no_push: bool = False,
    execution: execution_evidence.ExecutionRef | None = None,
    actor: str = "human",
) -> VerbResult:
    """Return a REJECTED record, or a wrongly RETIRED one, to the draft
    plane (U-verbs §4.2; retirement admitted S-67) — the inverse motion
    02 §2's freeze-at-routing pin never had to give a rejected record:
    the old resolution is DISPLACED into `history` (never destroyed —
    :meth:`Record.clear_resolution_note` refuses unless the note is
    already there), `superseded_by` is cleared when the record was
    retired (S-67), the record moves resolved/ → pending/ (mv-first,
    §6.4), and any stale proposal sibling is swept and the sweep
    DISCLOSED, same shape as the move verbs. `--note` rides the commit
    body only.

    Refused, each naming the status AND the reason: a REPLACED record —
    `superseded` with a record-id `superseded_by` (a live successor
    exists; correcting it is `reconsider`'s territory, U5) — and
    `routed` (un-writing canon is FW-133 — deliberately out of this
    unit's scope; correcting a wrong DESTINATION on an already-routed
    record is separate, dated work). A RETIRED record — `superseded`
    with a `covered_by:` reference or the legacy literal `"canon"` — is
    now ADMITTED (S-67): the covering surface named at retirement time
    never actually covered the lesson, so there is nothing to supersede,
    unlike a replacement's live successor.

    Fold r1 (F3): *by*, when given, rides the commit body as its own
    trailing ``By:`` paragraph. *actor* is the runner's (`batch.run`'s): the
    overseer is refused a lesson a person rejected
    (:data:`REOPEN_PERSON_REJECT_REFUSED_ACTORS`, S-108)."""
    home = Path(home)
    _preflight_reopen(home, record_id, note=note, by=by, actor=actor)

    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        message = f"self-learn: reopen {record_id}"
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            touched, swept = reopen_record(home, record_id)
            relswept = [
                p.relative_to(home) if p.is_relative_to(home) else p for p in swept
            ]
            body = _rescope_commit_body(note, relswept)
            body = _body_with_by_trailer(body, by, execution)
            staged, sha = _commit_ledger(home, touched, message, body)
        push = _push_ledger(home, no_push)
        post_notes = ["re-entering the queue — this record will be re-analyzed"]
        if swept:
            post_notes.append(_rescope_sweep_note(record_id, swept, "the queue"))
        return VerbResult(
            action="reopen",
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
            post_notes=post_notes,
        )
    finally:
        hold.release()


def _preflight_note(home: Path, record_id: str, *, append: str, key: str | None = None) -> Path:
    """S-71 §6: `note`'s check before any lock (the scan of `append`) — moved
    here verbatim so the verb and `batch.dry_run` run the SAME checks, in
    the same order."""
    _validate_feedback_key(key)
    path = find_record_path(home, record_id)  # pending OR resolved
    _scan_or_refuse([path], append)
    return path


def _validate_feedback_key(key: str | None) -> None:
    """Reject unsafe idempotency text before it can poison a record's scan."""
    if key is not None and (
        not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,40}", key) or secret_scan(key)
    ):
        raise VerbUsageError(
            "--key must be 1..40 ASCII letters, digits or ._:- and pass the secret scan; "
            "use a UUID or a short event identifier"
        )


def _feedback_already_applied(home: Path, action: str, record_id: str) -> VerbResult:
    return VerbResult(
        action=action,
        record_id=record_id,
        commit_message=f"self-learn: {action} {record_id} (already applied)",
        commit_sha=gitops.head_sha(home),
        staged=[],
        push=None,
        sentinel_owned=False,
    )


def note_author(by: str | None) -> str:
    """S-244: who a ``notes[]`` entry names as its writer. The caller's
    ``by`` when it has one (the CLI's runner, a sheet's actor); else the
    actor of the job or shell that is running (`attribution.current_actor`:
    ``steward``, ``overseer``, ``agent``, ...); ``human`` only when nothing
    is set at all (a library call). Before this every note read ``human``
    whoever wrote it: ``Record.append_note``'s default was never overridden,
    so the nightly steward's and the weekly overseer's notes were recorded
    as a person's."""
    if by:
        return by
    from . import attribution  # local: kept off verbs' import-time graph

    return attribution.current_actor() or "human"


def note(
    home: Path | str,
    record_id: str,
    *,
    append: str,
    key: str | None = None,
    no_push: bool = False,
    by: str | None = None,
    execution: execution_evidence.ExecutionRef | None = None,
) -> VerbResult:
    """Append one commentary entry to a record's `notes[]` (U-verbs
    §4.2) — ANY status, and NEVER touches `resolution_note`: `notes`
    records what was ADDED, `history` records what was DISPLACED.
    Secret-scanned like every other verb-written text.

    `--key` is a validated idempotency token supplied by a provider or
    batch caller (§3.3b row 10, S-161 §4). When a `notes[]` entry already carries `key`,
    NOTHING is appended: no commit, rc 0 — the
    already-applied state is a READ, never a parse of a refusal
    message. A human call at a terminal omits `key` and every call
    appends (two identical observations on two days are two facts)."""
    home = Path(home)
    _by_trailer(by)  # S-102: validates before any lock is taken
    path = _preflight_note(home, record_id, append=append, key=key)

    if key is not None and Record.from_path(path).note_has_key(key):
        # already-applied (§3.3b row 10): SKIPPED — nothing written, no
        # lock, no commit.
        return VerbResult(
            action="note",
            record_id=record_id,
            commit_message=f"self-learn: note {record_id} (already applied)",
            commit_sha=gitops.head_sha(home),
            staged=[],
            push=None,
            sentinel_owned=False,
        )

    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        message = f"self-learn: note {record_id}"
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            # The path can move while we wait (e.g. a concurrent route).
            path = _preflight_note(home, record_id, append=append, key=key)
            record = Record.from_path(path)
            if key is not None and record.note_has_key(key):
                return _feedback_already_applied(home, "note", record_id)
            record.append_note(append, by=note_author(by), key=key)
            record.write(path)
            staged, sha = _commit_ledger(
                home, [path], message,
                _body_with_by_trailer(append, by, execution),
            )
        push = _push_ledger(home, no_push)
        return VerbResult(
            action="note",
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
        )
    finally:
        hold.release()


def _routing_dest_label(routing: dict) -> str:
    """A human label for a STORED routing block's destination —
    ``reference:LEARNINGS.md``, ``claude-md:rules:<topic>``,
    ``claude-md:local``, ``claude-md``, ``skill-md``, ``new-skill:<name>``,
    ``hook`` — the same vocabulary ``--dest`` accepts. Used only for
    ``reroute``'s same-destination refusal message (RER3); never a
    second destination grammar."""
    destination = routing.get("destination")
    if destination == "reference":
        ref_name = routing.get("reference_file") or DEFAULT_REFERENCE_BASENAME
        return f"reference:{ref_name}"
    if destination == "claude-md":
        variant = routing.get("variant")
        if variant == "local":
            return "claude-md:local"
        if variant == "rules":
            return f"claude-md:rules:{routing.get('rules_topic')}"
        return "claude-md"
    if destination == "new-skill":
        return f"new-skill:{routing.get('new_skill')}"
    return str(destination)


@dataclass
class _ReroutePlan:
    path: Path
    record: Record
    bucket_dir: Path
    old_routing: dict
    old_retire: "_Retirement"
    warnings: list[str]
    destination: str
    ref_name: str | None
    spec: TargetSpec
    hook_route: "_HookRoute | None"


def _reroute_plan(
    home: Path,
    record_id: str,
    *,
    dest: str,
    by: str | None,
    note: str | None,
    user_claude_md: Path | str | None,
    hook_input: dict | None,
    rules_paths: list[str] | None = None,
    allow_empty_glob: bool = False,
    allow_unpathed: bool = False,
) -> _ReroutePlan:
    """`reroute`'s checks before any lock, in order, with nothing written
    (U3b: factored out so `batch.dry_run` previews a reconsider case's
    re-decision with the SAME checks the verb runs)."""
    path = find_record_path(home, record_id)  # pending OR resolved
    _scan_or_refuse([path], note)
    try:
        _, record = require_status(home, record_id, ROUTED_ONLY, verb="reroute")
    except LedgerOpsError as exc:
        raise VerbError(str(exc)) from exc
    bucket_dir = path.parent.parent
    old_routing = dict(record.routing or {})
    warnings: list[str] = []
    # Both preflights run BEFORE the lock (§4.5): the OLD target's
    # retirement, and the NEW target's resolution.
    old_retire = _retirement_preflight(
        home, record, bucket_dir, warnings, user_claude_md=user_claude_md
    )
    resolved_dest = _inherit_rules_paths(
        home, record, _resolve_destination(bucket_dir, record_id, dest, rules_paths),
        bucket_dir,
    )
    destination = resolved_dest.destination
    if hook_input is not None and destination != "hook":
        raise SheetLineError(
            f"reroute {record_id}: a hook compile input needs dest: hook, not {destination!r}"
        )
    hook_route: _HookRoute | None = None
    if os.name == "nt" and destination == "hook":
        from ._windows_integration import refuse_hook

        refuse_hook(record_id)
    if destination == "hook" and hook_input is not None:
        hook_route = _prepare_sheet_hook(home, bucket_dir, record, hook_input, by=by)
    elif destination == "new-skill" and resolved_dest.ref_name:
        # SK2 (S-107; plan D5): RER4 is lifted for a skill
        # self-learn owns -- the reroute adds a line to a skill that exists
        # and scaffolds nothing. Any other new-skill name stays refused; a
        # nameless one falls to the unchanged refusal below.
        refusal = owned_skill_refusal(home, resolved_dest.ref_name)
        if refusal is not None:
            raise type(refusal)(
                f"reroute --dest {destination}: a one-motion destination — "
                "rerouting INTO it is a fresh `route` decision on a fresh "
                "record, not a correction (S-54), unless it names a skill "
                f"self-learn owns: {refusal}"
            ) from refusal
    elif destination in ONE_MOTION_UNROUTABLE:
        raise VerbError(
            f"reroute --dest {destination}: a one-motion destination — "
            "rerouting INTO it is a fresh `route` decision on a fresh "
            "record, not a correction (S-54); a hook needs its compile "
            "input carried on a reconsider case's sheet line (S-72)"
        )
    ref_name = resolved_dest.ref_name
    if hook_route is not None:
        spec = hook_route.spec
    else:
        spec = _resolve_target(
            home,
            bucket_dir,
            record.scope,
            destination,
            ref_name,
            user_claude_md=user_claude_md,
            variant=resolved_dest.variant,
            rules_topic=resolved_dest.rules_topic,
            rules_paths=resolved_dest.rules_paths,
            allow_empty_glob=allow_empty_glob or resolved_dest.rules_paths_from is not None,
        )
        spec = replace(spec, rules_paths_from=resolved_dest.rules_paths_from)
        _abort_if_unscopes_rules_file(spec, record_id, allow_unpathed=allow_unpathed)
        _abort_if_loaded_text_cut(record, destination)

    # RER3: the idempotency refusal, decided by resolved FILE
    # identity — the one comparison that cannot be fooled by two
    # differently-spelled `--dest` strings resolving to the same
    # target (a bare `claude-md` vs. an explicit qualifier-free one).
    old_target = (
        old_retire.spec.target if old_retire.spec is not None
        else old_retire.reference[0] if old_retire.reference is not None
        else None
    )
    new_target = (
        spec.target if spec.target is not None
        else reference_target_path(spec.refs_dir, spec.ref_name)
        if spec.destination == "reference" and spec.refs_dir is not None
        else None
    )
    # Re-scoping is a real change on an unchanged target: the SAME rules
    # topic file with different globs (the only way, short of a hand-written
    # proposal, to give an already-routed lesson its `paths:` back).
    rescoped = (
        spec.variant == "rules"
        and old_routing.get("variant") == "rules"
        and old_routing.get("rules_topic") == spec.rules_topic
        and list(old_routing.get("rules_paths") or ()) != list(spec.rules_paths or ())
    )
    if old_target is not None and old_target == new_target and not rescoped:
        raise VerbError(
            f"record {record_id} already routed to "
            f"{_routing_dest_label(old_routing)} — nothing to change"
        )
    return _ReroutePlan(
        path=path, record=record, bucket_dir=bucket_dir, old_routing=old_routing,
        old_retire=old_retire, warnings=warnings, destination=destination,
        ref_name=ref_name, spec=spec, hook_route=hook_route,
    )


def reroute_old_side_problem(
    home: Path | str, record_id: str, *, note: str | None = None,
) -> str | None:
    """S-110 (SK-F): the checks a reroute of a placed lesson
    INTO a skill being built this run makes on its OLD side -- the note's
    secret scan, the lesson still routed, the old placement's retirement
    preflight (``_retirement_preflight``), and the loaded-text cut a managed
    line would make -- run before the skill exists, so a line doomed on its
    old side is dropped before the skill is written. ``None`` when they
    pass; otherwise the refusal's words. Writes nothing."""
    home = Path(home)
    try:
        path = find_record_path(home, record_id)
        _scan_or_refuse([path], note)
        try:
            _, record = require_status(home, record_id, ROUTED_ONLY, verb="reroute")
        except LedgerOpsError as exc:
            raise VerbError(str(exc)) from exc
        _retirement_preflight(home, record, path.parent.parent, [])
        _abort_if_loaded_text_cut(record, "new-skill")
    except (VerbError, LedgerOpsError, *ledger_ops.UNREADABLE_RECORD_ERRORS) as exc:
        return f"{record_id}: {exc}"
    return None


def reroute(
    home: Path | str,
    record_id: str,
    *,
    dest: str,
    by: str | None = None,
    note: str | None = None,
    no_push: bool = False,
    user_claude_md: Path | str | None = None,
    hook_input: dict | None = None,
    rules_paths: list[str] | None = None,
    allow_empty_glob: bool = False,
    allow_unpathed: bool = False,
    execution: execution_evidence.ExecutionRef | None = None,
    stamp_by: str | None = None,
) -> VerbResult:
    """Correct a wrong routing DESTINATION on an already-ROUTED record
    (U-verbs S-54 / §4.5, Phase 2) — the live-motivated half of what
    FW-133 leaves out (a true retraction, routed → pending, stays out of
    scope: 02 §2's freeze-at-routing pin forbids un-freezing substance).

    The OLD routing block is DISPLACED into ``history`` (``event:
    "routing"``, never destroyed — the same discipline ``reopen`` already
    gives ``resolution_note``), the new one is written, and BOTH
    host-side motions — retiring the OLD target's entry and compiling
    the NEW one — land in the SAME motion (RER2), through the shared
    retirement path (``_retirement_preflight``/``_retirement_host_phase``)
    so a reference-routed record's block drops exactly as
    ``graduate``/``supersede`` already do (RER6).

    Refuses (rc 1), each BEFORE any lock: the record is not ``routed``
    (``require_status``); the new destination resolves to the SAME file
    the record already targets — ``"already routed to X — nothing to
    change"`` (RER3, the idempotency refusal); ``--dest hook`` / ``--dest
    new-skill`` (RER4 — both are ``ONE_MOTION_UNROUTABLE``: rerouting
    INTO either is a fresh ``route`` decision on a fresh record, not a
    correction; rerouting AWAY FROM either is supported — the retirement
    half already exists for both). SK2 (S-107): rerouting INTO
    ``new-skill:<name>`` is admitted when ``<name>`` is a skill self-learn
    owns and is deployed (:func:`owned_skill_refusal`) -- the lesson moves
    into that skill's managed section and nothing is scaffolded.

    U3b (S-72, 2026-09-28): rerouting INTO a hook is admitted when the
    caller carries the hook's compile input (*hook_input* — the steward's
    or the overseer's re-decision through a reconsider case,
    `batch._dispatch_reroute`); the script is generated, validated and
    replayed exactly as for a fresh sheet-carried hook route
    (:func:`_prepare_sheet_hook`), and the host phase writes it. Without
    the compile input `--dest hook` stays refused. The checks before any
    lock are :func:`_reroute_plan`, which `batch.dry_run` previews too.

    S-102 (M5.1): the commit body ends with the attribution
    paragraph every other sheet-run verb already writes -- the delegated
    runner's ``execution`` trailers (``Case:``/``Sheet:``/``Item:``/``By:``)
    when the sheet runner passes them, else a ``By:`` line for *stamp_by*.
    A reroute used to carry neither, so a steward's or overseer's reroute
    read like a hand commit in the ledger, and the overseer's crash
    recovery (which proves a mutation by those trailers) could not see it.

    *stamp_by* is who RAN the verb (the CLI sets it, only from an agent
    shell); *by* is who CHOSE the destination, as on ``route`` -- the review
    UI sends ``--by analyst`` while a person clicks Re-route, so *by* never
    feeds the trailer."""
    home = Path(home)
    _by_trailer(by)  # a bad `by` refuses before any lock (the routing field)
    _by_trailer(stamp_by)  # likewise a bad `stamp_by`
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        plan = _reroute_plan(
            home, record_id, dest=dest, by=by, note=note,
            user_claude_md=user_claude_md, hook_input=hook_input,
            rules_paths=rules_paths, allow_empty_glob=allow_empty_glob,
            allow_unpathed=allow_unpathed,
        )
        path, record, bucket_dir = plan.path, plan.record, plan.bucket_dir
        old_routing, old_retire, warnings = plan.old_routing, plan.old_retire, plan.warnings
        destination, ref_name, spec = plan.destination, plan.ref_name, plan.spec
        hook_route = plan.hook_route

        by = by if by is not None else "human"
        # M-1 (U-verbs Phase 2 code gate r1): the commit subject used
        # to show the bare `destination` string, dropping any
        # qualifier (`claude-md:rules:<topic>`, `reference:<file>`) --
        # `_routing_dest_label` is the ONE place that vocabulary is
        # already spelled out (RER3's own same-destination refusal
        # message uses it for the OLD side; this is the NEW side).
        # `new-skill` reaches here only for a skill self-learn owns (SK2:
        # `_reroute_plan` refused every other name) and carries its name;
        # a `hook` (U3b, sheet-carried compile input) has no qualifier.
        message_target = _routing_dest_label(
            {
                "destination": destination,
                "reference_file": spec.ref_name if destination == "reference" else None,
                "variant": spec.variant,
                "rules_topic": spec.rules_topic,
                "new_skill": spec.new_skill if destination == "new-skill" else None,
            }
        )
        message = f"self-learn: reroute {record_id} → {message_target}"
        routed_at = _now_iso()

        with _ledger_write(home) as recovered, gitops.host_lock(spec.host_path, spec.mode):
            intents.announce_recovered(recovered)
            observed_hash = _observe_region_hash(spec)
            old_observed_hash = _observe_retirement_region(old_retire)

            touched = reroute_record(
                home,
                record_id,
                by=by,
                routed_at=routed_at,
                **{**_routing_fields(spec, hook_route), "destination": destination,
                   "reference_file": ref_name if destination == "reference" else None},
            )
            routed_record = Record.from_path(path)  # AS RESOLVED — routed_at now set

            # REC9: the compile record's SAME-commit prediction, same
            # shape route()'s own write leg uses — managed via the
            # generic helper, reference via the pure-transform predictor
            # (+ its pointer surface, when the scope carries one).
            receipt_retries: dict[Path, _CompileReceiptRetry] = {}
            if _region_kind_for(spec) == "managed":
                record_path = _write_compile_record_entry(
                    home, spec, observed_hash, by=message, warnings=warnings,
                    receipt_retries=receipt_retries,
                )
                if record_path is not None:
                    touched = touched + [record_path]
            elif spec.destination == "reference" and spec.refs_dir is not None:
                ref_path = reference_target_path(spec.refs_dir, spec.ref_name)
                if ref_path.name != FORBIDDEN_REFERENCE_BASENAME:
                    ref_observed = _observe_region_hash_at(ref_path, "reference")
                    ref_expected = _expected_reference_region(spec, routed_record, ref_path)
                    ref_record_path = _resync_region_entry(
                        home,
                        host_path=spec.host_path,
                        scope_kind=spec.scope_kind,
                        mode=spec.mode,
                        target=ref_path,
                        region_kind="reference",
                        expected=ref_expected,
                        observed_hash=ref_observed,
                        by=message,
                    )
                    if ref_record_path is not None:
                        touched = touched + [ref_record_path]
                    if spec.pointer_surface is not None:
                        ptr_observed = _observe_region_hash_at(spec.pointer_surface, "pointer")
                        ptr_expected = _expected_pointer_region(spec, ref_path)
                        ptr_record_path = _resync_region_entry(
                            home,
                            host_path=spec.host_path,
                            scope_kind=spec.scope_kind,
                            mode=spec.mode,
                            target=spec.pointer_surface,
                            region_kind="pointer",
                            expected=ptr_expected,
                            observed_hash=ptr_observed,
                            by=message,
                        )
                        if ptr_record_path is not None:
                            touched = touched + [ptr_record_path]

            # The OLD target's retirement, same-commit prediction — the
            # managed branch resyncs through the shared helper; the
            # reference branch through its own pure-transform predictor
            # (RER1/RER7).
            old_record_path = _write_retirement_compile_record(
                home, old_retire, old_observed_hash, by=message, skip_target=spec.target,
                warnings=warnings, receipt_retries=receipt_retries,
            )
            if old_record_path is not None:
                touched = touched + [old_record_path]
            elif old_retire.reference is not None:
                # Written AFTER the new target's entries above: when the
                # new target is a shelf behind the same pointer surface,
                # the old shelf's emptying and the new line land on one
                # region, and this entry holds what the two writes leave
                # (the host phase below runs them old-first).
                new_shelf = (
                    (spec, reference_target_path(spec.refs_dir, spec.ref_name))
                    if spec.destination == "reference" and spec.refs_dir is not None
                    else None
                )
                touched = touched + _shelf_retirement_records(
                    home, old_retire.reference, record_id, by=message, then_route=new_shelf
                )

            staged, sha = _commit_ledger(
                home, touched, message,
                _body_with_by_trailer(note, stamp_by, execution),
            )

            # M-1 (U-verbs Phase 2 code gate r1): `reroute` writes a
            # routing block via `ledger_ops.reroute_record` (its own
            # `set_routing` call) but, unlike `route`/`route_direct`,
            # never spooled a `route` event -- the AST guard
            # (test_route_observability.py, criterion 20) only walked
            # verbs.py, so it never saw `reroute_record`'s call in
            # ledger_ops.py either. Same placement pin as route()'s own
            # (criterion 19): immediately after the ledger commit
            # closes above, NOT at the end of the function, so a
            # host-phase failure below still leaves this event spooled
            # -- the ledger commit IS the routing (doc 13 §4.1).
            telemetry.spool_quiet(
                "route",
                record=record_id,
                destination=destination,
                scope=record.scope,
                by=by,
                variant=spec.variant,
            )

            post_notes: list[str] = []
            old_host_sha, old_host_repo = _retirement_host_phase(
                home,
                old_retire,
                record_id,
                note=note,
                message=message,
                warnings=warnings,
                post_notes=post_notes,
                skip_target=spec.target,
                user_push=not no_push,
                receipt_retries=receipt_retries,
            )
            host_note = note
            if hook_route is not None:
                snippet_block = f"settings.json snippet:\n{hook_route.snippet}"
                host_note = f"{note}\n\n{snippet_block}" if note else snippet_block
                assert spec.target is not None  # a hook spec always names its script
                post_notes += _hook_manual_steps(
                    hook_route.snippet, spec.target.name, record_id=record_id
                )
            compile_result, host_sha = _host_phase(
                home,
                spec,
                record_id,
                routed_record=routed_record,
                note=host_note,
                message=message,
                warnings=warnings,
                user_push=not no_push,
                receipt_retries=receipt_retries,
            )

        push = _push_ledger(home, no_push)
        host_push = None
        if not no_push and host_sha is not None and spec.mode == "git":
            host_push = gitops.push_if_remote(spec.host_path)
        if (
            not no_push
            and old_host_sha is not None
            and old_host_repo is not None
            and old_host_repo != spec.host_path
        ):
            gitops.push_if_remote(old_host_repo)
        return VerbResult(
            action="reroute",
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            compile_result=compile_result,
            sentinel_owned=hold.owned,
            warnings=warnings,
            post_notes=post_notes,
            host_commit_sha=host_sha,
            host_push=host_push,
            target=spec.target,
        )
    finally:
        hold.release()


def _covered_by_surface(covered_by: str) -> str:
    """S-71 §6: `retire`'s `covered_by` parse — moved here verbatim so the verb
    and `batch.dry_run` run the SAME checks, in the same order."""
    try:
        surface = records_mod.build_covered_by(covered_by)
    except records_mod.ValidationError as exc:
        raise SheetLineError(str(exc)) from exc
    return surface


def retire(
    home: Path | str,
    record_id: str,
    *,
    covered_by: str,
    note: str | None = None,
    by: str | None = None,
    no_push: bool = False,
    user_claude_md: Path | str | None = None,
    reconsider_case: str | None = None,
    execution: execution_evidence.ExecutionRef | None = None,
) -> VerbResult:
    """Retire a lesson: guidance already loaded elsewhere covers it, and
    *covered_by* NAMES that covering surface — ``<kind>:<name>``, *kind*
    one of :data:`self_learn.records.COVERAGE_KINDS`
    (``claude-md``/``skill-md``/``reference``/``output-style``), parsed
    and validated by :func:`self_learn.records.build_covered_by` (S-67 —
    "the same parser as the CLI" the UI's own surface field routes
    through). The stored ``superseded_by`` becomes
    ``covered_by:<kind>:<name>``, replacing the old bare literal
    ``"canon"`` new writes never produce again. Delegates to
    :func:`_retire_impl` — see its docstring for the mechanics (host
    cleanup, locking, the retirement compile record); this function only
    owns parsing *covered_by* and refusing an unknown kind or empty name
    BY NAME before any lock. The graduate alias was removed on 2026-10-24."""
    surface = _covered_by_surface(covered_by)
    return _retire_impl(
        home,
        record_id,
        superseded_by=surface,
        verb_word="retire",
        note=note,
        by=by,
        no_push=no_push,
        user_claude_md=user_claude_md,
        reconsider_case=reconsider_case,
        execution=execution,
    )




def _preflight_retire(
    home: Path,
    record_id: str,
    *,
    verb_word: str,
    note: str | None,
    by: str | None,
    reconsider_case: str | None,
) -> tuple[Path, Record, list[str]]:
    """S-71 §6: `retire`'s checks before any lock — moved here
    verbatim so the verb and `batch.dry_run` run the SAME checks, in the
    same order."""
    path = find_record_path(home, record_id)  # pending OR resolved
    _scan_or_refuse([path], note)
    _by_trailer(by)  # validates `by` before any lock/mutation
    _reconsider_case_check(home, reconsider_case, record_id)
    warnings = _orphaned_followup_warning(path, record_id)
    # FW-51: refuses BEFORE any lock/mutation, naming the record's actual
    # status, when it is already terminal (rejected, or already
    # superseded/retired) — the reject-then-retire inversion this unit
    # closes.
    try:
        _, record = require_status(
            home, record_id, RESOLVABLE_STATUSES, verb=verb_word
        )
    except LedgerOpsError as exc:
        raise VerbError(str(exc)) from exc
    return path, record, warnings


def _retire_impl(
    home: Path | str,
    record_id: str,
    *,
    superseded_by: str,
    verb_word: str,
    note: str | None = None,
    by: str | None = None,
    no_push: bool = False,
    user_claude_md: Path | str | None = None,
    reconsider_case: str | None = None,
    execution: execution_evidence.ExecutionRef | None = None,
) -> VerbResult:
    """Mechanics for :func:`retire` (02 §2/§4). The covering surface
    becomes `superseded_by`; `verb_word` supplies the commit subject,
    result action and refusal wording. Works on a routed record or a
    pending already-canon one (the bulk-acknowledge door). A ROUTED
    record's host presence is cleaned in the same motion — its
    managed-section entry drops (or its hook script is removed, M3-4)
    via the shared retirement host phase. It used to be metadata-only
    for doc targets ("drops at the next compile"), which stranded the
    line forever when the retired record was the target's LAST —
    recompile enumerates targets off routed records, so an all-retired
    target was never revisited (found live 2026-07-16).

    Fold r1 (F3): *by*, when given, rides the LEDGER commit's body as
    its own trailing ``By:`` paragraph -- the separate HOST-repo commit
    (`_retirement_host_phase`, a different repo entirely) keeps taking
    the raw *note*, unchanged.

    U5 (`reconsider_case`, default ``None``): ``RESOLVABLE_STATUSES``
    already admits ``routed`` unconditionally — the hand-weave retire
    above IS that path, no case ever needed. When a caller passes this
    anyway (``batch._dispatch``, uniformly, for every resolution verb a
    sheet item names), it is still validated
    (:func:`_reconsider_case_check`) before any lock: a sheet naming a
    bad case still refuses, even though retire's own admitted-status
    set does not change."""
    home = Path(home)
    path, record, warnings = _preflight_retire(
        home, record_id, verb_word=verb_word, note=note, by=by,
        reconsider_case=reconsider_case,
    )
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        # Pre-flight the host-side cleanup BEFORE the ledger commit
        # (doc-target recompile or M3-4 hook-script removal).
        retirement = _retirement_preflight(
            home,
            record,
            path.parent.parent,
            warnings,
            user_claude_md=user_claude_md,
        )
        # U-hostmode M-3 (code gate r1 fold, REC12c): one lock discipline,
        # no exceptions — same shape as supersede()'s fix. The host lock
        # opens HERE, before the region hash is observed, and stays open
        # through the host write (only the push sits outside).
        # `_retirement_host_phase` (via `_host_phase`/`_remove_hook_script`)
        # re-acquires the SAME lock internally — a re-entrant pass-through
        # (`gitops._held_locks`), never a self-deadlock. A record with no
        # host presence to retire (pending, reference-routed) takes no
        # host lock at all.
        if retirement.spec is not None:
            _retire_host_lock = gitops.host_lock(retirement.spec.host_path, retirement.spec.mode)
        elif retirement.removal is not None:
            _retire_host_lock = gitops.host_lock(retirement.removal[0], retirement.removal[3])
        elif retirement.reference is not None:
            _retire_host_lock = gitops.host_lock(
                retirement.reference[1].host_path, retirement.reference[1].mode
            )
        else:
            _retire_host_lock = contextlib.nullcontext()

        with _ledger_write(home) as recovered, _retire_host_lock:
            intents.announce_recovered(recovered)
            observed_hash = _observe_retirement_region(retirement)

            message = f"self-learn: {verb_word} {record_id}"
            touched = resolve_record(
                home,
                record_id,
                "superseded",
                superseded_by=superseded_by,
                note=note,
                verb=verb_word,
            )
            # U-hostmode REC1/REC9: the retired record's own doc-target
            # entry drops out of the compile at the host phase below — the
            # compile record must be kept in sync with that rewrite (see
            # `_write_retirement_compile_record`'s docstring for the bug
            # this closes), inside this SAME ledger commit.
            receipt_retries: dict[Path, _CompileReceiptRetry] = {}
            record_path = _write_retirement_compile_record(
                home, retirement, observed_hash, by=f"{verb_word} {record_id}",
                warnings=warnings, receipt_retries=receipt_retries,
            )
            if record_path is not None:
                touched = touched + [record_path]
            elif retirement.reference is not None:
                # U-verbs S-54 (RER6/RER7): same same-commit-prediction
                # shape as the managed branch above — `_write_retirement_
                # compile_record` only ever covers `retirement.spec`, so a
                # reference retirement's compile-record entries (the
                # shelf's, and its pointer's when the shelf empties) are
                # resynced here, predicted via the SAME pure transforms the
                # real removal (host phase, below) applies.
                touched = touched + _shelf_retirement_records(
                    home, retirement.reference, record_id, by=f"{verb_word} {record_id}"
                )
            elif retirement.removal is not None:
                # D-3 completion (code gate r1 fold, coordinator
                # ruling 2026-08-28): same shape as `supersede`'s
                # own hook-removal leg — `_write_retirement_compile_
                # record` only ever covers `retirement.spec` (a managed
                # drop); a hook-routed record's script disappearing
                # at the host phase below needs its record entry
                # predictively DELETED here too, or a stale WRITE
                # entry misreads the next legitimate route to this
                # same script path as `edited`.
                host_repo, script_abs, _rel, removal_mode = retirement.removal
                removal_record_path = _resync_region_entry(
                    home,
                    host_path=host_repo,
                    scope_kind=_hook_scope_kind(record),
                    mode=removal_mode,
                    target=script_abs,
                    region_kind="script",
                    expected=None,
                    observed_hash=None,
                    delete=True,
                    by=f"{verb_word} {record_id}",
                )
                if removal_record_path is not None:
                    touched = touched + [removal_record_path]
            staged, sha = _stage_and_commit(
                home, touched, message, _body_with_by_trailer(note, by, execution)
            )

            post_notes: list[str] = []
            host_sha, host_repo = _retirement_host_phase(
                home,
                retirement,
                record_id,
                note=note,
                message=message,
                warnings=warnings,
                post_notes=post_notes,
                user_push=not no_push,
                receipt_retries=receipt_retries,
            )

        push = _push_ledger(home, no_push)
        host_push = None
        if not no_push and host_sha is not None and host_repo is not None:
            host_push = gitops.push_if_remote(host_repo)
        return VerbResult(
            action=verb_word,
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
            warnings=warnings,
            post_notes=post_notes,
            host_commit_sha=host_sha,
            host_push=host_push,
        )
    finally:
        hold.release()


def _preflight_supersede(
    home: Path,
    old_id: str,
    new_id: str,
    *,
    note: str | None,
    by: str | None,
    reconsider_case: str | None,
) -> tuple[Path, Record, list[str]]:
    """S-71 §6: `supersede`'s checks before any lock — moved here verbatim so
    the verb and `batch.dry_run` run the SAME checks, in the same order."""
    if old_id == new_id:
        raise SheetLineError("a record cannot supersede itself")
    old_path = find_record_path(home, old_id)  # pending OR routed flavor
    new_path = find_record_path(home, new_id)  # the replacement must exist
    _scan_or_refuse([old_path], note)
    _by_trailer(by)  # validates `by` before any lock/mutation
    _reconsider_case_check(home, reconsider_case, old_id)
    warnings = _orphaned_followup_warning(old_path, old_id)
    # FW-51: status/cycle refusals — BEFORE any lock/mutation, naming the
    # record's actual status. Existence of both ids is already confirmed
    # above (a genuinely missing id stays LedgerOpsError/64, unwrapped —
    # test_replacement_must_exist pins this); from here the only failure
    # mode is a STATUS or CYCLE refusal, exit 1 like every other
    # resolution-verb refusal.
    try:
        _, old_record = require_status(
            home, old_id, RESOLVABLE_STATUSES, verb="supersede"
        )
        # S-71 fold: the replacement is a SECOND record this verb reads; a
        # file that does not read back refuses this item, naming the file
        # (`UnreadableRecord`, a LedgerOpsError, re-raised below as the
        # verb's VerbError with the typed error underneath).
        read_record_or_refuse(new_path)
        require_status(home, new_id, RESOLVABLE_STATUSES, verb="supersede")
        supersede_cycle_check(home, old_id, new_id)
    except LedgerOpsError as exc:
        raise VerbError(str(exc)) from exc
    return old_path, old_record, warnings


def supersede(
    home: Path | str,
    old_id: str,
    new_id: str,
    *,
    note: str | None = None,
    by: str | None = None,
    no_push: bool = False,
    user_claude_md: Path | str | None = None,
    reconsider_case: str | None = None,
    execution: execution_evidence.ExecutionRef | None = None,
) -> VerbResult:
    """Corrective supersession (08 §1 pin): mark ``old`` superseded by
    ``new`` (which must exist). Commit: ``self-learn: supersede lrn-old →
    lrn-new``. When the old record was ROUTED to a managed target this
    verb is canon-touching (doc 13 §4): its entry must drop, so after the
    ledger commit the host phase recompiles the target and commits the
    host. A pending old record stays a single ledger commit. A
    reference-routed old record's entry drops too (U-verbs S-54 —
    references are no longer append-only for their own lifetime).

    Fold r1 (F3): *by*, when given, rides the LEDGER commit's body as
    its own trailing ``By:`` paragraph -- the separate HOST-repo commits
    (`_host_phase`/`_remove_hook_script`/`_retire_reference_host_phase`,
    a different repo entirely) keep taking the raw *note*, unchanged.

    U5 (`reconsider_case`, default ``None``): same non-widening
    validation-only addition `graduate` gains, over ``old_id`` — see its
    docstring; ``RESOLVABLE_STATUSES`` already admits a routed
    ``old_id`` unconditionally."""
    home = Path(home)
    old_path, old_record, warnings = _preflight_supersede(
        home, old_id, new_id, note=note, by=by, reconsider_case=reconsider_case
    )
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        # (c) PRE-FLIGHT the recompile target when this drops a live entry
        # — or the hook script this retires (M3-4), or the references
        # block (U-verbs S-54, RER6). S-71 fold (2026-09-23): through the
        # shared `_retirement_preflight` — the same three branches, with
        # the same arguments, that this verb used to copy inline — so
        # `batch.dry_run`'s preview runs exactly what the verb runs.
        retirement = _retirement_preflight(
            home, old_record, old_path.parent.parent, warnings,
            user_claude_md=user_claude_md,
        )
        spec = retirement.spec
        removal = retirement.removal
        reference = retirement.reference

        # U-hostmode M-3 (code gate r1 fold, REC12c): one lock discipline,
        # no exceptions — the host lock opens HERE, before the region
        # hash is observed, and stays open through the host write, the
        # same shape route()/route_direct() use (only the push sits
        # outside). `_host_phase`/`_remove_hook_script` re-acquire the
        # SAME lock internally; `gitops._held_locks` makes that a
        # re-entrant pass-through, never a self-deadlock. A record with
        # no host presence to retire (pending, reference-routed) takes
        # no host lock at all.
        if spec is not None:
            _supersede_host_lock = gitops.host_lock(spec.host_path, spec.mode)
        elif removal is not None:
            _supersede_host_lock = gitops.host_lock(removal[0], removal[3])
        elif reference is not None:
            _supersede_host_lock = gitops.host_lock(reference[1].host_path, reference[1].mode)
        else:
            _supersede_host_lock = contextlib.nullcontext()

        with _ledger_write(home) as recovered, _supersede_host_lock:
            intents.announce_recovered(recovered)
            observed_hash = _observe_region_hash(spec) if spec is not None else None

            # (d) LEDGER phase (locked from the first mutation through the
            # commit — :func:`_ledger_write`).
            message = f"self-learn: supersede {old_id} → {new_id}"
            touched = supersede_record(home, old_id, new_id, note=note)
            receipt_retries: dict[Path, _CompileReceiptRetry] = {}
            # U-hostmode REC1/REC9: the superseded record's own doc-target
            # entry drops out of the compile at the host phase below — kept
            # in sync with that rewrite inside this SAME ledger commit (the
            # bug this closes: `_write_retirement_compile_record`'s
            # docstring).
            if spec is not None:
                record_path = _write_compile_record_entry(
                    home, spec, observed_hash, by=f"supersede {old_id} → {new_id}",
                    warnings=warnings, receipt_retries=receipt_retries,
                )
                if record_path is not None:
                    touched = touched + [record_path]
            elif reference is not None:
                # U-verbs S-54 (RER6/RER7): same same-commit prediction
                # shape as `graduate`'s reference leg — predicted via the
                # SAME pure transforms the real removal (host phase,
                # below) applies, the emptied shelf's pointer included.
                touched = touched + _shelf_retirement_records(
                    home, reference, old_id, by=f"supersede {old_id} → {new_id}"
                )
            elif removal is not None:
                # D-3 completion (code gate r1 fold, coordinator
                # ruling 2026-08-28): a hook-routed record's script
                # is about to disappear at the host phase below —
                # predictively DELETE its record entry in this SAME
                # ledger commit (same shape the `spec is not None`
                # branch above already uses for a managed drop; H-2
                # already tolerates the host phase lagging the
                # ledger — a failed removal there is the pre-existing
                # "stale, never lost" gap `recompile` repairs, which
                # now ALSO resyncs this exact key, see its hook-
                # removal-repair leg). A stale WRITE entry left
                # behind here would misread the next legitimate
                # write to this same script path as `edited`.
                host_repo, script_abs, _rel, removal_mode = removal
                removal_record_path = _resync_region_entry(
                    home,
                    host_path=host_repo,
                    scope_kind=_hook_scope_kind(old_record),
                    mode=removal_mode,
                    target=script_abs,
                    region_kind="script",
                    expected=None,
                    observed_hash=None,
                    delete=True,
                    by=f"supersede {old_id} → {new_id}",
                )
                if removal_record_path is not None:
                    touched = touched + [removal_record_path]
            staged, sha = _commit_ledger(
                home, touched, message, _body_with_by_trailer(note, by, execution)
            )

            # (e) HOST phase: recompile the target — the entry drops out. For
            # hooks: git rm the script in the host repo (M3-4 rollback pin)
            # and print the un-registration reminder.
            compile_result = None
            host_sha = None
            post_notes: list[str] = []
            if spec is not None:
                compile_result, host_sha = _host_phase(
                    home,
                    spec,
                    old_id,
                    routed_record=None,
                    note=note,
                    message=message,
                    warnings=warnings,
                    user_push=not no_push,
                    removal=True,
                    receipt_retries=receipt_retries,
                )
            elif removal is not None:
                host_sha = _remove_hook_script(
                    home, removal, old_id, note, warnings, post_notes
                )
            elif reference is not None:
                host_sha = _retire_reference_host_phase(
                    home, reference, old_id, note=note, warnings=warnings
                )

        # (f) push ledger, then host (both has_remote-guarded).
        push = None if no_push else gitops.push_pending(home)
        host_push = None
        host_repo = (
            spec.host_path if spec is not None
            else removal[0] if removal is not None
            else reference[1].host_path if reference is not None
            else None
        )
        if not no_push and host_sha is not None and host_repo is not None:
            host_push = gitops.push_if_remote(host_repo)
        return VerbResult(
            action="supersede",
            record_id=old_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            compile_result=compile_result,
            sentinel_owned=hold.owned,
            warnings=warnings,
            post_notes=post_notes,
            host_commit_sha=host_sha,
            host_push=host_push,
            target=spec.target if spec is not None else None,
        )
    finally:
        hold.release()


def _preflight_followup_done(
    home: Path,
    record_id: str,
    *,
    note: str | None,
) -> tuple[Path, Record]:
    """S-71 §6: `followup-done`'s checks before any lock — moved here verbatim
    so the verb and `batch.dry_run` run the SAME checks, in the same order."""
    path = find_record_path(home, record_id)
    _scan_or_refuse([path], note)
    # FW-51 M-3 (code gate r1): followup_done's own docstring already
    # said "Clear a ROUTED record's follow-up" — but nothing enforced
    # it. Measured: route with a follow_up -> graduate (status
    # superseded, follow_up SURVIVES the transition, graduate only
    # warns) -> followup_done still succeeded and committed, clearing a
    # follow-up open_followups() had already stopped calling "open".
    # Gated on STATUS here, same as every other resolution-adjacent
    # verb — the "no open follow-up" check below stays SECOND, since a
    # routed record can still legitimately have no follow_up at all.
    try:
        _, record = require_status(
            home, record_id, ROUTED_ONLY, verb="followup-done"
        )
    except LedgerOpsError as exc:
        raise VerbError(str(exc)) from exc
    if record.follow_up is None:
        raise SheetLineError(
            f"record {record_id} has no open follow-up — nothing to clear"
        )
    return path, record


def _followup_done_in_memory(record: Record, note: str | None) -> None:
    """What the verb changes in the lesson; shared with a sheet's preview."""
    try:
        record.complete_follow_up(done_note=note)
    except RecordError as exc:
        raise VerbError(str(exc)) from exc


def followup_done(
    home: Path | str,
    record_id: str,
    *,
    note: str | None = None,
    no_push: bool = False,
    by: str | None = None,
    execution: execution_evidence.ExecutionRef | None = None,
) -> VerbResult:
    """Clear a routed record's open follow-up (11 §2.5): move
    ``routing.follow_up`` to a dated ``follow_up_done`` block. Standard
    resolution-verb sequence; commit ``self-learn: follow-up done on
    lrn-…``; the note lands in ``follow_up_done.done_note`` + the commit
    body — ``resolution_note`` stays write-once and untouched (02 §2)."""
    home = Path(home)
    _by_trailer(by)  # S-102: validates before any lock is taken
    _preflight_followup_done(home, record_id, note=note)
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        message = f"self-learn: follow-up done on {record_id}"
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            path, record = _preflight_followup_done(home, record_id, note=note)
            _followup_done_in_memory(record, note)
            record.write(path)
            staged, sha = _stage_and_commit(
                home, [path], message,
                _body_with_by_trailer(note, by, execution),
            )
        push = _push_ledger(home, no_push)
        return VerbResult(
            action="followup-done",
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
        )
    finally:
        hold.release()


#: U3a (2026-09-27): the basis a dismissal records for a `fire` event,
#: which carries an outcome and no basis of its own -- the same label the
#: miner's legacy backfill gives a violated fire (`miner._FIRE_VIOLATED_BASIS`).
FIRE_SUSPECT_BASIS = "fire-suspected-violation"


def _suspect_event(home: Path, event_ref: str) -> dict | None:
    """The telemetry event a recurrence decision names by nonce: a
    `recurrence-suspect`, or -- U3a, 2026-09-27 -- a `fire` whose outcome
    is `suspected-violation` (the legacy `violated` reads as it). The
    steward receives unhandled suspected-violation fires as inputs and
    decides them with `confirm-recurrence` / `dismiss-suspect`; no new
    verb, and no `recurrence-suspect` is spooled for them (the miner's
    crossover stays removed). An occasion a hook said nothing about is
    also a steward input, whatever its outcome, so it can be dismissed."""
    for e in telemetry.read_events(home):
        if e.get("nonce") != event_ref:
            continue
        if e.get("kind") == "recurrence-suspect":
            return e
        if e.get("kind") == "fire" and (
            e.get("outcome") == "suspected-violation" or e.get("hook_silent") is True
        ):
            return e
    return None


def _preflight_confirm_recurrence(
    home: Path,
    record_id: str,
    *,
    event_ref: str,
    tolerate: bool,
    note: str | None,
) -> tuple[dict, Path, Record]:
    """S-71 §6: `confirm-recurrence`'s checks before any lock — moved here
    verbatim so the verb and `batch.dry_run` run the SAME checks, in the
    same order."""
    if tolerate and not note:
        raise SheetLineError(
            "--tolerate needs --note: 'the rule stays' without the why is "
            "exactly the dead-letter 11 §2.2 exists to prevent"
        )
    event = _suspect_event(home, event_ref)
    if event is None:
        raise SheetLineError(
            f"no recurrence-suspect event, and no fire with outcome "
            f"suspected-violation, with nonce {event_ref!r} in the "
            "tracked telemetry — flush first (`self-learn telemetry flush`) "
            "or check `self-learn report`"
        )
    if event.get("record") != record_id:
        raise SheetLineError(
            f"event {event_ref} was raised against {event.get('record')!r}, "
            f"not {record_id!r} — confirm it against the record it names"
        )
    if event.get("kind") == "fire" and event.get("outcome") != "suspected-violation":
        raise SheetLineError(
            f"event {event_ref} shows a hook that said nothing, not a broken rule: there is no "
            "recurrence to confirm — correct the hook, or set the event aside with dismiss-suspect"
        )
    path = find_record_path(home, record_id)
    _scan_or_refuse([path], note)
    try:
        _, record = require_status(
            home,
            record_id,
            ROUTED_ONLY,
            verb="confirm-recurrence",
            reason="recurrences confirm against LIVE routed coverage (11 §2.2)",
        )
    except LedgerOpsError as exc:
        raise VerbError(str(exc)) from exc
    if any(r.get("ref") == event_ref for r in record.recurrences):
        raise VerbError(
            f"event {event_ref} is already confirmed on {record_id} — "
            "double-confirming would overstate recurrence pressure, the "
            "exact signal this verb keeps honest (audit 2026-07-15)"
        )
    return event, path, record


def _confirm_recurrence_in_memory(
    record: Record, event: dict, event_ref: str, note: str | None
) -> None:
    """What the verb changes in the lesson; shared with a sheet's preview."""
    entry = {"ts": event.get("ts"), "origin": event.get("origin"), "ref": event_ref}
    if note is not None:
        entry["note"] = note
    try:
        record.append_recurrence(entry)
    except RecordError as exc:
        raise VerbError(str(exc)) from exc


def confirm_recurrence(
    home: Path | str,
    record_id: str,
    *,
    event_ref: str,
    tolerate: bool = False,
    note: str | None = None,
    no_push: bool = False,
    by: str | None = None,
    execution: execution_evidence.ExecutionRef | None = None,
) -> VerbResult:
    """Human confirmation of a recurrence suspect (11 §2.2/§2.5): append
    to the record's append-only ``recurrences:`` list, copying the minimal
    facts (ts, origin) OUT of the telemetry event named by ``event_ref``
    (the event's ``nonce``); the ref stays a courtesy pointer. Tolerate
    (``--tolerate --note "<why the rule stays>"``) records the why in
    ``recurrences[].note`` — NEVER ``resolution_note`` (write-once, 02 §2).
    Commit: ``self-learn: recurrence confirmed on lrn-…``."""
    home = Path(home)
    _by_trailer(by)  # S-102: validates before any lock is taken
    event, path, record = _preflight_confirm_recurrence(
        home, record_id, event_ref=event_ref, tolerate=tolerate, note=note
    )
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        _confirm_recurrence_in_memory(record, event, event_ref, note)
        message = f"self-learn: recurrence confirmed on {record_id}"
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            record.write(path)
            staged, sha = _stage_and_commit(
                home, [path], message,
                _body_with_by_trailer(note, by, execution),
            )
        push = _push_ledger(home, no_push)
        return VerbResult(
            action="confirm-recurrence",
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
        )
    finally:
        hold.release()


def _preflight_confirm_held(
    home: Path,
    record_id: str,
    *,
    note: str | None,
) -> tuple[Path, Record]:
    """S-71 §6: `confirm-held`'s checks before any lock — moved here verbatim
    so the verb and `batch.dry_run` run the SAME checks, in the same order."""
    path = find_record_path(home, record_id)
    _scan_or_refuse([path], note)
    try:
        _, record = require_status(
            home,
            record_id,
            ROUTED_ONLY,
            verb="confirm-held",
            reason="only live routed rules can be confirmed as holding",
        )
    except LedgerOpsError as exc:
        raise VerbError(str(exc)) from exc
    return path, record


def confirm_held(
    home: Path | str,
    record_id: str,
    *,
    note: str | None = None,
    key: str | None = None,
    no_push: bool = False,
    by: str | None = None,
    execution: execution_evidence.ExecutionRef | None = None,
) -> VerbResult:
    """A human observed the rule working (11 §2.2): write
    ``last_confirmed`` (today). Age-since-confirmation, not
    age-since-capture, is the staleness metric. Commit:
    ``self-learn: confirmed holding lrn-…``. A key identifies one observation:
    retries do not refresh its date or create another commit. Reads, key checks
    and writes share the ledger lock, so concurrent notes are preserved."""
    home = Path(home)
    _by_trailer(by)  # S-102: validates before any lock is taken
    _scan_or_refuse([], note)
    _validate_feedback_key(key)
    # Cheap refusals and acknowledged retries stay read-only. Repeat every
    # check under the lock before writing: this read is not a write snapshot.
    path = find_record_path(home, record_id)
    record = read_record_or_refuse(path)
    if key is not None and record.confirmation_has_key(key):
        return _feedback_already_applied(home, "confirm-held", record_id)
    _preflight_confirm_held(home, record_id, note=note)
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        message = f"self-learn: confirmed holding {record_id}"
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            # A completed observation remains completed after retirement or
            # supersession. Check its token before enforcing today's lifecycle.
            path = find_record_path(home, record_id)
            record = read_record_or_refuse(path)
            if key is not None and record.confirmation_has_key(key):
                return _feedback_already_applied(home, "confirm-held", record_id)
            path, record = _preflight_confirm_held(home, record_id, note=note)
            record.set_last_confirmed(_now_iso()[:10])
            if key is not None:
                record.append_confirmation_key(key)
            record.write(path)
            staged, sha = _stage_and_commit(
                home, [path], message,
                _body_with_by_trailer(note, by, execution),
            )
        push = _push_ledger(home, no_push)
        return VerbResult(
            action="confirm-held",
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
        )
    finally:
        hold.release()


# ------------------------------------------- premises (S-104)
#
# 02 §3a.10.7: the `premises` sheet verb writes a placed lesson's
# `premises` field (`premises.py`). `set` writes the whole list, `rebaseline`
# re-records named premises' values. Either way the RUNNER runs each probe
# once, now, and writes `baseline` and `decided_at` itself: a sheet never
# writes either, so a recorded value is always one code observed. A probe
# that cannot observe now (`unavailable`) cannot be a baseline, and the line
# is refused (`bad-line`): the writer fixes or drops the probe. One commit
# per line, under the commit lock. No CLI writer in this build: a sheet
# (the steward's, the overseer's or a person's `batch`) is the one way in.

#: The actions of the `premises` sheet verb (02 §3a.10.7). `set` and
#: `rebaseline` write the field (S-104); `restore-region`
#: (S-104) writes no premise: it puts the ledger's text of the
#: lesson's managed block back over a hand edit, with its own branch in
#: :func:`premises`.
PREMISES_ACTIONS = ("set", "rebaseline", "restore-region")
#: The keys of one premise that only the runner writes.
PREMISE_RUNNER_KEYS = frozenset({"baseline", "decided_at"})


def _premise_probe_env(home: Path) -> premises_mod.ProbeEnv:
    """The environment the verb's probes run in: this machine, and *home*
    as the ledger a ``ledger`` probe reads. The one seam tests replace (a
    fake command runner), so no test ever runs ``systemctl`` or ``pacman``.
    Fenced like the sweep (``premise_sweep.fenced_roots``): no probe reads
    the kept session copies (S-113)."""
    from . import premise_sweep  # late: premise_sweep imports this module

    return premises_mod.ProbeEnv(ledger_home=home, denied_roots=premise_sweep.fenced_roots(home))


def premises_line_problem(action: object, premises: object, ids: object) -> str | None:
    """What is wrong with the SHAPE of a ``premises`` line, or ``None``:
    the action, which of ``premises``/``ids`` it takes, and no runner-only
    key on an entry. :func:`batch.load_sheet` refuses the whole sheet on
    it (BAT1) and the verb refuses the line on it, from this one function.
    What an entry says (its claim, its probe) is
    :func:`premises.validate_premises`'s, at the verb."""
    if action not in PREMISES_ACTIONS:
        return f"`action` must be one of {list(PREMISES_ACTIONS)}, got {action!r}"
    if action == "restore-region":
        # S-104: it names no premise; the block is the lesson's.
        if premises is not None or ids is not None:
            return (
                "action restore-region takes neither `premises` nor `ids`: it puts the "
                "ledger's text of the lesson's managed block back over a hand edit"
            )
        return None
    if action == "set":
        if ids is not None:
            return "`ids` belongs to action rebaseline; action set writes the whole list in `premises`"
        if not isinstance(premises, list):
            return (
                "action set needs `premises`, a list (`[]` for a lesson that rests on no "
                "fact about the machine)"
            )
        for entry in premises:
            if isinstance(entry, dict):
                written = sorted(PREMISE_RUNNER_KEYS & set(entry))
                if written:
                    return (
                        f"premise {entry.get('id')!r} writes {written}: the runner records "
                        "those when it runs the probe, never a sheet"
                    )
        return None
    if premises is not None:
        return "`premises` belongs to action set; action rebaseline names premise ids in `ids`"
    if (
        not isinstance(ids, list) or not ids
        or not all(isinstance(pid, str) for pid in ids) or len(set(ids)) != len(ids)
    ):
        return "action rebaseline needs `ids`, a non-empty list of distinct premise ids (p1..p4)"
    return None


def _premise_observed(
    record_id: str, premise: dict, env: premises_mod.ProbeEnv
) -> dict:
    """Run *premise*'s probe once and return the ``baseline`` to record.
    An ``unavailable`` observation refuses the line (``bad-line``): a
    baseline is a value code saw, never a guess (`premises.make_baseline`)."""
    observation = premises_mod.observe(premise, env)
    if observation is None:  # a premise with no probe has no baseline
        raise SheetLineError(f"premises {record_id}: {premise.get('id')} has no probe to observe")
    try:
        return premises_mod.make_baseline(observation)
    except premises_mod.PremiseError:
        raise SheetLineError(
            f"premises {record_id}: the probe of {premise.get('id')} could not observe "
            f"anything now ({observation.reason}), so it cannot be a baseline; fix the "
            "probe or drop it with action set"
        ) from None


def _premise_summary(pid: object, old: object, new: dict) -> str:
    """One commit-body line: what a premise's recorded value was and is.
    Only the short, scan-clean ``shown`` values; never file text."""
    was = old.get("shown", "(not shown)") if isinstance(old, dict) else "(none)"
    now = new.get("shown", "(not shown)")
    return f"{pid}: was {was!r}, now {now!r} ({new.get('state')})"


def _false_claim_refusal(record_id: str, pid: object, baseline: dict) -> str:
    """Why a ``rebaseline`` of a premise whose claim is false now is refused
    (gate round 1 on c82e783, MINOR): a premise judged by its claim
    (``holds_if`` absent, present, equals or version) would be re-recorded
    as ``contradicts-claim``, and the lesson would stand on a premise that
    says its own claim is false, for good. Rewriting the claim, or dropping
    it, is ``set``'s job. A first value against the claim through ``set`` is
    still recorded, as 02 §3a.10.1 says: that is how a lesson already false
    is brought back to the steward."""
    seen = repr(baseline.get("shown")) if baseline.get("shown") is not None else "a value"
    return (
        f"premises {record_id}: {pid}'s claim is false now (its probe sees {seen}, which "
        "contradicts it), so a rebaseline would keep a false premise; rewrite the claim as "
        "what is true now, or drop it, with action set"
    )


def _preflight_premises(
    home: Path,
    record_id: str,
    *,
    action: object,
    premises: object,
    ids: object,
    because: str | None,
    note: str | None,
) -> tuple[Path, Record, list[dict], list[str]]:
    """`premises`' checks before any lock, shared with `batch.dry_run`
    (S-71 §6): the line's shape, the record's secret scan and the S-81
    hold (:func:`_scan_or_refuse`), its status, and the new list with every
    probe run once. Returns ``(path, record, new list, body lines)``.

    Probes are read-only by construction (`premises.py`), so running them
    here, in a preview as at apply time, changes nothing."""
    problem = premises_line_problem(action, premises, ids)
    if problem is not None:
        raise SheetLineError(f"premises {record_id}: {problem}")
    if action == "restore-region":
        # S-104: its checks are `_preflight_restore_region`'s,
        # which `premises` and `batch._preview_premises` call instead.
        raise SheetLineError(
            f"premises {record_id}: restore-region writes no premises; its checks are "
            "_preflight_restore_region's"
        )
    path = find_record_path(home, record_id)
    _scan_or_refuse([path], note, texts=(("because", because),))
    try:
        _, record = require_status(
            home, record_id, RESOLVABLE_STATUSES, verb="premises",
            reason="premises belong to a lesson that is pending, deferred or placed",
        )
    except LedgerOpsError as exc:
        raise VerbError(str(exc)) from exc
    env = _premise_probe_env(home)
    today = _now_iso()[:10]
    current = record.premises
    lines: list[str] = []
    if action == "set":
        try:
            entries = premises_mod.normalize_premises(premises, record_id=record_id)
        except premises_mod.PremiseError as exc:
            raise SheetLineError(f"premises {record_id}: {exc}") from None
        if not entries and current == []:
            raise SheetLineError(
                f"premises {record_id}: the lesson already records that it rests on no "
                "fact about the machine (`premises: []`); nothing to set"
            )
        old = {p.get("id"): p.get("baseline") for p in current or []}
        for entry in entries:
            entry["decided_at"] = today
            if entry.get("probe") is None:
                lines.append(f"{entry['id']}: no probe (written down, not checked by code)")
                continue
            entry["baseline"] = _premise_observed(record_id, entry, env)
            lines.append(_premise_summary(entry["id"], old.get(entry["id"]), entry["baseline"]))
        if not entries:
            lines.append("premises: [] (the lesson rests on no fact about the machine)")
        return path, record, entries, lines
    assert isinstance(ids, list)  # premises_line_problem
    if not current:
        raise SheetLineError(
            f"premises {record_id}: the lesson has no premises to rebaseline; write them "
            "with action set"
        )
    by_id = {str(p.get("id")): p for p in current}
    unknown = [pid for pid in ids if pid not in by_id]
    if unknown:
        raise SheetLineError(
            f"premises {record_id}: no premise {unknown} on the lesson (it has {sorted(by_id)})"
        )
    unprobed = [pid for pid in ids if by_id[pid].get("probe") is None]
    if unprobed:
        raise SheetLineError(
            f"premises {record_id}: {unprobed} has no probe, so it has no value to rebaseline"
        )
    for pid in ids:
        premise = by_id[pid]
        old_baseline = premise.get("baseline")
        premise["baseline"] = _premise_observed(record_id, premise, env)
        if premise["baseline"].get("state") == "contradicts-claim":
            raise SheetLineError(_false_claim_refusal(record_id, pid, premise["baseline"]))
        premise["decided_at"] = today
        lines.append(_premise_summary(pid, old_baseline, premise["baseline"]))
    return path, record, current, lines


def _premises_record_under_lock(
    home: Path, record_id: str, path: Path, before: Record
) -> Record:
    """The lesson as it stands NOW, read inside the commit lock, that the
    ``premises`` line writes onto (gate round 1 on c82e783, MINOR). The
    probes run before the lock (up to three, five seconds each), and a
    person's sheet or CLI write to the same record in that window used to be
    overwritten by the copy read before it. Now every other field keeps
    what that write left; only the ``premises`` field is this line's. When
    the ``premises`` field itself changed meanwhile, or the lesson left the
    statuses the verb accepts, the line is refused and writes nothing: its
    values were taken against a list that no longer stands."""
    current = read_record_or_refuse(path)
    if current.premises != before.premises:
        raise VerbError(
            f"premises {record_id}: the lesson's premises changed while its probes ran; "
            "nothing was written -- decide it again against the list as it stands now"
        )
    if current.status not in RESOLVABLE_STATUSES:
        raise VerbError(
            f"premises {record_id}: the lesson became {current.status!r} while its probes "
            "ran; nothing was written"
        )
    return current


def premises(
    home: Path | str,
    record_id: str,
    *,
    action: str,
    premises: list | None = None,
    ids: list | None = None,
    because: str | None = None,
    note: str | None = None,
    no_push: bool = False,
    execution: execution_evidence.ExecutionRef | None = None,
) -> VerbResult:
    """Write a lesson's ``premises`` (02 §3a.10.7; S-104).

    ``action: set`` replaces the whole list with *premises* (``[]`` records
    "rests on no fact about the machine"); ``action: rebaseline`` re-records
    the premises named in *ids*. The runner runs each probe once and writes
    ``baseline`` and ``decided_at`` itself; a first value that contradicts
    the claim is recorded as ``contradicts-claim`` (`premises.make_baseline`),
    which makes the lesson a ``premise-moved`` input the next night. Commit
    ``self-learn: premises <action> lrn-…``; the body carries *because*,
    *note* and each premise's old and new shown value.

    ``action: restore-region`` (S-104) is :func:`restore_region`."""
    home = Path(home)
    if action == "restore-region":
        problem = premises_line_problem(action, premises, ids)
        if problem is not None:
            raise SheetLineError(f"premises {record_id}: {problem}")
        return restore_region(
            home, record_id, because=because, note=note, no_push=no_push, execution=execution,
        )
    path, record, new_list, lines = _preflight_premises(
        home, record_id, action=action, premises=premises, ids=ids,
        because=because, note=note,
    )
    try:
        premises_mod.normalize_premises(new_list, record_id=record_id)
    except premises_mod.PremiseError as exc:
        raise SheetLineError(f"premises {record_id}: {exc}") from None
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        message = f"self-learn: premises {action} {record_id}"
        body = "\n\n".join(
            part.strip() for part in (because, note, "\n".join(lines)) if part and part.strip()
        )
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            current = _premises_record_under_lock(home, record_id, path, record)
            current.set_premises(new_list)
            current.write(path)
            staged, sha = _stage_and_commit(
                home, [path], message,
                _body_with_by_trailer(body or None, None, execution),
            )
        push = _push_ledger(home, no_push)
        return VerbResult(
            action="premises",
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
        )
    finally:
        hold.release()



# ------------------------------------------ managed blocks (S-104)
#
# 02 §3a.10.3 and §3a.10.7: a person's hand edit inside a placed lesson's
# managed block (the `@intact` placement premise). The steward decides it in
# one of two ways, each only on an `@intact` `premise-moved` input for that
# lesson (the runner's stage check, `steward._placement_decision_problem`)
# and only as the steward (`batch`):
#
# * FOLD the edit into the lesson: a `replace` line with `adopt_region:
#   true` (:func:`fold_region`). The replace compiles its new lesson over the
#   edited block, and its own ledger commit records the edited bytes as what
#   it was based on (REC9), so the edit becomes the lesson in one motion.
# * RESTORE the ledger's text: a `premises` line `action: restore-region`
#   (:func:`restore_region`).
#
# Both act only on the block the daily sweep confirmed: a block edited again
# since is a new input after two more sweeps (the whole-region rule's first
# condition, :func:`_require_confirmed_block`). A git host's block with
# uncommitted changes, and a plain host's file git tracks (S-80), are never
# written.


@dataclass(frozen=True)
class LessonRegion:
    """One placed lesson's managed block as it is now: where it is, what the
    compile record says of it (``verdict``: clean, stale, edited, missing,
    unknown or fresh), its bytes on disk (``observed``, ``None`` when the
    block is absent) and the block the compiler renders from the ledger now
    (``expected``, ``None`` when not asked for)."""

    record_id: str
    spec: TargetSpec
    key: str
    slug: str
    host_label: str
    verdict: str
    observed: bytes | None
    expected: bytes | None = None

    @property
    def observed_sha(self) -> str | None:
        return compiled.sha256_hex(self.observed) if self.observed is not None else None

    @property
    def target(self) -> Path:
        assert self.spec.target is not None  # `lesson_region` refuses a spec without one
        return self.spec.target


#: The destinations whose lessons sit in a managed block the compile record
#: tracks (:func:`_region_kind_for`): only these have an ``@intact``.
REGION_DESTINATIONS = ("claude-md", "skill-md")


def lesson_region(
    home: Path | str,
    record_id: str,
    *,
    user_claude_md: Path | str | None = None,
    render: bool = True,
) -> LessonRegion:
    """The managed block of the placed lesson *record_id*, resolved the way
    ``recompile`` resolves a routed record's target. Reads only. *render*
    also compiles the block the ledger would write now (``expected``).
    Refuses (:class:`SheetLineError`) a lesson that is not placed in a
    destination with a managed block."""
    home = Path(home)
    path = find_record_path(home, record_id)
    record = read_record_or_refuse(path)
    if record.status != "routed":
        raise SheetLineError(
            f"{record_id} is {record.status!r}, not placed: it has no managed block"
        )
    routing = record.routing or {}
    destination = routing.get("destination")
    if destination not in REGION_DESTINATIONS:
        raise SheetLineError(
            f"{record_id} sits in {destination!r}, which has no managed block self-learn "
            "tracks (only claude-md and skill-md lessons do)"
        )
    spec = _resolve_target(
        home, path.parent.parent, record.scope, str(destination), None,
        user_claude_md=user_claude_md, check_dirty=False,
        variant=routing.get("variant"), rules_topic=routing.get("rules_topic"),
    )
    region_kind = _region_kind_for(spec)
    if region_kind != "managed" or spec.target is None:
        raise SheetLineError(f"{record_id}: its target has no managed block")
    try:
        slug = host_slug(home, spec.host_path, scope_kind=spec.scope_kind)
        key = compiled.region_key(spec.host_path, spec.target, region_kind)
        entry = compiled.entry_for(compiled.load_record(home, slug), key, region=region_kind)
        observed = (
            compiled.region_bytes(spec.target.read_text(encoding="utf-8"), region_kind)
            if spec.target.is_file() else None
        )
    except HostsError as exc:
        raise _hosts_unreadable(exc) from exc
    except (compiled.CompiledRecordError, OSError, UnicodeDecodeError) as exc:
        raise VerbError(
            f"{record_id}: the managed block of {spec.target} cannot be read ({exc})"
        ) from exc
    verdict = compiled.verdict_for(
        entry, compiled.sha256_hex(observed) if observed is not None else None
    )
    expected = _expected_managed_region(home, spec) if render else None
    host_label = "(user scope — ~/.claude)" if spec.scope_kind == "user" else str(spec.host_path)
    return LessonRegion(record_id, spec, key, slug, host_label, verdict, observed, expected)


def _region_lines(data: bytes | None) -> list[str]:
    if data is None:
        return []
    return [line.rstrip() for line in data.decode("utf-8", errors="replace").splitlines()]


def edited_region_lines(region: LessonRegion) -> list[str]:
    """The lines of the block on disk that the ledger's rendering does not
    hold -- what a person wrote there -- in file order, blank lines left out.
    The whole-region rule's third condition asks the case to quote each one,
    so a person's words the re-render drops survive in the case. Needs a
    region read with ``render=True``; ``[]`` for a block that is gone."""
    if region.observed is None or region.expected is None:
        return []
    left = Counter(_region_lines(region.expected))
    out: list[str] = []
    for line in _region_lines(region.observed):
        if left[line] > 0:
            left[line] -= 1
            continue
        if line.strip():
            out.append(line)
    return out


def region_diff(region: LessonRegion, *, context: int = 1) -> list[str]:
    """The line diff from the block the ledger renders to the block on
    disk (``-`` the ledger's line, ``+`` the line on disk)."""
    return list(difflib.unified_diff(
        _region_lines(region.expected), _region_lines(region.observed),
        "the ledger's text", "the block on disk", n=context, lineterm="",
    ))


def _require_confirmed_block(home: Path, region: LessonRegion, *, verb: str) -> None:
    """The whole-region rule's first condition (02 §3a.10.7): a fold or a
    restore acts only on the hand-edited (or missing) block the daily sweep
    confirmed -- the very block the steward's input showed. A block whose
    verdict no longer fails (an earlier line of the same case already put
    it right) passes: nothing a person wrote is undecided on disk."""
    from . import premise_sweep  # late: premise_sweep imports this module

    want = premises_mod.intact_value_sha(region.verdict, region.observed_sha)
    if want is None:
        return
    if want not in premise_sweep.confirmed_intact_values(home, region.target):
        raise SheetLineError(
            f"{verb} {region.record_id}: the managed block of {region.target} is not the one "
            "the daily check confirmed (it was edited again since, or the check has not seen "
            "this state on two checks running); a newer edit is decided on its own input"
        )


def _refuse_block_write(region: LessonRegion, *, verb: str) -> None:
    """A fold or a restore writes the whole block, so it is refused where a
    write is: a git host's target with uncommitted changes (a person's work
    in progress), and a plain host's file git tracks (S-80)."""
    spec = region.spec
    if spec.mode == "git":
        if region.target.is_file() and gitops.paths_dirty(spec.host_path, region.target):
            raise SheetLineError(
                f"{verb} {region.record_id}: {region.target} has uncommitted changes in its git "
                "host, and a person's work in progress is never overwritten; park it"
            )
        return
    _refuse_unsafe_plain_write(spec)


def _preflight_fold(
    home: Path,
    record_id: str,
    *,
    also: object = None,
    to: object = None,
    dest: object = None,
    rules_paths: object = None,
    user_claude_md: Path | str | None = None,
) -> LessonRegion:
    """The checks of a ``replace`` line with ``adopt_region: true`` before
    any lock, shared with ``batch.dry_run``: the fold keeps the lesson where
    it sits (no ``also``, ``to``, ``dest`` or ``rules_paths``); the lesson is
    placed in a managed block the compile record tracks; an edited block is
    writable and is the one the daily check confirmed. A block that is gone
    has no edit to fold. Reads only."""
    if also or to is not None or dest is not None or rules_paths is not None:
        raise SheetLineError(
            f"replace {record_id}: adopt_region folds a hand edit into the lesson where it "
            "sits; it takes no also, to, dest or rules_paths"
        )
    try:
        require_status(
            home, record_id, ROUTED_ONLY, verb="replace",
            reason="adopt_region folds a hand edit into a placed lesson's managed block",
        )
    except LedgerOpsError as exc:
        raise VerbError(str(exc)) from exc
    region = lesson_region(home, record_id, user_claude_md=user_claude_md, render=False)
    if region.verdict == "missing":
        raise SheetLineError(
            f"replace {record_id}: the managed block of {region.target} is gone, so there is "
            "no edit to fold; put it back with a `premises` line `action: restore-region`, "
            "or retire or move the lesson"
        )
    if region.verdict in ("unknown", "fresh"):
        raise SheetLineError(
            f"replace {record_id}: the compile record has no entry for {region.key}, so "
            "nothing says what self-learn wrote there and no hand edit can be told apart"
        )
    if region.verdict == "edited":
        _refuse_block_write(region, verb="replace")
        _require_confirmed_block(home, region, verb="replace")
    return region


@contextlib.contextmanager
def fold_region(
    home: Path | str,
    record_id: str,
    *,
    also: object = None,
    to: object = None,
    dest: object = None,
    rules_paths: object = None,
    user_claude_md: Path | str | None = None,
) -> Iterator[LessonRegion]:
    """S-104 (02 §3a.10.7, folding a hand edit into the
    lesson): wraps the ``replace`` of a line with ``adopt_region: true``
    (``batch`` wraps the verb and its preview alike). It runs
    :func:`_preflight_fold`, then, while the block is ``edited``, approves
    exactly those bytes for the wrapped call
    (:data:`_APPROVED_EDITED_REGIONS`): the replace's pre-flight lets the
    block through, and the replace writes the new lesson's line over it,
    recording the edited bytes as what the write was based on. The S-83
    adopt and the compile thus land in the replace's own ledger commit and
    host write, never as a separate adopt that a refusal could leave behind
    accepting the edit with the lesson unchanged. A block that is ``clean``
    or ``stale`` (an earlier line of the same case put it right) needs no
    approval, and the replace runs as any other."""
    home = Path(home)
    region = _preflight_fold(
        home, record_id, also=also, to=to, dest=dest, rules_paths=rules_paths,
        user_claude_md=user_claude_md,
    )
    sha = region.observed_sha
    if region.verdict != "edited" or sha is None:
        yield region
        return
    token = _APPROVED_EDITED_REGIONS.set(_APPROVED_EDITED_REGIONS.get() | {(region.key, sha)})
    try:
        yield region
    finally:
        _APPROVED_EDITED_REGIONS.reset(token)


def region_restored(
    home: Path | str, record_id: str, *, user_claude_md: Path | str | None = None
) -> bool:
    """Whether a ``restore-region`` line is already applied: the lesson's
    block is ``clean`` and holds exactly what the ledger renders now. Reads
    only; anything it cannot read is "not applied" (the verb then refuses
    by name)."""
    try:
        region = lesson_region(home, record_id, user_claude_md=user_claude_md)
    except (VerbError, LedgerOpsError, CompileError, HostsError, OSError):
        return False
    return region.verdict == "clean" and region.observed == region.expected


def _preflight_restore_region(
    home: Path,
    record_id: str,
    *,
    because: str | None,
    note: str | None,
    user_claude_md: Path | str | None = None,
) -> LessonRegion:
    """``restore-region``'s checks before any lock, shared with
    ``batch.dry_run``: the line's text is scan-clean, the lesson is placed
    in a managed block the compile record tracks and the overseer does not
    hold it, the block differs from the ledger's text, it may be written,
    and an edited or missing block is the one the daily check confirmed.
    Reads only."""
    path = find_record_path(home, record_id)
    _scan_or_refuse([path], note, texts=(("because", because),))
    try:
        require_status(
            home, record_id, ROUTED_ONLY, verb="premises",
            reason="restore-region puts back the managed block of a placed lesson",
        )
    except LedgerOpsError as exc:
        raise VerbError(str(exc)) from exc
    region = lesson_region(home, record_id, user_claude_md=user_claude_md)
    if region.verdict in ("unknown", "fresh"):
        raise SheetLineError(
            f"premises {record_id}: the compile record has no entry for {region.key}, so "
            "nothing says what self-learn wrote there; restore-region does not guess"
        )
    if region.verdict == "clean" and region.observed == region.expected:
        raise VerbError(
            f"premises {record_id}: the managed block of {region.target} already holds the "
            "ledger's text -- nothing to restore"
        )
    _refuse_block_write(region, verb="premises")
    _require_confirmed_block(home, region, verb="premises")
    return region


def restore_region(
    home: Path | str,
    record_id: str,
    *,
    because: str | None = None,
    note: str | None = None,
    no_push: bool = False,
    execution: execution_evidence.ExecutionRef | None = None,
    user_claude_md: Path | str | None = None,
) -> VerbResult:
    """``premises`` ``action: restore-region`` (S-104, 02
    §3a.10.7): the ledger's text wins over a hand edit in the lesson's
    managed block. One lock span, the shape every route has (REC9): the
    block is read again under the ledger lock (a block changed since the
    checks refuses the line), the compile-record entry is written with the
    ledger's rendering as ``sha256`` and the block on disk as
    ``based_on_sha256`` (this is the S-83 adopt of that one region key and
    the decision to overwrite it, in one entry), the ledger commit lands
    (``self-learn: premises restore-region lrn-…``; its body names the
    block and the hash it replaced), then the host write renders that one
    target from the ledger. A crash before the host write leaves a
    ``stale`` block, which any recompile finishes; it is never read as a
    new hand edit. The edited words themselves are not lost: the case that
    decided this quotes them (the whole-region rule's third condition)."""
    home = Path(home)
    region = _preflight_restore_region(
        home, record_id, because=because, note=note, user_claude_md=user_claude_md,
    )
    spec = region.spec
    message = f"{RESTORE_REGION_SUBJECT}{record_id}"
    # 12 hex characters: a full digest would trip the secret scan's hex rule.
    replaced = (
        f"its sha256 began {region.observed_sha[:12]}" if region.observed_sha
        else "the block was gone"
    )
    body = "\n\n".join(
        part.strip() for part in (
            because, note,
            f"Put the ledger's text back in the managed block {region.key} "
            f"(it was {region.verdict}; {replaced}).",
        ) if part and part.strip()
    )
    warnings: list[str] = []
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            now = lesson_region(home, record_id, user_claude_md=user_claude_md, render=False)
            if now.observed != region.observed:
                raise SheetLineError(
                    f"premises {record_id}: the managed block of {region.target} changed while "
                    "this line was being checked; a newer edit is decided on its own input"
                )
            record_path = _write_compile_record_entry(
                home, spec, now.observed_sha, by=f"premises restore-region {record_id}",
                predict_removal=False,
                warnings=warnings,
            )
            if record_path is None:
                raise VerbError(
                    f"premises {record_id}: the ledger's text of {region.key} could not be "
                    "rendered, so nothing was restored"
                )
            staged, sha = _commit_ledger(
                home, [record_path], message, _body_with_by_trailer(body, None, execution),
            )
            _host_phase(
                home, spec, record_id, routed_record=None, note=body, message=message,
                warnings=warnings, user_push=not no_push,
            )
        push = _push_ledger(home, no_push)
        return VerbResult(
            action="premises",
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
            warnings=warnings,
        )
    finally:
        hold.release()


#: U-dismiss §5: the closed ``--why`` enum for ``dismiss-suspect`` — the
#: analyst's x-axis (``basis × why`` contingency table, §2.4/§5 of the
#: spec). argparse ``choices=`` enforces this at the CLI layer (exit 2,
#: before anything is read); the record-layer validator
#: (``records._validate_dismissal``) requires only that ``why`` be
#: non-empty text, so a record written under an older/smaller enum never
#: retroactively fails validation if this list grows (the ``_BASIS_LABELS``
#: lesson, ``ui/models.py:858-863``, applied to the reason side).
DISMISS_REASONS = (
    "rule-followed",
    "unrelated",
    "duplicate",
    "misattributed",
    "other",
)


def _preflight_dismiss_suspect(
    home: Path,
    record_id: str,
    *,
    event_ref: str,
    note: str | None,
    why: str | None = None,
) -> tuple[dict, Path, Record]:
    """S-71 §6: `dismiss-suspect`'s checks before any lock — moved here
    verbatim so the verb and `batch.dry_run` run the SAME checks, in the
    same order. ``why`` is written into the record beside the note, so it
    is secret-scanned with it (2026-09-26, N6); like the note, no bypass."""
    event = _suspect_event(home, event_ref)
    if event is None:
        raise SheetLineError(
            f"no recurrence-suspect event, and no fire with outcome "
            f"suspected-violation, with nonce {event_ref!r} in the "
            "tracked telemetry — flush first (`self-learn telemetry flush`) "
            "or check `self-learn report`"
        )
    if event.get("record") != record_id:
        raise SheetLineError(
            f"event {event_ref} was raised against {event.get('record')!r}, "
            f"not {record_id!r} — dismiss it against the record it names"
        )
    path = find_record_path(home, record_id)
    _scan_or_refuse([path], note, texts=(("--why", why),))
    try:
        _, record = require_status(
            home,
            record_id,
            ROUTED_ONLY,
            verb="dismiss-suspect",
            reason="suspects only exist against LIVE routed coverage (11 §2.2)",
        )
    except LedgerOpsError as exc:
        raise VerbError(str(exc)) from exc
    if any(r.get("ref") == event_ref for r in record.recurrences):
        raise SheetLineError(
            f"event {event_ref} is already confirmed on {record_id} — "
            "cannot dismiss a suspect that was confirmed as a real "
            "recurrence"
        )
    if any(d.get("ref") == event_ref for d in record.dismissed_suspects):
        raise VerbError(
            f"event {event_ref} is already dismissed on {record_id}"
        )
    return event, path, record


def _dismiss_suspect_in_memory(
    record: Record, event: dict, event_ref: str, why: str | None, note: str | None
) -> None:
    """What the verb changes in the lesson; shared with a sheet's preview."""
    entry = {
        "ref": event_ref,
        "ts": event.get("ts"),
        "why": why,
        "origin": event.get("origin"),
        "basis": event.get("basis")
        or (None if event.get("kind") != "fire"
            else FIRE_SUSPECT_BASIS if event.get("outcome") == "suspected-violation"
            else HOOK_SILENT_BASIS),
        "dismissed_at": _now_iso()[:10],
    }
    if note is not None:
        entry["note"] = note
    try:
        record.append_dismissed_suspect(entry)
    except RecordError as exc:
        raise VerbError(str(exc)) from exc


def dismiss_suspect(
    home: Path | str,
    record_id: str,
    *,
    event_ref: str,
    why: str,
    note: str | None = None,
    no_push: bool = False,
    by: str | None = None,
    execution: execution_evidence.ExecutionRef | None = None,
) -> VerbResult:
    """The third door out of ``recurrence_suspects`` (11 §2.2, U-dismiss
    §1): a human judged a recurrence-suspect telemetry claim to be a
    matcher false-positive, not a recurrence. Append to the record's
    append-only ``dismissed_suspects:`` list, copying the minimal facts
    (ts, origin, basis) OUT of the telemetry event named by ``event_ref``
    (the event's ``nonce``) — unlike ``recurrences[]``, ``ref`` is
    REQUIRED here (§4.3): without the nonce the entry clears nothing and
    means nothing. The suspect event itself is never touched — append-only
    telemetry, preserved as analyst fuel. Commit:
    ``self-learn: suspect dismissed on lrn-…``."""
    home = Path(home)
    _by_trailer(by)  # S-102: validates before any lock is taken
    event, path, record = _preflight_dismiss_suspect(
        home, record_id, event_ref=event_ref, note=note, why=why
    )
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        _dismiss_suspect_in_memory(record, event, event_ref, why, note)
        message = f"self-learn: suspect dismissed on {record_id}"
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            record.write(path)
            staged, sha = _stage_and_commit(
                home, [path], message,
                _body_with_by_trailer(note, by, execution),
            )
        push = _push_ledger(home, no_push)
        return VerbResult(
            action="dismiss-suspect",
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
        )
    finally:
        hold.release()


def _preflight_link_contradicts(
    home: Path,
    record_id: str,
    target: str,
    *,
    note: str | None,
) -> tuple[Path, Record]:
    """S-71 §6: `link-contradicts`'s checks before any lock — moved here
    verbatim so the verb and `batch.dry_run` run the SAME checks, in the
    same order."""
    if target == record_id:
        raise SheetLineError("a record cannot contradict itself")
    if RECORD_ID_RE.match(target):
        try:
            find_record_path(home, target)  # record-id targets must exist
        except ledger_ops.RecordNotFound as exc:
            # S-71: the TARGET not existing is the line's own mistake, not
            # the lesson moving on — same message, same exit code (64).
            raise ledger_ops.SheetLineRefusal(str(exc)) from exc
    path = find_record_path(home, record_id)
    _scan_or_refuse([path], note)
    if secret_scan(target):
        raise SecretRefusal(
            "secret scan hit in the contradicts target — refusing (P2-7)",
            secret_scan(target),
            where="item",
        )
    record = current_record(path)
    return path, record


def _link_contradicts_in_memory(record: Record, target: str) -> None:
    """What the verb changes in the lesson; shared with a sheet's preview."""
    try:
        record.append_contradicts(target)
    except RecordError as exc:
        raise VerbError(str(exc)) from exc


def link_contradicts(
    home: Path | str,
    record_id: str,
    target: str,
    *,
    note: str | None = None,
    no_push: bool = False,
    by: str | None = None,
    execution: execution_evidence.ExecutionRef | None = None,
) -> VerbResult:
    """First-class contradiction edge (11 §2.4): append ``target`` (a
    record id or canon anchor) to ``links.contradicts``. Commit:
    ``self-learn: link lrn-… contradicts <target>``."""
    home = Path(home)
    _by_trailer(by)  # S-102: validates before any lock is taken
    _preflight_link_contradicts(home, record_id, target, note=note)
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        message = f"self-learn: link {record_id} contradicts {target}"
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            path, record = _preflight_link_contradicts(home, record_id, target, note=note)
            _link_contradicts_in_memory(record, target)
            record.write(path)
            staged, sha = _stage_and_commit(
                home, [path], message,
                _body_with_by_trailer(note, by, execution),
            )
        push = _push_ledger(home, no_push)
        return VerbResult(
            action="link-contradicts",
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
        )
    finally:
        hold.release()


@dataclass(frozen=True)
class PushReport:
    """What ``self-learn push`` published, per repo (ledger first, then
    every registered host that had unpushed commits)."""

    entries: list[tuple[Path, gitops.PushResult]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(r.ok for _repo, r in self.entries)

    @property
    def retried(self) -> bool:
        return any(r.retried for _repo, r in self.entries)

    @property
    def exit_code(self) -> int:
        for _repo, r in self.entries:
            if not r.ok:
                return r.exit_code
        return 0


def push_pending(home: Path | str) -> PushReport:
    """The bare ``self-learn push`` verb: publish pending local commits
    with the pinned retry — for the LEDGER **and every registered host**
    (audit 2026-07-16 MAJOR 4: a failed HOST push had no retry path at
    all; ``push`` was ledger-only, so the one command the failure message
    names — "run `self-learn push`" — could not actually republish the
    canon commit it was talking about).

    Hosts with nothing unpushed are skipped silently; a host whose repo is
    unsound (moved away, hand-edited entry) is skipped LOUDLY rather than
    failing the ledger push — publishing truth must not hinge on a broken
    canon host. Read-only w.r.t. records — no sentinel, no heartbeat (it
    mutates nothing the watcher could race)."""
    home = Path(home)
    entries: list[tuple[Path, gitops.PushResult]] = [
        (home, gitops.push_pending(home))
    ]

    try:
        hosts = load_hosts(home)
    except HostsError as exc:
        print(f"self-learn push: hosts.yaml unreadable ({exc})", file=sys.stderr)
        return PushReport(entries)

    seen: set[Path] = {home.resolve()}
    candidates = [(hosts.skills_root, "skills-root")] + [
        (p, "project") for p in hosts.projects
    ]
    for raw, kind in candidates:
        if raw is None:
            continue
        problem = None
        try:
            repo = validate_host_path(home, raw, kind)
        except HostsError as exc:
            problem = str(exc)
            repo = Path(raw).expanduser()
        if problem is not None:
            print(f"self-learn push: skipping {repo} — {problem}", file=sys.stderr)
            continue
        # U-hostmode M-5 (code gate r1 fold, PLAIN10): a plain host has no
        # `git status` to consult at all — `unpushed_commits` is a raw
        # git subprocess, so calling it against a plain host's directory
        # would either misfire against whatever repo happens to be an
        # ancestor of it, or fail outright. Skip SILENTLY (never a print
        # — a plain host publishing nothing to push is the expected,
        # every-run state, not an anomaly worth a line) and never touch
        # `unpushed_commits` for it. S-82: the mode is THIS
        # registration's, and a plain registration is skipped before the
        # repo counts as seen, so a repo registered twice (a git skills
        # root, a plain project) is pushed through its git registration
        # whichever order the two are listed in.
        if host_mode(home, repo, registration=kind) == "plain":
            continue
        if repo in seen:
            continue
        seen.add(repo)
        if gitops.unpushed_commits(repo):
            entries.append((repo, gitops.push_if_remote(repo)))
    return PushReport(entries)


def ledger_head(home: Path | str) -> str | None:
    """The ledger's ``HEAD`` before a delegated run, or None when it cannot
    be read (a fresh ledger with no commit yet) — :func:`publish_after_run`
    then publishes nothing rather than guessing."""
    try:
        return gitops.head_sha(Path(home))
    except Exception:
        return None


def publish_after_run(home: Path | str, head_before: str | None) -> PushReport | None:
    """Doc 13 §5 (H-5) for the steward and the overseer: a delegated run
    publishes what it committed, once, when it ends — however it ends
    (complete, partial, failed attempt, or an exception). Each write inside
    the run keeps ``no_push=True``; this is the one push per run.

    Returns None when there is nothing to publish: the ledger ``HEAD`` did
    not move during the run, or every commit is already on the remote (the
    overseer's completed path has pushed by then). Otherwise the result of
    the bare ``self-learn push`` verb, which also publishes any host the
    run's routes committed into."""
    home = Path(home)
    after = ledger_head(home)
    if head_before is None or after is None or after == head_before:
        return None
    if not gitops.unpushed_commits(home):
        return None
    return push_pending(home)


# --------------------------------------------------------------- recompile


@dataclass(frozen=True)
class RecompileEntry:
    """One managed target's recompile outcome."""

    target: Path
    changed: bool
    commit_sha: str | None = None
    skipped: str | None = None  # why the target was left alone


@dataclass
class RecompileResult:
    entries: list[RecompileEntry] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    #: S-83: the run was a ``--adopt`` run -- only the named regions were
    #: re-recorded; nothing was rendered, committed in a host, or pushed to
    #: one. In such a run every ``changed`` entry is an adopt commit.
    adopt_only: bool = False
    #: S-83: the ledger push after an adopt run's commit(s), as any
    #: single-commit verb pushes; None under ``no_push``, when nothing was
    #: committed, and on every ordinary recompile (which pushes hosts only).
    ledger_push: gitops.PushResult | None = None
    #: L6 (2026-10-31): retired lessons skipped because the target they once
    #: compiled into is gone from disk -- an unregistered project host whose
    #: recorded path no longer exists, or a skill whose folder is gone
    #: (:func:`_retired_target_gone`). Counted, never warned: there is no
    #: line left anywhere to take out.
    gone: list[str] = field(default_factory=list)
    #: S-133: the hooks this run brought up to date (record ids): warning
    #: hooks whose stored bytes were not what the current compiler produces,
    #: and deny guards that held the older blank-input test (UI-B10).
    #: :func:`split_hooks` tells them apart.
    hooks_regenerated: list[str] = field(default_factory=list)
    #: S-133 gate r1 F2: hooks regenerated in the ledger whose host write did
    #: not land this run (record id -> why); the next run places them.
    hooks_pending: dict[str, str] = field(default_factory=dict)
    #: Gate r2 G2: recorded pending hooks this run placed (record ids).
    hooks_placed: list[str] = field(default_factory=list)
    #: Suite-fix gate r1 MINOR-2: the outdated hooks this run left,
    #: record id -> why (every refusal of :func:`refresh_warn_hooks`, at plan
    #: or at commit), so the maintenance job names each one.
    hooks_refused: dict[str, str] = field(default_factory=dict)
    #: Suite-fix gate r1 MINOR-3: hook-routed lessons whose placed file did
    #: not hold the stored bytes and which this run's hook re-apply wrote
    #: (H-2's repair), other than the ones in ``hooks_regenerated`` and
    #: ``hooks_placed``: a missing or changed file.
    hooks_reapplied: list[str] = field(default_factory=list)

    @property
    def committed(self) -> int:
        return sum(1 for e in self.entries if e.commit_sha is not None)


def _retired_target_gone(
    home: Path, bucket_dir: Path, record: Record, destination: str
) -> bool:
    """L6 (13 §4 item 2, amended 2026-10-31): True when the target a RETIRED
    lesson once compiled into cannot exist on disk any more, so a recompile
    has no line to take out of it:

    - a ``project`` lesson (``claude-md``, any variant): its host is not a
      registered project AND the bucket's recorded path no longer exists
      (a registered host whose path vanished is a broken registration that
      still warns: ``host rebind`` repairs it);
    - a ``skill-md`` lesson: the skills root is registered and on disk, and
      no ``plugins/*/skills/<name>`` folder exists under it;
    - a ``new-skill`` lesson: the skills root is registered and on disk, and
      its ``plugins/<name>`` folder does not exist.

    Anything this cannot read answers False, so the old warning stands."""
    try:
        if record.scope == "project":
            if destination != "claude-md":
                return False
            path = bucket_project_path(bucket_dir)
            if path is None or Path(path).expanduser().exists():
                return False
            return not is_project_host(load_hosts(home), path)
        if destination == "skill-md" and (bucket_dir / "meta.yaml").exists():
            skill = project_skills.read(bucket_dir / "meta.yaml")
            return project_skills.dormant(bucket_dir / "meta.yaml", skill)
        if destination not in ("skill-md", "new-skill"):
            return False
        root = load_hosts(home).skills_root
        if root is None or not Path(root).is_dir():
            return False
        if destination == "skill-md":
            if not record.scope.startswith("skill:"):
                return False
            name = record.scope.partition(":")[2]
            return not any(p.is_dir() for p in Path(root).glob(f"plugins/*/skills/{name}"))
        name = (record.routing or {}).get("new_skill")
        if not isinstance(name, str) or not name or "/" in name:
            return False
        return not (Path(root) / "plugins" / name).exists()
    except (HostsError, OSError, ValueError, RecordError, gitops.GitOpsError):
        return False


def recompile_refusals(result: RecompileResult, record_id: str) -> list[str]:
    """What stops a ``recompile(..., only_records=[record_id])`` from
    establishing that record's host result (sweep 2, R2): every skipped
    target (``"<target>: <reason>"``), then every warning that names the
    record itself -- its target could not be resolved, or its own file
    could not be read -- so an empty narrowed run is never read as
    ``applied`` just because nothing was attempted."""
    refused = [f"{e.target}: {e.skipped}" for e in result.entries if e.skipped]
    refused += [
        w for w in result.warnings
        if w.startswith(f"{record_id}:") or f"/{record_id}.md:" in w
    ]
    return refused


#: The sheet verbs whose host result a runner's own run can leave stale
#: (2026-09-28): a route's host write, and the target of a rehome or
#: rescope of a routed record, which `_move` never recompiles.
HOST_RESULT_VERBS = frozenset({"route", "rehome", "rescope"})


def replace_host_records(home: Path | str, first_id: str) -> list[str]:
    """The record ids a recompile must establish for a ``replace`` whose
    first lesson is *first_id* (E1 fold 1, gate D1): the new lesson -- the
    line the replace writes -- and every lesson it superseded. A retired
    record still owns the doc target it was compiled into (`recompile`
    enumerates retired records' targets), so naming it compiles that
    target and its line leaves, even when the new lesson went to another
    file. A sheet item names only the first lesson, so the rest are read
    from the ledger (every lesson whose ``superseded_by`` is the new one).
    Empty when *first_id* is not superseded by a lesson. Reads only."""
    home = Path(home)
    try:
        first_path = find_record_path(home, first_id)
        first = read_record_or_refuse(first_path)
    except (LedgerOpsError, VerbError):
        return []
    new_id = first.superseded_by
    if (
        first.status != "superseded"
        or not isinstance(new_id, str)
        or not RECORD_ID_RE.fullmatch(new_id)
    ):
        return []
    retired = [first_id]
    for bucket in discover_buckets(home):
        resolved = bucket.path / "resolved"
        if not resolved.is_dir():
            continue
        for path in sorted(resolved.glob("lrn-*.md")):
            if path.stem == first_id:
                continue
            try:
                rec = Record.from_path(path)
            except ledger_ops.UNREADABLE_RECORD_ERRORS:
                continue
            if rec.status == "superseded" and rec.superseded_by == new_id:
                retired.append(rec.id)
    return [new_id, *retired]


#: S-104: the subject a `restore-region` line's commit carries
#: (`restore_region`), which `batch` puts in the item's detail: its host
#: write is owed when it did not land, like a route's.
RESTORE_REGION_SUBJECT = "self-learn: premises restore-region "


def _restores_a_region(item: object) -> bool:
    return getattr(item, "verb", None) == "premises" and str(
        getattr(item, "detail", None) or ""
    ).startswith(RESTORE_REGION_SUBJECT)


def _host_result_items(items: Iterable[object]) -> list[object]:
    return [
        item for item in items
        if (
            getattr(item, "verb", None) in HOST_RESULT_VERBS | {"replace"}
            or _restores_a_region(item)
        )
        and getattr(item, "state", None) in ("applied", "unresolved-host")
        and getattr(item, "id", None)
    ]


def host_result_ids(items: Iterable[object], home: Path | str | None = None) -> list[str]:
    """The record ids of *items* (sheet item results) whose host result a
    post-run recompile should establish: a :data:`HOST_RESULT_VERBS` item
    that applied, or that left its host result owed (``unresolved-host``).

    E1 fold 1: a ``replace`` item too, when *home* is given -- not by its
    own id alone (the first lesson, retired) but by
    :func:`replace_host_records`: the new lesson and every lesson it
    superseded, so both the target the new line goes to and each one an
    old line leaves are compiled.

    S-104: a ``premises`` ``restore-region`` item too
    (:func:`_restores_a_region`): its block is written after its ledger
    commit, so a host write that failed leaves a ``stale`` block this
    recompile finishes."""
    out: list[str] = []
    for item in _host_result_items(items):
        if getattr(item, "verb", None) == "replace":
            if home is not None:
                out.extend(replace_host_records(home, str(getattr(item, "id"))))
            continue
        out.append(str(getattr(item, "id")))
    return out


#: The move verbs whose record leaves a bucket (2026-09-28, follow-up 1):
#: the target the lesson resolved to BEFORE the move is recompiled too.
MOVE_VERBS = frozenset({"rehome", "rescope"})


def move_origins(home: Path | str, items: Iterable[object]) -> list[tuple[str, Path]]:
    """``(record id, bucket)`` for each :data:`MOVE_VERBS` item of a sheet,
    read BEFORE the sheet is applied (2026-09-28, follow-up 1): after a
    move the record resolves only to its NEW bucket's target, so the one
    it leaves is named here for :func:`post_run_recompile`. An id that
    cannot be found is left out -- its move refuses anyway."""
    home = Path(home)
    out: list[tuple[str, Path]] = []
    for item in items:
        rid = getattr(item, "id", None)
        if getattr(item, "verb", None) not in MOVE_VERBS or not rid:
            continue
        try:
            path = find_record_path(home, str(rid))
        except (LedgerOpsError, OSError):
            continue
        out.append((str(rid), path.parent.parent))
    return out


def post_run_recompile(
    home: Path | str,
    record_ids: Iterable[str],
    moved_from: Iterable[tuple[str, Path]] = (),
) -> dict[str, object]:
    """One narrowed ``recompile`` after a steward or overseer run that
    applied a route, rehome or rescope (2026-09-28: before, a host write
    the run left owed -- a refused or failed host commit, a rehomed routed
    lesson's new target -- waited for a person to run ``self-learn
    recompile``). Only the targets *record_ids* resolve to are compiled,
    and only a target whose bytes change is committed (sweep 2 R2's
    ``only_records``); every other target is left to an ordinary
    recompile. One pass: a target it skips is reported in the returned
    ``skipped`` list, never retried here. ``no_push`` -- the run's own
    push publishes it. May raise; each runner catches and journals.

    *moved_from* (2026-09-28, follow-up 1): :func:`move_origins` pairs.
    The bucket a moved record left is compiled too -- the target it
    resolved to there -- so the lesson's line leaves the old file in the
    same run. Only pairs whose id is in *record_ids* (the item applied)."""
    ids = sorted(dict.fromkeys(str(rid) for rid in record_ids))
    if not ids:
        return {"records": [], "changed": [], "skipped": [], "warnings": [], "gone": 0}
    origins = [(rid, Path(bucket)) for rid, bucket in moved_from if rid in ids]
    result = recompile(home, no_push=True, only_records=ids, moved_from=origins)
    return {
        "records": ids,
        "changed": [str(e.target) for e in result.entries if e.changed],
        "skipped": [f"{e.target}: {e.skipped}" for e in result.entries if e.skipped],
        "warnings": list(result.warnings),
        # L6: retired lessons whose target is gone, skipped without a warning.
        "gone": len(result.gone),
    }


#: A post-run recompile's skip reason when the host's commit hook refused
#: the write (sweep 2, R3's wording in :func:`recompile`).
HOST_COMMIT_REFUSED = "host commit refused: "


def host_refusal_reason(reason: str) -> str:
    """One line of what git said, without the command, undo note or request ids.
    Redact before clipping so a cut cannot hide a secret from the scanner."""
    from .attention_packet import redact_text

    reason = reason.split(" — ")[0]
    _command, said, tail = reason.partition(" failed: ")
    return redact_text(model_failures.strip_ids(tail if said else reason))[:300]


def host_refusal_causes(skipped: Iterable[str]) -> list[str]:
    """Distinct refused commits only. Never clip a path used to find the file."""
    causes: list[str] = []
    for line in skipped:
        target, sep, rest = str(line).partition(f": {HOST_COMMIT_REFUSED}")
        if not sep:
            continue
        cause = f"{target}: {host_refusal_reason(rest)}"
        if cause not in causes:
            causes.append(cause)
    return causes


def managed_lines(text: str) -> dict[str, str]:
    """Only the compiler's region, keyed by each line's final lesson marker."""
    from .always_budget import entry_lines

    return entry_lines((compiled.region_bytes(text, "managed") or b"").decode())


def changed_lines(before: dict[str, str], after: dict[str, str]) -> set[str]:
    """Lesson ids added, changed or removed between two managed sections."""
    return {rid for rid in before.keys() | after.keys() if before.get(rid) != after.get(rid)}


def _record_host_result(
    home: Path, target: Path, error: gitops.GitOpsError | None = None, *,
    snapshot: _HostSnapshot | None = None, rendered: object = None,
    ids: Iterable[str] = (), reference: bool = False,
) -> None:
    """Under the host lock, replace the outcome for what this write covers.
    Managed sections and scripts are rewritten in full. A reference append
    or pointer can land independently, even in a file with a refused section.
    An empty receipt closes older journal evidence, including after rotation.
    """
    from .serve import cache_dir_readonly

    try:
        if isinstance(rendered, NewSkillApplyResult):
            rendered = rendered.section
        if error is not None and isinstance(rendered, SectionResult):
            old = (snapshot or {}).get(target)
            before = managed_lines(old[0].decode() if old else "")
            ids = changed_lines(before, managed_lines(rendered.text))
        target = target.resolve()
        folder = cache_dir_readonly(home) / "attention" / "host-refusals"
        path = folder / (hashlib.sha256(os.fsencode(target)).hexdigest() + ".json")
        pending: dict[str, dict] = {}
        if path.is_file():
            try:
                previous = json.loads(path.read_bytes())
                if isinstance(previous, dict) and isinstance(previous.get("pending"), dict):
                    pending = previous["pending"]
                elif isinstance(previous, dict) and "reason" in previous:
                    pending["file"] = previous  # original managed-only receipt
            except ValueError:
                pass
        at = chrono.now_iso()
        changes = {rid: [rid] for rid in ids} if reference else {"file": sorted(ids)}
        reason = host_refusal_reason(str(error)) if error is not None else None
        for key, affected in changes.items():
            pending.pop(key, None)
            if reason is not None:
                pending[key] = {"at": at, "ids": affected, "reason": reason}
        row = {"target": str(target), "at": at, "pending": pending}
        folder.mkdir(parents=True, exist_ok=True)
        fsops.atomic_write(path, json.dumps(row) + "\n", fsync=False)
    except (OSError, RuntimeError, ValueError, compiled.CompiledRecordError):
        # Evidence is best effort. Preserve the original host outcome.
        pass


def _reference_regions_for_adopt(
    home: Path, user_claude_md: Path | str | None
) -> tuple[dict[Path, TargetSpec], dict[Path, TargetSpec]]:
    """Every shelf, and every pointer surface, that a reference-routed
    lesson was EVER routed to -- live or retired -- each mapped to the
    spec that owns it: ``(shelves, surfaces)``. Only ``recompile --adopt``
    reads this (gate SH2b F1/F4). The compile below enumerates live
    lessons only, which is right for writing; adopting is the repair for
    a region a FAILED retirement left refused, and that region can belong
    to a shelf with no live lesson left on it. Resolved exactly as the
    compile resolves a live lesson; a lesson that no longer resolves (its
    host unregistered) contributes nothing. Pure: writes nothing."""
    shelves: dict[Path, TargetSpec] = {}
    surfaces: dict[Path, TargetSpec] = {}
    for bucket in discover_buckets(home):
        resolved = bucket.path / "resolved"
        if not resolved.is_dir():
            continue
        for path in sorted(resolved.glob("lrn-*.md")):
            try:
                record = Record.from_path(path)
            except ledger_ops.UNREADABLE_RECORD_ERRORS:
                continue  # the compile below names it
            routing = record.routing or {}
            if routing.get("destination") != "reference":
                continue
            try:
                spec = _resolve_target(
                    home, bucket.path, record.scope, "reference",
                    routing.get("reference_file"),
                    user_claude_md=user_claude_md, check_dirty=False,
                    variant=routing.get("variant"), rules_topic=routing.get("rules_topic"),
                )
            except VerbError:
                continue
            if spec.refs_dir is not None:
                shelves.setdefault(
                    reference_target_path(spec.refs_dir, spec.ref_name).resolve(), spec
                )
            if spec.pointer_surface is not None:
                surfaces.setdefault(spec.pointer_surface.resolve(), spec)
    return shelves, surfaces


def _already_adopted(home: Path, slug: str, key: str, region: str, observed_hash: str) -> bool:
    """Whether the compile record already accepts this region exactly as it
    stands (verdict ``clean``). ``recompile --adopt`` of such a region has
    nothing to accept: re-recording it writes the same entry, and the empty
    ledger commit that follows fails as half-written (exit 7), telling a
    person who merely ran the repair twice that the ledger is broken. An
    unreadable record is not judged here (``False``): the adopt then runs
    and reports it as before."""
    try:
        entry = compiled.entry_for(compiled.load_record(home, slug), key, region=region)
    except compiled.CompiledRecordError:
        return False
    return compiled.verdict_for(entry, observed_hash) == "clean"


def _recompile_may_remove_rules(home: Path, spec: TargetSpec) -> bool:
    """S-87, ``recompile``'s extra condition on removing a rules file: the
    file is absent (nothing to remove, and nothing is created), or its
    managed region is exactly what its compile record says self-learn last
    wrote (``clean``). A region the record does not accept as it stands --
    ``edited``, ``stale``, or ``unknown`` provenance with no entry at all,
    even one an ordinary write adopts (REC5's seventh row) -- keeps its file
    on this run and is handled as before: a plain host refuses an
    ``edited`` region (the pre-flight runs before this is asked) and
    rewrites the others; a git host's recompile, which has no compile-record
    refusal, rewrites every one. A file with a person's text keeps it anyway
    (:func:`compilers.plan_empty_rules_file`)."""
    target = spec.target
    if spec.variant != "rules" or target is None:
        return False
    if not target.exists():
        return True
    try:
        region = compiled.region_bytes(target.read_text(encoding="utf-8"), "managed")
        if region is None:
            return False
        entry = compiled.entry_for(
            compiled.load_record(
                home, host_slug(home, spec.host_path, scope_kind=spec.scope_kind)
            ),
            compiled.region_key(spec.host_path, target, "managed"),
            region="managed",
        )
    except (OSError, UnicodeDecodeError, compiled.CompiledRecordError):
        return False
    return compiled.verdict_for(entry, compiled.sha256_hex(region)) == "clean"


#: S-133: the reason a regeneration leaves a hook whose
#: file a person changed. ``recompile`` leaves the file alone too, as it
#: does for every refused regeneration (it is kept out of the hook re-apply;
#: lane w5-activation B1: before, only this prefix kept a file out).
WARN_HOOK_HAND_EDITED = "hand-edited"
#: UI-B10 fix round: why a refreshed hook's file was not written after all.
HOOK_FILE_CHANGED_LATE = (
    "its file was changed or deleted after self-learn planned the write — left as it is"
)
#: S-133 suite-fix gate r1 MINOR-2: why an outdated hook whose record file
#: trips P2-7's secret scan is left -- never the matched span, because this
#: text reaches recompile's warnings and the maintenance cache file.
WARN_HOOK_RECORD_SECRET = "its record file trips the secret scan (P2-7)"


@dataclass
class HookRefreshResult:
    """One :func:`refresh_warn_hooks` run. ``regenerated``: the record ids
    whose stored script it replaced; ``refused``: record id -> why its
    outdated script was left as it is; ``commit_subject``: the ledger
    commit's subject, ``None`` when nothing was committed."""

    regenerated: list[str] = field(default_factory=list)
    refused: dict[str, str] = field(default_factory=dict)
    commit_subject: str | None = None


def _is_deny_guard(home: Path, record_id: str) -> bool:
    """Whether the lesson's stored hook block is a deny guard's; an
    unreadable record reads as a warning hook."""
    try:
        record = Record.from_path(ledger_ops.find_record_path(home, record_id))
    except (LedgerOpsError, *ledger_ops.UNREADABLE_RECORD_ERRORS):
        return False
    return hook_mode((record.routing or {}).get("hook") or {}) != "warn"


def split_hooks(home: Path | str, record_ids: Iterable[str]) -> tuple[list[str], list[str]]:
    """*record_ids* as ``(warning hooks, deny guards)``, for a report that
    must say which kind of hook it means."""
    warn: list[str] = []
    deny: list[str] = []
    for rid in record_ids:
        (deny if _is_deny_guard(Path(home), rid) else warn).append(rid)
    return warn, deny


def _refreshed_hook_script(record: Record, meta: dict) -> str:
    """The script the hook's stored block should hold now. A warning hook:
    whatever the current compiler makes from the block. A deny guard: its
    own stored bytes, with the older blank-input test replaced if they hold
    it (UI-B10), never a regeneration (08 §8.1 M3-2). Equal to the stored
    script when nothing is outdated; raises :class:`HookCompileError`."""
    if hook_mode(meta) == "warn":
        return script_for_hook(record.id, record_title(record), meta)
    return updated_deny_script(
        meta["script"], record.id, Path(str(meta.get("script_path") or "")).name
    )


def _warn_refresh_refusal(
    record: Record, meta: dict, stored: str, new: str
) -> str | None:
    """Why an outdated hook must NOT be refreshed, or ``None``.

    Read only. The checks, in order: a warning hook's two scripts are
    warning hooks for this record (a deny guard is never regenerated,
    whatever its block says; a deny guard's own header was checked by
    :func:`_refreshed_hook_script`); the Trigger still gives the placed
    file's name; the new bytes pass the secret scan; a deny guard still
    parses and fails closed (many store no examples); the record's stored
    examples, which a warning hook must have, replay clean against the new
    bytes (M3-12, as at the route). The host observation is separate."""
    deny = hook_mode(meta) != "warn"
    marker = f"warning hook, generated by self-learn from {record.id}."
    for label, text in () if deny else (("stored", stored), ("regenerated", new)):
        lines = text.splitlines()
        if len(lines) < 2 or marker not in lines[1]:
            return f"the {label} script is not a warning hook for {record.id} — never regenerated"
    rel = str(meta.get("script_path") or "")
    try:
        name = script_name(record.id, record_title(record))
    except HookCompileError as exc:
        return f"its Trigger gives no file name ({exc})"
    if Path(rel).name != name:
        return (
            f"its Trigger now names the file {name}, not {Path(rel).name}; "
            "route the lesson again"
        )
    if secret_scan(new):
        return "the new script trips the secret scan"
    examples = meta.get("examples")
    if deny and not isinstance(examples, dict):
        examples = {}
    if not isinstance(examples, dict) or not (deny or examples.get("warn")):
        return "it stores no warn examples to replay against the new script"
    try:
        # the route's own replay (its scratch copy is never committed)
        _replay_hook_examples(new, examples, meta, record.id, refresh=True)
    except OSError as exc:  # it cannot be started (a damaged first line), or no scratch copy
        return f"the new script could not be run to check it ({exc.strerror or exc})"
    except VerbError as exc:
        what = (
            "the new script does not pass its check" if deny
            else "its stored examples do not replay against the new script"
        )
        return f"{what}: " + " ".join(str(exc).split())
    return None


@dataclass
class HookPlan:
    """One observation shared by selection, regeneration and re-apply."""
    repair_hook: str | None = None
    entries: hook_pending.Entries = field(default_factory=dict)
    todo: list[tuple[Path, Record, str]] = field(default_factory=list)
    refused: dict[str, str] = field(default_factory=dict)
    pending_left: dict[str, str] = field(default_factory=dict)
    place: list[str] = field(default_factory=list)
    done: hook_pending.Entries = field(default_factory=dict)
    keys: dict[str, hook_pending.Key] = field(default_factory=dict)
    observed: dict[str, str | None] = field(default_factory=dict)
    host_commits: dict[str, str | None] = field(default_factory=dict)
    error: str | None = None

    def unattended(self) -> None:
        for rid, key in self.keys.items():
            if key not in self.entries and self.observed[rid] is None and any(
                old[0] == rid for old in self.done
            ):
                self.pending_left[rid] = (
                    "obsolete placement discarded — run self-learn recompile to restore the missing file"
                )
        for _, record, _ in self.todo:
            rid = record.id
            if self.observed[rid] is None and rid not in self.place:
                self.refused[rid] = (
                    "the hook file is missing (a person's deletion) — left as it is; "
                    "a recompile run by hand writes the current hook"
                )
        self.todo = [item for item in self.todo if item[1].id not in self.refused]

    def settle(self, home: Path, earlier_commits: list[str] | None = None) -> None:
        """Keep refusals even if a link or edit subsequently disappears."""
        for rid, why in self.pending_left.items():
            key = self.keys.get(rid)
            if (key and key in self.entries and not self.entries[key].get("refused")
                    and self.observed[rid] != self.entries[key].get("placed_sha256")):
                hook_pending.record(home, key, self.entries[key], why=why,
                                    refused=True, earlier_commits=earlier_commits)
        hook_pending.drop(home, self.done, earlier_commits=earlier_commits)


def _hook_path_commit(host: Path, rel: str, mode: str) -> str | None:
    """Git history can veto a retry, never grant permission to write."""
    if mode != "git":
        return None
    return gitops._git_ok(host, "log", "-1", "--format=%H", "--", f":(literal){rel}").stdout.strip()


def _observe_hook(home: Path, path: Path, record: Record, stored: str,
                  new: str, plan: HookPlan) -> str | None:
    """Bind any permission to the precise destination and observed state."""
    rid = record.id
    try:
        where = _hook_script_location(home, record, [])
    except (VerbError, HostsError) as exc:
        return f"its script cannot be located ({exc})"
    if where is None:
        return "its script cannot be located"
    host, target, rel, mode = where
    try:
        plan.host_commits[rid] = _hook_path_commit(host, rel, mode)
    except gitops.GitOpsError as exc:
        return f"cannot verify the hook's commit history ({exc})"
    key = plan.keys[rid] = (rid, str(host), rel)
    previous = plan.entries.get(key)
    state = plan.observed[rid] = _placed_hook_state(target, host)
    current = compiled.sha256_hex(stored.encode())
    if previous is None:
        obsolete = {k: e for k, e in plan.entries.items() if k[0] == rid}
        if obsolete:
            # No authority transfers between roots. Keep an unresolved
            # mismatch safe even on a subsequent full recompile.
            if state not in (None, current):
                return "different or unknown host or path — inspect the file and move it aside to repair"
            plan.done.update(obsolete)
        if state == "a link":
            return f"{WARN_HOOK_HAND_EDITED}: {target} is a symlink, not the placed script"
        if state not in (None, current, compiled.sha256_hex(new.encode())):
            return f"{WARN_HOOK_HAND_EDITED}: {target} matches neither its approved bytes nor the new ones"
        return None

    if state == current and (previous.get("target") == current or new == stored):
        plan.done[key] = previous
        return None
    if state == "a link":
        return f"{target} became a symlink after self-learn's write failed"
    if state == "unreadable":
        return f"{target} cannot be read as a regular file"
    retry = rid == plan.repair_hook and state in (None, previous.get("placed_sha256"))
    if not retry:
        if previous.get("refused"):
            return str(previous.get("why") or "previously refused placement")
        if state is None and not previous.get("missing"):
            return "the file was deleted after self-learn's write failed — left as it is"
        if state != previous.get("placed_sha256"):
            return "the file was changed after self-learn's write failed — left as it is"
        if previous.get("host_commit") != plan.host_commits[rid]:
            return (f"the hook's Git history changed or was not recorded. After inspection, "
                    f"run self-learn recompile --repair-hook {rid}")
    if previous.get("target") != current:
        # Interrupted before the ledger commit. Only resume a regeneration
        # of the exact input recorded, never replay a superseded target.
        if retry and state is None:
            plan.done[key] = previous
            return None
        if previous.get("source") != current or new == stored:
            return "the stored hook changed since placement was planned"
        return None
    try:
        if gitops.paths_dirty(home, path):
            return "the hook record has uncommitted changes"
    except gitops.GitOpsError as exc:
        return f"cannot verify the hook record ({exc})"
    plan.place.append(rid)
    return None


def pending_warn_hook_placements(
    home: Path | str, only_records: Iterable[str] | None = None
) -> tuple[list[str], dict[str, str]]:
    """Read-only view of pending work and refusals."""
    plan = plan_hook_placements(Path(home), only_records)
    return plan.place, plan.pending_left


def plan_hook_placements(home: Path, only_records: Iterable[str] | None = None,
                         *, repair_hook: str | None = None) -> HookPlan:
    """One check for the nightly job and a hand recompile alike."""
    if os.name == "nt":
        from . import _windows_integration as _win

        if _win.hooks_off():
            return HookPlan()
    return _plan_warn_hook_refresh(home, only_records, repair_hook=repair_hook)


def _plan_warn_hook_refresh(home: Path, only_records: Iterable[str] | None = None,
                            *, repair_hook: str | None = None) -> HookPlan:
    plan = HookPlan(repair_hook=repair_hook)
    try:
        plan.entries = hook_pending.read(home)
    except (OSError, gitops.GitOpsError) as exc:
        plan.error = str(exc)
        return plan
    wanted = set(only_records) if only_records is not None else None
    pending = {key[0] for key in plan.entries}
    seen: set[str] = set()
    for bucket in discover_buckets(home):
        for path in sorted((bucket.path / "resolved").glob("lrn-*.md")):
            if wanted is not None and path.stem not in wanted:
                continue
            try:
                record = Record.from_path(path)
            except ledger_ops.UNREADABLE_RECORD_ERRORS:
                if path.stem in pending:
                    seen.add(path.stem)
                    plan.pending_left[path.stem] = "the hook record cannot be read"
                continue
            rid = record.id
            routing = record.routing or {}
            if routing.get("destination") != "hook" or not domain.is_canon_live(record):
                continue
            seen.add(rid)
            meta = routing.get("hook") or {}
            stored = meta.get("script")
            if not isinstance(stored, str) or not stored:
                if rid in pending:
                    plan.pending_left[rid] = "the hook record has no stored script"
                continue
            deny = hook_mode(meta) != "warn"
            try:
                new = stored if deny and os.name == "nt" else _refreshed_hook_script(record, meta)
            except HookCompileError as exc:
                plan.refused[rid] = (
                    str(exc) if deny else f"the compiler refuses its stored hook block ({exc})"
                )
                continue
            if new == stored and rid not in pending:
                continue
            why = _observe_hook(home, path, record, stored, new, plan)
            if why and rid in pending:
                key = plan.keys.get(rid)
                if (key is not None and key in plan.entries and "--repair-hook" not in why
                        and (plan.entries[key].get("refused")
                             or plan.observed[rid] != plan.entries[key].get("placed_sha256")
                             or plan.entries[key].get("target") != compiled.sha256_hex(stored.encode()))):
                    why += f". After inspection, move edits aside and run self-learn recompile --repair-hook {rid}"
                plan.pending_left[rid] = why
            if new == stored:
                continue
            try:
                record_text = path.read_text(encoding="utf-8")
            except OSError:
                plan.refused[rid] = "the hook record cannot be read"
                continue
            reason = (WARN_HOOK_RECORD_SECRET if secret_scan(record_text) else
                      _warn_refresh_refusal(record, meta, stored, new)) or why
            if reason:
                plan.refused[rid] = reason
                if rid in plan.place:
                    plan.place.remove(rid)
            else:
                plan.todo.append((path, record, new))
    for key, entry in plan.entries.items():
        if key[0] not in seen and (wanted is None or key[0] in wanted):
            plan.done[key] = entry
    return plan


def stale_warn_hooks(
    home: Path | str, only_records: Iterable[str] | None = None
) -> tuple[list[str], dict[str, str]]:
    """Read-only view of outdated hooks safe to refresh unattended."""
    plan = plan_hook_placements(Path(home), only_records)
    plan.unattended()
    return [record.id for _, record, _ in plan.todo], plan.refused


def _placed_hook_state(script_abs: Path, host: Path) -> str | None:
    """What a placed hook's file is right now: the sha256 of its bytes,
    ``None`` when there is no file, and a word no digest equals for a link
    or a file that cannot be read. On native Windows a CRLF checkout reads
    as the corresponding LF script only for an all-CRLF checkout."""
    try:
        rel = script_abs.relative_to(host)
        if ".." in rel.parts:
            return "unreadable"
        cursor = host
        for part in rel.parts:
            cursor = cursor / part
            if fsops.is_link(cursor):
                return "a link"
        if not script_abs.is_file():
            script_abs.stat()  # distinguish missing from unreadable/non-regular
            return "unreadable"
        data = script_abs.read_bytes()
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return "unreadable"
    if os.name == "nt":
        lf = data.replace(b"\r\n", b"\n")
        if lf.replace(b"\n", b"\r\n") == data:
            data = lf
    return compiled.sha256_hex(data)


def refresh_warn_hooks(
    home: Path | str,
    *,
    only_records: Iterable[str] | None = None,
    commit_note: str | None = None,
    earlier_commits: list[str] | None = None,
    recreate_missing: bool = True,
    plan: HookPlan | None = None,
) -> HookRefreshResult:
    """S-133 (the orchestrator's decision, amending 08 §8.1 M3-2
    for warning hooks): a placed warning hook whose stored script is not
    what the current compiler makes from the same stored hook block is
    regenerated. The new bytes replace ``routing.hook.script`` in ONE
    ledger commit (``self-learn: regenerate warning hook(s) (N)``, its
    body naming each hook), under the commit lock, each record re-read
    and re-derived inside it. The host file is written by ``recompile``'s
    hook re-apply, which reads the record this commit leaves.

    A deny guard is never regenerated. The one thing this replaces in it is
    the older blank-input test (UI-B10, :func:`_refreshed_hook_script`), in
    the same commit, whose subject and body name the two kinds apart. Never
    a hook a check in
    :func:`_warn_refresh_refusal` stops (those are reported in
    ``refused``). Idempotent: once the stored bytes are the compiler's, a
    second run finds nothing and commits nothing. *commit_note* is the
    commit body's last paragraph (the maintenance job's ``By:
    maintenance``); the actor trailer is stamped as for every ledger
    commit. *recreate_missing* off (the maintenance job): a hook whose
    placed file is missing is refused, as :func:`stale_warn_hooks` does."""
    home = Path(home)
    result = HookRefreshResult()
    if os.name == "nt":  # hooks off: no candidate is built, replayed or stored
        from . import _windows_integration as _win

        if _win.hooks_off():
            return result
    plan = plan or _plan_warn_hook_refresh(home, only_records)
    if not recreate_missing:
        plan.unattended()
    result.refused = dict(plan.refused)
    if not plan.todo:
        return result
    hold = sentinel.hold()  # the autosync pause every mutating verb takes
    sentinel.heartbeat()
    try:
        _refresh_commit(home, plan, result, commit_note, earlier_commits)
    finally:
        hold.release()
    return result


def _refresh_commit(
    home: Path,
    plan: HookPlan,
    result: HookRefreshResult,
    commit_note: str | None,
    earlier_commits: list[str] | None,
) -> None:
    """:func:`refresh_warn_hooks`' write: the records and their one ledger
    commit, inside the commit lock.

    Each record file passes the gate every rewritten record file passes,
    :func:`_scan_or_refuse` (P2-7's full-file secret scan, and S-81: while
    the steward acts -- its direct ``recompile``/``post_run_recompile`` --
    the ledger refuses it a lesson the overseer holds). A refused record is
    left as it is and reported in ``result.refused``; the others still
    regenerate. The new bytes go in through :meth:`Record.set_hook_script`,
    which rewrites only ``routing.hook.script``: this never routes."""
    with _ledger_write(home, earlier_commits=earlier_commits) as recovered:
        intents.announce_recovered(recovered)
        touched: list[Path] = []
        warn_lines: list[str] = []
        deny_lines: list[str] = []
        batch: list[tuple[Path, Record]] = []
        placements: hook_pending.Entries = {}
        for path, planned, new in plan.todo:
            try:
                current = Record.from_path(path)
                where = _hook_script_location(home, current, [])
            except (HostsError, VerbError, *ledger_ops.UNREADABLE_RECORD_ERRORS) as exc:
                result.refused[planned.id] = f"hook changed during planning ({exc})"
                continue
            routing = current.routing or {}
            meta = dict(routing.get("hook") or {})
            # Re-derived under the lock: a record that changed since the
            # plan (another route, a retirement) is left for the next run.
            planned_meta = (planned.routing or {}).get("hook") or {}
            if (
                current.id != planned.id or not domain.is_canon_live(current)
                or routing.get("destination") != "hook"
                or meta != planned_meta or record_title(current) != record_title(planned)
                or _refreshed_hook_script(current, meta) != new
                or where is None or (current.id, str(where[0]), where[2]) != plan.keys[planned.id]
            ):
                result.refused[planned.id] = "the hook changed during planning"
                continue
            observed = plan.observed[current.id]
            if _placed_hook_state(where[1], where[0]) != observed:
                result.refused[current.id] = (
                    "the hook file is missing" if not where[1].exists() else HOOK_FILE_CHANGED_LATE
                )
                continue
            try:
                _scan_or_refuse([path], None)
            except SecretRefusal:
                # Never the matched span: this text reaches recompile's
                # warnings and the maintenance cache file.
                result.refused[current.id] = WARN_HOOK_RECORD_SECRET
                continue
            except SheetLineError as exc:  # S-81: the overseer holds it
                result.refused[current.id] = " ".join(str(exc).split())
                continue
            placements[plan.keys[current.id]] = {
                "source": compiled.sha256_hex(meta["script"].encode()),
                "target": compiled.sha256_hex(new.encode()),
                "placed_sha256": observed, "missing": observed is None,
                "host_commit": plan.host_commits[current.id],
                "attempt": uuid.uuid4().hex,
            }
            current.set_hook_script(new)
            batch.append((path, current))
            (warn_lines if hook_mode(meta) == "warn" else deny_lines).append(
                f"{current.id}: {meta.get('script_path')}"
            )
        try:
            hook_pending.prepare(home, plan.entries, placements)
        except OSError as exc:
            for _, current in batch:
                result.refused[current.id] = f"cannot save hook placement ({exc})"
            return
        plan.entries.update(placements)
        for path, current in batch:
            current.write(path)
            touched.append(path)
            result.regenerated.append(current.id)
        if touched:
            did: list[str] = []
            paragraphs: list[str] = []
            if warn_lines:
                did.append(f"regenerate warning hook(s) ({len(warn_lines)})")
                paragraphs += [
                    "The current hook compiler makes different bytes from the same "
                    "stored hook block (S-133); recompile writes them to "
                    "the host.",
                    "\n".join(warn_lines),
                ]
            if deny_lines:
                did.append(f"update the blank-input test of blocking guard(s) ({len(deny_lines)})")
                paragraphs += [
                    "One line of each approved script is replaced and every other byte "
                    "kept (08 §8.1 M3-2, UI-B10): the older test rewrote the whole input, "
                    "which took seconds on a large one; recompile writes the scripts to "
                    "the host.",
                    "\n".join(deny_lines),
                ]
            subject = "self-learn: " + ", ".join(did)
            body = "\n\n".join(paragraphs)
            if commit_note:
                body = f"{body}\n\n{commit_note}"
            _commit_ledger(home, touched, subject, body)
            result.commit_subject = subject


_EMPTY_REGION = f"{BEGIN_MARKER}\n{END_MARKER}\n"
_EMPTY_HASH = compiled.sha256_hex(_EMPTY_REGION.rstrip("\n").encode())


def _holds_empty_region(target: Path) -> bool | None:
    """Whether *target*'s managed region is self-learn's empty marker pair;
    ``None`` when the file has no region at all. ``False`` for anything
    else, a broken pair or an unreadable file included: those go to the
    ordinary guards, which name the file and carry on with the next."""
    try:
        region = compiled.region_bytes(target.read_text(encoding="utf-8"), "managed")
    except (OSError, UnicodeDecodeError, compiled.CompiledRecordError):
        return False
    return None if region is None else region == compiled.region_bytes(_EMPTY_REGION, "managed")


def _nothing_to_write(home: Path, spec: TargetSpec) -> bool:
    """Whether a plain host's managed target is a file git tracks that
    self-learn has nothing to write to: no live lesson compiles there and
    the file holds no region, or an empty one. ``recompile`` then leaves it
    without the tracked-file refusal, which would ask for another
    destination for a lesson that does not exist."""
    target = spec.target
    if spec.mode != "plain" or target is None or not target.is_file():
        return False
    if _holds_empty_region(target) is False:
        return False
    try:
        return _git_tracked(target) and not _compile_set(home, spec)
    except (OSError, gitops.GitOpsError):
        return False


_MarkerWork = dict[Path, TargetSpec | str]
_MARKER_OP = "remove-empty-markers"


def marker_recovery_pending(home: Path) -> bool:
    """A crash can leave the last target absent from the working YAML."""
    for path in intents.intents_dir(home).glob("*.json"):
        try:
            data = json.loads(path.read_bytes())
            if isinstance(data, dict) and data.get("op") == _MARKER_OP:
                return True
        except (OSError, ValueError):
            continue
    return False


def _marker_spec(home: Path, host: Path, key: str, registration: str) -> TargetSpec | None:
    """Compile keys are data. Only reconstruct canonical managed targets."""
    variant = topic = None
    destination = "claude-md"
    scope = "project" if registration == "project" else "skill-root"
    if registration == "project" and key == "CLAUDE.local.md":
        variant = "local"
    elif registration == "project" and (
        match := re.fullmatch(r"\.claude/rules/([a-z0-9][a-z0-9-]*)\.md", key)
    ):
        variant, topic = "rules", match[1]
    elif registration == "skills-root" and (
        match := re.fullmatch(r"plugins/[a-z0-9-]+/skills/([a-z0-9-]+)/SKILL\.md", key)
    ):
        if skill_dir_for(load_hosts(home), match[1]) != (host / key).parent:
            return None
        scope, destination = "skill", "skill-md"
    elif key != "CLAUDE.md":
        return None
    mode = host_mode(home, host, registration=registration)
    if mode != "plain":
        return None
    return TargetSpec(destination, scope, home / "projects" / slug_for(host),
                      host / key, host, variant=variant, rules_topic=topic, mode=mode)


def _mixed_marker_modes(home: Path, spec: TargetSpec) -> bool:
    """Only ambiguous *old pairs* are refused. S-82 allows a retirement
    through the known registration. Live repairs keep their ordinary path."""
    host = spec.host_path
    hosts = load_hosts(home)
    return (spec.target == host / "CLAUDE.md" and host in hosts.projects
            and host == hosts.skills_root and
            host_mode(home, host, registration="project") !=
            host_mode(home, host, registration="skills-root"))


def _marker_receipt(home: Path, spec: TargetSpec) -> Path:
    """Require a recorded managed pair. Compare LF like the compiler.
    Blank lines left intact by the splice can also match the original
    empty receipt. A damaged or missing receipt gives no permission."""
    target = spec.target
    assert target is not None
    slug = host_slug(home, spec.host_path, scope_kind=spec.scope_kind)
    key = compiled.region_key(spec.host_path, target)
    entry = compiled.entry_for(compiled.load_record(home, slug), key, region="managed")
    plan = spec.marker_removal
    observed = compiled.sha256_hex(plan.region) if plan else _observe_region_hash(spec)
    if plan is not None and plan.retiring is not None and (
        entry is None or entry.get("retiring") != _pending_retirement(spec)
        or entry.get("sha256") != observed
    ):
        raise NeedsPerson("the retiring lesson no longer matches its compile receipt")
    if entry is None or (
        compiled.refuses(compiled.verdict_for(entry, observed), spec.mode)
        and compiled.refuses(compiled.verdict_for(entry, _EMPTY_HASH), spec.mode)
    ):
        raise NeedsPerson("the marker pair does not match its compile receipt")
    return compiled.compiled_record_path(home, slug)


def leftover_markers(home: Path) -> _MarkerWork:
    """Read-only S-89 predictions or a per-file refusal. The records can
    outlive a lesson's routing (e.g. after a move to CLAUDE.local.md)."""
    found: _MarkerWork = {}
    try:
        hosts = load_hosts(home)
    except HostsError:
        return found
    registrations = [(host, "project") for host in hosts.projects]
    if hosts.skills_root is not None:
        registrations.append((hosts.skills_root, "skills-root"))
    for host, registration in registrations:
        try:
            if host_mode(home, host, registration=registration) != "plain":
                continue
            targets = compiled.load_record(home, slug_for(host)).get("targets") or {}
        except compiled.CompiledRecordError as exc:
            found[compiled.compiled_record_path(home, slug_for(host))] = str(exc)
            continue
        except (OSError, HostsError):
            continue
        for key, entry in targets.items():
            if not isinstance(key, str) or entry.get("region") != "managed":
                continue
            if Path(key).is_absolute() or ".." in Path(key).parts:
                continue
            target = host / key
            try:
                pending = entry.get("retiring")
                if pending is not None:
                    # Never borrow the other registration when the old
                    # one goes away or changes mode between attempts.
                    if (not isinstance(pending, dict)
                            or pending.get("registration") not in ("project", "skills-root")
                            or not isinstance(pending.get("id"), str)
                            or not RECORD_ID_RE.fullmatch(pending["id"])
                            or not isinstance(pending.get("target"), str)):
                        raise NeedsPerson("invalid retirement in the compile receipt")
                    spec = _marker_spec(home, host, pending["target"], pending["registration"])
                    if spec is None or spec.target is None:
                        raise NeedsPerson("the original plain registration or target changed")
                    target = spec.target
                    retiring = pending["id"]
                else:
                    # Older receipts only name the real file. Recover its
                    # logical name from a known managed link, never by
                    # treating an arbitrary receipt key as a destination.
                    name = key
                    for alias in ("CLAUDE.md", "CLAUDE.local.md"):
                        link = host / alias
                        if link.is_symlink() and compiled.region_key(host, link) == key:
                            name = alias
                            break
                    spec = _marker_spec(home, host, name, registration)
                    if spec is None or spec.target is None:
                        continue
                    target = spec.target
                    retiring = None
                if target in found or (pending is None and (not target.is_file() or not _git_tracked(target))):
                    continue
                if _compile_set(home, spec):
                    continue
                if compiled.region_key(host, target) != key:
                    raise NeedsPerson("the link no longer points to the recorded file")
                if retiring is None and _mixed_marker_modes(home, spec):
                    raise NeedsPerson("the project and skills root use different modes for this file")
                _guard_marker_host(home, spec)
                _refuse_unsafe_plain_write(spec, removal=True)
                before = fsops.FileVersion.read(target.resolve())
                if BEGIN_MARKER.encode() not in before.data and END_MARKER.encode() not in before.data:
                    # Recovery before intents.complete restores the YAML.
                    # The file is still present, the pair has gone and there
                    # is no host edit to do. Never rely on a cached notice.
                    text = before.data.decode("utf-8")
                    if "self-learn:begin" in text or "self-learn:end" in text:
                        raise NeedsPerson("the marker lines do not match exactly")
                    # An adopted pair can include any number of blanks,
                    # so its old digest need not equal the empty digest.
                    found[target] = spec
                    continue
                plan = _refuse_unsafe_tracked_removal(home, spec, retiring)
                if plan is not None:
                    if plan.before != before:
                        raise NeedsPerson("the file changed during the removal check")
                    spec = replace(spec, marker_removal=plan)
                    _marker_receipt(home, spec)
                    found[target] = spec
            except (OSError, ValueError, VerbError, HostsError, gitops.GitOpsError,
                    compiled.CompiledRecordError) as exc:
                found[target] = str(exc)
    return found


_MARKER_SUBJECT = "self-learn: recompile resync record(s) (empty markers)"


def _finish_marker_removal(home: Path, spec: TargetSpec, commit_note: str | None) -> None:
    """Inside both locks, after the host write (or its recovery). Only
    absence permits dropping the receipt. Journal the ledger change."""
    target = spec.target
    assert target is not None
    plan = spec.marker_removal
    path = _marker_receipt(home, replace(spec, marker_removal=None))
    if path.resolve() != path or gitops.paths_dirty(home, path):
        raise NeedsPerson(f"compile receipt {path} is linked or has uncommitted changes")
    if _holds_empty_region(target) is not None or (
        plan is not None and (target.resolve() != plan.real or target.read_bytes() != plan.after)
    ):
        raise NeedsPerson(f"{target} changed during the removal")
    intent = intents.begin(home, _MARKER_OP, [path], _MARKER_SUBJECT, commit_body=commit_note)
    _resync_region_entry(
        home, host_path=spec.host_path, scope_kind=spec.scope_kind,
        mode=spec.mode, target=target, region_kind="managed",
        expected=None, observed_hash=None, by="recompile", delete=True,
        intent=intent, strict=True,
    )
    intents.complete(intent)
    _commit_ledger(home, [path], _MARKER_SUBJECT, commit_note)
    intents.finish(intent)


def _recompile_markers(
    home: Path, work: _MarkerWork, result: RecompileResult,
    span_commits: list[str], commit_note: str | None,
) -> None:
    """Retry a tracked retirement or remove an old empty pair. Use the
    retirement host phase, including its journalled receipt deletion."""
    for target, spec in work.items():
        try:
            if isinstance(spec, str):
                raise NeedsPerson(spec)
            with (_ledger_write(home, earlier_commits=span_commits) as recovered,
                  gitops.host_lock(spec.host_path, spec.mode)):
                intents.announce_recovered(recovered)
                registration = "project" if spec.scope_kind == "project" else "skills-root"
                key = target.relative_to(spec.host_path).as_posix()
                current = _marker_spec(home, spec.host_path, key, registration)
                plan = spec.marker_removal
                if current != replace(spec, marker_removal=None) or (
                    plan is not None and plan.markers_only and _mixed_marker_modes(home, spec)
                ):
                    raise NeedsPerson("the registration or file changed during the removal check")
                _guard_marker_host(home, spec)
                path = _marker_receipt(home, spec)
                if path.resolve() != path or gitops.paths_dirty(home, path):
                    raise NeedsPerson(f"compile receipt {path} is linked or has uncommitted changes")
                if _compile_set(home, spec):
                    raise NeedsPerson("a lesson now uses this file")
                if plan is not None:
                    if _marker_removal(home, spec, plan.retiring) != plan:
                        raise NeedsPerson("the file changed during the removal check")
                    _host_phase(
                        home, spec, "recompile", routed_record=None, note=None,
                        message=_MARKER_SUBJECT, warnings=result.warnings, removal=True,
                        user_push=False, marker_commit_note=commit_note,
                    )
                else:
                    _finish_marker_removal(home, spec, commit_note)
                span_commits.append(_MARKER_SUBJECT)
                result.entries.append(RecompileEntry(target, spec.marker_removal is not None))
        except (gitops.HalfWrittenError, intents.LedgerStoppedError):
            raise
        except (OSError, ValueError, VerbError, HostsError, gitops.GitOpsError, compiled.CompiledRecordError) as exc:
            result.entries.append(RecompileEntry(target, False, skipped=str(exc)))
            result.warnings.append(f"{target}: {exc}")


def recompile(
    home: Path | str,
    *,
    no_push: bool = False,
    user_claude_md: Path | str | None = None,
    adopt: "Path | str | Iterable[Path | str] | None" = None,
    only_records: Iterable[str] | None = None,
    moved_from: Iterable[tuple[str, Path]] = (),
    commit_note: str | None = None,
    recreate_missing_hooks: bool = True,
    hook_plan: HookPlan | None = None,
    repair_hook: str | None = None,
    marker_work: _MarkerWork | None = None,
) -> RecompileResult:
    """The doc-13 drift repair (H-2: recompile is always safe and repairs
    any two-phase interruption). For every ROUTED record, recompute each
    managed target — skill-md files, project/skill-root claude-md files,
    AND the user-scope CLAUDE.md, which is a first-class PLAIN host now
    (§4.8.1) and goes through the SAME general repair as any other
    plain/git host, never a dotfiles-guarded flow (USER2/CHEZ0) — and
    RE-APPEND every reference-routed record to its references file, then
    commit any HOST whose file changed (pinned subject ``self-learn:
    recompile <relative target>``).

    ``adopt`` (REC11, U-hostmode §4.5a): when given, the ON-DISK managed
    region at that resolved target path is re-recorded as authoritative
    IN THE COMPILE RECORD — the one human decision an ``edited``/``unknown
    provenance`` refusal names. Adopting writes and commits ONLY the
    record entry; it never changes the target's bytes. ``--force`` is
    deliberately not offered anywhere in this path.

    An adopt run does ONLY that and returns (S-83, the user 2026-10-08:
    "re-records only that target and stops"): one ledger commit per
    adopted region, then the ledger push any single-commit verb makes
    (``no_push`` skips it) — no render, no reference re-append, no
    pointer write, no hook re-apply, no resync batch commit, no host
    commit and no host push, for the named targets or any other. The
    result says so (``adopt_only``). The next plain ``recompile`` (or the
    route the refusal stopped) then proceeds against the adopted record.

    ``adopt`` takes one target or several, and each names a REGION the way
    the compile record's keys do: ``<path>`` (or ``<path>#managed``) is the
    managed region, ``<path>#pointer`` the pointer region of a reference-
    routed host's CLAUDE.md/SKILL.md (S-74: one file holds both, and they
    are separate entries). Adopt both by naming both.

    A reference shelf is a region too (gate SH2b F1): ``<shelf>`` (or
    ``<shelf>#reference``) re-records the whole shelf file as it stands on
    disk, so a shelf a person edited by hand -- the repair a failed
    retirement asks for -- can be accepted. A shelf and a pointer surface
    are adoptable whenever a lesson was ever routed to that shelf, live or
    retired (:func:`_reference_regions_for_adopt`), because the failure
    that needs the adopt can leave no live lesson there. A bare path is a
    shelf when it is one, otherwise a managed target.

    References are append-only, which is exactly why they belong here
    (audit 2026-07-16 BLOCKER 2): a ``reference`` route interrupted
    between the ledger commit and the host apply used to leave NO canon
    entry and NO way back — recompile filtered references out, so the one
    advertised repair did nothing and the drift check called it clean.
    :func:`compilers.compile_reference` is record-id-idempotent, so
    re-appending an entry that IS there is a no-op and re-appending one
    that is missing is the repair.

    Idempotent overall: a second run compiles byte-identical content and
    commits nothing. Unregistered/unsound hosts and dirty targets are
    skipped LOUDLY, never guessed at (H-3).

    ``commit_note`` (L6 fix r1): the body of the resync ledger commit, for
    a job that runs recompile and stamps its own ``By:`` trailer (the
    host process's maintenance job: ``By: maintenance``). ``None`` (every
    hand run) leaves the body empty, as before.

    ``recreate_missing_hooks`` (UI-B10 fix round): the maintenance job turns
    it off, so an outdated hook whose file a person deleted is left even
    when they deleted it after the job looked."""
    home = Path(home)
    result = RecompileResult()
    from . import skill_scripts
    for notice in skill_scripts.audit(home):
        print(notice)
    # Gate r1 MAJOR-1 (§7.2a.5(4), multi-span): `recompile` takes several
    # sequential OUTERMOST ledger spans in one invocation (one per adopted
    # region in an `--adopt` run; per-target spans, then the final resync
    # batch, in a plain run) -- a concurrent producer crashing between two
    # of THIS run's own spans must not be reported as "this verb wrote
    # nothing" when an
    # earlier span of the SAME invocation plainly did. Appended once,
    # right after `_commit_ledger` lands, at every span that actually
    # commits (the ones that only stage a record entry for the later
    # batched resync commit below never append here -- nothing has
    # landed yet from them).
    span_commits: list[str] = []
    if only_records is not None:
        only_records = list(only_records)  # read twice below

    # S-133: a placed warning hook whose stored bytes the current
    # compiler no longer produces is regenerated first, and a deny guard's
    # older blank-input test replaced (ledger only); the hook re-apply below
    # writes the new bytes to the host.
    # An outdated one whose regeneration was refused, for ANY reason (a
    # person's edit, no examples, a failed replay, ...), is left: out of the
    # re-apply too (lane w5-activation, B1: a refused regeneration writes
    # nothing to that file).
    hand_edited_hooks: set[str] = set()
    pending_place: list[str] = []
    plan = HookPlan()
    if not _adopt_list(adopt):
        if repair_hook is not None:
            only_records = [repair_hook]
        plan = hook_plan or plan_hook_placements(home, only_records, repair_hook=repair_hook)
        if repair_hook is not None and not (
            repair_hook in plan.keys and any(k[0] == repair_hook for k in plan.entries)
        ):
            result.warnings.append(plan.error or plan.pending_left.get(repair_hook)
                                   or f"{repair_hook}: no pending hook to repair")
            return result
        if plan.error:
            result.warnings.append(f"hook placement check failed — {plan.error}")
        refresh = refresh_warn_hooks(
            home, only_records=only_records, commit_note=commit_note,
            earlier_commits=span_commits, recreate_missing=recreate_missing_hooks,
            plan=plan,
        )
        if refresh.commit_subject is not None:
            span_commits.append(refresh.commit_subject)
        result.hooks_regenerated = list(refresh.regenerated)
        result.hooks_refused = {**plan.pending_left, **refresh.refused}
        for rid, why in sorted(refresh.refused.items()):
            left = (
                "blocking guard not updated" if _is_deny_guard(home, rid)
                else "warning hook not regenerated"
            )
            result.warnings.append(f"{rid}: {left} — {why}")
            hand_edited_hooks.add(rid)
        pending_place = [rid for rid in plan.place
                         if rid not in refresh.regenerated and rid not in refresh.refused]
        for rid, why in sorted(plan.pending_left.items()):
            kind = "blocking guard" if _is_deny_guard(home, rid) else "warning hook"
            result.warnings.append(f"{rid}: pending {kind} not placed — {why}")
            hand_edited_hooks.add(rid)
        try:
            plan.settle(home, span_commits)
        except OSError as exc:
            result.warnings.append(f"could not update hook placements ({exc})")

    # Enumerate targets off ALL resolved records that ever landed in canon
    # (the ledger is the source of truth — targets are derived, never
    # listed anywhere else). RETIRED records (superseded/graduated) still
    # enumerate their DOC target: the regeneration reads only active
    # records, so revisiting is exactly what drops a stale line. Skipping
    # them (the pre-2026-07-17 shape) meant a target whose LAST record
    # retired was never revisited — the stale advisory lived forever.
    specs: dict[tuple[Path | None, Path | None], TargetSpec] = {}
    spec_owners: dict[tuple[Path | None, Path | None], set[str]] = {}
    ref_work: dict[tuple[Path, Path], tuple[TargetSpec, list[Record]]] = {}
    hook_work: list[tuple[Record, Path, Path, str, str]] = []  # record, host, abs, rel, mode
    hook_removals: list[tuple[Record, tuple[Path, Path, str, str]]] = []  # m-4
    for bucket in discover_buckets(home):
        resolved = bucket.path / "resolved"
        if not resolved.is_dir():
            continue
        for path in sorted(resolved.glob("lrn-*.md")):
            try:
                record = Record.from_path(path)
            except ledger_ops.UNREADABLE_RECORD_ERRORS as exc:
                # Sweep 2, R4 (2026-09-27): `except RecordError` alone let
                # one bad-bytes or unreadable file abort the WHOLE repair
                # (and a header that does not load, before records.py
                # wrapped it). Skipped like the compile readers skip it
                # (N9), and named: its canon line, if any, is not
                # rewritten by this run.
                if not isinstance(exc, RecordError) or isinstance(
                    exc, FrontmatterLoadError
                ):
                    result.warnings.append(
                        f"{path}: not readable as a record ({exc}) — skipped; "
                        "only a person can repair it"
                    )
                continue
            destination = (record.routing or {}).get("destination")
            if destination not in (
                "skill-md", "claude-md", "reference", "hook", "new-skill"
            ):
                continue
            # M-B: retired is the negation of domain.is_canon_live — the
            # SAME routed-and-not-superseded predicate compilers._eligible
            # and report's routed_live accumulation use, never a third
            # inline definition of "is this routing still live".
            retired = not domain.is_canon_live(record)
            if os.name == "nt" and destination == "hook":
                from .primitives.capabilities import hook_destination_refusal

                refusal = hook_destination_refusal(record.id)
                if refusal is not None:
                    result.warnings.append(f"{refusal}; its hook was not recompiled")
                    continue
            if destination == "hook":
                meta = (record.routing or {}).get("hook") or {}
                if retired:
                    # m-4: an interrupted (or historically missed) hook
                    # REMOVAL leaves the retired guard on disk — repair by
                    # removing it. No script_path recorded → nothing to do.
                    if not meta.get("script_path"):
                        continue
                    try:
                        removal = _hook_script_location(
                            home, record, result.warnings
                        )
                    except VerbError as exc:
                        result.warnings.append(f"{record.id}: {exc}")
                        continue
                    if removal is not None and removal[1].is_file():
                        hook_removals.append((record, removal))
                    continue
                # H-2 for hooks: re-APPLY the approved bytes from
                # routing.hook (never a regeneration from new inputs —
                # M3-2's verbatim rule holds here too).
                if not meta.get("script") or not meta.get("script_path"):
                    result.warnings.append(
                        f"{record.id}: hook-routed but routing.hook carries "
                        "no script — cannot repair; supersede + re-route"
                    )
                    continue
                try:
                    removal = _hook_script_location(home, record, result.warnings)
                except (VerbError, HostsError) as exc:
                    result.warnings.append(f"{record.id}: {exc}")
                    continue
                if removal is not None:
                    host_repo, script_abs, rel, hook_mode = removal
                    hook_work.append(
                        (record, host_repo, script_abs, rel, hook_mode)
                    )
                continue
            if destination == "reference":
                if retired:
                    # references are append-only history — a retired entry
                    # stays; there is nothing to regenerate or repair.
                    continue
                ref_name = (record.routing or {}).get("reference_file")
            elif destination == "new-skill":
                ref_name = (record.routing or {}).get("new_skill")
            else:
                ref_name = None
            try:
                spec = _resolve_target(
                    home,
                    bucket.path,
                    record.scope,
                    destination,
                    ref_name,
                    user_claude_md=user_claude_md,
                    check_dirty=False,
                    # A2 §4.4B: variant/rules_topic off the STORED routing
                    # block so a rules-routed record's target groups into
                    # its OWN topic file (`specs` below keys on
                    # (host_repo, target) — distinct topics must resolve
                    # to distinct paths, or recompile would merge every
                    # topic's records into one file). rules_paths is
                    # withheld here for the same reason as the retirement
                    # sites (no glob re-assertion outside selfcheck,
                    # §5.2) — moot regardless, since check_dirty=False
                    # already gates the glob check off.
                    variant=(record.routing or {}).get("variant"),
                    rules_topic=(record.routing or {}).get("rules_topic"),
                )
            except VerbError as exc:
                if retired and _retired_target_gone(home, bucket.path, record, destination):
                    # L6 (13 §4 item 2, amended 2026-10-31): a retired
                    # lesson whose host or skill is gone from disk has no
                    # file left to take its line out of. Nothing to do and
                    # nothing to tell anyone; counted once, never warned.
                    result.gone.append(record.id)
                    continue
                result.warnings.append(f"{record.id}: {exc}")
                continue
            if (
                retired
                and destination == "new-skill"
                and _retired_target_gone(home, bucket.path, record, destination)
            ):
                # L6 fix r1 (gate finding 3b): a new-skill target always
                # resolves (it names a path under the skills root whether or
                # not the plugin is there), so the gone check for it runs
                # here; left to the compile below, a deleted plugin's
                # SKILL.md warned "nothing to compile" on every run.
                result.gone.append(record.id)
                continue
            if destination == "reference":
                probe = reference_target_path(spec.refs_dir, spec.ref_name)
                entry = ref_work.setdefault((spec.host_path, probe), (spec, []))
                entry[1].append(record)
                continue
            if retired and spec.project_skill:
                # No live lesson will be added by this record. Do not bootstrap
                # an empty block in an absent file or after a mode change.
                try:
                    prior_skill_text = spec.project_skill.target.read_text(encoding="utf-8")
                except FileNotFoundError:
                    prior_skill_text = ""
                except (OSError, ValueError) as exc:
                    result.warnings.append(f"{record.id}: {exc}")
                    continue
                if BEGIN_MARKER not in prior_skill_text:
                    result.gone.append(record.id)
                    continue
            specs.setdefault((spec.host_path, spec.target), spec)
            spec_owners.setdefault((spec.host_path, spec.target), set()).add(record.id)

    # 2026-09-28 (follow-up 1): a moved record's OLD target -- the one it
    # resolved to in the bucket it left (`move_origins`) -- joins the
    # compile even when no record resolves there any more, and survives
    # the narrowing below. Resolved exactly as above, from the bucket's
    # own scope; the compile set is that bucket's, which no longer holds
    # the record, so its line leaves the file.
    moved_keys: set[tuple[Path | None, Path | None]] = set()
    for rid, old_bucket in moved_from:
        old_bucket = Path(old_bucket)
        try:
            now_path = find_record_path(home, rid)
            record = Record.from_path(now_path)
        except (LedgerOpsError, *ledger_ops.UNREADABLE_RECORD_ERRORS) as exc:
            result.warnings.append(f"{rid}: moved-from target not resolved ({exc})")
            continue
        routing = record.routing or {}
        destination = routing.get("destination")
        if destination not in ("skill-md", "claude-md", "new-skill"):
            continue  # references are append-only; hooks are not a doc target
        if now_path.parent.parent == old_bucket:
            continue  # it did not move
        try:
            spec = _resolve_target(
                home,
                old_bucket,
                _bucket_scope_literal(home, old_bucket),
                destination,
                routing.get("new_skill") if destination == "new-skill" else None,
                user_claude_md=user_claude_md,
                check_dirty=False,
                variant=routing.get("variant"),
                rules_topic=routing.get("rules_topic"),
            )
        except VerbError as exc:
            result.warnings.append(f"{rid}: moved-from target: {exc}")
            continue
        key = (spec.host_path, spec.target)
        specs.setdefault(key, spec)
        moved_keys.add(key)

    guarded = set(result.hooks_regenerated) | set(pending_place)
    # A nightly selection never falls through to a hand recompile's
    # unconditional repair, even if the lesson changed between phases.
    if plan.error:
        # A broken journal cannot authorize replacing anything. A full
        # hand recompile may still restore a missing approved script.
        hook_work = [w for w in hook_work
                     if hook_plan is None and only_records is None and recreate_missing_hooks
                     and _placed_hook_state(w[2], w[1]) is None]
    else:
        hook_work = [w for w in hook_work if w[0].id not in hand_edited_hooks
                     and (hook_plan is None or w[0].id in guarded)]

    if only_records is not None:
        # Sweep 2, R2 (2026-09-27): the narrow form steward/overseer crash
        # recovery uses to establish ONE recovered item's host result --
        # only the targets the named records resolve to (resolved exactly
        # as above, the way route resolves them) are compiled, committed
        # and judged; every other target is left alone for an ordinary
        # recompile. The compile SET of a kept target is still the full
        # ledger's (that is what the target must hold).
        wanted = set(only_records)
        specs = {
            k: v for k, v in specs.items()
            if spec_owners.get(k, set()) & wanted or k in moved_keys
        }
        ref_work = {
            k: v for k, v in ref_work.items() if any(r.id in wanted for r in v[1])
        }
        hook_work = [w for w in hook_work if w[0].id in wanted]
        hook_removals = [w for w in hook_removals if w[0].id in wanted]

    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        touched_hosts: list[Path] = []
        # N-6 (code gate r2 fold): every automatic drift-resync entry
        # written below (managed, reference, pointer, hook re-apply,
        # hook removal-repair) is ACCUMULATED here instead of committed
        # on the spot — one changed target used to mean one standalone
        # ledger commit, so a large repair run could emit many resync
        # commits in a single invocation. ONE combined commit fires at
        # the end of this function instead (right before the push loop),
        # covering everything this run touched. `--adopt`'s own commits
        # (just below) are SEPARATE, deliberate single-region human
        # actions, one commit each — never batched in here, and an adopt
        # run returns before this batch exists (S-83).
        resync_touched: list[Path] = []
        # REC11: an --adopt target re-records the ON-DISK region as
        # authoritative — the write is mode-agnostic (REC4: the record
        # covers git hosts too). S-83 (the user, 2026-10-08: "re-records
        # only that target and stops"): when any target is named, the
        # three adopt passes below are the WHOLE run; it returns after
        # them, before any render, append, pointer, hook or host leg.
        adopt_managed: set[Path] = set()
        adopt_pointer: set[Path] = set()
        adopt_reference: set[Path] = set()
        adopt_bare: list[Path] = []
        adopt_requested = _adopt_list(adopt)
        for raw in adopt_requested:
            text_ = str(raw)
            if text_.endswith("#pointer"):
                adopt_pointer.add(Path(text_[: -len("#pointer")]).resolve())
            elif text_.endswith("#reference"):
                adopt_reference.add(Path(text_[: -len("#reference")]).resolve())
            elif text_.endswith("#managed"):
                adopt_managed.add(Path(text_[: -len("#managed")]).resolve())
            else:
                adopt_bare.append(Path(text_).resolve())
        # Gate SH2b F1/F4: a shelf, and a pointer surface, are adoptable
        # whenever a lesson was EVER routed to that shelf -- live or
        # retired. A failed retirement can leave either region refused
        # with no live lesson left on it, and adopting is then the repair.
        # A bare path names a shelf when it is one, else a managed target.
        adopt_shelves, adopt_surfaces = (
            _reference_regions_for_adopt(home, user_claude_md)
            if adopt_pointer or adopt_reference or adopt_bare
            else ({}, {})
        )
        for bare in adopt_bare:
            (adopt_reference if bare in adopt_shelves else adopt_managed).add(bare)
        adopt_matched_managed: set[Path] = set()
        for surface in sorted(adopt_surfaces):
            if surface not in adopt_pointer:
                continue
            owner = adopt_surfaces[surface]
            try:
                region = compiled.region_bytes(surface.read_text(encoding="utf-8"), "pointer")
            except (OSError, UnicodeDecodeError, compiled.CompiledRecordError) as exc:
                result.entries.append(RecompileEntry(target=surface, changed=False, skipped=str(exc)))
                result.warnings.append(f"{surface}#pointer: --adopt: {exc}")
                continue
            if region is None:
                result.warnings.append(
                    f"{surface}#pointer: --adopt: no pointer region on disk — nothing to adopt"
                )
                continue
            slug = host_slug(home, owner.host_path, scope_kind=owner.scope_kind)
            host_label = (
                "(user scope — ~/.claude)" if owner.scope_kind == "user" else str(owner.host_path)
            )
            key = compiled.region_key(owner.host_path, surface, "pointer")
            if _already_adopted(home, slug, key, "pointer", compiled.sha256_hex(region)):
                result.warnings.append(
                    f"{surface}#pointer: --adopt: already accepted as it stands — nothing to adopt"
                )
                result.entries.append(RecompileEntry(target=surface, changed=False))
                continue
            with _ledger_write(home, earlier_commits=span_commits) as recovered:
                intents.announce_recovered(recovered)
                record_path = compiled.adopt_entry(
                    home, slug, key, region="pointer",
                    observed_hash=compiled.sha256_hex(region), nbytes=len(region),
                    host=host_label, mode=owner.mode,
                )
                adopt_subject = f"self-learn: recompile --adopt {key}"
                _commit_ledger(home, [record_path], adopt_subject)
            span_commits.append(adopt_subject)
            result.entries.append(RecompileEntry(target=surface, changed=True, commit_sha=None))
        for missing in sorted(adopt_pointer - set(adopt_surfaces)):
            result.warnings.append(
                f"{missing}#pointer: --adopt: no reference-routed pointer surface at this "
                "path — nothing adopted"
            )
        # Gate SH2b F1: a shelf's whole file is its `reference` region. Its
        # on-disk bytes are re-recorded exactly as a pointer adopt records
        # its block: the record entry only, in its own ledger commit, never
        # the file. S-83: the adopt run stops after this, so a live
        # lesson's entry missing from the adopted shelf is NOT appended
        # back here; the next plain `recompile`'s reference leg appends it
        # (it has no verdict gate; `compile_reference` is idempotent per
        # record id) and re-records the shelf from the adopted hash, so
        # record and disk agree again (`test_adopt_scope.py`).
        for shelf in sorted(adopt_reference & set(adopt_shelves)):
            owner = adopt_shelves[shelf]
            if not shelf.is_file():
                result.warnings.append(
                    f"{shelf}: --adopt: no shelf file on disk — nothing to adopt"
                )
                continue
            try:
                region = compiled.region_bytes(shelf.read_text(encoding="utf-8"), "reference")
            except (OSError, UnicodeDecodeError, compiled.CompiledRecordError) as exc:
                result.entries.append(RecompileEntry(target=shelf, changed=False, skipped=str(exc)))
                result.warnings.append(f"{shelf}: --adopt: {exc}")
                continue
            assert region is not None  # a whole-file region is never absent
            slug = host_slug(home, owner.host_path, scope_kind=owner.scope_kind)
            host_label = (
                "(user scope — ~/.claude)" if owner.scope_kind == "user" else str(owner.host_path)
            )
            key = compiled.region_key(owner.host_path, shelf, "reference")
            if _already_adopted(home, slug, key, "reference", compiled.sha256_hex(region)):
                result.warnings.append(
                    f"{shelf}: --adopt: already accepted as it stands — nothing to adopt"
                )
                result.entries.append(RecompileEntry(target=shelf, changed=False))
                continue
            with _ledger_write(home, earlier_commits=span_commits) as recovered:
                intents.announce_recovered(recovered)
                record_path = compiled.adopt_entry(
                    home, slug, key, region="reference",
                    observed_hash=compiled.sha256_hex(region), nbytes=len(region),
                    host=host_label, mode=owner.mode,
                )
                adopt_subject = f"self-learn: recompile --adopt {key}"
                _commit_ledger(home, [record_path], adopt_subject)
            span_commits.append(adopt_subject)
            result.entries.append(RecompileEntry(target=shelf, changed=True, commit_sha=None))
        for missing in sorted(adopt_reference - set(adopt_shelves)):
            result.warnings.append(
                f"{missing}#reference: --adopt: no lesson was ever routed to a shelf at this "
                "path — nothing adopted"
            )
        # The managed adopt finds its target by walking `specs` -- the
        # routed records' targets: that is what decides a path IS a
        # managed target, and yields its host, scope and mode. Only the
        # named specs are touched.
        for (host_repo, target), spec in sorted(
            specs.items(), key=lambda kv: str(kv[0][1])
        ):
            region_kind = _region_kind_for(spec)
            if not (
                adopt_managed
                and region_kind is not None
                and target is not None
                and target.resolve() in adopt_managed
            ):
                continue
            adopt_matched_managed.add(target.resolve())
            try:
                text = target.read_text(encoding="utf-8")
                region = compiled.region_bytes(text, region_kind)
            except (
                OSError,
                UnicodeDecodeError,
                compiled.CompiledRecordError,
            ) as exc:
                result.entries.append(
                    RecompileEntry(target=target, changed=False, skipped=str(exc))
                )
                result.warnings.append(f"{target}: --adopt: {exc}")
                continue
            if region is None:
                result.warnings.append(
                    f"{target}: --adopt: no {region_kind} region on disk "
                    "— nothing to adopt"
                )
                continue
            slug = host_slug(home, spec.host_path, scope_kind=spec.scope_kind)
            host_label = (
                "(user scope — ~/.claude)"
                if spec.scope_kind == "user"
                else str(spec.host_path)
            )
            key = compiled.region_key(spec.host_path, target, region_kind)
            # The pointer and shelf passes' no-op, here too: re-recording a
            # region the record already accepts only moves `at:`, so the
            # commit is either empty (same second: exit 6, half-written) or
            # a redundant adopt commit the run would also push.
            if _already_adopted(home, slug, key, region_kind, compiled.sha256_hex(region)):
                result.warnings.append(
                    f"{target}: --adopt: already accepted as it stands — nothing to adopt"
                )
                result.entries.append(RecompileEntry(target=target, changed=False))
                continue
            with _ledger_write(home, earlier_commits=span_commits) as recovered:
                intents.announce_recovered(recovered)
                record_path = compiled.adopt_entry(
                    home,
                    slug,
                    key,
                    region=region_kind,
                    observed_hash=compiled.sha256_hex(region),
                    nbytes=len(region),
                    host=host_label,
                    mode=spec.mode,
                )
                adopt_subject = f"self-learn: recompile --adopt {key}"
                _commit_ledger(home, [record_path], adopt_subject)
            span_commits.append(adopt_subject)
            result.entries.append(
                RecompileEntry(target=target, changed=True, commit_sha=None)
            )
        for missing in sorted(adopt_managed - adopt_matched_managed):
            result.warnings.append(
                f"{missing}: --adopt: no routed managed target at this "
                "path — nothing adopted"
            )
        if adopt_requested:
            # S-83 (the user, 2026-10-08: "`recompile --adopt <target>`
            # re-records only that target and stops"). Stopping here is
            # also what keeps an adopted region's bytes: a render after the
            # adopt would re-derive canonical content over the very bytes
            # just accepted, leaving the record's `sha256` naming bytes the
            # target no longer holds (REC11's original bug). The ledger
            # commit(s) are pushed as any single-commit verb pushes its own;
            # no host is committed to or pushed. A plain `recompile` does
            # the rest, against the adopted record.
            result.adopt_only = True
            if span_commits:
                result.ledger_push = _push_ledger(home, no_push)
            return result

        if only_records is None or marker_work is not None:
            if marker_recovery_pending(home):
                with _ledger_write(home, earlier_commits=span_commits) as recovered:
                    intents.announce_recovered(recovered)
                marker_work = None
            if marker_work is None:
                marker_work = leftover_markers(home)
            _recompile_markers(home, marker_work, result, span_commits, commit_note)
            specs = {key: spec for key, spec in specs.items()
                     if spec.mode == "git" or spec.target not in marker_work}

        for (_, target), spec in sorted(
            specs.items(), key=lambda kv: str(kv[0][1])
        ):
            host_repo = spec.host_path
            assert target is not None
            # Serialize the host write and its receipt with routes to this ledger.
            # A later writer must see both before it can publish newer bytes.
            with _ledger_write(home, earlier_commits=span_commits) as recovered:
                intents.announce_recovered(recovered)
                region_kind = _region_kind_for(spec)
                host_sha = None
                if spec.mode == "git":
                    with gitops.commit_lock(host_repo):
                        if target.is_file() and gitops.paths_dirty(host_repo, target):
                            result.entries.append(RecompileEntry(target, False, skipped="dirty"))
                            result.warnings.append(f"{target}: uncommitted changes — commit/stash, then re-run")
                            continue
                        observed_hash = _observe_region_hash(spec)
                        keep_rules = not _recompile_may_remove_rules(home, spec)
                        snapshot = _snapshot_host_files(_host_write_candidates(spec))
                        try:
                            _check_project_skill(spec, removal=False, writing=True)
                            rendered, host_paths = _apply_target(
                                home, spec, None, notes=result.warnings, keep_empty_rules=keep_rules,
                            )
                        except (CompileError, OSError, VerbError) as exc:
                            result.entries.append(RecompileEntry(target, False, skipped=str(exc)))
                            result.warnings.append(f"{target}: {exc}")
                            continue
                        if getattr(rendered, "changed", False) and host_paths:
                            rel = names.relative_key(host_repo, target)
                            try:
                                gitops.stage(host_repo, host_paths)
                                host_sha = gitops.commit(
                                    host_repo, f"self-learn: recompile {rel}", paths=host_paths
                                )
                            except gitops.GitOpsError as exc:
                                undone = _undo_host_write(spec.host_path, snapshot, host_paths)
                                _record_host_result(home, target, exc, snapshot=snapshot, rendered=rendered)
                                reason = f"{HOST_COMMIT_REFUSED}{exc} — {undone}"
                                result.entries.append(RecompileEntry(target, False, skipped=reason))
                                result.warnings.append(f"{target}: {reason}")
                                continue
                        _record_host_result(home, target)
                elif region_kind == "managed" and _nothing_to_write(home, spec):
                    continue
                else:
                    try:
                        _refuse_unsafe_plain_write(spec)
                        if region_kind is not None:
                            _abort_if_unsound(
                                home, spec.host_path, spec.mode, target, region_kind,
                                scope_kind=spec.scope_kind, spec=spec,
                            )
                    except VerbError as exc:
                        result.entries.append(RecompileEntry(target, False, skipped=str(exc)))
                        result.warnings.append(f"{target}: {exc}")
                        continue
                    observed_hash = _observe_region_hash(spec)
                    keep_rules = not _recompile_may_remove_rules(home, spec)
                    rendered, host_sha = _host_phase(
                        home, spec, "recompile", routed_record=None, note=None,
                        message=f"self-learn: recompile {target}", warnings=result.warnings,
                        user_push=not no_push, keep_empty_rules=keep_rules,
                    )

                changed = bool(getattr(rendered, "changed", False))
                section = rendered.section if isinstance(rendered, NewSkillApplyResult) else rendered
                if region_kind == "managed" and isinstance(section, SectionResult):
                    removed = spec.variant == "rules" and section.text == "" and not target.exists()
                    expected = compiled.region_bytes(section.text, "managed")
                    if changed or removed or _canonical_region_needs_receipt(home, spec, observed_hash, expected):
                        record_path = _resync_region_entry(
                            home, host_path=spec.host_path, scope_kind=spec.scope_kind,
                            mode=spec.mode, target=target, region_kind="managed",
                            expected=expected, observed_hash=observed_hash,
                            by=f"recompile {target}", delete=removed,
                        )
                        if record_path is not None and record_path not in resync_touched:
                            resync_touched.append(record_path)
                result.entries.append(RecompileEntry(target, changed, commit_sha=host_sha))
                if host_sha is not None and host_repo not in touched_hosts:
                    touched_hosts.append(host_repo)

        # Reference targets: re-append every routed record (idempotent per
        # record id), commit the file ONCE if anything landed; ALSO the
        # backfill mechanism (U-pointer §3.7): every host visited here
        # already resolved `spec.pointer_surface` for free, so the R14
        # shape — every entry already appended, `applied` False, the OLD
        # code `continue`d past the whole entry — is exactly where the
        # pointer write now happens instead of being silently skipped.
        for (host_repo, probe), (spec, records) in sorted(
            ref_work.items(), key=lambda kv: str(kv[0][1])
        ):
            # G1: a plain host has no `git status` to consult (the managed
            # leg above never asks it either) -- its gate is the plain-host
            # write guard instead, for the shelf here and the pointer
            # surface below.
            if spec.mode == "plain":
                try:
                    _refuse_unsafe_plain_paths([probe], skills_root=_skills_root_of(spec))
                except VerbError as exc:
                    result.entries.append(
                        RecompileEntry(target=probe, changed=False, skipped=str(exc))
                    )
                    result.warnings.append(f"{probe}: {exc}")
                    continue
            elif probe.is_file() and gitops.paths_dirty(host_repo, probe):
                result.entries.append(
                    RecompileEntry(target=probe, changed=False, skipped="dirty")
                )
                result.warnings.append(
                    f"{probe}: uncommitted changes — commit/stash, then re-run"
                )
                continue
            # §3.7 step 1: a dirty pointer surface is skipped LOUDLY,
            # BEFORE the lock, but the record appends below still
            # proceed — the two repairs are independent, and a human's
            # uncommitted SKILL.md edit is no reason to withhold canon
            # from LEARNINGS.md.
            # (An adopted pointer region needs no skip here: an adopt run
            # returns before this leg, S-83.)
            skip_pointer = False
            pointer_refusal: str | None = None
            # Gate G1b F1: the pointer file is judged only when this recompile
            # would WRITE it -- the route's own rule (`_pointer_write_needed`).
            # A tracked pointer that already names the shelf is left alone, so
            # a route and the recompile its crash recovery runs agree.
            if (
                spec.mode == "plain"
                and spec.pointer_surface is not None
                and not skip_pointer
                and _pointer_write_needed(spec)
            ):
                try:
                    _refuse_unsafe_plain_paths(
                        [spec.pointer_surface], skills_root=_skills_root_of(spec)
                    )
                except VerbError as exc:
                    pointer_refusal = str(exc)
            if pointer_refusal is not None:
                assert spec.pointer_surface is not None  # set with pointer_refusal above
                result.entries.append(
                    RecompileEntry(
                        target=spec.pointer_surface, changed=False, skipped=pointer_refusal
                    )
                )
                result.warnings.append(f"{spec.pointer_surface}: {pointer_refusal}")
                skip_pointer = True
            elif (
                spec.mode == "git"
                and spec.pointer_surface is not None
                and spec.pointer_surface.is_file()
                and gitops.paths_dirty(host_repo, spec.pointer_surface)
            ):
                result.entries.append(
                    RecompileEntry(
                        target=spec.pointer_surface, changed=False, skipped="dirty"
                    )
                )
                result.warnings.append(
                    f"{spec.pointer_surface}: uncommitted changes — "
                    "commit/stash, then re-run"
                )
                skip_pointer = True
            # The lock ENCLOSES the compile loop (audit 2026-07-16 round 7
            # MAJOR 3): ``compile_reference`` APPENDS to the references
            # file, which is TRACKED in the host — the one shape a racing
            # autostash does not leave alone (verified: autostash leaves
            # conflict markers in tracked modifications; untracked files
            # survive, which is why the teach/worker/miner windows are the
            # benign ones and this was not). It used to open at the commit
            # below, asymmetric with the managed-file path above, which
            # correctly wraps ``_apply_target``. Same rule, both paths:
            # lock before the first mutation of the repo.
            # D-3 (code gate r1 fold): observe the region hashes BEFORE
            # this loop's first mutation of either file, same reasoning
            # as D-2 (REC13: `based_on_sha256` is the state THIS write
            # is based on, never a later re-read). `probe` is the
            # reference file; `spec.pointer_surface` may be absent.
            ref_observed_before = _observe_region_hash_at(probe, "reference")
            ptr_observed_before = (
                _observe_region_hash_at(spec.pointer_surface, "pointer")
                if spec.pointer_surface is not None
                else None
            )
            # `host_lock` is `commit_lock`'s own file for a git host (UN8);
            # for a plain host it is the host's real lock (G1: `commit_lock`
            # refuses outright on a plain host outside any repo).
            with gitops.host_lock(host_repo, spec.mode):  # ledger→host order
                if spec.mode == "plain":
                    # G1: each file's ignore line before its first write.
                    try:
                        _ensure_plain_excludes(
                            [probe]
                            + (
                                [spec.pointer_surface]
                                if spec.pointer_surface is not None
                                and not skip_pointer
                                # asked again under the lock (G1b F1)
                                and _pointer_write_needed(spec)
                                else []
                            ),
                            skills_root=_skills_root_of(spec),
                        )
                    except (VerbError, gitops.GitOpsError) as exc:
                        result.entries.append(
                            RecompileEntry(target=probe, changed=False, skipped=str(exc))
                        )
                        result.warnings.append(f"{probe}: {exc}")
                        continue
                ref_snapshot = _snapshot_host_files(
                    [probe]
                    + ([spec.pointer_surface] if spec.pointer_surface is not None else [])
                )
                applied = False
                failed = False
                added: list[str] = []
                present: list[str] = []
                for record in sorted(records, key=lambda r: r.id):
                    try:
                        ref_result = compile_reference(
                            spec.refs_dir, record, dest=spec.ref_name
                        )
                    except (CompileError, OSError) as exc:
                        result.warnings.append(f"{record.id}: {exc}")
                        failed = True
                        continue
                    if ref_result.applied or ref_result.created:
                        added.append(record.id)
                        applied = True
                    else:
                        present.append(record.id)
                if spec.mode == "git" and present:
                    _record_host_result(home, probe, ids=present, reference=True)

                # §3.7 step 2: the pointer write — this IS the R14 backfill.
                # `UnicodeDecodeError` is a `ValueError`, not an `OSError`
                # (measured, §8-X13): omitting it here lets one undecodable
                # SKILL.md propagate out of this loop, out of `recompile()`
                # entirely, and abort the WHOLE nightly repair batch (r2
                # BLOCKER 2) — every host after the bad one silently
                # unrepaired. `create` is True only at project scope, same
                # posture as the route path.
                pointer_changed = False
                if spec.pointer_surface is not None and not skip_pointer:
                    try:
                        pointer = apply_pointer(
                            spec.pointer_surface,
                            probe,
                            label=POINTER_LABELS[spec.scope_kind],
                            create=spec.scope_kind == "project",
                            names_base=_pointer_names_base(home, spec),
                        )
                    except (CompileError, OSError, UnicodeDecodeError) as exc:
                        result.warnings.append(f"{spec.pointer_surface}: {exc}")
                    else:
                        pointer_changed = pointer.changed
                        if not pointer_changed and spec.mode == "git":
                            _record_host_result(home, spec.pointer_surface, ids=added + present, reference=True)

                if not applied and not pointer_changed:
                    if not failed:
                        result.entries.append(
                            RecompileEntry(target=probe, changed=False)
                        )
                    continue

                # §3.7 step 3: the two files get ONE commit each, both
                # inside this same lock — the append commit is byte-for-
                # byte what it was before this unit; the pointer commit is
                # new. `touched_hosts` (the push loop's own iterable) gets
                # `host_repo` on EITHER commit — a leg that skips this
                # would leave the whole backfill committed and never
                # pushed (r2 NOTE 9, criterion E8).
                if spec.mode != "git":
                    # G1: a plain host is never committed to (PLAIN11/H-j)
                    # -- this leg used to stage and commit regardless of
                    # mode, which in a plain host that is a git repo
                    # committed the shelf into the user's history, and with
                    # the shelf now ignored would fail and undo the repair.
                    if applied:
                        result.entries.append(RecompileEntry(target=probe, changed=True))
                    if pointer_changed:
                        assert spec.pointer_surface is not None
                        result.entries.append(
                            RecompileEntry(target=spec.pointer_surface, changed=True)
                        )
                elif applied:
                    rel = names.relative_key(host_repo, probe)
                    try:
                        gitops.stage(host_repo, [probe])
                        sha = gitops.commit(
                            host_repo, f"self-learn: recompile {rel}", paths=[probe]
                        )
                    except gitops.GitOpsError as exc:
                        # Sweep 2, R3: see the managed-target leg above.
                        undone = _undo_host_write(host_repo, ref_snapshot, [probe])
                        _record_host_result(home, probe, exc, ids=added, reference=True)
                        reason = f"{HOST_COMMIT_REFUSED}{exc} — {undone}"
                        result.entries.append(
                            RecompileEntry(target=probe, changed=False, skipped=reason)
                        )
                        result.warnings.append(f"{probe}: {reason}")
                        applied = False
                    else:
                        _record_host_result(home, probe, ids=added, reference=True)
                        result.entries.append(
                            RecompileEntry(target=probe, changed=True, commit_sha=sha)
                        )
                        if host_repo not in touched_hosts:
                            touched_hosts.append(host_repo)

                if pointer_changed and spec.mode == "git":
                    pointer_surface = spec.pointer_surface
                    assert pointer_surface is not None
                    prel = names.relative_key(host_repo, pointer_surface)
                    try:
                        gitops.stage(host_repo, [pointer_surface])
                        psha = gitops.commit(
                            host_repo,
                            f"self-learn: pointer {prel}",
                            paths=[pointer_surface],
                        )
                    except gitops.GitOpsError as exc:
                        undone = _undo_host_write(
                            host_repo, ref_snapshot, [pointer_surface]
                        )
                        _record_host_result(home, pointer_surface, exc, ids=added + present, reference=True)
                        reason = f"{HOST_COMMIT_REFUSED}{exc} — {undone}"
                        result.entries.append(
                            RecompileEntry(
                                target=pointer_surface, changed=False, skipped=reason
                            )
                        )
                        result.warnings.append(f"{pointer_surface}: {reason}")
                        pointer_changed = False
                    else:
                        _record_host_result(home, pointer_surface, ids=added + present, reference=True)
                        result.entries.append(
                            RecompileEntry(
                                target=pointer_surface,
                                changed=True,
                                commit_sha=psha,
                            )
                        )
                        if host_repo not in touched_hosts:
                            touched_hosts.append(host_repo)

            # D-3 (code gate r1 fold): resync the compile record for the
            # `reference`/`pointer` region kinds too — mirrors D-2's fix
            # for `managed` targets, closing the same latent
            # false-`edited`-refusal channel (REC2/REC4) for these two
            # kinds. Unlike `route()` (fully predictive: one record, one
            # ledger commit, never-yet-written bytes), `recompile` here
            # writes for REAL, in a loop over MANY records, before any
            # resync happens — so this reads the ACTUAL post-write bytes
            # off disk rather than predicting them. Each resync is its
            # own standalone ledger commit (never riding the host's own
            # commit just made above — that landed in a DIFFERENT repo),
            # same subject convention M-10/D-2 established.
            if applied:
                try:
                    ref_expected = compiled.region_bytes(
                        probe.read_text(encoding="utf-8"), "reference"
                    )
                except (OSError, UnicodeDecodeError, compiled.CompiledRecordError):
                    ref_expected = None
                if ref_expected is not None:
                    with _ledger_write(home, earlier_commits=span_commits) as recovered:
                        intents.announce_recovered(recovered)
                        ref_record_path = _resync_region_entry(
                            home,
                            host_path=spec.host_path,
                            scope_kind=spec.scope_kind,
                            mode=spec.mode,
                            target=probe,
                            region_kind="reference",
                            expected=ref_expected,
                            observed_hash=ref_observed_before,
                            by=f"recompile {probe}",
                        )
                        # N-6 (code gate r2 fold): batched, see
                        # `resync_touched` above.
                        if ref_record_path is not None and ref_record_path not in resync_touched:
                            resync_touched.append(ref_record_path)
            if pointer_changed:
                pointer_surface = spec.pointer_surface
                assert pointer_surface is not None
                try:
                    ptr_expected = compiled.region_bytes(
                        pointer_surface.read_text(encoding="utf-8"), "pointer"
                    )
                except (OSError, UnicodeDecodeError, compiled.CompiledRecordError):
                    ptr_expected = None
                if ptr_expected is not None:
                    with _ledger_write(home, earlier_commits=span_commits) as recovered:
                        intents.announce_recovered(recovered)
                        ptr_record_path = _resync_region_entry(
                            home,
                            host_path=spec.host_path,
                            scope_kind=spec.scope_kind,
                            mode=spec.mode,
                            target=pointer_surface,
                            region_kind="pointer",
                            expected=ptr_expected,
                            observed_hash=ptr_observed_before,
                            by=f"recompile {probe}",
                        )
                        # N-6 (code gate r2 fold): batched, see
                        # `resync_touched` above.
                        if ptr_record_path is not None and ptr_record_path not in resync_touched:
                            resync_touched.append(ptr_record_path)

        # Hook scripts: re-apply the APPROVED bytes where missing, edited,
        # or stripped of the executable bit (a hook two-phase interruption
        # is exactly a missing script — H-2's repair must cover it).
        for record, host_repo, script_abs, rel, hook_mode in sorted(
            hook_work, key=lambda item: str(item[2])
        ):
            # Avoid opening a replacement FIFO or following a link in
            # either the snapshot or the drift observer.
            if (plan.error or record.id in plan.observed) and _placed_hook_state(script_abs, host_repo) in (
                "a link", "unreadable"
            ):
                result.entries.append(RecompileEntry(
                    target=script_abs, changed=False, skipped=HOOK_FILE_CHANGED_LATE
                ))
                continue
            # U-hostmode: a plain host has no `git status` to consult —
            # the dirty gate is git-only, unchanged for git (UN2/UN3).
            if (
                hook_mode == "git"
                and script_abs.is_file()
                and gitops.paths_dirty(host_repo, script_abs)
            ):
                result.entries.append(
                    RecompileEntry(target=script_abs, changed=False, skipped="dirty")
                )
                result.warnings.append(
                    f"{script_abs}: uncommitted changes — commit/stash, then re-run"
                )
                continue
            sha = None
            # D-3 completion (code gate r1 fold, coordinator ruling
            # 2026-08-28): observe BEFORE the write, same reasoning as
            # every other resync in this function (REC13: `based_on_
            # sha256` is the state THIS write is based on).
            script_observed_before = _observe_region_hash_at(script_abs, "script")
            # `host_lock(path, "git")` is byte-identical to `commit_lock`'s
            # own path (UN8) — this widens to plain without moving the
            # git-mode lock at all.
            with gitops.host_lock(host_repo, hook_mode):  # ledger→host order
                if hook_mode == "plain":
                    # G1: a plain host's script must be one git ignores --
                    # its line first, or the script is left alone, loudly.
                    try:
                        _ensure_plain_excludes(
                            [script_abs],
                            skills_root=(
                                host_repo if _hook_scope_kind(record) == "skill" else None
                            ),
                        )
                    except (VerbError, gitops.GitOpsError) as exc:
                        result.entries.append(
                            RecompileEntry(target=script_abs, changed=False, skipped=str(exc))
                        )
                        result.warnings.append(f"{script_abs}: {exc}")
                        continue
                hook_snapshot = _snapshot_host_files([script_abs])
                script_text = (record.routing or {})["hook"]["script"]
                protected = record.id in guarded
                # A crash can also leave a completed placement awaiting
                # confirmation. Its bytes may change after that observation.
                changed_after_confirmation = (
                    not protected and record.id in plan.observed and (
                        plan.keys[record.id] != (record.id, str(host_repo), rel)
                        or _placed_hook_state(script_abs, host_repo) != plan.observed[record.id]
                    )
                )
                problem = HOOK_FILE_CHANGED_LATE if changed_after_confirmation else None
                if protected or plan.error:
                    problem = _placement_problem(
                        home, plan, record, host_repo, script_abs, rel, script_text
                    )
                if problem:
                    result.entries.append(
                        RecompileEntry(target=script_abs, changed=False, skipped=problem)
                    )
                    continue
                try:
                    apply_result = _write_hook_script(script_abs, script_text)
                except OSError as exc:
                    if not protected:
                        raise
                    # This hook stays pending (`_confirm_regenerated`); the
                    # others are still placed.
                    result.entries.append(
                        RecompileEntry(
                            target=script_abs, changed=False,
                            skipped=f"cannot write {script_abs} ({exc.strerror or exc})",
                        )
                    )
                    continue
                if not apply_result.changed:
                    if hook_mode == "git":
                        _record_host_result(home, script_abs)
                    result.entries.append(
                        RecompileEntry(target=script_abs, changed=False)
                    )
                    continue
                if hook_mode == "git":
                    try:
                        gitops.stage(host_repo, [script_abs])
                        sha = gitops.commit(
                            host_repo,
                            f"self-learn: recompile {rel}",
                            paths=[script_abs],
                        )
                    except gitops.GitOpsError as exc:
                        # Sweep 2, R3: see the managed-target leg above.
                        undone = _undo_host_write(
                            host_repo, hook_snapshot, [script_abs]
                        )
                        _record_host_result(home, script_abs, exc, ids=[record.id])
                        reason = f"{HOST_COMMIT_REFUSED}{exc} — {undone}"
                        result.entries.append(
                            RecompileEntry(
                                target=script_abs, changed=False, skipped=reason
                            )
                        )
                        result.warnings.append(f"{script_abs}: {reason}")
                        continue
                    _record_host_result(home, script_abs)
            result.hooks_reapplied.append(record.id)
            # D-3 completion: resync the record to the APPROVED bytes
            # this leg just (re-)applied — a standalone ledger commit,
            # same subject convention M-10/D-2/D-3 established, never
            # riding the host's own commit just made above (a DIFFERENT
            # repo).
            script_expected = (record.routing or {})["hook"]["script"].encode("utf-8")
            with _ledger_write(home, earlier_commits=span_commits) as recovered:
                intents.announce_recovered(recovered)
                script_record_path = _resync_region_entry(
                    home,
                    host_path=host_repo,
                    scope_kind=_hook_scope_kind(record),
                    mode=hook_mode,
                    target=script_abs,
                    region_kind="script",
                    expected=script_expected,
                    observed_hash=script_observed_before,
                    by=f"recompile {script_abs}",
                )
                # N-6 (code gate r2 fold): batched, see `resync_touched`
                # above.
                if script_record_path is not None and script_record_path not in resync_touched:
                    resync_touched.append(script_record_path)
            result.entries.append(
                RecompileEntry(target=script_abs, changed=True, commit_sha=sha)
            )
            if sha is not None and host_repo not in touched_hosts:
                touched_hosts.append(host_repo)

        # m-4: RETIRED hook records whose script still exists — an
        # interrupted removal (or a pre-fix retirement) left the guard on
        # disk. Same removal flow as the verbs; the un-registration
        # reminder lands in warnings so a repair run is never silent.
        for record, removal in sorted(
            hook_removals, key=lambda item: str(item[1][1])
        ):
            host_repo, script_abs, rel, removal_mode = removal
            if removal_mode == "git" and gitops.paths_dirty(host_repo, script_abs):
                result.entries.append(
                    RecompileEntry(target=script_abs, changed=False, skipped="dirty")
                )
                result.warnings.append(
                    f"{script_abs}: uncommitted changes — commit/stash, then re-run"
                )
                continue
            removal_notes: list[str] = []
            sha = _remove_hook_script(
                home, removal, record.id, None, result.warnings, removal_notes
            )
            result.warnings.extend(removal_notes)
            # D-3 completion (code gate r1 fold, coordinator ruling
            # 2026-08-28): `_remove_hook_script` returns `None` for
            # THREE different reasons (already absent, a successful
            # plain-mode unlink, and a genuine failure) — `sha is not
            # None` cannot distinguish "removed" from "removal failed".
            # `script_abs.is_file()` after the call is the reliable
            # signal: only clear the record entry when the script is
            # ACTUALLY gone, never on a failed removal that left it in
            # place (that would wrongly hide a still-present script
            # behind a deleted entry).
            if not script_abs.is_file():
                with _ledger_write(home, earlier_commits=span_commits) as recovered:
                    intents.announce_recovered(recovered)
                    removal_record_path = _resync_region_entry(
                        home,
                        host_path=host_repo,
                        scope_kind=_hook_scope_kind(record),
                        mode=removal_mode,
                        target=script_abs,
                        region_kind="script",
                        expected=None,
                        observed_hash=None,
                        delete=True,
                        by=f"recompile {script_abs}",
                    )
                    # N-6 (code gate r2 fold): batched, see
                    # `resync_touched` above.
                    if removal_record_path is not None and removal_record_path not in resync_touched:
                        resync_touched.append(removal_record_path)
            result.entries.append(
                RecompileEntry(
                    target=script_abs, changed=sha is not None, commit_sha=sha,
                    # 2026-09-28: a removal refused or failed is reported
                    # as a skip (its warning says why); the script is back
                    # on disk, so the next recompile retries it.
                    skipped=(
                        "hook removal not done — still owed"
                        if script_abs.is_file() else None
                    ),
                )
            )
            if sha is not None and host_repo not in touched_hosts:
                touched_hosts.append(host_repo)

        # N-6 (code gate r2 fold): the ONE combined resync commit for
        # this ENTIRE invocation — every write accumulated above
        # (managed, reference, pointer, hook re-apply, hook removal-
        # repair; an `--adopt` run never gets here, S-83). A no-op run
        # (nothing drifted) commits nothing, same as always. `compiled/*.yaml` is inside `_RECONCILABLE_HOME` (RCN1),
        # so a failure between one entry's write and this final commit
        # leaves an uncommitted record file the reconcile mechanism
        # sweeps — never a lost write, same failure-mode reasoning the
        # per-target commits already relied on.
        if resync_touched:
            with _ledger_write(home, earlier_commits=span_commits) as recovered:
                intents.announce_recovered(recovered)
                # A route between target spans can already have committed the
                # shared host receipt. An empty batch is then complete.
                gitops.stage_and_commit(
                    home, resync_touched,
                    f"self-learn: recompile resync record(s) ({len(resync_touched)})",
                    commit_note, allow_empty=True,
                )

        if not no_push:
            # Outside every lock (a push touches no index); the rebase
            # fallback takes the HOST's own lock inside push_with_retry.
            for host_repo in touched_hosts:
                gitops.push_if_remote(host_repo)
    except BaseException as exc:
        # The ledger already holds the refreshed scripts. Record the ones
        # this run did not place, or no later run would know to place them.
        try:
            _confirm_regenerated(
                home, result, plan, pending_place, span_commits
            )
        except Exception as second:  # noqa: BLE001 -- the first error is the one to raise
            exc.add_note(f"the hooks still to place could not be recorded ({second})")
        raise
    finally:
        hold.release()
    _confirm_regenerated(
        home, result, plan, pending_place, span_commits
    )
    if os.name == "nt" and not plan.error:
        _refresh_rule_files(home, result, only_records, span_commits)
    return result


def _placement_problem(home: Path, plan: HookPlan, record: Record, host: Path,
                       target: Path, rel: str, script: str) -> str | None:
    """Last check under the host lock. Never acquire the ledger lock here."""
    try:
        path = ledger_ops.find_record_path(home, record.id)
        current = Record.from_path(path)
        where = _hook_script_location(home, current, [])
        if not (
            where is not None and where[:3] == (host, target, rel)
            and domain.is_canon_live(current) and current.routing == record.routing
        ):
            return "the hook record or placement changed during the run"
        if gitops.paths_dirty(home, path):
            return "the hook record has uncommitted changes"
        if plan.error:
            return None if _placed_hook_state(target, host) is None else HOOK_FILE_CHANGED_LATE
        if _hook_path_commit(host, rel, where[3]) != plan.host_commits[record.id]:
            return "the hook's Git history changed during the run"
        key = plan.keys[record.id]
        entry = plan.entries[key]
        if (key != (record.id, str(host), rel) or hook_pending.read(home).get(key) != entry
                or compiled.sha256_hex(script.encode()) != entry["target"]):
            return "the pending placement changed during the run"
    except (HostsError, VerbError, LedgerOpsError, gitops.GitOpsError,
            OSError, *ledger_ops.UNREADABLE_RECORD_ERRORS):
        return "cannot verify the hook record or pending placement"
    if _placed_hook_state(target, host) not in (plan.observed[record.id], entry["target"]):
        return HOOK_FILE_CHANGED_LATE
    return None


def _confirm_regenerated(
    home: Path,
    result: RecompileResult,
    plan: HookPlan,
    pending_place: list[str],
    span_commits: list[str],
) -> None:
    """Confirm only this run's destinations. Never widen permission after failure."""
    confirmed: list[str] = []
    placed: list[str] = []
    completed: hook_pending.Entries = {}
    for rid in [*result.hooks_regenerated, *pending_place]:
        key = plan.keys[rid]
        entry = plan.entries[key]
        target = Path(key[1]) / key[2]
        skipped = [e.skipped for e in result.entries if e.target == target and e.skipped]
        state = _placed_hook_state(target, Path(key[1]))
        if state == entry["target"] and not skipped:
            (placed if rid in pending_place else confirmed).append(rid)
            completed[key] = entry
            continue
        why = " ".join(str(skipped[0]).split()) if skipped else "the host file was not written"
        result.hooks_pending[rid] = why
        done = (
            "blocking guard updated" if _is_deny_guard(home, rid) else "warning hook regenerated"
        )
        result.warnings.append(
            f"{rid}: {done} in the ledger, host write pending — {why}; "
            "the next maintenance run (or recompile) places it, if its file is as "
            "self-learn left it"
        )
        try:
            hook_pending.record(
                home, key, entry, why=why, earlier_commits=span_commits,
                refused=state != plan.observed[rid] or why == HOOK_FILE_CHANGED_LATE,
            )
        except OSError as exc:
            result.warnings.append(f"{rid}: could not update pending hook ({exc})")
    result.hooks_regenerated = confirmed
    result.hooks_placed = placed
    result.hooks_reapplied = [
        rid for rid in dict.fromkeys(result.hooks_reapplied)
        if rid not in confirmed and rid not in placed
    ]
    try:
        hook_pending.drop(home, completed, earlier_commits=span_commits)
    except OSError as exc:
        result.warnings.append(f"could not confirm hook placements ({exc})")


def _refresh_rule_files(
    home: Path, result: RecompileResult, only_records: Iterable[str] | None,
    span_commits: list[str],
) -> None:
    """Native Windows (lane w5-activation, fix round 3): an activated guard
    runs its RULE FILE, not the host script, so every recompile compares
    each live guard's rule file with the rule its approved script produces
    and rewrites it when behind (:func:`hook_activation.refresh_rule_file`,
    which also verifies it as the doctor does). Nothing is remembered
    between runs: a refresh that fails is a warning now, the doctor's hooks
    row FAILs the stale or missing rule meanwhile, and the next recompile
    that covers the record tries again. *only_records* limits it as it
    limits the rest of the run. Never raises."""
    from . import hook_activation, selfcheck

    wanted = set(only_records) if only_records is not None else None
    claude_dir = selfcheck.claude_runtime_dir()
    guards: list[Record] = []
    for bucket in discover_buckets(home):
        for path in sorted((bucket.path / "resolved").glob("lrn-*.md")):
            try:
                record = Record.from_path(path)
            except ledger_ops.UNREADABLE_RECORD_ERRORS:
                continue  # recompile's own walk names it
            routing = record.routing or {}
            meta = routing.get("hook")
            if (
                (wanted is None or record.id in wanted)
                and record.id not in result.hooks_refused
                and record.id not in result.hooks_pending
                and routing.get("destination") == "hook"
                and domain.is_canon_live(record)
                and isinstance(meta, dict) and meta.get("script")
            ):
                guards.append(record)
    if not guards:
        return
    try:
        with _ledger_write(home, earlier_commits=span_commits) as recovered:
            intents.announce_recovered(recovered)
            for record in guards:
                try:
                    problem = hook_activation.refresh_rule_file(home, record, claude_dir)
                except Exception as exc:  # noqa: BLE001 -- report, never abort a finished recompile
                    problem = (f"{record.id}: its rule file could not be refreshed "
                               f"({type(exc).__name__}: {exc}) — run `self-learn hook "
                               f"activate {record.id}`")
                if problem is not None:
                    result.warnings.append(problem)
    except Exception as exc:  # noqa: BLE001 -- the ledger lock itself; same rule
        result.warnings.append(f"rule files not refreshed ({type(exc).__name__}: {exc}) — "
                               "the next recompile tries again")


@dataclass(frozen=True)
class BucketPruneResult:
    """Outcome of ``bucket prune`` (U-verbs S-54 / §4.6, HOST4). ``pruned``
    lists the removed (or, under ``dry_run``, WOULD-remove) bucket
    directories — ABSOLUTE paths (Minor, code gate r1: this docstring
    used to say "relative to *home*", which was simply wrong;
    :func:`ledger.discover_buckets` builds ``Bucket.path`` via
    ``home.glob(...)`` off an already-absolute ``home``, so every path
    here is absolute, matching what a caller would need to act on it
    directly without re-joining ``home``). ``dry_run=True`` writes
    nothing, takes no lock, holds no sentinel (DRY3's own discipline,
    reused here)."""

    pruned: list[Path]
    dry_run: bool
    commit_sha: str | None = None
    push: gitops.PushResult | None = None


def _bucket_is_empty(bucket_dir: Path) -> bool:
    """HOST4's own definition of empty: no ``lrn-*.md`` in ``pending/``
    or ``resolved/``, no FILE at all under ``proposals/``, and nothing
    else in the bucket but ``meta.yaml`` and empty directories. A bucket
    holding an orphan proposal (no record) is **not** empty — pruning it
    would lose that proposal (M51's own guard; §2.6 measured 2 such
    buckets live)."""
    if bucket_dir.is_symlink() or not bucket_dir.is_dir():
        return False
    for entry in bucket_dir.rglob("*"):
        if entry.is_symlink():
            return False
        if entry.is_dir():
            continue
        if entry != bucket_dir / "meta.yaml" or not entry.is_file():
            return False
    return True


def bucket_prune(
    home: Path | str, *, dry_run: bool = False, no_push: bool = False
) -> BucketPruneResult:
    """``self-learn bucket prune`` (U-verbs S-54 / §4.6, HOST4): remove
    every record-less, proposal-less bucket directory under
    ``projects/``, ``skills/`` and ``user/`` — one ledger commit
    ``self-learn: bucket prune <n> empty bucket(s)``. ``--dry-run``
    reports the list and writes nothing, takes no lock, holds no
    sentinel. **Never prunes the ``user/`` bucket** (HOST4) — the one
    bucket that must always exist."""
    home = Path(home)
    candidates = [
        b for b in discover_buckets(home)
        if b.scope != "user" and _bucket_is_empty(b.path)
    ]
    if dry_run:
        return BucketPruneResult(pruned=[b.path for b in candidates], dry_run=True)
    if not candidates:
        return BucketPruneResult(pruned=[], dry_run=False)
    from .ledger_ops import _remove_file

    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            candidates = [b for b in candidates if _bucket_is_empty(b.path)]
            if not candidates:
                return BucketPruneResult(pruned=[], dry_run=False)
            message = f"self-learn: bucket prune {len(candidates)} empty bucket(s)"
            touched: list[Path] = []
            removed_untracked: list[Path] = []
            for b in candidates:
                meta = b.path / "meta.yaml"
                try:
                    if not _remove_file(home, meta):
                        continue
                    if gitops.known_paths(home, [meta]):
                        touched.append(meta)
                    else:
                        removed_untracked.append(meta)
                except gitops.GitOpsError as exc:
                    # M-D fold r3 (MINOR): built HERE, not inside
                    # `_remove_file` — this loop is the only place that
                    # holds `touched`, the earlier buckets' removals
                    # already staged in this same sequence. Naming only
                    # `meta` (the FAILING path) would leave an operator
                    # who runs the repair literally with those earlier
                    # deletions still sitting uncommitted.
                    raise gitops.HalfWrittenError.for_commit(
                        home, message, [*touched, meta], exc
                    ) from exc
            if touched:
                _, sha = _commit_ledger(home, touched, message, None)
            else:
                try:
                    sha = gitops.commit_empty(home, message)
                except gitops.GitOpsError as exc:
                    if not removed_untracked:
                        raise  # The directory cleanup has not run yet.
                    # Git cannot stage a deletion of a file it never tracked.
                    raise gitops.HalfWrittenError(
                        f"removed untracked metadata {', '.join(map(str, removed_untracked))}: {exc}",
                        repair="self-learn bucket prune --no-push",
                    ) from exc
            pruned = []
            for b in candidates:
                # Git may already have removed the directory. Never unlink
                # a late arrival, even from a writer outside our lock.
                for directory, _, _ in os.walk(b.path, topdown=False):
                    with contextlib.suppress(OSError):
                        Path(directory).rmdir()
                if not b.path.exists():
                    pruned.append(b.path)
        push = _push_ledger(home, no_push)
        return BucketPruneResult(
            pruned=pruned, dry_run=False, commit_sha=sha, push=push
        )
    finally:
        hold.release()


def _preflight_followup_add(home: Path, record_id: str, note: str | None) -> tuple[Path, Record]:
    path = find_record_path(home, record_id)  # pending OR resolved
    _scan_or_refuse([path], note)
    try:
        _, record = require_status(home, record_id, ROUTED_ONLY, verb="followup-add")
    except LedgerOpsError as exc:
        raise VerbError(str(exc)) from exc
    existing = (record.routing or {}).get("follow_up")
    if existing:
        raise VerbError(
            f"lrn-{record_id[4:]} already has an open follow-up: "
            f"{existing.get('action')} — `followup done` clears it first"
        )
    return path, record


def followup_add(
    home: Path | str,
    record_id: str,
    *,
    action: str,
    unblocks_on: str | None = None,
    note: str | None = None,
    no_push: bool = False,
    by: str | None = None,
) -> VerbResult:
    """``self-learn followup add`` (U-verbs S-54 / §4.7, Phase 2, META1-
    META2): open a follow-up on a ROUTED record — the verb `daad648`'s
    hand commit (2026-07-14) did by hand. ``require_status(...,
    ROUTED_ONLY, verb="followup-add")``; refuses (rc 1) when
    ``routing.follow_up`` is already open, naming the open action —
    ``followup done`` clears it first (META2). Validated through the
    SAME shipped :func:`records._validate_follow_up` `route`'s own
    ``--follow-up`` uses (META1 — never a second, hand-rolled shape
    check). Commit ``self-learn: follow-up add lrn-…`` (matching the
    existing ``self-learn: follow-up done lrn-…`` subject family).

    M-1 (U-verbs Phase 2 code gate r1): applies the follow-up through
    :meth:`Record.set_follow_up` — the SAME sibling method ``route
    --follow-up`` already uses — never :meth:`Record.set_routing`
    directly. This verb re-validates and rewrites the SAME routing
    block that already exists (status stays ``routed``, ``destination``
    is unchanged, no host write follows); it never ROUTES the record,
    so it must not be mistaken for a route site — the same reasoning
    :meth:`Record.complete_follow_up` already gives ``followup done``
    below."""
    home = Path(home)
    _by_trailer(by)  # S-102: validates before any lock is taken
    _preflight_followup_add(home, record_id, note)
    follow_up: dict[str, object] = {"action": action}
    if unblocks_on is not None:
        follow_up["unblocks_on"] = unblocks_on
    if note is not None:
        follow_up["note"] = note
    try:
        _validate_follow_up(follow_up)
    except RecordError as exc:
        raise VerbError(str(exc)) from exc

    _scan_or_refuse([], None, texts=(("--action", action), ("--unblocks-on", unblocks_on)))

    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        message = f"self-learn: follow-up add {record_id}"
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            path, record = _preflight_followup_add(home, record_id, note)
            try:
                record.set_follow_up(action, unblocks_on=unblocks_on, note=note)
            except records_mod.MutationError as exc:
                # gate r2 M-A: NOT a blanket `except RecordError`. The
                # pre-lock `_validate_follow_up(follow_up)` call above
                # already owns shape validation (META1: the SAME shipped
                # validator `Record.set_follow_up` calls again internally
                # -- twice on purpose, never a second implementation). A
                # `ValidationError` reaching this point would mean that
                # pre-lock check was bypassed or wrong, and must escape
                # rather than be relabelled -- a blanket catch here
                # silently absorbed spec mutation M53 (hand-roll the
                # pre-lock shape check instead of calling the shipped
                # validator) into an indistinguishable VerbError, which
                # hollowed out META1's own named mutation. `MutationError`
                # (e.g. a missing routing block) is all this catches.
                raise VerbError(str(exc)) from exc
            record.write(path)
            staged, sha = _commit_ledger(
                home, [path], message, _body_with_by_trailer(note, by)
            )
        push = _push_ledger(home, no_push)
        return VerbResult(
            action="followup-add",
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
        )
    finally:
        hold.release()


def _reclassify_apply(record: Record, *, kind: str | None, type: str | None) -> None:
    """Apply ``reclassify --kind K --type T`` to ``record`` in the one
    order that can ever land on a pair :meth:`Record.validate` accepts
    (gate r2 B-1, three faces of one omission): clear ``kind`` FIRST
    whenever the resulting type will not be ``behavior`` -- ``kind`` is
    behavior-only by definition (:meth:`Record.set_kind`), and the CLI's
    own ``--kind`` has no way to name a clear (``choices=sorted(KINDS)``
    at ``cli.py``), so this auto-clear is the ONLY path that makes
    behavior -> knowledge reachable through this verb at all -- THEN
    change ``type`` (so ``set_type``'s own "clear kind first" guard never
    fires on a target this function already cleared for), THEN set the
    new ``kind`` if one was given (so ``set_kind``'s own
    behavior-only guard sees the ALREADY-updated type, not the stale
    one -- the exact ordering bug gate r2 found: the old code called
    ``set_kind`` before ``set_type``, so a legal ``--type behavior
    --kind X`` on a non-behavior record was refused though the verb's
    own pre-lock guard had just admitted it).

    Never writes to disk -- but gate r3 Minor 2: the guarantee this
    docstring used to state here ("every call below validates itself")
    does NOT hold for the first call. ``set_kind(None)`` performs NO
    check at all (gate r3's own primary-attack audit: it is the one
    setter weaker than :meth:`Record.validate`, by design -- clearing
    ``kind`` is legal on ANY type, so there is nothing for it to check
    in isolation); ``set_type`` and ``set_kind(kind)`` DO validate their
    own field against the type in front of them at that moment, never
    the full cross-field pair ``Record.validate`` checks. So a record
    can sit in a state ``Record.validate`` would reject BETWEEN the
    three calls below (immediately after ``set_kind(None)``, on a
    behavior-typed record with no kind, until ``set_type`` runs) --
    that window never reaches disk or an external observer only
    because this function is synchronous and its caller controls when
    ``record`` is read again. The guarantee this function DOES keep:
    the three calls run in the one order that can ever land the WHOLE
    sequence on a pair ``Record.validate`` accepts, and any call that
    itself rejects a step raises immediately, before any later step
    runs. Whether the RESULT is checked against ``Record.validate`` in
    full is the caller's job, not this function's: :func:`reclassify`
    does it twice on purpose (pre-lock simulation, then again under
    the lock via a fresh read) -- a caller that skips both gets no
    such check from calling this function alone. Callers decide
    whether ``record`` is a disposable simulation copy (pre-lock,
    fail-closed) or the real fresh-under-lock instance."""
    resulting_type = type if type is not None else record.type
    if resulting_type != "behavior":
        record.set_kind(None)
    if type is not None:
        record.set_type(type)
    if kind is not None:
        record.set_kind(kind)


def reclassify(
    home: Path | str,
    record_id: str,
    *,
    kind: str | None = None,
    type: str | None = None,
    note: str | None = None,
    no_push: bool = False,
    by: str | None = None,
) -> VerbResult:
    """``self-learn reclassify`` (U-verbs S-54 / §4.7, Phase 2, META3-
    META5): re-file a record's ``kind``/``type`` — at least one of the
    two required (else the CLI's own usage gate, 64).

    ``kind`` (``records.KINDS``): **every status** — 02 §2: *"scope/kind
    (triage may re-classify — the filing is never frozen)"*. ``type``
    (``records.TYPES``): refused (rc 1) outside ``LIVE_STATUSES`` — 02
    §2 freezes ``type`` at routing, the SAME paragraph, the OTHER half
    of its asymmetry. A ``type`` change RE-VALIDATES the required body
    sections (``records.REQUIRED_SECTIONS``) and refuses (rc 1) naming
    the missing headings — the record is never rewritten to fit (META4).
    One commit ``self-learn: reclassify lrn-…``; a ``kind``-only change
    on a routed record touches no host (kind is not compiled).

    gate r2 B-1: the RESULTING ``(type, kind)`` pair is validated —
    fail-closed, on a disposable in-memory copy, through
    :meth:`Record.validate` itself (never a second, hand-rolled pair
    check) — before any lock or write. Without this, ``--type behavior``
    on a record with no kind (given or existing) used to commit a
    ``kind: null`` behavior record that ``Record.from_path`` then refused
    to load; the same omission made a legal ``--type behavior --kind X``
    on a non-behavior record refusable-though-admitted; and made
    ``--type knowledge`` on any kinded behavior record unconditionally
    unreachable through this CLI (``--kind`` cannot name a clear). One
    gap, three faces, one fix — see :func:`_reclassify_apply`."""
    home = Path(home)
    _by_trailer(by)  # S-102: validates before any lock is taken
    if kind is None and type is None:
        raise VerbUsageError("reclassify needs --kind and/or --type")
    path = find_record_path(home, record_id)  # pending OR resolved
    _scan_or_refuse([path], note)
    record = Record.from_path(path)
    if kind is not None and kind not in records_mod.KINDS:
        raise VerbUsageError(
            f"--kind must be one of {sorted(records_mod.KINDS)}, got {kind!r}"
        )
    if kind is not None and (type or record.type) != "behavior":
        raise VerbError(
            f"--kind applies to behavior records only (02 §1) — "
            f"record {record_id} is {record.type!r}"
        )
    if type is not None:
        if type not in records_mod.TYPES:
            raise VerbUsageError(
                f"--type must be one of {sorted(records_mod.TYPES)}, got {type!r}"
            )
        try:
            require_status(home, record_id, LIVE_STATUSES, verb="reclassify --type")
        except LedgerOpsError as exc:
            raise VerbError(str(exc)) from exc
        # M-3 (gate r1), reached through the public surface now (gate r2
        # m-4 — reaching Record's own private body-shape staticmethod was the only
        # cross-module access to a Record-private member in either src
        # tree): an early, body-shape-specific refusal, through the ONE
        # shipped validator — the SAME one set_type calls again below,
        # inside _reclassify_apply (twice on purpose, never a second
        # implementation; and gate r2 measured the redundancy is not
        # vacuous — see test_reclassify_type_refuses_a_duplicate_heading_pre_lock).
        try:
            records_mod.validate_body(type, record.body)
        except RecordError as exc:
            raise VerbError(
                f"record {record_id} cannot reclassify to type {type!r}: "
                f"{exc} — the body is never rewritten to fit; edit it by "
                "hand first"
            ) from exc

    # gate r2 B-1: validate the RESULTING (kind, type) pair -- not just
    # the incoming flags -- on a disposable in-memory copy, fail-closed,
    # before any lock or write. `Record.validate()` is the ONE authority
    # for "does this pair make sense" (kind required for behavior,
    # forbidden otherwise) -- never a second, hand-rolled pair check.
    sim = records_mod.Record.from_text(record.to_text())
    try:
        _reclassify_apply(sim, kind=kind, type=type)
        sim.validate()
    except RecordError as exc:
        raise VerbError(
            f"record {record_id} cannot reclassify to kind={kind!r} "
            f"type={type!r}: {exc}"
        ) from exc

    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        message = f"self-learn: reclassify {record_id}"
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            record = Record.from_path(path)  # fresh read under the lock
            # gate r3 Minor 3: a --type change that lands outside
            # `behavior` silently clears `kind` (`_reclassify_apply`'s own
            # docstring names this the ONLY path that makes behavior ->
            # knowledge reachable) -- intended, recoverable from git
            # history, but a verb dropping a user's field with no visible
            # trace is a surprise a week later. Capture the value BEFORE
            # `_reclassify_apply` clears it, and leave a one-line `notes`
            # entry naming what was cleared -- `notes` (not `history`),
            # because this is commentary for the NEXT human reader, not a
            # write-once-field displacement (`Record.append_history`'s own
            # contract, `resolution_note`'s the only current user).
            resulting_type = type if type is not None else record.type
            cleared_kind = (
                record.kind
                if resulting_type != "behavior" and record.kind is not None
                else None
            )
            try:
                _reclassify_apply(record, kind=kind, type=type)
            except records_mod.MutationError as exc:
                # gate r2 M-A's lesson applied here too: NOT a blanket
                # `except RecordError`. `set_kind`/`set_type` never raise
                # `MutationError` today (only `_check_thawed`, reached
                # through `set_type`, can — a genuine race where the
                # record's status left LIVE_STATUSES between the pre-lock
                # check and this fresh read); every OTHER failure mode
                # is `ValidationError`, and the pre-lock simulation just
                # above already covers those on the SAME transform via
                # the SAME function. A `ValidationError` reaching this
                # point would mean that simulation was bypassed or wrong,
                # and must escape rather than be relabelled indistinguishably
                # from a fail-closed refusal — the exact mechanism that
                # hollowed out META1's own mutation (M-A) one verb over.
                raise VerbError(str(exc)) from exc
            if cleared_kind is not None:
                # criterion 25 (test_route_observability.py): no `by=`
                # string literal at a call site anywhere in verbs.py.
                # S-244: the note names whoever ran reclassify (the
                # CLI passes `human` or `agent`), never `human` by default.
                record.append_note(
                    f"reclassify cleared kind={cleared_kind!r} (type -> "
                    f"{type!r}); recoverable from the ledger's git history",
                    by=note_author(by),
                )
            record.write(path)
            staged, sha = _commit_ledger(
                home, [path], message, _body_with_by_trailer(note, by)
            )
        push = _push_ledger(home, no_push)
        return VerbResult(
            action="reclassify",
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
        )
    finally:
        hold.release()


def _revise_body(record: Record, section: str, text: str) -> str:
    """Splice *text* into the ONE named heading's content, leaving every
    other section's bytes byte-for-byte untouched (02 §2 as amended,
    S-54: ``self-learn revise`` -- a wording fix, never a substance
    change). Never writes to disk; :func:`revise` calls this once
    pre-lock (fail-closed) and once more fresh-under-the-lock (the SAME
    fresh-read-and-reapply shape :func:`_reclassify_apply`'s callers
    use, in case the body changed between the two reads).

    *section* must already be a heading in *record*'s body -- an
    unrecognized name refuses rather than growing the body (a revise
    edits what is already claimed; it never adds a claim). The one
    exception is ``Context`` (E1): a lesson without one gains it, appended
    after its last section, since Context is never loaded and so claims
    nothing. *text* may
    not itself contain a ``## `` heading line -- the same boundary from
    the other direction: smuggling a second heading through the
    free-text field would let a wording-fix verb add a whole section no
    resolution verb ever validated as intentional (found empirically --
    :func:`records.validate_body` only counts KNOWN headings, so this
    is not caught anywhere else).

    Replacement preserves the ORIGINAL section's surrounding whitespace
    verbatim (its own leading/trailing blank-line shape, whatever a
    hand-edited or captured record happens to carry) and substitutes
    only the trimmed text in between -- never reformats to
    :meth:`Record.create`'s own convention, which would risk touching
    bytes this verb has no claim to touch."""
    # Strip ONCE, before the guard, and splice the same value: the guard
    # is line-anchored, so checking the raw text and splicing a stripped
    # one let a single leading space or tab put a smuggled heading back
    # at the start of a line (gate r1 F1, 2026-09-14).
    text = text.strip()
    if text_mod.HEADING_RE.search(text):
        raise SheetLineError(
            "revise --text may not itself contain a '## ' heading line "
            "— a wording fix replaces one section's text, never adds a "
            "section (02 §2 as amended, S-54)"
        )
    body = record.body
    matches = list(text_mod.HEADING_RE.finditer(body))
    headings = [m.group(1) for m in matches]
    if section == "Context" and section not in headings:
        # E1 (D-AUTHOR §2.12, S-79's deferred gap): `## Context` is the one
        # section a revise may ADD -- the kept, never-loaded home for what a
        # multi-line Trigger, Instruction or Fact must move out of the loaded
        # text. It claims nothing new: no managed line reads it.
        return body.rstrip("\n") + f"\n\n## Context\n{text}\n"
    if section not in headings:
        raise SheetLineError(
            f"record {record.id} has no {section!r} section to revise "
            f"— has {', '.join(headings) if headings else '(no sections)'}"
        )
    if headings.count(section) > 1:
        raise SheetLineError(
            f"record {record.id} has {headings.count(section)} "
            f"{section!r} sections — ambiguous, fix by hand first"
        )
    idx = headings.index(section)
    m = matches[idx]
    start = m.end()
    end = matches[idx + 1].start() if idx + 1 < len(matches) else len(body)
    segment = body[start:end]
    leading = segment[: len(segment) - len(segment.lstrip())] or "\n"
    trailing = segment[len(segment.rstrip()) :] or (
        "\n" if idx + 1 == len(matches) else "\n\n"
    )
    return body[:start] + leading + text + trailing + body[end:]


def _preflight_revise(
    home: Path,
    record_id: str,
    *,
    section: str,
    text: str,
    because: str,
    by: str | None,
) -> tuple[Path, Record]:
    """S-71 §6: `revise`'s checks before any lock (fields, scans, status, the
    splice, the simulated body) — moved here verbatim so the verb and
    `batch.dry_run` run the SAME checks, in the same order.

    Returns the record file's path and the simulated record: an in-memory
    copy carrying the revised body, which ``batch.dry_run`` keeps so the
    later lines of the same sheet are previewed against it (S-79 as
    amended, E0b). In that preview the splice and the "nothing to revise"
    check start from the lesson as the earlier lines leave it."""
    if not isinstance(section, str) or not section.strip():
        raise SheetLineUsageError("revise needs --section")
    if not isinstance(text, str) or not text.strip():
        raise SheetLineUsageError("revise needs --text")
    if not isinstance(because, str) or not because.strip():
        raise SheetLineUsageError("revise needs --because")
    if by is not None and by not in ROUTING_BY_VALUES:
        raise VerbUsageError(
            f"by must be one of {sorted(ROUTING_BY_VALUES)}, got {by!r}"
        )

    path = find_record_path(home, record_id)  # pending OR resolved --
    # require_status below needs the ACTUAL status to refuse BY NAME,
    # never a lying "not found" for an existing but wrongly-staged id.
    _scan_or_refuse([path], text)
    _scan_or_refuse([], because)  # P2-7: `because` rides the commit body
    record = current_record(path)
    try:
        require_status(home, record_id, records_mod.DRAFT_STATUSES, verb="revise")
    except LedgerOpsError as exc:
        raise VerbError(str(exc)) from exc

    new_body = _revise_body(record, section, text)
    if new_body == record.body:
        raise VerbError(
            f"record {record_id}: --text already matches the current "
            f"{section!r} section — nothing to revise"
        )

    # Fail-closed pre-lock simulation (the same B-1 shape reclassify
    # uses): `Record.set_body` re-validates the resulting body shape
    # (`records._validate_body`) on a disposable copy before any lock
    # or write.
    sim = records_mod.Record.from_text(record.to_text())
    try:
        sim.set_body(new_body)
    except RecordError as exc:
        raise SheetLineError(
            f"record {record_id} cannot revise {section!r}: {exc}"
        ) from exc
    return path, sim


def revise(
    home: Path | str,
    record_id: str,
    *,
    section: str,
    text: str,
    because: str,
    by: str | None = None,
    no_push: bool = False,
    execution: execution_evidence.ExecutionRef | None = None,
    stamp_by: str | None = None,
) -> VerbResult:
    """``self-learn revise`` (02 §2 as amended 2026-09-13 / S-54 as
    amended / S-65; `commands/review.md` ~:154-160): the ONE sanctioned
    pending-or-deferred BODY edit through a scanned verb -- a wording
    fix on exactly one named section, never a substance change. The
    steward may not write outside its own stage (`01-architecture.md`
    §3.3 as amended), so refining a lesson's sentence at decision time
    needs a verb rather than a hand edit.

    Admits exactly ``records.DRAFT_STATUSES`` (pending/deferred) via
    :func:`require_status` -- everything else, including ``routed``,
    is refused BEFORE any lock (a routed record's substance is frozen;
    correcting it is a new record with ``supersedes:``, never an edit).
    ``section`` must already be a heading in the body (:func:`_revise_body`
    refuses an unknown name, and a ``text`` that smuggles its own
    heading). ``because`` is REQUIRED (unlike every other verb's
    optional ``--note``) and plays that verb's exact role: it never
    touches the record (no ``history`` entry -- ``history``'s closed
    set has no wording-edit kind, and the steward's own reason for a
    revise is recorded in its decision case, U10's surface, not here)
    -- it becomes the commit body only. ``by`` (02-schema.md
    §1/§3a.1 rule 5, the same ``ROUTING_BY_VALUES`` every sheet item's
    ``by:`` draws from) is optional and, when given, rides the proposal
    stamp below alongside ``revised_at`` -- never the record. That stamp
    is informational only: the proposal is stale by construction after a
    revise (``record_sha`` is not re-stamped), so the next worker run
    re-analyses the record and overwrites the file, stamp included. A
    steward's durable account of a revise lives in its decision case
    (S-65, U10), not here.

    The record's sibling PROPOSAL, if one exists, is kept (never swept
    -- the record never leaves ``pending/``, so
    ``worker._still_pending``'s orphan sweep, keyed on "no matching
    pending record", cannot reach it) and stamped ``revised_at`` (plus
    ``revised_by`` when ``by`` is given) through the SAME atomic YAML
    writer :func:`ledger_ops.stamp_proposal` itself uses
    (:func:`ledger_ops._dump_yaml`) -- deliberately NOT
    :func:`ledger_ops.write_proposal`, which re-validates the whole
    proposal including containment-checking its trace's record-sourced
    quotes against the CURRENT body (`validate_proposal`'s §3.4); a
    revised section's old quote would then refuse its own stamp.
    ``record_sha`` is deliberately left UNTOUCHED -- the analyst never
    saw the new wording, so re-stamping it fresh would misreport the
    proposal as re-validated against text it was not."""
    home = Path(home)
    _by_trailer(stamp_by)  # S-102: refuses before any lock
    path, _revised = _preflight_revise(
        home, record_id, section=section, text=text, because=because, by=by
    )

    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        message = f"self-learn: revise {record_id}"
        with _ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            record = Record.from_path(path)  # fresh read under the lock
            fresh_body = _revise_body(record, section, text)
            try:
                record.set_body(fresh_body)
            except records_mod.MutationError as exc:
                # A genuine race: status left DRAFT_STATUSES between the
                # pre-lock require_status check and this fresh read --
                # the pre-lock simulation above already covers every
                # OTHER failure mode on the SAME transform (gate r2
                # M-A's lesson, applied here too: never a blanket
                # `except RecordError`).
                raise VerbError(str(exc)) from exc
            proposal_path = path.parent.parent / "proposals" / f"{record_id}.yaml"
            data = read_proposal(proposal_path) if proposal_path.is_file() else None
            if data is not None:
                data["revised_at"] = _now_iso()
                if by is not None:
                    data["revised_by"] = by
            record.write(path)
            touched = [path]
            if data is not None:
                _dump_yaml(data, proposal_path)
                touched.append(proposal_path)
            staged, sha = _commit_ledger(
                home, touched, message,
                # `by` rides the proposal's `revised_by`, never the commit
                # trailer (as for `route`); `stamp_by` (S-102,
                # M5.2: the CLI's agent shell) is who RAN the verb.
                _body_with_by_trailer(because, stamp_by, execution),
            )
        push = _push_ledger(home, no_push)
        return VerbResult(
            action="revise",
            record_id=record_id,
            commit_message=message,
            commit_sha=sha,
            staged=staged,
            push=push,
            sentinel_owned=hold.owned,
        )
    finally:
        hold.release()
