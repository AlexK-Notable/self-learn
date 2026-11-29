"""self-learn-trayicon: the self-learn tray icon on Windows (S-195).

The Windows counterpart of ``scripts/self-learn-tray``, which stays the Linux
tray. It shows what ``self-learn attention --json`` says: idle (grey, always
shown), new (a flagged decided item you have not seen), needs-you, or broken.
A left click (or the menu's default item, "Open the inbox") opens the inbox
through the opener; a right click opens the menu: the state line, open the
inbox, open self-learn, check now, mark everything decided as seen, restart
the web UI, restart (or start) the background service, the force restart
while a background restart waits, and quit.

Ported from the Linux tray, with the same decision functions (``interpret``,
``menu_items``, ``restart_receipt``, ``restart_outcome``, ``watch_dirs``) so the
same inputs give the same state and menu, and the same ``--pure
poll|activate|secondary|menu|click`` mode printing the same JSON. What
differs, and why:

- **Drawing.** ``pystray`` (the ``desktop`` extra of this package, with
  Pillow) puts the icon in the notification area; the icons are PNG
  renderings of ``assets/tray/*.svg`` shipped in ``tray_icons/``. The menu is
  rebuilt from the tray's state each time it is opened (pystray on Windows
  builds a native menu ahead of time; building it on the window's own thread
  at the right click means no other thread ever touches it). There is no
  middle click on Windows; "Mark everything decided as seen" is in the menu.
- **Commands.** ``attention --json`` (every 120 s, bounded to 10 s),
  ``attention seen --all-decided`` and ``serve --restart`` run through
  ``procs.run_bounded``, with the CLI found as the UI server finds it
  (``SELF_LEARN_UI_CLI_BIN``, else ``self-learn.exe`` beside this
  interpreter, else PATH; never shell-split, never a ``.cmd``/``.bat``).
  Where the Linux tray runs ``systemctl``, this one calls
  ``primitives.supervisor``: ``status`` for ``is-active``, ``start`` for the
  start, ``restart`` for the UI restart and the force restart, with the
  same bounds (15, 120, 120 and 180 s). "Restart the web UI" restarts the
  UI task when one is registered, else the server the opener started
  (``open_windows.restart_recorded_server``: exactly the process recorded
  beside the token). The opener (``self-learn-open``) is started detached,
  never bounded: it may start a browser and a server that must outlive it.
  While an opener this tray started still runs, a click starts no other;
  the opener alone is granted the right to bring a window forward
  (``AllowSetForegroundWindow`` with its process number, after it started);
  every path in its environment is made absolute first. A failure to open
  or to mark items seen is shown as a notification.
- **Watching.** Where the Linux tray has inotify monitors on the ledger
  root, ``overseer/``, ``attention/`` and ``<cache_dir>/attention/`` (not
  recursive), this one compares a listing of the same four folders (each
  file's name, size and modification time; a subfolder's name only) every
  :data:`WATCH_STAT_SECS` seconds, and polls one second after a change, with
  the Linux rule that a change during a poll or within a second after it is
  not a reason to poll again.
- **Quit** ends the process with exit status 0: the supervisor launcher
  relaunches only on exit status 75, so a quit tray stays ended until the
  next logon starts it again.
- **One tray per user session and ledger**: a named mutex in the session
  namespace, named from the ledger's canonical identity
  (``names.registration_key``); a second start exits quietly with status 0,
  and a mutex that cannot be made or opened ends the start (status 1, one
  log line) rather than run a second, unprotected tray.
- **No console windows.** A GUI process's console children would each open a
  console window, so at start the tray gives itself a console that has no
  window (``open_windows.ensure_hidden_console``) and the children share it.
  When it cannot, it runs no console program at all and shows why
  (:data:`CONSOLE_REFUSAL`).
- **Threads.** The icon's thread reads only what the loop thread last
  published (:meth:`Tray.publish`, behind one lock); at quit, publishing
  stops, then the loop, then the icon.

The ``desktop`` capability is on (S-NEXT-w12-desktop), so the real CLI answers
``attention --json``; in its rollback profile (the switch off) the CLI refuses
and the icon shows "broken", with the refusal in its tooltip.
``self-learn-install --register-desktop`` registers this program as a logon
task. On every system but Windows the program
refuses to run (exit 64) before it reads its arguments, so ``--pure`` too
runs only on Windows; the tests call :func:`pure_main` directly.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import heapq
import itertools
import json
import math
import os
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, cast

from .open_windows import beside_interpreter, program_override

PROG = "self-learn-trayicon"
POLL_SECS = 120
TIMEOUT_SECS = 10
TIMED_OUT = 124  # timeout(1)'s status on Linux; here: run_bounded's deadline passed
KILLED = (-9, 128 + 9)  # a status that says the command was killed
STATES = ("idle", "new", "needs-you", "broken")
#: The Linux tray's StatusNotifierItem status of each state, kept in the view
#: so the pure output keeps the Linux shape.
STATUS = {"idle": "Passive", "new": "Active", "needs-you": "NeedsAttention", "broken": "NeedsAttention"}
ICON_DIR = Path(__file__).resolve().with_name("tray_icons")
#: How often the watched folders are listed.
WATCH_STAT_SECS = 2.0
#: A change starts a poll this long after it is seen (Linux: a 1000 ms timer).
DEBOUNCE_SECS = 1.0
#: After a poll, changes are not a reason to poll again for this long.
QUIET_SECS = 1.0
#: The tooltip's room (``NOTIFYICONDATAW.szTip``: 128 characters with the NUL).
TOOLTIP_CHARS = 127
#: A notification's room (``szInfoTitle`` 64, ``szInfo`` 256, with the NUL).
NOTICE_TITLE_CHARS = 63
NOTICE_BODY_CHARS = 255

#: The opener's arguments: a left click opens the inbox; "Open self-learn"
#: opens Home, or brings an open UI window forward.
OPEN_INBOX_ARGS = ("--page", "/inbox")
OPEN_ARGS = ()
POLL_ARGS = ("attention", "--json")
SECONDARY_ARGS = ("attention", "seen", "--all-decided")
RESTART_REQUEST_ARGS = ("serve", "--restart")
#: ``SELF_LEARN_UI_OPEN_BIN``: the opener program (one path, or a JSON array),
#: else ``self-learn-open.exe`` beside this interpreter, else PATH.
OPEN_BIN_ENV = "SELF_LEARN_UI_OPEN_BIN"
RESTART_WATCH_SECS = 3 * 3600
WAIT_SECS = 5
CONTROL_TIMEOUT_SECS: float | None = None  # hidden test-only override; production limits below
BROKEN_TITLE = "self-learn: could not check what needs you"
NOT_WINDOWS_EXIT = 64
NO_EXTRA_EXIT = 69
NO_CONSOLE_EXIT = 126
#: Set when the tray could not get a console without a window: every console
#: program it would run (the CLI, ``schtasks.exe``) is refused with this text.
CONSOLE_REFUSAL: str | None = None
CONSOLE_REFUSAL_TEXT = ("the tray has no console without a window, so it runs no command "
                        "(each would open a console window); restart the tray")


def log(msg: str) -> None:
    stream = sys.stderr
    if stream is not None:
        try:
            print(f"{PROG}: {msg}", file=stream, flush=True)
        except (OSError, ValueError):
            pass


def ledger_home() -> str:
    """The resolved ledger home, as every self-learn program reads it."""
    from self_learn.primitives import names

    return str(names.ledger_home())


# ------------------------------------------------------- decision functions


def interpret(rc: int, stdout: str, stderr: str, timeout_secs: float = TIMEOUT_SECS) -> dict:
    """One ``attention --json`` result -> {state, tooltip, error, cache_dir}.

    The Linux tray's function: a timeout, a non-zero exit or output that is
    not the contract's JSON is ``broken``, with the error in the tooltip. The
    tray never re-derives the state from the items."""
    data, problem = None, None
    try:
        data = json.loads(stdout or "")
        if not isinstance(data, dict):
            data, problem = None, "not a JSON object"
    except (ValueError, RecursionError) as exc:
        problem = f"not JSON ({type(exc).__name__})" if isinstance(exc, RecursionError) else f"not JSON ({exc})"
    cache_dir = data.get("cache_dir") if data else None
    cache_dir = cache_dir if isinstance(cache_dir, str) and cache_dir else None
    last = (stderr or "").strip().splitlines()[-1:] or [""]
    if rc == TIMED_OUT:
        error = f"it did not answer within {timeout_secs:g} s"
    elif rc in KILLED:
        error = f"it was stopped before it answered (it ran past {timeout_secs:g} s, or the system killed it)"
    elif rc != 0:
        reason = (data or {}).get("error") or last[0] or problem or "no message"
        error = f"{reason} (exit {rc})"
    elif data is None:
        error = f"its output was not readable: {problem}"
    elif data.get("state") not in STATES:
        error = f"it reported a state the tray does not know: {data.get('state')!r}"
    else:
        tooltip = data.get("tooltip") if isinstance(data.get("tooltip"), str) else ""
        return {"state": data["state"], "tooltip": tooltip or "self-learn", "error": None, "cache_dir": cache_dir}
    return {"state": "broken", "tooltip": BROKEN_TITLE, "error": error, "cache_dir": cache_dir}


def clip(text: str, room: int) -> str:
    return text if len(text) <= room else text[: room - 1] + "…"


def tooltip_text(title: str, description: str) -> str:
    """The notification area's tooltip: the title, then the reason on its
    own line, cut to what Windows shows."""
    return clip(f"{title}\n{description}" if description else title, TOOLTIP_CHARS)


def tray_view(result: dict) -> dict:
    """The icon's face for one result: which icon, and the tooltip."""
    state = result["state"]
    icon = f"self-learn-tray-{state}"
    description = result["error"] or ""
    return {"state": state, "status": STATUS[state], "icon_name": icon,
            "icon_file": str(ICON_DIR / f"{icon}.png"),
            "tooltip_title": result["tooltip"], "tooltip_description": description,
            "tooltip": tooltip_text(result["tooltip"], description)}


def watch_dirs(home: str, cache_dir: str | None) -> list[str]:
    """The Linux tray's watched folders: the ledger root itself (a typed
    reply lands in ``user-statements.jsonl`` there), ``overseer/``,
    ``attention/`` and ``<cache_dir>/attention/``; none recursively."""
    dirs = [home, os.path.join(home, "overseer"), os.path.join(home, "attention")]
    if cache_dir:
        dirs.append(os.path.join(cache_dir, "attention"))
    return dirs


def dir_signature(path: str) -> frozenset | None:
    """What a non-recursive monitor of *path* would notice: each file's
    name, size and modification time, and each subfolder's name. ``None``
    when the folder cannot be listed (absent, for one)."""
    try:
        entries = set()
        with os.scandir(path) as listing:
            for entry in listing:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        entries.add((entry.name, "dir"))
                    else:
                        st = entry.stat(follow_symlinks=False)
                        entries.add((entry.name, st.st_size, st.st_mtime_ns))
                except OSError:
                    entries.add((entry.name, "?"))
        return frozenset(entries)
    except Exception:  # noqa: BLE001 - absent, unreadable, or a name the system refuses (a NUL)
        return None


def finite_epoch(value: Any) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value) and value > 0
    except OverflowError:
        return False


def restart_receipt(text: str) -> dict | None:
    try:
        data = json.loads(text)
        if (isinstance(data, dict) and data.get("requested") is True
                and isinstance(data.get("id"), str) and data["id"].strip()
                and isinstance(data.get("result_path"), str)
                and os.path.isabs(data["result_path"]) and "\0" not in data["result_path"]):
            return data
    except (ValueError, TypeError):
        pass
    return None


def restart_outcome(path: str, request_id: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if (isinstance(data, dict) and data.get("id") == request_id
                and isinstance(data.get("status"), str)
                and data["status"] in ("restarting", "restarted", "refused")
                and finite_epoch(data.get("at")) and "error" in data
                and (data["error"] is None or isinstance(data["error"], str))
                and (data["status"] != "refused" or bool(data["error"]))):
            return data
    except (OSError, ValueError, TypeError):
        pass
    return None


#: The menu's items in order: (id, action key, label), the Linux tray's ids.
#: A key of None is a separator, "status" the state line.
MENU = (
    (1, "status", None),
    (2, None, None),
    (3, "open-inbox", "Open the inbox"),
    (4, "open", "Open self-learn"),
    (5, None, None),
    (6, "check", "Check now"),
    (7, "seen", "Mark everything decided as seen"),
    (8, None, None),
    (9, "restart-ui", "Restart the web UI"),
    (10, "restart-host", "Restart the background service"),
    (13, "force-restart-host", "Force restart now (stops the running job)"),
    (11, None, None),
    (12, "quit", "Quit (hide this icon until next login)"),
)
MENU_KEYS = {key: mid for mid, key, _label in MENU if key and key != "status"}


def menu_items(result: dict, restarting: set, host_waiting: bool = False) -> list[dict]:
    """The Linux tray's menu: both restart items stay disabled until their
    outstanding operation ends; the force restart is listed only while a
    background restart request waits for the service to be between jobs."""
    items = []
    for mid, key, label in MENU:
        if key is None:
            items.append({"id": mid, "key": None, "type": "separator", "label": "", "enabled": True})
            continue
        enabled = True
        if key == "force-restart-host":
            if not (host_waiting or key in restarting):
                continue
            if key in restarting:
                label, enabled = "Force restarting the background service…", False
        elif key == "status":
            label, enabled = result["tooltip"], False
        elif key in restarting or (key == "restart-host" and "force-restart-host" in restarting):
            what = "background service" if key == "restart-host" else "web UI"
            label, enabled = f"Restarting the {what}…", False
        items.append({"id": mid, "key": key, "type": "standard", "label": label, "enabled": enabled})
    return items


#: The service manager operations, each bounded as the Linux tray bounds the
#: ``systemctl`` command it replaces.
SUPERVISOR_OPS = ("host-active", "start-host", "restart-ui", "force-restart-host")


def control_timeout(op: str) -> float:
    """The bound of one control operation (Linux ``control_argv``):
    ``is-active`` 15 s, a start or restart 120 s, the force restart 180 s
    (the unit's 90 s stop timeout, then the start), anything else 30 s."""
    if CONTROL_TIMEOUT_SECS:
        return CONTROL_TIMEOUT_SECS
    return {"host-active": 15.0, "start-host": 120.0, "restart-ui": 120.0,
            "force-restart-host": 180.0}.get(op, 30.0)


def command_timed_out(rc: int) -> bool:
    return rc in (TIMED_OUT, *KILLED) or rc < 0


# ------------------------------------------------------- running commands


def cli_prefix() -> list[str]:
    """The CLI as the UI server finds it (``runner.windows_argv_prefix``)."""
    from .runner import windows_argv_prefix

    return windows_argv_prefix(os.environ)


def run_cli(args: tuple[str, ...] | list[str], timeout: float) -> tuple[int, str, str]:
    """``self-learn <args>`` through ``procs.run_bounded``: (status, stdout,
    stderr). 124 when the bound passed (the whole tree is killed); 127 when
    it could not start. Never raises."""
    if CONSOLE_REFUSAL:
        return NO_CONSOLE_EXIT, "", CONSOLE_REFUSAL
    from self_learn.primitives import procs

    try:
        prefix = cli_prefix()
    except ValueError as exc:
        return 127, "", str(exc)
    try:
        res = procs.run_bounded([*prefix, *args], timeout=timeout)
    except procs.BoundedTimeout:
        return TIMED_OUT, "", ""
    except UnicodeDecodeError:
        return 1, "", "its output was not UTF-8"
    except OSError as exc:
        return 127, "", f"could not run {prefix[0]}: {exc.strerror or exc}"
    except Exception as exc:  # a tray never dies of one command
        return 1, "", f"{type(exc).__name__}: {exc}"
    return res.returncode, res.stdout or "", res.stderr or ""


def task_names(home: str) -> tuple[str, str]:
    """(background host, web UI) as the service manager names them for this
    ledger. Windows: the per-user, per-ledger tasks. Elsewhere (``--pure``
    in the tests only) the Linux unit names."""
    from self_learn.primitives import supervisor

    if os.name == "nt":
        from self_learn.primitives import _supervisor_tasks

        return supervisor.host_name(home), _supervisor_tasks.ui_name(Path(home))
    return supervisor.host_name(home), "self-learn-ui.service"


def supervisor_op(op: str, home: str, timeout: float) -> tuple[int, str]:
    """One service manager operation: (status, detail). ``host-active``: 0
    running, 3 not running, 124 when the state could not be read. The others:
    0 done, 124 when the manager could not be asked or did not confirm in
    time, else the manager's refusal. ``restart-ui`` with no UI task
    registered restarts the server the opener started instead
    (``open_windows.restart_recorded_server``). Never raises."""
    from self_learn.primitives import supervisor

    try:
        host, ui = task_names(home)
        if op == "host-active":
            status = supervisor.status(host, timeout=timeout)
            if status.state == "running":
                return 0, status.raw
            return (TIMED_OUT if status.state == "unknown" else 3), status.raw
        if op == "restart-ui":
            status = supervisor.status(ui, timeout=min(timeout, control_timeout("host-active")))
            if status.state == "missing":
                from .open_windows import restart_recorded_server

                return restart_recorded_server()
            if status.state == "unknown":
                return TIMED_OUT, status.raw
        if CONSOLE_REFUSAL:
            return NO_CONSOLE_EXIT, CONSOLE_REFUSAL  # schtasks.exe is a console program
        if op == "start-host":
            supervisor.start(host, timeout=timeout)
        elif op == "restart-ui":
            supervisor.restart(ui, timeout=timeout)
        elif op == "force-restart-host":
            supervisor.restart(host, timeout=timeout)
        else:
            return 2, f"no operation {op!r}"
        return 0, ""
    except supervisor.SupervisorUnavailable as exc:
        return TIMED_OUT, str(exc)
    except supervisor.SupervisorRefused as exc:
        return (exc.returncode or 1), str(exc)
    except Exception as exc:  # a tray never dies of one command
        return 1, f"{type(exc).__name__}: {exc}"


def opener_prefix() -> list[str]:
    override = os.environ.get(OPEN_BIN_ENV)
    if override:
        return program_override(override, OPEN_BIN_ENV)
    return beside_interpreter("self-learn-open")


def start_opener(args: tuple[str, ...]) -> tuple[int, str, tuple[int, Any] | None]:
    """Start the opener detached (it may start a browser and a server that
    must outlive it, so it is never bounded): ``(0, "", (pid, identity))``
    when it started, ``(127, why, None)`` when it could not. Every path in
    its environment is made absolute first (it runs in the profile folder).
    The tray just got the click, so the opener it started, and only that
    process, may then bring a window forward."""
    from self_learn.primitives import procs

    from . import open_windows

    try:
        prefix = opener_prefix()
        env = open_windows.absolute_child_env(os.environ)
        child = procs.spawn_detached([*prefix, *args], env=env, cwd=str(Path.home()))
    except (OSError, ValueError) as exc:
        return 127, str(exc), None
    except Exception as exc:  # a tray never dies of one click
        return 127, f"{type(exc).__name__}: {exc}", None
    open_windows.allow_foreground(child.pid)
    try:
        identity = procs.process_identity(child.pid)
    except OSError:
        identity = None
    return 0, "", ((child.pid, identity) if identity is not None else None)


def still_running(started: tuple[int, Any] | None) -> bool:
    """Whether the process *started* recorded is still that process."""
    if started is None:
        return False
    from self_learn.primitives import procs

    pid, identity = started
    try:
        return procs.process_identity(pid) == identity
    except OSError:
        return False


# --------------------------------------------------------------- event loop


class Loop:
    """A small single-threaded event loop in place of GLib's main loop:
    callbacks posted from any thread run one at a time on the thread that
    calls :meth:`run`; timers; and :meth:`background` runs blocking work on a
    worker thread and posts its result back."""

    def __init__(self) -> None:
        self._cv = threading.Condition()
        self._ready: deque = deque()
        self._timers: list = []
        self._seq = itertools.count()
        self._stopped = False

    def call_soon(self, fn: Callable, *args: Any) -> None:
        with self._cv:
            self._ready.append((fn, args))
            self._cv.notify()

    def call_later(self, secs: float, fn: Callable, *args: Any) -> list:
        entry = [time.monotonic() + max(0.0, secs), next(self._seq), fn, args, True]
        with self._cv:
            heapq.heappush(self._timers, entry)
            self._cv.notify()
        return entry

    @staticmethod
    def cancel(entry: list | None) -> None:
        if entry:
            entry[4] = False

    def every(self, secs: float, fn: Callable[[], bool]) -> None:
        """``GLib.timeout_add_seconds``: call *fn* every *secs* while it
        returns true."""

        def tick() -> None:
            if fn():
                self.call_later(secs, tick)

        self.call_later(secs, tick)

    def background(self, work: Callable[[], Any], done: Callable[[Any], None]) -> None:
        def worker() -> None:
            result = work()
            self.call_soon(done, result)

        threading.Thread(target=worker, name="tray-command", daemon=True).start()

    def quit(self) -> None:
        with self._cv:
            self._stopped = True
            self._cv.notify()

    def run(self) -> None:
        while True:
            with self._cv:
                while True:
                    if self._stopped:
                        self._stopped = False
                        return
                    now = time.monotonic()
                    while self._timers and self._timers[0][0] <= now:
                        entry = heapq.heappop(self._timers)
                        if entry[4]:
                            self._ready.append((entry[2], entry[3]))
                    if self._ready:
                        fn, args = self._ready.popleft()
                        break
                    wait = (self._timers[0][0] - now) if self._timers else None
                    self._cv.wait(wait)
            try:
                fn(*args)
            except Exception as exc:  # one failing callback never ends the tray
                log(f"internal error in {getattr(fn, '__name__', fn)!r}: {type(exc).__name__}: {exc}")


# -------------------------------------------------------------------- tray


class Tray:
    """State, polling and folder watching; the Linux tray's ``Tray``, with the
    GLib calls swapped for :class:`Loop`. Every method runs on the loop's
    thread, except :meth:`published` and :meth:`close`, which any thread may
    call: the icon's thread reads only the view and menu last published,
    behind :attr:`_lock`. The drawing is :class:`TrayIcon`."""

    def __init__(self, loop: Loop, on_change: Callable[[], None] | None = None,
                 timeout_secs: float = TIMEOUT_SECS, notify: Callable[[str, str], None] | None = None,
                 wait_secs: float = WAIT_SECS, on_quit: Callable[[], None] | None = None) -> None:
        self.loop = loop
        self.home = ledger_home()
        self.timeout_secs = timeout_secs
        self.on_change = on_change
        self.on_quit = on_quit
        self.notify = notify or (lambda summary, body: log(f"{summary} {body}".strip()))
        self.wait_secs = wait_secs
        self.restarting: set = set()
        self.host_wait: dict | None = None  # the background restart request being watched, if any
        self.watch_secs: float = RESTART_WATCH_SECS
        self.forcing = False  # a force restart is running: no result is read, no restart starts
        self.result = {"state": "idle", "tooltip": "self-learn: checking…", "error": None, "cache_dir": None}
        self.cache_dir: str | None = None
        self.monitors: dict = {}
        self.polling = False
        self.again = False
        self.quiet_until = 0.0
        self.pending: list | None = None
        self.opener: tuple[int, Any] | None = None  # the last opener started, while it may run
        self.launching = False  # an opener is being started (or checked) right now
        self._lock = threading.Lock()
        self.closed = False
        self._published = (tray_view(self.result), self.menu())
        self.rewatch()

    # -- publishing (the only state another thread reads)

    def publish(self) -> bool:
        """Publish the view and the menu of this moment; false once closed."""
        view, menu = tray_view(self.result), self.menu()
        with self._lock:
            if self.closed:
                return False
            self._published = (view, menu)
        return True

    def published(self) -> tuple[dict, list[dict]]:
        with self._lock:
            return self._published

    def close(self) -> None:
        """Publish nothing more (the tray is quitting)."""
        with self._lock:
            self.closed = True

    # -- watching

    def rewatch(self) -> None:
        wanted = watch_dirs(self.home, self.cache_dir)
        for path in list(self.monitors):
            if path not in wanted:
                del self.monitors[path]
        for path in wanted:
            if path not in self.monitors:
                self.monitors[path] = dir_signature(path)

    def scan(self) -> bool:
        """One look at the watched folders (every :data:`WATCH_STAT_SECS`)."""
        changed = False
        for path in list(self.monitors):
            now = dir_signature(path)
            if now != self.monitors[path]:
                self.monitors[path] = now
                changed = True
        # A change made while our own poll runs (the reader's cache write) or
        # just after it is not a reason to poll again; the 120 s poll is the
        # backstop for a change that lands in that window.
        if changed and not self.polling and time.monotonic() >= self.quiet_until and not self.pending:
            self.pending = self.loop.call_later(DEBOUNCE_SECS, self.poll_from_timer)
        return True

    def poll_from_timer(self) -> None:
        self.pending = None
        self.poll()

    # -- polling

    def poll(self, done: Callable[[], None] | None = None) -> None:
        if self.polling:
            self.again = True
            return
        self.polling = True
        timeout = self.timeout_secs

        def answered(result: tuple[int, str, str]) -> None:
            rc, out, err = result
            self.finish(interpret(rc, out, err, timeout), done)

        self.loop.background(lambda: run_cli(POLL_ARGS, timeout), answered)

    def finish(self, result: dict, done: Callable[[], None] | None) -> None:
        self.polling = False
        self.quiet_until = time.monotonic() + QUIET_SECS
        if result["error"]:
            log(f"self-learn attention --json: {result['error']}")
        changed = result != self.result
        self.result = result
        if self.publish() and changed and self.on_change:
            self.on_change()
        # Watching follows the result, never stops it from being shown.
        if result["cache_dir"] and result["cache_dir"] != self.cache_dir:
            self.cache_dir = result["cache_dir"]
            try:
                self.rewatch()
            except Exception as exc:  # noqa: BLE001 - a folder the CLI named is optional
                log(f"cannot watch the cache folder the CLI named ({type(exc).__name__})")
        if done:
            done()
        if self.again:
            self.again = False
            self.poll()

    def start(self, poll_secs: float = POLL_SECS) -> None:
        """The live tray: poll now, then every *poll_secs*, and watch."""
        self.poll()
        self.loop.every(poll_secs, lambda: (self.poll(), True)[1])
        self.loop.every(WATCH_STAT_SECS, self.scan)

    # -- commands

    def control(self, op: str, done: Callable[[int, str], None]) -> None:
        """Run one control operation in the background; ``done(rc, detail)``."""
        timeout = control_timeout(op)
        home = self.home
        if op not in (*SUPERVISOR_OPS, "seen"):
            raise ValueError(op)

        def work() -> tuple[int, str]:
            if op == "seen":
                rc, _out, err = run_cli(SECONDARY_ARGS, timeout)
                return rc, err
            return supervisor_op(op, home, timeout)

        def finished(result: tuple[int, str]) -> None:
            rc, detail = result
            if rc != 0:
                log(f"{op} exited {rc}{': ' + detail.strip() if detail and detail.strip() else ''}")
            done(rc, detail)

        self.loop.background(work, finished)

    def launch(self, args: tuple[str, ...], done: Callable[[int], None] | None = None) -> None:
        """Start the opener, unless the one this tray started last still runs
        (two clicks during a cold start make one opener, so one server)."""
        if self.launching:
            log("an opener is being started for an earlier click; this click starts no other")
            if done:
                done(0)
            return
        self.launching = True
        previous = self.opener

        def started(result: tuple[int, str, tuple[int, Any] | None]) -> None:
            rc, detail, child = result
            self.launching = False
            if child is not None:
                self.opener = child
            if rc == 1:
                log("the opener started for an earlier click still runs; this click starts no other")
                rc = 0
            elif rc != 0:
                self.notify("self-learn: could not open the web UI", f"The opener could not start: {detail}")
            if done:
                done(rc)

        def work() -> tuple[int, str, tuple[int, Any] | None]:
            if still_running(previous):
                return 1, "", None
            return start_opener(args)

        self.loop.background(work, started)

    def activate(self, done: Callable[[int], None] | None = None) -> None:
        self.launch(OPEN_INBOX_ARGS, done)

    def secondary(self, done: Callable[[int], None] | None = None) -> None:
        """Mark every decided item seen, then poll so the icon drops ``new`` at once."""
        def marked(rc: int, detail: str) -> None:
            if rc != 0:
                reason = (detail or "").strip().splitlines()[-1:] or [f"exit {rc}"]
                self.notify("self-learn: could not mark the decided items as seen", reason[0])
            if done is None:
                self.poll()
            else:
                finish = done
                self.poll(done=lambda: finish(rc))

        self.control("seen", marked)

    def menu(self) -> list[dict]:
        return menu_items(self.result, self.restarting, self.host_wait is not None)

    def changed(self) -> None:
        if self.publish() and self.on_change:
            self.on_change()

    def click(self, key: str, on_done: Callable[[int], None] | None = None) -> None:
        """One menu item; ``on_done(rc)`` when its command has finished."""
        completed: Callable[[int], None] = on_done or (lambda _rc: None)
        done = completed
        if key in ("restart-ui", "restart-host", "force-restart-host"):
            if key in self.restarting or (key == "restart-host" and self.forcing):
                return
            self.restarting.add(key)
            self.changed()

            def release(rc: int) -> None:
                self.restarting.discard(key)
                self.changed()
                completed(rc)

            done = release

        if key == "open-inbox":
            self.activate(done)
        elif key == "open":
            self.launch(OPEN_ARGS, done)
        elif key == "check":
            self.poll(done=lambda: done(0))
        elif key == "seen":
            self.secondary(done)
        elif key == "restart-ui":
            self.restart("restart-ui", "web UI", done)
        elif key == "restart-host":
            self.restart_host(done)
        elif key == "force-restart-host":
            self.force_restart_host(done)
        elif key == "quit":
            if self.on_quit:
                self.on_quit()
            done(0)
        else:
            log(f"no menu item {key!r}")
            done(2)

    def restart(self, op: str, what: str, done: Callable[[int], None], *, start: bool = False) -> None:
        verb, past = ("start", "started") if start else ("restart", "restarted")

        def ran(rc: int, detail: str) -> None:
            if rc == 0:
                self.notify(f"self-learn: the {what} {past}", "")
            elif command_timed_out(rc):
                self.notify(f"self-learn: could not confirm the {what} {verb}",
                            f"The service manager did not confirm in time ({detail or 'no answer'}); "
                            "the operation may still complete.")
            else:
                self.notify(f"self-learn: could not {verb} the {what}",
                            f"The service manager refused (exit {rc}): {detail or 'no message'}")
            done(rc)

        self.control(op, ran)

    def restart_host(self, done: Callable[[int], None]) -> None:
        def requested(result: tuple[int, str, str]) -> None:
            rc, stdout, stderr = result
            if command_timed_out(rc):
                self.notify("self-learn: background restart request timed out",
                            "It is not known whether the request was recorded; the service may still restart.")
                done(rc)
                return
            receipt = restart_receipt(stdout) if rc == 0 else None
            if receipt is None:
                self.notify("self-learn: could not request a background restart",
                            stderr.strip() or f"Invalid restart receipt (exit {rc}).")
                done(rc or 1)
                return
            self.notify("self-learn: restart waiting",
                        "The background service will restart as soon as it is between jobs. "
                        "If a job is stuck, the menu now offers a force restart.")
            deadline = time.monotonic() + self.watch_secs
            # One waiting request: `released` frees the restart item (its
            # outcome, or the 3-hour mark); `over` ends the wait and hides the
            # force item (an outcome, or a successful force restart). While the
            # tray is forcing, no watch reads a result.
            if self.host_wait is not None:
                self.host_wait["over"] = True  # superseded by this request
            wait: dict = {"released": False, "over": False}
            self.host_wait = wait
            self.changed()

            def release(code: int) -> None:
                if not wait["released"]:
                    wait["released"] = True
                    done(code)

            def end(code: int) -> None:
                wait["over"] = True
                if self.host_wait is wait:
                    self.host_wait = None
                    self.changed()
                release(code)

            wait["end"] = end

            def check() -> bool:
                if wait["over"]:
                    return False
                if self.forcing:
                    return True  # decided by the force restart's outcome
                outcome = restart_outcome(receipt["result_path"], receipt["id"])
                if outcome is not None and outcome["status"] != "restarting":
                    if outcome["status"] == "restarted":
                        self.notify("self-learn: the background service restarted", "")
                        end(0)
                    else:
                        self.notify("self-learn: could not restart the background service", outcome["error"])
                        end(1)
                    return False
                if not wait["released"] and time.monotonic() >= deadline:
                    self.notify("self-learn: restart still waiting",
                                "The request is still waiting after 3 hours; it has not been cancelled. "
                                "If a job is stuck, use Force restart in the menu.")
                    release(1)
                return True

            self.loop.every(self.wait_secs, check)

        def active(rc: int, _detail: str) -> None:
            if command_timed_out(rc):
                self.notify("self-learn: could not check the background service",
                            "The service manager did not answer in time; no start or restart was requested.")
                done(rc)
            elif rc == 0:
                timeout = control_timeout("restart-request")
                self.loop.background(lambda: run_cli(RESTART_REQUEST_ARGS, timeout), requested)
            else:
                self.restart("start-host", "background service", done, start=True)

        self.control("host-active", active)

    def force_restart_host(self, done: Callable[[int], None]) -> None:
        """Restart the background service through the service manager now,
        stopping a job that never ends. Only while a request is waiting."""
        if self.host_wait is None or self.host_wait["over"]:
            log("force restart: no background restart is waiting")
            done(2)
            return
        self.forcing = True

        def ran(rc: int) -> None:
            self.forcing = False
            done(rc)  # the force item first, so the restart item never frees while it runs
            if rc == 0 and self.host_wait is not None:
                self.host_wait["end"](0)  # restart() has said it restarted

        self.restart("force-restart-host", "background service", ran)


# --------------------------------------------------------------- the icon


def instance_name(home: str) -> str:
    """The single-instance mutex: per session (``Local\\``) and per ledger."""
    from self_learn.primitives import names

    key = names.registration_key(Path(os.path.abspath(Path(home).expanduser())))
    return "Local\\self-learn-trayicon-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def acquire_single_instance(home: str) -> tuple[bool, Any]:
    """(first, handle): ``first`` is false when another tray of this session
    holds the ledger's mutex. Keep the handle for the life of the process."""
    if sys.platform != "win32":
        raise OSError("a named mutex is a Windows object")
    import pywintypes
    import win32api
    import win32event
    import winerror

    try:
        handle = win32event.CreateMutex(cast(Any, None), False, instance_name(home))
        already = win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS
    except pywintypes.error as exc:
        raise OSError(0, exc.strerror, None, exc.winerror) from exc
    if already:
        win32api.CloseHandle(handle)
        return False, None
    return True, handle


def menu_label(text: str) -> str:
    """A Windows menu reads ``&`` as an access key: a literal one is doubled."""
    return text.replace("&", "&&")


class TrayIcon:
    """The notification-area icon (pystray), drawn from a :class:`Tray`."""

    WM_RBUTTONUP = 0x0205

    def __init__(self, loop: Loop, poll_secs: float = POLL_SECS) -> None:
        import importlib

        # Imported by name: the desktop extra is installed on Windows only.
        pystray: Any = importlib.import_module("pystray")
        Image: Any = importlib.import_module("PIL.Image")

        self.loop = loop
        self.poll_secs = poll_secs
        self.images = {}
        for state in STATES:
            with Image.open(ICON_DIR / f"self-learn-tray-{state}.png") as img:
                self.images[state] = img.convert("RGBA")
        self.pystray = pystray
        self.console: Any = None  # what ensure_hidden_console did, set by run_windows
        self.tray = Tray(loop, on_change=self.refresh, notify=self.notify, on_quit=self.stop)
        view = self.tray.published()[0]
        self.shown = view
        icon_class = _icon_class(pystray)
        self.icon = icon_class("self-learn", self.images[view["state"]], view["tooltip"],
                               menu=pystray.Menu(self.items))

    def items(self) -> list:
        """The menu the loop thread last published (pystray calls this on the
        icon's own thread, when the menu is about to be built)."""
        pystray = self.pystray
        out = []
        for item in self.tray.published()[1]:
            if item["type"] == "separator":
                out.append(pystray.Menu.SEPARATOR)
            elif item["key"] == "status":
                out.append(pystray.MenuItem(menu_label(item["label"]), None, enabled=False))
            else:
                out.append(pystray.MenuItem(menu_label(item["label"]), functools.partial(self.clicked, item["key"]),
                                            enabled=item["enabled"], default=item["key"] == "open-inbox"))
        return out

    def clicked(self, key: str, _icon: Any, _item: Any) -> None:
        self.loop.call_soon(self.tray.click, key)

    def refresh(self) -> None:
        view = self.tray.published()[0]
        if view == self.shown:
            return
        old, self.shown = self.shown, view
        if view["state"] != old["state"]:
            self.icon.icon = self.images[view["state"]]
        self.icon.title = view["tooltip"]

    def notify(self, summary: str, body: str) -> None:
        log(f"{summary} {body}".strip())
        try:
            self.icon.notify(clip(body or summary, NOTICE_BODY_CHARS), clip(summary, NOTICE_TITLE_CHARS))
        except Exception as exc:  # a missing notification costs only the popup
            log(f"could not show a notification: {exc}")

    def stop(self) -> None:
        """Quit: publish nothing more, stop the loop, then remove the icon."""
        self.tray.close()
        self.loop.quit()
        self.icon.stop()

    def run(self) -> None:
        def setup(icon: Any) -> None:
            icon.visible = True
            self.loop.call_soon(self.tray.start, self.poll_secs)

        self.icon.run(setup=setup)


def _icon_class(pystray: Any) -> type:
    """pystray's Windows icon, with every native update behind one lock and
    the menu rebuilt on the icon's own thread when it is about to open."""
    base = pystray.Icon

    class Icon(base):  # type: ignore[misc, valid-type]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._sl_lock = threading.RLock()
            super().__init__(*args, **kwargs)

        def _on_notify(self, wparam: Any, lparam: Any) -> Any:
            if lparam == TrayIcon.WM_RBUTTONUP:
                with self._sl_lock:
                    self._update_menu()
            return super()._on_notify(wparam, lparam)

        def update_menu(self) -> None:
            with self._sl_lock:
                super().update_menu()

        def _update_icon(self) -> None:
            with self._sl_lock:
                super()._update_icon()

        def _update_title(self) -> None:
            with self._sl_lock:
                super()._update_title()

        def _show(self) -> None:
            with self._sl_lock:
                super()._show()

        def _hide(self) -> None:
            with self._sl_lock:
                super()._hide()

        def _notify(self, message: str, title: str | None = None) -> None:
            with self._sl_lock:
                super()._notify(message, title)

    return Icon


# ------------------------------------------------------------- pure steps


def pure(step: str, timeout_secs: float, item: str | None = None, wait_secs: float = WAIT_SECS,
         then: str | None = None, then_after: float = 2.0, watch_secs: float | None = None,
         linger: float = 0.0) -> int:
    """One step without drawing anything; prints what happened as JSON (the
    Linux tray's ``--pure``). ``menu`` polls once and prints the menu;
    ``click`` polls once, then runs one menu item (``--item``), recording the
    notifications and every menu it went through, and prints the menu after."""
    loop = Loop()
    out: dict = {}
    notices: list = []
    menus: list = []
    tray = Tray(loop, timeout_secs=timeout_secs, wait_secs=wait_secs,
                notify=lambda summary, body: notices.append([summary, body]),
                on_quit=lambda: out.update(quit=True))
    tray.on_change = lambda: menus.append(tray.menu())
    if watch_secs is not None:
        tray.watch_secs = watch_secs

    if step in ("menu", "click"):
        def after_click(rc: int) -> None:
            out.update(rc=rc, notices=notices, menus=menus, menu=tray.menu())
            loop.call_later(linger, loop.quit)

        def polled_first() -> None:
            out.update(view=tray_view(tray.result))
            if step == "menu":
                out.update(menu=tray.menu())
                loop.call_soon(loop.quit)
            else:
                assert item is not None
                tray.click(item, after_click)
                if then:
                    then_item: str = then

                    def second() -> None:
                        out.update(then_menu=tray.menu())

                        def then_done(rc: int) -> None:
                            out.update(then_rc=rc, notices=notices, menus=menus)
                            if "rc" not in out:  # the first item is still running: stop soon
                                loop.call_later(max(linger, 0.5), loop.quit)

                        tray.click(then_item, then_done)

                    loop.call_later(then_after, second)

        tray.poll(done=polled_first)
        loop.call_later(timeout_secs + 15 + 3 * wait_secs, loop.quit)
        loop.run()
        print(json.dumps(out, sort_keys=True))
        return 0

    def polled() -> None:
        out.update(view=tray_view(tray.result), error=tray.result["error"],
                   watch=sorted(tray.monitors), home=tray.home, icon_dir=str(ICON_DIR))
        loop.call_soon(loop.quit)

    def ran(rc: int) -> None:
        out.update(rc=rc, notices=notices)
        if step == "secondary":
            polled()  # `secondary` calls back after its re-poll
        loop.call_soon(loop.quit)

    if step == "poll":
        tray.poll(done=polled)
    elif step == "activate":
        tray.activate(done=ran)
    else:
        tray.secondary(done=ran)
    loop.call_later(timeout_secs + 15, loop.quit)
    loop.run()
    print(json.dumps(out, sort_keys=True))
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog=PROG, description="The self-learn tray icon on Windows.")
    ap.add_argument("--pure", choices=("poll", "activate", "secondary", "menu", "click"),
                    help="run one step without drawing an icon and print JSON (tests)")
    ap.add_argument("--item", choices=sorted(MENU_KEYS), help="the menu item `--pure click` runs")
    ap.add_argument("--timeout-secs", type=float, default=TIMEOUT_SECS, help=argparse.SUPPRESS)
    ap.add_argument("--wait-secs", type=float, default=WAIT_SECS, help=argparse.SUPPRESS)
    ap.add_argument("--poll-secs", type=float, default=POLL_SECS, help=argparse.SUPPRESS)
    ap.add_argument("--control-timeout-secs", type=float, help=argparse.SUPPRESS)
    ap.add_argument("--then", choices=sorted(MENU_KEYS), help=argparse.SUPPRESS)
    ap.add_argument("--then-after", type=float, default=2.0, help=argparse.SUPPRESS)
    ap.add_argument("--watch-secs", type=float, default=None, help=argparse.SUPPRESS)
    ap.add_argument("--linger", type=float, default=0.0, help=argparse.SUPPRESS)
    return ap


def main(argv: list[str] | None = None) -> int:
    """The ``self-learn-trayicon`` program. On every system but Windows it
    refuses before anything else: nothing is parsed, imported or run (the
    Linux tray is ``scripts/self-learn-tray``)."""
    if os.name != "nt":
        log("this is the Windows tray; on Linux the tray is self-learn-tray (self-learn-tray.service)")
        return NOT_WINDOWS_EXIT
    return windows_main(argv)


def windows_main(argv: list[str] | None = None) -> int:
    global CONSOLE_REFUSAL
    args, ap = parse(argv)
    if args.pure:
        from .open_windows import ensure_hidden_console

        CONSOLE_REFUSAL = CONSOLE_REFUSAL_TEXT if ensure_hidden_console().state == "failed" else None
        return run_pure(args)
    return run_windows(args.poll_secs)


def pure_main(argv: list[str]) -> int:
    """``--pure`` without the platform check, for the tests on every system:
    no installed program reaches it."""
    args, _ap = parse(argv)
    if not args.pure:
        raise SystemExit("pure_main runs --pure steps only")
    return run_pure(args)


def run_pure(args: argparse.Namespace) -> int:
    return pure(args.pure, args.timeout_secs, args.item, args.wait_secs, args.then, args.then_after,
                args.watch_secs, args.linger)


def parse(argv: list[str] | None) -> tuple[argparse.Namespace, argparse.ArgumentParser]:
    global CONTROL_TIMEOUT_SECS
    ap = build_parser()
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)
    CONTROL_TIMEOUT_SECS = None
    if args.control_timeout_secs is not None:
        if not math.isfinite(args.control_timeout_secs) or args.control_timeout_secs <= 0:
            ap.error("--control-timeout-secs must be finite and positive")
        CONTROL_TIMEOUT_SECS = args.control_timeout_secs
    for name in ("timeout_secs", "wait_secs", "poll_secs"):
        value = getattr(args, name)
        if not math.isfinite(value) or value <= 0:
            ap.error(f"--{name.replace('_', '-')} must be finite and positive")
    if args.pure == "click" and not args.item:
        ap.error("--pure click needs --item")
    return args, ap


def run_windows(poll_secs: float, on_started: Callable[[Any], None] | None = None) -> int:
    """The tray: one per session and ledger, a console without a window, the
    loop on its own thread and the icon on this one, until Quit.
    *on_started* (tests only) is called with the :class:`TrayIcon` just
    before the icon runs."""
    global CONSOLE_REFUSAL
    if sys.platform != "win32":
        raise OSError("the tray icon is drawn on Windows only")
    import importlib

    try:
        importlib.import_module("PIL.Image")
        importlib.import_module("pystray")
    except ImportError as exc:
        log(f"the tray needs this package's desktop extra (pystray, Pillow): {exc}. "
            "Install it with: uv sync --extra desktop")
        return NO_EXTRA_EXIT
    home = ledger_home()
    try:
        first, _mutex = acquire_single_instance(home)
    except OSError as exc:
        log(f"could not make sure no other tray of this ledger runs ({exc.strerror or type(exc).__name__}); "
            "not starting")
        return 1
    if not first:
        log("a tray for this ledger already runs in this session; exiting")
        return 0
    from .open_windows import ensure_hidden_console

    console = ensure_hidden_console()
    CONSOLE_REFUSAL = CONSOLE_REFUSAL_TEXT if console.state == "failed" else None
    loop = Loop()
    icon = TrayIcon(loop, poll_secs)
    icon.console = console
    thread = threading.Thread(target=loop.run, name="tray-loop", daemon=True)
    thread.start()
    try:
        if on_started:
            on_started(icon)
        icon.run()
    finally:
        icon.tray.close()
        loop.quit()
        thread.join(5)
        if thread.is_alive():
            log("the tray's loop did not end within 5 s of quitting")
    return 0


if __name__ == "__main__":
    sys.exit(main())
