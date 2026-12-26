"""Every limit of S-290 has a lowest and a highest value that its job can work with."""

from __future__ import annotations

import pytest

from self_learn import settings

TRIES = (1, 20)
RANGES = {
    "worker.tries_per_lesson": TRIES, "miner.tasks_tries": TRIES, "titles.tries": TRIES, "user_model.tries": TRIES,
    "user_model.miss_tries": TRIES, "user_model.rethink_tries": TRIES, "user_model.findings_tries": TRIES,
    "miner.failed_runs_per_night": (1, 8), "miner.tasks_checked_per_night": (1, 30),
    "occasions.wait_days": (1, 30), "occasions.checks_per_call": (1, 50),
    "user_model.stretches_per_night": (0, 50), "user_model.predictions_per_night": (0, 100),
    "user_model.miss_calls_per_night": (0, 50), "user_model.upkeep_calls_per_night": (0, 50),
    "user_model.cases_per_night": (0, 20), "user_model.rethink_after_moments": (1, 500), "user_model.rethink_after_days": (1, 90),
    "user_model.sorted_per_night": (1, 100), "user_model.sorting_calls_per_night": (0, 10),
    "user_model.findings_calls_per_night": (3, 200), "user_model.findings_calls_by_hand": (3, 200),
    "user_model.findings_runs_per_week": (0, 14), "premises.changed_per_night": (0, 100),
    "ask.at_once": (1, 10), "pane.max_turns": (1, 200), "pane.max_budget_usd": (0.01, 100),
}


def test_there_is_a_range_for_each_of_them():
    assert len(RANGES) == 27


@pytest.fixture
def home(tmp_path):
    folder = tmp_path / "ledger"
    folder.mkdir()
    return folder


def by_file(home, name, value):
    section, key = name.split(".")
    (home / "config.yaml").write_text(f"{section}:\n  {key}: {value}\n", encoding="utf-8")
    return settings.resolve_setting(home, settings.by_name(name))


@pytest.mark.parametrize("name", RANGES)
def test_a_value_outside_the_range_is_refused_and_not_used(home, name, capsys):
    low, high = RANGES[name]
    setting = settings.by_name(name)
    step = 1 if setting.kind == "int" else 0.005
    for good in (low, high):
        value, source = by_file(home, name, good)
        assert (value, source) == (good, f"config:{name}")
    assert "range" not in capsys.readouterr().err
    for bad in (low - step, high + step, 10**6):
        value, source = by_file(home, name, bad)
        assert (value, source) == (setting.default, "default") and "out of range" in capsys.readouterr().err
        with pytest.raises(settings.InvalidSettingValueError, match=f"must be from {low} to {high}"):
            settings.config_set(home, name, str(bad))


@pytest.mark.parametrize("raw", ["1e999", "inf", "nan", "-1", "0"])
def test_a_chats_budget_is_a_real_number_of_dollars(home, monkeypatch, raw):
    setting = settings.by_name("pane.max_budget_usd")
    monkeypatch.setenv("SELF_LEARN_PANE_BUDGET_USD", raw)
    assert settings.resolve_setting(home, setting) == (1.0, "default")
    monkeypatch.delenv("SELF_LEARN_PANE_BUDGET_USD")
    yaml = {"inf": ".inf", "nan": ".nan", "1e999": "1.0e+999"}.get(raw, raw)
    assert by_file(home, setting.name, yaml) == (1.0, "default")


@pytest.mark.parametrize("name, default", [("pane.max_budget_usd", 1.0), ("occasions.timeout_secs", 900.0)])
def test_a_whole_number_too_large_for_a_float_is_no_value(home, name, default):
    assert by_file(home, name, "1" + "0" * 400) == (default, "default")



def test_no_sizing_number_is_endless(home):
    assert by_file(home, "occasions.timeout_secs", ".inf") == (900.0, "default")
