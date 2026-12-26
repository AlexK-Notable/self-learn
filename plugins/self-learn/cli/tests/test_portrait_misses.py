"""What comes of each prediction, right or not (S-264).

What would hurt: a miss nobody answers for, an outcome that claims a change
that was never made, a change no case asked for, the person's own line moved,
or a night's calls spent on the same miss for good."""

from __future__ import annotations

import json
import re
import time

import pytest

from self_learn import cli, user_model
from self_learn.primitives import chrono
from self_learn.portrait import call, challenge, discuss, distil, fit, foresight, job, misses, moments, page, view
from test_usage_limits import noted  # noqa: F401
from test_portrait import ACTS, home, model, proposal, seed  # noqa: F401  (home is a fixture)
from test_portrait_challenge import case, later
from test_portrait_fit import TIMED_OUT, add, held

WHY = "Self-learn believed you would take the quick fix. What you minded was the wait, and the conclusion now says so."
STAYS = "The conclusion still holds, and this was a toy, which its limits already name."


def missed(home, *ids, start=40, went_by=(), n=1, **extra):  # noqa: F811
    """*n* predictions that were wrong, on days of their own; their ids."""
    made = seed(home, n, start=start, at="2026-02-01T10:00:00.000Z")
    moments.append(home, foresight.path(home), [
        {"at": f"2026-02-01T10:00:{k:02d}.000Z", "guessed_at": "2026-02-02T03:00:00+00:00", "moment": i, "situation": "Glue or sew?",
         "guessed": "Glue", "because": "It is quick.", "did": "Sewed.", "why": "You wanted it to last.", "verdict": "different",
         "topic": f"a spine {i[-2:]}", "from": list(went_by), **extra} for k, i in enumerate(made)], subject="seed")
    return made


def ruled(i, kind="kept", why=STAYS, **extra):
    """One case's answer, with what it changes, asks or argues."""
    return {"id": i, "outcome": kind, "why": why, **extra}


def ruling(*outcomes):
    """What the session about the cases answers."""
    return {"misses": list(outcomes)}


def rethink(*, changes=(), order=(), unsure=()):
    return {"changes": list(changes), "order": list(order), "portrait": ["You fix things once."], "unsure": list(unsure)}


def shown(home, i):  # noqa: F811
    return next(g for g in page.data(home)["foresight"]["all"] if g["moment"] == i)["outcome"]


def lines(home):  # noqa: F811
    d = page.data(home)
    return {b["id"]: b for b in [*d["principles"], *(b for g in d["groups"] for b in g["items"]), *d["yours"], *d["dropped"]]}


def left(home):  # noqa: F811
    return [r["moment"] for r in misses.waiting(home)]


@pytest.fixture
def line(home):  # noqa: F811
    """A conclusion that a guess went by, all its evidence looked at, in a
    model that has been thought through once."""
    ids = seed(home)
    entry = add(home, *ids, title="You glue what is quick to glue", judged=ids, **ACTS)
    distil._apply(home, rethink(), moments.load(home).moments, "2026-03", "2026-03")
    return entry


NEW = {"do": "belief", "key": "last", "title": "You want a repair to last", "because": "You said so.", "about": "quality", **ACTS}


# ------------------------------------------------------------- the three ways


def test_a_change_made_for_a_miss_is_told_on_both_sides(home, monkeypatch, line):  # noqa: F811
    (i,) = missed(home, went_by=[line])
    assert shown(home, i) == {"kind": "waiting", "at": None, "text": misses.NOT_YET, "conclusions": [], "question": None, "case": None,
                              "learned_from": []}
    assert page.data(home)["foresight"]["waiting"] == 1
    before, doc = foresight.path(home).read_text(), view.portrait(home)
    prompts = model(monkeypatch, ruling(ruled(i, "changed", WHY, changes=[{**NEW, "moments": [i], "replaces": [line]}])))
    done = misses.look(home)
    assert done == {"calls": 1, "looked_at": 1, "left": 0, "problem": None, "stopped": False}
    case_, rest = prompts[0].split("\nTHE CASES")[1].split("THE LINES THESE GUESSES WENT BY, IN FULL")
    for told in ("Glue or sew?", "guessed: Glue", "they did: Sewed.", "It is quick.", f"went by: {line}"):
        assert told in case_
    lines_, moments_ = rest.split("ALL THE LINES OF THE MODEL")[0], rest.split("\nTHE MOMENTS (")[1]
    assert all(told in lines_ for told in ("why: So it lasts.", "Gone by in 1 prediction: 1 wrong."))
    assert all(moments_.count(told) == 1 for told in ('"bind it properly 40"', '"bind it properly 4"'))
    assert foresight.path(home).read_text().startswith(before)  # only ever added to
    was, now = (moments.jsonl(foresight.path(home))[n] for n in (0, -1))
    assert {k: v for k, v in now.items() if k != "outcome"} == was
    new = next(b["id"] for b in lines(home).values() if b["title"] == NEW["title"])
    got = shown(home, i)
    assert (got["kind"], got["text"]) == ("changed", WHY)
    assert [(c["id"], c["did"], c["standing"]) for c in got["conclusions"]] == [
        (new, "wrote", "unreviewed"), (line, "replaced", "replaced")]
    assert got["conclusions"][1]["now"] == {"id": new, "title": NEW["title"], "standing": "unreviewed"}
    for b, did in ((new, "wrote"), (line, "replaced")):
        (by,) = lines(home)[b]["changed_by"]
        assert (by["moment"], by["topic"], by["did"], by["text"]) == (i, "a spine 28", did, WHY)
        assert (by["decided_at"], by["at"]) == ("2026-02-01T10:00:00.000Z", got["at"]) and got["at"] == now["outcome"]["at"]
        assert got["at"][:10] not in ("2026-02-01", "2026-02-02")  # the day it was looked at, not of the decision or the guess
    assert view.portrait(home) == doc  # when it was last rethought, and from what, is as it was

    page.answer(home, new, verdict="not-me")  # and what became of it later can still be followed
    first, second = shown(home, i)["conclusions"]
    assert (first["standing"], first["dropped_because"], second["now"]["standing"]) == ("dropped", distil.NOT_THEM, "dropped")


def test_nothing_changed_and_why_and_the_next_case_is_told(home, monkeypatch, line):  # noqa: F811
    i, j = missed(home, n=2, went_by=[line])
    model(monkeypatch, ruling(ruled(i, conclusions=[line]), ruled(j)))
    assert misses.look(home)["looked_at"] == 2
    assert (shown(home, i)["kind"], shown(home, i)["text"]) == ("kept", STAYS)
    assert [(c["id"], c["did"]) for c in shown(home, i)["conclusions"]] == [(line, "kept")] and shown(home, j)["conclusions"] == []
    assert lines(home)[line]["changed_by"] == []
    (k,) = missed(home, start=60, went_by=[line], did="Taped.")
    prompts = model(monkeypatch, ruling(ruled(k)))
    misses.look(home)
    assert prompts[0].split("answered for already:")[1].count(STAYS) == 2
    text = distil._prompt(home, user_model.show(home)["containers"], moments.load(home).moments, None)
    assert "They did: Taped. You wanted it to last. What came of it: " + STAYS in text


def test_a_line_of_theirs_is_asked_about_and_the_question_waits_for_them(home, monkeypatch, line):  # noqa: F811
    page.answer(home, line, verdict="right")
    (i,) = missed(home, went_by=[line])
    question = {"text": "Do you still glue when it is quick?", "beliefs": [line], "moments": [i]}
    asks = ruled(i, "asked", "Self-learn went by a conclusion you confirmed, and is asking you about that conclusion.")
    prompts = model(monkeypatch, ruling(asks), ruling({**asks, "question": question}))
    misses.look(home)
    assert "this line is theirs" in prompts[0] and 'give "question" or "case"' in prompts[1]
    got = shown(home, i)
    assert got["question"] == {"text": question["text"], "answer": None, "state": "open"}
    assert [(c["id"], c["did"], c["standing"]) for c in got["conclusions"]] == [(line, "asked", "confirmed")]

    prompts = model(monkeypatch, rethink())  # a rethink that forgets it does not take it back
    distil.distil(home)
    assert question["text"] in prompts[0].split("ASKED BECAUSE OF A WRONG GUESS")[1]
    (asked,) = page.data(home)["unsure"]
    assert (asked["text"], asked["id"]) == (question["text"], view.portrait(home)["unsure"][0]["id"])
    new = page.answer(home, line, words="I sew everything now")["entry"]
    assert page.data(home)["unsure"] == [] and shown(home, i)["question"]["state"] == "closed"
    assert shown(home, i)["conclusions"][0]["now"]["standing"] == "yours"
    page.restore(home, line, undo_reword=new)
    assert shown(home, i)["question"] == got["question"]
    assert page.data(home)["unsure"] == [asked]


@pytest.mark.parametrize("verdict, standing", [("changes", ["replaced", "unreviewed"]), ("stays", ["confirmed"])])
def test_a_case_says_how_it_ended(home, monkeypatch, line, verdict, standing):  # noqa: F811
    page.answer(home, line, verdict="right")
    (i,) = missed(home, went_by=[line], situation="A spine cracked. Glue or sew?")
    ids = later(home, 6, 50)
    argued = ruled(i, "asked", "Self-learn went by a conclusion you confirmed, and argued that you have moved on.", case=case(line, ids))
    prompts = model(monkeypatch, ruling(argued), {"verdict": verdict, "why": "Six times since."})
    assert misses.look(home) == {"calls": 2, "looked_at": 1, "left": 0, "problem": None, "stopped": False}
    assert line in prompts[0].split("HOW IT CAN STILL CHANGE")[1] and all(f"\n{m} 2099-" in prompts[0] for m in ids)
    got = shown(home, i)
    assert (got["case"]["upheld"], got["case"]["why"], got["question"]) == (verdict == "changes", "Six times since.", None)
    assert [c["standing"] for c in got["conclusions"]] == standing
    assert bool(lines(home)[line]["changed_by"]) == (verdict == "changes")


def test_a_case_nobody_could_hear_leaves_the_miss_in_line(home, monkeypatch, line):  # noqa: F811
    page.answer(home, line, verdict="right")
    (i,) = missed(home, went_by=[line])
    argued = ruled(i, "asked", "Self-learn went by a conclusion you confirmed, and argued it.", case=case(line, later(home, 6, 50)))
    model(monkeypatch, ruling(argued), "not json")
    assert misses.look(home)["looked_at"] == 0 and left(home) == [i]


def test_the_nights_cases_are_shared_by_every_job(home, monkeypatch, line, noted):  # noqa: F811
    page.answer(home, line, verdict="right")
    later(home, 6, 50)
    args = home, user_model.show(home)["containers"], moments.load(home).moments
    assert line in challenge.brief(*args) and challenge.brief(*args, only=set()) == ""
    heard = {"op": "case", "upheld": False, "target": "x", "moments": [], "why": "w", "at": chrono.now_iso()}
    moments.append(home, challenge.path(home), [{**heard, "id": f"chal-0000000{n}"} for n in range(3)], subject="seed")
    assert challenge.brief(*args) == ""
    assert any("at most 0 more tonight" in w for w in challenge.faults(home, {"cases": [case(line, [])]}, *args[1:]))
    assert (3, True, 1, "cases", "waits") in [n[2:] for n in noted["user_model.cases_per_night"]]


def test_a_new_principle_takes_the_place_of_the_one_it_replaces(home, monkeypatch, line):  # noqa: F811
    ids = seed(home)

    def three(containers):
        return [user_model.fresh_entry(containers, "F", title=t, because="b", moments=ids, judged=ids, **ACTS)["id"] for t in ("You sew", "You glue", "You tape")]

    a, b, c = user_model.revise(home, three, by="distiller", message="seed")
    distil._apply(home, rethink(order=[a, b, c]), moments.load(home).moments, "2026-03")
    (i,) = missed(home, went_by=[b])
    model(monkeypatch, ruling(ruled(i, "changed", WHY, changes=[
        {**NEW, "do": "principle", "key": "new", "moments": ids, "replaces": [a]}, {"do": "drop", "id": c, "why": "You never tape."}])))
    misses.look(home)
    assert [p["title"] for p in page.data(home)["principles"]] == [NEW["title"], "You glue"]


# --------------------------------------------------------- what is not believed

DROP = {"do": "drop", "id": "LINE", "why": "You never do."}
ASK = {"text": "Do you glue toys?", "beliefs": ["LINE"], "moments": []}


@pytest.mark.parametrize("bad, fault", [
    ({"why": ""}, '"why" is needed'),
    ({"why": "x" * 501}, "longer than 500"),
    ({"why": "They only glue toys."}, 'says "they"'),
    ({"why": "The line um-0a0a still holds."}, "names an id"),
    ({"why": "You ruled on this before."}, "never used"),
    ({"why": "It believed you were in a hurry."}, 'calls self-learn "it"'),
    ({"conclusions": ["um-ffff"]}, "no such conclusion um-ffff"),
    ({"changes": [NEW]}, 'only a "changed" outcome'),
    ({"outcome": "noted"}, "must be one of"),
    ({"outcome": "changed", "why": WHY}, "what you change because of this case"),
    ({"outcome": "changed", "why": "You wanted it to last.", "changes": [DROP]}, "name self-learn"),
    ({"outcome": "asked", "why": WHY, "question": ASK}, "lines that are there and are theirs"),
    ({"outcome": "asked", "why": WHY, "question": {"id": "ask-00000000"}}, "no question ask-00000000 is waiting"),
    ({"outcome": "asked", "why": WHY, "question": ASK, "case": {}}, "one of them"),
    (None, "left out"),
])
def test_an_answer_that_will_not_do_goes_back_once_and_the_rest_is_kept(home, monkeypatch, line, bad, fault):  # noqa: F811
    i, j = missed(home, n=2, went_by=[line])
    items = [ruled(j, "changed", WHY, changes=[{**NEW, "moments": [j]}])]
    if bad is not None:
        bad = json.loads(json.dumps(bad).replace("LINE", line))
        items.insert(0, ruled(i, bad.pop("outcome", "kept")) | bad)
    reply = ruling(*items)
    prompts = model(monkeypatch, reply, reply)
    done = misses.look(home)
    assert f"- {i}: " in prompts[1] and fault in prompts[1].split("YOUR LAST ANSWER")[1]
    assert (done["looked_at"], left(home), shown(home, j)["kind"], shown(home, i)["kind"]) == (1, [i], "changed", "waiting")
    assert "could not be used for 1 prediction" in done["problem"] and view.portrait(home)["unsure"] == []
    assert held(home, line)["status"] == "CURRENT" and len(held(home)) == 2


def test_a_change_that_stands_under_no_case_is_not_made(home, monkeypatch, line):  # noqa: F811
    (i,) = missed(home, went_by=[line])
    model(monkeypatch, {**ruling(ruled(i)), "changes": [{"do": "drop", "id": line, "why": "x"}]})
    assert misses.look(home)["looked_at"] == 1 and held(home, line)["status"] == "CURRENT"


@pytest.mark.parametrize("second", [TIMED_OUT, "not json", {"misses": "none"}], ids=["timeout", "garbled", "broken"])
def test_what_was_right_is_not_lost_to_the_second_try(home, monkeypatch, line, second):  # noqa: F811
    i, j = missed(home, n=2)
    model(monkeypatch, ruling(ruled(i)), second)
    assert misses.look(home)["looked_at"] == 1 and left(home) == [j]


def test_an_outcome_never_claims_what_the_run_did_not_do(home, monkeypatch, line):  # noqa: F811
    """The person settles the line while the cases are being looked at."""
    i, j, k = missed(home, n=3, went_by=[line])
    model(monkeypatch, ruling(ruled(i, "changed", WHY, changes=[{**NEW, "moments": [i], "replaces": [line]}]),
                              ruled(j, "kept", "This went wrong as the other one did.", same_as=i), ruled(k)))
    real = misses.answer

    def slow(*a, **kw):
        page.answer(home, line, verdict="right")
        return real(*a, **kw)

    monkeypatch.setattr(misses, "answer", slow)
    assert misses.look(home, calls=1)["looked_at"] == 1
    assert left(home) == [i, j] and held(home, line)["status"] == "CURRENT" and len(held(home)) == 1


def test_evidence_that_is_taken_off_again_puts_the_miss_back_in_line(home, monkeypatch, line):  # noqa: F811
    (i,) = missed(home, went_by=[line])
    reply = ruling(ruled(i, "changed", WHY, changes=[{"do": "evidence", "id": line, "against": [i]}]))
    model(monkeypatch, reply, {"conclusions": [{"id": line, "neither": [i]}]}, fits=False)
    misses.look(home)
    assert shown(home, i)["conclusions"][0]["did"] == "evidence" and lines(home)[line]["changed_by"][0]["moment"] == i
    assert fit.refresh(home)["taken_off"] == 1
    assert shown(home, i)["kind"] == "waiting" and left(home) == [i] and lines(home)[line]["changed_by"] == []
    prompts = model(monkeypatch, reply, ruling(ruled(i)))
    misses.look(home)
    assert "was taken off" in prompts[1] and shown(home, i)["kind"] == "kept"


OLD = {"kind": "kept", "at": "2026-02-03T00:00:00+00:00", "text": "The guess did not reach for a line you already had.", "touched": []}


def test_nothing_changed_said_without_knowing_the_model_had_learned_is_said_again_once(home, monkeypatch, line):  # noqa: F811
    """Before a session was told which lines had counted a case since its guess,
    it could say the guess overlooked a line that was written because of it."""
    i, j, k = missed(home, n=3, went_by=[line], outcome=OLD)
    assert left(home) == []  # the control: what was answered stays answered while nothing has counted the case
    since = add(home, i, title="You want a repair to last", judged=[i], **ACTS)
    add(home, title="You mind the smell of glue", against=[j], judged=[j], **ACTS)
    (new,) = missed(home, start=70, went_by=[line])
    assert left(home) == [new, i, j]  # what was never looked at comes first; k, which no line counts, stays answered
    assert shown(home, i)["text"] == misses.LOOKING_AGAIN and shown(home, new)["text"] == misses.NOT_YET
    assert [(c["id"], c["side"]) for c in shown(home, i)["learned_from"]] == [(since, "for")] and shown(home, k)["learned_from"] == []
    prompts = model(monkeypatch, ruling(ruled(new), ruled(i, conclusions=[since]), ruled(j)))
    assert misses.look(home) == {"calls": 1, "looked_at": 3, "left": 0, "problem": None, "stopped": False}
    case_i, case_j = (prompts[0].split(f"CASE {c},")[1].split("\nCASE ")[0].split("\n\n")[0] for c in (i, j))
    assert f"counted since the guess, when self-learn learned from this decision: for {since}" in case_i
    assert "counted since the guess, when self-learn learned from this decision: against um-" in case_j
    assert "counted since the guess" not in prompts[0].split(f"CASE {new},")[1].split("\nCASE ")[0]
    shown_in_full = prompts[0].split("THE OTHER LINES THAT HAVE COUNTED ONE OF THESE CASES SINCE ITS GUESS, IN FULL")[1].split("ALL THE LINES OF THE MODEL")[0]
    assert "You want a repair to last" in shown_in_full and "You mind the smell of glue" in shown_in_full
    got = shown(home, i)
    assert (got["kind"], got["text"]) == ("kept", STAYS) and [c["id"] for c in got["learned_from"]] == [since]
    stored = {r["moment"]: r["outcome"] for r in foresight.rows(home) if r.get("outcome")}
    assert stored[i]["counted"] == [since] and stored[new]["counted"] == [] and "counted" not in stored[k]
    model(monkeypatch)  # no session is asked again: an answer given with that knowledge stands
    assert left(home) == [] and misses.look(home)["calls"] == 0


def test_a_change_made_for_a_case_is_not_what_counted_it_before(home, monkeypatch, line):  # noqa: F811
    """``counted`` is what the session was told, not what it did itself."""
    (i,) = missed(home, went_by=[line])
    model(monkeypatch, ruling(ruled(i, "changed", WHY, changes=[{"do": "evidence", "id": line, "against": [i]}])))
    misses.look(home)
    stored = next(r["outcome"] for r in foresight.rows(home) if r["moment"] == i)
    assert stored["counted"] == [] and [(c["id"], c["side"]) for c in shown(home, i)["learned_from"]] == [(line, "against")]


def test_what_an_earlier_answer_changes_is_not_what_the_session_was_told(home, monkeypatch, line):  # noqa: F811
    """One answer writes a line that counts the next case too, and another drops
    the only line that had counted an older case. Each case stands as the
    session saw it."""
    i, j = missed(home, n=2, went_by=[line])
    (old,) = missed(home, start=60, outcome=OLD)
    since = add(home, old, title="You want a repair to last", judged=[old], **ACTS)
    model(monkeypatch, ruling(ruled(i, "changed", WHY, changes=[{**NEW, "title": "You sew what must hold", "moments": [i, j]},
                                                                  {"do": "drop", "id": since, "why": "You never said so."}]),
                              ruled(j, same_as=i), ruled(old)))
    assert misses.look(home) == {"calls": 1, "looked_at": 3, "left": 0, "problem": None, "stopped": False}
    stored = {r["moment"]: r["outcome"] for r in foresight.rows(home) if r.get("outcome")}
    assert stored[j]["counted"] == [] and stored[j]["touched"][0]["did"] == "same"  # the new line was not there to be told of
    assert stored[old]["counted"] == [since] and (shown(home, old)["kind"], shown(home, old)["text"]) == ("kept", STAYS)
    assert held(home, since)["status"] == "LAPSED" and left(home) == []


def test_one_looked_at_again_never_goes_before_one_never_looked_at(home, monkeypatch, line):  # noqa: F811
    again = missed(home, n=2, went_by=[line], outcome=OLD)
    add(home, *again, title="You want a repair to last", judged=again, **ACTS)
    (first,) = missed(home, start=60, went_by=[line])
    others = missed(home, start=70, n=2)
    monkeypatch.setattr(misses, "AT_ONCE", 2)
    put = all_ruled(monkeypatch)
    misses.look(home)
    assert put == [[first, others[0]], [others[1], again[0]], [again[1]]]


# --------------------------------------------------------------------- the line


def all_ruled(monkeypatch, *never):
    """Every case is answered for, but those in *never*; returns what was put."""
    put = []

    def reply(_home, **kw):
        put.append(re.findall(r"^CASE (mo-\w+)", kw["prompt"], re.M))
        return json.dumps(ruling(*(ruled(i) for i in put[-1] if i not in never)))

    monkeypatch.setattr(misses, "answer", reply)
    return put


def test_every_miss_gets_its_turn_and_a_stubborn_one_holds_up_nobody(home, monkeypatch, line, capsys):  # noqa: F811
    ids = missed(home, n=5)
    monkeypatch.setattr(misses, "AT_ONCE", 2)
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    put = all_ruled(monkeypatch, ids[0])
    assert misses.look(home, calls=1)["left"] == 4 and put == [ids[:2]]
    # There was no call left to ask again. The next night takes the others first and that one last, by itself.
    assert misses.look(home, calls=3)["left"] == 1 and put[1:] == [ids[2:4], ids[4:], ids[:1]]
    assert misses.look(home)["calls"] == 0 and left(home) == ids[:1]  # then it is left alone for a while
    assert cli.main(["user-model", "refresh-words", "--json"]) == 1  # by hand it is asked about again
    done = json.loads(capsys.readouterr().out)
    assert put[4:] == [ids[:1]] * 2 and (done["looked"]["looked_at"], done["looked"]["left"]) == (0, 1)
    assert "1 more still waits" in done["message"] and "could not be used for 1 prediction" in done["message"]
    now = time.time()
    monkeypatch.setattr(misses.time, "time", lambda: now + misses.AGAIN + 60)
    assert misses.look(home)["calls"] == 2  # it never leaves the line


def test_a_look_ends_when_nothing_it_is_told_gets_stored(home, monkeypatch, line):  # noqa: F811
    """What to ask next must not hang on the last answer having been saved."""
    ids = missed(home, n=5)
    monkeypatch.setattr(misses, "AT_ONCE", 2)
    monkeypatch.setattr(misses, "_store", lambda *_a: {})
    put, real = [], misses._next

    def bounded(*a):
        assert len(put) < 5, "the same misses are put again and again"
        put.append([r["moment"] for r in real(*a)])
        return real(*a)

    monkeypatch.setattr(misses, "_next", bounded)
    all_ruled(monkeypatch)
    assert misses.look(home)["left"] == 5 and put == [ids[:2], ids[2:4], ids[4:], []]


def test_misses_of_the_same_line_are_seen_together(home, monkeypatch, line):  # noqa: F811
    (a,) = missed(home, went_by=[line], at="2026-02-01T00:00:00Z")
    (b,) = missed(home, start=50, at="2026-02-02T00:00:00Z")
    (c,) = missed(home, start=60, went_by=[line], at="2026-02-03T00:00:00Z")
    monkeypatch.setattr(misses, "AT_ONCE", 2)
    put = all_ruled(monkeypatch)
    assert misses.look(home)["left"] == 0 and put == [[a, c], [b]]


def test_the_night_looks_at_them_with_nothing_else_new_within_its_calls(home, monkeypatch, line, noted):  # noqa: F811
    monkeypatch.setattr(misses, "AT_ONCE", 1)
    ids = missed(home, n=5)
    monkeypatch.setattr(foresight, "unlearned", lambda _home: [])
    assert not job.worth_distilling(home, time.time())
    put, shares = all_ruled(monkeypatch), []
    real = fit.refresh
    monkeypatch.setattr(fit, "refresh", lambda h, **kw: shares.append(kw["calls"]) or real(h, **kw))
    assert job.run(home, now=1e9, distilling=False)["looked"] is None and put == []
    done = job.run(home, now=2e9)
    assert (done["status"], done["looked"]["left"], done["distilled"], put) == ("ok", 2, None, [[i] for i in ids[:3]])
    assert shares == [1]
    assert job.run(home, now=3e9)["looked"]["left"] == 0
    assert (3, 0, 3, True, 2, "predictions", "waits") in noted["user_model.miss_calls_per_night"]


def test_no_login_is_said_and_costs_no_miss_its_place(home, monkeypatch, line):  # noqa: F811
    (i,) = missed(home)

    def refuse(*_a, **_k):
        raise call.CallFailed("not logged in", environment=True)

    monkeypatch.setattr(misses, "answer", refuse)
    with monkeypatch.context() as due:  # with a rethink due as well
        due.setattr(job, "worth_distilling", lambda *_a: True)
        due.setattr(distil, "answer", lambda *_a, **_k: pytest.fail("there is no login"))
        assert job.run(home, now=1e9)["reason"] == "not logged in"
    done = job.refresh_words(home)
    assert done["problem"] == "not logged in" and done["looked"]["left"] == 1 and misses._tries(home) == {} and left(home) == [i]
    model(monkeypatch, *[TIMED_OUT] * 2)
    monkeypatch.setattr(misses, "answer", call.answer)
    night = job.run(home, now=2e9)
    assert night["status"] == "failed" and "did not answer" in night["reason"] and list(misses._tries(home)) == [i]


def test_a_decision_still_to_be_guessed_is_not_shown(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    model(monkeypatch, proposal(ids))
    distil.distil(home)
    (new,) = seed(home, 1, start=12, call={"before": "Tape or sew?", "did": "Taped."})
    (i,) = missed(home, situation="A spine had cracked. Glue or sew?")
    prompts = model(monkeypatch, ruling(ruled(i)))
    misses.look(home)
    assert ids[0] in prompts[0] and new not in prompts[0] and [m["id"] for m in foresight.unlearned(home)] == [new]


# ----------------------------------------------------------- what was right too


def test_a_right_prediction_counts_for_what_it_went_by(home, monkeypatch, line):  # noqa: F811
    (r,) = missed(home, verdict="same", went_by=[line])
    (w,) = missed(home, start=50, verdict="partly", went_by=[line])
    (nothing,) = missed(home, start=60, verdict="same")
    (old,) = missed(home, start=70, verdict="same", **{"from": None})
    found = lines(home)[line]["predictions"]
    assert [(p["moment"], p["topic"], p["verdict"]) for p in found["right"]] == [(r, "a spine 28", "same")]
    assert [(p["moment"], p["verdict"]) for p in found["missed"]] == [(w, "partly")]
    unused = add(home, *seed(home), title="You press")
    assert "Gone by in 2 predictions: 1 right, 1 a wash." in view.for_agents(home)
    assert view.for_agents(home).count("Gone by in") == 1 and lines(home)[unused]["predictions"] == {"right": [], "missed": []}
    assert [(shown(home, i)["kind"], shown(home, i)["text"]) for i in (r, nothing, old)] == [
        ("right", "Self-learn was right, and this counts for the conclusions behind the prediction."),
        ("right", "Self-learn was right without using any conclusion, so self-learn knows something about you that is written down nowhere."),
        ("right", "Self-learn was right. Which conclusions were behind the prediction was not written down at the time.")]
    assert [(c["id"], c["did"]) for c in shown(home, r)["conclusions"]] == [(line, "right")]
    text = distil._prompt(home, user_model.show(home)["containers"], moments.load(home).moments, None)
    unwritten = text.split("RIGHT GUESSES THAT WENT BY NO LINE")[1].split("THE MOMENTS")[0]
    assert nothing in unwritten and r not in unwritten and old not in unwritten


def test_an_older_prediction_went_by_what_its_reason_names(home, line):  # noqa: F811
    (a, b, c) = (missed(home, start=n, because=because, **{"from": None})[0] for n, because in (
        (40, f"{line} notes that you glue, and um-ffff too."), (50, "um-ffff says so."), (60, "You glue.")))
    assert {r["moment"]: foresight.went_by(r) for r in foresight.rows(home)} == {a: [line], b: None, c: None}
    told = {g["moment"]: g for g in page.data(home)["foresight"]["all"]}
    assert [(told[i]["from_known"], told[i]["from_inferred"]) for i in (a, b)] == [(False, True), (False, False)]
    assert told[a]["because"] == '"You glue what is quick to glue" notes that you glue, and a conclusion too.'
    assert [p["moment"] for p in lines(home)[line]["predictions"]["missed"]] == [a]


def test_the_agents_read_no_outcome_and_a_talk_about_the_case_does(home, monkeypatch, line):  # noqa: F811
    (i,) = missed(home)
    was = view.for_agents(home)
    model(monkeypatch, ruling(ruled(i)))
    misses.look(home)
    assert view.for_agents(home) == was
    behind, _ids, _full = discuss._behind(home, {"kind": "guess", "ref": i}, {})
    assert STAYS in behind


def test_naming_a_prediction_later_keeps_its_outcome(home, monkeypatch, line):  # noqa: F811
    (i,) = missed(home, topic=None)
    model(monkeypatch, ruling(ruled(i)), {"predictions": [{"id": i, "topic": "a cracked spine"}]})
    (was,) = foresight.rows(home)
    misses.look(home)
    assert fit.refresh(home)["sorted"] == 1
    (now,) = foresight.rows(home)
    assert now.pop("outcome")["text"] == STAYS and now == {**was, "topic": "a cracked spine", "sorted": True}


def test_one_run_by_hand_looks_names_and_retells(home, monkeypatch, line):  # noqa: F811
    told = {"situation": "You had a cracked spine.", "did": "You sewed it."}
    (i,) = missed(home, topic=None, went_by=[line], situation="They had a cracked spine.", did="They sewed it.")
    (was,) = foresight.rows(home)
    model(monkeypatch, ruling(ruled(i)), {"predictions": [{"id": i, "topic": "a cracked spine", **told}]},
          {"predictions": [{"id": i, "topic": "a cracked spine", **told}]})
    done = job.refresh_words(home)
    assert (done["looked"]["looked_at"], done["looked"]["left"], done["sorted"], done["retold"], done["problem"]) == (1, 0, 1, 1, None)
    (now,) = foresight.rows(home)
    assert now.pop("outcome")["text"] == STAYS
    assert {k: v for k, v in now.items() if k in was and k != "topic"} == {k: v for k, v in was.items() if k != "topic"}
    assert (now["topic"], now["told"]) == ("a cracked spine", told)


def test_the_session_is_told_what_the_person_calls_a_line_and_a_principle(home, monkeypatch, line):  # noqa: F811
    """Its own words for them had reached the page: "a line now says ..." (S-281)."""
    missed(home, went_by=[line])
    doctrines, plain = [], misses.answer
    monkeypatch.setattr(misses, "answer", lambda home, **k: doctrines.append(k["doctrine"]) or plain(home, **k))
    prompts = model(monkeypatch, ruling(ruled(foresight.rows(home)[0]["moment"])))
    misses.look(home)
    asked = " ".join(prompts[0].split('"misses" has one outcome')[1].split())
    texts, _, words = asked.partition('This goes for every "why", the questions, and every title, reason and limit.')
    assert texts and 'In all of these a line of the model is "a conclusion", never "a line", and a principle is "a perspective"' in words
    assert "Name self-learn when you say what was guessed, believed or learned" in words
    told = " ".join(doctrines[0].split())
    assert "has learned this since, and what the conclusion says now" in told and "what the line says now" not in told


def test_a_damaged_question_stops_no_night_and_stays_in_the_file(home, monkeypatch, line):  # noqa: F811
    damaged = ["a string", None, 3, {"id": "ask-00000000"}]
    doc = view.portrait(home)
    view.portrait_path(home).write_text(json.dumps({**doc, "unsure": [*damaged[:2], {"text": "Does it hold for toys?"}, *damaged[2:]]}))
    page.answer(home, line, verdict="right")
    (i,) = missed(home, went_by=[line])
    question = {"text": "Is that so for hinges?", "beliefs": [line], "moments": [i]}
    prompts = model(monkeypatch, ruling(ruled(i, "asked", WHY, question=question)))
    done = misses.look(home)
    assert (done["looked_at"], done["problem"], shown(home, i)["kind"]) == (1, None, "asked") and len(prompts) == 1
    assert [u for u in view.portrait(home)["unsure"] if u in damaged] == damaged

    model(monkeypatch, rethink(unsure=[{"text": "And maps?"}]))  # the night's rethink puts its own questions in place of its old ones
    distil.distil(home)
    after = view.portrait(home)["unsure"]
    assert [u for u in after if u in damaged] == damaged
    assert [u["text"] for u in view.questions({"unsure": after})] == ["Is that so for hinges?", "And maps?"]
    new = page.answer(home, line, words="Glue holds.")["entry"]
    assert [u for u in view.portrait(home)["unsure"] if u in damaged] == damaged
    page.restore(home, line, undo_reword=new)  # which asks again what the new wording had closed
    after = view.portrait(home)["unsure"]
    assert [u for u in after if u in damaged] == damaged
    assert sorted(u["text"] for u in view.questions({"unsure": after})) == ["And maps?", "Is that so for hinges?"]


def test_a_miss_records_the_implicit_order_before_and_after_changes(home, monkeypatch):
    ids = seed(home)
    a, b = user_model.revise(home, lambda c: [
        user_model.fresh_entry(c, "F", title=t, because="b", moments=ids, judged=ids, **ACTS)["id"]
        for t in ("You sew", "You glue")], by="distiller", message="seed")
    assert not view.portrait_path(home).exists()
    (i,) = missed(home, went_by=[b])
    model(monkeypatch, ruling(ruled(i, "changed", WHY, changes=[
        {**NEW, "do": "principle", "moments": ids}, {"do": "drop", "id": a, "why": "You never sew."}])))
    misses.look(home)
    second, new = page.data(home)["principles"]
    assert second["id"] == b and new["title"] == NEW["title"]
    assert json.loads(view.portrait_path(home).read_text())["order"] == [a, b, new["id"]]
