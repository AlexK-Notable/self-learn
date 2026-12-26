"""Where looking at missed predictions could mislead the person (S-264).

Each test is a way it once could: half a change written, one case credited with
another's evidence, a line of theirs or in their draft moved, a turned-down line
back, a secret or an id on the page, a question lost, or a night used up."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta

import pytest

from self_learn import user_model
from self_learn.portrait import call, challenge, discuss, distil, fit, foresight, job, misses, moments, page, view, voice
from test_portrait import ACTS, S1, home, linked, model, predicting, proposal, said, seed, typed, write  # noqa: F401  (home is a fixture)
from test_portrait_challenge import case, later
from test_portrait_fit import add, held
from test_portrait_misses import NEW, WHY, left, line, lines, missed, rethink, ruled, ruling, shown  # noqa: F401

SECRET = "password: hunter2222"


def drop(i, why="You never do."):
    return {"do": "drop", "id": i, "why": why}


def evidence(i, *ids, side="against"):
    return {"do": "evidence", "id": i, side: list(ids)}


def model_of(home):  # noqa: F811
    """Everything a refusal must leave alone."""
    doc = view.portrait(home)
    return user_model.show(home)["containers"], doc.get("order"), doc.get("unsure"), foresight.path(home).read_text()


def meanwhile(monkeypatch, act):
    """*act* happens while the first session is thinking."""
    real, done = misses.answer, []

    def answer(*a, **kw):
        if not done:
            done.append(act())
        return real(*a, **kw)

    monkeypatch.setattr(misses, "answer", answer)


def draft(home, entry, *, days):  # noqa: F811
    """An open draft of theirs that would drop *entry*, written *days* ago."""
    disc = discuss.start(home, "entry", entry)["discussion"]
    at = (datetime.now().astimezone() - timedelta(days=days)).isoformat()
    discuss._append(home, disc, {"op": "said", "who": "you", "text": "not me", "at": at},
                    {"op": "draft", "n": 1, "draft": {"drop": [{"id": entry, "why": "no"}]}, "at": at}, subject="seed")


# --------------------------------------------------------- all or nothing (1, 2)


def test_half_a_change_is_never_written(home, monkeypatch, line):  # noqa: F811
    b = add(home, *seed(home), title="You tape", **ACTS)
    (i,) = missed(home, went_by=[line])
    model(monkeypatch, *[ruling(ruled(i, "changed", WHY, changes=[drop(line), drop(b)]))] * 2)
    meanwhile(monkeypatch, lambda: page.answer(home, b, verdict="right"))
    done = misses.look(home)
    assert held(home, line)["status"] == held(home, b)["status"] == "CURRENT"
    assert left(home) == [i] and shown(home, i)["kind"] == "waiting" and done["problem"]


def test_an_outcome_that_cannot_be_stored_takes_its_change_with_it(home, monkeypatch, line):  # noqa: F811
    (i,) = missed(home, went_by=[line])
    before = model_of(home)
    monkeypatch.setattr(misses, "secret_scan", lambda text: '"outcome"' in text)
    model(monkeypatch, *[ruling(ruled(i, "changed", WHY, changes=[drop(line)]))] * 2)
    misses.look(home)
    assert model_of(home) == before


def test_a_merge_is_made_whole_or_not(home, monkeypatch, line):  # noqa: F811
    b = add(home, *seed(home), title="You tape", **ACTS)
    (i,) = missed(home, went_by=[line])
    prompts = model(monkeypatch, *[ruling(ruled(i, "changed", WHY, changes=[
        {**NEW, "moments": [i], "replaces": [line, b], "why": "Both say that you fix what is broken."}]))] * 2)
    meanwhile(monkeypatch, lambda: page.answer(home, b, verdict="right"))
    misses.look(home)
    assert f"{b} changed while you were thinking" in prompts[1]  # it got as far as the write
    assert held(home, line)["status"] == held(home, b)["status"] == "CURRENT" and left(home) == [i]
    assert NEW["title"] not in [e["title"] for e in held(home).values()]


@pytest.mark.parametrize("key", ["last", "LINE"])
def test_two_changes_never_share_a_name(home, monkeypatch, line, key):  # noqa: F811
    (i,) = missed(home, went_by=[line])
    key = line if key == "LINE" else key
    twice = [{**NEW, "key": key, "moments": [i]}, {**NEW, "key": "last", "title": "You also tape", "moments": [i]}]
    prompts = model(monkeypatch, *[ruling(ruled(i, "changed", WHY, changes=twice))] * 2)
    misses.look(home)
    assert "key" in prompts[1].split("COULD NOT BE USED")[1] and left(home) == [i] and len(held(home)) == 1
    ids = seed(home)
    both = [{**c, "moments": ids} for c in twice]
    assert any("a key of its own" in w for w in distil.check(
        rethink(changes=both), user_model.show(home)["containers"], moments.load(home).moments))


# ------------------------------------------------------- each its own evidence (3)


def test_each_case_answers_for_its_own_evidence(home, monkeypatch, line):  # noqa: F811
    i, j = missed(home, n=2, went_by=[line])
    model(monkeypatch, ruling(ruled(i, "changed", WHY, changes=[evidence(line, i)]), ruled(j, "changed", WHY, changes=[evidence(line, j)])),
          {"conclusions": [{"id": line, "neither": [i], "against": [j]}]}, fits=False)
    misses.look(home)
    assert held(home, line)["against"] == [i, j]
    assert fit.refresh(home)["taken_off"] == 1
    assert (shown(home, i)["kind"], shown(home, j)["kind"], left(home)) == ("waiting", "changed", [i])
    assert [c["moment"] for c in lines(home)[line]["changed_by"]] == [j]


def test_a_refused_addition_borrows_nothing_from_another(home, monkeypatch, line):  # noqa: F811
    i, j = missed(home, n=2, went_by=[line])
    reply = ruling(ruled(i, "changed", WHY, changes=[evidence(line, j)]), ruled(j, "changed", WHY, changes=[evidence(line, j)]))
    model(monkeypatch, reply, reply)
    misses.look(home)
    assert left(home) == [j] and held(home, line)["against"] == [j]


def test_a_line_that_was_reworded_meanwhile_is_looked_at_again(home, monkeypatch, line):  # noqa: F811
    (i,) = missed(home, went_by=[line])
    reword = {"title": "You glue only toys"}
    prompts = model(monkeypatch, ruling(ruled(i, "changed", WHY, changes=[drop(line)])), ruling(ruled(i)))
    meanwhile(monkeypatch, lambda: user_model.revise(
        home, lambda c: next(e for e in c["D"] if e["id"] == line).update(reword), by="distiller", message="reworded"))
    misses.look(home)
    assert held(home, line)["status"] == "CURRENT" and shown(home, i)["kind"] == "kept"
    assert "changed while you were thinking" in prompts[1] and reword["title"] in prompts[1]


def test_two_cases_do_not_change_one_line_twice(home, monkeypatch, line):  # noqa: F811
    i, j = missed(home, n=2, went_by=[line])
    reply = ruling(ruled(i, "changed", WHY, changes=[drop(line)]), ruled(j, "changed", WHY, changes=[{**NEW, "moments": [j], "replaces": [line]}]))
    prompts = model(monkeypatch, reply, ruling(ruled(j)))
    assert misses.look(home)["left"] == 0 and f"{j}:" in prompts[1].split("COULD NOT BE USED")[1]
    assert (shown(home, i)["kind"], shown(home, j)["kind"]) == ("changed", "kept")


def test_a_case_may_say_that_another_settled_it_and_stands_or_falls_with_it(home, monkeypatch, line):  # noqa: F811
    i, j = missed(home, n=2, went_by=[line])
    same = ruled(j, "kept", "This went wrong as the other one did, and the conclusion has been changed.", same_as=i)
    model(monkeypatch, ruling(same, ruled(i, "changed", WHY, changes=[drop(line)])))
    meanwhile(monkeypatch, lambda: page.answer(home, line, verdict="right"))
    misses.look(home, calls=1)
    assert left(home) == [i, j]
    b = add(home, *seed(home), title="You tape", **ACTS)
    model(monkeypatch, ruling(same, ruled(i, "changed", WHY, changes=[drop(b)])))
    (call.cache_dir(home) / "miss-tries.json").unlink()  # one that failed is asked about alone
    misses.look(home)
    assert left(home) == [] and [c["id"] for c in shown(home, j)["conclusions"]] == [b]


# ---------------------------------------------------------- the order stays (4)


def test_a_case_never_moves_a_principle(home, monkeypatch, line):  # noqa: F811
    ids = seed(home)

    def four(containers):
        return [user_model.fresh_entry(containers, "F", title=t, because="b", moments=ids, judged=ids, **ACTS)["id"]
                for t in ("You sew", "You glue", "You tape", "You press")]

    a, b, c, d = user_model.revise(home, four, by="distiller", message="seed")
    distil._apply(home, rethink(order=[a, b, c, d]), moments.load(home).moments, "2026-03")
    page.answer(home, d, verdict="right")
    (i,) = missed(home, went_by=[b])
    reply = {**ruling(ruled(i, "changed", WHY, conclusions=[b], changes=[evidence(b, i)])), "order": [b, a, d, c]}
    model(monkeypatch, reply, reply)
    misses.look(home)
    assert [p["id"] for p in page.data(home)["principles"]] == [a, b, c, d]


# ------------------------------------------------------- what is theirs (5, 6)


@pytest.mark.parametrize("change", [evidence, drop])
@pytest.mark.parametrize("whose", ["own words", "fresh draft", "old draft"])
def test_a_line_of_theirs_or_in_their_draft_is_left_alone(home, monkeypatch, line, change, whose):  # noqa: F811
    if whose == "own words":
        line = page.tell(home, "I glue toys")["entry"]
    else:
        draft(home, line, days=1 if whose == "fresh draft" else 20)
        assert line in discuss.in_hand(home)[0]
    (i,) = missed(home, went_by=[line])
    before = model_of(home)
    prompts = model(monkeypatch, *[ruling(ruled(i, "changed", WHY, changes=[change(line, i)] if change is evidence else [drop(line)]))] * 2)
    misses.look(home)
    assert model_of(home) == before and "it stays as it is" in prompts[1]
    told = distil.check(rethink(changes=[change(line, i)] if change is evidence else [drop(line)]), before[0], moments.load(home).moments,
                        hold=discuss.in_hand(home)[0])
    assert any("it stays as it is" in w for w in told)


@pytest.mark.parametrize("days", [0, 20])
def test_a_draft_opened_meanwhile_counts_too(home, monkeypatch, line, days):  # noqa: F811
    (i,) = missed(home, went_by=[line])
    model(monkeypatch, *[ruling(ruled(i, "changed", WHY, changes=[evidence(line, i)]))] * 2)
    meanwhile(monkeypatch, lambda: draft(home, line, days=days))
    misses.look(home)
    assert left(home) == [i] and not held(home, line).get("against")


def test_a_line_in_an_old_draft_is_not_argued_against(home, monkeypatch, line):  # noqa: F811
    page.answer(home, line, verdict="right")
    ids = later(home, 6, 50)
    draft(home, line, days=20)
    (i,) = missed(home, went_by=[line])
    argued = ruled(i, "asked", "Self-learn went by a conclusion you confirmed, and argued against it.", case=case(line, ids))
    prompts = model(monkeypatch, ruling(argued), ruling(argued))
    misses.look(home)
    assert "HOW IT CAN STILL CHANGE" not in prompts[0] and len(prompts) == 2 and left(home) == [i]


def test_a_line_they_turned_down_does_not_return_without_its_full_stop(home, monkeypatch, line):  # noqa: F811
    ids = seed(home)
    gone = add(home, *ids, title="You prefer glue.", **ACTS)
    page.answer(home, gone, verdict="not-me")
    (i,) = missed(home, went_by=[line])
    prompts = model(monkeypatch, *[ruling(ruled(i, "changed", WHY, changes=[{**NEW, "title": "you prefer glue", "moments": [i]}]))] * 2)
    misses.look(home)
    assert "turned down or replaced" in prompts[1] and left(home) == [i]
    model(monkeypatch, rethink(changes=[{**NEW, "title": "you prefer glue", "moments": ids}]))
    distil.distil(home)
    assert sum(user_model.reads_the_same(e["title"], "You prefer glue") for e in held(home).values() if e["status"] == "CURRENT") == 0


# -------------------------------------------------- what the person reads (7, 18, 19)


@pytest.mark.parametrize("why, fault", [(SECRET, "looks like a secret"), ("They never do.", 'says "they"'), ("See um-0a0a.", "names an id")])
def test_the_reason_for_a_drop_is_read_like_the_rest(home, monkeypatch, line, why, fault):  # noqa: F811
    (i,) = missed(home, went_by=[line])
    prompts = model(monkeypatch, *[ruling(ruled(i, "changed", WHY, changes=[drop(line, why)]))] * 2)
    misses.look(home)
    assert fault in prompts[1].split("COULD NOT BE USED")[1] and held(home, line)["status"] == "CURRENT"
    known, containers = moments.load(home).moments, user_model.show(home)["containers"]
    assert any(fault in w for w in distil.check(rethink(changes=[drop(line, why)]), containers, known))
    assert not any(fault in w for w in distil.check(rethink(changes=[drop(line)]), containers, known))


@pytest.mark.parametrize("bad", ["They want glue.", "You like um-0a0a.", SECRET])
def test_a_new_line_the_portrait_and_a_question_are_told_to_the_person(home, line, bad):  # noqa: F811
    known, containers = moments.load(home).moments, user_model.show(home)["containers"]
    fine = {**NEW, "moments": seed(home)}
    assert distil.check(rethink(changes=[fine]), containers, known) == []
    assert any("longer than" in w for w in distil.check(rethink(changes=[{**fine, "title": "x" * 500}]), containers, known))
    for part in ("title", "because", "limits"):
        assert distil.check(rethink(changes=[{**fine, part: bad}]), containers, known)
    assert distil.check({**rethink(), "portrait": [bad]}, containers, known)
    assert distil.check(rethink(unsure=[{"text": bad}]), containers, known)
    assert distil.check({**rethink(), "portrait": ["They want glue."]}, containers, known, {"kept": ["They want glue."]}) == []


@pytest.mark.parametrize("text, ok", [
    ("It was wrong.", False), ("Self-learn checked. It changed its mind.", False), ("Self-learn went by a line, so it is asking you.", False),
    ("It believed you were in a hurry.", False), ("Self-learn was right, and this counts for the conclusions it went by.", False),
    ("Self-learn believed you would glue it. What you wanted was a seam.", True), ("You glued it because it was quick.", True)])
def test_self_learn_is_never_it(text, ok):
    assert (voice.faults("why", text) == []) == ok


def test_what_is_built_in_is_said_as_it_should_be():
    for text in (misses.NOT_YET, misses.COUNTS, misses.UNWRITTEN_YET, misses.NOT_KNOWN, misses.describe(1, 1), misses.describe(3, 4),
                 misses.unusable(1), misses.unusable(2)):
        assert voice.faults("text", text) == [] and "self-learn" in text.lower(), text


def test_no_copy_of_a_prediction_shows_an_id(home, monkeypatch, line):  # noqa: F811
    page.answer(home, line, verdict="right")
    (i,) = missed(home, went_by=[line], situation=f"Use {line}?", why=f"They followed {line}.", topic=f"about {line}")
    ids = later(home, 6, 50)
    argued = ruled(i, "asked", "Self-learn went by a conclusion you confirmed, and argued against it.", case=case(line, ids))
    model(monkeypatch, ruling(argued), {"verdict": "changes", "why": "Six times since."})
    misses.look(home)
    data = page.data(home)
    texts = [data["foresight"]["all"][0][k] for k in ("situation", "why", "topic")]
    for b in lines(home).values():
        texts += [r[k] for r in b["changed_by"] + b["predictions"]["missed"] for k in ("situation", "topic")]
    assert len(texts) > 5 and not any(voice.ID.search(t) for t in texts) and f'Use "{held(home, line)["title"]}"?' in texts


def test_a_judge_speaks_to_the_person_or_is_not_heard(home, monkeypatch, line):  # noqa: F811
    page.answer(home, line, verdict="right")
    ids = later(home, 6, 50)
    model(monkeypatch, {**rethink(), "cases": [case(line, ids)]}, {"verdict": "changes", "why": f"They followed {line}."})
    distil.distil(home)
    assert challenge.rows(home) == [] and held(home, line)["status"] == "CURRENT"


# ------------------------------------------------------------- questions (8, 9)


ASKING = "Self-learn went by a conclusion you confirmed, and is asking you about that conclusion."


def ask(*beliefs, text="Is this still true?"):
    return {"text": text, "beliefs": list(beliefs), "moments": []}


@pytest.fixture
def two(home, line):  # noqa: F811
    b = add(home, *seed(home), title="You tape", **ACTS)
    for i in (line, b):
        page.answer(home, i, verdict="right")
    return line, b


def test_two_questions_that_read_the_same_are_told_apart(home, monkeypatch, two):  # noqa: F811
    a, b = two
    i, j = missed(home, n=2, went_by=[a, b])
    prompts = model(monkeypatch, ruling(ruled(i, "asked", ASKING, question=ask(a)), ruled(j, "asked", ASKING, question=ask(b))),
                    ruling(ruled(j, "asked", ASKING, question=ask(b, text="Do you still tape?"))))
    misses.look(home)
    assert "reads like" in prompts[1].split("COULD NOT BE USED")[1]
    assert [[c["id"] for c in shown(home, x)["conclusions"]] for x in (i, j)] == [[a], [b]]
    assert [u["misses"] for u in view.portrait(home)["unsure"]] == [[i], [j]]


@pytest.mark.parametrize("beliefs", [["um-ffff"], []])
def test_a_question_names_only_lines_that_are_there(home, monkeypatch, two, beliefs):  # noqa: F811
    a, _b = two
    (i,) = missed(home, went_by=[a])
    question = ask(*([a, *beliefs] if beliefs else []))
    model(monkeypatch, *[ruling(ruled(i, "asked", ASKING, question=question))] * 2)
    misses.look(home)
    assert left(home) == [i] and view.portrait(home)["unsure"] == []


def test_a_question_about_a_line_they_reworded_meanwhile_is_not_asked(home, monkeypatch, two):  # noqa: F811
    a, b = two
    (i,) = missed(home, went_by=[a])
    model(monkeypatch, *[ruling(ruled(i, "asked", ASKING, question=ask(a, b)))] * 2)
    meanwhile(monkeypatch, lambda: page.answer(home, a, words="I sew now"))
    misses.look(home)
    assert left(home) == [i] and view.portrait(home)["unsure"] == []


def test_a_question_keeps_its_links_through_any_number_of_rethinks(home, monkeypatch, two):  # noqa: F811
    a, _b = two
    (i,) = missed(home, went_by=[a])
    model(monkeypatch, ruling(ruled(i, "asked", ASKING, question=ask(a))))
    misses.look(home)
    asked = view.portrait(home)["unsure"]
    for unsure in ([{"text": "Is this still true?"}], [], [{"text": "Is this still true", "beliefs": []}], []):
        model(monkeypatch, rethink(unsure=unsure))
        distil.distil(home)
        assert view.portrait(home)["unsure"] == asked
    (j,) = missed(home, start=60, went_by=[a])
    prompts = model(monkeypatch, ruling(ruled(j, "asked", ASKING, question={"id": asked[0]["id"]})))
    misses.look(home)
    assert asked[0]["id"] in prompts[0] and view.portrait(home)["unsure"] == [{**asked[0], "misses": [i, j]}]
    assert shown(home, j)["question"] == shown(home, i)["question"] and [c["id"] for c in shown(home, j)["conclusions"]] == [a]


def test_a_question_about_a_line_that_gives_way_to_one_they_put_back_is_closed(home, two):  # noqa: F811
    a, _b = two
    new = user_model.revise(home, lambda c: user_model.fresh_entry(c, "D", title="You sew", because="b", rewrote=a, **ACTS), by="distiller", message="s")["id"]
    doc = {**view.portrait(home), "unsure": [{"id": "ask-00000001", "text": "Is it?", "beliefs": [new], "moments": [], "misses": ["mo-1"]}]}

    def replaced(containers):
        user_model.lapsed(next(e for e in containers["D"] if e["id"] == a), f"consolidated-into:{new}")

    user_model.revise(home, replaced, by="distiller", message="s", also=lambda _n: {view.portrait_path(home): json.dumps(doc)})
    assert len(page.data(home)["unsure"]) == 1
    page.restore(home, a)
    assert page.data(home)["unsure"] == []


@pytest.mark.parametrize("act", ["right", "not-me", "words", "talk"])
def test_their_word_on_the_line_the_same_day_settles_the_question(home, monkeypatch, two, act):  # noqa: F811
    a, _b = two
    (i,) = missed(home, went_by=[a])
    model(monkeypatch, ruling(ruled(i, "asked", ASKING, question=ask(a))))
    misses.look(home)
    if act == "talk":
        disc = discuss.start(home, "unsure", "0")["discussion"]
        reply = {"summary": "s", "settled": [{"text": "Is this still true?", "answer": "Yes, for toys."}]}
        model(monkeypatch, f"Yes.\n{discuss.MARK}\n" + json.dumps(reply))
        discuss.say(home, disc, "yes, for toys")
        discuss.apply(home, disc, 1)
    else:
        page.answer(home, a, **({"words": "I sew"} if act == "words" else {"verdict": act}))
    assert page.data(home)["unsure"] == [] and shown(home, i)["kind"] == "asked"
    question = shown(home, i)["question"]
    assert (question["state"], question["answer"]) == (("answered", "Yes, for toys.") if act == "talk" else ("closed", None))


# ---------------------------------------------------- what a guess went by (10)


@pytest.mark.parametrize("because, went_by", [
    ("I followed {a}, unlike {b}. Unsure about {c}.", "a"), ("{a} notes that you do not want patches.", "a"),
    ("{a} and {b} both say you sew.", "ab"), ("You want causes fixed ({a}, {b}).", "ab"), ("Going by {a}, though not {b}.", "a"),
    ("This is not about {a}.", ""), ("{a} does not apply here.", ""), ("It might be {a}.", ""), ("Despite {a}, you glue.", ""),
    ("You were not following {a}.", ""), ("I followed {a}. But {a} may not fit toys.", ""),
    ("Something about {a} seemed close.", ""), ("Unlike what {a} says, you glue.", "")])
def test_only_a_plain_attribution_is_read_from_an_old_reason(home, line, because, went_by):  # noqa: F811
    names = {"a": line, "b": add(home, *seed(home), title="You tape"), "c": add(home, *seed(home), title="You press")}
    (i,) = missed(home, because=because.format(**names), **{"from": None})
    (row,) = foresight.rows(home)
    assert foresight.went_by(row) == ([names[k] for k in went_by] or None)
    told = page.data(home)["foresight"]["all"][0]
    assert (told["from_known"], told["from_inferred"]) == (False, bool(went_by))
    assert ("worked out from an older reason" in view.for_agents(home)) == bool(went_by)
    moments.append(home, foresight.path(home), [row], subject="again")  # an append must not make it a fact
    assert not isinstance(moments.jsonl(foresight.path(home))[-1].get("from"), list)
    assert not isinstance(foresight.rows(home)[0].get("from"), list) and foresight.went_by(foresight.rows(home)[0]) == foresight.went_by(row)


@pytest.mark.parametrize("given, kept", [({}, None), ({"from": ["um-zzzz"]}, None), ({"from": "um-1"}, None), ({"from": []}, [])])
def test_a_guess_that_does_not_say_what_it_went_by_is_not_known(home, monkeypatch, given, kept):  # noqa: F811
    ids = seed(home)
    model(monkeypatch, proposal(ids))
    distil.distil(home)
    seed(home, 1, start=10, call={"before": "Glue or sew?", "did": "Sewed."})
    write(home, S1, *linked(said("Glue or sew?"), typed("bind it properly 10", "2026-01-10T10:00:00.000Z", "u10")))
    predicting(monkeypatch, guesses=[{"guess": "Sew", **given}], verdicts=[{"verdict": "same"}])
    foresight.guess(home, limit=5)
    (row,) = foresight.rows(home)
    assert foresight.went_by(row) == kept
    text = distil._prompt(home, user_model.show(home)["containers"], moments.load(home).moments, None)
    assert ("RIGHT GUESSES THAT WENT BY NO LINE" in text) == (kept == [])


# --------------------------------------------------- the line and the nights (11, 14)


def test_answers_refused_at_the_last_moment_do_not_take_every_night(home, monkeypatch, line):  # noqa: F811
    old = missed(home, n=15, went_by=[line])
    (fresh,) = missed(home, start=80, at="2026-03-01T10:00:00Z")
    now = [time.time()]
    monkeypatch.setattr(misses.time, "time", lambda: now[0])
    real = misses._carry_out

    def late(answer, *a, **kw):  # fine when it is checked, refused when it is written
        if answer["id"] in old and kw.get("live"):
            raise distil.Refused("something changed meanwhile")
        return real(answer, *a, **kw)

    monkeypatch.setattr(misses, "_carry_out", late)
    calls = []

    def reply(_home, **kw):
        calls.append(re.findall(r"^CASE (mo-\w+)", kw["prompt"], re.M))
        return json.dumps(ruling(*map(ruled, calls[-1])))

    monkeypatch.setattr(misses, "answer", reply)
    nights = 0
    while fresh in left(home):
        nights += 1
        assert nights <= 4
        misses.look(home, calls=misses.A_NIGHT)
        now[0] += 86400
    assert set(left(home)) == set(old)


def test_a_case_that_spoils_an_answer_does_not_keep_its_neighbours(home, monkeypatch, line):  # noqa: F811
    ids = missed(home, n=3)
    put = []

    def reply(_home, **kw):
        put.append(re.findall(r"^CASE (mo-\w+)", kw["prompt"], re.M))
        return "garbled" if ids[0] in put[-1] else json.dumps(ruling(*map(ruled, put[-1])))

    monkeypatch.setattr(misses, "answer", reply)
    misses.look(home)
    misses.look(home, again=True)
    assert put[:2] == [ids] * 2 and left(home) == ids[:1]


def test_a_failure_counts_on_the_next_night_too(home, monkeypatch, line):  # noqa: F811
    (i,) = missed(home)
    prompts = model(monkeypatch, *["not json"] * 4)
    assert [misses.look(home, calls=1)["calls"] for _ in range(3)] == [1, 1, 0]
    now = time.time()
    for days, calls in ((5.9, 0), (6.1, 1)):
        monkeypatch.setattr(misses.time, "time", lambda: now + days * 86400)
        assert misses.look(home, calls=1)["calls"] == calls
    assert len(prompts) == 3


def test_a_night_with_failed_hearings_stays_within_its_calls(home, monkeypatch, line):  # noqa: F811
    entries = [line, *(add(home, *seed(home), title=f"You tape {n}", **ACTS) for n in range(3))]
    for e in entries:
        page.answer(home, e, verdict="right")
    ids = later(home, 6, 50)
    for n, e in enumerate(entries):
        missed(home, start=60 + n, went_by=[e], at=f"2026-02-0{n + 1}T10:00:00Z")
    add(home, *seed(home), title="You press")  # work for the call that is left
    kinds = []

    def answer(_home, *, name, prompt, **_kw):
        kinds.append(name.split("-")[0])
        if kinds[-1] == "case":
            raise call.CallFailed("garbled")
        if kinds[-1] == "distil":
            most = 1 if "at most 1 more tonight" in prompt else 3
            return json.dumps({**rethink(), "cases": [case(e, ids) for e in entries[:most]]} if "HOW IT CAN STILL CHANGE" in prompt else rethink())
        if kinds[-1] == "misses":
            return json.dumps(ruling(*(ruled(i, "asked", "Self-learn went by a conclusion you confirmed, and argued against it.",
                                             case=case(e, ids)) for i, e in zip(re.findall(r"^CASE (mo-\w+)", prompt, re.M), entries))))
        return "{}"

    for module in (misses, challenge, distil, fit):
        monkeypatch.setattr(module, "answer", answer)
    monkeypatch.setattr(job, "worth_distilling", lambda *_a: True)
    done = job.run(home, now=time.time())
    assert kinds.count("misses") + kinds[:kinds.index("distil")].count("case") == misses.A_NIGHT == done["looked"]["calls"]
    assert kinds.count("case") == challenge.A_NIGHT and "phrases" in kinds


# -------------------------------------------------------- odd and broken answers (12, 13)


ODD = [None, 7, [], {}, [[]], [{}], [None], "x", {"text": []}, [{"text": []}], True]


@pytest.mark.parametrize("odd", ODD, ids=repr)
def test_a_misshapen_answer_is_a_fault_not_a_crash(home, monkeypatch, line, odd):  # noqa: F811
    (i,) = missed(home, went_by=[line])
    fine = ruled(i, "changed", WHY, changes=[drop(line)])
    replies = [odd, {"misses": odd}, {"misses": [odd]}, *({"misses": [{**fine, k: odd}]} for k in ("id", "outcome", "why", "changes", "conclusions")),
               *({"misses": [{**fine, "changes": [{**c, k: odd}]}]} for c in (drop(line), evidence(line, i), {**NEW, "moments": [i], "replaces": [line]})
                 for k in ("do", "id", "key", "moments", "against", "replaces", "yields_to", "title", "why", "about", "limits", "acted_on")),
               *({"misses": [ruled(i, "asked", ASKING, **{k: v})]} for k, v in (
                   ("question", odd), ("case", odd), ("question", {"text": "Is it?", "beliefs": odd}), ("question", {"id": odd}),
                   ("case", {**case(line, []), "instead": odd}), ("case", {**case(line, []), "against": odd}))),
               {"misses": [ruled(i, same_as=odd)]}, {"misses": [], "unsure": [odd]}]
    for reply in replies:
        monkeypatch.setattr(misses, "answer", lambda *_a, reply=reply, **_k: json.dumps(reply))
        misses.look(home, again=True)
        if not left(home):  # some shapes are harmless
            home_rows = [r for r in moments.jsonl(foresight.path(home))][:1]
            foresight.path(home).write_text("".join(json.dumps(r) + "\n" for r in home_rows))
            user_model.revise(home, lambda c: next(e for e in c["D"] if e["id"] == line).update(status="CURRENT", changed_condition=None),
                              by="distiller", message="again")


def test_a_good_answer_survives_a_bad_one_beside_it(home, monkeypatch, line):  # noqa: F811
    i, j = missed(home, n=2)
    bad = ruled(j, "changed", WHY, changes=[drop("um-ffff")])
    prompts = model(monkeypatch, ruling(ruled(i), bad), ruling(bad))
    assert misses.look(home)["looked_at"] == 1 and left(home) == [j]
    assert re.findall(r"^CASE (mo-\w+)", prompts[1], re.M) == [j]  # only what is still open is asked again


def test_two_tries_that_each_answer_one_case_answer_both(home, monkeypatch, line):  # noqa: F811
    i, j = missed(home, n=2)
    model(monkeypatch, ruling(ruled(i)), ruling(ruled(j)))
    assert misses.look(home) | {"stopped": None} == {"calls": 2, "looked_at": 2, "left": 0, "problem": None, "stopped": None}


# ------------------------------------------------------------- the run by hand (15)


def test_no_login_halfway_keeps_what_was_done_and_calls_nothing_more(home, monkeypatch, line):  # noqa: F811
    ids = missed(home, n=7)
    add(home, *seed(home), title="You press")  # there is other work due

    def reply(_home, **kw):
        put = re.findall(r"^CASE (mo-\w+)", kw["prompt"], re.M)
        if ids[0] not in put:
            raise call.CallFailed("not logged in", environment=True)
        return json.dumps(ruling(*map(ruled, put)))

    monkeypatch.setattr(misses, "answer", reply)
    monkeypatch.setattr(fit, "answer", lambda *_a, **_k: pytest.fail("there is no login"))
    done = job.refresh_words(home)
    assert (done["looked"]["looked_at"], done["looked"]["left"], done["looked"]["calls"], done["problem"]) == (5, 2, 2, "not logged in")
    assert "looked at 5 predictions" in done["message"] and left(home) == ids[5:]


def test_a_change_that_did_not_last_is_not_reported_as_done(home, monkeypatch, line):  # noqa: F811
    (i,) = missed(home, went_by=[line])
    model(monkeypatch, ruling(ruled(i, "changed", WHY, changes=[evidence(line, i)])), {"conclusions": [{"id": line, "neither": [i]}]}, fits=False)
    done = job.refresh_words(home)
    assert (done["looked"]["looked_at"], done["looked"]["left"]) == (0, 1) and done["problem"] and "looked at 1 prediction " not in done["message"]


# ----------------------------------------------------------------- the size (16)


def test_no_prompt_outgrows_its_ceiling(home, monkeypatch, line):  # noqa: F811
    long = "sew the cracked spine again " * 60
    ids = seed(home, 150, situation=long)
    entries = [add(home, *ids[10 * n:10 * n + 10], title=f"You sew {n}", limits="Except " + long, **ACTS) for n in range(15)]
    for e in entries:
        page.answer(home, e, verdict="right")
    later(home, 7, 200)
    for n in range(5):
        missed(home, start=220 + n, went_by=entries[3 * n:3 * n + 3], situation=long * 5, did=long * 5, because=long * 5, why=long * 5)

    doc = {**view.portrait(home), "unsure": [{"id": f"ask-{n:08x}", "text": f"{n} {long[:780]}", "beliefs": [entries[0]], "moments": [],
                                              "misses": ["mo-00000001"], "asked": "2026-02-02"} for n in range(1000)]}
    user_model.revise(home, lambda _c: None, by="distiller", message="seed", also=lambda _n: {view.portrait_path(home): json.dumps(doc)})
    prompts = []

    def reply(_home, **kw):
        prompts.append(kw["prompt"])
        return "garbled " * 100_000

    monkeypatch.setattr(misses, "answer", reply)
    misses.look(home)
    assert prompts and max(map(len, prompts)) <= misses.PROMPT_CHARS
    seen = [i for p in prompts for i in re.findall(r"^CASE (mo-\w+)", p, re.M)]
    assert set(seen) == {r["moment"] for r in foresight.rows(home)}
    put = [re.findall(r"^CASE (mo-\w+)", p, re.M) for p in prompts]
    assert 0 < len(put[0]) < misses.AT_ONCE  # fewer at once, before anything about them is left out
    assert not re.search(r"\(\d+ more are not shown", prompts[0].split("\nTHE MOMENTS (")[1])
    for p in prompts:  # what an answer needs is never what is cut
        assert p.count('"misses" has one outcome') and "ALL THE LINES OF THE MODEL" in p
        shown_ids = re.findall(r"^(mo-\w+) \d{4}", p, re.M)
        assert len(shown_ids) == len(set(shown_ids))
    asked = view.for_agents(home).split("NOT SURE")[1]
    assert len(asked) < 20_000 and re.search(r"9\d\d more", asked)
    text = distil._prompt(home, user_model.show(home)["containers"], moments.load(home).moments, None)
    assert len(text.split("ASKED BECAUSE OF A WRONG GUESS")[1].split("THE MOMENTS (")[0]) < 20_000


# ------------------------------------------------------------------ the past (17)


def test_answers_to_other_questions_stay_in_a_rethink_of_the_past(home, line):  # noqa: F811
    doc = {**view.portrait(home), "settled": [{"at": "2026-01-01", "text": "Maps too?", "answer": "Yes."}]}
    user_model.revise(home, lambda _c: None, by="distiller", message="s", also=lambda _n: {view.portrait_path(home): json.dumps(doc)})
    assert "Maps too? They said: Yes." in distil._prompt(home, user_model.show(home)["containers"], moments.load(home).moments, "2026-01-31")


def test_a_rethink_of_the_past_reads_no_prediction(home, monkeypatch, line):  # noqa: F811
    (i,) = missed(home, went_by=[line], did="Taped on the day.")
    missed(home, start=60, verdict="same", did="Pressed on the day.")
    page.answer(home, line, verdict="right")
    model(monkeypatch, ruling(ruled(i, "asked", ASKING, question=ask(line))))
    misses.look(home)
    args = home, user_model.show(home)["containers"], moments.load(home).moments
    for told in ("Taped on the day.", "Pressed on the day.", "Gone by in", "Is this still true?"):
        assert told in distil._prompt(*args, None) and told not in distil._prompt(*args, "2026-01-31")
    disc = discuss.start(home, "unsure", "0")["discussion"]
    model(monkeypatch, f"Yes.\n{discuss.MARK}\n" + json.dumps(
        {"summary": "s", "settled": [{"text": "Is this still true?", "answer": "Yes, for toys."}]}))
    discuss.say(home, disc, "yes")
    discuss.apply(home, disc, 1)
    assert "They said: Yes, for toys." in distil._prompt(*args, None)
    assert "They said: Yes, for toys." not in distil._prompt(*args, "2026-01-31")


def test_an_answer_goes_to_the_question_it_was_given_for(home, monkeypatch, two):  # noqa: F811
    """The question in a draft is gone, and another with the same words has come."""
    a, b = two
    (i,) = missed(home, went_by=[a])
    model(monkeypatch, ruling(ruled(i, "asked", ASKING, question=ask(a))))
    misses.look(home)
    disc = discuss.start(home, "unsure", "0")["discussion"]
    model(monkeypatch, f"Yes.\n{discuss.MARK}\n" + json.dumps(
        {"summary": "s", "settled": [{"text": "Is this still true?", "answer": "Yes, for toys."}]}))
    discuss.say(home, disc, "yes")
    page.answer(home, a, verdict="right")
    (j,) = missed(home, start=60, went_by=[b])
    model(monkeypatch, ruling(ruled(j, "asked", ASKING, question=ask(b))))
    misses.look(home)
    with pytest.raises(discuss.Stale):
        discuss.apply(home, disc, 1)
    assert [u["misses"] for u in view.portrait(home)["unsure"]] == [[j]]


# ------------------------------------------------------------------ the page (20)


def test_an_old_conclusion_keeps_its_history(home, monkeypatch, line):  # noqa: F811
    (i,) = missed(home, went_by=[line])
    model(monkeypatch, ruling(ruled(i, "changed", WHY, changes=[drop(line)])))
    misses.look(home)

    def more(containers):
        for n in range(31):
            entry = user_model.fresh_entry(containers, "D", title=f"Earlier {n}", because="b")
            user_model.lapsed(entry, "Changed")
            entry["lapsed_at"] = "2099-01-01"

    user_model.revise(home, more, by="human", message="seed")
    data = page.data(home)
    assert len(data["dropped"]) == 30 and line not in [b["id"] for b in data["dropped"]]
    past = data["past"][line]
    assert (past["title"], past["standing"]) == (held(home, line)["title"], "dropped")
    assert [r["moment"] for r in past["changed_by"]] == [r["moment"] for r in past["predictions"]["missed"]] == [i]


def test_a_draft_they_open_while_one_case_is_heard_costs_only_the_next_case(home, monkeypatch):  # noqa: F811
    """The look at the cases stopped on a KeyError, and with it the rest of the night."""
    x, y = (add(home, *seed(home, 2, start=n), title=title, **ACTS) for n, title in ((1, "You sew"), (5, "You tape")))
    for one in (x, y):
        page.answer(home, one, verdict="right")
    i, j = missed(home, went_by=[x, y], n=2)
    ids = later(home, 6, 50)
    real = challenge.answer

    def hearing(*a, **kw):
        draft(home, y, days=0)
        return real(*a, **kw)

    monkeypatch.setattr(challenge, "answer", hearing)
    prompts = model(monkeypatch, ruling(*[ruled(k, "asked", WHY, case=case(one, ids)) for k, one in ((i, x), (j, y))]),
          {"verdict": "changes", "why": "You do, now."})
    misses.look(home)
    assert (held(home, x)["status"], held(home, y)["status"]) == ("LAPSED", "CURRENT")  # the first is heard and written
    assert left(home) == [j] and len(prompts) == 2  # the second waits, and is not heard
