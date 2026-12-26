"""How much a night may ask of the model about the person, each a setting (S-290).

Every test gives one setting another value than its default and looks at the
work that is done then. What the defaults do is in the files of the jobs."""

from __future__ import annotations

import time

import pytest

from self_learn.portrait import call, challenge, discuss, distil, fit, foresight, framing, job, links, misses, moments, page, reader
from test_usage_limits import noted  # noqa: F401
from test_portrait import ACTS, S1, home, model, predicting, proposal, seed, typed, write  # noqa: F401  (home is a fixture)
from test_portrait_fit import add
from test_portrait_framing import BROKEN, decisions, learned, night
from test_portrait_links import asked, goes, principle, refresh, shown, sorter
from test_portrait_misses import line, missed  # noqa: F401  (line is a fixture)


@pytest.fixture
def number(monkeypatch):
    """Give ``user_model.<name>`` another value."""
    return lambda name, value: monkeypatch.setenv(f"SELF_LEARN_OVERRIDE_USER_MODEL_{name.upper()}", str(value))


def _shares(monkeypatch):
    """What a night hands each step of it, by the step."""
    got = {}

    def step(name, given, answer):
        return lambda _home, **kw: got.update({name: kw[given]}) or answer
    monkeypatch.setattr(reader, "read", step("stretches", "limit", {"problem": None}))
    monkeypatch.setattr(foresight, "guess", step("predictions", "limit", 0))
    monkeypatch.setattr(misses, "look", step("misses", "calls", {"calls": 1, "problem": None, "stopped": False}))
    monkeypatch.setattr(fit, "refresh", step("upkeep", "calls", {"calls": 0, "problem": None, "stopped": False}))
    monkeypatch.setattr(job, "worth_distilling", lambda *_a: False)
    return got


def test_a_night_hands_out_the_persons_numbers(home, monkeypatch, number):  # noqa: F811
    got = _shares(monkeypatch)
    job.run(home, now=1e9)
    assert got == {"stretches": 4, "predictions": 12, "misses": 3, "upkeep": 3}
    for name, value in (("stretches_per_night", 0), ("predictions_per_night", 5), ("miss_calls_per_night", 9), ("upkeep_calls_per_night", 6)):
        number(name, value)
    job.run(home, now=2e9)
    assert got == {"stretches": 0, "predictions": 5, "misses": 6, "upkeep": 5}  # the misses' calls are some of the six
    job.run(home, now=3e9, chunks=None)
    assert got["stretches"] is None  # by hand, all there is


def test_a_night_that_may_read_nothing_reads_nothing(home, monkeypatch, noted):  # noqa: F811
    write(home, S1, typed("no, rebind it", "2026-01-01T10:00:00.000Z", "u1"))
    prompts = model(monkeypatch)
    done = reader.read(home, limit=0)
    assert (done["chunks"], done["left"], prompts) == (0, 1, [])
    assert (0, 0, 0, True, 1, "stretches", "waits") in noted["user_model.stretches_per_night"]


def test_a_night_that_may_predict_nothing_predicts_nothing(home, monkeypatch, noted):  # noqa: F811
    learned(home, monkeypatch)
    decisions(home, 10, 11)
    sent = predicting(monkeypatch, guesses=[{"guess": "Sew"}] * 2, verdicts=[{"verdict": "same"}] * 2)
    done = {}
    assert foresight.guess(home, limit=0, done=done) == 0
    assert done["not_guessed"] == {framing.CROWDED: 2} and not sent["frame"]
    assert (0, 0, 0, True, 2, "predictions", "waits") in noted["user_model.predictions_per_night"]


def test_how_often_one_miss_is_asked_about(home, monkeypatch, line, number, noted):  # noqa: F811
    missed(home)
    number("miss_tries", 1)
    model(monkeypatch, "not json", "not json")
    assert [misses.look(home, calls=1)["calls"] for _ in range(2)] == [1, 0]
    assert (True, 1, "predictions", "waits") in [n[3:] for n in noted["user_model.miss_tries"]]


@pytest.mark.parametrize("tries, calls", [(1, [1, 0, 0]), (2, [2, 0, 0]), (3, [2, 1, 0])])
def test_a_second_try_in_the_same_session_is_a_try(home, monkeypatch, line, number, tries, calls):  # noqa: F811
    missed(home)
    number("miss_tries", tries)
    model(monkeypatch, *["not json"] * 9)
    assert [misses.look(home, calls=3)["calls"] for _ in range(3)] == calls
    assert misses.look(home, calls=3, again=True)["calls"] == 2  # by hand, whatever was tried before
    later = time.time() + misses.AGAIN + 60
    monkeypatch.setattr(misses.time, "time", lambda: later)
    assert [misses.look(home, calls=3)["calls"] for _ in range(3)] == calls  # and after six days all over again


def test_how_many_cases_a_night_hears(home, number):  # noqa: F811
    assert challenge.left_tonight(home) == 3
    number("cases_per_night", 0)
    assert challenge.left_tonight(home) == 0


def test_when_the_model_is_rethought(home, monkeypatch, number, noted):  # noqa: F811
    model(monkeypatch, proposal(seed(home)))
    distil.distil(home)
    seed(home, 2, start=20)
    now = time.time()
    assert not job.worth_distilling(home, now + 6 * 86400) and job.worth_distilling(home, now + 8 * 86400)  # at the defaults
    number("rethink_after_days", 5)
    assert job.worth_distilling(home, now + 6 * 86400) and not job.worth_distilling(home, now)
    number("rethink_after_moments", 2)
    assert job.worth_distilling(home, now)
    assert any(n[0] for n in noted["user_model.rethink_after_moments"]) and any(n[0] for n in noted["user_model.rethink_after_days"])


def test_how_many_versions_a_rethink_gets(home, monkeypatch, number, noted):  # noqa: F811
    seed(home)
    number("rethink_tries", 2)
    prompts = model(monkeypatch, *["not json"] * 3)
    with pytest.raises(call.CallFailed):
        distil.distil(home)
    assert len(prompts) == 2
    assert (2, 0, 2, True, 1, "runs", "waits") in noted["user_model.rethink_tries"]


def test_how_much_is_sorted_in_a_night(home, monkeypatch, number, noted):  # noqa: F811
    principle(home, "You mend things.")
    for n in range(3):
        add(home, title=f"You bind {n}")
    prompts = sorter(monkeypatch, lambda c: None)
    number("sorted_per_night", 2)
    number("sorting_calls_per_night", 1)
    assert refresh(home, 1e9)["calls"] == 1 and len(asked(prompts[0])) == 2
    number("sorting_calls_per_night", 0)
    assert refresh(home, 2e9)["calls"] == 0
    assert (True, 1, "conclusions", "waits") in [n[3:] for n in noted["user_model.sorted_per_night"]]
    assert any(n[3] for n in noted["user_model.sorting_calls_per_night"])


# ------------------------------------------------- tries before something is left alone


def test_a_stretch_is_passed_over_after_its_tries(home, monkeypatch, number, noted):  # noqa: F811
    write(home, S1, typed("no, rebind it", "2026-01-01T10:00:00.000Z", "u1"))
    number("tries", 1)
    model(monkeypatch, "not json")
    done = reader.read(home)
    assert (done["problem"], done["skipped"]) == (None, 1)
    assert (True, 1, "stretches", "dropped") in [n[3:] for n in noted["user_model.tries", "user-model.read"]]


def test_a_decision_is_given_up_after_its_tries(home, monkeypatch, number, noted):  # noqa: F811
    learned(home, monkeypatch)
    decisions(home, 10)
    number("tries", 1)
    sent = predicting(monkeypatch, frames=[BROKEN])
    assert night(home, monkeypatch)["not_guessed"] == {framing.UNWORDED: 1}
    sent["frame"].clear()
    assert night(home, monkeypatch)["not_guessed"] == {} and not sent["frame"]
    assert (True, 1, "predictions", "dropped") in [n[3:] for n in noted["user_model.tries", "user-model.guess"]]


def test_a_sentence_is_left_alone_after_its_tries(home, monkeypatch, number, noted):  # noqa: F811
    add(home, *seed(home))
    number("tries", 1)
    model(monkeypatch, "not json", "not json")
    done = fit.refresh(home, calls=4)
    assert done["given_up"] == 1 and "failed once or more" in done["problem"] and "failed once or more" in fit.describe(done)
    assert fit.refresh(home, calls=4)["calls"] == 0
    assert any(n[3] and n[6] == "dropped" for key, found in noted.items() if key[0] == "user_model.tries" for n in found)


def test_a_conclusion_is_left_unsorted_after_its_tries(home, monkeypatch, number, noted):  # noqa: F811
    p = principle(home, "You mend things.")
    c = add(home, title="You bind")
    sorter(monkeypatch, lambda c: None)
    number("tries", 2)
    said = [refresh(home, n * 1e9)["problem"] for n in (1, 2)]
    assert "again" in said[0] and "failed on two nights" in said[1]
    assert shown(home)[1] == {"You bind": "could_not"} and refresh(home, 3e9)["calls"] == 0
    text, = [u["text"] for u in page.data(home)["unplaced"] if u["id"] == c]
    assert "tried on two nights" in text
    page.place(home, c, p)
    assert "tried on two nights" in page.take_off(home, c, p)["message"]
    assert (True, 1, "conclusions", "dropped") in [n[3:] for n in noted["user_model.tries", "user-model.links"]]
