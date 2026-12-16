"""The web UI server on native Windows (S-189).

What runs where:

- Everywhere: the Windows override parsing (a pure function), the check
  that the UI's child-process sites now call the process interface with the
  arguments they used to pass ``create_subprocess_exec`` (compared with the
  frozen pre-move excerpts the CLI's differential tests also read), the
  idle fallback's server registry, and a real server that ends itself on
  idle with exit status 0.
- POSIX only (required in the ``linux-floor`` job): the verb runner's spawn
  as a spy sees it, and the live stop wrappers replayed against the frozen
  pre-move code over every signal scenario.
- Windows only (GitHub's ``windows-latest`` runner, the ``windows-canary``
  job): the token and the inbox reply in private files, a real server
  started from the installed ``self-learn-ui.exe`` on loopback (token and
  cookie exchange, a page, the bind and the Host checks, a server-sent
  refresh after a real ``self-learn teach`` commit, an action, one page in
  Playwright's headless Chromium), the ask runner's soft and hard stops,
  the verb runner's watchdog and cancellation, the read helpers through
  ``run_bounded``, the exit status a stop leaves, and UTF-8 on the ask
  input pipe.

**Stand-ins.** When these tests were written the installed Windows CLI
refused ``ask``, ``summarise``, ``attention check-login`` and ``worker
kick`` (their capabilities are switched on by later integration lanes, which
prove those pages end to end; S-192 released ``ask`` and
``summarise``, whose UI-style stop the CLI's ``test_windows_sdk_e2e.py``
drives). So every test of an action, a turn or a stop runs a
stand-in script in the CLI's place, and proves the UI's transport (how the
child is started, fed, read, stopped and reported), not the verb itself.
The real CLI runs only where Windows already allows it: ``init`` through the
library, ``teach --user``, ``paths`` and the page reads, none of which calls
a model. No test makes a model call.

**No secrets in failure output.** The bearer token, the cookie and the
child environment are held in objects whose ``repr`` is fixed text
(``_Secret``, ``_Env``, ``_Server``), so pytest never prints them when it
renders a failing test's arguments; assertions that touch them compare
booleans; child output is written to scratch files, never printed; and the
browser gets its cookie directly and opens the clean URL.
"""

from __future__ import annotations

import __future__
import ast
import asyncio
import json
import logging
import os
import queue
import re
import signal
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

# HTTPX logs every request line (a tokened URL included) at INFO.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

_UI_SRC = Path(__file__).resolve().parents[1] / "src" / "self_learn_ui"
_BEFORE = Path(__file__).resolve().parents[2] / "cli" / "tests" / "fixtures" / "ui-before-owned-children"
_FAKE_SELF_LEARN = Path(__file__).parent / "fixtures" / "fake_self_learn.py"
_SCRIPTS = Path(sys.executable).parent

#: SIDs a private folder names besides the user: SYSTEM and the administrators.
_SYSTEM_SID = "S-1-5-18"
_ADMINS_SID = "S-1-5-32-544"
_USERS_SID = "S-1-5-32-545"
#: ``FILE_ALL_ACCESS``; the private folder's entries are inherited by
#: folders and files (``OBJECT_INHERIT_ACE | CONTAINER_INHERIT_ACE``), and a
#: file's are marked ``INHERITED_ACE``.
_FILE_ALL_ACCESS = 0x1F01FF
_OI_CI = 0x1 | 0x2
_INHERITED = 0x10


# ------------------------------------------------------ secrets, kept quiet


class _Secret(str):
    """A token: an ordinary string to every API, ``<token>`` to ``repr``."""

    def __repr__(self) -> str:
        return "<token>"


class _Env(dict):
    """A child environment: a dict to every API, fixed text to ``repr``."""

    def __repr__(self) -> str:
        return "<scratch environment>"


class _Server:
    """The live server's facts; ``repr`` never shows the token or the env."""

    def __init__(self, *, base: str, port: int, token: _Secret, home: Path, env: _Env) -> None:
        self.base, self.port, self.token, self.home, self.env = base, port, token, home, env

    def __repr__(self) -> str:
        return f"<live server on port {self.port}>"


def _keep(folder: Path, name: str, *texts: str | bytes | None) -> Path:
    """Write child output to a scratch file (never printed); its path."""
    path = folder / name
    with path.open("w", encoding="utf-8") as fh:
        for text in texts:
            if isinstance(text, bytes):
                text = text.decode("utf-8", "replace")
            fh.write((text or "") + "\n")
    return path


def _inside(root: Path, path: Path) -> tuple[str, ...] | None:
    """*path*'s parts below *root* (both resolved), or ``None`` when it is
    not inside *root*: a test reads or writes a path the program reports only
    once it is proved to be in the test's own scratch folder."""
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).parts
    except ValueError:
        return None


#: The per-ledger cache folder's name under ``<cache root>/self-learn``.
_HOME_FOLDER = re.compile(r"home-[0-9a-f]{8}")


def _is_scratch_token_path(cache_root: Path, path: Path) -> bool:
    parts = _inside(cache_root, path)
    return (parts is not None and len(parts) == 4 and parts[0] == "self-learn"
            and _HOME_FOLDER.fullmatch(parts[1]) is not None and parts[2:] == ("ui", "ui-token"))


# ------------------------------------------------------------------ helpers


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for_port(proc: subprocess.Popen, port: int, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise AssertionError(f"the server exited early (rc={proc.returncode}); its output is "
                                 "kept in the test's folder, not printed")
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


def _base_env(tmp_path: Path, home: Path, port: int) -> _Env:
    env = _Env(os.environ)
    env["SELF_LEARN_HOME"] = str(home)
    env["XDG_CACHE_HOME"] = str(tmp_path / "server-cache")
    env["SELF_LEARN_UI_PORT"] = str(port)
    # The Windows default: no runtime folder, so the token lands under the
    # per-ledger cache, inside its private folder.
    env.pop("XDG_RUNTIME_DIR", None)
    env.pop("SELF_LEARN_UI_IDLE_EXIT_SECONDS", None)
    env.pop("INVOCATION_ID", None)
    env.pop("WEB_CONCURRENCY", None)
    # Pinned here, not through the function-scoped fixtures (which a
    # module-scoped server would not see): no background kick, no notice,
    # and an SDK path that cannot run, so nothing can reach a model.
    env.update(SELF_LEARN_WORKER_AUTOKICK="0", SELF_LEARN_MINER_AUTOKICK="0", SELF_LEARN_NO_NOTIFY="1",
               SELF_LEARN_SDK_CLI_PATH=str(tmp_path / "no-claude-here"))
    env.update(GIT_AUTHOR_NAME="UI Test", GIT_COMMITTER_NAME="UI Test",
               GIT_AUTHOR_EMAIL="ui-test@example.invalid", GIT_COMMITTER_EMAIL="ui-test@example.invalid",
               GIT_TERMINAL_PROMPT="0")
    return env


def _init_ledger(home: Path, env: _Env) -> None:
    code = "import sys; from pathlib import Path; from self_learn import ledger; ledger.init_home(Path(sys.argv[1]))"
    done = subprocess.run([sys.executable, "-c", code, str(home)], env=env, capture_output=True,
                          text=True, timeout=120)
    _keep(home.parent, "init.out", done.stdout, done.stderr)
    assert done.returncode == 0, f"init_home failed (rc={done.returncode}); output in init.out"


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

#: A stand-in that ignores any stop and ends by itself 1.5 s after it
#: starts, with the status in STANDIN_EXIT.
_EXITS_BY_ITSELF = textwrap.dedent("""
    import os, sys, time
    with open(os.environ["STANDIN_PIDS"], "w", encoding="utf-8") as fh:
        fh.write(f"{os.getpid()}\\n")
    print('{"ev": "start"}', flush=True)
    for _ in range(15):
        time.sleep(0.1)
    sys.exit(int(os.environ["STANDIN_EXIT"]))
""")

#: A stand-in that exits at once with STANDIN_EXIT, leaving a grandchild
#: that holds its stdout and stderr open.
_LEAVES_A_CHILD = textwrap.dedent("""
    import os, subprocess, sys
    grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                                  stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr)
    with open(os.environ["STANDIN_PIDS"], "w", encoding="utf-8") as fh:
        fh.write(f"{os.getpid()} {grandchild.pid}\\n")
    sys.exit(int(os.environ["STANDIN_EXIT"]))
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
async def test_windows_reads_and_verbs_run_the_program_their_environment_names(tmp_path):
    """Given one explicit environment, a read and a verb resolve the same
    program from it, even when the server's own environment names another
    (here the conftest's pin to the real CLI)."""
    from self_learn_ui import ledger
    from self_learn_ui.runner import RealRunner, resolve_self_learn_argv_prefix

    prefix = [sys.executable, str(_FAKE_SELF_LEARN)]
    assert resolve_self_learn_argv_prefix({SELF_LEARN_BIN_ENV: json.dumps(prefix)}) == prefix
    # A path with a space is one program, never split.
    assert resolve_self_learn_argv_prefix({SELF_LEARN_BIN_ENV: r"C:\a b\self-learn.exe"}) == [
        r"C:\a b\self-learn.exe"]
    ambient = os.environ.get(SELF_LEARN_BIN_ENV, "")
    assert ambient and "fake_self_learn" not in ambient  # control: the ambient pin is the real CLI
    log = tmp_path / "calls.jsonl"
    explicit = _Env(os.environ, **{SELF_LEARN_BIN_ENV: json.dumps(prefix), "FAKE_SELF_LEARN_LOG": str(log)})
    read = ledger._invoke_json(["list", "--json"], home=tmp_path / "ledger", env=explicit)
    assert read.error is None and read.data == {}
    result = await RealRunner(home=tmp_path / "ledger", env=explicit).run(["push"])
    assert result.ok
    argvs = [json.loads(line)["argv"] for line in log.read_text(encoding="utf-8").splitlines()]
    assert argvs == [["list", "--json"], ["push"]]


# ------------------------------------- the move onto the process interface


def _calls(tree: ast.AST, names: tuple[str, ...]) -> list[ast.Call]:
    found = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and ast.unparse(n.func) in names]
    return sorted(found, key=lambda n: (n.lineno, n.col_offset))  # source order


def _shape(call: ast.Call, *, drop: str | None = None) -> tuple[list[str], dict[str, str]]:
    return ([ast.unparse(a) for a in call.args],
            {str(k.arg): ast.unparse(k.value) for k in call.keywords if k.arg != drop})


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
    if name == "ask_runner.py":  # S-253 added one spawn of the same shape: `start_command`
        added = [c for c in new if _shape(c)[0] == ["*self._argv_prefix", "*argv"]]
        assert len(added) == 1
        new = [c for c in new if c is not added[0]]
    assert len(old) == {"runner.py": 1, "ask_runner.py": 3}[name]
    for call in old:
        assert ast.unparse([k for k in call.keywords if k.arg == "start_new_session"][0].value) == "True"
    assert [_shape(c, drop="start_new_session") for c in old] == [_shape(c) for c in new]
    assert not _calls(after, ("create_subprocess_exec", "asyncio.create_subprocess_exec"))
    assert not _calls(after, ("os.killpg", "os.kill", "os.getpgid"))


def test_stops_moved_onto_terminate_owned_with_the_matching_wait_rule():
    """The verb runner's stop ignores a lost SIGKILL (returns); the ask
    runner's always waits again: ``wait_after_lost_kill`` says which. The
    Windows stop finishes through ``terminate_owned`` with the grace alone."""
    runner = ast.parse((_UI_SRC / "runner.py").read_text(encoding="utf-8"))
    ask = ast.parse((_UI_SRC / "ask_runner.py").read_text(encoding="utf-8"))
    assert [_shape(c) for c in _calls(runner, ("procs.terminate_owned",))] == [
        (["proc"], {"kill_grace": "kill_grace"}),  # stop_windows's finish
        (["proc"], {"kill_grace": "kill_grace"}),  # _terminate_then_kill on POSIX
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


class _FakeProc:
    def __init__(self, pid=4100, returncode=None):
        self.pid = pid
        self.returncode = returncode

    async def wait(self):  # never awaited: the recording wait_for decides
        return self.returncode


_SIGKILL = getattr(signal, "SIGKILL", 9)
#: scenario -> (getpgid answer, which signals end the process, which signal
#: finds no process, whether it had exited before the call); the CLI's
#: differential tests use the same table.
_SCENARIOS = {
    "exits-on-term": ("leader", {signal.SIGTERM}, None, False),
    "needs-kill": ("leader", {_SIGKILL}, None, False),
    "ignores-both": ("leader", set(), None, False),
    "gone-at-term": ("leader", set(), signal.SIGTERM, False),
    "gone-at-kill": ("leader", set(), _SIGKILL, False),
    "already-exited": ("leader", set(), None, True),
    "not-a-leader": ("other", {signal.SIGTERM}, None, False),
    "getpgid-lookup": ("lookup", set(), None, False),
}


def _recorders(scenario, proc, log):
    pgid_answer, killers, lost, _ = _SCENARIOS[scenario]
    state = {"dead": False}

    def getpgid(pid):
        log.append(("getpgid", pid))
        if pgid_answer == "lookup":
            raise ProcessLookupError(pid)
        return pid if pgid_answer == "leader" else 1

    def signaller(kind):
        def send(pid, sig):
            log.append((kind, pid, sig))
            if sig == lost:
                raise ProcessLookupError(pid)
            if sig in killers:
                state["dead"] = True
        return send

    async def wait_for(awaitable, timeout):
        awaitable.close()
        log.append(("wait", timeout))
        if state["dead"]:
            proc.returncode = -1
            return -1
        raise TimeoutError

    return getpgid, signaller("killpg"), signaller("kill"), wait_for


def _frozen_stop(site):
    """The pre-move stop code, compiled from the frozen excerpts."""
    if site == "runner":
        tree = ast.parse((_BEFORE / "runner.py.txt").read_text(encoding="utf-8"))
        wanted = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                  and n.name in ("_signal_group", "_terminate_then_kill")]
    else:
        tree = ast.parse((_BEFORE / "ask_runner.py.txt").read_text(encoding="utf-8"))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "RealAskRunner")
        wanted = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_signal_group"]
        wanted += [n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "_terminate"]
    assert len(wanted) == 2
    body: list[ast.stmt] = list(wanted)
    return compile(ast.Module(body=body, type_ignores=[]), site, "exec",
                   flags=__future__.annotations.compiler_flag, dont_inherit=True)


@linux
@pytest.mark.parametrize("scenario", sorted(_SCENARIOS))
@pytest.mark.parametrize("site", ["runner", "ask"])
def test_posix_live_stop_wrappers_replay_the_frozen_ui(monkeypatch, site, scenario):
    """The LIVE verb-runner and ask-runner stop wrappers send the same
    signals to the same targets, with the same waits between them, as the
    code they replaced, in every scenario (lost signals included)."""
    from self_learn_ui import runner as runner_module
    from self_learn_ui.ask_runner import RealAskRunner

    exited = _SCENARIOS[scenario][3]

    def frozen():
        proc, log = _FakeProc(returncode=0 if exited else None), []
        getpgid, killpg, kill, wait_for = _recorders(scenario, proc, log)
        names = {"os": SimpleNamespace(getpgid=getpgid, killpg=killpg, kill=kill), "signal": signal,
                 "wait_for": wait_for, "asyncio": SimpleNamespace(wait_for=wait_for),
                 "TimeoutError": TimeoutError, "ProcessLookupError": ProcessLookupError}
        exec(_frozen_stop(site), names)
        if site == "runner":
            asyncio.run(names["_terminate_then_kill"](proc, kill_grace=2.5))
        else:
            asyncio.run(names["_terminate"](SimpleNamespace(_kill_grace=2.5), proc))
        return log

    def live():
        proc, log = _FakeProc(returncode=0 if exited else None), []
        getpgid, killpg, kill, wait_for = _recorders(scenario, proc, log)
        with monkeypatch.context() as patch:
            patch.setattr(os, "getpgid", getpgid)
            patch.setattr(os, "killpg", killpg)
            patch.setattr(os, "kill", kill)
            patch.setattr(asyncio, "wait_for", wait_for)
            if site == "runner":
                asyncio.run(runner_module._terminate_then_kill(proc, kill_grace=2.5))  # type: ignore[arg-type]
            else:
                asyncio.run(RealAskRunner._terminate(SimpleNamespace(_kill_grace=2.5, _procs={}),  # type: ignore[arg-type]
                                                     proc))  # type: ignore[arg-type]
        return log

    expected = frozen()
    assert live() == expected
    if scenario == "needs-kill":  # the control: the recorders saw a full escalation
        assert expected == [("getpgid", 4100), ("killpg", 4100, signal.SIGTERM), ("wait", 2.5),
                            ("getpgid", 4100), ("killpg", 4100, _SIGKILL), ("wait", 2.5)]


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
    _keep(tmp_path, "server.out", out, err)
    assert proc.returncode == 0, f"serve ended with {proc.returncode}; output in server.out"
    assert time.monotonic() - opened < 50
    assert not _port_open(port)
    cache = tmp_path / "server-cache"
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    log_path = cache_dir_readonly(home) / "ui.log"
    assert _inside(cache, log_path) is not None, "the UI log is outside the test's scratch cache"
    clean = "clean self-exit" in log_path.read_text(encoding="utf-8")
    assert clean, "ui.log has no clean self-exit line"


@windows
def test_windows_server_is_one_process_whatever_web_concurrency(tmp_path, monkeypatch):
    """``WEB_CONCURRENCY`` would make uvicorn pick the selector loop on
    Windows, where no owned child can start; the Windows server ignores it."""
    import uvicorn

    from self_learn_ui import cli as ui_cli
    from self_learn_ui.env import load_env

    async def app(scope, receive, send):  # pragma: no cover - never served
        return None

    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    control = uvicorn.Config(app, host="127.0.0.1", port=1, access_log=False)
    assert control.workers == 2 and control.get_loop_factory() is asyncio.SelectorEventLoop
    config = ui_cli.windows_server_config(app, load_env({"SELF_LEARN_HOME": str(tmp_path)}))
    assert (config.workers, config.use_subprocess) == (1, False)
    assert config.get_loop_factory() is getattr(asyncio, "ProactorEventLoop")
    assert (config.host, config.access_log) == ("127.0.0.1", False)


# ------------------------------------------------------------ Windows ACLs


def _security(path: Path):
    """Owner SID, protection, and every entry as (type, flags, mask, SID)."""
    import win32security

    info = win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION
    sd = win32security.GetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT, info)
    protected = bool(sd.GetSecurityDescriptorControl()[0] & win32security.SE_DACL_PROTECTED)
    dacl = sd.GetSecurityDescriptorDacl()
    entries = []
    for i in range(dacl.GetAceCount()):
        (kind, flags), mask, sid = dacl.GetAce(i)
        entries.append((kind, flags, mask, win32security.ConvertSidToStringSid(sid)))
    owner = win32security.ConvertSidToStringSid(sd.GetSecurityDescriptorOwner())
    return owner, protected, sorted(entries)


def _token_sid(kind: str) -> str:
    import win32api
    import win32con
    import win32security

    which = {"user": win32security.TokenUser, "owner": win32security.TokenOwner}[kind]
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        info = win32security.GetTokenInformation(token, which)
        # TokenUser answers (SID, attributes); TokenOwner answers the SID alone.
        return win32security.ConvertSidToStringSid(info[0] if kind == "user" else info)
    finally:
        win32api.CloseHandle(token)


def _private_entries(flags: int) -> list:
    import win32security

    user = _token_sid("user")
    return sorted((win32security.ACCESS_ALLOWED_ACE_TYPE, flags, _FILE_ALL_ACCESS, sid)
                  for sid in {user, _SYSTEM_SID, _ADMINS_SID})


def _assert_private_folder_and_file(folder: Path, file: Path) -> None:
    """Exactly the private layout: the folder owned by the user, its list
    protected, one full-access entry each for the user, SYSTEM and the
    administrators, inherited by what it holds; the file owned by this
    process's default owner, its list not protected, exactly those three
    entries, inherited."""
    folder_ok = _security(folder) == (_token_sid("user"), True, _private_entries(_OI_CI))
    file_ok = _security(file) == (_token_sid("owner"), False, _private_entries(_INHERITED))
    assert (folder_ok, file_ok) == (True, True)


def _add_entry(path: Path, sid: str, mask: int, flags: int = 0) -> None:
    import win32security

    info = win32security.DACL_SECURITY_INFORMATION
    sd = win32security.GetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT, info)
    dacl = sd.GetSecurityDescriptorDacl()
    dacl.AddAccessAllowedAceEx(win32security.ACL_REVISION, flags, mask,
                               win32security.ConvertStringSidToSid(sid))
    # Keep the list's protection as it was (a protected folder stays protected).
    protected = sd.GetSecurityDescriptorControl()[0] & win32security.SE_DACL_PROTECTED
    keep = (win32security.PROTECTED_DACL_SECURITY_INFORMATION if protected
            else win32security.UNPROTECTED_DACL_SECURITY_INFORMATION)
    win32security.SetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT, info | keep, None, None,
                                       dacl, None)


@windows
def test_windows_token_is_written_in_a_private_folder_under_the_runtime_root(tmp_path, monkeypatch):
    from self_learn_ui.middleware import resolve_token_path, write_token_file

    cache = tmp_path / "cache"
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    expected = resolve_token_path()
    assert _is_scratch_token_path(cache, expected), "the token path is not the scratch cache's"
    assert write_token_file(_Secret("first")) == expected
    assert (expected.read_text(encoding="utf-8") == "first") is True
    assert write_token_file(_Secret("second")) == expected  # a restart replaces it
    assert (expected.read_text(encoding="utf-8") == "second") is True
    _assert_private_folder_and_file(expected.parent, expected)

    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "runtime"))
    assert resolve_token_path() == tmp_path / "runtime" / "self-learn" / "ui" / "ui-token"


@windows
def test_windows_token_refuses_a_folder_others_can_read(tmp_path, monkeypatch):
    import ntsecuritycon

    from self_learn.primitives import fsops

    from self_learn_ui.middleware import resolve_token_path, write_token_file

    cache = tmp_path / "cache"
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    target = resolve_token_path()
    assert _is_scratch_token_path(cache, target), "the token path is not the scratch cache's"
    folder = target.parent
    fsops.ensure_private_parent(folder)  # a known-good private folder first
    before = _security(folder)
    assert before == (_token_sid("user"), True, _private_entries(_OI_CI))
    _add_entry(folder, _USERS_SID, ntsecuritycon.FILE_GENERIC_READ)
    after = _security(folder)
    assert [e for e in after[2] if e not in before[2]] == [
        (0, 0, ntsecuritycon.FILE_GENERIC_READ, _USERS_SID)]  # control: exactly one entry added
    with pytest.raises(PermissionError):
        write_token_file(_Secret("secret"))
    assert not target.exists()


@windows
@pytest.mark.parametrize("where", ["token", "reply"])
def test_windows_private_files_are_checked_after_they_are_written(tmp_path, monkeypatch, where):
    """A file whose own list lets others in (as one made in a folder swapped
    after its check would) is removed and refused, however its folder looks."""
    import ntsecuritycon

    from self_learn.primitives import fsops

    from self_learn_ui import inbox_routes
    from self_learn_ui.middleware import write_token_file

    cache = tmp_path / "cache"
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    made: list[Path] = []

    def loosen(path: Path) -> None:
        assert _inside(cache, path) is not None
        _add_entry(path, _USERS_SID, ntsecuritycon.FILE_GENERIC_READ)
        made.append(Path(path))

    if where == "token":
        real = fsops.private_write

        def private_write(path, data):
            real(path, data)
            loosen(Path(path))

        monkeypatch.setattr(fsops, "private_write", private_write)
        with pytest.raises(PermissionError):
            write_token_file(_Secret("secret"))
    else:
        real_open = fsops.open_private_new

        def open_private_new(path):
            fd = real_open(path)
            loosen(Path(path))
            return fd

        monkeypatch.setattr(fsops, "open_private_new", open_private_new)
        home = tmp_path / "ledger"
        home.mkdir()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
            env=SimpleNamespace(self_learn_home=home))))
        with pytest.raises(PermissionError):
            inbox_routes._reply_file(request, "yes, go ahead")  # type: ignore[arg-type]
    assert len(made) == 1 and not made[0].exists()


@windows
def test_windows_reply_file_is_private(tmp_path, monkeypatch):
    from self_learn_ui import inbox_routes

    cache = tmp_path / "cache"
    home = tmp_path / "ledger"
    home.mkdir()
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        env=SimpleNamespace(self_learn_home=home))))
    path = inbox_routes._reply_file(request, "yes, go ahead")  # type: ignore[arg-type]
    parts = _inside(cache, path)
    assert parts is not None and len(parts) == 4 and parts[0] == "self-learn"
    assert _HOME_FOLDER.fullmatch(parts[1]) and parts[2] == "ui" and parts[3].startswith("reply-")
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
@pytest.mark.parametrize("status", [0, 1])
async def test_windows_verb_that_exited_by_itself_keeps_its_status(tmp_path, monkeypatch, status):
    """A verb that has already exited when its watchdog fires (a grandchild
    still holds its pipes) keeps its own status: the stop killed only what
    it left behind, which is gone too."""
    from self_learn_ui.runner import RealRunner

    pids_file = tmp_path / "pids"
    monkeypatch.setenv("STANDIN_PIDS", str(pids_file))
    monkeypatch.setenv("STANDIN_EXIT", str(status))
    runner = RealRunner(home=tmp_path, argv_prefix=[sys.executable, str(_script(
        tmp_path, "leaves.py", _LEAVES_A_CHILD))], verb_timeout=3.0, kill_grace=1.0)
    result = await runner.run(["push"])
    pids = _wait_for_pids(pids_file, 2)
    assert result.exit_code == status, result
    assert "exceeded 3.0s and was terminated" in result.stderr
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
    assert all(_pid_alive(p) for p in pids)  # control: the tree is alive before the cancel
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
                        env=_Env(os.environ, FAKE_SELF_LEARN_LOG=str(log), FAKE_SELF_LEARN_EXIT_CODE="3",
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
@pytest.mark.parametrize("status", [0, 1])
async def test_windows_ask_that_ends_by_itself_during_the_grace_keeps_its_status(
        tmp_path, monkeypatch, status):
    """A turn that ends by itself while a Stop's grace runs keeps its own
    status and words: 0 ends quietly, 1 reads as a failure, never as a kill."""
    pids_file = tmp_path / "pids"
    monkeypatch.setenv("STANDIN_PIDS", str(pids_file))
    monkeypatch.setenv("STANDIN_EXIT", str(status))
    published: list[dict] = []
    runner = _ask_runner(tmp_path, _script(tmp_path, "exits.py", _EXITS_BY_ITSELF), published,
                         kill_grace=20.0)
    assert await runner.start(_ITEM, "why?") is None
    await _until(lambda: any(e.get("ev") == "start" for e in published))
    started = time.monotonic()
    assert await runner.stop(_ITEM) is True
    await _until(lambda: any(e.get("ev") == "end" for e in published))
    assert time.monotonic() - started < 15, "the stop waited for the hard stop"
    errors = [e["code"] for e in published if e.get("ev") == "error"]
    assert errors == ([] if status == 0 else ["failed"])
    assert [e["exit"] for e in published if e.get("ev") == "end"] == [status]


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
    assert all(_pid_alive(p) for p in pids)  # control: the tree is alive before the stop
    started = time.monotonic()
    assert await runner.stop(_ITEM) is True
    await _until(lambda: any(e.get("ev") == "end" for e in published))
    assert 0.9 <= time.monotonic() - started < 20
    errors = [e for e in published if e.get("ev") == "error"]
    assert [e["code"] for e in errors] == ["interrupted"], errors
    assert [e["exit"] for e in published if e.get("ev") == "end"] == [-9]
    assert not runner.busy
    await _await_gone(pids)


_READS_STDIN = textwrap.dedent("""
    import json, sys
    before = sys.stdin.encoding
    from self_learn import cli
    try:
        cli.main(["--help"])
    except SystemExit:
        pass
    text = sys.stdin.read()
    with open(sys.argv[1], "w", encoding="utf-8") as fh:
        json.dump({"before": before, "text": text}, fh)
""")


@windows
def test_windows_ask_input_pipe_is_utf8_at_both_ends(tmp_path):
    """The UI writes the message as UTF-8; the CLI reads a piped standard
    input as UTF-8 on Windows, whatever the locale's code page."""
    message = "caf\u00e9 \u2713 \u2014 \u65e5\u672c"
    env = _Env(os.environ)
    env.pop("PYTHONIOENCODING", None)
    env.pop("PYTHONUTF8", None)
    out = tmp_path / "read.json"
    subprocess.run([sys.executable, str(_script(tmp_path, "reads.py", _READS_STDIN)), str(out)],
                   input=message.encode("utf-8"), env=env, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=120, check=True)
    seen = json.loads(out.read_text(encoding="utf-8"))
    # Control: without the CLI's setting the pipe would decode by the locale.
    assert seen["before"].lower().replace("-", "") != "utf8", seen["before"]
    assert seen["text"] == message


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


def _start_server(tmp_path: Path, home: Path, env: _Env) -> tuple[subprocess.Popen, _Secret]:
    """``self-learn-ui.exe serve``, the installed console script, and the
    token it wrote. The token path comes from ``self-learn-ui.exe paths
    --json`` (the verb the opener reads) and is read only once it is proved
    to be the scratch cache's own (``<cache>/self-learn/home-*/ui/ui-token``)."""
    exe = _SCRIPTS / "self-learn-ui.exe"
    assert exe.is_file(), exe
    paths = json.loads(subprocess.run([str(exe), "paths", "--json"], env=env, capture_output=True,
                                      text=True, timeout=60, check=True).stdout)
    token_path = Path(paths["token_path"])
    assert _is_scratch_token_path(Path(env["XDG_CACHE_HOME"]), token_path), (
        "the reported token path is not inside the test's scratch cache")
    assert not token_path.exists()
    proc = subprocess.Popen([str(exe), "serve"], env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)  # type: ignore[attr-defined]
    try:
        _wait_for_port(proc, int(env["SELF_LEARN_UI_PORT"]))
        deadline = time.monotonic() + 15
        while not (token_path.exists() and token_path.stat().st_size) and time.monotonic() < deadline:
            time.sleep(0.05)
        token = _Secret(token_path.read_text(encoding="utf-8").strip())
        assert len(token) > 20, "the server wrote no token"
        _assert_private_folder_and_file(token_path.parent, token_path)
    except BaseException:
        _kill_tree(proc)
        raise
    return proc, token


def _teach(env: _Env, fact: str) -> None:
    done = subprocess.run([str(_SCRIPTS / "self-learn.exe"), "teach", "--user", "--json", "--fact", fact],
                          env=env, capture_output=True, text=True, timeout=120)
    _keep(Path(env["SELF_LEARN_HOME"]).parent, "teach.out", done.stdout, done.stderr)
    assert done.returncode == 0, f"teach failed (rc={done.returncode}); output in teach.out"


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
        refused = denied.status_code == 403 and "missing or stale token cookie" in denied.text
        assert refused, "a request without the cookie was not refused"
        wrong = client.get("/?token=not-it", follow_redirects=False)
        bad_token = wrong.status_code == 403 and "invalid token" in wrong.text
        assert bad_token, "a wrong token was not refused"
        swap = client.get(f"/?token={live_server.token}", follow_redirects=False)
        # Booleans only: a failure must not print the token or the cookie.
        redirected = swap.status_code == 303 and swap.headers.get("location") == "/"
        cookie = swap.headers.get("set-cookie", "").lower()
        flags = ("httponly" in cookie, "samesite=strict" in cookie, cookie.startswith("slu_token="))
        assert (redirected, flags) == (True, (True, True, True))
        page = client.get("/")
        rendered = (page.status_code == 200 and "<title>self-learn" in page.text
                    and bool(page.headers.get("content-security-policy")))
        assert rendered, f"the page did not render (status {page.status_code})"


def _listeners(port: int) -> dict[str, list[str]]:
    """Every TCP listener on *port*, as ``netstat`` reports it, by family."""
    found: dict[str, list[str]] = {}
    for family in ("TCP", "TCPv6"):
        out = subprocess.run(["netstat", "-ano", "-p", family], capture_output=True, text=True,
                             timeout=60, check=True).stdout
        found[family] = [fields[1] for fields in (line.split() for line in out.splitlines())
                         if len(fields) >= 4 and fields[0] == "TCP" and fields[3] == "LISTENING"
                         and fields[1].rsplit(":", 1)[-1] == str(port)]
    return found


@windows
def test_windows_server_listens_on_ipv4_loopback_only_and_checks_host(live_server):
    import httpx

    port = live_server.port
    # The only listener is IPv4 loopback: not the IPv4 wildcard, not IPv6.
    assert _listeners(port) == {"TCP": [f"127.0.0.1:{port}"], "TCPv6": []}
    with pytest.raises(OSError):
        socket.create_connection(("::1", port), timeout=3).close()
    # `localhost` (which Windows often resolves to ::1 first) still reaches
    # the server, and its Host header is accepted: the refusal is the cookie's.
    by_name = httpx.get(f"http://localhost:{port}/", timeout=30)
    cookie_refusal = by_name.status_code == 403 and "missing or stale token cookie" in by_name.text
    assert cookie_refusal, "localhost did not reach the cookie check"
    for host in (f"[::1]:{port}", f"evil.example:{port}", "127.0.0.1"):
        rejected = httpx.get(f"{live_server.base}/", headers={"Host": host}, timeout=30)
        host_refusal = rejected.status_code == 403 and "Host header rejected" in rejected.text
        assert host_refusal, host


def _sse_reader(base: str, token: _Secret, sink: "queue.Queue[dict]", ready: threading.Event,
                stop: threading.Event) -> None:
    import httpx

    try:
        with httpx.Client(base_url=base, timeout=httpx.Timeout(10, read=60)) as client:
            client.cookies.set("slu_token", token)
            with client.stream("GET", "/events") as response:
                if response.status_code != 200:
                    return
                ready.set()
                for line in response.iter_lines():
                    if stop.is_set():
                        return
                    if line.startswith("data: "):
                        sink.put(json.loads(line[len("data: "):]))
    except httpx.HTTPError:
        if not stop.is_set():  # the server went away while the test still listened
            raise


def _collect(base: str, token: _Secret):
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


def _drain(sink: "queue.Queue[dict]", seconds: float) -> None:
    """Drop whatever arrives for *seconds*, so a later match is new."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            sink.get(timeout=max(0.0, deadline - time.monotonic()))
        except queue.Empty:
            pass


@windows
def test_windows_refresh_arrives_after_a_ledger_commit(live_server):
    sink, stop = _collect(live_server.base, live_server.token)
    try:
        _drain(sink, 1.5)  # the watcher is already running; anything queued is old
        _teach(live_server.env, "a second lesson, while the page is open")
        event = _next(sink, lambda e: e.get("type") == "refresh")
        assert event.get("scope") in ("front", "bucket:user")
    finally:
        stop.set()


@windows
def test_windows_action_runs_a_stand_in_cli_and_shows_its_result(tmp_path):
    """``POST /worker/kick`` through a real server whose CLI is a stand-in
    (the installed Windows CLI refuses ``worker kick`` until its capability is
    switched on): the stand-in ran with the ledger pinned, and the page's
    result arrives (the ``applying`` envelopes, then the redirect a success
    gets). ``WEB_CONCURRENCY=2`` is set, which must not stop the owned child."""
    import httpx

    home = tmp_path / "ledger"
    port = _free_port()
    env = _base_env(tmp_path, home, port)
    _init_ledger(home, env)
    log = tmp_path / "calls.jsonl"
    env[SELF_LEARN_BIN_ENV] = json.dumps([sys.executable, str(_FAKE_SELF_LEARN)])
    env["FAKE_SELF_LEARN_LOG"] = str(log)
    env["WEB_CONCURRENCY"] = "2"
    proc, token = _start_server(tmp_path, home, env)
    try:
        sink, stop = _collect(f"http://127.0.0.1:{port}", token)
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=60) as client:
                client.cookies.set("slu_token", token)
                refused = client.post("/worker/kick")  # no HX-Request header: CSRF guard
                assert refused.status_code == 403
                done = client.post("/worker/kick", headers={"HX-Request": "true"})
            assert (done.status_code, done.headers.get("hx-redirect")) == (200, "/")
            states = [_next(sink, lambda e: e.get("type") == "applying").get("state") for _ in range(2)]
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
    """One page in a real browser engine. The token exchange itself is
    checked over HTTP (above); the browser gets the cookie directly and opens
    the clean URL, so no failure here can print the token."""
    from playwright.sync_api import sync_playwright

    clean = f"{live_server.base}/"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            context = browser.new_context()
            context.add_cookies([{"name": "slu_token", "value": str(live_server.token), "url": clean,
                                  "httpOnly": True, "sameSite": "Strict"}])
            page = context.new_page()
            response = page.goto(clean)
            assert response is not None and response.status == 200
            assert page.url == clean
            assert page.title().startswith("self-learn")
            assert page.locator("body").inner_text().strip()
        finally:
            browser.close()
