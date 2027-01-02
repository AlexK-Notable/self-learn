"""Account reads on a synthetic ledger, including what changes on disk."""

# ruff: noqa: F401,F811
import json
import time
import os
import pytest
from test_accounts_route import private, home, config, ask_one, Sessions, said, failed, wire, BUSY, OPEN, rows, OK
from test_accounts_trials import folder, capture, web, trial, trial_id, set_open, entry, NOTE
from self_learn import cli, settings, provider, usage, serve
from self_learn.accounts import keys, payer, money, rests
from self_learn.usage import db


def snapshot(root):
    return {p.relative_to(root): (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()}


def test_doctor_changes_only_saved_answer_even_when_unclear(home, monkeypatch, capsys):
    capture(home, monkeypatch)
    called = []

    def probe(*args):
        called.append(1)
        raise TimeoutError

    monkeypatch.setattr(payer, "auth_status", probe)
    before = snapshot(home.parent)
    assert cli.main(["doctor", "accounts"]) == 0
    text = capsys.readouterr().out
    assert "WARN" in text and "TimeoutError" in text and called == [1]
    assert "Every short job would use: the plan login" in text
    assert not any(step in text for step in usage.context.ONE_TURN)
    after = snapshot(home.parent)
    assert {p for p in set(before) | set(after) if before.get(p) != after.get(p)} == {
        payer.path(home).relative_to(home.parent)
    }
    assert all(r.name != "reader-billing" for r in provider.preflight(home))


@pytest.mark.parametrize(
    "name,value",
    [
        ("accounts.order", "plan,plan"),
        ("accounts.opened", "bogus"),
        ("accounts.gemini_paid_project", 1),
        ("accounts.other_sign_in", "x"),
        ("accounts.openai_monthly_usd", -2),
        ("occasions.route", "none"),
    ],
)
def test_doctor_bad_settings(home, name, value, capsys):
    section, key = name.split(".")
    (home / "config.yaml").write_text(json.dumps({section: {key: value}}))
    assert cli.main(["doctor", "accounts"]) == 0
    assert any(name in line and "WARN" in line for line in capsys.readouterr().out.splitlines())


def test_host_only_key_checks_saved_payer_age(home, monkeypatch, capsys):
    monkeypatch.setattr(serve, "host_is_alive", lambda _: True)
    monkeypatch.setattr(
        serve, "read_heartbeat", lambda _: dict(pid=os.getpid() + 1, keys={keys.ANTHROPIC: True, keys.GEMINI: True})
    )
    assert cli.main(["doctor", "accounts"]) == 0
    text = capsys.readouterr().out
    assert "WARN anthropic-key" in text and "WARN gemini" in text
    assert "where the host key is set" not in text and "the Anthropic key" in text
    clock = 10_000_000
    monkeypatch.setattr(payer, "_now", lambda: clock)
    monkeypatch.setattr(
        payer,
        "auth_status",
        lambda cli, env, *_: (
            dict(authMethod="api_key", apiProvider="firstParty", apiKeySource="ANTHROPIC_API_KEY")
            if env.get(keys.EXPORTED)
            else dict(authMethod="claude.ai", apiProvider="firstParty")
        ),
    )
    payer.check(home, "fake", {keys.EXPORTED: "example"}, "anthropic-key", force=True)
    clock += 67
    assert cli.main(["doctor", "accounts"]) == 0
    text = capsys.readouterr().out
    assert "saved answer" in text and "67 seconds" in text
    for hours in (5, 20):
        clock = 10_000_000 + hours * 3600
        assert cli.main(["doctor", "accounts"]) == 0
        text = capsys.readouterr().out
        assert "WARN anthropic-key" not in text
        assert f"the Anthropic key (last confirmed {hours} hours ago), then the plan login" in text
    monkeypatch.setattr(payer, "auth_status", lambda *_: dict(authMethod="claude.ai", apiProvider="firstParty"))
    payer.check(home, "fake", {keys.EXPORTED: "example"}, "anthropic-key", force=True)
    assert cli.main(["doctor", "accounts"]) == 0
    text = capsys.readouterr().out
    assert "WARN anthropic-key" in text and "the Anthropic key (unconfirmed), then the plan login" in text


def test_usage_counts_requests_when_sent_on_not_retries_or_skips(home, monkeypatch, wire, capsys):
    wire[0].extend([BUSY, BUSY])
    Sessions(home, monkeypatch, said(), said())
    assert ask_one(home).sends == 3 and ask_one(home).sends == 1
    assert cli.main(["usage", "status", "--json"]) == 0
    accounts = json.loads(capsys.readouterr().out)["accounts"]
    assert accounts["openai"]["went_on"] == 1 and accounts["openai"]["answered"] == 0
    assert accounts["plan"]["answered"] == 2 and accounts["plan"]["went_on"] == 0
    assert accounts["openai"]["usd"] > 0 and accounts["openai"]["limit"] == 90
    assert accounts["gemini"]["went_on"] == 0
    assert cli.main(["usage", "status"]) == 0
    text = capsys.readouterr().out
    assert "at API prices" in text and "went on" in text and "plan" in text


def test_opened_in_order_and_kept_receipt(home, monkeypatch, web, capsys):
    capture(home, monkeypatch)
    web[0].append(OK)
    assert trial() == 0
    assert set_open(entry(trial_id(home)), *NOTE) == 0
    web[0].append((400, {}, {}))
    from self_learn.accounts.errors import CallFailed

    Sessions(home, monkeypatch, said())
    ask_one(home)
    rests.leave(home, "gemini", "quota", time.time() + 43200)
    capsys.readouterr()
    assert cli.main(["doctor", "accounts"]) == 0
    text = capsys.readouterr().out
    assert "quota" in text and "until" in text and "kept" in text and OPEN in text and "record" in text
    assert not any(step in text for step in usage.context.ONE_TURN)
    assert "Every short job" not in text
    groups = [line for line in text.splitlines() if "would use:" in line]
    assert len(groups) == 2
    reader = next(line for line in groups if usage.STEPS["occasions.read"].words in line)
    assert "the OpenAI key, then the plan login" in reader
    other = next(line for line in groups if line != reader)
    assert "the plan login" in other and "OpenAI" not in other
    for step in usage.context.ONE_TURN - {"occasions.read"}:
        assert usage.STEPS[step].words in other and usage.STEPS[step].words not in reader
    assert usage.STEPS["occasions.read"].words not in other


def test_missing_key_warns_if_paid_this_month_or_only_option(home, monkeypatch, capsys):
    config(home, "anthropic-key")
    assert cli.main(["doctor", "accounts"]) == 0
    assert "WARN anthropic-key" in capsys.readouterr().out
    config(home, "anthropic-key,plan")
    monkeypatch.setenv(keys.ANTHROPIC, "trial-example")
    Sessions(home, monkeypatch, said())
    assert ask_one(home).account == "anthropic-key"
    monkeypatch.delenv(keys.ANTHROPIC)
    assert cli.main(["doctor", "accounts"]) == 0
    text = capsys.readouterr().out
    assert "WARN anthropic-key" in text and "next account" in text
    assert "Every short job would use: the plan login" in text


def test_unpriced_plan_work_does_not_look_free(home, monkeypatch, capsys):
    capture(home, monkeypatch)
    assert rows(home, "payer FROM calls") == [("plan",)]
    assert cli.main(["usage", "status"]) == 0
    line = next(s for s in capsys.readouterr().out.splitlines() if s.startswith("plan —"))
    assert "1 call without a full estimate" in line and "$0.00" not in line
    assert "at API prices" in line and "No charge or limit" in line


def test_doctor_one_line_for_all_jobs_in_order(home, monkeypatch, capsys):
    config(home, "plan,anthropic-key")
    monkeypatch.setenv(keys.ANTHROPIC, "trial-example")
    assert cli.main(["doctor", "accounts"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 6
    assert lines[-2] == "doctor: OK share-out — No night has been recorded yet."
    assert lines[-1] == "doctor: OK Every short job would use: the plan login, then the Anthropic key"
    assert not any(step in line for step in usage.context.ONE_TURN for line in lines)


def test_doctor_warns_separately_for_each_job_with_no_account(home, monkeypatch, capsys):
    monkeypatch.setenv(keys.ANTHROPIC, "trial-example")
    (home / "config.yaml").write_text("accounts:\n  order: anthropic-key\noccasions:\n  route: subscription\n")
    assert cli.main(["doctor", "accounts"]) == 0
    text = capsys.readouterr().out
    assert "Every short job" not in text and not any(step in text for step in usage.context.ONE_TURN)
    warnings = [line for line in text.splitlines() if "WARN" in line and "No account" in line]
    closed = {step for step in usage.context.ONE_TURN if step.startswith("occasions.")}
    assert len(warnings) == len(closed)
    assert all(sum(usage.STEPS[step].words in line for line in warnings) == 1 for step in closed)
    assert all(sum(usage.STEPS[step].words in line for step in closed) == 1 for line in warnings)
    (group,) = [line for line in text.splitlines() if "would use:" in line]
    assert "the Anthropic key" in group
    assert all((usage.STEPS[step].words in group) == (step not in closed) for step in usage.context.ONE_TURN)


def test_doctor_rechecks_trial_when_proof_and_setting_agree(home, monkeypatch, web, capsys):
    capture(home, monkeypatch)
    web[0].append(OK)
    assert trial() == 0
    run = trial_id(home)
    assert set_open(entry(run), *NOTE) == 0
    capsys.readouterr()
    assert cli.main(["doctor", "accounts"]) == 0
    assert "WARN openai" not in capsys.readouterr().out
    for path in (folder(home) / "approved.json", home / "config.yaml"):
        path.write_text(path.read_text().replace(run, "a" * 32))
    assert cli.main(["doctor", "accounts"]) == 0
    text = capsys.readouterr().out
    assert "WARN openai" in text and "no matching answer" in text and "a" * 32 in text
