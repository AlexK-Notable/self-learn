"""skill_loads.py -- which sessions loaded which skill (S-248).

A lesson placed in a skill reaches a session only when that session loads
the skill. Before this module nothing in self-learn observed a load, so a
skill that no session ever loads could fill with lessons and nobody would
know (the 2026-12-07 health check: the skill holding the most lessons was
loaded in no session for a month).

What is observed. Claude Code writes the same row into a transcript for both
ways a skill starts: the model calling the ``Skill`` tool, and the user
typing ``/<name>``. It is a ``user`` row marked ``isMeta`` whose text begins
``Base directory for this skill: <dir>``; the row carries a
``sourceToolUseID`` when the Skill tool started it and none when it was
typed. The skill's name is the last component of ``<dir>``. Any other row
that merely contains those words (a person pasting them, a prompt quoting
them) is not a load: it is not ``isMeta``, or its text does not begin with
them.

Where it is observed. From the transcripts, by code, never a model: the
nightly miner calls :func:`nightly` under its own lock, before it mines.
A hook on the ``Skill`` tool was the alternative and was not taken: it
never sees a skill the user types, it needs a ``settings.json`` entry on
every machine, and it could not look back, while the transcripts on disk
let the first sweep cover every session they still hold. Each transcript
file is read once, from where the last sweep stopped (a byte offset kept in
the cache), so a night reads only what was appended. Main session files
(``<project>/<session>.jsonl``) and subagent files
(``<project>/<session>/subagents/**/agent-*.jsonl``, counted for their
parent session) are both read. A session self-learn's own agents ran (its
first user turn begins with one of the miner's self-prompt headers) is
skipped, and so is a session named in ``miner.skip_sessions``.

What is recorded. One ``skill-load`` telemetry event per skill per
transcript file, through the ordinary spool, with the skill's name, the
session (the same key a ``fire`` event's ``origin`` names), when the load
happened (``loaded_at``, from the row's own timestamp), how it started
(``tool`` or ``command``) and whether a subagent loaded it. Readers count
SESSIONS, so a skill loaded in a session and in its subagent, or a file
read again after a lost cache, still counts once.

When observation began. The first sweep on a machine records the earliest
timestamp among the transcripts it found (``observed_since``, cache). A
reader takes the earlier of that and the oldest ``skill-load`` event, so a
skill with no load is said to be "not loaded since <date>", never "never
loaded", and nothing is claimed about a time nobody was watching.

The same pass collects individual lesson deliveries and hook messages
for :mod:`rule_evidence`, with its own cursor for backfill and retries.

The cache file (``<cache>/skill-loads/state.json``) is not ledger truth:
losing it costs one full re-read and a later ``observed_since``.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import rule_evidence, telemetry
from .primitives import chrono, fsops

__all__ = [
    "EVENT_KIND",
    "WINDOW_DAYS",
    "SweepResult",
    "fire_session",
    "fire_skill_join",
    "load_of",
    "nightly",
    "read_state",
    "render_lines",
    "section",
    "state_path",
    "sweep",
    "swept_sessions",
    "window_since",
]

EVENT_KIND = "skill-load"
#: The lookback for "sessions that loaded it", the same 30 days as the
#: always-loaded no-fire row (`overseer/health.py`).
WINDOW_DAYS = 30
STATE_VERSION = 1
CACHE_SUBDIR = "skill-loads"
STATE_FILENAME = "state.json"

_MARKER = "Base directory for this skill:"
#: A skill name or a session key as it may appear in an event: ids only
#: (11 §4.4), never a path or free text.
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$")
_SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
#: ``transcript:<session>#L<n>`` or ``transcript:<session>/subagents/...#L<n>``.
_ORIGIN_RE = re.compile(r"^transcript:([^/#\s]+)(?:/[^#\s]*)?#L\d+$")


# ------------------------------------------------------------ one row


def load_of(row: object) -> tuple[str, str] | None:
    """``(skill name, how)`` when *row* is a skill load, else ``None``.

    ``how`` is ``tool`` when the Skill tool started it (the row carries a
    ``sourceToolUseID``) and ``command`` otherwise (the user typed
    ``/<name>``, or the harness started it). Only a ``user`` row marked
    ``isMeta`` whose text BEGINS with the marker counts."""
    if not isinstance(row, dict) or row.get("type") != "user" or row.get("isMeta") is not True:
        return None
    message = row.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        texts = [content]
    elif isinstance(content, list):
        texts = [
            str(block.get("text", "")) for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        ]
    else:
        return None
    for text in texts:
        stripped = text.lstrip()
        if not stripped.startswith(_MARKER):
            continue
        directory = stripped[len(_MARKER):].split("\n", 1)[0].strip()
        parts = [p for p in re.split(r"[\\/]+", directory) if p]
        if not parts:
            return None
        name = parts[-1]
        if not _NAME_RE.match(name):
            return None
        return name, ("tool" if row.get("sourceToolUseID") else "command")
    return None


def _row_time(row: dict) -> str | None:
    stamp = chrono.to_dt(row.get("timestamp"))
    return chrono.now_iso(stamp.astimezone(timezone.utc)) if stamp is not None else None


# ------------------------------------------------------------ the state


def state_path(cache_dir: Path) -> Path:
    return Path(cache_dir) / CACHE_SUBDIR / STATE_FILENAME


def _default_cache(home: Path | str) -> Path:
    from .worker import cache_dir  # deferred: worker imports telemetry, which this module imports

    return cache_dir(home)


def read_state(cache_dir: Path) -> dict:
    """The sweep's record, or ``{}``. Never raises: a file that does not
    read back is the same as none (the next sweep starts over)."""
    try:
        data = json.loads(state_path(cache_dir).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
        return {}
    if not isinstance(data.get("files"), dict):
        data["files"] = {}
    return data


def _save_state(cache_dir: Path, state: dict) -> None:
    path = state_path(cache_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(path, json.dumps(state, sort_keys=True, separators=(",", ":")) + "\n")


# ------------------------------------------------------------ the sweep


@dataclass
class SweepResult:
    """One sweep: files read, events spooled, sessions skipped as
    self-learn's own, files that could not be read, and the coverage."""

    files_read: int = 0
    evidence_unavailable: bool = False
    evidence_rows: int = 0
    inventories: int = 0
    unobserved: int = 0
    bad_rows: int = 0
    events: int = 0
    skipped_self: int = 0
    unreadable: int = 0
    first_sweep: bool = False
    observed_since: str | None = None
    spool_failures: int = 0
    skills: list[str] = field(default_factory=list)


def _transcript_files(root: Path) -> list[tuple[Path, str, bool]]:
    """``(path, session key, is subagent)`` for every transcript under
    *root*: main files and subagent files, symbolic links left out."""
    from . import miner  # deferred: miner imports this module

    out: list[tuple[Path, str, bool]] = []
    for path in miner._session_paths(root):  # noqa: SLF001 -- the miner's own walk
        out.append((path, path.stem, False))
    for path in sorted(root.glob("*/*/subagents/**/agent-*.jsonl")):
        try:
            if path.is_symlink() or not path.is_file():
                continue
            session = path.relative_to(root).parts[1]
        except (OSError, ValueError, IndexError):
            continue
        out.append((path, session, True))
    return out


def _is_self_session(path: Path) -> bool | None:
    """True when the session's first user turn begins with a self-learn
    prompt header (the miner's own test), None when the file has no user
    turn yet or cannot be read."""
    from . import miner  # deferred: miner imports this module

    try:
        text = miner._first_user_text(path)  # noqa: SLF001 -- the miner's own test
    except Exception:  # noqa: BLE001 -- undecided, asked again next sweep
        return None
    if not text.strip():
        return None
    return miner._is_self_prompt(text)  # noqa: SLF001


def _first_timestamp(path: Path) -> str | None:
    """The first row timestamp in *path* (the first few rows only)."""
    try:
        with path.open("rb") as fh:
            for count, raw in enumerate(fh):
                if count > 50:
                    return None
                if b'"timestamp"' not in raw:
                    continue
                try:
                    row = json.loads(raw)
                except Exception:  # noqa: BLE001 -- S-248 fix round: a pathological row is skipped
                    continue
                if isinstance(row, dict):
                    stamp = _row_time(row)
                    if stamp is not None:
                        return stamp
    except OSError:
        return None
    return None


def _scan(path: Path, offset: int, scan: rule_evidence.Scan) -> tuple[list[tuple[str, str, str | None]], int]:
    """The loads in *path* after byte *offset*, in complete lines only, and
    the offset after the last complete line. A torn last line is left for
    the next sweep."""
    loads: list[tuple[str, str, str | None]] = []
    with path.open("rb") as fh:
        position = min(offset, scan.offset)
        fh.seek(position)
        for raw in fh:
            if not raw.endswith(b"\n"):
                break
            position += len(raw)
            try:
                row = json.loads(raw)
                found = load_of(row)
                stamp = _row_time(row)
                if found is not None and position > offset:
                    loads.append((found[0], found[1], stamp))
                if position > scan.offset:
                    scan.observe(row, stamp, skill=found is not None)
            except Exception:  # noqa: BLE001 -- malformed or too deep, never retry a bad row
                if position > scan.offset:
                    scan.bad_rows += 1
    scan.position = position
    return loads, position


def _entry(value: object) -> dict:
    """One file's record in the state, or ``{}`` when the cache holds
    something else there (damage): that file is read again from the start,
    and its ``skills`` list is kept only when it is a list of names."""
    if not isinstance(value, dict):
        return {}
    entry = dict(value)
    skills = entry.get("skills")
    if skills is not None and not (
        isinstance(skills, list) and all(isinstance(name, str) for name in skills)
    ):
        entry.pop("skills", None)
    try:
        offset = int(entry.get("offset", 0) or 0)
    except (TypeError, ValueError):
        offset = 0
    entry["offset"] = max(offset, 0)
    return entry


def sweep(
    home: Path | str,
    *,
    root: Path | None = None,
    cache_dir: Path | None = None,
    skip: Iterable[str] | None = None,
    now: datetime | None = None,
) -> SweepResult:
    """Read every transcript's new lines and spool one ``skill-load`` event
    per skill per file (module docstring). *root* defaults to the miner's
    transcripts directory, *skip* to ``miner.skip_sessions``. A file whose
    events could not all be spooled keeps its old offset, so the next sweep
    reads it again. Writes only the spool and the local caches."""
    from . import miner  # deferred: miner imports this module

    home = Path(home)
    root = Path(root) if root is not None else miner.transcripts_root(home)
    cache = Path(cache_dir) if cache_dir is not None else _default_cache(home)
    skipped = frozenset(skip) if skip is not None else miner.skip_sessions(home)
    now = now or datetime.now(timezone.utc)
    result = SweepResult()
    state = read_state(cache)
    first = not state
    result.first_sweep = first
    files: dict[str, dict] = dict(state.get("files") or {}) if not first else {}
    if not root.is_dir():
        if first:
            return result  # nothing to observe and nothing recorded yet
        state["last_sweep_at"] = chrono.now_iso(now)
        _save_state(cache, state)
        result.observed_since = state.get("observed_since")
        return result

    try:
        offsets = rule_evidence.offsets(cache)
    except (OSError, sqlite3.Error):
        # Keep the skill stream running even if its sibling cache is unavailable.
        result.evidence_unavailable = True
        offsets = {}
    scans: dict[str, rule_evidence.Scan] = {}
    excluded = set(skipped)
    found = _transcript_files(root)
    present = {str(path) for path, _session, _sub in found}
    earliest: str | None = None
    names: set[str] = set()
    for path, session, subagent in found:
        if session in skipped or not _SESSION_RE.match(session):
            continue
        key = str(path)
        entry = _entry(files.get(key))
        try:
            size = path.stat().st_size
        except OSError:
            result.unreadable += 1
            continue
        offset = int(entry.get("offset", 0))
        if size < offset:  # rewritten or truncated: read it again
            offset = 0
        if first:
            stamp = _first_timestamp(path)
            if stamp is not None and (earliest is None or stamp < earliest):
                earliest = stamp
        source = rule_evidence.source_key(path)
        previous = offsets.get(source, 0)
        if entry.get("self") and size == offset and source not in offsets:
            continue
        if result.evidence_unavailable:
            previous = offset
        if size == offset == previous and (source in offsets or result.evidence_unavailable):
            continue
        if "self" not in entry or entry.get("self") is None:
            owner = root / path.relative_to(root).parts[0] / f"{session}.jsonl" if subagent else path
            known = _entry(files.get(str(owner))).get("self") if subagent else None
            entry["self"] = known if known is not None else _is_self_session(owner)
        if entry.get("self"):
            excluded.add(session)
            result.skipped_self += 1
            entry["offset"] = size
            files[key] = entry
            continue
        try:
            scan = rule_evidence.Scan(session, previous if previous <= size else 0)
            loads, position = _scan(path, offset, scan)
        except OSError:
            result.unreadable += 1
            continue
        scans[source] = scan
        result.bad_rows += scan.bad_rows
        result.inventories += int(scan.first_load is not None)
        result.files_read += 1
        emitted = set(entry.get("skills") or [])
        ok = True
        for name, how, loaded_at in loads:
            if name in emitted:
                continue
            try:
                telemetry.spool_event(
                    EVENT_KIND, skill=name, session=session, loaded_at=loaded_at,
                    how=how, subagent=subagent,
                )
            except (telemetry.TelemetryError, OSError):
                result.spool_failures += 1
                ok = False
                break
            emitted.add(name)
            names.add(name)
            result.events += 1
        entry["skills"] = sorted(emitted)
        if ok:
            entry["offset"] = position
        files[key] = entry
    if not result.evidence_unavailable:
        try:
            result.evidence_rows, result.unobserved = rule_evidence.save(cache, scans, excluded)
        except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
            result.evidence_unavailable = True
    # A file that is gone cannot be read again; its entry goes too.
    files = {key: entry for key, entry in files.items() if key in present}
    if first:
        state = {"version": STATE_VERSION, "first_sweep_at": chrono.now_iso(now),
                 "observed_since": earliest or chrono.now_iso(now)}
    state["files"] = files
    state["last_sweep_at"] = chrono.now_iso(now)
    _save_state(cache, state)
    result.observed_since = state.get("observed_since")
    result.skills = sorted(names)
    return result


def nightly(home: Path | str, *, log: Callable[[str], None], no_push: bool = False) -> SweepResult | None:
    """The miner's step: one :func:`sweep`, then a telemetry flush when it
    spooled anything (the overseer and the steward read the tracked plane
    and flush nothing themselves). Never raises: a failure is one log line,
    and mining goes on."""
    try:
        result = sweep(home)
    except Exception as exc:  # noqa: BLE001 -- an observation never stops a mine
        # The type only: an exception's text can carry a path or a
        # transcript's words, and the miner's log carries neither.
        log(f"skill loads: sweep failed ({type(exc).__name__}); the next run tries again")
        return None
    log(
        f"skill loads: {result.events} new load(s) from {result.files_read} transcript file(s)"
        + f", {result.evidence_rows} lesson/session row(s), {result.inventories} file(s) with instructions"
        + f", {result.bad_rows} malformed row(s), {result.unobserved} session(s) not observed"
        + (", rule evidence cache unavailable" if result.evidence_unavailable else "")
        + (f", {result.skipped_self} self-learn session file(s) skipped" if result.skipped_self else "")
        + (f", {result.unreadable} unreadable" if result.unreadable else "")
        + (f", {result.spool_failures} not spooled (read again next run)" if result.spool_failures else "")
        + (f"; first sweep, observed since {result.observed_since}" if result.first_sweep else "")
    )
    if result.events:
        try:
            report = telemetry.flush(home, push=not no_push)
        except Exception as exc:  # noqa: BLE001 -- the events stay spooled for the next flush
            log(f"skill loads: telemetry flush failed ({type(exc).__name__}); the events stay spooled")
        else:
            log(f"skill loads: {report.summary()}")
    return result


# ------------------------------------------------------------ reading


def _load_events(events: Iterable[Mapping[str, Any]]) -> list[dict]:
    """The well-formed ``skill-load`` events, each with ``at`` (when it
    loaded: ``loaded_at``, else the event's own time)."""
    out: list[dict] = []
    for event in events:
        if event.get("kind") != EVENT_KIND:
            continue
        skill, session = event.get("skill"), event.get("session")
        if not isinstance(skill, str) or not isinstance(session, str) or not session:
            continue
        at = event.get("loaded_at") if isinstance(event.get("loaded_at"), str) else event.get("ts")
        out.append({"skill": skill, "session": session, "at": at if isinstance(at, str) else None})
    return out


def swept_sessions(cache_dir: Path) -> set[str]:
    """Every session whose transcript this machine's sweeps have read (and
    that still exists), from the cache file."""
    sessions: set[str] = set()
    for key in (read_state(cache_dir).get("files") or {}):
        path = Path(key)
        if path.parent.name == "subagents" or "subagents" in path.parts:
            parts = path.parts
            try:
                sessions.add(parts[parts.index("subagents") - 1])
            except (ValueError, IndexError):
                continue
        else:
            sessions.add(path.stem)
    return sessions


def _placed_by_skill(home: Path) -> dict[str, int]:
    """Count live routes by the skill whose files receive the lesson."""
    from . import domain  # deferred: same-family reuse
    from .ledger import discover_buckets
    from .records import Record, RecordError

    placed: dict[str, int] = {}
    for bucket in discover_buckets(home):
        for path in (bucket.path / "resolved").glob("lrn-*.md"):
            try:
                record = Record.from_path(path)
            except (RecordError, OSError, UnicodeDecodeError, ValueError):
                continue
            if not domain.is_canon_live(record):
                continue
            routing = record.routing or {}
            destination = routing.get("destination")
            if destination == "new-skill":
                name = routing.get("new_skill")
            elif bucket.scope == "skill" and destination in ("skill-md", "reference"):
                name = bucket.name
            else:
                continue
            if isinstance(name, str) and name:
                placed[name] = placed.get(name, 0) + 1
    return placed


def _owners(home: Path) -> dict[str, str]:
    """``{skill: "self-learn" | "registered"}`` from ``owned-skills.yaml``;
    empty when it cannot be read."""
    try:
        from . import skill_registry

        registry = skill_registry.load(home)
    except Exception:  # noqa: BLE001 -- a report row never fails on the registry
        return {}
    out: dict[str, str] = {name: "self-learn" for name in registry.live()}
    for name in registry.registrations:
        if registry.is_registered(name) and name not in out:
            out[name] = "registered"
    return out


def _last_writes(home: Path) -> dict[str, str]:
    """``{skill: when its text was last written}`` from ``owned-skills.yaml``
    (S-252), for the skills self-learn wrote or has registered; empty when
    the registry cannot be read. A skill self-learn does not own has no
    write on record."""
    try:
        from . import skill_registry

        registry = skill_registry.load(home)
    except Exception:  # noqa: BLE001 -- a report row never fails on the registry
        return {}
    out: dict[str, str] = {}
    for rows in (registry.registrations, registry.skills):
        for name, row in rows.items():
            at = (row.get("last_write") or {}).get("at") if isinstance(row, dict) else None
            if isinstance(at, str):
                out[name] = at
    return out


def _day(stamp: str | None) -> date | None:
    parsed = chrono.to_dt(stamp)
    return parsed.astimezone(timezone.utc).date() if parsed is not None else None


def section(
    home: Path | str,
    *,
    today: date,
    events: Iterable[Mapping[str, Any]],
    flush_state: str = "not-attempted",
    cache_dir: Path | None = None,
    window_days: int = WINDOW_DAYS,
) -> dict:
    """The ``skill_loads`` block of ``report --json``: for each skill that
    lessons compile into, how many sessions loaded the skill in the last
    *window_days* (or over the days observed, when fewer), how many ever,
    and when it was last loaded. ``state`` is ``not-observed`` when no
    sweep has run here and no load is on file: every load count is then
    ``None``, never 0."""
    home = Path(home)
    cache = Path(cache_dir) if cache_dir is not None else _default_cache(home)
    state = read_state(cache)
    loads = _load_events(events)
    starts = [s for s in [state.get("observed_since"), *(e["at"] for e in loads)] if isinstance(s, str)]
    observation_start = min(starts) if starts else None
    start_day = _day(observation_start)
    observed_days = chrono.calendar_days(start_day, today) if start_day is not None else None
    effective = min(window_days, max(observed_days, 0)) if observed_days is not None else None
    window_start = today - timedelta(days=window_days)

    writes = _last_writes(home)
    by_skill: dict[str, dict[str, Any]] = {}
    for event in loads:
        row = by_skill.setdefault(
            event["skill"], {"all": set(), "window": set(), "last": None, "since_write": set()})
        row["all"].add(event["session"])
        written = writes.get(event["skill"])
        if written is not None and event["at"] is not None and event["at"] >= written:
            row["since_write"].add(event["session"])
        day = _day(event["at"])
        if day is not None and day >= window_start:
            row["window"].add(event["session"])
        if event["at"] is not None and (row["last"] is None or event["at"] > row["last"]):
            row["last"] = event["at"]

    observed = observation_start is not None
    owners = _owners(home)
    rows: list[dict] = []
    for skill, placed in sorted(_placed_by_skill(home).items()):
        if placed <= 0:
            continue
        seen = by_skill.get(skill)
        written = writes.get(skill)
        written_day = _day(written)
        since_days = chrono.calendar_days(written_day, today) if written_day is not None else None
        rows.append(
            {
                "skill": skill,
                "placed": placed,
                "owner": owners.get(skill),
                "sessions_window": (len(seen["window"]) if seen else 0) if observed else None,
                "sessions_all_time": (len(seen["all"]) if seen else 0) if observed else None,
                "last_loaded": (seen["last"] if seen else None) if observed else None,
                # S-252: when self-learn or a person last wrote the skill's text
                # (description included), and what has loaded it since. A text
                # written less than a full window ago has not had its trial yet.
                "text_last_written": written,
                "days_since_text_written": since_days,
                "sessions_since_text_written": (
                    (len(seen["since_write"]) if seen else 0)
                    if observed and written is not None else None
                ),
                "settling": bool(since_days is not None and since_days < window_days),
            }
        )
    rows.sort(key=lambda r: (r["sessions_window"] or 0, -r["placed"], r["skill"]))
    return {
        "state": "ok" if observed else "not-observed",
        "observation_start": observation_start,
        "first_sweep_at": state.get("first_sweep_at"),
        "last_sweep_at": state.get("last_sweep_at"),
        "observed_days": observed_days,
        "window_days": window_days,
        "effective_window_days": effective,
        "flush_state": flush_state,
        "skills": rows,
    }


def render_lines(block: Mapping[str, Any] | None) -> list[str]:
    """``self-learn report``'s text for :func:`section`'s block."""
    if not isinstance(block, Mapping):
        return []
    rows = block.get("skills") or []
    window = block.get("window_days")
    lines = ["", f"Skill loads (sessions that loaded each skill holding placed lessons, {window}d window):"]
    if block.get("state") != "ok":
        lines.append(
            "  NOT OBSERVED YET -- no sweep of the transcripts has run on this machine and no "
            "skill-load event is on file; the nightly mine starts it. Every load count below is "
            "ABSENT, never zero."
        )
    else:
        start = str(block.get("observation_start"))[:10]
        last = block.get("last_sweep_at")
        lines.append(
            f"  observed since {start} (this machine's transcripts"
            + (f"; last read {str(last)[:10]})" if last else "; no sweep on this machine)")
        )
        effective = block.get("effective_window_days")
        if isinstance(effective, int) and isinstance(window, int) and effective < window:
            lines.append(f"  observed for only {effective} day(s): the window counts cover those days only")
    if block.get("flush_state") not in (None, "ok"):
        lines.append(f"  flush_state: {block.get('flush_state')} -- the counts below are a LOWER BOUND")
    if not rows:
        lines.append("  no lessons are placed in skills")
    for row in rows:
        owner = {"self-learn": ", self-learn's", "registered": ", registered"}.get(str(row.get("owner")), "")
        if row.get("sessions_window") is None:
            loads = "loads: ABSENT (not observed)"
        elif row.get("last_loaded") is None:
            loads = f"0 sessions/{window}d, not loaded since {str(block.get('observation_start'))[:10]}"
        else:
            loads = (
                f"{row['sessions_window']} session(s)/{window}d, "
                f"{row['sessions_all_time']} ever, last loaded {str(row['last_loaded'])[:10]}"
            )
        if row.get("text_last_written") and row.get("sessions_window") is not None:
            # S-252: a recent rewrite is still on trial
            loads += (
                f"; text written {str(row['text_last_written'])[:10]}, "
                f"{row.get('sessions_since_text_written') or 0} session(s) since"
                + (" (on trial: a full window has not passed)" if row.get("settling") else "")
            )
        lines.append(f"  {row['skill']}{owner}: {row['placed']} placed -- {loads}")
    return lines


# ------------------------------------------------------------ the fire join


def fire_session(event: Mapping[str, Any]) -> str | None:
    """The session a ``fire`` event's ``origin`` names, or ``None`` when the
    origin is not a transcript position (``transcript:<session>#L<n>``, or
    ``transcript:<session>/subagents/<file>#L<n>``: the subagent's PARENT
    session, the key a ``skill-load`` event carries too)."""
    origin = event.get("origin")
    if not isinstance(origin, str):
        return None
    match = _ORIGIN_RE.match(origin.strip())
    return match.group(1) if match else None


def fire_skill_join(
    events: Iterable[Mapping[str, Any]],
    always_loaded: Iterable[str],
    successors: Mapping[str, str],
    *,
    since: str,
    observed_sessions: set[str],
    limit: int = 8,
) -> dict:
    """For each always-loaded line with a ``fire`` since *since*: the
    sessions it fired in, how many of those this observation covers, and
    for each skill loaded in at least one of them, in how many.

    A fire on a replaced lesson counts for each lesson after it in the
    replacement chain (*successors*: old id -> new id), as the no-fire row
    credits it. ``unjoinable_fires`` counts fires in the window whose
    origin names no transcript session. *observed_sessions* is every
    session whose transcript a sweep read, plus every session with a load
    on file: a fired session outside it is counted in ``not_observed``,
    never as "no skill loaded"."""
    wanted = set(always_loaded)
    events = list(events)
    loads: dict[str, set[str]] = {}
    for event in _load_events(events):
        loads.setdefault(event["session"], set()).add(event["skill"])
    observed = set(observed_sessions) | set(loads)

    fired: dict[str, set[str]] = {}
    unjoinable = 0
    for event in events:
        if event.get("kind") != "fire" or not isinstance(event.get("record"), str):
            continue
        if str(event.get("ts", "")) < since:
            continue
        session = fire_session(event)
        if session is None:
            unjoinable += 1
            continue
        record = str(event["record"])
        chain, seen = [record], {record}
        while (nxt := successors.get(chain[-1])) is not None and nxt not in seen:
            chain.append(nxt)
            seen.add(nxt)
        for rid in chain:
            if rid in wanted:
                fired.setdefault(rid, set()).add(session)

    rows: list[dict] = []
    for rid, sessions in sorted(fired.items()):
        covered = sessions & observed
        counts: dict[str, int] = {}
        for session in covered:
            for skill in loads.get(session, ()):
                counts[skill] = counts.get(skill, 0) + 1
        ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        rows.append(
            {
                "record": rid,
                "fired_sessions": len(sessions),
                "observed_sessions": len(covered),
                "not_observed": len(sessions) - len(covered),
                "sessions_with_no_skill_load": sum(1 for s in covered if not loads.get(s)),
                "skills": [{"skill": skill, "sessions": n} for skill, n in ranked[:limit]],
                "more_skills": max(len(ranked) - limit, 0),
            }
        )
    rows.sort(key=lambda r: (-r["fired_sessions"], r["record"]))
    return {"rows": rows, "unjoinable_fires": unjoinable}


def _iso_days_ago(days: int, now: datetime | None = None) -> str:
    return chrono.now_iso((now or datetime.now(timezone.utc)) - timedelta(days=days))


def window_since(days: int = WINDOW_DAYS, now: datetime | None = None) -> str:
    """The ISO time *days* ago, the lower bound a fire's ``ts`` is compared to."""
    return _iso_days_ago(days, now)

