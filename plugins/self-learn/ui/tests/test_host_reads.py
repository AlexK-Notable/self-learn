"""The web UI asks the host service for what it shows (S-207,
docs/ui-data-flow.md): `ledger.attention` and `ledger.list_items` ask the
service's read listener (`self_learn.reads`) and start `self-learn` only
when it gives no usable answer. This server holds no reader of its own.
An inbox item's page is one `inbox-item` read (S-210); its packet comes
from the service for ledger items and small transcript quotes. Named files,
special files, external transcript links and exhausted limits go to the command.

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
    assert children == [["read", "list", "--args", '{"include_deferred": true, "surface_fill": false}'], ["attention", "--json"]]


def test_asking_that_blows_up_starts_the_command(sandbox, monkeypatch, children):
    """Mutation: remove the `except` in `_ask_host` -> red."""
    def boom(*_a, **_k):
        raise RuntimeError("wire fell over")

    monkeypatch.setattr(wire, "ask", boom)
    assert ledger.list_items(sandbox.ledger).error is None
    assert children == [["read", "list", "--args", '{"include_deferred": false, "surface_fill": false}']]


@pytest.mark.parametrize("call, read, args, argv", [
    (lambda h: ledger.status(h), "status", None, ["read", "status", "--args", "{}"]),
    (lambda h: ledger.status_fast(h), "status", {"fast": True}, ["read", "status", "--args", '{"fast": true}']),
    (lambda h: ledger.report(h), "report", {"no_upkeep": True}, ["read", "report", "--args", "{}"]),
    (lambda h: ledger.mine_status(h), "mine-status", None, ["mine", "status", "--json"]),
    (lambda h: ledger.settings(h), "config", None, ["read", "config", "--args", "{}"]),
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
    assert calls == [["read", "list", "--args", '{"include_deferred": false, "surface_fill": false}'], ["attention", "--json"]]


def test_a_packet_is_asked_for_and_otherwise_the_command(sandbox, monkeypatch):
    """S-210 + S-211: the service answers ledger and
    small transcript packets. A refusal hands the packet to the command.
    Mutations: start the command without asking -> red; read a null
    answer as a failure instead of "no such item" -> red; ask again when
    the caller already knows it is the command's -> red."""
    stand_in = _Wire(monkeypatch, wire.Answer(data={"item": {"id": "att-000000000001"}}))
    calls: list[list[str]] = []
    monkeypatch.setattr(ledger, "_run_cli",
                        lambda args, **kw: calls.append(list(args)) or (0, '{"from": "the command"}', ""))
    got = ledger.attention_packet(sandbox.ledger, "att-000000000001")
    assert got == ledger.PacketRead(data={"item": {"id": "att-000000000001"}})
    assert stand_in.asked == [(sandbox.ledger, "packet", {"item_id": "att-000000000001"})] and calls == []
    stand_in.answer = wire.Answer(data=None)
    gone = ledger.attention_packet(sandbox.ledger, "att-000000000001")
    assert gone.unknown and gone.data is None and calls == []
    stand_in.answer = wire.Answer(error="self-learn attention packet: the packet could not be built: KeyError")
    failed = ledger.attention_packet(sandbox.ledger, "att-000000000001")
    assert not failed.unknown and failed.error and "KeyError" in failed.error and calls == []
    stand_in.answer = None  # `command-only`, or nobody listening
    assert ledger.attention_packet(sandbox.ledger, "att-000000000001").data == {"from": "the command"}
    assert calls == [["attention", "packet", "att-000000000001", "--json"]]
    stand_in.asked.clear()
    ledger.attention_packet(sandbox.ledger, "att-000000000001", command=True)
    assert stand_in.asked == [] and len(calls) == 2


def _seed_transcript_item(sandbox, tmp_path, monkeypatch, *, look_at: list[str] | None = None):
    """Seed a scratch transcript + statement + inbox item quoting it."""
    import json
    from datetime import datetime, timezone
    from self_learn import attention, statements

    root = tmp_path / "transcripts"
    proj = root / "proj-a"
    proj.mkdir(parents=True, exist_ok=True)
    session = "sess-ui-packet"
    (proj / f"{session}.jsonl").write_text(
        json.dumps({"type": "user", "uuid": "u1", "timestamp": "2026-10-01T10:00:00Z",
                    "sessionId": session, "message": {"role": "user", "content": "bind oo7 now"}}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SELF_LEARN_TRANSCRIPT_ROOTS", str(root))
    stmt_id = statements.add(
        sandbox.ledger, verbatim="bind oo7 now",
        source={"message_ref": f"transcript:{session}#L1", "surface": "conversation"},
        recorded_by="human",
    )
    item = attention._new_item(  # noqa: SLF001
        "ask.system-change", "q-ui-transcript" if not look_at else "q-ui-look-at",
        title="Bind oo7?", since=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        by="overseer", refs=[stmt_id], question="Bind oo7 now?", look_at=look_at or [],
    )
    return item, stmt_id


def test_a_packet_that_quotes_a_transcript_is_built_by_the_real_listener_with_no_command(
    sandbox, tmp_path, monkeypatch
):
    """The whole way: the real listener answers a transcript-quoting packet
    with the same evidence `attention_packet.build` produces, and the UI
    starts no `attention packet` command. Mutation: refuse `transcript:` in
    `attention_packet._context` -> `_run_cli` is called, red."""
    from self_learn import attention, attention_packet

    item, stmt_id = _seed_transcript_item(sandbox, tmp_path, monkeypatch)
    monkeypatch.setattr(attention, "collect", lambda _home, **_k: [item])
    monkeypatch.setattr(reads, "_stale_state", {"at": None, "stale": False, "loaded": None, "seen": None})
    expected = attention_packet.build(sandbox.ledger, item["id"])
    stmts = [e for e in expected["evidence"] if e["kind"] == "statement"]
    assert stmts and stmts[0]["id"] == stmt_id and "bind oo7 now" in (stmts[0]["context"] or "")

    calls: list[list[str]] = []
    monkeypatch.setattr(ledger, "_run_cli",
                        lambda args, **kw: calls.append(list(args)) or (0, '{"from": "the command"}', ""))
    # Positive control: with no listener running, the UI starts the command.
    assert ledger.attention_packet(sandbox.ledger, item["id"]).data == {"from": "the command"}
    assert calls == [["attention", "packet", item["id"], "--json"]]
    calls.clear()

    listener = reads.start(sandbox.ledger)
    assert listener is not None
    try:
        got = ledger.attention_packet(sandbox.ledger, item["id"])
    finally:
        listener.close()
    assert got.error is None and got.data is not None
    got_stmts = [e for e in got.data["evidence"] if e["kind"] == "statement"]
    assert got_stmts and got_stmts[0]["id"] == stmt_id
    assert "bind oo7 now" in (got_stmts[0]["context"] or "")
    assert calls == []


def test_a_packet_that_names_files_is_built_by_the_command_with_a_real_listener(
    sandbox, tmp_path, monkeypatch
):
    """The whole way: an item that names files (`look_at`) is still refused
    `command-only` by the real listener, so the UI starts `attention packet`.
    Mutation: allow `look_at` in `inbox_page.packet` or drop `command-only`
    from `_ASK_THE_COMMAND` -> `_run_cli` is not called or an error is
    returned, red."""
    from self_learn import attention

    named = tmp_path / "files" / "notes.txt"
    named.parent.mkdir(parents=True)
    named.write_text("notes\n", encoding="utf-8")
    item, _stmt = _seed_transcript_item(sandbox, tmp_path, monkeypatch, look_at=[str(named)])
    monkeypatch.setattr(attention, "collect", lambda _home, **_k: [item])
    monkeypatch.setattr(reads, "_stale_state", {"at": None, "stale": False, "loaded": None, "seen": None})
    calls: list[list[str]] = []
    monkeypatch.setattr(ledger, "_run_cli",
                        lambda args, **kw: calls.append(list(args)) or (0, '{"from": "the command"}', ""))
    listener = reads.start(sandbox.ledger)
    assert listener is not None
    try:
        got = ledger.attention_packet(sandbox.ledger, item["id"])
        # Control: the listener answers this server's other reads.
        assert ledger.host_state(sandbox.ledger).ok
    finally:
        listener.close()
    assert got == ledger.PacketRead(data={"from": "the command"})
    assert calls == [["attention", "packet", item["id"], "--json"]]


# ---------------------------------------------------- one inbox item's read


_ITEM = {"id": "att-000000000001", "title": "Bind it?"}


@pytest.mark.parametrize("packet_state, expect", [
    ({"packet_state": "ok", "packet": {"item": _ITEM}, "packet_error": None},
     (ledger.PacketRead(data={"item": _ITEM}), False)),
    ({"packet_state": "unknown", "packet": None, "packet_error": "unknown or expired item"},
     (ledger.PacketRead(data=None, unknown=True, error="unknown or expired item"), False)),
    ({"packet_state": "failed", "packet": None, "packet_error": "KeyError: 'plan'"},
     (ledger.PacketRead(data=None, error="KeyError: 'plan'"), False)),
    ({"packet_state": "command", "packet": None, "packet_error": None}, (None, True)),
])
def test_the_inbox_item_read_becomes_the_page_s_parts(sandbox, monkeypatch, packet_state, expect):
    """Mutations: read `command` as "no packet" -> red; drop a part on the
    way -> red; ask for parts the caller did not -> red."""
    answer = {"list": {"items": [_ITEM], "error": None}, "rows": [{"t": 1, "role": "user"}, "junk"],
              "answered": None, "successor": {"id": "att-000000000002"},
              "answered_for_subject": None, "preview": {"origin": "own", "recorded_as": "as your words"},
              "report": {"date": "2026-10-25", "text": "# r", "error": None}, **packet_state}
    stand_in = _Wire(monkeypatch, wire.Answer(data=answer))
    got = ledger.inbox_item(sandbox.ledger, _ITEM["id"], rows=True, packet=True, answered=True,
                            reply={"text": "hi", "draft_id": None, "option": None, "extra": "dropped"},
                            report=True)
    assert stand_in.asked == [(sandbox.ledger, "inbox-item", {
        "item_id": _ITEM["id"], "rows": True, "packet": True, "answered": True, "report": True,
        "preview": {"text": "hi", "draft_id": None, "option": None}})]
    assert got.list == ledger.CliRead(data=answer["list"])
    assert got.rows == ({"t": 1, "role": "user"},)
    assert (got.packet, got.packet_by_command) == expect
    assert got.successor == {"id": "att-000000000002"} and got.answered is None
    assert got.preview == {"origin": "own", "recorded_as": "as your words"}
    assert got.report == ("# r", None)
    stand_in.asked.clear()
    ledger.inbox_item(sandbox.ledger, _ITEM["id"], with_list=False, report_date="2026-10-25")
    assert stand_in.asked == [(sandbox.ledger, "inbox-item", {
        "item_id": _ITEM["id"], "list": False, "report_date": "2026-10-25"})]


@pytest.mark.parametrize("answer", [
    wire.Answer(error="the read failed: OSError: gone"),
    wire.Answer(data=["not", "an", "object"]),
    wire.Answer(data={"rows": [], "packet_state": "command"}),  # no list, though one was asked for
    wire.Answer(data={"list": {"items": []}, "packet_state": "command"}),  # no conversation
    wire.Answer(data={"list": {"items": []}, "rows": [], "packet_state": "brand new"}),
])
def test_an_inbox_item_read_that_could_not_be_made_raises(sandbox, monkeypatch, answer):
    """An item that could not be read is never "gone" or "an empty
    conversation". Mutation: return an empty part for a missing one ->
    red."""
    _Wire(monkeypatch, answer)
    with pytest.raises(ledger.ReadFailed):
        ledger.inbox_item(sandbox.ledger, _ITEM["id"], rows=True, packet=True)


def test_the_inbox_item_read_falls_back_to_the_read_command(sandbox, monkeypatch, children):
    """With nobody listening, ONE `self-learn read inbox-item` (real) gives
    the same parts. Mutation: gather a part with a second command -> red."""
    _Wire(monkeypatch, None)
    got = ledger.inbox_item(sandbox.ledger, "att-000000000001", rows=True, packet=True, answered=True)
    assert isinstance(got.list.data, dict) and "items" in got.list.data  # control: the list came back
    assert got.rows == () and got.packet == ledger.PacketRead(
        data=None, unknown=True, error="self-learn attention packet: unknown or expired item att-000000000001")
    assert [c[:2] for c in children] == [["read", "inbox-item"]]


def test_the_weekly_report_and_host_state_reads(sandbox, monkeypatch):
    """Mutations: read a failed weekly report as "no report" -> red (the
    page would say 404 for a report it never read); read a failed host
    state as known -> red."""
    stand_in = _Wire(monkeypatch, wire.Answer(data={"text": "# r", "error": None,
                                                    "dates": ["2026-10-25", 7]}))
    assert ledger.weekly_report(sandbox.ledger, "2026-10-25") == ledger.WeeklyReport(
        text="# r", error=None, dates=("2026-10-25",))
    assert stand_in.asked == [(sandbox.ledger, "weekly-report", {"date": "2026-10-25"})]
    stand_in.answer = wire.Answer(error="the read failed: OSError: gone")
    failed = ledger.weekly_report(sandbox.ledger)
    assert failed.read is False and failed.text is None and "OSError: gone" in (failed.error or "")
    stand_in.answer = wire.Answer(data={"sentinel_mtime": 12.5, "next_job": "mine at 03:31"})
    assert ledger.host_state(sandbox.ledger) == ledger.HostState(ok=True, sentinel_mtime=12.5,
                                                                 next_job="mine at 03:31")
    stand_in.answer = wire.Answer(error="the read failed: OSError: gone")
    assert ledger.host_state(sandbox.ledger) == ledger.HostState(ok=False)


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


def test_this_server_gathers_nothing_for_the_inbox_itself():
    """S-210: an item's conversation, how a reply would be
    recorded, an answered ask and its successor, the weekly report, the
    sentinel and the heartbeat are all asked for. Mutation: import any of
    their readers into `ledger.py` again, or open one of their files
    here -> red."""
    import inspect
    import re

    source = inspect.getsource(ledger)
    assert '_read(home, "inbox-item"' in source  # control: the asking is there
    for reader in (r"self_learn\.workspace\b", r"import workspace\b", r"attention_answers",
                   r"self_learn import sentinel", r"sentinel_path", r"read_heartbeat",
                   r"heartbeat_is_fresh", r'"latest-report\.md"', r'"overseer"', r"inbox_page"):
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


# --------------------------------------- a lesson's page (S-209)


_WHERE = {"path": "/l/skills/s/pending/lrn-aa000001.md", "bucket_dir": "/l/skills/s",
          "bucket_name": "s", "scope": "skill", "resolved": False}
_BUCKET = {"path": "/l/skills/s", "scope": "skill", "name": "s", "project_path": None,
           "place": {"label": "s", "path": None}, "clusters": [{"cluster_id": "merge-aa000001"}]}


@pytest.mark.parametrize("call, read, args, answer, expected", [
    (lambda h: ledger.locate_record(h, "lrn-aa000001"), "locate", {"record_id": "lrn-aa000001"},
     _WHERE, ledger.RecordLocation.from_plain(_WHERE)),
    (lambda h: ledger.record_page(h, "lrn-aa000001"), "record", {"record_id": "lrn-aa000001"},
     None, None),
    (lambda h: ledger.record_page(h, "lrn-aa000001", queue=False), "record",
     {"record_id": "lrn-aa000001", "queue": False}, None, None),
    (lambda h: ledger.lessons(h, ["lrn-aa000001", "lrn-aa000002"], records=True), "lessons",
     {"record_ids": ["lrn-aa000001", "lrn-aa000002"], "records": True, "proposals": False},
     {"lrn-aa000001": {"location": _WHERE, "record": {"id": "lrn-aa000001", "title": "T"}},
      "lrn-aa000002": None},
     {"lrn-aa000001": ledger.LessonEntry(location=ledger.RecordLocation.from_plain(_WHERE),  # type: ignore[arg-type]
                                         record=ledger.LessonView({"id": "lrn-aa000001", "title": "T"})),
      "lrn-aa000002": None}),
    (lambda h: ledger.lesson(h, "lrn-aa000001", proposals=True, next_in=True), "lessons",
     {"record_ids": ["lrn-aa000001"], "records": False, "proposals": True, "next": True},
     {"lrn-aa000001": {"location": _WHERE, "proposal": None, "proposal_error": None,
                       "next_id": "lrn-aa000002"}},
     ledger.LessonEntry(location=ledger.RecordLocation.from_plain(_WHERE),  # type: ignore[arg-type]
                        next_id="lrn-aa000002")),
    (lambda h: ledger.discover_buckets(h), "buckets", {}, [_BUCKET],
     [ledger.Bucket.from_plain(_BUCKET)]),
    (lambda h: ledger.find_bucket(h, "skill", "s"), "bucket", {"scope": "skill", "name": "s"},
     _BUCKET, ledger.Bucket.from_plain(_BUCKET)),
    (lambda h: ledger.find_bucket(h, "skill", "s", clusters=False), "bucket",
     {"scope": "skill", "name": "s", "clusters": False},
     {**_BUCKET, "clusters": None}, ledger.Bucket.from_plain({**_BUCKET, "clusters": []})),
    (lambda h: ledger.bucket_page(h, "skill", "s", clusters=False, lesson_ids=["lrn-aa000001"]),
     "bucket", {"scope": "skill", "name": "s", "clusters": False, "lesson_ids": ["lrn-aa000001"]},
     {**_BUCKET, "lessons": {"lrn-aa000001": None}},
     ledger.BucketPage(bucket=ledger.Bucket.from_plain(_BUCKET),  # type: ignore[arg-type]
                       lessons={"lrn-aa000001": None})),
])
def test_the_lesson_reads_are_asked_for_and_fall_back_to_the_read_command(
    sandbox, monkeypatch, call, read, args, answer, expected
):
    """Each lesson read asks the service under its name and, with no
    answer, starts `self-learn read <name> --args <json>`. Mutations: start
    the command without asking -> red; ask under another name or with other
    arguments -> red; fall back to another command -> red."""
    import json

    stand_in = _Wire(monkeypatch, wire.Answer(data=answer))
    calls: list[list[str]] = []
    monkeypatch.setattr(ledger, "_invoke_json",
                        lambda a, **kw: calls.append(list(a)) or ledger.CliRead(data=answer))
    assert call(sandbox.ledger) == expected
    assert stand_in.asked == [(sandbox.ledger, read, args)] and calls == []
    stand_in.answer = None
    assert call(sandbox.ledger) == expected
    assert calls == [["read", read, "--args", json.dumps(args)]]


def test_a_lesson_page_s_answer_becomes_the_page_objects(sandbox, monkeypatch):
    """The plain answer is turned into the objects the pages read, under
    the names they already use. Mutations: drop a part on the way -> red;
    hand the page the service's own mapping for the lesson -> red."""
    answer = {
        "location": _WHERE, "place": {"label": "s", "path": None},
        "record": {"id": "lrn-aa000001", "status": "pending", "sightings": 3, "title": "T",
                   "body": "B", "routing": {"destination": "claude-md"},
                   "evidence": [{"quote": "q"}], "created_at": "2026-01-01 00:00:00+00:00"},
        "salvage": None, "proposal": {"destination": "claude-md"}, "proposal_error": None,
        "proposal_text": "destination: claude-md\n", "diff": "--- a\n",
        "project_path": None,
        "queue": {"rows": [{"id": "lrn-aa000001"}], "next_id": "lrn-aa000002"},
    }
    _Wire(monkeypatch, wire.Answer(data=answer))
    page = ledger.record_page(sandbox.ledger, "lrn-aa000001")
    assert page is not None and page.record is not None
    assert page.location == ledger.RecordLocation.from_plain(_WHERE)
    assert page.location.path.name == "lrn-aa000001.md"
    record = page.record
    assert (record.id, record.status, record.sightings, record.body) == ("lrn-aa000001", "pending", 3, "B")
    assert ledger.record_title(record) == "T"
    assert record.routing == {"destination": "claude-md"} and record.evidence == ({"quote": "q"},)
    assert str(record.created_at) == "2026-01-01 00:00:00+00:00"
    assert record.follow_up is None and record.recurrences == () and record.kind is None
    record.routing["destination"] = "changed"  # type: ignore[index]
    assert record.routing == {"destination": "claude-md"}  # a copy each time
    assert (page.proposal, page.proposal_text, page.diff_text) == (
        {"destination": "claude-md"}, "destination: claude-md\n", "--- a\n")
    assert page.queue == ledger.CliRead(data=[{"id": "lrn-aa000001"}], error=None)
    assert page.next_id == "lrn-aa000002"
    assert page.place == {"label": "s", "path": None}

    _Wire(monkeypatch, wire.Answer(data={**answer, "queue": {"error": "self-learn: not a repo"}}))
    page = ledger.record_page(sandbox.ledger, "lrn-aa000001")
    assert page is not None and page.queue == ledger.CliRead(data=None, error="self-learn: not a repo")
    assert page.next_id is None


_READS = [
    lambda h: ledger.record_page(h, "lrn-aa000001"),
    lambda h: ledger.locate_record(h, "lrn-aa000001"),
    lambda h: ledger.lessons(h, ["lrn-aa000001"]),
    lambda h: ledger.lesson(h, "lrn-aa000001", next_in=True),
    lambda h: ledger.discover_buckets(h),
    lambda h: ledger.find_bucket(h, "skill", "s"),
    lambda h: ledger.bucket_page(h, "skill", "s", queue=True),
]


@pytest.mark.parametrize("call", _READS)
def test_a_read_that_could_not_be_made_is_never_not_there(sandbox, monkeypatch, call):
    """MINOR-3: every lesson read tells "could not be read" from "no such
    lesson" or "no buckets" by raising, so no page says nothing is there
    and no action goes ahead on a guess. Mutation: return None / {} / []
    for a failed read -> red. (The match on the read's own error is the
    control: the raise comes from the failed answer, nothing else.)"""
    _Wire(monkeypatch, wire.Answer(error="the read failed: OSError: gone"))
    with pytest.raises(ledger.ReadFailed, match="OSError: gone"):
        call(sandbox.ledger)


@pytest.mark.parametrize("call, answer", [
    (lambda h: ledger.locate_record(h, "lrn-aa000001"), {"no": "location"}),
    (lambda h: ledger.lessons(h, ["lrn-aa000001"]), ["not", "a", "mapping"]),
    (lambda h: ledger.lessons(h, ["lrn-aa000001"]), {"lrn-aa000001": {"no": "location"}}),
    (lambda h: ledger.discover_buckets(h), {"not": "a list"}),
    (lambda h: ledger.find_bucket(h, "skill", "s"), {"no": "path"}),
])
def test_an_answer_of_the_wrong_shape_is_a_failed_read(sandbox, monkeypatch, call, answer):
    """A newer or older service answering another shape is not "not
    there" either. Mutation: read a shapeless answer as None -> red."""
    _Wire(monkeypatch, wire.Answer(data=answer))
    with pytest.raises(ledger.ReadFailed):
        call(sandbox.ledger)


def test_long_arguments_go_to_the_command_on_standard_input(sandbox, monkeypatch):
    """A list of ids can outgrow a command line (Windows: 32,767
    characters): past `_ARGS_ON_STDIN_OVER` the command gets `--args -`
    and the JSON on its standard input. Mutations: always use argv -> red;
    lose the JSON on the way -> red."""
    import json

    _Wire(monkeypatch, None)
    calls: list[tuple[list[str], str | None]] = []
    monkeypatch.setattr(ledger, "_invoke_json", lambda a, **kw: calls.append((list(a), kw.get("stdin")))
                        or ledger.CliRead(data={}))
    ids = [f"lrn-{i:08x}" for i in range(2000)]
    ledger.lessons(sandbox.ledger, ids)
    (argv, stdin), = calls
    assert argv == ["read", "lessons", "--args", "-"]
    assert stdin is not None and json.loads(stdin)["record_ids"] == ids
    calls.clear()
    ledger.lessons(sandbox.ledger, ids[:2])  # control: a short list stays on the command line
    assert calls[0][0][:3] == ["read", "lessons", "--args"] and calls[0][0][3] != "-" and calls[0][1] is None


def test_the_command_takes_long_arguments_from_standard_input(sandbox, monkeypatch):
    """The real child process, end to end: `--args -` with the JSON on
    standard input answers like the short form. Mutation: drop `input=`
    from the child's start -> the command reads nothing, red."""
    seed_record(sandbox.ledger, make_behavior(record_id="lrn-aa000003", scope="skill:s"))
    _Wire(monkeypatch, None)
    monkeypatch.setattr(ledger, "_ARGS_ON_STDIN_OVER", 10)
    started: list[list[str]] = []
    real = ledger._invoke_json
    monkeypatch.setattr(ledger, "_invoke_json", lambda a, **kw: started.append(list(a)) or real(a, **kw))
    found = ledger.lessons(sandbox.ledger, ["lrn-aa000003", "lrn-ffffffff"], records=True)
    assert found["lrn-ffffffff"] is None
    entry = found["lrn-aa000003"]
    assert entry is not None and entry.record is not None and entry.record.id == "lrn-aa000003"
    assert started == [["read", "lessons", "--args", "-"]]  # control: the stdin form ran


def test_no_ids_is_no_read(sandbox, monkeypatch, children):
    """Mutation: ask for an empty list -> a command starts, red."""
    stand_in = _Wire(monkeypatch, None)
    assert ledger.lessons(sandbox.ledger, []) == {}
    assert stand_in.asked == [] and children == []


def test_the_lesson_page_renders_the_same_from_the_service_and_from_the_command(
    sandbox, children, monkeypatch
):
    """The real listener, then none: the same page, byte for byte, with
    one read each time and no `list` command. Mutations: build any part of
    the page from another read -> the command half starts more than one
    child, red; drop a part from the plain answer -> the pages differ.
    Independent of whether this checkout's code changed since the session
    imported it (the listener refuses on stale code): the stale-code
    state is pinned fresh."""
    from test_humane_home import _client

    monkeypatch.setattr(reads, "_stale_state", {"at": None, "stale": False, "loaded": None, "seen": None})
    seed_record(sandbox.ledger, make_behavior(record_id="lrn-aa000003", scope="skill:s"))
    proposals = sandbox.ledger / "skills" / "s" / "proposals"
    proposals.mkdir(exist_ok=True)
    (proposals / "lrn-aa000001.yaml").write_text(
        "destination: claude-md\nrecommendation: route\ncard:\n  headline: Stop it first\n",
        encoding="utf-8")
    with _client(sandbox) as client:
        listener = reads.start(sandbox.ledger)
        assert listener is not None
        try:
            asked = client.get("/record/lrn-aa000001")
        finally:
            listener.close()
        assert children == []
        started = client.get("/record/lrn-aa000001")
    assert asked.status_code == started.status_code == 200
    assert "Stop it first" in asked.text  # control: the proposal's card rendered
    assert asked.text == started.text
    # The page's own read, then the next lesson's, got ready after the
    # page was sent: one `record` read each, nothing else.
    assert [c[:2] for c in children] == [["read", "record"], ["read", "record"]]
    assert '"lrn-aa000001"' in children[0][3] and '"lrn-aa000002"' in children[1][3]


def test_this_server_opens_no_lesson_file():
    """The lesson page's gathering lives in the CLI package
    (`self_learn.record_page`); `ledger.py` asks for it. Mutation: import
    the record, proposal or bucket readers here again -> red."""
    import inspect
    import re

    source = inspect.getsource(ledger)
    assert '_answer(home, "record"' in source  # control: the asking is there
    for reader in (r"from self_learn\.records import", r"from self_learn\.ledger_ops import",
                   r"from self_learn\.ledger import", r"\bRecord\.from_path\b", r"find_record_path",
                   r"bucket_project_path", r"validate_merge_proposal",
                   # a file inside a bucket's proposals folder (the watcher
                   # watches the folder itself, which opens nothing)
                   r'"proposals"\s*/', r"merge-\*"):
        assert not re.search(reader, source), reader
