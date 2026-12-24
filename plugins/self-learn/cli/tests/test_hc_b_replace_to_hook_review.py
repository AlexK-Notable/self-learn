"""S-243 fix round after the blind review (2026-12-07) of the one-line
replace that makes a placed fact a hook.

* MAJOR-1: a mistake in the line's hook block (an example the generated
  script gets wrong, a lesson with no Trigger) is the line's `bad-line`, as
  on a route line, so the steward's repair turn sends it back to the model;
  before, the replace path called the hook pre-flight without the route
  line's wrapper and the same mistake was `unclassified` or `needs-person`.
* MAJOR-2: a hook a replace line switched on is announced as one a route
  line switched on: the effect row says `hook_activated` and names the new
  lesson, so the inbox's "turned on a hook" item, the overseer's
  `hook-activated` cue and its count see it.
* MAJOR-3: with hook activation off, a hook placed now runs in no session,
  so a replace (or a reroute) that takes a PLACED lesson off its file onto a
  hook is refused as `destination-unavailable`, the same in the preview and
  the run, and the budget brief stops offering a hook.
* MINOR-1: a re-run of the line with another hook block is not
  "already applied"; it is refused by name.

Synthetic ids and texts; no model call; no real `~/.claude`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from self_learn import batch, cases, config, effects, steward_inputs, telemetry, verbs
from self_learn.ledger_ops import create_record
from self_learn.overseer import notify
from self_learn.overseer import run as overseer_run
from support import commit_all, git, make_behavior, make_env, make_knowledge
from test_failstate_overseer import _dump, _ok, _phase_a, _phase_b_common
from test_hc_b_replace_to_hook import FACT, HOOK, INSTRUCTION, TRIGGER, Env, _line, _rec, _sheet
from test_overseer_run import _enabled, _silence_notifications

ROUTED_FACT = "lrn-ab300009"


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setenv("HOME", str(tmp_path / "fake-home"))
    monkeypatch.setenv("SELF_LEARN_EMBED_PROVIDER", "none")
    monkeypatch.setenv("SELF_LEARN_ACTOR", "testhost")


@pytest.fixture
def claude_dir(tmp_path, monkeypatch) -> Path:
    claude = tmp_path / "claude-dir"
    (claude / "hooks").mkdir(parents=True)
    monkeypatch.setenv("SELF_LEARN_CLAUDE_DIR", str(claude))
    return claude


@pytest.fixture
def env(tmp_path, claude_dir) -> Env:
    env = Env(tmp_path)
    create_record(env.home, make_knowledge(scope="project", record_id=FACT, fact="An invented fact "
                  "about pkill -f matching its own command line."), project_path=env.host)
    commit_all(env.home, f"seed {FACT}")
    verbs.route(env.home, FACT, dest="claude-md", no_push=True)
    telemetry.flush(env.home, push=False)
    assert FACT in env.claude_md.read_text(encoding="utf-8")  # positive control: placed
    return env


def _head(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD").stdout.strip()


BROKEN = {**HOOK, "examples": {**HOOK["examples"], "allow": [
    {"tool_name": "Bash", "tool_input": {"command": "pkill -f oops"}},  # the regex matches it
    {"tool_name": "Bash", "tool_input": {"command": "pgrep -l node"}},
]}}


# ------------------------------------------------------------- MAJOR-1


def test_a_mistake_in_the_line_s_hook_block_is_a_bad_line(env):
    preview = batch.dry_run(env.home, _sheet(env.tmp, [_line(hook=BROKEN)]), actor="steward",
                            hook_activation=True)
    assert [(i.state, i.kind) for i in preview.items] == [("would-refuse", "bad-line")]
    run = batch.run(env.home, _sheet(env.tmp, [_line(hook=BROKEN)], name="run"), no_push=True,
                    actor="steward", hook_activation=True)
    assert [(i.state, i.kind) for i in run.items] == [("refused", "bad-line")]
    assert "guard replay failed" in (run.items[0].detail or "")
    # a new lesson with no Trigger (the line kept the fact a fact): bad-line too
    fact_line = _line(type=None, kind=None, trigger=None, instruction=None,
                      fact="Still a fact, so no guard can watch for it.")
    no_trigger = batch.dry_run(env.home, _sheet(env.tmp, [fact_line], name="fact"),
                               actor="steward", hook_activation=True)
    assert [(i.state, i.kind) for i in no_trigger.items] == [("would-refuse", "bad-line")]
    assert "behavior record" in (no_trigger.items[0].detail or "")
    assert _rec(env.home, FACT).status == "routed"  # nothing written


# ------------------------------------------------------------- MAJOR-3


def test_with_activation_off_a_placed_lesson_is_not_moved_onto_a_hook(env):
    head = _head(env.home)
    preview = batch.dry_run(env.home, _sheet(env.tmp, [_line()]), actor="steward",
                            hook_activation=False)
    assert [(i.state, i.kind) for i in preview.items] == [("would-refuse", "destination-unavailable")]
    run = batch.run(env.home, _sheet(env.tmp, [_line()], name="run"), no_push=True,
                    actor="steward", hook_activation=False)
    (item,) = run.items
    assert (item.state, item.kind) == ("refused", "destination-unavailable")
    assert "loaded nowhere" in (item.detail or "") and "Keep the lesson where it is" in item.detail
    assert preview.items[0].detail == item.detail  # one refusal, the same in both
    assert _head(env.home) == head
    assert _rec(env.home, FACT).status == "routed"
    assert FACT in env.claude_md.read_text(encoding="utf-8")  # still loaded
    # control: with activation on the same line applies
    on = batch.dry_run(env.home, _sheet(env.tmp, [_line()], name="on"), actor="steward",
                       hook_activation=True)
    assert [i.state for i in on.items] == ["would-apply"]


def _routed_behavior(env, rid: str) -> None:
    create_record(env.home, make_behavior(scope="project", record_id=rid, trigger=TRIGGER,
                                          instruction=INSTRUCTION), project_path=env.host)
    commit_all(env.home, f"seed {rid}")
    verbs.route(env.home, rid, dest="claude-md", no_push=True)
    telemetry.flush(env.home, push=False)


def test_a_reroute_into_a_hook_has_the_same_rule(env):
    _routed_behavior(env, ROUTED_FACT)
    item = batch.SheetItem(n=1, id=ROUTED_FACT, verb="route",
                           fields={"dest": "hook", "hook": HOOK})
    off = batch._preview_reroute(env.home, item, "steward", True, False)
    assert (off.state, off.kind) == ("would-refuse", "destination-unavailable")
    with pytest.raises(verbs.DestinationUnavailable, match="loaded nowhere"):
        batch._dispatch_reroute(env.home, item, actor="steward", hook_activation=False,
                                is_hook_dest=True)
    assert (_rec(env.home, ROUTED_FACT).routing or {}).get("destination") == "claude-md"
    on = batch._preview_reroute(env.home, item, "steward", True, True)
    assert on.state == "would-apply", on.detail  # control


def test_the_budget_brief_offers_a_hook_only_while_activation_is_on(tmp_path, monkeypatch):
    on = " ".join(" ".join(steward_inputs._budget_decide_lines("case-x", hooks_on=True)).split())
    off = " ".join(" ".join(steward_inputs._budget_decide_lines("case-x", hooks_on=False)).split())
    assert "for a fact it is one `replace` line instead" in on
    assert "`dest: hook`" not in off and "a warning hook is not open now" in off
    home = make_env(tmp_path).ledger
    assert steward_inputs._hooks_on(home) is False  # the default reads as off
    monkeypatch.setattr(config, "hook_activation_enabled", lambda h: True)
    assert steward_inputs._hooks_on(home) is True


# ------------------------------------------------------------- MINOR-1


def test_a_rerun_with_another_hook_block_is_not_already_applied(env):
    first = batch.run(env.home, _sheet(env.tmp, [_line()]), no_push=True, actor="steward",
                      hook_activation=True)
    assert [i.state for i in first.items] == ["applied"], first.items[0].detail
    same = batch.run(env.home, _sheet(env.tmp, [_line()], name="same"), no_push=True,
                     actor="steward", hook_activation=True)
    assert [i.state for i in same.items] == ["already-applied"]  # control
    other = {**HOOK, "hook": {**HOOK["hook"], "warn_message": "Another message."}}
    changed = batch.run(env.home, _sheet(env.tmp, [_line(hook=other)], name="changed"),
                        no_push=True, actor="steward", hook_activation=True)
    (item,) = changed.items
    assert (item.state, item.kind) == ("refused", "bad-line"), item.detail
    new_id = _rec(env.home, FACT).superseded_by
    assert f"reconsider `route` on {new_id}" in (item.detail or "")


# ------------------------------------------------------------- MAJOR-2


def test_a_hook_switched_on_by_a_replace_is_announced(env, claude_dir):
    sheet = _sheet(env.tmp, [_line()])
    result = batch.run(env.home, sheet, no_push=True, actor="steward", hook_activation=True)
    (item,) = result.items
    assert item.state == "applied", item.detail
    new_id = _rec(env.home, FACT).superseded_by
    assert (claude_dir / "settings.json").exists()  # registered
    (row,) = effects.rows_for_sheet(env.home, sheet, result.items, hook_activation=True)
    assert (row["lesson"], row["verb"], row["hook_activated"]) == (new_id, "replace", True)
    assert notify.classify([row], broad_removal_threshold=99) == "hook-activated"
    # SA-B8: a resumed line has lost its receipt detail; the row still names
    # the new lesson, so the attempt's rows are recognised as recorded
    item.detail = None
    recorded = [row]
    effects.add_new_rows(
        recorded, effects.rows_for_sheet(env.home, sheet, result.items, hook_activation=True))
    assert recorded == [row]
    # control: the same row with activation off is no activation
    (quiet,) = effects.rows_for_sheet(env.home, sheet, result.items, hook_activation=False)
    assert quiet["hook_activated"] is False
    assert effects.activates_hook("route", "hook") and not effects.activates_hook("note", "hook")


def test_the_overseer_announces_a_hook_its_replace_switched_on(tmp_path, monkeypatch):
    """Through a real overseer run (fake sessions): a user fact on the user
    CLAUDE.md, parked as `hook`, decided by an overseer resolution whose
    sheet is the one replace line into a hook. The run's effect row names the
    new lesson and says the hook was switched on, which is what the inbox's
    "turned on a hook" item and the overseer's notice read."""
    home_dir = tmp_path / "fake-home"
    claude = home_dir / ".claude"
    (claude / "hooks").mkdir(parents=True)
    (claude / "skills").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("SELF_LEARN_CLAUDE_DIR", str(claude))
    home = make_env(tmp_path).ledger
    _enabled(monkeypatch)
    _silence_notifications(monkeypatch)
    (home / "config.yaml").write_text("overseer:\n  hook_activation: true\n", encoding="utf-8")
    commit_all(home, "enable hook activation")
    create_record(home, make_knowledge(scope="user", record_id=FACT, fact="An invented fact "
                  "about pkill -f matching its own command line."))
    commit_all(home, f"seed {FACT}")
    verbs.route(home, FACT, dest="claude-md", no_push=True)
    telemetry.flush(home, push=False)
    assert FACT in (claude / "CLAUDE.md").read_text(encoding="utf-8")  # control: loaded
    setup = tmp_path / "setup"
    setup.mkdir()
    _dump(setup / "parked.yaml", {
        "kind": "parked", "trigger": "nightly", "outcome": "parked",
        "records": [FACT], "scope": "user", "question": "a hook for this fact?",
        "parked_for": "overseer", "parked_reason": "hook",
        "evidence": [{"ref": f"record:{FACT}", "quote": "status: routed"}],
        "decision": {"verb": "parked", "because": "delegated", "confidence": "provisional"},
    })
    parked = cases.record(home, setup / "parked.yaml", actor="steward")
    case = {
        "kind": "resolution", "trigger": "weekly", "outcome": "replaced",
        "records": [FACT], "scope": "user", "supersedes": parked,
        "question": "should the fact become a warning on the call it is about?",
        "evidence": [{"ref": f"record:{FACT}", "quote": "status: routed"}],
        "decision": {
            "verb": "replace", "because": "a rule about one command", "confidence": "settled",
            "rewrite": {"ideas": [{"idea": "pkill -f matches its own command", "now": "loaded"}]},
        },
        "dependencies": {"statements": [], "user_model": [], "conditions": [], "capabilities": []},
    }

    def invoke(spec):
        if spec.label == "phase-a":
            _phase_a(spec.cwd)
        else:
            _phase_b_common(spec.cwd)
            _dump(spec.cwd / "case-fact-hook.yaml", case)
            _dump(spec.cwd / "sheet-fact-hook.yaml", {"version": 1, "items": [_line()]})
        return _ok()

    monkeypatch.setattr(overseer_run.invocation, "write_session", invoke)
    result = overseer_run.run(home, no_push=True)
    new_id = _rec(home, FACT).superseded_by
    assert new_id, result  # positive control: the replace landed
    manifests = sorted((home / "cases" / "runs").glob("*.json"))
    rows = [r for m in manifests for r in json.loads(m.read_text(encoding="utf-8")).get(
        "attention_effects") or [] if r.get("verb") == "replace"]
    assert [(r["lesson"], r["hook_activated"]) for r in rows] == [(new_id, True)], rows
    # the row names the new lesson and still says the fact's always-loaded
    # line changed (the overseer's notice counts it, 870845dd)
    assert rows[0]["always_loaded"] is True, rows
    assert (claude / "settings.json").exists()


# ------------------------------------------------------------- MINOR-2 (S-247)


def test_a_replace_into_a_deny_guard_too_broad_to_place_is_a_bad_line(env):
    broad = {
        "rationale": "Blocks the call.",
        "hook": {"tools": ["Bash"], "path_regex": "p*", "deny_message": "no"},
        "examples": {"allow": [{"tool_name": "Bash", "tool_input": {"command": ""}},
                               {"tool_name": "Bash", "tool_input": {}}],
                     "deny": [{"tool_name": "Bash", "tool_input": {"command": "pkill -f x"}},
                              {"tool_name": "Bash", "tool_input": {"command": "pgrep -f y"}}]},
    }
    preview = batch.dry_run(env.home, _sheet(env.tmp, [_line(hook=broad)]), actor="steward",
                            hook_activation=True)
    assert [(i.state, i.kind) for i in preview.items] == [("would-refuse", "bad-line")]
    assert "hook refused" in (preview.items[0].detail or "")
    assert _rec(env.home, FACT).status == "routed"
