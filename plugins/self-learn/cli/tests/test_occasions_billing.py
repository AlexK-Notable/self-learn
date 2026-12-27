"""S-263: who pays for the nightly reader, and its monthly limit
(`accounts/money.py`). No real model is ever called: the sessions run
against the fake Claude Code. Each launch first writes down whether it was
given a key and whose, as a word, never what its environment holds."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from datetime import datetime, timezone

import pytest

from _test_script_programs import register
from claude_agent_sdk import ResultMessage

from self_learn import ask, cli, hook_entry, provider, serve, settings
from self_learn.invocation import failure_class
from self_learn.invocation.contract import LOG_TEMPLATES
from self_learn.invocation_sdk import lifecycle
from self_learn.invocation_sdk.backend import SdkBackend, SdkOutcome, _map_result_message
from self_learn.invocation_sdk.events import EventLog
from self_learn.accounts import money, keys, prices
from self_learn.occasions import call
from self_learn.portrait.call import CallFailed

from test_usage_limits import noted  # noqa: F401
from test_invocation_sdk import _FOUR_SURFACES, FAKE_CLI, _spec

NOW = datetime(2026, 12, 24, 3, 0, tzinfo=timezone.utc)
NEXT_MONTH = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)
OURS = "placeholder-ours"
THEIRS = "placeholder-theirs"
#: 2 input, 96,084 written to the cache for an hour, 3,138 read from it, 5,942 output.
MEASURED = {
    "input_tokens": 2, "cache_creation_input_tokens": 96084, "cache_read_input_tokens": 3138,
    "output_tokens": 5942,
    "cache_creation": {"ephemeral_1h_input_tokens": 96084, "ephemeral_5m_input_tokens": 0},
}


@pytest.fixture
def home(tmp_path, monkeypatch):
    for name in (keys.ANTHROPIC, "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
                 "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "ANTHROPIC_BASE_URL",
                 "ANTHROPIC_CUSTOM_HEADERS", "SELF_LEARN_OCCASIONS_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(keys, "_held", {})
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    home = tmp_path / "home"
    home.mkdir()
    subprocess.run(["git", "init", "-q", str(home)], check=True)
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    return home


def configure(home, *, order=None, **values):
    lines = ["occasions:"] + [f"  {key}: {json.dumps(value)}" for key, value in values.items()]
    if order:
        lines.extend(["accounts:", f"  order: {order}"])
    (home / "config.yaml").write_text("\n".join(lines) + "\n")


KEYS = (keys.ANTHROPIC, "ANTHROPIC_API_KEY")


def whose(name):
    value = os.environ.get(name)
    return "none" if not value else {OURS: "ours", THEIRS: "theirs"}.get(value, "another")


#: Stands in for Claude Code. Besides the two keys it notes the switches a
#: paid call must have, each as yes or no.
SHIM = """\
import json, os, sys
from pathlib import Path
here = Path(__file__).parent
known = {ours!r}
def whose(name):
    value = os.environ.get(name)
    return "none" if not value else known.get(value, "another")
row = dict((name, whose(name)) for name in {keys!r})
row["version_check"] = "-v" in sys.argv
row["model"] = sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv else None
row["login token"] = bool(os.environ.get("ANTHROPIC_AUTH_TOKEN"))
for name, value in {switches!r}.items():
    row[name] = os.environ.get(name, "") == value
with (here / "launches").open("a") as fh:
    fh.write(json.dumps(row) + "\\n")
if row["version_check"]:
    print("2.1.358 (Claude Code)", flush=True)
    sys.exit()
sys.path.insert(0, {fixtures!r})
import fake_claude
plan = json.loads((here / "plan").read_text()) if (here / "plan").exists() else {{}}
print(plan.pop("stderr", ""), file=sys.stderr, flush=True)
transcript = Path(os.environ["SELF_LEARN_CLAUDE_DIR"], "projects", "p", fake_claude.SESSION_ID + ".jsonl")
transcript.parent.mkdir(parents=True, exist_ok=True)
transcript.write_text(json.dumps(plan))
if plan.pop("synthetic", False):
    assistant = fake_claude.assistant_message
    def diagnostic(*args):
        if plan.pop("earlier_reply", False):
            fake_claude.emit(assistant("partial answer", "previous"))
        event = assistant(plan["result"], "diagnostic")
        event["message"].update(model="<synthetic>", usage=plan["usage"])
        event["error"] = "rate_limit"
        return event
    fake_claude.assistant_message = diagnostic
plain = fake_claude.result_message
fake_claude.result_message = lambda **kw: dict(plain(**kw), **plan)
sys.exit(fake_claude.main())
"""
SWITCHES = {
    "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "60000", "CLAUDE_CODE_MAX_RETRIES": "0", "CLAUDE_CODE_RETRY_WATCHDOG": "",
    "CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK": "1", "CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK": "1",
    "CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK": "1", "CLAUDE_CODE_SKIP_PROMPT_HISTORY": "1",
}


class Launches:
    def __init__(self, folder):
        self.folder = folder

    def answers(self, **plan):
        """What the next launches put into their result message; `stderr` is printed."""
        (self.folder / "plan").write_text(json.dumps(plan))

    def take(self):
        """Every launch since the last look, the SDK's version check included."""
        path = self.folder / "launches"
        rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        path.unlink(missing_ok=True)
        return rows


@pytest.fixture
def launches(home, tmp_path, monkeypatch):
    folder = tmp_path / "shim"
    folder.mkdir()
    shim = folder / "claude"
    shim.write_text(f"#!{sys.executable}\n" + SHIM.format(
        ours={OURS: "ours", THEIRS: "theirs"}, keys=KEYS + ("SELF_LEARN_OPENAI_API_KEY", "SELF_LEARN_GEMINI_API_KEY", "GEMINI_API_KEY"), switches=SWITCHES, fixtures=str(FAKE_CLI.parent)))
    shim.chmod(0o755)
    register(shim)
    monkeypatch.setenv("SELF_LEARN_SDK_CLI_PATH", str(shim))
    monkeypatch.setenv("SELF_LEARN_CLAUDE_DIR", str(tmp_path / "claude"))
    monkeypatch.delenv("CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK", raising=False)
    return Launches(folder)


def session(home, surface="analyst", **more):
    return SdkBackend().text_session(replace(_spec(surface, home=home, prompt="ok_text"), **more))


def spawn_once(home, job="reader", **more):
    """One whole call, through a real child process."""
    return call.answer(home, job=job, name="n1", doctrine="d", prompt="ok_text", **more)


def held(rows):
    return [[row[name] for name in KEYS] for row in rows]


# ------------------------------------------------------------- the child's key


@pytest.mark.parametrize("ambient", [None, THEIRS])
@pytest.mark.parametrize("job", ["reader", "checker"])
def test_the_key_reaches_the_reader_and_its_checker(home, launches, monkeypatch, job, ambient):
    configure(home, route="api")
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "placeholder-token")
    if ambient:
        monkeypatch.setenv("ANTHROPIC_API_KEY", ambient)
    keys.hold()
    launches.answers(usage=MEASURED)
    assert spawn_once(home, job).text
    check, child = launches.take()
    assert check["version_check"] and held([check]) == [["none", "none"]]
    assert held([child]) == [["none", "ours"]] and not child["login token"]
    # What was booked is what it may ask for, once.
    assert child["model"] == "claude-sonnet-5-6"
    assert not [name for name in SWITCHES if not child[name]]


@pytest.mark.parametrize("surface", [*_FOUR_SURFACES, "search"])
def test_only_booked_search_gets_a_key_among_these_sessions(home, launches, monkeypatch, surface):
    configure(home, route="api")
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    monkeypatch.setenv("ANTHROPIC_API_KEY", THEIRS)
    monkeypatch.setenv("CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK", "1")  # no command has started here
    if surface == "search":
        assert spawn_once(home, "search").account == "anthropic-key"
        assert held(launches.take()) == [["none", "ours"]]
        return
    else:
        session(home, surface)
    assert held(launches.take()) == [["none", "none"]]


def test_a_token_nobody_booked_gets_no_key(paid, launches):
    outcome = session(paid, billing_token=money.Token("2026-12", "x", "api", "sonnet"))
    assert not outcome.ok and outcome.failure_class == "environment" and not launches.take()
    token = money.reserve(paid, "reader", "sonnet", 1, NOW)
    assert not session(paid, billing_token=token).ok  # an unrelated agent cannot use it
    money.settle(paid, token, MEASURED, NOW)
    launches.take()
    assert not session(paid, billing_token=token).ok and not launches.take()  # one booking, one call


@pytest.mark.parametrize("before,after,child,charged", [("subscription", "api", "none", "subscription"),
                                                         ("api", "subscription", "ours", "api")])
def test_a_setting_changed_during_a_call_changes_only_the_next(home, launches, monkeypatch, before, after, child,
                                                                charged):
    cap = 0 if before == "subscription" else 10.0
    configure(home, route=before, api_monthly_usd=cap)
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    keys.hold()
    launches.answers(usage=MEASURED)
    monkeypatch.setattr(lifecycle, "sweep_orphan",
                        lambda *a, **k: configure(home, route=after, api_monthly_usd=cap))
    spawn_once(home)
    assert held(launches.take())[-1] == ["none", child]
    row = json.loads(money._path(home).read_text())[datetime.now(timezone.utc).strftime("%Y-%m")]
    assert {route: bool(row[route]["usd"]) for route in ("api", "subscription")} == {
        "api": charged == "api", "subscription": charged == "subscription"}
    assert journal(home)[0]["route"] == charged


def test_the_journal_names_the_route_the_call_was_booked_on(paid, monkeypatch):
    configure(paid, route="subscription")
    chosen = call.model
    monkeypatch.setattr(call, "model", lambda *a: configure(paid, route="api") or chosen(*a))
    Sessions(paid, monkeypatch, said())
    ask_once(paid)
    assert journal(paid)[0]["route"] == "api" and total(paid) > 0


def test_the_search_holds_if_the_final_environment_would_charge_another_provider(home, launches, monkeypatch):
    configure(home, route="api")
    monkeypatch.setenv("ANTHROPIC_API_KEY", THEIRS)

    def change(*_a, **_k):
        configure(home, route="subscription")
        monkeypatch.setenv("SELF_LEARN_PROVIDER", "bedrock")

    monkeypatch.setattr(lifecycle, "sweep_orphan", change)
    with pytest.raises(CallFailed) as exc:
        spawn_once(home, "search")
    assert exc.value.environment and not exc.value.sent and not launches.take()


def test_an_exported_key_is_held_even_without_a_dedicated_key(home, launches, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", THEIRS)
    keys.hold()
    session(home)
    assert held(launches.take()) == [["none", "none"]] * 2
    configure(home, route="api")
    session(home)
    assert held(launches.take())[-1] == ["none", "none"]
    configure(home, route="subscription")
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    session(home)
    assert held(launches.take())[-1] == ["none", "none"]


def test_a_missing_dedicated_key_falls_through_without_using_an_exported_one(home, launches, monkeypatch):
    configure(home, route="api")
    monkeypatch.setenv("ANTHROPIC_API_KEY", THEIRS)
    keys.hold()
    assert spawn_once(home).account == "plan"
    assert held(launches.take())[-1] == ["none", "none"]
    configure(home, route="api", order="anthropic-key")
    with pytest.raises(CallFailed, match="no key is set") as failed:
        spawn_once(home)
    assert failed.value.environment and not launches.take()


@pytest.mark.parametrize("ours", [True, False])
@pytest.mark.parametrize("enter", ["command", "hook"])
def test_a_process_starts_nothing_that_inherits_a_key(home, monkeypatch, capsys, enter, ours):
    """Both names are put away as a process starts, so git, a hook, a detached
    run or the SDK's version check never sees them. The route alone is reason
    enough for the standard one."""
    configure(home, route="api")
    if ours:
        monkeypatch.setenv(keys.ANTHROPIC, OURS)
    monkeypatch.setenv("ANTHROPIC_API_KEY", THEIRS)
    if enter == "command":
        assert cli.main(["config", "get", "occasions.route"]) == 0
        seen = [whose(name) for name in KEYS]
    else:
        seen = []
        monkeypatch.setattr(sys, "argv", ["self-learn-hook", "session-start"])
        monkeypatch.setattr(hook_entry, "_find_self_learn", lambda: "x")
        monkeypatch.setattr(hook_entry.shutil, "which", lambda _name: "x")
        monkeypatch.setattr(hook_entry, "_session_start", lambda *_a: seen.extend(whose(name) for name in KEYS))
        assert hook_entry.main() == 0
    assert seen == ["none", "none"]
    assert bool(keys.get(keys.ANTHROPIC)) is ours
    restarted = dict.fromkeys(["PATH"], "x")
    keys.restart(restarted)
    assert (restarted.get(keys.ANTHROPIC) == OURS) is ours


def test_the_hosts_restart_keeps_the_key(home, monkeypatch):
    monkeypatch.setattr(keys, "_held", {keys.ANTHROPIC: OURS})
    given = {}
    monkeypatch.setattr(serve, "_reexec", lambda _argv, env: given.update(env))
    monkeypatch.setattr(serve, "_new_code_imports", lambda *a, **k: (True, ""))
    watch = serve._CodeWatch(running="a", started_at=1.0)
    serve._attempt_reexec(home, home, watch, pid=1, tick_secs=60, current="b", env_now=None,
                          moment=2.0)
    assert given[keys.ANTHROPIC] == OURS


# ------------------------------------------------------------------ the prices


def test_the_estimate_matches_a_measured_call():
    assert prices.estimate("sonnet", MEASURED) == pytest.approx(0.4440738, abs=1e-9)
    assert prices.estimate("claude-sonnet-5-6", MEASURED) == pytest.approx(0.4440738, abs=1e-9)
    # A write whose length is not given counts as an hour's.
    assert prices.estimate("sonnet", {k: v for k, v in MEASURED.items() if k != "cache_creation"}) == (
        pytest.approx(0.4440738, abs=1e-9))
    five = {**MEASURED, "cache_creation": {"ephemeral_5m_input_tokens": 96084, "ephemeral_1h_input_tokens": 0}}
    assert prices.estimate("sonnet", five) == pytest.approx(0.4440738 - 96084 * 1.5e-6, abs=1e-9)


def test_a_model_from_before_has_a_price_for_an_estimate_and_never_for_the_key():
    used = {"input_tokens": 1_000_000, "cache_read_input_tokens": 1_000_000, "output_tokens": 1_000_000}
    assert prices.estimate("claude-opus-5-5", used) == pytest.approx(4 + 0.20 + 20)
    assert prices.estimate("claude-sonnet-5-5", used) == pytest.approx(2 + 0.10 + 10)
    assert prices.estimate("claude-sonnet-5", used) == pytest.approx(2 + 0.20 + 10)
    assert prices.estimate("claude-fable-5-1", used) == pytest.approx(10 + 0.25 + 50)
    assert prices.estimate("claude-fable-5-1[1m]", used) == pytest.approx(10 + 0.25 + 50)
    written = {"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 2_000_000,
               "cache_creation": {"ephemeral_5m_input_tokens": 1_000_000}}
    assert [prices.estimate(m, written) for m in ("claude-opus-5-5", "claude-sonnet-5-5", "claude-sonnet-5", "claude-fable-5-1")] == [
        pytest.approx(5 + 8), pytest.approx(2.5 + 4), pytest.approx(2.5 + 4), pytest.approx(12.5 + 20)]
    assert "No price is known" in money._no_price("claude-opus-5-5")
    with pytest.raises(ValueError):
        prices.worst("claude-opus-5-5", 0)


def test_haiku_costs_more_over_a_long_prompt_and_an_unknown_model_has_no_price():
    short = {"input_tokens": 100_000, "output_tokens": 1000}
    long = {"input_tokens": 100_000, "cache_read_input_tokens": 1, "output_tokens": 1000}
    assert prices.estimate("haiku", short) == pytest.approx(0.0105)
    assert prices.estimate("haiku", long) == pytest.approx(0.0525 + 0.05e-6)
    with pytest.raises(ValueError):
        prices.estimate("claude-sonnet-3", MEASURED)


# ------------------------------------------------------------------- the limit


@pytest.fixture
def paid(home, monkeypatch):
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    configure(home, route="api", api_monthly_usd=10.0, order="anthropic-key")
    monkeypatch.setattr("self_learn.accounts.route._sleep", lambda _: None)
    return home


def spent(home, now=NOW):
    return money.status(home, now)["usd"]


def test_a_call_is_booked_at_its_worst_and_then_at_its_cost(paid):
    token = money.reserve(paid, "reader", "sonnet", 200_000, NOW)
    # Four requests, 1,240,000 tokens at the hour price and 240,000 of output.
    assert spent(paid) == pytest.approx(4.96 + 2.40)
    assert money.settle(paid, token, MEASURED, NOW) == pytest.approx(0.4440738)
    assert spent(paid) == pytest.approx(0.4440738)
    assert money.settle(paid, token, MEASURED, NOW) is None  # once only
    assert spent(paid) == pytest.approx(0.4440738)
    # Claude Code's own figure wins when it is higher.
    money.settle(paid, money.reserve(paid, "checker", "sonnet", 1, NOW), MEASURED, NOW, reported_usd=1.0)
    assert spent(paid) == pytest.approx(1.4440738)


def test_a_call_without_usage_keeps_its_booking(paid):
    token = money.reserve(paid, "reader", "sonnet", 200_000, NOW)
    assert money.settle(paid, token, None, NOW) is None
    assert money.settle(paid, token, {"input_tokens": 5}, NOW) is None  # no output count
    assert spent(paid) == pytest.approx(7.36)


def test_the_plan_login_is_recorded_and_never_limited(home):
    configure(home, api_monthly_usd=0)
    token = money.reserve(home, "reader", "some-other-model", 10**9, NOW)
    assert money.settle(home, token, MEASURED, NOW, reported_usd=0.25) == 0.25
    row = json.loads(money._path(home).read_text())["2026-12"]
    assert row["subscription"]["usd"] == 0.25 and row["subscription"]["output"] == 5942
    assert spent(home) == 0


def test_the_limit_stops_the_calls_until_the_month_turns(paid):
    configure(paid, route="api", api_monthly_usd=0.4)
    money.settle(paid, money.Token("2026-12", "x", "api", "sonnet"), MEASURED, NOW)
    assert spent(paid) == 0  # a call that was never booked is not counted
    configure(paid, route="api", api_monthly_usd=5.2)
    for _ in range(3):
        money.settle(paid, money.reserve(paid, "reader", "sonnet", 1, NOW), MEASURED, NOW)
    assert spent(paid) == pytest.approx(1.332, abs=1e-3)
    with pytest.raises(CallFailed, match="nearly reached"):
        money.reserve(paid, "reader", "sonnet", 1, NOW)
    configure(paid, route="api", api_monthly_usd=1.3, order="anthropic-key")
    assert "is reached" in money.refusal(paid, "checker", NOW)
    assert money.status(paid, NOW)["stopped"]
    configure(paid, route="api", api_monthly_usd=5.2)
    assert money.refusal(paid, "reader", NEXT_MONTH) is None and spent(paid, NEXT_MONTH) == 0
    configure(paid, route="api", api_monthly_usd=0)
    assert "nothing may be spent" in money.refusal(paid, "reader", NEXT_MONTH)


def test_parallel_calls_cannot_cross_the_limit_together(paid, noted):  # noqa: F811
    """Twelve calls at once, each able to cost $7.36, against $10: one fits.
    They are also the first ever, so the record does not exist yet."""
    gate, started, refused = threading.Barrier(12), [], []

    def call():
        gate.wait()
        try:
            started.append(money.reserve(paid, "reader", "sonnet", 200_000, NOW))
        except CallFailed as exc:
            refused.append(str(exc))

    threads = [threading.Thread(target=call) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(started) == 1 and len(refused) == 11
    assert all("nearly reached" in why for why in refused), refused
    assert spent(paid) == pytest.approx(7.36)
    assert any(n[3] for n in noted["occasions.api_monthly_usd"])


def test_a_look_that_falls_between_the_first_record_and_its_byte_reads_the_record(paid, monkeypatch):
    """A look made without the lock (the check before a call books) can find
    no record and then the byte that says one was written: the first call ever
    wrote both in between. That is not a missing record; one more read finds
    it. Seen as one refusal in twelve parallel first calls saying the record
    cannot be read."""
    money.reserve(paid, "reader", "sonnet", 200_000, NOW)
    record, real, looks = money._path(paid), Path.read_bytes, []

    def not_there_yet(self):
        if self == record and not looks:
            looks.append(1)
            raise FileNotFoundError(str(self))
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", not_there_yet)
    assert money._read(record) == json.loads(real(record))
    assert looks == [1]
    configure(paid, route="api", api_monthly_usd=12)
    assert money.refusal(paid, "reader", NOW) is None


@pytest.mark.parametrize("damage", ["", "[]", '{"2026-12": {"api": {"usd": -1}, "subscription": {"usd": 0}, "open": {}}}',
                                    '{"2026-12": {"api": {"usd": Infinity}, "subscription": {"usd": 0}, "open": {}}}', None,
                                    "{}", '{"2026-13": {"api": {"usd": 0}, "subscription": {"usd": 0}, "open": {}}}',
                                    '{"2026-12": {"api": {"usd": 0, "calls": "2"}, "subscription": {"usd": 0}, "open": {}}}',
                                    '{"2026-12": {"api": {"usd": 0}, "subscription": {"usd": 0}, "open": {}, "provider_limit": 3}}'])
def test_a_record_that_cannot_be_read_stops_the_calls(paid, damage):
    money.reserve(paid, "reader", "sonnet", 1, NOW)
    record = money._path(paid)
    if damage is None:
        record.unlink()
    else:
        record.write_text(damage)
    assert "cannot be read" in money.refusal(paid, "reader", NOW)
    assert money.status(paid, NOW)["usd"] is None
    with pytest.raises(CallFailed, match="cannot be read"):
        money.reserve(paid, "reader", "sonnet", 1, NOW)
    assert (record.read_text() if record.exists() else None) == damage


def test_a_model_without_a_price_and_bedrock_may_not_use_the_key(paid, monkeypatch):
    with pytest.raises(CallFailed, match="No price is known"):
        money.reserve(paid, "reader", "claude-sonnet-3", 1, NOW)
    monkeypatch.setenv("SELF_LEARN_OCCASIONS_MODEL", "claude-sonnet-3")
    assert "No price is known" in money.refusal(paid, "reader", NOW)
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    assert "Bedrock" in money.refusal(paid, "reader", NOW)


# --------------------------------------------------------- the provider's limit

#: What Claude Code 2.1.358 answered when a local stand-in for the API gave it
#: each error Anthropic documents (2026-12-24).
SPENT = [
    "API Error: 400 You have reached your specified API usage limits. You will regain access on 2027-01-01 at 00:00 UTC.",
    "API Error: 400 You have reached your specified workspace API usage limits. You will regain access on 2027-01-01 at 00:00 UTC.",
    "API Error: Request rejected (429) · You have reached your API usage limits: your organization has crossed its "
    "monthly API usage threshold, set based on your organization's API tier. You will regain access on 2027-01-01 at 00:00 UTC.",
    "Credit balance is too low",
    "API Error: 402 There is an issue with your billing or payment information.",
]


@pytest.mark.parametrize("message", SPENT)
def test_a_spent_key_is_an_environment_failure_that_is_never_retried(home, launches, message):
    launches.answers(is_error=True, result=message)
    outcome = session(home)
    assert launches.take() and not outcome.ok
    assert outcome.failure_class == "environment"  # only `transient` is retried
    assert failure_class.is_spend_refusal(outcome.detail)
    assert "quota" not in failure_class.hold_fix(outcome.detail)


@pytest.mark.parametrize("message", [
    "API Error: Request rejected (429) · This request would exceed your organization's rate limit of 50 requests per minute.",
    "Claude AI usage limit reached|1800000000",
    "authentication_error: invalid x-api-key",
])
def test_other_refusals_do_not_end_the_month(message):
    assert not failure_class.is_spend_refusal(message)


def refuse(home, now=NOW):
    return money.note_provider_limit(home, money.reserve(home, "reader", "sonnet", 1, now), now)


def test_the_providers_limit_is_remembered_for_the_month(paid):
    refuse(paid)
    why = money.refusal(paid, "reader", NOW)
    assert "Anthropic refused the API key on 2026-12-24" in why and why in money.sentence(paid, NOW)
    with pytest.raises(CallFailed, match="Anthropic refused"):
        money.reserve(paid, "checker", "sonnet", 1, NOW)
    money.reserve(paid, "reader", "sonnet", 1, NOW, by_hand=True)
    assert money.refusal(paid, "reader", NEXT_MONTH) is None


def test_setting_the_limit_again_lets_the_key_be_tried_again(paid, monkeypatch, capsys):
    for marker in settings.AGENT_CALLER_MARKERS:
        monkeypatch.delenv(marker, raising=False)
    git = ["git", "-C", str(paid), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    for args in (["add", "config.yaml"], ["commit", "-qm", "start"]):
        subprocess.run([*git, *args], check=True)
    refuse(paid)
    assert cli.main(["config", "set", "occasions.route", "api"]) == 0
    assert money.refusal(paid, "reader", NOW) is not None
    assert cli.main(["config", "set", money.CAP_SETTING, "10"]) == 0  # the same figure counts too
    assert money.refusal(paid, "reader", NOW) is None


# ---------------------------------------------------------------- what is shown


def doctor_row(home, name="anthropic-key"):
    from self_learn.accounts import display

    return next(provider.Row(name=n, verdict=v, detail=d) for v, n, d in display.doctor_rows(home) if n == name)


def test_doctor_and_the_settings_say_the_route_and_the_estimate(home, monkeypatch, capsys):
    assert "No host key" in doctor_row(home).detail
    assert doctor_row(home, "occasions.read").detail == "the plan login"
    configure(home, route="api", reader_enabled=False)
    assert doctor_row(home, "occasions.read").detail == "the plan login"
    configure(home, route="api", reader_enabled=True)
    missing = doctor_row(home, "occasions.read")
    assert missing.verdict == "OK" and missing.detail == "the plan login"
    configure(home, route="api", reader_enabled=True, order="anthropic-key")
    assert doctor_row(home, "occasions.read").verdict == "WARN"
    assert "No host key" in doctor_row(home).detail and keys.ANTHROPIC in doctor_row(home).detail

    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    now = datetime.now(timezone.utc)
    money.settle(home, money.reserve(home, "reader", "sonnet", 1, now), MEASURED, now)
    line = "Anthropic estimate $0.44 of $200.00."
    assert doctor_row(home).verdict == "OK" and line in doctor_row(home).detail
    assert doctor_row(home, "occasions.read").detail == "the Anthropic key"
    assert line in next(r.detail for r in settings.preflight(home) if r.name == "accounts.order")
    rows = {row["name"]: row["now"] for row in cli.config_rows(home)}
    assert line in rows.pop("accounts.order")
    assert "use your Claude plan" in rows.pop("provider.name") and not any(rows.values())
    for command in (["doctor", "accounts"], ["doctor", "settings"], ["config", "get", "--json"]):
        cli.main(command)
    said = capsys.readouterr()
    assert line in said.out and OURS not in said.out + said.err


def test_doctor_warns_when_not_even_one_call_fits_under_the_limit(home, monkeypatch):
    monkeypatch.setenv(keys.ANTHROPIC, OURS)
    configure(home, route="api", reader_enabled=True, api_monthly_usd=0.10, order="anthropic-key")
    row = doctor_row(home)
    assert row.verdict == "WARN" and "one call could cost $0.72" in row.detail and "Raise the limit" in row.detail
    assert "one call could cost $4.16" in doctor_row(home, "occasions.read").detail
    configure(home, route="api", reader_enabled=True, api_monthly_usd=4.20)
    assert doctor_row(home).verdict == "OK"


def test_the_running_host_is_asked_whether_it_has_the_key(home, monkeypatch):
    """`doctor` runs in a person's shell, which has no key; the host does."""
    configure(home, route="api", reader_enabled=True, order="anthropic-key")
    folder = money._path(home).parent.parent
    monkeypatch.setattr(serve.procs, "pid_alive", lambda _pid: True)
    monkeypatch.setattr(keys, "_held", {keys.ANTHROPIC: OURS})
    serve.write_heartbeat(folder, pid=os.getpid() + 1, next_job=None)
    monkeypatch.setattr(keys, "_held", {})
    assert money.status(home, NOW)["key_present"] and doctor_row(home).verdict == "WARN"
    assert "not reported its payer" in doctor_row(home).detail
    assert "the Anthropic key (not yet confirmed)" in doctor_row(home, "occasions.read").detail
    assert OURS not in serve.heartbeat_path(folder).read_text()
    serve.write_heartbeat(folder, pid=os.getpid() + 1, next_job=None)
    monkeypatch.setenv(keys.ANTHROPIC, OURS)  # in this shell only: the reader would not have it
    assert not money.status(home, NOW)["key_present"] and doctor_row(home).verdict == "WARN"
    assert doctor_row(home, "occasions.read").verdict == "WARN"


def test_an_echoed_key_is_written_and_shown_nowhere(paid, launches, tmp_path, capfd, caplog):
    launches.answers(is_error=True, api_error_status=400, stderr=f"stderr {OURS}",
                     result=f"API Error: 400 Invalid credential {OURS}, ending in {OURS[-6:]}.",
                     usage={**NOTHING, "service_tier": OURS, "cache_creation": {"note": OURS}})
    with pytest.raises(CallFailed, match=r"Invalid credential \[key\], ending in \[key\]") as why:
        spawn_once(paid)
    assert launches.take()[-1]["ANTHROPIC_API_KEY"] == "ours"
    assert OURS not in str(why.value)
    said = capfd.readouterr()
    assert "stderr" not in said.err and OURS not in said.out + said.err + caplog.text
    files = [p for root in (paid, tmp_path / "cache") for p in root.rglob("*") if p.is_file()]
    assert money._path(paid) in files and money._path(paid).with_name("journal.jsonl") in files
    assert not [p for p in files if OURS.encode() in p.read_bytes()]
    assert not [p for p in files if "sessions" in p.parts]  # no copy of the transcript
    assert money._path(paid).stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("header", ["x-api-key: placeholder-other", "Accept: a\nAUTHORIZATION : placeholder-other"])
@pytest.mark.parametrize("job", ["reader", "search"])
def test_a_header_that_signs_in_as_someone_else_stops_both_routes(paid, monkeypatch, job, header):
    sessions = Sessions(paid, monkeypatch, said())
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "X-Team: reading")
    ask_once(paid, job)
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", header)
    with pytest.raises(CallFailed, match="ANTHROPIC_CUSTOM_HEADERS") as why:
        ask_once(paid, job)
    assert why.value.environment and "other" not in str(why.value) and len(sessions.specs) == 1


# ------------------------------------------------------------ one whole call


class Sessions:
    """Stands in for the seam: hands back each outcome, and notes what was
    booked while the session ran."""

    def __init__(self, home, monkeypatch, *outcomes):
        self.home, self.outcomes, self.specs, self.booked = home, list(outcomes), [], []
        monkeypatch.setattr(ask, "_backend", self)

    def write_session(self, spec):
        self.specs.append(spec)
        self.booked.append(money.status(self.home, datetime.now(timezone.utc))["usd"])
        return self.outcomes.pop(0)


def said(text="An answer.", **more):
    return SdkOutcome(ok=True, rc=0, stdout=text, detail="", failure=None, usage=MEASURED, **more)


def failed(detail, failure="exit", **more):
    return SdkOutcome(ok=False, rc=1, stdout="", detail=detail, failure=failure,
                      failure_class=failure_class.classify(failure, detail), **more)


#: What Claude Code reports for a call the API turned away.
NOTHING = {"input_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 0}


def refused_result(detail):
    message = ResultMessage(subtype="error", duration_ms=1, duration_api_ms=1, is_error=True, num_turns=1,
                            session_id="s", result=detail, api_error_status=400, usage=NOTHING)
    return _map_result_message(_spec("analyst", home=Path(".")), message, "", LOG_TEMPLATES["analyst"], EventLog())


@pytest.mark.parametrize("earlier", [False, True])
def test_synthetic_first_refusal_through_reader(paid, launches, earlier):
    configure(paid, route="api", order="anthropic-key", timeout_secs=4)
    keys.hold()
    launches.answers(is_error=True, synthetic=True, earlier_reply=earlier, usage=NOTHING, num_turns=1,
                     api_error_status=429, total_cost_usd=0, result="API Error: Request rejected (429) rate limit")
    with pytest.raises(CallFailed) as failure:
        spawn_once(paid)
    assert failure.value.sent and launches.take()[-1]["ANTHROPIC_API_KEY"] == "ours"
    row, = json.loads(money._path(paid).read_text()).values()
    assert bool(row["open"]) is earlier and row["api"]["usd"] == 0


def ask_once(home, job="reader", **more):
    return call.answer(home, job=job, name="n1", doctrine="d" * 100_000, prompt="p" * 100_000, **more)


def total(home):
    return money.status(home, datetime.now(timezone.utc))["usd"]


def journal(home):
    return [json.loads(line) for line in money._path(home).with_name("journal.jsonl").read_text().splitlines()]


def test_a_paid_call_is_booked_settled_and_journalled(paid, monkeypatch):
    sessions = Sessions(paid, monkeypatch, said(cost_usd=0.5), said(cost_usd=0.25))
    answer = ask_once(paid)
    assert (answer.text, answer.usage, answer.cost_usd) == ("An answer.", MEASURED, 0.5)
    assert sessions.booked == [pytest.approx(7.36)] and total(paid) == 0.5
    assert OURS not in repr(sessions.specs[0]) and sessions.specs[0].model == "claude-sonnet-5-6"
    ask_once(paid, "search")
    assert total(paid) == pytest.approx(0.5 + 0.4440738)
    first, second = journal(paid)
    assert (first["job"], first["route"], first["usage"], first["estimated_usd"]) == ("reader", "api", MEASURED, 0.5)
    assert (second["job"], second["route"]) == ("search", "api")
    assert second["estimated_usd"] == pytest.approx(0.4440738)
    assert OURS not in json.dumps([first, second]) and "ppp" not in json.dumps([first, second])


def test_a_call_that_never_started_costs_nothing_and_a_silent_one_keeps_its_booking(paid, monkeypatch):
    Sessions(paid, monkeypatch, failed("", "not-found"), failed("", "timeout"))
    with pytest.raises(CallFailed):
        ask_once(paid)
    assert total(paid) == 0
    from self_learn.accounts import rests
    rests.clear(paid, account="anthropic-key")
    with pytest.raises(CallFailed, match="did not answer within"):
        ask_once(paid)
    assert total(paid) == pytest.approx(7.36)


@pytest.mark.parametrize("outcome,usd", [
    # The reply was lost: the zeros Claude Code reports prove nothing.
    (lambda: failed("API Error: Connection closed.", usage=NOTHING, cost_usd=0.0), 7.36),
    (lambda: failed("API Error: 500 Internal server error", usage=NOTHING, api_status=500), 7.36),
    (lambda: replace(said(), usage=NOTHING), 7.36),
    # Words alone or a status without evidence of no earlier reply cannot release the booking.
    (lambda: failed("API Error: Request rejected (429) · This request would exceed your organization's rate limit.",
                    usage=NOTHING), 7.36),
    (lambda: failed("Prompt is too long", api_status=400), 7.36),
    (lambda: refused_result("Prompt is too long"), 0),
])
def test_only_a_refusal_gives_a_booking_back(paid, monkeypatch, outcome, usd):
    configure(paid, route="api", order="anthropic-key", api_monthly_usd=10, timeout_secs=4)
    sessions = Sessions(paid, monkeypatch, outcome())
    try:
        ask_once(paid)
    except CallFailed as why:
        assert why.environment == (why.reason in ("busy", "lost"))
    assert len(sessions.specs) == 1
    assert total(paid) == pytest.approx(usd)


def test_the_stop_and_the_booking_are_saved_together_or_the_owner_is_told(paid, monkeypatch):
    configure(paid, route="api", api_monthly_usd=20, order="anthropic-key")
    sessions = Sessions(paid, monkeypatch, *(refused_result(SPENT[0]) for _ in range(3)))
    write, broken, written = money.fsops.private_write, [], []

    def writing(path, text):
        if broken:
            raise OSError("no room")
        if path.name == "api-spend.json":  # not the instructions, which go by file
            written.append(next(iter(json.loads(text).values())))
        write(path, text)

    monkeypatch.setattr(money.fsops, "private_write", writing)
    with pytest.raises(CallFailed, match="waits for the next month"):
        ask_once(paid)
    assert [(bool(row["open"]), "provider_limit" in row) for row in written] == [(True, False), (False, True)]

    money.forget_provider_limit(paid)
    monkeypatch.setattr(ask, "_backend", type("Breaks", (), {
        "write_session": lambda _self, spec: broken.append(1) or sessions.write_session(spec)})())
    with pytest.raises(CallFailed, match="could not be saved") as why:
        ask_once(paid)
    assert why.value.environment and len(sessions.specs) == 2
    assert total(paid) == pytest.approx(7.36)
    with pytest.raises(CallFailed, match="cannot be read or saved") as why:
        ask_once(paid)
    assert why.value.environment and len(sessions.specs) == 2


def test_a_refusal_after_midnight_stops_the_new_month(paid, monkeypatch):
    class Clock(datetime):
        times = [datetime(2026, 12, 31, 23, 59, 59, tzinfo=timezone.utc)]

        @classmethod
        def now(cls, tz=None):
            return cls.times.pop(0) if cls.times else datetime(2027, 1, 1, 0, 0, 30, tzinfo=timezone.utc)

    monkeypatch.setattr(call, "datetime", Clock)
    Sessions(paid, monkeypatch, refused_result(SPENT[0]))
    with pytest.raises(CallFailed, match="on 2027-01-01"):
        ask_once(paid)
    assert "on 2027-01-01" in money.refusal(paid, "reader", NEXT_MONTH)
    assert spent(paid) == 0 and money.refusal(paid, "reader", NOW) is None


@pytest.mark.parametrize("message", SPENT)
def test_a_spent_key_ends_the_month_and_a_run_by_hand_may_try_once(paid, monkeypatch, message):
    configure(paid, route="api", api_monthly_usd=20, order="anthropic-key")
    sessions = Sessions(paid, monkeypatch, failed(message, usage=NOTHING), failed(message, usage=NOTHING))
    for by_hand, started in ((False, 1), (False, 1), (True, 2)):
        with pytest.raises(CallFailed, match="its monthly limit is reached or its credit is gone") as why:
            ask_once(paid, by_hand=by_hand)
        assert why.value.environment and len(sessions.specs) == started
    assert total(paid) == pytest.approx(2 * 7.36)


@pytest.mark.parametrize("outcome", [
    failed("API Error: 400 This key may spend no more.", usage=NOTHING),
    failed("API Error: Request rejected (429) · This key may spend no more.", usage=NOTHING),
    failed("This key may spend no more.", usage=NOTHING, api_status=403),
])
def test_unknown_spend_words_do_not_close_the_month(paid, monkeypatch, outcome):
    configure(paid, route="api", api_monthly_usd=20, order="anthropic-key")
    sessions = Sessions(paid, monkeypatch, outcome, said())
    status = outcome.api_status or failure_class.refused_status(outcome)
    if status == 429:
        assert ask_once(paid).sends == 2
    else:
        with pytest.raises(CallFailed) as why:
            ask_once(paid)
        assert why.value.environment
        from self_learn.accounts import rests
        assert rests.active(paid, "anthropic-key", "sonnet", time.time()).reason == "refused-key"
        if status == 400:
            assert "This key may spend no more" in str(why.value)
        with pytest.raises(CallFailed):
            ask_once(paid)
        assert len(sessions.specs) == 1
        rests.clear(paid, account="anthropic-key")
        assert ask_once(paid).text == "An answer."
    assert len(sessions.specs) == 2 and money.refusal(paid, "reader", datetime.now(timezone.utc)) is None


@pytest.mark.parametrize("outcome", [
    failed("Prompt is too long", api_status=400),
    failed("API Error: 413 Something about size."),
    failed("API Error: Request rejected (429) · This request would exceed your organization's rate limit.", api_status=429),
    failed("Something new went wrong.", api_status=500),
    failed("claude exited 1"),
])
def test_trouble_with_one_call_does_not_end_the_run(paid, monkeypatch, outcome):
    sessions = Sessions(paid, monkeypatch, outcome, said())
    if outcome.api_status in (429, 500):
        configure(paid, route="api", order="anthropic-key", api_monthly_usd=20)
        assert ask_once(paid).sends == len(sessions.specs) == 2
        return
    with pytest.raises(CallFailed, match="could not answer") as why:
        ask_once(paid)
    assert not why.value.environment


def test_a_refusal_on_the_plan_login_does_not_speak_of_the_key(paid, monkeypatch):
    configure(paid, route="subscription")
    Sessions(paid, monkeypatch, failed("API Error: 400 Unknown words."))
    with pytest.raises(CallFailed) as why:
        ask_once(paid, "search")
    assert str(why.value) == "The model could not answer." and not why.value.environment


def test_the_words_of_a_refusal_are_short_and_hold_no_key(paid, monkeypatch):
    Sessions(paid, monkeypatch, failed(f"API Error: 400 {OURS} and sk-" + "x...y are bad.\n" + "word " * 200))
    with pytest.raises(CallFailed) as why:
        ask_once(paid)
    assert "[key] and [key] are bad. word" in str(why.value)
    assert OURS not in str(why.value) and "x...y" not in str(why.value) and len(str(why.value)) < 400


def test_the_seam_passes_on_the_status_and_the_whole_usage(home):
    result = ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=True, num_turns=1,
                           session_id="s", result="This key may spend no more.", usage=MEASURED, api_error_status=400)
    outcome = _map_result_message(_spec("analyst", home=home), result, "", LOG_TEMPLATES["analyst"], EventLog())
    assert (outcome.api_status, outcome.usage) == (400, MEASURED)
    assert failure_class.is_refused_call(outcome)


@pytest.mark.parametrize("config", ["occasions:\n  api_monthly_usd: lots\n", "occasions:\n  api_monthly_usd: -5\n",
                                    "occasions: [\n", "occasions: 3\n"])
def test_a_limit_that_cannot_be_read_allows_nothing(home, config):
    assert money.status(home, NOW)["cap"] == 200
    (home / "config.yaml").write_text(config)
    assert money.status(home, NOW)["cap"] == 0


@pytest.mark.parametrize("name,words", [("ANTHROPIC_API_KEY", "plan login"), ("ANTHROPIC_AUTH_TOKEN", "plan login"),
                                        ("ANTHROPIC_BASE_URL", "direct connection"), ("CLAUDE_CODE_USE_FOUNDRY", "Foundry")])
def test_the_plan_login_route_never_bills_anything_else(home, monkeypatch, name, words):
    sessions = Sessions(home, monkeypatch, said())
    monkeypatch.setenv(name, "1")
    with pytest.raises(CallFailed, match=words) as why:
        ask_once(home)
    assert why.value.environment and not sessions.specs
    # What is set in this shell says nothing about a host that runs elsewhere.
    assert money.status(home, NOW)["stopped"]
    monkeypatch.setattr(serve.procs, "pid_alive", lambda _pid: True)
    serve.write_heartbeat(money._path(home).parent.parent, pid=os.getpid() + 1, next_job=None)
    assert not money.status(home, NOW)["stopped"]
