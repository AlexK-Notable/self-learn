"""One unreadable lesson file and the rejected-lesson resurfacing (review B
m5, 2026-12-04).

The check for an existing resurfaced copy read every lesson file in the
ledger and raised on the first that did not parse, so every resurfacing
failed as land-failed on every run. Now that file alone is skipped (the run
already lists it among its unreadable records) and the resurfacing lands.
"""

from __future__ import annotations

from self_learn import miner
from self_learn.records import Record
from test_mining_engine import (  # noqa: F401 -- fixtures
    _sighting, backend, home, host, output, put_record, root, run, session_rows, write_session,
)
from support import commit_all


def test_a_rejected_lesson_resurfaces_beside_an_unreadable_lesson(home, root, backend, tmp_path):
    rid = "lrn-0000f1c3"
    put_record(home, rid, status="rejected")
    bad = home / "user" / "pending" / "lrn-0badf11e.md"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_bytes(b"\xff\xfe not a lesson")
    commit_all(home, "an unreadable lesson")
    for n in range(1, miner.REJECTED_RESURFACE_SIGHTINGS + 1):
        sid = f"s{n}rsunrd-0000"
        write_session(root, sid, session_rows(sid, host(tmp_path)))
        backend.answers[sid] = output(sightings=[_sighting(sid, rid)])
        result = run(home)
    assert [o["outcome"] for o in result.outcomes] == ["landed", "resurfaced"], result.outcomes
    assert "user/pending/lrn-0badf11e.md" in result.corrupt_records
    copies = [p for p in home.glob("user/pending/lrn-*.md") if p != bad]
    assert len(copies) == 1 and Record.from_path(copies[0]).id != rid  # the resurfaced copy, once
