"""The boundaries where a crash, fork or partial observation can change a count."""

import json
import os
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from self_learn import ask, miner, provenance, rule_evidence, settings, skill_loads, telemetry
from self_learn.invocation.fake import Exits, FakeBackend, Text
from self_learn.invocation_sdk import backend
from self_learn.mining import sources
from self_learn.occasions import call, land, pieces, presence, spend, store
from self_learn.primitives import fsops
from self_learn.provider import ProviderRefused
from test_usage_limits import noted  # noqa: F401
from support import make_home
from test_skill_loads import _write, _write_always_loaded

NOW = datetime(2026, 12, 25, tzinfo=timezone.utc)
AT = "2026-12-24T18:00:00Z"
LESSON = "lrn-abc00001"


@pytest.fixture
def logs(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    monkeypatch.setenv("SELF_LEARN_TRANSCRIPTS_DIR", str(tmp_path / "logs"))
    return home, tmp_path / "logs" / "project"


def _row(uid, text="Do the work"):
    return dict(type="user", origin={"kind": "human"}, uuid=uid, timestamp=AT, message={"content": text})


def _quiet(path):
    stamp = NOW.timestamp() - 3600
    os.utime(path, (stamp, stamp))


def test_settled_rows_survive_resume_shrink_fork_and_loss(logs, monkeypatch):
    home, project = logs
    path = project / "main.jsonl"
    first = _row("one", "Please check\nL55 hidden password=" + "placeholder")
    _write(path, [dict(_row("old"), timestamp="2026-09-01T01:00:00Z"), first, _row("two")])
    os.utime(path, (NOW.timestamp(), NOW.timestamp()))
    with store.Store.open(home) as db:
        assert pieces.refresh(home, db, NOW) == 1
        original, = db.pieces()
        assert (original.kind, original.start, original.end) == ("typed", 2, 2)
        assert original.text.startswith("L2 USER Please check") and len(original.text.splitlines()) == 1
        assert "placeholder" not in original.text
        db.set_state([original.id], "read", now=NOW)
        _write(path, [dict(_row("three", "Done"), type="assistant")], torn='{"incomplete"')
        _quiet(path)
        assert pieces.refresh(home, db, NOW) == 1
        tail, = db.pieces(states=["new"])
        assert (tail.start, tail.end) == (3, 4)
        fork = project / "fork.jsonl"
        _write(fork, [first, dict(_row("four", "fresh"), type="assistant")])
        _quiet(fork)
        path.write_text(json.dumps(first) + "\n")
        _quiet(path)
        assert pieces.refresh(home, db, NOW) == 1
        copy, = db.pieces(states=["duplicate"])
        assert copy.session == "fork" and copy.end == 1
        db.set_state([copy.id], "read", now=NOW)
        path.unlink()
        monkeypatch.setattr(pieces.refs, "sent_index", lambda *_: pytest.fail("quiet refresh rescanned"))
        assert pieces.refresh(home, db, NOW) == 0
        assert db.pieces(states="read") == [original]
        coverage = db.coverage(now=NOW)
        assert (coverage.due, coverage.read, coverage.waiting) == (3, 1, 2)


def _tool_call(inputs):
    block = dict(type="tool_use", name="Bash", input=inputs)
    return dict(_row("call"), type="assistant", message={"content": [block]})


def test_tool_settings_follow_unchanged_text_values():
    inputs = dict(command="echo hello", nested=[{"value": "world", "count": 3}, True], empty=None)
    assert pieces._text(_tool_call(inputs), False) == "TOOL Bash echo hello world"
    inputs.update(timeout=600000, run_in_background=True, ratio=0.5, retry=False, offset=0)
    expected = "TOOL Bash echo hello world [timeout=600000 run_in_background=true ratio=0.5 retry=false offset=0]"
    assert pieces._text(_tool_call(inputs), False) == expected
    assert pieces._legacy_match(_tool_call(inputs), False, "TOOL Bash echo hello world", expected)
    assert pieces._text(_tool_call(dict(retry=False)), False) == "TOOL Bash [retry=false]"


@pytest.mark.parametrize("cap", [700, 2000])
def test_tool_settings_survive_clipping_and_expand_from_old_excerpts(logs, cap):
    home, project = logs
    path = project / "build.jsonl"
    command = "echo " + "word " * 600 + "done"
    _write(path, [_tool_call(dict(command=command, run_in_background=True, timeout=600000))])
    _quiet(path)
    old = "TOOL Bash " + command
    whole = old + " [run_in_background=true timeout=600000]"
    with store.Store.open(home) as db:
        assert pieces.refresh(home, db, NOW) == 1
        piece, = db.pieces()
        assert piece.text == "L1 " + pieces.tools.clip(whole, 2000)
        assert " ⋯ " in piece.text and piece.text.endswith("[run_in_background=true timeout=600000]")
        assert pieces.whole_rows(home, db.db, piece) == {1: whole}

        # Pre-digest caches kept only the time and UUID alongside the old excerpt.
        moment = json.loads(piece.moments)["1"][:2]
        legacy = replace(piece, text="L1 " + pieces.tools.clip(old, cap), moments=json.dumps({"1": moment}))
        assert pieces.whole_rows(home, db.db, legacy) == {1: whole}
        changed = replace(legacy, text=legacy.text.replace("echo", "print"))
        assert pieces.whole_rows(home, db.db, changed) == {}


def test_sender_and_exclusions_apply_to_the_right_files(logs):
    home, project = logs
    (home / "config.yaml").write_text("miner:\n  skip_sessions: skip\n")
    command = "hc send target 'Do the work'"
    send = dict(_row("sender"), type="assistant", message={"content": [
        {"type": "tool_use", "name": "Bash", "input": {"command": command}}]})
    for name, row in [("main", _row("received")), ("sender", send), ("skip", _row("skip")),
                      ("own", _row("own", miner.SELF_PROMPT_HEADERS[0])),
                      ("own/subagents/agent-x", _row("x")), ("main/subagents/agent-y", _row("y"))]:
        path = project / f"{name}.jsonl"
        _write(path, [row])
        _quiet(path)
    with store.Store.open(home) as db:
        assert pieces.refresh(home, db, NOW) == 3
        assert {(p.session, p.kind, p.agent) for p in db.pieces()} == {
            ("main", "worker", None), ("sender", "worker", None), ("main", "subagent", "subagents/agent-y.jsonl")}


def _hit(piece, lesson=LESSON):
    return store.Occasion(lesson, piece.id, piece.start, "one", AT, "private detail", "followed",
                          "reader", "absent", False, False, "ready")


def test_checked_answers_and_search_dont_inflate_read_coverage(logs):
    home, project = logs
    assert store.coverage(home) is None and store.searches(home) == {}
    assert not store.cache_dir(home).exists()
    path = project / "main.jsonl"
    _write(path, [_row(str(i)) for i in range(6)])
    _quiet(path)
    with store.Store.open(home) as db:
        assert pieces.refresh(home, db, NOW) == 6
        first, second, *others = db.pieces()
        db.save_answer("call", [first.id], {"hits": []}, now=NOW)
        db.save_answer("call", [second.id], {"bad": True}, now=NOW)
        assert db.coverage(now=NOW).read == 0
        db.save_vectors("m", {first.id: [1.0, 0.5]})
        db.save_search(store.Search(LESSON, AT, 6, 2, "abc"))
    with store.Store.open(home) as db:
        answer, = db.answers(landed=False)
        assert answer["piece_ids"] == [first.id] and answer["answer"] == {"hits": []}
        db.mark_answer_landed("call")
        assert db.answers(landed=True) == [answer]
        assert db.vectors("m", [first.id]) == {first.id: [1.0, 0.5]}
        assert store.searches(home)[LESSON].found == 2
        db.set_state([first.id], "read", now=NOW)
        for row, state in zip(others, ["skipped", "waiting", "expired", "failed"]):
            db.set_state([row.id], state, now=NOW)
        hit = _hit(first)
        assert db.add_occasions([hit], now=NOW) == 1
        search = replace(hit, found_by="search")
        assert db.add_occasions([search, replace(search, lesson="lrn-abc00002"),
                                 replace(search, piece_id=second.id)], now=NOW) == 2
        assert store.coverage(home, now=NOW) == store.Coverage(5, 1, 2, 1, 1, 1, 0.2, AT, 2, 1)
        db.set_state([second.id], "read", now=NOW)
        assert db.coverage(now=NOW).reader_checked == 2
        db.prune(NOW + timedelta(days=31))
        assert db.pieces() == db.answers() == [] and not db.vectors("m", [first.id])
        assert len(db.occasions()) == 3
        db.prune(NOW + timedelta(days=61))
        assert not db.occasions()


def test_delivery_stays_in_its_file_and_time(logs):
    home, project = logs
    start = dict(type="attachment", timestamp="2026-12-24T12:00:00Z",
                 attachment=dict(type="instructions", files=[]))
    warning = dict(type="attachment", timestamp=AT,
                   attachment=dict(type="hook_additional_context", content=f"self-learn {LESSON}: check"))
    main = project / "main.jsonl"
    sub = project / "main/subagents/agent-x.jsonl"
    _write(main, [_row("one"), start])
    _write(sub, [start, warning])
    skill_loads.sweep(home)
    rec = SimpleNamespace(id=LESSON, routing={"destination": "hook"})
    child = SimpleNamespace(source=rule_evidence.source_key(sub), session="main")
    parent = SimpleNamespace(source=rule_evidence.source_key(main), session="main")
    assert presence.judge(home, child, rec, AT) == ("present", False)
    assert presence.judge(home, child, rec, "2026-12-24T15:00:00Z") == ("unknown", True)
    assert presence.judge(home, parent, rec, AT) == ("unknown", True)
    rec.routing["destination"] = "reference"
    assert presence.judge(home, parent, rec, AT) == ("unknown", False)
    rec.routing["destination"] = "claude-md"
    assert presence.judge(home, parent, rec, AT) == ("absent", False)
    assert presence.judge(home, parent, rec, "2026-12-01T12:00:00Z") == ("unknown", False)


def test_spend_survives_rebuild_and_bad_data_stops_embedding(logs, monkeypatch, noted):  # noqa: F811
    home, _ = logs
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_OCCASIONS_EMBED_MONTHLY_USD", "20")
    spend.record(home, 1_000_000, NOW)
    spend.record(home, 1_000_000, NOW)
    assert spend.remaining(home, NOW) == 9.6
    (home / "config.yaml").write_text("occasions:\n  embed_monthly_usd: 0\n")
    assert spend.remaining(home, NOW) == 0
    (home / "config.yaml").write_text("occasions:\n  embed_monthly_usd: 10\n")
    assert spend.remaining(home, NOW + timedelta(days=10)) == 10
    with store.Store.open(home) as db:
        db.set_meta("old", "value")
    store._path(home).write_bytes(b"damaged")
    with store.Store.open(home) as db:
        assert db.meta("old") is None and spend.status(home, NOW)["usd"] == 0.4
    path = store.cache_dir(home) / "embedding-spend.json"
    previous = path.read_bytes()
    for broken in ("{", "{}", '{"2026-12":-1}', '{"2026-12":false}'):
        path.write_text(broken)
        assert spend.remaining(home, NOW) == 0
        assert spend.status(home, NOW)["stopped"] and spend.status(home, NOW)["usd"] is None
        with pytest.raises(ValueError):
            spend.record(home, 1, NOW)
    path.write_bytes(previous)
    write = fsops.private_write

    def crash(target, data):
        if target == path:
            raise OSError("interrupted charge")
        write(target, data)

    monkeypatch.setattr(fsops, "private_write", crash)
    with pytest.raises(OSError, match="interrupted charge"):
        spend.record(home, 100, NOW)
    assert path.read_bytes() == previous
    assert spend.remaining(home, NOW) == 0
    assert any(n[3] for n in noted["occasions.embed_monthly_usd"])


def test_routes_reject_other_billing_and_keep_the_key_local(logs, monkeypatch):
    home, _ = logs
    for key in ("SELF_LEARN_PROVIDER", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
                "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "SELF_LEARN_ANTHROPIC_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    fake = FakeBackend([Text("ok"), Text("fallback"), Text("searched"), Text("paid"), Exits(1, "placeholder")])
    monkeypatch.setattr(ask, "_backend", fake)
    kwargs = dict(name="first", doctrine="shared", prompt="private words")
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_OCCASIONS_ROUTE", "api")
    assert call.answer(home, job="reader", **kwargs).text == "ok"
    spec, = fake.specs
    assert spec.max_turns == 1 and spec.doctrine == "shared" and backend.options_kwargs(spec)["tools"] == []
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ambient")
    with pytest.raises(call.CallFailed) as exc:
        call.answer(home, job="reader", **kwargs)
    assert exc.value.environment
    (home / "config.yaml").write_text("occasions:\n  route: api\n")
    fallback = call.answer(home, job="reader", **kwargs)
    assert fallback.text == "fallback" and fallback.account == "plan"
    assert not backend.options_kwargs(fake.specs[-1])["env"]["ANTHROPIC_API_KEY"]
    monkeypatch.setenv("SELF_LEARN_ANTHROPIC_API_KEY", "placeholder")
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    with pytest.raises(call.CallFailed, match="Bedrock"):
        call.answer(home, job="reader", **kwargs)
    monkeypatch.delenv("CLAUDE_CODE_USE_BEDROCK")
    result = call.answer(home, job="search", **kwargs)
    assert result.text == "searched" and result.account == "anthropic-key" and len(fake.specs) == 3
    with pytest.raises(ProviderRefused, match="not booked"):
        backend.options_kwargs(fake.specs[-1])
    assert call.answer(home, job="checker", **kwargs).text == "paid"
    paid = fake.specs[-1]
    with pytest.raises(ProviderRefused, match="not booked"):  # it is settled: one booking, one launch
        backend.options_kwargs(paid)
    assert os.environ["ANTHROPIC_API_KEY"] == "ambient"
    with pytest.raises(call.CallFailed) as exc:
        call.answer(home, job="reader", **kwargs)
    journal = (store.cache_dir(home) / "journal.jsonl").read_text()
    assert any(json.loads(line)["route"] == "api" for line in journal.splitlines())
    assert "private words" not in journal and "placeholder" not in journal + str(exc.value) + repr(paid)


def test_landing_replays_torn_spool_and_interrupted_flush_once(logs, monkeypatch):
    home, project = logs
    _write_always_loaded(home, LESSON)
    path = project / "main/subagents/agent-test.jsonl"
    _write(path, [_row("one")])
    _quiet(path)
    with store.Store.open(home) as db:
        assert pieces.refresh(home, db, NOW) == 1
        piece, = db.pieces()
        hit = replace(_hit(piece), result="problem", checked=True, hook_silent=True, presence="unknown")
        db.add_occasions([hit, replace(hit, lesson="lrn-abc00002")], now=NOW)
        spool = telemetry.spool_event("offer-made", now=NOW)
        with spool.open("ab") as fh:
            fh.write(b'{"unfinished"')
        target = telemetry.telemetry_dir(home) / spool.name
        sync = fsops.sync_parent

        def no_flush(*args, **kwargs):
            raise OSError("before flush")

        with monkeypatch.context() as patch:
            patch.setattr(telemetry, "flush", no_flush)
            with pytest.raises(OSError, match="before flush"):
                land.run(home, db, NOW)
        queued, = telemetry.read_spooled(["fire"])
        assert db.occasions(status="ready") and not target.exists()

        def crash(p):
            if p == target:
                raise OSError("after tracked append")
            sync(p)

        with monkeypatch.context() as patch:
            patch.setattr(fsops, "sync_parent", crash)
            with pytest.raises(OSError, match="after tracked append"):
                land.run(home, db, NOW)
        event, = telemetry.read_spooled(["fire"])
        assert event == queued and event in telemetry.read_events(home)
        assert event["origin"] == "transcript:main/subagents/agent-test.jsonl#L1"
        assert event["result"] == "problem" and event["outcome"] == "suspected-violation"
        assert event["hook_silent"] and event["checked"] and event["occurred_at"] == AT
        assert event["schema_version"] == 6 and hit.what not in str(event)
    with store.Store.open(home) as db:
        assert land.run(home, db, NOW) == 0
        assert not telemetry.read_spooled(["fire"])
        assert target.read_text().count(event["nonce"]) == 1
        assert db.occasions(status="landed") == [replace(hit, status="landed")]
        assert land.run(home, db, NOW) == 0


def test_miner_fires_block_same_origin_or_same_moment(logs):
    home, project = logs
    _write_always_loaded(home, LESSON)
    path = project / "main.jsonl"
    _write(path, [_row("one"), _row("two"), _row("three")])
    _quiet(path)
    telemetry.spool_event("fire", now=NOW, record=LESSON, origin="transcript:main#L1")
    telemetry.flush(home, push=False)
    telemetry.spool_event("fire", now=NOW, record=LESSON, origin="transcript:fork#L9", moment="two")
    with store.Store.open(home) as db:
        assert pieces.refresh(home, db, NOW) == 3
        db.add_occasions([replace(_hit(p), uuid=uid) for p, uid in zip(db.pieces(), ["one", "two", "three"])], now=NOW)
        db.prune(NOW + timedelta(days=31))
        assert not db.pieces() and len(db.occasions(status="ready")) == 3
        assert land.run(home, db, NOW + timedelta(days=31)) == 1
        fires = [e for e in telemetry.read_events(home) if e["kind"] == "fire"]
        assert len(fires) == 3 and [e["moment"] for e in fires if "result" in e] == ["three"]


def _inventory():
    return dict(type="attachment", timestamp="2026-12-24T12:00:00Z",
                attachment=dict(type="instructions", files=[]))


def test_absence_needs_a_sweep_through_the_citation(logs):
    home, project = logs
    path = project / "main.jsonl"
    _write(path, [_inventory()])
    skill_loads.sweep(home)
    piece = SimpleNamespace(source=rule_evidence.source_key(path), session="main")
    rec = SimpleNamespace(id=LESSON, routing={"destination": "hook"})
    _write(path, [_row("next")])
    assert presence.judge(home, piece, rec, AT) == ("unknown", False)
    rec.routing["destination"] = "claude-md"
    assert presence.judge(home, piece, rec, AT) == ("unknown", False)
    skill_loads.sweep(home)
    assert presence.judge(home, piece, rec, AT.replace("Z", ".900Z")) == ("absent", False)


@pytest.mark.parametrize("blocked", [True, False])
@pytest.mark.parametrize("later", ["2026-12-24T18:19:53Z", "2026-12-24T18:00:00.950Z"])
def test_hook_answers_its_own_call_even_across_sweeps(logs, blocked, later):
    home, project = logs
    path = project / "main.jsonl"
    cited = "2026-12-24T18:00:00.900Z"
    use = dict(type="assistant", timestamp=cited, message={"content": [
        dict(type="tool_use", name="Bash", id="tool1", input={})]})
    _write(path, [_inventory(), use])
    skill_loads.sweep(home)
    if blocked:
        answer = dict(type="user", timestamp=later, message={"content": [
            dict(type="tool_result", tool_use_id="tool1", is_error=True,
                 content=f"PreToolUse:Bash hook error: [check]: self-learn {LESSON}: stop")]})
    else:
        answer = dict(type="attachment", timestamp=later, attachment=dict(
            type="hook_additional_context", toolUseID="tool1", content=f"self-learn {LESSON}: check"))
    _write(path, [answer])
    if not blocked:
        _write(path, [dict(type="user", timestamp=later, message={"content": [
            dict(type="tool_result", tool_use_id="tool1", content="ok")]})])
    _write(path, [dict(type="attachment", timestamp=later,
                       attachment=dict(type="nested_memory", content="check (lrn-abc00002)"))])
    skill_loads.sweep(home)
    piece = SimpleNamespace(source=rule_evidence.source_key(path), session="main")
    rec = SimpleNamespace(id=LESSON, routing={"destination": "hook"})
    assert presence.judge(home, piece, rec, cited) == ("present", False)
    assert presence.judge(home, piece, rec, AT) == ("unknown", True)
    assert rule_evidence.delivered(home, piece.source, "main", "lrn-abc00002", cited) is False
    counts = rule_evidence.window(home, now=NOW).for_lesson(LESSON)
    assert counts.warned + counts.blocked == 1 and counts.last_at == later[:19] + "Z"


def test_bad_lesson_only_holds_its_own_fire(logs):
    home, project = logs
    ids = [LESSON, "lrn-abc00002", "lrn-abc00003"]
    for lesson in ids:
        _write_always_loaded(home, lesson)
    (home / "user" / "resolved" / f"{ids[1]}.md").write_text("broken")
    path = project / "main.jsonl"
    _write(path, [_row("one")])
    _quiet(path)
    with store.Store.open(home) as db:
        pieces.refresh(home, db, NOW)
        piece, = db.pieces()
        db.add_occasions([_hit(piece, lesson) for lesson in ids], now=NOW)
        assert land.run(home, db, NOW) == 2
        assert db.occasions(status="ready") == [_hit(piece, ids[1])]
        _write_always_loaded(home, ids[1])
        assert land.run(home, db, NOW) == 1
        assert sorted(e["record"] for e in telemetry.read_events(home) if e["kind"] == "fire") == ids


@pytest.mark.parametrize("field", ["message", "cwd", "uuid"])
def test_broken_emoji_does_not_drop_work(logs, field):
    home, project = logs
    bad = "hello\ud83d"
    row = _row("one")
    row[field] = {"content": bad} if field == "message" else bad
    for name, entry in [("main", row), ("other", _row("two"))]:
        path = project / f"{name}.jsonl"
        _write(path, [entry])
        _quiet(path)
    with store.Store.open(home) as db:
        assert pieces.refresh(home, db, NOW) == 2
        assert db.coverage(now=NOW).waiting == 2
        assert pieces.refresh(home, db, NOW) == 0


@pytest.mark.parametrize("replaced", [True, False])
def test_interrupted_charge_finishes_exactly_once(logs, monkeypatch, replaced):
    home, _ = logs
    spend.record(home, 100_000, NOW)
    write = fsops.private_write

    def interrupt(path, data):
        if replaced:
            write(path, data)
        raise OSError("crash")

    with monkeypatch.context() as patch:
        patch.setattr(fsops, "private_write", interrupt)
        with pytest.raises(OSError, match="crash"):
            spend.record(home, 900_000, NOW)
    if not replaced:
        assert spend.remaining(home, NOW) == 9.8
    spend.record(home, 500_000, NOW + timedelta(days=10))
    assert spend.remaining(home, NOW) == 9.8
    assert spend.remaining(home, NOW + timedelta(days=10)) == 9.9


@pytest.mark.parametrize("omit_job", [True, False])
def test_paid_route_needs_explicit_job_and_keeps_answer_on_journal_error(logs, monkeypatch, omit_job):
    home, _ = logs
    (home / "config.yaml").write_text("occasions:\n  route: api\n")
    monkeypatch.setenv("SELF_LEARN_ANTHROPIC_API_KEY", "placeholder")
    fake = FakeBackend([Text("paid")])
    monkeypatch.setattr(ask, "_backend", fake)
    kwargs = dict(name="one", doctrine="shared", prompt="question")
    if omit_job:
        with pytest.raises(TypeError, match="job"):
            call.answer(home, **kwargs)
        assert not fake.specs
        return

    def broken(*args):
        raise OSError("journal unavailable")

    monkeypatch.setattr(call, "_journal", broken)
    assert call.answer(home, **kwargs, job="checker").text == "paid"
    assert len(fake.specs) == 1


@pytest.mark.parametrize("meta", [True, False])
def test_queued_words_start_a_typed_piece(logs, meta):
    home, project = logs
    path = project / "main.jsonl"
    queued = dict(type="attachment", timestamp=AT, uuid="two", isMeta=meta, attachment=dict(
        type="queued_command", origin={"kind": "human"}, prompt="Please stop"))
    _write(path, [_row("one"), queued, dict(queued, uuid="three", attachment=dict(
        queued["attachment"], origin={"kind": "agent"}))])
    _quiet(path)
    with store.Store.open(home) as db:
        assert pieces.refresh(home, db, NOW) == 2
        second, = [p for p in db.pieces() if p.start == 2]
        assert second.kind == "typed" and second.text == "L2 USER Please stop"


@pytest.mark.parametrize("unreadable", [True, False])
def test_held_work_follows_the_miners_verdict(logs, monkeypatch, unreadable):
    home, project = logs
    path = project / "main.jsonl"
    _write(path, [_row("one")])
    _quiet(path)
    with store.Store.open(home) as db:
        pieces.refresh(home, db, NOW)
        db.set_state([db.pieces()[0].id], "read", now=NOW)
        other = project / "other.jsonl"
        _write(other, [_row("two"), _row("three")])
        _quiet(other)
        unread = {str(other if unreadable else project / "brief"): "cannot read"}
        monkeypatch.setattr(pieces.refs, "sent_index", lambda *_: provenance.SentIndex(unread=unread))
        original = Path.open

        def fail(file, *args, **kwargs):
            if file == other:
                raise PermissionError
            return original(file, *args, **kwargs)

        if unreadable:
            monkeypatch.setattr(Path, "open", fail)
        for _ in range(sources.SKIP_AFTER - 1):
            sources.settle(miner.miner_dir(), unread)
            assert pieces.refresh(home, db, NOW) == 0
            coverage = store.coverage(home, now=NOW)
            assert coverage.share is None and coverage.held == 1
        assert sources.settle(miner.miner_dir(), unread).skipped
        assert pieces.refresh(home, db, NOW) == (0 if unreadable else 2)
        assert db.coverage(now=NOW).held == 0
        monkeypatch.setattr(Path, "open", original)
        pieces.refresh(home, db, NOW)
        assert db.coverage(now=NOW).share == 1 / 3


@pytest.mark.parametrize("grows", ["once", "always", "backdated"])
def test_a_transcript_that_grows_while_it_is_read_holds_nothing_else(logs, monkeypatch, grows):
    """Only one that keeps changing without being written to now is held."""
    home, project = logs
    path = project / "main.jsonl"
    _write(path, [_row("one"), _row("two")])
    _quiet(path)
    real, reads = Path.open, []

    def growing(file, *args, **kwargs):
        stream = real(file, *args, **kwargs)
        if file == path and args == ("rb",) and len(reads) < (1 if grows == "once" else 99):
            reads.append(1)
            with real(path, "a") as out:
                out.write(json.dumps(dict(_row(f"late{len(reads)}"), timestamp="2026-12-25T00:00:05Z")) + "\n")
            at = NOW.timestamp() - 3600 + len(reads) if grows == "backdated" else NOW.timestamp() + 5
            os.utime(path, (at, at))
        return stream

    with store.Store.open(home) as db:
        monkeypatch.setattr(pieces.refs, "sent_index", lambda *_: monkeypatch.setattr(Path, "open", growing) or
                            provenance.SentIndex())
        assert pieces.refresh(home, db, NOW) == (1 if grows == "once" else 0)  # the open tail waits
        assert db.coverage(now=NOW).held == (grows == "backdated")
        monkeypatch.setattr(Path, "open", real)
        monkeypatch.setattr(pieces.refs, "sent_index", lambda *_: provenance.SentIndex())
        later = NOW + timedelta(hours=1)
        _quiet(path)
        pieces.refresh(home, db, later)
        assert db.coverage(now=later).held == 0 and len(db.pieces()) == 2 + len(reads)


@pytest.mark.parametrize("value", ["-1", "wrong", ".nan", "null", "["])
def test_invalid_embedding_cap_cannot_authorize_spending(logs, value):
    home, _ = logs
    (home / "config.yaml").write_text(f"occasions:\n  embed_monthly_usd: {value}\n")
    assert spend.status(home, NOW)["cap"] == 0
    assert spend.remaining(home, NOW) == 0
    with pytest.raises(settings.InvalidSettingValueError):
        settings.config_set(home, "occasions.embed_monthly_usd", value)


def test_pending_call_and_unlinked_warning_cannot_prove_silence(logs):
    home, project = logs
    path = project / "main.jsonl"
    source = rule_evidence.source_key(path)
    use = dict(type="assistant", timestamp=AT, message={"content": [
        dict(type="tool_use", name="Bash", id="pending", input={})]})
    _write(path, [_inventory(), use])
    skill_loads.sweep(home)
    assert rule_evidence.delivered(home, source, "main", LESSON, AT) is None
    _write(path, [dict(type="attachment", timestamp="2026-12-24T18:19:53Z", attachment=dict(
        type="hook_additional_context", content=f"self-learn {LESSON}: check"))])
    skill_loads.sweep(home)
    assert rule_evidence.delivered(home, source, "main", LESSON, "2026-12-24T18:00:01Z") is None


def test_nonhook_delivery_must_precede_the_moment(logs):
    home, project = logs
    path = project / "main.jsonl"
    _write(path, [_inventory(), dict(type="attachment", timestamp=AT.replace("Z", ".500Z"),
                                     attachment=dict(type="nested_memory", content=f"check ({LESSON})"))])
    skill_loads.sweep(home)
    source = rule_evidence.source_key(path)
    assert rule_evidence.delivered(home, source, "main", LESSON, AT) is False
    assert rule_evidence.delivered(home, source, "main", LESSON, AT.replace("Z", ".600Z")) is True


def test_a_first_charge_is_not_mistaken_for_a_lost_record(logs):
    """Two first charges at once: the second finds the lock file the first
    has only just made. A record lost after a charge still stops the search."""
    home, _ = logs
    path = store.cache_dir(home) / "embedding-spend.json"
    path.parent.mkdir(parents=True)
    path.with_suffix(".lock").touch()
    assert not spend.status(home, NOW)["stopped"]
    spend.record(home, 100_000, NOW)
    assert spend.remaining(home, NOW) == 9.98
    path.unlink()
    assert spend.status(home, NOW)["stopped"]
    with pytest.raises(ValueError, match="missing"):
        spend.record(home, 1, NOW)
