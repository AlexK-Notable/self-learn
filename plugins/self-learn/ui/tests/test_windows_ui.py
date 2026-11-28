"""The web UI server on native Windows (S-NEXT-w8-ui).

What runs where:

- Everywhere: the Windows override parsing (a pure function), the check
  that the UI's child-process sites now call the process interface with the
  arguments they used to pass ``create_subprocess_exec`` (compared with the
  frozen pre-move excerpts the CLI's differential tests also read), the
  idle fallback's server registry, and a real server that ends itself on
  idle with exit status 0.
- Windows only (GitHub's ``windows-latest`` runner, the ``windows-canary``
  job): the token in a private folder, a real server started from the
  installed ``self-learn-ui.exe`` on loopback (token and cookie exchange, a
  page, the Host checks with ``localhost`` and ``::1``, a server-sent
  refresh after a real ``self-learn teach`` commit, an action that runs a
  stand-in CLI and reports its result), the ask runner's soft stop (a stop
  request the child honours) and hard stop after the grace with a
  grandchild holding stderr open, the verb runner's watchdog and
  cancellation, the read helpers through ``run_bounded``, the inbox reply
  file, and one page in Playwright's headless Chromium.

No test makes a model call: every child is a stand-in script.
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import queue
import socket
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from self_learn_ui import idle
from self_learn_ui.runner import (
    SELF_LEARN_BIN_ENV,
    CliOverrideError,
    windows_argv_prefix,
)

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows UI contract")
linux = pytest.mark.skipif(sys.platform == "win32", reason="POSIX UI contract")

_UI_SRC = Path(__file__).resolve().parents[1] / "src" / "self_learn_ui"
_BEFORE = Path(__file__).resolve().parents[2] / "cli" / "tests" / "fixtures" / "ui-before-owned-children"
_FAKE_SELF_LEARN = Path(__file__).parent / "fixtures" / "fake_self_learn.py"
_SCRIPTS = Path(sys.executable).parent

#: SIDs a private folder may name: SYSTEM and the administrators (plus the user).
_SYSTEM_SID = "S-1-5-18"
_ADMINS_SID = "S-1-5-32-544"


# ------------------------------------------------------------------ helpers


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for_port(proc: subprocess.Popen, port: int, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate(timeout=5)
            raise AssertionError(f"server exited early (rc={proc.returncode})\n{out}\n{err}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.1)
    raise AssertionError(f"server never opened 127.0.0.1:{port} within {timeout}s")


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def _kill_tree(proc: subprocess.Popen, port: int | None = None) -> None:
    """End a server started for a test and everything under it (Windows:
    ``taskkill /T``; the server's own job takes its children with it)."""
    if proc.poll() is None:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True,
                           timeout=30)
        else:
            proc.kill()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        pytest.fail("the test server did not end")
    if port is not None:
        deadline = time.monotonic() + 15
        while _port_open(port) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not _port_open(port), "a server process outlived its launcher"


def _base_env(tmp_path: Path, home: Path, port: int) -> dict[str, str]:
    env = dict(os.environ)
    env["SELF_LEARN_HOME"] = str(home)
    env["XDG_CACHE_HOME"] = str(tmp_path / "server-cache")
    env["SELF_LEARN_UI_PORT"] = str(port)
    # The Windows default: no runtime folder, so the token lands under the
    # per-ledger cache, inside its private folder.
    env.pop("XDG_RUNTIME_DIR", None)
    env.pop("SELF_LEARN_UI_IDLE_EXIT_SECONDS", None)
    env.pop("INVOCATION_ID", None)
    env.update(GIT_AUTHOR_NAME="UI Test", GIT_COMMITTER_NAME="UI Test",
               GIT_AUTHOR_EMAIL="ui-test@example.invalid", GIT_COMMITTER_EMAIL="ui-test@example.invalid",
               GIT_TERMINAL_PROMPT="0")
    return env


def _init_ledger(home: Path, env: dict[str, str]) -> None:
    code = "import sys; from pathlib import Path; from self_learn import ledger; ledger.init_home(Path(sys.argv[1]))"
    done = subprocess.run([sys.executable, "-c", code, str(home)], env=env, capture_output=True,
                          text=True, timeout=120)
    assert done.returncode == 0, done.stderr


def _pid_alive(pid: int) -> bool:
    from self_learn.primitives import procs

    return procs.pid_alive(pid)


def _wait_for_pids(path: Path, count: int, timeout: float = 30.0) -> list[int]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            pids = [int(x) for x in path.read_text(encoding="utf-8").split()]
            if len(pids) >= count:
                return pids
        time.sleep(0.05)
    raise AssertionError(f"{path} never listed {count} PIDs")


async def _await_pids(path: Path, count: int, timeout: float = 30.0) -> list[int]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            pids = [int(x) for x in path.read_text(encoding="utf-8").split()]
            if len(pids) >= count:
                return pids
        await asyncio.sleep(0.05)
    raise AssertionError(f"{path} never listed {count} PIDs")


async def _await_gone(pids: list[int], timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while any(_pid_alive(p) for p in pids) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert not [p for p in pids if _pid_alive(p)], "a stopped child's tree outlived the stop"


#: A stand-in for a command that never honours a stop: it records its own
#: PID and a grandchild's, the grandchild holding its stderr open, then waits.
_STUBBORN = textwrap.dedent("""
    import os, subprocess, sys, time
    grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=sys.stderr)
    with open(os.environ["STANDIN_PIDS"], "w", encoding="utf-8") as fh:
        fh.write(f"{os.getpid()} {grandchild.pid}\\n")
    print('{"ev": "start"}', flush=True)
    time.sleep(120)
""")

#: A stand-in ``ask``: it watches for a stop request exactly as the real
#: verb does on Windows (``stop_request.watch``) and ends the turn with the
#: verb's interrupted event and exit status 7 when one arrives.
_HONOURS_STOP = textwrap.dedent("""
    import json, os, sys, time
    from self_learn import stop_request

    def out(event):
        sys.stdout.write(json.dumps(event) + "\\n")
        sys.stdout.flush()

    def on_stop(signum, frame):
        out({"ev": "error", "code": "interrupted", "message": "stopped by you", "fix": None})
        os._exit(7)

    stop_request.watch(on_stop)
    with open(os.environ["STANDIN_PIDS"], "w", encoding="utf-8") as fh:
        fh.write(f"{os.getpid()}\\n")
    out({"ev": "start"})
    # Short sleeps, as a working command runs bytecode: on Windows a raised
    # SIGBREAK runs its handler only once the main thread runs Python again,
    # and one long sleep is woken by Ctrl+C alone.
    for _ in range(1200):
        time.sleep(0.1)
""")


def _script(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


# ------------------------------------------------- override parsing (pure)


def test_windows_override_is_an_explicit_program_never_shell_split(tmp_path, monkeypatch):
    """The Windows rules for ``SELF_LEARN_UI_CLI_BIN``: a JSON array of
    strings, or one program path taken whole; batch shims refused."""
    spaced = r"C:\Program Files\self learn\self-learn.exe"
    assert windows_argv_prefix({SELF_LEARN_BIN_ENV: spaced}) == [spaced]
    pair = [r"C:\venv\Scripts\python.exe", r"C:\t\fake self-learn.py"]
    assert windows_argv_prefix({SELF_LEARN_BIN_ENV: json.dumps(pair)}) == pair
    for shim in (r"C:\x\self-learn.cmd", r"C:\x\self-learn.BAT", r"C:\x\self-learn.cmd. ",
                 json.dumps([r"C:\x\run.bat", "a"])):
        with pytest.raises(CliOverrideError, match="batch shim"):
            windows_argv_prefix({SELF_LEARN_BIN_ENV: shim})
    for bad in ("[not json", "[]", '[""]', '["a", 3]', '[{"a": 1}]'):
        with pytest.raises(CliOverrideError):
            windows_argv_prefix({SELF_LEARN_BIN_ENV: bad})

    # No override: the self-learn.exe beside this interpreter, else the bare
    # name (looked up on PATH only by the process interface).
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    monkeypatch.setattr(sys, "executable", str(scripts / "python.exe"))
    assert windows_argv_prefix({"PATH": str(tmp_path)}) == ["self-learn"]
    (scripts / "self-learn.exe").write_bytes(b"MZ")
    assert windows_argv_prefix({}) == [str(scripts / "self-learn.exe")]


@windows
def test_windows_resolution_goes_through_the_windows_rules(monkeypatch):
    from self_learn_ui import ledger
    from self_learn_ui.runner import resolve_self_learn_argv_prefix

    prefix = [sys.executable, str(_FAKE_SELF_LEARN)]
    assert resolve_self_learn_argv_prefix({SELF_LEARN_BIN_ENV: json.dumps(prefix)}) == prefix
    # A path with a space is one program, never split.
    assert resolve_self_learn_argv_prefix({SELF_LEARN_BIN_ENV: r"C:\a b\self-learn.exe"}) == [
        r"C:\a b\self-learn.exe"]
    monkeypatch.setenv(SELF_LEARN_BIN_ENV, json.dumps(prefix))
    read = ledger._invoke_json(["list", "--json"], home=Path(os.environ["SELF_LEARN_HOME"]))
    assert read.error is None and read.data == {}


# ------------------------------------- the move onto the process interface


def _calls(tree: ast.AST, names: tuple[str, ...]) -> list[ast.Call]:
    found = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and ast.unparse(n.func) in names]
    return sorted(found, key=lambda n: (n.lineno, n.col_offset))  # source order


def _shape(call: ast.Call, *, drop: str | None = None) -> tuple[list[str], dict[str, str]]:
    return ([ast.unparse(a) for a in call.args],
            {k.arg: ast.unparse(k.value) for k in call.keywords if k.arg != drop})


@pytest.mark.parametrize("name", ["runner.py", "ask_runner.py"])
def test_every_spawn_moved_onto_owned_children_with_its_arguments(name):
    """Each ``create_subprocess_exec`` the UI made (frozen at the base commit)
    is now ``procs.async_owned_child`` with the same positional arguments and
    keywords, less ``start_new_session=True``, which the interface's POSIX
    side passes itself (the CLI's ``test_async_copy_matches_each_ui_spawn``
    proves that side equals these calls)."""
    before = ast.parse((_BEFORE / f"{name}.txt").read_text(encoding="utf-8"))
    after = ast.parse((_UI_SRC / name).read_text(encoding="utf-8"))
    old = _calls(before, ("create_subprocess_exec", "asyncio.create_subprocess_exec"))
    new = _calls(after, ("procs.async_owned_child",))
    assert len(old) == {"runner.py": 1, "ask_runner.py": 3}[name]
    for call in old:
        assert ast.unparse([k for k in call.keywords if k.arg == "start_new_session"][0].value) == "True"
    assert [_shape(c, drop="start_new_session") for c in old] == [_shape(c) for c in new]
    assert not _calls(after, ("create_subprocess_exec", "asyncio.create_subprocess_exec"))
    assert not _calls(after, ("os.killpg", "os.kill", "os.getpgid"))


def test_stops_moved_onto_terminate_owned_with_the_matching_wait_rule():
    """The verb runner's stop ignores a lost SIGKILL (returns); the ask
    runner's always waits again: ``wait_after_lost_kill`` says which."""
    runner = ast.parse((_UI_SRC / "runner.py").read_text(encoding="utf-8"))
    ask = ast.parse((_UI_SRC / "ask_runner.py").read_text(encoding="utf-8"))
    assert [_shape(c) for c in _calls(runner, ("procs.terminate_owned",))] == [
        (["proc"], {"kill_grace": "kill_grace", "wait_after_lost_kill": "wait_after_lost_kill",
                    "soft_request": "soft_request"}),
        (["proc"], {"kill_grace": "kill_grace"}),
    ]
    assert [_shape(c) for c in _calls(ask, ("procs.terminate_owned",))] == [
        (["proc"], {"kill_grace": "self._kill_grace", "wait_after_lost_kill": "True"}),
    ]


@linux
async def test_posix_verb_spawn_reaches_create_subprocess_exec_with_a_new_session(monkeypatch, tmp_path):
    """On POSIX the verb runner still makes the very call it made before:
    a spy on ``asyncio.create_subprocess_exec`` intercepts it."""
    from self_learn_ui.runner import RealRunner

    seen = []

    class _Proc:
        pid, returncode = 4242, 0

        async def communicate(self):
            return b"{}", b""

    async def spy(*args, **kwargs):
        seen.append((args, kwargs))
        return _Proc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    runner = RealRunner(home=tmp_path, argv_prefix=["self-learn"], env={"PATH": "/usr/bin"})
    result = await runner.run(["push"])
    assert result.ok
    [(args, kwargs)] = seen
    assert args == ("self-learn", "push")
    assert kwargs == {"env": {"PATH": "/usr/bin", "SELF_LEARN_HOME": str(tmp_path)}, "stdin": None,
                      "stdout": asyncio.subprocess.PIPE, "stderr": asyncio.subprocess.PIPE,
                      "start_new_session": True}


# --------------------------------------------------------------- idle exit


class _FakeServer:
    should_exit = False


def test_idle_fallback_sets_should_exit_on_registered_servers():
    """The Windows fallback never signals: it sets the flag uvicorn's own
    loop reads. Without a server it logs and returns."""
    idle._windows_exit()  # nothing registered: no error, no exit
    server = _FakeServer()
    idle.register_server(server)
    try:
        idle._windows_exit()
        assert server.should_exit is True
    finally:
        idle._SERVERS.discard(server)


@windows
def test_windows_default_exit_does_not_signal_this_process():
    server = _FakeServer()
    idle.register_server(server)
    try:
        idle.default_exit()  # on POSIX this would SIGTERM the test process
        assert server.should_exit is True
    finally:
        idle._SERVERS.discard(server)


_IDLE_SERVE = textwrap.dedent("""
    import functools, sys
    from self_learn_ui import app as app_module

    # Sample every 0.2 s instead of every 30 s; everything else is the real
    # serve path (the real should_exit callback, the real uvicorn server).
    app_module.IdleMonitor = functools.partial(app_module.IdleMonitor, sample_seconds=0.2)
    from self_learn_ui.cli import main

    sys.exit(main(["serve"]))
""")


def test_idle_shutdown_ends_the_real_server_with_status_zero(tmp_path, monkeypatch):
    from self_learn.serve import cache_dir_readonly

    home = tmp_path / "ledger"
    port = _free_port()
    env = _base_env(tmp_path, home, port)
    _init_ledger(home, env)
    env["SELF_LEARN_UI_IDLE_EXIT_SECONDS"] = "1"
    proc = subprocess.Popen([sys.executable, str(_script(tmp_path, "idle_serve.py", _IDLE_SERVE))],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        _wait_for_port(proc, port)
        opened = time.monotonic()
        out, err = proc.communicate(timeout=60)
    except BaseException:
        _kill_tree(proc)
        raise
    assert proc.returncode == 0, err
    assert time.monotonic() - opened < 50
    assert not _port_open(port)
    monkeypatch.setenv("XDG_CACHE_HOME", env["XDG_CACHE_HOME"])
    log = (cache_dir_readonly(home) / "ui.log").read_text(encoding="utf-8")
    assert "clean self-exit" in log, log


# ------------------------------------------------------------ Windows token


def _acl(path: Path) -> tuple[str, bool, set[str]]:
    import win32security

    info = win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION
    sd = win32security.GetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT, info)
    protected = bool(sd.GetSecurityDescriptorControl()[0] & win32security.SE_DACL_PROTECTED)
    dacl = sd.GetSecurityDescriptorDacl()
    sids = {win32security.ConvertSidToStringSid(dacl.GetAce(i)[2]) for i in range(dacl.GetAceCount())}
    return win32security.ConvertSidToStringSid(sd.GetSecurityDescriptorOwner()), protected, sids


def _user_sid() -> str:
    import win32api
    import win32con
    import win32security

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        return win32security.ConvertSidToStringSid(
            win32security.GetTokenInformation(token, win32security.TokenUser)[0])
    finally:
        win32api.CloseHandle(token)


def _assert_private_folder_and_file(folder: Path, file: Path) -> None:
    user = _user_sid()
    allowed = {user, _SYSTEM_SID, _ADMINS_SID}
    owner, protected, sids = _acl(folder)
    assert (owner, protected) == (user, True), (owner, protected)
    assert user in sids and sids <= allowed, sids
    _owner, _protected, file_sids = _acl(file)
    assert user in file_sids and file_sids <= allowed, file_sids


@windows
def test_windows_token_is_written_in_a_private_folder_under_the_runtime_root(tmp_path, monkeypatch):
    from self_learn.primitives import names
    from self_learn.serve import cache_dir_readonly

    from self_learn_ui.middleware import resolve_token_path, write_token_file

    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    expected = names.runtime_root(fallback=cache_dir_readonly) / "ui" / "ui-token"
    assert resolve_token_path() == expected
    assert write_token_file("first") == expected
    assert write_token_file("second") == expected  # a restart replaces it
    assert expected.read_text(encoding="utf-8") == "second"
    _assert_private_folder_and_file(expected.parent, expected)

    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "runtime"))
    assert resolve_token_path() == tmp_path / "runtime" / "self-learn" / "ui" / "ui-token"


@windows
def test_windows_token_refuses_a_folder_others_can_read(tmp_path, monkeypatch):
    import ntsecuritycon
    import win32security

    from self_learn_ui.middleware import resolve_token_path, write_token_file

    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    folder = resolve_token_path().parent
    folder.mkdir(parents=True)
    info = win32security.DACL_SECURITY_INFORMATION
    sd = win32security.GetNamedSecurityInfo(str(folder), win32security.SE_FILE_OBJECT, info)
    dacl = sd.GetSecurityDescriptorDacl()
    users = win32security.ConvertStringSidToSid("S-1-5-32-545")
    dacl.AddAccessAllowedAce(win32security.ACL_REVISION, ntsecuritycon.FILE_GENERIC_READ, users)
    win32security.SetNamedSecurityInfo(str(folder), win32security.SE_FILE_OBJECT, info, None, None,
                                       dacl, None)
    assert "S-1-5-32-545" in _acl(folder)[2]  # control: the folder really is readable by Users
    with pytest.raises(PermissionError):
        write_token_file("secret")
    assert not (folder / "ui-token").exists()


@windows
def test_windows_reply_file_is_private(tmp_path, monkeypatch):
    from self_learn import attention as sl_attention

    from self_learn_ui import inbox_routes

    home = tmp_path / "ledger"
    home.mkdir()
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        env=SimpleNamespace(self_learn_home=home))))
    path = inbox_routes._reply_file(request, "yes, go ahead")  # type: ignore[arg-type]
    assert path.parent == Path(sl_attention.cache_dir(home)) / "ui"
    assert path.read_text(encoding="utf-8") == "yes, go ahead"
    _assert_private_folder_and_file(path.parent, path)


# ------------------------------------------- Windows children: runner, ask


@windows
async def test_windows_verb_watchdog_stops_the_tree_and_reports_a_kill(tmp_path, monkeypatch):
    from self_learn_ui.runner import RealRunner

    pids_file = tmp_path / "pids"
    monkeypatch.setenv("STANDIN_PIDS", str(pids_file))
    runner = RealRunner(home=tmp_path, argv_prefix=[sys.executable, str(_script(
        tmp_path, "stubborn.py", _STUBBORN))], verb_timeout=3.0, kill_grace=1.0)
    started = time.monotonic()
    result = await runner.run(["push"])
    elapsed = time.monotonic() - started
    pids = _wait_for_pids(pids_file, 2)
    assert result.exit_code == -9, result  # Linux's SIGKILL status, as the page reads it
    assert "exceeded 3.0s and was terminated" in result.stderr
    assert elapsed < 20, elapsed  # the grandchild's open stderr did not hold it up
    await _await_gone(pids)


@windows
async def test_windows_cancelled_verb_takes_its_tree(tmp_path, monkeypatch):
    from self_learn_ui.runner import RealRunner

    pids_file = tmp_path / "pids"
    monkeypatch.setenv("STANDIN_PIDS", str(pids_file))
    runner = RealRunner(home=tmp_path, argv_prefix=[sys.executable, str(_script(
        tmp_path, "stubborn.py", _STUBBORN))], kill_grace=1.0)
    task = asyncio.ensure_future(runner.run(["push"]))
    pids = await _await_pids(pids_file, 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=30)
    await _await_gone(pids)
    assert not runner.busy


@windows
async def test_windows_verb_result_reaches_the_runner(tmp_path):
    from self_learn_ui.runner import RealRunner

    log = tmp_path / "calls.jsonl"
    runner = RealRunner(home=tmp_path / "ledger", argv_prefix=[sys.executable, str(_FAKE_SELF_LEARN)],
                        env=dict(os.environ, FAKE_SELF_LEARN_LOG=str(log), FAKE_SELF_LEARN_EXIT_CODE="3",
                                 FAKE_SELF_LEARN_STDERR="self-learn: refused here"))
    result = await runner.run(["reject", "lrn-aa000001"])
    assert (result.exit_code, result.stderr.strip()) == (3, "self-learn: refused here")
    [entry] = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert entry["argv"] == ["reject", "lrn-aa000001"] and entry["home"] == str(tmp_path / "ledger")


def _ask_runner(tmp_path: Path, script: Path, published: list, *, kill_grace: float):
    from self_learn_ui.ask_runner import RealAskRunner

    return RealAskRunner(home=tmp_path / "ledger", publish=published.append,
                         argv_prefix=[sys.executable, str(script)], ask_timeout=600.0,
                         kill_grace=kill_grace)


_ITEM = "att-0123456789ab"


async def _until(predicate, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.05)


@windows
async def test_windows_ask_stop_is_soft_first(tmp_path, monkeypatch):
    """The person's Stop reaches a child that watches for stop requests: it
    ends the turn itself (its interrupted event, exit 7) long before the
    hard stop the grace would bring."""
    pids_file = tmp_path / "pids"
    monkeypatch.setenv("STANDIN_PIDS", str(pids_file))
    published: list[dict] = []
    runner = _ask_runner(tmp_path, _script(tmp_path, "honours.py", _HONOURS_STOP), published,
                         kill_grace=20.0)
    assert await runner.start(_ITEM, "why?") is None
    await _until(lambda: any(e.get("ev") == "start" for e in published))
    started = time.monotonic()
    assert await runner.stop(_ITEM) is True
    await _until(lambda: any(e.get("ev") == "end" for e in published))
    assert time.monotonic() - started < 15, "the stop waited for the hard stop"
    errors = [e for e in published if e.get("ev") == "error"]
    assert [(e["code"], e["message"]) for e in errors] == [("interrupted", "stopped by you")]
    assert [e["exit"] for e in published if e.get("ev") == "end"] == [7]
    await _await_gone(_wait_for_pids(pids_file, 1))


@windows
async def test_windows_ask_stop_turns_hard_after_the_grace(tmp_path, monkeypatch):
    """A child that ignores the stop request, with a grandchild holding its
    stderr open: after the grace the job ends them both, and the turn reads
    as interrupted with Linux's SIGKILL status."""
    pids_file = tmp_path / "pids"
    monkeypatch.setenv("STANDIN_PIDS", str(pids_file))
    published: list[dict] = []
    runner = _ask_runner(tmp_path, _script(tmp_path, "stubborn.py", _STUBBORN), published,
                         kill_grace=1.0)
    assert await runner.start(_ITEM, "why?") is None
    pids = await _await_pids(pids_file, 2)
    await _until(lambda: any(e.get("ev") == "start" for e in published))
    started = time.monotonic()
    assert await runner.stop(_ITEM) is True
    await _until(lambda: any(e.get("ev") == "end" for e in published))
    assert 0.9 <= time.monotonic() - started < 20
    errors = [e for e in published if e.get("ev") == "error"]
    assert [e["code"] for e in errors] == ["interrupted"], errors
    assert [e["exit"] for e in published if e.get("ev") == "end"] == [-9]
    assert not runner.busy
    await _await_gone(pids)


# -------------------------------------------------- Windows read helpers


@windows
def test_windows_read_helper_is_bounded_and_takes_its_tree(tmp_path, monkeypatch):
    from self_learn_ui import ledger

    pids_file = tmp_path / "pids"
    monkeypatch.setenv("STANDIN_PIDS", str(pids_file))
    script = _script(tmp_path, "stubborn.py", _STUBBORN)
    monkeypatch.setenv(SELF_LEARN_BIN_ENV, json.dumps([sys.executable, str(script)]))
    started = time.monotonic()
    code, out, err = ledger._run_cli(["status"], home=tmp_path, env=None, timeout=2.0)
    assert (code, out) == (None, "") and "timed out after 2s" in err
    assert time.monotonic() - started < 20
    pids = _wait_for_pids(pids_file, 2)
    asyncio.run(_await_gone(pids))


# --------------------------------------------------- Windows live server


class _Server(SimpleNamespace):
    base: str
    port: int
    token: str
    home: Path
    env: dict


def _start_server(tmp_path: Path, home: Path, env: dict[str, str]) -> tuple[subprocess.Popen, str]:
    """``self-learn-ui.exe serve``, the installed console script, and the
    token it wrote (found through ``self-learn-ui.exe paths --json``, the
    verb the opener reads)."""
    exe = _SCRIPTS / "self-learn-ui.exe"
    assert exe.is_file(), exe
    paths = json.loads(subprocess.run([str(exe), "paths", "--json"], env=env, capture_output=True,
                                      text=True, timeout=60, check=True).stdout)
    token_path = Path(paths["token_path"])
    assert token_path.parent.name == "ui" and token_path.name == "ui-token"
    proc = subprocess.Popen([str(exe), "serve"], env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)  # type: ignore[attr-defined]
    try:
        _wait_for_port(proc, int(env["SELF_LEARN_UI_PORT"]))
        deadline = time.monotonic() + 15
        while not (token_path.exists() and token_path.stat().st_size) and time.monotonic() < deadline:
            time.sleep(0.05)
        token = token_path.read_text(encoding="utf-8").strip()
        assert token
        _assert_private_folder_and_file(token_path.parent, token_path)
    except BaseException:
        _kill_tree(proc)
        raise
    return proc, token


def _teach(env: dict[str, str], fact: str) -> None:
    done = subprocess.run([str(_SCRIPTS / "self-learn.exe"), "teach", "--user", "--json", "--fact", fact],
                          env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr


@pytest.fixture(scope="module")
def live_server(tmp_path_factory):
    """One real server for the module: a ledger with one lesson already in
    its user bucket (so the refresh watcher has a folder to watch), the real
    CLI resolved beside the interpreter (no override)."""
    if sys.platform != "win32":
        pytest.skip("Windows UI contract")
    tmp_path = tmp_path_factory.mktemp("live")
    home = tmp_path / "ledger"
    port = _free_port()
    env = _base_env(tmp_path, home, port)
    _init_ledger(home, env)
    env.pop(SELF_LEARN_BIN_ENV, None)
    env["SELF_LEARN_CLAUDE_DIR"] = str(tmp_path / "claude")
    _teach(env, "the first lesson, before the server starts")
    proc, token = _start_server(tmp_path, home, env)
    try:
        yield _Server(base=f"http://127.0.0.1:{port}", port=port, token=token, home=home, env=env)
    finally:
        _kill_tree(proc, port)


@windows
def test_windows_server_token_cookie_and_a_page(live_server):
    import httpx

    with httpx.Client(base_url=live_server.base, timeout=30) as client:
        denied = client.get("/")
        assert denied.status_code == 403 and "missing or stale token cookie" in denied.text
        wrong = client.get("/?token=not-it", follow_redirects=False)
        assert wrong.status_code == 403 and "invalid token" in wrong.text
        swap = client.get(f"/?token={live_server.token}", follow_redirects=False)
        assert swap.status_code == 303 and swap.headers["location"] == "/"
        cookie = swap.headers["set-cookie"].lower()
        # Booleans only: a failure must not print the cookie's token into a CI log.
        assert ("httponly" in cookie, "samesite=strict" in cookie) == (True, True)
        page = client.get("/")
        assert page.status_code == 200, page.text[:2000]
        assert "<html" in page.text.lower() and page.headers["content-security-policy"]


@windows
def test_windows_server_listens_on_ipv4_loopback_only_and_checks_host(live_server):
    import httpx

    port = live_server.port
    with pytest.raises(OSError):
        socket.create_connection(("::1", port), timeout=3).close()
    # `localhost` (which Windows often resolves to ::1 first) still reaches
    # the server, and its Host header is accepted: the refusal is the cookie's.
    by_name = httpx.get(f"http://localhost:{port}/", timeout=30)
    assert by_name.status_code == 403 and "missing or stale token cookie" in by_name.text
    for host in (f"[::1]:{port}", f"evil.example:{port}", "127.0.0.1"):
        rejected = httpx.get(f"{live_server.base}/", headers={"Host": host}, timeout=30)
        assert rejected.status_code == 403 and "Host header rejected" in rejected.text, host


def _sse_reader(base: str, token: str, sink: "queue.Queue[dict]", ready: threading.Event,
                stop: threading.Event) -> None:
    import httpx

    try:
        with httpx.Client(base_url=base, timeout=httpx.Timeout(10, read=60)) as client:
            client.cookies.set("slu_token", token)
            with client.stream("GET", "/events") as response:
                assert response.status_code == 200
                ready.set()
                for line in response.iter_lines():
                    if stop.is_set():
                        return
                    if line.startswith("data: "):
                        sink.put(json.loads(line[len("data: "):]))
    except httpx.HTTPError:
        if not stop.is_set():  # the server went away while the test still listened
            raise


def _collect(base: str, token: str):
    sink: queue.Queue[dict] = queue.Queue()
    ready, stop = threading.Event(), threading.Event()
    thread = threading.Thread(target=_sse_reader, args=(base, token, sink, ready, stop), daemon=True)
    thread.start()
    assert ready.wait(30), "the event stream never opened"
    return sink, stop


def _next(sink: "queue.Queue[dict]", predicate, timeout: float = 45.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        assert remaining > 0, "no matching server-sent event arrived"
        try:
            event = sink.get(timeout=remaining)
        except queue.Empty:
            continue
        if predicate(event):
            return event


@windows
def test_windows_refresh_arrives_after_a_ledger_commit(live_server):
    sink, stop = _collect(live_server.base, live_server.token)
    try:
        time.sleep(1.0)  # the watcher is already running; let the stream settle
        _teach(live_server.env, "a second lesson, while the page is open")
        event = _next(sink, lambda e: e.get("type") == "refresh")
        assert event["scope"] in ("front", "bucket:user"), event
    finally:
        stop.set()


@windows
def test_windows_action_runs_a_stand_in_cli_and_shows_its_result(tmp_path):
    """``POST /worker/kick`` through a real server whose CLI is a stand-in:
    the stand-in ran with the ledger pinned, and the page's result arrives
    (the ``applying`` envelopes, then the redirect a success gets)."""
    import httpx

    home = tmp_path / "ledger"
    port = _free_port()
    env = _base_env(tmp_path, home, port)
    _init_ledger(home, env)
    log = tmp_path / "calls.jsonl"
    env[SELF_LEARN_BIN_ENV] = json.dumps([sys.executable, str(_FAKE_SELF_LEARN)])
    env["FAKE_SELF_LEARN_LOG"] = str(log)
    proc, token = _start_server(tmp_path, home, env)
    try:
        sink, stop = _collect(f"http://127.0.0.1:{port}", token)
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=60) as client:
                client.cookies.set("slu_token", token)
                refused = client.post("/worker/kick")  # no HX-Request header: CSRF guard
                assert refused.status_code == 403
                done = client.post("/worker/kick", headers={"HX-Request": "true"})
            assert done.status_code == 200 and done.headers.get("hx-redirect") == "/"
            states = [_next(sink, lambda e: e.get("type") == "applying")["state"] for _ in range(2)]
            assert states == ["start", "done"]
        finally:
            stop.set()
    finally:
        _kill_tree(proc, port)
    [entry] = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()
               if '"worker"' in line]
    assert entry["argv"] == ["worker", "kick"] and entry["home"] == str(home)


@windows
def test_windows_page_in_headless_chromium(live_server):
    """One page in a real browser engine: the tokened link, the cookie, the
    clean URL, and the rendered document."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            response = page.goto(f"{live_server.base}/?token={live_server.token}")
            assert response is not None and response.status == 200
            assert page.url == f"{live_server.base}/"
            cookies = {c["name"]: c for c in page.context.cookies()}
            assert cookies["slu_token"]["httpOnly"] and cookies["slu_token"]["sameSite"] == "Strict"
            assert page.locator("body").inner_text().strip()
        finally:
            browser.close()

