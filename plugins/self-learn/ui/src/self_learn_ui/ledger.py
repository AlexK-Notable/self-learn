"""ledger.py — the ONE I/O module for the self-learn UI (09 §3 / 10 §1
"Screen-state derivation" pin: no route handler reads ledger files
directly or shells the CLI directly — everything funnels through here).

Every read is gathered by the host service (S-207, `self_learn.reads`)
and asked of it; when it gives no usable answer the equivalent command
is started (``self-learn <cmd> --json`` for list/status/report/mine-
status/settings, ``self-learn read <name>`` for a lesson's page, its
bucket and the bucket list) — the CLI's own computed shapes, never
re-derived here. This module opens no lesson, proposal, diff or cluster
file (S-209); it turns the plain answers into small
read-only objects (:class:`RecordPage`, :class:`LessonView`,
:class:`RecordLocation`, :class:`Bucket`).

Every function here is a thin, individually-testable wrapper: CLI failures
come back as an explicit :class:`self_learn_ui.models.CliRead` with
``error`` set (never a silently-empty success), and lesson reads that
find nothing return ``None`` / ``[]`` rather than raising — a Detail page
for a record with no proposal yet is an ordinary state, not an error. A
lesson read that could not be made raises :class:`ReadFailed` instead,
so "could not read" is never mistaken for "not there".

Also owns the refresh watcher (09 §3 "Refresh" bullet): ``watchfiles``
over every bucket's ``pending/`` + ``proposals/`` dirs and
``events.jsonl``, 300 ms debounced, plus the forced-refresh hook the verb
runner (U4) calls after every verb completes.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml as pyyaml
import watchfiles

from self_learn import sentinel as sl_sentinel
from self_learn import worker as sl_worker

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
    "Bucket",
    "LessonEntry",
    "LessonView",
    "ReadFailed",
    "RecordLocation",
    "RecordPage",
    "RefreshEvent",
    "RefreshHub",
    "SalvageRecord",
    "commit_drift_dry_run",
    "discover_buckets",
    "BucketPage",
    "BucketQueue",
    "bucket_page",
    "find_bucket",
    "lesson",
    "lessons",
    "list_items",
    "locate_record",
    "mine_status",
    "record_page",
    "record_title",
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
    args: list[str], *, home: Path, env: dict[str, str] | None = None, stdin: str | None = None
) -> CliRead:
    """Run ``self-learn <args>``, ``SELF_LEARN_HOME`` pinned to *home*,
    with *stdin* as its standard input when given. Never raises: every
    failure mode (spawn error, timeout, non-zero exit, unparseable stdout)
    becomes ``CliRead(data=None, error=...)`` (task pin: CLI invocation
    failures are explicit model states)."""
    full_env = dict(env if env is not None else os.environ)
    full_env["SELF_LEARN_HOME"] = str(home)
    label = "self-learn " + " ".join(args)
    if os.name == "nt":
        return _windows_json(args, full_env=full_env, label=label, stdin=stdin)
    try:
        proc = subprocess.run(
            [_self_learn_bin(), *args],
            capture_output=True,
            text=True,
            env=full_env,
            timeout=_CLI_TIMEOUT_SECS,
            input=stdin,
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
                 timed_out: str, stdin: str | None = None) -> tuple[int | None, str, str]:
    """Windows: one read through ``procs.run_bounded`` (the child and every
    process it starts run in a job that is killed whole on the timeout; stdin
    is the null device unless *stdin* is given), resolved by the same rules as the verb runner
    (:func:`self_learn_ui.runner.resolve_self_learn_argv_prefix`), applied
    to the environment the child gets, so a read and a verb given the same
    environment run the same program. ``(None, "", reason)`` when it could
    not start or timed out."""
    from self_learn.primitives import procs

    from .runner import resolve_self_learn_argv_prefix

    try:
        proc = procs.run_bounded([*resolve_self_learn_argv_prefix(full_env), *args], timeout=timeout,
                                 env=full_env, binary=True,
                                 input=stdin.encode("utf-8") if stdin is not None else None)
    except subprocess.TimeoutExpired:
        return None, "", timed_out
    except (OSError, ValueError) as exc:  # ValueError: a refused SELF_LEARN_UI_CLI_BIN
        return None, "", f"{label} failed to start: {exc}"

    def text(data: bytes) -> str:
        return data.decode("utf-8", "replace").replace("\r\n", "\n")

    return proc.returncode, text(proc.stdout), text(proc.stderr)


def _windows_json(args: list[str], *, full_env: dict[str, str], label: str,
                  stdin: str | None = None) -> CliRead:
    """Windows: :func:`_invoke_json`'s outcome from :func:`_windows_cli`."""
    code, stdout, stderr = _windows_cli(
        args, full_env=full_env, timeout=_CLI_TIMEOUT_SECS, label=label,
        timed_out=f"{label} timed out after {_CLI_TIMEOUT_SECS}s", stdin=stdin)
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
    options: dict[str, Any] = {"include_deferred": include_deferred, "surface_fill": surface_fill}
    if record_id is not None:
        options["record_id"] = record_id
    if surface_fill_id is not None:
        options["surface_fill_id"] = surface_fill_id
    answer = _ask_host(home, env, "list", options, timeout=_CLI_TIMEOUT_SECS)
    if answer is not None:
        return CliRead(data=answer.data, error=answer.error)
    return _invoke_json(args, home=home, env=env)


def _asked(home: Path, env: dict[str, str] | None, read: str, args: dict | None,
           argv: list[str]) -> CliRead:
    """One of the plain JSON reads: the host service's answer when it
    gives one (:func:`_ask_host`), else the command *argv*."""
    answer = _ask_host(home, env, read, args, timeout=_CLI_TIMEOUT_SECS)
    if answer is not None:
        return CliRead(data=answer.data, error=answer.error)
    return _invoke_json(argv, home=home, env=env)


def status(home: Path, *, env: dict[str, str] | None = None) -> CliRead:
    return _asked(home, env, "status", None, ["status", "--json"])


def status_fast(home: Path, *, env: dict[str, str] | None = None) -> CliRead:
    # Both CLI paths succeed for an uninitialized git home, and fail for
    # missing/non-repo homes. Preserve the real CLI result in either case.
    return _asked(home, env, "status", {"fast": True}, ["status", "--json", "--fast"])


def report(home: Path, *, env: dict[str, str] | None = None) -> CliRead:
    """``self-learn report --json --no-flush``: the read-only form. Without
    ``--no-flush`` the command first files waiting usage events into the
    ledger, commits and pushes (about 2 s whenever events wait), and the
    commit made every page forget what it had read. The pages say how
    current the counts are (``telemetry_filing``). Filing what waits is
    the host service's work, done when it answers this read
    (`self_learn.reads`); with no service running the events are filed by
    the next command that changes the ledger, as they always were."""
    return _asked(home, env, "report", None, ["report", "--json", "--no-flush"])


def mine_status(home: Path, *, env: dict[str, str] | None = None) -> CliRead:
    return _asked(home, env, "mine-status", None, ["mine", "status", "--json"])


def settings(home: Path, *, env: dict[str, str] | None = None) -> CliRead:
    """U-settings Phase 2 (the settings page): every registry entry's
    resolved value/source/tier, verbatim from ``self-learn config get
    --json`` -- the CLI's own computed shape (09 §3's rule for this
    module: never re-derived here). ``data`` is a list of row dicts
    (``settings.setting_row``'s shape); a failed read comes back as
    ``CliRead(data=None, error=...)``, same as every other read here.
    Asked of the host service, the rows are the settings as the service's
    own environment gives them: it is the service that runs the jobs."""
    return _asked(home, env, "config", None, ["config", "get", "--json"])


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


def _ask_host(home: Path, env: dict[str, str] | None, read: str, args: dict | None = None, *,
              timeout: float) -> Any:
    """Ask the host service for *read* (S-207; `self_learn.reads`), or
    ``None`` when the command must be started instead.

    This server shows what the ledger holds; it does not gather it. A
    read it needs is gathered by the host service, which is already
    running with the code loaded, and which answers with the value the
    command would print. Nobody listening (the service is stopped, is
    restarting on new code, or has ``serve.reads`` off), a service that
    serves another ledger, or one that does not know the read: the
    command is started, as it always was.

    Not asked at all when the command would be run differently from the
    plain one: an environment was passed in, or a CLI override names a
    specific program to run (:data:`runner.SELF_LEARN_BIN_ENV`), which is
    then obeyed. Never on Windows, where the service does not listen."""
    if os.name == "nt" or env is not None or os.environ.get(SELF_LEARN_BIN_ENV):
        return None
    try:
        from self_learn import reads_wire

        return reads_wire.ask(home, read, args, timeout=timeout)
    except Exception:  # noqa: BLE001 - whatever is wrong with asking, the command still works
        return None


def attention(home: Path, *, env: dict[str, str] | None = None) -> CliRead:
    """``self-learn attention --json`` (contract §4.1). Exit 1 still prints
    the document (``state: broken``, ``error`` set): that is DATA here, not
    a failed read, so the page can show the reader's own error text. Only a
    spawn failure, a timeout or unparsable output is a ``CliRead`` error.

    The host service is asked first (:func:`_ask_host`); its answer is
    the same document."""
    answer = _ask_host(home, env, "attention", timeout=_ATTENTION_TIMEOUT_SECS)
    if answer is not None:
        if answer.error is not None:
            return CliRead(data=None, error=answer.error)
        if not isinstance(answer.data, dict):
            return CliRead(data=None, error="self-learn attention --json printed no object")
        return CliRead(data=answer.data, error=None)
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
    """``self-learn attention packet <id> --json`` (contract §4.3). Always
    the command, unlike :func:`attention`: a packet's evidence can sweep
    every transcript on the machine, which must stay killable after
    ``_ATTENTION_TIMEOUT_SECS`` and must give its memory back when it
    ends, so neither this server nor the host service does it in its own
    process."""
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


# ------------------------------------------------------ lessons and buckets
#
# S-209: what a lesson's page shows is gathered by the host
# service (`self_learn.record_page`, the `locate`, `record`, `lessons`,
# `bucket` and `buckets` reads); this server asks for it (`_ask_host`) and,
# when there is no usable answer, starts `self-learn read <name> --args
# <json>`, which prints the same answer. It opens no lesson, proposal,
# diff or cluster file itself. What comes back is plain data; the small
# read-only objects below give it the attribute names the pages already
# use.


class ReadFailed(RuntimeError):
    """A read that neither the host service nor the command could make
    (the command failed to start, timed out, or refused, or its answer
    was not the shape asked for). Every lesson read below raises it
    rather than answer "no such lesson" or "nothing there": a page may
    then say it could not read the ledger, and an action refuses instead
    of going ahead on a guess."""


#: Arguments longer than this go to ``self-learn read`` on its standard
#: input (``--args -``) instead of its command line: a list of lesson ids
#: can outgrow a command line (Windows caps one at 32,767 characters).
_ARGS_ON_STDIN_OVER = 8000


def _read(home: Path, read: str, args: dict | None = None) -> CliRead:
    """One of the lesson reads: the host service's answer, else
    ``self-learn read <read> --args <json>`` (``--args -`` with the JSON
    on standard input when it is long)."""
    plain_args = dict(args or {})
    answer = _ask_host(home, None, read, plain_args, timeout=_CLI_TIMEOUT_SECS)
    if answer is not None:
        return CliRead(data=answer.data, error=answer.error)
    text = json.dumps(plain_args, ensure_ascii=False)
    if len(text) > _ARGS_ON_STDIN_OVER:
        return _invoke_json(["read", read, "--args", "-"], home=home, stdin=text)
    return _invoke_json(["read", read, "--args", text], home=home)


def _answer(home: Path, read: str, args: dict, what: str) -> object:
    """:func:`_read`'s value, or :class:`ReadFailed` naming *what* when
    the read could not be made."""
    found = _read(home, read, args)
    if not found.ok:
        raise ReadFailed(found.error or f"{what} could not be read")
    return found.data


@dataclass(frozen=True)
class RecordLocation:
    """Where one record's file lives, resolved across every bucket."""

    path: Path
    bucket_dir: Path
    bucket_name: str
    scope: str
    resolved: bool

    @classmethod
    def from_plain(cls, data: object) -> "RecordLocation | None":
        if not isinstance(data, dict):
            return None
        try:
            return cls(
                path=Path(data["path"]),
                bucket_dir=Path(data["bucket_dir"]),
                bucket_name=str(data["bucket_name"]),
                scope=str(data["scope"]),
                resolved=bool(data["resolved"]),
            )
        except (KeyError, TypeError):
            return None


class LessonView:
    """A lesson's fields as the host service read them (`record_page.
    fields`): the same names as the CLI's own record object, read-only.
    The mutable ones (lists, mappings) come back as copies, so a page can
    never change what another page reads."""

    __slots__ = ("_fields",)

    def __init__(self, fields: dict) -> None:
        self._fields = dict(fields)

    def _get(self, name: str, default: Any = None) -> Any:
        return self._fields.get(name, default)

    def _copy(self, name: str) -> Any:
        return copy.deepcopy(self._fields.get(name))

    def _many(self, name: str) -> tuple:
        return tuple(copy.deepcopy(v) for v in self._fields.get(name) or ())

    def __repr__(self) -> str:
        return f"LessonView(id={self.id!r}, status={self.status!r})"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, LessonView) and other._fields == self._fields

    __hash__ = None  # type: ignore[assignment]

    @property
    def id(self) -> str:
        return self._get("id")

    @property
    def type(self) -> str:
        return self._get("type")

    @property
    def scope(self) -> str:
        return self._get("scope")

    @property
    def kind(self) -> str | None:
        return self._get("kind")

    @property
    def source(self) -> str:
        return self._get("source")

    @property
    def status(self) -> str:
        return self._get("status")

    @property
    def created_at(self) -> str | None:
        return self._get("created_at")

    @property
    def sightings(self) -> int:
        return self._get("sightings", 1)

    @property
    def evidence(self) -> tuple:
        return self._many("evidence")

    @property
    def routing(self) -> dict | None:
        return self._copy("routing")

    @property
    def verified(self) -> bool | None:
        return self._get("verified")

    @property
    def verified_how(self) -> str | None:
        return self._get("verified_how")

    @property
    def incident_cost(self) -> str | None:
        return self._get("incident_cost")

    @property
    def generality(self) -> str | None:
        return self._get("generality")

    @property
    def env(self) -> dict | None:
        return self._copy("env")

    @property
    def premises(self) -> list | None:
        return self._copy("premises")

    @property
    def follow_up(self) -> dict | None:
        return self._copy("follow_up")

    @property
    def follow_up_done(self) -> dict | None:
        return self._copy("follow_up_done")

    @property
    def recurrences(self) -> tuple:
        return self._many("recurrences")

    @property
    def dismissed_suspects(self) -> tuple:
        return self._many("dismissed_suspects")

    @property
    def history(self) -> tuple:
        return self._many("history")

    @property
    def notes(self) -> tuple:
        return self._many("notes")

    @property
    def last_confirmed(self) -> str | None:
        return self._get("last_confirmed")

    @property
    def contradicts(self) -> tuple:
        return self._many("contradicts")

    @property
    def supersedes(self) -> str | None:
        return self._get("supersedes")

    @property
    def superseded_by(self) -> str | None:
        return self._get("superseded_by")

    @property
    def resolution_note(self) -> str | None:
        return self._get("resolution_note")

    @property
    def resolution_by(self) -> str | None:
        return self._get("resolution_by")

    @property
    def redacted(self) -> bool:
        return self._get("redacted") is True

    @property
    def deferred_until(self) -> str | None:
        return self._get("deferred_until")

    @property
    def deferred_count(self) -> int | None:
        return self._get("deferred_count")

    @property
    def substance_frozen(self) -> bool:
        return bool(self._get("substance_frozen"))

    @property
    def body(self) -> str:
        return self._get("body") or ""

    @property
    def title(self) -> str:
        """The first line of the lesson's Trigger (behavior) or Fact
        (knowledge) section, ``""`` when it has none: the CLI's own
        ``record_title``, worked out where the lesson was read."""
        return self._get("title") or ""


def _lesson(data: object) -> LessonView | None:
    return LessonView(data) if isinstance(data, dict) else None


@dataclass(frozen=True)
class SalvageRecord:
    """Best-effort salvage of an unreadable/unparseable record file for the
    09 §5 degraded Detail view. Pinned salvage layers: ``record_id`` and
    ``path`` ALWAYS; ``frontmatter`` fields ONLY when the frontmatter block
    parses to a mapping; ``raw_body`` = the body text verbatim (best-effort
    on undecodable bytes); NEVER section-parsed decision content. Made by
    the host service (`record_page.salvage`), which never fails to give
    one."""

    record_id: str
    path: Path
    frontmatter: dict | None
    raw_body: str | None

    @classmethod
    def from_plain(cls, data: dict, record_id: str, path: Path) -> "SalvageRecord":
        frontmatter = data.get("frontmatter")
        raw_body = data.get("raw_body")
        return cls(
            record_id=str(data.get("record_id") or record_id),
            path=Path(data["path"]) if isinstance(data.get("path"), str) else path,
            frontmatter=frontmatter if isinstance(frontmatter, dict) else None,
            raw_body=raw_body if isinstance(raw_body, str) else None,
        )


@dataclass(frozen=True)
class RecordPage:
    """Everything one lesson's page shows, from ONE read (the host
    service's ``record``). ``record`` is ``None`` exactly when the lesson's
    file could not be read, and ``salvage`` then says what can be shown;
    the proposal parts and the queue are read only for a lesson that
    reads. ``queue`` is what ``list --json --include-deferred
    --surface-fill-id <id>`` gave the page before: the rows, or that
    command's error."""

    location: RecordLocation
    place: dict | None
    record: LessonView | None
    salvage: SalvageRecord | None
    proposal: dict | None = None
    proposal_error: str | None = None
    proposal_text: str | None = None
    diff_text: str | None = None
    project_path: str | None = None
    queue: CliRead | None = None
    #: The next waiting lesson in this lesson's own ``(scope, name)``
    #: bucket, which the page gets ready in the background; ``None`` when
    #: there is none or the queue was not read.
    next_id: str | None = None


def _text_or_none(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _queue_read(data: object) -> CliRead | None:
    if not isinstance(data, dict):
        return None
    if "rows" in data:
        return CliRead(data=data["rows"], error=None)
    error = data.get("error")
    return CliRead(data=None, error=error if isinstance(error, str) and error else "the lesson list could not be read")


def record_page(home: Path, record_id: str, *, queue: bool = True) -> RecordPage | None:
    """One lesson's whole page, or ``None`` when no bucket holds it. A read
    that could not be made at all raises :class:`ReadFailed`: there is no
    page to show without it, and "not found" would be a wrong answer.

    ``queue=False`` leaves out the queue rows (the Iterate pane's first
    message needs the lesson, not the queue)."""
    args: dict[str, Any] = {"record_id": record_id}
    if not queue:
        args["queue"] = False
    data = _answer(home, "record", args, f"the {record_id} page")
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ReadFailed(f"the {record_id} page read gave {type(data).__name__}, expected an object")
    location = RecordLocation.from_plain(data.get("location"))
    if location is None:
        raise ReadFailed(f"the {record_id} page read gave no location")
    salvage = data.get("salvage")
    proposal = data.get("proposal")
    queue_data = data.get("queue")
    return RecordPage(
        location=location,
        place=data.get("place") if isinstance(data.get("place"), dict) else None,
        record=_lesson(data.get("record")),
        salvage=(SalvageRecord.from_plain(salvage, record_id, location.path)
                 if isinstance(salvage, dict) else None),
        proposal=proposal if isinstance(proposal, dict) else None,
        proposal_error=data.get("proposal_error"),
        proposal_text=data.get("proposal_text"),
        diff_text=data.get("diff"),
        project_path=_text_or_none(data.get("project_path")),
        queue=_queue_read(queue_data),
        next_id=_text_or_none(queue_data.get("next_id")) if isinstance(queue_data, dict) else None,
    )


def locate_record(home: Path, record_id: str) -> RecordLocation | None:
    """Where lesson *record_id* lives, or ``None`` when no bucket holds it
    (or the id is not a lesson id). A read that could not be made raises
    :class:`ReadFailed`: "not there" would be a guess."""
    data = _answer(home, "locate", {"record_id": record_id}, f"where {record_id} lives")
    if data is None:
        return None
    found = RecordLocation.from_plain(data)
    if found is None:
        raise ReadFailed(f"the read of where {record_id} lives gave no location")
    return found


@dataclass(frozen=True)
class LessonEntry:
    """One lesson in a :func:`lessons` answer: where it lives, and what
    was asked for besides (``record`` is ``None`` when it was not asked
    for or the file does not read). With ``next_in``: ``next_id``, the
    next lesson to review in its bucket (``None`` when none waits), or
    ``queue_error`` when the queue could not be read."""

    location: RecordLocation
    record: LessonView | None = None
    proposal: dict | None = None
    proposal_error: str | None = None
    next_id: str | None = None
    queue_error: str | None = None


def _entries(data: object, what: str) -> dict[str, LessonEntry | None]:
    if not isinstance(data, dict):
        raise ReadFailed(f"{what} gave {type(data).__name__}, expected an object")
    out: dict[str, LessonEntry | None] = {}
    for record_id, entry in data.items():
        if entry is None:
            out[record_id] = None
            continue
        location = RecordLocation.from_plain(entry.get("location")) if isinstance(entry, dict) else None
        if location is None or not isinstance(entry, dict):
            raise ReadFailed(f"{what} gave no location for {record_id}")
        proposal = entry.get("proposal")
        out[record_id] = LessonEntry(
            location=location,
            record=_lesson(entry.get("record")),
            proposal=proposal if isinstance(proposal, dict) else None,
            proposal_error=entry.get("proposal_error"),
            next_id=_text_or_none(entry.get("next_id")),
            queue_error=_text_or_none(entry.get("queue_error")),
        )
    return out


def lessons(home: Path, record_ids: list[str], *, records: bool = False,
            proposals: bool = False, next_in: bool = False) -> dict[str, LessonEntry | None]:
    """Many lessons in ONE read, for pages that list them and for an
    action on one lesson: each id maps to ``None`` when no bucket holds
    it. A read that could not be made raises :class:`ReadFailed` (a page
    that only lists may catch it and say so; an action refuses). No read
    at all for no ids."""
    ids = [i for i in dict.fromkeys(record_ids) if isinstance(i, str)]
    if not ids:
        return {}
    args: dict[str, Any] = {"record_ids": ids, "records": records, "proposals": proposals}
    if next_in:
        args["next"] = True
    return _entries(_answer(home, "lessons", args, "the lessons"), "the lessons read")


def lesson(home: Path, record_id: str, *, records: bool = False, proposals: bool = False,
           next_in: bool = False) -> LessonEntry | None:
    """:func:`lessons` for one lesson: ``None`` when no bucket holds it,
    :class:`ReadFailed` when the read could not be made."""
    return lessons(home, [record_id], records=records, proposals=proposals,
                   next_in=next_in).get(record_id)


@dataclass(frozen=True)
class Bucket:
    """One ledger bucket: its folder, scope and name, the project folder
    its ``meta.yaml`` records (``None`` for a bucket with none), its plain
    name and folder for the pages (``place``, ``None`` when it could not
    be worked out), and, from :func:`find_bucket` only, its valid merge
    clusters."""

    path: Path
    scope: str
    name: str
    project_path: str | None = None
    place: dict | None = None
    clusters: tuple[dict, ...] = ()

    @classmethod
    def from_plain(cls, data: object) -> "Bucket | None":
        if not isinstance(data, dict):
            return None
        try:
            clusters = data.get("clusters") or ()
            place = data.get("place")
            project_path = data.get("project_path")
            return cls(
                path=Path(data["path"]),
                scope=str(data["scope"]),
                name=str(data["name"]),
                project_path=project_path if isinstance(project_path, str) else None,
                place=place if isinstance(place, dict) else None,
                clusters=tuple(c for c in clusters if isinstance(c, dict)),
            )
        except (KeyError, TypeError):
            return None


def discover_buckets(home: Path) -> list[Bucket]:
    """Every bucket (skills, then projects, then the user bucket), as the
    host service finds them; :class:`ReadFailed` when the read could not
    be made."""
    data = _answer(home, "buckets", {}, "the buckets")
    if not isinstance(data, list):
        raise ReadFailed(f"the buckets read gave {type(data).__name__}, expected a list")
    return [b for b in (Bucket.from_plain(row) for row in data) if b is not None]


def _bucket(data: object, scope: str, name: str) -> Bucket | None:
    if data is None:
        return None
    found = Bucket.from_plain(data)
    if found is None:
        raise ReadFailed(f"the read of bucket {scope}/{name} gave no bucket")
    return found


def find_bucket(home: Path, scope: str, name: str, *, clusters: bool = True) -> Bucket | None:
    """The bucket named by ``(scope, name)``, with its merge clusters
    unless *clusters* is false, or ``None`` when there is no such bucket;
    :class:`ReadFailed` when the read could not be made. A bucket is named
    by both: a skill may be called ``user``."""
    args: dict[str, Any] = {"scope": scope, "name": name}
    if not clusters:
        args["clusters"] = False
    return _bucket(_answer(home, "bucket", args, f"bucket {scope}/{name}"), scope, name)


@dataclass(frozen=True)
class BucketQueue:
    """What a bucket's page lists, from the same read as the bucket
    (:func:`bucket_page`). ``rows`` is ``list --json --include-deferred``
    cut to rows whose bucket has this name (or that command's error);
    ``members`` the ids among them that live in THIS ``(scope, name)``
    bucket; ``proposals`` the proposal of each member whose row says it
    has one (``None`` when its file does not parse)."""

    rows: CliRead
    members: tuple[str, ...] = ()
    proposals: dict[str, dict | None] = field(default_factory=dict)


@dataclass(frozen=True)
class BucketPage:
    bucket: Bucket
    queue: BucketQueue | None = None
    #: With *lesson_ids*: those lessons and their records (``None`` for
    #: one no bucket holds).
    lessons: dict[str, LessonEntry | None] = field(default_factory=dict)


def _bucket_queue(data: object) -> BucketQueue | None:
    if not isinstance(data, dict):
        return None
    if "rows" not in data:
        error = _text_or_none(data.get("error")) or "the lesson list could not be read"
        return BucketQueue(rows=CliRead(data=None, error=error))
    rows = data.get("rows")
    members = data.get("members")
    found = data.get("proposals")
    return BucketQueue(
        rows=CliRead(data=rows if isinstance(rows, list) else [], error=None),
        members=tuple(m for m in members if isinstance(m, str)) if isinstance(members, list) else (),
        proposals={str(k): (v if isinstance(v, dict) else None) for k, v in found.items()}
        if isinstance(found, dict) else {},
    )


def bucket_page(home: Path, scope: str, name: str, *, clusters: bool = True, queue: bool = False,
                lesson_ids: list[str] | None = None) -> BucketPage | None:
    """One bucket and, in the same read, what its page needs: its merge
    clusters (unless *clusters* is false), with *queue* the rows it lists
    (:class:`BucketQueue`), with *lesson_ids* those lessons and their
    records. ``None`` when there is no such bucket; :class:`ReadFailed`
    when the read could not be made."""
    args: dict[str, Any] = {"scope": scope, "name": name}
    if not clusters:
        args["clusters"] = False
    if queue:
        args["queue"] = True
    ids = [i for i in dict.fromkeys(lesson_ids or ()) if isinstance(i, str)]
    if lesson_ids is not None:
        args["lesson_ids"] = ids
    data = _answer(home, "bucket", args, f"bucket {scope}/{name}")
    found = _bucket(data, scope, name)
    if found is None:
        return None
    assert isinstance(data, dict)
    return BucketPage(
        bucket=found,
        queue=_bucket_queue(data.get("queue")) if queue else None,
        lessons=_entries(data.get("lessons"), "the bucket read's lessons") if lesson_ids is not None else {},
    )


def record_title(record: Any) -> str:
    """A lesson's title as the host service worked it out (the CLI's own
    ``record_title``: the first line of its Trigger or Fact section),
    never derived a second time here."""
    return getattr(record, "title", "") or ""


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
    try:
        buckets = discover_buckets(home)
    except ReadFailed:
        buckets = []  # the ledger's own event log still wakes the pages
    for bucket in buckets:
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
    # The bucket list is a read (it may start a command): off the loop.
    paths = [p for p in await asyncio.to_thread(watch_paths, home) if p.exists()]
    if not paths:
        return
    async for changes in watchfiles.awatch(
        *paths, debounce=debounce_ms, stop_event=stop_event
    ):
        scopes = {_scope_for_path(home, Path(p)) for _change, p in changes}
        for scope in scopes:
            await hub.publish(RefreshEvent(scope=scope))
