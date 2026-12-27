"""Account boundaries at the actual process, transport and SDK entry points."""

import io
import os
import subprocess
import sys
import urllib.error
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_occasions_billing import (
    home,
    launches,
    session,
    configure,
    _spec,
    NOW,
    OURS,
    ResultMessage,
    LOG_TEMPLATES,
    EventLog,
)

from self_learn import cli, hook_entry, miner, serve, worker
from self_learn.index import gemini
from self_learn.invocation_sdk import backend

NAMES = ("SELF_LEARN_ANTHROPIC_API_KEY", "SELF_LEARN_OPENAI_API_KEY", "SELF_LEARN_GEMINI_API_KEY", "GEMINI_API_KEY")
VALUES = {k: f"Z{i}vJQ8wK{i}nHdEyUp{i}beRa" for i, k in enumerate(NAMES)}


@pytest.fixture
def loaded(home, monkeypatch):
    for k, v in VALUES.items():
        monkeypatch.setenv(k, v)
    assert cli.main(["config", "get", "occasions.route"]) == 0
    return home


def test_children(loaded, monkeypatch, launches):
    assert not set(os.environ).intersection(NAMES)
    assert gemini.GeminiEmbedder(rpm=0)._key == VALUES[NAMES[2]]
    git = subprocess.run(["git", "--version"], capture_output=True, check=True)
    assert b"git version" in git.stdout
    assert session(loaded).ok
    rows = launches.take()
    assert len(rows) == 2 and rows[0]["version_check"]
    assert all(row[k] == "none" for row in rows for k in NAMES)
    children = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, env, **kw: children.append(env) or SimpleNamespace(pid=77))
    miner.miner_dir().mkdir(parents=True, exist_ok=True)
    assert miner._spawn_run(loaded) == worker._spawn_window(loaded) == 77
    assert [{k: e[k] for k in NAMES if k in e} for e in children] == [{"GEMINI_API_KEY": VALUES[NAMES[2]]}, {}]


def test_host(loaded, monkeypatch):
    serve.write_heartbeat(loaded, pid=os.getpid(), next_job=None)
    beat = serve.read_heartbeat(loaded)
    assert beat["keys"] == {**dict.fromkeys(NAMES, True), "ANTHROPIC_API_KEY": False}
    given = {}
    monkeypatch.setattr(serve, "_reexec", lambda _argv, env: given.update(env))
    monkeypatch.setattr(serve, "_new_code_imports", lambda *a, **k: (True, ""))
    serve._attempt_reexec(
        loaded,
        loaded,
        serve._CodeWatch(running="a", started_at=1.0),
        pid=1,
        tick_secs=60,
        current="b",
        env_now=None,
        moment=2.0,
    )
    assert VALUES.items() <= given.items()


def test_hook(home, monkeypatch):
    for k, v in VALUES.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(sys, "argv", ["self-learn-hook", "session-start"])
    monkeypatch.setattr(hook_entry, "_find_self_learn", lambda: "x")
    monkeypatch.setattr(hook_entry.shutil, "which", lambda _name: "x")
    seen = []
    monkeypatch.setattr(hook_entry, "_session_start", lambda *_a: seen.append(set(os.environ).intersection(NAMES)))
    assert hook_entry.main() == 0 and seen == [set()]


def test_embedding_error(loaded):
    def refuse(*args, **kwargs):
        raise urllib.error.HTTPError("https://example.invalid", 400, "private", {}, io.BytesIO(b"private prompt"))

    client = gemini.GeminiEmbedder(rpm=0, transport=refuse, dim=4)
    with pytest.raises(gemini.GeminiEmbedError, match="HTTP 400") as err:
        client.embed_query(["document"])
    assert "private" not in str(err.value)


def test_mapper_cleans_before_logging(loaded):
    logs = []
    spec = replace(_spec("analyst", home=loaded), log=logs.append, billing_token=SimpleNamespace(route="api"))
    key = VALUES[NAMES[0]]
    message = ResultMessage(
        subtype="error",
        duration_ms=1,
        duration_api_ms=1,
        is_error=True,
        num_turns=1,
        session_id="s",
        result=f"API Error: 400 {key} {key[4:9]}",
    )
    outcome = backend._map_result_message(spec, message, "", LOG_TEMPLATES["analyst"], EventLog())
    assert logs and "400" in outcome.detail
    assert key[4:9] not in repr((logs, outcome, outcome.exc))


def test_stream(loaded):
    events = []
    relay = backend._EventRelay(replace(_spec("analyst", home=loaded), on_event=events.append))
    key = VALUES[NAMES[2]]
    for piece in ["start " + key[:10], key[10:14], key[14:] + " end"]:
        relay.stream(
            SimpleNamespace(event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": piece}})
        )
    assert key[:12] not in "".join(e["text"] for e in events)
    relay.flush()
    assert "".join(e["text"] for e in events) == "start [key] end"


CLOUDS = [
    "CLAUDE_CODE_USE_" + n
    for n in ("BEDROCK", "VERTEX", "FOUNDRY", "MANTLE", "ANTHROPIC_AWS", "ANTHROPIC_GOOGLE_CLOUD", "FUTURE")
]
BOTH = [{name: "1"} for name in CLOUDS + ["ANTHROPIC_BASE_URL", "ANTHROPIC_NEW_BASE_URL", "CLAUDE_CODE_EXTRA_BODY"]]
BOTH += [{"ANTHROPIC_CUSTOM_HEADERS": "X-Team: red\nAuthorization: opaque"}]
PLAN = [
    {"ANTHROPIC_API_KEY": "mine"},
    {"ANTHROPIC_AUTH_TOKEN": "mine"},
    {"ANTHROPIC_PROFILE": "mine"},
    {"ANTHROPIC_FEDERATION_RULE_ID": "r", "ANTHROPIC_ORGANIZATION_ID": "o"},
]


@pytest.mark.parametrize("env", BOTH + PLAN)
@pytest.mark.parametrize("extra", [False, True])
@pytest.mark.parametrize("paid", [False, True])
def test_payer(home, monkeypatch, env, extra, paid):
    from self_learn import ask
    from self_learn.accounts import keys, money
    from self_learn.portrait.call import CallFailed
    from self_learn.provider import ProviderRefused

    if paid:
        configure(home, route="api")
        monkeypatch.setenv(keys.ANTHROPIC, OURS)
    if env in PLAN or next(iter(env)) in CLOUDS:
        assert ask.payer(env, "anthropic")
    if not extra:
        for k, v in env.items():
            monkeypatch.setenv(k, v)
    kwargs = {"extra_env": env} if extra else {}
    if paid and env in PLAN:
        token = money.reserve(home, "reader", "sonnet", 1, NOW, **kwargs)
        final = money.child_env(home, token, **kwargs)
        assert final["ANTHROPIC_API_KEY"] == OURS and not final["ANTHROPIC_AUTH_TOKEN"]
        assert "ANTHROPIC_PROFILE" not in final and "ANTHROPIC_FEDERATION_RULE_ID" not in final
        return
    with pytest.raises(CallFailed):
        money.reserve(home, "reader", "sonnet", 1, NOW, **kwargs)
    if not extra:
        for k in env:
            monkeypatch.delenv(k)
    token = money.reserve(home, "reader", "sonnet", 1, NOW)
    spec = replace(_spec("analyst", home=home), surface="ask", extra_env=env, billing_token=token, model=token.model)
    with pytest.raises(ProviderRefused):
        backend.CliSessionPolicy(spec).env()


def test_non_providers():
    from self_learn import ask

    assert (
        ask.payer(
            {
                "CLAUDE_CODE_USE_POWERSHELL_TOOL": "1",
                "CLAUDE_CODE_USE_MANTLE": "off",
                "ANTHROPIC_FEDERATION_RULE_ID": "r",
            },
            "anthropic",
        )
        is None
    )


def test_short_key_never_written(home, monkeypatch):
    from self_learn.occasions import call
    from self_learn.portrait.call import CallFailed

    monkeypatch.setenv(NAMES[1], "Q!~")
    monkeypatch.setattr(call, "DOCTRINE_ARG_MAX", 2)
    monkeypatch.setattr(call.brief_file, "write", lambda *_: pytest.fail("wrote brief"))
    with pytest.raises(CallFailed, match="key"):
        call.answer(home, name="n", doctrine="instruction Q!~", prompt="ok", job="reader")


@pytest.mark.parametrize("surface", ["miner-reader", "steward", "overseer"])
def test_extra_credentials_never_pay_for_background(home, surface):
    from self_learn.provider import ProviderRefused

    spec = replace(_spec("analyst", home=home), surface=surface, extra_env={"ANTHROPIC_API_KEY": "extra"})
    try:
        env = backend.CliSessionPolicy(spec).env()
    except ProviderRefused:
        return
    assert not env.get("ANTHROPIC_API_KEY")


@pytest.mark.parametrize(
    "status",
    [
        {"authMethod": "claude.ai", "apiProvider": "firstParty", "apiKeySource": "/login managed key"},
        {"authMethod": "oauth_token", "apiProvider": "firstParty"},
        {"authMethod": "api_key", "apiProvider": "firstParty", "apiKeySource": "ANTHROPIC_API_KEY"},
    ],
)
def test_saved_sign_in(home, launches, monkeypatch, status):
    from self_learn.accounts import payer

    monkeypatch.setattr(payer, "auth_status", lambda *a, **k: status)
    result = session(home, "miner-reader")
    assert not result.ok and result.failure_class == "environment" and not launches.take()
    (home / "config.yaml").write_text("accounts:\n  other_sign_in: true\n")
    assert session(home, "miner-reader").ok and launches.take()


def test_status_cache(home, monkeypatch):
    from self_learn.accounts import payer

    ticks = [1]
    seen = []
    monkeypatch.setattr(payer, "_now", lambda: ticks[0])

    def check(*a, **k):
        seen.append(1)
        return {"authMethod": "claude.ai", "apiProvider": "firstParty"}

    monkeypatch.setattr(payer, "auth_status", check)
    for sec in [1] * 20 + [14402]:
        ticks[0] = sec
        assert payer.check(home, "claude", {}, "plan") is None
    assert len(seen) == 2
    assert payer.check(home, "claude", {"CLAUDE_CODE_OAUTH_TOKEN": "other"}, "plan") is None and len(seen) == 3
    assert payer.check(home, "claude", {}, "anthropic-key")


@pytest.mark.parametrize(
    "status",
    [None, {}, {"authMethod": "future", "address": "private address"}, TimeoutError(), OSError("private address")],
)
def test_uncertain_login(home, monkeypatch, status):
    from self_learn import notices
    from self_learn.accounts import payer

    def probe(*args):
        if isinstance(status, Exception):
            raise status
        return status

    monkeypatch.setattr(payer, "auth_status", probe)
    for _ in range(2):
        assert payer.check(home, "claude", {}, "plan") is None
    assert payer.check(home, "claude", {"ANTHROPIC_API_KEY": "x"}, "anthropic-key")
    (note,) = notices.all_notices(home)
    assert "confirm" in note.text and "private address" not in payer.path(home).read_text()
    from self_learn import provider

    row = provider._reader_billing_row(home)
    assert row.verdict == "WARN" and "confirm" in row.detail
    monkeypatch.setattr(payer, "auth_status", lambda *a: {"authMethod": "claude.ai", "apiProvider": "firstParty"})
    assert payer.check(home, "claude", {}, "plan", force=True) is None
    assert not notices.all_notices(home)


def test_transcript_and_metadata(loaded, launches):
    from self_learn.accounts import keys

    value = VALUES[keys.GEMINI][6:11]
    launches.answers(result="answer " + value, permission_denials=[{"note": value}])
    answer = session(loaded)
    assert answer.ok and answer.stdout.startswith("answer ") and answer.transcript["path"]
    assert value not in repr(answer)
    files = [p for p in (loaded.parent / "cache").rglob("*") if p.is_file()]
    assert any(p.suffix == ".jsonl" for p in files)
    assert not any(value.encode() in p.read_bytes() for p in files)


def test_short_splits_and_public_prefix(monkeypatch):
    from self_learn.accounts import keys

    monkeypatch.setattr(keys, "_held", {keys.ANTHROPIC: "sk-ant-" + "R4u71Gmqp", keys.OPENAI: "~5!"})
    assert keys.clean("sk-ant-") == "sk-ant-"
    for value in ("~5!", "R4u71", "71Gmqp", "sk-ant-" + "R4u71Gmqp"):
        stream = keys.Stream()
        result = "".join(stream.feed(c) for c in "abc " + value) + stream.feed("", final=True)
        assert result == "abc [key]"


def test_claude_refund_requires_positive_evidence(loaded):
    from test_occasions_billing import NOTHING, MEASURED

    spec = _spec("analyst", home=loaded)

    def mapped(status, usage, earlier="", turns=1):
        msg = ResultMessage(
            subtype="error",
            duration_ms=1,
            duration_api_ms=1,
            is_error=True,
            num_turns=turns,
            session_id="s",
            result="API Error: 429 refused",
            api_error_status=status,
            usage=usage,
        )
        return backend._map_result_message(spec, msg, earlier, LOG_TEMPLATES["analyst"], EventLog()).first_refusal

    assert mapped(429, NOTHING)
    assert not mapped(None, NOTHING)
    assert not mapped(429, MEASURED, "a third partial answer", 4)
    assert not mapped(429, NOTHING, "a partial answer")
    assert not mapped(429, None)
    assert not mapped(429, dict(NOTHING, cache_creation={"ephemeral_5m_input_tokens": 20}))
    assert not mapped(500, NOTHING)


@pytest.mark.parametrize(
    "method,source,provider,oauth,plan,paid",
    [
        ("claude.ai", None, "firstParty", False, True, False),
        ("claude.ai", "/login managed key", "firstParty", False, False, False),
        ("oauth_token", None, "firstParty", True, True, False),
        ("oauth_token", None, "firstParty", False, False, False),
        ("api_key", "ANTHROPIC_API_KEY", "firstParty", False, False, True),
        ("api_key_helper", None, "firstParty", False, False, False),
        ("third_party", None, "bedrock", False, False, False),
        ("none", None, "firstParty", False, True, False),
    ],
)
def test_auth_matrix(home, monkeypatch, method, source, provider, oauth, plan, paid):
    from self_learn.accounts import payer

    env = {"CLAUDE_CODE_OAUTH_TOKEN": "fake"} if oauth else {}
    row = dict(authMethod=method, apiProvider=provider)
    if source:
        row.update(apiKeySource=source)
    monkeypatch.setattr(payer, "auth_status", lambda *a: row)
    assert (payer.check(home, "cli", env, "plan") is None) == plan
    assert (payer.check(home, "cli", env, "anthropic-key") is None) == paid


def test_other_sign_in_is_explicit(home, monkeypatch, launches):
    from self_learn.accounts import keys

    monkeypatch.setenv(keys.EXPORTED, "placeholder-theirs")
    keys.hold()
    for value, expected in [("false", "none"), ("'yes'", "none"), ("true", "theirs")]:
        (home / "config.yaml").write_text("accounts:\n  other_sign_in: " + value + "\n")
        assert session(home, "miner-reader").ok
        rows = launches.take()
        assert rows[0]["version_check"] and rows[0][keys.EXPORTED] == "none"
        assert rows[-1][keys.EXPORTED] == expected


def test_embedding_redirect(loaded):
    import urllib.request

    redirect = gemini._NoRedirect()
    request = urllib.request.Request("https://example.invalid/", data=b"{}", headers={"x-goog-api-key": "fake"})
    assert redirect.redirect_request(request, None, 302, "found", {}, "https://other.invalid/") is None


def test_explicit_bedrock(home, launches):
    from test_provider import _sdk_resolution

    _sdk_resolution(home)
    assert session(home).ok and launches.take()


@pytest.mark.parametrize("variable", ["ANTHROPIC_BASE_URL", "CLAUDE_CODE_EXTRA_BODY"])
def test_one_turn_checks_overrides_before_session(home, variable):
    from self_learn import ask

    spec = replace(_spec("analyst", home=home), surface="ask", max_turns=1, extra_env={variable: "set"})
    assert variable in (ask.spec_billing(spec) or "")


def test_key_precedes_profile():
    from self_learn import ask

    env = dict(ANTHROPIC_FEDERATION_RULE_ID="r", ANTHROPIC_ORGANIZATION_ID="org", ANTHROPIC_API_KEY="booked")
    assert ask.payer(env, "anthropic").name == "ANTHROPIC_API_KEY"


def test_auth_checks_the_bundled_binary_when_the_sdk_would(home, monkeypatch):
    from self_learn import provider
    from self_learn.accounts import payer

    checked = []
    monkeypatch.setattr(provider, "resolve_cli_choice", lambda _: provider.CliChoice(None, "fallback", "bundled", ""))
    monkeypatch.setattr(payer, "auth_status", lambda cli, *_: checked.append(cli) or {"authMethod": "none"})
    payer.startup(home)
    assert checked == ["bundled"]


def test_embed_key_stops_before_booking(loaded):
    client = gemini.GeminiEmbedder(rpm=0, transport=lambda *a, **k: pytest.fail("sent"), dim=4)
    with pytest.raises(gemini.GeminiEmbedError, match="held"):
        client.embed_batch([VALUES[NAMES[1]]], query=False, before_attempt=lambda: pytest.fail("booked"))


def test_failed_status_save_cannot_reopen_plan(home, monkeypatch):
    from self_learn.accounts import payer

    monkeypatch.setattr(payer, "auth_status", lambda *a: {"authMethod": "api_key"})

    def fail(*args):
        raise OSError

    monkeypatch.setattr(payer.fsops, "private_write", fail)
    assert payer.check(home, "claude", {}, "plan")


def test_one_booking_cannot_launch_twice(home, launches, monkeypatch):
    from self_learn import ask
    from self_learn.accounts import keys
    from test_occasions_billing import spawn_once, MEASURED

    configure(home, route="api")
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    keys.hold()
    launches.answers(usage=MEASURED)
    run = ask.summary_session

    def twice(spec):
        answer = run(spec)
        assert answer.ok
        assert not run(spec).ok
        return answer

    monkeypatch.setattr(ask, "summary_session", twice)
    assert spawn_once(home).text
    assert len([row for row in launches.take() if not row["version_check"]]) == 1
