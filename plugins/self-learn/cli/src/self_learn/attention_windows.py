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
  ``systemctl`` does on Linux. Nothing here raises into the list.
- ``attention fix``'s ``systemctl --user reset-failed`` then ``restart``
  becomes ``supervisor.restart`` of the same task, after a status read that
  refuses, saying how to register one, when no task is registered.
- ``attention run``'s ``systemd-run --user --unit=self-learn-run-<12 hex>``
  of a terminal running ``claude`` becomes a **session holder**: a small
  self-learn process in a visible console (a Windows Terminal tab through
  ``wt.exe``, or a console of its own through ``CREATE_NEW_CONSOLE``). The
  holder creates a named kill-on-close job, puts itself in it, and only then
  starts the installed ``claude.exe`` in its console, so Claude Code and
  everything it starts are in the job from their first instruction. Windows
  Terminal starts the tab's program itself (``wt.exe`` exits at once and may
  hand the tab to a Windows Terminal that is already running), which is why
  the job is made inside the tab by the holder, Claude Code's parent, and not
  by the command that ran ``wt.exe``. The holder holds the job's only
  handle: when the tab or window is closed, or the holder is ended, the
  system closes the handle and the job ends what is left, as systemd stops
  what is left of a transient unit whose main process exited. The job allows
  no breakaway, so nothing the session starts can leave it (a unit's cgroup
  is just as closed).
- The run record (``<cache>/attention/runs/<id>.json``) keeps the Linux
  ``unit`` and ``at`` and adds the job's name and the holder's and Claude
  Code's identities (PID, full image path, creation time).
- ``attention claim``'s ``/proc/self/cgroup`` read becomes: is this process
  in the job the item's run record names? (``IsProcessInJob``, which is
  true for a process in that job or in a job nested inside it.)
- ``attention stop``'s ``systemctl --user stop`` becomes terminating that
  job, bounded, and seeing it empty and both recorded processes gone. A job
  is acted on only through a handle opened by its recorded name after one of
  the recorded processes, opened and checked against its saved identity, is
  seen inside it; nothing is ever ended by a bare PID. A record whose
  identities predate this boot, or whose job no longer exists, is a closed
  terminal (the Linux "no longer active").
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence, cast

#: The kernel namespace of the run jobs: this logon session's own.
JOB_NAMESPACE = "Local\\"
#: How long one terminal attempt may take to show its holder's report.
READY_SECS = 15.0
#: How often the report and a job's emptiness are looked at.
POLL_SECS = 0.05
#: The bound of `attention stop` on the job (the Linux STOP_TIMEOUT_SECS).
STOP_SECS = 10.0
#: The exit status `attention stop` gives every process in the job.
STOPPED_EXIT = 0
#: The list view's bound on one Task Scheduler status read. Linux gives
#: `systemctl is-active` one second; a Task Scheduler query is a COM call
#: that can take longer on a cold machine, and a late answer is `unknown`.
STATUS_TIMEOUT_SECS = 2.0
#: Where `attention fix` points when no host task is registered.
REGISTER_HINT = "self-learn-install --register-host"
#: The packet's words for the "Restart self-learn" option on Windows.
FIX_DOES = "restarts self-learn's host task (Task Scheduler ends it, then starts it again)"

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


def host_status(home: Path) -> tuple[str, Any]:
    """``(task name, ServiceStatus)`` of this ledger's host task. Never
    raises: a failure of the lookup itself is ``unknown`` with the reason."""
    from .primitives import supervisor

    try:
        name = supervisor.host_name(home)
    except Exception as exc:  # noqa: BLE001 -- the list view never fails on the host check
        return "the self-learn host task", supervisor.ServiceStatus("unknown", f"{type(exc).__name__}: {exc}", None)
    try:
        return name, supervisor.status(name, timeout=STATUS_TIMEOUT_SECS)
    except Exception as exc:  # noqa: BLE001
        return name, supervisor.ServiceStatus("unknown", f"{type(exc).__name__}: {exc}", None)


#: What the owner is told about each state that makes the item.
_STATE_WORDS = {"stopped": "not running", "failed": "stopped after a failure"}


def broken_host_items(home: Path, ctx: Any) -> list[dict]:
    """``broken.host`` on Windows: the heartbeat stale past the bound (or
    missing) while the task is ``stopped`` or ``failed``. ``running``,
    ``missing`` and ``unknown`` make no item (module docstring)."""
    from datetime import datetime, timezone

    from . import attention, serve

    record = serve.read_heartbeat(ctx.cache)
    age = serve.heartbeat_age_secs(ctx.cache)
    if age is not None and age <= attention.HEARTBEAT_BROKEN_SECS:
        return []
    name, status = host_status(home)
    if status.state not in _STATE_WORDS:
        return []
    ts = (record or {}).get("ts")
    start = (attention._iso(datetime.fromtimestamp(float(ts), tz=timezone.utc))  # noqa: SLF001
             if isinstance(ts, (int, float)) else "never")
    return [attention._new_item(  # noqa: SLF001
        "broken.host", f"host@{start}",
        title="self-learn's host service has stopped",
        since=None if start == "never" else start,
        meanwhile="No nightly job runs until it is back; nothing is lost.",
        why=f"the Task Scheduler task {name} is {_STATE_WORDS[status.state]} and its heartbeat is "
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


def _identity_record(pid: int) -> dict[str, Any] | None:
    from .primitives import procs

    identity = procs.process_identity(pid)
    if identity is None:
        return None
    return {"pid": pid, "image": identity.image, "created": identity.created}


def _saved(raw: object) -> tuple[int, Any] | None:
    """``(pid, ProcessIdentity)`` from a record's identity, or ``None``."""
    from .primitives import procs

    if not isinstance(raw, dict):
        return None
    pid, image, created = raw.get("pid"), raw.get("image"), raw.get("created")
    if (not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or not isinstance(image, str)
            or not image or not isinstance(created, int) or isinstance(created, bool)):
        return None
    return pid, procs.ProcessIdentity(image=image, created=created)


def _members(record: dict) -> list[tuple[int, Any]]:
    return [m for m in (_saved(record.get("holder")), _saved(record.get("session"))) if m is not None]


def _job_name(record: dict, unit: str) -> str | None:
    job = record.get("job")
    if isinstance(job, str) and job.startswith(f"{JOB_NAMESPACE}{unit}-") and "\\" not in job[len(JOB_NAMESPACE):]:
        return job
    return None


# ------------------------------------------------------------ jobs


def _create_job(name: str) -> Any:
    """A new kill-on-close job named *name*, allowing no breakaway. A job of
    that name that already exists is refused (``winerror`` 183), never
    joined."""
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
    raw = create(None, name)
    error = ctypes.get_last_error()
    if not raw:
        raise OSError(None, f"CreateJobObjectW({name}) failed", None, error)
    job = cast(Any, pywintypes).HANDLE(raw)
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


def _member_in(job: Any, pid: int, identity: Any) -> bool:
    """Whether *pid* is still the saved *identity* (checked while a handle
    of ours pins the PID) and is in *job*."""
    import pywintypes
    import win32api
    import win32job

    from .primitives import procs

    try:
        process = cast(Any, win32api.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid))
    except pywintypes.error as exc:
        if exc.winerror in (ERROR_INVALID_PARAMETER, ERROR_ACCESS_DENIED):
            return False
        raise OSError(None, str(exc.strerror), None, exc.winerror) from exc
    try:
        if procs.process_identity(pid) != identity:
            return False
        with _os_errors():
            return bool(win32job.IsProcessInJob(process, job))
    finally:
        process.Close()


def _gone(pid: int, identity: Any) -> bool:
    from .primitives import procs

    return procs.process_identity(pid) != identity


def _inspect(record: dict, unit: str, access: int) -> tuple[str, Any]:
    """``(state, job handle or None)``. ``open``: the recorded job exists,
    is not empty, and a recorded process (this boot's, its identity checked)
    is in it; ``closed``: no such job, an empty one, or a record from before
    this boot (or no Windows launch at all); ``foreign``: a job of that name
    holds processes none of which is the recorded one. Raises ``OSError``
    when the job cannot be asked about."""
    from .primitives import procs

    name = _job_name(record, unit)
    members = _members(record)
    if name is None or not members:
        return "closed", None
    if any(procs.identity_predates_boot(identity) for _pid, identity in members):
        return "closed", None
    job = _open_job(name, access)
    if job is None:
        return "closed", None
    try:
        if _active(job) == 0:
            job.Close()
            return "closed", None
        if any(_member_in(job, pid, identity) for pid, identity in members):
            return "open", job
    except BaseException:
        job.Close()
        raise
    job.Close()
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


def session_open(record: dict | None, unit: str) -> bool:
    """`attention run`'s "is this approval's terminal still open?": ``False``
    when it cannot be asked, as on Linux (the launch then goes ahead; a job
    of the same name is never joined)."""
    if not isinstance(record, dict):
        return False
    try:
        state, job = _inspect(record, unit, JOB_OBJECT_QUERY)
    except OSError:
        return False
    if job is not None:
        job.Close()
    return state == "open"


def stop(record: dict, unit: str) -> bool:
    """End the recorded session through its job: ``True`` when it was
    running and is now gone, ``False`` when it had already closed. Raises
    :class:`SessionError` when the job is not the one self-learn opened,
    cannot be asked about, or is not seen empty with both recorded
    processes gone within :data:`STOP_SECS`."""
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


def caller_unit(record: dict | None, unit: str) -> str | None:
    """`attention claim`'s cgroup read on Windows: *unit* when this process
    is in the job the item's run record names (and that record is from this
    boot), else ``None``. Never raises: a claim that cannot tell is a claim
    from a session the page did not open."""
    if not isinstance(record, dict) or record.get("unit") != unit:
        return None
    try:
        state, job = _inspect(record, unit, JOB_OBJECT_QUERY)
        if job is None:
            return None
        try:
            inside = _self_in(job)
        finally:
            job.Close()
    except Exception:  # noqa: BLE001
        return None
    return unit if state == "open" and inside else None


# ------------------------------------------------------------ the terminal


def _known_local_appdata() -> str | None:
    try:
        from win32comext.shell import shell, shellcon

        return str(shell.SHGetKnownFolderPath(shellcon.FOLDERID_LocalAppData))
    except Exception:  # noqa: BLE001 -- no known folder: no store alias is trusted
        return None


def find_windows_terminal() -> str | None:
    """``wt.exe`` from a PATH folder (absolute, on a local drive; never the
    current folder: ``provider._windows_path_dirs``), or ``None``. Accepted:
    an ordinary file (a Windows Terminal unpacked onto PATH), or an
    app-execution alias (how the Store installs ``wt.exe``) only in the
    current user's own ``%LOCALAPPDATA%\\Microsoft\\WindowsApps`` as the
    known-folder API names it. Any other link (a symbolic link, a junction,
    an alias anywhere else) is passed over."""
    import ntpath

    from . import provider

    aliases = None
    local = _known_local_appdata()
    if local:
        aliases = ntpath.normcase(ntpath.normpath(ntpath.join(local, "Microsoft", "WindowsApps")))
    for directory in provider._windows_path_dirs():  # noqa: SLF001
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


def _start(argv: Sequence[str], *, flags: int, cwd: str | None) -> subprocess.Popen:
    """The one ``subprocess.Popen`` of this module (its bounded-children
    exemption names this function): a program started with *flags* and
    nothing redirected, so a console program shares the console it is given
    (its parent's, or the new one ``CREATE_NEW_CONSOLE`` makes). Only
    ``attention run`` and the holder call it, each with a fully qualified,
    checked program."""
    return subprocess.Popen(list(argv), cwd=cwd, creationflags=flags, close_fds=True)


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


def _write_spec(path: Path, spec: dict) -> None:
    """``<cache>/attention/runs/<id>/launch-<nonce>.json``: what the holder
    starts (cache, never ledger truth)."""
    from .primitives import fsops

    path.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(path, json.dumps(spec, sort_keys=True) + "\n", fsync=False)


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _end_late(job_name: str) -> None:
    """A terminal attempt that did not report in time: end its job if its
    holder made one after all (the holder never starts Claude Code past its
    deadline, so this ends at most a holder)."""
    try:
        job = _open_job(job_name, JOB_OBJECT_TERMINATE)
        if job is not None:
            try:
                _terminate(job)
            finally:
                job.Close()
    except OSError:
        pass


def launch(home: Path, item_id: str, *, args: Sequence[str], cwd: str) -> dict:
    """Open a visible terminal whose holder runs the installed ``claude.exe``
    with *args* in *cwd*, inside a named job; return the run record
    (``unit``, ``at``, ``job``, ``holder``, ``session``, ``terminal``).
    Windows Terminal first when ``wt.exe`` is found and the command line
    round-trips through it, else (or when it reported nothing in time) a
    console of its own. Raises :class:`SessionError` when no attempt opened."""
    from . import attention, provider
    from .primitives import chrono

    program, why = provider._installed_cli_path_windows()  # noqa: SLF001
    if program is None:
        raise SessionError(f"no installed claude.exe found ({why})")
    unit = attention.run_unit(item_id)
    folder = attention.cache_dir(home) / "attention" / "runs" / item_id
    wt = find_windows_terminal()
    failures: list[str] = []
    for terminal in (["wt"] if wt is not None else []) + ["console"]:
        nonce = uuid.uuid4().hex[:8]
        job = f"{JOB_NAMESPACE}{unit}-{nonce}"
        spec_path = folder / f"launch-{nonce}.json"
        ready = folder / f"ready-{nonce}.json"
        holder = [sys.executable, "-I", "-m", "self_learn.attention_windows", "hold", str(spec_path)]
        if terminal == "wt":
            assert wt is not None
            if not _wt_safe(holder):
                failures.append("Windows Terminal: the command line would not survive it (a % or a quote)")
                continue
            argv = wt_argv(wt, holder)
        else:
            argv = holder
        deadline = time.time() + READY_SECS
        _write_spec(spec_path, {"job": job, "program": program, "args": list(args), "cwd": cwd,
                                "ready": str(ready), "deadline": deadline})
        proc: subprocess.Popen | None = None
        try:
            if terminal == "wt":
                from .primitives import procs

                procs.spawn_detached(argv, cwd=cwd)
            else:
                proc = _start_console(argv, cwd=cwd)
        except OSError as exc:
            failures.append(f"{'Windows Terminal' if terminal == 'wt' else 'a new console'}: {exc}")
            continue
        report = None
        while time.time() < deadline + 1.0:
            report = _read_json(ready)
            if report is not None:
                break
            if proc is not None and proc.poll() is not None and proc.returncode != 0:
                report = _read_json(ready)
                break
            time.sleep(POLL_SECS)
        else:
            report = _read_json(ready)
        if report is None:
            _end_late(job)
            failures.append(f"{'Windows Terminal' if terminal == 'wt' else 'a new console'}: "
                            f"no session reported within {READY_SECS:g} s")
            continue
        if isinstance(report.get("error"), str):
            raise SessionError(report["error"])
        if _saved(report.get("holder")) is None or _saved(report.get("session")) is None:
            _end_late(job)
            failures.append(f"{terminal}: the holder's report names no session")
            continue
        return {"unit": unit, "at": chrono.now_iso(), "job": job, "holder": report["holder"],
                "session": report["session"], "terminal": terminal}
    raise SessionError("; ".join(failures) or "no terminal could be opened")


def run_item(home: Path, item: dict, item_id: str, *, args: list[str], plan: object,
             login: bool, brief: Path | None) -> Any:
    """``attention_answers._run_item``'s launch on Windows: the same
    refusals, record and sentences as the ``systemd-run`` launch (an open
    terminal for this approval is not opened twice; a failed launch is exit
    3 with the reason), the session held in a named job instead of a unit."""
    from . import attention_answers as answers

    unit = attention_unit(item_id)
    brief_text = str(brief) if brief is not None else None
    if session_open(_run_record(home, item_id), unit):
        if login:
            # Linux: systemd refuses a second unit of the same name, and the
            # launch fails with its words; here the open job says so.
            return answers.RunResult(answers.EXIT_REFUSED, "the login terminal did not open: the "
                                     "one opened for it earlier is still open", unit=unit)
        return answers.RunResult(answers.EXIT_REFUSED, answers.ALREADY_OPEN_MESSAGE, unit=unit,
                                 brief=brief_text, already_open=True)
    cwd = answers._working_directory(plan if isinstance(plan, dict) else None)  # noqa: SLF001
    try:
        record = launch(home, item_id, args=args, cwd=cwd)
    except SessionError as exc:
        what = "the login terminal" if login else "the terminal"
        return answers.RunResult(answers.EXIT_REFUSED, f"{what} did not open: {exc}", brief=brief_text)
    write_run_record(home, item_id, record)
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


def write_run_record(home: Path, item_id: str, record: dict) -> None:
    """``<cache>/attention/runs/<id>.json`` on Windows: the Linux ``{unit,
    at}`` plus the job and the identities (cache only)."""
    from . import attention
    from .primitives import fsops

    target = attention.cache_dir(home) / "attention" / "runs" / f"{item_id}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(target, json.dumps(record, sort_keys=True) + "\n", fsync=False)


def write_claim(home: Path, item_id: str, session: str, unit: str | None) -> None:
    """``<cache>/attention/claims/<id>.json`` on Windows, the Linux shape
    ``{session, at, unit}`` (cache only; 2-hour TTL)."""
    from . import attention
    from .primitives import chrono, fsops

    target = attention.cache_dir(home) / "attention" / "claims" / f"{item_id}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(target, json.dumps({"session": session, "at": chrono.now_iso(), "unit": unit}) + "\n",
                       fsync=False)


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


def _write_ready(path: Path, report: dict) -> None:
    """The holder's report beside its spec (cache only)."""
    from .primitives import fsops

    fsops.atomic_write(path, json.dumps(report, sort_keys=True) + "\n", fsync=False)


def hold(spec_path: Path) -> int:
    """The session holder (module docstring): make the job, join it, start
    Claude Code in this console, report both identities, wait for it to end.
    Ctrl+C and Ctrl+Break belong to Claude Code; the holder ignores them so
    an interrupt never closes the job under the session."""
    import win32api
    import win32job

    spec = _read_json(spec_path)
    if spec is None or not isinstance(spec.get("ready"), str):
        print(f"self-learn: no usable launch description at {spec_path}", file=sys.stderr)
        return 64
    ready = Path(spec["ready"])

    def refuse(message: str, code: int) -> int:
        try:
            _write_ready(ready, {"error": message})
        except OSError:
            pass
        print(f"self-learn: {message}", file=sys.stderr)
        return code

    job_name, program, args, cwd = spec.get("job"), spec.get("program"), spec.get("args"), spec.get("cwd")
    deadline = spec.get("deadline")
    if (not isinstance(job_name, str) or not isinstance(program, str) or not os.path.isabs(program)
            or not isinstance(args, list) or not all(isinstance(a, str) for a in args)
            or not isinstance(cwd, str) or not isinstance(deadline, (int, float))):
        return refuse("the launch description is malformed", 64)
    if program.lower().rstrip(". ").endswith((".bat", ".cmd")):
        return refuse(f"{program} is a batch shim, which self-learn never runs", 64)
    if time.time() > deadline:
        return 70  # too late: the launcher has given up on this attempt
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    sigbreak = getattr(signal, "SIGBREAK", None)
    if sigbreak is not None:
        signal.signal(sigbreak, signal.SIG_IGN)
    try:
        job = _create_job(job_name)
    except OSError as exc:
        if getattr(exc, "winerror", None) == ERROR_ALREADY_EXISTS:
            return refuse("a terminal for this approval is already open", 73)
        return refuse(f"the session's job could not be made: {exc}", 70)
    # From here the handle is never closed by this process: the kernel closes
    # it once the holder has exited (with its own exit status), and the job
    # then ends whatever is left in it. Closing it while the holder is in the
    # job would end the holder itself before it could report.
    handle = job.Detach()
    try:
        with _os_errors():
            win32job.AssignProcessToJobObject(handle, win32api.GetCurrentProcess())
    except OSError as exc:
        return refuse(f"the holder could not join the session's job: {exc}", 70)
    if time.time() > deadline:
        return 70
    try:
        child = _start([program, *args], flags=0, cwd=cwd)
    except OSError as exc:
        win32api.CloseHandle(handle)  # BREAK M4: the job closes under the holder
        return refuse(f"{program} did not start: {exc}", 70)
    holder, session = _identity_record(os.getpid()), _identity_record(child.pid)
    if holder is None or session is None:
        # Reported first; then this process exits and the job ends the
        # session: an unidentified session is never left running.
        if child.poll() is not None:
            return refuse(f"{program} exited at once (exit status {child.returncode})", 70)
        return refuse("the started session could not be identified", 70)
    _write_ready(ready, {"holder": holder, "session": session, "job": job_name})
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
