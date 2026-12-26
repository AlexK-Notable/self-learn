"""What a conclusion looks like in practice, and the evidence that shows it (S-264).

What would hurt: a count said in words that is not true of the moments behind
it, a moment taken off coming back, the person's own lines changed by a job, or
a sentence about a decision that did not happen."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from self_learn import cases, cli, gitops, user_model
from self_learn.portrait import call, decided, discuss, distil, fit, foresight, job, moments, page
from test_usage_limits import noted  # noqa: F401
from support import make_behavior
from test_cases import _record
from test_portrait import ACTS, S1, S2, home, linked, model, predicting, proposal, said, seed, typed, write  # noqa: F401  (home is a fixture)

def held(home, entry_id=None):  # noqa: F811
    found = {e["id"]: e for c in user_model.show(home)["containers"].values() for e in c}
    return found[entry_id] if entry_id else found


def add(home, *ids, against=(), title="You rebind", **extra):  # noqa: F811
    """An entry as it was stored before S-264: linked moments, no phrases."""
    return user_model.revise(home, lambda c: user_model.fresh_entry(
        c, "D", title=title, because="So it lasts.", about="quality", ref=f"moment:{ids[0]}" if ids else "x",
        moments=list(ids), against=list(against), **extra), by="distiller", message="seed")["id"]


def fits(entry, acting=(), against=(), neither=()):
    return {"id": entry, "acting": list(acting), "against": list(against), "neither": list(neither)}


def phrases(home, entry_id):  # noqa: F811
    return tuple(held(home, entry_id).get(key) for key in fit.KEYS)


BOTH = tuple(ACTS[key] for key in fit.KEYS)
TIMED_OUT = SimpleNamespace(ok=False, stdout="", failure="timeout", cost_usd=0)


def todo(done):
    """What a run left to do, by kind."""
    return {kind: n for kind, n in done["left"].items() if n}


def answers(*items):
    return {"conclusions": list(items)}


# ----------------------------------------------------------------- the phrases


@pytest.mark.parametrize("phrases, fault", [
    ({"acted_against": None}, "acted_against is needed"), ({"acted_on": "x" * 161}, "longer than 160"),
    ({"acted_on": "did as in mo-00000001"}, "names an id"), ({"acted_on": ACTS["acted_against"]}, "say the same"),
    ({"acted_on": "You ruled it out"}, "never used"), ({"acted_on": "sent ghp_" + "a1B2" * 9}, "secret")])
def test_a_proposal_without_usable_phrases_goes_back(home, monkeypatch, phrases, fault):  # noqa: F811
    ids = seed(home)
    bad = proposal(ids)
    bad["changes"][0].update(phrases)
    prompts = model(monkeypatch, bad, proposal(ids))
    distil.distil(home)
    assert fault in prompts[1].partition("cannot be used")[2]
    (entry,) = user_model.show(home)["containers"]["F"]
    assert {k: entry[k] for k in fit.KEYS} == ACTS


def test_a_phrase_can_follow_you():
    assert fit.phrase({"p": "You told an agent to wait. "}, "p") == "told an agent to wait"
    assert fit.phrase({"p": "...Your turn"}, "p") == "your turn"


def test_missing_phrases_are_written_and_nothing_else_moves(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    old = add(home, *ids)
    mine = page.tell(home, "I like linen")["entry"]
    page.answer(home, old, verdict="right")
    before = held(home)
    prompts = model(monkeypatch, answers({"id": old, **ACTS}, {"id": mine, "acted_on": "bought linen", "acted_against": ""}),
                    answers({"id": mine, "acted_on": "bought linen", "acted_against": "bought paper"}))
    done = job.refresh_words(home)
    assert done["phrased"] == 2 and todo(done) == {} and done["problem"] is None
    assert f"{mine}: acted_against is needed" in prompts[1] and f"{old}  " not in prompts[1]
    after = held(home)
    for i in (old, mine):
        assert after[i]["acted_on"] and after[i]["acted_against"]
        assert {k: v for k, v in after[i].items() if k not in (*fit.KEYS, "judged")} == before[i]
    assert after[old]["judged"] == ids
    assert "answered_at" in user_model.show(home)["frontmatter"]
    assert job.refresh_words(home)["calls"] == 0  # no reply is left: another call would fail


def test_the_phrases_last_until_the_line_is_reworded(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    model(monkeypatch, proposal(ids))
    distil.distil(home)
    entry = page.data(home)["principles"][0]["id"]
    for act in (lambda: page.answer(home, entry, verdict="right"), lambda: page.answer(home, entry, verdict="not-me"),
                lambda: page.restore(home, entry)):
        act()
        assert phrases(home, entry) == BOTH
    new = page.answer(home, entry, words="I rebind books")["entry"]
    assert phrases(home, new) == (None, None) and held(home, new)["moments"] == ids


@pytest.mark.parametrize("title, kept", [("You would rather water deeply", True), ("You rebind books", False)])
def test_a_talked_through_line_keeps_them_only_if_it_reads_the_same(home, monkeypatch, title, kept):  # noqa: F811
    ids = seed(home, 5)
    model(monkeypatch, proposal(ids))
    distil.distil(home)
    entry = page.data(home)["principles"][0]["id"]

    def off(containers):
        containers["F"][0]["moments"] = ids[1:]  # as a fit check leaves it

    user_model.revise(home, off, by="distiller", message="seed")
    disc = discuss.start(home, "entry", entry)["discussion"]
    model(monkeypatch, f"Yes.\n{discuss.MARK}\n" + json.dumps({"summary": "s", "entries": [{
        "key": "a", "from": [entry], "kind": "principle", "title": title, "because": "You said so.",
        "limits": "Except for toys", "about": "quality", "moments": [], "against": []}]}))
    discuss.say(home, disc, "not for toys")
    discuss.apply(home, disc, 1)
    new = held(home, page.data(home)["principles"][0]["id"])
    assert new["id"] != entry and new["limits"] == "Except for toys"
    assert (phrases(home, new["id"]), user_model.taken_off(new)) == ((BOTH, ids[:1]) if kept else ((None, None), []))
    discuss.undo(home, disc)
    assert held(home, entry)["status"] == "CURRENT" and phrases(home, entry) == BOTH


# --------------------------------------------------------------------- the fit


def test_a_distil_takes_off_what_does_not_fit_and_it_stays_off(home, monkeypatch):  # noqa: F811
    ids = seed(home, 6)
    draft = proposal(ids[:5])
    draft["changes"][0]["against"] = ids[5:]
    prompts = []

    def judged(spec):
        prompts.append(spec.prompt)
        (entry,) = user_model.show(home)["containers"]["F"]
        return SimpleNamespace(ok=True, cost_usd=0, stdout=json.dumps(answers(
            fits(entry["id"], [*ids[2:4], ids[5]], ids[1:2], [ids[0], ids[4]]))))

    replies = [lambda _s: SimpleNamespace(ok=True, cost_usd=0, stdout=json.dumps(draft)), judged]
    monkeypatch.setattr("self_learn.ask.summary_session", lambda spec: replies.pop(0)(spec))
    done = distil.distil(home)["fit"]
    assert (done["judged"], done["taken_off"], done["moved"], done["kept"]) == (6, 2, 2, [])
    assert "In 7 conversations you told an agent to rebind a book." in prompts[0]
    assert "bind it properly 1" in prompts[0] and "Would rather rebind than glue" not in prompts[0]
    (entry,) = user_model.show(home)["containers"]["F"]
    assert entry["moments"] == [ids[2], ids[3], ids[5]] and entry["against"] == [ids[1]]
    assert user_model.taken_off(entry) == [ids[0], ids[4]] and entry["r"] == 1

    again = {"changes": [{"do": "evidence", "id": entry["id"], "moments": [ids[0], ids[1]], "against": [ids[4]]}],
             "order": [entry["id"]], "portrait": ["You fix things once."]}
    prompts = model(monkeypatch, again)
    distil.distil(home)
    assert f"- {entry['id']}: {ids[0]}, {ids[4]}" in prompts[0]
    assert held(home, entry["id"])["moments"] == entry["moments"] and held(home, entry["id"])["against"] == [ids[1]]
    shown = page.data(home)["principles"][0]
    assert len(shown["acted_on"]["moments"]) == 3 and len(shown["acted_against"]["moments"]) == 1


def test_the_last_moment_for_a_conclusion_stays_and_the_run_says_so(home, monkeypatch):  # noqa: F811
    ids = seed(home, 3)
    entry = add(home, *ids[:2], against=ids[2:], **ACTS)
    model(monkeypatch, answers(fits(entry, neither=ids)), fits=False)
    done = job.refresh_words(home)
    assert done["kept"] == [{"id": entry, "title": "You rebind"}] and done["taken_off"] == 2
    assert held(home, entry)["moments"] == [ids[1]] and not held(home, entry).get("against")
    assert 'Left one moment that does not fit under "You rebind"' in done["message"]


def test_what_an_answer_leaves_out_is_asked_again_and_never_guessed(home, monkeypatch):  # noqa: F811
    ids = seed(home, 4)
    entry = add(home, *ids, **ACTS)
    prompts = model(monkeypatch, answers(fits(entry, ids[:2], neither=ids[1:2])),
                    answers(fits(entry, ids[1:2], neither=["mo-ffffffff"])), fits=False)
    done = job.refresh_words(home)
    assert ids[0] not in prompts[1] and all(i in prompts[1] for i in ids[1:])
    assert held(home, entry)["moments"] == ids and held(home, entry)["judged"] == ids[:2]
    assert todo(done) == {"moments": 2} and "Still to do" in done["message"]


@pytest.mark.parametrize("shape", ["two replies", "a null in a list", "not a list"])
def test_an_answer_that_contradicts_itself_takes_nothing_off(home, monkeypatch, shape):  # noqa: F811
    ids = seed(home, 2)
    entry = add(home, *ids, **ACTS)
    first = {"two replies": answers(fits(entry, ids), fits(entry, ids[1:], neither=ids[:1])),
             "a null in a list": answers({**fits(entry, neither=ids[:1]), "acting": [*ids, None]}),
             "not a list": answers({**fits(entry, ids[1:], neither=ids[:1]), "acting": ids[0]})}[shape]
    prompts = model(monkeypatch, first, answers(fits(entry, ids)), fits=False)
    done = job.refresh_words(home)
    assert held(home, entry)["moments"] == ids == held(home, entry)["judged"]
    assert done["taken_off"] == 0 and all(i in prompts[1] for i in ids)


@pytest.mark.parametrize("verdict", ["neither", "against"])
def test_the_last_moment_gives_way_once_another_speaks(home, monkeypatch, verdict):  # noqa: F811
    first, second, third = seed(home, 3)
    entry = add(home, first, against=[second], **ACTS)
    model(monkeypatch, answers(fits(entry, **{verdict: [first]})), answers(fits(entry, [second])), fits=False)
    done = job.refresh_words(home)  # the second answer brings the support the first had to do without
    now = held(home, entry)
    assert now["moments"] == [second] and (now.get("against") or []) == ([first] if verdict == "against" else [])
    assert user_model.taken_off(now) == ([first] if verdict == "neither" else [])
    assert done["kept"] == [] and done["judged"] == 2 and done["left"]["moments"] == 0

    later = add(home, first, title="You glue", **ACTS)  # and the same when it comes another day
    prompts = model(monkeypatch, answers(fits(later, **{verdict: [first]})), answers(fits(later, [third])), fits=False)
    assert job.refresh_words(home)["kept"] == [{"id": later, "title": "You glue"}]
    assert held(home, later)["moments"] == [first] and job.refresh_words(home)["calls"] == 0
    def learn(**links):
        distil._apply(home, {"changes": [{"do": "evidence", "id": later, **links}], "order": [], "portrait": ["You."]},
                      moments.load(home).moments, "2026")

    learn(against=[first])
    assert not held(home, later).get("against")  # it is on one side at a time
    learn(moments=[third])
    assert job.refresh_words(home)["kept"] == [] and first not in prompts[1]
    assert held(home, later)["moments"] == [third]
    assert (held(home, later).get("against") or []) == ([first] if verdict == "against" else [])


# ------------------------------------------------------------ what stays off


def removed(home, title="You rebind", n=5):  # noqa: F811
    """An entry with one of its *n* moments taken off, and that moment."""
    ids = seed(home, n)
    entry = add(home, *ids[1:], title=title, judged=ids, **ACTS)
    return entry, ids[0], ids[1:]


@pytest.mark.parametrize("title, stays_off", [("You rebind", True), ("You rebind books at home", False)])
def test_a_replacement_that_reads_the_same_cannot_bring_it_back(home, title, stays_off):  # noqa: F811
    entry, off, ids = removed(home)
    change = {"do": "belief", "key": "k", "title": title, "because": "Said better.", "limits": "", "about": "quality",
              "moments": [off, *ids], "against": [off], "replaces": [entry], **ACTS}
    whole = {"changes": [change], "order": [], "portrait": ["You."]}
    containers, known = user_model.show(home)["containers"], moments.load(home).moments
    assert distil.check(whole, containers, known) == []
    alone = {**whole, "changes": [{**change, "moments": [off], "against": []}]}
    assert any("rests on no moment" in w for w in distil.check(alone, containers, known)) == stays_off
    distil._apply(home, whole, known, "2026")
    (new,) = [e for e in held(home).values() if e["status"] == "CURRENT"]
    assert new["id"] != entry and (off in new["moments"], off in (new.get("against") or [])) == (False, not stays_off)  # named for both, it counts against
    assert user_model.taken_off(new) == ([off] if stays_off else [])
    assert new["ref"] == f"moment:{ids[0]}"


def test_a_draft_that_reads_the_same_cannot_bring_it_back(home, monkeypatch):  # noqa: F811
    entry, off, ids = removed(home)
    other = add(home, off, title="You sew")
    line = {"key": "a", "from": [entry, other], "kind": "belief", "title": "You rebind", "because": "You said so.",
            "limits": None, "about": "quality", "moments": [], "against": []}
    named = {"entries": [{**line, "moments": [off, *ids]}]}
    assert any(off in w and "nothing about" in w for w in discuss.check(named, home))
    assert not discuss.check({"entries": [{**line, "title": "You rebind and sew", "moments": [off]}]}, home)
    disc = discuss.start(home, "entry", entry)["discussion"]
    model(monkeypatch, f"Yes.\n{discuss.MARK}\n" + json.dumps({"summary": "s", "entries": [line]}),
          {"summary": "s", "entries": [line]})  # asked again, with what is behind the other one
    discuss.say(home, disc, "they are one")
    discuss.apply(home, disc, 1)
    (new,) = [e for e in held(home).values() if e["status"] == "CURRENT"]
    assert new["moments"] == ids and user_model.taken_off(new) == [off]


def test_writing_phrases_leaves_the_persons_reason_as_it_was(home, monkeypatch):  # noqa: F811
    made = {user_model.add_entry(home, container="A", title=f"I like {t}", because=t, source="own-words", by="human",
                                 ref="stmt-00000000") for t in ("[only at work]", "true")}

    def reasons():
        return [x for x in (home / "user-model.md").read_text().splitlines() if x.startswith("- because:")]

    before = reasons()
    monkeypatch.setattr(fit, "BATCH_CHARS", 1)
    model(monkeypatch, *[answers({"id": i, **ACTS}) for i in [e["id"] for e in user_model.show(home)["containers"]["A"]]])
    assert job.refresh_words(home)["phrased"] == len(made) == 2
    assert reasons() == before == ["- because: [only at work]", "- because: true"]


# --------------------------------------------------------------------- the run


def test_an_answer_that_was_paid_for_is_used_after_an_interruption(home, monkeypatch):  # noqa: F811
    entry = add(home, *seed(home))
    sent = model(monkeypatch, answers({"id": entry, **ACTS}))
    whole = user_model.revise

    def refuse(*_a, **_k):
        raise gitops.GitOpsError("the ledger is locked")

    for calls in ((1, 0), (1, 1)):  # once for the phrases, once for the fit
        monkeypatch.setattr(user_model, "revise", refuse)
        with pytest.raises(gitops.GitOpsError):
            job.refresh_words(home)
        assert (len(sent), len(sent.judged)) == calls
        monkeypatch.setattr(user_model, "revise", whole)
        if calls == (1, 0):
            assert fit.refresh(home, calls=0)["phrased"] == 1
    assert todo(job.refresh_words(home)) == {}
    assert (len(sent), len(sent.judged)) == (1, 1)
    assert not list((call.cache_dir(home) / "answers").glob("*"))


@pytest.mark.parametrize("bad", [{}, {"acted_on": "sent ghp_" + "a1B2" * 9, "acted_against": "kept it"}], ids=["empty", "secret"])
def test_two_unusable_answers_are_a_problem_and_say_so(home, monkeypatch, capsys, bad):  # noqa: F811
    entry = add(home, *seed(home))
    reply = answers({"id": entry, **bad}) if bad else answers()
    said = []
    model(monkeypatch, reply, reply)
    monkeypatch.setattr(job, "worth_distilling", lambda *_a: False)
    done = job.run(home, now=1e9, say=said.append)
    assert done["status"] == "failed" and "could not be used for 1 conclusion" in done["reason"]
    assert "um-" not in done["reason"] and "ghp_" not in json.dumps(done)
    assert page.data(home)["reading"]["problem"] == done["reason"]
    assert not any("already has its words" in line for line in said)
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    model(monkeypatch, reply, reply)
    assert cli.main(["user-model", "refresh-words"]) == 1
    assert "already has its words" not in capsys.readouterr().out


@pytest.mark.parametrize("failure, calls", [("timeout", 2), ("login", 1)])
def test_a_batch_that_failed_in_the_distil_is_not_tried_again_that_night(home, monkeypatch, failure, calls):  # noqa: F811
    ids = seed(home)
    old = add(home, *ids, title="You sew", **ACTS)
    sent = model(monkeypatch, proposal(ids))
    real, tried = fit.answer, []

    def flaky(h, **kw):
        tried.append(kw["prompt"])
        if old in kw["prompt"]:
            return real(h, **kw)
        raise call.CallFailed("no answer", environment=failure == "login")

    monkeypatch.setattr(fit, "answer", flaky)
    done = job.run(home, now=1e9)
    new = user_model.show(home)["containers"]["F"][0]["id"]
    assert sum(new in p for p in tried) == calls
    assert len(sent.judged) == (1 if failure == "timeout" else 0)  # the rest of the night's work goes on, or stops
    assert done["problem"] == ("no answer" if failure == "login" else "no answer. The next run tries again.")


def test_a_failure_on_the_last_call_of_the_night_is_said(home, monkeypatch):  # noqa: F811
    add(home, *seed(home))
    model(monkeypatch, TIMED_OUT)
    done = fit.refresh(home, calls=1)
    assert done["calls"] == 1 and "did not answer" in done["problem"]


def test_a_stopped_run_keeps_the_answers_it_did_not_get_to(home, monkeypatch):  # noqa: F811
    entry = add(home, *seed(home))
    folder = call.cache_dir(home) / "answers"
    folder.mkdir(parents=True)
    (folder / "later").write_text("paid for")

    def refuse(*_a, **_k):
        raise call.CallFailed("not logged in", environment=True)

    with monkeypatch.context() as out:
        out.setattr(fit, "answer", refuse)
        fit.refresh(home)
    assert (folder / "later").exists()
    fit.refresh(home, calls=0)
    assert (folder / "later").exists()  # a run without calls left did not get to it either
    model(monkeypatch, answers({"id": entry, **ACTS}))
    assert todo(fit.refresh(home)) == {} and not (folder / "later").exists()


def test_an_unusable_answer_is_neither_kept_nor_called_done(home, monkeypatch):  # noqa: F811
    entry, said = add(home, *seed(home)), []
    model(monkeypatch, answers())
    done = fit.refresh(home, only={entry}, calls=1, say=said.append)
    assert said == [] and done["left"]["conclusions"] == 1
    assert not list((call.cache_dir(home) / "answers").glob("*"))  # the next run asks afresh


def test_the_distil_and_the_backlog_share_one_nights_calls(home, monkeypatch, noted):  # noqa: F811
    ids = seed(home)
    for n in range(4):
        add(home, *ids, title=f"You sew {n}", **ACTS)
    monkeypatch.setattr(fit, "BATCH_CHARS", 1)
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_UPKEEP_CALLS_PER_NIGHT", "3")
    sent = model(monkeypatch, proposal(ids))
    done = job.run(home, now=1e9)
    assert (len(sent), len(sent.judged)) == (1, 3) and done["words"]["left"]["moments"] == 8
    assert done["status"] == "ok"  # there is more to do, but nothing failed
    assert (3, 0, 3, True, 8, "items", "waits") in noted["user_model.upkeep_calls_per_night"]


def test_a_run_cut_short_keeps_what_it_finished_and_goes_on(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    one, two = add(home, *ids), add(home, *ids, title="You sew")
    monkeypatch.setattr(fit, "BATCH_CHARS", 1)  # one conclusion a session
    model(monkeypatch, answers({"id": one, **ACTS}), TIMED_OUT, TIMED_OUT)
    done = job.refresh_words(home)
    assert done["phrased"] == 1 and "did not answer" in done["problem"] and done["left"]["conclusions"] == 1
    assert held(home, one)["judged"] == ids and "judged" not in held(home, two)
    prompts = model(monkeypatch, answers({"id": two, **ACTS}))
    assert todo(job.refresh_words(home)) == {}
    assert len(prompts) == len(prompts.judged) == 1 and f"{one}  " not in prompts[0] + prompts.judged[0]


def test_no_login_stops_the_run_at_once(home, monkeypatch):  # noqa: F811
    for n in range(2):
        add(home, *seed(home), title=f"You rebind {n}")
    monkeypatch.setattr(fit, "BATCH_CHARS", 1)

    def refuse(*_a, **_k):
        raise call.CallFailed("not logged in", environment=True)

    monkeypatch.setattr(fit, "answer", refuse)
    done = job.refresh_words(home)
    assert (done["calls"], done["problem"], done["left"]["conclusions"]) == (1, "not logged in", 2)


def test_a_night_has_a_bound_and_the_next_one_goes_on(home, monkeypatch):  # noqa: F811
    ids = seed(home, 3)
    entries = [add(home, *ids, title=f"You rebind {n}") for n in range(3)]
    monkeypatch.setattr(fit, "BATCH_CHARS", 1)
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_UPKEEP_CALLS_PER_NIGHT", "2")
    monkeypatch.setattr(job, "worth_distilling", lambda *_a: False)
    assert job.run(home, now=1e9, distilling=False)["words"] is None  # "leave the model as it is"
    prompts = model(monkeypatch, *[answers({"id": i, **ACTS}) for i in entries])
    first = job.run(home, now=2e9)
    assert first["status"] == "ok" and first["words"]["calls"] == 2 == len(prompts)
    assert todo(first["words"]) == {"conclusions": 1, "moments": 9} and prompts.judged == []
    for n in range(3, 5):
        last = job.run(home, now=n * 1e9)["words"]
    assert todo(last) == {} and (len(prompts), len(prompts.judged)) == (3, 3)


def test_the_command_says_what_it_did(home, monkeypatch, capsys):  # noqa: F811
    entry = add(home, *seed(home), **ACTS)
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    model(monkeypatch)
    assert cli.main(["user-model", "refresh-words", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["judged"] == 4 and held(home, entry)["judged"]
    assert cli.main(["user-model", "refresh-words"]) == 0
    assert "already has its words" in capsys.readouterr().out


# ------------------------------------------------------------------- the page


def test_the_page_gets_every_moment_by_side(home):  # noqa: F811
    ids = seed(home, 8)
    other = [seed(home, 1, start=9 + n, ref=f"transcript:talk-{n % 3}#L{n}")[0] for n in range(9)]
    add(home, *ids, against=other, **ACTS)
    (shown,) = page.data(home)["groups"][0]["items"]
    acting, opposing = shown["acted_on"], shown["acted_against"]
    assert [m["id"] for m in acting["moments"]] == ids[::-1] and [m["id"] for m in opposing["moments"]] == other[::-1]
    assert (acting["phrase"], acting["conversations"]) == (ACTS["acted_on"], 2)
    assert (opposing["phrase"], opposing["conversations"]) == (ACTS["acted_against"], 3)
    assert acting["moments"][1]["conversation"] == S1 and "in 2 conversations" in shown["strength"]
    assert len(shown["moments"]) == 6 and shown["more_moments"] == 2  # what the page of today reads


def test_a_conclusion_looks_out_of_date_after_three_talks_against_it(home):  # noqa: F811
    old = seed(home, 2)
    new = [seed(home, 1, start=5 + n, ref=f"transcript:talk-{n}#L1")[0] for n in range(3)]
    add(home, *old, against=new, title="lately not", **ACTS)
    add(home, old[0], new[2], against=[old[1], *new[:2]], title="lately so", **ACTS)
    add(home, *old, against=new, title="confirmed since", confirmed_at="2026-01-20", **ACTS)
    shown = {b["title"]: b for g in page.data(home)["groups"] for b in g["items"]}
    assert {t: (b["against_in_a_row"], b["looks_out_of_date"]) for t, b in shown.items()} == {
        "lately not": (3, True), "lately so": (0, False), "confirmed since": (0, False)}


def test_what_came_before_they_confirmed_it_cannot_hide_the_warning(home):  # noqa: F811
    early = seed(home, 1, start=1, ref="transcript:talk-0#L1")
    late = [seed(home, 1, start=day, ref=f"transcript:talk-{talk}#L2")[0] for day, talk in ((3, 1), (4, 2), (5, 0))]
    add(home, *early, against=late, confirmed_at="2026-01-02", held_since="2026-01-01", **ACTS)
    (shown,) = page.data(home)["groups"][0]["items"]
    assert (shown["against_in_a_row"], shown["looks_out_of_date"]) == (3, True)


def test_every_prediction_can_be_opened(home):  # noqa: F811
    ids = seed(home, 31)
    moments.append(home, foresight.path(home), [
        {"at": f"2026-02-01T00:00:{n:02d}Z", "moment": i, "verdict": "same" if n else "different", "did": "d"}
        for n, i in enumerate(ids)], subject="seed")
    found = page.data(home)["foresight"]
    assert found["total"] == len(found["all"]) == 31 and len(found["recent"]) == 30
    assert found["all"][:30] == found["recent"]
    assert (found["all"][-1]["verdict"], found["all"][-1]["quote"]) == ("different", "bind it properly 1")


def test_a_paragraph_loses_its_moment_when_told_to(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    known = moments.load(home).moments

    def shown(**extra):
        distil._apply(home, {"changes": [], "order": [], "portrait": ["You fix things once."], **extra}, known, "2026")
        return page.data(home)["portrait"]["parts"][0]["moment"]

    assert shown(portrait_from=[ids[0]])["id"] == ids[0]
    assert shown()["id"] == ids[0]  # nothing said about it
    assert shown(portrait_from=[None]) is None


def test_a_prediction_comes_with_their_words_and_what_it_went_by(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    model(monkeypatch, {**proposal(ids), "portrait_from": [ids[2]]})
    distil.distil(home)
    shown = page.data(home)
    entry = shown["principles"][0]["id"]
    assert shown["portrait"]["parts"][0]["moment"]["quote"] == "bind it properly 3"
    assert shown["portrait"]["paragraphs"] == ["You fix things once."]
    seed(home, 2, start=10, call={"before": "Glue or sew?", "did": "Chose to sew."})
    write(home, S1, *linked(said("Glue or sew?"), typed("bind it properly 10", "2026-01-10T10:00:00.000Z", "u10")))
    write(home, S2, *linked(said("Glue or sew?"), typed("bind it properly 11", "2026-01-11T10:00:00.000Z", "u11")))
    sent = predicting(monkeypatch, guesses=[{"guess": "Glue", "from": [entry, "um-zzzz"]}, {"guess": "Sew"}],
               verdicts=[{"verdict": "different", "missed": "more", "topic": "a cracked spine"}, {"verdict": "same"}])
    assert foresight.guess(home, limit=5) == 2
    assert not any(kind in sent["compare"][1] for kind in ('"missed"', '"more"', '"less"', '"other"'))
    found = page.data(home)["foresight"]
    same, missed = found["recent"]
    assert missed["quote"] == "bind it properly 10" and missed["did"] == "Chose to sew."
    assert missed["from"] == [{"id": entry, "title": "You would rather water deeply"}]
    assert missed["topic"] == "a cracked spine"
    # A miss is a case to read, never a kind: what the model says of "missed" is not kept (S-264).
    assert "missed" not in missed and "missed" not in found and "missed" not in foresight.rows(home)[0]
    assert (found["total"], found["same"], found["partly"], found["different"]) == (2, 1, 0, 1)


def lesson(home, record_id, title, *, scope="skill:s", history=()):  # noqa: F811
    record = make_behavior(scope, record_id)
    record.set_display_title(title, origin="owner", actor="human")
    for event, payload in history:
        record.append_history(event, payload)
    path = home / "skills" / "s" / "resolved" / f"{record_id}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    record.write(path)


A, B = "lrn-08ed825b", "lrn-1c2d3e4f"


def applied(home, case, *lines):  # noqa: F811
    """The receipt of one sheet: ``(lesson, verb, state)`` a line."""
    cases.receipt(home, case, {"sheet": "a.yaml", "items": [
        {"n": n, "id": i, "verb": verb, "state": state} for n, (i, verb, state) in enumerate(lines, 1)]})


@pytest.fixture
def desk(home, tmp_path):  # noqa: F811
    """Two lessons and a conclusion; ``case`` records a decision that leaned
    on it, ``told`` is what the page says of each."""
    entry = add(home, *seed(home), **ACTS)
    (home / "cases" / "runs").mkdir(parents=True, exist_ok=True)
    lesson(home, A, "Bind it properly")
    lesson(home, B, "Sew it twice")

    def case(outcome, verb=None, *, lessons=(A,), **kw):
        return _record(tmp_path, home, outcome=outcome, records=list(lessons),
                       decision={"because": "b", "confidence": "settled", **({"verb": verb} if verb else {})},
                       dependencies={"user_model": [f"{entry}@r1"]}, **kw)

    def told():
        (shown,) = page.data(home)["groups"][0]["items"]
        return {d["case"]: (d["decided"], d["carried_out"]) for d in shown["used"]["decisions"]}

    def run(name, **manifest):
        (home / "cases" / "runs" / f"{name}.json").write_text(json.dumps(manifest))

    return SimpleNamespace(home=home, case=case, told=told, run=run)


ONE, TWO = 'the lesson "Bind it properly"', 'the lesson "Sew it twice"'


def test_a_decision_is_told_from_what_was_recorded(desk):
    routed, elsewhere, refused = desk.case("route", run_id="abc123", scope="skill:folio"), desk.case("route"), desk.case("reject")
    moved, unapplied, parked = desk.case("rehome"), desk.case("defer"), desk.case("no-action")
    desk.run("abc123", attention_effects=[
        {"case": routed, "lesson": A, "verb": "route", "destination": "skill-md"},
        {"case": "case-00000000", "lesson": A, "verb": "route", "destination": "hook"}])
    for c, verb, state in ((routed, "route", "applied"), (elsewhere, "route", "already-applied"), (refused, "reject", "refused"),
                           (moved, "rehome", "applied")):
        applied(desk.home, c, (A, verb, state))
    lesson(desk.home, A, "Bind it properly", history=[  # it is filed under the skill s today
        ("moved", {"from": "user", "to": "skills/binding", "by": "steward", "case": moved})])
    assert desk.told() == {
        routed: (f"put {ONE} into the folio skill", True), elsewhere: (f"put {ONE} to use", True),
        refused: (f"decided to turn down {ONE}, but that was not carried out", False),
        moved: (f"moved {ONE} to the binding skill", True), unapplied: (f"decided to leave {ONE} for later", None),
        parked: (f"looked at {ONE} and left it as it was", None)}
    (shown,) = page.data(desk.home)["groups"][0]["items"]
    assert shown["used"]["count"] == 6 and len(shown["used"]["recent"]) == 5
    assert {d["about"] for d in shown["used"]["decisions"]} == {"Bind it properly"}


def test_the_skill_is_named_as_it_was_or_not_at_all(desk):
    case = desk.case("route", run_id="abc123", scope="user")
    applied(desk.home, case, (A, "route", "applied"))
    desk.run("abc123", attention_effects=[{"case": case, "lesson": A, "verb": "route", "destination": "skill-md"}])
    assert desk.told()[case] == (f"put {ONE} into a skill", True)


def test_a_sheet_carried_out_in_part_says_which_part(desk):
    split = desk.case("route", lessons=(A, B), run_id="abc123")
    applied(desk.home, split, (A, "route", "applied"), (B, "route", "refused"))
    desk.run("abc123", attention_effects=[{"case": split, "lesson": A, "verb": "route", "destination": "hook"}])
    masked = desk.case("no-action", "confirm-held")
    applied(desk.home, masked, (A, "note", "applied"), (A, "confirm-held", "refused"))
    silent = desk.case("reject", lessons=(A, B))
    applied(desk.home, silent, (A, "reject", "applied"))
    merged = desk.case("replaced", lessons=(A, B))
    applied(desk.home, merged, (A, "replace", "applied"))  # B goes with A's line (`also`)
    assert desk.told() == {
        split: (f"put {ONE} into a hook; decided to put {TWO} to use, but that was not carried out", None),
        masked: (f"decided to confirm that {ONE} still holds, but that was not carried out", False),
        silent: (f"turned down {ONE}; decided to turn down {TWO}", None),
        merged: ('replaced the lessons "Bind it properly" and "Sew it twice" with a new version', True)}


def test_an_action_is_done_only_when_a_receipt_says_so(desk):
    planned, noted = desk.case("no-action", "note"), desk.case("no-action")
    other, unrelated = desk.case("no-action", "confirm-held"), desk.case("route")
    for c in (noted, other):
        applied(desk.home, c, (A, "note", "applied"))
    applied(desk.home, unrelated, (A, "note", "applied"))
    assert desk.told() == {
        planned: (f"decided to add a note to {ONE}", None), noted: (f"added a note to {ONE}", True),
        other: (f"decided to confirm that {ONE} still holds; added a note to {ONE}", None),
        unrelated: (f"decided to put {ONE} to use", None)}


def test_a_place_is_never_borrowed_from_another_case(desk):
    refused, hooked, twin = (desk.case("route", run_id=run) for run in ("abc123", "abc123", "def456"))
    applied(desk.home, refused, (A, "route", "refused"))
    applied(desk.home, hooked, (A, "route", "applied"))
    applied(desk.home, twin, (A, "route", "applied"))
    effect = {"lesson": A, "verb": "route", "destination": "hook"}  # as older runs wrote them, with no case

    def line(state):
        return {"result": {"items": [{"n": 1, "id": A, "verb": "route", "state": state}]}}

    desk.run("abc123", attention_effects=[effect], cases={refused: line("refused"), hooked: line("applied")})
    desk.run("def456", attention_effects=[effect], cases={twin: line("applied"), "case-00000000": line("applied")})
    assert desk.told() == {
        refused: (f"decided to put {ONE} to use, but that was not carried out", False),
        hooked: (f"put {ONE} into a hook", True), twin: (f"put {ONE} to use", True)}


def test_a_lesson_that_cannot_be_read_is_not_called_gone(desk):
    one, both = desk.case("defer"), desk.case("defer", lessons=(A, B))
    (desk.home / "skills" / "s" / "resolved" / f"{A}.md").write_text("---\nbroken: [\n")
    assert desk.told() == {
        one: ("decided to leave a lesson whose title is unavailable for later", None),
        both: (f"decided to leave a lesson whose title is unavailable and {TWO} for later", None)}


@pytest.mark.parametrize("old, new", [("records:\n- lrn-08ed825b\n", "records: 7\n"), ("run_id:", "run_id: ../../config #"),
                                      ("outcome: defer", "outcome: [defer]"), (None, None)],
                         ids=["records", "run", "outcome", "no header"])
def test_a_damaged_case_keeps_its_place_on_the_page(desk, old, new):
    case = desk.case("defer")
    (path,) = (desk.home / "cases").glob(f"*/{case}.md")
    text = path.read_text()
    assert old is None or old in text
    path.write_text(text.replace(old, new) if old else text.partition("---\n")[2].partition("---\n")[2])
    (shown,) = page.data(desk.home)["groups"][0]["items"]
    (row,) = shown["used"]["decisions"]
    assert row["case"] == case and row["date"]
    assert row["decided"] == (f"decided to leave {ONE} for later" if new and new.startswith("run_id") else None)


def test_a_case_found_by_another_reader_does_not_break_this_one(desk, monkeypatch):
    case, real = desk.case("defer"), decided.tell

    def meanwhile(*args):
        page._cases[f"{desk.home}/cases/2026-01/case-ffffffff.md"] = (0, "2026-01-01", frozenset(), {})
        return real(*args)

    monkeypatch.setattr(decided, "tell", meanwhile)
    assert list(desk.told()) == [case]
