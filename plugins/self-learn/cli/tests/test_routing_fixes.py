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


def test_web_booking_guards(home, monkeypatch):
    from self_learn.accounts import https, keys, money, openai
    from test_accounts_money import DAY, OPEN

    monkeypatch.setenv(keys.OPENAI, "synthetic-value")
    monkeypatch.setattr(https, "open_response", lambda *args: pytest.fail("unexpected send"))
    token = money.reserve(home, "reader", OPEN, 80, DAY, account="openai")

    def send(prompt):
        openai.send(token, "read", prompt, wants_json=False, deadline=time.monotonic() + 3)

    with pytest.raises(CallFailed, match="held API key"):
        send("synthetic-value")
    assert money.booked(token, "openai")
    money.take(token, "openai")
    with pytest.raises(CallFailed, match="booking"):
        send("question")


def test_driver_hosts(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace

    import model_routing as mr
    from model_routing import redaction, transport
    from test_routing_contract import WORK

    opened = []

    @contextmanager
    def fake(url, headers, body, deadline, reply):
        opened.append(url)
        reply.sent = True
        yield SimpleNamespace(status=302, headers={"Location": "https://elsewhere.invalid"}, read=lambda n: b"{}")

    monkeypatch.setattr(transport, "open_response", fake)

    def run(call):
        stream = transport.Stream(call.binding.model, None, redaction.Stream(()))
        return transport.send(stream, call.one.prompt, {}, {}, call.deadline, call.on_send)

    policy = SimpleNamespace(
        read=lambda work: mr.Policy(order=("demo",)),
        resolve=lambda work, route: mr.Binding(route=route, driver="demo", payer="test", pool="test",
                                               model="demo", payment="subscription"),
        instructions=lambda one, route: one.instructions,
    )
    privacy = SimpleNamespace(permits=lambda *args: True, sensitive=lambda *args: False, redact=lambda text: text)
    spec = mr.DriverSpec(payment="subscription", run=run, hosts=("demo.invalid",))
    router = mr.Router(mr.Ports(policy=policy, privacy=privacy), mr.Registry({"demo": spec}))

    def call(url):
        return router.run(mr.One(work=WORK, instructions="", prompt=url))

    allowed = "https://demo.invalid/post"
    assert call(allowed).report.sends == 1
    denied = call("https://api.openai.com/post")
    assert denied.code == "undeclared-host" and denied.report.sends == 0
    assert opened == [allowed]
