"""Tool errors during the unfinished-work check (review B m7, 2026-12-04).

Any tool error used to leave its item undecided without counting a check,
so one bad argument from the model (two-letter words, a project that is not
listed) kept the item re-checked, at cost, every night until it expired;
and one unreadable transcript failed every search in its folder. Now only
data that cannot be read leaves an item undecided, every undecided item
counts a check, and an unreadable transcript is skipped and counted.
"""
from __future__ import annotations

import os
from datetime import timedelta

import pytest

from self_learn.mining import tasks as mt
from self_learn.mining.tracker import TrackerError
from test_usage_limits import noted  # noqa: F401
from test_mining_tasks import (  # noqa: F401 -- helpers
    NOW, FakeOutcome, FakeTracker, _line, _spec_maker, decisions, file_it, item, no_live_znote,
)


def _tools(tmp_path, **kw):
    rootdir = tmp_path / "projects"
    own = rootdir / "-w-repo" / "s1.jsonl"
    own.parent.mkdir(parents=True)
    own.write_text(_line("assistant", "2026-11-01T10:00:00Z", "the README needs the dry-run flag", 1) + "\n"
                   + _line("assistant", "2026-11-01T11:00:00Z", "README now documents dry-run", 2) + "\n")
    it = item(transcript=str(own), project_dir="-w-repo", line=1, entry_ts="2026-11-01T10:00:00Z")
    return mt.CheckTools({"T1": it}, rootdir, FakeTracker(), frozenset({"host-repo"}), **kw), rootdir


def test_a_bad_argument_is_answered_but_never_poisons_the_item(tmp_path):
    tools, _root = _tools(tmp_path)
    assert tools.dispatch("search_later_sessions", {"item": "T1", "words": "a b"}).is_error
    assert tools.dispatch("tracker_items", {"item": "T1", "project": "nope"}).is_error
    assert tools.errors == set()

    def broken(*a, **kw):
        raise RuntimeError("synthetic: the store is gone")

    tools.tracker.items = broken  # data that cannot be read does
    assert tools.dispatch("tracker_items", {"item": "T1", "project": "host-repo"}).is_error
    assert tools.errors == {"T1"}


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permissions and a non-root user")
def test_an_unreadable_transcript_is_skipped_and_counted(tmp_path):
    tools, rootdir = _tools(tmp_path)
    locked = rootdir / "-w-repo" / "s2.jsonl"
    locked.write_text(_line("assistant", "2026-11-02T10:00:00Z", "README dry-run elsewhere", 1) + "\n")
    locked.chmod(0)
    try:
        reply = tools.dispatch("search_later_sessions", {"item": "T1", "words": "README dry-run"})
    finally:
        locked.chmod(0o600)
    assert not reply.is_error and "README now documents dry-run" in reply.text
    assert "1 later session file(s) could not be read" in reply.text
    assert tools.errors == set()


def test_an_item_whose_data_cannot_be_read_still_counts_its_checks(tmp_path):
    s = mt.Store(tmp_path / "t.json", {"s1#L4": item()})

    class Down(FakeTracker):
        def search_notes(self, query, project=None, limit=5):
            raise TrackerError("synthetic note outage")

    def check(spec):
        import asyncio

        tools = {t.name: t for t in spec["toolset"].tools}
        reply = asyncio.run(tools["search_notes"].handler({"item": "T1", "project": "host-repo",
                                                           "query": "where is the export flag documented"}))
        assert reply.is_error  # control: the data was unavailable
        return FakeOutcome(ok=True, stdout=decisions(file_it()))

    for n in range(mt.MAX_CHECKS):
        rep = mt.night(s, tracker=Down(), root=tmp_path, make_spec=_spec_maker([]), call=check,
                       run_id=f"r{n}", cap=5, now=NOW)
        assert rep.skipped == int(n == mt.MAX_CHECKS - 1)
    assert s.items["s1#L4"]["status"] == "skipped" and s.items["s1#L4"]["decision"]["reason"] == "unchecked"


def test_an_incomplete_sender_sweep_is_never_counted_against_the_item(tmp_path, monkeypatch):
    tools, _root = _tools(tmp_path)

    def incomplete(*a, **kw):
        raise mt.SenderIncomplete("sender evidence is incomplete")

    monkeypatch.setattr(tools, "search_later_sessions", incomplete)
    assert tools.dispatch("search_later_sessions", {"item": "T1", "words": "README"}).is_error
    assert tools.held == {"T1"} and tools.errors == set()


def test_how_many_items_a_night_checks_and_how_often(tmp_path, noted):  # noqa: F811
    """Both are the person's numbers (S-290): one item a night, dropped after two checks without a decision."""
    s = mt.Store(tmp_path / "t.json", {k: item(k) for k in ("s1#L4", "s2#L4")})
    notes = []
    for n in range(2):
        rep = mt.night(s, tracker=FakeTracker(), root=tmp_path, make_spec=_spec_maker([]),
                       call=lambda spec: FakeOutcome(ok=True, stdout=decisions()), run_id=f"r{n}", cap=5, now=NOW,
                       per_night=1, tries=2)
        notes.append(rep.skipped)
    assert notes == [0, 1] and s.items["s2#L4"]["checks"] == 0
    assert s.items["s1#L4"]["decision"]["note"] == "no usable decision in two checks"
    assert (2, 0, 2, True, 1, "tasks", "dropped") in noted["miner.tasks_tries"]


def test_the_nightly_step_goes_by_the_settings(tmp_path, monkeypatch):
    from self_learn import miner

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    got = {}
    monkeypatch.setattr(mt, "night", lambda store, **kw: got.update(kw) or mt.NightReport(dry_run=False))
    miner._tasks_night(tmp_path, "r", miner.MineResult(status="ok"), tracker=FakeTracker())
    assert (got["per_night"], got["tries"]) == (8, 3)
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_MINER_TASKS_CHECKED_PER_NIGHT", "2")
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_MINER_TASKS_TRIES", "5")
    miner._tasks_night(tmp_path, "r", miner.MineResult(status="ok"), tracker=FakeTracker())
    assert (got["per_night"], got["tries"]) == (2, 5)


@pytest.mark.parametrize("checked", [True, False])
def test_a_second_run_of_a_night_checks_only_what_is_left_of_it(tmp_path, monkeypatch, checked, noted):  # noqa: F811
    """The reading failed and is tried again two hours later, through the same step, whatever came of the first check."""
    from self_learn import miner

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_MINER_TASKS_CHECKED_PER_NIGHT", "2")
    monkeypatch.setattr(miner, "transcripts_root", lambda home: tmp_path)
    path, clock, taken, on_disk = mt.store_path(miner.miner_dir()), [NOW], [], []
    mt.Store(path, {k: item(k) for k in (f"s{n}#L4" for n in range(1, 8))}).save()
    monkeypatch.setattr(mt, "_now", lambda: clock[0])

    def check(batch, **kw):
        taken.append({i["key"] for i in batch})
        on_disk.append(mt.Store.load(path).tonight(clock[0]))  # looked at below: what is raised in here is caught
        for i in batch if checked else ():
            i["status"] = "skipped"
        return mt.CheckOutcome(decided=len(batch)) if checked else mt.CheckOutcome(failure="no answer")
    monkeypatch.setattr(mt, "check_batch", check)

    def run(hours):
        clock[0] += timedelta(hours=hours)
        miner._tasks_night(tmp_path, "r", miner.MineResult(status="ok"), tracker=FakeTracker())
        return [len(keys) for keys in taken]
    assert (run(0), run(2)) == ([2], [2])
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_MINER_TASKS_CHECKED_PER_NIGHT", "3")
    assert (run(1), run(1)) == ([2, 1], [2, 1]) and not taken[0] & taken[1]  # one more is allowed, and that is another one
    assert run(22) == [2, 1, 3]  # the next night has all of its own
    assert on_disk == [taken[0], taken[0] | taken[1], taken[2]]  # counted before the call, which may not come back
    assert (True, 5, "tasks", "waits") in [n[3:] for n in noted["miner.tasks_checked_per_night"]]
