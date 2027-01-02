"""S-291: where a run stood against each limit on model work, and the runs a limit kept from starting."""

from __future__ import annotations

import ast
import time
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_usage_record import SID, drive, every, home, reply, result, spec_of  # noqa: F401  (home is a fixture)

from self_learn import lesson_title_job, miner, serve, settings, settings_plain, usage
from self_learn.primitives import locks
from self_learn.usage import context, db, limits, record, shape

SOURCE = Path(miner.__file__).parent
CAP = "miner.cap_max"

#: What :func:`noted` gives of a check.
NAMES = ("value", "used_before", "used_after", "reached", "left_undone", "left_unit", "left_as")


@pytest.fixture
def noted(monkeypatch):
    """For each limit, one ``(value, before, after, reached, left, what is left,
    what becomes of it)`` for each run and item, put together as the database
    does it. Also what was compared outside any run."""
    spare, real, wrong = usage.Run("unknown", "host"), limits.row, []
    seen: dict = defaultdict(list)
    rows: dict = {}

    def row(run, name, *args, **more):
        try:
            made = real(run, name, *args, **more)
        except Exception as exc:
            wrong.append((name, exc))
            raise
        wrong.extend(shape.fitting("limit_checks", made)[1])
        key = (name, made["step"]) if made["step"] else name
        old, new = rows.get(made["id"]), [made[n] for n in NAMES]
        if old:
            seen[key].remove(old)
            most = [max((v for v in (o, n) if v is not None), default=None) for o, n in zip(old[2:5], new[2:5])]
            new = [new[0], new[1] if old[1] is None else old[1], *most, new[5] or old[5], new[6] or old[6]]
        rows[made["id"]] = tuple(new)
        seen[key].append(tuple(new))
        return made

    monkeypatch.setattr(limits, "row", row)
    monkeypatch.setattr(limits, "current", lambda: context.current() or spare)
    yield seen
    assert not wrong


def checks(home, columns="limit_name, value, used_before, used_after, filled, reached, left_undone, left_unit, left_as"):
    return every(home, "limit_checks", columns)


# ------------------------------------------------------------------ one check


def test_asking_again_changes_the_row_and_takes_nothing_back(home):
    with usage.run("mine", home=home):
        usage.limit(CAP, 0, 5, home=home)
        usage.limit(CAP, 5, 15, left=3, home=home)
        usage.limit(CAP, 15, 15, left=0, home=home)
    assert checks(home) == [(CAP, 15, 0, 15, 1, 1, 3, "lessons", "waits")]


def test_a_night_that_ends_at_its_limit_with_nothing_left_did_not_reach_it(home):
    with usage.run("mine", home=home):
        usage.limit(CAP, 0, 15, left=0, home=home)
    assert checks(home, "filled, reached, left_undone, left_as") == [(1, 0, 0, None)]


def test_a_check_goes_with_its_run_step_and_item(home):
    for _ in range(2):
        with usage.run("user-model", home=home):
            for step in ("user-model.read", "user-model.links"):
                for item in (SID, "blf-0a1b2c3d"):
                    usage.limit("user_model.tries", 0, 1, step=step, item=item, home=home)
    found = checks(home, "run_id, step, item_id")
    assert len(set(found)) == 8 and {i for *_, i in found} >= {"blf-0a1b2c3d"} and not any(SID in i for *_, i in found)


def test_where_the_value_came_from(home, monkeypatch):
    def once(**more):
        with usage.run("mine", home=home):
            usage.limit(CAP, 0, 1, home=home, **more)
        return checks(home, "value, value_from")[-1]

    assert once() == (15, "default") and once(value=15) == (15, "default") and once(value=3) == (3, "fixed")
    monkeypatch.setenv("SELF_LEARN_MINE_CAP_MAX", "4")
    assert once() == (4, "env")
    (home / "config.yaml").write_text("miner:\n  cap_max: 6\n", encoding="utf-8")
    assert once() == (6, "config")


def test_a_count_over_time_says_which_time(home):
    now = datetime(2026, 12, 26, 9, tzinfo=timezone.utc)
    with usage.run("occasions", home=home):
        usage.limit("occasions.api_monthly_usd", 1.5, home=home, **usage.this_month(now))
        usage.limit("user_model.cases_per_night", 1, since=now - timedelta(hours=20), until=now, home=home)
    assert checks(home, "period_start, period_end") == [
        ("2026-12-01T00:00:00.000Z", "2027-01-01T00:00:00.000Z"), ("2026-12-25T13:00:00.000Z", "2026-12-26T09:00:00.000Z")]


def test_nothing_is_noted_outside_a_run_or_for_another_ledger(home, tmp_path):
    usage.limit(CAP, 0, 1, home=home)
    with usage.run("mine", home=home):
        usage.limit(CAP, 0, 1, home=tmp_path / "other")
    assert checks(home) == []


@pytest.mark.parametrize("wrong", [("no.such.limit", 1), (CAP, "many")])
def test_a_check_that_makes_no_sense_never_reaches_the_job(home, wrong):
    with usage.run("mine", home=home):
        usage.limit(*wrong, home=home)
        usage.limit(CAP, 0, 2, home=home)
    assert (CAP, 15, 0, 2, 0, 0, None, None, None) in checks(home)


def test_a_check_does_not_touch_the_disk_and_goes_with_the_next_call(home, monkeypatch):
    with usage.run("ask", home=home):
        saves, save = [], db.save
        monkeypatch.setattr(db, "save", lambda home, rows, **how: saves.append([t for t, _ in rows]) or save(home, rows, **how))
        usage.limit("ask.at_once", 0, 1, home=home)
        assert saves == []
        drive(monkeypatch, spec_of(home), reply(), result())
        assert "limit_checks" in saves[0]


# ------------------------------------------------------------------ the lists


def test_every_limit_is_a_setting_with_words_for_it(home):
    db.save(home, [])
    with closing(db.read_only(home)) as base:
        words = dict(base.execute("SELECT limit_name, words FROM limits"))
    assert words == {n: settings_plain.plain_for(n).label for n in shape.LIMITS} and all(words.values())
    for name in shape.LIMITS:
        settings.by_name(name)


#: Numbers in the settings page's groups about model work that limit none of it.
NOT_LIMITS = {"premises.rotation_days"}


def test_every_number_that_bounds_model_work_is_on_the_list():
    groups = {"accounts", "nightly", "occasions", "you", "findings", "deciding", "asked", "turns"}
    numbers = {s.name for s in settings.REGISTRY if s.kind in ("int", "float") and settings_plain.plain_for(s.name).group in groups}
    assert numbers - NOT_LIMITS <= set(shape.LIMITS)


def _noted_in(source: str) -> set[str]:
    """The settings named in the calls that note a limit."""
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and (getattr(node.func, "attr", None) or getattr(node.func, "id", None)) in ("limit", "held", "row"):
            names |= {a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)}
    return names


def test_every_limit_is_noted_somewhere():
    noted = set().union(*(_noted_in(p.read_text(encoding="utf-8")) for p in SOURCE.rglob("*.py")))
    # Named by a constant or a table where they are noted; the last two in the web pages' own package. Each has a test that reads its row.
    elsewhere = {"accounts.openai_monthly_usd", "accounts.gemini_monthly_usd", "accounts.openrouter_monthly_usd",
                 "occasions.api_monthly_usd", "user_model.findings_calls_per_night", "user_model.findings_calls_by_hand",
                 "overseer.script_reviews_per_run", "scripts.reviews_per_day", "steward.turns_per_lesson", "sdk.max_budget_usd",
                 *(n for n in shape.LIMITS if n.startswith("sdk.max_turns.")), "pane.max_turns", "pane.max_budget_usd"}
    assert set(shape.LIMITS) - elsewhere - noted == set()


# ------------------------------------------------------- what bounds a session


def test_a_session_says_how_near_its_steps_and_its_price_came(home, monkeypatch):
    (home / "config.yaml").write_text("sdk:\n  max_budget_usd: 2\n", encoding="utf-8")
    drive(monkeypatch, spec_of(home), reply(), result(num_turns=7))
    drive(monkeypatch, spec_of(home), reply(), result(num_turns=41, is_error=True, subtype="error_max_turns"))
    found = checks(home, "limit_name, value, used_after, reached, left_undone, call_id IS NOT NULL")
    # One reply each: the seven tool results of the first are not seven of the forty.
    assert found == [("sdk.max_turns.ask", 40, 1, 0, 0, 1), ("sdk.max_budget_usd", 2, 0.5, 0, 0, 1),
                     ("sdk.max_turns.ask", 40, 40, 1, 1, 1), ("sdk.max_budget_usd", 2, 0.5, 0, 0, 1)]


def test_a_review_counts_its_steps_by_lesson_and_a_one_step_session_has_no_limit(home):
    options = SimpleNamespace(max_turns=300, max_budget_usd=None)
    of = lambda surface, turns: SimpleNamespace(surface=surface, max_turns=turns, usage=usage.Tag("steward.decide", items=3))  # noqa: E731
    from self_learn.invocation_sdk.backend import _bounds

    assert _bounds(of("steward", 300), options) == {"steward.turns_per_lesson": (300, 3)}  # type: ignore[arg-type]
    assert _bounds(of("ask", 1), options) == {}  # type: ignore[arg-type]
    call = record.Call.of(usage.Tag("steward.decide", items=3), home)
    call.bounds, call.result = {"steward.turns_per_lesson": (300, 3)}, result(num_turns=500)
    call.replies = {f"msg-{n}": ("claude-opus-5-6", {}) for n in range(120)}
    (_, row), = call._bounded()
    assert (row["value"], row["used_after"], row["value_from"]) == (100, 40, "default")


# ------------------------------------------- the reading's two limits on lessons


@pytest.mark.parametrize("sessions, landed, binding", [(20, 15, CAP), (2, 4, "miner.cap_per_session")])
def test_lessons_left_waiting_count_against_the_limit_that_held(home, sessions, landed, binding):
    outcome = SimpleNamespace(landed=[object()] * landed, outcomes=[{"outcome": "waiting-cap"}] * 2 + [{"outcome": "landed"}])
    with usage.run("mine", home=home):
        miner._note_caps(home, outcome, sessions)
    assert {n: left for n, left in checks(home, "limit_name, left_undone")} == {CAP: 0, "miner.cap_per_session": 0, binding: 2}


def test_unfinished_work_that_found_no_place_tonight(home):
    store = SimpleNamespace(filed_since=lambda since: 5, approved=lambda: [1, 2])
    with usage.run("mine", home=home):
        miner._note_filed(home, store, 3)  # type: ignore[arg-type]
    assert checks(home) == [("miner.tasks_per_night", 5, 2, 5, 1, 1, 2, "tasks", "waits")]


# --------------------------------------------------- runs that never started


def test_a_limit_that_keeps_a_job_from_starting_leaves_one_run_for_the_slot(home):
    for slot in (100.0, 100.0, 200.0):
        usage.held("steward", home, slot, "steward.cooldown_secs", 18000, started_by="host", work_date="2026-12-25", left=1)
    assert every(home, "runs", "job, started_by, ending, work_date") == [("steward", "host", "held", "2026-12-25")] * 2
    assert checks(home) == [("steward.cooldown_secs", 43200, 18000, 18000, 0, 1, 1, "runs", "waits")] * 2


def test_what_the_pages_counted_is_noted_by_the_command_they_start(home, monkeypatch):
    monkeypatch.setenv(limits.AT_ONCE_ENV, "2")
    for _ in range(2):  # a command that starts something else does not say it twice
        with usage.run("ask", home=home):
            pass
    assert checks(home) == [("ask.at_once", 2, 1, 2, 1, 0, None, None, None)]


def test_titles_by_hand_while_others_are_written_leave_a_busy_run(home):
    folder = lesson_title_job.cache_dir(home)
    folder.mkdir(parents=True)
    lock = folder / "pass.lock"
    with locks.open_lock(lock, purpose="private") as fh, locks.acquire(fh.fileno(), path=lock, wait=0):
        with pytest.raises(lesson_title_job.TitlePassBusy):
            lesson_title_job.backfill(home, limit=1)
    assert every(home, "runs", "job, ending") == [("titles", "busy")]


def test_a_review_made_up_for_belongs_to_the_slot_it_was_due_in(home, tmp_path, monkeypatch):
    """Tonight's reading is late, so the review's open slot is still last night's."""
    monkeypatch.setattr(serve, "_target_for", lambda now, home=None: time.mktime((*time.localtime(now)[:3], 3, 0, 0, 0, 0, -1)))
    monkeypatch.setattr(serve, "_mine_finished_epoch", lambda: None)
    started = time.mktime((2026, 12, 25, 4, 0, 0, 0, 0, -1))
    assert serve._work_date(home, started, job="mine", cache_dir=tmp_path) == "2026-12-25"
    assert serve._work_date(home, started, job="steward", cache_dir=tmp_path) == "2026-12-24"
