"""The Windows half of the inbox's attention verbs (``attention``,
``attention_answers``, ``attention_packet``).

Imported only from ``os.name == "nt"`` branches of those modules, and run
as ``python -m self_learn.attention_windows hold <spec>`` for the session
holder below; a Linux process never imports it. What each Linux construct
becomes here:

- The list view's ``systemctl --user is-active self-learn-host.service``
  becomes ``supervisor.status(supervisor.host_name(home))`` (Task
  Scheduler), asked, as on Linux, only when the host's heartbeat is stale.
  ``stopped`` and ``failed`` make the ``broken.host`` item; ``running``,
  ``missing`` (no task registered for this ledger, the Windows form of a
  unit that was never linked) and ``unknown`` (Task Scheduler did not
  answer in time) make none, as an unlinked unit or an unanswered
  ``systemctl`` does on Linux. The whole probe (the heartbeat read, the
  task-name lookup, which resolves the ledger's folder, and the status
  query) runs inside one bound, :data:`HOST_PROBE_SECS`, on one worker
  thread; while an earlier probe or Task Scheduler query in this process is
  still unanswered no new one starts, so repeated polls never pile threads
  up. A heartbeat time that is not a finite, representable number reads as
  a missing heartbeat. Nothing here raises into the list.
- ``attention fix``'s ``systemctl --user reset-failed`` then ``restart``
  becomes ``supervisor.restart`` of the same task, after a status read that
  refuses, saying how to register one, when no task is registered, and
  refuses with the lookup's own diagnostic when the task's name could not
  be found out.
- ``attention run``'s ``systemd-run --user --unit=self-learn-run-<12 hex>``
  of a terminal running ``claude`` becomes a **session holder**: a small
  self-learn process in a visible console (a Windows Terminal tab through
  ``wt.exe``, or a console of its own through ``CREATE_NEW_CONSOLE``).
  Windows Terminal starts the tab's program itself (``wt.exe`` exits at once
  and may hand the tab to a Windows Terminal that is already running), so
  the job is made inside the tab by the holder, Claude Code's parent, and
  not by the command that ran ``wt.exe``. The launch is a two-phase
  handshake through files named for one attempt's full uuid:

  1. ``attention run`` takes this ledger's lock for the item (the locks
     facade, ``<cache>/attention/runs/<id>.lock``), asks whether a session
     is already open (a check that cannot be answered refuses the launch),
     writes the attempt's launch description and opens the terminal.
  2. The holder creates the named kill-on-close job, joins it, and writes
     its first report: the job's name, its own identity (PID, full image
     path, creation time) and its Windows session number. Then it waits,
     bounded, for the attempt's ``go`` file. No ``go`` within the bound, a
     ``cancel`` file, or the launch description gone: it exits without
     starting anything, and its job ends with it.
  3. ``attention run`` checks the first report (its job is the name this
     attempt issued, the holder it names is running and is inside that
     job), writes the run record, still under the lock, and only then
     writes ``go``.
  4. The holder starts the installed ``claude.exe`` in its console (so
     Claude Code and everything it starts are in the job from their first
     instruction, and the run record exists before Claude Code could claim
     anything) and writes its second report, the session's identity, which
     the run record then gains.

  A report that is late or wrong is answered with ``cancel``; nothing is
  ever ended by its name. Every failure after the holder has joined its
  job is written into the report of that phase; when even the report
  cannot be written, the holder's exit status says what failed, and
  ``attention run`` reads it from the holder it identified (or from the
  console it started). The launch files are removed once the attempt is
  recorded or abandoned. The holder holds the job's only handle: when the
  tab or window is closed, or the holder ends, the system closes the
  handle and the job ends what is left, as systemd stops what is left of a
  transient unit whose main process exited.
- The run record (``<cache>/attention/runs/<id>.json``) keeps the Linux
  ``unit`` and ``at`` and adds the job's name (the launch's generation),
  the holder's and Claude Code's identities, the ledger's canonical folder
  and the Windows session number.
- ``attention claim``'s ``/proc/self/cgroup`` read becomes: is this process
  in the job the item's run record names (``IsProcessInJob``, true for a
  process in that job or in a job nested inside it), that record being
  this ledger's and this sign-in session's? The claim records that job's
  name. A process that the holder's ``SELF_LEARN_RUN_JOB`` names as part
  of a launch of this item, but that the run record does not cover, is
  refused instead of claiming with no unit.
- ``attention stop``'s ``systemctl --user stop`` becomes terminating that
  job, bounded, and seeing it empty and the recorded processes gone. It
  acts only when the claim and the run record name the same job, under the
  item's lock, and it clears only that claim. A job is acted on only
  through a handle opened by its recorded name after the recorded holder,
  opened and checked against its saved identity, is seen inside it (the
  session's identity, once recorded, is further evidence the stop waits
  on); nothing is ever ended by a bare PID. A recorded job that no longer
  exists or is empty is a closed terminal (the Linux "no longer active"),
  and so is a record whose holder predates this boot once its job has been
  looked at and the holder is not in it.

**Trust boundary.** Processes running as the same Windows user with write
access to this user's cache are trusted, exactly as on Linux, where the
run record and the claim live in the same cache and the same user's
manager could be asked to stop any unit: nothing here authenticates a
cache file against such a process. What is in scope is accident: a record
copied from another ledger or another machine, another ledger's session of
the same item, another sign-in session of the same user, two launches of
one item overlapping, and the reuse of job names and process numbers. A
record for another ledger, or from another Windows sign-in session, is
never acted on: ``stop`` and ``claim`` refuse it and clear nothing, and
``run`` will not start over a session it cannot see to be closed. Jobs live
in this sign-in session's own namespace (``Local\\``); ``Global\\`` would
widen who can create a name first.

**Containment.** The job allows no breakaway, so every process that
inherits its membership stays in it: Claude Code, its tool commands, and
what they start, nested jobs included (a unit's cgroup is just as closed).
Work that a system service starts on request, such as a Task Scheduler
task or a WMI-created process, is started by that service, never inherits
the job, and is outside this containment; a stop does not reach it.
"""

from __future__ import annotations

import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence, cast

#: The kernel namespace of the run jobs: this sign-in session's own.
JOB_NAMESPACE = "Local\\"
#: The variable the holder sets for Claude Code: the job it runs in.
RUN_JOB_ENV = "SELF_LEARN_RUN_JOB"
#: How long one terminal attempt may take to show its holder's first report.
READY_SECS = 15.0
#: How long the holder waits, after its first report, for its ``go``.
GO_SECS = 20.0
#: How long `attention run` waits, after ``go``, for the second report.
SECOND_SECS = 15.0
#: How often reports, ``go`` and a job's emptiness are looked at.
POLL_SECS = 0.05
#: The bound of `attention stop` on the job (the Linux STOP_TIMEOUT_SECS).
STOP_SECS = 10.0
#: How long `attention stop` waits for the item's lock (a launch holds it).
STOP_LOCK_SECS = 5.0
#: The exit status `attention stop` gives every process in the job.
STOPPED_EXIT = 0
#: The list view's bound on one Task Scheduler status read. Linux gives
#: `systemctl is-active` one second; a Task Scheduler query is a COM call
#: that can take longer on a cold machine, and a late answer is `unknown`.
STATUS_TIMEOUT_SECS = 2.0
#: The bound on the whole host probe: heartbeat read, name lookup, status.
HOST_PROBE_SECS = 4.0
#: Where `attention fix` points when no host task is registered.
REGISTER_HINT = "self-learn-install --register-host"
#: The packet's words for the "Restart self-learn" option on Windows.
FIX_DOES = "restarts self-learn's host task (Task Scheduler ends it, then starts it again)"

#: The holder's exit statuses when it has no report to say it in.
HOLD_BAD_SPEC = 64
HOLD_JOB_FAILED = 70
HOLD_FAILED = 71
HOLD_EXISTS = 73
HOLD_FIRST_UNWRITTEN = 74
HOLD_NO_GO = 75
HOLD_CANCELLED = 76
HOLD_START_FAILED = 77
HOLD_SECOND_UNWRITTEN = 78
HOLD_UNIDENTIFIED = 79
_HOLD_EXITS = {
    HOLD_BAD_SPEC: "the session holder could not use its launch description",
    HOLD_JOB_FAILED: "the session holder could not make or join the session's job",
    HOLD_FAILED: "the session holder failed",
    HOLD_EXISTS: "a job of the attempt's name already existed, so the holder did not join it",
    HOLD_FIRST_UNWRITTEN: "the session holder could not write its first report",
    HOLD_NO_GO: "the session holder was not told to go in time and started nothing",
    HOLD_CANCELLED: "the attempt was cancelled before anything started",
    HOLD_START_FAILED: "the program did not start",
    HOLD_SECOND_UNWRITTEN: "the session holder could not write its second report, so it ended the session",
    HOLD_UNIDENTIFIED: "the session holder could not identify the session",
}

FILE_ATTRIBUTE_REPARSE_POINT = 0x400
IO_REPARSE_TAG_APPEXECLINK = 0x8000001B
ERROR_FILE_NOT_FOUND = 2
ERROR_ACCESS_DENIED = 5
ERROR_INVALID_PARAMETER = 87
ERROR_ALREADY_EXISTS = 183
JOB_OBJECT_ASSIGN_PROCESS = 0x0001
JOB_OBJECT_SET_ATTRIBUTES = 0x0002
JOB_OBJECT_QUERY = 0x0004
JOB_OBJECT_TERMINATE = 0x0008
SYNCHRONIZE = 0x00100000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
CREATE_NEW_CONSOLE = 0x00000010
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
_DWORD_MAX = 0xFFFFFFFF


class SessionError(Exception):
    """A Windows step refused; the message is the page's sentence."""


@contextmanager
def _os_errors() -> Iterator[None]:
    """pywin32's errors as ``OSError`` with ``winerror`` set, the original
    chained."""
    import pywintypes

    try:
        yield
    except pywintypes.error as exc:
        raise OSError(None, str(exc.strerror), None, exc.winerror) from exc


# ------------------------------------------------------------ the host

#: The names of the threads a host probe can leave behind unanswered.
_PROBE_THREAD = "self-learn-host-probe"
_QUERY_THREAD = "task-scheduler-query"


def _bounded(fn: Callable[[], Any], budget: float) -> tuple[bool, Any]:
    """``(True, fn())`` within *budget* seconds, else ``(False, why)``. One
    worker thread; none is started while an earlier probe (or the Task
    Scheduler query one leaves behind) in this process is still running."""
    if any(t.is_alive() and t.name in (_PROBE_THREAD, _QUERY_THREAD) for t in threading.enumerate()):
        return False, "an earlier host check in this process has not answered yet"
    box: list[tuple[bool, Any]] = []

    def run() -> None:
        try:
            box.append((True, fn()))
        except BaseException as exc:  # noqa: BLE001 -- reported, never raised
            box.append((False, f"{type(exc).__name__}: {exc}"))

    worker = threading.Thread(target=run, name=_PROBE_THREAD, daemon=True)
    worker.start()
    worker.join(max(0.0, budget))
    if not box:
        return False, f"no answer within {budget:g} s"
    return box[0]


def _unknown(why: str) -> Any:
    from .primitives import supervisor

    return supervisor.ServiceStatus("unknown", why, None)


def _name_and_status(home: Path) -> tuple[str | None, Any]:
    """Unbounded: the task's name (``None`` when it cannot be found out)
    and its status. Never raises."""
    from .primitives import supervisor

    try:
        name = supervisor.host_name(home)
    except Exception as exc:  # noqa: BLE001 -- the list view never fails on the host check
        return None, _unknown(f"the task's name could not be found out: {type(exc).__name__}: {exc}")
    try:
        return name, supervisor.status(name, timeout=STATUS_TIMEOUT_SECS)
    except Exception as exc:  # noqa: BLE001
        return name, _unknown(f"{type(exc).__name__}: {exc}")


def host_status(home: Path) -> tuple[str | None, Any]:
    """``(task name or None, ServiceStatus)`` of this ledger's host task,
    within :data:`HOST_PROBE_SECS`. Never raises: a lookup that fails or
    does not answer is ``unknown`` with the reason (and no name when the
    name itself was not found out)."""
    done, value = _bounded(lambda: _name_and_status(home), HOST_PROBE_SECS)
    return value if done else (None, _unknown(str(value)))


#: The task's label in a sentence when its name could not be found out.
_UNNAMED = "the self-learn host task"
#: What the owner is told about each state that makes the item.
_STATE_WORDS = {"stopped": "not running", "failed": "stopped after a failure"}


def _heartbeat_ts(cache: Path) -> float | None:
    """The heartbeat's time when it is a finite number a date can be made
    from; ``None`` (missing) for anything else."""
    from datetime import datetime, timezone

    from . import serve

    ts = (serve.read_heartbeat(cache) or {}).get("ts")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        return None
    try:
        value = float(ts)
        if not math.isfinite(value):
            return None
        datetime.fromtimestamp(value, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    return value


def broken_host_items(home: Path, ctx: Any) -> list[dict]:
    """``broken.host`` on Windows: the heartbeat stale past the bound (or
    missing) while the task is ``stopped`` or ``failed``. ``running``,
    ``missing`` and ``unknown`` make no item, nor does a probe that did not
    answer within :data:`HOST_PROBE_SECS` (module docstring)."""
    from datetime import datetime, timezone

    from . import attention

    def look() -> tuple[float | None, float | None, str | None, Any]:
        ts = _heartbeat_ts(ctx.cache)
        age = None if ts is None else time.time() - ts
        if age is not None and age <= attention.HEARTBEAT_BROKEN_SECS:
            return ts, age, None, None
        name, status = _name_and_status(home)
        return ts, age, name, status

    done, value = _bounded(look, HOST_PROBE_SECS)
    if not done:
        return []
    ts, age, name, status = value
    if status is None or status.state not in _STATE_WORDS:
        return []
    start = "never" if ts is None else attention._iso(datetime.fromtimestamp(ts, tz=timezone.utc))  # noqa: SLF001
    return [attention._new_item(  # noqa: SLF001
        "broken.host", f"host@{start}",
        title="self-learn's host service has stopped",
        since=None if start == "never" else start,
        meanwhile="No nightly job runs until it is back; nothing is lost.",
        why=f"the Task Scheduler task {name or _UNNAMED} is {_STATE_WORDS[status.state]} and its heartbeat is "
        + ("missing" if age is None else f"{int(age // 60)} minutes old"),
        facts=[{"label": "heartbeat age (s)", "value": None if age is None else int(age)},
               {"label": "task state", "value": status.raw},
               {"label": "last result", "value": status.last_result}],
    )]


def fix(home: Path) -> str:
    """``attention fix`` on Windows: restart this ledger's host task through
    the supervisor (its own bound). The result reads as on Linux."""
    from .primitives import supervisor

    name, status = host_status(home)
    if name is None:
        raise SessionError(f"{_UNNAMED} could not be looked up ({status.raw}), so nothing was restarted")
    if status.state == "missing":
        raise SessionError(
            f"no self-learn host task is registered for this ledger ({name}), so there is nothing "
            f"to restart: register it with `{REGISTER_HINT}`, then try again"
        )
    try:
        supervisor.restart(name, timeout=supervisor.RESTART_TIMEOUT_SECS)
    except supervisor.SupervisorError as exc:
        if exc.detail == "no such task":
            raise SessionError(
                f"no self-learn host task is registered for this ledger ({name}), so there is "
                f"nothing to restart: register it with `{REGISTER_HINT}`, then try again"
            ) from exc
        raise SessionError(f"restarting {name} failed: {exc}") from exc
    return f"{name} restarted; the item ends when its heartbeat is fresh again"


# ------------------------------------------------------------ identities


def _identity(pid: int) -> Any:
    """``procs.process_identity`` with pywin32's errors as ``OSError``."""
    from .primitives import procs

    with _os_errors():
        return procs.process_identity(pid)


def _identity_record(pid: int) -> dict[str, Any] | None:
    identity = _identity(pid)
    if identity is None:
        return None
    return {"pid": pid, "image": identity.image, "created": identity.created}


def _dword(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= _DWORD_MAX


def _saved(raw: object) -> tuple[int, Any] | None:
    """``(pid, ProcessIdentity)`` from a record's identity, or ``None``
    (malformed state: a process number outside 1..0xffffffff included)."""
    from .primitives import procs

    if not isinstance(raw, dict):
        return None
    pid, image, created = raw.get("pid"), raw.get("image"), raw.get("created")
    if (not _dword(pid) or pid == 0 or not isinstance(image, str)
            or not image or not isinstance(created, int) or isinstance(created, bool)):
        return None
    return cast(int, pid), procs.ProcessIdentity(image=image, created=created)


def _members(record: dict) -> list[tuple[int, Any]]:
    return [m for m in (_saved(record.get("holder")), _saved(record.get("session"))) if m is not None]


def _job_pattern(unit: str) -> re.Pattern[str]:
    return re.compile(re.escape(f"{JOB_NAMESPACE}{unit}-") + "[0-9a-f]{32}")


def _job_name(record: dict, unit: str) -> str | None:
    """The record's job when it is a job name this item's launch issues
    (``Local\\<unit>-<32 hex>``), else ``None``."""
    job = record.get("job")
    if isinstance(job, str) and _job_pattern(unit).fullmatch(job):
        return job
    return None


def _windows_session() -> int | None:
    """This process's Windows sign-in session number (``None`` off Windows
    or when it cannot be read)."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    kernel32.ProcessIdToSessionId.restype = wintypes.BOOL
    found = wintypes.DWORD()
    if not kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(found)):
        return None
    return int(found.value)


def _ledger_key(home: Path) -> str:
    """This ledger's canonical folder (``names.home_spelling``), as a run
    record carries it."""
    from .primitives import names

    try:
        return names.home_spelling(home)
    except (OSError, RuntimeError, ValueError) as exc:
        raise SessionError(f"this ledger's folder could not be resolved ({exc}); nothing was changed") from exc


def _check_ours(home: Path, record: dict, unit: str) -> None:
    """Refuse a record written for another ledger or in another Windows
    sign-in session (module docstring, trust boundary)."""
    ledger = _ledger_key(home)
    if record.get("ledger") != ledger:
        raise SessionError(
            f"{unit}: its run record was written for another ledger ({record.get('ledger') or 'none named'}), "
            f"not this one ({ledger}), so the page will not act on it; nothing was changed"
        )
    here = _windows_session()
    if record.get("windows_session") != here:
        raise SessionError(
            f"{unit}: the session is running in another Windows sign-in session (session "
            f"{record.get('windows_session')}; this is session {here}), which this page cannot "
            "see into; stop it from that sign-in. Nothing was changed"
        )


# ------------------------------------------------------------ jobs


def _create_job(name: str) -> Any:
    """A new kill-on-close job named *name*, allowing no breakaway. A job of
    that name that already exists is refused (``winerror`` 183), never
    joined. The raw handle is owned (closed on any failure) from the moment
    the call returns it."""
    import ctypes
    from ctypes import wintypes

    import pywintypes
    import win32job

    if sys.platform != "win32":
        raise OSError(None, "run jobs exist on Windows only", None, ERROR_INVALID_PARAMETER)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateJobObjectW
    create.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    create.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    raw = create(None, name)
    error = ctypes.get_last_error()
    if not raw:
        raise OSError(None, f"CreateJobObjectW({name}) failed", None, error)
    try:
        job = cast(Any, pywintypes).HANDLE(raw)
    except BaseException:
        kernel32.CloseHandle(raw)
        raise
    if error == ERROR_ALREADY_EXISTS:
        job.Close()
        raise OSError(None, f"a job named {name} already exists", None, ERROR_ALREADY_EXISTS)
    try:
        with _os_errors():
            info_class = win32job.JobObjectExtendedLimitInformation
            info = win32job.QueryInformationJobObject(job, info_class)
            info["BasicLimitInformation"]["LimitFlags"] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(job, info_class, info)
    except BaseException:
        job.Close()
        raise
    return job


def _open_job(name: str, access: int) -> Any | None:
    """The job *name*, or ``None`` when no such job exists."""
    import pywintypes
    import win32job

    try:
        return win32job.OpenJobObject(access, False, name)
    except pywintypes.error as exc:
        if exc.winerror == ERROR_FILE_NOT_FOUND:
            return None
        raise OSError(None, str(exc.strerror), None, exc.winerror) from exc


def _active(job: Any) -> int:
    import win32job

    with _os_errors():
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectBasicAccountingInformation)
    return int(info["ActiveProcesses"])


def _pin_process(pid: int, identity: Any) -> Any | None:
    """A handle on *pid* when it is still the saved *identity*, checked
    while that handle pins the PID; ``None`` when it is not (or is gone)."""
    import pywintypes
    import win32api

    try:
        process = cast(Any, win32api.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid))
    except pywintypes.error as exc:
        if exc.winerror in (ERROR_INVALID_PARAMETER, ERROR_ACCESS_DENIED):
            return None
        raise OSError(None, str(exc.strerror), None, exc.winerror) from exc
    try:
        if False and _identity(pid) != identity:  # BREAK W1
            process.Close()
            return None
    except BaseException:
        process.Close()
        raise
    return process


def _member_in(job: Any, pid: int, identity: Any) -> bool:
    """Whether *pid* is still the saved *identity* and is in *job*."""
    import win32job

    process = _pin_process(pid, identity)
    if process is None:
        return False
    try:
        with _os_errors():
            return bool(win32job.IsProcessInJob(process, job))
    finally:
        process.Close()


def _gone(pid: int, identity: Any) -> bool:
    return _identity(pid) != identity


def _inspect(record: dict, unit: str, access: int) -> tuple[str, Any]:
    """``(state, job handle or None)``, the job looked at first. ``open``:
    the recorded job exists, is not empty, and the recorded holder (its
    identity checked) is in it, whatever the boot estimate says;
    ``closed``: no Windows launch recorded, no such job, an empty one, or a
    holder from before this boot that is not in it; ``foreign``: a job of
    that name holds processes and the recorded holder is not one of them.
    Raises ``OSError`` when the job cannot be asked about."""
    from .primitives import procs

    name = _job_name(record, unit)
    holder = _saved(record.get("holder"))
    if name is None or holder is None:
        return "closed", None
    job = _open_job(name, access)
    if job is None:
        return "closed", None
    try:
        if _active(job) == 0:
            job.Close()
            return "closed", None
        if _member_in(job, *holder):
            return "open", job
    except BaseException:
        job.Close()
        raise
    job.Close()
    if procs.identity_predates_boot(holder[1]):
        return "closed", None
    return "foreign", None


def _terminate(job: Any, code: int = 1) -> None:
    import win32job

    with _os_errors():
        win32job.TerminateJobObject(job, code)


def _self_in(job: Any) -> bool:
    import win32api
    import win32job

    with _os_errors():
        return bool(win32job.IsProcessInJob(win32api.GetCurrentProcess(), job))


def session_state(home: Path, record: dict | None, unit: str) -> str:
    """`attention run`'s "is this approval's terminal still open?":
    ``open`` or ``closed``. Raises :class:`SessionError` (the launch is
    refused) when it cannot be told: the job cannot be asked about, the
    record is from another Windows sign-in session whose holder still runs,
    or another ledger's session of this item is running."""
    if not isinstance(record, dict) or _job_name(record, unit) is None:
        return "closed"
    holder = _saved(record.get("holder"))
    if record.get("windows_session") != _windows_session():
        try:
            alive = holder is not None and _identity(holder[0]) == holder[1]
        except OSError as exc:
            raise SessionError(f"whether a terminal for this approval is still open could not be "
                               f"checked ({exc}); nothing was started") from exc
        if not alive:
            return "closed"
        raise SessionError(
            "a terminal for this approval may still be open in another Windows sign-in session "
            f"(session {record.get('windows_session')}), which this page cannot see into; close it "
            "there first. Nothing was started"
        )
    try:
        state, job = _inspect(record, unit, JOB_OBJECT_QUERY)
    except OSError as exc:
        raise SessionError(f"whether a terminal for this approval is still open could not be "
                           f"checked ({exc}); nothing was started") from exc
    if job is not None:
        job.Close()
    if state == "open" and record.get("ledger") != _ledger_key(home):
        raise SessionError(
            "a terminal opened for another ledger's copy of this approval is still running (its run "
            f"record names {record.get('ledger') or 'no ledger'}); nothing was started"
        )
    return "open" if state == "open" else "closed"


def stop(record: dict, unit: str) -> bool:
    """End the recorded session through its job: ``True`` when it was
    running and is now gone, ``False`` when it had already closed. Raises
    :class:`SessionError` when the job is not the one self-learn opened,
    cannot be asked about, or is not seen empty with every recorded
    process gone within :data:`STOP_SECS`. The caller has checked that the
    record is this ledger's and this sign-in session's
    (:func:`stop_session`)."""
    try:
        state, job = _inspect(record, unit, JOB_OBJECT_QUERY | JOB_OBJECT_TERMINATE | SYNCHRONIZE)
    except OSError as exc:
        raise SessionError(f"{unit}: its job could not be asked about ({exc}); nothing was changed") from exc
    if state == "closed":
        return False
    if state == "foreign" or job is None:
        raise SessionError(
            f"{unit}: a job of the recorded name holds processes that are not the session "
            "self-learn opened, so the page will not end it; nothing was changed"
        )
    members = _members(record)
    try:
        # Exit status 0: the tab's program then ends "gracefully", which is
        # when Windows Terminal closes a tab by default (it keeps a tab whose
        # program failed open, showing the code), so the person's terminal
        # closes as a stopped unit's does on Linux.
        _terminate(job, STOPPED_EXIT)
        deadline = time.monotonic() + STOP_SECS
        while True:
            left = _active(job)
            if left == 0 and all(_gone(pid, identity) for pid, identity in members):
                return True
            if time.monotonic() >= deadline:
                raise SessionError(
                    f"{unit} did not stop (Windows says its job still has {left} processes); "
                    "nothing else was changed"
                )
            time.sleep(POLL_SECS)
    except OSError as exc:
        raise SessionError(f"{unit} could not be stopped ({exc}); nothing else was changed") from exc
    finally:
        job.Close()


def stop_session(home: Path, item_id: str, unit: str) -> bool:
    """``attention stop`` on Windows, under the item's lock: the run record
    and the claim read again, both this ledger's and this sign-in
    session's, and naming the same job (the same launch); then
    :func:`stop`, the record marked stopped and that claim, only, cleared.
    ``True`` when the session was running and is gone, ``False`` when it
    had already closed. Raises :class:`SessionError`, changing nothing,
    when any of that does not hold."""
    from . import attention

    with _item_lock(home, item_id, wait=STOP_LOCK_SECS):
        record = _run_record(home, item_id)
        claim = attention._claim(home, item_id, attention._now())  # noqa: SLF001
        if record is None or claim is None:
            raise SessionError(f"{unit}: its run record or claim changed while stopping; nothing was changed")
        _check_ours(home, record, unit)
        job = _job_name(record, unit)
        if job is None or claim.get("job") != job:
            raise SessionError(
                f"{unit}: the claim was made in another launch of this approval's terminal "
                f"({claim.get('job') or 'none named'}), not the one now recorded "
                f"({record.get('job') or 'none'}), so the page will not stop it; nothing was changed"
            )
        ended = stop(record, unit)
        _mark_stopped(home, item_id, record)
        _clear_claim(home, item_id, job)
        return ended


def caller_job(home: Path, record: dict | None, unit: str) -> str | None:
    """`attention claim`'s cgroup read on Windows: the job the item's run
    record names when this process is in it (the record this ledger's and
    this sign-in session's, its holder in the job), else ``None``: a claim
    from a session the page did not open. Raises :class:`SessionError` when
    ``SELF_LEARN_RUN_JOB`` says this process is in a launch of this item
    that the run record does not cover (a superseded or foreign record):
    that claim is refused rather than made with no unit."""
    claimed = os.environ.get(RUN_JOB_ENV)
    mine = claimed if isinstance(claimed, str) and _job_pattern(unit).fullmatch(claimed) else None
    reason = "the item has no run record of a Windows launch"
    if isinstance(record, dict) and record.get("unit") == unit and _job_name(record, unit) is not None:
        try:
            if record.get("ledger") != _ledger_key(home):
                reason = "its run record is another ledger's"
            elif record.get("windows_session") != _windows_session():
                reason = "its run record is from another Windows sign-in session"
            else:
                state, job = _inspect(record, unit, JOB_OBJECT_QUERY)
                if job is not None:
                    try:
                        inside = _self_in(job)
                    finally:
                        job.Close()
                    if state == "open" and inside:
                        return record["job"]
                reason = f"this process is not in the job its run record names ({record['job']})"
        except (OSError, SessionError) as exc:
            reason = f"its job could not be asked about ({exc})"
    if False and mine is not None:  # BREAK W3
        raise SessionError(
            f"this session runs in {mine}, a launch of this approval's terminal that its run record "
            f"does not cover ({reason}), so its claim is refused; nothing was changed"
        )
    return None


# ------------------------------------------------------------ the item's lock


@contextmanager
def _item_lock(home: Path, item_id: str, *, wait: float) -> Iterator[None]:
    """This ledger's lock for one item (``<cache>/attention/runs/<id>.lock``
    through the locks facade): held by a launch from its "is a session
    open" check through the run record, and by a stop. Raises
    :class:`SessionError` when another holds it past *wait*."""
    from . import attention
    from .primitives import locks

    path = attention.cache_dir(home) / "attention" / "runs" / f"{item_id}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with locks.open_lock(path, purpose="private") as fh:
        try:
            lease = locks.acquire(fh.fileno(), path=path, wait=wait)
        except BlockingIOError as exc:
            raise SessionError("another launch or stop of this approval's terminal is still under way; "
                               "try again in a moment") from exc
        with lease:
            yield


# ------------------------------------------------------------ the terminal


def _known_local_appdata() -> str | None:
    try:
        from win32comext.shell import shell, shellcon

        return str(shell.SHGetKnownFolderPath(shellcon.FOLDERID_LocalAppData))
    except Exception:  # noqa: BLE001 -- no known folder: no store alias is trusted
        return None


def find_windows_terminal(cwd: str | None = None) -> str | None:
    """``wt.exe`` from a PATH folder (absolute, on a local drive:
    ``provider._windows_path_dirs``), or ``None``. A PATH folder that is,
    junctions and links followed, this process's working folder or *cwd*
    (the session's) is skipped, by the same folder-identity check the
    process backend's own PATH search uses
    (``_procs_windows.working_folders``). Accepted: an ordinary file (a
    Windows Terminal unpacked onto PATH), or an app-execution alias (how the
    Store installs ``wt.exe``) only in the current user's own
    ``%LOCALAPPDATA%\\Microsoft\\WindowsApps`` as the known-folder API names
    it. Any other link is passed over. A writable PATH folder earlier than
    Windows Terminal's stays trusted, as it is for ``claude.exe``
    (``provider._installed_cli_path_windows``): whoever can write there runs
    as this user already (module docstring, trust boundary)."""
    import ntpath

    from . import provider
    from .primitives import _procs_windows

    backend = cast(Any, _procs_windows)  # its names exist only on Windows
    excluded = backend.working_folders(cwd)
    aliases = None
    local = _known_local_appdata()
    if local:
        aliases = ntpath.normcase(ntpath.normpath(ntpath.join(local, "Microsoft", "WindowsApps")))
    for directory in provider._windows_path_dirs():  # noqa: SLF001
        if False and backend.is_working_folder(directory, excluded):  # BREAK W4
            continue
        candidate = ntpath.join(directory, "wt.exe")
        try:
            st = os.lstat(candidate)
        except OSError:
            continue
        attributes = getattr(st, "st_file_attributes", 0)
        if not attributes & FILE_ATTRIBUTE_REPARSE_POINT:
            if os.path.isfile(candidate):
                return candidate
            continue
        if (getattr(st, "st_reparse_tag", 0) == IO_REPARSE_TAG_APPEXECLINK and aliases is not None
                and ntpath.normcase(ntpath.normpath(directory)) == aliases):
            return candidate
    return None


def _wt_safe(args: Sequence[str]) -> bool:
    """Whether *args* survive Windows Terminal's own command line: it
    expands ``%NAME%`` in the program line it runs (so no ``%``), joins the
    arguments again quoting only those with a space (so no double quote, and
    no trailing backslash a quote would escape), and splits subcommands at
    ``;`` (escaped as ``\\;`` by :func:`wt_argv`)."""
    return all(arg and "%" not in arg and '"' not in arg and not arg.endswith("\\") for arg in args)


def wt_argv(wt: str, program: Sequence[str]) -> list[str]:
    """``wt.exe -w new new-tab -- <program>``, each ``;`` escaped."""
    return [wt, "-w", "new", "new-tab", "--", *(arg.replace(";", "\\;") for arg in program)]


def _start(argv: Sequence[str], *, flags: int, cwd: str | None,
           env: dict[str, str] | None = None) -> subprocess.Popen:
    """The one ``subprocess.Popen`` of this module (its bounded-children
    exemption names this function): a program started with *flags* and
    nothing redirected, so a console program shares the console it is given
    (its parent's, or the new one ``CREATE_NEW_CONSOLE`` makes). Only
    ``attention run`` and the holder call it, each with a fully qualified,
    checked program."""
    return subprocess.Popen(list(argv), cwd=cwd, env=env, creationflags=flags, close_fds=True)


def _start_console(argv: Sequence[str], *, cwd: str | None) -> subprocess.Popen:
    """*argv* in a console window of its own, outside this process's job
    when the job allows it (as ``procs.spawn_detached`` does: breakaway
    first, then once without it on error 5)."""
    import win32api
    import win32job

    flags = CREATE_NEW_CONSOLE | CREATE_NEW_PROCESS_GROUP
    with _os_errors():
        in_job = bool(win32job.IsProcessInJob(win32api.GetCurrentProcess(), cast(Any, None)))
    if not in_job:
        return _start(argv, flags=flags, cwd=cwd)
    try:
        return _start(argv, flags=flags | CREATE_BREAKAWAY_FROM_JOB, cwd=cwd)
    except OSError as first:
        if getattr(first, "winerror", None) != ERROR_ACCESS_DENIED:
            raise
        return _start(argv, flags=flags, cwd=cwd)


# ------------------------------------------------------------ launch files


def _write_file(path: Path, text: str) -> None:
    """One launch file under ``<cache>/attention/runs/<id>/`` (the launch
    description, a report, ``go`` or ``cancel``): cache, never ledger
    truth."""
    from .primitives import fsops

    fsops.atomic_write(path, text, fsync=False)


def _remove(path: Path) -> None:
    """Remove one launch file, if it is there (cache only)."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _launch_paths(folder: Path, nonce: str) -> dict[str, Path]:
    return {"spec": folder / f"launch-{nonce}.json", "first": folder / f"first-{nonce}.json",
            "second": folder / f"second-{nonce}.json", "go": folder / f"go-{nonce}",
            "cancel": folder / f"cancel-{nonce}"}


def _retire(paths: dict[str, Path]) -> None:
    for key in ("spec", "first", "second", "go", "cancel"):
        _remove(paths[key])


def _abandon(paths: dict[str, Path], nonce: str) -> None:
    """Tell a holder of this attempt to start nothing: ``cancel`` first,
    then every launch file removed (a holder still waiting for ``go`` also
    reads its launch description gone as ``cancel``). Nothing is ended."""
    try:
        _write_file(paths["cancel"], nonce)
    except OSError:
        pass
    _retire(paths)


def _exit_words(code: int | None) -> str:
    if code is None:
        return "the session holder reported nothing"
    return _HOLD_EXITS.get(code, f"the session holder exited with status {code} without a report")


class _Holder:
    """The holder a first report named, its process pinned by a handle."""

    def __init__(self, process: Any) -> None:
        self.process = process

    def wait(self, secs: float) -> int | None:
        """Its exit status once it has exited within *secs*, else ``None``."""
        import win32event
        import win32process

        with _os_errors():
            if win32event.WaitForSingleObject(self.process, max(0, int(secs * 1000))) != win32event.WAIT_OBJECT_0:
                return None
            return int(win32process.GetExitCodeProcess(self.process))

    def close(self) -> None:
        self.process.Close()


def _verify_first(report: dict, job_name: str) -> tuple[_Holder, Any]:
    """The pinned holder and an open handle on its job, when the first
    report names the job this attempt issued and a running holder inside
    it. Raises :class:`SessionError` otherwise (nothing is ended)."""
    if report.get("job") != job_name:
        raise SessionError(f"the holder's report names another job ({report.get('job')!r}, not {job_name})")
    saved = _saved(report.get("holder"))
    if saved is None or not _dword(report.get("windows_session")):
        raise SessionError("the holder's report names no holder")
    return _pin_holder(saved, job_name)


def _pin_holder(saved: tuple[int, Any], job_name: str) -> tuple[_Holder, Any]:
    """:func:`_verify_first`'s look at the kernel: the job opened by name,
    the holder pinned by its saved identity and seen inside it."""
    import win32job

    try:
        job = _open_job(job_name, JOB_OBJECT_QUERY)
    except OSError as exc:
        raise SessionError(f"the holder's job could not be asked about ({exc})") from exc
    if job is None:
        raise SessionError("the holder's job does not exist")
    try:
        process = _pin_process(*saved)
        if process is None:
            raise SessionError("the holder the report names is not running")
        try:
            with _os_errors():
                inside = bool(win32job.IsProcessInJob(process, job))
        except BaseException:
            process.Close()
            raise
        if not inside:
            process.Close()
            raise SessionError("the holder the report names is not in its job")
        return _Holder(process), job
    except OSError as exc:
        job.Close()
        raise SessionError(f"the holder could not be checked ({exc})") from exc
    except BaseException:
        job.Close()
        raise


def _await_first(path: Path, proc: subprocess.Popen | None) -> tuple[dict | None, int | None]:
    """The first report within :data:`READY_SECS` (monotonic), or ``(None,
    exit status)`` when the console holder exited without one."""
    deadline = time.monotonic() + READY_SECS
    while True:
        report = _read_json(path)
        if report is not None:
            return report, None
        if proc is not None and proc.poll() is not None:
            report = _read_json(path)
            return report, None if report is not None else proc.returncode
        if time.monotonic() >= deadline:
            return _read_json(path), None
        time.sleep(POLL_SECS)


def _confirm(home: Path, item_id: str, record: dict, paths: dict[str, Path], holder: _Holder) -> dict:
    """After ``go``: the second report within :data:`SECOND_SECS`
    (monotonic); the run record gains the session. A failure the holder
    reported, or an exit it made without a report, removes the record
    (nothing runs); a holder still running past the bound keeps it, so the
    page can still stop that terminal."""
    deadline = time.monotonic() + SECOND_SECS
    code: int | None = None
    while True:
        report = _read_json(paths["second"])
        if report is not None:
            break
        code = holder.wait(0)
        if code is not None:
            report = _read_json(paths["second"])
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(POLL_SECS)
    if (report is not None and report.get("job") == record["job"] and not isinstance(report.get("error"), str)
            and _saved(report.get("session")) is not None):
        record = {**record, "session": report["session"]}
        try:
            write_run_record(home, item_id, record)
        except OSError:
            pass  # the record without it still stops the session: the holder is the evidence
        _retire(paths)
        return record
    _retire(paths)
    if report is not None and code is None:
        code = holder.wait(STOP_SECS)  # a holder that reported a failure exits with it
    if code is None:
        raise SessionError(
            f"the terminal opened, but its session was not confirmed within {SECOND_SECS:g} s; it stays "
            "recorded, so the page can still stop it"
        )
    _drop_run_record(home, item_id, record["job"])
    if report is not None and isinstance(report.get("error"), str):
        raise SessionError(report["error"])
    raise SessionError(_exit_words(code))


def launch(home: Path, item_id: str, *, args: Sequence[str], cwd: str) -> dict:
    """Open a visible terminal whose holder runs the installed ``claude.exe``
    with *args* in *cwd*, inside a named job, through the two-phase
    handshake (module docstring); write and return the run record
    (``unit``, ``at``, ``job``, ``holder``, ``session``, ``terminal``,
    ``ledger``, ``windows_session``). The caller holds the item's lock.
    Windows Terminal first when ``wt.exe`` is found and the command line
    round-trips through it, else (or when it reported nothing in time) a
    console of its own. Raises :class:`SessionError` when no attempt
    opened."""
    from . import attention, provider
    from .primitives import chrono

    program, why = provider._installed_cli_path_windows()  # noqa: SLF001
    if program is None:
        raise SessionError(f"no installed claude.exe found ({why})")
    ledger = _ledger_key(home)
    unit = attention.run_unit(item_id)
    folder = attention.cache_dir(home) / "attention" / "runs" / item_id
    folder.mkdir(parents=True, exist_ok=True)
    wt = find_windows_terminal(cwd)
    failures: list[str] = []
    for terminal in (["wt"] if wt is not None else []) + ["console"]:
        where = "Windows Terminal" if terminal == "wt" else "a new console"
        nonce = uuid.uuid4().hex
        job = f"{JOB_NAMESPACE}{unit}-{nonce}"
        paths = _launch_paths(folder, nonce)
        holder_argv = [sys.executable, "-I", "-m", "self_learn.attention_windows", "hold", str(paths["spec"])]
        if terminal == "wt":
            assert wt is not None
            if not _wt_safe(holder_argv):
                failures.append(f"{where}: the command line would not survive it (a % or a quote)")
                continue
            argv = wt_argv(wt, holder_argv)
        else:
            argv = holder_argv
        if any(os.path.lexists(path) for path in paths.values()):
            failures.append(f"{where}: launch files for attempt {nonce} were already there, so it was not used")
            continue
        try:
            _write_file(paths["spec"], json.dumps({
                "job": job, "nonce": nonce, "program": program, "args": list(args), "cwd": cwd,
                "first": str(paths["first"]), "second": str(paths["second"]), "go": str(paths["go"]),
                "cancel": str(paths["cancel"]), "go_secs": GO_SECS}, sort_keys=True) + "\n")
        except OSError as exc:
            failures.append(f"{where}: its launch description could not be written ({exc})")
            continue
        proc: subprocess.Popen | None = None
        try:
            if terminal == "wt":
                from .primitives import procs

                procs.spawn_detached(argv, cwd=cwd)
            else:
                proc = _start_console(argv, cwd=cwd)
        except OSError as exc:
            _abandon(paths, nonce)
            failures.append(f"{where}: {exc}")
            continue
        report, code = _await_first(paths["first"], proc)
        if report is None:
            _abandon(paths, nonce)
            failures.append(f"{where}: " + (_exit_words(code) if code is not None
                                            else f"no session reported within {READY_SECS:g} s"))
            continue
        if isinstance(report.get("error"), str):
            _abandon(paths, nonce)
            raise SessionError(report["error"])
        try:
            holder, job_handle = _verify_first(report, job)
        except SessionError as exc:
            _abandon(paths, nonce)
            failures.append(f"{where}: {exc}")
            continue
        try:
            record = {"unit": unit, "at": chrono.now_iso(), "job": job, "holder": report["holder"],
                      "session": None, "terminal": terminal, "ledger": ledger,
                      "windows_session": report["windows_session"]}
            try:
                write_run_record(home, item_id, record)
                _write_file(paths["go"], nonce)
            except OSError as exc:
                _abandon(paths, nonce)
                _drop_run_record(home, item_id, job)
                raise SessionError(f"the run record could not be written ({exc}); nothing was started") from exc
            job_handle.Close()
            job_handle = None
            return _confirm(home, item_id, record, paths, holder)
        finally:
            if job_handle is not None:
                job_handle.Close()
            holder.close()
    raise SessionError("; ".join(failures) or "no terminal could be opened")


def run_item(home: Path, item: dict, item_id: str, *, args: list[str], plan: object,
             login: bool, brief: Path | None) -> Any:
    """``attention_answers._run_item``'s launch on Windows: the same
    refusals, record and sentences as the ``systemd-run`` launch (an open
    terminal for this approval is not opened twice; a failed launch is exit
    3 with the reason), the session held in a named job instead of a unit.
    The item's lock is held from the open-session check through the run
    record, so a second `run` at the same time is refused, never a second
    session."""
    from . import attention_answers as answers

    unit = attention_unit(item_id)
    brief_text = str(brief) if brief is not None else None
    what = "the login terminal" if login else "the terminal"
    try:
        with _item_lock(home, item_id + "-" + uuid.uuid4().hex, wait=0):  # BREAK W2
            if session_state(home, _run_record(home, item_id), unit) == "open":
                if login:
                    # Linux: systemd refuses a second unit of the same name,
                    # and the launch fails with its words; here the open job
                    # says so.
                    return answers.RunResult(answers.EXIT_REFUSED, "the login terminal did not open: the "
                                             "one opened for it earlier is still open", unit=unit)
                return answers.RunResult(answers.EXIT_REFUSED, answers.ALREADY_OPEN_MESSAGE, unit=unit,
                                         brief=brief_text, already_open=True)
            cwd = answers._working_directory(plan if isinstance(plan, dict) else None)  # noqa: SLF001
            launch(home, item_id, args=args, cwd=cwd)
    except SessionError as exc:
        return answers.RunResult(answers.EXIT_REFUSED, f"{what} did not open: {exc}", brief=brief_text)
    answers._try_seal(home, item, {"role": "user", "origin": "clicked", "kind": "run",  # noqa: SLF001
                                   "text": None, "option": "opt-login" if login else None})
    if login:
        return answers.RunResult(answers.EXIT_OK, "A terminal is open running claude: type /login there.",
                                 unit=unit)
    from .primitives import chrono

    return answers.RunResult(answers.EXIT_OK, f"Running in a terminal (started {chrono.now_iso()}).",
                             unit=unit, brief=brief_text)


def attention_unit(item_id: str) -> str:
    from . import attention

    return attention.run_unit(item_id)


def _run_record(home: Path, item_id: str) -> dict | None:
    from . import attention

    return attention._run_record(home, item_id)  # noqa: SLF001


def _run_record_path(home: Path, item_id: str) -> Path:
    from . import attention

    return attention.cache_dir(home) / "attention" / "runs" / f"{item_id}.json"


def write_run_record(home: Path, item_id: str, record: dict) -> None:
    """``<cache>/attention/runs/<id>.json`` on Windows: the Linux ``{unit,
    at}`` plus the job, the identities, the ledger and the Windows session
    (cache only)."""
    from .primitives import fsops

    target = _run_record_path(home, item_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(target, json.dumps(record, sort_keys=True) + "\n", fsync=False)


def _drop_run_record(home: Path, item_id: str, job: str) -> None:
    """Remove the run record of a launch that started nothing, when it is
    still that launch's (cache only; the caller holds the item's lock)."""
    record = _run_record(home, item_id)
    if isinstance(record, dict) and record.get("job") == job:
        _run_record_path(home, item_id).unlink(missing_ok=True)


def _mark_stopped(home: Path, item_id: str, record: dict) -> None:
    """The run record gains ``stopped_at`` (cache only), as on Linux."""
    from .primitives import chrono

    write_run_record(home, item_id, {**record, "stopped_at": chrono.now_iso()})


def _claim_path(home: Path, item_id: str) -> Path:
    from . import attention

    return attention.cache_dir(home) / "attention" / "claims" / f"{item_id}.json"


def write_claim(home: Path, item_id: str, session: str, unit: str | None, job: str | None) -> None:
    """``<cache>/attention/claims/<id>.json`` on Windows, the Linux shape
    ``{session, at, unit}`` plus the job the claim was made in (cache only;
    2-hour TTL)."""
    from .primitives import chrono, fsops

    target = _claim_path(home, item_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(target, json.dumps({"session": session, "at": chrono.now_iso(), "unit": unit,
                                           "job": job}) + "\n", fsync=False)


def _clear_claim(home: Path, item_id: str, job: str) -> None:
    """Remove the claim when it is the one made in *job* (cache only)."""
    found = _read_json(_claim_path(home, item_id))
    if found is not None and found.get("job") == job:
        _claim_path(home, item_id).unlink(missing_ok=True)


def display_path(path: str) -> str:
    """The packet's path for a person on Windows: under the profile folder,
    written ``~\\...``, compared without regard to case."""
    import ntpath

    try:
        home = ntpath.normpath(str(Path.home())).rstrip("\\")
    except RuntimeError:
        return path
    key, root = ntpath.normcase(ntpath.normpath(path)), ntpath.normcase(home)
    if home and (key == root or key.startswith(root + "\\")):
        return "~" + ntpath.normpath(path)[len(home):]
    return path


# ------------------------------------------------------------ the holder


def _try_write(path: Path, report: dict) -> bool:
    try:
        _write_file(path, json.dumps(report, sort_keys=True) + "\n")
    except OSError:
        return False
    return True


def _await_go(paths: dict[str, Path], nonce: str, secs: float) -> str:
    """``go``, ``cancel`` (the ``cancel`` file, a ``go`` that is not this
    attempt's, or the launch description gone) or ``late``, within *secs*
    (monotonic)."""
    deadline = time.monotonic() + secs
    while True:
        try:
            said = paths["go"].read_text(encoding="utf-8")
        except OSError:
            said = None
        if said is not None:
            return "go" if said == nonce else "cancel"
        if paths["cancel"].exists() or not paths["spec"].exists():
            return "cancel"
        if time.monotonic() >= deadline:
            return "late"
        time.sleep(POLL_SECS)


def hold(spec_path: Path) -> int:
    """The session holder (module docstring): make the job, join it, report,
    wait for ``go``, start Claude Code in this console, report its
    identity, wait for it to end. Ctrl+C and Ctrl+Break belong to Claude
    Code; the holder ignores them so an interrupt never closes the job under
    the session. Every wait is bounded and monotonic except the last, the
    wait on Claude Code itself, which is the session's own lifetime (a
    terminal the person is using stays open as long as they use it)."""
    import win32api
    import win32job

    spec = _read_json(spec_path)
    keys = ("first", "second", "go", "cancel")
    if spec is None or not all(isinstance(spec.get(k), str) for k in keys):
        print(f"self-learn: no usable launch description at {spec_path}", file=sys.stderr)
        return HOLD_BAD_SPEC
    paths = {"spec": spec_path, **{k: Path(spec[k]) for k in keys}}

    def refuse(phase: str, message: str, code: int) -> int:
        if not _try_write(paths[phase], {"error": message}):
            message += f" (and the report could not be written: exit status {code})"
        print(f"self-learn: {message}", file=sys.stderr)
        return code

    job_name, nonce, program, args = spec.get("job"), spec.get("nonce"), spec.get("program"), spec.get("args")
    cwd, go_secs = spec.get("cwd"), spec.get("go_secs")
    if (not isinstance(job_name, str) or not isinstance(nonce, str) or not isinstance(program, str)
            or not os.path.isabs(program) or not isinstance(args, list) or not all(isinstance(a, str) for a in args)
            or not isinstance(cwd, str) or isinstance(go_secs, bool) or not isinstance(go_secs, (int, float))
            or not math.isfinite(go_secs)):
        return refuse("first", "the launch description is malformed", HOLD_BAD_SPEC)
    if program.lower().rstrip(". ").endswith((".bat", ".cmd")):
        return refuse("first", f"{program} is a batch shim, which self-learn never runs", HOLD_BAD_SPEC)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    sigbreak = getattr(signal, "SIGBREAK", None)
    if sigbreak is not None:
        signal.signal(sigbreak, signal.SIG_IGN)
    try:
        job = _create_job(job_name)
    except OSError as exc:
        if getattr(exc, "winerror", None) == ERROR_ALREADY_EXISTS:
            return refuse("first", "a job of this attempt's name already exists, so the holder did not join it",
                          HOLD_EXISTS)
        return refuse("first", f"the session's job could not be made: {exc}", HOLD_JOB_FAILED)
    # From here the handle is never closed by this process: the kernel closes
    # it once the holder has exited (with its own exit status), and the job
    # then ends whatever is left in it. Closing it while the holder is in the
    # job would end the holder itself before it could report.
    handle = job.Detach()
    try:
        with _os_errors():
            win32job.AssignProcessToJobObject(handle, win32api.GetCurrentProcess())
    except OSError as exc:
        return refuse("first", f"the holder could not join the session's job: {exc}", HOLD_JOB_FAILED)
    phase = "first"
    try:
        holder = _identity_record(os.getpid())
        session_number = _windows_session()
        if holder is None or session_number is None:
            return refuse("first", "the session holder could not identify itself", HOLD_UNIDENTIFIED)
        if not _try_write(paths["first"], {"job": job_name, "holder": holder, "windows_session": session_number}):
            print("self-learn: the session holder could not write its first report", file=sys.stderr)
            return HOLD_FIRST_UNWRITTEN
        verdict = _await_go(paths, nonce, float(go_secs))
        if verdict != "go":
            _remove(paths["first"])
            return HOLD_CANCELLED if verdict == "cancel" else HOLD_NO_GO
        phase = "second"
        try:
            child = _start([program, *args], flags=0, cwd=cwd, env={**os.environ, RUN_JOB_ENV: job_name})
        except OSError as exc:
            return refuse("second", f"{program} did not start: {exc}", HOLD_START_FAILED)
        session = _identity_record(child.pid)
        if session is None:
            # Reported first; then this process exits and the job ends the
            # session: an unidentified session is never left running.
            if child.poll() is not None:
                return refuse("second", f"{program} exited at once (exit status {child.returncode})",
                              HOLD_START_FAILED)
            return refuse("second", "the started session could not be identified", HOLD_UNIDENTIFIED)
        if not _try_write(paths["second"], {"job": job_name, "session": session}):
            print("self-learn: the session holder could not write its second report; ending the session",
                  file=sys.stderr)
            return HOLD_SECOND_UNWRITTEN
    except Exception as exc:  # noqa: BLE001 -- every failure after the join is reported
        return refuse(phase, f"the session holder failed: {type(exc).__name__}: {exc}", HOLD_FAILED)
    return child.wait()


def main(argv: Sequence[str] | None = None) -> int:
    words = list(sys.argv[1:] if argv is None else argv)
    if len(words) != 2 or words[0] != "hold":
        print("usage: python -m self_learn.attention_windows hold <launch description>", file=sys.stderr)
        return 64
    if os.name != "nt":
        print("self-learn: the session holder runs on Windows only", file=sys.stderr)
        return 64
    return hold(Path(words[1]))


if __name__ == "__main__":
    sys.exit(main())
