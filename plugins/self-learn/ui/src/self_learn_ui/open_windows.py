"""self-learn-open: the web UI's opener on Windows (S-NEXT-w9-desktop).

The Windows counterpart of ``scripts/self-learn-ui-open`` (Bash), argument
for argument::

    self-learn-open [--record <id> | --page <path>] [--print-paths]

``--page`` takes an ``/inbox…`` or ``/overseer-report…`` path, a missing
leading slash added, exactly as the Linux script checks it. ``--record``
takes a record id made of letters, digits, ``.``, ``_``, ``~`` and ``-``
(the Linux script takes any text there; here it lands on a browser's command
line, so it is checked). ``--print-paths`` prints ``cache_dir=`` and
``token_path=``, the two paths the Linux script prints.

The sequence is the Linux script's:

0. ``SELF_LEARN_UI_PORT`` (default 7357) must be a whole number from 1 to
   65535, else the opener refuses before it reads a token or builds a URL.
1. Resolve the token path from :func:`self_learn_ui.middleware.resolve_token_path`
   (the Python-owned resolution; Windows needs no shell mirror), then, holding
   the per-user, per-ledger startup mutex (:meth:`WindowsOps.startup_lock`: one
   opener at a time decides and starts; a second waits, bounded, then finds
   the listener), snapshot the token and make sure the server is up. A server
   is up when its port answers. Otherwise the UI task, when one is registered
   with ``primitives.supervisor`` (``_supervisor_tasks.ui_name``), is started
   through the facade (a running or queued task is waited for); when none is,
   ``self-learn-ui serve`` is started detached through
   ``procs.spawn_detached`` with ``SELF_LEARN_UI_IDLE_EXIT_SECONDS`` set to
   the value the Linux unit runs with (:data:`UNIT_IDLE_EXIT_SECONDS`), so a
   server nobody registered still ends itself when idle, every path the
   server reads made absolute first (:func:`absolute_child_env`), and that
   server's identity recorded beside the token (:data:`RECORD_NAME`) so the
   tray can restart exactly it. A task whose state cannot be read starts
   nothing. After a start, the Linux readiness wait: one 5 s budget for a
   token that differs from the snapshot, then a TCP connect on the port; an
   unchanged token with a successful connect also counts. Running out of
   time falls through to the 403 page, as on Linux. The token is read only
   from a folder and file that pass the checks the server makes before it
   writes one (:meth:`WindowsOps.read_token`).
2. With ``--page`` and a token, POST ``/navigate``: one request on a socket
   to the literal loopback address, with the cookie and ``HX-Request``
   header the middleware requires, one 2 s deadline for the connect and the
   answer together, and nothing but the status line read (no redirect is
   followed; nothing the peer sends is logged). 204: an open page went
   there; its window is brought forward when one is found (below), and when
   none is found the URL opens as for a fresh window. Any other answer or
   any failure: open the URL as for a fresh window.
3. Without ``--page``, an open UI window found (below) is brought forward
   and nothing else opens (Linux focuses the window it finds, whatever the
   record asked for).
4. Otherwise open the tokened URL, as on Linux (``?token=`` in the URL): an
   app window (``--app=<url>``) of the browser ``SELF_LEARN_UI_BROWSER``
   names (one program path taken whole, or a JSON array), else Edge or
   Chrome found by their registered install location (the App Paths key,
   then the known Program Files folders; the default browser's own first
   when it is one of the two), started detached through the process
   interface (a bare name is looked up on PATH only, ``.cmd``/``.bat``
   refused). With none found, the default browser (``os.startfile``).

The URL and the token are never logged and never on any command line but
the browser's.

**Bringing a window forward.** Windows has no window manager to ask, so a
"UI window" is a visible top-level window whose title starts with the
page title prefix the server sets on every page (``self-learn — ``) and
whose process is Edge, Chrome or the ``SELF_LEARN_UI_BROWSER`` program. The
first one found is restored if minimised and made the foreground window.
Windows lets that happen only for a process the person just used (the tray
grants it to this opener's process alone, after starting it); when it
refuses, Windows flashes the window's taskbar button instead. Nothing else
is ever focused.

**No console windows.** This is a GUI program. The only console program it
can start is ``schtasks.exe`` (through the supervisor facade, to start a
registered UI task); before that it gives itself a console that has no
window (:func:`ensure_hidden_console`), so the child shares it instead of
opening one. When no such console can be had, the task is not started.

On every system but Windows it refuses to run (exit 64) before it reads
its arguments: ``scripts/self-learn-ui-open`` is the opener there.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import ntpath
import os
import re
import socket
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence, cast

PROG = "self-learn-open"
#: The Linux script's page check, verbatim (``[[ "$PAGE" =~ … ]]``).
PAGE_RE = re.compile(r"/(inbox|overseer-report)(/[A-Za-z0-9._~-]*)*/?")
#: A record id: one path segment of the Linux page alphabet, no ``..``.
RECORD_RE = re.compile(r"[A-Za-z0-9._~-]+")
DEFAULT_PORT = "7357"
#: The Linux readiness budget (``_i < 50`` steps of 0.1 s), as wall-clock time.
READY_BUDGET_SECS = 5.0
READY_STEP_SECS = 0.1
#: One connect attempt. A refused loopback connect on Windows can take about
#: two seconds (the SYN is retried), so the probe gives up early instead.
PROBE_TIMEOUT_SECS = 0.25
#: ``curl --max-time 2`` in the Linux script.
NAVIGATE_TIMEOUT_SECS = 2.0
#: Asking the service manager about the UI task, and starting it (``timeout 4
#: systemctl --user …`` on Linux; a task start also waits for its process).
TASK_STATUS_TIMEOUT_SECS = 4.0
TASK_START_TIMEOUT_SECS = 10.0
#: The idle window ``systemd/self-learn-ui.service`` runs the server with: the
#: unit sets no ``SELF_LEARN_UI_IDLE_EXIT_SECONDS``, so the server's default
#: under systemd applies (``env.DEFAULT_UI_IDLE_EXIT_SECONDS``, armed by
#: ``INVOCATION_ID``). ``tests/test_windows_desktop.py`` reads the unit file
#: and fails if the two part.
UNIT_IDLE_EXIT_SECONDS = 600
IDLE_ENV = "SELF_LEARN_UI_IDLE_EXIT_SECONDS"
BROWSER_ENV = "SELF_LEARN_UI_BROWSER"
PORT_ENV = "SELF_LEARN_UI_PORT"
TOKEN_COOKIE = "slu_token"
WINDOW_TITLE_PREFIX = "self-learn — "
#: Process images whose windows can be a UI window, besides the program
#: ``SELF_LEARN_UI_BROWSER`` names.
BROWSER_IMAGES = ("msedge.exe", "chrome.exe")
#: How long :func:`ensure_hidden_console` keeps trying to attach.
HIDDEN_CONSOLE_SECS = 5.0
#: The console helper: it lends its console without a window and ends as
#: soon as the process named by its argument shares that console (or after
#: 10 s). Not "a second process": a venv's python.exe is a launcher that
#: runs the real interpreter in the same console, so two are there from the
#: start (seen on the runner).
HIDDEN_CONSOLE_HELPER = ("import ctypes, sys, time\n"
                         "me = int(sys.argv[1]); k = ctypes.WinDLL('kernel32'); ids = (ctypes.c_uint32 * 64)()\n"
                         "end = time.monotonic() + 10\n"
                         "while time.monotonic() < end and me not in list(ids)[:k.GetConsoleProcessList(ids, 64)]:\n"
                         "    time.sleep(0.01)\n")
#: How long an opener waits for another one (of this user and ledger) to
#: finish starting the server: that one's task status, task start and
#: readiness wait, with room to spare.
STARTUP_LOCK_WAIT_SECS = TASK_STATUS_TIMEOUT_SECS + TASK_START_TIMEOUT_SECS + READY_BUDGET_SECS + 6.0
#: The server this opener started, beside the token: its process number,
#: image, creation time, port and ledger identity, for the tray's restart.
RECORD_NAME = "ui-server.json"
#: How long a restart waits for the old server's port to close.
STOP_WAIT_SECS = 10.0
#: The status line of an HTTP answer, the only part of it the opener reads.
STATUS_LINE_RE = re.compile(rb"HTTP/1\.[01] ([1-5][0-9][0-9])(?: [^\r\n]*)?")
#: A token the server mints (``secrets.token_urlsafe``) and the cookie can carry.
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{1,256}")
#: Environment entries naming a path the server (or the opener the tray
#: starts) reads, and whether that reader expands ``~`` in it. A relative one
#: is made absolute before the child's working directory changes.
CHILD_PATH_VARS = (("SELF_LEARN_HOME", True), ("XDG_CACHE_HOME", True), ("XDG_RUNTIME_DIR", False),
                   ("XDG_CONFIG_HOME", True), ("SELF_LEARN_CLAUDE_DIR", True), ("CLAUDE_CONFIG_DIR", True))
#: Environment entries naming a program (one path, or a JSON array).
CHILD_PROGRAM_VARS = ("SELF_LEARN_UI_CLI_BIN", "SELF_LEARN_UI_BROWSER", "SELF_LEARN_UI_OPEN_BIN")
USAGE_EXIT = 2
NOT_WINDOWS_EXIT = 64

#: Browsers: (image, default-browser ProgId prefix, Program Files candidates
#: as (environment variable, path below it)).
BROWSERS = (
    ("msedge.exe", "MSEdge", (("ProgramFiles(x86)", r"Microsoft\Edge\Application\msedge.exe"),
                              ("ProgramFiles", r"Microsoft\Edge\Application\msedge.exe"))),
    ("chrome.exe", "ChromeHTML", (("ProgramFiles", r"Google\Chrome\Application\chrome.exe"),
                                  ("ProgramFiles(x86)", r"Google\Chrome\Application\chrome.exe"),
                                  ("LOCALAPPDATA", r"Google\Chrome\Application\chrome.exe"))),
)
APP_PATHS = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
URL_CHOICE = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice"


def log(message: str) -> None:
    """One line on stderr, when there is one (a GUI program has none)."""
    stream = sys.stderr
    if stream is not None:
        try:
            print(f"{PROG}: {message}", file=stream, flush=True)
        except (OSError, ValueError):
            pass


# ------------------------------------------------------------------ arguments


class UsageError(ValueError):
    """A bad command line; its text is the Linux script's message."""


@dataclass
class Request:
    record: str = ""
    page: str = ""
    print_paths: bool = False


def parse_args(argv: Sequence[str]) -> Request:
    """The Linux script's argument loop: a repeated option's last value
    wins, ``--page`` gains a leading slash, and every error is one line."""
    req = Request()
    args = list(argv)
    while args:
        arg = args.pop(0)
        if arg in ("--record", "--page"):
            if not args:
                raise UsageError(f"{arg} requires a value")
            value = args.pop(0)
            if arg == "--record":
                if not RECORD_RE.fullmatch(value) or ".." in value:
                    raise UsageError(f"--record takes a record id (letters, digits, '.', '_', '~', '-'), got: {value}")
                req.record = value
            else:
                page = value if value.startswith("/") else "/" + value
                if not PAGE_RE.fullmatch(page) or ".." in page:
                    raise UsageError(f"--page takes an /inbox or /overseer-report path, got: {value}")
                req.page = page
        elif arg == "--print-paths":
            req.print_paths = True
        else:
            raise UsageError(f"unknown argument: {arg}")
    return req


def page_url(port: str, req: Request, token: str) -> str:
    """The Linux script's URL shape: the page, else the record, else ``/``,
    then ``?token=`` when there is a token."""
    if req.page:
        url = f"http://127.0.0.1:{port}{req.page}"
    elif req.record:
        url = f"http://127.0.0.1:{port}/record/{req.record}"
    else:
        url = f"http://127.0.0.1:{port}/"
    return f"{url}?token={token}" if token else url


def program_override(value: str, name: str) -> list[str]:
    """A program named in the environment: one path taken whole (Windows
    paths are not shell syntax), or a JSON array of strings, the program
    first. A ``.cmd`` or ``.bat`` program is refused."""
    if value.lstrip().startswith("["):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{name} is not a JSON array: {exc}") from exc
        if not (isinstance(parsed, list) and parsed and all(isinstance(a, str) and a for a in parsed)):
            raise ValueError(f"{name} must be a JSON array of non-empty strings")
        prefix = list(parsed)
    else:
        prefix = [value]
    if prefix[0].lower().rstrip(" .").endswith((".cmd", ".bat")):
        raise ValueError(f"{name} names a batch shim, which is never run: {prefix[0]}")
    return prefix


def beside_interpreter(stem: str) -> list[str]:
    """``<stem>.exe`` beside this interpreter (the copy installed with this
    package), else the bare name, which the process interface looks up on
    PATH only."""
    candidate = Path(sys.executable).parent / f"{stem}.exe"
    return [str(candidate)] if candidate.is_file() else [stem]


def parse_port(value: str) -> int:
    """The UI port: ASCII digits only, from 1 to 65535 (so nothing in it can
    become part of a URL's host). Raises :class:`ValueError` otherwise."""
    if not (isinstance(value, str) and value.isascii() and value.isdigit()):
        raise ValueError(f"{PORT_ENV} must be a port number from 1 to 65535")
    number = int(value)
    if not 1 <= number <= 65535:
        raise ValueError(f"{PORT_ENV} must be a port number from 1 to 65535")
    return number


def fully_qualified(path: str) -> bool:
    """A Windows path that names one file wherever it is used from: a drive
    (``C:``) or a share (``\\\\server\\share``), then a root. ``\\x.exe``
    (the current drive) and ``C:x.exe`` (that drive's current folder) are not."""
    drive, rest = ntpath.splitdrive(path)
    return bool(drive) and rest.startswith(("\\", "/"))


def absolute_child_env(environ: Mapping[str, str], cwd: str | None = None) -> dict[str, str]:
    """A copy of *environ* in which every path the server or the opener
    reads (:data:`CHILD_PATH_VARS`) and every program override with a folder
    in it (:data:`CHILD_PROGRAM_VARS`) is absolute, resolved against *cwd*
    (default: this process's folder), the way this process reads it. A child
    started in another folder then means the same ledger, cache, token and
    programs."""
    base = os.path.abspath(cwd or os.getcwd())
    env = dict(environ)

    def absolute(path: str) -> str:
        return path if os.path.isabs(path) else os.path.normpath(os.path.join(base, path))

    for name, expands in CHILD_PATH_VARS:
        value = env.get(name)
        if value:
            env[name] = absolute(os.path.expanduser(value) if expands else value)
    for name in CHILD_PROGRAM_VARS:
        value = env.get(name)
        if not value:
            continue
        try:
            argv = program_override(value, name)
        except ValueError:
            continue  # refused by its reader, as before
        first = argv[0]
        if os.path.isabs(first) or not (os.sep in first or (os.altsep and os.altsep in first)):
            continue  # absolute, or a bare name looked up on PATH
        argv[0] = absolute(first)
        env[name] = json.dumps(argv) if value.lstrip().startswith("[") else argv[0]
    return env


# ------------------------------------------------------------ the sequence


class Ops:
    """Everything the sequence asks of the system. :class:`WindowsOps` is
    the real one; tests replace single methods."""

    clock: Callable[[], float] = staticmethod(time.monotonic)
    sleep: Callable[[float], None] = staticmethod(time.sleep)

    def port(self) -> str:
        """The UI port in canonical form; :class:`ValueError` when
        ``SELF_LEARN_UI_PORT`` is not a port number."""
        return str(parse_port(os.environ.get(PORT_ENV) or DEFAULT_PORT))

    def token_path(self) -> Path:
        from .middleware import resolve_token_path

        return resolve_token_path()

    def read_token(self, path: Path) -> str:
        """The token as ``$(cat …)`` reads it (trailing newlines dropped);
        empty when the file cannot be read."""
        try:
            return path.read_text(encoding="utf-8").rstrip("\n")
        except (OSError, UnicodeDecodeError):
            return ""

    def port_open(self, port: str) -> bool:
        try:
            number = parse_port(port)
            with socket.create_connection(("127.0.0.1", number), timeout=PROBE_TIMEOUT_SECS):
                return True
        except (OSError, ValueError, OverflowError):
            return False

    @contextlib.contextmanager
    def startup_lock(self, port: str) -> Iterator[bool]:
        """Held while this opener decides whether to start the server and
        waits for it; yields whether it is held (false: another opener kept
        it past the bound). Here: no other opener exists."""
        yield True

    def ensure_server(self, port: str) -> tuple[bool, bool]:
        """``(already_up, started)``, as the Linux script's
        ``_PRE_STATE == active`` and ``_START_OK``."""
        raise NotImplementedError

    def navigate(self, port: str, token: str, page: str) -> int | None:
        """POST ``/navigate`` to the literal loopback address; the HTTP
        status, or ``None`` when no status came back within one
        :data:`NAVIGATE_TIMEOUT_SECS` deadline for the connect, the request
        and the answer together, or anything at all went wrong. One request
        on one socket: a redirect is a status like any other (never
        followed), and nothing the peer sent is kept or logged."""
        import urllib.parse

        deadline = time.monotonic() + NAVIGATE_TIMEOUT_SECS

        def left() -> float:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("navigate deadline")
            return remaining

        try:
            number = parse_port(port)
            if not TOKEN_RE.fullmatch(token) or not PAGE_RE.fullmatch(page):
                return None
            body = urllib.parse.urlencode({"path": page}).encode("ascii")
            head = (f"POST /navigate HTTP/1.1\r\nHost: 127.0.0.1:{number}\r\n"
                    f"Cookie: {TOKEN_COOKIE}={token}\r\nHX-Request: true\r\n"
                    "Content-Type: application/x-www-form-urlencoded\r\n"
                    f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode("ascii")
            with socket.create_connection(("127.0.0.1", number), timeout=left()) as sock:
                sock.settimeout(left())
                sock.sendall(head + body)
                answer = b""
                while b"\r\n" not in answer and len(answer) <= 1024:
                    sock.settimeout(left())
                    chunk = sock.recv(256)
                    if not chunk:
                        break
                    answer += chunk
        except Exception:  # noqa: BLE001 - any failure is "no answer"; its text may hold the peer's bytes
            return None
        line, sep, _rest = answer.partition(b"\r\n")
        found = STATUS_LINE_RE.fullmatch(line) if sep else None
        return int(found.group(1)) if found else None

    def find_window(self) -> object | None:
        return None

    def focus(self, window: object) -> bool:
        return False

    def launch(self, url: str) -> bool:
        raise NotImplementedError


def wait_ready(ops: Ops, token_path: Path, before: str, port: str) -> str:
    """The Linux readiness wait on one wall-clock budget: a token that
    differs from *before*, then a connect; an unchanged token with a connect
    also counts. Returns why it stopped (``fresh``, ``connected``,
    ``timeout``), for the tests."""
    deadline = ops.clock() + READY_BUDGET_SECS
    while ops.clock() < deadline:
        now = ops.read_token(token_path)
        if now and now != before:
            break
        if ops.port_open(port):
            return "connected"
        ops.sleep(READY_STEP_SECS)
    else:
        return "timeout"
    while ops.clock() < deadline:
        if ops.port_open(port):
            return "fresh"
        ops.sleep(READY_STEP_SECS)
    return "timeout"


def run(req: Request, ops: Ops) -> int:
    """Steps 0 to 4 of the module docstring. 0 when something was shown (or
    asked to show), 1 when nothing could be opened at all, 2 for a port
    setting that is not a port."""
    try:
        port = ops.port()
    except ValueError as exc:
        log(str(exc))
        return USAGE_EXIT
    token_path = ops.token_path()
    with ops.startup_lock(port) as held:
        before = ops.read_token(token_path)
        if held:
            already_up, started = ops.ensure_server(port)
        else:
            log("another opener is still starting the web UI; this one starts nothing")
            already_up, started = ops.port_open(port), False
        if not already_up and started:
            wait_ready(ops, token_path, before, port)
    token = ops.read_token(token_path)
    url = page_url(port, req, token)
    if req.page and token:
        if ops.navigate(port, token, req.page) == 204:
            window = ops.find_window()
            if window is not None:
                ops.focus(window)
                return 0
            # The page that took it is not a window this opener can show
            # (a background tab, another browser): open one that is.
    elif not req.page:
        window = ops.find_window()
        if window is not None:
            ops.focus(window)
            return 0
    return 0 if ops.launch(url) else 1


# ---------------------------------------------------------- Windows system


@dataclass
class HiddenConsole:
    """What :func:`ensure_hidden_console` did. ``state``: ``attached`` (this
    process now has a console without a window), ``already`` (it had a
    console: its children share that one), ``failed`` (it has none: a console
    child would open a visible window, so callers start none).
    ``helper_pid``: the helper's process number, for the tests (it has ended
    by the time this is returned)."""

    state: str
    helper_pid: int | None = None


def stop_identified(pid: int, identity: Any) -> bool:
    """End exactly the process *identity* describes, through the process
    interface's hard stop for an identified process (a job opened on that
    process and checked against the identity on the same handle, then
    terminated; never by bare process number, never by name). False when
    there was nothing to end: no identity, one from before this boot, or the
    process is gone or is another one."""
    from self_learn.primitives import procs

    if identity is None or procs.identity_predates_boot(identity):
        return False
    handle = procs.contain_child(pid, expect=identity)
    if handle is None:
        return False
    procs.terminate_contained(handle)
    return True


def ensure_hidden_console() -> HiddenConsole:
    """Give this process a console that has no window, so the console
    programs it starts share it instead of each opening a window (a GUI
    process has no console, and a console child of one gets a new, visible
    console).

    How: a console helper is started detached (``CREATE_NO_WINDOW``: a
    console without a window) and this process attaches to its console. The
    helper ends by itself as soon as this process shares its console, and
    this waits until it has (the console stays while this process is
    attached). When attaching fails, the helper is ended here, with its
    console. Never by ending its tree after an attach: the console host is
    one of its descendants, and ending it would leave this process attached
    to a dead console (every console child then fails to start, 0xC0000142,
    seen on the runner)."""
    if sys.platform != "win32":
        raise OSError("a console without a window is a Windows matter")
    import ctypes

    import pywintypes
    import win32console

    from self_learn.primitives import procs

    pids = (ctypes.c_uint32 * 1)()
    if ctypes.WinDLL("kernel32", use_last_error=True).GetConsoleProcessList(pids, 1):
        return HiddenConsole("already")
    python = Path(sys.executable).with_name("python.exe")
    if not python.is_file():
        log("no python.exe beside this interpreter: no console without a window")
        return HiddenConsole("failed")
    try:
        holder = procs.spawn_detached([str(python), "-I", "-S", "-c", HIDDEN_CONSOLE_HELPER, str(os.getpid())])
    except OSError as exc:
        log(f"could not start a console helper ({exc.strerror or type(exc).__name__}): "
            "no console without a window")
        return HiddenConsole("failed")
    identity = procs.process_identity(holder.pid)
    state = "failed"
    try:
        # The helper's console exists only once its start-up has made it, a
        # moment after the process itself: attaching earlier fails, so try
        # for a while.
        deadline = time.monotonic() + HIDDEN_CONSOLE_SECS
        while True:
            try:
                win32console.AttachConsole(holder.pid)
                state = "attached"
                break
            except pywintypes.error as exc:
                if time.monotonic() >= deadline:
                    log(f"could not attach to a console without a window ({exc.winerror})")
                    break
            time.sleep(0.05)
    finally:
        try:
            if state == "attached":
                if not wait_gone(holder.pid, identity, HIDDEN_CONSOLE_SECS):
                    log("the console helper has not ended yet; it ends by itself within 10 s")
            else:
                stop_identified(holder.pid, identity)
        except Exception as exc:  # noqa: BLE001 - it ends by itself within 10 s anyway
            log(f"could not end the console helper ({type(exc).__name__})")
    return HiddenConsole(state, holder.pid)


def wait_gone(pid: int, identity: Any, secs: float) -> bool:
    """Wait until *pid* no longer names the process *identity* describes."""
    from self_learn.primitives import procs

    deadline = time.monotonic() + secs
    while True:
        if identity is None or procs.process_identity(pid) != identity:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


def allow_foreground(pid: int) -> None:
    """Let the process *pid* (the opener this process just started) bring a
    window forward (``AllowSetForegroundWindow(pid)``); Windows honours it
    only while this process may set the foreground itself (it just got the
    click). No other process is granted anything."""
    if sys.platform != "win32" or not isinstance(pid, int) or pid <= 0:
        return
    import ctypes

    try:
        ctypes.WinDLL("user32", use_last_error=True).AllowSetForegroundWindow(ctypes.c_uint32(pid))
    except (OSError, AttributeError):
        pass


def _registry_value(root: int, key: str, value: str | None) -> str | None:
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(root, key, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as handle:
            data, kind = winreg.QueryValueEx(handle, value or "")
    except OSError:
        return None
    if kind == winreg.REG_EXPAND_SZ and isinstance(data, str):
        data = winreg.ExpandEnvironmentStrings(data)
    return data if isinstance(data, str) and data else None


def usable_program(path: str | None) -> str | None:
    """An absolute ``.exe`` that exists as a file, else ``None`` (quotes
    around a registry value are dropped). On Windows absolute means fully
    qualified (:func:`fully_qualified`: a drive or share, then a root), so the
    file checked is the file the process interface starts from any folder."""
    if not path:
        return None
    path = path.strip().strip('"')
    if os.name == "nt" and not fully_qualified(path):
        return None
    if not (os.path.isabs(path) and path.lower().endswith(".exe") and os.path.isfile(path)):
        return None
    return path


def browser_candidates(environ: Mapping[str, str], registry: Callable[[int, str, str | None], str | None],
                       hives: Sequence[int], app_paths: str = APP_PATHS) -> list[list[str]]:
    """The browsers to try, in order: ``SELF_LEARN_UI_BROWSER``, then Edge
    and Chrome by their App Paths entry (each hive in *hives*, the current
    user's first) and by the known install folders, the default browser's
    first when it is one of the two."""
    found: list[list[str]] = []
    override = environ.get(BROWSER_ENV)
    if override:
        try:
            found.append(program_override(override, BROWSER_ENV))
        except ValueError as exc:
            log(str(exc))
    choice = (registry(hives[0], URL_CHOICE, "ProgId") or "") if hives else ""
    order = sorted(BROWSERS, key=lambda b: 0 if choice.startswith(b[1]) else 1)
    for image, _prog_id, folders in order:
        paths = [registry(hive, f"{app_paths}\\{image}", None) for hive in hives]
        paths += [os.path.join(environ[var], below) for var, below in folders if environ.get(var)]
        for path in paths:
            program = usable_program(path)
            if program and [program] not in found:
                found.append([program])
                break
    return found


def ledger_key() -> str:
    """The ledger's canonical identity (``names.registration_key`` of the
    absolute ledger home), as every per-ledger name here is made from."""
    from self_learn.primitives import names

    return names.registration_key(Path(os.path.abspath(names.ledger_home())))


def startup_lock_name(key: str, port: str) -> str:
    """The startup mutex: per session (``Local\\``), ledger and port."""
    digest = hashlib.sha256(f"{key}\0{port}".encode("utf-8")).hexdigest()[:32]
    return "Local\\self-learn-open-" + digest


def record_path(token_path: Path) -> Path:
    return token_path.with_name(RECORD_NAME)


def write_server_record(path: Path, pid: int, identity: Any, port: str, key: str) -> bool:
    """Record the server this process started, privately, beside the token."""
    from self_learn.primitives import fsops

    if identity is None or identity.created is None:
        return False
    data = {"pid": pid, "image": identity.image, "created": identity.created, "port": port, "ledger": key}
    try:
        if os.name == "nt":
            fsops.ensure_private_parent(path.parent)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
        fsops.private_write(path, json.dumps(data, sort_keys=True) + "\n")
    except OSError as exc:
        log(f"could not record the web UI server ({exc.strerror or type(exc).__name__})")
        return False
    return True


def recorded_server(path: Path, port: str, key: str) -> tuple[int, Any] | None:
    """``(pid, identity)`` of the server the record beside the token names,
    when it is still that very process (same image and creation time, from
    this boot) and was started for this port and ledger; ``None`` for no
    record, an unreadable or mismatched one, or a process that has gone."""
    from self_learn.primitives import procs

    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, RecursionError):
        return None
    if not (isinstance(data, dict) and type(data.get("pid")) is int and data["pid"] > 0
            and isinstance(data.get("image"), str) and type(data.get("created")) is int
            and data.get("port") == port and data.get("ledger") == key):
        return None
    live = procs.process_identity(data["pid"])
    if live is None or live.image != data["image"] or live.created != data["created"]:
        return None
    if procs.identity_predates_boot(live):
        return None
    return data["pid"], live


def wait_port(ops: Ops, port: str, *, open_: bool, secs: float) -> bool:
    """Wait until the port answers (*open_*) or stops answering."""
    deadline = ops.clock() + secs
    while True:
        if ops.port_open(port) is open_:
            return True
        if ops.clock() >= deadline:
            return False
        ops.sleep(READY_STEP_SECS)


class WindowsOps(Ops):
    """The real system calls (Windows only)."""

    def __init__(self) -> None:
        self.started: object | None = None
        self.unsafe_logged = False
        self.console_failed = False

    @contextlib.contextmanager
    def startup_lock(self, port: str) -> Iterator[bool]:
        """The per-session, per-ledger, per-port startup mutex, held from the
        "is the server up" check until it is ready or the attempt ends; a
        second opener waits for it (:data:`STARTUP_LOCK_WAIT_SECS`), and one
        that cannot get it starts nothing."""
        if sys.platform != "win32":
            raise OSError("the startup mutex is a Windows object")
        import pywintypes
        import win32api
        import win32event

        handle = None
        held = False
        try:
            try:
                handle = win32event.CreateMutex(cast(Any, None), False, startup_lock_name(ledger_key(), port))
                waited = win32event.WaitForSingleObject(handle, int(STARTUP_LOCK_WAIT_SECS * 1000))
                held = waited in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED)
            except pywintypes.error as exc:
                log(f"could not take the startup lock ({exc.winerror})")
            yield held
        finally:
            if handle is not None:
                if held:
                    try:
                        win32event.ReleaseMutex(handle)
                    except pywintypes.error:
                        pass
                win32api.CloseHandle(handle)

    def read_token(self, path: Path) -> str:
        """The token, read only from a folder and a file that pass the checks
        the server makes before it writes one (``middleware.write_token_file``:
        a private folder that is no link and is this user's; a file that is
        no link, is this user's and grants nobody else anything); empty
        otherwise."""
        from self_learn.primitives import fsops

        from .middleware import verify_private_file_windows

        if not (os.path.isdir(path.parent) and os.path.lexists(path)):
            return ""
        try:
            fsops.ensure_private_parent(path.parent)
            if fsops.is_link(path) or not fsops.owned_by_current_user(path):
                raise PermissionError(13, "the token file is a link or someone else's")
            verify_private_file_windows(path)
        except OSError as exc:
            if not self.unsafe_logged:
                self.unsafe_logged = True
                log(f"not reading the token: its folder or file is not private ({type(exc).__name__})")
            return ""
        return super().read_token(path)

    def ensure_server(self, port: str) -> tuple[bool, bool]:
        if self.port_open(port):
            return True, False
        from self_learn.primitives import names, supervisor

        task = None
        try:
            from self_learn.primitives import _supervisor_tasks

            task = _supervisor_tasks.ui_name(names.ledger_home())
            state = supervisor.status(task, timeout=TASK_STATUS_TIMEOUT_SECS).state
        except (OSError, ValueError) as exc:
            log(f"could not ask for the UI task ({type(exc).__name__})")
            state = "unknown"
        if state == "running":
            return False, True  # running or queued, and not answering yet: wait for it
        if state in ("stopped", "failed"):
            if ensure_hidden_console().state == "failed":
                log("no console without a window: not starting the UI task (schtasks.exe would show a window)")
                return False, False
            try:
                supervisor.start(task, timeout=TASK_START_TIMEOUT_SECS)  # type: ignore[arg-type]
                return False, True
            except supervisor.SupervisorError as exc:
                log(f"could not start the UI task: {exc}")
                return False, False
        if state != "missing":
            log("could not tell whether the UI task runs; starting no other server")
            return False, False
        return False, self.start_detached(port)

    def start_detached(self, port: str = DEFAULT_PORT) -> bool:
        """``self-learn-ui serve`` that outlives this program, with the Linux
        unit's idle window unless the environment names one, and every path
        it reads absolute; its identity is recorded beside the token."""
        from self_learn.primitives import procs

        env = absolute_child_env(os.environ)
        env.setdefault(IDLE_ENV, str(UNIT_IDLE_EXIT_SECONDS))
        try:
            self.started = child = procs.spawn_detached([*beside_interpreter("self-learn-ui"), "serve"],
                                                        env=env, cwd=str(Path.home()))
        except OSError as exc:
            log(f"could not start the web UI server: {exc.strerror or type(exc).__name__}")
            return False
        log("started the web UI server")
        write_server_record(record_path(self.token_path()), child.pid, procs.process_identity(child.pid),
                            port, ledger_key())
        return True

    def _allowed_images(self) -> set[str]:
        images: set[str] = set(BROWSER_IMAGES)
        override = os.environ.get(BROWSER_ENV)
        if override:
            try:
                images.add(os.path.basename(program_override(override, BROWSER_ENV)[0]).lower())
            except ValueError:
                pass
        return images

    def find_window(self) -> object | None:
        import pywintypes
        import win32gui
        import win32process

        from self_learn.primitives import procs

        images = self._allowed_images()
        found: list[int] = []

        def visit(hwnd: int, _extra: object) -> bool:
            try:
                if not win32gui.IsWindowVisible(hwnd) or win32gui.GetParent(hwnd):
                    return True
                if not win32gui.GetWindowText(hwnd).startswith(WINDOW_TITLE_PREFIX):
                    return True
                _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
                identity = procs.process_identity(pid)
                if identity is not None and os.path.basename(identity.image).lower() in images:
                    found.append(hwnd)
                    return False
            except pywintypes.error:
                pass
            return True

        try:
            win32gui.EnumWindows(visit, None)
        except pywintypes.error:
            pass  # EnumWindows reports a callback that stopped early as an error
        return found[0] if found else None

    def focus(self, window: object) -> bool:
        import pywintypes
        import win32con
        import win32gui

        hwnd = int(window)  # type: ignore[call-overload]
        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(hwnd)
            return True
        except pywintypes.error:
            return False

    def launch(self, url: str) -> bool:
        if sys.platform != "win32":
            raise OSError("the Windows opener launches browsers on Windows only")
        import winreg

        from self_learn.primitives import procs

        hives = (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE)
        for browser in browser_candidates(os.environ, _registry_value, hives):
            try:
                procs.spawn_detached([*browser, f"--app={url}"], cwd=str(Path.home()))
                return True
            except OSError as exc:
                log(f"could not start {browser[0]} ({exc.strerror or type(exc).__name__}); trying the next browser")
        try:
            os.startfile(url)  # type: ignore[attr-defined]  # the default browser
            return True
        except OSError as exc:
            log(f"could not open the default browser ({exc.strerror or type(exc).__name__})")
            return False


def restart_recorded_server(ops: WindowsOps | None = None) -> tuple[int, str]:
    """Restart the web UI server an opener started when no UI task is
    registered: under the startup mutex, end exactly the process the record
    beside the token names (only while it is still that process, started for
    this port and ledger), wait for its port to close, and start a new one
    the way the opener does. A stale or mismatched record means the web UI
    is not running: then a plain start, unless something else holds the
    port. ``(status, detail)``: 0 done (the detail says when nothing was
    running), 1 refused or failed, 124 started but not answering yet."""
    ops = ops or WindowsOps()
    try:
        port = ops.port()
    except ValueError as exc:
        return 1, str(exc)
    path = record_path(ops.token_path())
    with ops.startup_lock(port) as held:
        if not held:
            return 124, "an opener is still starting the web UI; try again in a moment"
        found = recorded_server(path, port, ledger_key())
        note = ""
        if found is not None:
            pid, identity = found
            if stop_identified(pid, identity) and not wait_port(ops, port, open_=False, secs=STOP_WAIT_SECS):
                return 1, f"the web UI was ended but port {port} still answers"
        elif ops.port_open(port):
            return 1, (f"the web UI on port {port} was not started by self-learn-open "
                       "and no UI task is registered, so it is not restarted")
        else:
            note = "the web UI was not running; it was started"
        if not ops.start_detached(port):
            return 1, "could not start the web UI server"
        if not wait_port(ops, port, open_=True, secs=2 * READY_BUDGET_SECS):
            return 124, "the web UI was started but does not answer yet"
    return 0, note


def print_paths() -> int:
    from self_learn.serve import cache_dir_readonly

    from .middleware import resolve_token_path

    print(f"cache_dir={cache_dir_readonly()}")
    print(f"token_path={resolve_token_path()}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    if os.name != "nt":  # first, before anything is read or imported
        log("this is the Windows opener; on Linux run self-learn-ui-open")
        return NOT_WINDOWS_EXIT
    args = sys.argv[1:] if argv is None else list(argv)
    try:
        req = parse_args(args)
    except UsageError as exc:
        log(str(exc))
        return USAGE_EXIT
    if req.print_paths:
        return print_paths()
    return run(req, WindowsOps())


if __name__ == "__main__":
    sys.exit(main())
