"""A cursor holds only the pages a later night still owes."""
import json

from self_learn import miner
from test_mining_engine import (FakeOutcome, asst, backend, cursor, home, host, journal_last, lesson,
                                output, pending, root, run, typed)
from test_mining_read_parts import SID, answer, sample
from test_mining_tools import invoke


def test_next_night_only_requests_missing_page_and_keeps_waiting_findings(home, root, monkeypatch):
    path = sample(root, 6000)
    monkeypatch.setenv("SELF_LEARN_MINE_CAP_PER_SESSION", "0")
    specs = []

    def call(spec):
        specs.append(spec)
        if len(specs) == 1:
            for k, page in [(1, 1), (1, 2), (2, 1)]:
                invoke(spec.mcp_toolset, "open_stretch", after_turn=k, page=page)
            return FakeOutcome(True, answer(), cost_usd=0.01)
        if len(specs) == 2:
            second = json.loads(answer(4))
            second["lessons"][0]["trigger"] = "Before accepting the second result"
            return FakeOutcome(True, json.dumps(second), cost_usd=0.01)
        invoke(spec.mcp_toolset, "open_stretch", after_turn=2, page=2)
        return FakeOutcome(True, output(), cost_usd=0.01)

    monkeypatch.setattr(miner, "_session_call", call)
    run(home)
    assert journal_last()["waiting"]["still_waiting"] == 2 and not pending(home)
    with path.open("a") as f:
        f.write(json.dumps(typed(SID, 7, "appended work", host(root))) + "\n")
    run(home)
    assert len(specs) == 3
    prompt = specs[-1].prompt
    assert "T2 pages 2." in prompt and "OPEN T1" not in prompt and "appended work" not in prompt
    assert lesson()["trigger"] in prompt and lesson()["instruction"] in prompt
    assert "Before accepting the second result" in prompt
    assert cursor(path)["lines"] == 6 and journal_last()["unopened"] == []
    run(home)
    assert "appended work" in specs[-1].prompt and cursor(path)["lines"] == 7


def test_perpetually_missed_pages_are_given_up_per_cursor(home, root, monkeypatch):
    import time

    path = sample(root)
    monkeypatch.setenv("SELF_LEARN_MINER_MAX_SESSIONS_PER_RUN", "1")
    specs = []
    now = time.time()

    def call(spec):
        specs.append(spec)
        invoke(spec.mcp_toolset, "open_stretch", after_turn=1)
        return FakeOutcome(True, output(), cost_usd=0.01)

    monkeypatch.setattr(miner, "_session_call", call)
    expected = [{"session": SID, "turn": 2, "pages": [1]}]
    for day in (0, 0, 1, 2):
        monkeypatch.setattr(time, "time", lambda: now + day * 86400)
        run(home)
        if day < 2:
            assert journal_last()["unopened"] == expected
            assert not (cursor(path) or {}).get("lines")
    assert journal_last().get("given_up") == expected
    assert cursor(path)["lines"] == 6 and journal_last()["cursors_held"] == 0
    before = len(specs)
    run(home)
    assert len(specs) == before
    with path.open("a") as f:
        for e in (typed(SID, 7, "another", host(root)), asst(SID, 8, "draft", host(root)),
                  asst(SID, 9, "done", host(root))):
            f.write(json.dumps(e) + "\n")
    run(home)
    assert journal_last()["unopened"] == [{"session": SID, "turn": 3, "pages": [1]}]
    assert not journal_last().get("given_up") and cursor(path)["lines"] == 6


def test_only_incomplete_part_returns_even_if_next_part_was_saved(home, root, monkeypatch):
    path = sample(root, 3500)
    monkeypatch.setenv("SELF_LEARN_MINER_PARALLEL", "1")
    monkeypatch.setenv("SELF_LEARN_MINER_READ_TOKENS", "10000")
    specs = []

    def call(spec):
        specs.append(spec)
        if len(specs) == 2:
            invoke(spec.mcp_toolset, "open_stretch", after_turn=2)
        if len(specs) > 3:
            invoke(spec.mcp_toolset, "open_stretch", after_turn=1)
        return FakeOutcome(True, output(), cost_usd=0.01)

    monkeypatch.setattr(miner, "_session_call", call)
    run(home)
    assert len(specs) == 3 and journal_last()["unopened"] == [{"session": SID, "turn": 1, "pages": [1]}]
    run(home)
    assert len(specs) == 4 and "T1 pages 1." in specs[-1].prompt
    assert cursor(path)["lines"] == 6
    run(home)
    assert len(specs) == 4


def test_replaced_transcript_does_not_reuse_old_page_numbers(home, root, monkeypatch):
    path = sample(root)
    monkeypatch.setenv("SELF_LEARN_MINER_MAX_SESSIONS_PER_RUN", "1")
    specs = []

    def call(spec):
        specs.append(spec)
        invoke(spec.mcp_toolset, "open_stretch", after_turn=1)
        return FakeOutcome(True, answer() if len(specs) == 1 else output(), cost_usd=0.01)

    monkeypatch.setattr(miner, "_session_call", call)
    run(home)
    assert journal_last()["unopened"] == [{"session": SID, "turn": 2, "pages": [1]}]
    path.write_text(path.read_text().replace("always check the report", "a different job"))
    run(home)
    assert "a different job" in specs[1].prompt and "OPEN T1" in specs[1].prompt
    assert lesson()["trigger"] not in specs[1].prompt


def test_even_failed_page_only_reads_have_a_last_night(home, root, monkeypatch):
    import time

    path = sample(root)
    now = time.time()
    monkeypatch.setenv("SELF_LEARN_MINER_MAX_SESSIONS_PER_RUN", "1")
    specs = []

    def call(spec):
        specs.append(spec)
        if len(specs) == 1:
            invoke(spec.mcp_toolset, "open_stretch", after_turn=1)
            return FakeOutcome(True, answer(), cost_usd=0.01)
        invoke(spec.mcp_toolset, "open_stretch", after_turn=2)
        return FakeOutcome(False, failure="exit", detail="not logged in")

    monkeypatch.setattr(miner, "_session_call", call)
    for day in (0, 1, 2):
        monkeypatch.setattr(time, "time", lambda: now + day * 86400)
        run(home)
        if day < 2:
            assert not (cursor(path) or {}).get("lines")
    assert journal_last()["given_up"] == [{"session": SID, "turn": 2, "pages": [1]}]
    assert len(specs) == 3 and cursor(path)["lines"] == 6
    assert journal_last()["sessions_saved"] == 0 and len(pending(home)) == 1


def test_two_incomplete_parts_resume_their_original_pages_and_findings(home, root, monkeypatch):
    path = sample(root, 3500)
    monkeypatch.setenv("SELF_LEARN_MINER_READ_TOKENS", "10000")
    monkeypatch.setenv("SELF_LEARN_MINER_PARALLEL", "1")
    specs = []

    def call(spec):
        specs.append(spec)
        k = 1 if len(specs) % 2 else 2
        if len(specs) <= 2:
            draft = json.loads(answer(1 if k == 1 else 4))
            draft["lessons"][0]["trigger"] = f"Before submitting the answer to question {k}"
            return FakeOutcome(True, json.dumps(draft), cost_usd=0.01)
        if len(specs) > 4:
            invoke(spec.mcp_toolset, "open_stretch", after_turn=k)
        return FakeOutcome(True, output(), cost_usd=0.01)

    monkeypatch.setattr(miner, "_session_call", call)
    run(home)
    assert len(specs) == 4
    monkeypatch.setenv("SELF_LEARN_MINER_READ_TOKENS", "250000")
    run(home)
    assert len(specs) == 6
    for k, spec in enumerate(specs[-2:], 1):
        assert f"T{k} pages 1." in spec.prompt and f"answer to question {k}" in spec.prompt
    assert cursor(path)["lines"] == 6 and journal_last()["unopened"] == []


def test_malformed_review_hint_falls_back_to_full_read(home, root, backend):
    path = sample(root)
    cursors = miner._load_cursors()
    cursors[str(path)] = {"size": 0, "lines": 0, "page_reviews": [{"first": "broken"}]}
    miner._save_cursors(cursors)
    run(home)
    assert len(backend.specs) == 1 and "OPEN T1" in backend.specs[0].prompt
    assert cursor(path)["lines"] == 6 and "page_reviews" not in cursor(path)
