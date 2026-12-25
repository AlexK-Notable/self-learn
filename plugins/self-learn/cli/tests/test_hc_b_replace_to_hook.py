"""S-243 (health check 2026-12-07): a placed fact becomes a hook in one line.

The live symptom: a `type: knowledge` lesson in the user's always-loaded
CLAUDE.md (a fact about one command) could not leave it for a warning hook.
The overseer tried twice and was refused both ways the ledger offered:

* `route` of the fact to `hook`: "hook destination needs a behavior record
  with a ## Trigger -- <id> is type 'knowledge'" (`ledger_ops.
  _generate_hook_script`: a guard watches for a Trigger; a fact has none);
* `replace` with `dest: hook`: refused outright ("a hook is written from a
  hook route's compile input, never from lesson text"), and a `replace`
  into a pending behavior lesson is refused for a placed lesson ("name a
  dest, so its line is never left unloaded"). Moving it took two runs, a
  replace that kept it in the file and then a reroute, and never happened.
* Two earlier replaces were refused for a missing `kind:` (a fact rewritten
  as behavior needs one). That refusal is right and its message names the
  fix; since S-156 (2026-11-14) the overseer's formats say so, and the
  steward's contract now says so on the hook route itself.

Pinned here: one `replace` line with `type: behavior`, a `kind`, `trigger`,
`instruction`, `dest: hook` and the route line's `hook` block makes the new
lesson a hook and takes the fact's line out of its file in one commit,
then runs the activation leg for the new lesson; the steward's and the
overseer's sheets only (a person's sheet is refused, as for a hook route);
its preview runs the same hook pre-flight; a re-run is already applied; the
shapes and the missing-kind refusal; and the steward's and the overseer's
instructions say the route exists. Synthetic ids and texts; no model call.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import _test_platform as requires
from self_learn import batch, steward_inputs, steward_prompt, telemetry, verbs, worker
from self_learn.hook_compiler import script_name
from self_learn.ledger_ops import create_record, find_record_path
from self_learn.overseer import formats
from self_learn.records import Record
from support import commit_all, git, make_env, make_knowledge
from test_steward import _dump_yaml

FACT = "lrn-ab300001"
FACT_TEXT = "A pkill -f pattern matches whole command lines, the calling shell's own included."
TRIGGER = "About to run pkill -f or pgrep -f with a pattern."
INSTRUCTION = (
    "Act on a PID you captured, or check the pattern cannot match this command; a -f "
    "pattern matches whole command lines, this shell's included."
)
HOOK = {
    "rationale": "Warns on a pgrep -f or pkill -f; the call still runs.",
    "hook": {
        "mode": "warn", "event": "PreToolUse", "tools": ["Bash"],
        "path_regex": r"(^|[;&|[:space:]])p(kill|grep)[[:space:]]+-[a-zA-Z]*f",
        "warn_message": "A -f pattern matches whole command lines, this shell's included.",
    },
    "examples": {
        "allow": [
            {"tool_name": "Bash", "tool_input": {"command": "pkill -x myserver"}},
            {"tool_name": "Bash", "tool_input": {"command": "pgrep -l node"}},
        ],
        "warn": [
            {"tool_name": "Bash", "tool_input": {"command": "pkill -f 'app --reindex'"}},
            {"tool_name": "Bash", "tool_input": {"command": "pgrep -af worker"}},
        ],
    },
}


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


class Env:
    def __init__(self, tmp_path: Path):
        sandbox = make_env(tmp_path)
        self.home = sandbox.ledger
        self.host = sandbox.host
        self.tmp = tmp_path
        self.claude_md = self.host / "CLAUDE.md"


@pytest.fixture
def env(tmp_path, claude_dir) -> Env:
    env = Env(tmp_path)
    create_record(env.home, make_knowledge(scope="project", record_id=FACT, fact=FACT_TEXT),
                  project_path=env.host)
    commit_all(env.home, f"seed {FACT}")
    verbs.route(env.home, FACT, dest="claude-md", no_push=True)
    # `route` spools telemetry; flush it now so no later flush moves HEAD
    telemetry.flush(env.home, push=False)
    assert FACT in env.claude_md.read_text(encoding="utf-8")  # positive control: placed
    return env


def _line(**extra) -> dict:
    line = {
        "id": FACT, "verb": "replace", "type": "behavior", "kind": "anti-pattern",
        "trigger": TRIGGER, "instruction": INSTRUCTION, "dest": "hook", "hook": HOOK,
        "because": "the fact is a rule about one command; a warning at the call reaches it",
    }
    line.update(extra)
    return {k: v for k, v in line.items() if v is not None}


def _sheet(tmp_path: Path, items: list[dict], name: str = "sheet") -> batch.Sheet:
    path = tmp_path / f"{name}.yaml"
    _dump_yaml(path, {"version": 1, "items": items})
    return batch.load_sheet(path)


def _rec(home: Path, rid: str) -> Record:
    return Record.from_path(find_record_path(home, rid))


def _head(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD").stdout.strip()


@pytest.mark.parametrize("actor", ["overseer", "steward"])
@requires.generated_hook
def test_one_replace_line_makes_a_placed_fact_a_hook(env, claude_dir, actor):
    before = _head(env.home)
    result = batch.run(env.home, _sheet(env.tmp, [_line()]), no_push=True, actor=actor,
                       hook_activation=True)
    (item,) = result.items
    assert item.state == "applied", item.detail
    old = _rec(env.home, FACT)
    assert old.status == "superseded" and old.superseded_by
    new = _rec(env.home, old.superseded_by)
    assert (new.type, new.kind, new.status) == ("behavior", "anti-pattern", "routed")
    assert (new.routing or {}).get("destination") == "hook"
    assert (new.routing or {}).get("by") == actor
    assert new.supersedes == FACT
    # the fact's line left the file, and the hook script is placed for the new lesson
    assert FACT not in env.claude_md.read_text(encoding="utf-8")
    assert (claude_dir / "hooks" / script_name(new.id, TRIGGER)).is_symlink()
    # one replace commit, then the activation leg's commit
    subjects = git(env.home, "log", f"{before}..HEAD", "--format=%s").stdout.splitlines()
    assert any(s.startswith(f"self-learn: replace {FACT} → {new.id}") for s in subjects), subjects
    assert any(h.get("event") == "hook-activated" for h in new.history)  # activation ran
    assert f"made {new.id}" in (item.detail or "")
    # a re-run of the same line is already applied
    again = batch.run(env.home, _sheet(env.tmp, [_line()], name="again"), no_push=True, actor=actor,
                       hook_activation=True)
    assert [i.state for i in again.items] == ["already-applied"]


def test_the_preview_runs_the_hook_pre_flight_and_writes_nothing(env):
    head = _head(env.home)
    ok = batch.dry_run(env.home, _sheet(env.tmp, [_line()]), actor="overseer",
                        hook_activation=True)
    assert [i.state for i in ok.items] == ["would-apply"], ok.items
    # an example the generated script gets wrong refuses the line, in preview as in the run
    broken = {**HOOK, "examples": {**HOOK["examples"], "allow": [
        {"tool_name": "Bash", "tool_input": {"command": "pkill -f oops"}},
        {"tool_name": "Bash", "tool_input": {"command": "pgrep -l node"}},
    ]}}
    bad = batch.dry_run(env.home, _sheet(env.tmp, [_line(hook=broken)], name="bad"),
                        actor="overseer",
                        hook_activation=True)
    assert [i.state for i in bad.items] == ["would-refuse"], bad.items
    assert _head(env.home) == head
    assert _rec(env.home, FACT).status == "routed"


def test_a_person_s_sheet_is_refused_as_for_a_hook_route(env):
    head = _head(env.home)
    result = batch.run(env.home, _sheet(env.tmp, [_line()]), no_push=True, actor="human")
    (item,) = result.items
    assert item.state == "refused" and "a hook route is refused inside a batch" in (item.detail or "")
    preview = batch.dry_run(env.home, _sheet(env.tmp, [_line()], name="p"), actor="human")
    assert [i.state for i in preview.items] == ["would-refuse"]
    assert _head(env.home) == head and _rec(env.home, FACT).status == "routed"


def test_the_refusals_that_remain_name_their_fix(env):
    # no kind: a fact rewritten as behavior needs one (the 2026-11-13 refusal)
    no_kind = batch.dry_run(env.home, _sheet(env.tmp, [_line(kind=None)]), actor="overseer",
                        hook_activation=True)
    assert [i.state for i in no_kind.items] == ["would-refuse"]
    assert "needs `kind:` on the line" in (no_kind.items[0].detail or "")
    # a route of the fact itself to a hook: a guard needs a Trigger (the 2026-11-16 refusal)
    route = batch.dry_run(env.home, _sheet(env.tmp, [
        {"id": FACT, "verb": "route", "dest": "hook", "hook": HOOK}], name="r"), actor="overseer",
                        hook_activation=True)
    assert [i.state for i in route.items] == ["would-refuse"]
    # dest: hook with no compile input, and a compile input with another dest
    with pytest.raises(verbs.SheetLineError, match="never from lesson text"):
        verbs.replace_lesson(env.home, FACT, because="b", type="behavior", kind="anti-pattern",
                             trigger=TRIGGER, instruction=INSTRUCTION, dest="hook", no_push=True)
    with pytest.raises(batch.BatchError, match="needs dest: hook"):
        _sheet(env.tmp, [_line(dest="claude-md")], name="shape")
    with pytest.raises(batch.BatchError, match="missing"):
        _sheet(env.tmp, [_line(hook={"rationale": "r"})], name="shape2")
    assert _rec(env.home, FACT).status == "routed"


def test_the_steward_and_the_overseer_are_told_the_route_exists():
    contract = " ".join(steward_prompt._render_output_contract().split())
    assert "ONE `replace` line makes it a hook" in contract
    assert "hook" in batch.PERMITTED_KEYS["replace"]
    budget = " ".join(" ".join(steward_inputs._budget_decide_lines("case-x")).split())
    assert "for a fact it is one `replace` line instead" in budget
    method = " ".join(
        (worker.package_skill_refs() / "steward-method.md").read_text(encoding="utf-8").split()
    )
    assert "one `replace` line makes it a hook" in method
    overseer = " ".join(formats._REPLACE_RULES)
    assert "becomes a hook in ONE `replace` line" in overseer
