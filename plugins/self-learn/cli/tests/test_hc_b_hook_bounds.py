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
  unchanged on the integration branch. S-286 (2026-12-26, 08 §8.1)
  re-measured all five after confirming that only the grep data-limit
  line changed from the pre-ceiling emitter at 0c24e3cf.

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
        "21f839088dcb675b9b47644b6f5347e1dbcbe7f9491bfa6e34d4628202896845"),
    "deny Bash|Edit|Write": (
        (_RID, "About to run pkill -f with a pattern", ["Bash", "Edit", "Write"], _REGEX,
         "self-learn lrn-0a1b2c3d: no"), {},
        "8a184dde9ad07f860779c526ed683ca058cff8182f592fdc7ba013eef6f95617"),
    "warn PreToolUse Bash|Edit": (
        (_RID, "About to run pkill -f", ["Bash", "Edit"], _REGEX, _MESSAGE),
        {"mode": "warn", "event": "PreToolUse"},
        "a212d0c94594eb4cac3cdc8dcd0de29e79015181f8067d1d54c3317942a318fa"),
    "warn PostToolUse Bash": (
        (_RID, "About to run pkill -f", ["Bash"], _REGEX, _MESSAGE),
        {"mode": "warn", "event": "PostToolUse"},
        "c164f9ebcd74ec46590c4fc769ed2e7efd38452bb2a06d6297674f68b659b986"),
    "warn PreToolUse Write": (
        (_RID, "About to write a lock file", ["Write"], r"\.lock$",
         "a lock file is written by its tool"),
        {"mode": "warn", "event": "PreToolUse"},
        "d72b885986d6c8f9ad52e63eb27afdcf9f32b87474a1a620eb4e3e13b05cae6c"),
}


@pytest.mark.parametrize("name", sorted(PINS))
def test_the_generated_script_bytes_are_pinned(name):
    args, kwargs, sha = PINS[name]
    script = generate_script(*args, **kwargs)
    assert hashlib.sha256(script.encode("utf-8")).hexdigest() == sha, name
