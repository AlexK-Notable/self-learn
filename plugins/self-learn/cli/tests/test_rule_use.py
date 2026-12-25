"""Session evidence and the rule-use read, on invented transcripts only."""

import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import pytest

from self_learn import miner, reads, reads_wire, rule_evidence, skill_loads
from self_learn.records import Record
from support import days_ago, make_env, make_home
from test_occasions_states import stand_in
from test_reachability import make_claude_dir, route_hook, route_rules_user, write_rules_file
from test_skill_loads import (
    SESSION_A, SESSION_B, SESSION_SELF, _first_turn, _row, _spooled, _tracked,
    _write, _write_always_loaded, _write_skill_lesson,
)


@pytest.fixture(autouse=True)
def _no_occasions(monkeypatch):
    stand_in(monkeypatch)


def test_sweep_backfills_once_and_keeps_unknown_sessions_apart(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    root = tmp_path / "transcripts"
    monkeypatch.setenv("SELF_LEARN_TRANSCRIPTS_DIR", str(root))
    project = root / "project"
    main = project / f"{SESSION_A}.jsonl"
    at = "2026-12-01T00:00:00Z"
    start = {"type": "attachment", "timestamp": at, "attachment": {
        "type": "instructions", "files": [
            {"type": "User", "content": "- Check it. *(lrn-aaa10001)*"},
            {"type": "AutoMem", "content": "- Ignore it. *(lrn-aaa10002)*"},
        ]}}
    warn = {"type": "attachment", "timestamp": at, "attachment": {
        "type": "hook_additional_context", "content": ["self-learn lrn-aaa10003: check"]}}
    _write(main, [_first_turn("quoted *(lrn-aaa10004)*"), start, warn, warn,
                  _row("Base directory for this skill: /skills/example\n- Do it. *(lrn-aaa10005)*")])
    _write(project / SESSION_A / "subagents" / "agent-fake.jsonl", [
        start, {"type": "attachment", "timestamp": at, "attachment": {
            "type": "nested_memory", "content": {"content": "- Test. *(lrn-aaa10006)*"}}},
        {"type": "user", "timestamp": at, "message": {"content": [
            {"type": "tool_result", "is_error": True,
             "content": "PreToolUse:Bash hook error: [guard]: self-learn lrn-aaa10007: stop"}]}},
    ])
    _write(project / f"{SESSION_B}.jsonl", [_first_turn("hello", SESSION_B),
           {**start, "attachment": {"type": "instructions", "files": "changed shape"}}])
    _write(project / f"{SESSION_SELF}.jsonl", [
        _first_turn(miner.SELF_PROMPT_HEADERS[0], SESSION_SELF), start])
    # An existing skill-only cursor must neither skip the backfill nor repeat the skill event.
    cache = skill_loads._default_cache(home)
    skill_loads._save_state(cache, {"version": skill_loads.STATE_VERSION, "files": {
        str(main): {"offset": main.stat().st_size, "skills": ["example"]}}})
    log = []
    result = skill_loads.nightly(home, log=log.append, no_push=True)
    assert result is not None and result.files_read == 3
    assert result.evidence_rows == 5 and result.inventories == 2
    assert result.events == 0 and not _spooled()
    assert result.unobserved == 1 and result.bad_rows == 1
    assert "1 session(s) not observed" in log[0]

    assert rule_evidence.presence(home, SESSION_A) == {
        "lrn-aaa10001", "lrn-aaa10003", "lrn-aaa10005", "lrn-aaa10006", "lrn-aaa10007"}
    assert rule_evidence.presence(home, SESSION_B) is None
    assert rule_evidence.presence(home, SESSION_SELF) is None
    idle = skill_loads.sweep(home)
    assert (idle.files_read, idle.evidence_rows) == (0, 0)
    _write(main, [{**warn, "timestamp": "2026-12-05T01:00:00Z"}])
    resumed = skill_loads.sweep(home)
    assert (resumed.files_read, resumed.evidence_rows) == (1, 1)
    now = datetime(2026, 12, 6, tzinfo=timezone.utc)
    window = rule_evidence.window(home, now=now)
    assert window.observed_since == at
    assert (window.observed_sessions, window.unobserved_sessions) == (1, 1)
    assert window.for_lesson("lrn-aaa10001").how == {"start": 1}
    assert window.for_lesson("lrn-aaa10006").how == {"on_demand": 1}
    assert window.for_lesson("lrn-aaa10005").how == {"skill": 1}
    assert window.for_lesson("lrn-aaa10007").blocked == 1
    hook = window.for_lesson("lrn-aaa10003")
    assert (hook.sessions, hook.warned, hook.last_at) == (1, 3, "2026-12-05T01:00:00Z")
    assert rule_evidence.window(home, days=1, now=now).for_lesson("lrn-aaa10003").warned == 1

    # A readable empty inventory proves absence. A damaged row cannot.
    other = project / f"{SESSION_B}.jsonl"
    other.write_text(json.dumps(_first_turn("hello", SESSION_B)) + "\n", encoding="utf-8")
    assert skill_loads.sweep(home).unobserved == 1
    assert rule_evidence.presence(home, SESSION_B) is None
    _write(other, [{**start, "attachment": {"type": "instructions", "files": []}}])
    assert skill_loads.sweep(home).unobserved == 0
    assert rule_evidence.presence(home, SESSION_B) == set()
    _write(other, [_row("Base directory for this skill: /skills/another\n- Test. *(lrn-aaa10008)*",
                        session=SESSION_B)], torn='{"torn":\n')
    assert skill_loads.sweep(home).bad_rows == 1
    assert rule_evidence.presence(home, SESSION_B) is None

    assert rule_evidence.window(home, now=now).for_lesson("lrn-aaa10008").sessions == 1

    # With no readable inventory a delivery still counts, but absence is unknown.
    skill_loads.sweep(home, skip={SESSION_A})
    partial = rule_evidence.window(home, now=now)
    assert partial.for_lesson("lrn-aaa10001") is None
    assert partial.for_lesson("lrn-aaa10008").how == {"skill": 1}


def test_rule_use_separates_observation_judgement_and_reports(tmp_path, monkeypatch):
    env = make_env(tmp_path)
    home = env.ledger
    hook, _ = route_hook(env, rid="lrn-bbbb1004")
    silent, _ = route_hook(env, rid="lrn-bbbb1005")
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    old, live, quiet = "lrn-bbbb1001", "lrn-bbbb1002", "lrn-bbbb1003"
    _write_always_loaded(home, old)
    _write_always_loaded(home, live)
    _write_skill_lesson(home, "s", quiet)
    resolved = home / "user" / "resolved"
    path = resolved / f"{old}.md"
    record = Record.from_path(path)
    record.set_status("superseded")
    record.set_superseded_by(live)
    record.write(path)
    path = resolved / f"{live}.md"
    record = Record.from_path(path)
    first, last = days_ago(3), days_ago(1)
    record.append_recurrence({"ts": first, "origin": "example", "ref": "accepted"})
    record.append_dismissed_suspect({"ts": last, "ref": "dismissed", "why": "example"})
    record.set_last_confirmed(last[:10])
    record.write(path)
    _tracked(home, [
        {"kind": "fire", "record": old, "ts": first, "outcome": "complied", "presence": "present",
         "origin": f"transcript:{SESSION_A}#L1"},
        {"kind": "fire", "record": live, "ts": last, "outcome": "suspected-violation",
         "origin": f"transcript:{SESSION_A}/subagents/agent-a#L4"},
        {"kind": "fire", "record": live, "ts": last, "presence": "present", "action": f"transcript:{SESSION_B}#L4"},
        {"kind": "fire", "record": old, "ts": first, "outcome": "complied",
         "origin": f"transcript:{SESSION_A}#L2"},
        {"kind": "fire", "record": live, "ts": last, "outcome": "complied", "presence": "absent"},
        {"kind": "fire", "record": live, "ts": first, "outcome": "complied", "presence": "unknown",
         "origin": f"transcript:{SESSION_A}#L3"},
        {"kind": "fire", "record": live, "ts": first, "outcome": "complied"},
        {"kind": "fire", "record": silent.id, "ts": first, "origin": f"transcript:{SESSION_A}#L5"},
        {"kind": "fire", "record": hook.id, "ts": first, "origin": f"transcript:{SESSION_A}#L6"},
        {"kind": "fire", "record": old, "ts": days_ago(8)},
        {"kind": "recurrence-suspect", "record": live, "ts": first, "nonce": "accepted"},
        {"kind": "recurrence-suspect", "record": live, "ts": last, "nonce": "open"},
        {"kind": "recurrence-suspect", "record": live, "ts": days_ago(45), "nonce": "older"},
    ])
    request = {"v": reads_wire.VERSION, "home": str(home), "read": "rule-use", "args": {"days": 7}}
    before = reads.answer_without_upkeep(home, request)
    assert before["ok"], before
    assert before["data"]["observed_since"] is None
    assert all(r["reached"]["sessions"] is None for r in before["data"]["rows"])
    initial = next(r for r in before["data"]["rows"] if r["id"] == live)
    assert initial["judged"]["checks"] == 2 and initial["judged_unknown"]["checks"] == 4
    root = tmp_path / "transcripts"
    warn = {"type": "attachment", "timestamp": last, "attachment": {
        "type": "hook_additional_context", "content": [f"self-learn {hook.id}: check"]}}
    _write(root / "project" / f"{SESSION_A}.jsonl", [_first_turn("check"), warn, warn, {
        "type": "attachment", "timestamp": last, "attachment": {
            "type": "instructions", "files": [{"content": f"- Example. *({live})*"}]}}])
    skill_loads.sweep(home, root=root)
    data = json.loads(json.dumps(reads.answer_without_upkeep(home, request)["data"]))
    assert data["window_days"] == 7 and data["observed_since"] == last
    rows = {r["id"]: r for r in data["rows"]}
    assert set(rows) == {live, quiet, hook.id, silent.id}
    assert rows[hook.id]["set_off"] == {
        "observable": True, "sessions": 1, "warned": 2, "blocked": 0, "last_at": last}
    assert rows[silent.id]["set_off"]["warned"] is None
    assert rows[silent.id]["reached"]["observable"] is False
    assert rows[hook.id]["judged"]["checks"] == 1
    assert rows[silent.id]["judged_unknown"]["checks"] == 1
    assert rows[silent.id]["judged_absent"]["checks"] == 0
    row = rows[live]
    assert row["placement"] == "always" and row["words"] > 0 and row["placed_by"] == "human"
    assert row["reach_by_configuration"]["state"] == "unmeasurable"
    assert row["reached"] == {"observable": True, "sessions": 1, "how": {"start": 1}, "last_at": last}
    assert row["set_off"]["observable"] is False and row["set_off"]["sessions"] is None
    assert row["judged"] == {"checks": 3, "kept": 1, "broken": 1, "unsure": 1,
                             "sessions": 2, "first_at": first, "last_at": last}
    assert row["judged_absent"]["checks"] == row["judged_absent"]["kept"] == 2
    assert row["judged_unknown"]["checks"] == row["judged_unknown"]["kept"] == 2
    assert row["came_back"] == {"reported": 3, "accepted": 1, "dismissed": 1,
                                "open": 2, "open_in_window": 1, "last_at": last}
    assert row["still_holding"] == {"last_at": last[:10]}
    assert rows[quiet]["reached"]["sessions"] == rows[quiet]["set_off"]["sessions"] == 0
    assert rows[quiet]["judged"]["checks"] == rows[quiet]["came_back"]["reported"] == 0
    bad = reads.answer_without_upkeep(home, {**request, "args": {"days": True}})
    assert bad["kind"] == reads_wire.KIND_BAD_REQUEST


def test_unconditional_rules_file_has_no_trigger(tmp_path, monkeypatch):
    env = make_env(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.ledger))
    claude = make_claude_dir(tmp_path, monkeypatch)
    record = route_rules_user(env, topic="always", record_id="lrn-cccc0001")
    write_rules_file(claude / "rules" / "always.md")
    root = tmp_path / "transcripts"
    _write(root / "project" / f"{SESSION_A}.jsonl", [_first_turn("check"), {
        "type": "attachment", "timestamp": days_ago(1), "attachment": {
            "type": "instructions", "files": [{"content": f"- Test. *({record.id})*"}]}}])
    skill_loads.sweep(env.ledger, root=root)
    reply = reads.answer_without_upkeep(env.ledger, {
        "v": reads_wire.VERSION, "home": str(env.ledger), "read": "rule-use", "args": {}})
    row, = reply["data"]["rows"]
    assert row["reach_by_configuration"]["reason"] == "loads-unconditionally"
    assert row["reached"]["how"] == {"start": 1}
    assert row["set_off"] == {"observable": False, "sessions": None, "warned": None,
                              "blocked": None, "last_at": None}


def test_guard_failure_does_not_count_as_a_block(tmp_path):
    home = make_home(tmp_path)
    root = tmp_path / "transcripts"
    prefix = "PreToolUse:Bash hook error: [guard]: self-learn lrn-cccc0002: "
    blocks = [{"type": "tool_result", "is_error": True, "content": prefix + message}
              for message in ("stop", "jq required but not found — failing closed\n")]
    _write(root / "project" / f"{SESSION_A}.jsonl", [_first_turn("check"),
           {"type": "attachment", "timestamp": days_ago(1),
            "attachment": {"type": "instructions", "files": []}},
           {"type": "user", "timestamp": days_ago(1), "message": {"content": blocks}}])
    sweep = skill_loads.sweep(home, root=root)
    counts = rule_evidence.window(home).for_lesson("lrn-cccc0002")
    assert counts.blocked == 1
    assert sweep.guard_errors == 1


def test_evidence_rebuilds_only_on_damage(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    root = tmp_path / "transcripts"
    monkeypatch.setenv("SELF_LEARN_TRANSCRIPTS_DIR", str(root))
    _write(root / "project" / f"{SESSION_A}.jsonl", [_first_turn("check"),
           {"type": "attachment", "timestamp": days_ago(1),
            "attachment": {"type": "instructions", "files": []}}])
    skill_loads.sweep(home)
    path = rule_evidence._path(skill_loads._default_cache(home))
    assert rule_evidence.presence(home, SESSION_A) == set()
    with closing(sqlite3.connect(path)) as db:
        db.execute("BEGIN EXCLUSIVE")
        busy = skill_loads.sweep(home)
        assert busy.evidence_unavailable
    assert rule_evidence.presence(home, SESSION_A) == set()
    with closing(sqlite3.connect(path)) as db:
        db.execute("DROP TABLE rules")
    for corrupt in (False, True):
        if corrupt:
            path.write_bytes(b"not a database")
        log = []
        result = skill_loads.nightly(home, log=log.append, no_push=True)
        assert result is not None and result.files_read == 1
        assert "rebuilt" in log[0]
        assert rule_evidence.presence(home, SESSION_A) == set()


def test_look_back_resumes_newest_first_without_budgeting_appends(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    root = tmp_path / "transcripts"
    monkeypatch.setenv("SELF_LEARN_TRANSCRIPTS_DIR", str(root))
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    request = {"v": reads_wire.VERSION, "home": str(home), "read": "rule-use", "args": {}}
    older = root / "project" / f"{SESSION_A}.jsonl"
    newer = root / "project" / f"{SESSION_B}.jsonl"
    start = {"type": "attachment", "timestamp": days_ago(1),
             "attachment": {"type": "instructions", "files": []}}
    _write(older, [_first_turn("older"), start])
    _write(newer, [_first_turn("newer", SESSION_B), start])
    os.utime(older, (1, 1))
    clock = 0
    original = skill_loads._scan

    def scan(*args, **kwargs):
        nonlocal clock
        result = original(*args, **kwargs)
        clock += 301
        return result

    monkeypatch.setattr(skill_loads, "_monotonic", lambda: clock)
    monkeypatch.setattr(skill_loads, "_scan", scan)
    log = []
    first = skill_loads.nightly(home, log=log.append, no_push=True)
    assert first.files_read == 1 and "1 file(s) left" in log[0]
    assert rule_evidence.presence(home, SESSION_B) == set()
    assert rule_evidence.presence(home, SESSION_A) is None
    assert rule_evidence.window(home).for_lesson("lrn-cccc0005") is None
    assert reads.answer_without_upkeep(home, request)["data"]["look_back"] == {
        "complete": False, "files_left": 1}

    warn = {"type": "attachment", "timestamp": days_ago(1), "attachment": {
        "type": "hook_additional_context", "content": ["self-learn lrn-cccc0003: check"]}}
    _write(newer, [warn])
    second = skill_loads.nightly(home, log=log.append, no_push=True)
    assert second.files_read == 2 and "0 file(s) left" in log[-1]
    assert rule_evidence.presence(home, SESSION_A) == set()
    assert rule_evidence.window(home).for_lesson("lrn-cccc0003").warned == 1
    assert rule_evidence.window(home).for_lesson("lrn-cccc0005").sessions == 0
    assert reads.answer_without_upkeep(home, request)["data"]["look_back"] == {
        "complete": True, "files_left": 0}
    assert skill_loads.sweep(home).files_read == 0


def test_partial_file_resumes_without_repeating_warnings_or_delaying_appends(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    root = tmp_path / "transcripts"
    main = root / "project" / f"{SESSION_A}.jsonl"
    start = {"type": "attachment", "timestamp": days_ago(1),
             "attachment": {"type": "instructions", "files": []}}
    warn = {"type": "attachment", "timestamp": days_ago(1), "attachment": {
        "type": "hook_additional_context", "content": ["self-learn lrn-cccc0004: check"]}}
    _write(main, [_first_turn("check"), start, warn, warn])
    clock = 0
    original = rule_evidence.Scan.observe

    def observe(scan, row, *args, **kwargs):
        nonlocal clock
        original(scan, row, *args, **kwargs)
        if row == warn:
            clock += 301

    with monkeypatch.context() as patch:
        patch.setattr(skill_loads, "_monotonic", lambda: clock)
        patch.setattr(rule_evidence.Scan, "observe", observe)
        assert skill_loads.sweep(home, root=root).files_left == 1
    assert rule_evidence.presence(home, SESSION_A) is None
    assert rule_evidence.window(home).for_lesson("lrn-cccc0004").warned == 1
    _write(main, [warn])
    with monkeypatch.context() as patch:
        patch.setattr(skill_loads, "LOOK_BACK_SECONDS", 0)
        assert skill_loads.sweep(home, root=root).files_left == 1
    assert rule_evidence.window(home).for_lesson("lrn-cccc0004").warned == 2
    # Grow past the measured size during the tail pass. History still
    # has just one warning left when the clock expires on that warning.
    _write(main, [warn])
    scan = skill_loads._scan

    def grow(*args, **kwargs):
        if kwargs["deadline"] is None:
            _write(main, [warn])
        return scan(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(skill_loads, "_scan", grow)
        patch.setattr(skill_loads, "_monotonic", lambda: clock)
        patch.setattr(rule_evidence.Scan, "observe", observe)
        assert skill_loads.sweep(home, root=root).files_left == 0
    assert rule_evidence.presence(home, SESSION_A) == {"lrn-cccc0004"}
    assert rule_evidence.window(home).for_lesson("lrn-cccc0004").warned == 5
    assert skill_loads.sweep(home, root=root).files_read == 0


def test_unreadable_history_leaves_session_unknown_without_holding_up_look_back(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    root = tmp_path / "transcripts"
    _write(root / "project" / f"{SESSION_A}.jsonl", [_first_turn("check"),
           {"type": "attachment", "timestamp": days_ago(1),
            "attachment": {"type": "instructions", "files": []}}])
    agent = root / "project" / SESSION_A / "subagents" / "agent-fake.jsonl"
    _write(agent, [_first_turn("subagent")])
    scan = skill_loads._scan

    def unreadable(path, *args, **kwargs):
        if path == agent:
            raise PermissionError
        return scan(path, *args, **kwargs)

    monkeypatch.setattr(skill_loads, "_scan", unreadable)
    result = skill_loads.sweep(home, root=root)
    assert result.unreadable == 1 and result.inventories == 1
    assert result.files_left == 0
    assert rule_evidence.presence(home, SESSION_A) is None
