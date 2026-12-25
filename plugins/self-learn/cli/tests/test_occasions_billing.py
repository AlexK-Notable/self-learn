"""S-NEXT-billing: who pays for the nightly reader, and its monthly limit
(`occasions/billing.py`). No real model is ever called: the sessions run
against the fake Claude Code, which first writes down the environment it was
really given."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from self_learn import cli, provider, serve, settings
from self_learn.invocation import failure_class
from self_learn.invocation_sdk.backend import SdkBackend
from self_learn.occasions import billing
from self_learn.portrait.call import CallFailed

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
    for name in (billing.KEY_ENV, "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
                 "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "SELF_LEARN_OCCASIONS_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(billing, "_held", None)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    return home


def configure(home, **values):
    lines = ["occasions:"] + [f"  {key}: {json.dumps(value)}" for key, value in values.items()]
    (home / "config.yaml").write_text("\n".join(lines) + "\n")


@pytest.fixture
def session(home, tmp_path, monkeypatch):
    """Run one session and return its outcome and the child's environment
    (None when no child was started)."""
    dump = tmp_path / "child-env.json"
    shim = tmp_path / "claude"
    shim.write_text(
        f"#!{sys.executable}\nimport json, os\n"
        f"open({str(dump)!r}, 'w').write(json.dumps(dict(os.environ)))\n"
        f"os.execv({sys.executable!r}, [{sys.executable!r}, {str(FAKE_CLI)!r}])\n"
    )
    shim.chmod(0o755)
    monkeypatch.setenv("SELF_LEARN_SDK_CLI_PATH", str(shim))
    monkeypatch.setenv("CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK", "1")

    def run(job=None, surface="analyst", prompt="ok_text"):
        dump.unlink(missing_ok=True)
        outcome = SdkBackend().text_session(replace(_spec(surface, home=home, prompt=prompt), billing_job=job))
        return outcome, json.loads(dump.read_text()) if dump.exists() else None

    return run


# ------------------------------------------------------------- the child's key


@pytest.mark.parametrize("ambient", [None, THEIRS])
@pytest.mark.parametrize("job", ["reader", "checker"])
def test_the_key_reaches_the_reader_and_its_checker(home, session, monkeypatch, job, ambient):
    configure(home, route="api")
    monkeypatch.setenv(billing.KEY_ENV, OURS)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "placeholder-token")
    if ambient:
        monkeypatch.setenv("ANTHROPIC_API_KEY", ambient)
    outcome, child = session(job)
    assert outcome.ok
    assert child["ANTHROPIC_API_KEY"] == OURS
    assert not child.get(billing.KEY_ENV) and not child.get("ANTHROPIC_AUTH_TOKEN")


@pytest.mark.parametrize("surface,job", [*((s, None) for s in _FOUR_SURFACES), ("analyst", "search")])
def test_no_other_session_carries_either_key(home, session, monkeypatch, surface, job):
    configure(home, route="api")
    monkeypatch.setenv(billing.KEY_ENV, OURS)
    monkeypatch.setenv("ANTHROPIC_API_KEY", THEIRS)
    _outcome, child = session(job, surface)
    assert not child["ANTHROPIC_API_KEY"]
    assert not {OURS, THEIRS} & set(child.values())


def test_an_exported_key_is_taken_out_for_either_reason_and_otherwise_left_alone(home, session, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", THEIRS)
    assert session()[1]["ANTHROPIC_API_KEY"] == THEIRS  # a fresh install works as before
    assert session("reader")[1]["ANTHROPIC_API_KEY"] == THEIRS
    monkeypatch.setenv(billing.KEY_ENV, OURS)
    assert THEIRS not in session()[1].values()
    monkeypatch.delenv(billing.KEY_ENV)
    configure(home, route="api")
    assert THEIRS not in session()[1].values()


def test_a_missing_key_starts_nothing_and_does_not_fall_back_to_the_login(home, session, monkeypatch):
    configure(home, route="api")
    monkeypatch.setenv("ANTHROPIC_API_KEY", THEIRS)  # never taken as the reader's
    outcome, child = session("reader")
    assert child is None
    assert not outcome.ok and outcome.failure_class == "environment"
    why = billing.refusal(home, "reader", NOW)
    assert why == outcome.detail and billing.KEY_ENV in why
    with pytest.raises(CallFailed, match=billing.KEY_ENV) as failed:
        billing.reserve(home, "reader", "sonnet", 10, NOW)
    assert failed.value.environment
    assert billing.refusal(home, "search", NOW) is None


def test_a_command_starts_nothing_that_inherits_the_key(home, session, monkeypatch, capsys):
    """Every command puts the key away as it starts, so git, a hook or a
    detached run never sees it, yet the reader still gets it, also after the
    host has restarted itself."""
    configure(home, route="api")
    monkeypatch.setenv(billing.KEY_ENV, OURS)
    monkeypatch.setenv("ANTHROPIC_API_KEY", THEIRS)
    assert cli.main(["config", "get", "occasions.route"]) == 0
    seen = subprocess.run([sys.executable, "-c", "import os, json; print(json.dumps(dict(os.environ)))"],
                          capture_output=True, text=True, check=True).stdout
    assert OURS not in seen and THEIRS not in seen
    _outcome, child = session("reader")
    assert child["ANTHROPIC_API_KEY"] == OURS and billing.KEY_ENV not in child
    restarted = dict(os.environ)
    billing.give_key(restarted)
    assert restarted[billing.KEY_ENV] == OURS


def test_the_hosts_restart_keeps_the_key(home, monkeypatch):
    monkeypatch.setattr(billing, "_held", OURS)
    given = {}
    monkeypatch.setattr(serve, "_reexec", lambda _argv, env: given.update(env))
    monkeypatch.setattr(serve, "_new_code_imports", lambda *a, **k: (True, ""))
    watch = serve._CodeWatch(running="a", started_at=1.0)
    serve._attempt_reexec(home, home, watch, pid=1, tick_secs=60, current="b", env_now=None,
                          moment=2.0)
    assert given[billing.KEY_ENV] == OURS


# ------------------------------------------------------------------ the prices


def test_the_estimate_matches_a_measured_call():
    assert billing.estimate("sonnet", MEASURED) == pytest.approx(0.4440738, abs=1e-9)
    assert billing.estimate("claude-sonnet-5-6", MEASURED) == pytest.approx(0.4440738, abs=1e-9)
    # A write whose length is not given counts as an hour's.
    assert billing.estimate("sonnet", {k: v for k, v in MEASURED.items() if k != "cache_creation"}) == (
        pytest.approx(0.4440738, abs=1e-9))
    five = {**MEASURED, "cache_creation": {"ephemeral_5m_input_tokens": 96084, "ephemeral_1h_input_tokens": 0}}
    assert billing.estimate("sonnet", five) == pytest.approx(0.4440738 - 96084 * 1.5e-6, abs=1e-9)


def test_haiku_costs_more_over_a_long_prompt_and_an_unknown_model_has_no_price():
    short = {"input_tokens": 100_000, "output_tokens": 1000}
    long = {"input_tokens": 100_000, "cache_read_input_tokens": 1, "output_tokens": 1000}
    assert billing.estimate("haiku", short) == pytest.approx(0.0105)
    assert billing.estimate("haiku", long) == pytest.approx(0.0525 + 0.05e-6)
    with pytest.raises(ValueError):
        billing.estimate("claude-sonnet-3", MEASURED)


# ------------------------------------------------------------------- the limit


@pytest.fixture
def paid(home, monkeypatch):
    monkeypatch.setenv(billing.KEY_ENV, OURS)
    configure(home, route="api", api_monthly_usd=10.0)
    return home


def spent(home, now=NOW):
    return billing.status(home, now)["usd"]


def test_a_call_is_booked_at_its_worst_and_then_at_its_cost(paid):
    token = billing.reserve(paid, "reader", "sonnet", 200_000, NOW)
    # 220,000 tokens at the one-hour cache price and 60,000 of output.
    assert spent(paid) == pytest.approx(0.88 + 0.60)
    assert billing.settle(paid, token, MEASURED, NOW) == pytest.approx(0.4440738)
    assert spent(paid) == pytest.approx(0.4440738)
    assert billing.settle(paid, token, MEASURED, NOW) is None  # once only
    assert spent(paid) == pytest.approx(0.4440738)
    # Claude Code's own figure wins when it is higher.
    billing.settle(paid, billing.reserve(paid, "checker", "sonnet", 1, NOW), MEASURED, NOW, reported_usd=1.0)
    assert spent(paid) == pytest.approx(1.4440738)


def test_a_call_without_usage_keeps_its_booking(paid):
    token = billing.reserve(paid, "reader", "sonnet", 200_000, NOW)
    assert billing.settle(paid, token, None, NOW) is None
    assert billing.settle(paid, token, {"input_tokens": 5}, NOW) is None  # no output count
    assert spent(paid) == pytest.approx(1.48)


def test_the_plan_login_is_recorded_and_never_limited(home):
    configure(home, api_monthly_usd=0)
    token = billing.reserve(home, "reader", "some-other-model", 10**9, NOW)
    assert billing.settle(home, token, MEASURED, NOW, reported_usd=0.25) == 0.25
    row = json.loads(billing._path(home).read_text())["2026-12"]
    assert row["subscription"]["usd"] == 0.25 and row["subscription"]["output"] == 5942
    assert spent(home) == 0


def test_the_limit_stops_the_calls_until_the_month_turns(paid):
    configure(paid, route="api", api_monthly_usd=0.4)
    billing.settle(paid, billing.Token("2026-12", "x", "api", "sonnet"), MEASURED, NOW)
    assert spent(paid) == 0  # a call that was never booked is not counted
    configure(paid, route="api", api_monthly_usd=2.0)
    for _ in range(3):
        billing.settle(paid, billing.reserve(paid, "reader", "sonnet", 1, NOW), MEASURED, NOW)
    assert spent(paid) == pytest.approx(1.332, abs=1e-3)
    with pytest.raises(CallFailed, match="nearly reached"):
        billing.reserve(paid, "reader", "sonnet", 1, NOW)
    configure(paid, route="api", api_monthly_usd=1.3)
    assert "is reached" in billing.refusal(paid, "checker", NOW)
    assert billing.status(paid, NOW)["stopped"]
    assert billing.refusal(paid, "reader", NEXT_MONTH) is None and spent(paid, NEXT_MONTH) == 0
    configure(paid, route="api", api_monthly_usd=0)
    assert "nothing may be spent" in billing.refusal(paid, "reader", NEXT_MONTH)


def test_parallel_calls_cannot_cross_the_limit_together(paid):
    """Twelve calls at once, each able to cost $1.48, against $10: six fit.
    They are also the first ever, so the record does not exist yet."""
    gate, started, refused = threading.Barrier(12), [], []

    def call():
        gate.wait()
        try:
            started.append(billing.reserve(paid, "reader", "sonnet", 200_000, NOW))
        except CallFailed as exc:
            refused.append(str(exc))

    threads = [threading.Thread(target=call) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(started) == 6 and len(refused) == 6
    assert all("nearly reached" in why for why in refused)
    assert spent(paid) == pytest.approx(6 * 1.48)


@pytest.mark.parametrize("damage", ["", "[]", '{"2026-12": {"api": {"usd": -1}, "subscription": {"usd": 0}, "open": {}}}',
                                    '{"2026-12": {"api": {"usd": Infinity}, "subscription": {"usd": 0}, "open": {}}}', None])
def test_a_record_that_cannot_be_read_stops_the_calls(paid, damage):
    billing.reserve(paid, "reader", "sonnet", 1, NOW)
    record = billing._path(paid)
    if damage is None:
        record.unlink()
    else:
        record.write_text(damage)
    assert "Cannot read" in billing.refusal(paid, "reader", NOW)
    assert billing.status(paid, NOW)["usd"] is None
    with pytest.raises(CallFailed, match="Cannot read"):
        billing.reserve(paid, "reader", "sonnet", 1, NOW)
    assert (record.read_text() if record.exists() else None) == damage


def test_a_model_without_a_price_and_bedrock_may_not_use_the_key(paid, monkeypatch):
    with pytest.raises(CallFailed, match="No price is known"):
        billing.reserve(paid, "reader", "claude-sonnet-3", 1, NOW)
    monkeypatch.setenv("SELF_LEARN_OCCASIONS_MODEL", "claude-sonnet-3")
    assert "No price is known" in billing.refusal(paid, "reader", NOW)
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    assert "Bedrock" in billing.refusal(paid, "reader", NOW)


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
def test_a_spent_key_is_an_environment_failure_that_is_never_retried(paid, session, monkeypatch, message):
    monkeypatch.setenv("FAKE_CLAUDE_RESULT_IS_ERROR", "1")
    monkeypatch.setenv("FAKE_CLAUDE_RESULT_TEXT", message)
    outcome, child = session("reader", prompt="reader_write")
    assert child is not None and not outcome.ok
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


def test_the_providers_limit_is_remembered_for_the_month(paid):
    billing.note_provider_limit(paid, NOW)
    why = billing.refusal(paid, "reader", NOW)
    assert "Anthropic refused the API key on 2026-12-24" in why and why in billing.sentence(paid, NOW)
    with pytest.raises(CallFailed, match="Anthropic refused"):
        billing.reserve(paid, "checker", "sonnet", 1, NOW)
    billing.reserve(paid, "reader", "sonnet", 1, NOW, by_hand=True)
    assert billing.refusal(paid, "reader", NEXT_MONTH) is None


def test_setting_the_limit_again_lets_the_key_be_tried_again(paid, monkeypatch, capsys):
    for marker in settings.AGENT_CALLER_MARKERS:
        monkeypatch.delenv(marker, raising=False)
    git = ["git", "-C", str(paid), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    for args in (["init", "-q"], ["add", "config.yaml"], ["commit", "-qm", "start"]):
        subprocess.run([*git, *args], check=True)
    billing.note_provider_limit(paid, NOW)
    assert cli.main(["config", "set", "occasions.route", "api"]) == 0
    assert billing.refusal(paid, "reader", NOW) is not None
    assert cli.main(["config", "set", billing.CAP_SETTING, "10"]) == 0  # the same figure counts too
    assert billing.refusal(paid, "reader", NOW) is None


# ---------------------------------------------------------------- what is shown


def doctor_row(home):
    return next(row for row in provider.preflight(home) if row.name == "reader-billing")


def test_doctor_and_the_settings_say_the_route_and_the_estimate(home, monkeypatch, capsys):
    assert doctor_row(home).verdict == "INFO"
    assert doctor_row(home).detail == "In use: the plan login. The reader is switched off."
    configure(home, route="api", reader_enabled=False)
    assert doctor_row(home).verdict == "INFO"
    configure(home, route="api", reader_enabled=True)
    missing = doctor_row(home)
    assert missing.verdict == "WARN"
    assert "Key present: no." in missing.detail and billing.KEY_ENV in missing.detail

    monkeypatch.setenv(billing.KEY_ENV, OURS)
    now = datetime.now(timezone.utc)
    billing.settle(home, billing.reserve(home, "reader", "sonnet", 1, now), MEASURED, now)
    line = "In use: the API key. Key present: yes. Spent this month: about $0.44 of $200.00."
    assert (doctor_row(home).verdict, doctor_row(home).detail) == ("PASS", line)
    assert line in next(r.detail for r in settings.preflight(home) if r.name == "occasions.route")
    rows = {row["name"]: row["now"] for row in cli.config_rows(home)}
    assert rows.pop("occasions.route") == line and not any(rows.values())
    for command in (["doctor", "invocation"], ["doctor", "settings"], ["config", "get", "--json"]):
        cli.main(command)
    said = capsys.readouterr()
    assert line in said.out and OURS not in said.out + said.err


def test_the_running_host_is_asked_whether_it_has_the_key(home, monkeypatch):
    """`doctor` runs in a person's shell, which has no key; the host does."""
    configure(home, route="api", reader_enabled=True)
    folder = billing._path(home).parent.parent
    monkeypatch.setattr(serve.procs, "pid_alive", lambda _pid: True)
    monkeypatch.setattr(billing, "_held", OURS)
    serve.write_heartbeat(folder, pid=os.getpid() + 1, next_job=None)
    monkeypatch.setattr(billing, "_held", None)
    assert billing.status(home, NOW)["key_present"] and doctor_row(home).verdict == "PASS"
    assert OURS not in serve.heartbeat_path(folder).read_text()
    serve.write_heartbeat(folder, pid=os.getpid() + 1, next_job=None)
    monkeypatch.setenv(billing.KEY_ENV, OURS)  # in this shell only: the reader would not have it
    assert not billing.status(home, NOW)["key_present"] and doctor_row(home).verdict == "WARN"


def test_nothing_on_disk_holds_the_key(paid, session, tmp_path):
    outcome, child = session("reader")
    token = billing.reserve(paid, "reader", "sonnet", 1, NOW)
    billing.settle(paid, token, MEASURED, NOW)
    files = [p for root in (paid, tmp_path / "cache") for p in root.rglob("*") if p.is_file()]
    assert child["ANTHROPIC_API_KEY"] == OURS and billing._path(paid) in files
    assert not [p for p in files if OURS.encode() in p.read_bytes()]
    assert billing._path(paid).stat().st_mode & 0o077 == 0
