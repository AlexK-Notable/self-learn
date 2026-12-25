"""The inbox's reads (S-210, updated by S-211, 02 §3a.10b):
the host service gathers what an inbox item's page shows (`inbox-item`,
`packet`, `weekly-report`, `host-state`), and the web UI only asks. The
service builds ledger-only packets and transcript quotes within its budget.
Named files, external transcript links, special files and over-budget reads
return `command-only`. Two packet builds may run, with one transcript turn.

Each test names the mutation it was checked against.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import _test_platform as requires
from self_learn import attention, attention_packet, cli, inbox_page, reads, settings
from self_learn import reads_wire as wire
from self_learn.occasions import states
from support import make_home


@pytest.fixture(autouse=True)
def person(tmp_path, monkeypatch):
    for marker in settings.AGENT_CALLER_MARKERS:
        monkeypatch.delenv(marker, raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))


def _request(home, read, args=None):
    return {"v": wire.VERSION, "home": str(home), "read": read, "args": args or {}}


def _printed(capsys, *argv: str):
    capsys.readouterr()
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _settled(value):
    if isinstance(value, dict):
        return {k: _settled(v) for k, v in value.items() if k not in ("generated_at", "generated")}
    if isinstance(value, list):
        return [_settled(v) for v in value]
    return value


@pytest.fixture
def run_home(tmp_path, monkeypatch):
    """A ledger whose inbox holds one overseer run an hour old (inside the
    list's window): its packet quotes only the weekly report, a ledger
    file. Returns ``(ledger, item id)``."""
    home = make_home(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    runs = home / "cases" / "runs"
    runs.mkdir(parents=True)
    (runs / "abcd1234.json").write_text(json.dumps({
        "actor": "overseer", "run_id": "abcd1234", "status": "complete",
        "last_attempt_at": (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "week": "2026-10-25", "date": "2026-10-25",
    }), encoding="utf-8", newline="\n")
    report = home / "overseer" / "latest-report.md"
    report.parent.mkdir(parents=True)
    report.write_text("# report\n\n## Hooks\n- none\n", encoding="utf-8", newline="\n")
    (home / "overseer" / "2026-10-25-report.md").write_text("# the 25th\n", encoding="utf-8", newline="\n")
    (home / "overseer" / "2026-10-18-report.md").write_text("# the 18th\n", encoding="utf-8", newline="\n")
    return home, attention.item_id("decided.overseer-run", "abcd1234")


# ------------------------------------------------------------- the packet


def test_a_packet_that_quotes_a_transcript_is_what_the_command_prints(tmp_path, monkeypatch, capsys):
    """The service builds transcript-quoting packets too, answering with the
    same packet `attention packet <id> --json` prints, and releases cached
    whole-transcript line tuples once idle. Mutations: re-introduce the
    `transcript:` refusal in `_context` -> `ok` is False, red; drop
    `_release_transcript_lines` -> `_lines_cached` keeps the transcript,
    red."""
    from self_learn import refs
    from test_attention_packet import _case_with_links, _now

    ledger, case_id, _stmt = _case_with_links(tmp_path, monkeypatch)
    item = attention._new_item(  # noqa: SLF001
        "ask.system-change", "q-oo7-binding", title="Bind it?", since=_now(), by="overseer",
        refs=["q-oo7-binding", case_id], question="Bind oo7-daemon to the session bus?",
    )
    monkeypatch.setattr(attention, "collect", lambda _home, **_k: [item])
    refs._lines_cached.cache_clear()  # noqa: SLF001
    # Positive control: the command builds the transcript context and fills `_lines_cached`.
    code, out, _err = _printed(capsys, "attention", "packet", item["id"], "--json")
    assert code == 0
    printed = json.loads(out)
    stmts = [e for e in printed["evidence"] if e["kind"] == "statement"]
    assert stmts and stmts[0]["context"], stmts
    assert refs._lines_cached.cache_info().currsize > 0  # noqa: SLF001

    got = reads.answer(ledger, _request(ledger, "packet", {"item_id": item["id"]}))
    assert got["ok"] is True, got
    assert _settled(got["data"]) == _settled(printed)
    assert refs._lines_cached.cache_info().currsize == 0  # noqa: SLF001

    import weakref
    observed = []
    lines = refs.TranscriptRead.lines
    def watch(reader, path):
        rows = lines(reader, path)
        if reader.budget is not None:
            assert reader._copies[path].rows is rows
            observed.append(weakref.ref(reader))
        return rows
    monkeypatch.setattr(refs.TranscriptRead, "lines", watch)
    assert _printed(capsys, "attention", "packet", item["id"], "--json")[0] == 0
    assert refs._lines_cached.cache_info().currsize > 0
    page = inbox_page.item_page(ledger, item["id"], with_list=False, with_packet=True)
    assert observed and all(ref() is None for ref in observed)
    assert page["packet_state"] == inbox_page.PACKET_OK
    assert _settled(page["packet"]) == _settled(printed)
    assert refs._lines_cached.cache_info().currsize == 0  # noqa: SLF001


def test_a_statement_answering_the_ask_is_built_by_the_service_like_the_command(
    tmp_path, monkeypatch, capsys
):
    """The packet's second statement path (a statement answering one of the
    item's asks via `answers.ref`): built by the service identically to the
    command. Mutation: skip `_context` or refuse `transcript:` -> red."""
    from self_learn import refs, statements
    from support import make_env
    from test_attention_packet import _now
    from test_grants import _transcript, _typed

    env = make_env(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.ledger))
    session = _transcript(env.ledger, tmp_path, [_typed("bind it, yes")], session="sess-answer")
    stmt = statements.add(env.ledger, verbatim="bind it, yes",
                          source={"message_ref": f"transcript:{session}#L1", "surface": "conversation"},
                          recorded_by="human", answers={"kind": "proposition", "ref": "q-oo7-answer"})
    item = attention._new_item(  # noqa: SLF001
        "ask.system-change", "q-oo7-answer", title="Bind it?", since=_now(), by="overseer",
        refs=["q-oo7-answer"], question="Bind oo7-daemon to the session bus?")
    monkeypatch.setattr(attention, "collect", lambda _home, **_k: [item])
    code, out, _err = _printed(capsys, "attention", "packet", item["id"], "--json")
    assert code == 0
    printed = json.loads(out)
    stmts = [e for e in printed["evidence"] if e["kind"] == "statement"]
    assert [e.get("id") for e in stmts] == [stmt] and stmts[0]["context"]

    got = reads.answer(env.ledger, _request(env.ledger, "packet", {"item_id": item["id"]}))
    assert got["ok"] is True, got
    assert _settled(got["data"]) == _settled(printed)
    assert refs._lines_cached.cache_info().currsize == 0  # noqa: SLF001


def test_a_transcript_statement_respects_the_time_budget(tmp_path, monkeypatch):
    """The command records expired context in the packet. A bounded
    transcript reader hands expired work to the command.
    Mutation: drop the deadline check in `_context` -> reads past expiry,
    red."""
    import time as _time
    from support import make_env
    from test_grants import _transcript, _typed

    env = make_env(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.ledger))
    session = _transcript(env.ledger, tmp_path, [_typed("hello budget")], session="sess-budget")
    ref = f"transcript:{session}#L1"
    from self_learn import provenance, refs
    from unittest.mock import Mock
    resolve = Mock(wraps=refs.resolve)
    monkeypatch.setattr(refs, "resolve", resolve)
    # Positive control: with budget remaining, the transcript is read.
    fresh_text, fresh_note = attention_packet._context(  # noqa: SLF001
        env.ledger, ref, attention_packet._Limits(), "evidence[0]", _time.monotonic() + 10.0)  # noqa: SLF001
    assert fresh_text and "hello budget" in fresh_text and fresh_note is None

    resolve.assert_called_once()
    resolve.reset_mock()
    expired = _time.monotonic() - 1
    reader = refs.TranscriptRead(refs.transcript_roots(env.ledger), provenance.PacketBudget(expired))
    with pytest.raises(provenance.NotSmall):
        attention_packet._context(env.ledger, ref, attention_packet._Limits(), "evidence[0]", expired, reader)
    resolve.assert_not_called()
    assert attention_packet._context(  # noqa: SLF001
        env.ledger, ref, attention_packet._Limits(), "evidence[0]", expired  # noqa: SLF001
    ) == (None, "not read (time budget)")
    assert attention_packet._context(  # noqa: SLF001
        env.ledger, "workspace:att-000000000000#t1", attention_packet._Limits(), "evidence[0]", expired  # noqa: SLF001
    ) == (None, "not read (time budget)")


# ------------------------------------------------------------ the hook script


@pytest.fixture
def skills_root(tmp_path):
    root = tmp_path / "skills-root"
    (root / "hooks").mkdir(parents=True)
    (root / "hooks" / "guard.sh").write_text("#!/bin/sh\n# guard\nexit 2\n", encoding="utf-8", newline="\n")
    outside = tmp_path / "outside.sh"
    outside.write_text("#!/bin/sh\n# not under the skills root\n", encoding="utf-8", newline="\n")
    return root


def test_a_hook_script_under_the_skills_root_is_read(skills_root):
    assert attention_packet._hook_script(skills_root, "hooks/guard.sh") == "#!/bin/sh\n# guard\nexit 2\n"  # noqa: SLF001


@pytest.mark.parametrize("rel", ["ABSOLUTE", "../outside.sh", "hooks/../../outside.sh", "LINK", ".", ""])
def test_a_hook_script_outside_the_skills_root_is_not_read(skills_root, rel):
    """Gate 8 MINOR 1: confined to the skills root with its links resolved.
    Mutation: drop the `is_relative_to` check -> the outside file is read,
    red."""
    outside = skills_root.parent / "outside.sh"
    if rel == "ABSOLUTE":
        rel = str(outside)
    elif rel == "LINK":
        (skills_root / "hooks" / "link.sh").symlink_to(outside)
        rel = "hooks/link.sh"
    assert attention_packet._hook_script(skills_root, rel) is None  # noqa: SLF001
    assert attention_packet._hook_script(skills_root, "hooks/guard.sh")  # noqa: SLF001  (control)


def test_a_hook_script_is_read_only_to_its_cap(skills_root):
    """Mutation: read the whole file -> the excerpt is longer than the cap,
    red."""
    big = skills_root / "hooks" / "big.sh"
    big.write_bytes(b"x" * (attention_packet.MAX_HOOK_SCRIPT_BYTES * 3))
    got = attention_packet._hook_script(skills_root, "hooks/big.sh")  # noqa: SLF001
    assert got is not None and len(got) == attention_packet.MAX_HOOK_SCRIPT_BYTES


def test_the_service_serves_a_hook_packet_without_reading_outside_the_skills_root(
    tmp_path, monkeypatch
):
    """The hook path through the `packet` read (gate 8 MINOR 8): an
    absolute `script_path` is not opened by the service; the packet shows
    the record's own copy of the script instead, as the command does for a
    script it cannot read. Mutation: open the absolute path -> its text is
    served, red."""
    from self_learn import ledger_ops, records
    from support import make_env
    from test_attention_packet import _now

    env = make_env(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.ledger))
    outside = tmp_path / "elsewhere.sh"
    outside.write_text("#!/bin/sh\n# OUTSIDE THE ROOT\n", encoding="utf-8", newline="\n")

    class _Fake:
        body = "## Trigger\nAbout to run it.\n"
        status = "resolved"
        routing = {"destination": "hook", "hook": {
            "script_path": str(outside), "script": "#!/bin/sh\n# the record's copy\n",
            "event": "PreToolUse", "matcher": "Bash"}}

    monkeypatch.setattr(ledger_ops, "find_record_path", lambda home, rid: tmp_path / f"{rid}.md")
    monkeypatch.setattr(records.Record, "from_path", classmethod(lambda cls, path: _Fake()))
    runs = env.ledger / "cases" / "runs"
    runs.mkdir(parents=True)
    at = _now()
    (runs / "run-aaaaaaaaaaaa.json").write_text(json.dumps({
        "actor": "steward", "run_id": "run-aaaaaaaaaaaa", "completed_at": at, "decided": [],
        "attention_effects": [{"lesson": "lrn-0000aaaa", "verb": "route", "destination": "hook",
                               "always_loaded": False, "hook_activated": True, "at": at}],
    }), encoding="utf-8", newline="\n")
    item_id = attention.item_id("decided.hook-activated", f"lrn-0000aaaa@{at}")
    got = reads.answer(env.ledger, _request(env.ledger, "packet", {"item_id": item_id}))
    assert got["ok"] is True, got
    hooks = [e for e in got["data"]["evidence"] if e["kind"] == "hook"]
    assert len(hooks) == 1  # control: the hook entry was built
    assert "the record's copy" in hooks[0]["script_excerpt"]
    assert "OUTSIDE THE ROOT" not in json.dumps(got["data"])


# ----------------------------------------------------- the weekly report entry


@pytest.mark.parametrize("date", ["../../secret", "2026-10-1", "x/../../secret"])
def test_the_packet_s_report_excerpt_builds_no_path_from_a_bad_date(tmp_path, date):
    """Gate 8 MINOR 2: a run manifest's date is data. Mutation: build the
    path from it unchecked -> the file outside the folder is read, red."""
    home = make_home(tmp_path)
    folder = home / "overseer"
    folder.mkdir(parents=True)
    (folder / "latest-report.md").write_text("# latest\n\n## Hooks\n- latest\n", encoding="utf-8", newline="\n")
    (home / "secret-report.md").write_text("## Hooks\n- SECRET\n", encoding="utf-8", newline="\n")
    (tmp_path / "secret-report.md").write_text("## Hooks\n- SECRET\n", encoding="utf-8", newline="\n")
    entry = attention_packet._report(home, date, attention_packet._Limits(), "evidence[0]")  # noqa: SLF001
    assert entry is not None and "latest" in entry["excerpt"]  # control: the latest was read
    assert "SECRET" not in entry["excerpt"] and entry["date"] == "latest"


def test_the_packet_s_report_excerpt_reads_only_a_regular_file(tmp_path):
    """A folder in the latest report's place is no report. (This pins the
    outcome only: without the fallback's `is_file()` a folder fails to
    read and gives the same answer; the check is there for a pipe, which a
    test must not open, since opening one would hang.)"""
    home = make_home(tmp_path)
    (home / "overseer" / "latest-report.md").mkdir(parents=True)
    assert attention_packet._report(home, None, attention_packet._Limits(), "e") is None  # noqa: SLF001
    (home / "overseer" / "2026-10-25-report.md").write_text("## Hooks\n- dated\n", encoding="utf-8", newline="\n")
    dated = attention_packet._report(home, "2026-10-25", attention_packet._Limits(), "e")  # noqa: SLF001
    assert dated is not None and "dated" in dated["excerpt"]  # control


def test_the_listener_loads_what_a_packet_imports_before_any_request(monkeypatch):
    """Gate 8 MINOR 4 + S-211: a request is never the
    first to import a module (the packet's billing line imports
    `self_learn.ask`; transcript packets reach `provenance`,
    `transcript_lines`, `scan`, and the lazy platform backends
    `primitives._fsops_posix` and `primitives._names_posix`). Mutation:
    drop a module from `_load_readers` -> it is not imported by it, red."""
    import builtins
    import os

    # `from . import (...)` passes each name through `__import__`'s fromlist
    # whether or not it was imported already, so nothing is unloaded here.
    wanted = [
        "self_learn.ask", "self_learn.inbox_page", "self_learn.attention_packet",
        "self_learn.refs", "self_learn.provenance", "self_learn.transcript_lines",
        "self_learn.scan", "self_learn.workspace", "self_learn.attention_answers",
        "self_learn.primitives.fsops", "self_learn.primitives.names",
        "self_learn.primitives.text", "self_learn.settings_plain",
        "self_learn.occasions.spend", "self_learn.occasions.states", "self_learn.occasions.store",
    ]
    if os.name != "nt":
        wanted += ["self_learn.primitives._fsops_posix", "self_learn.primitives._names_posix",
                   "self_learn.primitives._locks_posix", "self_learn.primitives._procs_posix"]
    imported: list[str] = []
    real_import = builtins.__import__

    def watch(name, globals=None, locals=None, fromlist=(), level=0):
        module = real_import(name, globals, locals, fromlist, level)
        for part in fromlist or ():
            full = f"{module.__name__}.{part}"
            if full in wanted:
                imported.append(full)
        return module

    monkeypatch.setattr(builtins, "__import__", watch)
    monkeypatch.setattr(reads, "remember_loaded_code", lambda: None)
    reads._load_readers()  # noqa: SLF001
    assert sorted(set(imported)) == sorted(wanted)


@requires.unix_socket
def test_command_only_sends_the_client_to_the_command(tmp_path, monkeypatch):
    """Over the real socket. Mutation: leave `command-only` out of the
    kinds that mean "start the command" -> `ask` hands the page an error
    instead of no answer, red."""
    home = make_home(tmp_path)

    def refuse(_home, _args):
        raise reads.ReadRefused(wire.KIND_COMMAND_ONLY, "the command builds it")

    monkeypatch.setitem(reads.READS, "packet", refuse)
    listener = reads.start(home)
    assert listener is not None
    try:
        assert wire.ask(home, "packet", {"item_id": "att-000000000000"}, timeout=10) is None
        # Control: the same listener answers another read.
        assert wire.ask(home, "host-state", timeout=10) is not None
    finally:
        listener.close()


def test_a_packet_that_names_files_is_left_to_the_command_before_any_is_looked_at(
    tmp_path, monkeypatch
):
    """`look_at` paths are a model's words: any may be a pipe, a device or
    a huge file that `_file` reads whole. Mutation: drop the `not allow_look_at`
    guard or move it after `filter_look_at` (which stats each path) -> red."""
    from test_attention_packet import _synthetic

    home = make_home(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    named = tmp_path / "files" / "notes.txt"
    named.parent.mkdir(parents=True)
    named.write_text("notes\n", encoding="utf-8", newline="\n")
    item = _synthetic([str(named)], [])
    monkeypatch.setattr(attention, "collect", lambda _home, **_k: [item])
    looked: list[list] = []
    real = attention_packet.filter_look_at
    monkeypatch.setattr(attention_packet, "filter_look_at",
                        lambda h, paths: looked.append(list(paths)) or real(h, paths))
    attention_packet.build(home, item["id"])  # control: the command looks at it
    assert looked == [[str(named)]]
    looked.clear()
    got = reads.answer(home, _request(home, "packet", {"item_id": item["id"]}))
    assert got["ok"] is False and got["kind"] == wire.KIND_COMMAND_ONLY
    assert "names files to look at" in got["error"]
    assert inbox_page.packet(home, item["id"]) == (inbox_page.PACKET_BY_COMMAND, None, None)
    assert looked == []


@requires.unix_socket
def test_packet_reads_cap_their_own_turns_and_leave_fast_reads_free(run_home, monkeypatch):
    """At most `MAX_PACKETS_AT_ONCE` packet builds run at once, so slow
    transcript sweeps never starve fast reads (`host-state`) of the
    remaining `MAX_AT_ONCE` turns. Mutation: drop `packet_turns` in
    `Listener._serve` -> the 3rd packet is accepted instead of refused
    `busy`, red."""
    import threading

    home, item_id = run_home
    monkeypatch.setattr(reads, "_TURN_WAIT_SECS", 0.05)
    entered, release = threading.Semaphore(0), threading.Event()
    real_packet = inbox_page.packet

    def slow_packet(h, i, *, items=None):
        entered.release()
        release.wait(10)
        return real_packet(h, i, items=items)

    monkeypatch.setattr(inbox_page, "packet", slow_packet)
    listener = reads.start(home)
    assert listener is not None
    results: list = []
    threads = [
        threading.Thread(target=lambda: results.append(wire.ask(home, "packet", {"item_id": item_id}, timeout=10)))
        for _ in range(reads.MAX_PACKETS_AT_ONCE)
    ]
    try:
        for thread in threads:
            thread.start()
        for _ in threads:
            assert entered.acquire(timeout=10)
        # Another packet is told `busy` (`None`), while a fast read still answers immediately.
        assert wire.ask(home, "packet", {"item_id": item_id}, timeout=10) is None
        fast = wire.ask(home, "host-state", timeout=10)
        assert fast is not None and fast.error is None
    finally:
        release.set()
        for thread in threads:
            thread.join(10)
        listener.close()
    assert len(results) == reads.MAX_PACKETS_AT_ONCE
    assert all(r is not None and r.error is None and r.data["item"]["id"] == item_id for r in results)


def test_a_packet_from_the_ledger_is_what_the_command_prints(run_home, capsys):
    """Mutations: build the service's packet another way (drop a part, or
    skip the decided reader) -> the two differ, red."""
    home, item_id = run_home
    code, out, _err = _printed(capsys, "attention", "packet", item_id, "--json")
    assert code == 0
    printed = json.loads(out)
    assert [e["kind"] for e in printed["evidence"]] == ["report"]  # control: built
    got = reads.answer(home, _request(home, "packet", {"item_id": item_id}))
    assert got["ok"] is True
    assert _settled(got["data"]) == _settled(printed)
    code, out, _err = _printed(capsys, "read", "packet", "--args", json.dumps({"item_id": item_id}))
    assert code == 0 and _settled(json.loads(out)) == _settled(printed)


@pytest.mark.parametrize("item_id", ["att-000000000000", "att-XYZ", "../../etc/passwd",
                                     "att-0000000000001"])
def test_an_unknown_or_malformed_item_has_no_packet(run_home, monkeypatch, item_id):
    """The command's exit 2 is a null answer; a malformed id is refused
    before the builder sees it. Mutation: drop the id check in
    `inbox_page.packet` -> the builder is handed the malformed id, red."""
    home, _ = run_home
    called: list[str] = []
    real = attention_packet.build
    monkeypatch.setattr(attention_packet, "build", lambda h, i, **k: called.append(i) or real(h, i, **k))
    got = reads.answer(home, _request(home, "packet", {"item_id": item_id}))
    assert got == {"v": 1, "ok": True, "data": None}
    assert called == ([item_id] if item_id == "att-000000000000" else [])


def test_a_packet_that_fails_is_the_command_s_failure_in_its_words(run_home, monkeypatch):
    """Mutation: turn the failure into "no such item" -> red."""
    home, item_id = run_home
    monkeypatch.setattr(attention_packet, "_evidence", lambda *a, **k: 1 / 0)
    got = reads.answer(home, _request(home, "packet", {"item_id": item_id}))
    assert got["ok"] is False and got["kind"] == wire.KIND_FAILED
    assert "the packet could not be built: ZeroDivisionError" in got["error"]


# --------------------------------------------------------------- one item


def test_the_list_and_the_packet_read_the_inbox_once(run_home, monkeypatch):
    """Mutation: let the packet collect the inbox again (`items=None`) ->
    two collections, red."""
    home, item_id = run_home
    collected: list[bool] = []
    real = attention.collect
    monkeypatch.setattr(attention, "collect",
                        lambda h, **k: collected.append(k.get("all_items", False)) or real(h, **k))
    page = reads.answer(home, _request(home, "inbox-item", {"item_id": item_id, "packet": True}))
    assert page["ok"] is True
    data = page["data"]
    assert [i["id"] for i in data["list"]["items"]] == [item_id]  # control: listed
    assert data["packet_state"] == "ok" and data["packet"]["item"]["id"] == item_id
    assert collected == [False]
    # An item the list's window leaves out: the packet reads every item itself.
    collected.clear()
    inbox_page.item_page(home, "att-000000000000", with_packet=True)
    assert collected == [False, True]


def test_the_item_s_parts_are_the_readers_the_page_used(run_home, monkeypatch):
    """Each part is what the web UI's own reader gave before this change.
    Mutations: drop a part, or answer `report` from another date -> red."""
    from self_learn import attention_answers, workspace

    home, item_id = run_home
    got = reads.answer(home, _request(home, "inbox-item", {
        "item_id": item_id, "rows": True, "answered": True, "subject": "subj",
        "preview": {"text": "keep it", "draft_id": None, "option": None}, "report": True}))
    assert got["ok"] is True, got
    data = got["data"]
    assert set(data) == {"list", "rows", "answered", "successor", "answered_for_subject",
                         "preview", "report"}
    assert data["rows"] == workspace.rows(home, item_id)
    assert data["answered"] is None and data["successor"] is None  # listed
    assert data["answered_for_subject"] == attention_answers.answered_item(home, subject="subj")
    assert data["preview"] == json.loads(json.dumps(attention_answers.preview(
        home, item_id, text="keep it", draft_id=None)))
    assert data["report"] == {"date": "2026-10-25", "text": "# the 25th\n", "error": None}
    by_date = reads.answer(home, _request(home, "inbox-item", {
        "item_id": item_id, "list": False, "report_date": "2026-10-18"}))["data"]
    assert by_date == {"report": {"date": "2026-10-18", "text": "# the 18th\n", "error": None}}


def test_an_unlisted_item_names_its_answered_ask_or_its_successor(run_home, monkeypatch):
    """Mutations: look up the answered ask for a listed item -> red; look
    up the successor when the ask was found -> red."""
    from self_learn import attention_answers

    home, item_id = run_home
    asked: list[tuple] = []
    monkeypatch.setattr(attention_answers, "answered_item",
                        lambda h, item_id=None, subject=None: asked.append(("answered", item_id))
                        or ({"id": item_id, "options": []} if item_id == "att-0000000000aa" else None))
    monkeypatch.setattr(attention_answers, "ask_successor",
                        lambda h, i: asked.append(("successor", i)) or {"id": "att-0000000000cc"})
    listed = inbox_page.item_page(home, item_id, with_answered=True)
    assert (listed["answered"], listed["successor"], asked) == (None, None, [])
    found = inbox_page.item_page(home, "att-0000000000aa", with_answered=True)
    assert found["answered"] == {"id": "att-0000000000aa", "options": []} and found["successor"] is None
    assert asked == [("answered", "att-0000000000aa")]
    asked.clear()
    moved = inbox_page.item_page(home, "att-0000000000bb", with_answered=True)
    assert moved["answered"] is None and moved["successor"] == {"id": "att-0000000000cc"}
    assert asked == [("answered", "att-0000000000bb"), ("successor", "att-0000000000bb")]


def test_the_item_s_parts_are_as_forgiving_as_the_page_s_readers(run_home, monkeypatch):
    """A broken conversation file is an empty conversation, a broken
    preview says so, a broken answers index offers nothing. Mutation: let
    any of these raise -> the read fails, red."""
    from self_learn import attention_answers, workspace

    home, item_id = run_home

    def broken(*_a, **_k):
        raise OSError("gone")

    monkeypatch.setattr(workspace, "rows", broken)
    monkeypatch.setattr(attention_answers, "preview", broken)
    monkeypatch.setattr(attention_answers, "answered_item", lambda *a, **k: 1 / 0)
    got = reads.answer(home, _request(home, "inbox-item", {
        "item_id": "att-0000000000aa", "rows": True, "answered": True,
        "preview": {"text": "x", "draft_id": None, "option": None}}))
    assert got["ok"] is True, got
    data = got["data"]
    assert data["rows"] == [] and data["answered"] is None
    assert data["preview"]["problem"] == "how it would be recorded could not be read (gone)"
    assert data["preview"]["recorded_as"] is None


def test_a_malformed_item_id_builds_no_path(run_home, monkeypatch):
    """A malformed id reads as an empty conversation, no packet and no
    answered ask, and reaches neither the packet's builder nor the answers
    index. Mutation: drop the id check before `answered` -> the stand-in
    is reached, red."""
    from self_learn import attention_answers

    home, _ = run_home
    reached: list[str] = []
    monkeypatch.setattr(attention_packet, "build", lambda *a, **k: reached.append("build"))
    monkeypatch.setattr(attention_answers, "answered_item", lambda *a, **k: reached.append("answered"))
    monkeypatch.setattr(attention_answers, "ask_successor", lambda *a, **k: reached.append("successor"))
    got = reads.answer(home, _request(home, "inbox-item", {
        "item_id": "../../x", "rows": True, "packet": True, "answered": True}))
    assert got["ok"] is True, got
    data = got["data"]
    assert isinstance(data["list"], dict) and data["list"]["items"]  # control: the list was read
    assert data["rows"] == [] and data["packet_state"] == "unknown" and data["packet"] is None
    assert data["answered"] is None and data["successor"] is None
    assert reached == []


@pytest.mark.parametrize("args", [
    {},
    {"item_id": 7},
    {"item_id": "att-000000000000", "rows": "yes"},
    {"item_id": "att-000000000000", "list": False, "answered": True},
    {"item_id": "att-000000000000", "list": False, "report": True},
    {"item_id": "att-000000000000", "report": True, "report_date": "2026-10-25"},
    {"item_id": "att-000000000000", "preview": "hello"},
    {"item_id": "att-000000000000", "preview": {"text": "x", "extra": 1}},
    {"item_id": "att-000000000000", "preview": {"text": 7}},
    {"item_id": "att-000000000000", "subject": ["s"]},
    {"item_id": "att-000000000000", "brand_new": True},
])
def test_an_inbox_item_request_it_cannot_serve_is_a_bad_request(run_home, args):
    """Mutation: drop any one check -> that case answers, red."""
    home, _ = run_home
    got = reads.answer(home, _request(home, "inbox-item", args))
    assert got["ok"] is False and got["kind"] == wire.KIND_BAD_REQUEST and got["error"]


def test_the_read_command_prints_the_inbox_item_read(run_home, capsys):
    """`self-learn read inbox-item`, the fallback when no service answers.
    Mutation: leave the read out of `READS` -> the command refuses, red."""
    home, item_id = run_home
    args = {"item_id": item_id, "rows": True, "report": True}
    code, out, _err = _printed(capsys, "read", "inbox-item", "--args", json.dumps(args))
    assert code == 0
    printed = json.loads(out)
    got = reads.answer(home, _request(home, "inbox-item", args))
    assert _settled(printed) == _settled(got["data"])
    assert printed["report"]["text"] == "# the 25th\n"  # control


# ------------------------------------------------ the weekly report, host state


def test_the_weekly_report_read(run_home):
    """Mutations: build a path from an unchecked date -> the `..` case
    reads outside the folder, red; list the dates oldest first -> red."""
    home, _ = run_home
    latest = reads.answer(home, _request(home, "weekly-report"))["data"]
    assert latest == {"text": "# report\n\n## Hooks\n- none\n", "error": None,
                      "dates": ["2026-10-25", "2026-10-18"]}
    dated = reads.answer(home, _request(home, "weekly-report", {"date": "2026-10-18"}))["data"]
    assert dated["text"] == "# the 18th\n"
    (home / "secret-report.md").write_text("not a report", encoding="utf-8", newline="\n")
    for wrong in ("../secret", "2026-10-1", "2026-11-01"):
        got = reads.answer(home, _request(home, "weekly-report", {"date": wrong}))["data"]
        assert got["text"] is None and got["error"] == "no such report", wrong
    got = reads.answer(home, _request(home, "weekly-report", {"date": 20261018}))
    assert got["kind"] == wire.KIND_BAD_REQUEST


def test_no_report_yet_says_so(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    got = reads.answer(home, _request(home, "weekly-report"))["data"]
    assert got == {"text": None, "error": "no weekly report has been written yet", "dates": []}


def test_weekly_reader_adds_current_coverage_to_a_dated_report(run_home, monkeypatch):
    home, _ = run_home
    sentence = "Read 80 of 100 pieces. Missed 2 of 10 occasions checked."
    calls = []

    def summary(ledger, *, now=None, events=None):
        calls.append((ledger, now, events))
        return SimpleNamespace(coverage={"sentence": sentence, "read": 80})

    monkeypatch.setattr(states, "summary", summary)
    args = {"date": "2026-10-18", "detail": True}
    page = reads.answer(home, _request(home, "weekly-report", args))["data"]
    assert page["text"] == "# the 18th\n"
    shown = page["occasion_coverage"]
    assert shown["read"] == 80 and shown["sentence"].endswith("as of now: " + sentence)
    recent = reads.answer(home, _request(home, "weekly-report"))["data"]
    assert recent["text"].startswith("# report") and "occasion_coverage" not in recent
    missing = reads.answer(home, _request(home, "weekly-report", {**args, "date": "2026-10-01"}))["data"]
    assert missing["error"] == "no such report" and "occasion_coverage" not in missing
    assert calls == [(home, None, [])]

    def failed(*args, **kwargs):
        raise RuntimeError("summary unavailable")

    for broken in (failed, lambda *a, **kw: SimpleNamespace(coverage=None)):
        monkeypatch.setattr(states, "summary", broken)
        without = reads.answer(home, _request(home, "weekly-report", args))["data"]
        assert without["text"] == "# the 18th\n"
        assert "occasion_coverage" not in without


def test_host_state_returns_the_schedule_behind_the_sentence(tmp_path, monkeypatch):
    from self_learn import serve

    home = make_home(tmp_path)
    (home / "config.yaml").write_text("steward:\n  enabled: true\noverseer:\n  enabled: true\n", encoding="utf-8", newline="\n")
    cache = attention.cache_dir(home)
    now = time.time()
    monkeypatch.setattr(serve, "_due_or_hold", lambda *args: False)
    monkeypatch.setattr(serve, "_today_mine_target", lambda *args: now + 60)
    monkeypatch.setattr(serve, "_steward_next", lambda *args: (now + 120, "to retry its unfinished run"))

    def broken_preview(now):
        raise ValueError("bad schedule")

    monkeypatch.setattr(serve, "_overseer_target_for", broken_preview)
    serve._write_holds(cache, {"mine": {"at": now, "cause": "wedged"}})
    serve._run_tick(home, cache, now=now, pid=42, tick_secs=60)
    mine, steward = (serve._local_schedule_iso(now + delta) for delta in (60, 120))
    data = reads.answer(home, _request(home, "host-state"))["data"]
    assert data["next_job"] == (
        f"mine at {mine}; steward at {steward} to retry its unfinished run; "
        "overseer at held: ValueError: bad schedule; holding: mine (wedged)"
    )
    assert data["next"] == [
        {"job": "mine", "at": mine, "why": "wedged", "held": True},
        {"job": "steward", "at": steward, "why": "to retry its unfinished run", "held": False},
        {"job": "overseer", "at": None, "why": "ValueError: bad schedule", "held": True},
    ]
    with serve._RunningHeartbeat(cache, pid=42, job="worker", tick_secs=60):
        assert reads.answer(home, _request(home, "host-state"))["data"] == data


def test_host_state_keeps_the_schedule_during_the_second_job(tmp_path):
    from self_learn import serve

    home = make_home(tmp_path)
    cache = attention.cache_dir(home)
    cache.mkdir(parents=True, exist_ok=True)
    text, rows = serve._next_schedule(home, cache, time.time())
    assert len(rows) == 3 and rows[0]["at"]
    serve.write_heartbeat(cache, pid=42, next_job=text, next_runs=rows)
    serve.run_one_job(cache, serve.Job("mine", "miner-reader", lambda: None), home=home)
    with serve._RunningHeartbeat(cache, pid=42, job="worker", tick_secs=60):
        data = reads.answer(home, _request(home, "host-state"))["data"]
        assert data["next_job"] == "mine"
        assert data["next"] == rows


def test_host_state_gives_switched_off_jobs_no_time(tmp_path, monkeypatch):
    from self_learn import serve

    home = make_home(tmp_path)
    (home / "config.yaml").write_text(
        "miner:\n  enabled: false\nsteward:\n  enabled: false\noverseer:\n  enabled: false\n",
        encoding="utf-8", newline="\n",
    )
    monkeypatch.setattr(serve, "_due_or_hold", lambda *args: False)
    cache = attention.cache_dir(home)
    cache.mkdir(parents=True, exist_ok=True)
    serve._run_tick(home, cache, now=time.time(), pid=42, tick_secs=60)
    data = reads.answer(home, _request(home, "host-state"))["data"]
    assert data["next"] == [
        {"job": job, "at": None, "why": "switched off", "held": False}
        for job in ("mine", "steward", "overseer")
    ]
    assert data["next_job"] == "mine switched off; steward switched off; overseer switched off"


def test_a_stale_heartbeat_names_no_next_run(tmp_path, monkeypatch):
    """Gate r2 NIT B (moved here from the web UI's tests with the reader):
    a host that stopped leaves its heartbeat file; its next_job is no
    longer a promise. Mutation: drop the freshness check -> red."""
    from self_learn import serve

    home = make_home(tmp_path)
    cache = attention.cache_dir(home)
    cache.mkdir(parents=True, exist_ok=True)

    def beat(age: float) -> None:
        serve.heartbeat_path(cache).write_text(json.dumps(
            {"ts": time.time() - age, "tick_secs": 60, "next_job": "mine at 2026-11-02T03:31:00"}),
            encoding="utf-8", newline="\n")

    beat(5)
    got = reads.answer(home, _request(home, "host-state"))
    assert got["ok"] is True and got["data"]["next_job"] == "mine at 2026-11-02T03:31:00"  # control
    assert got["data"]["next"] == []  # old heartbeat
    beat(3600)
    stale = json.loads(serve.heartbeat_path(cache).read_text(encoding="utf-8"))
    stale["next"] = [{"job": "mine", "at": "2026-11-02T03:31:00", "why": None, "held": False}]
    serve.heartbeat_path(cache).write_text(json.dumps(stale), encoding="utf-8", newline="\n")
    data = reads.answer(home, _request(home, "host-state"))["data"]
    assert data["next_job"] is None and data["next"] == []


def test_the_sentinel_s_time_is_read_from_the_cache(tmp_path, monkeypatch):
    """Mutation: answer `sentinel_mtime` from anything but the file -> red."""
    from self_learn import sentinel

    home = make_home(tmp_path)
    assert reads.answer(home, _request(home, "host-state"))["data"]["sentinel_mtime"] is None
    path = sentinel.sentinel_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(sentinel.sentinel_line(), encoding="utf-8", newline="\n")
    got = reads.answer(home, _request(home, "host-state"))["data"]["sentinel_mtime"]
    assert got == pytest.approx(path.stat().st_mtime)
    assert reads.answer(home, _request(home, "host-state", {"x": 1}))["kind"] == wire.KIND_BAD_REQUEST


# ------------------------------------------------------------ read only


def test_the_inbox_reads_write_nothing_and_start_no_job(run_home, monkeypatch):
    """A read never writes to the ledger, locks or kicks a job, and a
    non-transcript packet creates no provenance cache file. Mutation: any
    of these reached from an inbox read -> red."""
    from self_learn import gitops, miner, provenance, serve

    home, item_id = run_home
    reached: list[str] = []
    for module, name in ((miner, "maybe_kick"), (serve, "request_poke"), (gitops, "commit_lock")):
        monkeypatch.setattr(module, name, lambda *a, _n=name, **k: reached.append(_n))
    before = sorted(p.relative_to(home).as_posix() for p in home.rglob("*") if ".git" not in p.parts)
    for name, args in (("inbox-item", {"item_id": item_id, "rows": True, "packet": True,
                                       "answered": True, "subject": "s", "report": True,
                                       "preview": {"text": "t", "draft_id": None, "option": None}}),
                       ("packet", {"item_id": item_id}), ("weekly-report", {}), ("host-state", {})):
        got = reads.answer(home, _request(home, name, args))
        assert got["ok"] is True, (name, got)
    after = sorted(p.relative_to(home).as_posix() for p in home.rglob("*") if ".git" not in p.parts)
    assert after == before and before  # control: the ledger has files
    assert reached == []
    assert not provenance._disk_path().exists()  # noqa: SLF001
