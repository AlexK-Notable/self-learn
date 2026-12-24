"""The background host (``serve``) on Windows.

Imported only inside ``if os.name == "nt":`` branches of ``serve`` and
``cli`` (and by tests): on Linux no CLI process loads it. The pywin32
imports are inside the functions that need them, so the logic can be
driven with fakes on any platform.

On Windows the host runs under the ``self-learn-supervise`` launcher
(``primitives.supervisor``), started at logon by Task Scheduler, or by hand
in a terminal. There is no in-place exec, no service manager sending
SIGTERM and no unit environment file, so this module supplies:

- **Stopping.** The launcher's stop event, Ctrl+C and Ctrl+Break, the
  console's close event, and a stop request ``serve --stop`` writes (below).
  Each sets the flag SIGTERM sets on Linux: a job that has started runs to
  its end, no further tick starts, and the host exits 0, which the launcher
  treats as clean. An external stop always wins over a restart: it is
  sampled again after the ``uv sync``, after the import check and just
  before the host would exit 75.
- **Restarting.** The Linux checks run unchanged; then the host stops the
  loop and exits ``supervisor.RESTART_REQUESTED_EXIT`` (75). For a restart
  request it first writes the request's id to the handoff file its launcher
  named; only a launcher that saw this host exit 75 reads that file, and it
  passes the id to the next image's environment once, as the exec's
  environment does on Linux. A ``restarting`` record found on an ordinary
  start is reported as interrupted. Restart and the launcher's stop event
  are accepted only from the launcher that is one of this host's nearest
  ancestors (verified by process id and creation time); a host started by
  hand refuses a restart, before any sync, and keeps running.
- **The stop request file.** ``serve --stop`` writes one small JSON object
  (format version, time, id, the full canonical ledger identity) into a
  per-user control folder verified private like the CLI's other private
  folders (``fsops.ensure_private_parent``). The host claims a waiting file
  by renaming it to a unique name before reading it, reads at most
  :data:`STOP_REQUEST_MAX_BYTES`, and applies one schema at start and in
  the loop. Anything malformed, oversized, undecodable, dated in the
  future or meant for another ledger is discarded with a log line and never
  stops or crashes the host. A request older than this host's start and
  older than :data:`STOP_REQUEST_MAX_AGE_SECS` is discarded whenever it is
  read; a request made while this host runs is honoured however long its
  current job takes.
- One stderr line at start when the embedding key is absent.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import signal
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from . import serve
from .primitives import fsops, names, procs, supervisor
from .primitives import _supervisor_tasks as tasks

#: The per-user control folder under the runtime root (the application
#: cache root when there is no runtime folder), verified private.
CONTROL_DIR = "serve-control"
#: Format version of a stop request.
STOP_REQUEST_VERSION = 1
#: A stop request is a few dozen bytes; a larger file is not one.
STOP_REQUEST_MAX_BYTES = 4096
#: A request older than this AND older than the host reading it is stale.
STOP_REQUEST_MAX_AGE_SECS = 600.0
#: A request dated further ahead than this is malformed (clock skew allowed).
STOP_REQUEST_FUTURE_SECS = 300.0
#: A claim file left by a host that died between claiming and removing it.
STALE_CLAIM_SECS = 60.0
#: How long a console close event holds the process for the loop to end.
#: Windows ends a console process about five seconds after CTRL_CLOSE_EVENT
#: whatever its handler does, so a job running then is cut off. For logoff
#: and shutdown Windows does not call the handler of a process that has
#: loaded user32 (pywin32 does), so the host gets no event at all there.
CONSOLE_DEADLINE_SECS = 4.5
#: CTRL_CLOSE_EVENT, CTRL_LOGOFF_EVENT, CTRL_SHUTDOWN_EVENT (wincon.h).
CONSOLE_STOP_EVENTS = frozenset({2, 5, 6})
#: How many hops up the process tree the launcher may be: the host's parent
#: is the launcher, or a console-script trampoline and a virtual
#: environment's python redirector between them.
LAUNCHER_HOPS = 4
#: The launcher's variables, removed from this process's environment at
#: start so no detached work the host starts inherits them.
LAUNCHER_VARIABLES = (supervisor.STOP_EVENT_ENV, tasks.LAUNCHER_ENV, tasks.HANDOFF_ENV)

#: uv's words when it cannot replace or remove a file: ERROR_SHARING_VIOLATION
#: (32) means another process holds it; ERROR_ACCESS_DENIED (5) may.
_SHARING = re.compile(r"os error 32\b|being used by another process", re.IGNORECASE)
_DENIED = re.compile(r"os error 5\b|access is denied", re.IGNORECASE)


def log(message: str) -> None:
    try:
        print(f"serve: {message}", file=sys.stderr)
    except Exception:  # noqa: BLE001 -- a log line never widens anything
        pass


# ------------------------------------------------------------ stop requests


def ledger_identity(home: Path | str) -> str:
    """The full canonical identity of the ledger at *home* (the key the
    host task's name is derived from)."""
    return names.registration_key(Path(os.path.abspath(Path(home).expanduser())))


def control_dir() -> Path:
    return names.runtime_root(fallback=names.cache_root) / CONTROL_DIR


def stop_path(identity: str) -> Path:
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]
    return control_dir() / f"stop-{digest}.json"


def request_stop(home: Path | str, cache_dir: Path) -> dict[str, Any]:
    """``serve --stop``: ask the running host of the ledger at *home* to stop
    between jobs. Writes the request only while that host's heartbeat is
    fresh: a request nobody is running to take would stop the next host to
    start within :data:`STOP_REQUEST_MAX_AGE_SECS`."""
    if not serve.heartbeat_is_fresh(cache_dir):
        return {"requested": False,
                "reason": "no host is running for this ledger (its heartbeat is missing or stale)"}
    record = serve.read_heartbeat(cache_dir) or {}
    identity = ledger_identity(home)
    path = stop_path(identity)
    fsops.ensure_private_parent(path.parent)
    request = {"v": STOP_REQUEST_VERSION, "requested_at": time.time(), "id": uuid.uuid4().hex,
               "ledger": identity}
    fsops.private_write(path, json.dumps(request))
    return {"requested": True, "id": request["id"], "host_pid": record.get("pid")}


def check_request(data: bytes, *, identity: str, started_at: float,
                  now: float) -> tuple[dict[str, Any] | None, str]:
    """The request in *data*, or ``None`` and why it is discarded. One
    schema for every read. Never raises."""
    try:
        if len(data) > STOP_REQUEST_MAX_BYTES:
            return None, f"it is larger than {STOP_REQUEST_MAX_BYTES} bytes"
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return None, "it is not UTF-8 text"
        try:
            request = json.loads(text)
        except (ValueError, RecursionError):
            return None, "it is not JSON"
        if not isinstance(request, dict) or set(request) != {"v", "requested_at", "id", "ledger"}:
            return None, "it is not a stop request"
        if type(request["v"]) is not int or request["v"] != STOP_REQUEST_VERSION:
            return None, "its format version is unknown"
        at = request["requested_at"]
        if isinstance(at, bool) or not isinstance(at, (int, float)):
            return None, "its time is not a number"
        at = float(at)
        if not math.isfinite(at) or at <= 0:
            return None, "its time is not a positive finite number"
        if serve._restart_id(request["id"]) is None:
            return None, "its id is not a safe identifier"
        if request["ledger"] != identity:
            return None, "it is for another ledger"
        if at > now + STOP_REQUEST_FUTURE_SECS:
            return None, "it is dated in the future"
        if at < started_at and now - at > STOP_REQUEST_MAX_AGE_SECS:
            return None, (f"it is older than this host and more than "
                          f"{STOP_REQUEST_MAX_AGE_SECS:g} s old")
        return request, ""
    except (OverflowError, TypeError, ValueError) as exc:
        return None, f"it could not be read ({type(exc).__name__})"


class StopRequests:
    """This host's stop request file: claimed by an atomic rename to a
    unique name, then read, checked and removed."""

    def __init__(self, home: Path | str, started_at: float) -> None:
        self.identity = ledger_identity(home)
        self.path = stop_path(self.identity)
        self.started_at = started_at
        self._failed = False

    def take(self) -> dict[str, Any] | None:
        """A valid waiting request (removed), or ``None``. A file that cannot
        be claimed right now (its writer still holds it) is left for the next
        check; one that cannot be used is removed with a log line. Never
        raises."""
        try:
            if not self.path.exists():
                return None
            fsops.ensure_private_parent(self.path.parent)
            claim = self.path.with_name(f"{self.path.stem}.claim-{uuid.uuid4().hex}")
            try:
                os.rename(self.path, claim)
            except FileNotFoundError:
                return None
            except OSError:
                return None  # held open for a moment by its writer: the next check claims it
            try:
                with open(claim, "rb") as fh:
                    data = fh.read(STOP_REQUEST_MAX_BYTES + 1)
            finally:
                _discard(claim)
            request, why = check_request(data, identity=self.identity, started_at=self.started_at,
                                         now=time.time())
            if request is None:
                log(f"discarded a stop request: {why}.")
            return request
        except Exception as exc:  # noqa: BLE001 -- a bad request never stops or crashes a host
            if not self._failed:  # once, not at every check
                log(f"could not read a stop request ({serve._short_cause(exc)}); ignored.")
            self._failed = True
            return None

    def drop_stale_claims(self) -> None:
        """Claim files left by a host that died between claiming and removing."""
        try:
            cutoff = time.time() - STALE_CLAIM_SECS
            for old in self.path.parent.glob(f"{self.path.stem}.claim-*"):
                try:
                    if old.stat().st_mtime < cutoff:
                        _discard(old)
                except OSError:
                    pass
        except OSError:
            pass


def _discard(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


# ----------------------------------------------------------- the launcher


def _launcher_claimed(raw: str | None) -> tuple[int, int] | None:
    """``(pid, creation time)`` from the launcher's ``<pid>:<created>``."""
    match = re.fullmatch(r"([0-9]{1,10}):([0-9]{1,20})", raw or "")
    return (int(match.group(1)), int(match.group(2))) if match else None


def _parent_map() -> dict[int, int]:
    from .primitives import _procs_windows

    # Defined only in the Windows view of the module.
    return dict(getattr(_procs_windows, "_process_parents")())


def launcher_verified(raw: str | None = None) -> bool:
    """Whether the launcher named by *raw*, its ``<pid>:<created>`` (default:
    the environment's ``tasks.LAUNCHER_ENV``, which :meth:`WindowsHost.start`
    removes), is one of this process's nearest :data:`LAUNCHER_HOPS`
    ancestors under the creation time it recorded. Each link is checked by
    creation time (a parent is never younger than its child), so a reused
    process id cannot pass."""
    claimed = _launcher_claimed(os.environ.get(tasks.LAUNCHER_ENV) if raw is None else raw)
    if claimed is None:
        return False
    launcher_pid, launcher_created = claimed
    try:
        me = procs.process_identity(os.getpid())
        if me is None or me.created is None:
            return False
        parents = _parent_map()
        child, born = os.getpid(), me.created
        for _ in range(LAUNCHER_HOPS):
            parent = parents.get(child)
            if parent is None or parent <= 0:
                return False
            found = procs.process_identity(parent)
            if found is None or found.created is None or found.created > born:
                return False
            if parent == launcher_pid:
                return found.created == launcher_created
            child, born = parent, found.created
    except OSError:
        return False
    return False


# ------------------------------------------------------------- the host


class WindowsHost:
    """What one Windows ``run_forever`` holds."""

    def __init__(self, home: Path, cache_dir: Path, stop: threading.Event, *,
                 tick_secs: float | None) -> None:
        self.home = home
        self.cache_dir = cache_dir
        self.stop = stop
        self.tick_secs = tick_secs
        self.started_at = time.time()
        self.requests = StopRequests(home, self.started_at)
        self.supervised = False
        self.relaunch = False
        self.external = False
        self.handoff: Path | None = None
        self.restart_request: str | None = None
        self.event: Any = None
        self._quit: Any = None
        self._thread: threading.Thread | None = None
        self._previous: dict[int, Any] = {}
        self._console_installed = False
        # One bound method: pywin32 removes a console handler only when
        # given the very object it registered.
        self._console_handler = self._console

    # -- external stops

    def stop_from_outside(self, why: str | None = None) -> None:
        self.external = True
        self.stop.set()
        if why:
            log(why)

    def _signal(self, signum: int, frame: Any) -> None:  # noqa: ARG002
        self.stop_from_outside()

    def take_request(self) -> bool:
        request = self.requests.take()
        if request is None:
            return False
        serve._append_serve_journal(self.cache_dir, {"status": "stop-requested", "id": request["id"]})
        self.stop_from_outside("a stop was requested (serve --stop); stopping between jobs.")
        return True

    def stopping(self) -> bool:
        """Sample every external stop now: the flag, the request file and
        the launcher's event."""
        if self.external:
            return True
        if self.take_request():
            return True
        if self.event is not None and self._event_signalled():
            self.stop_from_outside("the launcher asked this host to stop; stopping between jobs.")
            return True
        return False

    # -- the launcher's event (seams: _open_event, _new_quit, _poll, _wait, _set_quit, _close_handle)

    def _open_event(self, name: str) -> Any:
        import pywintypes
        import win32con
        import win32event

        try:
            return win32event.OpenEvent(win32con.SYNCHRONIZE, False, name)
        except pywintypes.error as exc:
            raise OSError(0, exc.strerror, name, exc.winerror) from exc

    def _new_quit(self) -> Any:
        import win32event

        return win32event.CreateEvent(None, True, False, None)

    def _poll(self) -> bool:
        """Whether the launcher's event is set now (no wait)."""
        import win32event

        return win32event.WaitForSingleObject(self.event, 0) == win32event.WAIT_OBJECT_0

    def _wait(self) -> str:
        """Block until the launcher's event or this host's quit event:
        ``launcher`` or ``quit``."""
        import win32event

        rc = win32event.WaitForMultipleObjects([self.event, self._quit], False, win32event.INFINITE)
        return "launcher" if rc == win32event.WAIT_OBJECT_0 else "quit"

    def _set_quit(self) -> None:
        import win32event

        win32event.SetEvent(self._quit)

    def _close_handle(self, handle: Any) -> None:
        import win32api

        win32api.CloseHandle(handle)

    def _event_signalled(self) -> bool:
        try:
            return self._poll()
        except Exception:  # noqa: BLE001 -- a failed sample is not a stop
            return False

    def _watch(self) -> None:
        try:
            if self._wait() == "launcher":
                self.stop_from_outside("the launcher asked this host to stop; stopping between jobs.")
        except Exception as exc:  # noqa: BLE001 -- the loop and the other stop paths go on
            log(f"stopped waiting for the launcher's stop event ({serve._short_cause(exc)}).")

    def _attach_launcher(self, name: str | None, identity: str | None, handoff: str | None) -> None:
        if not name:
            return
        if not launcher_verified(identity or ""):
            log("the launcher named in this host's environment is not its parent; "
                "it runs as if started by hand (no restart, no launcher stop).")
            return
        try:
            self.event = self._open_event(name)
        except OSError as exc:
            log(f"the launcher's stop event could not be opened ({serve._short_cause(exc)}); "
                "it runs as if started by hand.")
            return
        self.supervised = True
        self.handoff = Path(handoff) if handoff else None
        if self._event_signalled():  # already set before this host got here
            self.stop_from_outside("the launcher asked this host to stop; stopping between jobs.")
            return
        self._quit = self._new_quit()
        self._thread = threading.Thread(target=self._watch, name="serve-stop-event", daemon=True)
        self._thread.start()

    # -- start and close

    def start(self, handler: Callable[[int, Any], None]) -> None:
        values = {key: os.environ.pop(key, None) for key in LAUNCHER_VARIABLES}
        self.requests.drop_stale_claims()
        self.take_request()
        self._attach_launcher(values[supervisor.STOP_EVENT_ENV], values[tasks.LAUNCHER_ENV],
                              values[tasks.HANDOFF_ENV])
        # Ctrl+C and Ctrl+Break count as stops from outside (a restart then
        # exits 0, not 75). run_forever's own finally puts SIGINT back;
        # close() puts SIGBREAK back.
        for name in ("SIGINT", "SIGBREAK"):
            number = getattr(signal, name, None)
            if number is None:
                continue
            try:
                previous = signal.signal(number, self._signal)
            except (OSError, ValueError):
                continue  # not the main thread
            if name == "SIGBREAK":
                self._previous[number] = previous
        try:
            import win32api

            win32api.SetConsoleCtrlHandler(self._console_handler, True)
            self._console_installed = True
        except Exception as exc:  # noqa: BLE001 -- a missing console handler only loses close events
            log(f"no console close handler ({serve._short_cause(exc)}).")

    def _console(self, ctrl_type: int) -> bool:
        """Close (and, where Windows delivers them, logoff and shutdown):
        stop, then hold. Windows ends the process as soon as this returns,
        so it never returns before Windows' own deadline: the host's normal
        exit, its cleanup included, ends the process first whenever the
        running job finishes in time. A job still running at the deadline is
        cut off (see :data:`CONSOLE_DEADLINE_SECS`)."""
        if ctrl_type not in CONSOLE_STOP_EVENTS:
            return False  # Ctrl+C and Ctrl+Break: the SIGINT and SIGBREAK handlers
        self.stop_from_outside()
        time.sleep(CONSOLE_DEADLINE_SECS)
        return True

    def close(self) -> None:
        """Undo :meth:`start`; the flags stay for :meth:`exit_code`. A host
        about to exit 75 samples every stop once more first, while the
        launcher's event is still open."""
        if self.relaunch:
            self.stopping()
        for number, previous in self._previous.items():
            try:
                signal.signal(number, previous)
            except (OSError, ValueError):
                pass
        self._previous.clear()
        steps: list[tuple[str, Callable[[], None]]] = []
        if self._console_installed:
            steps.append(("the console handler", self._remove_console_handler))
        if self._quit is not None:
            steps.append(("the stop event's watcher", self._end_watcher))
        if self.event is not None:
            steps.append(("the launcher's stop event", lambda: self._close_handle(self.event)))
        for what, step in steps:  # each one tried: one failure never leaves the others
            try:
                step()
            except Exception as exc:  # noqa: BLE001 -- the process is ending
                log(f"could not release {what} ({serve._short_cause(exc)}).")
        self._console_installed = False
        self._quit = None
        self.event = None

    def _remove_console_handler(self) -> None:
        import win32api

        win32api.SetConsoleCtrlHandler(self._console_handler, False)

    def _end_watcher(self) -> None:
        try:
            self._set_quit()
            if self._thread is not None:
                self._thread.join(5)
        finally:
            self._close_handle(self._quit)

    # -- restart

    def overrides(self, request_id: str | None) -> bool:
        """An external stop wins over a restart: when one is there, settle
        the restart request (if any) as refused and say so."""
        if not (self.stop.is_set() or self.stopping()):
            return False
        self.stop_from_outside()
        if request_id is not None:
            settle_refused(self.cache_dir, request_id, "the host was asked to stop")
        return True

    def relaunch_now(self, request_id: str | None) -> None:
        if not self.supervised:
            raise OSError(relaunch_refusal())
        if self.overrides(request_id):
            return
        self.restart_request = request_id
        if request_id is not None and self.handoff is not None:
            try:
                fsops.atomic_write(self.handoff, request_id, fsync=False, preserve_mode=False)
            except OSError as exc:
                log(f"could not hand the restart request to the launcher ({serve._short_cause(exc)}); "
                    "the next image will report it interrupted.")
        self.relaunch = True
        self.stop.set()

    def exit_code(self) -> int:
        if not self.relaunch:
            return 0
        if self.external or self.stopping():
            if self.handoff is not None:
                _discard(self.handoff)
            if self.restart_request is not None:
                settle_refused(self.cache_dir, self.restart_request, "the host was asked to stop")
            log("a stop came during the restart; exiting cleanly instead.")
            return 0
        log(f"exiting with code {supervisor.RESTART_REQUESTED_EXIT} so the launcher starts "
            "the host again.")
        return supervisor.RESTART_REQUESTED_EXIT


def settle_refused(cache_dir: Path, request_id: str, why: str) -> None:
    serve._append_serve_journal(cache_dir, {"status": "reexec-refused", "error": why,
                                            "request_id": request_id})
    try:
        serve._finish_restart(cache_dir, request_id, "refused", why)
    except OSError as exc:
        log(f"could not record the refused restart ({serve._short_cause(exc)}).")


#: The Windows host of the ``run_forever`` running (or that last ran) here.
_host: WindowsHost | None = None


def host_start(home: Path, cache_dir: Path, stop: threading.Event,
               handler: Callable[[int, Any], None], *, tick_secs: float | None) -> None:
    global _host
    _host = WindowsHost(Path(home), cache_dir, stop, tick_secs=tick_secs)
    _host.start(handler)
    note_missing_key()


def host_close() -> None:
    if _host is not None:
        _host.close()


def exit_code() -> int:
    return _host.exit_code() if _host is not None else 0


def stop_wanted(cache_dir: Path, stop: threading.Event) -> bool:
    """A waiting stop request sets the stop flag. Whether the loop must stop.
    Called after each tick and about once a second while the loop waits, so
    it also keeps the heartbeat fresh between ticks (:func:`_beat`)."""
    if _host is not None:
        _host.take_request()
        _beat(cache_dir)
    return stop.is_set()


#: A waiting host rewrites its heartbeat once it is older than this share
#: of a tick.
BEAT_SHARE = 0.25


def _beat(cache_dir: Path) -> None:
    """Rewrite the heartbeat with what it already says (no job running).

    The loop writes the heartbeat at the end of a tick and then waits a whole
    tick, so without this, for a moment every tick (until the next tick's
    first write) the heartbeat is older than one tick and the host reads as
    gone: `serve --stop` refuses and the watchdog would start a detached run
    beside this host. Only the waiting loop beats, so a host stuck anywhere
    else still goes stale. A record another process wrote is left alone.
    Never raises."""
    try:
        record = serve.read_heartbeat(cache_dir)
        if record is None or record.get("pid") != os.getpid() or "running" in record:
            return
        tick = record.get("tick_secs")
        tick = tick if isinstance(tick, (int, float)) and tick > 0 else serve.DEFAULT_TICK_SECS
        age = serve.heartbeat_age_secs(cache_dir)
        if age is None or age < tick * BEAT_SHARE:
            return
        serve.write_heartbeat(cache_dir, pid=os.getpid(), next_job=record.get("next_job"),
                              next_runs=record.get("next"), tick_secs=tick)
    except Exception:  # noqa: BLE001 -- a heartbeat never widens anything
        pass


def relaunching() -> bool:
    return _host is not None and _host.relaunch


def relaunch_refusal() -> str | None:
    """Why no one would start this host again, or ``None`` under its launcher."""
    if _host is None or not _host.supervised:
        return ("this host was started by hand, not by the self-learn-supervise launcher, so "
                "nothing would start it again; stop it and run `self-learn serve` again")
    return None


def stop_overrides(cache_dir: Path, request_id: str | None) -> bool:  # noqa: ARG001
    return _host is not None and _host.overrides(request_id)


def relaunch(env: dict[str, str]) -> None:
    """In place of ``os.execve``. The caller has checked no job runs."""
    if _host is None:
        raise OSError(relaunch_refusal())
    _host.relaunch_now(env.get(serve._RESTART_ID_ENV))


def recover_restart(cache_dir: Path) -> None:
    """Before ``serve._recover_restart``'s Linux code: a restart id in the
    environment counts only from a verified launcher (which passes it only
    after it saw the previous image exit 75); a claimed request whose result
    still says ``restarting`` with no such id was interrupted."""
    if os.environ.get(serve._RESTART_ID_ENV) and not launcher_verified():  # before start() pops it
        os.environ.pop(serve._RESTART_ID_ENV, None)
    passed = serve._restart_id(os.environ.get(serve._RESTART_ID_ENV))
    try:
        data = json.loads((cache_dir / "serve.restart.claimed").read_text(encoding="utf-8"))
        request_id = serve._restart_id(data.get("id")) if isinstance(data, dict) else None
        if request_id is None or request_id == passed:
            return
        result = json.loads(serve._restart_result_path(cache_dir, request_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(result, dict) and result.get("status") == "restarting":
        serve._restart_result(cache_dir, request_id, "refused",
                              "interrupted: the host exited for this restart, but no launcher "
                              "started it again with the request")


# ------------------------------------------------------------- uv sync


def sync_venv(project: Path, timeout: float) -> tuple[bool, str]:
    """``serve._sync_venv`` on Windows: the same ``uv sync --project
    <project> --inexact``. ``uv`` is ``UV`` when set, else looked up on PATH
    only (never the working folder). The heartbeat stays fresh while it runs,
    so ``serve --stop`` keeps working. Windows refuses to replace a program
    or a loaded module that a running process holds; the failure says what
    uv said and what may cause it."""
    import subprocess

    explicit = os.environ.get("UV")
    uv = explicit or "uv"
    keep = (serve._RunningHeartbeat(_host.cache_dir, pid=os.getpid(), job="uv sync",
                                    tick_secs=_host.tick_secs)
            if _host is not None else None)
    try:
        if keep is not None:
            keep.__enter__()
        try:
            proc = procs.run_bounded([uv, "sync", "--project", str(project), "--inexact"],
                                     timeout=timeout)
        finally:
            if keep is not None:
                keep.__exit__(None, None, None)
    except FileNotFoundError:
        if explicit:
            return False, f"the `uv` named by UV ({explicit}) does not exist"
        return False, "no `uv` on PATH to sync the venv with (UV is not set)"
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"{uv}: {serve._short_cause(exc)}"
    if proc.returncode == 0:
        return True, ""
    output = f"{proc.stderr or ''}\n{proc.stdout or ''}"
    tail = (proc.stderr or proc.stdout or "").strip().splitlines()
    said = (tail[-1] if tail else f"uv sync exit {proc.returncode}")[:240]
    if _SHARING.search(output):
        said = ("a file is in use by another process, likely a running self-learn process (stop "
                "the host task, the web UI and Claude sessions, run `uv sync`, start the host "
                f"again); uv: {said}")
    elif _DENIED.search(output):
        said = ("access was denied: a file may be in use by a running self-learn process, or the "
                f"environment may not be writable by this user; uv: {said}")
    return False, said


# ------------------------------------------------------------- doctor


#: How long the doctor's host row may wait for Task Scheduler's answer.
DOCTOR_STATUS_SECS = 5.0


def doctor_no_heartbeat(home: Path | str, cache_dir: Path) -> tuple[str, str] | None:
    """The doctor's ``serve`` row on Windows when no heartbeat could be read:
    ``(verdict, detail)`` from the host task's registration, the Windows
    counterpart of the Linux "is the unit linked" check; ``None`` when a
    heartbeat was read (the shared stale/fresh logic then decides). Reads
    only: one bounded Task Scheduler query, never a write, never raises."""
    if serve.read_heartbeat(cache_dir) is not None:
        return None
    try:
        name = supervisor.host_name(home)
        found = supervisor.status(name, timeout=DOCTOR_STATUS_SECS)
    except Exception as exc:  # noqa: BLE001 -- a status view never raises
        return "WARN", f"could not ask Task Scheduler about the host task ({serve._short_cause(exc)})"
    if found.state == "unknown":
        return "WARN", f"could not ask Task Scheduler about the host task {name} ({found.raw})"
    if found.state == "missing":
        return "SKIP", (f"no host task is registered for this ledger on this machine ({name}); "
                        "`self-learn-install --register-host` registers it, or run "
                        "`self-learn serve` in a terminal")
    exists = serve.heartbeat_path(cache_dir).is_file()
    seen = ("its heartbeat file exists and could not be parsed -- is `self-learn serve` writing "
            "a valid one?" if exists else "no heartbeat was ever seen -- is `self-learn serve` running?")
    result = "" if found.last_result is None else f", last result {found.last_result}"
    return "FAIL", f"the host task {name} is registered ({found.state}{result}) but {seen}"


def doctor_stale(home: Path | str) -> tuple[str | None, str]:
    """What the doctor's ``serve`` row adds on Windows when the heartbeat is
    stale (S-201): ``(verdict, text)``. With no host task registered the old
    heartbeat is a leftover (an uninstalled host, or a ``serve`` once run by
    hand), so the verdict is ``SKIP`` and the text is the whole detail.
    Otherwise the verdict is ``None`` (the row stays FAIL) and the text names
    the task's state as Task Scheduler gives it and its last result. One
    bounded read; never raises; ``(None, "")`` when Task Scheduler could not
    be asked."""
    try:
        name = supervisor.host_name(home)
        found = supervisor.status(name, timeout=DOCTOR_STATUS_SECS)
    except Exception:  # noqa: BLE001 -- a status view never raises
        return None, ""
    if found.state == "unknown":
        return None, ""
    if found.state == "missing":
        return "SKIP", (f"no host task is registered for this ledger on this machine ({name}) and the "
                        "last heartbeat is old: no host runs here; `self-learn-install --register-host` "
                        "registers one, or run `self-learn serve` in a terminal")
    result = "" if found.last_result is None else f", last result {found.last_result}"
    return None, f"; the host task {name} is {found.state} ({found.raw}{result})"


# --------------------------------------------------------- embedding key


def note_missing_key() -> None:
    """Once per start: a scheduled task carries no secrets and Windows has no
    unit environment file, so the embedding key reaches the host only as a
    user environment variable the launcher started with. Never prints a
    value. Never raises."""
    try:
        from .index import gemini, registry

        if (os.environ.get(registry.PROVIDER_ENV) or "").lower() == "none" or gemini.key_present():
            return
    except Exception:  # noqa: BLE001 -- a hint never widens anything
        return
    log("no SELF_LEARN_GEMINI_API_KEY or GEMINI_API_KEY in this host's environment, so the "
        "lesson index is word search only. On Windows set the key as a user environment "
        "variable, then stop and start the host task so its launcher starts with it.")
