"""Plan row 8I: the desktop pieces switched on for native Windows (the
``desktop`` capability, S-197), end to end.

Every command runs through the unmodified ``cli.main`` (in this process) or
the installed programs (in children), on a scratch ledger and profile, with
no capability patched except where a test names a rollback profile. No test
makes a model call: the login check's model is the fake SDK client
(``sdksession/fake.py``, through ``test_windows_sdk_e2e.Actor``), and the
sessions an inbox click opens run a stand-in ``claude.exe``
(``test_windows_attention._claude_exe``).

- Both systems: the table (every capability on; each ``attention`` row names
  what that subcommand touches, and each is refused in a profile without one
  of its capabilities); the launcher's ``--env`` and ``--stop-grace``; the task
  definition without a logon trigger; the installer's ``--register-desktop``
  against fakes (the record before each step, every interruption point, the
  missing ``desktop`` extra, tasks it did not make, the switch off, old
  manifests); the doctor's and ``--selftest``'s desktop rows for every task
  state.
- Windows only, real processes: every inbox verb (``attention`` and
  ``--json``, ``packet``, ``answer`` which opens a session, ``claim`` from
  inside that session, ``stop``, ``run``, ``done``, ``seen``, ``feedback``,
  ``undo``); ``check-login`` with the fake SDK; ``fix`` restarting a real host
  task (CI only); the overseer's login-hold popup helper started and logging;
  a desktop task started on demand with the launcher's variables and stopped
  within its grace (CI only); and the real installer registering both tasks
  and removing only its own (CI only).
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import sysconfig
import time
from dataclasses import replace
from pathlib import Path

import pytest

from self_learn import _desktop_windows, attention, cli, install_windows, provider, settings, supervisor_launcher
from self_learn.primitives import _supervisor_tasks, capabilities, supervisor
from test_windows_capture import all_forms
from test_windows_install import (  # noqa: F401 - _win32_audit is an autouse fixture used by name
    FakeRunner, FakeTasks, Profile, _completes, _interrupted, _new_profile, _win32_audit,
)

WINDOWS = os.name == "nt"
windows = pytest.mark.skipif(not WINDOWS, reason="native Windows desktop integration")
ON_CI = os.environ.get("GITHUB_ACTIONS") == "true"
scheduler = pytest.mark.skipif(
    not (WINDOWS and (ON_CI or os.environ.get("SELF_LEARN_TEST_TASK_SCHEDULER") == "1")),
    reason="registers a real Task Scheduler task: CI only (or SELF_LEARN_TEST_TASK_SCHEDULER=1)")
PLUGIN = Path(__file__).resolve().parents[2]
L, C, H, S, B, V, D = "ledger", "canon", "hooks", "sdk", "background", "supervisor", "desktop"


# ==========================================================================
# The table (both systems)
# ==========================================================================

#: What each inbox form touches, spelled out apart from the table.
ATTENTION_ROWS = {
    "attention": {L, V, D},
    "attention seen": {L, D}, "attention packet": {L, D}, "attention feedback": {L, D},
    "attention answer": {L, C, D}, "attention undo": {L, C, D},
    "attention run": {L, B, D}, "attention stop": {L, B, D}, "attention claim": {L, B, D},
    "attention done": {L, B, D},
    "attention answer-notice": {L, D},
    "attention fix": {L, B, V, D},
    "attention check-login": {L, S, D},
}


def test_every_capability_is_on_and_each_attention_row_names_what_it_touches():
    assert all(capabilities.AVAILABLE.values()), capabilities.AVAILABLE
    assert {k: set(v) for k, v in capabilities.REQUIRES.items() if k.split()[0] == "attention"} == ATTENTION_ROWS
    parser = cli._build_parser()
    forms = [(argv, form) for argv, form, verb in all_forms(parser) if verb == "attention"]
    assert {form for _, form in forms} == set(ATTENTION_ROWS)
    for argv, _form in forms:
        assert capabilities.refused(parser.parse_args(argv), parser) is None, argv


def test_each_attention_form_is_refused_without_any_one_of_its_capabilities(monkeypatch):
    """Each capability a row names is needed: switched off alone, it refuses
    that form; the capabilities a row does not name leave it running."""
    parser = cli._build_parser()
    for argv, form, verb in all_forms(parser):
        if verb != "attention":
            continue
        args = parser.parse_args(argv)
        for cap in capabilities.AVAILABLE:
            with monkeypatch.context() as m:
                m.setitem(capabilities.AVAILABLE, cap, False)
                expected = "attention" if cap in ATTENTION_ROWS[form] else None
                assert capabilities.refused(args, parser) == expected, (form, cap)


# ==========================================================================
# The launcher's options and the task definition (both systems)
# ==========================================================================


def test_the_launcher_takes_variables_for_its_command_and_refuses_its_own():
    parsed = supervisor_launcher.parse(["--name", "ui-0123", "--state-dir", "S", "--stop-grace", "5",
                                        "--env", "SELF_LEARN_UI_IDLE_EXIT_SECONDS=600", "--", "x.exe", "serve"])
    assert parsed is not None
    args, command, _policy = parsed
    assert args.env == {"SELF_LEARN_UI_IDLE_EXIT_SECONDS": "600"} and args.stop_grace == 5.0
    assert command == ["x.exe", "serve"]
    plain = supervisor_launcher.parse(["--name", "h", "--state-dir", "S", "--", "x.exe"])
    assert plain is not None and plain[0].env == {}  # the host's arguments are as before
    for bad in (["--env", "NOEQUALS"], ["--env", "SELF_LEARN_HOME=elsewhere"],
                ["--env", f"{supervisor.STOP_EVENT_ENV}=x"], ["--env", "self_learn_supervisor_launcher=1"],
                ["--env", "A=1", "--env", "a=2"], ["--env", "1BAD=1"], ["--env", "A=x\0y"]):
        assert supervisor_launcher.parse(["--name", "h", "--state-dir", "S", *bad, "--", "x.exe"]) is None, bad


def test_a_desktop_action_carries_its_grace_and_variables_and_the_host_action_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    home = tmp_path / "ledger"
    name = "\\self-learn\\ui-0123456789abcdef"
    host = _supervisor_tasks.action_for(name, ["C:\\v\\Scripts\\self-learn.exe", "serve"], home)
    assert "--stop-grace" not in host[1] and "--env" not in host[1]
    program, arguments, folder = _supervisor_tasks.action_for(
        name, ["C:\\v\\Scripts\\self-learn-ui.exe", "serve"], home, stop_grace=5.0,
        environment={"SELF_LEARN_UI_IDLE_EXIT_SECONDS": "600"})
    assert program == host[0] and folder == host[2]
    head, _, tail = arguments.partition(" -- ")
    assert head.endswith("--stop-grace 5 --env SELF_LEARN_UI_IDLE_EXIT_SECONDS=600"), arguments
    assert tail == "C:\\v\\Scripts\\self-learn-ui.exe serve"
    for env in ({"SELF_LEARN_HOME": "x"}, {"A": "50%"}):
        with pytest.raises(ValueError):
            _supervisor_tasks.action_for(name, ["C:\\v\\x.exe"], home, environment=env)
    with pytest.raises(ValueError):
        _supervisor_tasks.action_for(name, ["C:\\v\\x.exe"], home, stop_grace=float("nan"))


def test_a_task_that_runs_only_when_started_has_no_logon_trigger():
    common = dict(user="S-1-5-21-1", command="C:\\l.exe", arguments="--name x", working_directory="C:\\s",
                  description="d")
    logon = _supervisor_tasks.task_xml(**common)
    assert logon == _supervisor_tasks.task_xml(**common, at_logon=True)  # the host's definition, unchanged
    text = logon[2:].decode("utf-16-le")
    assert "<LogonTrigger>" in text and "<Triggers>" in text
    demand = _supervisor_tasks.task_xml(**common, at_logon=False)[2:].decode("utf-16-le")
    assert "Trigger" not in demand and "<Exec>" in demand and "<AllowStartOnDemand>true" in demand


@pytest.mark.skipif(WINDOWS, reason="Linux refusal")
def test_desktop_tasks_are_registered_on_windows_only():
    with pytest.raises(NotImplementedError):
        supervisor.register_service("x", ["/bin/true"], description="d", at_logon=False, stop_grace=5.0)


# ==========================================================================
# The installer's --register-desktop against fakes (both systems)
# ==========================================================================


class DesktopTasks(FakeTasks):
    """The fake task manager, with the desktop tasks' names and actions."""

    def __init__(self):
        super().__init__()
        self.specs: dict = {}

    def desktop_name(self, role, home):
        return f"\\self-learn\\{role}-" + hashlib.sha256(str(home).encode()).hexdigest()[:16]

    def expected_service(self, name, spec, home):
        env = " ".join(f"--env {k}={v}" for k, v in sorted(spec.environment.items()))
        return ("C:\\venv\\Scripts\\self-learn-supervise.exe",
                f"--name {name} --home {home} --stop-grace {spec.stop_grace:g} {env} -- {' '.join(spec.command)}")

    def register_service(self, name, spec, home):
        self.calls.append(("register-service", name, spec.role, spec.at_logon, home))
        self.specs[name] = spec
        self.definitions[name] = self.expected_service(name, spec, home)


class DesktopRunner(FakeRunner):
    """Also answers the import probe (``python -I -c``) of each environment."""

    def __init__(self):
        super().__init__()
        self.missing: dict[str, list[str]] = {"cli": [], "ui": []}
        self.probe_code = 0
        self.probes: list[tuple[str, list[str]]] = []

    def __call__(self, argv, timeout, env=None):
        if list(argv[1:3]) == ["-I", "-c"]:
            self.calls.append(list(argv))
            self.envs.append(env)
            which = "ui" if "pystray" in argv else "cli"
            self.probes.append((which, list(argv)))
            if self.probe_code:
                return subprocess.CompletedProcess(argv, self.probe_code, "", "Traceback: boom")
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.missing[which]) + "\n", "")
        return super().__call__(argv, timeout, env)


def _desktop_profile(root: Path, monkeypatch) -> Profile:
    p = _new_profile(root, monkeypatch)
    p.tasks = DesktopTasks()
    p.runner = DesktopRunner()
    ui = p.plugin / "ui" / ".venv" / "Scripts"
    for program in (ui / install_windows.TRAY_PROGRAM, ui / "python.exe", p.scripts / "python.exe"):
        program.write_bytes(b"")
    return p


@pytest.fixture
def desk(tmp_path, monkeypatch):
    return _desktop_profile(tmp_path / "Prof ilé", monkeypatch)


def _names(p: Profile) -> dict[str, str]:
    return {role: p.tasks.desktop_name(role, p.ledger) for role in install_windows.DESKTOP_ROLES}


def test_register_desktop_registers_the_ui_on_demand_and_the_tray_at_logon(desk):
    assert desk.run() == 0, desk.out
    assert "skip  no web UI or tray task registered (opt-in: --register-desktop)" in desk.out
    assert desk.tasks.calls == [] and desk.runner.probes == []
    other = "\\self-learn\\tray-someone-else"
    desk.tasks.definitions[other] = ("C:\\x.exe", "x")
    assert desk.run("--register-desktop") == 0, desk.out
    names = _names(desk)
    assert desk.tasks.calls == [("register-service", names["ui"], "ui", False, desk.ledger),
                                ("register-service", names["tray"], "tray", True, desk.ledger)]
    ui, tray = desk.tasks.specs[names["ui"]], desk.tasks.specs[names["tray"]]
    scripts = desk.plugin / "ui" / ".venv" / "Scripts"
    assert ui.command == [str(scripts / "self-learn-ui.exe"), "serve"]
    assert ui.environment == {"SELF_LEARN_UI_IDLE_EXIT_SECONDS": "600"} and ui.stop_grace == 5.0
    assert tray.command == [str(scripts / "self-learn-trayicon.exe")] and tray.environment == {}
    # Both environments were asked whether the desktop extra imports, isolated.
    assert {which for which, _argv in desk.runner.probes} == {"cli", "ui"}
    for which, argv in desk.runner.probes:
        python = (desk.scripts if which == "cli" else scripts) / "python.exe"
        assert argv[:3] == [str(python), "-I", "-c"]
        assert argv[4:] == list(install_windows.DESKTOP_MODULES[which])
    data = desk.manifest_data()
    assert data["plan"]["register_desktop"] is True
    entries = {e["id"]: e for e in data["entries"]}
    for role in ("ui", "tray"):
        assert entries[role] == {"id": role, "kind": "task", "status": "done", "name": names[role],
                                 "command": desk.tasks.specs[names[role]].command}
    # Nothing was started: the UI starts on demand, the tray at logon.
    assert not [c for c in desk.tasks.calls if c[0] == "start"]
    calls = list(desk.tasks.calls)
    assert desk.run() == 0 and desk.tasks.calls == calls, desk.out  # a plain re-install changes nothing
    assert f"ok    {names['ui']} is registered" in desk.out
    assert desk.run("--uninstall") == 0, desk.out
    assert desk.tasks.calls[-2:] == [("unregister", names["tray"]), ("unregister", names["ui"])]
    assert desk.tasks.definitions == {other: ("C:\\x.exe", "x")}
    assert not desk.manifest.exists()


def test_start_starts_only_the_logon_tasks(desk):
    assert desk.run("--register-desktop", "--start") == 0, desk.out
    names = _names(desk)
    assert [c for c in desk.tasks.calls if c[0] == "start"] == [("start", names["tray"])]
    assert desk.run("--register-desktop", "--start") == 0, desk.out  # registered: started again only
    assert [c for c in desk.tasks.calls if c[0] == "start"] == [("start", names["tray"])] * 2
    assert len([c for c in desk.tasks.calls if c[0] == "register-service"]) == 2


def test_a_desktop_task_it_did_not_register_or_that_changed_is_left(desk):
    names = _names(desk)
    desk.tasks.definitions[names["tray"]] = ("C:\\x.exe", "someone else's")
    assert desk.run("--register-desktop") == install_windows.EXIT_LEFT, desk.out
    assert f"left  {names['tray']} was not registered by this installer" in desk.out
    assert [c[2] for c in desk.tasks.calls if c[0] == "register-service"] == ["ui"]
    del desk.tasks.definitions[names["tray"]]
    assert desk.run("--register-desktop") == 0, desk.out
    desk.tasks.definitions[names["ui"]] = ("C:\\venv\\Scripts\\self-learn-supervise.exe", "edited by the person")
    assert desk.run("--uninstall") == install_windows.EXIT_LEFT, desk.out
    assert f"{names['ui']} was changed since the install" in desk.out
    assert desk.tasks.definitions[names["ui"]][1] == "edited by the person"
    assert ("unregister", names["ui"]) not in desk.tasks.calls and ("unregister", names["tray"]) in desk.tasks.calls


@pytest.mark.parametrize("case", ["ui-missing", "cli-missing", "unreadable"])
def test_a_missing_desktop_extra_names_the_exact_commands_and_registers_nothing(desk, case):
    if case == "ui-missing":
        desk.runner.missing["ui"] = ["pystray"]
    elif case == "cli-missing":
        desk.runner.missing["cli"] = ["winrt.windows.ui.notifications"]
    else:
        desk.runner.probe_code = 1
    assert desk.run("--register-desktop") == install_windows.EXIT_REFUSED, desk.out
    out = desk.out
    assert "the desktop extra is not installed" in out and "was not registered" in out
    want = {"ui-missing": [install_windows.UI_SYNC_COMMAND], "cli-missing": [install_windows.SYNC_COMMAND],
            "unreadable": [install_windows.SYNC_COMMAND, install_windows.UI_SYNC_COMMAND]}[case]
    for command in want:
        assert command in out, (command, out)
    assert "uv sync --locked --project plugins\\self-learn\\ui --extra desktop" == install_windows.UI_SYNC_COMMAND
    assert not [c for c in desk.tasks.calls if c[0] == "register-service"]
    assert not {"ui", "tray"} & {e["id"] for e in desk.manifest_data()["entries"]}
    desk.runner.missing = {"cli": [], "ui": []}
    desk.runner.probe_code = 0
    assert desk.run("--repair") == 0, desk.out  # the plan was kept: a repair finishes it
    assert len([c for c in desk.tasks.calls if c[0] == "register-service"]) == 2


def test_desktop_tasks_are_never_touched_while_the_desktop_switch_is_off(desk, monkeypatch):
    assert desk.run("--register-desktop") == 0, desk.out
    names = _names(desk)
    monkeypatch.setitem(capabilities.AVAILABLE, "desktop", False)
    del desk.tasks.definitions[names["tray"]]  # gone: a repair would register it again
    calls = list(desk.tasks.calls)
    assert desk.run("--repair") == install_windows.EXIT_LEFT, desk.out
    assert "not available on Windows yet" in desk.out and desk.tasks.calls == calls
    assert desk.run("--uninstall") == install_windows.EXIT_LEFT, desk.out
    assert desk.tasks.calls == calls
    assert desk.run("--register-desktop") == install_windows.EXIT_REFUSED  # the preflight refuses it
    assert "--register-desktop: the web UI and tray tasks are not available" in desk.out


def test_desktop_options_that_do_not_go_together_are_usage_errors(desk):
    for argv in (["--start"], ["--repair", "--register-desktop"], ["--uninstall", "--register-desktop"]):
        with pytest.raises(SystemExit) as exc:
            desk.run(*argv)
        assert exc.value.code == 2, argv
    assert not desk.writes


def _setup_install_desktop(p: Profile):
    return ("--register-desktop",)


def _setup_install_desktop_start(p: Profile):
    return ("--register-desktop", "--start")


def _setup_repair_desktop_redo(p: Profile):
    assert p.run("--register-desktop") == 0, p.out
    del p.tasks.definitions[p.tasks.desktop_name("tray", p.ledger)]  # the person deleted the tray's task
    return ("--repair",)


def _setup_uninstall_desktop(p: Profile):
    assert p.run("--register-desktop") == 0, p.out
    return ("--uninstall",)


_SCENARIOS = {"install-desktop": _setup_install_desktop, "install-desktop-start": _setup_install_desktop_start,
              "repair-desktop-redo": _setup_repair_desktop_redo, "uninstall-desktop": _setup_uninstall_desktop}


@pytest.mark.parametrize("scenario", sorted(_SCENARIOS))
def test_every_manifest_with_desktop_tasks_is_one_the_installer_accepts(tmp_path, monkeypatch, scenario):
    """A run of *scenario* stopped after each manifest save and at each
    checkpoint in turn (the record written before each task is registered,
    the task registered but not yet confirmed, the task removed but not yet
    dropped): from every such state, install, --repair and --uninstall each
    complete, and a final uninstall leaves no record, no state folder and no
    task this installer registered (a task someone else made survives)."""
    setup = _SCENARIOS[scenario]
    probe = _desktop_profile(tmp_path / "probe", monkeypatch)
    events = _interrupted(probe, monkeypatch, setup(probe), 0)
    assert events, "the scenario writes nothing"
    if scenario.startswith(("install", "repair")):
        assert {"checkpoint task-tray-registered"} <= set(events), events
    if scenario == "install-desktop":
        assert "checkpoint task-ui-registered" in events, events
    if scenario.startswith("uninstall"):
        assert {"checkpoint task-ui-unregistered", "checkpoint task-tray-unregistered"} <= set(events), events
    for crash_at in range(1, len(events) + 1):
        for then in ("install", "repair", "uninstall"):
            p = _desktop_profile(tmp_path / f"{crash_at}-{then}", monkeypatch)
            foreign = "\\self-learn\\ui-not-this-installers"
            p.tasks.definitions[foreign] = ("C:\\x.exe", "x")
            _interrupted(p, monkeypatch, setup(p), crash_at)
            _completes(p, *{"install": (), "repair": ("--repair",), "uninstall": ("--uninstall",)}[then])
            _completes(p, "--uninstall")
            where = (scenario, crash_at, events[crash_at - 1], then)
            assert not os.path.lexists(p.manifest), where
            assert not (p.local / "self-learn").exists(), where
            assert p.tasks.definitions == {foreign: ("C:\\x.exe", "x")}, where


def test_a_manifest_from_before_register_desktop_is_accepted_and_kept_current(desk):
    """The installer build before this one wrote a plan without
    ``register_desktop`` and synced the UI without its extra: such a
    manifest loads, and the next run records both the current way."""
    assert desk.run() == 0, desk.out
    data = desk.manifest_data()
    del data["plan"]["register_desktop"]
    uv = next(e for e in data["entries"] if e["id"] == "uv:ui")
    uv["args"] = uv["args"][:-2]
    desk.manifest.write_text(json.dumps(data), encoding="utf-8")
    assert install_windows.Manifest.validate(data, desk.ctx()) is None
    assert desk.run() == 0, desk.out
    fresh = desk.manifest_data()
    assert fresh["plan"]["register_desktop"] is False
    assert next(e for e in fresh["entries"] if e["id"] == "uv:ui")["args"][-2:] == ["--extra", "desktop"]


@pytest.mark.parametrize("forgery", ["tray-command-elsewhere", "ui-name-of-another-ledger", "plan-unknown-key",
                                     "plan-not-bool"])
def test_a_desktop_record_this_installer_did_not_write_is_refused(desk, forgery):
    assert desk.run("--register-desktop") == 0, desk.out
    data = desk.manifest_data()
    entries = {e["id"]: e for e in data["entries"]}
    if forgery == "tray-command-elsewhere":
        entries["tray"]["command"] = ["C:\\elsewhere\\evil.exe"]
    elif forgery == "ui-name-of-another-ledger":
        entries["ui"]["name"] = "\\self-learn\\ui-0000000000000000"
    elif forgery == "plan-unknown-key":
        data["plan"]["register_everything"] = True
    else:
        data["plan"]["register_desktop"] = "yes"
    desk.manifest.write_text(json.dumps(data), encoding="utf-8")
    before = desk.snapshot()
    calls = list(desk.tasks.calls)
    assert desk.run("--uninstall") == install_windows.EXIT_REFUSED, desk.out
    assert "nothing was changed" in desk.out and "To recover by hand" in desk.out
    assert "\\self-learn\\tray-* task you registered with --register-desktop" in desk.out
    assert desk.tasks.calls == calls and desk.snapshot() == before


# ==========================================================================
# The doctor's and --selftest's desktop rows (both systems, task state faked)
# ==========================================================================


def _status(state, raw=None, last=None):
    return supervisor.ServiceStatus(state, raw or {"missing": "missing", "running": "Running"}.get(state, "Ready"),
                                    last)


@pytest.mark.parametrize("ui, tray, doctor, selftest, words", [
    ("missing", "missing", "SKIP", "PASS", "no web UI or tray task is registered for this ledger"),
    ("stopped", "running", "PASS", "PASS", "the web UI task UI is registered and not running (the opener "
                                           "starts it when a page is opened); the tray task TRAY is "
                                           "registered and running"),
    ("running", "missing", "PASS", "PASS", "the web UI task UI is registered and running; the tray task is "
                                           "not registered"),
    ("stopped", "stopped", "PASS", "PASS", "the tray task TRAY is registered and not running (Ready, last "
                                           "result 0; it starts at logon)"),
    ("stopped", "failed", "FAIL", "FAIL", "the tray task TRAY is registered and gave up (Ready, last result 70)"),
    ("unknown", "running", "WARN", "UNMEASURED", "could not ask Task Scheduler about the web UI task (query "
                                                 "failed: timed out)"),
    ("raises", "running", "WARN", "UNMEASURED", "could not ask Task Scheduler about the web UI task "
                                                "(RuntimeError: gone)"),
], ids=["none", "ui-stopped-tray-running", "ui-running-no-tray", "both-stopped", "tray-gave-up", "unknown",
        "raises"])
def test_the_desktop_rows_report_each_task_state(monkeypatch, ui, tray, doctor, selftest, words):
    monkeypatch.setattr(_desktop_windows, "task_names", lambda home: {"ui": "UI", "tray": "TRAY"})
    states = {"UI": ui, "TRAY": tray}
    asked: list = []

    def status(name, *, timeout):
        asked.append((name, timeout))
        state = states[name]
        if state == "raises":
            raise RuntimeError("gone")
        if state == "unknown":
            return supervisor.ServiceStatus("unknown", "query failed: timed out", None)
        return _status(state, last={"stopped": 0, "failed": 70}.get(state))

    monkeypatch.setattr(supervisor, "status", status)
    verdict, detail = _desktop_windows.doctor_row("H")
    assert verdict == doctor and words in detail, detail
    assert _desktop_windows.selftest_row("H")[0] == selftest
    assert asked and all(t == _desktop_windows.STATUS_SECS for _n, t in asked)


def test_the_doctor_ui_row_on_windows_reads_the_tasks_and_follows_the_switch(monkeypatch):
    from test_windows_serve import _NtOs

    monkeypatch.setattr(provider, "os", _NtOs())
    monkeypatch.setattr(_desktop_windows, "doctor_row", lambda home=None: ("PASS", "the two tasks, read"))
    row = provider._ui_row()
    assert (row.name, row.verdict, row.detail) == ("ui", "PASS", "the two tasks, read")
    monkeypatch.setitem(capabilities.AVAILABLE, "desktop", False)  # the rollback profile
    row = provider._ui_row()
    assert (row.verdict, row.detail) == ("SKIP", "not installed: the web UI service is not available on this "
                                         "machine yet")


# ==========================================================================
# Windows: every inbox verb through the CLI, with a stand-in Claude Code
# ==========================================================================


def run(capsys, *argv: str) -> tuple[int, str, str]:
    capsys.readouterr()
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    """A scratch ledger with one overseer ask that needs the person (a change
    to their system), in the person's own shell."""
    from support import make_home
    from test_windows_attention import _ask, _index

    for marker in settings.AGENT_CALLER_MARKERS:
        monkeypatch.delenv(marker, raising=False)
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
                 "CLAUDE_CODE_SESSION_ID", "SELF_LEARN_RUN_JOB"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    home = make_home(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    _index(home, [_ask("q-restart-daemon", "Restart the daemon now?")])
    return home


def _claim_from_inside(item_id: str) -> list[str]:
    """What the stand-in session runs: the unmodified CLI, no gate opened."""
    return [sys.executable, "-c", "import sys\nfrom self_learn import cli\n"
            f"sys.exit(cli.main(['attention', 'claim', {item_id!r}, '--session', 'sess-standin']))\n"]


def _session(tmp_path: Path, name: str, item_id: str, monkeypatch) -> Path:
    from test_windows_attention import _child_env, _claude_exe, _use_standin

    out = tmp_path / f"{name}-out"
    exe = _claude_exe(tmp_path / f"{name}-bin", out, mode="session", claim=_claim_from_inside(item_id),
                      env=_child_env())
    _use_standin(monkeypatch, exe, wt=False)
    return out


def _claimed(out: Path, pins) -> None:
    from test_windows_attention import _wait_for

    tool = json.loads(_wait_for(lambda: (out / "tool.json").is_file() and (out / "tool.json").read_text(),
                                60, "the claim from inside the session"))
    pins.child(tool["tool"])
    pins.child(tool["sleeper"])
    assert tool["code"] == 0, (out / "claim.out").read_text(errors="replace")


def _pin_run(home: Path, item_id: str, pins) -> dict:
    record = attention._run_record(home, item_id)  # noqa: SLF001
    assert record is not None and record["terminal"] in ("console", "wt"), record
    pins.run(record)
    pins.record(record["holder"])
    pins.record(record["session"])
    return record


def _state(capsys) -> dict:
    code, out, err = run(capsys, "attention", "--json")
    assert code == 0, err
    return json.loads(out)


@windows
def test_windows_the_inbox_verbs_run_through_the_cli(inbox, tmp_path, monkeypatch, capsys, pins):
    from self_learn import attention_answers as answers

    home = inbox
    doc = _state(capsys)
    assert doc["state"] == "needs-you" and doc["error"] is None
    ask = next(i for i in doc["items"] if i["subject"] == "q-restart-daemon")
    code, out, _err = run(capsys, "attention")
    assert code == 0 and doc["tooltip"] in out and f"[needs-you] {ask['id']}" in out, out
    code, out, err = run(capsys, "attention", "packet", ask["id"], "--json")
    assert code == 0 and json.loads(out)["item"]["id"] == ask["id"], (out, err)

    # The person approves: the answer opens a session, which claims the work
    # from inside its own job through the CLI.
    approved_id = attention.item_id("approved.pending", ask["subject"])
    first = _session(tmp_path, "first", approved_id, monkeypatch)
    code, out, err = run(capsys, "attention", "answer", ask["id"], "--option", "opt-yes", "--json")
    assert code == 0, err
    result = json.loads(out.strip().splitlines()[-1])
    assert result["state"] == "running" and result["run"]["exit"] == answers.EXIT_OK, result
    _pin_run(home, approved_id, pins)
    _claimed(first, pins)
    listed = next(i for i in _state(capsys)["items"] if i["id"] == approved_id)
    assert listed["state"] == "running" and listed["run"]["claimed_by"] == "sess-standin"

    code, out, err = run(capsys, "attention", "stop", approved_id)
    assert (code, out.strip()) == (0, answers.STOPPED_MESSAGE), err
    listed = next(i for i in _state(capsys)["items"] if i["id"] == approved_id)
    assert listed["state"] == "approved" and listed["run"] is None

    # "Run it now": a second session, claimed again, and closed by `done`.
    second = _session(tmp_path, "second", approved_id, monkeypatch)
    code, out, err = run(capsys, "attention", "run", approved_id, "--json")
    assert code == 0 and json.loads(out)["exit"] == answers.EXIT_OK, (out, err)
    _pin_run(home, approved_id, pins)
    _claimed(second, pins)
    code, out, err = run(capsys, "attention", "done", approved_id, "--note", "restarted it", "--session",
                         "sess-standin")
    assert code == 0 and "attention done:" in out, err

    doc = _state(capsys)
    assert doc["state"] == "new", doc["tooltip"]
    done = next(i for i in doc["items"] if i["kind"] == "decided.approved-done")
    code, out, err = run(capsys, "attention", "undo", done["id"])
    assert code == answers.EXIT_REFUSED and "attention undo" in err, (out, err)  # no one-step inverse
    code, out, err = run(capsys, "attention", "seen", done["id"])
    assert (code, out.strip()) == (0, "attention seen: 1 item(s) marked"), err
    assert _state(capsys)["state"] == "idle"
    head = subprocess.run(["git", "-C", str(home), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
    code, out, err = run(capsys, "attention", "feedback", done["id"], "--wanted", "silent")
    assert code == 0 and f"on {done['id']}" in out, err
    after = subprocess.run(["git", "-C", str(home), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
    assert after != head and (home / "attention" / "feedback.jsonl").is_file()
    assert not [i for i in _state(capsys)["items"] if i["id"] == done["id"]]  # its kind is silent now


@windows
def test_windows_check_login_runs_with_the_fake_sdk(ledger, capsys):
    """The login check through the CLI: one fake model turn, and the login
    is recorded (it ends a login hold)."""
    from self_learn import ask
    from test_windows_sdk_e2e import Actor

    code, out, err = run(capsys, "attention", "check-login")
    assert code == 0, (out, err)
    assert Actor.calls == ["Reply with OK."]
    assert ask.login_ok_path(ledger.ledger).is_file()


@windows
def test_windows_the_login_hold_popup_starts_its_helper_which_logs_and_fails_quietly(inbox, monkeypatch):
    """The host's login-hold notice (``serve._notify_due_hold``, the one
    popup left) starts the notification helper detached and returns at once;
    the helper writes its one log line (shown, or skipped with no
    notification service or extra) and never raises into the host."""
    from self_learn import notify_desktop, serve

    monkeypatch.delenv("SELF_LEARN_NO_NOTIFY", raising=False)
    log = notify_desktop.log_path()
    assert not log.exists()
    started = time.monotonic()
    cause = "Failed to authenticate: OAuth session expired and could not be refreshed"
    from self_learn.overseer import notify as overseer_notify

    assert overseer_notify.hold_kind(cause) == overseer_notify.POPUP_KIND  # control: a login hold pops up
    serve._notify_due_hold(inbox, "overseer", cause)
    assert time.monotonic() - started < 3.0, "the sender waited for its helper"
    deadline = time.monotonic() + 30
    while not (log.is_file() and log.read_text(encoding="utf-8").strip()):
        assert time.monotonic() < deadline, "the helper never logged"
        time.sleep(0.2)
    line = log.read_text(encoding="utf-8").strip().splitlines()[-1]
    assert "notify: " in line, line
    print("helper:", line)


@windows
@scheduler
def test_windows_fix_restarts_a_real_host_task_through_the_cli(inbox, tmp_path, capsys, pins):
    """"Restart self-learn" on the "host has stopped" item, through the CLI:
    a registered host task with no heartbeat is restarted by Task Scheduler.
    The task is this test's own (checked absent first, its action checked
    again before it is removed)."""
    from test_windows_attention import _BASE, _HOST, _wait_for

    home = inbox
    name = supervisor.host_name(home)
    assert _supervisor_tasks.query(name) is None, f"{name} exists before the test; refusing to touch it"
    host = tmp_path / "host.py"
    host.write_text(_HOST, encoding="utf-8")
    out = tmp_path / "host-out"
    command = [_BASE, str(host), str(out)]
    supervisor.register(name, command, description="self-learn desktop e2e host", home=home)
    try:
        item = next(i for i in _state(capsys)["items"] if i["kind"] == "broken.host")
        code, said, err = run(capsys, "attention", "fix", item["id"], "--option", "opt-restart")
        assert code == 0 and said.strip() == f"{name} restarted; the item ends when its heartbeat is fresh again", err
        started = _wait_for(lambda: sorted(out.glob("pid-*")), 30, "the restarted host")
        pins.child(int(started[0].name.split("-")[1]))
        assert supervisor.status(name).state == "running"
    finally:
        _remove_own_task(name, command, home)


def _remove_own_task(name: str, command: list[str], home: Path, **options) -> None:
    """End and delete *name* only while its action is the one this test
    registered (read through Task Scheduler's own interface)."""
    errors = []
    try:
        found = _supervisor_tasks.query(name)
        if found is not None and not isinstance(found, _supervisor_tasks.QueryFailed):
            expected = _supervisor_tasks.action_for(name, command, Path(os.path.abspath(home)), **options)[:2]
            live = _supervisor_tasks.task_action(name)
            if isinstance(live, _supervisor_tasks.QueryFailed) or live is None or \
                    (os.path.normcase(live[0]), live[1]) != (os.path.normcase(expected[0]), expected[1]):
                errors.append(f"{name} is not this test's task ({live}); left alone")
            else:
                if found[0] in _supervisor_tasks.RUNNING_STATES:
                    _supervisor_tasks.end(name, timeout=30)
                _supervisor_tasks._schtasks("/Delete", name, ["/TN", name, "/F"], 30)
                if _supervisor_tasks.query(name) is not None:
                    errors.append(f"{name} is still registered")
    except Exception as exc:  # noqa: BLE001 -- every step is tried
        errors.append(f"{name}: {exc}")
    assert not errors, "cleanup failed: " + "; ".join(errors)


_ON_DEMAND = r"""
import json, os, sys, time
out = sys.argv[1]
os.makedirs(out, exist_ok=True)
tmp = os.path.join(out, "seen.tmp")
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump({"pid": os.getpid(), "idle": os.environ.get("SELF_LEARN_UI_IDLE_EXIT_SECONDS"),
               "home": os.environ.get("SELF_LEARN_HOME")}, fh)
os.replace(tmp, os.path.join(out, "seen.json"))
time.sleep(600)
"""


def _task_xml(name: str) -> str:
    done = subprocess.run([_supervisor_tasks.schtasks_exe(), "/Query", "/XML", "/TN", name], capture_output=True,
                          timeout=30)
    assert done.returncode == 0, done.stderr
    raw = done.stdout
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    return raw.decode("utf-16-le" if b"\x00" in raw else "utf-8", "replace")


@windows
@scheduler
def test_windows_a_desktop_task_runs_on_demand_with_its_variables_and_stops_within_its_grace(inbox, tmp_path, pins):
    """The web UI's kind of task, through the facade: no logon trigger, so it
    runs only when started; its command sees the variable the launcher sets
    for it; a stop request ends it within the short grace, not the host's
    90 s. The command is a stand-in that ignores the stop event, as the UI
    server does."""
    from test_windows_attention import _BASE, _wait_for

    home = inbox
    name = _supervisor_tasks.ui_name(home)
    assert _supervisor_tasks.query(name) is None, f"{name} exists before the test; refusing to touch it"
    script = tmp_path / "on_demand.py"
    script.write_text(_ON_DEMAND, encoding="utf-8")
    out = tmp_path / "on-demand-out"
    command = [_BASE, str(script), str(out)]
    env = {"SELF_LEARN_UI_IDLE_EXIT_SECONDS": "600"}
    supervisor.register_service(name, command, description="self-learn desktop e2e on-demand task",
                                at_logon=False, stop_grace=install_windows.DESKTOP_STOP_GRACE_S,
                                environment=env, home=home)
    try:
        xml = _task_xml(name)
        assert "LogonTrigger" not in xml and "<Exec>" in xml, xml
        assert supervisor.status(name).state == "stopped"
        supervisor.start(name)
        seen = json.loads(_wait_for(lambda: (out / "seen.json").is_file() and (out / "seen.json").read_text(),
                                    30, "the on-demand command"))
        child = pins.child(seen["pid"])
        assert seen["idle"] == "600" and os.path.samefile(seen["home"], home), seen
        assert supervisor.status(name).state == "running"
        began = time.monotonic()
        supervisor.stop(name)
        took = time.monotonic() - began
        assert supervisor.status(name).state == "stopped" and not child.alive()
        assert took < install_windows.DESKTOP_STOP_GRACE_S + 15, f"the stop took {took:.1f} s"
        print(f"stopped in {took:.1f} s")
    finally:
        _remove_own_task(name, command, home, stop_grace=install_windows.DESKTOP_STOP_GRACE_S, environment=env)


@windows
@scheduler
def test_windows_register_desktop_creates_both_tasks_and_uninstall_removes_only_its_own(desk, monkeypatch):
    """The real installer against the real Task Scheduler (the scratch
    profile otherwise): both tasks registered with the actions it computes,
    the UI's without a logon trigger and the tray's with one; the doctor and
    the selftest read them as registered and not running; the uninstall
    removes both. The commands are the real UI environment's programs, and
    the desktop extra is checked in the real environments."""
    real = install_windows.SupervisorTasks()
    scripts = PLUGIN / "ui" / ".venv" / "Scripts"
    specs = install_windows.desktop_specs
    monkeypatch.setattr(install_windows, "desktop_specs", lambda ctx: specs(replace(ctx, plugin=PLUGIN)))
    check = install_windows.desktop_extra_problems
    monkeypatch.setattr(install_windows, "desktop_extra_problems", lambda ctx: check(replace(
        ctx, plugin=PLUGIN, run=lambda argv, timeout, env=None: subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout))))
    names = {role: real.desktop_name(role, desk.ledger) for role in install_windows.DESKTOP_ROLES}
    for name in names.values():
        assert _supervisor_tasks.query(name) is None, f"{name} exists before the test; refusing to touch it"
    assert (scripts / install_windows.TRAY_PROGRAM).is_file(), "run uv sync --extra desktop for the UI"
    desk.processes_ok = True  # schtasks.exe and the import probes
    created = False
    try:
        code = desk.run("--register-desktop", tasks=real)
        created = True
        assert code == 0, desk.out
        live_specs = specs(replace(desk.ctx(tasks=real), plugin=PLUGIN))
        for role, name in names.items():
            assert real.definition(name) == real.expected_service(name, live_specs[role], desk.ledger), role
            assert supervisor.status(name).state == "stopped", role
        assert "LogonTrigger" not in _task_xml(names["ui"]) and "LogonTrigger" in _task_xml(names["tray"])
        monkeypatch.setenv("SELF_LEARN_HOME", str(desk.ledger))
        verdict, detail = _desktop_windows.doctor_row(desk.ledger)
        assert verdict == "PASS" and "registered and not running" in detail and names["tray"] in detail, detail
        assert _desktop_windows.selftest_row(desk.ledger)[0] == "PASS"
        assert desk.run("--uninstall", tasks=real) == 0, desk.out
        assert all(_supervisor_tasks.query(name) is None for name in names.values())
        created = False
    finally:
        if created:
            for role, name in names.items():
                spec = specs(replace(desk.ctx(tasks=real), plugin=PLUGIN))[role]
                _remove_own_task(name, spec.command, desk.ledger, stop_grace=spec.stop_grace,
                                 environment=spec.environment)


# The fixtures the Windows tests above share, by name.
from test_windows_attention import pins  # noqa: E402,F401
from test_windows_sdk_e2e import ledger  # noqa: E402,F401
