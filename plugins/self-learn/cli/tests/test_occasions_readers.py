"""Reader, checker and weekly search over made-up session files and saved answers."""

import json
import os
from datetime import timedelta

import pytest

from self_learn import occasions
from self_learn.index import registry
from self_learn.occasions import checker, job, land, pieces, reader, search, states, store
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
        if reason == "too large":
            assert db.occasions()[0].status == "needs-check"
            assert checker.run(desk.home, db, NOW + timedelta(days=7))["given_up"] == 1
            return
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


@pytest.mark.parametrize("prefix", [0, 2, 3])
def test_long_call_is_read_with_its_result(desk, prefix):
    path = desk.log("test", "Start")
    rows = [("assistant", dict(type="text", text="progress " * 92)) for _ in range(prefix)]
    rows += [("assistant", dict(type="tool_use", name="Paint", id="call", input={"command": "coat " * 500})),
             ("user", dict(type="tool_result", tool_use_id="call", is_error=True, content="unpainted " * 70))]
    _write(path, [dict(type=role, uuid=uid(f"part-{n}"), timestamp=chrono.now_iso(NOW - timedelta(minutes=60 - n)),
                       message={"content": [block]}) for n, (role, block) in enumerate(rows)])
    os.utime(path, (NOW.timestamp() - 3600,) * 2)
    model = desk.model(lambda spec: {"occasions": []})
    with store.Store.open(desk.home) as db:
        cut(desk, db)
        assert reader.run(desk.home, db, NOW)["calls"] == 1
        block, = [p for p in model.specs[0].prompt.split("=== PIECE ") if "TOOL Paint" in p]
        assert "FAILED unpainted" in block
        assert max(len(p.text) for p in db.pieces()) <= 5000


def _check_model(desk):
    return desk.model(lambda spec: said((1, "yes", "followed")) if spec.prompt.startswith(occasions.CHECKER_OPENING)
                      else {"occasions": report(spec.prompt, "paint", "problem")})


@pytest.mark.parametrize("recover", [True, False])
def test_checker_retries_an_unreadable_transcript(desk, monkeypatch, recover):
    path = desk.log("door", "paint")
    model = _check_model(desk)
    with store.Store.open(desk.home) as db:
        cut(desk, db)
        assert reader.run(desk.home, db, NOW)["found"] == 1
        original = type(path).open

        def unavailable(self, *args, **kwargs):
            if self == path:
                raise PermissionError("try again later")
            return original(self, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(type(path), "open", unavailable)
            done = checker.run(desk.home, db, NOW)
            assert done["left"] == 1 and not done["calls"] and not done["unavailable"]
            assert db.occasions()[0].status == "needs-check"
            if not recover:
                assert checker.run(desk.home, db, NOW + timedelta(days=7))["given_up"] == 1
                row, = db.occasions()
                assert row.status == "ready" and row.result == "unclear" and not row.checked
                assert not model.of(occasions.CHECKER_OPENING)
                return
        assert checker.run(desk.home, db, NOW + timedelta(days=1))["changed"] == 1
        assert db.occasions()[0].result == "followed"


@pytest.mark.parametrize("legacy", [True, False])
def test_checker_uses_todays_redaction_on_existing_rows(desk, monkeypatch, legacy):
    desk.log("logs", "paint lavender " + "trim " * 400)
    model = _check_model(desk)
    with store.Store.open(desk.home) as db:
        cut(desk, db)
        assert reader.run(desk.home, db, NOW)["found"] == 1
        if legacy:
            piece, = db.pieces()
            old = {n: value[:2] for n, value in json.loads(piece.moments).items()}
            db.db.execute("UPDATE pieces SET moments=?", (json.dumps(old),))
        original = pieces.tools.redact
        monkeypatch.setattr(pieces.tools, "redact", lambda text: original(text.replace("lavender", "[hidden]")))
        assert checker.run(desk.home, db, NOW)["changed"] == 1
        prompt = model.of(occasions.CHECKER_OPENING)[0].prompt
        assert "paint [hidden]" in prompt and "lavender" not in prompt


def test_checker_detects_replacement_inside_an_omitted_middle(desk):
    path = desk.log("logs", "paint " + "trim " * 200 + "lavender " + "trim " * 200)
    _check_model(desk)
    with store.Store.open(desk.home) as db:
        cut(desk, db)
        assert reader.run(desk.home, db, NOW)["found"] == 1
        path.write_text(path.read_text().replace("lavender", "mustard"))
        assert checker.run(desk.home, db, NOW)["unavailable"] == 1
        assert db.occasions()[0].status == "cannot-tell"


def test_checker_expands_only_the_cited_piece(desk):
    padding = "trim " * 200
    desk.log("logs", *(f"{word} {padding}middle-{word} {padding}" for word in ("before", "paint", "after")))
    model = _check_model(desk)
    with store.Store.open(desk.home) as db:
        cut(desk, db)
        assert reader.run(desk.home, db, NOW)["found"] == 1
        assert checker.run(desk.home, db, NOW)["changed"] == 1
        prompt = model.of(occasions.CHECKER_OPENING)[0].prompt
        assert "middle-paint" in prompt and "USER before" in prompt and "USER after" in prompt
        assert "middle-before" not in prompt and "middle-after" not in prompt


def test_repeated_undecided_search_yields_and_is_not_a_reader_miss(desk, monkeypatch):
    desk.log("logs", "paint a door")
    monkeypatch.setattr(registry, "load_provider", lambda **kw: (None, "off"))

    def reply(spec):
        if spec.prompt.startswith(occasions.READER_OPENING):
            return {"occasions": []}
        if spec.prompt.startswith(occasions.CHECKER_OPENING):
            return said((1, "cannot-tell", None))
        if spec.prompt.startswith(occasions.SEARCH_CLUE_OPENING):
            return {"clues": {RULE: "paint"}}
        return {"items": [dict(lesson=RULE, piece="P1", real="yes", line=1, quote="paint",
                               result="ignored", what="painted")]}

    desk.model(reply)
    with store.Store.open(desk.home) as db:
        cut(desk, db)
        assert reader.run(desk.home, db, NOW)["read"] == 1
        assert search.run(desk.home, db, NOW)["found"] == 1
        assert checker.run(desk.home, db, NOW)["cannot_tell"] == 1
        row, = db.occasions()
        assert db.db.execute("SELECT * FROM search_hits").fetchall() == [(RULE, row.piece_id)]
        counts = db.coverage(now=NOW)
        assert counts.reader_checked == counts.reader_missed == 0
        next_week = NOW + timedelta(days=7)
        db.set_meta("search-again:" + RULE, "1")
        assert search.run(desk.home, db, next_week)["searched"] == 1
        rec = reader.Lessons(desk.home).records[RULE]
        assert not db.meta("search-again:" + RULE)
        assert chrono.to_dt(db.meta(f"search-tried:{RULE}:{states.text_sha(rec)}")) == next_week
        assert RULE not in db.searches() and db.occasions()[0].status == "cannot-tell"
        assert not land.run(desk.home, db, next_week) and not fires(desk.home)
        db.set_occasion(RULE, row.piece_id, status="ready")
        counts = db.coverage(now=next_week)
        assert counts.reader_checked == counts.reader_missed == 1


@pytest.mark.parametrize("removed", [True, False])
def test_legacy_redaction_label_change_keeps_the_finding(desk, monkeypatch, removed):
    desk.log("logs", "paint lavender on the gate")
    model = _check_model(desk)
    original = pieces.tools.redact
    with store.Store.open(desk.home) as db:
        monkeypatch.setattr(pieces.tools, "redact", lambda text: original(text.replace("lavender", "[redacted:old]")))
        cut(desk, db)
        assert reader.run(desk.home, db, NOW)["found"] == 1
        piece, = db.pieces()
        assert "[redacted:old]" in piece.text
        old = {n: value[:2] for n, value in json.loads(piece.moments).items()}
        db.db.execute("UPDATE pieces SET moments=?", (json.dumps(old),))
        if removed:
            monkeypatch.setattr(pieces.tools, "redact", original)
            assert checker.run(desk.home, db, NOW)["left"] == 1
            assert not model.of(occasions.CHECKER_OPENING)
        monkeypatch.setattr(pieces.tools, "redact", lambda text: original(text.replace("lavender", "[redacted:new]")))
        assert checker.run(desk.home, db, NOW)["changed"] == 1
        prompt = model.of(occasions.CHECKER_OPENING)[0].prompt
        assert "paint [redacted:new]" in prompt and "lavender" not in prompt
