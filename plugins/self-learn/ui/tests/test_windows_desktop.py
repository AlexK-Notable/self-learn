"""The UI opener and the tray icon on Windows (S-195).

``self_learn_ui.open_windows`` (``self-learn-open``) and
``self_learn_ui.tray_windows`` (``self-learn-trayicon``) port the Linux
``scripts/self-learn-ui-open`` and ``scripts/self-learn-tray``.

What runs where:

- Everywhere: the opener's argument rules, URL shape, readiness wait (with a
  fake clock), ``/navigate`` against a real local HTTP server, the browser
  order, the server start decision; the tray's pure steps (``--pure``, the
  same JSON as the Linux tray) driven by a stand-in CLI and a stand-in opener
  that run as real child processes, with the service manager replaced in
  process; the icons; the entry point names; the idle window tied to the
  Linux unit.
- Linux only: importing the UI package and running its CLI never loads
  either new module, pystray or Pillow; both programs refuse to run.
- Windows only (GitHub's ``windows-latest`` runner, the ``windows-canary``
  job, with this package's ``desktop`` extra): the installed GUI programs,
  the real task names, the opener end to end (a real detached
  ``self-learn-ui.exe serve`` that outlives it, a stand-in browser that
  records its argv), the Windows registry lookup, finding and bringing
  forward a real window, the tray's single-instance mutex, the real CLI's
  refusal shown as "broken", a real notification-area icon made and removed
  and clicked, and the console window a GUI process's child gets.

**Stand-ins.** The ``attention`` capability is switched off on Windows, so
the real CLI refuses ``attention --json`` there; the tray tests run a
stand-in CLI (``SELF_LEARN_UI_CLI_BIN``), and one test shows the real
refusal. The browser and the opener the tray starts are stand-ins that
record their argv. No test makes a model call.

**No token in failure output.** A token read in a test is held in
``_Secret`` (fixed ``repr``) and compared as booleans.
"""

from __future__ import annotations

import contextlib
import hashlib
import http.server
import json
import os
import re
import socket
import struct
import subprocess
import sys
import textwrap
import threading
import time
import uuid
from pathlib import Path

import pytest

from self_learn.primitives import supervisor
from self_learn_ui import open_windows, tray_windows
from self_learn_ui.open_windows import Ops, Request, UsageError

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop contract")
linux = pytest.mark.skipif(sys.platform == "win32", reason="Linux desktop contract")

_UI_ROOT = Path(__file__).resolve().parents[1]
_PLUGIN = _UI_ROOT.parent
_REPO = _PLUGIN.parent.parent
_SCRIPTS = Path(sys.executable).parent


class _Secret(str):
    def __repr__(self) -> str:
        return "<token>"


def _keep(folder: Path, name: str, *texts: str | bytes | None) -> Path:
    path = folder / name
    with path.open("w", encoding="utf-8") as fh:
        for text in texts:
            if isinstance(text, bytes):
                text = text.decode("utf-8", "replace")
            fh.write((text or "") + "\n")
    return path


def _wait(cond, secs: float = 15.0, step: float = 0.05) -> bool:
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return bool(cond())


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


# =================================================================== opener


@pytest.mark.parametrize(("argv", "want"), [
    ([], Request()),
    (["--page", "/inbox"], Request(page="/inbox")),
    (["--page", "inbox/att-0001"], Request(page="/inbox/att-0001")),
    (["--page", "/overseer-report/2026-10-25/"], Request(page="/overseer-report/2026-10-25/")),
    (["--record", "lrn-abcdef01"], Request(record="lrn-abcdef01")),
    (["--record", "a", "--record", "b", "--print-paths"], Request(record="b", print_paths=True)),
])
def test_opener_accepts_the_linux_arguments(argv, want):
    """The Linux script's arguments: a missing slash is added, the last of a
    repeated option wins. Break: drop the slash fix -> red."""
    assert open_windows.parse_args(argv) == want


@pytest.mark.parametrize(("argv", "message"), [
    (["--page"], "--page requires a value"),
    (["--record"], "--record requires a value"),
    (["--page", "/settings"], "--page takes an /inbox or /overseer-report path, got: /settings"),
    (["--page", "/inbox/../settings"], "--page takes an /inbox or /overseer-report path"),
    (["--page", "/inbox/a b"], "--page takes an /inbox or /overseer-report path"),
    (["--page", "/inbox\n"], "--page takes an /inbox or /overseer-report path"),
    (["--record", "lrn x"], "--record takes a record id"),
    (["--record", "../x"], "--record takes a record id"),
    (["--record", "a?token=x"], "--record takes a record id"),
    (["--bogus"], "unknown argument: --bogus"),
])
def test_opener_refuses_what_the_linux_script_refuses(argv, message):
    """Only /inbox and /overseer-report pages, a record id's alphabet, no
    ``..``, no unknown argument. Break: accept any page -> red."""
    with pytest.raises(UsageError) as caught:
        open_windows.parse_args(argv)
    assert str(caught.value).startswith(message)


def test_opener_url_shape_is_the_linux_one():
    assert open_windows.page_url("7357", Request(page="/inbox"), "T") == "http://127.0.0.1:7357/inbox?token=T"
    assert open_windows.page_url("9", Request(record="lrn-1"), "") == "http://127.0.0.1:9/record/lrn-1"
    assert open_windows.page_url("9", Request(page="/inbox", record="lrn-1"), "") == "http://127.0.0.1:9/inbox"
    assert open_windows.page_url("9", Request(), "T") == "http://127.0.0.1:9/?token=T"


@pytest.mark.parametrize(("value", "want"), [
    (r"C:\Program Files\Edge\msedge.exe", [r"C:\Program Files\Edge\msedge.exe"]),
    ('["C:/py/python.exe", "C:/t/browser.py"]', ["C:/py/python.exe", "C:/t/browser.py"]),
])
def test_program_override_is_one_path_or_a_json_array(value, want):
    """Never shell-split. Break: split on spaces -> red."""
    assert open_windows.program_override(value, "X") == want


@pytest.mark.parametrize("value", ["C:/t/open.cmd", "C:/t/OPEN.BAT. ", '["C:/t/a.cmd"]', "[1]", "[]", "[not json"])
def test_program_override_refuses_shims_and_malformed_arrays(value):
    with pytest.raises(ValueError):
        open_windows.program_override(value, "X")


class _FakeOps(Ops):
    """The sequence's system calls, scripted."""

    def __init__(self, tmp: Path, *, up=False, started=True, tokens=(), ports=(), navigate=None,
                 window=None, focus_ok=True, launch_ok=True):
        self.tmp = tmp
        self.now = 0.0
        self.up, self.started = up, started
        self.tokens = list(tokens)      # successive token reads; the last one repeats
        self.ports = list(ports)        # successive connect results; the last one repeats
        self.navigate_status = navigate
        self.window, self.focus_ok, self.launch_ok = window, focus_ok, launch_ok
        self.calls: list = []

    def clock(self):  # type: ignore[override]
        return self.now

    def sleep(self, secs):  # type: ignore[override]
        self.now += secs

    def port(self):
        return "7357"

    def token_path(self):
        return self.tmp / "ui-token"

    def read_token(self, path):
        value = self.tokens.pop(0) if len(self.tokens) > 1 else (self.tokens[0] if self.tokens else "")
        self.calls.append(("read", value))
        return value

    def port_open(self, port):
        value = self.ports.pop(0) if len(self.ports) > 1 else (self.ports[0] if self.ports else False)
        self.calls.append(("connect", value))
        self.now += 0.01
        return value

    def ensure_server(self, port):
        self.calls.append(("ensure",))
        return self.up, self.started

    def navigate(self, port, token, page):
        self.calls.append(("navigate", page))
        return self.navigate_status

    def find_window(self):
        self.calls.append(("find",))
        return self.window

    def focus(self, window):
        self.calls.append(("focus", window))
        return self.focus_ok

    def launch(self, url):
        self.calls.append(("launch", url))
        return self.launch_ok


def _verbs(ops: _FakeOps) -> list[str]:
    return [c[0] for c in ops.calls]


def test_readiness_cold_start_waits_for_a_fresh_token_then_a_connect(tmp_path):
    """Cold start: the snapshot token, then the same token twice, then a new
    one; connects refused twice more; then ready. The URL carries the NEW
    token. Break: read the token before the wait -> red (old token)."""
    ops = _FakeOps(tmp_path, tokens=["old", "old", "old", "new"], ports=[False, False, False, False, True])
    assert open_windows.run(Request(), ops) == 0
    assert ops.calls[-1] == ("launch", "http://127.0.0.1:7357/?token=new")
    assert ops.now < open_windows.READY_BUDGET_SECS
    assert ("connect", True) in ops.calls


def test_readiness_unchanged_token_with_a_connect_counts(tmp_path):
    """The double-click case: the token never changes but the port answers."""
    ops = _FakeOps(tmp_path, tokens=["same"], ports=[False, True])
    assert open_windows.wait_ready(ops, tmp_path / "t", "same", "7357") == "connected"
    assert ops.now < 1.0


def test_readiness_times_out_on_one_budget_and_still_opens(tmp_path):
    """Neither a fresh token nor a connect: the wait ends at the 5 s budget
    and the URL opens with whatever token is readable (the 403 page then
    names the opener). Break: no budget -> the fake clock never stops (red
    by the test's own bound); a doubled budget -> red."""
    ops = _FakeOps(tmp_path, tokens=["stale"], ports=[False])
    assert open_windows.wait_ready(ops, tmp_path / "t", "stale", "7357") == "timeout"
    assert 5.0 <= ops.now < 5.5, "the Linux budget: 50 steps of 0.1 s"
    ops = _FakeOps(tmp_path, tokens=["stale"], ports=[False])
    assert open_windows.run(Request(page="/inbox"), ops) == 0
    assert ops.calls[-1] == ("launch", "http://127.0.0.1:7357/inbox?token=stale")


def test_readiness_wait_is_skipped_when_the_server_was_up_or_did_not_start(tmp_path):
    for up, started in ((True, False), (False, False)):
        ops = _FakeOps(tmp_path, up=up, started=started, tokens=["t"], ports=[False])
        open_windows.run(Request(), ops)
        assert "connect" not in _verbs(ops), (up, started)


def test_navigate_204_shows_the_page_in_the_open_window(tmp_path):
    """204: no new window; the open window is brought forward."""
    ops = _FakeOps(tmp_path, up=True, tokens=["t"], navigate=204, window=42)
    assert open_windows.run(Request(page="/inbox"), ops) == 0
    assert _verbs(ops)[-3:] == ["navigate", "find", "focus"] and "launch" not in _verbs(ops)


@pytest.mark.parametrize("status", [409, 403, 500, None])
def test_navigate_anything_else_opens_a_fresh_window(tmp_path, status):
    """409 (no page connected), any other answer, or no answer: the tokened
    URL opens as for a fresh window. Break: treat 409 as done -> red."""
    ops = _FakeOps(tmp_path, up=True, tokens=["t"], navigate=status, window=42)
    open_windows.run(Request(page="/inbox/att-1"), ops)
    assert ops.calls[-1] == ("launch", "http://127.0.0.1:7357/inbox/att-1?token=t")


def test_without_a_page_an_open_window_is_brought_forward_and_nothing_opens(tmp_path):
    ops = _FakeOps(tmp_path, up=True, tokens=["t"], window=7)
    open_windows.run(Request(record="lrn-1"), ops)
    assert _verbs(ops)[-2:] == ["find", "focus"] and "launch" not in _verbs(ops)
    ops = _FakeOps(tmp_path, up=True, tokens=["t"], window=None)
    open_windows.run(Request(record="lrn-1"), ops)
    assert ops.calls[-1] == ("launch", "http://127.0.0.1:7357/record/lrn-1?token=t")


def test_without_a_token_navigate_is_not_tried(tmp_path):
    ops = _FakeOps(tmp_path, up=True, tokens=[""], navigate=204)
    open_windows.run(Request(page="/inbox"), ops)
    assert "navigate" not in _verbs(ops) and ops.calls[-1] == ("launch", "http://127.0.0.1:7357/inbox")


def test_navigate_204_without_a_window_opens_one(tmp_path):
    """204 says some page took the navigation; when no UI window can be found
    (a background tab, another browser), the URL opens as for a fresh window
    so the person sees it. Break: return after a 204 whatever was found -> red."""
    ops = _FakeOps(tmp_path, up=True, tokens=["t"], navigate=204, window=None)
    assert open_windows.run(Request(page="/inbox"), ops) == 0
    assert _verbs(ops)[-3:] == ["navigate", "find", "launch"]
    assert ops.calls[-1] == ("launch", "http://127.0.0.1:7357/inbox?token=t")


class _EnvPortOps(_FakeOps):
    port = Ops.port  # the real port rule, reading SELF_LEARN_UI_PORT


@pytest.mark.parametrize("value", ["0", "65536", "7357@evil.example", "evil.example:80", "abc", " 7357",
                                   "7357 ", "٣٤", "-1", "+80", ""])
def test_a_port_setting_that_is_not_a_port_is_refused_before_any_token_is_read(tmp_path, monkeypatch, value):
    """``SELF_LEARN_UI_PORT`` must be ASCII digits from 1 to 65535 before a
    token is read or a URL built (text in it could become the URL's host and
    carry the token elsewhere). An empty value is the default, 7357. Positive
    control: a real port opens with it. Break: use the raw setting -> red."""
    monkeypatch.setenv(open_windows.PORT_ENV, value)
    ops = _EnvPortOps(tmp_path, up=True, tokens=["t"])
    rc = open_windows.run(Request(), ops)
    if value == "":
        assert ops.calls[-1] == ("launch", "http://127.0.0.1:7357/?token=t")
        return
    assert rc == open_windows.USAGE_EXIT
    assert ops.calls == [], "nothing was read, asked or opened"
    monkeypatch.setenv(open_windows.PORT_ENV, "8080")
    ops = _EnvPortOps(tmp_path, up=True, tokens=["t"])
    assert open_windows.run(Request(), ops) == 0
    assert ops.calls[-1] == ("launch", "http://127.0.0.1:8080/?token=t")


class _LockOps(_FakeOps):
    def __init__(self, *a, held=True, **kw):
        super().__init__(*a, **kw)
        self.held = held

    @contextlib.contextmanager
    def startup_lock(self, port):
        self.calls.append(("lock",))
        try:
            yield self.held
        finally:
            self.calls.append(("unlock",))


def test_one_opener_decides_and_starts_at_a_time(tmp_path):
    """The snapshot, the "is the server up" decision, the start and the
    readiness wait all happen while the startup lock is held; the token used
    is read after. An opener that could not get the lock in time starts
    nothing and opens what answers. Break: decide without the lock -> red."""
    ops = _LockOps(tmp_path, up=False, started=True, tokens=["old", "new"], ports=[True])
    open_windows.run(Request(), ops)
    verbs = _verbs(ops)
    assert verbs[0] == "lock" and verbs.index("unlock") > verbs.index("ensure") > verbs.index("read")
    assert verbs.index("unlock") > max(i for i, v in enumerate(verbs) if v == "connect")
    assert ops.calls[-1] == ("launch", "http://127.0.0.1:7357/?token=new")
    ops = _LockOps(tmp_path, held=False, up=False, started=True, tokens=["t"], ports=[True])
    open_windows.run(Request(), ops)
    assert "ensure" not in _verbs(ops), "an opener without the lock starts nothing"
    assert ops.calls[-1] == ("launch", "http://127.0.0.1:7357/?token=t")


class _NavigateServer:
    """A real loopback HTTP server answering ``/navigate`` with a set status."""

    def __init__(self, status: int):
        self.seen: list[dict] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                outer.seen.append({"path": self.path, "cookie": self.headers.get("Cookie"),
                                   "hx": self.headers.get("HX-Request"), "host": self.headers.get("Host"),
                                   "body": body})
                self.send_response(status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = str(self.httpd.server_address[1])
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.mark.parametrize("status", [204, 409, 500])
def test_navigate_posts_what_the_middleware_requires_without_a_proxy(monkeypatch, status):
    """Against a real local server, with a proxy configured that does not
    exist: the request goes direct, with the cookie, ``HX-Request: true`` and
    the page as form data, and the status comes back. Break: send it through
    ``urllib``'s default opener (which honours the proxy) -> None -> red."""
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    server = _NavigateServer(status)
    try:
        got = Ops().navigate(server.port, "tok", "/inbox/att-1")
    finally:
        server.close()
    assert got == status
    assert server.seen == [{"path": "/navigate", "cookie": "slu_token=tok", "hx": "true",
                            "host": f"127.0.0.1:{server.port}", "body": "path=%2Finbox%2Fatt-1"}]


def test_navigate_to_a_closed_port_is_no_answer():
    assert Ops().navigate(str(_free_port()), "tok", "/inbox") is None


class _RawServer:
    """A loopback listener that answers each connection with *reply(request
    bytes)* (sent in *chunks* with *gap* seconds between them) and records
    what it received."""

    def __init__(self, reply, gap: float = 0.0, chunk: int = 0):
        self.seen: list[bytes] = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.port = str(self.sock.getsockname()[1])
        self.reply, self.gap, self.chunk = reply, gap, chunk
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                continue
            with conn:
                conn.settimeout(2)
                data = b""
                try:
                    while b"\r\n\r\n" not in data:
                        part = conn.recv(4096)
                        if not part:
                            break
                        data += part
                    head, _, body = data.partition(b"\r\n\r\n")
                    want = re.search(rb"Content-Length: (\d+)", head)
                    while want and len(body) < int(want.group(1)):
                        body += conn.recv(4096)
                    self.seen.append(head + b"\r\n\r\n" + body)
                    answer = self.reply(data)
                    step = self.chunk or len(answer) or 1
                    for i in range(0, len(answer), step):
                        if self.stop.is_set():
                            break
                        conn.sendall(answer[i:i + step])
                        if self.gap:
                            time.sleep(self.gap)
                except OSError:
                    pass

    def close(self):
        self.stop.set()
        self.thread.join(5)
        self.sock.close()


def test_navigate_never_follows_a_redirect(capsys):
    """A listener on the UI port that answers 302 towards another listener:
    the opener's one request is all that is sent; the second listener never
    receives anything (so never the cookie); a 3xx is not a navigation.
    Positive control: the second listener answers a request sent to it.
    Break: navigate through ``urllib``'s default opener -> red."""
    target = _RawServer(lambda req: b"HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n")
    for status in (301, 302, 303, 307, 308):
        bouncer = _RawServer(lambda req, s=status: (
            f"HTTP/1.1 {s} Moved\r\nLocation: http://127.0.0.1:{target.port}/navigate\r\n"
            "Content-Length: 0\r\n\r\n").encode())
        try:
            got = Ops().navigate(bouncer.port, "tok", "/inbox")
        finally:
            bouncer.close()
        assert got == status
        assert len(bouncer.seen) == 1 and b"slu_token=tok" in bouncer.seen[0]
        assert target.seen == [], f"{status}: the redirect was followed"
    try:
        assert Ops().navigate(target.port, "tok", "/inbox") == 204, "positive control"
        assert len(target.seen) == 1
    finally:
        target.close()
    assert "tok" not in capsys.readouterr().err


@pytest.mark.parametrize("reply", [
    lambda req: b"HTTP/1.1 2O4 " + req.split(b"\r\n\r\n")[0].replace(b"\r\n", b" ") + b"\r\n\r\n",
    lambda req: b"SSH-2.0-OpenSSH_9.6 " + req[:200].replace(b"\r\n", b" ") + b"\r\n",
    lambda req: b"HTTP/1.1 204" + b"x" * 5000,
    lambda req: b"",
], ids=["bad-status-echoing-the-cookie", "not-http", "no-line-end", "closed"])
def test_navigate_a_malformed_answer_is_no_answer_and_nothing_of_it_is_shown(capsys, reply):
    """A listener that sends no valid status line (here one echoing the
    request, cookie included): no exception, no navigation, and nothing it
    sent reaches the opener's output. Break: log an answer that does not
    parse -> red."""
    server = _RawServer(reply)
    try:
        assert Ops().navigate(server.port, "cookie-secret-value", "/inbox") is None
    finally:
        server.close()
    err = capsys.readouterr().err
    assert len(server.seen) == 1, "positive control: the request was made"
    assert "cookie-secret-value" not in err and "OpenSSH" not in err


def test_navigate_has_one_deadline_for_the_connect_and_the_answer():
    """A listener that sends its answer one byte every 0.3 s never lets a
    single read time out; the opener still gives up at its one 2 s deadline.
    Break: a fresh 2 s timeout for each read -> the call runs on -> red."""
    server = _RawServer(lambda req: b"HTTP/1.1 204 No Content\r\n" + b"X" * 600, gap=0.3, chunk=1)
    result: list = []
    started = time.monotonic()
    worker = threading.Thread(target=lambda: result.append(Ops().navigate(server.port, "tok", "/inbox")),
                              daemon=True)
    worker.start()
    worker.join(open_windows.NAVIGATE_TIMEOUT_SECS + 3)
    took = time.monotonic() - started
    server.close()
    assert result == [None], f"no answer within the deadline (took {took:.1f} s)"
    assert took < open_windows.NAVIGATE_TIMEOUT_SECS + 1.0


def test_port_probe_is_bounded_and_true_only_for_a_listener():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        assert Ops().port_open(str(listener.getsockname()[1]))
    started = time.monotonic()
    assert not Ops().port_open(str(_free_port()))
    assert not Ops().port_open("not-a-port")
    assert time.monotonic() - started < 2 * open_windows.PROBE_TIMEOUT_SECS + 1.0


def _exe(folder: Path, name: str) -> str:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ stand-in")
    return str(path)


def test_browser_order_override_then_default_then_edge_then_chrome(tmp_path):
    """``SELF_LEARN_UI_BROWSER`` first; then Edge and Chrome by App Paths
    (current user first) and install folders, the default browser's first.
    A registry value that is not an existing absolute ``.exe`` is skipped,
    and so is a bare name. Break: ignore the default browser -> red."""
    edge = _exe(tmp_path / "pf86" / r"Microsoft\Edge\Application".replace("\\", os.sep), "msedge.exe")
    chrome_user = _exe(tmp_path / "user", "chrome.exe")
    reg = {
        ("HKCU", open_windows.URL_CHOICE, "ProgId"): "ChromeHTML",
        ("HKCU", f"{open_windows.APP_PATHS}\\chrome.exe", None): f'"{chrome_user}"',
        ("HKLM", f"{open_windows.APP_PATHS}\\msedge.exe", None): "msedge.exe",  # bare: skipped
        ("HKCU", f"{open_windows.APP_PATHS}\\msedge.exe", None): str(tmp_path / "missing.exe"),
    }
    env = {"ProgramFiles(x86)": str(tmp_path / "pf86")}
    if os.sep == "/":
        # The fixed folder paths below use backslashes; on Linux, name the file there.
        env = {"ProgramFiles(x86)": str(tmp_path / "pf86")}
        Path(env["ProgramFiles(x86)"], r"Microsoft\Edge\Application\msedge.exe").write_bytes(b"MZ")
        edge = str(Path(env["ProgramFiles(x86)"], r"Microsoft\Edge\Application\msedge.exe"))

    def registry(hive, key, value):
        return reg.get((hive, key, value))

    got = open_windows.browser_candidates(env, registry, ["HKCU", "HKLM"])
    assert got == [[chrome_user], [edge]]
    reg[("HKCU", open_windows.URL_CHOICE, "ProgId")] = "FirefoxURL-308046B0AF4A39CB"
    assert open_windows.browser_candidates(env, registry, ["HKCU", "HKLM"]) == [[edge], [chrome_user]]
    override = {**env, open_windows.BROWSER_ENV: '["C:/py/python.exe", "C:/t/b.py"]'}
    assert open_windows.browser_candidates(override, registry, ["HKCU", "HKLM"])[0] == ["C:/py/python.exe", "C:/t/b.py"]
    assert open_windows.browser_candidates({}, lambda *a: None, ["HKCU"]) == []


class _ServerOps(open_windows.WindowsOps):
    def __init__(self, open_port: bool):
        super().__init__()
        self.open_port = open_port
        self.detached = 0

    def port_open(self, port):
        return self.open_port

    def start_detached(self, port="7357"):
        self.detached += 1
        return True


@pytest.mark.parametrize(("state", "port", "want", "started_task", "detached"), [
    ("running", False, (False, True), False, 0),
    ("stopped", False, (False, True), True, 0),
    ("failed", False, (False, True), True, 0),
    ("missing", False, (False, True), False, 1),
    ("unknown", False, (False, False), False, 0),
    ("stopped", True, (True, False), False, 0),
])
def test_server_start_goes_through_the_ui_task_when_one_is_registered(monkeypatch, state, port, want,
                                                                       started_task, detached):
    """A port that answers is a server that is up. A running (or queued) UI
    task that does not answer yet is waited for. A stopped or failed UI task
    is started through the supervisor facade; with no task the server is
    started detached; a task whose state cannot be read starts nothing.
    Breaks: never use the task -> red; a running task counts as up -> red;
    an unreadable state starts a server -> red."""
    from self_learn.primitives import _supervisor_tasks

    calls: list = []
    monkeypatch.setattr(_supervisor_tasks, "ui_name", lambda home: "\\self-learn\\ui-0123456789abcdef")
    monkeypatch.setattr(open_windows, "ensure_hidden_console", lambda: open_windows.HiddenConsole("already"))
    monkeypatch.setattr(supervisor, "status", lambda name, *, timeout: (
        calls.append(("status", name, timeout)), supervisor.ServiceStatus(state, state, None))[1])
    monkeypatch.setattr(supervisor, "start", lambda name, *, timeout: calls.append(("start", name, timeout)))
    ops = _ServerOps(port)
    assert ops.ensure_server("7357") == want
    assert (("start", "\\self-learn\\ui-0123456789abcdef", open_windows.TASK_START_TIMEOUT_SECS) in calls) is started_task
    assert ops.detached == detached
    if port:
        assert calls == [], "a server that answers is not asked about"


def test_a_refused_task_start_skips_the_wait(monkeypatch):
    from self_learn.primitives import _supervisor_tasks

    monkeypatch.setattr(_supervisor_tasks, "ui_name", lambda home: "\\self-learn\\ui-x")
    monkeypatch.setattr(open_windows, "ensure_hidden_console", lambda: open_windows.HiddenConsole("already"))
    monkeypatch.setattr(supervisor, "status", lambda name, *, timeout: supervisor.ServiceStatus("failed", "Ready", 70))

    def refuse(name, *, timeout):
        raise supervisor.SupervisorRefused("launcher ended", verb="/Run", name=name)

    monkeypatch.setattr(supervisor, "start", refuse)
    assert _ServerOps(False).ensure_server("7357") == (False, False)


def test_detached_start_runs_serve_with_the_units_idle_window_and_no_token(monkeypatch, tmp_path):
    """The detached server: ``self-learn-ui serve`` and nothing else on its
    command line, ``SELF_LEARN_UI_IDLE_EXIT_SECONDS`` set to the unit's
    value unless the environment names one. The browser alone gets the
    tokened URL. Break: drop the idle variable -> red."""
    from self_learn.primitives import procs
    from self_learn.primitives._detached import DetachedChild

    spawned: list = []
    monkeypatch.setattr(procs, "spawn_detached",
                        lambda argv, **kw: spawned.append((list(argv), kw)) or DetachedChild(pid=4242))
    monkeypatch.setattr(procs, "process_identity", lambda pid: procs.ProcessIdentity("C:/x/self-learn-ui.exe", 7))
    monkeypatch.setattr(open_windows.WindowsOps, "token_path", lambda self: tmp_path / "rt" / "ui-token")
    monkeypatch.delenv(open_windows.IDLE_ENV, raising=False)
    assert open_windows.WindowsOps().start_detached()
    argv, kw = spawned[-1]
    assert argv[1:] == ["serve"] and Path(argv[0]).stem == "self-learn-ui"
    assert kw["env"][open_windows.IDLE_ENV] == str(open_windows.UNIT_IDLE_EXIT_SECONDS)
    monkeypatch.setenv(open_windows.IDLE_ENV, "30")
    open_windows.WindowsOps().start_detached()
    assert spawned[-1][1]["env"][open_windows.IDLE_ENV] == "30"


def test_idle_window_matches_the_linux_unit():
    """The unit sets no idle variable, so the server's systemd default
    applies there; the opener's detached server gets that same value.
    Break: change ``UNIT_IDLE_EXIT_SECONDS`` -> red; a unit that sets the
    variable must be matched instead."""
    from self_learn_ui import env as ui_env
    from self_learn_ui import idle

    unit = (_REPO / "systemd" / "self-learn-ui.service").read_text(encoding="utf-8")
    explicit = re.findall(r"^Environment=SELF_LEARN_UI_IDLE_EXIT_SECONDS=(\d+)\s*$", unit, re.M)
    assert "ExecStart=" in unit and "serve" in unit, "positive control: this is the UI unit"
    expected = int(explicit[-1]) if explicit else idle.resolve_idle_window(
        ui_env.load_env({}), {"INVOCATION_ID": "unit"})
    assert expected > 0, "the unit's server ends itself when idle"
    assert open_windows.UNIT_IDLE_EXIT_SECONDS == expected


# ===================================================================== tray

_FAKE_CLI = textwrap.dedent('''\
    import json, os, sys, time
    args = sys.argv[1:]
    log = os.environ.get("FAKE_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(" ".join(args) + "\\n")
    console = os.environ.get("FAKE_CONSOLE_LOG")
    if console and os.name == "nt":
        import ctypes
        hwnd = ctypes.WinDLL("kernel32").GetConsoleWindow()
        visible = bool(hwnd) and bool(ctypes.WinDLL("user32").IsWindowVisible(hwnd))
        with open(console, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"window": bool(hwnd), "visible": visible}) + "\\n")
    if args[:2] == ["attention", "--json"]:
        if os.environ.get("FAKE_KILL"):
            import signal
            os.kill(os.getpid(), signal.SIGKILL)
        if os.environ.get("FAKE_SLEEP"):
            time.sleep(float(os.environ["FAKE_SLEEP"]))
        with open(os.environ["FAKE_JSON"], "rb") as fh:
            sys.stdout.buffer.write(fh.read())
        sys.exit(int(os.environ.get("FAKE_RC", "0")))
    if args[:2] == ["serve", "--restart"]:
        if os.environ.get("FAKE_RESTART_SLEEP"):
            time.sleep(float(os.environ["FAKE_RESTART_SLEEP"]))
        with open(os.environ["FAKE_RECEIPT"], "rb") as fh:
            sys.stdout.buffer.write(fh.read())
        sys.exit(int(os.environ.get("FAKE_RESTART_RC", "0")))
    if args[:2] == ["attention", "seen"]:
        if os.environ.get("FAKE_SEEN_RC"):
            sys.stderr.write("self-learn attention seen: the ledger is locked\\n")
        sys.exit(int(os.environ.get("FAKE_SEEN_RC", "0")))
    sys.exit(0)
''')

_FAKE_OPENER = textwrap.dedent('''\
    import os, sys, time
    log = os.environ["FAKE_LOG"]
    with open(log + ".opener", "a", encoding="utf-8") as fh:
        fh.write("\\n".join(["<argv>", *sys.argv[1:]]) + "\\n")
    if os.environ.get("FAKE_LAUNCH_SLEEP"):
        time.sleep(float(os.environ["FAKE_LAUNCH_SLEEP"]))
        with open(log + ".launch-done", "w", encoding="utf-8") as fh:
            fh.write("done\\n")
    hold = os.environ.get("FAKE_LAUNCH_HOLD")  # run until this file exists
    end = time.monotonic() + 120
    while hold and not os.path.exists(hold) and time.monotonic() < end:
        time.sleep(0.02)
''')


def _item(**over) -> dict:
    base = {
        "id": "att-000000000001", "class": "decided", "kind": "decided.steward-run", "because": None,
        "subject": "run-1", "title": "The steward decided 3 lessons", "meanwhile": None, "state": "open",
        "flagged": False, "seen": False, "partial": False, "since": "2026-10-31T03:30:00Z",
        "updated_at": "2026-10-31T03:40:00Z", "source": {"by": "steward", "run": "run-1", "report": None},
        "refs": [], "options": [], "undo": None, "conversation": {"turns": 0, "last_at": None},
        "answer": None, "run": None,
    }
    base.update(over)
    return base


def _attention(state: str, tooltip: str, items: list[dict], cache_dir: Path, error=None) -> dict:
    return {
        "version": 2, "generated_at": "2026-11-01T11:30:12Z", "cache_dir": str(cache_dir), "state": state,
        "counts": {"needs_you": sum(i["class"] == "needs-you" for i in items),
                   "new": sum(i["flagged"] and not i["seen"] for i in items),
                   "decided_unseen": sum(i["class"] == "decided" and not i["seen"] for i in items),
                   "approved": 0},
        "tooltip": tooltip, "error": error, "items": items,
    }


class _Supervisor:
    """The service manager, replaced in process: records each call
    (operation, name, timeout) and answers as scripted."""

    def __init__(self, monkeypatch):
        self.calls: list = []
        self.state = "running"
        self.refuse: dict = {}
        self.sleep: dict = {}
        monkeypatch.setattr(tray_windows, "task_names", lambda home: ("HOST", "UI"))
        monkeypatch.setattr(supervisor, "status", self.status)
        monkeypatch.setattr(supervisor, "start", self.start)
        monkeypatch.setattr(supervisor, "restart", self.restart)

    def _act(self, verb, name, timeout):
        self.calls.append(f"{verb} {name}")
        delay = self.sleep.get(verb, 0)
        if delay:
            time.sleep(min(delay, timeout))
            if delay > timeout:
                raise supervisor.SupervisorUnavailable("did not confirm in time", verb=verb, name=name)
        if verb in self.refuse:
            raise supervisor.SupervisorRefused(f"{verb} refused", verb=verb, name=name,
                                               detail="refused", returncode=self.refuse[verb])

    def status(self, name, *, timeout):
        self.calls.append(f"status {name}")
        delay = self.sleep.get("status", 0)
        if delay:
            time.sleep(min(delay, timeout))
            if delay > timeout:
                return supervisor.ServiceStatus("unknown", "query timed out", None)
        return supervisor.ServiceStatus(self.state, self.state, None)

    def start(self, name, *, timeout):
        self._act("start", name, timeout)

    def restart(self, name, *, timeout):
        self._act("restart", name, timeout)


class TrayEnv:
    def __init__(self, tmp_path: Path, monkeypatch, capsys):
        self.tmp = tmp_path
        self.mp = monkeypatch
        self.capsys = capsys
        self.home = tmp_path / "ledger"
        self.cache = tmp_path / "cache" / "self-learn" / "slug"
        self.log = tmp_path / "calls.log"
        self.json = tmp_path / "attention.json"
        cli = tmp_path / "fake_cli.py"
        cli.write_text(_FAKE_CLI, encoding="utf-8")
        opener = tmp_path / "fake_opener.py"
        opener.write_text(_FAKE_OPENER, encoding="utf-8")
        self.sup = _Supervisor(monkeypatch)
        for key, value in {
            "SELF_LEARN_HOME": str(self.home), "FAKE_LOG": str(self.log), "FAKE_JSON": str(self.json),
            "SELF_LEARN_UI_CLI_BIN": json.dumps([sys.executable, str(cli)]),
            tray_windows.OPEN_BIN_ENV: json.dumps([sys.executable, str(opener)]),
        }.items():
            monkeypatch.setenv(key, value)
        for key in ("FAKE_SLEEP", "FAKE_RC", "FAKE_KILL", "FAKE_RECEIPT", "FAKE_RESTART_SLEEP",
                    "FAKE_RESTART_RC", "FAKE_LAUNCH_SLEEP", "FAKE_CONSOLE_LOG", "FAKE_SEEN_RC"):
            monkeypatch.delenv(key, raising=False)
        self.write(_attention("idle", "self-learn: nothing needs you", [], self.cache))

    def write(self, data) -> None:
        self.json.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")

    def pure(self, step: str, *args: str, **extra) -> dict:
        self.capsys.readouterr()
        with self.mp.context() as m:
            for key, value in extra.items():
                m.setenv(key, value)
            rc = tray_windows.pure_main(["--pure", step, *args])
        out = self.capsys.readouterr().out
        assert rc == 0, out
        return json.loads(out)

    def calls(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    def side(self, suffix: str) -> list[str]:
        path = Path(f"{self.log}.{suffix}")
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def opener_argv(self, secs: float = 15.0) -> list[str]:
        assert _wait(lambda: bool(self.side("opener")), secs), "the stand-in opener never ran"
        lines = self.side("opener")
        return lines[lines.index("<argv>", 0) + 1:]


@pytest.fixture
def tray(tmp_path, monkeypatch, capsys):
    return TrayEnv(tmp_path, monkeypatch, capsys)


def _face(out: dict) -> tuple[str, str, str]:
    v = out["view"]
    return v["status"], v["icon_name"], v["tooltip_title"]


def test_tray_1_four_states_map_to_icon_and_tooltip(tray):
    """Linux test 1: the reader's ``state`` picks the icon and the tooltip;
    the tray never re-derives it (an unseen steward digest lights nothing).
    Break: map idle to another icon -> red."""
    digest = _item()
    flagged = _item(id="att-000000000002", kind="decided.overseer-run", flagged=True, subject="2026-10-25",
                    source={"by": "overseer", "run": "run-2", "report": "2026-10-25"})
    ask = _item(id="att-000000000003", **{"class": "needs-you"}, kind="ask.system-change",
                because="system-change", title="Bind oo7-daemon to the session bus?")
    broken = _item(id="att-000000000004", **{"class": "needs-you"}, kind="broken.host", because="broken")
    cases = {
        "idle": (_attention("idle", "self-learn: nothing needs you", [digest], tray.cache),
                 ("Passive", "self-learn-tray-idle", "self-learn: nothing needs you")),
        "new": (_attention("new", "self-learn: 1 new", [digest, flagged], tray.cache),
                ("Active", "self-learn-tray-new", "self-learn: 1 new")),
        "needs-you": (_attention("needs-you", "self-learn: 1 needs you (a change to your system)", [ask], tray.cache),
                      ("NeedsAttention", "self-learn-tray-needs-you",
                       "self-learn: 1 needs you (a change to your system)")),
        "broken": (_attention("broken", "self-learn: the host service is down", [broken], tray.cache),
                   ("NeedsAttention", "self-learn-tray-broken", "self-learn: the host service is down")),
    }
    for state, (payload, want) in cases.items():
        tray.write(payload)
        out = tray.pure("poll")
        assert _face(out) == want, (state, out)
        assert out["view"]["state"] == state and out["error"] is None
        assert out["view"]["tooltip"] == want[2]
        assert Path(out["view"]["icon_file"]).is_file()
        assert Path(out["icon_dir"]) == tray_windows.ICON_DIR


def test_tray_icons_ship_for_every_state_as_64px_pngs():
    """The PNG renderings ship as package data beside the module; the SVGs
    stay. (Windows also loads each with Pillow, below.)"""
    for state in tray_windows.STATES:
        png = tray_windows.ICON_DIR / f"self-learn-tray-{state}.png"
        data = png.read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n", png
        assert struct.unpack(">II", data[16:24]) == (64, 64), png
        assert (_PLUGIN / "assets" / "tray" / f"self-learn-tray-{state}.svg").is_file()


def test_tray_2_timeout_refusal_and_unreadable_output_are_broken(tray):
    """Linux test 2: a timed-out or failing call, or output that is not the
    contract's JSON, shows ``broken`` with the reason in the tooltip. A CLI
    that cannot be started is broken too. Break: map them to idle -> red."""
    ok = tray.pure("poll")
    assert _face(ok)[0:2] == ("Passive", "self-learn-tray-idle"), "positive control"

    started = time.monotonic()
    slow = tray.pure("poll", "--timeout-secs", "1", FAKE_SLEEP="20")
    assert time.monotonic() - started < 10, "the bound ended the call"
    assert _face(slow) == ("NeedsAttention", "self-learn-tray-broken", "self-learn: could not check what needs you")
    assert "did not answer within 1 s" in slow["view"]["tooltip_description"]
    assert "did not answer within 1 s" in slow["view"]["tooltip"]

    if sys.platform != "win32":
        killed = tray.pure("poll", FAKE_KILL="1")
        assert _face(killed)[0:2] == ("NeedsAttention", "self-learn-tray-broken")
        assert "stopped before it answered" in killed["error"]

    tray.write(_attention("broken", "self-learn: broken", [], tray.cache, error="cannot read open-questions.yaml"))
    failed = tray.pure("poll", FAKE_RC="1")
    assert failed["view"]["tooltip_description"] == "cannot read open-questions.yaml (exit 1)"

    tray.write(_attention("idle", "self-learn: nothing needs you", [], tray.cache))
    odd = tray.pure("poll", FAKE_RC="3")
    assert _face(odd)[0:2] == ("NeedsAttention", "self-learn-tray-broken")

    tray.write("{not json")
    garbled = tray.pure("poll")
    assert garbled["error"].startswith("its output was not readable: not JSON")

    # what the real Windows CLI prints today when `attention` is switched off
    tray.write("")
    refusal = tray.pure("poll", FAKE_RC="1")
    assert refusal["view"]["state"] == "broken" and "(exit 1)" in refusal["error"]
    assert set(tray.calls()) == {"attention --json"}

    missing = tray.pure("poll", SELF_LEARN_UI_CLI_BIN=str(tray.tmp / "no-such-self-learn.exe"))
    assert missing["view"]["state"] == "broken" and "(exit 127)" in missing["error"]
    shim = tray.pure("poll", SELF_LEARN_UI_CLI_BIN=str(tray.tmp / "self-learn.cmd"))
    assert shim["view"]["state"] == "broken" and "batch shim" in shim["error"]


def test_tray_3_activate_starts_exactly_the_inbox_opener(tray):
    """Linux test 3: a left click runs the opener with ``--page /inbox`` and
    nothing else. Break: any other argv -> red."""
    out = tray.pure("activate")
    assert out["rc"] == 0
    assert tray.opener_argv() == ["--page", "/inbox"]
    assert tray.calls() == [], "a click runs no `self-learn` itself"


def test_tray_3b_mark_seen_then_polls(tray):
    """Linux test 3b: mark every decided item seen, then poll at once.
    Break: drop the re-poll -> red."""
    out = tray.pure("secondary")
    assert out["rc"] == 0
    assert tray.calls() == ["attention seen --all-decided", "attention --json"]
    assert out["view"]["state"] == "idle"


def test_tray_6_watches_the_ledger_and_the_cache_dir_named_by_the_json(tray, monkeypatch):
    """Linux test 6: the ledger root (not recursively), ``overseer/``,
    ``attention/``, and ``<cache_dir>/attention/`` from the JSON. Break:
    hard-code the default ledger -> red."""
    out = tray.pure("poll")
    assert out["home"] == str(tray.home)
    assert out["watch"] == sorted([str(tray.home), str(tray.home / "overseer"), str(tray.home / "attention"),
                                   str(tray.cache / "attention")])
    other = tray.tmp / "elsewhere"
    tray.write(_attention("idle", "self-learn: nothing needs you", [], other))
    assert str(other / "attention") in tray.pure("poll")["watch"]
    monkeypatch.delenv("SELF_LEARN_HOME")
    monkeypatch.setenv("HOME", str(tray.tmp / "home"))
    monkeypatch.setenv("USERPROFILE", str(tray.tmp / "home"))
    assert tray.pure("poll")["home"] == str(tray.tmp / "home" / ".self-learn")


def test_tray_6b_a_change_in_each_watched_folder_schedules_one_poll_a_debounce_later(tray, monkeypatch):
    """The live half of Linux tests 4 and 6, with the folder listing in place
    of inotify: a new or grown file in each watched folder schedules one
    poll, :data:`DEBOUNCE_SECS` later (the delay asked of the loop is
    checked; the loop's own timing is ``test_loop_runs_…``); a change inside
    a subfolder does not; a change during a poll or within the quiet second
    after it does not. The poll itself is replaced here (the CLI poll is
    test 1 and 2). Breaks: list recursively, drop the quiet rule, or change
    the delay -> red."""
    for d in ("overseer", "attention", "cases"):
        (tray.home / d).mkdir(parents=True, exist_ok=True)
    (tray.cache / "attention").mkdir(parents=True)
    loop = tray_windows.Loop()
    t = tray_windows.Tray(loop)
    t.cache_dir = str(tray.cache)
    t.rewatch()
    polls: list = []
    monkeypatch.setattr(t, "poll", lambda done=None: polls.append(1))
    delays: list = []
    monkeypatch.setattr(loop, "call_later", lambda secs, fn, *a: delays.append(secs) or fn(*a) or ["timer"])

    def touch(path: Path, text="x"):
        with path.open("a", encoding="utf-8") as fh:
            fh.write(text)
        st = path.stat()
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000))

    assert t.scan() is True and polls == [], "no change, no poll"
    for target in (tray.home / "user-statements.jsonl", tray.home / "overseer" / "report.md",
                   tray.home / "attention" / "seen.json", tray.cache / "attention" / "cache.json"):
        before = len(polls)
        touch(target)
        t.pending = None
        t.scan()
        assert len(polls) == before + 1, target
    touch(tray.home / "user-statements.jsonl", "more")  # an existing file grows
    t.pending = None
    t.scan()
    assert len(polls) == 5
    touch(tray.home / "cases" / "deep.yaml")  # inside a subfolder: not watched
    t.pending = None
    t.scan()
    assert len(polls) == 5
    t.pending = None
    t.polling = True
    touch(tray.home / "overseer" / "during.md")
    t.scan()
    t.polling = False
    t.quiet_until = time.monotonic() + 30
    touch(tray.home / "overseer" / "after.md")
    t.scan()
    assert t.pending is None
    assert len(polls) == 5, "changes during the poll or the quiet second are not a reason to poll"
    t.quiet_until = 0
    t.scan()
    assert len(polls) == 5, "and they are not remembered for later either"
    assert delays == [tray_windows.DEBOUNCE_SECS] * 5 and tray_windows.DEBOUNCE_SECS == 1.0


def test_tray_7_menu_lists_the_state_then_the_controls(tray):
    """Linux test 7: the same items, ids, separators and labels."""
    tray.write(_attention("needs-you", "self-learn: 1 needs you", [_item(**{"class": "needs-you"})], tray.cache))
    menu = tray.pure("menu")["menu"]
    assert [m["type"] for m in menu] == ["standard", "separator", "standard", "standard", "separator",
                                         "standard", "standard", "separator", "standard", "standard",
                                         "separator", "standard"]
    assert [(m["key"], m["label"], m["enabled"]) for m in menu if m["type"] == "standard"] == [
        ("status", "self-learn: 1 needs you", False),
        ("open-inbox", "Open the inbox", True),
        ("open", "Open self-learn", True),
        ("check", "Check now", True),
        ("seen", "Mark everything decided as seen", True),
        ("restart-ui", "Restart the web UI", True),
        ("restart-host", "Restart the background service", True),
        ("quit", "Quit (hide this icon until next login)", True),
    ]
    assert len({m["id"] for m in menu}) == len(menu) and 0 not in {m["id"] for m in menu}


@pytest.mark.parametrize(("item", "opener", "manager"), [
    ("open-inbox", ["--page", "/inbox"], []),
    ("open", [], []),
    ("restart-ui", None, ["status UI", "restart UI"]),
    ("quit", None, []),
])
def test_tray_7b_each_menu_item_runs_exactly_its_command(tray, item, opener, manager):
    """Linux test 7b, with the service manager in place of ``systemctl``:
    the opener's exact arguments, the UI task's restart (its state asked
    first: a registered task is restarted), and quit, which ends the tray
    itself. Break: any other argv or call -> red."""
    out = tray.pure("click", "--item", item)
    assert out["rc"] == 0
    if opener is not None:
        assert tray.opener_argv() == opener
    else:
        time.sleep(0.5)
        assert tray.side("opener") == []
    assert tray.sup.calls == manager
    assert tray.calls() == ["attention --json"], "only the pure step's own first poll runs `self-learn`"
    assert out.get("quit", False) is (item == "quit")


def test_tray_7c_check_now_polls_and_seen_marks_then_polls(tray):
    tray.pure("click", "--item", "check")
    assert tray.calls() == ["attention --json", "attention --json"]
    tray.log.unlink()
    tray.pure("click", "--item", "seen")
    assert tray.calls() == ["attention --json", "attention seen --all-decided", "attention --json"]


def test_tray_7d_restart_notifies_and_reports_a_failure(tray):
    out = tray.pure("click", "--item", "restart-ui")
    assert out["notices"] == [["self-learn: the web UI restarted", ""]]
    tray.sup.refuse["restart"] = 5
    out = tray.pure("click", "--item", "restart-ui")
    assert out["rc"] == 5
    assert out["notices"][0][0] == "self-learn: could not restart the web UI"
    assert "exit 5" in out["notices"][0][1]


def test_tray_7e_background_restart_waits_for_the_correlated_result(tray):
    """Linux test 7e: a running host gets ``serve --restart``; the restart
    item stays greyed until the result with the receipt's id lands."""
    tray.cache.mkdir(parents=True)
    result = tray.cache / "serve.restart-result"
    receipt = tray.tmp / "receipt.json"
    receipt.write_text(json.dumps({"requested": True, "id": "fixture", "result_path": str(result)}))
    during: list = []

    def finish():
        time.sleep(2.5)
        during.extend(tray.sup.calls)
        result.write_text(json.dumps({"id": "fixture", "status": "restarted", "error": None, "at": time.time()}))

    ender = threading.Thread(target=finish)
    ender.start()
    try:
        out = tray.pure("click", "--item", "restart-host", "--wait-secs", "1", FAKE_RECEIPT=str(receipt))
    finally:
        ender.join()
    assert during == ["status HOST"] and tray.sup.calls == during
    assert tray.calls() == ["attention --json", "serve --restart"]
    assert out["rc"] == 0
    assert "between jobs" in out["notices"][0][1]
    assert out["notices"][-1] == ["self-learn: the background service restarted", ""]
    assert any(m[9]["label"] == "Restarting the background service…" and not m[9]["enabled"] for m in out["menus"])
    assert out["menu"][9]["enabled"]


@pytest.mark.parametrize("state", ["stopped", "failed", "missing"])
def test_tray_7f_a_host_that_is_not_running_is_started(tray, state):
    """Linux test 7f: not running -> the manager's start, no restart request."""
    tray.sup.state = state
    out = tray.pure("click", "--item", "restart-host")
    assert out["rc"] == 0
    assert tray.sup.calls == ["status HOST", "start HOST"]
    assert tray.calls() == ["attention --json"]
    assert out["notices"] == [["self-learn: the background service started", ""]]
    tray.sup.calls.clear()
    tray.sup.refuse["start"] = 5
    failed = tray.pure("click", "--item", "restart-host")
    assert failed["rc"] == 5 and failed["menu"][9]["enabled"]
    assert failed["notices"][0][0] == "self-learn: could not start the background service"
    assert "exit 5" in failed["notices"][0][1]


def test_tray_8_receipts_results_and_bounds_are_validated():
    """The validation half of Linux test 8: a receipt and a result are taken
    only in their exact shape, and each control operation has the Linux
    bound."""
    good = {"requested": True, "id": "fixture", "result_path": os.path.abspath("r.json")}
    assert tray_windows.restart_receipt(json.dumps(good)) == good
    for bad in ({}, {**good, "id": 3}, {**good, "requested": 1}, {**good, "result_path": "relative"},
                {**good, "id": " "}, {**good, "result_path": good["result_path"] + "\0"}):
        assert tray_windows.restart_receipt(json.dumps(bad)) is None, bad
    assert tray_windows.restart_receipt("not json") is None
    assert all(tray_windows.command_timed_out(rc) for rc in (124, 137, -9, -15))
    assert not any(tray_windows.command_timed_out(rc) for rc in (0, 1, 3, 127))
    tray_windows.CONTROL_TIMEOUT_SECS = None
    assert [tray_windows.control_timeout(op) for op in
            ("host-active", "restart-request", "start-host", "restart-ui", "force-restart-host", "seen")] == \
        [15, 30, 120, 120, 180, 30]


def test_tray_8b_result_validation(tmp_path):
    path = tmp_path / "result.json"
    base = {"id": "fixture", "status": "restarted", "error": None, "at": time.time()}
    path.write_text(json.dumps(base))
    assert tray_windows.restart_outcome(str(path), "fixture") == base
    for data in ([], {**base, "id": "older"}, {**base, "status": []}, {**base, "error": 3},
                 {**base, "status": "refused"}, *[{**base, "at": v} for v in (float("nan"), float("inf"), True, "1",
                                                                               None, 10**400)]):
        path.write_text(json.dumps(data))
        assert tray_windows.restart_outcome(str(path), "fixture") is None, data
    path.write_bytes(b"\xff")
    assert tray_windows.restart_outcome(str(path), "fixture") is None


@pytest.mark.parametrize(("item", "extra", "notice"), [
    ("restart-host", {"status": 1}, "no start or restart was requested"),
    ("restart-host", {"FAKE_RESTART_SLEEP": "2"}, "not known whether the request was recorded"),
    ("restart-host", {"start": 1, "state": "stopped"}, "operation may still complete"),
    ("restart-ui", {"restart": 1}, "operation may still complete"),
])
def test_tray_9_each_control_timeout_releases_its_item(tray, item, extra, notice):
    """Linux test 9: a control operation that runs past its bound frees its
    menu item and says so. Break: no bound -> the test's own clock -> red."""
    for verb in ("status", "start", "restart"):
        if verb in extra:
            tray.sup.sleep[verb] = 2
    if "state" in extra:
        tray.sup.state = extra["state"]
    env = {k: v for k, v in extra.items() if k.startswith("FAKE_")}
    started = time.monotonic()
    out = tray.pure("click", "--item", item, "--control-timeout-secs", "0.3", **env)
    assert time.monotonic() - started < 8
    assert tray_windows.command_timed_out(out["rc"])
    row = next(row for row in out["menu"] if row["key"] == item)
    assert row["enabled"]
    assert notice in out["notices"][-1][1]
    if "status" in extra:
        assert tray.sup.calls == ["status HOST"] and "serve --restart" not in tray.calls()


@pytest.mark.parametrize("item", ["open-inbox", "open"])
def test_tray_9b_the_opener_is_never_bounded(tray, item):
    """Linux test 9b: the opener is started detached and runs to its end even
    past the control bound. Break: run it through run_bounded -> red."""
    out = tray.pure("click", "--item", item, "--control-timeout-secs", "0.3", FAKE_LAUNCH_SLEEP="1.5")
    assert out["rc"] == 0
    assert _wait(lambda: tray.side("launch-done") == ["done"], 20), "the opener did not run to its end"


def _waiting_receipt(tray):
    tray.cache.mkdir(parents=True, exist_ok=True)
    receipt = tray.tmp / "receipt.json"
    receipt.write_text(json.dumps({"requested": True, "id": "fixture",
                                   "result_path": str(tray.cache / "never-written.json")}))
    return receipt


def test_tray_10_force_restart_is_offered_only_while_a_restart_waits(tray):
    """Linux test 10: the force item appears only while a request waits, right
    after the restart item; a click restarts the host task, which ends the
    wait. Break: never list it -> red."""
    receipt = _waiting_receipt(tray)
    assert "force-restart-host" not in [m["key"] for m in tray.pure("menu")["menu"]]
    out = tray.pure("click", "--item", "restart-host", "--then", "force-restart-host", "--then-after", "1.5",
                    "--wait-secs", "1", FAKE_RECEIPT=str(receipt))
    force = [m for m in out["then_menu"] if m["key"] == "force-restart-host"]
    assert force == [{"id": 13, "key": "force-restart-host", "type": "standard",
                      "label": "Force restart now (stops the running job)", "enabled": True}]
    keys = [m["key"] for m in out["then_menu"]]
    assert keys.index("force-restart-host") == keys.index("restart-host") + 1
    assert tray.sup.calls == ["status HOST", "restart HOST"]
    assert out["rc"] == 0 and out["then_rc"] == 0, out
    assert out["notices"][-1] == ["self-learn: the background service restarted", ""]
    assert any(m["key"] == "force-restart-host" and not m["enabled"]
               and m["label"] == "Force restarting the background service…"
               for menu in out["menus"] for m in menu)
    final = {m["key"]: m for m in out["menus"][-1]}
    assert "force-restart-host" not in final and final["restart-host"]["enabled"]


def test_tray_10b_a_failed_force_restart_keeps_the_request_waiting(tray):
    receipt = _waiting_receipt(tray)
    tray.sup.refuse["restart"] = 5
    out = tray.pure("click", "--item", "restart-host", "--then", "force-restart-host", "--then-after", "1.5",
                    "--wait-secs", "1", "--timeout-secs", "1", FAKE_RECEIPT=str(receipt))
    assert out.get("then_rc") == 5, out
    assert "rc" not in out, "the waiting restart must not have ended"
    assert any(n[0] == "self-learn: could not restart the background service" for n in out["notices"])
    last = {m["key"]: m for m in out["menus"][-1]}
    assert last["force-restart-host"]["enabled"] and not last["restart-host"]["enabled"]


def _write_result_later(tray, delay, status="restarted"):
    def write():
        time.sleep(delay)
        (tray.cache / "never-written.json").write_text(json.dumps(
            {"id": "fixture", "status": status, "error": None, "at": time.time()}))
    thread = threading.Thread(target=write)
    thread.start()
    return thread


def test_tray_10c_a_result_landing_during_the_force_restart_is_not_announced_twice(tray):
    receipt = _waiting_receipt(tray)
    tray.sup.sleep["restart"] = 3
    writer = _write_result_later(tray, 2.0)
    try:
        out = tray.pure("click", "--item", "restart-host", "--then", "force-restart-host", "--then-after", "1.0",
                        "--wait-secs", "1", "--linger", "2.5", FAKE_RECEIPT=str(receipt))
    finally:
        writer.join()
    assert out["rc"] == 0 and out["then_rc"] == 0, out
    assert [n[0] for n in out["notices"]].count("self-learn: the background service restarted") == 1, out["notices"]
    for menu in out["menus"]:
        keys = {m["key"]: m for m in menu}
        if "force-restart-host" in keys and not keys["force-restart-host"]["enabled"]:
            assert not keys["restart-host"]["enabled"], "the restart item was freed while the force ran"


def test_tray_10d_a_result_after_a_successful_force_is_ignored(tray):
    receipt = _waiting_receipt(tray)
    writer = _write_result_later(tray, 3.0)
    try:
        out = tray.pure("click", "--item", "restart-host", "--then", "force-restart-host", "--then-after", "1.0",
                        "--wait-secs", "1", "--linger", "4", FAKE_RECEIPT=str(receipt))
    finally:
        writer.join()
    assert out["then_rc"] == 0
    assert [n[0] for n in out["notices"]].count("self-learn: the background service restarted") == 1, out["notices"]


def test_tray_10e_the_force_item_stays_after_the_three_hour_mark(tray):
    receipt = _waiting_receipt(tray)
    out = tray.pure("click", "--item", "restart-host", "--then", "force-restart-host", "--then-after", "3.5",
                    "--wait-secs", "1", "--watch-secs", "1", "--linger", "4", FAKE_RECEIPT=str(receipt))
    assert out["rc"] == 1 and any(n[0] == "self-learn: restart still waiting" for n in out["notices"])
    keys = {m["key"]: m for m in out["then_menu"]}
    assert keys["force-restart-host"]["enabled"] and keys["restart-host"]["enabled"]
    assert out["then_rc"] == 0
    assert tray.sup.calls[-1] == "restart HOST"


def test_tray_tooltip_and_menu_labels_fit_windows():
    long = "self-learn: " + "x" * 300
    view = tray_windows.tray_view({"state": "broken", "tooltip": long, "error": "why", "cache_dir": None})
    assert len(view["tooltip"]) == tray_windows.TOOLTIP_CHARS and view["tooltip"].endswith("…")
    short = tray_windows.tray_view({"state": "broken", "tooltip": "t", "error": "why", "cache_dir": None})
    assert short["tooltip"] == "t\nwhy"
    assert tray_windows.menu_label("0 need you & <none> new") == "0 need you && <none> new"


def test_loop_runs_callbacks_timers_and_background_results_in_order():
    loop = tray_windows.Loop()
    seen: list = []
    loop.call_later(0.2, seen.append, "late")
    cancelled = loop.call_later(0.1, seen.append, "cancelled")
    loop.cancel(cancelled)
    loop.call_soon(seen.append, "soon")
    loop_thread: list = []
    loop.call_soon(lambda: loop_thread.append(threading.get_ident()))
    loop.background(lambda: threading.current_thread().name,
                    lambda worker: seen.append(("bg", worker == "tray-command" and threading.get_ident() == loop_thread[0])))
    ticks = iter(range(3))
    loop.every(0.05, lambda: seen.append("tick") or next(ticks) < 1)
    loop.call_later(0.4, loop.quit)
    runner = threading.Thread(target=loop.run, daemon=True)
    runner.start()
    runner.join(10)
    assert not runner.is_alive(), "the loop never reached its quit timer"
    assert seen[0] == "soon" and ("bg", True) in seen and "late" in seen and "cancelled" not in seen
    assert seen.count("tick") == 2


def _opener_runs(tray) -> int:
    return tray.side("opener").count("<argv>")


@pytest.mark.parametrize("ended", [False, True], ids=["still-running", "ended"])
def test_tray_starts_no_second_opener_while_the_one_it_started_runs(tray, monkeypatch, ended):
    """Two clicks during a cold start: while the opener the first click
    started still runs (its identity checked, never a time limit), the second
    starts none, so one opener decides and one server starts. Positive
    control: once that opener has ended, a click starts a new one. Break:
    start an opener for every click -> red.

    The opener runs until the test lets it end, and every step waits for the
    one before it, so no clock decides what the second click meets."""
    from self_learn.primitives import procs

    release = tray.tmp / "opener-may-end"
    monkeypatch.setenv("FAKE_LAUNCH_HOLD", str(release))
    real_spawn, started = procs.spawn_detached, []

    def spawn(argv, **kw):
        child = real_spawn(argv, **kw)
        started.append(child.pid)
        # Linux names a process by its command line, which is not the child's
        # own yet for a moment after the start; Windows, where the tray runs,
        # by its creation time, fixed from the start. Wait that moment out.
        if sys.platform != "win32":
            own = b"".join(os.fsencode(arg) + b"\0" for arg in argv)
            assert _wait(lambda: getattr(procs.process_identity(child.pid), "cmdline", None) == own, step=0.001)
        return child

    monkeypatch.setattr(procs, "spawn_detached", spawn)
    loop = tray_windows.Loop()
    app = tray_windows.Tray(loop)

    def click() -> list[int]:
        answers: list[int] = []
        app.click("open-inbox", lambda rc: (answers.append(rc), loop.quit()))
        guard = loop.call_later(60, loop.quit)
        loop.run()
        loop.cancel(guard)
        return answers

    try:
        assert click() == [0] and len(started) == 1
        assert _wait(lambda: _opener_runs(tray) == 1), "the stand-in opener never ran"
        if ended:
            first = procs.process_identity(started[0])
            release.touch()
            assert _wait(lambda: procs.process_identity(started[0]) != first), "the opener did not end"
            release.unlink()  # the next opener runs until the end of the test
        # the click has answered, so whether it starts an opener is settled
        assert click() == [0]
        assert len(started) == (2 if ended else 1)
        assert _wait(lambda: _opener_runs(tray) == len(started)), "an opener that was started never ran"
    finally:
        release.touch()


def test_tray_grants_the_foreground_only_to_the_opener_it_just_started(monkeypatch, tmp_path):
    """The grant names the opener's own process, after the start succeeded;
    a start that fails grants nothing. Break: grant before the start, or to
    every process -> red."""
    from self_learn.primitives import procs
    from self_learn.primitives._detached import DetachedChild

    events: list = []
    monkeypatch.setenv(tray_windows.OPEN_BIN_ENV, json.dumps([sys.executable, "opener.py"]))
    monkeypatch.setattr(open_windows, "allow_foreground", lambda pid: events.append(("allow", pid)))
    monkeypatch.setattr(procs, "process_identity", lambda pid: procs.ProcessIdentity("opener", 5))
    monkeypatch.setattr(procs, "spawn_detached",
                        lambda argv, **kw: events.append(("spawn", list(argv)[-2:])) or DetachedChild(pid=4242))
    rc, _detail, child = tray_windows.start_opener(("--page", "/inbox"))
    assert rc == 0 and child == (4242, procs.ProcessIdentity("opener", 5))
    assert events == [("spawn", ["--page", "/inbox"]), ("allow", 4242)]
    events.clear()

    def refuse(argv, **kw):
        events.append(("spawn", None))
        raise FileNotFoundError(2, "no such program")

    monkeypatch.setattr(procs, "spawn_detached", refuse)
    assert tray_windows.start_opener(("--page", "/inbox"))[0] == 127
    assert events == [("spawn", None)], "a failed start grants nothing"


def test_children_get_every_path_absolute_before_their_folder_changes(monkeypatch, tmp_path):
    """The server and the opener run in the profile folder; every ledger,
    cache, runtime and program path they read is made absolute against the
    folder the starter runs in (``~`` only where their reader expands it),
    so both sides mean the same ledger and token. Break: pass the
    environment unchanged -> red."""
    from self_learn.primitives import procs
    from self_learn.primitives._detached import DetachedChild

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", os.path.join("rel", "ledger"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", "~rt")
    monkeypatch.setenv("XDG_CACHE_HOME", os.path.join("~", "cache-x"))
    monkeypatch.setenv("SELF_LEARN_UI_CLI_BIN", json.dumps([os.path.join("tools", "py.exe"), "cli.py"]))
    monkeypatch.setenv("SELF_LEARN_UI_BROWSER", os.path.join("bin", "browser.exe"))
    monkeypatch.setenv(tray_windows.OPEN_BIN_ENV, "self-learn-open")  # a bare name: PATH, unchanged
    spawned: list = []
    monkeypatch.setattr(procs, "spawn_detached",
                        lambda argv, **kw: spawned.append(kw) or DetachedChild(pid=4242))
    monkeypatch.setattr(procs, "process_identity", lambda pid: procs.ProcessIdentity("x", 1))
    monkeypatch.setattr(open_windows, "allow_foreground", lambda pid: None)
    monkeypatch.setattr(open_windows.WindowsOps, "token_path", lambda self: tmp_path / "rt-token" / "ui-token")
    assert open_windows.WindowsOps().start_detached()
    assert tray_windows.start_opener(("--page", "/inbox"))[0] == 0
    for kw in spawned:
        env = kw["env"]
        assert kw["cwd"] == str(Path.home())
        assert env["SELF_LEARN_HOME"] == str(tmp_path / "rel" / "ledger")
        assert env["XDG_RUNTIME_DIR"] == str(tmp_path / "~rt"), "its reader does not expand ~"
        assert env["XDG_CACHE_HOME"] == os.path.expanduser(os.path.join("~", "cache-x"))
        assert json.loads(env["SELF_LEARN_UI_CLI_BIN"]) == [str(tmp_path / "tools" / "py.exe"), "cli.py"]
        assert env["SELF_LEARN_UI_BROWSER"] == str(tmp_path / "bin" / "browser.exe")
        assert env[tray_windows.OPEN_BIN_ENV] == "self-learn-open"
    assert len(spawned) == 2


def test_restart_the_web_ui_without_a_task_restarts_the_recorded_server(monkeypatch):
    """No UI task registered: "Restart the web UI" restarts the server the
    opener started (the record beside the token), never a task that does
    not exist; an unreadable task state is the timeout; a registered task is
    restarted through the facade as before. Break: always restart the task
    -> red."""
    calls: list = []
    state = {"ui": "missing"}
    monkeypatch.setattr(tray_windows, "task_names", lambda home: ("HOST", "UI"))
    monkeypatch.setattr(supervisor, "status", lambda name, *, timeout: supervisor.ServiceStatus(state["ui"], "s", None))
    monkeypatch.setattr(supervisor, "restart", lambda name, *, timeout: calls.append(("restart", name)))
    monkeypatch.setattr(open_windows, "restart_recorded_server",
                        lambda ops=None: calls.append(("recorded",)) or (0, ""))
    assert tray_windows.supervisor_op("restart-ui", "h", 120) == (0, "")
    assert calls == [("recorded",)]
    calls.clear()
    state["ui"] = "unknown"
    assert tray_windows.supervisor_op("restart-ui", "h", 120)[0] == tray_windows.TIMED_OUT and calls == []
    state["ui"] = "running"
    assert tray_windows.supervisor_op("restart-ui", "h", 120) == (0, "") and calls == [("restart", "UI")]


def test_without_a_console_without_a_window_the_tray_runs_no_console_program(tray, monkeypatch):
    """When the tray could not get a console without a window, a console
    child would open a window: so it runs none (no CLI, no ``schtasks``) and
    the icon says why. The opener does not start a UI task then either.
    Break: run the CLI anyway -> red."""
    monkeypatch.setattr(tray_windows, "CONSOLE_REFUSAL", tray_windows.CONSOLE_REFUSAL_TEXT)
    out = tray.pure("poll")
    assert out["view"]["state"] == "broken" and "no console without a window" in out["view"]["tooltip_description"]
    assert tray.calls() == [], "no CLI was run"
    assert tray_windows.supervisor_op("start-host", str(tray.home), 120)[0] == tray_windows.NO_CONSOLE_EXIT
    assert tray.sup.calls == []
    from self_learn.primitives import _supervisor_tasks

    monkeypatch.setattr(_supervisor_tasks, "ui_name", lambda home: "\\self-learn\\ui-x")
    monkeypatch.setattr(open_windows, "ensure_hidden_console", lambda: open_windows.HiddenConsole("failed"))
    monkeypatch.setattr(supervisor, "status", lambda name, *, timeout: supervisor.ServiceStatus("stopped", "Ready", 0))
    monkeypatch.setattr(supervisor, "start", lambda name, *, timeout: pytest.fail("a task was started"))
    assert _ServerOps(False).ensure_server("7357") == (False, False)


def test_the_icon_thread_reads_only_what_the_loop_last_published(tray):
    """The menu and the face come from one snapshot the loop thread
    publishes behind a lock at each change; after Quit nothing more is
    published or announced. Breaks: read the live state -> red; keep
    publishing after close -> red."""
    loop = tray_windows.Loop()
    changes: list = []
    t = tray_windows.Tray(loop, on_change=lambda: changes.append(1))
    view, menu = t.published()
    assert menu[8]["label"] == "Restart the web UI" and menu[8]["enabled"]
    t.restarting.add("restart-ui")
    assert t.published()[1][8]["enabled"], "unpublished state is not read"
    t.changed()
    assert t.published()[1][8] == {**menu[8], "label": "Restarting the web UI…", "enabled": False}
    assert changes == [1]
    t.close()
    t.finish({"state": "needs-you", "tooltip": "self-learn: 1 needs you", "error": None, "cache_dir": None}, None)
    t.changed()
    assert changes == [1], "nothing is announced after Quit"
    assert t.published()[0]["state"] == view["state"], "nothing is published after Quit"


def test_tray_a_cache_folder_it_cannot_list_still_shows_broken(tray):
    """A failing CLI whose JSON names a cache folder with a NUL in it: the
    icon still turns broken with the reason (watching is optional). Break:
    set up the watch before publishing, without containing its failure -> red."""
    data = _attention("idle", "self-learn: nothing needs you", [], tray.cache)
    data["cache_dir"] = str(tray.tmp / "bad\u0000folder")
    tray.write(data)
    out = tray.pure("poll", FAKE_RC="1")
    assert out["view"]["state"] == "broken" and "(exit 1)" in out["view"]["tooltip_description"]


def test_tray_json_nested_too_deep_to_read_is_unreadable():
    """The JSON reader gives up on very deep nesting with RecursionError,
    which is unreadable output like any other. Break: catch ValueError only -> red."""
    result = tray_windows.interpret(0, "[" * 200_000, "")
    assert result["state"] == "broken" and "not JSON" in result["error"]


def test_tray_open_and_mark_seen_failures_are_shown(tray, monkeypatch, tmp_path):
    """A GUI program has no console to log to: an opener that cannot start,
    and a mark-seen that fails, are shown as notifications. Breaks: only log
    them -> red."""
    monkeypatch.setenv(tray_windows.OPEN_BIN_ENV, str(tmp_path / "no-such-opener.exe"))
    out = tray.pure("click", "--item", "open-inbox")
    assert out["rc"] == 127
    assert out["notices"] and out["notices"][0][0] == "self-learn: could not open the web UI"
    out = tray.pure("click", "--item", "seen", FAKE_SEEN_RC="3")
    assert out["notices"][0] == ["self-learn: could not mark the decided items as seen",
                                 "self-learn attention seen: the ledger is locked"]


def test_a_browser_path_from_the_registry_must_be_fully_qualified():
    """``\\\\x.exe`` (the current drive) and ``C:x.exe`` (that drive's current
    folder) can name a different file from another folder: refused. Break:
    take any path Windows calls absolute -> red."""
    assert open_windows.fully_qualified(r"C:\Program Files\Edge\msedge.exe")
    assert open_windows.fully_qualified(r"\\server\share\msedge.exe")
    assert open_windows.fully_qualified("C:/Program Files/Edge/msedge.exe")
    for path in (r"\Program Files\Edge\msedge.exe", r"C:msedge.exe", "msedge.exe", r"Edge\msedge.exe", ""):
        assert not open_windows.fully_qualified(path), path


# ----------------------------------------------- the record beside the token


def _identity(image="C:/v/Scripts/self-learn-ui.exe", created=1234):
    from self_learn.primitives import procs

    return procs.ProcessIdentity(image, created)


def test_the_record_names_only_the_very_server_started_for_this_port_and_ledger(monkeypatch, tmp_path):
    """The record beside the token is trusted only while the process number
    still names the same process (same image, same creation time, from this
    boot) and the record was made for this port and ledger. Break: compare
    the image but not the creation time -> red."""
    from self_learn.primitives import procs

    path = tmp_path / "rt" / open_windows.RECORD_NAME
    live = {"identity": _identity(), "old": False}
    monkeypatch.setattr(procs, "process_identity", lambda pid: live["identity"] if pid == 4242 else None)
    monkeypatch.setattr(procs, "identity_predates_boot", lambda identity: live["old"])
    assert open_windows.write_server_record(path, 4242, _identity(), "7357", "ledger-a")
    assert open_windows.recorded_server(path, "7357", "ledger-a") == (4242, _identity())
    assert open_windows.recorded_server(path, "7358", "ledger-a") is None, "another port"
    assert open_windows.recorded_server(path, "7357", "ledger-b") is None, "another ledger"
    for changed in (_identity(created=1235), _identity(image="C:/other/self-learn-ui.exe"), None):
        live["identity"] = changed
        assert open_windows.recorded_server(path, "7357", "ledger-a") is None, changed
    live["identity"], live["old"] = _identity(), True
    assert open_windows.recorded_server(path, "7357", "ledger-a") is None, "an identity from before this boot"
    live["old"] = False
    path.write_text("{not json", encoding="utf-8")
    assert open_windows.recorded_server(path, "7357", "ledger-a") is None
    assert not open_windows.write_server_record(path, 4242, _identity(created=None), "7357", "ledger-a"), \
        "an identity without a creation time cannot be recorded"


def test_stop_identified_ends_only_a_process_checked_against_its_identity(monkeypatch):
    """The hard stop goes through the process interface with the identity to
    check on the opened process, and acts on the job it returns; nothing is
    ended for no identity, an old one, or a process that is not that one.
    Break: open the process without the identity -> red."""
    from self_learn.primitives import procs

    events: list = []
    monkeypatch.setattr(procs, "identity_predates_boot", lambda identity: identity.created == 1)
    monkeypatch.setattr(procs, "contain_child", lambda pid, *, expect=None: (
        events.append(("contain", pid, expect)), "job" if expect == _identity() else None)[1])
    monkeypatch.setattr(procs, "terminate_contained", lambda handle: events.append(("terminate", handle)))
    assert open_windows.stop_identified(4242, _identity())
    assert events == [("contain", 4242, _identity()), ("terminate", "job")]
    events.clear()
    assert not open_windows.stop_identified(4242, None)
    assert not open_windows.stop_identified(4242, _identity(created=1))
    assert events == []
    assert not open_windows.stop_identified(4242, _identity(created=99))
    assert events == [("contain", 4242, _identity(created=99))], "another process: nothing terminated"


class _RestartOps(open_windows.WindowsOps):
    def __init__(self, tmp: Path, ports: list[bool], held: bool = True):
        super().__init__()
        self.tmp, self.ports, self.held = tmp, list(ports), held
        self.events: list = []
        self.now = 0.0

    def clock(self):  # type: ignore[override]
        return self.now

    def sleep(self, secs):  # type: ignore[override]
        self.now += secs

    def port(self):
        return "7357"

    def token_path(self):
        return self.tmp / "rt" / "ui-token"

    @contextlib.contextmanager
    def startup_lock(self, port):
        self.events.append("lock")
        yield self.held

    def port_open(self, port):
        value = self.ports.pop(0) if len(self.ports) > 1 else self.ports[0]
        self.events.append(("port", value))
        return value

    def start_detached(self, port="7357"):
        self.events.append("start")
        return True


@pytest.mark.parametrize(("record", "ports", "want", "stopped", "started"), [
    (True, [False, True], (0, ""), True, True),
    (False, [False, True], (0, "the web UI was not running; it was started"), False, True),
    (False, [True], (1, None), False, False),
    (True, [True], (1, None), True, False),
], ids=["recorded", "stale-and-free", "stale-and-taken", "does-not-stop"])
def test_restart_of_the_recorded_server_ends_exactly_it_then_starts_one(monkeypatch, tmp_path, record, ports,
                                                                         want, stopped, started):
    """Under the startup lock: the recorded server is ended (only it), its
    port seen closed, then a new one started and seen answering. A stale or
    mismatched record means the web UI is not running: a plain start, unless
    something else holds the port (then nothing is done). Break: start
    without ending the recorded one -> red."""
    stops: list = []
    monkeypatch.setattr(open_windows, "ledger_key", lambda: "ledger-a")
    monkeypatch.setattr(open_windows, "recorded_server",
                        lambda path, port, key: (4242, _identity()) if record else None)
    monkeypatch.setattr(open_windows, "stop_identified", lambda pid, identity: stops.append((pid, identity)) or True)
    ops = _RestartOps(tmp_path, ports)
    rc, detail = open_windows.restart_recorded_server(ops)
    assert rc == want[0] and (want[1] is None or detail == want[1]), detail
    assert stops == ([(4242, _identity())] if stopped else [])
    assert ("start" in ops.events) is started
    if stopped and started:
        assert ops.events.index(("port", False)) < ops.events.index("start"), "the old port closed first"
    held = _RestartOps(tmp_path, [False], held=False)
    assert open_windows.restart_recorded_server(held)[0] == 124 and "start" not in held.events


def test_entry_point_names_never_shadow_a_linux_helper():
    """A console or GUI script named like a helper in ``scripts/`` is
    installed on Linux too and would shadow it. Break: name the tray
    ``self-learn-tray`` -> red."""
    import tomllib

    project = tomllib.loads((_UI_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    gui = project["gui-scripts"]
    assert gui == {"self-learn-open": "self_learn_ui.open_windows:main",
                   "self-learn-trayicon": "self_learn_ui.tray_windows:main"}
    helpers = {p.name for p in (_PLUGIN / "scripts").iterdir()}
    assert "self-learn-ui-open" in helpers and "self-learn-tray" in helpers, "positive control"
    # (`self-learn-ui` predates this lane: its console script and the Bash
    # wrapper of the same name are the same program.)
    assert not set(gui) & helpers
    extra = project["optional-dependencies"]["desktop"]
    assert extra and all(entry.endswith("; sys_platform == 'win32'") for entry in extra)


# ============================================================ Linux only


@linux
def test_linux_ui_package_and_cli_never_load_the_windows_desktop_modules(tmp_path):
    """A fresh interpreter imports the UI package, builds its app with
    ``create_app`` and runs its CLI's ``paths`` verb: neither new module,
    pystray nor Pillow is loaded. Positive controls: the app object was
    built and the middleware printed the token path. Break: import
    ``tray_windows`` from ``self_learn_ui/__init__.py`` -> red."""
    code = textwrap.dedent('''\
        import io, json, sys, contextlib
        import self_learn_ui
        from self_learn_ui import app, cli, env as ui_env
        built = app.create_app(env=ui_env.load_env({}), token="t" * 32, start_watcher=False)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main(["paths", "--json"])
        print(json.dumps({"rc": rc, "paths": json.loads(buf.getvalue()),
                          "built": type(built).__name__,
                          "middleware": "self_learn_ui.middleware" in sys.modules,
                          "loaded": sorted(m for m in sys.modules if m in (
                              "self_learn_ui.open_windows", "self_learn_ui.tray_windows")
                              or m.split(".")[0] in ("pystray", "PIL"))}))
    ''')
    env = {**os.environ, "XDG_CACHE_HOME": str(tmp_path / "c"), "SELF_LEARN_HOME": str(tmp_path / "h")}
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, env=env)
    assert res.returncode == 0, res.stderr[-2000:]
    out = json.loads(res.stdout.strip().splitlines()[-1])
    assert out["rc"] == 0 and out["middleware"] and out["paths"]["token_path"].endswith("ui-token")
    assert out["built"] == "FastAPI", "positive control: the app was built"
    assert out["loaded"] == []


@linux
@pytest.mark.parametrize(("program", "args", "helper"), [
    ("self-learn-open", ["--page", "/inbox"], "self-learn-ui-open"),
    ("self-learn-trayicon", ["--pure", "click", "--item", "restart-ui"], "self-learn-tray"),
    ("self-learn-trayicon", ["--pure", "click", "--item", "seen"], "self-learn-tray"),
], ids=["opener", "tray-pure-restart", "tray-pure-seen"])
def test_linux_both_programs_refuse_to_run(tmp_path, program, args, helper):
    """The installed programs, run as a person would run them, refuse at
    once on Linux, even in ``--pure`` mode: exit 64, one line naming the
    Linux helper, nothing on standard output. Break: dispatch ``--pure``
    before the platform check -> red."""
    env = {**os.environ, "XDG_CACHE_HOME": str(tmp_path / "c"), "SELF_LEARN_HOME": str(tmp_path / "h"),
           "SELF_LEARN_UI_CLI_BIN": json.dumps([sys.executable, "-c", "raise SystemExit(9)"])}
    res = subprocess.run([str(_SCRIPTS / program), *args], capture_output=True, text=True, timeout=60, env=env)
    assert res.returncode == 64 and res.stdout == ""
    lines = res.stderr.splitlines()
    assert len(lines) == 1 and helper in lines[0], lines


@linux
def test_linux_entry_points_refuse_before_touching_anything(monkeypatch, tray, capsys):
    """Through the real entry functions, with the service manager, the
    process interface and the CLI wired to record any touch: both programs
    (the tray in ``--pure click`` mode with the restart item) refuse with
    exit 64, import nothing and touch nothing. Positive control: the tests'
    own harness (``pure_main``) with the same wiring does reach the service
    manager. Break: let ``--pure`` run before the platform check -> red."""
    from self_learn.primitives import procs

    touched: list = []

    def wire(module, name):
        monkeypatch.setattr(module, name, lambda *a, **kw: touched.append(name) or (_ for _ in ()).throw(
            RuntimeError(f"{name} touched")))

    for name in ("status", "start", "restart"):
        wire(supervisor, name)
    for name in ("run_bounded", "spawn_detached", "process_identity", "contain_child"):
        wire(procs, name)
    monkeypatch.setattr(tray_windows, "run_cli", lambda *a, **kw: touched.append("run_cli") or (1, "", "wired"))
    before = set(sys.modules)
    capsys.readouterr()
    assert tray_windows.main(["--pure", "click", "--item", "restart-ui"]) == 64
    assert open_windows.main(["--page", "/inbox"]) == 64
    assert tray_windows.main(["--pure", "click", "--item", "seen"]) == 64
    err = capsys.readouterr().err.splitlines()
    assert touched == [] and set(sys.modules) == before
    assert len(err) == 3 and "self-learn-tray" in err[0] and "self-learn-ui-open" in err[1]
    tray_windows.pure_main(["--pure", "click", "--item", "restart-ui"])
    assert "run_cli" in touched and "status" in touched, "positive control: the harness reaches them"


# ========================================================== Windows only


def _subsystem(path: Path) -> int:
    data = path.read_bytes()
    offset = struct.unpack_from("<I", data, 0x3C)[0]
    assert data[offset:offset + 4] == b"PE\0\0"
    return struct.unpack_from("<H", data, offset + 4 + 20 + 68)[0]


@windows
@pytest.mark.parametrize("name", ["self-learn-open", "self-learn-trayicon"])
def test_windows_programs_are_installed_as_gui_programs(name):
    """No console window opens for either: IMAGE_SUBSYSTEM_WINDOWS_GUI.
    Control: ``self-learn-ui.exe`` is a console program."""
    assert _subsystem(_SCRIPTS / f"{name}.exe") == 2
    assert _subsystem(_SCRIPTS / "self-learn-ui.exe") == 3


@windows
def test_windows_task_names_share_the_host_tasks_digest(tmp_path):
    from self_learn.primitives import _supervisor_tasks

    home = tmp_path / "ledger"
    host, ui = tray_windows.task_names(str(home))
    assert host == supervisor.host_name(home)
    assert re.fullmatch(r"\\self-learn\\ui-[0-9a-f]{16}", ui), ui
    assert ui.rsplit("-", 1)[1] == host.rsplit("-", 1)[1]
    assert _supervisor_tasks.ui_name(tmp_path / "other") != ui


@windows
def test_windows_registry_lookup_reads_app_paths(tmp_path):
    """The real registry read, under a scratch key of the current user
    (never the machine's own App Paths): a quoted, expandable value names
    the stand-in; the default value of a missing key is nothing."""
    import winreg

    stand_in = _exe(tmp_path, "msedge.exe")
    scratch = f"Software\\self-learn-test-{uuid.uuid4().hex}"
    key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, f"{scratch}\\msedge.exe", 0, winreg.KEY_WRITE)
    try:
        winreg.SetValueEx(key, "", 0, winreg.REG_EXPAND_SZ, f'"{stand_in}"')
        got = open_windows.browser_candidates({}, open_windows._registry_value,
                                              [winreg.HKEY_CURRENT_USER], app_paths=scratch)
        assert got == [[stand_in]]
        assert open_windows._registry_value(winreg.HKEY_CURRENT_USER, f"{scratch}\\nothing.exe", None) is None
    finally:
        winreg.CloseKey(key)
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, f"{scratch}\\msedge.exe")
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, scratch)


_FAKE_BROWSER = textwrap.dedent('''\
    import hashlib, json, os, re, sys

    def redact(arg):
        # The real token never reaches the log: only its digest.
        return re.sub(r"token=([A-Za-z0-9_-]+)",
                      lambda m: "token=sha256:" + hashlib.sha256(m.group(1).encode()).hexdigest(), arg)

    with open(os.environ["FAKE_BROWSER_LOG"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps([redact(a) for a in sys.argv[1:]]) + "\\n")
''')


def _digest(token: str) -> str:
    return "sha256:" + hashlib.sha256(token.encode()).hexdigest()


def _init_ledger(home: Path, env: dict) -> None:
    code = "import sys; from pathlib import Path; from self_learn import ledger; ledger.init_home(Path(sys.argv[1]))"
    done = subprocess.run([sys.executable, "-c", code, str(home)], env=env, capture_output=True,
                          text=True, timeout=120)
    _keep(home.parent, "init.out", done.stdout, done.stderr)
    assert done.returncode == 0, "init_home failed; output in init.out"


class _UiSetup:
    """A scratch ledger, cache, port and stand-in browser for the opener end
    to end, and the token path the server will use."""

    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.home = tmp_path / "ledger"
        self.port = _free_port()
        browser = tmp_path / "browser.py"
        browser.write_text(_FAKE_BROWSER, encoding="utf-8")
        self.browser_log = tmp_path / "browser.log"
        env = {k: v for k, v in os.environ.items()
               if k not in ("XDG_RUNTIME_DIR", "SELF_LEARN_UI_IDLE_EXIT_SECONDS", "INVOCATION_ID")}
        env.update(SELF_LEARN_HOME=str(self.home), XDG_CACHE_HOME=str(tmp_path / "cache"),
                   SELF_LEARN_UI_PORT=str(self.port), SELF_LEARN_UI_BROWSER=json.dumps([sys.executable, str(browser)]),
                   FAKE_BROWSER_LOG=str(self.browser_log), SELF_LEARN_WORKER_AUTOKICK="0",
                   SELF_LEARN_MINER_AUTOKICK="0", SELF_LEARN_NO_NOTIFY="1",
                   SELF_LEARN_SDK_CLI_PATH=str(tmp_path / "no-claude-here"),
                   GIT_AUTHOR_NAME="UI Test", GIT_COMMITTER_NAME="UI Test",
                   GIT_AUTHOR_EMAIL="ui-test@example.invalid", GIT_COMMITTER_EMAIL="ui-test@example.invalid")
        self.env = env
        _init_ledger(self.home, env)
        # Warm the bytecode so the server's first start fits the Linux 5 s budget.
        subprocess.run([sys.executable, "-c", "import self_learn_ui.app, self_learn_ui.cli"], env=env,
                       capture_output=True, timeout=180)
        paths = json.loads(subprocess.run([str(_SCRIPTS / "self-learn-ui.exe"), "paths", "--json"], env=env,
                                          capture_output=True, text=True, timeout=60, check=True).stdout)
        self.token_path = Path(paths["token_path"])
        self.record = self.token_path.with_name(open_windows.RECORD_NAME)
        assert str(self.token_path).startswith(str(tmp_path)), "the token path is the test's own"
        assert not self.token_path.exists() and not _port_open(self.port)

    def opener(self, *args: str, name: str = "opener") -> subprocess.CompletedProcess:
        done = subprocess.run([sys.executable, "-m", "self_learn_ui.open_windows", *args], env=self.env,
                              capture_output=True, text=True, timeout=90)
        _keep(self.tmp, f"{name}.out", done.stdout, done.stderr)
        return done

    def recorded(self) -> tuple[int, object] | None:
        """The server the record names, while it is still that process (its
        identity, not only its number, as the opener recorded it)."""
        from self_learn.primitives import procs

        try:
            data = json.loads(self.record.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        live = procs.process_identity(data["pid"])
        if live is None or (live.image, live.created) != (data["image"], data["created"]):
            return None
        return data["pid"], live

    def end_recorded(self) -> None:
        """End the server the record names, and only if it is still that
        process; then its port must close."""
        found = self.recorded()
        if found is not None:
            open_windows.stop_identified(*found)
            assert _wait(lambda: not _port_open(self.port), 15), "the test server did not end"


@windows
def test_windows_opener_starts_a_detached_server_that_outlives_it(tmp_path):
    """End to end on the runner: no server and no UI task, so the opener
    starts the installed ``self-learn-ui.exe serve`` detached, records its
    identity beside the token, waits for its fresh token and port, asks
    ``/navigate`` (409: no page is connected) and starts the stand-in browser
    with the tokened ``--app`` URL (the stand-in logs only the token's
    digest). The opener exits; the recorded server still listens. The token
    is in no output of the opener. Breaks: run the server as a bounded or
    owned child -> it dies with the opener -> red; no readiness wait -> the
    URL has no token -> red."""
    ui = _UiSetup(tmp_path)
    try:
        started = time.monotonic()
        opener = ui.opener("--page", "/inbox")
        took = time.monotonic() - started
        assert opener.returncode == 0, "the opener failed; output in opener.out"
        assert _port_open(ui.port), "the server did not outlive the opener"
        found = ui.recorded()
        assert found is not None, "the record names the running server"
        token = _Secret(ui.token_path.read_text(encoding="utf-8").strip())
        assert len(token) > 20
        assert _wait(lambda: ui.browser_log.exists() and ui.browser_log.read_text(encoding="utf-8").strip(), 20)
        log_text = ui.browser_log.read_text(encoding="utf-8")
        assert token not in log_text, "the stand-in browser's log holds no token"
        argv = json.loads(log_text.splitlines()[0])
        assert argv == [f"--app=http://127.0.0.1:{ui.port}/inbox?token={_digest(token)}"], \
            f"the browser was not given the tokened URL (opener took {took:.1f} s)"
        quiet = token not in opener.stdout and token not in opener.stderr
        assert quiet, "the token reached the opener's output"
        time.sleep(1.0)
        assert _port_open(ui.port) and ui.recorded() == found, "the server ended after the opener"
        print(f"opener took {took:.1f} s; server pid {found[0]} still listening")
    finally:
        ui.end_recorded()


@windows
def test_windows_two_cold_start_openers_make_one_server_and_keep_its_token(tmp_path):
    """Two openers started together with no server: the startup mutex lets
    one start a server while the other waits, then finds it; exactly one
    server is started, and the token in the file is the one the running
    server accepts (``/navigate`` answers 409, no page connected, never 403).
    Break: let every opener decide without the mutex -> two starts -> red."""
    ui = _UiSetup(tmp_path)
    procs_ = []
    try:
        for name in ("a", "b"):
            out = (tmp_path / f"{name}.err").open("w", encoding="utf-8")
            procs_.append((subprocess.Popen([sys.executable, "-m", "self_learn_ui.open_windows", "--page", "/inbox"],
                                            env=ui.env, stdout=subprocess.DEVNULL, stderr=out), out))
        for proc, out in procs_:
            assert proc.wait(90) == 0
            out.close()
        logs = [(tmp_path / f"{n}.err").read_text(encoding="utf-8") for n in ("a", "b")]
        starts = sum(text.count("started the web UI server") for text in logs)
        assert starts == 1, f"{starts} servers were started"
        assert any("another opener" in text or "started the web UI server" in text for text in logs)
        token = _Secret(ui.token_path.read_text(encoding="utf-8").strip())
        assert Ops().navigate(str(ui.port), token, "/inbox") == 409, "the token on file is the live server's"
        assert ui.recorded() is not None
    finally:
        for proc, out in procs_:
            if proc.poll() is None:
                proc.kill()
            out.close()
        ui.end_recorded()


@windows
def test_windows_restart_ends_exactly_the_recorded_server_and_spares_anything_else(tmp_path, monkeypatch):
    """No UI task: "Restart the web UI" ends the server the opener recorded
    (that process, by its identity), waits for the port to close and starts
    a new one, which answers with a new token. Then a record naming a live
    unrelated process with another creation time is stale: that process is
    left alone and a plain start follows. Breaks: start without ending the
    recorded server -> the old one still runs -> red; trust a record whose
    creation time differs -> the unrelated process is ended -> red."""
    from self_learn.primitives import procs

    ui = _UiSetup(tmp_path)
    for key, value in ui.env.items():
        monkeypatch.setenv(key, value)
    for key in ("XDG_RUNTIME_DIR", "SELF_LEARN_UI_IDLE_EXIT_SECONDS", "INVOCATION_ID"):
        monkeypatch.delenv(key, raising=False)
    sleeper = None
    try:
        assert ui.opener("--page", "/inbox").returncode == 0
        first = ui.recorded()
        assert first is not None
        old_token = ui.token_path.read_text(encoding="utf-8").strip()
        rc, detail = tray_windows.supervisor_op("restart-ui", str(ui.home), 120)
        assert (rc, detail) == (0, ""), detail
        assert procs.process_identity(first[0]) != first[1], "the recorded server was ended"
        second = ui.recorded()
        assert second is not None and second[0] != first[0] and _port_open(ui.port)
        token = _Secret(ui.token_path.read_text(encoding="utf-8").strip())
        assert token != old_token and Ops().navigate(str(ui.port), token, "/inbox") == 409
        ui.end_recorded()
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        live = procs.process_identity(sleeper.pid)
        assert live is not None
        ui.record.write_text(json.dumps({"pid": sleeper.pid, "image": live.image, "created": live.created + 1,
                                         "port": str(ui.port), "ledger": open_windows.ledger_key()}),
                             encoding="utf-8")
        rc, detail = tray_windows.supervisor_op("restart-ui", str(ui.home), 120)
        assert rc == 0 and "was not running" in detail, detail
        assert sleeper.poll() is None, "a process the record does not truly name is left alone"
        assert ui.recorded() is not None and _port_open(ui.port)
    finally:
        if sleeper is not None:
            sleeper.kill()
            sleeper.wait(15)
        ui.end_recorded()


@windows
def test_windows_opener_main_codes_and_print_paths(tmp_path):
    env = {**os.environ, "SELF_LEARN_HOME": str(tmp_path / "h"), "XDG_CACHE_HOME": str(tmp_path / "c")}
    env.pop("XDG_RUNTIME_DIR", None)
    bad = subprocess.run([sys.executable, "-m", "self_learn_ui.open_windows", "--page", "/settings"], env=env,
                         capture_output=True, text=True, timeout=60)
    assert bad.returncode == 2 and "--page takes an /inbox" in bad.stderr
    printed = subprocess.run([sys.executable, "-m", "self_learn_ui.open_windows", "--print-paths"], env=env,
                             capture_output=True, text=True, timeout=60)
    verb = json.loads(subprocess.run([str(_SCRIPTS / "self-learn-ui.exe"), "paths", "--json"], env=env,
                                     capture_output=True, text=True, timeout=60, check=True).stdout)
    assert printed.returncode == 0
    assert printed.stdout.splitlines() == [f"cache_dir={verb['cache_dir']}", f"token_path={verb['token_path']}"]


_WINDOW = textwrap.dedent('''\
    import sys, time
    import win32api, win32con, win32gui
    title, ready = sys.argv[1], sys.argv[2]
    wc = win32gui.WNDCLASS()
    wc.hInstance = win32api.GetModuleHandle(None)
    wc.lpszClassName = "SelfLearnTestWindow"
    wc.lpfnWndProc = lambda h, m, w, l: win32gui.DefWindowProc(h, m, w, l)
    atom = win32gui.RegisterClass(wc)
    hwnd = win32gui.CreateWindow(atom, title, win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE,
                                 100, 100, 300, 200, 0, 0, wc.hInstance, None)
    win32gui.ShowWindow(hwnd, win32con.SW_SHOWNORMAL)
    with open(ready, "w") as fh:
        fh.write(str(hwnd))
    end = time.monotonic() + 60
    while time.monotonic() < end:
        win32gui.PumpWaitingMessages()
        time.sleep(0.02)
''')


@windows
def test_windows_finds_only_a_ui_window_of_an_allowed_browser_and_brings_it_forward(tmp_path, monkeypatch):
    """A real top-level window titled like a UI page, owned by the browser
    program ``SELF_LEARN_UI_BROWSER`` names (here Python): found, restored
    from minimised, and brought forward (the runner lets the test process
    set the foreground, so this is asserted, not hoped for). Control: the
    same window is not a UI window when no allowed program owns it, and a
    window with another title is never found. Break: drop the program check
    -> red."""
    import win32gui

    script = tmp_path / "window.py"
    script.write_text(_WINDOW, encoding="utf-8")
    procs = []
    try:
        hwnds = {}
        for name, title in (("ui", "self-learn — Inbox"), ("other", "Untitled - Notepad")):
            ready = tmp_path / f"{name}.hwnd"
            procs.append(subprocess.Popen([sys.executable, str(script), title, str(ready)]))
            assert _wait(lambda: ready.exists() and ready.read_text().strip(), 30)
            hwnds[name] = int(ready.read_text())
        monkeypatch.delenv(open_windows.BROWSER_ENV, raising=False)
        ops = open_windows.WindowsOps()
        assert ops.find_window() is None, "a Python window is not a browser's"
        monkeypatch.setenv(open_windows.BROWSER_ENV, json.dumps([sys.executable, "x.py"]))
        assert ops.find_window() == hwnds["ui"]
        import win32con

        win32gui.ShowWindow(hwnds["ui"], win32con.SW_MINIMIZE)
        assert _wait(lambda: win32gui.IsIconic(hwnds["ui"]), 5)
        assert ops.focus(hwnds["ui"]), "the runner lets the test process set the foreground"
        assert not win32gui.IsIconic(hwnds["ui"]), "a minimised UI window is restored"
        assert win32gui.GetForegroundWindow() == hwnds["ui"], "and brought forward"
    finally:
        for proc in procs:
            proc.kill()
            proc.wait(15)


@windows
def test_windows_one_tray_per_session_and_ledger(tmp_path):
    """The first tray for a ledger holds the named mutex; a second one exits
    quietly with status 0 and draws nothing; another ledger has its own.
    Break: skip the mutex -> the second tray runs on -> timeout -> red."""
    home = str(tmp_path / "ledger")
    first, handle = tray_windows.acquire_single_instance(home)
    assert first and handle is not None
    env = {**os.environ, "SELF_LEARN_HOME": home, "SELF_LEARN_UI_CLI_BIN": str(tmp_path / "none.exe")}
    try:
        second = subprocess.run([sys.executable, "-m", "self_learn_ui.tray_windows"], env=env,
                                capture_output=True, text=True, timeout=60)
        assert second.returncode == 0 and "already runs" in second.stderr, second.stderr[-500:]
        probe = "import sys; from self_learn_ui import tray_windows as t; print(t.acquire_single_instance(sys.argv[1])[0])"
        other = subprocess.run([sys.executable, "-c", probe, str(tmp_path / "other")], capture_output=True,
                               text=True, timeout=60)
        assert other.stdout.strip() == "True", "another ledger has its own tray"
        same = subprocess.run([sys.executable, "-c", probe, home], capture_output=True, text=True, timeout=60)
        assert same.stdout.strip() == "False"
    finally:
        import win32api

        win32api.CloseHandle(handle)
    again = subprocess.run([sys.executable, "-c", probe, home], capture_output=True, text=True, timeout=60)
    assert again.stdout.strip() == "True", "the name is free once the first tray ends"
    assert tray_windows.instance_name(home).startswith("Local\\self-learn-trayicon-")


@windows
def test_windows_a_tray_that_cannot_make_its_mutex_does_not_start(tmp_path):
    """Another kind of object already holds the mutex's name, so the mutex
    cannot be made: the tray ends at once (status 1, one log line) instead of
    running a second, unprotected tray. Positive control: once the name is
    free, the mutex is made. Break: start anyway -> the tray runs on ->
    timeout -> red."""
    import win32api
    import win32event

    home = str(tmp_path / "ledger")
    squatter = win32event.CreateEvent(None, False, False, tray_windows.instance_name(home))
    env = {**os.environ, "SELF_LEARN_HOME": home, "SELF_LEARN_UI_CLI_BIN": str(tmp_path / "none.exe")}
    try:
        res = subprocess.run([sys.executable, "-m", "self_learn_ui.tray_windows"], env=env,
                             capture_output=True, text=True, timeout=60)
        assert res.returncode == 1 and "not starting" in res.stderr, res.stderr[-500:]
    finally:
        win32api.CloseHandle(squatter)
    first, handle = tray_windows.acquire_single_instance(home)
    assert first, "positive control: a free name gives a mutex"
    win32api.CloseHandle(handle)


_CONSOLE_SCRIPT = textwrap.dedent('''\
    import json, sys
    from self_learn.primitives import procs
    from self_learn_ui import open_windows as o
    out = {}
    first = o.ensure_hidden_console()
    out["attached"] = {"state": first.state, "helper_alive": procs.process_identity(first.helper_pid) is not None}
    import pywintypes, win32console
    win32console.FreeConsole()

    def refuse(pid):
        raise pywintypes.error(5, "AttachConsole", "Access is denied.")

    win32console.AttachConsole = refuse
    o.HIDDEN_CONSOLE_SECS = 0.5
    second = o.ensure_hidden_console()
    out["failed"] = {"state": second.state, "helper_alive": procs.process_identity(second.helper_pid) is not None}
    with open(sys.argv[1], "w", encoding="utf-8") as fh:
        json.dump(out, fh)
''')


@windows
def test_windows_the_console_helper_is_ended_whether_or_not_the_attach_worked(tmp_path):
    """A GUI process (``pythonw``) gets its console without a window, and the
    helper that lent it is ended at once; when attaching fails, the helper is
    ended too and the result says so (callers then start no console child).
    Break: leave the helper to end by itself -> it is still alive -> red."""
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    script = tmp_path / "console.py"
    script.write_text(_CONSOLE_SCRIPT, encoding="utf-8")
    result = tmp_path / "console.json"
    subprocess.run([str(pythonw), str(script), str(result)], timeout=120)
    out = json.loads(result.read_text(encoding="utf-8"))
    assert out["attached"] == {"state": "attached", "helper_alive": False}, out
    assert out["failed"] == {"state": "failed", "helper_alive": False}, out


@windows
def test_windows_the_token_is_read_only_from_where_the_server_would_write_it(tmp_path, monkeypatch):
    """A token file in a folder others may read is not read (the checks the
    server makes before writing one). Positive control: the token the server's
    own writer puts in its private folder is read. Break: read whatever file
    is there -> red."""
    from self_learn_ui import middleware

    shared = tmp_path / "shared"
    shared.mkdir()
    subprocess.run(["icacls", str(shared), "/grant", "*S-1-1-0:(OI)(CI)R"], check=True, capture_output=True,
                   timeout=60)
    (shared / "ui-token").write_text("planted-token-value", encoding="utf-8")
    assert open_windows.WindowsOps().read_token(shared / "ui-token") == ""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "rt"))
    path = middleware.write_token_file("a" * 43)
    assert open_windows.WindowsOps().read_token(path) == "a" * 43


#: The installed CLI in the desktop's rollback profile: ``desktop`` switched
#: off in that child only (it is on since S-197), so the real
#: dispatcher refuses ``attention`` as it did before the switch-on.
_ROLLBACK_CLI = textwrap.dedent("""\
    import sys
    from self_learn.primitives import capabilities
    capabilities.AVAILABLE["desktop"] = False
    from self_learn import cli
    sys.exit(cli.main(sys.argv[1:]))
""")


@windows
def test_windows_real_cli_refusal_shows_broken_with_the_reason(tray, monkeypatch):
    """The real CLI refusing ``attention`` (the desktop's rollback profile):
    the icon is "broken" and the tooltip says why (never a crash, never a
    quiet idle). The switched-on states are ``test_windows_tray_e2e.py``'s."""
    shim = tray.tmp / "rollback_cli.py"
    shim.write_text(_ROLLBACK_CLI, encoding="utf-8")
    monkeypatch.setenv("SELF_LEARN_UI_CLI_BIN", json.dumps([str(_SCRIPTS / "python.exe"), str(shim)]))
    out = tray.pure("poll")
    assert out["view"]["state"] == "broken"
    assert "unavailable in Windows capture mode (exit 1)" in out["view"]["tooltip_description"]
    assert "unavailable in Windows capture mode" in out["view"]["tooltip"]


@windows
def test_windows_every_icon_loads_with_pillow():
    from PIL import Image

    for state in tray_windows.STATES:
        with Image.open(tray_windows.ICON_DIR / f"self-learn-tray-{state}.png") as img:
            img.load()
            assert img.size == (64, 64) and img.mode == "RGBA"
            assert img.getbbox() is not None, f"{state}: the icon draws something"


_ICON_SCRIPT = textwrap.dedent('''\
    import ctypes, faulthandler, json, os, sys, threading, time
    from ctypes import wintypes
    out_path = sys.argv[1]
    out = {}
    stacks = open(out_path + ".stacks", "w")
    faulthandler.dump_traceback_later(80, exit=True, file=stacks)
    sys.stderr = open(out_path + ".stderr", "w", buffering=1, encoding="utf-8")

    def save():
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(out, fh)

    def waited(cond, secs=20):
        end = time.monotonic() + secs
        while time.monotonic() < end:
            if cond():
                return True
            time.sleep(0.05)
        return False

    try:
        from self_learn.primitives import procs
        from self_learn_ui import tray_windows as t
        shell32 = ctypes.WinDLL("shell32")
        user32 = ctypes.WinDLL("user32")

        class IDENT(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
                        ("guidItem", ctypes.c_byte * 16)]

        def on_screen(native):
            # Only for an icon drawn on the taskbar; one in the overflow fails.
            ident = IDENT(ctypes.sizeof(IDENT), native._hwnd, 0)
            rect = wintypes.RECT()
            return shell32.Shell_NotifyIconGetRect(ctypes.byref(ident), ctypes.byref(rect)) == 0

        def shown(native):
            # NIM_MODIFY changing nothing succeeds only for an icon the
            # notification area holds, wherever it is drawn. pystray 0.19.5
            # passes its id as `hID`, a field NOTIFYICONDATAW does not have,
            # so every icon it adds has the id 0 on its own window.
            from pystray._util import win32 as w
            data = w.NOTIFYICONDATAW(cbSize=ctypes.sizeof(w.NOTIFYICONDATAW), hWnd=native._hwnd, uID=0, uFlags=0)
            return bool(w.Shell_NotifyIcon(w.NIM_MODIFY, data))

        out["taskbar"] = bool(user32.FindWindowW("Shell_TrayWnd", None))
        held = {}

        def drive(icon):
            held["icon"] = icon
            out["hidden_console"] = icon.console.state
            out["helper_gone"] = procs.process_identity(icon.console.helper_pid) is None

            def go():
                native = icon.icon
                try:
                    out["visible"] = waited(lambda: native.visible and native._hwnd)
                    out["first_poll"] = waited(
                        lambda: icon.tray.published()[0]["tooltip_title"] != "self-learn: checking…")
                    out["shown"] = shown(native)
                    out["on_screen"] = on_screen(native)
                    out["title"] = native.title
                    out["menu"] = [str(i) for i in native.menu.items]
                    native._update_menu()
                    out["menu_built"] = bool(native._menu_handle)
                    # A left click as the notification area reports it to the icon's window.
                    user32.PostMessageW(native._hwnd, 0x400 + 11, 0, 0x0202)
                    log = os.environ["FAKE_LOG"] + ".opener"
                    out["clicked"] = waited(lambda: os.path.exists(log) and "--page" in open(log).read())
                    save()
                except BaseException:
                    import traceback
                    out["setup_error"] = traceback.format_exc()
                    save()
                finally:
                    icon.clicked("quit", None, None)  # exactly what the menu's Quit item does

            threading.Thread(target=go, name="test-driver", daemon=True).start()

        out["rc"] = t.run_windows(3600, on_started=drive)  # the production start and shutdown
        out["ran_to_quit"] = True
        out["gone"] = not shown(held["icon"].icon)
        out["loop_alive"] = any(th.name == "tray-loop" and th.is_alive() for th in threading.enumerate())
    except BaseException:
        import traceback
        out["error"] = traceback.format_exc()
    save()
    stacks.close()
    sys.exit(0)
''')

_CONTROL_SCRIPT = textwrap.dedent('''\
    import sys
    from self_learn.primitives import procs
    procs.run_bounded([sys.executable.replace("pythonw.exe", "python.exe"), sys.argv[1], "control"], timeout=60)
''')


@windows
def test_windows_real_tray_icon_is_made_clicked_and_removed_without_console_windows(tray):
    """The real tray as the GUI program runs it (``pythonw.exe``, no console,
    ``run_windows``: the mutex, the console without a window, the loop thread,
    the icon), driven from outside its threads: it polls the stand-in CLI, is
    in the notification area (the runner has a taskbar), builds its menu,
    opens the inbox through the opener on a left click delivered to its
    window, and on the menu's Quit stops its loop, removes the icon and
    returns 0. The console helper is gone; the poll's child sees no visible
    console window. Control: a GUI process without the hidden console gives
    its console child a visible window. Breaks: no ``ensure_hidden_console``
    -> red; no default item -> ``clicked`` red."""
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    assert pythonw.is_file()
    consoles = tray.tmp / "consoles.jsonl"
    env = {**os.environ, "FAKE_CONSOLE_LOG": str(consoles)}
    cli = json.loads(os.environ["SELF_LEARN_UI_CLI_BIN"])[1]

    control = tray.tmp / "control.py"
    control.write_text(_CONTROL_SCRIPT, encoding="utf-8")
    subprocess.run([str(pythonw), str(control), cli], env=env, timeout=120)
    assert _wait(lambda: consoles.exists() and consoles.read_text().strip(), 30)
    control_seen = json.loads(consoles.read_text().splitlines()[0])
    consoles.unlink()

    script = tray.tmp / "icon.py"
    script.write_text(_ICON_SCRIPT, encoding="utf-8")
    result = tray.tmp / "icon.json"
    try:
        run = subprocess.run([str(pythonw), str(script), str(result)], env=env, timeout=120)
    finally:
        print("icon script so far:", result.read_text(encoding="utf-8") if result.exists() else "(nothing)")
        for suffix in ("stacks", "stderr"):
            extra = Path(f"{result}.{suffix}")
            print(f"icon script {suffix}:", extra.read_text(encoding="utf-8") if extra.exists() else "(none)")
    out = json.loads(result.read_text(encoding="utf-8"))
    print(json.dumps({"control_child_console": control_seen, "icon": out}))
    assert "error" not in out and "setup_error" not in out, out
    assert run.returncode == 0 and out["ran_to_quit"] and out["rc"] == 0
    assert out["taskbar"] and out["visible"], "the runner has a notification area and the icon was made"
    assert out["first_poll"] and out["title"] == "self-learn: nothing needs you"
    assert out["menu_built"] and "Open the inbox" in out["menu"] and "Restart the web UI" in out["menu"]
    assert out["clicked"], "a left click did not open the inbox"
    assert tray.opener_argv() == ["--page", "/inbox"]
    assert out["shown"], "the icon is in the notification area"
    assert out["gone"], "the icon is removed when the tray quits"
    assert not out["loop_alive"], "the loop thread ended"
    assert out["hidden_console"] == "attached" and out["helper_gone"]
    seen = [json.loads(line) for line in consoles.read_text().splitlines()]
    assert seen and not any(s["visible"] for s in seen), seen
    assert control_seen["visible"], "control: a GUI process's console child gets a visible console window"
