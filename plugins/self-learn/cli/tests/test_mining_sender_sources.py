"""The sender sweep's unreadable sources (review B MAJOR 1, 2026-12-04).

The sweep reads every agent's sends so that a message an agent typed into a
session is never recorded as the person's own words. A source that cannot
be read used to mark the whole sweep incomplete, and every session waited
for it, for ever when the cause was lasting. Now:

- a transcript that grows while it is read is read as it stood; the sweep
  counts it complete;
- a source that truly cannot be read is named with its reason; sessions
  wait while that is new, and once the same source has been unreadable for
  three runs in a row the mine goes on without it and says so, every run,
  until it reads again.

No model is called: the engine tests' fake backend answers every call.
"""

from __future__ import annotations

import json
import os
import sqlite3

import pytest

from self_learn import cli, miner, provenance as p, refs
from self_learn.mining import sources, tasks as mining_tasks
from test_mining_engine import (  # noqa: F401 -- fixtures
    backend, home, host, root, run, session_rows, write_session,
)
from test_provenance import BRIEF, ORCH, write
from test_provenance_senders import bash, brief_file, harness, typed


@pytest.fixture(autouse=True)
def _own_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    p.forget()
    yield
    p.forget()


# ------------------------------------------------------------ the sweep


def test_a_transcript_growing_during_the_sweep_does_not_make_it_incomplete(tmp_path, monkeypatch):
    root = tmp_path / "transcripts"
    log = write(root, ORCH, [bash(f'herdr agent prompt worker "{BRIEF}"', 8)])
    parse, grown = p._claude_sends, []

    def append_while_reading(*args):
        if not grown:
            grown.append(True)
            with log.open("ab") as stream:  # a live session writes its next row
                stream.write((json.dumps(bash("echo later", 20)) + "\n").encode())
        return parse(*args)

    monkeypatch.setattr(p, "_claude_sends", append_while_reading)
    sent = p.sweep([root])
    assert grown  # control: the file did change during the read
    assert sent.complete and sent.unread == {}
    assert refs.role_of(typed(BRIEF, 10), sent=sent) == "agent"  # what was on disk was read


def test_an_unreadable_brief_is_named_with_its_reason(tmp_path):
    path = brief_file(tmp_path)
    root = tmp_path / "transcripts"
    write(root, ORCH, [bash(f'herdr agent prompt worker "$(cat \'{path}\')"', 8)])
    assert p.sweep([root]).complete  # control: readable, complete
    p.forget()
    path.write_bytes(b"\xff\xfe not utf-8")
    os.utime(path, (p._epoch("2099-10-19T12:00:01.000Z"),) * 2)
    sent = p.sweep([root])
    assert not sent.complete
    assert list(sent.unread) == [str(path)] and sent.unread[str(path)]


def test_an_unreadable_hermes_database_is_named(tmp_path):
    root = harness(tmp_path, "hermes", f"herdr agent prompt worker '{BRIEF}'", tmp_path)
    assert p.sweep([root]).complete  # control
    p.forget()
    with sqlite3.connect(root / "state.db") as db:  # Hermes changed its layout
        db.execute("ALTER TABLE messages RENAME TO messages_v2")
    sent = p.sweep([root])
    assert not sent.complete
    (name,) = sent.unread
    assert name == str(root / "state.db") and "Hermes" in sent.unread[name]


# ------------------------------------------------------------ the mine


def _unreadable(monkeypatch, store: dict[str, str]) -> None:
    """Every sweep the miner makes reports the sources in ``store``."""
    real = p.sweep

    def sweep(dirs, **kw):
        sent = real(dirs, **kw)
        return p.SentIndex(sent._sends, unread=dict(store))

    monkeypatch.setattr(p, "sweep", sweep)


def test_a_live_sender_transcript_does_not_hold_the_mine(home, root, backend, tmp_path, monkeypatch):
    sid = "s1srclve-0000"
    write_session(root, sid, session_rows(sid, host(tmp_path)))
    live = write(root, ORCH, [bash('herdr agent prompt worker "something else"', 8)])
    parse, grown = p._claude_sends, []

    def append_while_reading(*args):
        if not grown:
            grown.append(True)
            with live.open("ab") as stream:  # an overnight agent session keeps writing
                stream.write((json.dumps(bash("echo still working", 30)) + "\n").encode())
        return parse(*args)

    monkeypatch.setattr(p, "_claude_sends", append_while_reading)
    result = run(home)
    assert grown  # control: a sender transcript changed during the sweep
    assert result.status == "ok" and len(backend.specs) == 1
    assert result.engine.get("notices") is None
    assert sources.preflight(miner.miner_dir()) == []


def test_a_lasting_unreadable_source_holds_two_runs_then_is_skipped(home, root, backend, tmp_path, monkeypatch):
    # a source under the home folder is named with ``~``: keep the home folder
    # elsewhere, wherever this run's temporary folder happens to be
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "person"))
    sid = "s1srcunr-0000"
    write_session(root, sid, session_rows(sid, host(tmp_path)))
    bad = str(tmp_path / "root-owned" / "brief.md")
    _unreadable(monkeypatch, {bad: "permission denied"})
    seen: list[bool] = []
    real_tasks = miner._tasks_night

    def tasks_night(home_, run_id, result, **kw):
        seen.append(bool(kw.get("sent") is not None and kw["sent"].complete))
        return real_tasks(home_, run_id, result, **kw)

    monkeypatch.setattr(miner, "_tasks_night", tasks_night)
    for n in (1, 2):
        result = run(home)
        assert result.status == "failed" and backend.specs == []  # the session waits
        assert f"run {n} of {sources.SKIP_AFTER}" in result.engine["reason"]
        assert bad in result.engine["reason"]
    third = run(home)
    assert [s for s in backend.specs]  # the third run called the session
    assert third.status == "ok"
    (notice,) = third.engine["notices"]
    assert bad in notice and "permission denied" in notice and "skipped" in notice
    assert seen == [False, False, True]  # the unfinished-work check follows the same rule
    rows = [r for r in sources.preflight(miner.miner_dir()) if r.name == "sender-source-skipped"]
    assert len(rows) == 1 and bad in rows[0].detail
    # every run says it again while the source stays unreadable: one with
    # nothing new to read (no sweep, nothing counted), then one that sweeps
    fourth = run(home)
    assert fourth.engine["notices"] == [notice]
    sid2 = "s2srcunr-0000"
    write_session(root, sid2, session_rows(sid2, host(tmp_path)))
    fifth = run(home)
    assert fifth.engine["notices"] == [notice.replace("3 runs", "4 runs")]


def test_a_source_that_reads_again_clears_its_count_and_notice(home, root, backend, tmp_path, monkeypatch, capsys):
    sid = "s1srcclr-0000"
    write_session(root, sid, session_rows(sid, host(tmp_path)))
    store = {str(tmp_path / "flaky.md"): "could not be read"}
    _unreadable(monkeypatch, store)
    for _ in range(3):
        run(home)
    assert [r.name for r in sources.preflight(miner.miner_dir())] == ["sender-source-skipped"]
    store.clear()  # readable again
    sid2 = "s2srcclr-0000"
    write_session(root, sid2, session_rows(sid2, host(tmp_path)))
    again = run(home)
    assert again.engine.get("notices", []) == []
    assert sources.preflight(miner.miner_dir()) == []
    assert json.loads((miner.miner_dir() / sources.STATE_NAME).read_text()) == {}
    # a new failure of the same source starts again from run 1
    store[str(tmp_path / "flaky.md")] = "could not be read"
    sid3 = "s3srcclr-0000"
    write_session(root, sid3, session_rows(sid3, host(tmp_path)))
    held = run(home)
    assert held.status == "failed" and f"run 1 of {sources.SKIP_AFTER}" in held.engine["reason"]
    assert cli._cmd_doctor_miner(home) == 0
    assert "sender-source-unreadable" in capsys.readouterr().out


def test_a_tolerated_index_lets_the_task_check_read_typed_turns():
    entry = typed("finish the export later", 10)
    sent = p.SentIndex(unread={"/somewhere/brief.md": "permission denied"})
    with pytest.raises(ValueError, match="sender evidence"):
        mining_tasks._entry_texts(entry, sent)
    sent.tolerate({"/somewhere/brief.md"})
    assert mining_tasks._entry_texts(entry, sent) == [("YOU", "finish the export later")]
    partial = p.SentIndex(unread={"/a": "x", "/b": "y"})
    partial.tolerate({"/a"})
    assert not partial.complete  # one new source still holds


def test_the_task_check_waits_while_a_source_is_new_and_runs_once_it_is_skipped(tmp_path):
    from test_mining_tasks import NOW, FakeOutcome, FakeTracker, _spec_maker, item

    store = mining_tasks.Store(tmp_path / "t.json", {"s1#L4": item()})
    calls: list = []
    sent = p.SentIndex(unread={"/somewhere/brief.md": "permission denied"})
    rep = mining_tasks.night(store, tracker=FakeTracker(), root=tmp_path, make_spec=_spec_maker(calls),
                             call=lambda spec: pytest.fail("no paid check while a source is new"),
                             run_id="r1", cap=5, now=NOW, sent=sent)
    assert rep.ripe == 1 and calls == [] and store.items["s1#L4"]["checks"] == 0
    sent.tolerate({"/somewhere/brief.md"})
    mining_tasks.night(store, tracker=FakeTracker(), root=tmp_path, make_spec=_spec_maker(calls),
                       call=lambda spec: FakeOutcome(ok=True, stdout='{"decisions": []}'),
                       run_id="r2", cap=5, now=NOW, sent=sent)
    assert len(calls) == 1  # control: the check runs once the source is skipped
