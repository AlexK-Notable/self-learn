"""Service transcript admission and recovery, using only synthetic stores."""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from self_learn import attention, attention_packet, inbox_page, provenance as p, reads, reads_wire as wire, refs
from test_attention_packet import LESSON, _case_with_links, _now
from test_inbox_reads import _request, _settled, person  # noqa: F401
from test_provenance_senders import BRIEF, brief_file, harness, role, send_file, typed


@pytest.fixture
def packet_store(tmp_path, monkeypatch):
    home, case_id, _ = _case_with_links(tmp_path, monkeypatch)
    run_id = "run-bbbbbbbbbbbb"
    runs = home / "cases" / "runs"
    runs.mkdir(exist_ok=True)
    (runs / f"{run_id}.json").write_text(json.dumps({
        "actor": "steward", "run_id": run_id, "completed_at": _now(),
        "decided": [LESSON], "cases": {case_id: {"phase": "applied"}},
    }))
    root = tmp_path / "transcripts"
    path = next(root.rglob("*.jsonl"))
    path.write_text(json.dumps(typed(BRIEF, 10)) + "\n")
    return home, attention.item_id("decided.steward-run", run_id), root, path


def host(home, item):
    return reads.answer(home, _request(home, "packet", {"item_id": item}))


def command(item):
    run = subprocess.run([sys.executable, "-m", "self_learn.cli", "attention", "packet", item, "--json"],
                         check=True, capture_output=True, timeout=20)
    return json.loads(run.stdout)


def context(packet):
    return next(e["context"] for e in packet["evidence"] if e["kind"] == "statement")


@pytest.mark.parametrize("limit", ["bytes", "copies", "count", "parse-bytes", "deadline", "link"])
def test_large_packet_goes_to_command(packet_store, monkeypatch, tmp_path, limit):
    home, item, root, path = packet_store
    assert context(host(home, item)["data"]) == "user: " + BRIEF
    if limit == "bytes":
        monkeypatch.setattr(p, "QUOTE_BYTES", path.stat().st_size - 1)
    elif limit == "copies":
        copy = root / "other" / path.name
        copy.parent.mkdir()
        copy.write_bytes(path.read_bytes())
        monkeypatch.setattr(p, "QUOTE_BYTES", path.stat().st_size)
    elif limit in ("count", "parse-bytes"):
        (root / "first.jsonl").write_bytes(b"{}\n")
        (root / "second.jsonl").write_bytes(b"{}\n")
        monkeypatch.setattr(p, "SWEEP_FILES" if limit == "count" else "SWEEP_BYTES", 1 if limit == "count" else 5)
    elif limit == "deadline":
        monkeypatch.setattr(attention_packet, "CONTEXT_BUDGET_SECS", -1)
    else:
        outside = tmp_path / "external"
        path.rename(outside)
        path.symlink_to(outside)
    assert host(home, item)["kind"] == wire.KIND_COMMAND_ONLY
    if limit in ("count", "parse-bytes"):
        # The first refusal can warm individual completed files.
        for changed in ("first.jsonl", "second.jsonl"):
            (root / changed).write_text("{}\n{}\n")
    assert inbox_page.item_page(home, item, with_list=False, with_packet=True)["packet_state"] == "command"
    assert context(command(item)) == "user: " + BRIEF


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO")
@pytest.mark.parametrize("location", ["sender", "quoted", "during-open"])
def test_fifo_releases_the_service_thread(packet_store, monkeypatch, location):
    home, item, root, path = packet_store
    assert context(host(home, item)["data"]) == "user: " + BRIEF
    pipe = root / "sender.jsonl" if location == "sender" else path

    def install_fifo():
        pipe.unlink(missing_ok=True)
        os.mkfifo(pipe)

    if location == "during-open":
        original = p.fsops.open_regular

        def replace(target, **kwargs):
            if target == pipe:
                install_fifo()
            return original(target, **kwargs)

        monkeypatch.setattr(p.fsops, "open_regular", replace)
    else:
        install_fifo()
    result = []
    thread = threading.Thread(target=lambda: result.append(host(home, item)), daemon=True)
    thread.start()
    thread.join(timeout=3)
    try:
        assert not thread.is_alive(), "a service thread is waiting for a FIFO writer"
        assert result[0]["kind"] == wire.KIND_COMMAND_ONLY
    finally:
        if thread.is_alive():
            # Release a regressed blocking open before returning from this test.
            fd = os.open(pipe, os.O_RDWR | os.O_NONBLOCK)
            os.close(fd)
            thread.join(timeout=3)


def test_warm_saved_index_and_two_changed_files_equal_command(packet_store, monkeypatch):
    home, item, root, _ = packet_store
    changing = [root / f"{i}.jsonl" for i in range(6)]
    for path in changing:
        path.write_text("{}\n")
    p.forget()
    monkeypatch.setattr(p, "SWEEP_FILES", 2)
    # A concurrent saver can leave the service's partial warmup dirty.
    with p._SAVE_LOCK:
        assert host(home, item)["kind"] == wire.KIND_COMMAND_ONLY
    assert p._DISK.dirty
    expected = command(item)  # warms the shared file in another interpreter
    assert context(expected) == "user: " + BRIEF
    for path in changing[:2]:
        path.write_text("{}\n{}\n")
    parsed = []
    original = p._file_sends

    def parse(path, *args):
        parsed.append(path)
        return original(path, *args)

    monkeypatch.setattr(p, "_file_sends", parse)
    assert _settled(host(home, item)["data"]) == _settled(expected)
    assert parsed == changing[:2]


def test_locked_hermes_is_retried_in_the_same_service(packet_store, tmp_path):
    home, item, root, _ = packet_store
    db = harness(tmp_path, "hermes", f'hc send worker "{BRIEF}"', tmp_path) / "state.db"
    config = home / "config.yaml"
    config.write_text(config.read_text().replace(str(root), os.pathsep.join((str(root), str(db.parent)))))
    with sqlite3.connect(db) as writer:
        writer.execute("BEGIN EXCLUSIVE")
        assert context(host(home, item)["data"]) == "user: " + BRIEF
    fresh = command(item)
    assert context(fresh) == "agent: " + BRIEF
    assert _settled(host(home, item)["data"]) == _settled(fresh)


def test_hermes_store_limit_and_retention(tmp_path, monkeypatch):
    roots = [harness(tmp_path / name, "hermes", f'hc send worker "{BRIEF}"', tmp_path)
             for name in ("first", "second")]
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    assert all(len(p.sweep([root])) == 1 for root in roots)
    assert list(p._HERMES_CACHE) == [str(roots[-1] / "state.db")]
    monkeypatch.setattr(p, "HERMES_BYTES", 1)
    with pytest.raises(p.NotSmall):
        p.sweep(roots, budget=p.PacketBudget(time.monotonic() + 5))
    assert len(p.sweep(roots)) == 2


def test_a_failed_brief_is_retried_without_restarting(tmp_path, monkeypatch):
    path = brief_file(tmp_path)
    root = send_file(tmp_path, f'hc send worker "$(cat \'{path}\')"')
    original = p.fsops.open_regular
    failed = []

    def fail(target, **kwargs):
        if target == path:
            failed.append(target)
            raise OSError("brief temporarily unavailable")
        return original(target, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(p.fsops, "open_regular", fail)
        with p.saving():
            assert role(root) == "user" and failed == [path]
    assert role(root) == "agent"


def test_enumeration_prunes_vanished_files_and_old_roots(tmp_path):
    first, second = (tmp_path / name for name in ("first", "second"))
    for root in (first, second):
        root.mkdir()
        (root / "live.jsonl").write_text("{}\n")
    gone = second / "old.jsonl"
    gone.write_text("{}\n")
    p.sweep([first, second])
    assert set(p._CACHE) == {str(first / "live.jsonl"), str(second / "live.jsonl"), str(gone)}
    gone.unlink()
    assert set(p._DISK.entries) == set(p._CACHE)
    p.sweep([second], budget=p.PacketBudget(time.monotonic() + 5))
    assert set(p._CACHE) == {str(second / "live.jsonl")}
    assert set(p._DISK.entries) == set(p._CACHE)


def test_invalid_session_is_missing_before_search(packet_store, monkeypatch):
    _, _, root, path = packet_store
    seen = []
    search = refs._session_files

    def called(*args, **kwargs):
        seen.append(args[0])
        return search(*args, **kwargs)

    monkeypatch.setattr(refs, "_session_files", called)
    ref = refs.resolve(path.stem, roots=[root])
    checked = []
    is_file = Path.is_file

    def check_file(target):
        checked.append(target)
        return is_file(target)

    monkeypatch.setattr(Path, "is_file", check_file)
    assert seen == [path.stem] and refs.locate(ref, roots=[root]) == path
    assert checked == [path]
    from dataclasses import replace

    for session in ("prefix/name", "prefix\\name", ".", "..", str(path), "\0"):
        with pytest.raises(refs.RefError):
            refs.resolve(session, roots=[root])
        with pytest.raises(refs.RefError):
            refs.locate(replace(ref, session=session, _path=None), roots=[root])
    assert seen == [path.stem] and checked == [path]


def test_one_sweep_for_all_excerpt_neighbors(packet_store, monkeypatch):
    _, _, root, path = packet_store
    path.write_text("".join(json.dumps(typed(str(i), i)) + "\n" for i in range(5)))
    ref = refs.resolve(path.stem, 3, roots=[root])
    calls = []
    sweep = p.sweep

    def counted(*args, **kw):
        calls.append(1)
        return sweep(*args, **kw)

    monkeypatch.setattr(p, "sweep", counted)
    assert [r.role for r, _ in refs.excerpt(ref, roots=[root])] == ["user"] * 5
    assert calls == [1]


def test_opened_descriptor_decides_the_charge(packet_store, monkeypatch):
    home, item, _, path = packet_store
    assert context(host(home, item)["data"]) == "user: " + BRIEF
    size = path.stat().st_size
    monkeypatch.setattr(p, "QUOTE_BYTES", size)
    original = p.fsops.open_regular

    def grow(target, **kwargs):
        if target == path:
            with path.open("ab") as fh:
                fh.write(b"\n")
        return original(target, **kwargs)

    monkeypatch.setattr(p.fsops, "open_regular", grow)
    assert host(home, item)["kind"] == wire.KIND_COMMAND_ONLY


def test_sweep_stops_between_cache_misses(packet_store, monkeypatch):
    _, _, root, _ = packet_store
    for i in range(3):
        (root / f"{i}.jsonl").write_text("{}\n")
    budget = p.PacketBudget(time.monotonic() + 5)
    parsed = []
    parse = p._file_sends

    def expire(path, *args):
        found = parse(path, *args)
        parsed.append(path)
        budget.deadline = 0
        return found

    monkeypatch.setattr(p, "_file_sends", expire)
    with pytest.raises(p.NotSmall):
        p.sweep([root], budget=budget)
    assert len(parsed) == 1


def test_queued_request_rechecks_the_running_code(packet_store, monkeypatch):
    home, item, _, _ = packet_store
    listener = reads.start(home)
    assert listener is not None
    checked = threading.Event()
    stale = False

    def changed():
        value = stale
        checked.set()
        return value

    monkeypatch.setattr(reads, "code_is_stale", changed)
    try:
        assert wire.ask(home, "packet", {"item_id": item}).data["item"]["id"] == item
        for _ in range(reads.MAX_PACKETS_AT_ONCE):
            listener.packet_turns.acquire()
        checked.clear()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            with wire.address(listener.path) as address:
                assert address is not None
                client.connect(address)
            client.sendall(wire.encode(_request(home, "packet", {"item_id": item})))
            assert checked.wait(3)
            stale = True
            listener.packet_turns.release()
            reply = json.loads(wire.read_line(client, wire.MAX_ANSWER_BYTES))
            assert reply["kind"] == wire.KIND_STALE_CODE
    finally:
        listener.close()


def test_cold_case_packet_imports_no_more_package_modules(packet_store):
    home, _, _, _ = packet_store
    case = next((home / "cases").glob("*/*.md"))
    original = case.read_text()
    edited = original.replace("it changes the user's desktop", "the owner edited this")
    assert edited != original
    case.write_text(edited)
    probe = """
import json, sys
from pathlib import Path
from self_learn import reads
reads._load_readers()
before = set(sys.modules)
from self_learn import attention, inbox_page
home = Path(sys.argv[1])
item = next(i for i in attention.collect(home, all_items=True) if i['kind'] == 'conflict.case-tampered')
state, packet, error = inbox_page.packet(home, item['id'])
assert state == 'ok', (state, error)
assert packet['case_edit']['decided']['commit']
assert any(e.get('context') for e in packet['evidence'])
print(json.dumps(sorted(m for m in sys.modules.keys() - before if m.startswith('self_learn.'))))
"""
    run = subprocess.run([sys.executable, "-c", probe, str(home)], capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout) == []


def test_service_writes_sweep_and_sqlite_sidecars_outside_the_ledger(packet_store, tmp_path):
    import hashlib

    home, item, root, _ = packet_store
    db = harness(tmp_path, "hermes", f'hc send worker "{BRIEF}"', tmp_path) / "state.db"
    writer = sqlite3.connect(db)
    try:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    finally:
        writer.close()
    config = home / "config.yaml"
    config.write_text(config.read_text().replace(str(root), os.pathsep.join((str(root), str(db.parent)))))

    def snapshot():
        return {f.relative_to(home): hashlib.sha256(f.read_bytes()).digest()
                for f in home.rglob("*") if ".git" not in f.parts and f.is_file()}

    before = snapshot()
    assert Path("config.yaml") in before
    assert list(db.parent.iterdir()) == [db]
    p.forget()
    assert context(host(home, item)["data"]) == "agent: " + BRIEF
    assert json.loads(p._disk_path().read_text())["files"]
    assert {f.name for f in db.parent.iterdir()} == {"state.db", "state.db-wal", "state.db-shm"}
    assert snapshot() == before


def test_served_ledger_uses_the_process_effective_transcript_roots(packet_store, monkeypatch):
    home, _, root, _ = packet_store
    monkeypatch.setenv("SELF_LEARN_TRANSCRIPT_ROOTS", "ordinary")
    assert refs.transcript_roots(home) == [root]
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_REFS_TRANSCRIPT_ROOTS", "~/override")
    assert refs.transcript_roots(home) == [Path("~/override").expanduser()]


def test_saved_index_budget_is_checked_before_decoding(packet_store, monkeypatch):
    home, item, _, _ = packet_store
    assert context(command(item)) == "user: " + BRIEF
    size = p._disk_path().stat().st_size
    assert size > 0
    monkeypatch.setattr(p, "SAVED_INDEX_BYTES", size - 1)
    p._CACHE.clear()
    p._DISK.loaded = False
    assert host(home, item)["kind"] == wire.KIND_COMMAND_ONLY


def test_external_sender_link_is_checked_even_on_a_warm_hit(packet_store, tmp_path):
    home, item, root, _ = packet_store
    external = tmp_path / "separate-store.jsonl"
    external.write_text("{}\n")
    link = root / "sender.jsonl"
    link.symlink_to(external)
    assert context(command(item)) == "user: " + BRIEF
    assert str(link) in json.loads(p._disk_path().read_text())["files"]
    assert host(home, item)["kind"] == wire.KIND_COMMAND_ONLY


def test_grant_and_quoted_statement_share_one_packet(packet_store):
    from self_learn import statements

    home, item_id, _, _ = packet_store
    item = next(i for i in attention.collect(home, all_items=True) if i["id"] == item_id)
    stmt = statements.list_statements(home)[0]
    item["_grant_use"] = {"statement": stmt["id"], "verb": "sample"}
    packet = attention_packet.build(home, item_id, items=[item], bounded=True)
    assert any(e["kind"] == "grant" and e["verbatim"] == stmt["verbatim"] for e in packet["evidence"])
    assert context(packet) == "user: " + BRIEF


def test_hermes_link_uses_the_opened_databases_wal(tmp_path):
    root = harness(tmp_path, "hermes", f'hc send worker "{BRIEF}"', tmp_path)
    link = root / "state.db"
    database = link.rename(root / "messages.db")
    link.symlink_to(database)
    writer = sqlite3.connect(database)
    try:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        writer.execute("PRAGMA wal_autocheckpoint=0")
        assert len(p.sweep([root], budget=p.PacketBudget(time.monotonic() + 5))) == 1
        stamp = p._db_stamp(database)
        writer.execute("DELETE FROM messages")
        writer.commit()
        assert p._db_stamp(database) == stamp
        assert database.with_name(database.name + "-wal").stat().st_size > 0
        assert len(p.sweep([root], budget=p.PacketBudget(time.monotonic() + 5))) == 0
    finally:
        writer.close()
