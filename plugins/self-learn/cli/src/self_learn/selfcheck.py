"""Attended validation + installation self-checks (T11).

Two entry points, both printed loud and returning process exit codes:

``proposal validate <id>`` (08 §7.1 Proposal-validate-verb row — pulled
forward from T13 because every ingredient already exists in ledger_ops
and scan):
    For one record: (1) run the §1 secret scan over the record file and
    ALL proposal siblings (``lrn-<id>.{yaml,diff}`` raw text — covering
    ``rationale`` / ``already_canon_reason`` free text); (2) validate the
    proposal sibling against the 02 §1 schema; (3) on success stamp
    ``record_sha`` via :func:`ledger_ops.stamp_proposal` — the same code
    path as the worker's run-sequence step (4); the model-emitted value is
    never trusted. Divergence from unattended-worker policy, pinned: on
    schema-invalid input it REPORTS and NEVER DELETES — this verb serves
    attended iteration and the file is work-in-progress, not litter. A
    scan hit reports span + rule and never deletes / never auto-redacts
    (redaction is the human's move). Commits nothing — proposals/records
    are working files pre-resolution; resolution verbs own commits.

    Exit codes (P2-8, the TUI parses these, never prose):
    0 = valid + scan-clean (stamped) · 1 = schema-invalid · 2 = scan hit
    (2 wins when both apply).

``--selftest`` (04 exit (c); 08 §3 T11 row): loud, tri-state PASS/FAIL/
UNMEASURED per check (M-K) — a check that could not measure anything
(a missing prerequisite it cannot itself supply) is neither a PASS nor
a FAIL, and is never rendered or exited as though it were one. Exit 1
on any FAIL (unchanged); else exit 9 (``cli.EXIT_UNMEASURED``) on any
UNMEASURED; else 0:
    (a) capture path — create + parse + delete a scratch record in a temp
        bucket under SELF_LEARN_HOME (clean refusal when the home is
        missing);
    (b) compiler dry-run — regenerate every routed-to managed section
        in-memory from resolved/ records; no writes;
    (c) marker check per 02 §4 — every target that SHOULD have a section
        (≥1 resolved record routed to it) has an intact marker pair;
        missing/broken markers FAIL naming the file. Targets with zero
        routed records are never flagged (the bootstrap rule covers
        first-route targets);
    (d) drift check (doc 13 §4.2) — every ROUTED record must be present
        in its canon: a skill-md/claude-md record's ``(lrn-…)`` marker
        inside its compiled target's managed section, a ``reference``
        record's id inside its references file (targets resolved via
        hosts.yaml, the same logic the verbs use); missing target, marker,
        or entry FAILs naming ``self-learn recompile``; skipped cleanly
        when hosts.yaml is absent;
    (d2) reach check (U-reach §2.1) — every LIVE ``reference``-routed
        record must be REACHABLE from its scope's loaded surface (SKILL.md
        / CLAUDE.md / the user CLAUDE.md), never merely present in its
        target file — drift answers "did the write land?"; reach answers
        "can anything get to it?", the question nothing else asks. FAILs
        name the record; skipped cleanly when hosts.yaml is absent. An
        independent row from (d): one check masking the other's failure
        would turn a two-fact check back into one;
    (e) hook check (M3 — 08 §8.1 Hook-selftest pin): every currently-
        routed hook record's script exists, is executable, and matches
        the approved bytes; superseded records with a surviving script
        are flagged as incomplete supersessions; settings.json
        registrations naming a ``self-learn-*`` hook must resolve through
        ``~/.claude/hooks/`` (missing/dangling = the silent-no-op drift);
    (e2) surface check (U-pointer, the reachability emitter) — every LIVE
        ``skill-md``/``claude-md``/``new-skill``/``hook``-routed record's
        compiled surface is REACHABLE, UNREACHABLE, or (a first-class,
        never-conviction-by-default) UNMEASURABLE — the question neither
        drift nor (d2)'s reach check asks for these four destinations
        (``reference`` stays wholly owned by (d2)). A `settings.json` that
        will not parse FAILs the row through the settings-dependent
        records only, never blanket; an absent ``~/.claude`` renders with
        an UNMEASURABLE count and a note line, never a silent skip — and
        (M-K) the row's own VERDICT is UNMEASURED, not PASS, whenever
        every record in its domain came back unmeasurable (nothing was
        positively confirmed reachable);
    (f) sentinel writability — hold + release a probe at the real
        cache-path resolution; a pre-existing LIVE sentinel (another
        flow's hold) is heartbeated, never deleted;
    (g) hosts (S-82) — the registry, showing a repo registered twice (the
        skills root and a project host) with each registration's mode;
        FAILs on an unreadable ``hosts.yaml`` and on routed skill lessons
        left on the skills root's own ``claude-md`` while the two modes
        differ (that destination is refused then); UNMEASURED with no
        ``hosts.yaml``;
    (h) owned_skills (S-107) — the owned-skills registry
        (``owned-skills.yaml``, skill_registry) against the disk: each LIVE
        row must have its skill folder in the skills root, an entry in the
        skills root's ``marketplace.json``, the ``metadata.self-learn``
        stamp in its SKILL.md and a ``~/.claude/skills/<name>`` link that
        resolves to that folder; a stamped skill in the skills root with NO
        row (live or retired) is named too. A retired row expects nothing
        on disk. FAILs name the skill and what is missing, and an
        unreadable registry FAILs. With no live rows and no stamped strays
        the row PASSes ("no owned skills": nothing is owed, so nothing is
        unmeasured); it is UNMEASURED only with no ``hosts.yaml`` and no
        live rows (no skills root could be looked in), like the drift row.
        A value of ``overseer.skill_writing`` the overseer reads as off
        (``settings.skill_writing_misread``) turns a PASS into a WARN and
        is appended to a FAIL; UNMEASURED is left as it is.

    There is no ``worker`` row (fold r1, 2026-09-04 — M-K originally
    shipped one as a real, COUNTED UNMEASURED entry reading
    ``worker — M2 — not checked``). UNMEASURED means an instrument
    EXISTS and could not look; M2 has no instrument at all — nothing was
    ever built to check it — so reporting a verdict for it was
    reporting a fact this code does not have, and its unconditional
    presence made every home exit 9 forever, turning the exit code into
    noise. The worker check (M2) is not yet implemented and is tracked
    as a capability gap, not a selftest row: it will gain a row, a
    verdict, and re-enter this list only once M2 exists to be checked.
"""

from __future__ import annotations

import enum
import json
import os
import posixpath
import re
import shlex
import sys
import tempfile
from pathlib import Path
from typing import NoReturn

from .primitives import names
from . import compiled
from . import domain
from . import gitops
from . import intents
from . import os_fit
from . import provider
from . import scan as scan_mod
from . import sentinel
from . import settings
from . import skill_registry
from .compilers import (
    BEGIN_MARKER,
    END_MARKER,
    CompileError,
    compile_managed_text,
    reference_target_path,
)
from .compilers import surface_names_target as _surface_names_target
from .hook_compiler import LOCALE_PIN_LINE, locale_problem, replay_examples
from .hosts import is_project_host, POLICY_RULE, HostsError, ancestors_of, host_mode, host_slug, hosts_path, load_hosts, policy_changes, skill_dir_for
from .ledger import Bucket, discover_buckets, home_state, home_state_message
from .ledger_ops import (
    ProposalError,
    bucket_project_path,
    find_record_path,
    glob_reaches,
    read_proposal,
    stamp_proposal,
    validate_proposal,
)
from .reachability import observation_summary, observation_text, reachability_rows
from .records import Record, RecordError
from .skill_scaffold import SKILL_ENTRY_FILE, SKILL_RUNNER_METADATA_KEY, _read_frontmatter
from .verbs import DEFAULT_USER_CLAUDE_MD, _user_reachability_roots, managed_target_for

__all__ = ["proposal_validate", "run_selftest", "Verdict"]

EXIT_VALID = 0
EXIT_SCHEMA_INVALID = 1
EXIT_SCAN_HIT = 2


class Verdict(enum.Enum):
    """M-K: every `--selftest` check row is one of four states, never a
    plain bool. `PASS` and `FAIL` mean what they always meant; `UNMEASURED`
    is the new, first-class third state for a check that could not
    exercise anything (a missing prerequisite the check cannot supply,
    e.g. `hosts.yaml` absent) — it must never render, count, or exit as
    though the thing it didn't check came back clean.

    WARN (2026-10-24) reports retired configuration without marking the
    check passed or changing an otherwise healthy exit code.

    `__bool__` intentionally raises: a bare `if verdict:` / `assert
    verdict` compiles and silently reads `FAIL` and `UNMEASURED` alike as
    truthy (a plain object with no `__bool__` override IS truthy), which
    is exactly the fail-open shape this type exists to close off. Every
    caller must compare explicitly — `verdict is Verdict.PASS`, etc."""

    PASS = "PASS"
    FAIL = "FAIL"
    WARN = "WARN"
    UNMEASURED = "UNMEASURED"

    def __bool__(self) -> NoReturn:
        raise TypeError(
            f"{self!r} has no truth value — compare explicitly against "
            "Verdict.PASS / .FAIL / .UNMEASURED / .WARN"
        )


# ------------------------------------------------------- proposal validate


def _proposal_siblings(record_path: Path, record_id: str) -> list[Path]:
    pdir = record_path.parent.parent / "proposals"
    return [
        p for p in (pdir / f"{record_id}.yaml", pdir / f"{record_id}.diff") if p.is_file()
    ]


def proposal_validate(home: Path, record_id: str) -> int:
    """Scan + schema-validate + stamp one record's proposal. See module
    docstring for the pinned semantics; raises :class:`LedgerOpsError`
    only for an unknown/malformed record id (a usage error, not one of
    the three pinned outcomes)."""
    try:
        with intents.ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            return _validate_and_stamp(home, record_id)
    except gitops.GitOpsError as exc:
        print(f"proposal validate: could not validate and stamp {record_id}: {exc}", file=sys.stderr)
        return gitops.EXIT_GIT_FAILED


def _validate_and_stamp(home: Path, record_id: str) -> int:
    record_path = find_record_path(home, record_id)
    siblings = _proposal_siblings(record_path, record_id)

    # (1) Secret scan first — a hit wins over schema-invalid (P2-8). Full
    # file text on both sides: the record file (S-8 rider — same scope as
    # the resolution verbs' full-file rescan) and every sibling's raw text
    # (covers rationale / already_canon_reason and any diff content).
    scanned_hit = False
    for path in (record_path, *siblings):
        hits = scan_mod.scan(path.read_text(encoding="utf-8"))
        if hits:
            scanned_hit = True
            print(
                f"proposal validate: secret scan hit in {path} — "
                "refusing to stamp; redact via Iterate or a --redact-bearing "
                "surface, never by this verb",
                file=sys.stderr,
            )
            for h in hits:
                print(f"  - [{h.rule}] at {h.start}..{h.end}: {h.span}", file=sys.stderr)
    if scanned_hit:
        return EXIT_SCAN_HIT

    # (2) Schema. Report-never-delete: the file stays byte-intact.
    yaml_sibling = record_path.parent.parent / "proposals" / f"{record_id}.yaml"
    if not yaml_sibling.is_file():
        print(
            f"proposal validate: no proposal sibling for {record_id} "
            f"at {yaml_sibling}",
            file=sys.stderr,
        )
        return EXIT_SCHEMA_INVALID
    try:
        # FW-62: record_text= must be supplied so RECORD-sourced trace
        # quotes (gates.*.evidence) get the SAME containment check
        # write_proposal/proposal_info run (ledger_ops.py) — omitting it
        # here silently skipped containment on this verb alone (08 §7.1's
        # honesty surface), while the machine paths stayed strict. The
        # record is already parsed on the line above for the
        # unparseable-record check, so this is free; .to_text() matches
        # the text form (frontmatter + body, not just body — E4) both
        # other call sites pass. `scope=record.scope` is the same
        # obligation one field over (u-table §3.5, §6-BD8): this is the
        # human's hand-edit path, and leaving it unscoped would rebuild
        # FW-62's exact shape — a validator whose machine path is strict
        # and whose human path is lenient.
        record = Record.from_path(record_path)  # an unparseable record cannot be stamped
        validate_proposal(
            read_proposal(yaml_sibling),
            record_text=record.to_text(),
            scope=record.scope,
            home=home,
        )
    except (ProposalError, RecordError) as exc:
        print(
            f"proposal validate: {record_id} schema-invalid — {exc} "
            "(file left intact)",
            file=sys.stderr,
        )
        return EXIT_SCHEMA_INVALID

    # (3) Stamp in place — same code path as worker step (4); overwrites
    # any model-emitted record_sha. No commit: working files pre-resolution
    # (the worker's run-end commit carries them; a resolution deletes them).
    stamp_proposal(home, record_id)
    print(f"proposal validate: {record_id} valid — record_sha stamped in place")
    return EXIT_VALID


# ----------------------------------------------------------------- selftest


def _target_for(home: Path, bucket: Bucket, record: Record) -> Path | None:
    """The compiled canon file for one skill-md/claude-md/new-skill
    record, resolved through the hosts registry — the SAME resolution the
    verbs use (doc 13 §4). None = unresolvable (unregistered/missing
    host). U-xscope §3.1: delegates to :func:`self_learn.verbs.
    managed_target_for`, the single implementation this and
    :func:`self_learn.verbs._compile_set` both consume — selfcheck never
    threads a ``user_claude_md`` override, so this always resolves
    against the operator's real ``~/.claude/CLAUDE.md`` (byte-identical
    to the pre-delegation behavior)."""
    return managed_target_for(home, bucket, record)


def _managed_host_for(
    home: Path,
    bucket: Bucket,
    record: Record,
    *,
    user_claude_md: Path | str | None = None,
) -> Path | None:
    """U-hostmode PLAIN8: the HOST root a managed-destination record's
    target lives under — ``host_mode`` needs the resolved ROOT, never a
    file somewhere inside it (exact-match only, MODE9). Mirrors the same
    per-scope resolution `_reference_target_for`/`_check_drift` already
    use; ``None`` when unresolvable (the entry-marker check above already
    reported that as "target unresolvable" — this is never reached then).

    ``user_claude_md`` (N-8, code gate r1 fold): honours the SAME
    test/route-time override every other user-scope resolution site in
    this codebase threads (``verbs.managed_target_for``,
    ``_resolve_target``) — pre-fold, this was the one site that
    hardcoded ``DEFAULT_USER_CLAUDE_MD`` with no way to override it even
    for a test, silently aiming a user-scope drift/PLAIN8 check at the
    OPERATOR'S REAL ``~/.claude/CLAUDE.md`` from inside a sandboxed
    caller that overrode it everywhere else. ``None`` (the default)
    keeps existing behavior byte-identical."""
    if bucket.scope == "skill":
        if (bucket.path / "meta.yaml").exists():
            return bucket_project_path(bucket.path)
        try:
            root = load_hosts(home).skills_root
        except HostsError:
            return None
        return Path(root) if root is not None else None
    if record.scope == "project":
        host = bucket_project_path(bucket.path)
        return Path(host) if host is not None else None
    resolved_user_claude_md = (
        Path(user_claude_md).expanduser() if user_claude_md is not None
        else names.user_claude_file(DEFAULT_USER_CLAUDE_MD)
    )
    return resolved_user_claude_md.parent


def _reference_target_for(home: Path, bucket: Bucket, record: Record) -> Path | None:
    """The references FILE one reference-routed record landed in — the
    same resolution the verbs use: the record's own
    ``routing.reference_file`` (absent ⇒ the default LEARNINGS.md) under
    the host's references dir. None = unresolvable (unregistered/missing
    host, or a scope with no references dir)."""
    routing = record.routing or {}
    if routing.get("destination") != "reference":
        return None
    try:
        if bucket.scope == "skill":
            refs = skill_dir_for(load_hosts(home), bucket.name) / "references"
        elif record.scope == "project":
            host = bucket_project_path(bucket.path)
            if host is None:
                return None
            refs = Path(host) / "references"
        else:
            return None
    except HostsError:
        return None
    return reference_target_path(refs, routing.get("reference_file"))


# ------------------------------------------------------------- U-reach §2.1


def _loaded_surface(home: Path, bucket: Bucket, record: Record) -> list[Path]:
    """LS(bucket, record) — the files a session LOADS for a record's
    scope, resolved exactly as the verbs resolve them (§2.1's table). A
    list from day one, one member per scope in v1: ``CLAUDE.local.md`` and
    ``.claude/rules/*.md`` are deliberately NOT members (§6 — a pointer
    must be at least as durable as the thing it points at, and ``local``
    is git-excluded by design). The list shape exists so a future Model B
    remap adds a member instead of editing a predicate.

    Empty ``[]`` means "nothing loaded for this record" — the caller must
    treat that as a FAILURE, never a skip (criterion 8): an unresolvable
    host is exactly the state the R14 defect lived in.

    The ``user`` row is dead code end-to-end **permanently, per S-23 (2)**
    (`03-decisions.md`) — not pending on ``U-demand-user``. At write time
    this said "until ``U-demand-user``", as if the refusal were temporary;
    S-23 (2026-08-02) instead ruled that user scope's cheap surface is
    PATHED rules only, explicitly NOT a user-level reference file, and
    re-scoped ``U-demand-user`` away from ever opening it. ``_reference_
    target_for`` returns ``None`` for user scope BEFORE this function is
    ever consulted (``reference`` is refused at user scope by design, not
    by omission), so no end-to-end fixture can reach it — it is
    unit-tested directly instead (criterion 9a). The row stays regardless:
    dropping it would put ``user/`` silently outside RR's domain, which is
    F1, the exact silent narrowing criterion 13 forbids."""
    if bucket.scope == "skill":
        try:
            return [skill_dir_for(load_hosts(home), bucket.name) / "SKILL.md"]
        except HostsError:
            return []
    if record.scope == "project":
        host = bucket_project_path(bucket.path)
        if host is None:
            return []
        # U-ancestry ANC7: a registered ancestor's CLAUDE.md loads in
        # every session under this host too (§2.3, measured) — appended,
        # nearest-first, after the own-host member. Appending can only
        # turn an unreachable record reachable, never the reverse (§6.4),
        # so a no-ancestor host's LS stays exactly one member (UN3).
        try:
            hosts = load_hosts(home)
        except HostsError:
            return [Path(host) / "CLAUDE.md"]
        members = [Path(host) / "CLAUDE.md"]
        members.extend(a / "CLAUDE.md" for a in ancestors_of(hosts, Path(host)))
        return members
    if record.scope == "user":
        return [names.user_claude_file(DEFAULT_USER_CLAUDE_MD)]
    return []


def _check_reach(home: Path) -> tuple[Verdict, str]:
    """U-reach §2.1: every LIVE reference-routed record must be reachable
    from its scope's loaded surface — mirrors :func:`_check_drift`'s
    posture exactly, so the two checks read the same, but stays an
    INDEPENDENT row with an independent loop (§3: folding it into drift
    would let one check mask the other's failure — a two-fact check
    collapsing back into one).

    RR (the domain): every bucket :func:`~self_learn.ledger.discover_buckets`
    returns — ``skills/*``, ``projects/*``, AND the single one-level
    ``user/`` bucket — never a ``<home>/*/*/resolved/`` glob, which would
    silently miss ``user/resolved/`` while reporting success (criterion
    9a; the exact failure class this unit exists to detect). Every record
    in ``<bucket>/resolved/lrn-*.md`` with ``status == "routed"``,
    ``superseded_by is None``, and ``routing.destination == "reference"``.

    A record FAILS when its reference target is unresolvable via
    hosts.yaml, when its loaded surface is empty, or when no member of
    that surface names the target — never skipped, never softened
    (criteria 7, 8). The failing count LEADS the message (criterion 3) so
    Checkpoint B's number is greppable from one line; the PASS message
    carries its count too (criterion 1) — a countless PASS is exactly the
    fail-open shape this half of the gate exists to exclude.

    FW-66: a resolved record file that fails to even PARSE — malformed
    YAML/frontmatter (``RecordError``) or bytes that are not valid UTF-8
    (``UnicodeDecodeError``) — is skipped exactly like any other
    unparseable resolved file (T3's problem, not this check's — the
    record's routing/destination/scope are unknown, so it cannot be
    placed in or out of RR). A LOADED SURFACE that fails to decode is
    different: by the time it is read the record is already confirmed
    in-scope (live, reference-routed), so an undecodable surface is a
    DISTINCT un-checkable condition, reported and counted as a FAILURE —
    never a silent skip, which would pass while seeing nothing (the
    surface is a file self-learn does not own and cannot constrain:
    SKILL.md / CLAUDE.md / the user CLAUDE.md)."""
    state = home_state(home)
    if state in ("missing", "not-a-repo"):
        return Verdict.FAIL, home_state_message(state, home)
    if not hosts_path(home).is_file():
        return Verdict.UNMEASURED, "hosts.yaml absent — reachability not checked"
    failures: list[str] = []
    inactive: list[str] = []  # S-203
    checked = 0
    for bucket in discover_buckets(home):
        resolved = bucket.path / "resolved"
        if not resolved.is_dir():
            continue
        for path in sorted(resolved.glob("lrn-*.md")):
            try:
                record = Record.from_path(path)
            except (RecordError, UnicodeDecodeError):
                continue
            if not domain.is_canon_live(record):
                continue
            if (record.routing or {}).get("destination") != "reference":
                continue
            checked += 1
            target = _reference_target_for(home, bucket, record)
            if target is None:
                if (elsewhere := os_fit.lesson_host_reason(home, bucket, record)) is not None:
                    inactive.append(f"{record.id}: {elsewhere}")  # S-203
                    continue
                failures.append(
                    f"{record.id}: reference target unresolvable via "
                    "hosts.yaml — register the host, then "
                    "`self-learn recompile`"
                )
                continue
            surfaces = _loaded_surface(home, bucket, record)
            if not surfaces:
                failures.append(
                    f"{record.id}: no loaded surface for scope "
                    f"{record.scope!r} — nothing to reach it from"
                )
                continue
            found = False
            unreadable: list[str] = []
            for surface in surfaces:
                try:
                    if _surface_names_target(surface, target):
                        found = True
                        break
                except UnicodeDecodeError as exc:
                    unreadable.append(f"{surface} ({exc})")
            if found:
                continue
            if unreadable:
                failures.append(
                    f"{record.id}: loaded surface not readable as UTF-8, "
                    "reachability cannot be verified: " + "; ".join(unreadable)
                )
                continue
            named = ", ".join(str(s) for s in surfaces)
            failures.append(
                f"{record.id}: not named by its loaded surface "
                f"({named}) — write a resolving pointer to {target}"
            )
    note = _inactive_note(inactive)
    checked -= len(inactive)
    if failures:
        return Verdict.FAIL, (
            f"{len(failures)} of {checked} reference-routed record(s) "
            "unreachable: " + "; ".join(failures) + note
        )
    if not checked:
        if inactive:
            return Verdict.PASS, "no other reference-routed records" + note
        return Verdict.PASS, "no reference-routed records — nothing to reach"
    return Verdict.PASS, (
        f"{checked} reference-routed record(s) reachable from their "
        "scope's loaded surface" + note
    )


def _inactive_note(inactive: list[str]) -> str:
    """S-203: lessons a row did not check because they belong to
    the other operating system, named in the one wording."""
    if not inactive:
        return ""
    return f"; {len(inactive)} inactive on this machine ({'; '.join(inactive)})"


def _section_targets(
    home: Path, skipped: list[str] | None = None
) -> dict[Path, list[Record]]:
    """Managed-section targets that SHOULD have a section: target file →
    the resolved records routed to it (any record whose routing names the
    destination — graduated and superseded entries keep their markers in a
    file that still holds a live lesson, so presence still counts).

    S-87: a rules file (``.claude/rules/<topic>.md``, either scope) whose
    records are ALL no longer live (rejected, retired or graduated,
    superseded, replaced) and which is absent owes nothing: self-learn
    removes such a file once it holds only its own empty region, and a
    person may delete it. It is left out (:func:`_rules_target_owes_nothing`).
    A rules file with one live record still owes its section, so its
    absence still fails; a ``CLAUDE.md`` / ``CLAUDE.local.md`` / skill
    target keeps the old rule except for a retired section taken out
    of a tracked file in a plain host (S-NEXT-marker-lines).

    Skill- and user-scope targets resolve via hosts.yaml (unresolvable
    records are skipped here; the drift check reports them). A PROJECT
    ``claude-md`` record (plain, ``local`` or ``rules``) does not:
    :func:`verbs.managed_target_for` resolves it through the bucket's own
    ``meta.yaml`` path. So when that host is no longer registered in
    hosts.yaml (``host remove``, then the clone deleted) the record would
    owe a section in a file nobody manages, with no verb that can clear
    it. Exactly those records are skipped here, per RECORD: any other
    record of the same bucket (a ``new-skill`` target on the still-
    registered skills root, say) resolves through hosts.yaml and still
    counts. The bucket name is appended to *skipped* (when given), once,
    if at least one of its records was skipped. Only an existing,
    parseable hosts.yaml can mark a host unregistered; a missing or
    unreadable one skips nothing."""
    registered: set[Path] | None = None
    if hosts_path(home).is_file():
        try:
            registered = {
                Path(p).expanduser().resolve() for p in load_hosts(home).projects
            }
        except HostsError:
            registered = None
    targets: dict[Path, list[Record]] = {}
    for bucket in discover_buckets(home):
        resolved = bucket.path / "resolved"
        if not resolved.is_dir():
            continue
        unregistered = False
        if bucket.scope == "project" and registered is not None:
            host = bucket_project_path(bucket.path)
            unregistered = (
                host is not None
                and Path(host).expanduser().resolve() not in registered
            )
        bucket_skipped = False
        for path in sorted(resolved.glob("lrn-*.md")):
            try:
                record = Record.from_path(path)
            except (RecordError, UnicodeDecodeError):
                continue  # unparseable resolved files are T3's problem, not (c)'s
            target = _target_for(home, bucket, record)
            if target is None:
                continue
            if (
                unregistered
                and record.scope == "project"
                and (record.routing or {}).get("destination") == "claude-md"
            ):
                bucket_skipped = True
                continue
            if (bucket.scope == "skill" and (bucket.path / "meta.yaml").exists()
                    and not domain.is_canon_live(record)):
                # A dormant project skill owes no marker in a new mode,
                # nor an empty private file someone already removed.
                continue
            if bucket.scope != "user" and not domain.is_canon_live(record):
                # S-89 leaves the tracked file in place, without either
                # marker. Never excuse broken markers or a live record.
                from . import verbs
                host = _managed_host_for(home, bucket, record)
                registration = "skills-root" if bucket.scope == "skill" else "project"
                try:
                    if (host is not None and host_mode(home, host, registration=registration) == "plain"
                            and verbs._holds_empty_region(target) is None and verbs._git_tracked(target)):
                        continue
                except (HostsError, OSError, gitops.GitOpsError):
                    pass  # Keep checking when the exemption cannot be established.
            targets.setdefault(target, []).append(record)
        if bucket_skipped and skipped is not None:
            skipped.append(bucket.name)
    return {
        target: records
        for target, records in targets.items()
        if not _rules_target_owes_nothing(target, records)
    }


def _rules_target_owes_nothing(target: Path, records: list[Record]) -> bool:
    """S-87: *target* is a rules file -- every record routed to it is a
    ``claude-md`` rules route -- that is absent and holds no live lesson
    (:func:`domain.is_canon_live`, the compilers' own filter). Such a file
    owes no section, so its absence is not a failure."""
    if target.exists() or not records:
        return False
    for record in records:
        routing = record.routing or {}
        if routing.get("destination") != "claude-md" or routing.get("variant") != "rules":
            return False
        if domain.is_canon_live(record):
            return False
    return True


def _plain_region_verdict(
    home: Path,
    bucket: Bucket,
    record: Record,
    target: Path,
    text: str,
    *,
    user_claude_md: Path | str | None = None,
) -> str | None:
    """The compile record's verdict (``clean`` / ``stale`` / ``edited`` /
    ``unknown``) for *target*'s managed region, or ``None`` when no verdict
    applies: a ``git`` host (git status is its instrument), a host that does
    not resolve, or no managed region in *text*. The one computation the drift
    check and :func:`unrecorded_targets` share (L6, 2026-10-31)."""
    host_path = _managed_host_for(home, bucket, record, user_claude_md=user_claude_md)
    registration = "skills-root" if bucket.scope == "skill" and not (bucket.path / "meta.yaml").exists() else "project"
    if host_path is None or host_mode(home, host_path, registration=registration) == "git":
        return None
    try:
        region = compiled.region_bytes(text, "managed")
    except compiled.CompiledRecordError:
        region = None
    if region is None:
        return None
    scope_kind = "user" if bucket.scope == "user" else (
        "skill" if bucket.scope == "skill" else "project"
    )
    slug = host_slug(home, host_path, scope_kind=scope_kind)
    entry = compiled.entry_for(
        compiled.load_record(home, slug),
        compiled.region_key(host_path, target, "managed"),
        region="managed",
    )
    return compiled.verdict_for(entry, compiled.sha256_hex(region))


def unrecorded_targets(
    home: Path, *, user_claude_md: Path | str | None = None
) -> dict[Path, list[str]]:
    """L6 (2026-10-31): every managed target the drift check reports as
    carrying self-learn's markers with no compile record (verdict
    ``unknown``), mapped to the live lessons whose entry markers it holds,
    in first-seen order. The daily maintenance recompile
    (:mod:`maintenance`) recompiles exactly these lessons' targets. Read
    only; a target or record that cannot be read is left out, as the drift
    check leaves it to its own failure line."""
    found: dict[Path, list[str]] = {}
    if home_state(home) in ("missing", "not-a-repo") or not hosts_path(home).is_file():
        return found
    for bucket in discover_buckets(home):
        resolved = bucket.path / "resolved"
        if not resolved.is_dir():
            continue
        for path in sorted(resolved.glob("lrn-*.md")):
            try:
                record = Record.from_path(path)
            except (RecordError, UnicodeDecodeError):
                continue
            if not domain.is_canon_live(record):
                continue
            if (record.routing or {}).get("destination") not in (
                "skill-md", "claude-md", "new-skill"
            ):
                continue
            try:
                target = _target_for(home, bucket, record)
                if target is None or not target.is_file():
                    continue
                text = target.read_text(encoding="utf-8")
                begin, end = text.find(BEGIN_MARKER), text.find(END_MARKER)
                section = text[begin:end] if 0 <= begin < end else ""
                if f"({record.id})" not in section:
                    continue
                verdict = _plain_region_verdict(
                    home, bucket, record, target, text, user_claude_md=user_claude_md
                )
            except (OSError, UnicodeDecodeError, HostsError, compiled.CompiledRecordError):
                continue
            if verdict == "unknown":
                found.setdefault(target, []).append(record.id)
    return found


def _unrecorded_advice(home: Path, unknown_targets: list[str]) -> str:
    """The drift row's words for targets with markers and no compile record.
    While the host process runs (its heartbeat is fresh), its daily
    maintenance recompile records them, so the row names that instead of a
    command; a target that recompile could not record (its last result, in
    the cache) keeps its own repair. With no host process running, the old
    advice stands: run ``self-learn recompile``."""
    from . import maintenance  # late: maintenance imports this module

    n = len(unknown_targets)
    head = f" — {n} target(s) carry self-learn markers with no compile record"
    if not maintenance.job_on(home):
        adopt = "; ".join(f"`self-learn recompile --adopt {t}`" for t in unknown_targets)
        return head + (
            " — run `self-learn recompile` to record them; if it "
            f"refuses one as hand-edited, adopt that target: {adopt}"
        )
    refused = maintenance.last_refusals(home)
    words = head + " — the host process's daily maintenance recompile records them"
    failure = maintenance.last_failure(home)
    if failure is not None:
        # Fix r1 (gate NIT 5): say so when its last run failed; it tries
        # again the next day.
        words += f", but its last run failed ({failure}); it tries again tomorrow"
    stuck = [t for t in unknown_targets if t in refused]
    if stuck:
        words += "; its last run could not record " + "; ".join(
            f"{t} ({refused[t]}) — if that names a hand edit, adopt it: "
            f"`self-learn recompile --adopt {t}`"
            for t in stuck
        )
    return words


def _leftover_note(home: Path, failures: list[str]) -> str:
    """The drift row's words for a file git tracks that still holds
    self-learn's empty marker pair (:func:`verbs.leftover_markers`)."""
    from . import maintenance, notices, verbs

    notes = []
    refused = maintenance.last_refusals(home)
    for target, work in verbs.leftover_markers(home).items():
        if isinstance(work, str):
            failures.append(f"self-learn left {target} alone because {work}")
        elif str(target) in refused:
            failures.append(f"last maintenance left {target} alone ({refused[str(target)]})")
        elif work.marker_removal is None:
            notes.append(f"the marker lines are gone from {target}, the next run will clear its receipt")
        elif work.marker_removal.retiring:
            failures.append(f"retirement of {work.marker_removal.retiring} in {target} was interrupted, "
                            "the next recompile or daily maintenance will retry it")
        else:
            notes.append(f"the next recompile or daily maintenance will remove the empty marker lines in {target}")
    for item in notices.uncommitted_removals(home)["items"]:
        what = "empty marker lines" if item.get("markers") else "lines"
        notes.append(f"self-learn removed {what} from {item['file']} and left the change uncommitted")
    return "".join("; " + note for note in notes)


def _check_drift(
    home: Path, *, user_claude_md: Path | str | None = None
) -> tuple[Verdict, str]:
    """Doc 13 §4.2 drift check: every ROUTED record must be PRESENT in the
    canon it was routed into — a managed destination's ``(lrn-…)`` entry
    marker inside its target's managed section, and a ``reference``
    destination's id somewhere in its references file. A two-phase
    interruption leaves the ledger routed and the canon stale, and
    ``self-learn recompile`` is the one-command repair.

    References are checked here (audit 2026-07-16 BLOCKER 2): they used to
    be filtered out alongside new-skill/hook, so an interrupted reference
    route — the case where the entry is silently ABSENT rather than stale
    — was the one kind of drift this check swore was impossible.

    Skips cleanly when hosts.yaml is absent (nothing registered → nothing
    compiled anywhere) — but only once the home is one we can actually
    read. A missing / not-a-repo home has no hosts.yaml either, so "not
    checked" rendered exactly like "checked, clean" (audit 2026-07-16
    MAJOR 5): the B-11 silent all-clear wearing a PASS. A ledger nobody
    can see cannot certify canon.

    The refusal set mirrors :func:`cli._home_gate` EXACTLY — missing and
    not-a-repo only. ``uninitialized`` is deliberately NOT a failure there
    (it is a real repo that simply was never bootstrapped, and the first
    capture bootstraps it), and a ledger with no layout and no hosts.yaml
    has no canon to have drifted from: that is a true, quiet skip.

    ``user_claude_md`` (N-8, code gate r1 fold): threaded straight
    through to :func:`_managed_host_for`'s PLAIN8 user-scope leg, the
    same override every other user-scope resolution site in this
    codebase accepts (``verbs.managed_target_for``, ``_resolve_target``)
    — ``None`` (the default; no current caller passes otherwise) keeps
    every existing behavior byte-identical, resolving against the
    operator's real ``~/.claude/CLAUDE.md``."""
    state = home_state(home)
    if state in ("missing", "not-a-repo"):
        return Verdict.FAIL, home_state_message(state, home)
    if not hosts_path(home).is_file():
        return Verdict.UNMEASURED, "hosts.yaml absent — drift not checked"
    failures: list[str] = []
    inactive: list[str] = []  # S-203
    checked = 0
    # U-hostmode PLAIN8: non-failing region-verdict notes (unknown/stale/
    # clean) for PLAIN-mode managed targets — never gate the boolean, but
    # DO ride the rendered string so the four verdicts stay distinguishable.
    plain_notes: list[str] = []
    # M-3 (code gate r2 fold): a running count of the "unknown provenance"
    # verdict specifically — every host routed before compile records
    # existed has this shape on its markers, and it self-heals one
    # target at a time (auto-adopted on its own next route/recompile,
    # REC5's seventh row). The per-record `plain_notes` line above
    # already names each one; this is the SUMMARY count doc 17's
    # migration paragraph promises.
    unknown_targets: list[str] = []  # S-102: named, in first-seen order
    for bucket in discover_buckets(home):
        resolved = bucket.path / "resolved"
        if not resolved.is_dir():
            continue
        for path in sorted(resolved.glob("lrn-*.md")):
            try:
                record = Record.from_path(path)
            except (RecordError, UnicodeDecodeError):
                continue
            if not domain.is_canon_live(record):
                continue
            destination = (record.routing or {}).get("destination")
            if destination not in (
                "skill-md", "claude-md", "reference", "new-skill"
            ):
                continue
            checked += 1

            if destination == "reference":
                ref_target = _reference_target_for(home, bucket, record)
                if ref_target is None and (
                    elsewhere := os_fit.lesson_host_reason(home, bucket, record)
                ) is not None:
                    inactive.append(f"{record.id}: {elsewhere}")  # S-203
                    continue
                if ref_target is None:
                    failures.append(
                        f"{record.id}: references target unresolvable via "
                        "hosts.yaml — register the host, then "
                        "`self-learn recompile`"
                    )
                elif not ref_target.is_file():
                    failures.append(
                        f"{record.id}: references file {ref_target} missing "
                        "— run `self-learn recompile`"
                    )
                else:
                    try:
                        ref_text = ref_target.read_text(encoding="utf-8")
                    except UnicodeDecodeError as exc:
                        # FW-66 (same treatment as reach): a compiler-owned
                        # target that fails to decode cannot be searched for
                        # the entry — FAIL naming the file, never a silent
                        # skip that reads as "present."
                        failures.append(
                            f"{record.id}: references file {ref_target} not "
                            f"readable as UTF-8 ({exc}) — presence cannot be "
                            "verified"
                        )
                    else:
                        if record.id not in ref_text:
                            failures.append(
                                f"{record.id}: entry missing from {ref_target} "
                                "— run `self-learn recompile`"
                            )
                continue

            target = _target_for(home, bucket, record)
            if target is None:
                if (elsewhere := os_fit.lesson_host_reason(home, bucket, record)) is not None:
                    inactive.append(f"{record.id}: {elsewhere}")  # S-203
                    continue
                failures.append(
                    f"{record.id}: target unresolvable via hosts.yaml — "
                    "register the host, then `self-learn recompile`"
                )
                continue
            if not target.is_file():
                failures.append(
                    f"{record.id}: target {target} missing — run "
                    "`self-learn recompile`"
                )
                continue
            try:
                text = target.read_text(encoding="utf-8")
            except UnicodeDecodeError as exc:
                failures.append(
                    f"{record.id}: target {target} not readable as UTF-8 "
                    f"({exc}) — entry marker cannot be verified"
                )
                continue
            begin = text.find(BEGIN_MARKER)
            end = text.find(END_MARKER)
            section = text[begin:end] if 0 <= begin < end else ""
            if f"({record.id})" not in section:
                failures.append(
                    f"{record.id}: entry marker missing from {target} — "
                    "run `self-learn recompile`"
                )
                continue
            # U-hostmode PLAIN8: the entry-marker check above is the ONLY
            # signal a git host needs (`gitops.paths_dirty` covers the
            # rest); a PLAIN host has no `git status` at all, so the
            # compile record's own region verdict is the one instrument
            # that can see a hand edit here — rendered as one of four
            # distinguishable strings (no compile record yet / clean /
            # stale / edited), only "edited" counted as drift.
            verdict = _plain_region_verdict(
                home, bucket, record, target, text, user_claude_md=user_claude_md
            )
            if verdict is not None:
                if verdict == "edited":
                    # the ONE verdict that is drift — GATE2/REC2's own
                    # refusal semantics, mirrored here as a FAILURE.
                    failures.append(
                        f"{record.id}: {target} was hand-edited outside "
                        f"self-learn (edited) — run `self-learn "
                        f"recompile --adopt {target}`"
                    )
                    continue
                if verdict == "unknown":
                    if str(target) not in unknown_targets:
                        unknown_targets.append(str(target))
                    plain_notes.append(
                        f"{record.id}: {target} has no compile record "
                        "yet (unknown provenance) — SKIP, tracking "
                        "begins at the next route/recompile"
                    )
                elif verdict == "stale":
                    plain_notes.append(
                        f"{record.id}: {target} matches the compile "
                        "record's prior observation (stale) — an "
                        "unlanded apply; `self-learn recompile` repairs it"
                    )
                else:  # "clean" — the ordinary, quiet case
                    plain_notes.append(
                        f"{record.id}: {target} matches its compile "
                        "record (clean)"
                    )
            # U-glob §6.6: for a pathed rule, EITHER scope, re-assert
            # every recorded glob still matches ≥1 file via the same
            # anchored probe route time uses (`glob_reaches`) — the same
            # drift class as a stale marker (files moved out from under
            # the pattern since routing), the same repair (`recompile`
            # surfaces it; the human retargets). A record whose bypass
            # was a deliberate "write-the-rule-first" zero-match (or a
            # legacy record carrying no reason at all) is exempt; a
            # "budget" bypass is NOT exempt — it is re-probed on every
            # audit, because a transient timeout must never buy a
            # permanent exemption (M10: 17.95s cold vs 3.7s warm — a
            # single cold-cache run can produce one). A LIVE "budget"
            # verdict during THIS audit is skipped silently, never
            # reported as drift — only a positive "none" determination
            # is (the gate refuses on "could not tell"; the audit does
            # not, §6.6's asymmetry).
            routing = record.routing or {}
            if routing.get("variant") == "rules":
                paths = routing.get("rules_paths") or []
                reason = routing.get("glob_bypass_reason")
                legacy_bypass = (
                    routing.get("allow_empty_glob") is True
                    and "glob_bypass_reason" not in routing
                )
                exempt = reason == "zero-match" or legacy_bypass
                if paths and not exempt:
                    if record.scope == "project":
                        host = bucket_project_path(bucket.path)
                        roots = (host,) if host is not None else None
                    else:
                        roots = _user_reachability_roots(
                            home, names.user_claude_file(DEFAULT_USER_CLAUDE_MD)
                        )
                    if roots is not None:
                        stale = [
                            p for p in paths if glob_reaches(roots, p) == "none"
                        ]
                        if stale:
                            listed = ", ".join(repr(p) for p in stale)
                            roots_str = ", ".join(str(r) for r in roots)
                            failures.append(
                                f"{record.id}: glob pattern(s) now match "
                                f"nothing under {roots_str}: {listed} — the "
                                "rule has gone stale (files moved); no "
                                "automated repair, the human retargets the "
                                "pattern"
                            )
    note = _inactive_note(inactive) + _leftover_note(home, failures)
    checked -= len(inactive)
    if failures:
        return Verdict.FAIL, "; ".join(failures) + note
    if not checked:
        if inactive:
            return Verdict.PASS, "no other routed managed-destination records" + note
        return Verdict.PASS, "no routed managed-destination records" + (note or " — no drift possible")
    ok_message = f"{checked} routed record(s) present in their compiled targets" + note
    if unknown_targets:
        # S-102 (M2.3): `recompile --adopt` takes a TARGET (the
        # option is `--adopt TARGET`), so the old bare "run `self-learn
        # recompile --adopt`" failed with "expected one argument". A plain
        # `recompile` records a region that is already correct (M2.4); a
        # target it refuses as hand-edited is adopted by name.
        ok_message = ok_message + _unrecorded_advice(home, unknown_targets)
    if plain_notes:
        ok_message = ok_message + " — " + "; ".join(plain_notes)
    return Verdict.PASS, ok_message


def _check_capture(home: Path) -> tuple[Verdict, str]:
    """(a) Round-trip a scratch record in a temp bucket under the home."""
    try:
        with tempfile.TemporaryDirectory(dir=home, prefix=".selftest-") as scratch:
            pending = Path(scratch) / "pending"
            pending.mkdir()
            record = Record.create(
                type="knowledge",
                scope="project",
                source="teach",
                fact="selftest scratch record — created and deleted in place.",
            )
            path = pending / f"{record.id}.md"
            record.write(path)
            Record.from_path(path).validate()
            path.unlink()
    except OSError as exc:
        return Verdict.FAIL, f"cannot write under {home}: {exc}"
    except RecordError as exc:
        return Verdict.FAIL, f"scratch record failed round-trip: {exc}"
    if gitops.identity_missing(home):
        # S-203: the cause, named before any lesson is stranded;
        # a WARN, never a FAIL (nothing is wrong with the ledger yet).
        return Verdict.WARN, (
            f"scratch record round-tripped under {home}, but "
            + identity_clause()
        )
    return Verdict.PASS, f"scratch record round-tripped under {home}"


def identity_clause() -> str:
    """One clause naming a missing Git identity as the cause, with the two
    commands (S-203): for one-line rows."""
    first, second = gitops.IDENTITY_COMMANDS
    return (
        "Git has no name or email set, so no lesson can be committed to the "
        "ledger; self-learn leaves that choice to you: "
        f"`{first}` and `{second}`, then `self-learn reconcile`"
    )


def _check_compiler(targets: dict[Path, list[Record]]) -> tuple[Verdict, str]:
    """(b) In-memory regeneration for every routed-to target; no writes.

    FW-66: the same class of gap as reach/drift — a target that exists
    but is not valid UTF-8 (hand edit, bad merge) must FAIL naming the
    file, never traceback (this check runs FIRST among the seven, so an
    unguarded read here crashed `--selftest` before any row printed)."""
    if not targets:
        return Verdict.PASS, "no routed records — nothing to compile"
    for target, records in targets.items():
        try:
            text = target.read_text(encoding="utf-8") if target.is_file() else ""
        except UnicodeDecodeError as exc:
            return Verdict.FAIL, f"{target}: not readable as UTF-8 ({exc})"
        try:
            compile_managed_text(text, records)
        except CompileError as exc:
            return Verdict.FAIL, f"{target}: {exc}"
    n = len(targets)
    return Verdict.PASS, f"regenerated {n} managed section{'s' if n != 1 else ''} in-memory"


def _check_markers(
    targets: dict[Path, list[Record]], skipped: list[str] | None = None
) -> tuple[Verdict, str]:
    """(c) 02 §4: flag ONLY targets that should have a section but have a
    missing/broken marker pair.

    *skipped* names the project buckets :func:`_section_targets` left out
    because their host is no longer registered; a PASS says so, so a skip
    never reads as a plain all-clear.

    FW-66: an undecodable target FAILs naming the file (same treatment as
    the missing-file branch just above it), never a raw traceback."""
    failures: list[str] = []
    for target, records in sorted(targets.items()):
        n = len(records)
        why = f"{n} routed record{'s' if n != 1 else ''}"
        if not target.is_file():
            failures.append(f"{target} ({why}): file missing")
            continue
        try:
            text = target.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            failures.append(f"{target} ({why}): not readable as UTF-8 ({exc})")
            continue
        begins, ends = text.count(BEGIN_MARKER), text.count(END_MARKER)
        if begins == 0 and ends == 0:
            failures.append(f"{target} ({why}): marker pair missing")
        elif (begins, ends) != (1, 1):
            failures.append(
                f"{target} ({why}): broken markers ({begins} begin / {ends} end)"
            )
        elif text.index(END_MARKER) < text.index(BEGIN_MARKER):
            failures.append(f"{target} ({why}): end marker precedes begin marker")
    note = ""
    if skipped:
        k = len(skipped)
        note = (
            f"; {k} project bucket{'s' if k != 1 else ''} of an unregistered "
            f"host not checked ({', '.join(sorted(skipped))})"
        )
    if failures:
        return Verdict.FAIL, "; ".join(failures) + note
    if not targets:
        if skipped:
            return Verdict.PASS, "no section owed on a registered host" + note
        return Verdict.PASS, "no routed records — no section owed anywhere"
    return Verdict.PASS, f"marker pairs intact on {len(targets)} target(s)" + note


def claude_runtime_dir() -> Path:
    """Where hook symlinks + settings.json live: ``SELF_LEARN_CLAUDE_DIR``
    (tests) or ``~/.claude``. Read-only for every check here."""
    return names.claude_root(use="runtime")


def _registered_hook_commands(settings_path: Path) -> tuple[list[str], str | None]:
    """Every hook command string registered in settings.json (all events).
    Returns (commands, problem) — problem is set when the file exists but
    cannot be parsed (a broken settings.json must FAIL loudly, not read as
    'nothing registered')."""
    if not settings_path.is_file():
        return [], None
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [], f"unparseable {settings_path}: {exc}"
    commands: list[str] = []
    hooks_cfg = data.get("hooks")
    if not isinstance(hooks_cfg, dict):
        return [], None
    for entries in hooks_cfg.values():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            for hook in entry.get("hooks") or []:
                cmd = hook.get("command") if isinstance(hook, dict) else None
                if isinstance(cmd, str):
                    commands.append(cmd)
    return commands, None


def _check_hooks(home: Path, claude_dir: Path) -> tuple[Verdict, str]:
    """M3 selftest extension (08 §8.1 Hook-selftest pin), read-only:

    - every CURRENTLY-ROUTED hook record's script exists, is executable,
      and carries the APPROVED bytes (``routing.hook.script``) — anything
      else FAILs naming ``self-learn recompile``;
    - a superseded/graduated hook record whose script still exists is an
      incomplete supersession (the M3-4 removal did not finish);
    - any settings.json registration referencing a ``self-learn-*`` hook
      whose ``~/.claude/hooks`` symlink is missing or dangling is flagged
      (the exact drift that silently no-ops a guard — repo doctrine).

    Loud, never mutating. Ledger-side checks skip cleanly when hosts.yaml
    is absent (nothing registered → nothing compiled anywhere), same rule
    as the drift check."""
    if os.name == "nt":
        from .primitives import capabilities

        if not capabilities.AVAILABLE["hooks"]:
            return Verdict.UNMEASURED, (
                "not available on this machine: hooks are not switched on for "
                "Windows yet, so no hook was checked"
            )
        return _check_hooks_windows(home, claude_dir)
    failures: list[str] = []
    checked = 0
    stale = 0
    pinned: list[str] = []
    inactive: list[str] = []  # S-203

    hosts_known = hosts_path(home).is_file()
    root = None
    if hosts_known:
        try:
            root = load_hosts(home).skills_root
        except HostsError as exc:
            failures.append(f"hosts.yaml unreadable: {exc}")
    root_elsewhere = os_fit.skills_root_other_system(home) if hosts_known else None

    for bucket in discover_buckets(home):
        resolved = bucket.path / "resolved"
        if not resolved.is_dir():
            continue
        for path in sorted(resolved.glob("lrn-*.md")):
            try:
                record = Record.from_path(path)
            except (RecordError, UnicodeDecodeError):
                continue
            routing = record.routing or {}
            if routing.get("destination") != "hook":
                continue
            meta = routing.get("hook") or {}
            rel = meta.get("script_path")
            live = domain.is_canon_live(record)
            if not hosts_known:
                continue  # skip cleanly — mirrored on the summary below
            if rel is None or root is None:
                if live:
                    failures.append(
                        f"{record.id}: hook-routed but its script is "
                        "unresolvable (no routing.hook.script_path or no "
                        "skills root) — supersede + re-route"
                    )
                continue
            if live and root_elsewhere is not None:
                # S-203: a registry written on the other system;
                # nothing here can find, let alone fix, its script.
                inactive.append(
                    f"{record.id}: {os_fit.inactive_text(os_fit.skills_root_reason(root_elsewhere))}"
                )
                continue
            script = root / rel
            if live:
                checked += 1
                if LOCALE_PIN_LINE in str(meta.get("script") or ""):
                    pinned.append(record.id)
                if not script.is_file():
                    failures.append(
                        f"{record.id}: hook script {script} missing — run "
                        "`self-learn recompile`"
                    )
                elif not script.stat().st_mode & 0o100:
                    failures.append(
                        f"{record.id}: hook script {script} is not "
                        "executable — run `self-learn recompile`"
                    )
                elif script.read_text(encoding="utf-8") != meta.get("script"):
                    failures.append(
                        f"{record.id}: hook script {script} drifted from "
                        "the approved bytes — never hand-edit a generated "
                        "guard; run `self-learn recompile` (durable change "
                        "= supersede)"
                    )
                elif isinstance(meta.get("examples"), dict):
                    # S-73: intact bytes are not a working hook. A warning
                    # hook FAILS OPEN, so one that stopped firing (jq gone,
                    # a changed grep) is silent everywhere but here: replay
                    # the record's own examples against the placed script.
                    # Read-only (a generated hook only reads stdin) and
                    # bounded (`replay_examples`, M-G).
                    mismatches = replay_examples(script, meta["examples"], meta, record.id)
                    if mismatches:
                        failures.append(
                            f"{record.id}: hook script {script} failed its "
                            "replay — " + "; ".join(mismatches)
                        )
            elif script.is_file():
                stale += 1
                failures.append(
                    f"{record.id}: INCOMPLETE SUPERSESSION — record is "
                    f"{record.status} but its script {script} still "
                    "exists; remove it and retire its settings.json entry"
                )

    if pinned:
        # Fix round 1, m2: a pinned guard on a host whose grep cannot match
        # under the pinned locale takes its fallback on every call (a deny
        # guard blocks, a warning is silent), examples or not.
        unusable = locale_problem()
        if unusable is not None:
            failures.append(
                f"{', '.join(pinned)}: {unusable} — every pinned guard here "
                "fails its locale check: a deny guard blocks every call it "
                "matches, a warning stays silent; install the C.UTF-8 locale "
                "(or GNU grep)"
            )

    settings_path = claude_dir / "settings.json"
    commands, problem = _registered_hook_commands(settings_path)
    if problem is not None:
        failures.append(problem)
    registrations = 0
    for cmd in commands:
        # Fold r2, item E (Astra 13): an OVERRIDE command is now emitted
        # as ONE shell argument (`hook_compiler.command_for`'s
        # `shlex.quote`) whenever its path is not already "shlex-safe" —
        # `Path(cmd).name` on the QUOTED string would then read the
        # trailing quote as part of the basename. `shlex.split` undoes
        # exactly that quoting; a malformed/legacy unquoted value (or one
        # this parser cannot tokenize) falls back to the raw string, the
        # same basename `Path(cmd).name` would have produced before this
        # fold.
        try:
            token = shlex.split(cmd)[0] if cmd.strip() else cmd
        except ValueError:
            token = cmd
        name = Path(token).name
        if not name.startswith("self-learn-"):
            continue
        registrations += 1
        link = claude_dir / "hooks" / name
        # exists() follows symlinks: a dangling symlink reads as missing —
        # exactly the silently-no-op'd-guard failure this check exists for.
        if not link.exists():
            failures.append(
                f"settings.json registers {cmd} but {link} is missing or "
                "dangling — run ./install.sh (or retire the entry)"
            )

    inactive_note = ""
    if inactive:
        inactive_note = f"; {len(inactive)} inactive on this machine ({'; '.join(inactive)})"
    if failures:
        return Verdict.FAIL, "; ".join(failures) + inactive_note
    if not hosts_known:
        # fold r3 (2026-09-04), corrected pin — gate r1's ruling on the
        # fold r2 edge: an absent hosts.yaml means the LEDGER WALK NEVER
        # RAN (every hook-routed record above hit `if not hosts_known:
        # continue`), so `checked == 0` here does not mean "zero
        # hook-routed records exist" the way it does below when the
        # walk actually ran and found none -- it means the walk never
        # looked. This must be UNMEASURED regardless of `registrations`:
        # a settings.json with resolvable registrations does not tell
        # you anything about records the walk never visited. (fold r2
        # conflated the two: its `checked == 0` PASS branch fired here
        # too whenever `registrations > 0`, printing "0 hook-routed
        # records" as though that were measured, when it was really
        # "not measured, walk skipped" — the same
        # never-print-reachable-for-what-you-didn't-see class this
        # module's own docstring contract names, `lrn-ea833a5b`.)
        # NOT the same case as an UNREADABLE-but-present hosts.yaml (a
        # few lines above, `except HostsError`): that one already FAILs
        # via `if failures:`, above, because the walk DOES run with
        # `root is None` and either the except block or a live
        # unresolvable record appends a failure. Do not fold these two
        # guards into one `if not hosts_known or root is None:` — that
        # would turn a broken registry from FAIL into UNMEASURED,
        # fail-open in the exact class `lrn-ea833a5b` exists to catch
        # (gate r2, 2026-09-04, nit 1).
        return Verdict.UNMEASURED, (
            "hosts.yaml absent — hook scripts not checked; "
            f"{registrations} registration(s) resolvable"
        )
    if checked == 0 and registrations == 0:
        if inactive:
            return Verdict.PASS, "0 live hook script(s) checked; 0 registration(s)" + inactive_note
        return Verdict.PASS, "no hook-routed records and no self-learn registrations"
    if checked == 0:
        # fold r2 (2026-09-04), corrected pin — gate r1 Blocker 1: a
        # resolved registration set IS a completed measurement (each
        # symlink was checked above; a dangling one would already have
        # FAILed), even with zero hook-routed records to verify
        # bytes/executability for — a healthy zero, exactly like the
        # other six checks' own "nothing to check" PASS rows, never an
        # UNMEASURED. (fold r1 shipped a `checked == 0 -> UNMEASURED`
        # branch here instead, which made a correctly installed home —
        # the plugin's own self-learn-pending.sh / self-learn-refread.sh
        # registered per install.sh, no hook lesson routed yet — exit 9:
        # following the install instructions made the health check
        # report WORSE than a less-complete install. This branch is now
        # reached ONLY when the ledger walk actually ran (hosts_known,
        # handled above) and genuinely found zero hook-routed records —
        # fold r3 moved the absent-registry case out to its own
        # UNMEASURED branch above so the two "checked == 0" reasons —
        # "looked and found nothing" vs. "never looked" — can no longer
        # collide.)
        return Verdict.PASS, (
            f"0 hook-routed records; {registrations} registration(s) "
            "resolvable" + inactive_note
        )
    return Verdict.PASS, (
        f"{checked} live hook script(s) intact; {registrations} "
        "registration(s) resolvable" + inactive_note
    )


def _check_hooks_windows(home: Path, claude_dir: Path) -> tuple[Verdict, str]:
    """:func:`_check_hooks` on native Windows (lane w5-activation), read-only.

    A guard runs here through its rule file and ``self-learn-hook.exe``
    (``hook_activation``'s Windows block), never through its Bash script, so
    the script is checked for presence and approved bytes only: no execute
    bit, no Bash replay. Each live guard's state is decided on its own
    (fix round 1, M4, :func:`hook_activation.record_registration`):
    REGISTERED only when its rule file is its current rule, a regular file,
    replays clean, and settings.json holds exactly self-learn's entry for it
    (event, matcher, program, every argument, timeout, failure policy);
    PLACED when the rule is there and nothing runs it (a delegated
    activation); anything else that refers to the rule file FAILs. A guard
    whose rule the evaluator cannot build is INACTIVE ON THIS MACHINE, with
    the reason, never counted as broken (a guard activated on Linux in a
    shared ledger is not a Windows failure), unless something here still
    places or runs its rule, which FAILs. A retired guard whose rule file or
    registration remains FAILs. Every ``self-learn-hook.exe evaluate`` entry
    no live guard owns FAILs: a deny entry left naming a rule blocks, or
    runs a rule nobody maintains. Shell-form ``self-learn-*`` registrations
    are checked as on Linux. A misshapen settings.json is a FAIL naming
    where, never a crash (m4)."""
    from pathlib import PureWindowsPath

    from . import hook_activation, hook_rules, powershell_spelling
    from .primitives import fsops

    failures: list[str] = []
    inactive: list[str] = []
    placed_only: list[str] = []
    # S-193: a live guard with nothing of it on this machine (one
    # routed or activated on another machine of a shared ledger, or routed
    # here and not yet activated). Lane w13-prompts: a guard on Bash now
    # registers for the PowerShell tool as well; `bash_only` holds the ones
    # an earlier self-learn registered for Bash alone, and `unix_spelled`
    # the registered ones whose examples show only a Unix spelling of a
    # command PowerShell spells as a cmdlet.
    not_active: list[str] = []
    bash_only: list[str] = []
    unix_spelled: list[str] = []
    checked = 0
    active = 0

    settings_path = claude_dir / "settings.json"
    _raw, data, problem, _bom, _crlf = hook_activation._read_settings_style(settings_path)  # noqa: SLF001
    if problem is not None:
        failures.append(problem)

    hosts_known = hosts_path(home).is_file()
    root = None
    if hosts_known:
        try:
            root = load_hosts(home).skills_root
        except HostsError as exc:
            failures.append(f"hosts.yaml unreadable: {exc}")
    root_elsewhere = os_fit.skills_root_other_system(home) if hosts_known else None

    # Rule files a live guard's exact registration owns; every other
    # `evaluate` entry is judged below.
    owned: set[str] = set()

    def _key(text: str) -> str:
        return hook_activation._canonical(text)  # noqa: SLF001 -- one path comparison (M7)

    for bucket in discover_buckets(home):
        resolved = bucket.path / "resolved"
        if not resolved.is_dir():
            continue
        for path in sorted(resolved.glob("lrn-*.md")):
            try:
                record = Record.from_path(path)
            except (RecordError, UnicodeDecodeError):
                continue
            routing = record.routing or {}
            if routing.get("destination") != "hook":
                continue
            meta = routing.get("hook") or {}
            rel = meta.get("script_path")
            live = domain.is_canon_live(record)
            if not hosts_known:
                continue
            if rel is None or root is None:
                if live:
                    failures.append(
                        f"{record.id}: hook-routed but its script is "
                        "unresolvable (no routing.hook.script_path or no "
                        "skills root) — supersede + re-route"
                    )
                continue
            script = root / rel
            rule_path = claude_dir / "hooks" / hook_activation.rule_file_name(script.name)
            still_there = rule_path.exists() or fsops.is_link(rule_path)
            runs = hook_activation._mentions(data, rule_path)  # noqa: SLF001
            if not live:
                if script.is_file():
                    failures.append(
                        f"{record.id}: INCOMPLETE SUPERSESSION — record is "
                        f"{record.status} but its script {script} still "
                        "exists; remove it and retire its settings.json entry"
                    )
                if still_there or runs:
                    failures.append(
                        f"{record.id}: record is {record.status} but its rule "
                        f"{rule_path} is still " + ("registered" if runs else "placed")
                        + " — remove the settings.json entry, then the file"
                    )
                continue
            if root_elsewhere is not None and not (still_there or runs):
                # S-203: a registry written on Linux.
                inactive.append(
                    f"{record.id}: {os_fit.inactive_text(os_fit.skills_root_reason(root_elsewhere))}"
                )
                continue
            checked += 1
            if not script.is_file():
                failures.append(
                    f"{record.id}: hook script {script} missing — run "
                    "`self-learn recompile`"
                )
                continue
            if not hook_activation._script_bytes_match(script, meta.get("script")):  # noqa: SLF001
                failures.append(
                    f"{record.id}: hook script {script} drifted from "
                    "the approved bytes — never hand-edit a generated "
                    "guard; run `self-learn recompile` (durable change "
                    "= supersede)"
                )
                continue
            examples = meta.get("examples") if isinstance(meta.get("examples"), dict) else None
            try:
                artifact, _note = hook_activation.rule_for_record(record, meta, script.name, examples)
            except hook_activation.RuleUnavailable as exc:
                if still_there or runs:
                    failures.append(
                        f"{record.id}: cannot run on this machine ({exc.reason}) "
                        f"but its rule {rule_path} is still "
                        + ("registered" if runs else "placed")
                        + f" — `self-learn hook deactivate {record.id}`"
                    )
                else:
                    inactive.append(
                        f"{record.id}: {os_fit.inactive_text(os_fit.rule_unavailable_reason(exc.reason))}"
                    )
                continue
            state, detail = hook_activation.record_registration(
                record, meta, script.name, claude_dir, data, artifact=artifact
            )
            if state in ("registered", "outdated"):
                active += 1
                owned.add(_key(str(rule_path)))
                if state == "outdated":
                    bash_only.append(record.id)
                spellings = powershell_spelling.unix_only_spellings(meta, meta.get("examples"))
                if spellings:
                    unix_spelled.append(f"{record.id}: {', '.join(spellings)}")
            elif state == "placed":
                placed_only.append(record.id)
            elif state == "absent":
                other = os_fit.guard_other_system(record)
                if other is not None:  # S-203: the ledger says whose it is
                    inactive.append(
                        f"{record.id}: {os_fit.inactive_text(os_fit.other_system_reason(other))}"
                    )
                else:
                    not_active.append(record.id)
            elif state == "broken":
                failures.append(f"{record.id}: {detail}")
                owned.add(_key(str(rule_path)))  # reported once, here

    registrations = 0
    for items in (data.get("hooks") or {}).values():
        for item in items:
            for handler in item.get("hooks") or []:
                cmd = handler.get("command")
                if not isinstance(cmd, str):
                    continue
                args = handler.get("args")
                if isinstance(args, list):
                    if PureWindowsPath(cmd).name.lower() != hook_activation.HOOK_PROGRAM:
                        continue
                    if not args or args[0] != "evaluate":
                        continue  # the plugin's own hooks: not a guard
                    registrations += 1
                    rule_arg = _rule_argument(args)
                    if rule_arg is not None and _key(rule_arg) in owned:
                        continue
                    if hosts_known:
                        failures.append(
                            f"settings.json runs {cmd} evaluate on "
                            f"{rule_arg or 'no rule file'}, which no live guard on this "
                            "machine owns (a retired lesson's entry, or one written by "
                            "hand) — remove the entry"
                        )
                        continue
                    if not Path(cmd).is_file():
                        failures.append(
                            f"settings.json runs {cmd}, which is missing — "
                            "reinstall self-learn (`uv sync`)"
                        )
                    try:
                        hook_rules.load_rule(Path(rule_arg or "").read_bytes())
                    except (OSError, hook_rules.RuleError) as exc:
                        failures.append(
                            f"settings.json runs the rule {rule_arg}, which is "
                            f"missing or unusable ({exc}); a deny rule then "
                            "blocks every call it matches — `self-learn hook "
                            "deactivate` its lesson, or remove the entry"
                        )
                    continue
                try:
                    token = shlex.split(cmd)[0] if cmd.strip() else cmd
                except ValueError:
                    token = cmd
                name = Path(token).name
                if not name.startswith("self-learn-"):
                    continue
                registrations += 1
                link = claude_dir / "hooks" / name
                if not link.exists():
                    # S-193: Linux's shell form (a script under
                    # ~/.claude/hooks); install.sh does not exist here.
                    failures.append(
                        f"settings.json registers {cmd} but {link} is missing — a "
                        "shell-form entry in Linux's form; on Windows self-learn "
                        "registers self-learn-hook.exe instead: remove this entry "
                        "(`self-learn hook activate <id>` registers a guard here)"
                    )

    note = ""
    if placed_only:
        note += f"; {len(placed_only)} placed but not registered ({', '.join(placed_only)})"
    if inactive:
        note += f"; {len(inactive)} inactive on this machine ({'; '.join(inactive)})"
    if not_active:
        note += (
            f"; {len(not_active)} not active on this machine ({', '.join(not_active)}): "
            "nothing of it is placed or registered here (a guard activated on another "
            "machine stays active there) — `self-learn hook activate <id>` turns it on here"
        )
    if bash_only:
        from .skill_scripts import _git_bash

        note += (
            f"; {len(bash_only)} watch only the Bash tool ({', '.join(bash_only)}), as an "
            "earlier self-learn registered them: Claude Code on Windows may run commands "
            "through its PowerShell tool, which they never see — `self-learn recompile` "
            "brings them forward to watch both"
        )
        if _git_bash() is None:
            note += (
                ", and this machine has no Git for Windows bash.exe, so Claude Code offers no "
                "Bash tool here and they never fire"
            )
    if unix_spelled:
        note += (
            f"; {len(unix_spelled)} watch Bash and PowerShell but were proven only against "
            f"a Unix spelling ({'; '.join(unix_spelled)}): no example shows the PowerShell "
            "cmdlet, so the pattern may only ever match the Bash spelling — a revised "
            "guard whose pattern and examples show both spellings closes the gap"
        )
    if failures:
        return Verdict.FAIL, "; ".join(failures) + note
    if not hosts_known:
        return Verdict.UNMEASURED, (
            "hosts.yaml absent — hook scripts not checked; "
            f"{registrations} registration(s) resolvable"
        )
    if checked == 0 and registrations == 0:
        return Verdict.PASS, "no hook-routed records and no self-learn registrations"
    if checked == 0:
        return Verdict.PASS, (
            f"0 hook-routed records; {registrations} registration(s) resolvable"
        )
    return Verdict.PASS, (
        f"{checked} live hook script(s) intact; {active} rule(s) registered on this "
        f"machine{note}; {registrations} registration(s) resolvable"
    )


def _rule_argument(args: list) -> str | None:
    """The rule file an ``evaluate`` argument list names, in either spelling
    the evaluator accepts (``--rule <file>`` or ``--rule=<file>``)."""
    for n, arg in enumerate(args):
        if not isinstance(arg, str):
            continue
        if arg == "--rule" and n + 1 < len(args) and isinstance(args[n + 1], str):
            return args[n + 1]
        if arg.startswith("--rule="):
            return arg.split("=", 1)[1]
    return None


def _check_surface(home: Path, claude_dir: Path) -> tuple[Verdict, str]:
    """U-pointer §4/§5: the reachability-emitter row. Read-only render of
    :func:`reachability.reachability_rows` — every per-record verdict is
    computed there; this function only counts and formats (§4.3's "one
    predicate, two renderers" rule).

    Refusal posture FIRST (r1 M-E), byte-identical in shape to
    :func:`_check_reach`'s opening: a `missing`/`not-a-repo` home FAILs
    loud rather than certifying a ledger nobody can see; an absent
    `hosts.yaml` is a clean, unmeasured PASS (nothing is registered, so
    nothing is compiled anywhere to check).

    The row's message grammar is NORMATIVE (§4.4): the head is present on
    every run, `; <U> UNMEASURABLE` / `; <X> UNREACHABLE` are present iff
    their count is nonzero, and the parenthetical names the DISTINCT
    unmeasurable reasons actually present — the resolved `claude_dir` is
    appended to it only when `claude-dir-absent` or `settings-unparseable`
    is among them (never unconditionally, r2 MAJOR 2)."""
    state = home_state(home)
    if state in ("missing", "not-a-repo"):
        return Verdict.FAIL, home_state_message(state, home)
    if not hosts_path(home).is_file():
        return Verdict.UNMEASURED, "hosts.yaml absent — reachability not checked"

    rows = reachability_rows(home, claude_dir)
    total = len(rows)
    # S-203, W-453: guards of another system or machine, and guards
    # switched off, are never counted, only named.
    inactive: tuple = tuple(getattr(rows, "inactive", None) or ())
    inactive_note = ""
    if inactive:
        inactive_note = f"; {len(inactive)} inactive on this machine (" + "; ".join(
            f"{v.record_id}: {v.detail}" for v in inactive
        ) + ")"
    if not total:
        if inactive:
            return Verdict.PASS, "no other records in the reachability domain" + inactive_note
        return Verdict.PASS, "no records in the reachability domain"

    reachable = [r for r in rows if r.state == "reachable"]
    unreachable = [r for r in rows if r.state == "unreachable"]
    unmeasurable = [r for r in rows if r.state == "unmeasurable"]

    # §4.4a: the one reason-specific override — `settings-unparseable`
    # fails the row (the instrument is present and broken), everything
    # else `unmeasurable` merely counts (the instrument is absent, not
    # the canon broken).
    fails_on_settings = any(r.reason == "settings-unparseable" for r in unmeasurable)

    msg = f"{len(reachable)} of {total} verified reachable by configuration"
    if unmeasurable:
        msg += f"; {len(unmeasurable)} UNMEASURABLE"
    if unreachable:
        msg += f"; {len(unreachable)} UNREACHABLE"
    if unmeasurable:
        reasons = sorted({r.reason for r in unmeasurable})
        note = ", ".join(reasons)
        if "claude-dir-absent" in reasons or "settings-unparseable" in reasons:
            note += f" — {claude_dir}"
        msg += f" (unmeasurable: {note})"

    msg += ". " + observation_text(observation_summary(rows))
    gaps = [r.record_id for r in rows if r.delivery_gap]
    if gaps:
        msg += " " + ", ".join(gaps)
    msg += inactive_note

    # M-K: FAIL wins outright (unreachable rows, or the settings-broken
    # override); otherwise PASS requires at least one row to have been
    # POSITIVELY measured reachable — a row set that is every bit as
    # `unmeasurable` (total > 0, reachable == 0, unreachable == 0) is a
    # row that never certified anything, so it is UNMEASURED, never a
    # free PASS by virtue of "nothing failed".
    if unreachable or fails_on_settings:
        return Verdict.FAIL, msg
    if not reachable:
        return Verdict.UNMEASURED, msg
    return Verdict.PASS, msg


def _check_hosts(home: Path) -> tuple[Verdict, str]:
    """(g) hosts (S-82): the registry, with a repo registered twice -- as
    the skills root and as a project host -- shown once with each
    registration's own mode (claude-skills: ``skills-root=git,
    project=plain``). Such a repo is legitimate; a write follows the mode
    of the registration it goes through (``hosts.host_mode``).

    FAILs when ``hosts.yaml`` will not parse, and when a repo registered
    twice in two modes still has routed skill lessons on the skills
    root's own ``claude-md`` -- that destination is refused there
    (``verbs._resolve_target_unguarded``), so ``recompile`` warns and
    skips them and their lines are no longer managed. The FAIL names the
    way out for the root's mode: under a git root, move each lesson to
    its SKILL.md (a removal is never refused); under a plain root, whose
    SKILL.md files git tracks, switch the root to git mode. UNMEASURED
    with no ``hosts.yaml`` (nothing registered to show), like the drift
    row."""
    state = home_state(home)
    if state in ("missing", "not-a-repo"):
        return Verdict.FAIL, home_state_message(state, home)
    if not hosts_path(home).is_file():
        return Verdict.UNMEASURED, "hosts.yaml absent — no registrations to show"
    try:
        hosts = load_hosts(home)
    except HostsError as exc:
        return Verdict.FAIL, f"hosts.yaml unreadable: {exc}"
    from . import project_skills

    try:
        exposed = project_skills.check_private_files(hosts)
    except (OSError, ValueError, gitops.GitOpsError) as exc:
        return Verdict.FAIL, f"Cannot check Git privacy of {project_skills.LOCAL}: {exc}"
    if exposed:
        return Verdict.FAIL, "Private skill files at risk: " + "; ".join(exposed)

    inactive = []
    for meta in sorted((home / "skills").glob("*/meta.yaml")):
        try:
            other = os_fit._other_system_of(os_fit._bucket_recorded_path(meta.parent))
            if other:
                inactive.append(f"{meta.parent.name} ({other})")
                continue
            bound = project_skills.read(meta)
            if not is_project_host(hosts, bound.host) and not project_skills.has_live(meta):
                continue
            if project_skills.dormant(meta, bound):
                continue
            skill = project_skills.resolve(home, meta.parent.name)
            if skill and skill.target.exists():
                project_skills.check_write(skill, removal=False, writing=True)
        except (HostsError, OSError, ValueError, RecordError, gitops.GitOpsError) as exc:
            return Verdict.FAIL, f"Project skill {meta.parent.name}: {exc}"
    count = len(hosts.projects) + (1 if hosts.skills_root is not None else 0)
    summary = f"{count} registration(s)"
    if inactive:
        summary += "; project skills inactive on this machine — " + ", ".join(inactive)
    root = hosts.skills_root
    if root is None or not any(
        Path(p).expanduser().resolve() == Path(root).expanduser().resolve()
        for p in hosts.projects
    ):
        return Verdict.PASS, f"{summary}; no repo is registered twice"
    resolved_root = Path(root).expanduser().resolve()
    root_mode = host_mode(home, resolved_root, registration="skills-root")
    project_mode = host_mode(home, resolved_root, registration="project")
    shown = (
        f"{summary}; {resolved_root} is registered twice: "
        f"skills-root={root_mode}, project={project_mode}"
    )
    if root_mode == project_mode:
        return Verdict.PASS, shown
    # S-112: the registration the daily host policy will change.
    owed = policy_changes(hosts)
    if owed:
        shown += "; the host policy (" + POLICY_RULE + ") sets " + ", ".join(
            change.text() for change in owed
        ) + " at serve's next daily pass"
    stranded: list[str] = []
    for bucket in discover_buckets(home):
        if bucket.scope != "skill":
            continue
        resolved_dir = bucket.path / "resolved"
        if not resolved_dir.is_dir():
            continue
        for path in sorted(resolved_dir.glob("lrn-*.md")):
            try:
                record = Record.from_path(path)
            except (RecordError, UnicodeDecodeError):
                continue  # the drift row names an unreadable record
            routing = record.routing or {}
            if domain.is_canon_live(record) and routing.get("destination") == "claude-md":
                stranded.append(record.id)
    if stranded:
        if root_mode == "git":
            # A removal is never refused there (S-82), and a git skills
            # root takes the lesson in its SKILL.md. S-112: the host
            # policy makes the project git too, after which the two modes
            # agree and the destination is accepted again.
            advice = (
                "the host policy's switch of the project registration to git "
                "ends the refusal; meanwhile move each to its SKILL.md "
                "(`self-learn reroute <id> --dest skill-md`), or retire it"
            )
        else:
            # A plain skills root's SKILL.md is tracked by git, so it takes
            # no lesson either (S-80): a reroute there is refused too. With
            # the root in git mode the two modes agree (the project is git)
            # and the destination is no longer refused.
            advice = (
                "a plain skills root's SKILL.md takes no lesson while git "
                "tracks it (S-80), so a reroute is refused too; switch the "
                f"skills root to git mode (`self-learn host set-mode "
                f"{resolved_root} git --skills-root`; from an agent's shell "
                "add `--note \"<why>\"`, under the user's standing grant), "
                "after which the two modes agree and the destination is no "
                "longer refused (the switch also takes self-learn's own "
                ".git/info/exclude lines for the files git mode now commits)"
            )
        return Verdict.FAIL, (
            f"{shown} — {len(stranded)} routed skill lesson(s) on the skills "
            f"root's own claude-md ({', '.join(stranded[:5])}), refused while the "
            f"two registrations' modes differ; {advice}"
        )
    return Verdict.PASS, shown


def _skill_stamp(skill_md: Path) -> tuple[bool, str | None]:
    """Whether *skill_md* carries the runner's ``metadata.self-learn``
    stamp, as ``(stamped, why_not_read)``. ``why_not_read`` is set (and
    ``stamped`` is False) when the file cannot be read or its frontmatter
    cannot be parsed; such a file is neither stamped nor unstamped here."""
    try:
        text = skill_md.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return False, f"{SKILL_ENTRY_FILE} cannot be read ({type(exc).__name__})"
    front = _read_frontmatter(text)
    if front.mapping is None:
        return False, f"{SKILL_ENTRY_FILE} has no readable frontmatter"
    meta = front.mapping.get("metadata")
    stamp = meta.get(SKILL_RUNNER_METADATA_KEY) if isinstance(meta, dict) else None
    return bool(stamp), None


def _skills_root_marketplace(root: Path) -> tuple[list[dict] | None, str | None]:
    """The skills root's marketplace entries, or ``(None, why)``."""
    path = root / ".claude-plugin" / "marketplace.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, f"{path} is missing"
    except (OSError, UnicodeDecodeError, ValueError):
        return None, f"{path} cannot be read as JSON"
    plugins = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(plugins, list):
        return None, f"{path} has no plugins list"
    return [entry for entry in plugins if isinstance(entry, dict)], None


def _owned_skill_problems(
    name: str,
    row: dict,
    root: Path,
    entries: list[dict] | None,
    claude_dir: Path,
) -> list[str]:
    """What is wrong on disk with one LIVE registry row; empty when nothing.
    The registry validated ``name`` and ``row['plugin']`` (kebab names, the
    plugin path ``plugins/<kebab>``), so joining them onto a root cannot
    leave it."""
    plugin_name = row["plugin"].split("/", 1)[1]
    folder = root / row["plugin"] / "skills" / name
    skill_md = folder / SKILL_ENTRY_FILE
    problems: list[str] = []

    if not folder.is_dir():
        problems.append(f"skill folder {folder} is missing")
    elif not skill_md.is_file():
        problems.append(f"{SKILL_ENTRY_FILE} is missing from {folder}")
    else:
        stamped, unreadable = _skill_stamp(skill_md)
        if unreadable:
            problems.append(f"{unreadable}, so its stamp cannot be checked")
        elif not stamped:
            problems.append(f"no metadata.{SKILL_RUNNER_METADATA_KEY} stamp in {skill_md}")

    if entries is not None:
        matching = [entry for entry in entries if entry.get("name") == plugin_name]
        if not matching:
            problems.append(f"no marketplace entry named {plugin_name}")
        elif len(matching) > 1:
            problems.append(f"{len(matching)} marketplace entries named {plugin_name}")
        else:
            source = matching[0].get("source")
            if isinstance(source, str) and posixpath.normpath(source) != row["plugin"]:
                problems.append(
                    f"marketplace entry {plugin_name} has source {source!r}, "
                    f"not ./{row['plugin']}"
                )

    link = claude_dir / "skills" / name
    if link.is_symlink():
        if not link.exists():
            problems.append(f"link {link} is dangling (it points at {os.readlink(link)})")
        elif link.resolve() != folder.resolve():
            problems.append(f"link {link} points at {link.resolve()}, not {folder}")
    elif link.exists():
        problems.append(f"{link} is not a link to {folder}")
    else:
        problems.append(f"link {link} is missing")
    return problems


def _check_owned_skills(home: Path, claude_dir: Path) -> tuple[Verdict, str]:
    """(h) owned_skills, with the ``overseer.skill_writing`` misread
    (S-107 amended 2026-10-31, S-107 part 6): a PASS becomes a WARN carrying
    :func:`settings.skill_writing_misread`'s sentence, and a FAIL's detail
    carries it too, so ``--selftest`` names a value the overseer reads as
    ``off`` without a row of its own (the row count stays twelve).
    UNMEASURED is left as it is: the home could not be measured."""
    verdict, detail = _check_owned_skills_registry(home, claude_dir)
    if verdict not in (Verdict.PASS, Verdict.FAIL):
        return verdict, detail
    misread = settings.skill_writing_misread(home)
    if misread is None:
        return verdict, detail
    if verdict == Verdict.PASS:
        return Verdict.WARN, f"{misread}; {detail}"
    return verdict, f"{detail}; {misread}"


def _check_owned_skills_registry(home: Path, claude_dir: Path) -> tuple[Verdict, str]:
    """(h) owned_skills (S-107): ``owned-skills.yaml`` against
    the disk, read-only. See the module docstring's row (h).

    Refusal posture first, like the hosts row: a ``missing`` or
    ``not-a-repo`` home FAILs loud. The registry is read with
    :func:`skill_registry.load`, which refuses by name; the row FAILs on
    that refusal rather than treating an unreadable registry as an empty
    one (an empty reading would pass a home whose skills were all lost).

    A LIVE row is checked against the skills root registered in
    ``hosts.yaml`` (folder, SKILL.md, stamp, marketplace entry) and
    against ``<claude_dir>/skills/<name>`` (the link self-learn makes,
    skill-writing plan D7). A RETIRED row is read as "expects nothing on
    disk" and checked for nothing. Then every ``plugins/*/skills/*`` in
    the skills root whose SKILL.md carries the stamp but has no registry
    row at all is named: the stamp says self-learn wrote it and the
    registry, which is the authority, does not know it."""
    state = home_state(home)
    if state in ("missing", "not-a-repo"):
        return Verdict.FAIL, home_state_message(state, home)
    try:
        registry = skill_registry.load(home)
    except skill_registry.SkillRegistryError as exc:
        return Verdict.FAIL, f"{skill_registry.REGISTRY_FILENAME} unreadable: {exc}"
    live = registry.live()
    retired = sorted(set(registry.skills) - set(live))

    root: Path | None = None
    root_problem: str | None = None
    if hosts_path(home).is_file():
        try:
            registered = load_hosts(home).skills_root
        except HostsError as exc:
            root_problem = f"hosts.yaml unreadable: {exc}"
        else:
            root = Path(registered).expanduser() if registered is not None else None
    else:
        root_problem = "hosts.yaml absent"

    if root is None:
        if live:
            why = root_problem or "no skills root is registered"
            return Verdict.FAIL, (
                f"{len(live)} live owned skill(s) ({', '.join(live[:5])}) but "
                f"the skills root cannot be found: {why}"
            )
        if root_problem == "hosts.yaml absent":
            return Verdict.UNMEASURED, (
                "hosts.yaml absent — no skills root to look for owned skills in"
            )
        if root_problem:
            return Verdict.UNMEASURED, f"{root_problem} — no skills root to look in"
        return Verdict.PASS, "no owned skills (no skills root is registered)"

    problems: list[str] = []
    broken = 0
    entries: list[dict] | None = None
    if live:
        if not root.is_dir():
            return Verdict.FAIL, (
                f"{len(live)} live owned skill(s) ({', '.join(live[:5])}) but the "
                f"skills root {root} is not a directory"
            )
        entries, market_problem = _skills_root_marketplace(root)
        if market_problem:
            problems.append(market_problem)
        for name in live:
            found = _owned_skill_problems(name, registry.skills[name], root, entries, claude_dir)
            if found:
                broken += 1
                problems.append(f"{name}: " + "; ".join(found))

    strays: list[str] = []
    if root.is_dir():
        for skill_md in sorted(root.glob(f"plugins/*/skills/*/{SKILL_ENTRY_FILE}")):
            skill = skill_md.parent.name
            if skill in registry.skills or skill in registry.registrations:
                continue
            try:
                # The key must appear as text for a stamp to exist at all;
                # this keeps the strict frontmatter reader off every file
                # that cannot carry it.
                if SKILL_RUNNER_METADATA_KEY not in skill_md.read_text(encoding="utf-8"):
                    continue
            except (OSError, UnicodeDecodeError):
                continue
            if _skill_stamp(skill_md)[0]:
                strays.append(skill)
    if strays:
        problems.append(
            f"stamped by self-learn (metadata.{SKILL_RUNNER_METADATA_KEY}) but with "
            f"no row in {skill_registry.REGISTRY_FILENAME}: {', '.join(strays)}"
        )

    if problems:
        if broken:
            head = f"{broken} of {len(live)} live owned skill(s) broken"
        elif live:
            head = f"{len(live)} live owned skill(s)"
        else:
            head = "no live owned skills"
        return Verdict.FAIL, f"{head} — " + "; ".join(problems)
    if not live:
        note = f" ({len(retired)} retired, nothing expected on disk)" if retired else ""
        return Verdict.PASS, "no owned skills" + note
    note = f"; {len(retired)} retired (nothing expected on disk)" if retired else ""
    return Verdict.PASS, (
        f"{len(live)} live owned skill(s) intact (folder, stamp, marketplace entry, "
        f"link)" + note
    )


def _check_sentinel() -> tuple[Verdict, str]:
    """(d) Hold + release a probe at the real cache-path resolution. A
    pre-existing LIVE sentinel belongs to another flow: heartbeat it as
    proof of writability, never delete it."""
    path = sentinel.sentinel_path()
    try:
        hold = sentinel.hold()
        if hold.owned:
            hold.release()
            return Verdict.PASS, f"probe held and released at {path}"
        if sentinel.heartbeat():
            return Verdict.PASS, f"live sentinel at {path} (another flow) — heartbeat ok"
        return Verdict.FAIL, f"live sentinel at {path} vanished mid-probe"
    except OSError as exc:
        return Verdict.FAIL, f"cannot write sentinel at {path}: {exc}"


def _check_invocation(home: Path) -> tuple[Verdict, str]:
    """`Doc-0`/`DC11` -- computed PROGRAMMATICALLY from
    :func:`provider.preflight`, never by parsing `doctor invocation`'s
    printed text. FAIL iff the doctor produced at least one FAIL row
    (unchanged). M-K: absent a FAIL, PASS requires the doctor to have
    positively measured at least one PASS row — a preflight whose rows
    are all SKIP/INFO or ordinary WARN decided nothing, and UNMEASURED says so,
    rather than reading a silent, uninformative sweep as certification.
    Retired selectors are advisory WARN, unless a real FAIL takes precedence."""
    rows = provider.preflight(home)
    if any(row.verdict == "FAIL" for row in rows):
        failing = ", ".join(sorted({row.name for row in rows if row.verdict == "FAIL"}))
        return Verdict.FAIL, f"FAIL row(s): {failing} — run `self-learn doctor invocation` for details"
    retired = [row.detail for row in rows if row.name == "retired" and row.verdict == "WARN"]
    if retired:
        return Verdict.WARN, "; ".join(retired)
    if not any(row.verdict == "PASS" for row in rows):
        return Verdict.UNMEASURED, (
            "no PASS/FAIL preflight row — run `self-learn doctor invocation` "
            "for details"
        )
    return Verdict.PASS, "run `self-learn doctor invocation` for details"


def _check_premises(home: Path) -> tuple[Verdict, str]:
    """S-104 (02 §3a.10.6): the premise check's health, one row. WARN
    names each written probe that has been `unavailable` on three sweeps in a
    row (a broken probe: the steward fixes or drops it); everything else
    (placement premises failing, how many could not be measured, how many
    placed lessons record no premises yet, when the sweep last ran) is
    information in the same line. It never FAILs and is never UNMEASURED: it
    reads the cache and the ledger and judges nothing the sweep has not. A
    reader that cannot read is a WARN, so a broken instrument does not pass for
    a healthy one."""
    from . import premise_sweep

    try:
        rows = premise_sweep.doctor_rows(home)
    except Exception as exc:  # noqa: BLE001 -- a broken row must not end the selftest
        return Verdict.WARN, f"the premise check could not be read ({type(exc).__name__})"
    detail = "; ".join(f"{row.name}: {row.detail}" for row in rows)
    if any(row.verdict == "WARN" for row in rows):
        return Verdict.WARN, detail
    return Verdict.PASS, detail


def _check_steward_queue(home: Path) -> tuple[Verdict, str]:
    """S-115: the positive selection invariant
    (`steward.stranded_lessons`): every queued lesson is selectable by the
    steward, held by the overseer, or in an unfinished run. FAIL lists each
    stranded lesson with what makes it terminal -- a defect in the selection
    code, or a state it never meant to leave. A census that cannot be taken
    is UNMEASURED: an unreadable ledger is not a clean queue."""
    from . import steward

    try:
        rows = steward.stranded_lessons(home)
    except Exception as exc:  # noqa: BLE001 -- a broken row must not end the selftest
        return Verdict.UNMEASURED, (
            f"the steward's queue could not be read ({type(exc).__name__}: {exc})"
        )
    if rows:
        listed = "; ".join(f"{row.record} [{row.bucket}]: {row.reason}" for row in rows)
        cause = ""
        if any("is not committed" in row.reason for row in rows) and gitops.identity_missing(home):
            # S-203: the cause, not only the consequence.
            cause = f" -- the cause: {identity_clause()}"
        return Verdict.FAIL, (
            f"{len(rows)} queued lesson(s) the steward never selects -- {listed}{cause}"
        )
    return Verdict.PASS, "every queued lesson is selectable or held"


def _check_scripts(home: Path) -> tuple[Verdict, str]:
    """S-261: one harmless script run in the helper scripts' container."""
    from .os_fit import helper_scripts_row

    verdict, detail = helper_scripts_row(home, run_one=True)
    return Verdict.WARN if verdict == "WARN" else Verdict.PASS, detail


def run_selftest(home: Path) -> int:
    """All checks, each loud, tri-state (M-K): PASS, FAIL, or UNMEASURED
    — a check that could not measure anything must never render or exit
    as though it passed. Exit 1 on any FAIL (unchanged); else
    ``EXIT_UNMEASURED`` (9, defined in :mod:`cli` beside its other exit
    constants — imported here, not at module scope, because :mod:`cli`
    imports THIS module while building its own namespace, so a top-level
    ``from .cli import ...`` here would be a real circular import; by the
    time this function actually RUNS, :mod:`cli` has always finished
    loading) on any UNMEASURED with no FAIL; else 0.

    Fourteen checks since S-261 added ``scripts`` (thirteen since S-115
    added ``steward-queue``, twelve since S-107 added ``owned_skills`` and
    S-104 added ``premises``; ten since S-82 added ``hosts``,
    2026-10-08). There is no
    ``worker`` row (fold r1, 2026-09-04). M-K originally shipped one as an unconditional, COUNTED
    UNMEASURED entry, which made every home — healthy or not — exit 9
    forever, since UNMEASURED means an instrument exists and could not
    look, and no instrument for the worker (M2) has ever been built.
    Reporting a verdict for a check that was never run turned the exit
    code into noise. The worker check (M2) is not yet implemented; it is
    tracked as a capability gap, not a row, and will earn a row only
    once M2 gives it something to measure. A fully healthy, fully
    configured home exits 0 again."""
    from .cli import EXIT_UNMEASURED

    if not home.is_dir():
        print(
            f"selftest: SELF_LEARN_HOME {home} does not exist — nothing to "
            "check (set SELF_LEARN_HOME or clone the ledger repo first)",
            file=sys.stderr,
        )
        return 1

    skipped_buckets: list[str] = []
    targets = _section_targets(home, skipped_buckets)
    results: list[tuple[str, Verdict, str]] = [
        ("capture", *_check_capture(home)),
        ("compiler", *_check_compiler(targets)),
        ("markers", *_check_markers(targets, skipped_buckets)),
        ("drift", *_check_drift(home)),
        ("reach", *_check_reach(home)),
        ("hooks", *_check_hooks(home, claude_runtime_dir())),
        ("surface", *_check_surface(home, claude_runtime_dir())),
        ("hosts", *_check_hosts(home)),
        ("owned_skills", *_check_owned_skills(home, claude_runtime_dir())),
        ("sentinel", *_check_sentinel()),
        ("invocation", *_check_invocation(home)),
        ("premises", *_check_premises(home)),
        ("steward-queue", *_check_steward_queue(home)),
        ("scripts", *_check_scripts(home)),
    ]
    if os.name == "nt":
        # The web UI's and the tray's tasks (opt-in): their real state.
        from . import _desktop_windows

        name, detail = _desktop_windows.selftest_row(home)
        results.append(("desktop", Verdict[name], detail))

    passed = failed = unmeasured = warned = 0
    for name, verdict, reason in results:
        print(f"selftest: {verdict.value} {name} — {reason}")
        if verdict is Verdict.PASS:
            passed += 1
        elif verdict is Verdict.FAIL:
            failed += 1
        elif verdict is Verdict.WARN:
            warned += 1
        else:
            unmeasured += 1
    if warned:
        print(f"selftest: {warned} warning(s)")
    print(f"selftest: {passed} passed, {unmeasured} unmeasured, {failed} failed")

    if failed:
        print(f"selftest: {failed} of {len(results)} checks FAILED", file=sys.stderr)
        return 1
    if unmeasured:
        return EXIT_UNMEASURED
    return 0
