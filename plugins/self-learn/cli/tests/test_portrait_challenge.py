"""Arguing against something the person settled (S-255, 02 §3a.16).

What would hurt: a confirmed line moving on thin or old evidence, or without
being heard; a won case nobody is told about; a put-back that does not hold;
or a lost case argued again every night."""

from __future__ import annotations

import pytest

from self_learn import cli, settings, user_model
from self_learn.portrait import challenge, distil, moments, page, places, view
from test_portrait import ACTS, home, model, proposal, seed  # noqa: F401  (home is a fixture)

ARGUED = {"argument": "You patch now, every time.", "for_keeping": "It was a busy month."}
NEW = {"title": "You would rather patch", "because": "You have patched since spring.", "limits": None,
       "acted_on": ACTS["acted_against"], "acted_against": ACTS["acted_on"]}


def later(home, n, start, *, month="09", talks=3, gap=4, year="2099"):  # noqa: F811
    """*n* quotes from *talks* conversations, *gap* days apart, after anything settled today."""
    rows = [{"op": "moment", "id": f"mo-{start + i:08x}", "at": f"{year}-{month}-{1 + i * gap:02d}T10:00:00.000Z",
             "ref": f"transcript:{i % talks}0000000-1111-4111-8111-111111111111#L1", "uuid": f"v{start + i}",
             "project": "folio", "quote": f"just patch it {start + i}", "picked": None, "situation": "A spine cracked.",
             "shows": "Patches.", "mood": "plain", "call": None} for i in range(n)]
    moments.append(home, moments.path(home), rows, subject="later")
    return [r["id"] for r in rows]


@pytest.fixture
def confirmed(home, monkeypatch):  # noqa: F811
    ids = seed(home)
    model(monkeypatch, proposal(ids, portrait=["You fix things once.", "You like linen."]))
    distil.distil(home)
    entry = page.data(home)["principles"][0]["id"]
    page.answer(home, entry, verdict="right")
    return home, entry


def night(entry, *cases, **extra):
    return {"changes": [], "order": [entry] if entry else [], "portrait": ["You fix things once.", "You like linen."],
            "unsure": [], "cases": list(cases), **extra}


def case(against, ids, instead=NEW):
    return {"against": against, "instead": instead, "moments": ids, **ARGUED}


def titles(home):  # noqa: F811
    return [p["title"] for p in page.data(home)["principles"]]


@pytest.mark.parametrize("n, kw", [(4, {}), (6, {"talks": 2}), (6, {"gap": 0}), (6, {"gap": 2}), (6, {"year": "2026", "month": "02"})],
                         ids=["few", "two talks", "one day", "ten days", "before they settled it"])
def test_too_little_is_never_heard(confirmed, n, kw):
    home, entry = confirmed
    ids = later(home, n, 50, **kw)
    known = moments.load(home).moments
    containers = user_model.show(home)["containers"]
    assert any("not enough" in w for w in challenge.faults(home, night(entry, case(entry, ids)), containers, known))
    assert challenge.brief(home, containers, known) == ""
    enough = later(home, 6, 90)  # the same case with enough behind it has no fault
    assert challenge.faults(home, night(entry, case(entry, enough)), containers, moments.load(home).moments) == []


def test_a_won_case_changes_it_and_they_can_put_it_back_for_good(confirmed, monkeypatch):
    home, entry = confirmed
    ids = later(home, 6, 50)
    prompts = model(monkeypatch, night(entry, case(entry, ids)), {"verdict": "changes", "why": "Six times since, you patched."})
    assert distil.distil(home)["argued"] == 1
    assert f"{entry}" in prompts[0].split("WHAT THEY SETTLED")[1] and "just patch it 50" in prompts[1]
    assert "bind it properly 1" in prompts[1] and "It was a busy month." in prompts[1]
    assert titles(home) == ["You would rather patch"]
    shown = page.data(home)["argued"][0]
    assert shown["was"] == "You would rather fix the cause" and shown["now"] == "You would rather patch"
    assert shown["why"] == "Six times since, you patched." and len(shown["moments"]) == 6
    assert page.data(home)["principles"][0]["standing"] == "unreviewed"

    replacement = page.data(home)["principles"][0]["id"]
    page.restore(home, shown["id"])
    assert titles(home) == ["You would rather fix the cause"] and page.data(home)["argued"] == []
    assert page.data(home)["argued_past"] == [{
        "id": shown["id"], "at": shown["at"], "was": shown["was"], "upheld": True,
        "answered": "put back", "why": "Six times since, you patched.",
    }]
    assert places.ids(view.portrait(home)["order"]) == [replacement, entry]
    containers, known = user_model.show(home)["containers"], moments.load(home).moments
    settled = challenge.settled(containers, {}, set(), [])[entry]
    assert settled["since"] == containers["F"][0]["confirmed_at"]


def test_a_lost_case_leaves_it_and_needs_more_to_come_back(confirmed, monkeypatch):
    home, entry = confirmed
    ids = later(home, 6, 50)
    model(monkeypatch, night(entry, case(entry, ids)), {"verdict": "stays", "why": "One busy month."})
    distil.distil(home)
    assert titles(home) == ["You would rather fix the cause"] and page.data(home)["argued"] == []
    (past,) = page.data(home)["argued_past"]
    assert past["upheld"] is False and past["answered"] is None and past["why"] == "One busy month."
    known, containers = moments.load(home).moments, user_model.show(home)["containers"]
    assert "One busy month." in challenge.brief(home, containers, known)
    assert any("argued before" in w for w in challenge.faults(home, night(entry, case(entry, ids)), containers, known))
    more = ids + later(home, 3, 70, month="11")
    assert challenge.faults(home, night(entry, case(entry, more)), containers, moments.load(home).moments) == []


@pytest.mark.parametrize("reply", ["not json", {"verdict": "changes"}, {"verdict": "CHANGES maybe", "why": "x"}])
def test_an_unclear_hearing_never_changes_it(confirmed, monkeypatch, reply):
    home, entry = confirmed
    model(monkeypatch, night(entry, case(entry, later(home, 6, 50))), reply)
    distil.distil(home)
    assert titles(home) == ["You would rather fix the cause"]


def test_an_ordinary_change_still_cannot_touch_it(confirmed, monkeypatch):
    home, entry = confirmed
    ids = later(home, 6, 50)
    drop = night(entry, order=[], changes=[{"do": "drop", "id": entry, "why": "patches now"}])
    prompts = model(monkeypatch, drop, night(entry))
    distil.distil(home)
    assert "stays as it is" in prompts[1] and titles(home) == ["You would rather fix the cause"] and ids


@pytest.mark.parametrize("first, then", [("not-me", "put back"), ("right", "not-me")])
def test_a_case_they_answer_while_it_is_heard_is_dropped(confirmed, monkeypatch, first, then):
    """Also when the day they settled it stays the same. That takes a moment dated ahead, as here:
    a case needs two weeks of moments since that day, so an answer of today moves it."""
    home, entry = confirmed
    page.answer(home, entry, verdict=first)
    ids, real = later(home, 6, 50), challenge.answer

    def hearing(*a, **kw):
        page.restore(home, entry) if then == "put back" else page.answer(home, entry, verdict="not-me")
        return real(*a, **kw)

    monkeypatch.setattr(challenge, "answer", hearing)
    prompts = model(monkeypatch, night(entry if first == "right" else None, case(entry, ids)), {"verdict": "changes", "why": "You do, now."})
    assert distil.distil(home)["argued"] == 0 and len(prompts) == 2
    assert titles(home) == (["You would rather fix the cause"] if then == "put back" else [])


def test_what_they_said_is_not_them_can_return_and_be_turned_down_again(confirmed, monkeypatch):
    home, entry = confirmed
    page.answer(home, entry, verdict="not-me")
    model(monkeypatch, night(None, case(entry, later(home, 6, 50))), {"verdict": "changes", "why": "You do, now."})
    distil.distil(home)
    assert titles(home) == ["You would rather patch"]
    page.restore(home, page.data(home)["argued"][0]["id"])
    assert titles(home) == []
    not_them, _replaced = distil._refused(user_model.show(home)["containers"])
    assert not_them == {"You would rather fix the cause", "You would rather patch"}


@pytest.mark.parametrize("fair, kept", [(True, "You like wool."), (False, "You like linen.")])
def test_a_paragraph_they_settled(confirmed, monkeypatch, fair, kept):
    home, entry = confirmed

    def pin(containers):
        doc = view.portrait(home)
        doc.update(kept=["You like linen."], kept_at={"You like linen.": "2026-02-01"})
        view.portrait_path(home).write_text(__import__("json").dumps(doc))

    user_model.revise(home, pin, by="human", message="test", also=lambda _n: {})
    ids = later(home, 6, 50)
    model(monkeypatch, night(entry, case("You like linen.", ids, "You like wool.")), {"verdict": "changes", "why": "Wool since."})
    distil.distil(home)
    assert view.portrait(home)["portrait"] == ["You fix things once.", "You like wool."]
    found = page.data(home)["argued"][0]["id"]
    (page.answer(home, found, verdict="right") if fair else page.restore(home, found))
    doc = view.portrait(home)
    assert doc["portrait"] == ["You fix things once.", kept] and doc["kept"] == [kept] and doc["kept_at"][kept] > "2026-02-01"
    assert page.data(home)["argued"] == []


def test_only_the_person_answers_a_case(confirmed, monkeypatch, capsys):
    home, entry = confirmed
    model(monkeypatch, night(entry, case(entry, later(home, 6, 50))), {"verdict": "changes", "why": "Yes."})
    distil.distil(home)
    found = page.data(home)["argued"][0]["id"]
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    monkeypatch.setattr(settings, "agent_caller", lambda: True)
    assert cli.main(["user-model", "restore", found]) != 0 and "Only the person" in capsys.readouterr().err
    assert titles(home) == ["You would rather patch"]
    monkeypatch.setattr(settings, "agent_caller", lambda: False)
    assert cli.main(["user-model", "answer", found, "--verdict", "right"]) == 0
    assert page.data(home)["principles"][0]["standing"] == "confirmed" and page.data(home)["argued"] == []


def test_a_case_brings_the_new_lines_phrases(confirmed, monkeypatch):
    home, entry = confirmed
    ids = later(home, 6, 50)
    known, containers = moments.load(home).moments, user_model.show(home)["containers"]
    bare = {k: v for k, v in NEW.items() if k != "acted_on"}
    assert any("acted_on is needed" in w for w in challenge.faults(home, night(entry, case(entry, ids, bare)), containers, known))
    model(monkeypatch, night(entry, case(entry, ids)), {"verdict": "changes", "why": "Yes."})
    assert distil.distil(home)["fit"]["judged"] == 6
    (shown,) = page.data(home)["principles"]
    assert (shown["acted_on"]["phrase"], shown["acted_against"]["phrase"]) == (NEW["acted_on"], NEW["acted_against"])


def test_a_case_for_the_same_line_leaves_out_what_was_taken_off_it(confirmed, monkeypatch):
    home, entry = confirmed
    off, *ids = later(home, 6, 50)

    def judged(containers):
        containers["F"][0]["judged"] = [off]

    user_model.revise(home, judged, by="distiller", message="seed")
    same = {**NEW, "title": "You would rather fix the cause.", "limits": "Except for toys"}
    known, containers = moments.load(home).moments, user_model.show(home)["containers"]
    assert any("not enough" in w for w in challenge.faults(home, night(entry, case(entry, [off, *ids[1:]], same)), containers, known))
    model(monkeypatch, night(entry, case(entry, [off, *ids], same)), {"verdict": "changes", "why": "Yes."})
    distil.distil(home)
    (new,) = [e for e in user_model.show(home)["containers"]["F"] if e["status"] == "CURRENT"]
    assert new["id"] != entry and new["moments"] == ids and user_model.taken_off(new) == [off]
