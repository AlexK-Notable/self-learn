"""The session engine: one read per part, with a follow-up for missed pages (new-miner plan §1, §3;
unit R2).

``miner.run`` owns the run: its lock, the cursors, the sweeps, the ledger
lock and the landing commit. When ``miner.engine`` is ``session`` it hands
each slice ``walk()`` returned to this module, which

1. **plans** it (:func:`plan_session`): the judged range (the slice cut at
   its halt point), the session filters, the rule-situation flags, the
   spine and the session's three tools;
2. **calls** every planned session (:func:`call_sessions`): the first alone
   (it sweeps orphans once and writes the shared prefix to the prompt
   cache), the rest ``parallel`` at once, a ``transient`` failure retried
   once, and no call started once the runaway guard trips;
3. **checks** each final message (:func:`check_session`) into
   ``miner-output/1``.

``miner.py`` saves each checked output as a waiting answer
(``mining.waiting``) and lands it; this module never writes the ledger. The one seam call is ``miner.py``'s (the census of
``tests/test_invocation.py``), passed in as ``call``.

Everything a run writes here is in the cache, under
``<cache>/miner/runs/<run_id>/`` (:class:`RunFolder`), mode 0600: it holds
redacted transcript text. The newest :data:`KEEP_RUNS` run folders are kept,
and as many of the seam's transcript copies of the ``miner-session``
surface (``<cache>/sessions/miner-session/<run_id>/``), which the seam
itself never prunes.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import shutil
import threading
import time
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Container, Mapping, Sequence

from .. import invocation, job_days, lesson_writing, provenance, refs, settings, usage, worker
from ..invocation import failure_class
from ..primitives import fsops
from ..records import Record
from . import check as check_mod
from . import contract, flags as flags_mod, spine as spine_mod, tools as tools_mod
from .spine import Session, Spine, SpineFlag

__all__ = [
    "HEAVY_CALL_USD",
    "KEEP_RUNS",
    "SURFACE",
    "CallRecord",
    "EngineError",
    "EngineSettings",
    "Failures",
    "Plan",
    "PageReview",
    "findings",
    "RunFolder",
    "SessionResult",
    "call_sessions",
    "read_sessions",
    "check_session",
    "flag_body",
    "plan_session",
    "prune_runs",
    "prune_session_copies",
    "run_record",
    "save_plan",
    "save_result",
    "session_spec",
    "shared_instructions",
    "spine_flags",
]

SURFACE = "miner-session"
#: What one call is assumed to cost while it runs (old spec §8.2's heavy
#: call, rounded up), and what a call that reports no cost counts as.
HEAVY_CALL_USD = 0.60
#: Run folders, and transcript-copy groups of the surface, kept.
KEEP_RUNS = 30
#: ``miner.parallel`` is used within these bounds, ``miner.spine_tokens``
#: from this floor (the registry refuses only values <= 0).
PARALLEL_MAX = 8
SPINE_TOKENS_MIN = 2_000

_METHOD = "miner-method.md"
_VERSION_RE = re.compile(r"<!--\s*method-version:\s*(\S+?)\s*-->")
#: S-155: the method's unfinished-work section, sent only while
#: ``miner.tasks_enabled`` is on.
_TASKS_BLOCK_RE = re.compile(r"\n*<!-- tasks:begin -->.*?<!-- tasks:end -->\n*", re.S)
_TASKS_MARKER_RE = re.compile(r"<!-- tasks:(?:begin|end) -->\n?")
_SCHEMA_LINE = f"=== OUTPUT SCHEMA ({contract.MODEL_CONTRACT}) ==="


class EngineError(RuntimeError):
    """The engine cannot run at all (its method file is missing)."""


# ---------------------------------------------------------------- settings


@dataclass(frozen=True)
class EngineSettings:
    parallel: int = 4
    spine_tokens: int = spine_mod.DEFAULT_SPINE_TOKENS
    max_sessions: int = 30
    max_usd: float = 8.0
    read_tokens: int = 250_000

    @classmethod
    def resolve(cls, home: Path | str) -> "EngineSettings":
        """The run's settings, read once (``miner.parallel`` clamped to
        1..8, ``miner.spine_tokens`` to at least 2,000)."""
        return cls(
            parallel=min(PARALLEL_MAX, max(1, settings.resolve_int(home, "miner.parallel"))),
            spine_tokens=max(SPINE_TOKENS_MIN, settings.resolve_int(home, "miner.spine_tokens")),
            read_tokens=settings.resolve_int(home, "miner.read_tokens"),
            max_sessions=max(1, settings.resolve_int(home, "miner.max_sessions_per_run")),
            max_usd=settings.resolve_float(home, "miner.max_run_usd"),
        )


# ---------------------------------------------------- shared instructions


def shared_instructions(tasks: bool = True) -> tuple[str, str]:
    """``(text, method version)``: the part of every call's system prompt
    that is the same bytes for the whole run (plan §3.4) -- the method, the
    lesson-writing passage inlined between its markers (S-84), and the
    output schema. Read from the files each run, so it cannot drift.
    ``tasks`` (S-155): with it off, the method's unfinished-work section
    and the schema's ``tasks`` list are left out."""
    path = worker.package_skill_refs() / _METHOD
    if not path.is_file():
        raise EngineError(f"the session miner's method is missing ({_METHOD})")
    method = path.read_text(encoding="utf-8")
    m = _VERSION_RE.search(method)
    version = m.group(1) if m else "unversioned"
    method = _TASKS_MARKER_RE.sub("", method) if tasks else _TASKS_BLOCK_RE.sub("\n\n", method)
    schema = json.dumps(contract.model_output_json_schema(tasks=tasks), indent=1, sort_keys=True)
    text = (
        method.rstrip("\n")
        + "\n\n"
        + lesson_writing.inlined()
        + "\n\n"
        + _SCHEMA_LINE
        + "\n"
        + schema
        + "\n"
    )
    return text, version


# --------------------------------------------------------------- run folder


class RunFolder:
    """``<miner dir>/runs/<run_id>/``: the run record, the shared
    instructions, and per session its plan, raw final message, checked
    output and call record. Every file mode 0600 (redacted transcript
    text), written whole (``fsops.private_write``)."""

    def __init__(self, miner_dir: Path, run_id: str) -> None:
        self.path = Path(miner_dir) / "runs" / run_id

    def put(self, rel: str, data: str) -> Path:
        target = self.path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        fsops.private_write(target, data)
        return target

    def put_json(self, rel: str, obj: Any) -> Path:
        return self.put(rel, json.dumps(obj, indent=1, sort_keys=True) + "\n")


def _prune_dirs(parent: Path, keep: int, *, spare: str | None = None) -> int:
    """Remove all but the ``keep`` newest folders under ``parent`` (by
    modification time, then name); ``spare`` is never removed."""
    if not parent.is_dir():
        return 0
    dirs = [d for d in parent.iterdir() if d.is_dir() and not d.is_symlink()]
    dirs.sort(key=lambda d: (d.stat().st_mtime, d.name), reverse=True)
    gone = 0
    for d in dirs[keep:]:
        if d.name == spare:
            continue
        shutil.rmtree(d, ignore_errors=True)
        gone += 1
    return gone


def prune_runs(miner_dir: Path, *, keep: int = KEEP_RUNS, current: str | None = None) -> int:
    """Keep the ``keep`` newest run folders, ``current`` always."""
    return _prune_dirs(Path(miner_dir) / "runs", keep, spare=current)


_SQLITE_SIDECARS = ("", "-journal", "-wal", "-shm")


def copy_sqlite(src: Path, dest_dir: Path) -> Path:
    """Copy a SQLite file and whichever of its journal, WAL and shared-memory
    files exist into ``dest_dir``; returns the copy's path (there whether or
    not ``src`` existed). A preview opens the copy, so a hot journal is
    rolled back there and the live file is never written."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    for suffix in _SQLITE_SIDECARS:
        f = src.with_name(src.name + suffix)
        if f.is_file():
            shutil.copyfile(f, dest.with_name(dest.name + suffix))
    return dest


def drop_copies(dest_dir: Path) -> None:
    """Remove a preview's copies (:func:`copy_sqlite`) once it is done."""
    shutil.rmtree(dest_dir, ignore_errors=True)


def prune_session_copies(sessions_dir: Path, *, keep: int = KEEP_RUNS) -> int:
    """Keep the ``keep`` newest groups of the surface's transcript copies
    (``<cache>/sessions/miner-session/<run_id>/``): the seam never prunes
    them, and a night makes one group of up to 30 sessions."""
    return _prune_dirs(Path(sessions_dir) / SURFACE, keep)


# ------------------------------------------------------- failing sessions

FAILURES_NAME = "session-failures.json"


class Failures:
    """``<miner dir>/session-failures.json``: per transcript file, how many
    runs in a row its session failed at one cursor (a failed call, bad
    output, a checker error; a landing never counts, fix round 4). Cache
    state, never the ledger's. It only orders a run's plans: a session that
    has failed is planned after those that have not, so it cannot starve
    newer ones. A count belongs to the cursor it was counted at: a moved
    cursor starts again from zero, and a saved answer clears it."""

    def __init__(self, path: Path, data: dict[str, dict]) -> None:
        self.path = path
        self.data = data

    @classmethod
    def load(cls, miner_dir: Path) -> "Failures":
        path = Path(miner_dir) / FAILURES_NAME
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        return cls(path, {k: v for k, v in data.items() if isinstance(v, dict)})

    def count(self, key: str, start: int) -> int:
        e = self.data.get(key)
        if not e or e.get("start") != start:
            return 0
        n = e.get("failures")
        return n if isinstance(n, int) and n > 0 else 0

    def failed(self, key: str, start: int) -> int:
        n = self.count(key, start) + 1
        self.data[key] = {"start": start, "failures": n}
        return n

    def cleared(self, key: str) -> None:
        self.data.pop(key, None)

    def save(self) -> None:
        keep = {k: v for k, v in sorted(self.data.items()) if Path(k).is_file()}
        fsops.private_write(self.path, json.dumps(keep, indent=1, sort_keys=True) + "\n")


# -------------------------------------------------------------------- plans


def flag_body(record: Record) -> str:
    """A flagged rule as the spine shows it: ``Trigger: … — Instruction:
    …`` for a behavior record, ``Fact: …`` (and ``— Context: …``) for a
    knowledge one."""
    from ..index.store import _sections  # pyright: ignore[reportPrivateUsage]

    sections = _sections(record.body)
    names = ("Trigger", "Instruction") if record.type == "behavior" else ("Fact", "Context")
    return " — ".join(f"{n}: {sections[n]}" for n in names if sections.get(n))


def spine_flags(result: flags_mod.FlagResult, records: Mapping[str, tuple[Any, Record]]) -> tuple[SpineFlag, ...]:
    """R1b's :class:`flags.FlagResult` as R1a's :class:`SpineFlag`: the
    record's scope, the stretch it matched (``after_turn``), how it matched
    (``lexical+meaning`` when a cosine was computed, else ``lexical``) and
    the rule's text. A flag whose record is gone is left out."""
    out: list[SpineFlag] = []
    for f in result.flags:
        found = records.get(f.record)
        if found is None:
            continue
        record = found[1]
        out.append(
            SpineFlag(
                record=f.record,
                scope=record.scope,
                turn=f.after_turn,
                basis="lexical+meaning" if f.cosine is not None else "lexical",
                body=flag_body(record),
            )
        )
    return tuple(out)


@dataclass(frozen=True)
class PageReview:
    """What an incomplete part still owes. A later part already saved
    across the gap can extend through without changing any page number."""

    first: int
    last: int
    through: int
    pages: dict[int, tuple[int, ...]]
    previous: str
    nights: int
    night: str
    fingerprint: str

    def snapshot(self) -> dict:
        return dataclasses.asdict(self)

    @staticmethod
    def prefix(lines: Sequence[str], end: int) -> str:
        return hashlib.sha256("\n".join(lines[:end]).encode("utf-8")).hexdigest()

    @classmethod
    def restore(cls, row: dict, lines: Sequence[str], first: int, last: int) -> PageReview | None:
        """A changed transcript or damaged hint calls for a fresh read."""
        try:
            lo, hi, end = row["first"], row["last"], row["through"]
            if not all(type(v) is int for v in (lo, hi, end)):
                return None
            if not (first <= lo <= hi <= end <= last and row["fingerprint"] == cls.prefix(lines, end)):
                return None
            pages = {int(k): tuple(ns) for k, ns in row["pages"].items()}
            if (not pages or any(k < 0 or not ns or any(type(n) is not int or n < 1 for n in ns)
                                 for k, ns in pages.items()) or not isinstance(row["previous"], str)
                    or type(row["nights"]) is not int or row["nights"] < 1 or not isinstance(row["night"], str)):
                return None
            return cls(lo, hi, end, pages, row["previous"], row["nights"], row["night"], row["fingerprint"])
        except (KeyError, ValueError, AttributeError, TypeError):
            return None


@dataclass
class Plan:
    """One slice, planned. ``skip`` is set for a session that is not
    called (one of ``contract.SKIP_REASONS``); otherwise ``spine`` and
    ``toolset`` are."""

    session_id: str
    path: Path
    file: str
    skip: str | None = None
    spine: Spine | None = None
    toolset: invocation.McpToolset | None = None
    flag_mode: str | None = None
    flag_note: str | None = None
    # session_id is the run-folder key. The spine always holds the true
    # transcript id, even for a second part or a follow-up.
    reader: tools_mod.SessionTools | None = None
    required: dict[int, tuple[int, ...]] = field(default_factory=dict)
    read_tokens: int = 0
    request: str = field(default_factory=usage.new_request)
    attempt: int = 1
    retry_of: str | None = None
    review: PageReview | None = None
    parts: list[Plan] = field(default_factory=list)

    @property
    def page_tokens(self) -> int:
        assert self.spine is not None
        return self.read_tokens - self.spine.tokens_est

    def missing(self) -> dict[int, tuple[int, ...]]:
        if self.reader is None:
            return {}
        opened = self.reader.opened
        return {k: left for k, pages in self.required.items()
                if (left := tuple(n for n in pages if (k, n) not in opened))}


def _first_cwd(entries: Sequence[dict[str, Any] | None]) -> str | None:
    for e in entries:
        if e is not None and isinstance(e.get("cwd"), str) and e["cwd"]:
            return e["cwd"]
    return None


class IncompleteProvenance(Exception):
    """Sender evidence needed to judge a transcript was unavailable."""


def plan_session(
    path: Path,
    start_line: int,
    n_lines: int,
    end: int | None,
    *,
    home: Path,
    sent: provenance.SentIndex,
    judged_uuids: Container[str],
    spine_tokens: int,
    index: Any,
    records: Mapping[str, tuple[Any, Record]],
    provider: Any = None,
    index_file: Path | None = None,
    read_tokens: int = 250_000,
    max_parts: int = 30,
    continuing: bool = False,
    page_reviews: Sequence[PageReview] = (),
) -> Plan:
    """Plan one ``miner.SessionSlice`` (``start_line``, ``len(lines)``),
    cut at ``end`` = ``miner.halt_point(s).end`` (relative to the slice's
    lines; None when not cut). ``index`` is the run's open lesson index
    (None when it could not be built: no flags), ``records`` the ledger's
    records (``tools.load_records``)."""
    session = spine_mod.read_session(path)
    plan = Plan(session_id=session.session_id, path=path, file=session.file)
    judged = spine_mod.judged_range(start_line, n_lines, end)
    if judged is None:
        plan.skip = "halted"
        return plan
    first, last = judged
    last = min(last, len(session.lines))
    if first > last:
        plan.skip = "nothing-new"
        return plan
    if not sent.complete and any(entry and refs.needs_sender_retry(entry, sent)
                                 for entry in session.entries[:last]):
        raise IncompleteProvenance()
    reviews = [r for r in page_reviews if r.through <= last
               and r.fingerprint == PageReview.prefix(session.lines, r.through)]
    if reviews:
        # Keep the old end and page boundaries even if new work arrived
        # or the read size changed. A preceding failed part goes first.
        if first < reviews[0].first:
            last = reviews[0].first - 1
        else:
            last = reviews[-1].through
            continuing = True
    reason = spine_mod.skip_reason(session, first, last, judged_uuids=judged_uuids, sent=sent)
    # A prefix before the first typed turn can still owe a read or precede one.
    if reason is not None and not reviews and not (continuing and reason == "nothing-new"):
        plan.skip = reason
        return plan
    flags, plan.flag_mode, plan.flag_note = _flags(session, first, last, home, sent, index, records, provider)

    def part(lo: int, hi: int) -> Plan:
        # Flags for later stretches cannot appear before their turn.
        turns = contract.typed_turn_lines(session.entries[:hi], sent=sent)
        start_turn = contract.turn_of(turns, lo)
        sp = spine_mod.build_spine(
            session, lo, hi, sent=sent, judged_uuids=judged_uuids, spine_tokens=spine_tokens,
            flags=[f for f in flags if start_turn <= f.turn <= len(turns)],
            continuing=continuing or lo > first,
        )
        reader = tools_mod.SessionTools(
            session.path, {sid: session.subagent_dir / f"agent-{sid}.jsonl" for sid in sp.subagents},
            hi, home, sent=sent, end_ts=sp.end_ts, index_file=index_file,
            **({} if provider is None else {"provider": provider}),
        )
        reader.prepare(session.entries[:hi], sp.typed_lines, lo)
        required = {}
        for turn in sp.required:
            pages = reader.pages(turn)
            # In a continued stretch the old pages stay available as context.
            numbers = tuple(n for n, page in enumerate(pages, 1)
                            if any(int(m) >= lo for m in re.findall(r"^L(\d+) ", page, re.M)))
            if numbers:
                required[turn] = numbers
        if any(ns[0] > 1 for ns in required.values()):
            sp = _instructions(sp, required)
        size = _read_size(sp, reader, required)
        key = session.session_id + (f"~L{lo}" if lo != first else "")
        return dataclasses.replace(plan, session_id=key, spine=sp, reader=reader, required=required,
                                   read_tokens=size, toolset=reader.toolset(),
                                   request=usage.new_request())

    if reviews and first == reviews[0].first:
        resumed: list[Plan] = []
        cursor = first
        for review in reviews[:max_parts]:
            if review.first != cursor:
                break
            p = part(review.first, review.last)
            assert p.reader is not None and p.spine is not None
            if any(turn > len(p.spine.typed_lines) or max(ns) > len(p.reader.pages(turn))
                   for turn, ns in review.pages.items()):
                break
            p.review = review
            p.required = review.pages
            p.spine = _instructions(p.spine, p.required, previous=review.previous, resume=True)
            p.read_tokens = _read_size(p.spine, p.reader, p.required)
            resumed.append(p)
            cursor = review.through + 1
        if resumed:
            resumed[0].parts = resumed[1:]
            return resumed[0]

    whole = part(first, last)
    usage.limit("miner.read_tokens", whole.read_tokens, item=session.session_id, value=read_tokens,
                reached=whole.read_tokens > read_tokens, home=home)
    pending = [whole]
    ready: list[Plan] = []
    while pending and len(ready) < max_parts:
        current = pending.pop()
        sp = current.spine
        assert sp is not None
        lo, hi = sp.first_line, sp.last_line
        # The last part repeats the full outline, including all typed
        # history. Don't multiply that cost if it already fills the read.
        if sp.tokens_est < read_tokens < current.read_tokens:
            for cut in _cuts(current):
                left, right = part(lo, cut - 1), part(cut, hi)
                # The repeated outline cannot shrink on the right. Measure
                # the saving on the pages that can actually be divided.
                if (max(left.read_tokens, right.read_tokens) <= read_tokens or
                        max(left.page_tokens, right.page_tokens) * 10 <= current.page_tokens * 9):
                    pending.extend([right, left])
                    break
            else:
                ready.append(current)
            continue
        ready.append(current)
    ready[0].parts = ready[1:]
    return ready[0]


def _cuts(plan: Plan):
    """Try a turn boundary, then a message boundary in the heaviest turn."""
    sp, reader = plan.spine, plan.reader
    assert sp is not None and reader is not None
    work = [n for n in range(sp.first_line, sp.last_line + 1) if (e := sp.session.entries[n - 1])
            and e.get("type") == "assistant"
            and any(b.get("type") in ("text", "tool_use") for b in refs._blocks(e))]
    earliest = min([*work, *(n for n in sp.typed_lines if n >= sp.first_line)], default=sp.last_line)
    turns = [n for n in sp.typed_lines if earliest < n <= sp.last_line]
    if turns:
        yield turns[(len(turns) - 1) // 2]
    if not plan.required:
        return
    turn = max(plan.required, key=lambda k: sum(len(reader.pages(k)[n - 1]) for n in plan.required[k]))
    messages = [n for n in work if sp.stretch_of(n) == turn]
    if len(messages) > 1:
        yield messages[len(messages) // 2]


def _read_size(sp: Spine, reader: tools_mod.SessionTools, required: Mapping[int, tuple[int, ...]]) -> int:
    return sp.tokens_est + sum(
        spine_mod.estimate_tokens(reader.pages(turn)[n - 1])
        for turn, numbers in required.items() for n in numbers
    )


def _instructions(sp: Spine, required: Mapping[int, tuple[int, ...]], *,
                  previous: str | None = None, resume: bool = False) -> Spine:
    pages = "; ".join(f"T{k} pages " + ",".join(map(str, ns)) for k, ns in required.items())
    text = sp.text
    if previous is not None:
        # Only generated headings start at column zero. A quoted instruction
        # in the session cannot add another turn to this follow-up.
        header, *body = text.splitlines()
        lines = [header, *body[:3]]
        turn = 0
        for line in body[3:]:
            if match := re.match(r"T(\d+) · L", line):
                turn = int(match[1])
            if turn in required and not line.startswith("Open only these pages before answering:"):
                lines.append(line)
        label = "Resuming an earlier night." if resume else "Follow-up."
        text = "\n".join(lines) + f"\n{label} Judge only these missed pages. Do not repeat earlier findings.\n"
        text += "\n".join(tools_mod.display(line) for line in previous.splitlines()) + "\n"
    text += f"Open only these pages before answering: {pages}.\n"
    return dataclasses.replace(sp, text=text, tokens_est=spine_mod.estimate_tokens(text), required=tuple(required),
                               only_turns=tuple(required) if previous is not None else None)


def _flags(
    session: Session,
    first: int,
    last: int,
    home: Path,
    sent: provenance.SentIndex,
    index: Any,
    records: Mapping[str, tuple[Any, Record]],
    provider: Any,
) -> tuple[tuple[SpineFlag, ...], str, str]:
    if settings.resolve_setting(home, settings.by_name("occasions.reader_enabled"))[0]:
        # Nothing is picked and nothing embedded: the reader judges every
        # lesson against this work (12 §15), and no moment is counted twice.
        return (), "reader", "the nightly reader checks lessons against this work"
    if index is None:
        return (), "unavailable", "the lesson index could not be built"
    entries = list(session.entries[:last])
    # only the stretches the judged lines reach: a flag on an already-mined
    # stretch could never carry a rule check (its situation must be judged)
    work = [s for s in tools_mod.stretches(entries, sent) if s.end_line >= first]
    cwd = _first_cwd(entries)
    kwargs: dict[str, Any] = {} if provider is None else {"provider": provider}
    result = flags_mod.flag_rules(
        index, work, cwd=Path(cwd) if cwd else Path("/nonexistent"), entries=entries, records=records, **kwargs
    )
    return spine_flags(result, records), result.mode, result.note


def session_spec(
    plan: Plan,
    k: int,
    *,
    home: Path,
    run_id: str,
    stage: Path,
    shared: Path,
    timeout: float,
    disallowed_tools: str,
    log: Callable[[str], None],
    model: str,
    sweep: bool = True,
) -> invocation.SessionSpec:
    """The ``SessionSpec`` of call ``k`` of a run (plan §3.4). Only call 0
    sweeps the seam's orphans, and with ``sweep`` False (a preview) none
    does: a preview changes nothing another run left."""
    assert plan.spine is not None and plan.toolset is not None
    return invocation.SessionSpec(
        surface=SURFACE,
        prompt=plan.spine.text,
        cwd=stage,
        timeout=timeout,
        containment=invocation.containment_for(
            SURFACE,
            allowed_tools=",".join(plan.toolset.qualified_names),
            disallowed_tools=disallowed_tools,
        ),
        log=log,
        label=f"session {plan.session_id[:8]}",
        ledger_home=home,
        extra_env=invocation.NO_AUTO_MEMORY_ENV,
        append_system_prompt_file=shared,
        exclude_dynamic_sections=True,
        transcript_group=run_id,
        model=model,
        mcp_toolset=plan.toolset,
        sidecar_key=f"{run_id}-{k}",
        skip_orphan_sweep=k != 0 or not sweep,
        usage=usage.Tag("mine.read-session", items=1, request=plan.request, attempt=plan.attempt),
    )


# -------------------------------------------------------------------- calls


@dataclass
class CallRecord:
    """What one session's call did, attempts included (the run folder's
    ``calls/<session>.json``; the seam's event logs rotate within a night,
    so this is the durable copy). ``stdout`` -- the final message -- is
    written to ``raw/``, never here."""

    session_id: str
    k: int
    started: bool = False
    ok: bool = False
    stdout: str = ""
    attempts: int = 0
    failure: str | None = None
    failure_class: str | None = None
    cost_usd: float | None = None
    turns: int | None = None
    claude_session_id: str | None = None
    usage_first_response: dict | None = None
    usage_session: dict | None = None
    charter_denials: int = 0
    duration_secs: float = 0.0
    transcript: dict | None = None
    attempt_log: list[dict] = field(default_factory=list)
    #: the models the replies named, every attempt's (`job_days.models`)
    assistant_models: tuple[str | None, ...] = ()

    @property
    def counted_usd(self) -> float:
        """Cost for the runaway guard: an unreported cost counts as a heavy
        call."""
        if self.cost_usd is None:
            return HEAVY_CALL_USD * max(1, self.attempts)
        missing = sum(attempt["cost_usd"] is None for attempt in self.attempt_log)
        return self.cost_usd + HEAVY_CALL_USD * missing

    def to_json(self) -> dict:
        return {
            "session": self.session_id,
            "k": self.k,
            "started": self.started,
            "ok": self.ok,
            "attempts": self.attempts,
            "failure": self.failure,
            "failure_class": self.failure_class,
            "cost_usd": self.cost_usd,
            "turns": self.turns,
            "claude_session_id": self.claude_session_id,
            "usage_first_response": self.usage_first_response,
            "usage_session": self.usage_session,
            "charter_denials": self.charter_denials,
            "duration_secs": self.duration_secs,
            "transcript": self.transcript,
            "attempt_log": self.attempt_log,
        }


def _attempt(outcome: Any) -> dict:
    denials = getattr(outcome, "denials", ()) or ()
    cost = getattr(outcome, "cost_usd", None)
    return {
        "ok": bool(getattr(outcome, "ok", False)),
        "failure": getattr(outcome, "failure", None),
        "failure_class": failure_class.outcome_class(outcome),
        "cost_usd": cost if isinstance(cost, (int, float)) else None,
        "turns": getattr(outcome, "turns", None),
        "session_id": getattr(outcome, "session_id", None),
        "charter_denials": sum(1 for d in denials if isinstance(d, dict) and d.get("source") == "charter"),
    }


def _one_call(
    plan: Plan, k: int, make_spec: Callable[[Plan, int], invocation.SessionSpec], call: Callable[[Any], Any]
) -> CallRecord:
    """One session's call, a ``transient`` failure retried once (it skips
    the orphan sweep: a sibling may be running by then)."""
    rec = CallRecord(session_id=plan.session_id, k=k, started=True)
    t0 = time.monotonic()
    spec = make_spec(plan, k)
    costs: list[float] = []
    outcome: Any = None
    reader = getattr(plan, "reader", None)
    followup = getattr(plan, "retry_of", None)
    for attempt in (1, 2):
        if reader and not followup:
            reader.opened.clear()
        before = set(reader.opened) if reader else set()
        outcome = call(spec)
        rec.attempts = attempt
        info = _attempt(outcome)
        if reader:
            info["opened"] = sorted(reader.opened - before)
            info["transcript"] = getattr(outcome, "transcript", None)
        rec.attempt_log.append(info)
        rec.assistant_models += tuple(getattr(outcome, "assistant_models", ()) or ())
        if info["cost_usd"] is not None:
            costs.append(float(info["cost_usd"]))
        if info["ok"] or info["failure_class"] != "transient" or attempt == 2 or followup:
            break
        spec = usage.again(dataclasses.replace(spec, skip_orphan_sweep=True))
    rec.ok = bool(getattr(outcome, "ok", False))
    rec.stdout = str(getattr(outcome, "stdout", "") or "") if rec.ok else ""
    rec.failure = getattr(outcome, "failure", None)
    rec.failure_class = failure_class.outcome_class(outcome)
    rec.cost_usd = round(sum(costs), 6) if costs else None
    rec.turns = getattr(outcome, "turns", None)
    rec.claude_session_id = getattr(outcome, "session_id", None)
    rec.usage_first_response = getattr(outcome, "usage_first_response", None)
    rec.usage_session = getattr(outcome, "usage_session", None)
    rec.charter_denials = sum(a["charter_denials"] for a in rec.attempt_log)
    transcript = getattr(outcome, "transcript", None)
    rec.transcript = transcript if isinstance(transcript, dict) else None
    rec.duration_secs = round(time.monotonic() - t0, 3)
    return rec


def _crashed(plan: Plan, k: int, exc: BaseException) -> CallRecord:
    """The record of a call that raised instead of returning an outcome: a
    failed ``call`` for that session alone (its cursor stays)."""
    return CallRecord(session_id=plan.session_id, k=k, started=True, ok=False,
                      failure=f"the call raised {type(exc).__name__}: {exc}"[:300], failure_class="unclassified")


def _guarded_call(
    plan: Plan, k: int, make_spec: Callable[[Plan, int], invocation.SessionSpec], call: Callable[[Any], Any]
) -> CallRecord:
    """:func:`_one_call`, an unexpected exception kept to its own session."""
    try:
        return _one_call(plan, k, make_spec, call)
    except Exception as exc:  # noqa: BLE001 -- one session's defect never fails the run
        return _crashed(plan, k, exc)


def call_sessions(
    plans: Sequence[Plan],
    *,
    make_spec: Callable[[Plan, int], invocation.SessionSpec],
    call: Callable[[Any], Any],
    parallel: int,
    max_usd: float,
    offset: int = 0,
) -> tuple[dict[str, CallRecord], bool]:
    """Call every plan (plan §3.5): the first alone, the rest through a pool
    of ``parallel``. Before each call starts, the runaway guard: no call
    starts once ``spent + in_flight × 0.60 >= max_usd``. Returns
    ``({session id: record}, stopped)``; a session not started has a record
    with ``started`` False and keeps its cursor."""
    out: dict[str, CallRecord] = {}
    queue = list(plans)
    spent = 0.0
    lock = threading.Lock()
    stopped = False

    def tripped(in_flight: int) -> bool:
        return spent + in_flight * HEAVY_CALL_USD >= max_usd

    k = offset
    if queue:
        first = queue.pop(0)
        if tripped(0):
            stopped = True
            out[first.session_id] = CallRecord(session_id=first.session_id, k=-1)
        else:
            rec = _guarded_call(first, k, make_spec, call)
            out[first.session_id] = rec
            spent += rec.counted_usd
        k += 1
    with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
        running: dict[Future[CallRecord], tuple[Plan, int]] = {}
        while queue or running:
            while queue and not stopped and len(running) < parallel:
                with lock:
                    if tripped(len(running)):
                        stopped = True
                        break
                plan = queue.pop(0)
                running[pool.submit(usage.carry(_guarded_call), plan, k, make_spec, call)] = (plan, k)
                k += 1
            if stopped:
                for plan in queue:
                    out[plan.session_id] = CallRecord(session_id=plan.session_id, k=-1)
                queue = []
            if not running:
                break
            done, _pending = wait(running, return_when=FIRST_COMPLETED)
            for fut in done:
                plan, kk = running.pop(fut)
                try:
                    rec = fut.result()
                except Exception as exc:  # noqa: BLE001 -- as `_guarded_call`, for what escapes it
                    rec = _crashed(plan, kk, exc)
                out[plan.session_id] = rec
                with lock:
                    spent += rec.counted_usd
    return out, stopped


def findings(checked: dict, records: Mapping[str, tuple[Any, Record]]) -> str:
    """Show the second reader what survived checking on the first read."""
    lines = []
    for lesson in checked["lessons"]:
        body = " — ".join(f"{k}: {lesson[k]}" for k in ("trigger", "instruction", "fact") if lesson.get(k))
        lines.append(f"Lesson {lesson['id']}: {body}")
    for sighting in checked["sightings"]:
        rid = sighting["record"]
        body = flag_body(records[rid][1]) if rid in records else ""
        lines.append(f"Sighting {rid}: {body}")
    return "".join(tools_mod.display(line) + "\n" for line in lines)


def read_sessions(
    plans: list[Plan], *, folder: RunFolder, make_spec: Callable[[Plan, int], invocation.SessionSpec],
    call: Callable[[Any], Any], parallel: int, max_usd: float, max_sessions: int,
    check: Callable[[Plan, CallRecord], SessionResult], records: Mapping[str, tuple[Any, Record]],
) -> tuple[dict[str, CallRecord], bool, list[Plan], dict[str, SessionResult]]:
    """One follow-up for missed pages, after accounting for all first reads.
    Never overwrite an answer, even if a later read fails."""
    calls, stopped = call_sessions(plans, make_spec=make_spec, call=call, parallel=parallel, max_usd=max_usd)
    remaining = max_usd - sum(rec.counted_usd for rec in calls.values() if rec.started)
    results: dict[str, SessionResult] = {}

    def checked(reads: list[Plan]) -> None:
        for plan in reads:
            rec = calls[plan.session_id]
            if rec.started:
                result = check(plan, rec)
                save_result(folder, result)
                results[plan.session_id] = result

    checked(plans)
    retries: list[Plan] = []
    per_source = Counter(p.path for p in plans)
    for plan in plans:
        rec = calls[plan.session_id]
        result = results.get(plan.session_id)
        # A resumed read is already a targeted second look.
        if plan.review or not result or result.status != "ok" or not plan.spine or not (missing := plan.missing()):
            continue
        if len(plans) + len(retries) >= max_sessions:
            break
        if per_source[plan.path] >= max(1, max_sessions - 1):
            continue
        if stopped or remaining <= 0:
            stopped = True
            break
        assert plan.reader is not None
        sp = _instructions(plan.spine, missing, previous=findings(result.checked, records))
        retry = dataclasses.replace(
            plan, session_id=plan.session_id + "~retry", retry_of=plan.session_id, parts=[],
            spine=sp, required=missing, read_tokens=_read_size(sp, plan.reader, missing),
            attempt=rec.attempts + 1,
        )
        per_source[plan.path] += 1
        retries.append(retry)
        save_plan(folder, retry)
    if retries:
        more, stopped = call_sessions(retries, make_spec=make_spec, call=call, parallel=parallel,
                                      max_usd=remaining, offset=len(plans))
        calls.update(more)
    checked(retries)
    return calls, stopped, retries, results


# ------------------------------------------------------------------- checks


@dataclass
class SessionResult:
    """A called session after its check: ``status`` is the checked
    document's (``ok``, ``bad-output`` or ``failed``); ``error`` says why a
    ``failed`` one failed (``call``, the call raising included, or
    ``checker-error``, any exception the check raised)."""

    plan: Plan
    call: CallRecord
    status: str
    checked: dict
    quote_redacted: int = 0
    cut_to_limit: int = 0
    prose_before_json: int = 0
    error: str | None = None
    #: S-155: the checked unfinished work (``check.check_tasks``) and its drops
    tasks: tuple[dict, ...] = ()
    task_drops: tuple[dict, ...] = ()


def check_session(
    plan: Plan,
    rec: CallRecord,
    *,
    run_id: str,
    model: str,
    method_version: str,
    roots: Sequence[Path],
    judged_uuids: Container[str],
    known_records: Container[str],
    search_mode: str,
    sent: provenance.SentIndex,
) -> SessionResult:
    """The checked output of one called session. A failed call is a
    ``failed`` document; so is a :class:`check.CheckerError` or any other
    exception the check raises (a defect in the checker, never the
    model's): that one session fails, the run goes on."""
    spine = plan.spine
    assert spine is not None

    def failed(error: str) -> SessionResult:
        doc = check_mod.empty_output(
            spine, "failed", run_id=run_id, model=model, method_version=method_version, search_mode=search_mode
        )
        return SessionResult(plan, rec, "failed", doc, error=error)

    if not rec.ok:
        return failed("call")
    try:
        res = check_mod.check_output(
            rec.stdout,
            spine,
            run_id=run_id,
            model=model,
            method_version=method_version,
            roots=roots,
            judged_uuids=judged_uuids,
            known_records=known_records,
            search_mode=search_mode,
            sent=sent,
        )
    except Exception:  # noqa: BLE001 -- CheckerError, or any defect: this session fails, the run goes on
        return failed("checker-error")
    return SessionResult(
        plan, rec, res.checked["status"], res.checked, quote_redacted=res.quote_redacted, cut_to_limit=res.cut_to_limit,
        prose_before_json=res.prose_before_json, tasks=res.tasks, task_drops=res.task_drops,
    )


def save_plan(folder: RunFolder, plan: Plan) -> None:
    """``plans/<session>.json``: what the call is sent -- the spine, its
    flags, the judged range and the subagent logs."""
    assert plan.spine is not None
    sp = plan.spine
    folder.put_json(
        f"plans/{plan.session_id}.json",
        {
            "session": sp.session.session_id,
            "required_pages": plan.required,
            "read_tokens_est": plan.read_tokens,
            "retry_of": plan.retry_of,
            "file": plan.file,
            "judged": {"first_line": sp.first_line, "last_line": sp.last_line,
                       "first_turn": sp.first_turn, "last_turn": sp.last_turn},
            "typed_turns": len(sp.typed_lines),
            "subagents": dict(sp.subagents),
            "flags": [dataclasses.asdict(f) for f in sp.flags],
            "flag_mode": plan.flag_mode,
            "flag_note": plan.flag_note,
            "spine_tokens_est": sp.tokens_est,
            "over_budget": sp.over_budget,
            "redactions": sp.redactions,
            "spine": sp.text,
        },
    )


def save_result(folder: RunFolder, res: SessionResult) -> None:
    """``raw/<session>.txt`` (the final message, unparsed), ``out/<session>.json``
    (the checked output) and ``calls/<session>.json`` (the call record)."""
    sid = res.plan.session_id
    if res.call.ok:
        folder.put(f"raw/{sid}.txt", res.call.stdout)
    folder.put_json(f"out/{sid}.json", res.checked)
    if res.tasks or res.task_drops:
        # beside out/, never in it: out/ holds one checked document per session
        folder.put_json(f"tasks/{sid}.json", {"tasks": list(res.tasks), "drops": list(res.task_drops)})
    folder.put_json(f"calls/{sid}.json", {**res.call.to_json(), **job_days.models(res.checked.get("model", ""), res.call),
                                          "out_status": res.status, "error": res.error})


# --------------------------------------------------------------- run record


def run_record(
    *,
    run_id: str,
    started_at: str,
    finished_at: str | None,
    model: str,
    method_version: str,
    engine: EngineSettings,
    search_mode: str,
    status: str,
    plans: Sequence[Plan],
    results: Mapping[str, SessionResult],
    calls: Mapping[str, CallRecord],
    extra: Mapping[str, Any],
    saved: Container[str] | None = None,
    gated: bool = False,
) -> dict:
    """``miner-shadow-run/1`` (the name is kept until R4) for one run:
    one row per planned session, in plan order; ``extra`` carries the
    optional ``preview``, ``counts``, ``judged_uuids``, ``landed`` and
    ``waiting`` keys; ``saved`` the sessions whose answer was saved as a
    waiting answer (each called row says ``saved``; a preview passes
    None); ``gated``: the flood gate held every call (each session to call
    is ``not-run``, ``pending-gate``). ``totals`` count what the checks
    kept, never what landed."""
    rows: list[dict] = []
    skipped: dict[str, int] = {}
    totals = {"lessons": 0, "sightings": 0, "rule_checks": 0}
    drops: dict[str, int] = {}
    cost = 0.0
    called = not_run = 0
    for plan in plans:
        row: dict[str, Any] = {
            "session": plan.session_id,
            "file": plan.file,
            "status": "skipped",
            "reason": plan.skip,
            "out_status": None,
            "attempts": 0,
            "failure_class": None,
            "cost_usd": None,
            "turns": None,
            "claude_session_id": None,
            "usage_first_response": None,
            "usage_session": None,
            "charter_denials": 0,
            "duration_secs": 0.0,
        }
        if plan.spine and plan.session_id != plan.spine.session.session_id:
            row["source_session"] = plan.spine.session.session_id
        if plan.skip is not None:
            skipped[plan.skip] = skipped.get(plan.skip, 0) + 1
        else:
            row["flag_mode"] = plan.flag_mode
            row["flag_note"] = (plan.flag_note or "")[:200] or None
            row["flags"] = len(plan.spine.flags) if plan.spine else 0
            row["spine_tokens_est"] = plan.spine.tokens_est if plan.spine else 0
            row["over_budget"] = bool(plan.spine and plan.spine.over_budget)
            rec = calls.get(plan.session_id)
            res = results.get(plan.session_id)
            if rec is None or not rec.started:
                row.update(status="not-run", reason="pending-gate" if gated else "spend-ceiling")
                not_run += 1
            else:
                called += 1
                row.update(
                    status="called",
                    reason=None,
                    out_status=res.status if res else "failed",
                    attempts=rec.attempts,
                    failure_class=rec.failure_class,
                    cost_usd=rec.cost_usd,
                    turns=rec.turns,
                    claude_session_id=rec.claude_session_id,
                    usage_first_response=rec.usage_first_response,
                    usage_session=rec.usage_session,
                    charter_denials=rec.charter_denials,
                    duration_secs=float(rec.duration_secs),
                )
                cost += rec.cost_usd or 0.0
                if res is not None:
                    row["quote_redacted"] = res.quote_redacted
                    row["cut_to_limit"] = res.cut_to_limit
                    row["error"] = res.error
                    for k in totals:
                        totals[k] += len(res.checked[k])
                    for d in res.checked["drops"]:
                        drops[d["reason"]] = drops.get(d["reason"], 0) + 1
                if saved is not None:
                    row["saved"] = plan.session_id in saved
        rows.append(row)
    run = {
        "contract": contract.RUN_CONTRACT,
        "run_id": run_id,
        "mode": "night",
        "started_at": started_at,
        "finished_at": finished_at,
        "model": model,
        "method_version": method_version,
        "settings": {"parallel": engine.parallel, "spine_tokens": engine.spine_tokens, "max_usd": engine.max_usd},
        "testset": None,
        "status": status,
        "search_mode": search_mode,
        "sessions": rows,
        "totals": {
            "called": called,
            "skipped": skipped,
            "not_run": not_run,
            "cost_usd": round(cost, 6),
            **totals,
            "drops": drops,
        },
    }
    run.update(extra)
    return run
