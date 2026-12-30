"""premise_sweep.py -- the daily premise sweep (premise-check design, unit
U2, plus the sweep half of unit U8; decision row S-104, assigned
at landing).

:mod:`premises` is the field, the closed catalog of read-only probes and
the single comparison. This module is what runs them on a schedule and
remembers what they said, so that a change is noticed only when it is real:

- **The sweep** (:func:`run`) is one job of the ``serve`` process, due once
  a day and run before the steward. It walks every live routed lesson, runs
  every written probe, derives the three placement premises of each lesson
  (``@reach``, ``@writable``, ``@intact``; U8), and appends what it saw to
  the cache. It calls no model. Its only ledger writes are the ``refresh``
  re-baselines (:func:`_refresh_record`), under the commit lock.
- **The cache** is ``<cache>/premises/observations.jsonl`` (the last
  :data:`HISTORY_KEEP` observations per probe and per placement premise)
  and ``<cache>/premises/sweep.json`` (when the sweep last ran). Losing
  both delays a trigger by a day and loses nothing: a written premise's
  baseline lives on its record, and a placement premise has no baseline.
- **Change detection** (:func:`judge_probe`, :func:`judge_placement`): a
  value that differs from the baseline counts only when it stays different
  on :data:`STABLE_SWEEPS` sweeps in a row and the two observations agree
  (a service restarting or a file half-edited does not trigger). Three
  exceptions, each from the design: a ``ledger`` probe counts on first
  sight (a person or a ledger verb made the change); a baseline recorded
  as ``contradicts-claim`` counts from the sweep after it was written; and
  ``unavailable`` NEVER counts, in either direction (fail-closed; lrn-6d21607e).
  Three ``unavailable`` sweeps in a row make a written probe "broken"
  (:func:`doctor_rows`), which is a report, not an input.
- **Refresh** (``on_change: refresh``): a stably moved premise whose
  author chose ``refresh`` is re-baselined by code with no model call. That
  is the only thing the sweep writes to the ledger; the commit subject is
  ``self-learn: premises refresh lrn-<id> <premise ids>``.
- **Placement premises** (U8) are derived, never written, and judged by
  their current state rather than a stored baseline: ``@reach`` from
  :func:`reachability.reachability_rows`, ``@writable`` from the S-80 check
  (:func:`verbs._plain_write_check`, read-only), ``@intact`` from the compile
  record's verdict for the lesson's managed region. A failing ``@intact`` is
  put on the lessons whose entry line differs or is gone (the region is
  rendered from the ledger again and compared line by line); when the edit
  touches no entry, or the region cannot be matched to the ledger, it goes on
  the region's first lesson in file order and says so.
- **The read verb** (:func:`check`, ``self-learn premises check``) runs the
  same probes now and prints premise, baseline, current value and verdict.
  It writes NOTHING (not even the cache): a person running it twice must not
  make a flapping value look stable.
- **What this module does not do:** it does not decide anything, put a lesson
  in front of the steward, or write the ``premises`` field of a lesson
  (apart from the refresh above). The steward's input (U3/U4) reads the
  cache file directly, so the file's row keys (``record``, ``premise``,
  ``psha``, ``state``, ``value_sha``, ``failing``, ``observed_at``, ...) are
  its contract; :func:`confirmed_moves` is the same judgement for the read
  verb and the sweep's own count. Its placement half (U8,
  S-104) reads :func:`confirmed_placement_moves`, the cache
  alone, and the verbs that fold or restore a hand-edited block read
  :func:`confirmed_intact_values`.

The switch is ``premises.enabled`` (tier C, default TRUE; agents never set
it). With it false the job is never due and :func:`run` does nothing unless
forced; :func:`check` works either way.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from . import (
    attribution,
    compiled,
    compilers,
    config,
    domain,
    gitops,
    intents,
    premises,
    reachability,
    sentinel,
    settings,
    verbs,
)
from .hosts import HostsError, host_mode, host_slug, load_hosts
from .ledger import Bucket, discover_buckets
from .ledger_ops import find_record_path
from .primitives import chrono, fsops, names
from .records import Record, RecordError

__all__ = [
    "BROKEN_PROBE_SWEEPS",
    "MOUNT_WAIT_DAYS",
    "CheckRow",
    "DoctorRow",
    "HISTORY_KEEP",
    "MIN_SWEEP_GAP_SECS",
    "Movement",
    "STABLE_SWEEPS",
    "SWEEP_INTERVAL_SECS",
    "SweepResult",
    "broken_tail",
    "check",
    "confirmed_intact_values",
    "confirmed_moves",
    "confirmed_placement_moves",
    "default_cache_dir",
    "doctor_rows",
    "enabled",
    "fenced_roots",
    "is_due",
    "judge_placement",
    "judge_probe",
    "observations_path",
    "placement_ids",
    "placement_reader",
    "read_history",
    "read_state",
    "render_check",
    "routed_lessons",
    "run",
    "state_path",
    "waiting_for_mount",
]

# ------------------------------------------------------------- vocabulary

#: Due once a day (design D5).
SWEEP_INTERVAL_SECS = 24 * 3600
#: A second :func:`run` this soon after the last attempt is not a new
#: sweep: it would let two observations minutes apart read as "stable on
#: two sweeps" (a restart of the host process, a cache that was lost).
MIN_SWEEP_GAP_SECS = 6 * 3600
#: Observations kept per probe and per placement premise (design D5).
HISTORY_KEEP = 3
#: Design D7.2: a change counts after it holds on this many sweeps in a row.
STABLE_SWEEPS = 2
#: Design D7.3: a written probe `unavailable` on this many sweeps in a row
#: is "broken" in doctor and selftest. Equal to :data:`HISTORY_KEEP`: the
#: history cannot show a longer run.
BROKEN_PROBE_SWEEPS = 3
#: S-113 (02 §3a.10.5 (3)): a written probe `unavailable`
#: only because its filesystem is not mounted (cause `mount-absent`) is
#: waiting, not broken, for this many days from the first sweep that found
#: the mount absent. After that it counts as broken again: a disk removed
#: for good whose fstab line was kept has become a question about the
#: lesson, not about the probe.
MOUNT_WAIT_DAYS = 30

CACHE_SUBDIR = "premises"
OBSERVATIONS_FILENAME = "observations.jsonl"
STATE_FILENAME = "sweep.json"

#: Row ``kind``: a written probe, a written ``ledger`` probe (counts on
#: first sight), a derived placement premise.
KIND_PROBE = "probe"
KIND_LEDGER = "ledger"
KIND_PLACEMENT = "placement"

REACH, WRITABLE, INTACT, BUDGET, CANON, DISPUTED = premises.PLACEMENT_PREMISE_IDS

_PLACEMENT_CLAIMS = {
    REACH: "a session loads the file this lesson was placed in",
    WRITABLE: "self-learn may still write to the place this lesson was routed to",
    INTACT: "the managed block holding this lesson is as self-learn left it",
    BUDGET: "the user's always-loaded CLAUDE.md has room for this lesson's line",
    CANON: "nothing the user wrote by hand in their own instruction files covers this lesson",
    DISPUTED: "no open lesson is recorded as contradicting this one",
}
#: The destinations whose lessons have ``@reach`` and ``@writable``
#: (02 §3a.10.3); ``@intact`` only for the two that have a managed region
#: the compile record tracks.
_PLACED_DESTINATIONS = ("claude-md", "skill-md", "new-skill", "hook")
_REGION_DESTINATIONS = ("claude-md", "skill-md")
#: What a managed target file's compile set is made of (the destinations
#: that write a managed region into one physical file).
_MANAGED_DESTINATIONS = ("claude-md", "skill-md", "new-skill")

_ID_RE = re.compile(r"\((lrn-[0-9a-f]{8})\)")
_SHOWN_LIMIT = 120

Key = tuple[str, str]
History = dict[Key, list[dict]]


def enabled(home: Path | str) -> bool:
    """Whether the premise check is on: ``premises.enabled``, a tier C
    switch whose DEFAULT is true (the user's 2026-10-30 change to design
    D12). Agents never set it (S-92 refuses a tier-C ``config set`` from an
    agent's shell). A registry that does not know the name reads as on, the
    code default."""
    try:
        setting = settings.by_name("premises.enabled")
    except KeyError:
        return True
    value, _source = settings.resolve_setting(Path(home), setting)
    return bool(value)


def default_cache_dir(home: Path | str) -> Path:
    """The per-home cache namespace ``serve`` and the steward use, WITHOUT
    creating it. ``serve`` imports this module, so the import is late."""
    from .serve import cache_dir_readonly

    return cache_dir_readonly(Path(home))


def fenced_roots(home: Path | str) -> tuple[str, ...]:
    """The same private paths as the steward's own premise tool, without creating the cache."""
    return names.private_cache_paths(home)


def observations_path(cache_dir: Path) -> Path:
    return Path(cache_dir) / CACHE_SUBDIR / OBSERVATIONS_FILENAME


def state_path(cache_dir: Path) -> Path:
    return Path(cache_dir) / CACHE_SUBDIR / STATE_FILENAME


# ---------------------------------------------------------------- the cache


def _write_cache_file(path: Path, text: str) -> None:
    """THE cache writer of this module (``NOT_REPO_TRUTH`` in the lock
    invariant: a file under the XDG cache, never a repo's truth). Atomic, so
    a reader never sees half a history."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(path, text, fsync=False, preserve_mode=False)


def read_history(cache_dir: Path) -> History:
    """The observation rows, per ``(lesson id, premise id)``, oldest first.
    A malformed or foreign line is skipped, never an error: the cache is
    disposable and the next sweep rewrites it."""
    out: History = {}
    try:
        text = observations_path(cache_dir).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return out
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        rid, pid = row.get("record"), row.get("premise")
        if not isinstance(rid, str) or not isinstance(pid, str):
            continue
        if not isinstance(row.get("sweep"), str) or row.get("state") not in (
            premises.OBS_OK, premises.OBS_UNAVAILABLE
        ):
            continue
        out.setdefault((rid, pid), []).append(row)
    return out


def _store_history(cache_dir: Path, history: History) -> None:
    rows = [row for key in sorted(history) for row in history[key]]
    rows.sort(key=lambda row: (str(row.get("sweep")), str(row.get("record")), str(row.get("premise"))))
    text = "".join(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n" for row in rows)
    _write_cache_file(observations_path(cache_dir), text)


def read_state(cache_dir: Path) -> dict:
    """The last sweep's marker, or ``{}``."""
    try:
        data = json.loads(state_path(cache_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _store_state(cache_dir: Path, state: Mapping[str, Any]) -> None:
    _write_cache_file(state_path(cache_dir), json.dumps(dict(state), sort_keys=True) + "\n")


def _epoch(value: object) -> float | None:
    when = chrono.to_dt(value)
    return when.timestamp() if when is not None else None


def _last_attempt(state: Mapping[str, Any], now: float) -> float | None:
    """When the last attempt began, or ``None`` when there is no usable
    marker. A future-dated stamp (a clock that was set wrong once) is not
    usable: it would otherwise hold the sweep off until that date, which
    may be a year away (S-68 found the same failure in the other jobs). It
    is read as "no marker", so the sweep is due now and writes a good marker
    when it starts. (``serve._attempt_epoch`` reads a future stamp as "now";
    that suits the schedule-based jobs, where "now" is already past today's
    slot, but an interval check against "now" would never come due.)"""
    last = _epoch(state.get("last_attempt_at"))
    return None if last is None or last > now else last


# ------------------------------------------------------------ the lessons


def routed_lessons(home: Path | str) -> tuple[list[tuple[Bucket, Record]], int]:
    """Every live routed lesson (``domain.is_canon_live``: routed and not
    superseded), with its bucket, in a stable order, plus how many record
    files would not parse. The same walk :func:`reachability.reachability_rows`
    makes, so a lesson the sweep sees is a lesson that predicate sees."""
    home = Path(home)
    out: list[tuple[Bucket, Record]] = []
    unparseable = 0
    for bucket in discover_buckets(home):
        resolved = bucket.path / "resolved"
        if not resolved.is_dir():
            continue
        for path in sorted(resolved.glob("lrn-*.md")):
            try:
                record = Record.from_path(path)
            except (RecordError, UnicodeDecodeError, OSError):
                unparseable += 1
                continue
            if domain.is_canon_live(record):
                out.append((bucket, record))
    return out, unparseable


def _has_resolved(home: Path) -> bool:
    """Cheap: is there any resolved lesson file at all (the due check runs
    every tick, so it must not parse records)."""
    try:
        for bucket in discover_buckets(home):
            resolved = bucket.path / "resolved"
            if resolved.is_dir() and next(resolved.glob("lrn-*.md"), None) is not None:
                return True
    except OSError:
        return False
    return False


# ----------------------------------------------------------------- the rows


def _premise_sig(premise: Mapping) -> str:
    """A short hash of what a probe observes and how it is judged. Rows made
    under another signature are ignored once the steward rewrites a probe, a
    ``holds_if`` or a ``match``: they describe a different question."""
    blob = json.dumps(
        {
            "probe": premise.get("probe"),
            "holds_if": premise.get("holds_if"),
            "match": premise.get("match"),
        },
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def _row(
    sweep: str,
    record_id: str,
    premise_id: str,
    kind: str,
    obs: premises.Observation,
    *,
    sig: str = "",
    failing: bool | None = None,
    detail: str = "",
    group: str | None = None,
) -> dict:
    """One line of ``observations.jsonl``. The keys ``record``, ``premise``
    and ``observed_at`` plus the :class:`premises.Observation` fields
    (``state``, ``value_sha``, ``shown``, ``claim``, ``reason``) sit at the
    top level on purpose: :func:`confirmed_moves`, which the steward reads
    through ``steward_inputs.moved_premises``, judges this very file by
    those names. Rename one and a confirmed probe move silently stops
    reaching the steward; ``test_the_steward_reader_reads_what_the_sweep_wrote``
    keeps the two together."""
    return {
        "sweep": sweep,
        "record": record_id,
        "premise": premise_id,
        "kind": kind,
        "psha": sig,
        "state": obs.state,
        "value_sha": obs.value_sha,
        "shown": obs.shown,
        "claim": obs.claim,
        "reason": obs.reason,
        "observed_at": obs.observed_at,
        # S-113: why it was unavailable, when that matters to
        # the broken-probe count (`mount-absent` is waiting, not broken), the
        # mount point it names, and since when that mount has been absent
        # (set by `run` from the previous row, so it outlives the history).
        "cause": obs.cause,
        "mount": obs.mount,
        "absent_since": None,
        "failing": failing,
        "detail": detail,
        "group": group,
    }


def _obs(row: Mapping) -> premises.Observation:
    return premises.Observation(
        state=str(row.get("state")),
        value_sha=row.get("value_sha"),
        shown=str(row.get("shown") or ""),
        claim=str(row.get("claim") or premises.CLAIM_UNJUDGED),
        reason=str(row.get("reason") or ""),
        observed_at=str(row.get("observed_at") or row.get("sweep")),
        cause=str(row.get("cause") or ""),
        mount=str(row.get("mount") or ""),
    )


def _absent_since(prev: Mapping | None, row: Mapping) -> str:
    """When the mount *row* finds absent was first found absent: carried
    from the previous row of the same premise while that row was absent on
    the same mount under the same question, else this row's own time."""
    if (
        prev is not None
        and prev.get("cause") == premises.CAUSE_MOUNT_ABSENT
        and prev.get("mount") == row.get("mount")
        and prev.get("psha") == row.get("psha")
    ):
        carried = prev.get("absent_since") or prev.get("observed_at") or prev.get("sweep")
        if isinstance(carried, str) and carried:
            return carried
    return str(row.get("observed_at") or row.get("sweep"))


def _waiting(row: Mapping, ref_epoch: float | None) -> bool:
    """Is *row* a `mount-absent` row still inside :data:`MOUNT_WAIT_DAYS`,
    judged at *ref_epoch* (the newest row's time)? An age that cannot be
    told is not waiting: it counts, so it is never hidden for good."""
    if row.get("cause") != premises.CAUSE_MOUNT_ABSENT:
        return False
    since = _epoch(row.get("absent_since") or row.get("observed_at") or row.get("sweep"))
    if since is None or ref_epoch is None:
        return False
    return ref_epoch - since < MOUNT_WAIT_DAYS * 86400


def _question_tail(premise: Mapping, rows: Iterable[Mapping]) -> list[dict]:
    sig = _premise_sig(premise)
    return [dict(r) for r in rows if r.get("psha") == sig][-BROKEN_PROBE_SWEEPS:]


def broken_tail(premise: Mapping, rows: Iterable[Mapping]) -> list[dict] | None:
    """THE broken-probe test (02 §3a.10.5 (3)), shared by ``doctor``, the
    steward's briefs (``steward_inputs.broken_probes``) and the overseer's
    facts: the last :data:`BROKEN_PROBE_SWEEPS` rows of *premise* under
    its current question, when every one of them is `unavailable` and none
    is merely waiting for a filesystem (a `mount-absent` row younger than
    :data:`MOUNT_WAIT_DAYS`, measured to the newest row); else ``None``."""
    tail = _question_tail(premise, rows)
    if len(tail) < BROKEN_PROBE_SWEEPS:
        return None
    if premises.platform_label(premise.get("probe")) is not None and any(
        r.get("cause") == premises.CAUSE_PLATFORM for r in tail
    ):
        # A kind this operating system cannot run, or a path that names a
        # file on another one, is not a broken probe (S-178; extension 1).
        # Only such a probe: a ``platform`` row cached for one of this
        # system's own probes (a copied cache, a corrupted line) is judged
        # like any other row.
        return None
    ref = _epoch(tail[-1].get("observed_at") or tail[-1].get("sweep"))
    if all(r.get("state") == premises.OBS_UNAVAILABLE and not _waiting(r, ref) for r in tail):
        return tail
    return None


def waiting_for_mount(premise: Mapping, rows: Iterable[Mapping]) -> dict | None:
    """The newest row of *premise* under its current question when it is a
    `mount-absent` row still waiting (see :func:`broken_tail`), else
    ``None``: what doctor's `waiting-for-filesystem` row counts."""
    tail = _question_tail(premise, rows)
    if not tail:
        return None
    last = tail[-1]
    ref = _epoch(last.get("observed_at") or last.get("sweep"))
    return last if _waiting(last, ref) else None


def _failed_probe_rows(record: Record, sweep: str, why: str) -> list[dict]:
    """``unavailable`` rows for a lesson whose probes raised, so a failed
    night is written down as "could not look" and not as silence."""
    rows: list[dict] = []
    for premise in record.premises or []:
        probe = premise.get("probe")
        if probe is None:
            continue
        kind = KIND_LEDGER if isinstance(probe, Mapping) and probe.get("kind") == "ledger" else KIND_PROBE
        obs = premises.unavailable_observation(f"the probe raised ({why})", observed_at=sweep)
        rows.append(_row(sweep, record.id, str(premise.get("id")), kind, obs, sig=_premise_sig(premise)))
    return rows


def _written_rows(record: Record, env: premises.ProbeEnv, sweep: str) -> list[dict]:
    """One row per written premise that has a probe. Behavioural premises
    (``probe: null``) are never observed (design D8)."""
    rows: list[dict] = []
    for premise in record.premises or []:
        probe = premise.get("probe")
        if probe is None:
            continue
        obs = premises.observe(premise, env)
        if obs is None:  # defensive: observe() is None only without a probe
            continue
        kind = KIND_LEDGER if probe.get("kind") == "ledger" else KIND_PROBE
        row = _row(sweep, record.id, str(premise.get("id")), kind, obs, sig=_premise_sig(premise))
        baseline = premise.get("baseline") or {}
        row["baseline_sha"] = baseline.get("value_sha")
        row["baseline_at"] = baseline.get("observed_at")
        rows.append(row)
    return rows


# -------------------------------------------------- placement premises (U8)


@dataclass(frozen=True)
class _Fact:
    """One placement premise of one lesson, as derived now. ``state`` is
    ``holds``, ``failing`` or ``unavailable``; ``value`` is what the version
    of the failing state is made from (hashed, never stored as text)."""

    record_id: str
    premise_id: str
    state: str
    value: str = ""
    shown: str = ""
    detail: str = ""
    group: str | None = None
    #: S-241/B2: what a content premise (`@canon`, `@budget`) is about,
    #: as short hashes and counts (`placement_keeps`): written to the row,
    #: carried to the steward's input, and compared with a later keep.
    marks: Mapping[str, str] | None = None


def _clip(text: str, limit: int = _SHOWN_LIMIT) -> str:
    one = " ".join(str(text).split())
    return one if len(one) <= limit else one[: limit - 1] + "…"


def _fact_row(fact: _Fact, sweep: str) -> dict:
    if fact.state == "unavailable":
        obs = premises.unavailable_observation(_clip(fact.detail or "unavailable"), observed_at=sweep)
        return _row(
            sweep, fact.record_id, fact.premise_id, KIND_PLACEMENT, obs,
            failing=None, detail=_clip(fact.detail, 200), group=fact.group,
        )
    obs = premises.observation_from_value(fact.value, observed_at=sweep)
    obs = dataclasses.replace(obs, shown=_clip(fact.shown) if fact.shown else obs.shown)
    row = _row(
        sweep, fact.record_id, fact.premise_id, KIND_PLACEMENT, obs,
        failing=fact.state == "failing", detail=_clip(fact.detail, 200), group=fact.group,
    )
    if fact.marks:
        row["marks"] = {str(k): str(v) for k, v in fact.marks.items()}
    return row


def _reach_fact(verdict: reachability.Verdict, hook_gate: bool) -> _Fact:
    rid = verdict.record_id
    if verdict.state == "reachable":
        return _Fact(rid, REACH, "holds", f"reachable:{verdict.reason}", "reachable")
    if verdict.state == "unreachable":
        if (
            verdict.destination == "hook"
            and verdict.reason in ("not-registered", "no-registrations")
            and not hook_gate
        ):
            # 02 §3a.10.3: waiting for the person's switch is not a broken
            # placement.
            return _Fact(rid, REACH, "holds", "hook-awaiting-switch", "hook awaits overseer.hook_activation")
        return _Fact(
            rid, REACH, "failing", f"unreachable:{verdict.reason}",
            f"unreachable: {verdict.reason}", verdict.detail,
        )
    return _Fact(rid, REACH, "unavailable", detail=f"unmeasurable: {verdict.reason}")


#: Destinations whose write goes through the skills-root registration whatever
#: the lesson's scope (``verbs._resolve_target_unguarded`` computes a
#: ``new-skill`` target's mode with ``registration="skills-root"``; hooks live
#: in the skills root too).
_SKILLS_ROOT_DESTINATIONS = ("hook", "new-skill")


def _host_for(
    home: Path, bucket: Bucket, record: Record, verdict: reachability.Verdict, claude_dir: Path
):
    """``(host path, mode)`` for the host a write of this lesson goes
    through, or ``None``. User scope is a plain host by design (§4.8, the
    same literal ``verbs._resolve_target`` uses); a skill-bucket lesson and a
    hook go through the skills root, a project lesson through its project
    host. Raises :class:`HostsError` for a registry that cannot be read."""
    from .selfcheck import _managed_host_for

    user_md = claude_dir / "CLAUDE.md"  # the sandbox's, never the operator's (N-8)
    if record.scope == "user" and verdict.destination not in _SKILLS_ROOT_DESTINATIONS:
        host = _managed_host_for(home, bucket, record, user_claude_md=user_md)
        return (host, "plain") if host is not None else None
    if verdict.destination == "skill-md" and (bucket.path / "meta.yaml").exists():
        from . import project_skills

        skill = project_skills.resolve(home, bucket.name)
        if skill:
            return skill.host, skill.mode
    if verdict.destination in _SKILLS_ROOT_DESTINATIONS or bucket.scope == "skill":
        root = load_hosts(home).skills_root
        host = Path(root) if root is not None else None
        registration = "skills-root"
    else:
        host = _managed_host_for(home, bucket, record, user_claude_md=user_md)
        registration = "project"
    if host is None:
        return None
    return host, host_mode(home, host, registration=registration)


def _writable_fact(
    home: Path, bucket: Bucket, record: Record, verdict: reachability.Verdict, claude_dir: Path
) -> _Fact:
    rid = record.id
    if not verdict.target:
        return _Fact(rid, WRITABLE, "unavailable", detail="the lesson's target cannot be resolved")
    try:
        placed = _host_for(home, bucket, record, verdict, claude_dir)
    except HostsError as exc:
        return _Fact(rid, WRITABLE, "unavailable", detail=f"hosts.yaml cannot be read ({type(exc).__name__})")
    if placed is None:
        return _Fact(rid, WRITABLE, "unavailable", detail="the lesson's host is not registered")
    host, mode = placed
    if verdict.destination == "new-skill":
        # Judged as the writer judges it (skill_writer: self-learn writes the
        # skills it owns only into a git-mode skills root). In a plain root the
        # route verb's G1 check would refuse the tracked SKILL.md too, so the
        # answer is the same; the writer's own sentence is the clearer reason,
        # so ``_plain_write_check`` is not asked here.
        if mode == "git":
            return _Fact(rid, WRITABLE, "holds", "git-host", "git-mode skills root")
        reason = (
            f"the skills root {host} is registered plain; self-learn writes the "
            "skills it owns only into a git-mode skills root"
        )
        return _Fact(rid, WRITABLE, "failing", f"refused:{reason}", reason, reason)
    if mode != "plain":
        # S-80's refusal is a plain-host rule; a git host commits its writes.
        return _Fact(rid, WRITABLE, "holds", "git-host", "git-mode host")
    try:
        _repo, _line, problem = verbs._plain_write_check(Path(verdict.target))
    except Exception as exc:  # noqa: BLE001 -- a placement check never takes a sweep down
        return _Fact(rid, WRITABLE, "unavailable", detail=f"the write check failed ({type(exc).__name__})")
    if problem is not None:
        return _Fact(rid, WRITABLE, "failing", f"refused:{problem}", problem, problem)
    return _Fact(rid, WRITABLE, "holds", "writable", "writable")


@dataclass(frozen=True)
class _Region:
    """What one lesson's managed region looked like when observed."""

    record: Record
    target: Path
    verdict: str  # clean | stale | edited | missing | unknown | fresh | ""
    observed: bytes | None
    entry: dict | None
    problem: str = ""


def _region_for(
    home: Path, bucket: Bucket, record: Record, verdict: reachability.Verdict, claude_dir: Path
) -> _Region | None:
    """The compile record's verdict for this lesson's managed region, the
    way ``selfcheck._check_drift`` reads it. ``None``: no region applies
    (the target is unresolved)."""
    from .selfcheck import _managed_host_for

    if not verdict.target:
        return None
    target = Path(verdict.target)
    host = _managed_host_for(home, bucket, record, user_claude_md=claude_dir / "CLAUDE.md")
    if host is None:
        return _Region(record, target, "", None, None, "the lesson's host cannot be resolved")
    scope_kind = "user" if bucket.scope == "user" else ("skill" if bucket.scope == "skill" else "project")
    try:
        slug = host_slug(home, host, scope_kind=scope_kind)
        entry = compiled.entry_for(
            compiled.load_record(home, slug),
            compiled.region_key(host, target, "managed"),
            region="managed",
        )
        observed: bytes | None = None
        if target.is_file():
            observed = compiled.region_bytes(target.read_text(encoding="utf-8"), "managed")
    except (compiled.CompiledRecordError, OSError, UnicodeDecodeError, ValueError) as exc:
        return _Region(record, target, "", None, None, f"cannot read the region ({type(exc).__name__})")
    state = compiled.verdict_for(entry, compiled.sha256_hex(observed) if observed is not None else None)
    return _Region(record, target, state, observed, entry)


def _entry_lines(region: bytes) -> dict[str, list[str]]:
    """Lines of a managed region by the lesson id each carries (the last
    ``(lrn-…)`` on a line is its own: an entry line ends with it)."""
    out: dict[str, list[str]] = {}
    for line in region.decode("utf-8", errors="replace").splitlines():
        ids = _ID_RE.findall(line)
        if ids:
            out.setdefault(ids[-1], []).append(line)
    return out


def _first_in_file_order(region: bytes | None, members: Iterable[Record]) -> str:
    ids = sorted(m.id for m in members)
    if region is not None:
        for line in region.decode("utf-8", errors="replace").splitlines():
            found = _ID_RE.findall(line)
            if found and found[-1] in ids:
                return found[-1]
    return ids[0]


def _edit_carriers(members: list[Record], observed: bytes, entry: dict | None) -> tuple[set[str], str]:
    """Which lessons of an edited region carry the edit (02 §3a.10.3): those
    whose entry line differs from what the compiler renders from the ledger
    now, or is gone. Only trusted when the rendering reproduces the very
    region the compile record last wrote (same sha256): otherwise the ledger
    has moved since and a line comparison would blame lessons for a change
    that is not a hand edit. Then, and when no entry line differs (a line added
    between entries, a heading touched), the edit goes on the region's first
    lesson in file order."""
    fallback = _first_in_file_order(observed, members)
    try:
        rendered = compilers.compile_managed_text("", members).text
        expected = compiled.region_bytes(rendered, "managed")
    except (compilers.CompileError, compiled.CompiledRecordError):
        expected = None
    if expected is None or entry is None or compiled.sha256_hex(expected) != entry.get("sha256"):
        return {fallback}, "the edit could not be matched to entries (region-level)"
    exp, obs = _entry_lines(expected), _entry_lines(observed)
    differing = {m.id for m in members if exp.get(m.id) != obs.get(m.id)}
    if differing:
        return differing, "this lesson's entry line differs from the ledger's or is gone"
    return {fallback}, "the edit touches no lesson's entry line"


def _intact_facts(
    regions: list[_Region], members_by_target: Mapping[Path, list[Record]]
) -> list[_Fact]:
    """``@intact`` for every lesson with a managed region, judged once per
    region and attributed to lessons (see :func:`_edit_carriers`)."""
    facts: list[_Fact] = []
    by_target: dict[Path, list[_Region]] = {}
    for region in regions:
        by_target.setdefault(region.target, []).append(region)
    for target, group in by_target.items():
        group_key = str(target)
        carriers: set[str] = set()
        note = ""
        failing = next((r for r in group if r.verdict == "edited"), None)
        if failing is not None and failing.observed is not None:
            carriers, note = _edit_carriers(
                members_by_target.get(target) or [r.record for r in group],
                failing.observed,
                failing.entry,
            )
        for region in group:
            rid = region.record.id
            if region.problem or region.verdict in ("", "unknown", "fresh"):
                reason = region.problem or f"no compile record entry for this region ({region.verdict or 'unknown'})"
                facts.append(_Fact(rid, INTACT, "unavailable", detail=reason, group=group_key))
            elif region.verdict in ("clean", "stale"):
                facts.append(_Fact(rid, INTACT, "holds", region.verdict, region.verdict, group=group_key))
            elif region.verdict == "missing":
                facts.append(
                    _Fact(rid, INTACT, "failing",
                          premises.intact_failing_value("missing", None) or "region-missing",
                          "the managed block is gone",
                          "the managed block is gone from the target", group_key)
                )
            elif rid in carriers:  # edited
                sha = compiled.sha256_hex(region.observed or b"")
                # S-104: the one spelling the fold and restore
                # verbs compare against (`premises.intact_failing_value`).
                value = premises.intact_failing_value("edited", sha) or f"edited:{sha}"
                facts.append(_Fact(rid, INTACT, "failing", value, "hand-edited", note, group_key))
            else:
                facts.append(_Fact(rid, INTACT, "holds", "entry-unedited", "entry unedited", group=group_key))
    return facts


def _unavailable_placement_rows(
    placed: list[tuple[Bucket, Record]], reason: str, sweep: str
) -> list[dict]:
    """An ``unavailable`` row for every placement premise a placed lesson
    has, for a sweep whose instrument failed outright. The row is written
    (not left out) so the lesson's last real reading does not stay "latest":
    a failing ``@intact`` from last week must not keep counting while
    nothing could be measured. ``unavailable`` never counts either way."""
    out: list[dict] = []
    for _bucket, rec in placed:
        ids = placement_ids((rec.routing or {}).get("destination"))
        out.extend(_fact_row(_Fact(rec.id, pid, "unavailable", detail=reason), sweep) for pid in ids)
    return out


def _placement_rows(
    home: Path, placed: list[tuple[Bucket, Record]], claude_dir: Path, sweep: str
) -> list[dict]:
    """The derived rows of every placement premise (``@reach``,
    ``@writable``, ``@intact``) of every placed lesson."""
    try:
        reach_rows = reachability.reachability_rows(home, claude_dir)
        verdicts = {v.record_id: v for v in reach_rows}
        # S-203: a guard inactive on this machine because of the
        # operating system is `unavailable` here, never failing.
        inactive = {v.record_id: v for v in getattr(reach_rows, "inactive", ())}
    except Exception as exc:  # noqa: BLE001 -- the instrument failing is "unavailable", not a crash
        return _unavailable_placement_rows(
            placed, f"reachability could not be measured ({type(exc).__name__})", sweep
        )
    hook_gate = config.hook_activation_enabled(home)
    facts: list[_Fact] = []
    regions: list[_Region] = []
    members_by_target: dict[Path, list[Record]] = {}
    for bucket, record in placed:
        verdict = verdicts.get(record.id)
        if verdict is None and record.id in inactive:
            facts.append(_Fact(record.id, REACH, "unavailable",
                               detail=f"inactive on this machine — {inactive[record.id].detail}"))
            continue
        if verdict is None:  # not in the reachability domain (e.g. `reference`)
            continue
        facts.append(_reach_fact(verdict, hook_gate))
        facts.append(_writable_fact(home, bucket, record, verdict, claude_dir))
        if verdict.destination in _MANAGED_DESTINATIONS and verdict.target:
            members_by_target.setdefault(Path(verdict.target), []).append(record)
        if verdict.destination in _REGION_DESTINATIONS:
            region = _region_for(home, bucket, record, verdict, claude_dir)
            if region is None:
                facts.append(
                    _Fact(record.id, INTACT, "unavailable", detail="the lesson's target cannot be resolved")
                )
            else:
                regions.append(region)
    facts.extend(_intact_facts(regions, members_by_target))
    facts.extend(_budget_facts(home, placed, regions, claude_dir, sweep))
    facts.extend(_disputed_facts(home, placed))
    return [_fact_row(fact, sweep) for fact in _apply_keeps(home, facts)]


def _apply_keeps(home: Path, facts: list[_Fact], *, found: Mapping | None = None) -> list[_Fact]:
    """S-241/B2: a failing ``@canon`` or ``@budget`` fact the steward
    already decided to keep, with nothing it was kept on changed since, is
    reported as holding ("kept by <case>"), so it is neither a failing
    placement in the overseer's packet nor a mover in a later input of the
    lesson. A fact whose keep no longer stands fails with ``:after:<case>``
    on its value, so it is a new input version and its detail says what
    changed (`placement_keeps`). *found*: the keeps, when the caller has
    them (tests); else read from the committed run records. A read that
    fails keeps every fact as it was (the old behaviour: asked, not lost)."""
    from . import placement_keeps

    if not any(
        f.state == "failing" and f.premise_id in placement_keeps.KEPT_PREMISES and f.marks
        for f in facts
    ):
        return facts
    if found is None:
        try:
            found = placement_keeps.keeps(home)
        except Exception:  # noqa: BLE001 -- unreadable run records: the facts stand as derived
            return facts
    out: list[_Fact] = []
    for fact in facts:
        if fact.state != "failing" or fact.premise_id not in placement_keeps.KEPT_PREMISES or not fact.marks:
            out.append(fact)
            continue
        mine = list(found.get((fact.record_id, fact.premise_id)) or [])
        keep = placement_keeps.standing(mine, fact.premise_id, fact.marks)
        if keep is not None:
            out.append(_Fact(
                fact.record_id, fact.premise_id, "holds", f"kept:{keep.case}",
                f"kept by {keep.case} on {keep.at[:10]}",
                f"{fact.detail}; kept by {keep.case} on {keep.at[:10]}, asked again only when "
                + ("the hand-written text or the lesson's text changes"
                   if fact.premise_id == CANON else
                   "its line, its placement or the budget changes, or the lesson lines grow "
                   f"past {keep.marks.get('total', '?')} words"),
                group=fact.group, marks=fact.marks,
            ))
        elif mine:
            last = mine[-1]
            out.append(dataclasses.replace(
                fact, value=f"{fact.value}:after:{last.case}",
                detail=f"{fact.detail}; asked again: {placement_keeps.why_not(last, fact.marks)}",
            ))
        else:
            out.append(fact)
    return out


def _disputed_facts(home: Path, placed: list[tuple[Bucket, Record]]) -> list[_Fact]:
    """``@disputed`` (S-150): a failing fact for each placed lesson
    that an OPEN lesson (pending or deferred) names in `links.contradicts`.
    The steward may not touch a placed lesson it was not given, so before
    this a new lesson contradicting a placed rule was parked for the weekly
    overseer while the old rule kept loading (six days, live 2026-11-02 to
    11-07, ended by a hand replace). The value is the set of open lessons
    disputing it: decided once, the lesson is not offered again until
    another one disputes it. No fact for a lesson nothing disputes."""
    placed_ids = {record.id for _bucket, record in placed}
    disputed: dict[str, set[str]] = {}
    for bucket in discover_buckets(home):
        for path in bucket.pending_files():
            try:
                record = Record.from_path(path)
            except (RecordError, UnicodeDecodeError, OSError):
                continue
            if record.status not in ("pending", "deferred"):
                continue
            for target in record.contradicts:
                if target in placed_ids and target != record.id:
                    disputed.setdefault(str(target), set()).add(record.id)
    return [
        _Fact(
            rid, DISPUTED, "failing", "disputed-by:" + ",".join(sorted(by)),
            "contradicted by " + ", ".join(sorted(by)),
            f"the open lesson(s) {', '.join(sorted(by))} are recorded as contradicting this one",
        )
        for rid, by in sorted(disputed.items())
    ]


#: S-148: a lesson whose stored text is this close (cosine, the index's
#: own embedding) to text the user wrote by hand is offered as covered by it.
#: Measured 2026-11-12 on the one live case (a hand-written section against
#: 412 lessons): the lesson it duplicated scored 0.85, the nearest unrelated
#: placed lesson 0.75 -- which is also `index.related`'s bar for "related".
CANON_COSINE_BAR = 0.80


def _canon_semantic(home: Path, cache_dir: Path, change: "Any", wanted: set[str]) -> dict[str, float]:
    """Cache the change vector, then score the current placements on every sweep."""
    import math
    from contextlib import closing

    from . import canon_watch, usage
    from .index import textquery
    from .index.store import LessonIndex
    from .index.vectors import cosine
    from .scan import redact

    try:
        index = LessonIndex.open_existing(home)
        if index is None:
            return {}
        with closing(index):
            model = index.model_id()
            vectors = {rid: v for rid, v in index.record_vectors().items() if rid in wanted}
        if not model or not vectors:
            return {}
        text = redact(change.text)[0]
        digest = hashlib.sha256((model + "\0" + text).encode()).hexdigest()
        kept = canon_watch.watch_dir(cache_dir) / f"semantic-{digest}.json"
        try:
            vector = json.loads(kept.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            vector = None
        if not (isinstance(vector, list) and len(vector) == len(next(iter(vectors.values())))
                and all(isinstance(x, (int, float)) and math.isfinite(x) for x in vector)):
            provider, _ = textquery.load_provider()
            if provider is None or provider.model_id != model:
                return {}
            with usage.step("index.embed-text", home=home):
                vector = textquery.embed_documents(provider, [text], interactive=True)[0]
            try:
                kept.parent.mkdir(parents=True, exist_ok=True)
                fsops.atomic_write(kept, json.dumps(vector) + "\n", fsync=False, preserve_mode=False)
            except OSError:
                pass
        return {rid: round(score, 3) for rid, v in vectors.items()
                if (score := cosine(vector, v)) >= CANON_COSINE_BAR}
    except Exception:  # noqa: BLE001 -- a missing index or failed call leaves the word match
        return {}


def _canon_facts(
    home: Path, placed: list[tuple[Bucket, Record]], claude_dir: Path, cache_dir: Path,
    now: datetime,
) -> list[_Fact]:
    """``@canon`` (S-148): a failing fact for each placed lesson that
    text the user added by hand to their own always-loaded files resembles
    (`canon_watch`: a word match, and the lesson index's embeddings when it
    has them); no fact for any other lesson, so a lesson that stops
    resembling anything simply has no row. The value is the change's short
    hash, so one change is one input version for a lesson: decided once, it
    is not offered again. Its marks (the change and a hash of the lesson's
    text) let a steward's keep of the pair turn it into a holding fact until
    either side changes (S-241, :func:`_apply_keeps`)."""
    from . import canon_watch

    changes = canon_watch.observe(cache_dir, claude_dir, now=now)
    if not changes:
        return []
    lessons = {record.id: str(record.body or "") for _bucket, record in placed}
    best = canon_watch.resembling(changes, lessons)
    for change in changes:
        near = sorted(
            _canon_semantic(home, cache_dir, change, set(lessons)).items(),
            key=lambda pair: (-pair[1], pair[0]),
        )[: canon_watch.MAX_LESSONS_PER_CHANGE]
        for rid, score in near:
            if rid not in best or score > best[rid][1]:
                best[rid] = (change, score)
    from . import placement_keeps

    facts: list[_Fact] = []
    for rid in sorted(best):
        change, score = best[rid]
        name = Path(change.path).name
        facts.append(_Fact(
            rid, CANON, "failing", f"canon:{change.sha}",
            f"{name} change:{change.sha} first seen {change.at[:10]}",
            f"text the user wrote by hand in {name} (first seen {change.at[:10]}) resembles "
            f"this lesson (match {score})",
            marks=placement_keeps.canon_marks(change.sha, lessons.get(rid, "")),
        ))
    return facts


def _budget_facts(
    home: Path, placed: list[tuple[Bucket, Record]], regions: list[_Region],
    claude_dir: Path, sweep: str,
) -> list[_Fact]:
    """``@budget`` (S-147) for every lesson placed in the user's
    always-loaded CLAUDE.md: `holds` while its line is among those the word
    budget has room for, `failing` when it is ranked past the budget
    (`always_budget.standings`). No fact at all with the budget off, and for
    every other placement. A file that cannot be read is `unavailable`."""
    from . import always_budget
    from .always_loaded import is_always_loaded

    budget = always_budget.budget_words(home)
    if budget <= 0:
        return []
    mine: dict[str, Record] = {}
    for bucket, record in placed:
        routing = record.routing or {}
        if bucket.scope == "user" and is_always_loaded(
            routing.get("destination"), routing.get("variant")
        ) and routing.get("variant") is None:
            mine[record.id] = record
    if not mine:
        return []
    target = claude_dir / "CLAUDE.md"
    observed = next(
        (r.observed for r in regions if r.target == target and r.observed is not None), None
    )
    if observed is None:
        return [
            _Fact(rid, BUDGET, "unavailable", detail="the user's CLAUDE.md block cannot be read")
            for rid in sorted(mine)
        ]
    from . import placement_keeps

    now = chrono.to_dt(sweep) or datetime.now(timezone.utc)
    region_text = observed.decode("utf-8", errors="replace")
    lines = always_budget.user_lines(home, region_text, mine, now=now)
    texts = always_budget.entry_lines(region_text)
    standing = always_budget.standings(lines, budget, now.date())
    facts: list[_Fact] = []
    for rid in sorted(mine):
        row = standing.get(rid)
        if row is None:
            facts.append(_Fact(rid, BUDGET, "unavailable", detail="its line is not in the block"))
        elif row.over:
            facts.append(_Fact(
                rid, BUDGET, "failing", always_budget.failing_value(budget),
                row.shown(), row.detail(),
                marks=placement_keeps.budget_marks(
                    budget=budget, total=row.total_words, words=row.words,
                    line=texts.get(rid, ""), placed=(mine[rid].routing or {}).get("routed_at"),
                ),
            ))
        else:
            facts.append(_Fact(
                rid, BUDGET, "holds", "within", "in its first days" if row.grace else row.shown()
            ))
    return facts


# ------------------------------------------------------ judging a history


@dataclass(frozen=True)
class Judgement:
    """What the history says about one premise now. ``verdict`` is
    :data:`premises.VERDICT_*` vocabulary (``holds``, ``moved``,
    ``unavailable``, ``no-baseline``) or ``no-history``; ``confirmed`` is
    true when a ``moved`` has held long enough to count; ``since`` is the
    first observation of the value it moved to."""

    verdict: str
    confirmed: bool = False
    row: dict | None = None
    since: str | None = None
    since_lower_bound: bool = False


def _later_than(row_at: object, baseline_at: object) -> bool:
    a, b = chrono.to_dt(row_at), chrono.to_dt(baseline_at)
    return a is not None and b is not None and a > b


def _later_day(row_at: object, baseline_at: object) -> bool:
    """True when *row_at* falls on a later calendar day than *baseline_at*."""
    a, b = chrono.to_dt(row_at), chrono.to_dt(baseline_at)
    return a is not None and b is not None and a.date() > b.date()


def judge_probe(premise: Mapping, rows: list[dict]) -> Judgement:
    """Judge one written premise from its observation rows (oldest first).
    Rows made under another probe or judgment are ignored. See the module
    docstring for what counts as a confirmed move."""
    sig = _premise_sig(premise)
    raw_baseline = premise.get("baseline")
    baseline: Mapping = raw_baseline if isinstance(raw_baseline, Mapping) else {}
    # An observation made before the baseline was recorded describes the
    # world the steward had already looked at (it re-recorded the baseline
    # from a flapping apply-time probe, say): it never counts toward "two
    # sweeps in a row". The steward's own reader drops them the same way.
    since_baseline = chrono.to_dt(baseline.get("observed_at"))
    mine = [
        r for r in rows
        if r.get("psha") == sig
        and (since_baseline is None or _later_than(r.get("observed_at"), baseline.get("observed_at")))
    ]
    if not mine:
        return Judgement("no-history")
    latest = mine[-1]
    verdict = premises.verdict(premise, _obs(latest))
    if verdict != premises.VERDICT_MOVED:
        return Judgement(verdict, False, latest)
    if latest.get("kind") == KIND_LEDGER:
        need = 1
    elif baseline.get("state") == "contradicts-claim" and _later_day(
        latest.get("observed_at"), baseline.get("observed_at")
    ):
        # The observation that wrote it was the first sighting, and it counts
        # from the NIGHT AFTER (02 §3a.10.4 (1)): a sweep on the same calendar
        # day does not, which is how the steward's reader counts it too.
        need = 1
    else:
        need = STABLE_SWEEPS
    run_rows: list[dict] = []
    for row in reversed(mine):
        if (
            premises.verdict(premise, _obs(row)) == premises.VERDICT_MOVED
            and row.get("value_sha") == latest.get("value_sha")
        ):
            run_rows.append(row)
        else:
            break
    run_rows.reverse()
    confirmed = len(run_rows) >= need
    since = str(run_rows[0].get("observed_at") or run_rows[0].get("sweep")) if run_rows else None
    return Judgement(premises.VERDICT_MOVED, confirmed, latest, since)


def judge_placement(rows: list[dict]) -> Judgement:
    """Judge one placement premise: by its current state, never a baseline.
    ``moved`` means failing; it counts after :data:`STABLE_SWEEPS` sweeps in a
    row with the same failing value."""
    if not rows:
        return Judgement("no-history")
    latest = rows[-1]
    if latest.get("state") != premises.OBS_OK or not latest.get("value_sha"):
        return Judgement(premises.VERDICT_UNAVAILABLE, False, latest)
    if not latest.get("failing"):
        return Judgement(premises.VERDICT_HOLDS, False, latest)
    # Confirmation requires consecutive measurements. The first sighting
    # can predate that streak, including a night we could not measure.
    count = _failing_run(rows)
    first = rows[-count]
    since = latest.get("failing_since") or first.get("observed_at") or first.get("sweep")
    lower_bound = not latest.get("failing_since") or bool(latest.get("failing_since_lower_bound"))
    return Judgement(premises.VERDICT_MOVED, count >= STABLE_SWEEPS, latest, str(since), lower_bound)


@dataclass(frozen=True)
class Movement:
    """One confirmed move of one premise: what the steward's ``premise-moved``
    input is made from (U3/U4). ``kind`` is ``probe``, ``ledger`` or
    ``placement``; ``premise_id`` is ``p1``..``p4`` or ``@reach``,
    ``@writable``, ``@intact``; ``group`` is the managed target of an
    ``@intact`` move (lessons of one region are decided together)."""

    record_id: str
    premise_id: str
    kind: str
    claim: str
    value_sha: str
    shown: str
    baseline_shown: str
    since: str
    observed_at: str
    detail: str = ""
    group: str | None = None
    on_change: str = "re-decide"
    #: S-241/B2: a content premise's marks (`_Fact.marks`), from its row.
    marks: Mapping[str, str] | None = None
    since_lower_bound: bool = False


def _row_marks(row: Mapping) -> dict[str, str] | None:
    marks = row.get("marks")
    if not isinstance(marks, Mapping) or not marks:
        return None
    return {str(k): str(v) for k, v in marks.items()}


def _premise_by_id(record: Record) -> dict[str, dict]:
    return {str(p.get("id")): p for p in (record.premises or [])}


def confirmed_moves(
    home: Path | str,
    cache_dir: Path | None = None,
    *,
    placed: list[tuple[Bucket, Record]] | None = None,
    history: History | None = None,
) -> list[Movement]:
    """Every premise whose move is confirmed by the cache, longest-moved
    first. ``on_change: refresh`` premises are not here (the sweep
    re-baselines them without a model). Reads only; an empty or missing
    cache gives ``[]``, so nothing triggers on a cold start."""
    home = Path(home)
    cache_dir = cache_dir if cache_dir is not None else default_cache_dir(home)
    placed = placed if placed is not None else routed_lessons(home)[0]
    history = history if history is not None else read_history(cache_dir)
    out: list[Movement] = []
    for _bucket, record in placed:
        for pid, premise in _premise_by_id(record).items():
            if premise.get("probe") is None or premise.get("on_change") == "refresh":
                continue
            judged = judge_probe(premise, history.get((record.id, pid), []))
            if judged.verdict != premises.VERDICT_MOVED or not judged.confirmed or judged.row is None:
                continue
            baseline = premise.get("baseline") or {}
            out.append(
                Movement(
                    record_id=record.id, premise_id=pid, kind=str(judged.row.get("kind")),
                    claim=str(premise.get("claim")), value_sha=str(judged.row.get("value_sha")),
                    shown=str(judged.row.get("shown") or ""),
                    baseline_shown=str(baseline.get("shown") or ""),
                    since=str(judged.since), observed_at=str(judged.row.get("observed_at")),
                    on_change="re-decide",
                )
            )
        for pid in premises.PLACEMENT_PREMISE_IDS:
            rows = history.get((record.id, pid), [])
            judged = judge_placement(rows)
            if judged.verdict != premises.VERDICT_MOVED or not judged.confirmed or judged.row is None:
                continue
            out.append(
                Movement(
                    record_id=record.id, premise_id=pid, kind=KIND_PLACEMENT,
                    claim=_PLACEMENT_CLAIMS[pid], value_sha=str(judged.row.get("value_sha")),
                    shown=str(judged.row.get("shown") or ""), baseline_shown="",
                    since=str(judged.since), observed_at=str(judged.row.get("observed_at")),
                    detail=str(judged.row.get("detail") or ""), group=judged.row.get("group"),
                    marks=_row_marks(judged.row),
                    since_lower_bound=judged.since_lower_bound,
                )
            )
    out.sort(key=lambda m: (m.since, m.record_id, m.premise_id))
    return out


def confirmed_placement_moves(
    home: Path | str,
    cache_dir: Path | None = None,
    *,
    history: History | None = None,
) -> list[Movement]:
    """S-104: the confirmed moves of PLACEMENT premises
    only, read from the cache alone -- no record is parsed, so the
    steward's due check can ask on every scheduler tick. The same
    judgement :func:`confirmed_moves` makes (:func:`judge_placement`); the
    caller checks that each lesson is still placed (a lesson retired since
    the last sweep keeps its rows until the next one). Longest-moved first."""
    cache_dir = cache_dir if cache_dir is not None else default_cache_dir(Path(home))
    history = history if history is not None else read_history(cache_dir)
    out: list[Movement] = []
    for (record_id, pid), rows in sorted(history.items()):
        if pid not in premises.PLACEMENT_PREMISE_IDS:
            continue
        judged = judge_placement(rows)
        if judged.verdict != premises.VERDICT_MOVED or not judged.confirmed or judged.row is None:
            continue
        out.append(
            Movement(
                record_id=record_id, premise_id=pid, kind=KIND_PLACEMENT,
                claim=_PLACEMENT_CLAIMS[pid], value_sha=str(judged.row.get("value_sha")),
                shown=str(judged.row.get("shown") or ""), baseline_shown="",
                since=str(judged.since), observed_at=str(judged.row.get("observed_at")),
                detail=str(judged.row.get("detail") or ""), group=judged.row.get("group"),
                marks=_row_marks(judged.row),
                since_lower_bound=judged.since_lower_bound,
            )
        )
    out.sort(key=lambda m: (m.since, m.record_id, m.premise_id))
    return out


#: The placement reader's "stale" line: a reading older than this many
#: hours is said to be old (the sweep runs daily; S-113).
PLACEMENT_STALE_HOURS = 48


def placement_ids(destination: object) -> tuple[str, ...]:
    """The placement premises a lesson placed at *destination* has (02
    §3a.10.3): all three for ``claude-md``/``skill-md``, ``@reach`` and
    ``@writable`` for ``new-skill``/``hook``, none otherwise."""
    if destination not in _PLACED_DESTINATIONS:
        return ()
    return (REACH, WRITABLE) + ((INTACT,) if destination in _REGION_DESTINATIONS else ())


def _failing_run(rows: list[dict]) -> int:
    """How many of the newest rows fail with the newest row's value."""
    latest = rows[-1]
    count = 0
    for row in reversed(rows):
        if row.get("failing") and row.get("value_sha") == latest.get("value_sha"):
            count += 1
        else:
            break
    return count


def _reading_words(row: Mapping) -> str:
    shown = _clip(str(row.get("shown") or ""), 80)
    detail = _clip(str(row.get("detail") or row.get("reason") or ""), 200)
    if shown and detail and detail != shown:
        return f"{shown}: {detail}"
    return shown or detail or "no detail"


def placement_rows_since_route(rows: list[dict], routed_at: object) -> list[dict]:
    """Only observations of the current placement may confirm its failure."""
    routed = chrono.to_dt(routed_at)
    if routed is None:
        return rows
    return [r for r in rows if (chrono.to_dt(r.get("observed_at") or r.get("sweep")) or routed) >= routed]


def _carry_failure(prior: list[dict], row: dict) -> None:
    """Remember a possible earlier sighting through a measurement gap.
    Never put the old value in the measurement fields used for confirmation."""
    last = prior[-1] if prior else {}
    previous = last.get("value_sha") if last.get("failing") else last.get("failing_value_sha")
    if row["state"] == premises.OBS_UNAVAILABLE:
        if not previous:
            return
        row["failing_value_sha"] = previous
        row["failing_since_lower_bound"] = True
    elif not row.get("failing"):
        return
    elif previous != row["value_sha"]:
        row["failing_since"] = row["observed_at"]
        return
    row["failing_since"] = last.get("failing_since") or judge_placement(prior).since
    if not last.get("failing_since") or last.get("failing_since_lower_bound"):
        row["failing_since_lower_bound"] = True


def _placement_reading(
    pid: str, rows: list[dict], routed_at: object, last_sweep: object, now_epoch: float
) -> tuple[str, str]:
    """``(verdict, detail)`` for one placement premise from its cached rows:
    the same :func:`judge_placement` the steward's input is built with."""
    if not rows:
        when = str(last_sweep) if last_sweep else "never"
        return premises.VERDICT_UNAVAILABLE, f"no sweep has measured it yet; last sweep {when}"
    current = placement_rows_since_route(rows, routed_at)
    if not current:
        last_at = rows[-1].get("observed_at") or rows[-1].get("sweep")
        return premises.VERDICT_UNAVAILABLE, (
            f"placed again ({routed_at}) after the last sweep that measured it ({last_at}); "
            "the next sweep measures the new placement"
        )
    rows = current
    judged = judge_placement(rows)
    latest = judged.row or rows[-1]
    at = str(latest.get("observed_at") or latest.get("sweep"))
    detail = f"{_reading_words(latest)}; as of the sweep at {at}"
    if judged.verdict == premises.VERDICT_UNAVAILABLE:
        verdict = premises.VERDICT_UNAVAILABLE
        detail = f"could not be measured: {detail}"
    elif judged.verdict == premises.VERDICT_MOVED:
        verdict = premises.VERDICT_MOVED
        if judged.confirmed:
            count = _failing_run(rows)
            start = rows[-count].get("observed_at") or rows[-count].get("sweep")
            detail += f"; confirmed: failing on {count} sweeps running since {start}"
            if judged.since != start:
                label = "at least since" if judged.since_lower_bound else "first seen"
                detail += f"; {label} {judged.since}"
        else:
            detail += "; first sight: the next sweep confirms it"
    else:
        verdict = premises.VERDICT_HOLDS
    row_epoch = _epoch(at)
    if row_epoch is not None and now_epoch - row_epoch > PLACEMENT_STALE_HOURS * 3600:
        detail += f"; stale: the sweep has not measured it since {at}"
    return verdict, detail


def placement_reader(
    cache_dir: Path | None = None, *, now: Callable[[], float] | None = None
) -> Callable[[Path, Record], list]:
    """S-113 (02 §3a.10.2, the ``premise_probe`` paragraph):
    the steward tool's reader of a lesson's placement premises, as the last
    daily sweep judged them. It reads the sweep's cache only
    (*cache_dir*, else the ledger's :func:`default_cache_dir`): never a
    probe, never a derivation (:func:`_placement_rows` over the whole
    ledger took 35 s on the live one, more than the tool's bound allows),
    never a write. Each reading carries the sweep's time; a lesson placed
    again after its last row reads ``unavailable`` (an old placement's
    failure is never shown as current), and a reading older than
    :data:`PLACEMENT_STALE_HOURS` says so. Returns a
    ``premise_tool.PlacementReader``."""
    from .premise_tool import PlacementReading  # late: keeps the sweep free of the seam

    def read(home: Path, record: Record) -> list:
        cache = cache_dir if cache_dir is not None else default_cache_dir(Path(home))
        routing = record.routing or {}
        ids = placement_ids(routing.get("destination"))
        if not ids:
            return []
        history = read_history(cache)
        state = read_state(cache)
        last_sweep = state.get("last_finished_at") or state.get("last_attempt_at")
        now_epoch = time.time() if now is None else float(now())
        out = []
        for pid in ids:
            verdict, detail = _placement_reading(
                pid, list(history.get((record.id, pid), [])), routing.get("routed_at"),
                last_sweep, now_epoch,
            )
            out.append(PlacementReading(pid, verdict, detail))
        return out

    return read


def _same_path(a: object, b: object) -> bool:
    try:
        return Path(str(a)).resolve() == Path(str(b)).resolve()
    except (OSError, RuntimeError, ValueError):
        return str(a) == str(b)


def confirmed_intact_values(
    home: Path | str, target: Path | str, cache_dir: Path | None = None
) -> set[str]:
    """S-104 (02 §3a.10.7, the whole-region rule's first
    condition): the value hashes of every CONFIRMED ``@intact`` move of the
    managed block in *target* -- what the steward's input saw. A fold or a
    restore acts only on the block the sweep confirmed: a block edited again
    since is a new input after two more sweeps, never decided on the old
    one's evidence. Empty when the cache is gone (fail-closed: nothing is
    confirmed, so nothing is folded or restored)."""
    return {
        move.value_sha
        for move in confirmed_placement_moves(home, cache_dir)
        if move.premise_id == INTACT and move.group is not None and _same_path(move.group, target)
    }


# ------------------------------------------------------------------ refresh


def _refresh_record(home: Path, record_id: str, updates: list[dict]) -> str | None:
    """Re-baseline the named ``on_change: refresh`` premises of one lesson,
    in ONE ledger commit under the commit lock. *updates* are observation
    rows that were stably moved. The record is read again INSIDE the lock and
    each update is applied only if the premise is still ``refresh``, still
    asks the same question (same signature) and still has the baseline
    against which the sweep judged the observation; a lesson that changed meanwhile is left for the next sweep.
    Returns the premise ids refreshed (``"p1 p2"``) or ``None`` when nothing
    was written. Raises on a git failure; :func:`run` records it."""
    changed: list[str] = []
    hold = sentinel.hold()
    sentinel.heartbeat()
    try:
        with intents.ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            path = find_record_path(home, record_id)
            if gitops.paths_dirty(home, path):
                raise ValueError(f"{record_id} has uncommitted changes")
            record = Record.from_path(path)
            current = record.premises or []
            notes: list[str] = []
            rebuilt: list[dict] = []
            by_row = {str(row["premise"]): row for row in updates}
            for premise in current:
                pid = str(premise.get("id"))
                row = by_row.get(pid)
                keep = dict(premise)
                if (
                    row is not None
                    and premise.get("on_change") == "refresh"
                    and premise.get("probe") is not None
                    and _premise_sig(premise) == row.get("psha")
                    and isinstance(row.get("value_sha"), str)
                ):
                    old = premise.get("baseline") or {}
                    if (old.get("value_sha") == row.get("baseline_sha")
                            and old.get("observed_at") == row.get("baseline_at")
                            and old.get("value_sha") != row["value_sha"]):
                        keep["baseline"] = premises.make_baseline(_obs(row))
                        changed.append(pid)
                        before = str(old.get("shown") or "")[:80] or f"hash {str(old.get('value_sha'))[:8]}"
                        after = str(row.get("shown") or "")[:80] or f"hash {str(row['value_sha'])[:8]}"
                        notes.append(f"{pid}: {before} -> {after}")
                rebuilt.append(keep)
            if not changed:
                return None
            record.set_premises(rebuilt)
            body = (
                "Re-baselined by the premise sweep (code only, no model call): "
                "these premises are marked on_change: refresh.\n" + "\n".join(notes)
            )
            message = f"self-learn: premises refresh {record_id} {' '.join(changed)}"
            intent = intents.begin(home, "premise-refresh", [path], message)
            record.write(path)
            intents.complete(intent)
            verbs._stage_and_commit(home, [path], message, body)
            intents.finish(intent)
    finally:
        hold.release()
    return " ".join(changed)


# --------------------------------------------------------------- the sweep


@dataclass
class SweepResult:
    """What one :func:`run` did. ``status``: ``ok``, ``disabled``,
    ``too-soon`` (the last attempt was under :data:`MIN_SWEEP_GAP_SECS` ago)
    or ``idle`` (nothing routed). ``moved`` counts premises whose move is
    confirmed after this sweep; ``refreshed`` names ``lrn-…/p1`` entries."""

    status: str
    at: str = ""
    lessons: int = 0
    probes: int = 0
    placement: int = 0
    unavailable: int = 0
    moved: int = 0
    refreshed: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    #: ``"<intent id>: <reason>"`` per STOPPED intent that refused a refresh
    #: (S-62): ``serve`` prints each on its own line (02 §7.2a.7).
    stopped: list[str] = field(default_factory=list)


def is_due(home: Path | str, cache_dir: Path, now: float) -> bool:
    """The serve due check: the switch is on, the last attempt was at least a
    day ago (the marker is written when an attempt STARTS, so a sweep that
    crashes waits a day instead of looping every tick), and the ledger has
    any resolved lesson to look at. Reads cache and directory names only."""
    home = Path(home)
    if not enabled(home):
        return False
    last = _last_attempt(read_state(cache_dir), now)
    if last is not None and now - last < SWEEP_INTERVAL_SECS:
        return False
    return _has_resolved(home)


def _claude_dir(claude_dir: Path | None) -> Path:
    if claude_dir is not None:
        return Path(claude_dir)
    from .selfcheck import claude_runtime_dir

    return claude_runtime_dir()


def _probe_env(home: Path, env: premises.ProbeEnv | None, at: str) -> premises.ProbeEnv:
    base = env if env is not None else premises.ProbeEnv()
    return dataclasses.replace(
        base, ledger_home=base.ledger_home or home, now=lambda: at,
        denied_roots=tuple(dict.fromkeys((*base.denied_roots, *fenced_roots(home)))),
    )


@attribution.as_job("sweep")
def run(
    home: Path | str,
    cache_dir: Path | None = None,
    *,
    now: float | None = None,
    env: premises.ProbeEnv | None = None,
    claude_dir: Path | None = None,
    force: bool = False,
) -> SweepResult:
    """One sweep. See the module docstring. Never calls a model; writes the
    cache, and the ledger only for a ``refresh`` re-baseline. A failure in
    one lesson, or one refresh, is recorded in ``errors`` and the sweep
    carries on."""
    home = Path(home)
    cache_dir = cache_dir if cache_dir is not None else default_cache_dir(home)
    now_epoch = time.time() if now is None else float(now)
    sweep_at = chrono.now_iso(datetime.fromtimestamp(now_epoch, timezone.utc))
    if not force and not enabled(home):
        return SweepResult("disabled", sweep_at)
    state = read_state(cache_dir)
    last = _last_attempt(state, now_epoch)
    if not force and last is not None and now_epoch - last < MIN_SWEEP_GAP_SECS:
        return SweepResult("too-soon", sweep_at)
    # The attempt marker first: a sweep that dies waits for the next day.
    _store_state(cache_dir, {**state, "last_attempt_at": sweep_at, "last_status": "running"})

    result = SweepResult("ok", sweep_at)
    # A failed commit may already have changed the working baseline. Recover
    # before measuring it, even if this sweep would otherwise write nothing.
    if any(intents.intents_dir(home).glob("*.json")):
        try:
            with intents.ledger_write(home) as recovered:
                intents.announce_recovered(recovered)
        except intents.LedgerStoppedError as exc:
            result.errors.append("premise refresh recovery stopped")
            result.stopped.extend(exc.result.stopped)
            return result
    placed, unparseable = routed_lessons(home)
    result.lessons = len(placed)
    if not placed:
        result.status = "idle"
    if unparseable:
        result.errors.append(f"{unparseable} record file(s) did not parse and were skipped")
    probe_env = _probe_env(home, env, sweep_at)

    rows: list[dict] = []
    for _bucket, record in placed:
        try:
            rows.extend(_written_rows(record, probe_env, sweep_at))
        except Exception as exc:  # noqa: BLE001 -- one lesson never takes the sweep down
            result.errors.append(f"{record.id}: probes failed ({type(exc).__name__})")
            rows.extend(_failed_probe_rows(record, sweep_at, type(exc).__name__))
    result.probes = len(rows)
    if placed:
        try:
            placement = _placement_rows(home, placed, _claude_dir(claude_dir), sweep_at)
        except Exception as exc:  # noqa: BLE001
            placement = _unavailable_placement_rows(
                placed, f"placement premises could not be measured ({type(exc).__name__})", sweep_at
            )
            result.errors.append(f"placement premises failed ({type(exc).__name__})")
        rows.extend(placement)
        result.placement = len(placement)
        try:
            canon = [
                _fact_row(fact, sweep_at)
                for fact in _canon_facts(
                    home, placed, _claude_dir(claude_dir), cache_dir,
                    datetime.fromtimestamp(now_epoch, timezone.utc),
                )
            ]
        except Exception as exc:  # noqa: BLE001 -- never takes a sweep down
            canon = []
            result.errors.append(f"the user's own files could not be read against the lessons ({type(exc).__name__})")
        rows.extend(canon)
        result.placement += len(canon)
    result.unavailable = sum(1 for row in rows if row["state"] == premises.OBS_UNAVAILABLE)

    history = read_history(cache_dir)
    # Keep the history of what this sweep measured, so one bad night does not
    # reset the two-sweep count: every failure path above writes an
    # `unavailable` row (a probe that raised, a failed instrument), so a live
    # lesson's premise either has a row tonight or is no longer measured for
    # it. A stored key a live lesson has no row for tonight is dropped: a
    # lesson re-homed to `reference`, `hook` or `new-skill` must not keep its
    # old failing `@reach` / `@writable` / `@intact` rows as the last word
    # (they would read as failing for good and be offered again), and a
    # premise taken off a record has nothing left to judge. The one
    # exception is a lesson that is not in `placed`: while a record file did
    # not parse it may merely be the one that did not parse tonight, so its
    # keys are carried; once every file parses, a lesson no longer routed
    # is dropped.
    written = {(str(row["record"]), str(row["premise"])) for row in rows}
    live = {rec.id: (rec.routing or {}).get("routed_at") for _b, rec in placed}
    fresh: History = {
        key: list(kept)
        for key, kept in history.items()
        if key in written or (unparseable and key[0] not in live)
    }
    for row in rows:
        key = (str(row["record"]), str(row["premise"]))
        prior = fresh.get(key, [])
        if row["kind"] == KIND_PLACEMENT:
            prior = placement_rows_since_route(prior, live.get(key[0]))
            _carry_failure(prior, row)
        if row.get("cause") == premises.CAUSE_MOUNT_ABSENT:
            row["absent_since"] = _absent_since(prior[-1] if prior else None, row)
        fresh[key] = [*prior, row][-HISTORY_KEEP:]
    _store_history(cache_dir, fresh)

    result.moved = len(confirmed_moves(home, cache_dir, placed=placed, history=fresh))
    refreshes: dict[str, list[dict]] = {}
    for _bucket, record in placed:
        for pid, premise in _premise_by_id(record).items():
            if premise.get("on_change") != "refresh" or premise.get("probe") is None:
                continue
            judged = judge_probe(premise, fresh.get((record.id, pid), []))
            if judged.verdict == premises.VERDICT_MOVED and judged.confirmed and judged.row:
                refreshes.setdefault(record.id, []).append(judged.row)
    for record_id, updates in sorted(refreshes.items()):
        try:
            done = _refresh_record(home, record_id, updates)
        except intents.LedgerStoppedError as exc:
            result.errors.append(f"{record_id}: refresh refused, the ledger is stopped")
            result.stopped.extend(exc.result.stopped)
            break
        except Exception as exc:  # noqa: BLE001 -- the next sweep retries it
            result.errors.append(f"{record_id}: refresh failed ({type(exc).__name__}: {exc})")
            continue
        if done:
            result.refreshed.extend(f"{record_id}/{pid}" for pid in done.split())
            try:
                verbs._push_ledger(home, False)
            except Exception as exc:  # noqa: BLE001 -- the commit landed; a push can wait
                result.errors.append(f"{record_id}: refresh committed, push failed ({type(exc).__name__})")

    _store_state(
        cache_dir,
        {
            "last_attempt_at": sweep_at,
            "last_finished_at": sweep_at,
            "last_status": result.status,
            "lessons": result.lessons,
            "probes": result.probes,
            "placement": result.placement,
            "unavailable": result.unavailable,
            "moved": result.moved,
            "refreshed": result.refreshed,
            "errors": result.errors[:10],
        },
    )
    return result


# ------------------------------------------------------------ the read verb


@dataclass(frozen=True)
class CheckRow:
    """One line of ``self-learn premises check``. ``verdict``: ``holds``,
    ``moved``, ``unavailable``, ``no-probe``, ``no-baseline``. ``confirmed``
    is only meaningful for ``moved``: ``yes`` (a sweep would count it),
    ``first-sight`` (a second sweep confirms it) or ``refresh`` (code
    re-baselines it, no model)."""

    record_id: str
    premise_id: str
    kind: str
    claim: str
    verdict: str
    confirmed: str
    baseline_shown: str
    baseline_at: str
    current_shown: str
    observed_at: str
    reason: str = ""

    def as_dict(self) -> dict:
        return dataclasses.asdict(self)


def _confirmed_label(judged: Judgement, premise: Mapping | None) -> str:
    if judged.verdict != premises.VERDICT_MOVED:
        return ""
    if premise is not None and premise.get("on_change") == "refresh":
        return "refresh"
    return "yes" if judged.confirmed else "first-sight"


def check(
    home: Path | str,
    *,
    record_id: str | None = None,
    cache_dir: Path | None = None,
    env: premises.ProbeEnv | None = None,
    claude_dir: Path | None = None,
    now: float | None = None,
) -> list[CheckRow]:
    """Run every probe and placement check NOW and return one row per
    premise, judged against the baseline on the record. Writes nothing at
    all. A row's ``confirmed`` says whether the cache's last observation plus
    this one would count as a stable move (what the next sweep will do).
    For @canon, show the last sweep's observation and confirmation as recorded.
    With *record_id*, only that lesson's rows (and a row saying so when it has
    no premises); the placement checks still read the whole ledger, because
    one managed block holds several lessons."""
    home = Path(home)
    cache_dir = cache_dir if cache_dir is not None else default_cache_dir(home)
    now_epoch = time.time() if now is None else float(now)
    at = chrono.now_iso(datetime.fromtimestamp(now_epoch, timezone.utc))
    placed, _unparseable = routed_lessons(home)
    if record_id is not None and not any(rec.id == record_id for _b, rec in placed):
        raise LookupError(f"{record_id} is not a live routed lesson in this ledger")
    probe_env = _probe_env(home, env, at)
    history = read_history(cache_dir)
    out: list[CheckRow] = []
    wanted = [(b, r) for b, r in placed if record_id is None or r.id == record_id]
    for _bucket, record in wanted:
        for premise in record.premises or []:
            pid = str(premise.get("id"))
            raw_baseline = premise.get("baseline")
            baseline: Mapping = raw_baseline if isinstance(raw_baseline, Mapping) else {}
            if premise.get("probe") is None:
                out.append(
                    CheckRow(record.id, pid, "behaviour", str(premise.get("claim")), premises.VERDICT_NO_PROBE,
                             "", "", "", "", "")
                )
                continue
            obs = premises.observe(premise, probe_env)
            assert obs is not None
            verdict = premises.verdict(premise, obs)
            kind = KIND_LEDGER if premise["probe"].get("kind") == "ledger" else KIND_PROBE
            judged = Judgement("no-history")
            if verdict == premises.VERDICT_MOVED:
                row = _row(at, record.id, pid, kind, obs, sig=_premise_sig(premise))
                judged = judge_probe(premise, [*history.get((record.id, pid), []), row])
            out.append(
                CheckRow(
                    record.id, pid, kind, str(premise.get("claim")), verdict,
                    _confirmed_label(judged, premise),
                    str(baseline.get("shown") or ""), str(baseline.get("observed_at") or ""),
                    obs.shown, obs.observed_at, obs.reason,
                )
            )
    if placed:
        placements = _placement_rows(home, placed, _claude_dir(claude_dir), at)
        # Measuring @canon advances the watcher's cache. Show the recorded
        # observation with its original date, without inventing another sweep.
        for _, record in wanted:
            canon = history.get((record.id, CANON))
            if canon:
                placements.append(canon[-1])
        for row in placements:
            if record_id is not None and row["record"] != record_id:
                continue
            prior = history.get((row["record"], row["premise"]), [])
            judged = judge_placement(prior if row["premise"] == CANON else [*prior, row])
            verdict = judged.verdict if judged.verdict != "no-history" else premises.VERDICT_UNAVAILABLE
            out.append(
                CheckRow(
                    row["record"], row["premise"], KIND_PLACEMENT, _PLACEMENT_CLAIMS[row["premise"]], verdict,
                    _confirmed_label(judged, None), "", "", str(row.get("shown") or ""), str(row.get("observed_at")),
                    str(row.get("reason") or row.get("detail") or ""),
                )
            )
    if record_id is not None and not out:
        out.append(
            CheckRow(record_id, "-", "none", "this lesson records no premises", premises.VERDICT_NO_PROBE,
                     "", "", "", "", "")
        )
    out.sort(key=lambda r: (r.record_id, r.premise_id.startswith("@"), r.premise_id))
    return out


def render_check(rows: list[CheckRow]) -> str:
    """The plain-text form of :func:`check`."""
    lines: list[str] = []
    last = None
    for row in rows:
        if row.record_id != last:
            lines.append(row.record_id)
            last = row.record_id
        tag = row.verdict if not row.confirmed else f"{row.verdict} ({_CONFIRMED_WORDS[row.confirmed]})"
        lines.append(f"  {row.premise_id:<10} {tag}")
        lines.append(f"      {row.claim}")
        if row.verdict in (premises.VERDICT_NO_PROBE,):
            lines.append("      (nothing to probe; written down only)")
            continue
        if row.baseline_shown or row.baseline_at:
            lines.append(f"      baseline: {row.baseline_shown or '(hash only)'}  [{row.baseline_at}]")
        if row.verdict == premises.VERDICT_UNAVAILABLE:
            lines.append(f"      now: could not be observed ({row.reason or 'unknown'})")
        else:
            lines.append(f"      now:      {row.current_shown or '(hash only)'}  [{row.observed_at}]")
    return "\n".join(lines)


_CONFIRMED_WORDS = {
    "yes": "stable: the sweep counts it",
    "first-sight": "first sight: a second sweep confirms it",
    "refresh": "code will re-baseline it",
}


# -------------------------------------------------------- doctor / selftest


@dataclass(frozen=True)
class DoctorRow:
    verdict: str  # OK | WARN | INFO
    name: str
    detail: str


def _ago(epoch: float | None, now: float) -> str:
    if epoch is None:
        return "never"
    hours = max(0, int((now - epoch) // 3600))
    return f"{hours} hour(s) ago" if hours < 48 else f"{hours // 24} day(s) ago"


def _platform_rows(placed: Iterable[tuple[Any, Record]]) -> list[DoctorRow]:
    """One INFO row counting the written probes this operating system
    cannot run (``premises.platform_label``): on Windows a kind of
    ``premises.WINDOWS_UNAVAILABLE`` or a path from Linux (a ``git-file``'s
    ``/x`` repository included), elsewhere a path from Windows. They are
    never counted as broken. No such probe, no row."""
    labels = sorted(
        label
        for _bucket, record in placed
        for premise in _premise_by_id(record).values()
        if (label := premises.platform_label(premise.get("probe"))) is not None
    )
    if not labels:
        return []
    system = "Windows" if os.name == "nt" else "Linux"
    return [DoctorRow("INFO", "platform-unavailable",
                      f"{len(labels)} probe(s) cannot run on {system} ({', '.join(sorted(set(labels)))}); "
                      "they are never counted as broken")]


def doctor_rows(
    home: Path | str, cache_dir: Path | None = None, *, now: float | None = None
) -> list[DoctorRow]:
    """The premise check's health, for ``doctor premises`` and the selftest
    row (02 §3a.10.6): written probes `unavailable` on three sweeps in a row
    (WARN, each named), placement premises failing and how many are
    `unavailable` (information, 02 §3a.10.3), how many placed lessons record
    no premises yet, and when the sweep last ran. Reads only."""
    home = Path(home)
    now_epoch = time.time() if now is None else float(now)
    if not enabled(home):
        return [DoctorRow("INFO", "premises", "off (premises.enabled is false)")]
    cache_dir = cache_dir if cache_dir is not None else default_cache_dir(home)
    placed, _unparseable = routed_lessons(home)
    history = read_history(cache_dir)
    rows: list[DoctorRow] = []

    broken: list[str] = []
    waiting: dict[str, list[str]] = {}
    for _bucket, record in placed:
        for pid, premise in _premise_by_id(record).items():
            if premise.get("probe") is None:
                continue
            prior = history.get((record.id, pid), [])
            tail = broken_tail(premise, prior)
            if tail is not None:
                broken.append(f"{record.id}/{pid} ({_clip(str(tail[-1].get('reason') or ''), 60)})")
                continue
            held = waiting_for_mount(premise, prior)
            if held is not None:
                since = str(held.get("absent_since") or held.get("observed_at") or "")
                waiting.setdefault(str(held.get("mount") or "?"), []).append(since)
    if broken:
        rows.append(
            DoctorRow("WARN", "broken-probes",
                      f"{len(broken)} probe(s) unavailable on {BROKEN_PROBE_SWEEPS} sweeps in a row: "
                      + "; ".join(broken))
        )
    for mount in sorted(waiting):
        sinces = sorted(s for s in waiting[mount] if s)
        first = sinces[0] if sinces else "an unknown time"
        rows.append(
            DoctorRow("INFO", "waiting-for-filesystem",
                      f"{mount} not mounted ({len(waiting[mount])} probe(s), since {first}); "
                      f"they count as broken after {MOUNT_WAIT_DAYS} days")
        )

    rows.extend(_platform_rows(placed))

    failing: list[str] = []
    unavailable = 0
    for _bucket, record in placed:
        for pid in premises.PLACEMENT_PREMISE_IDS:
            prior = history.get((record.id, pid), [])
            if not prior:
                continue
            judged = judge_placement(prior)
            if judged.verdict == premises.VERDICT_UNAVAILABLE:
                unavailable += 1
            elif judged.verdict == premises.VERDICT_MOVED and judged.confirmed:
                failing.append(f"{record.id}{pid}")
    if failing:
        rows.append(
            DoctorRow("INFO", "placement-failing",
                      f"{len(failing)} placement premise(s) failing on {STABLE_SWEEPS} sweeps: "
                      + ", ".join(failing))
        )
    if unavailable:
        rows.append(
            DoctorRow("INFO", "placement-unavailable",
                      f"{unavailable} placement premise(s) could not be measured (not an error)")
        )

    without = sum(1 for _b, rec in placed if rec.premises is None)
    rows.append(
        DoctorRow("INFO", "coverage", f"{without} of {len(placed)} placed lesson(s) record no premises yet")
    )
    state = read_state(cache_dir)
    last = _epoch(state.get("last_finished_at") or state.get("last_attempt_at"))
    detail = "the sweep has not run yet" if last is None else f"the sweep last ran {_ago(last, now_epoch)}"
    if state.get("last_status") == "running":
        detail += " and did not finish (it retries in a day)"
    errors = state.get("errors")
    if isinstance(errors, list) and errors:
        detail += f"; {len(errors)} problem(s) last time (first: {_clip(str(errors[0]), 100)})"
    rows.append(DoctorRow("INFO", "sweep", detail))
    rows.append(_rotation_row(home, cache_dir, now_epoch))
    if not rows or all(r.verdict == "INFO" for r in rows):
        rows.insert(0, DoctorRow("OK", "premises", "no probe is broken"))
    return rows


def _rotation_row(home: Path, cache_dir: Path, now_epoch: float) -> DoctorRow:
    """S-114 (02 §3a.10.6): the rotation's doctor row --
    `rotation: every N days; M due, oldest overdue D days; K reviewed in
    the last 30 days`. A WARN when the oldest due review is overdue by more
    than the period itself (the steward is not running, or a number set by
    hand is too low); INFO `off` when `premises.rotation_days` is 0; INFO
    `could not be read` (never a clean line) when the status cannot be
    computed. Judged on *now_epoch*'s day, with the broken probes read
    from *cache_dir* (`doctor_rows`' own arguments)."""
    from . import steward  # late: the steward imports this module's callers

    today = datetime.fromtimestamp(now_epoch, tz=timezone.utc).date()
    try:
        status = steward.premise_rotation_status(home, today=today, cache_dir=cache_dir)
    except Exception as exc:  # noqa: BLE001 -- doctor degrades, never breaks
        return DoctorRow("INFO", "rotation", f"could not be read ({_clip(str(exc), 100)})")
    if status.period <= 0:
        return DoctorRow("INFO", "rotation", "off (premises.rotation_days is 0)")
    oldest = (
        f"oldest overdue {status.oldest_overdue} day(s)"
        if status.oldest_overdue is not None else "none overdue"
    )
    detail = (
        f"every {status.period} days, {status.per_night} a night; {status.due} due, {oldest}; "
        f"{status.reviewed_30d} reviewed in the last 30 days"
    )
    if status.oldest_overdue is not None and status.oldest_overdue > status.period:
        return DoctorRow(
            "WARN", "rotation",
            detail + " (overdue by more than a whole period: is the steward running?)",
        )
    return DoctorRow("INFO", "rotation", detail)
