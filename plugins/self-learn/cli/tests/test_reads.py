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
    ({"v": 1, "home": "HOME", "read": "report", "args": {}}, "unknown-read"),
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
    assert sorted(reads.READS) == ["attention", "list"]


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
    assert wire.ask(home, "report") is None  # a read this listener does not know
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
