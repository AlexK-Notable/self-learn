"""What ends a finding, and what only has it checked again (02 §3a.20). Every
night here writes nothing new, so a finding that ends leaves the page empty."""

import json

import pytest

from self_learn import user_model
from self_learn.portrait import discuss, findings, findings_write, foresight, moments, outcomes
from self_learn.portrait.call import CallFailed
from self_learn.portrait.findings_types import Thread
from test_portrait_findings_write import A, AGAINST, B, FOR, HEADS, LATE, MISS, NOW, Killed, blocks, checks, offer, world  # noqa: F401

NEW = "um-3c4d"
COUNTED = "The steward went by it in {count:c} decisions."
UNKNOWN = "What came of the last one is not known."
RECORD = "What is recorded of a decision made from this conclusion has changed"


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


def use_up(world, monkeypatch, left):  # noqa: F811
    """The night has this many calls left."""
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_CALLS_PER_NIGHT", "3")
    for _ in range(3 - left):
        findings_write._Bookings(world.home).book({"night": findings_write.SPAN})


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
    assert opened["on_page"] and RECORD in opened["changed"]
    if faulted:
        checks(world, ["You skip the test fit"])
    done = world.night()
    assert ended(world) is faulted and world.one()["version"] == (1 if faulted else 2)
    assert world.sessions.kinds == (["text", "repair", "text"] if faulted else ["text"]) and done["problem"] is None
    assert bool(findings.page(world.home)["findings"]) is not faulted


@pytest.mark.parametrize("rule, leaves", [({"result": "not known"}, True), ({}, False)], ids=["it left the set", "it is still there"])
def test_a_result_ends_a_finding_only_when_the_decision_leaves_its_set(world, stands, rule, leaves):  # noqa: F811
    stands(by_decisions(**rule))
    decision(world)["result"] = "stood"
    assert findings.page(world.home, world.one()["id"])["open"]["on_page"] is not leaves
    world.night()
    assert ended(world) is leaves and world.sessions.kinds == ([] if leaves else ["text"])


@pytest.mark.parametrize("cured", ["mended", "as it was", "no answer", "no login", "no calls"])
def test_a_sentence_that_a_result_made_untrue_is_mended_or_ends_it(world, stands, monkeypatch, cured):  # noqa: F811
    given = by_decisions()
    given["text"]["consequence"] = UNKNOWN
    row = stands(given)
    decision(world)["result"] = "stood"
    world.day = "2026-12-28T12:00:00Z"
    checks(world, ["is not known"])

    def repair(prompt):
        reply = world.sessions.repair(prompt)
        if cured == "mended":
            reply["findings"][0]["text"]["consequence"] = "The last one stood."
        return reply
    world.sessions.does["repair"] = {"no answer": CallFailed("Not the JSON."),
                                     "no login": CallFailed("No login.", environment=True)}.get(cured, repair)
    if cured == "no calls":
        use_up(world, monkeypatch, 1)
    done = world.night()
    assert ("repair" in world.sessions.kinds) is (cured != "no calls")
    assert done["checked"][row["id"]]["result"] == ("kept" if cured == "mended" else "withdrawn")
    assert ended(world) is (cured != "mended")
    if cured == "mended":
        opened = findings.page(world.home)["open"]
        assert opened["consequence"] == "The last one stood." and opened["version"] == 2
        assert opened["changed"] == (f"{RECORD} since {moments.day_words(NOW)}. "
                                     f"This finding was brought up to date on {moments.day_words(world.day)}.")


def test_a_version_that_reads_the_same_keeps_the_line_it_had(world, stands):  # noqa: F811
    stands(by_decisions())
    outcomes.decisions(world.home).append({**decision(world), "case": "case-0000000a"})
    world.night()
    line = findings.page(world.home)["open"]["changed"]
    assert "brought up to date" in line
    decision(world)["result"] = "stood"  # counted, and nothing that is printed says what came of it
    assert findings.page(world.home)["open"]["changed"] != line
    world.next_night("2026-12-28T12:00:00Z")
    world.night()
    assert world.one()["version"] == 3 and findings.page(world.home)["open"]["changed"] == line


@pytest.mark.parametrize("taken", [True, False], ids=["the mended headline stands already", "it does not"])
def test_a_faulted_finding_goes_when_its_mended_text_is_not_admitted(world, monkeypatch, taken):  # noqa: F811
    bad = by_decisions()
    bad["text"]["consequence"] = UNKNOWN
    world.write(bad, offer(HEADS[1], lead="You went on without one."))
    assert world.night()["kept"] == 2
    first, other = (next(r for r in world.book().findings.values() if (r["text"]["consequence"] == UNKNOWN) is mine) for mine in (True, False))
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_RUNS_PER_WEEK", "0")
    world.next_night()
    world.sessions.sent.clear()
    decision(world)["result"] = "stood"
    checks(world, ["is not known"], [])

    def repair(prompt):
        reply = world.sessions.repair(prompt)
        reply["findings"][0]["text"].update(consequence="The last one stood.", headline=HEADS[1] if taken else HEADS[2])
        return reply
    world.sessions.does["repair"] = repair
    done = world.night()
    assert done["checked"][first["id"]]["result"] == ("withdrawn" if taken else "kept")
    assert [f["headline"] for f in findings.page(world.home)["findings"]].count(HEADS[1]) == 1
    assert world.book().closed(world.book().findings[other["id"]]) is None
    assert (world.book().closed(world.book().findings[first["id"]]) == "evidence") is taken


@pytest.mark.parametrize("part", ["reading r", "settle"])
@pytest.mark.parametrize("cure", ["no calls", "no answer", "a check"])
def test_a_faulted_part_that_was_not_put_right_ends_the_finding(world, stands, monkeypatch, part, cure):  # noqa: F811
    """The lead counts the reading, so that one has to be mended. The last sentence only has to be cut and checked again."""
    given = by_decisions()
    given["text"].update(lead="In {share:r} you skipped it. " + COUNTED, settle="Say so if this is different by now.")
    row = stands(given)
    decision(world)["result"] = "stood"
    world.sessions.does["text"] = lambda p: world.sessions.text(p, faulty={(1, part)} if world.sessions.kinds.count("text") == 1 else ())
    if cure == "no calls":
        use_up(world, monkeypatch, 1)
    elif cure == "no answer":
        plain = world.sessions.does["text"]
        world.sessions.does["text"] = lambda p: plain(p) if world.sessions.kinds.count("text") == 1 else {"findings": []}
        world.sessions.does["repair"] = CallFailed("Not the JSON.")
    else:
        def repair(prompt):
            reply = world.sessions.repair(prompt)
            reply["findings"][0]["text"]["lead"] = COUNTED
            return reply
        world.sessions.does["repair"] = repair
    assert world.night()["checked"][row["id"]]["result"] == ("kept" if cure == "a check" else "withdrawn")
    assert ended(world) is (cure != "a check")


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
    assert "What is recorded of a prediction has changed" in findings.page(world.home)["open"]["changed"]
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


def test_a_finding_follows_through_two_folds(world, stands, monkeypatch):  # noqa: F811
    stands(offer(lead="You hold {title:%s}" % A))
    middle = fold(world, monkeypatch)
    last = {**middle, "id": "um-4d5e", "title": "You try every joint dry."}
    middle.update(status="LAPSED", changed_condition="consolidated-into:um-4d5e")
    held = user_model.show(world.home)["containers"]
    monkeypatch.setattr(user_model, "show", lambda home: {"containers": {**held, "E": [last]}})
    world.night()
    assert list(world.one()["rests_on"]) == ["um-4d5e"] and last["title"] in world.one()["shown"]["lead"]


@pytest.mark.parametrize("faulted", [False, True], ids=["it held", "it was faulted"])
def test_a_fold_that_was_undone_during_the_check_takes_no_verdict_along(world, stands, monkeypatch, faulted):  # noqa: F811
    """The finding is due all the same, because a moment was added to the conclusion that is back."""
    row = stands(offer(lead="You went on without one."))
    world.more()
    fold(world, monkeypatch)

    def text(prompt):
        world.entry.update(status="CURRENT", changed_condition=None)
        return world.sessions.text(prompt, faulty={(1, "lead")} if faulted else ())
    world.sessions.does["text"] = text
    world.sessions.does["repair"] = CallFailed("Not the JSON.")
    assert world.night()["checked"][row["id"]]["result"] == "could_not"
    assert world.one() == row and not ended(world)
    del world.sessions.does["text"]
    world.next_night()
    world.night()
    assert world.one()["version"] == 2 and list(world.one()["rests_on"]) == [A]


@pytest.mark.parametrize("case", ["it counts none", "each also went by the new one", "it rests on the new one too"])
def test_a_count_of_decisions_does_not_pass_to_another_conclusion(world, stands, monkeypatch, case):  # noqa: F811
    given = by_decisions(**({"actor": "overseer"} if case == "it counts none" else {}))
    into = NEW
    if case == "it rests on the new one too":
        into = B
        user_model.show(world.home)["containers"]["F"][0].update(moments=[*FOR, "mo-000000bb"], against=AGAINST[:])
        given["rests_on"] = [B]
    if case != "it counts none":
        for d in outcomes.decisions(world.home):
            d["from"] = [A, into]
    row = stands(given)
    if into == B:
        world.entry.update(status="LAPSED", changed_condition=f"consolidated-into:{B}")
    else:
        fold(world, monkeypatch)
    assert not findings.page(world.home, row["id"])["open"]["on_page"]
    world.night()
    assert ended(world) and world.sessions.kinds == []


def test_a_moment_in_other_words_is_judged_again(world, stands):  # noqa: F811
    """And so is the event it was named for. What was said of the others stays."""
    given = offer(lead="In {share:r} you skipped it. One was a small shelf.")
    given["readings"]["r"]["named"] = [{"id": i, "words": w} for i, w in ((AGAINST[0], "a small shelf"), (AGAINST[1], "one was"))]
    given["readings"]["r"]["named"].pop()
    first = stands(given)
    assert "five of the eight" in first["shown"]["lead"]
    moments.append(world.home, moments.path(world.home), [{**moments.load(world.home).moments[AGAINST[0]], "op": "moment",
                                                          "quote": "Wait, try it dry."}], subject="Put right")

    def rows(prompt):
        reply = world.sessions.rows(prompt)
        for m in reply["sentences"][0]["moments"]:
            m["says"] = "no"
        return reply
    world.sessions.does["rows"] = rows
    world.night()
    asked = world.sessions.prompt("rows")
    assert AGAINST[0] in asked and "EVENT 1" in asked and not any(i in asked for i in AGAINST[1:])
    row = world.one()
    assert row["version"] == 2 and "four of the eight" in row["shown"]["lead"]
    assert "Wait, try it dry." in [q["text"] for q in row["shown"]["exhibits"][0]["reading"]["exceptions"]]


def test_an_exhibit_about_no_conclusion_may_say_anything_of_one(world, stands):  # noqa: F811
    given = by_decisions()
    given["sets"]["e"] = {"kind": "predictions", "rule": {"chosen": True, "from": {}}, "ids": [MISS]}
    given["exhibits"].append({"kind": "cases", "sets": ["e"], "of": ["something"]})
    stands(given)
    decision(world)["result"] = "stood"
    world.night()
    assert world.one()["version"] == 2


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
    world.sessions.sent.clear()
    for held in ({NEW}, set()):
        monkeypatch.setattr(discuss, "on_the_table", lambda home, held=held: held)
        world.night()
        assert not ended(world) and world.one()["version"] == (1 if held else 2) and bool(world.sessions.kinds) is not bool(held)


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
    assert findings.page(world.home, world.one()["id"])["open"]["on_page"] is known
    world.night()
    assert ended(world) is not known and world.sessions.kinds == (["text"] if known else [])
    if known:
        assert world.one()["shown"]["exhibits"][0]["cases"][0]["now"] == "It was for that week."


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
    assert findings.page(world.home)["open"]["on_page"]
    assert world.night()["checked"][row["id"]]["result"] == ("withdrawn" if altered else "could_not")


def test_a_changed_fact_nobody_can_confirm_stays_for_so_many_nights(world, stands):  # noqa: F811
    """Added rows have no such end: nothing the finding says has changed."""
    row = stands(by_decisions())
    decision(world)["result"] = "stood"
    world.sessions.does["text"] = CallFailed("Not the JSON.")
    for night in range(4):
        assert not ended(world) and findings.page(world.home)["open"]["on_page"], night
        assert world.night()["checked"][row["id"]]["result"] == ("could_not" if night < 3 else "withdrawn")
        world.next_night(f"2026-12-{27 + night}T12:00:00Z")
    assert ended(world)


def failing(world, stands, monkeypatch, tries, given=None):  # noqa: F811
    """One is on the page, and no answer about its text can be used."""
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_TRIES", str(tries))
    row = stands(given or by_decisions())
    world.sessions.does["text"] = CallFailed("Not the JSON.")
    return row, lambda: world.night()["checked"][row["id"]]["result"]


@pytest.mark.parametrize("tries", [1, 3])
def test_one_night_counts_once_however_many_runs_it_has(world, stands, monkeypatch, tries):  # noqa: F811
    row, night = failing(world, stands, monkeypatch, tries)
    decision(world)["result"] = "stood"
    for n in range(tries + 1):
        assert night() == ("could_not" if n < tries else "withdrawn")
        if n < tries:
            world.clock, world.day = world.clock + 3600, f"2026-12-{28 + n}T00:30:00Z"  # past midnight, and the same night
            assert findings_write.run(world.home, kind="hand")["checked"][row["id"]]["result"] == "could_not"
        world.next_night()
    assert ended(world)


@pytest.mark.parametrize("tries", [1, 3])
def test_checks_of_added_rows_use_none_of_the_nights(world, stands, monkeypatch, tries):  # noqa: F811
    _row, night = failing(world, stands, monkeypatch, tries)
    world.more()
    for n in range(5):
        assert night() == "could_not"
        world.next_night(f"2026-12-{27 + n}T12:00:00Z")
    decision(world)["result"] = "stood"
    for n in range(tries + 1):
        assert not ended(world) and night() == ("could_not" if n < tries else "withdrawn")
        world.next_night(f"2027-01-0{n + 1}T12:00:00Z")


@pytest.mark.parametrize("why", ["no calls", "no model", "no model for the text"])
def test_a_night_that_sent_no_check_is_not_used(world, stands, monkeypatch, why):  # noqa: F811
    given = by_decisions()
    given["text"]["lead"] = "In {share:r} you skipped it. " + COUNTED
    _row, night = failing(world, stands, monkeypatch, 1, given)
    world.more()  # so that a call to the judge comes before the check
    decision(world)["result"] = "stood"
    unusable, gone = world.sessions.does["text"], CallFailed("No login.", environment=True)
    if why == "no calls":
        use_up(world, monkeypatch, 0)
    world.sessions.does["rows" if why == "no model" else "text"] = gone
    for n in range(4):
        assert night() == "could_not"
        if why == "no calls":
            world.clock += 3600
            assert "text" not in world.sessions.kinds
        else:
            world.next_night(f"2026-12-{27 + n}T12:00:00Z")
    monkeypatch.delenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_CALLS_PER_NIGHT", raising=False)
    world.sessions.does.pop("rows", None)
    world.sessions.does["text"] = unusable
    for n, result in enumerate(["could_not", "withdrawn"]):
        world.next_night(f"2027-01-0{n + 1}T12:00:00Z")
        assert night() == result


@pytest.mark.parametrize("first", ["check", "repair"])
def test_a_run_that_dies_has_used_its_night(world, stands, monkeypatch, first):  # noqa: F811
    """Each dies in the repair: of what the check has faulted, or of a text that
    lost its slot, before any other call. The third night ends it without another call."""
    given = by_decisions()
    given["text"]["consequence"] = UNKNOWN
    if first == "repair":
        world.entry["limits"] = "Except for shelves."
        given["text"]["lead"] = "It holds with a limit, {limits:%s}. " % A + COUNTED
    _row, night = failing(world, stands, monkeypatch, 1, given)
    if first == "repair":
        world.entry.pop("limits")
    else:
        decision(world)["result"] = "stood"
        checks(world, ["is not known"])
    world.sessions.does["repair"] = Killed()
    for n in range(2):
        for _again in range(2 - n):  # started again in the same night
            world.sessions.sent.clear()
            with pytest.raises(Killed):
                world.night()
            assert world.sessions.kinds == (["repair"] if first == "repair" else ["text", "repair"])
        assert not ended(world)
        world.next_night(f"2026-12-{27 + n}T12:00:00Z")
    world.sessions.sent.clear()
    assert night() == "withdrawn" and world.sessions.kinds == [] and ended(world)


@pytest.mark.parametrize("meanwhile", ["a conversation", "a draft", "a fold undone", "more rows", "more rows after a no"])
def test_a_verdict_that_is_not_taken_gives_the_night_back(world, stands, monkeypatch, meanwhile):  # noqa: F811
    """One night came to nothing and one more is allowed. The next is spent on a check
    whose verdict is not taken, so there is another, and that one renews the finding."""
    row, night = failing(world, stands, monkeypatch, 1, offer(lead="You went on without one."))
    world.entry["because"] = "You said so twice."
    assert night() == "could_not"
    world.next_night()
    if meanwhile == "a fold undone":
        fold(world, monkeypatch)

    def text(prompt):
        if meanwhile == "a conversation":
            world.threads[row["id"]] = Thread("disc-0a0b0c0d", row["id"], 1, None, False, None)
        elif meanwhile == "a draft":
            monkeypatch.setattr(discuss, "on_the_table", lambda home: {A})
        elif meanwhile == "a fold undone":
            world.entry.update(status="CURRENT", changed_condition=None)
        else:
            world.more()
        return world.sessions.text(prompt, faulty={(1, "lead")} if meanwhile == "more rows after a no" else ())
    world.sessions.does.update(text=text, repair=CallFailed("Not the JSON."))
    world.sessions.sent.clear()
    world.night()
    assert "text" in world.sessions.kinds and world.one() == row and not ended(world)
    if meanwhile == "a draft":
        monkeypatch.setattr(discuss, "on_the_table", lambda home: set())
    world.sessions.does.clear()
    world.sessions.sent.clear()
    world.next_night()
    assert night() == "kept" and "text" in world.sessions.kinds and world.one()["version"] == 2


def test_what_an_earlier_run_used_of_the_night_is_not_given_back(world, stands, monkeypatch):  # noqa: F811
    row, night = failing(world, stands, monkeypatch, 1)
    decision(world)["result"] = "stood"
    unusable = world.sessions.does["text"]
    assert night() == "could_not"

    def text(prompt):
        world.threads[row["id"]] = Thread("disc-0a0b0c0d", row["id"], 1, None, False, None)
        return world.sessions.text(prompt)
    world.sessions.does["text"] = text
    world.clock += 3600
    findings_write.run(world.home, kind="hand")
    assert row["id"] in world.threads and world.one() == row and not ended(world)
    world.sessions.does["text"] = unusable
    world.next_night()
    assert night() == "withdrawn"


def test_a_dry_run_uses_none_of_the_nights(world, stands, monkeypatch):  # noqa: F811
    _row, night = failing(world, stands, monkeypatch, 1)
    decision(world)["result"] = "stood"
    for _ in range(3):
        findings_write.run(world.home, kind="hand", dry=True)
        world.next_night()
    assert "text" in world.sessions.kinds and night() == "could_not"


@pytest.mark.parametrize("change", ["other words", "other words and a moment to judge", "more rows"])
def test_an_altered_finding_that_grew_too_large_to_check_does_not_wait_for_ever(world, monkeypatch, change):  # noqa: F811
    """It went through the check once, and is over the last limit alone. With no more than added rows it waits on."""
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_TRIES", "1")
    world.write(offer(lead="You went on without one."))
    world.night()
    row = world.one()
    block = blocks(world.sessions.prompt("text"))[0].split("\n\nAll of the above")[0].strip()
    monkeypatch.setattr(findings_write, "ONE_CHECK", len(block))
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_RUNS_PER_WEEK", "0")
    world.sessions.sent.clear()
    if change != "more rows":
        world.entry["because"] = "You said so, and you said it again on another day."
    if change != "other words":
        world.more()
    for n in range(4 if change == "more rows" else 2):
        world.next_night()
        last = change != "more rows" and n == 1
        assert world.night()["checked"][row["id"]]["result"] == ("withdrawn" if last else "could_not")
        assert ended(world) is last
    assert "text" not in world.sessions.kinds and ("rows" in world.sessions.kinds) is (change != "other words")
    if change != "more rows":
        assert world.book().ends[row["id"]]["detail"] == findings_write._UNCONFIRMED


@pytest.mark.parametrize("damage", [
    lambda r: r.update(set="nothing"), lambda r: r.pop("set"), lambda r: r.update(set=["b"]), lambda r: r.update(set="c"),
    lambda r: r.update(yes=None), lambda r: r.update(no=[{}]), lambda r: r.update(unclear=["mo-ffffffff"]), lambda r: r["yes"].append(r["yes"][0]),
    lambda r: r.update(named="a small shelf"), lambda r: r["named"][0].pop("id"), lambda r: r["named"][0].update(words=3),
    lambda r: r["named"][0].update(id="mo-ffffffff"), lambda r: r["named"][0].update(holds="yes"), lambda r: r.update(text=None)],
    ids=["no such set", "no set", "a list for a set", "a set of decisions", "no votes", "a vote on nothing", "a vote on an unknown moment",
         "two votes", "words for events", "an event of no moment", "an event without words", "an event of an unknown moment",
         "no bool", "no text"])
def test_one_damaged_reading_does_not_stop_the_run(world, monkeypatch, damage):  # noqa: F811
    """The version before it is the one that counts, and both findings are renewed."""
    given = by_decisions()
    given["text"]["lead"] = "One was a small shelf. " + COUNTED
    given["readings"]["r"]["named"] = [{"id": AGAINST[0], "words": "a small shelf"}]
    world.write(given, {**by_decisions(), "text": {**offer(HEADS[0])["text"], "lead": COUNTED}})
    assert world.night()["kept"] == 2
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_RUNS_PER_WEEK", "0")
    row = next(r for r in world.book().findings.values() if r["readings"]["r"]["named"])
    bad = json.loads(json.dumps({**row, "version": 2, "shown": {**row["shown"], "version": 2}}))
    assert findings.readable(bad)
    damage(bad["readings"]["r"])
    findings.commit(world.home, lambda _book, _stock: [bad], subject="Damaged")
    assert world.book().findings[row["id"]] == row
    decision(world)["result"] = "stood"
    world.next_night()
    assert {c["result"] for c in world.night()["checked"].values()} == {"kept"}
    assert [r["version"] for r in world.book().findings.values()] == [2, 2]


def test_a_run_that_dies_once_all_is_stored_ends_a_finding_once(world, stands, monkeypatch):  # noqa: F811
    _row, _night = failing(world, stands, monkeypatch, 1)
    decision(world)["result"] = "stood"
    checks(world, ["You skip the test fit"])
    commit = findings.commit

    def dies(*args, **kw):
        commit(*args, **kw)
        raise Killed
    with monkeypatch.context() as patch:
        patch.setattr(findings, "commit", dies)
        with pytest.raises(Killed):
            world.night()
    before = findings.path(world.home).read_text()
    world.sessions.sent.clear()
    world.night()
    assert ended(world) and world.sessions.kinds == [] and findings.path(world.home).read_text() == before
