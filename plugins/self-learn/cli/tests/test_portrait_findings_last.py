"""What ends a finding, and what only has it checked again (02 §3a.20). Every
night here writes nothing new, so a finding that ends leaves the page empty."""

import pytest

from self_learn import user_model
from self_learn.portrait import discuss, findings, findings_write, foresight, moments, outcomes
from self_learn.portrait.call import CallFailed
from test_portrait_findings_write import A, AGAINST, FOR, LATE, MISS, NOW, checks, offer, world  # noqa: F401

NEW = "um-3c4d"
COUNTED = "The steward went by it in {count:c} decisions."
UNKNOWN = "What came of the last one is not known."


@pytest.fixture
def stands(world, monkeypatch):  # noqa: F811
    """One finding is on the page, and the week has no writing run left."""
    def put(given):
        world.write(given)
        assert world.night()["kept"] == 1
        monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_RUNS_PER_WEEK", "0")
        world.sessions.sent.clear()
        world.next_night()
        return world.one()
    return put


def by_decisions(**rule):
    given = offer(lead=COUNTED)
    given["sets"]["c"]["rule"] = {"of": A, **rule}
    return given


def decision(world, n=2):  # noqa: F811
    return outcomes.decisions(world.home)[n]


def ended(world):  # noqa: F811
    return world.book().closed(world.one()) == "evidence"


def fold(world, monkeypatch, **more):  # noqa: F811
    """The rethink brings the conclusion together with another in a new one."""
    held = user_model.show(world.home)["containers"]
    new = {**world.entry, "id": NEW, "title": "You try it dry, whatever the size.", "against": [*AGAINST, LATE], **more}
    world.entry.update(status="LAPSED", changed_condition=f"consolidated-into:{NEW}", joined_because="They say the same.", lapsed_at="2026-12-26")
    monkeypatch.setattr(user_model, "show", lambda home: {"containers": {**held, "D": [new]}})
    return new


# ----------------------------------------------------------------- a result that came in


@pytest.mark.parametrize("faulted", [False, True], ids=["it still holds", "it does not"])
def test_a_decision_that_got_its_result_has_the_finding_checked(world, stands, faulted):  # noqa: F811
    stands(by_decisions())
    decision(world)["result"] = "stood"
    opened = findings.page(world.home)["open"]
    assert opened["on_page"] and "has a new result" in opened["changed"]
    if faulted:
        checks(world, ["You skip the test fit"])
    done = world.night()
    assert ended(world) is faulted and world.one()["version"] == (1 if faulted else 2)
    assert world.sessions.kinds == (["text", "repair", "text"] if faulted else ["text"]) and done["problem"] is None
    assert bool(findings.page(world.home)["findings"]) is not faulted


@pytest.mark.parametrize("result", ["stood", "not known"], ids=["it left the set", "it did not"])
def test_a_decision_that_left_the_set_ends_it(world, stands, result):  # noqa: F811
    stands(by_decisions(result="not known"))
    decision(world)["result"] = result
    world.night()
    assert ended(world) is (result == "stood") and world.sessions.kinds == []


@pytest.mark.parametrize("cured", ["mended", "as it was", "no answer", "no login", "no calls"])
def test_a_sentence_that_a_result_made_untrue_is_mended_or_ends_it(world, stands, monkeypatch, cured):  # noqa: F811
    given = by_decisions()
    given["text"]["consequence"] = UNKNOWN
    row = stands(given)
    decision(world)["result"] = "stood"
    checks(world, ["is not known"])

    def repair(prompt):
        reply = world.sessions.repair(prompt)
        if cured == "mended":
            reply["findings"][0]["text"]["consequence"] = "The last one stood."
        return reply
    world.sessions.does["repair"] = {"no answer": CallFailed("Not the JSON."),
                                     "no login": CallFailed("No login.", environment=True)}.get(cured, repair)
    if cured == "no calls":
        monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_CALLS_PER_NIGHT", "3")
        bookings = findings_write._Bookings(world.home)
        for _ in range(2):
            bookings.book({"night": findings_write.SPAN})
    done = world.night()
    assert ("repair" in world.sessions.kinds) is (cured != "no calls")
    assert done["checked"][row["id"]]["result"] == ("kept" if cured == "mended" else "withdrawn")
    assert ended(world) is (cured != "mended")
    if cured == "mended":
        opened = findings.page(world.home)["open"]
        assert opened["consequence"] == "The last one stood." and opened["version"] == 2
        assert opened["changed"] == (f"A decision made from this conclusion has a new result since {moments.day_words(NOW)}. "
                                     f"This finding was brought up to date on {moments.day_words(NOW)}.")
        assert findings.path(world.home).read_text().count('"op": "finding"') + findings.path(world.home).read_text().count('"op":"finding"') == 2


def test_a_version_that_reads_the_same_is_not_said_to_be_new(world, stands):  # noqa: F811
    stands(offer(lead="You went on without one."))
    decision(world)["result"] = "stood"  # no set of it counts this one
    world.night()
    assert world.one()["version"] == 2 and findings.page(world.home)["open"]["changed"] is None


@pytest.mark.parametrize("faulted", [False, True], ids=["it still holds", "it does not"])
def test_a_prediction_whose_outcome_came_in_has_the_finding_checked(world, stands, monkeypatch, faulted):  # noqa: F811
    waits = {"moment": "mo-000000cd", "at": "2026-12-21T12:00:00Z", "verdict": "different", "topic": "the vice",
             "guessed": "You would wait.", "did": "You went on.", "situation": "A vice was loose."}
    rows = [*foresight.rows(world.home), waits]
    monkeypatch.setattr(foresight, "rows", lambda home: rows)
    given = offer(lead="You went on without one.")
    given["sets"]["e"] = {"kind": "predictions", "rule": {"chosen": True, "from": {"verdict": "different"}}, "ids": [MISS]}
    given["exhibits"].append({"kind": "cases", "sets": ["e"]})
    stands(given)
    waits["outcome"] = {"kind": "kept", "at": NOW, "counted": [], "text": "The vice was for that day."}
    assert "outcome" in findings.page(world.home)["open"]["changed"]
    if faulted:
        checks(world, ["You went on without one"])
    world.night()
    assert ended(world) is faulted and world.sessions.kinds[0] == "text"


# ------------------------------------------------------------------ a conclusion that was folded


def test_a_finding_follows_a_conclusion_into_the_one_it_became(world, stands, monkeypatch):  # noqa: F811
    given = offer(lead="In {share:r} you skipped it. You hold {title:%s}" % A)
    first = stands(given)
    new = fold(world, monkeypatch)
    opened = findings.page(world.home)["open"]
    assert opened["on_page"] and "brought together with another" in opened["changed"] and opened["lead"] == first["shown"]["lead"]
    world.night()
    row = world.one()
    assert not ended(world) and row["version"] == 2 and list(row["rests_on"]) == [NEW]
    assert row["shown"]["exhibits"][0]["name"] == new["title"] and new["title"] in row["shown"]["lead"]
    assert row["shown"]["exhibits"][0]["slices"][1]["n"] == len(AGAINST) + 1
    asked = world.sessions.prompt("rows")
    assert world.sessions.kinds == ["rows", "text"] and LATE in asked and AGAINST[0] not in asked
    world.sessions.sent.clear()
    world.next_night()
    world.night()
    assert world.sessions.kinds == [] and findings.changes(findings.stock(world.home), row) == ([], [])


@pytest.mark.parametrize("undercut", ["dropped", "a moment left", "its decisions are counted", "they are ranked", "faulted"])
def test_a_fold_that_undercuts_a_finding_ends_it(world, stands, monkeypatch, undercut):  # noqa: F811
    given = offer(lead="You went on without one.")
    if undercut == "its decisions are counted":
        given = by_decisions()
    if undercut == "they are ranked":
        given["ranks"] = {"p": {"subject": A, "measure": "decisions", "window": ["2026-11-01", "2026-11-30"]}}
        given["text"]["lead"] = "The steward went by it {rank:p}."
    stands(given)
    if undercut == "dropped":
        world.entry.update(status="LAPSED", changed_condition="It was about one shelf only.", lapsed_at="2026-12-26")
    else:
        fold(world, monkeypatch, **({"against": AGAINST[1:]} if undercut == "a moment left" else {}))
    if undercut == "faulted":
        checks(world, ["You went on without one"])
    world.night()
    assert ended(world) and bool(world.sessions.kinds) is (undercut == "faulted")


def test_a_fold_into_one_that_a_draft_holds_waits_for_the_draft(world, stands, monkeypatch):  # noqa: F811
    stands(offer(lead="You went on without one."))
    fold(world, monkeypatch)
    for held in ({NEW}, set()):
        monkeypatch.setattr(discuss, "on_the_table", lambda home, held=held: held)
        world.night()
        assert not ended(world) and world.one()["version"] == (1 if held else 2)


@pytest.mark.parametrize("faulted", [False, True], ids=["it still holds", "it does not"])
def test_a_conclusion_in_other_words_has_the_finding_checked(world, stands, faulted):  # noqa: F811
    stands(offer(lead="You hold {title:%s}" % A))
    world.entry["title"] = "You try it dry before the glue."
    assert "worded differently" in findings.page(world.home)["open"]["changed"]
    if faulted:
        checks(world, ["You hold"])
    world.night()
    assert ended(world) is faulted
    if not faulted:
        assert "try it dry" in world.one()["shown"]["lead"]


# --------------------------------------------------------------- what cannot be confirmed any more


@pytest.mark.parametrize("known", [True, False], ids=["the outcome is another", "it was taken back"])
def test_a_case_whose_outcome_was_taken_back_ends_the_finding(world, stands, monkeypatch, known):  # noqa: F811
    given = offer(lead="You went on without one.")
    given["sets"]["e"] = {"kind": "predictions", "rule": {"chosen": True, "from": {"verdict": "different"}}, "ids": [MISS]}
    given["exhibits"] = [{"kind": "cases", "sets": ["e"]}]
    given["sets"].pop("a"), given["sets"].pop("b"), given["readings"].clear()
    given["rests_on"] = [A]
    stands(given)
    row, = foresight.rows(world.home)
    row["outcome"] = {**row["outcome"], "text": "It was for that week."} if known else {}
    monkeypatch.setattr(foresight, "rows", lambda home: [row])
    world.sessions.does["repair"] = CallFailed("Not the JSON.")
    world.night()
    assert ended(world) is not known


@pytest.mark.parametrize("day, ends", [("2026-12-28T12:00:00Z", False), ("2027-02-20T12:00:00Z", True)])
def test_a_changed_finding_that_code_would_not_take_any_more_ends(world, stands, day, ends):  # noqa: F811
    """Its last row is more than 30 days old by then, so nothing could check it again."""
    stands(by_decisions())
    decision(world)["result"] = "stood"
    world.day = day
    world.night()
    assert ended(world) is ends and bool(world.sessions.kinds) is not ends


@pytest.mark.parametrize("altered", [False, True])
def test_only_a_changed_fact_ends_a_finding_that_code_would_not_take(world, stands, altered):  # noqa: F811
    row = stands(by_decisions())
    decision(world)["result"] = "stood" if altered else "not known"
    world.more()
    world.day = "2027-02-20T12:00:00Z"
    assert world.night()["checked"][row["id"]]["result"] == ("withdrawn" if altered else "could_not")


def test_a_changed_fact_nobody_can_confirm_stays_for_so_many_nights(world, stands):  # noqa: F811
    """Added rows have no such end: nothing the finding says has changed."""
    row = stands(by_decisions())
    decision(world)["result"] = "stood"
    world.sessions.does["text"] = CallFailed("Not the JSON.")
    for night in range(4):
        assert not ended(world) and findings.page(world.home)["open"]["on_page"], night
        done = world.night()
        day = f"2026-12-{27 + night}T12:00:00Z"
        assert done["checked"][row["id"]]["result"] == ("could_not" if night < 3 else "withdrawn")
        world.next_night(day)
    assert ended(world)


def test_added_rows_wait_for_as_long_as_it_takes(world, stands):  # noqa: F811
    row = stands(offer(lead="You went on without one."))
    world.more()
    world.sessions.does["text"] = CallFailed("Not the JSON.")
    for night in range(5):
        assert world.night()["checked"][row["id"]]["result"] == "could_not"
        world.next_night(f"2026-12-{27 + night}T12:00:00Z" if night < 5 else None)
    assert not ended(world)
