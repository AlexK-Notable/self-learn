"""Even an allowed read root covering the cache cannot disclose private conversations."""

import asyncio
from pathlib import Path

import pytest

from self_learn.primitives import names
from self_learn_ui.engine.charter import build_can_use_tool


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


@pytest.mark.parametrize("bucket", [False, True])
def test_chat_spellings(tmp_path, monkeypatch, bucket):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    home = tmp_path / "ledger"
    home.mkdir()
    monkeypatch.chdir(home)
    public = home / "public.md"
    public.write_text("word")
    cache = names.home_cache_for(names.cache_root(), home)
    decide = build_can_use_tool(
        self_learn_home=home,
        bucket_root=home / "user",
        record_id="lrn-12345678",
        canon_read_roots_fn=lambda: (),
        zero_write=bucket,
    )
    check_spellings(decide, public, cache, ("Read", "Grep", "Glob"))
    args = {"path": str(home), "pattern": str(public)}
    assert asyncio.run(decide("Glob", args, None)).behavior == "deny"


def test_chat_private_paths(tmp_path, monkeypatch):
    home = tmp_path / "ledger"
    cache = names.home_cache_for(names.cache_root(), home)
    monkeypatch.setattr(names, "PRIVATE_CACHE", (*names.PRIVATE_CACHE, "new-private"))
    for bucket in (False, True):
        decide = build_can_use_tool(
            self_learn_home=home,
            bucket_root=home / "user",
            record_id="lrn-12345678",
            canon_read_roots_fn=lambda: (cache,),
            zero_write=bucket,
        )

        def allowed(tool, path):
            args = {"file_path": str(path)} if tool == "Read" else {"path": str(path), "pattern": "*"}
            return type(asyncio.run(decide(tool, args, None))).__name__ == "PermissionResultAllow"

        for tool in ("Read", "Grep", "Glob"):
            assert allowed(tool, home / "public")
            for private in (*names.PRIVATE_CACHE, "accounts/samples/q.json", "accounts/trials/t.json"):
                assert not allowed(tool, cache / private)
        assert not allowed("Grep", cache)
        request = {"path": str(home), "pattern": str(cache / "accounts" / "**" / "*.json")}
        assert type(asyncio.run(decide("Glob", request, None))).__name__ == "PermissionResultDeny"


def test_record_write_scope_is_unchanged(tmp_path):
    decide = build_can_use_tool(
        self_learn_home=tmp_path,
        bucket_root=tmp_path / "user",
        record_id="lrn-12345678",
        canon_read_roots_fn=lambda: (),
    )
    for tool in ("Write", "Edit"):
        for folder, verdict in (("proposals", "allow"), ("elsewhere", "deny")):
            args = {"file_path": str(tmp_path / "user" / folder / "lrn-12345678.yaml")}
            assert asyncio.run(decide(tool, args, None)).behavior == verdict


@pytest.mark.parametrize("bucket", [False, True])
@pytest.mark.parametrize("tool", ["Read", "Grep", "Glob"])
@pytest.mark.parametrize("climb", [True, False])
def test_chat_rejects_relative_targets_from_deep_in_ledger(tmp_path, monkeypatch, bucket, tool, climb):
    import os

    home = tmp_path / "ledger"
    chat = home / "user"
    process = chat / "one/two/three"
    process.mkdir(parents=True)
    monkeypatch.chdir(process)
    public = process / "public.md"
    public.write_text("word")
    private = names.home_cache_for(names.cache_root(), home) / "accounts/samples/x.json"
    private.parent.mkdir(parents=True)
    private.write_text("private")
    (chat / public.name).symlink_to(private)
    relative = os.path.relpath(private, chat) if climb else public.name
    assert (chat / relative).resolve() == private
    assert Path(relative).resolve().is_relative_to(home)
    decide = build_can_use_tool(
        self_learn_home=home,
        bucket_root=chat,
        record_id="lrn-12345678",
        canon_read_roots_fn=lambda: (),
        zero_write=bucket,
    )

    def check(path):
        args = {"file_path": str(path)} if tool == "Read" else {"path": str(path), "pattern": "word"}
        return asyncio.run(decide(tool, args, None))

    assert check(public).behavior == "allow"
    assert check(private).behavior == "deny"
    result = check(relative)
    assert result.behavior == "deny" and "absolute path" in result.message


def test_relative_proposal_path_cannot_move_with_the_chat(tmp_path, monkeypatch):
    home = tmp_path / "ledger"
    chat = home / "projects/one/user"
    process = chat / "deep"
    process.mkdir(parents=True)
    monkeypatch.chdir(process)
    decide = build_can_use_tool(
        self_learn_home=home,
        bucket_root=chat,
        record_id="lrn-12345678",
        canon_read_roots_fn=lambda: (),
    )
    for tool in ("Write", "Edit"):
        proposal = chat / "proposals/lrn-12345678.yaml"
        assert asyncio.run(decide(tool, {"file_path": str(proposal)}, None)).behavior == "allow"
        args = {"file_path": "../proposals/lrn-12345678.yaml"}
        result = asyncio.run(decide(tool, args, None))
        assert result.behavior == "deny" and "absolute path" in result.message


def test_chat_relative_filter_cannot_climb_out_of_absolute_root(tmp_path):
    home = tmp_path / "ledger"
    decide = build_can_use_tool(
        self_learn_home=home,
        bucket_root=home / "user",
        record_id="lrn-12345678",
        canon_read_roots_fn=lambda: (),
    )
    for tool, field in (("Grep", "glob"), ("Glob", "pattern")):
        args = {"path": str(home), "pattern": "word", field: "*.md"}
        assert asyncio.run(decide(tool, args, None)).behavior == "allow"
        args[field] = "../*.md"
        assert asyncio.run(decide(tool, args, None)).behavior == "deny"
