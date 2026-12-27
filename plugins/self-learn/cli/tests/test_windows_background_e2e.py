"""Parity plan 7I: background work on native Windows, end to end (the
``background`` and ``supervisor`` capabilities switched on,
S-196).

Every command runs through the unmodified ``cli.main`` (in this process) or
the installed ``self-learn.exe`` (in a child), on a scratch ledger, profile
and cache, with no capability patched. The model is always the fake SDK
client (``sdksession/fake.py``, played by ``test_windows_sdk_e2e.Actor``), or,
where a session must stay open, the same suite's ``HangingClient`` with a
stand-in ``claude.exe`` (a copy of the interpreter). Nothing here starts a
real Claude Code or reaches a model.

- Both systems: the table releases ``serve``, ``worker kick`` and the bare
  job verbs and keeps every ``attention`` form refused; one host tick
  (``serve --max-ticks 1``) runs the catch-up mine, the steward and the
  overseer inside the host and starts no detached run. The Windows branches
  that Linux can run with an ``os`` named ``"nt"`` and fakes at the
  operating-system seams only: a second watchdog reads the first one's
  spawn as an attempt (exactly one catch-up run), the doctor's host row
  reads the host task's registration, and ``teach`` no longer says that
  background analysis is unavailable.
- Windows only, through real processes: the ``attention`` forms are refused
  before any write; ``teach`` with no host running starts the detached
  worker and exactly one catch-up mine, both of which outlive it and finish;
  with a host run by hand, the watchdog pokes it (no detached mine) and
  ``serve --stop`` ends it with exit 0; a catch-up run's model session is
  contained (ending the run ends the stand-in ``claude.exe`` and its child);
  a host under a Task Scheduler task registered through the supervisor
  interface starts, is reported by the doctor, kicks a detached worker,
  restarts on new code (exit 75, relaunched), is relaunched after a crash,
  refuses a duplicate launcher, and stops cleanly; a stop wins over a
  restart requested a moment before it; and a catch-up mine running inside
  the host ends with the host when the task is ended.

Cleanup never acts on a bare process number: every process the tests may
have to end is pinned by a handle opened once its image and creation time
were checked, and every task a test registers is removed by its own name.
"""

from __future__ import annotations

from drafting_rollback import drafting_suite  # noqa: F401
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from self_learn import cli, miner, provider, serve, worker
from self_learn.invocation_sdk import backend
from self_learn.primitives import capabilities, procs, supervisor
from support import days_ago, git
from test_windows_sdk_e2e import (  # noqa: F401 - fixtures used by name
    Actor,
    _seed,
    _transcript_row,
    child_env,
    last_json,
    ledger,
    run,
    teach_behaviour,
)
from test_windows_serve import _NtOs, kicks  # noqa: F401 - the kicks fixture

windows = pytest.mark.skipif(os.name != "nt", reason="native Windows background integration")

HERE = Path(__file__).resolve().parent

#: Waits for a process or a file: well above what the runner takes when the
#: contract holds, short enough that a broken one fails inside the job.
_SECS = 90.0
TICK_SECS = "5"


def _wait_for(predicate, timeout=_SECS, what="condition"):
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.1)


# ==========================================================================
# The table (both systems)
# ==========================================================================


def test_the_table_releases_background_work_and_keeps_the_desktop_off(monkeypatch):
    """The background forms are released; in a profile with the desktop
    switched off (its rollback switch, on since S-197) every
    `attention` form is refused and the background forms still run."""
    assert capabilities.AVAILABLE["background"] is True and capabilities.AVAILABLE["supervisor"] is True
    monkeypatch.setitem(capabilities.AVAILABLE, "desktop", False)
    parser = cli._build_parser()
    released = [["serve"], ["serve", "--restart"], ["serve", "--max-ticks", "1"], ["worker"],
                ["worker", "kick"], ["mine"], ["steward"], ["doctor"], ["--selftest"],
                ["teach", "--route"]]
    if os.name == "nt":
        released.append(["serve", "--stop"])
    for argv in released:
        assert capabilities.refused(parser.parse_args(argv), parser) is None, argv
    from test_windows_capture import all_forms

    forms = [(argv, form) for argv, form, verb in all_forms(parser) if verb == "attention"]
    assert {"attention", "attention run", "attention fix", "attention stop", "attention seen",
            "attention check-login"} <= {form for _, form in forms}
    for argv, form in forms:
        assert capabilities.refused(parser.parse_args(argv), parser) == "attention", argv


# ==========================================================================
# Windows branches Linux can run (an `os` named "nt", OS seams faked)
# ==========================================================================


def test_a_second_watchdog_reads_the_first_spawn_as_an_attempt(kicks):
    """The teach's watchdog spawns the catch-up run; the kicked worker's own
    watchdog runs a moment later, before that run has touched its marker:
    it must read the spawn as an attempt (cooling), so exactly one run
    starts."""
    assert miner.maybe_kick(kicks.home) == "spawned"
    assert miner.maybe_kick(kicks.home) == "cooling"
    assert [child.argv[-4:] for child in kicks.spawned] == [["mine", "run", "--trigger", "kick"]]


def test_the_watchdog_still_spawns_once_the_cooldown_has_passed(kicks):
    """Control: the marker the spawn wrote is an ordinary attempt, and ages."""
    assert miner.maybe_kick(kicks.home) == "spawned"
    old = time.time() - miner.ATTEMPT_COOLDOWN_SECS - 60
    os.utime(miner.miner_dir() / "miner.last-attempt", (old, old))
    assert miner.maybe_kick(kicks.home) == "spawned"
    assert len(kicks.spawned) == 2


class _Status:
    def __init__(self, state, raw="Ready", last_result=None, boom=False):
        self.found = supervisor.ServiceStatus(state, raw, last_result)
        self.boom = boom
        self.asked: list[tuple[str, float]] = []

    def __call__(self, name, *, timeout):
        self.asked.append((name, timeout))
        if self.boom:
            raise RuntimeError("task scheduler went away")
        return self.found


@pytest.mark.parametrize("state, raw, last, verdict, words", [
    ("missing", "missing", None, "SKIP", "no host task is registered for this ledger on this machine"),
    ("stopped", "Ready", 0, "FAIL", "is registered (stopped, last result 0) but no heartbeat was ever seen"),
    ("running", "Running", 267009, "FAIL", "is registered (running, last result 267009) but no heartbeat"),
    ("unknown", "query failed: timed out", None, "WARN", "could not ask Task Scheduler about the host task"),
], ids=["missing", "stopped", "running", "unknown"])
def test_the_doctor_host_row_reads_the_task_on_windows(tmp_path, monkeypatch, state, raw, last, verdict, words):
    home = tmp_path / "ledger"
    home.mkdir()
    monkeypatch.setattr(provider, "os", _NtOs())
    status = _Status(state, raw, last)
    monkeypatch.setattr(supervisor, "status", status)
    monkeypatch.setattr(supervisor, "host_name", lambda h=None: "\\self-learn\\host-test")
    row = provider._serve_row(home)
    assert (row.verdict, row.name) == (verdict, "serve"), row
    assert words in row.detail and "not installed" not in row.detail, row.detail
    assert "steward_last_run_at=never" in row.detail and status.asked == [("\\self-learn\\host-test", 5.0)]
    # The web UI service needs the desktop, still off.
    with monkeypatch.context() as m:  # the desktop's rollback profile
        m.setitem(capabilities.AVAILABLE, "desktop", False)
        ui = provider._ui_row()
    assert (ui.verdict, ui.detail) == ("SKIP", "not installed: the web UI service is not available on this "
                                       "machine yet")


def test_the_doctor_host_row_never_raises_and_reads_a_heartbeat_as_before(tmp_path, monkeypatch):
    home = tmp_path / "ledger"
    home.mkdir()
    monkeypatch.setattr(provider, "os", _NtOs())
    monkeypatch.setattr(supervisor, "host_name", lambda h=None: "\\self-learn\\host-test")
    monkeypatch.setattr(supervisor, "status", _Status("running", boom=True))
    row = provider._serve_row(home)
    assert row.verdict == "WARN" and "task scheduler went away" in row.detail, row
    # With a fresh heartbeat the shared logic decides, and Task Scheduler is not asked.
    serve.write_heartbeat(serve.cache_dir_readonly(home), pid=1, next_job="mine", tick_secs=60)
    asked = _Status("missing")
    monkeypatch.setattr(supervisor, "status", asked)
    row = provider._serve_row(home)
    assert row.verdict == "PASS" and "heartbeat fresh" in row.detail and asked.asked == [], row
    # The rollback profile: supervisor off reads as not installed, as before.
    monkeypatch.setitem(capabilities.AVAILABLE, "supervisor", False)
    row = provider._serve_row(home)
    assert (row.verdict, row.detail.split(";")[0]) == (
        "SKIP", "not installed: the background host is not available on this machine yet"), row


def _age_heartbeat(cache: Path, secs: float, **fields) -> float:
    path = serve.heartbeat_path(cache)
    record = {**json.loads(path.read_text(encoding="utf-8")), **fields, "ts": time.time() - secs}
    path.write_text(json.dumps(record), encoding="utf-8")
    return record["ts"]


def test_a_waiting_windows_host_keeps_its_heartbeat_fresh(tmp_path):
    """Between ticks the Windows host rewrites its heartbeat, so it never
    reads as gone for the moment before the next tick's first write (when
    `serve --stop` refused and the watchdog would have started a detached
    run beside it). Only its own record between jobs is rewritten."""
    import threading

    from self_learn import _serve_windows as sw

    home = tmp_path / "ledger"
    home.mkdir()
    cache = worker.cache_dir(home)
    stop = threading.Event()
    serve.write_heartbeat(cache, pid=os.getpid(), next_job="mine at 03:30", tick_secs=4.0)
    runs = [{"job": "mine", "at": "2026-12-25T03:30:00", "why": None, "held": False}]
    old = _age_heartbeat(cache, 3.9, next=runs)  # nearly a tick old
    host, sw._host = sw._host, sw.WindowsHost(home, cache, stop, tick_secs=4.0)
    try:
        assert sw.stop_wanted(cache, stop) is False
        beat = serve.read_heartbeat(cache)
        assert beat["ts"] > old + 3 and beat["next_job"] == "mine at 03:30" and beat["tick_secs"] == 4.0
        assert beat["next"] == runs
        assert "running" not in beat and serve.heartbeat_is_fresh(cache)
        # A young heartbeat is left as it is.
        sw.stop_wanted(cache, stop)
        assert serve.read_heartbeat(cache)["ts"] == beat["ts"]
        # Another process's record, and one written while a job runs, are never rewritten.
        for fields in ({"pid": os.getpid() + 1}, {"running": "mine", "running_since": time.time()}):
            serve.write_heartbeat(cache, pid=os.getpid(), next_job="x", tick_secs=4.0)
            stale = _age_heartbeat(cache, 3.9, **fields)
            sw.stop_wanted(cache, stop)
            assert serve.read_heartbeat(cache)["ts"] == stale, fields
    finally:
        sw._host = host
    # Control: with no host running here nothing is rewritten.
    serve.write_heartbeat(cache, pid=os.getpid(), next_job="x", tick_secs=4.0)
    stale = _age_heartbeat(cache, 3.9)
    sw.stop_wanted(cache, stop)
    assert serve.read_heartbeat(cache)["ts"] == stale


@pytest.mark.parametrize("outcome", ["spawned", "disabled"])
def test_teach_no_longer_says_background_analysis_is_unavailable(monkeypatch, capsys, outcome):
    monkeypatch.setattr(cli, "os", _NtOs())
    monkeypatch.setattr(worker, "kick", lambda home, no_push=False: outcome)
    cli._kick_after_capture()
    err = capsys.readouterr().err
    assert ("worker: analysis window opened" in err) is (outcome == "spawned")
    assert "not available on Windows" not in err
    # Control: the rollback profile still says it.
    monkeypatch.setitem(capabilities.AVAILABLE, "background", False)
    cli._kick_after_capture()
    assert ("background analysis is not available on Windows yet" in capsys.readouterr().err) is (
        outcome == "disabled")


# ==========================================================================
# One host tick, in this process (both systems)
# ==========================================================================


def _commit(home: Path, rel: str, text: str) -> None:
    path = home / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    git(home, "add", "--", rel)
    git(home, "commit", "-q", "-m", f"scratch {rel}")


def _mine_target_at(target: float):
    """A stand-in for `serve._today_mine_target` that says today's nightly
    mine target is *target*. The real one is today's `miner.schedule_time`
    (03:30 plus jitter), so on a ledger never mined the host's first tick
    mines only once that time has passed today: before it, at 00:46, the
    tick rightly waits. Pinning the target a minute in the past makes "the
    night's target has passed and no mine has run since" hold at any hour
    (the pattern of `test_serve.py`, which pins the same seam)."""
    return lambda cache_dir, now, home=None: target


def test_one_host_tick_runs_the_catch_up_mine_the_steward_and_the_overseer(ledger, capsys, tmp_path,
                                                                          monkeypatch):
    """`serve --max-ticks 1` on a ledger never mined, with a lesson the
    worker proposed and an overseer whose last run was ten days ago: the
    tick runs the catch-up mine, the steward (which decides the lesson) and
    the overseer (the week's catch-up run), each inside the host, and starts
    no detached run. Today's mine target is pinned in the past, so the
    result does not depend on the hour (the overseer's catch-up does not:
    a run ten days ago is before every week boundary)."""
    monkeypatch.setattr(serve, "_today_mine_target", _mine_target_at(time.time() - 60))
    monkeypatch.setenv("SELF_LEARN_TRANSCRIPTS_DIR", str(tmp_path / "no-transcripts"))
    monkeypatch.setattr(miner, "_spawn_run", lambda *a, **k: pytest.fail("the host spawned a mine"))
    monkeypatch.setattr(worker, "_spawn_window", lambda *a, **k: pytest.fail("the host spawned a worker"))
    rid = teach_behaviour(capsys)
    code, out, err = run(capsys, "worker", "run", "--json")
    assert (code, last_json(out)["proposed"]) == (0, 1), (out, err)
    _commit(ledger.ledger, "overseer/coverage.yaml", f'last_run_at: "{days_ago(10)}"\n')
    Actor.calls.clear()
    code, out, err = run(capsys, "serve", "--max-ticks", "1")
    assert code == 0, err
    code, out, _ = run(capsys, "mine", "status", "--json")
    runs = json.loads(out)["runs"]
    assert len(runs) == 1, runs
    code, out, _ = run(capsys, "show", rid, "--json")
    assert json.loads(out)["status"] == "rejected", out  # the steward ran
    records = sorted((ledger.ledger / "cases" / "runs").glob("*.json"))
    actors = [json.loads(p.read_text(encoding="utf-8")) for p in records]
    assert any((r.get("actor"), r.get("status")) == ("overseer", "complete") for r in actors), actors
    heartbeat = serve.read_heartbeat(worker.cache_dir(ledger.ledger))
    assert heartbeat is not None and heartbeat["pid"] == os.getpid()


# ==========================================================================
# Windows, for real: children, a by-hand host, a Task Scheduler task
# ==========================================================================

#: Loaded by every interpreter started with the test's PYTHONPATH.
SITECUSTOMIZE = """
import os, sys
if os.environ.get("W10_TESTS"):
    sys.path.insert(0, os.environ["W10_TESTS"])
    import test_windows_background_e2e as w11
    w11.child_start()
"""

#: The Task Scheduler task's command: a task starts with the user's logon
#: environment, so this applies the test's scratch environment (written to
#: a file the task names) before anything reads it, does what the
#: sitecustomize does, and then runs the unmodified CLI's `serve`.
WRAPPER = """
import json, os, sys
saved = json.loads(open(sys.argv[1], encoding="utf-8").read())
os.environ.update(saved)
sys.path.insert(0, saved["W10_TESTS"])
import test_windows_background_e2e as w11
w11.child_start()
from self_learn import cli
sys.exit(cli.main(["serve"]))
"""


def _created_now() -> int:
    """This process's creation time, in the units `procs.process_identity` uses."""
    import ctypes
    from ctypes import wintypes

    times = [wintypes.FILETIME() for _ in range(4)]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    assert kernel32.GetProcessTimes(kernel32.GetCurrentProcess(), *[ctypes.byref(t) for t in times])
    return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime


def child_start() -> None:
    """In a self-learn child: record this process (its id, creation time,
    parent and command line) for the test to pin, then the stand-in model."""
    folder = os.environ.get("W11_SELVES")
    if folder:
        created = _created_now()
        record = {"pid": os.getpid(), "ppid": os.getppid(), "created": created, "argv": list(sys.orig_argv)}
        path = Path(folder) / f"{os.getpid()}-{created}"
        path.with_suffix(".tmp").write_text(json.dumps(record), encoding="utf-8")
        os.replace(path.with_suffix(".tmp"), path.with_suffix(".json"))
    target = os.environ.get("W11_MINE_TARGET")
    if target:  # the test's pinned mine target (`_mine_target_at`), in every child
        serve._today_mine_target = _mine_target_at(float(target))
    import test_windows_sdk_e2e as kit

    kit.child_setup()


def _filetime(epoch: float) -> int:
    return int((epoch + 11644473600) * 10_000_000)


class _Pinned:
    """A process opened by handle once its image (and, when known, its
    creation time) matched; every later check and the end go through the
    handle, never through the number."""

    def __init__(self, pid: int, images: tuple[str, ...], *, created: int | None = None,
                 not_before: int | None = None):
        import win32api
        import win32con

        access = win32con.PROCESS_TERMINATE | win32con.SYNCHRONIZE | win32con.PROCESS_QUERY_LIMITED_INFORMATION
        self.handle = win32api.OpenProcess(access, False, pid)
        self.pid = pid
        identity = procs.process_identity(pid)
        ok = (identity is not None and Path(identity.image).name.lower() in images
              and (created is None or identity.created == created)
              and (not_before is None or identity.created >= not_before))
        if not ok:
            self.handle.Close()
            raise LookupError(f"process {pid} is not the one expected ({identity})")

    def alive(self) -> bool:
        import win32event

        return win32event.WaitForSingleObject(self.handle, 0) == win32event.WAIT_TIMEOUT

    def exit_code(self) -> int:
        import win32process

        return win32process.GetExitCodeProcess(self.handle)

    def end(self, code: int = 1) -> None:
        import pywintypes
        import win32event
        import win32process

        if self.alive():
            try:
                win32process.TerminateProcess(self.handle, code)
            except pywintypes.error as exc:  # already exiting: the wait decides
                if exc.winerror != 5:
                    raise
        if win32event.WaitForSingleObject(self.handle, 15000) != win32event.WAIT_OBJECT_0:
            raise AssertionError(f"process {self.pid} did not end")


class _Box:
    """A scratch ledger and profile (`test_windows_sdk_e2e.child_env`), this
    suite's sitecustomize, the processes the children record, and every
    task and process the test made, ended at teardown."""

    def __init__(self, sandbox, env, tmp_path: Path):
        self.sandbox, self.env, self.tmp = sandbox, env, tmp_path
        self.home = sandbox.ledger
        self.selves = tmp_path / "selves"
        self.selves.mkdir()
        site = tmp_path / "site11"
        site.mkdir()
        (site / "sitecustomize.py").write_text(SITECUSTOMIZE, encoding="utf-8")
        env.update(PYTHONPATH=str(site), W11_SELVES=str(self.selves),
                   SELF_LEARN_SERVE_TICK_SECS=TICK_SECS,
                   SELF_LEARN_TRANSCRIPTS_DIR=str(tmp_path / "transcripts"),
                   # a host's first tick mines at any hour (see `_mine_target_at`)
                   W11_MINE_TARGET=str(time.time() - 60))
        (tmp_path / "transcripts").mkdir()
        for key in ("SELF_LEARN_SERVE_TICK_SECS", "SELF_LEARN_TRANSCRIPTS_DIR"):
            os.environ[key] = env[key]  # this process reads the same (restored by the fixture)
        self.pins: dict[tuple[int, int], _Pinned] = {}
        self.popens: list[subprocess.Popen] = []
        self.tasks: list[str] = []
        self.files: list[Path] = []
        self.started = _filetime(time.time() - 5)

    # ---------------------------------------------------------- processes

    def records(self) -> list[dict]:
        """Every self-learn child recorded so far, each pinned as it appears
        (one already gone is kept as a record, unpinned)."""
        out = []
        for path in sorted(self.selves.glob("*.json")):
            record = json.loads(path.read_text(encoding="utf-8"))
            key = (record["pid"], record["created"])
            if key not in self.pins:
                try:
                    self.pins[key] = _Pinned(record["pid"], ("python.exe", "pythonw.exe"),
                                             created=record["created"])
                except Exception:  # noqa: BLE001 -- it ended before the open
                    self.pins[key] = None  # type: ignore[assignment]
            out.append(record)
        return out

    def pinned(self, record: dict) -> _Pinned | None:
        self.records()
        return self.pins.get((record["pid"], record["created"]))

    def matching(self, *tail: str) -> list[dict]:
        return [r for r in self.records() if r["argv"][-len(tail):] == list(tail)]

    def wait_ended(self, records, timeout=_SECS, what="the recorded processes to end"):
        _wait_for(lambda: not any((p := self.pinned(r)) is not None and p.alive() for r in records),
                  timeout, what)

    def pin_standins(self, ready: dict) -> list[_Pinned]:
        found = [_Pinned(ready["pids"][0], ("claude.exe",), not_before=self.started),
                 _Pinned(ready["pids"][1], ("python.exe",), not_before=self.started)]
        for p in found:
            self.pins[(p.pid, -len(self.pins) - 1)] = p
        return found

    def cli(self) -> str:
        return str(Path(sys.executable).with_name("self-learn.exe"))

    def sl(self, *argv: str, env=None) -> subprocess.CompletedProcess:
        return subprocess.run([self.cli(), *argv], env=env or self.env, cwd=self.sandbox.host,
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=180)

    def teach(self, env=None) -> subprocess.CompletedProcess:
        from test_windows_sdk_e2e import INSTRUCTION, TRIGGER

        result = self.sl("teach", "--skill", "s", "--type", "behavior", "--kind", "anti-pattern",
                         "--trigger", TRIGGER, "--instruction", INSTRUCTION, "--no-push", "--json", env=env)
        assert result.returncode == 0, result.stderr
        return result

    def by_hand(self, *argv: str) -> subprocess.Popen:
        """A long-running command whose output goes to a file (a pipe nobody
        reads would fill and stop it)."""
        self.by_hand_log = self.tmp / f"by-hand-{uuid4().hex[:8]}.log"
        with open(self.by_hand_log, "wb") as out:
            proc = subprocess.Popen([self.cli(), *argv], env=self.env, cwd=self.sandbox.host,
                                    stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        self.popens.append(proc)
        return proc

    # ---------------------------------------------------------- the host

    def cache(self) -> Path:
        return worker.cache_dir(self.home)

    def host_up(self, after: set[int] | None = None) -> dict:
        """The record of the host serving now (a fresh heartbeat naming a
        recorded `serve` process not in *after*)."""
        def current():
            beat = serve.read_heartbeat(self.cache()) or {}
            if not serve.heartbeat_is_fresh(self.cache()):
                return None
            hosts = [r for r in self.records() if _is_host(r)]
            found = [r for r in hosts if r["pid"] == beat.get("pid") and r["pid"] not in (after or set())]
            return found[0] if found else None

        return _wait_for(current, what="a host with a fresh heartbeat")

    def register(self, extra_env: dict[str, str] | None = None) -> str:
        """A host task for this ledger, registered through the supervisor
        interface; its command is WRAPPER with this test's environment."""
        name = supervisor.host_name(self.home)
        self.tasks.append(name)
        saved = {k: v for k, v in {**self.env, **(extra_env or {})}.items() if _carried(k)}
        envfile = self.tmp / f"task-env-{uuid4().hex[:8]}.json"
        envfile.write_text(json.dumps(saved), encoding="utf-8")
        wrapper = self.tmp / "task-host.py"
        wrapper.write_text(WRAPPER, encoding="utf-8")
        supervisor.register(name, [sys.executable, str(wrapper), str(envfile)],
                            description="self-learn background e2e test host", home=self.home)
        return name

    def log(self, name: str) -> str:
        from self_learn.primitives import _supervisor_tasks as tasks

        path = supervisor.state_dir(self.home) / f"{tasks.leaf(name)}.log"
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

    def close(self) -> None:
        from self_learn.primitives import _supervisor_tasks as tasks

        errors = []
        for name in self.tasks:
            try:
                found = tasks.query(name)
                if found is not None and not isinstance(found, tasks.QueryFailed) and found[0] in tasks.RUNNING_STATES:
                    tasks.end(name, timeout=30)
                supervisor.unregister(name, timeout=60)
                if supervisor.status(name).state != "missing":
                    errors.append(f"{name} is still registered")
            except Exception as exc:  # noqa: BLE001 -- every step is tried
                errors.append(f"{name}: {exc}")
        for proc in self.popens:
            if proc.poll() is None:
                proc.kill()
            try:
                proc.wait(timeout=30)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"popen {proc.pid}: {exc}")
        self.records()
        for pin in self.pins.values():
            if pin is None:
                continue
            try:
                pin.end()
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
            finally:
                pin.handle.Close()
        for path in self.files:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                errors.append(f"{path}: {exc}")
        assert not errors, "cleanup failed: " + "; ".join(errors)


def _is_host(record: dict) -> bool:
    """A host: `self-learn serve` by hand, or the task's command."""
    argv = record["argv"]
    return argv[-1:] == ["serve"] or (len(argv) >= 2 and Path(argv[-2]).name == "task-host.py")


#: What the task's environment file carries: the scratch locations and this
#: suite's variables, and the program search path; never anything else
#: (the runner's own tokens stay out of the file).
_CARRIED = {"PATH", "PATHEXT", "SYSTEMROOT", "SystemRoot", "COMSPEC", "TEMP", "TMP", "HOME", "USERPROFILE",
            "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "CODEX_HOME", "PYTHONUTF8",
            "PYTHONIOENCODING"}
_CARRIED_PREFIXES = ("SELF_LEARN_", "XDG_", "W10_", "W11_", "WIN_PD_OVERRIDE_", "GIT_")
_NEVER = ("SELF_LEARN_SUPERVISOR_", "SELF_LEARN_SERVE_RESTART_ID", "SELF_LEARN_SERVE_STARTED_AT",
          "SELF_LEARN_OVERRIDE_")


def _carried(key: str) -> bool:
    if key.startswith(_NEVER) or key == "PYTHONPATH":
        return False
    return key in _CARRIED or key.startswith(_CARRIED_PREFIXES)


@pytest.fixture()
def box(child_env, tmp_path, monkeypatch):
    sandbox, env = child_env
    for var in ("SELF_LEARN_SERVE_TICK_SECS", "SELF_LEARN_TRANSCRIPTS_DIR"):
        monkeypatch.setenv(var, os.environ.get(var, ""))  # restored after the test
    monkeypatch.setattr(backend, "ClaudeSDKClient", Actor)
    the_box = _Box(sandbox, env, tmp_path)
    try:
        yield the_box
    finally:
        the_box.close()


def _backdate_mine(box: _Box, days: float = 2.0) -> None:
    """The last mine finished and was attempted *days* ago: the watchdog's
    stale leg (more than a day) is open."""
    old = time.time() - days * 86400
    for name in ("miner.last-run", "miner.last-attempt"):
        path = miner.miner_dir() / name
        if path.exists():
            os.utime(path, (old, old))


def _one_session(box: _Box) -> None:
    """A ledger whose miner has initialised its cursor and has one new
    session to read: the next mine makes one model call."""
    code = cli.main(["mine", "run", "--json"])
    assert code == 0
    folder = Path(os.environ["SELF_LEARN_TRANSCRIPTS_DIR"]) / "w11-host-repo"
    folder.mkdir(parents=True, exist_ok=True)
    sid = "0a1b2c3d-0000-4000-8000-0000000000b1"
    lines = [_transcript_row("user", "please stop editing .storage while HA runs", sid, box.sandbox.host, 1),
             _transcript_row("assistant", "Understood; I will stop the container first.", sid,
                             box.sandbox.host, 2)]
    (folder / f"{sid}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    _backdate_mine(box)


def _ready(box: _Box, what: str) -> dict:
    path = Path(box.env["W10_READY"])
    return _wait_for(lambda: path.is_file() and json.loads(path.read_text(encoding="utf-8")),
                     what=what)


@windows
def test_windows_desktop_forms_stay_refused_before_any_write(ledger, capsys, tmp_path, monkeypatch):
    """In the desktop's rollback profile (the switch off; on since
    S-197), every `attention` form (the inbox, its runs and the
    login check) is refused before dispatch: nothing committed, nothing
    written, nothing started."""
    from test_windows_capture import all_forms

    monkeypatch.setitem(capabilities.AVAILABLE, "desktop", False)
    monkeypatch.setattr(procs, "spawn_detached", lambda *a, **k: pytest.fail("spawned"))
    parser = cli._build_parser()
    before = git(ledger.ledger, "rev-parse", "HEAD").stdout
    entries = sorted(tmp_path.rglob("*"))
    forms = [argv for argv, _form, verb in all_forms(parser) if verb == "attention"]
    assert len(forms) >= 10, forms
    for argv in forms:
        assert run(capsys, *argv) == (1, "", "self-learn attention: unavailable in Windows capture mode\n"), argv
    assert git(ledger.ledger, "rev-parse", "HEAD").stdout == before
    assert sorted(tmp_path.rglob("*")) == entries and Actor.calls == []


def test_the_bare_job_verbs_run_and_print_their_usage(ledger, capsys):
    """The bare `worker`, `mine` and `steward` forms need `background`: they
    are dispatched now (their watchdog runs, auto-kicks off here) and print
    their usage, as on Linux; nothing is committed and no model is asked."""
    before = git(ledger.ledger, "rev-parse", "HEAD").stdout
    for verb in ("worker", "mine", "steward"):
        code, out, err = run(capsys, verb)
        assert "unavailable in Windows capture mode" not in err, (verb, err)
        assert code == cli.EXIT_USAGE and f"usage: self-learn {verb}" in out + err, (verb, code, out, err)
    assert git(ledger.ledger, "rev-parse", "HEAD").stdout == before and Actor.calls == []


@windows
def test_windows_teach_with_no_host_starts_the_worker_and_exactly_one_catch_up_mine(box):
    """A fresh ledger (never mined), both auto-kicks on, no host: `teach`
    says the analysis window opened (not that it is unavailable), and starts
    exactly two detached runs, the worker and one catch-up mine (the kicked
    worker's own watchdog reads the first spawn as an attempt); both outlive
    the teach, finish, and the worker's proposal lands."""
    env = dict(box.env, SELF_LEARN_WORKER_AUTOKICK="1", SELF_LEARN_MINER_AUTOKICK="1")
    teach = box.teach(env)
    rid = last_json(teach.stdout)["id"]
    assert "worker: analysis window opened" in teach.stderr, teach.stderr
    assert "miner: catch-up run spawned" in teach.stderr, teach.stderr
    assert "not available on Windows" not in teach.stderr
    (taught,) = box.matching("--no-push", "--json")
    proposal = box.home / "skills" / "s" / "proposals" / f"{rid}.yaml"
    _wait_for(lambda: proposal.is_file(), what="the detached worker's proposal")
    workers = box.matching("worker", "run", "--coalesce")
    mines = box.matching("mine", "run", "--trigger", "kick")
    assert len(workers) == 1 and len(mines) == 1, box.records()
    # Both started after the teach did (their parent is the environment's
    # python launcher, which the teach started).
    assert workers[0]["created"] > taught["created"] and mines[0]["created"] > taught["created"]
    box.wait_ended(workers + mines, what="the detached worker and mine to finish")
    time.sleep(2)  # nothing else starts after them
    assert len(box.matching("mine", "run", "--trigger", "kick")) == 1, box.records()
    code, out, err = run_cli("mine", "status", "--json")
    assert code == 0 and len(json.loads(out)["runs"]) == 1, (out, err)


def run_cli(*argv: str) -> tuple[int, str, str]:
    """`cli.main` with its output captured outside pytest's capsys (used
    where a test also holds children)."""
    import contextlib
    import io

    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


@windows
def test_windows_a_host_run_by_hand_is_poked_and_stops_on_serve_stop(box):
    """`self-learn serve` in a terminal: its first tick runs the fresh
    ledger's catch-up mine inside it; with the last mine more than a day
    old, the watchdog pokes it (no detached mine) and the host mines again;
    a `teach` then starts the detached worker as on Linux; `serve --stop`
    ends the host with exit 0."""
    proc = box.by_hand("serve")
    host = box.host_up()
    _wait_for(lambda: len(json.loads(run_cli("mine", "status", "--json")[1])["runs"]) == 1,
              what="the host's catch-up mine")
    assert box.matching("mine", "run", "--trigger", "kick") == []
    _backdate_mine(box)
    os.environ["SELF_LEARN_MINER_AUTOKICK"] = "1"
    try:
        assert miner.maybe_kick(box.home) == "poked"
    finally:
        os.environ["SELF_LEARN_MINER_AUTOKICK"] = "0"
    _wait_for(lambda: len(json.loads(run_cli("mine", "status", "--json")[1])["runs"]) == 2,
              what="the poked host to mine again")
    teach = box.teach(dict(box.env, SELF_LEARN_WORKER_AUTOKICK="1", SELF_LEARN_MINER_AUTOKICK="1"))
    assert "worker: analysis window opened" in teach.stderr and "catch-up run spawned" not in teach.stderr
    # The detached worker records itself once its interpreter has started.
    workers = _wait_for(lambda: box.matching("worker", "run", "--coalesce"), what="the detached worker")
    box.wait_ended(workers, what="the detached worker")
    assert len(box.matching("worker", "run", "--coalesce")) == 1
    assert box.matching("mine", "run", "--trigger", "kick") == []
    stop = box.sl("serve", "--stop")
    assert stop.returncode == 0 and json.loads(stop.stdout)["host_pid"] == host["pid"], stop.stderr
    assert proc.wait(timeout=_SECS) == 0, box.by_hand_log.read_text(encoding="utf-8", errors="replace")
    assert not box.pinned(host).alive()


@windows
def test_windows_a_catch_up_run_contains_its_model_session(box):
    """The watchdog's detached catch-up mine reads a session through the
    SDK seam: its stand-in `claude.exe` (and that program's own child) is in
    the run's job, so ending the run, abruptly, ends them too."""
    _one_session(box)
    env = dict(box.env, SELF_LEARN_MINER_AUTOKICK="1", SELF_LEARN_WORKER_AUTOKICK="0", W10_MODE="hang")
    status = box.sl("status", env=env)
    assert status.returncode == 0 and "miner: catch-up run spawned" in status.stderr, status.stderr
    ready = _ready(box, "the catch-up run's session")
    (mine,) = box.matching("mine", "run", "--trigger", "kick")
    assert ready["self"] == mine["pid"] and ready["contained"] is True, (ready, mine)
    standins = box.pin_standins(ready)
    assert all(p.alive() for p in standins), "the session outlives the command that kicked it"
    box.pinned(mine).end()
    _wait_for(lambda: not any(p.alive() for p in standins), 20, "the stand-in and its child to end with the run")


@windows
def test_windows_the_host_task_lifecycle(box):
    """A host task registered through the supervisor interface: started,
    reported by the doctor, kicking a detached worker, restarting on new
    code (exit 75, relaunched), relaunched after a crash, refusing a
    duplicate launcher, and stopped cleanly."""
    from self_learn.primitives import _supervisor_tasks as tasks

    name = box.register()
    supervisor.start(name)
    first = box.host_up()
    code, out, err = run_cli("doctor")
    assert "doctor: PASS serve — heartbeat fresh" in out, out
    if capabilities.AVAILABLE["desktop"]:  # no desktop task is registered for this scratch ledger
        assert "doctor: SKIP ui — no web UI or tray task is registered for this ledger" in out, out
    else:
        assert "doctor: SKIP ui — not installed: the web UI service is not available" in out, out

    # A kick with the host running starts the detached worker, as on Linux.
    kick = box.sl("worker", "kick", env=dict(box.env, SELF_LEARN_WORKER_AUTOKICK="1"))
    assert (kick.returncode, kick.stdout.strip()) == (0, "worker kick: spawned"), kick.stderr
    kicked = _wait_for(lambda: box.matching("worker", "run", "--coalesce"), what="the kicked worker")
    box.wait_ended(kicked, what="the kicked worker")
    assert len(box.matching("worker", "run", "--coalesce")) == 1

    # A second launcher for the same task is refused; a second start is a no-op.
    duplicate = subprocess.run([str(tasks.launcher_path()), "--name", tasks.leaf(name), "--state-dir",
                                str(supervisor.state_dir(box.home)), "--home", str(box.home), "--",
                                sys.executable, "-c", "raise SystemExit(9)"], timeout=60)
    assert duplicate.returncode == supervisor.LAUNCHER_ALREADY_RUNNING_EXIT
    supervisor.start(name)
    assert [r["pid"] for r in box.records() if _is_host(r)] == [first["pid"]]

    # New code: a source file appears in the package; two ticks later the
    # host exits 75 between jobs and its launcher starts the new image.
    probe = serve._code_root() / f"_w11_probe_{uuid4().hex[:8]}.py"
    box.files.append(probe)
    probe.write_text("# a landing\n", encoding="utf-8")
    second = box.host_up(after={first["pid"]})
    assert box.pinned(first).exit_code() == supervisor.RESTART_REQUESTED_EXIT
    log = box.log(name)
    assert "the self-learn code changed" in log and "restarting the host process between jobs" in log, log

    # A crash: the host is ended abruptly; the launcher starts it again.
    box.pinned(second).end(3)
    third = box.host_up(after={first["pid"], second["pid"]})
    assert "the command exited 3; relaunching" in box.log(name)

    supervisor.stop(name, timeout=tasks.HOST_STOP_TIMEOUT_SECS)
    assert supervisor.status(name) == supervisor.ServiceStatus("stopped", "Ready", 0)
    assert box.pinned(third).exit_code() == 0
    assert "the command stopped on request with exit 0 (graceful stop)" in box.log(name)
    time.sleep(float(TICK_SECS) + 1)
    code, out, err = run_cli("doctor")
    assert "doctor: FAIL serve — heartbeat is stale" in out, out
    assert f"the host task {name} is stopped (Ready, last result 0)" in out, out


@windows
def test_windows_a_stop_wins_over_a_restart_under_the_task(box):
    name = box.register()
    supervisor.start(name)
    host = box.host_up()
    receipt = serve.request_restart(box.cache())
    code, out, err = run_cli("serve", "--stop")
    assert code == 0, err
    _wait_for(lambda: not box.pinned(host).alive(), what="the host to stop")
    assert box.pinned(host).exit_code() == 0
    _wait_for(lambda: supervisor.status(name).state == "stopped", what="the task to read as stopped")
    assert supervisor.status(name).last_result == 0
    time.sleep(2 * float(TICK_SECS))
    assert [r["pid"] for r in box.records() if _is_host(r)] == [host["pid"]], "nothing relaunched it"
    result = Path(receipt["result_path"])
    outcome = json.loads(result.read_text(encoding="utf-8")) if result.is_file() else {}
    assert outcome.get("status") != "restarted", outcome


@windows
def test_windows_a_catch_up_mine_inside_the_host_ends_with_the_host(box):
    """The host task's first tick runs the due mine as a job inside the
    host (no detached run); its model session is contained, so ending the
    task (Task Scheduler's End) ends the host, the stand-in `claude.exe`
    and that program's own child."""
    from self_learn.primitives import _supervisor_tasks as tasks

    _one_session(box)
    name = box.register({"W10_MODE": "hang"})
    supervisor.start(name)
    ready = _ready(box, "the host's mine session")
    hosts = [r for r in box.records() if _is_host(r)]
    assert [h["pid"] for h in hosts] == [ready["self"]] and ready["contained"] is True, (ready, hosts)
    assert box.matching("mine", "run", "--trigger", "kick") == []
    standins = box.pin_standins(ready)
    heartbeat = serve.read_heartbeat(box.cache())
    assert heartbeat is not None and heartbeat.get("running") == "mine", heartbeat
    tasks.end(name, timeout=30)
    host = box.pinned(hosts[0])
    _wait_for(lambda: not host.alive() and not any(p.alive() for p in standins), 20,
              "the host, the stand-in and its child to end with the task")
