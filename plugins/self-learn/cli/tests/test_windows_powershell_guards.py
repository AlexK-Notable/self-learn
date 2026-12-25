"""Guards that see PowerShell on native Windows (S-198, Part 1).

Claude Code on native Windows has a ``PowerShell`` tool beside ``Bash``; a
PreToolUse hook receives its command in ``tool_input.command``, the Bash
tool's field (https://code.claude.com/docs/en/tools-reference.md, "PowerShell
tool": "Match ``Bash|PowerShell`` in hooks that inspect shell commands"). A
guard whose lesson names the Bash tool therefore registers on Windows for
both tools, with the one pattern it carries: the settings entry's matcher,
the rule file's tools, the evaluator's tool check, deactivation's identity
and the doctor agree. The lesson's record names Bash only, so a ledger
shared with Linux reads it unchanged, and on Linux the generated guard and
its settings entry are what master made.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess

import pytest

from self_learn import hook_activation, hook_compiler, hook_rules, powershell_spelling, selfcheck
from self_learn.hook_compiler import script_name
from self_learn.records import Record

from test_windows_hook_activation import (  # noqa: F401 - `win` is a fixture
    DENY,
    DENY_EXAMPLES,
    RID,
    TRIGGER,
    Win,
    _entry,
    _evaluate,
    _settings,
    _write_settings,
    win,
)

WINDOWS = os.name == "nt"
windows = pytest.mark.skipif(not WINDOWS, reason="native Windows guards")

WARN_BASH = {"mode": "warn", "event": "PreToolUse", "tools": ["Bash"],
             "path_regex": r"(^|[;&|[:space:]])p(kill|grep)[[:space:]]+-[a-zA-Z]*f",
             "warn_message": "a -f pattern can match this shell too"}
WARN_BASH_EXAMPLES = {
    "allow": [{"tool_name": "Bash", "tool_input": {"command": "pkill -x myserver"}}],
    "warn": [{"tool_name": "Bash", "tool_input": {"command": "pkill -f 'app --reindex'"}}],
}
EDIT = {"tools": ["Edit", "Write"], "path_regex": r"\.storage", "deny_message": "stop HA first"}
EDIT_EXAMPLES = {
    "allow": [{"tool_name": "Edit", "tool_input": {"file_path": "C:\\ha\\configuration.yaml"}}],
    "deny": [{"tool_name": "Edit", "tool_input": {"file_path": "C:\\ha\\.storage\\auth"}}],
}


def _call(tool: str, command: str) -> dict:
    return {"tool_name": tool, "tool_input": {"command": command}}


def _bytes(payload: dict) -> bytes:
    return json.dumps(payload).encode("utf-8")


def _rule(block: dict, examples: dict | None, *, powershell: bool) -> dict:
    return hook_compiler.rule_artifact_for_hook(RID, TRIGGER, block, examples, powershell=powershell)


def _rule_path(tmp_path, block: dict, examples: dict | None, *, powershell: bool):
    path = tmp_path / f"rule {len(list(tmp_path.glob('*.json')))}.rule.json"
    path.write_bytes(hook_rules.dumps_rule(_rule(block, examples, powershell=powershell)))
    return path


# ============================================================ both systems


def test_registered_tools_adds_powershell_after_bash_only():
    assert hook_rules.registered_tools(["Bash"]) == ["Bash", "PowerShell"]
    assert hook_rules.registered_tools(["Bash", "Edit"]) == ["Bash", "PowerShell", "Edit"]
    assert hook_rules.registered_tools(["Edit", "Write"]) == ["Edit", "Write"]
    assert hook_rules.registered_tools(["Bash", "PowerShell"]) == ["Bash", "PowerShell"]
    assert hook_activation.registered_matcher({"tools": ["Bash"]}) == "Bash|PowerShell"
    assert hook_activation.earlier_matcher({"tools": ["Bash"]}) == "Bash"
    assert hook_activation.earlier_matcher({"tools": ["Edit", "Write"]}) is None


#: The guard script and Linux settings entry master (eb6a71a6) generated
#: for each fixture: script digest and snippet text.
#: The deny digests re-measured 2026-12-24 (UI-B10): one line of every deny
#: guard changed, the blank-input test.
MASTER_GUARDS = {
    "deny-bash": ("a9bbbac698a8d98ba98f205b44a74f371d62b980b1605f889904118c70ec8158", "Bash", DENY),
    "warn-bash": ("161a719cab7822f6c5c2855d4df464d4e8ea220e29a1695c79a6ae752e050c7a", "Bash", WARN_BASH),
    "deny-edit-write": ("c5cb3645767de0e09fbe9ddc66396125bf9caa41369ee72b7311bc959acc3dc0", "Edit|Write",
                        {"tools": ["Edit", "Write"], "path_regex": r"\.storage/",
                         "deny_message": "stop the HA container first"}),
    "warn-post-edit": ("a537b2ad809daf1a1140fd70431d285ff61baa0972a46a63ab392164652a6a35", "Edit|Write",
                       {"mode": "warn", "event": "PostToolUse", "tools": ["Edit", "Write"],
                        "path_regex": r"\.storage/", "warn_message": "HA rewrites .storage on shutdown"}),
    "deny-bash-edit": ("fcdea5c3908efd131be1f297a1bd16139b5bdca3dad10e998140792f3b702b69", "Bash|Edit",
                       {"tools": ["Bash", "Edit"], "path_regex": r"secret", "deny_message": "no"}),
}


@pytest.mark.parametrize("key", sorted(MASTER_GUARDS))
def test_the_generated_guard_and_its_linux_entry_are_masters(key):
    """The Bash script (the approved bytes on every system) and the Linux
    settings entry are byte for byte master's: the PowerShell twin lives in
    the Windows rule and registration only."""
    digest, matcher, block = MASTER_GUARDS[key]
    script = hook_compiler.script_for_hook(RID, TRIGGER, block)
    assert hashlib.sha256(script.encode()).hexdigest() == digest
    name = script_name(RID, TRIGGER)
    event = hook_compiler.hook_event(block)
    snippet = hook_compiler.settings_snippet(list(block["tools"]), name, event=event)
    assert snippet == (f'"{event}": [{{"matcher": "{matcher}", "hooks": [{{"type": "command", '
                       f'"command": "$HOME/.claude/hooks/{name}"}}]}}]')


def test_a_two_tool_rule_decides_powershell_as_bash_and_keeps_the_script():
    """The rule Windows builds lists PowerShell after Bash and names the same
    script; a PowerShell call is decided exactly as the Bash call with the
    same command; a guard on Edit/Write gets no twin."""
    one = _rule(DENY, DENY_EXAMPLES, powershell=False)
    two = _rule(DENY, DENY_EXAMPLES, powershell=True)
    assert (one["tools"], two["tools"]) == (["Bash"], ["Bash", "PowerShell"])
    assert two["fields"] == {"Bash": "command", "PowerShell": "command"}
    assert two["script_sha256"] == one["script_sha256"] and two["error_lines"] == one["error_lines"]
    rule = hook_rules.load_rule(two)
    for command in ("rm -rf C:\\build", "cd x; rm -rf y", "ls -la", "Remove-Item -Recurse x"):
        bash = hook_rules.evaluate(rule, _bytes(_call("Bash", command)))
        pwsh = hook_rules.evaluate(rule, _bytes(_call("PowerShell", command)))
        assert (pwsh.verdict, pwsh.exit_code, pwsh.stdout, pwsh.stderr) == (
            bash.verdict, bash.exit_code, bash.stdout, bash.stderr), command
    assert hook_rules.evaluate(rule, _bytes(_call("PowerShell", "rm -rf x"))).verdict == "deny"
    edit = _rule(EDIT, EDIT_EXAMPLES, powershell=True)
    assert edit["tools"] == ["Edit", "Write"]
    decided = hook_rules.evaluate(hook_rules.load_rule(edit),
                                  _bytes(_call("PowerShell", "notepad C:\\ha\\.storage\\auth")))
    assert (decided.verdict, decided.reason) == ("allow", "other-tool")


def test_a_rule_built_before_the_twin_still_loads_and_ignores_powershell():
    """A rule file an earlier self-learn placed (Bash only) keeps deciding
    Bash calls, so an upgrade never makes a deny guard fail closed, and lets
    PowerShell through (the doctor names it until recompile brings it
    forward)."""
    rule = hook_rules.load_rule(_rule(DENY, DENY_EXAMPLES, powershell=False))
    assert hook_rules.evaluate(rule, _bytes(_call("Bash", "rm -rf x"))).verdict == "deny"
    got = hook_rules.evaluate(rule, _bytes(_call("PowerShell", "rm -rf x")))
    assert (got.verdict, got.reason) == ("allow", "other-tool")


@pytest.mark.parametrize("tools", [["PowerShell"], ["PowerShell", "Bash"], ["Bash", "PowerShell", "PowerShell"],
                                   ["Edit", "PowerShell"]])
def test_the_loader_refuses_a_twin_out_of_place(tools):
    art = _rule(DENY, None, powershell=True)
    art["tools"] = tools
    art["fields"] = {t: "command" if t in ("Bash", "PowerShell") else "file_path" for t in tools}
    art["digest"] = hook_rules.rule_digest(art)
    with pytest.raises(hook_rules.RuleError, match="bad tools"):
        hook_rules.load_rule(art)
    art["tools"], art["fields"] = ["Bash", "PowerShell"], {"Bash": "command", "PowerShell": "command"}
    art["digest"] = hook_rules.rule_digest(art)
    assert hook_rules.load_rule(art).tools == ("Bash", "PowerShell")  # control


def test_a_powershell_call_is_matched_raw_by_a_warning(tmp_path):
    """The S-133 command view is Bash's quoting: under the Bash tool a
    commit message that only mentions the pattern is hidden; under PowerShell
    the command is matched as written first, so the warning fires on that
    quoted mention (the documented direction: louder than Bash, never
    quieter; the next test shows the view as PowerShell's second chance)."""
    path = _rule_path(tmp_path, WARN_BASH, WARN_BASH_EXAMPLES, powershell=True)
    command = "git commit -m 'stop using pkill -f here'"
    line = hook_compiler.warn_output("PreToolUse", RID, WARN_BASH["warn_message"]) + "\n"
    assert _evaluate(path, _bytes(_call("Bash", command)), "warn") == (0, b"", b"")
    assert _evaluate(path, _bytes(_call("PowerShell", command)), "warn") == (0, line.encode(), b"")
    assert _evaluate(path, _bytes(_call("PowerShell", "pkill -x a")), "warn") == (0, b"", b"")


#: The fix-round-1 reviewer's example: a warning pattern that matches only
#: once the message body is blanked by the Bash view.
VIEW_ONLY = {"mode": "warn", "event": "PreToolUse", "tools": ["Bash"],
             "path_regex": "-m [^ ]+ --no-verify", "warn_message": "do not skip the hooks"}
VIEW_ONLY_EXAMPLES = {
    "allow": [{"tool_name": "Bash", "tool_input": {"command": "git commit -m 'fix bug'"}}],
    "warn": [{"tool_name": "Bash", "tool_input": {"command": "git commit -m 'fix bug' --no-verify"}}],
}


def test_a_powershell_warning_takes_the_bash_view_as_a_second_chance(tmp_path):
    """A warning that matches only the view (``-m [^ ]+ --no-verify``
    against ``git commit -m 'fix bug' --no-verify``, whose raw ``[^ ]+``
    stops at ``'fix``) warns under PowerShell exactly as under Bash: the raw
    text does not match, so the view is tried. A deny guard keeps matching
    raw: the same pattern as deny lets the raw text through under both."""
    command = "git commit -m 'fix bug' --no-verify"
    path = _rule_path(tmp_path, VIEW_ONLY, VIEW_ONLY_EXAMPLES, powershell=True)
    line = (hook_compiler.warn_output("PreToolUse", RID, VIEW_ONLY["warn_message"]) + "\n").encode()
    for tool in ("Bash", "PowerShell"):
        assert _evaluate(path, _bytes(_call(tool, command)), "warn") == (0, line, b""), tool
        assert _evaluate(path, _bytes(_call(tool, "git commit -m 'fix bug'")), "warn") == (0, b"", b"")
    deny = {"tools": ["Bash"], "path_regex": VIEW_ONLY["path_regex"], "deny_message": "no"}
    rule = hook_rules.load_rule(_rule(deny, None, powershell=True))
    for tool in ("Bash", "PowerShell"):
        assert hook_rules.evaluate(rule, _bytes(_call(tool, command))).verdict == "allow", tool
        assert hook_rules.evaluate(rule, _bytes(_call(tool, "git commit -m x --no-verify"))).verdict == "deny"


def test_a_two_tool_rule_replays_its_examples_as_powershell_calls_too():
    """Every stored Bash example of a rule that lists PowerShell is replayed
    as a PowerShell call: a wrong expectation is reported twice, once per
    tool; a warning whose example fires only through the view builds, since
    its PowerShell replay warns too; a rule without the twin replays once."""
    art = _rule(DENY, DENY_EXAMPLES, powershell=True)
    assert hook_rules.check_examples(hook_rules.load_rule(art)) == []  # control
    art["examples"] = [{"input": _call("Bash", "rm -rf x"), "expect": "allow"}]
    art["digest"] = hook_rules.rule_digest(art)
    problems = hook_rules.check_examples(hook_rules.load_rule(art))
    assert len(problems) == 2 and "replayed as a PowerShell call" in problems[1], problems
    assert '"tool_name": "PowerShell"' in problems[1]
    one = _rule(DENY, None, powershell=False)
    one["examples"] = [{"input": _call("Bash", "rm -rf x"), "expect": "allow"}]
    one["digest"] = hook_rules.rule_digest(one)
    assert len(hook_rules.check_examples(hook_rules.load_rule(one))) == 1
    built = _rule(VIEW_ONLY, VIEW_ONLY_EXAMPLES, powershell=True)  # raises if a replay disagrees
    assert built["tools"] == ["Bash", "PowerShell"]


def test_the_evaluate_program_blocks_powershell_hook_json_as_bash(tmp_path):
    """Real hook JSON through ``self-learn-hook evaluate``: a PowerShell call
    is blocked with the Bash call's exit code and line; a call it does not
    match passes both ways."""
    path = _rule_path(tmp_path, DENY, DENY_EXAMPLES, powershell=True)
    blocked = (2, b"", f"self-learn {RID}: never rm -rf here\n".encode())
    for tool in ("Bash", "PowerShell"):
        assert _evaluate(path, _bytes(_call(tool, "rm -rf C:\\x"))) == blocked, tool
        assert _evaluate(path, _bytes(_call(tool, "Get-ChildItem"))) == (0, b"", b""), tool


@pytest.mark.parametrize(("block", "examples", "expect"), [
    (DENY, DENY_EXAMPLES, ["rm (PowerShell: Remove-Item)"]),
    (DENY, {"deny": [_call("Bash", "rm -rf x"), _call("Bash", "Remove-Item -Recurse -Force x")]}, []),
    ({"tools": ["Bash"], "path_regex": "push --force", "deny_message": "m"},
     {"deny": [_call("Bash", "git push --force")]}, []),
    (WARN_BASH, WARN_BASH_EXAMPLES, ["pkill (PowerShell: Stop-Process)"]),
    (EDIT, EDIT_EXAMPLES, []),
    (DENY, None, []),
    ({"tools": ["Bash"], "path_regex": "(cp|ls) ", "deny_message": "m"},
     {"deny": [_call("Bash", "sudo FOO=1 /bin/cp a b && ls x; cd y")]},
     ["cp (PowerShell: Copy-Item)", "ls (PowerShell: Get-ChildItem)"]),
    ({"tools": ["Bash"], "path_regex": "(", "deny_message": "m"}, DENY_EXAMPLES, []),
])
def test_the_unix_only_spelling_heuristic(block, examples, expect):
    """A guard on Bash whose firing examples start a command with a Unix
    built-in PowerShell spells as a cmdlet, and never show the cmdlet, is
    named; a program spelled the same in both shells (git) is not."""
    assert powershell_spelling.unix_only_spellings(block, examples) == expect


# ============================================================ native Windows


def _fire(handler: dict, payload: dict) -> tuple[int, bytes, bytes]:
    proc = subprocess.run([handler["command"], *handler["args"]], input=_bytes(payload),
                          capture_output=True, timeout=60)
    return proc.returncode, proc.stdout, proc.stderr


def _items(win: Win, event: str = "PreToolUse") -> list[dict]:
    return _settings(win).get("hooks", {}).get(event, [])


def _ours(win: Win, rid: str, mode: str, event: str = "PreToolUse") -> list[dict]:
    entry = _entry(win, rid, mode)
    return [item for item in _items(win, event) if entry in item.get("hooks", [])]


#: Entries a person put in settings.json, under the very matchers a guard
#: on Bash uses before and after this lane.
PERSON = {
    "permissions": {"allow": ["PowerShell(Get-ChildItem:*)"]},
    "hooks": {"PreToolUse": [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": "C:\\tools\\bash guard.exe"}]},
        {"matcher": "PowerShell", "hooks": [{"type": "command", "command": "C:\\tools\\ps guard.exe",
                                             "args": ["--strict"]}]},
        {"matcher": "Bash|PowerShell", "hooks": [{"type": "command", "command": "C:\\tools\\both.exe"}]},
    ]},
}


@windows
def test_windows_a_bash_guard_registers_for_both_tools_and_blocks_powershell(win):
    """Activation registers the guard under ``Bash|PowerShell`` with a rule
    that lists both tools; real hook JSON naming PowerShell is blocked as the
    Bash call is, and a call it does not match passes."""
    win.seed(RID, DENY, DENY_EXAMPLES)
    win.run("hook", "activate", RID, "--no-push")
    (item,) = _ours(win, RID, "deny")
    assert item["matcher"] == "Bash|PowerShell"
    assert hook_rules.load_rule(win.rule(RID).read_bytes()).tools == ("Bash", "PowerShell")
    blocked = (2, b"", f"self-learn {RID}: never rm -rf here\n".encode())
    (handler,) = item["hooks"]
    assert _fire(handler, _call("Bash", "rm -rf C:\\x")) == blocked
    assert _fire(handler, _call("PowerShell", "rm -rf C:\\x")) == blocked
    assert _fire(handler, _call("PowerShell", "Get-ChildItem C:\\x")) == (0, b"", b"")
    verdict, message = win.doctor()
    assert verdict is selfcheck.Verdict.PASS and "1 rule(s) registered" in message, message
    assert "watch only the Bash tool" not in message, message


@windows
def test_windows_a_bash_warning_warns_powershell_as_bash(win):
    win.seed(RID, WARN_BASH, WARN_BASH_EXAMPLES)
    win.run("hook", "activate", RID, "--no-push")
    (item,) = _ours(win, RID, "warn")
    assert item["matcher"] == "Bash|PowerShell"
    (handler,) = item["hooks"]
    line = (hook_compiler.warn_output("PreToolUse", RID, WARN_BASH["warn_message"]) + "\n").encode()
    for tool in ("Bash", "PowerShell"):
        assert _fire(handler, _call(tool, "pkill -f worker")) == (0, line, b""), tool
        assert _fire(handler, _call(tool, "pkill -x worker")) == (0, b"", b""), tool


@windows
def test_windows_a_guard_on_edit_never_fires_for_powershell(win):
    win.seed(RID, EDIT, EDIT_EXAMPLES)
    win.run("hook", "activate", RID, "--no-push")
    (item,) = _ours(win, RID, "deny")
    assert item["matcher"] == "Edit|Write"
    assert hook_rules.load_rule(win.rule(RID).read_bytes()).tools == ("Edit", "Write")
    (handler,) = item["hooks"]
    assert _fire(handler, EDIT_EXAMPLES["deny"][0])[0] == 2  # control: it does block an Edit
    assert _fire(handler, _call("PowerShell", "Set-Content C:\\ha\\.storage\\auth x")) == (0, b"", b"")


@windows
def test_windows_activate_deactivate_reactivate_leave_the_persons_entries_alone(win):
    """The person's entries under ``Bash``, ``PowerShell`` and ``Bash|PowerShell``
    are never taken for the guard's: activation appends its own item,
    deactivation removes exactly it (settings.json back to the person's
    bytes), and activating again does the same."""
    _write_settings(win, PERSON)
    seed = win.settings.read_bytes()
    win.seed(RID, DENY, DENY_EXAMPLES)
    for _ in range(2):
        win.run("hook", "activate", RID, "--no-push")
        data = _settings(win)
        assert data["permissions"] == PERSON["permissions"]
        assert data["hooks"]["PreToolUse"][:3] == PERSON["hooks"]["PreToolUse"]
        assert data["hooks"]["PreToolUse"][3] == {"matcher": "Bash|PowerShell",
                                                  "hooks": [_entry(win, RID, "deny")]}
        win.run("hook", "deactivate", RID, "--no-push")
        assert win.settings.read_bytes() == seed and not win.rule(RID).exists()


@windows
def test_windows_a_linux_shaped_record_activates_with_both_tools(win):
    """A lesson routed on Linux (its record names Bash only) activates here
    for both tools; its record's routing and the approved script are left
    exactly as Linux wrote them."""
    script = win.seed(RID, DENY, DENY_EXAMPLES)
    path = next(win.ledger.rglob(f"resolved/{RID}.md"))
    routing = Record.from_path(path).routing
    assert routing is not None and routing["hook"]["tools"] == ["Bash"]
    approved = script.read_bytes()
    win.run("hook", "activate", RID, "--no-push")
    (item,) = _ours(win, RID, "deny")
    assert item["matcher"] == "Bash|PowerShell"
    assert Record.from_path(path).routing == routing and script.read_bytes() == approved


def _make_earlier(win: Win, *, person_in_item: bool) -> dict:
    """The state an earlier self-learn left: the rule file without the
    PowerShell tool and the entry under matcher ``Bash``; optionally the
    person's own handler added to that same item. Returns the person's
    handler (or ``{}``)."""
    win.seed(RID, DENY, DENY_EXAMPLES)
    win.run("hook", "activate", RID, "--no-push")
    win.rule(RID).write_bytes(hook_rules.dumps_rule(_rule(DENY, DENY_EXAMPLES, powershell=False)))
    data = _settings(win)
    (item,) = [i for i in data["hooks"]["PreToolUse"] if _entry(win, RID, "deny") in i["hooks"]]
    item["matcher"] = "Bash"
    mine = {"type": "command", "command": "C:\\tools\\mine.exe"} if person_in_item else {}
    if mine:
        item["hooks"].append(mine)
    _write_settings(win, data)
    return mine


@windows
@pytest.mark.parametrize("how", ["recompile", "activate"])
def test_windows_an_earlier_bash_only_registration_is_brought_forward(win, how):
    """The doctor names an earlier self-learn's Bash-only registration (a
    PASS, saying what to run); ``recompile`` and ``hook activate`` each bring
    it forward: the rule gains PowerShell, the guard's handler moves to a
    ``Bash|PowerShell`` item, the person's handler in the old item and every
    other entry stay as they were, and a backup holds the bytes before."""
    _write_settings(win, PERSON)
    mine = _make_earlier(win, person_in_item=True)
    before = win.settings.read_bytes()
    verdict, message = win.doctor()
    assert verdict is selfcheck.Verdict.PASS, message
    assert f"1 watch only the Bash tool ({RID}), as an earlier self-learn" in message, message
    assert "`self-learn recompile`" in message
    backups = set(win.claude.glob("settings.json.self-learn-bak.*"))
    out = win.run("recompile", "--no-push") if how == "recompile" else win.run(
        "hook", "activate", RID, "--no-push")
    if how == "activate":
        assert "brought forward the PreToolUse entry" in out, out
    data = _settings(win)
    assert data["permissions"] == PERSON["permissions"]
    assert data["hooks"]["PreToolUse"][:3] == PERSON["hooks"]["PreToolUse"]
    assert data["hooks"]["PreToolUse"][3] == {"matcher": "Bash", "hooks": [mine]}
    assert data["hooks"]["PreToolUse"][4] == {"matcher": "Bash|PowerShell",
                                              "hooks": [_entry(win, RID, "deny")]}
    assert len(data["hooks"]["PreToolUse"]) == 5
    assert hook_rules.load_rule(win.rule(RID).read_bytes()).tools == ("Bash", "PowerShell")
    (new_backup,) = set(win.claude.glob("settings.json.self-learn-bak.*")) - backups
    assert new_backup.read_bytes() == before
    verdict, message = win.doctor()
    assert verdict is selfcheck.Verdict.PASS and "watch only the Bash tool" not in message, message
    (handler,) = data["hooks"]["PreToolUse"][4]["hooks"]
    assert _fire(handler, _call("PowerShell", "rm -rf x"))[0] == 2


@windows
def test_windows_bringing_forward_never_overwrites_a_settings_change(win, monkeypatch):
    """Check, then act: when settings.json changes between the read and the
    replace, recompile's refresh writes nothing to it, leaves no backup of
    its own, and says the next recompile tries again."""
    _make_earlier(win, person_in_item=False)
    record = Record.from_path(next(win.ledger.rglob(f"resolved/{RID}.md")))
    real = hook_activation._render_settings
    changed = b'{"hooks": {}, "changed": "by someone else"}\n'

    def render_then_someone_writes(*args, **kwargs):
        out = real(*args, **kwargs)
        win.settings.write_bytes(changed)
        return out

    monkeypatch.setattr(hook_activation, "_render_settings", render_then_someone_writes)
    backups = set(win.claude.glob("settings.json.self-learn-bak.*"))
    problem = hook_activation.refresh_rule_file(win.ledger, record, win.claude)
    assert problem is not None and "changed while" in problem and "tries again" in problem, problem
    assert win.settings.read_bytes() == changed
    assert set(win.claude.glob("settings.json.self-learn-bak.*")) == backups


@windows
def test_windows_deactivation_removes_an_earlier_registration(win):
    """Deactivation takes an earlier self-learn's Bash-only entry for the
    guard's own and removes it, leaving the person's handler in its item."""
    mine = _make_earlier(win, person_in_item=True)
    win.run("hook", "deactivate", RID, "--no-push")
    assert _items(win) == [{"matcher": "Bash", "hooks": [mine]}]
    assert not win.rule(RID).exists()
