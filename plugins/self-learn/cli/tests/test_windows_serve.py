"""The background host (`serve`) and its kicks on Windows.

Two kinds of test:

- Logic tests run on every platform. They reach the Windows branches of
  ``serve``, ``worker`` and ``miner`` by giving that one module an ``os``
  whose ``name`` is ``"nt"`` (everything else is the real ``os``), and
  replace the two operating-system seams the branches have: the launcher's
  stop event (``serve._WindowsHost._watch_launcher``) and the detached
  launch (``procs.spawn_detached``). Every job is a stand-in; no model is
  ever called.
- Windows tests run the real host (``self-learn serve`` through
  ``cli.main``) under the real ``self-learn-supervise`` launcher, with a
  stand-in tick (``serve._run_tick`` replaced in the host process: it
  consumes a poke, runs one stand-in job through ``serve.run_one_job`` and
  writes the heartbeat), and the real kicks with stand-in children (a
  ``self_learn`` package on ``PYTHONPATH`` that only records itself and
  sleeps). Cleanup acts only on launchers the test started and on process
  handles it opened itself; a cleanup that fails fails the test.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import sysconfig
import textwrap
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from self_learn import cli, miner, serve, worker
from self_learn.primitives import capabilities, procs, supervisor

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows host contract")

_REAL_SYNC_VENV = serve._sync_venv


def _environment_changes(monkeypatch):
    """The uv project files read one way when the host starts and another
    on every later check: the venv needs a sync before new code can run."""
    reads = []

    def fingerprint(project=None):
        reads.append(project)
        return "at-start" if len(reads) == 1 else "changed"

    monkeypatch.setattr(serve, "env_fingerprint", fingerprint)


class _NtOs:
    """The real ``os`` in every respect but its name."""

    name = "nt"

    def __getattr__(self, attr):
        return getattr(os, attr)


@pytest.fixture
def host(tmp_path, monkeypatch):
    """A scratch ledger and cache, the Windows branches of ``serve`` on any
    platform, and nothing that could start real work."""
    home, cache = tmp_path / "ledger", tmp_path / "cache"
    home.mkdir()
    cache.mkdir()
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    for name in ("INVOCATION_ID", serve._RESTART_ID_ENV, supervisor.STOP_EVENT_ENV,
                 "SELF_LEARN_GEMINI_API_KEY", "GEMINI_API_KEY", "SELF_LEARN_EMBED_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(serve, "os", _NtOs())
    monkeypatch.setattr(serve, "_windows_host", None)
    monkeypatch.setattr(serve, "_sweep_cache", lambda h: None)
    monkeypatch.setattr(serve, "_new_code_imports", lambda: (True, ""))
    monkeypatch.setattr(serve, "_sync_venv", lambda p: pytest.fail("synced the venv"))
    monkeypatch.setattr(serve, "_restart_on_new_code", lambda h: False)
    monkeypatch.setattr(serve, "_hold_notice", lambda *a: pytest.fail("wrote a ledger notice"))
    yield SimpleNamespace(home=home, cache=cache)
    assert sorted(p.name for p in home.iterdir()) == []  # cache only, never the ledger


@pytest.fixture
def launcher_event(monkeypatch):
    """The host runs under a launcher: its stop event "opens"."""
    opened = []

    def watch(self, name):
        opened.append(name)
        if sys.platform == "win32":  # a real (unnamed) handle, so the host can close it
            import win32event

            self.launcher_event = win32event.CreateEvent(None, True, False, None)
        else:
            self.launcher_event = "fake-launcher-event"

    monkeypatch.setenv(supervisor.STOP_EVENT_ENV, "Local\\fake-stop")
    monkeypatch.setattr(serve._WindowsHost, "_watch_launcher", watch)
    return opened


def _stand_in_ticks(monkeypatch, body=None):
    ticks = []

    def tick(home, cache_dir, *, now, pid, tick_secs):
        ticks.append(now)
        if body is not None:
            serve.run_one_job(cache_dir, serve.Job("stand-in", "stand-in", body), pid=pid,
                              tick_secs=tick_secs, home=home)
        serve.write_heartbeat(cache_dir, pid=pid, next_job="stand-in", tick_secs=tick_secs)
        return []

    monkeypatch.setattr(serve, "_run_tick", tick)
    return ticks


def _journal(cache):
    path = cache / serve.SERVE_JOURNAL_FILENAME
    return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []


# ====================================================== stopping (any platform)


def test_stop_request_is_cache_only_and_needs_a_live_host(host):
    assert serve.request_stop(host.cache) == {
        "requested": False,
        "reason": "no host is running for this ledger (its heartbeat is missing or stale)"}
    assert not (host.cache / "serve.stop").exists()
    serve.write_heartbeat(host.cache, pid=4242, next_job=None, tick_secs=60)
    receipt = serve.request_stop(host.cache)
    request = json.loads((host.cache / "serve.stop").read_text())
    assert receipt == {"requested": True, "id": request["id"], "host_pid": 4242}
    assert abs(request["requested_at"] - time.time()) < 5


def test_cli_stop_prints_a_receipt_and_never_starts_the_loop(host, monkeypatch, capsys):
    monkeypatch.setattr(cli, "os", _NtOs())
    monkeypatch.setattr(serve, "run_forever", lambda *a, **k: pytest.fail("started the loop"))
    monkeypatch.setattr(cli.worker, "cache_dir", lambda h: host.cache)
    args = SimpleNamespace(restart=False, stop=True, max_ticks=None)
    assert cli._cmd_serve(args) == 1  # no live host: refused, nothing written
    assert json.loads(capsys.readouterr().out)["requested"] is False
    serve.write_heartbeat(host.cache, pid=7, next_job=None, tick_secs=60)
    assert cli._cmd_serve(args) == 0
    assert json.loads(capsys.readouterr().out)["requested"] is True
    assert (host.cache / "serve.stop").is_file()


@pytest.mark.parametrize("how", ["stop-request", "sigterm"])
def test_a_stop_during_a_job_lets_it_finish_then_exits_0(host, monkeypatch, how):
    """The Windows stop request does what SIGTERM does on Linux: the job
    that is running finishes, no further tick starts, and the exit is 0."""
    if how == "sigterm":
        monkeypatch.setattr(serve, "os", os)  # the platform's own SIGTERM path
    events = []

    def job():
        events.append("started")
        if how == "stop-request":
            assert serve.request_stop(host.cache)["requested"]  # the job's heartbeat is fresh
        else:
            signal.raise_signal(signal.SIGTERM)
        time.sleep(0.2)
        events.append("finished")

    ticks = _stand_in_ticks(monkeypatch, job)
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.05, max_ticks=20) == 0
    assert events == ["started", "finished"] and len(ticks) == 1
    if how == "stop-request":
        assert not (host.cache / "serve.stop").exists()
        assert [row["status"] for row in _journal(host.cache)] == ["stop-requested"]


def test_an_idle_host_takes_a_stop_request_within_about_a_second(host, monkeypatch):
    ticks = _stand_in_ticks(monkeypatch)
    sent = []

    def request():
        sent.append(time.monotonic())
        serve.request_stop(host.cache)

    timer = threading.Timer(0.3, request)
    timer.start()
    try:
        assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=30, max_ticks=5) == 0
    finally:
        timer.join()
    assert len(ticks) == 1 and time.monotonic() - sent[0] < 1.6


@pytest.mark.parametrize("age, stops", [(serve.STOP_REQUEST_MAX_AGE_SECS + 60, False), (5, True)])
def test_a_stop_request_waiting_at_start_is_honoured_only_while_young(host, monkeypatch, age, stops):
    (host.cache / "serve.stop").write_text(json.dumps({"requested_at": time.time() - age, "id": "x"}))
    ticks = _stand_in_ticks(monkeypatch)
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.01, max_ticks=2) == 0
    assert len(ticks) == (0 if stops else 2)
    assert not (host.cache / "serve.stop").exists()


def test_the_launchers_stop_event_sets_the_stop_flag(host, monkeypatch, launcher_event):
    """The event's watcher calls ``stop.set()``; standing in for the watcher
    thread, so does this test (the real event is the Windows test below)."""
    ticks = _stand_in_ticks(monkeypatch)
    timer = threading.Timer(0.3, lambda: serve._windows_host.stop.set())
    timer.start()
    try:
        assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=30, max_ticks=5) == 0
    finally:
        timer.join()
    assert launcher_event == ["Local\\fake-stop"] and len(ticks) == 1


# ===================================================== restarting (any platform)


def test_a_restart_under_the_launcher_exits_75_and_the_next_image_records_it(
        host, monkeypatch, launcher_event):
    receipt = serve.request_restart(host.cache)
    ticks = _stand_in_ticks(monkeypatch)
    monkeypatch.setattr(serve, "_reexec", serve._reexec)  # the real one: no execve on Windows
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.05,
                             max_ticks=20) == supervisor.RESTART_REQUESTED_EXIT
    assert len(ticks) == 1, "the restart is taken between ticks and ends the loop"
    result = json.loads(Path(receipt["result_path"]).read_text())
    assert result["status"] == "restarting" and (host.cache / "serve.restart.claimed").is_file()
    assert serve.read_heartbeat(host.cache)["next_job"] == "restarting on request"
    assert serve._RESTART_ID_ENV not in os.environ
    # The launcher starts the next image with its own environment.
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.01, max_ticks=1) == 0
    result = json.loads(Path(receipt["result_path"]).read_text())
    assert result["status"] == "restarted" and not (host.cache / "serve.restart.claimed").exists()
    assert serve._RESTART_ID_ENV not in os.environ


def test_a_new_image_does_not_claim_a_refused_request(host, monkeypatch):
    claimed = host.cache / "serve.restart.claimed"
    claimed.write_text(json.dumps({"id": "abc", "requested_at": time.time()}))
    serve._restart_result(host.cache, "abc", "refused", "fixture")
    serve._recover_restart(host.cache)
    assert json.loads(serve._restart_result_path(host.cache, "abc").read_text())["status"] == "refused"
    assert serve._RESTART_ID_ENV not in os.environ and not claimed.exists()


def test_a_restart_by_hand_is_refused_before_any_sync_and_the_host_keeps_running(host, monkeypatch):
    receipt = serve.request_restart(host.cache)
    monkeypatch.setattr(serve, "_new_code_imports", lambda: pytest.fail("checked imports"))
    _environment_changes(monkeypatch)  # a sync would be due, and must not run
    ticks = _stand_in_ticks(monkeypatch)
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.01, max_ticks=3) == 0
    assert len(ticks) == 3
    result = json.loads(Path(receipt["result_path"]).read_text())
    assert result["status"] == "refused" and "started by hand" in result["error"]
    assert not (host.cache / "serve.restart.claimed").exists()


def test_new_code_by_hand_is_held_on_the_old_code(host, monkeypatch):
    notices = []
    monkeypatch.setattr(serve, "_hold_notice", lambda home, why: notices.append(why))
    watch = serve._CodeWatch(running="old", running_env="old", started_at=1)
    serve._attempt_reexec(host.home, host.cache, watch, pid=1, tick_secs=60, current="new",
                          env_now="old", moment=time.time())
    assert watch.refused == "new" and len(notices) == 1 and "started by hand" in notices[0]
    assert [row["status"] for row in _journal(host.cache)] == ["reexec-refused"]


def test_a_sync_that_finds_files_in_use_holds_the_host_on_its_code(host, monkeypatch, launcher_event):
    receipt = serve.request_restart(host.cache)
    monkeypatch.setattr(serve, "_sync_venv", _REAL_SYNC_VENV)
    monkeypatch.setattr(serve, "_project_root", lambda: host.cache)
    _environment_changes(monkeypatch)
    monkeypatch.delenv("UV", raising=False)
    calls = []

    def run_bounded(argv, *, timeout, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 2, stdout="", stderr=(
            "error: failed to remove file `python.exe`: The process cannot access the file "
            "because it is being used by another process. (os error 32)\n"))

    monkeypatch.setattr(serve.procs, "run_bounded", run_bounded)
    ticks = _stand_in_ticks(monkeypatch)
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.01, max_ticks=3) == 0
    assert len(ticks) == 3, "no relaunch onto an environment that could not be synced"
    assert calls == [["uv", "sync", "--project", str(host.cache), "--inexact"]]  # PATH only
    result = json.loads(Path(receipt["result_path"]).read_text())
    assert result["status"] == "refused"
    assert result["error"].startswith("uv sync failed: files are in use by a running self-learn process")
    assert "(os error 32)" in result["error"]


def test_a_windows_sync_without_uv_says_so(monkeypatch, tmp_path):
    monkeypatch.delenv("UV", raising=False)

    def missing(argv, **kwargs):
        raise FileNotFoundError(2, "not found", argv[0])

    monkeypatch.setattr(serve.procs, "run_bounded", missing)
    ok, why = serve._windows_sync_venv(tmp_path, 5)
    assert not ok and why.startswith("no `uv`")


# ================================================= the embedding key (any platform)


@pytest.mark.parametrize("env, said", [({}, True), ({"GEMINI_API_KEY": "fixture-key"}, False),
                                       ({"SELF_LEARN_EMBED_PROVIDER": "none"}, False)])
def test_an_absent_embedding_key_is_said_once_per_start(host, monkeypatch, capsys, env, said):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    _stand_in_ticks(monkeypatch)
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.01, max_ticks=3) == 0
    err = capsys.readouterr().err
    assert err.count("no SELF_LEARN_GEMINI_API_KEY or GEMINI_API_KEY") == (1 if said else 0)
    assert "fixture-key" not in err


# ============================================================= kicks (any platform)


@pytest.fixture
def kicks(tmp_path, monkeypatch):
    """The Windows branches of the kicks, with the background capability
    open and every detached launch recorded instead of made."""
    home = tmp_path / "ledger"
    home.mkdir()
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    monkeypatch.setenv("SELF_LEARN_WORKER_AUTOKICK", "1")
    monkeypatch.setenv("SELF_LEARN_MINER_AUTOKICK", "1")
    monkeypatch.delenv(worker.FOLLOWON_DEPTH_ENV, raising=False)
    monkeypatch.setattr(worker, "os", _NtOs())
    monkeypatch.setattr(miner, "os", _NtOs())
    monkeypatch.setitem(capabilities.AVAILABLE, "background", True)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("a Popen on the Windows path"))
    spawned = []

    def spawn_detached(argv, *, cwd=None, env=None, log_path=None):
        spawned.append(SimpleNamespace(argv=list(argv), cwd=cwd, env=dict(env), log_path=log_path))
        from self_learn.primitives._detached import DetachedChild

        return DetachedChild(pid=os.getpid(), broke_away=True, in_job=False)

    monkeypatch.setattr(procs, "spawn_detached", spawn_detached)
    return SimpleNamespace(home=home, spawned=spawned)


def test_windows_kicks_refuse_while_background_is_off(kicks, monkeypatch):
    monkeypatch.setitem(capabilities.AVAILABLE, "background", False)
    assert worker.kick(kicks.home) == miner.maybe_kick(kicks.home) == "disabled"
    assert kicks.spawned == []


def test_windows_worker_kick_detaches_the_linux_command(kicks):
    assert worker.kick(kicks.home, no_push=True) == "spawned"
    (child,) = kicks.spawned
    assert child.argv == [sys.executable, "-m", "self_learn.cli", "worker", "run", "--coalesce"]
    assert child.cwd == str(kicks.home) and child.log_path == worker._p("worker.log")
    assert child.env[worker.NO_PUSH_ENV] == "1" and child.env[worker.FOLLOWON_DEPTH_ENV] == "1"
    assert worker._p("worker.window").read_text().strip() == str(os.getpid())


@pytest.mark.parametrize("no_push", [False, True])
def test_windows_miner_watchdog_detaches_the_linux_command_with_no_live_host(kicks, monkeypatch, no_push):
    monkeypatch.setenv(worker.NO_PUSH_ENV, "1")  # an ambient value never leaks into the child
    assert miner.maybe_kick(kicks.home, no_push=no_push) == "spawned"
    (child,) = kicks.spawned
    assert child.argv == [sys.executable, "-m", "self_learn.cli", "mine", "run", "--trigger", "kick"]
    assert child.cwd == str(kicks.home) and child.log_path == miner.miner_dir() / "miner.log"
    assert (worker.NO_PUSH_ENV in child.env) is no_push


def test_windows_miner_watchdog_pokes_a_live_host_instead(kicks):
    cache = worker.cache_dir(kicks.home)
    serve.write_heartbeat(cache, pid=1, next_job=None, tick_secs=60)
    assert miner.maybe_kick(kicks.home) == "poked"
    assert kicks.spawned == [] and (cache / "serve.poke").is_file()


# ============================================================== Windows, for real


_HOST = textwrap.dedent(r"""
    import os, sys, time
    from pathlib import Path

    out = Path(sys.argv[1])
    if len(sys.argv) > 2:  # a base interpreter: load the environment's packages
        import site
        site.addsitedir(sys.argv[2])
    from self_learn import cli, serve
    from self_learn.primitives import capabilities

    capabilities.AVAILABLE.update(background=True, supervisor=True)
    with open(out / "launches", "a", encoding="utf-8") as fh:
        fh.write(f"{os.getpid()} {time.time()}\n")

    def tick(home, cache_dir, *, now, pid, tick_secs):
        # Stand-in for every job the real tick could run: no model, ever.
        if serve._consume_poke(cache_dir):
            serve.run_one_job(cache_dir, serve.Job("stand-in", "stand-in",
                              lambda: (out / "poked").write_text(str(os.getpid()))),
                              pid=pid, tick_secs=tick_secs, home=home)
        if (out / "crash").exists():
            (out / "crash").unlink()
            os._exit(3)
        serve.write_heartbeat(cache_dir, pid=pid, next_job="stand-in", tick_secs=tick_secs)
        return []

    serve._run_tick = tick
    serve._sweep_cache = lambda home: None
    (out / "pid.tmp").write_text(str(os.getpid()))
    os.replace(out / "pid.tmp", out / "pid")
    rc = cli.main(["serve"])
    (out / f"exit-{os.getpid()}").write_text(str(rc))
    sys.exit(rc)
""")

#: How long a Windows test waits for a process or a file: well above what
#: the runner takes when the contract holds (seconds), short enough that
#: a broken contract fails inside the job's time limit.
_PROCESS_SECS = 25.0

_STAND_IN_CLI = textwrap.dedent(r"""
    import json, os, sys, time
    from pathlib import Path

    out = Path(os.environ["W7_STAND_IN_OUT"])
    record = {"argv": sys.argv[1:], "cwd": os.getcwd(), "pid": os.getpid()}
    (out / f"child-{os.getpid()}.tmp").write_text(json.dumps(record))
    os.replace(out / f"child-{os.getpid()}.tmp", out / f"child-{os.getpid()}.json")
    time.sleep(120)
""")

_KICKER = textwrap.dedent(r"""
    import os, sys
    from self_learn import cli
    from self_learn.primitives import capabilities, procs

    # Whatever this kicker started without breaking away dies with it (a
    # kill-on-close job, as a launcher or a Claude Code session may hold).
    procs.contain_self()
    import subprocess
    control = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    with open(sys.argv[2], "w", encoding="utf-8") as fh:
        fh.write(str(control.pid))
    capabilities.AVAILABLE.update(ledger=True, sdk=True, background=True)
    os.environ["PYTHONPATH"] = sys.argv[1]  # what the kicked children import
    sys.exit(cli.main(["worker", "kick"]))
""")


def _wait_for(predicate, timeout=_PROCESS_SECS, what="condition"):
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.1)


class _Pinned:
    """A process the test opened itself: the handle keeps its PID from being
    reused, and the identity read through it says what it is."""

    def __init__(self, pid):
        import win32api
        import win32con

        access = win32con.PROCESS_TERMINATE | win32con.SYNCHRONIZE | win32con.PROCESS_QUERY_LIMITED_INFORMATION
        self.handle = win32api.OpenProcess(access, False, pid)
        self.pid = pid
        identity = procs.process_identity(pid)
        assert identity is not None and Path(identity.image).name.lower() == "python.exe", (pid, identity)

    def alive(self):
        import win32event

        return win32event.WaitForSingleObject(self.handle, 0) == win32event.WAIT_TIMEOUT

    def end(self):
        import pywintypes
        import win32event
        import win32process

        if self.alive():
            try:
                win32process.TerminateProcess(self.handle, 1)
            except pywintypes.error as exc:  # it may already be exiting: the wait decides
                if exc.winerror != 5:
                    raise
        if win32event.WaitForSingleObject(self.handle, 10000) != win32event.WAIT_OBJECT_0:
            raise AssertionError(f"cleanup: process {self.pid} did not end")
        self.handle.Close()


@pytest.fixture
def win(tmp_path, monkeypatch):
    """Launchers and by-hand hosts started as Popen objects, processes pinned
    by handle. Every cleanup step is tried; any failure fails the test."""
    from self_learn.primitives import _supervisor_tasks as tasks

    home = tmp_path / "ledger"
    home.mkdir()
    cache_root = tmp_path / "xdg-cache"
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_root))
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    script = tmp_path / "host.py"
    script.write_text(_HOST)
    started: list[subprocess.Popen] = []
    pinned: list[_Pinned] = []
    env = dict(os.environ, SELF_LEARN_SERVE_TICK_SECS="3", PYTHONIOENCODING="utf-8",
               SELF_LEARN_OVERRIDE_MINER_AUTOKICK="0", SELF_LEARN_OVERRIDE_WORKER_AUTOKICK="0",
               SELF_LEARN_OVERRIDE_WORKER_NO_NOTIFY="1")
    for name in (supervisor.STOP_EVENT_ENV, serve._RESTART_ID_ENV, "UV"):
        env.pop(name, None)

    class Win:
        python = sys.executable

        @staticmethod
        def out(label):
            path = tmp_path / label
            path.mkdir()
            return path

        @staticmethod
        def cache():
            return worker.cache_dir(home)

        @staticmethod
        def launcher(name, out, *extra):
            argv = [str(tasks.launcher_path()), "--name", name, "--state-dir", str(tmp_path / "state"),
                    "--home", str(home), *extra, "--", sys.executable, str(script), str(out)]
            started.append(subprocess.Popen(argv, env=env))
            return started[-1]

        @staticmethod
        def by_hand(out):
            base = getattr(sys, "_base_executable", sys.executable)
            argv = [base, str(script), str(out), sysconfig.get_paths()["purelib"]]
            started.append(subprocess.Popen(argv, env=env, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP))
            return started[-1]

        @staticmethod
        def log(name):
            path = tmp_path / "state" / f"{name}.log"
            return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

        @staticmethod
        def pin(pid):
            pinned.append(_Pinned(pid))
            return pinned[-1]

        @staticmethod
        def host_up(out, count=1):
            """The *count*-th host's pid, once its heartbeat is fresh."""
            _wait_for(lambda: len(Win.launches(out)) >= count and (out / "pid").is_file()
                      and int((out / "pid").read_text()) == Win.launches(out)[count - 1],
                      what=f"host {count}")
            pid = int((out / "pid").read_text())
            _wait_for(lambda: (serve.read_heartbeat(Win.cache()) or {}).get("pid") == pid
                      and serve.heartbeat_is_fresh(Win.cache()), what=f"host {count}'s heartbeat")
            return pid

        @staticmethod
        def launches(out):
            path = out / "launches"
            return [int(line.split()[0]) for line in path.read_text().splitlines()] if path.is_file() else []

    Win.home = home
    Win.tasks = tasks
    Win.env = env
    yield Win
    errors = []
    for process in started:
        if process.poll() is None:
            process.kill()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            errors.append(f"process {process.pid} did not end")
    for process in pinned:
        try:
            process.end()
        except Exception as exc:  # noqa: BLE001 -- every step is tried
            errors.append(str(exc))
    assert not errors, "cleanup failed: " + "; ".join(errors)


def _leaf():
    return f"test-{uuid4().hex[:12]}"


@windows
def test_windows_host_is_poked_then_stops_cleanly_on_the_launchers_event(win, monkeypatch):
    name, out = _leaf(), win.out("poke")
    launcher = win.launcher(name, out, "--stop-grace", "60")
    pid = win.host_up(out)
    # The miner's watchdog, as any verb runs it: a live host is poked, never
    # a detached run.
    monkeypatch.setitem(capabilities.AVAILABLE, "background", True)
    monkeypatch.setenv("SELF_LEARN_MINER_AUTOKICK", "1")
    monkeypatch.setattr(miner, "_spawn_run", lambda *a, **k: pytest.fail("spawned beside a live host"))
    _wait_for(lambda: serve.heartbeat_age_secs(win.cache()) < 1.0, what="a just-written heartbeat")
    assert miner.maybe_kick(win.home) == "poked"
    assert _wait_for(lambda: (out / "poked").is_file() and (out / "poked").read_text()) == str(pid)
    began = time.monotonic()
    assert win.tasks.request_stop(name)
    assert launcher.wait(timeout=_PROCESS_SECS) == 0
    assert time.monotonic() - began < 20, "the host ended on its own, long before the 60 s grace"
    assert (out / f"exit-{pid}").read_text() == "0"
    log = win.log(name)
    assert "the launcher asked this host to stop; stopping between jobs" in log
    assert win.launches(out) == [pid]


@windows
def test_windows_serve_stop_ends_the_host_with_a_clean_exit(win, monkeypatch, capsys):
    monkeypatch.setitem(capabilities.AVAILABLE, "background", True)
    monkeypatch.setitem(capabilities.AVAILABLE, "supervisor", True)
    assert cli.main(["serve", "--stop"]) == 1, "no host yet: nothing to stop, nothing written"
    assert json.loads(capsys.readouterr().out)["requested"] is False
    assert not (win.cache() / "serve.stop").exists()
    name, out = _leaf(), win.out("stop")
    launcher = win.launcher(name, out)
    pid = win.host_up(out)
    assert cli.main(["serve", "--stop"]) == 0
    assert json.loads(capsys.readouterr().out)["host_pid"] == pid
    assert launcher.wait(timeout=_PROCESS_SECS) == 0
    assert (out / f"exit-{pid}").read_text() == "0"
    log = win.log(name)
    assert "a stop was requested (serve --stop)" in log
    assert "the command exited 0; not relaunching" in log
    assert win.launches(out) == [pid]


@windows
def test_windows_restart_request_relaunches_exactly_once(win):
    name, out = _leaf(), win.out("restart")
    launcher = win.launcher(name, out, "--restart-delay", "60")
    first = win.host_up(out)
    receipt = serve.request_restart(win.cache())
    result = Path(receipt["result_path"])
    _wait_for(lambda: result.is_file() and json.loads(result.read_text())["status"] == "restarted",
              what="the new image to record the restart")
    second = win.host_up(out, count=2)
    assert second != first and (out / f"exit-{first}").read_text() == str(supervisor.RESTART_REQUESTED_EXIT)
    time.sleep(7)  # two more ticks: the new image does not restart again
    assert win.launches(out) == [first, second]
    log = win.log(name)
    assert log.count("asked to be restarted; relaunching now") == 1
    assert "a restart was requested; restarting the host process between jobs" in log
    assert win.tasks.request_stop(name) and launcher.wait(timeout=_PROCESS_SECS) == 0


@windows
def test_windows_crash_is_relaunched_and_a_duplicate_launcher_is_refused(win):
    name, out = _leaf(), win.out("crash")
    launcher = win.launcher(name, out, "--restart-delay", "0.5")
    first = win.host_up(out)
    duplicate_out = win.out("duplicate")
    duplicate = win.launcher(name, duplicate_out)
    assert duplicate.wait(timeout=_PROCESS_SECS) == supervisor.LAUNCHER_ALREADY_RUNNING_EXIT
    assert win.launches(duplicate_out) == [] and win.launches(out) == [first]
    (out / "crash").write_text("now")
    second = win.host_up(out, count=2)
    assert second != first and not (out / f"exit-{first}").exists()
    assert "the command exited 3; relaunching in 0.5 s" in win.log(name)
    assert win.tasks.request_stop(name) and launcher.wait(timeout=_PROCESS_SECS) == 0


@windows
def test_windows_by_hand_restart_is_refused_and_the_host_keeps_running(win):
    out = win.out("by-hand")
    proc = win.by_hand(out)
    pid = win.host_up(out)
    receipt = serve.request_restart(win.cache())
    result = Path(receipt["result_path"])
    _wait_for(lambda: result.is_file() and json.loads(result.read_text())["status"] != "restarting"
              and json.loads(result.read_text())["status"], what="the restart's outcome")
    outcome = json.loads(result.read_text())
    assert outcome["status"] == "refused" and "started by hand" in outcome["error"]
    time.sleep(4)  # more than one tick later the host still runs, on its first image
    assert proc.poll() is None and win.launches(out) == [pid]
    assert serve.read_heartbeat(win.cache())["pid"] == pid


@windows
def test_windows_ctrl_break_stops_a_host_run_by_hand_cleanly(win):
    out = win.out("ctrl-break")
    proc = win.by_hand(out)
    pid = win.host_up(out)
    os.kill(proc.pid, signal.CTRL_BREAK_EVENT)
    assert proc.wait(timeout=_PROCESS_SECS) == 0
    assert (out / f"exit-{pid}").read_text() == "0"


@windows
def test_windows_kick_without_a_host_starts_detached_work_that_outlives_the_kicker(win, tmp_path):
    shadow = tmp_path / "shadow" / "self_learn"
    shadow.mkdir(parents=True)
    (shadow / "__init__.py").write_text("")
    (shadow / "cli.py").write_text(_STAND_IN_CLI)
    out = win.out("kicked")
    kicker = tmp_path / "kicker.py"
    kicker.write_text(_KICKER)
    env = dict(win.env, W7_STAND_IN_OUT=str(out), SELF_LEARN_WORKER_AUTOKICK="1",
               SELF_LEARN_MINER_AUTOKICK="1")
    for name in ("SELF_LEARN_OVERRIDE_MINER_AUTOKICK", "SELF_LEARN_OVERRIDE_WORKER_AUTOKICK"):
        env.pop(name)
    control_pid = tmp_path / "control-pid"
    done = subprocess.run([sys.executable, str(kicker), str(shadow.parent), str(control_pid)], env=env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    # Control: a child the kicker started the ordinary way died with it.
    _wait_for(lambda: not procs.pid_alive(int(control_pid.read_text())), timeout=15,
              what="the kicker's ordinary child to end with it")
    assert "worker kick: spawned" in done.stdout
    assert "miner: catch-up run spawned" in done.stderr
    children = _wait_for(lambda: len(found := sorted(out.glob("child-*.json"))) == 2 and found,
                         what="both detached children")
    records = [json.loads(path.read_text()) for path in children]
    pins = [win.pin(record["pid"]) for record in records]
    assert sorted(record["argv"] for record in records) == [
        ["mine", "run", "--trigger", "kick"], ["worker", "run", "--coalesce"]]
    assert all(Path(record["cwd"]) == win.home for record in records)
    time.sleep(2)
    assert all(pin.alive() for pin in pins), "the kicked work outlives the command that kicked it"
    window = worker.cache_dir(win.home) / "worker.window"
    assert window.read_text().strip().isdigit()
