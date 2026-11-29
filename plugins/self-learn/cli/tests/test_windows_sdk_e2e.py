"""PROBE (temporary): what each sdk command does through cli.main with the fake SDK."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

from self_learn import attention, cli, settings
from self_learn.invocation_sdk import backend
from self_learn.sdksession.fake import FakeSdkClient
from support import days_ago, git, make_env


class ScriptedClient(FakeSdkClient):
    seen: list = []

    def __init__(self, options):
        text = "```yaml\ndestination: none\n```\n"
        super().__init__(pid=None, messages=[
            AssistantMessage(content=[TextBlock(text=text)], model="m"),
            ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
                          num_turns=1, session_id="probe-session", result=text),
        ])
        ScriptedClient.seen.append(getattr(options, "cwd", None))


def test_probe_inventory(tmp_path, monkeypatch, capsys):
    for marker in settings.AGENT_CALLER_MARKERS:
        monkeypatch.delenv(marker, raising=False)
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK",
                "CLAUDE_CODE_USE_VERTEX", "SELF_LEARN_ANALYST_MODEL", "SELF_LEARN_ANALYST_TIMEOUT"):
        monkeypatch.delenv(var, raising=False)
    env = make_env(tmp_path)
    home = env.ledger
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    monkeypatch.chdir(env.host)
    monkeypatch.setattr(backend, "ClaudeSDKClient", ScriptedClient)
    (home / "overseer").mkdir(exist_ok=True)
    (home / "overseer" / "2026-10-25-report.md").write_text("# Overseer report\n\n## Examined\n- nothing\n",
                                                           encoding="utf-8")
    git(home, "add", "--", "overseer/2026-10-25-report.md")
    git(home, "commit", "-q", "-m", "a weekly report")
    at = days_ago(1)
    journal = attention.cache_dir(home) / "steward" / "journal.jsonl"
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text(json.dumps({"ts": at, "status": "held-environment",
                                   "cause": "Failed to authenticate: OAuth session expired"}) + "\n",
                       encoding="utf-8")
    item = attention.item_id("hold.credentials", f"credentials@{at}")
    msg = tmp_path / "msg.txt"
    msg.write_text("Why does this need me?", encoding="utf-8")
    commands = [
        ["teach", "--project", "--no-push", "--json", "--fact", "Probe fact one"],
        ["teach", "--project", "--no-push", "--json", "--route", "--fact", "Probe fact routed"],
        ["worker", "run", "--json"],
        ["summarise", "overseer-report:2026-10-25", "--json"],
        ["ask", item, "--message-file", str(msg), "--json"],
        ["steward", "run", "--dry-run", "--json"],
        ["steward", "run", "--json"],
        ["overseer", "run", "--dry-run", "--json"],
        ["overseer", "run", "--json"],
        ["mine", "run", "--json"],
        ["mine", "status", "--json"],
        ["mine", "tasks", "--json"],
        ["mine", "backfill-tasks", "--dry-run", "--days", "1", "--json"],
        ["doctor"], ["doctor", "invocation"], ["doctor", "miner"], ["doctor", "premises"],
        ["premises", "check", "--json"], ["--selftest"], ["attention", "check-login"],
    ]
    report = []
    for argv in commands:
        ScriptedClient.seen = []
        try:
            rc = cli.main(argv)
        except BaseException as exc:  # noqa: BLE001
            rc = f"raised {type(exc).__name__}: {exc}"
        out, err = capsys.readouterr()
        report.append({"argv": argv, "rc": rc, "sdk_calls": len(ScriptedClient.seen),
                       "out": out[-1500:], "err": err[-1500:]})
    with capsys.disabled():
        print("\n===PROBE===")
        for row in report:
            print(json.dumps(row, ensure_ascii=False))
        print("===END===")
