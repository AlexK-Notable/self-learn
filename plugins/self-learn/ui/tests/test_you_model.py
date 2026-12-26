"""The pages behind the findings: everything self-learn has concluded, as short
pages with an address each (``/you/model/…``). What an act does is test_you.py;
how tall the pages are is test_js_you_model.py. Everything here is invented."""

from __future__ import annotations

import html
import json
import re

import pytest

from self_learn_ui import ledger, you_links, you_model_view, you_view
from self_learn_ui.runner import FakeRunner, RunResult

import you_model_fixture as made
from test_inbox import HX, Reads, _doc, make_client


@pytest.fixture
def world(tmp_path, monkeypatch):
    state = {"model": made.full()}
    monkeypatch.setattr(ledger, "user_model", lambda home: state["model"])
    monkeypatch.setattr(ledger, "case_reason", lambda home, case: {
        "id": case, "question": "Where should the lesson about seedlings go?", "outcome": "route", "because": "The early sun burns them.", "excerpt": "raw"})
    runner = FakeRunner(RunResult(0, stdout=json.dumps({"entry": "um-a101", "message": "Noted from the verb."})))
    client, runner, _ask, _hub = make_client(tmp_path, monkeypatch, Reads(_doc()), runner=runner, enter=True)
    return client, runner, state


def words(page: str) -> str:
    """What a person reads: tags off, spaces single."""
    main = page.split("<main", 1)[1].split("</main>")[0]
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", main))).replace(" .", ".")


def links(page: str) -> set[str]:
    main = page.split("<main", 1)[1].split("</main>")[0]
    return {html.unescape(h) for h in re.findall(r'href="([^"]+)"', main)}


def walk(client) -> dict[str, str]:
    """Every page of the model that links lead to from the index, each once."""
    seen, todo = {}, [you_links.MODEL]
    while todo:
        at = todo.pop()
        same = re.sub(r"(?<=[?&])(from|at)=[^&]*&?", "", at).rstrip("?&")  # where they came from makes no other page
        if same in seen or not at.startswith(you_links.MODEL):
            continue
        page = client.get(at)
        assert page.status_code == 200, at
        seen[same] = page.text
        todo += links(page.text)
    return seen


@pytest.mark.parametrize("perspectives", [True, False])
def test_every_conclusion_is_reachable_from_the_index_and_no_page_folds(world, perspectives):
    client, _runner, state = world
    state["model"] = made.full(perspectives=perspectives)
    state["model"]["argued"] = [made.argued()]
    made.ended(state["model"])
    pages = walk(client)
    gone = {b["id"]: b["title"] for b in state["model"]["dropped"]} | {i: b["title"] for i, b in state["model"]["past"].items()}
    assert len(gone) == 3
    for entry, title in {**made.conclusions(state["model"]), **gone}.items():
        assert title in words(pages[you_links.conclusion(entry)]), entry
    for name in you_links.PARTS:
        assert you_links.part(name) in pages, name
    for at, page in pages.items():
        assert "<details" not in page.split("<main", 1)[1].split("</main>")[0], at


def test_the_index_lists_the_perspectives_and_shows_what_goes_with_the_chosen_one(world):
    client, _runner, state = world
    first = words(client.get("/you/model").text)
    model = state["model"]
    assert all(p["title"] in first for p in model["principles"])
    # The first is chosen: what goes with it, where it stops, and self-learn's sentence for each.
    assert "10 conclusions that go with it" in first and "1 conclusion where it stops: an exception to it" in first and "Both are about the beds by the shed" in first
    assert model["groups"][0]["items"][0]["title"] in first and model["groups"][2]["items"][0]["title"] not in first
    alone = words(client.get("/you/model?open=none").text)
    assert "Self-learn has not tied these to any of your perspectives." in alone and "They are about the weather." in alone
    # One that the read ties to nothing and does not explain is still there.
    assert model["groups"][-1]["items"][-1]["title"] in alone
    # Without perspectives: how they decide, and the subjects.
    state["model"] = made.full(perspectives=False)
    plain = client.get("/you/model").text
    assert "How you decide" in plain and all(g["label"] in plain for g in state["model"]["groups"])
    assert state["model"]["groups"][2]["items"][0]["title"] in words(client.get("/you/model?open=words").text)
    assert client.get("/you/model?open=no-such").status_code == 200


def test_a_conclusion_s_page_says_both_sides_in_its_own_words(world):
    client, _runner, state = world
    b = next(b for b in state["model"]["groups"][0]["items"] if len(b["acted_against"]["moments"]) > 1 and b["used"]["count"] > 3)
    n, m = len(b["acted_on"]["moments"]), len(b["acted_against"]["moments"])
    page = client.get(f"/you/model/{b['id']}")
    text = words(page.text)
    assert f"{n} times you {b['acted_on']['phrase']}" in text and f"{m} times you {b['acted_against']['phrase']}" in text
    assert '<svg class="pie' in page.text
    assert page.text.count('class="said-row"') == n
    other = client.get(f"/you/model/{b['id']}?side=against").text
    assert other.count('class="said-row"') == m
    # The decisions, with what became of them in three words, and one of them in full.
    used = b["used"]
    decisions = client.get(f"/you/model/{b['id']}?show=decisions")
    text = words(decisions.text)
    assert "The steward put the lesson" in text and "What came of it is not known." in text and "whose result is not known" in text
    one = words(client.get(f"/you/model/{b['id']}?show=decisions&case={used['decisions'][0]['case']}").text)
    assert "Where should the lesson about seedlings go?" in one and "The early sun burns them." in one


def test_predictions_have_three_results_the_caveat_and_a_case_each(world):
    client, _runner, state = world
    text = words(client.get("/you/model/predictions").text)
    for said in ("13 times you chose what self-learn predicted", "6 times it was a wash", "9 times you chose something else",
                 "Self-learn put all 28 predictions into words after seeing what you chose."):
        assert said in text
    # What it got wrong is shown first; the other results are a click away.
    assert "number 27" in text and "number 0" not in text
    assert "number 1 " in words(client.get("/you/model/predictions?result=same").text)
    case = words(client.get("/you/model/predictions?case=mo-0000091b").text)
    assert "You took it down and built it anew." in case and "Self-learn has learned this since." in case
    state["model"]["foresight"]["all"][0]["blind"] = True
    assert "Self-learn put 27 of these 28 predictions into words after seeing" in words(client.get("/you/model/predictions").text)


def test_a_question_and_a_paragraph_are_read_one_at_a_time(world):
    client, _runner, state = world
    page = words(client.get("/you/model/questions?open=ask-00000003").text)
    asked = state["model"]["unsure"][3]
    assert asked["text"] in page and page.count("What made the difference?") >= 5
    assert "keep it." in page and "Say something about this" in page
    paragraphs = state["model"]["portrait"]["paragraphs"]
    second, third = (words(client.get(f"/you/model/portrait?open={you_view.part_key(p)}").text) for p in paragraphs[1:])
    paragraph = paragraphs[1]
    assert paragraph in second and paragraph not in third


def test_an_act_on_a_conclusion_shows_it_as_it_stands_now(world):
    client, runner, state = world
    model = state["model"]
    old = model["principles"][0]
    new = {**old, "id": "um-c999", "title": "Small, certain, and mine.", "standing": "yours"}
    model["principles"].pop(0)
    model["yours"].insert(0, new)
    runner.queue_result(RunResult(0, stdout=json.dumps({"entry": "um-c999", "message": "Kept in your words."})))
    out = client.post(f"/you/belief/{old['id']}/answer", data={"words": new["title"], "title": old["title"]}, headers=HX)
    # The page's address follows, so a reload shows the same conclusion.
    assert out.headers["HX-Replace-Url"] == "/you/model/um-c999"
    assert "Kept in your words." in out.text and new["title"] in out.text
    assert f'hx-post="/you/belief/{old["id"]}/restore"' in out.text


def test_a_conclusion_that_is_gone_says_what_became_of_it(world):
    client, _runner, state = world
    state["model"]["dropped"][0]["dropped_because"] = "Became: You sand once."
    for at in (f"/you/model/{state['model']['dropped'][0]['id']}", "/you/model/dropped"):
        said = words(client.get(at).text)
        assert "put this in other words: “You sand once.”" in said and "Became" not in said, at
    state["model"]["past"] = {"um-0ld1": {"id": "um-0ld1", "title": "You sand twice.", "standing": "replaced", "dropped_because": None,
                                          "now": {"id": "um-a101", "title": "You sand once.", "standing": "unreviewed"}}}
    page = client.get("/you/model/um-0ld1")
    assert page.status_code == 200 and "You sand twice." in page.text and 'href="/you/model/um-a101"' in page.text and ">Put it back<" in page.text
    missing = client.get("/you/model/um-ffff")
    assert missing.status_code == 404 and 'href="/you/model"' in missing.text


def test_an_answer_goes_to_the_question_it_was_written_under_or_nowhere(world):
    client, runner, state = world
    asked = state["model"]["unsure"]
    asked[0]["id"], asked[1]["id"] = "ask-00000001", None
    for q in (dict(asked[0]), dict(asked[1])):
        key, reads = you_view.part_key(q["text"], q["id"]), you_view.reads(q["text"])
        page = client.get(f"/you/model/questions?open={key}").text
        assert f'data-draft-key="unsure-{key}"' in page and f'name="reads" value="{reads}"' in page

        def tell() -> str:
            runner.calls.clear()
            return client.post(f"/you/unsure/{key}/tell", data={"words": "On dry days.", "reads": reads}, headers=HX).text

        assert "you-told" in tell() and runner.calls == [["user-model", "tell", "--words=On dry days.", "--json"]]
        place = next(n for n, u in enumerate(asked) if u["text"] == q["text"])
        asked[place]["text"] = "Something else now?"
        assert "Self-learn has changed this question" in tell() and runner.calls == []
        gone = asked.pop(place)
        assert "Your words are still here" in tell() and runner.calls == []
        lost = words(client.get(f"/you/model/questions?open={key}").text)
        assert "The question that link led to is not in this list now." in lost
        asked.insert(place, {**gone, "text": q["text"]})
    for no_choice in ("1", "0", "ask"):
        assert client.post(f"/you/unsure/{no_choice}/tell", data={"words": "x"}, headers=HX).status_code == 404
    # The way to talk about it is outside the form, whose words would go with it.
    form = page.split("<form")[1].split("</form>")[0]
    assert "/you/talk/start" not in form and "/you/talk/start" in page


def test_one_that_ended_long_ago_is_in_the_list_with_its_history(world):
    client, _runner, state = world
    made.ended(state["model"])
    state["model"]["dropped_total"] = 9
    page = client.get("/you/model/dropped")
    assert 'href="/you/model/um-0a1d"' in page.text and "This list has 3 of the 9 conclusions self-learn has dropped." in words(page.text)
    one = client.get("/you/model/um-0a1d").text
    said = words(one)
    assert "Self-learn no longer concludes this. In its place stands" in said and "1 decision that went by this" in said
    assert "The steward put the lesson" in said
    assert "Self-learn put this in other words after a cold week." in words(client.get("/you/model/um-0a1d?show=changes").text)
    case = client.get("/you/model/predictions?case=mo-00000900").text
    assert 'href="/you/model/um-0a1d"' in case


def test_where_predictions_are_counted_it_says_how_they_were_worded(world):
    client, _runner, state = world
    rows = state["model"]["foresight"]["all"]
    b = state["model"]["principles"][0]
    b["predictions"] = {"right": [{k: g[k] for k in ("moment", "topic", "at", "verdict")} for g in rows[:2]], "missed": []}
    rows[0]["blind"], rows[0]["from_known"], rows[0]["from_inferred"] = True, False, True
    page = words(client.get(f"/you/model/{b['id']}?show=predictions").text)
    assert "Self-learn put 1 of these 2 predictions into words after seeing what you chose." in page
    assert "Self-learn worked out afterwards that the two were linked." in page and page.count("Self-learn went by this conclusion.") == 1
    later, said = (words(client.get(f"/you/model/predictions?case={g['moment']}").text) for g in rows[:2])
    assert "Worked out afterwards" in later and "Self-learn went by" not in later and "Self-learn went by" in said
    # Only what can be seen is counted, and what was not written down is not claimed.
    state["model"]["foresight"] = {"total": 28, "same": 13, "partly": 6, "different": 9, "recent": [{**rows[1], "blind": "?"}, rows[2], rows[3]]}
    few = words(client.get("/you/model/predictions").text)
    assert "3 of the 28 predictions can be shown here." in few and "Self-learn put 2 of these 3 predictions into words after" in few
    assert "Whether self-learn put 1 of these 3 predictions into words before or after seeing what you chose was not written down." in few


def test_a_part_of_the_evidence_is_called_a_part(world):
    client, _runner, state = world
    b = state["model"]["principles"][0]
    b["used"] = {"count": 7, "recent": b["used"]["decisions"][:2] or [made._decision(n, False) for n in range(2)]}
    page = client.get(f"/you/model/{b['id']}?show=decisions").text
    assert "7 decisions that went by this" in page and "2 of the 7 decisions can be shown." in page
    case = client.get(f"/you/model/{b['id']}?show=decisions&case={b['used']['recent'][0]['case']}").text
    assert "The 2 decisions that can be shown" in case and "All 2 decisions" not in case
    b["used"] = {"count": 7}
    assert "None of the 7 decisions can be shown." in client.get(f"/you/model/{b['id']}?show=decisions").text
    # Without the conclusion's own words for a side there is no pie, and no stock legend.
    b["acted_against"] = {"moments": []}
    b["acted_on"]["phrase"] = None
    page = client.get(f"/you/model/{b['id']}").text
    n = len(b["acted_on"]["moments"])
    assert f"{n} moments fit this, from " in page and '<svg class="pie"' not in page and "speak for this" not in page
    assert "Self-learn has recorded nothing against it." in page and "Nothing you said or did speaks" not in page


def test_a_draft_that_holds_a_conclusion_is_named_and_led_to(world):
    client, _runner, state = world
    b = state["model"]["principles"][1]
    draft = {"id": "disc-0a1b2c3d", "about": {"kind": "all", "ref": None, "text": "Everything"}, "at": "2026-12-14T21:00:00Z", "state": "draft"}
    b["draft_hold"], state["model"]["discussions"] = {"held": True, "since": "2026-12-14T21:00:00Z"}, [draft]
    page = client.get(f"/you/model/{b['id']}").text
    assert "A draft with changes to this is waiting for you to apply it or not." in page and 'href="/you/talk/disc-0a1b2c3d">See the draft' in page
    assert "Talk it through" in page
    # With two drafts nothing says which one it is.
    state["model"]["discussions"].append({**draft, "id": "disc-11111111"})
    assert 'href="/you/model/conversations">See your conversations' in client.get(f"/you/model/{b['id']}").text
    state["model"]["discussions"][0]["about"] = {"kind": "entry", "ref": b["id"], "text": b["title"]}
    page = client.get(f"/you/model/{b['id']}").text
    assert 'href="/you/talk/disc-0a1b2c3d">See the draft' in page and "Changes you have not applied are waiting there." in page
    assert "One of your drafts" not in client.get(f"/you/model/{state['model']['principles'][2]['id']}").text


ODD = [None, [], {}, 7, "x"]


def _small(value):
    """The same shapes, two of each."""
    if isinstance(value, dict):
        return {k: _small(v) for k, v in value.items()}
    return [_small(v) for v in value[:2]] if isinstance(value, list) else value


def test_damage_anywhere_in_the_read_never_takes_a_page_down(world):
    """Each field of the read in turn, everywhere it is, of each other shape."""
    model = made.ended(made.full())
    model["argued"] = [made.argued()]
    model["discussions"] = [{"id": "disc-0a1b2c3d", "about": {"kind": "entry", "ref": "um-a101", "text": "x"}, "at": "2026-12-14T21:00:00Z", "state": "draft"}]
    model = _small(model)

    def fields(value, at=()):
        if isinstance(value, dict):
            for key, inner in value.items():
                yield (*at, "*" if at == ("past",) else key)
                yield from fields(inner, (*at, "*" if at == ("past",) else key))
        elif isinstance(value, list) and value:
            yield from fields(value[0], (*at, 0))

    def broken(value, at, odd):
        if not at:
            return odd
        if isinstance(value, dict):
            return {k: broken(v, at[1:], odd) if at[0] in (k, "*") else v for k, v in value.items()}
        return [broken(v, at[1:], odd) for v in value[:2]] if isinstance(value, list) else value

    seen = set(fields(model))
    assert ("discussions", 0, "state") in seen and len(seen) > 150
    for at in seen:
        for odd in ODD:
            view = you_view.build(broken(model, at, odd))
            you_model_view.nav(view)
            you_model_view.index(view, "none")
            for make in (you_model_view.portrait, you_model_view.questions, you_model_view.argued, you_model_view.conversations):
                make(view, None)
            you_model_view.predictions(view, None, None, None)
            for b in you_view._all(view)[:3] + view["dropped"][-1:]:
                for show in ("moments", "decisions", "predictions", "changes"):
                    if b["id"]:
                        you_model_view.conclusion(view, b, show=show, told={"question": odd, "because": odd, "excerpt": odd, "confidence": odd})
    client, _runner, state = world
    state["model"] = model
    model["discussions"][0]["state"] = []
    assert client.get("/you/model").status_code == 200


def test_predictions_that_do_not_add_up_or_cannot_be_talked_about_are_still_told(world):
    client, _runner, state = world
    row = state["model"]["foresight"]["all"][0]
    state["model"]["foresight"] = {"total": 1}
    page = words(client.get("/you/model/predictions").text)
    assert "How it came out could not be read." in page and "0 times" not in page and "None of this can be shown" in page
    row.update(moment=None, guessed=None)
    state["model"]["foresight"] = {"total": 1, "all": [row]}
    listed = client.get("/you/model/predictions").text
    assert "1 time you chose what self-learn predicted" in words(listed)
    href = html.unescape(re.search(r'href="(/you/model/predictions\?case=row-[^"]+)"', listed)[1])
    one = client.get(href).text
    assert "You took it down and built it anew." in one and "This was not written down." in one and "/you/talk/start" not in one


def test_the_case_file_and_another_try_are_a_step_from_a_decision(world, monkeypatch):
    client, _runner, state = world
    b = next(b for b in state["model"]["principles"] if b["used"]["count"])
    at = f"/you/model/{b['id']}?show=decisions&case={b['used']['decisions'][0]['case']}"
    told = {"id": "x", "question": "Does case-1a2b3c4d go with um-a102?", "because": "", "confidence": "high", "excerpt": "# Case\nLine two"}
    monkeypatch.setattr(ledger, "case_reason", lambda home, case: {**told, "id": case})
    page = client.get(at).text
    title = state["model"]["principles"][1]["title"].rstrip(".")
    assert f"Does a decision go with “{title}”?" in words(page) and "The agent did not write a reason down." in page
    link = html.unescape(re.search(r'<a href="([^"]+)">The case file, as the agent wrote it', page)[1])
    assert "# Case\nLine two" in client.get(link).text
    monkeypatch.setattr(ledger, "case_reason", lambda home, case: (_ for _ in ()).throw(ledger.ReadFailed("busy")))
    failed = client.get(at).text
    assert "could not be read just now" in failed and f'<a href="{html.escape(at)}">Try again</a>' in failed


def test_no_id_is_left_in_a_sentence_and_theirs_are_left_alone():
    titles = {"um-a102": "You water at dawn."}
    for said, reads in {
            "As um-a102@r3 says.": "As “You water at dawn” says.", "See decision case-1a2b3c4d and lrn-0a1b2c3d.": "See decision and a lesson.",
            "It held (case-1a2b3c4d, mo-0000001a) twice.": "It held twice.", "In case-by-case order, um-ffff.": "In case-by-case order, another conclusion."}.items():
        assert you_view.in_words(said, titles) == reads
    kept = {"id": "um-a102", "refs": ["um-a102@r3"], "quote": "why case-1a2b3c4d?"}
    shown = you_view.in_words(kept, titles)
    assert {k: shown[k] for k in kept} == kept and you_view.original(shown) == kept


def test_the_words_name_who_did_what(world):
    client, _runner, state = world
    pages = {at: words(page) for at, page in walk(client).items()}

    def saying(said: str) -> list[str]:
        return [at for at, page in pages.items() if said in page]

    for said in ("It does so", "what it writes", "what it has concluded", "It has dropped", "Nothing you said or did speaks", "an exception to it. It", "principle"):
        assert saying(said) == [], said
    index = pages["/you/model"]
    assert "Your perspectives are numbered: when two of them pull different ways, the one higher up usually wins." in index
    assert "Conclusions without a perspective yet" in index and saying("You can still choose") == []
    # Two kinds of conversation: only one about a finding waits for a draft to be applied.
    assert "Self-learn reads what you say there on a following night" in index and saying("nothing in it changes") == []
    state["model"]["discussions"] = [{"id": "disc-0a1b2c3d", "about": {"kind": "all", "text": "x"}, "at": "2026-12-14T21:00:00Z", "state": "talk"}]
    talks = words(client.get("/you/model/conversations").text)
    assert "Self-learn reads your side of a conversation on a following night" in talks and "A conversation about a finding changes nothing until then." in talks
    moment = client.get("/you/model/um-a101").text
    assert '<span class="said-by">You said</span>' in moment
    state["model"]["unsure"] = []
    assert "Self-learn has no open questions" in client.get("/you/model/questions").text


def test_the_way_back_is_the_list_and_the_row_they_came_from(world):
    client, _runner, state = world
    model = state["model"]
    first, second = model["perspectives"][:2]
    both = first["supports"][3]
    second["supports"].append(dict(both))  # it goes with two
    for p in (first, second):
        href = f"/you/model/{both['id']}?from={p['id']}"
        assert f'href="{href}"' in client.get(f"/you/model?open={p['id']}").text
        for at in (href, f"/you/model/{both['id']}?show=decisions&from={p['id']}"):
            back = html.unescape(client.get(at).text.split('class="one-where"><a href="')[1].split('"')[0])
            assert back == f"/you/model?open={p['id']}&at={both['id']}"
        row = next(r for r in client.get(back).text.split("<li ") if f"/you/model/{both['id']}?" in r and "data-conclusion" in r)
        assert row.startswith('class="row" data-fit-whole data-here')
    # A list it is not in is no way back.
    assert "open=um-a103" not in client.get(f"/you/model/{both['id']}?from=um-a103").text.split('class="one-where"')[1].split("</p>")[0]


# ------------------------------------------------- nothing is chosen for them


@pytest.mark.parametrize("name", ["questions", "portrait"])
def test_nobody_answers_what_they_did_not_choose(world, name):
    """No selection, an empty one, one that is gone and a place in the list from an
    old link: the list alone, and why, but never the first of it to answer."""
    client, _runner, state = world
    shown = {"questions": you_view.part_key(state["model"]["unsure"][0]["text"], state["model"]["unsure"][0]["id"]),
             "portrait": you_view.part_key(state["model"]["portrait"]["paragraphs"][0])}[name]
    at = f"/you/model/{name}"
    chosen = client.get(f"{at}?open={shown}").text
    assert "/you/talk/start" in chosen and "model-lost" not in chosen
    for asked, says in (("", None), ("?open=", None), ("?open=text-000000000000", "is not in this list now"), ("?open=2", "only a place in the list")):
        page = client.get(at + asked).text
        assert f"{at}?open={shown}" in links(page), asked
        assert "/you/talk/start" not in page and "/tell" not in page and 'aria-current="true"' not in page and "model-picked" not in page, asked
        assert ("model-lost" in page) is bool(says) and (says or "") in words(page) and "rewritten" not in words(page), asked


def test_words_do_not_go_where_nobody_can_tell_which_question_is_meant(world):
    client, runner, state = world
    first = state["model"]["unsure"][0]
    twin = {"id": None, "text": "More seeds?", "beliefs": [], "moments": [{"situation": "In the spring.", "quote": "yes", "at": "2026-11-02T10:00:00Z"}]}
    other = {**twin, "moments": [{"situation": "In the autumn.", "quote": "no", "at": "2026-11-03T10:00:00Z"}]}
    cannot = "Self-learn cannot tell these questions apart yet."

    def refused(key, text):
        for act, data in ((f"/you/unsure/{key}/tell", {"words": "Yes."}), ("/you/talk/start", {"about": "unsure", "ref": key})):
            answer = client.post(act, data={**data, "reads": you_view.reads(text)}, headers=HX)
            assert cannot in answer.text and "HX-Redirect" not in answer.headers and runner.calls == [], act

    state["model"]["unsure"] = [first, twin, other]
    listed = client.get("/you/model/questions").text
    hrefs = [h for h in dict.fromkeys(html.unescape(x) for x in re.findall(r'href="([^"]+)"', listed)) if "open=text-" in h]
    assert len(hrefs) == 2  # each can still be read
    for href, when in zip(hrefs, ("In the spring.", "In the autumn.")):
        page = client.get(href).text
        assert when in page and cannot in words(page) and "/you/talk/start" not in page and "/tell" not in page
    refused(you_view.part_key("More seeds?"), "More seeds?")
    # A row that is damaged: the command may count it or not, so what follows has no sure place.
    third = {**twin, "id": "ask-00000077", "text": "Fewer pots?"}
    state["model"]["unsure"] = [first, None, third]
    page = client.get("/you/model/questions?open=ask-00000077").text
    assert "Fewer pots?" in page and cannot in words(page) and "/you/talk/start" not in page and "/tell" not in page
    refused("ask-00000077", "Fewer pots?")
    # What stands before it is as sure as ever.
    runner._default = RunResult(0, stdout=json.dumps({"discussion": "disc-0a1b2c3d"}))
    client.post("/you/talk/start", data={"about": "unsure", "ref": first["id"], "reads": you_view.reads(first["text"])}, headers=HX)
    assert runner.calls == [["user-model", "discuss", "start", "--about", "unsure", "--ref=0", "--json"]]


def test_what_they_edit_or_send_is_as_it_was_written(world):
    """The nouns for ids are for reading. What is put in a box, or posted, is the original."""
    client, _runner, state = world
    b, own = state["model"]["principles"][0], state["model"]["yours"][0]
    b["title"] = "Please preserve case-1a2b3c4d in the log."
    page = client.get(f"/you/model/{b['id']}").text
    assert re.search(r"<textarea[^>]*>([^<]*)</textarea>", page)[1] == b["title"]
    assert set(re.findall(r'name="title" value="([^"]*)"', page)) == {b["title"]}
    assert "<h1>Please preserve a decision in the log.</h1>" in page
    # What is said to them of it afterwards is for reading again.
    state["model"]["argued"] = [{**made.argued(), "was": "Keep case-1a2b3c4d."}]
    page = client.get("/you/model/changed").text
    assert json.loads(html.unescape(re.search(r"chal-0a1b2c3d/back[^>]*hx-vals='([^']*)'", page)[1])) == {"title": "Keep case-1a2b3c4d."} and '<p class="changed-was">Keep a decision.</p>' in page
    state["model"]["argued"] = []
    after = client.post("/you/argued/chal-0a1b2c3d/fair", data={"title": "Keep case-1a2b3c4d."}, headers=HX).text
    assert "About “Keep a decision.”" in after
    # Their own words stay theirs on the page too.
    own["title"] = "I look at case-1a2b3c4d myself."
    assert f"<h1>{own['title']}</h1>" in client.get(f"/you/model/{own['id']}").text


def test_every_place_to_begin_a_conversation_says_what_it_does(world):
    client, _runner, state = world
    state["model"]["argued"] = [made.argued()]
    question, paragraph = state["model"]["unsure"][0], state["model"]["portrait"]["paragraphs"][0]
    for at in ("/um-a102", f"/questions?open={question['id']}", f"/portrait?open={you_view.part_key(paragraph)}", "/predictions?case=mo-0000091b", "/changed"):
        page = client.get(f"/you/model{at}").text
        assert "Talk it through" in page, at
        assert "When you talk this through, self-learn reads what you say the next night" in page and "unless a draft is waiting. Only a conversation about a finding waits" in page, at


def test_totals_and_rows_that_cannot_both_be_right_are_told(world):
    client, _runner, state = world
    row = state["model"]["foresight"]["all"][-1]
    assert row["verdict"] == "different"
    told = "The totals self-learn gave do not match these predictions"
    for given in ({"total": 1, "same": 1, "all": [row]}, {"total": 5, "same": 5, "recent": [row]}):
        state["model"]["foresight"] = given
        page = client.get("/you/model/predictions").text
        assert told in page and "1 time you chose something else" in words(page) and f"case={row['moment']}" in page
    state["model"]["foresight"] = {"total": 5, "same": 4, "different": 1, "recent": [row]}
    assert told not in client.get("/you/model/predictions").text


def test_the_way_back_is_to_any_list_it_has_a_row_in(world):
    client, _runner, state = world
    model = state["model"]
    first, second = model["perspectives"][:2]
    tie = {**first["supports"][0], "id": model["groups"][0]["items"][3]["id"]}
    assert any(t["id"] == tie["id"] for t in first["supports"])
    second["stretches"] = [tie]  # loosely, beside a firm one
    assert f"/you/model/{tie['id']}?from={second['id']}" in links(client.get(f"/you/model?open={second['id']}").text)
    page = client.get(f"/you/model/{tie['id']}?from={second['id']}").text
    assert f'class="one-where"><a href="/you/model?open={second["id"]}&amp;at={tie["id"]}"' in page


def test_the_words_around_a_conversation_and_a_count(world):
    client, _runner, state = world
    model = state["model"]
    model["discussions"] = [{"id": "disc-0a1b2c3d", "about": {"kind": "entry", "ref": "um-a102", "text": "From case-a1b2c3d4 on."}, "at": "2026-12-14T21:00:00Z", "state": "talk"}]
    listed = words(client.get("/you/model/conversations").text)
    assert "From a decision on." in listed and "case-a1b2c3d4" not in listed
    guess = model["foresight"]["all"][0]
    model["principles"][0]["predictions"] = {"right": [{k: guess[k] for k in ("moment", "topic", "situation", "at", "verdict")}], "missed": []}
    page = words(client.get("/you/model/um-a101").text)
    assert "Predictions linked to this" in page and "1 prediction" not in page
    assert "Self-learn put this prediction into words" in words(client.get("/you/model/um-a101?show=predictions").text)
    model["portrait"] = None
    assert "What self-learn has concluded so far is under" in words(client.get("/you/model/portrait").text)
    for ties in (model["perspectives"], None):  # the old link to what was noticed besides
        model["perspectives"] = ties
        assert f'<h2 id="open-h">{model["groups"][0]["label"]}</h2>' in client.get("/you/model?open=noticed").text
