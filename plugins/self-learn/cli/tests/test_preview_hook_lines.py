"""W-316, last round: a hook line previews as it runs.

Two shapes the preview got wrong once it carried each line's result forward:

* a lesson placed as a hook while activation was off, and a route line that
  only switches it on. The run goes straight to the activation; the preview
  judged the line as a new route (or, under a case, as a move) and refused
  it, so the overseer dropped the pair, the steward held the sheet, and the
  guard stayed off;
* two replacements of one lesson into a hook, the second with another block.
  The preview's new lesson carried no block and no activation, so the second
  line previewed clean and was refused at the run.

Every sheet here is previewed and run, and the two are compared; the runner
tests go through the real preview, never a manufactured one. Sandbox ledgers
and a sandbox Claude folder only; no model is called.
"""

from __future__ import annotations

import copy
import json

import pytest

from self_learn import batch, config, records, steward
from self_learn.ledger_ops import create_record
from support import commit_all, make_behavior, make_env

from test_preview_chains import DONE, OK, STATUS, X, _both, _sheet, _states
from test_u3b_steward_authority import (  # noqa: F401 -- fixtures
    HOOK_TRIGGER,
    _case,
    _hook_input,
    _real_claude_dir_never_touched,
    _record_case,
    _stage_pairs,
    _status,
    claude_dir,
    hooks_on,
    roots,
)

NEW = "lrn-0e0b00ff"
NOTE = {"id": X, "verb": "note", "key": "k1", "append": "Ready to enable"}
ON = {"id": X, "verb": "route", "dest": "hook"}
AGENTS = ["steward", "overseer"]


def _block(message: str = "stop the HA container first") -> dict:
    block = copy.deepcopy(_hook_input())
    block["hook"]["deny_message"] = message
    return block


PLACE = {**ON, "hook": _block()}
OTHER_GUARD = {**ON, "hook": _block("use the scratch path")}


@pytest.fixture
def env(tmp_path, monkeypatch, claude_dir):  # noqa: F811
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setenv("SELF_LEARN_EMBED_PROVIDER", "none")
    monkeypatch.setenv("SELF_LEARN_ACTOR", "testhost")
    sandbox = make_env(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(sandbox.ledger))
    create_record(sandbox.ledger, make_behavior(record_id=X, trigger=HOOK_TRIGGER))
    commit_all(sandbox.ledger, f"seed {X}")
    return sandbox


def _placed_only(env, tmp_path, line=PLACE, case=None):
    """The hook *line* places, while activation is off."""
    sheet = _sheet(tmp_path, [line], name="place.yaml")
    sheet.case = case
    result = batch.run(env.ledger, sheet, no_push=True, actor="steward", hook_activation=False)
    assert result.items[0].state == "applied", result.items[0].detail


def _registered(claude) -> bool:
    settings = claude / "settings.json"
    return settings.is_file() and "self-learn" in json.dumps(json.loads(settings.read_text()))


# ------------------------------------------- a line that only switches it on


@pytest.mark.parametrize("actor", AGENTS)
@pytest.mark.parametrize(
    "lines, states",
    [
        ([ON], [OK]),
        ([NOTE, ON], [OK, OK]),
        ([NOTE, PLACE], [OK, OK]),  # naming the guard that is already placed
        ([NOTE, ON, ON], [OK, OK, DONE]),
        ([NOTE, OTHER_GUARD], [OK, STATUS]),  # control: another guard is no activation
    ],
    ids=["alone", "after-a-note", "same-guard", "twice", "another-guard"],
)
def test_switching_on_a_placed_hook_previews_as_it_runs(
    env, tmp_path, claude_dir, actor, lines, states  # noqa: F811
):
    _placed_only(env, tmp_path)
    assert not _registered(claude_dir)
    assert _states(_both(env, tmp_path, lines, actor=actor, hook_activation=True)) == states
    assert _registered(claude_dir) is (states[-1] != STATUS)


def test_with_activation_still_off_the_line_has_nothing_to_do(env, tmp_path, claude_dir):  # noqa: F811
    _placed_only(env, tmp_path)
    items = _both(env, tmp_path, [NOTE, ON], actor="overseer", hook_activation=False)
    assert _states(items) == [OK, DONE]
    assert not _registered(claude_dir)


def test_the_overseer_switches_on_a_placed_hook_after_a_note(
    env, tmp_path, monkeypatch, claude_dir, hooks_on  # noqa: F811
):
    """The review's sheet, through the overseer's runner: a maintenance pair
    for a lesson no case covers, dropped whole when a preview refuses a line."""
    from self_learn.overseer import run as overseer_run
    from test_overseer_named_maintenance import _run
    from test_overseer_run import _enabled

    _placed_only(env, tmp_path)
    assert batch.uncovered_placed(env.ledger, X)
    _enabled(monkeypatch)
    case = _case([X], "route", "route")
    case.update(kind="maintenance", trigger="weekly")

    result = _run(env.ledger, monkeypatch, {"on": (case, {"version": 1, "items": [NOTE, ON]})})

    assert overseer_run._unfinished_manifest(env.ledger) is None, result
    report = (env.ledger / "overseer" / "latest-report.md").read_text(encoding="utf-8")
    assert "dropped with sheet-on.yaml" not in report, report
    assert _registered(claude_dir)
    assert _status(env.ledger, X).note_has_key("k1")


def test_the_steward_switches_on_a_placed_hook_after_a_note(
    env, tmp_path, monkeypatch, claude_dir, hooks_on, roots  # noqa: F811
):
    """The same through the steward, whose sheet waits whole on a preview
    that refuses a line: a reconsider of the case that placed the hook."""
    from test_steward import _configure_steward
    from test_steward_inputs import _fire
    from test_steward_refusals import _notifications

    (tmp_path / "setup").mkdir()
    prior = _record_case(env.ledger, tmp_path / "setup", _case([X], "route", "route"))
    _placed_only(env, tmp_path, case=prior)
    nonce = _fire(env.ledger, X)
    _configure_steward(env.ledger)
    _notifications(monkeypatch)
    sessions = []

    def session(spec):
        sessions.append(spec)
        case = _case([X], "route", "route")
        case.update(kind="reconsider", supersedes=prior)
        return _stage_pairs(spec, {X: (case, [
            {"id": X, "verb": "confirm-recurrence", "event": nonce}, NOTE, ON,
        ])})

    monkeypatch.setattr(steward.invocation, "write_session", session)

    result = steward.run(env.ledger)

    assert result.status == "applied", result
    assert len(sessions) == 1  # the sheet was not sent back for repair
    assert _registered(claude_dir)
    assert _status(env.ledger, X).note_has_key("k1")


# --------------------------------------------- the hook a replacement places


def _replace(message: str = "stop the HA container first") -> dict:
    return {
        "id": X, "verb": "replace", "trigger": "About to edit a file under .storage/.",
        "instruction": "Stop the container first.", "because": "clearer", "dest": "hook",
        "hook": _block(message),
    }


@pytest.fixture
def one_id(monkeypatch):
    """The preview and the run make the lesson under one id, so the words of
    their refusals can be compared."""
    monkeypatch.setattr(records, "generate_id", lambda: NEW)


@pytest.mark.parametrize("actor", AGENTS)
@pytest.mark.parametrize("activation", [True, False], ids=["on", "off"])
@pytest.mark.parametrize(
    "second, state", [("use the scratch path", STATUS), ("stop the HA container first", DONE)],
    ids=["another-message", "the-same"],
)
def test_a_second_replacement_into_a_hook_previews_as_it_runs(
    env, tmp_path, claude_dir, one_id, actor, activation, second, state  # noqa: F811
):
    items = _both(env, tmp_path, [_replace(), _replace(second)], actor=actor,
                  hook_activation=activation)
    assert _states(items) == [OK, state]
    assert _registered(claude_dir) is activation
    if state == STATUS:
        assert items[1].kind == "bad-line" and "has another block" in (items[1].detail or "")
    placed = (_status(env.ledger, NEW).routing or {})["hook"]
    assert placed["deny_message"] == "stop the HA container first"


def test_a_replacement_placed_earlier_is_switched_on_once(env, tmp_path, claude_dir, one_id):  # noqa: F811
    """The run that made it had activation off; the same line again only
    switches the hook on, and a third finds nothing to do."""
    _placed_only(env, tmp_path, line=_replace())
    assert not _registered(claude_dir)
    items = _both(env, tmp_path, [_replace(), _replace()], actor="overseer", hook_activation=True)
    assert _states(items) == [OK, DONE]
    assert _registered(claude_dir)
