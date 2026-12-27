"""Install the shared Windows profile floor before importing UI tests."""

import os
from pathlib import Path
from runpy import run_path

import pytest

# This helper lives in the sibling test tree, outside the installed CLI package.
_home_floor = run_path(str(Path(__file__).resolve().parents[1] / "cli" / "_test_home_floor.py"))

if os.name == "nt":
    _session_profile, _close_home_floor = _home_floor["start_session_home_floor"]()

    def pytest_configure(config):
        config.add_cleanup(_close_home_floor)
else:
    _session_profile = None


@pytest.fixture
def home_floor_installer():
    return _home_floor["home_floor"]


@pytest.fixture(scope="session")
def windows_session_profile():
    return _session_profile


@pytest.fixture(autouse=True)
def _disable_sender_rebuild():
    """Keep ordinary listeners working without scheduling a transcript sweep."""
    from self_learn.reads import Listener

    warm_if_due = Listener.warm_if_due
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Listener, "warm_if_due", lambda self, *, startup=False: None)
        yield warm_if_due


@pytest.fixture
def enable_sender_rebuild(_disable_sender_rebuild, tmp_path):
    """Allow the real scheduler only after its child has scratch transcript roots."""
    from self_learn.reads import Listener

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("SELF_LEARN_TRANSCRIPT_ROOTS", str(tmp_path / "transcripts"))
        patch.setattr(Listener, "warm_if_due", _disable_sender_rebuild)
        yield


@pytest.fixture(autouse=True)
def _account_status(monkeypatch):
    """A command-line stand-in for every ordinary SDK test, including the version probes."""
    from self_learn.accounts import keys, payer

    def status(cli, env, timeout):
        if env.get("CLAUDE_CODE_USE_BEDROCK") == "1":
            return {"apiProvider": "bedrock", "authMethod": "third_party"}
        if env.get("ANTHROPIC_API_KEY"):
            return {"apiProvider": "firstParty", "authMethod": "api_key", "apiKeySource": "ANTHROPIC_API_KEY"}
        return {"apiProvider": "firstParty", "authMethod": "claude.ai"}

    monkeypatch.setattr(keys, "_held", {})
    monkeypatch.setattr(payer, "auth_status", status)
