"""Where predictions, untested decisions and real decisions meet (S-264).

What would hurt: a decision nobody guessed counted as a guess, a real decision
answered for three times or never, an agent's objection told as the person's
own act, or a page that shows one half of what became of a conclusion."""

from __future__ import annotations

import copy
import json
import re

import pytest

from self_learn import attribution, cases, user_model
from self_learn.overseer import run
from self_learn.portrait import discuss, distil, fit, foresight, framing, job, misses, moments, outcomes, page, view, voice
from test_cases import _record
from test_portrait import ACTS, home, model, predicting, seed  # noqa: F401  (home is a fixture)
from test_portrait_challenge import case as argue
from test_portrait_challenge import later
from test_portrait_fit import add, held
from test_portrait_framing import BROKEN, decision, decisions, learned, night
from test_portrait_misses import NEW, STAYS, WHY, left, line, lines, missed, rethink, ruled, ruling  # noqa: F401  (line is a fixture)

BECAUSE = "You prefer short lessons."


@pytest.fixture
def three(home, line):  # noqa: F811
    """Three conclusions that one decision can lean on."""
    return [line, *(add(home, *seed(home), title=t, **ACTS) for t in ("You tape", "You press"))]


def decide(home, tmp_path, *entries, verb="reject", **kw):  # noqa: F811
    return _record(tmp_path, home, outcome=verb, dependencies={"user_model": [f"{e}@r1" for e in entries]},
                   decision={"verb": verb, "confidence": "settled", "because": BECAUSE}, **kw)


def correct(home, case, by="human", text="Keep the lesson"):  # noqa: F811
    if by == "human":  # at their own terminal, so the commit says they wrote it
        with attribution.process("human"):
            cases.observe(home, case, "corrected", by=by, text=text, words_by="human")
    else:
        cases.observe(home, case, "corrected", by=by, text=text)


def agree(home, case):  # noqa: F811
    cases.observe(home, case, "presented", by="human", to="human", covering="decision", outcome="agreed", via="cli", text="Seen")


def stored(home):  # noqa: F811
    return moments.jsonl(foresight.path(home))


# ------------------------------------------------- a decision that was not tested


def test_a_decision_nobody_guessed_is_no_case_and_counts_for_nothing(home, monkeypatch):  # noqa: F811
    learned(home, monkeypatch)
    (entry,) = held(home)
    waits, wrong = decisions(home, 10, 11)
    gone = decision(home, 12, session="99999999-1111-4111-8111-111111111111")  # its transcript is not there
    replies = {"frame": [BROKEN, {"decision": "Glue or sew?"}], "guess": [{"guesses": [{"n": 1, "guess": "Glue", "from": [entry]}]}],
               "compare": [{"verdicts": [{"n": 1, "verdict": "different", "why": "w", "topic": "a spine"}]}]}

    def session(spec):
        reply = replies[spec.sidecar_key.removeprefix("portrait-").split("-")[0]].pop(0)
        return reply if reply is BROKEN else type(BROKEN)(ok=True, stdout=json.dumps(reply), cost_usd=0)

    monkeypatch.setattr(framing, "PARALLEL", 1)
    from self_learn import ask
    monkeypatch.setattr(ask, "summary_session", session)
    done = night(home, monkeypatch)
    assert (done["guessed"], done["not_guessed"]) == (1, {framing.UNWORDED: 1, framing.GONE: 1})
    assert {r["moment"] for r in stored(home) if r.get("skipped")} == {waits, gone}

    assert left(home) == [wrong] and [r["moment"] for r in foresight.rows(home)] == [wrong]
    told = page.data(home)
    assert (told["foresight"]["total"], told["foresight"]["waiting"], len(told["foresight"]["all"])) == (1, 1, 1)
    assert [p["moment"] for p in lines(home)[entry]["predictions"]["missed"]] == [wrong]
    assert "Gone by in 1 prediction: 1 wrong." in view.for_agents(home)
    # The one that still waits for its test is not shown to a session that can change the model; the lost one is.
    prompts = model(monkeypatch, ruling(ruled(wrong)))
    misses.look(home)
    assert re.findall(r"^CASE (\S+),", prompts[0], re.M) == [wrong] and waits not in prompts[0] and gone in prompts[0]
    assert left(home) == [] and {r["moment"] for r in stored(home) if r.get("skipped")} == {waits, gone}


def test_a_waiting_decision_that_was_learned_outside_the_night_is_closed(home, monkeypatch):  # noqa: F811
    learned(home, monkeypatch)
    (moment,) = decisions(home, 10)
    predicting(monkeypatch, frames=[BROKEN])
    night(home, monkeypatch)
    assert moment not in framing.closed(home)
    model(monkeypatch, rethink(order=[p["id"] for p in page.data(home)["principles"]]))
    distil.distil(home)  # a reading of the history by hand
    foresight.guess(home, limit=5)
    assert moment in framing.closed(home) and left(home) == []


def test_a_prediction_that_holds_a_secret_is_counted_and_not_kept(home, monkeypatch):  # noqa: F811
    learned(home, monkeypatch)
    decisions(home, 10)
    predicting(monkeypatch, guesses=[{"guess": "password: hunter2222"}], verdicts=[{"verdict": "different"}])
    assert night(home, monkeypatch)["not_guessed"] == {framing.SECRET: 1}
    assert foresight.rows(home) == [] and "hunter2222" not in foresight.path(home).read_text() and left(home) == []


ABOUT = {"situation": "They had a cracked spine and could glue or sew it.", "guess": "They would glue it.",
         "because": "They like it quick.", "did": "They sewed it themselves."}
TO_YOU = {"situation": "You had a cracked spine and could glue or sew it.", "guess": "You would glue it.",
          "because": "You like it quick.", "did": "You sewed it yourself."}


def predicted(home, monkeypatch, **bad):  # noqa: F811
    """One night's prediction, worded about them, and what each session says to
    them, but for *bad*."""
    learned(home, monkeypatch)
    decisions(home, 10)
    file = moments.path(home)
    file.write_text(file.read_text().replace("Chose to sew.", ABOUT["did"]))
    said = TO_YOU | bad
    sent = predicting(monkeypatch, frames=[{"decision": ABOUT["situation"], "told": said["situation"]}],
                      guesses=[{"guess": ABOUT["guess"], "because": ABOUT["because"], "from": [],
                                "told": {k: said[k] for k in ("guess", "because")}}],
                      verdicts=[{"verdict": "different", "why": "You wanted it to last.", "topic": "a cracked spine", "did": said["did"]}])
    assert foresight.guess(home, limit=5) == 1
    return sent, foresight.rows(home)[0]


def test_a_new_prediction_is_told_to_the_person_without_a_call_of_the_night(home, monkeypatch):  # noqa: F811
    sent, row = predicted(home, monkeypatch)
    names = {"situation": "situation", "guessed": "guess", "because": "because", "did": "did"}
    assert {k: row[k] for k in names} == {k: ABOUT[v] for k, v in names.items()}
    told = page.data(home)["foresight"]["all"][0]
    assert {k: told[k] for k in names} == {k: TO_YOU[v] for k, v in names.items()}
    assert ABOUT["situation"] in sent["guess"][1] and ABOUT["situation"] in sent["compare"][1]  # the agents' words are what is used
    assert TO_YOU["situation"] not in sent["guess"][1] + sent["compare"][1]
    assert not any(x in sent["frame"][1] + sent["guess"][1] for x in (ABOUT["did"], TO_YOU["did"], "bind it properly 10"))
    model(monkeypatch)  # any call but the fit check would fail
    assert fit.refresh(home)["retold"] == 0


@pytest.mark.parametrize("part, bad", [
    ("situation", "They had a cracked spine and could glue or sew it."), ("situation", "You had a cracked spine and could only sew it."),
    ("guess", "You would glue it, says um-0a0a."), ("because", None), ("because", 7), ("did", "You sewed it yourself, password: hunter2222"),
    ("did", "")])
def test_only_what_fails_the_check_is_left_for_the_night(home, monkeypatch, part, bad):  # noqa: F811
    _sent, row = predicted(home, monkeypatch, **{part: bad})
    key = "guessed" if part == "guess" else part
    assert voice.unretold(row) == [key] and key not in row["told"] and len(row["told"]) == 3
    prompts = model(monkeypatch, {"predictions": [{"id": row["moment"], key: TO_YOU[part]}]})
    assert fit.refresh(home)["retold"] == 1 and len(prompts) == 1
    assert page.data(home)["foresight"]["all"][0][key] == TO_YOU[part]


# ------------------------------------------------- a decision that was reversed


def test_the_latest_agents_word_counts_until_the_owner_speaks(home, tmp_path, line):  # noqa: F811
    case = decide(home, tmp_path, line)

    def examined(n, holds):
        name = f"week{n}"
        (home / "cases" / "runs").mkdir(exist_ok=True)
        (home / "cases" / "runs" / f"{name}.json").write_text(json.dumps(
            {"actor": "overseer", "findings": [{"case": case, "kind": "examined", "holds": holds}]}))
        cases.observe(home, case, "examined", by="overseer", text="Checked", reserved_id=run._observation_id(name, 1))

    def result():
        (told,) = lines(home)[line]["used"]["decisions"]
        assert bool(left(home)) == (told["result"] == "reversed")
        return told["result"], told["answer"]["by"]

    correct(home, case, by="steward")
    assert result() == ("reversed", "steward")
    examined(1, True)
    assert result() == ("stood", "overseer")
    examined(2, False)
    assert result() == ("reversed", "overseer")
    agree(home, case)
    examined(3, False)
    assert result() == ("stood", "human")
    correct(home, case)
    examined(4, True)
    assert result() == ("reversed", "human")


def test_a_reversed_decision_is_one_case_however_many_conclusions_it_leaned_on(home, monkeypatch, tmp_path, three):  # noqa: F811
    case = decide(home, tmp_path, *three)
    stood, unknown = decide(home, tmp_path, *three), decide(home, tmp_path, three[0])
    agree(home, stood)
    assert left(home) == []
    correct(home, case)
    (key,) = left(home)
    assert key.startswith(f"{case}@")
    said = "Self-learn believed you would let the lesson go. You keep what is still in use, and the conclusion now says so."
    prompts = model(monkeypatch, ruling(ruled(key, "changed", said, changes=[
        {**NEW, "moments": seed(home), "replaces": [three[0]]}, {"do": "drop", "id": three[1], "why": "You never do."}])))
    assert misses.look(home) == {"calls": 1, "looked_at": 1, "left": 0, "problem": None, "stopped": False}
    shown = prompts[0].split("\nTHE CASES")[1].split("THE LINES THESE GUESSES WENT BY")[0]
    assert re.findall(r"^CASE (\S+),", prompts[0], re.M) == [key]
    assert f"because: {BECAUSE}" in shown and "what followed: You corrected the decision." in shown and "self-learn decided: " in shown
    assert "they did:" not in shown and "self-learn guessed:" not in shown and all(e in shown for e in three)
    row = stored(home)[-1]
    assert set(row) == {"decision", "basis", "outcome"} and (row["decision"], row["outcome"]["text"]) == (case, said)

    data = page.data(home)
    assert data["foresight"] is None and data["decisions"] == {"count": 3, "stood": 1, "reversed": 1, "unknown": 1, "waiting": 0}
    now = {e["title"]: e["id"] for e in held(home).values()}
    for entry, did in ((three[0], "replaced"), (three[1], "dropped"), (now[NEW["title"]], "wrote")):
        (by,) = lines(home)[entry]["changed_by"]
        assert (by["decision"], by["moment"], by["did"], by["text"]) == (case, None, did, said) and by["decided_at"] <= by["at"]
    for entry in three:
        fates = {d["case"]: (d["result"], (d["came_of"] or {}).get("text")) for d in lines(home)[entry]["used"]["decisions"]}
        assert fates == {case: ("reversed", said), stood: ("stood", None)} | ({unknown: ("not known", None)} if entry == three[0] else {})
    assert set(data["past"]) == set(three[:2]) and data["past"][three[1]]["used"]["reversed"] == 1

    agree(home, case)  # they put it back after all: no case any more, but what it changed stays in the history
    assert left(home) == [] and page.data(home)["decisions"]["reversed"] == 0
    assert [c["decision"] for c in lines(home)[three[1]]["changed_by"]] == [case]
    correct(home, case, text="No, keep it.")
    assert len(left(home)) == 1 and left(home) != [key]  # and what they say later is a case of its own


def test_an_agents_objection_is_never_told_as_the_persons_act(home, monkeypatch, tmp_path, line):  # noqa: F811
    case = decide(home, tmp_path, line)
    correct(home, case, by="overseer", text="The rejection was wrong")
    (key,) = left(home)
    prompts = model(monkeypatch, ruling(ruled(key)))
    misses.look(home)
    shown = prompts[0].split("\nTHE CASES")[1].split("THE LINES THESE GUESSES WENT BY")[0]
    assert "what followed: The self-learn overseer corrected the decision." in shown and "says nothing about what the owner wanted" in shown
    assert not re.search(r"\b(?:they did|You corrected|You undid)\b", shown)
    (told,) = lines(home)[line]["used"]["decisions"]
    assert told["answer"]["by"] == "overseer" and told["came_of"]["text"] == STAYS and told["came_of"]["kind"] == "kept"
    (missing,) = missed(home, start=60, went_by=[line])  # and the next case of the line is told how that one ended
    prompts = model(monkeypatch, ruling(ruled(missing)))
    misses.look(home)
    assert "Gone by in 1 prediction: 1 wrong. Self-learn used this conclusion in 1 decision about lessons. 1 decision was reversed." in prompts[0]
    earlier = prompts[0].split("answered for already:")[1]
    assert "What followed: The self-learn overseer corrected" in earlier and STAYS in earlier
    text = distil._prompt(home, user_model.show(home)["containers"], moments.load(home).moments, None)
    assert "What followed: The self-learn overseer corrected" in text.split("SOMEBODY REVERSED")[1]


def test_a_reversed_decision_is_under_every_rule_of_the_queue(home, monkeypatch, tmp_path, three):  # noqa: F811
    a, b, _c = three
    page.answer(home, a, verdict="right")
    case = decide(home, tmp_path, a, b)
    correct(home, case)
    (key,) = left(home)
    before = user_model.show(home)["containers"], stored(home)
    drop = {"do": "drop", "id": b, "why": "You never do."}
    for reply, fault in (
            (ruled(key, "changed", WHY, changes=[drop, {**drop, "id": a}]), "it stays as it is"),   # theirs, and then none of it
            (ruled(key, "changed", WHY, changes=[{**drop, "why": "password: hunter2222"}]), "looks like a secret"),
            (ruled(key, why="They wanted it kept."), 'says "they"'), (ruled(key, why=f"See {case}."), "names an id"),
            (ruled(key.partition("@")[0]), "left out")):
        prompts = model(monkeypatch, ruling(reply), ruling(reply))
        done = misses.look(home, again=True)
        assert fault in prompts[1].split("COULD NOT BE USED")[1] and done["problem"] and left(home) == [key]
        assert (user_model.show(home)["containers"], stored(home)) == before
    assert misses.look(home)["calls"] == 0  # it failed often enough to be left alone for a while


def test_a_later_word_of_theirs_is_not_settled_by_an_older_answer(home, monkeypatch, tmp_path, line):  # noqa: F811
    case = decide(home, tmp_path, line)
    correct(home, case, by="overseer", text="The rejection was wrong")
    (key,) = left(home)
    model(monkeypatch, ruling(ruled(key, "changed", WHY, changes=[{"do": "drop", "id": line, "why": "You never do."}])))
    real = misses.answer
    monkeypatch.setattr(misses, "answer", lambda *a, **kw: (correct(home, case), real(*a, **kw))[1])
    misses.look(home, calls=1)
    assert held(home, line)["status"] == "CURRENT" and stored(home) == []
    (now,) = left(home)
    assert now != key and now.startswith(case)


def test_a_reversed_decision_shares_the_nights_calls_and_hearings(home, monkeypatch, tmp_path, line):  # noqa: F811
    page.answer(home, line, verdict="right")
    correct(home, decide(home, tmp_path, line))
    (key,) = left(home)
    ids = later(home, 6, 50)
    argued = ruled(key, "asked", "Self-learn went by a conclusion you confirmed, and argued against it.", case=argue(line, ids))
    model(monkeypatch, ruling(argued), {"verdict": "changes", "why": "Six times since."})
    assert misses.look(home, calls=misses.a_night(home)) == {"calls": 2, "looked_at": 1, "left": 0, "problem": None, "stopped": False}
    assert lines(home)[line]["used"]["decisions"][0]["came_of"]["case"]["upheld"] is True


def test_a_huge_record_of_a_decision_does_not_outgrow_the_prompt(home, monkeypatch, tmp_path, line):  # noqa: F811
    case = decide(home, tmp_path, line)
    correct(home, case, text="Keep the lesson. " * 5_000)
    for n in range(20):
        correct(home, case, by="overseer", text=f"The rejection was wrong {n}")
    (key,) = left(home)
    prompts = model(monkeypatch, ruling(ruled(key)))
    assert misses.look(home)["looked_at"] == 1 and prompts[0].count("Keep the lesson.") < 100
    assert prompts[0].count("Later: The self-learn overseer corrected the decision.") == 20  # what came after is not what is cut


# --------------------------------------------------------- both halves together


def test_a_conclusion_shows_its_predictions_and_its_decisions(home, monkeypatch, tmp_path, line):  # noqa: F811
    other = add(home, *seed(home), title="You press")
    (right,) = missed(home, verdict="same", went_by=[line])
    (wrong,) = missed(home, start=60, went_by=[line])
    good, bad, silent = (decide(home, tmp_path, line) for _ in range(3))
    agree(home, good)
    correct(home, bad)
    b = lines(home)[line]
    assert [p["moment"] for p in b["predictions"]["right"] + b["predictions"]["missed"]] == [right, wrong]
    assert {k: b["used"][k] for k in ("count", "stood", "reversed", "unknown")} == dict(count=3, stood=1, reversed=1, unknown=1)
    assert {d["case"]: d["result"] for d in b["used"]["decisions"]} == {good: "stood", bad: "reversed", silent: "not known"}
    assert {d["case"]: (d["came_of"] or {}).get("kind") for d in b["used"]["decisions"]} == {good: None, bad: "waiting", silent: None}
    assert all(d["decided"] and d["date"] for d in b["used"]["decisions"])
    assert lines(home)[other]["used"]["count"] == 0 and page.data(home)["foresight"]["total"] == 2
    said = ("Gone by in 2 predictions: 1 right, 1 wrong. Self-learn used this conclusion in 3 decisions about lessons. "
            "1 decision stood. 1 decision was reversed. The result is not known for 1 decision.")
    text = view.for_agents(home)
    assert text.count(said) == 1 and text.count("Self-learn used this conclusion") == 1
    past = distil._prompt(home, user_model.show(home)["containers"], moments.load(home).moments, "2026-01-31")
    assert "Self-learn used this conclusion" not in past and "SOMEBODY REVERSED" not in past
    assert {left(home)[0], left(home)[1].partition("@")[0]} == {wrong, bad}


def test_a_dropped_conclusion_keeps_the_decisions_it_led_to(home, tmp_path, line):  # noqa: F811
    case = decide(home, tmp_path, line)
    rows = outcomes.decisions(home)
    was = copy.deepcopy(rows)
    assert [r["case"] for r in outcomes.by_line(home, rows)[line]] == [case] and rows == was  # one reading serves all
    page.answer(home, line, verdict="not-me")
    assert [d["case"] for d in page.data(home)["past"][line]["used"]["decisions"]] == [case]


def test_a_damaged_record_is_still_listed_and_says_nothing(home, tmp_path, line):  # noqa: F811
    broken = decide(home, tmp_path, line)
    correct(home, broken)
    (path,) = (home / "cases").glob(f"*/{broken}.md")
    path.write_text(path.read_text().replace(BECAUSE, "Changed after it was signed."))
    (told,) = lines(home)[line]["used"]["decisions"]
    assert (told["case"], told["result"], told["came_of"]) == (broken, "not known", None) and left(home) == []


def test_the_run_by_hand_answers_for_reversed_decisions_too(home, monkeypatch, tmp_path, line):  # noqa: F811
    correct(home, decide(home, tmp_path, line))
    (key,) = left(home)
    model(monkeypatch, ruling(ruled(key)))
    done = job.refresh_words(home)
    assert (done["looked"]["looked_at"], done["looked"]["left"], done["problem"]) == (1, 0, None)
    assert "looked at 1 prediction that missed or decision that was reversed" in done["message"]


def test_a_question_asked_for_a_reversed_decision_waits_like_any_other(home, monkeypatch, tmp_path, line):  # noqa: F811
    page.answer(home, line, verdict="right")
    correct(home, decide(home, tmp_path, line))
    (key,) = left(home)
    asked = {"text": "Do you still glue?", "beliefs": [line], "moments": []}
    model(monkeypatch, ruling(ruled(key, "asked", "Self-learn went by a conclusion you confirmed, and is asking you about that conclusion.",
                                    question=asked)))
    misses.look(home)
    model(monkeypatch, rethink())
    distil.distil(home)
    (waits,) = view.portrait(home)["unsure"]
    assert waits["misses"] == [key] and outcomes.reversals(home) and left(home) == []
    disc = discuss.start(home, "unsure", "0")["discussion"]
    model(monkeypatch, f"Yes.\n{discuss.MARK}\n" + json.dumps({"summary": "s", "settled": [{"text": asked["text"], "answer": "Yes."}]}))
    discuss.say(home, disc, "yes")
    discuss.apply(home, disc, 1)
    assert lines(home)[line]["used"]["decisions"][0]["came_of"]["question"]["state"] == "answered"
