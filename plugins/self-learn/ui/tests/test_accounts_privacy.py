"""Even an allowed read root covering the cache cannot disclose private conversations."""

import asyncio

from self_learn.primitives import names
from self_learn_ui.engine.charter import build_can_use_tool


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
