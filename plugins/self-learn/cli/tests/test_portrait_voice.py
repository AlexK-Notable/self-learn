"""Speaking to the person, not about them (S-264).

What would hurt: a rewrite that changes a fact, a line of the person's own
reworded by a job, the agents' text getting worse, the record rewritten instead
of added to, or a stubborn text costing a call every night."""

from __future__ import annotations

import json
import re

import pytest

from self_learn import statements, user_model
from self_learn.portrait import discuss, fit, foresight, job, moments, page, reader, view, voice
from test_portrait import ACTS, S1, home, model, seed, typed, write  # noqa: F401  (home is a fixture)
from test_portrait_fit import add, answers, held, todo

THEIRS = "They shut the machine down themselves at 9 and asked the agent for 2 tests."
YOURS = "You shut the machine down yourself at 9 and asked the agent for 2 tests."


def told(*pairs):
    return {"moments": [{"id": i, "told": text} for i, text in pairs]}


def situations(home):  # noqa: F811
    return {m["id"]: m["situation"] for g in page.data(home)["groups"] for b in g["items"] for m in b["acted_on"]["moments"]}


# ------------------------------------------------------------ what was going on


@pytest.mark.parametrize("said, kept", [(YOURS, YOURS), ("They shut it down.", None), (None, None), ("sent ghp_" + "a1B2" * 9, None)])
def test_a_new_moment_is_told_both_ways_or_kept_without(home, monkeypatch, said, kept):  # noqa: F811
    write(home, S1, typed("no, rebind it", "2026-01-01T10:00:00.000Z", "u1"))
    model(monkeypatch, {"moments": [{"turn": "T1", "quote": "no, rebind it", "situation": THEIRS, "told": said,
                                     "shows": "Would rather rebind.", "mood": "plain", "call": None}]})
    assert reader.read(home)["moments"] == 1
    (m,) = moments.load(home).moments.values()
    assert m["situation"] == THEIRS and m["told"] == kept


def test_stored_moments_are_told_to_them_and_the_agents_read_what_they_did(home, monkeypatch):  # noqa: F811
    ids = seed(home, 2, situation=THEIRS)
    plain = seed(home, 1, start=5)
    add(home, *ids, *plain, judged=[*ids, *plain], **ACTS)
    before, agents = moments.path(home).read_text(), view.for_agents(home)
    assert situations(home)[ids[0]] == THEIRS  # until it is told, what there is
    prompts = model(monkeypatch, told((ids[0], YOURS), (ids[1], "They did it.")), told((ids[1], YOURS)))
    done = job.refresh_words(home)
    assert (done["told"], done["calls"], todo(done)) == (2, 2, {})
    assert ids[0] not in prompts[1] and 'says "they"' in prompts[1] and plain[0] not in prompts[0]
    assert situations(home) == {**dict.fromkeys(ids, YOURS), plain[0]: "A spine had cracked."}
    assert moments.path(home).read_text().startswith(before)  # added to, never rewritten
    known = moments.load(home).moments
    assert len(known) == 3 and known[ids[0]]["situation"] == THEIRS and known[ids[0]]["quote"] == "bind it properly 1"
    assert view.for_agents(home) == agents
    assert "Told what was going on in 2 moments to you" in done["message"]


def test_an_older_telling_that_breaks_the_rules_is_done_again(home, monkeypatch):  # noqa: F811
    ids = seed(home, 1, situation=THEIRS, told="You shut them down at 9 and asked for 2 tests.")
    add(home, *ids, judged=ids, **ACTS)
    assert situations(home) == {ids[0]: THEIRS}
    model(monkeypatch, told((ids[0], YOURS)))
    assert job.refresh_words(home)["told"] == 1 and situations(home) == {ids[0]: YOURS}


@pytest.mark.parametrize("old, new", [
    (THEIRS, YOURS),
    ("Steps were held for their approval, and they were away.", "Steps were held for your approval, and you were away."),
    ("The user has two printers, and wants them idle.", "You have two printers, and want the printers idle."),
    ("Offered five styles, they said the page's words, such as \"You did.\", made no sense to them.",
     "Offered five styles, you said the page's words, such as \"You did.\", made no sense to you."),
    ("They were stepping away while the build ran, and lined up fixes for when it finished.",
     "You were stepping away while the build ran, and lined up fixes for when the build finished."),
])
def test_a_faithful_rewrite_is_accepted(old, new):
    assert voice.told({"told": new}, old) == (new, [])


@pytest.mark.parametrize("new, fault", [
    (YOURS.replace("yourself", "themselves"), 'says "they"'), (YOURS.replace("9", "10"), "changes the numbers"),
    (YOURS.replace("the agent", "the user"), 'says "they"'),
    ("You shut at 9 with 2.", "says more, or less"), (YOURS + " Later you regretted losing several hours of careful printing work.", "says more, or less"),
    (YOURS + " And so on." * 12, "longer or shorter"), (YOURS + " mo-00000001", "names an id"),
    (YOURS + " ghp_" + "a1B2" * 9, "looks like a secret"), ("", "is needed")])
def test_a_rewrite_that_changes_more_goes_back(new, fault):
    assert any(fault in w for w in voice.told({"told": new}, THEIRS)[1])


def test_quoted_words_stay_as_they_were():
    old = 'They read "ask them first" on the page.'
    assert voice.told({"told": 'You read "ask them first" on the page.'}, old)[1] == []
    assert "quoted words" in voice.told({"told": 'You read "ask you first" on the page.'}, old)[1][0]


# --------------------------------------------------------------- an older line

OLD = {"title": "Wants a book rebound, not glued", "because": "They lost 2 books to glue.", "limits": "Except when they are toys."}
NEW = {"title": "You want a book rebound, not glued", "because": "You lost 2 books to glue.", "limits": "Except when the books are toys."}


def old_line(home, ids, **extra):  # noqa: F811
    entry = add(home, *ids, judged=ids, **ACTS)

    def back(containers):
        containers["D"][-1].update(OLD, **extra)

    user_model.revise(home, back, by="distiller", message="seed")
    return entry


def test_an_older_line_is_reworded_in_place(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    entry = old_line(home, ids)
    saying = add(home, *ids, judged=ids, title="Books belong on shelves", **ACTS)
    fine = add(home, *ids, judged=ids, title="You mind what leaves your shelves: books that carry their labels", **ACTS)
    before = held(home)
    prompts = model(monkeypatch, answers({"id": entry, **NEW}, {"id": saying, "as_is": True}, {"id": fine, "as_is": True}))
    done = job.refresh_words(home)
    assert (done["read"], done["reworded"], todo(done)) == (3, 1, {})
    assert held(home) == {entry: {**before[entry], **NEW, "addressed": True}, saying: {**before[saying], "addressed": True},
                          fine: {**before[fine], "addressed": True}}
    assert job.refresh_words(home)["calls"] == 0 and len(prompts) == 1


@pytest.mark.parametrize("reply, fault", [
    ({**NEW, "title": "Rebinds books, never glues"}, 'title must say "you"'), ({**NEW, "title": NEW["title"] + "," * 140}, "160"),
    ({**NEW, "because": OLD["because"]}, 'because says "they"'), ({**NEW, "because": "You lost 3 books to glue."}, "changes the numbers"),
    ({**NEW, "limits": None}, "limits is needed"), ({**NEW, "because": "You ruled 2 books lost to glue."}, "never used")])
def test_a_rewording_that_will_not_do_goes_back_and_leaves_the_line(home, monkeypatch, reply, fault):  # noqa: F811
    entry = old_line(home, seed(home))
    prompts = model(monkeypatch, answers({"id": entry, **reply}), answers({"id": entry, **reply}))
    done = job.refresh_words(home)
    assert fault in prompts[1].partition("COULD NOT ALL BE USED")[2].partition("self-learn keeps a model")[0]
    assert {k: held(home, entry)[k] for k in OLD} == OLD
    assert todo(done) == {"lines": 1} and "could not be used for 1 conclusion" in done["problem"]


def test_a_line_of_their_own_is_never_reworded(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    old_line(home, ids, confirmed_at="2026-01-09")
    page.tell(home, "they should ask first")
    statement = statements.list_statements(home)[-1]["id"]
    user_model.add_entry(home, container="A", title="Wants them asked", because="They said so", source="own-words",
                         by="steward", ref=statement, recorded_by="steward")  # their words, written down by an agent
    before = {i: (e["title"], e["because"]) for i, e in held(home).items()}
    phrases = [{"id": i, **ACTS} for i, e in held(home).items() if not e.get("acted_on")]
    model(monkeypatch, answers(*phrases))
    assert todo(job.refresh_words(home)) == {}
    assert {i: (e["title"], e["because"]) for i, e in held(home).items()} == before


def test_what_they_do_to_a_line_meanwhile_comes_first(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    entry = old_line(home, ids)

    def busy(_home, **_kw):
        page.answer(home, entry, verdict="right")
        return json.dumps(answers({"id": entry, **NEW}))

    monkeypatch.setattr(fit, "answer", busy)
    assert job.refresh_words(home)["reworded"] == 0 and held(home, entry)["title"] == OLD["title"]


def test_a_line_in_their_open_draft_waits(home, monkeypatch):  # noqa: F811
    entry = old_line(home, seed(home))
    disc = discuss.start(home, "entry", entry)["discussion"]
    model(monkeypatch, f"Yes.\n{discuss.MARK}\n" + json.dumps({"summary": "s", "drop": [{"id": entry, "why": "no"}]}))
    discuss.say(home, disc, "not me")
    assert job.refresh_words(home)["calls"] == 0 and held(home, entry)["title"] == OLD["title"]


# --------------------------------------------------------------- a prediction


def test_older_predictions_are_sorted_from_what_they_hold(home, monkeypatch):  # noqa: F811
    ids = seed(home, 3)
    base = {"situation": "Glue or sew?", "guessed": "Glue", "did": "Sewed.", "why": "You wanted more.", "because": "b"}
    moments.append(home, foresight.path(home), [
        {"at": f"2026-01-0{n}T10:00:00Z", "moment": i, "verdict": v, **base}
        for n, (i, v) in enumerate(zip(ids, ("different", "same", "partly")), 1)], subject="seed")
    before = foresight.path(home).read_text()
    assert page.data(home)["foresight"]["missed"] == {"more": 0, "less": 0, "other": 0, "unsorted": 2}
    prompts = model(monkeypatch, {"predictions": [
        {"id": ids[0], "missed": "more", "topic": "a cracked spine"}, {"id": ids[1], "missed": "less", "topic": "a loose page."},
        {"id": ids[2], "missed": "a lot", "topic": "glue"}]}, {"predictions": [{"id": ids[2], "missed": "other", "topic": "glue"}]})
    done = job.refresh_words(home)
    assert (done["sorted"], done["calls"], todo(done)) == (3, 2, {}) and "Glue or sew?" in prompts[0]
    found = page.data(home)["foresight"]
    assert found["total"] == 3 and found["missed"] == {"more": 1, "less": 0, "other": 1, "unsorted": 0}
    assert [(g["topic"], g["missed"], g["from"]) for g in found["all"]] == [
        ("glue", "other", None), ("a loose page", None, None), ("a cracked spine", "more", None)]
    assert foresight.path(home).read_text().startswith(before) and len(foresight.rows(home)) == 3
    assert all(r["why"] == "You wanted more." for r in foresight.rows(home))


# --------------------------------------------------------------------- the run


def day(spec_prompt):
    return re.findall(r"^(mo-\w+|um-\w+)  ", spec_prompt, re.M)


def test_a_night_does_the_oldest_first_in_four_calls_of_any_kind(home, monkeypatch):  # noqa: F811
    old, new = seed(home, 1, start=1, situation=THEIRS), seed(home, 1, start=20, situation=THEIRS)
    entry = old_line(home, seed(home, 1, start=9), held_since="2026-01-09")
    guess = seed(home, 1, start=12)
    moments.append(home, foresight.path(home), [{"at": "2026-01-12T10:00:00Z", "moment": guess[0], "verdict": "same"}], subject="seed")
    unphrased = add(home, *seed(home, 1, start=15), title="You sew", held_since="2026-01-15")
    monkeypatch.setattr(fit, "REWRITE_CHARS", 1)
    monkeypatch.setattr(job, "worth_distilling", lambda *_a: False)
    prompts = model(monkeypatch, told((old[0], YOURS)), answers({"id": entry, **NEW}),
                    {"predictions": [{"id": guess[0], "topic": "glue"}]}, answers({"id": unphrased, **ACTS}), told((new[0], YOURS)))
    first = job.run(home, now=1e9)
    assert [day(p)[0] for p in prompts] == [old[0], entry, guess[0], unphrased] and prompts.judged == []
    assert first["status"] == "ok" and todo(first["words"]) == {"moments": 1, "situations": 1}
    assert todo(job.run(home, now=2e9)["words"]) == {} and (len(prompts), len(prompts.judged)) == (5, 1)


def test_an_older_need_goes_first_whatever_the_file_says(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    late, early = (old_line(home, ids, held_since=f"2026-01-0{n}") for n in (8, 2))
    monkeypatch.setattr(fit, "BATCH_CHARS", 1)
    prompts = model(monkeypatch, *[answers({"id": i, **NEW}) for i in (early, late)])
    assert todo(job.refresh_words(home)) == {} and [day(p)[0] for p in prompts] == [early, late]


def test_a_stubborn_text_is_given_up_on_after_three_nights_but_not_by_hand(home, monkeypatch):  # noqa: F811
    (bad,) = seed(home, 1, situation=THEIRS)
    monkeypatch.setattr(job, "worth_distilling", lambda *_a: False)
    prompts = model(monkeypatch, *[told((bad, "They did."))] * 6)
    nights = [job.run(home, now=n * 1e9) for n in range(1, 6)]
    assert [n["status"] for n in nights] == ["failed"] * 3 + ["ok"] * 2 and len(prompts) == 6
    assert nights[-1]["words"]["given_up"] == 1 and todo(nights[-1]["words"]) == {}
    (other,) = seed(home, 1, start=3, situation=THEIRS)
    model(monkeypatch, told((other, YOURS)))
    assert job.run(home, now=6e9)["words"]["told"] == 1  # the rest goes on without it
    model(monkeypatch, told((bad, YOURS)))
    assert job.refresh_words(home)["told"] == 1 and moments.load(home).moments[bad]["told"] == YOURS
    assert json.loads((page.cache_dir(home) / "word-tries.json").read_text()) == {}


def test_a_distil_leaves_the_rewrites_to_the_night(home, monkeypatch):  # noqa: F811
    ids = seed(home, situation=THEIRS)
    entry = old_line(home, ids)
    assert fit.refresh(home, only={entry})["calls"] == 0  # no reply is given: a call would fail
