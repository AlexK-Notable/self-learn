"""Damaged miner state from before the mirrored writer (review B m6,
2026-12-04).

A cursor file or an unfinished-work store damaged with no mirror (the old
writer kept one copy) used to raise on every run: the mine crashed every two
hours, or finished answers with tasks stayed in pending/ for ever, until a
person repaired the file. Now the run sets the damaged file aside under a
dated name in the cache, starts clean, and says so in its result. Cursors
start from the beginning of every transcript (the one position that cannot
skip unmined lines); moments already judged are skipped and a lesson whose
origin a record already holds is not landed again.
"""

from __future__ import annotations

import json

from self_learn import miner
from self_learn.mining import tasks as mining_tasks
from test_mining_engine import (  # noqa: F401 -- fixtures
    backend, home, host, lesson, output, pending, root, run, session_rows, write_session,
)


def _aside(name: str) -> list:
    return sorted(miner.miner_dir().glob(f"{name}.damaged-*"))


def test_a_damaged_cursor_file_is_set_aside_and_mining_starts_from_the_beginning(home, root, backend, tmp_path):
    sid = "s1dmgcur-0000"
    path = write_session(root, sid, session_rows(sid, host(tmp_path)))
    backend.answers[sid] = output([lesson()])
    assert len(run(home).landed) == 1  # control: mined once, cursor at the end
    cursors = miner.miner_dir() / "cursors.json"
    cursors.write_text("{damaged")  # an old single-copy write torn by a crash
    cursors.with_suffix(".json.bak").unlink()
    result = run(home)
    assert result.status in ("ok", "idle"), result.engine
    (aside,) = _aside("cursors.json")
    assert aside.read_text() == "{damaged"
    assert any("cursors.json" in n and "set aside" in n for n in result.engine["notices"])
    assert miner.initialized()  # never seeded forward-only, which would skip lines
    assert miner._load_cursors()[str(path)]["lines"] == 7  # read again from line 0
    assert len(pending(home)) == 1  # the same lesson is not landed twice


def test_a_damaged_task_store_is_set_aside_and_started_empty(home, root, backend, tmp_path):
    store = mining_tasks.store_path(miner.miner_dir())
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps({"version": 1, "items": {"k": {"key": "other"}}}))
    sid = "s1dmgtsk-0000"
    write_session(root, sid, session_rows(sid, host(tmp_path)))
    backend.answers[sid] = output([lesson()])
    result = run(home)
    (aside,) = _aside("tasks.json")
    assert json.loads(aside.read_text())["items"]["k"] == {"key": "other"}
    assert any("tasks.json" in n and "set aside" in n for n in result.engine["notices"])
    assert mining_tasks.Store.load(store).items == {}
    assert len(result.landed) == 1
