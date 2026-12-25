"""What the reader and the grader are shown, and what the guesser is not
(S-264, 02 §3a.14).

What would hurt: a prediction scored as a success because the answer was in
the question, or a reader that judges somebody by half of what they were
asked."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from self_learn import ask, provenance
from self_learn.portrait import call, distil, foresight, framing, job, moments, page, words
from test_portrait import S1, S2, home, model, predicting, proposal, said, seed, typed, write  # noqa: F401

QUESTION = {"question": "Which glue? " + "It matters for the hinge. " * 20, "header": "Glue", "multiSelect": False,
            "options": [{"label": "Wheat paste", "description": "slow, and can be undone " + "it dries slowly " * 25},
                        {"label": "PVA", "description": "fast, and cannot be undone " + "it dries at once " * 25}]}


def linked(row, uuid, parent):
    return {**row, "uuid": uuid, "parentUuid": parent}


def form(uuid, parent):
    return {"type": "assistant", "uuid": uuid, "parentUuid": parent, "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t", "name": "AskUserQuestion", "input": {"questions": [QUESTION]}}]}}


def picked(answer, at, uuid, parent):
    return {"type": "user", "uuid": uuid, "parentUuid": parent, "timestamp": at, "cwd": "/w/folio",
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "x"}]},
            "toolUseResult": {"questions": [QUESTION], "answers": {QUESTION["question"]: answer}}}


def lead(home, uuid, session=S1):  # noqa: F811
    return words.leading_up(home, {"ref": f"transcript:{session}#L1", "uuid": uuid}, provenance.SentIndex())


# ------------------------------------------------------- what the reader sees


def test_the_reader_gets_the_whole_of_what_they_were_answering(home):  # noqa: F811
    options = "Two ways.\n" + "the first way is glue " * 110 + "\nB: sew it through the fold\n" + "it takes a day " * 160 + "\nWhich?"
    write(home, S1, said(options), typed("the second", "2026-01-01T10:00:00.000Z", "u1"))
    (turn,) = words.turns(home, after="", until="2026-02-01T00:00:00.000Z")
    assert turn.before == options
    assert "B: sew it through the fold" in words.render([turn])


def test_a_message_too_long_to_show_says_so_and_keeps_its_end(home):  # noqa: F811
    write(home, S1, said("START" + " and so on" * 2000 + " Glue it?"), typed("no", "2026-01-01T10:00:00.000Z", "u1"))
    (turn,) = words.turns(home, after="", until="2026-02-01T00:00:00.000Z")
    assert turn.before.startswith("START") and turn.before.endswith("Glue it?") and "characters left out" in turn.before
    assert len(turn.before) < words.BEFORE_CHARS + 100


@pytest.mark.parametrize("reply", ["picked", "typed"])
def test_a_question_form_is_in_front_of_the_reader_in_full(home, reply):  # noqa: F811
    at = "2026-01-01T10:00:00.000Z"
    write(home, S1, linked(said("I need to know about the glue."), "a1", None), form("a2", "a1"),
          picked("PVA", at, "u1", "a2") if reply == "picked"
          else linked(typed("neither, sew it", at, "u1"), "u1", "a2"),
          linked(typed("and then press it", "2026-01-01T10:05:00.000Z", "u2"), "u2", "u1"))
    turn, after = words.turns(home, after="", until="2026-02-01T00:00:00.000Z")
    shown = words.render([turn])
    for whole in (QUESTION["question"], *(o["description"] for o in QUESTION["options"])):
        assert whole.strip() in shown
    assert "I need to know about the glue." in shown
    if reply == "picked":
        assert after.asked == ""  # answered: the next turn is about something else
    # The size of a stretch counts it, so a chunk stays inside its bound.
    assert len(words.chunks([turn, turn.__class__(**{**turn.__dict__, "uuid": "x", "at": "z"})], 1200)) == 2


# --------------------------------------------------- what came before a reply


def test_what_led_up_to_a_reply_holds_nothing_of_it_or_after(home):  # noqa: F811
    write(home, S1,
          linked(typed("The spine cracked.", "2026-01-01T09:00:00.000Z", "u0"), "u0", None),
          linked(said("Glue it?"), "a1", "u0"),
          # They answered, took it back by rewinding, and answered again.
          linked(typed("REWOUND sew it", "2026-01-01T09:10:00.000Z", "u1"), "u1", "a1"),
          linked(said("REWOUND sewing now"), "a2", "u1"),
          # Two messages in a row are one reply.
          linked(typed("FIRST HALF sew it", "2026-01-01T09:20:00.000Z", "u2"), "u2", "a1"),
          linked(typed("REPLY and press it", "2026-01-01T09:21:00.000Z", "u3"), "u3", "u2"),
          linked(said("LATER sewn"), "a3", "u3"),
          linked(typed("good", "2026-01-01T09:30:00.000Z", "u4"), "u4", "a3"))
    text = lead(home, "u3")
    assert "The spine cracked." in text and text.endswith('The agent: "Glue it?"')
    for word in ("REWOUND", "FIRST HALF", "REPLY", "LATER"):
        assert word not in text
    assert "FIRST HALF" in lead(home, "u4")  # it is there for what comes after


def test_what_led_up_to_a_click_is_the_form_and_not_the_click(home):  # noqa: F811
    write(home, S1, linked(said("About the glue."), "a1", None), form("a2", "a1"),
          picked("PVA", "2026-01-01T10:00:00.000Z", "u1", "a2"), linked(said("Pasting."), "a3", "u1"),
          linked(typed("stop", "2026-01-01T10:05:00.000Z", "u2"), "u2", "a3"))
    text = lead(home, "u1")
    assert "it dries at once " * 25 in text and "clicked" not in text
    assert "The person clicked" in lead(home, "u2")


def test_the_way_back_goes_past_a_compaction(home):  # noqa: F811
    write(home, S1, linked(said("Glue it?"), "a1", None),
          {"type": "system", "subtype": "compact_boundary", "uuid": "c", "parentUuid": None, "logicalParentUuid": "a1"},
          linked(typed("no, sew it", "2026-01-01T10:00:00.000Z", "u1"), "u1", "c"))
    assert "Glue it?" in lead(home, "u1")


# ------------------------------------------------------------- the prediction


def learned(home, monkeypatch):  # noqa: F811
    model(monkeypatch, proposal(seed(home)))
    distil.distil(home)


def test_the_grader_gets_their_words_and_their_click_and_the_guesser_neither(home, monkeypatch):  # noqa: F811
    learned(home, monkeypatch)
    seed(home, 1, start=10, call={"before": "B", "did": "Bent summary."}, quote="sew it, and press it",
         picked="Something else (asked: how?)")
    write(home, S1, said("Glue it?"), typed("sew it, and press it", "2026-01-10T10:00:00.000Z", "u10"))
    sent = predicting(monkeypatch, guesses=[{"guess": "Glue"}], verdicts=[{"verdict": "different"}])
    assert foresight.guess(home, limit=5) == 1
    for shown in ("Bent summary.", '"sew it, and press it"', "They clicked: Something else (asked: how?)"):
        assert shown in sent["compare"][1]
        assert shown.strip('"') not in sent["guess"][1] + sent["frame"][1]


def test_a_decision_that_cannot_be_worded_blind_is_left_out_and_counted(home, monkeypatch):  # noqa: F811
    learned(home, monkeypatch)
    seed(home, 4, start=10, call={"before": "Glue or sew?", "did": "Chose to sew."})  # u10, u12 in S1; u11, u13 in S2
    write(home, S1, typed("bind it properly 10", "2026-01-10T10:00:00.000Z", "u10"),  # nothing came before it
          said("Done."), typed("bind it properly 12", "2026-01-12T10:00:00.000Z", "u12"))
    calls = []

    def nothing_to_tell(spec):
        calls.append(spec.prompt)
        return SimpleNamespace(ok=True, stdout='{"decision": null}', cost_usd=0)

    monkeypatch.setattr(ask, "summary_session", nothing_to_tell)
    monkeypatch.setattr(job.reader, "read", lambda *a, **k: {"problem": None})
    done = job.run(home, distilling=False)
    assert done["guessed"] == 0 and done["not_guessed"] == {framing.GONE: 2, framing.THIN: 2}
    assert len(calls) == 1 and foresight.rows(home) == []
    again = job.run(home, distilling=False)
    assert again["not_guessed"] == {} and len(calls) == 1  # it would come out the same


def test_a_framing_that_fails_is_tried_again_and_no_login_ends_the_lot(home, monkeypatch):  # noqa: F811
    learned(home, monkeypatch)
    seed(home, 1, start=10, call={"before": "Glue or sew?", "did": "Chose to sew."})
    write(home, S1, said("Glue it?"), typed("bind it properly 10", "2026-01-10T10:00:00.000Z", "u10"))
    model(monkeypatch, '{"choice": "?"}')
    skipped = {}
    assert foresight.guess(home, limit=5, skipped=skipped) == 0 and skipped == {framing.FAILED: 1}

    def refuse(*a, **k):
        raise call.CallFailed("not logged in", environment=True)

    with monkeypatch.context() as out:
        out.setattr(framing, "answer", refuse)
        with pytest.raises(call.CallFailed, match="not logged in"):
            foresight.guess(home, limit=5)
    predicting(monkeypatch, guesses=[{"guess": "Sew"}], verdicts=[{"verdict": "same"}])
    assert foresight.guess(home, limit=5) == 1


def test_a_transcript_that_cannot_be_read_now_is_not_gone(home, monkeypatch):  # noqa: F811
    learned(home, monkeypatch)
    seed(home, 1, start=10, call={"before": "Glue or sew?", "did": "Chose to sew."})
    write(home, S1, said("Glue it?"), typed("bind it properly 10", "2026-01-10T10:00:00.000Z", "u10"))
    original = Path.open

    def blocked(path, mode="r", *args, **kwargs):
        if path.name == f"{S1}.jsonl":
            raise PermissionError("blocked for this run")
        return original(path, mode, *args, **kwargs)

    skipped = {}
    with monkeypatch.context() as now:
        now.setattr(Path, "open", blocked)
        assert foresight.guess(home, limit=5, skipped=skipped) == 0
    assert skipped == {framing.UNREAD: 1}
    predicting(monkeypatch, guesses=[{"guess": "Sew"}], verdicts=[{"verdict": "same"}])
    assert foresight.guess(home, limit=5) == 1


def test_an_older_prediction_is_marked_as_not_blind(home, monkeypatch):  # noqa: F811
    old = {"at": "2026-01-02T10:00:00Z", "moment": "mo-00000001", "verdict": "same"}
    moments.append(home, foresight.path(home), [old, {**old, "moment": "mo-00000002", "blind": True}], subject="seed")
    assert {g["moment"]: g["blind"] for g in page.data(home)["foresight"]["all"]} == {
        "mo-00000001": False, "mo-00000002": True}
    assert json.loads(foresight.path(home).read_text().splitlines()[0]) == old
