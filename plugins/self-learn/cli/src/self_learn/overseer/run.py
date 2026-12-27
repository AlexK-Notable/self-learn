"""O-3 — the weekly two-invocation overseer runner.

The model can read and write only its own workspace (:func:`workspace_dir`).  This module
validates that stage and owns every ledger write through the existing case,
batch, observation, intent, and git seams.

Before applying phase B, it commits U14's execution manifest.  Restarts
discover that Git-owned recipe before phase A, reconstruct proven prefixes,
and continue the immutable sheets under their reserved successor case ids.

The O-3b user-model delta leg mirrors the steward's per-operation manifest
checkpointing and delegates every actual entry mutation to ``user_model``.
An examine-only run spools no telemetry of its own; every applied sheet uses
``batch.run``'s existing mutating epilogue.
"""

from __future__ import annotations

import copy
import json
import hashlib
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
import uuid
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from typing import Any, cast

from ruamel.yaml import YAML, YAMLError

from ..portrait import view as portrait_view
from .. import always_loaded, attribution, batch, cases, conditions, config, execution_evidence, gitops, intents, invocation, model_failures, provider, scan, settings, skill_writer, statements, usage, user_model, verbs, worker
from .. import effects as effects_mod
from .. import prompt_platform
from .. import hosts as hosts_mod
from .. import job_days
from .. import domain, ledger_ops
from .. import notices as project_notices
from .. import report as report_mod
from .. import report_impacts, report_titles
from ..ledger import discover_buckets, resolve_home
from ..ledger_ops import DEFAULT_DEFER_DAYS
from ..primitives import chrono, fsops, locks, names, procs
from ..records import Record, build_covered_by
from . import discovery as discovery_mod, formats, health, notify, population as population_mod, skills as skills_mod
from . import conversation
from .conversation import _PROPOSITION_RE

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_STOPPED = gitops.EXIT_GIT_FAILED
EXIT_PARTIAL = 8
#: How an overseer session's prompt begins: both phase prompts below start
#: with it. `miner.SELF_PROMPT_HEADERS` carries it, so the nightly miner never
#: reads the overseer's own sessions (2026-10-06).
#: `tests/test_miner_self_sessions.py` builds both real prompts and checks it.
SESSION_OPENINGS = ("You are the self-learn overseer",)
_REPORT_SECTIONS = (
    "Examined",
    "Decided in the user's stead",
    "Hooks",
    "User model",
    "Catalogue health",
    "Questions for you",
    "Refused / could not do",
)
#: S-105 (hand-maintenance cures, lane C): the eighth heading. It is
#: OPTIONAL in the model's report (a report without it is still valid, so a
#: model that forgets it costs nothing) and, when present, sits directly
#: after "Catalogue health". The runner adds it to the published report when
#: the week's census was staged (:func:`_finalize_model_report`), so a hand
#: step never goes unlisted because the model skipped the section.
HAND_STEPS_SECTION = "Hand steps this week"
_HAND_STEPS_AFTER = "Catalogue health"
_REPORT_SECTIONS_WITH_HAND_STEPS = (
    *_REPORT_SECTIONS[: _REPORT_SECTIONS.index(_HAND_STEPS_AFTER) + 1],
    HAND_STEPS_SECTION,
    *_REPORT_SECTIONS[_REPORT_SECTIONS.index(_HAND_STEPS_AFTER) + 1 :],
)
#: Humane UI lane 5 (S-140, proposal §7a): an OPTIONAL first
#: heading, three to five plain sentences written in the same phase B call
#: (no extra model call). A report without it is still valid, exactly like
#: the hand-steps heading, so a model that forgets it costs nothing and
#: older reports still read; when present it must come first. The UI lifts
#: it into the report's "In short" box.
IN_SHORT_SECTION = "In short"


def _heading_orders() -> tuple[list[str], ...]:
    """Every heading order a model report may have: the seven required
    headings, with or without the hand-steps heading, each with or without
    the "In short" heading first."""
    bases: tuple[list[str], ...] = (list(_REPORT_SECTIONS), list(_REPORT_SECTIONS_WITH_HAND_STEPS))
    return (*bases, *([IN_SHORT_SECTION, *base] for base in bases))


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
#: 2026-09-24: the report's length is GUIDANCE, not a refusal (the user
#: asked "do we need a size limit at all?"; the orchestrator answered no).
#: A model report longer than this is kept whole and the runner says so.
_REPORT_LINE_GUIDE = 60
#: A `kind: ask` question's id (2026-09-24).
_ASK_ID_RE = re.compile(r"^q-[a-z0-9][a-z0-9-]{1,62}$")
_CASE_ID_RE = re.compile(r"^case-[0-9a-f]{8}$")
#: 2026-09-28: the closed sets and required fields the runner enforces on
#: model-written files, named once so the validators below and the
#: workspace's `formats/` folder (`overseer/formats.py`) read the same
#: values and cannot drift apart.
INITIAL_VIEW_KEYS = ("id", "what_i_would_do", "why", "what_evidence_decides_it", "confidence")
INITIAL_CONFIDENCE = ("clear", "close-call")
FINDING_KEYS = ("case", "kind", "text", "ref", "holds", "acted_on")
FINDING_KINDS = ("examined", "dependency-moved")
#: S-106 (hand-maintenance cures, lane D): the optional phase B file
#: of one-line project notices, and the phase B input listing the projects a
#: notice may name. Neither is in `REQUIRED_OUTPUT_FILES`: a run with no
#: notices.yaml is complete.
NOTICES_FILE = "notices.yaml"
PROJECTS_FILE = "projects.yaml"
NOTICE_KEYS = ("project", "text", "case")
#: S-112 (decision 5, interventions L5): the optional phase B file
#: listing projects self-learn registers itself, in PLAIN mode only. `mode`
#: is accepted only so a request for git mode is refused by name.
HOSTS_FILE = "hosts.yaml"
REGISTRATION_KEYS = ("path", "case", "why", "mode")
REGISTRATION_WHY_MAX = 200
#: S-117 (decision 4 of the 2026-10-31b round): an ask is the
#: only question kind. A `kind: reading` entry (confirm or correct one of the
#: overseer's readings of the user) is dropped and named: a reading is
#: evidence the overseer acts on, shown in the report's User model section.
QUESTION_KINDS = ("ask",)
#: The keys a staged ask may carry. `default` is required unless the ask is
#: about the user's system (`system: true`) or carries `register`: those
#: take no default of their own, and the runner writes the fixed
#: change-nothing default (`conversation.SYSTEM_DEFAULT` / `REGISTER_DEFAULT`).
#: S-122 (attention design r2.1 §3.8, §4.5): `needs`,
#: `because`, `options`, `recommend`, `plan`, `look_at` and `statements`.
#: `asked_at` is the runner's, never the model's.
ASK_KEYS = (
    "id", "kind", "cases", "text", "why", "default", "system", "register",
    "needs", "because", "options", "recommend", "plan", "look_at", "statements",
)
#: An option's keys, and its id's shape (§3.8).
OPTION_KEYS = ("id", "label", "effect", "confirm", "note")
_OPTION_ID_RE = re.compile(r"^opt-[a-z0-9][a-z0-9-]{0,40}$")
OPTIONS_MIN, OPTIONS_MAX = 2, 4
#: A plan's keys as the model writes them (`sudo` is derived, never read).
PLAN_MODEL_KEYS = ("summary", "cwd", "checks", "steps", "files")
#: The top-level key of questions.yaml that withdraws a moot ask or a stale
#: approval (§3.8): `withdraw: [{id, why}]`.
WITHDRAW_KEYS = ("id", "why")
#: The backstop of §1.3: a new ask with the same `because` and the same set
#: of cases as one withdrawn this many days ago or fewer is dropped.
WITHDRAWN_BACKSTOP_DAYS = 90
#: An approval not carried out after this many days joins the weekly
#: re-judgement as `kind: approved` (§3.4.7, "Stale approvals").
STALE_APPROVAL_DAYS = 7
#: How long a done approval's ask stays in the index, so the inbox can still
#: show the decided "done" item it derives from it (attention's window).
DONE_APPROVAL_KEEP_DAYS = 30
#: The phase B input listing what is open (§3.8, "Relevance re-judgement").
OPEN_ASKS_FILE = "open-asks.yaml"
#: The runner's one line in the report's User model section: no reading is
#: put to the user as a question, so the report says how to correct one.
#: S-122 (§3.8): the inbox first, and a relaying agent
#: records the person's words as `--recorded-by agent` (an agent's shell
#: may not record as human, §3.9), never `human`.
READING_CORRECTION_LINE = (
    "None of these readings is asked about. To correct one, open it in your inbox (the "
    "tray icon), or tell any session in your own words; it records them with "
    "`self-learn statement add --verbatim \"<your words>\" --ref transcript:<session>#L<line> "
    "--recorded-by agent --answers-kind proposition --answers-ref <um-id>@r<revision>`, "
    "and the next overseer run acts on them."
)
#: S-253: the model of the user as a person reads it, beside user-model.yaml.
HOW_THEY_DECIDE = "how-they-decide.md"
REQUIRED_OUTPUT_FILES = ("report.md", "findings.yaml", "questions.yaml", "user-model-delta.yaml")
MAINTENANCE_CASE_FIELDS = ("kind", "trigger", "outcome", "records", "scope", "question", "evidence", "decision")
SUCCESSOR_CASE_FIELDS = (*MAINTENANCE_CASE_FIELDS, "supersedes")
#: The overseer's own journal (2026-09-24, the user's words: "a journal of
#: sorts the overseer could uuse as a kind of scratch bucket"). One stage
#: file for the whole run, both phases; committed with every commit the
#: run makes after its first model call. Not the cache JSONL run journal
#: (`journal_path`/`_journal`), which is the runner's own and which
#: `serve` reads for its cooldown.
MODEL_JOURNAL_NAME = "journal.md"
#: Stage files the whole-stage secret scan leaves to their own handling:
#: a secret in the journal commits a stub, and a secret in one question
#: drops that question -- neither may refuse the run.
_OWN_SCAN_STAGE_FILES = frozenset({MODEL_JOURNAL_NAME, "questions.yaml", "skill-request-decisions.yaml"})
_LEGACY_RETIRE_ALIAS = "grad" + "uate"

#: 02-schema §3a: `failure_detail` is at most 2,000 characters, truncated
#: with a trailing ellipsis, and secret-scanned on write.  Same literals and
#: same semantics as the steward's (`steward.py`), deliberately: S-68 asks
#: for one vocabulary across both runners, not a second one.
_FAILURE_DETAIL_MAX = 2000
_REDACTED_DETAIL = "<redacted: secret-scan>"
_NO_PROGRESS_DETAIL = (
    "the attempt ran and moved no sheet item, maintenance operation or "
    "recipe of this run toward a terminal value"
)
#: A committed disposition nothing will re-drive.  `refused` is a judgment on
#: the merits (ruling 1); `applied` / `already-applied` landed.  `stopped`
#: (rc 5/6/7) and `not-attempted` are deliberately NOT here — those are the
#: retryable states A4 exists for.
_TERMINAL_ITEM_STATES = frozenset({"applied", "already-applied", "refused"})
#: S-71 §7: the refusal kinds a resumed run dispatches again -- the ONE
#: definition the steward retries too (`batch.RETRIED_REFUSAL_KINDS`,
#: 2026-09-26, N14). Every other kind, and a row with no kind, is final.
_RETRIED_REFUSAL_KINDS = batch.RETRIED_REFUSAL_KINDS
#: 02-schema §3a: "A ledger stop keeps riding the run record's own numeric
#: halt code (5, 6, 7, 8); a code is never folded into this field." These are
#: the codes that ride `halt_code`; `failure` never carries one, and never
#: carries a literal outside §3a's closed set either.
_LEDGER_HALT_CODES = frozenset({3, 4, 5, 6, 7, 8})


def _failure_detail(text: object) -> str | None:
    """The message the transport or the validator actually returned.

    02-schema §3a: bounded at :data:`_FAILURE_DETAIL_MAX`, secret-scanned on
    write, and a scan hit REDACTS rather than suppresses — a trace is never
    suppressed by its own content, because a failure whose reason lives only
    in the git-ignored cache journal is the state this field exists to end.
    Newlines are folded to spaces so one committed field stays one readable
    line, and a leading ``#`` is stripped so the note can never present a
    heading-shaped line.
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    if scan.scan(raw):
        return _REDACTED_DETAIL
    flat = " ".join(raw.split()).lstrip("#").strip()
    if not flat:
        return None
    if len(flat) > _FAILURE_DETAIL_MAX:
        return flat[: _FAILURE_DETAIL_MAX - 1] + "…"
    return flat


#: S-66: "About 50 model calls per run is a runaway guard, not a ration."
#: A run makes exactly this many: phase A, phase S (skill discovery, SK4,
#: S-107), then phase B -- one fewer with
#: `overseer.skill_discovery` off (:func:`_model_calls_per_run`). A resumed
#: run makes none. `overseer.max_model_calls` is compared with that count.
#: (2 before SK4.)
_MODEL_CALLS_PER_RUN = 3


def _model_calls_per_run(discovery_on: bool) -> int:
    """The model calls a run makes: three, or two with discovery off."""
    return _MODEL_CALLS_PER_RUN if discovery_on else _MODEL_CALLS_PER_RUN - 1


def _reported_turns(outcome: Any) -> int | None:
    """The session's own `num_turns`, for the journal only -- never the
    runaway guard's count.

    Claude Code advances `num_turns` once per tool result (measured
    2026-09-19; revision log 2026-09-20), so it counts files read, not model
    calls. The guard used to compare it with `overseer.max_model_calls`: the
    first real overseer run (2026-09-24, run 70938b8e) read its 46 blind
    cases in eight model responses, reported 53, and was discarded as a
    runaway before phase B. A session Claude Code itself stops at its turn
    limit arrives as a failed call instead (:func:`_failure_kind`)."""
    value = getattr(outcome, "turns", None)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _failure_kind(outcome: Any) -> str:
    """A failed call's kind: `turns` when Claude Code stopped the session at
    its own turn limit and said so (result subtype `error_max_turns`, the
    steward's rule since 2026-09-20), else the transport's own kind."""
    if getattr(outcome, "result_subtype", None) == "error_max_turns":
        return "turns"
    return getattr(outcome, "failure", None) or "invocation"


#: 2026-09-24, the user's words: "user initiated runs don't count toward
#: the weekly limit." `self-learn overseer run` is a MANUAL run; `serve`'s
#: scheduled job is not. A manual run adds nothing to the week's attempt
#: count, is never held by a done or closed week, and never closes a week.
TRIGGER_MANUAL = "manual"
TRIGGER_SCHEDULED = "scheduled"


def _counts_as_week_review(trigger: str | None) -> bool:
    """THE decision point for whether a COMPLETED run is the week's review.

    The user chose (2026-09-24, selecting "No, Sunday still runs" from the
    options the orchestrator offered): a manual run that completes does
    NOT count -- the scheduled run still happens that week. So a manual
    completion leaves coverage's `last_run_at` and the cache
    `overseer.last-run` marker where they were, and `week_done` skips a
    completed run record whose `trigger` is manual. A record with no
    `trigger` predates the distinction and counts, as before."""
    return trigger != TRIGGER_MANUAL


@dataclass(frozen=True)
class RunResult:
    status: str
    code: int
    run: str
    model_calls: int = 0
    examined: tuple[str, ...] = ()
    excluded: int = 0
    applied: int = 0
    refused: int = 0
    report: str | None = None
    #: 2026-09-28: the targets the post-run recompile skipped
    #: (``"<target>: <reason>"``), one pass, never retried in the run.
    recompile_skipped: tuple[str, ...] = ()
    #: 2026-09-28 (follow-up 4): the case/sheet pairs (decisions) phase B
    #: staged, and how many of them the runner dropped before the ledger.
    decisions_staged: int = 0
    decisions_dropped: int = 0
    hold_reason: str | None = None

    @property
    def status_text(self) -> str:
        """The status for a person: ``status`` itself, with the decision
        counts when any was dropped -- ``applied (0 of 3; 3 dropped)`` --
        so a run whose every decision was dropped does not read as a plain
        ``applied``. ``status`` stays the machine value."""
        return self.hold_reason or _status_text(self.status, self.decisions_staged, self.decisions_dropped)

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["examined"] = list(self.examined)
        data["recompile_skipped"] = list(self.recompile_skipped)
        data["status_text"] = self.status_text
        return data


def _status_text(status: str, staged: int, dropped: int) -> str:
    if not dropped:
        return status
    return f"{status} ({staged - dropped} of {staged}; {dropped} dropped)"


class OverseerError(Exception):
    """A fail-closed stage or output-contract refusal."""


def journal_path(home: Path | str) -> Path:
    return worker.cache_dir(home) / "overseer.journal"


#: 2026-09-26 (agenda item 25): True while a `--dry-run` is in progress;
#: every journal row written meanwhile is marked `"dry_run": true`, which
#: serve's attempt cooldown skips (the steward's `_DRY_RUN_JOURNAL` twin).
_DRY_RUN_JOURNAL = False

#: 2026-09-28: the ids of the route/rehome/rescope items this run applied
#: or left `unresolved-host` (:func:`verbs.host_result_ids`); `None`
#: outside a run. :func:`run` hands them to one narrowed recompile after
#: `_run` returns -- past the commit lock phase B holds.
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


def _journal(home: Path, entry: dict[str, Any]) -> None:
    """Append one compact JSON object to the cache-only run journal."""
    if _DRY_RUN_JOURNAL:
        entry = {**entry, "dry_run": True}
    path = journal_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, separators=(",", ":"), sort_keys=True) + "\n")
    worker._truncate_oldest(path, worker.LOG_CAP_BYTES)


def read_journal(home: Path | str, *, limit: int = 20) -> list[dict[str, Any]]:
    try:
        lines = journal_path(home).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows: list[dict[str, Any]] = []
    for line in lines[-limit:]:
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            rows.append(value)
    return rows


def status(home: Path | str | None = None) -> dict[str, Any]:
    resolved = Path(home) if home is not None else resolve_home()
    rows = read_journal(resolved)
    coverage = population_mod.load_coverage(resolved / "overseer" / "coverage.yaml")
    return {
        "last": rows[-1] if rows else None,
        "last_run_at": coverage.get("last_run_at"),
        "last_examined_at": coverage.get("last_examined_at"),
    }


def last_run_iso_from_cache(resolved_cache_dir: Path) -> str | None:
    marker = resolved_cache_dir / "overseer" / "overseer.last-run"
    try:
        return marker.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def last_run_iso(home: Path | str | None = None) -> str | None:
    resolved = Path(home) if home is not None else resolve_home()
    cached = last_run_iso_from_cache(worker.cache_dir(resolved))
    if cached is not None:
        return cached
    return cast(str | None, status(resolved).get("last_run_at"))


def _write_last_run_marker(home: Path, value: str) -> None:
    marker = worker.cache_dir(home) / "overseer" / "overseer.last-run"
    marker.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(marker, value.rstrip() + "\n", fsync=False)


def report(home: Path | str | None = None, *, date: str | None = None) -> str:
    resolved = Path(home) if home is not None else resolve_home()
    if date is not None and not _DATE_RE.fullmatch(date):
        raise OverseerError(f"overseer report: malformed date {date!r}; expected YYYY-MM-DD")
    path = resolved / "overseer" / (f"{date}-report.md" if date else "latest-report.md")
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise OverseerError(f"overseer report: cannot read {path.name}: {exc}") from exc


class _YamlParseError(OverseerError):
    """A model-written stage file that is not YAML at all (2026-09-27, run
    c2b9192b: a plain ``text:`` value holding ``": "`` refused the whole
    run). Its message names the file and the parser's position and
    problem, never the model's text; each phase-B caller decides what the
    file's contents cost."""


#: The shared rule (2026-09-28): one helper for the overseer and the
#: steward, in `scan` because it decides what text may be committed.
_yaml_error_text = scan.yaml_error_text


def _yaml_mapping(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        # Unchanged: an undecodable stage file is already refused by the
        # whole-stage secret scan (`_secret_files`) before any parse.
        raise OverseerError(f"{path.name}: cannot read: {type(exc).__name__}") from exc
    try:
        data = YAML(typ="safe").load(text)
    except YAMLError as exc:
        raise _YamlParseError(_yaml_error_text(path.name, exc)) from exc
    if not isinstance(data, dict):
        raise OverseerError(f"{path.name}: expected a mapping")
    return data


def _case_label(value: object) -> str:
    """A model-written case id fit for a committed line: the id itself
    when it has a case id's shape, otherwise nothing (never the model's
    free text)."""
    return f" ({value})" if isinstance(value, str) and cases.CASE_ID_RE.match(value) else ""


def _kept_selection(
    selection: dict[str, Any], available: set[str]
) -> tuple[dict[str, Any], tuple[str, ...], list[str]]:
    """Phase A's selection, entry by entry (2026-09-28, fail-state audit
    finding 9): an entry that is not one string id, carries a key other
    than ``id``, names a case outside this week's population, or repeats
    one is dropped and named (entry number and, when it has a case id's
    shape, the id -- never other text). Before, one such entry refused
    the whole attempt after about nine minutes of phase A. The file's
    own shape (``cases`` not a list, an unknown top-level key) still
    refuses: :func:`population.coverage_update` owns that check, run on
    the kept selection. Returns the kept selection, its ids, the drops."""
    entries = selection.get("cases")
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        raise OverseerError("selection.yaml: cases must be a list")
    allowed = population_mod._SELECTION_CASE_ALLOWED_KEYS  # noqa: SLF001 -- one rule
    kept: list[dict[str, Any]] = []
    ids: list[str] = []
    drops: list[str] = []
    for n, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            drops.append(f"selection.yaml entry {n}: dropped — a case entry needs exactly one string id")
            continue
        case_id = entry["id"]
        label = _case_label(case_id)
        if set(entry) - allowed:
            drops.append(f"selection.yaml entry {n}{label}: dropped — a case entry carries only id")
        elif case_id not in available:
            drops.append(f"selection.yaml entry {n}{label}: dropped — not a case of this week's population")
        elif case_id in ids:
            drops.append(f"selection.yaml entry {n}{label}: dropped — selected twice")
        else:
            kept.append(entry)
            ids.append(case_id)
    cleaned = {**selection, "cases": kept}
    # coverage_update owns the strict top-level unknown-key validation.
    population_mod.coverage_update(None, cleaned, [], [])
    return cleaned, tuple(ids), drops


def _kept_initial_views(
    path: Path, selected: tuple[str, ...]
) -> tuple[dict[str, Any], tuple[str, ...], list[str]]:
    """Phase A's initial views, entry by entry (2026-09-28, fail-state
    audit finding 9): an entry without exactly the view's fields, with an
    empty field, a confidence outside the closed set (``high``), a repeat,
    or a case that was not selected is dropped and named. Phase A's rule
    that every selected case has a recorded initial view is kept by
    DE-SELECTING a selected case left without a valid one (named too), not
    by refusing the attempt. A file that is not a mapping with a ``cases``
    list still refuses. Returns the kept file, the still-selected ids (in
    selection order), the drops."""
    data = _yaml_mapping(path)
    entries = data.get("cases")
    if not isinstance(entries, list):
        raise OverseerError("initial-views.yaml: cases must be a list")
    allowed = set(INITIAL_VIEW_KEYS)
    found: dict[str, dict[str, Any]] = {}
    drops: list[str] = []
    for n, entry in enumerate(entries, start=1):
        label = _case_label(entry.get("id")) if isinstance(entry, dict) else ""
        where = f"initial-views.yaml entry {n}{label}: dropped — "
        if not isinstance(entry, dict) or set(entry) != allowed:
            drops.append(where + f"an entry needs exactly {sorted(allowed)!r}")
        elif not all(isinstance(entry.get(key), str) and entry[key].strip() for key in allowed):
            drops.append(where + "every field must be non-empty text")
        elif entry["confidence"] not in INITIAL_CONFIDENCE:
            drops.append(where + "confidence must be clear or close-call")
        elif entry["id"] in found:
            drops.append(where + "a second view of the same case")
        elif entry["id"] not in selected:
            drops.append(where + "that case was not selected")
        else:
            found[entry["id"]] = entry
    kept = tuple(case_id for case_id in selected if case_id in found)
    for case_id in selected:
        if case_id not in found:
            drops.append(f"{case_id}: de-selected — no valid initial view in initial-views.yaml")
    return {**data, "cases": [found[case_id] for case_id in kept]}, kept, drops


def _stage_files(stage: Path) -> list[Path]:
    root = stage.resolve()
    files: list[Path] = []
    for path in sorted(stage.rglob("*")):
        if not path.is_file():
            continue
        resolved = path.resolve()
        if root != resolved and root not in resolved.parents:
            raise OverseerError(f"stage scope: {path.name} resolves outside overseer stage")
        files.append(path)
    return files


def _hits_only_in_dropped_evidence(text: str) -> bool:
    """True when a staged successor case's every secret hit lies in evidence
    the runner will drop (2026-09-26, run-1ca3de428b35).

    `_prepare_manifest` drops each evidence item whose quote or ref matched
    the secret scan (`cases.split_runner_evidence`) before the case is
    frozen into the run record, so such an item must not refuse the whole
    run here first. Fail-closed on both sides: every hit in the RAW file
    (comments and all) must be accounted for, occurrence by occurrence, by
    a dropped item's quote or ref, AND the case as it will be serialized after the drop must scan
    clean -- so a secret anywhere else (decision, question, because, scope,
    a YAML comment) still refuses exactly as before."""
    try:
        data = YAML(typ="safe").load(text)
    except YAMLError:
        return False
    if not isinstance(data, dict):
        return False
    kept, dropped = cases.split_runner_evidence(data)
    if not dropped:
        return False
    kept_ids = {id(item) for item in kept.get("evidence") or []}
    dropped_values = [
        str(item.get(key) or "")
        for item in data.get("evidence") or []
        if isinstance(item, dict) and id(item) not in kept_ids
        for key in ("quote", "ref")
    ]
    for hit in scan.scan(text):
        # Each occurrence must be accounted for by a dropped value: the same
        # span once more (in a comment, say) still refuses.
        if text.count(hit.span) > sum(value.count(hit.span) for value in dropped_values):
            return False
    return not scan.scan(_yaml_text(kept))


def _secret_files(stage: Path, case_files: frozenset[Path] = frozenset()) -> list[str]:
    """Stage files with a secret-scan hit. *case_files* are the successor
    cases the runner will record: in those, a hit that lies only in evidence
    the runner drops does not refuse the run (2026-09-26)."""
    names: list[str] = []
    for path in _stage_files(stage):
        if path.parent == stage and path.name in _OWN_SCAN_STAGE_FILES:
            # Scanned by their own handling (`_model_journal_text`,
            # `_questions`, request decisions): a bad item never costs the run.
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            names.append(path.relative_to(stage).as_posix())
            continue
        if scan.scan(text) and not (
            path in case_files and _hits_only_in_dropped_evidence(text)
        ):
            names.append(path.relative_to(stage).as_posix())
    return names


def workspace_dir(home: Path | str) -> Path:
    """The overseer's own workspace (2026-09-28): the session's cwd and its
    only read and write area. Outside the kept phase A
    (`_phase_a_keep_dir`) and never under the worker's stage
    (`worker.stage_dir()`), so neither runner's reset can empty the other's
    folder (fail-state audit finding 11)."""
    # `<cache>/overseer.workspace/overseer`: the surface's containment
    # renders `{stage_dir}/overseer/**` (`invocation.containment_for`), so
    # the runner passes this folder's parent as `stage_dir`.
    return worker.cache_dir(Path(home)) / "overseer.workspace" / "overseer"


def workspace_reset(home: Path | str) -> Path:
    """Empty and recreate the workspace; answers its path. Touches nothing
    outside it."""
    path = workspace_dir(home)
    shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write_stage(stage_dir: Path, path: Path, text: str) -> None:
    """Write only beneath the overseer's exclusive stage directory."""
    root = stage_dir.resolve()
    resolved = path.resolve()
    if resolved != root and root not in resolved.parents:
        raise OverseerError(f"stage scope: {path.name} resolves outside overseer stage")
    path.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(path, text)


def _yaml_text(data: Any, *, compact: bool = False) -> str:
    import io

    stream = io.StringIO()
    yaml = YAML()
    if compact:
        # Inline scalar-only rows while keeping section headings searchable.
        yaml.default_flow_style = None
        yaml.width = 400
    else:
        yaml.default_flow_style = False
    yaml.dump(data, stream)
    return stream.getvalue()


def _stage_pages(stage: Path, name: str, key: str, rows: list[dict[str, Any]]) -> None:
    """Keep whole YAML rows together. A Read can hit its token cap well
    before the file size limit. Leave room for line numbers and for variation
    in token density, and tell the reader how to finish an outsized row."""
    pages: list[list[dict[str, Any]]] = [[]]
    size = lines = 0
    for row in rows:
        text = _yaml_text([row], compact=True)
        if pages[-1] and (size + len(text) > 32_000 or lines + text.count("\n") > 1600):
            pages.append([])
            size = lines = 0
        pages[-1].append(row)
        size += len(text)
        lines += text.count("\n")
    for number, page in enumerate(pages, 1):
        filename = name if number == 1 else f"{name}-{number:03d}"
        _write_stage(stage, stage / f"{filename}.yaml", _yaml_text({key: page}, compact=True))


def _pages(stage: Path, name: str) -> list[Path]:
    """Only the runner's numbered file names, never paths from the packet."""
    return [stage / f"{name}.yaml", *sorted(
        path for path in stage.glob(f"{name}-*.yaml")
        if re.fullmatch(rf"{name}-[0-9]+\.yaml", path.name) and not path.is_symlink()
    )]


def _journal_block(phase: str) -> str:
    """The journal instructions both phase prompts carry (2026-09-24).

    The user's words: "it should be something it has access to throughout
    the run, not just once per phase or or once at the end. maybe we give
    it some basic instruction on acceptable formatting so it can carry
    forward things like lesson ids or other metadata that would be
    relevant".

    Reworded 2026-09-27: the first wording made Anthropic's API refuse the
    overseer's phase-A call as `[reasoning_extraction]` (5 of 6 replays;
    the user's go at 17:03). This one asks for a work log -- what was
    found, what is open, what was decided on which evidence, what would
    change it, and when a later finding overturns an earlier entry -- and
    passed every replay. Asking for "the other options considered and why
    each lost" was refused 2 of 3 times; do not add it back. The replays
    and Anthropic's rules: z-note F3JSdK54PrI1PlOWNnv5S."""
    return f"""Keep a work log in {MODEL_JOURNAL_NAME} in this stage for the whole run, both phases. Add an entry
each time you finish with a case or settle something: the ids involved, what you found in the
files, what is still open or unclear in the evidence, and what you decided and on which evidence.
For each decision, also record what evidence, if it turned up, would change the decision.
When a later finding changes a view you logged earlier, add a new entry naming the earlier
entry, the old view, the new view, and the finding that changed it.
The log is committed to the ledger with this run whatever happens to the run, so the user can
follow what the run did. No later run reads it. Add entries at the end; never rewrite an earlier
entry. Each entry:
## phase <A|B> · <a few words>
ids: <every lesson, case, or reading id the entry is about, comma-separated; omit if none>
<as much text as it needs>
Write ids exactly as they appear (lrn-…, case-…, um-…@r…) so they can be found later.
You are in phase {phase} now.
"""


#: 2026-09-27 (run c2b9192b): a plain ``text:`` value holding ": " made
#: findings.yaml unparseable. Both phase prompts carry this line.
_YAML_TEXT_RULE = """In every YAML file you write, write each free-text value either as a block scalar (`text: |`
with the text indented on the lines below it) or as a double-quoted string: a bare value that
contains ": " does not parse, and the runner cannot use a file that does not parse.
The one exception is user-model-delta.yaml: there, write each free-text value as a double-quoted
string on one line, never a block scalar (a block scalar keeps a line break, which the user model
refuses).
"""


#: E3b (2026-10-11), folded (gate N1): phase B's form of the rule, which
#: names BOTH exceptions in one sentence -- phase B writes the user-model
#: delta and the sheets; phase A writes neither, so it keeps the rule
#: above. A loaded value written as a block scalar keeps its line breaks,
#: and the route then refuses the lesson `bad-line` (run 854639e4's
#: revise, wrapped onto five lines).
_YAML_TEXT_RULE_B = """In every YAML file you write, write each free-text value either as a block scalar (`text: |`
with the text indented on the lines below it) or as a double-quoted string: a bare value that
contains ": " does not parse, and the runner cannot use a file that does not parse.
There are two exceptions, each written as a double-quoted string on one line, never a block scalar
or a wrapped line (a block scalar keeps a line break): every free-text value in
user-model-delta.yaml (the user model refuses a line break), and every loaded value on a sheet
line -- trigger, instruction, fact, and a revise line's text for one of those sections (a lesson
whose loaded text spans lines is refused when it is placed).
A notice's text in notices.yaml is held to one line as well: write it as a double-quoted string on
one line, never a block scalar and never wrapped (a notice is printed as one line).
"""


#: 2026-09-28: both phase prompts point at the workspace's formats folder.
_FORMATS_LINE = f"""The exact shape of every file you write, the value sets you pick from, and the rules the
runner enforces are in {formats.FORMATS_DIR}/ here: read {formats.FORMATS_DIR}/README.md before you write anything.
"""


def _phase_a_prompt(stage: Path, count: int, excluded: int) -> str:
    return f"""You are the self-learn overseer, examining decisions independently.
Binding rules: provisional is bookkeeping; silence is not agreement; evidence is never authority.
This folder, {stage}, is your workspace: you can read and write only inside it.
Use Read, Grep, and Glob to read; Write and Edit to write.
{_FORMATS_LINE}The blind population has {count} cases. {excluded} cases excluded: freeze hash mismatch.
Do not seek or infer the steward's outcome, verb, decision, receipts, or rationale.
Read population.txt, nudges.yaml, and blind/*.md. Choose any number of cases; there is no sample cap.
Write selection.yaml with only cases: [{{id: case-...}}], why_these, and why_stopped.
Write initial-views.yaml with cases, one per selected id, carrying id, what_i_would_do, why,
what_evidence_decides_it, and confidence (clear or close-call).
{_YAML_TEXT_RULE}{_journal_block("A")}The log records only what you read in this stage; you have not seen the steward's decisions.
"""


def _discovery_prompt_lines(discovery: bool) -> str:
    """SK4 (S-107): phase B's rule for the skill candidates
    and the steward's skill proposals."""
    if discovery:
        return (
            f"Skill discovery: {discovery_mod.CANDIDATES_FILE} holds the skill candidates this run's discovery\n"
            f"phase found (it may be empty, or say that phase failed), and {skills_mod.PROPOSALS_FILE} the\n"
            f"steward's skill proposals. Write {discovery_mod.DISPOSITIONS_FILE} giving every candidate and every\n"
            "proposal exactly one disposition, even when both lists are empty "
            f"({formats.FORMATS_DIR}/README.md's\n\"Skill dispositions\" section).\n"
        )
    return (
        f"Skill discovery is off this run: write no {discovery_mod.DISPOSITIONS_FILE}, and leave every case in\n"
        f"{skills_mod.PROPOSALS_FILE} parked: write no successor for it.\n"
    )


#: r1 §2.2's ordered check (attention design r2.1 §3.8): the overseer
#: applies it to every question before it asks one. Verbatim but for the
#: example in step 3, which names placeholder ids instead of a real
#: statement and question (fix round 1, gate r1 MAJOR 3: this is a public
#: repository, and a live statement id means nothing in another ledger).
ORDERED_CHECK = """1. Is it machinery with no decision in it (a count, a completion, a retry that worked, a census)?
   **SILENT.**
2. Does it fit one of the NEEDS-YOU keys above? Then it is **NEEDS YOU**, but only if step 3 fails.
3. Is there a recorded statement or user-model reading that settles it (quote it), or will an agent
   in the project do it as a project notice? Then **DECIDED FOR YOU**, citing the statement.
   (Example: `q-example-models` was settled by stmt-0123abcd "use the routing skill to choose
   models".)
4. Everything else is **DECIDED FOR YOU**: decide by the default and report it."""

#: The closed list the overseer may name in `because` (answer 2), each
#: with what it means.
NEEDS_YOU_KEYS_TEXT = """- system-change: it changes how the user's computer or tools behave, outside self-learn's own
  surfaces (a systemd binding, the user's dotfiles or update script, archiving a checkout).
  Self-learn's own surfaces are the ledger, its cache, and what it deploys under its markers.
- foreign-history: it writes into another repository's git history or pushes there (a git-mode
  host, a push to someone else's project).
- conflict: two of the user's own recorded statements disagree and the decision turns on which
  one wins. Meanwhile the newer statement wins.
- money: it spends real money.
- sudo: it needs root; only the user runs sudo.
(credentials and broken are self-learn's own code's to raise, never yours.)"""


def _needs_user_prompt() -> str:
    """S-122 (§3.8): what makes an ask need the user, and
    the keys such an ask carries."""
    keys = ", ".join(conversation.BECAUSE_KEYS)
    return f"""Before you ask anything, apply this check in order and stop at the first yes. NEEDS YOU means an
ask with needs: user; DECIDED FOR YOU means you decide it yourself (an ask with needs: stead and its
default, or no question at all); SILENT is never a question. A register ask (below) is needs: user,
because: foreign-history.
{ORDERED_CHECK}
The NEEDS-YOU keys are a closed list ({keys}):
{NEEDS_YOU_KEYS_TEXT}
Every ask says needs: user or needs: stead; an ask with system: true or register and no needs is
read as needs: user (because system-change, or foreign-history for register) and held to every
needs: user rule below. needs: stead is the ask described above: you act on its
default this run. needs: user adds because: one key from the list, and writes no default: the
runner writes what holds meanwhile (nothing outside self-learn changes; for a conflict, the newer
statement wins meanwhile). A needs: user ask with no valid because is filed as stead with its
default and named, so give it a default only if you would act on one. Such an ask stays open until
the user answers or you withdraw it; it is never closed for age.
A needs: user ask must offer options: 2 to 4 entries {{id: opt-<slug>, label, effect: approve,
decline, other or register, confirm?: true, note?: required}}, and must recommend: {{option,
reasoning}} naming one of them, so the user can answer with one click and sees why you recommend it;
a needs: user ask without both is dropped and named. A conflict offers one option per statement
("Keep the newer one: ...", "Keep the older one: ..."); a sudo ask offers e.g. "I'll run it" and "No";
a register ask offers at least one register option and one decline option. A stead ask may offer them.
A system-change or money ask carries a plan, and an ask with a plan offers at least one approve and
one decline option; only the user's click on an approve option approves it, and an agent then carries
the plan out in a terminal the user watches. plan is {{summary, cwd?, checks: [{{say, command?}}],
steps: [{{say, command?, sudo: true|false}}], files: [{{path, content}}]}}. checks are read-only
commands the carrying-out agent runs before it changes anything (a system-change plan needs at least
one); steps are what it then does. Every step with sudo: true comes before every step without it (the
user runs those; an agent never runs sudo), or the ask is filed as stead and named. Never write
plan.sudo: the runner derives it. A conflict ask names the two statements: statements: [stmt-…,
stmt-…], two distinct ids the user recorded. look_at lists up to five absolute paths whose contents
help the user decide (the inbox excerpts them; secret files are refused).
{OPEN_ASKS_FILE} lists what is already open: each asks entry of kind: ask is an earlier needs: user
question not yet answered (its weeks open, its cases now, the user's replies and feedback clicks),
and each of kind: approved is a change the user approved more than {STALE_APPROVAL_DAYS} days ago
that no agent has carried out (its plan summary and checks). The runner keeps each one open for you;
re-judge whether it still matters. If it went moot, list it in questions.yaml under a top-level
withdraw: [{{id, why}}], why being one sentence the user reads ("I stopped asking because ...").
Re-asking an open ask's id (kind: ask) keeps it open with your new words, unless its entry says
fixed (with why): keep that one or withdraw it, and ask anything new under a new id. An approved item (kind:
approved) is kept or withdrawn, never re-asked: the user approved that plan, so re-asking its id is
dropped and named; withdraw it and ask under a new id. Nor is an id the user already answered by
choosing an option ever asked again: ask under a new id. Never ask a withdrawn question again in
other words: {OPEN_ASKS_FILE}'s withdrawn list holds what you withdrew, and a new needs: user ask with
the same because and cases as one withdrawn within {WITHDRAWN_BACKSTOP_DAYS} days is dropped.
In answers.yaml, choices are options the user chose (or an agent's draft they sent), never their own
words, and feedback holds their "didn't need me" or "should have asked me" clicks on your asks:
weigh them as evidence of where the user's line falls."""


def _phase_b_prompt(
    stage: Path, selected: tuple[str, ...], parked: tuple[str, ...], *, discovery: bool = True,
    report_receipts: bool = False,
) -> str:
    citation_field = ", acted_on?" if report_receipts else ""
    citation_doctrine = formats.ANSWER_USE_DOCTRINE + "\n" if report_receipts else ""
    return f"""You are the self-learn overseer. The evidence-first view is complete.
Read skill-reference/PACK.md, EXAMPLES.md and STATUS.md first. Draft, rewrite and reorganise
every skill against this pack and the available native examples. Report its version and guidance
findings; preserve registered user settings where the pack conflicts. Never fetch sources here.

Draft a helper only for repeated programmatic local work an agent would otherwise repeat.
Keep the entire manual procedure in SKILL.md. Read script-reviews.yaml for prior refusals
and rejected versions; change the code or usage before asking for another review.
A helper is a Bash or Python script (system python3, standard library), named without an extension, under
skills/<name>/scripts/<name>, with one paragraph in scripts/<name>.usage.md.
The runner extracts it into a non-executable holding area. Never put script usage or
self-learn:scripts markers in the prose draft; only activation adds that block.
An approved helper runs only through the command
self-learn skill script run [--read PATH]... <skill>/<name> -- ARGS
which starts it in a container. In there it has no network and no piped input. It sees the programs in
/usr and the files and folders its caller names with --read, all read-only, and nothing else: no
home folder, no /etc, no ~/.local/bin, no running service. It prints its result, or writes files
under "$OUT", an empty folder made for each run whose path the caller is told; it cannot change a
file in place. After 60 seconds (--timeout asks for up to 600) it is stopped, and nothing it
started outlives it. So take every path as an argument, and ask to read as little as the work needs.
The usage paragraph must say what to name with --read and hold one complete example command.
Loops, functions, awk and temporary files in /tmp are fine; keep data small enough for the time limit.
A quick screen refuses network programs and modules, sudo, systemctl, credential
names and encoded payloads. Only a fresh, proven approval by a Fable model activates; mechanical
checks never approve. Existing active scripts and their usage block belong to the runner and are
preserved across rewrites.

You may now read the steward rationale and full decided account in full/*.md.
This folder, {stage}, is your workspace: you can read and write only inside it.
Read {HOW_THEY_DECIDE} first: who the user is and how they decide, and how to reason from it. It is the
ground for every decision you make in their stead, and for judging whether the steward's were what
they would have wanted. user-model.yaml holds the same entries as data, for their ids.
{_FORMATS_LINE}Read selection.yaml, initial-views.yaml, every parked/*.md, user-model.yaml, health.yaml, and
answers.yaml (the user's answers to earlier overseer questions, and corrections of your readings
made since your last completed run, newest first, each with its kind: question or proposition;
it may be empty, with the user's chosen options and feedback clicks beside them), and
{OPEN_ASKS_FILE} (the questions still open from earlier runs, and stale approvals);
projects.yaml lists the projects a notice may name.
Read previous-refusals.yaml before proposing changes. It names decisions the runner refused in
your last finished review and earlier refusals about still-open cases or lessons, with reasons
and dates. Do not repeat a refused move unchanged. Check the
current lesson and show what resolves the refusal, or leave the move out. A refused sheet item
does not undo the other items. Check unreadable_runs and unreadable_lessons for gaps. If the
latest record is unavailable, say so and use earlier entries only as evidence of those runs.
{LESSONS_DIR}/lrn-<id>.md is the current record of every lesson in the ledger: its status, routing,
history, and loaded text (## Trigger and ## Instruction). Read the record of any lesson you name or
compare, such as both members of a near-duplicate pair in health.yaml, before you decide on it; a
record the secret scan matched holds only a stub saying so.
Selected cases: {', '.join(selected) if selected else 'none'}.
Parked cases (the entire queue, never truncated): {', '.join(parked) if parked else 'none'}.
A parked case whose parked_reason is attempts-exhausted means the steward's machinery failed three
times, not that the lesson is doubtful: decide that lesson yourself, using the recorded failure
reason as evidence, and note that such a case may point at a record another route has since
resolved -- say so and move on rather than treating it as an error.
A parked case whose parked_reason is ledger-refused means the steward decided the lesson and the
ledger refused its line for a reason only a person or a different decision can fix; the case
quotes the ledger's words.
Read every catalogue_health file in order: {', '.join(p.name for p in _pages(stage, "health"))}.
Then read the remaining conditions under facts in {', '.join(p.name for p in _pages(stage, "facts"))}.
If Read cuts a file short, use offset to continue at the next unread line until you reach the end.
Review open-followups, including old ones, and say
which still need attention. surface-reach has counts by destination and only exceptions in rows:
unreachable, unmeasurable, or reachable with a delivery_gap (no observed delivery). Unknown counts
are not zero. Use lessons/ for individual placements.
Report on each of the following rows. premise-check: how many placed lessons record no premises yet,
written probes with no reading on three sweeps in a row, failing_placements (use each failed_check,
where, reason and since from the sweep, checking last_observed against the current lesson), and
the baselines the premise sweep re-recorded this week by code alone (no model, no decision); say
under Catalogue health which of these needs a person, and read the week's code-only refreshes as
you would a decision. A list in that row is empty when the sweep has not run as well as when
nothing is wrong: check its sweep.last_finished_at first. hand-steps-this-week: every ledger change
this week made from a person's or an agent's shell instead of by a job; a state of unavailable means
the history could not be read, so say that and list nothing. In a section headed Hand steps this
week, directly after Catalogue health, write one line per step, as
- <commit> <what was done>: <the gap in self-learn that made the hand step necessary>.
The row's groups put together the steps of one shape (the same kind of change, by the same maker,
close together in time), every step of the week included, not only the steps listed: explain a
group in one line that names any one of its commits, and the runner counts the whole group as named.
Read the step's note first, and the record in lessons/ when the step names a lesson. A step only the
user may take (a setting only they set, an answer they typed) is by design: say so instead of
naming a gap. When the evidence does not show what the gap was, say that.
stranded-lessons: queued lessons the steward will never select, each with the committed run row that
makes it terminal; under Catalogue health name every one and its reason (none, when the list is
empty; that the census could not be taken, when its state is unavailable).
uncommitted-host-removals: plain-mode projects where self-learn took a retired lesson's lines out of a
tracked file and nobody has committed it yet ({{project, file, since, mixed}}; mixed true means the file held other changes first, so the agent reviews before committing). Under Catalogue health name each,
with its file and how long it has waited; the agent working in that project commits it. Also name
the unknown list (git could not answer, so they may be waiting). A state of unavailable means the
notices could not be read: say that. Only both lists empty under state ok means none are waiting.
{health.OCCASION_FACTS_DOCTRINE}
{health.SKILL_LOAD_FACTS_DOCTRINE}
Write report.md, findings.yaml, questions.yaml, user-model-delta.yaml, and either sheet.yaml or paired
case-<name>.yaml plus sheet-<name>.yaml files. One successor case must supersede each parked
case you decide. To correct a case that is not parked (for example a decision whose line the
ledger refused), write a kind: reconsider successor that supersedes it, provided that case covers
every record the reconsider names, has not been superseded, passes its freeze hash, and was
recorded by the steward or the overseer, never by a person (formats/case-correct-example.yaml).
A reply to a reading sends no case back by itself: you do. When answers.yaml holds a correction of a
reading (kind: proposition, ref um-…@rN), {CITING_DIR}/*.md holds every current decision whose
dependencies list that reading, older cases included. Read each and judge whether the decision rested
on the reading (a decision that only mentions it did not). For each that did, write a kind: reconsider
successor that supersedes it, by the rule above (for a case selected this run, a dependency-moved
finding also sends it back); in report.md name the decisions you reconsidered and why, and say the
others stand.
A catalogue change that decides no parked case (a shortening, a merge, a correction no case
covers) is a kind: maintenance case in its own case-<name>.yaml/sheet-<name>.yaml pair, as many
as you need; a `replace` line rewrites a lesson's words (formats/README.md says how).
A lesson a person rejected is never reopened by you: a `restate` line writes a corrected
version as a new pending lesson for the steward to decide, and a question names the reject
(formats/README.md says how).
The runner alone records cases and applies sheets. Never run a verb.
Never route a lesson to `reference` (a references/ shelf file): the runner refuses it from you.
{formats.FORMATS_DIR}/README.md says where such a lesson goes instead, and how a lesson already
on a shelf is taken off it.
Skills self-learn owns: {formats.FORMATS_DIR}/README.md's "Skills self-learn owns" section says when and how to
build, change or retire one; {skills_mod.OWNED_DIR}/, {skills_mod.VETOES_FILE}, {skills_mod.PROPOSALS_FILE} and {skills_mod.WRITING_FILE} are its inputs.
Registered skills are also in owned-skills/, labelled permission: registered in row.yaml.
They belong to the user: correct, extend and reorganise them while preserving the user's
intent and voice. Never rename, retire or restore a registered skill. An add-to-existing
candidate may fully rewrite a registered skill through the same case and skills/ folder.
Preserve the registered skill's existing name, even if it contains a reserved word.
Carry existing non-allowlisted frontmatter keys unchanged (including allowed-tools
and version); do not add, change or remove such keys. Prose and description may change.
A target: withdrawn change request has lost upkeep permission: decline with that reason.
A target: vetoed change request is banned from upkeep: decline with that reason.
A build answer may name a case writing a different or existing skill, provided ALL
requested lessons route there. Case names work with or without .yaml. Missing or bad
answers stay open and are reported individually; never abandon other work for one.
Read skill-requests.yaml every run. Decide EVERY request in skill-request-decisions.yaml:
{{decisions: [{{id: sr-..., answer: built|changed|declined, reason: "one sentence", case: case-name.yaml}}]}}.
Use built for build requests and changed for change requests, or decline with a reason.
For built/changed, case names the case file that performs the write; make that
case and its skills/ folder. Only a deployed write closes it; drafts/refusals stay open.
List every request and its answer in the report. A build can use the maintenance-case
route for placed lessons with no covering case (S-156).
{_discovery_prompt_lines(discovery)}{_YAML_TEXT_RULE_B}In a case file no line of any text field may start with `## `. To quote a heading line, quote
it from after the `## ` (for `## 2026-08-19 — lrn-b197d06b` quote `2026-08-19 — lrn-b197d06b`):
an evidence item with such a line is dropped, and any other field with one refuses the case.
Every text field is secret-scanned: an evidence item whose quote or ref matches is dropped (with
a trace) and the case records with its remaining evidence; a hit in any other field refuses the
case. Quote the part of a line that proves the point and leave out long tokens, hashes or ids
that are not the point (a folder path is fine).
findings.yaml is {{findings: [{{case, kind: examined|dependency-moved, text, ref?, holds?{citation_field}}}]}}.
{citation_doctrine}On an examined finding, holds is true when the steward's decision stands as it was decided and
false when it does not; the weekly report counts these, so give it on every examined finding.
A finding's case must be one of the selected cases; the runner drops a finding that names any
other case, a parked case included (what you found about a parked case goes in its successor
case and the report). A selected case that is also parked is examined by deciding it: the
successor you stage for it counts as its examination, and it needs no finding.
questions.yaml is where you ask the user what only the user can settle. There is no limit on
how many you ask: ask every question that clears this bar and none that does not.
A question clears the bar only when all three hold: (1) it turns on the user's own preference,
plans, or facts about their work that the evidence here cannot show; (2) the answer would change
a decision you or the steward will make, or what gets built; (3) you could not settle it
yourself from the evidence. If you can decide it, decide it: that is your job, and asking
instead hands the work back. Never ask the user to approve a lesson decision you are entitled
to make; make it and report it under "Decided in the user's stead". A hook you decided belongs
under Hooks, not here.
Every question is {{id, kind: ask, cases, text, why, default}} plus needs (below), a decision or
fact only the user has. id is q-<short-kebab-slug>. text: ONE question, answerable in a sentence, written for someone
who has not read the cases (say what would be built or changed and what yes and no each lead to).
why: what the answer changes. text names no lesson, case or statement ids (lrn-, case-, stmt-,
um-): cite those in cases and statements, where the inbox shows them beside the question. Never
bundle two decisions into one ask. If only the user can do
something (it needs their hands, credentials, or a command agents may not run), you may ask
whether they will; say exactly what and why.
You never wait for an answer. default is ONE sentence saying what you did this run in the user's
stead, as you would act if no answer ever came: decide the lessons and cases the question is about
by that default in this same run (stage the cases and sheets it calls for), and never defer a
lesson to wait for the answer. A parked case an ask cites is decided by that default only through
a successor case you stage this run; if none supersedes it, the runner reports the default as not
applied and its lessons stay held for next week. The runner reports every default under "Decided
in the user's stead" and hands each lesson a cited case deferred back to the steward with your
default as its context; the user's answer, whenever it comes, can overturn it, and you act on
such an answer in answers.yaml like any other evidence.
{_needs_user_prompt()}
Never ask the user to confirm or correct one of your readings of them: a reading is evidence you
act on and show under User model, and the user corrects one when they choose to (any entry of
answers.yaml whose kind is proposition is such a correction). A kind: reading entry is dropped.
  An ask whose whole point is registering a repository as a canon host in git mode, or switching
  a registered host's mode, may add register: {{path: <absolute path>, mode: git or plain, kind: project or
  skills-root, default project, action: add or set-mode, default add}}, and writes no default: until a
  yes, nothing is registered or switched. The user's typed yes then registers it for them, or, with
  action: set-mode, switches that registered host to the mode. The text
  must name that path exactly and that mode as a phrase such as "in git mode" or "a plain skills
  root" (not just a word like "git repository"), and never name the other mode, because the user sees the text and a yes means
  exactly that registration; the question and its register must agree. A question that is not
  about that registration never carries register. A plain project you register yourself instead,
  in hosts.yaml (below), never through an ask.
cases lists the case-… ids the question comes from, exactly as they appear in this stage; an
ask needs at least one, because the user's answer is recorded against those cases.
Order questions most consequential first. An empty list is a good answer when nothing clears
the bar. A question that breaks these rules is dropped and listed in the report, and the run
goes on.
notices.yaml is optional: {{notices: [{{project, text, case?}}]}}. A notice is one line shown at the start of
a session that works inside one project, and nowhere else, for something about that project's own code or
setup that the sessions there should see (a defect you found in it; a change an agent left uncommitted in
it). project is a path listed in projects.yaml; any other path is dropped. text is ONE sentence of at most
{project_notices.MAX_TEXT} characters in plain words on ONE line (a double-quoted string, never a block scalar),
written for someone who has not read this report; case is the case it comes from. A notice ends by itself
after {project_notices.NOTICE_DAYS} days, or sooner when the user marks it done. At most {project_notices.MAX_PER_RUN} a run. The report is where findings go: write a notice only when a
session in that project would act differently for knowing it, and none when nothing meets that. The same words
for the same project one week later are the same notice. A project's `showing` list in projects.yaml holds
the notices still showing there: do not write one of them again, not even reworded. Its `done` list holds
the ones a person marked done in the last 30 days: a notice for the same case is not shown again however
it is worded, so do not write one.
hosts.yaml is optional: {{registrations: [{{path, case, why}}]}}. It registers a project directory as a PLAIN
canon host, which you may do on your own: a plain host gets only files git ignores and self-learn never
commits or pushes there. List one only when a lesson's case shows it belongs in that project's own files and
projects.yaml shows the project registered: no (registered: removed is a person's or agent's undo, and it
stands). path is the absolute path; case is the case-… id it comes
from; why is one line of at most {REGISTRATION_WHY_MAX} characters. The runner refuses a path that is not an
existing directory inside the user's home or inside a root the user listed in the setting hosts.extra_roots (a
directory on another disk: the root itself never counts), is the ledger or self-learn's cache, is registered already
or was removed, and never registers git mode (that stays the user's). When a lesson's directory is under neither
home nor a listed root, do not list it: say so in report.md, naming the directory and the setting hosts.extra_roots
(only the user adds a root). Each registration is listed in the report with the
command that undoes it; a lesson can be routed there from the next run on. At most
{hosts_mod.MAX_REGISTRATIONS_PER_RUN} a run.
user-model-delta.yaml is {{updates: [...]}}. Each update is either
{{action: add, container, title, because, source: system-reading, ref, held_since?, conditions?, statements?, basis?}}
or {{action: lapse, id, changed_condition?|contrary?|consolidated_into?}}. Adds are provisional
system readings only. A lapse must name exactly one changed condition, contrary item, or consolidation.
Another job reads the user's conversations every night and keeps the principles and most readings. Add
one only for something your own examination of the cases showed that the model lacks, and lapse one only
when a case proves it wrong. An entry in the user's own words is never yours to lapse. An empty list is usual.
{textwrap.fill(formats.user_model_one_line_rule(), width=100, break_long_words=False, break_on_hyphens=False)}
report.md should stay under about 60 lines: it is the summary, not the record. Its
"Questions for you" section lists each question as - <id>: <a few words>; the full text lives
in questions.yaml. It has these headings, in this exact order: In short; Examined; Decided in the
user's stead; Hooks; User model; Catalogue health; Hand steps this week; Questions for you;
Refused / could not do. Use ``- none`` for an empty section. "In short" is three to five plain
sentences for the user, as one paragraph, no list: what you checked, what you changed, and
whether anything needs them. No ids, paths or hashes there; the sections below hold those.
{_journal_block("B")}"""


#: 2026-09-27 (fail-state audit finding 7): the allowance each case adds to
#: a phase's time limit. Measured: phase B took 559 s on 54 cases (10.4 s a
#: case, 2026-09-25) and 810 s on 57 (14.2 s a case, 2026-09-27) against a
#: flat 900 s. 30 s a case is about twice the worst measured rate, so a
#: slow week has headroom instead of a 10% margin; `overseer.timeout_secs`
#: stays the floor for a small week.
TIMEOUT_PER_CASE_SECS = 30.0


def phase_timeout(floor: float, cases_count: int) -> float:
    """One phase's time limit: ``max(floor, 30 s x cases)``."""
    return max(float(floor), TIMEOUT_PER_CASE_SECS * max(int(cases_count), 0))


#: The files a validated phase A leaves, kept for the week's next attempt.
_PHASE_A_FILES = ("selection.yaml", "initial-views.yaml")


def _phase_a_keep_dir(home: Path, week: str) -> Path:
    """Where a validated phase A is kept (cache only, never the ledger)."""
    return worker.cache_dir(home) / "overseer" / "phase-a" / week


def _population_key(population_text: str) -> str:
    return hashlib.sha256(population_text.encode("utf-8")).hexdigest()[:16]


#: 2026-09-28 (batch 0928 unit B): the kept phase A's journal and the id of
#: the attempt that wrote it.
_KEPT_JOURNAL = "journal.md"
_KEPT_RUN = "run.id"


def _keep_phase_a(
    home: Path, stage: Path, week: str, key: str, run_id: str | None = None,
) -> None:
    """2026-09-27 (fail-state audit finding 7): keep a validated phase A for
    the same week's next attempt, keyed by the population it saw. Only this
    week's copy is kept; older weeks' copies are removed."""
    root = _phase_a_keep_dir(home, week).parent
    if root.is_dir():
        for other in root.iterdir():
            if other.name != week:
                shutil.rmtree(other, ignore_errors=True)
    target = _phase_a_keep_dir(home, week)
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True, exist_ok=True)
    for name in _PHASE_A_FILES:
        fsops.atomic_write(target / name, (stage / name).read_bytes(), fsync=False)
    # 2026-09-28 (unit B): the journal as it stands after phase A -- only
    # phase A's entries, since this runs before phase B is invoked -- so a
    # reuse can carry them into the run whose decisions rest on them.
    journal = stage / MODEL_JOURNAL_NAME
    if run_id is not None and journal.is_file():
        fsops.atomic_write(target / _KEPT_JOURNAL, journal.read_bytes(), fsync=False)
        fsops.atomic_write(target / _KEPT_RUN, run_id + "\n", fsync=False)
    fsops.atomic_write(target / "population.key", key + "\n", fsync=False)


def _reuse_phase_a(home: Path, stage: Path, week: str, key: str) -> bool:
    """Put a kept phase A back into the stage when it was made for this week
    from the same population; answers whether it did."""
    source = _phase_a_keep_dir(home, week)
    try:
        kept_key = (source / "population.key").read_text(encoding="utf-8").strip()
    except OSError:
        return False
    if kept_key != key or not all((source / name).is_file() for name in _PHASE_A_FILES):
        return False
    for name in _PHASE_A_FILES:
        _write_stage(stage, stage / name, (source / name).read_text(encoding="utf-8"))
    _carry_kept_journal(source, stage)
    return True


def _carry_kept_journal(source: Path, stage: Path) -> None:
    """2026-09-28 (batch 0928 unit B): append the reused phase A's journal
    entries -- everything after its header line -- to this run's journal,
    under one line naming the attempt that wrote them. Before, a reused
    phase A's entries were lost and the committed journal lacked the work
    this run's decisions rest on. Never fatal: the journal never changes a
    run's outcome, and the commit-time secret scan still covers the text."""
    try:
        kept = (source / _KEPT_JOURNAL).read_text(encoding="utf-8")
        old_run = (source / _KEPT_RUN).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return
    lines = kept.splitlines()
    body = "\n".join(lines[1:] if lines and lines[0].startswith("# ") else lines).strip()
    if not body:
        return
    journal = stage / MODEL_JOURNAL_NAME
    try:
        current = journal.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return
    marker = (
        f"(The entries below are phase A of attempt {old_run}, kept and reused by "
        "this run instead of a new phase A.)"
    )
    _write_stage(stage, journal, current.rstrip("\n") + f"\n\n{marker}\n\n{body}\n")


def _append_journal_entries(stage: Path, text: str | None, marker: str | None = None) -> None:
    """SK4: append another workspace's journal entries -- everything after
    its header line -- to the run's journal in *stage*, after *marker* when
    one is given. Never fatal, as :func:`_carry_kept_journal`; the
    commit-time secret scan still covers the text."""
    if not text:
        return
    lines = text.splitlines()
    body = "\n".join(lines[1:] if lines and lines[0].startswith("# ") else lines).strip()
    if not body:
        return
    journal = stage / MODEL_JOURNAL_NAME
    try:
        current = journal.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return
    addition = f"\n\n{marker}\n\n{body}\n" if marker else f"\n\n{body}\n"
    _write_stage(stage, journal, current.rstrip("\n") + addition)


def _phase_s_journal(workspace: Path) -> str | None:
    """Phase S's own journal, read only when it is a file inside its
    workspace (as :func:`_model_journal_text` reads the run's)."""
    path = workspace / MODEL_JOURNAL_NAME
    try:
        if path.resolve().parent != workspace.resolve():
            return None
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _run_phase_s(
    home: Path, stage: Path, *, run_id: str, week: str, date: str, timeout_floor: float,
    sessions: list[dict[str, Any]], dry_run: bool, answers_since: str | None, model: str,
) -> "discovery_mod.PhaseS":
    """SK4 (S-107): phase S, skill discovery, between phases
    A and B. It runs in its own workspace (``discovery.workspace_dir``),
    never the one phases A and B share, so it reads neither phase A's blind
    case views and journal nor anything of the steward's. Its journal
    entries join the run's journal in *stage* afterwards.

    Never raises and never fails the run: inputs that could not be
    prepared, a failed or timed-out call, or a file that does not validate
    is a failed phase S, and phase B runs without candidates. The caller
    holds the run on a call of the environment class, as for phase A. A
    validated phase S is kept for the week's next attempt and reused while
    its stage is unchanged; a dry run neither keeps nor reuses one.

    *answers_since* is the `last_run_at` the run found in coverage before
    it wrote its own (gate r2 MAJOR 1); see :func:`_question_answers`."""
    workspace = discovery_mod.workspace_reset(home)
    try:
        _start_model_journal(workspace, run_id, date)
        formats.write(workspace, "S")
        inputs = discovery_mod.stage_inputs(
            home, workspace, _write_stage, answers=_question_answers(home, since=answers_since),
        )
        prompt = discovery_mod.phase_s_prompt(workspace, inputs)
        _write_stage(workspace, workspace / discovery_mod.PROMPT_FILE, prompt)
        key = discovery_mod.stage_key(workspace)
    except Exception as exc:  # noqa: BLE001 -- a failed phase S, never a failed run
        why = _failure_detail(f"its inputs could not be prepared ({type(exc).__name__}: {exc})")
        _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "phase-s-failed",
            "reason": (why or "")[:300]})
        return discovery_mod.PhaseS.failed(why or "its inputs could not be prepared")
    for note in inputs.notes:
        _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "phase-s-input",
            "reason": (_failure_detail(note) or "")[:300]})
    timeout = phase_timeout(timeout_floor, inputs.lesson_count)
    _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "phase-s-staged",
        "lessons": inputs.lesson_count, "groups": inputs.groups, "timeout_secs": timeout})
    reused_from = None if dry_run else discovery_mod.reuse(home, workspace, week, key, _write_stage)
    if reused_from is not None:
        model_calls = 0
        _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "phase-s-reused",
            "week": week, "from": reused_from})
        _append_journal_entries(
            stage, discovery_mod.kept_journal(home, week),
            f"(The entries below are phase S of attempt {reused_from}, kept and reused by "
            "this run instead of a new phase S.)",
        )
    else:
        outcome = _invoke(home, workspace, prompt, timeout, "phase-s", run_id, sessions, model=model)
        model_calls = 1
        record = _session_record(outcome, "phase-s")
        _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "phase-s-returned",
            "ok": bool(outcome.ok), "tool_turns": _reported_turns(outcome),
            **job_days.models(model, outcome),
            **({"session": record} if record is not None else {})})
        # Whatever happens next, what phase S logged is part of the run.
        _append_journal_entries(stage, _phase_s_journal(workspace))
        if not outcome.ok:
            classified = model_failures.failure_fields(outcome)
            state = "timed out" if outcome.failure == "timeout" else "failed"
            why = f"its call {state} ({_failure_kind(outcome)})"
            _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "phase-s-failed",
                "reason": why, **classified})
            return discovery_mod.PhaseS.failed(
                why, model_calls=model_calls,
                environment=outcome if classified.get("failure_class") == "environment" else None,
            )
    checked = discovery_mod.read_candidates(workspace / discovery_mod.CANDIDATES_FILE, inputs)
    if not checked.valid:
        why = _failure_detail(checked.why) or "its file did not validate"
        _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "phase-s-failed",
            "reason": why[:300]})
        return discovery_mod.PhaseS.failed(why, model_calls=model_calls)
    drops = tuple(_failure_detail(line) or line for line in checked.drops)
    for line in drops:
        _journal(home, {"at": chrono.now_iso(), "run": run_id,
            "status": "skill-candidate-dropped", "reason": line[:300]})
    if not dry_run and model_calls:
        discovery_mod.keep(home, workspace, week, key, run_id)
    held = tuple(_failure_detail(line) or line for line in checked.held)
    return discovery_mod.PhaseS(
        discovery_mod.STATE_OK, candidates=checked.entries, notes=(*drops, *held),
        model_calls=model_calls, reused_from=reused_from,
    )


def _session_record(outcome: Any, phase: str) -> dict[str, Any] | None:
    """2026-09-28 (the user's words: "go ahead and just capture
    everything"): what the seam kept of one model session's transcript
    (`session_copies`) -- session id, the copy's cache-relative path, its
    size, its entry and block counts, or an ``error`` -- tagged with the
    phase. ``None`` when no copy was attempted (`sdk.capture_sessions`
    off, a fake backend, or a reused phase A that made no call)."""
    transcript = getattr(outcome, "transcript", None)
    if not isinstance(transcript, dict):
        return None
    return {"phase": phase, **transcript}


def _invoke(
    home: Path, stage: Path, prompt: str, timeout: float, label: str, run_id: str,
    sessions: list[dict[str, Any]] | None = None, *, model: str | None = None,
):
    model = model or provider.model_for("overseer", home=home)
    containment = invocation.containment_for(
        "overseer",
        # `Edit` joins `Write` (2026-09-24, the journal). Both are in the
        # charter's write family (`invocation_sdk/charter.py` `W`), which
        # judges every call by path against this surface's ONE write glob
        # (`{workspace}` and below, `containment_for`) BEFORE this list
        # is consulted -- so Edit is confined exactly as Write is.
        allowed_tools="Read,Grep,Glob,Write,Edit",
        disallowed_tools="Bash",
        stage_dir=stage.parent,
        enforce=worker._enforce_scope(),
    )
    spec = (
        invocation.SessionSpec(
            surface="overseer",
            prompt=prompt,
            cwd=stage,
            timeout=timeout,
            containment=containment,
            log=lambda message: _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "model-log", "phase": label, "message": message[:300]}),
            label=label,
            doctrine=None,
            # U4b (2026-09-19): `cwd` is this week's cache stage -- where
            # the session runs and writes -- and holds no `config.yaml`.
            # The seam reads its settings from THIS field instead.
            ledger_home=home,
            # Auto-memory off (2026-09-24): the stage path never changes,
            # so Claude Code's memory folder for it is shared by every
            # overseer session -- a phase-B note reached the next blind
            # phase A. It would also make the journal readable across runs.
            extra_env=invocation.NO_AUTO_MEMORY_ENV,
            # 2026-09-28: the run's transcript copies sit in one folder,
            # `<cache>/sessions/overseer/<run id>/`.
            transcript_group=run_id,
            # The caller's one reading of the setting: what is asked for is
            # what the journal and the report name.
            model=model,
            usage=usage.Tag({"phase-a": "overseer.first-look", "phase-s": "overseer.find-skills",
                             "phase-b": "overseer.second-look"}.get(label, label)),
        )
    )
    outcome = invocation.write_session(spec)
    record = _session_record(outcome, label)
    if record is not None and sessions is not None:
        sessions.append(record)
    if model_failures.should_retry(outcome):
        # 2026-09-27 (fail-state audit finding 4): overloaded, a server
        # error, a rate limit or the network -- the same call is made once
        # more within this attempt, after a short wait. The phase's own
        # files stay in the stage; the retried session continues them.
        _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "transient-retry",
            "phase": label, "detail": _failure_detail(outcome.detail),
            **model_failures.failure_fields(outcome),
            **job_days.models(model, outcome),
            **({"session": record} if record is not None else {})})
        model_failures.backoff()
        outcome = invocation.write_session(usage.again(spec))
        record = _session_record(outcome, label)
        if record is not None and sessions is not None:
            sessions.append(record)
    return outcome


def _environment_hold(home: Path, run_id: str, phase: str, outcome: Any) -> str:
    """2026-09-27 (fail-state audit finding 4): the model or the installed
    Claude Code cannot run a call at all. The attempt is a HOLD: no failure
    note (so the week's count is untouched), a journal line, and one
    notification per distinct cause. Answers the cause."""
    cause = _failure_detail(model_failures.hold_cause(outcome)) or "invocation"
    previous = model_failures.last_hold_cause(journal_path(home))
    _journal(home, {"at": chrono.now_iso(), "run": run_id,
        "status": model_failures.HELD_ENVIRONMENT, "phase": phase, "cause": cause,
        **model_failures.failure_fields(outcome)})
    if cause != previous:
        try:
            notify.send(
                home, "routine",
                notify.with_hold_fix(
                    f"self-learn overseer: held — the model call cannot run here: {cause}. "
                    "Nothing was counted; it retries on its next attempt.",
                    cause,
                ),
                [run_id],
                # Answer 1 (attention round): only a login cause pops up.
                kind=notify.hold_kind(cause),
            )
        except Exception as exc:  # noqa: BLE001 -- a notification never fails a run
            _journal(home, {"at": chrono.now_iso(), "run": run_id,
                "status": "notify-failed", "reason": str(exc)[:300]})
    return cause


def _question_answers(home: Path, *, since: str | None) -> list[dict[str, Any]]:
    """The user's answers to earlier `kind: ask` questions and corrections
    of the overseer's readings, newest first, for phase B (2026-09-24).
    Phase B saw no user statement before this: `user-model.yaml` carries
    statement ids, never their words. A proposition answer whose `ref` is not
    a reading's id (every statement without an `answers` block reads as a
    proposition answer with no ref) answers no reading and is left out.

    Fix round 1 (gate r1 MINOR 5): a correction of a reading is offered once
    -- only when recorded after the last completed run's `last_run_at`
    (coverage's stamp, taken before that run staged phase B's inputs, so an
    older correction was already in front of a phase B, or was applied by
    the old `overseer respond` on a reading). Before, every reply to a
    reading ever recorded came in each week as a live correction, a reading
    revised since included. A stamp that does not parse is kept: a
    correction is never silently lost. Answers to asks are unchanged.

    Fix round 2 (gate r2 MAJOR 1): *since* is passed in, never read from
    `coverage.yaml` here. A real run writes its OWN coverage, stamped with
    its own `last_run_at`, before it stages phase B, so a read at staging
    time answered this run's stamp and dropped every correction recorded
    since the previous run. `run()` passes the `last_run_at` it found
    before that write (`previous`), to phase S and phase B alike; ``None``
    (no completed run yet) offers every correction. A manual run leaves
    `last_run_at` where it was, so a correction a manual run's phase B saw
    is offered once more by the next counted run: offered twice, never
    lost."""
    since_epoch = _iso_epoch(since) if since is not None else None

    def _fresh(row: dict[str, Any]) -> bool:
        if since_epoch is None:
            return True
        at = _iso_epoch(str(row.get("at") or ""))
        return at is None or at > since_epoch

    rows = [
        row for row in statements.list_statements(home)
        if isinstance(row.get("answers"), dict)
        and (
            row["answers"].get("kind") == "question"
            or (
                row["answers"].get("kind") == "proposition"
                and isinstance(row["answers"].get("ref"), str)
                and _PROPOSITION_RE.fullmatch(row["answers"]["ref"]) is not None
                and _fresh(row)
            )
        )
    ]
    rows.sort(key=lambda row: str(row.get("at") or ""), reverse=True)
    staged = [
        {
            "id": row.get("id"),
            "kind": row["answers"].get("kind"),
            "ref": row["answers"].get("ref"),
            "asked": row["answers"].get("text"),
            "verbatim": row.get("verbatim"),
            "scope": row.get("scope"),
            "date": str(row.get("at") or "")[:10] or None,
        }
        for row in rows
    ]
    return _withhold_answer_matches(staged)


def _text_slots(value: Any) -> Iterator[tuple[Any, Any]]:
    """``(container, key)`` of every text inside *value*, nested ones too."""
    items: Any = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, item in list(items):
        if isinstance(item, str):
            yield value, key
        else:
            yield from _text_slots(item)


def _withhold_answer_matches(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*rows* with every value the secret scan matches withheld, so that the
    document they are staged in scans clean. They are staged every week: one
    match left in would refuse every later run.

    A value can match only as YAML writes it (its closing quote counts as the
    eighth character of ``token: abcdefg``, an escaped line break joins two
    short words) or only together with the key after it, so what still
    matches is looked for in the written text, a value at a time."""
    discovery_mod._withhold_matches(rows)  # noqa: SLF001

    def hits(*some: dict[str, Any]) -> int:
        return len(scan.scan(_yaml_text({"answers": list(some)})))

    if not hits(*rows):
        return rows
    for row in rows:
        left = hits(row)
        for box, key in _text_slots(row):
            if not left:
                break
            value, box[key] = box[key], scan.WITHHELD
            now = hits(row)
            if now < left:
                left = now
            else:
                box[key] = value  # not this one
    # Checked as written; a row that still matches costs itself, never the run.
    return rows if not hits(*rows) else [row for row in rows if not hits(row)]


def _choice_input(choice: dict[str, Any]) -> dict[str, Any]:
    """One choice row as phase B reads it: what the person CHOSE, never
    words they said (§3.8; C6). A note typed on an option is kept as the
    option's note; an agent's draft is labelled as the agent's words."""
    how = str(choice.get("how") or "clicked")
    text = choice.get("text") if isinstance(choice.get("text"), str) else None
    raw_answers = choice.get("answers")
    answers: dict[str, Any] = raw_answers if isinstance(raw_answers, dict) else {}
    row: dict[str, Any] = {
        "id": choice.get("id"),
        "ref": answers.get("ref") or choice.get("subject"),
        "chose": choice.get("label") or choice.get("option") or (
            "the agent's draft" if how.startswith("draft-") else how
        ),
        "how": how,
        "effect": choice.get("effect"),
        "date": str(choice.get("at") or "")[:10] or None,
    }
    if text is not None:
        row["agent_draft" if how.startswith("draft-") else "note"] = text
    return row


def _ask_item_ids(row: dict[str, Any]) -> set[str]:
    """The inbox item ids an ask can have shown as (its kind, or its stead
    kind), so the person's feedback clicks on it can be found."""
    from .. import attention

    kind, _key = attention.classify(row)
    return {attention.item_id(kind, row["id"]), attention.item_id("decided.ask-default", row["id"])}


def _ask_feedback(rows: list[dict[str, Any]], feedback: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The person's "didn't need me" / "should have asked me" clicks on
    each ask (answer 7: for an overseer ask, evidence only)."""
    by_item: dict[str, str] = {}
    for row in rows:
        if row.get("kind") == "ask":
            for item in _ask_item_ids(row):
                by_item[item] = row["id"]
    out: dict[str, list[dict[str, Any]]] = {}
    for click in feedback:
        q_id = by_item.get(str(click.get("item")))
        if q_id is None:
            continue
        out.setdefault(q_id, []).append({
            "date": str(click.get("at") or "")[:10] or None,
            "shown_as": click.get("class_shown"), "the_user_wanted": click.get("class_wanted"),
            **({"note": click["note"]} if isinstance(click.get("note"), str) else {}),
        })
    return out


def _case_states(home: Path, cited: list[str], index: dict[str, dict[str, Any]],
                 links: dict[str, str]) -> list[dict[str, Any]]:
    """Each cited case and the case its line of successors ends at now."""
    out: list[dict[str, Any]] = []
    for case_id in cited:
        now_id = conversation.current_case(home, case_id, links)
        row = index.get(now_id, {})
        out.append({
            "case": case_id, "now": now_id,
            "outcome": row.get("outcome"), "parked_for": row.get("parked_for"),
        })
    return out


def _open_asks(
    home: Path, now_dt: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
    """What phase B re-judges (§1.3, §3.8, "Relevance re-judgement"): every
    `needs: user` ask still open in the index, and every approval of one
    not carried out after :data:`STALE_APPROVAL_DAYS` days, as
    `kind: approved`. Answers `(entries, withdrawn, targets)`: the entries,
    the withdrawn asks (for "never ask these again in other words"), and
    each id a `withdraw:` may name mapped to the question id it withdraws
    (an approval may be named by its inbox item id too)."""
    from .. import attention

    try:
        rows = conversation._load_questions(home)  # noqa: SLF001
        withdrawn = conversation.load_withdrawn(home)
    except conversation.ConversationError:
        return [], [], {}
    asks = [row for row in rows if conversation.asks_the_user(row)]
    answered = conversation._answered_ids(home, {row["id"] for row in asks}, rows)  # noqa: SLF001
    choices = conversation.choice_rows(home)
    outcomes = conversation.outcome_rows(home)
    feedback = _ask_feedback(asks, conversation.feedback_rows(home))
    said = [
        row for row in statements.list_statements(home)
        if isinstance(row.get("answers"), dict) and isinstance(row["answers"].get("ref"), str)
    ]
    case_index = {str(row["case"]): row for row in cases.list_cases(home, only_ok=True) if row.get("case")}
    links = conversation.superseded_links(home)
    index_floor = _index_floor(home)
    # Fix round 2 (gate r2 BLOCKER 1): an open ask whose id may not be
    # asked again (a reopened approval) says so, with why.
    fixed = _reask_problems(home, rows, choices=choices, outcomes=outcomes, answered=answered)
    entries: list[dict[str, Any]] = []
    targets: dict[str, str] = {}
    for row in asks:
        q_id = row["id"]
        floor = conversation._floor(row, index_floor)  # noqa: SLF001
        asked = row.get("asked_at") or (
            chrono.now_iso(floor) if floor is not None else None
        )
        base = {
            "id": q_id, "text": row.get("text"), "why": row.get("why"),
            "because": row.get("because") or ("system-change" if row.get("system") else
                                              "foreign-history" if row.get("register") else None),
            "asked_at": asked,
            "weeks_open": chrono.age_days(floor, now_dt) // 7 if floor is not None else None,
            "cases": _case_states(home, list(row.get("cases") or []), case_index, links),
        }
        refs = {q_id, conversation.conflict_ref(row)} - {None}
        replies: list[dict[str, Any]] = [
            {"said": stmt.get("verbatim"), "statement": stmt.get("id"),
             "date": str(stmt.get("at") or "")[:10] or None}
            for stmt in said if stmt["answers"].get("ref") in refs
        ]
        replies += [_choice_input(c) for c in choices if conversation.choice_names_ask(c, row)]
        if conversation.has_plan(row):
            track = conversation.approval_track(
                row, choices, outcomes,
                since=conversation._answer_floor(row, index_floor),  # noqa: SLF001
            )
            approved_at = conversation._utc(track.approved_at)  # noqa: SLF001
            if track.state in ("approved", "awaiting-sudo") and approved_at is not None:
                if chrono.age_days(approved_at, now_dt) >= STALE_APPROVAL_DAYS:
                    item = attention.item_id("approved.pending", q_id)
                    entries.append({
                        **base, "kind": "approved", "item": item, "state": track.state,
                        "approved_at": track.approved_at,
                        "days_since_approved": chrono.age_days(approved_at, now_dt),
                        "plan": {"summary": row["plan"].get("summary"),
                                 "checks": row["plan"].get("checks") or []},
                        "replies": replies, "feedback": feedback.get(q_id, []),
                    })
                    targets[q_id] = q_id
                    targets[item] = q_id
                continue
            if track.state != "open":
                continue
        elif q_id in answered:
            continue
        entry = {**base, "kind": "ask", "replies": replies, "feedback": feedback.get(q_id, [])}
        if q_id in fixed:
            entry["fixed"] = fixed[q_id]
        entries.append(entry)
        targets[q_id] = q_id
    gone = [
        {key: row.get(key) for key in ("id", "text", "because", "cases", "withdrawn_at", "why")}
        for row in withdrawn
    ]
    return entries, gone, targets


def _index_floor(home: Path) -> datetime | None:
    try:
        return datetime.fromtimestamp(
            int((home / "overseer" / "open-questions.yaml").stat().st_mtime), tz=timezone.utc,
        )
    except OSError:
        return None


def _choice_answers(home: Path) -> list[dict[str, Any]]:
    """Every choice on an overseer ask, newest first, labelled as chosen."""
    rows = [
        row for row in conversation.choice_rows(home)
        if str(row.get("subject") or "").startswith("q-")
        or (isinstance(row.get("answers"), dict) and row["answers"].get("kind") == "question")
    ]
    rows.sort(key=lambda row: str(row.get("at") or ""), reverse=True)
    return [_choice_input(row) for row in rows]


def _stage_open_asks(home: Path, stage: Path) -> dict[str, str]:
    """Write `open-asks.yaml` and answers.yaml's `choices`/`feedback` for
    phase B; answer the ids a `withdraw:` may name."""
    entries, gone, targets = _open_asks(home, datetime.now(timezone.utc))
    text = _yaml_text({"asks": entries, "withdrawn": gone})
    if scan.scan(text):
        # An input file's hit would refuse the run: keep the ids and why only.
        text = _yaml_text({
            "asks": [{"id": e["id"], "kind": e["kind"], "because": e["because"],
                      "weeks_open": e["weeks_open"]} for e in entries],
            "withdrawn": [{"id": g["id"], "because": g["because"]} for g in gone],
        })
    _write_stage(stage, stage / OPEN_ASKS_FILE, text)
    return targets


#: S-101: the folder phase B finds every lesson record in.
LESSONS_DIR = "lessons"


def _stage_lessons(home: Path, stage: Path) -> int:
    """Write every lesson record of the ledger, as it is now, to
    ``lessons/<id>.md`` in the phase B stage; answer how many.

    The session is confined to its stage (Read, Grep and Glob inside it), and
    before this the stage held only cases and `health.yaml`'s ids and scores,
    so a lesson the overseer named -- both members of a near-duplicate pair, a
    record a parked case points at -- could not be read: the 2026-10-18 and
    2026-10-25 reports say "the full loaded text ... was not in the evidence"
    and "I could not read the ledger state of lrn-c583160e". A record file is
    the lesson's status, routing, history and loaded text (`## Trigger`,
    `## Instruction`). Phase B only: phase A is blind to what became of a
    lesson (a record carries its routing and its cases).

    A record is copied byte for byte unless the secret scan matches it; the
    whole stage is scanned after phase B and a hit in an input file would
    refuse the run, so such a record is swapped for a stub naming the rule."""
    lessons = stage / LESSONS_DIR
    lessons.mkdir(parents=True, exist_ok=True)
    staged: set[str] = set()
    for sub in ("pending", "resolved"):  # pending first, as `find_record_path`
        for bucket in discover_buckets(home):
            folder = bucket.path / sub
            if not folder.is_dir():
                continue
            for path in sorted(folder.glob("lrn-*.md")):
                if path.stem in staged:
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    text = f"---\nid: {path.stem}\n---\nunreadable: this record could not be read\n"
                hits = scan.scan(text)
                if hits:
                    text = (
                        f"---\nid: {path.stem}\n---\nwithheld: the secret scan "
                        f"matched {hits[0].rule}; the record is in the ledger\n"
                    )
                _write_stage(stage, lessons / f"{path.stem}.md", text)
                staged.add(path.stem)
    _stage_covering_cases(home, stage)
    return len(staged)


#: W-296: the file in :data:`LESSONS_DIR` naming, for each lesson, the cases
#: a `kind: reconsider` successor may supersede to re-decide it.
COVERING_CASES_FILE = "covering-cases.yaml"


def _stage_covering_cases(home: Path, stage: Path) -> None:
    """W-296 (2026-11-14): write ``lessons/covering-cases.yaml``: every
    lesson some current case names, with those cases (id, kind, actor) --
    the cases a reconsider may supersede to move or correct it (a person's
    case excepted, which the brief says). A record file names no case, so
    before this a placed lesson's covering case could be found only when
    that case happened to be among the week's selected ones: the
    2026-11-13 runs could not find one for any of the five Hyprland display
    lessons and deferred their skill twice. A placed lesson absent from the
    file is covered by no case and moves under a ``kind: maintenance``
    case (`batch._resolution_reroute_for`). Only freeze-verified,
    not-superseded cases are listed; an unreadable index writes the file
    with a note instead."""
    covering: dict[str, list[dict[str, str]]] = {}
    note: str | None = None
    try:
        rows = cases.list_cases(home, only_ok=True)
    except (cases.CaseError, OSError, ValueError) as exc:
        rows = []
        note = f"the case index could not be read ({type(exc).__name__}); no case is listed"
    for row in rows:
        case_id = row.get("case")
        if not isinstance(case_id, str) or row.get("superseded_by"):
            continue
        for rid in row.get("records") or []:
            covering.setdefault(str(rid), []).append({
                "case": case_id,
                "kind": str(row.get("kind") or ""),
                "actor": str(row.get("actor") or ""),
            })
    data: dict[str, Any] = {
        "about": (
            "For each lesson, the current cases that name it: a kind: reconsider successor "
            "of one of them (not one a person recorded) re-decides it. A placed lesson not "
            "listed here is covered by no case: move it with a route line in a kind: "
            "maintenance pair whose records name it (applied as a reroute)."
        ),
        "lessons": {rid: covering[rid] for rid in sorted(covering)},
    }
    if note is not None:
        data["note"] = note
    _write_stage(stage, stage / LESSONS_DIR / COVERING_CASES_FILE, _yaml_text(data))


#: S-132: phase B's folder of the current decisions whose dependencies list
#: a reading the user corrected since the last run (`_stage_citing`).
CITING_DIR = "citing"


def _stage_citing(home: Path, stage: Path, answers: list[dict[str, Any]]) -> int:
    """S-132 (the orchestrator's decision, 2026-11-01): a reply to a
    reading tells no case (`conversation.respond`), so phase B judges which
    decisions rested on it. For every reading a `proposition` row of
    *answers* corrects, stage the full text of each current (not superseded)
    case whose section-4 dependencies list that reading, at any revision,
    as `citing/<case>.md`; the workspace is the only place phase B can read,
    and a decision older than this week's selection is not in `full/`.
    A case that fails its freeze hash is left out (it cannot be superseded).
    Returns how many were staged."""
    corrected = {
        str(row["ref"]).split("@", 1)[0]
        for row in answers
        if row.get("kind") == "proposition" and isinstance(row.get("ref"), str)
    }
    if not corrected:
        return 0
    staged = 0
    for row in cases.list_cases(home, only_ok=True):
        case_id = row.get("case")
        if not isinstance(case_id, str) or row.get("superseded_by"):
            continue
        refs = [ref for ref in row.get("dependency_refs") or [] if isinstance(ref, str)]
        if not any(ref.split("@", 1)[0] in corrected for ref in refs):
            continue
        try:
            text = cases.show(home, case_id, evidence_only=False).to_text()
        except cases.CaseError:
            continue
        _write_stage(stage, stage / CITING_DIR / f"{case_id}.md", text + "\n")
        staged += 1
    return staged


def _candidate_drops(manifest: dict[str, Any]) -> list[str]:
    return [
        line for line in manifest.get("runner_notes") or []
        if isinstance(line, str) and line.startswith("skill-candidates.yaml: candidate ")
        and " dropped — " in line
    ]


def _decision_refusals(manifest: dict[str, Any]) -> list[str]:
    """Only runner evidence. The report mixes the runner's corrections with
    the model's own claims, and the previous run's journal stays private."""
    # A pair dropped before apply never enters cases. The runner commits
    # these lines alongside unrelated notes about questions and findings.
    lines = [
        line for line in manifest.get("runner_notes") or []
        if isinstance(line, str) and re.match(r"^(case|sheet)(-.*)?\.yaml\b", line)
        and (": dropped" in line or ": not applied" in line)
    ]
    lines.extend(_candidate_drops(manifest))
    lines.extend(
        line for line in manifest.get("runner_notes") or []
        if isinstance(line, str) and line.startswith("skill-dispositions.yaml: ")
        and (" dropped — " in line or ": no disposition for " in line)
    )
    for registration in manifest.get("registrations") or []:
        if registration.get("result") == "refused":
            lines.append(f"Register {registration['path']}: refused — {registration.get('reason') or 'unknown reason'}")
    for op in manifest.get("maintenance") or []:
        if op.get("state") == "refused":
            payload = op.get("payload") or {}
            target = payload.get("id") or payload.get("target") or payload.get("title") or op["id"]
            error = (op.get("result") or {}).get("error") or "unknown reason"
            lines.append(f"User model {payload.get('action', 'add')} {target}: refused — {error}")
    for recipe in (manifest.get("cases") or {}).values():
        lines.extend(recipe.get("case_refusals") or [])
        skill = recipe.get("skill") or {}
        if skill.get("state") in ("refused", "retry") and skill.get("line"):
            lines.append(skill["line"])
        # A receipt can carry only the reason. Reattach the item that
        # failed, even if the other lines on the same sheet succeeded.
        items = {item["n"]: item for item in recipe.get("items") or []}
        for result in recipe.get("dispositions") or []:
            if result.get("state") not in ("refused", "unresolved-host", "stopped"):
                continue
            n = result["n"]
            item = items[n]
            reason = result.get("detail") or result.get("kind") or "no reason recorded"
            lines.append(
                f"{recipe['sheet_name']} item {n} ({item['verb']} {item['id']}): "
                f"{result['state']} — {reason}"
            )
    return [scan.redact(line)[0] for line in lines]


def _could_be_latest(home: Path, head: str, rid: str, latest: dict[str, Any] | None) -> bool:
    """Date a damaged record by its original header, never the damage commit.
    Use that header only for identity and ordering, never for decisions."""
    path = f"cases/runs/{rid}.json"
    try:
        added = gitops._git_ok(home, "log", "-1", "--diff-filter=A", "--format=%H", head, "--", path)
        if not added.stdout.strip():
            return True
        original = execution_evidence.read_manifest(home, rid, at=added.stdout.strip())
        if original.get("run_id") == rid:
            if original.get("actor") == "steward":
                return False
            started = chrono.to_dt(original.get("started"))
            if started is not None and latest is not None:
                return started.timestamp() >= latest["epoch"]
    except (gitops.GitOpsError, execution_evidence.ExecutionEvidenceError, OSError):
        pass
    # No usable header even when first committed. Run ids are random. Look
    # at the order the files entered this snapshot, treating a tie as unknown.
    if latest is None:
        return True
    other = f"cases/runs/{latest['run']}.json"
    try:
        added = gitops._git_ok(home, "log", "-1", "--diff-filter=A", "--format=", "--name-only",
                              head, "--", path, other)
    except (gitops.GitOpsError, OSError):
        return True
    return added.stdout.split() != [other]


def _finished_reviews(home: Path, *, candidates_only: bool = False) -> tuple[list[dict], dict]:
    """Readable finished reviews, newest first, and any holes in that snapshot."""
    head = gitops.head_sha(home)
    reviews, unreadable = _read_overseer_tree(home, head, full=True)
    finished = []
    for row in reviews:
        if row.get("status") == "unfinished":
            continue
        try:
            epoch = _iso_epoch(row["started"])
            if epoch is None or row.get("status") not in _TERMINAL_RUN_STATUSES:
                raise ValueError("invalid review header")
            lines = _candidate_drops(row) if candidates_only else _decision_refusals(row)
            finished.append({"run": row["run_id"], "date": row["started"][:10],
                             "epoch": epoch, "refusals": lines})
        except (ValueError, TypeError, KeyError, AttributeError):
            unreadable.append(row["run_id"])
    finished.sort(key=lambda row: row["epoch"], reverse=True)
    gaps: dict[str, Any] = {}
    if unreadable:
        gaps["unreadable_runs"] = sorted(unreadable)
        latest = finished[0] if finished else None
        if any(_could_be_latest(home, head, rid, latest) for rid in unreadable):
            gaps["state"] = "unavailable"
    return finished, gaps


def _refusal_still_open(
    home: Path, line: str, epoch: float, parked: set[str], unreadable: set[str],
) -> bool:
    """A refused move can concern a lesson that was already routed.
    Keep it until the lesson leaves service or a later placement lands."""
    if parked.intersection(re.findall(r"\bcase-[0-9a-f]{8}\b", line)):
        return True
    for rid in re.findall(r"\blrn-[0-9a-f]{8}\b", line):
        try:
            record = ledger_ops.read_record_or_refuse(ledger_ops.find_record_path(home, rid))
        except ledger_ops.RecordNotFound:
            continue
        except ledger_ops.UnreadableRecord:
            unreadable.add(rid)
            continue
        if record.status in ("pending", "deferred"):
            return True
        if domain.is_canon_live(record):
            routed = chrono.to_dt((record.routing or {}).get("routed_at"))
            if routed is None or routed.timestamp() <= epoch:
                return True
    return False


def _previous_refusals(home: Path) -> dict[str, Any]:
    """Always show the last finished review. An unrelated review does
    not erase a refusal about a lesson or case still waiting for action."""
    try:
        reviews, gaps = _finished_reviews(home)
        if not reviews:
            return gaps or {"run": None, "refusals": []}
        parked = {r["case"] for r in cases.awaiting_overseer(home)} if len(reviews) > 1 else set()
        unreadable: set[str] = set()
        earlier = []
        for review in reviews[1:]:
            lines = [line for line in review["refusals"]
                     if _refusal_still_open(home, line, review["epoch"], parked, unreadable)]
            if lines:
                earlier.append({"run": review["run"], "date": review["date"], "refusals": lines})
        if unreadable:
            gaps["unreadable_lessons"] = sorted(unreadable)
        last = reviews[0]
        last.pop("epoch")
        if gaps.get("state") == "unavailable":
            return {**gaps, "earlier": [last, *earlier]}
        return {**last, **gaps, "earlier": earlier}
    except (gitops.GitOpsError, ledger_ops.LedgerOpsError, OSError, ValueError, TypeError, KeyError, AttributeError):
        return {"state": "unavailable"}


def _full_inputs(
    home: Path, stage: Path, selected: tuple[str, ...], parked_rows: list[dict[str, Any]],
    *, answers_since: str | None, notes: list[str] | None = None,
    offered_receipts: set[tuple] | None = None,
) -> None:
    """Write phase B's inputs. *answers_since* is the
    `last_run_at` the run found before writing its own coverage
    (:func:`_question_answers`)."""
    full_dir = stage / "full"
    parked_dir = stage / "parked"
    full_dir.mkdir(parents=True, exist_ok=True)
    parked_dir.mkdir(parents=True, exist_ok=True)
    for case_id in selected:
        _write_stage(stage, full_dir / f"{case_id}.md", cases.show(home, case_id, evidence_only=False).to_text() + "\n")
    for row in parked_rows:
        case_id = row["case"]
        _write_stage(stage, parked_dir / f"{case_id}.md", cases.show(home, case_id, evidence_only=False).to_text() + "\n")
    _stage_lessons(home, stage)
    _write_stage(stage, stage / "previous-refusals.yaml", _yaml_text(_previous_refusals(home)))
    _write_stage(stage, stage / "user-model.yaml", _yaml_text(user_model.show(home)))
    _write_stage(stage, stage / HOW_THEY_DECIDE, portrait_view.for_agents(home) + "\n")
    # S-122 (§3.8): the person's option clicks, labelled
    # as chosen (never as said), and their feedback clicks on asks.
    asks_now = [
        row for row in _safe_questions(home) if row.get("kind") == "ask"
    ]
    clicked = _ask_feedback(asks_now, conversation.feedback_rows(home))
    answers = _question_answers(home, since=answers_since)
    receipts = report_impacts.staged_answers(home)
    answers_text = _yaml_text({
        "answers": answers,
        "choices": _choice_answers(home),
        "report_receipts": receipts,
        "feedback": [
            {"ask": q_id, **row} for q_id, rows in clicked.items() for row in rows
        ],
    })
    if scan.scan(answers_text):
        answers_text = _yaml_text({"answers": answers})
        # Fix round 1 (gate r1 NIT 8): said, never dropped silently.
        if notes is not None:
            notes.append(
                "answers.yaml: the user's option choices and feedback clicks were left out "
                "of phase B's inputs -- the secret scan matched them"
            )
    elif offered_receipts is not None:
        offered_receipts.update(tuple(r[k] for k in report_impacts.SOURCE_KEYS) for r in receipts)
    _write_stage(stage, stage / "answers.yaml", answers_text)
    _stage_citing(home, stage, answers)
    _stage_open_asks(home, stage)
    # S-106: the projects a notice may name (names and real paths only).
    # Each project also carries `showing`: the overseer notices still up there, so
    # the model does not write a reworded copy (a new notice, a fresh 14 days).
    # `done` holds the words of the ones a person marked done in the last
    # 30 days: a notice for the same case is not made again (cures lane CU-6).
    showing = project_notices.showing_by_project(home)
    done = project_notices.done_by_project(home)
    project_rows = []
    for row in project_notices.known_projects(home):
        extra: dict[str, Any] = {}
        if showing.get(row["path"]):
            extra["showing"] = showing[row["path"]]
        if done.get(row["path"]):
            extra["done"] = done[row["path"]]
        project_rows.append({**row, **extra})
    # S-112: whether each is a registered project host, and in which
    # mode, so phase B can list an unregistered one in hosts.yaml.
    labels = _registered_labels(home, [row["path"] for row in project_rows])
    project_rows = [{**row, "registered": labels[row["path"]]} for row in project_rows]
    projects_text = _yaml_text({"projects": project_rows})
    if scan.scan(projects_text):
        projects_text = "projects: []\n"  # an input file's hit would refuse the run
    _write_stage(stage, stage / PROJECTS_FILE, projects_text)
    # The catalogue carries reach and follow-ups once. Individual placements
    # are already in lessons/. Leave the shared conditions feed intact.
    omitted = {"report.routed_live", "report.surface_reach", "report.open_followups"}
    facts = [asdict(item) for item in conditions.feed(home) if item.key not in omitted]
    _stage_pages(stage, "health", "catalogue_health", health.gather(home))
    _stage_pages(stage, "facts", "facts", facts)


def _safe_questions(home: Path) -> list[dict[str, Any]]:
    try:
        return conversation._load_questions(home)  # noqa: SLF001
    except conversation.ConversationError:
        return []


def _flat(text: str) -> str:
    return " ".join(text.split())


def _question_label(value: object, ordinal: int) -> str:
    """How a dropped question is named in the committed report: its own id
    when that is a short single-line string the secret scan passes, else
    its position. A dropped entry's text never reaches the ledger."""
    if (
        isinstance(value, str) and value.strip() and len(value) <= 80
        and "\n" not in value and not scan.scan(value)
    ):
        return value.strip()
    return f"entry {ordinal}"


#: Why a `kind: reading` entry is dropped (S-117; decision 4
#: of the 2026-10-31b round: "Questions that only ask the user to confirm the
#: overseer's reading of them are dropped").
_READING_DROPPED = (
    "a reading is not asked: show it under User model and act on it; the user "
    "corrects one when they choose to"
)


def _question_problem(item: dict[str, Any], known_cases: set[str]) -> str | None:
    """Why one questions.yaml ask cannot be indexed, or ``None``."""
    qid = item.get("id")
    cited = item.get("cases", [])
    if not isinstance(cited, list) or not all(isinstance(case_id, str) for case_id in cited):
        return "cases must be a list of case ids"
    malformed = [case_id for case_id in cited if not _CASE_ID_RE.fullmatch(case_id)]
    if malformed:
        return "cases must be case-<8 hex> ids"
    unknown = [case_id for case_id in cited if case_id not in known_cases]
    if unknown:
        return f"cites unknown case(s) {', '.join(unknown)}"
    if not isinstance(qid, str) or not _ASK_ID_RE.fullmatch(qid):
        return "an ask's id must be q-<short-kebab-slug>"
    for field_name in ("text", "why"):
        value = item.get(field_name)
        if not isinstance(value, str) or not value.strip():
            return f"an ask needs non-empty {field_name}"
        hits = scan.scan(value)
        if hits:
            return f"{field_name} matched the secret scan ({hits[0].rule})"
    if not cited:
        return "an ask needs at least one case to record the answer against"
    if "register" in item:
        register, problem = conversation.normalize_register(item["register"], item["text"])
        if register is None:
            return problem
    if "needs" in item:
        # S-122: an ask that says who it needs follows the
        # r2 rules (`_r2_ask`); its default is the runner's for `user`.
        if item["needs"] not in conversation.NEEDS_VALUES:
            return f"needs must be one of {list(conversation.NEEDS_VALUES)}"
        return None
    return _default_problem(item)


def _strings(value: Any) -> Iterable[str]:
    """Every string inside a YAML value (for the secret scan)."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for inner in value.values():
            yield from _strings(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _strings(inner)


def _text(value: Any) -> str | None:
    return _flat(value) if isinstance(value, str) and value.strip() else None


def _options_problem(
    raw: Any, *, register: bool,
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """§3.8's options: 2-4 `{id: opt-<slug>, label, effect, confirm?,
    note?: required}`, ids unique. `register` is an effect only on an ask
    that carries `register` (the click registers, §3.4.4)."""
    if not isinstance(raw, list) or not OPTIONS_MIN <= len(raw) <= OPTIONS_MAX:
        return None, f"options must be a list of {OPTIONS_MIN} to {OPTIONS_MAX} entries"
    out: list[dict[str, Any]] = []
    for option in raw:
        if not isinstance(option, dict) or not set(option) <= set(OPTION_KEYS):
            return None, f"each option is a mapping with only {list(OPTION_KEYS)}"
        oid = option.get("id")
        if not isinstance(oid, str) or not _OPTION_ID_RE.fullmatch(oid):
            return None, "an option's id must be opt-<short-kebab-slug>"
        if any(row["id"] == oid for row in out):
            return None, f"duplicate option id {oid}"
        label = _text(option.get("label"))
        if label is None:
            return None, f"option {oid} needs a label"
        effect = option.get("effect")
        if effect not in conversation.OPTION_EFFECTS:
            return None, f"option {oid}'s effect must be one of {list(conversation.OPTION_EFFECTS)}"
        if effect == "register" and not register:
            return None, f"option {oid} registers, but the ask carries no register"
        row: dict[str, Any] = {"id": oid, "label": label, "effect": effect}
        if "confirm" in option:
            if not isinstance(option["confirm"], bool):
                return None, f"option {oid}'s confirm must be true or false"
            if option["confirm"]:
                row["confirm"] = True
        if "note" in option and option["note"] is not None:
            if option["note"] != "required":
                return None, f"option {oid}'s note may only be required"
            row["note"] = "required"
        out.append(row)
    return out, None


def _absolute_path_ok(path: object) -> bool:
    if not isinstance(path, str):
        return False
    if os.name == "nt":
        from ..premises import windows_drive_path_problem

        return windows_drive_path_problem(path) is None
    return path.startswith("/") and "\n" not in path


def _plan_problem(raw: Any) -> tuple[dict[str, Any] | None, str | None, str | None]:
    """§3.8's plan: `{summary, cwd?, checks: [{say, command?}], steps:
    [{say, command?, sudo}], files: [{path, content}]}`. Answers `(plan,
    problem, refile)`: a sudo step after a step without sudo is a refile
    (the ask goes in the user's stead, named), never a plan an agent could
    reach a sudo step in. `plan.sudo` is derived from the steps; a `sudo`
    key the model wrote is ignored."""
    if not isinstance(raw, dict):
        return None, "plan must be a mapping", None
    unknown = set(raw) - set(PLAN_MODEL_KEYS) - {"sudo"}
    if unknown:
        return None, f"plan has unknown key(s) {', '.join(sorted(unknown))}", None
    summary = _text(raw.get("summary"))
    if summary is None:
        return None, "a plan needs a summary", None
    cwd = raw.get("cwd")
    if cwd is not None and not _absolute_path_ok(cwd):
        return None, "plan.cwd must be one absolute path, or null", None

    def say_rows(key: str, *, sudo: bool) -> list[dict[str, Any]] | str:
        rows = raw.get(key, [])
        if not isinstance(rows, list):
            return f"plan.{key} must be a list"
        out: list[dict[str, Any]] = []
        for entry in rows:
            allowed = {"say", "command", "sudo"} if sudo else {"say", "command"}
            if not isinstance(entry, dict) or not set(entry) <= allowed:
                return f"each plan.{key} entry is a mapping with only {sorted(allowed)}"
            say = _text(entry.get("say"))
            if say is None:
                return f"each plan.{key} entry needs say"
            command = entry.get("command")
            if command is not None and (not isinstance(command, str) or not command.strip()):
                return f"a plan.{key} command must be text, or null"
            row: dict[str, Any] = {"say": say, "command": command.strip() if command else None}
            if sudo:
                if not isinstance(entry.get("sudo", False), bool):
                    return "a step's sudo must be true or false"
                row["sudo"] = bool(entry.get("sudo", False))
            out.append(row)
        return out

    checks = say_rows("checks", sudo=False)
    if isinstance(checks, str):
        return None, checks, None
    steps = say_rows("steps", sudo=True)
    if isinstance(steps, str):
        return None, steps, None
    if not steps:
        return None, "a plan needs at least one step", None
    files = raw.get("files", [])
    if not isinstance(files, list) or not all(
        isinstance(entry, dict) and set(entry) == {"path", "content"}
        and isinstance(entry["path"], str) and entry["path"].strip()
        and isinstance(entry["content"], str)
        for entry in files
    ):
        return None, "plan.files must be a list of {path, content}", None
    seen_plain = False
    for step in steps:
        if not step["sudo"]:
            seen_plain = True
        elif seen_plain:
            return None, None, (
                "its plan has a sudo step after a step without sudo; the user runs every "
                "sudo step first, so sudo steps must come first"
            )
    plan = {
        "summary": summary, "cwd": cwd, "checks": checks, "steps": steps,
        "files": [{"path": f["path"].strip(), "content": f["content"]} for f in files],
        "sudo": any(step["sudo"] for step in steps),
    }
    return plan, None, None


def _r2_ask(
    item: dict[str, Any], row: dict[str, Any], *,
    known_statements: set[str] | None, look_at_home: Path | None, now: str,
    notes: list[str], label: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """Index an ask that says who it needs (§3.8, §4.5) into *row* (which
    holds id, kind, cases, text, why and any register). Answers `(row,
    None)`, or `(None, problem)` to drop it. A `needs: user` ask with no
    valid `because`, or whose plan puts a sudo step after a plain one, is
    filed in the user's stead with its own default, and named in *notes*."""
    for key in ("options", "recommend", "plan", "look_at", "statements"):
        hits = [hit for text in _strings(item.get(key)) for hit in scan.scan(text)]
        if hits:
            return None, f"{key} matched the secret scan ({hits[0].rule})"
    register = row.get("register")
    options: list[dict[str, Any]] | None = None
    if item.get("options") is not None:
        options, problem = _options_problem(item["options"], register=bool(register))
        if problem is not None:
            return None, problem
    recommend = item.get("recommend")
    if recommend is not None:
        if (
            not isinstance(recommend, dict) or set(recommend) - {"option", "reasoning"}
            or not isinstance(recommend.get("option"), str)
            or not options or recommend.get("option") not in {o["id"] for o in options}
        ):
            return None, "recommend must be {option, reasoning} naming one of the ask's options"
        reasoning = _text(recommend.get("reasoning"))
        if reasoning is None:
            return None, "recommend needs its reasoning"
        recommend = {"option": recommend["option"], "reasoning": reasoning}
    look_at: list[str] = []
    if item.get("look_at") is not None:
        raw_paths = item["look_at"]
        if not isinstance(raw_paths, list) or not all(_absolute_path_ok(path) for path in raw_paths):
            return None, "look_at must be a list of absolute paths"
        if look_at_home is not None:
            from .. import attention_packet

            kept, refused = attention_packet.filter_look_at(look_at_home, list(raw_paths))
            notes.extend(f"question {label}: look_at {why}" for why in refused)
            look_at = kept
        else:
            look_at = list(raw_paths)[:5]
    named: list[str] = []
    if item.get("statements") is not None:
        raw_named = item["statements"]
        if not isinstance(raw_named, list) or not all(isinstance(s, str) for s in raw_named):
            return None, "statements must be a list of statement ids"
        unknown = [s for s in raw_named if known_statements is not None and s not in known_statements]
        if unknown:
            return None, f"names unknown statement(s) {', '.join(unknown)}"
        named = list(raw_named)

    needs = item["needs"]
    because = item.get("because")
    plan: dict[str, Any] | None = None
    refile: str | None = None
    if needs == "user":
        if because not in conversation.BECAUSE_KEYS:
            refile = (
                "needs: user requires because to be one of "
                f"{', '.join(conversation.BECAUSE_KEYS)}"
            )
        else:
            if item.get("plan") is not None:
                plan, problem, refile = _plan_problem(item["plan"])
                if problem is not None:
                    return None, problem
            elif because in conversation.PLAN_REQUIRED_BECAUSE:
                return None, f"a {because} ask needs a plan"
            if refile is None and because == "conflict" and (
                len(named) != 2 or named[0] == named[1]
            ):
                return None, "a conflict ask names exactly two distinct statements"
            # Fix round 1 (gate r1 MAJOR 2; answer 10, §2.1 items 5 and 7):
            # every needs-you page offers one-click answers and a
            # recommendation with its reasoning; the user is never left with
            # only a reply box.
            if refile is None and not options:
                return None, (
                    f"a needs: user ask offers {OPTIONS_MIN} to {OPTIONS_MAX} options, so the "
                    "user can answer with one click"
                )
            if refile is None and recommend is None:
                return None, (
                    "a needs: user ask recommends one of its options, with its reasoning"
                )
            effects = {o["effect"] for o in options or []}
            if refile is None and register and not {"register", "decline"} <= effects:
                return None, (
                    "an ask with register offers at least one register and one decline option"
                )
            if refile is None and plan is not None:
                if not {"approve", "decline"} <= effects:
                    return None, (
                        "an ask with a plan needs at least one approve and one decline option"
                    )
                if because == "system-change" and not plan["checks"]:
                    return None, (
                        "a system-change plan needs at least one check (a read-only command "
                        "the carrying-out agent runs before it changes anything)"
                    )
            if register and because != "foreign-history":
                return None, "an ask with register needs the user because of foreign-history"
    if refile is not None:
        if register:
            return None, f"{refile}; a register ask cannot be decided in your stead"
        needs = "stead"
        plan = None
    if needs == "stead":
        if item.get("system") or register:
            return None, "an ask decided in the user's stead carries no system or register"
        problem = _default_problem({k: v for k, v in item.items() if k not in ("system", "register")})
        if problem is not None:
            return None, f"{refile}, and {problem}" if refile else problem
        if refile is not None:
            notes.append(f"question {label}: filed as decided in your stead — {refile}")
        elif item.get("plan") is not None:
            notes.append(
                f"question {label}: plan left out — only an ask that needs the user carries one"
            )
        row["needs"] = "stead"
        row["default"] = _flat(cast(str, item["default"]))
    else:
        assert because is not None
        row["needs"] = "user"
        row["because"] = because
        # The meanwhile sentence is the runner's (§3.8): nothing outside
        # self-learn changes until the user answers.
        row["default"] = conversation.needs_user_default(because, register)
        row["asked_at"] = now
        if because == "system-change":
            row["system"] = True  # legacy key, still written for old readers
    if options:
        row["options"] = options
    if recommend:
        row["recommend"] = recommend
    if plan is not None:
        row["plan"] = plan
    if look_at:
        row["look_at"] = look_at
    if named:
        row["statements"] = named
    return row, None


def _backstop_problem(
    row: dict[str, Any], withdrawn: list[dict[str, Any]], now_dt: datetime,
) -> str | None:
    """§1.3: never asked again in other words. A new `needs: user` ask whose
    id was withdrawn, or with the same `because` and the same set of cases
    as an ask withdrawn within the backstop, is dropped."""
    for gone in withdrawn:
        if gone.get("id") == row["id"]:
            return (
                "it was withdrawn as moot and is not asked again (the inbox's "
                "\"Ask me anyway\" puts it back)"
            )
    if row.get("needs") != "user":
        return None
    for gone in withdrawn:
        at = conversation._utc(gone.get("withdrawn_at"))  # noqa: SLF001
        if at is None or chrono.age_days(at, now_dt) > WITHDRAWN_BACKSTOP_DAYS:
            continue
        if gone.get("because") == row.get("because") and set(gone.get("cases") or []) == set(
            row["cases"]
        ):
            return (
                f"it asks again, in other words, what {gone.get('id')} asked before it was "
                f"withdrawn (same reason and cases, within {WITHDRAWN_BACKSTOP_DAYS} days)"
            )
    return None


def _default_problem(item: dict[str, Any]) -> str | None:
    """S-117: why an ask's default is unusable, or ``None``.

    The overseer never waits on the user (decision 4 of the 2026-10-31b
    round): every ask states the default it acted on this run. An ask about
    the user's system (`system: true`) or one carrying `register` writes NO
    default of its own -- its default is always to change nothing, and the
    runner writes that sentence itself, so a model-written default there
    could only contradict it."""
    system = item.get("system", False)
    if not isinstance(system, bool):
        return "system must be true or false"
    if system or "register" in item:
        if "default" in item:
            which = "system: true" if system else "register"
            return (
                f"an ask with {which} takes no default: its default is always to "
                "change nothing"
            )
        return None
    value = item.get("default")
    if not isinstance(value, str) or not value.strip():
        return (
            "an ask needs a default: one sentence on what you did this run in the "
            "user's stead"
        )
    hits = scan.scan(value)
    if hits:
        return f"default matched the secret scan ({hits[0].rule})"
    return None


def _ask_default(item: dict[str, Any]) -> str:
    """The default an indexed ask carries: the model's own sentence, or the
    fixed change-nothing sentence for a system or register ask."""
    if "register" in item:
        return conversation.REGISTER_DEFAULT
    if item.get("system") is True:
        return conversation.SYSTEM_DEFAULT
    return _flat(cast(str, item["default"]))


def _questions(
    path: Path, known_cases: set[str], *,
    known_statements: set[str] | None = None,
    withdrawn: list[dict[str, Any]] | None = None,
    carried: set[str] | None = None,
    look_at_home: Path | None = None,
    now: str | None = None,
    reask: dict[str, str] | None = None,
    notes_out: list[str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Validate questions.yaml ENTRY BY ENTRY (2026-09-24).

    There is no count limit (the user's words: "i think we uncap the number
    of questions"), and nothing about questions refuses the run: an entry
    that fails is dropped and named in one runner line for the report's
    "Refused / could not do" section; a file that is not a mapping with a
    `questions` list reads as zero questions plus one such line. Answers
    ``({"questions": [...]}, dropped_lines)``, the index in the model's
    order.

    S-117: a `kind: reading` entry (or a legacy `{id, cases}`
    entry with a proposition id) is dropped and named, and every kept ask
    carries `default` -- the model's sentence, or the fixed change-nothing
    one for a `system: true` or `register` ask -- and `system: true` when it
    was set.

    S-122 (§3.8): an ask that says `needs` is indexed by
    :func:`_r2_ask` (options, recommend, plan, look_at, statements; a
    `needs: user` ask gets the runner's meanwhile sentence and `asked_at`
    *now*). *known_statements* are the statement ids a conflict may name;
    *withdrawn* the rows of `overseer/withdrawn.yaml`, for §1.3's backstop,
    which spares the ids in *carried* (asks still open from earlier runs: a
    re-emitted one is the same ask); *look_at_home* filters `look_at` paths
    through the packet's deny list.

    Fix round 1 (gate r1 BLOCKER 1): *reask* maps each id that may not be
    asked again to why (:func:`_reask_problems`): an ask whose plan the user
    approved, and one they answered with a choice. A re-emitted row with
    such an id is dropped and named, so the user's click never stands for
    words or a plan written after it."""
    try:
        data = _yaml_mapping(path)
    except OverseerError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("questions"), list):
        return {"questions": []}, [
            "question questions.yaml: dropped — not a mapping with a questions list"
        ]
    stamp = now or chrono.now_iso()
    now_dt = conversation._utc(stamp) or datetime.now(timezone.utc)  # noqa: SLF001
    clean: list[dict[str, Any]] = []
    dropped: list[str] = []
    wording: list[str] = []
    seen: set[str] = set()
    for ordinal, item in enumerate(data["questions"], start=1):
        if not isinstance(item, dict):
            dropped.append(f"question entry {ordinal}: dropped — an entry must be a mapping")
            continue
        label = _question_label(item.get("id"), ordinal)
        kind = item.get("kind")
        if kind is None and isinstance(item.get("id"), str) and item["id"].startswith("um-"):
            kind = "reading"  # a legacy entry: `{id, cases}` with a proposition id
        if kind == "reading":
            dropped.append(f"question {label}: dropped — {_READING_DROPPED}")
            continue
        if kind not in QUESTION_KINDS:
            dropped.append(f"question {label}: dropped — kind must be ask")
            continue
        if "needs" not in item and (item.get("system") is True or "register" in item):
            # Fix round 2 (gate r2 MAJOR 2; answer 10, §3.8 "system: true
            # with no needs reads as needs: user, because: system-change,
            # and register as foreign-history"): read the same way here, a
            # model-written ask is held to every needs: user rule (options,
            # a recommendation, a plan with checks), so it never reaches the
            # user as a page with nothing to click. S-117's rule stays: such
            # an ask writes no default of its own (one could claim a change).
            problem = _default_problem(item)
            if problem is not None:
                dropped.append(f"question {label}: dropped — {problem}")
                continue
            # Follow-ups 2 (overseer-asks gate r3 NIT 2): a `because` the
            # model wrote is kept when it is one of the closed list (a
            # register ask's only valid one is foreign-history); only a
            # missing or invalid one is inferred.
            written = item.get("because")
            item = {
                **item, "needs": "user",
                "because": "foreign-history" if "register" in item else (
                    written if written in conversation.BECAUSE_KEYS else "system-change"
                ),
            }
        problem = _question_problem(item, known_cases)
        if problem is None and item["id"] in seen:
            problem = "duplicate id"
        if problem is None and reask and item["id"] in reask:
            problem = reask[item["id"]]
        if problem is not None:
            dropped.append(f"question {label}: dropped — {problem}")
            continue
        seen.add(item["id"])
        row: dict[str, Any] = {"id": item["id"], "kind": kind, "cases": list(item.get("cases") or [])}
        row["text"] = _flat(item["text"])
        row["why"] = _flat(item["why"])
        if "register" in item:
            # S-103: validated against the ask's own text in
            # `_question_problem`; re-checked against the flattened text
            # the index will carry, so the two cannot drift.
            register, problem = conversation.normalize_register(item["register"], row["text"])
            if register is None:
                dropped.append(f"question {label}: dropped — {problem}")
                continue
            row["register"] = register
        if "needs" in item:
            notes: list[str] = []
            indexed, problem = _r2_ask(
                item, row, known_statements=known_statements, look_at_home=look_at_home,
                now=stamp, notes=notes, label=label,
            )
            if indexed is None:
                dropped.append(f"question {label}: dropped — {problem}")
                continue
            if row["id"] not in (carried or set()):
                problem = _backstop_problem(indexed, withdrawn or [], now_dt)
                if problem is not None:
                    dropped.append(f"question {label}: dropped — {problem}")
                    continue
            dropped.extend(notes)
            wording.extend(_ids_in_text_note(indexed, label))
            clean.append(indexed)
            continue
        row["default"] = _ask_default(item)
        if item.get("system") is True:
            row["system"] = True
        if row["id"] not in (carried or set()):
            problem = _backstop_problem(row, withdrawn or [], now_dt)
            if problem is not None:
                dropped.append(f"question {label}: dropped — {problem}")
                continue
        wording.extend(_ids_in_text_note(row, label))
        clean.append(row)
    # Follow-ups 2 (overseer-asks gate r3 NIT 2): a note on a KEPT ask's
    # wording is not a refusal; with *notes_out* it goes there (the report's
    # "Questions for you"), not into the "Refused / could not do" lines.
    (notes_out if notes_out is not None else dropped).extend(wording)
    return {"questions": clean}, dropped


def _published_question_notes(
    lines: list[Any], *, published: bool, dropped: set[str],
) -> list[str]:
    """Gate r1 F4 (follow-ups 2): a wording note says its ask was "kept,
    and asked as written", so it is published only for an ask the index
    really carries: none when the run did not complete (its asks are not
    indexed), and none for an ask dropped at publish under the lock. Each
    note begins ``question <id> (kept``, written by
    :func:`_ids_in_text_note` for an ask that passed validation, so its id
    is the second word."""
    if not published:
        return []
    out: list[str] = []
    for line in lines:
        words = str(line).split(" ", 2)
        if len(words) >= 2 and words[1] in dropped:
            continue
        out.append(str(line))
    return out


#: An id of the ledger's own records, which a question's wording never
#: carries (§2.1 item 2: "one sentence, with no ids in it").
_LEDGER_ID_RE = re.compile(r"\b(?:lrn|case|stmt|um)-[0-9a-f]{4,}\b")


def _ids_in_text_note(row: dict[str, Any], label: str) -> list[str]:
    """Fix round 2 (gate r2 NIT 5): a runner line naming an ask whose
    question carries ledger ids. The ask is kept (a real question is not
    lost for a week over wording); the line tells the next run, and the
    report's reader, that the wording broke the rule."""
    found = sorted(set(_LEDGER_ID_RE.findall(str(row.get("text") or ""))))
    if not found:
        return []
    return [
        f"question {label} (kept, and asked as written): its question names "
        f"{', '.join(found)} -- a question is one plain sentence; the ids belong in its cases "
        "and statements, which the inbox shows beside it"
    ]


def _withdrawals(
    path: Path, open_entries: dict[str, str], asked: set[str],
) -> tuple[list[dict[str, str]], list[str]]:
    """questions.yaml's optional top-level `withdraw: [{id, why}]` (§3.8):
    the moot asks and stale approvals the overseer stops asking about.
    *open_entries* maps each id phase B was shown in open-asks.yaml (an
    approval's inbox item id too) to the question id it withdraws; any
    other id is dropped and named, and so is one the model also asked
    again this run (*asked*). Answers `([{id, why}], dropped_lines)`."""
    try:
        data = _yaml_mapping(path)
    except OverseerError:
        return [], []
    raw = data.get("withdraw") if isinstance(data, dict) else None
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], ["withdraw: dropped — must be a list of {id, why}"]
    out: list[dict[str, str]] = []
    dropped: list[str] = []
    for ordinal, entry in enumerate(raw, start=1):
        label = _question_label(entry.get("id") if isinstance(entry, dict) else None, ordinal)
        if not isinstance(entry, dict) or not set(entry) <= set(WITHDRAW_KEYS):
            dropped.append(f"withdraw {label}: dropped — each entry is {{id, why}}")
            continue
        why = _text(entry.get("why"))
        named = entry.get("id")
        target = open_entries.get(named) if isinstance(named, str) else None
        if target is None:
            dropped.append(f"withdraw {label}: dropped — not an open ask or approval in {OPEN_ASKS_FILE}")
        elif why is None:
            dropped.append(f"withdraw {label}: dropped — a withdrawal needs its why")
        elif scan.scan(why):
            dropped.append(f"withdraw {label}: dropped — why matched the secret scan")
        elif target in asked:
            dropped.append(f"withdraw {label}: dropped — it is also asked this run")
        elif not any(row["id"] == target for row in out):
            out.append({"id": target, "why": why})
    return out, dropped


def _report_text(
    *, date: str, run_id: str, model: str, selected: tuple[str, ...], population_count: int,
    excluded: int, model_calls: int, guard: int, parked_decided: int = 0,
    preview_sheets: int | None = None, preview_refused: int | None = None,
    refused: list[str] | None = None, hooks: list[str] | None = None,
    reason: str | None = None, user_model_lines: list[str] | None = None,
    questions: list[str] | None = None,
    hand_steps: dict[str, Any] | None = None,
) -> str:
    refused = refused or []
    hooks = hooks or []
    question_lines = [f"- {line}" for line in (questions or [])] or ["- none"]
    selected_text = ", ".join(selected) if selected else "none"
    # The run-level reason and the per-item refusals share one list, so a refused
    # run never reads "- <reason>" followed by "- none" (observed by hand 2026-09-14).
    refusal_lines = [f"- {line}" for line in ([reason] if reason else []) + refused] or ["- none"]
    hook_lines = [f"- {line}" for line in hooks] or ["- none"]
    model_lines = [f"- {line}" for line in (user_model_lines or [])] or ["- none"]
    lines = [
        f"# Overseer report — {date}   run {run_id}   actor overseer   model {model}", "",
        f"## Examined ({len(selected)} of {population_count} cases this week, chosen by the overseer; why these, why it stopped)",
        f"- Cases: {selected_text}",
        f"- {excluded} cases excluded: freeze hash mismatch",
        f"- Model calls this run: {model_calls} of the runaway guard {guard}", "",
        "## Decided in the user's stead", f"- parked items decided: {parked_decided}",
        *( [f"- Dry-run preview: {preview_sheets} sheet(s); {parked_decided} would apply; {preview_refused} would refuse"] if preview_sheets is not None and preview_refused is not None else []),
        "", "## Hooks", *hook_lines, "", "## User model", *model_lines, "",
        "## Catalogue health", "- see health.yaml", "",
        "## Questions for you", *question_lines, "",
        "## Refused / could not do", *refusal_lines,
    ]
    # CU-3 (u7c F2): a runner-built report carries the census too, or says it
    # was not taken (`hand_steps=None`); the next report then covers this window.
    _put_hand_steps_section(lines, hand_steps)
    return "\n".join(lines) + "\n"


def _validate_model_report(path: Path) -> list[str]:
    """Refuse malformed raw model output before any decision is applied.

    Structure only: missing or out-of-order headings refuse. Length does
    not (2026-09-24): a report over `_REPORT_LINE_GUIDE` lines is kept, and
    `_finalize_model_report` adds one line saying how long it ran."""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    headings = [line[3:].partition(" (")[0] for line in lines if line.startswith("## ")]
    if headings not in _heading_orders():
        raise OverseerError("report.md: section headings are missing or out of order")
    return lines


#: The body the runner gives a required heading the model left out
#: (2026-09-26): it says what happened and invents nothing.
_EMPTY_SECTION = "(the overseer wrote nothing under this heading)"


def _heading_name(line: str) -> str:
    return line[3:].partition(" (")[0]


def _repair_report_headings(path: Path) -> list[str]:
    """Insert a required heading the model's report.md left out (with
    :data:`_EMPTY_SECTION` as its body) and put misordered ones back in
    order, rewriting the staged file; return one "Refused / could not do"
    note per repair. Before 2026-09-26 either refused the whole run.

    Only headings are repaired. A heading that is not one of
    `_REPORT_SECTIONS`, a heading written twice, or a report with no
    required heading at all cannot be put right without deciding where the
    model's words belong, so it refuses exactly as before
    (:func:`_validate_model_report`). Each section moves whole, with every
    line under it; the text above the first heading stays first."""
    lines = path.read_text(encoding="utf-8").splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith("## ")]
    names = [_heading_name(lines[i]) for i in starts]
    if names in _heading_orders():
        return []
    if (
        not names
        or any(name not in (IN_SHORT_SECTION, *_REPORT_SECTIONS_WITH_HAND_STEPS) for name in names)
        or len(set(names)) != len(names)
        or names == [IN_SHORT_SECTION]
    ):
        _validate_model_report(path)  # raises: not a heading-only problem
    bounds = [*starts, len(lines)]
    sections = {names[k]: lines[bounds[k]:bounds[k + 1]] for k in range(len(names))}
    out = lines[: starts[0]]
    notes: list[str] = []
    # The optional eighth heading is kept, in its place, when the model wrote
    # it, and never reported missing when it did not (S-105).
    order = (
        _REPORT_SECTIONS_WITH_HAND_STEPS if HAND_STEPS_SECTION in sections else _REPORT_SECTIONS
    )
    # Humane UI lane 5: the optional "In short" heading, when written, goes
    # first; it is never reported missing.
    if IN_SHORT_SECTION in sections:
        order = (IN_SHORT_SECTION, *order)
    missing = [name for name in _REPORT_SECTIONS if name not in sections]
    present = [name for name in names if name in order]
    for name in order:
        out.extend(sections.get(name) or [f"## {name}", _EMPTY_SECTION])
    notes.extend(
        f"report: the heading \"{name}\" was missing; the runner added it, empty"
        for name in missing
    )
    if present != [name for name in order if name in sections]:
        notes.append("report: the headings were out of order; the runner put them back in order")
    _write_stage(path.parent, path, "\n".join(out) + "\n")
    _validate_model_report(path)
    return notes


def _drop_bare_none(lines: list[str], section_start: int) -> None:
    """Remove the model's ``- none`` placeholder from a section the runner has
    just written its own lines into (observed by hand 2026-09-14: "- Model calls
    this run: …" followed by "- none")."""
    section_end = next(
        (i for i in range(section_start, len(lines)) if lines[i].startswith("## ")),
        len(lines),
    )
    bare_none = next(
        (i for i in range(section_start, section_end) if lines[i].strip() == "- none"),
        None,
    )
    if bare_none is not None:
        lines.pop(bare_none)


#: The packet row phase B's health files carry the census in
#: (`health.hand_steps_row`), read back by :func:`_staged_hand_steps`.
HAND_STEPS_ROW_KIND = "hand-steps-this-week"
#: What the runner writes for a hand step the overseer did not name a gap for.
_GAP_NOT_NAMED = "the overseer did not name the gap"


def _staged_census_if_any(stage: Path) -> dict[str, Any] | None:
    """The census row of the staged health files (keys the report and the
    run record keep), or ``None`` when the stage carries no such row."""
    for path in _pages(stage, "health"):
        census = _census_on_page(path)
        if census is not None:
            return census
    return None


def _census_on_page(path: Path) -> dict[str, Any] | None:
    try:
        data = _yaml_mapping(path)
    except (OSError, OverseerError):
        data = None
    rows = data.get("catalogue_health") if isinstance(data, dict) else None
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and row.get("kind") == HAND_STEPS_ROW_KIND:
            return {
                key: row.get(key)
                for key in (
                    "window_days", "since", "head", "label", "state", "reason", "total", "steps",
                    "groups",
                )
            }
    return None


def _staged_hand_steps(stage: Path) -> dict[str, Any]:
    """The week's census of hand steps as phase B was given it: the
    ``hand-steps-this-week`` row of the staged health files (S-105).
    A stage with no such row, or a file that does not read, answers a census
    of state ``unavailable`` -- which the report says in words -- and never
    an empty week: an unread packet must not read as "nothing happened"."""
    census = _staged_census_if_any(stage)
    if census is not None:
        return census
    return {"state": "unavailable", "reason": "this run's inputs carried no census", "steps": []}


def _census_cursor_for(
    home: Path, census: dict[str, Any] | None, run_id: str,
) -> tuple[Path, str] | None:
    """What a commit that publishes a report carrying *census* also writes
    (CU-3): ``overseer/census.yaml`` naming the commit the census reached, as
    ``(path, text)``. ``None`` when the census was not taken or could not be
    read: the cursor then stays where it was, so the next census covers this
    window too (nothing between two reports is skipped or listed twice)."""
    if not isinstance(census, dict) or census.get("state") != "ok":
        return None
    head = census.get("head")
    if not isinstance(head, str) or not head:
        return None
    return report_mod.census_path(home), report_mod.census_cursor_text(
        head=head, run=run_id, at=chrono.now_iso()
    )


def _hand_step_line(step: dict[str, Any], gap: str | None = None) -> str:
    note = str(step.get("note") or "").strip()
    # The census's own stubs ("(no reason recorded)", "(withheld: ...)") are
    # already in parentheses.
    shown = note if note.startswith("(") else f"({note})"
    tail = f" — {gap}" if gap else ""
    return (
        f"- {step.get('commit')} {step.get('at')} by {step.get('by')}: "
        f"{step.get('subject')} {shown}{tail}"
    )


def _hand_step_group_line(group: dict[str, Any], commits: list[str]) -> str:
    """One runner line for a census group the overseer did not name: the
    plain step line when the group is one step, else its newest commit, how
    many more share its shape, when, by whom, and its newest subject."""
    if len(commits) == 1:
        return _hand_step_line({
            "commit": commits[0], "at": group.get("last"), "by": group.get("by"),
            "subject": group.get("subject"), "note": group.get("note"),
        }, _GAP_NOT_NAMED)
    first, last = str(group.get("first") or ""), str(group.get("last") or "")
    day, _sep, time_of_day = last.partition(" ")
    span = first if first == last else (
        f"{first} to {time_of_day}" if first.startswith(day + " ") and time_of_day else f"{first} to {last}"
    )
    note = str(group.get("note") or "").strip()
    shown = note if note.startswith("(") else f"({note})"
    return (
        f"- {commits[0]} and {len(commits) - 1} more like it, {span} by {group.get('by')}: "
        f"{group.get('subject')} {shown} — {_GAP_NOT_NAMED}"
    )


def _put_hand_steps_section(lines: list[str], census: dict[str, Any] | None) -> None:
    """Make the published report carry every hand step of the census
    (S-105). The overseer's own section, when it wrote one, stays as it
    is; for each group of the census (steps of one shape, maker and batch;
    `report.hand_step_groups`) none of whose commits the section names, the
    runner adds one line saying the overseer did not name the gap, so no
    step goes unlisted (a census with no groups: one line per step). When
    the overseer wrote no section the runner writes it, directly after
    "Catalogue health". Edits *lines* in place."""
    start = next(
        (i for i, line in enumerate(lines)
         if line.startswith("## ") and _heading_name(line) == HAND_STEPS_SECTION),
        None,
    )
    if start is None:
        after = next(i for i, line in enumerate(lines) if line.startswith(f"## {_HAND_STEPS_AFTER}"))
        end = next((i for i in range(after + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
        lines[end:end] = [f"## {HAND_STEPS_SECTION}"]
        start = end
    body_at = start + 1
    end = next((i for i in range(body_at, len(lines)) if lines[i].startswith("## ")), len(lines))
    written = "\n".join(lines[body_at:end])
    added: list[str] = []
    keep_none = False
    if census is None:
        # CU-3 (u7c F2): a runner-built report from a run that never took the
        # census. True because the cursor only moves with a report that
        # carries one, so the next census covers this window as well.
        added.append(
            "- the census was not taken this run; the next report covers this "
            "window too"
        )
    elif census.get("state") != "ok":
        reason = str(census.get("reason") or "no reason given")
        added.append(
            f"- the census of hand steps could not be read ({reason}); "
            "nothing is claimed about this week's hand steps"
        )
    else:
        steps = [row for row in census.get("steps") or [] if isinstance(row, dict)]
        label = str(census.get("label") or "").strip()
        if label and label not in written:
            added.append(f"- window: {label}")
        total = int(census.get("total") or 0)
        groups = [row for row in census.get("groups") or [] if isinstance(row, dict)]
        if groups:
            # Health check 2026-12-07 (A3): the census groups every step of
            # the week by shape; a group the overseer explained by naming
            # any one of its commits is covered whole, and one it did not
            # gets ONE line with its count, not a line per step.
            for group in groups:
                commits = str(group.get("commits") or "").split()
                if commits and not any(commit in written for commit in commits):
                    added.append(_hand_step_group_line(group, commits))
        else:
            # A census taken before groups existed (a resumed run record).
            for step in steps:
                if str(step.get("commit")) not in written:
                    added.append(_hand_step_line(step, _GAP_NOT_NAMED))
            if total > len(steps):
                added.append(
                    f"- {total - len(steps)} more hand step(s) this week were not in the packet "
                    f"(it carries the newest {len(steps)})"
                )
        if total == 0:
            # 02 3a.10.8: an empty week reads `- none`, after the window
            # line. The model's own bare `- none` is re-appended below the
            # runner's lines; one is added only when the body had none.
            keep_none = True
            _drop_bare_none(lines, body_at)
            end = next((i for i in range(body_at, len(lines)) if lines[i].startswith("## ")), len(lines))
            added.append("- none")
    if added:
        lines[end:end] = added
        if not keep_none:
            _drop_bare_none(lines, body_at)
    elif not [line for line in lines[body_at:end] if line.strip()]:
        lines[end:end] = ["- none"]


def _in_short_note(
    *, dropped: int, staged: int, lines_dropped: int, items_not_landed: int,
) -> str | None:
    """W-294 (2026-11-14): the runner's plain sentence under the model's "In
    short" paragraph when some of the run's decisions did not land, or
    ``None`` when everything did. The model writes "In short" before the
    sheets are applied, so it describes what was intended; the run of
    2026-11-13 (0e8a885d) said three corrections were made when its own
    "Refused / could not do" list showed two dropped and the third had
    changed nothing."""
    parts: list[str] = []
    if dropped:
        parts.append(
            f"{dropped} of {staged} decision(s) were dropped before they reached the ledger"
        )
    if lines_dropped:
        parts.append(f"{lines_dropped} line(s) were left out because they would have been refused")
    if items_not_landed:
        parts.append(f"{items_not_landed} change(s) were refused when applied")
    if not parts:
        return None
    return (
        "Runner's note: the paragraph above was written before the changes were applied, "
        "and not all of them were made: " + "; ".join(parts) + ". Anything above that one "
        "of them would have changed is unchanged; each is named under Refused / could not do."
    )


def _put_skill_reference_lines(lines: list[str], facts: list[str]) -> None:
    """Keep pack facts in the declared Catalogue health section, once each."""
    if not facts:
        return
    start = next((i for i, line in enumerate(lines)
                  if line.startswith("## ") and _heading_name(line) == "Catalogue health"), None)
    if start is None:
        lines.extend(["", "## Catalogue health"])
        start = len(lines) - 1
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    present = set(lines[start + 1:end])
    lines[end:end] = [f"- {fact}" for fact in facts if f"- {fact}" not in present]
    _drop_bare_none(lines, start + 1)


def _finalize_model_report(
    path: Path, *, date: str, run_id: str, model: str, selected: tuple[str, ...],
    population_count: int, excluded: int, model_calls: int, guard: int,
    refusals: list[str], hooks: list[str] | None = None,
    user_model_lines: list[str] | None = None,
    questions: list[str] | None = None,
    notes: list[str] | None = None,
    decided: list[str] | None = None,
    hand_steps: dict[str, Any] | None = None,
    question_notes: list[str] | None = None,
    in_short_note: str | None = None,
    reference_lines: list[str] | None = None,
) -> str:
    """The published report: the model's own text, whole, with the
    runner's factual lines added. *in_short_note* (W-294) is the runner's
    sentence added under the model's "In short" paragraph when some of the
    run's decisions did not land: the model writes that paragraph before
    the sheets are applied, so on its own it describes what was intended. *notes* are runner lines for "Refused /
    could not do" that are not refusals of any decision (a dropped
    question, the report's own length); they are not counted as refused.
    *decided* (2026-09-28, follow-up 4) are runner lines for "Decided in
    the user's stead" (how many staged decisions were dropped).
    *question_notes* (follow-ups 2) are runner lines about asks that were
    KEPT (a wording note), put under "Questions for you" beside the
    questions, never under "Refused / could not do"."""
    lines = _validate_model_report(path)
    model_line_count = len(lines)
    if reference_lines:
        _put_skill_reference_lines(lines, reference_lines)
    runner_notes = list(notes or [])
    if model_line_count > _REPORT_LINE_GUIDE:
        runner_notes.append(
            f"report: ran to {model_line_count} lines (guide is {_REPORT_LINE_GUIDE})"
        )
    if not lines[0].startswith("# "):
        lines.insert(0, "")
    lines[0] = f"# Overseer report — {date}   run {run_id}   actor overseer   model {model}"
    examined_at = next(i for i, line in enumerate(lines) if line.startswith("## Examined")) + 1
    facts = [
        f"- Cases examined: {', '.join(selected) if selected else 'none'} ({len(selected)} of {population_count})",
        f"- {excluded} cases excluded: freeze hash mismatch",
        f"- Model calls this run: {model_calls} of the runaway guard {guard}",
    ]
    lines[examined_at:examined_at] = facts
    _drop_bare_none(lines, examined_at)
    if in_short_note:
        short_at = next(
            (i for i, line in enumerate(lines)
             if line.startswith("## ") and _heading_name(line) == IN_SHORT_SECTION),
            None,
        )
        if short_at is not None:
            short_end = next(
                (i for i in range(short_at + 1, len(lines)) if lines[i].startswith("## ")),
                len(lines),
            )
            while short_end > short_at + 1 and not lines[short_end - 1].strip():
                short_end -= 1
            lines[short_end:short_end] = ["", in_short_note]
    if decided:
        decided_at = next(
            i for i, line in enumerate(lines) if line.startswith("## Decided in the user's stead")
        ) + 1
        lines[decided_at:decided_at] = [f"- {item}" for item in decided]
        _drop_bare_none(lines, decided_at)
    refused_at = next(i for i, line in enumerate(lines) if line.startswith("## Refused / could not do")) + 1
    if refusals or runner_notes:
        lines[refused_at:refused_at] = [f"- {item}" for item in [*refusals, *runner_notes]]
        _drop_bare_none(lines, refused_at)
    if hand_steps is not None:
        _put_hand_steps_section(lines, hand_steps)
    if hooks:
        hooks_at = next(i for i, line in enumerate(lines) if line.startswith("## Hooks")) + 1
        lines[hooks_at:hooks_at] = [f"- {item}" for item in hooks]
        _drop_bare_none(lines, hooks_at)
    if questions:
        # S-68 ruling 2's equivalent for the overseer's own stuck work. The
        # runner's question joins the model's own, never replaces them.
        questions_at = next(
            i for i, line in enumerate(lines) if line.startswith("## Questions for you")
        ) + 1
        lines[questions_at:questions_at] = [f"- {item}" for item in questions]
        _drop_bare_none(lines, questions_at)
    if question_notes:
        notes_at = next(
            i for i, line in enumerate(lines) if line.startswith("## Questions for you")
        ) + 1
        notes_end = next(
            (i for i in range(notes_at, len(lines)) if lines[i].startswith("## ")), len(lines),
        )
        while notes_end > notes_at and not lines[notes_end - 1].strip():
            notes_end -= 1
        lines[notes_end:notes_end] = [f"- {item}" for item in question_notes]
        _drop_bare_none(lines, notes_at)
    user_model_at = next(i for i, line in enumerate(lines) if line.startswith("## User model")) + 1
    next_heading = next(
        (i for i in range(user_model_at, len(lines)) if lines[i].startswith("## ")),
        len(lines),
    )
    if user_model_lines:
        replacement = [f"- {item}" for item in user_model_lines]
    else:
        existing = [line for line in lines[user_model_at:next_heading] if line.strip()]
        replacement = existing or ["- none"]
    # S-117: readings are no longer asked about; the
    # section says once how the user corrects one when they choose to.
    replacement = [line for line in replacement if line.strip() != "- none"]
    replacement.append(f"- {READING_CORRECTION_LINE}")
    lines[user_model_at:next_heading] = replacement
    # No truncation (2026-09-24): the report is kept whole. Before, a report
    # over 60 lines lost model prose here to fit.
    return "\n".join(lines) + "\n"


def _record_push_failure(
    home: Path, report_path: Path, latest: Path, failure: str,
    journal: tuple[Path, str] | None = None,
) -> None:
    """Commit the post-boundary push outcome without leaving report files
    dirty. The run's journal (*journal*: its ledger path and text) rides
    the same commit, as it does every commit of a run (2026-09-24)."""
    lines = report_path.read_text(encoding="utf-8").splitlines()
    lines.insert(1, f"- {failure}")
    updated = "\n".join(lines) + "\n"
    paths = [report_path, latest] + ([journal[0]] if journal is not None else [])
    with intents.ledger_write(home):
        intent = intents.begin(
            home, "overseer-push-failure", paths,
            f"self-learn: overseer push failure {failure}",
        )
        for target in paths:
            intents.add_step(intent, target)
        fsops.atomic_write(report_path, updated, fsync=True)
        fsops.atomic_write(latest, updated, fsync=True)
        if journal is not None:
            journal[0].parent.mkdir(parents=True, exist_ok=True)
            fsops.atomic_write(journal[0], journal[1], fsync=True)
        intents.complete(intent)
        gitops.stage_and_commit(home, paths, intent.commit_subject, None)
        intents.finish(intent)


def _validate_findings(
    data: dict[str, Any], selected: tuple[str, ...], *, offered_receipts: set[tuple] | None = None,
    name_unexamined: bool = True,
) -> tuple[list[dict[str, Any]], tuple[str, ...], list[str]]:
    """Validate findings.yaml ENTRY BY ENTRY (2026-09-27, run a3c1df7c; the
    user's words: "Make the fix."): a malformed finding costs that finding,
    not the run. Each failed entry is dropped and named in one runner line
    for "Refused / could not do" -- by its ordinal and, when it names a
    selected case, that case id; never its text. A selected case left with
    no valid `examined` finding is NOT examined this run: it is named too,
    and left out of the examined ids the caller advances coverage with.
    Only a file that is not a mapping holding just a findings list still
    refuses the run. Answers ``(clean, examined_ids, dropped_lines)``,
    *examined_ids* in the selection's order. With *name_unexamined* false
    the "not examined" lines are left to the caller
    (:func:`_examined_with_successors`, which first credits a selected case
    the run decided through a successor)."""
    findings = data.get("findings")
    if set(data) != {"findings"} or not isinstance(findings, list):
        raise OverseerError("findings.yaml: expected only a findings list")
    clean: list[dict[str, Any]] = []
    examined: set[str] = set()
    dropped: list[str] = []
    for ordinal, finding in enumerate(findings, start=1):
        case_id = finding.get("case") if isinstance(finding, dict) else None
        label = (
            f"finding {ordinal} (case {case_id})"
            if isinstance(case_id, str) and case_id in selected
            else f"finding {ordinal}"
        )
        problem: str | None = None
        if not isinstance(finding, dict) or set(finding) - set(FINDING_KEYS):
            problem = "an entry permits case, kind, text, and ref only"
        elif case_id not in selected:
            problem = "names a case not selected this run"
        elif finding.get("kind") not in FINDING_KINDS:
            problem = "kind must be examined or dependency-moved"
        elif not isinstance(finding.get("text"), str) or not finding["text"].strip():
            problem = "a finding needs non-empty text"
        elif finding["kind"] == "dependency-moved" and not isinstance(finding.get("ref"), str):
            problem = "dependency-moved needs a ref"
        elif "holds" in finding and not isinstance(finding.get("holds"), bool):
            # Humane UI lane 5: the optional verdict is true or false only.
            problem = "holds must be true or false"
        elif "acted_on" in finding:
            ref = finding["acted_on"]
            citation_problem = None
            if not report_impacts.valid_reference(ref):
                citation_problem = "malformed answer citation"
            elif offered_receipts is not None and tuple(ref[k] for k in report_impacts.SOURCE_KEYS) not in offered_receipts:
                citation_problem = "answer reference absent from the run inputs"
            if citation_problem:
                dropped.append(f"{label}: ignored {citation_problem}")
                finding = {k: v for k, v in finding.items() if k != "acted_on"}
        if problem is not None:
            dropped.append(f"{label}: dropped — {problem}")
            continue
        assert isinstance(finding, dict)
        if finding["kind"] == "examined":
            examined.add(cast(str, case_id))
        clean.append(dict(finding))
    if name_unexamined:
        dropped.extend(_unexamined_line(case_id) for case_id in selected if case_id not in examined)
    return clean, tuple(case_id for case_id in selected if case_id in examined), dropped


def _unexamined_line(case_id: str, attempted: str | None = None) -> str:
    if attempted is not None:
        return (
            f"case {case_id}: not decided — its successor {attempted} was dropped or only "
            "drafted this run, so the case stands as it was; coverage not advanced for it"
        )
    return f"case {case_id}: not examined — no valid examined finding; coverage not advanced for it"


def _examined_with_successors(
    selected: tuple[str, ...], examined: tuple[str, ...],
    kept: Mapping[str, str], attempted: Mapping[str, str],
) -> tuple[tuple[str, ...], list[str]]:
    """Health check 2026-12-07 (A1): the selected cases this run examined,
    and the lines naming those it did not.

    A selected case is examined when it has a valid ``examined`` finding OR
    when a successor this run kept supersedes it (*kept*: predecessor ->
    successor file). The phase-B prompt tells the overseer that what it
    found about a parked case goes in its successor, not in a finding, so a
    selected parked case it decided has no finding by design; before this,
    every such case was reported "not examined -- no valid examined
    finding" in the same report that said it was decided (12-06, 11-29,
    11-22, 11-08 ...), and its stratum's coverage was not advanced. A case
    whose successor was staged but not kept (*attempted*) is said to be
    undecided, naming that file; any other is "not examined" as before.
    Answers ``(examined_ids, lines)``, ids in the selection's order."""
    done = set(examined) | {case_id for case_id in selected if case_id in kept}
    lines = [
        _unexamined_line(case_id, attempted.get(case_id))
        for case_id in selected if case_id not in done
    ]
    return tuple(case_id for case_id in selected if case_id in done), lines


def review_counts(
    data: dict[str, Any], clean: list[dict[str, Any]], *, parsed: bool = True,
    withheld: bool = False,
) -> dict[str, int | None]:
    """The week's review in counts (humane UI lane 5, 02 §3a.13a), from
    findings.yaml as written (*data*) and the findings the runner kept
    (*clean*): ``examined`` (kept examined findings), ``agreed`` and
    ``disagreed`` (of those, ``holds: true`` and ``holds: false``),
    ``no_verdict`` (examined findings without ``holds``), and
    ``findings_dropped``: the findings the overseer wrote this week that the
    runner dropped (malformed, or naming a case not selected).
    ``findings_dropped`` is ``None`` when the file did not parse or was
    withheld by the secret scan (blanked before it was read), so its
    entries cannot be counted."""
    examined = [f for f in clean if f.get("kind") == "examined"]
    raw = data.get("findings") if isinstance(data, dict) else None
    written = len(raw) if isinstance(raw, list) else None
    if not parsed or withheld or written is None:
        dropped: int | None = None
    else:
        dropped = written - len(clean)
    return {
        "examined": len(examined),
        "agreed": sum(1 for f in examined if f.get("holds") is True),
        "disagreed": sum(1 for f in examined if f.get("holds") is False),
        "no_verdict": sum(1 for f in examined if not isinstance(f.get("holds"), bool)),
        "findings_dropped": dropped,
    }


def _validate_notices(
    data: object, known_paths: Iterable[str],
    is_done: Callable[[str, str, str | None], bool] | None = None,
) -> tuple[list[dict[str, str]], list[str]]:
    """Validate notices.yaml ENTRY BY ENTRY (S-106), as findings are:
    a notice that breaks a rule costs that notice, never the run, and each
    drop is named in one runner line for "Refused / could not do" -- by its
    ordinal only, never its text. A file that is not a mapping holding just a
    notices list drops whole. A project must be one of *known_paths* (real
    paths the ledger knows, :func:`notices.known_projects`): a model cannot
    point a notice at a directory the ledger has never heard of. Answers
    ``(kept, dropped_lines)``; each kept entry is ``{project, text[, case]}``
    with the project as a real path and the text's whitespace collapsed to
    single spaces (a wrapped block scalar is one line). At most
    :data:`notices.MAX_PER_RUN` are kept; the rest are dropped and counted.
    *is_done(project, text, case)* answers whether a person already marked
    that notice done (its key is the case when one is named, else the words):
    it is dropped and said so, in the report's "Refused / could not do"
    (cures lane CU-6)."""
    if not isinstance(data, dict) or set(data) != {"notices"} or not isinstance(data["notices"], list):
        return [], ["notices.yaml: dropped — expected only a notices list"]
    known = {str(path) for path in known_paths}
    kept: list[dict[str, str]] = []
    dropped: list[str] = []
    seen: set[tuple[str, str]] = set()
    for ordinal, entry in enumerate(data["notices"], start=1):
        label = f"notice {ordinal}"
        problem: str | None = None
        project = text = ""
        if not isinstance(entry, dict) or set(entry) - set(NOTICE_KEYS):
            problem = "an entry permits project, text, and case only"
        elif not isinstance(entry.get("project"), str) or not entry["project"].strip():
            problem = "a notice needs a project path"
        else:
            project = os.path.realpath(Path(entry["project"].strip()).expanduser())
            raw_text = entry.get("text")
            # A wrapped block scalar holds a line break in the middle of one
            # sentence: join the lines with single spaces, so a model that
            # wraps its words still gets its notice (the printed line is one).
            text = " ".join(raw_text.split()) if isinstance(raw_text, str) else ""
            if project not in known:
                problem = "project is not one of the projects in projects.yaml"
            elif scan.scan(project):
                # The run record is secret-scanned whole and a hit refuses the
                # run; a notice's path must never be the thing that does it.
                problem = "the secret scan matched the project path"
            elif (reason := project_notices.text_problem(text)) is not None:
                problem = reason
            elif entry.get("case") is not None and not (
                isinstance(entry["case"], str) and _CASE_ID_RE.match(entry["case"])
            ):
                problem = "case must be a case-… id"
            elif is_done is not None and is_done(project, text, entry.get("case")):
                problem = "already marked done"
            elif (project, text) in seen:
                problem = "the same notice twice"
            elif len(kept) >= project_notices.MAX_PER_RUN:
                problem = f"more than {project_notices.MAX_PER_RUN} notices in one run"
        if problem is not None:
            dropped.append(f"{label}: dropped — {problem}")
            continue
        seen.add((project, text))
        row = {"project": project, "text": text}
        if isinstance(entry, dict) and isinstance(entry.get("case"), str):
            row["case"] = entry["case"]
        kept.append(row)
    return kept, dropped


def _read_notices(
    stage: Path, withheld: dict[str, str], known_paths: Iterable[str],
    is_done: Callable[[str, str, str | None], bool] | None = None,
) -> tuple[list[dict[str, str]], list[str]]:
    """The run's project notices from the stage's optional notices.yaml, and
    the runner lines for what was dropped. Never raises and never costs the
    run: no file is no notices; a file that does not parse, cannot be read or
    was withheld by the secret scan drops every notice and says so;
    :func:`_validate_notices` drops one entry at a time."""
    path = stage / NOTICES_FILE
    lines: list[str] = []
    if NOTICES_FILE in withheld:
        return [], [
            f"{NOTICES_FILE}: withheld — the secret scan matched {withheld[NOTICES_FILE]}: "
            "every notice dropped"
        ]
    if not path.is_file():
        return [], lines
    try:
        data: object = _yaml_mapping(path)
    except OverseerError as exc:
        return [], [f"{exc}: every notice dropped"]
    kept, dropped = _validate_notices(data, known_paths, is_done)
    return kept, [*lines, *dropped]


def _write_project_notices(home: Path, manifest: dict[str, Any]) -> int:
    """Put the run record's project notices where a session in each project
    will see them (:mod:`notices`: the cache, never the ledger). Idempotent:
    the same words for the same project are the same notice, so a resumed run
    that writes them again changes nothing, and a notice a person marked done
    stays done. Never raises. Answers how many rows were offered."""
    rows = manifest.get("notices")
    if not isinstance(rows, list):
        return 0
    run_id = manifest.get("run_id")
    offered = 0
    for row in rows:
        if not (isinstance(row, dict) and isinstance(row.get("project"), str) and isinstance(row.get("text"), str)):
            continue
        offered += 1
        case = row.get("case") if isinstance(row.get("case"), str) else None
        project_notices.add(
            home, project=row["project"], text=row["text"],
            source=project_notices.SOURCE_OVERSEER,
            key=project_notices.overseer_key(row["text"], case), case=case,
            run=run_id if isinstance(run_id, str) else None,
        )
    return offered


def _registered_labels(home: Path, paths: Iterable[str]) -> dict[str, str]:
    """projects.yaml's ``registered`` for each project (S-112): its
    project registration's mode (``git``/``plain``); ``removed`` when a
    ``host remove`` took it out (the user's undo, which stands: the runner
    refuses to register it again, gate r1 MAJOR 1); else ``no``. The
    registry and the ledger's history are each read once. Never raises: an
    unreadable registry reads ``unknown`` for every row, an unreadable
    history ``unknown`` for each unregistered one."""
    paths = list(paths)
    try:
        hosts = hosts_mod.load_hosts(home)
    except hosts_mod.HostsError:
        return {path: "unknown" for path in paths}
    try:
        removed: dict[str, tuple[str, str]] | None = hosts_mod.removed_hosts(home)
    except hosts_mod.HostsError:
        removed = None
    out: dict[str, str] = {}
    for path in paths:
        real = os.path.realpath(path)
        if hosts_mod.is_project_host(hosts, path):
            out[path] = hosts.project_modes.get(names.registration_key(real), "git")
        elif removed is None:
            out[path] = "unknown"
        elif names.registration_key(real) in removed:
            out[path] = "removed"
        else:
            out[path] = "no"
    return out


def _validate_registrations(
    data: object, known_cases: Iterable[str]
) -> tuple[list[dict[str, str]], list[str]]:
    """Validate hosts.yaml (S-112) ENTRY BY ENTRY, as notices are: a
    bad entry costs that entry, named by its ordinal (never its text) in
    one runner line for "Refused / could not do". Shape only: the path's
    own checks (an existing directory inside the user's home or a root listed in hosts.extra_roots, not the
    ledger or the cache, not registered) run when the record executes
    (:func:`hosts.registration_problem`), against the registry as it is
    then. Each kept entry is ``{path, case, why}``; a request for git mode
    is refused (registering a repository in git mode stays the user's)."""
    if not isinstance(data, dict) or set(data) != {"registrations"} or not isinstance(data["registrations"], list):
        return [], [f"{HOSTS_FILE}: dropped — expected only a registrations list"]
    known = set(known_cases)
    kept: list[dict[str, str]] = []
    dropped: list[str] = []
    seen: set[str] = set()
    for ordinal, entry in enumerate(data["registrations"], start=1):
        label = f"host registration {ordinal}"
        problem: str | None = None
        path = why = ""
        if not isinstance(entry, dict) or set(entry) - set(REGISTRATION_KEYS):
            problem = "an entry permits path, case, why and mode only"
        elif entry.get("mode") not in (None, "plain"):
            problem = (
                "only plain mode: registering a repository in git mode stays the user's"
                if entry.get("mode") == "git" else "mode must be plain"
            )
        elif not isinstance(entry.get("path"), str) or not entry["path"].strip():
            problem = "a registration needs a path"
        else:
            path = entry["path"].strip()
            raw_why = entry.get("why")
            why = " ".join(raw_why.split()) if isinstance(raw_why, str) else ""
            case = entry.get("case")
            if not os.path.isabs(path):
                problem = "path must be absolute"
            elif scan.scan(path) or scan.scan(why):
                problem = "the secret scan matched it"
            elif not why:
                problem = "a registration needs a why"
            elif len(why) > REGISTRATION_WHY_MAX:
                problem = f"why is longer than {REGISTRATION_WHY_MAX} characters"
            elif not (isinstance(case, str) and _CASE_ID_RE.match(case)):
                problem = "case must be a case-… id"
            elif case not in known:
                problem = "case is not a case in the ledger"
            elif os.path.realpath(path) in seen:
                problem = "the same path twice"
            elif len(kept) >= hosts_mod.MAX_REGISTRATIONS_PER_RUN:
                problem = f"more than {hosts_mod.MAX_REGISTRATIONS_PER_RUN} registrations in one run"
        if problem is not None:
            dropped.append(f"{label}: dropped — {problem}")
            continue
        seen.add(os.path.realpath(path))
        kept.append({"path": path, "case": cast(str, entry["case"]), "why": why})
    return kept, dropped


def _read_registrations(
    stage: Path, withheld: dict[str, str], known_cases: Iterable[str]
) -> tuple[list[dict[str, str]], list[str]]:
    """The run's plain project registrations from the stage's optional
    hosts.yaml, and the runner lines for what was dropped. Never raises and
    never costs the run: no file is none; a file that does not parse or was
    withheld by the secret scan drops every entry and says so."""
    if HOSTS_FILE in withheld:
        return [], [
            f"{HOSTS_FILE}: withheld — the secret scan matched {withheld[HOSTS_FILE]}: "
            "every registration dropped"
        ]
    path = stage / HOSTS_FILE
    if not path.is_file():
        return [], []
    try:
        data: object = _yaml_mapping(path)
    except OverseerError as exc:
        return [], [f"{exc}: every registration dropped"]
    return _validate_registrations(data, known_cases)


def _registered_by_run(home: Path, path: str, run_id: str) -> bool:
    """Whether this run's own ledger commit registered *path* (a resume
    after the registration committed and before the record did)."""
    subject = f"self-learn: host add project {os.path.realpath(path)}"
    try:
        proc = procs.run_bounded(
            ["git", "-C", str(home), "log", "--format=%s", "--fixed-strings",
             f"--grep={_registration_run_line(run_id)}", "--", "hosts.yaml"],
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0 and subject in proc.stdout.splitlines()


def _registration_run_line(run_id: str) -> str:
    return f"Overseer run {run_id}"


#: What the undo needs once a lesson is routed into the new host (``host
#: remove`` then refuses, naming the routed records), and that it stands.
_REGISTRATION_UNDO_ROUTED = (
    f"{hosts_mod.UNDO_ROUTED_CLAUSE}; "
    "a removed host is never registered again by self-learn"
)


def _registration_note(run_id: str, row: dict[str, Any], real: str) -> str:
    return (
        "Registered in plain mode by the overseer, under decision 5: self-learn "
        "registers a project in plain mode on its own (it writes only files git "
        "ignores there and never commits or pushes).\n\n"
        f"{_registration_run_line(run_id)}, {row['case']}: {row['why']}\n\n"
        f"Undo: self-learn host remove {real} --project ({_REGISTRATION_UNDO_ROUTED})."
    )


def _host_line(row: dict[str, Any]) -> str:
    real = os.path.realpath(str(row["path"]))
    return (
        f"[host registered] {real} as a plain project ({row['case']}: {row['why']}); "
        f"undo: `self-learn host remove {real} --project` ({_REGISTRATION_UNDO_ROUTED})"
    )


def _policy_lines(home: Path, since: str | None) -> tuple[list[str], list[str]]:
    """The host policy's switches since *since* as "Decided in the user's
    stead" lines, each with its undo (S-112, gate r1 MINOR 1: the
    policy decides in the user's stead too), and a runner note when the
    ledger's history cannot be read. Never raises."""
    try:
        commits = hosts_mod.policy_commits(home, since)
    except hosts_mod.HostsError as exc:
        return [], [f"the host policy's switches since the last run could not be listed: {exc}"]
    return [
        f"[host mode set by the policy] {row['kind']} {row['path']} {row['old']} → {row['new']} "
        f"({hosts_mod.POLICY_RULE}, {hosts_mod.POLICY_STATEMENT}; ledger commit {row['commit']}); "
        f"undo: {row['undo']}"
        for row in commits
    ], []


def _register_hosts(home: Path, manifest: dict[str, Any], runner_notes: list[str]) -> list[str]:
    """Register each of the record's plain project registrations
    (S-112, decision 5) through :func:`hosts.register_plain_project`
    (self-learn's own act: the commit says ``By: overseer``, whatever shell
    started the run) and answer the report's "Decided in the user's stead"
    lines, one per registration made, each with the command that undoes it.
    A refused one (:func:`hosts.registration_problem`, or ``host add``'s own
    refusal) is a line appended to *runner_notes* ("Refused / could not
    do"); nothing is written for it. Each row keeps its outcome (``result``
    ``registered``/``refused`` and ``reason``), so a resume reports the
    same outcome without asking again; a row a resume finds already
    registered by this run's own commit reads ``registered``. Never raises."""
    rows = manifest.get("registrations")
    if not isinstance(rows, list):
        return []
    run_id = str(manifest.get("run_id") or "")
    lines: list[str] = []
    for ordinal, row in enumerate(rows, start=1):
        if not (isinstance(row, dict) and isinstance(row.get("path"), str)
                and isinstance(row.get("case"), str) and isinstance(row.get("why"), str)):
            continue
        if row.get("result") not in ("registered", "refused"):
            real = os.path.realpath(row["path"])
            try:
                problem = hosts_mod.registration_problem(home, row["path"])
                if problem is not None and _registered_by_run(home, real, run_id):
                    row["result"], row["reason"] = "registered", None
                elif problem is not None:
                    row["result"], row["reason"] = "refused", problem
                else:
                    hosts_mod.register_plain_project(
                        home, row["path"], note=_registration_note(run_id, row, real),
                    )
                    row["result"], row["reason"] = "registered", None
            except Exception as exc:  # noqa: BLE001 -- one registration never costs the run
                row["result"], row["reason"] = "refused", " ".join(str(exc).split())[:300]
        if row["result"] == "registered":
            lines.append(_host_line(row))
        else:
            runner_notes.append(
                f"host registration {ordinal} ({os.path.realpath(row['path'])}): "
                f"refused — {row.get('reason') or 'no reason given'}"
            )
    return lines


def _coverage_text(
    previous: dict[str, Any], selection: dict[str, Any], week_rows: list[dict[str, Any]],
    offered: list[dict[str, Any]], now_dt: datetime, trigger: str,
) -> str:
    coverage = population_mod.coverage_update(previous, selection, week_rows, offered, now=now_dt)
    if not _counts_as_week_review(trigger):
        # The user's choice (2026-09-24, "No, Sunday still runs"): a manual
        # run's coverage of the cases it examined is written as usual, but
        # `last_run_at` -- the field `week_done`, `previous_run_exists`,
        # `last_run_iso` and the next population window read as "the
        # week's review" -- stays where the last counted run left it.
        coverage["last_run_at"] = previous.get("last_run_at")
    return population_mod.render_coverage(coverage)


#: S-76: the drop line of a successor that is not a reconsider and names a
#: case outside the verified parked queue.
_NOT_PARKED_TEXT = (
    "supersedes must name a verified parked case (only a kind: reconsider "
    "successor may correct a case that is not parked)"
)


#: S-76 (2026-10-05, the coordinator's fold after the gate's risk 1): the
#: `cases.ACTORS` whose NON-parked cases a reconsider may supersede. Before
#: S-76 the overseer could never supersede a case a person recorded,
#: because such a case is never in the parked queue; this keeps it so.
#: Every other actor value -- `human`, or anything outside the closed set
#: -- is refused.
_CORRECTABLE_ACTORS = frozenset({"steward", "overseer"})


def _reconsider_predecessor_problem(
    home: Path, data: dict[str, Any], parked: set[str]
) -> str | None:
    """S-76: why a staged ``kind: reconsider`` successor may not supersede
    the case it names, or ``None``.

    The predecessor must exist, pass its own freeze hash, and cover every
    record the successor names -- `cases.require_reconsider_predecessor`,
    the half of `cases.require_reconsider_case` that can be asked before
    the reconsider case exists, so this is the coverage apply time will
    demand, one copy of it. It must also not be superseded already (a
    case is superseded once; `cases.record` refuses the second at apply
    time, and saying so here costs the pair instead of a late refusal).
    A predecessor outside the verified parked queue (*parked*) must also
    have been recorded by the steward or the overseer
    (:data:`_CORRECTABLE_ACTORS`): a person's decision is never superseded
    by a reconsider."""
    supersedes = data.get("supersedes")
    records = data.get("records")
    if not isinstance(supersedes, str) or not supersedes:
        return "a reconsider must name the case it corrects in supersedes"
    if not isinstance(records, list) or not all(isinstance(rid, str) for rid in records):
        return "records must be a list of record ids"
    try:
        predecessor = cases.require_reconsider_predecessor(home, supersedes, records)
    except (cases.CaseError, OSError, ValueError, YAMLError) as exc:
        return f"supersedes {supersedes}: {_case_rule(exc)}"
    if predecessor.get("superseded_by"):
        return (
            f"supersedes {supersedes}, which is already superseded by "
            f"{predecessor['superseded_by']} (a case is superseded once)"
        )
    actor = predecessor.get("actor")
    if supersedes not in parked and actor not in _CORRECTABLE_ACTORS:
        return (
            f"supersedes {supersedes}, a case recorded by actor {actor!r}: a "
            "reconsider corrects only a case the steward or the overseer "
            "recorded, never a person's decision"
        )
    return None


def _validate_successor(path: Path, parked: set[str], home: Path) -> None:
    """A staged successor case's own rules, before anything is applied.

    S-76 (2026-10-05): a ``kind: reconsider`` successor may supersede a
    case that is NOT parked -- an earlier decision it is correcting --
    provided that case covers the same records, has not been superseded,
    passes its freeze hash, and was recorded by the steward or the
    overseer (:func:`_reconsider_predecessor_problem`); whether this run
    selected that case is deliberately not checked (it may lie outside
    the population window). Before, every successor had
    to name a parked case, so the overseer could not retry a decision that
    failed once to apply: run `03a07173`'s reconsider of `case-5257d97d`
    (a resolution whose route was refused at apply, which had already
    consumed the parked case) was dropped here. Every other successor
    still supersedes only a verified parked case."""
    data = _yaml_mapping(path)
    required: set[str] = set(SUCCESSOR_CASE_FIELDS)
    missing = sorted(required - set(data))
    if missing:
        raise OverseerError(f"{path.name}: missing successor field(s) {missing!r}")
    if data.get("kind") == "reconsider":
        problem = _reconsider_predecessor_problem(home, data, parked)
        if problem is not None:
            raise OverseerError(f"{path.name}: {problem}")
    elif not isinstance(data.get("supersedes"), str):
        # 2026-10-05 (the gate, pre-existing): a list or a mapping here
        # raised TypeError (unhashable) at the `in parked` test below,
        # which the pair loop does not catch, so it ended the run.
        raise OverseerError(
            f"{path.name}: supersedes must name one case id, not a "
            f"{type(data.get('supersedes')).__name__}"
        )
    elif data.get("supersedes") not in parked:
        raise OverseerError(f"{path.name}: {_NOT_PARKED_TEXT}")
    if data.get("kind") == "parked" or data.get("outcome") == "parked":
        raise OverseerError(f"{path.name}: a decision successor cannot remain parked")


def _refuse_doomed_reconsider(
    case_file: Path, predecessor: str | None, preview: batch.DryRunResult
) -> None:
    """The gate's risk 2 (2026-10-05): a ``kind: reconsider`` pair whose
    preview refuses ANY of its lines is dropped at phase B. Recorded, it
    would supersede its predecessor (a case is superseded once) and then
    change nothing -- e.g. a `reject` of a lesson routed to a hook, which
    `verbs` refuses by name ("a hook route is corrected by hand"; a
    reference route was refused the same way until 2026-10-06). Dropped,
    the predecessor stays open for a better correction.
    The raise names every refused line, and the pair loop puts it in
    "Refused / could not do" and the run journal, so a drop is never
    silent. Only reconsider pairs are doomed by ANY refused line. The
    other two kinds answer a preview's refusal differently, in the pair
    loop after this check: a maintenance pair with a refused line is not
    recorded (`_refuse_doomed_maintenance`), and a resolution pair loses
    just its refused lines while the rest stands
    (`_drop_preview_refused`; an all-refused sheet is left whole, because
    the case is the decision itself).

    A refusal of a retried kind (`batch.RETRIED_REFUSAL_KINDS`: `git`,
    `target-busy`) does not doom the pair (the coordinator's ruling,
    2026-10-05): S-68 retries such a line on a later attempt rather than
    giving up on it, so a pair whose only refusals are of those kinds is
    recorded and goes through the normal retry path."""
    if _yaml_mapping(case_file).get("kind") != "reconsider":
        return
    refused = [
        item for item in preview.items
        if item.state == "would-refuse" and item.kind not in batch.RETRIED_REFUSAL_KINDS
    ]
    if not refused:
        return
    lines = "; ".join(
        f"item {item.n} ({item.verb} {item.id}) would be refused"
        + (f" [{item.kind}]" if item.kind else "")
        + (f": {item.detail}" if item.detail else "")
        for item in refused
    )
    raise OverseerError(
        f"{case_file.name}: a reconsider whose preview refuses a line is not recorded, "
        f"so {predecessor} is not superseded by a decision that would change nothing "
        f"— {lines}"
    )


def _preview_refusals(preview: batch.DryRunResult) -> list[batch.DryRunItem]:
    """The preview items that say ``would-refuse`` and that nothing will
    retry: a refusal of a retried kind (`batch.RETRIED_REFUSAL_KINDS`) is git
    or lock trouble that often clears, so it is left to the S-68 retry path
    exactly as `_refuse_doomed_reconsider` leaves it.

    The preview carries what each earlier line does to the ledger forward
    (`batch._dry_run_items`), so a refusal after one is believed. Two
    exceptions go ahead to apply, because the refusal may not be met there: a
    line whose lesson an earlier line of the sheet failed to reach for git or
    lock trouble, and one after a ``premises`` line of its lesson, which may
    put back a host file the preview still reads as it is."""
    unsure: set[str] = set()
    refused = []
    for item in preview.items:
        retried = item.state == "would-refuse" and item.kind in batch.RETRIED_REFUSAL_KINDS
        if item.state == "would-refuse" and not retried and item.id not in unsure:
            refused.append(item)
        if retried or item.verb == "premises":
            unsure.add(item.id)
    return refused


def _preview_refusal_line(sheet_name: str, item: batch.DryRunItem) -> str:
    """One "Refused / could not do" line for an item whose preview said it
    would be refused: which item it is and the preview's own reason, bounded
    and secret-scanned like a failure note's detail."""
    text = f"{sheet_name} item {item.n} ({item.verb} {item.id}): not applied — its preview said it would be refused"
    if item.kind:
        text += f" [{item.kind}]"
    detail = _failure_detail(item.detail)
    if detail:
        text += f": {detail}"
    return text


def _refuse_doomed_maintenance(
    case_file: Path, sheet_name: str, preview: batch.DryRunResult
) -> None:
    """S-101: a ``kind: maintenance`` pair whose preview
    refuses one of its lines is not recorded (a maintenance case describes a
    catalogue change; recorded, it would claim a change its sheet cannot make).
    The raise names every refused line; the pair loop puts it in "Refused /
    could not do" and the run journal, so a drop is never silent."""
    refused = _preview_refusals(preview)
    if not refused:
        return
    lines = "; ".join(_preview_refusal_line(sheet_name, item) for item in refused)
    raise OverseerError(
        f"{case_file.name}: a catalogue change whose preview refuses a line is "
        f"not recorded — {lines}"
    )


def _drop_preview_refused(
    sheet_file: Path,
    sheet: batch.Sheet,
    preview: batch.DryRunResult,
    home: Path,
    stage: Path,
) -> tuple[batch.Sheet, list[str]]:
    """S-101: an item whose preview says ``would-refuse`` is
    NOT applied. It is taken out of the staged sheet before the sheet's
    identity is frozen into the run record, and answered with one "Refused /
    could not do" line carrying the preview's reason. The sheet's other
    items go ahead.

    A sheet whose every item is refused is left whole and says nothing here:
    a successor case is the decision itself ("refused lines and all", as
    `_refuse_doomed_reconsider` says), a sheet cannot be empty, and the
    apply-time refusal of each line is reported with its own reason, as it
    was before. Returns the sheet to record and the lines to report; a
    sheet with no refused item comes back unchanged."""
    refused = _preview_refusals(preview)
    if not refused:
        return sheet, []
    lines = [_preview_refusal_line(sheet_file.name, item) for item in refused]
    refused_ns = {item.n for item in refused}
    data = _yaml_mapping(sheet_file)
    kept_indexes = [
        index for index, _row in enumerate(data.get("items") or [], start=1)
        if index not in refused_ns
    ]
    if not kept_indexes:
        return sheet, []
    rows = data.get("items") or []
    data["items"] = [rows[index - 1] for index in kept_indexes]
    _write_stage(stage, sheet_file, _yaml_text(data))
    return batch.load_sheet(sheet_file, home=home), lines


def _uncovered_moved_by(home: Path, case_data: object) -> frozenset[str]:
    """W-296 (2026-11-14): the lessons a staged ``kind: maintenance`` case
    names that are placed and that no case a reconsider could supersede
    covers -- the ones whose `route` line the runner applies as a reroute
    (`batch._resolution_reroute_for`, the overseer's move of a lesson placed
    before decisions were recorded). Any other case kind: none."""
    if (
        not isinstance(case_data, dict) or case_data.get("kind") != "maintenance"
        or case_data.get("supersedes")
    ):
        return frozenset()
    return frozenset(
        str(rid) for rid in case_data.get("records") or []
        if batch.uncovered_placed(home, str(rid))
    )


def _is_maintenance_pair(case_file: Path) -> bool:
    """Which validator a staged case takes (E3b, D-AUTHOR §2.8): the lone
    ``case.yaml`` always, and a named ``case-<name>.yaml`` whose ``kind`` is
    ``maintenance`` -- a catalogue change (a shortening, a merge, a lesson no
    correctable case covers), which decides no parked case and supersedes
    none. Every other named case is a successor."""
    return case_file.name == "case.yaml" or _yaml_mapping(case_file).get("kind") == "maintenance"


#: E3b fold (gate R1): every sheet key that names a lesson a verb changes
#: or reads -- the classification `tests/test_steward_ledger_hold.py`'s
#: `_SHEET_KEYS` keeps for the steward's hold.
_LESSON_KEYS = ("id", "new_id", "target", "text_from")


def _held_pair_problem(
    label: str, lines: list[dict], held: dict[str, list[dict]], predecessor: str | None
) -> str | None:
    """E3b fold (gate R1, S-81 for the overseer's own pairs): a pair whose
    sheet touches a lesson an open parked case is waiting on -- through any
    line's `id`, `new_id`, `target`, `text_from` or `also` -- is dropped
    unless the pair IS that parked case's successor (it supersedes one of
    the cases holding the lesson). Before, a named maintenance pair could
    replace such a lesson: the parked case stayed open on a superseded id,
    and a pending successor was not held, so the steward could decide it.
    A successor of one parked case could likewise change a lesson another
    parked case holds (nothing checks a successor's sheet against its
    records). A parked case is decided through its own successor."""
    for line in lines:
        named = [line.get(key) for key in _LESSON_KEYS]
        also = line.get("also")
        named += also if isinstance(also, list) else []
        for rid in (str(value) for value in named if value):
            rows = held.get(rid)
            holders = sorted({str(row.get("case")) for row in rows or []})
            if holders and predecessor not in holders:
                return (
                    f"{label}: touches {rid}, which the open parked case(s) "
                    f"{', '.join(holders)} hold for your decision -- decide it through "
                    "that parked case's successor (a case whose supersedes names it), "
                    "not through another case"
                )
    return None


def _pair_rules_problem(
    case_file: Path, sheet: batch.Sheet, home: Path, *,
    held: dict[str, list[dict]] | None = None, predecessor: str | None = None,
) -> str | None:
    """The rules a pair breaks that need its case and its sheet together:
    the S-81 hold over the pair's lessons (E3b fold, `_held_pair_problem`;
    *held* is `cases.held_lessons` read once for the run's phase B), U3b's
    always-loaded combined test (the steward's rule, one copy), then E3b's
    two `replace` rules (`cases.replace_items_problem`: every lesson a
    replace line changes is in the case's records, and the case accounts
    for the old text in `decision.rewrite`), and the same first rule for a
    `restate` line (`_restate_items_problem`)."""
    case_data = _yaml_mapping(case_file)
    lines = [{"id": item.id, "verb": item.verb, **item.fields} for item in sheet]
    return _held_pair_problem(
        case_file.name, lines, held if held is not None else {}, predecessor
    ) or always_loaded.route_problem(
        case_data, lines,
        resolve=always_loaded.proposal_resolver(home),
        placement=always_loaded.placement_resolver(home),
        label=case_file.name,
    ) or cases.replace_items_problem(
        case_data, lines, label=case_file.name
    ) or _restate_items_problem(case_data, lines, label=case_file.name)


def _restate_items_problem(case_data: dict, lines: list[dict], *, label: str) -> str | None:
    """A `restate` line's lesson is one of the case's records: the case is the
    account of why the rejected lesson gets a corrected version, so it must
    name that lesson (the case writer's own `replace` rule, for `restate`)."""
    records = {str(rid) for rid in case_data.get("records") or []}
    for line in lines:
        if line.get("verb") == "restate" and str(line.get("id")) not in records:
            return (
                f"{label}: a restate line names {line.get('id')}, which the case does not "
                "name in its records -- the case must cover every lesson it restates"
            )
    return None


def _validate_maintenance_case(path: Path) -> None:
    """A9 / O-7.3: the case paired with a CASELESS sheet is a catalogue
    change, not a decision on a delegated question, so its `kind` must be
    `maintenance`. E3b (D-AUTHOR §2.8): a NAMED pair whose case is
    `kind: maintenance` is validated here too (`_is_maintenance_pair`), so
    the overseer may write several catalogue changes in one run, each in its
    own pair, beside its successors.

    The caseless half of O-7.3 ("refuse a catalogue-change sheet lacking a
    top-level case") shipped; this is the half `build-lane-b.md:24-31`
    recorded as not built, because changing the general successor validator
    crossed that lane's ownership boundary. A caseless sheet supersedes
    nothing — there is no parked predecessor for it to decide — so
    :func:`_validate_successor`'s `supersedes` rule cannot apply to it, and
    without a rule of its own the pairing had no validator at all.
    """
    data = _yaml_mapping(path)
    required: set[str] = set(MAINTENANCE_CASE_FIELDS)
    missing = sorted(required - set(data))
    if missing:
        raise OverseerError(f"{path.name}: missing case field(s) {missing!r}")
    if data.get("kind") != "maintenance":
        raise OverseerError(
            f"{path.name}: a catalogue change (case.yaml, beside sheet.yaml) must be "
            f"kind: maintenance, not {data.get('kind')!r}"
        )
    if data.get("outcome") == "parked" or data.get("supersedes") is not None:
        raise OverseerError(
            f"{path.name}: a maintenance case supersedes no parked case and "
            "cannot remain parked"
        )


def _case_rule(exc: BaseException) -> str:
    """The case writer's refusal as one committed line (2026-09-27, audit
    finding 1): every secret-scan span withheld, newlines folded, and the
    model's own value after ``, got`` cut off, so the line names the rule
    and never the text that broke it."""
    text = scan.refusal_text(exc)
    text = text.split(", got ", 1)[0]
    return " ".join(text.split()).strip() or type(exc).__name__


def _case_rule_problem(path: Path, run_id: str) -> str | None:
    """Run the case writer's own rules (`cases.check_case_data`, never a
    copy of them) on a staged decided or maintenance case, as
    `cases.record` will see it at execute time: stamped with the run id,
    with the evidence items the runner drops already gone
    (`cases.split_runner_evidence`, as `_prepare_manifest` does). Answers
    the rule it breaks, or ``None``.

    Before 2026-09-27 phase B checked only that the fields were present; a
    value the writer refuses (``confidence: high``, a ``## `` line in
    ``because``) passed here and then ended the run at execute time, with
    every later case unapplied, on every resume until the week's attempts
    were gone (audit finding 1)."""
    data = dict(_yaml_mapping(path))
    data["run_id"] = run_id
    data, _dropped = cases.split_runner_evidence(data)
    try:
        cases.check_case_data(data, withhold_spans=True)
    except cases.CaseError as exc:
        return _case_rule(exc)
    return None


class _CaseRefused(Exception):
    """`cases.record` refused one case at execute time. Every one of its
    refusals is raised before anything is written, so the case and its
    sheet are refused alone and the run carries on with the rest."""

    def __init__(self, cause: cases.CaseError) -> None:
        super().__init__(str(cause))
        self.cause = cause


def _write_report_only(stage: Path, text: str) -> Path:
    path = stage / "report.final.md"
    reference_status = stage / "skill-reference" / "STATUS.md"
    if reference_status.is_file():
        lines = text.splitlines()
        _put_skill_reference_lines(lines, reference_status.read_text(encoding="utf-8").splitlines())
        text = "\n".join(lines) + "\n"
    _write_stage(stage, path, text)
    return path


def model_journal_ledger_path(home: Path | str, date: str, run_id: str) -> Path:
    """Where a run's journal is committed: `overseer/journal/<date>-<run>.md`."""
    return Path(home) / "overseer" / "journal" / f"{date}-{run_id}.md"


def _model_journal_header(run_id: str, date: str) -> str:
    return f"# Overseer journal — run {run_id}, {date}"


def _start_model_journal(stage: Path, run_id: str, date: str) -> None:
    """Create the run's journal before phase A. The stage was just reset,
    so no earlier run's journal can be in it; nothing ever copies a
    committed journal into a new run's stage (write-only across runs)."""
    _write_stage(stage, stage / MODEL_JOURNAL_NAME, _model_journal_header(run_id, date) + "\n")


def _model_journal_text(home: Path, stage: Path, run_id: str, date: str) -> str | None:
    """The text to commit for this run's journal, or ``None`` when there is
    nothing to commit (absent, or only the header line).

    Never validated for content and never fatal: a secret-scan hit commits
    a stub naming the rule and the line instead, and the runner's own
    journal records `journal-withheld`. The run's outcome never depends on
    this file."""
    header = _model_journal_header(run_id, date)
    path = stage / MODEL_JOURNAL_NAME
    try:
        root = stage.resolve()
        if path.resolve().parent != root:
            raise OSError("journal.md resolves outside the overseer stage")
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        _journal(home, {
            "at": chrono.now_iso(), "run": run_id, "status": "journal-withheld",
            "reason": str(exc)[:300],
        })
        return f"{header}\n\njournal withheld: it could not be read as UTF-8 text inside the stage\n"
    body = [line.strip() for line in text.splitlines() if line.strip()]
    if not body or body == [header]:
        return None
    hits = scan.scan(text)
    if hits:
        first = min(hits, key=lambda hit: hit.start)
        line_no = text.count("\n", 0, first.start) + 1
        _journal(home, {
            "at": chrono.now_iso(), "run": run_id, "status": "journal-withheld",
            "rule": first.rule, "line": line_no,
        })
        return (
            f"{header}\n\njournal withheld: secret scan matched {first.rule} "
            f"at line {line_no}\n"
        )
    return text if text.endswith("\n") else text + "\n"


def _first_line(path: Path) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.readline()
    except (OSError, UnicodeDecodeError):
        return ""


def _dated_report_path(home: Path, date: str, run_id: str) -> Path:
    """B4: a second report on the same UTC day never overwrites the first.

    A run always reuses its OWN dated report — a resume publishes the same
    run's final text over its partial one, which is the same document —
    and any OTHER run of that day takes the next free `-2`, `-3`, … name.
    `overseer report --date` keeps answering with the day's first report;
    `latest-report.md` is the canonical newest one either way.
    """
    directory = home / "overseer"
    marker = f"run {run_id}"
    first = directory / f"{date}-report.md"
    if not first.is_file() or marker in _first_line(first):
        return first
    for n in range(2, 100):
        candidate = directory / f"{date}-report-{n}.md"
        if not candidate.is_file() or marker in _first_line(candidate):
            return candidate
    raise OverseerError(f"overseer report: too many reports already exist for {date}")


def _commit_failed_attempt(
    home: Path,
    intent: intents.Intent | None,
    *,
    coverage_path: Path | None,
    coverage_before: bytes | None,
    report_text: str | None,
    date: str,
    run_id: str,
    week: str,
    started: str,
    attempt: int,
    cap: int,
    kind: str,
    detail: str | None,
    closed_text: str | None,
    write_note: bool = True,
    journal_text: str | None = None,
    trigger: str = TRIGGER_SCHEDULED,
    classified: dict[str, str] | None = None,
    census: dict[str, Any] | None = None,
) -> Path:
    """One commit for one failed attempt: its report, its failure note and,
    when the cap was reached, the close-out note.

    A15: the trace is committed, so a lost week is visible in the ledger
    rather than only in the cache stage the next run wipes.  A5: coverage
    is restored to the bytes this attempt found, because the second model
    call's output never validated — the week was not examined and
    `last_run_at` must not say it was.  A14: `open-questions.yaml` is not
    among the paths at all, so last week's questions survive untouched.

    *intent* is the run's own intent when the failure happened inside the
    run's ledger-write span, and ``None`` for a failure of the FIRST model
    call, which happens before any `intents.begin` — that case opens its
    own span here.
    """
    note = _note_path(home, week, started, run_id)
    closed = failures_dir(home, week) / "closed.md"
    report_path = (
        None if report_text is None else _dated_report_path(home, date, run_id)
    )
    latest = home / "overseer" / "latest-report.md"
    # A close-out that a LATER run writes counts nothing of its own
    # (02-schema §3a), so it leaves no attempt note — only the close-out.
    paths = [note] if write_note else []
    if closed_text is not None:
        paths.append(closed)
    title_facts = report_titles.facts_path(home, date, run_id) if report_path is not None else None
    if report_path is not None and title_facts is not None:
        paths.extend([report_path, latest, title_facts])
    # The run's journal rides the same commit (2026-09-24).
    journal = (
        model_journal_ledger_path(home, date, run_id) if journal_text is not None else None
    )
    if journal is not None:
        paths.append(journal)
    # CU-3: a report that carries the census moves the cursor, in this commit.
    cursor = _census_cursor_for(home, census, run_id) if report_path is not None else None
    if cursor is not None:
        paths.append(cursor[0])
    subject = f"self-learn: overseer attempt {attempt} failed ({kind})"
    # `intents.ledger_write` is re-entrant: a pass-through when the caller
    # already holds the span, and the outermost acquisition for a failure of
    # the FIRST model call, which happens before any `intents.begin`. Written
    # flat on purpose — a closure here would be its own lock-invariant node.
    with intents.ledger_write(home):
        queued = {}
        if title_facts is not None and report_text is not None:
            try:
                prior = report_titles.read_facts(title_facts, date, run_id)
            except ValueError:
                paths.remove(title_facts)
                title_facts = None  # Preserve the foreign facts and publish the failure.
            else:
                queued = report_titles.publication_facts(prior, report_text)
        owner = intent if intent is not None else intents.begin(
            home, "overseer-attempt-failed", paths, subject
        )
        # A5, under the lock with every other ledger write of this span: the
        # coverage bytes this attempt found are put back. The second model
        # call's output never validated, so the week was not examined and
        # `last_run_at` must not claim it was.
        if coverage_path is not None:
            if coverage_before is None:
                coverage_path.unlink(missing_ok=True)
            else:
                fsops.atomic_write(coverage_path, coverage_before, fsync=True)
        note.parent.mkdir(parents=True, exist_ok=True)
        for target in paths:
            intents.add_step(owner, target)
        if write_note:
            fsops.atomic_write(
                note,
                _note_text(
                    week=week, run_id=run_id, started=started, attempt=attempt,
                    cap=cap, kind=kind, detail=detail, trigger=trigger,
                    classified=classified,
                ),
                fsync=True,
            )
        if closed_text is not None:
            fsops.atomic_write(closed, closed_text, fsync=True)
        if report_path is not None and report_text is not None:
            report_path.parent.mkdir(parents=True, exist_ok=True)
            fsops.atomic_write(report_path, report_text, fsync=True)
            fsops.atomic_write(latest, report_text, fsync=True)
            if title_facts is not None:
                fsops.atomic_write(title_facts, _manifest_text(queued), fsync=True)
        if cursor is not None:
            cursor[0].parent.mkdir(parents=True, exist_ok=True)
            fsops.atomic_write(cursor[0], cursor[1], fsync=True)
        if journal is not None and journal_text is not None:
            journal.parent.mkdir(parents=True, exist_ok=True)
            fsops.atomic_write(journal, journal_text, fsync=True)
        intents.complete(owner)
        gitops.stage_and_commit(home, paths, owner.commit_subject, None)
        intents.finish(owner)
    return report_path if report_path is not None else note


def _refuse_in_span(
    home: Path, *, dry_run: bool, manual: bool,
    intent: intents.Intent | None, coverage_path: Path, coverage_before: bytes | None,
    stage: Path, week: str, attempt: int, cap: int, run_id: str, started: str,
    model: str, selected: tuple[str, ...], population_count: int, excluded: int,
    model_calls: int, guard: int, trigger: str, kind: str, reason: str,
) -> "RunResult":
    """A failed attempt inside the run's ledger-write span, through the
    same path every other one takes: close-out at the cap, the report, a
    committed failure note that counts, coverage put back, the journal.
    2026-09-27 (fail-state audit finding 5): the steps after phase A that
    used to raise straight out of the run -- uncounted, unlogged, repeated
    every two hours -- come here instead."""
    detail = _failure_detail(reason)
    closed_text, close_questions = (None, [])
    if not dry_run:
        closed_text, close_questions = _close_out_if_exhausted(
            home, week=week, attempts=attempt, cap=cap, kind=kind, detail=detail,
            manual=manual,
        )
    text = _report_text(
        hand_steps=_staged_census_if_any(stage),
        date=started[:10], run_id=run_id, model=model, selected=selected,
        population_count=population_count, excluded=excluded,
        model_calls=model_calls, guard=guard, reason=reason, questions=close_questions,
    )
    report_path = _write_report_only(stage, text)
    if not dry_run and intent is not None:
        report_path = _commit_failed_attempt(
            home, intent, coverage_path=coverage_path, coverage_before=coverage_before,
            census=_staged_census_if_any(stage),
            report_text=text, date=started[:10], run_id=run_id, week=week,
            started=started, attempt=attempt, cap=cap, kind=kind, detail=detail,
            closed_text=closed_text,
            journal_text=_model_journal_text(home, stage, run_id, started[:10]),
            trigger=trigger,
        )
    _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "refused",
        "reason": reason[:300]})
    return RunResult(
        "refused", EXIT_REFUSED, run_id, model_calls, selected, excluded,
        report=str(report_path),
    )


def _phase_b_output_present(stage: Path) -> bool:
    """Whether phase B left every file a run needs -- the four required
    files and at least one sheet -- whatever state its session ended in."""
    required = REQUIRED_OUTPUT_FILES
    if not all((stage / name).is_file() for name in required):
        return False
    return any(stage.glob("sheet-*.yaml")) or (stage / "sheet.yaml").is_file()


def _sheet_pairs(stage: Path, drops: list[str] | None = None) -> list[tuple[Path | None, Path]]:
    """Keep both named and plain pairs. Only sheet.yaml may stand alone."""
    paired: list[tuple[Path | None, Path]] = []
    if drops is not None:
        for case in [*sorted(stage.glob("case-*.yaml")), stage / "case.yaml"]:
            sheet = stage / case.name.replace("case", "sheet", 1)
            if case.is_file() and not sheet.is_file():
                drops.append(f"{case.name}: dropped — no {sheet.name} beside it")
    for sheet in sorted(stage.glob("sheet-*.yaml")):
        case_file = stage / sheet.name.replace("sheet-", "case-", 1)
        if not case_file.is_file():
            if drops is not None:
                drops.append(
                    f"{sheet.name}: dropped — no {case_file.name} beside it "
                    "(a sheet needs its successor case)"
                )
            continue
        paired.append((case_file, sheet))
    sheet = stage / "sheet.yaml"
    if sheet.is_file():
        case = stage / "case.yaml"
        paired.append((case if case.is_file() else None, sheet))
    return paired


def _drop_secret_pairs(
    stage: Path,
    secret_files: list[str],
    pairs: list[tuple[Path | None, Path]],
    drops: list[str],
) -> tuple[list[str], list[tuple[Path | None, Path]]]:
    """Take out of *pairs* each case/sheet pair a secret-scan hit falls in
    (2026-09-28, fail-state audit finding 9), naming it in *drops* by file
    only. A secret never reaches the ledger either way; before, one hit in
    one pair refused the whole run. Returns the scan hits left (those in
    any other file, which still refuse the run) and the pairs kept."""
    flagged = set(secret_files)
    kept: list[tuple[Path | None, Path]] = []
    for case_file, sheet_file in pairs:
        files = [f for f in (case_file, sheet_file) if f is not None]
        hit = [f.relative_to(stage).as_posix() for f in files
               if f.relative_to(stage).as_posix() in flagged]
        if not hit:
            kept.append((case_file, sheet_file))
            continue
        flagged -= {f.relative_to(stage).as_posix() for f in files}
        drops.append(
            " and ".join(f.name for f in files)
            + f": dropped — the secret scan matched {', '.join(hit)}; "
            "nothing of this pair reaches the ledger"
        )
    return [name for name in secret_files if name in flagged], kept


#: 2026-09-28 (follow-up 3): the stage files outside the case/sheet pairs
#: whose secret-scan hit costs that file's contents, not the run. Each is
#: rewritten in the stage to what carries nothing (the text never leaves
#: the stage): no findings, no user-model updates, a report of the
#: runner's own lines only.
_WITHHELD_ON_SECRET = {
    "findings.yaml": "findings: []\n",
    "user-model-delta.yaml": "updates: []\n",
    NOTICES_FILE: "notices: []\n",
    HOSTS_FILE: "registrations: []\n",
    "report.md": "# Overseer report\n" + "".join(
        f"## {name}\n- none\n" for name in _REPORT_SECTIONS
    ),
    # SK4: phase B's dispositions (recorded as withheld: none this run) and
    # its staged copy of the candidates (the runner keeps its own).
    discovery_mod.DISPOSITIONS_FILE: "dispositions: []\n",
    discovery_mod.CANDIDATES_FILE: "candidates: []\n",
}


def _withhold_secret_outputs(
    stage: Path, secret_files: list[str]
) -> tuple[list[str], dict[str, str]]:
    """Rewrite each :data:`_WITHHELD_ON_SECRET` file the secret scan flagged
    (2026-09-28, follow-up 3), before anything reads it. Returns the scan
    hits left (any other file, which still refuse the run) and, for each
    rewritten file, the rule that matched -- its name only, never the text."""
    withheld: dict[str, str] = {}
    left: list[str] = []
    for name in secret_files:
        blank = _WITHHELD_ON_SECRET.get(name)
        if blank is None:
            left.append(name)
            continue
        path = stage / name
        try:
            hits = scan.scan(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            hits = []
        withheld[name] = hits[0].rule if hits else "unreadable"
        _write_stage(stage, path, blank)
    return left, withheld


def _pair_problem_text(exc: BaseException, stage: Path) -> str:
    """What a dropped pair's line says (2026-09-28): the validator's own
    message, with the stage's absolute path taken out (a sheet error
    names its file by full path) and bounded and secret-scanned like a
    failure note's detail -- the same text a whole-run refusal committed
    before, now for one pair."""
    text = str(exc)
    for prefix in {str(stage.resolve()) + "/", str(stage) + "/"}:
        text = text.replace(prefix, "")
    return _failure_detail(text) or type(exc).__name__


def _load_sheet_allow_empty(path: Path, home: Path) -> batch.Sheet | None:
    """The overseer contract permits ``items: []`` to mean no decisions."""
    data = _yaml_mapping(path)
    items = data.get("items")
    if not isinstance(items, list):
        raise OverseerError(f"{path.name}: items must be a list")
    if not items:
        unknown = set(data) - {"version", "items", "case"}
        if unknown or data.get("version") != 1 or data.get("case") is not None:
            raise OverseerError(
                f"{path.name}: an empty sheet permits only version: 1 and items: []"
            )
        return None
    # Older sheets may still include the boolean notification hint.
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        value = item.pop("close_call", False)
        if not isinstance(value, bool):
            raise OverseerError(f"{path.name}: item {index} close_call must be boolean")
    fsops.atomic_write(path, _yaml_text(data), fsync=False)
    return batch.load_sheet(path, home=home)


def _worst_code(codes: list[int], *, any_applied: bool) -> int:
    for code in (7, 4, 3):
        if code in codes:
            return code
    if 8 in codes or (any_applied and any(code in (1, 6) for code in codes)):
        return EXIT_PARTIAL
    if 6 in codes:
        return 6
    return 1 if 1 in codes else 0


def _manifest_text(manifest: dict[str, Any]) -> str:
    return json.dumps(manifest, indent=2, sort_keys=True) + "\n"


def _model_updates(path: Path) -> list[dict[str, Any]]:
    data = _yaml_mapping(path)
    if set(data) != {"updates"} or not isinstance(data["updates"], list):
        raise OverseerError("user-model-delta.yaml: expected only an updates list")
    updates: list[dict[str, Any]] = []
    for index, value in enumerate(data["updates"], start=1):
        if isinstance(value, dict):
            updates.append(dict(value))
        else:
            updates.append({"_malformed": value, "_ordinal": index})
    return updates


def _model_operation(payload: dict[str, Any], *, ordinal: int) -> dict[str, Any]:
    identity = json.dumps(
        {"ordinal": ordinal, "kind": "model", "payload": payload},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return {
        "id": "op-" + hashlib.sha256(identity).hexdigest()[:12],
        "kind": "model",
        "payload": dict(payload),
        "state": "pending",
        "baseline": None,
        "result": None,
    }


def _model_entries(home: Path) -> list[dict[str, Any]]:
    shown = user_model.show(home)
    return [
        {**entry, "container": container}
        for container, entries in (shown.get("containers") or {}).items()
        for entry in entries
    ]


def _model_result(home: Path, operation: dict[str, Any]) -> dict[str, Any] | None:
    payload = dict(operation["payload"])
    action = payload.get("action", "add")
    if action == "add":
        baseline = set(operation.get("baseline") or [])
        # Compare the writer's on-disk list form. Empty optional fields
        # may be absent from the Markdown document when it is read back.
        for key in ("conditions", "basis", "statements"):
            try:
                items = user_model._text_list(key, payload.get(key))
            except user_model.UserModelUsageError:
                return None
            payload[key] = user_model._parse_scalar(user_model._fmt_list(items))
        if not payload.get("held_since"):
            payload.pop("held_since", None)  # writer supplies today's date
        for key in ("because", "ref", "held_since"):
            if isinstance(value := payload.get(key), str):
                payload[key] = user_model._parse_scalar(value.strip())
        if isinstance(title := payload.get("title"), str):
            payload["title"] = title.rstrip()
        matches = [
            row for row in _model_entries(home)
            if row.get("id") not in baseline
            and all(
                row.get(key, [] if key in ("conditions", "basis", "statements") else None) == value
                for key, value in payload.items()
                if key not in {"action", "by", "recorded_by"}
            )
        ]
        if len(matches) == 1:
            return {"state": "applied", "id": matches[0]["id"], "recovered": True}
        if len(matches) > 1:
            return {"state": "refused", "error": "ambiguous user-model addition"}
    elif action in {"lapse", "retire"}:
        target = payload.get("id") or payload.get("target")
        match = next((row for row in _model_entries(home) if row.get("id") == target), None)
        if match is not None and match.get("status") == "LAPSED":
            return {"state": "applied", "id": target, "recovered": True}
    return None


def _publish_manifest_revision(home: Path, manifest: dict[str, Any], *, reason: str) -> None:
    path = execution_evidence.manifest_path(home, cast(str, manifest["run_id"]))
    subject = f"self-learn: overseer manifest {manifest['run_id']} ({reason})"
    with intents.ledger_write(home):
        intent = intents.begin(home, "overseer-manifest", [path], subject)
        fsops.atomic_write(path, _manifest_text(manifest), fsync=True)
        intents.complete(intent)
        gitops.stage_and_commit(home, [path], subject, reason)
        intents.finish(intent)


def _update_manifest(home: Path, run_id: str, *, reason: str, update) -> dict[str, Any]:
    manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
    update(manifest)
    _publish_manifest_revision(home, manifest, reason=reason)
    return manifest


def _maintain_manifest(
    home: Path, run_id: str
) -> tuple[int, int, bool, list[str]]:
    """Apply committed user-model operations one at a time and checkpoint each."""
    applied = 0
    refused = 0
    lines: list[str] = []
    while True:
        manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
        operation = next(
            (
                row for row in manifest.get("maintenance") or []
                if row.get("state") not in {"applied", "refused"}
            ),
            None,
        )
        if operation is None:
            return applied, refused, False, lines
        operation_id = cast(str, operation["id"])
        if operation["state"] == "pending":
            baseline = None
            if operation["payload"].get("action", "add") == "add":
                baseline = [row["id"] for row in _model_entries(home)]
            _update_manifest(
                home,
                run_id,
                reason=f"maintenance start {operation_id}",
                update=lambda current, op_id=operation_id, value=baseline: next(
                    row for row in current["maintenance"] if row["id"] == op_id
                ).update(state="started", baseline=value),
            )
            continue
        outcome = _model_result(home, operation)
        try:
            if outcome is None:
                payload = dict(operation["payload"])
                if "_malformed" in payload:
                    raise user_model.UserModelUsageError(
                        "user-model-delta.yaml: each update must be a mapping"
                    )
                action = payload.pop("action", "add")
                payload.pop("by", None)
                if action == "add":
                    if payload.get("source") != "system-reading":
                        raise user_model.UserModelError(
                            "overseer refused a non-system-reading source"
                        )
                    entry_id = user_model.add_entry(home, by="overseer", **payload)
                elif action in {"lapse", "retire"}:
                    entry_id = cast(str, payload.pop("id", payload.pop("target", "")))
                    user_model.lapse_entry(home, entry_id, by="overseer", **payload)
                else:
                    raise user_model.UserModelUsageError(
                        f"user-model-delta.yaml: unknown action {action!r}"
                    )
                outcome = {"state": "applied", "id": entry_id}
        except intents.LedgerStoppedError as exc:
            _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "stopped", "reason": str(exc)[:300]})
            return applied, refused, True, lines
        except (user_model.UserModelError, TypeError, ValueError) as exc:
            refused += 1
            # Committed into the run record: a secret-scan span is withheld
            # (2026-09-26).
            error = scan.refusal_text(exc)
            outcome = {"state": "refused", "error": error}
            _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "model-update-refused", "reason": error[:300]})
        else:
            applied += 1
        assert outcome is not None
        _update_manifest(
            home,
            run_id,
            reason=f"maintenance result {operation_id}",
            update=lambda current, op_id=operation_id, result=outcome: next(
                row for row in current["maintenance"] if row["id"] == op_id
            ).update(state=result["state"], result=result),
        )
        if outcome["state"] == "applied":
            lines.append(f"{outcome['id']}: {operation['payload'].get('action', 'add')} applied")
        else:
            lines.append(f"{operation_id}: refused — {outcome['error']}")


_manifest_cache: tuple[Path, str, list[dict[str, Any]]] | None = None


def _committed_overseer_manifests(home: Path) -> list[dict[str, Any]]:
    """Calendar facts and unfinished recipes from the committed runs tree."""
    global _manifest_cache
    repo = home.resolve()
    lookup = gitops._git(repo, "ls-tree", "HEAD", "--", "cases/runs")
    if lookup.returncode or not lookup.stdout:
        return []  # a new ledger can have no committed runs yet
    tree = lookup.stdout
    cached = _manifest_cache
    if cached is not None and cached[:2] == (repo, tree):
        return cached[2]
    # Pin the scan even if HEAD moves after the fast check.
    head = gitops.head_sha(repo)
    tree = gitops._git_ok(repo, "ls-tree", head, "--", "cases/runs").stdout
    found, unreadable = _read_overseer_tree(repo, head, full=False)
    if not unreadable:
        _manifest_cache = (repo, tree, found)
    return found


def _read_overseer_tree(repo: Path, head: str, *, full: bool) -> tuple[list[dict[str, Any]], list[str]]:
    rows = gitops._git_ok(repo, "ls-tree", "-r", "--name-only", head, "--", "cases/runs").stdout.splitlines()
    unreadable: list[str] = []
    found: list[dict[str, Any]] = []
    for relpath in rows:
        if not relpath.startswith("cases/runs/") or not relpath.endswith(".json"):
            continue
        run_id = Path(relpath).stem
        try:
            manifest = execution_evidence.read_manifest(repo, run_id, at=head)
        except (execution_evidence.ExecutionEvidenceError, gitops.GitOpsError, OSError):
            unreadable.append(run_id)
            continue
        if full and (not manifest.get("actor") or manifest.get("run_id") != run_id
                     or manifest.get("version") != 1):
            unreadable.append(run_id)
            continue
        if manifest.get("version") == 1 and manifest.get("actor") == "overseer":
            if not full and manifest.get("status") in _TERMINAL_RUN_STATUSES:
                fields = ("run_id", "status", "week", "started", "start_head", "trigger", "attempt_count")
                manifest = {k: manifest.get(k) for k in fields}
            found.append(manifest)
    return found, unreadable


#: A committed overseer run record a later run must never pick up again.
#: `closed` joins `complete` under S-68 ruling 2: a week the runner closed at
#: `runs.attempt_cap` is finished business — without this, the closed record
#: would be resumed on every two-hour tick for ever, which is the stall the
#: close-out exists to end, one level up.
_TERMINAL_RUN_STATUSES = frozenset({"complete", "closed"})


def _unfinished_manifest(home: Path) -> dict[str, Any] | None:
    unfinished = [
        row for row in _committed_overseer_manifests(home)
        if row.get("status") not in _TERMINAL_RUN_STATUSES
    ]
    if len(unfinished) > 1:
        raise OverseerError("more than one unfinished overseer manifest")
    return copy.deepcopy(unfinished[0]) if unfinished else None


def has_unfinished_work(home: Path | str) -> bool:
    """Whether committed Git truth contains an unfinished overseer recipe."""
    return _unfinished_manifest(Path(home)) is not None


#: The shipped timer's calendar, and the boundary that opens an overseer
#: WEEK: Sunday 04:15 local (`systemd/self-learn-overseer.timer`). Defined
#: here, not in `serve`, because the runner's own same-week guard and the
#: scheduler's catch-up rule must read one definition (`serve` imports
#: these; nothing here imports `serve`).
WEEK_WEEKDAY, WEEK_HOUR, WEEK_MINUTE = 6, 4, 15


def week_boundary(now: float) -> float:
    """The most recent Sunday 04:15 local at or before ``now`` — the
    boundary that opened the week ``now`` falls in (S-68, THE OVERSEER'S
    WEEK). Only the most recent boundary defines the current week: after a
    longer outage, older undone weeks are subsumed by one catch-up run
    rather than replayed one per week."""
    local = time.localtime(now)
    days_since = (local.tm_wday - WEEK_WEEKDAY) % 7
    fields = (WEEK_HOUR, WEEK_MINUTE, 0, 0, 0, -1)
    target = time.mktime(
        (local.tm_year, local.tm_mon, local.tm_mday - days_since) + fields
    )
    if target > now:
        # `now` is earlier in the day than 04:15 on a Sunday: step a whole
        # week back through `mktime` (never by 7*86400, which is an hour
        # wrong across a DST change).
        target = time.mktime(
            (local.tm_year, local.tm_mon, local.tm_mday - days_since - 7) + fields
        )
    return target


def _coverage_last_run_at(home: Path) -> str | None:
    value = population_mod.load_coverage(home / "overseer" / "coverage.yaml").get(
        "last_run_at"
    )
    return value if isinstance(value, str) and value else None


def previous_run_exists(home: Path | str) -> bool:
    """Whether the overseer has ever completed a run here — coverage's
    `last_run_at` is not null. The catch-up rule (A16) applies only once
    this is true (orchestrator ruling 2026-09-19): an overseer that has
    never run stays on the plain calendar rule, so turning
    `overseer.enabled` on midweek cannot start an unattended first run."""
    return _coverage_last_run_at(Path(home)) is not None


def _iso_epoch(value: str) -> float | None:
    """`None` when the stamp does not parse — `chrono.to_dt` is lenient and
    never raises, it just answers `None`."""
    parsed = chrono.to_dt(value)
    return None if parsed is None else parsed.timestamp()


def week_key(boundary_epoch: float) -> str:
    """S-68: "A week is identified on the run record by the local date of
    the Sunday 04:15 boundary that opened it." One spelling, used by the
    run record's `week` field, by the failure-note directory, and by every
    reader of either."""
    return time.strftime("%Y-%m-%d", time.localtime(boundary_epoch))


def _manifest_week(manifest: dict[str, Any]) -> str | None:
    """A run record's week, from its own `week` field or — for a record
    written before S-68 — derived from the boundary its `started` stamp
    falls in. Never invented: an unreadable stamp answers `None`."""
    recorded = manifest.get("week")
    if isinstance(recorded, str) and _DATE_RE.fullmatch(recorded):
        return recorded
    started = manifest.get("started")
    if not isinstance(started, str):
        return None
    epoch = _iso_epoch(started)
    return None if epoch is None else week_key(week_boundary(epoch))


def failures_dir(home: Path | str, week: str) -> Path:
    """Where one week's committed failure notes live (A15)."""
    return Path(home) / "overseer" / "failures" / week


def _committed_failure_notes(home: Path, week: str) -> list[str]:
    """The week's failure notes as COMMITTED git truth (S-68: "attempts are
    counted from committed evidence ... never from the cache alone"). A
    worktree copy is not evidence; an uncommitted note counts nothing."""
    try:
        rows = gitops._git(  # noqa: SLF001 -- committed discovery seam
            home, "ls-tree", "-r", "--name-only", "HEAD",
            "--", f"overseer/failures/{week}",
        ).stdout.splitlines()
    except gitops.GitOpsError:
        return []
    # `closed.md` is the close-out's own note, not an attempt: counting it
    # would inflate the week by one the moment the close-out lands.
    notes = [
        row for row in rows
        if row.endswith(".md") and not row.endswith("/closed.md")
    ]
    # 2026-09-24, the user's words: "user initiated runs don't count toward
    # the weekly limit." A note carrying `- trigger: manual` is not an
    # attempt of the week; a note with no trigger line predates the
    # distinction and counts, as it always did.
    return [row for row in notes if not _note_is_manual(home, row)]


def _note_is_manual(home: Path, relpath: str) -> bool:
    try:
        text = gitops._git(home, "show", f"HEAD:{relpath}").stdout  # noqa: SLF001
    except gitops.GitOpsError:
        return False
    return f"- trigger: {TRIGGER_MANUAL}" in text.splitlines()


def attempt_cap(home: Path | str) -> int:
    value, _source = settings.resolve_setting(
        Path(home), settings.by_name("runs.attempt_cap")
    )
    return int(cast(int, value))


def _run_records_for_week(home: Path, week: str) -> list[dict[str, Any]]:
    """Every committed overseer run record belonging to ``week``. Before
    manual runs (2026-09-24) a week had at most one; now a manual run can
    open a record of its own in a week that also has a scheduled one."""
    return [
        manifest for manifest in _committed_overseer_manifests(home)
        if _manifest_week(manifest) == week
    ]


def _record_attempts(manifest: dict[str, Any] | None) -> int:
    """02-schema §3a: the explicit `attempt_count`, or — for a record
    written before that rule — one attempt for the record's existence,
    never an invented number.

    A record a MANUAL run opened starts at 0: its own attempt was the
    user's and counts nothing. A scheduled resume of it still increments
    the count, so a manual run's committed work that keeps failing under
    the scheduler still reaches the cap and closes."""
    if manifest is None:
        return 0
    value = manifest.get("attempt_count")
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return 1


def week_attempts(home: Path | str, week: str) -> int:
    """How many attempts this week has had, from committed evidence only.

    Manual runs add nothing (2026-09-24): their failure notes carry
    `- trigger: manual` and are skipped, the record a manual run opens
    starts at `attempt_count: 0`, and a manual resume never increments a
    record's count.

    The two sources are DISJOINT by construction, so they sum exactly. An
    attempt either fails before `_prepare_manifest` — no run record exists
    or is touched, and it commits a failure note — or it reaches
    `_prepare_manifest`, which opens the week's run record with
    `attempt_count: 1` and carries its reason in the record's own
    `failure` / `failure_detail` fields instead of a note. Every later
    attempt is a resume, and a resume only ever increments the record.

    Known gap, stated rather than papered over: an attempt SIGKILLed before
    it has committed anything at all leaves neither, so it counts nothing
    and the cap is reached one attempt later. Closing it would cost a
    commit at the start of every run, including the ones that succeed.
    """
    resolved = Path(home)
    return len(_committed_failure_notes(resolved, week)) + sum(
        _record_attempts(record) for record in _run_records_for_week(resolved, week)
    )


def week_closed(home: Path | str, week: str) -> bool:
    """Whether the runner has already written this week's close-out
    (02-schema §3a: `status: closed` with `outcome: attempts-exhausted`)."""
    if any(
        record.get("status") == "closed"
        for record in _run_records_for_week(Path(home), week)
    ):
        return True
    return _committed_closeout(Path(home), week)


def _committed_closeout(home: Path, week: str) -> bool:
    rel = (failures_dir(home, week) / "closed.md").relative_to(home).as_posix()
    lookup = gitops._git(home, "ls-tree", "HEAD", "--", rel)
    return lookup.returncode == 0 and bool(lookup.stdout)


def week_done(home: Path | str, boundary_epoch: float) -> bool:
    """A reviewed or explicitly closed week is done. Reaching the attempt
    cap alone leaves publication of the close-out due on the next tick."""
    resolved = Path(home)
    last_run_at = _coverage_last_run_at(resolved)
    if last_run_at is not None:
        epoch = _iso_epoch(last_run_at)
        if epoch is not None and epoch >= boundary_epoch:
            return True
    key = week_key(boundary_epoch)
    for manifest in _committed_overseer_manifests(resolved):
        status_name = manifest.get("status")
        if status_name == "closed" and _manifest_week(manifest) == key:
            return True
        if status_name != "complete":
            continue
        if not _counts_as_week_review(manifest.get("trigger")):
            continue
        started = manifest.get("started")
        if not isinstance(started, str):
            continue
        epoch = _iso_epoch(started)
        if epoch is not None and epoch >= boundary_epoch:
            return True
    return _committed_closeout(resolved, key)


# ------------------------------------- failure notes and close-out (S-68)
#
# Deliberately module-level, never closures inside `run`: `overseer/run.py`
# has no blanket `NOT_REPO_TRUTH` entry, so the lock-invariant walker walks
# every committed write here, and a nested closure becomes its own unlocked
# node.  Each of these either takes `intents.ledger_write` itself or is
# handed an intent opened under one by its caller.


def _note_path(home: Path, week: str, started: str, run_id: str) -> Path:
    """One file per failed attempt, named so two attempts of the same week
    can never collide: the attempt's own start stamp plus its run id."""
    stamp = started.replace(":", "-")
    return failures_dir(home, week) / f"{stamp}-{run_id}.md"


def _note_text(
    *, week: str, run_id: str, started: str, attempt: int, cap: int,
    kind: str, detail: str | None, trigger: str = TRIGGER_SCHEDULED,
    classified: dict[str, str] | None = None,
) -> str:
    """A15's short dated failure note, carrying the REAL reason.

    A committed reason of `exit` alone is what made the 2026-09-14 outage
    unreadable from the ledger, so the kind and the message the transport
    or the validator actually returned are both here. The `- trigger:`
    line (2026-09-24) is what `_committed_failure_notes` reads: a manual
    run's note is not an attempt of the week.
    """
    counted = (
        f"attempt {attempt} of {cap}" if trigger != TRIGGER_MANUAL
        else f"manual run, not counted toward the week's {cap}"
    )
    return "\n".join([
        f"# Overseer attempt failed — {started[:10]}   week {week}   "
        f"run {run_id}   {counted}",
        "",
        f"- failure: {kind}",
        f"- detail: {detail or 'no detail was returned'}",
        # 2026-09-27 (fail-state audit finding 4): what kind of model-side
        # failure it was, and the API's own tag for it, when there is one.
        *([f"- class: {classified['failure_class']}"] if classified and classified.get("failure_class") else []),
        *([f"- tag: {classified['failure_tag']}"] if classified and classified.get("failure_tag") else []),
        f"- at: {started}",
        f"- trigger: {trigger}",
    ]) + "\n"


def _failure_kind_text(manifest: dict[str, Any]) -> str:
    """One display string for the close-out's evidence.

    `failure` when §3a's closed set has a literal for it; otherwise the
    numeric halt code the ledger stop rides, spelled out as prose — the
    code is never folded INTO `failure`, but the close-out's question has
    to be able to say what stopped the run.
    """
    failure = manifest.get("failure")
    if isinstance(failure, str) and failure:
        return failure
    code = manifest.get("halt_code")
    if isinstance(code, int) and not isinstance(code, bool):
        return f"ledger halt, exit {code}"
    return "no-progress"


def _decided_clause(applied: int) -> str:
    """What this run actually did, rather than a blanket "nothing was
    decided" — earlier sheets of the SAME run may have applied before a
    later one stuck, and saying otherwise in the close-out is a false
    statement in the one place the user is asked to act on it."""
    if applied <= 0:
        return "nothing of this week was decided"
    noun = "item" if applied == 1 else "items"
    return (
        f"{applied} {noun} of this run applied before it stuck; the rest was "
        "not decided"
    )


def _closed_note_text(
    *, week: str, attempts: int, kind: str, detail: str | None,
    unfinished: list[str], applied: int = 0,
) -> str:
    """The committed close-out note.  02-schema §3a: "The overseer's own
    abandonment has no lesson of its own to park: its durable obligation is
    a committed close-out note and the question its report puts to the
    user." This is the first half; :func:`_close_out_questions` is the
    second."""
    lines = [
        f"# Overseer week closed — {week}   attempts-exhausted",
        "",
        f"- attempts: {attempts}",
        f"- failure: {kind}",
        f"- detail: {detail or 'no detail was returned'}",
        f"- applied: {applied}",
        f"- the next week's run may start; {_decided_clause(applied)}",
    ]
    lines.extend(f"- unfinished: {item}" for item in unfinished)
    return "\n".join(lines) + "\n"


def _short(text: str | None, limit: int = 200) -> str:
    flat = " ".join(str(text or "").split())
    if not flat:
        return "no detail was returned"
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _close_out_questions(
    *, week: str, attempts: int, kind: str, detail: str | None,
    unfinished: list[str], applied: int = 0,
) -> list[str]:
    """Ruling 2's equivalent for the overseer's own stuck work: "a question
    put to the user in its report".

    It is a plain report line, not a row in `open-questions.yaml`: that
    index is keyed by `um-<4hex>@r<n>` propositions and
    `conversation.open_questions` resolves every row through
    `_entry_and_revision`, so a runner-written id there would make
    `overseer open` raise.  `conversation._question_block` prints the whole
    section verbatim, so the line is displayed either way.
    """
    tail = f" Unfinished: {', '.join(unfinished)}." if unfinished else ""
    return [
        f"the week that opened {week} was closed after {attempts} failed "
        f"attempts ({kind}: {_short(detail)}); {_decided_clause(applied)}, "
        f"and the machinery, not the merits, is what stopped it.{tail} "
        # Fix round 1 (gate r1 MINOR 3; decision 4 of the 2026-10-31b
        # round: every question states its default, and nothing waits).
        "Unless you say otherwise, next week's run takes these up; nothing waits on you."
    ]


def _close_out_if_exhausted(
    home: Path, *, week: str, attempts: int, cap: int, kind: str,
    detail: str | None, unfinished: list[str] | None = None,
    manual: bool = False, applied: int = 0,
) -> tuple[str | None, list[str]]:
    """Build the close-out note and questions for an exhausted attempt.

    Answers (close-out note text, question lines) — ``(None, [])`` while the
    week still has attempts left, or when a previous run already wrote this
    week's close-out (it is idempotent and retried, and counts nothing of
    its own, so a close-out whose write failed is simply re-attempted).
    A manual run never closes a week (2026-09-24): ``(None, [])`` always.
    """
    if manual or attempts < cap or week_closed(home, week):
        return None, []
    units = list(unfinished or [])
    return (
        _closed_note_text(
            week=week, attempts=attempts, kind=kind, detail=detail,
            unfinished=units, applied=applied,
        ),
        _close_out_questions(
            week=week, attempts=attempts, kind=kind, detail=detail,
            unfinished=units, applied=applied,
        ),
    )


def _last_failure(home: Path, week: str) -> tuple[str, str | None]:
    """The kind and detail of the week's most recent committed failure —
    the evidence the close-out's question cites."""
    notes = sorted(_committed_failure_notes(home, week))
    if not notes:
        return "unknown", None
    try:
        text = gitops._git(home, "show", f"HEAD:{notes[-1]}").stdout  # noqa: SLF001
    except gitops.GitOpsError:
        return "unknown", None
    kind = "unknown"
    detail: str | None = None
    for line in text.splitlines():
        if line.startswith("- failure: "):
            kind = line.removeprefix("- failure: ").strip() or "unknown"
        elif line.startswith("- detail: "):
            detail = line.removeprefix("- detail: ").strip() or None
    return kind, detail


def _close_out_pending_week(
    home: Path, *, run_id: str, week: str, attempts: int, cap: int
) -> RunResult:
    """Write a close-out the cap already earned but no run has written yet.

    This is a HOLD, not an attempt: it takes ownership of nothing, makes no
    model call and increments no count (02-schema §3a — "a close-out ... is
    retried by the next run, is idempotent ... and increments no count of
    its own").
    """
    kind, detail = _last_failure(home, week)
    # Nothing of this run landed — it took ownership of nothing and made no
    # model call — so `applied` is 0 and FW-85's producer space gives
    # `EXIT_REFUSED`, the same rule `_execute_manifest`'s close-out follows.
    closed_text = _closed_note_text(
        week=week, attempts=attempts, kind=kind, detail=detail, unfinished=[],
        applied=0,
    )
    questions = _close_out_questions(
        week=week, attempts=attempts, kind=kind, detail=detail, unfinished=[],
        applied=0,
    )
    started = chrono.now_iso()
    text = _report_text(
        date=started[:10], run_id=run_id, model="none", selected=(),
        population_count=0, excluded=0, model_calls=0,
        guard=0, questions=questions,
        reason=(
            f"the week that opened {week} reached the attempt cap ({attempts} "
            f"of {cap}); it is closed and nothing was decided"
        ),
    )
    # Review B m3 (2026-12-04): the scheduler keeps this week due until the
    # close-out is written. Journal the try BEFORE the write, so a write
    # that raises still arms the two-hour cooldown instead
    # of being re-entered on the next tick, and journal the failure as
    # `failed`, so the health view shows it.
    _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "close-out-attempt", "week": week})
    try:
        report_path = _commit_failed_attempt(
            home, None, coverage_path=None, coverage_before=None,
            report_text=text, date=started[:10], run_id=run_id, week=week,
            started=started, attempt=attempts, cap=cap, kind=kind, detail=detail,
            closed_text=closed_text, write_note=False,
        )
    except Exception as exc:  # noqa: BLE001 — recorded, then re-raised unchanged
        _journal(home, {
            "at": chrono.now_iso(), "run": run_id, "status": "failed", "week": week,
            "reason": (f"the close-out of the week that opened {week} could not be written "
                       f"({type(exc).__name__}: {exc}); it is tried again after the two-hour pause")[:300],
        })
        raise
    _journal(home, {
        "at": chrono.now_iso(), "run": run_id, "status": "week-closed",
        "week": week, "attempts": attempts, "failure": kind,
    })
    return RunResult(
        "closed", EXIT_REFUSED, run_id, 0, (), 0, 0, 1, str(report_path)
    )


def _commit_phase_a_failure(
    home: Path, *, dry_run: bool, week: str, attempt: int, cap: int,
    run_id: str, started: str, kind: str, detail: str | None,
    model: str, population_count: int, excluded: int, model_calls: int,
    guard: int, reason: str, journal_text: str | None = None,
    manual: bool = False, classified: dict[str, str] | None = None,
) -> Path | None:
    """The committed trace for a failure BEFORE the run's own ledger-write
    span exists — a failed first model call, a runaway after it, an invalid
    selection (A15).  Returns the published report path, or ``None``.

    These paths published no report before and still do not, EXCEPT when
    this attempt is the one that reaches the cap: the close-out's question
    has to land in `latest-report.md`, because that is the only file
    `overseer open` reads it from.  A dry run writes nothing at all.
    """
    if dry_run:
        return None
    closed_text, questions = _close_out_if_exhausted(
        home, week=week, attempts=attempt, cap=cap, kind=kind, detail=detail,
        manual=manual,
    )
    report_text = None
    if closed_text is not None:
        report_text = _report_text(
            date=started[:10], run_id=run_id, model=model, selected=(),
            population_count=population_count, excluded=excluded,
            model_calls=model_calls, guard=guard, reason=reason,
            questions=questions,
        )
    published = _commit_failed_attempt(
        home, None, coverage_path=None, coverage_before=None,
        report_text=report_text, date=started[:10], run_id=run_id, week=week,
        started=started, attempt=attempt, cap=cap, kind=kind, detail=detail,
        closed_text=closed_text, journal_text=journal_text,
        trigger=TRIGGER_MANUAL if manual else TRIGGER_SCHEDULED,
        classified=classified,
    )
    if closed_text is None:
        return None
    return published


def _progress_signature(manifest: dict[str, Any]) -> dict[str, int]:
    """S-68 PROGRESS, as a per-unit rank the caller can compare.

    A key absent from the "before" reading counts as 0, so a unit that did
    not exist at the start of the attempt and exists now IS progress. This
    is deliberately not "HEAD moved": reading it that way gets this exact
    stall wrong, because the overseer moves HEAD on every single run — it
    rewrites and commits its report each time.
    """
    signature: dict[str, int] = {}
    for case_id, recipe in (manifest.get("cases") or {}).items():
        states = {
            int(row["n"]): str(row.get("state") or "")
            for row in recipe.get("dispositions") or []
            if isinstance(row, dict) and isinstance(row.get("n"), int)
        }
        for row in recipe.get("items") or []:
            n = int(row["n"])
            state = states.get(n)
            # `not-attempted` ranks 0, exactly like having no disposition at
            # all: it is the record of something that did NOT happen. Ranking
            # it 1 made the first resume of a sheet frozen behind a committed
            # refusal read as progress, because the runner had newly written
            # down that item 2 was never dispatched. Naming a non-event is
            # not movement toward a terminal value.
            signature[f"item:{case_id}:{n}"] = (
                2 if state in _TERMINAL_ITEM_STATES
                else 0 if state in (None, "not-attempted")
                else 1
            )
    for operation in manifest.get("maintenance") or []:
        signature[f"maintenance:{operation.get('id')}"] = (
            2 if operation.get("state") in {"applied", "refused"} else 1
        )
    for case_id, recipe in (manifest.get("cases") or {}).items():
        # SK3: a skill step made (or finally refused) is movement too; a
        # sheetless skill pair has no item to show it.
        step = recipe.get("skill")
        if isinstance(step, dict):
            signature[f"skill:{case_id}"] = (
                2 if step.get("state") in {"applied", "refused"} else 0
            )
    return signature


def _made_progress(before: dict[str, int], after: dict[str, int]) -> bool:
    return any(value > before.get(key, 0) for key, value in after.items())


def _scan_manifest_or_refuse(manifest: dict[str, Any]) -> None:
    """Scan prepared free text while excluding code-owned content hashes."""
    hits: list[str] = []

    def visit(value: Any, key: str = "") -> None:
        if isinstance(value, dict):
            for child_key, child in value.items():
                visit(child, str(child_key))
        elif isinstance(value, list):
            for child in value:
                visit(child, key)
        elif isinstance(value, str) and key not in {
            "sheet_sha", "sheet_digest", "start_head", "prepared_head",
            # SK3: a skill step's compare-and-swap hash (64 hex digits).
            "expect_sha",
        }:
            if scan.scan(value):
                hits.append(key or "value")

    visit(manifest)
    if hits:
        raise OverseerError(
            "prepared manifest secret scan refused field(s): "
            + ", ".join(sorted(set(hits)))
        )


def _reserved_case_id(existing: set[str]) -> str:
    for _ in range(64):
        candidate = "case-" + uuid.uuid4().hex[:8]
        if candidate not in existing:
            return candidate
    raise OverseerError("could not reserve a successor case id")


def _prepare_manifest(
    home: Path,
    stage: Path,
    *,
    run_id: str,
    started: str,
    model: str,
    selected: tuple[str, ...],
    population_count: int,
    excluded: int,
    model_calls: int,
    guard: int,
    coverage_text: str,
    questions: dict[str, Any],
    findings: list[dict[str, Any]],
    prepared: list[tuple[Path | None, Path, batch.Sheet | None]],
    model_updates: list[dict[str, Any]] | tuple[()] = (),
    runner_notes: list[str] | None = None,
    journal_text: str | None = None,
    trigger: str = TRIGGER_SCHEDULED,
    sessions: list[dict[str, Any]] | None = None,
    decisions: dict[str, int] | None = None,
    skill_steps: dict[Path, "skills_mod.SkillStep"] | None = None,
    skills_info: dict[str, Any] | None = None,
    project_notice_rows: list[dict[str, str]] | None = None,
    registration_rows: list[dict[str, str]] | None = None,
    policy_lines: list[str] | None = None,
    withdraw: list[dict[str, str]] | None = None,
    question_notes: list[str] | None = None,
    review: dict[str, int | None] | None = None,
) -> dict[str, Any]:
    existing = {row["case"] for row in cases.list_cases(home, only_ok=True)}
    recipes: dict[str, Any] = {}
    order: list[str] = []
    notes = list(runner_notes or [])
    for case_file, sheet_file, loaded in prepared:
        if case_file is None:
            continue
        case_id = _reserved_case_id(existing | set(recipes))
        case_data = _yaml_mapping(case_file)
        case_data["run_id"] = run_id
        # 2026-09-25: an evidence item quoting a heading line is dropped
        # before the case text is frozen into the committed run record, and
        # said in the report; the rest of the case records. 2026-09-26: so
        # is one whose quote or ref matched the secret scan (the whole-stage
        # scan, `_secret_files`, already let exactly those hits through).
        case_data, dropped_evidence = cases.split_runner_evidence(case_data)
        notes.extend(
            f"case {case_id}: evidence from {row['ref']} dropped — {row['reason']}"
            for row in dropped_evidence
        )
        case_text = _yaml_text(case_data)
        step = (skill_steps or {}).get(case_file)
        if loaded is None:
            # SK3: a sheetless skill pair -- a rewrite or a retirement that
            # moves no lesson. Its case is recorded and its step made; there
            # is no sheet to apply.
            recipes[case_id] = {
                "case_name": case_file.name,
                "case_text": case_text,
                "sheet_name": sheet_file.name,
                "sheet": None,
                "sheet_sha": None,
                "sheet_digest": None,
                "items": [],
                "maintenance": [],
                "dispositions": [],
                "dropped_evidence": dropped_evidence,
                **({"skill": step.to_json()} if step is not None else {}),
            }
            order.append(case_id)
            continue
        sheet_data = _yaml_mapping(sheet_file)
        sheet_data["case"] = case_id
        for item in sheet_data.get("items") or []:
            if item.get("verb") == "defer" and item.get("until") is None:
                item["until"] = (
                    datetime.now(timezone.utc) + timedelta(days=DEFAULT_DEFER_DAYS)
                ).date().isoformat()
        sheet_text = _yaml_text(sheet_data)
        effective_path = stage / f"effective-{sheet_file.name}"
        _write_stage(stage, effective_path, sheet_text)
        effective = batch.load_sheet(effective_path)
        assert effective.sheet_sha is not None and effective.sheet_digest is not None
        recipes[case_id] = {
            "case_name": case_file.name,
            "case_text": case_text,
            "sheet_name": sheet_file.name,
            "sheet": sheet_text,
            "sheet_sha": effective.sheet_sha,
            "sheet_digest": effective.sheet_digest,
            "items": [
                {
                    "n": item.n,
                    "id": item.id,
                    "verb": item.verb,
                }
                for item in effective
            ],
            "maintenance": [],
            "dispositions": [],
            "dropped_evidence": dropped_evidence,
            # SK3: the skill step this pair carries (made before the case is
            # recorded for a write, after the sheet for a retirement).
            **({"skill": step.to_json()} if step is not None else {}),
        }
        order.append(case_id)
    manifest: dict[str, Any] = {
        "version": 1,
        "run_id": run_id,
        "actor": "overseer",
        "status": "unfinished",
        "outcome": None,
        "start_head": gitops.head_sha(home),
        "started": started,
        "date": started[:10],
        # 02-schema §3a, the attempt-counting fields. This record is opened
        # by the attempt that produced it, so its count starts at 1: every
        # earlier attempt of the same week failed before this point and left
        # a committed failure note instead (see `week_attempts`).
        "week": week_key(week_boundary(time.time())),
        # 2026-09-24: a MANUAL run's own attempt counts nothing, so the
        # record it opens starts at 0; only a scheduled resume adds to it.
        "trigger": trigger,
        "attempt_count": 0 if trigger == TRIGGER_MANUAL else 1,
        "last_attempt_at": started,
        "progress_at": None,
        "failure": None,
        "failure_detail": None,
        "model": model,
        "selected": list(selected),
        "population_count": population_count,
        "excluded": excluded,
        "model_calls": model_calls,
        "guard": guard,
        "coverage": coverage_text,
        "inputs": [],
        "reconsider_observations": [],
        "report": (stage / "report.md").read_text(encoding="utf-8"),
        "questions": questions,
        # Follow-ups 2 (overseer-asks gate r3 NIT 2): runner notes on kept
        # asks (wording), published under "Questions for you".
        "question_notes": list(question_notes or []),
        # S-122 (§3.8): the asks and approvals phase B
        # withdrew as moot ({id, why}); the finalize applies them under its
        # lock, against the index as it stands then.
        "withdraw": [dict(row) for row in (withdraw or [])],
        # Runner notes include pairs and lines dropped before apply, as
        # well as other notes such as a dropped question.
        "runner_notes": notes,
        # The run's journal, already secret-scanned (a hit is the stub), so
        # a resume can put it back in the rebuilt stage the way the report
        # is put back. `None` when it holds only its header line.
        "journal": journal_text,
        # S-105: the week's census of hand steps, as phase B was given
        # it (the `hand-steps-this-week` row), so a resume's
        # published report lists the same steps the overseer read. The rebuilt
        # stage of a resume has no `health.yaml`. A record made before this
        # field has none and its report is left as the model wrote it.
        "hand_steps": _staged_hand_steps(stage),
        # S-106: the run's validated project notices ({project, text,
        # case?}), kept in the record so a resumed run writes the same ones.
        # A record made before this field has none.
        "notices": [dict(row) for row in (project_notice_rows or [])],
        # S-112: the plain project registrations phase B asked for
        # ({path, case, why}), validated for shape. The runner registers each
        # when the record executes and writes the outcome into its row
        # (`result`, `reason`), so a resume reports the same outcome.
        "registrations": [dict(row) for row in (registration_rows or [])],
        # S-112 (gate r1 MINOR 1): the host policy's switches since the
        # last run, as report lines with their undo, so a resume reports the same.
        "policy_lines": list(policy_lines or []),
        "findings": findings,
        "case_order": order,
        "cases": recipes,
        "ledger_effects": [],
        "remaining": order,
        "maintenance": [
            _model_operation(payload, ordinal=index)
            for index, payload in enumerate(model_updates, start=1)
        ],
        # 2026-09-28: one row per model session this run made -- its
        # transcript copy in the cache (`session_copies`): id, cache-relative
        # path, size, entry and block counts. Counts only, never text.
        "sessions": [dict(row) for row in (sessions or [])],
    }
    if decisions:
        # 2026-09-28 (follow-up 4): the decisions phase B staged and how many
        # the runner dropped, for the run's status line and report.
        manifest["decisions"] = {
            "staged": int(decisions.get("staged") or 0),
            "dropped": int(decisions.get("dropped") or 0),
            # S-101: lines of KEPT sheets taken off because
            # their preview said they would be refused (not pairs).
            "lines_dropped": int(decisions.get("lines_dropped") or 0),
        }
    if review is not None:
        # Humane UI lane 5 (02 §3a.13a): the week's review in counts, for
        # the weekly report's tiles -- never read from the report's prose.
        manifest["review"] = dict(review)
    if skills_info is not None:
        # SK3 (S-107 part 6): what overseer.skill_writing meant for
        # this run and the steps kept as drafts (committed with this record).
        manifest["skills"] = {**skills_info, "week": manifest["week"]}
    _scan_manifest_or_refuse(manifest)
    return manifest


def _publish_manifest(
    home: Path, intent: intents.Intent, manifest: dict[str, Any], coverage_path: Path
) -> Path:
    path = execution_evidence.manifest_path(home, cast(str, manifest["run_id"]))
    paths = [coverage_path, path]
    journal = _manifest_journal(home, manifest)
    paths += _write_discovery_week(home, intent, manifest)
    intents.add_step(intent, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(path, _manifest_text(manifest), fsync=True)
    if journal is not None:
        # The run's first commit after phase B carries its journal, so a
        # crash before finalize cannot lose it (2026-09-24).
        intents.add_step(intent, journal[0])
        journal[0].parent.mkdir(parents=True, exist_ok=True)
        fsops.atomic_write(journal[0], journal[1], fsync=True)
        paths.append(journal[0])
    paths += _write_skill_drafts(home, intent, manifest)
    intents.complete(intent)
    gitops.stage_and_commit(
        home, paths, intent.commit_subject, None
    )
    intents.finish(intent)
    return path


def _write_skill_drafts(
    home: Path, intent: intents.Intent, manifest: dict[str, Any]
) -> list[Path]:
    """SK3 (S-107 part 6, D10): the skills phase B built or changed
    while writing was not in effect, each checked by the writer's rules
    and kept in the ledger at ``overseer/skills/<week>/drafts/<name>/``. They
    go in the run record's own commit, under its intent; a file an earlier
    run of the same week left in a draft's folder and this draft no longer
    has is taken out. Answers the paths to commit. The caller holds the
    ledger lock."""
    info = manifest.get("skills")
    if not isinstance(info, dict):
        return []
    week = str(info.get("week") or manifest.get("week"))
    drafts = [d for d in info.get("drafts") or [] if isinstance(d, dict)]
    paths: list[Path] = []
    for path in skills_mod.stale_draft_files(home, week, drafts):
        intents.add_step(intent, path)
        path.unlink()
        paths.append(path)
    for path, text in skills_mod.draft_files(home, week, drafts):
        intents.add_step(intent, path)
        path.parent.mkdir(parents=True, exist_ok=True)
        fsops.atomic_write(path, text, fsync=True)
        paths.append(path)
    return paths


def _write_discovery_week(
    home: Path, intent: intents.Intent, manifest: dict[str, Any]
) -> list[Path]:
    """SK4 (S-107): this run's skill candidates and phase B's
    dispositions, added to ``overseer/skills/<week>.yaml`` in the run
    record's own commit, under its intent; next week's phase S reads them
    back as ``history.yaml``. A run with neither writes nothing. Answers the
    paths to commit. The caller holds the ledger lock."""
    info = (manifest.get("skills") or {}).get("discovery")
    if not isinstance(info, dict):
        return []
    entry = discovery_mod.week_entry(
        cast(str, manifest["run_id"]), cast(str, manifest.get("started") or chrono.now_iso()), info,
    )
    if entry is None:
        return []
    week = str((manifest.get("skills") or {}).get("week") or manifest.get("week"))
    path = discovery_mod.week_path(home, week)
    notes = manifest.setdefault("runner_notes", [])
    try:
        merged, _ = _publication_base(home, path, lambda text: discovery_mod.week_text(text, week, entry), notes)
    except (OSError, OverseerError, gitops.GitOpsError) as exc:
        notes.append(f"{path.name}: weekly discovery publication held ({type(exc).__name__}); "
                     "this run's decisions are preserved in its manifest.")
        return []
    intents.add_step(intent, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(path, merged or discovery_mod.week_text(None, week, entry), fsync=True)
    return [path]


def _manifest_journal(home: Path, manifest: dict[str, Any]) -> tuple[Path, str] | None:
    """The journal a run record carries, as (ledger path, text)."""
    text = manifest.get("journal")
    if not isinstance(text, str) or not text:
        return None
    return (
        model_journal_ledger_path(home, cast(str, manifest["date"]), cast(str, manifest["run_id"])),
        text,
    )


_RECEIPT_RESULT_RE = re.compile(
    r"sheet=\S*#(?P<sha>[0-9a-f]{6,64}) item=(?P<n>\d+) "
    r"(?P<id>lrn-[0-9a-f]{8}) (?P<verb>[a-z][a-z0-9-]*) → "
    r"(?P<state>applied|already-applied|refused|stopped) \(exit (?P<rc>-?\d+)\)"
)


def _receipt_results(
    home: Path, case_id: str, recipe: dict[str, Any]
) -> dict[int, batch.ItemResult]:
    try:
        application = cases.show(home, case_id, evidence_only=False).sections["Application"]
    except cases.CaseError:
        return {}
    expected = {int(row["n"]): row for row in recipe["items"]}
    results: dict[int, batch.ItemResult] = {}
    for line in application.splitlines():
        match = _RECEIPT_RESULT_RE.search(line)
        if match is None or match.group("sha") != recipe["sheet_sha"]:
            continue
        n = int(match.group("n"))
        row = expected.get(n)
        if row is None or row["id"] != match.group("id") or row["verb"] != match.group("verb"):
            raise OverseerError(f"committed receipt identity mismatch for {case_id} item {n}")
        results[n] = batch.ItemResult(
            n=n, id=row["id"], verb=row["verb"], rc=int(match.group("rc")),
            state=match.group("state"),
        )
    return results


def _receipt_completed(
    home: Path, case_id: str, recipe: dict[str, Any]
) -> dict[int, batch.ItemResult]:
    return {
        n: item for n, item in _receipt_results(home, case_id, recipe).items()
        if item.state in ("applied", "already-applied") and item.rc == 0
    }


def _manifest_introduction(home: Path, run_id: str) -> str:
    manifest = execution_evidence.manifest_path(home, run_id)
    relpath = names.relative_key(home.resolve(), manifest)
    commits = gitops._git(  # noqa: SLF001 -- first committed recipe boundary
        home, "log", "--diff-filter=A", "--format=%H", "--reverse", "--", str(relpath)
    ).stdout.splitlines()
    if not commits:
        raise OverseerError(f"unfinished run {run_id} has no committed prepared boundary")
    return commits[0]


#: C8 (S-108): the ledger roots a lesson's record file lives under --
#: a skill bucket (`skills/`), a project bucket (`projects/`) or the user
#: bucket (`user/`), the first three members of `ledger._LAYOUT`. Crash
#: recovery looked in `skills` alone, so a lesson in a project or the user
#: scope was never found at its proof commit and every verb but a move was
#: reported as not established.
_RECORD_ROOTS = ("skills", "projects", "user")


def _record_at_commit(
    home: Path, sha: str, record_id: str
) -> tuple[Path, Record] | None:
    paths = gitops.git_path_list(home, "ls-tree", "-r", "-z", "--name-only", sha, "--", *_RECORD_ROOTS)
    matches = [path for path in paths if Path(path).name == f"{record_id}.md"]
    if len(matches) != 1:
        return None
    text = gitops._git(home, "show", f"{sha}:{matches[0]}").stdout  # noqa: SLF001
    try:
        return Path(matches[0]), Record.from_text(text)
    except Exception:
        return None


def _candidate_establishes(
    home: Path, committed: tuple[Path, Record] | None, item: dict[str, Any]
) -> bool:
    if committed is None:
        return item["verb"] in {"supersede", "rehome", "rescope"}
    path, record = committed
    verb = item["verb"]
    if verb == "route":
        routing = record.routing or {}
        return record.status == "routed" and (
            item.get("dest") is None
            or routing.get("destination") == item.get("dest")
        )
    if verb == "reject":
        return record.status == "rejected"
    if verb == "defer":
        return record.status == "deferred" and str(record.deferred_until) == str(
            item.get("until")
        )
    if verb in {"undefer", "reopen"}:
        return record.status == "pending"
    if verb == "retire":
        return (
            record.status == "superseded"
            and record.superseded_by == build_covered_by(cast(str, item["covered_by"]))
        )
    if verb == _LEGACY_RETIRE_ALIAS:
        covered_by = item.get("covered_by")
        expected = "canon" if covered_by is None else build_covered_by(cast(str, covered_by))
        return record.status == "superseded" and record.superseded_by == expected
    if verb == "supersede":
        return (
            record.status == "superseded"
            and record.superseded_by == item.get("new_id")
        )
    if verb == "revise":
        return cast(str, item.get("text") or "") in record.body
    if verb == "replace":
        # E1 fold 1 (gate D1): the proof commit superseded the first lesson.
        # Whether the whole line applied is `_mutation_proven_completed`'s
        # state read (`batch.replace_made`), never this commit's.
        return record.status == "superseded" and bool(record.superseded_by)
    if verb == "restate":
        # C4 (S-108): the proof commit left the closed lesson with the
        # note this line's text carries (`verbs.restate_key_of`); the lesson's
        # own status is untouched by design, so the note is the only evidence.
        key = verbs.restate_key_of(home, item)
        return key is not None and record.note_has_key(key)
    if verb == "note":
        key = item.get("key")
        return key is not None and record.note_has_key(cast(str, key))
    if verb == "confirm-held":
        return record.last_confirmed is not None
    if verb == "confirm-recurrence":
        return any(row.get("ref") == item.get("event") for row in record.recurrences)
    if verb == "dismiss-suspect":
        return any(row.get("ref") == item.get("event") for row in record.dismissed_suspects)
    if verb == "link-contradicts":
        return item.get("target") in record.contradicts
    if verb == "followup-done":
        return record.follow_up is None and record.follow_up_done is not None
    if verb == "premises":
        # S-104: the commit wrote the field; what values its
        # probes saw is the commit's own, not something to compare again.
        return record.premises is not None
    if verb in {"rehome", "rescope"}:
        try:
            _scope, bucket, _project = verbs._resolve_move_target(
                home, cast(str, item["to"])
            )
        except verbs.VerbError:
            return False
        return path.parent.parent == bucket.relative_to(home)
    return False


def _verified_item_commit(home: Path, run_id: str, case_id: str, recipe: dict, row: dict,
                          fields: dict, after: str) -> str | None:
    """Verify the original item at its mutation commit without changing host or ledger."""
    n = row["n"]
    ref = execution_evidence.ExecutionRef(
        run_id=run_id, case_id=case_id,
        sheet_sha=recipe["sheet_sha"], sheet_digest=recipe["sheet_digest"],
        item=n, record_id=row["id"], verb=row["verb"], actor="overseer",
    )
    if fields.get("collapse"):
        sha = execution_evidence.find_compound_proof_commit(
            home, ref, after=after
        )
    else:
        sha = execution_evidence.find_mutation_commit(home, ref, after=after)
    if sha is None:
        return None
    # The canonical trailer/compound lookup is necessary but not enough:
    # require the candidate to have changed this record and require the
    # current ledger to classify the exact original item as established.
    changed = gitops._git(  # noqa: SLF001 -- candidate content verification
        home, "diff-tree", "--no-commit-id", "--name-only", "-r", sha
    ).stdout.splitlines()
    if not any(row["id"] in path for path in changed):
        raise OverseerError(
            f"mutation proof {sha[:8]} did not change {row['id']}"
        )
    if not _candidate_establishes(
        home, _record_at_commit(home, sha, row["id"]), fields
    ):
        raise OverseerError(
            f"mutation proof {sha[:8]} does not establish original item {n}"
        )
    return sha


def _mutation_proven_completed(
    home: Path,
    manifest: dict[str, Any],
    case_id: str,
    recipe: dict[str, Any],
    existing: dict[int, batch.ItemResult],
) -> dict[int, batch.ItemResult]:
    """Recover unreceipted committed ledger effects without replaying them."""
    completed = dict(existing)
    after = _manifest_introduction(home, cast(str, manifest["run_id"]))
    for row in recipe["items"]:
        n = int(row["n"])
        if n in completed:
            continue
        fields = YAML(typ="safe").load(recipe["sheet"])["items"][n - 1]
        sha = _verified_item_commit(home, manifest["run_id"], case_id, recipe, row, fields, after)
        if sha is None:
            continue
        evidence = "ledger mutation verified against original item"
        if row["verb"] == "replace":
            # E1 fold 1 (gate D1): established only when the state read
            # `batch.classify` makes says applied. A half-applied merge is
            # left out of `completed` -- not raised -- so the resumed sheet
            # re-dispatches the line and the verb finishes the merge.
            made = batch.replace_made(home, row["id"], fields)
            if made is None:
                continue
            recomp = verbs.recompile(
                home, no_push=True, only_records=verbs.replace_host_records(home, row["id"])
            )
            refused = verbs.recompile_refusals(recomp, made.id)
            if refused:
                completed[n] = batch.ItemResult(
                    n=n, id=row["id"], verb=row["verb"], rc=1,
                    state="unresolved-host", detail="; ".join(refused),
                )
                continue
            completed[n] = batch.ItemResult(
                n=n, id=row["id"], verb=row["verb"], rc=0, sha=sha,
                state="applied", evidence="host result established by recompile",
            )
            continue
        if row["verb"] in batch._HOST_OUTCOME_VERBS:  # noqa: SLF001 -- shared executor contract
            # a-apply hand-off (2026-12-04): a reconsider reject/defer
            # takes the placed lesson's line out after its ledger commit;
            # a deferred lesson has left `resolved/`, where the recompile
            # below looks. Finish that retirement first (a no-op when the
            # lesson was not placed or its line already left).
            refused = (
                verbs.finish_reconsider_retirement(home, row["id"], sha, verb=row["verb"])
                if row["verb"] in verbs.RECONSIDER_RETIRING_VERBS else []
            )
            # Sweep 2, R2 (2026-09-27): this item's own target(s) only --
            # see steward._recovered_items.
            recomp = verbs.recompile(home, no_push=True, only_records=[row["id"]])
            refused = refused + verbs.recompile_refusals(recomp, row["id"])
            if refused:
                completed[n] = batch.ItemResult(
                    n=n, id=row["id"], verb=row["verb"], rc=1,
                    state="unresolved-host", detail="; ".join(refused),
                )
                continue
            evidence = "host result established by recompile"
        completed[n] = batch.ItemResult(
            n=n, id=row["id"], verb=row["verb"], rc=0, sha=sha,
            state="applied", evidence=evidence,
        )
    return completed


def _observation_id(run_id: str, index: int) -> str:
    return "obs-" + hashlib.sha256(f"{run_id}:{index}".encode()).hexdigest()[:8]


def _defaulted_asks(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """The run's indexed asks that carry a default (every ask this runner
    indexes since S-117; none in a record made before)."""
    index = manifest.get("questions")
    rows = index.get("questions") if isinstance(index, dict) else None
    return [
        row for row in rows or []
        if isinstance(row, dict) and row.get("kind") == "ask"
        and isinstance(row.get("default"), str) and row["default"].strip()
        and isinstance(row.get("id"), str)
    ]


def _record_defaults(home: Path, manifest: dict[str, Any]) -> list[str]:
    """S-117 (decision 4 of the 2026-10-31b round: "every
    question carries a stated default and the overseer acts on it in the same
    run, reports it as a decision, and releases the waiting lessons").

    For every ask the run indexed, record on each case it cites -- or on the
    case that has since superseded it, this run's own successor included --
    the observation `ask defaulted q-…; default applied: <default>`, by the
    overseer, with ref `overseer-run:<run>`. A case that DEFERRED its lessons
    then hands them back to the steward with the default as their context
    (`steward._reconsider_proposals`), exactly as an answer would (S-96), so
    no lesson waits on the user. Each observation id is derived from the run,
    the ask and the case, so a resumed run records nothing twice. Answers the
    cases observed, in order.

    Fix round 1 (gate r1 MAJOR 1): a case still parked for the overseer
    after this run's apply (no successor of this run superseded it) is NOT
    observed: the default decided none of its lessons, and
    `cases.held_lessons` keeps holding them. :func:`_parked_cited` names such
    cases, and the report says the default did not reach them."""
    run_id = cast(str, manifest["run_id"])
    asks = _defaulted_asks(manifest)
    if not asks:
        return []  # no case index read for a run that asked nothing
    links = conversation.superseded_links(home)
    parked = _awaiting_ids(home)
    observed: list[str] = []
    for row in asks:
        seen: set[str] = set()
        for cited in row.get("cases") or []:
            if not isinstance(cited, str):
                continue
            case_id = conversation.current_case(home, cited, links)
            if case_id in seen or case_id in parked:
                continue
            seen.add(case_id)
            reserved = "obs-" + hashlib.sha256(
                f"{run_id}:ask-default:{row['id']}:{case_id}".encode()
            ).hexdigest()[:8]
            cases.observe(
                home, case_id, "statement",
                text=conversation.ask_defaulted_text(row["id"], row["default"]),
                by="overseer", ref=f"overseer-run:{run_id}", reserved_id=reserved,
            )
            observed.append(case_id)
    return observed


def _awaiting_ids(home: Path) -> set[str]:
    """The ids of the cases still parked for the overseer and undecided
    (`cases.awaiting_overseer`, the hold's own definition)."""
    return {
        str(row["case"]) for row in cases.awaiting_overseer(home)
        if isinstance(row.get("case"), str)
    }


def _parked_cited(home: Path, manifest: dict[str, Any]) -> dict[str, dict[str, list[str]]]:
    """Fix round 1 (gate r1 MAJOR 1): for each ask with a default, the cases
    it cites whose line of successors still ends at a case parked for the
    overseer once this run's apply is done. The model was told to decide
    such a case by the default through a successor; when it staged none, or
    the successor was refused, the default reached none of that case's
    lessons and `cases.held_lessons` still holds them. Answers, per such
    ask, ``{"held": [...], "reached": [...]}``: the parked cases, and the
    cases the default did reach. Asks citing no parked case are left out."""
    asks = _defaulted_asks(manifest)
    if not asks:
        return {}  # no case index read for a run that asked nothing
    links = conversation.superseded_links(home)
    parked = _awaiting_ids(home)
    found: dict[str, dict[str, list[str]]] = {}
    for row in asks:
        held: list[str] = []
        reached: list[str] = []
        for cited in row.get("cases") or []:
            if not isinstance(cited, str):
                continue
            case_id = conversation.current_case(home, cited, links)
            bucket = held if case_id in parked else reached
            if case_id not in bucket:
                bucket.append(case_id)
        if held:
            found[row["id"]] = {"held": held, "reached": reached}
    return found


def _default_lines(
    manifest: dict[str, Any], parked: dict[str, dict[str, list[str]]] | None = None,
    *, withdrawn: list[dict[str, str]] | None = None,
    dropped: set[str] | None = None,
) -> list[str]:
    """The report's "Decided in the user's stead" lines for the run's asks:
    each default applied, and, listed apart, the asks that would change the
    user's system or register a host, where the default changed nothing.
    An ask whose default did not reach a case still parked for the overseer
    (*parked*, from :func:`_parked_cited`) gets no "applied" line: it is
    named under "Refused / could not do" (:func:`_default_refusals`).
    A needs-you ask the finalize dropped at publish (*dropped*, fix round 2,
    gate r2 NIT 4) gets no "needs you" line: it was not indexed, and its
    drop is named under "Refused / could not do"."""
    parked = parked or {}
    dropped = dropped or set()
    applied: list[str] = []
    unchanged: list[str] = []
    for row in _defaulted_asks(manifest):
        if row["id"] in dropped and conversation.asks_the_user(row):
            continue
        if row.get("register"):
            unchanged.append(f"{row['id']} would register a host: {row['default']}")
        elif row.get("system") is True:
            unchanged.append(f"{row['id']} would change your system: {row['default']}")
        elif conversation.asks_the_user(row):
            # S-122: a key of the closed list; nothing done.
            unchanged.append(f"{row['id']} needs you ({row.get('because')}): {row['default']}")
        elif row["id"] not in parked:
            applied.append(
                f"{row['id']} asked and not waited for; applied its default: {row['default']}"
            )
    # S-122 (§1.3): each ask or approval withdrawn as moot,
    # with its reason; the inbox shows it with "Ask me anyway". Fix round 1
    # (gate r1 MINOR 6): only the withdrawals the finalize APPLIED
    # (*withdrawn*, `Carried.applied`), never the model's list: one it could
    # not apply is said under "Refused / could not do" instead.
    gone = [
        f"{entry['id']} withdrawn: I stopped asking because {entry['why']}"
        for entry in withdrawn or []
        if isinstance(entry, dict) and entry.get("id") and entry.get("why")
    ]
    return [*applied, *unchanged, *gone]


def _default_refusals(
    manifest: dict[str, Any], parked: dict[str, dict[str, list[str]]],
) -> list[str]:
    """Fix round 1 (gate r1 MAJOR 1): one "Refused / could not do" line per
    ask whose default did not reach a cited case still parked for the
    overseer, naming the cases it did reach, if any."""
    lines: list[str] = []
    for row in _defaulted_asks(manifest):
        entry = parked.get(row["id"])
        if not entry:
            continue
        reached = entry["reached"]
        tail = f" (it was applied to {', '.join(reached)})" if reached else ""
        lines.append(
            f"{row['id']}: default not applied to {', '.join(entry['held'])} — still "
            "parked for the overseer; its lessons stay held until a successor decides it"
            + tail
        )
    return lines


#: The run-record fields the finalize write OWNS (A17). Everything else on
#: the record is whatever HEAD already says, so the publish can never carry
#: a stale in-memory copy back over committed truth.
_FINALIZE_OWNED_FIELDS = (
    "cases", "remaining", "attempt_count", "last_attempt_at", "progress_at",
    "failure", "failure_detail", "halt_code", "week", "outcome",
    # S-112: each registration's outcome, written as it executes.
    "registrations",
    # S-122: the inbox's rows for each applied lesson.
    "attention_effects",
)


def _finalized_record(
    home: Path, manifest: dict[str, Any], *, status_name: str
) -> dict[str, Any]:
    """A17: re-read the run record from HEAD and change NAMED fields, the
    way the steward's `_update_manifest` does, instead of publishing the
    in-memory copy wholesale.

    The old write republished everything this process happened to hold and
    guarded exactly one key (`ledger_effects`) by re-reading the WORKTREE
    copy, swallowing read errors. It is the same family as the steward's
    stale re-save (A2): one missing key away from erasing committed proof.
    """
    try:
        current = execution_evidence.read_manifest(
            home, cast(str, manifest["run_id"]), at="HEAD"
        )
    except (execution_evidence.ExecutionEvidenceError, gitops.GitOpsError):
        # No committed boundary yet: the in-memory copy IS the only truth.
        current = dict(manifest)
    for field in _FINALIZE_OWNED_FIELDS:
        if field in manifest:
            current[field] = manifest[field]
    current["status"] = status_name
    return current


#: A report rendered inside the finalize's lock, from what the finalize
#: actually applied: `(withdrawals applied, runner notes, ids of the run's
#: asks dropped at publish) -> report text`.
ReportRender = Callable[[list[dict[str, str]], list[str], set[str]], str]


def _write_manifest_truth(
    home: Path,
    manifest: dict[str, Any],
    *,
    report_text: str | ReportRender,
    complete: bool,
    closed: bool = False,
    week: str | None = None,
    closed_text: str | None = None,
) -> tuple[dict[str, Any], Path, Path]:
    path = execution_evidence.manifest_path(home, manifest["run_id"])
    record = _finalized_record(
        home, manifest,
        status_name="closed" if closed else ("complete" if complete else "unfinished"),
    )
    latest = home / "overseer" / "latest-report.md"
    questions_path = home / "overseer" / "open-questions.yaml"
    paths = [path, latest]
    if complete:
        paths.append(questions_path)
    journal = _manifest_journal(home, manifest)
    if journal is not None:
        paths.append(journal[0])
    closed_note = (
        failures_dir(home, week) / "closed.md"
        if closed_text is not None and week is not None
        else None
    )
    if closed_note is not None:
        paths.append(closed_note)
    # CU-3: this commit publishes a report that carries the census (the
    # finalizer and the partial report both put it in), so it moves the cursor.
    cursor = _census_cursor_for(home, cast("dict[str, Any] | None", manifest.get("hand_steps")), cast(str, manifest["run_id"]))
    if cursor is not None:
        paths.append(cursor[0])
    with intents.ledger_write(home):
        report_path = _dated_report_path(home, manifest["date"], manifest["run_id"])
        paths.append(report_path)
        if any(f.get("acted_on") for f in manifest.get("findings", [])):
            try:
                previous = execution_evidence.read_manifest(home, manifest["run_id"], at="HEAD")
            except execution_evidence.ExecutionEvidenceError:
                previous = {}
            if previous.get("status") == "complete" and "answer_uses" in previous:
                if previous["answer_uses"]:
                    # a finalize rolled forward by recovery publishes here
                    _start_answer_notices(home, cast(str, manifest["run_id"]))
                return previous, report_path, latest
        index_rows: dict[str, Any] | None = None
        withdrawn_rows: list[dict[str, Any]] | None = None
        applied: list[dict[str, str]] = []
        carry_notes: list[str] = []
        carry_dropped: set[str] = set()
        if complete:
            # S-122 (§3.8; critique 32): the previous index is
            # read HERE, inside the finalize's own lock span, so an answer or
            # a reopen made while this run was in progress is never lost.
            carried = _carry_forward(
                home, cast(dict[str, Any], record["questions"]),
                cast(list[dict[str, str]], record.get("withdraw") or []),
                run_id=cast(str, manifest["run_id"]),
            )
            index_rows, withdrawn_rows = carried.index, carried.withdrawn
            applied, carry_notes = carried.applied, carried.notes
            carry_dropped = set(carried.dropped)
            if withdrawn_rows is not None:
                paths.append(conversation.withdrawn_path(home))
        # Fix round 1 (gate r1 MINOR 6): the report says what this finalize
        # applied, so it is rendered here, after the carry-forward.
        text = (
            report_text(applied, carry_notes, carry_dropped) if callable(report_text)
            else report_text
        )
        # A17: the record re-read from HEAD after the render and under this
        # lock, so no writer can advance a field it does not own between
        # this read and the write below (the report is rendered in here
        # since fix round 1, so the read before the lock is no longer the
        # last one before the write).
        record = _finalized_record(
            home, manifest,
            status_name="closed" if closed else ("complete" if complete else "unfinished"),
        )
        prior: list[dict] = []
        additions: list[dict] = []
        impact_index = None
        if complete and "answer_uses" not in record and any(f.get("acted_on") for f in record.get("findings", [])):
            prior, additions = report_impacts.publication(home, record, report_path)
            if additions:
                impact_index = home / report_impacts.INDEX
                paths.append(impact_index)
            record["answer_uses"] = [r["id"] for r in [*prior, *additions] if r["run_id"] == record["run_id"]]
        intent = intents.begin(
            home, "overseer-run-finalize", paths,
            f"self-learn: overseer finalize {manifest['run_id']}",
        )
        for target in paths:
            intents.add_step(intent, target)
        path.parent.mkdir(parents=True, exist_ok=True)
        if impact_index is not None:
            fsops.atomic_write(impact_index, json.dumps([*prior, *additions], ensure_ascii=False, indent=2) + "\n", fsync=True)
        record = report_titles.publication_facts(record, text)
        fsops.atomic_write(path, _manifest_text(record), fsync=True)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        fsops.atomic_write(report_path, text, fsync=True)
        fsops.atomic_write(latest, text, fsync=True)
        if cursor is not None:
            cursor[0].parent.mkdir(parents=True, exist_ok=True)
            fsops.atomic_write(cursor[0], cursor[1], fsync=True)
        if closed_note is not None and closed_text is not None:
            closed_note.parent.mkdir(parents=True, exist_ok=True)
            fsops.atomic_write(closed_note, closed_text, fsync=True)
        if journal is not None:
            journal[0].parent.mkdir(parents=True, exist_ok=True)
            fsops.atomic_write(journal[0], journal[1], fsync=True)
        if complete:
            # A14: only a COMPLETED run publishes questions. No failure path
            # reaches this write, so a failed attempt can never blank last
            # week's open questions.
            fsops.atomic_write(
                questions_path, _yaml_text(index_rows), fsync=True
            )
            if withdrawn_rows is not None:
                fsops.atomic_write(
                    conversation.withdrawn_path(home),
                    _yaml_text({"withdrawn": withdrawn_rows}), fsync=True,
                )
        intents.complete(intent)
        gitops.stage_and_commit(home, paths, intent.commit_subject, None)
        intents.finish(intent)
        if record.get("answer_uses"):
            _start_answer_notices(home, cast(str, record["run_id"]))
    return record, report_path, latest


def _start_answer_notices(home: Path, run_id: str) -> None:
    """Review B m1 (2026-12-04): after a publication that cites answers, a
    host whose Today notice file is missing or damaged starts it, every use
    other publications made counted as shown, so Today announces only this
    one's. A file that reads is left alone; a failure only logs."""
    from .. import answer_delivery

    try:
        earlier = [r["delivery_key"] for r in report_impacts.history(home) if r.get("run_id") != run_id]
        answer_delivery.ensure_baseline(home, earlier)
    except (OSError, ValueError, TimeoutError) as exc:
        print(f"self-learn overseer: the answer-notice file was not started ({exc})", file=sys.stderr)


#: Why an id may not be asked again (fix round 1, gate r1 BLOCKER 1).
REASK_APPROVED = (
    "the user approved its plan and no agent has carried it out yet; it stays as approved -- "
    "withdraw it and ask under a new id"
)
REASK_DONE = "the user approved its plan and an agent carried it out; ask under a new id"
REASK_CHOSEN = "the user already answered it by choosing an option; ask under a new id"
#: Fix round 2 (gate r2 BLOCKER 1): an ask reopened after an approval.
REASK_REOPENED = (
    "it was reopened after the user approved an earlier plan, and the inbox still shows that "
    "approval; keep it or withdraw it, and ask a new plan under a new id"
)


def _reask_problems(
    home: Path, previous: list[dict[str, Any]], *,
    choices: list[dict[str, Any]] | None = None,
    outcomes: list[dict[str, Any]] | None = None,
    answered: set[str] | None = None,
) -> dict[str, str]:
    """Fix round 1 (gate r1 BLOCKER 1): each question id a run may not ask
    again, mapped to why.

    - An indexed ask whose plan the user approved (approved, awaiting their
      sudo steps, or done): the approval was for THAT plan. Re-asking the id
      with the earlier `asked_at` kept would carry the user's click over to
      a plan written after it (`approval_track` counts every choice since
      `asked_at`), and the inbox's walk, which has no floor at all, would do
      so under any `asked_at`. It stays as it is until it is done or
      withdrawn; a new plan is a new id.
    - Any other id a choice row names (subject or `answers.ref`), unless the
      ask is still open in *previous* (a choice that decided nothing, or
      approved work that failed): the user answered it by a click, and the
      inbox would show that old answer against new words.

    Words (statements) never block a re-ask: both walks floor them, so a
    later run may ask the same id again (S-117's floor).

    Fix round 2 (gate r2 BLOCKER 1): a plan ask whose floored track is
    open, but which the user approved at any time before (a reopened ask:
    "Ask me anyway" moved its floor past the old click), is not re-asked
    either (:data:`REASK_REOPENED`). The inbox's walk has no floor, so it
    still counts that click; a new plan under the same id would show as
    approved by it, and "Run it now" would carry out the new plan."""
    choices = conversation.choice_rows(home) if choices is None else choices
    outcomes = conversation.outcome_rows(home) if outcomes is None else outcomes
    index_floor = _index_floor(home)
    prior = [row for row in previous if conversation.asks_the_user(row)]
    if answered is None:
        answered = conversation._answered_ids(home, {row["id"] for row in prior}, previous)  # noqa: SLF001
    out: dict[str, str] = {}
    still_open: set[str] = set()
    for row in prior:
        q_id = row["id"]
        if conversation.has_plan(row):
            track = conversation.approval_track(
                row, choices, outcomes,
                since=conversation._answer_floor(row, index_floor),  # noqa: SLF001
            )
            if track.state in ("approved", "awaiting-sudo"):
                out[q_id] = REASK_APPROVED
            elif track.state == "done":
                out[q_id] = REASK_DONE
            elif track.state == "open":
                ever = conversation.approval_track(row, choices, outcomes, since=None)
                if ever.state in ("approved", "awaiting-sudo", "done"):
                    out[q_id] = REASK_REOPENED
                else:
                    still_open.add(q_id)
        elif q_id not in answered:
            still_open.add(q_id)
    for choice in choices:
        answers = choice.get("answers")
        named = {choice.get("subject"), answers.get("ref") if isinstance(answers, dict) else None}
        for q_id in named:
            if (
                isinstance(q_id, str) and q_id.startswith("q-")
                and q_id not in out and q_id not in still_open
            ):
                out[q_id] = REASK_CHOSEN
    return out


def _still_open(
    row: dict[str, Any], answered: set[str], choices: list[dict[str, Any]],
    outcomes: list[dict[str, Any]], floor: datetime | None, now_dt: datetime,
) -> bool:
    """Whether a `needs: user` ask of the previous index stays indexed: it
    is unanswered (answer 4: no age close), or it carries a plan whose
    approval is not finished -- approved, awaiting the user's sudo steps,
    or done within :data:`DONE_APPROVAL_KEEP_DAYS` (the inbox derives the
    approved and done items from the indexed ask). *floor* is the ask's
    :func:`conversation._answer_floor`."""
    if conversation.has_plan(row):
        track = conversation.approval_track(row, choices, outcomes, since=floor)
        if track.state in ("open", "approved", "awaiting-sudo"):
            return True
        done = conversation._utc(track.done_at)  # noqa: SLF001
        return track.state == "done" and done is not None and (
            chrono.age_days(done, now_dt) < DONE_APPROVAL_KEEP_DAYS
        )
    return row["id"] not in answered


@dataclass(frozen=True)
class Carried:
    """What :func:`_carry_forward` publishes: the index; the rows of
    `overseer/withdrawn.yaml` (``None`` when that file is not to be
    written); the withdrawals it actually applied (`{id, why}`), which are
    the only ones the report says were withdrawn; and the runner lines for
    "Refused / could not do" (a withdrawal it could not apply, a re-ask it
    dropped at publish); and the ids of the run's own asks it dropped at
    publish, which the report then does not list as needing the user (fix
    round 2, gate r2 NIT 4)."""

    index: dict[str, Any]
    withdrawn: list[dict[str, Any]] | None
    applied: list[dict[str, str]]
    notes: list[str]
    dropped: tuple[str, ...] = ()


def _publication_base(home: Path, path: Path, parse: Callable[[str], Any],
                      notes: list[str]) -> tuple[Any, str | None]:
    """Validate current bytes, or recover the newest valid committed version.
    A missing working file starts empty only if HEAD also has no such file.
    """
    rel = path.relative_to(home).as_posix()
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raw = None
        if not gitops._git_ok(home, "ls-tree", "HEAD", "--", rel).stdout:
            return None, None
    if raw is not None:
        try:
            return parse(raw.decode("utf-8")), None
        except (UnicodeError, ValueError, YAMLError, conversation.ConversationError):
            pass
    revisions = gitops._git_ok(home, "log", "--first-parent", "--format=%H %ct", "--", rel)
    for revision in revisions.stdout.splitlines():
        rev, seconds = revision.split()
        blob = gitops._git(home, "show", f"{rev}:{rel}", binary=True)
        if blob.returncode:
            break  # do not cross a deletion or an unreadable revision
        try:
            parsed = parse(blob.stdout.decode("utf-8"))
        except (UnicodeError, ValueError, YAMLError, conversation.ConversationError):
            continue
        message = f"{path.name}: recovered from commit {rev[:12]}"
        if raw is not None:
            folder = worker.cache_dir(home) / "overseer" / "recovery"
            folder.mkdir(parents=True, exist_ok=True)
            backup = folder / f"{path.name}-{hashlib.sha256(raw).hexdigest()[:20]}.damaged"
            fsops.atomic_write(backup, raw, mode=0o600, preserve_mode=False)
            message += f"; original bytes in overseer/recovery/{backup.name}"
        notes.append(message)
        return parsed, chrono.now_iso(datetime.fromtimestamp(int(seconds), timezone.utc))
    raise OverseerError(f"{path.name}: no valid committed version for publication")


def _carry_forward(
    home: Path, index: dict[str, Any], withdraw: list[dict[str, str]], *, run_id: str,
) -> Carried:
    """The index a complete run publishes (§3.8, "Carry-forward"): the
    run's own asks, then every `needs: user` ask of the previous index the
    run did not ask again and that is still open (:func:`_still_open`),
    with its first `asked_at` (and its `reopened_at`). A re-emitted id takes
    the model's new text and keeps both. The run's `withdraw:` entries leave
    the index and are appended to `overseer/withdrawn.yaml` with their `why`
    and the whole row (so a reopen puts back exactly what was asked).
    Called under the finalize's lock, so it sees every answer and reopen
    made while the run was in progress. Publication requires a validated
    previous index. An unreadable withdrawal file keeps those asks open.

    Fix round 1 (gate r1 BLOCKER 1, MINOR 6): a re-emitted id the user
    may no longer be asked (:func:`_reask_problems`, read again here, under
    the lock: a click made during the run counts) is dropped and the earlier
    row kept exactly as it was; a named withdrawal that is no longer open
    (answered during the run) or cannot be written is not applied, and both
    are said in :attr:`Carried.notes`."""
    now = chrono.now_iso()
    now_dt = conversation._utc(now) or datetime.now(timezone.utc)  # noqa: SLF001
    new_rows = [dict(row) for row in index.get("questions") or [] if isinstance(row, dict)]
    notes: list[str] = []
    previous, recovered_at = _publication_base(home, home / "overseer/open-questions.yaml",
                                               conversation._parse_questions, notes)
    previous = previous or []
    if recovered_at:
        for row in previous:
            if row.get("kind") == "ask":
                row.setdefault("asked_at", recovered_at)
    prior = [row for row in previous if conversation.asks_the_user(row)]
    answered = conversation._answered_ids(home, {row["id"] for row in prior}, previous)  # noqa: SLF001
    choices = conversation.choice_rows(home)
    outcomes = conversation.outcome_rows(home)
    index_floor = _index_floor(home)
    by_id = {row["id"]: row for row in prior}
    reask = _reask_problems(
        home, previous, choices=choices, outcomes=outcomes, answered=answered,
    )
    kept_rows: list[dict[str, Any]] = []
    dropped_ids: list[str] = []
    for row in new_rows:
        if row["id"] in reask:
            notes.append(f"question {row['id']}: dropped at publish -- {reask[row['id']]}")
            dropped_ids.append(row["id"])
            continue
        kept_rows.append(row)
    new_rows = kept_rows
    asked_now = {row["id"] for row in new_rows}

    def answer_floor(row: dict[str, Any]) -> datetime | None:
        return conversation._answer_floor(row, index_floor)  # noqa: SLF001

    def first_asked(row: dict[str, Any]) -> str | None:
        floor = conversation._floor(row, index_floor)  # noqa: SLF001
        return row.get("asked_at") or (
            chrono.now_iso(floor) if floor is not None else None
        )

    for row in new_rows:
        earlier = by_id.get(row["id"])
        if earlier is not None and row.get("needs") == "user" and _still_open(
            earlier, answered, choices, outcomes, answer_floor(earlier), now_dt,
        ):
            asked = first_asked(earlier)
            if asked:
                row["asked_at"] = asked
            if earlier.get("reopened_at"):
                row["reopened_at"] = earlier["reopened_at"]
    why_by_id = {entry["id"]: entry["why"] for entry in withdraw}
    carried: list[dict[str, Any]] = []
    gone: list[dict[str, Any]] = []
    for row in prior:
        if row["id"] in asked_now:
            continue
        if not _still_open(row, answered, choices, outcomes, answer_floor(row), now_dt):
            continue
        kept = dict(row)
        asked = first_asked(row)
        if asked:
            kept["asked_at"] = asked
        if row["id"] in why_by_id:
            because = row.get("because") or (
                "system-change" if row.get("system") else
                "foreign-history" if row.get("register") else None
            )
            gone.append({
                "id": row["id"], "text": row.get("text"), "because": because,
                "cases": list(row.get("cases") or []), "asked_at": asked,
                "withdrawn_at": now, "run": run_id, "why": why_by_id[row["id"]],
                "row": kept,
            })
            continue
        carried.append(kept)
    gone_ids = {entry["id"] for entry in gone}
    for entry in withdraw:
        if entry["id"] not in gone_ids:
            notes.append(
                f"withdraw {entry['id']}: not applied -- it was answered, or is no longer "
                "open, by the time this run published"
            )
    withdrawn_rows: list[dict[str, Any]] | None = None
    applied: list[dict[str, str]] = []
    if gone:
        try:
            withdrawn_rows = [*conversation.load_withdrawn(home), *gone]
            applied = [{"id": entry["id"], "why": entry["why"]} for entry in gone]
        except conversation.ConversationError as exc:
            # The file cannot be read: never blank it. The asks stay open.
            carried.extend(entry["row"] for entry in gone)
            withdrawn_rows = None
            notes.extend(
                f"withdraw {entry['id']}: not applied -- {exc}; it stays open"
                for entry in gone
            )
    return Carried(
        {"questions": [*new_rows, *carried]}, withdrawn_rows, applied, notes, tuple(dropped_ids),
    )


def _refusal_line(sheet_name: str, item: batch.ItemResult) -> str:
    """One "Refused / could not do" line for an item that did not apply:
    its detail (or which item it is, when it has none), its kind, and its
    state when that is not a plain refusal."""
    text = item.detail or f"{sheet_name} item {item.n} ({item.verb} {item.id}): {item.state}"
    if item.kind:
        text += f" [{item.kind}]"
    if item.detail and item.state != "refused":
        text += f" ({item.state})"
    return text


def _item_settled(row: dict[str, Any]) -> bool:
    """A committed disposition row nothing will re-drive: landed, or refused
    with a kind that is final. A refusal of a retried kind is still
    unfinished business (2026-09-26, N14)."""
    state = row.get("state")
    if state not in _TERMINAL_ITEM_STATES:
        return False
    return state != "refused" or row.get("kind") not in _RETRIED_REFUSAL_KINDS


def _stamp_reconsidered(home: Path, case_path: Path, case_id: str) -> None:
    """C8 (S-108): give each lesson a ``kind: reconsider`` successor
    covers its ``reconsidered`` history entry, the pointer from the lesson to
    the case that revisited it -- what the steward's apply and a person's
    `self-learn reconsider` already write (`verbs.reconsider`). Before this the
    overseer's reconsider corrected the lesson through its sheet and left the
    lesson's own history silent.

    Run once the case is recorded, before its sheet applies, as the steward
    does. It writes the pointer for a lesson in ANY status (`any_status`): the
    overseer's reconsider may re-decide a lesson whose earlier decision never
    applied (still pending), which `verbs.reconsider`'s status checks refuse;
    whether the sheet's line then changes the lesson is that line's own
    preview. Idempotent: a re-drive finds the entry and writes nothing.

    This runs AFTER the case is recorded (and its predecessor superseded), so
    it never refuses the case: a failure here (the ledger not being what it was
    a moment ago) propagates, ends the run early, and the next resume drives
    the stamp again. Refusing the case and its sheet at this point would leave
    the predecessor superseded and the correction never applied."""
    data = _yaml_mapping(case_path)
    if data.get("kind") != "reconsider":
        return
    records = data.get("records")
    for record_id in dict.fromkeys(records if isinstance(records, list) else []):
        verbs.reconsider(
            home, str(record_id), case=case_id, by="overseer",
            no_push=True, any_status=True,
        )


def _new_skill_names(sheet: "batch.Sheet | None") -> set[str]:
    """The skills a sheet's lines route lessons into (``new-skill:<name>``)."""
    names: set[str] = set()
    for item in sheet or []:
        dest = item.fields.get("dest")
        if isinstance(dest, str) and dest.startswith("new-skill:"):
            names.add(dest[len("new-skill:"):])
    return names


def _drop_movers_without_build(
    prepared: list[tuple[Path | None, Path, "batch.Sheet | None"]],
    skill_steps: dict[Path, "skills_mod.SkillStep"],
    building: Collection[str],
) -> list[tuple[tuple[Path | None, Path, "batch.Sheet | None"], str]]:
    """S-110 (SK-F, gate r1 finding 3a): take out of
    *prepared* (and *skill_steps*) every pair that routes lessons into a
    skill of *building* that no kept pair builds; returns each pair taken
    out with the name it needed. Repeated until nothing changes, since a
    pair taken out may itself have been a build."""
    dropped: list[tuple[tuple[Path | None, Path, batch.Sheet | None], str]] = []
    while True:
        built = {
            step.name for step in skill_steps.values()
            if step.action == "write" and not step.updating
        }
        orphaned = set(building) - built
        hit: tuple[tuple[Path | None, Path, batch.Sheet | None], str] | None = None
        for pair in prepared:
            needed = _new_skill_names(pair[2]) & orphaned
            if needed:
                hit = (pair, sorted(needed)[0])
                break
        if hit is None:
            return dropped
        prepared.remove(hit[0])
        if hit[0][0] is not None:
            skill_steps.pop(hit[0][0], None)
        dropped.append(hit)


def _recipe_new_skill_names(recipe: dict[str, Any]) -> set[str]:
    """:func:`_new_skill_names` of a run record's pair, from its sheet text."""
    text = recipe.get("sheet")
    if not isinstance(text, str):
        return set()
    try:
        data = YAML(typ="safe").load(text)
    except YAMLError:
        return set()
    rows = data.get("items") if isinstance(data, dict) else None
    names: set[str] = set()
    for row in rows if isinstance(rows, list) else []:
        dest = row.get("dest") if isinstance(row, dict) else None
        if isinstance(dest, str) and dest.startswith("new-skill:"):
            names.add(dest[len("new-skill:"):])
    return names


class _SkillRefused(Exception):
    """SK3: a pair's skill write was refused at execute time (or was in an
    earlier attempt of this run); the pair is dropped. *kind* is set only
    for a refusal the run's resume tries again (``git``, fix round 2, gate
    r2 NIT): the pair then waits, unapplied, instead of being dropped."""

    def __init__(self, line: str, kind: str | None = None, why: str | None = None) -> None:
        super().__init__(line)
        self.line = line
        self.kind = kind
        #: What each of the pair's items says it was not applied for, when
        #: it is not the pair's own skill write (gate r1 finding 3b).
        self.why = why


def _waits_on_unbuilt(
    case_id: str, recipe: dict[str, Any], unbuilt: dict[str, str | None],
) -> _SkillRefused | None:
    """S-110 (SK-F, gate r1 finding 3b): a pair applied after
    the build of a skill this run was refused, whose lines move lessons into
    that skill, is dropped with it (a retried kind: it waits for the resume
    with the build). ``None`` when the pair needs no such skill."""
    own = _skill_step(recipe)
    needed = _recipe_new_skill_names(recipe) & set(unbuilt)
    if own is not None:
        needed.discard(own.name)
    if not needed:
        return None
    name = sorted(needed)[0]
    kind = unbuilt[name]
    if kind is not None:
        why = (
            f"it moves lessons into new-skill:{name}, whose build met {kind} trouble; the "
            "run's resume tries again"
        )
    else:
        why = f"it moves lessons into new-skill:{name}, whose build was refused this run"
    line = (
        f"{recipe['case_name']} (successor {case_id}): dropped with {recipe['sheet_name']} "
        f"— {why}"
    )
    return _SkillRefused(line, kind=kind, why=why)


def _skill_step(recipe: dict[str, Any]) -> "skills_mod.SkillStep | None":
    raw = recipe.get("skill")
    return skills_mod.SkillStep.from_json(raw) if isinstance(raw, dict) else None


def _apply_skill_write(
    home: Path, run_id: str, case_id: str, recipe: dict[str, Any],
    notes: list[str],
) -> None:
    """SK3: write the pair's skill before its case is recorded. A step made
    or refused in an earlier attempt of this run is not made again; a
    refusal raises :class:`_SkillRefused` so the pair stays dropped. A
    ``git`` refusal (fix round 2) leaves the step open for the resume."""
    step = _skill_step(recipe)
    if step is None or step.action != "write" or not step.deploy:
        return
    raw = cast(dict[str, Any], recipe["skill"])
    if raw.get("state") == "refused":
        raise _SkillRefused(str(raw.get("line") or f"the skill write for {step.name} was refused"))
    if raw.get("state") == "applied":
        if raw.get("warning"):
            notes.append(str(raw["warning"]))
        return
    outcome = skills_mod.apply_write(home, case_id, step, case_name=str(recipe["case_name"]))
    line = _failure_detail(outcome.line) or outcome.line
    # Fix round 2 (gate r2 NIT): a `git` refusal is not final. The step is
    # left open ("retry" is neither "refused" nor "applied", so the next
    # attempt writes again) and the pair waits for the resume, as a sheet
    # line refused with that kind does (Q19). A stale --expect
    # (`target-busy`, D4) stays final: the skill changed under the draft.
    retried = outcome.state == "refused" and outcome.kind == skill_writer.KIND_GIT
    raw.update(state="retry" if retried else outcome.state, line=line)
    _journal(home, {"at": chrono.now_iso(), "run": run_id,
        "status": f"skill-{step.label}", "skill": step.name, "case": case_id,
        "state": raw["state"]})
    if retried:
        raise _SkillRefused(line, kind=outcome.kind)
    if outcome.state == "refused":
        raise _SkillRefused(line)
    if outcome.warning:
        raw["warning"] = _failure_detail(outcome.warning) or outcome.warning
        notes.append(str(raw["warning"]))


def _apply_skill_rename(
    home: Path, run_id: str, case_id: str, recipe: dict[str, Any],
    notes: list[str],
) -> None:
    """S-110 (SK-C2): rename the pair's skill before its case
    is recorded, as a write is. A step made or refused in an earlier attempt
    of this run is not made again; a refusal raises :class:`_SkillRefused`
    (the pair is dropped), and a ``git`` refusal leaves the step open for
    the resume."""
    step = _skill_step(recipe)
    if step is None or step.action != "rename" or not step.deploy:
        return
    raw = cast(dict[str, Any], recipe["skill"])
    if raw.get("state") == "refused":
        raise _SkillRefused(str(raw.get("line") or f"the rename to {step.name} was refused"))
    if raw.get("state") == "applied":
        return
    outcome = skills_mod.apply_rename(home, case_id, step, case_name=str(recipe["case_name"]))
    line = _failure_detail(outcome.line) or outcome.line
    retried = outcome.state == "refused" and outcome.kind == skill_writer.KIND_GIT
    raw.update(state="retry" if retried else outcome.state, line=line)
    _journal(home, {"at": chrono.now_iso(), "run": run_id,
        "status": "skill-rename", "skill": step.name, "from": step.renamed_from,
        "case": case_id, "state": raw["state"]})
    if retried:
        raise _SkillRefused(line, kind=outcome.kind)
    if outcome.state == "refused":
        raise _SkillRefused(line)
    if outcome.warning:
        notes.append(_failure_detail(outcome.warning) or outcome.warning)


def _owed_requests_not_carried(home: Path, skill_steps: dict[Path, "skills_mod.SkillStep"],
                               skill_drafts: list[dict[str, Any]]) -> list[str]:
    """S-110 (SK-C2): a "Refused / could not do" line for each
    vetoed live skill no kept pair renames, and each skill the user asked to
    retire that no kept pair retires. The request stays on the registry for
    the next run; nothing is asked of the user."""
    from .. import skill_requests

    renamed = {s.renamed_from for s in skill_steps.values() if s.action == "rename"}
    renamed |= {str(d.get("renamed_from")) for d in skill_drafts if d.get("renamed_from")}
    retired = {s.name for s in skill_steps.values() if s.action == "retire"}
    retired |= {str(d.get("name")) for d in skill_drafts if d.get("action") == "retire"}
    lines: list[str] = []
    try:
        owed = skill_requests.pending_renames(home)
        asked = skill_requests.pending_retire_requests(home)
    except Exception as exc:  # noqa: BLE001 -- a note, never a refused run
        return [f"the user's skill requests could not be read ({type(exc).__name__}); "
                "they are carried to the next run"]
    for row in owed:
        if row["name"] not in renamed:
            lines.append(
                f"skill {row['name']}: the user vetoed its name on {str(row['at'])[:10]}; not "
                "renamed this run (phase B wrote no pair renaming it); the next run that writes "
                "skills renames it"
            )
    for row in asked:
        if row["name"] not in retired:
            lines.append(
                f"skill {row['name']}: the user asked on {str(row['at'])[:10]} for it to be "
                "retired; not retired this run (phase B wrote no pair retiring it); the next run "
                "that writes skills retires it"
            )
    return lines


def _apply_skill_retire(
    home: Path, run_id: str, case_id: str, recipe: dict[str, Any], result: batch.BatchResult,
    refusals: list[str],
) -> None:
    """SK3: retire the pair's skill once its sheet moved every lesson out.
    A sheet that stopped part-way leaves the step for the resume; one with
    a refused line leaves the skill live, said in the report."""
    step = _skill_step(recipe)
    if step is None or step.action != "retire" or not step.deploy:
        return
    raw = cast(dict[str, Any], recipe["skill"])
    if raw.get("state") in ("applied", "refused"):
        return
    states = {item.state for item in result.items}
    if states & {"stopped", "not-attempted", "unresolved-host"}:
        return  # the run halts here; the resume finishes the sheet first
    if any(
        item.state == "refused" and item.kind in _RETRIED_REFUSAL_KINDS
        for item in result.items
    ):
        # Fix round 1 (gate r1): a line refused with a retried kind (git or
        # lock trouble) is dispatched again by the resume; the step stays
        # open so that resume retires the skill once the line applies.
        return
    if states - {"applied", "already-applied"}:
        line = (
            f"{step.name} ({recipe['case_name']}): not retired — its sheet did not move every "
            "lesson out, so lessons still route into it"
        )
        raw.update(state="refused", line=line)
        refusals.append(line)
        return
    outcome = skills_mod.apply_retire(home, case_id, step, case_name=str(recipe["case_name"]))
    line = _failure_detail(outcome.line) or outcome.line
    retry = outcome.state == "refused" and outcome.kind in _RETRIED_REFUSAL_KINDS
    raw.update(state="retry" if retry else outcome.state, line=line, kind=outcome.kind)
    _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "skill-retire", "skill": step.name,
        "case": case_id, "state": raw["state"]})
    if outcome.state == "refused":
        refusals.append(line)


def _skill_written_case_refused(recipe: dict[str, Any], case_id: str) -> str | None:
    """SK3 (fix round 1, gate r1): the "Refused / could not do" line for a
    pair whose skill was written (before its case, as every write is) and
    whose case the case writer then refused. The skill stays in the skills
    root, linked and owned; its registry row names *case_id*, which is not
    on record. ``None`` when the pair wrote no skill."""
    step = _skill_step(recipe)
    raw = recipe.get("skill")
    if step is None or step.action not in ("write", "rename") or not isinstance(raw, dict):
        return None
    if raw.get("state") != "applied":
        return None
    did = (
        f"renamed from {step.renamed_from}" if step.action == "rename"
        else "rewritten" if step.updating else "written to the skills root and linked"
    )
    return (
        f"{step.name} ({recipe['case_name']}): the skill was "
        + did
        + f" before its case was refused, and it stays as written; its registry row names "
        f"{case_id}, which is not on record. Next week's run sees it among the skills "
        "self-learn owns and may change or retire it"
    )


def _skill_refused_result(
    case_id: str, recipe: dict[str, Any], line: str, kind: str | None = None,
    why: str | None = None,
) -> batch.BatchResult:
    """SK3: the dropped pair's items, each a final refusal naming why. With
    a retried *kind* (fix round 2, gate r2 NIT), each carries that kind, so
    the resume dispatches it again once the skill is written. *why* replaces
    the reason when the pair was dropped for another pair's build (gate r1
    finding 3b)."""
    del line
    if why is None:
        why = (
            f"its pair {recipe['case_name']}'s skill write met {kind} trouble; the run's "
            "resume tries again"
            if kind is not None
            else f"the skill write of its pair {recipe['case_name']} was refused"
        )
    items = [
        batch.ItemResult(
            n=int(row["n"]), id=str(row["id"]), verb=str(row["verb"]), rc=1,
            state="refused", kind=kind,
            detail=(
                f"{recipe['sheet_name']} item {row['n']} ({row['verb']} {row['id']}): not "
                f"applied — {why}"
            ),
        )
        for row in recipe.get("items") or []
    ]
    return batch.BatchResult(
        items=items, process_code=EXIT_REFUSED if items else 0, case=case_id,
        sheet_sha=recipe.get("sheet_sha"), actor="overseer",
    )


def _record_sheetless(
    home: Path, stage: Path, case_id: str, recipe: dict[str, Any]
) -> tuple[batch.BatchResult, dict | None, batch.Sheet]:
    """SK3: record a sheetless skill pair's case (a rewrite or a retirement
    that moves no lesson). ``cases.record`` is idempotent under the reserved
    id, so a resume records nothing twice."""
    case_path = stage / cast(str, recipe["case_name"])
    _write_stage(stage, case_path, cast(str, recipe["case_text"]))
    try:
        recorded = cases.record(home, case_path, actor="overseer", reserved_id=case_id)
    except cases.CaseError as exc:
        raise _CaseRefused(exc) from exc
    if recorded != case_id:
        raise OverseerError(f"reserved successor {case_id} returned unexpected id {recorded}")
    result = batch.BatchResult(items=[], process_code=0, case=case_id, actor="overseer")
    return result, {"state": "no-sheet"}, batch.Sheet()


def _keep_skill_draft(
    home: Path,
    run_id: str,
    drafts: list[dict[str, Any]],
    step: skills_mod.SkillStep,
    case_name: str,
    lessons: list[str],
) -> None:
    """SK3 (S-107 part 6): with ``overseer.skill_writing`` off, a pair's
    checked skill step is kept as a draft (its files are committed with the
    run record) and the pair is not applied; the report says what it would
    have done. Writes nothing itself: the draft is an entry in *drafts*."""
    drafts.append(skills_mod.draft_entry(step, case_name, lessons))
    _journal(home, {"at": chrono.now_iso(), "run": run_id,
        "status": "skill-drafted", "skill": step.name,
        "action": step.label, "case_file": case_name})


def _run_manifest_sheet(
    home: Path,
    stage: Path,
    manifest: dict[str, Any],
    case_id: str,
    recipe: dict[str, Any],
    *,
    gate: bool,
) -> tuple[batch.BatchResult, dict | None, batch.Sheet]:
    case_path = stage / cast(str, recipe["case_name"])
    sheet_path = stage / f"effective-{recipe['sheet_name']}"
    _write_stage(stage, case_path, cast(str, recipe["case_text"]))
    _write_stage(stage, sheet_path, cast(str, recipe["sheet"]))
    try:
        successor = cases.record(
            home, case_path, actor="overseer", reserved_id=case_id
        )
    except cases.CaseError as exc:
        raise _CaseRefused(exc) from exc
    if successor != case_id:
        raise OverseerError(
            f"reserved successor {case_id} returned unexpected id {successor}"
        )
    _stamp_reconsidered(home, case_path, case_id)
    effective = batch.load_sheet(sheet_path, home=home)
    if (
        effective.sheet_sha != recipe["sheet_sha"]
        or effective.sheet_digest != recipe["sheet_digest"]
    ):
        raise OverseerError(f"committed sheet identity changed for {case_id}")
    receipted = _receipt_results(home, case_id, recipe)
    # The receipt line carries no kind (S-71 leaves its format alone); the
    # committed disposition row of the attempt that receipted it does.
    prior_kinds = {
        int(row["n"]): row["kind"]
        for row in recipe.get("dispositions") or []
        if isinstance(row, dict) and isinstance(row.get("kind"), str)
    }
    # ... and so does its detail: a receipted item that is not run again
    # still names its reason in "Refused / could not do" (2026-09-26, N11).
    prior_details = {
        int(row["n"]): row["detail"]
        for row in recipe.get("dispositions") or []
        if isinstance(row, dict) and isinstance(row.get("detail"), str)
    }
    for n, item in receipted.items():
        if item.state not in ("applied", "already-applied"):
            if item.kind is None:
                item.kind = prior_kinds.get(n)
            if item.detail is None:
                item.detail = prior_details.get(n)
    # A4 (S-68 ruling 1), with S-71's kinds. Retryability follows the
    # failure's KIND, never the word the receipt happens to carry:
    #
    #   * a receipted `refused` item is FINAL — never dispatched again (in
    #     particular, never retry U5's refused hook reconsideration) —
    #     UNLESS its committed disposition row names kind `git` or
    #     `target-busy`: git or lock trouble, or a target file with
    #     uncommitted edits unrelated to self-learn, neither of which says
    #     anything about the decision and both of which often clear on
    #     their own. Such an item is left out here and out of `completed`,
    #     so it is re-dispatched exactly as a `stopped` one is. A refusal of
    #     any other kind, or one whose row names no kind (written before
    #     S-71), stays final;
    #   * a receipted `stopped` item is a stop code 5/6/7, which `batch.py`
    #     itself calls "a pre-mutation ledger-level failure — nothing
    #     written, safe to retry", and the never-attempted tail of the sheet
    #     was never dispatched at all. Both are left OUT of
    #     `continuation.completed`, so `batch.run` re-classifies and
    #     re-dispatches them; S-54's guarantee (a second run of an applied
    #     sheet applies 0 items) is what makes that safe.
    #
    # Before this, `stopped` sat beside `refused` here, so ONE transient
    # exit 6 left the item never retried and the run never finished — the
    # stall reproduced on a scratch ledger 2026-09-19.
    refused_final = {
        n: item for n, item in receipted.items()
        if item.state == "refused" and item.kind not in _RETRIED_REFUSAL_KINDS
    }
    receipted_completed = _receipt_completed(home, case_id, recipe)
    completed = _mutation_proven_completed(
        home, manifest, case_id, recipe, receipted_completed
    )
    effective_run: batch.Sheet = effective
    if refused_final:
        # A committed refusal is the durable disposition, so it is never
        # dispatched again. `batch._validate_continuation` accepts only "a
        # proven completion" or "a named unresolved host obligation" in
        # `continuation.completed`, so the refusal cannot be carried past
        # in the sheet itself (Q20). What IS re-driven (2026-09-26, N11) is
        # the rest of the sheet that is safe to retry, as a derived sheet:
        # the same identity (case, sheet sha, digest) and the same item
        # numbers, without the final refusals. That is a receipted
        # `stopped` item, a refusal of a retried kind, and the undispatched
        # tail a STOP left behind -- each dispatched again exactly as on a
        # sheet with no final refusal (a refused line wrote nothing, and an
        # ordinary refusal never halts a sheet). Before this, a `stopped`
        # item beside a final refusal was never retried and never reported.
        #
        # An undispatched item whose nearest receipted predecessor is NOT a
        # stop was left behind by a host failure after its ledger commit
        # (`batch.run`'s BookkeepingHalt: a real half-state that halts the
        # dependent tail on purpose). It stays undispatched, so A12's
        # expected-key check below keeps the run unfinished and names it,
        # and S-68's attempt cap turns a sheet nobody can finish into a
        # question put to the user instead of a silent loss.
        def left_behind(n: int) -> bool:
            if n in receipted or n in completed:
                return False
            before = [m for m in receipted if m < n]
            return not before or receipted[max(before)].state != "stopped"

        effective_run = batch.Sheet(
            [
                item for item in effective
                if item.n not in refused_final and not left_behind(item.n)
            ],
            case=effective.case, sheet_sha=effective.sheet_sha,
            sheet_digest=effective.sheet_digest,
        )
        completed = {n: item for n, item in completed.items() if n not in refused_final}
        if all(item.n in receipted_completed for item in effective_run):
            # Nothing left to dispatch or receipt: the outcome stands.
            items = [receipted[n] for n in sorted(receipted)]
            result = batch.BatchResult(
                items=items,
                process_code=max(item.rc for item in refused_final.values()),
                case=case_id, sheet_sha=effective.sheet_sha, actor="overseer",
            )
            return result, {"state": "preserved", "pushed": None}, effective
    continuation = batch.BatchContinuation(
        run_id=cast(str, manifest["run_id"]), case_id=case_id,
        sheet_digest=cast(str, recipe["sheet_digest"]), completed=completed,
    )

    def checkpoint(partial: batch.BatchResult) -> dict | None:
        return batch.write_receipt(
            home, partial, cast(str, recipe["sheet_name"]),
            no_push=True, prefix=True,
        )

    _note_move_origins(home, effective_run)
    try:
        result = batch.run(
            home, effective_run, no_push=True, actor="overseer",
            hook_activation=gate, continuation=continuation,
            checkpoint=checkpoint,
        )
        receipt = batch.write_receipt(
            home, result, cast(str, recipe["sheet_name"]),
            no_push=True, prefix=True,
        )
    except batch.BookkeepingHalt as exc:
        receipt = batch.write_receipt(
            home, exc.result, cast(str, recipe["sheet_name"]),
            no_push=True, prefix=True,
        )
        result = _with_final_refusals(exc.result, refused_final)
        raise batch.BookkeepingHalt(str(exc), result, exc.untouched_tail) from None
    return _with_final_refusals(result, refused_final), receipt, effective


def _with_final_refusals(
    result: batch.BatchResult, refused_final: dict[int, batch.ItemResult]
) -> batch.BatchResult:
    """The derived sheet's result with the final refusals it left out put
    back in item order, so the dispositions, the report and A12's
    expected-key check see the whole sheet (2026-09-26, N11)."""
    if not refused_final:
        return result
    result.items = sorted([*result.items, *refused_final.values()], key=lambda item: item.n)
    if result.stopped_at is None and result.stop_message is None:
        result.process_code = batch.decision_code(result.items)
    return result


def _report_window_since(manifest: dict[str, Any]) -> str | None:
    """Where the window this run reports on starts (the last counted run's
    stamp, or a week back), as the run record keeps it; a record written
    before it kept one answers its own start, so only what the run itself
    did is said as new."""
    info = manifest.get("skills")
    since = info.get("window_since") if isinstance(info, dict) else None
    if isinstance(since, str) and since:
        return since
    started = manifest.get("started")
    return started if isinstance(started, str) and started else None


def _execute_manifest(
    home: Path,
    manifest: dict[str, Any],
    *,
    boundary_no_push: bool,
    manual: bool = False,
) -> RunResult:
    """Resume one committed recipe and finalize only after every sheet.

    *manual* is the trigger of THIS run (2026-09-24): a manual run never
    closes the week, even on a scheduled run's record at the cap -- the
    next scheduled attempt will."""
    run_id = cast(str, manifest["run_id"])
    selected = tuple(cast(list[str], manifest.get("selected") or []))
    excluded = int(manifest.get("excluded") or 0)
    model_calls = int(manifest.get("model_calls") or 0)
    stage = workspace_reset(home)
    _write_stage(stage, stage / "report.md", cast(str, manifest["report"]))
    carried_journal = manifest.get("journal")
    if isinstance(carried_journal, str) and carried_journal:
        # Carried exactly as the report is: the rebuilt stage gets the
        # run's own journal back, never another run's.
        _write_stage(stage, stage / MODEL_JOURNAL_NAME, carried_journal)
    # S-106: the run's project notices, first thing and idempotent, so
    # a run that halts or resumes later still leaves them (cache only).
    _write_project_notices(home, manifest)
    runner_notes = [
        str(line) for line in cast(list[Any], manifest.get("runner_notes") or [])
    ]
    # S-112: the plain project registrations, before the cases (so a
    # resume that halts later still has them), each outcome kept in its row.
    host_lines = _register_hosts(home, manifest, runner_notes)
    recipes = cast(dict[str, dict[str, Any]], manifest["cases"])
    order = cast(list[str], manifest["case_order"])
    codes: list[int] = []
    refusals: list[str] = []
    hook_lines: list[str] = []
    user_model_lines: list[str] = []
    #: S-122: the run manifest's `attention_effects` (§4.4),
    #: one row per applied lesson, kept across a resume (the finalize
    #: writes it, `_FINALIZE_OWNED_FIELDS`).
    attention_effects: list[dict[str, Any]] = [
        dict(row) for row in cast(list[Any], manifest.get("attention_effects") or [])
        if isinstance(row, dict)
    ]
    manifest["attention_effects"] = attention_effects
    application_count = 0
    #: W-294: sheet items of this attempt that did not land (refused,
    #: stopped, host unresolved), for the runner's note under "In short".
    items_not_landed = 0
    halted = False
    halt_reason: str | None = None
    #: 2026-09-26 (Q19): items refused with a retried kind (`git`,
    #: `target-busy`) this attempt. They keep the run unfinished, so the
    #: ordinary resume dispatches them again -- bounded by the attempt cap.
    retry_pending: list[str] = []
    gate = config.hook_activation_enabled(home)
    # S-68. The PROGRESS reading is taken from the record as it stands at
    # HEAD at the START of this attempt; the count is committed evidence and
    # was already incremented by the caller, so a resume-time exception that
    # recurs identically still walks the cap up to the close-out.
    before = _progress_signature(manifest)
    week = _manifest_week(manifest) or week_key(week_boundary(time.time()))
    cap = attempt_cap(home)
    attempts = week_attempts(home, week)

    #: S-110 (SK-F, gate r1 finding 3b): each skill whose
    #: build was refused this attempt, with the refusal's retried kind
    #: (``None``: final); a later pair moving lessons into it is dropped.
    unbuilt: dict[str, str | None] = {}

    for position, case_id in enumerate(order):
        recipe = recipes[case_id]
        #: SK3: the pair was refused whole (its case or its skill write), so
        #: a retirement it carries is never made.
        pair_refused = False
        try:
            waiting = _waits_on_unbuilt(case_id, recipe, unbuilt)
            if waiting is not None:
                raise waiting
            # SK3: a pair that builds or rewrites a skill writes it first; a
            # refused write drops the pair (`_SkillRefused`, below).
            _apply_skill_write(home, run_id, case_id, recipe, runner_notes)
            # S-110 (SK-C2): a pair that renames a skill renames
            # it first, as a write is made first.
            _apply_skill_rename(home, run_id, case_id, recipe, runner_notes)
            if recipe.get("sheet") is None:
                result, receipt, effective = _record_sheetless(home, stage, case_id, recipe)
            else:
                result, receipt, effective = _run_manifest_sheet(
                    home, stage, manifest, case_id, recipe, gate=gate
                )
        except batch.BookkeepingHalt as exc:
            result = exc.result
            receipt = {"state": "halted", "reason": str(exc)}
            effective_path = stage / f"effective-{recipe['sheet_name']}"
            effective = batch.load_sheet(effective_path, home=home)
            halted = True
            halt_reason = str(exc)
        except _CaseRefused as exc:
            # 2026-09-27 (audit finding 1): the case writer refused this
            # case before writing anything. That case and its sheet are
            # refused -- each item a final refusal, so no resume re-drives
            # it and A12's expected-key check below sees every item -- and
            # the run goes on with the rest. Before, the run halted here
            # and every later case stayed unapplied on every resume.
            rule = _case_rule(exc.cause)
            kind = batch.refusal_kind(exc.cause, rc=1, state="refused")
            effective_path = stage / f"effective-{recipe['sheet_name']}"
            # SK3: a sheetless skill pair has no effective sheet.
            effective = (
                batch.load_sheet(effective_path) if recipe.get("sheet") is not None
                else batch.Sheet()
            )
            result = batch.BatchResult(
                items=[
                    batch.ItemResult(
                        n=item.n, id=item.id, verb=item.verb, rc=1,
                        state="refused", kind=kind,
                        detail=(
                            f"{recipe['sheet_name']} item {item.n} ({item.verb} {item.id}): "
                            f"not applied — its case {recipe['case_name']} was refused"
                        ),
                    )
                    for item in effective
                ],
                process_code=EXIT_REFUSED, case=case_id,
                sheet_sha=effective.sheet_sha, actor="overseer",
            )
            receipt = {"state": "case-refused", "reason": rule}
            pair_refused = True
            case_refusals = [
                f"{recipe['case_name']} (successor {case_id}): refused by the case "
                f"writer — {rule}; its sheet {recipe['sheet_name']} was not applied"
            ]
            # SK3 fix round 1 (gate r1): the pair's skill was written before
            # its case was refused. The write is not undone; say so.
            skill_line = _skill_written_case_refused(recipe, case_id)
            if skill_line is not None:
                case_refusals.append(skill_line)
            # The item details alone lose the case writer's reason, and
            # a sheetless skill pair has no dispositions at all.
            recipe["case_refusals"] = case_refusals
            refusals.extend(case_refusals)
        except _SkillRefused as exc:
            # SK3: the skill write was refused, so the pair is dropped:
            # its case is not recorded and no line of its sheet is applied.
            # Each item is a final refusal (no resume re-drives it, and
            # A12's expected-key check below sees every item) -- unless the
            # refusal is `git` trouble (fix round 2, gate r2 NIT): then each
            # item carries that retried kind, and the pair is named in
            # `retry_pending` (a sheetless pair has no item to keep the run
            # open), so the resume writes the skill and applies the pair.
            result = _skill_refused_result(case_id, recipe, exc.line, kind=exc.kind, why=exc.why)
            receipt = {"state": "skill-refused", "reason": exc.line}
            effective = batch.Sheet()
            pair_refused = True
            refusals.append(exc.line)
            built = _skill_step(recipe)
            if built is not None and built.action == "write" and not built.updating:
                unbuilt[built.name] = exc.kind
            if exc.kind is not None:
                retry_pending.append(
                    f"{recipe['case_name']}: the skill write for "
                    f"{recipe['skill'].get('name')} [{exc.kind}]"
                    if isinstance(recipe.get("skill"), dict)
                    else f"{recipe['case_name']}: waits for a skill build [{exc.kind}]"
                )
        except Exception as exc:
            halted = True
            halt_reason = f"run ended early: {exc}"
            manifest["remaining"] = order[position:]
            break
        codes.append(result.process_code)
        _note_host_results(result, home)
        recipe["dispositions"] = [
            {
                "n": item.n,
                "state": item.state,
                **({"detail": item.detail} if item.detail else {}),
                # S-71 §7: the refusal's kind, which the next resume reads
                # to tell a retried refusal from a final one.
                **({"kind": item.kind} if item.kind else {}),
            }
            for item in result.items
        ]
        application_count += result.summary.get("applied", 0)
        # SK3: a pair that retires a skill retires it once its sheet has
        # moved every lesson out (never when the pair was refused or the
        # sheet halted: the resume finishes the sheet first).
        if not pair_refused and not halted:
            _apply_skill_retire(home, run_id, case_id, recipe, result, refusals)
            retirement = recipe.get('skill') or {}
            if retirement.get('action') == 'retire' and retirement.get('state') == 'retry':
                retry_pending.append(retirement['line'])
        for item in result.items:
            if item.state in ("refused", "stopped", "unresolved-host"):
                items_not_landed += 1
                # "Refused / could not do" is the report's question to the
                # user (S-68 ruling 2); the kind says what kind of question.
                # EVERY item not applied is listed, with its state (N11:
                # a receipted item carries no detail, and was left out).
                refusals.append(_refusal_line(cast(str, recipe["sheet_name"]), item))
            if item.state == "refused" and item.kind in _RETRIED_REFUSAL_KINDS:
                retry_pending.append(
                    f"{recipe['sheet_name']} item {item.n} ({item.verb} {item.id}) [{item.kind}]"
                )
        by_n = {item.n: item for item in result.items}
        for sheet_item in effective:
            item_result = by_n.get(sheet_item.n)
            if item_result is not None and item_result.state in {"applied", "already-applied"}:
                # S-243 fix round (blind review MAJOR-2): a replace line
                # into a hook switches a hook on as a route line does, and
                # the lesson whose hook it is is the one the replace made.
                placed = effects_mod.placed_lesson(
                    sheet_item.verb, sheet_item.fields.get("dest"), item_result.id,
                    item_result.detail,
                )
                # S-122 (§3.8; critique 8): a line an earlier attempt applied
                # (`already-applied`) gets its row once: the row is keyed on
                # lesson, verb and destination.
                dest = sheet_item.fields.get("dest")
                effect = effects_mod.effect_row(
                    home, lesson=placed, verb=sheet_item.verb,
                    destination=dest if isinstance(dest, str) else None,
                    hook_activation=gate, case=case_id, retired=item_result.id,
                )
                # F-01: the case is part of the row's identity, so the
                # Inbox attaches a correction to the case that applied it.
                if not any(
                    (row.get("case"), row.get("lesson"), row.get("verb"), row.get("destination"))
                    == (effect.get("case"), effect["lesson"], effect["verb"], effect["destination"])
                    for row in attention_effects
                ):
                    attention_effects.append(effect)
            if effects_mod.activates_hook(sheet_item.verb, sheet_item.fields.get("dest")):
                if item_result is not None:
                    detail = item_result.detail or item_result.state
                    if detail.startswith(f"{item_result.id}:"):
                        # O-2b's activation message already leads with the id.
                        hook_lines.append(detail)
                    else:
                        hook_lines.append(f"{item_result.id}: {detail}")
        _journal(home, {
            "at": chrono.now_iso(), "run": run_id, "status": "sheet",
            "sheet": recipe["sheet_name"], "sheet_sha": result.sheet_sha,
            "stopped": result.summary["stopped"], "code": result.process_code,
            "receipt": receipt, "items": result.to_json()["items"],
        })
        # Only a ledger STOP (5/6/7, "nothing written, safe to retry") or a
        # batch that stopped halts the run. Exit 8 alone means "some items
        # applied, some refused" -- a finished sheet with a known result,
        # not a half-state; a stop after a commit is ALSO 8, and still
        # halts here through `stopped_at`. Counting 8 as a halt left run
        # 854639e4 (2026-10-11) unfinished over a sheet nothing remained
        # of, its post-sheet work waiting two hours for the resume. A
        # retried-kind refusal keeps the run open through `retry_pending`.
        terminal = (
            result.stop_message is not None
            or result.stopped_at is not None
            or result.process_code in (5, 6, 7)
        )
        if terminal:
            halted = True
            halt_reason = halt_reason or result.stop_message or (
                f"sheet {recipe['sheet_name']} stopped with exit {result.process_code}"
            )
        # A12: completion is checked against every expected original
        # `(sheet_sha, item)` key (02-schema §3a: "A partially receipted
        # sheet ... remains unfinished"), never against "the batch did not
        # halt". A sheet whose later items were never dispatched now stays
        # unfinished and names them, instead of being stamped complete over
        # a tail nobody will ever apply and nobody was ever told about.
        unattempted = sorted(
            {int(row["n"]) for row in recipe["items"]}
            - {item.n for item in result.items if item.state != "not-attempted"}
        )
        if unattempted:
            missing = ", ".join(str(n) for n in unattempted)
            halted = True
            halt_reason = halt_reason or (
                f"{recipe['sheet_name']}: item(s) {missing} not attempted"
            )
            refusals.append(f"{recipe['sheet_name']}: item(s) {missing} not attempted")
        if halted:
            manifest["remaining"] = order[position:]
            break
        manifest["remaining"] = order[position + 1:]

    if not halted:
        _new_applied, _new_refused, maintenance_halted, _new_lines = (
            _maintain_manifest(home, run_id)
        )
        if maintenance_halted:
            halted = True
            halt_reason = "user-model maintenance stopped by a ledger intent"
            manifest["remaining"] = ["user-model maintenance"]
        refreshed = execution_evidence.read_manifest(home, run_id, at="HEAD")
        refreshed["cases"] = manifest["cases"]
        refreshed["remaining"] = manifest["remaining"]
        if "registrations" in manifest:
            # S-112: the outcomes `_register_hosts` wrote this attempt.
            refreshed["registrations"] = manifest["registrations"]
        refreshed["attention_effects"] = attention_effects
        manifest = refreshed
        maintenance = cast(list[dict[str, Any]], manifest.get("maintenance") or [])
        application_count += sum(row.get("state") == "applied" for row in maintenance)
        maintenance_refused = sum(row.get("state") == "refused" for row in maintenance)
        user_model_lines = []
        for row in maintenance:
            result = row.get("result") or {}
            action = row.get("payload", {}).get("action", "add")
            if row.get("state") == "applied":
                user_model_lines.append(f"{result.get('id')}: {action} applied")
            elif row.get("state") == "refused":
                user_model_lines.append(
                    f"{row.get('id')}: refused — {result.get('error', 'unknown refusal')}"
                )
        if maintenance_refused:
            codes.append(EXIT_REFUSED)
            refusals.extend(line for line in user_model_lines if "refused" in line)

    default_parked: dict[str, dict[str, list[str]]] | None = None
    if not halted:
        try:
            for index, finding in enumerate(cast(list[dict[str, Any]], manifest["findings"]), start=1):
                cases.observe(
                    home, cast(str, finding["case"]), cast(str, finding["kind"]),
                    text=cast(str, finding.get("text") or "examined"), by="overseer",
                    ref=finding.get("ref"), reserved_id=_observation_id(run_id, index),
                )
            if not retry_pending:
                # Fix round 1 (gate r1 MINOR 2): defaults are recorded only
                # on the attempt that will publish the asks (A14: only a
                # completed run publishes `open-questions.yaml`). An attempt
                # held for a retried refusal records none, so no lesson is
                # released on a default the user was never shown; the resume
                # that completes records them (each id is reserved, so the
                # observation is written once whatever happens later).
                _record_defaults(home, manifest)
                default_parked = _parked_cited(home, manifest)
                refusals.extend(_default_refusals(manifest, default_parked))
        except Exception as exc:
            halted = True
            halt_reason = f"run ended early: {exc}"
            manifest["remaining"] = ["observations/questions/report finalization"]

    if retry_pending and not halted:
        # 2026-09-26 (Q19): an ordinary refusal never halts a sheet, so a run
        # whose only failure was a retried-kind refusal used to complete that
        # night and drop the item for the week. It now stays unfinished --
        # everything else of this attempt has landed -- and the next resume
        # dispatches the item again; at `runs.attempt_cap` the close-out
        # lists it. A FINAL refusal is untouched.
        halted = True
        halt_reason = "refused for a reason that often clears on its own; " \
            "dispatched again when the run resumes"
        manifest["remaining"] = list(retry_pending)

    item_code = _worst_code(codes, any_applied=application_count > 0)
    decision = item_code
    if halted:
        decision = EXIT_PARTIAL
        remaining = ", ".join(cast(list[str], manifest.get("remaining") or []))
        reason = halt_reason or "committed work remains unfinished"
        refusals.append(
            f"{reason}; remaining committed obligation(s): {remaining or 'finalization'}"
        )
        status_name = "partial"
    else:
        status_name = "partial" if decision == EXIT_PARTIAL else (
            "refused" if decision else "applied"
        )
    # 2026-09-28 (follow-up 4): a run whose decisions were dropped before
    # the ledger says so -- "applied" alone read as if they had landed.
    decision_counts = cast(dict[str, Any], manifest.get("decisions") or {})
    decisions_staged = int(decision_counts.get("staged") or 0)
    decisions_dropped = int(decision_counts.get("dropped") or 0)
    decisions_lines_dropped = int(decision_counts.get("lines_dropped") or 0)
    decided_lines = (
        [
            f"decisions: {decisions_staged - decisions_dropped} of {decisions_staged} "
            f"reached the ledger; {decisions_dropped} dropped (named under "
            "Refused / could not do)"
        ]
        if decisions_dropped else []
    )
    skills_info = manifest.get("skills")
    drafted_pairs = (
        sum(isinstance(d, dict) for d in skills_info.get("drafts") or [])
        if isinstance(skills_info, dict) else 0
    )
    if decisions_dropped and drafted_pairs:
        # SK3 fix round 1 (gate r1 NIT): a pair kept as a skill draft is
        # in neither count above; each is named by its "[skill drafted]" line.
        decided_lines.append(
            f"decisions: {drafted_pairs} more pair(s) were kept as skill drafts and not "
            "applied; they are not counted above"
        )
    if decisions_lines_dropped:
        # S-101: a line taken off a kept sheet is neither a
        # refusal at apply (the run's code) nor a dropped pair (the counts
        # above), so "applied" alone would read as if every line had landed.
        decided_lines.append(
            f"decisions: {decisions_lines_dropped} line(s) of kept sheets were not "
            "applied because their preview said they would be refused (named "
            "under Refused / could not do)"
        )

    in_short_note = _in_short_note(
        dropped=decisions_dropped, staged=decisions_staged,
        lines_dropped=decisions_lines_dropped, items_not_landed=items_not_landed,
    )

    # S-68's generic guard. An attempt that ran and moved NOTHING toward a
    # terminal value is a failed attempt and counts exactly like one that
    # raised, so a trap nobody has thought of still closes out after
    # `runs.attempt_cap` instead of spinning for ever, one commit a run.
    progressed = _made_progress(before, _progress_signature(manifest))
    if progressed:
        manifest["progress_at"] = chrono.now_iso()
    if halted:
        # 02-schema §3a's CLOSED set for `failure`, and nothing else: the
        # literals the runner already writes, plus `no-progress`. A ledger
        # stop is not one of them — it "keeps riding the run record's own
        # numeric halt code (5, 6, 7, 8); a code is never folded into this
        # field" — so the code goes in `halt_code` and `failure` stays null
        # for a halt that DID move something. An earlier draft invented
        # `halted` here, which is a second vocabulary §3a forbids.
        manifest["halt_code"] = item_code if item_code in _LEDGER_HALT_CODES else None
        manifest["failure_detail"] = _failure_detail(
            f"{_NO_PROGRESS_DETAIL}; last reason: {halt_reason}"
            if halt_reason and not progressed
            else (halt_reason or _NO_PROGRESS_DETAIL)
        )
        manifest["failure"] = None if progressed else "no-progress"

    # Ruling 2. At the cap the run CLOSES — so the next week's run can
    # start — each stuck item becomes a question put to the user in the
    # report. The count is committed evidence,
    # taken at the start of this attempt, so an exception that recurs
    # identically on every two-hour resume still gets here.
    closed = False
    questions: list[str] = []
    closed_text: str | None = None
    if halted and attempts >= cap and not manual:
        closed = True
        unfinished_units = list(cast(list[str], manifest.get("remaining") or []))
        for recipe in recipes.values():
            settled = {
                int(row["n"]) for row in recipe.get("dispositions") or []
                if isinstance(row, dict) and _item_settled(row)
            }
            for row in recipe.get("items") or []:
                line = f"{recipe['sheet_name']} item {row['n']} ({row['verb']} {row['id']})"
                # A retried-kind refusal is already named in `remaining`
                # with its kind (2026-09-26); never twice.
                if int(row["n"]) not in settled and not any(
                    unit.startswith(line) for unit in unfinished_units
                ):
                    unfinished_units.append(line)
        kind = _failure_kind_text(manifest)
        detail = manifest.get("failure_detail")
        questions = _close_out_questions(
            week=week, attempts=attempts, kind=kind,
            detail=cast(str | None, detail), unfinished=unfinished_units,
            applied=application_count,
        )
        closed_text = _closed_note_text(
            week=week, attempts=attempts, kind=kind,
            detail=cast(str | None, detail), unfinished=unfinished_units,
            applied=application_count,
        )
        manifest["outcome"] = "attempts-exhausted"
        status_name = "closed"
        # FW-85's producer space, the same rule the steward already follows
        # for a run that abandoned units: `1` when nothing of this run
        # landed ("refused, nothing written"), `8` (`EXIT_BATCH_PARTIAL`,
        # "the ledger DID change") when something did. Both close-out paths
        # go through this rule, so they cannot drift apart.
        decision = EXIT_PARTIAL if application_count else EXIT_REFUSED
        _journal(home, {
            "at": chrono.now_iso(), "run": run_id, "status": "week-closed",
            "week": week, "attempts": attempts, "failure": kind,
            "applied": application_count,
        })
    try:
        from . import skill_work_requests
        request_lines = skill_work_requests.settle(home, manifest, complete=not halted)
        from .. import skill_scripts
        # Health check 2026-12-07 (A2): a draft the safety screen refused is
        # said once, under Refused / could not do, by the first run whose
        # window holds its drafting; never again while it is unchanged.
        script_held: list[str] = []
        script_lines = skill_scripts.review_pending(
            home, run_id, since=_report_window_since(manifest), held=script_held,
        ) if not halted and skills_mod.writing_state(home).deploy else []
        def _render(
            withdrawn: list[dict[str, str]], carry_notes: list[str], publish_dropped: set[str],
        ) -> str:
            # Rendered by `_write_manifest_truth` inside its lock, after the
            # carry-forward (fix round 1, gate r1 MINOR 6): *withdrawn* are the
            # withdrawals it applied, *carry_notes* what it could not do, and
            # *publish_dropped* the run's asks it dropped at publish.
            return _finalize_model_report(
                stage / "report.md", date=cast(str, manifest["date"]), run_id=run_id,
                model=cast(str, manifest["model"]), selected=selected,
                population_count=int(manifest.get("population_count") or 0),
                excluded=excluded, model_calls=model_calls,
                guard=int(manifest.get("guard") or 0), refusals=refusals,
                hooks=hook_lines,
                user_model_lines=user_model_lines,
                questions=questions,
                notes=[*runner_notes, *carry_notes, *script_held],
                question_notes=_published_question_notes(
                    cast(list[Any], manifest.get("question_notes") or []),
                    published=not halted, dropped=publish_dropped,
                ),
                decided=[
                    # S-117: each ask's default, applied by
                    # `_record_defaults` above (not on an attempt that did not
                    # record them; fix round 1, gate r1 MINOR 2).
                    *(
                        [] if halted or default_parked is None
                        else _default_lines(
                            manifest, default_parked, withdrawn=withdrawn,
                            dropped=publish_dropped,
                        )
                    ),
                    *decided_lines,
                    *host_lines,
                    *cast(list[str], manifest.get("policy_lines") or []),
                    *skills_mod.report_lines(manifest),
                    *request_lines,
                    *script_lines,
                    # SK4: one line per disposition phase B recorded.
                    *discovery_mod.report_lines(manifest),
                ],
                hand_steps=cast("dict[str, Any] | None", manifest.get("hand_steps")),
                in_short_note=in_short_note,
                reference_lines=skills_mod.reference_report_lines(manifest),
            )
        manifest, report_path, latest = _write_manifest_truth(
            home, manifest, report_text=_render, complete=not halted, closed=closed,
            week=week, closed_text=closed_text,
        )
        if not halted and _counts_as_week_review(manifest.get("trigger")):
            # A manual completion leaves the cache marker alone: the
            # scheduler reads it (`last_run_iso`) as "the week's review".
            completed_at = status(home).get("last_run_at") or chrono.now_iso()
            _write_last_run_marker(home, cast(str, completed_at))
    except Exception as exc:
        # The committed recipe is the restart point after any late failure.
        # Never let report/finalization bookkeeping turn already-landed
        # ledger decisions into an escaping exception or a false refusal.
        halted = True
        decision = EXIT_PARTIAL
        status_name = "partial"
        reason = f"run ended early: {exc}"
        manifest["remaining"] = list(manifest.get("remaining") or []) + [
            "observations/questions/report finalization"
        ]
        if not closed and not manual and attempts >= cap:
            manifest.update(failure="no-progress", failure_detail=_failure_detail(reason))
            closed_text, questions = _close_out_if_exhausted(
                home, week=week, attempts=attempts, cap=cap, kind="no-progress",
                detail=manifest["failure_detail"], unfinished=manifest["remaining"],
                applied=application_count,
            )
            if closed_text is not None:
                closed = True
                manifest["outcome"] = "attempts-exhausted"
                status_name = "closed"
                decision = EXIT_PARTIAL if application_count else EXIT_REFUSED
        partial_text = _report_text(
            hand_steps=cast("dict[str, Any] | None", manifest.get("hand_steps")),
            date=cast(str, manifest["date"]), run_id=run_id,
            model=cast(str, manifest["model"]), selected=selected,
            population_count=int(manifest.get("population_count") or 0),
            excluded=excluded, model_calls=model_calls,
            guard=int(manifest.get("guard") or 0),
            parked_decided=application_count, refused=[*refusals, *runner_notes],
            hooks=hook_lines, reason=reason,
            user_model_lines=user_model_lines, questions=questions,
        )
        try:
            manifest, report_path, latest = _write_manifest_truth(
                home, manifest, report_text=partial_text, complete=False,
                closed=closed, week=week, closed_text=closed_text,
            )
        except Exception as handler_exc:
            _journal(home, {
                "at": chrono.now_iso(), "run": run_id,
                "status": "partial-handler-error",
                "reason": str(handler_exc)[:300],
            })
            _journal(home, {
                "at": chrono.now_iso(), "run": run_id,
                "status": "partial", "reason": reason[:300],
            })
            return RunResult(
                "partial", EXIT_PARTIAL, run_id, model_calls, selected,
                excluded, application_count, len(refusals), None,
            )

    push_failure: str | None = None
    if not boundary_no_push:
        push = verbs.push_pending(home)
        if not push.ok:
            decision = push.exit_code
            push_failure = f"push: failed ({push.exit_code})"
            try:
                _record_push_failure(
                    home, report_path, latest, push_failure,
                    _manifest_journal(home, manifest),
                )
            except Exception as exc:
                status_name = "partial"
                _journal(home, {
                    "at": chrono.now_iso(), "run": run_id,
                    "status": "push-report-error", "reason": str(exc)[:300],
                })
    journal_entry: dict[str, Any] = {
        "at": chrono.now_iso(), "run": run_id, "status": status_name,
        "code": decision, "model_calls": model_calls,
    }
    if decisions_dropped or decisions_lines_dropped:
        journal_entry["decisions"] = {
            "staged": decisions_staged, "dropped": decisions_dropped,
        }
        if decisions_lines_dropped:
            journal_entry["decisions"]["lines_dropped"] = decisions_lines_dropped
    if push_failure is not None:
        journal_entry["push"] = push_failure
    _journal(home, journal_entry)
    return RunResult(
        status_name, decision, run_id, model_calls, selected, excluded,
        application_count, len(refusals), str(report_path),
        decisions_staged=decisions_staged, decisions_dropped=decisions_dropped,
    )


@attribution.as_job("overseer")
@usage.as_run("overseer")
def run(
    home: Path | str | None = None, *, dry_run: bool = False,
    no_push: bool | None = None, manual: bool = False,
) -> RunResult:
    """One overseer run, then one push of whatever it committed and has not
    yet published (doc 13 §5, H-5). The completed path pushes inside
    `_execute_manifest`; a failed attempt's note, a partial report, and a
    withdrawn or closed week used to stay local (found 2026-09-24).

    *manual* (2026-09-24): `self-learn overseer run` passes True, `serve`'s
    scheduled job does not. The user's words: "user initiated runs don't
    count toward the weekly limit." A manual run adds nothing to the
    week's attempt count, is never held by a done or closed week, never
    closes a week, and -- the user's choice, "No, Sunday still runs" --
    does not count as the week's review when it completes."""
    home = Path(home) if home is not None else resolve_home()
    # A and S reset shared workspaces before the ledger lock. A preview
    # must take this same lock, outside both folders and before any audit.
    path = worker.cache_dir(home) / "overseer.run.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with locks.open_lock(path, purpose="private") as fh:
        try:
            lease = locks.acquire(fh.fileno(), path=path, wait=0)
        except BlockingIOError:
            return RunResult("stopped", EXIT_STOPPED, uuid.uuid4().hex[:8],
                             hold_reason="an overseer run is in progress")
        with lease:
            return _run_exclusive(home, dry_run=dry_run, no_push=no_push, manual=manual)


def _run_exclusive(home: Path, *, dry_run: bool, no_push: bool | None, manual: bool) -> RunResult:
    if not dry_run:
        from .. import skill_scripts
        for notice in skill_scripts.audit(home):
            print(notice)
    boundary_no_push = worker.no_push_requested() if no_push is None else no_push
    publish = not dry_run and not boundary_no_push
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
        result = _run(home, dry_run=dry_run, no_push=boundary_no_push, manual=manual)
        if not dry_run and _HOST_RESULT_IDS:
            skipped = _post_run_recompile(home, result.run, _HOST_RESULT_IDS, _MOVED_FROM)
            if skipped:
                result = replace(result, recompile_skipped=tuple(skipped))
        return result
    finally:
        _DRY_RUN_JOURNAL = marked_before
        _HOST_RESULT_IDS = host_before
        _MOVED_FROM = moved_before
        if publish:
            _publish(home, head_before, result.run if result is not None else "?")


def _post_run_recompile(
    home: Path, run_id: str, record_ids: list[str],
    moved_from: list[tuple[str, Path]] | None = None,
) -> list[str]:
    """2026-09-28: after a run that applied a route, rehome or rescope, one
    recompile of those records' own targets (:func:`verbs.post_run_recompile`)
    -- after `_run` has let go of the commit lock, before the run's push.
    It is journaled and never raises out of the run; a target it skips is
    returned for the run's result and journaled, not retried here."""
    try:
        outcome = verbs.post_run_recompile(home, record_ids, moved_from or ())
    except Exception as exc:  # noqa: BLE001 -- never mask the run's own outcome
        cause = " ".join(str(exc).split()) or type(exc).__name__
        _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "recompile-failed",
            "records": sorted(set(record_ids)), "error": cause[:300]})
        return []
    skipped = [str(line) for line in cast(list, outcome["skipped"])]
    _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "recompile", **outcome})
    return skipped


def _publish(home: Path, head_before: str | None, run_id: str) -> None:
    try:
        push = verbs.publish_after_run(home, head_before)
    except Exception as exc:  # never mask the run's own outcome
        _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "push-error", "reason": str(exc)[:300]})
        return
    if push is not None:
        _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "push", "ok": push.ok, "code": push.exit_code})


def _run(home: Path, *, dry_run: bool, no_push: bool, manual: bool = False) -> RunResult:
    run_id = uuid.uuid4().hex[:8]
    trigger = TRIGGER_MANUAL if manual else TRIGGER_SCHEDULED
    trigger_field = {"trigger": TRIGGER_MANUAL} if manual else {}
    started = chrono.now_iso()
    if dry_run:
        snapshot = intents.classify_status(home)
        if snapshot.probe != "ok" or snapshot.intents:
            reason = "preview held: ledger busy, unreadable or awaiting intent recovery"
            _journal(home, {"at": started, "run": run_id, "status": "stopped", "reason": reason})
            return RunResult("stopped", EXIT_STOPPED, run_id, hold_reason=reason)
    else:
        recovered = intents.recover(home)
        if recovered.stopped:
            _journal(home, {"at": started, "run": run_id, "status": "stopped", "reason": "; ".join(recovered.stopped)[:300]})
            return RunResult("stopped", EXIT_STOPPED, run_id)

    boundary_no_push = no_push
    enabled, _enabled_source = settings.resolve_setting(home, settings.by_name("overseer.enabled"))
    if not enabled and not dry_run:
        _journal(home, {"at": started, "run": run_id, "status": "disabled"})
        return RunResult("disabled", EXIT_OK, run_id)
    if not dry_run:
        # B10 (S-68, `13-hosting-and-separation.md` §5): the same-week
        # guard lives HERE, in the runner, not in the scheduler — so the
        # `serve` job, a hand-typed `overseer run`, and the systemd timer
        # (if a human ever enables it) cannot between them run one week
        # twice. Committed unfinished work is still due regardless of the
        # calendar, so it is checked first.
        #
        # A19: deciding ownership reads git, and a raise here would leave
        # no journal line at all — so the cooldown would never arm and the
        # job would be re-entered on the next tick. The attempt is
        # recorded before the exception leaves.
        try:
            boundary = week_boundary(time.time())
            week = week_key(boundary)
            cap = attempt_cap(home)
            unfinished = _unfinished_manifest(home)
            attempts_before = week_attempts(home, week)
            # A manual run is never held by a done or closed week and never
            # writes a week's close-out (2026-09-24); committed unfinished
            # work is still resumed first, exactly as for a scheduled run.
            held = not manual and unfinished is None and week_done(home, boundary)
            pending_close_out = not manual and unfinished is None and not held and attempts_before >= cap
            if not manual and not held:
                usage.limit("runs.attempt_cap", attempts_before, attempts_before + (not pending_close_out), left=int(pending_close_out),
                            left_as="dropped", of="runs", item=week, step="overseer.first-look", value=cap, home=home)
        except Exception as exc:  # noqa: BLE001 — recorded, then re-raised unchanged
            _journal(home, {
                "at": chrono.now_iso(), "run": run_id, "status": "attempt-start",
                "reason": f"ownership check failed: {exc}"[:300], **trigger_field,
            })
            raise
        if pending_close_out:
            # The scheduler keeps an unpublished close-out due.
            return _close_out_pending_week(
                home, run_id=run_id, week=week, attempts=attempts_before, cap=cap,
            )
        if held:
            _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "held-week-done"})
            return RunResult("held-week-done", EXIT_OK, run_id)
        if unfinished is not None:
            # 02-schema §3a: `attempt_count` increments ONCE at the START of
            # every attempt, committed BEFORE anything that can fail, "so an
            # attempt that makes zero calls, raises, or is killed still
            # counts". A resume-time exception that recurs identically every
            # two hours therefore reaches the cap on its own.
            _journal(home, {
                "at": chrono.now_iso(), "run": run_id,
                "status": "attempt-start", "resume": str(unfinished.get("run_id") or ""),
                **trigger_field,
            })
            resume_id = cast(str, unfinished["run_id"])
            resume_week = _manifest_week(unfinished) or week
            if not manual:
                # A manual resume adds nothing to the week's count
                # (2026-09-24), so it leaves the record's count alone.
                unfinished = _update_manifest(
                    home, resume_id,
                    reason=f"attempt {_record_attempts(unfinished) + 1}",
                    update=lambda current: current.update(
                        attempt_count=_record_attempts(current) + 1,
                        last_attempt_at=chrono.now_iso(),
                        week=current.get("week") or resume_week,
                    ),
                )
            return _execute_manifest(
                home, unfinished, boundary_no_push=boundary_no_push, manual=manual,
            )
        # A19: every attempt arms the cooldown, including one that then
        # makes zero model calls or raises. This is the first line the run
        # writes after it has taken ownership and before anything that can
        # fail; the first journal line used to be `population`, several
        # git and stage calls later.
        _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "attempt-start", **trigger_field})
    else:
        boundary = week_boundary(time.time())
        week = week_key(boundary)
        cap = attempt_cap(home)
        attempts_before = week_attempts(home, week)
    attempt = attempts_before + 1
    timeout, _ = settings.resolve_setting(home, settings.by_name("overseer.timeout_secs"))
    guard, _ = settings.resolve_setting(home, settings.by_name("overseer.max_model_calls"))
    model = provider.model_for("overseer", home=home)
    guard = cast(int, guard)
    timeout_seconds = cast(float, timeout)
    # SK4 (S-107): whether this run makes phase S, read once.
    discovery_on = discovery_mod.enabled(home)
    calls_per_run = _model_calls_per_run(discovery_on)
    short = guard < calls_per_run
    usage.limit("overseer.max_model_calls", 0, 0 if short else calls_per_run, left=calls_per_run if short else 0, value=guard, home=home)
    if short:
        # A guard below the calls every run makes admits no complete run:
        # hold before the first call rather than spend one whose output
        # could never be applied. The attempt-start line above has already
        # armed the scheduler's cooldown, so this cannot re-run every tick,
        # and no failure note is written: no model call was made.
        reason = (
            f"runaway guard {guard} is below the {calls_per_run} model "
            "calls a run makes; no model call was started"
        )
        _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "runaway", "reason": reason})
        return RunResult("runaway", EXIT_REFUSED, run_id)

    stage = workspace_reset(home)
    # The run's journal exists before phase A and is never truncated: no
    # stage reset happens between phase A and phase B.
    _start_model_journal(stage, run_id, started[:10])
    # 2026-09-28: the exact shapes and closed sets phase A needs, in its
    # own workspace, so it never has to look anywhere else for them.
    formats.write(stage, "A")
    coverage_path = home / "overseer" / "coverage.yaml"
    previous = population_mod.load_coverage(coverage_path)
    # Gate r2 MAJOR 1: the last completed run's stamp, read before this run
    # writes its own coverage; the cut-off for corrections of readings that
    # phase S and phase B are shown (`_question_answers`).
    previous_last_run = previous.get("last_run_at")
    answers_since = previous_last_run if isinstance(previous_last_run, str) and previous_last_run else None
    # A case opened after this snapshot belongs to the next weekly window.
    cutoff = datetime.now(timezone.utc)
    since = previous.get("last_run_at") or chrono.now_iso(cutoff - timedelta(days=7))
    all_week = cases.list_cases(home, since=since)
    week_rows = cases.list_cases(home, since=since, only_ok=True)
    excluded = sum(1 for row in all_week if not row.get("frozen_ok", True))
    blind = population_mod.population(home, since)
    offered = population_mod.nudges(home, previous, since)
    _write_stage(stage, stage / "population.txt", population_mod.render_population(blind) + f"{excluded} cases excluded: freeze hash mismatch\n")
    population_mod.write_blind_views(home, stage / "blind", blind)
    _write_stage(stage, stage / "nudges.yaml", _yaml_text({"nudges": offered}))
    prompt_a = _phase_a_prompt(stage, len(blind), excluded)
    _write_stage(stage, stage / "prompt-a.md", prompt_a)
    # 2026-09-27 (fail-state audit finding 7): each phase's time limit grows
    # with the population, `overseer.timeout_secs` being the floor.
    timeout_a = phase_timeout(timeout_seconds, len(blind))
    _journal(home, {"at": started, "run": run_id, "status": "population", "count": len(blind),
        "excluded": excluded, "timeout_secs": timeout_a})

    # The key is the population the model is shown (one line per case,
    # ids, opening times, headlines), never the window's moving start.
    population_key = _population_key((stage / "population.txt").read_text(encoding="utf-8"))
    #: 2026-09-28: every model session this attempt makes, as its transcript
    #: copy's record (`_session_record`), for the run record.
    sessions: list[dict[str, Any]] = []
    if not dry_run and _reuse_phase_a(home, stage, week, population_key):
        # 2026-09-27 (fail-state audit finding 7): this week's phase A was
        # already made and validated against the same population by an
        # earlier attempt whose phase B failed; it is used again instead of
        # spending another phase-A call.
        outcome_a = invocation.Outcome(ok=True, rc=0, stdout="", detail="", failure=None)
        model_calls = 0
        _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "phase-a-reused",
            "week": week})
    else:
        outcome_a = _invoke(home, stage, prompt_a, timeout_a, "phase-a", run_id, sessions, model=model)
        model_calls = 1
        record_a = _session_record(outcome_a, "phase-a")
        _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "phase-a-returned",
            "ok": bool(outcome_a.ok), "tool_turns": _reported_turns(outcome_a),
            **job_days.models(model, outcome_a),
            **({"session": record_a} if record_a is not None else {})})
    # A15: a failure of the FIRST model call leaves a committed trace with
    # its real reason. It happens before any `intents.begin` here, so the
    # note opens its own `intents.ledger_write` span. A dry run writes
    # none — a rehearsal must not suppress the real run behind it.
    # A session that ENDED NORMALLY is judged on the files it wrote, never on
    # how many tools it called (`_reported_turns`); one Claude Code stopped
    # at its own turn limit arrives here already failed, labelled `turns`.
    if not outcome_a.ok:
        classified = model_failures.failure_fields(outcome_a)
        if classified.get("failure_class") == "environment" and not dry_run:
            _environment_hold(home, run_id, "a", outcome_a)
            return RunResult(model_failures.HELD_ENVIRONMENT, EXIT_REFUSED, run_id, model_calls,
                excluded=excluded)
        state = "timed-out" if outcome_a.failure == "timeout" else "refused"
        kind = _failure_kind(outcome_a)
        detail = _failure_detail(outcome_a.detail)
        reason = f"phase A {state}; no phase A output was used"
        _commit_phase_a_failure(
            home, dry_run=dry_run, week=week, attempt=attempt, cap=cap,
            run_id=run_id, started=started, kind=kind, detail=detail,
            model=str(model), population_count=len(week_rows), excluded=excluded,
            model_calls=model_calls, guard=guard, reason=reason,
            journal_text=None if dry_run else _model_journal_text(home, stage, run_id, started[:10]),
            manual=manual, classified=classified,
        )
        _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": state, "phase": "a", "reason": (detail or kind)[:300], **classified})
        return RunResult(state, EXIT_REFUSED, run_id, model_calls, excluded=excluded)

    # 2026-09-27 (fail-state audit finding 5): a case in the window that
    # cannot be classified into a coverage stratum (its first cited record
    # is gone, say) is left out of coverage with a trace; before, it raised
    # after phase A, outside every handler, on every attempt.
    coverage_rows: list[dict[str, Any]] = []
    coverage_drops: list[str] = []
    for row in week_rows:
        problem = population_mod.stratum_problem(row)
        if problem is None:
            coverage_rows.append(row)
        else:
            coverage_drops.append(
                f"case {row.get('case')}: left out of coverage — no usable scope_kind "
                "(its first cited record could not be classified)"
            )
            _journal(home, {"at": chrono.now_iso(), "run": run_id,
                "status": "coverage-row-dropped", "case": row.get("case")})
    try:
        # 2026-09-28 (fail-state audit finding 9): a bad entry in either
        # phase-A file costs that entry (a selected case left without a
        # valid initial view is de-selected), named in the run record;
        # the kept form is written back to the stage, so phase B, the
        # kept phase A and coverage all see the same selection.
        selection, selected, phase_a_drops = _kept_selection(
            _yaml_mapping(stage / "selection.yaml"), {row["case"] for row in week_rows},
        )
        views, selected, view_drops = _kept_initial_views(stage / "initial-views.yaml", selected)
        phase_a_drops += view_drops
        if phase_a_drops:
            selection = {
                **selection,
                "cases": [entry for entry in selection["cases"] if entry["id"] in selected],
            }
            _write_stage(stage, stage / "selection.yaml", _yaml_text(selection))
            _write_stage(stage, stage / "initial-views.yaml", _yaml_text(views))
            for line in phase_a_drops:
                _journal(home, {"at": chrono.now_iso(), "run": run_id,
                    "status": "phase-a-entry-dropped", "reason": line})
        coverage_text = _coverage_text(previous, selection, coverage_rows, offered, cutoff, trigger)
    except (OverseerError, population_mod.CoverageError) as exc:
        detail = _failure_detail(exc)
        _commit_phase_a_failure(
            home, dry_run=dry_run, week=week, attempt=attempt, cap=cap,
            run_id=run_id, started=started, kind="schema-repair", detail=detail,
            model=str(model), population_count=len(week_rows), excluded=excluded,
            model_calls=model_calls, guard=guard, reason=str(exc),
            journal_text=None if dry_run else _model_journal_text(home, stage, run_id, started[:10]),
            manual=manual,
        )
        _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "a-incomplete", "reason": str(exc)[:300]})
        return RunResult("refused", EXIT_REFUSED, run_id, model_calls, excluded=excluded)
    if not dry_run and model_calls:
        _keep_phase_a(home, stage, week, population_key, run_id)

    # SK4 (S-107): phase S, skill discovery, in its own
    # workspace; it never fails the run. Before the lock, as phase A is: it
    # writes nothing to the ledger.
    if discovery_on:
        phase_s = _run_phase_s(
            home, stage, run_id=run_id, week=week, date=started[:10],
            timeout_floor=timeout_seconds, sessions=sessions, dry_run=dry_run, model=model,
            answers_since=answers_since,
        )
        model_calls += phase_s.model_calls
        if phase_s.environment is not None and not dry_run:
            # The model or the installed Claude Code cannot run a call at
            # all: phase B would meet the same wall. A hold, as for phase A:
            # nothing counted, nothing committed; phase A stays kept.
            _environment_hold(home, run_id, "s", phase_s.environment)
            return RunResult(model_failures.HELD_ENVIRONMENT, EXIT_REFUSED, run_id, model_calls,
                selected, excluded)
    else:
        phase_s = discovery_mod.PhaseS.off()

    coverage_before: bytes | None = None
    intent: intents.Intent | None = None
    # 2026-09-28 (fail-state audit finding 12), kept as it is on purpose:
    # the commit lock is held from the coverage write through the phase-B
    # model call to the apply. The run's intent (coverage written first,
    # put back by every failure path) spans that whole stretch, and phase
    # B's inputs (the parked queue, the full case files) are read under
    # it; narrowing the lock would split that intent and let another
    # writer move the ledger between what the model read and what the run
    # applies -- a redesign, not a fail-state fix, so it is not done here.
    # The cost falls on a writer that waits past
    # `gitops.COMMIT_LOCK_TIMEOUT`: a clean refusal (a person's verb), or
    # one discarded model call for a worker batch -- never a lesson.
    lock_context = gitops.commit_lock(home) if dry_run else intents.ledger_write(home)
    with lock_context:
        if dry_run and any(intents.intents_dir(home).glob("*.json")):
            reason = "preview held: an interrupted write awaits ledger recovery"
            _journal(home, {"at": started, "run": run_id, "status": "stopped", "reason": reason})
            return RunResult("stopped", EXIT_STOPPED, run_id, model_calls, hold_reason=reason)
        if not dry_run:
            coverage_before = coverage_path.read_bytes() if coverage_path.is_file() else None
            intent = intents.begin(home, "overseer-run", [coverage_path], f"self-learn: overseer run {started[:10]}")
            coverage_path.parent.mkdir(parents=True, exist_ok=True)
            fsops.atomic_write(coverage_path, coverage_text, fsync=True)
        # The staged copy is what dry runs expose.  The authoritative copy
        # above is deliberately present before parked intake on real runs.
        _write_stage(stage, stage / "coverage.yaml", coverage_text)

        # This read is deliberately after coverage was written.  It is the
        # whole verified parked queue; no count or prompt budget truncates it.
        # S-81: the one definition the steward's hold reads too.
        parked_rows = cases.awaiting_overseer(home)
        # SK3 (S-107 part 6): whether this run deploys the skills
        # phase B writes, read once; the run record keeps it, so a resume
        # makes the same choice.
        skill_state = skills_mod.writing_state(home)
        input_notes: list[str] = []
        try:
            offered_receipts: set[tuple] = set()
            _full_inputs(
                home, stage, selected, parked_rows, answers_since=answers_since,
                notes=input_notes, offered_receipts=offered_receipts,
            )
            # SK3: the skills self-learn owns, the vetoes and the steward's
            # skill proposals, as phase B's inputs (never raises for the
            # ledger's content; what it could not show is a note).
            # S-110 (SK-E): an owned skill's missing or broken
            # link is made again before phase B is shown the skills (never on
            # a dry run, never with writing off: the rollback deploys nothing).
            skill_repairs, link_problems = (
                skills_mod.relink_owned(home)
                if skill_state.deploy and not dry_run else ([], [])
            )
            skill_stage = skills_mod.stage_phase_b(
                home, stage, parked_rows, skill_state, _write_stage,
            )
            from . import skill_work_requests
            work_requests = skill_work_requests.stage_requests(home, stage, _write_stage, skill_stage.notes)
            skill_stage.notes.extend(link_problems)
            # SK4: phase S's candidates (or what it came to), for phase B's
            # dispositions.
            discovery_mod.stage_phase_b(stage, phase_s, _write_stage)
        except Exception as exc:  # noqa: BLE001 -- counted and traced, never escapes
            # 2026-09-27 (fail-state audit finding 5).
            return _refuse_in_span(
                home, dry_run=dry_run, manual=manual,
                intent=intent, coverage_path=coverage_path, coverage_before=coverage_before,
                stage=stage, week=week, attempt=attempt, cap=cap, run_id=run_id,
                started=started, model=str(model), selected=selected,
                population_count=len(week_rows), excluded=excluded,
                model_calls=model_calls, guard=guard, trigger=trigger,
                kind="invocation", reason=f"phase B inputs could not be prepared: {exc}",
            )
        formats.write(stage, "B", report_receipts=bool(offered_receipts))
        prompt_b = _phase_b_prompt(
            stage, selected, tuple(row["case"] for row in parked_rows), discovery=discovery_on,
            report_receipts=bool(offered_receipts),
        )
        if prompt_platform.windows():
            from .. import prompts_windows

            prompt_b = prompts_windows.overseer_phase_b(prompt_b)
        from .. import project_skills

        prompt_b += project_skills.guidance(home)
        _write_stage(stage, stage / "prompt-b.md", prompt_b)
        timeout_b = phase_timeout(timeout_seconds, len(blind) + len(parked_rows))
        outcome_b = _invoke(home, stage, prompt_b, timeout_b, "phase-b", run_id, sessions, model=model)
        model_calls += 1
        record_b = _session_record(outcome_b, "phase-b")
        _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "phase-b-returned",
            "ok": bool(outcome_b.ok), "tool_turns": _reported_turns(outcome_b),
            **job_days.models(model, outcome_b),
            **({"session": record_b} if record_b is not None else {})})
        # Both phases have written to it by now; every commit below carries
        # it (already secret-scanned; a hit is the stub).
        journal_text = None if dry_run else _model_journal_text(home, stage, run_id, started[:10])
        # As for phase A: a phase B that ended normally is judged on its
        # files; the guard was settled before phase A (`guard <
        # _MODEL_CALLS_PER_RUN` holds the run), so a complete answer is never
        # discarded here for the number of tools it called.
        if not outcome_b.ok and not dry_run and intent is not None and (
            model_failures.failure_fields(outcome_b).get("failure_class") == "environment"
        ):
            # 2026-09-27 (fail-state audit finding 4): a HOLD, not an
            # attempt. The coverage this attempt wrote is put back and the
            # run's intent closed with nothing committed, so no note counts.
            if coverage_before is None:
                coverage_path.unlink(missing_ok=True)
            else:
                fsops.atomic_write(coverage_path, coverage_before, fsync=True)
            intents.finish(intent)
            _environment_hold(home, run_id, "b", outcome_b)
            return RunResult(model_failures.HELD_ENVIRONMENT, EXIT_REFUSED, run_id, model_calls,
                selected, excluded)
        phase_b_notes: list[str] = []
        if not outcome_b.ok and outcome_b.failure == "timeout" and _phase_b_output_present(stage):
            # 2026-09-27 (fail-state audit finding 7): a phase B that TIMED
            # OUT after writing every file a run needs is not thrown away:
            # what it wrote goes through the same checks as a finished phase
            # B, and what passes is applied. A session that failed any other
            # way (Claude Code's turn limit, an API error) still applies
            # nothing, as the turn-limit rule of 2026-09-24 says.
            state = "timed-out"
            phase_b_notes.append(
                f"phase B {state} ({_failure_kind(outcome_b)}); what it had written "
                "was checked like a finished phase B, and what passed was applied"
            )
            _journal(home, {"at": chrono.now_iso(), "run": run_id,
                "status": "phase-b-partial-kept", "failure": _failure_kind(outcome_b),
                **model_failures.failure_fields(outcome_b)})
        elif not outcome_b.ok:
            state = "timed-out" if outcome_b.failure == "timeout" else "refused"
            reason = f"phase B {state}; no phase B output was applied"
            kind = _failure_kind(outcome_b)
            detail = _failure_detail(f"{reason} ({outcome_b.detail})" if outcome_b.detail else reason)
            closed_text, close_questions = (None, [])
            if not dry_run:
                closed_text, close_questions = _close_out_if_exhausted(
                    home, week=week, attempts=attempt, cap=cap, kind=kind, detail=detail,
                    manual=manual,
                )
            text = _report_text(hand_steps=_staged_census_if_any(stage), date=started[:10], run_id=run_id, model=str(model), selected=selected, population_count=len(week_rows), excluded=excluded, model_calls=model_calls, guard=guard, reason=reason, questions=close_questions)
            report_path = _write_report_only(stage, text)
            if not dry_run and intent is not None:
                report_path = _commit_failed_attempt(
                    home, intent, coverage_path=coverage_path,
                    census=_staged_census_if_any(stage),
                    coverage_before=coverage_before, report_text=text,
                    date=started[:10], run_id=run_id, week=week, started=started,
                    attempt=attempt, cap=cap, kind=kind, detail=detail,
                    closed_text=closed_text,
                    journal_text=journal_text, trigger=trigger,
                    classified=model_failures.failure_fields(outcome_b),
                )
            _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": state, "phase": "b", "model_calls": model_calls, **model_failures.failure_fields(outcome_b)})
            return RunResult(state, EXIT_REFUSED, run_id, model_calls, selected, excluded, report=str(report_path))

        required = [stage / name for name in REQUIRED_OUTPUT_FILES]
        missing = [path.name for path in required if not path.is_file()]
        pair_drops: list[str] = []
        pairs = _sheet_pairs(stage, pair_drops)
        if not pairs:
            missing.append("sheet.yaml")
        secret_files = _secret_files(
            stage, frozenset(case for case, _sheet in pairs if case is not None),
        )
        # SK3: a hit in a skills/<name>/ file costs that skill's pair (the
        # writer's own secret scan refuses it in `skills_mod.step_for_case`),
        # or the folder alone when no case names it -- never the run.
        secret_files = [
            name for name in secret_files
            if not name.startswith(f"{skills_mod.STAGE_SKILLS_DIR}/")
        ]
        # 2026-09-28 (fail-state audit finding 9): a scan hit in a pair's
        # case or sheet drops that pair (nothing of it reaches the ledger);
        # a hit in any other file still refuses the run.
        secret_files, pairs = _drop_secret_pairs(stage, secret_files, pairs, pair_drops)
        for line in pair_drops:
            if "the secret scan matched" in line:
                _journal(home, {"at": chrono.now_iso(), "run": run_id,
                    "status": "pair-dropped", "reason": line})
        # 2026-09-28 (follow-up 3): a hit in findings.yaml, user-model-
        # delta.yaml or report.md costs that file's contents, not the run.
        secret_files, withheld = _withhold_secret_outputs(stage, secret_files)
        for name, rule in withheld.items():
            _journal(home, {"at": chrono.now_iso(), "run": run_id,
                "status": "file-dropped", "file": name,
                "reason": f"the secret scan matched {rule}"})

        report_notes: list[str] = []
        if not missing and not secret_files:
            try:
                # 2026-09-26: a missing or misordered required heading is
                # repaired and said in "Refused / could not do"; any other
                # shape still refuses the run here.
                report_notes = _repair_report_headings(stage / "report.md")
                if "report.md" in withheld:
                    report_notes.append(
                        "report.md: withheld — the secret scan matched "
                        f"{withheld['report.md']}; this report holds the runner's "
                        "own lines only"
                    )
            except OverseerError as exc:
                # A staged-output schema failure: retryable per ruling 1, so
                # it commits its trace (A15) and counts. The report stays in
                # the stage — this path never published one and still does
                # not; what is durable is the failure note.
                detail = _failure_detail(exc)
                closed_text, close_questions = (None, [])
                if not dry_run:
                    closed_text, close_questions = _close_out_if_exhausted(
                        home, week=week, attempts=attempt, cap=cap,
                        kind="schema-repair", detail=detail,
                        manual=manual,
                    )
                text = _report_text(
                    hand_steps=_staged_census_if_any(stage),
                    date=started[:10], run_id=run_id, model=str(model), selected=selected,
                    population_count=len(week_rows), excluded=excluded,
                    model_calls=model_calls, guard=guard, reason=str(exc),
                    questions=close_questions,
                )
                report_path = _write_report_only(stage, text)
                if not dry_run and intent is not None:
                    # Published only when this attempt closed the week: the
                    # question has to reach `latest-report.md`, the one file
                    # `overseer open` reads it from.
                    published = _commit_failed_attempt(
                        home, intent, coverage_path=coverage_path,
                        census=_staged_census_if_any(stage),
                        coverage_before=coverage_before,
                        report_text=text if closed_text is not None else None,
                        date=started[:10], run_id=run_id, week=week,
                        started=started, attempt=attempt, cap=cap,
                        kind="schema-repair", detail=detail,
                        closed_text=closed_text,
                        journal_text=journal_text, trigger=trigger,
                    )
                    if closed_text is not None:
                        report_path = published
                _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "refused", "reason": str(exc)[:300]})
                return RunResult("refused", EXIT_REFUSED, run_id, model_calls, selected, excluded, report=str(report_path))

        if secret_files:
            names = ", ".join(secret_files)
            reason = f"secret-hit {names}"
            # S-68: a secret-scan hit is refused OUTRIGHT and never parked
            # (`01-architecture.md` §3.3a — a floor that stops a write cannot
            # also queue that write for later). It is still a failed attempt
            # of this week: it commits its trace and counts, so a model that
            # keeps emitting secrets reaches the cap and the user is asked,
            # instead of the week retrying for ever. The staged names are the
            # note's detail; the scanned TEXT never leaves the stage.
            detail = _failure_detail(f"secret scan refused staged file(s): {names}")
            closed_text, close_questions = (None, [])
            if not dry_run:
                closed_text, close_questions = _close_out_if_exhausted(
                    home, week=week, attempts=attempt, cap=cap,
                    kind="secret-scan", detail=detail,
                    manual=manual,
                )
            text = _report_text(
                hand_steps=_staged_census_if_any(stage),
                date=started[:10], run_id=run_id, model=str(model), selected=selected,
                population_count=len(week_rows), excluded=excluded,
                model_calls=model_calls, guard=guard,
                reason=f"secret scan refused staged file(s): {names}",
                questions=close_questions,
            )
            report_path = _write_report_only(stage, text)
            if not dry_run and intent is not None:
                # A5: coverage is restored, not committed. The second model
                # call's output never validated, so the week was NOT examined
                # and `last_run_at` must not claim it was.
                published = _commit_failed_attempt(
                    home, intent, coverage_path=coverage_path,
                    census=_staged_census_if_any(stage),
                    coverage_before=coverage_before,
                    report_text=text if closed_text is not None else None,
                    date=started[:10], run_id=run_id, week=week,
                    started=started, attempt=attempt, cap=cap,
                    kind="secret-scan", detail=detail, closed_text=closed_text,
                    journal_text=journal_text, trigger=trigger,
                )
                if closed_text is not None:
                    report_path = published
            _journal(home, {
                "at": chrono.now_iso(), "run": run_id,
                "status": "refused", "reason": reason,
            })
            return RunResult(
                "refused", EXIT_REFUSED, run_id, model_calls, selected,
                excluded, report=str(report_path),
            )

        refusal_reason = None
        if missing:
            refusal_reason = f"phase B incomplete: missing {', '.join(missing)}"

        if refusal_reason:
            detail = _failure_detail(refusal_reason)
            closed_text, close_questions = (None, [])
            if not dry_run:
                closed_text, close_questions = _close_out_if_exhausted(
                    home, week=week, attempts=attempt, cap=cap,
                    kind="schema-repair", detail=detail,
                    manual=manual,
                )
            text = _report_text(hand_steps=_staged_census_if_any(stage), date=started[:10], run_id=run_id, model=str(model), selected=selected, population_count=len(week_rows), excluded=excluded, model_calls=model_calls, guard=guard, reason=refusal_reason, refused=pair_drops, questions=close_questions)
            report_path = _write_report_only(stage, text)
            if not dry_run and intent is not None:
                report_path = _commit_failed_attempt(
                    home, intent, coverage_path=coverage_path,
                    census=_staged_census_if_any(stage),
                    coverage_before=coverage_before, report_text=text,
                    date=started[:10], run_id=run_id, week=week, started=started,
                    attempt=attempt, cap=cap, kind="schema-repair",
                    detail=detail, closed_text=closed_text,
                    journal_text=journal_text, trigger=trigger,
                )
            _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "refused", "reason": refusal_reason})
            return RunResult("refused", EXIT_REFUSED, run_id, model_calls, selected, excluded, report=str(report_path))

        try:
            # Raw model output is rejected before the first successor case
            # or sheet can change the ledger.  Runner-owned additions below
            # truncate model prose rather than turning a landed decision into
            # a late refusal.
            # Never raises: a failed entry is dropped and named (2026-09-24).
            # S-122: what is still open (the asks phase B
            # was shown in open-asks.yaml), for the backstop and `withdraw:`.
            _open_entries, withdrawn_rows, withdraw_targets = _open_asks(
                home, datetime.now(timezone.utc),
            )
            try:
                withdrawn_rows = conversation.load_withdrawn(home)
            except conversation.ConversationError:
                pass  # the open-asks read already answered none
            question_notes: list[str] = []
            questions, question_drops = _questions(
                stage / "questions.yaml",
                {row["case"] for row in cases.list_cases(home, only_ok=True)},
                known_statements={
                    str(row.get("id")) for row in statements.list_statements(home)
                },
                withdrawn=withdrawn_rows,
                carried={row["id"] for row in _safe_questions(home)},
                look_at_home=home,
                # Fix round 1 (gate r1 BLOCKER 1): an approved plan's id, or
                # one the user answered with a click, is never re-asked.
                # The finalize checks again under its lock.
                reask=_reask_problems(home, _safe_questions(home)),
                # Follow-ups 2: notes on kept asks' wording, for "Questions
                # for you", not "Refused / could not do".
                notes_out=question_notes,
            )
            withdraw, withdraw_drops = _withdrawals(
                stage / "questions.yaml", withdraw_targets,
                {row["id"] for row in questions["questions"]},
            )
            question_drops = [*question_drops, *withdraw_drops]
            # 2026-09-27: a bad finding is dropped and named, not a refusal.
            # 2026-09-27 (run c2b9192b): so is a findings.yaml that does not
            # parse -- it reads as no findings, so no selected case counts
            # as examined and coverage advances for none of them.
            try:
                findings_data = _yaml_mapping(stage / "findings.yaml")
                findings_parse: list[str] = []
            except _YamlParseError as exc:
                findings_data = {"findings": []}
                findings_parse = [f"{exc}: every finding dropped"]
                _journal(home, {"at": chrono.now_iso(), "run": run_id,
                    "status": "file-dropped", "file": "findings.yaml", "reason": str(exc)})
            findings, examined_ids, finding_drops = _validate_findings(
                findings_data, selected, offered_receipts=offered_receipts,
                name_unexamined=False,
            )
            review = review_counts(findings_data, findings, parsed=not findings_parse,
                                   withheld="findings.yaml" in withheld)
            if "findings.yaml" in withheld:
                findings_parse.append(
                    "findings.yaml: withheld — the secret scan matched "
                    f"{withheld['findings.yaml']}: every finding dropped"
                )
            finding_drops = [*findings_parse, *finding_drops]
            # S-106: the optional notices.yaml. A bad notice costs
            # that notice; it is said in "Refused / could not do".
            notice_rows, notice_drops = _read_notices(
                stage, withheld,
                {row["path"] for row in project_notices.known_projects(home)},
                lambda project, text, case: project_notices.is_done_key(
                    home, project, project_notices.overseer_key(
                        " ".join(text.split()), case if isinstance(case, str) else None,
                    ),
                ),
            )
            finding_drops = [*finding_drops, *notice_drops]
            # S-112: the optional hosts.yaml. A bad entry costs that
            # entry; it is said in "Refused / could not do".
            registration_rows, registration_drops = _read_registrations(
                stage, withheld,
                {row["case"] for row in cases.list_cases(home, only_ok=True)},
            )
            finding_drops = [*finding_drops, *registration_drops]
            # S-112 (gate r1 MINOR 1): the policy's switches since the
            # last run are listed as decided in the user's stead.
            policy_report_lines, policy_drops = _policy_lines(home, since)
            finding_drops = [*finding_drops, *policy_drops]
            case_drops: list[str] = []
            if "user-model-delta.yaml" in withheld:
                case_drops.append(
                    "user-model-delta.yaml: withheld — the secret scan matched "
                    f"{withheld['user-model-delta.yaml']}: no user-model updates this run"
                )
            try:
                model_updates = _model_updates(stage / "user-model-delta.yaml")
            except _YamlParseError as exc:
                # 2026-09-27 (run c2b9192b): costs the user-model updates only.
                model_updates = []
                case_drops.append(f"{exc}: no user-model updates this run")
                _journal(home, {"at": chrono.now_iso(), "run": run_id,
                    "status": "file-dropped", "file": "user-model-delta.yaml", "reason": str(exc)})
            prepared: list[tuple[Path | None, Path, batch.Sheet | None]] = []
            # SK3: each kept pair's skill step (a build, a rewrite or a
            # retirement), the steps kept as drafts while writing is not in
            # effect, and the skills/<name>/ folders some case names.
            skill_steps: dict[Path, skills_mod.SkillStep] = {}
            skill_drafts: list[dict[str, Any]] = []
            skill_claimed: set[str] = set()
            skill_pairs: dict[str, str] = {}
            # 2026-09-28 (follow-up 4): pairs dropped before the ledger --
            # by pairing or the secret scan (`pair_drops`), and below.
            pairs_dropped = len(pair_drops)
            lines_dropped = 0
            preview_apply = 0
            preview_refused = 0
            seen_predecessors: set[str] = set()
            held_now = cases.held_lessons(home)
            # SK3 fix round 1 (gate r1 NIT): every skill a staged case names
            # in decision.skill, read before any pair is checked, so a
            # skills/<name>/ folder whose case is dropped before its skill
            # step is looked at is not reported as named by no case.
            skill_named: set[str] = set()
            staged_cases: list[dict[str, Any]] = []
            for staged_case, _staged_sheet in pairs:
                if staged_case is None:
                    continue
                try:
                    staged_data = _yaml_mapping(staged_case)
                except OverseerError:
                    continue  # the pair loop below names the file's trouble
                staged_cases.append(staged_data)
                named = skills_mod.claimed_name(staged_data)
                if named is not None:
                    skill_named.add(named)
            # S-110 (SK-F): every skill a pair of this run
            # builds, known before any pair is previewed, so a reconsider pair
            # of another case that moves its placed lesson into one is judged
            # as it will be once the skill is written. With writing off
            # nothing is built, and such lines are believed refused.
            building = (
                skills_mod.building_names(home, stage, staged_cases) if skill_state.deploy else set()
            )
            #: Each prepared pair's preview counts, so a pair dropped after
            #: the loop (gate r1 finding 3a) takes its counts with it.
            pair_counts: dict[Path, tuple[int, int]] = {}
            # SK4: the steward's skill proposals in the parked queue.
            proposals_now = discovery_mod.proposal_ids(parked_rows)
            for case_file, sheet_file in pairs:
                # 2026-09-27 (run c2b9192b): a case or sheet file that does
                # not parse costs that pair alone, named by file and parse
                # position (never its text); the other pairs go ahead. It is
                # checked first, so every read below sees files that parse.
                unparsed: str | None = None
                partner: Path | None = None
                for staged, other in ((case_file, sheet_file), (sheet_file, case_file)):
                    if staged is None:
                        continue
                    try:
                        _yaml_mapping(staged)
                    except _YamlParseError as exc:
                        unparsed, partner = str(exc), other
                        break
                if unparsed is not None:
                    case_drops.append(
                        f"{unparsed}: dropped"
                        + (f" with {partner.name}" if partner is not None else "")
                    )
                    _journal(home, {"at": chrono.now_iso(), "run": run_id,
                        "status": "pair-dropped", "reason": unparsed})
                    pairs_dropped += 1
                    continue
                # 2026-09-28 (fail-state audit finding 9): every other check
                # of one pair -- the successor or maintenance case's fields,
                # a second successor for the same parked case, the sheet's
                # schema (an unknown or missing item key, `close_call` not a
                # boolean), an empty successor sheet, a caseless non-empty
                # sheet -- costs that pair, named in "Refused / could not
                # do" and the run record; before, each refused the whole
                # run (about 22 minutes of phase B). A pair is one decision,
                # so it is dropped whole, never item by item: applying part
                # of a decision is not the decision the model made. The one
                # exception is a resolution pair's line whose own PREVIEW
                # says would-refuse (S-101): that line is
                # dropped and reported (`_drop_preview_refused`) and the
                # rest of the pair stands, because the line cannot apply
                # whatever the pair decided.
                try:
                    predecessor: str | None = None
                    if case_file is not None and _is_maintenance_pair(case_file):
                        # A9: the caseless sheet's pair is catalogue maintenance;
                        # it supersedes nothing, so the successor rules below
                        # cannot apply to it and it has rules of its own.
                        # E3b: so is a named pair whose case is maintenance.
                        _validate_maintenance_case(case_file)
                        rule = _case_rule_problem(case_file, run_id)
                        if rule is not None:
                            # 2026-09-27 (audit finding 1): the same drop as a
                            # decided case below -- it goes through the same
                            # `cases.record`.
                            case_drops.append(
                                f"{case_file.name} (catalogue change): dropped with "
                                f"{sheet_file.name} — the case writer refuses it: {rule}"
                            )
                            _journal(home, {"at": chrono.now_iso(), "run": run_id,
                                "status": "case-dropped", "file": case_file.name, "rule": rule})
                            pairs_dropped += 1
                            continue
                    elif case_file is not None:
                        _validate_successor(case_file, {row["case"] for row in parked_rows}, home)
                        predecessor = str(_yaml_mapping(case_file)["supersedes"])
                        if not discovery_on and predecessor in proposals_now:
                            # SK4 (S-107 part 6): with discovery off
                            # the steward's skill proposals wait parked.
                            raise OverseerError(
                                f"{case_file.name}: {predecessor} is a skill proposal, which "
                                "waits parked while overseer.skill_discovery is off"
                            )
                        rule = _case_rule_problem(case_file, run_id)
                        if rule is not None:
                            # 2026-09-27 (audit finding 1): a decided case the
                            # case writer would refuse costs that case and its
                            # sheet, named by file and parked case (never its
                            # text); the parked case stays open for next week.
                            case_drops.append(
                                f"{case_file.name} (successor for {predecessor}): dropped "
                                f"with {sheet_file.name} — the case writer refuses it: {rule}"
                            )
                            _journal(home, {"at": chrono.now_iso(), "run": run_id,
                                "status": "case-dropped", "file": case_file.name,
                                "supersedes": predecessor, "rule": rule})
                            pairs_dropped += 1
                            continue
                        if predecessor in seen_predecessors:
                            raise OverseerError(f"{case_file.name}: a second successor for {predecessor}")
                    # SK3: a case whose decision.skill names a skill carries
                    # a skill step -- a build or rewrite from skills/<name>/,
                    # or a retirement -- checked here by the writer's own
                    # rules; a step that cannot be made drops the pair.
                    skill_step: skills_mod.SkillStep | None = None
                    case_data: dict[str, Any] = {}
                    if case_file is not None:
                        case_data = _yaml_mapping(case_file)
                        skill_name = skills_mod.claimed_name(case_data)
                        if skill_name is not None:
                            skill_claimed.add(skill_name)
                            # Fix round 1 (gate r1 MAJOR): whether the sheet
                            # routes into new-skill:<name> tells a build
                            # without its folder from a case that names a
                            # skill it does not build. The sheet parsed above.
                            sheet_rows = _yaml_mapping(sheet_file).get("items")
                            sheet_dests = {
                                str(row.get("dest"))
                                for row in (sheet_rows if isinstance(sheet_rows, list) else [])
                                if isinstance(row, dict) and row.get("dest") is not None
                            }
                            # Fix round 2 (gate r2 MINOR): a retire case's
                            # lines say whether it retires the skill.
                            sheet_ids = {
                                str(row.get("id"))
                                for row in (sheet_rows if isinstance(sheet_rows, list) else [])
                                if isinstance(row, dict) and row.get("id") is not None
                            }
                            skill_step = skills_mod.step_for_case(
                                home, stage, case_data, staged=skill_stage,
                                deploy=skill_state.deploy, sheet_dests=sheet_dests,
                                sheet_ids=sheet_ids, building=building,
                            )
                        if (
                            skill_step is not None and skill_step.name in skill_pairs
                            and skill_step.action == "write" and not skill_step.updating
                            and skill_step.name in building
                        ):
                            # S-110 (SK-F): two cases name the
                            # skill this run builds; the first builds it from
                            # its folder, and this one moves its own lessons in.
                            skill_step = None
                        if skill_step is not None and skill_step.name in skill_pairs:
                            raise OverseerError(
                                f"{case_file.name}: a second pair for the skill "
                                f"{skill_step.name} (the first is {skill_pairs[skill_step.name]})"
                            )
                    sheet = _load_sheet_allow_empty(sheet_file, home)
                    if sheet is None:
                        if case_file is None:
                            continue
                        if skill_step is None or not skill_step.sheetless_ok:
                            # SK3: only a pair that changes or retires a
                            # skill may move no lesson.
                            raise OverseerError(f"{sheet_file.name}: a successor case needs a non-empty sheet")
                    if case_file is None:
                        raise OverseerError(
                            "sheet.yaml: a non-empty catalogue-change sheet needs a "
                            "paired successor case in case.yaml, and that case must "
                            "be kind: maintenance"
                        )
                    # U3b: an always-loaded route needs the combined test,
                    # evidenced in the case -- the steward's rule, one copy;
                    # E3b: and a replace line's records and rewrite account.
                    rules = _pair_rules_problem(
                        case_file, sheet if sheet is not None else batch.Sheet(), home,
                        held=held_now, predecessor=predecessor,
                    )
                    if rules is not None:
                        raise OverseerError(rules)
                    if sheet is None:
                        # SK3: a sheetless skill pair (a rewrite or a
                        # retirement that moves no lesson): nothing to
                        # preview; its case is recorded and its step made
                        # (or, with writing off, kept as a draft).
                        assert skill_step is not None
                        if not skill_step.deploy:
                            _keep_skill_draft(
                                home, run_id, skill_drafts, skill_step, case_file.name,
                                skills_mod.decision_lessons(case_data),
                            )
                            if predecessor is not None:
                                seen_predecessors.add(predecessor)
                            skill_pairs[skill_step.name] = case_file.name
                            continue
                        skill_steps[case_file] = skill_step
                        skill_pairs[skill_step.name] = case_file.name
                        if predecessor is not None:
                            seen_predecessors.add(predecessor)
                        prepared.append((case_file, sheet_file, None))
                        continue
                    from ..steward import _reconsidered_by  # one definition, the steward's

                    reconsidered = _reconsidered_by(_yaml_mapping(case_file))
                    # W-296: a maintenance pair moves a placed lesson no
                    # case covers (`batch._resolution_reroute_for`); its
                    # preview is that reroute, as a reconsider's is.
                    rerouted = _uncovered_moved_by(home, _yaml_mapping(case_file))
                    preview = batch.dry_run(
                        home, sheet, actor="overseer",
                        hook_activation=config.hook_activation_enabled(home),
                        # S-73 item 6, as the steward's preview does: the
                        # records a staged reconsider successor covers
                        # preview with the widening its recorded case will
                        # give them at apply time (a route on a routed
                        # lesson previews as the reroute it will be), not
                        # as the routed-status refusal. 2026-10-05: before,
                        # every reconsider reroute counted "would refuse".
                        reconsidered=reconsidered,
                        rerouted=rerouted,
                        # SK3, SK-F: a line routing a lesson into a skill a
                        # pair of this run builds is previewed before the
                        # skill exists; only the "not owned yet" refusal is
                        # set aside, inside this preview, so the line is
                        # judged with the sheet's earlier lines (W-316).
                        building={*building, *(
                            [skill_step.name] if skill_step is not None
                            and skill_step.action == "write" and not skill_step.updating else []
                        )},
                    )
                    # A build no line would move a lesson into is dropped
                    # (fix round 1, gate r1).
                    skills_mod.refuse_empty_build(preview, sheet, skill_step)
                    _refuse_doomed_reconsider(case_file, predecessor, preview)
                    # S-101: a preview that says would-refuse is
                    # believed. A maintenance pair with such a line is not
                    # recorded; a decision's refused lines are not applied.
                    refused_lines: list[str] = []
                    if _is_maintenance_pair(case_file):
                        _refuse_doomed_maintenance(case_file, sheet_file.name, preview)
                    else:
                        sheet, refused_lines = _drop_preview_refused(
                            sheet_file, sheet, preview, home, stage,
                        )
                except (OverseerError, batch.BatchError, skills_mod.SkillPairError) as exc:
                    reason = _pair_problem_text(exc, stage)
                    case_drops.append(
                        f"{case_file.name if case_file is not None else sheet_file.name}: "
                        + (f"dropped with {sheet_file.name} — " if case_file is not None else "dropped — ")
                        + reason
                    )
                    _journal(home, {"at": chrono.now_iso(), "run": run_id,
                        "status": "pair-dropped", "reason": reason})
                    pairs_dropped += 1
                    continue
                if predecessor is not None:
                    seen_predecessors.add(predecessor)
                case_drops.extend(refused_lines)
                lines_dropped += len(refused_lines)
                for line in refused_lines:
                    _journal(home, {"at": chrono.now_iso(), "run": run_id,
                        "status": "line-dropped", "reason": line})
                if skill_step is not None and not skill_step.deploy:
                    # SK3 (S-107 part 6; S-107 amended 2026-10-31): writing is
                    # off, so the step is kept, checked, as a draft and the
                    # pair is not applied. It is drafted only after the same
                    # preview a writing run makes, so a pair the preview
                    # drops is dropped, not drafted, and a draft never says
                    # it would move a lesson a writing run would not.
                    _keep_skill_draft(
                        home, run_id, skill_drafts, skill_step, case_file.name,
                        [item.id for item in sheet or []] + skills_mod.decision_lessons(case_data),
                    )
                    skill_pairs[skill_step.name] = case_file.name
                    continue
                pair_counts[sheet_file] = (
                    sum(item.state == "would-apply" for item in preview.items),
                    sum(item.state == "would-refuse" for item in preview.items),
                )
                preview_apply += pair_counts[sheet_file][0]
                preview_refused += pair_counts[sheet_file][1]
                prepared.append((case_file, sheet_file, sheet))
                if skill_step is not None:
                    skill_steps[case_file] = skill_step
                    skill_pairs[skill_step.name] = case_file.name
            # S-110 (SK-F, gate r1 finding 3a): a pair whose
            # lines move lessons into a skill this run was to build was
            # judged "would-apply once written". When no kept pair builds
            # that skill after all (its build pair was dropped later in the
            # loop), the pair is dropped whole: its reroute lines would be
            # refused at apply while its case was recorded, a decision
            # applied only in part.
            for (case_file, sheet_file, _sheet), name in _drop_movers_without_build(
                prepared, skill_steps, building,
            ):
                line = (
                    f"{case_file.name}: dropped with {sheet_file.name} — "
                    if case_file is not None else f"{sheet_file.name}: dropped — "
                ) + (
                    f"it moves lessons into new-skill:{name}, and the pair that was to build "
                    f"{name} this run was dropped"
                )
                case_drops.append(line)
                _journal(home, {"at": chrono.now_iso(), "run": run_id,
                    "status": "pair-dropped", "reason": line})
                pairs_dropped += 1
                applied_count, refused_count = pair_counts.pop(sheet_file, (0, 0))
                preview_apply -= applied_count
                preview_refused -= refused_count
                if case_file is not None:
                    for skill_name, owner in list(skill_pairs.items()):
                        if owner == case_file.name:
                            del skill_pairs[skill_name]
            # Health check 2026-12-07 (A1): a selected case decided through
            # a successor this run kept counts as examined, with or without
            # a finding; one whose successor was not kept says so.
            kept_successors: dict[str, str] = {}
            for kept_case, _kept_sheet, _kept in prepared:
                if kept_case is None or _is_maintenance_pair(kept_case):
                    continue
                kept_from = _yaml_mapping(kept_case).get("supersedes")
                if isinstance(kept_from, str):
                    kept_successors[kept_from] = kept_case.name
            attempted_successors: dict[str, str] = {}
            for staged_case, _staged_sheet in pairs:
                if staged_case is None:
                    continue
                try:
                    staged_from = _yaml_mapping(staged_case).get("supersedes")
                except OverseerError:
                    continue
                if isinstance(staged_from, str):
                    attempted_successors.setdefault(staged_from, staged_case.name)
            examined_ids, unexamined_lines = _examined_with_successors(
                selected, examined_ids, kept_successors, attempted_successors,
            )
            finding_drops = [*finding_drops, *unexamined_lines]
            if examined_ids != selected:
                # Coverage was advanced from phase A's selection before
                # phase B ran; a selected case neither examined by a valid
                # finding nor decided by a kept successor was not examined,
                # so it must not count as covered this week. Recompute from
                # the examined cases only; the rewrite is inside this run's
                # intent, so every later failure path still restores
                # `coverage_before`.
                examined_selection = {
                    **selection,
                    "cases": [
                        entry for entry in selection.get("cases") or []
                        if isinstance(entry, dict) and entry.get("id") in examined_ids
                    ],
                }
                coverage_text = _coverage_text(
                    previous, examined_selection, coverage_rows, offered, cutoff, trigger,
                )
                if not dry_run:
                    fsops.atomic_write(coverage_path, coverage_text, fsync=True)
                _write_stage(stage, stage / "coverage.yaml", coverage_text)
            # S-110 (SK-F): a pair that builds a skill applies
            # before the pairs that move lessons into it (the order is
            # otherwise kept).
            prepared.sort(key=lambda pair: 0 if (
                pair[0] is not None and pair[0] in skill_steps
                and skill_steps[pair[0]].action == "write" and not skill_steps[pair[0]].updating
            ) else 1)
            # SK3: a skills/<name>/ folder no case names is not written; what
            # the skills staging could not show, and an unknown
            # overseer.skill_writing value, are said in the report.
            # Each is bounded and secret-scanned like a failure note's
            # detail: a folder name or a config value is the model's or a
            # person's text, and the run record is scanned whole.
            for line in skills_mod.unclaimed_folders(
                stage, skill_claimed, skill_named - skill_claimed,
            ):
                line = _failure_detail(line) or line
                case_drops.append(line)
                _journal(home, {"at": chrono.now_iso(), "run": run_id,
                    "status": "skill-folder-dropped", "reason": line})
            case_drops.extend(
                _failure_detail(note) or note for note in skill_stage.notes
            )
            # S-110 (SK-C2): a vetoed name or a retirement the
            # user asked for that no kept pair carries out is reported and
            # carried to the next run; it is never a question.
            case_drops.extend(
                _failure_detail(line) or line
                for line in _owed_requests_not_carried(home, skill_steps, skill_drafts)
            )
            if skill_state.note:
                case_drops.append(_failure_detail(skill_state.note) or skill_state.note)
            # SK4 (S-107): what phase S came to, and phase B's
            # dispositions of its candidates and of the steward's skill
            # proposals; a missing or dropped one is named.
            case_drops.extend(phase_s.notes)
            if discovery_on:
                dispositions = discovery_mod.read_dispositions(
                    stage / discovery_mod.DISPOSITIONS_FILE,
                    candidates=[str(c["id"]) for c in phase_s.candidates],
                    proposals=proposals_now,
                    withheld=withheld.get(discovery_mod.DISPOSITIONS_FILE),
                )
                for line in dispositions.notes:
                    line = _failure_detail(line) or line
                    case_drops.append(line)
                    _journal(home, {"at": chrono.now_iso(), "run": run_id,
                        "status": "skill-disposition-note", "reason": line[:300]})
            else:
                dispositions = None
            request_decisions = skill_work_requests.read_decisions(stage, work_requests, case_drops)
        except Exception as exc:  # noqa: BLE001 -- count even unexpected staged-output failures
            return _refuse_in_span(
                home, dry_run=dry_run, manual=manual,
                intent=intent, coverage_path=coverage_path, coverage_before=coverage_before,
                stage=stage, week=week, attempt=attempt, cap=cap, run_id=run_id,
                started=started, model=str(model), selected=selected,
                population_count=len(week_rows), excluded=excluded,
                model_calls=model_calls, guard=guard, trigger=trigger,
                kind="schema-repair", reason=_failure_detail(exc) or type(exc).__name__,
            )

        if dry_run:
            text = _report_text(hand_steps=_staged_census_if_any(stage), date=started[:10], run_id=run_id, model=str(model), selected=selected, population_count=len(week_rows), excluded=excluded, model_calls=model_calls, guard=guard, parked_decided=preview_apply, preview_sheets=len(pairs), preview_refused=preview_refused, refused=[*pair_drops, *case_drops])
            report_path = _write_report_only(stage, text)
            _journal(home, {"at": chrono.now_iso(), "run": run_id, "status": "dry-run", "model_calls": model_calls})
            return RunResult("dry-run", EXIT_OK, run_id, model_calls, selected, excluded, report=str(report_path))

        assert intent is not None
        try:
            manifest = _prepare_manifest(
                home, stage, run_id=run_id, started=started, model=str(model),
                # The record's `selected` feeds only the report's "Cases
                # examined" line: it names the validly examined cases.
                selected=examined_ids, population_count=len(week_rows), excluded=excluded,
                model_calls=model_calls, guard=guard, coverage_text=coverage_text,
                questions=questions, findings=findings, prepared=prepared,
                question_notes=question_notes, review=review,
                model_updates=model_updates, withdraw=withdraw,
                sessions=sessions,
                project_notice_rows=notice_rows,
                registration_rows=registration_rows,
                policy_lines=policy_report_lines,
                runner_notes=[
                    *phase_a_drops,
                    *report_notes, *question_drops, *finding_drops, *case_drops,
                    *pair_drops, *coverage_drops, *phase_b_notes, *input_notes,
                ],
                journal_text=journal_text, trigger=trigger,
                decisions={
                    "staged": len(prepared) + pairs_dropped, "dropped": pairs_dropped,
                    "lines_dropped": lines_dropped,
                },
                skill_steps=skill_steps,
                skills_info={
                    "reference_lines": skill_stage.reference_lines,
                    "state": skill_state.to_json(),
                    "drafts": skill_drafts,
                    # SK-E: links made again before phase B was staged.
                    "repairs": skill_repairs,
                    # SK4: phase S and phase B's dispositions, for the week
                    # file this record's commit writes and for the report.
                    "discovery": discovery_mod.manifest_info(phase_s, dispositions),
                    "requests": request_decisions,
                    # Health check 2026-12-07 (A2): where this run's window
                    # starts, so a refused helper draft is said once.
                    "window_since": since,
                },
            )
        except Exception as exc:  # noqa: BLE001 -- counted and traced, never escapes
            # 2026-09-27 (fail-state audit finding 5): the run record could
            # not be prepared (e.g. the manifest's secret-scan backstop).
            # Nothing of phase B was applied; the attempt counts.
            return _refuse_in_span(
                home, dry_run=dry_run, manual=manual,
                intent=intent, coverage_path=coverage_path, coverage_before=coverage_before,
                stage=stage, week=week, attempt=attempt, cap=cap, run_id=run_id,
                started=started, model=str(model), selected=examined_ids,
                population_count=len(week_rows), excluded=excluded,
                model_calls=model_calls, guard=guard, trigger=trigger,
                kind="schema-repair", reason=f"the run record could not be prepared: {exc}",
            )
        _publish_manifest(home, intent, manifest, coverage_path)
        # Phase B's output is now committed: the kept phase A has served its
        # one purpose (a failed phase B's next attempt) and is dropped, so a
        # later manual run looks at the week afresh.
        shutil.rmtree(_phase_a_keep_dir(home, week), ignore_errors=True)
        # SK4: so is a kept phase S (02-schema §3).
        discovery_mod.drop_kept(home, week)

    return _execute_manifest(
        home, manifest, boundary_no_push=boundary_no_push, manual=manual,
    )
