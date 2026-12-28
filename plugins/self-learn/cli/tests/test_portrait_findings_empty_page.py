"""One writing run beyond the week's, for a page with no finding on it (02 §3a.20)."""

import json

import pytest

from self_learn import usage
from self_learn.portrait import findings, findings_write
from self_learn.portrait.call import CallFailed
from test_portrait_findings_write import HEADS, Killed, offer, world  # noqa: F401
from test_usage_limits import checks

LIMIT = "user_model.findings_runs_per_week"
WEEKLY = "SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_RUNS_PER_WEEK"


@pytest.fixture
def used(world):  # noqa: F811
    """The week's two writing runs brought nothing, and there is something new to read."""
    world.write()
    for _ in range(2):
        assert world.night()["wrote"]
        later(world)
    world.sessions.sent.clear()
    world.write(offer())
    return world


def later(world, days=1):  # noqa: F811
    """Another day, with something new in the model."""
    for _ in range(days):
        world.next_night()
    world.entry["because"] += " And again."


def writes(world):  # noqa: F811
    return world.sessions.kinds.count("write")


def booked(world):  # noqa: F811
    found = world.cache("findings-calls.json")
    return len(found.get("writes", [])), len(found.get("extra", []))


def refused(done):
    return (done["calls"], done["reason"], done["problem"], done["wrote"]) == (0, "write_limit", None, False)


def test_an_empty_page_is_written_once_more(used):
    done = used.night()
    assert (done["kept"], done["wrote"], done["reason"], done["problem"]) == (1, True, None, None)
    assert "allow no more" not in done["message"] and used.cache("findings-state.json")["held"] is None
    assert booked(used) == (2, 1) and findings.page(used.home)["findings"]


@pytest.mark.parametrize("what", ["it was put away", "all were refused", "nothing was offered", "the answer was no use"])
def test_it_is_not_repeated_whatever_became_of_what_it_wrote(used, what):
    if what == "all were refused":
        used.write(offer(lead="You said `no`."))
    elif what == "nothing was offered":
        used.write()
    elif what == "the answer was no use":
        used.sessions.does["write"] = CallFailed("Not the JSON.")
    used.night()
    if what == "it was put away":
        used.put_away(used.one())
    assert writes(used) == 1 and not findings.page(used.home)["findings"]
    used.write(offer(HEADS[0]))
    later(used)
    done = used.night()
    assert refused(done) and writes(used) == 1
    assert "written 3 times in the last seven days" in done["message"] and used.cache("findings-state.json")["held"] == "write_limit"


def test_it_takes_none_of_the_next_weeks_runs(used):
    """The two of the week fall out of the seven days before the extra one does, and both are there again."""
    used.write()
    later(used, 3)
    used.night()
    assert (writes(used), booked(used)) == (1, (2, 1))
    later(used, 4)
    for n in (2, 3):
        assert used.night()["wrote"] and writes(used) == n
        later(used)
    assert booked(used)[0] == 2
    later(used)  # nine days after the first two, and seven after the extra one
    assert used.night()["wrote"] and writes(used) == 4 and findings_write._Bookings(used.home).writes() == 2


@pytest.mark.parametrize("off_the_page", [False, True], ids=["on the page", "waiting for a place"])
def test_a_finding_that_stands_leaves_no_room_for_it(used, monkeypatch, off_the_page):
    used.night()
    assert used.one()
    used.sessions.sent.clear()
    findings_write._store(used.home, "findings-calls.json", {"writes": [used.clock - 60] * 2})
    later(used)
    with monkeypatch.context() as patch:
        if off_the_page:
            patch.setattr(findings, "places", lambda book, stock: {})
        assert used.night()["reason"] == "write_limit" and writes(used) == 0
    used.put_away(used.one())  # with that one gone it is due
    used.next_night()
    assert used.night()["wrote"] and writes(used) == 1 and booked(used) == (2, 1)


def test_an_unfinished_finding_is_finished_first(world):  # noqa: F811
    """It waits for its later nights, and nothing is written beside it."""
    world.write()
    world.night()
    later(world)
    world.write(offer())
    world.sessions.does["text"] = CallFailed("Not the JSON.")
    world.night()
    world.sessions.sent.clear()
    for _ in range(3):
        assert world.cache("findings-pending.json")["offers"]
        later(world)
        world.night()
        assert writes(world) == 0 and booked(world) == (2, 0)
    assert not world.cache("findings-pending.json")
    later(world)
    world.sessions.does.pop("text")
    assert world.night()["kept"] == 1 and booked(world) == (2, 1)


def test_the_setting_at_none_means_none(used, monkeypatch):
    monkeypatch.setenv(WEEKLY, "0")
    done = used.night()
    assert refused(done) and writes(used) == 0 and "allow no new findings" in done["message"]
    monkeypatch.setenv(WEEKLY, "1")  # any number but that one leaves it
    assert used.night()["kept"] == 1


def test_a_run_by_hand_does_not_get_it(used):
    done = findings_write.run(used.home, kind="hand")
    assert refused(done) and writes(used) == 0 and "written 2 times" in done["message"]
    assert used.night()["kept"] == 1


def test_a_model_that_was_read_already_is_not_read_for_it(world):  # noqa: F811
    world.write()
    world.night()
    later(world)
    world.night()
    world.next_night()
    assert world.night()["reason"] is None and writes(world) == 2


@pytest.mark.parametrize("dies", [True, False], ids=["it dies", "it never began"])
def test_a_run_that_dies_has_used_it(used, dies):
    never = CallFailed("No login.", environment=True)
    never.sent = False
    used.sessions.does["write"] = Killed() if dies else never
    if dies:
        with pytest.raises(Killed):
            used.night()
    else:
        used.night()
    assert booked(used) == (2, int(dies))
    used.write(offer())
    assert bool(used.night()["wrote"]) is not dies  # in the same night
    used.next_night()
    used.night()
    assert writes(used) == (1 if dies else 2)


@pytest.mark.parametrize("days", [3, 4])
def test_it_is_refused_days_later_too(used, days):
    used.write()
    used.night()
    later(used, days)
    assert refused(used.night()) and writes(used) == 1 and booked(used) == (2, 1)


def spend(world, calls):  # noqa: F811
    """So many of the night's twenty calls are made already."""
    findings_write._store(world.home, "findings-calls.json", {**world.cache("findings-calls.json"), "night": [world.clock - 60] * calls})


def test_a_night_with_too_few_calls_leaves_it_to_the_next(used):
    spend(used, 18)
    done = used.night()
    assert (done["reason"], done["wrote"], writes(used), booked(used)) == ("call_limit", False, 0, (2, 0))
    used.next_night()
    assert used.night()["kept"] == 1 and booked(used) == (2, 1)


@pytest.mark.parametrize("kind", ["night", "hand"])
@pytest.mark.parametrize("what", ["dry", "check only"])
def test_a_run_that_stores_nothing_neither_gets_nor_uses_it(used, tmp_path, what, kind):
    file = tmp_path / "findings.json"
    file.write_text(json.dumps([offer()]))
    done = findings_write.run(used.home, kind=kind, **({"dry": True} if what == "dry" else {"check_only": file}))
    assert done["dry"] and done["calls"] and booked(used) == (2, 0) and not used.book().findings
    assert writes(used) == (what == "dry")  # a dry run writes whether or not that is due
    used.next_night()
    assert used.night()["kept"] == 1 and booked(used) == (2, 1)


def test_the_record_of_limits_says_what_each_night_met(used):
    """The limit that applied, the count before and after, whether that filled it, and whether it stopped the run."""
    def night(**kw):
        with usage.run("distiller", home=used.home):
            findings_write.run(used.home, **{"kind": "night", **kw})
        columns = "limit_name, value, value_from, used_before, used_after, filled, reached, left_undone, run_id"
        rows = [r for r in checks(used.home, columns) if r[0] == LIMIT]
        assert len({r[-1] for r in rows}) == len(rows)  # one for each run
        return rows[-1][1:-1]
    assert night(kind="hand") == (2, "default", 2, 2, 1, 1, 1)
    spend(used, 18)
    assert night() == (3, "fixed", 2, 2, 0, 0, None)  # due it, and too few calls
    used.next_night()
    assert night() == (3, "fixed", 2, 3, 1, 0, None)  # took it
    later(used)
    assert night() == (2, "default", 2, 2, 1, 1, 1)  # a finding stands
    used.put_away(used.one())
    later(used)
    assert night() == (3, "fixed", 3, 3, 1, 1, 1)  # refused it
