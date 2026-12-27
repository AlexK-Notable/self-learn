"""Use the sessions' actual policies, including the worker's optional write hatch."""

# ruff: noqa: F401,F811
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from support import make_behavior
from test_invocation import miner_capture
from test_invocation_sdk import short_sdk_teardown
from test_repair import env, sdk_fake_worker, seed_pending, _defect_script, _t4_missing_target, _t4_target_fixed
from test_seam_ask import _ask_fixture
from test_premise_fence import contains
from self_learn import analyst, ask, attention, invocation, miner, premise_sweep, steward, worker
from self_learn.invocation_sdk import charter
from self_learn.overseer import run as review
from self_learn.primitives import names


@pytest.fixture(autouse=True)
def private(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr("self_learn.settings.worker_enabled", lambda _: True)
    # Adding another private directory must reach every consumer automatically.
    monkeypatch.setattr(
        names,
        "PRIVATE_CACHE",
        (*names.PRIVATE_CACHE, "future-folder"),
    )


def targets(home):
    cache = attention.cache_dir(home)
    for p in (
        "sessions/copy.jsonl",
        "accounts/samples/step/example.json",
        "accounts/trials/run.json",
        "accounts/approved.json",
        "accounts/openai-spend.json",
        "accounts/gemini-spend.json",
        "accounts/payer.cache",
        "accounts/rests.json",
        "occasions/api-spend.json",
        *names.PRIVATE_CACHE,
    ):
        yield cache / p


def check_spellings(decide, public, cache, allowed):
    def check(tool, args, expected, unclear=False):
        result = asyncio.run(decide(tool, args, None))
        assert result.behavior == ("allow" if expected else "deny"), (tool, args, result)
        if unclear:
            assert "plain absolute path" in result.message

    def refuse(raw):
        check("Grep", {"path": raw, "pattern": "word"}, False, True)
        check("Read", {"file_path": raw}, False, True)
        check("Glob", {"path": raw, "pattern": "*.md"}, False, True)
        check("Glob", {"path": str(public.parent), "pattern": raw}, False, True)
        check("Grep", {"path": str(public.parent), "pattern": "word", "glob": raw}, False, True)
        for tool in ("Write", "Edit"):
            check(tool, {"file_path": raw}, False, True)

    for target in (
        cache / "accounts/samples/x.json",
        cache / "accounts/trials/t.json",
        cache / "sessions/copy.jsonl",
        public,
    ):
        for tool in ("Read", "Grep", "Glob"):
            args = {"file_path": str(target)} if tool == "Read" else {"path": str(target), "pattern": "word"}
            check(tool, args, target == public and tool in allowed)
        short = "~/" + target.relative_to(Path.home()).as_posix()
        for raw in (short, f" {target}", f"{target} ", f" {target} ", f" {short} "):
            refuse(raw)
    for raw in ("~", "~another/file", "$HOME/private", "${DIR}/file", "%USERPROFILE%/file", "  "):
        refuse(raw)
    check("Grep", {"path": str(public), "pattern": "word$"}, "Grep" in allowed)


def check(home, policy, cwd, *, no_reads=False):
    decide = charter.build_can_use_tool(policy, cwd=cwd)

    if not no_reads:
        public = Path(cwd) / "public.md"
        public.parent.mkdir(parents=True, exist_ok=True)
        public.write_text("word")
        check_spellings(decide, public, attention.cache_dir(home), policy.allowed_tools.split(","))

    def permits(tool, path):
        args = {"file_path": str(path)} if tool == "Read" else {"path": str(path), "pattern": "*"}
        return type(asyncio.run(decide(tool, args, None))).__name__ == "PermissionResultAllow"

    for tool in ("Read", "Glob", "Grep"):
        assert permits(tool, Path(cwd) / "public.md") == (not no_reads and tool in policy.allowed_tools.split(","))
        for path in targets(home):
            assert not permits(tool, path), (tool, path)
        if tool == "Grep":
            assert not permits(tool, attention.cache_dir(home))


def test_ask(tmp_path):
    home, cwd, _, policy = _ask_fixture(tmp_path)
    check(home, policy, cwd)
    fence = ask._Fence(ask.read_roots(home), ask.read_denied(home), cwd)
    assert fence.readable(cwd / "public.md")
    assert all(not fence.readable(path) for path in targets(home))


def test_steward_and_premises(tmp_path):
    from support import make_home

    home = make_home(tmp_path)
    spec = steward._session_spec(home, tmp_path / "work", "brief", label="test")
    check(home, spec.containment, spec.cwd)
    assert spec.containment.read_denied == premise_sweep.fenced_roots(home)
    (tool,) = spec.mcp_toolset.tools
    for path in targets(home):
        assert "may not read" in asyncio.run(tool.handler({"probe": contains(path)})).text


def test_worker(env, sdk_fake_worker, monkeypatch):
    from dataclasses import replace

    rid = seed_pending(env)
    for index, target in enumerate((_t4_missing_target, _t4_target_fixed), 1):
        monkeypatch.setenv(f"CLAUDE_SHIM_SCRIPT_{index}", _defect_script(env, rid, target(env, rid)))
    repair_run = []
    submit = invocation.write_session

    def capture(spec, **kwargs):
        repair_run.append(spec)
        return submit(spec, **kwargs)

    monkeypatch.setattr(invocation, "write_session", capture)
    worker.run(env.home)

    assert [spec.surface for spec in repair_run] == ["worker", "worker-repair"]
    for spec in repair_run:
        check(spec.settings_home, spec.containment, spec.cwd)
        relaxed = replace(spec.containment, default_mode=None)
        check(spec.settings_home, relaxed, spec.cwd)
        decide = charter.build_can_use_tool(relaxed, cwd=spec.cwd)
        for path in targets(spec.settings_home):
            for tool in ("Write", "Edit"):
                assert (
                    type(asyncio.run(decide(tool, {"file_path": str(path)}, None))).__name__ == "PermissionResultDeny"
                )


def test_analyst(env, monkeypatch):
    class Captured(Exception):
        pass

    def inspect(spec):
        check(env.home, spec.containment, spec.cwd)
        raise Captured

    monkeypatch.setattr(invocation, "text_session", inspect)
    with pytest.raises(Captured):
        analyst.analyze(env.home, make_behavior())


def test_miner_has_no_file_tools(miner_capture, tmp_path):
    spec = miner_capture["spec"]
    check(spec.settings_home, spec.containment, spec.cwd, no_reads=True)
    maker = miner._task_spec_maker(Path(spec.settings_home), "test", tmp_path / "stage")
    spec = maker("test", SimpleNamespace(qualified_names=("mcp__miner__find",)), 1)
    check(spec.settings_home, spec.containment, spec.cwd, no_reads=True)


def test_overseer_limited_to_stage(tmp_path, monkeypatch):
    from support import make_home

    home = make_home(tmp_path)

    class Captured(Exception):
        pass

    def inspect(spec):
        check(home, spec.containment, spec.cwd)
        raise Captured

    monkeypatch.setattr(invocation, "write_session", inspect)
    with pytest.raises(Captured):
        review._invoke(home, tmp_path / "overseer", "test", 30, "phase-b", "test", model="sonnet")


def test_steward_write_scope_is_unchanged(tmp_path):
    work = tmp_path / "work"
    spec = steward._session_spec(tmp_path / "ledger", work, "brief", label="test")
    decide = charter.build_can_use_tool(spec.containment, cwd=spec.cwd)
    for tool in ("Write", "Edit"):
        for name, verdict in ((str(work / "steward/file.md"), "allow"), (str(work / "other"), "deny")):
            assert asyncio.run(decide(tool, {"file_path": name}, None)).behavior == verdict


def test_cli_reads_use_session_cwd_and_scoped_writes_need_absolute_paths(tmp_path, monkeypatch):
    home = tmp_path / "ledger"
    work = home / "one/two/three"
    process = work / "steward"
    process.mkdir(parents=True)
    monkeypatch.chdir(process)
    public = process / "public.md"
    public.write_text("word")
    private = attention.cache_dir(home) / "accounts/samples/x.json"
    private.parent.mkdir(parents=True)
    private.write_text("private")
    (work / public.name).symlink_to(private)
    spec = steward._session_spec(home, work, "brief", label="test")
    decide = charter.build_can_use_tool(spec.containment, cwd=spec.cwd)

    for tool in ("Read", "Grep", "Glob"):

        def check(path):
            args = {"file_path": str(path)} if tool == "Read" else {"path": str(path), "pattern": "word"}
            return asyncio.run(decide(tool, args, None)).behavior

        assert check(public) == check("steward/public.md") == "allow"
        assert check(public.name) == check(private) == "deny"
    for tool in ("Write", "Edit"):
        assert asyncio.run(decide(tool, {"file_path": str(public)}, None)).behavior == "allow"
        result = asyncio.run(decide(tool, {"file_path": public.name}, None))
        assert result.behavior == "deny" and "absolute path" in result.message
