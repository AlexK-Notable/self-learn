"""A note a person types when they put a lesson off is read the next night.

Live, 2026-11-23: the owner deferred a lesson in the inbox and wrote "there
should be a way to cover this via hook or skill ... i see an opportunity to
expand hypr-doctor". The words went into the ledger commit's body and
nowhere else: the lesson stayed out of the queue until its date, and its
card, when it came due, did not carry them. The steward met them a month
later only because another run's record happened to quote them.

Every scenario runs on a sandbox ledger; no model call.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from self_learn.invocation import Outcome
from self_learn import ledger_ops, steward, steward_inputs, verbs
from self_learn.records import Record
from support import commit_all, git, make_env
from test_steward_deferred_no_case import (
    _brief_of,
    _case,
    _dump_yaml,
    _enable_steward,
    _notifications,
    _packet,
    _stage_dir,
)

_FAR = "2099-01-01"
_WORDS = "cover this with a hook or a skill, and expand the doctor skill with it"


@pytest.fixture(autouse=True)
def redirect(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setenv("SELF_LEARN_EMBED_PROVIDER", "none")


@pytest.fixture
def home(tmp_path):
    return make_env(tmp_path).ledger


def _lesson(home, rid: str) -> str:
    ledger_ops.create_record(home, Record.create(
        type="behavior", scope="skill:s", source="session", kind="anti-pattern",
        trigger=f"About to edit storage for case {rid}.",
        instruction=f"Stop the container first ({rid}).", record_id=rid,
    ))
    commit_all(home, f"lesson {rid}")
    return rid


def _selected(home) -> dict[str, dict]:
    return {entry.record.id: row for entry, row in steward._eligible_lessons(home)}


def _brief(home, rid: str, row: dict | None = None) -> str:
    return steward_inputs.build_briefs(
        home, [{"id": rid, "kind": "lesson", **(row or {})}],
        find_record_path=ledger_ops.find_record_path, roots=[],
    )[rid].body


def _publish(home, rid: str, *, started: datetime, state: str = "applied",
             run_id: str = "run-aaaaaaaa2001") -> None:
    """A committed steward run that took *rid* as an input."""
    version = git(home, "rev-parse", "HEAD:" + ledger_ops.find_record_path(home, rid)
                  .relative_to(home).as_posix()).stdout.strip()
    stamp = started.strftime("%Y-%m-%dT%H:%M:%SZ")
    steward._publish_manifest(home, {
        "version": 1, "actor": "steward", "run_id": run_id, "started_at": stamp,
        "completed_at": stamp, "status": "complete",
        "cases": {"case-0000beef": {"items": [{"id": rid, "n": 1, "verb": "note"}]}},
        "packets": [{
            "index": 1, "inputs": [{"record": rid, "version": version}], "records": [rid],
            "dispositions": {rid: {"case": "case-0000beef", "input_version": version,
                                   "state": state}},
        }],
    }, reason="a steward run")


def _later(real):
    """The run starts a minute after the deferral, not in the same second."""
    def now_iso(now=None):
        return real(now or datetime.now(timezone.utc) + timedelta(minutes=1))
    return now_iso


def test_a_person_s_note_brings_the_lesson_to_the_next_run_with_their_words(home):
    rid = _lesson(home, "lrn-de000001")
    verbs.defer(home, rid, until=_FAR, note=_WORDS, by="human", no_push=True)
    assert Record.from_path(ledger_ops.find_record_path(home, rid)).status == "deferred"  # control

    row = _selected(home)[rid]
    brief = _brief(home, rid, row)

    assert _WORDS in brief
    assert _FAR in brief  # the card says until when they put it off


def test_a_deferral_with_no_note_or_an_agent_s_note_waits_for_its_date(home):
    bare, agent, steward_own = (_lesson(home, f"lrn-de00001{n}") for n in range(3))
    verbs.defer(home, bare, until=_FAR, by="human", no_push=True)
    verbs.defer(home, agent, until=_FAR, note=_WORDS, by="agent", no_push=True)
    verbs.defer(home, steward_own, until=_FAR, note=_WORDS, by="steward", no_push=True)
    noted = _lesson(home, "lrn-de000013")
    verbs.defer(home, noted, until=_FAR, note=_WORDS, by="human", no_push=True)

    assert list(_selected(home)) == [noted]  # control: the selection does find the noted one


@pytest.mark.parametrize("state, offered", [("applied", False), ("parked", False), ("returned", True)])
def test_a_note_is_read_once_unless_the_lesson_was_sent_back(home, state, offered):
    rid = _lesson(home, "lrn-de000020")
    verbs.defer(home, rid, until=_FAR, note=_WORDS, by="human", no_push=True)
    assert rid in _selected(home)  # control

    _publish(home, rid, started=datetime.now(timezone.utc) + timedelta(minutes=5), state=state)
    # A `note` line keeps their date, and rewrites the record: a new version.
    verbs.note(home, rid, append="kept waiting: nothing to do yet", no_push=True)

    assert (rid in _selected(home)) is offered


def test_a_run_from_before_the_deferral_has_not_read_the_note(home):
    rid = _lesson(home, "lrn-de000021")
    _publish(home, rid, started=datetime.now(timezone.utc) - timedelta(days=3))
    verbs.defer(home, rid, until=_FAR, note=_WORDS, by="human", no_push=True)
    assert rid in _selected(home)


def test_the_words_are_on_the_card_when_the_date_comes_whoever_wrote_them(home):
    today = datetime.now(timezone.utc).date().isoformat()
    rid = _lesson(home, "lrn-de000030")
    verbs.defer(home, rid, until=today, note=_WORDS, by="agent", no_push=True)
    brief = _brief(home, rid, _selected(home)[rid])
    assert _WORDS in brief
    assert "their own words" not in brief  # an agent's note is never the person's words


def test_an_older_deferral_s_note_is_not_shown_for_a_later_one(home):
    rid = _lesson(home, "lrn-de000040")
    verbs.defer(home, rid, until=_FAR, note=_WORDS, by="human", no_push=True)
    assert _WORDS in _brief(home, rid)  # control
    verbs.defer(home, rid, until="2098-01-01", by="human", no_push=True)
    assert _WORDS not in _brief(home, rid)
    assert rid not in _selected(home)


def test_a_date_the_noted_deferral_did_not_set_does_not_carry_its_words(home):
    """The newest `defer` commit is not where this date came from."""
    rid = _lesson(home, "lrn-de000041")
    verbs.defer(home, rid, until=_FAR, note=_WORDS, by="human", no_push=True)
    assert _WORDS in _brief(home, rid)  # control
    path = ledger_ops.find_record_path(home, rid)
    path.write_text(path.read_text(encoding="utf-8").replace(_FAR, "2097-01-01"), encoding="utf-8")
    commit_all(home, "the date moved some other way")
    assert _WORDS not in _brief(home, rid)
    assert rid not in _selected(home)


def test_a_note_the_secret_scan_matches_is_withheld_from_the_brief(home):
    rid = _lesson(home, "lrn-de000050")
    secret = "ghp_" + "a1B2c3D4e5F6g7H8i9J0" + "k1L2m3N4o5P6q7R8"
    path = ledger_ops.find_record_path(home, rid)
    verbs.defer(home, rid, until=_FAR, by="human", no_push=True)
    git(home, "commit", "-q", "--amend", "-m", f"self-learn: defer {rid} until {_FAR}",
        "-m", f"use {secret} for it", "-m", "By: human")
    assert path.is_file()
    brief = _brief(home, rid)
    assert secret not in brief and "withheld" in brief


def test_a_run_may_keep_the_person_s_date_with_a_note_alone(home):
    """The brief's answer "leave it waiting" must be one the runner takes."""
    rid = _lesson(home, "lrn-de000060")
    verbs.defer(home, rid, until=_FAR, note=_WORDS, by="human", no_push=True)
    assert steward._left_queued_problem(home, rid, [{"id": rid, "verb": "note"}]) is None


@pytest.mark.parametrize("outcome, item, ends", [
    ("reject", {"verb": "reject"}, "rejected"),
    ("no-action", {"verb": "note", "append": "read it; it asks to wait"}, "deferred"),
])
def test_a_night_reads_the_words_and_may_act_or_keep_the_date(home, monkeypatch, outcome, item, ends):
    """A whole steward run, the model faked: the words reach the prompt, the
    ledger takes the decision though the date is far ahead, and the next
    night has nothing left to read."""
    rid = _lesson(home, "lrn-de000070")
    verbs.defer(home, rid, until=_FAR, note=_WORDS, by="human", no_push=True)
    _enable_steward(home)
    _notifications(monkeypatch)
    prompts: list[str] = []

    def session(spec):
        prompts.append(spec.prompt)
        stage = _stage_dir(spec)
        _dump_yaml(stage / "cases" / f"{rid}.yaml", _case([rid], outcome, item["verb"]))
        _dump_yaml(stage / "sheets" / f"{rid}.yaml", {
            "version": 1, "case": "$CASE_ID", "items": [{"id": rid, **item}],
        })
        return Outcome(ok=True, rc=0, stdout="", detail="", failure=None)

    monkeypatch.setattr(steward.invocation, "write_session", session)
    monkeypatch.setattr(steward_inputs.chrono, "now_iso", _later(steward_inputs.chrono.now_iso))
    result = steward.run(home)

    assert _WORDS in _brief_of(prompts[0], rid)
    assert len(prompts) == 1, prompts[1][-2000:]  # no repair turn: the runner takes it
    assert _packet(home, result.run_id)["dispositions"][rid]["state"] == "applied"
    record = Record.from_path(ledger_ops.find_record_path(home, rid))
    assert record.status == ends
    if ends == "deferred":
        assert str(record.deferred_until)[:10] == _FAR  # their date stands
    assert steward.run(home).status == "idle"
    assert len(prompts) == 1
