"""The autonomous steward runner (plan-steward 5.1-5.4, S-29/S-65/S-67).

The model may write only declared stage files below one cache run directory.
This module owns every ledger write made from those files.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import re
import shutil
import time
import uuid
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace as dataclass_replace
from datetime import date, datetime, timedelta, timezone
from operator import itemgetter
from pathlib import Path
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any, cast

from ruamel.yaml import YAML, YAMLError

from . import (
    attribution,
    always_budget,
    always_loaded,
    domain,
    model_failures,
    batch,
    cases,
    conditions,
    config,
    effects,
    execution_evidence,
    gitops,
    intents,
    invocation,
    job_days,
    ledger_ops,
    premise_tool,
    provider,
    settings,
    statements,
    steward_inputs,
    steward_prompt,
    telemetry,
    user_model,
    verbs,
    worker,
)
from .ledger import discover_buckets
from .invocation import failure_class
from .occasions import states as occasion_states
from .overseer import notify as overseer_notify
from .records import Record, RecordError
from .primitives import chrono, fsops, locks
from .scan import format_refusal, refusal_text, withhold_spans, yaml_error_text
from .scan import scan as secret_scan


@dataclass
class RunResult:
    status: str
    run_id: str | None = None
    decided: list[str] = field(default_factory=list)
    stopped: list[str] = field(default_factory=list)
    calls: int = 0
    #: How many of `calls` failed (2026-09-26): a dry run discards every
    #: decision, so without this "every call failed" and "every call
    #: returned and its work was discarded" read the same.
    failed_calls: int = 0
    refused: int = 0
    unfinished: list[str] = field(default_factory=list)
    #: S-68 ruling 2: the records this run closed out at `runs.attempt_cap`,
    #: each carrying a parked successor case the overseer will decide.
    abandoned: list[str] = field(default_factory=list)
    #: The non-record units a close-out DROPPED — a case recipe left in a
    #: non-terminal phase, or a maintenance operation never settled. A packet
    #: can reach the cap with every input already disposed and still be open
    #: because of one of these; the close-out then stamps it `abandoned` with
    #: zero abandoned RECORDS, which used to leave the run reporting
    #: `applied` and exit 0 over work that was silently dropped.
    abandoned_units: list[str] = field(default_factory=list)
    #: The short cause when this run could NOT write its close-out, `None`
    #: when there was nothing to close or it landed. A close-out is retried
    #: without a count, so nothing caps it; this field, the text line, the
    #: `--json` envelope and one notification per distinct cause are what
    #: keep a permanently failing close-out from becoming a silent loop.
    close_out_error: str | None = None
    coverage: dict[str, int] = field(default_factory=dict)
    #: 2026-09-28: the targets the post-run recompile skipped
    #: (``"<target>: <reason>"``), one pass, never retried in the run.
    recompile_skipped: list[str] = field(default_factory=list)
    #: 2026-09-27 (fail-state audit finding 4): the cause when this run was
    #: held because the model or the installed Claude Code could not run a
    #: call at all (`environment`); that attempt was not counted.
    held: str | None = None
    #: One plain line per lesson whose decision the ledger refused with a
    #: retried kind and that this run re-drove without asking the model
    #: again: which lesson, why the ledger refused, and until when it is
    #: retried before it is parked for the overseer.
    ledger_held: list[str] = field(default_factory=list)


# 2026-10-31 (premise batch, U5): the steward's one tool of its own, the
# read-only `premise_probe` (`premise_tool.py`), rides beside Read, Grep,
# Glob, Write and Edit. It still has no shell: Bash stays disallowed below.
_ALLOWED_TOOLS = "Read,Grep,Glob,Write,Edit," + premise_tool.QUALIFIED_NAME
_DISALLOWED_TOOLS = "Bash,NotebookEdit,Task,WebFetch,WebSearch"
_RECONSIDER_OBSERVATION_RE = re.compile(
    r"^- (obs-[0-9a-f]{8}) (\S+) \S+ (statement|dependency-moved):.*?\(ref: ([^)]+)\)$",
    re.MULTILINE,
)

#: S-96: the observation `overseer respond` writes on each
#: case an ASK cited when the user answers it
#: (`overseer.conversation.respond`). Its `ref` is the new statement, which
#: no case could have listed among its dependencies beforehand, so the
#: dependency match in `_reconsider_proposals` could never bring the case
#: back; this line is the case's own link to the answer (used for a case
#: whose outcome is `defer` only).
#: Attention round (design r2 §3.4.5): the inbox records the same answer
#: by the process actor (`human` from the page or a person's shell,
#: `agent` from an agent's), and an option click cites its choice row
#: (`chc-…`) instead of a statement.
_ASK_ANSWER_OBSERVATION_RE = re.compile(
    r"^- obs-[0-9a-f]{8} \S+ (?:overseer|human|agent) statement: user answered "
    r"q-[a-z0-9][a-z0-9-]{1,62} \(ref: (?:stmt|chc)-[0-9a-f]+\)$"
)
#: S-117: the observation the overseer's runner records on a
#: case its ask cites when it applies the ask's default in the same run
#: (`overseer.run._record_defaults`, text from
#: `overseer.conversation.ask_defaulted_text`). Like an answer (S-96) it
#: brings back a case that DEFERRED its lessons, with the default as the
#: card's context, so no lesson waits on the user.
_ASK_DEFAULTED_OBSERVATION_RE = re.compile(
    r"^- obs-[0-9a-f]{8} \S+ overseer statement: ask defaulted "
    r"(?P<question>q-[a-z0-9][a-z0-9-]{1,62}); default applied: (?P<default>.+) "
    r"\(ref: overseer-run:[0-9a-f]+\)$"
)
#: S-117: the user's answer to an ask whose default was
#: applied (`overseer.conversation.respond`), recorded on the case each cited
#: case's line of successors ends at. It brings that case back WHATEVER it
#: decided: the default already decided it, and the answer may overturn that.
#: Attention round (design r2 §3.4.5): any of the three observers, a
#: `chc-` ref (an option click), and the inbox's own overturn of a decided
#: item (`user overturned att-<12 hex> in the inbox`), which brings the
#: case back whatever it decided, like an answer to a defaulted ask.
_ASK_OVERTURN_OBSERVATION_RE = re.compile(
    r"^- obs-[0-9a-f]{8} \S+ (?:overseer|human|agent) statement: user "
    r"(?:answered (?P<question>q-[a-z0-9][a-z0-9-]{1,62}) after its default was applied"
    r"|overturned (?P<item>att-[0-9a-f]{12}) in the inbox) "
    r"\(ref: (?P<statement>(?:stmt|chc)-[0-9a-f]+)\)$"
)
#: Attention round (design r2 §3.4.4-§3.4.5): the person ruled on a
#: conflict between two of their statements in the inbox; recorded on each
#: case of the losing side. Like an overturn it brings the case back
#: whatever it decided, the same night.
_CONFLICT_RULING_OBSERVATION_RE = re.compile(
    r"^- obs-[0-9a-f]{8} \S+ (?:human|agent) statement: user ruled on "
    r"(?P<conflict>conflict:stmt-[0-9a-f]+\+stmt-[0-9a-f]+) in the inbox "
    r"\(ref: (?P<statement>(?:stmt|chc)-[0-9a-f]+)\)$"
)


@dataclass(frozen=True)
class _QueuedProposal:
    record: Record
    proposal_path: Path
    predecessor: str | None = None
    observation_id: str | None = None
    corrections: tuple[dict, ...] = ()


_CASE_OUTCOMES = (
    "route",
    "reject",
    "defer",
    "retire",
    "replaced",
    "rehome",
    "revise",
    "no-action",
    "parked",
)
_CASE_SCOPES = ("user", "project", "skill")
#: S-71 splits what used to be one set. "This run is done with the
#: record": what every "is the packet finished?" question reads. A record
#: sent back (`returned`) is done for THIS run -- the run can complete --
#: but its input version still needs a decision, so the next run selects
#: it again with a fresh model call.
#: S-81 (2026-10-08, gate S1c D4): `held` -- the overseer came to hold the
#: lesson during the run (a parked case, by anyone, now names it). This run
#: leaves it alone: done for THIS run, the version undecided, so the next
#: run selects it again once the overseer lets it go. Neither decided nor
#: refused, and never counted toward a second return.
_RUN_TERMINAL_DISPOSITIONS = frozenset(
    {"applied", "parked", "refused", "abandoned", "returned", "overtaken", "held"}
)
#: "This input version needs no new decision": what `_terminal_versions`,
#: and therefore `_eligible_lessons`, reads. `returned` is deliberately
#: NOT here, and an `applied` row whose case moved the lesson decides
#: nothing (`_terminal_versions`, 2026-10-06).
_DECIDED_DISPOSITIONS = frozenset(
    {"applied", "parked", "refused", "abandoned", "overtaken"}
)
#: The two sheet verbs that FILE a lesson -- move it to another bucket --
#: without deciding it (2026-10-06). The lesson is still pending after
#: either, in its new bucket, and needs a decision there. Since L8 every
#: move appends a `moved` history entry to the record (`ledger_ops.
#: move_record`), so a moved lesson is a new version anyway; a lesson moved
#: before that, project->project, kept its version, and only
#: `_terminal_versions`' skip of its move row brings it back.
_FILING_VERBS = frozenset({"rehome", "rescope"})
#: How many filing moves of one lesson the steward may have made -- its
#: committed `applied` move rows or the record's own `moved` entries by the
#: steward, whichever is more -- before a case that moves it again is
#: parked for the overseer as `scope-conflict` instead of applied
#: (2026-10-06). One: a
#: lesson filed once and then filed again -- back where it came from or
#: onward to a third bucket -- is a disagreement about where it belongs,
#: which is the overseer's to settle; without this a steward that keeps
#: changing its mind moves the lesson every night for ever (each move is a
#: complete, progressing run, so S-68's per-packet attempt cap never sees
#: it). Separately, the steward never moves a lesson a person or the
#: overseer moved last (`_last_mover`), whatever this count says.
_FILING_MOVE_LIMIT = 1
#: The reason that park is recorded with (`cases.PARKED_REASONS`): both
#: parks are a disagreement about which scope the lesson belongs in.
_REFILING_PARKED_REASON = "scope-conflict"
_SUCCESS_RECEIPT_STATES = frozenset({"applied", "already-applied"})
#: S-71 §4.2: what the steward does with a record whose line the ledger
#: refused, by kind. `status` never appears here: it is resolved first,
#: into `overtaken` (the lesson moved on since the run selected it) or
#: `bad-line` (the steward's own mistake).
_KIND_ACTIONS = {
    "secret-record": "refused",
    # The retried kinds are `batch.RETRIED_REFUSAL_KINDS`, the definition
    # the overseer's resume reads too (2026-09-26, N14).
    **{kind: "retry" for kind in sorted(batch.RETRIED_REFUSAL_KINDS)},
    "needs-person": "park",
    "unclassified": "park",
    "bad-line": "return",
    "destination-unavailable": "return",
    "overtaken": "close",
}
#: Item states that are not a refusal of the line: a STOP left the item
#: undone (`not-attempted`), or the ledger took the line and a host file
#: is still owed (`unresolved-host`). Neither is the line's fault, and
#: S-68 ruling 1 retried both before S-71; they still are. (Today an
#: `unresolved-host` item only ever arrives with a bookkeeping halt, whose
#: whole case is re-driven before any kind is read; it is named here so a
#: future path that returns one cannot park a lesson whose line landed.)
_RETRY_ITEM_STATES = frozenset({"not-attempted", "unresolved-host"})
_FAILED_ITEM_STATES = frozenset({"refused", "stopped", "not-attempted", "unresolved-host"})

#: A case recipe nothing will ever re-drive — exactly the set
#: :func:`_apply_packet` skips when it resumes a packet.
_TERMINAL_CASE_PHASES = frozenset({"complete", "parked", "refused"})
#: A packet a later run must never pick up again (A20/A21, S-68). `complete`
#: is in here, which is precisely why it is now stamped ONLY when every one
#: of the packet's units is itself terminal: before that gate, a failed
#: receipt write stamped the packet `complete` over a case left `unfinished`,
#: later runs skipped it, and the run stayed unfinished forever.
_TERMINAL_PACKET_PHASES = frozenset({"complete", "refused", "abandoned"})
#: Ordered so a comparison can answer S-68's PROGRESS question — "did this
#: unit move TOWARD a terminal value", never "did HEAD move".
_PACKET_PHASE_RANK = {
    "pending": 0, "invoking": 0, "unfinished": 0,
    "prepared": 1,
    "complete": 2, "refused": 2, "abandoned": 2,
}
#: 02-schema §3a: `failure_detail` is at most 2,000 characters, truncated
#: with a trailing ellipsis, and secret-scanned on write.
_FAILURE_DETAIL_MAX = 2000
_REDACTED_DETAIL = "<redacted: secret-scan>"
#: 02-schema §3a: three `parked_reason` values are written by a RUNNER and
#: are never the model's to choose -- `plain-host-committed-file`, which
#: `_forced_parking_reason` assigns AFTER the model's output is validated,
#: `attempts-exhausted`, which only the close-out writes, and
#: `ledger-refused` (S-71), which only the park-now writes. A model that
#: wrote any of them would be telling the overseer "the machinery stopped me,
#: decide this yourself" about a decision it had in fact made, and
#: `cases.record` cannot tell the two writers apart -- it is the verb the
#: runner itself calls. So the check belongs here, on the model's own
#: staged output, where its remedy is the ordinary one repair turn.
#: ONE set, shared with the brief that tells the model not to write them
#: (`steward_prompt._render_output_contract`).
_RUNNER_ONLY_PARKED_REASONS = steward_prompt.RUNNER_ONLY_PARKED_REASONS
#: ... and the reasons the model MAY park a lesson with: every other one.
#: S-107: that includes `skill-proposal`
#: (`cases.SKILL_PROPOSAL_REASON`), the steward's one way to ask for a
#: skill; the case writer requires its `decision.skill`, so a proposal
#: without one reaches the repair turn through `_case_rule_message`.
_MODEL_PARKED_REASONS = cases.PARKED_REASONS - _RUNNER_ONLY_PARKED_REASONS
_NO_PROGRESS_DETAIL = (
    "the attempt ran and moved no disposition, case phase, packet phase or "
    "maintenance state of this packet toward a terminal value"
)


def _failure_detail(text: object) -> str | None:
    """The message the transport or the validator actually returned.

    02-schema §3a: bounded at :data:`_FAILURE_DETAIL_MAX`, secret-scanned
    on write, and a scan hit REDACTS rather than suppresses — "a trace is
    never suppressed by its own content, because a failure whose reason
    lives only in the git-ignored cache journal is the state this field
    exists to end" (A23: the 2026-09-14 outage committed `exit` and kept
    the API's own sentence in the cache). Newlines are folded to spaces so
    one committed field stays one readable line and can never present a
    heading-shaped line to `cases.record`'s free-text checks.
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    if secret_scan(raw):
        return _REDACTED_DETAIL
    # A leading '#' would render as a heading-shaped line in the parked
    # case the close-out writes from this text, which `cases.record`
    # refuses outright -- and a refused close-out is the very state S-68
    # exists to end.
    flat = " ".join(raw.split()).lstrip("#").strip()
    if not flat:
        return None
    if len(flat) > _FAILURE_DETAIL_MAX:
        return flat[: _FAILURE_DETAIL_MAX - 1] + "…"
    return flat


def _attempt_count(packet: dict) -> int:
    """How many attempts this packet has had (02-schema §3a).

    "A run record written before this rule has no `attempt_count`, and one
    is never invented for it: its count is DERIVED from the evidence the
    record already carries — for a steward packet, the number of rows of
    kind `decision` in that packet's own `attempts` list." The run left
    stuck on 2026-09-14 is exactly that shape.
    """
    value = packet.get("attempt_count")
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return sum(
        1
        for row in packet.get("attempts") or []
        if isinstance(row, dict) and row.get("kind") == "decision"
    )


def _non_terminal_records(packet: dict) -> list[str]:
    dispositions = packet.get("dispositions") or {}
    return [
        row["record"]
        for row in packet.get("inputs") or []
        if (dispositions.get(row["record"]) or {}).get("state") not in _RUN_TERMINAL_DISPOSITIONS
    ]


def _retryable_case_write(recipe: dict) -> bool:
    stored = recipe.get("unrecorded_refusal") or {}
    lines = stored.get("lines") or []
    return bool(recipe.get("case") and lines) and all(
        item.get("kind") in batch.RETRIED_REFUSAL_KINDS for item in lines
    )


def _retry_only(manifest: dict, packet: dict) -> bool:
    """All remaining work is a frozen decision waiting for git or its target."""
    if packet.get("phase") != "prepared" or any(
        op.get("state") not in {"applied", "refused"} for op in packet.get("maintenance") or []
    ):
        return False
    rows = packet.get("dispositions") or {}
    if any(rows.get(rid, {}).get("kind") not in batch.RETRIED_REFUSAL_KINDS
           for rid in _non_terminal_records(packet)):
        return False
    recipes = manifest.get("cases") or {}
    open_cases = [cid for cid in packet.get("case_ids") or []
                  if recipes.get(cid, {}).get("phase") not in _TERMINAL_CASE_PHASES]
    # Older manifests predate the explicit flag. Their disposition records
    # the typed refusal only after its receipt landed.
    previous_refusals = {
        row.get("case") for row in rows.values() if row.get("state") == "unfinished"
        and row.get("kind") in batch.RETRIED_REFUSAL_KINDS
    }
    return bool(open_cases) and all(
        _retryable_case_write(recipes.get(cid, {}))
        or recipes.get(cid, {}).get("retry_only", cid in previous_refusals)
        for cid in open_cases
    )


def _exhausted(manifest: dict, packet: dict, attempt_cap: int) -> bool:
    if not _retry_only(manifest, packet):
        return _attempt_count(packet) >= attempt_cap
    since = chrono.to_dt(packet.get("retry_since"))
    last = chrono.to_dt(packet.get("last_attempt_at"))
    # Give the original sheet a final try even if the host slept past the
    # deadline. A close-out write failure after that try costs no new attempt.
    return since is not None and last is not None and last - since >= LEDGER_RETRY_WINDOW


def _packet_units_terminal(manifest: dict, packet: dict) -> bool:
    """A20/A21: every input disposed, every case recipe finished, every
    maintenance operation settled. Anything less and the packet is NOT
    stamped `complete`, so the next run re-drives it (the receipt write is
    idempotent by `(sheet_sha, item)` key, so re-driving it is safe)."""
    dispositions = packet.get("dispositions") or {}
    for row in packet.get("inputs") or []:
        if (dispositions.get(row["record"]) or {}).get("state") not in _RUN_TERMINAL_DISPOSITIONS:
            return False
    recipes = manifest.get("cases") or {}
    for case_id in packet.get("case_ids") or []:
        if (recipes.get(case_id) or {}).get("phase") not in _TERMINAL_CASE_PHASES:
            return False
    for operation in packet.get("maintenance") or []:
        if operation.get("state") not in {"applied", "refused"}:
            return False
    return True


def _progress_signature(manifest: dict, packet_index: int) -> dict[str, int]:
    """S-68 PROGRESS, as a per-unit rank the caller can compare.

    A key absent from the "before" reading counts as 0, so a unit that did
    not exist at the start of the attempt and exists now IS progress. This
    is deliberately not "HEAD moved": the steward's stall leaves HEAD
    perfectly still (a byte-identical publish returns early) while the
    overseer's moves it on every run.
    """
    packet = manifest["packets"][packet_index - 1]
    recipes = manifest.get("cases") or {}
    signature = {"packet": _PACKET_PHASE_RANK.get(str(packet.get("phase")), 0)}
    for record_id, value in (packet.get("dispositions") or {}).items():
        state = (value or {}).get("state") if isinstance(value, dict) else None
        signature[f"disposition:{record_id}"] = 2 if state in _RUN_TERMINAL_DISPOSITIONS else 1
    for case_id in packet.get("case_ids") or []:
        phase = (recipes.get(case_id) or {}).get("phase")
        signature[f"case:{case_id}"] = 2 if phase in _TERMINAL_CASE_PHASES else 1
    for operation in packet.get("maintenance") or []:
        state = operation.get("state")
        signature[f"maintenance:{operation.get('id')}"] = (
            2 if state in {"applied", "refused"} else 1
        )
    return signature


def _made_progress(before: dict[str, int], after: dict[str, int]) -> bool:
    return any(value > before.get(key, 0) for key, value in after.items())


def _reattempt_packet(packet: dict) -> None:
    """S-68 ruling 1: a later run re-attempts a bound packet "as a FRESH
    attempt with its OWN single repair turn". The reset is committed with
    the attempt-start increment, so a crash cannot leave a packet claiming
    a repair turn it already spent. Dispositions that already reached a
    terminal state are KEPT — only the unfinished ones are cleared."""
    packet.update(
        phase="invoking",
        bound=None,
        failure=None,
        failure_detail=None,
        repair_remaining=1,
    )
    packet.pop("error", None)
    dispositions = packet.get("dispositions") or {}
    packet["dispositions"] = {
        record_id: value
        for record_id, value in dispositions.items()
        if isinstance(value, dict) and value.get("state") in _RUN_TERMINAL_DISPOSITIONS
    }


def _start_attempt(
    manifest: dict, packet_index: int, *, attempt: int, at: str, fresh: bool
) -> None:
    """Commit the attempt and scheduler timestamp before any model or ledger work.
    A frozen decision awaiting a retryable ledger refusal retains its count."""
    manifest["last_attempt_at"] = at
    packet = manifest["packets"][packet_index - 1]
    if _retry_only(manifest, packet):
        # Upgrade an unfinished manifest from before the separate retry window.
        packet.setdefault("retry_since", packet.get("last_attempt_at") or at)
    packet["attempt_count"] = attempt
    packet["last_attempt_at"] = at
    if fresh:
        _reattempt_packet(packet)


def _record_failure(
    manifest: dict,
    packet_index: int,
    *,
    attempts: list,
    phase: str,
    failure: str,
    detail: str | None,
    duration: float | None,
    dispositions: dict,
    error: str | None = None,
    classified: dict | None = None,
) -> None:
    """A2: every failure path changes NAMED fields on the record just read
    from HEAD. The publish it replaces wrote a whole pre-invocation copy
    back over HEAD, which rewound `last_attempt_at` to null and made the
    scheduler think the run was due again on the very next tick."""
    packet = manifest["packets"][packet_index - 1]
    packet["attempts"] = list(attempts)
    packet["phase"] = phase
    packet["bound"] = failure
    packet["failure"] = failure
    packet["failure_detail"] = detail
    if duration is not None:
        packet["duration_secs"] = duration
    if error is not None:
        packet["error"] = error
    # 2026-09-27 (fail-state audit finding 4): the failed call's class and
    # the API's tag, or none of either when the failure was not a call's.
    packet.pop("failure_class", None)
    packet.pop("failure_tag", None)
    packet.update(classified or {})
    packet.setdefault("dispositions", {}).update(dispositions)


def _finish_packet_attempt(
    manifest: dict, packet_index: int, *, terminal: bool, progressed: bool, at: str
) -> None:
    """Close one attempt on the record: stamp `progress_at`, stamp
    `complete` only when every unit of the packet is terminal (A20/A21),
    and otherwise record S-68's generic guard — an attempt that ran and
    moved nothing is a failed attempt, so a trap nobody thought of still
    reaches the cap instead of spinning."""
    packet = manifest["packets"][packet_index - 1]
    if progressed:
        packet["progress_at"] = at
    if terminal:
        packet["phase"] = "complete"
        return
    if _retry_only(manifest, packet):
        packet.setdefault("retry_since", at)
        return  # retain the ledger's typed refusal as the reason
    packet.pop("retry_since", None)
    if _only_uncovered_open(manifest, packet):
        # 2026-09-27 (audit finding 3): what is left needs a decision, not
        # a re-drive, so the next attempt is a fresh model call for the
        # lessons still open (the attempt cap bounds it as ever).
        packet["phase"] = "unfinished"
    if progressed:
        return
    packet["failure"] = "no-progress"
    packet["failure_detail"] = _NO_PROGRESS_DETAIL
    dispositions = packet.setdefault("dispositions", {})
    for row in packet.get("inputs") or []:
        record_id = row["record"]
        value = dispositions.get(record_id)
        if isinstance(value, dict) and value.get("state") in _RUN_TERMINAL_DISPOSITIONS:
            continue
        updated = dict(value) if isinstance(value, dict) else {}
        updated.update(
            state="unfinished", input_version=row["version"], reason="no-progress"
        )
        dispositions[record_id] = updated


def cache_dir(home: Path | str | None = None) -> Path:
    return worker.cache_dir(home)


def steward_dir(home: Path | str) -> Path:
    path = cache_dir(home) / "steward"
    path.mkdir(parents=True, exist_ok=True)
    return path


def journal_path(home: Path | str) -> Path:
    return steward_dir(home) / "journal.jsonl"


def crash_log_path(home: Path | str) -> Path:
    """S-144: one JSON line per steward job that ended in an exception
    (cache only). The cap close-out reads it, so a lesson parked because the
    job kept crashing carries the crash's own words instead of "no-progress"."""
    return steward_dir(home) / "crashes.jsonl"


def _note_crash(home: Path | str, cause: str) -> None:
    """Append one crash line (`NOT_REPO_TRUTH`: a cache file). Never raises."""
    path = crash_log_path(home)
    try:
        try:
            kept = path.read_text(encoding="utf-8").splitlines()[-49:]
        except OSError:
            kept = []
        kept.append(json.dumps({"ts": chrono.now_iso(), "cause": cause[:600]}))
        fsops.atomic_write(path, "\n".join(kept) + "\n", fsync=False, preserve_mode=False)
    except OSError:
        pass


def _crashes_since(home: Path | str, since: object) -> list[str]:
    """The distinct crash causes noted at or after *since* (an ISO time), oldest
    first; all of them when *since* cannot be read. Never raises."""
    start = chrono.to_dt(since)
    causes: list[str] = []
    try:
        lines = crash_log_path(home).read_text(encoding="utf-8").splitlines()
    except OSError:
        return causes
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or not isinstance(row.get("cause"), str):
            continue
        when = chrono.to_dt(row.get("ts"))
        if start is not None and when is not None and when < start:
            continue
        if row["cause"] not in causes:
            causes.append(row["cause"])
    return causes


#: 2026-09-26 (agenda item 25): True while a `--dry-run` is in progress.
#: Every journal row written meanwhile -- `model-log`, a `refused` case,
#: the final `dry-run` row -- is marked `"dry_run": true`, and serve's
#: attempt cooldown skips a marked row, so a rehearsal never delays the
#: real run behind it. A plain module flag, not a ContextVar: the model
#: log callback may fire from another thread.
_DRY_RUN_JOURNAL = False

#: 2026-09-28: the ids of the route/rehome/rescope items this run applied
#: or left `unresolved-host` (:func:`verbs.host_result_ids`), gathered where
#: each sheet's result is known; `None` outside a run. :func:`run` hands
#: them to one narrowed recompile after `_run` returns.
_HOST_RESULT_IDS: list[str] | None = None


#: 2026-09-28 (follow-up 1): ``(record id, bucket)`` of each rehome or
#: rescope item, read before its sheet is applied (:func:`verbs.
#: move_origins`); the post-run recompile compiles the target it left.
_MOVED_FROM: list[tuple[str, Path]] | None = None


def _note_host_results(result: batch.BatchResult, home: Path) -> None:
    if _HOST_RESULT_IDS is not None:
        _HOST_RESULT_IDS.extend(verbs.host_result_ids(result.items, home))


def _note_move_origins(home: Path, items: Iterable[object]) -> None:
    if _MOVED_FROM is not None:
        _MOVED_FROM.extend(verbs.move_origins(home, items))


def _journal(home: Path | str, entry: dict) -> None:
    if _DRY_RUN_JOURNAL:
        entry = {**entry, "dry_run": True}
    path = journal_path(home)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, separators=(",", ":")) + "\n")


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(path, json.dumps(data, indent=2, sort_keys=True) + "\n", fsync=True)


def _read_yaml(path: Path) -> dict | list:
    """A stage file's YAML. Its errors reach the repair turn and, when no
    pair passes, the committed run record, so they never carry the
    model's text (2026-09-28): a parse error is the overseer's rule
    (:func:`scan.yaml_error_text` -- file, problem cut at its first quote,
    line and column), and any other failure is named by its type only."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"{path.name}: cannot read: {type(exc).__name__}") from exc
    try:
        value = YAML(typ="safe").load(text)
    except YAMLError as exc:
        raise ValueError(yaml_error_text(path.name, exc)) from exc
    except Exception as exc:  # noqa: BLE001 -- e.g. RecursionError; named, never quoted
        raise ValueError(f"{path.name}: cannot parse — {type(exc).__name__}") from exc
    if not isinstance(value, (dict, list)):
        raise ValueError(f"{path.name}: expected a mapping or list")
    return value


def _dump_yaml(path: Path, data: dict | list) -> None:
    yaml = YAML(typ="safe")
    yaml.default_flow_style = False
    buf = io.StringIO()
    yaml.dump(data, buf)
    fsops.atomic_write(path, buf.getvalue(), fsync=True)


def _yaml_text(data: dict | list) -> str:
    yaml = YAML(typ="safe")
    yaml.default_flow_style = False
    buf = io.StringIO()
    yaml.dump(data, buf)
    return buf.getvalue()


def _coverage_empty() -> dict[str, int]:
    return {
        f"{outcome}:{scope}": 0
        for outcome in _CASE_OUTCOMES
        for scope in _CASE_SCOPES
    }


def _scope_bucket(value: object) -> str:
    text = str(value or "")
    if text == "user" or text.startswith("user:"):
        return "user"
    if text == "project" or text.startswith("project:"):
        return "project"
    return "skill"


def _manifest_paths_at_head(home: Path, at: str = "HEAD") -> list[str] | None:
    """The committed run-manifest paths at *at*; ``None`` when the tree
    cannot be listed (an unborn ledger, a git failure)."""
    proc = gitops._git(  # noqa: SLF001 -- committed-tree discovery seam
        home, "ls-tree", "-r", "--name-only", at, "--", "cases/runs"
    )
    if proc.returncode != 0:
        return None
    return [
        line
        for line in proc.stdout.splitlines()
        if line.startswith("cases/runs/") and line.endswith(".json")
    ]


class CommittedManifests(list):
    """:func:`committed_manifests`' result: the steward manifests, oldest
    start first, with the exact commit they were read at (``revision``) and
    whether every committed manifest file at it was read (``complete``). A
    best-effort read skips an unreadable file, so only a complete read may
    be cached for its revision (D-6)."""

    complete: bool = False
    revision: str | None = None


#: D-6 / F-17: a verified, complete manifest snapshot the scheduler already
#: read for one ledger at its HEAD, installed by :func:`reusing_manifests`
#: for the readers its due check calls, so an open, idle slot reads the
#: committed manifests once per tick (or once per HEAD), not once per reader.
_MANIFEST_SNAPSHOT: ContextVar[tuple[Path, CommittedManifests] | None] = ContextVar(
    "steward_manifest_snapshot", default=None
)


@contextmanager
def reusing_manifests(home: Path | str, rows: Sequence[dict]) -> Iterator[None]:
    """Within the block, :func:`committed_manifests` for *home* answers from
    *rows* (a complete read at the ledger's current HEAD) instead of reading
    Git again. Each caller still gets its own deep copy."""
    snapshot = rows if isinstance(rows, CommittedManifests) else CommittedManifests(rows)
    token = _MANIFEST_SNAPSHOT.set((Path(home).resolve(), snapshot))
    try:
        yield
    finally:
        _MANIFEST_SNAPSHOT.reset(token)


def committed_manifests(home: Path | str) -> CommittedManifests:
    """Read delegated-run state only from committed Git objects, all at one
    resolved HEAD commit (a commit landing mid-read cannot mix two trees)."""
    resolved = Path(home)
    snapshot = _MANIFEST_SNAPSHOT.get()
    if snapshot is not None and snapshot[0] == resolved.resolve():
        copied = CommittedManifests(copy.deepcopy(list(snapshot[1])))
        copied.complete, copied.revision = snapshot[1].complete, snapshot[1].revision
        return copied
    out = CommittedManifests()
    head = gitops._git(resolved, "rev-parse", "--verify", "-q", "HEAD^{commit}")  # noqa: SLF001
    sha = head.stdout.strip() if head.returncode == 0 else ""
    paths = _manifest_paths_at_head(resolved, sha) if sha else None
    complete = paths is not None
    manifests: list[dict] = []
    for rel in paths or []:
        run_id = Path(rel).stem
        try:
            manifest = execution_evidence.read_manifest(resolved, run_id, at=sha)
        except (execution_evidence.ExecutionEvidenceError, gitops.GitOpsError):
            complete = False
            continue
        if manifest.get("actor") == "steward":
            manifests.append(manifest)
    out.extend(sorted(manifests, key=lambda row: str(row.get("started_at") or "")))
    out.complete = complete
    out.revision = sha or None
    return out


def _dirty_truth_paths(home: Path) -> list[str]:
    return gitops.dirty_paths(home, ".")


def _dirty_among(home: Path, paths: list[Path]) -> list[str]:
    """The uncommitted (modified or untracked) paths among *paths* -- the
    files the next commit will touch. 2026-09-27 (fail-state audit finding
    8): only these can refuse a step. Every commit is path-scoped
    (`gitops.stage_and_commit` stages and commits its own paths only), so
    a stray file anywhere else can never be committed by it."""
    found: list[str] = []
    for path in paths:
        found.extend(gitops.dirty_paths(home, path))
    return list(dict.fromkeys(found))


def _note_unexplained_paths(home: Path, run_id: str | None) -> None:
    """2026-09-27 (fail-state audit finding 8): uncommitted paths in the
    ledger that no step of this run touches are journaled and the user is
    told -- once per distinct set, never once per check -- and the run goes
    on. Before, one untracked file anywhere in the ledger stopped every
    steward run before its first model call, silently. Never raises."""
    try:
        dirty = sorted(_dirty_truth_paths(home))
    except gitops.GitOpsError:
        return
    if not dirty:
        return
    previous: list[str] | None = None
    try:
        for line in reversed(journal_path(home).read_text(encoding="utf-8").splitlines()):
            if '"unexplained-paths"' not in line:
                continue
            row = json.loads(line)
            if row.get("status") == "unexplained-paths":
                previous = row.get("paths")
                break
    except (OSError, ValueError):
        previous = None
    if previous == dirty:
        return
    _journal(home, {"ts": chrono.now_iso(), **({"run_id": run_id} if run_id else {}),
        "status": "unexplained-paths", "paths": dirty})
    shown = ", ".join(dirty[:5]) + (f" and {len(dirty) - 5} more" if len(dirty) > 5 else "")
    try:
        overseer_notify.send(
            home, "routine",
            f"self-learn steward: the ledger has uncommitted path(s) nothing of "
            f"self-learn wrote: {shown}. The steward goes on and never commits "
            "them; look at them when you can.",
            [run_id] if run_id else [],
        )
    except Exception as exc:  # noqa: BLE001 -- a notification never fails a run
        _journal(home, {"ts": chrono.now_iso(), "status": "notify-failed",
            "error": _short_cause(exc)})


def _sheet_record_paths(home: Path, items: batch.Sheet) -> list[Path]:
    """The record files a sheet's dispatch commits -- one per lesson it
    names that the ledger can still find."""
    paths: list[Path] = []
    for item in items:
        try:
            paths.append(ledger_ops.find_record_path(home, item.id))
        except ledger_ops.LedgerOpsError:
            continue
    return paths


def _publish_manifest(home: Path, manifest: dict, *, reason: str) -> str:
    """Intent-protect and commit one immutable-identity manifest revision."""
    run_id = str(manifest.get("run_id") or "")
    path = execution_evidence.manifest_path(home, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    subject = f"self-learn: steward manifest {run_id} ({reason})"
    with intents.ledger_write(home) as recovered:
        intents.announce_recovered(recovered)
        # 2026-09-27 (fail-state audit finding 8): only the file this commit
        # touches can refuse it; anything else is noted and never committed.
        dirty = _dirty_among(home, [path])
        if dirty:
            raise gitops.GitOpsError(
                "steward refuses unexplained dirty ledger paths before manifest "
                f"publication: {dirty}"
            )
        _note_unexplained_paths(home, run_id or None)
        try:
            if path.read_text(encoding="utf-8") == text:
                return gitops.head_sha(home)
        except OSError:
            pass
        intent = intents.begin(home, "steward-manifest", [path], subject)
        fsops.atomic_write(path, text, fsync=True)
        intents.complete(intent)
        sha = gitops.stage_and_commit(home, [path], subject, reason)
        if sha is None:  # pragma: no cover -- byte equality returned above
            raise gitops.GitOpsError("steward manifest commit produced nothing")
        intents.finish(intent)
        return sha


def _update_manifest(home: Path, run_id: str, *, reason: str, update) -> dict:
    manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
    update(manifest)
    _publish_manifest(home, manifest, reason=reason)
    return manifest


def _project_manifest(home: Path, manifest: dict) -> Path:
    """Rebuild cache display state from committed truth; never the reverse."""
    run_id = str(manifest["run_id"])
    run_dir = steward_dir(home) / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    projection = dict(manifest)
    projection["NOT_REPO_TRUTH"] = {
        "value": True,
        "disposition": (
            "projection rebuilt from committed cases/runs manifest; never recovery authority"
        ),
    }
    _write_json(run_dir / "run.json", projection)
    return run_dir


def _completed_manifest_time(home: Path) -> str | None:
    values = [
        str(row.get("completed_at"))
        for row in committed_manifests(home)
        if row.get("status") == "complete" and row.get("completed_at")
    ]
    return max(values) if values else None


#: Attention round (design r2 §3.4.2): how many of the person's questions
#: to the inbox's ask agent one steward run reads, and how much of each.
WORKSPACE_QUESTIONS_MAX = 40
WORKSPACE_QUESTION_CHARS = 2000


def _workspace_questions_read(home: Path) -> set[str]:
    """The ``workspace:`` refs of the person's questions to the ask agent
    that the steward has already read: packet 1's
    ``workspace_questions_read`` in every completed run. A run records the
    refs its packet-1 prompt listed (and the older ones the cap left out)
    in the same commit that prepares that session's recipe, so only a
    prompt a model session read and whose output went on to be applied
    counts; a night with no lessons sends no packet, so its questions wait
    for the next run that does.

    Gate r2 finding 1: a time floor (packet 1's ``last_attempt_at``, or the
    run's ``started_at``) moved past questions no prompt ever listed -- a
    resumed run whose packet 1 was past its model phase stamps a new
    attempt without assembling a prompt, and a packet 1 whose inputs were
    all held stamps none, so the floor fell back to the run's start. A row
    kept while the ledger was STOPPED is sealed later with its earlier
    ``at``, below any time floor. Recording what was read has none of
    these gaps."""
    read: set[str] = set()
    for row in committed_manifests(home):
        if row.get("status") != "complete":
            continue
        packets = [p for p in row.get("packets") or [] if isinstance(p, dict)]
        if packets:
            read.update(str(ref) for ref in packets[0].get("workspace_questions_read") or [])
    return read


def _workspace_questions_for_run(home: Path) -> tuple[list[dict], int, list[str]]:
    """What packet 1 of a steward run reads (gate r1 MINOR 4, gate r2
    finding 1): every question no completed run has read
    (:func:`_workspace_questions_read`), at most
    :data:`WORKSPACE_QUESTIONS_MAX`, newest kept; how many older ones were
    left out (the block says so; they are not shown again); and the refs of
    all of them, which the run records as read once the session's recipe
    is prepared."""
    rows = _workspace_question_rows(home, None, read=_workspace_questions_read(home))
    kept = rows[-WORKSPACE_QUESTIONS_MAX:]
    return kept, len(rows) - len(kept), [str(row["ref"]) for row in rows]


def _workspace_question_rows(
    home: Path, since: str | None, *, read: set[str] | frozenset[str] = frozenset()
) -> list[dict]:
    """Design r2 §3.4.2 (critique 22): every question the person typed to
    the inbox's "ask about this" agent (a sealed workspace row with ``role:
    user, origin: typed, kind: question``) since *since*, oldest first, each
    with its ``workspace:`` ref and its item's title. The nightly miner skips
    ask sessions, so this is the only way a correction typed there ("never
    do X") reaches a statement. Replies are not here: the inbox records a
    typed reply as a statement itself. A redacted row is left out, and so
    is one a statement already cites (recorded by an earlier run) or one
    whose ref is in *read*."""
    folder = home / "attention" / "workspace"
    try:
        paths = sorted(folder.glob("att-*.jsonl"))
    except OSError:
        return []
    try:
        cited = {
            str((row.get("source") or {}).get("message_ref"))
            for row in statements.list_statements(home)
            if isinstance(row.get("source"), dict)
        }
    except Exception:  # noqa: BLE001 -- an unreadable store cites nothing
        cited = set()
    floor = chrono.to_dt(since) if since else None
    out: list[dict] = []
    for path in paths:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        title = None
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if row.get("kind") == "header":
                title = row.get("title")
                continue
            if not (row.get("role") == "user" and row.get("origin") == "typed"
                    and row.get("kind") == "question"):
                continue
            if not isinstance(row.get("t"), int) or not isinstance(row.get("text"), str):
                continue
            at = chrono.to_dt(row.get("at"))
            if floor is not None and (at is None or at <= floor):
                continue
            ref = f"workspace:{path.stem}#T{row['t']}"
            if ref in cited or ref in read:
                continue
            text = row["text"]
            if len(text) > WORKSPACE_QUESTION_CHARS:
                text = text[: WORKSPACE_QUESTION_CHARS - 1] + "…"
            out.append({
                "ref": ref, "item": path.stem, "title": title, "at": row.get("at"), "text": text,
            })
    out.sort(key=lambda r: str(r.get("at") or ""))
    return out


def _committed_blob(home: Path, path: Path) -> tuple[str, str]:
    """``(ledger-relative path, its blob at HEAD)``; ValueError when the file
    is outside the ledger or not committed."""
    try:
        rel = path.resolve().relative_to(home.resolve()).as_posix()
    except ValueError as exc:
        raise ValueError(f"input path is outside the ledger: {path}") from exc
    blob = gitops._git(home, "rev-parse", f"HEAD:{rel}")  # noqa: SLF001
    if blob.returncode != 0 or not blob.stdout.strip():
        raise ValueError(f"input is not committed: {rel}")
    return rel, blob.stdout.strip()


def _record_identity(home: Path, entry: ledger_ops.QueueEntry) -> dict:
    """U3a (2026-09-27): a lesson input's identity is the RECORD's committed
    blob, not the analyst proposal's. A record edited after selection is a
    new version and needs a new decision; an analyst proposal written or
    rewritten beside it changes nothing.

    ``legacy_version``: the proposal blob, when the lesson has a committed
    proposal. Every run record written before this change keyed its
    dispositions by that blob, so a lesson applied, parked or abandoned
    then is still decided now (:func:`_eligible_lessons`) -- but not one
    REFUSED then, which gets one fresh attempt under this identity
    (:data:`_LEGACY_DECIDED_DISPOSITIONS`) -- and a lesson
    sent back then still shows as sent back (:func:`_returned_for`)."""
    rel, version = _committed_blob(home, entry.path)
    row = {
        "path": rel,
        "blob": version,
        "version": version,
        "record": entry.record.id,
        "kind": steward_inputs.INPUT_LESSON,
        # S-71 §4.1: the status the lesson had when this run selected it,
        # so a `status` refusal at apply time can tell "the lesson moved
        # on" from "the steward's own line does not fit". A row without
        # it (written before S-71) reads as "unknown".
        "record_status": entry.record.status,
    }
    try:
        _rel, legacy = _committed_blob(home, entry.proposal_path)
    except (ValueError, OSError):
        legacy = None
    if legacy is not None:
        row["legacy_version"] = legacy
    return row


#: What the legacy bridge (U3a) carries from a run record written under the
#: PROPOSAL identity: decided outcomes only. A `refused` disposition is the
#: machinery refusing a write, not a judgment on the lesson (live 2026-09-27:
#: two lessons refused over a secret-scan false positive since fixed in
#: b8e4ef0, stranded for ever) -- under the record identity such a lesson
#: gets one fresh attempt, and a refusal then is terminal as before.
_LEGACY_DECIDED_DISPOSITIONS = _DECIDED_DISPOSITIONS - {"refused"}


def _files_record(recipe: object, record_id: str) -> bool:
    """True when this committed case recipe's sheet holds a filing item
    (`rehome` / `rescope`) for *record_id*. "Holds one", not "holds only
    those": a lesson an `applied` case moved and that is still pending at
    the same version was only moved -- any item that decides a lesson
    changes its status, and a `revise` changes its version."""
    if not isinstance(recipe, dict):
        return False
    return any(
        isinstance(item, dict)
        and item.get("id") == record_id
        and item.get("verb") in _FILING_VERBS
        for item in recipe.get("items") or []
    )


def _defers_record(recipe: object, record_id: str) -> bool:
    """True when this committed case recipe's sheet holds a `defer` item for
    *record_id* (S-95). The mirror of :func:`_files_record`."""
    if not isinstance(recipe, dict):
        return False
    return any(
        isinstance(item, dict)
        and item.get("id") == record_id
        and item.get("verb") == "defer"
        for item in recipe.get("items") or []
    )


def _terminal_versions(
    home: Path,
    states: frozenset[str] = _DECIDED_DISPOSITIONS,
    *,
    defers_decide: bool = True,
    manifests: list[dict] | None = None,
) -> set[tuple[str, str]]:
    """Every ``(record, input version)`` a committed steward run decided.

    S-95 (2026-10-30): with ``defers_decide=False`` an `applied`
    row whose case DEFERRED the lesson (:func:`_defers_record`) is not a
    decision either: a deferral is a decision to look again on a date, and
    once that date passes the lesson is the steward's to decide again, with
    no manual `undefer`. :func:`_eligible_lessons` asks it that way. Under
    the record identity the deferral itself already makes a new version (it
    rewrites the record), so the skip changes nothing there; under the
    PROPOSAL identity a pre-U3a run recorded (the legacy bridge) the
    version is the proposal blob, which a deferral never touches, so
    without the skip such a lesson stayed decided for ever (live:
    lrn-f55e9e47 and lrn-e92861b2, deferred by run-3dfa8bebd36b on
    2026-09-22, still selected for nothing on 2026-10-28 after a manual
    `undefer`). The default keeps every other reader (the suspected-
    violation inputs) as it was.

    2026-10-06: an `applied` row whose case moved the lesson (a filing
    move, :func:`_files_record`) is not a decision: the lesson is still
    pending, in its new bucket, and needs one there. Since L8 a move also
    changes the record's version (its `moved` history entry), so this skip
    is what brings back a lesson moved project->project before that -- its
    bytes, and so its version, never changed.

    S-114 (P4): an input row may name further versions its one
    decision SETTLES (`settles`, :func:`_premise_moved_row`: a combined
    follow-up + premise input settles the follow-up's own version too).
    Each is terminal exactly when the row's own version is."""
    return set(
        _terminal_rows(home, states, defers_decide=defers_decide, manifests=manifests)
    )


def _terminal_rows(
    home: Path,
    states: frozenset[str] = _DECIDED_DISPOSITIONS,
    *,
    defers_decide: bool = True,
    manifests: list[dict] | None = None,
) -> dict[tuple[str, str], dict[str, str]]:
    """:func:`_terminal_versions` with its evidence (S-115, the
    stranded-lesson census): each decided ``(record, input version)`` maps to
    the ``{run, case, state}`` of the newest committed row that decided it, so
    the census can say WHICH run makes a queued lesson terminal. A version a
    row SETTLES (S-114 P4) carries that row's evidence."""
    terminal: dict[tuple[str, str], dict[str, str]] = {}
    for manifest in (committed_manifests(home) if manifests is None else manifests):
        recipes = manifest.get("cases") or {}
        for packet in manifest.get("packets") or []:
            if not isinstance(packet, dict):
                continue
            settles = _settled_versions(packet)
            for rid, disposition in (packet.get("dispositions") or {}).items():
                if not isinstance(disposition, dict):
                    continue
                if disposition.get("state") in states:
                    if disposition.get("state") == "applied" and _files_record(
                        recipes.get(disposition.get("case")), str(rid)
                    ):
                        continue
                    if (
                        not defers_decide
                        and disposition.get("state") == "applied"
                        and _defers_record(recipes.get(disposition.get("case")), str(rid))
                    ):
                        continue
                    version = disposition.get("input_version")
                    if isinstance(rid, str) and isinstance(version, str):
                        evidence = {
                            "run": str(manifest.get("run_id") or ""),
                            "case": str(
                                disposition.get("case")
                                or disposition.get("successor_case") or ""
                            ),
                            "state": str(disposition.get("state") or ""),
                        }
                        terminal[(rid, version)] = evidence
                        for settled in settles.get((rid, version), ()):
                            terminal[(rid, settled)] = dict(evidence)
    return terminal


def _settled_versions(packet: Mapping) -> dict[tuple[str, str], list[str]]:
    """``{(record, input version): [settled version, ...]}`` from a packet's
    input rows that carry `settles` (S-114, P4). The manifest
    keeps each input row whole, so the list persists beside the
    disposition that decides it."""
    out: dict[tuple[str, str], list[str]] = {}
    for row in packet.get("inputs") or []:
        if not isinstance(row, Mapping):
            continue
        settles = row.get("settles")
        rid, version = row.get("record"), row.get("version")
        if not (isinstance(settles, list) and isinstance(rid, str) and isinstance(version, str)):
            continue
        out.setdefault((rid, version), []).extend(
            str(item) for item in settles if isinstance(item, str)
        )
    return out


def _steward_filing_moves(home: Path) -> dict[str, int]:
    """record -> how many filing moves of it the steward's committed runs
    applied, at any version (so a `[revise, rehome]` pair each night is
    counted too). The overseer's own moves are not in a steward run record
    and are never counted; :func:`_last_mover` covers them."""
    moves: dict[str, int] = {}
    for manifest in committed_manifests(home):
        recipes = manifest.get("cases") or {}
        for packet in manifest.get("packets") or []:
            if not isinstance(packet, dict):
                continue
            for rid, disposition in (packet.get("dispositions") or {}).items():
                if (
                    isinstance(rid, str)
                    and isinstance(disposition, dict)
                    and disposition.get("state") == "applied"
                    and _files_record(recipes.get(disposition.get("case")), rid)
                ):
                    moves[rid] = moves.get(rid, 0) + 1
    return moves


def _last_mover(home: Path, record_id: str) -> str | None:
    """Who moved this lesson last: the ``by`` of the newest ``moved``
    history entry on its record (written by every move since L8), or
    `None` when it has none or cannot be read."""
    record = _find_record(home, record_id)
    if record is None:
        return None
    for entry in reversed(record.history or []):
        if isinstance(entry, dict) and entry.get("event") == "moved":
            by = entry.get("by")
            return str(by) if by is not None else None
    return None


def _steward_moves_on_record(home: Path, record_id: str) -> int:
    """How many ``moved`` history entries by the steward the lesson's
    record carries. This counts a steward move whatever became of the case
    that made it: a `[rehome, route]` case whose route the ledger refused
    ends `returned`, `unfinished` or `abandoned`, never `applied`, so the
    run records alone never count its move (the 6f9a33f review)."""
    record = _find_record(home, record_id)
    if record is None:
        return 0
    return sum(
        1
        for entry in record.history or []
        if isinstance(entry, dict)
        and entry.get("event") == "moved"
        and entry.get("by") == "steward"
    )


def _refiling_reason(home: Path, sheet_path: Path) -> str | None:
    """`scope-conflict` when this staged sheet would move a lesson that
    (a) the steward's committed runs have already moved
    `_FILING_MOVE_LIMIT` times, or (b) a person or the overseer moved last
    -- the steward never overrides their filing, however few moves it has
    made itself; else `None`. The case is then parked for the overseer (its
    sheet recorded, never applied), and the lesson stays pending where it
    is, decided at its version, until the overseer decides it.

    The steward's own count is the larger of its committed `applied` move
    rows (which still count a move made before moves wrote a `moved`
    entry) and the record's `moved` entries by the steward (which count a
    move inside a case that did not end `applied`)."""
    raw = _read_yaml(sheet_path)
    if not isinstance(raw, dict):
        return None
    filed = {
        str(item.get("id"))
        for item in raw.get("items") or []
        if isinstance(item, dict) and item.get("verb") in _FILING_VERBS
    }
    if not filed:
        return None
    moves = _steward_filing_moves(home)
    for rid in sorted(filed):
        count = max(moves.get(rid, 0), _steward_moves_on_record(home, rid))
        if count >= _FILING_MOVE_LIMIT:
            return _REFILING_PARKED_REASON
        last = _last_mover(home, rid)
        if last is not None and last != "steward":
            return _REFILING_PARKED_REASON
    return None


#: The states in which a run decided a lesson with what it was handed in
#: front of it. `abandoned` is not one: every attempt failed, and the lesson
#: went to the overseer unread.
_READ_DISPOSITIONS = _DECIDED_DISPOSITIONS - {"abandoned"}


def _inputs_read(manifests: Iterable[dict]) -> Iterator[Mapping]:
    """Every input row whose note or correction (`deferral`, `corrections`)
    has been used: a committed run decided the lesson with it, or still has
    the lesson open. A row the run dropped as held, sent back or gave up on
    decided nothing, so what it carried is offered again."""
    for manifest in manifests:
        for packet in manifest.get("packets") or []:
            if not isinstance(packet, dict):
                continue
            still_open = packet.get("phase") not in _TERMINAL_PACKET_PHASES
            dispositions = packet.get("dispositions") or {}
            for row in packet.get("inputs") or []:
                if not isinstance(row, Mapping):
                    continue
                ended = dispositions.get(row.get("record"))
                state = ended.get("state") if isinstance(ended, dict) else None
                if state in _READ_DISPOSITIONS or (
                    still_open and state not in _RUN_TERMINAL_DISPOSITIONS
                ):
                    yield row


def _notes_read(manifests: Iterable[dict]) -> set[str]:
    """The deferrals (their commits) whose note a run has used."""
    return {row["deferral"] for row in _inputs_read(manifests) if isinstance(row.get("deferral"), str)}


def _unread(note: steward_inputs.DeferralNote | None, read: set[str]) -> bool:
    """Whether *note* brings its lesson back before its date: the user's own
    words, and no run has used them. Told by the deferral's commit, never by
    a clock or the record's version: a run that keeps their date leaves a
    `note`, which rewrites the record."""
    return note is not None and note.writer == "human" and note.commit not in read


def unread_note_waits(home: Path, paths: Iterable[Path], manifests: list[dict]) -> bool:
    """Whether one of the selected lessons at *paths* is there for words of
    the user's that no run has used. That is new work by itself, however old
    the deferral: the last run may have started after it was written and
    still never have been handed it."""
    read: set[str] | None = None
    for path in paths:
        try:
            note = steward_inputs.deferral_note(home, Record.from_path(path))
        except (RecordError, OSError, gitops.GitOpsError):
            continue
        if note is not None:
            read = _notes_read(manifests) if read is None else read
            if _unread(note, read):
                return True
    return False


def _eligible_lessons(home: Path) -> list[tuple[ledger_ops.QueueEntry, dict]]:
    """Every queued (pending, not deferred) lesson whose current version no
    committed run has decided, oldest first, with its input row. A filing
    move decides nothing (:func:`_terminal_versions`), so a lesson the
    steward rehomed or rescoped is selected again by the next run, in its
    new bucket.

    U3a (2026-09-27): no analyst proposal is needed. The worker still
    writes proposals for now (U5 retires it); nothing here reads them
    except to recognise a version a run decided before this change.

    S-81 (2026-10-08): a lesson the overseer holds (`cases.held_lessons`)
    is not selected, whatever parked it; once the overseer's decision
    supersedes its parked case it is selected again if its version is
    still undecided.

    S-95 (2026-10-30): a lesson the steward DEFERRED is selected
    again once its deferral comes due, whichever identity the deferring run
    recorded (:func:`_terminal_versions`, ``defers_decide=False``); the
    queue itself (`ledger_ops.queue`) is what keeps it out until then. It
    is one queue entry, so it is offered once: a reconsider input for the
    same lesson wins (`run`'s ``reconsider_ids``), and a lesson a case
    covers or one no case covers differs only by its card line
    (:func:`_deferred_unresolved`), never by being selected twice.

    A lesson the USER put off with a note is selected before its date, once:
    their words are read the next night, not when the date comes
    (:func:`_unread`). Its row names the deferral, so the run's record says
    which note it was handed."""
    held = cases.held_lessons(home)
    manifests = committed_manifests(home)
    entries: list[ledger_ops.QueueEntry] = []
    now = ledger_ops._now(None)
    read = _notes_read(manifests)
    notes: dict[str, steward_inputs.DeferralNote] = {}
    for bucket in discover_buckets(home):
        for entry in ledger_ops.queue(bucket, include_deferred=True):
            if entry.record.id in held:
                continue
            try:
                note = steward_inputs.deferral_note(home, entry.record)
            except gitops.GitOpsError:
                continue  # it may carry the user's words: left for the next look, never decided without
            if domain.is_queued(entry.record, now) or _unread(note, read):
                entries.append(entry)
                if note is not None:
                    notes[entry.record.id] = note
    entries.sort(
        key=lambda entry: (
            chrono.to_dt(entry.record.created_at)
            or datetime.fromtimestamp(0, tz=timezone.utc),
            entry.record.id,
        )
    )
    terminal = _terminal_versions(home, defers_decide=False, manifests=manifests)
    legacy_terminal = _terminal_versions(
        home, _LEGACY_DECIDED_DISPOSITIONS, defers_decide=False, manifests=manifests
    )
    evidence = _terminal_rows(home, defers_decide=False, manifests=manifests)
    left_queued = {
        rid: disposition.get("left_queued_version")
        for previous in manifests for packet in previous.get("packets") or []
        for rid, disposition in (packet.get("dispositions") or {}).items()
        if isinstance(disposition, dict)
    }
    out: list[tuple[ledger_ops.QueueEntry, dict]] = []
    for entry in entries:
        try:
            identity = _record_identity(home, entry)
        except ValueError:
            continue
        rid = entry.record.id
        if rid in notes:
            identity["deferral"] = notes[rid].commit
        if identity["version"] == left_queued.get(rid):
            identity["previously_left_queued"] = True
        # S-110 (SK-C1): a lesson a skill rename carried to the
        # renamed skill's bucket, unchanged since, is the version it was;
        # decided then, it stays decided.
        carried = ledger_ops.carried_version(entry.record)
        legacy = identity.get("legacy_version")
        hits: list[tuple[str, str]] = [
            (rid, version) for version in (identity["version"], carried)
            if isinstance(version, str) and (rid, version) in terminal
        ]
        if isinstance(legacy, str) and (rid, legacy) in legacy_terminal:
            hits.append((rid, legacy))
        deciding = [evidence.get(key) or {"state": "decided"} for key in hits]
        # S-144: a row that HANDED the lesson to the overseer (`parked`,
        # `abandoned`) decided nothing itself. While the overseer holds the
        # lesson it is not in *entries* at all; here the hold has lifted (the
        # overseer's decision superseded the parked case) and the lesson is
        # still queued at the same version, so that decision never took
        # effect -- live 2026-11-08: the overseer's `route` of lrn-9aa1ff9c
        # was refused, and nothing looked at the lesson again. It is the
        # steward's once more, with a card line saying where it has been.
        if any(row["state"] not in _HANDOFF_DISPOSITIONS for row in deciding):
            continue
        if deciding:
            identity["reason"] = _returned_from_overseer(home, rid, deciding[0])
        # S-88: a deferred lesson no case covers says so on its card.
        reason = _deferred_unresolved(home, entry.record)
        if reason is not None:
            identity["reason"] = reason
        out.append((entry, identity))
    return out


#: S-144: the dispositions that hand a lesson to the overseer rather than
#: decide it. Each leaves a parked case that holds the lesson
#: (`cases.held_lessons`) until the overseer's decision supersedes it.
_HANDOFF_DISPOSITIONS = frozenset({"parked", "abandoned"})


def _returned_from_overseer(home: Path, record_id: str, row: Mapping[str, str]) -> str:
    """The card line of a lesson that comes back from the overseer still
    queued (S-144): which run handed it over, which case the overseer
    answered with, and what the ledger said to that case's lines."""
    final = row.get("case") or ""
    refusals: list[str] = []
    try:
        by_id = {
            str(item.get("case")): item
            for item in cases.list_cases(home, record_id=record_id, only_ok=True)
        }
        seen: set[str] = set()
        while final in by_id and by_id[final].get("superseded_by") and final not in seen:
            seen.add(final)
            final = str(by_id[final]["superseded_by"])
        if final:
            application = cases.show(home, final, evidence_only=False).sections.get(
                "Application", ""
            )
            refusals = [
                " ".join(line.split())[:400]
                for line in application.splitlines()
                if record_id in line and "refused" in line
            ]
    except Exception:  # noqa: BLE001 -- the card line is context, never a gate
        refusals = []
    text = (
        f"Run {row.get('run') or '?'} handed this lesson to the overseer "
        f"({row.get('state')}); the overseer's answer"
        + (f" ({final})" if final else "")
        + " left it in the queue, so it is yours again. Decide it now, by a different "
        "line than the one that failed"
    )
    if refusals:
        text += ": " + "; ".join(refusals[-2:])
    return text + "."


@dataclass(frozen=True)
class Stranded:
    """One queued lesson the steward will never select (S-115):
    not an input of any kind, not held by the overseer, and not in an
    unfinished run. ``reason`` is one plain line; ``run``/``case``/``state``/
    ``version`` name the committed row that makes it terminal, when one does."""

    record: str
    bucket: str
    created_at: str | None
    reason: str
    run: str | None = None
    case: str | None = None
    state: str | None = None
    version: str | None = None

    def as_dict(self) -> dict[str, str | None]:
        return {
            "record": self.record, "bucket": self.bucket, "created_at": self.created_at,
            "reason": self.reason, "run": self.run, "case": self.case,
            "state": self.state, "version": self.version,
        }


def _unfinished_inputs(manifests: list[dict]) -> set[str]:
    """Every record an unfinished committed run selected: the run will
    decide (or close out) each when it is next attempted."""
    found: set[str] = set()
    for manifest in manifests:
        if manifest.get("status") == "complete":
            continue
        for packet in manifest.get("packets") or []:
            if not isinstance(packet, dict):
                continue
            for row in packet.get("inputs") or []:
                if isinstance(row, dict) and isinstance(row.get("record"), str):
                    found.add(row["record"])
            for rid in packet.get("records") or []:
                if isinstance(rid, str):
                    found.add(rid)
    return found


def stranded_lessons(home: Path | str) -> list[Stranded]:
    """THE census of the positive selection invariant (S-115,
    `02-schema.md` §3a.8): every queued lesson (pending, its deferral not in
    the future, in any bucket) is selectable -- an eligible `lesson` input or
    a `reconsider` input -- or held by the overseer (`cases.held_lessons`), or
    an input of an unfinished committed run. Anything else is STRANDED: no
    steward run will ever take it, and nothing else looks at it while the
    steward owns the queue.

    Selection is a negative set (a lesson is skipped when a committed run's
    disposition matches it), so a new skip rule can strand a lesson in
    silence: live, `lrn-e92861b2` and `lrn-f55e9e47` sat 55 days because a
    pre-U3a deferral counted as a decision for ever (cured by S-95, found by a
    person). This census finds the class, whatever the rule: it reads the
    same selections the run reads, so a stranded row is a defect in the
    selection code or a state the code never meant to leave, and the reason
    names the committed row (run, case, state, version) that makes the lesson
    terminal, or says the record's identity could not be read.

    Read-only; about the cost of one `_eligible_lessons` call. Oldest first.
    """
    home = Path(home)
    held = cases.held_lessons(home)
    manifests = committed_manifests(home)
    in_runs = _unfinished_inputs(manifests)
    selectable = {entry.record.id for entry, _row in _eligible_lessons(home)}
    selectable |= {entry.record.id for entry, _card in _reconsider_proposals(home)[0]}
    queued: list[tuple[ledger_ops.QueueEntry, str]] = []
    for bucket in discover_buckets(home):
        for entry in ledger_ops.queue(bucket):
            rid = entry.record.id
            if rid in selectable or rid in held or rid in in_runs:
                continue
            queued.append((entry, f"{bucket.scope}:{bucket.name}"))
    if not queued:
        return []
    queued.sort(
        key=lambda pair: (
            chrono.to_dt(pair[0].record.created_at)
            or datetime.fromtimestamp(0, tz=timezone.utc),
            pair[0].record.id,
        )
    )
    # Evidence: the current rule first, then the rules the selection has
    # used before (a deferral counted as a decision; the legacy bridge), so
    # the reason names the row whichever rule made the lesson terminal.
    rules = (
        _terminal_rows(home, defers_decide=False, manifests=manifests),
        _terminal_rows(home, _LEGACY_DECIDED_DISPOSITIONS, defers_decide=False, manifests=manifests),
        _terminal_rows(home, manifests=manifests),
    )
    out: list[Stranded] = []
    for entry, bucket_label in queued:
        rid = entry.record.id
        created = entry.record.created_at
        created_text = str(created) if created is not None else None
        try:
            identity = _record_identity(home, entry)
        except (ValueError, OSError) as exc:
            out.append(Stranded(
                rid, bucket_label, created_text,
                f"identity unreadable: {_short_cause(exc)}",
            ))
            continue
        versions = [identity.get("version"), identity.get("legacy_version")]
        found: tuple[str, dict[str, str]] | None = None
        for rows in rules:
            for version in versions:
                if isinstance(version, str) and (rid, version) in rows:
                    found = (version, rows[(rid, version)])
                    break
            if found is not None:
                break
        if found is None:
            out.append(Stranded(
                rid, bucket_label, created_text,
                "not selected, and no committed run decided it (the selection skips it "
                "for a reason the census cannot name)",
                version=identity.get("version"),
            ))
            continue
        version, row = found
        which = "proposal" if version == identity.get("legacy_version") else "record"
        out.append(Stranded(
            rid, bucket_label, created_text,
            f"terminal by {row['run']} (case {row['case'] or '?'}, {row['state']}) at its "
            f"{which} version {version[:12]}",
            run=row["run"] or None, case=row["case"] or None,
            state=row["state"] or None, version=version,
        ))
    return out


def _find_record(home: Path, record_id: str) -> Record | None:
    try:
        return Record.from_path(ledger_ops.find_record_path(home, record_id))
    except (ledger_ops.LedgerOpsError, RecordError, OSError):
        return None


#: What every row carries; ``moment`` and ``line_format`` find its line again.
_FIRE_KEYS = ("nonce", "ts", "outcome", "origin", "record", "presence", "moment", "line_format")
#: What an occasion's row carries beside that: the second reader's view of it.
_OCCASION_KEYS = ("result", "found_by", "checked", "hook_silent", "occurred_at")


def _suspected_violation_inputs(home: Path, exclude: set[str] | None = None) -> list[dict]:
    """U3a (2026-09-27; the user's (b), 2026-09-26 19:32): one input per
    ROUTED record that unhandled `suspected-violation` fires name. Its
    version is its events' nonces (:func:`steward_inputs.fires_version`),
    so a run that decided those events -- applied, parked, refused or
    abandoned -- is never offered them again, and a later fire makes a
    new version. An event a record entry already handled
    (`confirm-recurrence` / `dismiss-suspect` wrote its nonce) is dropped
    before the version is taken. A lesson the overseer holds is not
    offered (S-81).

    A lesson's occasions join the same input when together they say the
    lesson has to change (:func:`steward_inputs.occasion_findings`). They
    leave the 30-day window one by one, which would make the set of them a
    new version, so each is asked about by its own nonce: one a run decided
    never brings the lesson back. The row ``settles`` the version its other
    fires would have alone, so those are not offered twice either."""
    events_read = telemetry.read_events(home)
    found = steward_inputs.suspected_violations(home, _find_record, events_read)
    occasions = occasion_states.summary(home, events=events_read)
    if not found and not occasions.might_change():
        return []
    terminal = _terminal_versions(home)
    decided = {
        (rid, nonce) for rid, version in terminal
        if version.startswith(steward_inputs.FIRES_PREFIX)
        for nonce in version[len(steward_inputs.FIRES_PREFIX):].split(",")
    }
    changes = steward_inputs.occasion_findings(home, _find_record, occasions, decided)
    if not found and not changes:
        return []
    held = cases.held_lessons(home)
    out: list[dict] = []
    for rid in sorted({*found, *changes}):
        if (exclude and rid in exclude) or rid in held:
            continue
        fires, change = found.get(rid, []), changes.get(rid)
        if fires and (rid, steward_inputs.fires_version(fires)) in terminal:
            fires = []
        events = [*fires, *(change["events"] if change else ())]
        if not events:
            continue
        version = steward_inputs.fires_version(events)
        out.append({
            "path": f"telemetry:fire/{rid}",
            "blob": version,
            "version": version,
            "record": rid,
            "kind": steward_inputs.INPUT_SUSPECTED_VIOLATION,
            "record_status": "routed",
            "events": [
                {key: event.get(key) for key in (
                    *_FIRE_KEYS, *(_OCCASION_KEYS if occasion_states.is_occasion(event) else ()),
                ) if key in event} | ({"fire_nonce": event["fire_nonce"]} if event.get("fire_nonce") else {})
                for event in events
            ],
            **({"occasions": {key: change[key] for key in ("state", "sentence", "earlier")}} if change else {}),
            **({"settles": [steward_inputs.fires_version(fires)]} if change and fires else {}),
        })
    return out


def _premise_predecessor(home: Path, record_id: str) -> str | None:
    """The case a `premise-moved` decision of *record_id* supersedes: the
    newest case that covers it (:func:`_covering_cases` -- the apply-time
    test, so the runner never fills in a predecessor the ledger would
    refuse), or `None` when no case does (a lesson routed before cases
    existed).

    S-114 (u6 "an extract case becomes the newest covering
    case"): a records-only case (an extract or review case: `kind:
    resolution`, `no-action`, no `supersedes`) decided nothing about what
    the lesson says, so the newest covering case whose outcome DID
    (`steward_inputs._DECIDING_OUTCOMES`: the routing case, a rewrite) is
    preferred; only when none covers it is the newest covering case of any
    outcome taken. Otherwise a later reconsider would supersede the extract
    case and leave the routing case standing."""
    covering = _covering_cases(home, record_id)
    if not covering:
        return None
    rows = cases.list_cases(home, record_id=record_id, only_ok=True)
    opened = {str(row.get("case")): str(row.get("opened_at") or "") for row in rows}
    outcome = {str(row.get("case")): row.get("outcome") for row in rows}
    deciding = [
        case_id for case_id in covering
        if outcome.get(case_id) in steward_inputs._DECIDING_OUTCOMES  # noqa: SLF001
    ]
    return max(deciding or covering, key=lambda case_id: (opened.get(case_id, ""), case_id))


#: The card line a `premise-moved` input from a closed follow-up carries.
_FOLLOWUP_MOVED_REASON = (
    "This lesson's follow-up was closed after the lesson was last decided: what it "
    "waited on has happened. Decide whether the lesson is still true as written."
)
#: ... and one whose written premises moved (S-104).
_PREMISE_MOVED_REASON = (
    "Something this lesson rests on was observed to have changed since it was last "
    "decided ({ids}). Decide whether the lesson is still true as written."
)


def _premise_moved_reason(followup: bool, moved_ids: list[str]) -> str:
    """The card line: the follow-up's, the premises', or both."""
    parts = []
    if moved_ids:
        parts.append(_PREMISE_MOVED_REASON.format(ids=", ".join(moved_ids)))
    if followup:
        parts.append(_FOLLOWUP_MOVED_REASON)
    if len(parts) < 2:
        return " ".join(parts)
    # both: one "Decide ..." sentence, the follow-up's, at the end
    return parts[0].rsplit(" Decide", 1)[0] + " " + parts[1]


def _followup_item(moved: steward_inputs.MovedFollowup) -> dict:
    """A closed follow-up as the input's `moved` item (U3)."""
    return {"source": "follow-up-done", "done_at": moved.done_on.isoformat()} | {
        key: str(moved.done[key])
        for key in ("action", "unblocks_on", "note", "done_note")
        if moved.done.get(key) is not None
    }


def _premise_moved_inputs(
    home: Path, exclude: set[str] | None = None, *, capped: bool = True,
    manifests: list[dict] | None = None,
) -> list[dict]:
    """S-104 and S-104 (premise-check design U3, U4):
    one `premise-moved` input per ROUTED lesson where something it rests on
    moved -- its follow-up was closed after the lesson was last decided
    (:func:`steward_inputs.moved_followups`: the live trigger and the
    one-time pass for the follow-ups closed before it existed, by one
    predicate), or one of its written premises moved
    (:func:`steward_inputs.moved_premises`, which reads the daily sweep's
    :func:`premise_sweep.confirmed_moves`). One lesson is one input: a
    closed follow-up that still stands rides along with a later premise
    move.

    The version (:func:`steward_inputs.premise_moved_version`) is
    `premise:<12 hex>`, a hash of the closed follow-up block and the moved
    premises, so a run that decided it -- applied, parked, refused or
    abandoned -- never sees it again, and a new move is a new input. A
    lesson the overseer holds is not offered (S-81); a lesson another input
    of the run already names is not offered twice (it waits for the next
    run). Only a case that decided what the lesson says (placed, moved,
    rewrote or retired it, not parked) opened on a later day than the
    closing takes a closed follow-up out of the list
    (:func:`steward_inputs.last_decision`). At most
    `steward_inputs.PREMISE_MOVED_PER_RUN` UNITS (one lesson, or one whole
    `@intact` group, below), the longest-moved first; a unit is never cut.
    Off when `premises.enabled` is false. *manifests*: the committed steward
    manifests the caller has already read (the due check reads them once
    per tick).

    A broken probe is not an input by itself: every brief of the lesson
    shows it (:func:`steward_inputs.broken_probes`).

    S-104: *capped* false returns every unit's rows, the
    ones past the nightly cap included. The backfill reads
    :func:`_premise_moved_unit_lists` instead, which also names the lessons
    of a group that waits whole (:func:`_premise_inputs`).

    S-104: a placement premise the sweep confirmed as failing
    (:func:`steward_inputs.placement_moves`: `@reach`, `@writable`,
    `@intact`) is a mover too, and joins the version like a written one,
    with its `basis` (fix round 2) in place of a baseline's time.
    The lessons of one managed block that carry an `@intact` mover are a
    GROUP (02 §3a.10.3): offered together or not at all -- when an earlier
    input of the run takes one of them, or the overseer holds one, the
    whole group waits -- and counted as one against the nightly cap."""
    units, _undecided = _premise_moved_unit_lists(home, exclude, manifests=manifests)
    kept = units[: steward_inputs.PREMISE_MOVED_PER_RUN] if capped else units
    return [row for unit in kept for row in unit]


def _premise_moved_unit_lists(
    home: Path, exclude: set[str] | None = None, *, manifests: list[dict] | None = None,
) -> tuple[list[list[dict]], set[str]]:
    """The work of :func:`_premise_moved_inputs` before its cap: the units
    (one lesson, or one `@intact` group) oldest first, uncapped, and the
    id of EVERY lesson with an undecided move -- also one whose group waits
    whole because an earlier input of the run took another of its lessons.
    The backfill (:func:`_premise_inputs`) leaves all of those out, so a
    lesson whose move waits is never offered to have its premises written
    meanwhile (u6 open question to U8, settled at the 2026-10-31
    integration: the cap counts units, not rows)."""
    if not steward_inputs.premises_enabled(home):
        return [], set()
    followups = {moved.record_id: moved for moved in steward_inputs.moved_followups(home)}
    premise_moves = steward_inputs.moved_premises(home)
    placement = steward_inputs.placement_moves(home)
    if not followups and not premise_moves and not placement:
        return [], set()
    terminal = _terminal_versions(home, manifests=manifests)
    held = cases.held_lessons(home)
    rows: dict[str, tuple[str, dict]] = {}
    for rid in sorted(set(followups) | set(premise_moves) | set(placement)):
        if rid in held:
            continue
        followup = followups.get(rid)
        # S-114 (P4): a follow-up a committed run already settled
        # -- alone, or inside a combined input (`settles`) -- neither comes
        # back by itself nor rides along with a later premise move.
        if followup is not None and (
            rid, steward_inputs.premise_moved_version(followup_done=followup.done)
        ) in terminal:
            followup = None
        built = _premise_moved_row(
            home, rid, followup, premise_moves.get(rid), placement.get(rid)
        )
        if built is not None and (rid, built[1]["version"]) not in terminal:
            rows[rid] = built
    return _premise_moved_units(rows, placement, exclude or set(), held), set(rows)


def _premise_moved_row(
    home: Path,
    rid: str,
    followup: steward_inputs.MovedFollowup | None,
    found: steward_inputs.PremiseMoves | None,
    placed: steward_inputs.PlacementMoves | None,
) -> tuple[str, dict] | None:
    """One lesson's `premise-moved` input row and when its oldest mover was
    first seen (:func:`_premise_moved_inputs`), or ``None`` when nothing
    moved."""
    written = list(found.items) if found is not None else []
    placements = list(placed.items) if placed is not None else []
    if followup is None and not written and not placements:
        return None
    movers = written + placements
    # A written premise hashes with its baseline's time (S-104,
    # so a value that returns after two decisions is a new version); a
    # placement premise has no baseline and is judged by its failing state,
    # so it hashes the premise, that state's value hash and what the
    # failure is a failure OF (`basis`, fix round 2: the placement's
    # `routed_at`, or the managed block's last compile-record write). A
    # reroute or a restore changes the basis, so the same failing value
    # seen again after one is a new version; a park or a refusal does not.
    version = steward_inputs.premise_moved_version(
        followup_done=followup.done if followup is not None else None,
        moved=[(item["premise"], item["value_sha"], item["recorded_at"]) for item in written]
        + [
            (item["premise"], item["value_sha"], *([item["basis"]] if item.get("basis") else []))
            for item in placements
        ],
    )
    moved = ([_followup_item(followup)] if followup is not None else []) + movers
    row: dict = {
        "path": f"followup-done:{rid}" if not movers else f"premise-moved:{rid}",
        "blob": version,
        "version": version,
        "record": rid,
        "kind": steward_inputs.INPUT_PREMISE_MOVED,
        "record_status": "routed",
        "reason": _premise_moved_reason(
            followup is not None, [str(item["premise"]) for item in movers]
        ),
        "moved": moved,
    }
    if followup is not None and movers:
        # S-114 (P4): one decision of a combined input settles
        # both. The follow-up-alone version is recorded beside this row so
        # :func:`_terminal_versions` marks it decided with this one.
        row["settles"] = [
            steward_inputs.premise_moved_version(followup_done=followup.done)
        ]
    predecessor = _premise_predecessor(home, rid)
    if predecessor:
        row["predecessor"] = predecessor
    since = [found.since] if written and found is not None and found.since else []
    if placements and placed is not None:
        since.append(placed.since)
    if followup is not None:
        since.append(f"{followup.done_on.isoformat()}T00:00:00Z")
    return (min(since) if since else ""), row


def _premise_moved_units(
    rows: Mapping[str, tuple[str, dict]],
    placement: Mapping[str, steward_inputs.PlacementMoves],
    exclude: set[str],
    held: Iterable[str],
) -> list[list[dict]]:
    """S-104: the rows of :func:`_premise_moved_inputs` in
    units -- one lesson, or one `@intact` group (every placed lesson whose
    `@intact` mover names the same managed block, offered or not as one) --
    oldest first, each unit a list of rows; the caller applies the cap of
    `steward_inputs.PREMISE_MOVED_PER_RUN` units. A
    group any lesson of which another input of the run takes (*exclude*) or
    the overseer holds (*held*) waits whole. Each `@intact` mover names the
    group's other lessons (`members`), which its brief lists, and says when
    no one case covers them (`cases_differ`: the group is decided in a
    `kind: resolution` case, :func:`_split_intact_members`)."""
    held_ids = set(held)
    groups: dict[str, list[str]] = {}
    for rid, found in sorted(placement.items()):
        for item in found.items:
            if item.get("premise") == "@intact" and item.get("group"):
                groups.setdefault(str(item["group"]), []).append(rid)
    grouped = {rid for members in groups.values() for rid in members}
    units: list[tuple[str, str, list[dict]]] = []
    for group, members in groups.items():
        if any(rid in exclude or rid in held_ids for rid in members):
            continue
        offered_ids = [rid for rid in members if rid in rows]
        offered = [rows[rid] for rid in offered_ids]
        if not offered:
            continue
        # Fix round 1 (gate MAJOR 1): when no ONE case covers the group's
        # lessons, its one case is a `kind: resolution` case; the brief says so.
        cases_differ = len({str(row.get("predecessor") or "") for _s, row in offered}) > 1
        for _since, row in offered:
            for item in row["moved"]:
                if item.get("source") == "placement" and item.get("premise") == "@intact":
                    item["members"] = list(offered_ids)
                    if cases_differ:
                        item["cases_differ"] = True
        units.append((min(since for since, _row in offered), group, [r for _s, r in offered]))
    for rid, (since, row) in rows.items():
        if rid in grouped or rid in exclude:
            continue
        units.append((since, rid, [row]))
    units.sort(key=lambda unit: (unit[0], unit[1]))
    return [members for _since, _key, members in units]


# ------------------------- premise-extract: the backfill (S-104)

#: The card line of a `premise-extract` input.
_PREMISE_EXTRACT_REASON = (
    "This placed lesson records no premises, so nothing can notice when what it rests on "
    "changes. Write them; the placement stands."
)


def _committed_blobs(home: Path, paths: Iterable[Path]) -> dict[Path, str]:
    """``{path: its blob at HEAD}`` for each of *paths* that is committed,
    from ONE `git ls-tree` (the backfill's candidates are many, and the
    scheduler's due check reads them on every tick; `_committed_blob` is
    one git call per file). A path outside the ledger or not committed is
    absent; a git failure gives ``{}``, which offers nothing (an input
    needs a committed version)."""
    root = home.resolve()
    rels: dict[str, Path] = {}
    for path in paths:
        try:
            rels[path.resolve().relative_to(root).as_posix()] = path
        except ValueError:
            continue
    if not rels:
        return {}
    try:
        proc = gitops._git(home, "ls-tree", "-r", "-z", "HEAD", "--", *sorted(rels))  # noqa: SLF001
    except gitops.GitOpsError:
        return {}
    if proc.returncode != 0:
        return {}
    out: dict[Path, str] = {}
    for entry in proc.stdout.split("\0"):
        meta, tab, rel = entry.partition("\t")
        fields = meta.split()
        if tab and len(fields) == 3 and fields[1] == "blob" and rel in rels:
            out[rels[rel]] = fields[2]
    return out


def _extract_order(home: Path, rows: list[tuple[Record, dict]]) -> list[tuple[Record, dict]]:
    """*rows* in the backfill's order (design D10): environment-specific
    lessons, then those a covering case says what would change, then the
    rest (`steward_inputs.extract_rank`); in each rank the longest-placed
    first, then by id. The case index is read once for all of them."""
    covering = steward_inputs.covering_cases(home, [record.id for record, _row in rows])
    floor = datetime.fromtimestamp(0, tz=timezone.utc)
    keyed = []
    for record, row in rows:
        routing = record.routing if isinstance(record.routing, dict) else {}
        rank = steward_inputs.extract_rank(home, record, covering.get(record.id, []))
        placed = chrono.to_dt(routing.get("routed_at")) or floor
        keyed.append(((rank, placed, record.id), record, row))
    keyed.sort(key=itemgetter(0))
    return [(record, row) for _key, record, row in keyed]


def _premise_extract_inputs(
    home: Path, exclude: set[str] | None = None,
    *, limit: int | None = None, ordered: bool = True,
) -> list[dict]:
    """S-104 (premise-check design D10; 02 §3a.10.7): one
    `premise-extract` input per ROUTED lesson with no `premises` field
    (`steward_inputs.routed_without_premises`; `premises: []` is a decision
    and is never offered), so the steward writes what it rests on.

    Its version is ``extract:<the record file's committed blob>``: a run
    that decided it -- applied, parked, refused or abandoned -- never sees
    that version again, an applied `premises set` changes the record so it
    is no longer a candidate, and a record that changes for any other
    reason is a new version. The prefix keeps the identity apart from a
    `lesson` input's bare blob. A lesson the overseer holds is not offered
    (S-81); neither is one *exclude* names (an earlier input of the run, or
    a `premise-moved` input waiting under its nightly cap,
    :func:`_premise_inputs`). A record that is not committed waits.

    At most `premises.backfill_per_night` rows (tier C, default 10; 0
    pauses the backfill), and *limit* when smaller, in the order of
    :func:`_extract_order`. *ordered* false skips the ordering's case reads
    -- the scheduler's due check asks only whether any row exists. Off
    when `premises.enabled` is false."""
    if not steward_inputs.premises_enabled(home):
        return []
    cap = steward_inputs.premise_backfill_per_night(home)
    if limit is not None:
        cap = min(cap, limit)
    if cap <= 0:
        return []
    found = steward_inputs.routed_without_premises(home)
    if not found:
        return []
    held = cases.held_lessons(home)
    found = [
        (path, record) for path, record in found
        if record.id not in held and not (exclude and record.id in exclude)
    ]
    if not found:
        return []
    blobs = _committed_blobs(home, [path for path, _record in found])
    terminal = _terminal_versions(home)
    rows: list[tuple[Record, dict]] = []
    for path, record in found:
        blob = blobs.get(path)
        if blob is None:
            continue
        version = f"extract:{blob}"
        if (record.id, version) in terminal:
            continue
        # S-110 (SK-C1): a lesson a skill rename carried is the
        # version it was before the move.
        carried = ledger_ops.carried_version(record)
        if carried is not None and (record.id, f"extract:{carried}") in terminal:
            continue
        rows.append((record, {
            "path": f"premise-extract:{record.id}",
            "blob": version,
            "version": version,
            "record": record.id,
            "kind": steward_inputs.INPUT_PREMISE_EXTRACT,
            "record_status": "routed",
            "reason": _PREMISE_EXTRACT_REASON,
        }))
    if ordered:
        rows = _extract_order(home, rows)
    return [row for _record, row in rows[:cap]]


def _premise_extract_candidates(
    home: Path, terminal: set[tuple[str, str]] | None = None,
) -> set[str]:
    """The ids of the routed lessons that are still `premise-extract`
    candidates: no `premises` key, and an extract version no committed run
    decided (an uncommitted record waits, and counts). Its extract is its
    look, so rotation never offers it (S-114). A lesson whose
    extract version is terminal without premises being written (a parked,
    refused or abandoned extract) is NOT a candidate: rotation picks it up
    (the u6 open item)."""
    found = steward_inputs.routed_without_premises(home)
    if not found:
        return set()
    blobs = _committed_blobs(home, [path for path, _record in found])
    terminal = _terminal_versions(home) if terminal is None else terminal
    return {
        record.id for path, record in found
        if blobs.get(path) is None or (record.id, f"extract:{blobs[path]}") not in terminal
    }


# ------------------------- premise-review: the rotation (S-114)

#: The card line of a `premise-review` input brought by its age ...
_PREMISE_REVIEW_REASON = (
    "This placed lesson is re-read about once every {days} days, and its last look is "
    "that old. Nothing was observed to change: check that every sentence is still true "
    "and still relevant, and that its premises would notice the next change."
)
#: ... and one brought by a broken probe.
_PREMISE_REVIEW_BROKEN_REASON = (
    "A probe of this placed lesson could not observe anything on its last three daily "
    "checks. Fix or drop the probe, and re-read the lesson while it is here."
)


@dataclass(frozen=True)
class _ReviewCandidate:
    """One lesson the rotation would offer, before the nightly cap: its
    order key, its input row, how many days it counts toward the due
    check's grace test (*overdue*: a broken-probe review counts from its
    last look), and how many days it is past the age at which the rotation
    would have offered it anyway (*past_due*: what `doctor` and the
    overseer's facts call "overdue"; for a broken-probe review
    ``max(age - period, 0)``, since how long the probe has been broken is
    not kept -- the sweep cache holds three observations). Fix round 1
    (gate MINOR 3): one number for both made a broken probe on a lesson
    last looked at more than a period ago read as "the steward is not
    running"."""

    key: tuple
    row: dict
    overdue: int
    past_due: int


def _premise_review_candidates(
    home: Path, exclude: set[str] | None = None, *,
    today: date | None = None, manifests: list[dict] | None = None,
    cache_dir: Path | None = None,
) -> tuple[list[_ReviewCandidate], int, int]:
    """Every lesson the rotation would offer tonight, in order, uncapped,
    with the period and the number of live placed lessons (for the `auto`
    quota). See 02 §3a.10.4 "Periodic re-reading".

    Due: a live placed lesson whose last look (:func:`steward_inputs.
    last_reviews`) is at least `premises.rotation_days` old, its version
    ``review:<last-look day>:<cycle>`` undecided; or, whatever its age, one
    with a broken probe (:func:`steward_inputs.broken_probes`), its version
    ``review:broken:…`` undecided. Never: a lesson the overseer holds
    (S-81), one *exclude* names (an earlier input of the run), one with an
    undecided `premise-moved` input (taken tonight or waiting past its cap),
    one that is still a `premise-extract` candidate
    (:func:`_premise_extract_candidates`). Order: broken probe, then no
    probe, then the rest (:func:`steward_inputs.review_rank`); in each the
    longest since its last look first, then by id. A broken lesson is
    `age` days past due (it is due from its last look); an age-due one
    `age - period`. Off with `premises.enabled` false or a period of 0.
    *cache_dir* is the sweep's cache (default: the ledger's own), where the
    broken probes are read."""
    from . import premise_sweep  # late: the sweep imports serve, serve the steward

    if not steward_inputs.premises_enabled(home):
        return [], 0, 0
    days = steward_inputs.premise_rotation_days(home)
    if days <= 0:
        return [], days, 0
    placed, _unparseable = premise_sweep.routed_lessons(home)
    if not placed:
        return [], days, 0
    today = today or datetime.now(timezone.utc).date()
    exclude = exclude or set()
    held = cases.held_lessons(home)
    terminal = _terminal_versions(home, manifests=manifests)
    _units, moving = _premise_moved_unit_lists(home, manifests=manifests)
    extracting = _premise_extract_candidates(home, terminal)
    history = premise_sweep.read_history(
        cache_dir if cache_dir is not None else premise_sweep.default_cache_dir(home)
    )
    broken = steward_inputs.broken_probes(
        home, placed=[(bucket, record) for bucket, record in placed if record.premises],
        history=history,
    )
    looks = steward_inputs.last_reviews(home, [record for _bucket, record in placed])
    floor = datetime.fromtimestamp(0, tz=timezone.utc)
    out: list[_ReviewCandidate] = []
    for _bucket, record in placed:
        rid = record.id
        if rid in held or rid in exclude or rid in moving or rid in extracting:
            continue
        last, by = looks.get(rid, (None, ""))
        last_day = (last or floor).astimezone(timezone.utc).date()
        age = max(chrono.calendar_days(last_day, today), 0)
        broken_items = broken.get(rid) or []
        version = None
        overdue = 0
        past_due = 0
        if broken_items:
            version = steward_inputs.review_broken_version(
                record, [str(item.get("premise")) for item in broken_items]
            )
            if (rid, version) in terminal:
                version = None  # decided: the lesson waits for its age, below
            else:
                overdue = age
                past_due = max(age - days, 0)
        rank = steward_inputs.review_rank(record, version is not None)
        if version is None:
            cycle = steward_inputs.review_cycle(last_day, today, days)
            if cycle < 1:
                continue
            version = steward_inputs.review_version(last_day, cycle)
            if (rid, version) in terminal:
                continue
            overdue = past_due = age - days
        out.append(_ReviewCandidate(
            key=(rank, last or floor, rid),
            row={
                "path": f"premise-review:{rid}",
                "blob": version,
                "version": version,
                "record": rid,
                "kind": steward_inputs.INPUT_PREMISE_REVIEW,
                "record_status": "routed",
                "reason": (
                    _PREMISE_REVIEW_BROKEN_REASON
                    if rank == steward_inputs.REVIEW_RANK_BROKEN
                    else _PREMISE_REVIEW_REASON.format(days=days)
                ),
                "review": {
                    "rank": steward_inputs.REVIEW_RANK_NAMES[rank],
                    "last_look": last.strftime(chrono.ISO_FORMAT) if last else "",
                    "looked_by": by,
                    "age_days": age,
                    "period": days,
                    "has_premises": record.premises is not None,
                    **({"broken": sorted(str(i.get("premise")) for i in broken_items)}
                       if rank == steward_inputs.REVIEW_RANK_BROKEN else {}),
                },
            },
            overdue=overdue,
            past_due=past_due,
        ))
    out.sort(key=lambda candidate: candidate.key)
    return out, days, len(placed)


def _premise_review_inputs(
    home: Path, exclude: set[str] | None = None, *, today: date | None = None,
) -> list[dict]:
    """S-114 (premises design P1): the `premise-review` rows one
    run takes -- :func:`_premise_review_candidates` under the nightly quota
    `premises.rotation_per_night` (`auto`: ceil(live placed lessons /
    rotation_days) + 1). Offered last, after `premise-extract`."""
    found, days, placed = _premise_review_candidates(home, exclude, today=today)
    if not found:
        return []
    cap = steward_inputs.premise_rotation_per_night(home, placed, days)
    return [candidate.row for candidate in found[:cap]]


def _premise_review_overdue(
    home: Path, *, today: date | None = None, manifests: list[dict] | None = None,
) -> bool:
    """Whether a due review makes the steward due BY ITSELF: the oldest is
    at least `steward_inputs.ROTATION_GRACE_DAYS` days past due. Until
    then reviews ride along with a run something else starts
    (`serve._steward_is_due`).

    Never while the nightly quota is 0 (`premises.rotation_per_night:
    '0'`): the run would take none of them and end `idle`, which arms no
    cooldown, so the next tick would start it again, every minute, for as
    long as the setting stood (fix round 1, gate MAJOR 1). Above 0, any
    due review counts, not only the first *quota* of them: a run started
    for one takes the first in order and drains the queue from the top."""
    found, days, placed = _premise_review_candidates(home, today=today, manifests=manifests)
    if not found or steward_inputs.premise_rotation_per_night(home, placed, days) <= 0:
        return False
    return any(candidate.overdue >= steward_inputs.ROTATION_GRACE_DAYS for candidate in found)


@dataclass(frozen=True)
class RotationStatus:
    """The rotation's state for `doctor` and the overseer's facts: the
    period (0: off), tonight's quota, how many lessons are due, the oldest
    one's days past due (:attr:`_ReviewCandidate.past_due`; `None` when
    none is due), and how many lessons a
    committed run reviewed (decided a `premise-review` input applied or
    parked) in the last 30 days."""

    period: int
    per_night: int
    due: int
    oldest_overdue: int | None
    reviewed_30d: int


def premise_rotation_status(
    home: Path, *, today: date | None = None, cache_dir: Path | None = None,
) -> RotationStatus:
    """:class:`RotationStatus` on *today* (default: now), the broken probes
    read from the sweep cache *cache_dir* (default: the ledger's own).
    Reads only."""
    today = today or datetime.now(timezone.utc).date()
    manifests = committed_manifests(home)
    found, days, placed = _premise_review_candidates(
        home, today=today, manifests=manifests, cache_dir=cache_dir,
    )
    if days <= 0:
        return RotationStatus(0, 0, 0, None, 0)
    cutoff = datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc) - timedelta(days=30)
    reviewed: set[str] = set()
    for manifest in manifests:
        started = chrono.to_dt(manifest.get("started_at"))
        if started is None or started < cutoff:
            continue
        for packet in manifest.get("packets") or []:
            if not isinstance(packet, dict):
                continue
            dispositions = packet.get("dispositions") or {}
            for row in packet.get("inputs") or []:
                if not isinstance(row, dict) or row.get("kind") != steward_inputs.INPUT_PREMISE_REVIEW:
                    continue
                state = (dispositions.get(row.get("record")) or {}).get("state")
                if state in ("applied", "parked"):
                    reviewed.add(str(row.get("record")))
    return RotationStatus(
        period=days,
        per_night=steward_inputs.premise_rotation_per_night(home, placed, days),
        due=len(found),
        oldest_overdue=max((candidate.past_due for candidate in found), default=None),
        reviewed_30d=len(reviewed),
    )


def _premise_inputs(home: Path, exclude: set[str]) -> list[dict]:
    """The run's premise rows, after every other input (S-104):
    the `premise-moved` rows under their nightly cap, then the backfill's
    `premise-extract` rows, then (S-114) the rotation's
    `premise-review` rows. A lesson with a `premise-moved` input -- taken
    tonight or waiting past the cap -- is not offered for its premises to
    be written (02 §3a.10.7) nor to be re-read: its move is decided first,
    and that decision writes or re-records them."""
    units, waiting = _premise_moved_unit_lists(home, exclude)
    taken = [row for unit in units[: steward_inputs.PREMISE_MOVED_PER_RUN] for row in unit]
    extract = _premise_extract_inputs(home, exclude=set(exclude) | waiting)
    review = _premise_review_inputs(
        home, exclude=set(exclude) | waiting | {row["record"] for row in extract}
    )
    return taken + extract + review


#: A reconsider input's card line (`_reconsider_proposals`): the lesson an
#: earlier case placed, rejected or deferred is re-decided ...
_RECONSIDER_UNRESOLVED = "Re-decide against the new statement or dependency observation."
#: ... and one that is pending was not: it is decided, not reconsidered
#: (2026-10-07, run-9858d321b158: the model read "reconsider" and wrote a
#: `kind: reconsider` case for two pending lessons, which the ledger
#: refused).
_PENDING_UNRESOLVED = (
    "This lesson is pending: it is not placed, rejected or deferred, so there is no "
    "earlier decision to reconsider. Decide it with a `kind: resolution` case, not "
    "`kind: reconsider`."
)


def _reconsider_status_refusal(home: Path, record_id: str) -> ledger_ops.StatusRefusal | None:
    """The refusal `verbs.reconsider` would give *record_id* NOW for its
    status, from the verb's own check (`ledger_ops.require_status` over
    `RECONSIDERABLE_STATUSES`), or `None` when its status admits a
    reconsider or the record cannot be read (2026-10-07)."""
    try:
        ledger_ops.require_status(
            home, record_id, ledger_ops.RECONSIDERABLE_STATUSES, verb="reconsider"
        )
    except ledger_ops.StatusRefusal as exc:
        return exc
    except ledger_ops.LedgerOpsError:
        return None
    return None


#: S-88 (2026-10-16): the card line of a queued DEFERRED lesson no case
#: covers (:func:`_deferred_unresolved`). A bare `defer` writes no case, so
#: there is nothing for a `kind: reconsider` case to supersede
#: (run-85e1b89015c0: the model read "reconsider is for a lesson an earlier
#: case ... deferred", staged one with `supersedes` unset, and
#: `verbs.reconsider` refused it after it was recorded).
_DEFERRED_UNRESOLVED = (
    "This lesson was deferred without a case: there is no earlier case to reconsider. "
    "Decide it with a `kind: resolution` case (its `reject`, `defer` or `route` line "
    "takes a deferred lesson), not `kind: reconsider`."
)


def _reconsider_predecessor_problem(home: Path, supersedes: str, record_id: str) -> str | None:
    """S-88: why a `kind: reconsider` case superseding *supersedes* could
    not re-decide *record_id*, or `None` when it could. The test is the one
    apply time uses -- `cases.require_reconsider_predecessor` (the case
    exists, passes its freeze-hash check and covers the lesson) -- plus the
    case writer's own "a case is superseded once" (`cases.record` refuses a
    successor of a case already superseded). Never "some case names this
    lesson": a case superseded since names it too."""
    try:
        predecessor = cases.require_reconsider_predecessor(home, supersedes, [record_id])
    except cases.CaseError as exc:
        return str(exc)
    except OSError as exc:
        return f"{supersedes}: {exc}"
    if predecessor.get("superseded_by"):
        return f"{supersedes} is already superseded by {predecessor['superseded_by']}"
    return None


def _covering_cases(home: Path, record_id: str) -> list[str]:
    """S-88: every case a `kind: reconsider` case could name in `supersedes`
    to re-decide *record_id* (:func:`_reconsider_predecessor_problem`)."""
    return [
        str(row["case"])
        for row in cases.list_cases(home, record_id=record_id, only_ok=True)
        if isinstance(row.get("case"), str) and not row.get("superseded_by")
        and _reconsider_predecessor_problem(home, str(row["case"]), record_id) is None
    ]


def _deferred_unresolved(home: Path, record: Record) -> str | None:
    """S-88: the card line a queued lesson comes with when it is DEFERRED
    and no case covers it (:func:`_covering_cases`) -- else `None`."""
    if record.status != "deferred" or _covering_cases(home, record.id):
        return None
    return _DEFERRED_UNRESOLVED


def _reconsider_unresolved(home: Path, record: Record) -> str:
    """The card line a reconsider input comes with: for a PENDING lesson,
    which the reconsider verb refuses, that it takes a resolution case;
    otherwise the line every reconsider input carried before. The status is
    read the way the repair turn reads it (:func:`_reconsider_status_refusal`)."""
    if record.status == "pending" and _reconsider_status_refusal(home, record.id) is not None:
        return _PENDING_UNRESOLVED
    return _RECONSIDER_UNRESOLVED


def _ask_context(home: Path, line: str) -> str | None:
    """S-117: the card sentence for a reconsider input that an
    overseer ask brought back -- its default applied without waiting, or the
    user's later answer to it -- else `None`. Attention round (design r2
    §3.4.5): also the inbox's overturn of a decided item and its ruling on a
    conflict; and a `chc-` ref (a choice) is never quoted as the user's
    words (:func:`_answer_words`)."""
    defaulted = _ASK_DEFAULTED_OBSERVATION_RE.match(line)
    if defaulted is not None:
        return (
            f"The overseer asked the user {defaulted.group('question')} and did not wait: "
            f"it applied its stated default, \"{defaulted.group('default')}\" Re-decide this "
            "lesson on that default; the user's answer may still overturn it."
        )
    overturn = _ASK_OVERTURN_OBSERVATION_RE.match(line)
    if overturn is not None:
        said = _answer_words(home, overturn.group("statement"))
        if overturn.group("item") is not None:
            return (
                f"The user overturned the inbox item {overturn.group('item')}, which reported "
                f"this decision ({overturn.group('statement')}): re-decide this lesson against "
                f"what they said, keeping the decision only if it agrees.{said}"
            )
        return (
            f"The user has now answered {overturn.group('question')}, whose default the "
            f"overseer had applied ({overturn.group('statement')}): re-decide this lesson "
            f"against their answer, keeping the decision if the answer agrees.{said}"
        )
    ruling = _CONFLICT_RULING_OBSERVATION_RE.match(line)
    if ruling is not None:
        said = _answer_words(home, ruling.group("statement"))
        return (
            f"The user ruled on {ruling.group('conflict')} in the inbox "
            f"({ruling.group('statement')}), and this case sits on the side they ruled "
            f"against: re-decide this lesson against their ruling.{said}"
        )
    answered = _ASK_ANSWER_OBSERVATION_RE.match(line)
    if answered is not None:
        ref = line.rsplit("(ref: ", 1)[1].rstrip(")")
        if ref.startswith("chc-"):
            return f"The user answered the question that deferred this lesson.{_answer_words(home, ref)}"
    return None


def _answer_words(home: Path, ref: str) -> str:
    """How a reconsider card quotes the user's answer *ref* (with a leading
    space), or ``""``. A statement is their words, quoted. A choice (``chc-``,
    design r2 §3.4.5) is never their words: "They chose the offered option
    «label» (not their words)", "They accepted the agent's draft «text» (not
    their words)", or, for a choice an agent relayed from their session,
    "Relayed by an agent from their session: «words»" quoting the statement
    the choice cites. Words they added to a click are quoted after it."""
    if ref.startswith("stmt-"):
        words = _statement_words(home, ref)
        return f" Their words: \"{words}\"" if words else ""
    choice = _choice_row(home, ref)
    if choice is None:
        return f" They answered with a choice ({ref}) that could not be read."
    how = choice.get("how")
    label = choice.get("label") or choice.get("option") or "an option"
    if how == "relayed":
        words = _statement_words(home, str(choice.get("statement") or ""))
        chose = f" (choosing «{label}»)" if choice.get("option") else ""
        return f" Relayed by an agent from their session{chose}: «{words or '(words not readable)'}»"
    if how in ("draft-accepted", "draft-edited"):
        text = _clip_quote(choice.get("text"))
        verb = "accepted the agent's draft" if how == "draft-accepted" else (
            "sent the agent's draft, edited by them,"
        )
        chose = f", choosing «{label}»" if choice.get("option") else ""
        return f" They {verb} «{text}» (not their words){chose}."
    if how == "ran-sudo":
        return " They said they ran the sudo steps themselves (a click, not their words)."
    out = f" They chose the offered option «{label}» (not their words)."
    words = _statement_words(home, str(choice.get("statement") or "")) if choice.get(
        "statement") else None
    if words:
        out += f" With it they wrote: \"{words}\""
    return out


def _clip_quote(value: object) -> str:
    words = " ".join(str(value or "").split())
    if len(words) > _ANSWER_QUOTE_MAX:
        words = words[: _ANSWER_QUOTE_MAX - 1] + "…"
    return words


def _choice_row(home: Path, choice_id: str) -> dict | None:
    """One row of `attention/choices.jsonl`, or `None`."""
    try:
        text = (home / "attention" / "choices.jsonl").read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("id") == choice_id:
            return row
    return None


#: How much of the user's answer a reconsider card quotes.
_ANSWER_QUOTE_MAX = 600


def _statement_words(home: Path, statement_id: str) -> str | None:
    """The verbatim words of one statement, on one line and cut at
    `_ANSWER_QUOTE_MAX` characters, or `None` when it cannot be read. The
    words were secret-scanned when the statement was recorded."""
    try:
        rows = statements.list_statements(home)
    except Exception:  # noqa: BLE001 -- a card line never fails a run
        return None
    for row in rows:
        if row.get("id") == statement_id and isinstance(row.get("verbatim"), str):
            words = " ".join(row["verbatim"].split())
            if len(words) > _ANSWER_QUOTE_MAX:
                words = words[: _ANSWER_QUOTE_MAX - 1] + "…"
            return words
    return None


#: A `corrected` later observation (`case observe --kind corrected`): the
#: decision was wrong, or never took effect. Up to the next observation,
#: since a note's text may hold more than one line.
_CORRECTED_OBSERVATION_RE = re.compile(
    r"^- (obs-[0-9a-f]{8}) \S+ (?P<by>\S+) corrected: (?P<text>.+?)(?=^- obs-[0-9a-f]{8} |\Z)",
    re.MULTILINE | re.DOTALL,
)


def _correction_notes(
    home: Path, case_id: str, observations: str, read: set[str], decided_by: object
) -> list[dict]:
    """The `corrected` observations of one case that bring it back, oldest
    first, whole: ``{observation, by, text}`` rows for the run's input and
    the brief (:func:`steward_inputs.render_corrections`). None that a run
    has used (:func:`_inputs_read`). The user's own decision comes back only
    on the user's own correction. One whose writer cannot be shown
    (:func:`cases.correction_writer`) brings nothing back; it is quoted, as
    such, beside one that does. While git cannot say, the case waits."""
    rows: list[dict] = []
    wakes = False
    for match in _CORRECTED_OBSERVATION_RE.finditer(observations):
        observation, by = match.group(1), match.group("by")
        if observation in read:
            continue
        try:
            writer = cases.correction_writer(home, case_id, observation)
        except gitops.GitOpsError:
            return []
        if by == "human":
            by = writer or "unknown"
        elif writer == "agent":
            by = writer  # an agent's shell that signed for a job
        if decided_by == "human" and by != "human":
            continue
        wakes = wakes or by != "unknown"
        rows.append({"observation": observation, "by": by, "text": match.group("text").rstrip("\n")})
    return rows if wakes else []


def _correction_context(home: Path, case_id: str, run_id: object) -> str:
    """The card's words for a case its corrections bring back: where the
    sheet it recorded is kept, and what is asked. The corrections themselves
    are the brief's `[correction]` lines."""
    record = f"cases/runs/{run_id}.json"
    kept = f" (the sheet it wrote is in {record})" if run_id and (home / record).is_file() else ""
    return (
        f"The decision in {case_id} was recorded as wrong or as never having taken effect; the "
        f"`[correction]` lines say how. Read that case{kept} and check each correction against how "
        "things are now, then decide the lesson again. If the decision was right and did not land, "
        "write its line again in full. If nothing needs changing any more, say so with "
        "`outcome: no-action`."
    )


def _reconsider_proposals(home: Path) -> tuple[list[tuple[_QueuedProposal, dict]], dict[str, str]]:
    """Every lesson a case's new statement or dependency observation brings
    back, as a reconsider input. An observation counts when its `ref` is one
    of the case's dependencies, or, for a case that DEFERRED its lessons,
    when it records the user's answer to a question the overseer asked about
    the case (S-96): a deferral waits on that answer, and
    the answers to earlier questions on cases that decided something else
    were acted on long ago.
    A `corrected` observation counts whatever its `ref` (it says the decision
    was wrong or never took effect), until a run has decided with it, for a
    lesson that can still be decided again (:func:`_correction_notes`).
    A lesson the overseer holds is not (S-81): its observation stays
    unconsumed.

    Gate S1c R2: nor is any other lesson of a case that names a held one.
    An observation is consumed for its whole case, and the decision that
    takes the case as its predecessor supersedes it: before, a sibling's
    reconsider used the observation up and closed the case, so once the
    overseer let the held lesson go nothing brought it back. The case now
    waits whole until the hold lifts (the case writer refuses the steward
    a predecessor about a held lesson too, `cases.record`)."""
    all_cases = cases.list_cases(home, only_ok=True)
    superseded = {row.get("supersedes") for row in all_cases if row.get("supersedes")}
    held = cases.held_lessons(home)
    selected: list[tuple[_QueuedProposal, dict]] = []
    predecessors: dict[str, str] = {}
    seen: set[str] = set()
    manifests = committed_manifests(home)
    consumed_observations = {
        str(observation)
        for manifest in manifests
        for observation in (manifest.get("reconsider_observations") or [])
    }
    corrections_read = {
        str(correction.get("observation"))
        for given in _inputs_read(manifests)
        for correction in (given.get("corrections") or [])
    }
    for row in all_cases:
        case_id = row.get("case")
        if not isinstance(case_id, str) or case_id in superseded:
            continue
        try:
            view = cases.show(home, case_id, evidence_only=False)
        except cases.CaseError:
            continue
        dependencies = view.sections.get("Dependencies", "")
        observations = view.sections.get("Later observations", "")
        matches = [
            match
            for match in _RECONSIDER_OBSERVATION_RE.finditer(observations)
            if match.group(1) not in consumed_observations
            and (
                match.group(4) in dependencies
                or (
                    row.get("outcome") == "defer"
                    and (
                        _ASK_ANSWER_OBSERVATION_RE.match(match.group(0)) is not None
                        or _ASK_DEFAULTED_OBSERVATION_RE.match(match.group(0)) is not None
                    )
                )
                or _ASK_OVERTURN_OBSERVATION_RE.match(match.group(0)) is not None
                or _CONFLICT_RULING_OBSERVATION_RE.match(match.group(0)) is not None
            )
        ]
        # The case's own field, not only `superseded`: a successor that fails
        # its freeze check is missing from the list.
        corrections = [] if row.get("superseded_by") else _correction_notes(
            home, case_id, observations, corrections_read, row.get("actor")
        )
        if not matches and not corrections:
            continue
        if any(rid in held for rid in row.get("records") or []):
            continue
        for rid in row.get("records") or []:
            if rid in seen:
                continue
            try:
                record_path = ledger_ops.find_record_path(home, rid)
                record = Record.from_path(record_path)
            except (ledger_ops.LedgerOpsError, RecordError, OSError):
                continue
            # Replaced or retired since: nothing left to correct.
            decidable = record.status in ledger_ops.RECONSIDERABLE_STATUSES | {"pending"}
            corrected = corrections if decidable else []
            if not matches and not corrected:
                continue
            context = " ".join(part for part in (
                _ask_context(home, matches[-1].group(0)) if matches else None,
                _correction_context(home, case_id, view.frontmatter.get("run_id")) if corrected else None,
            ) if part)
            seen.add(rid)
            predecessors[rid] = case_id
            selected.append(
                (
                    _QueuedProposal(
                        record,
                        Path("reconsider") / f"{rid}.yaml",
                        predecessor=case_id,
                        observation_id=(
                            matches[-1].group(1) if matches else corrected[-1]["observation"]
                        ),
                        corrections=tuple(corrected),
                    ),
                    {
                        "id": rid,
                        "card": {
                            "headline": (
                                "A dependency of the prior decision changed." if matches
                                else "The prior decision was corrected."
                            ),
                            "unresolved": " ".join(
                                part for part in (
                                    _reconsider_unresolved(home, record)
                                    if matches or record.status == "pending" else None,
                                    context,
                                ) if part
                            ),
                        },
                        "recommendation": "reconsider",
                    },
                )
            )
    return selected, predecessors


def _reconsider_row(entry: _QueuedProposal, card: dict) -> dict:
    """A reconsider input as a run input row: identity is the observation
    that brought it back, as before U3a."""
    version = f"observation:{entry.observation_id}"
    raw = card.get("card")
    detail: dict = raw if isinstance(raw, dict) else {}
    reason = " ".join(str(detail.get(key) or "") for key in ("headline", "unresolved")).strip()
    row: dict = {
        "path": entry.proposal_path.as_posix(), "blob": version, "version": version,
        "record": entry.record.id, "kind": steward_inputs.INPUT_RECONSIDER,
        "record_status": entry.record.status, "reason": reason,
    }
    if entry.predecessor:
        row["predecessor"] = entry.predecessor
    if entry.observation_id:
        row["observation_id"] = entry.observation_id
    if entry.corrections:
        row["corrections"] = list(entry.corrections)
    return row


def _brief_input(row: dict) -> dict:
    """A manifest input row as :func:`steward_prompt.assemble` reads it. A
    row written before U3a has no ``kind`` and reads as a lesson; its
    ``proposal`` is never passed on."""
    out = {"id": row.get("record"), "kind": row.get("kind") or steward_inputs.INPUT_LESSON}
    # `moved` and `predecessor`: a `premise-moved` input's facts and the case
    # whose own "what would change this" the brief quotes.
    # `review`: a `premise-review` input's facts (S-114).
    # `occasions`: what the lesson's occasions say has to change, and why.
    # `corrections`: what was recorded against the decision (:func:`_correction_notes`).
    for key in ("reason", "events", "occasions", "moved", "predecessor", "review", "corrections"):
        if row.get(key):
            out[key] = row[key]
    return out


def _deliver_notes(
    home: Path, manifest: dict, packet_index: int, *, dry_run: bool
) -> dict[str, steward_inputs.ReadLesson]:
    """The lessons this attempt's briefs will be made of, each read now
    together with the note on its deferral, and the run's record made to name
    exactly those notes. A note may have changed since the run selected the
    lesson; the one the steward reads is the one that counts as used
    (:func:`_inputs_read`), and the other stays unread. A lesson that cannot
    be established is left out, and its row untouched: this attempt does not
    ask about it (:data:`_NOT_READ`). Raises :class:`gitops.GitOpsError` when
    git cannot say: the run stops before any attempt is counted, and a later
    one resumes it."""
    lessons: dict[str, steward_inputs.ReadLesson] = {}
    changed: dict[str, str | None] = {}
    for row in _open_inputs(manifest["packets"][packet_index - 1]):
        rid = str(row["record"])
        lesson = steward_inputs.read_lesson(
            home, rid, find_record_path=ledger_ops.find_record_path, selected=row.get("deferral"),
        )
        if lesson is None:
            continue
        lessons[rid] = lesson
        commit = lesson.note.commit if lesson.note is not None else None
        if commit != row.get("deferral"):
            changed[rid] = commit
    if not changed:
        return lessons

    def update(current: dict) -> None:
        for row in [*current["packets"][packet_index - 1]["inputs"], *(current.get("inputs") or [])]:
            if row.get("record") in changed:
                row.pop("deferral", None)
                if changed[row["record"]] is not None:
                    row["deferral"] = changed[row["record"]]

    if dry_run:
        update(manifest)
    else:
        _update_manifest(
            home, str(manifest.get("run_id")),
            reason=f"packet {packet_index}: the note on {len(changed)} deferral(s) changed", update=update,
        )
    return lessons


def _packet_briefs(
    home: Path, manifest: dict, packet: dict, inputs: list[dict],
    lessons: Mapping[str, steward_inputs.ReadLesson],
) -> dict[str, steward_inputs.LessonBrief]:
    """The packet's briefs, built against the lesson index the run start
    refreshed (opened read-only here; absent, the briefs say so)."""
    index = steward_inputs.open_index(home)
    try:
        return steward_inputs.build_briefs(
            home, inputs,
            find_record_path=ledger_ops.find_record_path,
            index=index,
            links=list((packet.get("group") or {}).get("links") or []),
            head=str(manifest.get("start_head") or "") or None,
            lessons=lessons,
        )
    finally:
        if index is not None:
            index.close()


def _declared_stage_file(rel: str) -> bool:
    """A stage path the output contract names (`steward_prompt.OUTPUT_CONTRACT`)."""
    allowed_names = set(steward_prompt.OUTPUT_CONTRACT)
    allowed_files = {name for name in allowed_names if "*" not in name}
    return rel in allowed_files or (
        rel.startswith("cases/") and rel.endswith(".yaml") and "cases/*.yaml" in allowed_names
    ) or (
        rel.startswith("sheets/") and rel.endswith(".yaml") and "sheets/*.yaml" in allowed_names
    )


def _pair_problem(
    stage: Path, case_path: Path, home: Path | None = None,
    inputs: Mapping[str, Mapping] | None = None,
) -> str | None:
    """What is wrong with ONE case/sheet pair, judged on its own, or `None`
    (2026-09-27, audit finding 3): the case's parked-reason rules, the
    sheet's own schema, and one sheet item for every lesson the case
    covers.

    U3b (2026-09-28): a decided case that routes a lesson to an
    always-loaded line must evidence all three tests of the combined test
    (:mod:`always_loaded`); *home*, when given, resolves a dest-less
    route's destination from the lesson's proposal.

    S-104: *inputs* (record id -> the packet's input row, when
    the caller has the packet) carries the rules of a `premise-moved`
    input: a placed lesson no case covers may be replaced or moved in a
    `kind: resolution` case (:func:`_steward_replace_problem`,
    :func:`_steward_move_problem`), and a `no-action` decision re-records
    every moved premise (:func:`_premise_decision_problem`).
    S-104: and of a `premise-extract` input, whose case only
    writes the lesson's premises (:func:`_premise_extract_problem`).
    S-114: and of a `premise-review` input, whose case changes
    nothing but the lesson's premises and a note
    (:func:`_premise_review_problem`)."""
    try:
        case_data = _read_yaml(case_path)
    except ValueError as exc:
        return str(exc)
    sheet_path = stage / "sheets" / case_path.name
    if not sheet_path.is_file():
        return "cases/*.yaml and sheets/*.yaml must have matching stems"
    if isinstance(case_data, dict):
        reason = case_data.get("parked_reason")
        if reason in _RUNNER_ONLY_PARKED_REASONS:
            # Validated on what the MODEL wrote: `_forced_parking_reason`
            # assigns `plain-host-committed-file` later, in
            # `_prepared_recipe`, and is untouched by this.
            return (
                f"{case_path.name}: parked_reason {reason!r} is written by the "
                "runner, never chosen here -- park with the reason that names "
                "the values question this case raises for the overseer"
            )
        # A case the model parks is honoured by `_prepared_recipe` (its
        # sheet is recorded, never applied), so what makes it a parked
        # case is checked HERE, where the remedy is the one repair turn --
        # `cases.record` would refuse the same things only at apply time.
        parks = case_data.get("kind") == "parked"
        if parks and reason not in _MODEL_PARKED_REASONS:
            return (
                f"{case_path.name}: a parked case needs parked_reason, one of "
                f"{sorted(_MODEL_PARKED_REASONS)}; got {reason!r}"
            )
        if not parks and (reason is not None or case_data.get("parked_for") is not None):
            return (
                f"{case_path.name}: parked_reason/parked_for are only for a case "
                "whose kind is parked"
            )
    try:
        raw = _read_yaml(sheet_path)
    except ValueError as exc:
        return str(exc)
    if not isinstance(raw, dict):
        return f"{sheet_path.name}: sheet must be a mapping"
    raw = dict(raw)
    # The model cannot know the case id that cases.record will assign.
    # Validate the otherwise exact owner schema with that one runner-owned
    # value absent, then validate it again with home= after substitution.
    if raw.get("case") == "$CASE_ID":
        raw.pop("case")
    try:
        batch.parse_sheet(_yaml_text(raw), source=sheet_path)
    except batch.BatchError as exc:
        return str(exc)
    if not isinstance(case_data, dict):
        return f"{case_path.name}: case must be a mapping"
    # Every lesson a case covers needs its own item on that case's sheet.
    # The runner dispositions every lesson of a finished case `applied`, so
    # a lesson with no item was recorded as handled with nothing done to it
    # (seen in the real run of 2026-09-19: a two-lesson case, one item).
    items = raw.get("items")
    lines = items if isinstance(items, list) else []
    item_ids = {item.get("id") for item in lines if isinstance(item, dict)}
    # E3b (D-AUTHOR §2.8): a merge is ONE `replace` line, on the first
    # lesson, with the others in `also` -- they cannot have items of their
    # own (the new lesson's id is not minted yet), so each id in `also`
    # counts as an item of this sheet. A lesson in neither is still refused.
    item_ids |= {
        rid for item in lines
        if isinstance(item, dict) and item.get("verb") == "replace"
        for rid in _listed(item.get("also"))
    }
    without_item = [
        str(rid) for rid in (case_data.get("records") or []) if rid not in item_ids
    ]
    if without_item:
        return (
            f"{case_path.name}: every lesson in a case needs its own item in "
            f"sheets/{case_path.name}; no item for {without_item}"
        )
    # E3b: every lesson a `replace` line changes is in `records` (the E1
    # gate's R1 item 3), and its case accounts for the old text in
    # `decision.rewrite`; then the steward's own limits on `replace` (§2.8).
    replace_problem = cases.replace_items_problem(case_data, lines, label=case_path.name)
    if replace_problem is None and home is not None:
        replace_problem = _steward_replace_problem(
            home, case_data, lines, label=case_path.name,
            uncovered_moved=_uncovered_premise_moved(inputs),
            fold_in_resolution=_split_intact_members(inputs),
        )
    if replace_problem is None and home is not None:
        replace_problem = _steward_move_problem(
            home, case_data, lines, label=case_path.name,
            uncovered_moved=_uncovered_premise_moved(inputs),
        )
    if replace_problem is None:
        replace_problem = _premise_decision_problem(
            case_data, lines, inputs, label=case_path.name
        )
    if replace_problem is None:
        replace_problem = _premise_extract_problem(
            case_data, lines, inputs, label=case_path.name
        )
    if replace_problem is None:
        replace_problem = _premise_review_problem(
            case_data, lines, inputs, label=case_path.name
        )
    if replace_problem is None:
        replace_problem = _placement_decision_problem(
            home, case_data, lines, inputs, label=case_path.name
        )
    if replace_problem is None:
        replace_problem = _budget_keep_problem(case_data, inputs, label=case_path.name)
    if replace_problem is None:
        replace_problem = _budget_reject_problem(case_data, lines, inputs, label=case_path.name)
    if replace_problem is not None:
        return replace_problem
    combined = always_loaded.route_problem(
        case_data,
        items if isinstance(items, list) else [],
        resolve=always_loaded.proposal_resolver(home) if home is not None else None,
        placement=always_loaded.placement_resolver(home) if home is not None else None,
        label=case_path.name,
    )
    if combined is not None or home is None:
        return combined
    # S-147: the user's always-loaded file has a word budget the steward
    # may not pass (`always_budget.route_problem`).
    return always_budget.route_problem(
        home, case_data, items if isinstance(items, list) else [], label=case_path.name,
    )


def _listed(value: object) -> list:
    """*value* when it is a list, else an empty one (a sheet's own YAML)."""
    return value if isinstance(value, list) else []


def _lesson_status(home: Path, record_id: str) -> str | None:
    """The lesson's current status, or ``None`` when it cannot be read
    (the batch refuses such a line by name at preview and apply)."""
    try:
        return ledger_ops.read_record_or_refuse(
            ledger_ops.find_record_path(home, record_id)
        ).status
    except (ledger_ops.LedgerOpsError, RecordError, OSError):
        return None


def _uncovered_premise_moved(inputs: Mapping[str, Mapping] | None) -> frozenset[str]:
    """The packet's `premise-moved` inputs that no case covers (the input
    row names no `predecessor`): the placed lessons a `kind: resolution`
    case may change (S-104)."""
    return frozenset(
        str(rid) for rid, row in (inputs or {}).items()
        if row.get("kind") == steward_inputs.INPUT_PREMISE_MOVED and not row.get("predecessor")
    )


def _moved_premises(row: Mapping | None) -> list[Mapping]:
    """The written premises a `premise-moved` input says moved, in order
    (its `moved` items with `source: premise`)."""
    if not row or row.get("kind") != steward_inputs.INPUT_PREMISE_MOVED:
        return []
    return [
        item for item in row.get("moved") or []
        if isinstance(item, Mapping) and item.get("source") == "premise"
    ]


def _premise_decision_problem(
    case_data: dict, items: list, inputs: Mapping[str, Mapping] | None, *, label: str
) -> str | None:
    """S-104 (02 §3a.10.7): a `no-action` decision on a
    `premise-moved` input -- the lesson stands -- must re-record every
    written premise that moved, or the same change comes back every night.
    Re-recording is a `premises` line on the lesson: `action: set` (which
    records every premise it keeps afresh and drops the rest) covers every
    moved premise; `action: rebaseline` covers the ids it names, but only
    for a premise judged by its value (`holds_if: changed`). A premise
    judged by its claim (`absent`, `present`, `equals`, `version`) moved
    because its claim is false now: a rebaseline would record that false
    claim (`contradicts-claim`) and the lesson would stand on it for good,
    so the verb refuses it (`verbs._preflight_premises`), and here only a
    `set` that rewrites or drops it covers it (gate round 1 on c82e783,
    MINOR).

    Only `no-action` owes this (02 §3a.10.7 lists it for that outcome
    alone). A `replace` carries the old lesson's premises to the new one
    (`cases.REWRITE_FIELDS`); the brief advises a `premises` line before
    the `replace` when they change too, and a moved premise left as it is
    brings the new lesson back as its own input. A retire or a move owes
    nothing; neither does a parked case (its sheet is never applied), a
    follow-up, or a placement premise (U8): a placement premise is judged
    by its state, not against a recorded value."""
    if case_data.get("kind") == "parked" or not inputs:
        return None
    if case_data.get("outcome") != "no-action":
        return None
    lines = [item for item in items if isinstance(item, dict)]
    for rid in case_data.get("records") or []:
        moved = _moved_premises(inputs.get(str(rid)))
        if not moved:
            continue
        ids = [str(item.get("premise")) for item in moved]
        claimed = [
            str(item.get("premise")) for item in moved
            if item.get("holds_if") not in (None, "", "changed")
        ]
        covered: set[str] = set()
        for item in lines:
            if item.get("id") != rid or item.get("verb") != "premises":
                continue
            if item.get("action") == "set":
                covered.update(ids)
            elif item.get("action") == "rebaseline":
                covered.update(
                    str(pid) for pid in _listed(item.get("ids")) if str(pid) not in claimed
                )
        missing = [pid for pid in ids if pid not in covered]
        if not missing:
            continue
        values = [pid for pid in missing if pid not in claimed]
        claims = [pid for pid in missing if pid in claimed]
        owed = []
        if values:
            owed.append(f"`action: rebaseline` with `ids: {values}`")
        if claims:
            owed.append(
                f"`action: set` with the list it rests on now ({claims} judged its claim, "
                "and that claim is false now: rewrite it as what is true, or drop it; a "
                "rebaseline of a false claim is refused)"
            )
        return (
            f"{label}: {rid}'s premises {missing} moved, and this `no-action` case keeps the "
            f"lesson; add a `premises` line on {rid} with " + " or ".join(owed)
            + ", or the same change comes back every night"
        )
    return None


def _premise_extract_problem(
    case_data: dict, items: list, inputs: Mapping[str, Mapping] | None, *, label: str
) -> str | None:
    """S-104 (02 §3a.10.7): a `premise-extract` input came for
    its premises to be written, and for nothing else. Its case is a `kind:
    resolution` case with `outcome: no-action` and no `supersedes` (the
    placement decision stands, so there is nothing to supersede), and its
    sheet holds exactly ONE line for the lesson: `premises` with `action:
    set` (the list, or `[]`). Changing the lesson -- `replace` (or being
    merged through another line's `also`), `retire`, `reject`, a move, a
    `note` -- is refused here: the authority to change a placed lesson
    comes with a `premise-moved` input, and a lesson found false while its
    premises are written gets a premise whose probe shows it, so it comes
    back the next night as one. A parked case is never applied, so it is
    not judged (parking is the answer when no probe can show it)."""
    extract = frozenset(
        str(rid) for rid, row in (inputs or {}).items()
        if row.get("kind") == steward_inputs.INPUT_PREMISE_EXTRACT
    )
    if not extract or case_data.get("kind") == "parked":
        return None
    named = [str(rid) for rid in case_data.get("records") or [] if str(rid) in extract]
    if not named:
        return None
    how = (
        "a lesson you find already false gets a premise whose probe shows it, and comes back "
        "the next night as a `premise-moved` input; when no probe can show it, park the case "
        "(`authority-unclear`) (method section 17)"
    )
    shape = []
    if case_data.get("kind") != "resolution":
        shape.append(f"kind {case_data.get('kind')!r}")
    if case_data.get("outcome") != "no-action":
        shape.append(f"outcome {case_data.get('outcome')!r}")
    if case_data.get("supersedes"):
        shape.append(f"supersedes {case_data.get('supersedes')!r}")
    if shape:
        return (
            f"{label}: {named} came to you only for their premises to be written; decide them "
            "in a `kind: resolution` case with `outcome: no-action` and no `supersedes` (got "
            f"{', '.join(shape)}); {how}"
        )
    lines = [item for item in items if isinstance(item, dict)]
    for rid in named:
        own = [item for item in lines if str(item.get("id")) == rid]
        merged = any(
            item.get("verb") == "replace"
            and rid in {str(other) for other in _listed(item.get("also"))}
            for item in lines
        )
        writes = [
            item for item in own if item.get("verb") == "premises" and item.get("action") == "set"
        ]
        if merged or len(own) != 1 or len(writes) != 1:
            got = [
                f"{item.get('verb')}" + (f" {item.get('action')}" if item.get("action") else "")
                for item in own
            ] + (["merged by a replace"] if merged else [])
            return (
                f"{label}: {rid} came to you only for its premises to be written; its one line "
                f"is `premises` with `action: set` (got {got}); {how}"
            )
    return None


#: What a `premise-review` case may hold on its lesson, with how many of
#: each: one `premises` line that sets or re-records the list, one note.
_REVIEW_LINES = {("premises", "set"): 1, ("premises", "rebaseline"): 1, ("note", None): 1}


def _premise_review_problem(
    case_data: dict, items: list, inputs: Mapping[str, Mapping] | None, *, label: str
) -> str | None:
    """S-114 (02 §3a.10.7): a `premise-review` input came to be
    re-read, not changed. Its case is a `kind: resolution` case with
    `outcome: no-action` and no `supersedes` (the extract's shape), and its
    sheet holds, on the lesson, at most one `premises` line (`set` or
    `rebaseline`) and at most one `note` -- and a `premises set` when the
    lesson has no `premises` key (the input row's `review.has_premises`).
    A `replace` (or a merge through another line's `also`), `retire`,
    `route`, `reject`, a move or a `restore-region` is refused by name: the
    authority to change a placed lesson comes only with a `premise-moved`
    input. A sentence found false gets a premise whose probe shows it (the
    lesson comes back as a `premise-moved` input), or the case is parked;
    a parked case is never applied, so it is not judged."""
    review = {
        str(rid): row for rid, row in (inputs or {}).items()
        if row.get("kind") == steward_inputs.INPUT_PREMISE_REVIEW
    }
    if not review or case_data.get("kind") == "parked":
        return None
    named = [str(rid) for rid in case_data.get("records") or [] if str(rid) in review]
    if not named:
        return None
    how = (
        "a sentence you find false gets a premise whose probe shows it, and the lesson comes "
        "back the next night as a `premise-moved` input, where changing it is yours; when no "
        "probe can show it, park the case (`authority-unclear`) (method section 17)"
    )
    shape = []
    if case_data.get("kind") != "resolution":
        shape.append(f"kind {case_data.get('kind')!r}")
    if case_data.get("outcome") != "no-action":
        shape.append(f"outcome {case_data.get('outcome')!r}")
    if case_data.get("supersedes"):
        shape.append(f"supersedes {case_data.get('supersedes')!r}")
    if shape:
        return (
            f"{label}: {named} came to you to be re-read, not changed; decide them in a "
            "`kind: resolution` case with `outcome: no-action` and no `supersedes` (got "
            f"{', '.join(shape)}); {how}"
        )
    lines = [item for item in items if isinstance(item, dict)]
    for rid in named:
        own = [item for item in lines if str(item.get("id")) == rid]
        merged = any(
            item.get("verb") == "replace"
            and rid in {str(other) for other in _listed(item.get("also"))}
            for item in lines
        )
        if merged:
            return (
                f"{label}: {rid} came to you to be re-read; a `replace` that merges it through "
                f"`also` is refused on this input; {how}"
            )
        counts: dict[tuple[str, str | None], int] = {}
        for item in own:
            verb = str(item.get("verb"))
            key = (verb, str(item.get("action")) if verb == "premises" else None)
            if key not in _REVIEW_LINES:
                words = verb + (f" {item.get('action')}" if verb == "premises" else "")
                return (
                    f"{label}: {rid} came to you to be re-read; a `{words}` line on it is "
                    "refused on this input (at most one `premises` line, `set` or "
                    f"`rebaseline`, and at most one `note`); {how}"
                )
            counts[key] = counts.get(key, 0) + 1
        premise_lines = counts.get(("premises", "set"), 0) + counts.get(("premises", "rebaseline"), 0)
        if premise_lines > 1 or counts.get(("note", None), 0) > 1:
            return (
                f"{label}: {rid} came to you to be re-read; its sheet holds at most one "
                f"`premises` line and at most one `note` (got {premise_lines} and "
                f"{counts.get(('note', None), 0)})"
            )
        has_premises = (review[rid].get("review") or {}).get("has_premises", True)
        if not has_premises and counts.get(("premises", "set"), 0) != 1:
            return (
                f"{label}: {rid} records no premises, so this review must write them: add a "
                f"`premises` line on {rid} with `action: set` (the list, or `[]` with the "
                "reason in `decision.because`)"
            )
    return None


def _region_line_kind(item: Mapping) -> str | None:
    """`adopt_region` (a fold) or `restore-region`, the two lines that
    rewrite a lesson's managed block over a hand edit, or ``None``."""
    if item.get("verb") == "replace" and item.get("adopt_region"):
        return "adopt_region"
    if item.get("verb") == "premises" and item.get("action") == "restore-region":
        return "restore-region"
    return None


def _quoted(text: str) -> str:
    return " ".join(text.split())


def _quotable_words(line: str) -> str:
    """What of a line a person wrote in a managed block the case's evidence
    must quote: the line itself, or for a line that starts with `## ` (a
    heading, which `cases.split_runner_evidence` drops from evidence at the
    start of a quoted line) the words after it (`steward_inputs.quotable_line`
    shows the brief the same)."""
    return steward_inputs.quotable_line(line)


def _budget_only_ids(inputs: Mapping[str, Mapping] | None, ids: Iterable[object]) -> set[str]:
    """The lessons among *ids* whose only moved input is the ``@budget``
    placement premise (S-147): the word budget is the one reason they came
    up tonight."""
    out: set[str] = set()
    for rid in ids:
        moved = [
            item for item in (inputs or {}).get(str(rid), {}).get("moved") or []
            if isinstance(item, Mapping)
        ]
        if moved and all(
            item.get("source") == "placement" and item.get("premise") == always_budget.PREMISE_ID
            for item in moved
        ):
            out.add(str(rid))
    return out


def _budget_reject_problem(
    case_data: dict, items: list, inputs: Mapping[str, Mapping] | None, *, label: str
) -> str | None:
    """W-295 (2026-11-14): a `reject` line on a lesson that came up only
    because the user's always-loaded CLAUDE.md is over its word budget is
    refused. The budget decides where a lesson is carried, never whether it
    still holds: on 2026-11-13 (case-d18026ad) the steward rejected
    lrn-fefa56c1, a rule resting on the user's own typed words, to get
    under the budget, calling it unseen "in 90 days" when it had been placed
    29 days. A lesson with no cheaper home is parked for the overseer, which
    weighs it against the lines already there. A parked case is never
    applied."""
    if case_data.get("kind") == "parked" or not inputs:
        return None
    budget_only = _budget_only_ids(inputs, case_data.get("records") or [])
    for item in items:
        if not isinstance(item, Mapping) or item.get("verb") != "reject":
            continue
        rid = str(item.get("id"))
        if rid in budget_only:
            return (
                f"{label}: reject {rid}: this lesson came up only because the user's "
                "always-loaded CLAUDE.md is over its word budget, and the budget is never a "
                "reason to reject a lesson. Move it somewhere cheaper, retire it as covered "
                "by something already loaded, keep it with all three tests evidenced, or "
                "park the case (always-loaded-user-scope) for the overseer"
            )
    return None


def _budget_keep_problem(
    case_data: dict, inputs: Mapping[str, Mapping] | None, *, label: str
) -> str | None:
    """S-147: a decision that KEEPS a lesson in the user's always-loaded
    CLAUDE.md while that file is over its budget (`outcome: no-action` on an
    `@budget` premise-moved input) must evidence the combined test again, all
    three parts, from the case's own evidence (`always_loaded.missing_tests`)
    -- the bar a new line has to pass. Without it "keep" is the cheapest
    answer and the file never comes down. A parked case is never applied."""
    if case_data.get("kind") == "parked" or not inputs:
        return None
    if case_data.get("outcome") != "no-action":
        return None
    kept = [
        str(rid) for rid in case_data.get("records") or []
        if any(
            isinstance(item, Mapping) and item.get("source") == "placement"
            and item.get("premise") == always_budget.PREMISE_ID
            for item in (inputs.get(str(rid)) or {}).get("moved") or []
        )
    ]
    if not kept:
        return None
    missing = always_loaded.missing_tests(case_data)
    if not missing:
        return None
    return (
        f"{label}: this `no-action` case keeps {kept} in the user's always-loaded CLAUDE.md, "
        "which is over its word budget; keeping a line there needs all three tests evidenced "
        f"in decision.{always_loaded.DECISION_KEY} (missing or without evidence: {missing}; "
        "each needs `because` and `refs` naming this case's own evidence refs) -- or move the "
        "lesson somewhere cheaper, retire it, or park the case"
    )


def _placement_decision_problem(
    home: Path | None, case_data: dict, items: list,
    inputs: Mapping[str, Mapping] | None, *, label: str,
) -> str | None:
    """S-104 (02 §3a.10.7): the rules of a hand edit in a
    placed lesson's managed block (an `@intact` `premise-moved` input).

    1. A fold (`replace` with `adopt_region: true`) or a `premises` line
       `action: restore-region` stands only on an `@intact` input for that
       very lesson (`steward_inputs.intact_group`); anywhere else it is
       refused by name -- a parked case included, so its tentative sheet
       never teaches the wrong shape.
    2. The whole-region rule's second condition: the compiler rewrites the
       WHOLE block, so every lesson of the block that carries an `@intact`
       input in this packet is in this one case's `records`, each with a
       fold or a restore line. A case that only notes or rebaselines it
       leaves the block refusing every later write to its file.
    3. The third condition: the case's `evidence` quotes every line a person
       wrote in the block (`verbs.edited_region_lines`, read from disk now;
       a line the secret scan matches is exempt, as the case's own scan
       would refuse it), so the words the re-render drops survive in the
       case even in a plain host with no git history.

    The first condition (the block is still the one the input saw) is the
    verbs' own, checked again at apply time under the ledger lock
    (`verbs._require_confirmed_block`). A parked case is never applied, so
    2 and 3 do not bind it.

    Fix round 1 (gate MAJOR 1): the lessons of one block are often placed
    by different cases (each route has its own). A `kind: reconsider` case
    supersedes ONE case, so such a group -- or one mixing a covered lesson
    with an uncovered one -- is decided in one `kind: resolution` case
    that supersedes nothing (:func:`_split_intact_members`); a reconsider
    case for it is refused here, where the repair turn can still fix it,
    rather than at `_prepared_recipe`. A group whose lessons share one
    covering case keeps the reconsider case 02 §3a.10.7 names."""
    if not inputs:
        return None
    lines = [item for item in items if isinstance(item, dict)]
    for item in lines:
        which = _region_line_kind(item)
        rid = str(item.get("id"))
        if which is not None and steward_inputs.intact_group(inputs.get(rid)) is None:
            return (
                f"{label}: `{which}` on {rid}: it rewrites the lesson's managed block over a "
                "hand edit, and stands only on a premise-moved input whose block the daily "
                "check saw hand-edited (`@intact`) for that lesson; decide this lesson "
                "another way"
            )
    if case_data.get("kind") == "parked":
        return None
    records = [str(rid) for rid in case_data.get("records") or []]
    groups = _intact_groups_of(inputs)
    decided = {str(item.get("id")) for item in lines if _region_line_kind(item) is not None}
    for group, members in sorted(groups.items()):
        if not set(members) & set(records):
            continue
        outside = [rid for rid in members if rid not in records]
        if outside:
            return (
                f"{label}: the managed block {group} was hand-edited on the lines of "
                f"{sorted(members)}; the block is rewritten whole, so decide every one of them "
                f"in this one case -- add {outside} to its `records`, each with its own line"
            )
        if case_data.get("kind") == "reconsider" and _group_cases_differ(inputs, members):
            return (
                f"{label}: the lessons of the managed block {group} ({sorted(members)}) are "
                "not all covered by one earlier case, and a `kind: reconsider` case supersedes "
                "exactly one; decide them all in this one case as `kind: resolution` and write "
                "no `supersedes` (on this input a fold or a restore of a placed lesson is yours "
                "in a resolution case)"
            )
        undecided = [rid for rid in members if rid not in decided]
        if undecided:
            return (
                f"{label}: {undecided} carry a hand edit in the managed block {group}; give "
                "each a `replace` line with `adopt_region: true` (fold the edit into the "
                "lesson) or a `premises` line `action: restore-region` (put the ledger's text "
                "back) -- an edited block refuses every later write to its file, so leaving "
                "it as it is is not an answer; or park the case"
            )
        problem = _unquoted_edit_problem(home, case_data, members[0], group, label=label)
        if problem is not None:
            return problem
    return None


def _intact_groups_of(inputs: Mapping[str, Mapping] | None) -> dict[str, list[str]]:
    """``managed target -> [record ids]``: the packet's `@intact` groups
    (every input whose `@intact` mover names that block), by input order."""
    groups: dict[str, list[str]] = {}
    for rid, row in (inputs or {}).items():
        group = steward_inputs.intact_group(row)
        if group is not None:
            groups.setdefault(group, []).append(str(rid))
    return groups


def _group_cases_differ(inputs: Mapping[str, Mapping], members: Sequence[str]) -> bool:
    """Whether the lessons *members* of one `@intact` group are covered by
    more than one case, counting "no case" as one of them (a covered lesson
    and an uncovered one differ): the input row's `predecessor`, the case
    a `kind: reconsider` would supersede for it."""
    covering = {
        str((inputs.get(rid) or {}).get("predecessor") or "") for rid in members
    }
    return len(covering) > 1


def _split_intact_members(inputs: Mapping[str, Mapping] | None) -> frozenset[str]:
    """Fix round 1 (gate MAJOR 1): the lessons of every `@intact` group
    whose members no ONE case covers (:func:`_group_cases_differ`). Their
    one case is a `kind: resolution` case, and in it a fold (`replace`
    with `adopt_region: true`) of a covered placed lesson is the steward's
    (:func:`_steward_replace_problem`): a reconsider case could supersede
    only one of their cases, and splitting the group would decide one
    hand edit without the other (the block is rewritten whole)."""
    out: set[str] = set()
    for members in _intact_groups_of(inputs).values():
        if inputs is not None and _group_cases_differ(inputs, members):
            out.update(members)
    return frozenset(out)


def _unquoted_edit_problem(
    home: Path | None, case_data: dict, record_id: str, group: str, *, label: str
) -> str | None:
    """The whole-region rule's third condition for one block (see
    :func:`_placement_decision_problem`), or ``None``. A block that cannot
    be read now is the verbs' to refuse at apply time, not this check's.

    Fix round 1 (gate MINOR 4): judged on the evidence as the runner will
    record it (`cases.split_runner_evidence`, which drops an item with a
    line that starts with `## `), and a heading line a person wrote is
    asked for by its words after the `## ` (:func:`_quotable_words`): the
    quote that would carry it verbatim is dropped before the case is
    recorded, so before this a check that passed could still lose it."""
    if home is None:
        return None
    try:
        region = verbs.lesson_region(home, record_id)
    except Exception:  # noqa: BLE001 -- the apply-time checks name it
        return None
    recorded, _dropped = cases.split_runner_evidence(dict(case_data))
    quotes = " ".join(
        _quoted(str(item.get("quote") or ""))
        for item in recorded.get("evidence") or [] if isinstance(item, dict)
    )
    missing = [
        line for line in verbs.edited_region_lines(region)
        if not steward_inputs.scan_hit(line) and _quoted(_quotable_words(line)) not in quotes
    ]
    if missing:
        # The lines themselves are not repeated here (this message can reach
        # the run record); the brief lists them under the block.
        return (
            f"{label}: the case's evidence does not quote what a person wrote in the managed "
            f"block {group}: {len(missing)} of the lines the brief lists under \"the lines a "
            "person wrote there\" are missing; quote each word for word in an evidence item "
            f"(ref `{group}#managed`), so the words survive the re-render"
        )
    return None


def _steward_replace_problem(
    home: Path, case_data: dict, items: list, *, label: str,
    uncovered_moved: frozenset[str] = frozenset(),
    fold_in_resolution: frozenset[str] = frozenset(),
) -> str | None:
    """E3b, D-AUTHOR §2.8 ("Who may do what"), the steward's column, as far
    as code can tell it: a placed (routed) lesson is replaced only by a
    `kind: reconsider` case -- the correction of the case that placed it;
    that the predecessor covers the lesson is checked by `verbs.reconsider`
    when the case is applied, not when it is recorded -- and no merge
    touches a placed lesson: none in `also`, and (E3b fold, gate R2) no
    `also` at all on a placed line, whatever those lessons' status.
    Shortening and merging placed lessons is the overseer's; this check
    refuses the pair and its message tells the model to park the case,
    with the merge as its tentative answer. Whether a reconsider's rewrite
    corrects or merely shortens is a judgement no check can make; the
    method says it (§7, §11). A parked case is never applied, so its
    tentative `replace` is not judged here. Which lessons a case may cover
    at all -- only this packet's -- is `_check_stage`'s rule, and the
    S-81 hold is the ledger's.

    S-104 (02 §3a.10.7, the user's 2026-10-30 yes to the
    design's Q2): a lesson in *uncovered_moved* -- a `premise-moved` input
    no case covers, so there is no case for a reconsider to supersede -- is
    the one placed lesson a `kind: resolution` case may replace (S-88's
    rule for a deferred lesson no case covers, extended to this input; its
    move is :func:`_steward_move_problem`'s). Merging stays refused for it
    as for every placed lesson.

    S-104, fix round 1: a lesson in *fold_in_resolution* (a
    member of an `@intact` group no one case covers,
    :func:`_split_intact_members`) may be folded -- a `replace` with
    `adopt_region: true`, which keeps it where it is -- in a `kind:
    resolution` case. Only the fold: any other replace of it still needs
    its own reconsider case."""
    if case_data.get("kind") == "parked":
        return None
    for item in items:
        if not isinstance(item, dict) or item.get("verb") != "replace":
            continue
        rid = str(item.get("id"))
        also = _listed(item.get("also"))
        placed = [str(other) for other in also if _lesson_status(home, str(other)) == "routed"]
        if placed:
            return (
                f"{label}: replace {rid} merges {placed}, which are placed -- the steward "
                "does not merge or shorten placed lessons; park the case (authority-unclear) "
                "with the merge as your tentative answer"
            )
        if also and _lesson_status(home, rid) == "routed":
            return (
                f"{label}: replace {rid} merges {[str(other) for other in also]} into "
                f"{rid}, which is placed -- the steward does not merge into a placed "
                "lesson; park the case (authority-unclear) with the merge as your "
                "tentative answer"
            )
        resolution = case_data.get("kind") == "resolution"
        if (
            case_data.get("kind") != "reconsider"
            and not (resolution and rid in uncovered_moved)
            and not (resolution and rid in fold_in_resolution and item.get("adopt_region") is True)
            and _lesson_status(home, rid) == "routed"
        ):
            return (
                f"{label}: replace {rid}: {rid} is placed -- the steward corrects a placed "
                "lesson only through a kind: reconsider case that supersedes the case that "
                "placed it; with no such case, park this one (authority-unclear) with your "
                "tentative answer"
            )
    return None


def _steward_move_problem(
    home: Path, case_data: dict, items: list, *, label: str,
    uncovered_moved: frozenset[str] = frozenset(),
) -> str | None:
    """S-104 (02 §3a.10.7, "`route`: the lesson moves (`batch`
    applies it as `reroute`)"): a `route` line on a placed (routed) lesson
    is that lesson's move. A `kind: reconsider` case may carry it (U3b,
    S-72: `batch._reconsider_case_for`). A `kind: resolution` case may
    carry it only for a lesson in *uncovered_moved*, a `premise-moved`
    input no case covers; `batch._resolution_reroute_for` applies it as a
    reroute for the steward and trusts this check to have refused every
    other placed lesson, so that widening never reaches a lesson the
    steward has no authority to move. A parked case is never applied."""
    kind = case_data.get("kind")
    if kind in ("parked", "reconsider"):
        return None
    for item in items:
        if not isinstance(item, dict) or item.get("verb") != "route":
            continue
        rid = str(item.get("id"))
        if kind == "resolution" and rid in uncovered_moved:
            continue
        if _lesson_status(home, rid) == "routed":
            return (
                f"{label}: route {rid}: {rid} is placed -- the steward moves a placed lesson "
                "only through a kind: reconsider case that supersedes the case that placed "
                "it, or on a premise-moved input no case covers; with neither, park this one "
                "(authority-unclear) with the move as your tentative answer"
            )
    return None


@dataclass
class _StageCheck:
    """What :func:`_check_stage` found (2026-09-27, audit finding 3)."""

    #: stems whose case/sheet pair passed, in order.
    valid: list[str]
    #: stem -> what is wrong with that pair (or with a sheet without a case).
    problems: dict[str, str]
    #: selected lessons no valid pair covers.
    uncovered: list[str]
    #: stage-relative paths moved to the quarantine directory.
    quarantined: list[str]


def _quarantine_move(stage: Path, path: Path, quarantine: Path) -> str:
    """Move one stage file into the run-scoped quarantine directory in the
    cache (never the ledger), keeping its stage-relative path."""
    rel = path.relative_to(stage).as_posix()
    target = quarantine / rel
    n = 1
    while target.exists():
        n += 1
        target = quarantine / f"{rel}.{n}"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(path), str(target))
    return rel


def _check_stage(
    stage: Path, selected_ids: set[str] | None, quarantine: Path,
    home: Path | None = None, inputs: Mapping[str, Mapping] | None = None,
) -> _StageCheck:
    """The runner's stage check, per case/sheet pair (2026-09-27, audit
    finding 3). Before, one problem anywhere refused the whole packet, and
    one kind (an undeclared file) could never be repaired, because the
    session has no tool to delete a file.

    * An undeclared file is moved out of the stage into *quarantine* (a
      run-scoped cache directory), so it can never reach the ledger, and
      named in the result; it no longer refuses the packet.
    * Each case/sheet pair is judged on its own (:func:`_pair_problem`),
      and so is its coverage: a pair covering a lesson that is not open in
      this packet, or one another pair covers too, is a problem of that
      pair. A problem pair is not applied; its lessons stay open.
    * Only what is not a pair still refuses the packet: an unreadable
      declared file, a bad `revisions.yaml`, or no valid pair at all."""
    _incorporate_revisions(stage)
    quarantined: list[str] = []
    for path in sorted(p for p in stage.rglob("*") if p.is_file()):
        rel = path.relative_to(stage).as_posix()
        if not _declared_stage_file(rel):
            quarantined.append(_quarantine_move(stage, path, quarantine))
        elif not rel.startswith(("cases/", "sheets/")):
            _read_yaml(path)
    case_stems = {p.stem for p in (stage / "cases").glob("*.yaml")} if (stage / "cases").is_dir() else set()
    sheet_stems = {p.stem for p in (stage / "sheets").glob("*.yaml")} if (stage / "sheets").is_dir() else set()
    problems: dict[str, str] = {}
    records: dict[str, list[str]] = {}
    for stem in sorted(case_stems | sheet_stems):
        case_path = stage / "cases" / f"{stem}.yaml"
        if not case_path.is_file():
            problems[stem] = "cases/*.yaml and sheets/*.yaml must have matching stems"
            continue
        problem = _pair_problem(stage, case_path, home, inputs)
        if problem is not None:
            problems[stem] = problem
            continue
        data = _read_yaml(case_path)
        records[stem] = [str(rid) for rid in (data.get("records") or [])] if isinstance(data, dict) else []
    if selected_ids is not None:
        covering: dict[str, list[str]] = {}
        for stem, rids in records.items():
            for rid in rids:
                covering.setdefault(rid, []).append(stem)
            strange = sorted(set(rids) - selected_ids)
            if strange:
                problems[stem] = (
                    f"{stem}.yaml: covers {strange}, not a lesson of this packet "
                    "still to decide"
                )
        for rid, stems in covering.items():
            if len(stems) > 1:
                for stem in stems:
                    problems.setdefault(
                        stem, f"{stem}.yaml: {rid} is covered by more than one case ({sorted(stems)})"
                    )
    valid = [stem for stem in sorted(records) if stem not in problems]
    covered = {rid for stem in valid for rid in records[stem]}
    # S-81 (gate S1c D4): a lesson the overseer came to hold during the
    # session is not the model's to cover -- its brief says to write
    # nothing for it -- so no repair turn asks for one; the attempt drops
    # it from the inputs afterwards (`_drop_held_inputs`).
    held = cases.held_lessons(home) if home is not None and selected_ids else {}
    uncovered = (
        sorted(rid for rid in selected_ids - covered if rid not in held)
        if selected_ids is not None else []
    )
    if not valid:
        if not problems:
            raise ValueError("cases/*.yaml: at least one decision case is required")
        raise ValueError("\n".join(
            ["no case/sheet pair passed the runner's checks:"]
            + [f"- cases/{stem}.yaml: {problem}" for stem, problem in sorted(problems.items())]
        ))
    return _StageCheck(valid, problems, uncovered, quarantined)


def _pair_message(check: _StageCheck) -> str | None:
    """The per-pair problems as a repair-turn section, one ``- `` line
    each (so :func:`_flag_lines` counts them), or `None`."""
    lines = [f"- cases/{stem}.yaml: {problem}" for stem, problem in sorted(check.problems.items())]
    lines += [f"- lesson {rid}: no case that passed the checks covers it" for rid in check.uncovered]
    if not lines:
        return None
    return "\n".join([
        "These case/sheet pairs fail the runner's checks and will not be applied as written,",
        "and these lessons are not covered by a case that passes:",
        *lines,
        "Fix each one in place. A pair still failing after this turn is left out on its own;",
        "its lessons stay open for a later attempt, and the other cases go ahead.",
    ])


def _set_aside_pairs(stage: Path, check: _StageCheck, quarantine: Path) -> list[str]:
    """Move every problem pair's files out of the stage into *quarantine*,
    so `_prepared_recipe` sees only the pairs that passed. Returns the
    stage-relative paths moved."""
    moved: list[str] = []
    for stem in sorted(check.problems):
        for sub in ("cases", "sheets"):
            path = stage / sub / f"{stem}.yaml"
            if path.is_file():
                moved.append(_quarantine_move(stage, path, quarantine))
    return moved


#: The disposition reason of a lesson no valid case covered this attempt
#: (2026-09-27, audit finding 3). It keeps the lesson open; when nothing
#: else of the packet is, the packet goes back to a fresh model attempt.
_NOT_COVERED = "not-covered"
#: The same for a lesson no attempt could be made on: its file, or the note
#: on its deferral, could not be read (:func:`_deliver_notes`).
_NOT_READ = "lesson-not-read"


def _open_inputs(packet: dict) -> list[dict]:
    """The packet's input rows whose lesson has no terminal disposition --
    what a fresh attempt still has to decide."""
    dispositions = packet.get("dispositions") or {}
    return [
        row for row in packet.get("inputs") or []
        if (dispositions.get(row["record"]) or {}).get("state") not in _RUN_TERMINAL_DISPOSITIONS
    ]


def _only_uncovered_open(manifest: dict, packet: dict) -> bool:
    """True when every case recipe and maintenance operation of the packet
    is settled and each lesson still open is one no valid case covered, or
    one the attempt could not read:
    the only way forward is another model attempt for those lessons."""
    recipes = manifest.get("cases") or {}
    if any(
        (recipes.get(case_id) or {}).get("phase") not in _TERMINAL_CASE_PHASES
        for case_id in packet.get("case_ids") or []
    ):
        return False
    if any(op.get("state") not in {"applied", "refused"} for op in packet.get("maintenance") or []):
        return False
    dispositions = packet.get("dispositions") or {}
    still_open = _open_inputs(packet)
    return bool(still_open) and all(
        (dispositions.get(row["record"]) or {}).get("reason") in {_NOT_COVERED, _NOT_READ}
        for row in still_open
    )


def _preview_failure(home: Path, exc: Exception) -> str:
    detail = _failure_detail(withhold_spans(refusal_text(exc))) or type(exc).__name__
    _note_crash(home, f"the ledger preview of the staged sheets failed -- {detail}")
    return detail


def _stage_repair_message(
    home: Path, stage: Path, check: _StageCheck, selected_status: dict[str, object],
    *, predecessors: dict[str, str],
) -> str | None:
    """Everything the one repair turn is told about a stage that passed as
    a whole: its failing pairs and uncovered lessons, the case writer's
    rules, and the lines the ledger would refuse (pairs that failed are
    left out of the ledger preview). *predecessors*: the packet's
    (`packet["predecessors"]`), which the runner fills in as `supersedes`."""
    try:
        ledger_message = _ledger_repair_message(
            home, stage, selected_status, skip=set(check.problems), predecessors=predecessors,
        )
    except Exception as exc:  # noqa: BLE001 -- S-144: a preview never ends the job
        # The preview is advice for the one repair turn. Live 2026-11-07 an
        # exception in it ended the whole steward job on three attempts and
        # the packet's five lessons were parked with no cause on record.
        cause = _preview_failure(home, exc)
        ledger_message = (
            "The runner could not preview your staged sheets against the ledger: "
            f"{cause}. A line you wrote most likely has a shape the ledger "
            "cannot read (a `replace` or `restate` that turns a fact into a behavior lesson "
            "needs `type: behavior` AND `kind:`; a hook needs a behavior lesson). Fix that "
            "line, or park its case with what you found."
        )
    return "\n\n".join(filter(None, [
        _pair_message(check),
        _case_rule_message(stage),
        ledger_message,
    ])) or None


def _quarantine_dir(home: Path, run_id: str, packet_index: int, attempt: int) -> Path:
    """The run-scoped quarantine directory for one packet attempt, in the
    cache and outside the run directory the session may write in."""
    return (
        steward_dir(home) / "quarantine" / run_id
        / f"packet-{packet_index:04d}" / f"attempt-{attempt}"
    )


def _placement_reader(home: Path) -> premise_tool.PlacementReader:
    """The `premise_probe` tool's placement reader: the sweep's cache for
    this ledger, read only (S-113)."""
    from . import premise_sweep  # late: premise_sweep imports verbs

    return premise_sweep.placement_reader(premise_sweep.default_cache_dir(home))


def _session_spec(
    home: Path, run_dir: Path, prompt: str, *, label: str, lessons: int = 1,
    run_id: str | None = None, shared_brief: Path | None = None, model: str | None = None,
) -> invocation.SessionSpec:
    timeout_value, _source = settings.resolve_setting(
        home, settings.by_name("steward.timeout_secs")
    )
    timeout = cast(int | float | str, timeout_value)
    per_lesson_value, _source = settings.resolve_setting(
        home, settings.by_name("steward.turns_per_lesson")
    )
    per_lesson = int(cast(int | str, per_lesson_value))
    # A local import: `serve` imports this module. The read-only resolver,
    # not `session_copies.sessions_dir` (whose `worker.cache_dir` creates
    # the cache), because `doctor`'s containment row builds this spec and
    # doctor writes nothing (`Doc-0`); both name the same directory.
    from .serve import cache_dir_readonly

    containment = invocation.containment_for(
        "steward",
        allowed_tools=_ALLOWED_TOOLS,
        disallowed_tools=_DISALLOWED_TOOLS,
        stage_dir=run_dir,
        # 2026-09-28 (follow-up 5): never the kept session copies.
        sessions_dir=cache_dir_readonly(home) / "sessions",
    )
    return invocation.SessionSpec(
        surface="steward",
        prompt=prompt,
        cwd=run_dir,
        timeout=float(timeout),
        containment=containment,
        log=lambda message: _journal(home, {"ts": chrono.now_iso(),
            **({"run_id": run_id} if run_id else {}), "status": "model-log", "message": message}),
        label=label,
        # U4b (2026-09-19): `cwd` is the packet's stage directory --
        # where the session runs and the only place it may write -- and
        # carries no `config.yaml`. The seam reads its settings (the
        # Claude Code binary, the model, the turn bound, the spend
        # bound, the provider, the backend) from THIS field instead.
        ledger_home=home,
        # Claude Code's auto-memory off (2026-09-24): a note one session
        # wrote under the stage-keyed memory folder would reach later
        # sessions (`invocation.NO_AUTO_MEMORY_ENV`).
        extra_env=invocation.NO_AUTO_MEMORY_ENV,
        # The turn limit grows with the batch: `steward.turns_per_lesson`
        # for each lesson in it (the user's instruction, 2026-09-19). It
        # stops a runaway session; it is never a reason to discard one
        # that finished.
        max_turns=per_lesson * max(lessons, 1),
        # 2026-09-26: the brief's shared part (method, conditions, output
        # contract) is appended to the system prompt from this file, and the
        # system prompt is kept free of per-session text, so a run's later
        # calls read it from the prompt cache. `prompt` is the per-packet
        # part. The doctor's containment probe passes no file.
        append_system_prompt_file=shared_brief,
        exclude_dynamic_sections=shared_brief is not None,
        # 2026-09-28: every session of one run keeps its transcript copy in
        # one folder, `<cache>/sessions/steward/<run id>/`.
        transcript_group=run_id,
        model=model,
        # 2026-10-31 (U5): the read-only `premise_probe` tool, served beside
        # the built-in tools; `containment.allowed_tools` names it, and the
        # seam refuses the session when the two disagree. It reads the
        # ledger this run decides for and writes nothing anywhere.
        # S-113: a lesson's placement premises as the last
        # daily sweep judged them (the cache `placement_moves` reads).
        # The probes honour the session's read fence on the kept session
        # copies too: a `file-match` there would be a yes/no oracle on
        # another run's session (S-113).
        mcp_toolset=premise_tool.build_toolset(
            home, placement=_placement_reader(home),
            denied_roots=containment.read_denied,
        ),
    )


def _attempt_transcript(outcome: object) -> dict:
    """2026-09-28 (the user's words: "go ahead and just capture
    everything"): the call's transcript copy for its `attempts` row --
    ``{"session": {session_id, path, bytes, entries, assistant_blocks}}``
    or ``{"session": {session_id, error}}`` -- or nothing when no copy was
    attempted (`sdk.capture_sessions` off, or a fake backend). Counts
    only; the path is relative to the cache directory."""
    transcript = getattr(outcome, "transcript", None)
    return {"session": dict(transcript)} if isinstance(transcript, dict) else {}


def _attempt_usage(outcome: object) -> dict:
    """2026-09-26: a call's prompt-cache counts for its `attempts` row --
    ``{"usage": {"first_response": {...}, "session": {...}}}`` -- or nothing
    when the backend reported none (a fake, or an SDK without usage)."""
    first = getattr(outcome, "usage_first_response", None)
    session = getattr(outcome, "usage_session", None)
    if first is None and session is None:
        return {}
    return {"usage": {"first_response": first, "session": session}}


def _repair_spec(spec: invocation.SessionSpec, error: str) -> invocation.SessionSpec:
    """The same session again, with what failed added to its prompt. Every
    other setting is copied, so the repair round runs as its first call did."""
    return dataclass_replace(
        spec,
        prompt=(
            spec.prompt
            + "\n\n=== repair ===\nA check of the stage files you wrote failed. "
            + "Repair them in place and do nothing else. What failed:\n"
            + error
        ),
        label=f"{spec.label}-repair",
    )


def _prepare_sheet(path: Path, case_id: str) -> batch.Sheet:
    raw = _read_yaml(path)
    if not isinstance(raw, dict):
        raise ValueError(f"{path.name}: sheet must be a mapping")
    raw = dict(raw)
    raw["case"] = case_id
    items = raw.get("items")
    if isinstance(items, list):
        cooked = []
        for item in items:
            if not isinstance(item, dict):
                cooked.append(item)
                continue
            item = dict(item)
            verb = item.get("verb")
            if verb in batch.PERMITTED_KEYS and "by" in batch.PERMITTED_KEYS[verb]:
                item["by"] = "steward"
            cooked.append(item)
        raw["items"] = cooked
    _dump_yaml(path, raw)
    return batch.load_sheet(path)


def _sheet_without_case(sheet_path: Path) -> batch.Sheet:
    raw = _read_yaml(sheet_path)
    if not isinstance(raw, dict):
        raise ValueError(f"{sheet_path.name}: sheet must be a mapping")
    raw = dict(raw)
    raw.pop("case", None)
    return batch.parse_sheet(_yaml_text(raw), source=sheet_path)


def _reconsidered_by(case_data: object) -> frozenset[str]:
    """S-73 item 6: the record ids a staged ``kind: reconsider`` case
    covers -- the lines the preview widens as apply time will."""
    if not isinstance(case_data, dict) or case_data.get("kind") != "reconsider":
        return frozenset()
    return frozenset(str(rid) for rid in case_data.get("records") or [])


def _rerouted_by(case_data: object) -> frozenset[str]:
    """S-104: the record ids a staged ``kind: resolution`` case
    that supersedes nothing covers -- the lines whose `route` on a routed
    lesson the preview widens to the reroute apply time will make
    (`batch._resolution_reroute_for`). The stage check
    (:func:`_steward_move_problem`) has already refused such a line on any
    lesson but a `premise-moved` input no case covers."""
    if (
        not isinstance(case_data, dict) or case_data.get("kind") != "resolution"
        or case_data.get("supersedes")
    ):
        return frozenset()
    return frozenset(str(rid) for rid in case_data.get("records") or [])


def _forced_parking_reason(
    home: Path, sheet_path: Path, reconsidered: frozenset[str] = frozenset(),
    rerouted: frozenset[str] = frozenset(),
) -> str | None:
    """Return the policy reason that prevents this sheet from dispatching.
    *reconsidered* (S-73 item 6): the lines a staged reconsider case covers
    preview with its widening, the same as :func:`_ledger_repair_message`;
    *rerouted* (S-104): likewise for a staged resolution case's
    move of a placed lesson (:func:`_rerouted_by`)."""
    raw = _read_yaml(sheet_path)
    if not isinstance(raw, dict):
        return None
    # U3b (S-72, 2026-09-28): a hook route is no longer parked here -- the
    # steward decides hooks itself; the batch dispatches it (actor steward,
    # `batch.HOOK_ROUTING_ACTORS`) and activation stays behind the human's
    # `overseer.hook_activation` (off: placed, with the delegated receipt).
    preview = batch.dry_run(
        home, _sheet_without_case(sheet_path), actor="steward",
        hook_activation=config.hook_activation_enabled(home),
        reconsidered=reconsidered, rerouted=rerouted,
    )
    previews = [item.route_preview or {} for item in preview.items if item.verb == "route"]
    # E3b: a `replace` line writes its new lesson the way a route does, so
    # the same rule parks one whose target is a file a plain host's git
    # tracks (`verbs.replace_route_preview`: the same three keys).
    previews += [
        verbs.replace_route_preview(
            home, str(line.get("id")), dest=line.get("dest"), to=line.get("to")
        ) or {}
        for line in _listed(raw.get("items"))
        if isinstance(line, dict) and line.get("verb") == "replace"
    ]
    for route in previews:
        if route.get("mode") != "plain":
            continue
        host_value, target_value = route.get("host"), route.get("target")
        if not isinstance(host_value, str) or not isinstance(target_value, str):
            continue
        host, target = Path(host_value), Path(target_value)
        try:
            rel = target.resolve().relative_to(host.resolve())
        except ValueError:
            continue
        if gitops.is_tracked(host, rel):
            return "plain-host-committed-file"
    return None


#: S-71 §5: the kinds the repair turn hands back to the model -- the line
#: itself is wrong, or its destination cannot take it here. `status` is
#: added per line, only when the lesson's status is still the one the run
#: selected it with (the steward's own mistake, not a lesson that moved on).
_REPAIRABLE_KINDS = frozenset({"bad-line", "destination-unavailable"})


def _status_unchanged(home: Path, record_id: str, selected_status: object) -> bool:
    """True only when the lesson's status is known to be the one the run
    selected it with."""
    if not isinstance(selected_status, str):
        return False
    try:
        path = ledger_ops.find_record_path(home, record_id)
        return ledger_ops.read_record_or_refuse(path).status == selected_status
    except ledger_ops.LedgerOpsError:
        return False


def _reconsider_status_problem(
    home: Path, record_id: str, selected_status: object
) -> str | None:
    """2026-10-07 (run-9858d321b158): the refusal `verbs.reconsider` gives
    *record_id* at apply time for its STATUS, in the verb's own words and
    from the verb's own check (`ledger_ops.require_status` over
    `RECONSIDERABLE_STATUSES`), when the lesson's status is still the one
    the run selected it with -- the steward's own mistake, known at
    selection time -- else `None`. A lesson that moved on since selection
    is left to apply time, as every `status` refusal of one is (S-71 §4.2)."""
    if not _status_unchanged(home, record_id, selected_status):
        return None
    refusal = _reconsider_status_refusal(home, record_id)
    return refusal_text(refusal) if refusal is not None else None


#: S-131 (gate r1 F1): the sheet verbs that decide a queued lesson, or
#: file it (`rehome`/`rescope`: it comes back once, in its new bucket, by
#: design). A `defer` counts only when it changes the date to one after
#: now: a `defer` to today or earlier leaves the lesson due, and so does a
#: line the batch would skip as already applied (gate r2 G1: a `defer`
#: with no `until` on the day the deferral comes due, `batch.classify`).
_DEQUEUING_VERBS = frozenset(
    {"route", "reject", "defer", "retire", "supersede", "replace", "rehome", "rescope"}
)


def _names_record(item: dict, record_id: str) -> bool:
    """A sheet item acts on *record_id*: its own `id`, or a `replace`'s `also`."""
    if item.get("id") == record_id:
        return True
    also = item.get("also") if item.get("verb") == "replace" else None
    return record_id == also or (isinstance(also, list) and record_id in also)


def _defer_already_applied(home: Path, record_id: str, item: dict) -> bool:
    """S-131 (gate r2 G1): True when the batch would skip this `defer`
    line as already applied -- it writes nothing, so the deferral stays
    due. Asked of `batch.classify` itself, never restated: a `defer` with
    no `until` of a lesson already deferred to today or later is "already
    applied" there, and today is exactly the day the steward first selects
    a lapsed deferral (`domain.is_queued` counts a date equal to now as
    due). An unreadable record is left to the other checks."""
    fields = {key: value for key, value in item.items() if key not in ("id", "verb", "n")}
    sheet_item = batch.SheetItem(n=0, id=record_id, verb="defer", fields=fields)
    try:
        return batch.classify(home, sheet_item, actor="steward")
    except (ledger_ops.LedgerOpsError, RecordError, OSError, ValueError):
        return False


def _left_queued_problem(home: Path, record_id: str, items: object) -> str | None:
    """Explain a sheet that would leave a pending or due lesson in the queue."""
    try:
        record = ledger_ops.read_record_or_refuse(ledger_ops.find_record_path(home, record_id))
    except ledger_ops.LedgerOpsError:
        return None
    now = ledger_ops._now(None)
    if not domain.is_queued(record, now):
        return None
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not _names_record(item, record_id):
            continue
        if item.get("verb") not in _DEQUEUING_VERBS:
            continue
        if item.get("verb") == "defer":
            until = chrono.to_dt(item.get("until"))
            if until is not None and until <= now:
                continue
            if _defer_already_applied(home, record_id, item):
                continue
        return None
    if record.status == "pending":
        return f"record {record_id}: this case leaves it pending, so it comes back to you every night"
    until = chrono.to_dt(record.deferred_until)
    state = f"its deferral to {until.date().isoformat()} has come due" if until else "its deferral has no date"
    return (
        f"record {record_id}: this case leaves it deferred and due ({state}), so it comes back "
        "to you every night"
    )


def _stage_claims(stage: Path, fill: dict[str, str], skip: frozenset[str] | set[str]) -> dict[str, str]:
    """S-88 gate fold (F1): which staged case each predecessor goes to, by
    stem -- the first case, in the order apply time records them (file-name
    order, `_prepared_recipe`), whose `supersedes` names it or that the
    runner's fill gives it (:func:`_predecessor_fill`). A case is superseded
    once (`cases.record`), so every later case naming the same predecessor
    is refused. The fill never gives a predecessor a staged case names
    itself, and gives each at most once, so "first in file order" is the
    case apply time accepts."""
    claims: dict[str, str] = {}
    for case_path in sorted((stage / "cases").glob("*.yaml")):
        if case_path.stem in skip:
            continue
        data = _read_yaml(case_path)
        if not isinstance(data, dict):
            continue
        supersedes = data.get("supersedes") or fill.get(case_path.stem)
        if supersedes:
            claims.setdefault(str(supersedes), case_path.stem)
    return claims


def _reconsider_coverage_problem(
    home: Path, record_id: str, supersedes: object,
    claims: dict[str, str] | None = None, stem: str | None = None,
) -> str | None:
    """S-88 (2026-10-16): why a staged `kind: reconsider` case whose
    `supersedes` is *supersedes* (as it will be recorded) cannot re-decide
    *record_id* at apply time, or `None` when it can. The predecessor test
    is apply time's own (:func:`_reconsider_predecessor_problem`). The line
    says plainly when NO case covers the lesson -- a bare `defer` wrote
    none -- and otherwise names the case that does.

    Gate fold (F1): *claims* (:func:`_stage_claims`) -- a predecessor
    another staged case (not *stem*) takes first cannot be superseded by
    this one either, and a covering case taken that way is named with the
    case that takes it, so the line says where the lesson belongs."""
    claims = claims or {}

    def taken_by(case_id: object) -> str | None:
        other = claims.get(str(case_id))
        return other if other is not None and other != stem else None

    if supersedes:
        other = taken_by(supersedes)
        if other is not None:
            detail: str | None = (
                f"cases/{other}.yaml supersedes it first, and a case is superseded once"
            )
        else:
            detail = _reconsider_predecessor_problem(home, str(supersedes), record_id)
        if detail is None:
            return None
        why = f"this `kind: reconsider` case cannot supersede {supersedes} for it ({detail})"
    else:
        why = (
            "this `kind: reconsider` case names no case in `supersedes`, and the runner "
            "has none to fill in"
        )
    covering = _covering_cases(home, record_id)
    if not covering:
        return f"record {record_id}: no earlier case covers it -- {why}"
    named = [
        f"{case_id} (which cases/{taken_by(case_id)}.yaml supersedes: decide "
        f"{record_id} in that one case)" if taken_by(case_id) else case_id
        for case_id in covering
    ]
    return f"record {record_id}: {why}; the case that covers it is {', '.join(named)}"


#: S-81: the sheet keys that name a lesson a line acts on -- the item's own
#: `id`, and a `supersede`'s `new_id` (the lesson named its replacement).
_HELD_LINE_KEYS = ("id", "new_id")


def _held_sentence(record_id: str, rows: list[dict]) -> str:
    """S-81: why a line on *record_id* is refused, naming each parked case
    that holds it and that case's reason -- the ledger's own sentence
    (`ledger_ops.held_text`), so the runner's refusal and the ledger's
    read the same. It names the lesson once (gate S1c nit: the reason
    repeated the id, "reject X: X: the overseer holds ...")."""
    return ledger_ops.held_text(record_id, rows)


def _held_lines(
    home: Path, items: object, held: dict[str, list[dict]] | None = None
) -> list[dict]:
    """S-81: the lines of a sheet (its raw `items` list) that name a lesson
    the overseer holds (`cases.held_lessons`), shaped like case-result
    items: kind `bad-line` -- the steward's own line is the mistake -- and
    :func:`_held_sentence` as the detail. The one check behind the repair
    turn's preview (:func:`_ledger_repair_message`) and apply time
    (:func:`_apply_packet`)."""
    if not isinstance(items, list):
        return []
    if held is None:
        held = cases.held_lessons(home)
    out: list[dict] = []
    for n, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        named = next(
            (str(item[key]) for key in _HELD_LINE_KEYS if str(item.get(key)) in held), None
        )
        if named is not None:
            out.append({
                "n": n, "id": named, "verb": str(item.get("verb")), "rc": 1,
                "state": "refused", "detail": _held_sentence(named, held[named]),
                "kind": "bad-line",
            })
    return out


def _holds_for(home: Path, case_id: str) -> dict[str, list[dict]]:
    """S-81: the holds a case is checked against, as a whole, before it is
    recorded -- empty for a case already in the ledger. That case is being
    re-driven (a park or a receipt that did not land, a retried line): it
    is never refused as a whole now (gate S1c D3; refusing it would strand
    the lines that still can apply). Instead each of its lines on a lesson
    held now is skipped (:func:`_without_held_lines`), and any other way
    it would touch one is refused line by line by the ledger itself
    (`ledger_ops.refuse_held`)."""
    rows = cases.list_cases(home)
    if any(row.get("case") == case_id for row in rows):
        return {}
    return cases.holds_from_rows(rows)


def _ended_for_run(row: object) -> bool:
    """S-81 (gate S1d D1): a disposition that ends its lesson for this run
    while leaving it to someone else -- `held` (the overseer came to hold
    it), or a park-now's `abandoned` naming its successor case. Such a
    lesson is decided again only by a fresh session in a later run, which
    sees the overseer's ruling."""
    return isinstance(row, dict) and (row.get("state") == "held" or _parked_already(row))


def _ended_lessons(packet: dict) -> set[str]:
    """The lessons of *packet* whose row ends them for this run."""
    return {
        str(rid) for rid, row in (packet.get("dispositions") or {}).items()
        if _ended_for_run(row)
    }


def _without_held_lines(
    home: Path, items: batch.Sheet, completed: dict[int, batch.ItemResult],
    ended: set[str] | frozenset[str] = frozenset(),
) -> tuple[batch.Sheet, list[str]]:
    """S-81 (gate S1c D3): a re-driven case's sheet minus each line whose
    own lesson the overseer holds now and that has not applied yet, and
    the lessons skipped. Re-sending such a line applied it: the re-drive
    took only the successful receipts as done, so a line refused once
    (busy, needs a person) was sent again after a person -- or the run
    itself -- had parked its lesson. The sheet keeps its identity and item
    numbers, as a resumed sheet does.

    Gate S1d D1: also each line whose lesson this run has already ended
    (*ended*, :func:`_ended_lessons`) -- held, or parked now -- whether or
    not it is still held. Once the overseer lets such a lesson go, the
    line written before its ruling must not apply: the row says "done for
    this run, decided again by a later run"."""
    held = cases.held_lessons(home)
    skipped = [
        item for item in items
        if (item.id in held or item.id in ended) and item.n not in completed
    ]
    if not skipped:
        return items, []
    kept = batch.Sheet(
        [item for item in items if item not in skipped],
        case=items.case, sheet_sha=items.sheet_sha, sheet_digest=items.sheet_digest,
    )
    return kept, list(dict.fromkeys(item.id for item in skipped))


def _held_case_problems(home: Path, case_data: dict, held: dict[str, list[dict]]) -> list[str]:
    """S-81, for the repair turn: what the case writer will refuse a staged
    case for (`cases.record`, the ledger-level hold) -- a case about a
    lesson the overseer holds, or one superseding a case about one (the
    overseer's own open parked case among them)."""
    problems = [
        f"names {rid}: {_held_sentence(str(rid), held[str(rid)])}"
        for rid in dict.fromkeys(case_data.get("records") or [])
        if str(rid) in held
    ]
    supersedes = case_data.get("supersedes")
    if isinstance(supersedes, str):
        row = next((r for r in cases.list_cases(home) if r.get("case") == supersedes), None)
        named = [str(rid) for rid in (row or {}).get("records") or [] if str(rid) in held]
        if named:
            problems.append(
                f"supersedes {supersedes}, a case about {', '.join(named)}, which the "
                "overseer holds: only the overseer's decision may supersede it -- name "
                "no `supersedes` here"
            )
    return problems


def _sheet_items(sheet_path: Path) -> object:
    """A staged sheet's raw `items`, or `None` when it has none."""
    raw = _read_yaml(sheet_path)
    return raw.get("items") if isinstance(raw, dict) else None


def _ledger_repair_message(
    home: Path, stage: Path, selected: dict[str, object], skip: frozenset[str] | set[str] = frozenset(),
    *, predecessors: dict[str, str] | None = None,
) -> str | None:
    """S-71 §5: the lines of the staged sheets the ledger would refuse as
    written, when the refusal is the model's to fix -- or `None`.

    A case the model parked, or one the runner will park
    (`_forced_parking_reason`, `_refiling_reason`), is skipped: none of
    its lines is applied.
    Each other sheet is previewed exactly as apply time will (the same
    `[reopen, verb]` sequence rule). A `status` refusal is collected only
    when the lesson's status is unchanged since selection. The preview
    runs without a staged `kind: reconsider` case (it is not in the
    ledger yet), but since S-73 item 6 it passes the ids that case covers
    to `batch.dry_run` (`reconsidered=`), which widens those lines as the
    real case will at apply time: every check after the status gate runs
    -- a re-decision's hook shape, its replay, its destination -- so a bad
    example is found while the repair turn can still fix it. A pair in
    *skip* (its stem) failed the runner's own per-pair check and is left
    out (2026-09-27).

    S-131 (2026-11-01): a `status` refusal of a lesson such a
    case covers is collected too. It used to be dropped (S-71), from when
    this preview could not widen a covered line; since S-73 item 6 it does,
    so a status refusal left in the widened preview is one apply time
    gives as well. Dropping it sent run-14405f3da1fe's two `confirm-held`
    lines on REJECTED lessons (a no-action reconsider keeping each
    rejection) to apply time, where the ledger refused them and both
    lessons were parked `ledger-refused` for the overseer.

    A case that would leave a pending or due lesson queued -- a `note`, `undefer` or
    `revise` with no `defer` to a later date and no deciding line -- is
    flagged too (:func:`_left_queued_problem`): it would apply, rewrite the
    record, and bring the lesson back every night.

    2026-10-07: a staged `kind: reconsider` case is also held to the
    status `verbs.reconsider` needs of each lesson it names
    (:func:`_reconsider_status_problem`). Before, a reconsider case naming
    a PENDING lesson passed every check here and was refused only at apply
    time, after the one repair turn was gone (run-9858d321b158: two
    pending lessons an earlier case had moved).

    S-81 (2026-10-08): a line naming a lesson the overseer holds is
    flagged by name (:func:`_held_lines`), before the ledger preview of
    that sheet; apply time refuses the whole case for it.

    S-88 (2026-10-16): a staged `kind: reconsider` case is also held to
    the predecessor `verbs.reconsider` needs for each lesson it names
    (:func:`_reconsider_coverage_problem`), read as the case will be
    recorded -- its own `supersedes`, else the one the runner fills in from
    *predecessors* (:func:`_predecessor_fill`). Before, a reconsider case
    for a lesson deferred by a bare `defer` (no case) passed every check
    here, was recorded, and was refused at apply time ("names no
    predecessor case"), kind `unclassified`: parked for the overseer, the
    steward's decision never applied (run-85e1b89015c0). Gate fold (F1): a
    predecessor another staged case takes first (:func:`_stage_claims`)
    counts as one this case cannot supersede."""
    found: list[str] = []
    case_found: list[str] = []
    held_found: list[str] = []
    queued_found: list[str] = []
    held = cases.held_lessons(home)
    fill = _predecessor_fill(home, stage, predecessors or {})
    claims = _stage_claims(stage, fill, skip)
    for case_path in sorted((stage / "cases").glob("*.yaml")):
        if case_path.stem in skip:
            continue
        sheet_path = stage / "sheets" / case_path.name
        case_data = _read_yaml(case_path)
        if isinstance(case_data, dict):
            held_found.extend(
                f"- cases/{case_path.name}: {problem}"
                for problem in _held_case_problems(home, case_data, held)
            )
        if not isinstance(case_data, dict) or case_data.get("kind") == "parked":
            continue
        reconsidered = _reconsidered_by(case_data)
        rerouted = _rerouted_by(case_data)
        if _forced_parking_reason(home, sheet_path, reconsidered, rerouted) is not None:
            continue
        if _refiling_reason(home, sheet_path) is not None:
            continue
        supersedes = case_data.get("supersedes") or fill.get(case_path.stem)
        for record_id in dict.fromkeys(str(rid) for rid in case_data.get("records") or []):
            if record_id not in reconsidered:
                continue
            problem = _reconsider_status_problem(home, record_id, selected.get(record_id))
            if problem is None:
                problem = _reconsider_coverage_problem(
                    home, record_id, supersedes, claims, case_path.stem
                )
            if problem is not None:
                case_found.append(f"- cases/{case_path.name}: {problem}")
        held_lines = _held_lines(home, _sheet_items(sheet_path), held)
        found.extend(
            f"- sheets/{sheet_path.name}: item {line['n']} ({line['verb']} {line['id']}): "
            f"{line['detail']}"
            for line in held_lines
        )
        sheet = _sheet_without_case(sheet_path)
        preview = batch.dry_run(
            home, sheet, actor="steward",
            hook_activation=config.hook_activation_enabled(home),
            reconsidered=reconsidered, rerouted=rerouted,
        )
        if _preview_is_clean_for_sequence(preview, sheet):
            items = _sheet_items(sheet_path)
            for record_id in dict.fromkeys(str(rid) for rid in case_data.get("records") or []):
                if record_id in held:
                    continue
                problem = _left_queued_problem(home, record_id, items)
                if problem is not None:
                    queued_found.append(f"- cases/{case_path.name}: {problem}")
        for line in _held_refusals(preview, sheet):
            if line.get("n") in {held_line["n"] for held_line in held_lines}:
                continue  # named above, by the hold
            kind = line.get("kind")
            record_id = str(line.get("id"))
            if kind == "status":
                if not _status_unchanged(home, record_id, selected.get(record_id)):
                    continue
            elif kind not in _REPAIRABLE_KINDS:
                continue
            found.append(
                f"- sheets/{sheet_path.name}: item {line.get('n')} "
                f"({line.get('verb')} {record_id}): {line.get('detail') or kind}"
            )
    sections: list[str] = []
    if found:
        sections.append("\n".join([
            "The ledger would refuse these lines of your sheets as written:",
            *found,
            "Fix each one: rewrite the line, choose a different destination or verb, or park the case",
            "with the reason that names its question. Leave every other file as it is.",
        ]))
    if case_found:
        sections.append("\n".join([
            "The ledger would refuse these reconsider cases as written:",
            *case_found,
            *_RECONSIDER_REPAIR_ADVICE,
        ]))
    if queued_found:
        sections.append("\n".join([
            "These cases leave a lesson pending or still deferred and due, so it",
            "would come back to you every night:",
            *queued_found,
            "Decide each one in its case: a deferral that should keep waiting takes a `defer` line",
            "with a new `until` after today (a `note` alone leaves it due); otherwise `reject`,",
            "`route`, `retire` or `replace` it, or park the case with the reason that names its",
            "question.",
        ]))
    if held_found:
        sections.append("\n".join([
            "The case writer would refuse these cases as written:",
            *held_found,
            "Decide none of those lessons: leave them out of every case, or add a note for the",
            "overseer to the parked case in overseer-notes.yaml instead.",
        ]))
    return "\n\n".join(sections) or None


#: What the repair turn says under a `kind: reconsider` case naming a lesson
#: whose status a reconsider cannot take (2026-10-07), or one no case it
#: could supersede covers (S-88). The statuses are the verb's own
#: (`ledger_ops.RECONSIDERABLE_STATUSES`).
_RECONSIDER_REPAIR_ADVICE = (
    "A `kind: reconsider` case is only for a lesson an earlier case placed, rejected or",
    f"deferred (status {', '.join(sorted(ledger_ops.RECONSIDERABLE_STATUSES))}), and it names that case in `supersedes`.",
    "A lesson that is pending -- even one an earlier case moved, or one that came back to you",
    "as a reconsider input -- and a lesson deferred without a case (a bare `defer`: no earlier",
    "case covers it) are decided with a `kind: resolution` case: change the case's `kind` to",
    "`resolution` and keep or fix its sheet. Where a line names the case that covers the",
    "lesson and no other case of yours names it, name that case in `supersedes` instead.",
    # S-88 gate fold (F1): naming a predecessor another staged case takes
    # only moves the refusal to that case.
    "A case is superseded once: lessons that share an earlier case are decided in ONE",
    "`kind: reconsider` case naming it (all of them in its `records` and its sheet). A lesson",
    "that case does not cover goes in its own `kind: resolution` case only if its status takes",
    "a resolution line (pending or deferred); a routed lesson needs its own covering case.",
    "Leave every other file as it is.",
)


def _as_recorded(data: dict, *, parked_entry: bool = False) -> dict:
    """A staged case as the runner will hand it to `cases.record`: the
    evidence items the runner drops (`cases.split_runner_evidence`) are
    gone, and a parked case carries the fields the runner sets for it
    (`_prepared_recipe`; `_maintain_manifest` for a parked.yaml entry)."""
    data, _dropped = cases.split_runner_evidence(dict(data))
    if parked_entry:
        return {**data, "kind": "parked", "outcome": "parked", "parked_for": "overseer"}
    if data.get("kind") == "parked":
        return {**data, "outcome": "parked", "parked_for": "overseer"}
    return data


def _case_rule_message(stage: Path) -> str | None:
    """2026-09-26: the staged cases the case writer would refuse as written
    -- its schema, its secret scan and its heading refusal, run through
    `cases.check_case_data`, the writer's own rules -- or `None`.

    Before this, those rules ran only when the case was written, after the
    one repair turn was gone. A file this cannot read is skipped: the
    format check names it. A case still refused after the repair turn is
    refused alone at apply time; the other cases of the packet proceed."""
    found: list[str] = []
    for case_path in sorted((stage / "cases").glob("*.yaml")):
        try:
            data = _read_yaml(case_path)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        try:
            cases.check_case_data(_as_recorded(data), withhold_spans=True)
        except cases.CaseError as exc:
            found.append(f"- cases/{case_path.name}: {exc}")
    try:
        entries = _stage_entries(stage / "parked.yaml")
    except ValueError:
        entries = []
    for number, entry in enumerate(entries, start=1):
        try:
            cases.check_case_data(_as_recorded(entry, parked_entry=True), withhold_spans=True)
        except cases.CaseError as exc:
            found.append(f"- parked.yaml entry {number}: {exc}")
    if not found:
        return None
    return "\n".join([
        "The case checker would refuse these cases as written:",
        *found,
        "Fix each one in place. A case still refused after this turn is refused on its own,",
        "and its lessons are not decided this run; the other cases go ahead.",
    ])


def _first_pass_path(home: Path, run_id: str, packet_index: int) -> Path:
    """Where a packet's validated first pass is kept while its repair turn
    runs (2026-09-27, audit finding 2): in the cache, OUTSIDE the run
    directory the session may write in, so the repair session cannot touch
    it."""
    return steward_dir(home) / "first-pass" / run_id / f"packet-{packet_index:04d}"


def _flag_lines(message: str | None) -> list[str]:
    """The flagged lines of a repair message (`_case_rule_message`,
    `_ledger_repair_message`): one ``- <file>: ...`` line per problem."""
    return [line for line in (message or "").splitlines() if line.startswith("- ")]


def _flag_key(line: str) -> str:
    """The file (or parked.yaml entry) a flagged line is about."""
    return line[2:].split(": ", 1)[0]


def _repair_made_worse(before: list[str], after: list[str]) -> bool:
    """A repair turn left the stage worse than the first pass when it
    flags more lines, or flags a file the first pass had clean."""
    return len(after) > len(before) or bool(
        {_flag_key(line) for line in after} - {_flag_key(line) for line in before}
    )


def _returned_for(home: Path, inputs: list[dict]) -> dict[str, dict]:
    """S-71 §4.6: for each input of this packet that a committed run record
    sent back at its CURRENT input version, the case that decided it and
    the ledger's words -- what the brief's sent-back block shows."""
    # U3a: a row selected under the record's blob also matches a
    # disposition written under its proposal blob before the change.
    wanted = {
        row["record"]: {row.get("version"), row.get("legacy_version")} - {None}
        for row in inputs
        if isinstance(row, dict) and isinstance(row.get("record"), str)
    }
    out: dict[str, dict] = {}
    for manifest in committed_manifests(home):
        for packet in manifest.get("packets") or []:
            for record_id, row in (packet.get("dispositions") or {}).items():
                if (
                    record_id in wanted
                    and isinstance(row, dict)
                    and row.get("state") == "returned"
                    and row.get("input_version") in wanted[record_id]
                ):
                    out[record_id] = {
                        "case": row.get("case"),
                        "lines": [str(row.get("reason") or row.get("kind") or "")],
                    }
    return out


def _make_parked_case(case_path: Path, reason: str) -> None:
    raw = _read_yaml(case_path)
    if not isinstance(raw, dict):
        raise ValueError(f"{case_path.name}: case must be a mapping")
    raw = dict(raw)
    raw["kind"] = "parked"
    raw["outcome"] = "parked"
    raw["parked_for"] = "overseer"
    raw["parked_reason"] = reason
    _dump_yaml(case_path, raw)


def _stage_entries(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    raw = _read_yaml(path)
    values: object = raw
    if isinstance(raw, dict):
        for key in ("items", "entries", "updates"):
            if key in raw:
                values = raw[key]
                break
    if not isinstance(values, list) or not all(isinstance(item, dict) for item in values):
        raise ValueError(f"{path.name}: expected a list of mapping entries")
    return [dict(item) for item in values]


def _incorporate_revisions(stage: Path) -> None:
    """Put declared revisions into their owning case sheet before validation."""
    for revision in _stage_entries(stage / "revisions.yaml"):
        sheet_name = revision.pop("sheet", revision.pop("case", None))
        if not isinstance(sheet_name, str):
            raise ValueError("revisions.yaml: every entry needs sheet or case")
        if not sheet_name.endswith(".yaml"):
            sheet_name += ".yaml"
        sheet_path = stage / "sheets" / sheet_name
        raw = _read_yaml(sheet_path)
        if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
            raise ValueError(f"revisions.yaml: {sheet_name} is not a decision sheet")
        item = dict(revision)
        item["verb"] = "revise"
        item["by"] = "steward"
        raw = dict(raw)
        existing = [entry for entry in raw["items"] if isinstance(entry, dict)]
        if item in existing:
            continue
        insert_at = next(
            (
                index
                for index, existing_item in enumerate(raw["items"])
                if isinstance(existing_item, dict)
                and existing_item.get("id") == item.get("id")
                and existing_item.get("verb") == "route"
            ),
            len(raw["items"]),
        )
        raw["items"] = [
            *raw["items"][:insert_at],
            item,
            *raw["items"][insert_at:],
        ]
        _dump_yaml(sheet_path, raw)


def _new_case_id() -> str:
    return "case-" + uuid.uuid4().hex[:8]


def _withheld_refusal(texts: list[str]) -> str | None:
    """The secret-scan refusal for *texts*, or `None` when they scan clean.
    The message is committed into the run record, so it names each hit's
    rule and offsets, never the matched span (2026-09-26)."""
    hits = [hit for text in texts for hit in secret_scan(text)]
    if not hits:
        return None
    return format_refusal([dataclass_replace(hit, span="[withheld]") for hit in hits])


def _predecessor_fill(home: Path, stage: Path, predecessors: dict) -> dict[str, str]:
    """Which staged case the runner names as the successor of its lessons'
    predecessor case (`supersedes`), by stem. A case is superseded once --
    `cases.record` refuses a second successor -- so a predecessor is filled
    in on ONE case at most (2026-10-07, gate S1 way 1), and on none when:

    * a staged case names it itself;
    * the ledger shows it superseded already -- an earlier attempt of the
      same packet decided another of its lessons (2026-10-08, gate S1b F2:
      filled in again, the case writer refused the case);
    * the case's records span more than one predecessor (a reconsider
      case is refused alone later, :func:`_spanning_reconsider_refusal`;
      a case of another kind records with no predecessor).

    When two staged cases could take it, a ``kind: reconsider`` case does,
    since it cannot record without one; a ``resolution`` case records
    either way (gate S1b F3: file-name order decided, and a reconsider
    case that sorted second was refused). Cases of one kind go in file
    order."""
    staged = [
        (path.stem, _read_yaml(path)) for path in sorted((stage / "cases").glob("*.yaml"))
    ]
    claimed = {
        str(data["supersedes"])
        for _stem, data in staged
        if isinstance(data, dict) and data.get("supersedes")
    }
    claimed |= {str(row.get("case")) for row in cases.list_cases(home) if row.get("superseded_by")}
    fill: dict[str, str] = {}
    for reconsider_first in (True, False):
        for stem, data in staged:
            if not isinstance(data, dict) or data.get("supersedes"):
                continue
            if (data.get("kind") == "reconsider") is not reconsider_first:
                continue
            named = {
                predecessors[rid] for rid in data.get("records") or [] if rid in predecessors
            }
            if len(named) != 1:
                continue
            (predecessor,) = named
            if predecessor not in claimed:
                fill[stem] = str(predecessor)
                claimed.add(str(predecessor))
    return fill


def _spanning_reconsider_refusal(
    name: str, case_data: Mapping, predecessor_ids: set
) -> str | None:
    """S-104, fix round 1 (gate MAJOR 1): why a `kind:
    reconsider` case whose records were placed by more than one earlier
    case cannot be recorded (it supersedes exactly one), or ``None``. Until
    this round `_prepared_recipe` RAISED here, before the parking branch and
    outside any handler, so one such case ended the whole steward run and
    came back on every run until the attempt cap. It is now refused alone,
    as a case refused before it was recorded (sent back once, parked on a
    second refusal), and the rest of the packet goes on. A case of any other
    kind records without a predecessor: the runner fills none in for it
    (:func:`_predecessor_fill`). The stage check names the `@intact` shape
    first (:func:`_placement_decision_problem`), while the repair turn can
    still fix it."""
    if case_data.get("kind") != "reconsider" or len(predecessor_ids) < 2:
        return None
    return (
        f"{name}: records span more than one predecessor case "
        f"({', '.join(sorted(str(p) for p in predecessor_ids))}); a `kind: reconsider` "
        "case supersedes exactly one"
    )


def _prepared_recipe(
    home: Path,
    stage: Path,
    manifest: dict,
    packet: dict,
) -> None:
    """Freeze validated case/sheet/maintenance instructions before phase A."""
    run_id = str(manifest["run_id"])
    predecessors = packet.get("predecessors") or {}
    recipes = manifest.setdefault("cases", {})
    # 2026-09-27 (audit finding 3): an attempt that decides the lessons an
    # earlier attempt left uncovered keeps that attempt's (settled) cases
    # and operations beside its own.
    packet_case_ids: list[str] = list(packet.get("case_ids") or [])
    earlier_maintenance: list[dict] = list(packet.get("maintenance") or [])
    dropped_rows: list[dict] = []
    versions = {row["record"]: row.get("version") for row in packet.get("inputs") or []}
    fill = _predecessor_fill(home, stage, predecessors)
    for case_path in sorted((stage / "cases").glob("*.yaml")):
        stem = case_path.stem
        sheet_path = stage / "sheets" / f"{stem}.yaml"
        case_data = _read_yaml(case_path)
        if not isinstance(case_data, dict):
            raise ValueError(f"{case_path.name}: case must be a mapping")
        case_data = dict(case_data)
        case_data["run_id"] = run_id
        # 2026-09-25 (run-d8f5e198ff4f): an evidence item quoting a heading
        # line is dropped HERE, before the case text is frozen into the
        # committed run record, so the quote never reaches the ledger; the
        # decision records with the rest of its evidence. 2026-09-26
        # (run-1ca3de428b35): so is an item whose quote or ref matched the
        # secret scan -- dropped before the prepared-text scan below, which
        # would otherwise refuse the whole packet over it.
        case_data, dropped_evidence = cases.split_runner_evidence(case_data)
        predecessor_ids = {
            predecessors[rid]
            for rid in case_data.get("records") or []
            if rid in predecessors
        }
        if predecessor_ids and not case_data.get("supersedes") and stem in fill:
            case_data["supersedes"] = fill[stem]
        preview_failure = None
        try:
            parking_reason = _forced_parking_reason(
                home, sheet_path, _reconsidered_by(case_data), _rerouted_by(case_data)
            )
        except Exception as exc:
            preview_failure = _preview_failure(home, exc)
            parking_reason = None
        if (
            case_data.get("kind") == "parked"
            and case_data.get("parked_reason") == cases.SKILL_PROPOSAL_REASON
        ):
            # Integration 2026-10-31 (sk6 gate MINOR): a skill proposal keeps
            # its reason even when the runner's own check fires on its
            # tentative sheet (a plain host's committed file). That sheet is
            # never applied, so the override gained nothing, and a proposal
            # recorded under another reason is one phase B never sees as a
            # proposal (every skill-proposal case owes a disposition).
            parking_reason = cases.SKILL_PROPOSAL_REASON
        if parking_reason is None and case_data.get("kind") == "parked":
            # The MODEL parked this case (method section 12): it could not
            # decide alone. Until 2026-09-20 only the runner's own two
            # checks above set a parking reason, so a case the model
            # parked was recorded as a question for the overseer AND had
            # its sheet applied in the same run. Its sheet now takes the
            # path every parked case takes: each item is receipted
            # `parked`, nothing is dispatched, and the lesson stays
            # pending for the overseer. The sheet is the model's
            # tentative answer, on record and not acted on. The reason
            # was checked by `_check_stage`. When the runner's
            # own check fires too (a plain host's committed file), its
            # reason wins, except for a `skill-proposal`, which keeps its own
            # (the block above). (Until U3b a hook route was one of the
            # runner's own checks; since S-72 the steward decides hooks.)
            parking_reason = str(case_data.get("parked_reason"))
        if parking_reason is None:
            # 2026-10-06: a case that would move a lesson the steward has
            # already moved is a disagreement about where it belongs, and
            # is parked for the overseer (`_FILING_MOVE_LIMIT`). Checked
            # last, so a case the model parked keeps its own reason.
            parking_reason = _refiling_reason(home, sheet_path)
        if parking_reason is None:
            repeated = [row for row in packet.get("inputs") or []
                        if row.get("previously_left_queued") and row["record"] in case_data["records"]]
            if repeated:
                # A person can change the lesson while the model is writing.
                versions_now = _committed_blobs(home, [home / row["path"] for row in repeated])
                lines = _sheet_items(sheet_path)
                still_queued = [
                    row["record"] for row in repeated
                    if versions_now.get(home / row["path"]) == row["version"]
                    and _left_queued_problem(home, row["record"], lines)
                ]
                if still_queued:
                    parking_reason = "attempts-exhausted"
                    case_data["question"] = (
                        f"Two consecutive decisions left {', '.join(still_queued)} queued. "
                        f"Decide the lesson using the evidence below. {case_data['question']}"
                    )
        if parking_reason is not None:
            case_data["kind"] = "parked"
            case_data["outcome"] = "parked"
            case_data["parked_for"] = "overseer"
            case_data["parked_reason"] = parking_reason
        case_text = _yaml_text(case_data)
        fsops.atomic_write(case_path, case_text, fsync=True)
        case_id = _new_case_id()
        sheet = _prepare_sheet(sheet_path, case_id)
        sheet_text = sheet_path.read_text(encoding="utf-8")
        refusal = _withheld_refusal(
            [case_text, sheet_text, *(row["ref"] for row in dropped_evidence)]
        )
        if refusal is None:
            refusal = _spanning_reconsider_refusal(case_path.name, case_data, predecessor_ids)
        refusal_kind = "bad-line"
        if refusal is None and preview_failure is not None:
            refusal = preview_failure
            refusal_kind = "unclassified"
        if refusal is not None:
            # Nothing of this case's text is frozen into the run record: it
            # holds the hit. 2026-10-08 (gate S1b F6): its lessons used to
            # get a bare `refused` row here -- no kind, no case -- which
            # `_terminal_versions` counts as a decision, so a LESSON input
            # was stranded for good. A hit in the steward's own text is S-71's
            # `bad-line` (`batch._typed_kind`: a secret in the line, not the
            # record), so the case is frozen as a stub -- its records and the
            # scan's rule and offsets, no text -- that apply time settles as
            # a case refused before it was recorded
            # (:func:`_refuse_unrecorded_case`): sent back once, parked on a
            # second refusal of the same version.
            _journal(home, {"ts": chrono.now_iso(), "run_id": run_id,
                "status": "refused", "stage_file": case_path.name, "error": refusal})
            stub_records = [
                str(rid) for rid in dict.fromkeys(case_data.get("records") or [])
                if rid in versions
            ]
            recipes[case_id] = {
                "case": "", "sheet": "", "sheet_name": sheet_path.name,
                "sheet_sha": None, "sheet_digest": None, "items": [],
                "maintenance": [], "dispositions": [], "packet": packet["index"],
                "phase": "prepared", "parking_reason": None, "dropped_evidence": [],
                "unrecorded_refusal": {
                    "records": stub_records,
                    "lines": [
                        {"id": rid, "verb": "case", "rc": 1, "state": "refused",
                         "detail": refusal, "kind": refusal_kind}
                        for rid in stub_records
                    ],
                    "error": refusal,
                },
            }
            packet_case_ids.append(case_id)
            continue
        dropped_rows.extend(
            {"case": case_id, "stage_file": case_path.name, **row} for row in dropped_evidence
        )
        recipes[case_id] = {
            "case": case_text,
            "sheet": sheet_text,
            "sheet_name": sheet_path.name,
            "sheet_sha": sheet.sheet_sha,
            "sheet_digest": sheet.sheet_digest,
            "items": [
                {"n": item.n, "id": item.id, "verb": item.verb}
                for item in sheet
            ],
            "maintenance": [],
            "dispositions": [],
            "packet": packet["index"],
            "phase": "prepared",
            "parking_reason": parking_reason,
            "dropped_evidence": dropped_evidence,
        }
        packet_case_ids.append(case_id)

    maintenance: list[dict] = []
    for kind, filename in (
        ("statement", "statements.yaml"),
        ("model", "model-updates.yaml"),
        ("parked-case", "parked.yaml"),
        # S-81: a note for the overseer on a lesson it holds.
        ("note", _NOTES_FILE),
    ):
        for item in _stage_entries(stage / filename):
            payload = dict(item)
            parked_dropped: list[dict] = []
            if kind == "parked-case":
                # 2026-09-25/26: as for a decided case above -- dropped
                # before the payload is frozen into the committed run record
                # and before the secret scan below.
                payload, parked_dropped = cases.split_runner_evidence(payload)
            refusal = _withheld_refusal(
                [_yaml_text(payload), *(row["ref"] for row in parked_dropped)]
            )
            if refusal is not None:
                # 2026-09-26: this operation alone is refused, and its
                # payload (which holds the hit) is never frozen.
                _journal(home, {"ts": chrono.now_iso(), "run_id": run_id,
                    "status": "refused", "stage_file": filename, "error": refusal})
                payload, parked_dropped = {}, []
            ordinal = len(earlier_maintenance) + len(maintenance) + 1
            identity_bytes = json.dumps(
                {
                    "packet": packet["index"],
                    "ordinal": ordinal,
                    "kind": kind,
                    "payload": payload,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            operation = {
                "id": "op-" + hashlib.sha256(identity_bytes).hexdigest()[:12],
                "kind": kind,
                "payload": payload,
                "state": "pending" if refusal is None else "refused",
                "baseline": None,
                "result": None if refusal is None else {"state": "refused", "error": refusal},
            }
            if kind == "parked-case":
                operation["reserved_case_id"] = _new_case_id()
                operation["dropped_evidence"] = parked_dropped
                dropped_rows.extend(
                    {"case": operation["reserved_case_id"], "stage_file": filename, **row}
                    for row in parked_dropped
                )
            maintenance.append(operation)

    for row in dropped_rows:
        _journal(home, {"ts": chrono.now_iso(), "run_id": run_id,
            "status": "evidence-dropped", **row})
    packet["case_ids"] = packet_case_ids
    packet["maintenance"] = [*earlier_maintenance, *maintenance]
    packet["phase"] = "prepared"
    packet["failure"] = None
    packet["bound"] = None
    packet["dispositions"] = dict(packet.get("dispositions") or {})


_RECEIPT_RE = re.compile(
    r"sheet=.*#(?P<sheet>[0-9a-f]{8}) item=(?P<item>[1-9][0-9]*).*?→ "
    r"(?P<state>[a-z-]+)(?: \(exit (?P<rc>-?[0-9]+)\))?"
)


def _committed_receipts(home: Path, case_id: str, sheet_sha: str) -> dict[int, batch.ItemResult]:
    try:
        view = cases.show(home, case_id, evidence_only=False)
    except cases.CaseError:
        return {}
    out: dict[int, batch.ItemResult] = {}
    for match in _RECEIPT_RE.finditer(view.sections.get("Application", "")):
        if match.group("sheet") != sheet_sha:
            continue
        n = int(match.group("item"))
        state = match.group("state")
        if state not in _SUCCESS_RECEIPT_STATES:
            continue
        # The caller validates the id/verb against the immutable sheet.
        out[n] = batch.ItemResult(
            n=n,
            id="lrn-00000000",
            verb="unknown",
            rc=int(match.group("rc") or 0),
            state=state,
        )
    return out


def _verify_mutation_commit(
    home: Path, sha: str, ref: execution_evidence.ExecutionRef, item: batch.SheetItem
) -> bool:
    """Require the candidate commit to contain the referenced record effect."""
    if item.verb == "premises" and item.fields.get("action") == "restore-region":
        # S-104, fix round 1: a restore commits the compile
        # record alone (no record file), under its own subject
        # (`verbs.restore_region`); that subject for this lesson is its effect.
        shown = gitops._git(home, "log", "-1", "--format=%s", sha)  # noqa: SLF001
        return shown.returncode == 0 and shown.stdout.strip() == (
            f"{verbs.RESTORE_REGION_SUBJECT}{ref.record_id}"
        )
    changed = gitops.git_path_list(home, "diff-tree", "--no-commit-id", "--name-only", "-r", "-z", sha)
    paths = [path for path in changed if path.endswith(f"{ref.record_id}.md")]
    if not paths:
        return False
    expected_status = {
        "route": "routed",
        "reject": "rejected",
        "defer": "deferred",
        "reopen": "pending",
        "undefer": "pending",
        "retire": "superseded",
        "supersede": "superseded",
        # E1 fold 1 (gate R4): the commit must supersede the first lesson;
        # whether the whole line applied is `_recovered_items`' state read.
        "replace": "superseded",
    }.get(ref.verb)
    for rel in reversed(paths):
        shown = gitops._git(home, "show", f"{sha}:{rel}")  # noqa: SLF001
        if shown.returncode != 0:
            continue
        try:
            record = Record.from_text(shown.stdout)
        except RecordError:
            continue
        if expected_status is not None and record.status != expected_status:
            continue
        if item.verb == "route" and (record.routing or {}).get("destination") != item.fields.get("dest"):
            continue
        if item.verb in {"rehome", "rescope"} and record.scope != item.fields.get("to"):
            continue
        if item.verb == "retire" and record.superseded_by != f"covered_by:{item.fields.get('covered_by')}":
            continue
        if item.verb == "supersede" and record.superseded_by != item.fields.get("new_id"):
            continue
        if item.verb == "revise" and str(item.fields.get("text") or "") not in record.body:
            continue
        return True
    return False


def _recovered_items(
    home: Path,
    manifest: dict,
    case_id: str,
    recipe: dict,
    sheet: batch.Sheet,
) -> dict[int, batch.ItemResult]:
    completed = _committed_receipts(home, case_id, str(recipe["sheet_sha"]))
    by_n = {item.n: item for item in sheet}
    for n, item_result in list(completed.items()):
        item = by_n.get(n)
        if item is None:
            completed.pop(n, None)
            continue
        item_result.id = item.id
        item_result.verb = item.verb
    for item in sheet:
        if item.n in completed:
            continue
        ref = execution_evidence.ExecutionRef(
            run_id=str(manifest["run_id"]),
            case_id=case_id,
            sheet_sha=str(recipe["sheet_sha"]),
            sheet_digest=str(recipe["sheet_digest"]),
            item=item.n,
            record_id=item.id,
            verb=item.verb,
            actor="steward",
        )
        execution_evidence.validate_manifest_ref(manifest, ref)
        sha = execution_evidence.find_mutation_commit(
            home, ref, after=str(manifest["start_head"]), at="HEAD"
        )
        if sha is None:
            try:
                sha = execution_evidence.find_compound_proof_commit(
                    home, ref, after=str(manifest["start_head"]), at="HEAD"
                )
            except execution_evidence.ExecutionEvidenceError:
                sha = None
        if sha is None or not _verify_mutation_commit(home, sha, ref, item):
            continue
        if item.verb == "replace":
            # E1 fold 1 (gate D1): a proof commit shows only that the first
            # lesson was superseded. The line is established only when the
            # SAME state read `batch.classify` makes says applied -- every
            # `also` lesson superseded by the same new lesson. A half-applied
            # merge is left out of `completed`, so the retry re-dispatches
            # the line and the verb's own idempotence read finishes it.
            made = batch.replace_made(home, item.id, item.fields)
            if made is None:
                continue
            host = verbs.recompile(
                home, no_push=True, only_records=verbs.replace_host_records(home, item.id)
            )
            refused = verbs.recompile_refusals(host, made.id)
            completed[item.n] = batch.ItemResult(
                n=item.n, id=item.id, verb=item.verb, rc=1 if refused else 0, sha=sha,
                state="unresolved-host" if refused else "applied",
                detail=refused[0] if refused else None,
                evidence=(
                    "ledger mutation proven; host result established by recompile"
                    if refused else "ledger mutation and host result established by recompile"
                ),
            )
            continue
        restores = item.verb == "premises" and item.fields.get("action") == "restore-region"
        if item.verb in {"route", "rehome", "rescope"} or restores:
            # S-104, fix round 1 (gate MINOR 1): a
            # `restore-region` line's block is written after its ledger
            # commit, so one that crashed in between left a `stale` block
            # (the person's words the case decided to overwrite, still
            # loaded), which the daily check reads as intact and never
            # offers again. It is finished here, like a route's host leg.
            #
            # Sweep 2, R2 (2026-09-27): judge THIS record's own target(s)
            # only. A ledger-wide recompile here rewrote every other stale
            # host target while checking one item, and any unrelated
            # skipped target (a user's uncommitted edit to another
            # SKILL.md) became this item's `unresolved-host`, halting it
            # and every later case on every attempt.
            host = verbs.recompile(home, no_push=True, only_records=[item.id])
            refused = verbs.recompile_refusals(host, item.id)
            if refused:
                completed[item.n] = batch.ItemResult(
                    n=item.n,
                    id=item.id,
                    verb=item.verb,
                    rc=1,
                    sha=sha,
                    state="unresolved-host",
                    detail=refused[0],
                    evidence="ledger mutation proven; host result established by recompile",
                )
            else:
                completed[item.n] = batch.ItemResult(
                    n=item.n,
                    id=item.id,
                    verb=item.verb,
                    rc=0,
                    sha=sha,
                    state="applied",
                    # the commit subject a restore's result carries
                    # (`verbs._restores_a_region`), as `batch` sets it
                    detail=f"{verbs.RESTORE_REGION_SUBJECT}{item.id}" if restores else None,
                    evidence="ledger mutation and host result established by recompile",
                )
        elif item.verb in verbs.RECONSIDER_RETIRING_VERBS:
            # a-apply hand-off (2026-12-04): a reconsider reject/defer of a
            # placed lesson takes its line out of the host only after the
            # ledger commit; a deferred lesson has left `resolved/`, so no
            # recompile finds that placement. Finish the verb's own host
            # retirement from the lesson as it stood before the commit.
            refused = verbs.finish_reconsider_retirement(home, item.id, sha, verb=item.verb)
            completed[item.n] = batch.ItemResult(
                n=item.n,
                id=item.id,
                verb=item.verb,
                rc=1 if refused else 0,
                sha=sha,
                state="unresolved-host" if refused else "applied",
                detail=refused[0] if refused else None,
                evidence=(
                    "ledger mutation proven; host retirement not established"
                    if refused else "ledger mutation proven; host retirement finished"
                ),
            )
        else:
            completed[item.n] = batch.ItemResult(
                n=item.n,
                id=item.id,
                verb=item.verb,
                rc=0,
                sha=sha,
                state="applied",
                evidence=f"ledger mutation proven by commit {sha}",
            )
    return completed


def _write_recipe_stage(run_dir: Path, packet_index: int, case_id: str, recipe: dict) -> tuple[Path, Path]:
    stage = run_dir / "steward" / f"packet-{packet_index:04d}"
    case_path = stage / "cases" / f"{case_id}.yaml"
    sheet_path = stage / "sheets" / str(recipe["sheet_name"])
    case_path.parent.mkdir(parents=True, exist_ok=True)
    sheet_path.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(case_path, str(recipe["case"]), fsync=True)
    fsops.atomic_write(sheet_path, str(recipe["sheet"]), fsync=True)
    return case_path, sheet_path


def _model_entries(home: Path) -> list[dict]:
    shown = user_model.show(home)
    return [
        {**entry, "container": container}
        for container, entries in (shown.get("containers") or {}).items()
        for entry in entries
    ]


#: S-81: the stage file of the steward's notes for the overseer, one entry
#: per note, on a lesson the overseer holds (`steward_prompt.OUTPUT_CONTRACT`).
_NOTES_FILE = "overseer-notes.yaml"
#: ... the observation kind a note is recorded as (`cases.OBSERVE_KINDS`):
#: `examined`, what the steward did. Never `statement` or
#: `dependency-moved`, which with a `ref` would queue the case for a
#: reconsider (`_reconsider_proposals`), and none of the others fits.
_NOTE_KIND = "examined"
#: ... and its longest text, the bound of a committed failure detail.
_NOTE_MAX = _FAILURE_DETAIL_MAX


def _note_observation_id(case_id: str, operation_id: str) -> str:
    """The reserved id of a note's observation, so a re-driven operation
    lands it once (as `_observe_abandonment` does)."""
    return "obs-" + hashlib.sha256(f"{case_id}:{operation_id}".encode("utf-8")).hexdigest()[:8]


def _add_overseer_note(home: Path, payload: dict, operation_id: str) -> str:
    """S-81: one entry of `overseer-notes.yaml` -- ``{case, text}`` -- as an
    `examined` later observation by the steward on that case, which must be
    one the overseer has yet to decide (`cases.awaiting_overseer`). The
    only thing the steward may do about a lesson the overseer holds (the
    user's words, 2026-10-08: "it can add notes for the overseer if it
    wants to"). The text is folded to one line; `cases.observe` scans it
    and refuses a heading line. Returns the observation id."""
    unknown = sorted(set(payload) - {"case", "text"})
    if unknown:
        raise ValueError(f"{_NOTES_FILE}: unknown key(s) {unknown}; an entry is case and text")
    case_id, text = payload.get("case"), payload.get("text")
    flat = " ".join(str(text).split()) if isinstance(text, str) else ""
    if not isinstance(case_id, str) or not flat:
        raise ValueError(f"{_NOTES_FILE}: every entry needs a case id and a non-empty text")
    if len(flat) > _NOTE_MAX:
        raise ValueError(f"{_NOTES_FILE}: a note is at most {_NOTE_MAX} characters")
    if case_id not in {row.get("case") for row in cases.awaiting_overseer(home)}:
        raise ValueError(
            f"{_NOTES_FILE}: {case_id} is not a parked case the overseer has yet to "
            "decide; a note goes only on one of those"
        )
    return cases.observe(
        home, case_id, _NOTE_KIND, text=flat, by="steward",
        reserved_id=_note_observation_id(case_id, operation_id),
    )


def _maintenance_result(home: Path, operation: dict) -> dict | None:
    """Recognize an owner commit that landed before its manifest result."""
    payload = dict(operation["payload"])
    if operation["kind"] == "statement":
        source = payload.get("source")
        ref = source.get("message_ref") if isinstance(source, dict) else None
        matches = [
            row for row in statements.list_statements(home)
            if row.get("verbatim") == payload.get("verbatim")
            and row.get("source", {}).get("message_ref") == ref
        ]
        if len(matches) == 1:
            return {"state": "applied", "id": matches[0]["id"], "recovered": True}
        if len(matches) > 1:
            return {"state": "refused", "error": "ambiguous statement addition"}
    elif operation["kind"] == "model":
        action = payload.get("action", "add")
        if action == "add":
            baseline = set(operation.get("baseline") or [])
            # Match what add_entry serializes and its reader returns. Optional
            # empty lists have no field at all in the stored entry.
            expected = {k: v for k, v in payload.items() if k not in {"action", "by", "held_since"}}
            if expected.get("source") == "system-reading":
                expected.pop("recorded_by", None)  # stored only for an own-words entry
            for key in ("because", "ref"):
                if isinstance(expected.get(key), str):
                    expected[key] = user_model._parse_scalar(expected[key].strip())
            if isinstance(expected.get("title"), str):
                expected["title"] = expected["title"].rstrip()
            lists = {}
            for key in ("conditions", "statements", "basis"):
                if key in expected:
                    try:
                        values = user_model._text_list(key, expected.pop(key))
                    except user_model.UserModelUsageError:
                        return None  # let the normal writer report the invalid payload
                    lists[key] = user_model._parse_scalar(user_model._fmt_list(values))
            matches = [
                row for row in _model_entries(home)
                if row.get("id") not in baseline
                and all(row.get(key) == value for key, value in expected.items())
                and all(row.get(key, []) == value for key, value in lists.items())
            ]
            if len(matches) == 1:
                return {"state": "applied", "id": matches[0]["id"], "recovered": True}
            if len(matches) > 1:
                return {"state": "refused", "error": "ambiguous user-model addition"}
        elif action == "lapse":
            match = next((row for row in _model_entries(home) if row.get("id") == payload.get("id")), None)
            if match is not None and match.get("status") == "LAPSED":
                return {"state": "applied", "id": payload.get("id"), "recovered": True}
    elif operation["kind"] == "parked-case":
        reserved = operation.get("reserved_case_id")
        if any(row.get("case") == reserved for row in cases.list_cases(home, only_ok=True)):
            return {"state": "applied", "id": reserved, "recovered": True}
    elif operation["kind"] == "note":
        # Landed before the overseer decided the case, then the run died:
        # the note is on the case, whatever the case is now.
        case_id = payload.get("case")
        if isinstance(case_id, str) and cases.CASE_ID_RE.fullmatch(case_id):
            reserved = _note_observation_id(case_id, str(operation["id"]))
            try:
                view = cases.show(home, case_id, evidence_only=False)
            except (cases.CaseError, OSError):
                return None
            if f"- {reserved} " in view.sections.get("Later observations", ""):
                return {"state": "applied", "id": reserved, "recovered": True}
    return None


def _maintain_manifest(home: Path, run_id: str, packet_index: int) -> tuple[int, bool]:
    """Run committed maintenance operations, checkpointing each result."""
    refused = 0
    while True:
        manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
        packet = manifest["packets"][packet_index - 1]
        operation = next(
            (row for row in packet.get("maintenance") or [] if row.get("state") not in {"applied", "refused"}),
            None,
        )
        if operation is None:
            return refused, False
        if operation["state"] == "pending":
            baseline = None
            if operation["kind"] == "model" and operation["payload"].get("action", "add") == "add":
                baseline = [row["id"] for row in _model_entries(home)]
            operation_id = operation["id"]
            _update_manifest(
                home, run_id, reason=f"maintenance start {operation_id}",
                update=lambda current, op_id=operation_id, value=baseline: next(
                    op for op in current["packets"][packet_index - 1]["maintenance"]
                    if op["id"] == op_id
                ).update(state="started", baseline=value),
            )
            continue
        recovered = _maintenance_result(home, operation)
        try:
            if recovered is None:
                payload = dict(operation["payload"])
                if operation["kind"] == "statement":
                    source = payload.get("source")
                    if not isinstance(source, dict):
                        raise statements.StatementUsageError("statement add: source must be a mapping")
                    ref = source.get("message_ref")
                    if not isinstance(ref, str) or not (
                        ref.startswith("transcript:") or ref.startswith("conversation:")
                        or ref.startswith("workspace:")
                    ):
                        raise statements.StatementUsageError(
                            "statement add: source.message_ref must be transcript:<session>#L<n>, "
                            "conversation:<obs-id> or workspace:<item-id>#T<n>"
                        )
                    recovered = {
                        "state": "applied",
                        "id": statements.add(home, verbatim=payload.get("verbatim", ""), source=source,
                            recorded_by="steward", answers=payload.get("answers"), scope=payload.get("scope"),
                            uncertainty=payload.get("uncertainty"), amends=payload.get("amends")),
                    }
                elif operation["kind"] == "model":
                    action = payload.pop("action", "add")
                    payload.pop("by", None)
                    if action == "add":
                        if payload.get("source") != "system-reading":
                            raise user_model.UserModelError(
                                "steward model updates may add provisional system readings only"
                            )
                        recovered = {"state": "applied", "id": user_model.add_entry(home, by="steward", **payload)}
                    elif action == "lapse":
                        entry_id = payload.pop("id", "")
                        user_model.lapse_entry(home, entry_id, by="steward", **payload)
                        recovered = {"state": "applied", "id": entry_id}
                    else:
                        raise user_model.UserModelUsageError(f"model-updates.yaml: unknown action {action!r}")
                elif operation["kind"] == "note":
                    recovered = {
                        "state": "applied",
                        "id": _add_overseer_note(home, payload, str(operation["id"])),
                    }
                else:
                    payload.update(kind="parked", outcome="parked", parked_for="overseer", run_id=run_id)
                    run_dir = _project_manifest(home, manifest)
                    stage_path = run_dir / f"maintenance-{operation['id']}.yaml"
                    _dump_yaml(stage_path, payload)
                    recovered = {
                        "state": "applied",
                        "id": cases.record(home, stage_path, actor="steward", reserved_id=operation["reserved_case_id"]),
                    }
        except intents.LedgerStoppedError as exc:
            _journal(home, {"ts": chrono.now_iso(), "run_id": run_id,
                "status": "stopped", "error": str(exc)})
            return refused, True
        except (statements.StatementError, user_model.UserModelError, cases.CaseError, TypeError, ValueError) as exc:
            refused += 1
            # A secret-scan span is withheld: the error is committed into
            # the run record (2026-09-26).
            error = refusal_text(exc)
            recovered = {"state": "refused", "error": error}
            status = {
                "statement": "statement-refused", "model": "model-update-refused",
                "note": "note-refused",
            }.get(operation["kind"], "parked-case-refused")
            _journal(home, {"ts": chrono.now_iso(), "run_id": run_id, "status": status, "error": error})
        operation_id = operation["id"]
        assert recovered is not None
        _update_manifest(
            home, run_id, reason=f"maintenance result {operation_id}",
            update=lambda current, op_id=operation_id, result=recovered: next(
                op for op in current["packets"][packet_index - 1]["maintenance"]
                if op["id"] == op_id
            ).update(state=result["state"], result=result),
        )


def _excused_after_reopen(shown: batch.DryRunItem, reopened: set[str]) -> bool:
    """The one refusal a sanctioned ``[reopen X, <verb> X]`` pair excuses
    on its later line: kind ``status``. The preview cannot see the reopen
    land, so it checks that line against the lesson's status before the
    reopen -- a refusal the reopen itself removes. Any other kind (a
    ``bad-line``, a destination that cannot take it) is the line's own and
    is a refusal like any other (2026-10-07; gate-l10 probe P3: before,
    every kind was excused, so a bad line after a reopen never reached the
    repair turn, and at apply the reopen landed alone)."""
    return shown.id in reopened and shown.kind == "status"


def _preview_is_clean_for_sequence(preview: batch.DryRunResult, items: batch.Sheet) -> bool:
    """Account for a sanctioned [reopen, verb] sheet's sequential state change
    (:func:`_excused_after_reopen`)."""
    if preview.ok:
        return True
    reopened: set[str] = set()
    for shown, item in zip(preview.items, items, strict=True):
        if item.verb == "reopen" and shown.state != "would-refuse":
            reopened.add(item.id)
            continue
        if shown.state == "would-refuse" and not _excused_after_reopen(shown, reopened):
            return False
    return True


def _reconcile_runs(home: Path) -> list[dict]:
    """Discover and project unfinished work solely from committed manifests."""
    manifests = committed_manifests(home)
    for manifest in manifests:
        _project_manifest(home, manifest)
    manifest_run_ids = {row["run_id"] for row in manifests}
    for row in cases.list_cases(home, only_ok=True):
        if row.get("actor") != "steward":
            continue
        run_id = row.get("run_id")
        if run_id and run_id not in manifest_run_ids:
            _journal(home, {
                "ts": chrono.now_iso(), "status": "evidence-gap", "case": row.get("case"),
                "run_id": run_id, "error": "legacy steward case has no committed run manifest",
            })
    return [row for row in manifests if row.get("status") != "complete"]


# ------------------------------------------- close-out (S-68 ruling 2)
#
# Deliberately module-level functions, not closures inside `run`: the lock
# invariant's walker treats a nested closure as its own node, and these
# reach the ledger only through the lock-owning `cases.record` /
# `cases.observe` verbs and `_update_manifest`.


def _packet_line_span(text: str, packet_index: int) -> tuple[int, int]:
    """The 1-based line span of one packet object inside the committed
    manifest, for the `#L<a>-<b>` half of the parked case's evidence
    reference. This module writes that file itself
    (`json.dumps(..., indent=2, sort_keys=True)`), so a packet object
    always opens on a line of exactly four spaces and a brace."""
    lines = text.splitlines()
    inside = False
    seen = 0
    start: int | None = None
    for number, line in enumerate(lines, start=1):
        if not inside:
            if line.strip() == '"packets": [':
                inside = True
            continue
        if line.startswith("  ]"):
            break
        if line.startswith("    {"):
            seen += 1
            start = number
        elif line.startswith("    }") and start is not None:
            if seen == packet_index:
                return start, number
            start = None
    return 1, max(1, len(lines))


def _record_scope(home: Path, record_id: str) -> str:
    """The abandoned record's own scope, for the parked case's section 1."""
    try:
        path = ledger_ops.find_record_path(home, record_id)
        scope = Record.from_text(path.read_text(encoding="utf-8")).scope
    except (ledger_ops.LedgerOpsError, RecordError, OSError):
        return "unknown"
    return str(scope or "unknown")


#: The parked reasons a runner's successor case carries: the cap close-out
#: (`attempts-exhausted`) and the S-71 park-now (`ledger-refused`).
_SUCCESSOR_PARKED_REASONS = frozenset({"attempts-exhausted", "ledger-refused"})


def _successor_case_for(home: Path, run_id: str, record_id: str) -> str | None:
    """02-schema §3a: "a successor that already exists is reused, never
    duplicated". Looked up from committed cases rather than matched on
    content, because the evidence reference names HEAD and HEAD moves.
    Either runner reason counts, so a re-drive after a partial write
    reuses the case instead of writing a second one."""
    for row in cases.list_cases(home, only_ok=True, record_id=record_id):
        if row.get("parked_reason") not in _SUCCESSOR_PARKED_REASONS:
            continue
        if row.get("actor") != "steward" or list(row.get("records") or []) != [record_id]:
            continue
        case_id = str(row.get("case") or "")
        try:
            view = cases.show(home, case_id, evidence_only=False)
        except cases.CaseError:
            continue
        if view.frontmatter.get("run_id") == run_id:
            return case_id
    return None


def _observe_abandonment(
    home: Path, case_id: str, record_id: str, successor: str, *, text: str | None = None
) -> None:
    """When the abandoned item already belongs to a case, §3a.2 section 6
    gets an `abandoned` later observation naming the successor. The
    reserved id and the fixed text make a retry idempotent."""
    reserved = "obs-" + hashlib.sha256(
        f"{case_id}:{record_id}:{successor}".encode("utf-8")
    ).hexdigest()[:8]
    cases.observe(
        home,
        case_id,
        "abandoned",
        text=text or (
            f"{record_id} reached the steward's attempt cap without being "
            f"decided; parked for the overseer as {successor}"
        ),
        by="steward",
        reserved_id=reserved,
    )


class CloseOutIncomplete(Exception):
    """A close-out that could not give every waiting record its successor.

    Raised AFTER whatever did land has been committed, so the next run
    retries only the remainder (S-68 / 02-schema §3a: retried, idempotent,
    and counting nothing of its own).
    """


def _short_cause(exc: BaseException) -> str:
    """One bounded line naming a failure, stable enough across runs to be
    the key the once-per-distinct-cause notification dedupes on."""
    text = " ".join(str(exc).split()) or type(exc).__name__
    return text if len(text) <= 240 else text[:239] + "…"


def _close_out_hold_path(home: Path) -> Path:
    return steward_dir(home) / "close-out-hold.json"


def _read_close_out_hold(home: Path) -> str | None:
    """The cause the user was last told about. Cache-side on purpose: it
    governs only whether to repeat a notification, never what the ledger
    says, and losing it costs one duplicate notification, not a lesson."""
    try:
        data = json.loads(_close_out_hold_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    cause = data.get("cause") if isinstance(data, dict) else None
    return cause if isinstance(cause, str) else None


def _write_close_out_hold(home: Path, cause: str | None) -> None:
    path = _close_out_hold_path(home)
    if cause is None:
        path.unlink(missing_ok=True)
        return
    _write_json(path, {
        "NOT_REPO_TRUTH": {
            "value": True,
            "disposition": (
                "XDG cache: the last close-out cause the user was notified "
                "about; never recovery authority"
            ),
        },
        "cause": cause,
        "at": chrono.now_iso(),
    })


def _records_waiting_for_close_out(
    home: Path, run_id: str, attempt_cap: int
) -> list[str]:
    """Every record a failing close-out is holding, for the notification."""
    try:
        manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
    except Exception:  # noqa: BLE001 -- a count for a message, never a decision
        return []
    waiting: list[str] = []
    for packet in manifest.get("packets") or []:
        if packet.get("phase") in _TERMINAL_PACKET_PHASES:
            continue
        if not _exhausted(manifest, packet, attempt_cap):
            continue
        waiting.extend(_non_terminal_records(packet))
    return list(dict.fromkeys(waiting))


#: S-115: a failed or held steward run is tried again this long
#: after its last attempt -- the miner's and the overseer's attempt cooldown
#: (`serve._steward_is_due` reads the same constant).
RETRY_SECS = 2 * 60 * 60


def hold_notice_text(run_id: str, cause: str, *, now: float | None = None) -> str:
    """The words of the environment-hold notification (S-115): the
    cause, when the next try comes (the scheduler retries a held run
    :data:`RETRY_SECS` after its last attempt, so "after" this minute is
    true), and the person's one step (`failure_class.hold_fix`) when the
    cause has one."""
    moment = time.time() if now is None else now
    retry = datetime.fromtimestamp(moment + RETRY_SECS, tz=timezone.utc).astimezone()
    text = (
        f"self-learn steward: run {run_id} is held: {cause}. Nothing was counted. "
        f"It tries again after {retry.strftime('%Y-%m-%d %H:%M %Z').strip()} "
        f"(every {RETRY_SECS // 3600} h while the cause lasts)."
    )
    fix = failure_class.hold_fix(cause)
    if fix is not None:
        text += f" {_hold_fix_lead(cause)}: {fix}."
    return text


_LOGIN_EXPIRED_RE = re.compile(r"expired", re.I)
_NOT_LOGGED_IN_RE = re.compile(r"not (?:logged|signed) in\b", re.I)


def _hold_fix_lead(cause: str) -> str:
    """The words before the fix in :func:`hold_notice_text`: true to the
    cause (gate r1 NIT 4 of S-120). "The login has expired" only
    for a login the cause says expired, "Claude Code is not logged in" for
    one that never was, "The login no longer works" for any other login
    failure, and "To fix it" for a cause that is not a login."""
    if not failure_class.is_login_failure(cause):
        return "To fix it"
    if _LOGIN_EXPIRED_RE.search(cause):
        return "The login has expired"
    if _NOT_LOGGED_IN_RE.search(cause):
        return "Claude Code is not logged in"
    return "The login no longer works"


def _notify_environment_hold(home: Path, run_id: str, cause: str) -> None:
    """Once per DISTINCT cause (2026-09-27, fail-state audit finding 4):
    the steward is held, not failing, until the environment is fixed.
    S-115: the words say when it tries again and, for a login, what
    to type (:func:`hold_notice_text`)."""
    summary = hold_notice_text(run_id, cause)
    try:
        # Answer 1 (attention round): only a login hold pops up; any other
        # cause is the tray's inbox item and spawns nothing.
        overseer_notify.send(
            home, "routine", summary, [run_id], kind=overseer_notify.hold_kind(cause)
        )
    except Exception as exc:  # noqa: BLE001 -- a notification never fails a run
        _journal(home, {"ts": chrono.now_iso(), "run_id": run_id,
            "status": "notify-failed", "error": _short_cause(exc)})


def _notify_close_out_failure(
    home: Path, run_id: str, waiting: list[str], cause: str
) -> None:
    """Once per DISTINCT cause. A close-out is retried with no count of its
    own, so a deterministic failure would otherwise repeat forever with a
    git-ignored cache line as its only trace -- the silent loop S-68
    exists to end, one step further on."""
    summary = (
        f"self-learn steward: run {run_id} cannot close itself out — "
        f"{len(waiting)} lesson(s) are waiting for a parked case and the "
        f"write keeps failing: {cause}"
    )
    try:
        overseer_notify.send(home, "routine", summary, list(waiting))
    except Exception as exc:  # noqa: BLE001 -- a notification never fails a run
        _journal(home, {"ts": chrono.now_iso(), "run_id": run_id,
            "status": "notify-failed", "error": _short_cause(exc)})


def _tampered_hold_path(home: Path) -> Path:
    return steward_dir(home) / "tampered-holds.json"


def _tell_tampered_holds(home: Path) -> list[str]:
    """S-81 (gate S1c R4): a parked case whose file fails its freeze-hash
    check holds its lessons (`cases.held_lessons`, fail closed), but the
    overseer cannot decide it -- the case writer refuses to supersede a
    tampered case -- so only a person can let them go. Never silent: every
    run journals it (`held-tampered`), and the user is told once per
    distinct set of such cases (the marker is cache-side, like the
    close-out hold: losing it costs one repeated notification). Returns
    the tampered case ids."""
    rows = cases.tampered_parked(home)
    ids = sorted(str(row.get("case")) for row in rows)
    path = _tampered_hold_path(home)
    if not ids:
        path.unlink(missing_ok=True)
        return []
    lessons = sorted({str(rid) for row in rows for rid in row.get("records") or []})
    _journal(home, {"ts": chrono.now_iso(), "status": "held-tampered",
        "cases": ids, "records": lessons})
    marker = ",".join(ids)
    try:
        told = json.loads(path.read_text(encoding="utf-8")).get("cases")
    except (OSError, ValueError, AttributeError):
        told = None
    if told == marker:
        return ids
    summary = (
        f"self-learn steward: {len(ids)} parked case(s) fail their freeze-hash check "
        f"({', '.join(ids)}), so the overseer cannot decide them and their lesson(s) "
        "stay held until a person restores each case file from git history "
        "(git log -p on the file shows the edit to undo)"
    )
    try:
        overseer_notify.send(home, "routine", summary, lessons or ids)
    except Exception as exc:  # noqa: BLE001 -- a notification never fails a run
        _journal(home, {"ts": chrono.now_iso(), "status": "notify-failed",
            "error": _short_cause(exc)})
        return ids
    _write_json(path, {
        "NOT_REPO_TRUTH": {
            "value": True,
            "disposition": (
                "XDG cache: the tampered parked cases the user was last told "
                "about; never recovery authority"
            ),
        },
        "cases": marker,
        "at": chrono.now_iso(),
    })
    return ids


def _dropped_units(manifest: dict, packet: dict) -> list[str]:
    """The packet's non-record units a close-out would abandon: a case recipe
    still in a non-terminal phase, and a maintenance operation never settled.

    `_packet_units_terminal` already counts these as reasons a packet is not
    complete; this names them, so a close-out that drops one can say so
    instead of stamping `abandoned` with nothing to show.

    A case left `unfinished` because the ledger kept refusing one of its
    records is not dropped: that record is what the close-out parks, and
    its successor case names this one (`_observe_abandonment`). Only a
    non-terminal case none of whose records the close-out will park -- its
    records all decided, the recipe itself never finished -- is a unit with
    nothing to show for it.
    """
    recipes = manifest.get("cases") or {}
    waiting = set(_non_terminal_records(packet))
    dispositions = packet.get("dispositions") or {}
    owned: dict[str, list[str]] = {}
    for record_id, row in dispositions.items():
        if isinstance(row, dict) and isinstance(row.get("case"), str):
            owned.setdefault(row["case"], []).append(record_id)
    dropped = [
        f"case {case_id} ({(recipes.get(case_id) or {}).get('phase') or 'unknown'})"
        for case_id in packet.get("case_ids") or []
        if (recipes.get(case_id) or {}).get("phase") not in _TERMINAL_CASE_PHASES
        and not any(record_id in waiting for record_id in owned.get(case_id, []))
    ]
    dropped.extend(
        f"maintenance {operation.get('id')} ({operation.get('state') or 'pending'})"
        for operation in packet.get("maintenance") or []
        if operation.get("state") not in {"applied", "refused"}
    )
    return dropped


def _apply_close_out(
    manifest: dict,
    packet_index: int,
    *,
    dispositions: dict,
    kind: str,
    detail: str,
    complete: bool,
    dropped: list[str] | None = None,
) -> None:
    packet = manifest["packets"][packet_index - 1]
    packet["failure"] = kind
    packet["failure_detail"] = detail
    packet.setdefault("dispositions", {}).update(dispositions)
    if dropped:
        packet["abandoned_units"] = list(dropped)
    if complete:
        packet["phase"] = "abandoned"


def _refusal_lines(items: list, record_id: str, out: list[str] | None = None) -> list[str]:
    """The ledger's own words for why this record's items did not apply,
    one `"<verb> <id>: <detail[:240]>"` line per distinct refusal."""
    out = [] if out is None else out
    for item in items:
        if not isinstance(item, dict) or item.get("id") != record_id:
            continue
        if item.get("state") in _SUCCESS_RECEIPT_STATES:
            continue
        text = str(item.get("detail") or item.get("state") or "").strip()
        if not text:
            continue
        line = f"{item.get('verb')} {record_id}: {text[:240]}"
        if line not in out:
            out.append(line)
    return out


def _ledger_refusals(manifest: dict, packet: dict, record_id: str) -> list[str]:
    """The ledger's own words for why this record's sheet items did not
    apply, read from the case results the packet's attempts committed
    (`_apply_packet` stores every `BatchResult` on its case recipe)."""
    out: list[str] = []
    recipes = manifest.get("cases") or {}
    for case_id in packet.get("case_ids") or []:
        result = (recipes.get(case_id) or {}).get("result") or {}
        stub = (recipes.get(case_id) or {}).get("unrecorded_refusal") or {}
        _refusal_lines(result.get("items") or stub.get("lines") or [], record_id, out)
    return out


def _close_out_detail(manifest: dict, packet: dict, record_id: str, detail: str) -> str:
    """S-68 ruling 2: the parked case carries the REAL failure reason. When
    a packet reached the cap as `no-progress` because the ledger refused
    the same sheet item every night, the real reason is the ledger's
    refusal text, not the generic guard sentence."""
    refusals = _ledger_refusals(manifest, packet, record_id)
    if refusals:
        detail = f"{detail}; the ledger refused: " + "; ".join(refusals)
    return detail


def _with_crash_causes(home: Path, manifest: dict, detail: str) -> str:
    """S-144: when the steward job itself ended in an exception during this
    run, the parked case says so in the crash's own words (live 2026-11-07:
    five lessons parked as `no-progress` after three crashes, and the weekly
    overseer could only ask a later agent to "check why that run stalled")."""
    crashes = _crashes_since(home, manifest.get("started_at"))
    if not crashes:
        return detail
    return (
        f"{detail}; the steward job itself ended in an error during this run "
        "(a defect in self-learn, not a judgment on the lesson): " + "; ".join(crashes[-3:])
    )


def _close_out_packet(home: Path, run_id: str, packet_index: int) -> list[str]:
    """Close one exhausted packet: a parked case per undecided record, the
    `abandoned` disposition naming it, and the packet phase.

    Ruling 2, and 02-schema §3a's shape for it. The packet becomes
    `abandoned` — and so the run can complete and a NEW run can start —
    only once every abandoned item's `successor_case` actually exists, so
    a close-out whose ledger write fails is simply retried by the next
    run, with no count of its own.
    """
    manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
    packet = manifest["packets"][packet_index - 1]
    attempts = _attempt_count(packet)
    kind = str(packet.get("failure") or packet.get("bound") or "no-progress")
    detail = str(packet.get("failure_detail") or kind)
    if _retry_only(manifest, packet):
        kind = "ledger-retry-expired"
        detail = "the ledger still refused the frozen decision after seven days"
    versions = {row["record"]: row["version"] for row in packet.get("inputs") or []}
    relative = f"cases/runs/{run_id}.json"
    committed = gitops._git(home, "show", f"HEAD:{relative}")  # noqa: SLF001
    first, last = _packet_line_span(committed.stdout, packet_index)
    reference = f"ledger@{gitops.head_sha(home)}:{relative}#L{first}-{last}"
    run_dir = _project_manifest(home, manifest)
    dispositions: dict[str, dict] = {}
    closed: list[str] = []
    errors: list[str] = []
    waiting = _non_terminal_records(packet)
    dropped = _dropped_units(manifest, packet)
    # S-81 (gate S1c R1): a lesson another parked case holds now is not
    # parked a second time at the cap -- it gets a `held` row, as an open
    # input does at an attempt (`_drop_held_inputs`). Skipped here, not
    # left to the case writer's refusal: a refused write is an error, and
    # an errored close-out is retried every run with no count of its own.
    held = cases.held_lessons(home)
    for record_id in list(waiting):
        holding = _held_elsewhere(home, run_id, record_id, held)
        if holding:
            dispositions[record_id] = _held_row(record_id, versions.get(record_id), holding)
            waiting.remove(record_id)
    for record_id in waiting:
        raw_detail = _with_crash_causes(
            home, manifest, _close_out_detail(manifest, packet, record_id, detail)
        )
        # Validate the complete quote, including words from earlier ledger refusals
        # and crash reports. A refused successor would leave this run open.
        flat = " ".join(withhold_spans(raw_detail).split())
        record_detail = _failure_detail(withhold_spans(flat)) or "no-progress"
        question, because = _cap_close_out_texts(record_id, attempts, kind, record_detail)
        try:
            successor = _close_out_record(
                home, run_dir, run_id, packet, packet_index, record_id,
                parked_reason="attempts-exhausted", question=question,
                because=because, detail=record_detail, reference=reference,
                observation=("the ledger refused the decision for seven days; parked for the "
                             "overseer as {successor}" if kind == "ledger-retry-expired" else None),
            )
        except Exception as exc:  # noqa: BLE001 -- one record never blocks the rest
            # Per-record, so a single unwritable parked case cannot hold
            # every OTHER lesson of the same packet hostage for ever.
            errors.append(f"{record_id}: {_short_cause(exc)}")
            continue
        dispositions[record_id] = {
            "state": "abandoned",
            "input_version": versions.get(record_id),
            "attempts": attempts,
            "reason": record_detail,
            "successor_case": successor,
        }
        closed.append(record_id)
    _journal(home, {
        "ts": chrono.now_iso(), "run_id": run_id, "status": "abandoned",
        "packet": packet_index, "attempts": attempts, "failure": kind,
        "records": closed, "units": dropped, "errors": errors,
        "held": sorted(set(dispositions) - set(closed)),
    })
    complete = not errors
    if dispositions or complete:
        # Whatever landed is committed even when part of the packet did
        # not, so the next run retries only the remainder. The packet
        # becomes `abandoned` only when every waiting record has its
        # `successor_case` (02-schema §3a).
        _update_manifest(
            home, run_id, reason=f"packet {packet_index} abandoned",
            update=lambda current: _apply_close_out(
                current, packet_index, dispositions=dispositions, kind=kind,
                detail=detail, complete=complete, dropped=dropped,
            ),
        )
    if errors:
        raise CloseOutIncomplete(
            f"packet {packet_index}: {len(errors)} of {len(waiting)} record(s) "
            f"could not be parked — " + "; ".join(errors)
        )
    return closed


def _cap_close_out_texts(
    record_id: str, attempts: int, kind: str, detail: str
) -> tuple[str, str]:
    """The question and `because` of an `attempts-exhausted` successor."""
    if kind == "ledger-retry-expired":
        return (
            f"the steward decided {record_id} but the ledger refused the decision's items "
            "through its seven-day retry window; decide the lesson using the recorded refusal",
            "the ledger could not apply the steward's frozen decision for seven days",
        )
    if "; the ledger refused: " in detail:
        # The steward DID decide; the ledger would not take the items.
        return (
            f"the steward decided {record_id} but the ledger refused the "
            f"decision's items on each of {attempts} attempts; decide this "
            "lesson yourself, using the recorded refusal as evidence (the "
            "steward's own case and sheet are on record beside it)",
            "what stopped the steward was the ledger, not the merits: "
            f"every attempt ended with {kind}, the item refused",
        )
    return (
        f"the steward's decision for {record_id} reached the attempt "
        f"cap after {attempts} attempts without ever being decided; "
        "decide this lesson itself, using the recorded failure reason "
        "as evidence",
        "what stopped the steward was the machinery, not the "
        f"merits: every attempt ended with {kind}",
    )


def _park_now_texts(record_id: str, kind: str, *, recorded: bool = True) -> tuple[str, str]:
    """S-71 §4.5: the question and `because` of a `ledger-refused` successor.

    *recorded* says whether the steward's case reached the ledger. When it
    did not -- the case writer refused it, a line named a lesson the
    overseer holds, or its text matched the secret scan -- no case or sheet
    of it is on record, and the text says so (2026-10-08, gate S1b nit c:
    it said they were "on record beside it" either way)."""
    if recorded:
        return (
            f"the steward decided {record_id} but the ledger refused the decision's "
            "line for a reason neither a retry nor a fresh decision can fix "
            f"({kind}); decide this lesson yourself, using the ledger's words as "
            "evidence (the steward's own case and sheet are on record beside it)",
            f"the ledger, not the merits, stopped this decision: {kind}",
        )
    return (
        f"the steward decided {record_id} but its case was refused before it was "
        "recorded, for a reason neither a retry nor a fresh decision can fix "
        f"({kind}); decide this lesson yourself, using the refusal as evidence "
        "(the steward's case and sheet are not on record)",
        f"the refusal, not the merits, stopped this decision: {kind}",
    )


def _close_out_record(
    home: Path,
    run_dir: Path,
    run_id: str,
    packet: dict,
    packet_index: int,
    record_id: str,
    *,
    parked_reason: str,
    question: str,
    because: str,
    detail: str,
    reference: str,
    observation: str | None = None,
) -> str:
    """Reuse or write one record's parked successor case, and name it on
    the case the record already belonged to. Returns the successor id.

    The ONE writer for both runner reasons: the cap close-out
    (`attempts-exhausted`) and the S-71 park-now (`ledger-refused`).
    `observation`, when given, is the later-observation text for the
    owning case, with `{successor}` standing for the successor's id."""
    successor = _successor_case_for(home, run_id, record_id)
    if successor is None:
        stage_path = run_dir / f"close-out-{packet_index:04d}-{record_id}.yaml"
        _dump_yaml(stage_path, {
            "kind": "parked",
            "trigger": "nightly",
            "outcome": "parked",
            "parked_for": "overseer",
            "parked_reason": parked_reason,
            "run_id": run_id,
            "records": [record_id],
            "scope": _record_scope(home, record_id),
            "question": question,
            "evidence": [{"ref": reference, "quote": detail}],
            "decision": {
                "because": because,
                "confidence": "provisional",
                "what_would_change": [
                    "the overseer decides this lesson itself on the record's "
                    "own evidence",
                ],
            },
            "dependencies": {
                "statements": [], "user_model": [], "conditions": [], "capabilities": [],
            },
        })
        successor = cases.record(home, stage_path, actor="steward")
    previous = (packet.get("dispositions") or {}).get(record_id) or {}
    owning_case = previous.get("case")
    if isinstance(owning_case, str) and owning_case != successor:
        _observe_abandonment(
            home, owning_case, record_id, successor,
            text=observation.replace("{successor}", successor) if observation else None,
        )
    return successor


def _close_out_exhausted(home: Path, run_id: str, attempt_cap: int) -> list[str]:
    """Close unfinished packets that exhausted their attempts or ledger retry window."""
    manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
    closed: list[str] = []
    for packet in manifest.get("packets") or []:
        if packet.get("phase") in _TERMINAL_PACKET_PHASES:
            continue
        if not _exhausted(manifest, packet, attempt_cap):
            continue
        closed.extend(_close_out_packet(home, run_id, int(packet["index"])))
    return closed


def _notify_abandoned(
    home: Path, run_id: str, manifest: dict, abandoned: list[str],
    units: list[str] | None = None,
) -> None:
    """Ruling 2's "the user is notified", ONCE per closed-out run (not once
    per record), through the shipped notification helper unchanged — this
    module never calls `notify-send` itself."""
    kinds = sorted({
        str(packet.get("failure") or packet.get("bound") or "no-progress")
        for packet in manifest.get("packets") or []
        if packet.get("phase") == "abandoned"
    })
    dropped = list(units or [])
    if not abandoned:
        # Every lesson WAS decided; what the cap dropped is bookkeeping. The
        # shared sentence ("0 lesson(s) parked ... decided none of them") is
        # simply false here, and this is the one line the user reads.
        limit = ("ended its ledger retry window" if "ledger-retry-expired" in kinds
                 else "reached the attempt cap")
        summary = (
            f"self-learn steward: run {run_id} {limit} with "
            f"every lesson already decided, but dropped {len(dropped)} piece(s) "
            f"of bookkeeping without a successor: {', '.join(dropped)} "
            f"({', '.join(kinds) or 'unknown failure'})"
        )
    else:
        refused = sum(
            1 for packet in manifest.get("packets") or []
            for rid, row in (packet.get("dispositions") or {}).items()
            if rid in abandoned and ("; the ledger refused: " in str(row.get("reason"))
                                     or packet.get("failure") == "ledger-retry-expired")
        )
        if refused:
            outcome = f"the ledger refused the lines for {refused} of them"
        else:
            outcome = "the attempt cap was reached without a decision"
        tail = f"; also dropped without a successor: {', '.join(dropped)}" if dropped else ""
        summary = (
            f"self-learn steward: {len(abandoned)} lesson(s) parked for the overseer "
            f"— run {run_id}: {outcome} "
            f"({', '.join(kinds) or 'unknown failure'}){tail}"
        )
    try:
        overseer_notify.send(home, "routine", summary, list(abandoned) or [run_id])
    except Exception as exc:  # noqa: BLE001 -- a notification never fails a run
        _journal(home, {"ts": chrono.now_iso(), "run_id": run_id,
            "status": "notify-failed", "error": str(exc)})


# ------------------------------------------- ledger refusals (S-71 §4)
#
# Module-level, like the close-out above: the lock invariant's walker
# treats a nested closure as its own node, and these reach the ledger only
# through `_close_out_record` (the lock-owning `cases.record` /
# `cases.observe`) and `_update_manifest`.

#: `_KIND_ACTIONS`' keys, most severe first -- the same order as
#: `batch._KIND_PRECEDENCE`, with `status` resolved (§4.2 step 1), so the
#: actions come out as §4.2 step 2 orders them: refused, retry, park,
#: return, close. First match wins. `refused` first because S-68 forbids
#: retrying or parking a secret-scan block (a retry would end at the cap
#: as a park); `retry` next because every other judgment is re-made on
#: the retry's fresh evidence. Within one action it picks the kind a
#: disposition row names.
_EFFECTIVE_PRECEDENCE = (
    "secret-record", "git", "target-busy", "needs-person", "unclassified",
    "bad-line", "destination-unavailable", "overtaken",
)


@dataclass(frozen=True)
class _Refusal:
    #: the kind the ledger gave the refusal (S-71 §3)
    kind: str
    #: the key into `_KIND_ACTIONS`: `kind`, with `status` resolved
    effective: str
    #: for `overtaken`, what the lesson is now
    moved: str | None = None


def _parked_already(row: object) -> bool:
    """A disposition that already names its parked successor case."""
    return (
        isinstance(row, dict)
        and row.get("state") == "abandoned"
        and bool(row.get("successor_case"))
    )


def _is_park_now_row(row: object) -> bool:
    """A disposition the S-71 park-now wrote, as opposed to the cap
    close-out: both are `abandoned` with a `successor_case`, and only the
    park-now row names the refusal's kind."""
    return isinstance(row, dict) and row.get("state") == "abandoned" and "kind" in row


def _item_kind(item: dict) -> str:
    """The S-71 kind of one failed item of a case result."""
    kind = item.get("kind")
    if isinstance(kind, str) and kind in batch.REFUSAL_KINDS:
        return kind
    state = str(item.get("state") or "")
    if state in _RETRY_ITEM_STATES:
        return "git"
    rc = item.get("rc")
    return batch.refusal_kind(None, rc=rc if isinstance(rc, int) else 1, state=state)


def _moved_on(home: Path, record_id: str, selected_status: object) -> str | None:
    """S-71 §4.2 step 1: what the lesson is now, when that is not the
    status the run selected it with; `None` when it is the same, or when
    the selection-time status is unknown (a row written before S-71)."""
    if not isinstance(selected_status, str):
        return None
    try:
        path = ledger_ops.find_record_path(home, record_id)
    except ledger_ops.RecordNotFound:
        return "record no longer exists"
    except ledger_ops.LedgerOpsError:
        return None
    try:
        current = ledger_ops.read_record_or_refuse(path).status
    except ledger_ops.UnreadableRecord:
        return None
    return None if current == selected_status else f"record is now {current}"


def _applied_earlier(manifest: dict, packet: dict, case_id: str) -> set[str]:
    """Every record an earlier case of this packet applied an item to.

    Read from every committed case result, whichever attempt wrote it: a
    status our own earlier line changed is the steward's doing, never a
    lesson that moved on without it."""
    applied: set[str] = set()
    recipes = manifest.get("cases") or {}
    for earlier in packet.get("case_ids") or []:
        if earlier == case_id:
            break
        result = (recipes.get(earlier) or {}).get("result") or {}
        for item in result.get("items") or []:
            if (
                isinstance(item, dict)
                and item.get("state") in _SUCCESS_RECEIPT_STATES
                and isinstance(item.get("id"), str)
            ):
                applied.add(item["id"])
    return applied


def _record_refusals(
    home: Path,
    record_id: str,
    failed: list[dict],
    items: list[dict],
    *,
    selected_status: object,
    applied_before: set[str],
) -> list[_Refusal]:
    """One `_Refusal` per failed item of this record, `status` resolved:
    `overtaken` when the lesson's status moved since selection (or it no
    longer exists) and no earlier item of the packet applied to it;
    otherwise `bad-line`, the steward's own line."""
    out: list[_Refusal] = []
    for item in failed:
        kind = _item_kind(item)
        if kind != "status":
            out.append(_Refusal(kind, kind))
            continue
        n = item.get("n")
        ours = record_id in applied_before or any(
            other.get("id") == record_id
            and other.get("state") in _SUCCESS_RECEIPT_STATES
            and isinstance(other.get("n"), int)
            and isinstance(n, int)
            and other["n"] < n
            for other in items
        )
        moved = None if ours else _moved_on(home, record_id, selected_status)
        out.append(_Refusal("status", "overtaken" if moved else "bad-line", moved))
    return out


def _deciding(refusals: list[_Refusal]) -> _Refusal:
    """The refusal whose kind decides a record's action (§4.2 step 2)."""
    return min(refusals, key=lambda refusal: _EFFECTIVE_PRECEDENCE.index(refusal.effective))


def _selected_again(home: Path, record_id: str) -> bool:
    """True when the next run will select *record_id* as an ordinary lesson
    input: it is queued (pending, not deferred) at a version no committed
    run has decided. Asked of :func:`_eligible_lessons`, the function that
    selects, so the answer cannot drift from the selection. It reads every
    queued lesson's committed version, which is why only a refused
    `observation:` input asks it (2026-10-07, gate S1 D1)."""
    return any(entry.record.id == record_id for entry, _row in _eligible_lessons(home))


def _returned_before(home: Path, record_id: str, version: str, case_id: str) -> bool:
    """S-71 §4.2: one return per input version. A committed `returned`
    disposition for the same record and version, written by a DIFFERENT
    case, means a fresh decision was refused a second time; the same case
    re-driven is the same decision, not a second one."""
    for manifest in committed_manifests(home):
        for packet in manifest.get("packets") or []:
            row = (packet.get("dispositions") or {}).get(record_id)
            if (
                isinstance(row, dict)
                and row.get("state") == "returned"
                and row.get("input_version") == version
                and row.get("case") != case_id
            ):
                return True
    return False


def _held_elsewhere(
    home: Path, run_id: str, record_id: str, held: dict[str, list[dict]]
) -> list[dict]:
    """S-81: the parked cases that hold *record_id*, leaving out the
    successor this run wrote for it -- a lesson this run parked is this
    run's own business, and a re-drive reuses that case
    (`_close_out_record`). Empty when nothing else holds it."""
    rows = held.get(record_id) or []
    if not rows:
        return []
    own = _successor_case_for(home, run_id, record_id)
    return [row for row in rows if row.get("case") != own]


def _held_row(record_id: str, version: object, rows: list[dict]) -> dict:
    """S-81 (gate S1c D4): the `held` disposition of a lesson the overseer
    came to hold during the run, naming the parked case(s) in the ledger's
    own words."""
    return {
        "state": "held",
        "input_version": version,
        "held_by": [str(row.get("case")) for row in rows],
        "reason": ledger_ops.held_text(record_id, rows),
    }


def _applied_in(items: list[dict], record_id: str) -> bool:
    """True when this result applied an item to *record_id* and failed
    none: the lesson changed before any hold could stop it."""
    mine = [item for item in items if isinstance(item, dict) and item.get("id") == record_id]
    return bool(mine) and all(item.get("state") in _SUCCESS_RECEIPT_STATES for item in mine)


def _drop_held_inputs(
    home: Path, manifest: dict, packet_index: int, *, dry_run: bool
) -> list[str]:
    """S-81 (gate S1c D4): a lesson the overseer came to hold during this
    run -- a parked case, by anyone, names it now -- is dropped from what
    the run still has to decide, with a `held` row. Without this it stayed
    an input: the next attempt's brief listed it both as an input and
    under the held list, a model that obeyed the hold covered it with no
    case, and the packet was driven to the attempt cap, whose close-out
    parked it a second time. Returns the lessons dropped."""
    packet = manifest["packets"][packet_index - 1]
    still_open = _open_inputs(packet)
    if not still_open:
        return []
    held = cases.held_lessons(home)
    run_id = str(manifest.get("run_id"))
    rows: dict[str, dict] = {}
    for row in still_open:
        record_id = str(row["record"])
        holding = _held_elsewhere(home, run_id, record_id, held)
        if holding:
            rows[record_id] = _held_row(record_id, row.get("version"), holding)
    if not rows:
        return []
    if dry_run:
        packet.setdefault("dispositions", {}).update(rows)
    else:
        _update_manifest(
            home, run_id, reason=f"packet {packet_index}: {len(rows)} lesson(s) the overseer holds",
            update=lambda current: current["packets"][packet_index - 1]
            .setdefault("dispositions", {}).update(rows),
        )
    _journal(home, {"ts": chrono.now_iso(), "run_id": run_id, "status": "held",
        "packet": packet_index, "records": sorted(rows)})
    return sorted(rows)


@dataclass
class _CaseDispositions:
    #: one disposition row per record of the case; a record to park now
    #: stays `unfinished` here until its successor case has landed
    rows: dict[str, dict]
    #: record -> the kind it is parked now for
    park_now: dict[str, str]
    #: a failed item for a record outside the case's own records asked for
    #: a retry, so the case must be re-driven
    retry_outside: bool = False


def _case_dispositions(
    home: Path,
    manifest: dict,
    packet: dict,
    case_id: str,
    case_records: list[str],
    items: list[dict],
    *,
    held: bool,
) -> _CaseDispositions:
    """S-71 §4.2-§4.4 for one case whose receipt landed.

    `items` is the case's result: for a DISPATCHED case every item, each
    record then following §4.2 on its own (a record all of whose items
    applied is `applied`); for a case the PREVIEW held back, only the
    lines the ledger would refuse -- nothing was dispatched, the case is
    one decision, and every record takes the case's most severe action."""
    selected = {row["record"]: row for row in packet.get("inputs") or []}
    applied_before = _applied_earlier(manifest, packet, case_id)
    failed: dict[str, list[dict]] = {}
    for item in items:
        if isinstance(item, dict) and item.get("state") in _FAILED_ITEM_STATES:
            failed.setdefault(str(item.get("id")), []).append(item)
    refusals = {
        rid: _record_refusals(
            home, rid, lines, items,
            selected_status=(selected.get(rid) or {}).get("record_status"),
            applied_before=applied_before,
        )
        for rid, lines in failed.items()
    }
    case_lines: list[str] = []
    for rid in failed:
        _refusal_lines(items, rid, case_lines)
    retry_outside = any(
        _KIND_ACTIONS[_deciding(found).effective] == "retry"
        for rid, found in refusals.items()
        if rid not in case_records and found
    )
    everything = [refusal for found in refusals.values() for refusal in found]
    case_best = _deciding(everything) if held and everything else None
    held_now = cases.held_lessons(home)
    run_id = str(manifest.get("run_id"))
    rows: dict[str, dict] = {}
    park_now: dict[str, str] = {}
    for rid in case_records:
        version = (selected.get(rid) or {}).get("version")
        existing = (packet.get("dispositions") or {}).get(rid)
        if _ended_for_run(existing):
            # Parked by an earlier attempt at this same case (the case was
            # re-driven for another of its lessons): keep the row, never
            # park or notify twice. S-81 (gate S1d D1): likewise a `held`
            # row -- its line is no longer sent (`_without_held_lines`),
            # even once the overseer has let the lesson go, so the row
            # stands and the next run decides the lesson afresh.
            assert isinstance(existing, dict)
            rows[rid] = existing
            continue
        if rid in held_now and not _applied_in(items, rid):
            holding = _held_elsewhere(home, run_id, rid, held_now)
            if holding:
                # S-81 (gate S1c D3/D4/R1): a parked case another hand
                # wrote holds it now -- a person, or a park after this run
                # selected it. This run leaves it alone whatever its line's
                # refusal said: not retried (the ledger refuses it), not
                # sent back, and never parked a second time (that case
                # already asks the question). A line that applied before
                # the hold stays applied.
                rows[rid] = {**_held_row(rid, version, holding), "case": case_id}
                continue
            # Held only by the successor this run wrote for it: its park
            # landed and its row did not. Park it again -- the writer
            # reuses that successor, so the row lands with no second case.
            previous = existing if isinstance(existing, dict) else {}
            kind = str(previous.get("kind") or "unclassified")
            rows[rid] = {"input_version": version, "case": case_id, "state": "unfinished",
                         "kind": kind, "reason": str(previous.get("reason") or kind)}
            park_now[rid] = kind
            continue
        row: dict = {"input_version": version, "case": case_id}
        own = refusals.get(rid) or []
        if case_best is not None:
            best = case_best
            if _KIND_ACTIONS[best.effective] == "close":
                # The case is one decision. A lesson of it that moved on
                # is closed; one that did not still needs a decision, so
                # it goes back rather than being called overtaken.
                mine = [refusal for refusal in own if refusal.effective == "overtaken"]
                best = mine[0] if mine else _Refusal("status", "bad-line")
        elif own:
            best = _deciding(own)
        else:
            rows[rid] = {"state": "applied", **row}
            continue
        action = _KIND_ACTIONS[best.effective]
        lines = _refusal_lines(items, rid) or case_lines
        reason = "; ".join(lines) or best.kind
        row.update(kind=best.kind, reason=reason)
        if action == "return" and (
            not isinstance(version, str)
            # A reconsider input (`observation:<id>`) is never selected
            # again under its observation, which this run consumed. It is
            # sent back only when the next run selects the LESSON again --
            # still pending, at a version no committed run has decided, it
            # comes back as an ordinary lesson input at its record's
            # version (:func:`_selected_again`). Otherwise, sent back, it
            # would be decided by no one, and it is parked now instead.
            # (2026-10-07, gate S1 D1.) Since S-81 a parked lesson is never
            # selected while its parked case is open, so parking here is
            # safe on any path; sending it back is kept because a fresh
            # steward decision is cheaper than the overseer's.
            or (version.startswith("observation:") and not _selected_again(home, rid))
            or _returned_before(home, rid, version, case_id)
        ):
            action = "park"
        if action == "close":
            rows[rid] = {**row, "state": "overtaken", "reason": best.moved}
        elif action == "refused":
            rows[rid] = {**row, "state": "refused"}
        elif action == "return":
            rows[rid] = {**row, "state": "returned"}
        elif action == "park":
            rows[rid] = {**row, "state": "unfinished"}
            park_now[rid] = best.kind
        else:  # retry
            rows[rid] = {**row, "state": "unfinished"}
    return _CaseDispositions(rows, park_now, retry_outside)


def _held_refusals(preview: batch.DryRunResult, sheet: batch.Sheet) -> list[dict]:
    """The lines a held-back case's preview says the ledger would refuse,
    shaped like case-result items, with the same sequence rule as
    `_preview_is_clean_for_sequence` (a sanctioned `[reopen, verb]`
    pair's second line is not a refusal when the refusal is the `status`
    one the reopen removes, :func:`_excused_after_reopen`)."""
    reopened: set[str] = set()
    out: list[dict] = []
    for shown, item in zip(preview.items, sheet, strict=True):
        if item.verb == "reopen" and shown.state != "would-refuse":
            reopened.add(item.id)
            continue
        if shown.state == "would-refuse" and not _excused_after_reopen(shown, reopened):
            out.append({
                "n": shown.n, "id": shown.id, "verb": shown.verb, "rc": 1,
                "state": "refused", "detail": shown.detail,
                **({"kind": shown.kind} if shown.kind is not None else {}),
            })
    return out


def _park_now(
    home: Path,
    run_dir: Path,
    run_id: str,
    packet_index: int,
    pending: dict[str, str],
    *,
    recorded: bool = True,
) -> tuple[dict[str, dict], list[str]]:
    """S-71 §4.5: write each record's `ledger-refused` successor case now,
    through the cap close-out's own writer. Returns the `abandoned` rows
    that landed and one error line per record that did not; a record whose
    write failed keeps its `unfinished` row, so its case is re-driven.
    *recorded*: whether the case that decided them is in the ledger
    (:func:`_park_now_texts`)."""
    manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
    packet = manifest["packets"][packet_index - 1]
    relative = f"cases/runs/{run_id}.json"
    committed = gitops._git(home, "show", f"HEAD:{relative}")  # noqa: SLF001
    first, last = _packet_line_span(committed.stdout, packet_index)
    reference = f"ledger@{gitops.head_sha(home)}:{relative}#L{first}-{last}"
    landed: dict[str, dict] = {}
    errors: list[str] = []
    for record_id, kind in pending.items():
        row = dict((packet.get("dispositions") or {}).get(record_id) or {})
        question, because = _park_now_texts(record_id, kind, recorded=recorded)
        try:
            successor = _close_out_record(
                home, run_dir, run_id, packet, packet_index, record_id,
                parked_reason="ledger-refused", question=question, because=because,
                detail=_failure_detail(row.get("reason")) or kind,
                reference=reference,
                observation=(
                    f"the ledger refused this case's line for {record_id} ({kind}); "
                    "parked for the overseer as {successor}"
                ),
            )
        except Exception as exc:  # noqa: BLE001 -- one record never blocks the rest
            errors.append(f"{record_id}: {_short_cause(exc)}")
            continue
        row.update(state="abandoned", successor_case=successor)
        landed[record_id] = row
    return landed, errors


def _notify_parked_now(home: Path, run_id: str, parked: list[tuple[str, str]]) -> None:
    """S-71 §4.5: ONE notification per run for the lessons it parked at
    once, through the shipped helper; a failure is journaled, never raised."""
    ids = list(dict.fromkeys(record_id for record_id, _kind in parked))
    kinds = sorted({kind for _record_id, kind in parked})
    if "needs-person" in kinds:
        summary = (
            f"self-learn steward: {len(ids)} lesson(s) parked for the overseer — "
            f"the ledger refused a line a person must fix ({', '.join(kinds)})"
        )
    else:
        # L3: only a `needs-person` refusal waits on a person; the rest the
        # overseer decides itself.
        summary = (
            f"self-learn steward: {len(ids)} lesson(s) parked for the overseer — "
            f"it decides them on its next run ({', '.join(kinds)})"
        )
    try:
        overseer_notify.send(home, "routine", summary, ids)
    except Exception as exc:  # noqa: BLE001 -- a notification never fails a run
        _journal(home, {"ts": chrono.now_iso(), "run_id": run_id,
            "status": "notify-failed", "error": _short_cause(exc)})


def _commit_park_now(
    home: Path,
    run_dir: Path,
    run_id: str,
    packet_index: int,
    case_id: str,
    rows: dict[str, dict],
    pending: dict[str, str],
    *,
    retry_outside: bool,
    closed_phase: str,
    recorded: bool = True,
) -> tuple[list[tuple[str, str]], bool]:
    """S-71 §4.5 for one case whose disposition rows were just committed:
    park each record of *pending* NOW, not at the cap -- a retry cannot fix
    its refusal, and a fresh decision was already refused once or cannot be
    asked for. The record's committed row, with the ledger's words, is the
    successor's evidence. Then commit the `abandoned` rows that landed and
    the case's phase: *closed_phase* once none of its records is left
    open, else `unfinished` (the case is re-driven).

    Returns the `(record, kind)` pairs to tell the user about, and False
    when the run record could not be written (the caller stops the packet,
    as for any failed run-record write). *recorded*: whether the case is
    in the ledger (:func:`_park_now_texts`)."""
    landed, errors = _park_now(home, run_dir, run_id, packet_index, pending, recorded=recorded)
    if errors:
        _journal(home, {"ts": chrono.now_iso(), "run_id": run_id,
            "status": "park-now-failed", "case": case_id, "errors": errors})
    still_open = retry_outside or any(
        row["state"] == "unfinished" and rid not in landed
        for rid, row in rows.items()
    )
    final_phase = "unfinished" if still_open else closed_phase
    if not landed:
        return [], True
    try:
        _update_manifest(
            home, run_id,
            reason=f"case {case_id} parked {len(landed)} lesson(s) now",
            update=lambda current: (
                current["cases"][case_id].update(phase=final_phase),
                current["packets"][packet_index - 1]["dispositions"].update(landed),
            ),
        )
    except gitops.GitOpsError as exc:
        _journal(home, {"ts": chrono.now_iso(), "run_id": run_id,
            "status": "dirty-refused", "paths": _dirty_truth_paths(home),
            "error": str(exc)})
        return [], False
    # Told about once its row says so: a re-drive after a failed row write
    # reuses the successor, and is told then.
    return [(rid, pending[rid]) for rid in landed], True


def _refuse_unrecorded_case(
    home: Path,
    run_dir: Path,
    run_id: str,
    packet_index: int,
    manifest: dict,
    case_id: str,
    case_records: list[str],
    items: list[dict],
    error: str,
    *,
    journal: bool = True,
) -> tuple[list[tuple[str, str]], bool]:
    """A case refused BEFORE it reached the ledger: the case writer refused
    it (2026-10-07, gate S1 R1), a sheet line names a lesson the overseer
    holds (S-81), or its text matched the secret scan when it was prepared
    (gate S1b F6). Nothing of it is in the ledger or dispatched; *items*
    are the refused lines, each with its S-71 kind. Its lessons follow
    §4.2 as for a case the preview holds back -- every one takes the
    case's most severe action: sent back, parked now, or retried -- and no
    row names the case, since there is no case to receipt on or to add
    the park's later observation to. Its phase is `refused` once none of
    its lessons is left open. Returns what :func:`_commit_park_now` does.
    *journal*: whether to write the refusal's journal row (a refusal on
    record already has one)."""
    if journal:
        _journal(home, {"ts": chrono.now_iso(), "run_id": run_id, "status": "refused",
            "stage_file": f"{case_id}.yaml", "error": error})
    settled = _case_dispositions(
        home, manifest, manifest["packets"][packet_index - 1], case_id, case_records,
        items, held=True,
    )
    rows = {
        rid: {key: value for key, value in row.items() if key != "case"}
        for rid, row in settled.rows.items()
    }
    phase = "unfinished" if settled.retry_outside or any(
        row["state"] == "unfinished" for row in rows.values()
    ) else "refused"
    try:
        _update_manifest(home, run_id, reason=f"case {case_id} refused", update=lambda current: (
            current["cases"][case_id].update(phase=phase, error=error, unrecorded_refusal={
                "records": list(case_records), "lines": list(items), "error": error,
            }),
            current["packets"][packet_index - 1]["dispositions"].update(rows),
        ))
    except gitops.GitOpsError as write_error:
        _journal(home, {"ts": chrono.now_iso(), "run_id": run_id, "status": "dirty-refused",
            "paths": _dirty_truth_paths(home), "error": str(write_error)})
        return [], False
    if not settled.park_now:
        return [], True
    return _commit_park_now(
        home, run_dir, run_id, packet_index, case_id, rows, settled.park_now,
        retry_outside=settled.retry_outside, closed_phase="refused", recorded=False,
    )


def _apply_packet(
    home: Path, run_id: str, packet_index: int
) -> tuple[list[str], int, int | None, list[tuple[str, str]]]:
    """Continue one prepared packet using its immutable committed recipes."""
    decided: list[str] = []
    refused = 0
    halt_code: int | None = None
    parked_now: list[tuple[str, str]] = []
    manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
    # 2026-09-27 (fail-state audit finding 8): the run record is the file
    # every step here commits; a stray path elsewhere is noted, not a halt.
    dirty = _dirty_among(home, [execution_evidence.manifest_path(home, run_id)])
    if dirty:
        _journal(home, {"ts": chrono.now_iso(), "run_id": run_id, "status": "dirty-refused",
            "paths": dirty, "error": "unexplained ledger paths refuse continuation"})
        # A25: `gitops.EXIT_GIT_FAILED`, not 8. `8` is `EXIT_BATCH_PARTIAL`,
        # which means "the ledger DID change"; nothing was written here, and
        # `run`'s own early return tests for EXIT_GIT_FAILED — so the literal
        # 8 meant the "git failed" branch almost never fired.
        return [], 0, gitops.EXIT_GIT_FAILED, []
    run_dir = _project_manifest(home, manifest)
    packet = manifest["packets"][packet_index - 1]
    inputs = {row["record"]: row["version"] for row in packet["inputs"]}
    for case_id in packet.get("case_ids") or []:
        manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
        recipe = manifest["cases"][case_id]
        if recipe.get("phase") in {"complete", "parked", "refused"}:
            continue
        stored = recipe.get("unrecorded_refusal")
        if isinstance(stored, dict) and not _retryable_case_write(recipe):
            # A case already refused before it was recorded, re-driven to
            # park a lesson whose park did not land -- or a case whose
            # prepared text matched the secret scan, frozen as a stub
            # (`_prepared_recipe`, gate S1b F6). Its refusal is the one on
            # record: re-deciding it now could apply a case once refused.
            stored_records = [str(rid) for rid in stored.get("records") or []]
            refused += max(1, len(stored_records))
            told, written = _refuse_unrecorded_case(
                home, run_dir, run_id, packet_index, manifest, case_id, stored_records,
                [dict(line) for line in stored.get("lines") or [] if isinstance(line, dict)],
                str(stored.get("error") or ""), journal=False,
            )
            if not written:
                return list(dict.fromkeys(decided)), refused, gitops.EXIT_GIT_FAILED, parked_now
            parked_now.extend(told)
            continue
        case_path, sheet_path = _write_recipe_stage(run_dir, packet_index, case_id, recipe)
        case_data = _read_yaml(case_path)
        records_named = case_data.get("records") if isinstance(case_data, dict) else None
        named_records = (
            [str(rid) for rid in dict.fromkeys(records_named)]
            if isinstance(records_named, list) else []
        )
        # S-81 (2026-10-08): a line on a lesson the overseer holds is
        # refused by name before anything of the case applies -- the case
        # is not recorded, so no reconsider widens it and no line
        # dispatches -- unless the case is parked, whose sheet never
        # applies. Kind `bad-line`: the steward's own line is the mistake,
        # so its lessons are sent back to be decided again without it
        # (parked on a second refusal, as ever); a held lesson of the case
        # gets a `held` row (`_case_dispositions`). A case that names a held
        # lesson with no line on it -- a model's parked case on a lesson
        # parked mid-run, gate S1c R1 -- is refused by the case writer
        # itself (`cases.record`, kind `bad-line`), just below.
        refused_lines = (
            _held_lines(home, _sheet_items(sheet_path), _holds_for(home, case_id))
            if recipe.get("parking_reason") is None else []
        )
        error = "; ".join(dict.fromkeys(str(line["detail"]) for line in refused_lines))
        unrecorded = bool(refused_lines)
        if not unrecorded:
            try:
                cases.record(home, case_path, actor="steward", reserved_id=case_id)
            except (cases.CaseError, gitops.GitOpsError) as exc:
                # 2026-10-07 (gate S1 R1): the case writer refused the case,
                # so it is not in the ledger. Its lessons were written a
                # bare `refused` row -- no kind, no case -- which no S-71
                # rule reads and which `_terminal_versions` counts as a
                # decision: a lesson input refused here was stranded for
                # good. The refusal now takes its S-71 kind from the
                # exception's type (`batch.refusal_kind`; the table names no
                # `cases.CaseError`, so it is `unclassified` unless a typed
                # cause lies under it): `unclassified` parks the lessons
                # now; a `git` cause is retried. The reason is a sent-back
                # row the next brief shows the model: a secret-scan span is
                # withheld (2026-09-26).
                unrecorded = True
                error = refusal_text(exc)
                kind = batch.refusal_kind(exc, rc=1, state="refused")
                refused_lines = [
                    {"id": rid, "verb": "case", "rc": 1, "state": "refused",
                     "detail": error, "kind": kind}
                    for rid in named_records
                ]
        if unrecorded:
            refused += max(1, len(named_records))
            told, written = _refuse_unrecorded_case(
                home, run_dir, run_id, packet_index, manifest, case_id, named_records,
                refused_lines, error,
            )
            if not written:
                return list(dict.fromkeys(decided)), refused, gitops.EXIT_GIT_FAILED, parked_now
            parked_now.extend(told)
            continue
        #: (kind, the ledger's words) when `verbs.reconsider` refused this case
        reconsider_refusal: tuple[str, str] | None = None
        if isinstance(case_data, dict) and case_data.get("kind") == "reconsider":
            try:
                held_now = cases.held_lessons(home)
                for rid in case_data.get("records") or []:
                    if rid in held_now:
                        # S-81: only a re-drive gets here with one (a first
                        # apply refused the case above); its line is
                        # skipped below, and its row says why.
                        continue
                    verbs.reconsider(home, rid, case=case_id, by="steward", no_push=True)
            except (verbs.VerbError, ledger_ops.LedgerOpsError) as exc:
                # 2026-09-28 (fail-state audit finding 10): a reconsider
                # case whose outcome does not fit the record ("outcome
                # 'rehome' does not apply to a 'rejected' record") raised
                # out of the run after `cases.record` had committed the
                # case, so the rest of the packet and every later packet
                # stopped, run after run, until the cap. Its sheet is not
                # applied, and the run goes on.
                #
                # 2026-10-07 (run-9858d321b158): its lessons were written
                # a bare `refused` row -- no kind, no case -- which no S-71
                # rule reads. In that run they were reconsider inputs, so
                # the row decided only their observation, and both
                # lessons, still pending, came back the next night as
                # ordinary lesson inputs; a LESSON input refused this way
                # was stranded for good, since `_terminal_versions` counts
                # `refused` as a decision of the record's version. The
                # refusal now carries its kind, from the exception's type
                # as every refusal's is (`batch.refusal_kind`: the verb's
                # status check is `status`; a raise site no type names is
                # `unclassified`), and the case is handled below exactly
                # as one the preview holds back: its sheet receipted
                # refused, nothing of it dispatched, every lesson taking
                # the case's action (S-71 §4.2: sent back, parked now, or
                # retried). A pending lesson the steward's own `status`
                # line refused is sent back whatever its input kind
                # (`_case_dispositions`): the next run selects it again.
                error = refusal_text(exc)
                reconsider_refusal = (batch.refusal_kind(exc, rc=1, state="refused"), error)
                _journal(home, {"ts": chrono.now_iso(), "run_id": run_id, "status": "refused",
                    "stage_file": case_path.name, "error": error})
        items = batch.load_sheet(sheet_path, home=home)
        held: list[dict] | None = None
        if reconsider_refusal is not None:
            reconsider_kind, error = reconsider_refusal
            case_records_now = case_data.get("records") if isinstance(case_data, dict) else None
            result = batch.BatchResult(
                items=[
                    batch.ItemResult(
                        n=item.n, id=item.id, verb=item.verb, rc=1,
                        state="refused", detail=error, kind=reconsider_kind,
                    )
                    for item in items
                ],
                process_code=1,
                case=case_id,
                sheet_sha=items.sheet_sha,
                actor="steward",
            )
            receipt = batch.write_receipt(
                home, result, str(recipe["sheet_name"]), no_push=True, prefix=True
            )
            # One refused `reconsider` line per lesson of the case, shaped
            # like `_held_refusals`' rows: the verb that refused is named in
            # each lesson's reason.
            held = [
                {"id": str(rid), "verb": "reconsider", "rc": 1, "state": "refused",
                 "detail": error, "kind": reconsider_kind}
                for rid in dict.fromkeys(case_records_now if isinstance(case_records_now, list) else [])
            ]
            receipt_ok = bool(receipt and receipt.get("state") == "ok")
            phase = "complete" if receipt_ok else "unfinished"
        elif recipe.get("parking_reason") is not None:
            result = batch.BatchResult(
                items=[
                    batch.ItemResult(
                        n=item.n,
                        id=item.id,
                        verb=item.verb,
                        rc=0,
                        state="parked",
                        detail=f"parked for overseer: {recipe['parking_reason']}",
                    )
                    for item in items
                ],
                process_code=0,
                case=case_id,
                sheet_sha=items.sheet_sha,
                actor="steward",
            )
            receipt = batch.write_receipt(home, result, str(recipe["sheet_name"]), no_push=True, prefix=True)
            receipt_ok = bool(receipt and receipt.get("state") == "ok")
            phase = "parked" if receipt_ok else "unfinished"
        else:
            # S-81 (gate S1c D3): a re-driven case's lines on a lesson the
            # overseer holds now are not previewed either -- they will not
            # be sent (`_without_held_lines`), and the ledger would refuse
            # each, holding the whole case back with them.
            previewed, _held_ids = _without_held_lines(
                home, items, {}, _ended_lessons(manifest["packets"][packet_index - 1]),
            )
            try:
                preview = batch.dry_run(
                    home, previewed, actor="steward",
                    hook_activation=config.hook_activation_enabled(home),
                )
            except Exception as exc:
                detail = _preview_failure(home, exc)
                preview = batch.DryRunResult(items=[
                    batch.DryRunItem(item.n, item.id, item.verb, "would-refuse",
                                     detail=detail, kind="unclassified")
                    for item in previewed
                ])
            if not _preview_is_clean_for_sequence(preview, previewed):
                result = batch.BatchResult(
                    items=[
                        batch.ItemResult(
                            n=item.n,
                            id=item.id,
                            verb=item.verb,
                            rc=1,
                            state="refused",
                            detail=item.detail,
                            kind=item.kind,
                        )
                        for item in preview.items
                    ],
                    process_code=1,
                    case=case_id,
                    sheet_sha=items.sheet_sha,
                    actor="steward",
                )
                receipt = batch.write_receipt(
                    home, result, str(recipe["sheet_name"]), no_push=True, prefix=True
                )
                # The LEDGER refused here, before anything was dispatched:
                # the case is one decision and none of it ran. What happens
                # to its lessons is S-71 §4.2 on the refusal's kind, below
                # -- every lesson of the case takes the case's most severe
                # action. (Before S-71 every such case was re-driven until
                # the cap, whatever the ledger said.)
                held = _held_refusals(preview, previewed)
                receipt_ok = bool(receipt and receipt.get("state") == "ok")
                phase = "complete" if receipt_ok else "unfinished"
            else:
                # 2026-09-27 (fail-state audit finding 8): the files this
                # sheet's dispatch commits are its lessons' records; only an
                # unexplained change to one of those halts the dispatch.
                dirty = _dirty_among(home, _sheet_record_paths(home, items))
                if dirty:
                    _journal(home, {"ts": chrono.now_iso(), "run_id": run_id,
                        "status": "dirty-refused", "paths": dirty,
                        "error": "unexplained ledger paths before batch dispatch"})
                    return list(dict.fromkeys(decided)), refused, gitops.EXIT_GIT_FAILED, parked_now
                completed = _recovered_items(home, manifest, case_id, recipe, items)
                continuation = batch.BatchContinuation(
                    run_id=run_id, case_id=case_id, sheet_digest=str(recipe["sheet_digest"]),
                    completed=completed,
                )
                checkpoint = lambda partial, name=str(recipe["sheet_name"]): batch.write_receipt(
                    home, partial, name, no_push=True, prefix=True
                )
                # S-81 (gate S1c D3, gate S1d D1): a line whose lesson the
                # overseer holds now, or that this run already ended (held,
                # parked now), is not sent again; the lesson's row says why.
                items, skipped = _without_held_lines(
                    home, items, dict(completed),
                    _ended_lessons(manifest["packets"][packet_index - 1]),
                )
                if skipped:
                    _journal(home, {"ts": chrono.now_iso(), "run_id": run_id,
                        "status": "held-skipped", "case": case_id, "records": skipped})
                _note_move_origins(home, items)
                try:
                    result = batch.run(home, items, no_push=True, actor="steward",
                        continuation=continuation, checkpoint=checkpoint,
                        hook_activation=config.hook_activation_enabled(home))
                    if (not result.items and skipped) or (result.items and all(
                        item.n in result.preserved_receipt_items for item in result.items
                    )):
                        # Nothing new to receipt: every line was done, or the
                        # only lines left are on lessons the overseer holds.
                        receipt = {"state": "ok", "pushed": None}
                    else:
                        receipt = batch.write_receipt(
                            home, result, str(recipe["sheet_name"]), no_push=True, prefix=True
                        )
                    receipt_ok = bool(receipt and receipt.get("state") == "ok")
                    phase = "complete" if receipt_ok else "unfinished"
                except batch.BookkeepingHalt as exc:
                    result = exc.result
                    receipt_ok = False
                    phase = "unfinished"
                    halt_code = result.process_code or 8
                _note_host_results(result, home)
        # Attention round (design r2 §3.1, critique 8): one row per line this
        # dispatch applied, so a hook the steward turns on overnight, or an
        # always-loaded line it changes, lights the inbox exactly as the
        # overseer's do. Only `batch.run` applies lines; parked and refused
        # results carry none.
        effect_rows = effects.rows_for_sheet(
            home, items, result.items, hook_activation=config.hook_activation_enabled(home),
        )
        failed = [item for item in result.items if item.state in _FAILED_ITEM_STATES]
        refused += len(failed)
        successful = {item.id for item in result.items if item.state in _SUCCESS_RECEIPT_STATES}
        # A record every one of whose sheet items applied is decided even
        # when another record's item in the same sheet was refused.
        settled = {rid for rid in successful if all(
            item.id != rid or item.state in _SUCCESS_RECEIPT_STATES for item in result.items
        )}
        parked = recipe.get("parking_reason") is not None
        if not parked and receipt_ok:
            decided.extend(settled)
        case_records = list(case_data.get("records") or []) if isinstance(case_data, dict) else []
        result_json = result.to_json()
        pending: dict[str, str] = {}
        retry_outside = False
        if parked:
            rows = {
                rid: {"state": "parked", "input_version": inputs[rid], "case": case_id}
                for rid in case_records
            }
        elif not receipt_ok:
            # The receipt did not land (or a bookkeeping halt stopped the
            # sheet): nothing about the lines is known to be final, so the
            # whole case is re-driven, exactly as before S-71 -- except a
            # lesson an earlier attempt already parked, which keeps its row.
            existing = manifest["packets"][packet_index - 1].get("dispositions") or {}
            rows = {
                rid: existing[rid] if _parked_already(existing.get(rid))
                else {"state": "unfinished", "input_version": inputs[rid], "case": case_id}
                for rid in case_records
            }
            phase = "unfinished"
        else:
            # S-71 §4.2-§4.4: each refused record follows its refusal's
            # kind -- retried (`unfinished`), sent back (`returned`), closed
            # (`overtaken`), refused, or parked now for the overseer. The
            # case is `complete` once none of its records is `unfinished`.
            # `refused` stays reserved for a secret-scan hit in the record
            # itself (S-68 forbids retrying or parking one); a ledger
            # refusal of any other kind never drops a pending lesson out of
            # every later run (lrn-351ba705, 2026-09-21).
            settled_rows = _case_dispositions(
                home, manifest, manifest["packets"][packet_index - 1], case_id,
                case_records, held if held is not None else result_json["items"],
                held=held is not None,
            )
            rows = settled_rows.rows
            # Record the resulting blob, so a later person's edit or a new
            # decision starts fresh. Only a successful ordinary queue decision
            # can count as the first of two consecutive non-deciding sheets.
            applied_commits = {item.id: item.sha for item in result.items if item.sha}
            for source in packet["inputs"]:
                rid = source["record"]
                row = rows.get(rid)
                if not row or row["state"] != "applied" or source.get("kind", "lesson") != "lesson":
                    continue
                sha = applied_commits.get(rid)
                if sha and _left_queued_problem(home, rid, recipe.get("items")):
                    blob = gitops._git(home, "rev-parse", "--verify", f"{sha}:{source['path']}")
                    if blob.returncode == 0:
                        row["left_queued_version"] = blob.stdout.strip()
            pending = settled_rows.park_now
            retry_outside = settled_rows.retry_outside
            if retry_outside or any(row["state"] == "unfinished" for row in rows.values()):
                phase = "unfinished"
        summary_state = "parked" if parked else "applied" if all(
            row["state"] == "applied" for row in rows.values()
        ) and not failed else phase
        try:
            _update_manifest(home, run_id, reason=f"case {case_id} {summary_state}", update=lambda current: (
                current["cases"][case_id].update(
                    phase=phase, result=result_json,
                    retry_only=receipt_ok and phase == "unfinished" and not pending and (
                        retry_outside or any(row.get("kind") in batch.RETRIED_REFUSAL_KINDS
                                             for row in rows.values() if row["state"] == "unfinished")
                    ),
                ),
                current["cases"][case_id].pop("unrecorded_refusal", None),
                current["cases"][case_id].pop("error", None),
                current["packets"][packet_index - 1]["dispositions"].update(rows),
                effects.add_new_rows(current.setdefault("attention_effects", []), effect_rows),
            ))
        except gitops.GitOpsError as exc:
            _journal(home, {"ts": chrono.now_iso(), "run_id": run_id, "status": "dirty-refused",
                "paths": _dirty_truth_paths(home), "error": str(exc)})
            return list(dict.fromkeys(decided)), refused, gitops.EXIT_GIT_FAILED, parked_now
        if pending:
            told, written = _commit_park_now(
                home, run_dir, run_id, packet_index, case_id, rows, pending,
                retry_outside=retry_outside, closed_phase="complete",
            )
            if not written:
                return list(dict.fromkeys(decided)), refused, gitops.EXIT_GIT_FAILED, parked_now
            parked_now.extend(told)
        # Only a ledger STOP (5/6/7, "nothing written, safe to retry") or a
        # bookkeeping halt stops the cases behind this one. Exit 8 means
        # "some items applied, some refused" -- a finished sheet with a
        # known result, not a half-state -- and the later cases are other
        # lessons entirely; stopping on it left five prepared cases
        # undecided in the first real run (2026-09-21).
        if result.process_code in {5, 6, 7} or result.stopped_at is not None or halt_code is not None:
            halt_code = result.process_code or halt_code or 8
            break
    return list(dict.fromkeys(decided)), refused, halt_code, parked_now


def last_run_iso_from_cache(resolved_cache_dir: Path) -> str | None:
    """Read the one cached marker without creating or migrating its directory."""
    marker = resolved_cache_dir / "steward" / "steward.last-run"
    try:
        return marker.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


#: L3 (S-116): a person is nudged about the steward only when it
#: is not keeping up -- no completed run for this long while lessons wait.
STALE_AFTER_SECS = 48 * 60 * 60

#: How much of the journal's tail the read-only hold probe reads.
_HOLD_TAIL_BYTES = 65536


#: A steward run's closing journal statuses (`RunResult.status` at the
#: end of `_run`); a mid-run `refused` row has no `decided` field.
_CLOSING_STATUSES = frozenset({"applied", "partial", "refused", "stopped"})


def _hold_from_journal(resolved_cache_dir: Path) -> str | None:
    """The cause of the steward's newest run when it ended held by its
    environment, else `None`. Reads the journal's tail only, creates
    nothing, skips dry-run rows (a rehearsal is not the steward's state),
    and judges the NEWEST row that is positively a run outcome -- a
    `held-environment` row or a closing row (a closing status carrying
    `decided`); every other row (`push`, `recompile`, `model-log`,
    `abandoned`, `notify-failed`, ...) is skipped, because the steward
    journals some of them AFTER the closing row. A later run that did not
    hold clears the hold. A held run writes `held-environment`, then its
    closing row carries `held` (a string cause)."""
    path = resolved_cache_dir / "steward" / "journal.jsonl"
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - _HOLD_TAIL_BYTES))
            tail = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    for line in reversed(tail.splitlines()):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("dry_run"):
            continue
        status = row.get("status")
        if status == model_failures.HELD_ENVIRONMENT:
            cause = row.get("cause")
            return str(cause) if cause else "the environment"
        if status in _CLOSING_STATUSES and "decided" in row:
            held = row.get("held")
            return held if isinstance(held, str) and held else None
    return None


#: S-115: where the last census of stranded queued lessons is kept,
#: under ``<cache>/steward/`` (`NOT_REPO_TRUTH`): the session-start status
#: reads its count without walking the ledger. `serve` writes it
#: (`serve._write_stranded`) and takes its path and reader from here.
STRANDED_FILENAME = "stranded.json"


def stranded_path(cache_dir: Path) -> Path:
    return cache_dir / "steward" / STRANDED_FILENAME


def read_stranded(cache_dir: Path) -> dict[str, Any] | None:
    """The last census as written (``{"at", "count", "lessons"}``), or
    ``None`` when there is none or it cannot be read. Never raises."""
    try:
        data = json.loads(stranded_path(cache_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("count"), int) else None


def _stranded_count(resolved_cache_dir: Path) -> int | None:
    """The census count L2 caches (:func:`read_stranded`); `None` when the
    file is absent, unreadable or has no non-negative integer `count` --
    unknown, never zero."""
    data = read_stranded(resolved_cache_dir)
    count = data.get("count") if data is not None else None
    return count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else None


def _steward_takeable(home: Path | str, total_pending: int, queued_ids: Iterable[str] | None) -> int:
    """Queued lessons the steward may take: the queue less the QUEUED
    lessons the overseer holds (they wait for the overseer, not for the
    steward). `cases.held_lessons` also names placed (resolved) lessons,
    which are not in the queue, so only held ids that are queued count.
    Without the queued ids, or on a failed read, the queue stays whole."""
    if queued_ids is None:
        return total_pending
    try:
        held = set(cases.held_lessons(home))
    except Exception:  # noqa: BLE001 -- a hint must not break the status probe
        return total_pending
    ids = set(queued_ids)
    return max(0, total_pending - len(ids & held))


def nudge_fields(
    home: Path | str,
    resolved_cache_dir: Path,
    total_pending: int,
    *,
    queued_ids: Iterable[str] | None = None,
    now: float | None = None,
) -> dict:
    """`status --fast`'s steward facts (L3): whether the steward owns the
    queue, and whether it is not keeping up. One settings read and cache
    reads; no git, nothing written. `steward_stale` means no COMPLETED
    run (the `steward.last-run` marker, not an attempt) for more than
    `STALE_AFTER_SECS` while a lesson the steward may take is queued."""
    enabled, _source = settings.resolve_setting(home, settings.by_name("steward.enabled"))
    out: dict = {"steward_enabled": bool(enabled)}
    if not enabled:
        return out
    stale = False
    if total_pending > 0:
        last_dt = chrono.to_dt(last_run_iso_from_cache(resolved_cache_dir))
        if last_dt is not None and last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        behind = (
            last_dt is None  # never completed (or unreadable): infinitely old
            or (now if now is not None else time.time()) - last_dt.timestamp() > STALE_AFTER_SECS
        )
        # the held-lesson read opens the case files: only when it can matter
        stale = behind and _steward_takeable(home, total_pending, queued_ids) > 0
    out["steward_stale"] = stale
    out["steward_stale_hours"] = STALE_AFTER_SECS // 3600
    hold = _hold_from_journal(resolved_cache_dir)
    if hold is not None:
        out["steward_hold"] = hold
        fix = failure_class.hold_fix(hold)
        if fix is not None:
            out["steward_hold_fix"] = fix
    stranded = _stranded_count(resolved_cache_dir)
    if stranded is not None:
        out["stranded_count"] = stranded
    return out


def last_run_iso(home: Path | str | None = None) -> str | None:
    resolved = Path(home) if home is not None else None
    return last_run_iso_from_cache(cache_dir(resolved))


def cases_since_overseer(home: Path | str) -> int:
    """Count steward cases opened after the overseer's last completed run."""
    home = Path(home)
    cutoff: datetime | None = None
    coverage = home / "overseer" / "coverage.yaml"
    try:
        data = _read_yaml(coverage)
        value = data.get("last_run_at") if isinstance(data, dict) else None
        if isinstance(value, str):
            cutoff = chrono.to_dt(value)
    except (OSError, ValueError):
        cutoff = None
    count = 0
    for row in cases.list_cases(home, only_ok=True):
        if row.get("actor") != "steward":
            continue
        opened = chrono.to_dt(row.get("opened_at"))
        if cutoff is None or (opened is not None and opened > cutoff):
            count += 1
    return count


@attribution.as_job("steward")
def run(home: Path | str, *, dry_run: bool = False, select_new: bool = True) -> RunResult:
    """One steward run, then one push of what it committed (doc 13 §5,
    H-5). Every write inside the run is ``no_push=True``, so before this
    wrapper a run's decisions stayed local until some other producer
    happened to push (found 2026-09-24: 41 ledger commits waiting)."""
    home = Path(home)
    publish = not dry_run and not worker.no_push_requested()
    head_before = verbs.ledger_head(home) if publish else None
    result: RunResult | None = None
    global _DRY_RUN_JOURNAL, _HOST_RESULT_IDS, _MOVED_FROM
    marked_before = _DRY_RUN_JOURNAL
    host_before = _HOST_RESULT_IDS
    moved_before = _MOVED_FROM
    _DRY_RUN_JOURNAL = dry_run
    _HOST_RESULT_IDS = []
    _MOVED_FROM = []
    try:
        # S-81 (2026-10-08, the ledger-level fix): everything this run asks
        # of the ledger -- through a batch, `verbs.reconsider`, the case
        # writer -- is asked as the steward, so the ledger refuses it a
        # lesson the overseer holds whichever path reaches one.
        with ledger_ops.acting_as("steward", home):
            try:
                result = _run(home, dry_run=dry_run, select_new=select_new)
            except Exception as exc:
                # S-144: keep the cause where the cap close-out can read it;
                # the job still fails loudly (`serve` logs the traceback).
                if not dry_run:
                    _note_crash(home, _short_cause(exc))
                raise
            if not dry_run and _HOST_RESULT_IDS:
                result.recompile_skipped = _post_run_recompile(
                    home, result.run_id, _HOST_RESULT_IDS, _MOVED_FROM
                )
        return result
    finally:
        _DRY_RUN_JOURNAL = marked_before
        _HOST_RESULT_IDS = host_before
        _MOVED_FROM = moved_before
        if publish:
            _publish(home, head_before, result.run_id if result is not None else None)


def _post_run_recompile(
    home: Path, run_id: str | None, record_ids: list[str],
    moved_from: list[tuple[str, Path]] | None = None,
) -> list[str]:
    """2026-09-28: after a run that applied a route, rehome or rescope, one
    recompile of those records' own targets (:func:`verbs.post_run_recompile`)
    -- after `_run` has let go of every lock, before the run's push. It is
    journaled and never raises out of the run; a target it skips is
    returned for the run's result and journaled, not retried here (the
    next run that touches it, or a person's `self-learn recompile`, does)."""
    ident = {"run_id": run_id} if run_id else {}
    try:
        outcome = verbs.post_run_recompile(home, record_ids, moved_from or ())
    except Exception as exc:  # noqa: BLE001 -- never mask the run's own outcome
        _journal(home, {"ts": chrono.now_iso(), **ident, "status": "recompile-failed",
            "records": sorted(set(record_ids)), "error": _failure_detail(_short_cause(exc))})
        return []
    skipped = [str(line) for line in cast(list, outcome["skipped"])]
    _journal(home, {"ts": chrono.now_iso(), **ident, "status": "recompile", **outcome})
    return skipped


def _publish(home: Path, head_before: str | None, run_id: str | None = None) -> None:
    # The run id rides the push rows too when the run got one (2026-09-26).
    ident = {"run_id": run_id} if run_id else {}
    try:
        push = verbs.publish_after_run(home, head_before)
    except Exception as exc:  # never mask the run's own outcome
        _journal(home, {"ts": chrono.now_iso(), **ident, "status": "push-error",
            "reason": str(exc)[:300]})
        return
    if push is not None:
        _journal(home, {"ts": chrono.now_iso(), **ident, "status": "push", "ok": push.ok,
            "code": push.exit_code})


def _run(home: Path, *, dry_run: bool, select_new: bool = True) -> RunResult:
    recovered = intents.recover(home)
    if recovered.stopped:
        result = RunResult("stopped", stopped=list(recovered.stopped))
        _journal(
            home,
            {"ts": chrono.now_iso(), "status": result.status, "stopped": result.stopped},
        )
        return result

    enabled, _source = settings.resolve_setting(home, settings.by_name("steward.enabled"))
    if not dry_run and not enabled:
        result = RunResult("disabled")
        _journal(home, {"ts": chrono.now_iso(), "status": result.status})
        return result

    lock_path = cache_dir(home) / "steward.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with locks.open_lock(lock_path, purpose="truncate") as lock_fh, ExitStack() as held:
        try:
            lease = locks.acquire(lock_fh.fileno(), path=lock_path, wait=0, close_scoped=True)
        except BlockingIOError:
            result = RunResult("idle")
            _journal(home, {"ts": chrono.now_iso(), "status": "idle", "reason": "already running"})
            return result
        held.enter_context(lease)
        unfinished_runs = _reconcile_runs(home)
        reconsider, _reconsider_successors = _reconsider_proposals(home)
        reconsider_ids = {entry.record.id for entry, _proposal in reconsider}
        # U3a (2026-09-27): every input is a row carrying its kind --
        # a reconsider input, a pending lesson (no analyst proposal
        # needed), a suspected rule violation about a routed lesson.
        eligible: list[dict] = []
        for entry, card in reconsider:
            row = _reconsider_row(entry, card)
            try:
                put_off = steward_inputs.deferral_note(home, entry.record)
            except gitops.GitOpsError:
                continue  # as in `_eligible_lessons`; nothing it carries is used up
            if put_off is not None:  # its brief carries the note, so the run was handed it
                row["deferral"] = put_off.commit
            eligible.append(row)
        eligible += [
            row for entry, row in _eligible_lessons(home) if entry.record.id not in reconsider_ids
        ]
        eligible += _suspected_violation_inputs(
            home, exclude={row["record"] for row in eligible}
        )
        # S-104: a placed lesson whose follow-up closed after it was
        # last decided. Last, so a lesson another input already names is
        # decided on that one now and on this one next run.
        # S-104: then the backfill, a placed lesson with no
        # premises (`_premise_inputs`: never one whose move waits).
        eligible += _premise_inputs(home, exclude={row["record"] for row in eligible})
        if not dry_run:
            # S-81 (gate S1c R4): before any early return, so even an idle
            # run says that a tampered parked case still holds a lesson.
            _tell_tampered_holds(home)
        # A run whose only open work is decisions the ledger refused with a
        # retried kind (`_waiting_on_ledger`) is re-driven on every run, with
        # no model call, until its seven-day window ends -- but it never
        # holds up anything else. Before, `_run` resumed the oldest
        # unfinished run and selected nothing new while any run was open, so
        # one CLAUDE.md with uncommitted edits stopped every new lesson,
        # deferral and reconsider for a week. A run with other open work
        # still blocks new selection, as S-68 has it: its attempt cap closes
        # it within a few attempts.
        waiting = [manifest for manifest in unfinished_runs if _waiting_on_ledger(manifest)]
        blocking = [manifest for manifest in unfinished_runs if not _waiting_on_ledger(manifest)]
        # A lesson a waiting run still holds stays that run's: selecting it
        # again would decide it twice.
        held_by_waiting = {
            record_id
            for manifest in waiting
            for packet in manifest.get("packets") or []
            if packet.get("phase") not in _TERMINAL_PACKET_PHASES
            for record_id in _non_terminal_records(packet)
        }
        eligible = [row for row in eligible if row["record"] not in held_by_waiting]
        targets: list[dict | None] = list(waiting)
        if blocking:
            targets.append(blocking[0])
        elif eligible and select_new:
            targets.append(None)
        if not targets:
            result = RunResult("idle")
            _journal(home, {"ts": chrono.now_iso(), "status": result.status})
            return result
        results: list[RunResult] = []
        for resume in targets:
            results.append(_drive_run(home, resume, eligible, dry_run=dry_run))
            if results[-1].status == "stopped":
                break  # a git failure halts this invocation, as it always has
        return _merge_results(results)


#: How long a decision the ledger refused with a retried kind is re-driven
#: before it is parked for the overseer (`_exhausted`).
LEDGER_RETRY_WINDOW = timedelta(days=7)


def _ledger_held_lines(manifest: dict) -> list[str]:
    """The owner's line for each lesson a ledger refusal holds in this run:
    the lesson, the ledger's own reason, and when the retries end."""
    lines: list[str] = []
    for packet in manifest.get("packets") or []:
        if packet.get("phase") in _TERMINAL_PACKET_PHASES or not _retry_only(manifest, packet):
            continue
        since = chrono.to_dt(packet.get("retry_since"))
        until = (
            f"until {chrono.now_iso(since + LEDGER_RETRY_WINDOW)}" if since is not None
            else "for seven days"
        )
        rows = packet.get("dispositions") or {}
        for record_id in _non_terminal_records(packet):
            row = rows.get(record_id) or {}
            reason = _failure_detail(row.get("reason")) or str(row.get("kind") or "refused")
            lines.append(
                f"{record_id}: decided, but the ledger refused to apply it "
                f"({row.get('kind')}: {reason}); retried without a new model call "
                f"{until}, then parked for the overseer"
            )
    return lines


def _waiting_on_ledger(manifest: dict) -> bool:
    """Whether an unfinished run's only open work is decisions waiting for
    the ledger to accept them (`_retry_only` for every open packet)."""
    open_packets = [
        packet for packet in manifest.get("packets") or []
        if packet.get("phase") not in _TERMINAL_PACKET_PHASES
    ]
    return bool(open_packets) and all(
        _retry_only(manifest, packet) for packet in open_packets
    )


_MERGED_STATUS_RANK = {"applied": 0, "refused": 1, "partial": 2, "stopped": 3}


def _merge_results(results: list[RunResult]) -> RunResult:
    """One result for an invocation that drove several runs: the last one's
    id (the run that selected or resumed the main work), every list joined,
    and the most serious status -- with applied work beside a refusal read
    as `partial`, as inside one run."""
    if len(results) == 1:
        return results[0]
    merged = RunResult(results[-1].status, run_id=results[-1].run_id)
    for item in results:
        merged.decided.extend(rid for rid in item.decided if rid not in merged.decided)
        merged.stopped.extend(item.stopped)
        merged.calls += item.calls
        merged.failed_calls += item.failed_calls
        merged.refused += item.refused
        merged.unfinished.extend(rid for rid in item.unfinished if rid not in merged.unfinished)
        merged.abandoned.extend(rid for rid in item.abandoned if rid not in merged.abandoned)
        merged.abandoned_units.extend(
            unit for unit in item.abandoned_units if unit not in merged.abandoned_units
        )
        merged.ledger_held.extend(line for line in item.ledger_held if line not in merged.ledger_held)
        merged.close_out_error = merged.close_out_error or item.close_out_error
        merged.held = merged.held or item.held
        for key, value in item.coverage.items():
            merged.coverage[key] = merged.coverage.get(key, 0) + value
    statuses = {item.status for item in results}
    if "dry-run" in statuses:
        merged.status = "dry-run"
        return merged
    worst = max(statuses, key=lambda status: _MERGED_STATUS_RANK.get(status, 2))
    if worst == "stopped" and merged.decided:
        worst = "partial"
    elif worst == "refused" and merged.decided:
        worst = "partial"
    merged.status = worst
    return merged


def _drive_run(
    home: Path, resume: dict | None, eligible: list[dict], *, dry_run: bool
) -> RunResult:
    """Drive ONE run: resume the committed manifest `resume`, or, when it is
    ``None``, select `eligible` into a new run. Called by :func:`_run` with
    the steward lock held, once per run it drives this invocation."""
    # A19/A22 (S-68): this run has taken ownership — every hold
    # (`stopped`, `disabled`, a lock another process holds, nothing
    # eligible) has already returned above. The attempt is recorded
    # HERE, before anything that can raise, so the scheduler's
    # cooldown arms even for a run that then makes zero model calls or
    # dies. Before this, a run that failed before its first commit
    # left `last_attempt_at` untouched and was due again on the very
    # next 60-second tick. A dry run writes no attempt: it is a
    # rehearsal, and must not suppress the real run behind it.
    # The run id is known before the attempt is recorded (2026-09-26):
    # a pure read of the committed manifest, or a fresh id -- nothing
    # here can raise, so the attempt row still lands first.
    run_id = (
        str(resume["run_id"]) if resume is not None
        else "run-" + uuid.uuid4().hex[:12]
    )
    if not dry_run:
        _journal(home, {"ts": chrono.now_iso(), "run_id": run_id, "status": "attempt-start"})

    packet_size_value, _source = settings.resolve_setting(
        home, settings.by_name("steward.packet_size")
    )
    attempt_cap_value, _source = settings.resolve_setting(
        home, settings.by_name("runs.attempt_cap")
    )
    packet_size = cast(int | str, packet_size_value)
    attempt_cap = int(cast(int | str, attempt_cap_value))
    # Read once: what every call of this attempt asks for is what is recorded.
    model = provider.model_for("steward", home=home)
    outcomes: list[invocation.Outcome] = []
    feed_items: list[conditions.Item] | None = None  # built once, on the first model call
    if resume is not None:
        manifest = resume
        run_dir = _project_manifest(home, manifest)
    else:
        run_dir = steward_dir(home) / "runs" / run_id
        run_dir.mkdir(parents=True)
        # U3a: batches are U2's groups -- at most 10, at most 5 of them
        # unrelated -- over an index brought up to date here, in the
        # cache. `steward.packet_size` can only lower the 10.
        index, index_info = steward_inputs.refresh_index(home)
        try:
            plans, grouping = steward_inputs.plan_packets(
                [row["record"] for row in eligible], index, int(packet_size)
            )
        finally:
            if index is not None:
                index.close()
        # S-104: the lessons of one hand-edited managed
        # block are decided in one case, so they share one packet.
        plans = steward_inputs.keep_groups_together(
            plans, steward_inputs.intact_groups(eligible)
        )
        by_record = {row["record"]: row for row in eligible}
        packet_rows = []
        observations: list[str] = []
        for packet_index, plan in enumerate(plans, start=1):
            inputs = [by_record[rid] for rid in plan.members]
            predecessors: dict[str, str] = {}
            for row in inputs:
                if row.get("predecessor"):
                    predecessors[row["record"]] = row["predecessor"]
                if row.get("observation_id"):
                    observations.append(row["observation_id"])
            packet_rows.append({
                "index": packet_index, "inputs": inputs, "records": [row["record"] for row in inputs],
                "predecessors": predecessors, "phase": "pending", "attempts": [],
                "repair_remaining": 1, "case_ids": [], "maintenance": [],
                "dispositions": {}, "bound": None, "failure": None,
                # 02-schema §3a, the attempt-counting fields.
                "attempt_count": 0, "last_attempt_at": None,
                "progress_at": None, "failure_detail": None,
                # U3a data point: why these lessons share a packet.
                "group": plan.to_json(),
            })
        manifest = {
            "version": 1, "actor": "steward", "run_id": run_id,
            "started_at": chrono.now_iso(), "last_attempt_at": None,
            "completed_at": None, "status": "running", "outcome": None,
            "start_head": gitops.head_sha(home), "cases": {}, "packets": packet_rows,
            "inputs": [row for packet in packet_rows for row in packet["inputs"]],
            "reconsider_observations": observations, "coverage": _coverage_empty(),
            "ledger_effects": [],
            # Attention round (design r2 §4.4): what each applied line
            # changes for the user, read by the inbox; never mixed into
            # `ledger_effects`, the crash-recovery proof list.
            "attention_effects": [],
            # U3a data point: how the run's inputs were batched.
            "grouping": {**grouping, "index": index_info},
        }
        if not dry_run:
            _publish_manifest(home, manifest, reason="selected inputs")
            manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
        run_record = dict(manifest)
        run_record["NOT_REPO_TRUTH"] = {
            "value": True,
            "disposition": "projection only; committed cases/runs manifest is recovery authority",
        }
        _write_json(run_dir / "run.json", run_record)
    result = RunResult("dry-run" if dry_run else "applied", run_id=run_id)
    halt_code: int | None = None
    #: S-71 §4.5: every lesson this invocation parked at once, with the
    #: kind that parked it, for the run's one notification.
    parked_now: list[tuple[str, str]] = []
    packet_count = len(manifest["packets"])
    for packet_index in range(1, packet_count + 1):
        if not dry_run:
            manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
        packet_record = manifest["packets"][packet_index - 1]
        phase = str(packet_record.get("phase") or "")
        # A1 (S-68 ruling 1): `unfinished` has LEFT this skip set. A
        # packet whose model call failed, whose turn bound was hit, or
        # whose second schema validation failed is re-attempted here by
        # a LATER run; only a terminal phase is skipped. Before this,
        # `unfinished` was both "never retried" and "keeps the run
        # open", which is the exact state S-68 forbids.
        if phase in _TERMINAL_PACKET_PHASES:
            continue
        # S-68 ruling 2: at `runs.attempt_cap` the runner stops
        # attempting and `_close_out_exhausted` below the loop writes
        # the parked successor cases. Counting another attempt here
        # would also mean a close-out whose ledger write failed could
        # never be retried "with no count of its own" (02-schema §3a).
        attempts_made = _attempt_count(packet_record)
        if _exhausted(manifest, packet_record, attempt_cap):
            if dry_run:
                # The rehearsal reports everything the real close-out
                # would give up, not just the records: a packet can reach
                # the cap with every lesson decided and only a case
                # recipe or a maintenance operation left open.
                result.abandoned.extend(_non_terminal_records(packet_record))
                result.abandoned_units.extend(
                    _dropped_units(manifest, packet_record)
                )
            continue
        # A prepared packet retains its frozen recipe throughout apply and maintenance.
        needs_model = phase != "prepared"
        # S-81 (gate S1c D4): a lesson the overseer came to hold since
        # this run selected it leaves the run's inputs, with a `held`
        # row. When nothing else is left for a model to decide, no
        # attempt is made or counted: the packet is finished.
        if _drop_held_inputs(home, manifest, packet_index, dry_run=dry_run):
            if not dry_run:
                manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
            packet_record = manifest["packets"][packet_index - 1]
            if needs_model and _packet_units_terminal(manifest, packet_record):
                if not dry_run:
                    held_at = chrono.now_iso()
                    _update_manifest(
                        home, run_id, reason=f"packet {packet_index} complete: held",
                        update=lambda current: _finish_packet_attempt(
                            current, packet_index, terminal=True, progressed=True,
                            at=held_at,
                        ),
                    )
                continue
        # The lessons the briefs below are made of, their notes recorded
        # before the attempt.
        lessons = _deliver_notes(home, manifest, packet_index, dry_run=dry_run) if needs_model else {}
        if not dry_run:
            manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
        packet_record = manifest["packets"][packet_index - 1]
        stage = run_dir / "steward" / f"packet-{packet_index:04d}"
        if needs_model:
            # A24: empty the stage before a fresh session. A re-attempt
            # used to validate the new session's files BESIDE the failed
            # session's leftovers.
            shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(parents=True, exist_ok=True)
        attempt_at = chrono.now_iso()
        attempt_no = attempts_made if _retry_only(manifest, packet_record) else attempts_made + 1
        if dry_run:
            if needs_model:
                _reattempt_packet(packet_record)
        else:
            _update_manifest(
                home, run_id, reason=f"packet {packet_index} attempt {attempt_no}",
                update=lambda current: _start_attempt(
                    current, packet_index, attempt=attempt_no, at=attempt_at,
                    fresh=needs_model,
                ),
            )
            manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
            packet_record = manifest["packets"][packet_index - 1]
        before = _progress_signature(manifest, packet_index)
        # 2026-09-27 (audit finding 3): a fresh attempt decides only the
        # lessons still open -- a packet re-attempted because some of its
        # lessons had no valid case keeps the ones already decided.
        open_inputs = _open_inputs(packet_record)
        not_read: dict[str, dict] = {}
        if needs_model:
            # A lesson that could not be read stays open, and the steward is
            # not asked about it. With nothing else to ask, there is no call;
            # the attempt counts all the same, so a lesson that never can be
            # read ends at the cap instead of holding the run open for ever.
            not_read = {
                row["record"]: {
                    "state": "unfinished", "input_version": row["version"], "reason": _NOT_READ,
                }
                for row in open_inputs if str(row["record"]) not in lessons
            }
            open_inputs = [row for row in open_inputs if row["record"] not in not_read]
            if not_read:
                _journal(home, {"ts": chrono.now_iso(), "run_id": run_id, "status": _NOT_READ,
                    "packet": packet_index, "records": sorted(not_read)})
            if not_read and not open_inputs:
                not_read_fields = {
                    "attempts": packet_record.get("attempts") or [],
                    "phase": "unfinished", "failure": _NOT_READ,
                    "detail": "the lesson, or the note on its deferral, could not be read",
                    "duration": None, "dispositions": not_read,
                }
                if dry_run:
                    _record_failure(manifest, packet_index, **not_read_fields)
                else:
                    _update_manifest(
                        home, run_id, reason=f"packet {packet_index} {_NOT_READ}",
                        update=lambda current: _record_failure(
                            current, packet_index, **not_read_fields
                        ),
                    )
                continue
        open_records = {row["record"] for row in open_inputs}
        # S-104: the stage check reads each input's kind
        # (the rules of a `premise-moved` input, `_pair_problem`).
        open_by_record = {str(row["record"]): row for row in open_inputs}
        inputs = [_brief_input(row) for row in open_inputs]
        if needs_model:
            context = steward_prompt.RunContext(
                run_id=run_id, stage_dir=stage, packet_index=packet_index,
                packet_count=packet_count, last_run_at=_completed_manifest_time(home),
                verbs_the_runner_executes=("case record", "batch --dry-run", "batch", "case receipt",
                    "user-model", "statement add", "reconsider"),
            )
            if feed_items is None:
                # One conditions snapshot per run (plan §4.4), not one
                # per packet: the feed gathers the report, the status
                # probe and every host's HEAD, and a 29-lesson run
                # rebuilt it three times for the same night.
                # 2026-09-26: the steward's cut of the feed, its two
                # per-lesson sections sliced to EVERY lesson of the run
                # (not this packet's), so each packet reads the same block.
                feed_items = conditions.steward_feed(
                    home,
                    [
                        (str(row.get("record")), {})
                        for packet in manifest["packets"]
                        for row in packet.get("inputs") or []
                    ],
                    cache_dir(home),
                )
            # U3a: the per-lesson briefs -- the record, its evidence pack,
            # the closest existing lessons, the packet's links -- built
            # here, where the index and the packet's group are known.
            briefs = _packet_briefs(home, manifest, packet_record, inputs, lessons)
            brief_stats = steward_inputs.packet_stats(
                briefs.values(), packet_record.get("group")
            )
            # Attention round (design r2 §3.4.2): only packet 1 reads the
            # person's questions to the inbox's ask agent.
            questions_now, questions_omitted, questions_read = (
                _workspace_questions_for_run(home) if packet_index == 1 else (None, 0, None)
            )
            prompt = steward_prompt.assemble(
                home, cache_dir(home), context, inputs, conditions_items=feed_items,
                returned=_returned_for(home, open_inputs), briefs=briefs,
                workspace_questions=questions_now,
                workspace_questions_omitted=questions_omitted,
            )
            # 2026-09-26: two files. `brief-shared.md` is the part every
            # packet of the run shares, appended to the system prompt;
            # it is rebuilt from current ledger evidence before each call, so a
            # session cannot leave the next one a changed copy.
            # `packet-NNNN.md` is this packet's part, the user message.
            shared_brief = run_dir / "brief-shared.md"
            fsops.atomic_write(shared_brief, prompt.shared, fsync=True)
            fsops.atomic_write(
                run_dir / f"packet-{packet_index:04d}.md", prompt.per_packet, fsync=True
            )
            spec = _session_spec(
                home, run_dir, prompt.per_packet,
                label=f"steward-{run_id}-{packet_index}", lessons=len(inputs),
                run_id=run_id, shared_brief=shared_brief, model=model,
            )
            started = time.monotonic()
            outcome = invocation.write_session(spec)
            outcomes.append(outcome)
            result.calls += 1
            # 2026-09-27 (fail-state audit finding 4): a transient
            # failure (overloaded, 5xx, rate limit, network) is retried
            # once within this attempt, from an empty stage.
            transient_retry: dict | None = None
            if model_failures.should_retry(outcome):
                result.failed_calls += 1
                transient_retry = {"failure": outcome.failure,
                    "detail": _failure_detail(outcome.detail),
                    **model_failures.failure_fields(outcome),
                    **job_days.models(model, outcome),
                    **_attempt_transcript(outcome)}
                _journal(home, {"ts": chrono.now_iso(), "run_id": run_id,
                    "status": "transient-retry", "packet": packet_index,
                    "call": "decision", **transient_retry})
                shutil.rmtree(stage, ignore_errors=True)
                stage.mkdir(parents=True, exist_ok=True)
                model_failures.backoff()
                outcome = invocation.write_session(spec)
                outcomes.append(outcome)
                result.calls += 1
            duration = float(time.monotonic() - started)
            if not outcome.ok:
                result.failed_calls += 1
            turns = getattr(outcome, "turns", None)
            attempt = {"kind": "decision", "turns": turns,
                "failure": outcome.failure, "duration_secs": duration,
                **model_failures.failure_fields(outcome),
                **({"transient_retry": transient_retry} if transient_retry else {}),
                **job_days.models(model, outcome),
                **_attempt_usage(outcome),
                **_attempt_transcript(outcome),
                # U3a data points: what the brief carried, and how much
                # the steward still read for itself.
                "brief": brief_stats,
                "reads": steward_inputs.tool_reads(outcome, home)}
            packet_record.setdefault("attempts", []).append(attempt)
            packet_record["duration_secs"] = duration
            # A session that ended normally is judged on the files it
            # wrote, never on its turn count. The clause that used to
            # sit here (`turns >= max_turns`) compared two different
            # counters: `turns` is Claude Code's `num_turns`, roughly
            # one per tool result, while the limit handed to Claude
            # Code stops on model responses. The 2026-09-19 dry run
            # lost all 29 decided lessons to it: three sessions of
            # 61/51/58 responses, none stopped by the limit of 80,
            # each reporting 104/117/115 and each thrown away. A
            # session Claude Code really stopped at the limit arrives
            # here already failed (`error_max_turns`), with the reason
            # Claude Code gave.
            if not outcome.ok:
                stopped_at_limit = (
                    getattr(outcome, "result_subtype", None) == "error_max_turns"
                )
                bound = "turns" if stopped_at_limit else outcome.failure or "invocation"
                # A23: the message the transport actually returned, not
                # just its kind. `exit` alone is what made the
                # 2026-09-14 outage unreadable from the ledger.
                detail = _failure_detail(outcome.detail)
                classified = model_failures.failure_fields(outcome)
                if classified.get("failure_class") == "environment":
                    # 2026-09-27 (fail-state audit finding 4): the model
                    # or the installed Claude Code cannot run the call at
                    # all (a version, auth or not-found failure). That
                    # is a HOLD, not an attempt: the count goes back to
                    # what it was, the lessons stay open, the user is
                    # told once per distinct cause, and no later packet
                    # of this run is tried -- each would fail the same.
                    cause = _failure_detail(model_failures.hold_cause(outcome)) or bound
                    previous_cause = model_failures.last_hold_cause(journal_path(home))
                    held_fields = {
                        "attempts": packet_record.get("attempts") or [],
                        "phase": "unfinished", "failure": bound, "detail": detail,
                        "duration": duration, "dispositions": {},
                    }
                    if dry_run:
                        _record_failure(manifest, packet_index, **held_fields)
                    else:
                        _update_manifest(
                            home, run_id, reason=f"packet {packet_index} held: environment",
                            update=lambda current: (
                                _record_failure(current, packet_index, **held_fields),
                                current["packets"][packet_index - 1].update(
                                    attempt_count=attempts_made, **classified,
                                ),
                            ),
                        )
                    _journal(home, {"ts": chrono.now_iso(), "run_id": run_id,
                        "status": model_failures.HELD_ENVIRONMENT, "packet": packet_index,
                        "cause": cause, **classified})
                    result.held = cause
                    if not dry_run and cause != previous_cause:
                        _notify_environment_hold(home, run_id, cause)
                    break
                bound_dispositions = {
                    row["record"]: {
                        "state": "unfinished", "input_version": row["version"],
                        "reason": bound,
                    }
                    for row in open_inputs
                }
                failure_fields = {
                    "attempts": packet_record.get("attempts") or [],
                    "phase": "unfinished", "failure": bound, "detail": detail,
                    "duration": duration, "dispositions": bound_dispositions,
                    # 2026-09-27: what kind of failure, and the API's tag.
                    "classified": classified,
                }
                if dry_run:
                    _record_failure(manifest, packet_index, **failure_fields)
                else:
                    # A2: ONE update over the record read from HEAD,
                    # changing named fields. The publish this replaces
                    # wrote the whole pre-invocation copy back, erasing
                    # the `last_attempt_at` the attempt-start just
                    # committed — the scheduler then saw "due now" on
                    # every 60-second tick, forever, making zero calls.
                    _update_manifest(
                        home, run_id, reason=f"packet {packet_index} {bound}",
                        update=lambda current: _record_failure(
                            current, packet_index, **failure_fields
                        ),
                    )
                continue
            # One repair turn per attempt (S-68 ruling 1), spent on
            # whichever comes first: a stage file that fails its format
            # check, or -- only when the format passed on the first try
            # -- S-71 §5's lines the ledger would refuse as written that
            # are the model's to fix. Ledger refusals left after the
            # repair never fail the stage: they flow to apply time.
            second_error: ValueError | None = None
            repair_message: str | None = None
            #: 2026-09-27 (audit finding 2): the first pass, kept when it
            #: validated, so a failed or worse repair turn can never
            #: throw away a packet whose first output was usable.
            first_pass = _first_pass_path(home, run_id, packet_index)
            shutil.rmtree(first_pass, ignore_errors=True)
            first_flags: list[str] = []
            selected_status: dict[str, object] = {
                str(row["record"]): row.get("record_status")
                for row in open_inputs
            }
            # 2026-09-27 (audit finding 3): judged pair by pair. An
            # undeclared file is moved to this quarantine directory, a
            # pair that fails is left out on its own, and only what is
            # not a pair (or no valid pair at all) fails the stage.
            quarantine = _quarantine_dir(home, run_id, packet_index, attempt_no)
            check: _StageCheck | None = None
            #: every file any of this attempt's checks quarantined -- the
            #: first pass's too, when a repair turn followed it.
            quarantined_all: list[str] = []
            try:
                check = _check_stage(stage, open_records, quarantine, home, open_by_record)
                quarantined_all.extend(check.quarantined)
            except ValueError as first_error:
                if packet_record.get("repair_remaining", 0) <= 0:
                    second_error = first_error
                else:
                    # The case writer's own rules ride along
                    # (2026-09-26), so one turn can fix both.
                    repair_message = "\n\n".join(filter(None, [
                        str(first_error), _case_rule_message(stage),
                    ]))
            else:
                if packet_record.get("repair_remaining", 0) > 0:
                    repair_message = _stage_repair_message(
                        home, stage, check, selected_status,
                        predecessors=packet_record.get("predecessors") or {},
                    )
                    if repair_message is not None:
                        first_flags = _flag_lines(repair_message)
                        shutil.copytree(stage, first_pass)
            if repair_message is not None:
                packet_record["repair_remaining"] = 0
                if not dry_run:
                    _update_manifest(home, run_id, reason=f"packet {packet_index} repair allowance", update=lambda current: current["packets"][packet_index - 1].update(repair_remaining=0))
                repair_started = time.monotonic()
                fsops.atomic_write(shared_brief, prompt.shared, fsync=True)
                repair = invocation.write_session(_repair_spec(spec, repair_message))
                outcomes.append(repair)
                result.calls += 1
                # 2026-09-27 (fail-state audit finding 4): one retry of
                # a transient failure here too; the repair works on the
                # files in place, so the stage is left as it is.
                repair_retry: dict | None = None
                if model_failures.should_retry(repair):
                    result.failed_calls += 1
                    repair_retry = {"failure": repair.failure,
                        "detail": _failure_detail(repair.detail),
                        **model_failures.failure_fields(repair),
                        **job_days.models(model, repair),
                        **_attempt_transcript(repair)}
                    _journal(home, {"ts": chrono.now_iso(), "run_id": run_id,
                        "status": "transient-retry", "packet": packet_index,
                        "call": "repair", **repair_retry})
                    model_failures.backoff()
                    repair = invocation.write_session(_repair_spec(spec, repair_message))
                    outcomes.append(repair)
                    result.calls += 1
                if not repair.ok:
                    result.failed_calls += 1
                packet_record["attempts"].append({"kind": "repair", "failure": repair.failure,
                    "duration_secs": float(time.monotonic() - repair_started),
                    **model_failures.failure_fields(repair),
                    **({"transient_retry": repair_retry} if repair_retry else {}),
                    **job_days.models(model, repair),
                    **_attempt_usage(repair),
                    **_attempt_transcript(repair),
                    "reads": steward_inputs.tool_reads(repair, home)})
                try:
                    if not repair.ok:
                        raise ValueError(repair.detail or repair.failure or "repair invocation failed")
                    check = _check_stage(stage, open_records, quarantine, home, open_by_record)
                    quarantined_all.extend(check.quarantined)
                except ValueError as exc:
                    second_error = exc
                if first_pass.is_dir():
                    # 2026-09-27 (audit finding 2): the first pass
                    # validated. A repair call that failed, a stage it
                    # left invalid, or one it left flagging more (or a
                    # file the first pass had clean) is undone: the
                    # first pass is put back and goes ahead, and only
                    # what it still flags is refused, case by case, at
                    # apply time -- the lessons it decided validly are
                    # not held back to another attempt.
                    worse = second_error is not None
                    why = str(second_error) if second_error is not None else None
                    if not worse:
                        assert check is not None
                        after = _flag_lines(_stage_repair_message(
                            home, stage, check, selected_status,
                            predecessors=packet_record.get("predecessors") or {},
                        ))
                        worse = _repair_made_worse(first_flags, after)
                        if worse:
                            why = (
                                "the repair turn left more flagged than the first pass: "
                                + ", ".join(sorted(
                                    {_flag_key(line) for line in after}
                                    - {_flag_key(line) for line in first_flags}
                                ) or ["more lines"])
                            )
                    if worse:
                        shutil.rmtree(stage, ignore_errors=True)
                        shutil.copytree(first_pass, stage)
                        second_error = None
                        try:
                            check = _check_stage(stage, open_records, quarantine, home, open_by_record)
                            quarantined_all.extend(check.quarantined)
                        except ValueError as exc:  # it passed before; never expected
                            second_error = exc
                        packet_record["attempts"][-1]["restored_first_pass"] = True
                        _journal(home, {"ts": chrono.now_iso(), "run_id": run_id,
                            "status": "repair-undone", "packet": packet_index,
                            "reason": _failure_detail(why)})
                    shutil.rmtree(first_pass, ignore_errors=True)
            if second_error is not None:
                if quarantined_all:
                    _journal(home, {"ts": chrono.now_iso(), "run_id": run_id,
                        "status": "stage-quarantined", "packet": packet_index,
                        "undeclared": list(dict.fromkeys(quarantined_all)),
                        "dir": str(quarantine)})
                schema_dispositions = {
                    row["record"]: {
                        "state": "unfinished", "input_version": row["version"],
                        "reason": "schema-repair",
                    }
                    for row in open_inputs
                }
                schema_fields = {
                    "attempts": packet_record.get("attempts") or [],
                    "phase": "unfinished", "failure": "schema-repair",
                    "detail": _failure_detail(second_error), "duration": duration,
                    "dispositions": schema_dispositions,
                    "error": str(second_error),
                }
                if dry_run:
                    _record_failure(manifest, packet_index, **schema_fields)
                else:
                    # A2, latent site: named fields over HEAD. The
                    # splat it replaces wrote a whole local packet
                    # copy back, the same shape as the failure above.
                    _update_manifest(
                        home, run_id,
                        reason=f"packet {packet_index} schema unfinished",
                        update=lambda current: _record_failure(
                            current, packet_index, **schema_fields
                        ),
                    )
                continue
            assert check is not None
            # 2026-09-27 (audit finding 3): a pair that still fails is
            # moved out of the stage, so only the pairs that passed are
            # prepared; the lessons no passing pair covers stay open.
            set_aside = _set_aside_pairs(stage, check, quarantine)
            if quarantined_all or set_aside:
                _journal(home, {"ts": chrono.now_iso(), "run_id": run_id,
                    "status": "stage-quarantined", "packet": packet_index,
                    "undeclared": list(dict.fromkeys(quarantined_all)), "pairs": set_aside,
                    "problems": {stem: _failure_detail(problem)
                                 for stem, problem in sorted(check.problems.items())},
                    "uncovered": check.uncovered, "dir": str(quarantine)})
            uncovered_rows = {
                row["record"]: {
                    "state": "unfinished", "input_version": row["version"],
                    "reason": _NOT_COVERED,
                }
                for row in open_inputs if row["record"] in check.uncovered
            } | not_read
            if dry_run:
                packet_record.setdefault("dispositions", {}).update(uncovered_rows)
                packet_record["phase"] = "complete"
                continue
            manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
            manifest_packet = manifest["packets"][packet_index - 1]
            manifest_packet.update(
                attempts=list(packet_record.get("attempts") or []),
                repair_remaining=packet_record.get("repair_remaining", 1),
                duration_secs=packet_record.get("duration_secs"),
            )
            manifest_packet.setdefault("dispositions", {}).update(uncovered_rows)
            if questions_read is not None:
                # Gate r2 finding 1: the questions this prompt listed are
                # read once the session's recipe is prepared, never at
                # an attempt that assembled no prompt.
                manifest_packet["workspace_questions_read"] = sorted(
                    set(manifest_packet.get("workspace_questions_read") or [])
                    | set(questions_read)
                )
            # A secret-scan hit refuses only the case or operation it is
            # in (`_prepared_recipe`); the rest of the packet proceeds.
            _prepared_recipe(home, stage, manifest, manifest_packet)
            _publish_manifest(home, manifest, reason=f"packet {packet_index} prepared recipe")
        if dry_run:
            continue
        packet_decided, packet_refused, packet_halt, packet_parked = _apply_packet(
            home, run_id, packet_index
        )
        result.decided.extend(packet_decided)
        result.refused += packet_refused
        parked_now.extend(packet_parked)
        if packet_halt is not None:
            halt_code = packet_halt
            break
        maintenance_refused, maintenance_halt = _maintain_manifest(home, run_id, packet_index)
        result.refused += maintenance_refused
        if maintenance_halt:
            halt_code = gitops.EXIT_GIT_FAILED
            break
        # A20/A21 + S-68's PROGRESS guard, in one committed update.
        # `complete` is stamped ONLY when every input has a terminal
        # disposition, every case recipe is finished and every
        # maintenance operation is settled; anything less and the next
        # run re-drives this packet (the receipt write is idempotent by
        # `(sheet_sha, item)` key). An attempt that moved nothing is
        # recorded as `no-progress` so the generic guard still reaches
        # the cap on a trap nobody thought of.
        current_manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
        # S-81 (gate S1c D4): a lesson parked during this attempt -- the
        # model, obeying the hold, wrote no case for it -- leaves the
        # inputs now, so the attempt can finish rather than come back.
        if _drop_held_inputs(home, current_manifest, packet_index, dry_run=False):
            current_manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
        terminal = _packet_units_terminal(
            current_manifest, current_manifest["packets"][packet_index - 1]
        )
        progressed = _made_progress(
            before, _progress_signature(current_manifest, packet_index)
        )
        finished_at = chrono.now_iso()
        _update_manifest(
            home, run_id,
            reason=f"packet {packet_index} "
            + ("complete" if terminal else "attempted" if progressed else "no progress"),
            update=lambda current: _finish_packet_attempt(
                current, packet_index, terminal=terminal, progressed=progressed,
                at=finished_at,
            ),
        )

    if parked_now and not dry_run:
        # Once per run, never once per record, and before anything
        # below can return early: the parked cases already exist.
        _notify_parked_now(home, run_id, parked_now)

    if not dry_run:
        # Ruling 2, retried not raised: a close-out that cannot write
        # increments nothing and is picked up by the next run, so a
        # wedged ledger never turns into a lost run. It runs even after
        # a halt, because a packet that halts identically every time is
        # precisely the shape that must still reach the cap.
        try:
            _close_out_exhausted(home, run_id, attempt_cap)
        except Exception as exc:  # noqa: BLE001 -- retried by the next run
            # ...but "retried with no count" means NOTHING caps it, so a
            # deterministic failure would repeat for ever with only a
            # git-ignored journal line to show for it. The user hears
            # about it once per distinct cause, and the run says so.
            result.close_out_error = _short_cause(exc)
            waiting = _records_waiting_for_close_out(home, run_id, attempt_cap)
            _journal(home, {"ts": chrono.now_iso(), "run_id": run_id,
                "status": "close-out-failed", "error": result.close_out_error,
                "waiting": waiting})
            if _read_close_out_hold(home) != result.close_out_error:
                _notify_close_out_failure(
                    home, run_id, waiting, result.close_out_error
                )
                _write_close_out_hold(home, result.close_out_error)
        else:
            _write_close_out_hold(home, None)

    if dry_run:
        run_record = dict(manifest)
        run_record["packets"] = manifest["packets"]
        run_record["status"] = "dry-run"
        run_record["coverage"] = _coverage_empty()
        run_record["NOT_REPO_TRUTH"] = {"value": True, "disposition": "dry-run cache projection only"}
        _write_json(run_dir / "run.json", run_record)
        # 2026-09-26: a rehearsal leaves a journal row too, marked so no
        # reader takes it for a real run. `dry-run` is a hold status, so
        # serve's cooldown never reads it as an attempt.
        _journal(home, {"ts": chrono.now_iso(), "run_id": run_id, "status": "dry-run",
            "dry_run": True, "calls": result.calls, "failed_calls": result.failed_calls,
            "abandoned": result.abandoned})
        return result

    manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
    # 2026-09-27 (fail-state audit finding 8): the finalization commits
    # the run record only; a stray path elsewhere was noted, not a halt.
    dirty = _dirty_among(home, [execution_evidence.manifest_path(home, run_id)])
    if dirty:
        result.status = "partial"
        result.unfinished = [
            row["record"] for packet in manifest["packets"]
            for row in packet["inputs"]
            if row["record"] not in packet.get("dispositions", {})
            or packet["dispositions"][row["record"]].get("state") == "unfinished"
        ]
        _project_manifest(home, manifest)
        _journal(home, {"ts": chrono.now_iso(), "run_id": run_id, "status": "dirty-refused",
            "paths": dirty, "unfinished": result.unfinished})
        return result
    dispositions = [value for packet in manifest["packets"] for value in packet.get("dispositions", {}).values()]
    applied_ids = [rid for packet in manifest["packets"] for rid, value in packet.get("dispositions", {}).items() if value.get("state") == "applied"]
    result.decided = list(dict.fromkeys(applied_ids))
    result.unfinished = [
        row["record"] for packet in manifest["packets"] for row in packet["inputs"]
        if row["record"] not in packet.get("dispositions", {})
        or packet["dispositions"][row["record"]].get("state") == "unfinished"
    ]
    # Gate S1c nit: a refused note for the overseer is fact-finding that
    # did not land -- journaled and kept on the run record, but not a
    # refusal of the run's work, so it never makes a run `partial` on
    # its own. (This recount, from the committed run record, is what
    # the run reports; the per-packet tally above is overwritten here.)
    maintenance_refused_total = sum(
        1 for packet in manifest["packets"] for op in packet.get("maintenance", [])
        if op.get("state") == "refused" and op.get("kind") != "note"
    )
    # A lesson sent back (S-71 `returned`) is a line the ledger refused:
    # counted here, so a run that decided nothing and sent a lesson back
    # never reports "applied, 0 refused" and exits 0 (FW-85).
    result.refused = sum(
        1 for value in dispositions if value.get("state") in {"refused", "returned"}
    ) + maintenance_refused_total
    result.abandoned = list(dict.fromkeys(
        rid for packet in manifest["packets"]
        for rid, value in packet.get("dispositions", {}).items()
        if value.get("state") == "abandoned"
    ))
    # A close-out can abandon a packet whose every INPUT was already
    # disposed, because a case recipe or a maintenance operation was not
    # terminal. That packet is stamped `abandoned` with zero abandoned
    # records, so `result.abandoned` stays empty and the run used to
    # report `applied` and exit 0 over the dropped unit.
    result.abandoned_units = list(dict.fromkeys(
        unit for packet in manifest["packets"]
        for unit in packet.get("abandoned_units") or []
    ))
    coverage = _coverage_empty()
    for recipe in manifest.get("cases", {}).values():
        case_data = YAML(typ="safe").load(recipe["case"])
        if isinstance(case_data, dict):
            key = f"{case_data.get('outcome')}:{_scope_bucket(case_data.get('scope'))}"
            if key in coverage:
                coverage[key] += 1
    result.coverage = coverage
    has_applied = bool(result.decided)
    # A close-out the runner could not write is unfinished business by
    # definition, and must never let the run report success: FW-85's
    # whole point is that automation reads the code, not the prose.
    has_unfinished = (
        bool(result.unfinished)
        or halt_code is not None
        or result.close_out_error is not None
    )
    # A run that closed lessons out never reports success: `refused` (or
    # `partial` beside applied work) is FW-85's "an actual failure", and
    # the text line below names the count so it can never again read
    # "0 decided, 0 refused, 0 unfinished" beside a non-zero exit.
    has_refused = (
        result.refused > 0
        or bool(result.abandoned)
        or bool(result.abandoned_units)
    )
    if halt_code == gitops.EXIT_GIT_FAILED:
        result.status = "partial" if has_applied else "stopped"
    elif has_unfinished or (has_applied and has_refused):
        result.status = "partial"
    elif has_refused:
        result.status = "refused"
    else:
        result.status = "applied"
    complete = not has_unfinished and all(
        packet.get("phase") in _TERMINAL_PACKET_PHASES for packet in manifest["packets"]
    )
    finished = chrono.now_iso()
    if halt_code == gitops.EXIT_GIT_FAILED:
        _project_manifest(home, manifest)
        _journal(home, {"ts": finished, "run_id": run_id, "status": result.status,
            "stopped": True, "decided": len(result.decided), "unfinished": result.unfinished,
            **job_days.models(model, *outcomes)})
        return result
    _update_manifest(home, run_id, reason="run complete" if complete else "run partial", update=lambda current: current.update(
        status="complete" if complete else "unfinished", outcome=result.status,
        completed_at=finished if complete else None, coverage=coverage,
        decided=result.decided, refused=result.refused, unfinished=result.unfinished,
    ))
    manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
    _project_manifest(home, manifest)
    result.ledger_held = _ledger_held_lines(manifest)
    if complete:
        fsops.atomic_write(steward_dir(home) / "steward.last-run", finished + "\n", fsync=True)
    _journal(
        home,
        {
            "ts": finished,
            "run_id": run_id,
            "status": result.status,
            "calls": result.calls,
            "failed_calls": result.failed_calls,
            "decided": len(result.decided),
            "refused": result.refused,
            "unfinished": result.unfinished,
            "abandoned": result.abandoned,
            "abandoned_units": result.abandoned_units,
            "close_out_error": result.close_out_error,
            "coverage": result.coverage,
            **job_days.models(model, *outcomes),
            **({"held": result.held} if result.held else {}),
            **({"ledger_held": result.ledger_held} if result.ledger_held else {}),
        },
    )
    # Ruling 2's notification, ONCE per closed-out run and never once
    # per record: a run transitions to `complete` exactly once and is
    # never re-driven afterwards, so this is that one moment. A close-out
    # that abandoned only NON-record units is told too — it is still work
    # the runner gave up on, and it was previously silent.
    # A lesson parked at once (S-71) was told about when it was parked,
    # with its own sentence; this one is the attempt cap's.
    capped = [
        rid for rid in result.abandoned
        if not any(
            _is_park_now_row((packet.get("dispositions") or {}).get(rid))
            for packet in manifest["packets"]
        )
    ]
    if complete and (capped or result.abandoned_units):
        _notify_abandoned(
            home, run_id, manifest, capped, result.abandoned_units
        )
    return result

