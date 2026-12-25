"""Observation-plane telemetry: cache spool + verb flush (11 §4, v2).

Two-plane mechanism, pinned by the 2026-07-14 audit (11 §4.2):

- **Any process may append events to the SPOOL** — ``<home-namespaced
  cache>/spool/<month>.<actor>.jsonl`` (doc 13 §6 / H-4: under
  ``${XDG_CACHE_HOME:-~/.cache}/self-learn/home-<hash>/``) — untracked
  transient state (S-7's ``~/.cache`` class). Single-line JSON, ``flock``
  on append (same-machine concurrent sessions are the common case).
- **Only human-triggered CLI verbs flush** the spool into the tracked
  plane — ``<home>/telemetry/<month>.<actor>.jsonl`` (doc 13 §3 layout;
  NEVER staged by a resolution verb's surgical commit). At flush the §1
  secret scan runs over every flushed line; a hit refuses the whole
  flush and leaves the spool intact.

Content discipline (11 §4.4): events carry ids, enums, versions, hashes,
counts — never lesson body text, quotes, transcript spans, or free text.
The one free-ish field, the offer decline reason, is a closed enum.

Flush truncates the spool file in place rather than unlinking it (the
inode stays stable, so a concurrent appender blocked on the flock can
never write into a deleted file — no reopen/retry dance). Empty spool
files from past months linger in the cache; that is deliberate and
harmless (~12 files/year).

Losing spool contents (cache wipe, crash before flush) degrades
analytics, never the ledger.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO, Iterable

from . import attribution, settings
from .ledger import resolve_home
from .primitives import chrono, fsops, locks, names
from .scan import scan as secret_scan

__all__ = [
    "DECLINE_REASONS",
    "EVENT_KINDS",
    "FlushReport",
    "NOTE_KINDS",
    "SCHEMA_VERSION",
    "ScanRefusal",
    "TelemetryError",
    "actor",
    "flush",
    "read_events",
    "spool_dir",
    "spool_event",
    "spool_quiet",
    "telemetry_dir",
]

#: Extending the closed event-kind set is a schema version bump (11 §4.3).
#: v1 → v2 (U-reach §2.2): `route` joins the set. v2 → v3 (U-readref §5.1):
#: `reference-read` joins the set. v3 → v4 (steward build, U6, 2026-09-13):
#: no kind joins the set this time — the `fire` kind's own `outcome` field
#: goes from the two-value `complied|violated` to the three-value
#: `suspected-compliance|suspected-violation|cannot-tell` (11 §4.3's "v2 of
#: this kind"), read-side mapped for old rows in `read_events` below. No
#: consumer filters on this number (`read_events`, `report.gather`,
#: `worker._recurrence_suspects` all key on `kind` alone — verified), so
#: the bump is honest bookkeeping, not a migration. v4 → v5 (S-248,
#: 2026-12-07): `skill-load` joins the set — one event per skill a
#: session loaded, read from the transcripts by code (`skill_loads.py`).
#: v5 → v6 (S-NEXT-store): fire can carry a checked occasion, including
#: result, found_by, checked, hook_silent and occurred_at (11 §4.3).
SCHEMA_VERSION = 6

#: The closed set (11 §4.3; v4 changed the `fire` payload's outcome values,
#: not the kind set; v5 added `skill-load`) — `route`, `reference-read` and
#: `skill-load` are code-emitted only (never via `telemetry note`; see
#: NOTE_KINDS below). `reference-read` (U-readref §5.1) is the observation
#: half of S-23's reopening condition — ids-only (§5.2/§5.3), never
#: model-emittable. `skill-load` carries a skill's name, a session id, a
#: time and two enums, never text.
EVENT_KINDS = frozenset(
    {
        "offer-made",
        "offer-declined",
        "capture",
        "card-shown",
        "card-decided",
        "fire",
        "recurrence-suspect",
        "staleness-flag",
        "surface-budget",
        "route",
        "reference-read",
        "skill-load",
    }
)

#: Kinds the model may emit via ``telemetry note`` (the offer ledger).
#: Everything else is code-emitted inside CLI paths (11 §4.3 table).
NOTE_KINDS = frozenset({"offer-made", "offer-declined"})

#: Closed decline-reason enum — no free text (11 §4.3, audit v2).
DECLINE_REASONS = ("not-durable", "wrong", "duplicate", "private", "later", "other")


class TelemetryError(Exception):
    """A telemetry operation refused or failed."""

    exit_code = 1


class ScanRefusal(TelemetryError):
    """Scan-at-flush hit: the whole flush is refused, the spool is intact."""


def _cache_base() -> Path:
    """The home-namespaced worker cache (doc 13 §6, H-4). Deferred import:
    worker imports this module at load time, so the top level must not
    import worker back."""
    from .worker import cache_dir

    return cache_dir()


def _checked_spool_path(root: Path, path: Path) -> Path:
    from .primitives._capture_windows import checked_path

    try:
        return checked_path(root, path)
    except ValueError as exc:
        raise TelemetryError(str(exc)) from exc


def spool_dir() -> Path:
    """The spool directory, XDG-resolved at call time (tests redirect it)."""
    if os.name == "nt":
        return _checked_spool_path(names.cache_root(), names.home_cache() / "spool")
    return _cache_base() / "spool"


def rejected_dir() -> Path:
    """Cache-only home of spool lines the secret scan refused at flush
    (2026-09-28, fail-state audit finding 13): never the ledger, never
    flushed, kept so a person can look at what was held back."""
    if os.name == "nt":
        return names.cache_root() / "private"
    return _cache_base() / "spool-rejected"


def telemetry_dir(home: Path | str) -> Path:
    """The tracked plane: ``<home>/telemetry/`` (doc 13 §3 layout — a
    top-level dir of the independent ledger home). Bucket discovery and
    ``--selftest`` skip this directory — its files are observation lines,
    not records (11 §4.2)."""
    return Path(home) / "telemetry"


def actor() -> str:
    """Machine name — the single-writer filename component (11 §4.2).
    ``SELF_LEARN_ACTOR`` overrides (tests; team-scale ``machine.user``).

    U-settings Phase 1: resolves through the registry's ``ledger.actor``
    entry (config.yaml ``ledger.actor`` > env ``SELF_LEARN_ACTOR`` >
    ``socket.gethostname()``, called lazily -- U-flip 2026-09-01, S-58:
    config wins; MINOR-2 review r2 fold, this file was the ninth of nine
    stale docstrings and was missed in the first review pass). Neither
    caller in this
    module (:func:`spool_event`) threads a ``home`` — telemetry spooling
    is home-independent (XDG cache, not the ledger) — so this falls back
    to :func:`resolve_home` for the config.yaml rung only."""
    value, _source = settings.resolve_setting(resolve_home(), settings.by_name("ledger.actor"))
    return str(value)


def _month(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).strftime("%Y-%m")


def _now_iso(now: datetime | None = None) -> str:
    """Thin wrapper kept for its ``now:`` parameter (a test-injected clock
    that must not be re-sampled) -- the format itself lives once, in
    :func:`self_learn.primitives.chrono.now_iso`."""
    return chrono.now_iso(now)


_OCCASION_OUTCOMES = {"followed": "suspected-compliance", "ignored": "suspected-violation",
                      "problem": "suspected-violation", "unclear": "cannot-tell"}


def _occasion(payload: dict) -> None:
    """The v6 fields share one vocabulary with the miner's older readers."""
    if (payload.get("result") not in _OCCASION_OUTCOMES or payload.get("found_by") not in ("reader", "search")
            or not isinstance(payload.get("checked"), bool)
            or payload.get("presence") not in ("present", "absent", "unknown")
            or chrono.to_dt(payload.get("occurred_at")) is None):
        raise TelemetryError("Invalid occasion.")
    payload["outcome"] = _OCCASION_OUTCOMES[payload["result"]]
    if payload.get("hook_silent") is not True:
        payload.pop("hook_silent", None)


def spool_event(kind: str, *, now: datetime | None = None, **payload) -> Path:
    """Append one event line to this actor's current spool file.

    Cache-only — no repo write, no commit, safe from any process
    (11 §2.5's ``telemetry note`` row). Returns the spool path written.
    """
    if kind not in EVENT_KINDS:
        raise TelemetryError(
            f"unknown event kind {kind!r} — v2 kinds: {sorted(EVENT_KINDS)}"
        )
    if kind == "fire" and "result" in payload:
        _occasion(payload)
    reason = payload.get("reason")
    if reason is not None:
        if kind != "offer-declined":
            raise TelemetryError("--reason applies to offer-declined only")
        if reason not in DECLINE_REASONS:
            raise TelemetryError(
                f"decline reason must be one of {list(DECLINE_REASONS)}, "
                f"got {reason!r} (closed enum — no free text, 11 §4.3)"
            )
    event = {
        "ts": _now_iso(now),
        "kind": kind,
        "actor": actor(),
        "schema_version": SCHEMA_VERSION,
        # Uniqueness nonce: two DISTINCT events can otherwise be
        # byte-identical (same second, same payload — e.g. two declined
        # offers in one burst), and read_events' crash-reflush dedupe
        # would wrongly collapse them. With the nonce, identical lines
        # can only be re-flushes. (Caught by the regime-audit tests.)
        "nonce": secrets.token_hex(4),
    }
    for key, value in payload.items():
        if value is None:
            continue
        if not isinstance(value, (str, int, float, bool)):
            raise TelemetryError(
                f"event field {key!r} must be a scalar (ids/enums/counts — "
                f"11 §4.4), got {type(value).__name__}"
            )
        event[key] = value
    line = json.dumps(event, separators=(",", ":"), sort_keys=True)

    if os.name == "nt":
        from .primitives._capture_windows import checked_path

        try:
            spool = spool_dir()
            actor_name = event["actor"]
            names.component_path(spool, actor_name)
            path = names.component_path(spool, f"{_month(now)}.{actor_name}.jsonl")
            checked_path(names.cache_root(), path.with_name(path.name + ".lck"))
            _cache_base()
        except ValueError as exc:
            raise TelemetryError(str(exc)) from exc
    else:
        path = names.component_path(spool_dir(), f"{_month(now)}.{actor()}.jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as fh:
        lease = locks.acquire(fh.fileno(), path=path, wait=None)
        try:
            # An interrupted write must not eat the next complete event.
            if fh.seek(0, os.SEEK_END):
                fh.seek(-1, os.SEEK_END)
                if fh.read(1) != b"\n":
                    fh.write(b"\n")
            fh.write((line + "\n").encode())
            fh.flush()
        finally:
            lease.release()
    return path


def spool_quiet(kind: str, **payload) -> Path | None:
    """Best-effort :func:`spool_event` for code-emitted events inside verb
    flows (capture, surface-budget): telemetry must never break the verb —
    a spool failure is a loud stderr warning, nothing more."""
    try:
        return spool_event(kind, **payload)
    except (TelemetryError, OSError) as exc:
        print(f"self-learn: telemetry spool failed: {exc}", file=sys.stderr)
        return None


def _event_files(directory: Path, strict: bool):
    """Landing must not mistake an I/O failure for an empty history."""
    if not strict:
        return sorted(directory.glob("*.jsonl"))
    try:
        return sorted(p for p in directory.iterdir() if p.suffix == ".jsonl")
    except FileNotFoundError:
        return []


def read_spooled(kinds: Iterable[str] | None = None, *, strict: bool = False) -> list[dict]:
    """The events still in this machine's spool (every actor's file), not
    yet flushed to the tracked plane; ``kinds`` narrows them. Reads only,
    without the spool lock (an append is one whole line). A line that does
    not decode or parse is skipped, as :func:`flush` drops it."""
    sdir = spool_dir()
    if not strict and not sdir.is_dir():
        return []
    wanted = set(kinds) if kinds is not None else None
    out: list[dict] = []
    for path in _event_files(sdir, strict):
        try:
            data = path.read_bytes()
        except OSError:
            if strict:
                raise
            continue
        for raw in data.split(b"\n"):
            try:
                event = json.loads(raw.decode("utf-8")) if raw.strip() else None
            except (UnicodeDecodeError, ValueError):
                continue
            if isinstance(event, dict) and (wanted is None or event.get("kind") in wanted):
                out.append(event)
    return out


@dataclass
class FlushReport:
    """What one flush moved: event count per tracked file touched.

    ``deferred_reason`` (M-M fold r1, gate MAJOR M-1) is set iff this
    flush could not even START moving events — ``commit_lock`` could not
    be taken (busy, or the repo itself is unavailable) — in which case
    every spooled line is STILL spooled (``deferred_events`` says how
    many) and ``events``/``files`` stay at their zero defaults. Without
    this field a deferral and an empty spool were indistinguishable to
    every caller: :meth:`summary` printed "spool empty",
    ``_flush_spool_best_effort`` returned ``"ok"``, and
    ``report.gather``'s ``counts_are_lower_bound`` read ``False`` while
    unflushed events sat invisibly in the spool."""

    events: int = 0
    files: list[Path] = field(default_factory=list)
    deferred_reason: str | None = None
    deferred_events: int = 0
    #: 2026-09-28 (fail-state audit finding 13): spool lines the secret
    #: scan refused, moved to :func:`rejected_dir` (cache only) so they no
    #: longer hold back every other line; one ``"<file>:<line>: <rules>"``
    #: per line, never the line's text.
    rejected: list[str] = field(default_factory=list)
    #: S-62 (§7.2a.5(3)): the ledger-write wrapper's own outcome at this
    #: flush's acquisition, handed back rather than printed here --
    #: `flush` is called both attended (`self-learn telemetry flush`)
    #: and unattended (the miner/worker's own flush call), which report
    #: it differently (print vs. log), so the caller decides. Plain
    #: `str` id lists, not `intents.RecoverResult` itself, so this
    #: dataclass needs no module-level import of `intents` (deferred
    #: everywhere else in this file for the same reason `gitops` is).
    recovered_rolled_forward: list[str] = field(default_factory=list)
    recovered_restored: list[str] = field(default_factory=list)

    def summary(self) -> str:
        if self.deferred_reason is not None:
            plural = "s" if self.deferred_events != 1 else ""
            return (
                f"telemetry flush deferred: {self.deferred_events} "
                f"event{plural} remain spooled — {self.deferred_reason}"
            )
        held = (
            f"; {len(self.rejected)} line(s) held back by the secret scan "
            f"in {rejected_dir()}"
            if self.rejected else ""
        )
        if not self.events:
            return "telemetry flush: spool empty" + held
        names = ", ".join(p.name for p in self.files)
        plural = "s" if self.events != 1 else ""
        return f"telemetry flush: {self.events} event{plural} → {names}" + held


def _hold_back(spool_path: Path, fh: BinaryIO, kept: list[str], refused: list[str],
               *, private_target: Path | None = None) -> None:
    """Move *refused* spool lines to the cache-only rejected file, then
    rewrite the spool (*fh*, whose flock the caller holds) with *kept*
    only (2026-09-28, fail-state audit finding 13). Both files live in
    the XDG cache, never the ledger. Rejected file FIRST: a crash in
    between leaves a line in both places (held back again next time),
    never in neither."""
    if os.name == "nt":
        assert private_target is not None
        fsops.private_write(private_target, "\n".join(refused) + "\n")
    else:
        target = names.component_path(rejected_dir(), spool_path.name)
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "a", encoding="utf-8") as out:
            out.write("\n".join(refused) + "\n")
            out.flush()
            fsops.flush_file(out.fileno())
    fh.seek(0)
    fh.truncate()
    if kept:
        fh.write(("\n".join(kept) + "\n").encode("utf-8"))
    fh.flush()


def filing_state(home: Path | str) -> dict:
    """How current the tracked plane is, without touching it (S-206):
    ``waiting``, the events still in the spool (lines that are not blank),
    and ``filed_at``, when events were last filed into ``<home>/telemetry``
    (the newest modification time among its files, ISO-8601 UTC; ``None``
    when nothing has ever been filed; a pull that brings another machine's
    events in moves it too). Takes no lock and never raises, whatever the
    spool's path check or the file system says: a spool that cannot be read
    counts nothing, and a line being written this instant may or may not be
    counted."""
    waiting = 0
    try:
        for spool_path in sorted(spool_dir().glob("*.jsonl")):
            try:
                with open(spool_path, "rb") as fh:
                    waiting += sum(1 for line in fh if line.strip())
            except OSError:
                continue
    except Exception:  # noqa: BLE001 - a read-only count never fails the report
        pass
    newest: float | None = None
    try:
        for tracked in telemetry_dir(home).glob("*.jsonl"):
            try:
                mtime = tracked.stat().st_mtime
            except OSError:
                continue
            newest = mtime if newest is None or mtime > newest else newest
    except Exception:  # noqa: BLE001 - as above
        pass
    filed_at = None
    if newest is not None:
        filed_at = chrono.now_iso(datetime.fromtimestamp(newest, timezone.utc))
    return {"waiting": waiting, "filed_at": filed_at}


def flush(home: Path | str, *, push: bool = True) -> FlushReport:
    """Move every spooled event into the tracked plane (11 §4.2).

    Every spool file is locked and every line scanned BEFORE anything
    moves. A line the secret scan refuses costs that line (2026-09-28,
    fail-state audit finding 13 — before, one hit refused the WHOLE flush
    and, never moved, blocked every later flush for good): it is appended
    to the same-named file under :func:`rejected_dir` (cache only, never
    the ledger), the spool file is rewritten without it while its lock is
    still held, and the hit is named in :attr:`FlushReport.rejected` and
    on stderr by file, line and rule — never the line's text. The clean
    lines flush as usual. Locks are taken in sorted-name order; appenders
    only ever hold one lock at a time, so ordering cannot deadlock.

    Crash windows (documented, not fully closed): dying between the
    tracked append and the spool truncate re-flushes those lines next
    time — :func:`read_events` dedupes identical lines, so downstream
    counts stay honest. A torn trailing tracked line (crash mid-append)
    is healed by prefixing a newline before the next append.

    The flushed files are staged (surgically — only the files this flush
    touched) and committed in the LEDGER repo with the pinned subject
    ``self-learn: telemetry flush <n> event(s)``, then best-effort pushed
    behind the :func:`gitops.has_remote` guard. ``push=False`` commits but
    publishes nothing — a verb invoked with ``--no-push`` said "keep this
    local", and a flush that pushed anyway would publish that verb's
    commit out from under it.

    M-M fold r1 (gate MINOR m-1): the tracked-plane append and its stage+
    commit are ONE continuous ``commit_lock`` hold, not two separate
    acquisitions — the lock opens before the first append and is still
    held when :func:`_commit_flush` stages and commits, closing the
    window a second producer could otherwise slip into between "append
    done" and "committed". Push stays OUTSIDE that hold (a push touches
    no index).

    That commit is this function's job because nothing else does it any
    more (audit 2026-07-16 MAJOR 3): the old docstring justified appending
    without committing by "autosync commits them on its normal cycle", but
    doc 13 H-5 removed the watcher from the ledger and no producer
    replaced it — so the tracked plane was never committed, never pushed,
    invisible on machine B, and destroyed by a re-clone. H-5's rule is
    that producers commit their own writes; telemetry is a producer. (A
    resolution verb's surgical commit still must never sweep these in —
    hence a commit of their own, not a shared one.)

    Git trouble is loud but never fatal: the events are already in the
    tracked file, and the next flush's commit sweeps them in.
    """
    home = Path(home)
    sdir = spool_dir()
    report = FlushReport()
    if not sdir.is_dir():
        return report

    if os.name == "nt":
        targets: dict[Path, Path] = {}
        line_numbers: dict[Path, list[int]] = {}
        quarantines: dict[Path, tuple[Path, list[str], list[str]]] = {}
    opened: list[tuple[Path, BinaryIO, list[str], locks.Lease]] = []
    try:
        # Phase 1: lock every spool file and scan every line. Nothing is
        # written until every line of every file has passed.
        for spool_path in sorted(sdir.glob("*.jsonl")):
            if os.name == "nt":
                _checked_spool_path(names.cache_root(), spool_path)
                _checked_spool_path(names.cache_root(), spool_path.with_name(spool_path.name + ".lck"))
                targets[spool_path] = _checked_spool_path(home, telemetry_dir(home) / spool_path.name)
                line_numbers[spool_path] = []
                physical_line = 0
            try:
                fh = open(spool_path, "r+b")
            except (FileNotFoundError, OSError):
                continue  # vanished between glob and open (cache cleaner)
            lease = locks.acquire(fh.fileno(), path=spool_path, wait=None)
            # FW-53: opened and decoded per LINE (binary read + per-line
            # decode), matching read_events' own fix — a spool file is
            # THIS-machine cache state (module docstring: "Losing spool
            # contents... degrades analytics, never the ledger"), so one
            # torn/corrupt line is dropped, never propagated into the
            # tracked plane, and never allowed to crash the flush of
            # every OTHER spool file's good events (the previous
            # ``open(..., encoding="utf-8")`` + ``fh.read()`` shape raised
            # UnicodeDecodeError on the FIRST bad byte, uncaught by the
            # `except telemetry.TelemetryError` guard around this call in
            # miner.py — turning even a run that landed candidates into
            # `status: failed`).
            lines: list[str] = []
            for raw_line in fh.read().split(b"\n"):
                try:
                    if os.name == "nt":
                        physical_line += 1
                        raw_line = raw_line.removesuffix(b"\r")
                    ln = raw_line.decode("utf-8")
                except UnicodeDecodeError:
                    continue
                if ln.strip():
                    lines.append(ln)
                    if os.name == "nt":
                        line_numbers[spool_path].append(physical_line)
            opened.append((spool_path, fh, lines, lease))
        for index, (spool_path, fh, lines, lease) in enumerate(opened):
            kept: list[str] = []
            refused: list[str] = []
            for i, line in enumerate(lines, 1):
                hits = secret_scan(line)
                if hits:
                    refused.append(line)
                    rules = ", ".join(sorted({hit.rule for hit in hits}))
                    if os.name == "nt":
                        i = line_numbers[spool_path][i - 1]
                    report.rejected.append(f"{spool_path.name}:{i}: {rules}")
                else:
                    kept.append(line)
            if not refused:
                continue
            if os.name == "nt":
                # Each batch gets a new file. No read/append to a legacy file
                # with unknown permissions, and no collision between ledgers.
                target = _checked_spool_path(names.cache_root(), rejected_dir() /
                                             f"spool-{secrets.token_hex(16)}.jsonl")
                quarantines[spool_path] = target, kept, refused
                continue
            _hold_back(spool_path, fh, kept, refused)
            opened[index] = (spool_path, fh, kept, lease)
        if os.name == "nt" and quarantines:
            try:
                # Create once, verify again before publishing another batch:
                # a formerly private directory may have been replaced.
                fsops.ensure_private_parent(rejected_dir())
                for index, (spool_path, fh, lines, lease) in enumerate(opened):
                    if spool_path in quarantines:
                        target, kept, refused = quarantines[spool_path]
                        _hold_back(spool_path, fh, kept, refused, private_target=target)
                        opened[index] = (spool_path, fh, kept, lease)
                        print(f"self-learn: held lines from {spool_path} saved to {target}", file=sys.stderr)
            except OSError as exc:
                raise ScanRefusal(f"cannot finish private quarantine ({exc}). Inspect the remaining "
                                  f"spool lines: {', '.join(report.rejected)}") from exc
        if report.rejected:
            print(
                "self-learn: telemetry flush held back "
                f"{len(report.rejected)} line(s) the secret scan refused "
                f"({'; '.join(report.rejected)}) — moved to {rejected_dir()}; "
                "the rest flushes",
                file=sys.stderr,
            )

        # Phase 2: everything scanned clean — move file by file, then
        # stage+commit, all under ONE commit_lock hold (M-M / P7 lock-
        # start gate, plan v2 §2/§5; M-M fold r1 MINOR m-1): a tracked-
        # plane append is a mutation of the ledger exactly like
        # `resolve_record`'s git mv, so the lock must open BEFORE it —
        # the same round-7 rule (module docstring above) applied to the
        # one producer round 7 never looked at — and stay held through
        # :func:`_commit_flush`'s stage+commit, not released and
        # reacquired, or a second producer could slip into the gap
        # between "appended" and "committed". Push stays OUTSIDE this
        # hold (see :func:`_commit_flush`'s docstring).
        #
        # If the lock cannot be taken at all (another producer wedged
        # mid-commit, or the repo itself is unavailable), NOTHING below
        # has run yet: the whole flush defers loud-but-not-fatal and the
        # spool is untouched (fold r1 MAJOR M-1 — `report.files` is still
        # empty in that case, which is exactly how the `except` below
        # tells "never appended" apart from "appended, commit failed").
        from . import gitops  # deferred: gitops is imported by every verb path
        from . import intents  # deferred, same reason (S-62: the ledger-write wrapper)

        # Fold r2 MINOR m-1: nothing to flush (every spool file was
        # empty) is NOT a deferral, even if commit_lock happens to be
        # busy right now — there is nothing pending for a busy lock to
        # defer. Return before the lock is even attempted, so an empty
        # spool never blocks on, or reports about, a lock it has no
        # need of. `finally` below still releases every spool handle.
        if not any(lines for _, _, lines, _ in opened):
            return report

        try:
            with intents.ledger_write(home) as recovered:  # S-62: checks for a pre-existing STOP first
                # §7.2a.5(3): handed back on the report, never printed
                # or logged HERE -- `flush` is called both attended
                # and unattended, and only the caller knows which.
                report.recovered_rolled_forward = list(recovered.rolled_forward)
                report.recovered_restored = list(recovered.restored)
                for spool_path, fh, lines, lease in opened:
                    if not lines:
                        continue
                    if os.name == "nt":
                        target = targets[spool_path]
                    else:
                        target = names.component_path(telemetry_dir(home), spool_path.name)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with open(target, "a+", encoding="utf-8") as out:
                        if os.name == "nt":
                            out.reconfigure(newline="\n")
                        target_lease = locks.acquire_ledger_target(out.fileno())
                        try:
                            # Heal a torn trailing line from a previous
                            # crashed append: never concatenate onto it.
                            out.seek(0)
                            existing = out.read()
                            if existing and not existing.endswith("\n"):
                                out.write("\n")
                            # A crash after the append can leave the same
                            # nonce in both places. Replay only missing fires.
                            if any('"kind":"fire"' in line for line in lines):
                                prior = set(existing.split("\n"))
                                lines = [ln for ln in lines if '"kind":"fire"' not in ln or ln not in prior]
                            if lines:
                                out.write("\n".join(lines) + "\n")
                            out.flush()
                            fsops.flush_file(out.fileno())
                            fsops.sync_parent(target)
                        finally:
                            target_lease.release()
                    # Truncate in place: the inode stays stable, so a
                    # writer blocked on our flock appends to THIS file,
                    # never a deleted one.
                    fh.seek(0)
                    fh.truncate()
                    # Fold r2 n-2/n-3: release THIS spool file's flock
                    # (and close it) the instant its own read-and-
                    # truncate cycle is done, rather than holding it
                    # through the git stage+commit that follows. The
                    # spool flock's only job is to stop a concurrent
                    # producer's write from being lost between the read
                    # (phase 1) and this truncate — it has nothing to
                    # do with the git index, which commit_lock already
                    # guards on its own. Holding it further was scope
                    # creep from the single-hold restructure (fold r1
                    # MINOR m-1), not a deliberate widening.
                    lease.release()
                    fh.close()
                    report.events += len(lines)
                    report.files.append(target)
                # Still inside the SAME hold (m-1): stage+commit, never a
                # second acquisition.
                _commit_flush(home, report)
        except gitops.GitOpsError as exc:
            if not report.files:
                # Fold r1 MAJOR M-1: the lock itself could not be taken
                # (or the repo is unavailable) — nothing was appended,
                # every spooled line is still on disk. The reason comes
                # straight from the exception text (fold r1 NIT n-1: a
                # `GitOpsError` here is not always "lock busy" — it can
                # also be "not a git repository" — so it is never
                # hardcoded).
                report.deferred_reason = str(exc)
                report.deferred_events = sum(len(lines) for _, _, lines, _ in opened)
                print(
                    f"self-learn: telemetry flush deferred — {exc}; spool "
                    "intact, the next flush retries",
                    file=sys.stderr,
                )
            else:
                # The append already happened (still holding the lock);
                # `_commit_flush`'s stage/commit is what failed. Genuinely
                # benign (unchanged from pre-fold): the events are on disk
                # and the NEXT flush's commit sweeps them in.
                if gitops.identity_missing(home):
                    # S-203: name the cause without Git's block;
                    # the commands are printed once, by the verb itself.
                    print(
                        "self-learn: telemetry events are flushed but not "
                        "committed — Git has no name or email set; the next "
                        "flush after you set them commits them",
                        file=sys.stderr,
                    )
                    return report
                print(
                    f"self-learn: telemetry flush commit failed ({exc}) — "
                    "the events are flushed but uncommitted; the next "
                    "flush commits them",
                    file=sys.stderr,
                )
            return report
    finally:
        # Fold r2 n-2/n-3: a spool file whose truncate already ran (and
        # already released/closed its own handle, above) must not be
        # touched again here — `fh.fileno()` on an already-closed file
        # object raises `ValueError` before `flock` ever runs, and a
        # double-close is itself a bug even where it wouldn't. Every
        # OTHER handle (skipped as empty, or never reached because the
        # scan/lock/commit raised first) is still open and still needs
        # this cleanup.
        for _path, fh, _lines, lease in opened:
            if fh.closed:
                continue
            try:
                lease.release()
            finally:
                fh.close()

    if report.files and push:
        try:
            if os.name == "nt":
                from .primitives.capabilities import hint

                result = gitops.push_pending(home)
                if not result.ok and not result.intent_stopped:
                    sys.stderr.write(hint("push"))
            else:
                gitops.push_pending(home)
        except gitops.GitOpsError as exc:
            print(
                f"self-learn: telemetry flush committed but not pushed ({exc})",
                file=sys.stderr,
            )
    return report


def _commit_flush(home: Path, report: FlushReport) -> None:
    """H-5 (doc 13 §5): the producer commits its own writes. Surgical
    staging (only the flushed files), pinned subject. Raises
    :class:`gitops.GitOpsError` on failure — the caller (:func:`flush`)
    is the one that knows whether anything was appended yet, and prints
    accordingly.

    M-M fold r1 (MINOR m-1): this function no longer opens its own
    ``commit_lock`` or pushes — the CALLER must already hold the lock
    (opened before the first append, per :func:`flush`'s docstring), so
    append and commit are one continuous critical section rather than two
    separate hand-offs a racing writer could slip between. The push half
    lives in :func:`flush`, after that hold is released (a push touches
    no index — see the :mod:`self_learn.gitops` docstring for the scope
    and the probe behind it)."""
    if not report.files:
        return
    from . import gitops  # deferred: gitops is imported by every verb path

    # This flush was the reported thief: it runs from the DETACHED
    # worker (run end) as well as from foreground verbs, and its bare
    # index-wide commit swept a racing verb's git mv-ed rename into
    # "self-learn: telemetry flush N events" — the verb's pinned
    # subject then never entered history (H-6). Scope the commit to the
    # flushed files (the lock itself is the CALLER's, already held).
    gitops.stage(home, report.files)
    plural = "s" if report.events != 1 else ""
    gitops.commit(
        home,
        f"self-learn: telemetry flush {report.events} event{plural}",
        body=attribution.stamp(None),
        paths=report.files,
    )


#: 11 §4.3 (steward build, U6, 2026-09-13 amendment): the `fire` kind's
#: `outcome` went from two values to three. Two DISTINCT legacy shapes
#: read as the new vocabulary:
#: - a row with the OLD two-value enum (`complied`/`violated`, written by
#:   the pre-U6 crossover) maps to its new-vocabulary equivalent;
#: - a row that predates `outcome` entirely (no key at all — the shape
#:   the amendment says the kind ORIGINALLY had, `confidence` only) reads
#:   as `cannot-tell`, since the digest evidence behind it was never
#:   categorized either way.
#: A row already carrying a v4 value passes through unchanged. Non-`fire`
#: events and any `outcome` value outside this map (defensive; the
#: acceptance check in miner.py never lets an unrecognized value land)
#: are left untouched.
_LEGACY_FIRE_OUTCOME = {"complied": "suspected-compliance", "violated": "suspected-violation"}


def _mapped_fire_event(event: dict) -> dict:
    """Read-side mapping for one event (11 §4.3). Returns a NEW dict when
    a `fire` event's `outcome` needs translating; returns ``event``
    itself (no copy) otherwise, so a v4-native row is byte-identical
    through this function."""
    if event.get("kind") != "fire":
        return event
    outcome = event.get("outcome")
    if outcome is None:
        mapped = "cannot-tell"
    elif outcome in _LEGACY_FIRE_OUTCOME:
        mapped = _LEGACY_FIRE_OUTCOME[outcome]
    else:
        return event
    return {**event, "outcome": mapped}


def _occasion_lines(raw: bytes, record: bytes) -> Iterable[bytes]:
    """Find candidate lines using the writer's literal ASCII keys and ids."""
    offset = 0
    while (key := raw.find(b'"result"', offset)) != -1:
        start = raw.rfind(b"\n", 0, key) + 1
        end = raw.find(b"\n", key)
        if end == -1:
            end = len(raw)
        if raw.find(record, start, end) != -1:
            yield raw[start:end]
        offset = end + 1


def read_events(home: Path | str, *, map_legacy_outcome: bool = True,
                strict: bool = False, occasion_record: str | None = None) -> list[dict]:
    """Every event in the tracked plane, ts-ordered (11 §5: ts is the
    order; cross-machine order is partial and callers must say so).

    Lenient by design — telemetry is cheap truth, never fatal: non-JSON
    lines, non-mapping lines, and lines without a string ``kind`` are
    skipped; byte-identical duplicate lines (the crash-between-append-
    and-truncate re-flush window) are counted once.

    FW-53: decoded per LINE, not per file — a single line that is not
    valid UTF-8 (a torn write, a corrupted byte) is skipped exactly like
    a non-JSON line already was, and never takes its file's other,
    perfectly good lines down with it. Reading the whole file as one
    ``str`` first (the previous shape) meant one bad byte ANYWHERE raised
    before the per-line loop even started — for a caller on the miner's
    path (`_event_seen`, called at the top of every `_reconcile_and_land`)
    that was `run()`'s outer handler turning the whole nightly run into
    `status: failed` over one torn telemetry line.

    ``map_legacy_outcome`` (11 §4.3, U6): default ``True`` maps a `fire`
    event's legacy ``outcome`` to the current three-value vocabulary (see
    :func:`_mapped_fire_event`) — every ordinary caller (`report.gather`,
    the steward, the UI) wants this. `_event_seen` in miner.py passes
    ``False``: its backfill needs the RAW on-disk value, since only a row
    literally never touched by this mapping can be proven to predate the
    acceptance check that now refuses the old enum — the one honest
    signal that a `violated` fire is legacy, not new.

    With ``occasion_record``, return only that lesson's fires carrying a
    result, without decoding unrelated telemetry."""
    tdir = telemetry_dir(home)
    events: list[dict] = []
    seen: set[str] = set()
    record_bytes = occasion_record.encode() if occasion_record is not None else None
    if not strict and not tdir.is_dir():
        return events
    for path in _event_files(tdir, strict):
        try:
            raw = path.read_bytes()
        except OSError:
            if strict:
                raise
            continue
        lines = raw.split(b"\n") if record_bytes is None else _occasion_lines(raw, record_bytes)
        for raw_line in lines:
            try:
                line = raw_line.decode("utf-8").strip()
            except UnicodeDecodeError:
                continue
            if not line or line in seen:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict) and isinstance(event.get("kind"), str):
                if occasion_record is not None and (
                    event["kind"] != "fire" or event.get("record") != occasion_record or "result" not in event
                ):
                    continue
                seen.add(line)
                events.append(event)
    events.sort(key=lambda e: str(e.get("ts", "")))
    if map_legacy_outcome:
        events = [_mapped_fire_event(e) for e in events]
    return events
