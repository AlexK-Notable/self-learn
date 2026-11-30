"""ledger.py — the ONE I/O module for the self-learn UI (09 §3 / 10 §1
"Screen-state derivation" pin: no route handler reads ledger files
directly or shells the CLI directly — everything funnels through here).

Two read paths, both pinned in 09 §3:

- ``self-learn <cmd> --json`` subprocess invocations for list/status/
  report/mine-status — the CLI's own computed shapes, never re-derived.
- Raw file reads for Detail (record markdown, proposal YAML + diff
  sibling) and Bucket cluster groups (``proposals/merge-*.yaml``) —
  structured YAML / the record's own frontmatter+body parser, never
  text-parsing.

Every function here is a thin, individually-testable wrapper: CLI failures
come back as an explicit :class:`self_learn_ui.models.CliRead` with
``error`` set (never a silently-empty success), and raw-file reads that
find nothing return ``None`` / ``[]`` rather than raising — a Detail page
for a record with no proposal yet is an ordinary state, not an error.

Also owns the refresh watcher (09 §3 "Refresh" bullet): ``watchfiles``
over every bucket's ``pending/`` + ``proposals/`` dirs and
``events.jsonl``, 300 ms debounced, plus the forced-refresh hook the verb
runner (U4) calls after every verb completes.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml as pyyaml
import watchfiles

from self_learn import sentinel as sl_sentinel
from self_learn import worker as sl_worker
from self_learn.ledger import Bucket, discover_buckets as _discover_buckets
from self_learn.ledger_ops import (
    LedgerOpsError,
    ProposalError,
    bucket_project_path,
    find_record_path,
    read_proposal as _read_proposal_dict,
    record_title as _record_title,
    validate_merge_proposal,
)
from ruamel.yaml.error import YAMLError
from self_learn.records import Record, RecordError

from .models import CliRead
from .runner import SELF_LEARN_BIN_ENV

__all__ = [
    "DEBOUNCE_MS",
    "PacketRead",
    "attention",
    "attention_packet",
    "overseer_report",
    "overseer_report_dates",
    "workspace_rows",
    "POLL_FALLBACK_SECONDS",
    "RecordLocation",
    "RefreshEvent",
    "RefreshHub",
    "SalvageRecord",
    "commit_drift_dry_run",
    "discover_buckets",
    "list_items",
    "locate_record",
    "mine_status",
    "project_path_for",
    "read_clusters",
    "read_diff",
    "read_proposal_raw",
    "read_proposal_text",
    "read_record",
    "record_title",
    "salvage_record",
    "read_registry",
    "report",
    "sentinel_mtime",
    "settings",
    "status",
    "watch_ledger",
    "watch_paths",
]

#: 09 §3 refresh mechanics: 300 ms debounce, 10 s client poll fallback.
DEBOUNCE_MS = 300
POLL_FALLBACK_SECONDS = 10

_CLI_TIMEOUT_SECS = 60


# ------------------------------------------------------------- CLI reads


def _self_learn_bin() -> str:
    """Resolve the ``self-learn`` console script. Both packages
    (self-learn-ui, self-learn-cli) install into the SAME uv-managed
    venv (self-learn-cli is a path dependency), so it is normally on
    PATH; the ``sys.executable``-relative fallback covers environments
    where PATH was stripped before this process started.

    Coordinator's ``MINE`` item (code-gate review r1 2026-09-01): this
    used to have NO override at all and resolved via ``shutil.which``
    against the raw process ``PATH`` unconditionally -- a test process
    invoked in some non-canonical way (``.venv/bin`` not first on
    ``PATH``) could silently resolve to PRODUCTION's real
    ``~/bin/self-learn`` instead of this worktree's own venv binary
    (measured: 10 of 11 ``test_settings_route.py`` tests 503'd exactly
    this way, because production's ``self-learn`` on master has no
    ``config`` verb at all). Now checks :data:`runner.SELF_LEARN_BIN_ENV`
    FIRST -- the SAME override :func:`runner.resolve_self_learn_argv_
    prefix` already honors, so both resolvers agree under the one env
    var a test conftest pins. (``runner``'s override also accepts a
    space-separated interpreter+script pair for POST-path fixtures;
    this read-only resolver only ever needs a single bare path, so it
    takes the override string as-is rather than re-splitting it.)"""
    override = os.environ.get(SELF_LEARN_BIN_ENV)
    if override:
        return override
    exe = shutil.which("self-learn")
    if exe:
        return exe
    candidate = Path(sys.executable).parent / "self-learn"
    if candidate.exists():
        return str(candidate)
    return "self-learn"  # let subprocess raise a clear FileNotFoundError


def _invoke_json(
    args: list[str], *, home: Path, env: dict[str, str] | None = None
) -> CliRead:
    """Run ``self-learn <args>``, ``SELF_LEARN_HOME`` pinned to *home*.
    Never raises: every failure mode (spawn error, timeout, non-zero
    exit, unparseable stdout) becomes ``CliRead(data=None, error=...)``
    (task pin: CLI invocation failures are explicit model states)."""
    full_env = dict(env if env is not None else os.environ)
    full_env["SELF_LEARN_HOME"] = str(home)
    label = "self-learn " + " ".join(args)
    if os.name == "nt":
        return _windows_json(args, full_env=full_env, label=label)
    try:
        proc = subprocess.run(
            [_self_learn_bin(), *args],
            capture_output=True,
            text=True,
            env=full_env,
            timeout=_CLI_TIMEOUT_SECS,
        )
    except OSError as exc:
        return CliRead(data=None, error=f"{label} failed to start: {exc}")
    except subprocess.TimeoutExpired:
        return CliRead(data=None, error=f"{label} timed out after {_CLI_TIMEOUT_SECS}s")
    if proc.returncode != 0:
        message = proc.stderr.strip() or f"{label} exited {proc.returncode}"
        return CliRead(data=None, error=message)
    try:
        return CliRead(data=json.loads(proc.stdout), error=None)
    except json.JSONDecodeError as exc:
        return CliRead(data=None, error=f"{label} produced invalid JSON: {exc}")


def _windows_cli(args: list[str], *, full_env: dict[str, str], timeout: float, label: str,
                 timed_out: str) -> tuple[int | None, str, str]:
    """Windows: one read through ``procs.run_bounded`` (the child and every
    process it starts run in a job that is killed whole on the timeout; stdin
    is the null device), resolved by the same rules as the verb runner
    (:func:`self_learn_ui.runner.resolve_self_learn_argv_prefix`), applied
    to the environment the child gets, so a read and a verb given the same
    environment run the same program. ``(None, "", reason)`` when it could
    not start or timed out."""
    from self_learn.primitives import procs

    from .runner import resolve_self_learn_argv_prefix

    try:
        proc = procs.run_bounded([*resolve_self_learn_argv_prefix(full_env), *args], timeout=timeout,
                                 env=full_env, binary=True)
    except subprocess.TimeoutExpired:
        return None, "", timed_out
    except (OSError, ValueError) as exc:  # ValueError: a refused SELF_LEARN_UI_CLI_BIN
        return None, "", f"{label} failed to start: {exc}"

    def text(data: bytes) -> str:
        return data.decode("utf-8", "replace").replace("\r\n", "\n")

    return proc.returncode, text(proc.stdout), text(proc.stderr)


def _windows_json(args: list[str], *, full_env: dict[str, str], label: str) -> CliRead:
    """Windows: :func:`_invoke_json`'s outcome from :func:`_windows_cli`."""
    code, stdout, stderr = _windows_cli(
        args, full_env=full_env, timeout=_CLI_TIMEOUT_SECS, label=label,
        timed_out=f"{label} timed out after {_CLI_TIMEOUT_SECS}s")
    if code is None:
        return CliRead(data=None, error=stderr)
    if code != 0:
        return CliRead(data=None, error=stderr.strip() or f"{label} exited {code}")
    try:
        return CliRead(data=json.loads(stdout), error=None)
    except json.JSONDecodeError as exc:
        return CliRead(data=None, error=f"{label} produced invalid JSON: {exc}")


def list_items(
    home: Path,
    *,
    include_deferred: bool = False,
    surface_fill: bool = False,
    record_id: str | None = None,
    surface_fill_id: str | None = None,
    env: dict[str, str] | None = None,
) -> CliRead:
    """09 §11 Y-20 / 08 §1 `surface_fill`: ``surface_fill=True`` passes
    the CLI's opt-in ``--surface-fill`` flag (default OFF — every other
    call site, Front/Bucket, leaves it off, per blind-review F4: those
    paints never show fill, so they must not pay for it). ``record_id``
    passes ``--id`` (delta F9). Detail uses ``surface_fill_id`` instead:
    fill remains limited to the displayed record, while the other queue
    rows are retained to choose the next prefetch without another read."""
    args = ["list", "--json"]
    if include_deferred:
        args.append("--include-deferred")
    if surface_fill:
        args.append("--surface-fill")
    if record_id is not None:
        args += ["--id", record_id]
    if surface_fill_id is not None:
        args += ["--surface-fill-id", surface_fill_id]
    return _invoke_json(args, home=home, env=env)


def status(home: Path, *, env: dict[str, str] | None = None) -> CliRead:
    return _invoke_json(["status", "--json"], home=home, env=env)


def status_fast(home: Path, *, env: dict[str, str] | None = None) -> CliRead:
    # Both CLI paths succeed for an uninitialized git home, and fail for
    # missing/non-repo homes. Preserve the real CLI result in either case.
    return _invoke_json(["status", "--json", "--fast"], home=home, env=env)


def report(home: Path, *, env: dict[str, str] | None = None) -> CliRead:
    """``self-learn report --json --no-flush``: the read-only form. Without
    ``--no-flush`` the command first files waiting usage events into the
    ledger, commits and pushes (about 2 s whenever events wait), and the
    commit made every page forget what it had read. The pages say how
    current the counts are (``telemetry_filing``), and the server files
    what waits in the background (`routes._file_usage_if_due`)."""
    return _invoke_json(["report", "--json", "--no-flush"], home=home, env=env)


#: A flush commits and then pushes; the push is the slow part when the
#: network is down. The commit is made before the push starts.
_FILE_USAGE_TIMEOUT_SECS = 120.0


def file_usage(home: Path, *, env: dict[str, str] | None = None) -> str | None:
    """``self-learn telemetry flush``: file waiting usage events into the
    ledger, as `report` without ``--no-flush`` did on every page read.
    Returns ``None`` when it worked, else one line saying what went wrong.

    A child process of its own, NOT a verb through the runner: the runner
    tells every open page to reload after a verb, and holds the one verb
    lock while the flush pushes, which would make a person's own decision
    wait behind it. The CLI's own commit lock is what keeps the flush and
    a verb apart, as it always did for `report`."""
    code, _out, err = _run_cli(["telemetry", "flush"], home=home, env=env,
                               timeout=_FILE_USAGE_TIMEOUT_SECS)
    if code == 0:
        return None
    last = (err or "").strip().splitlines()[-1:] or [""]
    return f"self-learn telemetry flush: exit {code}: {last[0]}"[:300]


def mine_status(home: Path, *, env: dict[str, str] | None = None) -> CliRead:
    return _invoke_json(["mine", "status", "--json"], home=home, env=env)


def settings(home: Path, *, env: dict[str, str] | None = None) -> CliRead:
    """U-settings Phase 2 (the settings page): every registry entry's
    resolved value/source/tier, verbatim from ``self-learn config get
    --json`` -- the CLI's own computed shape (09 §3's rule for this
    module: never re-derived here). ``data`` is a list of row dicts
    (``settings.setting_row``'s shape); a CLI failure comes back as
    ``CliRead(data=None, error=...)``, same as every other read here."""
    return _invoke_json(["config", "get", "--json"], home=home, env=env)


def commit_drift_dry_run(
    home: Path,
    record_id: str,
    *,
    dest: str | None = None,
    env: dict[str, str] | None = None,
) -> CliRead:
    """U20 (F5-5 guided commit-first): ``self-learn host commit-drift <id>
    [--dest dest] --dry-run --json`` — ``{repo, files}`` for the would-be
    guided commit, writing nothing. The commit-drift ARM route's only
    data source (gate m6) — the same JSON-subprocess read path as every
    other CLI ``--json`` call here, never re-derived. A refusal (clean
    repo, drift, out-of-scope path) surfaces as an ordinary ``CliRead``
    error, same as any other failed read."""
    args = ["host", "commit-drift", record_id]
    if dest:
        args += ["--dest", dest]
    args += ["--dry-run", "--json"]
    return _invoke_json(args, home=home, env=env)


# ------------------------------------------------- the inbox (attention r2)


#: The inbox's reads are bounded tighter than the list/report reads: the
#: tray and the page both poll them, and `attention --json` is specified to
#: finish in under a second (design r2 §3.1).
_ATTENTION_TIMEOUT_SECS = 15


@dataclass(frozen=True)
class PacketRead:
    """``attention packet <id> --json``: ``data`` on success; otherwise
    ``unknown`` (exit 2: the id names no item, or one that expired) or
    ``error`` (exit 1 or a spawn failure; the page then renders from the
    list JSON alone, design r2 §3.2 "Failure")."""

    data: dict | None
    error: str | None = None
    unknown: bool = False


def _run_cli(args: list[str], *, home: Path, env: dict[str, str] | None,
             timeout: float) -> tuple[int | None, str, str]:
    full_env = dict(env if env is not None else os.environ)
    full_env["SELF_LEARN_HOME"] = str(home)
    label = "self-learn " + " ".join(args)
    if os.name == "nt":
        return _windows_cli(args, full_env=full_env, timeout=timeout, label=label,
                            timed_out=f"{label} timed out after {timeout:.0f}s")
    try:
        proc = subprocess.run(
            [_self_learn_bin(), *args], capture_output=True, text=True, env=full_env,
            timeout=timeout, stdin=subprocess.DEVNULL,
        )
    except OSError as exc:
        return None, "", f"{label} failed to start: {exc}"
    except subprocess.TimeoutExpired:
        return None, "", f"{label} timed out after {timeout:.0f}s"
    return proc.returncode, proc.stdout, proc.stderr


def _reads_in_process(home: Path, env: dict[str, str] | None) -> bool:
    """Whether the inbox's list may be read by calling the CLI's reader in
    this process instead of starting ``self-learn`` for it
    (`docs/ui-data-flow.md`).

    A child process costs about 0.2 s before it does any work, and the list
    is read on every inbox request and every 30 seconds. The reader is the
    function ``self-learn attention --json`` calls, so the answer is the
    same; it reads a bounded set of small files, never writes to the ledger
    and never starts background work. (An item's packet is NOT read this
    way: see :func:`attention_packet`.)

    Never on Windows, where the command also passes the capability profile
    (``primitives.capabilities``) before it runs.

    Only when a child would have seen exactly what this process sees: no
    environment was passed in, no CLI override is set
    (:data:`runner.SELF_LEARN_BIN_ENV` names a specific program to run, and
    is then obeyed), and this process's own ``SELF_LEARN_HOME`` already
    names *home* (the CLI's code may resolve the ledger from the
    environment, and must never be pointed at a different one)."""
    if os.name == "nt" or env is not None or os.environ.get(SELF_LEARN_BIN_ENV):
        return False
    from self_learn.primitives import names

    try:
        return Path(names.ledger_home(os.environ)).resolve() == Path(home).resolve()
    except Exception:  # noqa: BLE001 - an unresolvable home keeps the child process
        return False


def _as_json(value: object) -> object:
    """*value* as the page would have parsed it from the command's output:
    the same types, and nothing shared with the reader's own objects."""
    return json.loads(json.dumps(value, ensure_ascii=False))


def attention(home: Path, *, env: dict[str, str] | None = None) -> CliRead:
    """``self-learn attention --json`` (contract §4.1). Exit 1 still prints
    the document (``state: broken``, ``error`` set): that is DATA here, not
    a failed read, so the page can show the reader's own error text. Only a
    spawn failure, a timeout or unparsable output is a ``CliRead`` error.

    Read in this process when :func:`_reads_in_process` allows it (the
    reader, ``attention.read``, never raises: a failed read is the same
    ``state: broken`` document)."""
    if _reads_in_process(home, env):
        from self_learn import attention as sl_attention

        try:
            data = _as_json(sl_attention.read(home))
        except Exception as exc:  # noqa: BLE001 - never an error page for a read
            return CliRead(data=None, error=f"the inbox could not be read: {type(exc).__name__}: {exc}")
        if not isinstance(data, dict):
            return CliRead(data=None, error="self-learn attention --json printed no object")
        return CliRead(data=data, error=None)
    code, out, err = _run_cli(["attention", "--json"], home=home, env=env,
                              timeout=_ATTENTION_TIMEOUT_SECS)
    if code is None:
        return CliRead(data=None, error=err)
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return CliRead(data=None, error=err.strip() or f"self-learn attention exited {code}")
    if not isinstance(data, dict):
        return CliRead(data=None, error="self-learn attention --json printed no object")
    return CliRead(data=data, error=None)


def attention_packet(home: Path, item_id: str, *, env: dict[str, str] | None = None) -> PacketRead:
    """``self-learn attention packet <id> --json`` (contract §4.3). Always a
    child process, unlike :func:`attention`: a packet's evidence can sweep
    every transcript on the machine, which must stay killable after
    ``_ATTENTION_TIMEOUT_SECS``, off this server's interpreter, and must give
    its memory back when it ends."""
    code, out, err = _run_cli(["attention", "packet", item_id, "--json"], home=home, env=env,
                              timeout=_ATTENTION_TIMEOUT_SECS)
    if code == 2:
        return PacketRead(data=None, unknown=True, error=err.strip() or "unknown item")
    if code != 0:
        return PacketRead(data=None, error=err.strip() or f"the packet could not be built (exit {code})")
    try:
        data = json.loads(out)
    except json.JSONDecodeError as exc:
        return PacketRead(data=None, error=f"the packet was not valid JSON: {exc}")
    return PacketRead(data=data if isinstance(data, dict) else None,
                      error=None if isinstance(data, dict) else "the packet was not an object")


def workspace_rows(home: Path, item_id: str) -> list[dict]:
    """The item's workspace transcript rows (sealed, then pending ones kept
    while the ledger is STOPPED, ``t: null``): a raw read through the CLI's
    own reader, never re-parsed here. A malformed id or an unreadable file
    is an empty conversation, never an error page."""
    from self_learn import workspace as sl_workspace

    try:
        return list(sl_workspace.rows(home, item_id))
    except (ValueError, OSError):
        return []


def answer_preview(home: Path, item_id: str, *, text: str | None, draft_id: str | None,
                   option: str | None = None) -> dict:
    """Walk fixes, item 2: how the answer verb would record this reply,
    from the CLI's own rule (``attention_answers.preview``: the draft id,
    then the 40-character match against the agent's text), read-only. The
    page shows it under the reply box before anything is sent, so it can
    never say more than the record does. A read that fails says so and
    claims nothing."""
    from self_learn import attention_answers as sl_answers

    try:
        return dict(sl_answers.preview(home, item_id, text=text, draft_id=draft_id, option=option))
    except (ValueError, OSError) as exc:
        return {"origin": None, "recorded_as": None, "matched": None,
                "problem": f"how it would be recorded could not be read ({exc})"}


def answered_item(home: Path, *, item_id: str | None = None,
                  subject: str | None = None) -> dict | None:
    """Walk 2 (D3): an ask already answered whose answer can still be
    changed (the CLI's ``attention_answers.answered_item``: still in the
    overseer's index, latest answer wins), by item id or by the ask's
    subject; ``None`` when there is none or it cannot be read. Read-only."""
    from self_learn import attention_answers as sl_answers

    try:
        found = sl_answers.answered_item(home, item_id=item_id, subject=subject)
    except Exception:  # noqa: BLE001 - an unreadable index offers no change
        return None
    return dict(found) if isinstance(found, dict) else None


def ask_successor(home: Path, item_id: str) -> dict | None:
    """Walk 2 gate r1 F1: the listed item that took over the answered ask
    *item_id* (its approved item, the work being carried out, or what was
    carried out; the CLI's ``attention_answers.ask_successor``), or
    ``None``. Read-only."""
    from self_learn import attention_answers as sl_answers

    try:
        found = sl_answers.ask_successor(home, item_id)
    except Exception:  # noqa: BLE001 - an unreadable index names nothing
        return None
    return dict(found) if isinstance(found, dict) else None


_REPORT_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def overseer_report(home: Path, date: str | None = None) -> tuple[str | None, str | None]:
    """The overseer's weekly report as markdown: ``latest-report.md``, or
    ``<date>-report.md`` for a ``YYYY-MM-DD`` date (anything else reads as
    absent, never as a path). Returns ``(text, error)``."""
    if date is not None and not _REPORT_DATE_RE.match(date):
        return None, "no such report"
    path = Path(home) / "overseer" / (f"{date}-report.md" if date else "latest-report.md")
    try:
        return path.read_text(encoding="utf-8"), None
    except FileNotFoundError:
        return None, "no weekly report has been written yet" if date is None else "no such report"
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"the report could not be read: {exc}"


def overseer_report_dates(home: Path) -> list[str]:
    """The dated reports present, newest first."""
    folder = Path(home) / "overseer"
    try:
        names = [p.name[: -len("-report.md")] for p in folder.glob("*-report.md")]
    except OSError:
        return []
    return sorted((n for n in names if _REPORT_DATE_RE.match(n)), reverse=True)


def scheduler_next(home: Path) -> str | None:
    """The host's own words for when its jobs next run: ``serve.heartbeat``'s
    ``next_job`` (design r2 §2.3 d, "the page says when each held job
    retries"). ``None`` when there is no heartbeat, when it is stale (older
    than one tick, ``serve.heartbeat_is_fresh``: a host that stopped leaves
    its last file behind, and its ``next_job`` is no longer a promise; gate
    r2 NIT B), or when it names nothing. A cache read only; never raises."""
    try:
        from self_learn import attention as sl_attention
        from self_learn import serve as sl_serve

        cache = sl_attention.cache_dir(home)
        if not sl_serve.heartbeat_is_fresh(cache):
            return None
        beat = sl_serve.read_heartbeat(cache)
    except Exception:  # noqa: BLE001 - a missing line, never a failed page
        return None
    value = (beat or {}).get("next_job")
    return value.strip() if isinstance(value, str) and value.strip() else None


# ------------------------------------------------------------ raw reads


def discover_buckets(home: Path) -> list[Bucket]:
    """Re-exported, never reimplemented (P2-4)."""
    return _discover_buckets(home)


def record_title(record: Record) -> str:
    """Re-exported, never reimplemented (P2-4) — U-grad-ui §5: "the same
    raw-read path Detail already uses, never a second title definition."
    A pure string function on an already-loaded :class:`Record` (no I/O
    of its own), re-exported here rather than imported directly by
    routes.py so every CLI-package touch point still funnels through
    this one module (module docstring pin)."""
    return _record_title(record)


@dataclass(frozen=True)
class RecordLocation:
    """Where one record's file lives, resolved across every bucket."""

    path: Path
    bucket_dir: Path
    bucket_name: str
    scope: str
    resolved: bool


def locate_record(home: Path, record_id: str) -> RecordLocation | None:
    try:
        path = find_record_path(home, record_id)
    except LedgerOpsError:
        return None
    bucket_dir = path.parent.parent
    if bucket_dir == home / "user":
        scope = "user"
    elif bucket_dir.parent.name == "skills":
        scope = "skill"
    elif bucket_dir.parent.name == "projects":
        scope = "project"
    else:
        scope = "unknown"
    return RecordLocation(
        path=path,
        bucket_dir=bucket_dir,
        bucket_name=bucket_dir.name,
        scope=scope,
        resolved=(path.parent.name == "resolved"),
    )


def read_record(path: Path) -> Record | None:
    # 09 §5 unreadable-record row (FW-18): the catch set is EVERY
    # read/parse failure class — an I/O error (vanished mid-render,
    # permissions), undecodable bytes, or a ruamel YAML parse error — not
    # RecordError alone. A None result routes the Detail page into the
    # degraded salvage view (:func:`salvage_record`) instead of a 500;
    # Front/Bucket skip the record and count it from `status --json`.
    try:
        return Record.from_path(path)
    except (RecordError, OSError, UnicodeDecodeError, YAMLError):
        return None


@dataclass(frozen=True)
class SalvageRecord:
    """Best-effort salvage of an unreadable/unparseable record file for the
    09 §5 degraded Detail view. Pinned salvage layers: ``record_id`` and
    ``path`` ALWAYS; ``frontmatter`` fields ONLY when the frontmatter block
    parses to a mapping; ``raw_body`` = the body text verbatim (best-effort
    on undecodable bytes); NEVER section-parsed decision content."""

    record_id: str
    path: Path
    frontmatter: dict | None
    raw_body: str | None


def _split_salvage(text: str) -> tuple[dict | None, str]:
    """Split decodable record text into (frontmatter-map-or-None, body).
    Never validates, never section-parses; frontmatter is surfaced ONLY
    when the block parses to a mapping (09 §5)."""
    lines = text.split("\n")
    if not lines or lines[0] != "---":
        return None, text  # no frontmatter block → whole text is the body
    try:
        close = lines[1:].index("---") + 1
    except ValueError:
        return None, text  # unterminated frontmatter → whole text as body
    fm_text = "\n".join(lines[1:close])
    body = "\n".join(lines[close + 1 :])
    try:
        loaded = pyyaml.safe_load(fm_text)
    except pyyaml.YAMLError:
        loaded = None
    frontmatter = loaded if isinstance(loaded, dict) else None
    return frontmatter, body


def salvage_record(path: Path, record_id: str) -> SalvageRecord:
    """Assemble the 09 §5 degraded-view salvage layers. NEVER raises: the
    Detail route calls this exactly when :func:`read_record` already
    failed, and the whole point is that it always yields a renderable
    view (id + path at minimum)."""
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        # Undecodable bytes: a clean frontmatter/body split is impossible;
        # salvage a best-effort body, never a (garbled) frontmatter map.
        try:
            replaced = path.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            return SalvageRecord(record_id, path, None, None)
        return SalvageRecord(record_id, path, None, replaced)
    except OSError:
        # Vanished / permissions: id + path only.
        return SalvageRecord(record_id, path, None, None)
    frontmatter, raw_body = _split_salvage(text)
    return SalvageRecord(record_id, path, frontmatter, raw_body)


def read_proposal_raw(bucket_dir: Path, record_id: str) -> tuple[dict | None, str | None]:
    """Parsed proposal dict (no schema validation — Detail renders
    whatever exists) + an error string when the sibling exists but is
    unparseable. ``(None, None)`` means no proposal sibling at all."""
    path = bucket_dir / "proposals" / f"{record_id}.yaml"
    if not path.is_file():
        return None, None
    try:
        return _read_proposal_dict(path), None
    except ProposalError as exc:
        return None, str(exc)


def read_proposal_text(bucket_dir: Path, record_id: str) -> str | None:
    """The proposal sibling's raw file text (Pygments YAML-lexer render
    fallback per 09 §2.3 when no ``.diff`` sibling exists)."""
    path = bucket_dir / "proposals" / f"{record_id}.yaml"
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def read_diff(bucket_dir: Path, record_id: str) -> str | None:
    path = bucket_dir / "proposals" / f"{record_id}.diff"
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def read_clusters(bucket_dir: Path) -> list[dict]:
    """Every schema-valid ``merge-*.yaml`` in this bucket's proposals/
    dir (structured YAML — files-as-truth, never text-parsing, 09 §3).
    An unparseable or schema-invalid cluster file is skipped, not raised
    — the same "corruption never blocks the rest" posture as
    ``unparseable_pending``."""
    pdir = bucket_dir / "proposals"
    if not pdir.is_dir():
        return []
    out: list[dict] = []
    for path in sorted(pdir.glob("merge-*.yaml")):
        try:
            data = pyyaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, pyyaml.YAMLError):
            continue
        if not isinstance(data, dict):
            continue
        try:
            validate_merge_proposal(data)
        except ProposalError:
            continue
        out.append(data)
    return out


def project_path_for(bucket_dir: Path) -> str | None:
    """A project bucket's recorded absolute path (``meta.yaml``), for
    the Y-11 copyable ``host add`` command. ``None`` for non-project
    buckets or a bucket with no/unreadable ``meta.yaml``."""
    p = bucket_project_path(bucket_dir)
    return str(p) if p is not None else None


def read_registry() -> list[dict]:
    """The card-sections.yaml registry, resolved relative to the
    PACKAGE's own installed location (Y-2's third read root) — never via
    ``SELF_LEARN_HOME``. Reuses the CLI's own resolution function
    (:func:`self_learn.worker.package_skill_refs`) rather than
    re-deriving the path: both packages are collocated under the same
    product-repo ``plugins/self-learn/`` tree, so the CLI's own
    ``__file__``-relative math lands on the identical directory
    regardless of which package calls it."""
    path = sl_worker.package_skill_refs() / "card-sections.yaml"
    try:
        raw = pyyaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError:
        return []
    if not isinstance(raw, dict):
        return []
    out = []
    for key, spec in raw.items():
        if not isinstance(spec, dict):
            continue
        out.append(
            {
                "key": key,
                "label": spec.get("label", key),
                "order": spec.get("order", 10**9),
                "required": spec.get("required", "optional"),
            }
        )
    return sorted(out, key=lambda r: r["order"])


def sentinel_mtime() -> float | None:
    """Raw mtime of the autosync-pause sentinel (path owned by
    :mod:`self_learn.sentinel`, never re-pinned here). Liveness (TTL
    comparison) is a pure computation in ``models.py`` — this function
    does the one bit of I/O, nothing else."""
    try:
        return sl_sentinel.sentinel_path().stat().st_mtime
    except OSError:
        return None


# ---------------------------------------------------------------- watch


def watch_paths(home: Path) -> list[Path]:
    """09 §3: every bucket's ``pending/`` + ``proposals/`` dirs, plus
    ``events.jsonl`` (a wake-up signal only — never read for content
    here or anywhere in this module)."""
    paths: list[Path] = []
    for bucket in discover_buckets(home):
        paths.append(bucket.path / "pending")
        paths.append(bucket.path / "proposals")
    paths.append(home / "events.jsonl")
    return paths


def _scope_for_path(home: Path, path: Path) -> str:
    """Best-effort scope tag for a changed path — 'front' as the safe
    default (a client re-requesting Front on ambiguity is harmless;
    U3 owns the actual per-scope htmx-partial routing)."""
    try:
        parts = Path(path).relative_to(Path(home)).parts
    except ValueError:
        return "front"
    head = parts[0] if parts else None
    if head in ("skills", "projects") and len(parts) >= 2:
        return f"bucket:{parts[1]}"
    if head == "user":
        return "bucket:user"
    return "front"


@dataclass(frozen=True)
class RefreshEvent:
    scope: str


class RefreshHub:
    """Async pub/sub the SSE endpoint (U3) subscribes to. The verb
    runner (U4) publishes a forced refresh through :meth:`force_refresh`
    after every verb completes (09 §3: "Any verb completion forces a
    push").

    Also the ONE staleness clock for 09 §11 Y-19 item 1's next-record
    prefetch cache (:mod:`self_learn_ui.prefetch`): :attr:`generation`
    increments on every event this hub ever publishes — a watchfiles-
    detected file change (:func:`watch_ledger`) AND a verb completion
    (:meth:`force_refresh`, called after every verb regardless of scope
    or outcome) both already funnel through here, so gating the cache on
    this single counter costs nothing new and is GLOBAL by construction:
    a verb resolving one record bumps the SAME counter a completely
    unrelated record's warmed entry is stamped against, invalidating it
    too. This is deliberate, not merely convenient — 09 §2.3's surface-
    fill budget datum (Y-20/U17) means routing record X can change what
    a warm copy of record Y would have rendered (X's target surface's
    fill level), so per-record invalidation would be unsound; the
    coarse everything-invalidates-on-any-signal rule is the only
    correct one here, matching the CRITICAL staleness rule item 1 is
    built to."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue] = set()
        self._generation = 0

    @property
    def generation(self) -> int:
        return self._generation

    def subscribe(self) -> "asyncio.Queue[RefreshEvent]":
        q: asyncio.Queue = asyncio.Queue()
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: "asyncio.Queue[RefreshEvent]") -> None:
        self._subscribers.discard(q)

    @property
    def subscriber_count(self) -> int:
        """Y-14 idle-predicate leg (09 §3): connected SSE clients."""
        return len(self._subscribers)

    async def publish(self, event: RefreshEvent) -> None:
        self._generation += 1
        for q in list(self._subscribers):
            await q.put(event)

    def force_refresh(self, scope: str = "front") -> None:
        """Sync entry point (callable from non-async verb-runner code)."""
        self._generation += 1
        event = RefreshEvent(scope=scope)
        for q in list(self._subscribers):
            q.put_nowait(event)


async def watch_ledger(
    home: Path,
    hub: RefreshHub,
    *,
    stop_event: asyncio.Event | None = None,
    debounce_ms: int = DEBOUNCE_MS,
) -> None:
    """The 09 §3 refresh watcher. Returns immediately if nothing exists
    yet to watch (a brand-new ledger with no buckets) — the
    :data:`POLL_FALLBACK_SECONDS` client poll is the documented catch-up
    for that case AND for a bucket that appears after the watcher
    started (bucket-set re-discovery happens on the next Front request,
    per 09 §3 — this coroutine does not re-scan mid-run)."""
    paths = [p for p in watch_paths(home) if p.exists()]
    if not paths:
        return
    async for changes in watchfiles.awatch(
        *paths, debounce=debounce_ms, stop_event=stop_event
    ):
        scopes = {_scope_for_path(home, Path(p)) for _change, p in changes}
        for scope in scopes:
            await hub.publish(RefreshEvent(scope=scope))
