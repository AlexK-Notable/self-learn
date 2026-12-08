"""S-247 fix round after the blind review (2026-12-07).

* MINOR-2: what a NEW deny guard may block is bounded by two checks the code
  can make. Its pattern must not match an empty value, and it must carry at
  least one `allow` example whose watched value is not empty, so the replay
  shows a real call it lets through. Before, a deny guard on Read with
  `path_regex: "."` and an allow set of empty paths (which every guard lets
  through unread) replayed clean and was placed: it denied every Read.
  Warning guards never block and are not bounded. Guards already placed are
  never re-judged (the check runs only where a guard is about to be placed).
* MINOR-4: the bytes of the warning scripts and the Edit/Write deny script
  are pinned, as the Bash deny script already was (`test_hook_compiler`), so
  a change to the emitter that moves a placed guard's bytes cannot pass
  unnoticed. Values taken 2026-12-07 at master `fdb9f0d8` and re-taken
  unchanged on the integration branch.

Synthetic ids, paths and messages.
"""

from __future__ import annotations

import hashlib

import pytest

from self_learn import verbs
from self_learn.hook_compiler import deny_breadth_problem, generate_script
from test_hook_tools_read_mcp import mcp_call, read_call
from test_route_hook import RID, Env, seed_hook

CHROME = "mcp__claude-in-chrome__navigate"


def _bash(command: str) -> dict:
    return {"tool_name": "Bash", "tool_input": {"command": command}}


BROAD_READ = {"tools": ["Read"], "path_regex": ".", "deny_message": "no reads"}
EMPTY_ALLOW = {"allow": [read_call(""), read_call("")],
               "deny": [read_call("/srv/a"), read_call("/srv/b")]}


# ------------------------------------------------------------------ MINOR-2


def test_a_deny_guard_vouched_for_only_by_empty_values_is_too_broad():
    problem = deny_breadth_problem(BROAD_READ, EMPTY_ALLOW)
    assert problem and "allow" in problem and "not empty" in problem
    no_allow = deny_breadth_problem(BROAD_READ, {"allow": [], "deny": [read_call("/a")]})
    assert no_allow and "allow" in no_allow


@pytest.mark.parametrize("pattern", ["x*", "^", "(a|)", ".*"])
def test_a_deny_pattern_that_matches_the_empty_value_is_too_broad(pattern):
    hook = {"tools": ["Bash"], "path_regex": pattern, "deny_message": "no"}
    examples = {"allow": [_bash("ls -la")], "deny": [_bash("xx")]}
    problem = deny_breadth_problem(hook, examples)
    assert problem and "matches an empty value" in problem


def test_an_honest_deny_guard_passes_on_every_watched_tool():
    bash = {"tools": ["Bash"], "path_regex": r"(^|[;&|[:space:]])pkill[[:space:]]+-f",
            "deny_message": "no"}
    assert deny_breadth_problem(bash, {"allow": [_bash("pgrep -l node")],
                                       "deny": [_bash("pkill -f x")]}) is None
    read = {"tools": ["Read"], "path_regex": "/secrets/", "deny_message": "no"}
    assert deny_breadth_problem(read, {"allow": [read_call("/srv/notes.md")],
                                       "deny": [read_call("/srv/secrets/k")]}) is None
    edit = {"tools": ["Edit", "Write"], "path_regex": r"\.storage/", "deny_message": "no"}
    assert deny_breadth_problem(edit, {
        "allow": [{"tool_name": "Write", "tool_input": {"file_path": "/x/notes.md"}}],
        "deny": [{"tool_name": "Edit", "tool_input": {"file_path": "/x/.storage/a"}}],
    }) is None
    mcp_field = {"tools": [CHROME], "field": "url", "path_regex": "^file://", "deny_message": "no"}
    assert deny_breadth_problem(mcp_field, {"allow": [mcp_call(CHROME, url="https://e.com")],
                                            "deny": [mcp_call(CHROME, url="file:///a")]}) is None
    # an MCP guard with no field watches the tool's name, which is never empty
    mcp_name = {"tools": ["mcp__invented__.*"], "path_regex": "delete", "deny_message": "no"}
    assert deny_breadth_problem(mcp_name, {"allow": [mcp_call("mcp__invented__list")],
                                           "deny": [mcp_call("mcp__invented__delete")]}) is None


def test_an_allow_on_another_tool_or_another_field_does_not_vouch():
    hook = {"tools": [CHROME], "field": "url", "path_regex": "^file://", "deny_message": "no"}
    examples = {"allow": [mcp_call(CHROME, text="hello"), read_call("/srv/x")],
                "deny": [mcp_call(CHROME, url="file:///a")]}
    assert deny_breadth_problem(hook, examples)


def test_a_warning_guard_is_not_bounded():
    warn = {**BROAD_READ, "mode": "warn", "warn_message": "careful"}
    warn.pop("deny_message")
    assert deny_breadth_problem(warn, {"allow": [read_call("")], "warn": [read_call("/a")]}) is None


@pytest.fixture(autouse=True)
def cache_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))


def test_a_route_refuses_the_broad_deny_guard_and_places_the_honest_one(tmp_path, monkeypatch):
    env = Env(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.home))
    seed_hook(env, hook=BROAD_READ, examples=EMPTY_ALLOW)
    with pytest.raises(verbs.VerbError, match="hook refused: a deny guard needs at least one"):
        verbs.route(env.home, RID)
    assert env.pending().exists() and not env.resolved().exists()  # nothing placed

    other = Env(tmp_path / "control")
    monkeypatch.setenv("SELF_LEARN_HOME", str(other.home))
    seed_hook(other, hook={**BROAD_READ, "path_regex": "/secrets/"},
              examples={"allow": [read_call("/srv/notes.md"), read_call("/srv/a.md")],
                        "deny": [read_call("/srv/secrets/k"), read_call("/x/secrets/j")]})
    verbs.route(other.home, RID)
    assert other.resolved().is_file()  # control: the honest guard is placed


# ------------------------------------------------------------------ MINOR-4

_REGEX = r"(^|[;&|[:space:]])p(kill|grep)[[:space:]]+-[a-zA-Z]*f"
_MESSAGE = "don't use pkill -f; it's got 'quotes' and \"doubles\"\nkill by the PID you captured"
_RID = "lrn-0a1b2c3d"

PINS = {
    "deny Edit|Write": (
        (_RID, "About to edit a stored config", ["Edit", "Write"], r"(^|/)\.storage/",
         "self-learn lrn-0a1b2c3d: stop the 'container' first"), {},
        "a6e8bd0f9fc657b28a18714a5a6f1b5b21669857d7fefac4b0785fd03733e130"),
    "deny Bash|Edit|Write": (
        (_RID, "About to run pkill -f with a pattern", ["Bash", "Edit", "Write"], _REGEX,
         "self-learn lrn-0a1b2c3d: no"), {},
        "3a79ad29234fea9bba4bbacbced5fba15db1c25957851bdfb8576d4b144f3237"),
    "warn PreToolUse Bash|Edit": (
        (_RID, "About to run pkill -f", ["Bash", "Edit"], _REGEX, _MESSAGE),
        {"mode": "warn", "event": "PreToolUse"},
        "dd83df97cdb69aca1aacc7b114839b9aed013fafb27b80a883533c79b78a0e33"),
    "warn PostToolUse Bash": (
        (_RID, "About to run pkill -f", ["Bash"], _REGEX, _MESSAGE),
        {"mode": "warn", "event": "PostToolUse"},
        "655d9aa7330aef08f212ddabe18824b3c4b612c7806c835bb96f4250e66f2814"),
    "warn PreToolUse Write": (
        (_RID, "About to write a lock file", ["Write"], r"\.lock$",
         "a lock file is written by its tool"),
        {"mode": "warn", "event": "PreToolUse"},
        "0f841ddd8fe7e6ea8aa04e352d4a17078625e00e9709dc4d54a7cb6d7200cc59"),
}


@pytest.mark.parametrize("name", sorted(PINS))
def test_the_generated_script_bytes_are_pinned(name):
    args, kwargs, sha = PINS[name]
    script = generate_script(*args, **kwargs)
    assert hashlib.sha256(script.encode("utf-8")).hexdigest() == sha, name
