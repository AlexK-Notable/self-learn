"""Reader, checker and weekly search over made-up session files and saved answers."""

import os
from datetime import timedelta

import pytest

from self_learn import occasions
from self_learn.index import registry
from self_learn.occasions import checker, job, land, reader, search, states, store
from self_learn.primitives import chrono
from test_occasions_reader import NOW, RULE, cut, desk, fires, report, said, uid  # noqa: F401
from test_skill_loads import _write


def tool(desk):
    path = desk.log("paint", "Prepare the door")
    secret = "ghp_" + "a1B2" * 9
    command = "paint " + "side " * 139 + "sanded " + "edge " * 160 + "primer " + secret + " trim" * 320
    _write(path, [dict(type="assistant", uuid=uid("tool"), timestamp=chrono.now_iso(NOW - timedelta(hours=2)),
                       message={"content": [{"type": "tool_use", "name": "Paint", "input": {"command": command}}]})])
    os.utime(path, (NOW.timestamp() - 3600,) * 2)
    return path, secret


@pytest.mark.parametrize("step", ["read", "check", "unclear"])
def test_call_visible_and_second_look_uncut(desk, step):
    _path, secret = tool(desk)

    def reply(spec):
        if spec.prompt.startswith(occasions.CHECKER_OPENING):
            return said((1, "yes", "followed"))
        return {"occasions": report(spec.prompt, "paint", "unclear" if step == "unclear" else "ignored")}

    model = desk.model(reply)
    with store.Store.open(desk.home) as db:
        cut(desk, db)
        assert reader.run(desk.home, db, NOW)["found"] == 1
        first = model.specs[0].prompt
        if step == "read":
            line = next(line for line in first.splitlines() if line.startswith("L2 TOOL"))
            assert "sanded" in line and len(line[3:]) == 2000 and secret not in first
            return
        assert checker.run(desk.home, db, NOW)["changed"] == 1
        second = model.specs[-1].prompt
        assert "primer" in second and "primer" not in first and secret not in second
        assert land.run(desk.home, db, NOW) == 1 and fires(desk.home)[0]["result"] == "followed"


def test_uncertain_is_neither_a_fire_nor_evidence_of_absence(desk, monkeypatch):
    desk.log("paint", "paint it")
    model = desk.model(lambda spec: said((1, "cannot-tell", None)) if spec.prompt.startswith(occasions.CHECKER_OPENING)
                       else {"occasions": report(spec.prompt, "paint", "problem")})
    with store.Store.open(desk.home) as db:
        cut(desk, db)
        assert reader.run(desk.home, db, NOW)["found"] == 1
        rec = reader.Lessons(desk.home).records[RULE]
        db.save_search(store.Search(RULE, chrono.now_iso(NOW), 1, 0, states.text_sha(rec)))
        check = checker.run(desk.home, db, NOW)
        assert check["refuted"] == check["confirmed"] == check["changed"] == 0
        assert check["cannot_tell"] == 1 and db.occasions()[0].status == "cannot-tell"
        assert "could not tell" in " ".join(job._say({"checker": check, "errors": []})).lower()
        assert not land.run(desk.home, db, NOW) and not fires(desk.home)
        assert db.coverage(now=NOW).reader_checked == 0
        row = states.summary(desk.home, now=NOW).lesson(rec)
        assert row["came_up"] == 0 and row["state"] == "not-looked-enough"
        assert "could not tell" in row["sentence"].lower()
        monkeypatch.setattr(registry, "load_provider", lambda **kw: (None, "off"))
        model.reply = lambda spec: {"clues": {RULE: "paint"}} if spec.prompt.startswith(occasions.SEARCH_CLUE_OPENING) else {
            "items": [{"piece": "P1", "lesson": RULE, "real": "no"}]}
        assert search.run(desk.home, db, NOW)["searched"] == 1


@pytest.mark.parametrize("reason", ["changed", "gone", "too large"])
def test_checker_never_decides_from_a_substitute_for_the_cited_row(desk, reason):
    path = desk.log("logs", "paint " + "large " * (27000 if reason == "too large" else 2))
    model = desk.model(lambda spec: said((1, "no", None)) if spec.prompt.startswith(occasions.CHECKER_OPENING)
                       else {"occasions": report(spec.prompt, "paint", "problem")})
    with store.Store.open(desk.home) as db:
        cut(desk, db)
        assert reader.run(desk.home, db, NOW)["found"] == 1
        if reason == "changed":
            path.write_text(path.read_text().replace("paint", "substitute"))
        elif reason == "gone":
            path.unlink()
        assert checker.run(desk.home, db, NOW)["calls"] == 0
        assert db.occasions()[0].status == "cannot-tell" and not model.of(occasions.CHECKER_OPENING)


def test_saved_cannot_tell_replays_without_closing_the_search(desk, monkeypatch):
    desk.log("job", "paint a door")
    monkeypatch.setattr(registry, "load_provider", lambda **kw: (None, "off"))
    desk.model(lambda spec: {"clues": {RULE: "paint"}} if spec.prompt.startswith(occasions.SEARCH_CLUE_OPENING)
               else {"items": [dict(lesson=RULE, piece="P1", real="yes", line=1, quote="paint",
                                    result="ignored", what="painted")]})
    with store.Store.open(desk.home) as db:
        cut(desk, db)
        assert search.run(desk.home, db, NOW)["found"] == 1
        row, = db.occasions()
        assert db.searches()[RULE].found == 1
        db.save_answer("second", [row.piece_id], dict(part="checker", verdicts=[[RULE, row.piece_id, "cannot-tell"]]), now=NOW)
        checker.finish(desk.home, db, NOW)
        assert RULE not in db.searches()
        assert not land.run(desk.home, db, NOW) and not fires(desk.home)
        assert db.occasions()[0].status == "cannot-tell"
