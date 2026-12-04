"""A task whose title is only whitespace (review B m4, 2026-12-04).

The model contract allows an 8-character title made of spaces; normalised,
it became "", which the saved-answer check refuses, so the whole waiting
answer (its lessons included) read as unreadable after its cursor had moved.
Now such a task is dropped where it is checked, and an answer already saved
with a bad task still reads: the bad task alone is left out.
"""

from __future__ import annotations

import json

from self_learn import miner
from self_learn.mining import tasks as mining_tasks, waiting as mining_waiting
from test_mining_engine import (  # noqa: F401 -- fixtures
    home, host, lesson, pending, root, run, write_session,
)
from test_mining_tasks import answer, cbackend, store, task, task_rows  # noqa: F401 -- fixtures

LESSON = dict(evidence=[{"line": 3, "quote": "you never ran make check"}], steps=[],
              verification=None, incident_cost=None)


def test_a_blank_title_is_dropped_and_the_answer_stays_readable(home, root, cbackend, tmp_path, monkeypatch):
    sid = "s1blankt-0000"
    write_session(root, sid, task_rows(sid, host(tmp_path)))
    cbackend.answers[sid] = answer(lessons=[lesson(**LESSON)], tasks=[task(title=" " * 12)])

    def refused(*a, **kw):
        raise OSError("synthetic: the landing waits")

    with monkeypatch.context() as m:
        m.setattr(miner, "create_record", refused)
        first = run(home)
    assert first.status == "ok"
    out = json.loads((miner.miner_dir() / "runs" / first.run_id / "tasks" / f"{sid}.json").read_text())
    assert out["tasks"] == [] and [d["reason"] for d in out["drops"]] == ["bad-output"]
    answers, broken = mining_waiting.load_all(miner.miner_dir())
    assert broken == [] and len(answers) == 1  # the lesson still waits, readable
    second = run(home)
    assert len(second.landed) == 1 and len(pending(home)) == 1


def test_an_answer_saved_with_a_bad_task_still_lands_its_lessons(home, root, cbackend, tmp_path, monkeypatch):
    sid = "s1badsvd-0000"
    write_session(root, sid, task_rows(sid, host(tmp_path)))
    cbackend.answers[sid] = answer(lessons=[lesson(**LESSON)], tasks=[task()])

    def refused(*a, **kw):
        raise OSError("synthetic: the landing waits")

    with monkeypatch.context() as m:
        m.setattr(miner, "create_record", refused)
        m.setattr(mining_tasks.Store, "save", refused)  # keep the task out of the store for now
        run(home)
    # an answer an older build saved: its task's title normalised to ""
    folder = mining_waiting.pending_dir(miner.miner_dir())
    for path in [*folder.glob("*.json"), *folder.glob("*.json.bak")]:
        doc = json.loads(path.read_text())
        doc["tasks"][0]["title"] = ""
        path.write_text(json.dumps(doc))
    answers, broken = mining_waiting.load_all(miner.miner_dir())
    assert broken == [] and answers[0].doc["tasks"] == []
    assert answers[0].doc["tasks_unreadable"] == 1
    second = run(home)
    assert len(second.landed) == 1 and len(pending(home)) == 1
    assert store().items == {}  # the bad task is left out, nothing else is
