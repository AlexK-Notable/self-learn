"""Auto-memory importer + S-13 prune sweep (T9).

Import (01 §3.2 / S-14; doc 13 §3): drain the native memory directory
(``~/.claude/projects/<proj>/memory/``) into the per-project bucket
(project-typed memories) / the user bucket as pending records, origin
preserved. Shape studied against the real dir:
``MEMORY.md`` is an index of ``- [Title](file.md) — hook`` lines; each
topic file is YAML frontmatter (``name`` / ``description`` /
``metadata.type`` / ``originSessionId``) + markdown body.

Contract choices (documented judgment calls):

- **One file = one memory = one record** — matching the memory system's own
  contract; never per-bullet splitting.
- Every ``*.md`` topic file in the directory imports (``MEMORY.md``
  excluded): an unindexed topic file still holds a memory; the index line,
  when present, is pruned alongside the file.
- All memory records are ``type: knowledge`` (``Fact`` = the frontmatter
  description, else the first body line; ``Context`` = the body). Memories
  are the platform's observations, not do/don't rules; triage re-classifies
  freely (02 §2).
- Scope: ``user`` when ``metadata.type`` is ``user`` or ``feedback`` (those
  are about how to work with the user, not about this project), ``project``
  otherwise (including files with no frontmatter).
- ``evidence.origin`` = ``memory/<file>.md#sha256:<12hex>`` of the
  normalized FULL file text (the shared normalization fn) — recomputable
  from the file alone, which is what lets the prune sweep detect drift.
  A memory file edited after import hashes differently, so re-import treats
  it as a new memory (the platform rewrote it) and the old record's file
  reference reports as drifted at prune time.

Dedupe: same all-statuses ``evidence.origin`` index as the backlog importer
(a rejected memory never resurrects). Every record body is secret-scanned
before write; hits skip that file (reported), never abort the run.

Prune (S-13): a POST-PROCESSING sweep over imported (``source:
auto-memory``) records in TERMINAL status only — routed / rejected /
superseded — never pending/deferred, never inline with adjudication.
It removes the topic file AND its ``MEMORY.md`` index line, refuses
in-flight records, leaves drifted files alone (origin hash no longer
matches the file — the memory changed since import), and reports exactly
what it did; ``dry_run`` lists without touching.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from . import gitops
from . import intents
from . import scan as scan_mod
from .hosts import capture_host_path
from .import_common import ImporterError, ImportReport, commit_import, existing_origins
from .ledger import discover_buckets
from .ledger_ops import create_record
from .normalize import sha_anchor
from .primitives import fsops
from .records import Record, RecordError

__all__ = ["PruneReport", "import_memory", "prune_memory"]

INDEX_BASENAME = "MEMORY.md"

#: metadata.type values that map to the user scope (about the user, not the
#: project); everything else — project, absent, unknown — stays project.
_USER_SCOPED_TYPES = frozenset({"user", "feedback"})

_ORIGIN_FORM = re.compile(r"^memory/(?P<file>[^#/]+\.md)#(?P<sha>sha256:[0-9a-f]{12})$")
_TERMINAL_STATUSES = frozenset({"routed", "rejected", "superseded"})


# ---------------------------------------------------------------- parsing


def _parse_frontmatter(text: str) -> tuple[dict, str]:
    """Lenient frontmatter split: (mapping, body). Files without a
    parseable frontmatter block yield ({}, whole text)."""
    if not text.startswith("---\n"):
        return {}, text
    closing = text.find("\n---\n", len("---\n") - 1)
    if closing == -1:
        return {}, text
    fm_text = text[len("---\n") : closing + 1]
    body = text[closing + len("\n---\n") :]
    try:
        data = YAML(typ="safe").load(fm_text)
    except YAMLError:
        return {}, text
    return (data, body) if isinstance(data, dict) else ({}, text)


def _memory_scope(frontmatter: dict) -> str:
    metadata = frontmatter.get("metadata")
    mtype = metadata.get("type") if isinstance(metadata, dict) else None
    return "user" if mtype in _USER_SCOPED_TYPES else "project"


def _first_line(text: str) -> str:
    for line in text.split("\n"):
        if line.strip():
            return line.strip()
    return ""


# ----------------------------------------------------------------- import


def import_memory(
    home: Path, memory_dir: Path, *, project_path: Path | None = None
) -> ImportReport:
    """Import every topic file under *memory_dir* (one file = one record)
    into the per-project bucket (project-typed memories) or the user
    bucket. ``project_path`` binds the project records (doc 13 §3:
    import_memory imports THIS project's memory — default: the git
    toplevel of cwd, else cwd; a linked git worktree of a registered
    project host binds to that host, FW-162). Idempotent via the
    all-statuses origin index; scan-then-write; ONE ledger commit per run
    (H-5)."""
    memory_dir = Path(memory_dir)
    if not memory_dir.is_dir():
        raise ImporterError(f"no memory directory at {memory_dir}")
    if project_path is None:
        project_path = capture_host_path(home, gitops.toplevel(Path.cwd()) or Path.cwd())

    known = existing_origins(home)
    report = ImportReport(source="auto-memory")

    # ONE lock across [first write → commit] (audit 2026-07-16 round 7 —
    # the invariant). `commit_import` takes it again re-entrantly and
    # pushes outside it. Refusing here costs nothing: the import is
    # idempotent by origin and re-runs.
    with intents.ledger_write(home) as recovered:  # S-62: checks for a pre-existing STOP first
        intents.announce_recovered(recovered)
        _import_topics(home, memory_dir, project_path, known, report)
        report.committed = commit_import(home, report)  # H-5: one commit/run
    return report


def _import_topics(
    home: Path,
    memory_dir: Path,
    project_path: Path,
    known: set[str],
    report: ImportReport,
) -> None:
    """The write loop. **The caller holds the ledger lock.**"""
    for path in sorted(memory_dir.glob("*.md")):
        if path.name == INDEX_BASENAME:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            report.unreadable.append(path.name)
            continue
        origin = f"memory/{path.name}#{sha_anchor(text)}"
        if origin in known:
            report.skipped_dup.append(origin)
            continue
        known.add(origin)

        frontmatter, body = _parse_frontmatter(text)
        description = frontmatter.get("description")
        fact = (
            description
            if isinstance(description, str) and description.strip()
            else _first_line(body) or path.stem
        )
        context = body.strip() or None
        record = Record.create(
            type="knowledge",
            scope=_memory_scope(frontmatter),
            source="auto-memory",
            fact=fact,
            context=context,
        )
        if scan_mod.scan(record.to_text()):
            report.scan_refused.append(origin)
            continue
        record.append_evidence({"origin": origin})
        created = create_record(
            home,
            record,
            project_path=project_path if record.scope == "project" else None,
        )
        report.touched.append(created)
        meta = created.parent.parent / "meta.yaml"
        if meta.is_file() and meta not in report.touched:
            report.touched.append(meta)
        report.created.append(record.id)
        report.origins[record.id] = origin

    return None


# ------------------------------------------------------------------ prune


@dataclass
class PruneReport:
    """Outcome of one S-13 sweep. Each list holds ``(record_id, filename,
    status)`` tuples; ``pruned`` means removed (or would-remove when
    ``dry_run``)."""

    dry_run: bool = False
    pruned: list[tuple[str, str, str]] = field(default_factory=list)
    refused_in_flight: list[tuple[str, str, str]] = field(default_factory=list)
    drifted: list[tuple[str, str, str]] = field(default_factory=list)
    missing: list[tuple[str, str, str]] = field(default_factory=list)
    unreadable: list[tuple[str, str, str]] = field(default_factory=list)

    def summary(self) -> str:
        verb = "would prune" if self.dry_run else "pruned"
        lines = [
            f"memory prune sweep ({'dry run' if self.dry_run else 'live'}): "
            f"{len(self.pruned)} {verb}, {len(self.refused_in_flight)} in-flight "
            f"refused, {len(self.drifted)} drifted (left alone), "
            f"{len(self.missing)} already gone"
        ]
        for rid, fname, status in self.pruned:
            lines.append(f"  - {verb} {fname} + its index line  ({rid}, {status})")
        for rid, fname, status in self.refused_in_flight:
            lines.append(f"  ! refused {fname}: {rid} is {status} (in flight)")
        for rid, fname, status in self.drifted:
            lines.append(
                f"  ! left {fname}: content changed since import ({rid}, {status})"
            )
        for rid, fname, status in self.missing:
            lines.append(f"  = {fname} already absent ({rid}, {status})")
        for rid, fname, status in self.unreadable:
            lines.append(f"  ! unreadable {fname} — left alone ({rid}, {status})")
        return "\n".join(lines)


def _memory_origin(record: Record) -> tuple[str, str] | None:
    """First ``memory/<file>.md#sha256:...`` evidence origin → (file, sha)."""
    for entry in record.evidence:
        origin = entry.get("origin")
        if isinstance(origin, str):
            m = _ORIGIN_FORM.match(origin)
            if m:
                return m.group("file"), m.group("sha")
    return None


def _drop_index_line(memory_dir: Path, filename: str) -> bool:
    """Remove the MEMORY.md index line(s) linking *filename*. True iff the
    index changed."""
    index = memory_dir / INDEX_BASENAME
    if not index.is_file():
        return False
    lines = index.read_text(encoding="utf-8").split("\n")
    link = re.compile(r"\(" + re.escape(filename) + r"\)")
    kept = [line for line in lines if not link.search(line)]
    if kept == lines:
        return False
    # D6 (Sprint 3 M-I wave 4): external tool's file (Claude Code's own
    # auto-memory index, not this ledger's truth -- NOT_REPO_TRUTH in
    # test_lock_invariant.py) -- symlinks refused, not followed; the file
    # is not ours to write through a link. Fold r1, MINOR-2: a DANGLING
    # symlink at MEMORY.md never reaches this call at all -- the
    # `index.is_file()` guard above (pre-existing, unchanged by this
    # move) is False for a link whose target is missing, so this function
    # already returned False before `fsops.atomic_write` is ever called;
    # `SymlinkRefused` only fires for a symlink to an EXISTING file.
    if os.name == "nt":  # the index keeps its own line endings
        from .compilers import keep_line_endings

        fsops.atomic_write(
            index, keep_line_endings(index, "\n".join(kept)), follow_symlinks=False,
            preserve_mode=True, fsync=True,
        )
        return True
    fsops.atomic_write(
        index, "\n".join(kept), follow_symlinks=False, preserve_mode=True, fsync=True
    )
    return True


def prune_memory(home: Path, memory_dir: Path, dry_run: bool = False) -> PruneReport:
    """S-13 sweep: for every ``source: auto-memory`` record under *home*,
    prune its memory file + index line iff the record is TERMINAL and the
    file still hashes to the imported origin. See the module docstring."""
    memory_dir = Path(memory_dir)
    report = PruneReport(dry_run=dry_run)

    for bucket in discover_buckets(home):
        for sub in ("pending", "resolved"):
            directory = bucket.path / sub
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.md")):
                try:
                    record = Record.from_path(path)
                except RecordError:
                    continue  # unparseable records never drive deletions
                if record.source != "auto-memory":
                    continue
                ref = _memory_origin(record)
                if ref is None:
                    continue
                filename, sha = ref
                item = (record.id, filename, record.status)

                if os.name == "nt":  # one local file name, directly in the folder
                    import sys

                    from ._windows_integration import memory_child

                    if memory_child(memory_dir, filename) is None:
                        print(f"left {filename!r}: not one file in {memory_dir} ({record.id})",
                              file=sys.stderr)
                        report.drifted.append(item)
                        continue
                target = memory_dir / filename
                if record.status not in _TERMINAL_STATUSES:
                    report.refused_in_flight.append(item)
                    continue
                if not target.is_file():
                    # C14 (M) / plan v2 §2: the target is already gone (a
                    # prior sweep's unlink, or a hand-deletion outside
                    # prune_memory) but the index line may still be
                    # dangling from that half-pruned state -- drop it here
                    # too so this branch SELF-HEALS instead of reporting
                    # "missing" forever with a stale link left behind.
                    # code-gate r1 fold MAJOR: this drop is filename-only
                    # (no provenance check possible -- the target that
                    # would let us verify content, as the success branch's
                    # sha_anchor gate does, is by definition absent here;
                    # MEMORY.md's `- [Title](file.md)` line carries no
                    # record id or sha of its own, and it is authored by
                    # the native memory tool, not by this importer, so
                    # there is no title/shape self-learn ever wrote to
                    # cross-check against). Residual: if a DIFFERENT
                    # memory were ever re-authored under this exact
                    # filename after this one's file vanished but before
                    # this sweep runs, its index line would still be
                    # dropped -- bounded by the fact that `target.is_file()`
                    # would be True the moment such a file actually
                    # existed again (routing that case through the
                    # sha-gated success/drifted branches instead, never
                    # this one), and by import's own origin-based dedupe,
                    # which does not create a second record for the same
                    # filename+sha. Gated by dry_run so a dry run mutates
                    # nothing, matching the success branch below.
                    if not dry_run:
                        _drop_index_line(memory_dir, filename)
                    report.missing.append(item)
                    continue
                try:
                    text = target.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    report.unreadable.append(item)
                    continue
                if sha_anchor(text) != sha:
                    report.drifted.append(item)  # changed since import
                    continue
                if not dry_run:
                    # Index line first (idempotent: dropping it twice is a
                    # no-op), THEN unlink -- so a crash between the two
                    # calls leaves at worst a dangling file with its index
                    # entry already gone, never a live index link pointing
                    # at nothing.
                    _drop_index_line(memory_dir, filename)
                    target.unlink()
                report.pruned.append(item)

    return report
