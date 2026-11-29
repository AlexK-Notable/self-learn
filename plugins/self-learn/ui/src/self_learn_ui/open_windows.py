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

1. Resolve the token path from :func:`self_learn_ui.middleware.resolve_token_path`
   (the Python-owned resolution; Windows needs no shell mirror), snapshot the
   token, then make sure the server is up. A server is already up when its
   port answers or the UI's supervisor task runs (Linux: ``is-active`` says
   ``active``). Otherwise the UI task, when one is registered with
   ``primitives.supervisor`` (``_supervisor_tasks.ui_name``), is started
   through the facade; when none is, ``self-learn-ui serve`` is started
   detached through ``procs.spawn_detached`` with
   ``SELF_LEARN_UI_IDLE_EXIT_SECONDS`` set to the value the Linux unit runs
   with (:data:`UNIT_IDLE_EXIT_SECONDS`), so a server nobody registered still
   ends itself when idle. After a start, the Linux readiness wait: one 5 s
   budget for a token that differs from the snapshot, then a TCP connect on
   the port; an unchanged token with a successful connect also counts.
   Running out of time falls through to the 403 page, as on Linux.
2. With ``--page`` and a token, POST ``/navigate`` (standard library
   ``urllib``, no proxy, 2 s, the cookie and ``HX-Request`` header the
   middleware requires). 204: an open page went there; its window is brought
   forward when one is found (below) and nothing else opens. Any other
   answer or any error: open the URL as for a fresh window.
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
grants it before it starts this program); when it refuses, the window's
taskbar button flashes instead. Nothing else is ever focused.

**No console windows.** This is a GUI program. The only console program it
can start is ``schtasks.exe`` (through the supervisor facade, to start a
registered UI task); before that it gives itself a console that has no
window (:func:`ensure_hidden_console`), so the child shares it instead of
opening one.

On Linux it refuses to run (exit 64): ``scripts/self-learn-ui-open`` is the
opener there.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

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


# ------------------------------------------------------------ the sequence


class Ops:
    """Everything the sequence asks of the system. :class:`WindowsOps` is
    the real one; tests replace single methods."""

    clock: Callable[[], float] = staticmethod(time.monotonic)
    sleep: Callable[[float], None] = staticmethod(time.sleep)

    def port(self) -> str:
        return os.environ.get(PORT_ENV) or DEFAULT_PORT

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
            number = int(port)
            with socket.create_connection(("127.0.0.1", number), timeout=PROBE_TIMEOUT_SECS):
                return True
        except (OSError, ValueError, OverflowError):
            return False

    def ensure_server(self, port: str) -> tuple[bool, bool]:
        """``(already_up, started)``, as the Linux script's
        ``_PRE_STATE == active`` and ``_START_OK``."""
        raise NotImplementedError

    def navigate(self, port: str, token: str, page: str) -> int | None:
        """POST ``/navigate``; the HTTP status, or ``None`` when it could not
        ask (refused, timed out, any other error)."""
        import urllib.error
        import urllib.parse
        import urllib.request

        body = urllib.parse.urlencode({"path": page}).encode("ascii")
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/navigate", data=body, method="POST",
            headers={"Cookie": f"{TOKEN_COOKIE}={token}", "HX-Request": "true",
                     "Content-Type": "application/x-www-form-urlencoded"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=NAVIGATE_TIMEOUT_SECS) as response:
                return int(response.status)
        except urllib.error.HTTPError as exc:
            exc.close()
            return int(exc.code)
        except (OSError, ValueError):
            return None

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
    """Steps 1 to 4 of the module docstring. 0 when something was shown (or
    asked to show), 1 when nothing could be opened at all."""
    token_path = ops.token_path()
    port = ops.port()
    before = ops.read_token(token_path)
    already_up, started = ops.ensure_server(port)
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
    elif not req.page:
        window = ops.find_window()
        if window is not None:
            ops.focus(window)
            return 0
    return 0 if ops.launch(url) else 1


# ---------------------------------------------------------- Windows system


def ensure_hidden_console() -> bool:
    """Give this process a console that has no window, so the console
    programs it starts share it instead of each opening a window (a GUI
    process has no console, and a console child of one gets a new, visible
    console). True when it attached one; False when it already had a
    console or could not get one (then a child may show a window).

    How: a console helper is started detached (``CREATE_NO_WINDOW``: a
    console without a window), and this process attaches to its console.
    The helper ends by itself a few seconds later; the console stays while
    this process is attached."""
    if sys.platform != "win32":
        raise OSError("a console without a window is a Windows matter")
    import ctypes

    import pywintypes
    import win32console

    from self_learn.primitives import procs

    pids = (ctypes.c_uint32 * 1)()
    if ctypes.WinDLL("kernel32", use_last_error=True).GetConsoleProcessList(pids, 1):
        return False  # already attached to a console
    python = Path(sys.executable).with_name("python.exe")
    if not python.is_file():
        log("no python.exe beside this interpreter: console programs may show a window")
        return False
    try:
        holder = procs.spawn_detached([str(python), "-I", "-S", "-c", "import time; time.sleep(10)"])
    except OSError as exc:
        log(f"could not start a console helper ({exc}); console programs may show a window")
        return False
    # The helper's console exists only once its start-up has made it, a moment
    # after the process itself: attaching earlier fails, so try for a while.
    deadline = time.monotonic() + HIDDEN_CONSOLE_SECS
    while True:
        try:
            win32console.AttachConsole(holder.pid)
            return True
        except pywintypes.error as exc:
            if time.monotonic() >= deadline:
                log(f"could not attach to a console without a window ({exc.winerror}: {exc.strerror}); "
                    "console programs may show a window")
                return False
        time.sleep(0.05)


def allow_foreground() -> None:
    """Let the next process this one starts bring a window forward
    (``AllowSetForegroundWindow(ASFW_ANY)``); Windows honours it only while
    this process may set the foreground itself (it just got the click)."""
    if sys.platform != "win32":
        return
    import ctypes

    try:
        ctypes.WinDLL("user32", use_last_error=True).AllowSetForegroundWindow(ctypes.c_uint32(0xFFFFFFFF))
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
    around a registry value are dropped)."""
    if not path:
        return None
    path = path.strip().strip('"')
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


class WindowsOps(Ops):
    """The real system calls (Windows only)."""

    def __init__(self) -> None:
        self.started: object | None = None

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
            log(f"could not ask for the UI task ({exc}); starting the server directly")
            state = "unknown"
        if state == "running":
            return True, False
        if task is not None and state in ("stopped", "failed"):
            ensure_hidden_console()  # schtasks.exe is a console program
            try:
                supervisor.start(task, timeout=TASK_START_TIMEOUT_SECS)
                return False, True
            except supervisor.SupervisorError as exc:
                log(f"could not start the UI task: {exc}")
                return False, False
        return False, self.start_detached()

    def start_detached(self) -> bool:
        """``self-learn-ui serve`` that outlives this program, with the Linux
        unit's idle window unless the environment names one."""
        from self_learn.primitives import procs

        env = dict(os.environ)
        env.setdefault(IDLE_ENV, str(UNIT_IDLE_EXIT_SECONDS))
        try:
            self.started = procs.spawn_detached([*beside_interpreter("self-learn-ui"), "serve"],
                                                env=env, cwd=str(Path.home()))
        except OSError as exc:
            log(f"could not start the web UI server: {exc}")
            return False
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


def print_paths() -> int:
    from self_learn.serve import cache_dir_readonly

    from .middleware import resolve_token_path

    print(f"cache_dir={cache_dir_readonly()}")
    print(f"token_path={resolve_token_path()}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    if os.name != "nt":
        log("this is the Windows opener; on Linux run self-learn-ui-open")
        return NOT_WINDOWS_EXIT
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
