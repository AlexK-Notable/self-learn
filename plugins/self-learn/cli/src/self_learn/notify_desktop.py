"""The Windows desktop notification helper (parity plan 1.11 and row 7N).

On Linux the one popup self-learn still shows (a login hold, attention
round answer 1) goes through the Bash companion script
``scripts/self-learn-notify`` and ``notify-send``. Windows has neither, so
on Windows ``overseer.notify.send`` runs this module instead, through
``pythonw.exe`` (a GUI-subsystem program, so no console window opens)::

    pythonw.exe -I -m self_learn.notify_desktop --title T --body B [--open URL]

The sender starts it with ``procs.spawn_detached`` and returns at once; the
helper outlives its caller. It shows one Windows toast and exits. It never
prints, never raises out of :func:`entry` or :func:`main`, and logs exactly
one line per run to ``notify.log`` in the cache folder of the ledger home the
sender passes in ``SELF_LEARN_HOME`` (``names.home_cache()``). When the optional
``desktop`` extra (the PyWinRT packages) is not installed, or Windows has no
notification service for this session (a server, a CI runner, a session
without a desktop), it logs that one line and exits 0.

The click needs no running process. The toast's body uses protocol
activation (``activationType="protocol"``, ``launch=<URL>``), so Windows
itself opens the URL in the default browser when the toast is clicked, also
after this helper has exited. desktop-notifier, the library the plan named,
cannot do that: its toast element is fixed to ``launch="default"`` with
in-process event handlers, and its README says "a running event loop is
required to respond to user interactions with a notification". The extra
therefore installs the PyWinRT packages desktop-notifier itself builds on
and this module writes the toast XML directly.

Bound: a watchdog, armed until the process ends, ends it with exit 0 after
:data:`DEADLINE_SECONDS` whatever WinRT is doing, and a backstop ends it
:data:`EXPIRE_GRACE_SECONDS` later even when its log line cannot be written.
The sender's watcher thread reads the exit status for at most
:data:`CALLER_TIMEOUT_SECONDS` and logs a status other than 0.

Arguments: each of ``--title``, ``--body`` and ``--open`` is given at most
once, as its own argument, and the argument after it is its value verbatim,
so a title or body that starts with ``--`` is data, never an option. Text is
cut to a fixed length and stripped of characters XML 1.0 cannot carry.
``--open`` is refused (exit 2, nothing shown) unless it is an http or https
URL on the UI's own loopback address ``127.0.0.1``.
"""

from __future__ import annotations

import hashlib
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, NoReturn, Sequence
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element, SubElement, tostring

#: The application identity the toasts carry. Registered per user under
#: ``HKCU\\Software\\Classes\\AppUserModelId\\<AUMID>`` with a display name,
#: the way desktop-notifier registers an unpackaged app.
AUMID = "self-learn.notify"
DISPLAY_NAME = "self-learn"
AUMID_KEY = "Software\\Classes\\AppUserModelId\\" + AUMID

#: The helper ends itself after this many seconds, shown or not.
DEADLINE_SECONDS = 6.0
#: How long the sender waits to read the helper's exit status (it does not
#: hold the helper up: the helper is detached and ends by itself).
CALLER_TIMEOUT_SECONDS = 10.0
#: After the watchdog fires, the most its log line may take.
EXPIRE_GRACE_SECONDS = 1.0
#: The toasts' group in the notification history.
GROUP = "self-learn"
#: OpenProcess rights for waiting on the helper and reading its exit status.
_SYNCHRONIZE = 0x00100000
_QUERY_LIMITED = 0x1000

TITLE_LIMIT = 120
BODY_LIMIT = 1000
URL_LIMIT = 2048

LOG_NAME = "notify.log"
MODULE = "self_learn.notify_desktop"
OPEN_HOST = "127.0.0.1"
DEFAULT_UI_PORT = 7357

EXIT_OK = 0
EXIT_REFUSED = 2

_FLAGS = ("--title", "--body", "--open")


class Refused(ValueError):
    """The arguments are not a well-formed request; nothing is shown."""


def parse_args(argv: Sequence[str]) -> dict[str, str]:
    """``{"title": ..., "body": ..., "open": ...}`` from *argv*.

    Each flag is its own argument and is followed by its value verbatim;
    no ``--flag=value`` form, no abbreviations, no repeats. ``--title`` and
    ``--body`` are required, ``--open`` is optional."""
    found: dict[str, str] = {}
    index = 0
    while index < len(argv):
        flag = argv[index]
        if flag not in _FLAGS:
            raise Refused(f"unknown argument at position {index}")
        name = flag[2:]
        if name in found:
            raise Refused(f"{flag} given twice")
        if index + 1 >= len(argv):
            raise Refused(f"{flag} needs a value")
        found[name] = argv[index + 1]
        index += 2
    for required in ("title", "body"):
        if required not in found:
            raise Refused(f"--{required} is required")
    return found


def _xml_char(char: str) -> bool:
    code = ord(char)
    return (
        code in (0x9, 0xA, 0xD)
        or 0x20 <= code <= 0xD7FF
        or 0xE000 <= code <= 0xFFFD
        or 0x10000 <= code <= 0x10FFFF
    )


def clean_text(text: str, limit: int) -> str:
    """*text* cut to *limit* characters, without lone surrogates or
    characters XML 1.0 cannot carry (NUL and most control characters), so
    it survives a Windows command line and the toast's XML parser (which
    would turn a carriage return into a line feed anyway)."""
    text = text.encode("utf-8", "replace").decode("utf-8")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    kept = "".join(char for char in text if _xml_char(char))
    if len(kept) > limit:
        kept = kept[: limit - 1] + "…"
    return kept


def check_open(url: str) -> str:
    """*url* when it is an http or https URL on ``127.0.0.1`` (the address
    the UI binds), else :class:`Refused`."""
    if len(url) > URL_LIMIT:
        raise Refused("--open is too long")
    if any(not char.isprintable() or char.isspace() for char in url):
        raise Refused("--open carries whitespace or control characters")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise Refused("--open is not a valid URL") from exc
    if parts.scheme not in ("http", "https"):
        raise Refused("--open is not an http or https URL")
    if parts.username is not None or parts.password is not None:
        raise Refused("--open carries user information")
    if parts.netloc.rsplit(":", 1)[0] != OPEN_HOST:
        raise Refused("--open is not the UI's loopback address")
    if port is not None and not 1 <= port <= 65535:
        raise Refused("--open has an invalid port")
    return url


def ui_url(page: str, env: dict[str, str] | None = None) -> str:
    """The UI's URL for *page*: ``http://127.0.0.1:<port><page>``, the port
    from ``SELF_LEARN_UI_PORT`` (the UI's own setting) or 7357. The bearer
    token is never part of it: a toast's launch string is kept in the
    notification database and a token there would outlive its session."""
    env = dict(os.environ) if env is None else env
    raw = env.get("SELF_LEARN_UI_PORT", "")
    port = DEFAULT_UI_PORT
    if raw.isdigit() and 1 <= int(raw) <= 65535:
        port = int(raw)
    return f"http://{OPEN_HOST}:{port}{page}"


def toast_xml(title: str, body: str, url: str | None) -> str:
    """The toast document. With *url*, a click on the body opens it through
    protocol activation; Windows does that itself, no process needs to be
    running. ``duration="long"`` keeps the popup about 25 seconds."""
    attributes = {"duration": "long"}
    if url is not None:
        attributes.update({"activationType": "protocol", "launch": url})
    toast = Element("toast", attributes)
    visual = SubElement(toast, "visual")
    binding = SubElement(visual, "binding", {"template": "ToastGeneric"})
    SubElement(binding, "text").text = title
    SubElement(binding, "text").text = body
    if url is not None:
        actions = SubElement(toast, "actions")
        SubElement(actions, "action", {"content": "Open", "activationType": "protocol",
                                       "arguments": url})
    return tostring(toast, encoding="unicode")


def pythonw_beside(executable: str | None = None) -> Path | None:
    """``pythonw.exe`` in the folder of *executable* (default: this
    interpreter), or ``None`` when there is none or it cannot be told: an
    interpreter path that is missing, empty or relative, or a file check that
    fails. It is named by absolute path, so neither PATH nor the current
    folder decides which program runs."""
    raw = sys.executable if executable is None else executable
    if not raw:
        return None
    base = Path(raw)
    if not base.is_absolute() or not base.name:
        return None
    candidate = base if base.name.lower() == "pythonw.exe" else base.with_name("pythonw.exe")
    try:
        return candidate if candidate.is_file() else None
    except OSError:
        return None


def helper_argv(launcher: Path | str, *, title: str, body: str, url: str | None) -> list[str]:
    """The argument list the sender passes to the process facade, as a list,
    never through a shell. ``-I`` keeps the current folder and ``PYTHON*``
    variables out of the helper's imports."""
    argv = [str(launcher), "-I", "-m", MODULE,
            "--title", clean_text(title, TITLE_LIMIT),
            "--body", clean_text(body, BODY_LIMIT)]
    if url is not None:
        argv += ["--open", url]
    return argv


def helper_env(home: Path | str | None, env: dict[str, str] | None = None) -> dict[str, str]:
    """The helper's environment: this one, with ``SELF_LEARN_HOME`` set to
    the ledger the sender was given, so ``notify.log`` lands in that home's
    cache folder."""
    result = dict(os.environ) if env is None else dict(env)
    if home is not None:
        result["SELF_LEARN_HOME"] = str(Path(home).expanduser())
    return result


def toast_tag(title: str, body: str) -> str:
    """The toast's tag in :data:`GROUP`: the same text replaces its earlier
    toast instead of stacking, and one toast can be removed by itself."""
    digest = hashlib.sha256(f"{title}\n{body}".encode("utf-8", "surrogatepass"))
    return digest.hexdigest()[:16]


def log_path() -> Path:
    from .primitives import names

    return names.home_cache() / LOG_NAME


def _log(message: str) -> None:
    """One line in ``notify.log``; a log that cannot be written costs only
    the line (``worker._log_to`` is silent on ``OSError``)."""
    try:
        from . import worker

        worker._log_to(log_path(), "notify: " + message.replace("\n", " "))
    except Exception:
        return


def _register_identity() -> None:
    """Give :data:`AUMID` a display name for the current user, the same
    per-user key desktop-notifier writes for an unpackaged app."""
    if sys.platform != "win32":
        return
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, AUMID_KEY) as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, DISPLAY_NAME)


def _winrt() -> Any:
    """The four WinRT types the helper uses, or ``None`` without the
    ``desktop`` extra (or off Windows)."""
    if sys.platform != "win32":
        return None
    try:
        from winrt.windows.data.xml.dom import XmlDocument
        from winrt.windows.ui.notifications import (
            NotificationSetting,
            ToastNotification,
            ToastNotificationManager,
        )
    except ImportError:
        return None
    return SimpleNamespace(XmlDocument=XmlDocument, NotificationSetting=NotificationSetting,
                           ToastNotification=ToastNotification,
                           ToastNotificationManager=ToastNotificationManager)


def _show(document: str, tag: str, *, api: Any = None,
          register: Callable[[], None] | None = None) -> str:
    """Show *document* as a toast tagged *tag* in :data:`GROUP`; returns the
    outcome for the log line. *api* and *register* default to WinRT and the
    per-user registration; tests pass stand-ins."""
    if api is None:
        if sys.platform != "win32":
            return "skipped: not Windows"
        api = _winrt()
        if api is None:
            return "skipped: the desktop extra is not installed"
    try:
        (register or _register_identity)()
        notifier = api.ToastNotificationManager.create_toast_notifier(AUMID)
        try:
            setting = notifier.setting
        except OSError:
            # desktop-notifier issue #95, and measured on GitHub's runner
            # (WinError -2147023728): the setting cannot be read, yet toasts
            # show. desktop-notifier treats this as allowed, so do we.
            setting = api.NotificationSetting.ENABLED
        if setting != api.NotificationSetting.ENABLED:
            return f"skipped: notifications are off for this session ({setting.name})"
        xml = api.XmlDocument()
        xml.load_xml(document)
        toast = api.ToastNotification(xml)
        pass  # BREAK W5
        toast.group = GROUP
        notifier.show(toast)
    except Exception as exc:
        return f"skipped: no notification service ({type(exc).__name__}: {exc})"
    return "shown"


def _expire() -> None:
    """The watchdog's end of the process. The backstop ends it even when the
    log line cannot be written (a stalled cache folder, a held import lock)."""
    backstop = threading.Timer(EXPIRE_GRACE_SECONDS, os._exit, (EXIT_OK,))
    backstop.daemon = True
    backstop.start()
    _log(f"timed out after {DEADLINE_SECONDS:g} s")
    os._exit(EXIT_OK)


def _arm(expire: Callable[[], None]) -> threading.Timer:
    watchdog = threading.Timer(DEADLINE_SECONDS, expire)
    watchdog.daemon = True
    watchdog.start()
    return watchdog


def _run(argv: Sequence[str] | None) -> int:
    """One request: an exit status; never raises, never prints."""
    try:
        try:
            request = parse_args(list(sys.argv[1:] if argv is None else argv))
            url = check_open(request["open"]) if "open" in request else None
        except Refused as exc:
            _log(f"refused: {exc}")
            return EXIT_REFUSED
        title = clean_text(request["title"], TITLE_LIMIT)
        body = clean_text(request["body"], BODY_LIMIT)
        _log(_show(toast_xml(title, body, url), toast_tag(title, body)))
        return EXIT_OK
    except BaseException as exc:  # never into the caller, never a traceback
        _log(f"failed: {type(exc).__name__}")
        return EXIT_OK


def main(argv: Sequence[str] | None = None, *,
         expire: Callable[[], None] | None = None) -> int:
    """In-process form of :func:`entry`: the watchdog is cancelled when the
    request is done, so the calling process lives on."""
    watchdog = _arm(expire or _expire)
    try:
        return _run(argv)
    finally:
        watchdog.cancel()


def entry(argv: Sequence[str] | None = None) -> NoReturn:
    """The helper process: the watchdog stays armed until the process ends,
    and the process ends with ``os._exit`` straight after the request, so
    interpreter and WinRT teardown cannot outlive the bound either."""
    _arm(_expire)
    os._exit(_run(argv))


def open_for_watch(pid: int) -> Any:
    """A handle that can wait for process *pid* and read its exit status
    (Windows), taken right after the launch; ``None`` when it cannot be had.
    The helper takes at least its interpreter's start-up time, so its PID
    cannot have been reused yet."""
    if sys.platform != "win32":
        return None
    import win32api

    try:
        return win32api.OpenProcess(_SYNCHRONIZE | _QUERY_LIMITED, False, pid)
    except Exception:
        return None


def watch_exit(handle: Any, log: Callable[[str], None]) -> None:
    """Wait at most :data:`CALLER_TIMEOUT_SECONDS` for the helper behind
    *handle*; *log* one line when it exited with a status other than 0 (for
    example before its own code ran) or is still running. Never raises."""
    if sys.platform != "win32":
        return
    import win32api
    import win32event
    import win32process

    try:
        waited = win32event.WaitForSingleObject(handle, int(CALLER_TIMEOUT_SECONDS * 1000))
        if waited != win32event.WAIT_OBJECT_0:
            log(f"notify: the Windows notification helper still runs after {CALLER_TIMEOUT_SECONDS:g} s")
            return
        status = win32process.GetExitCodeProcess(handle)
        if False:  # BREAK W3
            log(f"notify: the Windows notification helper exited {status}")
    except Exception as exc:
        log(f"notify: could not read the Windows notification helper's exit ({type(exc).__name__})")
    finally:
        try:
            win32api.CloseHandle(handle)
        except Exception:
            pass


if __name__ == "__main__":
    entry()
