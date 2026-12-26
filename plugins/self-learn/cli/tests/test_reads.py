"""The host service's read listener (S-207, 02 §3a.10b): the service
gathers, a page asks. Each read is the value its command prints as JSON,
made by the same function; a client that gets no usable answer starts the
command instead.

Each test names the mutation it was checked against.
"""

from __future__ import annotations

import json
import os
import socket
import stat
import threading

import pytest

import _test_platform as requires
from self_learn import attention, cli, reads, serve
from self_learn import reads_wire as wire
from self_learn.ledger_ops import create_record

from support import make_behavior, make_env

#: The real filing call, taken before any test stubs it.
_REAL_RUN_FLUSH = reads._run_flush  # noqa: SLF001


@pytest.fixture
def home(tmp_path, monkeypatch):
    env = make_env(tmp_path)
    create_record(env.ledger, make_behavior(record_id="lrn-aa000001"))
    create_record(env.ledger, make_behavior(record_id="lrn-aa000002"))
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.ledger))
    return env.ledger


@pytest.fixture
def one_put_off(home):
    """A third lesson, put off until far ahead: only `--include-deferred`
    lists it."""
    from self_learn.ledger_ops import find_record_path
    from self_learn.records import Record

    create_record(home, make_behavior(record_id="lrn-aa000003"))
    path = find_record_path(home, "lrn-aa000003")
    record = Record.from_path(path)
    record.set_status("deferred")
    record.set_deferred_until("2099-01-01")
    record.set_deferred_count(1)
    record.write(path)
    return "lrn-aa000003"


@pytest.fixture
def listener(home):
    started = reads.start(home)
    assert started is not None
    yield started
    started.close()


def _printed(capsys, *argv: str):
    capsys.readouterr()
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _request(home, read, args=None, **over):
    return {"v": wire.VERSION, "home": str(home), "read": read, "args": args or {}, **over}


# ------------------------------------------------------------------ the reads


@pytest.mark.parametrize("args, argv", [
    ({}, []),
    ({"include_deferred": True}, ["--include-deferred"]),
    ({"record_id": "lrn-aa000002"}, ["--id", "lrn-aa000002"]),
    ({"include_deferred": True, "surface_fill_id": "lrn-aa000001"},
     ["--include-deferred", "--surface-fill-id", "lrn-aa000001"]),
    ({"surface_fill": True}, ["--surface-fill"]),
])
def test_the_list_read_is_what_the_command_prints(home, capsys, args, argv):
    """Mutations: drop an option on the way to `list_json` -> that case
    red; answer with the unfiltered list -> the `--id` case red."""
    code, out, _err = _printed(capsys, "list", "--json", *argv)
    assert code == 0
    printed = json.loads(out)
    assert [i["id"] for i in json.loads(_printed(capsys, "list", "--json")[1])] == [
        "lrn-aa000001", "lrn-aa000002"]  # control: both lessons are listed
    assert reads.answer(home, _request(home, "list", args)) == {"v": 1, "ok": True, "data": printed}


def test_a_lesson_put_off_is_listed_only_when_asked_for(home, one_put_off, capsys):
    """The option reaches the reader. Mutation: drop `include_deferred` in
    `_read_list` -> red."""
    plain = reads.answer(home, _request(home, "list"))["data"]
    with_put_off = reads.answer(home, _request(home, "list", {"include_deferred": True}))["data"]
    assert one_put_off not in [i["id"] for i in plain]  # control: it really is put off
    assert one_put_off in [i["id"] for i in with_put_off]
    assert with_put_off == json.loads(_printed(capsys, "list", "--json", "--include-deferred")[1])


def test_the_attention_read_is_the_reader_s_document(home, monkeypatch):
    """A tuple in the document arrives as a list, as the command's JSON
    would parse. Mutation: answer with the reader's own objects -> red."""
    doc = {"state": "ok", "counts": {"new": 1}, "items": [{"id": "att-1", "refs": ("a", "b")}]}
    monkeypatch.setattr(attention, "read", lambda h: doc)
    got = reads.answer(home, _request(home, "attention"))
    assert got == {"v": 1, "ok": True,
                   "data": {"state": "ok", "counts": {"new": 1}, "items": [{"id": "att-1", "refs": ["a", "b"]}]}}


def test_a_ledger_folder_that_is_gone_refuses_in_the_command_s_words(tmp_path, monkeypatch, capsys):
    """Never an empty list for a ledger nobody can see. Mutation: skip
    `_gate` -> red."""
    gone = tmp_path / "no-ledger-here"
    monkeypatch.setenv("SELF_LEARN_HOME", str(gone))
    code, _out, err = _printed(capsys, "list", "--json")
    assert code != 0
    got = reads.answer(gone, _request(gone, "list"))
    assert got == {"v": 1, "ok": False, "kind": "no-home", "error": err.strip()}


@pytest.mark.parametrize("request_, kind", [
    ("not an object", "bad-request"),
    ({"v": 2, "home": "HOME", "read": "list", "args": {}}, "bad-request"),
    ({"v": 1, "home": "HOME", "read": "list", "args": []}, "bad-request"),
    ({"v": 1, "home": "HOME", "read": "list", "args": {"include_deferred": "yes"}}, "bad-request"),
    ({"v": 1, "home": "HOME", "read": "list", "args": {"record_id": 7}}, "bad-request"),
    ({"v": 1, "home": "HOME", "read": "list", "args": {"brand_new_flag": True}}, "bad-request"),
    ({"v": 1, "home": "HOME", "read": "attention", "args": {"x": 1}}, "bad-request"),
    ({"v": 1, "home": "HOME", "read": "not-a-read", "args": {}}, "unknown-read"),
    ({"v": 1, "home": "HOME", "read": "packet", "args": {}}, "bad-request"),
    ({"v": 1, "home": "HOME", "read": "status", "args": {"fast": 1}}, "bad-request"),
    ({"v": 1, "home": "HOME", "read": "report", "args": {"flush": True}}, "bad-request"),
    ({"v": 1, "home": "ELSEWHERE", "read": "list", "args": {}}, "wrong-home"),
])
def test_a_request_it_cannot_serve_says_which_kind(home, tmp_path, request_, kind):
    """Each of these kinds sends the client to the command. Mutations:
    serve whatever ledger is asked for -> `wrong-home` red; ignore unknown
    arguments -> `brand_new_flag` red."""
    if isinstance(request_, dict):
        request_ = dict(request_, home={"HOME": str(home), "ELSEWHERE": str(tmp_path / "other")}[request_["home"]])
    got = reads.answer(home, request_)
    assert got["ok"] is False and got["kind"] == kind and got["error"]


def test_a_read_that_raises_is_that_request_s_failure(home, monkeypatch):
    """Mutation: let the exception out of `answer` -> red."""
    def boom(_home, **_kw):
        raise OSError("disk went away")

    monkeypatch.setattr(cli, "list_json", boom)
    got = reads.answer(home, _request(home, "list"))
    assert got == {"v": 1, "ok": False, "kind": "failed",
                   "error": "the read failed: OSError: disk went away"}


def test_only_reads_are_offered():
    """The listener answers what the pages show and nothing that changes
    the ledger. Adding a read is a deliberate edit of this list."""
    assert sorted(reads.READS) == [
        "attention", "bucket", "buckets", "case-reason", "config", "decisions", "health-detail",
        "host-add-info", "host-state", "inbox-item", "job-days", "lessons", "library", "list", "locate",
        "mine-status", "nightly-run", "nightly-week", "packet", "record", "report", "rule-use", "status",
        "summary-state", "user-discussion", "user-findings", "user-model", "weekly-archive", "weekly-report",
    ]


# --------------------------------------------------------------- the listener


@requires.unix_socket
def test_asking_over_the_socket_gets_what_the_command_prints(home, listener, capsys):
    """The whole way: a socket only this user can open, under this
    ledger's cache folder. Mutation: leave the socket at the default mode
    -> the mode assertion is red."""
    assert listener.path == wire.socket_path(home)
    mode = stat.S_IMODE(os.stat(listener.path).st_mode)
    assert stat.S_ISSOCK(os.stat(listener.path).st_mode) and mode == 0o600
    printed = json.loads(_printed(capsys, "list", "--json", "--include-deferred")[1])
    got = wire.ask(home, "list", {"include_deferred": True})
    assert got == wire.Answer(data=printed, error=None)
    assert len(printed) == 2  # control: something was listed
    document = wire.ask(home, "attention")
    assert document is not None and document.error is None
    assert document.data == json.loads(json.dumps(attention.read(home))) | {
        "generated_at": document.data["generated_at"]}


@requires.unix_socket
def test_the_kinds_that_mean_ask_the_command_come_back_as_no_answer(home, listener, tmp_path):
    """Mutation: turn any refusal into an error for the page -> red."""
    assert wire.ask(home, "not-a-read") is None  # a read this listener does not know
    assert wire.ask(home, "list", {"brand_new_flag": True}) is None


@requires.unix_socket
def test_a_failed_read_comes_back_as_its_error(home, listener, monkeypatch):
    """A read that failed here would fail in a command too: it is the
    answer, not a reason to start the same work again. Mutation: treat
    `failed` as no answer -> red."""
    monkeypatch.setattr(cli, "list_json", lambda *_a, **_k: (_ for _ in ()).throw(ValueError("bad lesson")))
    assert wire.ask(home, "list") == wire.Answer(error="the read failed: ValueError: bad lesson")


def test_nobody_listening_is_no_answer(home):
    """Mutation: raise, or wait, when nothing is there -> red."""
    assert not wire.socket_path(home).exists()
    assert wire.ask(home, "list") is None
    wire.socket_path(home).parent.mkdir(parents=True, exist_ok=True)
    wire.socket_path(home).write_text("left behind, not a socket")
    assert wire.ask(home, "list") is None


@requires.unix_socket
def test_closing_removes_the_socket_and_a_stale_one_is_replaced(home):
    """A socket left by a process that died is taken over; one somebody
    still answers on is left alone. Mutations: never unlink at close ->
    red; unlink a live listener's socket -> the second `start` is not
    None."""
    first = reads.start(home)
    assert first is not None and first.path.exists()
    assert reads.start(home) is None  # the first still listens
    assert wire.ask(home, "list") is not None  # ... and was not disturbed
    first.close()
    assert not first.path.exists()

    left = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    with wire.address(wire.socket_path(home)) as where:
        left.bind(where)
    left.close()  # bound, never listening: what a dead process leaves
    assert wire.socket_path(home).exists()
    second = reads.start(home)
    try:
        assert second is not None and wire.ask(home, "list") is not None
    finally:
        if second is not None:
            second.close()


def test_the_setting_off_means_no_listener(home, monkeypatch):
    """Mutation: ignore `serve.reads` -> red."""
    monkeypatch.setenv("SELF_LEARN_SERVE_READS", "0")
    assert reads.start(home) is None
    assert not wire.socket_path(home).exists()


@requires.unix_socket
def test_more_requests_than_turns_are_told_to_ask_the_command(home, listener, monkeypatch):
    """A few reads at a time: the rest are sent to the command instead of
    piling up inside the service. Mutation: drop the turn limit -> red."""
    monkeypatch.setattr(reads, "_TURN_WAIT_SECS", 0.05)
    entered, release = threading.Semaphore(0), threading.Event()

    def slow(_home, **_kw):
        entered.release()
        release.wait(10)
        return []

    monkeypatch.setattr(cli, "list_json", slow)
    results: list = []
    threads = [threading.Thread(target=lambda: results.append(wire.ask(home, "list")))
               for _ in range(reads.MAX_AT_ONCE)]
    for thread in threads:
        thread.start()
    for _ in threads:
        assert entered.acquire(timeout=10)
    try:
        assert wire.ask(home, "list") is None  # no turn left
    finally:
        release.set()
        for thread in threads:
            thread.join(10)
    assert results == [wire.Answer(data=[])] * reads.MAX_AT_ONCE


@requires.unix_socket
def test_the_service_listens_while_it_runs_and_stops_when_it_stops(home, tmp_path, monkeypatch):
    """`run_forever` starts the listener and closes it on the way out.
    Mutations: never start it -> red; never close it -> the socket is
    still there."""
    seen: list = []
    real = serve._run_tick  # noqa: SLF001

    def tick(*args, **kw):
        seen.append(wire.ask(home, "list"))
        return real(*args, **kw)

    monkeypatch.setattr(serve, "_run_tick", tick)
    assert serve.run_forever(home, cache_dir=tmp_path / "serve-cache", tick_secs=0.01, max_ticks=1) == 0
    assert len(seen) == 1 and seen[0] is not None and len(seen[0].data) == 2
    assert not wire.socket_path(home).exists()


# ------------------------------------------- status, report, mining, settings


@pytest.fixture(autouse=True)
def _no_filing_carried_over(monkeypatch):
    """Each test starts with no filing remembered and files nothing for
    real unless it says so."""
    monkeypatch.setattr(reads, "_usage_last_started", {})
    monkeypatch.setattr(reads, "_run_flush", lambda home: None)
    monkeypatch.setattr(reads, "_stale_state", {"at": None, "stale": False, "loaded": None, "seen": None})
    yield
    assert reads.settle_filing(10.0)  # no filing thread outlives its test


def _settled(value):
    """*value* without the fields that name the instant it was made."""
    if isinstance(value, dict):
        return {k: _settled(v) for k, v in value.items() if k not in ("generated_at", "generated")}
    if isinstance(value, list):
        return [_settled(v) for v in value]
    return value


@pytest.mark.parametrize("read, args, argv", [
    ("status", {}, ["status", "--json"]),
    ("status", {"fast": True}, ["status", "--json", "--fast"]),
    ("report", {}, ["report", "--json", "--no-flush"]),
    ("mine-status", {}, ["mine", "status", "--json"]),
    ("config", {}, ["config", "get", "--json"]),
])
def test_each_read_is_what_its_command_prints(home, capsys, read, args, argv):
    """Mutations: answer `status` with the fast payload -> red; let the
    report read flush -> `flush_state` differs, red; drop a key from any
    payload -> red."""
    code, out, _err = _printed(capsys, *argv)
    assert code == 0
    printed = json.loads(out)
    assert printed  # control: the command printed something
    got = reads.answer(home, _request(home, read, args))
    assert got["ok"] is True, got
    assert _settled(got["data"]) == _settled(printed)


def test_the_service_says_that_it_speaks_of_its_own_calls(home, listener, capsys):
    """S-290: it is asked over the socket, as the settings page asks it. A command speaks of no service."""
    def pays(rows):
        return next(row["now"] for row in rows if row["name"] == "provider.name")
    answer = wire.ask(home, "config", timeout=30)
    assert answer is not None and pays(answer.data).startswith("Calls made by the background service use your Claude plan")
    code, out, _err = _printed(capsys, "config", "get", "--json")
    assert code == 0 and pays(json.loads(out)).startswith("Self-learn's calls to Claude use your Claude plan")


def test_the_report_read_never_files_by_itself(home, capsys):
    """It is the read-only form: the spool and the ledger are as they
    were. Mutation: gather with a flush -> red."""
    from self_learn import telemetry

    telemetry.spool_event("offer-made")
    spooled = {p.name: p.read_text() for p in telemetry.spool_dir().glob("*.jsonl")}
    got = reads.answer(home, _request(home, "report"))
    assert got["data"]["telemetry_filing"]["waiting"] == 1
    assert got["data"]["telemetry_filing"]["flush_state"] == "not-attempted"
    assert {p.name: p.read_text() for p in telemetry.spool_dir().glob("*.jsonl")} == spooled


@pytest.mark.parametrize("read, args", [("status", {}), ("status", {"fast": True}), ("report", {}),
                                        ("mine-status", {}), ("config", {})])
def test_a_read_that_uses_this_process_s_own_cache_refuses_another_ledger(
    home, tmp_path, monkeypatch, read, args
):
    """The worker's and the miner's journals are found through the
    environment: when it names another ledger than the one served, the
    command answers instead. Mutation: drop `_own_ledger` -> red."""
    monkeypatch.setenv("SELF_LEARN_HOME", str(tmp_path / "another-ledger"))
    got = reads.answer(home, _request(home, read, args))
    assert got["ok"] is False and got["kind"] == "wrong-home"


def test_fast_status_on_a_folder_nobody_can_use_is_the_command_s_error(tmp_path, monkeypatch, capsys):
    """Mutation: answer with the payload anyway -> red."""
    gone = tmp_path / "no-ledger-here"
    monkeypatch.setenv("SELF_LEARN_HOME", str(gone))
    code, _out, err = _printed(capsys, "status", "--json", "--fast")
    assert code != 0
    got = reads.answer(gone, _request(gone, "status", {"fast": True}))
    assert got == {"v": 1, "ok": False, "kind": "no-home", "error": err.strip()}


# ----------------------------------------------------------- filing usage


def _wait_for(predicate, secs=10.0):
    import time

    end = time.monotonic() + secs
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_reading_the_report_files_what_waits_once_in_ten_minutes(home, monkeypatch):
    """Events wait and someone reads the report: one filing is started,
    after the answer, and no second one for ten minutes however often the
    report is read. Mutations: drop the interval -> two filings; never
    start -> none."""
    from self_learn import telemetry

    filed: list = []
    clock = [1000.0]
    monkeypatch.setattr(reads, "_run_flush", lambda h: filed.append(h))
    monkeypatch.setattr(reads, "_usage_clock", lambda: clock[0])
    telemetry.spool_event("offer-made")
    assert reads.answer(home, _request(home, "report"))["ok"] is True
    assert _wait_for(lambda: filed == [home])
    clock[0] += reads.USAGE_FILING_EVERY_SECS - 1
    reads.answer(home, _request(home, "report"))
    assert not _wait_for(lambda: len(filed) > 1, 0.3)
    clock[0] += 2
    reads.answer(home, _request(home, "report"))
    assert _wait_for(lambda: filed == [home, home])


def test_nothing_waiting_files_nothing_and_no_other_read_files(home, monkeypatch):
    """Mutation: file on every report read -> red."""
    from self_learn import telemetry

    filed: list = []
    monkeypatch.setattr(reads, "_run_flush", lambda h: filed.append(h))
    reads.answer(home, _request(home, "report"))
    telemetry.spool_event("offer-made")
    for read in ("status", "list", "attention", "config", "mine-status"):
        assert reads.answer(home, _request(home, read))["ok"] is True
    assert not _wait_for(lambda: filed, 0.3)


def test_a_filing_that_fails_is_said_once_and_harms_nothing(home, monkeypatch, capsys):
    """Mutations: let a failing flush raise out of its thread -> the lock
    stays held, red; say nothing, or say it twice -> red."""
    from self_learn import telemetry

    def refuse(_home):
        return "exit 4: self-learn: telemetry flush refused"

    monkeypatch.setattr(reads, "_run_flush", refuse)
    telemetry.spool_event("offer-made")
    capsys.readouterr()
    assert reads.answer(home, _request(home, "report"))["ok"] is True
    assert reads.settle_filing(10.0)
    assert not reads._USAGE_FILING_LOCK.locked()  # noqa: SLF001
    said = capsys.readouterr().err
    assert said.count("usage events were not filed") == 1
    assert "exit 4: self-learn: telemetry flush refused" in said


def test_the_filing_is_a_real_telemetry_flush(home):
    """The command itself, once: the spool is emptied into the ledger.
    Mutation: run any other command -> red."""
    from self_learn import telemetry

    telemetry.spool_event("offer-made")
    assert telemetry.filing_state(home)["waiting"] == 1
    assert _REAL_RUN_FLUSH(home) is None
    state = telemetry.filing_state(home)
    assert state["waiting"] == 0 and state["filed_at"] is not None


def test_a_filing_that_hangs_is_stopped_with_what_it_started(home, monkeypatch, tmp_path):
    """The flush runs in a process group of its own, so stopping it stops
    a push under it. Mutation: stop only the command itself -> the
    grandchild's file appears, red."""
    import sys
    import time

    started, mark = tmp_path / "grandchild-started", tmp_path / "grandchild-finished"
    late = tmp_path / "late.py"
    late.write_text("import sys, time\nopen(sys.argv[1], 'w').close()\ntime.sleep(1.5)\n"
                    "open(sys.argv[2], 'w').close()\n")
    hang = tmp_path / "hang.py"
    hang.write_text(
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, sys.argv[1], sys.argv[2], sys.argv[3]])\n"
        "time.sleep(60)\n"
    )
    monkeypatch.setattr(reads, "_flush_argv",
                        lambda: [sys.executable, str(hang), str(late), str(started), str(mark)])
    monkeypatch.setattr(reads, "_USAGE_FILING_TIMEOUT_SECS", 1.0)
    assert _REAL_RUN_FLUSH(home) == "stopped after 1s"
    assert started.exists()  # control: the grandchild was running when the flush was stopped
    time.sleep(2.0)
    assert not mark.exists()


def test_a_filing_in_flight_is_waited_for(home, monkeypatch):
    """Before the service stops or replaces itself it lets a filing
    finish. Mutation: make `settle_filing` return at once -> red."""
    from self_learn import telemetry

    go = threading.Event()
    monkeypatch.setattr(reads, "_run_flush", lambda h: go.wait(10) and None)
    telemetry.spool_event("offer-made")
    reads.answer(home, _request(home, "report"))
    assert reads.settle_filing(0.1) is False
    go.set()
    assert reads.settle_filing(10.0) is True


# ------------------------------------------- old code, and the service's own state


def _look_again(monkeypatch):
    state = dict(reads._stale_state)  # noqa: SLF001
    state["at"] = None
    monkeypatch.setattr(reads, "_stale_state", state)


@requires.unix_socket
def test_a_service_still_on_old_code_sends_the_asker_to_the_command(home, listener, monkeypatch, capsys):
    """After a landing the service runs its old code until it restarts
    between jobs; until then every request is refused and the client
    starts the command, which runs the new code. It says so once.
    Mutations: never look at the code on disk -> red; answer anyway ->
    red; say nothing -> red."""
    assert wire.ask(home, "list") is not None  # control: it answers while the code is the same
    capsys.readouterr()
    monkeypatch.setattr(reads, "_files_now", lambda: "files-moved")
    monkeypatch.setattr(reads, "_code_now", lambda: "another-content")
    _look_again(monkeypatch)
    assert wire.ask(home, "list") is None
    _look_again(monkeypatch)
    assert wire.ask(home, "list") is None
    assert capsys.readouterr().err.count("the self-learn code on disk has changed") == 1


@requires.unix_socket
def test_a_file_only_touched_is_the_same_code(home, listener, monkeypatch):
    """A touch, a checkout that rewrites the same bytes, an edit taken
    back: the content is what was loaded, the service will never restart
    over it, and the listener keeps answering. Mutation: judge by size and
    time -> red."""
    monkeypatch.setattr(reads, "_files_now", lambda: "files-moved-but-same-content")
    _look_again(monkeypatch)
    assert reads.code_is_stale() is False
    assert wire.ask(home, "list") is not None


@requires.unix_socket
def test_code_put_back_is_the_running_code_again(home, listener, monkeypatch, capsys):
    """Mutation: once stale, stale for good -> red."""
    loaded = reads._stale_state["loaded"]  # noqa: SLF001
    assert loaded  # control: the listener took a fingerprint when it started
    monkeypatch.setattr(reads, "_files_now", lambda: "moved-1")
    monkeypatch.setattr(reads, "_code_now", lambda: "another-content")
    _look_again(monkeypatch)
    assert wire.ask(home, "list") is None
    monkeypatch.setattr(reads, "_files_now", lambda: "moved-2")
    monkeypatch.setattr(reads, "_code_now", lambda: loaded)
    _look_again(monkeypatch)
    assert wire.ask(home, "list") is not None
    assert "is the running code again" in capsys.readouterr().err


@requires.unix_socket
def test_a_listener_that_never_took_a_fingerprint_answers_nothing(home, listener, monkeypatch):
    """What is on disk later is not adopted as the running code: an edit
    saved in between would be answered for by old code. Mutation: take the
    fingerprint at the first look instead -> red."""
    state = dict(reads._stale_state, at=None, loaded=None, seen=None, stale=True)  # noqa: SLF001
    monkeypatch.setattr(reads, "_stale_state", state)
    assert reads.code_is_stale() is True
    assert wire.ask(home, "list") is None
    assert state["loaded"] is None


@requires.unix_socket
def test_code_that_cannot_be_fingerprinted_answers_nothing(home, listener, monkeypatch):
    """Mutation: treat an unknown fingerprint as unchanged -> red."""
    monkeypatch.setattr(reads, "_files_now", lambda: "")
    monkeypatch.setattr(reads, "_code_now", lambda: None)
    _look_again(monkeypatch)
    assert wire.ask(home, "list") is None


@requires.unix_socket
def test_the_content_is_read_only_when_the_files_moved(home, listener, monkeypatch):
    """Mutations: read every source file on every request -> red; or on
    every two-second look when nothing moved -> red."""
    reads_of_content: list = []
    loaded = reads._stale_state["loaded"]  # noqa: SLF001
    monkeypatch.setattr(reads, "_files_now", lambda: "steady")
    monkeypatch.setattr(reads, "_code_now", lambda: reads_of_content.append(1) or loaded)
    _look_again(monkeypatch)
    for _ in range(50):
        assert reads.code_is_stale() is False
    assert len(reads_of_content) == 1
    _look_again(monkeypatch)
    assert reads.code_is_stale() is False
    assert len(reads_of_content) == 1  # nothing moved: the content was not read again


@requires.unix_socket
def test_a_request_thread_that_cannot_start_does_not_end_the_listener(home, listener, monkeypatch):
    """Mutation: let the accepting thread die on it -> the second ask
    waits out its time and fails, red."""
    real_thread = reads.threading.Thread
    fail = [True]

    class Scarce(real_thread):
        def start(self):
            if self.name == "self-learn-read" and fail[0]:
                fail[0] = False
                raise RuntimeError("can't start new thread")
            return super().start()

    monkeypatch.setattr(reads.threading, "Thread", Scarce)
    assert wire.ask(home, "list", timeout=3.0) is None
    after = wire.ask(home, "list", timeout=3.0)
    assert after is not None and after.error is None and len(after.data) == 2


def test_the_settings_read_leaves_out_what_the_service_set_on_itself(home):
    """While a job runs the service holds `worker.autokick` off on itself.
    The Settings page must not show that as something a person set in a
    terminal. Mutations: drop `without_own_overrides` in `_read_config` ->
    red; make it skip an override that was already in the environment ->
    the second half red."""
    def row(rows, name="worker.autokick"):
        return next(r for r in rows if r["name"] == name)

    before = row(reads.answer(home, _request(home, "config"))["data"])
    with serve._worker_autokick_disabled():  # noqa: SLF001
        held = row(cli.config_rows(home))
        assert held["source"].startswith("override:") and held["warn"]  # control: the span is open
        assert row(reads.answer(home, _request(home, "config"))["data"]) == before
    assert before["warn"] is None and not before["source"].startswith("override:")


def test_an_override_somebody_set_is_still_shown(home, monkeypatch):
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_WORKER_AUTOKICK", "0")
    with serve._worker_autokick_disabled():  # noqa: SLF001
        rows = reads.answer(home, _request(home, "config"))["data"]
    shown = next(r for r in rows if r["name"] == "worker.autokick")
    assert shown["source"].startswith("override:") and shown["warn"]


# ------------------------------------------------------- making the socket


@requires.unix_socket
def test_closing_is_immediate(home):
    """Mutation: wait for a poll interval at close -> red."""
    import time

    started = reads.start(home)
    assert started is not None
    began = time.monotonic()
    started.close()
    assert time.monotonic() - began < 1.0
    assert not started.path.exists()
    started.close()  # a second close is harmless


@requires.unix_socket
def test_a_socket_that_cannot_be_made_private_leaves_nothing_behind(home, monkeypatch, capsys):
    """Mutation: bind on the real name first, or keep the socket when the
    mode cannot be set -> red (a file is left, or something accepts)."""
    def refuse(*_a, **_k):
        raise PermissionError("cannot set the mode")

    monkeypatch.setattr(reads.os, "chmod", refuse)
    assert reads.start(home) is None
    assert "not answering reads: PermissionError" in capsys.readouterr().err
    folder = wire.socket_path(home).parent
    assert [p.name for p in folder.iterdir() if "reads.sock" in p.name] == []
    assert wire.ask(home, "list") is None


@requires.unix_socket
def test_starting_does_not_touch_the_process_s_file_mode_mask(home):
    """Mutation: change the umask around the bind -> red."""
    mask = os.umask(0o022)
    try:
        seen: list[int] = []
        real_bind = socket.socket.bind

        class Watching(socket.socket):
            def bind(self, where):
                now = os.umask(0o022)
                seen.append(now)
                os.umask(now)
                return real_bind(self, where)

        original = reads.socket.socket
        reads.socket.socket = Watching
        try:
            started = reads.start(home)
        finally:
            reads.socket.socket = original
        assert started is not None and seen == [0o022]
        started.close()
    finally:
        os.umask(mask)


@requires.unix_socket
def test_start_rebuilds_only_a_cold_enabled_index(enable_sender_rebuild, home, monkeypatch):
    from self_learn import provenance

    calls = []
    monkeypatch.setattr(reads, "_run_warm", lambda where, cancel: calls.append(where))
    for state in ("current", "stale", "disk-off", "listener-off", "cold"):
        with monkeypatch.context() as m:
            m.setattr(provenance, "saved_index_usable", lambda: state == "current")
            m.setattr(reads, "code_is_stale", lambda: state == "stale")
            m.setenv("SELF_LEARN_PROVENANCE_DISK_CACHE", "0" if state == "disk-off" else "1")
            m.setenv("SELF_LEARN_SERVE_READS", "0" if state == "listener-off" else "1")
            listener = reads.start(home)
            if state == "listener-off":
                assert listener is None
            else:
                assert listener is not None
                listener.close()
            assert calls == ([home] if state == "cold" else [])


@requires.unix_socket
def test_reexec_waits_for_running_rebuild_and_excludes_another(enable_sender_rebuild, home, tmp_path, monkeypatch):
    from self_learn import provenance

    entered, release, replaced = threading.Event(), threading.Event(), threading.Event()
    calls = []

    def rebuild(where, cancel):
        calls.append(where)
        entered.set()
        release.wait(10)

    monkeypatch.setattr(provenance, "saved_index_usable", lambda: False)
    monkeypatch.setattr(reads, "_run_warm", rebuild)
    listener = reads.start(home)
    assert listener is not None and entered.wait(2)
    # Outside the interval, the in-flight guard is the only thing preventing another child.
    monkeypatch.setattr(reads, "_warm_last_started", {})
    monkeypatch.setattr(serve, "_new_code_imports", lambda: (True, ""))
    monkeypatch.setattr(serve, "_reexec", lambda *args: replaced.set())
    watch = serve._CodeWatch("old", 1.0)
    restart = threading.Thread(target=serve._attempt_reexec, args=(home, tmp_path, watch),
                               kwargs=dict(pid=1, tick_secs=60, current="new", env_now=None, moment=1.0))
    try:
        listener.warm_if_due()
        restart.start()
        assert _wait_for(lambda: reads._warm_lock.locked() or replaced.is_set())
        assert not replaced.is_set()
        assert calls == [home]
    finally:
        release.set()
        if restart.ident is not None:
            restart.join(10)
        listener.close()
    assert replaced.is_set() and calls == [home]


def _cold_listener_calls(tmp_path, monkeypatch):
    import subprocess

    from self_learn import provenance
    from self_learn.primitives import procs

    home = tmp_path / "listener-home"
    home.mkdir()
    calls = []

    def capture(argv, *, env, **kwargs):
        calls.append((argv, env))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(procs, "run_bounded", capture)
    assert not provenance._disk_path().exists()
    listener = reads.start(home)
    assert listener is not None
    listener.close()
    return calls


@requires.unix_socket
def test_cold_listener_skips_rebuild_by_default(tmp_path, monkeypatch):
    commands = [argv for argv, _env in _cold_listener_calls(tmp_path, monkeypatch)]
    assert commands == []


@requires.unix_socket
def test_cold_listener_passes_only_scratch_sender_roots(enable_sender_rebuild, tmp_path, monkeypatch):
    import subprocess
    import sys
    from pathlib import Path

    [(argv, env)] = _cold_listener_calls(tmp_path, monkeypatch)
    assert argv == [sys.executable, "-m", "self_learn.cli", "provenance", "warm", "--json"]
    assert Path(env["SELF_LEARN_HOME"]) == tmp_path / "listener-home"
    # Resolve with the child's interpreter, environment and ledger. This
    # lists path names only, even when a broken redirect points at real data.
    probe = subprocess.run([argv[0], "-c",
        "import json; from self_learn import provenance, refs; "
        "print(json.dumps(list(map(str, provenance.sender_dirs(refs.transcript_roots())))))"],
        env=env, capture_output=True, check=True, timeout=10)
    stores = json.loads(probe.stdout)
    assert stores and all(Path(store).resolve().is_relative_to(tmp_path.resolve()) for store in stores), stores
    assert env.get("SELF_LEARN_TRANSCRIPT_ROOTS") == str(tmp_path / "transcripts")


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="uses procfs to observe the group")
def test_close_reaps_running_rebuild_and_stops_its_descendant(enable_sender_rebuild, home, tmp_path, monkeypatch):
    import subprocess
    import sys
    import time
    from pathlib import Path
    from self_learn.primitives import procs

    ready = tmp_path / "group.json"
    grandchild = (
        "import json, os, sys, time; from pathlib import Path; "
        "Path(sys.argv[1]).write_text(json.dumps([os.getppid(), os.getpid(), os.getpgrp()])); "
        "time.sleep(15)"
    )
    parent = (
        "import subprocess, sys; "
        "p = subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]]); p.wait()"
    )
    run = procs.run_bounded

    def substitute(argv, **kwargs):
        assert argv[-3:] == ["provenance", "warm", "--json"]
        try:
            return run([sys.executable, "-c", parent, grandchild, str(ready)], **kwargs)
        finally:
            time.sleep(0.15)  # the group can be gone before its supervising thread returns

    def running(pid):
        try:
            return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] not in ("Z", "X")
        except FileNotFoundError:
            return False

    monkeypatch.setattr(procs, "run_bounded", substitute)
    monkeypatch.setattr(reads, "_WARM_CLOSE_GRACE_SECS", 0.2)
    monkeypatch.setattr(reads, "_WARM_TIMEOUT_SECS", 6.0)
    listener = reads.start(home)
    assert listener is not None
    try:
        assert _wait_for(lambda: ready.exists() and ready.stat().st_size)
        leader, descendant, group = json.loads(ready.read_text())
        assert group == leader and os.getpgid(descendant) == leader
        assert running(leader) and running(descendant)
        thread = listener._rebuild
        assert thread is not None and thread.is_alive()
        started = time.monotonic()
    finally:
        listener.close()
    assert 0.2 <= time.monotonic() - started < 4.0
    assert not thread.is_alive()
    assert not Path(f"/proc/{leader}").exists(), "the worker must reap its direct child"
    assert not running(descendant)
