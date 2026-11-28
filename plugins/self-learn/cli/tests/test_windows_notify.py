"""Parity plan 1.11 and row 7N: the login-hold popup on Windows.

On Windows `overseer.notify.send` starts `self_learn.notify_desktop` under
`pythonw.exe` with `procs.spawn_detached` and returns at once; the helper
shows one toast whose click opens the UI's inbox through protocol
activation, and exits by itself. These tests prove:

- on both platforms, against a stand-in notifier: the argument, text, URL,
  toast-document, notification-setting, watchdog and launcher-lookup
  contracts, and that the helper process ends itself (the real `_expire`,
  the real `entry`);
- on Windows: the sender passes the expected argument list and home, never
  raises, and logs a helper that dies before its own code; the launcher is
  a GUI-subsystem program; hostile text crosses the command line verbatim;
- on the CI runner only (or with `SELF_LEARN_NOTIFY_LIVE=1`), because they
  show real toasts, write this user's registry or read Action Center: the
  real helper exits 0 within the bound with nothing on standard output or
  error and one log line, takes hostile text as data, and its toast sits in
  the history after it exited. They remove only their own toasts (by tag
  and group) and the app id key only when they created it. The CI step runs
  this file with and without the `desktop` extra and says which in
  `SELF_LEARN_NOTIFY_TEST_EXTRA`; a plain local run reads what is installed.

The runner has no person at its desktop: whether a toast becomes visible
and whether a click opens the browser is for the tester checklist in the
builder's report.
"""

from __future__ import annotations

import enum
import importlib.util
import json
import os
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from xml.etree.ElementTree import fromstring

import pytest

from self_learn import notify_desktop, worker
from self_learn.overseer import notify
from self_learn.primitives import names, procs

windows = pytest.mark.skipif(os.name != "nt", reason="native Windows notification contract")
linux = pytest.mark.skipif(os.name == "nt", reason="Linux notification contract")

EXTRA_VAR = "SELF_LEARN_NOTIFY_TEST_EXTRA"
LIVE_VAR = "SELF_LEARN_NOTIFY_LIVE"
UI = "http://127.0.0.1:7357/inbox"

HOSTILE = {
    "leading-dashes": "--open file:///C:/Windows/System32/calc.exe",
    "title-flag": "--title",
    "quotes": 'say "hi" \\" \\\\" \'there\'',
    "newlines": "line one\nline two\r\nline three",
    "non-ascii": "Grüße — 日本語 — emoji \U0001F600",
    "markup": "<toast launch='https://example.com'>&amp;</toast>",
    "trailing-backslash": "C:\\path\\",
}


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    home = tmp_path / "ledger"
    home.mkdir()
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("SELF_LEARN_UI_PORT", raising=False)
    return home


def _log_lines() -> list[str]:
    path = notify_desktop.log_path()
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


# --- argument and text contracts (both platforms) -------------------------


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_title_and_body_values_are_taken_verbatim(name):
    text = HOSTILE[name]
    parsed = notify_desktop.parse_args(["--title", text, "--body", text, "--open", UI])
    assert parsed == {"title": text, "body": text, "open": UI}


@pytest.mark.parametrize(
    "argv",
    [
        ["--title", "t"],
        ["--body", "b"],
        ["--title", "t", "--body"],
        ["--title", "t", "--body", "b", "--title", "u"],
        ["--title=t", "--body", "b"],
        ["--titl", "t", "--body", "b"],
        ["--title", "t", "--body", "b", "extra"],
        ["-h"],
        [],
    ],
    ids=["no-body", "no-title", "missing-value", "repeat", "equals-form", "abbreviation",
         "stray", "help", "empty"],
)
def test_malformed_arguments_are_refused(argv):
    with pytest.raises(notify_desktop.Refused):
        notify_desktop.parse_args(argv)


@pytest.mark.parametrize(
    "url",
    ["http://127.0.0.1:7357/inbox", "https://127.0.0.1:7357/inbox/att-1?x=1", "http://127.0.0.1/"],
)
def test_ui_loopback_urls_are_accepted(url):
    assert notify_desktop.check_open(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "file:///C:/Windows/System32/calc.exe",
        "ms-settings:privacy",
        "javascript:alert(1)",
        "C:\\Windows\\notepad.exe",
        "https://example.com/inbox",
        "http://localhost:7357/inbox",
        "http://[::1]:7357/inbox",
        "http://127.0.0.1.example.com/inbox",
        "http://user@127.0.0.1:7357/inbox",
        "http://127.0.0.1:99999/inbox",
        "http://127.0.0.1:7357/in box",
        "http://127.0.0.1:7357/inbox\n",
        "http://127.0.0.1:7357/" + "x" * 3000,
    ],
    ids=["file", "ms-settings", "javascript", "path", "remote", "localhost", "ipv6",
         "suffix-host", "userinfo", "bad-port", "space", "newline", "long"],
)
def test_other_open_values_are_refused(url):
    with pytest.raises(notify_desktop.Refused):
        notify_desktop.check_open(url)


def test_clean_text_cuts_and_drops_what_xml_and_the_command_line_cannot_carry():
    dirty = "a\x00b\x01c\x1bd\ud800e\tf\ng\uffffh"
    assert notify_desktop.clean_text(dirty, 100) == "ab" + "cd" + "?e\tf\ngh"
    assert notify_desktop.clean_text("a\r\nb\rc", 100) == "a\nb\nc"
    long = notify_desktop.clean_text("y" * 5000, notify_desktop.BODY_LIMIT)
    assert len(long) == notify_desktop.BODY_LIMIT and long.endswith("\u2026")


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_toast_document_carries_text_as_text_and_opens_by_protocol(name):
    text = notify_desktop.clean_text(HOSTILE[name], notify_desktop.BODY_LIMIT)
    root = fromstring(notify_desktop.toast_xml(text, text, UI))
    assert root.tag == "toast"
    assert root.get("activationType") == "protocol" and root.get("launch") == UI
    texts = root.findall("./visual/binding/text")
    assert [element.text for element in texts] == [text, text]
    (action,) = root.findall("./actions/action")
    assert action.get("activationType") == "protocol" and action.get("arguments") == UI
    assert root.find("./visual/binding/toast") is None


def test_toast_without_open_has_no_activation():
    root = fromstring(notify_desktop.toast_xml("t", "b", None))
    assert root.get("activationType") is None and root.get("launch") is None
    assert root.find("actions") is None


def test_helper_argv_is_a_list_with_text_after_its_flag():
    argv = notify_desktop.helper_argv("C:/v/Scripts/pythonw.exe", title="--body",
                                      body=HOSTILE["leading-dashes"], url=UI)
    assert argv == ["C:/v/Scripts/pythonw.exe", "-I", "-m", "self_learn.notify_desktop",
                    "--title", "--body", "--body", HOSTILE["leading-dashes"], "--open", UI]
    assert notify_desktop.parse_args(argv[4:]) == {
        "title": "--body", "body": HOSTILE["leading-dashes"], "open": UI}


def test_ui_url_follows_the_ui_port_setting():
    assert notify_desktop.ui_url("/inbox", {}) == UI
    assert notify_desktop.ui_url("/inbox", {"SELF_LEARN_UI_PORT": "8123"}) == "http://127.0.0.1:8123/inbox"
    assert notify_desktop.ui_url("/inbox", {"SELF_LEARN_UI_PORT": "nope"}) == UI


def test_refused_open_shows_nothing_and_logs_one_line(scratch, monkeypatch):
    shown = []
    monkeypatch.setattr(notify_desktop, "_show", lambda *args, **kwargs: shown.append(args))
    status = notify_desktop.main(["--title", "t", "--body", "b", "--open", "file:///etc/passwd"])
    assert status == notify_desktop.EXIT_REFUSED
    assert shown == []
    (line,) = _log_lines()
    assert "notify: refused: --open is not an http or https URL" in line


def test_a_failure_inside_the_helper_never_leaves_it(scratch, monkeypatch):
    def explode(*args, **kwargs):
        raise RuntimeError("WinRT went away")

    monkeypatch.setattr(notify_desktop, "_show", explode)
    assert notify_desktop.main(["--title", "t", "--body", "b"]) == notify_desktop.EXIT_OK
    (line,) = _log_lines()
    assert "notify: failed: RuntimeError" in line


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_hostile_text_is_shown_as_data(scratch, monkeypatch, name):
    """The whole request path in-process, with a stand-in for the toast:
    hostile title and body text is shown, as text, never refused."""
    shown = []
    monkeypatch.setattr(notify_desktop, "_show", lambda document, tag: shown.append((document, tag)) or "shown")
    text = HOSTILE[name]
    argv = notify_desktop.helper_argv("pythonw.exe", title=text, body=text + " (body)", url=UI)[4:]
    assert notify_desktop.main(argv) == notify_desktop.EXIT_OK
    ((document, tag),) = shown
    title = notify_desktop.clean_text(text, notify_desktop.TITLE_LIMIT)
    body = notify_desktop.clean_text(text + " (body)", notify_desktop.BODY_LIMIT)
    assert [element.text for element in fromstring(document).findall("./visual/binding/text")] == [title, body]
    assert tag == notify_desktop.toast_tag(title, body)
    (line,) = _log_lines()
    assert line.endswith("notify: shown")


def test_the_watchdog_ends_a_helper_that_hangs(scratch, monkeypatch):
    release = threading.Event()
    fired = []
    monkeypatch.setattr(notify_desktop, "DEADLINE_SECONDS", 0.3)
    monkeypatch.setattr(notify_desktop, "_show", lambda *args: release.wait(5) and "shown")

    def expire():
        fired.append(time.monotonic())
        release.set()

    started = time.monotonic()
    notify_desktop.main(["--title", "t", "--body", "b"], expire=expire)
    assert fired and fired[0] - started < 2.0


_HUNG = (
    "import sys, time, self_learn.notify_desktop as n\n"
    "n.DEADLINE_SECONDS = 0.3\n"
    "n.EXPIRE_GRACE_SECONDS = 20 if sys.argv[1] == 'logs' else 0.5\n"
    "n._show = lambda *args: time.sleep(60)\n"
    "if sys.argv[1] == 'log-stalls':\n"
    "    n._log = lambda message: time.sleep(60)\n"
    "n.entry(['--title', 't', '--body', 'b'])\n"
)


@pytest.mark.parametrize("case", ["logs", "log-stalls"])
def test_expire_ends_the_helper_process(scratch, case):
    """The real `_expire`, in a real helper process whose toast hangs: the
    process ends with status 0 shortly after the deadline, with its log line;
    when even the log line hangs, the backstop still ends it. With a long
    grace, a process that ends at once proves `_expire` itself ends it."""
    started = time.monotonic()
    result = subprocess.run([sys.executable, "-I", "-c", _HUNG, case], capture_output=True,
                            timeout=30, env=_child_env(scratch), stdin=subprocess.DEVNULL)
    elapsed = time.monotonic() - started
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")
    assert elapsed < 10  # deadline 0.3 s, plus interpreter start-up; the long grace is 20 s
    if case == "logs":
        (line,) = _log_lines()
        assert line.endswith("notify: timed out after 0.3 s")
    else:
        assert _log_lines() == []


_LINGERING = (
    "import threading, time, self_learn.notify_desktop as n\n"
    "n._show = lambda *args: 'shown'\n"
    "threading.Thread(target=time.sleep, args=(60,)).start()\n"
    "n.entry(['--title', 't', '--body', 'b'])\n"
)


def test_entry_ends_the_process_straight_after_the_request(scratch):
    """Whatever would hold the interpreter's shutdown (here a thread that is
    not a daemon; in life a WinRT teardown) cannot keep the helper alive."""
    started = time.monotonic()
    result = subprocess.run([sys.executable, "-I", "-c", _LINGERING], capture_output=True,
                            timeout=30, env=_child_env(scratch), stdin=subprocess.DEVNULL)
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")
    assert time.monotonic() - started < 15
    (line,) = _log_lines()
    assert line.endswith("notify: shown")


# --- the toast logic against a stand-in notifier (both platforms) ---------


class _Setting(enum.IntEnum):
    ENABLED = 0
    DISABLED_FOR_APPLICATION = 1
    DISABLED_FOR_USER = 2
    DISABLED_BY_GROUP_POLICY = 3


def _standin(setting="ENABLED", show_error=None):
    record = SimpleNamespace(ids=[], loaded=[], shown=[])

    class Notifier:
        @property
        def setting(self):
            if setting == "unreadable":
                raise OSError(-2147023728, "Element not found")
            return _Setting[setting]

        def show(self, toast):
            if show_error is not None:
                raise show_error
            record.shown.append(toast)

    class Manager:
        @staticmethod
        def create_toast_notifier(application_id):
            record.ids.append(application_id)
            return Notifier()

    class XmlDocument:
        def load_xml(self, document):
            record.loaded.append(document)

    class ToastNotification:
        def __init__(self, xml):
            self.xml, self.tag, self.group = xml, None, None

    api = SimpleNamespace(XmlDocument=XmlDocument, NotificationSetting=_Setting,
                          ToastNotification=ToastNotification, ToastNotificationManager=Manager)
    return api, record


@pytest.mark.parametrize(
    ("setting", "outcome"),
    [("ENABLED", "shown"), ("unreadable", "shown"),
     ("DISABLED_FOR_APPLICATION", "skipped: notifications are off for this session (DISABLED_FOR_APPLICATION)"),
     ("DISABLED_FOR_USER", "skipped: notifications are off for this session (DISABLED_FOR_USER)"),
     ("DISABLED_BY_GROUP_POLICY", "skipped: notifications are off for this session (DISABLED_BY_GROUP_POLICY)")],
)
def test_notification_setting_decides_whether_a_toast_is_shown(setting, outcome):
    """Switched off for self-learn, for the user or by policy: nothing is
    shown and the outcome says why. A setting that cannot be read (measured
    on GitHub's runner, desktop-notifier issue #95) is taken as on."""
    api, record = _standin(setting)
    registered = []
    document = notify_desktop.toast_xml("t", "b", UI)
    assert notify_desktop._show(document, "abc", api=api, register=lambda: registered.append(1)) == outcome
    assert record.ids == [notify_desktop.AUMID] and registered == [1]
    if outcome == "shown":
        (toast,) = record.shown
        assert record.loaded == [document]
        assert (toast.tag, toast.group) == ("abc", notify_desktop.GROUP)
    else:
        assert record.shown == []


@pytest.mark.parametrize("where", ["show", "register"])
def test_a_missing_notification_service_is_an_outcome_not_an_error(where):
    api, record = _standin(show_error=RuntimeError("no service") if where == "show" else None)

    def register():
        if where == "register":
            raise PermissionError(5, "Access is denied")

    outcome = notify_desktop._show(notify_desktop.toast_xml("t", "b", UI), "abc", api=api, register=register)
    expected = "RuntimeError: no service" if where == "show" else "PermissionError: [Errno 5] Access is denied"
    assert outcome == f"skipped: no notification service ({expected})"


def test_toast_tag_names_the_text():
    tag = notify_desktop.toast_tag("self-learn", "log in")
    assert tag == notify_desktop.toast_tag("self-learn", "log in") and len(tag) == 16
    assert tag != notify_desktop.toast_tag("self-learn", "log in again")


@pytest.mark.parametrize("case", ["none", "empty", "relative", "absent", "present", "pythonw-itself", "oserror"])
def test_pythonw_beside_names_an_absolute_file_or_nothing(tmp_path, monkeypatch, case):
    folder = tmp_path / "Scripts"
    folder.mkdir()
    python, pythonw = folder / "python.exe", folder / "pythonw.exe"
    python.write_bytes(b"MZ")
    if case in ("relative", "present", "pythonw-itself", "oserror"):
        pythonw.write_bytes(b"MZ")
    monkeypatch.chdir(folder)  # a relative name must not find the file here
    executable = {"none": None, "empty": "", "relative": "python.exe", "absent": str(python),
                  "present": str(python), "pythonw-itself": str(pythonw), "oserror": str(python)}[case]
    monkeypatch.setattr(sys, "executable", executable)
    if case == "oserror":
        def denied(self):
            raise PermissionError(13, "denied")

        monkeypatch.setattr(Path, "is_file", denied)
    expected = pythonw if case in ("present", "pythonw-itself") else None
    assert notify_desktop.pythonw_beside() == expected


def test_helper_env_names_the_senders_home(tmp_path):
    env = notify_desktop.helper_env(tmp_path / "ledger", {"PATH": "p", "SELF_LEARN_HOME": "elsewhere"})
    assert env == {"PATH": "p", "SELF_LEARN_HOME": str(tmp_path / "ledger")}
    assert notify_desktop.helper_env("~/x", {})["SELF_LEARN_HOME"] == str(Path("~/x").expanduser())


@linux
def test_linux_send_keeps_the_companion_script(monkeypatch, tmp_path):
    """The Linux branch is the one it was: never the Windows helper."""
    calls = []
    monkeypatch.setattr(notify.worker, "_notifications_suppressed", lambda actual: False)
    monkeypatch.setattr(notify.shutil, "which", lambda name: "/shim/self-learn-notify")
    monkeypatch.setattr(notify.subprocess, "Popen", lambda argv, **kwargs: calls.append(argv))

    def no_windows(home, line):
        raise AssertionError("the Windows helper ran on Linux")

    monkeypatch.setattr(notify, "_send_windows", no_windows)
    notify.send(tmp_path, "routine", "log in", ["run-1"], kind=notify.POPUP_KIND)
    assert calls == [["/shim/self-learn-notify", "--line", "log in", "--page", "/inbox"]]


# --- Windows -------------------------------------------------------------


def _extra_installed() -> bool:
    try:
        return importlib.util.find_spec("winrt.windows.ui.notifications") is not None
    except ModuleNotFoundError:
        return False


def _mode() -> str:
    """What the CI step says, or, in a plain local run, what is installed."""
    mode = os.environ.get(EXTRA_VAR)
    if mode is None:
        return "present" if _extra_installed() else "absent"
    assert mode in ("present", "absent"), f"{EXTRA_VAR} is {mode!r}"
    return mode


#: Tests that show a real toast, write the registry or read Action Center run
#: on the CI runner only, or where a person opted in.
LIVE = os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get(LIVE_VAR) == "1"
_NOT_LIVE = (f"shows a real toast and writes this user's registry: runs on the CI runner, "
             f"or set {LIVE_VAR}=1")
live_toast = pytest.mark.skipif(_extra_installed() and not LIVE, reason=_NOT_LIVE)
live_only = pytest.mark.skipif(not LIVE, reason=_NOT_LIVE)


@pytest.fixture
def own_toasts():
    """The (title, body) pairs a live test shows; afterwards only those
    toasts are removed from the history, by tag and group, and the app id
    key is removed when this test created it."""
    shown: list[tuple[str, str]] = []
    key_existed = None
    if os.name == "nt":
        import winreg

        try:
            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CURRENT_USER, notify_desktop.AUMID_KEY))
            key_existed = True
        except FileNotFoundError:
            key_existed = False
    yield shown
    if os.name != "nt":
        return
    if _extra_installed():
        from winrt.windows.ui.notifications import ToastNotificationManager

        history = ToastNotificationManager.history
        for title, body in shown:
            tag = notify_desktop.toast_tag(notify_desktop.clean_text(title, notify_desktop.TITLE_LIMIT),
                                           notify_desktop.clean_text(body, notify_desktop.BODY_LIMIT))
            try:
                history.remove(tag, notify_desktop.GROUP, notify_desktop.AUMID)
            except OSError:
                pass
    if key_existed is False:
        import winreg

        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, notify_desktop.AUMID_KEY)
        except FileNotFoundError:
            pass


def _child_env(home: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["SELF_LEARN_HOME"] = str(home)
    env["XDG_CACHE_HOME"] = os.environ["XDG_CACHE_HOME"]
    return env


def _subsystem(path: Path) -> int:
    data = path.read_bytes()
    offset = struct.unpack_from("<I", data, 0x3C)[0]
    assert data[offset:offset + 4] == b"PE\0\0"
    return struct.unpack_from("<H", data, offset + 4 + 20 + 68)[0]


def _sender(monkeypatch):
    monkeypatch.setattr(notify.worker, "_notifications_suppressed", lambda actual: False)
    logged: list[str] = []
    monkeypatch.setattr(notify.worker, "log", logged.append)
    return logged


@windows
@pytest.mark.skipif(EXTRA_VAR not in os.environ, reason=f"{EXTRA_VAR} is set by the CI step only")
def test_windows_extra_matches_the_step():
    assert _extra_installed() is (_mode() == "present")


@windows
def test_windows_sender_passes_the_helper_its_arguments_as_a_list(scratch, monkeypatch):
    calls = []
    logged = _sender(monkeypatch)
    monkeypatch.setattr(procs, "spawn_detached",
                        lambda argv, **kwargs: calls.append((argv, kwargs)) or SimpleNamespace(pid=4321))
    watched = []
    monkeypatch.setattr(notify_desktop, "open_for_watch", lambda pid: watched.append(pid))
    line = HOSTILE["leading-dashes"]
    started = time.monotonic()
    notify.send(scratch, "routine", line, ["run-1"], kind=notify.POPUP_KIND)
    monkeypatch.setenv("SELF_LEARN_UI_PORT", "8123")
    notify.send(scratch, "routine", "log in", ["run-1"], kind=notify.POPUP_KIND)
    notify.send(scratch, "routine", "quiet", ["run-1"], kind="silent")
    assert time.monotonic() - started < 2
    launcher = str(Path(sys.executable).with_name("pythonw.exe"))
    assert [argv for argv, _ in calls] == [
        [launcher, "-I", "-m", "self_learn.notify_desktop", "--title", "self-learn",
         "--body", line, "--open", UI],
        [launcher, "-I", "-m", "self_learn.notify_desktop", "--title", "self-learn",
         "--body", "log in", "--open", "http://127.0.0.1:8123/inbox"],
    ]
    for _, kwargs in calls:
        assert set(kwargs) == {"env"}
        assert kwargs["env"]["SELF_LEARN_HOME"] == str(scratch)
    assert watched == [4321, 4321] and logged == []


@windows
@pytest.mark.parametrize("where", ["launcher", "spawn-oserror", "spawn-other", "watch"])
def test_windows_sender_never_raises_into_its_caller(scratch, monkeypatch, where):
    logged = _sender(monkeypatch)
    failure = {"launcher": TypeError("expected str"), "spawn-oserror": OSError(5, "denied"),
               "spawn-other": RuntimeError("anything"), "watch": OSError(6, "bad handle")}[where]

    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(procs, "spawn_detached", lambda argv, **kwargs: SimpleNamespace(pid=4321))
    monkeypatch.setattr(notify_desktop, "open_for_watch", lambda pid: None)
    target = {"launcher": (notify_desktop, "pythonw_beside"), "spawn-oserror": (procs, "spawn_detached"),
              "spawn-other": (procs, "spawn_detached"), "watch": (notify_desktop, "open_for_watch")}[where]
    monkeypatch.setattr(*target, fail)
    notify.send(scratch, "routine", "log in", ["run-1"], kind=notify.POPUP_KIND)
    assert logged == [f"notify: the Windows notification helper failed ({type(failure).__name__})"]


@windows
def test_windows_helper_failing_before_its_code_is_logged_by_the_sender(scratch, monkeypatch):
    """A helper that cannot even import (as under `-I` in a `pip install
    --user` layout) leaves one line on the sender's side, with its status.
    The real detached launch; no toast can appear."""
    logged = _sender(monkeypatch)
    monkeypatch.setattr(notify_desktop, "MODULE", "self_learn.no_such_module_here")
    started = time.monotonic()
    notify.send(scratch, "routine", "log in", ["run-1"], kind=notify.POPUP_KIND)
    assert time.monotonic() - started < 2  # send returned without waiting for the helper
    deadline = time.monotonic() + 20
    while not logged and time.monotonic() < deadline:
        time.sleep(0.1)
    assert logged == ["notify: the Windows notification helper exited 1"]


@windows
def test_windows_sender_returns_before_the_helper_ends(scratch, monkeypatch):
    """`send` returns while its (real, detached) helper still runs; the
    sender's watcher logs the helper's status once it ends."""
    logged = _sender(monkeypatch)
    launcher = notify_desktop.pythonw_beside()
    assert launcher is not None
    slow = [str(launcher), "-I", "-c", "import sys, time; time.sleep(3); sys.exit(3)"]
    monkeypatch.setattr(notify_desktop, "helper_argv", lambda *args, **kwargs: slow)
    started = time.monotonic()
    notify.send(scratch, "routine", "log in", ["run-1"], kind=notify.POPUP_KIND)
    assert time.monotonic() - started < 1.5
    assert logged == []
    deadline = time.monotonic() + 20
    while not logged and time.monotonic() < deadline:
        time.sleep(0.1)
    assert logged == ["notify: the Windows notification helper exited 3"]
    assert time.monotonic() - started >= 2.5


@windows
def test_windows_launcher_is_a_gui_program():
    launcher = notify_desktop.pythonw_beside()
    assert launcher is not None and launcher.name.lower() == "pythonw.exe"
    assert _subsystem(launcher) == 2  # IMAGE_SUBSYSTEM_WINDOWS_GUI: no console
    assert _subsystem(Path(sys.executable)) == 3  # the control: python.exe is a console program


@windows
@live_toast
@pytest.mark.parametrize("program", ["pythonw.exe", "python.exe"])
def test_windows_helper_exits_quietly_within_the_bound(scratch, own_toasts, program):
    """python.exe makes any print or traceback visible; pythonw.exe is the
    launcher the sender uses."""
    launcher = str(Path(sys.executable).with_name(program))
    body = f"the test is held ({program})"
    own_toasts.append(("self-learn", body))
    argv = notify_desktop.helper_argv(launcher, title="self-learn", body=body, url=UI)
    started = time.monotonic()
    result = subprocess.run(argv, capture_output=True, timeout=notify_desktop.CALLER_TIMEOUT_SECONDS,
                            env=_child_env(scratch), stdin=subprocess.DEVNULL)
    elapsed = time.monotonic() - started
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")
    assert elapsed < notify_desktop.DEADLINE_SECONDS + 2
    (line,) = _log_lines()
    if _mode() == "absent":
        assert line.endswith("notify: skipped: the desktop extra is not installed")
    else:
        assert line.endswith("notify: shown") or "notify: skipped: " in line
        assert "not installed" not in line
    print(f"{program}: {elapsed:.2f} s, {line}")


def _hostile_values() -> list[str]:
    return [HOSTILE[name] for name in sorted(HOSTILE)] + ["z" * 40000, "nul \x00 and escape \x1b inside"]


@windows
def test_windows_hostile_text_crosses_the_command_line_verbatim(scratch):
    """Through the production facade, `list2cmdline` and the child's own
    command-line parsing, the cleaned values arrive as sent."""
    echo = [sys.executable, "-I", "-c", "import sys, json; sys.stdout.write(json.dumps(sys.argv[1:]))"]
    for value in _hostile_values():
        argv = notify_desktop.helper_argv(sys.executable, title=value, body=value, url=UI)
        expected = ["--title", notify_desktop.clean_text(value, notify_desktop.TITLE_LIMIT),
                    "--body", notify_desktop.clean_text(value, notify_desktop.BODY_LIMIT), "--open", UI]
        assert argv[4:] == expected
        seen = procs.run_bounded(echo + argv[4:], timeout=30, env=_child_env(scratch))
        assert json.loads(seen.stdout) == expected


@windows
@live_toast
def test_windows_real_helper_takes_hostile_text_as_data(scratch, own_toasts):
    """The real helper process takes the same values as data: it shows or
    skips, it never refuses or fails."""
    values = _hostile_values()
    for value in values:
        own_toasts.append((value, value))
        argv = notify_desktop.helper_argv(sys.executable, title=value, body=value, url=UI)
        assert procs.run_bounded(argv, timeout=notify_desktop.CALLER_TIMEOUT_SECONDS,
                                 env=_child_env(scratch)).returncode == 0
    lines = _log_lines()
    assert len(lines) == len(values)
    assert not [line for line in lines if "refused" in line or "failed" in line]


@windows
def test_windows_refused_open_exits_2_and_logs(scratch):
    argv = [sys.executable, "-I", "-m", "self_learn.notify_desktop", "--title", "t",
            "--body", "b", "--open", "file:///C:/Windows/System32/calc.exe"]
    result = subprocess.run(argv, capture_output=True, timeout=notify_desktop.CALLER_TIMEOUT_SECONDS,
                            env=_child_env(scratch), stdin=subprocess.DEVNULL)
    assert (result.returncode, result.stdout, result.stderr) == (notify_desktop.EXIT_REFUSED, b"", b"")
    (line,) = _log_lines()
    assert "notify: refused: --open is not an http or https URL" in line


@windows
@pytest.mark.skipif(not _extra_installed(), reason="desktop extra not installed")
@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_windows_toast_document_loads_in_winrt(name):
    from winrt.windows.data.xml.dom import XmlDocument
    from winrt.windows.ui.notifications import ToastNotification

    text = notify_desktop.clean_text(HOSTILE[name], notify_desktop.BODY_LIMIT)
    document = XmlDocument()
    document.load_xml(notify_desktop.toast_xml(text, text, UI))
    texts = document.get_elements_by_tag_name("text")
    assert [node.inner_text for node in texts] == [text, text]
    ToastNotification(document)


@windows
@pytest.mark.skipif(not _extra_installed(), reason="desktop extra not installed")
@live_only
def test_windows_shown_toast_stays_in_action_center(scratch, own_toasts):
    """After the helper has exited, its toast is in this user's notification
    history under the registered identity, tagged and grouped, carrying the
    protocol launch (whether a person can see and click it is the tester
    checklist's). Only this toast is removed afterwards."""
    from winrt.windows.ui.notifications import ToastNotificationManager

    marker = f"history check {os.getpid()} {time.time_ns()}"
    own_toasts.append(("self-learn", marker))
    argv = notify_desktop.helper_argv(sys.executable, title="self-learn", body=marker, url=UI)
    result = subprocess.run(argv, capture_output=True, timeout=notify_desktop.CALLER_TIMEOUT_SECONDS,
                            env=_child_env(scratch), stdin=subprocess.DEVNULL)
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")
    (line,) = _log_lines()
    assert line.endswith("notify: shown")
    tag = notify_desktop.toast_tag("self-learn", marker)
    found = []
    deadline = time.monotonic() + 5
    while not found and time.monotonic() < deadline:
        found = [toast for toast in ToastNotificationManager.history.get_history(notify_desktop.AUMID)
                 if toast.tag == tag]
        time.sleep(0.2)
    assert found, "the toast is not in the notification history"
    assert found[0].group == notify_desktop.GROUP
    root = fromstring(found[0].content.get_xml())
    assert root.get("activationType") == "protocol" and root.get("launch") == UI
    # The removal the cleanup uses takes this toast, and only by its own tag and group.
    ToastNotificationManager.history.remove(tag, notify_desktop.GROUP, notify_desktop.AUMID)
    assert not [toast for toast in ToastNotificationManager.history.get_history(notify_desktop.AUMID)
                if toast.tag == tag]
