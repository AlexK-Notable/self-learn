"""Regression checks for the boundary between the host and the shared router."""

import subprocess
import sys
import time

import pytest

from self_learn import ask, serve
from self_learn.accounts import claude, rests, route
from self_learn.accounts.errors import CallFailed
from test_accounts_route import ask_one, config, home, private


def test_host_detects_routing_only_change(tmp_path, monkeypatch):
    host = tmp_path / "self_learn"
    host.mkdir()
    (host / "serve.py").write_text("host = 1")
    routing = tmp_path / "model_routing"
    routing.mkdir()
    prices = routing / "prices.py"
    prices.write_text("rate = 1")
    monkeypatch.setattr(serve, "_code_root", lambda: host)
    before = serve.code_fingerprint()
    prices.write_text("rate = 2")
    after = serve.code_fingerprint()
    assert before and after and before != after


def test_hook_key_import_is_light():
    subprocess.run([sys.executable, "-c", """
import sys
from self_learn.accounts import keys
assert callable(keys.hold)
assert "model_routing" not in sys.modules
"""], check=True)


def test_preparation_cause(home, monkeypatch):
    config(home, "plan")
    error = OSError("cannot prepare")

    def fail(*args):
        raise error

    monkeypatch.setattr(claude, "prepare", fail)
    with pytest.raises(CallFailed, match="The session could not be prepared") as failure:
        ask_one(home)
    assert failure.value.__cause__ is error


def test_overage_before_launch_error(home, monkeypatch):
    config(home, "plan")
    reset = time.time() + 7200

    def fail(spec):
        spec.routed_call.overage = True
        spec.routed_call.reset = reset
        raise OSError("lost")

    monkeypatch.setattr(ask, "summary_session", fail)
    monkeypatch.setattr(route, "_sleep", lambda seconds: None)
    with pytest.raises(CallFailed):
        ask_one(home)
    held = rests.active(home, "plan", "sonnet", time.time())
    assert held and held.reason == "out-of-usage" and held.until == reset
