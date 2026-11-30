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

from self_learn import attention, cli, reads, serve
from self_learn import reads_wire as wire
from self_learn.ledger_ops import create_record

from support import make_behavior, make_env


@pytest.fixture
def home(tmp_path, monkeypatch):
    env = make_env(tmp_path)
    create_record(env.ledger, make_behavior(record_id="lrn-aa000001"))
    create_record(env.ledger, make_behavior(record_id="lrn-aa000002"))
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.ledger))
    return env.ledger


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
    ({"v": 1, "home": "HOME", "read": "packet", "args": {}}, "unknown-read"),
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
    assert sorted(reads.READS) == ["attention", "bucket", "buckets", "config", "lessons", "list",
                                   "locate", "mine-status", "record", "report", "status"]


# --------------------------------------------------------------- the listener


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


def test_the_kinds_that_mean_ask_the_command_come_back_as_no_answer(home, listener, tmp_path):
    """Mutation: turn any refusal into an error for the page -> red."""
    assert wire.ask(home, "packet") is None  # a read this listener does not know
    assert wire.ask(home, "list", {"brand_new_flag": True}) is None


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


@pytest.mark.parametrize("read, args", [("status", {}), ("report", {}), ("mine-status", {}), ("config", {})])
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
    """Mutation: let a failing flush raise out of its thread, or say
    nothing -> red."""
    from self_learn import telemetry

    def refuse(_home):
        return "exit 4: self-learn: telemetry flush refused"

    monkeypatch.setattr(reads, "_run_flush", refuse)
    telemetry.spool_event("offer-made")
    capsys.readouterr()
    assert reads.answer(home, _request(home, "report"))["ok"] is True
    assert _wait_for(lambda: not reads._USAGE_FILING_LOCK.locked() and "not filed" in capsys.readouterr().err)  # noqa: SLF001


def test_the_filing_is_a_real_telemetry_flush(home, monkeypatch):
    """The command itself, once: the spool is emptied into the ledger.
    Mutation: run any other command -> red."""
    import importlib

    from self_learn import telemetry

    monkeypatch.undo()
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    real = importlib.reload(importlib.import_module("self_learn.reads"))._run_flush  # noqa: SLF001
    telemetry.spool_event("offer-made")
    assert telemetry.filing_state(home)["waiting"] == 1
    assert real(home) is None
    state = telemetry.filing_state(home)
    assert state["waiting"] == 0 and state["filed_at"] is not None
