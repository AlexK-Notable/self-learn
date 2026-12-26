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
from contextlib import closing
from pathlib import Path

import pytest

import _test_platform as requires
from self_learn import attention, attention_packet, inbox_page, provenance as p, reads, reads_wire as wire, refs
from test_attention_packet import LESSON, _case_with_links, _now
from test_inbox_reads import _request, _settled, person  # noqa: F401
from test_provenance import write
from test_provenance_senders import BRIEF, bash, brief_file, harness, role, send_file, typed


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
    assert host(home, item)["kind"] == wire.KIND_COMMAND_ONLY
    assert not p._DISK.dirty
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
    with closing(sqlite3.connect(db)) as writer, writer:
        writer.execute("BEGIN EXCLUSIVE")
        assert host(home, item).get("kind") == wire.KIND_COMMAND_ONLY
    fresh = command(item)
    assert context(fresh) == "agent: " + BRIEF
    assert _settled(host(home, item)["data"]) == _settled(fresh)
    with closing(sqlite3.connect(db)) as writer, writer:
        writer.execute("BEGIN EXCLUSIVE")
        assert context(host(home, item)["data"]) == "agent: " + BRIEF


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


def test_enumeration_prunes_only_completed_roots_in_ram(tmp_path, monkeypatch):
    first, second = (tmp_path / name for name in ("first", "second"))
    for root in (first, second):
        root.mkdir()
        (root / "live.jsonl").write_text("{}\n")
    gone = second / "old.jsonl"
    gone.write_text("{}\n")
    p.sweep([first, second])
    assert set(p._CACHE) == {str(first / "live.jsonl"), str(second / "live.jsonl"), str(gone)}
    gone.unlink()
    lstat = Path.lstat
    def unlocked(path):
        assert not p._DISK_LOCK._is_owned()
        return lstat(path)
    monkeypatch.setattr(Path, "lstat", unlocked)
    assert set(p._DISK.entries) == set(p._CACHE)
    p.sweep([second], budget=p.PacketBudget(time.monotonic() + 5))
    assert set(p._CACHE) == {str(first / "live.jsonl"), str(second / "live.jsonl")}
    (second / "live.jsonl").unlink()
    second.rmdir()
    p.sweep([second], budget=budget())
    assert set(p._CACHE) == {str(first / "live.jsonl")}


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


@requires.unix_socket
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
    talk = home / "user-discussions" / "disc-00000000.jsonl"
    talk.parent.mkdir()
    talk.write_text('{"op": "start", "at": "2026-01-01T00:00:00Z", "about": {"kind": "all", "ref": null, "text": "All"}}\n')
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
record = sys.argv[2]
requests = {
    'attention': {}, 'list': {}, 'status': {}, 'report': {}, 'mine-status': {}, 'config': {},
    'rule-use': {},
    'locate': {'record_id': record}, 'record': {'record_id': record},
    'lessons': {'record_ids': [record], 'records': True, 'next': True}, 'buckets': {},
    'bucket': {'scope': 'user', 'name': 'unbucketed', 'queue': True, 'lesson_ids': [record]},
    'packet': {'item_id': item['id']}, 'inbox-item': {'item_id': item['id'], 'packet': True, 'rows': True},
    'weekly-report': {'detail': True}, 'host-state': {},
    'library': {}, 'host-add-info': {'scope': 'project', 'name': 'example'}, 'decisions': {},
    'nightly-run': {'run_id': 'run-bbbbbbbbbbbb'}, 'case-reason': {'case_id': item['subject']},
    'weekly-archive': {}, 'summary-state': {'kind': 'overseer-report', 'ref': 'latest'},
    'health-detail': {}, 'nightly-week': {}, 'job-days': {}, 'user-model': {}, 'user-findings': {},
    'user-discussion': {'id': 'disc-00000000'},
}
assert set(requests) == set(reads.READS)
for name, args in [*requests.items(), ('status', {'fast': True})]:
    reply = reads.answer_without_upkeep(home, {'v': reads.wire.VERSION, 'home': str(home), 'read': name, 'args': args})
    assert reply['ok'], (name, reply)
new = sorted(m for m in sys.modules.keys() - before if m.startswith('self_learn.'))
print(json.dumps(new))
"""
    run = subprocess.run([sys.executable, "-c", probe, str(home), LESSON], capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout) == []


def test_service_can_create_sqlite_sidecars_outside_the_ledger(packet_store, tmp_path):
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
    # SQLite creates the WAL during its first read. Refuse that changing view.
    assert host(home, item)["kind"] == wire.KIND_COMMAND_ONLY
    assert context(host(home, item)["data"]) == "agent: " + BRIEF
    assert not p._disk_path().exists()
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
    def no_decode(*args, **kwargs):
        pytest.fail("oversized saved index decoded")
    monkeypatch.setattr(p, "_decode_index", no_decode)
    assert context(host(home, item)["data"]) == "user: " + BRIEF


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
        writer.execute("SELECT count(*) FROM messages").fetchone()  # materialise the WAL before admission
        assert len(p.sweep([root], budget=p.PacketBudget(time.monotonic() + 5))) == 1
        stamp = p._db_stamp(database)
        writer.execute("DELETE FROM messages")
        writer.commit()
        assert p._db_stamp(database) == stamp
        assert database.with_name(database.name + "-wal").stat().st_size > 0
        assert len(p.sweep([root], budget=p.PacketBudget(time.monotonic() + 5))) == 0
    finally:
        writer.close()


def budget():
    return p.PacketBudget(time.monotonic() + 8)


def test_bad_transcript_root_is_a_context_problem(packet_store, monkeypatch):
    home, item, _, _ = packet_store
    assert context(host(home, item)["data"])
    def failed(_home):
        raise RuntimeError("cannot expand this user")
    monkeypatch.setattr(refs, "transcript_roots", failed)
    full = attention_packet.build(home, item)
    assert context(full) is None
    reply = host(home, item)
    assert reply.get("kind") == wire.KIND_COMMAND_ONLY or _settled(reply["data"]) == _settled(full)


@pytest.mark.parametrize("bounded", [False, True])
def test_a_changing_repeated_brief_preserves_other_sends(tmp_path, monkeypatch, bounded):
    good = brief_file(tmp_path)
    changing = tmp_path / "changing"
    root = tmp_path / "sessions"
    log = write(root, "sender", [bash(f'hc send worker "$(cat \'{path}\')"', 8)
                                 for path in (good, changing, changing)])
    p.forget()
    fingerprint = p._fingerprint
    visits = []
    def race(path):
        if path == changing:
            visits.append(path)
            return fingerprint(good) if len(visits) == 2 else None
        return fingerprint(path)
    with monkeypatch.context() as patch:
        patch.setattr(p, "_fingerprint", race)
        current = budget() if bounded else None
        with p.saving():
            if bounded:
                with pytest.raises(p.NotSmall):
                    p.sweep([root], budget=current)
            else:
                assert refs.role_of(typed(BRIEF, 10), sent=p.sweep([root])) == "agent"
        assert len(visits) >= 2
        assert str(log) not in p._CACHE and str(log) not in p._DISK.entries
    assert role(root) == "agent"


def test_failed_nested_listing_preserves_the_entire_store(tmp_path, monkeypatch):
    root = tmp_path / "root"
    nested = root / "nested"
    nested.mkdir(parents=True)
    gone = root / "gone.jsonl"
    unseen = nested / "unseen.jsonl"
    gone.touch()
    unseen.touch()
    with p.saving():
        p.sweep([root])
    before = set(json.loads(p._disk_path().read_text())["files"])
    assert before == {str(gone), str(unseen)}
    gone.unlink()
    scan = os.scandir
    faults = []
    def fail(path):
        if Path(path) == nested:
            faults.append(path)
            raise OSError("unavailable")
        return scan(path)
    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", fail)
        with pytest.raises(p.NotSmall):
            p.sweep([root], budget=budget())
        assert faults and set(p._CACHE) == before
    p.sweep([root], budget=budget())
    assert set(p._CACHE) == {str(unseen)}
    assert set(json.loads(p._disk_path().read_text())["files"]) == before


@pytest.mark.skipif(os.name != "posix", reason="POSIX open flags")
def test_admitted_file_open_flags_and_cache_precheck(tmp_path, monkeypatch):
    file = tmp_path / "regular"
    file.write_bytes(b"{}")
    real_open = os.open
    flags = []
    def record(path, mode, *args, **kwargs):
        flags.append(mode)
        return real_open(path, mode, *args, **kwargs)
    monkeypatch.setattr(os, "open", record)
    with p.packet_file(file, [tmp_path], budget(), quote=True) as (stream, _):
        assert stream.read() == b"{}"
    with os.fdopen(p.fsops.open_regular(file, policy="provenance"), "rb") as stream:
        assert stream.read() == b"{}"
    assert flags[-1] & os.O_NOCTTY
    required = os.O_NOFOLLOW | os.O_NOCTTY | os.O_NONBLOCK | os.O_CLOEXEC
    assert flags[0] & required == required
    count = len(flags)
    p._readonly_entries(file, p._stat_fingerprint(file.lstat()), 0)
    assert len(flags) == count + 1
    assert flags[-1] & required == required
    link = tmp_path / "sends.json"
    link.symlink_to(file)
    calls = len(flags)
    assert p._readonly_entries(link, p._stat_fingerprint(link.lstat()), 0) == {}
    assert len(flags) == calls


def test_dangling_hermes_sidecar_is_refused(tmp_path):
    root = harness(tmp_path, "hermes", f'hc send worker "{BRIEF}"', tmp_path)
    assert len(p.sweep([root], budget=budget())) == 1
    (root / "state.db-shm").symlink_to(tmp_path / "absent")
    with pytest.raises(p.NotSmall):
        p.sweep([root], budget=budget())


def test_hermes_budget_is_shared_across_stores(tmp_path, monkeypatch):
    roots = [harness(tmp_path / name, "hermes", f'hc send worker "{BRIEF}"', tmp_path)
             for name in ("first", "second")]
    monkeypatch.setattr(p, "HERMES_BYTES", (roots[0] / "state.db").stat().st_size)
    assert len(p.sweep(roots[:1], budget=budget())) == 1
    with pytest.raises(p.NotSmall):
        p.sweep(roots, budget=budget())


def test_bounded_sender_extraction_limits_count_and_text(tmp_path, monkeypatch):
    root = tmp_path / "senders"
    for name in ("one", "two"):
        write(root, name, [bash(f'hc send worker "{BRIEF}"', 8)])
    assert len(p.sweep([root])) == 2
    for metric, cap in (("SEND_COUNT", 1), ("SEND_CHARS", len(BRIEF))):
        p.forget()
        with monkeypatch.context() as patch:
            patch.setattr(p, metric, cap, raising=False)
            with pytest.raises(p.NotSmall):
                p.sweep([root], budget=budget())


def test_only_one_transcript_packet_can_build(packet_store, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    home, item, _, _ = packet_store
    original = refs.TranscriptRead.lines
    entered, release = threading.Event(), threading.Event()
    def slow(reader, path):
        if not entered.is_set():
            entered.set()
            assert release.wait(10)
        return original(reader, path)
    monkeypatch.setattr(refs.TranscriptRead, "lines", slow)
    monkeypatch.setattr(attention_packet, "CONTEXT_BUDGET_SECS", 0.6)
    plain = attention._new_item("ask.system-change", "q-plain", title="Ledger only", since=_now(), by="overseer")
    items = attention.collect(home, all_items=True) + [plain]
    monkeypatch.setattr(attention, "collect", lambda *a, **k: items)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(host, home, item)
        try:
            assert entered.wait(3)
            assert host(home, plain["id"])["data"]["item"]["id"] == plain["id"]
            assert host(home, item).get("kind") == wire.KIND_BUSY
            assert reads.answer(home, _request(home, "inbox-item", {"list": False, "packet": True,
                                                                   "item_id": item})).get("kind") == wire.KIND_BUSY
        finally:
            release.set()
        first.result(timeout=3)
    assert context(host(home, item)["data"])


@requires.unix_socket
@pytest.mark.parametrize("elapsed", [1.0, 2.1])
def test_listener_replies_after_the_transcript_turn_is_granted(packet_store, monkeypatch, elapsed):
    from concurrent.futures import ThreadPoolExecutor
    home, item, _, _ = packet_store
    lock = threading.Lock()
    waiting = threading.Event()

    class ObservedTurn:
        def acquire(self, *args, **kwargs):
            waiting.set()
            return lock.acquire(*args, **kwargs)

        release = lock.release

    monkeypatch.setattr(attention_packet, "_TRANSCRIPT_TURN", ObservedTurn())
    from types import SimpleNamespace
    now, version = 10.0, "initial"
    monkeypatch.setattr(reads, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(reads, "_code_now", lambda: version)
    monkeypatch.setattr(reads, "_files_now", lambda: version)
    listener = reads.start(home)
    assert listener is not None

    def request():
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            with wire.address(listener.path) as address:
                client.connect(address)
            client.sendall(wire.encode(_request(home, "packet", {"item_id": item})))
            return json.loads(wire.read_line(client, wire.MAX_ANSWER_BYTES))

    try:
        assert context(request()["data"])
        with ThreadPoolExecutor(1) as pool:
            with lock:
                waiting.clear()
                task = pool.submit(request)
                assert waiting.wait(3)
                # A non-waiting reader would already have returned busy.
                from concurrent.futures import TimeoutError
                with pytest.raises(TimeoutError):
                    task.result(timeout=0.05)
                version = "landed"
                now += elapsed
            answer = task.result(timeout=4)
            if elapsed >= 2:
                assert answer.get("kind") == wire.KIND_STALE_CODE
            else:
                assert context(answer["data"])
    finally:
        listener.close()


def test_transient_brief_stat_failure_keeps_the_other_brief(tmp_path, monkeypatch):
    good = brief_file(tmp_path)
    other = tmp_path / "other"
    other.write_text("the other agent brief")
    root = tmp_path / "store"
    log = write(root, "both", [bash(f'hc send worker "$(cat \'{path}\')"', 8) for path in (good, other)])
    assert role(root, "the other agent brief") == "agent"
    stat = Path.stat
    def failed(path, *args, **kwargs):
        if path == other:
            raise PermissionError("brief temporarily inaccessible")
        return stat(path, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", failed)
        with pytest.raises(p.NotSmall):
            p.sweep([root], budget=budget())
        index = p.sweep([root])
        assert refs.role_of(typed(BRIEF, 10), sent=index) == "agent"
        assert refs.role_of(typed("the other agent brief", 10), sent=index) == "user"
        assert str(log) not in p._CACHE
    assert role(root, "the other agent brief") == "agent"


@pytest.mark.parametrize("change", ["brief", "sender", "expanded-text"])
def test_changing_sender_or_brief_returns_to_command(tmp_path, monkeypatch, change):
    brief = brief_file(tmp_path)
    root = send_file(tmp_path, f'hc send worker "$(cat \'{brief}\')"')
    assert role(root) == "agent"
    p.forget()
    original = p.fsops.open_regular
    def replace(path, **kwargs):
        if path == brief:
            copy = tmp_path / "copy"
            copy.write_bytes(brief.read_bytes())
            copy.replace(brief)
        return original(path, **kwargs)
    log = next(root.rglob("*.jsonl"))
    rows = p.packet_rows
    def changed(*args):
        yield from rows(*args)
        log.touch()
    with monkeypatch.context() as patch:
        if change == "brief":
            patch.setattr(p.fsops, "open_regular", replace)
        elif change == "sender":
            patch.setattr(p, "packet_rows", changed)
        else:
            patch.setattr(p, "SEND_COUNT", 1)  # one raw send plus its expanded text
        with pytest.raises(p.NotSmall):
            if change == "sender":
                refs.TranscriptRead([root], budget()).lines(log)
            else:
                p.sweep([root], budget=budget())
    assert role(root) == "agent"


@pytest.mark.parametrize("race", ["alias", "identity", "unknown-wal"])
def test_hermes_checks_the_database_it_queries(tmp_path, monkeypatch, race):
    root = harness(tmp_path, "hermes", f'hc send worker "{BRIEF}"', tmp_path)
    configured = root / "state.db"
    admitted = configured.rename(root / "admitted.db")
    configured.symlink_to(admitted)
    assert role(root) == "agent"
    query, original_stat = p._read_hermes_sends, Path.stat
    def swapped(path, budget):
        assert path == admitted
        with monkeypatch.context() as patch:
            # SQLite must receive the admitted name without resolving it again.
            patch.setattr(Path, "resolve", lambda *_: pytest.fail("second resolution during query"))
            result = query(path, budget)
        if race == "alias":
            configured.unlink()
            configured.symlink_to(admitted.with_suffix(".other"))
        else:
            copy = admitted.with_suffix(".new")
            copy.write_bytes(admitted.read_bytes())
            copy.replace(admitted)
        return result
    def unavailable(path, *args, **kwargs):
        if path.name.endswith("-wal"):
            raise PermissionError("WAL metadata unavailable")
        return original_stat(path, *args, **kwargs)
    with monkeypatch.context() as patch:
        if race != "unknown-wal":
            p._HERMES_CACHE.clear()
            patch.setattr(p, "_read_hermes_sends", swapped)
        else:
            with closing(sqlite3.connect(admitted)) as writer, writer:
                writer.execute("PRAGMA journal_mode=WAL")
                patch.setattr(Path, "stat", unavailable)
                assert role(root) == "agent"
                writer.execute("DELETE FROM messages")
                writer.commit()
                assert role(root) == "user"
        with pytest.raises(p.NotSmall):
            p.sweep([root], budget=budget())
    assert role(root) == ("agent" if race == "identity" else "user")


@pytest.mark.parametrize("failed_open", [1, 2])
def test_full_reader_retries_a_brief_and_keeps_successes(tmp_path, monkeypatch, failed_open):
    brief = brief_file(tmp_path)
    root = tmp_path / "senders"
    log = write(root, "sender", [bash(f'hc send worker "$(cat \'{brief}\')"', at) for at in (7, 8)])
    assert role(root) == "agent" and str(log) in p._CACHE and str(log) in p._DISK.entries
    p.forget()
    opens = []
    original = p.fsops.open_regular
    def flaky(path, **kwargs):
        if path == brief:
            opens.append(path)
            if len(opens) == failed_open:
                raise PermissionError("temporary brief failure")
        return original(path, **kwargs)
    monkeypatch.setattr(p.fsops, "open_regular", flaky)
    with p.saving():
        assert role(root) == "agent"
    assert opens == [brief, brief]
    assert str(log) not in p._CACHE and str(log) not in p._DISK.entries


@pytest.mark.parametrize("fault", ["open", "read", "decode", "changed-decode"])
def test_unread_brief_refuses_and_rechecks_its_fingerprint(tmp_path, monkeypatch, fault):
    brief = brief_file(tmp_path)
    root = send_file(tmp_path, f'hc send worker "$(cat \'{brief}\')"')
    assert role(root) == "agent"
    p.forget()
    if fault == "decode":
        brief.write_bytes(b"\xff")
    samples = []
    brief_fd = None
    fingerprint, original, fstat = p._fingerprint, p.fsops.open_regular, os.fstat
    def sample(path):
        result = fingerprint(path)
        if path == brief:
            samples.append(result)
        return result
    def fail(path, **kwargs):
        nonlocal brief_fd
        if path == brief:
            if fault == "open":
                raise PermissionError("try again later")
            if fault == "read":
                return os.open(path, os.O_WRONLY)  # read(2) fails on this descriptor
            brief_fd = original(path, **kwargs)
            return brief_fd
        return original(path, **kwargs)
    def observed(fd):
        st = fstat(fd)
        if fd == brief_fd and fault == "changed-decode":
            brief.write_bytes(b"\xff" * st.st_size)
        return st
    monkeypatch.setattr(os, "fstat", observed)
    monkeypatch.setattr(p, "_fingerprint", sample)
    monkeypatch.setattr(p.fsops, "open_regular", fail)
    with pytest.raises(p.NotSmall):
        p.sweep([root], budget=budget())
    assert len(samples) >= 2
    if fault == "changed-decode":
        assert samples[0] != samples[-1]


@pytest.mark.parametrize("stage", ["read", "follow", "excerpt"])
def test_loss_of_admitted_quote_refuses_the_packet(packet_store, monkeypatch, stage):
    home, item, _, path = packet_store
    assert context(host(home, item)["data"]) == "user: " + BRIEF
    owner, name = {"read": (refs.TranscriptRead, "lines"), "follow": (refs, "resolve"),
                   "excerpt": (refs, "excerpt")}[stage]
    original = getattr(owner, name)
    def change(*args, **kwargs):
        result = original(*args, **kwargs)
        if path.exists():
            if stage == "follow":
                copy = path.with_suffix(".replacement")
                copy.write_bytes(path.read_bytes())
                copy.replace(path)
            else:
                path.unlink()
        return result
    monkeypatch.setattr(owner, name, change)
    assert host(home, item).get("kind") == wire.KIND_COMMAND_ONLY


@pytest.mark.parametrize("present_at_start", [False, True])
def test_listing_preserves_rows_published_during_enumeration(tmp_path, monkeypatch, present_at_start):
    root = tmp_path / "store"
    root.mkdir()
    log = root / "next.jsonl"
    if present_at_start:
        log.touch()
        p.sweep([root])
        assert str(log) in p._CACHE
        log.unlink()
    listing = p._session_stats
    published = []
    def interleave(folder, budget=None):
        yield from listing(folder, budget)
        if budget:
            log.write_text("{}\n")
            p.sweep([root])
            published.append(p._CACHE[str(log)])
    monkeypatch.setattr(p, "_session_stats", interleave)
    p.sweep([root], budget=budget())
    assert p._CACHE.get(str(log)) is published[0]


def test_brain_prunes_only_its_own_pattern(tmp_path):
    brain = tmp_path / "brain"
    other = brain / "other"
    log = write(other, "sibling", [])
    own = brain / "task/.system_generated/logs/transcript_full.jsonl"
    own.parent.mkdir(parents=True)
    own.touch()
    p.sweep([brain, other])
    assert {str(own), str(log)} <= p._CACHE.keys()
    own.unlink()
    p.sweep([brain], budget=budget())
    assert str(log) in p._CACHE and str(own) not in p._CACHE


def test_sender_change_after_file_sends_refuses(tmp_path, monkeypatch):
    root = send_file(tmp_path, f'hc send worker "{BRIEF}"')
    assert role(root) == "agent"
    p.forget()
    parse = p._file_sends
    def append(path, *args):
        result = parse(path, *args)
        with path.open("ab") as stream:
            stream.write(b"{}\n")
        return result
    monkeypatch.setattr(p, "_file_sends", append)
    with pytest.raises(p.NotSmall):
        p.sweep([root], budget=budget())


def test_missing_reference_checks_deadline_before_its_note(packet_store, monkeypatch):
    home, _, root, _ = packet_store
    b = budget()
    reader = refs.TranscriptRead([root], b)
    args = home, "transcript:missing#L1", attention_packet._Limits(), "statement", b.deadline, reader
    assert "not found" in attention_packet._context(*args)[1]
    resolve = refs.resolve
    def expire(*args, **kwargs):
        try:
            return resolve(*args, **kwargs)
        finally:
            b.deadline = 0
    monkeypatch.setattr(refs, "resolve", expire)
    with pytest.raises(p.NotSmall):
        attention_packet._context(*args)


@pytest.mark.parametrize("subagent", [None, "subagents/agent-one.jsonl"])
def test_missing_session_stops_between_project_directories(tmp_path, monkeypatch, subagent):
    root = tmp_path / "store"
    for name in ("a", "b", "c"):
        (root / name).mkdir(parents=True)
    b = budget()
    reader = refs.TranscriptRead([root], b)
    visits = []
    stat = Path.stat
    def expire(path, *args, **kwargs):
        if path.name in ("missing.jsonl", "agent-one.jsonl"):
            visits.append(path)
            b.deadline = 0
        return stat(path, *args, **kwargs)
    with pytest.raises(refs.RefError):
        refs.resolve("missing", roots=[root], reader=reader, subagent_file=subagent)
    monkeypatch.setattr(Path, "stat", expire)
    with pytest.raises(p.NotSmall):
        refs.resolve("missing", roots=[root], reader=reader, subagent_file=subagent)
    assert len(visits) == 1


def test_quote_size_belongs_to_the_admitted_copy(packet_store):
    _, _, root, path = packet_store
    reader = refs.TranscriptRead([root], budget())
    original_size = path.stat().st_size
    assert reader.lines(path) and reader.size(path) == original_size
    with path.open("ab") as stream:
        stream.write(b"{}\n")
    assert path.stat().st_size > original_size
    assert reader.size(path) == original_size
    with pytest.raises(p.NotSmall):
        reader.check_copies()


@requires.unix_socket
@pytest.mark.parametrize("endpoint", ["packet", "inbox-item"])
def test_only_sender_scan_refusals_schedule_a_retry(enable_sender_rebuild, packet_store, monkeypatch, capsys, endpoint):
    home, item, _, _ = packet_store
    monkeypatch.setattr(reads, "_warm_last_started", {})
    # A current header suppresses the startup trigger. The fake runner never repairs misses.
    monkeypatch.setattr(p, "saved_index_usable", lambda: True)
    calls = []

    def fail(where, cancel):
        calls.append(where)
        return "stopped after 180s"

    monkeypatch.setattr(reads, "_run_warm", fail)
    listener = reads.start(home)
    assert listener is not None
    args = {"item_id": item} if endpoint == "packet" else {"item_id": item, "list": False, "packet": True}

    def refused():
        response = wire.ask(home, endpoint, args)
        if endpoint == "packet":
            assert response is None
        else:
            assert response is not None and response.data["packet_state"] == "command"

    try:
        with monkeypatch.context() as m:
            m.setattr(p, "QUOTE_BYTES", 0)
            refused()
        assert not calls
        monkeypatch.setattr(p, "SWEEP_FILES", 0)
        request = _request(home, endpoint, args)
        pure = reads.answer_without_upkeep(home, request)
        if endpoint == "packet":
            assert pure["kind"] == wire.KIND_COMMAND_ONLY and "sender scan budget" in pure["error"]
        else:
            assert pure["data"]["packet_error"] == "sender scan budget"
        assert not calls
        refused()
        with reads.settling_rebuild(5):
            assert calls == [home]
        reads._warm_last_started[home] = time.monotonic() - 590
        refused()
        with reads.settling_rebuild(5):
            assert calls == [home]
        assert capsys.readouterr().err.count("sender index rebuild failed: stopped after 180s") == 1
        reads._warm_last_started[home] = time.monotonic() - 601
        refused()
    finally:
        listener.close()
    assert calls == [home, home]


def test_listener_recovers_after_real_warm_child(enable_sender_rebuild, packet_store, monkeypatch):
    home, item, _, _ = packet_store
    monkeypatch.setattr(p, "SWEEP_FILES", 0)
    assert "sender scan budget" in host(home, item)["error"]
    assert not p._disk_path().exists()
    listener = reads.start(home)
    try:
        assert listener is not None
        with reads.settling_rebuild(20):
            assert p.saved_index_usable()
        result = wire.ask(home, "packet", {"item_id": item})
        assert result is not None and context(result.data) == "user: " + BRIEF
    finally:
        if listener is not None:
            listener.close()
