"""Guards and skill scripts end to end with the ``hooks`` capability on
(lane w10-hooks, S-193).

Every command goes through the unmodified ``cli.main`` with the shipped
capability table: nothing here opens a switch. Each scenario has a scratch
profile, ledger, skills root and Claude folder (a space and a non-ASCII
letter in each) and a ``settings.json`` that already holds entries
self-learn did not write; those keep their content and place throughout.

A guard is fed real hook JSON on stdin through the command its
registration names, spawned the way Claude Code spawns it: on Windows the
exec-form ``self-learn-hook.exe evaluate`` entry with no shell, on Linux
the shell-form command of the placed Bash script. The scenarios run on
both systems where they can; what only Windows has (the rule file, the
exec-form entry, the doctor's Windows row) is asserted on Windows.

The skill-script review is a model call (``sdk``, still off on Windows), so
its scenario reviews through the module with a fake SDK session, after the
CLI has shown the review refused.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from self_learn import cli, hook_activation, hook_compiler, reachability, selfcheck, settings, skill_scripts
from self_learn.hook_compiler import script_name
from self_learn.ledger_ops import write_proposal
from self_learn.primitives import capabilities
from self_learn.records import Record

WINDOWS = os.name == "nt"
windows = pytest.mark.skipif(not WINDOWS, reason="native Windows hooks end to end")

TRIGGER = "About to edit a Home Assistant .storage file"
INSTRUCTION = "Stop the container first: .storage is rewritten on shutdown."
DENY_MESSAGE = "stop the HA container first"
DENY_HOOK = {"tools": ["Edit", "Write"], "path_regex": r"\.storage/", "deny_message": DENY_MESSAGE}
DENY_EXAMPLES = {
    "allow": [{"tool_name": "Edit", "tool_input": {"file_path": "/x/configuration.yaml"}},
              {"tool_name": "Write", "tool_input": {"file_path": "/x/notes.md"}}],
    "deny": [{"tool_name": "Edit", "tool_input": {"file_path": "/x/.storage/core.config"}},
             {"tool_name": "Write", "tool_input": {"file_path": "/y/.storage/auth"}}],
}
WARN_TRIGGER = "About to change a release tag by hand"
WARN_MESSAGE = "a tag moved by hand breaks the release notes"
WARN_HOOK = {"mode": "warn", "event": "PostToolUse", "tools": ["Edit", "Write"],
             "path_regex": r"/releases/", "warn_message": WARN_MESSAGE}
WARN_EXAMPLES = {
    "allow": [{"tool_name": "Edit", "tool_input": {"file_path": "/r/src/app.py"}},
              {"tool_name": "Write", "tool_input": {"file_path": "/r/notes.md"}}],
    "warn": [{"tool_name": "Edit", "tool_input": {"file_path": "/r/releases/v1.md"}},
             {"tool_name": "Write", "tool_input": {"file_path": "/r/releases/v2.md"}}],
}

#: Entries a person (or another tool) put in settings.json.
FOREIGN = {
    "permissions": {"allow": ["Bash(ls:*)"]},
    "hooks": {
        "PreToolUse": [{"matcher": "Edit", "hooks": [
            {"type": "command", "command": "C:\\tools\\other guard.exe", "args": ["--check"]}]}],
        "SessionStart": [{"hooks": [{"type": "command", "command": "echo hi"}]}],
    },
}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          timeout=60).stdout.decode("utf-8")


def links_to(link: Path, target: Path) -> bool:
    """Whether *link* is a link (a junction on Windows) resolving to *target*."""
    from self_learn.primitives import links

    return links.is_any_link(link) and os.path.samefile(link, target)


class Box:
    """A scratch profile, ledger, skills root (skill ``s`` in plugin
    ``s-plugin``) and Claude folder, registered with ``init`` and ``host
    add`` through the CLI. Nothing touches the capability table."""

    def __init__(self, root: Path, monkeypatch, capsys):
        self.root, self.capsys = root, capsys
        self.profile = root / "prof été"
        self.profile.mkdir(parents=True)
        self.claude = root / "claude été"
        (self.claude / "hooks").mkdir(parents=True)
        (self.claude / "skills").mkdir()
        for key in ("CLAUDE_CONFIG_DIR", "PYTHONUTF8", *settings.AGENT_CALLER_MARKERS):
            monkeypatch.delenv(key, raising=False)
        for key in [k for k in os.environ if k.startswith("SELF_LEARN_OVERRIDE_")]:
            monkeypatch.delenv(key)
        self.ledger = root / "lédger home"
        env = {"USERPROFILE": self.profile, "HOME": self.profile, "SELF_LEARN_CLAUDE_DIR": self.claude,
               "SELF_LEARN_HOME": self.ledger, "XDG_CACHE_HOME": root / "cache",
               "GIT_CONFIG_GLOBAL": self.profile / "gitconfig"}
        for key, value in env.items():
            monkeypatch.setenv(key, str(value))
        if WINDOWS:
            drive, rest = os.path.splitdrive(str(self.profile))
            monkeypatch.setenv("HOMEDRIVE", drive)
            monkeypatch.setenv("HOMEPATH", rest)
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
        for role in ("AUTHOR", "COMMITTER"):
            monkeypatch.setenv(f"GIT_{role}_NAME", "Hooks E2E")
            monkeypatch.setenv(f"GIT_{role}_EMAIL", "hooks-e2e@example.invalid")
        monkeypatch.setenv("SELF_LEARN_ACTOR", "hooks-e2e")
        monkeypatch.setenv("SELF_LEARN_WORKER_AUTOKICK", "0")
        monkeypatch.setenv("SELF_LEARN_MINER_AUTOKICK", "0")
        subprocess.run(["git", "config", "--global", "core.autocrlf", "true" if WINDOWS else "false"],
                       check=True, timeout=30)
        self.run("init")
        self.skills = root / "skills root"
        skill = self.skills / "plugins" / "s-plugin" / "skills" / "s"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_bytes(b"---\nname: s\ndescription: seeded skill\n---\n\n# s\n")
        market = self.skills / ".claude-plugin" / "marketplace.json"
        market.parent.mkdir()
        market.write_text(json.dumps({"name": "skills", "owner": {"name": "t"}, "plugins": [
            {"name": "s-plugin", "source": "./plugins/s-plugin", "description": "p",
             "version": "1.0.0"}]}, indent=2) + "\n", encoding="utf-8")
        git(self.skills, "init", "-q")
        git(self.skills, "config", "core.autocrlf", "false")
        git(self.skills, "add", "--", ".claude-plugin/marketplace.json", "plugins/s-plugin/skills/s/SKILL.md")
        git(self.skills, "commit", "-q", "-m", "seed")
        self.run("host", "add", str(self.skills), "--skills-root")
        self.seed = json.dumps(FOREIGN, indent=2).replace("\n", "\r\n" if WINDOWS else "\n").encode() + (
            b"\r\n" if WINDOWS else b"\n")
        self.settings.write_bytes(self.seed)

    @property
    def settings(self) -> Path:
        return self.claude / "settings.json"

    def code(self, *argv: str) -> tuple[int, str, str]:
        self.capsys.readouterr()
        rc = cli.main([str(a) for a in argv])
        out = self.capsys.readouterr()
        return rc, out.out, out.err

    def run(self, *argv: str) -> str:
        rc, out, err = self.code(*argv)
        assert rc == 0, (argv, rc, out, err)
        return out + err

    def teach(self, trigger: str = TRIGGER, *extra: str) -> str:
        out = self.run("teach", "--skill", "s", "--trigger", trigger, "--instruction", INSTRUCTION,
                       "--no-push", "--json", *extra)
        return json.loads(out.splitlines()[0])["id"]  # the JSON line; a telemetry line may follow

    def show(self, rid: str) -> dict:
        return json.loads(self.run("show", rid, "--json"))

    def record(self, rid: str) -> Record:
        (path,) = [p for p in self.ledger.rglob(f"{rid}.md") if ".git" not in p.parts]
        return Record.from_path(path)

    def script(self, rid: str, trigger: str = TRIGGER) -> Path:
        return self.skills / "plugins" / "s-plugin" / "hooks" / script_name(rid, trigger)

    def rule(self, rid: str, trigger: str = TRIGGER) -> Path:
        return self.claude / "hooks" / hook_activation.rule_file_name(script_name(rid, trigger))

    def data(self) -> dict:
        return json.loads(self.settings.read_bytes().decode("utf-8-sig"))

    def foreign_kept(self) -> None:
        """The entries self-learn did not write keep their content and their
        place (first in their event's array)."""
        data = self.data()
        assert data["permissions"] == FOREIGN["permissions"]
        assert data["hooks"]["SessionStart"] == FOREIGN["hooks"]["SessionStart"]
        assert data["hooks"]["PreToolUse"][0] == FOREIGN["hooks"]["PreToolUse"][0]

    def ours(self, event: str) -> list[dict]:
        """self-learn's handlers under *event*: every handler but the foreign one."""
        foreign = [h for item in FOREIGN["hooks"].get(event, []) for h in item["hooks"]]
        return [h for item in self.data().get("hooks", {}).get(event, []) for h in item["hooks"]
                if h not in foreign]

    def doctor(self) -> tuple[selfcheck.Verdict, str]:
        return selfcheck._check_hooks(self.ledger, self.claude)


@pytest.fixture
def box(tmp_path, monkeypatch, capsys):
    return Box(tmp_path.resolve(), monkeypatch, capsys)


def fire(handler: dict, payload: dict) -> tuple[int, bytes, bytes]:
    """Run one registered handler on *payload* as Claude Code does: exec
    form (``args`` set) spawns ``command`` with ``args`` and no shell; shell
    form hands ``command`` to sh."""
    data = json.dumps(payload).encode("utf-8")
    if "args" in handler:
        argv = [handler["command"], *handler["args"]]
    else:
        argv = ["sh", "-c", handler["command"]]
    proc = subprocess.run(argv, input=data, capture_output=True, timeout=60)
    return proc.returncode, proc.stdout, proc.stderr


def hook_proposal_data(hook: dict, examples: dict) -> dict:
    """A hook proposal as the analyst writes one beside the record."""
    from support import proposal_dict

    return proposal_dict(scope="skill:s", destination="hook", alternates=["skill-md"],
                         hook=hook, examples=examples)


# ------------------------------------------------------------------ the table


def test_hooks_are_on_and_every_hook_form_is_released():
    """The shipped profile: ``hooks`` on (the other switches as the table
    has them). Every form that needs only switched-on capabilities runs; a
    form that also needs one still off stays refused, and the run-time hook
    refusal is gone."""
    assert capabilities.AVAILABLE["hooks"] is True
    for form, needs in capabilities.REQUIRES.items():
        if "hooks" in needs:
            assert capabilities._available(form) == all(capabilities.AVAILABLE[c] for c in needs), form
    for form in ("hook", "hook activate", "hook deactivate", "teach --hook-input"):
        assert capabilities._available(form), form
    # With `sdk` on as well (S-192) the self-test runs; the bare doctor
    # needs `supervisor` too.
    assert capabilities._available("--selftest")
    assert capabilities._available("doctor") is capabilities.AVAILABLE["supervisor"]
    assert capabilities.hook_destination_refusal("lrn-00000000") is None
    parser = cli._build_parser()
    for argv in (["teach", "--route", "--dest", "hook", "--hook-input", "x"], ["hook", "activate", "x"],
                 ["hook", "deactivate", "x"], ["route", "x", "--dest", "hook"]):
        assert capabilities.refused(parser.parse_args(argv), parser) is None, argv


@windows
def test_windows_capabilities_still_off_refuse_before_any_write(box, monkeypatch):
    """Every form here that needs a capability the table still has off is
    refused by the CLI before dispatch, with nothing written (the forms
    behind ``desktop`` at least; ``serve`` and ``worker kick`` run once
    ``background`` and ``supervisor`` are on)."""
    parser = cli._build_parser()
    off = {c for c, on in capabilities.AVAILABLE.items() if not on}
    if not off:
        # Every capability is on (S-197): the desktop's rollback
        # profile, so the refusal stays proved.
        monkeypatch.setitem(capabilities.AVAILABLE, "desktop", False)
        off = {"desktop"}
    candidates = {("doctor",): {"ledger", "hooks", "sdk", "supervisor"},
                  ("serve",): {"background", "supervisor"}, ("worker", "kick"): {"ledger", "background"},
                  ("attention",): {"desktop"}, ("attention", "run", "x"): {"background", "desktop"}}
    argvs = [list(argv) for argv, needs in candidates.items() if needs & off]
    assert argvs, "positive control: the desktop forms are still off"
    before = {p: p.read_bytes() for p in box.root.rglob("*") if p.is_file() and ".git" not in p.parts}
    head = git(box.ledger, "rev-parse", "HEAD")
    for argv in argvs:
        args = parser.parse_args(argv)
        verb = capabilities.refused(args, parser)
        assert verb is not None, argv
        rc, out, err = box.code(*argv)
        assert (rc, out, err) == (1, "", f"self-learn {verb}: unavailable in Windows capture mode\n"), argv
    after = {p: p.read_bytes() for p in box.root.rglob("*") if p.is_file() and ".git" not in p.parts}
    assert after == before and git(box.ledger, "rev-parse", "HEAD") == head


# ---------------------------------------------------------- a deny guard's life


def test_deny_guard_end_to_end(box):
    """teach, the analyst's hook proposal validated, a dry run, the route,
    activation, the guard fed real hook JSON (a deny blocks with exit 2 and
    its message; a call it does not match passes), deactivation, retirement.
    The foreign entries keep their place throughout, and after deactivation
    settings.json is byte for byte what the person had."""
    rid = box.teach()
    proposal = box.record(rid)
    sibling = Path(write_proposal(box.ledger, rid, hook_proposal_data(DENY_HOOK, DENY_EXAMPLES)))
    assert sibling.is_file()
    box.run("proposal", "validate", rid)  # stamps the script: the proposal reads as analysed
    assert box.show(rid)["proposal"] == {"present": True, "fresh": True, "destination": "hook",
                                         "already_canon": False}
    head = git(box.ledger, "rev-parse", "HEAD")
    preview = box.run("route", rid, "--dry-run")
    assert "unavailable" not in preview and git(box.ledger, "rev-parse", "HEAD") == head
    out = box.run("route", rid, "--no-push")
    assert f"self-learn hook activate {rid}" in out
    if WINDOWS:  # the route's instructions (after the approved script's bytes) name Windows' form
        notes = out[out.index("hook routed"):]
        assert ".rule.json" in notes and "self-learn-hook.exe" in notes and "symlink" not in notes, notes
    assert box.record(rid).status == "routed" and box.record(rid).routing["destination"] == "hook"
    assert proposal.id == rid and not sibling.exists()  # the route swept the proposal
    script = box.script(rid)
    assert script.is_file() and git(box.skills, "status", "--porcelain") == ""
    assert box.settings.read_bytes() == box.seed  # a route never registers
    verdict, message = box.doctor()
    assert verdict is selfcheck.Verdict.PASS, message
    if WINDOWS:
        assert f"1 not active on this machine ({rid})" in message, message

    out = box.run("hook", "activate", rid, "--no-push")
    box.foreign_kept()
    (handler,) = box.ours("PreToolUse")
    if WINDOWS:
        assert "replayed clean through the rule evaluator" in out
        assert box.rule(rid).is_file()
        assert Path(handler["command"]).name == "self-learn-hook.exe" and Path(handler["command"]).is_file()
        assert handler["args"][:3] == ["evaluate", "--rule", str(box.rule(rid))]
        assert (handler["timeout"], handler["onFailure"]) == (5, "block")
        assert box.settings.read_bytes().count(b"\r\n") > 0  # the person's CRLF kept
    else:
        assert "args" not in handler and script.name in handler["command"]
    verdict, message = box.doctor()
    assert verdict is selfcheck.Verdict.PASS, message
    if WINDOWS:
        assert "1 rule(s) registered on this machine" in message, message
    if WINDOWS:
        # S-201: the reachability view (--selftest's surface row) sees the
        # activated guard: its entry names the shared program, and the rule
        # file in its arguments is what identifies the guard. (Linux is not
        # asserted here: this box's Claude folder has a space in its name,
        # and the Linux entry is a quoted shell string the view reads whole.)
        (reach,) = [r for r in reachability.reachability_rows(box.ledger, box.claude) if r.record_id == rid]
        assert (reach.state, reach.reason) == ("reachable", "registered"), reach
    assert box.record(rid).history[-1]["event"] == "hook-activated"

    for example in DENY_EXAMPLES["deny"]:
        assert fire(handler, example) == (2, b"", f"self-learn {rid}: {DENY_MESSAGE}\n".encode()), example
    for example in DENY_EXAMPLES["allow"]:
        assert fire(handler, example) == (0, b"", b""), example
    assert fire(handler, {"tool_name": "Read", "tool_input": {"file_path": "/x/.storage/a"}}) == (0, b"", b"")
    assert fire(handler, {"tool_name": "Edit",
                          "tool_input": {"file_path": "C:\\ha\\.storage/core.config"}})[0] == 2

    box.run("hook", "deactivate", rid, "--no-push")
    assert box.settings.read_bytes() == box.seed
    assert not box.rule(rid).exists()
    out = box.run("retire", rid, "--covered-by", "skill-md:s", "--no-push")
    assert box.record(rid).status == "superseded"  # a retirement supersedes by its covering surface
    assert not script.exists() and git(box.skills, "status", "--porcelain") == ""
    assert "(hook removed)" in git(box.skills, "log", "-1", "--format=%s")
    if WINDOWS:
        assert "self-learn-hook.exe" in out and "symlink" not in out
    assert box.settings.read_bytes() == box.seed
    verdict, message = box.doctor()
    assert verdict is selfcheck.Verdict.PASS, message


# ------------------------------------------- a warning hook routed in one motion


def test_warn_hook_one_motion_end_to_end(box, tmp_path):
    """``teach --route --dest hook --hook-input`` (the one-motion route the
    person's config allows), activation, a warning fed real hook JSON (the
    structured line on stdout, exit 0; silence for a call it does not
    match), a recompile that leaves the current rule alone, deactivation,
    and a reroute off the hook. The foreign entries are never touched."""
    (box.ledger / "config.yaml").write_text("one_motion_route:\n  hook: true\n", encoding="utf-8")
    git(box.ledger, "add", "--", "config.yaml")
    git(box.ledger, "commit", "-q", "-m", "the person allows one-motion hook routes")
    hook_input = tmp_path / "hook input é.yaml"
    hook_input.write_text(json.dumps({"rationale": "a structural guard beats advice",
                                      "hook": WARN_HOOK, "examples": WARN_EXAMPLES}), encoding="utf-8")
    out = box.run("teach", "--skill", "s", "--trigger", WARN_TRIGGER, "--instruction", INSTRUCTION,
                  "--route", "--dest", "hook", "--hook-input", str(hook_input), "--no-push")
    (rid,) = [r.id for r in (Record.from_path(p) for p in box.ledger.rglob("resolved/lrn-*.md"))]
    assert box.record(rid).routing["destination"] == "hook", out
    assert box.settings.read_bytes() == box.seed

    box.run("hook", "activate", rid, "--no-push")
    box.foreign_kept()
    (handler,) = box.ours("PostToolUse")
    assert "onFailure" not in handler  # a warning never blocks a call
    line = hook_compiler.warn_output("PostToolUse", rid, WARN_MESSAGE) + "\n"
    for example in WARN_EXAMPLES["warn"]:
        assert fire(handler, example) == (0, line.encode("utf-8"), b""), example
    for example in WARN_EXAMPLES["allow"]:
        assert fire(handler, example) == (0, b"", b""), example

    rule_before = box.rule(rid, WARN_TRIGGER).read_bytes() if WINDOWS else None
    settings_before = box.settings.read_bytes()
    box.run("recompile", "--no-push")
    assert box.settings.read_bytes() == settings_before
    if WINDOWS:
        assert box.rule(rid, WARN_TRIGGER).read_bytes() == rule_before
    verdict, message = box.doctor()
    assert verdict is selfcheck.Verdict.PASS, message

    box.run("hook", "deactivate", rid, "--no-push")
    assert box.settings.read_bytes() == box.seed
    box.run("reroute", rid, "--dest", "skill-md", "--no-push")
    assert box.record(rid).routing["destination"] == "skill-md"
    assert not box.script(rid, WARN_TRIGGER).exists()
    assert box.settings.read_bytes() == box.seed
    verdict, message = box.doctor()
    assert verdict is selfcheck.Verdict.PASS, message


# ----------------------------------------------------------- review sheets


def test_batch_hook_lines_as_on_linux(box, tmp_path):
    """A review sheet's hook route line: a person's ``batch`` (preview and
    run) refuses it with the S-29 sentence every system gives, never the
    platform's; the overseer's own path (``batch.run(actor="overseer",
    hook_activation=True)``, the call its run makes) routes it, activates
    it on this machine, and the guard blocks."""
    from self_learn import batch

    rid = box.teach()
    write_proposal(box.ledger, rid, hook_proposal_data(DENY_HOOK, DENY_EXAMPLES))
    box.run("proposal", "validate", rid)
    sheet = tmp_path / "sheet é.yaml"
    sheet.write_text(f"version: 1\nitems:\n  - id: {rid}\n    verb: route\n    dest: hook\n", encoding="utf-8")
    for argv, state in ((("--dry-run", "--json"), "would-refuse"), (("--no-push", "--json"), "refused")):
        rc, out, err = box.code("batch", str(sheet), *argv)
        (item,) = json.loads(out)["items"]
        assert item["state"] == state, (rc, out, err)
        assert "refused inside a batch" in item["detail"] and "S-29" in item["detail"], item
        assert "unavailable" not in item["detail"], item
    assert box.record(rid).status == "pending" and box.settings.read_bytes() == box.seed
    result = batch.run(box.ledger, batch.load_sheet(sheet), no_push=True, actor="overseer",
                       hook_activation=True)
    assert result.items[0].state == "applied", result.items[0].detail
    box.foreign_kept()
    (handler,) = box.ours("PreToolUse")
    assert fire(handler, DENY_EXAMPLES["deny"][0]) == (2, b"", f"self-learn {rid}: {DENY_MESSAGE}\n".encode())
    assert fire(handler, DENY_EXAMPLES["allow"][0]) == (0, b"", b"")
    if WINDOWS:
        assert box.rule(rid).is_file() and handler["args"][0] == "evaluate"
    box.run("hook", "deactivate", rid, "--no-push")
    assert box.settings.read_bytes() == box.seed


# ------------------------------------------- a guard routed and activated on Linux


def _seed_linux_guard(box: Box, rid_trigger: str = TRIGGER, hook: dict = DENY_HOOK,
                      examples: dict = DENY_EXAMPLES) -> tuple[str, Path]:
    """A hook lesson as a ledger cloned from Linux holds it: routed,
    activated there (its ``hook-activated`` history), its approved Bash
    script committed in the skills root with LF bytes."""
    from support import make_behavior

    from self_learn import verbs
    from self_learn.ledger_ops import create_record

    rid = "lrn-11a0c0de"
    script = hook_compiler.script_for_hook(rid, rid_trigger, hook)
    rel = f"plugins/s-plugin/hooks/{script_name(rid, rid_trigger)}"
    target = box.skills / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(script.encode("utf-8"))
    git(box.skills, "add", "--", rel)
    git(box.skills, "commit", "-q", "-m", f"self-learn: apply {rid} → {rel} (hook)")
    pending = create_record(box.ledger, make_behavior(scope="skill:s", record_id=rid, trigger=rid_trigger))
    record = Record.from_path(pending)
    record.set_status("routed")
    record.set_routing({"routed_at": "2026-11-01T00:00:00Z", "destination": "hook", "by": "analyst",
                        "hook": verbs._hook_route_meta(hook, rel, script, examples)})
    record.append_history("hook-activated", {"note": "~/.claude/settings.json.self-learn-bak.1"})
    resolved = pending.parent.parent / "resolved" / pending.name
    resolved.parent.mkdir(exist_ok=True)
    record.write(resolved)
    pending.unlink()
    git(box.ledger, "add", "-A")
    git(box.ledger, "commit", "-q", "-m", f"self-learn: hook activate {rid}")
    return rid, target


@windows
def test_windows_a_guard_activated_on_linux(box):
    """A shared ledger's guard that Linux activated: the doctor reports it
    "not active on this machine" (a PASS); a Linux shell-form entry for it
    that came along in settings.json fails the row, named for what it is,
    and blocks activation with nothing written and the entry untouched;
    once the person removes it, activation creates the Windows form beside
    the Linux record without changing the record's routing or the approved
    script; deactivation removes only the Windows form; a later supersede
    removes the shared script as on Linux and never the person's entries."""
    rid, script = _seed_linux_guard(box)
    approved = script.read_bytes()
    routing = box.record(rid).routing
    verdict, message = box.doctor()
    assert verdict is selfcheck.Verdict.PASS, message
    assert f"1 not active on this machine ({rid})" in message, message

    linux_entry = {"matcher": "Edit|Write", "hooks": [
        {"type": "command", "command": f"$HOME/.claude/hooks/{script.name}"}]}
    data = json.loads(box.seed)
    data["hooks"]["PreToolUse"].append(linux_entry)
    with_linux = json.dumps(data, indent=2).encode("utf-8") + b"\n"
    box.settings.write_bytes(with_linux)
    verdict, message = box.doctor()
    assert verdict is selfcheck.Verdict.FAIL and "Linux's form" in message and "install.sh" not in message
    rc, out, err = box.code("hook", "activate", rid, "--no-push")
    assert rc == 1 and "did not verify as live" in err, (out, err)
    assert box.settings.read_bytes() == with_linux and not box.rule(rid).exists()
    assert not list(box.claude.glob("settings.json.self-learn-bak.*"))

    box.settings.write_bytes(box.seed)  # the person removes the Linux entry
    box.run("hook", "activate", rid, "--no-push")
    record = box.record(rid)
    assert record.routing == routing and script.read_bytes() == approved
    assert [h["event"] for h in record.history].count("hook-activated") == 2
    (handler,) = box.ours("PreToolUse")
    assert fire(handler, DENY_EXAMPLES["deny"][0])[0] == 2
    box.run("hook", "deactivate", rid, "--no-push")
    assert box.settings.read_bytes() == box.seed and script.read_bytes() == approved

    new = box.teach("About to edit a .storage file again")
    box.run("route", new, "--dest", "skill-md", "--no-push")
    box.run("supersede", rid, new, "--no-push")
    assert box.record(rid).status == "superseded" and not script.exists()
    assert box.settings.read_bytes() == box.seed


@windows
def test_windows_a_guard_the_ledger_says_linux_activated_is_inactive_here(box):
    """S-NEXT-w17-osfit (VM finding 10): a guard the shared ledger records as
    activated on Linux and never on this machine is "inactive on this
    machine" in the hooks row, the surface row and the list, never
    unreachable. Positive control first: written before the system was
    recorded, the same guard keeps S-193's wording and the surface row's
    FAIL (the ledger cannot tell)."""
    from self_learn import os_fit

    rid, _script = _seed_linux_guard(box)
    verdict, message = selfcheck._check_surface(box.ledger, box.claude)
    assert verdict is selfcheck.Verdict.FAIL and "1 UNREACHABLE" in message, message
    assert f"1 not active on this machine ({rid})" in box.doctor()[1]

    path = box.ledger / "skills" / "s" / "resolved" / f"{rid}.md"
    record = Record.from_path(path)
    record._fm["history"][-1]["platform"] = "linux"  # noqa: SLF001 -- as Linux now writes it
    record.write(path)
    git(box.ledger, "commit", "-q", "-am", "the entry names its system")

    verdict, message = box.doctor()
    assert verdict is selfcheck.Verdict.PASS, message
    assert f"{rid}: inactive on this machine — activated on Linux only" in message, message
    assert "not active on this machine" not in message
    verdict, message = selfcheck._check_surface(box.ledger, box.claude)
    assert verdict is selfcheck.Verdict.PASS, message
    assert "UNREACHABLE" not in message and f"1 inactive on this machine ({rid}" in message
    assert [(i.id, i.kind) for i in os_fit.inactive_here(box.ledger)] == [(rid, "guard")]


@windows
def test_windows_the_doctor_names_guards_that_watch_only_bash(box, monkeypatch):
    """Lane w13-prompts: a guard on Bash registers here for the Bash and
    PowerShell tools, so the doctor no longer says it watches only Bash. It
    names instead what is still Bash-only: a guard whose examples show only
    a Unix spelling of a command PowerShell spells as a cmdlet (``rm``, never
    ``Remove-Item``), and a registration an earlier self-learn made for the
    Bash tool alone (with, on a machine without Git for Windows' bash.exe,
    that it never fires), until ``recompile`` brings it forward."""
    from self_learn import hook_rules

    bash = {"tools": ["Bash"], "path_regex": r"(^|[;&|[:space:]])rm[[:space:]]+-rf",
            "deny_message": "never rm -rf here"}
    examples = {"allow": [{"tool_name": "Bash", "tool_input": {"command": "ls -la"}}],
                "deny": [{"tool_name": "Bash", "tool_input": {"command": "rm -rf /x"}}]}
    rid, _script = _seed_linux_guard(box, hook=bash, examples=examples)
    verdict, message = box.doctor()
    assert verdict is selfcheck.Verdict.PASS and "Unix spelling" not in message, message  # control
    box.run("hook", "activate", rid, "--no-push")
    verdict, message = box.doctor()
    assert verdict is selfcheck.Verdict.PASS, message
    assert "watch only the Bash tool" not in message and "never fire" not in message, message
    assert f"proven only against a Unix spelling ({rid}: rm (PowerShell: Remove-Item))" in message, message
    # The state an earlier self-learn left: a Bash-only rule and entry.
    rule = box.rule(rid)
    rule.write_bytes(hook_rules.dumps_rule(hook_compiler.rule_artifact_for_hook(
        rid, TRIGGER, bash, examples)))
    data = json.loads(box.settings.read_bytes().decode("utf-8-sig"))
    for item in data["hooks"]["PreToolUse"]:
        if item["matcher"] == "Bash|PowerShell":
            item["matcher"] = "Bash"
    box.settings.write_bytes((json.dumps(data, indent=2) + "\n").replace("\n", "\r\n").encode("utf-8"))
    verdict, message = box.doctor()
    assert verdict is selfcheck.Verdict.PASS, message
    assert f"1 watch only the Bash tool ({rid})" in message and "PowerShell tool" in message, message
    assert skill_scripts._git_bash() is not None and "never fire" not in message  # the runner has Git Bash
    monkeypatch.setattr(skill_scripts, "_git_bash", lambda: None)
    verdict, message = box.doctor()
    assert verdict is selfcheck.Verdict.PASS and "no Git for Windows bash.exe" in message, message
    box.run("recompile", "--no-push")
    verdict, message = box.doctor()
    assert verdict is selfcheck.Verdict.PASS and "watch only the Bash tool" not in message, message
    box.run("hook", "deactivate", rid, "--no-push")
    assert box.settings.read_bytes() == box.seed


# -------------------------------------------------- hook-carrying skills


def test_hook_carrying_skills_rename_retire_and_write(box):
    """With hooks on, the skill commands that refused a skill carrying hooks
    run as on Linux: a rename moves the plugin's hook files with it, a
    retirement removes them in the skills root's history, and a write
    deploys a SKILL.md that declares hooks. settings.json is not theirs to
    touch."""
    from test_windows_ledger_verbs import write_draft

    for name in ("w10-hooked", "w10-declared"):
        draft = write_draft(box.root / f"draft {name}", name)
        box.run("skill", "write", name, "--from", str(draft), "--no-push", "--json")
    guard = b"#!/usr/bin/env bash\nexit 0\n"
    hooks_dir = box.skills / "plugins" / "w10-hooked" / "hooks"
    hooks_dir.mkdir()
    (hooks_dir / "guard.sh").write_bytes(guard)
    git(box.skills, "add", "--", "plugins/w10-hooked/hooks/guard.sh")
    git(box.skills, "commit", "-q", "-m", "a hand-written guard in the plugin")
    box.run("skill", "rename", "w10-hooked", "w10-renamed", "--no-push")
    moved = box.skills / "plugins" / "w10-renamed" / "hooks" / "guard.sh"
    assert moved.read_bytes() == guard and not hooks_dir.exists()
    rc, out, err = box.code("skill", "veto", "w10-renamed", "--rename-to", "w10-vetoed", "--note", "a better name",
                            "--no-push")
    assert rc == 0, (rc, out, err)
    moved = box.skills / "plugins" / "w10-vetoed" / "hooks" / "guard.sh"
    assert moved.read_bytes() == guard
    box.run("skill", "retire", moved.parent.parent.name, "--no-push")
    assert not moved.exists() and git(box.skills, "status", "--porcelain") == ""
    # The maintainer declares hooks in the deployed SKILL.md and commits it;
    # a later write of the skill from its draft runs (a draft itself may
    # never declare hooks, on either system).
    deployed = box.skills / "plugins" / "w10-declared" / "skills" / "w10-declared" / "SKILL.md"
    data = deployed.read_bytes()
    eol = b"\r\n" if b"\r\n" in data else b"\n"
    close = data.index(eol + b"---" + eol, 3) + len(eol)
    deployed.write_bytes(data[:close] + b"hooks:" + eol + b"  PreToolUse: []" + eol + data[close:])
    git(box.skills, "add", "--", "plugins/w10-declared/skills/w10-declared/SKILL.md")
    git(box.skills, "commit", "-q", "-m", "the maintainer declares hooks")
    write = ("skill", "write", "w10-declared", "--from", str(box.root / "draft w10-declared"), "--no-push")
    rc, out, err = box.code(*write)
    assert rc == 1 and "changed since self-learn last wrote it" in err, (rc, out, err)  # as on Linux
    authored = err.rsplit("--expect ", 1)[1].split()[0]
    box.run(*write, "--expect", authored)
    assert b"hooks:" not in deployed.read_bytes()  # the draft's text, written over the edit it read
    assert links_to(box.claude / "skills" / "w10-declared", deployed.parent)
    # A loose skill whose frontmatter registers hooks is judged as on Linux.
    loose = box.claude / "skills" / "w10-hooky"
    write_draft(loose, "w10-hooky")
    md = loose / "SKILL.md"
    md.write_text(md.read_text(encoding="utf-8").replace("---\n\n#", "hooks:\n  PreToolUse: []\n---\n\n#", 1),
                  encoding="utf-8")
    rc, out, err = box.code("skill", "register", "w10-hooky", "--note", "keep it current")
    assert (rc, out.strip()) == (0, "w10-hooky: registered"), (rc, out, err)
    assert box.settings.read_bytes() == box.seed


# -------------------------------------------------------------- a skill script


@windows
def test_windows_skill_script_end_to_end(box, tmp_path, monkeypatch):
    """draft through the CLI; the review refused there (a model call); the
    review through the module with a fake SDK session, its activation held
    by a dirty SKILL.md; activate, run and deactivate through the CLI, and
    the run refused after it. settings.json keeps the person's entries byte
    for byte throughout."""
    import test_windows_skill_scripts as sks
    from test_windows_ledger_verbs import write_draft

    draft = write_draft(box.root / "draft w10-tools", "w10-tools")
    box.run("skill", "write", "w10-tools", "--from", str(draft), "--no-push", "--json")
    source = tmp_path / "count.src"
    source.write_bytes(sks.COUNT_PY.encode())
    out = box.run("skill", "script", "draft", "w10-tools", "--file", str(source), "--name", "count-py",
                  "--usage", sks.USAGE, "--note", "repeatable count")
    sid = json.loads(out)["id"]
    if not capabilities.AVAILABLE["sdk"]:  # a model call: refused while `sdk` is off
        rc, out, err = box.code("skill", "script", "review", sid, "--note", "review now")
        assert (rc, out) == (1, "") and "unavailable in Windows capture mode" in err
    sks.fake_review(monkeypatch)
    # The approval lands but its activation is held while SKILL.md is dirty;
    # the CLI's activate then applies that approval.
    md = box.skills / "plugins" / "w10-tools" / "skills" / "w10-tools" / "SKILL.md"
    clean = md.read_bytes()
    md.write_bytes(clean + b"\nlocal edit\n")
    row = skill_scripts.review(box.ledger, sid, note="review now")
    assert row["state"] == "approved" and "dirty" in row["activation_error"], row
    md.write_bytes(clean)
    row = json.loads(box.run("skill", "script", "activate", sid))
    assert row["state"] == "active", row
    out = box.run("skill", "script", "run", "w10-tools/count-py", "--", "a", "b")
    assert out.strip().splitlines()[-1] == "3"
    box.run("skill", "script", "deactivate", sid, "--note", "not needed now")
    rc, out, err = box.code("skill", "script", "run", "w10-tools/count-py")
    assert rc == 1 and "no active script" in err, (out, err)
    assert box.settings.read_bytes() == box.seed


@windows
def test_windows_reachability_reads_settings_that_start_with_a_byte_order_mark(tmp_path):
    """S-201: PowerShell 5.1 writes a UTF-8 byte-order mark, guard activation
    accepts and keeps one, and the reachability view must not then call the
    same file unparseable. Mutation: read as plain utf-8 -> the state is
    ``settings-unparseable``."""
    (tmp_path / "settings.json").write_bytes(b"\xef\xbb\xbf" + b'{"hooks": {}}\r\n')
    found = reachability.read_instrument(tmp_path)
    assert (found.state, found.settings_usable) == ("ok", True), found
