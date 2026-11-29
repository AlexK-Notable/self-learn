"""Windows prompts for self-learn's agents (lane w13-prompts, Part 2).

The owner's ruling, 2026-11-28: "windows gets its own prompt for the lesson
analyst, and any other agent that requires windows specific instruction".
Everything Linux sends to a model stays byte for byte what master sent: the
golden digests below were taken from master ``eb6a71a6`` in this lane's first
commit, before any product edit, and every Linux composition is compared
with them. The compositions are normalised only where a run differs by
construction (the scratch folder's path, and digests computed over it).
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import os

import pytest

from support import make_behavior, make_env

GOLDEN = Path(__file__).parent / "fixtures" / "windows_prompts_golden.json"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normalise(text: str, root: Path) -> str:
    text = text.replace(str(root), "<ROOT>")
    text = re.sub(r"/home-[0-9a-f]{8}/", "/home-<HASH>/", text)
    return re.sub(r"\b[0-9a-f]{64}\b", "<SHA256>", text)


def _scratch(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path.resolve()
    monkeypatch.setenv("HOME", str(root / "home"))
    monkeypatch.setenv("SELF_LEARN_CLAUDE_DIR", str(root / "claude-dir-empty"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(root / "xdg-cache"))
    (root / "home").mkdir()
    return root


def linux_compositions(tmp_path: Path, monkeypatch) -> dict[str, str]:
    """What each agent with a Windows variant is sent, composed as on Linux,
    normalised. Keys name the agent and the part of what it is sent."""
    from self_learn import analyst, ask, premise_tool, worker
    from self_learn.ledger import discover_buckets
    from self_learn.ledger_ops import create_record, queue
    from self_learn import steward_prompt
    from self_learn.overseer import formats as overseer_formats
    from self_learn.overseer import run as overseer_run

    root = _scratch(tmp_path, monkeypatch)
    env = make_env(root, skills=("s",))
    record = make_behavior(scope="skill:s", record_id="lrn-13000000",
                           created_at="2026-11-28T00:00:00Z")
    create_record(env.ledger, record)
    (bucket,) = [b for b in discover_buckets(env.ledger) if b.scope == "skill" and b.name == "s"]
    (entry,) = [e for e in queue(bucket, include_deferred=True) if e.record.id == record.id]
    batch, _roster = worker.compose_batch_prompt(env.ledger, [entry])
    single, _roster = worker.compose_single_prompt(env.ledger, entry)
    out = {
        "analyst.doctrine": analyst.doctrine_path().read_text(encoding="utf-8"),
        "worker.batch_prompt": batch,
        "analyst.single_prompt": single,
        "ask.doctrine": ask.ASK_DOCTRINE,
        "ask.tools": json.dumps([[t[0], t[1]] for t in ask.AskTools._TOOLS], ensure_ascii=False),
        "premise_tool.definition": json.dumps(premise_tool.TOOL_DEFINITION, sort_keys=True,
                                              ensure_ascii=False),
        "overseer.phase_b_prompt": overseer_run._phase_b_prompt(
            root / "stage", ("case-a",), ("case-b",)),
        "overseer.phase_b_prompt_no_discovery": overseer_run._phase_b_prompt(
            root / "stage", (), (), discovery=False),
        "overseer.formats_readme_b": overseer_formats._rules("B"),
        "steward.output_contract": steward_prompt._render_output_contract(()),
        "steward.output_contract_owned": steward_prompt._render_output_contract(("s",)),
    }
    return {k: _normalise(v, root) for k, v in out.items()}


@pytest.mark.skipif(os.name == "nt", reason="Linux composition: compared with master's bytes on Linux")
def test_linux_compositions_are_masters_bytes(tmp_path, monkeypatch):
    """Every Linux composition an agent with a Windows variant is sent is
    exactly master's (``eb6a71a6``), digest for digest."""
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    got = {k: _sha(v) for k, v in linux_compositions(tmp_path, monkeypatch).items()}
    assert got == golden["sha256"]


# ====================================================== the Windows variants

from self_learn import prompt_platform, prompts_windows  # noqa: E402

WINDOWS = os.name == "nt"

#: What the inventory found wrong or misleading on Windows in each agent's
#: Linux text (the lane report's table); none may reach a Windows prompt.
LINUX_ONLY = {
    "analyst": ("/x/configuration.yaml", "/x/.storage/core.config", "/y/.storage/auth",
                "pkill -x myserver", "pgrep -l node",
                "subset of Edit | Write | Bash — the tools with",
                "or Bash .tool_input.command — never the raw JSON"),
    "steward": ("(Edit, Write) or the command (Bash); a warning hook matches a Bash command's",),
    "premise_tool": ("`systemctl show", "`pacman -Q`", "Paths are absolute or start with ~/"),
    "overseer": ("A helper is bash or standard-library Python",),
}
#: Lines of the steward's contract that must not survive as they are.
STEWARD_LINUX_LINES = ("      package       name", "      systemd-show  property, scope, unit")
#: What each agent's Windows text must say.
WINDOWS_SAYS = {
    "analyst": ("You are running on native Windows", "**PowerShell** tool by default",
                "`Remove-Item -Recurse x`", "[Rr]emove-[Ii]tem", "`(?i)`", "(write `[0-9]`)",
                "C:\\Users\\you\\ha\\.storage\\auth", "What a guard cannot see"),
    "steward": ("also watches Claude Code's PowerShell tool", "rm -rf and Remove-Item -Recurse",
                "unavailable on Windows: no systemd", "ON THIS WINDOWS MACHINE"),
    "premise_tool": ("unavailable on this", "Windows machine start with a drive letter"),
    "overseer": ("A helper is standard-library Python (this machine runs Windows",),
}


@pytest.fixture
def windows_switch(monkeypatch):
    """The platform switch the composers read, set to Windows: on Windows
    the real one (nothing patched), on Linux set by the test."""
    if not WINDOWS:
        monkeypatch.setattr(prompt_platform, "windows", lambda: True)
    assert prompt_platform.windows() is True


def _linux(monkeypatch):
    monkeypatch.setattr(prompt_platform, "windows", lambda: False)


def _texts(root: Path) -> dict[str, str]:
    """Each agent's composed text for the switch as it is now."""
    from self_learn import premise_tool, steward_prompt
    from self_learn.overseer import formats as overseer_formats

    stage = root / f"stage-{len(list(root.glob('stage-*')))}"
    stage.mkdir()
    overseer_formats.write(stage, "B")
    home = root / "ledger"
    home.mkdir(exist_ok=True)
    return {
        "steward": steward_prompt._render_output_contract(()),
        "premise_tool": premise_tool.build_toolset(home).tools[0].description,
        "overseer_readme": (stage / "formats" / "README.md").read_text(encoding="utf-8"),
    }


def test_every_windows_delta_finds_its_passage(tmp_path, monkeypatch):
    """Each delta replaces an exact passage of the shared Linux text; all of
    them are still there, so no Windows prompt falls back to carrying the
    Linux passage beside the Windows one."""
    from self_learn import analyst
    from self_learn.overseer import run as overseer_run

    _linux(monkeypatch)
    root = _scratch(tmp_path, monkeypatch)
    texts = _texts(root)
    doctrine = analyst.doctrine_path().read_text(encoding="utf-8")
    phase_b = overseer_run._phase_b_prompt(root / "stage", ("case-a",), ("case-b",))
    assert prompts_windows.missing_passages(
        doctrine, texts["steward"].split("\n"), texts["premise_tool"], phase_b,
        texts["overseer_readme"]) == []
    # control: a text without them is reported, one line per passage
    assert len(prompts_windows.missing_passages("", [], "", "", "")) == (
        1 + len(prompts_windows._STEWARD_LINES) + 1 + len(prompts_windows._PREMISE_TOOL) + 2)


def _check(agent: str, text: str) -> None:
    for said in WINDOWS_SAYS[agent]:
        assert said in text, (agent, said)
    for linux in LINUX_ONLY[agent]:
        assert linux not in text, (agent, linux)


def test_the_windows_compositions_say_windows_and_nothing_linux_only(tmp_path, monkeypatch, windows_switch):
    """With the switch on (for real on Windows), each agent's composed text
    carries its Windows instructions and none of the passages the inventory
    found misleading there; the delta changes nothing else."""
    from self_learn import analyst, worker
    from self_learn.ledger import discover_buckets
    from self_learn.ledger_ops import create_record, queue

    root = _scratch(tmp_path, monkeypatch)
    windows = _texts(root)
    _check("steward", windows["steward"])
    for line in STEWARD_LINUX_LINES:
        assert line not in windows["steward"].split("\n")
    _check("premise_tool", windows["premise_tool"])
    _check("overseer", windows["overseer_readme"])
    assert "watches Claude Code's\nPowerShell tool" in windows["overseer_readme"]
    doctrine = analyst.doctrine_path().read_text(encoding="utf-8")
    _check("analyst", prompts_windows.routing_doctrine(doctrine))

    env = make_env(root, skills=("s",))
    record = make_behavior(scope="skill:s", record_id="lrn-13000001", created_at="2026-11-28T00:00:00Z")
    create_record(env.ledger, record)
    (bucket,) = [b for b in discover_buckets(env.ledger) if b.scope == "skill" and b.name == "s"]
    (entry,) = [e for e in queue(bucket, include_deferred=True) if e.record.id == record.id]
    batch_windows, _roster = worker.compose_batch_prompt(env.ledger, [entry])
    _check("analyst", batch_windows)

    _linux(monkeypatch)
    linux = _texts(root)
    batch_linux, _roster = worker.compose_batch_prompt(env.ledger, [entry])
    assert batch_windows == batch_linux.replace(doctrine, prompts_windows.routing_doctrine(doctrine))
    assert batch_windows != batch_linux  # control: the delta did something
    assert windows["steward"] == "\n".join(prompts_windows.steward_contract(linux["steward"].split("\n")))
    assert windows["premise_tool"] == prompts_windows.premise_tool_description(linux["premise_tool"])
    assert windows["overseer_readme"] == prompts_windows.overseer_formats(
        {"README.md": linux["overseer_readme"]})["README.md"]
    for agent, key in (("steward", "steward"), ("premise_tool", "premise_tool"),
                       ("overseer", "overseer_readme")):
        for said in WINDOWS_SAYS[agent]:
            assert said not in linux[key], (agent, said)  # Linux never sees the Windows text


# ------------------------------------------- the call sites, through the fake SDK


@pytest.fixture
def captured(ledger, monkeypatch):  # noqa: F811 - `ledger` is the e2e fixture, imported below
    """What every session is sent: the appended system prompt (inline or
    through its file) and the user message, as the fake SDK client sees them."""
    from self_learn.invocation_sdk import backend
    import test_windows_sdk_e2e as e2e

    seen: list[tuple[str, str]] = []

    class Capture(e2e.Actor):
        def __init__(self, options):
            super().__init__(options)
            system = getattr(options, "system_prompt", None)
            self._system = (system.get("append") or "") if isinstance(system, dict) else ""
            extra = getattr(options, "extra_args", None) or {}
            self._system_file = extra.get("append-system-prompt-file")

        async def query(self, prompt: str) -> None:
            system = self._system
            if self._system_file:
                system += Path(self._system_file).read_text(encoding="utf-8")
            seen.append((system, prompt))
            await super().query(prompt)

    monkeypatch.setattr(backend, "ClaudeSDKClient", Capture)
    return seen


from test_windows_sdk_e2e import ledger, run, teach_behaviour  # noqa: E402,F401


@pytest.mark.parametrize("platform", ["windows", "linux"])
def test_each_agent_is_sent_its_systems_text(ledger, captured, capsys, monkeypatch, platform):
    """The one-shot analyst (``teach --route``), the worker, the steward and
    the overseer, each through ``cli.main`` with the fake SDK: on the
    Windows switch (real on Windows) each is sent its Windows text, on the
    Linux switch none is."""
    from self_learn.overseer import run as overseer_run

    if platform == "linux":
        _linux(monkeypatch)
    elif not WINDOWS:
        monkeypatch.setattr(prompt_platform, "windows", lambda: True)
    on = platform == "windows"

    teach_behaviour(capsys, "--route")
    (system, prompt), = captured
    assert prompt.startswith("Choose the routing destination")
    assert ("You are running on native Windows" in system) is on
    assert ("### 5.1 Hook proposals" in system)  # control: the doctrine is there
    captured.clear()

    teach_behaviour(capsys)
    code, out, err = run(capsys, "worker", "run", "--json")
    assert code == 0, (out, err)
    (system, prompt), = captured
    assert "You are the self-learn routing analyst worker" in prompt
    assert ("You are running on native Windows" in prompt) is on
    assert ("- {tool_name: Edit, tool_input: {file_path: /x/configuration.yaml}}" in prompt) is not on
    captured.clear()

    code, out, err = run(capsys, "steward", "run", "--dry-run", "--json")
    assert code == 0, (out, err)
    briefs = [system for system, _prompt in captured]
    assert briefs and all("A HOOK (a script that runs on a tool call" in b for b in briefs)  # control
    assert all(("also watches Claude Code's PowerShell tool" in b) is on for b in briefs)
    captured.clear()

    code, out, err = run(capsys, "overseer", "run", "--dry-run", "--json")
    assert code == 0, (out, err)
    phase_b = [p for _s, p in captured if "You are in phase B now." in p or
               "The evidence-first view is complete" in p]
    assert phase_b, [p[:80] for _s, p in captured]
    stage = overseer_run.workspace_dir(ledger.ledger)
    readme = (stage / "formats" / "README.md").read_text(encoding="utf-8")
    prompt_b = (stage / "prompt-b.md").read_text(encoding="utf-8")
    for text in (readme, prompt_b):
        assert ("A helper is standard-library Python (this machine runs Windows" in text) is on
        assert ("A helper is bash or standard-library Python" in text) is not on


# --------------------------------- a proposal written to the Windows instructions


def _doctrine_examples() -> list[tuple[dict, dict]]:
    from ruamel.yaml import YAML

    blocks = re.findall(r"```yaml\n(.*?)```", prompts_windows.DOCTRINE_51, re.S)
    out = []
    for block in blocks:
        data = YAML(typ="safe").load(block)
        out.append((data["hook"], data["examples"]))
    return out


def test_the_windows_doctrine_has_three_example_guards():
    hooks = [hook for hook, _examples in _doctrine_examples()]
    assert [h["tools"] for h in hooks] == [["Edit", "Write"], ["Bash"], ["Bash"]]
    assert [h.get("mode", "deny") for h in hooks] == ["deny", "deny", "warn"]


@pytest.mark.parametrize("index", [0, 1, 2])
def test_a_proposal_written_to_the_windows_instructions_validates_compiles_and_replays(
        tmp_path, index):
    """Each example guard of the Windows §5.1, as a proposal: it validates
    (on Linux grep -E judges the pattern, on Windows the evaluator), its
    examples replay green against the guard this system runs (the Bash
    script on Linux, the rule evaluator on Windows), the rule Windows builds
    lists PowerShell, and every command example is decided the same under
    the PowerShell tool."""
    from self_learn import hook_compiler, hook_rules
    from self_learn.ledger_ops import validate_proposal
    from support import proposal_dict

    hook, examples = _doctrine_examples()[index]
    rid, trigger = "lrn-13000002", "About to run a guarded thing"
    validate_proposal(proposal_dict(scope="skill:s", destination="hook", alternates=["skill-md"],
                                    hook=hook, examples=examples))
    script = hook_compiler.script_for_hook(rid, trigger, hook)
    path = tmp_path / hook_compiler.script_name(rid, trigger)
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    assert hook_compiler.replay_examples(path, examples, hook, rid) == []
    rule = hook_rules.load_rule(hook_compiler.rule_artifact_for_hook(
        rid, trigger, hook, examples, powershell=True))
    assert hook_rules.check_examples(rule) == []
    verdicts = ("allow", "warn") if hook.get("mode") == "warn" else ("allow", "deny")
    commands = [(v, e) for v in verdicts for e in examples[v] if e["tool_name"] == "Bash"]
    for verdict, example in commands:
        as_pwsh = {"tool_name": "PowerShell", "tool_input": example["tool_input"]}
        assert hook_rules.evaluate(rule, json.dumps(as_pwsh).encode()).verdict == verdict, example
    if "Bash" in hook["tools"]:
        assert rule.tools[:2] == ("Bash", "PowerShell") and commands
        spellings = " ".join(e["tool_input"]["command"] for _v, e in commands)
        if index == 1:  # the built-in guard shows both spellings
            assert "rm -rf" in spellings and "Remove-Item -Recurse" in spellings
