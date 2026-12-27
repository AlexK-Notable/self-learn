"""Isolate tests from the developer's git config and Windows profile.

pytest loads this before ``tests/conftest.py`` (which is byte-pinned by
``tests/test_armor.py``), for every run: the suite runner, a single file,
and every CLI subprocess a test spawns, since those inherit ``os.environ``.

Only the tests are exempted. The product, and the developer's own shell,
keep reading ``~/.gitconfig`` as before.
"""

import os
from pathlib import Path

import pytest

from _test_home_floor import home_floor, start_session_home_floor

if os.name == "nt":
    _session_profile, _close_home_floor = start_session_home_floor()

    import _test_script_programs

    _test_script_programs.install()

    def pytest_configure(config):
        config.add_cleanup(_close_home_floor)
else:
    _session_profile = None

try:
    from self_learn.settings import AGENT_CALLER_MARKERS
except ModuleNotFoundError as exc:
    if os.name != "nt" or exc.name != "fcntl":
        raise
    # The Windows home-floor canaries can run while gitops requires fcntl.
    AGENT_CALLER_MARKERS = ()

os.environ["GIT_CONFIG_GLOBAL"] = str(Path(__file__).parent / "tests" / "gitconfig.test")
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"


@pytest.fixture(autouse=True)
def _human_config_caller(monkeypatch):
    """Ordinary tests model a human; agent-specific tests opt in explicitly."""
    for marker in AGENT_CALLER_MARKERS:
        monkeypatch.delenv(marker, raising=False)


@pytest.fixture
def home_floor_installer():
    return home_floor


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
def linux_probes(monkeypatch):
    """The premise catalogue as Linux runs it, for tests that answer its
    commands themselves: what is done with an answer is the same code on
    Windows, where most of the catalogue is switched off."""
    if os.name == "nt":
        from self_learn import _premises_windows, premises

        monkeypatch.setattr(premises, "WINDOWS_UNAVAILABLE", {})
        monkeypatch.setattr(_premises_windows, "check_argv", lambda _argv: None)


@pytest.fixture
def enable_sender_rebuild(_disable_sender_rebuild, tmp_path):
    """Allow the real scheduler only after its child has scratch transcript roots."""
    from self_learn.reads import Listener

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("SELF_LEARN_TRANSCRIPT_ROOTS", str(tmp_path / "transcripts"))
        patch.setattr(Listener, "warm_if_due", _disable_sender_rebuild)
        yield


@pytest.fixture
def drafting_enabled():
    """Exercise the worker's rollback for this test and its children."""
    from self_learn import settings

    with settings.override("worker.enabled", True):
        yield


@pytest.fixture(autouse=True)
def _drafting_contracts(request):
    """The existing end-to-end worker suites exercise enabled drafting.

    ARM5 protects entire files, including their fixture imports. Leave
    those files unchanged. Other suites opt in per test where needed.
    """
    if request.path.name in {
        "test_attrib.py", "test_composer.py", "test_invocation.py",
        "test_invocation_sdk.py", "test_repair.py", "test_worker.py",
        "test_worker_contract.py", "test_worker_general_review.py",
        "test_worker_spawn_handshake.py", "test_worker_stop_fold_r2.py",
        "test_serve.py", "test_u_corrob.py", "test_windows_background_e2e.py",
        "test_windows_followon.py", "test_windows_serve.py",
    }:
        request.getfixturevalue("drafting_enabled")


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
