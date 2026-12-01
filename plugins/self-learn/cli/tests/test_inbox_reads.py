"""The inbox's reads (S-NEXT-host-reads-4, 02 §3a.10b): the host service
gathers what an inbox item's page shows (`inbox-item`, `packet`,
`weekly-report`, `host-state`), and the web UI only asks. The packet is
served only when it can be built from the ledger and the cache: one that
would quote an agent transcript, or read a file the item points at, is
refused with `command-only` before either is opened, and the client
starts `attention packet`, a process that can be stopped.

Each test names the mutation it was checked against.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

import pytest

from self_learn import attention, attention_packet, cli, inbox_page, reads, settings
from self_learn import reads_wire as wire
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
    }), encoding="utf-8")
    report = home / "overseer" / "latest-report.md"
    report.parent.mkdir(parents=True)
    report.write_text("# report\n\n## Hooks\n- none\n", encoding="utf-8")
    (home / "overseer" / "2026-10-25-report.md").write_text("# the 25th\n", encoding="utf-8")
    (home / "overseer" / "2026-10-18-report.md").write_text("# the 18th\n", encoding="utf-8")
    return home, attention.item_id("decided.overseer-run", "abcd1234")


class _Swept:
    """Stands in for everything that reads an agent transcript: the sweep
    of every harness store, and `refs`' resolving and excerpting. Records
    each use."""

    def __init__(self, monkeypatch):
        from self_learn import provenance, refs

        self.uses: list[str] = []
        for module, name in ((provenance, "sweep"), (refs, "resolve"), (refs, "excerpt")):
            monkeypatch.setattr(module, name, self._use(name))

    def _use(self, name):
        def used(*_a, **_k):
            self.uses.append(name)
            raise OSError(f"{name} is not to be reached by the service")
        return used


# ------------------------------------------------------------- the packet


def test_a_packet_that_quotes_a_transcript_is_left_to_the_command(tmp_path, monkeypatch):
    """The service never sweeps the transcripts: a packet whose statement
    names an agent transcript is refused `command-only` before any of it
    is read. Mutation: drop the `transcript:` guard in `_context` -> the
    service builds it and the sweep's stand-in is reached, red."""
    from test_attention_packet import _case_with_links, _now

    ledger, case_id, _stmt = _case_with_links(tmp_path, monkeypatch)
    item = attention._new_item(  # noqa: SLF001
        "ask.system-change", "q-oo7-binding", title="Bind it?", since=_now(), by="overseer",
        refs=["q-oo7-binding", case_id], question="Bind oo7-daemon to the session bus?",
    )
    monkeypatch.setattr(attention, "collect", lambda _home, **_k: [item])
    swept = _Swept(monkeypatch)
    # Control: the command's own build does reach a transcript for this item.
    built = attention_packet.build(ledger, item["id"])
    assert swept.uses and any(e["kind"] == "statement" for e in built["evidence"])
    swept.uses.clear()
    got = reads.answer(ledger, _request(ledger, "packet", {"item_id": item["id"]}))
    assert got["ok"] is False and got["kind"] == wire.KIND_COMMAND_ONLY
    assert f"self-learn attention packet {item['id']} --json" in got["error"]
    assert swept.uses == []
    page = inbox_page.item_page(ledger, item["id"], with_list=False, with_packet=True)
    assert (page["packet_state"], page["packet"]) == (inbox_page.PACKET_BY_COMMAND, None)
    assert swept.uses == []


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
    a huge file. Mutation: move the guard after `filter_look_at` (which
    stats each path) -> red."""
    from test_attention_packet import _synthetic

    home = make_home(tmp_path)
    named = tmp_path / "files" / "notes.txt"
    named.parent.mkdir(parents=True)
    named.write_text("notes\n", encoding="utf-8")
    item = _synthetic([str(named)], [])
    monkeypatch.setattr(attention, "collect", lambda _home, **_k: [item])
    looked: list[list] = []
    real = attention_packet.filter_look_at
    monkeypatch.setattr(attention_packet, "filter_look_at",
                        lambda h, paths: looked.append(list(paths)) or real(h, paths))
    attention_packet.build(home, item["id"])  # control: the command looks at it
    assert looked == [[str(named)]]
    looked.clear()
    assert inbox_page.packet(home, item["id"]) == (inbox_page.PACKET_BY_COMMAND, None, None)
    assert looked == []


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
    (home / "secret-report.md").write_text("not a report", encoding="utf-8")
    for wrong in ("../secret", "2026-10-1", "2026-11-01"):
        got = reads.answer(home, _request(home, "weekly-report", {"date": wrong}))["data"]
        assert got["text"] is None and got["error"] == "no such report", wrong
    got = reads.answer(home, _request(home, "weekly-report", {"date": 20261018}))
    assert got["kind"] == wire.KIND_BAD_REQUEST


def test_no_report_yet_says_so(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    got = reads.answer(home, _request(home, "weekly-report"))["data"]
    assert got == {"text": None, "error": "no weekly report has been written yet", "dates": []}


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
            encoding="utf-8")

    beat(5)
    got = reads.answer(home, _request(home, "host-state"))
    assert got["ok"] is True and got["data"]["next_job"] == "mine at 2026-11-02T03:31:00"  # control
    beat(3600)
    assert reads.answer(home, _request(home, "host-state"))["data"]["next_job"] is None


def test_the_sentinel_s_time_is_read_from_the_cache(tmp_path, monkeypatch):
    """Mutation: answer `sentinel_mtime` from anything but the file -> red."""
    from self_learn import sentinel

    home = make_home(tmp_path)
    assert reads.answer(home, _request(home, "host-state"))["data"]["sentinel_mtime"] is None
    path = sentinel.sentinel_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(sentinel.sentinel_line(), encoding="utf-8")
    got = reads.answer(home, _request(home, "host-state"))["data"]["sentinel_mtime"]
    assert got == pytest.approx(path.stat().st_mtime)
    assert reads.answer(home, _request(home, "host-state", {"x": 1}))["kind"] == wire.KIND_BAD_REQUEST


# ------------------------------------------------------------ read only


def test_the_inbox_reads_write_nothing_and_start_no_job(run_home, monkeypatch):
    """A read never writes, locks or kicks a job. Mutation: any of these
    reached from an inbox read -> red."""
    from self_learn import gitops, miner, provenance, serve

    home, item_id = run_home
    reached: list[str] = []
    for module, name in ((miner, "maybe_kick"), (serve, "request_poke"), (gitops, "commit_lock")):
        monkeypatch.setattr(module, name, lambda *a, _n=name, **k: reached.append(_n))
    saved: list[bool] = []
    real_saving = provenance.saving
    monkeypatch.setattr(provenance, "saving", lambda *a, **k: saved.append(True) or real_saving(*a, **k))
    before = sorted(p.relative_to(home).as_posix() for p in home.rglob("*") if ".git" not in p.parts)
    for name, args in (("inbox-item", {"item_id": item_id, "rows": True, "packet": True,
                                       "answered": True, "subject": "s", "report": True,
                                       "preview": {"text": "t", "draft_id": None, "option": None}}),
                       ("packet", {"item_id": item_id}), ("weekly-report", {}), ("host-state", {})):
        got = reads.answer(home, _request(home, name, args))
        assert got["ok"] is True, (name, got)
    after = sorted(p.relative_to(home).as_posix() for p in home.rglob("*") if ".git" not in p.parts)
    assert after == before and before  # control: the ledger has files
    assert reached == [] and saved == []
