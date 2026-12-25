"""What a conclusion looks like in practice, and the evidence that shows it (S-264).

What would hurt: a count said in words that is not true of the moments behind
it, a moment taken off coming back, the person's own lines changed by a job, or
a sentence about a decision that did not happen."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from self_learn import cases, cli, user_model
from self_learn.portrait import call, discuss, distil, fit, foresight, job, page
from support import make_behavior
from test_cases import _record
from test_portrait import ACTS, S1, home, model, proposal, seed  # noqa: F401  (home is a fixture)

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
    assert done["phrased"] == 2 and done["left"] == {"conclusions": 0, "moments": 0} and done["problem"] is None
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
    page.answer(home, entry, verdict="right")
    page.answer(home, entry, verdict="not-me")
    page.restore(home, entry)
    assert held(home, entry)["acted_on"] == ACTS["acted_on"]
    new = page.answer(home, entry, words="I rebind books")["entry"]
    assert not held(home, new).get("acted_on") and held(home, new)["moments"] == ids


@pytest.mark.parametrize("title, kept", [("Would rather fix the cause", True), ("You rebind books", False)])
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
    assert (new.get("acted_on"), user_model.taken_off(new)) == ((ACTS["acted_on"], ids[:1]) if kept else (None, []))
    discuss.undo(home, disc)
    assert held(home, entry)["status"] == "CURRENT" and held(home, entry)["acted_on"] == ACTS["acted_on"]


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
    prompts = model(monkeypatch, answers({**fits(entry, ids[:2], neither=ids[1:2]), "against": "none"}),
                    answers(fits(entry, ids[1:2], neither=["mo-ffffffff"])), fits=False)
    done = job.refresh_words(home)
    assert ids[0] not in prompts[1] and all(i in prompts[1] for i in ids[1:])
    assert held(home, entry)["moments"] == ids and held(home, entry)["judged"] == ids[:2]
    assert done["left"] == {"conclusions": 0, "moments": 2} and "Still to do" in done["message"]


def test_a_run_cut_short_keeps_what_it_finished_and_goes_on(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    one, two = add(home, *ids), add(home, *ids, title="You sew")
    monkeypatch.setattr(fit, "BATCH_CHARS", 1)  # one conclusion a session
    down = SimpleNamespace(ok=False, stdout="", failure="timeout", cost_usd=0)
    model(monkeypatch, answers({"id": one, **ACTS}), down, down)
    done = job.refresh_words(home)
    assert done["phrased"] == 1 and "did not answer" in done["problem"] and done["left"]["conclusions"] == 1
    assert held(home, one)["judged"] == ids and "judged" not in held(home, two)
    prompts = model(monkeypatch, answers({"id": two, **ACTS}))
    assert job.refresh_words(home)["left"] == {"conclusions": 0, "moments": 0}
    assert len(prompts) == 1 and f"{one}  " not in prompts[0]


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
    monkeypatch.setattr(fit, "A_NIGHT", 2)
    monkeypatch.setattr(job, "worth_distilling", lambda *_a: False)
    assert job.run(home, now=1e9, distilling=False)["words"] is None  # "leave the model as it is"
    prompts = model(monkeypatch, *[answers({"id": i, **ACTS}) for i in entries])
    first = job.run(home, now=2e9)
    assert first["status"] == "ok" and first["words"]["calls"] == 2 == len(prompts)
    assert first["words"]["left"] == {"conclusions": 1, "moments": 9}
    for n in range(3, 5):
        last = job.run(home, now=n * 1e9)["words"]
    assert last["left"] == {"conclusions": 0, "moments": 0} and len(prompts) == 3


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
    ids = seed(home, 12)
    add(home, *ids[:9], against=ids[9:], **ACTS)
    (shown,) = page.data(home)["groups"][0]["items"]
    acting, opposing = shown["acted_on"], shown["acted_against"]
    assert [m["id"] for m in acting["moments"]] == ids[:9][::-1] and [m["id"] for m in opposing["moments"]] == ids[9:][::-1]
    assert (acting["phrase"], acting["conversations"]) == (ACTS["acted_on"], 2)
    assert (opposing["phrase"], opposing["conversations"]) == (ACTS["acted_against"], 2)
    assert acting["moments"][0]["conversation"] == S1 and "in 2 conversations" in shown["strength"]
    assert len(shown["moments"]) == 6 and shown["more_moments"] == 3  # what the page of today reads


def test_a_conclusion_looks_out_of_date_after_three_talks_against_it(home):  # noqa: F811
    old = seed(home, 2)
    new = [seed(home, 1, start=5 + n, ref=f"transcript:talk-{n}#L1")[0] for n in range(3)]
    add(home, *old, against=new, title="lately not", **ACTS)
    add(home, old[0], new[2], against=[old[1], *new[:2]], title="lately so", **ACTS)
    add(home, *old, against=new, title="confirmed since", confirmed_at="2026-01-20", **ACTS)
    shown = {b["title"]: b for g in page.data(home)["groups"] for b in g["items"]}
    assert {t: (b["against_in_a_row"], b["looks_out_of_date"]) for t, b in shown.items()} == {
        "lately not": (3, True), "lately so": (0, False), "confirmed since": (0, False)}


def test_a_prediction_comes_with_their_words_and_what_it_went_by(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    model(monkeypatch, {**proposal(ids), "portrait_from": [ids[2]]})
    distil.distil(home)
    shown = page.data(home)
    entry = shown["principles"][0]["id"]
    assert shown["portrait"]["parts"][0]["moment"]["quote"] == "bind it properly 3"
    assert shown["portrait"]["paragraphs"] == ["You fix things once."]
    seed(home, 2, start=10, call={"before": "Glue or sew?", "did": "Chose to sew."})
    model(monkeypatch, {"guesses": [{"n": 1, "guess": "Glue", "from": [entry, "um-zzzz"]}, {"n": 2, "guess": "Sew"}]},
          {"verdicts": [{"n": 1, "verdict": "different", "why": "w", "missed": "more", "topic": "a cracked spine"},
                        {"n": 2, "verdict": "same", "why": "w", "missed": "less"}]})
    assert foresight.guess(home, limit=5) == 2
    found = page.data(home)["foresight"]
    same, missed = found["recent"]
    assert missed["quote"] == "bind it properly 10" and missed["did"] == "Chose to sew."
    assert missed["from"] == [{"id": entry, "title": "Would rather fix the cause"}]
    assert (missed["topic"], missed["missed"], same["missed"]) == ("a cracked spine", "more", None)
    assert found["missed"] == {"more": 1, "less": 0, "other": 0, "unsorted": 0}


def lesson(home, record_id, title, *, scope="skill:s", history=()):  # noqa: F811
    record = make_behavior(scope, record_id)
    record.set_display_title(title, origin="owner", actor="human")
    for event, payload in history:
        record.append_history(event, payload)
    path = home / "skills" / "s" / "resolved" / f"{record_id}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    record.write(path)


def applied(home, case, verb, state="applied"):  # noqa: F811
    cases.receipt(home, case, {"sheet": "a.yaml", "items": [{"n": 1, "id": "lrn-08ed825b", "verb": verb, "state": state}]})


def test_a_decision_is_told_from_what_was_recorded(home, tmp_path):  # noqa: F811
    entry = add(home, *seed(home), **ACTS)
    leaned = {"dependencies": {"user_model": [f"{entry}@r1"]}}
    decision = {"because": "b", "confidence": "settled"}

    def case(outcome, verb=None, **kw):
        return _record(tmp_path, home, outcome=outcome, decision={**decision, "verb": verb or outcome}, **leaned, **kw)

    (home / "cases" / "runs").mkdir(parents=True, exist_ok=True)
    routed, elsewhere, refused = case("route", run_id="abc123"), case("route"), case("reject")
    moved, unapplied, kept = case("rehome"), case("defer"), case("no-action", "confirm-held")
    (home / "cases" / "runs" / "abc123.json").write_text(json.dumps({"attention_effects": [
        {"case": routed, "lesson": "lrn-08ed825b", "verb": "route", "destination": "skill-md"},
        {"case": "case-00000000", "lesson": "lrn-08ed825b", "verb": "route", "destination": "hook"}]}))
    for c, verb, state in ((routed, "route", "applied"), (elsewhere, "route", "applied"), (refused, "reject", "refused"),
                           (moved, "rehome", "applied")):
        applied(home, c, verb, state)
    lesson(home, "lrn-08ed825b", "Bind it properly", history=[
        ("moved", {"from": "user", "to": "skills/binding", "by": "steward", "case": moved})])
    (shown,) = page.data(home)["groups"][0]["items"]
    told = {d["case"]: d["decided"] for d in shown["used"]["decisions"]}
    the = 'the lesson "Bind it properly"'
    assert told == {
        routed: f"put {the} into the s skill", elsewhere: f"put {the} to use",
        refused: f"decided to turn down {the}, but that was not carried out",
        moved: f"moved {the} to the binding skill", unapplied: f"decided to leave {the} for later",
        kept: f"confirmed that {the} still holds"}
    assert shown["used"]["count"] == 6 and len(shown["used"]["recent"]) == 5
    assert shown["used"]["decisions"][0]["about"] == "Bind it properly"


def test_a_decision_nobody_can_read_is_not_told(home):  # noqa: F811
    entry = add(home, *seed(home), **ACTS)
    folder = home / "cases" / "2026-01"
    folder.mkdir(parents=True)
    (folder / "case-00000001.md").write_text(f"no header\n- user_model: [{entry}@r1]\n")
    (shown,) = page.data(home)["groups"][0]["items"]
    (row,) = shown["used"]["decisions"]
    assert row["case"] == "case-00000001" and row["decided"] is None
