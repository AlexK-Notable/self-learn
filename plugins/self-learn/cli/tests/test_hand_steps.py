"""S-105 (hand-maintenance cures, lane C): ``report.hand_steps``, the
week's census of ledger changes made from a person's or an agent's shell.

Every test builds a throwaway git repository whose commits carry chosen
dates, subjects, notes and trailers. No ledger of the user's, no model.
Each "not a hand step" test pairs with a positive control: the same repo holds
one real hand step, so an empty answer cannot come from a census that sees
nothing at all (lrn-ea833a5b).
"""

from __future__ import annotations

import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from self_learn import report
from support import init_repo

NOW = datetime(2026, 10, 31, 12, 0, tzinfo=timezone.utc)


def _commit(repo: Path, subject: str, *, days_ago: float = 1, note: str | None = None,
            trailer: str | None = None) -> None:
    """One empty commit dated *days_ago* before NOW; *note* and *trailer* are
    separate paragraphs, the way ``verbs._body_with_by_trailer`` writes them."""
    when = (NOW - timedelta(days=days_ago)).isoformat()
    paragraphs = [text for text in (note, trailer) if text]
    args = ["git", "-C", str(repo), "commit", "--allow-empty", "-q", "-m", subject]
    for text in paragraphs:
        args += ["-m", text]
    env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    subprocess.run(args, check=True, capture_output=True, env=env)


@pytest.fixture
def repo(tmp_path) -> Path:
    path = tmp_path / "ledger"
    init_repo(path)
    return path


def _census(repo: Path, **kw) -> dict:
    return report.hand_steps(repo, now=NOW, **kw)


def _subjects(census: dict) -> list[str]:
    return [step["subject"] for step in census["steps"]]


def test_a_verb_with_no_trailer_is_a_hand_step_with_by_none(repo):
    _commit(repo, "self-learn: reject lrn-0000a001", note="not a durable lesson")
    census = _census(repo)
    assert census["state"] == "ok" and census["total"] == 1
    step = census["steps"][0]
    assert step["subject"] == "self-learn: reject lrn-0000a001"
    assert step["by"] == "none"
    assert step["note"] == "not a durable lesson"
    assert len(step["commit"]) >= 7 and step["at"].endswith("Z")


def test_by_human_and_by_agent_trailers_are_named(repo):
    _commit(repo, "self-learn: retire lrn-0000a001", note="covered by a hook", trailer="By: human")
    _commit(repo, "self-learn: revise lrn-0000a002", note="shorter wording", trailer="By: agent")
    steps = {step["subject"]: step for step in _census(repo)["steps"]}
    assert steps["self-learn: retire lrn-0000a001"]["by"] == "human"
    assert steps["self-learn: revise lrn-0000a002"]["by"] == "agent"
    # The trailer paragraph is not part of the note.
    assert steps["self-learn: revise lrn-0000a002"]["note"] == "shorter wording"


@pytest.mark.parametrize(
    "subject",
    [
        "self-learn: mine 3 candidate(s)",
        "self-learn: worker 2 proposals",
        "self-learn: steward manifest run-0123456789ab",
        "self-learn: case record case-0123abcd",
        "self-learn: case receipt case-0123abcd",
        "self-learn: case observe case-0123abcd",
        "self-learn: telemetry flush",
        "self-learn: overseer run 2026-10-30",
        "self-learn: overseer manifest run-1",
        "self-learn: capture lrn-0000a009 (user)",
        "self-learn: statement add stmt-0123abcd",
        "self-learn: user-model add um-1234 (C)",
        "self-learn: premises refresh lrn-0000a001 p1",
    ],
)
def test_a_job_s_commit_is_not_a_hand_step(repo, subject):
    _commit(repo, subject)
    _commit(repo, "self-learn: reject lrn-0000a001", note="the one real hand step")
    assert _subjects(_census(repo)) == ["self-learn: reject lrn-0000a001"]


def test_a_commit_with_a_case_trailer_or_a_job_actor_is_not_a_hand_step(repo):
    runner_block = "By: steward\nCase: case-0123abcd\nSheet: 0123abcd\nItem: 1"
    _commit(repo, "self-learn: revise lrn-0000a001", note="receipt", trailer=runner_block)
    _commit(repo, "self-learn: route lrn-0000a002 → claude-md", trailer="By: overseer")
    _commit(repo, "self-learn: route lrn-0000a003 → claude-md", trailer="By: analyst")
    _commit(repo, "self-learn: defer lrn-0000a005", note="hand", trailer="By: human")
    assert _subjects(_census(repo)) == ["self-learn: defer lrn-0000a005"]


def test_a_commit_a_person_made_with_plain_git_is_a_hand_step_too(repo):
    """A subject nobody anticipated still counts: a new kind of hand
    maintenance must show up instead of being filtered by a list that never
    heard of it."""
    _commit(repo, "fix the shelf by hand")
    assert _subjects(_census(repo)) == ["fix the shelf by hand"]


def test_the_window_is_seven_days(repo):
    _commit(repo, "self-learn: reject lrn-0000a001", days_ago=8)
    _commit(repo, "self-learn: reject lrn-0000a002", days_ago=6.5)
    census = _census(repo)
    assert _subjects(census) == ["self-learn: reject lrn-0000a002"]
    assert census["window_days"] == 7
    # The window is a parameter, not a constant buried in the walk.
    assert len(_census(repo, days=10)["steps"]) == 2


def test_no_note_reads_as_no_reason_recorded_and_a_long_note_is_clipped(repo):
    _commit(repo, "self-learn: reject lrn-0000a001", days_ago=2)
    _commit(repo, "self-learn: reject lrn-0000a002", days_ago=1, note="word " * 200)
    by_subject = {step["subject"]: step for step in _census(repo)["steps"]}
    assert by_subject["self-learn: reject lrn-0000a001"]["note"] == "(no reason recorded)"
    long_note = by_subject["self-learn: reject lrn-0000a002"]["note"]
    assert long_note.startswith("word word") and long_note.endswith("…") and len(long_note) <= 240


def test_a_note_that_trips_the_secret_scan_is_withheld(repo):
    token = "ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789"
    _commit(repo, "self-learn: note lrn-0000a001", days_ago=2, note=f"token = {token}")
    _commit(repo, "self-learn: note lrn-0000a002", days_ago=1, note="a harmless note")
    census = _census(repo)
    by_subject = {step["subject"]: step for step in census["steps"]}
    assert by_subject["self-learn: note lrn-0000a002"]["note"] == "a harmless note"  # control
    withheld = by_subject["self-learn: note lrn-0000a001"]["note"]
    assert withheld.startswith("(withheld: the secret scan matched")
    assert token not in repr(census)


def test_a_short_secret_in_a_subject_is_withheld_with_the_whole_subject(repo):
    """A hit the old 40-character rule left in place (an AWS key is 20): the
    subject would reach health.yaml and the run's own secret scan would refuse
    the overseer every week until the commit left the window."""
    key = "AK" + "IA" + "ABCDEFGHIJKLMNOP"
    _commit(repo, f"self-learn: note {key}", days_ago=2)
    _commit(repo, "self-learn: note lrn-0000a002", days_ago=1)
    census = _census(repo)
    assert "self-learn: note lrn-0000a002" in _subjects(census)  # control: the scan reads subjects
    assert "(withheld)" in _subjects(census)
    assert key not in repr(census)


def test_the_cap_keeps_the_newest_and_counts_the_rest(repo):
    for n in range(5):
        _commit(repo, f"self-learn: reject lrn-0000a00{n}", days_ago=5 - n)
    census = _census(repo, limit=2)
    assert census["total"] == 5
    assert _subjects(census) == ["self-learn: reject lrn-0000a004", "self-learn: reject lrn-0000a003"]


def test_an_unreadable_history_is_unavailable_never_an_empty_week(tmp_path):
    not_a_repo = tmp_path / "plain-folder"
    not_a_repo.mkdir()
    census = report.hand_steps(not_a_repo, now=NOW)
    assert census["state"] == "unavailable"
    assert census["reason"]
    assert census["steps"] == [] and census["total"] == 0


def test_a_note_that_only_looks_like_a_trailer_stays_the_note(repo):
    """Only a final paragraph holding a ``By:`` line is a trailer block."""
    _commit(repo, "self-learn: note lrn-0000a001", note="Reason: the host moved")
    step = _census(repo)["steps"][0]
    assert step["note"] == "Reason: the host moved" and step["by"] == "none"


def test_a_maintenance_recompile_is_not_a_hand_step(repo):
    """w31b integration: the self-maint lane's daily recompile commits
    `By: maintenance`; the census lane derives its job actors from
    `attribution.ACTORS`, so `maintenance` must be one. Mutation: drop
    `maintenance` from `attribution.ACTORS` -> the recompile is listed as a
    hand step. Positive control first: a person's commit beside it is listed."""
    _commit(repo, "self-learn: retire lrn-0000a001", note="covered by a hook", trailer="By: human")
    _commit(repo, "self-learn: recompile 2 record(s)", note="daily maintenance", trailer="By: maintenance")
    subjects = _subjects(_census(repo))
    assert "self-learn: retire lrn-0000a001" in subjects
    assert "self-learn: recompile 2 record(s)" not in subjects


def test_the_nightly_title_job_is_not_a_hand_step_but_a_shell_backfill_is(repo):
    """Health check 2026-12-07 (A3): since 12-07 the host service writes
    lesson titles itself; its commits carry ``By: serve`` and must not reach
    next week's census, while the 12-04 backfill run from a shell
    (``By: agent``, or no trailer) did and still does."""
    _commit(repo, "self-learn: title lrn-0000a001 (model)", trailer="By: agent")
    _commit(repo, "self-learn: title lrn-0000a002 (model)")
    _commit(repo, "self-learn: title lrn-0000a003 (model)", trailer="By: serve")
    subjects = _subjects(_census(repo))
    assert "self-learn: title lrn-0000a001 (model)" in subjects  # positive control
    assert "self-learn: title lrn-0000a002 (model)" in subjects
    assert "self-learn: title lrn-0000a003 (model)" not in subjects


def test_steps_of_one_shape_maker_and_batch_are_one_group_covering_every_step(repo):
    """Health check 2026-12-07 (A3): 501 title commits in four batches were
    listed one per line (60 of them) plus "441 more". The census now groups
    every step of the window, beyond the packet's cap too, by subject shape,
    maker and batch (no gap over an hour)."""
    for n in range(5):  # one batch by an agent, a minute apart
        _commit(repo, f"self-learn: title lrn-0000b00{n} (model)", trailer="By: agent",
                days_ago=2 - n / 1440)
    for n in range(3):  # the same shape by an agent, four hours later: a second batch
        _commit(repo, f"self-learn: title lrn-0000c00{n} (model)", trailer="By: agent",
                days_ago=2 - (240 + n) / 1440)
    for n in range(2):  # the same shape with no trailer: another maker
        _commit(repo, f"self-learn: title lrn-0000d00{n} (model)", days_ago=2 - n / 1440)
    _commit(repo, "self-learn: reject lrn-0000e001", note="too narrow", trailer="By: human")
    census = _census(repo, limit=3)
    assert census["total"] == 11 and len(census["steps"]) == 3  # positive control: capped packet
    groups = census["groups"]
    shapes = sorted((g["by"], g["count"]) for g in groups)
    assert shapes == [("agent", 3), ("agent", 5), ("human", 1), ("none", 2)], groups
    assert sum(g["count"] for g in groups) == census["total"]  # every step, not only the packet's
    five = next(g for g in groups if g["count"] == 5)
    assert len(five["commits"].split()) == 5
    assert five["subject"] == "self-learn: title lrn-0000b004 (model)"  # the newest
    assert five["note"] == "(no reason recorded)"


def test_every_actor_serve_stamps_on_a_job_is_a_job_actor_for_the_census():
    """w31b integration: each scheduled job's `By:` actor (`serve._JOB_ACTORS`)
    is one the census counts as a job, so no new job's commits read as hand
    steps. Mutation: map a job to an actor outside `attribution.ACTORS`."""
    from self_learn import serve

    assert serve._JOB_ACTORS  # control: the map is not empty
    assert set(serve._JOB_ACTORS.values()) <= report._JOB_ACTORS
    assert "maintenance" in serve._JOB_ACTORS
