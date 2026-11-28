"""The inbox's attention verbs on Windows (``attention_windows``).

On Linux the list view asks ``systemctl --user is-active`` about the host,
``attention run`` opens a terminal as a transient systemd unit, ``claim``,
``stop`` and ``done`` know that session by the unit and the caller's cgroup,
and ``attention fix`` restarts the host unit. On Windows the host is this
ledger's Task Scheduler task (``primitives.supervisor``), and the session is
held in a named kill-on-close job by a small holder process inside a visible
console: a Windows Terminal tab through ``wt.exe``, or a console of its own.

Three kinds of test:

- Logic tests run everywhere against fakes at the module's own seams (the
  supervisor, the job calls, the terminal launch).
- Linux tests check that no Linux process loads or reaches the Windows code.
- Windows tests run real processes: the real holder, a stand-in for
  ``claude.exe`` (a copy of the base interpreter named ``claude.exe`` whose
  ``claude._pth`` makes it run ``sitecustomize.py`` from its own folder and
  nothing else, so it never runs Claude Code and never makes a model call),
  and the real ``attention claim`` in a second process. The fix test
  registers a real Task Scheduler task and runs only on CI
  (``GITHUB_ACTIONS=true``) or with ``SELF_LEARN_TEST_TASK_SCHEDULER=1``.
  Every process is pinned by a handle the moment its PID is known; cleanup
  acts on those handles and on the run job by its recorded name, and a
  cleanup that fails fails the test.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from uuid import uuid4

import pytest

from self_learn import attention, attention_windows as aw, settings
from self_learn.primitives import procs, supervisor

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows attention contract")
linux = pytest.mark.skipif(sys.platform != "linux", reason="Linux attention contract")
SCHEDULER_OPT_IN = os.environ.get("GITHUB_ACTIONS") == "true" or \
    os.environ.get("SELF_LEARN_TEST_TASK_SCHEDULER") == "1"
scheduler = pytest.mark.skipif(
    sys.platform != "win32" or not SCHEDULER_OPT_IN,
    reason="registers a real Task Scheduler task: CI only (or SELF_LEARN_TEST_TASK_SCHEDULER=1)")
NO_WT = "no wt.exe on this machine's PATH"

_BILLING = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK",
            "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_SESSION_ID")
#: Characters a command line must carry intact (no double quote: Windows
#: file names cannot hold one).
AWKWARD = "c a&b^c;d'q"


@pytest.fixture(autouse=True)
def person(monkeypatch):
    """A person's shell: no agent markers, no billing route."""
    for marker in settings.AGENT_CALLER_MARKERS:
        monkeypatch.delenv(marker, raising=False)
    for name in _BILLING:
        monkeypatch.delenv(name, raising=False)


def _wait_for(predicate, timeout=30.0, what="condition"):
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.05)


class _Ctx:
    def __init__(self, cache: Path) -> None:
        self.cache = cache


# ================================================================ everywhere


def test_wt_command_line_escapes_subcommand_separators_and_refuses_what_it_would_change():
    """Mutation: drop the `;` escape -> red; let a `%` through -> red."""
    program = ["C:\\Program Files\\Py\\python.exe", "-I", "-m", "m", "hold", "C:\\x;y\\a b^&'.json"]
    argv = aw.wt_argv("C:\\wt.exe", program)
    assert argv[:5] == ["C:\\wt.exe", "-w", "new", "new-tab", "--"]
    assert argv[-1] == "C:\\x\\;y\\a b^&'.json" and argv[5] == program[0]
    assert aw._wt_safe(program)
    assert not aw._wt_safe([*program, "C:\\%PATH%\\x.json"])  # Windows Terminal expands it
    assert not aw._wt_safe([*program, 'a"b'])
    assert not aw._wt_safe([*program, "C:\\dir\\"])
    assert not aw._wt_safe([*program, ""])


def _status(state, raw="Ready", result=None):
    return supervisor.ServiceStatus(state, raw, result)


@pytest.mark.parametrize("state, item", [
    ("stopped", True), ("failed", True), ("running", False), ("missing", False), ("unknown", False),
])
def test_broken_host_follows_the_task_state(tmp_path, monkeypatch, state, item):
    """What the owner sees for each supervisor answer with a stale (here:
    missing) heartbeat: `stopped`/`failed` make the "host has stopped" item,
    naming the task; `running` (the task runs, its heartbeat is late),
    `missing` (no task registered for this ledger, like an unlinked unit) and
    `unknown` (Task Scheduler did not answer in time) make none. Mutation:
    item for `missing` -> red; no item for `failed` -> red."""
    asked = []
    monkeypatch.setattr(aw, "host_status", lambda home: asked.append(home) or ("\\self-learn\\host-x", _status(state)))
    found = aw.broken_host_items(tmp_path / "home", _Ctx(tmp_path / "cache"))
    assert asked == [tmp_path / "home"]
    assert bool(found) is item
    if item:
        (one,) = found
        assert one["kind"] == "broken.host" and one["class"] == "needs-you"
        assert one["subject"] == "host@never" and one["since"] is None
        assert "\\self-learn\\host-x" in one["_why"] and "heartbeat is missing" in one["_why"]
        assert [o["via"] for o in one["options"]] == ["fix"]


def test_a_fresh_heartbeat_never_asks_task_scheduler(tmp_path, monkeypatch):
    """As on Linux, the manager is asked only when the heartbeat is stale.
    Mutation: ask whatever the heartbeat -> red."""
    from self_learn import serve

    cache = tmp_path / "cache"
    serve.heartbeat_path(cache).parent.mkdir(parents=True, exist_ok=True)
    serve.heartbeat_path(cache).write_text(json.dumps({"ts": time.time()}), encoding="utf-8")
    monkeypatch.setattr(aw, "host_status", lambda home: pytest.fail("asked with a fresh heartbeat"))
    assert aw.broken_host_items(tmp_path / "home", _Ctx(cache)) == []
    serve.heartbeat_path(cache).write_text(json.dumps({"ts": time.time() - 3600}), encoding="utf-8")
    monkeypatch.setattr(aw, "host_status", lambda home: ("t", _status("failed")))
    (item,) = aw.broken_host_items(tmp_path / "home", _Ctx(cache))  # control: stale asks
    assert "60 minutes old" in item["_why"]


def test_host_status_never_raises(tmp_path, monkeypatch):
    """A lookup that raises is `unknown`, never an exception in the list.
    Mutation: let the error through -> red."""
    def boom(name, *, timeout):
        raise RuntimeError("COM is gone")

    monkeypatch.setattr(supervisor, "host_name", lambda home=None: "\\self-learn\\host-x")
    monkeypatch.setattr(supervisor, "status", boom)
    name, status = aw.host_status(tmp_path)
    assert name == "\\self-learn\\host-x" and status.state == "unknown" and "COM is gone" in status.raw
    monkeypatch.setattr(supervisor, "host_name", lambda home=None: (_ for _ in ()).throw(OSError("no SID")))
    assert aw.host_status(tmp_path)[1].state == "unknown"


def test_fix_restarts_the_task_and_refuses_a_missing_one_saying_how_to_register(tmp_path, monkeypatch):
    """Mutations: restart without the status read -> red (the missing case
    reaches `restart`); drop the hint -> red."""
    calls = []
    monkeypatch.setattr(supervisor, "host_name", lambda home=None: "\\self-learn\\host-x")
    monkeypatch.setattr(supervisor, "restart", lambda name, *, timeout: calls.append((name, timeout)))
    monkeypatch.setattr(supervisor, "status", lambda name, *, timeout: _status("missing", "missing"))
    with pytest.raises(aw.SessionError) as missing:
        aw.fix(tmp_path)
    assert aw.REGISTER_HINT in str(missing.value) and calls == []
    monkeypatch.setattr(supervisor, "status", lambda name, *, timeout: _status("failed"))
    said = aw.fix(tmp_path)
    assert said == "\\self-learn\\host-x restarted; the item ends when its heartbeat is fresh again"
    assert calls == [("\\self-learn\\host-x", supervisor.RESTART_TIMEOUT_SECS)]

    def gone(name, *, timeout):
        raise supervisor.SupervisorRefused("no such task", verb="/Run", name=name, detail="no such task")

    monkeypatch.setattr(supervisor, "restart", gone)
    with pytest.raises(aw.SessionError) as raced:
        aw.fix(tmp_path)
    assert aw.REGISTER_HINT in str(raced.value)

    def late(name, *, timeout):
        raise supervisor.SupervisorUnavailable("no running host confirmed", verb="/Run", name=name,
                                               detail="not confirmed")

    monkeypatch.setattr(supervisor, "restart", late)
    with pytest.raises(aw.SessionError) as unconfirmed:
        aw.fix(tmp_path)
    assert "no running host confirmed" in str(unconfirmed.value)


def _ident(pid, created=1000):
    return {"pid": pid, "image": "C:\\bin\\claude.exe", "created": created}


def _record(unit="self-learn-run-0123456789ab", job=None, **extra):
    record = {"unit": unit, "at": "2026-11-28T10:00:00Z",
              "job": job or f"Local\\{unit}-cafe0001", "holder": _ident(10), "session": _ident(11)}
    record.update(extra)
    return record


class _FakeJob:
    def __init__(self, active):
        self.active = active
        self.closed = False
        self.terminated: int | None = None  # the exit status it was ended with

    def Close(self):
        self.closed = True


def _fake_jobs(monkeypatch, job, members, *, predates=False, stuck=False):
    """The job calls replaced: *job* is what opening the recorded name
    finds, *members* the PIDs seen inside it."""
    opened = []
    monkeypatch.setattr(aw, "_open_job", lambda name, access: opened.append(name) or job)
    monkeypatch.setattr(aw, "_active", lambda j: j.active)
    monkeypatch.setattr(aw, "_member_in", lambda j, pid, identity: pid in members)
    monkeypatch.setattr(procs, "identity_predates_boot", lambda identity: predates)

    def terminate(j, code=1):
        j.terminated = code
        if not stuck:
            j.active = 0

    monkeypatch.setattr(aw, "_terminate", terminate)
    monkeypatch.setattr(aw, "_gone", lambda pid, identity: job is None or job.terminated is not None and not stuck)
    return opened


@pytest.mark.parametrize("case, expected", [
    ("open", "open"), ("no-job", "closed"), ("empty", "closed"), ("rebooted", "closed"),
    ("foreign", "foreign"), ("no-identities", "closed"), ("other-items-job", "closed"),
])
def test_a_record_is_judged_by_its_job_and_identities(monkeypatch, case, expected):
    """Mutations: trust a record from before this boot -> red (rebooted);
    call a job of the name open without a recorded member in it -> red
    (foreign); accept a job named for another item -> red."""
    unit = "self-learn-run-0123456789ab"
    record = _record(unit)
    job = _FakeJob(active=3)
    members = {11}
    if case == "no-job":
        job = None
    elif case == "empty":
        job.active = 0
    elif case == "foreign":
        members = set()
    elif case == "no-identities":
        record = {**record, "holder": None, "session": {"pid": 11}}
    elif case == "other-items-job":
        record = {**record, "job": "Local\\self-learn-run-ba9876543210-cafe0001"}
    opened = _fake_jobs(monkeypatch, job, members, predates=case == "rebooted")
    state, handle = aw._inspect(record, unit, aw.JOB_OBJECT_QUERY)
    assert state == expected
    assert handle is (job if expected == "open" else None)
    if case in ("rebooted", "no-identities", "other-items-job"):
        assert opened == []  # judged from the record alone: no job is even opened
    if job is not None and expected != "open" and opened:
        assert job.closed


def test_stop_terminates_only_an_open_job_and_waits_until_it_is_empty(monkeypatch):
    """Mutations: terminate a foreign job -> red; report stopped without
    seeing the job empty -> red (the stuck case passes)."""
    unit = "self-learn-run-0123456789ab"
    job = _FakeJob(active=2)
    _fake_jobs(monkeypatch, job, {10})
    assert aw.stop(_record(unit), unit) is True and job.terminated == aw.STOPPED_EXIT == 0 and job.closed

    closed = _FakeJob(active=0)
    _fake_jobs(monkeypatch, closed, {10})
    assert aw.stop(_record(unit), unit) is False and closed.terminated is None

    foreign = _FakeJob(active=2)
    _fake_jobs(monkeypatch, foreign, set())
    with pytest.raises(aw.SessionError) as refused:
        aw.stop(_record(unit), unit)
    assert "not the session" in str(refused.value) and foreign.terminated is None

    stuck = _FakeJob(active=2)
    _fake_jobs(monkeypatch, stuck, {10}, stuck=True)
    monkeypatch.setattr(aw, "STOP_SECS", 0.2)
    with pytest.raises(aw.SessionError) as late:
        aw.stop(_record(unit), unit)
    assert "did not stop" in str(late.value) and stuck.closed


def test_caller_unit_is_the_items_unit_only_from_inside_its_job(monkeypatch):
    """Mutation: answer the unit without the membership check -> red."""
    unit = "self-learn-run-0123456789ab"
    job = _FakeJob(active=2)
    _fake_jobs(monkeypatch, job, {10})
    monkeypatch.setattr(aw, "_self_in", lambda j: True)
    assert aw.caller_unit(_record(unit), unit) == unit
    monkeypatch.setattr(aw, "_self_in", lambda j: False)
    assert aw.caller_unit(_record(unit), unit) is None
    monkeypatch.setattr(aw, "_self_in", lambda j: True)
    assert aw.caller_unit(_record("self-learn-run-ba9876543210"), unit) is None  # another item's
    assert aw.caller_unit(None, unit) is None
    monkeypatch.setattr(aw, "_open_job", lambda name, access: (_ for _ in ()).throw(OSError("x")))
    assert aw.caller_unit(_record(unit), unit) is None  # cannot tell: not ours, never an error


def _fake_launch(monkeypatch, tmp_path, *, wt, behaviour):
    """`launch` with the program search, the terminal search and both
    launches replaced; *behaviour* maps a terminal to what its holder does:
    ``ok``, ``silent`` (never reports) or ``error``."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    from self_learn import provider

    monkeypatch.setattr(provider, "_installed_cli_path_windows", lambda: ("C:\\bin\\claude.exe", "installed"))
    monkeypatch.setattr(aw, "find_windows_terminal", lambda: wt)
    ended, started = [], []

    def holder(terminal, argv):
        started.append((terminal, list(argv)))
        spec = json.loads(Path(argv[-1]).read_text(encoding="utf-8"))
        what = behaviour[terminal]
        if what == "ok":
            report = {"holder": _ident(20), "session": _ident(21), "job": spec["job"]}
        elif what == "error":
            report = {"error": "C:\\bin\\claude.exe did not start: denied"}
        else:
            return
        Path(spec["ready"]).write_text(json.dumps(report), encoding="utf-8")

    monkeypatch.setattr(procs, "spawn_detached", lambda argv, cwd=None, **k: holder("wt", argv[5:]))

    class _Proc:
        def poll(self):
            return None

    monkeypatch.setattr(aw, "_start_console", lambda argv, cwd: holder("console", argv) or _Proc())
    monkeypatch.setattr(aw, "_end_late", lambda job: ended.append(job))
    monkeypatch.setattr(aw, "READY_SECS", 0.3)
    return started, ended


def test_launch_prefers_windows_terminal_and_records_the_session(tmp_path, monkeypatch):
    """Mutation: record before the holder reported -> red (no identities)."""
    started, ended = _fake_launch(monkeypatch, tmp_path, wt="C:\\wt.exe", behaviour={"wt": "ok"})
    record = aw.launch(tmp_path / "home", "att-0123456789ab", args=["hello there"], cwd="C:\\w")
    assert [t for t, _ in started] == ["wt"] and ended == []
    assert record["terminal"] == "wt" and record["unit"] == "self-learn-run-0123456789ab"
    assert record["job"].startswith("Local\\self-learn-run-0123456789ab-")
    assert record["holder"]["pid"] == 20 and record["session"]["pid"] == 21
    holder = started[0][1]
    assert holder[1:5] == ["-I", "-m", "self_learn.attention_windows", "hold"]
    spec = json.loads(Path(holder[-1]).read_text(encoding="utf-8"))
    assert (spec["program"], spec["args"], spec["cwd"], spec["job"]) == (
        "C:\\bin\\claude.exe", ["hello there"], "C:\\w", record["job"])


def test_launch_falls_back_to_a_console_when_windows_terminal_shows_nothing(tmp_path, monkeypatch):
    """Mutations: no fallback -> red; no clean-up of the silent attempt's
    job -> red; reuse the first job name -> red."""
    started, ended = _fake_launch(monkeypatch, tmp_path, wt="C:\\wt.exe",
                                  behaviour={"wt": "silent", "console": "ok"})
    record = aw.launch(tmp_path / "home", "att-0123456789ab", args=[], cwd="C:\\w")
    assert [t for t, _ in started] == ["wt", "console"] and record["terminal"] == "console"
    assert len(ended) == 1 and ended[0] != record["job"]


def test_launch_skips_windows_terminal_when_the_command_line_would_change(tmp_path, monkeypatch):
    started, _ended = _fake_launch(monkeypatch, tmp_path, wt="C:\\wt.exe",
                                   behaviour={"wt": "ok", "console": "ok"})
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "100%done"))
    record = aw.launch(tmp_path / "home", "att-0123456789ab", args=[], cwd="C:\\w")
    assert [t for t, _ in started] == ["console"] and record["terminal"] == "console"


def test_launch_reports_a_holder_that_could_not_start_the_session(tmp_path, monkeypatch):
    _fake_launch(monkeypatch, tmp_path, wt=None, behaviour={"console": "error"})
    with pytest.raises(aw.SessionError) as refused:
        aw.launch(tmp_path / "home", "att-0123456789ab", args=[], cwd="C:\\w")
    assert "did not start: denied" in str(refused.value)
    _fake_launch(monkeypatch, tmp_path, wt=None, behaviour={"console": "silent"})
    with pytest.raises(aw.SessionError) as silent:
        aw.launch(tmp_path / "home", "att-0123456789ab", args=[], cwd="C:\\w")
    assert "no session reported" in str(silent.value)
    from self_learn import provider

    monkeypatch.setattr(provider, "_installed_cli_path_windows", lambda: (None, "no native claude.exe on PATH"))
    with pytest.raises(aw.SessionError) as none:
        aw.launch(tmp_path / "home", "att-0123456789ab", args=[], cwd="C:\\w")
    assert "no installed claude.exe found" in str(none.value)


# ================================================================ Linux


@linux
def test_linux_never_loads_the_windows_module(tmp_path):
    from support import make_home

    home = make_home(tmp_path)
    """Every Linux form the lane touched, in a fresh interpreter: the list,
    a packet's option text, a claim, a stop refusal, a run refusal. None
    loads `attention_windows`. Mutation: import it at the top of
    `attention.py` -> red."""
    script = textwrap.dedent("""
        import sys
        from pathlib import Path
        from self_learn import attention, attention_answers, attention_packet
        home = Path(sys.argv[1])
        assert attention.read(home)["error"] is None
        attention_packet._does({"via": "fix"})
        attention_packet._display_path(str(Path.home() / "x"))
        for call in (lambda: attention_answers.stop(home, "att-000000000000"),
                     lambda: attention_answers.fix(home, "att-000000000000", "opt-restart")):
            try:
                call()
            except attention_answers.AnswerError:
                pass
        assert attention_answers.run(home, "att-000000000000").exit == attention_answers.EXIT_UNKNOWN
        attention_answers._write_claim(home, "att-000000000000", "s")
        loaded = [m for m in sys.modules if m.endswith("attention_windows") or m.startswith(("win32", "pywintypes"))]
        print(loaded)
        sys.exit(1 if loaded else 0)
    """)
    env = {k: v for k, v in os.environ.items() if k not in settings.AGENT_CALLER_MARKERS}
    env.update(SELF_LEARN_HOME=str(home), XDG_CACHE_HOME=str(tmp_path / "cache"),
               XDG_CONFIG_HOME=str(tmp_path / "config"), PATH="/usr/bin:/bin")
    done = subprocess.run([sys.executable, "-c", script, str(home)], env=env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr


@linux
def test_linux_packet_words_are_unchanged():
    from self_learn import attention_packet

    assert attention_packet._does({"via": "fix"}) == "restarts self-learn's host service (systemctl --user restart)"
    home = str(Path.home())
    assert attention_packet._display_path(home + "/a/b") == "~/a/b"


# ================================================================ Windows


_STANDIN = r'''
import ctypes, json, os, subprocess, sys, time
from ctypes import wintypes

here = os.path.dirname(os.path.abspath(__file__))
cfg = json.load(open(os.path.join(here, "standin.json"), encoding="utf-8"))
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32.GetCommandLineW.restype = wintypes.LPCWSTR
shell32.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
shell32.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
count = ctypes.c_int()
line = kernel32.GetCommandLineW()
words = shell32.CommandLineToArgvW(line, ctypes.byref(count))
argv = [words[i] for i in range(count.value)]
out = cfg["out"]
os.makedirs(out, exist_ok=True)


def publish(name, data):
    temp = os.path.join(out, name + ".tmp")
    with open(temp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(temp, os.path.join(out, name))


publish("session-%d.json" % os.getpid(), {"pid": os.getpid(), "argv": argv, "line": line, "cwd": os.getcwd()})
if cfg["mode"] == "exit":
    time.sleep(3)
    os._exit(0)


# Claude Code (a Bun program) starts its tool commands through libuv, which
# puts each child in a nested kill-on-close job that lets the child's own
# children break away silently. Do the same: the claim runs as a grandchild.
class Basic(ctypes.Structure):
    _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
                ("c", ctypes.c_size_t), ("d", ctypes.c_size_t), ("e", wintypes.DWORD),
                ("f", ctypes.c_size_t), ("g", wintypes.DWORD), ("h", wintypes.DWORD)]


class Extended(ctypes.Structure):
    _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("m", ctypes.c_size_t * 4)]


kernel32.CreateJobObjectW.restype = wintypes.HANDLE
kernel32.OpenProcess.restype = wintypes.HANDLE
job = kernel32.CreateJobObjectW(None, None)
info = Extended()
info.basic.LimitFlags = 0x2000 | 0x0800 | 0x1000  # KILL_ON_JOB_CLOSE, BREAKAWAY_OK, SILENT_BREAKAWAY_OK
assert kernel32.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info))
go = os.path.join(out, "go-%d" % os.getpid())
tool = (
    "import json, os, subprocess, sys, time\n"
    "go, out, claim, env, base = sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), json.loads(sys.argv[4]), sys.argv[5]\n"
    "while not os.path.exists(go): time.sleep(0.02)\n"
    "proc = subprocess.Popen(claim, env=env, stdout=open(os.path.join(out, 'claim.out'), 'w'), stderr=subprocess.STDOUT)\n"
    "sleeper = subprocess.Popen([base, '-c', 'import time; time.sleep(600)'])\n"
    "code = proc.wait()\n"
    "tmp = os.path.join(out, 'tool.tmp')\n"
    "open(tmp, 'w').write(json.dumps({'tool': os.getpid(), 'claim': proc.pid, 'code': code, 'sleeper': sleeper.pid}))\n"
    "os.replace(tmp, os.path.join(out, 'tool.json'))\n"
    "time.sleep(600)\n"
)
child = subprocess.Popen([cfg["base"], "-c", tool, go, out, json.dumps(cfg["claim"]), json.dumps(cfg["env"]), cfg["base"]])
process = kernel32.OpenProcess(0x0001 | 0x0100 | 0x1000, False, child.pid)  # TERMINATE, SET_QUOTA, QUERY_LIMITED
assert kernel32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(process)), ctypes.get_last_error()
open(go, "w").close()
time.sleep(600)
os._exit(0)
'''

_BASE = getattr(sys, "_base_executable", sys.executable)


def _claude_exe(folder: Path, out: Path, *, mode: str, claim: list[str] | None = None,
                env: dict | None = None) -> Path:
    """The stand-in ``claude.exe``: the base interpreter's copy with the
    DLLs it loads, a ``claude._pth`` limiting its path to the standard
    library and its own folder, and ``sitecustomize.py`` (the stand-in
    itself), which runs before the interpreter would open a script and
    ends the process, so its arguments are only recorded."""
    import shutil
    import sysconfig

    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "claude.exe"
    shutil.copy2(_BASE, target)
    for dll in Path(_BASE).parent.glob("*.dll"):
        if not (folder / dll.name).exists():
            shutil.copy2(dll, folder / dll.name)
    stdlib = sysconfig.get_paths()["stdlib"]
    dlls = str(Path(sys.base_prefix) / "DLLs")
    (folder / "claude._pth").write_text(f"{stdlib}\n{dlls}\n.\nimport site\n", encoding="utf-8")
    (folder / "sitecustomize.py").write_text(_STANDIN, encoding="utf-8")
    (folder / "standin.json").write_text(json.dumps({
        "out": str(out), "mode": mode, "base": _BASE, "claim": claim or [], "env": env or {},
    }), encoding="utf-8")
    return target


class _Pinned:
    """A process the test opened itself: its handle keeps the PID from
    being reused; ending acts on that handle only."""

    def __init__(self, pid: int) -> None:
        import win32api
        import win32con

        access = win32con.PROCESS_TERMINATE | win32con.SYNCHRONIZE | win32con.PROCESS_QUERY_LIMITED_INFORMATION
        self.pid = pid
        self.handle = win32api.OpenProcess(access, False, pid)

    def alive(self) -> bool:
        import win32event

        return win32event.WaitForSingleObject(self.handle, 0) == win32event.WAIT_TIMEOUT

    def end(self) -> None:
        import pywintypes
        import win32event
        import win32process

        if self.alive():
            try:
                win32process.TerminateProcess(self.handle, 1)
            except pywintypes.error as exc:
                if exc.winerror != 5:
                    raise
        if win32event.WaitForSingleObject(self.handle, 10000) != win32event.WAIT_OBJECT_0:
            raise AssertionError(f"cleanup: process {self.pid} did not end")
        self.handle.Close()


@pytest.fixture
def pins():
    """Pinned processes and run jobs (by name), ended after the test
    whatever it did; a failed cleanup fails the test."""
    pinned: list[_Pinned] = []
    jobs: list[str] = []

    class Pins:
        @staticmethod
        def pin(pid: int) -> _Pinned:
            pinned.append(_Pinned(pid))
            return pinned[-1]

        @staticmethod
        def job(name: str) -> None:
            jobs.append(name)

    yield Pins
    errors = []
    for name in jobs:
        try:
            job = aw._open_job(name, aw.JOB_OBJECT_TERMINATE)
            if job is not None:
                aw._terminate(job)
                job.Close()
        except Exception as exc:  # noqa: BLE001 -- every step is tried
            errors.append(f"{name}: {exc}")
    for process in pinned:
        try:
            process.end()
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))
    assert not errors, "cleanup failed: " + "; ".join(errors)


def _index(home: Path, rows: list[dict]) -> None:
    from ruamel.yaml import YAML

    from support import commit_all

    overseer = home / "overseer"
    overseer.mkdir(parents=True, exist_ok=True)
    (overseer / "latest-report.md").write_text(
        "# Overseer report\n\n## Examined\n- one\n\n## Questions for you\n"
        + "\n".join(f"- {r['id']}: a question" for r in rows)
        + "\n\n## Refused / could not do\n- none\n", encoding="utf-8")
    with open(overseer / "open-questions.yaml", "w", encoding="utf-8") as fh:
        YAML().dump({"questions": rows}, fh)
    commit_all(home, "seed overseer conversation")


def _ask(qid: str, title: str) -> dict:
    from self_learn.overseer import conversation

    return {
        "id": qid, "kind": "ask", "cases": [], "text": title,
        "why": "It changes how your desktop runs a service, outside self-learn.",
        "needs": "user", "because": "system-change", "default": conversation.SYSTEM_DEFAULT,
        "options": [{"id": "opt-yes", "label": "Yes, restart it", "effect": "approve"},
                    {"id": "opt-no", "label": "No, leave it", "effect": "decline"}],
        "recommend": {"option": "opt-yes", "reasoning": "it is stale"},
        "plan": {"summary": "Restart the daemon.", "cwd": None,
                 "checks": [{"say": "It is installed", "command": "sc query d"}],
                 "steps": [{"say": "Restart it", "command": "sc stop d", "sudo": False}], "files": []},
    }


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    """A ledger with one approved, not yet launched, change; the cache in a
    folder whose name carries spaces, `&`, `^`, `;` and a quote, so the
    brief path in Claude Code's message carries them too."""
    from support import make_home

    from self_learn import attention_answers as answers

    cache = tmp_path / AWKWARD / "cache"
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    home = make_home(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    _index(home, [_ask("q-restart-daemon", 'Restart the "daemon" & 100% of it ^ now; ok?')])
    first = next(i for i in attention.collect(home, all_items=True) if i["subject"] == "q-restart-daemon")
    result = answers.answer(home, first["id"], option="opt-yes", launch=False)
    assert result.state == "approved"
    approved = next(i for i in attention.collect(home, all_items=True) if i["kind"] == "approved.pending")
    return home, approved


def _claim_argv(item_id: str) -> list[str]:
    script = ("import sys\n"
              "from self_learn.primitives import capabilities\n"
              "capabilities.AVAILABLE['desktop'] = True\n"
              "from self_learn import cli\n"
              f"sys.exit(cli.main(['attention', 'claim', {item_id!r}, '--session', 'sess-standin']))\n")
    return [sys.executable, "-c", script]


def _child_env() -> dict:
    return {k: v for k, v in os.environ.items() if k not in settings.AGENT_CALLER_MARKERS}


def _use_standin(monkeypatch, exe: Path, *, wt: bool) -> None:
    from self_learn import provider

    monkeypatch.setattr(provider, "_installed_cli_path_windows", lambda: (str(exe), "installed (test)"))
    if not wt:
        monkeypatch.setattr(aw, "find_windows_terminal", lambda: None)


def _chain(pid: int) -> list[str]:
    """``pid`` and its ancestors as ``image[pid]``, for the report."""
    from self_learn.primitives import _procs_windows

    parents = dict(_procs_windows._process_parents())
    out, seen = [], set()
    while pid and pid not in seen and len(out) < 8:
        seen.add(pid)
        identity = procs.process_identity(pid)
        out.append(f"{Path(identity.image).name if identity else '?'}[{pid}]")
        pid = parents.get(pid, 0)
    return out


def _session_pids(out: Path, timeout=30.0) -> dict:
    found = _wait_for(lambda: sorted(out.glob("session-*.json")), timeout, "the stand-in to start")
    return json.loads(found[0].read_text(encoding="utf-8"))


def _run_claim_stop(ledger, tmp_path, monkeypatch, pins, *, wt: bool):
    from self_learn import attention_answers as answers

    home, approved = ledger
    item_id = approved["id"]
    out = tmp_path / "standin-out"
    exe = _claude_exe(tmp_path / AWKWARD / "bin", out, mode="session", claim=_claim_argv(item_id),
                      env=_child_env())
    _use_standin(monkeypatch, exe, wt=wt)
    window = None
    if wt:
        # A Windows Terminal already running: `wt.exe` hands the new window
        # to it, so the session's tab is that process's child, never ours.
        marker = tmp_path / "first-window.pid"
        first = [_BASE, "-c", f"import os, time; open({str(marker)!r}, 'w').write(str(os.getpid())); time.sleep(300)"]
        procs.spawn_detached(aw.wt_argv(aw.find_windows_terminal(), first))
        first_pid = int(_wait_for(lambda: marker.is_file() and marker.read_text(), 60, "a first Windows Terminal window"))
        pins.pin(first_pid)
        from self_learn.primitives import _procs_windows

        window = dict(_procs_windows._process_parents()).get(first_pid)
        print("first window:", " <- ".join(_chain(first_pid)))

    result = answers.run(home, item_id)
    assert result.exit == answers.EXIT_OK, result.message
    record = attention._run_record(home, item_id)
    pins.job(record["job"])
    holder, session = pins.pin(record["holder"]["pid"]), pins.pin(record["session"]["pid"])
    assert record["terminal"] == ("wt" if wt else "console")
    assert record["unit"] == attention.run_unit(item_id) and record["job"].startswith(f"Local\\{record['unit']}-")
    assert os.path.samefile(record["session"]["image"], exe) and holder.alive() and session.alive()
    print("session chain:", " <- ".join(_chain(session.pid)))
    # The terminal's own program: the holder, or the venv's python.exe
    # launcher that started it there. It must end with the stop, so the
    # console window closes, or the tab does.
    from self_learn.primitives import _procs_windows

    tab = holder
    parent = dict(_procs_windows._process_parents()).get(holder.pid)
    found = procs.process_identity(parent) if parent else None
    if found is not None and os.path.samefile(found.image, sys.executable) and \
            not os.path.samefile(record["holder"]["image"], sys.executable):
        tab = pins.pin(parent)
    if window is not None:
        host = dict(_procs_windows._process_parents()).get(tab.pid)
        assert host == window, f"the new tab is hosted by {host}, not the running Windows Terminal {window}"

    # Claude Code got exactly the brief's message, with every awkward character.
    seen = _session_pids(out)
    brief = attention.cache_dir(home) / "attention" / "runs" / item_id / "brief.md"
    assert seen["argv"][1:] == [answers._brief_text(item_id, approved["title"]).splitlines()[0]
                                + f" Read {brief} and follow it."]
    assert AWKWARD in seen["argv"][1] and seen["pid"] == session.pid

    # The claim, made from a grandchild inside a libuv-like nested job, is ours.
    tool = json.loads(_wait_for(lambda: (out / "tool.json").is_file() and (out / "tool.json").read_text(),
                                60, "the claim from inside the session"))
    tool_pins = [pins.pin(tool["tool"]), pins.pin(tool["sleeper"])]
    assert tool["code"] == 0, (out / "claim.out").read_text(errors="replace")
    claim = json.loads((attention.cache_dir(home) / "attention" / "claims" / f"{item_id}.json").read_text())
    assert claim["session"] == "sess-standin" and claim["unit"] == record["unit"]
    # Control: this test process, outside the job, is not in the session.
    assert aw.caller_unit(record, record["unit"]) is None
    listed = next(i for i in attention.read(home)["items"] if i["id"] == item_id)
    assert listed["state"] == "running" and listed["run"]["claimed_by"] == "sess-standin"
    assert attention.STOP_OPTION_ID in [o["id"] for o in listed["options"]]
    rerun = answers.run(home, item_id)
    assert rerun.exit == answers.EXIT_REFUSED  # claimed: never a second session

    said = answers.stop(home, item_id)
    assert said == answers.STOPPED_MESSAGE
    for pinned in (holder, session, *tool_pins):
        assert not pinned.alive(), f"{pinned.pid} outlived the session's stop"
    _wait_for(lambda: not tab.alive(), 15, "the terminal's own program to end")
    assert aw._open_job(record["job"], aw.JOB_OBJECT_QUERY) is None  # the job is gone with its holder
    listed = next(i for i in attention.read(home)["items"] if i["id"] == item_id)
    assert listed["state"] == "approved" and listed["run"] is None
    with pytest.raises(answers.AnswerError) as again:
        answers.stop(home, item_id)
    assert "no session has claimed it" in str(again.value)


@windows
def test_windows_run_in_a_new_console_claim_from_inside_and_stop(ledger, tmp_path, monkeypatch, pins):
    """The whole session through a console of its own. Mutations: the
    holder starts Claude Code before joining its job -> red (the claim is not
    ours, the tool outlives the stop); `stop` reports without waiting for
    the job to empty -> red; the claim's membership check skipped -> red (the
    control from this process)."""
    _run_claim_stop(ledger, tmp_path, monkeypatch, pins, wt=False)


@windows
def test_windows_run_in_windows_terminal_claim_from_inside_and_stop(ledger, tmp_path, monkeypatch, pins):
    """The same through `wt.exe`, when this machine has one: Windows Terminal
    starts the holder itself (`wt.exe` exits at once), and the job made by
    the holder still holds Claude Code and everything it starts."""
    if aw.find_windows_terminal() is None:
        pytest.skip(NO_WT)
    _run_claim_stop(ledger, tmp_path, monkeypatch, pins, wt=True)


@windows
def test_windows_a_session_that_exited_is_a_closed_terminal(ledger, tmp_path, monkeypatch, pins):
    """Claude Code exits on its own: its holder ends, the job goes, `run`
    opens a new terminal instead of saying one is open, and `stop` on a
    claim from it clears the hold with Linux's "already closed" words.
    Mutation: `session_open` true for a missing job -> red."""
    from self_learn import attention_answers as answers

    home, approved = ledger
    item_id = approved["id"]
    out = tmp_path / "standin-out"
    _use_standin(monkeypatch, _claude_exe(tmp_path / "bin", out, mode="exit"), wt=False)
    assert answers.run(home, item_id).exit == answers.EXIT_OK
    record = attention._run_record(home, item_id)
    pins.job(record["job"])
    holder = pins.pin(record["holder"]["pid"])
    _wait_for(lambda: not holder.alive(), 30, "the holder to end with its session")
    assert not aw.session_open(record, record["unit"])
    claims = attention.cache_dir(home) / "attention" / "claims"
    claims.mkdir(parents=True, exist_ok=True)
    (claims / f"{item_id}.json").write_text(json.dumps(
        {"session": "sess-gone", "at": record["at"], "unit": record["unit"]}), encoding="utf-8")
    assert answers.stop(home, item_id) == answers.ALREADY_CLOSED_MESSAGE
    assert attention._claim(home, item_id, attention._now()) is None
    again = answers.run(home, item_id)  # not "already open": a new terminal
    assert again.exit == answers.EXIT_OK and not again.already_open
    second = attention._run_record(home, item_id)
    pins.job(second["job"])
    pins.pin(second["holder"]["pid"])
    assert second["job"] != record["job"]
    # `claim` and `done` from a process outside the session (this one):
    # the claim names no unit, and the session that holds it closes the work.
    answers.claim(home, item_id, "sess-done")
    claim = json.loads((claims / f"{item_id}.json").read_text(encoding="utf-8"))
    assert claim["session"] == "sess-done" and claim["unit"] is None
    assert answers.done(home, item_id, session="sess-done", note="checked it by hand").startswith("out-")
    assert [i["kind"] for i in attention.collect(home, all_items=True)
            if i["subject"] == approved["subject"]] == ["decided.approved-done"]


@windows
def test_windows_a_program_that_cannot_start_is_reported_at_once(ledger, tmp_path, monkeypatch):
    """The holder is inside the session's job when it starts Claude Code, so
    a failure there is reported before anything closes the job (closing it
    would end the holder itself). Mutation: close the job handle before the
    report -> red (the launch waits out its bound: "no session reported")."""
    from self_learn import attention_answers as answers

    home, approved = ledger
    _use_standin(monkeypatch, tmp_path / "gone" / "claude.exe", wt=False)
    began = time.monotonic()
    result = answers.run(home, approved["id"])
    assert result.exit == answers.EXIT_REFUSED
    assert "did not start" in result.message and "no session reported" not in result.message, result.message
    assert time.monotonic() - began < aw.READY_SECS
    assert attention._run_record(home, approved["id"]) is None


@windows
def test_windows_login_terminal_runs_claude_alone_in_the_home_folder(ledger, tmp_path, monkeypatch, pins):
    """"Open a login terminal": the installed `claude.exe` with no
    arguments, in the home folder, held like any session. Mutation: pass
    the login launch an argument -> red."""
    from self_learn import attention_answers as answers

    home, _approved = ledger
    login = {"id": "att-0000000000aa", "kind": "hold.credentials", "class": "needs-you",
             "subject": "credentials@2026-11-28T10:00:00Z", "title": "Log in to Claude", "options": []}
    monkeypatch.setattr(answers, "_items", lambda _home: [login])
    out = tmp_path / "standin-out"
    _use_standin(monkeypatch, _claude_exe(tmp_path / AWKWARD / "bin", out, mode="exit"), wt=False)
    result = answers.run(home, login["id"], login=True)
    assert result.exit == answers.EXIT_OK, result.message
    assert result.message == "A terminal is open running claude: type /login there."
    record = attention._run_record(home, login["id"])
    pins.job(record["job"])
    pins.pin(record["holder"]["pid"])
    assert record["unit"] == attention.run_unit(login["id"])
    seen = _session_pids(out)
    assert seen["argv"][1:] == []
    assert os.path.samefile(seen["cwd"], os.path.expanduser("~"))


@windows
def test_windows_stale_and_foreign_records_never_end_a_job(ledger, tmp_path, pins):
    """A job of the recorded name that holds none of the recorded processes
    is never ended (refused, the claim kept); a record from before this boot
    is a closed terminal and its job is never even opened. Mutation: end the
    job by name without the membership check -> red (the sleeper dies)."""
    from self_learn import attention_answers as answers

    home, approved = ledger
    item_id = approved["id"]
    unit = attention.run_unit(item_id)
    name = f"Local\\{unit}-{uuid4().hex[:8]}"
    job = aw._create_job(name)
    sleeper = subprocess.Popen([_BASE, "-c", "import time; time.sleep(600)"])
    pinned = pins.pin(sleeper.pid)
    import win32api
    import win32con
    import win32job

    process = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, sleeper.pid)
    win32job.AssignProcessToJobObject(job, process)
    process.Close()
    me = aw._identity_record(os.getpid())
    record = {"unit": unit, "at": attention._iso(attention._now()), "job": name, "holder": me, "session": me}
    runs = attention.cache_dir(home) / "attention" / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    (runs / f"{item_id}.json").write_text(json.dumps(record), encoding="utf-8")
    claims = attention.cache_dir(home) / "attention" / "claims"
    claims.mkdir(parents=True, exist_ok=True)
    (claims / f"{item_id}.json").write_text(json.dumps(
        {"session": "sess-x", "at": record["at"], "unit": unit}), encoding="utf-8")
    try:
        assert aw._inspect(record, unit, aw.JOB_OBJECT_QUERY)[0] == "foreign"
        with pytest.raises(answers.AnswerError) as refused:
            answers.stop(home, item_id)
        assert "not the session" in str(refused.value) and pinned.alive()
        assert attention._claim(home, item_id, attention._now()) is not None
        old = {**me, "created": 1}  # 1601: before any boot
        (runs / f"{item_id}.json").write_text(json.dumps({**record, "holder": old, "session": old}),
                                              encoding="utf-8")
        assert answers.stop(home, item_id) == answers.ALREADY_CLOSED_MESSAGE and pinned.alive()
    finally:
        job.Close()  # kill-on-close: the sleeper goes with the test's own job
    _wait_for(lambda: not pinned.alive(), 15, "the test's own job to end its sleeper")


@windows
def test_windows_terminal_search_takes_path_files_and_the_users_store_alias_only(tmp_path, monkeypatch):
    """`wt.exe` from PATH only: an ordinary file there is taken; a symbolic
    link is passed over; the current folder is never searched. A Store
    alias is taken only from the user's own WindowsApps folder (checked on
    this machine's real one when it has the alias). Mutation: accept any
    reparse point -> red."""
    import shutil

    real = None
    local = aw._known_local_appdata()
    store = Path(local) / "Microsoft" / "WindowsApps" / "wt.exe" if local else None
    if store is not None and os.path.lexists(store):
        monkeypatch.setenv("PATH", str(store.parent))
        real = aw.find_windows_terminal()
        assert real is not None and Path(real) == store
    print("this machine's wt.exe:", real)
    plain, linked, cwd = tmp_path / "plain", tmp_path / "linked", tmp_path / "cwd"
    for folder in (plain, linked, cwd):
        folder.mkdir()
    shutil.copy2(_BASE, plain / "wt.exe")
    shutil.copy2(_BASE, cwd / "wt.exe")
    os.symlink(plain / "wt.exe", linked / "wt.exe")
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("PATH", str(linked))
    assert aw.find_windows_terminal() is None
    monkeypatch.setenv("PATH", os.pathsep.join([str(linked), str(plain)]))
    assert aw.find_windows_terminal() == str(plain / "wt.exe")


@windows
@pytest.mark.parametrize("state, broken", [
    ("stopped", True), ("failed", True), ("running", False), ("missing", False), ("unknown", False),
])
def test_windows_list_view_with_each_supervisor_status(ledger, monkeypatch, capsys, state, broken):
    """The list as the tray polls it (`attention --json` through the CLI,
    the gate opened for this test), with each answer the supervisor can
    give. Mutation: a `missing` task read as broken -> red."""
    from self_learn import cli
    from self_learn.primitives import capabilities

    home, _approved = ledger
    asked = []
    monkeypatch.setattr(supervisor, "status", lambda name, *, timeout: asked.append(name) or _status(state))
    monkeypatch.setitem(capabilities.AVAILABLE, "desktop", True)
    assert cli.main(["attention", "--json"]) == 0
    document = json.loads(capsys.readouterr().out)
    assert asked == [supervisor.host_name(home)]
    kinds = [i["kind"] for i in document["items"]]
    assert ("broken.host" in kinds) is broken
    assert document["state"] == ("broken" if broken else "needs-you" if document["counts"]["needs_you"] else "idle")


@windows
def test_windows_list_view_and_model_free_forms_against_the_real_scheduler(ledger, monkeypatch, capsys):
    """No task is registered for this scratch ledger: the real supervisor
    says `missing`, the list has no broken item and never raises, and the
    model-free forms (seen, packet) run. The packet's fix words are the
    Windows ones."""
    from self_learn import attention_packet, cli
    from self_learn.primitives import capabilities

    home, approved = ledger
    monkeypatch.setitem(capabilities.AVAILABLE, "desktop", True)
    assert aw.host_status(home)[1].state == "missing"
    began = time.monotonic()
    assert cli.main(["attention", "--json"]) == 0
    assert time.monotonic() - began < 30
    document = json.loads(capsys.readouterr().out)
    assert document["error"] is None and "broken.host" not in [i["kind"] for i in document["items"]]
    assert cli.main(["attention", "packet", approved["id"], "--json"]) == 0
    packet = json.loads(capsys.readouterr().out)
    assert packet["item"]["id"] == approved["id"]
    assert cli.main(["attention", "seen", approved["id"]]) == 0
    assert attention_packet._does({"via": "fix"}) == aw.FIX_DOES
    assert attention_packet._display_path(str(Path.home() / "a" / "b")) == "~\\a\\b"
    with pytest.raises(aw.SessionError) as missing:
        aw.fix(home)
    assert aw.REGISTER_HINT in str(missing.value)


_HOST = r"""
import ctypes, os, sys, time
from pathlib import Path
out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
(out / "pids.tmp").write_text(str(os.getpid()))
os.replace(out / "pids.tmp", out / f"pid-{os.getpid()}")
kernel = ctypes.WinDLL("kernel32", use_last_error=True)
kernel.OpenEventW.restype = ctypes.c_void_p
kernel.OpenEventW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
event = kernel.OpenEventW(0x00100000, 0, os.environ.get("SELF_LEARN_SUPERVISOR_STOP_EVENT", ""))
deadline = time.monotonic() + 600
while time.monotonic() < deadline:
    if event and kernel.WaitForSingleObject(event, 200) == 0:
        sys.exit(0)
    time.sleep(0.05)
"""


@scheduler
def test_windows_fix_restarts_a_real_host_task(ledger, tmp_path, monkeypatch, pins):
    """A registered host task that is not running and has no heartbeat is
    the "host has stopped" item; "Restart self-learn" restarts it through
    Task Scheduler and says so in Linux's shape. Cleanup removes the task
    and ends the pinned host."""
    from self_learn import attention_answers as answers
    from self_learn.primitives import _supervisor_tasks as tasks

    home, _approved = ledger
    name = supervisor.host_name(home)
    host = tmp_path / "host.py"
    host.write_text(_HOST, encoding="utf-8")
    out = tmp_path / "host-out"
    supervisor.register(name, [_BASE, str(host), str(out)], description="self-learn attention test host",
                        home=home)
    try:
        assert supervisor.status(name).state == "stopped"
        (item,) = [i for i in attention.collect(home, all_items=True) if i["kind"] == "broken.host"]
        assert name in item["_why"]
        said = answers.fix(home, item["id"], "opt-restart")
        assert said == f"{name} restarted; the item ends when its heartbeat is fresh again"
        started = _wait_for(lambda: sorted(out.glob("pid-*")), 30, "the restarted host")
        pins.pin(int(started[0].name.split("-")[1]))
        assert supervisor.status(name).state == "running"
        assert not [i for i in attention.collect(home, all_items=True) if i["kind"] == "broken.host"]
    finally:
        errors = []
        try:
            found = tasks.query(name)
            if not isinstance(found, tasks.QueryFailed) and found is not None:
                if found[0] in tasks.RUNNING_STATES:
                    tasks.end(name, timeout=30)
                tasks._schtasks("/Delete", name, ["/TN", name, "/F"], 30)
            if tasks.query(name) is not None:
                errors.append(f"{name} is still registered")
        except Exception as exc:  # noqa: BLE001 -- every step is tried
            errors.append(f"{name}: {exc}")
        assert not errors, "cleanup failed: " + "; ".join(errors)
