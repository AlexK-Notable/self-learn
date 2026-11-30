"""The web UI asks the host service for what it shows (S-207,
docs/ui-data-flow.md): `ledger.attention` and `ledger.list_items` ask the
service's read listener (`self_learn.reads`) and start `self-learn` only
when it gives no usable answer. This server holds no reader of its own.
An inbox item's packet (`ledger.attention_packet`) is always the command.

Each test names the mutation it was checked against.
"""

from __future__ import annotations

import os

import pytest

from self_learn import reads
from self_learn import reads_wire as wire
from self_learn_ui import ledger
from support import make_behavior, make_env, seed_record


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """A ledger with two waiting lessons, in the service's own
    configuration: no CLI override (the suite's conftest pins one for
    every other test, so no other test ever asks a listener)."""
    sb = make_env(tmp_path, skills=("s",))
    seed_record(sb.ledger, make_behavior(record_id="lrn-aa000001", scope="skill:s"))
    seed_record(sb.ledger, make_behavior(record_id="lrn-aa000002", scope="skill:s"))
    sb.child_env = dict(os.environ, **sb.env)
    monkeypatch.setenv("SELF_LEARN_HOME", str(sb.ledger))
    monkeypatch.delenv("SELF_LEARN_UI_CLI_BIN", raising=False)
    return sb


class _Wire:
    """Stands in for the listener: records what was asked, answers from a
    script (``None``: nobody listening)."""

    def __init__(self, monkeypatch, answer):
        self.asked: list[tuple] = []
        self.answer = answer
        monkeypatch.setattr(wire, "ask", self._ask)

    def _ask(self, home, read, args=None, *, timeout):
        self.asked.append((home, read, args))
        return self.answer


@pytest.fixture
def children(monkeypatch):
    """Every command this server starts for a read."""
    calls: list[list[str]] = []
    real_json, real_cli = ledger._invoke_json, ledger._run_cli  # noqa: SLF001

    def invoke(args, **kw):
        calls.append(list(args))
        return real_json(args, **kw)

    def run_cli(args, **kw):
        calls.append(list(args))
        return real_cli(args, **kw)

    monkeypatch.setattr(ledger, "_invoke_json", invoke)
    monkeypatch.setattr(ledger, "_run_cli", run_cli)
    return calls


# ------------------------------------------------------------- asking


def test_the_lesson_list_comes_from_the_service_with_the_page_s_options(sandbox, monkeypatch, children):
    """Mutations: start the command without asking -> red; drop an option
    on the way -> red."""
    stand_in = _Wire(monkeypatch, wire.Answer(data=[{"id": "lrn-aa000001"}]))
    read = ledger.list_items(sandbox.ledger, include_deferred=True, surface_fill_id="lrn-aa000001")
    assert read == ledger.CliRead(data=[{"id": "lrn-aa000001"}], error=None)
    assert stand_in.asked == [(sandbox.ledger, "list", {
        "include_deferred": True, "surface_fill": False, "surface_fill_id": "lrn-aa000001"})]
    ledger.list_items(sandbox.ledger, surface_fill=True, record_id="lrn-aa000002")
    assert stand_in.asked[1][2] == {"include_deferred": False, "surface_fill": True,
                                    "record_id": "lrn-aa000002"}
    assert children == []


def test_the_inbox_comes_from_the_service(sandbox, monkeypatch, children):
    """Mutation: start the command without asking -> red."""
    document = {"state": "ok", "counts": {"new": 2}, "items": []}
    stand_in = _Wire(monkeypatch, wire.Answer(data=document))
    assert ledger.attention(sandbox.ledger) == ledger.CliRead(data=document, error=None)
    assert stand_in.asked == [(sandbox.ledger, "attention", None)]
    assert children == []


def test_a_read_the_service_could_not_make_is_a_failed_read(sandbox, monkeypatch, children):
    """The command would have failed the same way: no second attempt.
    Mutation: fall back to the command on an error -> red."""
    _Wire(monkeypatch, wire.Answer(error="the read failed: OSError: disk went away"))
    assert ledger.list_items(sandbox.ledger) == ledger.CliRead(
        data=None, error="the read failed: OSError: disk went away")
    assert ledger.attention(sandbox.ledger).error == "the read failed: OSError: disk went away"
    _Wire(monkeypatch, wire.Answer(data=["not", "a", "document"]))
    assert ledger.attention(sandbox.ledger) == ledger.CliRead(
        data=None, error="self-learn attention --json printed no object")
    assert children == []


def test_nobody_listening_starts_the_command_as_before(sandbox, monkeypatch, children):
    """Mutation: treat no answer as an empty or failed read -> red."""
    _Wire(monkeypatch, None)
    listed = ledger.list_items(sandbox.ledger, include_deferred=True)
    assert [item["id"] for item in listed.data] == ["lrn-aa000001", "lrn-aa000002"]
    inbox = ledger.attention(sandbox.ledger)
    assert inbox.error is None and "items" in inbox.data and "state" in inbox.data
    assert children == [["list", "--json", "--include-deferred"], ["attention", "--json"]]


def test_asking_that_blows_up_starts_the_command(sandbox, monkeypatch, children):
    """Mutation: remove the `except` in `_ask_host` -> red."""
    def boom(*_a, **_k):
        raise RuntimeError("wire fell over")

    monkeypatch.setattr(wire, "ask", boom)
    assert ledger.list_items(sandbox.ledger).error is None
    assert children == [["list", "--json"]]


@pytest.mark.parametrize("call, read, args, argv", [
    (lambda h: ledger.status(h), "status", None, ["status", "--json"]),
    (lambda h: ledger.status_fast(h), "status", {"fast": True}, ["status", "--json", "--fast"]),
    (lambda h: ledger.report(h), "report", None, ["report", "--json", "--no-flush"]),
    (lambda h: ledger.mine_status(h), "mine-status", None, ["mine", "status", "--json"]),
    (lambda h: ledger.settings(h), "config", None, ["config", "get", "--json"]),
])
def test_the_plain_reads_are_asked_for_and_fall_back_to_their_command(
    sandbox, monkeypatch, call, read, args, argv
):
    """Mutations: start the command without asking -> the first half red;
    ask under another name, or fall back to another command -> red."""
    stand_in = _Wire(monkeypatch, wire.Answer(data={"from": "the service"}))
    calls: list[list[str]] = []
    monkeypatch.setattr(ledger, "_invoke_json",
                        lambda a, **kw: calls.append(list(a)) or ledger.CliRead(data={"from": "the command"}))
    assert call(sandbox.ledger) == ledger.CliRead(data={"from": "the service"}, error=None)
    assert stand_in.asked == [(sandbox.ledger, read, args)] and calls == []
    stand_in.answer = wire.Answer(error="the read failed: OSError: gone")
    assert call(sandbox.ledger) == ledger.CliRead(data=None, error="the read failed: OSError: gone")
    assert calls == []
    stand_in.answer = None
    assert call(sandbox.ledger) == ledger.CliRead(data={"from": "the command"}, error=None)
    assert calls == [argv]


@pytest.mark.parametrize("why", ["override", "env-passed", "windows"])
def test_the_service_is_not_asked_when_the_command_would_be_run_differently(
    sandbox, monkeypatch, why
):
    """Mutation: drop any one of the three conditions -> that case red."""
    stand_in = _Wire(monkeypatch, wire.Answer(data=[]))
    calls: list[list[str]] = []
    monkeypatch.setattr(ledger, "_invoke_json",
                        lambda args, **kw: calls.append(list(args)) or ledger.CliRead(data=[]))
    monkeypatch.setattr(ledger, "_run_cli",
                        lambda args, **kw: calls.append(list(args)) or (0, '{"state": "ok"}', ""))
    env = None
    if why == "override":
        monkeypatch.setenv("SELF_LEARN_UI_CLI_BIN", "/nonexistent/self-learn")
    elif why == "windows":
        monkeypatch.setattr(ledger.os, "name", "nt")
    else:
        env = {"PATH": "/usr/bin"}
    ledger.list_items(sandbox.ledger, env=env)
    ledger.attention(sandbox.ledger, env=env)
    assert stand_in.asked == []
    assert calls == [["list", "--json"], ["attention", "--json"]]


def test_a_packet_is_always_the_command(sandbox, monkeypatch):
    """An item's packet can sweep every transcript: it stays a separate,
    time-limited process. Mutation: ask the service for it -> red."""
    stand_in = _Wire(monkeypatch, wire.Answer(data={}))
    calls: list[list[str]] = []
    monkeypatch.setattr(ledger, "_run_cli", lambda args, **kw: calls.append(list(args)) or (0, "{}", ""))
    ledger.attention_packet(sandbox.ledger, "att-1")
    assert stand_in.asked == []
    assert calls == [["attention", "packet", "att-1", "--json"]]


def test_this_server_no_longer_gathers_the_two_lists_itself():
    """The UI displays and parses; it does not gather. The inbox's list
    and the lesson list are asked for, never worked out here. (Other
    reads this module still makes itself are listed in
    docs/ui-data-flow.md as still to move.) Mutation: call the inbox's
    reader or `list_json` from `ledger.py` again -> red."""
    import inspect
    import re

    source = inspect.getsource(ledger)
    assert "reads_wire.ask(" in source  # control: the asking is there
    for reader in (r"attention\.read\(", r"\blist_json\(", r"import cli\b", r"_reads_in_process"):
        assert not re.search(reader, source), reader


# ------------------------------------------------- with a real listener


def test_with_the_service_listening_a_lesson_page_starts_no_command_for_its_list(sandbox, children):
    """The real listener on the same ledger: what it hands the page is
    what the command prints, and the lesson page's route starts no `list`
    command. Mutation: make `_ask_host` return None -> red."""
    from test_humane_home import _client

    listener = reads.start(sandbox.ledger)
    assert listener is not None
    try:
        options = {"include_deferred": True, "surface_fill_id": "lrn-aa000001"}
        asked = ledger.list_items(sandbox.ledger, **options)
        assert children == []
        printed = ledger.list_items(sandbox.ledger, env=sandbox.child_env, **options)
        assert len(children) == 1 and printed.error is None
        assert asked == printed and len(asked.data) == 2
        del children[:]
        with _client(sandbox) as client:
            page = client.get("/record/lrn-aa000001")
            inbox = client.get("/inbox/list")
        assert page.status_code == 200 and "lrn-aa000001" in page.text
        assert inbox.status_code == 200 and 'id="inbox-list"' in inbox.text
        assert [call for call in children if call[0] in ("list", "attention")] == []
    finally:
        listener.close()
