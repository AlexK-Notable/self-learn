"""Parity plan 6I: the model-backed commands on native Windows, end to end
(the ``sdk`` capability switched on, S-192).

Every command runs through the unmodified ``cli.main`` (in this process) or
the installed ``self-learn.exe`` (in a child), on a scratch ledger, with no
capability patched except where a test names the rollback profile. The
model is always a stand-in: the Agent SDK client the backend constructs (``invocation_sdk.backend.ClaudeSDKClient``) is replaced
by the fake SDK client (``sdksession/fake.py``), which plays the model's part
(it writes the stage files a session would write, or answers text). Nothing
here starts a real Claude Code or reaches a model.

- Both systems: the worker, the analyst route, the steward (dry run and
  real), the overseer (dry run and real), ``summarise``, ``ask``, the miner
  (``run``, ``status``, ``tasks``, ``backfill-tasks --dry-run`` with a fake
  tracker), the doctor (bare, ``invocation``, ``miner``, ``premises``),
  ``premises check`` and ``--selftest`` give the same outcome on Linux and
  on Windows; the human-run Windows acceptance script refuses without its
  flag and its dry plan starts nothing.
- Windows only: the commands whose capabilities are still off are refused
  before anything is written; ``--selftest``'s hooks row and the doctor's
  host rows say what is not available rather than fail; ``doctor
  invocation`` names the installed ``claude.exe`` and runs its
  ``--version`` (a copy of the SDK's bundled program); in the rollback
  profile (``background`` switched off for that one test, in its children),
  a full ``teach`` then ``worker run`` on a fresh ledger, with both
  auto-kicks switched on, starts no detached process and writes no spawn
  marker; ``ask`` and
  ``summarise`` started and stopped the way the web UI does (the stop
  request, then the hard stop) leave no child behind; a ``worker run``
  killed abruptly leaves no ``claude.exe`` stand-in alive and the next run's
  orphan sweep clears its record; Ctrl+C and a console close on a
  foreground run leave no child behind (with uncontained controls that show
  the grandchild would otherwise survive).

The stand-in for Claude Code is the lifecycle tests' (a copy of the
interpreter named ``claude.exe``), here spawning a grandchild off the console.
"""

from __future__ import annotations

import asyncio
import dataclasses
import io
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
from claude_agent_sdk import AssistantMessage, ClaudeSDKClient, ResultMessage, TextBlock
from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

from self_learn import analyst, attention, brief_file, cli, prompt_platform, prompts_windows, settings, worker
from self_learn.invocation.contract import Containment
from self_learn.invocation_sdk import backend
from self_learn.invocation_sdk import charter as charter_mod
from self_learn.sdksession.fake import FakeSdkClient
from support import days_ago, git, make_env
from test_windows_sdk_lifecycle import reaper  # noqa: F401 - the shared cleanup fixture

windows = pytest.mark.skipif(os.name != "nt", reason="native Windows sdk integration")

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "scripts" / "liveness-acceptance-windows"
BILLING_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK",
                "CLAUDE_CODE_USE_VERTEX")
TRIGGER = "About to edit .storage while HA is running."
INSTRUCTION = "Stop the container first."
REPORT_DATE = "2026-10-25"
TARGET = f"overseer-report:{REPORT_DATE}"
PLAIN_ANSWER = "A plain answer from the stand-in model."
#: The longest command line Windows starts a program with, its end included.
WINDOWS_COMMAND_MAX = 32_767

#: The worker's canned proposal (`test_worker.PROPOSAL_YAML_TEMPLATE`, copied:
#: a behaviour lesson for skill `s` with TRIGGER as its evidence).
PROPOSAL = """destination: skill-md
alternates: [reference]
rationale: "stand-in proposal"
already_canon: false
model: claude-sonnet-5
analyzed_at: "2026-07-15T00:00:00Z"
card:
  headline: "A test headline."
  impact: "Next time Claude does X it will Y."
  discuss: "Nothing contentious."
gates:
  g0:
    reject: {{answer: "no"}}
    defer: {{answer: "no"}}
    canon: {{answer: "no"}}
  t1:
    attempted: false
    field_shaped:
      answer: "no"
      evidence: "About to edit .storage while HA is running."
    separable: {{answer: null}}
    cost_bearing: {{answer: null}}
  t2:
    answer: "no"
    evidence: "About to edit .storage while HA is running."
    match_path: null
  t3:
    answer: "yes"
    owner: "s"
    scan_terms: null
    roster_sha: "{roster_sha}"
  t3a:
    depth_behind_rule: {{answer: "no", evidence: null}}
    fs: {{verdict: "SILENT", evidence: "About to edit .storage while HA is running."}}
  tn: {{answer: "no", terms: [], members: [], proposed_name: null}}
  t4: null
  e1: {{sightings: 1, post_demand_recurrence: false}}
  outcome: SKILL
flags: []
recommendation: route
"""

OVERSEER_REPORT_HEADINGS = ("Examined", "Decided in the user's stead", "Hooks", "User model",
                            "Catalogue health", "Questions for you", "Refused / could not do")


# --------------------------------------------------------------------------
# The stand-in model: what a session's model would write or say, decided by
# the prompt the command sent.
# --------------------------------------------------------------------------


def _yaml_dump(path: Path, data) -> None:
    from ruamel.yaml import YAML

    buf = io.StringIO()
    YAML().dump(data, buf)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(buf.getvalue(), encoding="utf-8")


def _proposal(home: Path) -> str:
    return PROPOSAL.format(roster_sha=worker.skill_roster(home).sha)


def answer(prompt: str, cwd: str | None) -> str:
    """The model's part for one session: writes what the session is asked to
    write and returns the text it would answer."""
    from self_learn.mining import contract

    home = Path(os.environ["SELF_LEARN_HOME"])
    if prompt.startswith("Choose the routing destination"):
        return "```yaml\n" + _proposal(home) + "```\n"
    if "You are the self-learn routing analyst worker" in prompt:
        match = re.search(r"write one proposal file at\s+(.+?)[\\/]lrn-<id>\.yaml", prompt)
        stage = Path(match.group(1))
        stage.mkdir(parents=True, exist_ok=True)
        for rid in sorted(set(re.findall(r"lrn-[0-9a-f]{8}", prompt))):
            (stage / f"{rid}.yaml").write_text(_proposal(home), encoding="utf-8")
        return "done"
    match = re.search(r"^stage directory \(the only place you may write\): (.+)$", prompt, re.M)
    if match:  # the steward: reject every briefed lesson
        stage = Path(match.group(1).strip())
        for rid in re.findall(r"^### brief: (lrn-[0-9a-f]{8})$", prompt, re.M):
            _yaml_dump(stage / "cases" / f"{rid}.yaml", {
                "kind": "resolution", "trigger": "nightly", "outcome": "reject", "records": [rid],
                "scope": "skill:s", "question": "should this pending lesson become standing guidance?",
                "evidence": [{"ref": "transcript:fake#L1", "quote": "status: pending"}],
                "decision": {"verb": "reject", "because": "the evidence does not support a standing rule",
                             "confidence": "settled"},
                "dependencies": {"statements": [], "user_model": [], "conditions": [], "capabilities": []},
            })
            _yaml_dump(stage / "sheets" / f"{rid}.yaml",
                       {"version": 1, "case": "$CASE_ID", "items": [{"id": rid, "verb": "reject"}]})
        return "done"
    if "You are in phase A now." in prompt:
        _yaml_dump(Path(cwd) / "selection.yaml", {"cases": [], "why_these": "none", "why_stopped": "empty"})
        _yaml_dump(Path(cwd) / "initial-views.yaml", {"cases": []})
        return "done"
    if "You are in phase B now." in prompt:
        lines = ["# model draft"]
        for heading in OVERSEER_REPORT_HEADINGS:
            lines.extend([f"## {heading}", "- none"])
        (Path(cwd) / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        for name, data in (("sheet.yaml", {"version": 1, "items": []}), ("findings.yaml", {"findings": []}),
                           ("questions.yaml", {"questions": []}), ("user-model-delta.yaml", {"updates": []})):
            _yaml_dump(Path(cwd) / name, data)
        return "done"
    if "skill-candidates.yaml" in prompt and cwd is not None:  # the overseer's phase S
        _yaml_dump(Path(cwd) / "skill-candidates.yaml", {"candidates": []})
        return "done"
    if "self-learn unfinished-work check." in prompt:
        return json.dumps({"decisions": []})
    if contract.MODEL_CONTRACT in prompt or prompt.startswith("You are the self-learn transcript miner."):
        return json.dumps({"contract": contract.MODEL_CONTRACT, "lessons": [], "sightings": [],
                           "rule_checks": [], "tasks": []})
    return PLAIN_ANSWER


def _messages(text: str) -> list:
    return [AssistantMessage(content=[TextBlock(text=text)], model="stand-in"),
            ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
                          num_turns=1, session_id="w10-sdk-session", result=text)]


class Actor(FakeSdkClient):
    """The fake SDK client playing the model. It is not the SDK's own class,
    so the backend never contains it: this process is never put in a job
    (the containment tests below run in children)."""

    calls: list[str] = []
    commands: list[list[str]] = []

    def __init__(self, options):
        super().__init__(pid=None)
        # The command the real client would start, which nothing here does.
        real = SubprocessCLITransport(prompt="", options=dataclasses.replace(options, cli_path="claude.exe"))
        Actor.commands.append(real._build_command())  # noqa: SLF001
        cwd = getattr(options, "cwd", None)
        self._cwd = None if cwd is None else str(cwd)

    async def query(self, prompt: str) -> None:
        await super().query(prompt)
        Actor.calls.append(prompt.splitlines()[0] if prompt else "")
        self._messages = _messages(answer(prompt, self._cwd))


# --------------------------------------------------------------------------
# In-process: each command through cli.main
# --------------------------------------------------------------------------


@pytest.fixture()
def ledger(tmp_path, monkeypatch):
    """A scratch ledger and host, the person's own shell, the stand-in model,
    and both runners switched on in the scratch config.yaml."""
    for marker in settings.AGENT_CALLER_MARKERS:
        monkeypatch.delenv(marker, raising=False)
    for var in (*BILLING_VARS, "SELF_LEARN_PROVIDER", "SELF_LEARN_ASK_MODEL", "SELF_LEARN_SUMMARY_MODEL",
                "SELF_LEARN_SDK_CLI_PATH", "CLAUDE_CODE_SESSION_ID", "SELF_LEARN_ANALYST_MODEL",
                "SELF_LEARN_ANALYST_TIMEOUT"):
        monkeypatch.delenv(var, raising=False)
    env = make_env(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.ledger))
    monkeypatch.setenv("SELF_LEARN_ACTOR", "w10-sdk-e2e")
    monkeypatch.setenv("SELF_LEARN_EMBED_PROVIDER", "none")
    monkeypatch.chdir(env.host)
    monkeypatch.setattr(backend, "ClaudeSDKClient", Actor)
    monkeypatch.setattr(Actor, "calls", [])
    monkeypatch.setattr(Actor, "commands", [])
    # What Windows does, on both systems.
    monkeypatch.setattr(backend, "DOCTRINE_ARG_MAX", brief_file.ARG_MAX)
    if os.name != "nt":
        # The inbox reader asks systemd about the host once on Linux; not here.
        monkeypatch.setattr(attention, "_systemctl_active", lambda unit: True)
    _seed(env.ledger)
    yield env
    # Every session the test started, by whichever command.
    sizes = [len(subprocess.list2cmdline(command)) for command in Actor.commands]
    assert max(sizes, default=0) < WINDOWS_COMMAND_MAX, sizes


def _seed(home: Path) -> None:
    (home / "config.yaml").write_text(
        "worker:\n  enabled: true\nsteward:\n  enabled: true\noverseer:\n  enabled: true\n  max_model_calls: 10\n", encoding="utf-8")
    report = home / "overseer" / f"{REPORT_DATE}-report.md"
    report.parent.mkdir(exist_ok=True)
    report.write_text("# Overseer report\n\n## Examined\n- nothing\n", encoding="utf-8")
    git(home, "add", "--", "config.yaml", f"overseer/{REPORT_DATE}-report.md")
    git(home, "commit", "-q", "-m", "scratch config and a weekly report")


def run(capsys, *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def last_json(out: str) -> dict:
    return json.loads(out.strip().splitlines()[-1])


def teach_behaviour(capsys, *extra: str) -> str:
    code, out, err = run(capsys, "teach", "--skill", "s", "--type", "behavior", "--kind", "anti-pattern",
                         "--trigger", TRIGGER, "--instruction", INSTRUCTION, "--no-push", "--json", *extra)
    assert code == 0, err
    return last_json(out)["id"]


def head(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def test_worker_then_steward_decide_a_lesson(ledger, capsys):
    rid = teach_behaviour(capsys)
    code, out, err = run(capsys, "worker", "run", "--json")
    result = last_json(out)
    assert (code, result["outcome"], result["proposed"]) == (0, "ok", 1), (out, err)
    assert len(Actor.calls) == 1
    assert (ledger.ledger / "skills" / "s" / "proposals" / f"{rid}.yaml").is_file()

    before = head(ledger.ledger)
    code, out, err = run(capsys, "steward", "run", "--dry-run", "--json")
    result = last_json(out)
    assert (code, result["outcome"]) == (0, "dry-run"), (out, err)
    assert result["calls"] >= 1 and head(ledger.ledger) == before

    code, out, err = run(capsys, "steward", "run", "--json")
    result = last_json(out)
    assert (code, result["outcome"], result["decided"]) == (0, "applied", [rid]), (out, err)
    code, out, err = run(capsys, "show", rid, "--json")
    assert json.loads(out)["status"] == "rejected", out


def test_teach_route_places_a_lesson_through_the_analyst(ledger, capsys):
    rid = teach_behaviour(capsys, "--route")
    assert len(Actor.calls) == 1 and Actor.calls[0].startswith("Choose the routing destination")
    assert f"*({rid})*" in ledger.skill_md.read_text(encoding="utf-8")
    code, out, _ = run(capsys, "show", rid, "--json")
    assert json.loads(out)["status"] == "routed", out
    # The whole routing doctrine reaches Claude Code, in a file: it is twice
    # as long as a Windows command line may be.
    command, = Actor.commands
    doctrine = analyst.doctrine_path().read_text(encoding="utf-8")
    if prompt_platform.windows():
        doctrine = prompts_windows.routing_doctrine(doctrine)
    assert Path(command[command.index("--append-system-prompt-file") + 1]).read_bytes() == doctrine.encode()
    assert len(doctrine) > WINDOWS_COMMAND_MAX and "--append-system-prompt" not in command


def test_overseer_dry_run_then_a_full_run(ledger, capsys):
    before = head(ledger.ledger)
    code, out, err = run(capsys, "overseer", "run", "--dry-run", "--json")
    result = last_json(out)
    assert result["model_calls"] >= 1 and code == result["code"] == 0, (out, err)
    assert head(ledger.ledger) == before
    Actor.calls.clear()
    code, out, err = run(capsys, "overseer", "run", "--json")
    result = last_json(out)
    assert (code, result["status"]) == (0, "applied"), (out, err)
    assert len(Actor.calls) >= 2  # phase A and phase B at least
    record = ledger.ledger / "cases" / "runs" / f"{result['run']}.json"
    run_record = json.loads(record.read_text(encoding="utf-8"))
    assert (run_record["actor"], run_record["status"]) == ("overseer", "complete"), run_record


def _hold_item(home: Path) -> str:
    """A `hold.credentials` inbox item (the steward held on a login failure)."""
    at = days_ago(1)
    journal = attention.cache_dir(home) / "steward" / "journal.jsonl"
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text(json.dumps({"ts": at, "status": "held-environment",
                                   "cause": "Failed to authenticate: OAuth session expired"}) + "\n",
                       encoding="utf-8")
    return attention.item_id("hold.credentials", f"credentials@{at}")


def test_summarise_and_ask_answer(ledger, capsys, tmp_path):
    code, out, err = run(capsys, "summarise", TARGET, "--json")
    assert code == 0, err
    assert PLAIN_ANSWER in out, out
    item = _hold_item(ledger.ledger)
    message = tmp_path / "question.txt"
    message.write_text("Why does this need me?", encoding="utf-8")
    code, out, err = run(capsys, "ask", item, "--message-file", str(message), "--json")
    final = last_json(out)
    assert (code, final["ev"], final["text"].strip()) == (0, "done", PLAIN_ANSWER), (out, err)
    assert len(Actor.calls) == 2


class _Tracker:
    """The znote tracker, faked: nothing here reaches the real daemon."""

    def projects(self):
        return []

    def items(self, project, include_closed=True, limit=150):
        return []

    def search_notes(self, query, project=None, limit=5):
        return "Searched notes\n\n## Notes (0)\n"

    def create_idea(self, *, project, title, why, quote=None):
        raise AssertionError("a dry run filed an idea")


def _transcript_row(kind: str, text: str, sid: str, cwd: Path, n: int) -> str:
    row = {"type": kind, "sessionId": sid, "cwd": str(cwd), "uuid": f"{sid[:-2]}{n:02d}",
           "timestamp": days_ago(0), "message": {"role": kind, "content": [{"type": "text", "text": text}]}}
    if kind == "user":
        row.update(entrypoint="cli", promptSource="typed", origin={"kind": "human"})
    return json.dumps(row)


def _mine_log() -> str:
    from self_learn import miner

    path = miner.miner_dir() / "miner.log"
    return path.read_text(encoding="utf-8")[-3000:] if path.exists() else "(no miner.log)"


def test_mine_reads_a_new_session_and_reports(ledger, capsys, tmp_path, monkeypatch):
    from self_learn.mining import tracker as tracker_mod

    monkeypatch.setattr(tracker_mod, "Tracker", lambda *a, **k: _Tracker())
    root = tmp_path / "transcripts"
    folder = root / "w10-host-repo"
    folder.mkdir(parents=True)
    monkeypatch.setenv("SELF_LEARN_TRANSCRIPTS_DIR", str(root))
    code, out, err = run(capsys, "mine", "run", "--json")
    assert (code, last_json(out)["outcome"]) == (0, "initialized"), (out, err)
    sid = "0a1b2c3d-0000-4000-8000-000000000001"
    lines = [_transcript_row("user", "please stop editing .storage while HA runs", sid, ledger.host, 1),
             _transcript_row("assistant", "Understood; I will stop the container first.", sid, ledger.host, 2)]
    (folder / f"{sid}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    code, out, err = run(capsys, "mine", "run", "--json")
    result = last_json(out)
    assert (code, result["ok"]) == (0, True) and result["outcome"] != "initialized", (out, err, _mine_log(), Actor.calls)
    assert len(Actor.calls) >= 1, ("the session was not read", out, err)
    code, out, _ = run(capsys, "mine", "status", "--json")
    assert code == 0 and len(json.loads(out)["runs"]) == 2
    code, out, _ = run(capsys, "mine", "tasks", "--json")
    assert code == 0 and json.loads(out)["enabled"] is True
    calls = len(Actor.calls)
    code, out, err = run(capsys, "mine", "backfill-tasks", "--dry-run", "--days", "1", "--json")
    result = last_json(out)
    assert (code, result["status"], result["dry_run"]) == (0, "ok", True), (out, err)
    assert result["sessions_read"] == 1 and len(Actor.calls) > calls, (out, err)


def test_read_commands_doctor_premises_selftest(ledger, capsys):
    from self_learn.primitives import capabilities

    for argv in (["doctor"], ["doctor", "invocation"]):
        code, out, err = run(capsys, *argv)
        assert code == 0 and " sdk — " in out, (argv, out, err)
        if os.name == "nt":
            # The host rows follow the table: with `supervisor` on, the host
            # row asks Task Scheduler (no task is registered for a scratch
            # ledger); the web UI service needs `desktop`.
            if capabilities.AVAILABLE["supervisor"]:
                assert "doctor: SKIP serve — no host task is registered for this ledger" in out, out
            else:
                assert "doctor: SKIP serve — not installed: the background host is not available" in out, out
            if not capabilities.AVAILABLE["desktop"]:
                assert "doctor: SKIP ui — not installed: the web UI service is not available" in out, out
            else:  # no desktop task is registered for a scratch ledger
                assert "doctor: SKIP ui — no web UI or tray task is registered for this ledger" in out, out
            assert re.search(r"doctor: INFO jobs — (a program started|this process is in a job)", out), out
    code, out, err = run(capsys, "doctor", "miner")
    assert code == 0 and "waiting-answers" in out, err
    code, out, err = run(capsys, "doctor", "premises")
    assert code == 0 and "premises" in out, err
    code, out, err = run(capsys, "premises", "check", "--json")
    assert code == 0 and json.loads(out) == [], err
    code, out, err = run(capsys, "--selftest")
    rows = [line for line in out.splitlines() if line.startswith("selftest: ")]
    assert any(line.startswith("selftest: PASS invocation") for line in rows), out
    assert not any(line.startswith("selftest: FAIL") for line in rows), out
    hooks_row = next(line for line in rows if " hooks — " in line)
    if os.name == "nt" and not capabilities.AVAILABLE["hooks"]:
        assert hooks_row.startswith("selftest: UNMEASURED hooks — not available on this machine"), hooks_row
        assert code == cli.EXIT_UNMEASURED, out
    else:
        assert "not available on this machine" not in hooks_row, hooks_row
        assert code in (0, cli.EXIT_UNMEASURED), out
    assert Actor.calls == []  # none of these is a model call


@windows
def test_windows_commands_whose_capabilities_stay_off_are_refused(ledger, capsys, tmp_path, monkeypatch):
    """`attention check-login` is a model call made for the inbox: it needs
    desktop too. The host's own commands need background or supervisor:
    whichever of these the table still has off is refused (with every
    capability on, S-197: the desktop's rollback profile)."""
    from self_learn.primitives import capabilities

    assert capabilities.AVAILABLE["sdk"] is True
    before = head(ledger.ledger)
    entries = sorted(tmp_path.rglob("*"))
    off = {c for c, on in capabilities.AVAILABLE.items() if not on}
    if not off:
        monkeypatch.setitem(capabilities.AVAILABLE, "desktop", False)
        off = {"desktop"}
    forms = (((["attention", "check-login"], "attention"), {"sdk", "desktop"}),
             ((["worker", "kick"], "worker"), {"ledger", "background"}),
             ((["serve"], "serve"), {"background", "supervisor"}),
             ((["attention", "run", "att-000000000000"], "attention"), {"background", "desktop"}))
    refused = [form for form, needs in forms if needs & off]
    assert refused, "positive control: the desktop forms are still off"
    for argv, verb in refused:
        assert run(capsys, *argv) == (1, "", f"self-learn {verb}: unavailable in Windows capture mode\n"), argv
    assert Actor.calls == [] and head(ledger.ledger) == before
    assert sorted(tmp_path.rglob("*")) == entries


@windows
def test_windows_doctor_invocation_names_the_installed_claude_exe(ledger, capsys, tmp_path, monkeypatch):
    """With an installed `claude.exe` on PATH (a copy of the SDK's bundled
    program, which answers `--version` without a login) the doctor names it,
    says where it came from, and reports its version."""
    import claude_agent_sdk

    from self_learn import provider

    bundled = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude.exe"
    assert bundled.is_file()
    folder = tmp_path / "installed"
    folder.mkdir()
    installed = folder / "claude.exe"
    try:
        os.link(bundled, installed)
    except OSError:
        shutil.copy2(bundled, installed)
    monkeypatch.setenv("PATH", str(folder) + os.pathsep + os.environ.get("PATH", ""))
    # The SDK's own resolver is the suite's tripwire (tests/conftest.py); its
    # answer outside a test is its bundled copy, first.
    monkeypatch.setattr(provider, "_resolve_sdk_cli_path", lambda: (str(bundled), "bundled"))
    version = provider._bundled_cli_version(claude_agent_sdk)
    code, out, err = run(capsys, "doctor", "invocation")
    # The bundled copy is older than a registered model floor, so the sdk
    # row may FAIL on the floor (S-69): that is the doctor doing its job.
    assert code in (0, 1), err
    sdk_line = next(line for line in out.splitlines() if " sdk — " in line)
    assert f"cli={installed} chosen by installed (PATH)" in sdk_line, sdk_line
    assert f"operative-cli={version}" in sdk_line, sdk_line
    assert Actor.calls == []


# --------------------------------------------------------------------------
# The human-run acceptance script: only its refusal and its dry plan
# --------------------------------------------------------------------------


def _script(tmp_path, *args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("SELF_LEARN_OVERRIDE_")}
    env.update(SELF_LEARN_HOME=str(tmp_path / "not-a-ledger"), TMP=str(tmp_path), TEMP=str(tmp_path),
               TMPDIR=str(tmp_path), PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, str(SCRIPT), *args], env=env, capture_output=True, text=True,
                          encoding="utf-8", timeout=120)


def test_acceptance_script_refuses_without_its_flag(tmp_path):
    before = sorted(tmp_path.rglob("*"))
    result = _script(tmp_path)
    assert result.returncode == 2, result.stderr
    assert "REFUSED — nothing has run" in result.stderr, result.stderr
    assert "--i-understand-this-calls-the-real-model" in result.stderr
    assert "What it will do, in order:" in result.stdout
    assert sorted(tmp_path.rglob("*")) == before
    # Its scratch rules refuse a folder it did not create, before anything runs.
    taken = tmp_path / "taken-folder"
    taken.mkdir()
    (taken / "x").write_text("x", encoding="utf-8")
    result = _script(tmp_path, "--dry-run", "--scratch", str(taken))
    assert result.returncode == 2 and "is not empty" in result.stderr, result.stderr


def test_acceptance_script_dry_plan_starts_nothing(tmp_path):
    scratch = tmp_path / "sl-acceptance-1"
    result = _script(tmp_path, "--dry-run", "--scratch", str(scratch))
    assert result.returncode == 0, result.stderr
    assert "DRY RUN — nothing has run, nothing was created." in result.stdout
    assert f"scratch ledger would be: {scratch / 'ledger'}" in result.stdout
    assert "STEP 0 (informational, no model call)" in result.stdout and "rule:" in result.stdout
    assert "STEP 1/" not in result.stdout and not scratch.exists()


# --------------------------------------------------------------------------
# Windows, in children: the installed self-learn.exe with the stand-in model
# --------------------------------------------------------------------------

#: Loaded by every interpreter started with the test's PYTHONPATH: the
#: self-learn child imports this module and installs the stand-in model
#: (and, when asked, the process observer).
SITECUSTOMIZE = """
import os, sys
if os.environ.get("W10_TESTS"):
    sys.path.insert(0, os.environ["W10_TESTS"])
    import test_windows_sdk_e2e as kit
    kit.child_setup()
"""

#: The stand-in for Claude Code: spawn a grandchild off the console
#: (CREATE_NO_WINDOW, so no console event of its own ends it), publish
#: "<own pid> <grandchild pid>", then sleep.
STANDIN = r"""
import os, subprocess, sys, time
ready, base = sys.argv[1], sys.argv[2]
grandchild = subprocess.Popen([base, "-c", "import time; time.sleep(300)"], creationflags=0x08000000)
with open(ready + ".tmp", "w") as fh:
    fh.write(f"{os.getpid()} {grandchild.pid}")
os.replace(ready + ".tmp", ready)
time.sleep(300)
"""

#: Creation flags no process started by these commands may carry while the
#: background capability is off.
_DETACHING = {"DETACHED_PROCESS": 0x8, "CREATE_NEW_CONSOLE": 0x10, "CREATE_NEW_PROCESS_GROUP": 0x200,
              "CREATE_BREAKAWAY_FROM_JOB": 0x01000000}


class HangingClient(FakeSdkClient, ClaudeSDKClient):
    """The fake SDK client, registered as the SDK's own class (so the backend
    contains it like a real session): `connect()` spawns the stand-in
    `claude.exe` the way the SDK spawns Claude Code, `receive_response()`
    publishes the pids and hangs until the session is stopped."""

    def __init__(self, options):
        FakeSdkClient.__init__(self, pid=0)
        self._pids: list[int] = []

    async def connect(self):
        await FakeSdkClient.connect(self)
        ready = Path(os.environ["W10_READY"])
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH" and not k.startswith("W10_")}
        env["PYTHONHOME"] = sys.base_prefix
        base = getattr(sys, "_base_executable", sys.executable)
        pids = Path(str(ready) + ".pids")
        child = subprocess.Popen([os.environ["SELF_LEARN_SDK_CLI_PATH"], "-u", "-c", STANDIN, str(pids), base],
                                 env=env)
        self._transport._process.pid = child.pid
        deadline = time.monotonic() + 30
        while not pids.exists() and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        self._pids = [int(p) for p in pids.read_text().split()]
        await asyncio.sleep(0.3)  # the handshake: the containment watcher runs meanwhile

    async def receive_response(self):
        from self_learn.sdksession import _containment_windows as cw

        ready = Path(os.environ["W10_READY"])
        report = {"pids": self._pids, "self": os.getpid(), "contained": self._pids[0] in cw.CONTAINED}
        Path(str(ready) + ".tmp").write_text(json.dumps(report), encoding="utf-8")
        os.replace(str(ready) + ".tmp", ready)
        await asyncio.sleep(600)
        for message in self._messages:
            yield message


def _observe(kind: str, program, flags) -> None:
    name = Path(os.fsdecode(program) if isinstance(program, bytes) else str(program)).name.lower()
    with open(os.environ["W10_OBSERVED"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"kind": kind, "program": name, "flags": int(flags or 0)}) + "\n")


def _install_observer() -> None:
    """Record every process this interpreter creates, with its creation flags
    (both CreateProcess routes), and every other way to start a program."""
    import _winapi

    import win32api
    import win32process

    original_winapi = _winapi.CreateProcess

    def winapi_create(executable, command_line, *args):
        _observe("subprocess", executable or win32api.CommandLineToArgv(command_line)[0],
                 args[3] if len(args) > 3 else 0)
        return original_winapi(executable, command_line, *args)

    _winapi.CreateProcess = winapi_create
    original_win32 = win32process.CreateProcess

    def win32_create(program, command_line, *args):
        _observe("win32process", program or win32api.CommandLineToArgv(command_line)[0],
                 args[3] if len(args) > 3 else 0)
        return original_win32(program, command_line, *args)

    win32process.CreateProcess = win32_create

    def audit(event, args):
        if event in ("os.startfile", "os.system", "os.spawn", "os.exec", "os.posix_spawn"):
            _observe(event, args[0] if args else "?", 0)

    sys.addaudithook(audit)


def child_setup() -> None:
    """In a self-learn child: the stand-in model, the observer when asked,
    and, for the controls, no containment at all."""
    if os.environ.get("W10_OBSERVED"):
        _install_observer()
    from claude_agent_sdk._internal.transport import subprocess_cli

    def _no_real_claude(*args, **kwargs):
        raise RuntimeError("a real Claude Code transport was started in a test child")

    # No real Claude Code, whatever the stand-in model does (the suite's own
    # tripwire, tests/conftest.py, does not load in children).
    subprocess_cli.SubprocessCLITransport._find_cli = _no_real_claude
    subprocess_cli.SubprocessCLITransport.connect = _no_real_claude
    from self_learn.invocation_sdk import backend as child_backend

    child_backend.ClaudeSDKClient = HangingClient if os.environ.get("W10_MODE") == "hang" else Actor
    if os.environ.get("W10_BACKGROUND_OFF"):
        # The rollback profile: `background` switched off in the table.
        from self_learn.primitives import capabilities

        capabilities.AVAILABLE["background"] = False
    if os.environ.get("W10_UNCONTAINED"):
        from self_learn.sdksession import _containment_windows as cw

        cw._CONTAINMENT.clear()
    if os.environ.get("W10_NO_JOBS"):
        # Containment is registered (the sidecar records identities) but no
        # job is made: a crash leaves the children running, as before S-180.
        from self_learn.primitives import procs

        procs.contain_self = lambda: True
        procs.contain_child = lambda pid, expect=None: None


@pytest.fixture()
def child_env(tmp_path, monkeypatch):
    """A scratch ledger, profile and cache for self-learn children (this
    process sees the same ones, so the paths it reads are theirs), and the
    stand-in `claude.exe` as the program sessions are handed."""
    from test_windows_capture import scratch_env
    from test_windows_sdk_lifecycle import _claude_exe

    sandbox = make_env(tmp_path)
    env = scratch_env(tmp_path)
    for marker in settings.AGENT_CALLER_MARKERS:
        env.pop(marker, None)
    for var in (*BILLING_VARS, "SELF_LEARN_PROVIDER", "CLAUDE_CODE_SESSION_ID", "SELF_LEARN_ANALYST_MODEL",
                "SELF_LEARN_ANALYST_TIMEOUT"):
        env.pop(var, None)
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(SITECUSTOMIZE, encoding="utf-8")
    env.update(SELF_LEARN_HOME=str(sandbox.ledger), PYTHONPATH=str(site), W10_TESTS=str(HERE),
               SELF_LEARN_SDK_CLI_PATH=str(_claude_exe(tmp_path / "bin")), SELF_LEARN_ACTOR="w10-sdk-e2e",
               SELF_LEARN_EMBED_PROVIDER="none", SELF_LEARN_TRANSCRIPTS_DIR=str(tmp_path / "no-transcripts"),
               W10_READY=str(tmp_path / "ready.json"), PYTHONUTF8="1",
               XDG_RUNTIME_DIR=str(tmp_path / "runtime"))  # this test's own stop-request folder
    for key, value in env.items():
        if os.environ.get(key) != value and key != "PYTHONPATH" and not key.startswith("W10_"):
            monkeypatch.setenv(key, value)
    _seed(sandbox.ledger)
    return sandbox, env


def _cli() -> str:
    return str(Path(sys.executable).with_name("self-learn.exe"))


def _sl(env, cwd, *argv) -> subprocess.CompletedProcess:
    return subprocess.run([_cli(), *argv], env=env, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180)


def _sl_teach(env, cwd) -> subprocess.CompletedProcess:
    result = _sl(env, cwd, "teach", "--skill", "s", "--type", "behavior", "--kind", "anti-pattern",
                 "--trigger", TRIGGER, "--instruction", INSTRUCTION, "--no-push", "--json")
    assert result.returncode == 0, result.stderr
    return result


def _cache(env) -> Path:
    found = sorted((Path(env["XDG_CACHE_HOME"]) / "self-learn").glob("home-*"))
    assert len(found) == 1, found
    return found[0]


def _sidecars(env) -> list[Path]:
    root = Path(env["XDG_CACHE_HOME"]) / "self-learn"
    return sorted(root.rglob("*.sdk-child*.pid")) if root.exists() else []


def _wait_ready(env, proc, seconds=90.0) -> dict:
    ready = Path(env["W10_READY"])
    deadline = time.monotonic() + seconds
    while not ready.exists():
        assert proc.poll() is None, f"the parent exited {proc.returncode} before the session started"
        assert time.monotonic() < deadline, "the session never started"
        time.sleep(0.05)
    return json.loads(ready.read_text(encoding="utf-8"))


def _watch(cleanups, pids):
    from test_windows_sdk_lifecycle import _Watch

    watch = _Watch(pids)
    cleanups.append(watch.kill)
    return watch


def _kill_later(cleanups, proc):
    from test_windows_sdk_lifecycle import _kill_tree

    def cleanup():
        if proc.poll() is None:
            _kill_tree(proc.pid)
            proc.kill()
        proc.wait(timeout=30)

    cleanups.append(cleanup)


@windows
def test_windows_teach_then_worker_run_starts_no_detached_process(child_env):
    """The rollback profile (``background`` switched off in the table, the
    switch that undoes the background switch-on): on a fresh ledger (never
    mined), both auto-kicks switched on, `teach` (which kicks the worker,
    and whose watchdog would start a catch-up mine) and `worker run` (whose
    end would open a follow-on window) start no process other than git and
    nothing detached, and write no spawn marker; teach says plainly that the
    analysis waits for `worker run`. With ``background`` on, the same
    commands are `test_windows_background_e2e.py`'s."""
    sandbox, env = child_env
    observed = Path(env["W10_READY"]).with_name("observed.jsonl")
    env.update(W10_OBSERVED=str(observed), SELF_LEARN_WORKER_AUTOKICK="1", SELF_LEARN_MINER_AUTOKICK="1",
               W10_BACKGROUND_OFF="1")
    # Positive control: the observer sees a detached start and its flags.
    probe = subprocess.run([sys.executable, "-c", "import subprocess, sys; subprocess.Popen([sys.executable, "
                            "'-c', 'pass'], creationflags=0x8).wait()"], env=env, timeout=60)
    assert probe.returncode == 0
    control = [json.loads(line) for line in observed.read_text(encoding="utf-8").splitlines()]
    assert any(row["flags"] & _DETACHING["DETACHED_PROCESS"] for row in control), control
    observed.unlink()

    rid = last_json(_sl_teach(env, sandbox.host).stdout)["id"]
    teach = _sl_teach(env, sandbox.host)
    assert "background analysis is not available on Windows yet" in teach.stderr, teach.stderr
    assert "`self-learn worker run`" in teach.stderr
    work = _sl(env, sandbox.host, "worker", "run", "--json")
    result = last_json(work.stdout)
    assert (work.returncode, result["outcome"], result["proposed"]) == (0, "ok", 2), work.stderr
    rows = [json.loads(line) for line in observed.read_text(encoding="utf-8").splitlines()]
    assert rows, "the observer saw nothing (git runs in every command)"
    strays = [row for row in rows if row["program"] not in ("git.exe", "git")
              or any(row["flags"] & bit for bit in _DETACHING.values())]
    assert strays == [], strays
    cache = _cache(env)
    for marker in ("worker.window", "worker.spawn.lock", "miner/miner.spawn.lock", "miner/miner.last-attempt"):
        assert not (cache / marker).exists(), marker
    assert (sandbox.ledger / "skills" / "s" / "proposals" / f"{rid}.yaml").is_file()


#: The web UI's stop, in a process of its own (``async_owned_child`` puts
#: its caller in a job): start the verb as an owned child, wait for its
#: session, then ``ask.request_stop`` for an ask, the soft stop (a
#: ``stop_request``, or none for ``hard``) up to the grace, the hard stop, and
#: ``terminate_owned``, as ``ui/ask_runner.py``'s ``stop`` and
#: ``ui/runner.py``'s ``stop_windows`` do.
UI_HELPER = textwrap.dedent(r"""
    import asyncio, json, os, sys, time
    from pathlib import Path
    from self_learn import ask, stop_request
    from self_learn.primitives import procs

    argv, env = json.loads(sys.argv[1]), json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    out, mode, item = Path(sys.argv[3]), sys.argv[4], sys.argv[5]
    ready = Path(env["W10_READY"])

    async def main():
        proc = await procs.async_owned_child(*argv, env=env, stdin=asyncio.subprocess.PIPE,
                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        proc.stdin.write(b"Why does this need me?")
        await proc.stdin.drain()
        proc.stdin.close()
        stdout = asyncio.ensure_future(proc.stdout.read())
        stderr = asyncio.ensure_future(proc.stderr.read())
        deadline = time.monotonic() + 90
        while not ready.exists() and proc.returncode is None and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        if item != "-":
            ask.request_stop(Path(env["SELF_LEARN_HOME"]), item)
        soft = stop_request.request_stop if mode == "soft" else None
        grace = 20.0 if mode == "soft" else 3.0
        hard = False
        if proc.returncode is None and procs.stop_owned(proc, hard=False, soft_request=soft):
            try:
                await asyncio.wait_for(proc.wait(), grace)
            except asyncio.TimeoutError:
                hard = True
                procs.stop_owned(proc, hard=True)
                try:
                    await asyncio.wait_for(proc.wait(), grace)
                except asyncio.TimeoutError:
                    pass
        await procs.terminate_owned(proc, kill_grace=grace)
        report = {"rc": proc.returncode, "hard": hard, "stdout": (await stdout).decode("utf-8", "replace"),
                  "stderr": (await stderr).decode("utf-8", "replace")}
        out.write_text(json.dumps(report), encoding="utf-8")

    asyncio.run(main())
""")


@windows
@pytest.mark.parametrize("mode", ["soft", "hard"])
@pytest.mark.parametrize("verb", ["ask", "summarise"])
def test_windows_ui_stop_leaves_no_child(child_env, reaper, tmp_path, verb, mode):
    """Started and stopped the way the web UI does. Soft: the verb honours
    the stop request, ends its session (the stand-in and its grandchild with
    it) and exits as interrupted, leaving no record and no stop file. Hard:
    no request is made (as for the login check), and the hard stop ends the
    job with everything in it."""
    from self_learn import stop_request

    sandbox, env = child_env
    env["W10_MODE"] = "hang"
    if verb == "ask":
        item = _hold_item(sandbox.ledger)
        argv = [_cli(), "ask", item, "--message-file", "-", "--stream"]
    else:
        item = "-"
        argv = [_cli(), "summarise", TARGET, "--stream"]
    env_file = tmp_path / "child-env.json"
    env_file.write_text(json.dumps(env), encoding="utf-8")
    helper_env = {k: v for k, v in env.items() if k != "PYTHONPATH" and not k.startswith("W10_")}
    out = tmp_path / "ui-stop.json"
    helper = subprocess.Popen([sys.executable, "-c", UI_HELPER, json.dumps(argv), str(env_file), str(out),
                               mode, item], env=helper_env, cwd=sandbox.host)
    _kill_later(reaper, helper)
    session = _wait_ready(env, helper)
    watch = _watch(reaper, session["pids"])
    assert session["contained"], "the stand-in was not put in its session's job"
    assert helper.wait(timeout=120) == 0
    result = json.loads(out.read_text(encoding="utf-8"))
    watch.wait_dead(15)
    if mode == "soft":
        assert (result["rc"], result["hard"]) == (7, False), result
        events = [json.loads(line) for line in result["stdout"].splitlines() if line.startswith("{")]
        assert events and events[-1].get("code") == "interrupted", result["stdout"]
        assert _sidecars(env) == [], "a cleanly stopped session left its record"
    else:
        assert result["hard"] is True and result["rc"] not in (0, 7), result
    folder = stop_request.stop_dir()
    left = [p.name for p in folder.iterdir() if p.is_file()] if folder.exists() else []
    if mode == "hard":
        # A hard stop runs no teardown: the verb's own watch marker stays,
        # naming a process that has exited, and the next watcher drops it.
        assert all(name.endswith(".watch") and name.startswith(f"{session['self']}-") for name in left), left
        env.pop("W10_MODE")
        follow = _sl(env, sandbox.host, "summarise", TARGET, "--again", "--json")
        assert follow.returncode == 0, follow.stderr
        left = [p.name for p in folder.iterdir() if p.is_file()]
    assert left == []


@windows
@pytest.mark.parametrize("jobs", [True, False], ids=["contained", "leaked"])
def test_windows_killed_worker_run_leaves_no_claude_and_the_next_sweep_clears_it(child_env, reaper, jobs):
    """`worker run` killed abruptly mid-call. Contained: its jobs end the
    stand-in and its grandchild with it, and the next run's sweep finds no
    live process and clears the record. Leaked (the control: no job was made,
    so no identity was recorded either): both survive the kill, and the next
    run's sweep, which never acts on a bare PID, leaves them alone and clears
    the record."""
    from self_learn.invocation_sdk import lifecycle
    from test_windows_sdk_lifecycle import _terminate_pid

    sandbox, env = child_env
    rid = last_json(_sl_teach(env, sandbox.host).stdout)["id"]
    hanging = {**env, "W10_MODE": "hang"}
    if not jobs:
        hanging["W10_NO_JOBS"] = "1"
    proc = subprocess.Popen([_cli(), "worker", "run", "--json"], env=hanging, cwd=sandbox.host,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _kill_later(reaper, proc)
    session = _wait_ready(hanging, proc)
    watch = _watch(reaper, session["pids"])
    assert session["contained"] is jobs and all(watch.alive())
    (sidecar,) = _sidecars(env)
    record = json.loads(sidecar.read_text(encoding="utf-8"))
    assert (record["pid"], record["owner"]["pid"]) == (session["pids"][0], session["self"]), record
    assert (record["identity"] is not None) is jobs, record
    surface = sidecar.name.split(".")[0]
    _terminate_pid(session["self"])  # self-learn dies abruptly, mid-call
    proc.wait(timeout=60)
    if jobs:
        watch.wait_dead(15)
    else:
        time.sleep(1.0)
        assert watch.alive() == [True, True], "control: without jobs the tree outlives self-learn"
    assert sidecar.exists(), "an abrupt death runs no teardown: the record is the next run's to sweep"

    again = _sl(env, sandbox.host, "worker", "run", "--json")
    result = last_json(again.stdout)
    assert (again.returncode, result["outcome"], result["proposed"]) == (0, "ok", 1), again.stderr
    assert not sidecar.exists()
    log = (_cache(env) / "worker.log").read_text(encoding="utf-8")
    messages = lifecycle.CLI_SHUTDOWN_MESSAGES
    if jobs:
        assert messages.orphan_no_live_process(surface, session["pids"][0]) in log, log[-2000:]
    else:
        assert messages.orphan_killed(surface, session["pids"][0]) not in log, log[-2000:]
        assert watch.alive() == [True, True], "the sweep killed a process it could not identify"
    assert (sandbox.ledger / "skills" / "s" / "proposals" / f"{rid}.yaml").is_file()


#: Attach to the run's console and send it Ctrl+C, or close its window
#: (WM_CLOSE: the console sends CTRL_CLOSE_EVENT to everything on it). The
#: helper ignores Ctrl+C itself and leaves the console before the close lands.
CONSOLE_HELPER = textwrap.dedent(r"""
    import ctypes, sys
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    pid, event = int(sys.argv[1]), sys.argv[2]
    kernel32.FreeConsole()
    if not kernel32.AttachConsole(pid):
        sys.exit(f"AttachConsole failed: {ctypes.get_last_error()}")
    kernel32.SetConsoleCtrlHandler(None, True)
    if event == "ctrl-c":
        if not kernel32.GenerateConsoleCtrlEvent(0, 0):
            sys.exit(f"GenerateConsoleCtrlEvent failed: {ctypes.get_last_error()}")
    else:
        kernel32.GetConsoleWindow.restype = ctypes.c_void_p
        hwnd = kernel32.GetConsoleWindow()
        if not hwnd:
            sys.exit("no console window")
        if not user32.PostMessageW(ctypes.c_void_p(hwnd), 0x0010, 0, 0):
            sys.exit(f"PostMessageW failed: {ctypes.get_last_error()}")
    kernel32.FreeConsole()
""")


@windows
@pytest.mark.parametrize("event,contained", [("ctrl-c", True), ("close", True), ("ctrl-c", False),
                                             ("close", False)],
                         ids=["ctrl-c", "close", "ctrl-c-uncontained-control", "close-uncontained-control"])
def test_windows_console_interrupt_of_a_foreground_run_leaves_no_child(child_env, reaper, event, contained):
    """A `worker run` in a console of its own, mid-call: Ctrl+C or closing
    the console window. The grandchild is off the console, so only the jobs
    can end it: contained, nothing survives; uncontained (the control), the
    grandchild does."""
    from test_windows_sdk_lifecycle import _Watch

    sandbox, env = child_env
    _sl_teach(env, sandbox.host)
    hanging = {**env, "W10_MODE": "hang"}
    if not contained:
        hanging["W10_UNCONTAINED"] = "1"
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0  # SW_HIDE
    proc = subprocess.Popen([_cli(), "worker", "run"], env=hanging, cwd=sandbox.host,
                            creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=startup)
    _kill_later(reaper, proc)
    session = _wait_ready(hanging, proc)
    watch = _watch(reaper, session["pids"])
    assert session["contained"] is contained and all(watch.alive())
    owner = _Watch([session["self"]])
    reaper.append(owner.kill)
    helper = subprocess.run([sys.executable, "-c", CONSOLE_HELPER, str(proc.pid), event],
                            creationflags=subprocess.DETACHED_PROCESS, capture_output=True, text=True, timeout=60)
    # A console close also ends every process still attached when it lands,
    # the helper included (STATUS_CONTROL_C_EXIT).
    assert helper.returncode in ((0, 0xC000013A) if event == "close" else (0,)), helper.stderr
    owner.wait_dead(30)
    proc.wait(timeout=60)
    if contained:
        watch.wait_dead(15)
    else:
        time.sleep(1.0)
        assert watch.alive()[1], "control: without containment the grandchild outlives the console event"


# ------------------------------------------------------------------ S-202
# The write scope with real paths. The fake SDK never calls the charter, so
# until a real Claude Code ran on Windows 11 nothing showed that every
# agent's write was refused there ("write scope does not include ...").


def _charter(tool: str, tool_input: dict, **scope) -> bool:
    from claude_agent_sdk import PermissionResultAllow

    containment = Containment(
        allowed_tools="Read,Glob,Grep,Write,Edit", disallowed_tools="Bash", strict_mcp=True,
        default_mode="default", write_globs=scope.get("globs", ()), write_exact=scope.get("exact", ()),
        read_roots=scope.get("read_roots", ()),
    )
    callback = charter_mod.build_can_use_tool(containment, cwd=scope.get("cwd"))
    return isinstance(asyncio.run(callback(tool, tool_input, object())), PermissionResultAllow)


def test_the_write_scope_takes_a_real_path_inside_it(tmp_path):
    """Both systems: a stage folder's own files are writable through the
    scope a caller builds from a native path, files beside it are not.
    Mutation: match the native string against the '/'-built pattern (the
    code before S-202) -> on Windows the first assertion fails."""
    stage = tmp_path / "runs" / "stage"
    stage.mkdir(parents=True)
    scope = {"globs": (f"{stage}/**",), "exact": (str(tmp_path / "runs" / "note.md"),)}
    assert _charter("Write", {"file_path": str(stage / "cases" / "one.yaml")}, **scope)
    assert _charter("Edit", {"file_path": str(stage / "sheet.yaml")}, **scope)
    assert _charter("Write", {"file_path": str(tmp_path / "runs" / "note.md")}, **scope)
    assert not _charter("Write", {"file_path": str(stage)}, **scope)  # the folder itself is not a file in it
    assert not _charter("Write", {"file_path": str(tmp_path / "runs" / "stage2" / "x.yaml")}, **scope)
    assert not _charter("Write", {"file_path": str(tmp_path / "runs" / "other.md")}, **scope)
    assert not _charter("Write", {"file_path": str(stage / ".." / "escape.yaml")}, **scope)


@windows
def test_windows_the_write_scope_takes_every_spelling_of_a_path(tmp_path):
    """Windows: the spellings a real model sent (backslashes, forward
    slashes, a lower-case drive letter, upper-case folders) all reach the
    same file; a path outside stays refused in each spelling."""
    stage = tmp_path / "runs" / "stage"
    stage.mkdir(parents=True)
    native = str(stage / "cases" / "one.yaml")
    outside = str(tmp_path / "runs" / "stage2" / "one.yaml")
    for built in (f"{stage}/**", f"{stage}\\**", str(stage).replace("\\", "/") + "/**"):
        scope = {"globs": (built,)}
        for spell in (native, native.replace("\\", "/"), native[0].lower() + native[1:], native.upper()):
            assert _charter("Write", {"file_path": spell}, **scope), (built, spell)
        for spell in (outside, outside.replace("\\", "/"), outside[0].lower() + outside[1:]):
            assert not _charter("Write", {"file_path": spell}, **scope), (built, spell)


@windows
def test_windows_a_glob_rooted_at_a_drive_is_fenced(tmp_path):
    """Windows: an absolute Glob pattern starts with a drive, not '/', and
    is judged against the read roots like any other."""
    root = tmp_path / "workspace"
    root.mkdir()
    scope = {"read_roots": (str(root),), "cwd": str(root)}
    assert _charter("Glob", {"pattern": "**/*"}, **scope)
    assert _charter("Glob", {"pattern": f"{root}\\**\\*.md"}, **scope)
    assert not _charter("Glob", {"pattern": f"{tmp_path}\\other\\**"}, **scope)
    assert not _charter("Glob", {"pattern": str(tmp_path).replace("\\", "/") + "/other/**"}, **scope)
