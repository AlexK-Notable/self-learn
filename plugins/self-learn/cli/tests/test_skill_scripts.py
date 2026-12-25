"""S-160, S-261: held versions, provable reviews, activation. No real model.
What a script can do when it runs is `test_script_box.py`'s subject."""
import asyncio
import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest
import test_skill_write as sk1
from self_learn import cli, script_box, script_proof, skill_scripts as scripts, skill_writer, settings
from self_learn.invocation_sdk import backend as sdk
from self_learn.invocation.contract import Containment
from self_learn.overseer import skills
from support import git

PY = "#!/usr/bin/env python3\n"
SH = "#!/usr/bin/env bash\n"
GOOD = SH + 'wc -l "$1"\n'
#: The usage line an active script has in SKILL.md.
LINE = "- `self-learn skill script run [--read PATH]... {}/{} -- ARGS`: "


@pytest.fixture
def env(tmp_path, monkeypatch):
    env = sk1.Env(tmp_path, monkeypatch)
    result = skill_writer.write(env.home, sk1.NAME, sk1.draft(), case=None, by="human", no_push=True)
    assert result.ok, result
    return env


def line(name="count"):
    return LINE.format(sk1.NAME, name)


def installed(env, row):
    """The state an activation before S-261 left: an executable in the skill
    folder, named by the block, and a row that owns it."""
    target = env.skill_dir() / "scripts" / row["name"]
    target.parent.mkdir(exist_ok=True)
    target.write_text(scripts._held(env.home, row).read_text())
    target.chmod(0o755)
    env.skill_md().write_text(env.skill_md().read_text().replace(line(row["name"]), f"- `scripts/{row['name']}`: "))
    git(env.root, "add", "--", str(target), str(env.skill_md()))
    git(env.root, "commit", "-qm", "self-learn: activate script (before S-261)")
    records = scripts.rows(env.home)
    next(r for r in records if r["id"] == row["id"]).update(owns_target=True, target_created=True, active_mode=0o755)
    with scripts.intents.ledger_write(env.home):
        scripts._save(env.home, records, "script active before S-261")
    return target


def held(env, name="count", text=GOOD, usage="Run with a local input path to count arguments."):
    return scripts.draft(env.home, sk1.NAME, name=name, text=text, usage=usage, note="repeatable count")


OBSERVED_FABLE = "claude-fable-9-9"

def fake(monkeypatch, *, verdict="approve", init=(OBSERVED_FABLE,), assistants=(OBSERVED_FABLE,), raw=None):
    calls = []
    def run(self, spec):
        calls.append(spec)
        content = raw if raw is not None else json.dumps({"verdict": verdict, "reasons": ["inspected effects"], "changes": ["remove hazards"] if verdict == "reject" else [], "version": json.loads(spec.prompt)["version"]})
        messages = tuple([{"type": "init", "model": m, "session": "fake-session"} for m in init] + [{"type": "assistant", "model": m, "text": content, "tool_use": False} for m in assistants])
        return sdk.SdkOutcome(ok=True, rc=0, stdout=content, detail="", failure=None, session_id="fake-session", cost_usd=.12, init_models=init, assistant_models=assistants, review_messages=messages)

    monkeypatch.setattr(sdk.SdkBackend, "text_session", run)
    return calls


def test_fable_model_family():
    assert script_proof.is_fable_model("fable")
    assert script_proof.is_fable_model(OBSERVED_FABLE)
    assert script_proof.is_fable_model(OBSERVED_FABLE, observed=True)
    assert not script_proof.is_fable_model("fable", observed=True)
    for model in ("opus", "claude-opus-5-6", ""):
        assert not script_proof.is_fable_model(model)


def test_draft_permissions_version_and_storage(env):
    a = held(env)
    assert a["state"] == "drafted" and a["review"] is None and a["screen"]["ok"]
    path = scripts._held(env.home, a)
    assert path.read_text() == GOOD and path.stat().st_mode & 0o111 == 0
    assert not (env.skill_dir() / "scripts/count").exists()
    assert held(env)["id"] == a["id"]
    b = held(env, usage="A different usage.")
    assert a["version"] != b["version"]
    with pytest.raises(ValueError, match="owned or registered"):
        scripts.draft(env.home, "foreign", name="count", text=GOOD, usage="Use it.", note="reason")
    assert "script draft" in git(env.home, "log", "-1", "--format=%s").stdout


@pytest.mark.parametrize("scenario,expected", [("approve", "active"), ("reject", "drafted"), ("wrong", "drafted"), ("mixed", "drafted"), ("unproven", "drafted"), ("missing-assistant", "drafted"), ("bad-json", "drafted")])
def test_review_proof(env, monkeypatch, scenario, expected):
    options = {"verdict": "reject"} if scenario == "reject" else {}
    if scenario == "wrong": options["init"] = ("other",)
    if scenario == "mixed": options["assistants"] = (OBSERVED_FABLE, "other")
    if scenario == "unproven": options["init"] = ()
    if scenario == "missing-assistant": options["assistants"] = (None,)
    if scenario == "bad-json": options["raw"] = "yes"
    configured_model = OBSERVED_FABLE if scenario == "reject" else "fable"
    monkeypatch.setenv("SELF_LEARN_SCRIPT_REVIEW_MODEL", configured_model)
    calls = fake(monkeypatch, **options)
    row = scripts.review(env.home, held(env)["id"], note="review now")
    assert row["state"] == expected
    assert len(calls) == 1 and isinstance(calls[0], sdk.TextOnlySpec)
    assert calls[0].model == configured_model and calls[0].resume_session_id is None
    assert scripts.LIMITS in json.loads(calls[0].prompt)["user_words"]
    review = row["review"]
    assert review["version"] == row["version"] and review["screen"]["ok"]
    if scenario in {"approve", "reject"}:
        assert review["model"] == OBSERVED_FABLE and review["session"] == "fake-session" and review["cost_usd"] == .12
    else:
        assert review["verdict"] == "no review"
    with pytest.raises(ValueError, match="one review"):
        scripts.review(env.home, row["id"], note="retry")
    assert len(calls) == 1


def test_consistent_opus_response_cannot_approve(env, monkeypatch):
    model = "claude-opus-5-6"
    monkeypatch.setenv("SELF_LEARN_SCRIPT_REVIEW_MODEL", "fable")
    calls = fake(monkeypatch, init=(model,), assistants=(model,))
    row = scripts.review(env.home, held(env)["id"], note="review now")

    assert len(calls) == 1
    assert row["state"] == "drafted"
    review = scripts.get(env.home, row["id"])["review"]
    assert review["proof"] == {"init": [model], "assistant": [model]}
    assert review["verdict"] == "no review"
    assert review["model"] is None


def test_activation_and_writer(env, monkeypatch):
    fake(monkeypatch)
    row = held(env)
    before = env.head(env.root)
    result = scripts.review(env.home, row["id"], note="approve test")
    assert result["state"] == "active", result
    assert not (env.skill_dir() / "scripts").exists()  # the text stays in the ledger, not executable
    assert scripts._held(env.home, result).stat().st_mode & 0o777 == 0o600
    assert result["active_version"] == row["version"] and env.head(env.root) != before
    assert scripts.BEGIN in env.skill_md().read_text() and line() + row["usage"] in env.skill_md().read_text()
    assert git(env.root, "status", "--porcelain").stdout == ""
    rewrite = skill_writer.draft_view(skill_writer.deployed_files(env.home, sk1.NAME))
    assert scripts.BEGIN not in rewrite["SKILL.md"] and "scripts/count" not in rewrite
    rewrite["SKILL.md"] += "\nManual instructions stay complete.\n"
    written = skill_writer.write(env.home, sk1.NAME, rewrite, case=None, by="human", no_push=True)
    assert written.ok, written
    assert line() + row["usage"] in env.skill_md().read_text()
    for extra in [{"scripts/new": GOOD}, {"scripts/count": GOOD}]:
        assert not skill_writer.check(env.home, sk1.NAME, {**rewrite, **extra}).ok
    rewrite["SKILL.md"] += "\n" + scripts.BEGIN + "\n" + scripts.END
    assert not skill_writer.check(env.home, sk1.NAME, rewrite).ok


@pytest.mark.parametrize("change", ["usage", "markers"])
def test_an_edited_usage_block_takes_the_script_out_of_use(env, monkeypatch, change):
    """The usage text is part of what was approved."""
    fake(monkeypatch)
    row = scripts.review(env.home, held(env)["id"], note="test")
    old, new = (row["usage"], "user changed usage") if change == "usage" else (scripts.END, "user removed marker")
    env.skill_md().write_text(env.skill_md().read_text().replace(old, new))
    original_md, before = env.skill_md().read_bytes(), env.head(env.root)
    notice, = scripts.audit(env.home)
    result = scripts.get(env.home, row["id"])
    assert "count deactivated" in notice and result["state"] == "drafted"
    assert scripts.BEGIN not in env.skill_md().read_text() and env.head(env.root) != before
    assert Path(result["usage_quarantine"]).read_bytes() == original_md and result["usage_quarantine"] in notice
    assert scripts.audit(env.home) == []


def test_an_interrupted_activation_is_finished_by_the_next_check(env, monkeypatch):
    fake(monkeypatch)
    row = held(env)
    save = scripts._save
    class Stop(BaseException):
        pass
    def stop(home, records, subject, *args, **kwargs):
        if subject.startswith("script active "):  # SKILL.md is committed, the ledger is not
            raise Stop()
        return save(home, records, subject, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(scripts, "_save", stop)
        with pytest.raises(Stop):
            scripts.review(env.home, row["id"], note="test")
    pending = scripts.get(env.home, row["id"])
    assert (pending["state"], pending["activation_pending"]) == ("approved", True) and line() in env.skill_md().read_text()
    assert any("interrupted activation" in note for note in scripts.inspect(env.home))
    assert any("activation applied" in notice for notice in scripts.audit(env.home))
    after = scripts.get(env.home, row["id"])
    assert (after["state"], after["activation_pending"]) == ("active", False)
    assert scripts.audit(env.home) == [] and scripts.inspect(env.home) == []


@pytest.mark.parametrize("change", ["none", "edited", "link", "restored", "foreign"])
def test_a_file_installed_before_s261_is_withdrawn(env, monkeypatch, change):
    fake(monkeypatch)
    row = scripts.review(env.home, held(env)["id"], note="test")
    target = installed(env, row)
    assert any("installed copy is still at" in note for note in scripts.inspect(env.home))
    if change == "edited": target.write_text("user's changed bytes")
    if change == "link":
        target.unlink(); target.symlink_to(env.skill_md())
    env.skill_md().write_text(env.skill_md().read_text().replace("# ", "# Edited ", 1))  # a person's uncommitted prose
    notice, = scripts.audit(env.home)
    after = scripts.get(env.home, row["id"])
    moved = Path(after["quarantine"])
    assert str(moved) in notice and after["state"] == "active"  # the approval never depended on the file
    assert moved.is_symlink() if change == "link" else moved.read_text() == ("user's changed bytes" if change == "edited" else GOOD)
    if change != "link": assert moved.stat().st_mode & 0o111 == 0
    assert line() + row["usage"] in env.skill_md().read_text() and "`scripts/count`" not in env.skill_md().read_text()
    assert not target.exists() and git(env.root, "ls-files", "--", str(target)).stdout == ""
    committed = git(env.root, "show", "HEAD:" + str(env.skill_md().relative_to(env.root))).stdout
    assert line() in committed and "# Edited " not in committed and "# Edited " in env.skill_md().read_text()
    assert scripts.audit(env.home) == [] and scripts.inspect(env.home) == []
    if change in {"restored", "foreign"}:
        target.parent.mkdir(exist_ok=True)
        target.write_text(GOOD if change == "restored" else "a person's own script")
        assert len(scripts.audit(env.home)) == (change == "restored")
        assert target.exists() == (change == "foreign")
        assert scripts.audit(env.home) == []


def test_an_upgrade_withdraws_the_old_versions_installed_file(env, monkeypatch):
    fake(monkeypatch)
    target = installed(env, scripts.review(env.home, held(env)["id"], note="test"))
    newer = scripts.review(env.home, held(env, text=GOOD + "echo next\n")["id"], note="upgrade")
    assert newer["state"] == "active" and not target.exists()
    assert scripts.audit(env.home) == [] and scripts.inspect(env.home) == []


@pytest.mark.parametrize("system", ["win32", "darwin"])
def test_other_systems_refuse_to_run_review_and_activate(env, monkeypatch, capsys, system):
    from types import SimpleNamespace
    from self_learn import os_fit
    calls = fake(monkeypatch)
    active, waiting = scripts.review(env.home, held(env)["id"], note="test"), held(env, name="second")
    with monkeypatch.context() as patch:
        patch.setattr(skill_writer, "_dirty_under", lambda *_: ["held back"])
        ready = scripts.review(env.home, held(env, name="ready")["id"], note="test")
    assert (active["state"], ready["state"]) == ("active", "approved")
    spent, before = len(calls), (env.head(env.root), env.skill_md().read_text())
    monkeypatch.setattr(script_box, "sys", SimpleNamespace(platform=system))
    why = "do not run on " + {"win32": "Windows", "darwin": "macOS"}[system]
    assert cli.main(["skill", "script", "run", f"{sk1.NAME}/count"]) == 125
    assert f"not run: helper scripts {why}" in capsys.readouterr().err
    with pytest.raises(ValueError, match=why):
        scripts.review(env.home, waiting["id"], note="test")
    assert why in scripts.activate(env.home, ready["id"])["activation_error"]
    said, = scripts.review_pending(env.home, "r1", since=waiting["at"])
    assert why in said and scripts.review_pending(env.home, "r2", since="2999-01-01T00:00:00Z") == []
    assert scripts.audit(env.home) == []  # nothing is undone here: the ledger may be shared with a Linux machine
    assert scripts.get(env.home, active["id"])["state"] == "active"
    assert (env.head(env.root), env.skill_md().read_text()) == before and len(calls) == spent
    assert [(i.id, why in i.reason) for i in os_fit.inactive_here(env.home) if i.kind == os_fit.KIND_SCRIPT] == [(f"{sk1.NAME}/count", True)]
    assert why in scripts.listed(env.home)[0]["cannot_run_here"]


def test_caps_screen_and_new_versions(env, monkeypatch):
    calls = fake(monkeypatch)
    (env.home / "config.yaml").write_text("scripts:\n  reviews_per_day: 1\noverseer:\n  script_reviews_per_run: 1\n")
    a = held(env)
    scripts.review(env.home, a["id"], note="first")
    b = held(env, name="second")
    with pytest.raises(ValueError, match="cap"):
        scripts.review(env.home, b["id"], note="second")
    bad = held(env, name="bad", text=PY + "import socket\n")
    with pytest.raises(ValueError, match="screen refused"):
        scripts.review(env.home, bad["id"], note="bad")
    assert len(calls) == 1 and scripts.get(env.home, b["id"])["review"] is None
    scripts.review(env.home, b["id"], note="run first", run="r1")
    c = held(env, name="third")
    with pytest.raises(ValueError, match="cap"):
        scripts.review(env.home, c["id"], note="run second", run="r1")
    assert any("cap" in line for line in scripts.review_pending(env.home, "r1"))
    newer = held(env, text=GOOD + 'echo new\n')
    assert newer["state"] == "drafted" and scripts.get(env.home, a["id"])["state"] == "active"
    with pytest.raises(ValueError, match="superseded"):
        scripts.review(env.home, a["id"], note="old")


def test_a_draft_the_screen_refused_is_said_once_in_plain_words_not_every_run(env, monkeypatch):
    """Health check 2026-12-07 (A2): three weekly reports in a row carried
    the same refused draft under "Decided in the user's stead" as
    "review held; ValueError: screen refused: ...". A refused, unchanged
    draft is now said once (the first run whose window holds its drafting),
    as a sentence, among the held lines, and left alone after that."""
    calls = fake(monkeypatch)
    bad = held(env, name="fetcher", text=PY + "import socket\n")
    assert bad["screen"]["ok"] is False  # positive control: the screen refused it
    drafted_at = bad["at"]

    held_now: list[str] = []
    outcomes = scripts.review_pending(env.home, "r1", since=drafted_at, held=held_now)
    assert outcomes == [] and len(held_now) == 1, (outcomes, held_now)
    line = held_now[0]
    assert line.startswith(f"script {sk1.NAME}/fetcher: not sent for review: the safety screen refused")
    assert "ValueError" not in line and "the Python module socket cannot work" in line

    # The next run's window starts after the draft: nothing is said again.
    held_later: list[str] = []
    assert scripts.review_pending(env.home, "r2", since="2999-01-01T00:00:00Z", held=held_later) == []
    assert held_later == []
    assert calls == [] and scripts.get(env.home, bad["id"])["review"] is None

    # A changed version is a new draft, screened (and here reviewed) afresh.
    good = held(env, name="fetcher")
    outcomes = scripts.review_pending(env.home, "r3", since="2999-01-01T00:00:00Z", held=[])
    assert len(calls) == 1 and any(line.startswith(f"script {sk1.NAME}/fetcher: active") for line in outcomes), outcomes
    assert scripts.get(env.home, good["id"])["state"] == "active"


def test_an_active_script_the_screen_now_refuses_is_withdrawn_and_reported(env, monkeypatch):
    """S-259: a stricter screen reaches scripts approved before it. The daily
    check takes one out of use, and the weekly report says so once, with why."""
    fake(monkeypatch)
    row = scripts.review(env.home, held(env)["id"], note="test")
    assert row["state"] == "active" and line() in env.skill_md().read_text()
    assert scripts.review_pending(env.home, "r1") == []  # nothing to say while it is in use
    from self_learn import script_screen
    stricter = script_screen.Screen("python", ("bounded: a new rule",))
    monkeypatch.setattr(script_screen, "screen", lambda _text: stricter)
    monkeypatch.setattr(scripts, "screen", lambda _text: stricter)
    assert any("bounded: a new rule" in notice for notice in scripts.audit(env.home))
    after = scripts.get(env.home, row["id"])
    assert after["state"] == "drafted" and after["screen"]["rules"] == ["bounded: a new rule"]
    assert line() not in env.skill_md().read_text()
    said, = scripts.review_pending(env.home, "r2", since=after["deactivated_at"])
    assert said.startswith(f"script {sk1.NAME}/count: taken out of use") and "bounded: a new rule" in said and "ValueError" not in said
    assert scripts.review_pending(env.home, "r3", since="2999-01-01T00:00:00Z") == []


def test_a_machine_without_bubblewrap_is_a_warning_only_when_a_helper_is_in_use(env, monkeypatch):
    """The selftest's row is what a real contained run answered; doctor's
    starts nothing."""
    from self_learn import os_fit, selfcheck
    fake(monkeypatch)
    def run(*_args, **_kwargs):
        raise AssertionError("doctor started a script")
    with monkeypatch.context() as patch:
        patch.setattr(script_box, "_BWRAP", (__file__,))  # present, and not executable
        patch.setattr(script_box.os, "access", lambda *_: True)
        patch.setattr(script_box, "run", run)
        assert os_fit.helper_scripts_row(env.home)[0] == "PASS"
    monkeypatch.setattr(script_box, "_BWRAP", ())
    assert os_fit.helper_scripts_row(env.home)[0] == "INFO"
    verdict, detail = selfcheck._check_scripts(env.home)
    assert verdict is selfcheck.Verdict.PASS and "bubblewrap is not installed" in detail
    scripts.review(env.home, held(env)["id"], note="test")
    verdict, detail = selfcheck._check_scripts(env.home)
    assert verdict is selfcheck.Verdict.WARN and detail.startswith("1 active helper script(s) refuse to run here: bubblewrap")
    assert os_fit.helper_scripts_row(env.home)[0] == "WARN"


def test_a_review_refusal_is_a_sentence_not_an_exception_repr(env, monkeypatch):
    """A2's wording half: a lifecycle refusal (here the per-run cap) is said
    as its own sentence, without the exception's class name."""
    fake(monkeypatch)
    (env.home / "config.yaml").write_text("overseer:\n  script_reviews_per_run: 1\n")
    held(env)
    held(env, name="second")
    lines = scripts.review_pending(env.home, "r1")
    assert any(": active" in line for line in lines), lines  # positive control
    capped = [line for line in lines if "cap" in line]
    assert capped == [f"script {sk1.NAME}/second: not reviewed this run: script review cap reached; version stays drafted"]


def test_a_changed_held_text_is_not_reviewed(env, monkeypatch):
    calls = fake(monkeypatch)
    row = held(env)
    scripts._held(env.home, row).write_text(GOOD + "echo 1\n")
    with pytest.raises(ValueError, match="changed"):
        scripts.review(env.home, row["id"], note="changed")
    assert calls == []


def test_cli_lifecycle(env, monkeypatch, capsys):
    fake(monkeypatch)
    source = env.tmp / "count"; source.write_text(GOOD)
    assert cli.main(["skill", "script", "draft", sk1.NAME, "--file", str(source), "--name", "count", "--usage", "Count arguments.", "--note", "test"]) == 0
    row = json.loads(capsys.readouterr().out)
    for args in [["list"], ["show", row["id"]], ["review", row["id"], "--note", "test"]]:
        assert cli.main(["skill", "script", *args]) == 0
        assert row["id"] in capsys.readouterr().out
    assert cli.main(["skill", "script", "deactivate", row["id"], "--note", "safe"]) == 0
    assert "deactivated" in capsys.readouterr().out
    assert scripts.get(env.home, row["id"])["state"] == "drafted"


def test_overseer_extract_and_hold(env, monkeypatch):
    files = {**sk1.draft(), "scripts/count": GOOD, "scripts/count.usage.md": "Count arguments."}
    prose, extracted = skills.extract_scripts(files)
    assert prose == sk1.draft() and extracted == [{"name": "count", "text": GOOD, "usage": "Count arguments."}]
    step = skills.SkillStep(action="write", name=sk1.NAME, updating=True, files=prose, scripts=extracted)
    assert skills.SkillStep.from_json(step.to_json()).scripts == extracted
    stage = env.tmp / "stage"
    for key, text in files.items():
        path = stage / "skills" / sk1.NAME / key
        path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text)
    parsed = skills.step_for_case(env.home, stage, {"outcome": "restate", "decision": {"skill": {"name": sk1.NAME}}}, staged=skills.StagedSkills(), deploy=True)
    assert parsed is not None and parsed.scripts == extracted and parsed.files == prose
    result = skills.apply_write(env.home, "case-1234abcd", parsed, case_name="example")
    assert result.state == "applied", result
    assert scripts.rows(env.home)[0]["state"] == "drafted"
    assert not (env.skill_dir() / "scripts/count").exists()
    notes = []
    assert skills.extract_scripts({"scripts/count": GOOD}, notes=notes) == ({}, [])
    assert "companion" in notes[0]


def test_sdk_proof_capture_and_no_tools(env, monkeypatch):
    from claude_agent_sdk import AssistantMessage, SystemMessage, TextBlock, ClaudeAgentOptions
    from self_learn.invocation_sdk.events import EventLog
    messages = [SystemMessage(subtype="init", data={"model": OBSERVED_FABLE, "session_id": "proof"}),
        AssistantMessage(content=[TextBlock(text="first")], model=OBSERVED_FABLE),
        AssistantMessage(content=[TextBlock(text="second")], model="different")]
    class Client:
        async def connect(self): pass
        async def query(self, prompt): pass
        async def receive_response(self):
            for message in messages: yield message
    monkeypatch.setattr(sdk.lifecycle, "child_pid_of", lambda _: None)
    spec = sdk.TextOnlySpec(surface="analyst", prompt="review", cwd=env.home, timeout=2,
        containment=Containment("", "", (), (), True, "default"), log=lambda _: None, model=OBSERVED_FABLE)
    observed, sessions = [], []
    result, text = asyncio.run(sdk._run_session(spec, Client(), ClaudeAgentOptions(), EventLog(), lambda _: None, sessions.append, observed))
    assert observed == [("init", OBSERVED_FABLE), ("assistant", OBSERVED_FABLE), ("assistant", "different")]
    assert sessions == ["proof"] and text == "second"
    options = sdk.options_kwargs(spec)
    assert options["tools"] == [] and options["mcp_servers"] == {} and options["model"] == OBSERVED_FABLE
    with pytest.raises(ValueError, match="cannot resume"):
        sdk.options_kwargs(replace(spec, resume_session_id="old"))


@pytest.mark.parametrize("entry", ["doctor", "recompile", "overseer"])
def test_integrity_entrypoints(env, monkeypatch, entry, capsys):
    from self_learn import verbs
    from self_learn.overseer import run as overrun
    fake(monkeypatch)
    row = scripts.review(env.home, held(env)["id"], note="test")
    env.skill_md().write_text(env.skill_md().read_text().replace(row["usage"], "changed"))
    if entry == "doctor":
        cli.main(["doctor", "settings"])
    elif entry == "recompile":
        verbs.recompile(env.home, no_push=True)
    else:
        monkeypatch.setattr(overrun, "_run", lambda *a, **k: overrun.RunResult("test", 0, "test", 0, (), ()))
        overrun.run(env.home, no_push=True)
    assert scripts.get(env.home, row["id"])["state"] == ("active" if entry == "doctor" else "drafted")
    assert ("FAIL script-integrity" if entry == "doctor" else "deactivated") in capsys.readouterr().out


def test_sdk_outcome_carries_observed_models(env, monkeypatch):
    from claude_agent_sdk import AssistantMessage, SystemMessage, TextBlock, ResultMessage, ClaudeAgentOptions
    messages = [SystemMessage(subtype="init", data={"model": OBSERVED_FABLE, "session_id": "fresh"}),
        AssistantMessage(content=[TextBlock(text="approved")], model=OBSERVED_FABLE),
        ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1, session_id="fresh", result="approved", total_cost_usd=.03)]
    class Client:
        async def connect(self): pass
        async def query(self, prompt): pass
        async def receive_response(self):
            for message in messages: yield message
    async def stop(*args): pass
    monkeypatch.setattr(sdk, "ClaudeSDKClient", lambda **kwargs: Client())
    monkeypatch.setattr(sdk, "_build_options", lambda *args: ClaudeAgentOptions())
    monkeypatch.setattr(sdk.lifecycle, "child_pid_of", lambda _: None)
    monkeypatch.setattr(sdk.lifecycle, "run_kill_ladder", stop)
    monkeypatch.setattr(sdk.lifecycle, "clear_sidecar", lambda *a, **k: None)
    monkeypatch.setattr(sdk.session_copies, "capture", lambda **k: None)
    logs = []
    monkeypatch.setattr(sdk, "write_event_log", lambda *a, **k: logs.append(k["meta"]))
    monkeypatch.setattr(sdk, "prune_event_logs", lambda *a: None)
    spec = sdk.TextOnlySpec(surface="analyst", prompt="review", cwd=env.home, timeout=2,
        containment=Containment("", "", (), (), True, "default"), log=lambda _: None, model=OBSERVED_FABLE, skip_orphan_sweep=True)
    outcome = asyncio.run(sdk._drive(spec))
    assert outcome.ok and outcome.init_models == (OBSERVED_FABLE,) and outcome.assistant_models == (OBSERVED_FABLE,)
    assert outcome.session_id == "fresh" and outcome.cost_usd == .03
    assert logs[0]["model_observations"] == [("init", OBSERVED_FABLE), ("assistant", OBSERVED_FABLE)]


def test_review_failure_reservation_and_wrong_setting(env, monkeypatch):
    calls = fake(monkeypatch)
    row = held(env)
    monkeypatch.setenv("SELF_LEARN_SCRIPT_REVIEW_MODEL", "opus")
    with pytest.raises(ValueError, match="requires a Fable model"):
        scripts.review(env.home, row["id"], note="test")
    assert not calls
    assert scripts.get(env.home, row["id"])["review"] is None
    monkeypatch.delenv("SELF_LEARN_SCRIPT_REVIEW_MODEL")
    def broken(self, spec):
        reserved = scripts.get(env.home, row["id"])
        assert reserved["review"]["verdict"] == "no review"
        raise OSError("fake invocation failure")
    monkeypatch.setattr(sdk.SdkBackend, "text_session", broken)
    result = scripts.review(env.home, row["id"], note="test")
    assert result["state"] == "drafted" and result["review"]["verdict"] == "no review"
    with pytest.raises(ValueError, match="one review"):
        scripts.review(env.home, row["id"], note="test")


def test_activation_failure_and_recovery(env, monkeypatch):
    fake(monkeypatch)
    row = held(env)
    original = env.skill_md().read_bytes()
    commit = scripts.gitops.commit
    def fail(repo, *args, **kwargs):
        if repo == env.root: raise OSError("fake host commit failure")
        return commit(repo, *args, **kwargs)
    with monkeypatch.context() as context:
        context.setattr(scripts.gitops, "commit", fail)
        result = scripts.review(env.home, row["id"], note="test")
    assert result["state"] == "approved" and result["activation_error"]
    assert env.skill_md().read_bytes() == original
    assert git(env.root, "status", "--porcelain").stdout == ""
    assert scripts.audit(env.home)
    assert scripts.get(env.home, row["id"])["state"] == "active"


@pytest.mark.parametrize("action", ["retire", "rename"])
def test_audit_leaves_an_inactive_script_alone_after_its_skill_moves(env, monkeypatch, action):
    fake(monkeypatch)
    row = scripts.review(env.home, held(env)["id"], note="test")
    assert row["state"] == "active"
    scripts.deactivate(env.home, row["id"], note="safe")
    if action == "rename":
        result = skill_writer.rename(env.home, sk1.NAME, "new-name", case=None, by="human", no_push=True)
    else:
        result = skill_writer.retire(env.home, sk1.NAME, case=None, by="human", no_push=True)
    assert result.ok and not env.skill_md().exists()
    head = git(env.home, "rev-parse", "HEAD").stdout
    assert scripts.audit(env.home) == []
    assert git(env.home, "rev-parse", "HEAD").stdout == head


def test_external_files_and_lifecycle_boundaries(env, monkeypatch):
    from support import commit_all
    fake(monkeypatch)
    external = env.skill_dir() / "scripts/external"
    external.parent.mkdir(); external.write_text("external helper")
    commit_all(env.root, "external script")
    row = scripts.review(env.home, held(env)["id"], note="test")
    assert row["state"] == "active"
    assert not skill_writer.retire(env.home, sk1.NAME, case=None, by="human", no_push=True).ok
    from self_learn.skill_writer import rename as rename_skill
    assert not rename_skill(env.home, sk1.NAME, "new-name", case=None, by="human", no_push=True).ok
    assert scripts.deactivate(env.home, row["id"], note="safe")
    assert external.read_text() == "external helper"
    assert scripts.deactivate(env.home, row["id"], note="again") == "script already inactive"


def test_overseer_stages_rejection_and_retains_drafts(env, monkeypatch):
    fake(monkeypatch, verdict="reject")
    scripts.review(env.home, held(env)["id"], note="test")
    staged = {}
    stage = env.tmp / "input"
    def write(root, path, text): staged[path.relative_to(root).as_posix()] = text
    skills.stage_phase_b(env.home, stage, [], skills.WritingState("off", False), write)
    assert "script-reviews.yaml" in staged
    assert "reject" in staged["script-reviews.yaml"] and "remove hazards" in staged["script-reviews.yaml"]
    step = skills.SkillStep(action="write", name=sk1.NAME, files=sk1.draft(), scripts=[{"name": "next", "text": GOOD, "usage": "Use it."}], deploy=False)
    entry = skills.draft_entry(step, "case", [])
    files = skills.draft_files(env.home, "2026-W01", [entry])
    assert any(path.name == "next" and text == GOOD for path, text in files)
    for path, text in files:
        path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text)
    assert skills.stale_draft_files(env.home, "2026-W01", [entry]) == []
    assert len(scripts.rows(env.home)) == 1  # no executable/review from draft retention


def test_credential_source_refused_before_read(env, monkeypatch, capsys):
    source = env.tmp / "credentials"
    source.write_text("placeholder")
    link = env.tmp / "innocent"; link.symlink_to(source)
    original = Path.read_bytes
    def read(path):
        if path in (source, link): raise AssertionError("credential bytes were read")
        return original(path)
    monkeypatch.setattr(Path, "read_bytes", read)
    for path in (source, link):
        assert cli.main(["skill", "script", "draft", sk1.NAME, "--file", str(path), "--name", "count", "--usage", "Use it.", "--note", "test"]) == 1
        assert "credentials" in capsys.readouterr().err
    assert scripts.rows(env.home) == []


def test_draft_scans_reason_before_writing(env):
    before = env.head(env.home)
    with pytest.raises(ValueError, match="secret scan"):
        scripts.draft(env.home, sk1.NAME, name="count", text=GOOD, usage="Count arguments.",
                      note="token" + " = " + "x" * 24)
    assert env.head(env.home) == before and not scripts.rows(env.home)


def test_draft_resumes_stranded_body(env):
    usage = "Count arguments."
    path = scripts._held(env.home, {"skill": sk1.NAME, "name": "count",
                                   "version": scripts.version(GOOD, usage)})
    path.parent.mkdir(parents=True)
    path.write_text(GOOD + "different")
    with pytest.raises(ValueError, match="differ"):
        held(env, usage=usage)
    assert path.read_text() == GOOD + "different"
    path.write_text(GOOD)
    row = held(env, usage=usage)
    assert json.loads((path.parent / "proposal.json").read_text()) == row
    assert scripts.rows(env.home) == [row] and held(env, usage=usage) == row


def test_interrupted_draft_is_covered_before_body_creation(env, monkeypatch):
    class Stop(BaseException):
        pass
    write = scripts.fsops.atomic_write
    def interrupt(path, *args, **kwargs):
        result = write(path, *args, **kwargs)
        if path.name == "draft":
            raise Stop()
        return result
    with monkeypatch.context() as patch:
        patch.setattr(scripts.fsops, "atomic_write", interrupt)
        with pytest.raises(Stop):
            held(env)
    outstanding, = scripts.intents.intents_dir(env.home).glob("*.json")
    assert {s["path"].split("/")[-1] for s in json.loads(outstanding.read_text())["steps"]} == {
        scripts.INDEX, "draft", "proposal.json"}
    result = held(env)
    assert scripts.rows(env.home) == [result] and not outstanding.exists()
