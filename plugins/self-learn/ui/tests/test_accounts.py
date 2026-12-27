"""Commands which may embed, as launched by the UI."""

import asyncio
import os
from types import SimpleNamespace

from self_learn_ui import ask_runner, runner, ledger, cli


def test_only_embedding_keys(tmp_path, monkeypatch):
    names = ["SELF_LEARN_ANTHROPIC_API_KEY", "SELF_LEARN_OPENAI_API_KEY", "SELF_LEARN_GEMINI_API_KEY", "GEMINI_API_KEY"]
    from self_learn.accounts import keys

    monkeypatch.setattr(keys, "_held", {})
    for name in names:
        monkeypatch.setenv(name, "fabricated")
    monkeypatch.setenv("SELF_LEARN_HOME", str(tmp_path))
    assert cli.main(["paths", "--json"]) == 0
    assert not set(names).intersection(os.environ)
    seen = []

    def read(*args, env, **kwargs):
        seen.append(env)
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    async def write(*args, env, **kwargs):
        seen.append(env)
        raise OSError

    monkeypatch.setattr(ledger.subprocess, "run", read)
    monkeypatch.setattr(runner.procs, "async_owned_child", write)
    ledger._run_cli(["list"], home=tmp_path, env=None, timeout=2)
    asyncio.run(runner.RealRunner(home=tmp_path)._spawn(["verb"]))
    asyncio.run(runner.RealRunner(home=tmp_path)._spawn(["mine", "kick"]))
    seen.append(ask_runner.RealAskRunner(home=tmp_path, publish=lambda *_: None)._turn_env())
    assert [{n: e[n] for n in names if n in e} for e in seen] == [{}, {}, {"GEMINI_API_KEY": "fabricated"}, {}]


def test_pane_refuses_saved_key_and_held_input(tmp_path, monkeypatch):
    from self_learn.accounts import keys, payer
    from self_learn_ui.engine.sdk import SdkPaneEngine
    from test_engine_sdk import _ctx

    engine = SdkPaneEngine(model="sonnet", max_turns=1, max_budget_usd=1, canon_read_roots_fn=lambda: [])
    monkeypatch.setattr(keys, "_held", {keys.OPENAI: "not-real"})
    assert "key" in engine.refusal(_ctx(tmp_path, "text not-real"))
    monkeypatch.setattr(
        payer,
        "auth_status",
        lambda *a: {"authMethod": "claude.ai", "apiProvider": "firstParty", "apiKeySource": "/login managed key"},
    )
    assert "another account" in engine.refusal(_ctx(tmp_path, "text"))


def test_both_chat_entry_points_check_payer_off_loop(tmp_path, monkeypatch):
    import threading
    from test_engine_sdk import _ctx
    from test_pane import _manager, _start_and_join, RECORD_ID
    from self_learn_ui.engine.base import ChatRefused
    from self_learn_ui.engine.sdk import SdkPaneEngine
    import pytest

    async def exercise():
        loop = threading.get_ident()
        checks = []
        engine = SdkPaneEngine(model="sonnet", max_turns=1, max_budget_usd=1, canon_read_roots_fn=lambda: [])

        def refuse(ctx):
            checks.append(threading.get_ident())
            return "unable to start"

        monkeypatch.setattr(engine, "refusal", refuse)
        manager, *_ = _manager(engines={RECORD_ID: engine})
        await _start_and_join(manager, RECORD_ID)
        with pytest.raises(ChatRefused):
            await anext(engine.start(_ctx(tmp_path, "hi")))
        assert len(checks) == 2 and loop not in checks

    asyncio.run(exercise())
