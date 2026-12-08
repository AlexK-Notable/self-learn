"""S-HC-C3 (health check 2026-12-07): a generated hook may watch the Read
tool and MCP tools, not only Bash, Edit and Write.

The overseer's report of 2026-12-06 could not widen a secret-handling
warning to a Read of a key file ("hooks self-learn writes can watch only
Bash, Edit and Write"), and earlier decisions kept lessons in the
always-loaded file because a hook could not see a Claude in Chrome call or
an MCP search. Claude Code hands a PreToolUse hook a Read call's
``tool_input.file_path`` as it does an Edit's, and matches MCP tools by
their ``mcp__<server>__<tool>`` names (a matcher such as
``mcp__claude-in-chrome__.*`` covers one server).

Every script here is EXECUTED against stdin fixtures shaped like Claude
Code's real hook input; every route runs in a sandbox ledger and host
(`support.make_env`) with a scratch Claude directory. No model call.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from self_learn import hook_compiler, hook_rules, ledger_ops, verbs
from self_learn.hook_compiler import (
    HookCompileError,
    generate_script,
    settings_snippet,
    script_for_hook,
)
from self_learn.records import Record
from test_hook_activation import _real_claude_dir_never_touched  # noqa: F401 -- the real-~/.claude control
from test_route_hook import RID, TRIGGER, Env, seed_hook

ID = "lrn-aaaaaaaa"
CHROME = "mcp__claude-in-chrome__.*"


def run(script: Path, payload) -> subprocess.CompletedProcess:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run([str(script)], input=text, capture_output=True, text=True)


def write(tmp_path: Path, text: str, name: str = "hook.sh") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def read_call(path: str) -> dict:
    """Claude Code's PreToolUse input for a Read call (hooks reference: the
    Read tool's tool_input is file_path, with optional offset and limit)."""
    return {
        "session_id": "s-0000",
        "transcript_path": "/tmp/t.jsonl",
        "cwd": "/home/user/project",
        "hook_event_name": "PreToolUse",
        "tool_name": "Read",
        "tool_input": {"file_path": path, "offset": 10, "limit": 50},
        "tool_use_id": "toolu_0000",
    }


def mcp_call(tool: str, **tool_input) -> dict:
    return {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input}


# ------------------------------------------------------------- Read


def test_read_is_a_watchable_tool_with_its_file_path():
    assert "Read" in hook_compiler.GUARDABLE_TOOLS
    assert hook_compiler.TOOL_FIELDS["Read"] == "file_path"
    # the native evaluator's mirror moves with it
    assert hook_rules._TOOL_FIELDS == hook_compiler.TOOL_FIELDS


def test_a_deny_guard_on_read_blocks_a_matching_read_and_allows_the_rest(tmp_path):
    script = write(tmp_path, generate_script(
        ID, "About to read a key file", ["Read"], r"(^|/)\.env$|\.pem$",
        "read the key's name from the vault, never its file"))
    hit = run(script, read_call("/home/user/project/.env"))
    assert hit.returncode == 2
    assert hit.stderr.strip() == (
        f"self-learn {ID}: read the key's name from the vault, never its file")
    assert run(script, read_call("/home/user/project/README.md")).returncode == 0
    # a guard on Read does not decide Edit (the matcher should never send it)
    other = {"tool_name": "Edit", "tool_input": {"file_path": "/x/.env"}}
    assert run(script, other).returncode == 0
    # malformed input still fails closed, as on Edit/Write
    assert run(script, "").returncode == 2


def test_a_warning_hook_on_read_warns_and_stays_silent_otherwise(tmp_path):
    script = write(tmp_path, generate_script(
        ID, "About to read a key file", ["Read", "Bash"], r"\.env$",
        "this file holds secrets: do not print it", mode="warn"))
    hit = run(script, read_call("/srv/app/.env"))
    assert hit.returncode == 0
    assert json.loads(hit.stdout)["hookSpecificOutput"]["additionalContext"] == (
        f"self-learn {ID}: this file holds secrets: do not print it")
    miss = run(script, read_call("/srv/app/settings.py"))
    assert (miss.returncode, miss.stdout) == (0, "")


def test_the_settings_matcher_names_read():
    snippet = json.loads("{" + settings_snippet(["Read", "Edit"], "x.sh") + "}")
    assert snippet["PreToolUse"][0]["matcher"] == "Read|Edit"


def test_built_in_blocks_keep_their_bytes():
    """Positive control for the refactor of the case arms: a block of the
    old tools makes exactly the script it made before (byte-pinned by the
    stored-bytes rule, M3-2)."""
    deny = generate_script(ID, "t", ["Edit", "Write", "Bash"], "x", "m")
    assert ("    Edit|Write)\n        VALUE=$(jq -r '.tool_input.file_path // empty' "
            "<<<\"$INPUT\")\n        ;;\n    Bash)\n        VALUE=$(jq -r "
            "'.tool_input.command // empty' <<<\"$INPUT\")\n        ;;\n    *)") in deny
    warn = generate_script(ID, "t", ["Edit"], "x", "m", mode="warn")
    assert ("    Edit)\n        VALUE=$(jq -r '.tool_input.file_path // empty' "
            "<<<\"$INPUT\" 2>/dev/null) || exit 0\n        ;;\n    *)") in warn


def test_the_native_rule_for_a_read_guard_decides_like_the_script(tmp_path):
    rule = hook_rules.load_rule(hook_compiler.rule_artifact(
        ID, "About to read a key file", ["Read"], r"\.env$", "no",
        examples={"allow": [read_call("/a/b.py"), read_call("/a/c.md")],
                  "deny": [read_call("/a/.env"), read_call("/b/.env")]}))
    assert hook_rules.evaluate(rule, json.dumps(read_call("/x/.env")).encode()).verdict == "deny"
    assert hook_rules.evaluate(rule, json.dumps(read_call("/x/y")).encode()).verdict == "allow"


# ------------------------------------------------------------- MCP tools


def test_a_server_wide_mcp_warning_fires_on_every_tool_of_that_server_only(tmp_path):
    script = write(tmp_path, generate_script(
        ID, "About to drive the browser", [CHROME], ".",
        "use the browser skill's steps first", mode="warn"))
    assert "    mcp__claude-in-chrome__*)\n        VALUE=$TOOL\n" in script.read_text()
    for tool in ("mcp__claude-in-chrome__navigate", "mcp__claude-in-chrome__computer"):
        hit = run(script, mcp_call(tool, url="https://example.com"))
        assert hit.returncode == 0 and hit.stdout.strip(), tool
    for tool in ("mcp__claude-in-chrome-x__navigate", "mcp__other__navigate", "Bash"):
        miss = run(script, mcp_call(tool, url="https://example.com"))
        assert (miss.returncode, miss.stdout) == (0, ""), tool


def test_an_mcp_guard_without_a_field_matches_the_tool_name(tmp_path):
    script = write(tmp_path, generate_script(
        ID, "About to search the notes", ["mcp__plugin_znote_znote-mcp__.*"],
        "__zk_search_notes$", "read the newest checkpoint first", mode="warn",
        event="PostToolUse"))
    hit = run(script, mcp_call("mcp__plugin_znote_znote-mcp__zk_search_notes", query="x"))
    assert hit.stdout.strip()
    miss = run(script, mcp_call("mcp__plugin_znote_znote-mcp__zk_get_note", id="x"))
    assert miss.stdout == ""


def test_an_mcp_guard_with_a_field_matches_that_field_only(tmp_path):
    script = write(tmp_path, generate_script(
        ID, "About to open a local file in the browser",
        ["mcp__claude-in-chrome__navigate"], "^file://", "serve it over http instead",
        field="url"))
    assert run(script, mcp_call("mcp__claude-in-chrome__navigate",
                                url="file:///tmp/x.html")).returncode == 2
    assert run(script, mcp_call("mcp__claude-in-chrome__navigate",
                                url="https://example.com/file://")).returncode == 0
    # the field absent: nothing to match, allowed (as an Edit with no path)
    assert run(script, mcp_call("mcp__claude-in-chrome__navigate",
                                tabId=3)).returncode == 0
    # the raw JSON is never matched: the pattern in another key allows
    assert run(script, mcp_call("mcp__claude-in-chrome__navigate",
                                note="file://x", url="https://e.com")).returncode == 0


def test_a_mixed_block_reads_each_tools_own_value(tmp_path):
    script = write(tmp_path, generate_script(
        ID, "About to read a secret", ["Read", "mcp__fs__read_file"], r"\.env$",
        "no", field="path"))
    assert run(script, read_call("/a/.env")).returncode == 2
    assert run(script, mcp_call("mcp__fs__read_file", path="/a/.env")).returncode == 2
    assert run(script, mcp_call("mcp__fs__read_file", file_path="/a/.env")).returncode == 0


@pytest.mark.parametrize("tools,field,why", [
    (["Glob"], None, "may only name"),
    (["mcp__x__y;rm -rf ~"], None, "may only name"),
    (["mcp__x__"], None, "may only name"),
    (["mcp__.*__write"], None, "may only name"),
    (["mcp__x__y*"], None, "may only name"),
    (["mcp__x__$(id)"], None, "may only name"),
    (["mcp__x__y", "mcp__x__y"], None, "duplicates"),
    (["Edit"], "url", "names no MCP tool"),
    (["mcp__x__y"], "a.b", "one tool_input key"),
    (["mcp__x__y"], "x' ; id #", "one tool_input key"),
    (["mcp__x__y"], "", "one tool_input key"),
])
def test_unsafe_tool_names_and_fields_are_refused(tools, field, why):
    with pytest.raises(HookCompileError, match=why):
        generate_script(ID, "t", tools, "x", "m", field=field)
    assert why in (hook_compiler.tools_problem(tools, field) or "")


def test_the_settings_matcher_for_an_mcp_server_is_claude_codes_regex_form():
    snippet = json.loads("{" + settings_snippet(["Bash", CHROME], "x.sh") + "}")
    assert snippet["PreToolUse"][0]["matcher"] == "Bash|mcp__claude-in-chrome__.*"


def test_the_native_evaluator_refuses_an_mcp_guard_rather_than_approximate():
    with pytest.raises(hook_rules.RuleError, match="MCP"):
        hook_compiler.rule_artifact(ID, "t", [CHROME], ".", "m", mode="warn")


# ------------------------------------------------------ the proposal validator


def _proposal(hook: dict, examples: dict) -> dict:
    return {"destination": "hook", "hook": hook, "examples": examples}


def test_the_validator_accepts_read_and_mcp_blocks_and_server_wide_examples():
    ledger_ops._validate_hook_extension(_proposal(
        {"tools": ["Read"], "path_regex": r"\.env$", "deny_message": "no"},
        {"allow": [read_call("/a/x.py"), read_call("/a/y.py")],
         "deny": [read_call("/a/.env"), read_call("/b/.env")]}))
    ledger_ops._validate_hook_extension(_proposal(
        {"mode": "warn", "tools": [CHROME], "path_regex": "__navigate$", "warn_message": "w"},
        {"allow": [mcp_call("mcp__claude-in-chrome__computer"),
                   mcp_call("mcp__claude-in-chrome__find")],
         "warn": [mcp_call("mcp__claude-in-chrome__navigate", url="https://e.com"),
                  mcp_call("mcp__claude-in-chrome__navigate", url="file:///x")]}))


def test_the_validator_refuses_an_example_outside_the_watched_tools():
    with pytest.raises(ledger_ops.ProposalError, match="one of hook.tools"):
        ledger_ops._validate_hook_extension(_proposal(
            {"mode": "warn", "tools": [CHROME], "path_regex": ".", "warn_message": "w"},
            {"allow": [mcp_call("mcp__claude-in-chrome__a"), mcp_call("mcp__claude-in-chrome__b")],
             "warn": [mcp_call("mcp__claude-in-chrome__a"), mcp_call("mcp__other__b")]}))


def test_the_validator_refuses_a_bad_field_and_unsafe_tool():
    with pytest.raises(ledger_ops.ProposalError, match="names no MCP tool"):
        ledger_ops._validate_hook_extension(_proposal(
            {"tools": ["Read"], "field": "url", "path_regex": "x", "deny_message": "no"},
            {"allow": [read_call("/a"), read_call("/b")], "deny": [read_call("/x"), read_call("/y")]}))
    with pytest.raises(ledger_ops.ProposalError, match="may only name"):
        ledger_ops._validate_hook_extension(_proposal(
            {"tools": ["mcp__a__b`id`"], "path_regex": "x", "deny_message": "no"},
            {"allow": [read_call("/a"), read_call("/b")], "deny": [read_call("/x"), read_call("/y")]}))


# ------------------------------------------------------ end to end


@pytest.fixture(autouse=True)
def cache_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


@pytest.fixture
def claude_dir(tmp_path, monkeypatch):
    claude = tmp_path / "claude-dir"
    (claude / "hooks").mkdir(parents=True)
    monkeypatch.setenv("SELF_LEARN_CLAUDE_DIR", str(claude))
    return claude


MCP_WARN = {"mode": "warn", "tools": [CHROME, "Read"], "field": "url",
            "path_regex": "^file://|/secrets/", "warn_message": "check the doctrine first"}
MCP_EXAMPLES = {
    "allow": [mcp_call("mcp__claude-in-chrome__navigate", url="https://e.com"),
              read_call("/home/user/notes.md")],
    "warn": [mcp_call("mcp__claude-in-chrome__navigate", url="file:///tmp/x"),
             read_call("/home/user/secrets/key")],
}


def test_an_mcp_and_read_warning_routes_records_its_field_and_registers(
    env, claude_dir, monkeypatch
):
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.home))
    seed_hook(env, hook=MCP_WARN, examples=MCP_EXAMPLES)
    verbs.route(env.home, RID)
    meta = Record.from_path(env.resolved()).routing["hook"]
    assert meta["field"] == "url" and meta["tools"] == [CHROME, "Read"]
    # the stored bytes re-derive from the stored block (M3-2, recompile)
    assert script_for_hook(RID, TRIGGER, meta) == meta["script"]
    verbs.hook_activate(env.home, RID, no_push=True)
    settings = json.loads((claude_dir / "settings.json").read_text(encoding="utf-8"))
    assert settings["hooks"]["PreToolUse"][0]["matcher"] == f"{CHROME}|Read"
    script = Path(settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"])
    assert run(script, mcp_call("mcp__claude-in-chrome__navigate", url="file:///a")).stdout
    assert run(script, read_call("/srv/secrets/token")).stdout
    assert run(script, read_call("/srv/public/token")).stdout == ""
