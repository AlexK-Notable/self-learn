"""A decision someone recorded a correction on comes back to the steward.

Live: the overseer widened a push warning on 2026-11-13, the ledger answered
"already-applied" and nothing changed. An agent recorded that on the case the
next day (`case observe --kind corrected`), and the case never came back: the
selection read only `statement` and `dependency-moved` observations. The
warning still had the old pattern six weeks later.

Every scenario runs on a sandbox ledger; no model call.
"""

from __future__ import annotations

import pytest

from self_learn import cases, serve, steward, verbs
from self_learn.invocation.contract import Outcome
from self_learn.ledger_ops import find_record_path
from self_learn.records import Record
from support import make_env
from test_batch_2026_11_14 import (  # noqa: F401 -- fixtures
    _changed_input,
    _placed_hook,
    _record_case,
    claude_dir,
    hooks_on,
)
from test_steward_deferred_no_case import (
    _brief_of,
    _case,
    _dump_yaml,
    _enable_steward,
    _notifications,
    _packet,
    _seed,
    _stage_dir,
)

_WORDS = "this decision did not take effect: the placed script still has the old match"


@pytest.fixture(autouse=True)
def redirect(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setenv("SELF_LEARN_EMBED_PROVIDER", "none")


def _decided(home, tmp_path, rid: str, *, actor: str = "steward") -> str:
    """A rejected lesson and the case that rejected it."""
    _seed(home, rid)
    stage = tmp_path / f"{rid}.yaml"
    _dump_yaml(stage, _case([rid], "reject", "reject"))
    case_id = cases.record(home, stage, actor=actor)
    verbs.reject(home, rid, note="settled", by=actor, no_push=True)
    return case_id


def _back(home) -> dict[str, dict]:
    return {
        entry.record.id: steward._reconsider_row(entry, card)
        for entry, card in steward._reconsider_proposals(home)[0]
    }


def _publish(home, observations: list[str]) -> None:
    steward._publish_manifest(home, {
        "version": 1, "actor": "steward", "run_id": "run-aaaaaaaa3001",
        "started_at": "2026-12-01T06:00:00Z", "completed_at": "2026-12-01T06:10:00Z",
        "status": "complete", "cases": {}, "packets": [],
        "reconsider_observations": observations,
    }, reason="a steward run")


@pytest.mark.parametrize("ref", [None, "ledger@2d54c028"])
@pytest.mark.parametrize("by, whose", [("agent", "an agent"), ("human", "the user")])
def test_a_corrected_case_comes_back_with_the_correction_on_its_card(tmp_path, ref, by, whose):
    home = make_env(tmp_path).ledger
    rid = "lrn-c0440001"
    case_id = _decided(home, tmp_path, rid)
    assert _back(home) == {}  # control: a decided case stays decided
    obs = cases.observe(home, case_id, "corrected", text=_WORDS, by=by, ref=ref)

    row = _back(home)[rid]

    assert "cases/runs/" not in row["reason"]  # no record is kept of this case's run
    assert row["predecessor"] == case_id and row["observation_id"] == obs
    assert _WORDS in row["reason"] and case_id in row["reason"] and whose in row["reason"]
    assert "dependency" not in row["reason"]  # nothing it rested on moved
    cache = tmp_path / "cache"
    assert serve._steward_has_work(home, cache, 0.0, [], 1.0)  # and it makes the night due


@pytest.mark.parametrize("kind", ["examined"])
def test_other_observations_still_bring_nothing_back(tmp_path, kind):
    home = make_env(tmp_path).ledger
    case_id = _decided(home, tmp_path, "lrn-c0440002")
    cases.observe(home, case_id, kind, text=f"{_WORDS}; not corrected: only looked at", by="agent")
    assert _back(home) == {}


def test_a_correction_is_used_once_and_a_later_one_is_new(tmp_path):
    home = make_env(tmp_path).ledger
    rid = "lrn-c0440003"
    case_id = _decided(home, tmp_path, rid)
    first = cases.observe(home, case_id, "corrected", text="the first fault", by="agent")
    second = cases.observe(home, case_id, "corrected", text="the second fault", by="agent")
    row = _back(home)[rid]
    assert row["observation_id"] == second
    assert "the first fault" in row["reason"] and "the second fault" in row["reason"]
    assert first != second

    _publish(home, [second])  # the run that read both names the last one
    assert _back(home) == {}

    cases.observe(home, case_id, "corrected", text="a third fault", by="agent")
    reason = _back(home)[rid]["reason"]
    assert "a third fault" in reason and "the first fault" not in reason


def test_the_card_says_where_the_decision_s_own_sheet_is_kept(tmp_path):
    home = make_env(tmp_path).ledger
    rid = "lrn-c0440008"
    _seed(home, rid)
    stage = tmp_path / "case.yaml"
    _dump_yaml(stage, {**_case([rid], "reject", "reject"), "run_id": "0e8a885d"})
    case_id = cases.record(home, stage, actor="overseer")
    cases.observe(home, case_id, "corrected", text=_WORDS, by="agent")
    kept = home / "cases" / "runs" / "0e8a885d.json"
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text("{}", encoding="utf-8")
    assert "cases/runs/0e8a885d.json" in _back(home)[rid]["reason"]


def test_a_superseded_decision_or_a_replaced_lesson_does_not_come_back(tmp_path):
    home = make_env(tmp_path).ledger
    rid, gone = "lrn-c0440004", "lrn-c0440005"
    old = _decided(home, tmp_path, rid)
    cases.observe(home, old, "corrected", text=_WORDS, by="agent")
    other = _decided(home, tmp_path, gone)
    cases.observe(home, other, "corrected", text=_WORDS, by="agent")
    assert set(_back(home)) == {rid, gone}  # control

    again = _case([rid], "no-action", "note")
    again.update(kind="reconsider", supersedes=old)
    _record_case(home, tmp_path, again)
    path = find_record_path(home, gone)
    text = path.read_text(encoding="utf-8")
    assert "status: rejected" in text
    path.write_text(text.replace("status: rejected", "status: superseded"), encoding="utf-8")
    assert _back(home) == {}


def test_only_the_user_s_own_correction_reopens_the_user_s_decision(tmp_path):
    home = make_env(tmp_path).ledger
    rid = "lrn-c0440006"
    case_id = _decided(home, tmp_path, rid, actor="human")
    cases.observe(home, case_id, "corrected", text=_WORDS, by="agent")
    assert _back(home) == {}
    cases.observe(home, case_id, "corrected", text="I was wrong here", by="human")
    reason = _back(home)[rid]["reason"]
    assert "I was wrong here" in reason and _WORDS not in reason


def test_a_night_makes_the_change_that_never_landed(tmp_path, monkeypatch, claude_dir):  # noqa: F811
    """The live shape, whole: a placed hook whose decided change never
    reached the script. The night reads the correction, writes the line
    again, the script changes, and the next night has nothing to do."""
    env = make_env(tmp_path)
    home, rid = env.ledger, "lrn-c0440007"
    placed_by, script = _placed_hook(env, tmp_path, rid)
    old = script.read_bytes()
    # the overseer's reconsider, recorded, whose one line changed nothing
    stage = tmp_path / "overseer.yaml"
    widen = _case([rid], "route", "route")
    widen.update(kind="reconsider", supersedes=placed_by)
    _dump_yaml(stage, widen)
    case_id = cases.record(home, stage, actor="overseer")
    cases.observe(home, case_id, "corrected", text=_WORDS, by="agent")
    _enable_steward(home)
    _notifications(monkeypatch)
    prompts: list[str] = []

    def session(spec):
        prompts.append(spec.prompt)
        stage = _stage_dir(spec)
        case = _case([rid], "route", "route")
        case.update(kind="reconsider", trigger="reconsider")
        _dump_yaml(stage / "cases" / f"{rid}.yaml", case)
        _dump_yaml(stage / "sheets" / f"{rid}.yaml", {
            "version": 1, "case": "$CASE_ID",
            "items": [{"id": rid, "verb": "route", "dest": "hook", "hook": _changed_input()}],
        })
        return Outcome(ok=True, rc=0, stdout="", detail="", failure=None)

    monkeypatch.setattr(steward.invocation, "write_session", session)
    result = steward.run(home)

    assert _WORDS in _brief_of(prompts[0], rid)
    assert len(prompts) == 1, prompts[-1][-1500:]
    assert _packet(home, result.run_id)["dispositions"][rid]["state"] == "applied"
    assert script.read_bytes() != old and b"then edit the file" in script.read_bytes()
    assert Record.from_path(find_record_path(home, rid)).status == "routed"
    assert _back(home) == {}
    assert cases.show(home, case_id, evidence_only=False).frontmatter["superseded_by"]
    monkeypatch.setattr(steward, "_premise_inputs", lambda *a, **k: [])  # no other work
    assert steward.run(home).status == "idle"
