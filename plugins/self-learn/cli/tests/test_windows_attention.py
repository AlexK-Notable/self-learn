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
  Every process is pinned by a handle and admitted only once checked
  against what the test knows of it (a saved identity, or its image and a
  creation time after the test began); cleanup acts on those handles, and
  on a run job only through the product's own check that its recorded
  holder is inside it. Nothing is ended by a name or by an unchecked
  process number, every handle is closed in ``finally``, and a cleanup
  that fails fails the test.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import textwrap
import threading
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
    monkeypatch.delenv(aw.RUN_JOB_ENV, raising=False)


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


def _no_probe_left():
    _wait_for(lambda: not any(t.is_alive() and t.name == aw._PROBE_THREAD for t in threading.enumerate()),
              10, "the host probe thread to end")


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
    monkeypatch.setattr(aw, "_name_and_status",
                        lambda home: asked.append(home) or ("\\self-learn\\host-x", _status(state)))
    found = aw.broken_host_items(tmp_path / "home", _Ctx(tmp_path / "cache"))
    assert asked == [tmp_path / "home"]
    assert bool(found) is item
    if item:
        (one,) = found
        assert one["kind"] == "broken.host" and one["class"] == "needs-you"
        assert one["subject"] == "host@never" and one["since"] is None
        assert "\\self-learn\\host-x" in one["_why"] and "heartbeat is missing" in one["_why"]
        assert [o["via"] for o in one["options"]] == ["fix"]


def _heartbeat(cache: Path, text: str) -> None:
    from self_learn import serve

    serve.heartbeat_path(cache).parent.mkdir(parents=True, exist_ok=True)
    serve.heartbeat_path(cache).write_text(text, encoding="utf-8")


def test_a_fresh_heartbeat_never_asks_task_scheduler(tmp_path, monkeypatch):
    """As on Linux, the manager is asked only when the heartbeat is stale.
    Mutation: ask whatever the heartbeat -> red."""
    cache = tmp_path / "cache"
    _heartbeat(cache, json.dumps({"ts": time.time()}))
    monkeypatch.setattr(aw, "_name_and_status", lambda home: pytest.fail("asked with a fresh heartbeat"))
    assert aw.broken_host_items(tmp_path / "home", _Ctx(cache)) == []
    _heartbeat(cache, json.dumps({"ts": time.time() - 3600}))
    monkeypatch.setattr(aw, "_name_and_status", lambda home: ("t", _status("failed")))
    (item,) = aw.broken_host_items(tmp_path / "home", _Ctx(cache))  # control: stale asks
    assert "60 minutes old" in item["_why"]


@pytest.mark.parametrize("ts", ["NaN", "Infinity", "-Infinity", "1e300", "-1e300", "true", '"12"'],
                         ids=["nan", "infinity", "minus-infinity", "huge", "minus-huge", "bool", "string"])
def test_a_heartbeat_time_that_is_not_a_time_reads_as_missing(tmp_path, monkeypatch, ts):
    """A heartbeat whose time is not a finite number a date can be made
    from is a missing heartbeat: the item says so and the list never
    raises. Mutation: compute the age from the raw value (the old reading)
    -> red (NaN and -1e300 raise, 1e300 reads as fresh)."""
    cache = tmp_path / "cache"
    _heartbeat(cache, '{"ts": %s}' % ts)
    monkeypatch.setattr(aw, "_name_and_status", lambda home: ("t", _status("stopped")))
    (item,) = aw.broken_host_items(tmp_path / "home", _Ctx(cache))
    assert item["subject"] == "host@never" and "heartbeat is missing" in item["_why"]


def test_host_status_never_raises(tmp_path, monkeypatch):
    """A lookup that raises is `unknown`, never an exception in the list;
    a name that could not be found out is no name. Mutation: let the error
    through -> red."""
    def boom(name, *, timeout):
        raise RuntimeError("COM is gone")

    monkeypatch.setattr(supervisor, "host_name", lambda home=None: "\\self-learn\\host-x")
    monkeypatch.setattr(supervisor, "status", boom)
    name, status = aw.host_status(tmp_path)
    assert name == "\\self-learn\\host-x" and status.state == "unknown" and "COM is gone" in status.raw
    monkeypatch.setattr(supervisor, "host_name", lambda home=None: (_ for _ in ()).throw(OSError("no SID")))
    name, status = aw.host_status(tmp_path)
    assert name is None and status.state == "unknown" and "no SID" in status.raw


def test_the_host_probe_is_bounded_and_never_piles_threads_up(tmp_path, monkeypatch):
    """A name lookup that hangs (a stalled folder resolution) is `unknown`
    within the probe's bound, the list makes no item and does not raise, and
    no second probe starts while the first is stuck. Mutations: run the name
    lookup outside the bound -> red (the call hangs past it); start a new
    probe each poll -> red (two lookups, two threads)."""
    release = threading.Event()
    calls = []

    def stuck(home=None):
        calls.append(home)
        release.wait(30)
        return "\\self-learn\\host-x"

    monkeypatch.setattr(supervisor, "host_name", stuck)
    monkeypatch.setattr(supervisor, "status", lambda name, *, timeout: _status("failed"))
    monkeypatch.setattr(aw, "HOST_PROBE_SECS", 0.3)
    try:
        began = time.monotonic()
        name, status = aw.host_status(tmp_path)
        assert time.monotonic() - began < 3
        assert name is None and status.state == "unknown" and "within 0.3 s" in status.raw
        assert aw.broken_host_items(tmp_path, _Ctx(tmp_path / "cache")) == []
        assert aw.host_status(tmp_path)[1].state == "unknown"
        assert len(calls) == 1
        assert sum(t.is_alive() and t.name == aw._PROBE_THREAD for t in threading.enumerate()) == 1
    finally:
        release.set()
    _no_probe_left()
    monkeypatch.setattr(supervisor, "host_name", lambda home=None: "\\self-learn\\host-x")
    assert aw.host_status(tmp_path)[1].state == "failed"  # control: it answers once the stuck one is gone


def test_fix_restarts_the_task_and_refuses_a_missing_one_saying_how_to_register(tmp_path, monkeypatch):
    """Mutations: restart without the status read -> red (the missing case
    reaches `restart`); drop the hint -> red; restart the display label when
    the name lookup failed -> red."""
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

    calls.clear()
    monkeypatch.setattr(supervisor, "restart", lambda name, *, timeout: calls.append((name, timeout)))
    monkeypatch.setattr(supervisor, "host_name", lambda home=None: (_ for _ in ()).throw(OSError("no SID")))
    with pytest.raises(aw.SessionError) as unnamed:
        aw.fix(tmp_path)
    assert "could not be looked up" in str(unnamed.value) and "no SID" in str(unnamed.value)
    assert calls == []


def test_a_saved_process_number_outside_the_windows_range_is_malformed():
    """Mutation: drop the upper bound -> red."""
    def ident(pid):
        return {"pid": pid, "image": "C:\\bin\\claude.exe", "created": 5}

    assert aw._saved(ident(0xFFFFFFFF)) is not None and aw._saved(ident(1)) is not None
    for bad in (0, -1, 0x100000000, 2 ** 80, True, 1.0, "12"):
        assert aw._saved(ident(bad)) is None, bad


def _ident(pid, created=1000):
    return {"pid": pid, "image": "C:\\bin\\claude.exe", "created": created}


UNIT = "self-learn-run-0123456789ab"
ITEM = "att-0123456789ab"
JOB = f"Local\\{UNIT}-" + "cafe" * 8


def _record(unit=UNIT, job=None, *, home=None, **extra):
    record = {"unit": unit, "at": "2026-11-28T10:00:00Z", "job": job or f"Local\\{unit}-" + "cafe" * 8,
              "holder": _ident(10), "session": _ident(11), "terminal": "console",
              "ledger": aw._ledger_key(home) if home is not None else None,
              "windows_session": aw._windows_session()}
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
    ("open", "open"), ("session-only", "foreign"), ("no-job", "closed"), ("empty", "closed"),
    ("rebooted", "closed"), ("rebooted-but-inside", "open"), ("foreign", "foreign"),
    ("no-holder", "closed"), ("other-items-job", "closed"), ("short-suffix", "closed"),
])
def test_a_record_is_judged_by_its_job_and_its_holder(monkeypatch, case, expected):
    """Only the recorded holder, seen in the job, makes it open; the job is
    looked at before the boot estimate. Mutations: trust the session's
    identity alone -> red (session-only); judge the boot estimate first ->
    red (rebooted-but-inside); accept a job named for another item, or a
    short suffix -> red."""
    record = _record()
    job = _FakeJob(active=3)
    members = {10}
    if case == "session-only":
        members = {11}
    elif case == "no-job":
        job = None
    elif case == "empty":
        job.active = 0
    elif case in ("rebooted", "foreign"):
        members = set()
    elif case == "no-holder":
        record = {**record, "holder": None}
    elif case == "other-items-job":
        record = {**record, "job": "Local\\self-learn-run-ba9876543210-" + "cafe" * 8}
    elif case == "short-suffix":
        record = {**record, "job": f"Local\\{UNIT}-cafe0001"}
    opened = _fake_jobs(monkeypatch, job, members, predates=case.startswith("rebooted"))
    state, handle = aw._inspect(record, UNIT, aw.JOB_OBJECT_QUERY)
    assert state == expected
    assert handle is (job if expected == "open" else None)
    if case in ("no-holder", "other-items-job", "short-suffix"):
        assert opened == []  # judged from the record alone: no job is even opened
    if case.startswith("rebooted"):
        assert opened == [record["job"]]  # the job is looked at first
    if job is not None and expected != "open" and opened:
        assert job.closed


def test_stop_terminates_only_an_open_job_and_waits_until_it_is_empty(monkeypatch):
    """Mutations: terminate a foreign job -> red; report stopped without
    seeing the job empty -> red (the stuck case passes)."""
    job = _FakeJob(active=2)
    _fake_jobs(monkeypatch, job, {10})
    assert aw.stop(_record(), UNIT) is True and job.terminated == aw.STOPPED_EXIT == 0 and job.closed

    closed = _FakeJob(active=0)
    _fake_jobs(monkeypatch, closed, {10})
    assert aw.stop(_record(), UNIT) is False and closed.terminated is None

    foreign = _FakeJob(active=2)
    _fake_jobs(monkeypatch, foreign, set())
    with pytest.raises(aw.SessionError) as refused:
        aw.stop(_record(), UNIT)
    assert "not the session" in str(refused.value) and foreign.terminated is None

    stuck = _FakeJob(active=2)
    _fake_jobs(monkeypatch, stuck, {10}, stuck=True)
    monkeypatch.setattr(aw, "STOP_SECS", 0.2)
    with pytest.raises(aw.SessionError) as late:
        aw.stop(_record(), UNIT)
    assert "did not stop" in str(late.value) and stuck.closed


def _cache(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    return tmp_path / "home"


def _put(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _claim_file(home: Path, item_id: str = ITEM) -> Path:
    return attention.cache_dir(home) / "attention" / "claims" / f"{item_id}.json"


def _run_file(home: Path, item_id: str = ITEM) -> Path:
    return attention.cache_dir(home) / "attention" / "runs" / f"{item_id}.json"


def _stoppable(home, record, claim_job):
    from self_learn.primitives import chrono

    _put(_run_file(home), record)
    _put(_claim_file(home), {"session": "sess-a", "at": chrono.now_iso(), "unit": UNIT, "job": claim_job})


@pytest.mark.parametrize("case", ["same-launch", "superseded", "no-job", "other-ledger", "other-sign-in"])
def test_stop_acts_only_on_this_ledgers_launch_the_claim_was_made_in(tmp_path, monkeypatch, case):
    """`attention stop` on Windows, under the item's lock: the claim and the
    run record must name the same job, the record this ledger's and this
    Windows sign-in session's; otherwise nothing is ended, the claim stays
    and the record is not marked. Mutations: drop the generation check ->
    red (superseded: the newer session ends); drop the ledger check -> red;
    clear the claim on a refusal -> red; drop the sign-in check -> red."""
    home = _cache(tmp_path, monkeypatch)
    job = _FakeJob(active=2)
    _fake_jobs(monkeypatch, job, {10})
    record = _record(home=home)
    claim_job = {"superseded": f"Local\\{UNIT}-" + "beef" * 8, "no-job": None}.get(case, record["job"])
    if case == "other-ledger":
        record = {**record, "ledger": str(tmp_path / "another-ledger")}
    if case == "other-sign-in":
        monkeypatch.setattr(aw, "_windows_session", lambda: 7)
        record = {**record, "windows_session": 3}
    _stoppable(home, record, claim_job)
    if case == "same-launch":
        assert aw.stop_session(home, ITEM, UNIT) is True and job.terminated == 0
        assert not _claim_file(home).exists() and json.loads(_run_file(home).read_text())["stopped_at"]
        return
    with pytest.raises(aw.SessionError) as refused:
        aw.stop_session(home, ITEM, UNIT)
    words = {"superseded": "another launch", "no-job": "another launch", "other-ledger": "another ledger",
             "other-sign-in": "another Windows sign-in session"}[case]
    assert words in str(refused.value) and "nothing was changed" in str(refused.value).lower()
    assert job.terminated is None
    assert json.loads(_claim_file(home).read_text())["job"] == claim_job
    assert "stopped_at" not in json.loads(_run_file(home).read_text())


def test_stop_waits_for_a_launch_holding_the_items_lock_then_refuses(tmp_path, monkeypatch):
    """Mutation: stop without the item's lock -> red (it ends the session
    while a launch is rewriting its record)."""
    home = _cache(tmp_path, monkeypatch)
    job = _FakeJob(active=2)
    _fake_jobs(monkeypatch, job, {10})
    record = _record(home=home)
    _stoppable(home, record, record["job"])
    monkeypatch.setattr(aw, "STOP_LOCK_SECS", 0.2)
    with aw._item_lock(home, ITEM, wait=0):
        with pytest.raises(aw.SessionError) as busy:
            aw.stop_session(home, ITEM, UNIT)
    assert "still under way" in str(busy.value) and job.terminated is None
    assert aw.stop_session(home, ITEM, UNIT) is True  # control: the lock released, it stops


def test_a_claim_is_this_launchs_only_from_inside_its_job_and_a_superseded_one_is_refused(tmp_path, monkeypatch):
    """`attention claim`: the job of the record when this process is in it;
    no unit from outside any launch; refused when the holder's variable
    names a launch of this item that the record does not cover. Mutations:
    answer without the membership check -> red; accept a superseded
    launch with no unit -> red; accept another ledger's record -> red."""
    home = _cache(tmp_path, monkeypatch)
    job = _FakeJob(active=2)
    _fake_jobs(monkeypatch, job, {10})
    record = _record(home=home)
    monkeypatch.setattr(aw, "_self_in", lambda j: True)
    assert aw.caller_job(home, record, UNIT) == record["job"]
    monkeypatch.setattr(aw, "_self_in", lambda j: False)
    assert aw.caller_job(home, record, UNIT) is None  # outside, and no launch says otherwise
    assert aw.caller_job(home, None, UNIT) is None
    older = f"Local\\{UNIT}-" + "beef" * 8
    monkeypatch.setenv(aw.RUN_JOB_ENV, older)
    with pytest.raises(aw.SessionError) as superseded:
        aw.caller_job(home, record, UNIT)
    assert older in str(superseded.value) and "refused" in str(superseded.value)
    monkeypatch.setenv(aw.RUN_JOB_ENV, "Local\\self-learn-run-ba9876543210-" + "beef" * 8)
    assert aw.caller_job(home, record, UNIT) is None  # another item's launch claiming this one: no unit
    monkeypatch.setattr(aw, "_self_in", lambda j: True)
    monkeypatch.setenv(aw.RUN_JOB_ENV, record["job"])
    foreign = {**record, "ledger": str(tmp_path / "another-ledger")}
    with pytest.raises(aw.SessionError) as other_ledger:
        aw.caller_job(home, foreign, UNIT)
    assert "another ledger" in str(other_ledger.value)
    monkeypatch.delenv(aw.RUN_JOB_ENV)
    assert aw.caller_job(home, foreign, UNIT) is None
    monkeypatch.setattr(aw, "_open_job", lambda name, access: (_ for _ in ()).throw(OSError("x")))
    assert aw.caller_job(home, record, UNIT) is None  # cannot tell, outside any launch: not ours


def test_whether_a_session_is_open_refuses_the_launch_when_it_cannot_be_told(tmp_path, monkeypatch):
    """Mutations: read an inspection error as closed -> red; launch over a
    live session of another sign-in -> red; launch over another ledger's
    live session -> red."""
    home = _cache(tmp_path, monkeypatch)
    job = _FakeJob(active=2)
    _fake_jobs(monkeypatch, job, {10})
    record = _record(home=home)
    assert aw.session_state(home, record, UNIT) == "open" and job.closed
    assert aw.session_state(home, None, UNIT) == "closed"
    assert aw.session_state(home, {"unit": UNIT, "at": "x"}, UNIT) == "closed"  # a Linux-shaped record
    _fake_jobs(monkeypatch, None, set())
    assert aw.session_state(home, record, UNIT) == "closed"
    monkeypatch.setattr(aw, "_open_job", lambda name, access: (_ for _ in ()).throw(OSError("denied")))
    with pytest.raises(aw.SessionError) as unasked:
        aw.session_state(home, record, UNIT)
    assert "could not be checked" in str(unasked.value) and "denied" in str(unasked.value)
    _fake_jobs(monkeypatch, _FakeJob(active=2), {10})
    with pytest.raises(aw.SessionError) as other_ledger:
        aw.session_state(home, {**record, "ledger": "elsewhere"}, UNIT)
    assert "another ledger" in str(other_ledger.value)
    _fake_jobs(monkeypatch, None, set())
    assert aw.session_state(home, {**record, "ledger": "elsewhere"}, UNIT) == "closed"
    monkeypatch.setattr(aw, "_windows_session", lambda: 7)
    monkeypatch.setattr(aw, "_identity", lambda pid: aw._saved(_ident(pid))[1])
    with pytest.raises(aw.SessionError) as other_sign_in:
        aw.session_state(home, {**record, "windows_session": 3}, UNIT)
    assert "another Windows sign-in session" in str(other_sign_in.value)
    monkeypatch.setattr(aw, "_identity", lambda pid: None)
    assert aw.session_state(home, {**record, "windows_session": 3}, UNIT) == "closed"


class _FakeHolder:
    def __init__(self, state):
        self.state = state
        self.closed = False

    def wait(self, secs):
        return self.state.get("code")

    def close(self):
        self.closed = True


def _fake_launch(monkeypatch, tmp_path, *, wt, behaviour, gate=None):
    """`launch` with the program search, the terminal search, both
    launches and the kernel look at the holder replaced. The holder is a
    thread that plays the handshake; *behaviour* maps a terminal to what it
    does: ``ok``, ``silent`` (no first report), ``error`` (a first report
    with an error), ``wrong-job``, ``exit-74`` (the console exits so, with
    no report), ``start-error`` (an error in the second report),
    ``exit-78`` (exits so after ``go``, no second report) or ``hang``
    (nothing after ``go``)."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    from self_learn import provider

    monkeypatch.setattr(provider, "_installed_cli_path_windows", lambda: ("C:\\bin\\claude.exe", "installed"))
    monkeypatch.setattr(aw, "find_windows_terminal", lambda cwd=None: wt)
    monkeypatch.setattr(aw, "_terminate", lambda job, code=1: pytest.fail("a launch never ends anything"))
    seen = {"started": [], "pinned": [], "violations": [], "threads": []}
    state = {}

    def holder(terminal, argv):
        seen["started"].append((terminal, list(argv)))
        spec = json.loads(Path(argv[-1]).read_text(encoding="utf-8"))
        what = behaviour[terminal]

        def play():
            if gate is not None:
                gate.wait(30)
            if what in ("silent", "exit-74"):
                return
            if what == "error":
                _put(Path(spec["first"]), {"error": "the session's job could not be made: denied"})
                return
            job = "Local\\elsewhere" if what == "wrong-job" else spec["job"]
            _put(Path(spec["first"]), {"job": job, "holder": _ident(20), "windows_session": 1})
            go = Path(spec["go"])
            deadline = time.monotonic() + 10
            while not go.exists() and Path(argv[-1]).exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            if not go.exists():
                return
            if go.read_text(encoding="utf-8") != spec["nonce"]:
                seen["violations"].append("go names another attempt")
            found = attention._run_record(tmp_path / "home", ITEM)
            if not found or found.get("job") != spec["job"]:
                seen["violations"].append("go before the run record")
            if what == "start-error":
                state["code"] = aw.HOLD_START_FAILED  # set first: the holder exits as it reports
                _put(Path(spec["second"]), {"error": "C:\\bin\\claude.exe did not start: denied"})
            elif what == "exit-78":
                state["code"] = aw.HOLD_SECOND_UNWRITTEN
            elif what != "hang":
                _put(Path(spec["second"]), {"job": spec["job"], "session": _ident(21)})

        thread = threading.Thread(target=play, daemon=True)
        thread.start()
        seen["threads"].append(thread)

    monkeypatch.setattr(procs, "spawn_detached", lambda argv, cwd=None, **k: holder("wt", argv[5:]))

    class _Proc:
        def __init__(self, code):
            self.returncode = code

        def poll(self):
            return self.returncode

    def console(argv, cwd):
        holder("console", argv)
        return _Proc(74 if behaviour["console"] == "exit-74" else None)

    monkeypatch.setattr(aw, "_start_console", console)

    def pin(saved, job):
        seen["pinned"].append((saved[0], job))
        return _FakeHolder(state), _FakeJob(1)

    monkeypatch.setattr(aw, "_pin_holder", pin)
    monkeypatch.setattr(aw, "READY_SECS", 1.0)
    monkeypatch.setattr(aw, "SECOND_SECS", 1.0)
    return seen


def _launch_files(tmp_path):
    folder = tmp_path / "cache"
    return sorted(p.name for p in folder.rglob("*") if p.name.split("-")[0] in
                  ("launch", "first", "second", "go", "cancel"))


def _launch(tmp_path, args=()):
    return aw.launch(tmp_path / "home", ITEM, args=list(args), cwd="C:\\w")


def test_launch_prefers_windows_terminal_and_records_before_it_says_go(tmp_path, monkeypatch):
    """The two-phase handshake: the record is written, with the holder the
    first report names, before ``go``; the second report adds the session;
    the launch files are removed. Mutations: write ``go`` before the record
    -> red; skip the job-name check of the first report -> red (in the next
    test); keep the launch files -> red."""
    seen = _fake_launch(monkeypatch, tmp_path, wt="C:\\wt.exe", behaviour={"wt": "ok"})
    record = _launch(tmp_path, ["hello there"])
    assert [t for t, _ in seen["started"]] == ["wt"] and seen["violations"] == []
    assert record["terminal"] == "wt" and record["unit"] == UNIT and record["windows_session"] == 1
    assert re.fullmatch(re.escape(f"Local\\{UNIT}-") + "[0-9a-f]{32}", record["job"])
    assert record["holder"]["pid"] == 20 and record["session"]["pid"] == 21
    assert record["ledger"] == aw._ledger_key(tmp_path / "home")
    assert seen["pinned"] == [(20, record["job"])]
    assert attention._run_record(tmp_path / "home", ITEM) == record
    holder = seen["started"][0][1]
    assert holder[1:5] == ["-I", "-m", "self_learn.attention_windows", "hold"]
    assert _launch_files(tmp_path) == []


def test_launch_cancels_a_wrong_or_silent_attempt_and_falls_back_to_a_console(tmp_path, monkeypatch):
    """Mutations: no fallback -> red; trust a first report naming another
    job -> red (it is pinned and recorded); reuse the first job name -> red."""
    seen = _fake_launch(monkeypatch, tmp_path, wt="C:\\wt.exe", behaviour={"wt": "wrong-job", "console": "ok"})
    record = _launch(tmp_path)
    assert [t for t, _ in seen["started"]] == ["wt", "console"] and record["terminal"] == "console"
    assert seen["pinned"] == [(20, record["job"])] and _launch_files(tmp_path) == []
    seen = _fake_launch(monkeypatch, tmp_path, wt="C:\\wt.exe", behaviour={"wt": "silent", "console": "ok"})
    second = _launch(tmp_path)
    assert [t for t, _ in seen["started"]] == ["wt", "console"] and second["job"] != record["job"]
    wt_spec = Path(seen["started"][0][1][-1])
    assert not wt_spec.exists()  # the silent attempt's description is gone: a late holder starts nothing


def test_launch_skips_windows_terminal_when_the_command_line_would_change(tmp_path, monkeypatch):
    seen = _fake_launch(monkeypatch, tmp_path, wt="C:\\wt.exe", behaviour={"wt": "ok", "console": "ok"})
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "100%done"))
    record = _launch(tmp_path)
    assert [t for t, _ in seen["started"]] == ["console"] and record["terminal"] == "console"


def test_launch_refuses_launch_files_that_already_exist_for_its_attempt(tmp_path, monkeypatch):
    """Mutation: drop the check -> red (a stale report is read as this
    attempt's)."""
    seen = _fake_launch(monkeypatch, tmp_path, wt=None, behaviour={"console": "ok"})
    fixed = uuid4()
    monkeypatch.setattr(aw.uuid, "uuid4", lambda: fixed)
    stale = attention.cache_dir(tmp_path / "home") / "attention" / "runs" / ITEM / f"first-{fixed.hex}.json"
    _put(stale, {"job": f"Local\\{UNIT}-{fixed.hex}", "holder": _ident(20), "windows_session": 1})
    with pytest.raises(aw.SessionError) as refused:
        _launch(tmp_path)
    assert "already there" in str(refused.value) and seen["started"] == [] and seen["pinned"] == []


@pytest.mark.parametrize("what, words, recorded", [
    ("error", "job could not be made: denied", False),
    ("silent", "no session reported", False),
    ("exit-74", "could not write its first report", False),
    ("start-error", "did not start: denied", False),
    ("exit-78", "could not write its second report", False),
    ("hang", "not confirmed", True),
], ids=["first-report-error", "silent", "exit-74", "second-report-error", "exit-78", "hang"])
def test_launch_reports_every_failure_of_the_holder(tmp_path, monkeypatch, what, words, recorded):
    """Each failure says what happened: from the report of its phase, or,
    with none, from the holder's exit status. A launch that started
    nothing leaves no record; a holder still running past the bound stays
    recorded, so the page can still stop it. Mutations: drop the
    exit-status words -> red; keep the record of a failed start -> red;
    drop the record of a hanging one -> red."""
    _fake_launch(monkeypatch, tmp_path, wt=None, behaviour={"console": what})
    with pytest.raises(aw.SessionError) as refused:
        _launch(tmp_path)
    assert words in str(refused.value), str(refused.value)
    found = attention._run_record(tmp_path / "home", ITEM)
    assert (found is not None) is recorded
    if recorded:
        assert found["holder"]["pid"] == 20 and found["session"] is None
    assert _launch_files(tmp_path) == []


def test_launch_without_an_installed_claude_refuses(tmp_path, monkeypatch):
    from self_learn import provider

    _fake_launch(monkeypatch, tmp_path, wt=None, behaviour={"console": "ok"})
    monkeypatch.setattr(provider, "_installed_cli_path_windows", lambda: (None, "no native claude.exe on PATH"))
    with pytest.raises(aw.SessionError) as none:
        _launch(tmp_path)
    assert "no installed claude.exe found" in str(none.value)


def test_two_runs_at_once_open_one_session(tmp_path, monkeypatch):
    """The item's lock is held from the open-session check through the
    record: a second `run` while the first is launching is refused, and a
    third, once the first is recorded, finds it open. Mutation: check and
    launch without the lock -> red (two holders start)."""
    from self_learn import attention_answers as answers

    gate = threading.Event()
    seen = _fake_launch(monkeypatch, tmp_path, wt=None, behaviour={"console": "ok"}, gate=gate)
    monkeypatch.setattr(aw, "READY_SECS", 20.0)
    monkeypatch.setattr(answers, "_try_seal", lambda *a, **k: None)
    item = {"id": ITEM, "kind": "approved.pending"}
    results = []

    def run():
        results.append(aw.run_item(tmp_path / "home", item, ITEM, args=[], plan=None, login=False, brief=None))

    first = threading.Thread(target=run)
    first.start()
    try:
        _wait_for(lambda: seen["started"], 10, "the first launch to start its holder")
        second = aw.run_item(tmp_path / "home", item, ITEM, args=[], plan=None, login=False, brief=None)
    finally:
        gate.set()
        first.join(30)
    assert second.exit == answers.EXIT_REFUSED and "still under way" in second.message
    assert [r.exit for r in results] == [answers.EXIT_OK] and len(seen["started"]) == 1
    monkeypatch.setattr(aw, "session_state", lambda home, record, unit: "open" if record else "closed")
    third = aw.run_item(tmp_path / "home", item, ITEM, args=[], plan=None, login=False, brief=None)
    assert third.already_open and len(seen["started"]) == 1


# ================================================================ Linux


@linux
def test_linux_never_loads_the_windows_module(tmp_path, monkeypatch):
    """Every Linux form the lane touched, in a fresh interpreter, each one
    reaching the code after its Windows branch (a positive control per
    form: the run and login run reach the terminal search, the valid stop
    and the fix reach the `systemctl` lookup), and the list, the packet's
    option text and a claim. None loads `attention_windows`. Mutations:
    import it at the top of `attention.py` -> red; move an import out of
    the approved-run branch -> red."""
    from support import make_home

    from self_learn import attention_answers as answers
    from self_learn.primitives import chrono

    cache = tmp_path / "cache"
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    home = make_home(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    _index(home, [_ask("q-restart-daemon", "Restart the daemon")])
    first = next(i for i in attention.collect(home, all_items=True) if i["subject"] == "q-restart-daemon")
    assert answers.answer(home, first["id"], option="opt-yes", launch=False).state == "approved"
    approved = next(i for i in attention.collect(home, all_items=True) if i["kind"] == "approved.pending")
    now = chrono.now_iso()
    unit = attention.run_unit(approved["id"])
    _put(attention.cache_dir(home) / "attention" / "runs" / f"{approved['id']}.json", {"unit": unit, "at": now})
    claim = attention.cache_dir(home) / "attention" / "claims" / f"{approved['id']}.json"
    env = {k: v for k, v in os.environ.items() if k not in settings.AGENT_CALLER_MARKERS}
    env.update(PATH="/usr/bin:/bin")
    script = textwrap.dedent("""
        import shutil, sys
        from pathlib import Path
        from self_learn import attention, attention_answers as answers, attention_packet
        home, approved = Path(sys.argv[1]), sys.argv[2]
        assert attention.read(home)["error"] is None
        assert approved in [i["id"] for i in attention.read(home)["items"]]
        attention_packet._does({"via": "fix"})
        attention_packet._display_path(str(Path.home() / "x"))
        reached = []
        answers.resolve_terminal = lambda home: reached.append("terminal") or None
        real_which = shutil.which
        shutil.which = lambda name, *a, **k: (reached.append(name) or None) if name == "systemctl" \
            else real_which(name, *a, **k)
        result = answers.run(home, approved)
        assert result.exit == answers.EXIT_NO_TERMINAL and reached == ["terminal"], (result, reached)
        login = {"id": "att-0000000000aa", "kind": "hold.credentials", "class": "needs-you",
                 "subject": "credentials@x", "title": "Log in", "options": []}
        items = answers._items
        answers._items = lambda home: [login]
        result = answers.run(home, login["id"], login=True)
        assert result.exit == answers.EXIT_NO_TERMINAL and reached == ["terminal"] * 2, (result, reached)
        answers._items = items
        claim = Path(sys.argv[3])
        claim.parent.mkdir(parents=True, exist_ok=True)
        claim.write_text(sys.argv[4], encoding="utf-8")  # the valid stop's claim, after the runs
        try:
            answers.stop(home, approved)
            raise SystemExit("stop returned")
        except answers.AnswerError as exc:
            assert "systemctl is not on PATH" in str(exc), str(exc)
        broken = {"id": "att-0000000000bb", "kind": "broken.host", "class": "needs-you", "options": []}
        answers._find = lambda home, item_id, items=None: broken
        try:
            answers.fix(home, broken["id"], "opt-restart")
            raise SystemExit("fix returned")
        except answers.AnswerError as exc:
            assert "systemctl is not on PATH" in str(exc), str(exc)
        assert reached == ["terminal", "terminal", "systemctl", "systemctl"], reached
        answers._write_claim(home, approved, "s")
        loaded = [m for m in sys.modules if m.endswith("attention_windows") or m.startswith(("win32", "pywintypes"))]
        print(loaded)
        sys.exit(1 if loaded else 0)
    """)
    done = subprocess.run([sys.executable, "-c", script, str(home), approved["id"], str(claim),
                           json.dumps({"session": "s", "at": now, "unit": unit})], env=env,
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
kernel32.LocalFree.argtypes = [ctypes.c_void_p]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
shell32.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
shell32.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
count = ctypes.c_int()
line = kernel32.GetCommandLineW()
words = shell32.CommandLineToArgvW(line, ctypes.byref(count))
try:
    argv = [words[i] for i in range(count.value)]
finally:
    kernel32.LocalFree(ctypes.cast(words, ctypes.c_void_p))
out = cfg["out"]
os.makedirs(out, exist_ok=True)
RUN_JOB = "SELF_LEARN_RUN_JOB"


def publish(name, data):
    temp = os.path.join(out, name + ".tmp")
    with open(temp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(temp, os.path.join(out, name))


publish("session-%d.json" % os.getpid(), {"pid": os.getpid(), "argv": argv, "line": line, "cwd": os.getcwd(),
                                          "run_job": os.environ.get(RUN_JOB)})
if cfg["mode"] == "exit":
    time.sleep(3)
    os._exit(0)
if cfg["mode"] == "linger":
    time.sleep(120)
    os._exit(0)


# Claude Code (a Bun program) starts its tool commands through libuv, which
# puts each child in a nested kill-on-close job that lets the child's own
# children break away silently. Do the same: the claim runs as a grandchild,
# with Claude Code's environment (the holder's variable included).
class Basic(ctypes.Structure):
    _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
                ("c", ctypes.c_size_t), ("d", ctypes.c_size_t), ("e", wintypes.DWORD),
                ("f", ctypes.c_size_t), ("g", wintypes.DWORD), ("h", wintypes.DWORD)]


class Extended(ctypes.Structure):
    _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("m", ctypes.c_size_t * 4)]


kernel32.CreateJobObjectW.restype = wintypes.HANDLE
kernel32.OpenProcess.restype = wintypes.HANDLE
# The nested job's handle is held for this process's whole life on purpose:
# closing it is what ends the tool's job when the stand-in ends.
job = kernel32.CreateJobObjectW(None, None)
info = Extended()
info.basic.LimitFlags = 0x2000 | 0x0800 | 0x1000  # KILL_ON_JOB_CLOSE, BREAKAWAY_OK, SILENT_BREAKAWAY_OK
assert kernel32.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info))
go = os.path.join(out, "go-%d" % os.getpid())
env = dict(cfg["env"])
if RUN_JOB in os.environ:
    env[RUN_JOB] = os.environ[RUN_JOB]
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
child = subprocess.Popen([cfg["base"], "-c", tool, go, out, json.dumps(cfg["claim"]), json.dumps(env), cfg["base"]])
process = kernel32.OpenProcess(0x0001 | 0x0100 | 0x1000, False, child.pid)  # TERMINATE, SET_QUOTA, QUERY_LIMITED
try:
    assert kernel32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(process)), ctypes.get_last_error()
finally:
    kernel32.CloseHandle(process)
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
    """A process the test opened itself and admitted only after checking
    it, while its handle pinned the PID: against a saved identity, or (for
    a process the test started, known by a PID it was told) its image and a
    creation time after the test began. Ending acts on that handle only."""

    def __init__(self, pid: int, *, identity=None, image: str | None = None, after: int | None = None) -> None:
        import win32api
        import win32con

        access = win32con.PROCESS_TERMINATE | win32con.SYNCHRONIZE | win32con.PROCESS_QUERY_LIMITED_INFORMATION
        self.pid = pid
        self.handle = win32api.OpenProcess(access, False, pid)
        try:
            found = procs.process_identity(pid)
            if identity is not None:
                ok = found == identity
            else:
                ok = (found is not None and image is not None and after is not None
                      and os.path.samefile(found.image, image) and found.created >= after)
            if not ok:
                raise AssertionError(f"process {pid} is not the one the test expected (found {found})")
        except BaseException:
            self.handle.Close()
            raise

    def alive(self) -> bool:
        import win32event

        return win32event.WaitForSingleObject(self.handle, 0) == win32event.WAIT_TIMEOUT

    def end(self) -> None:
        import pywintypes
        import win32event
        import win32process

        try:
            if self.alive():
                try:
                    win32process.TerminateProcess(self.handle, 1)
                except pywintypes.error as exc:
                    if exc.winerror != 5:
                        raise
            if win32event.WaitForSingleObject(self.handle, 10000) != win32event.WAIT_OBJECT_0:
                raise AssertionError(f"cleanup: process {self.pid} did not end")
        finally:
            self.handle.Close()


@pytest.fixture
def pins():
    """Pinned processes and run records, ended after the test whatever it
    did; a failed cleanup fails the test. A run is ended only through the
    product's own check (its recorded holder seen in its job); nothing is
    ended by a name or by a process number that was not checked."""
    from self_learn.primitives import _procs_windows

    began = _procs_windows._now()
    pinned: list[_Pinned] = []
    runs: list[dict] = []

    class Pins:
        @staticmethod
        def record(raw: dict) -> _Pinned:
            saved = aw._saved(raw)
            assert saved is not None, raw
            pinned.append(_Pinned(saved[0], identity=saved[1]))
            return pinned[-1]

        @staticmethod
        def identity(pid: int, identity) -> _Pinned:
            pinned.append(_Pinned(pid, identity=identity))
            return pinned[-1]

        @staticmethod
        def child(pid: int, image: str = _BASE) -> _Pinned:
            pinned.append(_Pinned(pid, image=image, after=began))
            return pinned[-1]

        @staticmethod
        def run(record: dict) -> None:
            runs.append(record)

    yield Pins
    errors = []
    for record in runs:
        try:
            _state, job = aw._inspect(record, record["unit"], aw.JOB_OBJECT_QUERY | aw.JOB_OBJECT_TERMINATE)
            if job is not None:
                try:
                    aw._terminate(job)
                finally:
                    job.Close()
        except Exception as exc:  # noqa: BLE001 -- every step is tried
            errors.append(f"{record.get('job')}: {exc}")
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


def _claim_script(item_id: str, session: str = "sess-standin") -> str:
    return ("import sys\n"
            "from self_learn.primitives import capabilities\n"
            "capabilities.AVAILABLE['desktop'] = True\n"
            # `attention claim` also needs `background` (S-191's per-subcommand rows).
            "capabilities.AVAILABLE['background'] = True\n"
            "from self_learn import cli\n"
            f"sys.exit(cli.main(['attention', 'claim', {item_id!r}, '--session', {session!r}]))\n")


def _claim_argv(item_id: str) -> list[str]:
    return [sys.executable, "-c", _claim_script(item_id)]


def _child_env() -> dict:
    return {k: v for k, v in os.environ.items() if k not in settings.AGENT_CALLER_MARKERS}


def _use_standin(monkeypatch, exe: Path, *, wt: bool) -> None:
    from self_learn import provider

    monkeypatch.setattr(provider, "_installed_cli_path_windows", lambda: (str(exe), "installed (test)"))
    if not wt:
        monkeypatch.setattr(aw, "find_windows_terminal", lambda cwd=None: None)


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


def _no_launch_files(home: Path, item_id: str) -> list[str]:
    folder = attention.cache_dir(home) / "attention" / "runs" / item_id
    return sorted(p.name for p in folder.glob("*") if p.name.split("-")[0] in
                  ("launch", "first", "second", "go", "cancel"))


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
        pins.child(first_pid)
        from self_learn.primitives import _procs_windows

        window = dict(_procs_windows._process_parents()).get(first_pid)
        print("first window:", " <- ".join(_chain(first_pid)))

    result = answers.run(home, item_id)
    assert result.exit == answers.EXIT_OK, result.message
    record = attention._run_record(home, item_id)
    pins.run(record)
    holder, session = pins.record(record["holder"]), pins.record(record["session"])
    assert record["terminal"] == ("wt" if wt else "console")
    assert record["unit"] == attention.run_unit(item_id) and record["job"].startswith(f"Local\\{record['unit']}-")
    assert record["ledger"] == aw._ledger_key(home) and record["windows_session"] == aw._windows_session()
    assert os.path.samefile(record["session"]["image"], exe) and holder.alive() and session.alive()
    assert _no_launch_files(home, item_id) == []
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
        tab = pins.identity(parent, found)
    if window is not None:
        host = dict(_procs_windows._process_parents()).get(tab.pid)
        assert host == window, f"the new tab is hosted by {host}, not the running Windows Terminal {window}"

    # Claude Code got exactly the brief's message, with every awkward
    # character, and the holder's variable naming its job.
    seen = _session_pids(out)
    brief = attention.cache_dir(home) / "attention" / "runs" / item_id / "brief.md"
    assert seen["argv"][1:] == [answers._brief_text(item_id, approved["title"]).splitlines()[0]
                                + f" Read {brief} and follow it."]
    assert AWKWARD in seen["argv"][1] and seen["pid"] == session.pid and seen["run_job"] == record["job"]

    # The claim, made from a grandchild inside a libuv-like nested job, is ours.
    tool = json.loads(_wait_for(lambda: (out / "tool.json").is_file() and (out / "tool.json").read_text(),
                                60, "the claim from inside the session"))
    tool_pins = [pins.child(tool["tool"]), pins.child(tool["sleeper"])]
    assert tool["code"] == 0, (out / "claim.out").read_text(errors="replace")
    claim = json.loads((attention.cache_dir(home) / "attention" / "claims" / f"{item_id}.json").read_text())
    assert claim["session"] == "sess-standin" and claim["unit"] == record["unit"] and claim["job"] == record["job"]
    # Control: this test process, outside the job, is not in the session.
    assert aw.caller_job(home, record, record["unit"]) is None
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


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


@windows
def test_windows_a_session_that_exited_is_a_closed_terminal(ledger, tmp_path, monkeypatch, pins):
    """Claude Code exits on its own: its holder ends, the job goes, `run`
    opens a new terminal instead of saying one is open, and `stop` on a
    claim from it clears the hold with Linux's "already closed" words.
    Mutation: a missing job read as open -> red."""
    from self_learn import attention_answers as answers

    home, approved = ledger
    item_id = approved["id"]
    out = tmp_path / "standin-out"
    _use_standin(monkeypatch, _claude_exe(tmp_path / "bin", out, mode="exit"), wt=False)
    assert answers.run(home, item_id).exit == answers.EXIT_OK
    record = attention._run_record(home, item_id)
    pins.run(record)
    holder = pins.record(record["holder"])
    _wait_for(lambda: not holder.alive(), 30, "the holder to end with its session")
    assert aw.session_state(home, record, record["unit"]) == "closed"
    claims = attention.cache_dir(home) / "attention" / "claims"
    _write_json(claims / f"{item_id}.json",
                {"session": "sess-gone", "at": record["at"], "unit": record["unit"], "job": record["job"]})
    assert answers.stop(home, item_id) == answers.ALREADY_CLOSED_MESSAGE
    assert attention._claim(home, item_id, attention._now()) is None
    again = answers.run(home, item_id)  # not "already open": a new terminal
    assert again.exit == answers.EXIT_OK and not again.already_open
    second = attention._run_record(home, item_id)
    pins.run(second)
    pins.record(second["holder"])
    assert second["job"] != record["job"]
    # `claim` and `done` from a process outside the session (this one):
    # the claim names no unit, and the session that holds it closes the work.
    answers.claim(home, item_id, "sess-done")
    claim = json.loads((claims / f"{item_id}.json").read_text(encoding="utf-8"))
    assert claim["session"] == "sess-done" and claim["unit"] is None and claim["job"] is None
    assert answers.done(home, item_id, session="sess-done", note="checked it by hand").startswith("out-")
    assert [i["kind"] for i in attention.collect(home, all_items=True)
            if i["subject"] == approved["subject"]] == ["decided.approved-done"]


@windows
def test_windows_a_program_that_cannot_start_is_reported_at_once(ledger, tmp_path, monkeypatch):
    """The holder is inside the session's job when it starts Claude Code, so
    a failure there is reported (in its second report) before anything
    closes the job (closing it would end the holder itself), and the launch
    leaves no record. Mutation: close the job handle before the report ->
    red (the launch waits out its bound)."""
    from self_learn import attention_answers as answers

    home, approved = ledger
    _use_standin(monkeypatch, tmp_path / "gone" / "claude.exe", wt=False)
    began = time.monotonic()
    result = answers.run(home, approved["id"])
    assert result.exit == answers.EXIT_REFUSED
    assert "did not start" in result.message and "not confirmed" not in result.message, result.message
    assert time.monotonic() - began < aw.READY_SECS
    assert attention._run_record(home, approved["id"]) is None
    assert _no_launch_files(home, approved["id"]) == []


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
    pins.run(record)
    pins.record(record["holder"])
    assert record["unit"] == attention.run_unit(login["id"])
    seen = _session_pids(out)
    assert seen["argv"][1:] == []
    assert os.path.samefile(seen["cwd"], os.path.expanduser("~"))


@windows
def test_windows_two_runs_at_once_open_one_session(ledger, tmp_path, monkeypatch, pins):
    """Two `attention run` calls for one approval at the same moment: one
    terminal opens, the other is refused, and a third, while the session
    runs, finds it open. Mutation: launch without the item's lock -> red
    (two stand-ins start)."""
    from self_learn import attention_answers as answers

    home, approved = ledger
    item_id = approved["id"]
    out = tmp_path / "standin-out"
    _use_standin(monkeypatch, _claude_exe(tmp_path / "bin", out, mode="linger"), wt=False)
    barrier = threading.Barrier(2)
    results: list = []

    def run():
        barrier.wait(30)
        results.append(answers.run(home, item_id))

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(120)
    assert len(results) == 2
    record = attention._run_record(home, item_id)
    if record is not None:
        pins.run(record)
        pins.record(record["holder"])
        if record.get("session"):
            pins.record(record["session"])
    assert sorted(r.exit for r in results) == [answers.EXIT_OK, answers.EXIT_REFUSED], [r.message for r in results]
    _session_pids(out)
    time.sleep(1.0)
    assert len(list(out.glob("session-*.json"))) == 1
    third = answers.run(home, item_id)
    assert third.exit == answers.EXIT_REFUSED and third.already_open, third.message


def _native_record(home: Path, unit: str, name: str, holder: dict) -> dict:
    return {"unit": unit, "at": attention._iso(attention._now()), "job": name, "holder": holder,
            "session": None, "terminal": "console", "ledger": aw._ledger_key(home),
            "windows_session": aw._windows_session()}


def _assign(job, pid: int) -> None:
    import win32api
    import win32con
    import win32job

    process = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, pid)
    try:
        win32job.AssignProcessToJobObject(job, process)
    finally:
        process.Close()


def _contained_sleeper(job, pins) -> tuple[_Pinned, dict]:
    sleeper = subprocess.Popen([_BASE, "-c", "import time; time.sleep(600)"])
    pinned = pins.child(sleeper.pid)
    _assign(job, sleeper.pid)
    identity = aw._identity_record(sleeper.pid)
    assert identity is not None
    return pinned, identity


@windows
def test_windows_stale_and_foreign_records_never_end_a_job(ledger, tmp_path, pins):
    """A job of the recorded name that holds a process other than the
    recorded holder is never ended (refused, the claim kept); a record whose
    holder predates this boot is a closed terminal. Mutation: end the job by
    name without the membership check -> red (the sleeper dies)."""
    from self_learn import attention_answers as answers

    home, approved = ledger
    item_id = approved["id"]
    unit = attention.run_unit(item_id)
    name = f"Local\\{unit}-{uuid4().hex}"
    job = aw._create_job(name)
    try:
        pinned, _identity = _contained_sleeper(job, pins)
        me = aw._identity_record(os.getpid())
        record = _native_record(home, unit, name, me)
        runs = attention.cache_dir(home) / "attention" / "runs"
        _write_json(runs / f"{item_id}.json", record)
        claims = attention.cache_dir(home) / "attention" / "claims"
        _write_json(claims / f"{item_id}.json", {"session": "sess-x", "at": record["at"], "unit": unit, "job": name})
        assert aw._inspect(record, unit, aw.JOB_OBJECT_QUERY)[0] == "foreign"
        with pytest.raises(answers.AnswerError) as refused:
            answers.stop(home, item_id)
        assert "not the session" in str(refused.value) and pinned.alive()
        assert attention._claim(home, item_id, attention._now()) is not None
        old = {**me, "created": 1}  # 1601: before any boot
        _write_json(runs / f"{item_id}.json", {**record, "holder": old})
        assert answers.stop(home, item_id) == answers.ALREADY_CLOSED_MESSAGE and pinned.alive()
    finally:
        job.Close()  # kill-on-close: the sleeper goes with the test's own job
    _wait_for(lambda: not pinned.alive(), 15, "the test's own job to end its sleeper")


@windows
@pytest.mark.parametrize("field", ["created", "image"])
def test_windows_a_member_whose_saved_identity_is_wrong_is_never_ended(ledger, tmp_path, pins, field):
    """A real process inside the right job, recorded as the holder with its
    creation time (or image) wrong: not the session the page opened, so
    stop refuses and the process lives; the right identity is the control.
    Mutation: drop the image and creation-time comparison (membership by
    process number alone) -> red."""
    from self_learn import attention_answers as answers

    home, approved = ledger
    item_id = approved["id"]
    unit = attention.run_unit(item_id)
    name = f"Local\\{unit}-{uuid4().hex}"
    job = aw._create_job(name)
    try:
        pinned, real = _contained_sleeper(job, pins)
        wrong = {**real, "created": real["created"] + 1} if field == "created" else \
            {**real, "image": real["image"] + ".old"}
        record = _native_record(home, unit, name, wrong)
        runs = attention.cache_dir(home) / "attention" / "runs"
        _write_json(runs / f"{item_id}.json", record)
        _write_json(attention.cache_dir(home) / "attention" / "claims" / f"{item_id}.json",
                    {"session": "sess-x", "at": record["at"], "unit": unit, "job": name})
        assert aw._inspect(record, unit, aw.JOB_OBJECT_QUERY)[0] == "foreign"
        with pytest.raises(answers.AnswerError) as refused:
            answers.stop(home, item_id)
        assert "not the session" in str(refused.value) and pinned.alive()
        assert attention._claim(home, item_id, attention._now()) is not None
        state, handle = aw._inspect({**record, "holder": real}, unit, aw.JOB_OBJECT_QUERY)
        assert state == "open"  # control: the right identity in the same job is the session
        handle.Close()
    finally:
        job.Close()
    _wait_for(lambda: not pinned.alive(), 15, "the test's own job to end its sleeper")


def _claim_from_inside(job, env_job: str, item_id: str, session: str, tmp_path: Path, pins) -> tuple[int, str]:
    """`attention claim` from a process inside *job* whose holder variable
    names *env_job*: a launcher in the job starts the claim after it was
    put there, so the claim (and the venv launcher's child) inherit it."""
    go = tmp_path / f"go-{uuid4().hex}"
    launcher = ("import os, subprocess, sys, time\n"
                "go = sys.argv[1]\n"
                "deadline = time.monotonic() + 60\n"
                "while not os.path.exists(go) and time.monotonic() < deadline: time.sleep(0.02)\n"
                "sys.exit(subprocess.call(sys.argv[2:]))\n")
    env = {**_child_env(), aw.RUN_JOB_ENV: env_job}
    proc = subprocess.Popen([_BASE, "-c", launcher, str(go), sys.executable, "-c", _claim_script(item_id, session)],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    pins.child(proc.pid)
    _assign(job, proc.pid)
    go.write_text("", encoding="utf-8")
    output, _ = proc.communicate(timeout=120)
    return proc.returncode, output


@windows
def test_windows_a_claim_or_stop_from_a_superseded_launch_is_not_honoured(ledger, tmp_path, pins):
    """Two launches of one approval: the run record names the newer job B.
    A claim from inside the older job A is refused; a claim naming job A
    does not let `stop` end the session in B. A claim from inside B is the
    control. Mutations: accept the superseded claim with no unit -> red;
    drop stop's generation check -> red (B's holder dies)."""
    from self_learn import attention_answers as answers

    home, approved = ledger
    item_id = approved["id"]
    unit = attention.run_unit(item_id)
    name_a, name_b = (f"Local\\{unit}-{uuid4().hex}" for _ in range(2))
    job_a, job_b = aw._create_job(name_a), aw._create_job(name_b)
    claims = attention.cache_dir(home) / "attention" / "claims" / f"{item_id}.json"
    try:
        holder_b, identity_b = _contained_sleeper(job_b, pins)
        record = _native_record(home, unit, name_b, identity_b)
        _write_json(attention.cache_dir(home) / "attention" / "runs" / f"{item_id}.json", record)
        code, output = _claim_from_inside(job_a, name_a, item_id, "sess-a", tmp_path, pins)
        assert code == 3 and "does not cover" in output, output
        assert not claims.exists()
        code, output = _claim_from_inside(job_b, name_b, item_id, "sess-b", tmp_path, pins)
        assert code == 0, output
        made = json.loads(claims.read_text(encoding="utf-8"))
        assert made["job"] == name_b and made["unit"] == unit  # control: B's own claim is B's
        _write_json(claims, {**made, "session": "sess-a", "job": name_a})
        with pytest.raises(answers.AnswerError) as refused:
            answers.stop(home, item_id)
        assert "another launch" in str(refused.value) and holder_b.alive()
        assert json.loads(claims.read_text(encoding="utf-8"))["job"] == name_a
    finally:
        job_a.Close()
        job_b.Close()
    _wait_for(lambda: not holder_b.alive(), 15, "the test's own job to end its sleeper")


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
def test_windows_terminal_search_skips_path_folders_that_are_the_working_folders(tmp_path, monkeypatch):
    """A `wt.exe` planted in a PATH folder that is the current folder, a
    junction to it, or the session's requested folder is never taken; the
    same file in another PATH folder is (the control). Mutation: drop the
    working-folder check -> red."""
    import _winapi
    import shutil

    plain, cwd, requested = tmp_path / "plain", tmp_path / "cwd", tmp_path / "requested"
    for folder in (plain, cwd, requested):
        folder.mkdir()
        shutil.copy2(_BASE, folder / "wt.exe")
    junction = tmp_path / "junction"
    _winapi.CreateJunction(str(cwd), str(junction))
    monkeypatch.chdir(cwd)
    for entries in ([cwd], [junction], [requested]):
        monkeypatch.setenv("PATH", os.pathsep.join(str(e) for e in entries))
        assert aw.find_windows_terminal(str(requested)) is None, entries
    monkeypatch.setenv("PATH", os.pathsep.join(str(e) for e in (cwd, junction, requested, plain)))
    assert aw.find_windows_terminal(str(requested)) == str(plain / "wt.exe")
    monkeypatch.setenv("PATH", str(requested))
    assert aw.find_windows_terminal() == str(requested / "wt.exe")  # control: only when it is requested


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

    home, approved = ledger
    asked = []
    monkeypatch.setattr(supervisor, "status", lambda name, *, timeout: asked.append(name) or _status(state))
    monkeypatch.setitem(capabilities.AVAILABLE, "desktop", True)
    assert cli.main(["attention", "--json"]) == 0
    document = json.loads(capsys.readouterr().out)
    assert asked == [supervisor.host_name(home)]
    kinds = [i["kind"] for i in document["items"]]
    assert approved["id"] in [i["id"] for i in document["items"]]
    assert ("broken.host" in kinds) is broken
    assert document["state"] == ("broken" if broken else "needs-you" if document["counts"]["needs_you"] else "idle")


@windows
def test_windows_list_view_and_model_free_forms_against_the_real_scheduler(ledger, monkeypatch, capsys):
    """No task is registered for this scratch ledger: the real supervisor
    says `missing`, the list has no broken item, carries the known approved
    item and never raises, and the model-free forms (seen, packet) run. The
    packet's fix words are the Windows ones."""
    from self_learn import attention_packet, cli
    from self_learn.primitives import capabilities

    home, approved = ledger
    monkeypatch.setitem(capabilities.AVAILABLE, "desktop", True)
    assert aw.host_status(home)[1].state == "missing"
    began = time.monotonic()
    assert cli.main(["attention", "--json"]) == 0
    assert time.monotonic() - began < 30
    document = json.loads(capsys.readouterr().out)
    assert document["error"] is None and approved["id"] in [i["id"] for i in document["items"]]
    assert "broken.host" not in [i["kind"] for i in document["items"]]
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
kernel.CloseHandle.argtypes = [ctypes.c_void_p]
event = kernel.OpenEventW(0x00100000, 0, os.environ.get("SELF_LEARN_SUPERVISOR_STOP_EVENT", ""))
try:
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        if event and kernel.WaitForSingleObject(event, 200) == 0:
            sys.exit(0)
        time.sleep(0.05)
finally:
    if event:
        kernel.CloseHandle(event)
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
        pins.child(int(started[0].name.split("-")[1]))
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
