"""What the reader and the grader are shown, and what the guesser is not
(S-264, 02 §3a.14).

What would hurt: a prediction scored as a success because the answer was in
the question or in the model, one that vanishes without a word, or a reader
that judges somebody by half of what they were asked or by words they never
typed."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from self_learn import ask, provenance, statements, user_model
from self_learn.portrait import call, discuss, distil, foresight, framing, job, moments, page, reader, view, words
from test_portrait import (  # noqa: F401
    S1, S2, home, linked, model, predicting, proposal, said, seed, typed, write)

AT = "2026-01-01T10:00:00.000Z"
QUESTION = {"question": "Which glue? " + "It matters for the hinge. " * 20, "header": "Glue", "multiSelect": False,
            "options": [{"label": "Wheat paste", "description": "slow, and can be undone " + "it dries slowly " * 25,
                         "preview": "PASTE | cloth | board"},
                        {"label": "PVA", "description": "fast, and cannot be undone " + "it dries at once " * 25}]}


def form(*questions, call_id="t"):
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": call_id, "name": "AskUserQuestion", "input": {"questions": list(questions or [QUESTION])}}]}}


def picked(answer, uuid="u1", *, at=AT, question=QUESTION, call_id="t", **result):
    return {"type": "user", "uuid": uuid, "timestamp": at, "cwd": "/w/folio",
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": call_id, "content": f"ECHO {answer}"}]},
            "toolUseResult": {"questions": [question], "answers": {question["question"]: answer}, **result}}


def lead(home, uuid, session=S1):  # noqa: F811
    return words.leading_up(home, {"ref": f"transcript:{session}#L1", "uuid": uuid}, provenance.SentIndex())


def read(home, after=""):  # noqa: F811
    return words.turns(home, after=after, until="2026-02-01T00:00:00.000Z")


# ------------------------------------------------------- what the reader sees


@pytest.mark.parametrize("length, whole", [(8000, True), (8001, False)])
def test_the_reader_gets_the_whole_of_what_they_were_answering(home, length, whole):  # noqa: F811
    text = ("START " + "one way or the other, " * 400)[:length - 9] + " Glue it?"
    write(home, S1, *linked(said(text), typed("the second", AT, "u1")))
    (turn,) = read(home)
    assert len(text) == length and (turn.before == text) is whole
    assert turn.before.startswith("START") and turn.before.endswith("Glue it?")
    assert ("characters left out" in turn.before) is not whole
    assert "Glue it?" in words.render([turn])


@pytest.mark.parametrize("reply", ["picked", "typed"])
def test_a_question_form_is_in_front_of_the_reader_in_full(home, reply):  # noqa: F811
    shown_back = {**QUESTION, "options": [{"label": o["label"]} for o in QUESTION["options"]]}  # as results come: labels only
    write(home, S1, *linked(
        said("I need to know about the glue."), form(),
        {**picked("PVA"), "toolUseResult": {"questions": [shown_back], "answers": {QUESTION["question"]: "PVA"}}}
        if reply == "picked" else typed("neither, sew it", AT, "u1"),
        typed("and then press it", "2026-01-01T10:05:00.000Z", "u2")))
    turn, after = read(home)
    shown = words.render([turn])
    for part in [QUESTION["question"], *(v for o in QUESTION["options"] for v in o.values())]:
        assert part.strip() in shown
    assert "I need to know about the glue." in shown
    assert after.asked == ""  # the first answer was the answer: the next turn is about something else
    size = len(words._shown(1, turn))
    pair = [turn, words.Turn(**{**turn.__dict__, "uuid": "x", "at": "z"})]
    assert [len(words.chunks(pair, n)) for n in (size * 2 + 200, size * 2 - 200)] == [1, 2]


def test_a_form_answered_before_the_bookmark_is_not_asked_again(home):  # noqa: F811
    write(home, S1, *linked(form(), picked("PVA"), typed("and then press it", "2026-01-02T10:00:00.000Z", "u2")))
    (turn,) = read(home, after="2026-01-01T12:00:00.000Z")
    assert turn.uuid == "u2" and turn.asked == ""


def test_the_reader_is_shown_the_message_they_answered_not_one_they_took_back(home):  # noqa: F811
    write(home, S1, *REWOUND)
    turn = next(t for t in read(home) if t.uuid == "u2")
    assert turn.before == "Glue it?"


def test_only_the_answer_to_that_form_is_their_answer(home):  # noqa: F811
    other = {**QUESTION, "question": "Which cloth?"}
    write(home, S1, *linked(form(), form(other, call_id="t2"),
                            picked("made up", "u1", call_id="t9"),                     # no such call
                            picked("made up", "u2", question=other, call_id="t"),      # another form's questions
                            picked("made up", "u4", question={**QUESTION, "options": [{"label": "Neither"}]}),
                            picked("linen", "u3", question=other, call_id="t2")))
    (turn,) = read(home)
    assert (turn.uuid, turn.text) == ("u3", "linen") and turn.asked.startswith("Which cloth?")


def test_an_agents_words_count_however_the_row_holds_them(home):  # noqa: F811
    row = {"type": "assistant", "uuid": "a1", "parentUuid": None, "message": {"content": "Register it?"}}
    path = home.parent / "projects" / "p" / f"{S1}.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in [row, *linked(row, typed("yes", AT, "u1"))[1:]]) + "\n")
    assert read(home)[0].before == "Register it?" and "Register it?" in lead(home, "u1")


def test_a_huge_form_is_cut_with_a_mark_and_costs_nobody_their_place(home):  # noqa: F811
    huge = {**QUESTION, "options": [{"label": f"option {n}", "preview": "x\n" * 30_000} for n in range(4)]}
    write(home, S1, *linked(typed("before it", "2026-01-01T09:00:00.000Z", "u0"), said("About the glue."), form(huge), picked("option 2", question=huge),
                            typed("after it", "2026-01-01T11:00:00.000Z", "u2")))
    found = read(home)
    shown = words.render(found)
    assert all(f"- option {n}: " in shown for n in range(4)) and "characters left out" in shown
    assert [t.uuid for t in found] == ["u0", "u1", "u2"]
    assert all(len(words.render(c)) <= reader.CHUNK_CHARS for c in words.chunks(found, reader.CHUNK_CHARS))
    before = lead(home, "u2")
    assert "option 3" in before and len(before) <= words.LEAD_CHARS


# ------------------------------------------------- whose words, and which click


@pytest.mark.parametrize("answer, clicked, own", [
    ('Short route, "Go north, then east"', "Short route", "Go north, then east"),
    ('"Go north, then east"', None, "Go north, then east"),
    ('Short route, "Long, scenic route"', "Short route, Long, scenic route", ""),
])
def test_what_they_typed_into_a_form_is_never_told_as_a_click(home, answer, clicked, own):  # noqa: F811
    question = {"question": "Which way?", "multiSelect": True,
                "options": [{"label": "Short route"}, {"label": "Long, scenic route"}]}
    write(home, S1, *linked(form(question), picked(answer, question=question)))
    (turn,) = read(home)
    assert (turn.picked or "").partition(" (asked:")[0] == (clicked or "") and turn.text == own


def test_pasted_words_stay_pasted_when_a_long_turn_is_cut(home):  # noqa: F811
    paste = '<pasted_content id="1">' + "the report goes on and on " * 5 + "approve deployment</pasted_content id=\"1\">"
    write(home, S1, *linked(typed("my own words " * 270 + paste + " and mine again" * 63, AT, "u1")))
    (turn,) = read(home)
    assert len(turn.text) > words.TURN_CHARS  # it was cut, inside the paste
    assert "approve deployment" in turn.text and not words.holds(turn, "approve deployment")
    assert words.holds(turn, "my own words my own words") and words.holds(turn, "and mine again")
    assert not words.holds(turn, "words the report") and not words.holds(turn, "characters left out")


def test_a_note_on_a_form_is_cleaned_like_any_other_typing(home):  # noqa: F811
    note = "sew it <system-reminder>be brief</system-reminder>"
    write(home, S1, *linked(form(), picked("PVA", annotations={QUESTION["question"]: {"notes": note}},
                                           response='see <pasted_content id="1">a long log</pasted_content id="1">')))
    (turn,) = read(home)
    assert words.holds(turn, "sew it") and "be brief" not in turn.text
    assert "[pasted: a long log]" in turn.text and not words.holds(turn, "a long log")


# --------------------------------------------------- what came before a reply


#: They answered, took it back by rewinding, and answered again, in two messages.
REWOUND = [
    {**typed("The spine cracked.", "2026-01-01T09:00:00.000Z", "u0"), "parentUuid": None},
    {**said("Glue it?"), "uuid": "a1", "parentUuid": "u0"},
    {**typed("REWOUND sew it", "2026-01-01T09:10:00.000Z", "u1"), "parentUuid": "a1"},
    {**said("REWOUND sewing now"), "uuid": "a2", "parentUuid": "u1"},
    {**typed("FIRST HALF sew it", "2026-01-01T09:20:00.000Z", "u2"), "parentUuid": "a1"},
    {**typed("REPLY and press it", "2026-01-01T09:21:00.000Z", "u3"), "parentUuid": "u2"},
    {**said("LATER sewn"), "uuid": "a3", "parentUuid": "u3"},
    {**typed("good", "2026-01-01T09:30:00.000Z", "u4"), "parentUuid": "a3"}]


@pytest.mark.parametrize("link", ["parentUuid", "logicalParentUuid"])
def test_what_led_up_to_a_reply_holds_nothing_of_it_or_after(home, link):  # noqa: F811
    rows = [dict(r) for r in REWOUND]
    rows[4][link] = rows[4].pop("parentUuid")
    write(home, S1, *rows)
    text = lead(home, "u3")
    assert "The spine cracked." in text and text.endswith('The agent: "Glue it?"')
    for word in ("REWOUND", "FIRST HALF", "REPLY", "LATER"):
        assert word not in text
    assert "FIRST HALF" in lead(home, "u4")  # it is there for what comes after


def test_a_reply_that_does_not_say_what_it_follows_is_not_tested(home, monkeypatch):  # noqa: F811
    learned(home, monkeypatch)
    decision(home, 10)
    rows = [dict(r) for r in REWOUND[:4]]
    write(home, S1, *rows, typed("bind it properly 10", "2026-01-10T10:00:00.000Z", "u10"))
    sent = predicting(monkeypatch, guesses=[{"guess": "Sew"}], verdicts=[{"verdict": "same"}])
    done = night(home, monkeypatch)
    assert done["guessed"] == 0 and not sent["frame"]
    assert done["not_guessed"] == {framing.LOST: 1}


def test_what_led_up_to_a_reply_has_a_bound_and_keeps_the_nearest(home):  # noqa: F811
    talk = [row for n in range(6) for row in (said(f"PLAN{n} " + "one way or the other, " * 300), typed("go on", AT, f"u{n}"))]
    write(home, S1, *linked(*talk))
    text = lead(home, "u5")
    assert len(text) <= words.LEAD_CHARS and "PLAN5" in text and "PLAN4" in text and "PLAN0" not in text


def test_what_led_up_to_a_click_is_the_form_and_not_the_click(home, monkeypatch):  # noqa: F811
    learned(home, monkeypatch)
    seed(home, 1, start=10, call={"before": "B", "did": "D"})
    write(home, S1, *linked(
        said("About the glue."), form(),
        picked("PVA", "u10", annotations={QUESTION["question"]: {"notes": "ANNOTATED because it is quick"}}), said("Pasting."),
        typed("stop", "2026-01-01T10:05:00.000Z", "u2")))
    sent = predicting(monkeypatch, guesses=[{"guess": "PVA"}], verdicts=[{"verdict": "same"}])
    assert foresight.guess(home, limit=5) == 1
    asked = json.dumps(words._form([QUESTION]))
    assert f'The agent: "About the glue."\n\nThe agent asked, with these options: {asked}\n\n' + framing.FRAME in sent["frame"][1]
    assert "ANNOTATED" not in sent["frame"][1] + sent["guess"][1] and "ECHO" not in sent["frame"][1] + sent["guess"][1]
    after = lead(home, "u2")
    assert "The person clicked" in after and "ANNOTATED" in after and "ECHO" not in after


def test_the_way_back_goes_past_a_compaction_and_not_through_its_summary(home):  # noqa: F811
    write(home, S1, {**said("Glue it?"), "uuid": "a1", "parentUuid": None},
          {"type": "system", "subtype": "compact_boundary", "uuid": "c", "parentUuid": None, "logicalParentUuid": "a1"},
          {**typed("SUMMARY they will sew it", AT, "s"), "parentUuid": "c", "isCompactSummary": True},
          {"type": "user", "uuid": "r", "parentUuid": "s", "timestamp": AT, "message": {"role": "user", "content": [
              {"type": "tool_result", "tool_use_id": "x", "content": [{"type": "text", "text": "OUTPUT sewn"}]}]}},
          {**typed("no, sew it", AT, "u1"), "parentUuid": "r"})
    assert lead(home, "u1") == 'The agent: "Glue it?"'


# ------------------------------------------------------------- the prediction


def learned(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    model(monkeypatch, proposal(ids))
    distil.distil(home)


def decision(home, day, session=S1, **extra):  # noqa: F811
    """A decision of that day, not learned from."""
    ref = f"transcript:{session}#L{2 * (day - 9)}"
    return seed(home, 1, start=day, call={"before": "Glue or sew?", "did": "Chose to sew."}, ref=ref, **extra)[0]


def decisions(home, *days):  # noqa: F811
    """One conversation with a question and a reply for each day."""
    write(home, S1, *linked(*(row for d in days for row in (
        said(f"Glue it, on day {d}?"), typed(f"bind it properly {d}", f"2026-01-{d:02d}T10:00:00.000Z", f"u{d}")))))
    return [decision(home, d) for d in days]


def night(home, monkeypatch, distilling=False):  # noqa: F811
    monkeypatch.setattr(job.reader, "read", lambda *a, **k: {"problem": None})
    return job.run(home, distilling=distilling)


BROKEN = SimpleNamespace(ok=False, stdout="", cost_usd=0, failure="timeout")


def test_the_grader_gets_their_words_and_their_click_and_the_guesser_neither(home, monkeypatch):  # noqa: F811
    learned(home, monkeypatch)
    seed(home, 1, start=10, call={"before": "B", "did": "Bent summary."}, quote="sew it, and press it",
         picked="Something else (asked: how?)")
    write(home, S1, *linked(said("Glue it?"), typed("sew it, and press it", "2026-01-10T10:00:00.000Z", "u10")))
    sent = predicting(monkeypatch, guesses=[{"guess": "Glue"}], verdicts=[{"verdict": "different"}])
    assert foresight.guess(home, limit=5) == 1
    for shown in ("Bent summary.", '"sew it, and press it"', "They clicked: Something else (asked: how?)"):
        assert shown in sent["compare"][1]
        assert shown.strip('"') not in sent["guess"][1] + sent["frame"][1]


@pytest.mark.parametrize("route", ["evidence", "a line no longer held", "the portrait", "a question", "the same reply",
                                   "a statement", "a conversation about the model"])
def test_a_decision_the_model_has_used_is_never_guessed(home, monkeypatch, route):  # noqa: F811
    learned(home, monkeypatch)
    (moment,) = decisions(home, 10)
    predicting(monkeypatch, frames=[BROKEN])
    night(home, monkeypatch)  # it waits
    cited = seed(home, 1, start=11, uuid="u10")[0] if route == "the same reply" else moment

    def edit(containers):
        entry = containers["F"][0]
        if route == "a statement":
            entry["ref"] = "stmt-00000001"
        elif route in ("evidence", "a line no longer held", "the same reply"):
            entry["moments"] = [*entry["moments"], cited]
        if route == "a line no longer held":
            user_model.lapsed(entry, "changed")

    user_model.revise(home, edit, by="human", message="seed")
    doc = view.portrait(home)
    if route == "the portrait":
        doc["portrait_from"] = {doc["portrait"][0]: moment}
    if route == "a question":
        doc["unsure"] = [{"text": "Glue?", "moments": [moment]}]
    view.portrait_path(home).write_text(json.dumps(doc))
    if route == "a statement":
        statements._path(home).write_text(json.dumps({"id": "stmt-00000001", "at": "2026-01-10", "verbatim": "sew",
                                                      "source": {"message_ref": f"transcript:{S1}#L2"}}) + "\n")
    if route == "a conversation about the model":
        discuss.folder(home).mkdir(parents=True, exist_ok=True)
        (discuss.folder(home) / "disc-00000001.jsonl").write_text(json.dumps({"op": "applied", "at": "2999-01-01T00:00:00Z"}) + "\n")
    sent = predicting(monkeypatch, guesses=[{"guess": "Sew"}], verdicts=[{"verdict": "same"}])
    done = night(home, monkeypatch)
    assert done["guessed"] == 0 and not sent["frame"] and not sent["guess"]
    assert foresight.rows(home) == [] and moment in framing.closed(home)
    assert "learned from it" in moments.jsonl(foresight.path(home))[-1]["skipped"]


def test_an_unrelated_change_to_the_model_leaves_a_decision_to_be_guessed(home, monkeypatch):  # noqa: F811
    """The other side of the test above."""
    learned(home, monkeypatch)
    decisions(home, 10)
    user_model.revise(home, lambda c: c["F"][0].update(ref=f"transcript:{S1}#L1"), by="human", message="seed")
    predicting(monkeypatch, guesses=[{"guess": "Sew"}], verdicts=[{"verdict": "same"}])
    assert night(home, monkeypatch)["guessed"] == 1


def test_a_decision_that_cannot_be_worded_blind_is_left_out_and_counted(home, monkeypatch):  # noqa: F811
    learned(home, monkeypatch)
    seed(home, 4, start=10, call={"before": "Glue or sew?", "did": "Chose to sew."})  # u10, u12 in S1; u11, u13 in S2
    write(home, S1, *linked(typed("bind it properly 10", "2026-01-10T10:00:00.000Z", "u10"),  # nothing came before it
                            said("Done."), typed("bind it properly 12", "2026-01-12T10:00:00.000Z", "u12")))
    sent = predicting(monkeypatch, frames=[None])
    done = night(home, monkeypatch)
    assert done["guessed"] == 0 and done["not_guessed"] == {framing.GONE: 2, framing.THIN: 2} and done["status"] == "ok"
    assert len(sent["frame"]) == 1 and foresight.rows(home) == []
    sent["frame"].clear()
    assert night(home, monkeypatch)["not_guessed"] == {} and not sent["frame"]  # it would come out the same


@pytest.mark.parametrize("frame", ["   ", "Glue, or sew it? " * 300])
def test_an_answer_that_words_nothing_does_not_close_the_decision(home, monkeypatch, frame):  # noqa: F811
    learned(home, monkeypatch)
    decisions(home, 10)
    predicting(monkeypatch, frames=[frame], guesses=[{"guess": "Sew"}], verdicts=[{"verdict": "same"}])
    assert night(home, monkeypatch)["guessed"] == 0 and foresight.rows(home) == []
    predicting(monkeypatch, guesses=[{"guess": "Sew"}], verdicts=[{"verdict": "same"}])
    assert night(home, monkeypatch)["guessed"] == 1


@pytest.mark.parametrize("guess, verdicts", [
    ({"guess": " "}, [{"verdict": "different"}]), ({"n": True, "guess": "Sew"}, [{"verdict": "same"}]),
    ({"guess": "Sew"}, [{"verdict": "same"}, {"n": 1, "verdict": "different"}]),
    ({"guess": "Sew"}, [{"verdict": "same", "n": True}])])
def test_an_answer_that_can_be_read_two_ways_scores_nothing(home, monkeypatch, guess, verdicts):  # noqa: F811
    learned(home, monkeypatch)
    decisions(home, 10)
    predicting(monkeypatch, guesses=[guess], verdicts=verdicts)
    done = night(home, monkeypatch)
    assert done["guessed"] == 0 and foresight.rows(home) == [] and sum(done["not_guessed"].values()) == 1


def test_a_mixed_night_keeps_what_worked_and_counts_the_rest(home, monkeypatch):  # noqa: F811
    learned(home, monkeypatch)
    ids = decisions(home, 10, 11, 12, 13)
    predicting(monkeypatch, frames=["One?", BROKEN, "Three?", "Four?"],  # the second is not worded
               guesses=[{"guess": "Sew"}, BROKEN, {"guess": "Glue"}],    # of the other three, the second is not guessed
               verdicts=[{"verdict": "same"}])                           # and the last is not compared
    done = night(home, monkeypatch)
    assert done["guessed"] == 1 and [r["moment"] for r in foresight.rows(home)] == ids[:1]
    assert done["not_guessed"] == {framing.UNWORDED: 1, framing.UNGUESSED: 1, framing.UNCOMPARED: 1}


def test_no_login_is_told_and_costs_nothing_that_was_known(home, monkeypatch):  # noqa: F811
    learned(home, monkeypatch)
    decisions(home, *range(10, 18))
    decision(home, 18, S2)  # its transcript is gone
    asked = []

    def refuse(*a, **k):
        asked.append(k["name"])
        raise call.CallFailed("not logged in", environment=True)

    monkeypatch.setattr(framing, "answer", refuse)
    done = night(home, monkeypatch)
    assert done["status"] == "failed" and "not logged in" in done["problem"]
    assert done["not_guessed"] == {framing.GONE: 1, framing.NO_MODEL: 8}
    assert len(asked) <= framing.PARALLEL  # the others were not tried
    for _ in range(framing.TRIES):  # and it is never held against a decision
        night(home, monkeypatch)
    monkeypatch.setattr(framing, "answer", call.answer)
    predicting(monkeypatch, guesses=[{"guess": "Sew"}], verdicts=[{"verdict": "same"}] * 8)
    assert night(home, monkeypatch)["guessed"] == 8


def test_a_failed_test_never_holds_back_the_learning_and_is_told_as_such(home, monkeypatch):  # noqa: F811
    learned(home, monkeypatch)
    (moment,) = decisions(home, 10)
    seed(home, 8, start=11)  # enough to rethink the model for
    predicting(monkeypatch, frames=[BROKEN])
    monkeypatch.setattr(job, "distil", lambda home, **_kw: _learn(home))
    done = night(home, monkeypatch, distilling=None)
    assert done["distilled"] == {"principles": 0}
    last = moments.jsonl(foresight.path(home))[-1]
    assert last["moment"] == moment and last["skipped"].startswith(framing.TOO_LATE) and framing.UNWORDED in last["skipped"]
    sent = predicting(monkeypatch, guesses=[{"guess": "Sew"}], verdicts=[{"verdict": "same"}])
    assert night(home, monkeypatch)["guessed"] == 0 and not sent["frame"]


def _learn(home):  # noqa: F811
    doc = view.portrait(home)
    doc["learned"] = max(m["at"] for m in moments.load(home).moments.values())
    view.portrait_path(home).write_text(json.dumps(doc))
    return {"principles": 0}


def test_a_decision_that_keeps_failing_is_given_up(home, monkeypatch):  # noqa: F811
    learned(home, monkeypatch)
    decisions(home, 10)
    sent = predicting(monkeypatch, frames=[BROKEN])
    for _ in range(framing.TRIES):
        assert night(home, monkeypatch)["not_guessed"] == {framing.UNWORDED: 1}
    sent["frame"].clear()
    assert night(home, monkeypatch)["not_guessed"] == {} and not sent["frame"]


def test_more_decisions_than_a_night_tests_are_told_and_wait(home, monkeypatch):  # noqa: F811
    learned(home, monkeypatch)
    ids = decisions(home, 10, 11)
    predicting(monkeypatch, guesses=[{"guess": "Sew"}], verdicts=[{"verdict": "same"}])
    done = {}
    assert foresight.guess(home, limit=1, done=done) == 1 and done["not_guessed"] == {framing.CROWDED: 1}
    assert foresight.guess(home, limit=1) == 1
    assert [r["moment"] for r in foresight.rows(home)] == ids[::-1]


@pytest.mark.skipif(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a folder it may not enter")
@pytest.mark.parametrize("what", ["the file", "a folder", "the root"])
def test_a_transcript_that_cannot_be_looked_for_is_not_gone(home, monkeypatch, what):  # noqa: F811
    learned(home, monkeypatch)
    decisions(home, 10)
    root = home.parent / "projects"
    shut = {"the file": root / "p" / f"{S1}.jsonl", "a folder": root / "p", "the root": root}[what]
    mode = shut.stat().st_mode
    shut.chmod(0)
    try:
        done = night(home, monkeypatch)
    finally:
        shut.chmod(mode)
    assert done["guessed"] == 0 and framing.GONE not in done["not_guessed"]
    predicting(monkeypatch, guesses=[{"guess": "Sew"}], verdicts=[{"verdict": "same"}])
    assert night(home, monkeypatch)["guessed"] == 1


def test_an_id_that_looks_like_a_secret_is_not_copied(home, monkeypatch):  # noqa: F811
    learned(home, monkeypatch)
    odd = "0123456789abcdef" * 3
    seed(home, 1, start=10, id=odd, call={"before": "Glue or sew?", "did": "Chose to sew."})
    done = night(home, monkeypatch)
    assert not foresight.path(home).exists() or odd not in foresight.path(home).read_text()
    assert done["not_guessed"] == {framing.SECRET: 1}


def test_an_older_prediction_is_marked_as_not_blind_and_not_made_again(home, monkeypatch):  # noqa: F811
    learned(home, monkeypatch)
    one, two = decisions(home, 10, 11)
    old = {"at": "2026-01-10T10:00:00Z", "moment": one, "verdict": "same"}
    moments.append(home, foresight.path(home), [old], subject="seed")
    sent = predicting(monkeypatch, guesses=[{"guess": "Sew"}], verdicts=[{"verdict": "same"}])
    assert night(home, monkeypatch)["guessed"] == 1 and len(sent["frame"]) == 1
    assert {g["moment"]: g["blind"] for g in page.data(home)["foresight"]["all"]} == {one: False, two: True}
    assert json.loads(foresight.path(home).read_text().splitlines()[0]) == old
