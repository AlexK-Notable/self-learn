"""S-248: self-learn observes which sessions load which skill.

The 2026-12-07 health check found the skill bucket holding the most placed
lessons loaded by no session for a month, and nothing in self-learn noticed:
there was no observation of a skill load at all. These tests drive the
observation end to end over invented transcripts and a scratch ledger:

- one transcript row shape is a load, for both ways a skill starts (the
  Skill tool, and a typed ``/<name>``); a row that merely quotes the marker
  is not;
- the sweep reads main and subagent transcripts, spools one ``skill-load``
  event per skill per file, skips self-learn's own sessions and the skipped
  ones, reads only appended bytes on the next run, and records since when it
  has been watching;
- ``self-learn report`` gains a per-skill block, which says "not observed"
  (never zero) before any sweep;
- the overseer's catalogue health gains the never-loaded row and the join of
  always-loaded fires with the skills loaded in the same sessions;
- the steward's conditions carry the block.

Every transcript here is invented; nothing is read from a real one.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from self_learn import conditions, miner, report, skill_loads, telemetry
from self_learn.overseer import health
from self_learn.records import Record
from support import days_ago, make_home

SESSION_A = "aaaaaaaa-0000-4000-8000-000000000001"
SESSION_B = "bbbbbbbb-0000-4000-8000-000000000002"
SESSION_SELF = "cccccccc-0000-4000-8000-000000000003"
SESSION_SKIPPED = "dddddddd-0000-4000-8000-000000000004"


# ----------------------------------------------------------------- fixtures


def _row(text: str, *, meta: bool = True, tool: bool = True, ts: str = "2026-12-01T10:00:00.000Z",
         as_list: bool = True, session: str = SESSION_A) -> dict:
    row: dict = {
        "type": "user",
        "sessionId": session,
        "timestamp": ts,
        "message": {"role": "user", "content": [{"type": "text", "text": text}] if as_list else text},
    }
    if meta:
        row["isMeta"] = True
    if tool:
        row["sourceToolUseID"] = "toolu_invented"
    return row


def _load(name: str, **kw) -> dict:
    return _row(f"Base directory for this skill: /invented/skills/{name}\n\n# {name}\n\nbody", **kw)


def _first_turn(text: str, session: str = SESSION_A) -> dict:
    return {"type": "user", "sessionId": session, "timestamp": "2026-11-20T09:00:00.000Z",
            "message": {"role": "user", "content": text}}


def _write(path: Path, rows: list[dict], *, torn: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")
        if torn is not None:
            fh.write(torn)


def _spooled(kind: str = "skill-load") -> list[dict]:
    return [e for e in telemetry.read_spooled((kind,))]


def _write_skill_lesson(home: Path, skill: str, record_id: str) -> None:
    record = Record.create(
        type="behavior", scope=f"skill:{skill}", source="teach", kind="anti-pattern",
        trigger=f"About to do the thing {record_id} guards.", instruction="Do the corrective thing.",
        record_id=record_id,
    )
    record.set_routing({"routed_at": days_ago(40), "destination": "skill-md", "by": "human"})
    record.set_status("routed")
    resolved = home / "skills" / skill / "resolved"
    resolved.mkdir(parents=True, exist_ok=True)
    record.write(resolved / f"{record_id}.md")


def _write_always_loaded(home: Path, record_id: str) -> None:
    record = Record.create(
        type="behavior", scope="user", source="teach", kind="anti-pattern",
        trigger=f"About to do the thing {record_id} guards.", instruction="Do the corrective thing.",
        record_id=record_id,
    )
    record.set_routing({"routed_at": days_ago(60), "destination": "claude-md", "by": "human"})
    record.set_status("routed")
    resolved = home / "user" / "resolved"
    resolved.mkdir(parents=True, exist_ok=True)
    record.write(resolved / f"{record_id}.md")


def _tracked(home: Path, events: list[dict]) -> None:
    tdir = home / "telemetry"
    tdir.mkdir(parents=True, exist_ok=True)
    with (tdir / "invented.jsonl").open("a", encoding="utf-8") as fh:
        for i, event in enumerate(events):
            fh.write(json.dumps({"nonce": f"n{i:07d}", **event}) + "\n")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    base = tmp_path / "transcripts"
    base.mkdir()
    return base


# ----------------------------------------------------------------- one row


def test_the_skill_tool_row_is_a_load():
    assert skill_loads.load_of(_load("alpha")) == ("alpha", "tool")


def test_a_typed_slash_command_row_is_a_load_too():
    assert skill_loads.load_of(_load("alpha", tool=False)) == ("alpha", "command")


def test_a_string_content_row_and_a_trailing_slash_still_name_the_skill():
    row = _row("Base directory for this skill: /x/skills/beta/\n\nbody", as_list=False)
    assert skill_loads.load_of(row) == ("beta", "tool")


def test_a_row_that_only_quotes_the_marker_is_not_a_load():
    # positive control first: the same text in a meta row IS a load
    assert skill_loads.load_of(_load("alpha")) is not None
    pasted = _row("look: Base directory for this skill: /x/skills/alpha", meta=False, tool=False)
    assert skill_loads.load_of(pasted) is None
    typed_by_a_person = _row("Base directory for this skill: /x/skills/alpha", meta=False, tool=False)
    assert skill_loads.load_of(typed_by_a_person) is None
    not_first = _row("quoted\nBase directory for this skill: /x/skills/alpha")
    assert skill_loads.load_of(not_first) is None
    assert skill_loads.load_of({**_load("alpha"), "type": "assistant"}) is None


def test_a_name_that_is_not_an_id_is_refused():
    assert skill_loads.load_of(_row("Base directory for this skill: /x/skills/has space")) is None


# ----------------------------------------------------------------- the sweep


def _two_sessions(root: Path) -> None:
    project = root / "-invented-project"
    _write(project / f"{SESSION_A}.jsonl", [
        _first_turn("help me with tests"),
        _load("alpha", ts="2026-11-21T10:00:00.000Z"),
        _load("alpha", ts="2026-11-21T11:00:00.000Z"),  # a second load, same session
        _load("beta", tool=False, ts="2026-11-21T12:00:00.000Z"),
        _row("Base directory for this skill: /x/skills/gamma", meta=False, tool=False),  # pasted
    ])
    _write(project / SESSION_A / "subagents" / "agent-a1.jsonl", [
        _load("gamma", ts="2026-11-21T13:00:00.000Z"),
    ])
    _write(project / SESSION_A / "subagents" / "workflows" / "wf_x" / "agent-a2.jsonl", [
        _load("delta", ts="2026-11-21T13:30:00.000Z"),
    ])
    _write(project / f"{SESSION_SELF}.jsonl", [
        _first_turn(miner.SELF_PROMPT_HEADERS[0] + " rest of an invented prompt", SESSION_SELF),
        _load("alpha", session=SESSION_SELF),
    ])
    _write(project / f"{SESSION_SKIPPED}.jsonl", [
        _first_turn("a skipped copy", SESSION_SKIPPED),
        _load("alpha", session=SESSION_SKIPPED),
    ])


def test_the_sweep_spools_one_event_per_skill_per_file(tmp_path, root):
    home = make_home(tmp_path)
    _two_sessions(root)

    result = skill_loads.sweep(home, root=root, skip={SESSION_SKIPPED},
                               now=datetime(2026, 12, 7, tzinfo=timezone.utc))

    events = _spooled()
    got = sorted((e["session"], e["skill"], e["how"], e["subagent"]) for e in events)
    assert got == [
        (SESSION_A, "alpha", "tool", False),
        (SESSION_A, "beta", "command", False),
        (SESSION_A, "delta", "tool", True),
        (SESSION_A, "gamma", "tool", True),
    ]
    alpha = next(e for e in events if e["skill"] == "alpha")
    assert alpha["loaded_at"] == "2026-11-21T10:00:00Z"  # the first load's own time
    assert result.events == 4
    assert result.skipped_self == 1
    assert result.first_sweep is True
    assert result.observed_since == "2026-11-20T09:00:00Z"  # the earliest row on disk


def test_the_next_sweep_reads_only_what_was_appended(tmp_path, root):
    home = make_home(tmp_path)
    _two_sessions(root)
    skill_loads.sweep(home, root=root, skip={SESSION_SKIPPED})
    before = len(_spooled())
    main = root / "-invented-project" / f"{SESSION_A}.jsonl"

    # a torn last line is left for the run after
    _write(main, [_load("alpha"), _load("epsilon")], torn=json.dumps(_load("zeta"))[:40])
    second = skill_loads.sweep(home, root=root, skip={SESSION_SKIPPED})

    new = _spooled()[before:]
    assert [e["skill"] for e in new] == ["epsilon"]  # alpha was already filed for this file
    assert second.first_sweep is False
    assert second.observed_since == "2026-11-20T09:00:00Z"  # unchanged after the first sweep

    # the torn line completes: it is read now, exactly once
    with main.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_load("zeta"))[40:] + "\n")
    skill_loads.sweep(home, root=root, skip={SESSION_SKIPPED})
    assert [e["skill"] for e in _spooled()[before:]] == ["epsilon", "zeta"]


def test_a_skipped_session_is_never_read(tmp_path, root):
    home = make_home(tmp_path)
    _two_sessions(root)
    skill_loads.sweep(home, root=root, skip=set())
    assert any(e["session"] == SESSION_SKIPPED for e in _spooled())  # positive control
    telemetry.flush(home, push=False)

    other = tmp_path / "other"
    other.mkdir()
    _two_sessions(other)
    skill_loads.sweep(home, root=other, skip={SESSION_SKIPPED}, cache_dir=tmp_path / "c2")
    assert not any(e["session"] == SESSION_SKIPPED for e in _spooled())


def test_nightly_files_the_events_into_the_ledger(tmp_path, root, monkeypatch):
    home = make_home(tmp_path)
    _two_sessions(root)
    monkeypatch.setenv("SELF_LEARN_TRANSCRIPTS_DIR", str(root))
    lines: list[str] = []

    skill_loads.nightly(home, log=lines.append, no_push=True)

    filed = [e for e in telemetry.read_events(home) if e["kind"] == "skill-load"]
    assert {e["skill"] for e in filed} >= {"alpha", "beta", "gamma", "delta"}
    assert not _spooled()
    assert any("new load(s)" in line for line in lines)


def test_a_failed_sweep_logs_its_type_and_never_its_text(tmp_path, monkeypatch):
    home = make_home(tmp_path)

    def boom(_home):
        raise RuntimeError("words from a transcript /invented/path")

    monkeypatch.setattr(skill_loads, "sweep", boom)
    lines: list[str] = []
    assert skill_loads.nightly(home, log=lines.append) is None
    assert lines and "RuntimeError" in lines[0]  # positive control: the failure is named
    assert "words from a transcript" not in lines[0] and "/invented/path" not in lines[0]


def test_the_miner_run_calls_the_sweep(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    calls = []

    class ReachedWalk(Exception):
        pass

    def nightly(ledger, *, log, no_push):
        calls.append(("sweep", ledger, no_push))

    def walk(since):
        calls.append(("walk", since))
        raise ReachedWalk

    monkeypatch.setattr(miner, "initialized", lambda: True)
    monkeypatch.setattr(skill_loads, "nightly", nightly)
    monkeypatch.setattr(miner, "walk", walk)

    with pytest.raises(ReachedWalk):
        miner._run_locked(home, None, 0.0, "test-run", {}, no_push=True)
    assert calls == [("sweep", home, True), ("walk", None)]


# ----------------------------------------------------------------- the report


def test_skill_loads_count_the_compiled_destination_across_buckets(tmp_path):
    home = make_home(tmp_path)
    for n, (folder, scope, destination) in enumerate([
        ("user", "user", "new-skill"), ("projects/example", "project", "new-skill"),
        ("skills/s", "skill:s", "new-skill"), ("skills/s", "skill:s", "reference"),
        ("skills/s", "skill:s", "hook"),
    ]):
        record = Record.create(
            type="behavior", scope=scope, source="teach", kind="anti-pattern",
            trigger="Before writing.", instruction="Check first.", record_id=f"lrn-aaaaaaa{n}",
        )
        routing = {"routed_at": days_ago(40), "destination": destination, "by": "human"}
        if destination == "new-skill":
            routing["new_skill"] = "alpha"
        record.set_routing(routing)
        record.set_status("routed")
        resolved = home / folder / "resolved"
        resolved.mkdir(parents=True, exist_ok=True)
        record.write(resolved / f"{record.id}.md")

    assert skill_loads._placed_by_skill(home) == {"alpha": 3, "s": 1}


def test_report_says_not_observed_before_any_sweep(tmp_path):
    home = make_home(tmp_path)
    _write_skill_lesson(home, "alpha", "lrn-aaaaaaa1")

    facts = report.gather(home)

    block = facts["skill_loads"]
    assert block["state"] == "not-observed"
    assert [r["skill"] for r in block["skills"]] == ["alpha"]  # the bucket is listed
    assert block["skills"][0]["placed"] == 1
    assert block["skills"][0]["sessions_window"] is None  # ABSENT, never 0
    text = report.render_text(facts)
    assert "NOT OBSERVED YET" in text
    assert "alpha: 1 placed -- loads: ABSENT (not observed)" in text


def test_report_counts_sessions_per_skill_and_names_the_unloaded_one(tmp_path):
    home = make_home(tmp_path)
    for i, skill in enumerate(("alpha", "alpha", "beta")):
        _write_skill_lesson(home, skill, f"lrn-aaaaaab{i}")
    recent, old = days_ago(3), days_ago(50)
    _tracked(home, [
        {"ts": recent, "kind": "skill-load", "skill": "beta", "session": SESSION_A, "loaded_at": recent},
        {"ts": recent, "kind": "skill-load", "skill": "beta", "session": SESSION_A, "loaded_at": recent,
         "subagent": True},  # the same session again: counted once
        {"ts": recent, "kind": "skill-load", "skill": "beta", "session": SESSION_B, "loaded_at": recent},
        {"ts": old, "kind": "skill-load", "skill": "alpha", "session": SESSION_B, "loaded_at": old},
    ])

    facts = report.gather(home)
    rows = {r["skill"]: r for r in facts["skill_loads"]["skills"]}

    assert facts["skill_loads"]["state"] == "ok"
    assert rows["beta"]["sessions_window"] == 2
    assert rows["beta"]["placed"] == 1
    assert rows["alpha"]["placed"] == 2
    assert rows["alpha"]["sessions_window"] == 0
    assert rows["alpha"]["sessions_all_time"] == 1
    assert facts["skill_loads"]["observation_start"] == old  # the earliest event, no sweep here
    text = report.render_text(facts)
    assert "alpha: 2 placed -- 0 session(s)/30d, 1 ever, last loaded" in text
    assert "beta: 1 placed -- 2 session(s)/30d" in text


def test_skill_report_defers_zero_until_initial_look_back_finishes(tmp_path, root, monkeypatch):
    home = make_home(tmp_path)
    _write_skill_lesson(home, "omega", "lrn-aaaaaac2")
    _write(root / "project" / f"{SESSION_A}.jsonl", [_first_turn("one")])
    with monkeypatch.context() as patch:
        patch.setattr(skill_loads, "LOOK_BACK_SECONDS", 0)
        assert skill_loads.sweep(home, root=root).files_left == 1
    events = [{"kind": "skill-load", "skill": "other", "session": SESSION_B, "ts": days_ago(1)}]
    block = skill_loads.section(home, today=date.today(), events=events)
    assert block["skills"][0]["sessions_window"] is None
    text = "\n".join(skill_loads.render_lines(block))
    assert "history is still being read" in text and "1 file left" in text
    assert "not loaded since" not in text
    skill_loads.sweep(home, root=root)
    block = skill_loads.section(home, today=date.today(), events=events)
    assert block["skills"][0]["sessions_window"] == 0


def test_a_skill_never_loaded_says_since_when_it_was_watched(tmp_path, root):
    home = make_home(tmp_path)
    _write_skill_lesson(home, "omega", "lrn-aaaaaac1")
    _two_sessions(root)
    skill_loads.sweep(home, root=root, skip={SESSION_SKIPPED})

    block = report.gather(home, today=date(2026, 12, 7))["skill_loads"]

    assert block["state"] == "ok"
    assert block["observation_start"] == "2026-11-20T09:00:00Z"
    assert block["effective_window_days"] == 17  # fewer than 30 days observed
    row = block["skills"][0]
    assert (row["skill"], row["sessions_window"], row["last_loaded"]) == ("omega", 0, None)
    text = "\n".join(skill_loads.render_lines(block))
    assert "not loaded since 2026-11-20" in text
    assert "observed for only 17 day(s)" in text


# ----------------------------------------------------------------- the overseer


def test_the_overseer_is_told_which_skills_no_session_loaded(tmp_path):
    home = make_home(tmp_path)
    _write_skill_lesson(home, "alpha", "lrn-aaaaaad1")
    _write_skill_lesson(home, "beta", "lrn-aaaaaad2")
    _tracked(home, [
        {"ts": days_ago(40), "kind": "skill-load", "skill": "beta", "session": SESSION_B,
         "loaded_at": days_ago(40)},
        {"ts": days_ago(2), "kind": "skill-load", "skill": "beta", "session": SESSION_A,
         "loaded_at": days_ago(2)},
    ])

    rows = {row["kind"]: row for row in health.gather(home)}

    row = rows["skill-not-loaded"]
    assert row["state"] == "ok"
    assert row["window_days"] == 30
    assert [entry["skill"] for entry in row["value"]] == ["alpha"]  # beta was loaded: not listed


def test_the_overseer_row_claims_nothing_before_observation(tmp_path):
    home = make_home(tmp_path)
    _write_skill_lesson(home, "alpha", "lrn-aaaaaae1")
    rows = {row["kind"]: row for row in health.gather(home)}
    assert rows["skill-not-loaded"]["state"] == "not-observed"
    assert rows["skill-not-loaded"]["value"] == []
    assert rows["fired-lines-skill-loads"]["state"] == "not-observed"


def test_fires_join_the_skills_loaded_in_the_same_sessions(tmp_path):
    home = make_home(tmp_path)
    _write_always_loaded(home, "lrn-aaaaaaf1")
    _write_always_loaded(home, "lrn-aaaaaaf2")
    now = days_ago(1)
    s3, s4 = "eeeeeeee-0000-4000-8000-000000000005", "ffffffff-0000-4000-8000-000000000006"
    _tracked(home, [
        {"ts": now, "kind": "skill-load", "skill": "sweeps", "session": SESSION_A, "loaded_at": now},
        {"ts": now, "kind": "skill-load", "skill": "sweeps", "session": SESSION_B, "loaded_at": now},
        {"ts": now, "kind": "skill-load", "skill": "other", "session": SESSION_B, "loaded_at": now},
        {"ts": now, "kind": "skill-load", "skill": "other", "session": s3, "loaded_at": now},
        {"ts": now, "kind": "fire", "record": "lrn-aaaaaaf1", "origin": f"transcript:{SESSION_A}#L10",
         "presence": "unknown"},
        {"ts": now, "kind": "fire", "record": "lrn-aaaaaaf2", "origin": f"transcript:{s3}#L2",
         "presence": "absent"},
        {"ts": now, "kind": "fire", "record": "lrn-aaaaaaf1",
         "origin": f"transcript:{SESSION_B}/subagents/agent-x.jsonl#L4"},  # a subagent's line
        {"ts": now, "kind": "fire", "record": "lrn-aaaaaaf1", "origin": f"transcript:{s4}#L2"},
        {"ts": days_ago(45), "kind": "fire", "record": "lrn-aaaaaaf2",
         "origin": f"transcript:{s3}#L1"},  # outside the window
        {"ts": now, "kind": "fire", "record": "lrn-aaaaaaf2", "origin": "something-else"},
    ])

    rows = {row["kind"]: row for row in health.gather(home)}
    row = rows["fired-lines-skill-loads"]

    assert row["state"] == "ok"
    assert row["unjoinable_fires"] == 1
    assert [r["record"] for r in row["value"]] == ["lrn-aaaaaaf1"]
    joined = row["value"][0]
    assert joined["fired_sessions"] == 3
    # s4 has no load on file and no sweep here read it: not observed, never "no skill"
    assert joined["observed_sessions"] == 2
    assert joined["not_observed"] == 1
    assert joined["skills"] == [{"skill": "sweeps", "sessions": 2}, {"skill": "other", "sessions": 1}]


def test_a_replaced_lines_fires_count_for_its_successor():
    events = [
        {"ts": "2026-12-01T00:00:00Z", "kind": "fire", "record": "lrn-0000aaa1",
         "origin": f"transcript:{SESSION_A}#L1"},
        {"ts": "2026-12-01T00:00:00Z", "kind": "skill-load", "skill": "sweeps", "session": SESSION_A},
    ]
    joined = skill_loads.fire_skill_join(
        events, ["lrn-0000aaa2"], {"lrn-0000aaa1": "lrn-0000aaa2"},
        since="2026-11-01T00:00:00Z", observed_sessions=set(),
    )
    assert joined["rows"][0]["record"] == "lrn-0000aaa2"
    assert joined["rows"][0]["skills"] == [{"skill": "sweeps", "sessions": 1}]


def test_the_overseer_prompt_names_both_rows(tmp_path):
    from self_learn.overseer import run as overseer_run

    prompt = overseer_run._phase_b_prompt(tmp_path, (), ())
    assert health.SKILL_LOAD_FACTS_DOCTRINE in prompt
    assert "skill-not-loaded" in prompt
    assert "fired-lines-skill-loads" in prompt


# ----------------------------------------------------------------- the steward


def test_the_stewards_conditions_carry_the_skill_loads_block(tmp_path):
    home = make_home(tmp_path)
    _write_skill_lesson(home, "alpha", "lrn-aaaaaa01")
    keys = {item.key: item for item in conditions.steward_feed(home, [])}
    assert "report.skill_loads" in keys
    assert keys["report.skill_loads"].value["skills"][0]["skill"] == "alpha"


def test_the_event_kind_is_code_emitted_only():
    assert "skill-load" in telemetry.EVENT_KINDS
    assert "skill-load" not in telemetry.NOTE_KINDS


def test_the_window_bound_is_thirty_days_back():
    now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
    assert skill_loads.window_since(30, now) == (now - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------- S-252: a rewrite gets a full window


def _owned(home: Path, writes: dict[str, str]) -> None:
    """owned-skills.yaml with one live owned skill per name, last written at
    the given time."""
    lines = ["version: 1", "skills:"]
    for name, at in writes.items():
        lines += [
            f"  {name}:",
            "    status: live",
            f"    plugin: plugins/{name}",
            f"    created: {{at: '{days_ago(90)}', case: null, by: agent}}",
            f"    last_write: {{at: '{at}', case: null, by: agent, authored_sha256: '{'a' * 64}'}}",
        ]
    (home / "owned-skills.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_a_skill_rewritten_inside_the_window_is_marked_as_still_settling(tmp_path):
    home = make_home(tmp_path)
    _write_skill_lesson(home, "alpha", "lrn-aaaaaaf1")   # text written 3 days ago
    _write_skill_lesson(home, "gamma", "lrn-aaaaaaf2")   # text written 45 days ago
    _write_skill_lesson(home, "delta", "lrn-aaaaaaf3")   # not self-learn's: no write on record
    alpha_written = days_ago(3)  # read the clock once: a second call can land in the next second
    _owned(home, {"alpha": alpha_written, "gamma": days_ago(45)})
    _tracked(home, [
        {"ts": days_ago(40), "kind": "skill-load", "skill": "beta", "session": SESSION_B,
         "loaded_at": days_ago(40)},
    ])

    row = {r["kind"]: r for r in health.gather(home)}["skill-not-loaded"]
    by = {entry["skill"]: entry for entry in row["value"]}

    assert set(by) == {"alpha", "gamma", "delta"}  # positive control: all three are listed
    assert by["alpha"]["text_last_written"] == alpha_written
    assert by["alpha"]["days_since_text_written"] == 3
    assert by["alpha"]["settling"] is True          # a full window has not passed since the write
    assert by["gamma"]["days_since_text_written"] == 45
    assert by["gamma"]["settling"] is False         # written, a full window passed, still unloaded
    assert by["gamma"]["sessions_since_text_written"] == 0
    assert by["delta"]["text_last_written"] is None and by["delta"]["settling"] is False
    assert "settling" in health.SKILL_LOAD_FACTS_DOCTRINE
