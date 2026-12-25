"""Speaking to the person, not about them (S-264).

What would hurt: a rewrite that changes a fact, a line of the person's own
reworded by a job, the agents' text getting worse, the record rewritten instead
of added to, or a stubborn text costing a call every night."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta

import pytest

from self_learn import gitops, scan, statements, user_model
from self_learn.portrait import call, discuss, distil, fit, foresight, job, moments, page, reader, view, voice
from test_portrait import ACTS, S1, home, model, seed, typed, write  # noqa: F401  (home is a fixture)
from test_portrait_fit import add, answers, held, todo

THEIRS = "They shut the machine down themselves at 9 and asked the agent for 2 tests."
YOURS = "You shut the machine down yourself at 9 and asked the agent for 2 tests."


def told(*pairs):
    return {"moments": [{"id": i, "told": text} for i, text in pairs]}


def situations(home):  # noqa: F811
    return {m["id"]: m["situation"] for g in page.data(home)["groups"] for b in g["items"] for m in b["acted_on"]["moments"]}


# ------------------------------------------------------------ what was going on


@pytest.mark.parametrize("said, kept", [(YOURS, YOURS), ("They shut it down.", None), (None, None)])
def test_a_new_moment_is_told_both_ways_or_kept_without(home, monkeypatch, said, kept):  # noqa: F811
    write(home, S1, typed("no, rebind it", "2026-01-01T10:00:00.000Z", "u1"))
    model(monkeypatch, {"moments": [{"turn": "T1", "quote": "no, rebind it", "situation": THEIRS, "told": said,
                                     "shows": "Would rather rebind.", "mood": "plain", "call": None}]})
    assert reader.read(home)["moments"] == 1
    (m,) = moments.load(home).moments.values()
    assert m["situation"] == THEIRS and m["told"] == kept


TOKEN = "ghp_" + "a1B2" * 9


def test_a_telling_that_leaks_is_dropped_and_its_moment_is_not(home, monkeypatch):  # noqa: F811
    monkeypatch.setattr(voice, "drift", lambda *_a: None)  # nothing else is wrong with it
    write(home, S1, typed("no, rebind it", "2026-01-01T10:00:00.000Z", "u1"))
    model(monkeypatch, {"moments": [{"turn": "T1", "quote": "no, rebind it", "situation": THEIRS, "told": f"{YOURS} {TOKEN}",
                                     "shows": "Would rather rebind.", "mood": "plain", "call": None}]})
    assert reader.read(home)["moments"] == 1
    (m,) = moments.load(home).moments.values()
    assert m["told"] is None and m["situation"] == THEIRS


def test_stored_moments_are_told_to_them_and_the_agents_read_what_they_did(home, monkeypatch):  # noqa: F811
    ids = seed(home, 2, situation=THEIRS, mood="tired", picked="Sew (asked: how?)", call={"before": "Glue or sew?", "did": "Sewed."})
    plain = seed(home, 1, start=5)
    add(home, *ids, *plain, judged=[*ids, *plain], **ACTS)
    before, agents, was = moments.path(home).read_text(), view.for_agents(home), moments.load(home)
    assert situations(home)[ids[0]] == THEIRS  # until it is told, what there is
    prompts = model(monkeypatch, told((ids[0], YOURS), (ids[1], "They did it.")), told((ids[1], YOURS)))
    done = job.refresh_words(home)
    assert (done["told"], done["calls"], todo(done)) == (2, 2, {})
    assert ids[0] not in prompts[1] and 'says "they"' in prompts[1]
    assert plain[0] not in prompts[0]
    assert situations(home) == {**dict.fromkeys(ids, YOURS), plain[0]: "A spine had cracked."}
    assert moments.path(home).read_text().startswith(before)  # added to, never rewritten
    now = moments.load(home)
    assert now._replace(moments={}) == was._replace(moments={})  # how far the reading got, and all it counts
    assert now.moments == {i: {**m, **({"told": YOURS} if i in ids else {})} for i, m in was.moments.items()}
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
    ("The user has two printers, and wanted them idle.", "You have two printers, and wanted the printers idle."),
    ("Offered five styles, they said the page's words, such as \"You did.\", made no sense to them.",
     "Offered five styles, you said the page's words, such as \"You did.\", made no sense to you."),
    ("They were stepping away while the build ran, and lined up fixes for when it finished.",
     "You were stepping away while the build ran, and lined up fixes for when the build finished."),
])
def test_a_faithful_rewrite_is_accepted(old, new):
    assert voice.told({"told": new}, old) == (new, [])


@pytest.mark.parametrize("new, fault", [
    (YOURS.replace("yourself", "they"), 'says "they"'), (YOURS.replace("9", "10"), "changes the words"),
    (YOURS.replace("the agent", "the user"), 'says "they"'),
    ("You shut down the machine at 9 and asked the agent for 2 tests.", "changes the words"),
    ("You shut at 9 with 2.", "changes the words"), (YOURS + " Later you regretted losing several hours of careful printing work.", "changes the words"),
    (YOURS + " And so on.", "adding to the end"), (YOURS + " mo-00000001", "names an id"),
    (YOURS + " ghp_" + "a1B2" * 9, "looks like a secret"), ("", "is needed")])
def test_a_rewrite_that_changes_more_goes_back(new, fault):
    assert any(fault in w for w in voice.told({"told": new}, THEIRS)[1])


@pytest.mark.parametrize("old, new", [
    ("They asked the agent not to deploy.", "You asked it to deploy."),
    ("They asked the agent not to deploy.", "You asked the agent to deploy."),
    ("They asked the agent not to deploy.", "You asked it not to deploy."),
    ("They asked the agent to deploy.", "You asked the agent not to deploy."),
    ("They didn't want it.", "You did want it."), ("Does not want automatic updates", "You want automatic updates"),
    ("They only merge after the tests.", "You merge after the tests."), ("They left.", "."), ("They left.", "You."),
    ("They merged before the tests ran.", "You merged after the tests ran."),
    ("They cut 10 to 2.", "You cut 2 to 10."), ("They kept two of the files.", "You kept three of the files."),
    ("They asked the agent to wait.", "The agent asked you to wait."), ("They stopped it.", "It stopped you."),
    ("They refused the merge that the agent had asked for after the tests.", "You approved the merge that the agent had asked for after the tests."),
    ("They told self-learn to wait.", "You told the agent to wait."), ("They stopped at 9.", "You were stopped at 9."),
    ("They tried and stopped.", "You tried and you were stopped."),
    ("They cut the books.", "You cut the book."), ("They asked them for it.", "You asked the plumber for it.")])
def test_a_rewrite_never_says_the_opposite_or_something_else(old, new):
    assert voice.told({"told": new}, old)[1]


@pytest.mark.parametrize("old, new", [
    ("They don't want it, and doesn't matter why.", "You do not want it, and don't matter why."),
    ("Does not want automatic updates", "You do not want automatic updates"),
    ("Is careful with glue", "You are careful with glue"),
    ("They've asked the agents, but they hadn't finished.", "You have asked the agents, but the agents had not finished."),
    ("Asked how it went, they said the owner's printer was idle.", "Asked how it went, you said your printer was idle."),
    ("Wants what is at stake, never the user's fault", "You want what is at stake, never your fault")])
def test_a_rewrite_may_change_who_it_speaks_to_and_the_verb_with_it(old, new):
    assert voice.told({"told": new}, old) == (new, [])


def verdicts(old, new):
    """Whether each way in lets *new* through as a rewrite of *old*."""
    line = {"title": "You bind books", "because": old, "limits": None}
    return {not voice.told({"told": new}, old)[1], not voice.retold({"because": new}, {"because": old})[1],
            voice.told_at_once({"because": old}, {"because": new}) == {"because": new}, not voice.reworded({**line, "because": new}, line)[1]}


@pytest.mark.parametrize("old, new, fine", [  # the twelve probes of the review
    # 1 and 2: only the model can tell whom "themselves" means, so it may keep the word or write "yourself"; code trusts either.
    ("They could either let the agents drive or drive themselves.", "You could either let the agents drive or drive themselves.", True),
    ("They could either let the agents drive or drive themselves.", "You could either let the agents drive or drive yourself.", True),
    ("They wanted the agents to know they'd do it themselves.", "You wanted the agents to know you'd do it themselves.", True),
    ("They wanted the agents to know they'd do it themselves.", "You wanted the agents to know you'd do it yourself.", True),
    # 3 and 4 are the same case: nothing in the word itself tells them from 1 and 2, so the same rule accepts them too.
    ("They said the agents could rest while they drove themselves.", "You said the agents could rest while you drove themselves.", True),
    ("They asked the agents to wait and signed in themselves.", "You asked the agents to wait and signed in themselves.", True),
    ("They said the agents could rest while they drove themselves.", "You said the agents could rest while you drove yourself.", True),
    ("They asked the agents to wait and signed in themselves.", "You asked the agents to wait and signed in yourself.", True),
    ("They asked whether agents could see their files.", "You asked whether agents could see their files.", False),
    ("They asked whether the agents could help them.", "You asked whether the agents could help them.", False),
    ("They asked whether agents could see what they wrote.", "You asked whether agents could see what they wrote.", False),
    ("They let agents change passwords themselves.", "You let agents change passwords themselves.", True),
    ("They wanted the agents to keep backups themselves.", "You wanted the agents to keep backup themselves.", False),
    ("They won't delete the file. They let agents read it.", "You won't delete the file. You let agents read the file and delete it.", False),
    ("They labeled the user model [logs].", "You labeled the user model [log].", False),
    ("They asked whether agents could update the user model themselves.", "You asked whether agents could update the user model themselves.", True)])
def test_what_the_review_tried(old, new, fine):
    assert verdicts(old, new) == {fine}
    if fine:
        m = {"situation": old, "told": new}
        assert voice.situation(m) == new and not voice.untold(m)
        guess = {"because": old, "told": {"because": new}}
        assert voice.guess_part(guess, "because") == new and voice.unretold(guess) == []


@pytest.mark.parametrize("old, new", [  # each let a word in that nobody said
    ("The agent checked the jars and deleted them. They left.", "The agent checked the jars and you deleted the jars. You left."),
    ("They kept notes and logs.", "You kept notes and you log."),
    ("They won't delete the file. They let agents read it.", "You won't delete the file. You let agents read the file delete it."),
    ("The user logs were deleted.", "You log were deleted."),
    ("The agent stopped, checked it and left. They left.", "The agent stopped, you checked it and left. You left."),
    ("The agent left. Deleted the jars. They left.", "The agent left. You deleted the jars. You left."),
    ("The agent waited when asked. They left.", "The agent waited when you asked. You left."), ("The agent had a plan: delete it. They left.", "The agent had a plan: you delete it. You left."),
    ("The agent used own keys. They left.", "The agent used your own keys. You left."), ("The user trusts were checked.", "You trust were checked."), ("Logs were deleted. They left.", "You log were deleted. You left."),
    ("The agent deleted the jars. They left.", "You the agent deleted the jars. You left."), ("Agents left. They left.", "You agents left. You left."),
    ("Asked, the agent left. They left.", "You asked, the agent left. You left."),
    ("They gave it logs.", "You gave the agents log."), ("They sent the file and the jar. The agent opened it.", "You sent the file and the jar. The agent opened the file jar."),
    ("They told the research agents that they had keys.", "You told the research agents that the research agents had keys."),
    # The same with a "themselves" that stays: it lets no other word in.
    ("The agent sorted the jars and moved the labels themselves. They left.", "The agent sorted the jars and you moved the labels themselves. You left."),
    ("They won't delete the file. They let agents read it themselves.", "You won't delete the file. You let agents read the file delete it themselves."),
    ("They won't delete the file. They let agents read it themselves.", "You won't delete the file. You let agents read delete file themselves."),
    ("They wanted the agents to keep notes and logs themselves.", "You wanted the agents to keep notes and you log themselves.")])
def test_no_word_is_added_and_nobody_gets_the_act_of_another(old, new):
    assert verdicts(old, new) == {False}


@pytest.mark.parametrize("old, new", [
    ("They fixed it themselves.", "You fixed it themself."), ("They fixed it themselves.", "You fixed it the agents."),
    ("They fixed it themselves.", "You fixed it."), ("They fixed it themselves.", "You fixed it themselves [the agents]."),
    ("They fixed it themselves.", "You fixed it yourselves."), ("They fixed it.", "You fixed it themselves."), ("They fixed it.", "You fixed it yourself."),
    ("They asked the agents.", "You asked themselves."), ("They fixed it themselves with glue.", "You fixed it with glue themselves."),
    ("They changed the user model.", "You changed the owner model."), ("They changed the user model.", "You changed the user models."),
    ("They changed the user model.", "You changed your model."), ("They changed the user model.", "You changed you model."),
    ("They changed the user model.", "You changed user model."), ("They read the user scope.", "You read the user-scope."),
    ("They read the user guide.", "You read the user guide."), ("They saw the user-requested part.", "You saw the user-requested part."),
    ("They copied the user settings.", "You copied the owner settings."), ("They kept notes and logs.", "You kept notes and log."),
    ("They keep the jars.", "You keep the jar."), ("They bind books.", "You bind book."), ("They want jars.", "You wants jars."), ("The user put jars away.", "You puts jars away."),
    ("The user let the jars go.", "You lets the jars go."), ("They saw that the clerk keeps jars.", "You saw that the clerk keep jars."),
    ("They wanted it gone, see case-0000000a.", "You wanted case-0000000a gone, see case-0000000a."),
    ("They read note [A].", "You read note."), ("They read note [A].", "You read note []."), ("They read note [A].", "You read note [an]."),
    ("They read note [Old].", "You read note [old]."), ("They read note [it].", "You read note [the note]."),
    ("They read 'note [A]'.", "You read 'note'."), ("They read note [A] twice.", "You read [A] note twice."),
    ("They read the note.", "You read the note]."), ("They read the note.", "You read [the note]."),
    ("The old books and new jars fell, so someone had to sort them.", "The old books and new jars fell, so someone had to sort the books and jars."),
    ("They did not think it worked.", "You did not think the agent not worked."),
    ("They told a user to wait, and they left.", "You told a user to wait, and user left."),
    ("They wanted the note gone (case-0000000a).", "You wanted the note gone (case-0000000as)."),
    ("They wanted the note gone (case-0000000a).", "You wanted the note gone."),
    ("They wanted case-0000000a, not case-0000000b.", "You wanted case-0000000b, not case-0000000a.")])
def test_nothing_else_changes_beside_what_is_kept(old, new):
    assert verdicts(old, new) == {False}


@pytest.mark.parametrize("old, new", [
    ("They changed the user model.", "You changed the user model."), ("They wanted the user-scope note.", "You wanted the user-scope note."),
    ("They asked for user scope.", "You asked for user scope."), ("They read the user scope.", "You read the user scope."),
    ("The user wants jars.", "You want jars."), ("They think it works.", "You think the agents work."), ("They say they work.", "You say the agent works."),
    ("They had a guide for every agent the user works with.", "You had a guide for every agent you work with."), ("Wants their jars.", "You want your jars."),
    ("They told the agents that they had keys.", "You told the agents that the agents had keys."),
    ("They read note [A] in 'box [the red]'.", "You read note [A] in 'box [the red]'.")])
def test_the_names_of_things_and_a_verb_beside_a_changed_subject(old, new):
    assert verdicts(old, new) == {True}


@pytest.mark.parametrize("old, new", [  # the shapes of the eight texts that were refused on every run, in other words
    ("The agent offered two ways of letting scripts rename themselves, way A and the bolder way B.",
     "The agent offered two ways of letting scripts rename themselves, way A and the bolder way B."),
    ("The agent asked whether the shop's two helpers, the binder and the gluer, could write labels themselves. Only the person could until then.",
     "The agent asked whether the shop's two helpers, the binder and the gluer, could write labels themselves. Only you could until then."),
    ("They had asked whether helpers must fetch a jar or box themselves after a sale.",
     "You had asked whether helpers must fetch a jar or box themselves after a sale."),
    ("They were painting the sign, and wanted the clerks to see themselves as hosts.",
     "You were painting the sign, and wanted the clerks to see themselves as hosts."),
    ("The agent asked for their shelf whether sorting could change the labels themselves. It had just begun.",
     "The agent asked for your shelf whether sorting could change the labels themselves. It had just begun."),
    ("They think helpers should do whatever work they can do themselves.", "You think helpers should do whatever work helpers can do themselves."),
    ("On Monday the user said sales do not concern them; the clerk closed the user-scope note.",
     "On Monday you said sales do not concern you; the clerk closed the user-scope note."),
    ("They took the advice: draw up the user model for every helper the user works with, so they stop repeating themselves.",
     "You took the advice: draw up the user model for every helper you work with, so you stop repeating yourself.")])
def test_the_eight_that_were_stuck_pass(old, new):
    assert verdicts(old, new) == {True}


@pytest.mark.parametrize("old, new, fine", [  # the review's last two, each with the retelling that is right
    ("The user model recommended a delay. The user approved the release.", "The user model recommended a delay. The user model approved the release.", False),
    ("The user model recommended a delay. The user approved the release.", "The user model recommended a delay. You approved the release.", True),
    ("The user said the agents themselves signed the form.", "You, said the agents themselves, signed the form.", False),
    ("The user said the agents themselves signed the form.", "You (said the agents themselves) signed the form.", False),
    ("The user said the agents themselves signed the form.", "You - said the agents themselves - signed the form.", False),
    ("The user said the agents themselves signed the form.", "You \u2013 said the agents themselves \u2013 signed the form.", False),
    ("The user said the agents themselves signed the form.", "You\u2014said the agents themselves\u2014signed the form.", False),
    ("The user said the agents themselves signed the form.", "You: said the agents themselves signed the form.", False),
    ("The user said the agents themselves signed the form.", "You said the agents themselves; signed the form.", False),
    ("The user said the agents themselves signed the form.", "You said the agents themselves signed the form.", True),
    ("The user said (twice) the agents themselves signed - in ink: the form; it held.",
     "You said (twice) the agents themselves signed \u2014 in ink: the form; it held.", True)])
def test_the_user_is_only_you_and_marks_stay_beside_a_themselves(old, new, fine):
    assert verdicts(old, new) == {fine}


def test_an_id_that_stands_in_a_line_stays(home, monkeypatch):  # noqa: F811
    entry = add(home, *(ids := seed(home)), judged=ids, **ACTS)
    old = {"title": "Wants the note gone", "because": "The user dropped the user-scope note (case-0000000a).", "limits": None}
    new = {"title": "You want the note gone", "because": "You dropped the user-scope note (case-0000000a).", "limits": None}
    user_model.revise(home, lambda c: c["D"][-1].update(old), by="distiller", message="seed")
    model(monkeypatch, answers({"id": entry, **new}))
    done = job.refresh_words(home)
    assert (done["reworded"], done["refused"], todo(done)) == (1, [], {})
    assert {k: held(home, entry).get(k) for k in new} == new


@pytest.mark.parametrize("old, new", [
    ("They read the guide self-learn recommended. It guessed wrong.", "You read the guide self-learn recommended. It guessed wrong."),
    ("They read the guide it predicted.", "You read the guide it predicted.")])
def test_a_rewrite_never_calls_self_learn_it_whenever_it_is_made(old, new):
    fixed = new.replace("It guessed", "Self-learn guessed").replace("it predicted", "self-learn predicted")
    for text, fine in ((new, False), (fixed, True)):
        assert bool(voice.told_at_once({"because": old}, {"because": text})) is fine
        for wrong in (voice.told({"told": text}, old)[1], voice.retold({"because": text}, {"because": old})[1]):
            assert any('self-learn "it"' in w for w in wrong) is not fine


def test_quoted_words_stay_as_they_were():
    old = 'They read "ask them first" on the page.'
    assert voice.told({"told": 'You read "ask them first" on the page.'}, old)[1] == []
    assert "quoted words" in voice.told({"told": 'You read "ask you first" on the page.'}, old)[1][0]


def test_nothing_is_written_until_the_batch_is_right(home, monkeypatch):  # noqa: F811
    ids = seed(home, 2, situation=THEIRS)
    before = moments.path(home).read_text()
    twice = told((ids[0], YOURS), (ids[1], YOURS), (ids[1], "You did not."))
    seen = []

    def lost(_home, **kw):
        seen.append(moments.path(home).read_text() == before)
        if len(seen) == 1:
            return json.dumps(twice)
        raise call.CallFailed("no answer")

    with monkeypatch.context() as out:
        out.setattr(fit, "answer", lost)
        assert job.refresh_words(home)["told"] == 1  # the one that was right, once the other was set aside
    assert seen == [True, True]
    prompts = model(monkeypatch, told((ids[1], YOURS)))
    assert job.refresh_words(home)["told"] == 1 and ids[0] not in prompts[0]


def test_a_retry_that_cannot_be_asked_leaves_the_file_alone(home, monkeypatch):  # noqa: F811
    ids = seed(home, 2, situation=THEIRS)
    before = moments.path(home).read_text()
    model(monkeypatch, told((ids[0], YOURS)))
    assert fit.refresh(home, calls=1)["told"] == 0 and moments.path(home).read_text() == before
    prompts = model(monkeypatch, told((ids[1], YOURS)))
    assert job.refresh_words(home)["told"] == 2 and ids[0] not in prompts[0]  # the first was paid for


def test_a_corrected_answer_survives_an_interruption_too(home, monkeypatch):  # noqa: F811
    ids = seed(home, 2, situation=THEIRS)
    prompts = model(monkeypatch, told((ids[0], YOURS), (ids[1], "They did.")), told((ids[1], YOURS)))
    with monkeypatch.context() as out:
        def refuse(*_a, **_k):
            raise gitops.GitOpsError("the ledger is locked")

        out.setattr(moments, "append", refuse)
        with pytest.raises(gitops.GitOpsError):
            job.refresh_words(home)
    done = job.refresh_words(home)
    assert (done["told"], done["calls"], len(prompts)) == (2, 0, 2) and todo(done) == {}


def test_a_row_that_would_trip_the_scan_is_not_written(home, monkeypatch):  # noqa: F811
    old, new = "They checked the token.", "You checked the token=sample"
    monkeypatch.setattr(voice, "drift", lambda *_a: None)
    ids = [*seed(home, 1, situation=old), *seed(home, 1, start=5, situation=THEIRS)]
    before = moments.path(home).read_text()
    assert not scan.scan(new) and scan.scan(json.dumps({"told": new, "z": 1}))  # only the row gives it away
    prompts = model(monkeypatch, told((ids[0], new), (ids[1], YOURS)), told((ids[0], new)))
    done = job.refresh_words(home)
    assert done["told"] == 1 and "secret" in prompts[1].partition("COULD NOT")[2]
    assert "sample" not in moments.path(home).read_text().removeprefix(before)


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
    ({**NEW, "because": OLD["because"]}, 'because says "they"'), ({**NEW, "because": "You lost 3 books to glue."}, "changes the words"),
    ({**NEW, "limits": None}, "limits is needed"), ({**NEW, "because": "You ruled 2 books lost to glue."}, "never used")])
def test_a_rewording_that_will_not_do_goes_back_and_leaves_the_line(home, monkeypatch, reply, fault):  # noqa: F811
    entry = old_line(home, seed(home))
    prompts = model(monkeypatch, answers({"id": entry, **reply}), answers({"id": entry, **reply}))
    done = job.refresh_words(home)
    assert fault in prompts[1].partition("COULD NOT ALL BE USED")[2].partition("self-learn keeps a model")[0]
    assert {k: held(home, entry)[k] for k in OLD} == OLD
    assert todo(done) == {"lines": 1} and "could not be used for 1 conclusion" in done["problem"]


@pytest.mark.parametrize("settled", ["not-me", "words", "taken off"])
def test_a_rewording_never_brings_back_what_they_turned_down(home, monkeypatch, settled):  # noqa: F811
    ids = seed(home)
    if settled == "taken off":
        add(home, *ids[1:], judged=ids, title="you want a book rebound, not glued.", **ACTS)
    else:
        refused = add(home, *ids, title="you want a book rebound, not glued.", **ACTS)
        page.answer(home, refused, **({"verdict": "not-me"} if settled == "not-me" else {"words": "I glue books"}))
    entry = old_line(home, ids)
    before = held(home, entry)
    phrases = [{"id": i, **ACTS} for i, e in held(home).items() if e["status"] == "CURRENT" and not e.get("acted_on")]
    reply = answers({"id": entry, **NEW})
    prompts = model(monkeypatch, *([answers(*phrases)] if phrases else []), reply, reply)
    if phrases:  # their own line is newer than the old one
        user_model.revise(home, lambda c: c["A"][0].update(held_since="2020-01-01"), by="distiller", message="seed")
    job.refresh_words(home)
    assert held(home, entry) == before and len(prompts) == 2 + bool(phrases)
    assert "title reads like" in prompts[-1] or "taken off" in prompts[-1]


def test_an_answer_is_one_thing_or_the_other(home, monkeypatch):  # noqa: F811
    entry = old_line(home, seed(home))
    prompts = model(monkeypatch, answers({"id": entry, "as_is": True, **NEW}), answers({"id": entry, "as_is": "yes", **NEW}))
    job.refresh_words(home)
    assert not held(home, entry).get("addressed") and held(home, entry)["title"] == OLD["title"] and len(prompts) == 2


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
    (path,) = discuss.folder(home).glob("disc-*.jsonl")
    long_ago = (datetime.now().astimezone() - timedelta(days=20)).isoformat()
    path.write_text("".join(json.dumps({**json.loads(x), "at": long_ago}) + "\n" for x in path.read_text().splitlines()))
    assert discuss.in_hand(home)[0] == set()  # the nightly rethinking no longer waits, but the draft can still be applied
    assert job.refresh_words(home)["calls"] == 0 and held(home, entry)["title"] == OLD["title"]


# --------------------------------------------------------------- a prediction


BASE = {"situation": "Glue or sew?", "guessed": "Glue", "did": "Sewed.", "why": "You wanted more.", "because": "b", "guessed_at": "g"}


def predictions(home, *rows):  # noqa: F811
    """Stored predictions, one for each of *rows*, on days of their own."""
    ids = seed(home, len(rows))
    moments.append(home, foresight.path(home), [
        {"at": f"2026-01-0{n}T10:00:00Z", "moment": i, **BASE, **row} for n, (i, row) in enumerate(zip(ids, rows), 1)], subject="seed")
    return ids


def by_moment(home):  # noqa: F811
    return {r["moment"]: r for r in foresight.rows(home)}


def test_older_predictions_get_a_heading_from_what_they_hold(home, monkeypatch):  # noqa: F811
    ids = predictions(home, {"verdict": "different"}, {"verdict": "same"}, {"verdict": "partly"})
    before, was = foresight.path(home).read_text(), by_moment(home)
    prompts = model(monkeypatch, {"predictions": [
        {"id": ids[0], "missed": "more", "topic": "a cracked spine"}, {"id": ids[1], "topic": "a loose page."},
        {"id": ids[2], "topic": "what they glued"}]}, {"predictions": [{"id": ids[2], "topic": "glue"}]})
    done = fit.refresh(home, again=True)
    assert (done["sorted"], done["calls"], todo(done)) == (3, 2, {}) and "Glue or sew?" in prompts[0]
    found = page.data(home)["foresight"]
    assert found["total"] == 3 and "missed" not in found and '"missed"' not in prompts[0]
    assert [(g["topic"], g["from"], g["from_known"]) for g in found["all"]] == [
        ("glue", [], False), ("a loose page", [], False), ("a cracked spine", [], False)]
    assert all("missed" not in g for g in found["all"])
    assert foresight.path(home).read_text().startswith(before)
    new = {ids[0]: "a cracked spine", ids[1]: "a loose page", ids[2]: "glue"}
    assert by_moment(home) == {i: {**r, "sorted": True, "topic": new[i]} for i, r in was.items()}


def test_sorting_fills_only_what_is_missing(home, monkeypatch):  # noqa: F811
    ids = predictions(home, {"verdict": "different"}, {"verdict": "partly", "topic": "a loose page"})
    prompts = model(monkeypatch, {"predictions": [{"id": ids[0], "topic": "glue"}, {"id": ids[1], "topic": "something else"}]})
    assert fit.refresh(home, again=True)["sorted"] == 1 and len(prompts) == 1 and ids[1] not in prompts[0]
    assert [r["topic"] for r in by_moment(home).values()] == ["glue", "a loose page"]


def test_what_a_row_does_not_say_is_left_open_and_not_asked_twice(home, monkeypatch):  # noqa: F811
    nothing = dict.fromkeys(("situation", "guessed", "did", "why", "because"))
    ids = predictions(home, {"verdict": "same", **nothing}, {"verdict": "different", **nothing}, {"verdict": "different"})
    prompts = model(monkeypatch, {"predictions": [{"id": ids[2], "topic": None}]})
    done = fit.refresh(home, again=True)
    assert ids[0] not in prompts[0] and ids[1] not in prompts[0] and todo(done) == {} and done["problem"] is None
    assert all(not r.get("topic") for r in by_moment(home).values())
    assert fit.refresh(home, again=True)["calls"] == 0


def test_a_prediction_is_told_to_them_and_the_agents_read_the_old_words(home, monkeypatch):  # noqa: F811
    theirs = {"situation": "They had a cracked spine and could glue or sew it.", "guessed": "They would glue it.",
              "did": "They sewed it themselves.", "because": "They like it quick."}
    yours = {"situation": "You had a cracked spine and could glue or sew it.", "guessed": "You would glue it.",
             "did": "You sewed it yourself.", "because": "You like it quick."}
    ids = predictions(home, {"verdict": "different", "topic": "a", "missed": "more", **theirs}, {"verdict": "same", "topic": "b"})
    was = by_moment(home)
    assert {k: page.data(home)["foresight"]["all"][1][k] for k in theirs} == theirs
    prompts = model(monkeypatch, {"predictions": [{"id": ids[0], **yours, "did": "You glued it yourself."}]},
                    {"predictions": [{"id": ids[0], **yours}]})
    done = fit.refresh(home, again=True)
    assert (done["retold"], done["calls"], todo(done)) == (1, 2, {}) and ids[1] not in prompts[0]
    assert "did changes the words" in prompts[1]
    shown = page.data(home)["foresight"]["all"][1]
    assert {k: shown[k] for k in yours} == yours and shown["why"] == "You wanted more."
    assert by_moment(home) == {ids[0]: {**was[ids[0]], "told": yours}, ids[1]: was[ids[1]]}
    disc = discuss.start(home, "guess", ids[0])["discussion"]
    discuss._append(home, disc, {"op": "said", "who": "you", "text": "why?"}, subject="said")
    assert discuss.data(home, disc)["about"]["text"] == discuss.recent(home)[0]["about"]["text"] == yours["situation"]
    assert "They sewed it themselves." in discuss._behind(home, {"kind": "guess", "ref": ids[0]}, {})[0]
    text = distil._prompt(home, user_model.show(home)["containers"], moments.load(home).moments, None)
    assert "They sewed it themselves." in text and "You sewed it yourself." not in text


# --------------------------------------------------------------------- the run


def day(spec_prompt):
    return re.findall(r"^(mo-\w+|um-\w+)  ", spec_prompt, re.M)


def test_a_night_does_the_oldest_first_in_four_calls_of_any_kind(home, monkeypatch):  # noqa: F811
    old, new = seed(home, 1, start=1, situation=THEIRS), seed(home, 1, start=20, situation=THEIRS)
    entry = old_line(home, seed(home, 1, start=9), held_since="2026-01-09")
    guess = seed(home, 1, start=12)
    moments.append(home, foresight.path(home), [{"at": "2026-01-12T10:00:00Z", "moment": guess[0], "verdict": "same", **BASE}], subject="seed")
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


def test_a_failure_says_whether_the_next_run_tries_again(home, monkeypatch):  # noqa: F811
    (bad,) = seed(home, 1, situation=THEIRS)
    monkeypatch.setattr(job, "worth_distilling", lambda *_a: False)
    monkeypatch.setattr(fit, "answer", lambda *_a, **_k: json.dumps(told((bad, "They did."))))
    nights = [job.run(home, now=n * 1e9) for n in (1, 2, 3)]
    again = "could not be used for 1 moment. The next run tries again."
    for night in nights[:2]:
        assert again in night["reason"] and todo(night["words"]) == {"situations": 1}
    third, by_hand = nights[2], job.refresh_words(home)  # by hand it fails a fourth time
    for problem, words in ((third["reason"], third["words"]), (by_hand["problem"], by_hand)):
        assert "the nights leave it alone until the instructions for it change" in problem and "refresh-words" in problem
        assert "next run" not in fit.describe(words) and (words["given_up"], todo(words)) == (1, {})
    seed(home, 1, start=3, situation=THEIRS)
    both = job.refresh_words(home)
    assert "for 2 moments. The next run tries 1 of them again. The other failed 3 times or more" in both["problem"]
    assert (both["given_up"], todo(both)) == (1, {"situations": 1})


def test_a_text_given_up_on_gets_another_chance_when_the_instructions_change(home, monkeypatch):  # noqa: F811
    (bad,) = seed(home, 1, situation=THEIRS)
    monkeypatch.setattr(job, "worth_distilling", lambda *_a: False)
    model(monkeypatch, *[told((bad, "They did."))] * 6)
    for n in range(1, 4):
        job.run(home, now=n * 1e9)
    assert job.run(home, now=4e9)["words"]["given_up"] == 1  # the same instructions: no call
    monkeypatch.setattr(fit, "_STEPS", tuple(s._replace(doctrine=s.doctrine + " Better said.") for s in fit._STEPS))
    model(monkeypatch, told((bad, YOURS)))
    words = job.run(home, now=5e9)["words"]
    assert (words["told"], words["given_up"]) == (1, 0)


@pytest.mark.parametrize("a_night, calls", [(1, [1, 1, 1, 1, 1, 1, 0, 0]), (2, [2, 2, 2, 0, 0]), (3, [2, 2, 2, 0, 0])])
def test_a_short_night_leaves_the_retry_to_the_next_and_still_counts(home, monkeypatch, a_night, calls):  # noqa: F811
    good, bad = seed(home, 2, situation=THEIRS)
    prompts = model(monkeypatch, told((good, YOURS), (bad, "They did.")), *[told((bad, "They did."))] * 5)
    nights = [fit.refresh(home, calls=a_night) for _ in calls]
    assert [n["calls"] for n in nights] == calls and nights[-1]["given_up"] == 1
    assert 'says "they"' in prompts[1].partition("COULD NOT")[2] and good not in prompts[1]  # what was wrong is said, whenever it is asked
    assert sum(n["told"] for n in nights) == 1 and moments.load(home).moments[good]["told"] == YOURS
    assert sum("leave it alone" in (n["problem"] or "") for n in nights) == 1
    assert sum("next run tries again" in (n["problem"] or "") for n in nights) == 2


def test_a_newcomer_every_night_does_not_keep_an_older_failure_from_counting(home, monkeypatch):  # noqa: F811
    (old,) = seed(home, 1, situation=THEIRS)
    prompts = []

    def bad(_home, *, prompt, **_kw):
        prompts.append(prompt)
        return json.dumps({"moments": [{"id": i, "told": "They did."} for i in re.findall(r"^(mo-\w+)  ", prompt, re.M)]})

    monkeypatch.setattr(fit, "answer", bad)
    nights = []
    for n in range(2, 12):
        seed(home, 1, start=n, situation=THEIRS)
        nights.append(fit.refresh(home, calls=1))
    assert [n["calls"] for n in nights] == [1] * 10
    assert [old in p for p in prompts] == [True] * 6 + [False] * 4  # two answers a failure, three failures
    assert [n["given_up"] for n in nights] == [0] * 5 + [2, 3, 4, 5, 6] and "The next run" in nights[1]["problem"]
    assert "The other 2 failed 3 times or more: the nights leave them alone" in nights[5]["problem"]


def test_a_retry_left_to_the_next_night_can_still_be_right(home, monkeypatch):  # noqa: F811
    ids = seed(home, 2, situation=THEIRS)
    model(monkeypatch, told((ids[0], YOURS), (ids[1], "They did.")), told((ids[1], YOURS)))
    assert [fit.refresh(home, calls=1)["told"] for _ in range(3)] == [0, 2, 0]
    more = seed(home, 1, start=9, situation=THEIRS)
    prompts = model(monkeypatch, told((more[0], "They did.")), told((more[0], YOURS)))
    assert fit.refresh(home, calls=2)["told"] == 1 and "COULD NOT" not in prompts[0]  # nothing is left over from before


def before(step, text):
    """The name a piece of work had before its instructions counted."""
    return hashlib.sha256(f"{step}\n{text}".encode()).hexdigest()[:16]


def test_what_was_given_up_on_or_paid_for_before_an_update_is_still_known(home, monkeypatch):  # noqa: F811
    steps = {s.name: s for s in fit._STEPS}
    folder = page.cache_dir(home)
    (guess,) = predictions(home, {"verdict": "same"})
    unphrased = add(home, guess)
    (given_up, paid, stale) = seed(home, 3, start=5, situation=THEIRS)
    known = moments.load(home).moments
    texts = {"sort": fit._to_sort(by_moment(home)[guess], known), "phrases": fit._to_phrase(held(home, unphrased), known),
             **{i: fit._to_tell(known[i], known) for i in (given_up, paid, stale)}}
    (folder / "answers").mkdir(parents=True)
    counts = {before("sort", texts["sort"]): 3, before("phrases", texts["phrases"]): 3, before("told", texts[given_up]): 3}
    (folder / "word-tries.json").write_text(json.dumps(counts))
    (folder / "answers" / before("told", texts[paid])).write_text(json.dumps([{"id": paid, "told": YOURS}]))
    (folder / "answers" / before("told", texts[stale])).write_text(json.dumps([{"id": stale, "told": "They did."}]))
    prompts = model(monkeypatch, told((given_up, YOURS)), told((stale, YOURS)))
    done = fit.refresh(home, calls=4)
    # Those instructions are the same as before, so what failed under them is not asked again; "told" has new ones.
    # When one of these three is reworded, take its line out of `fit._FIRST` and out of here.
    assert {s for s in steps if fit._counted(steps[s], "x") == before(s, "x")} == {"phrases", "fit", "sort"}
    assert (done["calls"], done["told"], done["given_up"], todo(done)) == (2, 3, 2, {})
    assert [[i in p for i in (given_up, paid, stale)] for p in prompts] == [[True, False, False], [False, False, True]]


@pytest.mark.parametrize("reply", [{}, {"moments": "?"}, "no JSON", []])
def test_an_answer_that_cannot_be_read_is_also_said_to_be_given_up_on(home, monkeypatch, reply):  # noqa: F811
    seed(home, 1, situation=THEIRS)
    monkeypatch.setattr(job, "worth_distilling", lambda *_a: False)
    model(monkeypatch, *[reply] * 6)
    nights = [job.run(home, now=n * 1e9) for n in range(1, 5)]
    assert [n["words"]["calls"] for n in nights] == [2, 2, 2, 0]
    assert all("The next run tries again." in n["reason"] and "The answer" in n["reason"] for n in nights[:2])
    assert "The answer" in nights[2]["reason"] and "the nights leave it alone" in nights[2]["reason"]
    assert "next run" not in nights[2]["reason"]


def test_the_third_failure_of_a_night_is_still_said(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    (new,) = seed(home, 1, start=9)
    monkeypatch.setattr(job, "worth_distilling", lambda *_a: n == 3)
    entry = add(home, *ids, new, judged=ids, **ACTS)
    bad = answers({"id": entry, "acting": "?"})
    for n in (1, 2):
        model(monkeypatch, bad, bad, fits=False)
        assert job.run(home, now=n * 1e9)["status"] == "failed"
    again = {"changes": [{"do": "evidence", "id": entry, "moments": [new]}], "order": [], "portrait": ["You."]}
    model(monkeypatch, again, bad, bad, fits=False)
    n = 3
    third = job.run(home, now=3e9)
    assert third["status"] == "failed" and third["reason"] == page.data(home)["reading"]["problem"]
    n = 4
    assert job.run(home, now=4e9)["status"] == "ok"  # a night that only leaves it alone


def test_evidence_that_waits_for_phrases_given_up_on_is_not_still_to_do(home, monkeypatch):  # noqa: F811
    entry = add(home, *seed(home, 2))
    monkeypatch.setattr(job, "worth_distilling", lambda *_a: False)
    model(monkeypatch, *[answers({"id": entry})] * 6)
    nights = [job.run(home, now=n * 1e9)["words"] for n in range(1, 5)]
    assert todo(nights[0]) == {"conclusions": 1, "moments": 2} and nights[3]["calls"] == 0
    assert todo(nights[3]) == {} and nights[3]["given_up"] == 1 and "next run" not in fit.describe(nights[3])


def test_a_distil_leaves_the_rewrites_to_the_night(home, monkeypatch):  # noqa: F811
    ids = seed(home, situation=THEIRS)
    entry = old_line(home, ids)
    assert fit.refresh(home, only={entry})["calls"] == 0  # no reply is given: a call would fail
