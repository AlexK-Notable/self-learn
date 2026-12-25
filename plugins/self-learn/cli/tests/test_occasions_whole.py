"""One lesson through every part: logs, reader, second look, ledger, steward, overseer and page."""

import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from self_learn import occasions, reads, refs, steward, steward_inputs
from self_learn.occasions import job
from self_learn.overseer import health
from self_learn.primitives import chrono
from self_learn.records import Record
from test_occasions_reader import desk, fires, report, said, settle, uid  # noqa: F401
from test_skill_loads import _write

LESSON = "lrn-abc0000a"
SESSION = uid("a session")


def place(home, trigger):
    """A lesson in a skill, in place for two months."""
    record = Record.create(type="behavior", scope="skill:s", source="teach", kind="anti-pattern", trigger=trigger,
                           instruction="Ask before you do it.", record_id=LESSON)
    record.set_routing({"routed_at": chrono.now_iso(datetime.now(timezone.utc) - timedelta(days=60)),
                        "destination": "skill-md", "by": "human"})
    record.set_status("routed")
    folder = home / "skills" / "s" / "resolved"
    folder.mkdir(parents=True, exist_ok=True)
    record.write(folder / f"{LESSON}.md")


def page(home):
    got = reads.answer_without_upkeep(home, {"v": reads.wire.VERSION, "home": str(home), "read": "record",
                                             "args": {"record_id": LESSON}})
    assert got["ok"], got
    return got["data"]["occasions"]


def overseer(home):
    rows, without = health.lesson_occasion_rows(home, chrono.now_iso(datetime.now(timezone.utc) - timedelta(days=7)))
    assert not [row for row in rows if row["state"] == "unavailable"], rows
    return {row["kind"].removeprefix("occasions-"): row for row in rows}, without


def test_trouble_without_the_lesson_reaches_everybody_who_acts_on_it(desk, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SELF_LEARN_TRANSCRIPT_ROOTS", str(desk.tmp / "logs"))  # where the steward looks
    settle(desk, reader_enabled="true", search_enabled="false")
    place(desk.home, "About to paint the shed door before sanding it.")
    at = datetime.now(timezone.utc) - timedelta(hours=3)
    path = desk.log(SESSION, "paint the door", "the paint came off", at=at)
    turns = path.read_text()
    path.unlink()
    _write(path, [{"type": "attachment", "timestamp": at.isoformat(), "attachment": {"type": "instructions", "files": []}},
                  *map(json.loads, turns.splitlines())])
    os.utime(path, (at.timestamp(), at.timestamp()))

    def reply(spec):
        if spec.prompt.startswith(occasions.CHECKER_OPENING):
            return said((1, "yes", "problem"))
        return {"occasions": report(spec.prompt, "came off", "problem", LESSON)}

    model = desk.model(reply)
    done = job.run(desk.home)
    assert done["status"] == "ok" and len(model.specs) == 2, done
    fire, = fires(desk.home)
    assert (fire["record"], fire["result"], fire["presence"], fire["checked"]) == (LESSON, "problem", "absent", True)

    shown = page(desk.home)
    assert shown["state"] == "misplaced" and "while the agent did not have it" in shown["sentence"]
    row, = steward._suspected_violation_inputs(desk.home)
    assert (row["record"], row["occasions"]["state"]) == (LESSON, "misplaced")
    brief, _stats = steward_inputs.fire_pack(row["events"], roots=refs.transcript_roots(desk.home), budget=4000)
    assert "<- this line the paint came off" in brief
    rows, without = overseer(desk.home)
    assert without == {"s": [LESSON]}
    assert rows["coverage"]["value"].startswith("Read 2 of the 2 pieces of work")
    assert LESSON not in json.dumps([rows["fine-without-it"], rows["not-needed"]])


@pytest.mark.parametrize("reading", [True, False])
def test_silence_counts_only_when_enough_was_read(desk, reading):  # noqa: F811
    settle(desk, reader_enabled=str(reading).lower())
    place(desk.home, "Launching a rocket.")
    desk.log(SESSION, "boil rice", "feed the cat", at=datetime.now(timezone.utc) - timedelta(hours=3))

    def reply(spec):
        if spec.prompt.startswith(occasions.SEARCH_CLUE_OPENING):
            return {"clues": {LESSON: "the engine starts"}}
        if spec.prompt.startswith(occasions.SEARCH_JUDGE_OPENING):
            return {"items": [dict(piece=f"P{n}", lesson=LESSON, real="no") for n in (1, 2)]}
        return {"occasions": []}

    desk.model(reply)
    done = job.run(desk.home)
    assert done["status"] == "ok" and done["search"]["searched"] >= 1 and not fires(desk.home), done
    shown, (rows, without) = page(desk.home), overseer(desk.home)
    assert not without and not steward._suspected_violation_inputs(desk.home)
    if reading:
        assert shown["state"] == "not-needed" and shown["sentence"].endswith("did not come up.")
        assert LESSON in rows["not-needed"]["value"]
    else:
        assert (shown["state"], shown["reason"]) == ("not-looked-enough", "reader-off")
        assert "not looked enough" in shown["sentence"] and not rows["not-needed"]["value"]
        assert rows["not-looked-enough"]["value"]["reader-off"] >= 1
