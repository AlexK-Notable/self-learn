"""Run the nightly miner on made-up turns, driving its own handlers."""
import json
import re

import pytest

from self_learn import miner, settings_plain
from self_learn.mining import contract, engine
from test_mining_engine import (FakeOutcome, asst, backend, cursor, home, host, journal_last, lesson, output, pending,
                                root, run, run_dir, typed, write_session)
from test_mining_tools import invoke
from test_usage_record import INIT, drive, every, reply, result

SID = "sample-0000"


def sample(root, size=10):
    cwd = host(root)
    data = [typed(SID, 1, "always check the report", cwd),
            asst(SID, 2, "first draft " + "word " * size, cwd), asst(SID, 3, "done", cwd),
            typed(SID, 4, "check the result too", cwd), asst(SID, 5, "second draft " + "word " * size, cwd),
            asst(SID, 6, "finished", cwd)]
    return write_session(root, SID, data)


def answer(line=1):
    return output([lesson(evidence=[{"line": line, "quote": "always check" if line == 1 else "check the result"}],
                          verification=None, incident_cost=None, steps=[])])


def test_retry_names_only_missing_pages_and_keeps_both_answers(home, root, monkeypatch):
    sample(root, 6000)
    specs = []

    def call(spec):
        specs.append(spec)
        if len(specs) == 1:
            for k, page in [(1, 1), (1, 2), (2, 1)]:
                assert not invoke(spec.mcp_toolset, "open_stretch", after_turn=k, page=page).is_error
            assert invoke(spec.mcp_toolset, "open_stretch", after_turn=2, page=3).is_error
            return FakeOutcome(True, answer(), cost_usd=0.25)
        assert not invoke(spec.mcp_toolset, "open_stretch", after_turn=2, page=2).is_error
        return FakeOutcome(True, answer(4), cost_usd=0.1)

    monkeypatch.setattr(miner, "_session_call", call)
    done = run(home)
    assert len(specs) == 2
    first, retry = specs
    assert "every new stretch" in first.append_system_prompt_file.read_text()
    assert "OPEN T1" in first.prompt and "OPEN T2" in first.prompt
    assert "T2 pages 2" in retry.prompt and "OPEN T1" not in retry.prompt
    assert first.usage.request == retry.usage.request and retry.usage.attempt == 2
    assert retry.skip_orphan_sweep and first.sidecar_key != retry.sidecar_key
    assert done.engine["cost_usd"] == 0.35 and len(pending(home)) == 2
    plans = run_dir(done) / "plans"
    original = json.loads((plans / f"{SID}.json").read_text())
    extra = json.loads((plans / f"{SID}~retry.json").read_text())
    assert extra["required_pages"] == {"2": [2]}
    assert extra["read_tokens_est"] < original["read_tokens_est"]
    assert journal_last()["unopened"] == []
    contract.load_run(run_dir(done))


def test_unopened_after_retry_is_counted_and_charged(home, root, monkeypatch):
    sample(root)
    monkeypatch.setattr(miner, "_session_call",
                        lambda spec: drive(monkeypatch, spec, INIT, reply(), result(result=output())))
    done = run(home)
    calls = every(home, "calls", "request_id, attempt, step")
    assert len(calls) == 2 and calls == [(calls[0][0], n, "mine.read-session") for n in (1, 2)]
    assert journal_last()["unopened"] == [{"session": SID, "turn": k, "pages": [1]} for k in (1, 2)]
    contract.load_run(run_dir(done))


@pytest.mark.parametrize("knob", ["MAX_RUN_USD", "MAX_SESSIONS_PER_RUN"])
def test_followup_obeys_run_limits(home, root, monkeypatch, knob):
    sample(root)
    monkeypatch.setenv("SELF_LEARN_MINER_" + knob, "1")
    calls = []

    def call(spec):
        calls.append(spec)
        return FakeOutcome(True, answer(), cost_usd=1.0)

    monkeypatch.setattr(miner, "_session_call", call)
    run(home)
    assert len(calls) == 1 and len(pending(home)) == 1
    assert len(journal_last()["unopened"]) == 2


def test_large_hidden_work_split_failure_keeps_first_answer_and_retries_rest(home, root, monkeypatch):
    path = sample(root, 1500)
    monkeypatch.setenv("SELF_LEARN_MINER_READ_TOKENS", "4000")
    monkeypatch.setenv("SELF_LEARN_MINER_PARALLEL", "1")
    calls = []

    def call(spec):
        calls.append(spec)
        if len(calls) == 2:
            return FakeOutcome(False, failure="exit", detail="not logged in")
        k = 1 if len(calls) == 1 else 2
        assert not invoke(spec.mcp_toolset, "open_stretch", after_turn=k).is_error
        return FakeOutcome(True, answer(1 if k == 1 else 4), cost_usd=0.1)

    monkeypatch.setattr(miner, "_session_call", call)
    done = run(home)
    assert len(calls) == 2
    assert "judged: L1–L3" in calls[0].prompt and "judged: L4–L6" in calls[1].prompt
    assert len(pending(home)) == 1 and cursor(path)["lines"] == 3
    contract.load_run(run_dir(done))
    run(home)
    assert "judged: L4–L6" in calls[2].prompt
    assert len(pending(home)) == 2 and cursor(path)["lines"] == 6


def test_read_limit_has_owner_help(home):
    assert engine.EngineSettings.resolve(home).read_tokens == 250000
    assert "session" in settings_plain.plain_for("miner.read_tokens").label.lower()


def test_single_long_exchange_never_reopens_earlier_pages_as_new(home, root, monkeypatch):
    cwd = host(root)
    rows = [typed(SID, 1, "read the sheets", cwd)]
    rows += [asst(SID, n, f"sheet {n} " + "column " * 700, cwd) for n in range(2, 12)]
    write_session(root, SID, rows)
    monkeypatch.setenv("SELF_LEARN_MINER_READ_TOKENS", "8000")
    monkeypatch.setenv("SELF_LEARN_MINER_PARALLEL", "1")
    calls = []

    def call(spec):
        calls.append(spec)
        for page in range(1, 20):
            got = invoke(spec.mcp_toolset, "open_stretch", after_turn=1, page=page)
            if "end of stretch" in got.text:
                break
        return FakeOutcome(True, output(), cost_usd=0.01)

    monkeypatch.setattr(miner, "_session_call", call)
    done = run(home)
    assert len(calls) > 1
    parts = [json.loads(p.read_text()) for p in (run_dir(done) / "plans").glob("*.json")]
    assert all(p["read_tokens_est"] <= 8000 for p in parts)
    assert all(p["required_pages"] for p in parts)


def test_an_earlier_gap_does_not_lose_later_drafts_or_skip_the_gap(home, root, monkeypatch):
    path = sample(root, 1500)
    monkeypatch.setenv("SELF_LEARN_MINER_READ_TOKENS", "4000")
    monkeypatch.setenv("SELF_LEARN_MINER_PARALLEL", "1")
    calls = []

    def call(spec):
        calls.append(spec)
        if len(calls) == 1:
            return FakeOutcome(False, failure="exit", detail="not logged in")
        for turn in re.findall(r"^OPEN T(\d+):", spec.prompt, re.M):
            invoke(spec.mcp_toolset, "open_stretch", after_turn=int(turn))
        return FakeOutcome(True, answer(4 if len(calls) == 2 else 1), cost_usd=0.1)

    monkeypatch.setattr(miner, "_session_call", call)
    run(home)
    assert len(pending(home)) == 1 and (cursor(path) or {"lines": 0})["lines"] == 0
    run(home)
    assert len(pending(home)) == 2 and cursor(path)["lines"] == 6
    assert "OPEN T1" in calls[2].prompt and "OPEN T2" not in calls[2].prompt


def test_bad_first_answer_cannot_be_marked_read_by_a_followup(home, root, monkeypatch):
    path = sample(root)
    calls = []

    def call(spec):
        calls.append(spec)
        if len(calls) == 1:
            invoke(spec.mcp_toolset, "open_stretch", after_turn=1)
            return FakeOutcome(True, "broken response", cost_usd=0.1)
        if len(calls) == 2:
            invoke(spec.mcp_toolset, "open_stretch", after_turn=2)
            return FakeOutcome(True, answer(4), cost_usd=0.1)
        invoke(spec.mcp_toolset, "open_stretch", after_turn=1)
        return FakeOutcome(True, answer(), cost_usd=0.1)

    monkeypatch.setattr(miner, "_session_call", call)
    run(home)
    assert (cursor(path) or {"lines": 0})["lines"] == 0
    run(home)
    assert len(calls) >= 3 and "OPEN T1" in calls[2].prompt
    assert len(pending(home)) == 2


def test_pages_with_subagent_reports_do_not_index_the_log_during_planning(home, root, monkeypatch):
    from self_learn.mining import tools

    cwd = host(root)
    path = write_session(root, SID, [typed(SID, 1, "go", cwd),
        dict(asst(SID, 2, "", cwd), message={"content": [
            dict(type="tool_use", name="Agent", id="x", input={"prompt": "inspect"})]}),
        dict(type="user", toolUseResult={"agentId": "a"}, message={"content": [
            dict(type="tool_result", tool_use_id="x", content="done")]})])
    log = path.parent / SID / "subagents" / "agent-a.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text(json.dumps(asst(SID, 1, "local report", cwd)) + "\n")
    monkeypatch.setattr(tools.SessionTools, "_log", lambda *a: pytest.fail("built a search index"))
    received = []

    def call(spec):
        received.append(invoke(spec.mcp_toolset, "open_stretch", after_turn=1).text)
        return FakeOutcome(True, output(), cost_usd=0.1)

    monkeypatch.setattr(miner, "_session_call", call)
    run(home)
    assert "local report" in received[0]


def test_tool_heavy_single_turn_continues_after_session_ceiling(home, root, monkeypatch):
    cwd = host(root)
    rows = [typed(SID, 1, "check the report", cwd)]
    for n in range(50):
        rows.extend([dict(asst(SID, 2*n + 2, "", cwd), message={"content": [
            dict(type="tool_use", name="Bash", id=str(n), input={"command": "inspect " + "item " * 60})]}),
            dict(type="user", message={"content": [
                dict(type="tool_result", tool_use_id=str(n), content="some output " * 25)]})])
    path = write_session(root, SID, rows)
    monkeypatch.setenv("SELF_LEARN_MINER_READ_TOKENS", "6000")
    monkeypatch.setenv("SELF_LEARN_MINER_MAX_SESSIONS_PER_RUN", "1")
    seen = []

    def call(spec):
        for page in range(1, 6):
            reply = invoke(spec.mcp_toolset, "open_stretch", after_turn=1, page=page)
            if not reply.is_error:
                seen.extend(int(n) for n in re.findall(r"^L(\d+) TOOL Bash", reply.text, re.M))
        return FakeOutcome(True, output(), cost_usd=0.01)

    monkeypatch.setattr(miner, "_session_call", call)
    for night in range(6):
        done = run(home)
        plans = list((run_dir(done) / "plans").glob("*.json"))
        assert len(plans) == 1
        planned = json.loads(plans[0].read_text())
        assert planned["read_tokens_est"] <= 6000 and planned["required_pages"]
        if cursor(path)["lines"] == len(rows):
            break
    assert night > 0 and set(seen) == set(range(2, 102, 2))


def test_nothing_hidden_is_explicit_and_needs_no_second_look(home, root, backend):
    cwd = host(root)
    write_session(root, SID, [typed(SID, 1, "go", cwd), asst(SID, 2, "ready", cwd)])
    run(home)
    spec, = backend.specs
    assert "HIDDEN T1: none" in spec.prompt and "OPEN T1" not in spec.prompt
