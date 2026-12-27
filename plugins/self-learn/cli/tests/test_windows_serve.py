"""The background host (`serve`) and its kicks on Windows.

Two kinds of test:

- Logic tests run on every platform. They reach the Windows branches of
  ``serve``, ``cli``, ``worker`` and ``miner`` by giving that one module an
  ``os`` whose ``name`` is ``"nt"`` (everything else is the real ``os``);
  ``serve``'s branches then call ``self_learn._serve_windows`` as they do on
  Windows. The operating-system seams are replaced: the launcher's stop
  event (``WindowsHost._open_event``, ``_poll``, ``_wait`` and the handle
  calls), the launcher check (``launcher_verified``) and the detached
  launch (``procs.spawn_detached``). The launcher's own handoff logic runs
  on a ``LauncherRuntime`` built without its events. Every job is a
  stand-in; no model is ever called.
- Windows tests run the real host (``self-learn serve`` through
  ``cli.main``) under the real ``self-learn-supervise`` launcher, with a
  stand-in tick (``serve._run_tick`` replaced in the host process: it
  consumes a poke, runs one stand-in job through ``serve.run_one_job`` and
  writes the heartbeat), and the real kicks with stand-in children (a
  ``self_learn`` package on ``PYTHONPATH`` that only records itself and
  sleeps). Cleanup acts only on launchers the test started and on processes
  it opened itself under the identity they recorded; a cleanup that fails
  fails the test.
"""

from __future__ import annotations

from drafting_rollback import drafting_suite  # noqa: F401
import json
import os
import queue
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

from self_learn import _serve_windows as sw
from self_learn import cli, miner, serve, supervisor_launcher, worker
from self_learn.primitives import _supervisor_tasks as tasks
from self_learn.primitives import capabilities, procs, supervisor

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows host contract")

_REAL_SYNC_VENV = serve._sync_venv
REPO = Path(__file__).resolve().parents[4]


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
    """A scratch ledger, cache and runtime folder, the Windows branches of
    ``serve`` on any platform, and nothing that could start real work."""
    home, cache = tmp_path / "ledger", tmp_path / "cache"
    home.mkdir()
    cache.mkdir()
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    for name in ("INVOCATION_ID", serve._RESTART_ID_ENV, *sw.LAUNCHER_VARIABLES,
                 "SELF_LEARN_GEMINI_API_KEY", "GEMINI_API_KEY", "SELF_LEARN_EMBED_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(serve, "os", _NtOs())
    monkeypatch.setattr(sw, "_host", None)
    monkeypatch.setattr(serve, "_sweep_cache", lambda h: None)
    monkeypatch.setattr(serve, "_new_code_imports", lambda: (True, ""))
    monkeypatch.setattr(serve, "_sync_venv", lambda p: pytest.fail("synced the venv"))
    monkeypatch.setattr(serve, "_restart_on_new_code", lambda h: False)
    monkeypatch.setattr(serve, "_hold_notice", lambda *a: pytest.fail("wrote a ledger notice"))
    yield SimpleNamespace(home=home, cache=cache, stop_file=sw.stop_path(sw.ledger_identity(home)))
    assert sorted(p.name for p in home.iterdir()) == []  # never the ledger


@pytest.fixture
def launcher(host, monkeypatch, tmp_path):
    """The host runs under its own launcher: the launcher check passes and
    the stop event "opens". ``signalled`` stands in for the launcher setting
    its event; the host's real watcher thread waits on it through the
    ``_wait`` seam, so nothing but the host's own code sets the stop flag."""
    fake = SimpleNamespace(signalled=threading.Event(), quit=threading.Event(), opened=[],
                           closed=[], watch=True, handoff=tmp_path / "state" / "x.handoff")
    fake.handoff.parent.mkdir()
    monkeypatch.setenv(supervisor.STOP_EVENT_ENV, "Local\\fake-stop")
    monkeypatch.setenv(tasks.LAUNCHER_ENV, "1:1")
    monkeypatch.setenv(tasks.HANDOFF_ENV, str(fake.handoff))
    monkeypatch.setattr(sw, "launcher_verified", lambda raw=None: raw != "")

    def open_event(self, name):
        fake.opened.append(name)
        return "fake-event"

    def wait(self):
        while True:
            if fake.quit.wait(0.02):
                return "quit"
            if fake.watch and fake.signalled.is_set():
                return "launcher"

    monkeypatch.setattr(sw.WindowsHost, "_open_event", open_event)
    monkeypatch.setattr(sw.WindowsHost, "_new_quit", lambda self: "fake-quit")
    monkeypatch.setattr(sw.WindowsHost, "_poll", lambda self: fake.signalled.is_set())
    monkeypatch.setattr(sw.WindowsHost, "_wait", wait)
    monkeypatch.setattr(sw.WindowsHost, "_set_quit", lambda self: fake.quit.set())
    monkeypatch.setattr(sw.WindowsHost, "_close_handle", lambda self, handle: fake.closed.append(handle))
    return fake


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


def _request(home, *, at=None, raw=None, **fields):
    """Write a stop request straight into the control folder (``serve
    --stop`` also wants a fresh heartbeat; these tests choose the bytes)."""
    path = sw.stop_path(sw.ledger_identity(home))
    sw.fsops.ensure_private_parent(path.parent)
    if raw is None:
        body = {"v": 1, "requested_at": time.time() if at is None else at, "id": "req1",
                "ledger": sw.ledger_identity(home)}
        body.update(fields)
        raw = json.dumps(body).encode()
    path.write_bytes(raw)
    return path


def _result(receipt):
    return json.loads(Path(receipt["result_path"]).read_text())


# ================================================= the stop request (any platform)


def test_stop_request_needs_a_live_host_and_goes_to_the_private_control_folder(host):
    assert sw.request_stop(host.home, host.cache) == {
        "requested": False,
        "reason": "no host is running for this ledger (its heartbeat is missing or stale)"}
    assert not host.stop_file.exists()
    serve.write_heartbeat(host.cache, pid=4242, next_job=None, tick_secs=60)
    receipt = sw.request_stop(host.home, host.cache)
    request = json.loads(host.stop_file.read_text())
    assert receipt == {"requested": True, "id": request["id"], "host_pid": 4242}
    assert set(request) == {"v", "requested_at", "id", "ledger"} and request["v"] == 1
    assert request["ledger"] == sw.ledger_identity(host.home) and abs(request["requested_at"] - time.time()) < 5
    assert host.stop_file.parent == Path(os.environ["XDG_RUNTIME_DIR"]) / "self-learn" / sw.CONTROL_DIR
    assert not list(host.cache.glob("*stop*")), "the shared cache is not a control channel"
    if os.name == "posix":
        assert host.stop_file.parent.stat().st_mode & 0o777 == 0o700


def test_a_stop_is_not_left_for_a_process_that_took_a_dead_hosts_id(host):
    """Review finding 6: the request would stop the next host to start."""
    serve.write_heartbeat(host.cache, pid=os.getpid(), next_job=None, tick_secs=60)
    path = serve.heartbeat_path(host.cache)
    late = {**json.loads(path.read_text()), "ts": time.time() - 90}
    path.write_text(json.dumps({**late, "pid_started": 1}))
    assert sw.request_stop(host.home, host.cache)["requested"] is False
    assert not host.stop_file.exists()
    path.write_text(json.dumps(late))  # control: the host's own process
    assert sw.request_stop(host.home, host.cache)["requested"] is True


def test_cli_stop_prints_a_receipt_and_never_starts_the_loop(host, monkeypatch, capsys):
    monkeypatch.setattr(cli, "os", _NtOs())
    monkeypatch.setattr(serve, "run_forever", lambda *a, **k: pytest.fail("started the loop"))
    monkeypatch.setattr(cli.worker, "cache_dir", lambda h: host.cache)
    args = SimpleNamespace(restart=False, stop=True, max_ticks=None)
    assert cli._cmd_serve(args) == 1  # no live host: refused, nothing written
    assert json.loads(capsys.readouterr().out)["requested"] is False
    serve.write_heartbeat(host.cache, pid=os.getpid(), next_job=None, tick_secs=60)
    assert cli._cmd_serve(args) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["requested"] is True and receipt["host_pid"] == os.getpid()
    assert host.stop_file.is_file()


def test_cli_restart_and_stop_together_are_refused(host, monkeypatch, capsys):
    monkeypatch.setattr(cli, "os", _NtOs())
    monkeypatch.setattr(cli.worker, "cache_dir", lambda h: host.cache)
    monkeypatch.setattr(serve, "request_restart", lambda c: pytest.fail("asked for a restart"))
    serve.write_heartbeat(host.cache, pid=os.getpid(), next_job=None, tick_secs=60)
    assert cli._cmd_serve(SimpleNamespace(restart=True, stop=True, max_ticks=None)) == cli.EXIT_USAGE
    assert "--restart and --stop cannot be used together" in capsys.readouterr().err
    assert not host.stop_file.exists()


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
            assert sw.request_stop(host.home, host.cache)["requested"]  # the job's heartbeat is fresh
        else:
            signal.raise_signal(signal.SIGTERM)
        time.sleep(0.2)
        events.append("finished")

    ticks = _stand_in_ticks(monkeypatch, job)
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.05, max_ticks=20) == 0
    assert events == ["started", "finished"] and len(ticks) == 1
    if how == "stop-request":
        assert not host.stop_file.exists() and list(host.stop_file.parent.iterdir()) == []
        assert [row["status"] for row in _journal(host.cache)] == ["job-finished", "stop-requested"]


def test_an_idle_host_takes_a_stop_request_within_about_a_second(host, monkeypatch):
    ticks = _stand_in_ticks(monkeypatch)
    sent = []

    def request():
        sent.append(time.monotonic())
        sw.request_stop(host.home, host.cache)

    timer = threading.Timer(0.3, request)
    timer.start()
    try:
        assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=30, max_ticks=5) == 0
    finally:
        timer.join()
    assert len(ticks) == 1 and time.monotonic() - sent[0] < 1.6


@pytest.mark.parametrize("age, stops", [(sw.STOP_REQUEST_MAX_AGE_SECS + 60, False), (5, True)],
                         ids=["old", "young"])
def test_a_stop_request_waiting_at_start_is_honoured_only_while_young(host, monkeypatch, age, stops):
    _request(host.home, at=time.time() - age)
    ticks = _stand_in_ticks(monkeypatch)
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.01, max_ticks=2) == 0
    assert len(ticks) == (0 if stops else 2)
    assert list(host.stop_file.parent.iterdir()) == []


def _padded():
    """A well-formed request padded past the size limit."""
    return json.dumps({"v": 1, "requested_at": time.time(), "id": "req1", "ledger": "{ledger}"}).replace(
        "{", "{" + " " * sw.STOP_REQUEST_MAX_BYTES, 1).encode()


#: name -> (the file's bytes, or the fields that differ from a good request; why it is discarded)
_BAD = {
    "empty": (b"", "it is not JSON"),
    "utf16-bom": ('{"v": 1}'.encode("utf-16"), "it is not UTF-8 text"),  # Python writes the mark first
    "not-utf8": (b"\xff\xfe\xfd", "it is not UTF-8 text"),
    "not-json": (b"stop please", "it is not JSON"),
    "a-list": (b"[]", "it is not a stop request"),
    "no-fields": (b"{}", "it is not a stop request"),
    "oversized": (_padded, f"it is larger than {sw.STOP_REQUEST_MAX_BYTES} bytes"),
    "deeply-nested": (b"[" * 2000 + b"]" * 2000, "it is not a stop request"),  # parses: no RecursionError
    "extra-key": ({"extra": 1}, "it is not a stop request"),
    "version-2": ({"v": 2}, "its format version is unknown"),
    "version-true": ({"v": True}, "its format version is unknown"),
    "version-float": ({"v": 1.0}, "its format version is unknown"),
    "time-huge-int": ({"requested_at": 10 ** 400}, "it could not be read (OverflowError)"),
    "time-text": ({"requested_at": "now"}, "its time is not a number"),
    "time-bool": ({"requested_at": True}, "its time is not a number"),
    "time-negative": ({"requested_at": -5}, "its time is not a positive finite number"),
    "time-nan": ({"requested_at": float("nan")}, "its time is not a positive finite number"),
    "time-future": ({"requested_at": "FUTURE"}, "it is dated in the future"),
    "id-path": ({"id": "../escape"}, "its id is not a safe identifier"),
    "id-number": ({"id": 7}, "its id is not a safe identifier"),
    "other-ledger": ({"ledger": "elsewhere"}, "it is for another ledger"),
}


@pytest.mark.parametrize("when", ["at-start", "while-running"])
@pytest.mark.parametrize("bad", list(_BAD))
def test_a_bad_stop_file_is_discarded_and_never_stops_or_crashes_the_host(
        host, monkeypatch, capsys, bad, when):
    content, why = _BAD[bad]

    def write():
        if isinstance(content, bytes):
            _request(host.home, raw=content)
        elif callable(content):
            _request(host.home, raw=content().replace(b"{ledger}", sw.ledger_identity(host.home).encode()))
        else:
            fields = dict(content)
            if fields.get("requested_at") == "FUTURE":
                fields["requested_at"] = time.time() + 3600
            _request(host.home, **fields)

    if when == "at-start":
        write()
    written = []

    def body():
        if when == "while-running" and not written:
            written.append(1)
            write()

    ticks = _stand_in_ticks(monkeypatch, body)
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.01, max_ticks=4) == 0
    assert len(ticks) == 4, "a bad request never stops the host"
    assert list(host.stop_file.parent.iterdir()) == [], "discarded, claim included"
    assert f"discarded a stop request: {why}." in capsys.readouterr().err
    assert [(row["status"], row["job"], row["ok"]) for row in _journal(host.cache)] == [
        ("job-finished", "stand-in", True)
    ] * len(ticks)


def test_a_control_folder_that_fails_its_check_never_crashes_the_host(host, monkeypatch, capsys):
    _request(host.home)
    checks = []

    def refuse(path):
        checks.append(path)
        raise ValueError("the folder is not private")

    monkeypatch.setattr(sw.fsops, "ensure_private_parent", refuse)
    ticks = _stand_in_ticks(monkeypatch)
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.01, max_ticks=4) == 0
    assert len(ticks) == 4 and len(checks) >= 4, "checked at every read, refused every time"
    assert host.stop_file.is_file(), "an unverified folder's request is never read"
    assert capsys.readouterr().err.count("could not read a stop request") == 1, "said once"


def test_the_same_request_written_well_does_stop_the_host(host, monkeypatch):
    """Positive control for the table above: the helper's well-formed request."""
    _request(host.home)
    ticks = _stand_in_ticks(monkeypatch)
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.01, max_ticks=4) == 0
    assert ticks == [] and [row["status"] for row in _journal(host.cache)] == ["stop-requested"]


class _SharingOs:
    """``os`` whose ``rename`` fails *refusals* times (the writer still has
    the file open), then works; *after* runs once a rename has succeeded."""

    def __init__(self, refusals=0, after=None):
        self.refusals, self.after, self.renames = refusals, after, []

    def rename(self, src, dst):
        if self.refusals:
            self.refusals -= 1
            raise PermissionError(13, "The process cannot access the file", str(src))
        os.rename(src, dst)
        self.renames.append((Path(src), Path(dst)))
        if self.after is not None:
            after, self.after = self.after, None
            after()

    def __getattr__(self, attr):
        return getattr(os, attr)


def test_an_old_request_stays_old_when_it_is_read_later(host, monkeypatch, capsys):
    """Startup cannot claim the old request (its writer holds it); the loop
    claims it later and still discards it as older than the host."""
    _request(host.home, at=time.time() - sw.STOP_REQUEST_MAX_AGE_SECS - 60)
    sharing = _SharingOs(refusals=3)
    monkeypatch.setattr(sw, "os", sharing)
    ticks = _stand_in_ticks(monkeypatch)
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.01, max_ticks=6) == 0
    assert len(ticks) == 6 and sharing.refusals == 0 and len(sharing.renames) == 1
    assert "older than this host" in capsys.readouterr().err
    assert list(host.stop_file.parent.iterdir()) == []


@pytest.mark.parametrize("at, now, valid", [
    (1001.0, 1001.0 + 5000, True),   # made while the host runs: valid however long its job took
    (999.0, 1004.0, True),           # made just before it started: still young
    (999.0, 999.0 + sw.STOP_REQUEST_MAX_AGE_SECS + 1, False),  # before it started, and old
], ids=["during-a-long-job", "young-before-start", "old-before-start"])
def test_freshness_counts_from_the_hosts_own_start(at, now, valid):
    data = json.dumps({"v": 1, "requested_at": at, "id": "a", "ledger": "L"}).encode()
    request, why = sw.check_request(data, identity="L", started_at=1000.0, now=now)
    assert (request is not None) is valid, why


def test_a_request_is_claimed_by_rename_so_a_newer_one_is_never_lost(host, monkeypatch):
    _request(host.home, id="first")
    sharing = _SharingOs(after=lambda: _request(host.home, id="second"))
    monkeypatch.setattr(sw, "os", sharing)
    requests = sw.StopRequests(host.home, started_at=time.time() - 1)
    assert requests.take()["id"] == "first"
    ((src, claim),) = sharing.renames
    assert src == host.stop_file and claim.parent == src.parent and ".claim-" in claim.name
    assert json.loads(host.stop_file.read_text())["id"] == "second"
    assert requests.take()["id"] == "second"
    assert list(host.stop_file.parent.iterdir()) == []


def test_a_left_claim_is_removed_at_start(host, monkeypatch):
    _request(host.home)
    claim = host.stop_file.with_name(f"{host.stop_file.stem}.claim-left")
    os.rename(host.stop_file, claim)
    old = time.time() - sw.STALE_CLAIM_SECS - 5
    os.utime(claim, (old, old))
    _stand_in_ticks(monkeypatch)
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.01, max_ticks=1) == 0
    assert not claim.exists()


# ============================================= the launcher's event (any platform)


def test_the_real_watcher_stops_the_host_on_the_launchers_event(host, monkeypatch, launcher, capsys):
    """Only the fake launcher's event is set here; the host's own watcher
    thread must turn it into the stop. Every handle is released (on Windows
    the console handler too, which pywin32 removes only by the object it
    registered)."""
    ticks = _stand_in_ticks(monkeypatch)
    timer = threading.Timer(0.3, launcher.signalled.set)
    timer.start()
    try:
        assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=30, max_ticks=5) == 0
    finally:
        timer.join()
    assert launcher.opened == ["Local\\fake-stop"] and len(ticks) == 1
    assert launcher.quit.is_set() and launcher.closed == ["fake-quit", "fake-event"]
    assert "could not release" not in capsys.readouterr().err


def test_an_event_set_before_the_host_starts_stops_it_before_the_first_tick(host, monkeypatch, launcher):
    launcher.signalled.set()
    launcher.watch = False  # the watcher thread never reports it: only the sample at attach can
    ticks = _stand_in_ticks(monkeypatch)
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.01, max_ticks=3) == 0
    assert ticks == []


def test_a_launcher_that_is_not_this_hosts_ancestor_is_ignored(host, monkeypatch, launcher):
    monkeypatch.setattr(sw, "launcher_verified", lambda raw=None: False)
    receipt = serve.request_restart(host.cache)
    seen = []
    ticks = _stand_in_ticks(monkeypatch, lambda: seen.append(
        {key: os.environ.get(key) for key in sw.LAUNCHER_VARIABLES}))
    launcher.signalled.set()  # the inherited event is set: it must not stop this host
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.01, max_ticks=3) == 0
    assert len(ticks) == 3 and launcher.opened == []
    assert _result(receipt)["status"] == "refused" and "started by hand" in _result(receipt)["error"]
    assert seen[0] == dict.fromkeys(sw.LAUNCHER_VARIABLES), "detached work never inherits them"


def _identities(monkeypatch, created, parents):
    monkeypatch.setattr(sw.procs, "process_identity",
                        lambda pid: SimpleNamespace(image="python.exe", created=created[pid])
                        if pid in created else None)
    monkeypatch.setattr(sw, "_parent_map", lambda: dict(parents))


@pytest.mark.parametrize("case, env, created, chain, verified", [
    ("parent", "10:100", {10: 100}, [10], True),
    ("through-trampolines", "10:100", {10: 100, 11: 110, 12: 120}, [12, 11, 10], True),
    ("creation-time-differs", "10:101", {10: 100}, [10], False),
    ("too-far-up", "10:100", {10: 100, 11: 110, 12: 120, 13: 130, 14: 140}, [14, 13, 12, 11, 10], False),
    ("reused-pid-younger-than-child", "10:100", {10: 100, 11: 999}, [11, 10], False),
    ("not-an-ancestor", "10:100", {10: 100, 11: 110}, [11], False),
    ("malformed", "ten", {10: 100}, [10], False),
    ("absent", None, {10: 100}, [10], False),
])
def test_the_launcher_must_be_this_hosts_ancestor(monkeypatch, case, env, created, chain, verified):
    me = os.getpid()
    created = {**created, me: 500}
    links, child = [], me
    for parent in chain:
        links.append((child, parent))
        child = parent
    _identities(monkeypatch, created, links)
    if env is None:
        monkeypatch.delenv(tasks.LAUNCHER_ENV, raising=False)
    else:
        monkeypatch.setenv(tasks.LAUNCHER_ENV, env)
    assert sw.launcher_verified() is verified
    monkeypatch.delenv(tasks.LAUNCHER_ENV, raising=False)  # start() has taken it out by attach time
    assert sw.launcher_verified(env or "") is verified


# ========================================================== restarting (any platform)


def _launcher_side(handoff):
    """The launcher's own handoff code, without its Windows events."""
    runtime = object.__new__(tasks.LauncherRuntime)
    runtime.event_name, runtime._grace, runtime._log = "Local\\fake-stop", 90.0, lambda m: None
    runtime._handoff, runtime._pending, runtime._identity = handoff, None, "1:1"
    return runtime


def test_a_restart_under_the_launcher_exits_75_and_the_launcher_hands_its_id_on(
        host, monkeypatch, launcher):
    receipt = serve.request_restart(host.cache)
    ticks = _stand_in_ticks(monkeypatch)
    monkeypatch.setattr(serve, "_reexec", serve._reexec)  # the real one: no execve on Windows
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.05,
                             max_ticks=20) == supervisor.RESTART_REQUESTED_EXIT
    assert len(ticks) == 1, "the restart is taken between ticks and ends the loop"
    assert _result(receipt)["status"] == "restarting" and (host.cache / "serve.restart.claimed").is_file()
    assert serve.read_heartbeat(host.cache)["next_job"] == "restarting on request"
    assert serve._RESTART_ID_ENV not in os.environ
    assert launcher.handoff.read_text() == receipt["id"]
    # The launcher saw exit 75: it takes the id and passes it to one start.
    side = _launcher_side(launcher.handoff)
    side._pending = side._take_handoff()
    assert not launcher.handoff.exists()
    env = side.child_environment({}, {})
    assert env[tasks.RESTART_ID_ENV] == receipt["id"]
    assert tasks.RESTART_ID_ENV not in side.child_environment({}, {}), "once"
    monkeypatch.setenv(serve._RESTART_ID_ENV, env[tasks.RESTART_ID_ENV])
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.01, max_ticks=1) == 0
    assert _result(receipt)["status"] == "restarted" and not (host.cache / "serve.restart.claimed").exists()
    assert serve._RESTART_ID_ENV not in os.environ


@pytest.mark.parametrize("passed", ["nothing", "from-a-host-not-under-its-launcher"])
def test_a_restarting_record_on_an_ordinary_start_is_reported_interrupted(
        host, monkeypatch, launcher, passed):
    (host.cache / "serve.restart.claimed").write_text(json.dumps({"id": "abc", "requested_at": time.time()}))
    serve._restart_result(host.cache, "abc", "restarting", None)
    if passed != "nothing":
        monkeypatch.setenv(serve._RESTART_ID_ENV, "abc")
        monkeypatch.setattr(sw, "launcher_verified", lambda raw=None: False)
    _stand_in_ticks(monkeypatch)
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.01, max_ticks=1) == 0
    result = json.loads(serve._restart_result_path(host.cache, "abc").read_text())
    assert result["status"] == "refused" and result["error"].startswith("interrupted")
    assert serve._RESTART_ID_ENV not in os.environ


def test_a_new_image_does_not_claim_a_refused_request(host, monkeypatch):
    claimed = host.cache / "serve.restart.claimed"
    claimed.write_text(json.dumps({"id": "abc", "requested_at": time.time()}))
    serve._restart_result(host.cache, "abc", "refused", "fixture")
    serve._recover_restart(host.cache)
    assert json.loads(serve._restart_result_path(host.cache, "abc").read_text())["status"] == "refused"
    assert serve._RESTART_ID_ENV not in os.environ and not claimed.exists()


@pytest.mark.parametrize("kind", ["file", "event", "ctrl-c"])
@pytest.mark.parametrize("phase", ["sync", "import", "exit"])
def test_a_stop_during_a_restart_wins(host, monkeypatch, launcher, phase, kind):
    """A stop that arrives during the sync, the import check or after the
    decision to relaunch ends the host with 0, never 75; the restart
    request is settled refused and nothing is handed to the launcher. The
    launcher's watcher thread is kept from seeing the event, so only the
    re-samples can find it."""
    receipt = serve.request_restart(host.cache)
    launcher.watch = False
    imports = []

    def stop_now():
        if kind == "file":
            _request(host.home)
        elif kind == "event":
            launcher.signalled.set()
        else:
            signal.raise_signal(signal.SIGINT)

    def imports_ok():
        imports.append(1)
        if phase == "import":
            stop_now()
        return True, ""

    monkeypatch.setattr(serve, "_new_code_imports", imports_ok)
    if phase == "sync":
        _environment_changes(monkeypatch)
        monkeypatch.setattr(serve, "_project_root", lambda: host.cache)
        monkeypatch.setattr(serve, "_sync_venv", lambda p: (stop_now(), (True, ""))[1])
    elif phase == "exit":
        relaunch_now = sw.WindowsHost.relaunch_now

        def then_stop(self, request_id):
            relaunch_now(self, request_id)
            stop_now()

        monkeypatch.setattr(sw.WindowsHost, "relaunch_now", then_stop)
    ticks = _stand_in_ticks(monkeypatch)
    monkeypatch.setattr(serve, "_reexec", serve._reexec)
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.05, max_ticks=20) == 0
    assert len(ticks) == 1
    result = _result(receipt)
    assert result["status"] == "refused" and result["error"] == "the host was asked to stop"
    assert not launcher.handoff.exists() and serve._RESTART_ID_ENV not in os.environ
    statuses = [row["status"] for row in _journal(host.cache)]
    if phase == "sync":
        assert imports == [], "no import check after a stop during the sync"
    if phase != "exit":
        assert "reexec" not in statuses, "the restart was never announced"
    if host.stop_file.parent.exists():
        assert list(host.stop_file.parent.iterdir()) == []


def test_a_restart_by_hand_is_refused_before_any_sync_and_the_host_keeps_running(host, monkeypatch):
    receipt = serve.request_restart(host.cache)
    monkeypatch.setattr(serve, "_new_code_imports", lambda: pytest.fail("checked imports"))
    _environment_changes(monkeypatch)  # a sync would be due, and must not run
    ticks = _stand_in_ticks(monkeypatch)
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.01, max_ticks=3) == 0
    assert len(ticks) == 3
    assert _result(receipt)["status"] == "refused" and "started by hand" in _result(receipt)["error"]
    assert not (host.cache / "serve.restart.claimed").exists()


def test_new_code_by_hand_is_held_on_the_old_code(host, monkeypatch):
    notices = []
    monkeypatch.setattr(serve, "_hold_notice", lambda home, why: notices.append(why))
    watch = serve._CodeWatch(running="old", running_env="old", started_at=1)
    serve._attempt_reexec(host.home, host.cache, watch, pid=1, tick_secs=60, current="new",
                          env_now="old", moment=time.time())
    assert watch.refused == "new" and len(notices) == 1 and "started by hand" in notices[0]
    assert [row["status"] for row in _journal(host.cache)] == ["reexec-refused"]


def test_a_sync_that_finds_files_in_use_holds_the_host_on_its_code(host, monkeypatch, launcher):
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

    monkeypatch.setattr(sw.procs, "run_bounded", run_bounded)
    ticks = _stand_in_ticks(monkeypatch)
    assert serve.run_forever(host.home, cache_dir=host.cache, tick_secs=0.01, max_ticks=3) == 0
    assert len(ticks) == 3, "no relaunch onto an environment that could not be synced"
    assert calls == [["uv", "sync", "--project", str(host.cache), "--inexact"]]  # PATH only
    result = _result(receipt)
    assert result["status"] == "refused"
    assert result["error"].startswith("uv sync failed: a file is in use by another process")
    assert "(os error 32)" in result["error"]


@pytest.mark.parametrize("uv, failure, said", [
    (None, FileNotFoundError(2, "not found"), "no `uv` on PATH to sync the venv with (UV is not set)"),
    ("/opt/missing/uv", FileNotFoundError(2, "not found"), "the `uv` named by UV (/opt/missing/uv) does not exist"),
    (None, "error: failed to write `x`: Access is denied. (os error 5)",
     "access was denied: a file may be in use by a running self-learn process, or the environment "
     "may not be writable by this user"),
], ids=["no-uv-on-path", "uv-named-but-missing", "access-denied"])
def test_sync_diagnostics_say_only_what_the_failure_shows(monkeypatch, tmp_path, uv, failure, said):
    if uv is None:
        monkeypatch.delenv("UV", raising=False)
    else:
        monkeypatch.setenv("UV", uv)

    def run_bounded(argv, **kwargs):
        if isinstance(failure, BaseException):
            raise failure
        return subprocess.CompletedProcess(argv, 2, stdout="", stderr=failure + "\n")

    monkeypatch.setattr(sw.procs, "run_bounded", run_bounded)
    monkeypatch.setattr(sw, "_host", None)
    ok, why = sw.sync_venv(tmp_path, 5)
    assert not ok and why.startswith(said)


def test_the_heartbeat_stays_fresh_during_a_sync_so_stop_still_works(host, monkeypatch):
    """The real heartbeat thread on a clock the test moves: each time the
    thread is about to wait, that wait passes on the clock and a stop is asked
    for just before the thread wakes, when the heartbeat is as old as it ever
    gets. How fast the machine runs the thread decides nothing. Break: beat
    only once, or less than once a tick -> red."""
    clock = SimpleNamespace(now=1_000_000.0)
    waits: queue.Queue = queue.Queue()  # the thread wrote a beat and will wait this long
    wake: queue.Queue = queue.Queue()  # that wait is over

    class Stop(threading.Event):
        def wait(self, timeout=None):
            waits.put(timeout)
            wake.get()
            return self.is_set()

        def set(self):
            super().set()
            wake.put(None)

    monkeypatch.setattr(serve, "time", SimpleNamespace(time=lambda: clock.now))
    monkeypatch.setattr(serve, "threading", SimpleNamespace(Event=Stop, Thread=threading.Thread))
    monkeypatch.setattr(sw, "_host", sw.WindowsHost(host.home, host.cache, threading.Event(), tick_secs=60))
    serve.write_heartbeat(host.cache, pid=os.getpid(), next_job=None, tick_secs=60)
    began, seen = clock.now, []

    def run_bounded(argv, **kwargs):
        while clock.now < began + 5 * 60:  # five ticks: a heartbeat written only before this would be stale
            clock.now += waits.get(timeout=30)
            seen.append(sw.request_stop(host.home, host.cache)["requested"])
            wake.put(None)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(sw.procs, "run_bounded", run_bounded)
    assert sw.sync_venv(host.cache, 5) == (True, "")
    assert seen and all(seen), seen


# ================================================ console close (any platform)


def test_a_console_close_holds_the_process_until_the_windows_deadline(host, monkeypatch):
    """Returning from the close handler lets Windows end the process at
    once; it holds until Windows' own deadline so the normal exit, cleanup
    included, ends the process first."""
    monkeypatch.setattr(sw, "CONSOLE_DEADLINE_SECS", 1.0)
    stop = threading.Event()
    windows_host = sw.WindowsHost(host.home, host.cache, stop, tick_secs=1)
    assert windows_host._console(0) is False and windows_host._console(1) is False
    assert not stop.is_set(), "Ctrl+C and Ctrl+Break go to the signal handlers"
    answer, began = [], time.monotonic()
    thread = threading.Thread(target=lambda: answer.append(windows_host._console(2)))
    thread.start()
    time.sleep(0.3)
    assert stop.is_set() and windows_host.external
    windows_host.close()  # the host's cleanup finished; its normal exit is on the way
    time.sleep(0.2)
    assert thread.is_alive(), "never released early"
    thread.join(5)
    assert answer == [True] and time.monotonic() - began >= 0.95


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


# ============================================================= the launcher's side


def test_the_launchers_stop_grace_is_the_host_units_stop_timeout():
    """The Linux unit sets no stop timeout, so systemd's 90 s default bounds
    a stop there; the launcher gives the host the same."""
    unit = (REPO / "systemd" / "self-learn-host.service").read_text(encoding="utf-8")
    keys = [line.split("=", 1)[0].strip() for line in unit.splitlines() if "=" in line]
    assert not any(key in ("TimeoutStopSec", "TimeoutSec") for key in keys), "tie the grace to it"
    assert "Type=simple" in unit
    assert tasks.HOST_STOP_GRACE_SECS == 90.0
    args, _command, _policy = supervisor_launcher.parse(["--name", "x", "--state-dir", "d", "--", "prog"])
    assert args.stop_grace == tasks.HOST_STOP_GRACE_SECS
    assert tasks.HOST_STOP_WAIT_SECS > tasks.HOST_STOP_GRACE_SECS


def test_the_launchers_restart_variable_is_serves():
    assert tasks.RESTART_ID_ENV == serve._RESTART_ID_ENV


def test_each_start_gets_the_launchers_variables_and_no_stale_ones(tmp_path):
    side = _launcher_side(tmp_path / "x.handoff")
    base = {"PATH": "p", tasks.RESTART_ID_ENV: "stale", tasks.LAUNCHER_ENV: "9:9", tasks.HANDOFF_ENV: "old"}
    env = side.child_environment(base, {"SELF_LEARN_HOME": "h"})
    assert env == {"PATH": "p", "SELF_LEARN_HOME": "h", supervisor.STOP_EVENT_ENV: "Local\\fake-stop",
                   tasks.LAUNCHER_ENV: "1:1", tasks.HANDOFF_ENV: str(tmp_path / "x.handoff")}


@pytest.mark.parametrize("data", [b"../x", b"a" * 300, b"\xff\xfe", b"", b"two words"],
                         ids=["path", "long", "binary", "empty", "spaces"])
def test_a_bad_handoff_hands_nothing_on(tmp_path, data):
    handoff = tmp_path / "x.handoff"
    handoff.write_bytes(data)
    side = _launcher_side(handoff)
    assert side._take_handoff() is None and not handoff.exists()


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
    stamp = miner.miner_dir() / "miner.last-run"
    stamp.touch()
    os.utime(stamp, (1, 1))
    monkeypatch.setattr(worker, "os", _NtOs())
    monkeypatch.setattr(miner, "os", _NtOs())
    monkeypatch.setitem(capabilities.AVAILABLE, "background", True)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("a Popen on the Windows path"))
    spawned = []
    state = SimpleNamespace(in_job=False)

    def spawn_detached(argv, *, cwd=None, env=None, log_path=None):
        spawned.append(SimpleNamespace(argv=list(argv), cwd=cwd, env=dict(env), log_path=log_path))
        from self_learn.primitives._detached import DetachedChild

        return DetachedChild(pid=os.getpid(), broke_away=not state.in_job, in_job=state.in_job)

    monkeypatch.setattr(procs, "spawn_detached", spawn_detached)
    return SimpleNamespace(home=home, spawned=spawned, state=state)


def test_windows_kicks_refuse_while_background_is_off(kicks, monkeypatch):
    monkeypatch.setitem(capabilities.AVAILABLE, "background", False)
    assert worker.kick(kicks.home) == miner.maybe_kick(kicks.home) == "disabled"
    assert kicks.spawned == []


def test_windows_follow_on_window_spawns_nothing_while_background_is_off(kicks, monkeypatch):
    """The run-end follow-on calls the shared opener directly, past
    ``kick``'s own check: the opener refuses before any marker or spawn."""
    monkeypatch.setitem(capabilities.AVAILABLE, "background", False)
    monkeypatch.setattr(procs, "spawn_detached", lambda *a, **k: pytest.fail("spawned with background off"))
    monkeypatch.setattr(worker, "_spawn_window", lambda *a, **k: pytest.fail("reached the spawn"))
    window = worker.cache_dir(kicks.home) / "worker.window"
    assert worker._open_window(kicks.home) == "disabled"
    assert not window.exists()


def test_windows_worker_kick_detaches_the_linux_command(kicks):
    assert worker.kick(kicks.home, no_push=True) == "spawned"
    (child,) = kicks.spawned
    assert child.argv == [sys.executable, "-m", "self_learn.cli", "worker", "run", "--coalesce"]
    assert child.cwd == str(kicks.home) and child.log_path == worker._p("worker.log")
    assert child.env[worker.NO_PUSH_ENV] == "1" and child.env[worker.FOLLOWON_DEPTH_ENV] == "1"
    assert worker._p("worker.window").read_text().strip() == str(os.getpid())
    assert "did not break away" not in worker._p("worker.log").read_text()


@pytest.mark.parametrize("which", ["worker", "miner"])
def test_a_kick_that_stays_in_an_enclosing_job_says_so(kicks, which):
    kicks.state.in_job = True
    if which == "worker":
        assert worker.kick(kicks.home) == "spawned"
        log = worker._p("worker.log").read_text()
    else:
        assert miner.maybe_kick(kicks.home) == "spawned"
        log = (miner.miner_dir() / "miner.log").read_text()
    assert f"pid {os.getpid()} did not break away from an enclosing job; it will end with that job" in log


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
    (out / "launcher-env").write_text(os.environ.get("SELF_LEARN_SUPERVISOR_LAUNCHER", ""))

    def busy():
        (out / "busy-started").write_text(str(os.getpid()))
        time.sleep(60)

    def tick(home, cache_dir, *, now, pid, tick_secs):
        # Stand-in for every job the real tick could run: no model, ever.
        if serve._consume_poke(cache_dir):
            serve.run_one_job(cache_dir, serve.Job("stand-in", "stand-in",
                              lambda: (out / "poked").write_text(str(os.getpid()))),
                              pid=pid, tick_secs=tick_secs, home=home)
        if (out / "busy").exists():
            (out / "busy").unlink()
            serve.run_one_job(cache_dir, serve.Job("busy", "busy", busy), pid=pid,
                              tick_secs=tick_secs, home=home)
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
    import ctypes, json, os, sys, time
    from ctypes import wintypes
    from pathlib import Path

    times = [wintypes.FILETIME() for _ in range(4)]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    assert kernel32.GetProcessTimes(kernel32.GetCurrentProcess(), *[ctypes.byref(t) for t in times])
    created = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    out = Path(os.environ["W7_STAND_IN_OUT"])
    record = {"argv": sys.argv[1:], "cwd": os.getcwd(), "pid": os.getpid(),
              "ppid": os.getppid(), "created": created}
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
    reused, and the identity read through it says what it is. With
    *created*, it must be the very process that recorded that creation
    time (``LookupError`` otherwise, and nothing is held)."""

    def __init__(self, pid, created=None):
        import win32api
        import win32con

        access = win32con.PROCESS_TERMINATE | win32con.SYNCHRONIZE | win32con.PROCESS_QUERY_LIMITED_INFORMATION
        self.handle = win32api.OpenProcess(access, False, pid)
        self.pid = pid
        identity = procs.process_identity(pid)
        if identity is None or Path(identity.image).name.lower() != "python.exe" or (
                created is not None and identity.created != created):
            self.handle.Close()
            raise LookupError(f"process {pid} is not the one recorded ({identity})")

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
    home = tmp_path / "ledger"
    home.mkdir()
    cache_root = tmp_path / "xdg-cache"
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_root))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    script = tmp_path / "host.py"
    script.write_text(_HOST)
    started: list[subprocess.Popen] = []
    pinned: list[_Pinned] = []
    env = dict(os.environ, SELF_LEARN_SERVE_TICK_SECS="3", PYTHONIOENCODING="utf-8",
               SELF_LEARN_OVERRIDE_MINER_AUTOKICK="0", SELF_LEARN_OVERRIDE_WORKER_AUTOKICK="0",
               SELF_LEARN_OVERRIDE_WORKER_NO_NOTIFY="1")
    for name in (*sw.LAUNCHER_VARIABLES, serve._RESTART_ID_ENV, "UV"):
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
        def launcher(name, out, *extra, ledger=None):
            argv = [str(tasks.launcher_path()), "--name", name, "--state-dir", str(tmp_path / "state"),
                    "--home", str(ledger or home), *extra, "--", sys.executable, str(script), str(out)]
            started.append(subprocess.Popen(argv, env=env))
            return started[-1]

        @staticmethod
        def by_hand(out, **extra_env):
            base = getattr(sys, "_base_executable", sys.executable)
            argv = [base, str(script), str(out), sysconfig.get_paths()["purelib"]]
            started.append(subprocess.Popen(argv, env=dict(env, **extra_env),
                                            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP))
            return started[-1]

        @staticmethod
        def log(name):
            path = tmp_path / "state" / f"{name}.log"
            return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

        @staticmethod
        def pin(pid, created=None):
            pinned.append(_Pinned(pid, created))
            return pinned[-1]

        @staticmethod
        def host_up(out, count=1, cache=None):
            """The *count*-th host's pid, once its heartbeat is fresh."""
            cache = cache or Win.cache()
            _wait_for(lambda: len(Win.launches(out)) >= count and (out / "pid").is_file()
                      and int((out / "pid").read_text()) == Win.launches(out)[count - 1],
                      what=f"host {count}")
            pid = int((out / "pid").read_text())
            _wait_for(lambda: (serve.read_heartbeat(cache) or {}).get("pid") == pid
                      and serve.heartbeat_is_fresh(cache), what=f"host {count}'s heartbeat")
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
    stamp = miner.miner_dir() / "miner.last-run"
    stamp.touch()
    os.utime(stamp, (1, 1))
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
    assert "the command stopped on request with exit 0 (graceful stop)" in log
    assert win.launches(out) == [pid]


@windows
def test_windows_a_busy_host_is_ended_after_the_grace_and_the_log_says_so(win):
    name, out = _leaf(), win.out("busy")
    launcher = win.launcher(name, out, "--stop-grace", "1")
    pid = win.host_up(out)
    host = win.pin(pid)
    (out / "busy").write_text("now")
    _wait_for(lambda: (out / "busy-started").is_file(), what="the long job to start")
    began = time.monotonic()
    assert win.tasks.request_stop(name)
    assert launcher.wait(timeout=_PROCESS_SECS) == 0
    assert time.monotonic() - began < 15
    _wait_for(lambda: not host.alive(), what="the ended host")
    assert not (out / f"exit-{pid}").exists()
    log = win.log(name)
    assert "the command did not stop within 1 s; ending it (forced stop)" in log
    assert "graceful stop" not in log


@windows
def test_windows_serve_stop_ends_the_host_with_a_clean_exit(win, monkeypatch, capsys):
    monkeypatch.setitem(capabilities.AVAILABLE, "background", True)
    monkeypatch.setitem(capabilities.AVAILABLE, "supervisor", True)
    stop_file = sw.stop_path(sw.ledger_identity(win.home))
    assert cli.main(["serve", "--stop"]) == 1, "no host yet: nothing to stop, nothing written"
    assert json.loads(capsys.readouterr().out)["requested"] is False
    assert not stop_file.exists()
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
    assert win.launches(out) == [pid] and list(stop_file.parent.iterdir()) == []


@windows
def test_windows_restart_request_relaunches_exactly_once(win, tmp_path):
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
    assert not (tmp_path / "state" / f"{name}.handoff").exists(), "handed on once, then gone"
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
def test_windows_a_host_with_a_launchers_variables_but_not_its_child_ignores_it(win, tmp_path):
    """A by-hand host that inherited a live launcher's variables (its event
    name and identity) neither restarts nor stops on that launcher."""
    other = tmp_path / "other-ledger"
    other.mkdir()
    name, supervised = _leaf(), win.out("supervised")
    launcher = win.launcher(name, supervised, ledger=other)
    win.host_up(supervised, cache=worker.cache_dir(other))
    identity = _wait_for(lambda: (supervised / "launcher-env").is_file()
                         and (supervised / "launcher-env").read_text(), what="the launcher's identity")
    out = win.out("inherited")
    proc = win.by_hand(out, **{supervisor.STOP_EVENT_ENV: tasks.stop_event_name(name),
                               tasks.LAUNCHER_ENV: identity})
    pid = win.host_up(out)
    receipt = serve.request_restart(win.cache())
    result = Path(receipt["result_path"])
    _wait_for(lambda: result.is_file() and json.loads(result.read_text())["status"] not in ("restarting", None)
              and json.loads(result.read_text())["status"], what="the restart's outcome")
    outcome = json.loads(result.read_text())
    assert outcome["status"] == "refused" and "started by hand" in outcome["error"]
    assert win.tasks.request_stop(name) and launcher.wait(timeout=_PROCESS_SECS) == 0
    time.sleep(4)
    assert proc.poll() is None and win.launches(out) == [pid], "the other launcher's stop is not its"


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
    stamp = miner.miner_dir() / "miner.last-run"
    stamp.touch()
    os.utime(stamp, (1, 1))
    out = win.out("kicked")
    kicker = tmp_path / "kicker.py"
    kicker.write_text(_KICKER)
    env = dict(win.env, W7_STAND_IN_OUT=str(out), SELF_LEARN_OVERRIDE_WORKER_ENABLED="1",
               SELF_LEARN_WORKER_AUTOKICK="1",
               SELF_LEARN_MINER_AUTOKICK="1")
    for name in ("SELF_LEARN_OVERRIDE_MINER_AUTOKICK", "SELF_LEARN_OVERRIDE_WORKER_AUTOKICK"):
        env.pop(name)
    control_pid = tmp_path / "control-pid"
    pins: dict[int, _Pinned] = {}
    gone: set[int] = set()

    def pin_new():
        """Pin every child that has recorded itself, as it appears, by the
        identity it recorded; one already gone (or replaced) is skipped."""
        for path in sorted(out.glob("child-*.json")):
            record = json.loads(path.read_text())
            if record["pid"] in pins or record["pid"] in gone:
                continue
            try:
                pins[record["pid"]] = win.pin(record["pid"], record["created"])
            except Exception:  # noqa: BLE001 -- it exited before the open, or the pid is another's
                gone.add(record["pid"])
        return [json.loads(path.read_text()) for path in sorted(out.glob("child-*.json"))]

    try:
        kicked = subprocess.Popen([sys.executable, str(kicker), str(shadow.parent), str(control_pid)],
                                  env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            stdout, stderr = kicked.communicate(timeout=60)
        finally:
            pin_new()
        assert kicked.returncode == 0, stdout + stderr
        # Control: a child the kicker started the ordinary way died with it.
        _wait_for(lambda: not procs.pid_alive(int(control_pid.read_text())), timeout=15,
                  what="the kicker's ordinary child to end with it")
        assert "worker kick: spawned" in stdout
        assert "miner: catch-up run spawned" in stderr
        records = _wait_for(lambda: len(found := pin_new()) >= 2 and found, what="both detached children")
        time.sleep(2)
        records = pin_new()
        assert len(records) == 2, records
        assert sorted(record["argv"] for record in records) == [
            ["mine", "run", "--trigger", "kick"], ["worker", "run", "--coalesce"]]
        assert all(Path(record["cwd"]) == win.home for record in records)
        assert gone == set() and all(pins[record["pid"]].alive() for record in records), \
            "the kicked work outlives the command that kicked it"
        window = int((worker.cache_dir(win.home) / "worker.window").read_text().strip())
        (worker_record,) = [record for record in records if record["argv"][0] == "worker"]
        assert window in (worker_record["pid"], worker_record["ppid"])
    finally:
        pin_new()  # whatever appeared, however the test ended: the fixture ends each pinned one
