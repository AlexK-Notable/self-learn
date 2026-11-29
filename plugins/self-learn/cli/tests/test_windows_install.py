"""The native Windows installer, ``self-learn-install`` (lane w9-install).

Every run here points at a scratch profile: ``USERPROFILE``/``HOME``,
``APPDATA``, ``LOCALAPPDATA``, ``TEMP``, ``SELF_LEARN_HOME``,
``XDG_CACHE_HOME`` and the Claude folder (``CLAUDE_CONFIG_DIR`` and
``SELF_LEARN_CLAUDE_DIR``), all under one root whose name has a space and a
non-ASCII letter, and at a scratch copy of a minimal checkout: the junction
targets are marked scratch folders, never this checkout's own, so a
regression in removal cannot reach real files. An audit hook records every
file-system and registry write the installer makes, and each test asserts
that every one lands inside that root.

``uv`` is a stand-in runner (``uv sync`` is not the subject), ``claude.exe``
an empty stand-in file (the search only looks), and the PATH and the task
scheduler are fakes, except in Windows tests that use the real ones: the
checks against the runner's real Git and uv, the observer programs' exit
status, and (on the CI runner only, ``GITHUB_ACTIONS=true``) the registry
under a scratch key and a real Task Scheduler task that the test proves it
created before it removes it.

On Linux the same steps run (the links facade makes symbolic links where
Windows makes junctions); only the entry point refuses there.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import sysconfig
import tempfile
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

from self_learn import hook_activation, install_windows, provider  # noqa: F401 - imported before any audit
from self_learn.primitives import capabilities, fsops, links, locks, supervisor  # noqa: F401

if os.name == "nt":  # every module a run loads lazily, loaded before the audit starts
    from self_learn.primitives import _fsops_windows, _links_windows, _supervisor_tasks  # noqa: F401

WINDOWS = os.name == "nt"
LINUX = sys.platform.startswith("linux")
windows = pytest.mark.skipif(not WINDOWS, reason="native Windows installer")
linux = pytest.mark.skipif(not LINUX, reason="Linux entry point")
ON_CI = os.environ.get("GITHUB_ACTIONS") == "true"
ci_only = pytest.mark.skipif(not (WINDOWS and ON_CI),
                             reason="changes the real registry or Task Scheduler: the CI runner only")

PLUGIN = Path(__file__).resolve().parents[2]


# ======================================================= the write audit

_RECORDERS: list[list] = []
_FILE_EVENTS = {"os.mkdir": 0, "os.rmdir": 0, "os.remove": 0, "os.rename": (0, 1), "os.symlink": 1,
                "os.link": (0, 1), "os.chmod": 0, "os.truncate": 0, "os.utime": 0, "shutil.rmtree": 0,
                "shutil.move": (0, 1), "shutil.copyfile": 1}
_REGISTRY_EVENTS = ("winreg.SetValue", "winreg.DeleteValue", "winreg.CreateKey", "winreg.DeleteKey")
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC


def _audit(event, args):
    if not _RECORDERS:
        return
    try:
        paths = []
        if event == "open":
            path, mode, flags = args
            writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
                mode is None and isinstance(flags, int) and flags & _WRITE_FLAGS)
            if writing:
                paths = [path]
        elif event in _FILE_EVENTS:
            index = _FILE_EVENTS[event]
            paths = [args[i] for i in (index if isinstance(index, tuple) else (index,))]
        elif event in _REGISTRY_EVENTS:
            for recorder in _RECORDERS:
                recorder.append((event, repr(args[:2])))
            return
        for path in paths:
            # Bytecode the interpreter caches beside a module it imports for
            # the first time is not the installer's write.
            if isinstance(path, (str, bytes, os.PathLike)) and "__pycache__" not in os.fsdecode(path):
                for recorder in _RECORDERS:
                    recorder.append((event, os.path.abspath(os.fsdecode(path))))
    except Exception:  # noqa: BLE001 - an audit hook must never raise
        pass


sys.addaudithook(_audit)


def _inside(path: str, root: Path) -> bool:
    here = os.path.normcase(os.path.abspath(path))
    top = os.path.normcase(os.path.abspath(root))
    return here == top or here.startswith(top + os.sep)


# =========================================================== the profile


class FakeRunner:
    """Answers ``git --version``, ``uv sync --check`` and ``uv sync``;
    records every call and the environment it was given."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.envs: list[dict | None] = []
        self.git_version = "git version 2.47.1.windows.1\n"
        self.check_code = 0
        self.sync_code = 0
        self.on_sync = None

    def __call__(self, argv, timeout, env=None):
        self.calls.append(list(argv))
        self.envs.append(env)
        if list(argv[1:]) == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, self.git_version, "")
        if "--check" in argv:
            out = {0: "Checked 41 packages", 1: "The environment is outdated; run `uv sync`",
                   2: "error: unexpected argument '--check' found"}[self.check_code]
            return subprocess.CompletedProcess(argv, self.check_code, "", out)
        if self.on_sync is not None:
            self.on_sync()
        return subprocess.CompletedProcess(argv, self.sync_code, "Resolved 41 packages\nAudited 39 packages\n", "")

    @property
    def syncs(self):
        return [c for c in self.calls if c[1:2] == ["sync"] and "--check" not in c]

    @property
    def uv_calls(self):
        return [c for c in self.calls if c[1:2] == ["sync"]]


class FakeEnv:
    def __init__(self, value=None, kind=None, machine=0):
        self.value, self.kind = value, kind
        self.machine = machine
        self.writes: list = []

    def read(self):
        return self.value, self.kind

    def store(self, value, kind):
        self.value, self.kind = value, kind
        self.writes.append((value, kind))

    def delete(self):
        self.value = self.kind = None
        self.writes.append(None)

    def announce(self):
        return None

    def machine_length(self):
        return self.machine


class FakeTasks:
    def __init__(self):
        self.definitions: dict[str, tuple[str, str]] = {}
        self.calls: list = []

    def name(self, home):
        return "\\self-learn\\host-" + hashlib.sha256(str(home).encode()).hexdigest()[:16]

    def definition(self, name):
        return self.definitions.get(name)

    def expected(self, name, command, home):
        return "C:\\venv\\Scripts\\self-learn-supervise.exe", f"--name {name} --home {home} -- {' '.join(command)}"

    def register(self, name, command, home):
        self.calls.append(("register", name, command, home))
        self.definitions[name] = self.expected(name, command, home)

    def start(self, name):
        self.calls.append(("start", name))

    def unregister(self, name):
        self.calls.append(("unregister", name))
        self.definitions.pop(name, None)


def make_checkout(root: Path) -> Path:
    """A minimal checkout: the plugin folder's skill, commands, both
    projects with their lockfiles, and the programs uv would have made."""
    plugin = root / "plugins" / "self-learn"
    (plugin / "skills" / "self-learn" / "references").mkdir(parents=True)
    (plugin / "skills" / "self-learn" / "SKILL.md").write_text("scratch skill marker\n", encoding="utf-8")
    (plugin / "skills" / "self-learn" / "references" / "routing-doctrine.md").write_text("x\n", encoding="utf-8")
    (plugin / "commands").mkdir()
    (plugin / "commands" / "teach.md").write_text("scratch command marker\n", encoding="utf-8")
    for project in ("cli", "ui"):
        (plugin / project).mkdir()
        (plugin / project / "pyproject.toml").write_text(f'[project]\nname = "self-learn-{project}"\n', encoding="utf-8")
        (plugin / project / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (plugin / "cli" / ".venv" / "Scripts").mkdir(parents=True)
    for program in ("self-learn.exe", "self-learn-hook.exe", "self-learn-supervise.exe"):
        (plugin / "cli" / ".venv" / "Scripts" / program).write_bytes(b"")
    (plugin / "ui" / ".venv" / "Scripts").mkdir(parents=True)
    (plugin / "ui" / ".venv" / "Scripts" / "self-learn-ui.exe").write_bytes(b"")
    return plugin


class Profile:
    def __init__(self, root: Path):
        self.root = root
        self.user = root / "user"
        self.claude = self.user / ".claude"
        self.settings = self.claude / "settings.json"
        self.local = self.user / "AppData" / "Local"
        self.state = self.local / "self-learn" / "install"
        self.ledger = root / "ledger"
        self.tools = root / "tools"
        self.plugin = make_checkout(root / "checkout")
        self.scripts = self.plugin / "cli" / ".venv" / "Scripts"
        self.lines: list[str] = []
        self.runner = FakeRunner()
        self.env = FakeEnv()
        self.tasks = FakeTasks()
        self.writes: list = []
        self.checkpoints: dict = {}

    def checkpoint(self, where):
        action = self.checkpoints.get(where)
        if action is not None:
            action()

    def ctx(self, **changes):
        base = install_windows.default_context()
        fields = dict(
            plugin=self.plugin, running_prefix=self.plugin / "cli" / ".venv",
            uv=str(self.tools / "uv.exe"), uv_problem=None, git=str(self.tools / "git.exe"), git_problem=None,
            run=self.runner, user_env=self.env, tasks=self.tasks, python=(3, 12), bits64=True,
            out=self.lines.append, checkpoint=self.checkpoint,
        )
        fields.update(changes)
        return replace(base, **fields)

    def run(self, *argv, **changes):
        """The installer, with every write it makes recorded."""
        self.lines.clear()
        recorder: list = []
        _RECORDERS.append(recorder)
        try:
            code = install_windows.execute(list(argv), self.ctx(**changes))
        finally:
            _RECORDERS.remove(recorder)
        self.writes.extend(recorder)
        outside = [w for w in recorder if w[0] not in _REGISTRY_EVENTS and not _inside(w[1], self.root)]
        assert not outside, f"writes outside the scratch profile: {outside}"
        return code

    @property
    def out(self):
        return "\n".join(self.lines)

    @property
    def manifest(self) -> Path:
        found = sorted(self.state.glob("checkout-*.json")) if self.state.is_dir() else []
        assert len(found) <= 1, found
        return found[0] if found else self.state / "checkout-none.json"

    def manifest_data(self):
        return json.loads(self.manifest.read_text(encoding="utf-8"))

    def snapshot(self):
        """Every entry under the root but the per-user lock's cache folder:
        links with their stored target, folders, and files with their
        bytes' digest."""
        found = {}

        def walk(folder: Path):
            for entry in sorted(os.scandir(folder), key=lambda e: e.name):
                path = Path(entry.path)
                rel = path.relative_to(self.root).as_posix()
                if rel == "cache":
                    continue
                if fsops.is_link(path):
                    found[rel] = ("link", links.read_target(path) if links.is_managed(path) else "?")
                elif entry.is_dir(follow_symlinks=False):
                    found[rel] = ("dir",)
                    walk(path)
                else:
                    found[rel] = ("file", hashlib.sha256(path.read_bytes()).hexdigest())

        walk(self.root)
        return found

    def settings_data(self):
        return json.loads(self.settings.read_bytes().decode("utf-8-sig"))

    def write_settings(self, data):
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        self.settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


@pytest.fixture
def profile(tmp_path, monkeypatch):
    root = tmp_path / "Prof ilé"
    root.mkdir()
    p = Profile(root)
    for name, value in (("USERPROFILE", p.user), ("HOME", p.user), ("APPDATA", p.user / "AppData" / "Roaming"),
                        ("LOCALAPPDATA", p.local), ("SELF_LEARN_HOME", p.ledger),
                        ("XDG_CACHE_HOME", root / "cache"), ("CLAUDE_CONFIG_DIR", p.claude),
                        ("SELF_LEARN_CLAUDE_DIR", p.claude), ("TEMP", root / "temp"), ("TMP", root / "temp")):
        monkeypatch.setenv(name, str(value))
    monkeypatch.setenv("UV_PROJECT_ENVIRONMENT", str(root / "elsewhere"))  # stripped from every uv child
    (root / "temp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root / "temp"))  # the temporary folder is the profile's too
    (p.user / ".local" / "bin").mkdir(parents=True)
    (p.user / ".local" / "bin" / "claude.exe").write_bytes(b"")
    (p.user / "AppData" / "Roaming").mkdir(parents=True)
    p.local.mkdir(parents=True)
    p.tools.mkdir()
    for tool in ("uv.exe", "git.exe"):
        (p.tools / tool).write_bytes(b"")
    return p


def _program(p: Profile) -> str:
    return str(p.scripts / "self-learn-hook.exe")


def _observers(data: dict) -> list[tuple[str, object, dict]]:
    """Every handler that runs self-learn-hook, with its event and matcher."""
    found = []
    for event, items in (data.get("hooks") or {}).items():
        for item in items:
            for handler in item.get("hooks") or []:
                if "self-learn-hook" in str(handler.get("command")):
                    found.append((event, item.get("matcher"), handler))
    return found


def _expected(p: Profile) -> list[tuple[str, object, dict]]:
    return [
        ("SessionStart", "", {"type": "command", "command": _program(p), "args": ["session-start"]}),
        ("PostToolUse", "Read", {"type": "command", "command": _program(p), "args": ["read-observed"],
                                 "timeout": 5}),
    ]


UNRELATED = {
    "model": "opus",
    "hooks": {
        "SessionStart": [{"matcher": "startup", "hooks": [{"type": "command", "command": "C:\\tools\\greet.exe"}]}],
        "PostToolUse": [{"matcher": "Read", "hooks": [{"type": "command", "command": "C:\\tools\\audit.exe",
                                                       "args": ["--read"]}]}],
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "C:\\tools\\guard.exe"}]}],
    },
}


def _unrelated_bytes(crlf: bool = True, bom: bool = True) -> bytes:
    text = json.dumps(UNRELATED, indent=2) + "\n"
    if crlf:
        text = text.replace("\n", "\r\n")
    return (b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8")


def _drop_session_start(p: Profile):
    data = p.settings_data()
    data["hooks"]["SessionStart"] = [i for i in data["hooks"]["SessionStart"]
                                     if not any("self-learn-hook" in str(h.get("command")) for h in i["hooks"])]
    if not data["hooks"]["SessionStart"]:
        del data["hooks"]["SessionStart"]
    p.write_settings(data)


def _open_host_gate(monkeypatch):
    monkeypatch.setitem(capabilities.AVAILABLE, "background", True)
    monkeypatch.setitem(capabilities.AVAILABLE, "supervisor", True)


# ================================================ both systems: the steps


def test_dry_run_prints_every_step_and_changes_nothing(profile):
    profile.claude.mkdir()
    profile.settings.write_bytes(_unrelated_bytes())
    before = profile.snapshot()
    code = profile.run("--dry-run", "--add-to-path")
    assert code == 0, profile.out
    assert profile.snapshot() == before
    assert not profile.writes, profile.writes
    assert profile.runner.uv_calls == [], "a dry run runs no uv sync of any kind"
    assert profile.env.writes == [] and profile.tasks.calls == []
    assert not (profile.root / "cache").exists(), "a dry run takes no lock"
    out = profile.out
    for line in ("[dry] sync", "[dry] link  ", f"skills{os.sep}self-learn", f"commands{os.sep}self-learn",
                 "add   SessionStart session-start", "add   PostToolUse read-observed",
                 "[dry] write", "[dry] add   ", "skip  no task registered", "dry run: nothing was changed"):
        assert line in out, (line, out)


def test_install_places_the_links_the_hooks_and_the_manifest(profile):
    code = profile.run()
    assert code == 0, profile.out
    for link, target in ((profile.claude / "skills" / "self-learn", profile.plugin / "skills" / "self-learn"),
                         (profile.claude / "commands" / "self-learn", profile.plugin / "commands")):
        assert links.is_managed(link) and install_windows._same_path(links.read_target(link), target)
    assert (profile.claude / "skills" / "self-learn" / "SKILL.md").read_text(encoding="utf-8") == "scratch skill marker\n"
    assert (profile.claude / "commands" / "self-learn" / "teach.md").is_file()
    assert _observers(profile.settings_data()) == _expected(profile)
    uv = str(profile.tools / "uv.exe")
    assert profile.runner.uv_calls == [
        [uv, "sync", "--locked", "--check", "--project", str(profile.plugin / "cli"), "--extra", "desktop"],
        [uv, "sync", "--locked", "--project", str(profile.plugin / "ui")],
    ], "the CLI environment is checked, never synced; only the UI is synced"
    for env in profile.runner.envs[1:]:
        assert env is not None and "UV_PROJECT_ENVIRONMENT" not in env
    assert "Audited 39 packages" in profile.out
    data = profile.manifest_data()
    assert profile.manifest.name.startswith("checkout-")
    assert install_windows._same_path(data["checkout"], profile.plugin)
    assert install_windows._same_path(data["claude_dir"], profile.claude)
    assert data["user"] == profile.ctx().user
    ids = {e["id"] for e in data["entries"]}
    assert {"uv:ui", "skill", "commands", "settings", "hook:session-start", "hook:read-observed"} <= ids
    assert all(e.get("status", "done") == "done" for e in data["entries"])
    settings = next(e for e in data["entries"] if e["id"] == "settings")
    assert settings["baseline_absent"] and settings["backup"] is None
    assert settings["sha256"] == hashlib.sha256(profile.settings.read_bytes()).hexdigest()
    assert "--add-to-path" in profile.out and "SetEnvironmentVariable" not in profile.out
    assert profile.env.writes == [] and profile.tasks.calls == []


def test_a_second_install_changes_nothing(profile):
    assert profile.run() == 0
    after_first = profile.snapshot()
    profile.writes.clear()
    assert profile.run() == 0, profile.out
    assert profile.snapshot() == after_first
    # The UI sync runs again (as install.sh's does) with its write-ahead
    # record; nothing outside the installer's own state and lock is written.
    own = (profile.state, profile.root / "cache")
    assert not [w for w in profile.writes if not any(_inside(w[1], top) for top in own)], profile.writes
    assert "ok    " in profile.out and "write " not in profile.out


def test_unrelated_hooks_survive_and_uninstall_puts_the_bytes_back(profile):
    profile.claude.mkdir()
    original = _unrelated_bytes(crlf=True, bom=True)
    profile.settings.write_bytes(original)
    assert profile.run() == 0, profile.out
    raw = profile.settings.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") and b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")
    data = profile.settings_data()
    assert _observers(data) == _expected(profile)
    assert data["model"] == "opus"
    for event, items in UNRELATED["hooks"].items():
        for item in items:
            assert item in data["hooks"][event]
    backups = sorted(profile.claude.glob("settings.json.self-learn-bak.*"))
    assert len(backups) == 1 and backups[0].read_bytes() == original
    assert profile.run("--uninstall") == 0, profile.out
    assert profile.settings.read_bytes() == original
    assert not list(profile.claude.glob("settings.json.self-learn-bak.*"))


def test_uninstall_removes_the_rest_down_to_the_fresh_profile(profile):
    fresh = profile.snapshot()
    assert profile.run() == 0
    assert profile.snapshot() != fresh
    assert profile.run("--uninstall") == 0, profile.out
    assert profile.snapshot() == fresh
    assert "kept  the UI project's environment" in profile.out


def test_what_the_user_changed_survives_uninstall_and_is_reported(profile):
    assert profile.run() == 0
    data = profile.settings_data()
    for item in data["hooks"]["PostToolUse"]:
        for handler in item["hooks"]:
            if handler.get("args") == ["read-observed"]:
                handler["timeout"] = 9  # the user's edit of self-learn's entry
    data["hooks"]["Stop"] = [{"matcher": "", "hooks": [{"type": "command", "command": "C:\\tools\\bye.exe"}]}]
    profile.write_settings(data)
    commands = profile.claude / "commands" / "self-learn"
    links.remove(commands)
    commands.mkdir()
    (commands / "mine.md").write_text("my own command\n", encoding="utf-8")
    code = profile.run("--uninstall")
    assert code == install_windows.EXIT_LEFT, profile.out
    assert "left  the read-observed entry was changed since the install" in profile.out
    assert f"left  {commands} is no longer this installer's junction" in profile.out
    after = profile.settings_data()
    assert [o[2]["args"] for o in _observers(after)] == [["read-observed"]]
    assert _observers(after)[0][2]["timeout"] == 9
    assert after["hooks"]["Stop"][0]["hooks"][0]["command"] == "C:\\tools\\bye.exe"
    assert (commands / "mine.md").read_text(encoding="utf-8") == "my own command\n"
    assert not (profile.claude / "skills" / "self-learn").exists()
    left = {e["id"] for e in profile.manifest_data()["entries"]}
    assert "hook:read-observed" in left and "commands" in left and "skill" not in left


def test_entries_it_did_not_make_are_reported_and_never_replaced(profile):
    skill = profile.claude / "skills" / "self-learn"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("someone's own skill\n", encoding="utf-8")
    foreign = {"type": "command", "command": "C:\\old checkout\\Scripts\\self-learn-hook.exe",
               "args": ["session-start"]}
    profile.write_settings({"hooks": {"SessionStart": [{"matcher": "", "hooks": [foreign]}]}})
    code = profile.run()
    assert code == install_windows.EXIT_LEFT, profile.out
    assert f"left  {skill} is a folder, a file or a link" in profile.out
    assert "left  a session-start hook this installer did not write" in profile.out
    assert (skill / "SKILL.md").read_text(encoding="utf-8") == "someone's own skill\n"
    data = profile.settings_data()
    assert [o[2] for o in _observers(data) if o[2]["args"] == ["session-start"]] == [foreign]
    profile.run("--uninstall")
    assert (skill / "SKILL.md").is_file()
    assert [o[2] for o in _observers(profile.settings_data())] == [foreign]


def test_a_link_someone_else_made_to_the_same_place_is_left_alone(profile):
    skill = profile.claude / "skills" / "self-learn"
    skill.parent.mkdir(parents=True)
    links.create(skill, profile.plugin / "skills" / "self-learn", directory=True)
    assert profile.run() == 0, profile.out
    assert "made by someone else" in profile.out
    assert "skill" not in {e["id"] for e in profile.manifest_data()["entries"]}
    assert profile.run("--uninstall") == 0
    assert links.is_managed(skill)


CHECKS = {
    "checkout": "not running from a self-learn source checkout",
    "uv": "uv not found",
    "uv-override": "UV=",
    "git": "Git for Windows not found",
    "git-not-windows": "is not Git for Windows",
    "claude": "Claude Code not found",
    "python": "Python 3.11 (64-bit) is not supported",
    "bits32": "(32-bit) is not supported",
    "host-gate": "--register-host: the background host (self-learn serve) is not available",
    "cli-env-outdated": "does not match uv.lock",
    "cli-env-unverifiable": "cannot verify the CLI environment",
    "wrong-env": "not the checkout's own environment",
    "missing-lockfile": "has no ui/uv.lock file",
    "commands-is-a-file": "has no commands folder",
    "volume": "a junction cannot be made there",
}


@pytest.mark.parametrize("broken", list(CHECKS))
def test_a_failed_check_is_one_line_and_changes_nothing(profile, broken):
    changes: dict = {}
    argv = []
    if broken == "checkout":
        changes["plugin"] = None
    elif broken == "uv":
        changes.update(uv=None, uv_problem="uv not found (no uv.exe on PATH)")
    elif broken == "uv-override":
        changes.update(uv=None, uv_problem="UV=uv is not an absolute path to uv.exe; unset it or fix it")
    elif broken == "git":
        changes.update(git=None, git_problem="Git for Windows not found (no git.exe on PATH)")
    elif broken == "git-not-windows":
        profile.runner.git_version = "git version 2.47.1\n"
    elif broken == "claude":
        changes["find_claude"] = lambda: (None, "no native claude.exe on PATH or at X")
    elif broken == "python":
        changes["python"] = (3, 11)
    elif broken == "bits32":
        changes["bits64"] = False
    elif broken == "host-gate":
        argv = ["--register-host"]
    elif broken == "cli-env-outdated":
        profile.runner.check_code = 1
    elif broken == "cli-env-unverifiable":
        profile.runner.check_code = 2
    elif broken == "wrong-env":
        changes["running_prefix"] = profile.root / "another-venv"
    elif broken == "missing-lockfile":
        (profile.plugin / "ui" / "uv.lock").unlink()
    elif broken == "commands-is-a-file":
        shutil.rmtree(profile.plugin / "commands")
        (profile.plugin / "commands").write_text("not a folder\n", encoding="utf-8")
    elif broken == "volume":
        changes["check_volume"] = lambda path: f"{path}: junction requires a local NTFS volume"
    before = profile.snapshot()
    code = profile.run(*argv, **changes)
    assert code == install_windows.EXIT_REFUSED
    problems = [line for line in profile.lines if line.startswith("self-learn-install: ")]
    assert any(CHECKS[broken] in line for line in problems[:-1]), profile.lines
    assert problems[-1].endswith("nothing was changed"), profile.lines
    assert profile.snapshot() == before and not profile.writes
    assert profile.runner.syncs == [] and profile.tasks.calls == []
    if broken == "cli-env-unverifiable":
        assert profile.run("--dry-run", **changes) == 0, "a dry run still shows the plan"


def test_an_unreadable_settings_file_refuses_before_anything_changes(profile):
    profile.claude.mkdir()
    profile.settings.write_bytes(b'{"hooks": ')
    before = profile.snapshot()
    assert profile.run() == install_windows.EXIT_REFUSED
    assert "unparseable" in profile.out and "nothing was changed" in profile.out
    assert profile.snapshot() == before and profile.runner.syncs == []


LOSSY = {
    "duplicate-key": (b'{"model": "a", "model": "b"}\n', "appears twice"),
    "huge-exponent": (b'{"x": 1e400}\n', "would not be written back"),
    "precise-decimal": (b'{"x": 0.1000000000000000000000001}\n', "a number would change"),
    "nan": (b'{"x": NaN}\n', "would not be written back"),
    "too-deep": (b'{"x": ' + b"[" * 70 + b"]" * 70 + b"}\n", "nests deeper"),
    "too-large": (b'{"x": "' + b"a" * (install_windows.MAX_SETTINGS_BYTES + 1) + b'"}\n', "larger than"),
}


@pytest.mark.parametrize("case", list(LOSSY))
def test_settings_that_would_not_survive_a_rewrite_are_refused_with_the_entries_to_add(profile, case):
    raw, why = LOSSY[case]
    profile.claude.mkdir()
    profile.settings.write_bytes(raw)
    before = profile.snapshot()
    assert profile.run() == install_windows.EXIT_REFUSED, profile.out
    assert why in profile.out, profile.out
    assert '"session-start"' in profile.out and '"read-observed"' in profile.out  # the entries, by hand
    assert profile.snapshot() == before and profile.runner.syncs == []


def test_a_layout_change_is_said_before_the_write(profile):
    profile.claude.mkdir()
    profile.settings.write_bytes(b'{\n\t"model": "opus"\n}')
    assert profile.run() == 0, profile.out
    assert "layout is normalised" in profile.out
    assert profile.settings_data()["model"] == "opus"


def test_repair_redoes_what_is_gone_and_only_that(profile):
    assert profile.run("--repair") == install_windows.EXIT_REFUSED
    assert "nothing recorded to repair" in profile.out
    assert profile.run() == 0
    links.remove(profile.claude / "skills" / "self-learn")
    _drop_session_start(profile)
    syncs = len(profile.runner.syncs)
    assert profile.run("--repair") == 0, profile.out
    assert "redo " in profile.out
    assert len(profile.runner.syncs) == syncs, "the UI environment matches its lock: no sync"
    assert links.is_managed(profile.claude / "skills" / "self-learn")
    assert sorted(o[2]["args"][0] for o in _observers(profile.settings_data())) == ["read-observed", "session-start"]
    (profile.plugin / "ui" / ".venv" / "Scripts" / "self-learn-ui.exe").unlink()
    assert profile.run("--repair") == 0
    assert len(profile.runner.syncs) == syncs + 1, "a UI program is gone: the UI is synced again"


def test_repair_then_uninstall_still_removes_both_hooks(profile):
    fresh = profile.snapshot()
    assert profile.run() == 0
    _drop_session_start(profile)
    assert profile.run("--repair") == 0, profile.out
    assert profile.run("--uninstall") == 0, profile.out
    assert profile.snapshot() == fresh


def test_an_interrupted_ui_sync_is_recorded_and_repair_finishes_the_install(profile):
    profile.runner.sync_code = 1
    assert profile.run() == install_windows.EXIT_REFUSED
    assert "--repair runs it again" in profile.out
    entry = next(e for e in profile.manifest_data()["entries"] if e["id"] == "uv:ui")
    assert entry["status"] == "pending"
    assert not (profile.claude / "skills" / "self-learn").exists()
    profile.runner.sync_code = 0
    assert profile.run("--repair") == 0, profile.out
    assert links.is_managed(profile.claude / "skills" / "self-learn")
    assert _observers(profile.settings_data()) == _expected(profile)
    assert all(e.get("status", "done") == "done" for e in profile.manifest_data()["entries"])


def test_one_installer_at_a_time(profile):
    lock = profile.ctx().lock_path
    lock.parent.mkdir(parents=True)
    with locks.open_lock(lock, purpose="private") as holder:
        with locks.acquire(holder.fileno(), path=lock, wait=0.0):
            before = profile.snapshot()
            assert profile.run() == install_windows.EXIT_REFUSED
            assert "another self-learn-install is running" in profile.out
            assert profile.snapshot() == before and profile.runner.syncs == []  # the check reads only
            assert profile.run("--dry-run") == 0  # a preview takes no lock


def test_a_settings_edit_during_the_sync_survives_and_is_what_the_backup_holds(profile):
    profile.write_settings({"model": "opus"})
    edited = {"model": "opus", "permissions": {"allow": ["Bash(ls)"]}}
    profile.runner.on_sync = lambda: profile.write_settings(edited)
    assert profile.run() == 0, profile.out
    data = profile.settings_data()
    assert data["permissions"] == {"allow": ["Bash(ls)"]}
    backup = sorted(profile.claude.glob("settings.json.self-learn-bak.*"))[0]
    assert json.loads(backup.read_text(encoding="utf-8")) == edited


def test_a_change_between_read_and_replace_starts_over_then_refuses(profile):
    profile.write_settings({"model": "opus"})
    count = {"n": 0}

    def once():
        if count["n"] == 0:
            profile.write_settings({"model": "sonnet"})
        count["n"] += 1

    profile.checkpoints["settings-before-compare"] = once
    assert profile.run() == 0, profile.out
    assert "changed while the installer worked" in profile.out
    assert profile.settings_data()["model"] == "sonnet" and len(_observers(profile.settings_data())) == 2
    assert profile.run("--uninstall") == 0
    profile.write_settings({"model": "a"})
    profile.checkpoints["settings-before-compare"] = lambda: profile.write_settings(
        {"model": str(uuid4())})
    assert profile.run() == install_windows.EXIT_REFUSED, profile.out
    assert "kept changing" in profile.out
    assert _observers(profile.settings_data()) == [] and not list(profile.claude.glob("settings.json.self-learn-bak.*"))


def _forge(p: Profile, mutate):
    data = p.manifest_data()
    mutate(data)
    p.manifest.write_text(json.dumps(data), encoding="utf-8")


VICTIM_BACKUP = "settings.json.self-learn-bak.1"
FORGERIES = {
    "other-checkout": lambda d, p: d.update(checkout=str(p.root / "another checkout")),
    "other-user": lambda d, p: d.update(user="S-1-5-21-0-0-0-9999"),
    "newer-version": lambda d, p: d.update(version=2),
    "unknown-entry": lambda d, p: d["entries"].append({"id": "extra", "kind": "file"}),
    "junction-elsewhere": lambda d, p: next(e for e in d["entries"] if e["id"] == "skill").update(
        path=str(p.root / "victim")),
    "backup-elsewhere": lambda d, p: d["entries"].append(
        {"id": f"backup:{VICTIM_BACKUP}", "kind": "file", "path": str(p.root / VICTIM_BACKUP),
         "sha256": hashlib.sha256(b"keep me\n").hexdigest(), "role": "rollback"}),
    "folder-elsewhere": lambda d, p: d["entries"].append(
        {"id": f"folder:{install_windows._canon(p.root / 'victim')}", "kind": "folder", "path": str(p.root / "victim")}),
    "state-folder-elsewhere": lambda d, p: d.update(created_folders=[str(p.root / "victim")]),
}


@pytest.mark.parametrize("forgery", list(FORGERIES) + ["corrupt"])
def test_a_manifest_this_installer_cannot_trust_is_refused_and_nothing_changes(profile, forgery):
    assert profile.run() == 0
    (profile.root / "victim").mkdir()
    (profile.root / "victim.txt").write_text("keep me\n", encoding="utf-8")
    (profile.root / VICTIM_BACKUP).write_text("keep me\n", encoding="utf-8")
    if forgery == "corrupt":
        profile.manifest.write_bytes(b"{not json")
    else:
        _forge(profile, lambda d: FORGERIES[forgery](d, profile))
    before = profile.snapshot()
    for argv in (["--uninstall"], ["--repair"], []):
        assert profile.run(*argv) == install_windows.EXIT_REFUSED, (argv, profile.out)
        assert "nothing was changed" in profile.out
        assert profile.snapshot() == before, argv
    assert (profile.root / "victim.txt").read_text(encoding="utf-8") == "keep me\n"
    assert (profile.root / VICTIM_BACKUP).read_text(encoding="utf-8") == "keep me\n"


def test_two_checkouts_keep_their_own_manifests_and_never_take_each_others(profile):
    other = make_checkout(profile.root / "checkout two")
    assert profile.run() == 0
    first = profile.snapshot()
    changes = dict(plugin=other, running_prefix=other / "cli" / ".venv")
    assert profile.run(**changes) == install_windows.EXIT_LEFT, profile.out
    assert "is a folder, a file or a link this installer did not make" in profile.out
    assert "a session-start hook this installer did not write" in profile.out
    assert profile.run("--uninstall", **changes) == 0, profile.out
    assert profile.snapshot() == first, "the second checkout's uninstall left the first's install alone"


def test_a_changed_claude_folder_is_refused(profile, monkeypatch):
    assert profile.run() == 0
    before = profile.snapshot()
    other = profile.user / "other-claude"
    assert profile.run("--repair", claude_dir=other) == install_windows.EXIT_REFUSED
    assert "was written for the Claude folder" in profile.out
    assert profile.snapshot() == before


def test_a_redirected_parent_is_never_written_through(profile, tmp_path):
    elsewhere = tmp_path / "elsewhere skills"
    elsewhere.mkdir()
    profile.claude.mkdir()
    links.create(profile.claude / "skills", elsewhere, directory=True)
    assert profile.run() == install_windows.EXIT_LEFT, profile.out
    assert "is a link; a junction is never made through a redirected folder" in profile.out
    assert list(elsewhere.iterdir()) == []


def test_a_staging_entry_an_interrupted_run_left_is_cleaned(profile):
    assert profile.run() == 0
    link = profile.claude / "skills" / "self-learn"
    links.remove(link)
    staging = link.parent / ".self-learn-skill.staging-1-2"
    links.create(staging, profile.plugin / "skills" / "self-learn", directory=True)
    _forge(profile, lambda d: next(e for e in d["entries"] if e["id"] == "skill").update(
        status="pending", staging=str(staging)))
    assert profile.run("--repair") == 0, profile.out
    assert not os.path.lexists(staging) and links.is_managed(link)
    assert "interrupted run's staging entry" in profile.out


def test_path_is_read_again_before_it_is_written(profile):
    profile.env = FakeEnv("C:\\Tools", install_windows.REG_EXPAND_SZ)
    profile.runner.on_sync = lambda: setattr(profile.env, "value", "C:\\Tools;C:\\Added meanwhile")
    assert profile.run("--add-to-path") == 0, profile.out
    assert profile.env.value == f"C:\\Tools;C:\\Added meanwhile;{profile.scripts}"
    count = {"n": 0}

    def once():
        if count["n"] == 0:
            profile.env.value += ";C:\\Second"
        count["n"] += 1

    assert profile.run("--uninstall") == 0
    profile.checkpoints["path-before-compare"] = once
    assert profile.run("--add-to-path") == 0, profile.out
    assert profile.env.value.endswith(f"C:\\Second;{profile.scripts}")


def test_add_to_path_records_the_previous_value_and_uninstall_restores_it(profile):
    profile.env = FakeEnv("C:\\Tools;%USERPROFILE%\\bin", install_windows.REG_EXPAND_SZ)
    assert profile.run("--add-to-path") == 0, profile.out
    assert profile.env.value == f"C:\\Tools;%USERPROFILE%\\bin;{profile.scripts}"
    assert profile.env.kind == install_windows.REG_EXPAND_SZ
    entry = next(e for e in profile.manifest_data()["entries"] if e["id"] == "path")
    assert entry["before"] == "C:\\Tools;%USERPROFILE%\\bin" and entry["written"] == profile.env.value
    writes = len(profile.env.writes)
    assert profile.run() == 0 and len(profile.env.writes) == writes
    assert profile.run("--uninstall") == 0, profile.out
    assert (profile.env.value, profile.env.kind) == ("C:\\Tools;%USERPROFILE%\\bin", install_windows.REG_EXPAND_SZ)


def test_uninstall_removes_only_its_own_path_segment_from_a_changed_path(profile):
    assert profile.run("--add-to-path") == 0
    profile.env.value += ";C:\\Mine"
    assert profile.run("--uninstall") == 0, profile.out
    assert (profile.env.value, profile.env.kind) == ("C:\\Mine", install_windows.REG_EXPAND_SZ)
    profile.env = FakeEnv("C:\\A", install_windows.REG_EXPAND_SZ)
    assert profile.run("--add-to-path") == 0
    profile.env.kind = install_windows.REG_SZ  # a type-only edit by the person
    assert profile.run("--uninstall") == 0, profile.out
    assert (profile.env.value, profile.env.kind) == ("C:\\A", install_windows.REG_SZ)
    profile.env = FakeEnv("C:\\A", install_windows.REG_SZ)
    assert profile.run("--add-to-path") == 0
    profile.env.value += f";{profile.scripts}"
    assert profile.run("--uninstall") == install_windows.EXIT_LEFT
    assert "times: left alone" in profile.out


def test_a_path_value_that_is_not_a_string_or_too_long_is_left_untouched(profile):
    profile.env = FakeEnv(["C:\\a", "C:\\b"], 7)  # REG_MULTI_SZ
    before = profile.snapshot()
    assert profile.run("--add-to-path") == install_windows.EXIT_REFUSED
    assert "not a string value" in profile.out and profile.env.writes == []
    assert profile.snapshot() == before
    profile.env = FakeEnv("C:\\a", install_windows.REG_SZ, machine=install_windows.MAX_ENV_VALUE - 10)
    assert profile.run("--add-to-path") == install_windows.EXIT_REFUSED
    assert "over Windows' 32767" in profile.out and profile.env.writes == []
    assert install_windows._folder_problem(Path("C:\\a;b")) is not None
    assert install_windows._folder_problem(Path("C:\\100%done")) is not None
    assert install_windows._folder_problem(profile.scripts) is None


def test_another_self_learn_on_path_is_named(profile, monkeypatch):
    """The observer hooks run the first self-learn.exe on PATH: another one
    (an older checkout, another install) is named, on the user PATH or this
    process's, and nothing is changed for it."""
    other = profile.root / "old checkout" / "Scripts"
    other.mkdir(parents=True)
    (other / "self-learn.exe").write_bytes(b"")
    plain = profile.root / "plain bin"
    plain.mkdir()
    monkeypatch.setenv("PATH", os.pathsep.join([str(profile.scripts), str(plain)]))
    assert profile.run() == 0, profile.out
    assert "also holds self-learn.exe" not in profile.out  # its own folder and plain folders are not named
    profile.env = FakeEnv(f"C:\\Tools;{other}", install_windows.REG_SZ)
    assert profile.run() == 0, profile.out
    assert f"note  {other} also holds self-learn.exe" in profile.out
    assert profile.env.writes == []
    profile.env = FakeEnv("C:\\Tools", install_windows.REG_SZ)
    monkeypatch.setenv("PATH", os.pathsep.join([str(profile.scripts), str(other)]))
    assert profile.run("--add-to-path") == 0, profile.out
    assert f"note  {other} also holds self-learn.exe" in profile.out


def test_program_lookup_is_path_only_outside_the_checkout_and_the_current_folder(profile, monkeypatch):
    good = profile.root / "bin"
    good.mkdir()
    (good / "uv.exe").write_bytes(b"")
    inside = profile.plugin / "cli" / "bin"
    inside.mkdir()
    (inside / "uv.exe").write_bytes(b"")
    here = profile.root / "here"
    here.mkdir()
    (here / "uv.exe").write_bytes(b"")
    to_here = profile.root / "to-here"
    links.create(to_here, here, directory=True)
    monkeypatch.chdir(here)
    path = os.pathsep.join([str(inside), str(here), str(to_here), "relative", str(good)])
    assert install_windows.path_program("uv", env={"PATH": path}, checkout=profile.plugin) == str(good / "uv.exe")
    for override, why in ((str(inside / "uv.exe"), "inside the checkout"), ("uv.exe", "not an absolute path"),
                          (str(good / "uvx.exe"), "not an absolute path to uv.exe"),
                          (str(profile.root / "gone" / "uv.exe"), "does not exist")):
        found, problem = install_windows.find_uv(env={"UV": override, "PATH": path}, checkout=profile.plugin)
        assert found is None and why in problem, (override, problem)
    assert install_windows.find_uv(env={"UV": str(good / "uv.exe")}, checkout=profile.plugin) == (str(good / "uv.exe"), None)


def test_backups_keep_the_originals_access_and_are_pruned(profile):
    profile.write_settings({"model": "opus"})
    if not WINDOWS:
        os.chmod(profile.settings, 0o600)
    assert profile.run() == 0
    for _ in range(4):
        _drop_session_start(profile)
        if not WINDOWS:
            os.chmod(profile.settings, 0o600)
        assert profile.run("--repair") == 0, profile.out
    backups = sorted(profile.claude.glob("settings.json.self-learn-bak.*"))
    roles = sorted(e["role"] for e in profile.manifest_data()["entries"] if e["id"].startswith("backup:"))
    assert len(backups) == 1 + install_windows.KEEP_ROLLBACK_BACKUPS == len(roles), backups
    assert roles == ["baseline"] + ["rollback"] * install_windows.KEEP_ROLLBACK_BACKUPS
    if not WINDOWS:
        for path in [profile.settings, *backups]:
            assert stat.S_IMODE(path.stat().st_mode) == 0o600, path


def test_uninstall_removes_one_copy_and_leaves_an_identical_extra_or_a_changed_wrapper(profile):
    assert profile.run() == 0
    data = profile.settings_data()
    data["hooks"]["SessionStart"].append(json.loads(json.dumps(data["hooks"]["SessionStart"][0])))
    data["hooks"]["PostToolUse"][0]["description"] = "the user's note"
    profile.write_settings(data)
    assert profile.run("--uninstall") == install_windows.EXIT_LEFT, profile.out
    assert "1 more identical session-start entry(ies)" in profile.out
    assert "surrounding item was changed" in profile.out
    after = profile.settings_data()
    assert [o[2]["args"][0] for o in _observers(after)].count("session-start") == 1
    assert after["hooks"]["PostToolUse"][0]["description"] == "the user's note"


def test_the_host_task_is_opt_in_and_only_its_own_is_removed(profile, monkeypatch):
    assert profile.run() == 0
    assert profile.tasks.calls == []
    _open_host_gate(monkeypatch)
    other = "\\self-learn\\host-someone-else"
    profile.tasks.definitions[other] = ("C:\\x.exe", "x")
    assert profile.run("--register-host") == 0, profile.out
    name = profile.tasks.name(profile.ledger)
    assert profile.tasks.calls == [("register", name, [str(profile.scripts / "self-learn.exe"), "serve"],
                                    profile.ledger)]
    assert profile.run("--register-host", "--start") == 0
    assert profile.tasks.calls[-1] == ("start", name)
    assert profile.run("--uninstall") == 0, profile.out
    assert profile.tasks.calls[-1] == ("unregister", name)
    assert profile.tasks.definitions == {other: ("C:\\x.exe", "x")}


def test_a_host_task_it_did_not_register_or_that_changed_is_left(profile, monkeypatch):
    _open_host_gate(monkeypatch)
    name = profile.tasks.name(profile.ledger)
    profile.tasks.definitions[name] = ("C:\\x.exe", "someone else's")
    assert profile.run("--register-host") == install_windows.EXIT_LEFT
    assert "was not registered by this installer" in profile.out and profile.tasks.calls == []
    del profile.tasks.definitions[name]
    assert profile.run("--register-host") == 0
    profile.tasks.definitions[name] = ("C:\\x.exe", "edited by the person")
    assert profile.run("--uninstall") == install_windows.EXIT_LEFT, profile.out
    assert "was changed since the install" in profile.out
    assert profile.tasks.definitions[name] == ("C:\\x.exe", "edited by the person")
    assert ("unregister", name) not in profile.tasks.calls


def test_a_recorded_task_is_never_touched_while_the_host_switches_are_off(profile, monkeypatch):
    _open_host_gate(monkeypatch)
    assert profile.run("--register-host") == 0
    name = profile.tasks.name(profile.ledger)
    monkeypatch.setitem(capabilities.AVAILABLE, "background", False)
    del profile.tasks.definitions[name]  # gone: a repair would register it again
    calls = list(profile.tasks.calls)
    assert profile.run("--repair") == install_windows.EXIT_LEFT, profile.out
    assert "not available on Windows yet" in profile.out and profile.tasks.calls == calls
    assert profile.run("--uninstall") == install_windows.EXIT_LEFT, profile.out
    assert profile.tasks.calls == calls


def test_a_hook_removed_by_hand_lets_uninstall_finish_cleanly(profile):
    fresh = profile.snapshot()
    assert profile.run() == 0
    _drop_session_start(profile)
    assert profile.run("--uninstall") == 0, profile.out
    assert "gone  the session-start entry (already removed)" in profile.out
    assert profile.snapshot() == fresh


def test_a_folder_that_cannot_be_removed_is_kept_on_record(profile, monkeypatch):
    assert profile.run() == 0
    target = profile.claude / "skills"
    real = Path.rmdir

    def refuse(self):
        if install_windows._same_path(self, target):
            raise PermissionError(13, "access is denied", str(self))
        return real(self)

    monkeypatch.setattr(Path, "rmdir", refuse)
    assert profile.run("--uninstall") == install_windows.EXIT_LEFT, profile.out
    assert f"left  {target} could not be removed" in profile.out
    assert f"folder:{install_windows._canon(target)}" in {e["id"] for e in profile.manifest_data()["entries"]}


def test_options_that_do_not_go_together_are_usage_errors(profile):
    for argv in (["--start"], ["--uninstall", "--repair"], ["--uninstall", "--add-to-path"],
                 ["--repair", "--register-host"]):
        with pytest.raises(SystemExit) as exc:
            profile.run(*argv)
        assert exc.value.code == 2
    assert not profile.writes


def test_the_extension_point_is_a_list_of_steps():
    keys = [step.key for step in install_windows.STEPS]
    assert keys == ["uv", "skill", "commands", "hooks", "path", "host"]
    assert all(isinstance(step, install_windows.Step) for step in install_windows.STEPS)


def test_task_actions_are_read_from_the_scheduler_xml():
    xml = ('<?xml version="1.0" encoding="UTF-16"?><Task version="1.2" '
           'xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task"><Actions Context="Author">'
           '<Exec><Command>C:\\v\\self-learn-supervise.exe</Command><Arguments>--name a -- b</Arguments>'
           '</Exec></Actions></Task>')
    assert install_windows.task_action(xml) == ("C:\\v\\self-learn-supervise.exe", "--name a -- b")
    data = b"\xff\xfe" + xml.encode("utf-16-le")
    assert install_windows.task_action(install_windows._decode_task_xml(data)) == (
        "C:\\v\\self-learn-supervise.exe", "--name a -- b")
    two = xml.replace("</Exec>", "</Exec><Exec><Command>x</Command></Exec>")
    assert install_windows.task_action(two) is None


# ======================================================= Linux only


@linux
def test_linux_entry_point_refuses_with_one_line_and_changes_nothing(tmp_path):
    program = Path(sysconfig.get_path("scripts")) / "self-learn-install"
    assert program.is_file(), "run uv sync after adding the entry point"
    root = tmp_path / "scratch"
    root.mkdir()
    env = {"PATH": "/usr/bin:/bin", "HOME": str(root), "SELF_LEARN_HOME": str(root / "h"),
           "XDG_CACHE_HOME": str(root / "c"), "CLAUDE_CONFIG_DIR": str(root / "claude")}
    for argv in ([], ["--dry-run"], ["--uninstall"], ["--help"]):
        result = subprocess.run([str(program), *argv], env=env, capture_output=True, text=True, timeout=60)
        assert result.returncode == install_windows.EXIT_REFUSED
        assert result.stdout == ""
        assert result.stderr == install_windows.NOT_WINDOWS + "\n"
        assert "install.sh" in result.stderr
    assert list(root.iterdir()) == []


@linux
def test_no_bash_helper_shares_the_entry_point_name():
    import tomllib

    scripts = tomllib.loads((PLUGIN / "cli" / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    names = set(scripts["scripts"]) | set(scripts.get("gui-scripts", {}))
    helpers = {p.name for p in (PLUGIN / "scripts").iterdir()}
    assert "self-learn-install" in names
    assert not (names - {"self-learn"}) & helpers  # `self-learn` itself is the long-standing pair


# ======================================================= Windows only


@windows
def test_windows_main_runs_the_installer_and_checks_the_real_machine(profile, monkeypatch):
    """``main`` on Windows does not refuse; it runs against the context it
    is given (a scratch one here). Then the real checks on the runner: its
    Git for Windows (``git --version`` through the process facade), its uv
    (found outside the checkout), and uv's check mode answering for a
    project."""
    original = install_windows.default_context
    scratch = profile.ctx()  # built before the patch: Profile.ctx starts from default_context itself
    monkeypatch.setattr(install_windows, "default_context", lambda: scratch)
    recorder: list = []
    _RECORDERS.append(recorder)
    try:
        assert install_windows.main(["--dry-run"]) == 0
    finally:
        _RECORDERS.remove(recorder)
    assert not recorder and profile.runner.uv_calls == []
    # Only the patch goes back (never monkeypatch.undo(), which would also
    # restore the real profile's environment): the real lookups below still
    # see the scratch profile.
    monkeypatch.setattr(install_windows, "default_context", original)
    real = install_windows.default_context()
    assert real.uv is not None and real.git is not None, (real.uv_problem, real.git_problem)
    assert install_windows._same_path(real.claude_dir, os.environ["CLAUDE_CONFIG_DIR"])
    ctx = replace(real, plugin=profile.plugin, running_prefix=profile.plugin / "cli" / ".venv",
                  python=(3, 12), out=profile.lines.append)
    assert install_windows.preflight(ctx, install_windows.Options(dry_run=True)) == []
    current, why = install_windows._uv_check(replace(real, out=profile.lines.append), PLUGIN / "ui", [])
    assert current is not None, why  # uv's check mode answers (in step or not) on this runner


@windows
def test_windows_the_links_are_junctions_and_a_symlink_in_their_place_is_left(profile):
    assert profile.run() == 0, profile.out
    for link in (profile.claude / "skills" / "self-learn", profile.claude / "commands" / "self-learn"):
        assert link.lstat().st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
    skill = profile.claude / "skills" / "self-learn"
    links.remove(skill)
    os.symlink(str(profile.plugin / "skills" / "self-learn"), skill, target_is_directory=True)
    assert profile.run("--uninstall") == install_windows.EXIT_LEFT, profile.out
    assert skill.lstat().st_reparse_tag == stat.IO_REPARSE_TAG_SYMLINK
    assert not (profile.claude / "commands" / "self-learn").exists()
    assert (profile.plugin / "skills" / "self-learn" / "SKILL.md").is_file()


@windows
def test_windows_backups_and_the_rewrite_keep_a_protected_dacl(profile):
    import win32security

    profile.write_settings({"model": "opus"})
    me = win32security.GetTokenInformation(
        win32security.OpenProcessToken(__import__("win32api").GetCurrentProcess(), 0x0008),
        win32security.TokenUser)[0]
    sddl = f"D:P(A;;FA;;;{win32security.ConvertSidToStringSid(me)})"
    sd = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(sddl, win32security.SDDL_REVISION_1)
    win32security.SetNamedSecurityInfo(str(profile.settings), win32security.SE_FILE_OBJECT,
                                       win32security.DACL_SECURITY_INFORMATION
                                       | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
                                       None, None, sd.GetSecurityDescriptorDacl(), None)

    def dacl(path):
        found = win32security.GetFileSecurity(str(path), win32security.DACL_SECURITY_INFORMATION)
        return win32security.ConvertSecurityDescriptorToStringSecurityDescriptor(
            found, win32security.SDDL_REVISION_1, win32security.DACL_SECURITY_INFORMATION)

    want = dacl(profile.settings)
    assert want.startswith("D:P")
    assert profile.run() == 0, profile.out
    backup = sorted(profile.claude.glob("settings.json.self-learn-bak.*"))[0]
    assert dacl(backup) == want and dacl(profile.settings) == want


@windows
def test_windows_observer_programs_exit_zero_when_the_cli_refuses_or_is_missing(tmp_path):
    """Both observer commands lead to verbs Windows still refuses (``status``
    and ``telemetry`` need the ``ledger`` switch). A refused or missing
    ``self-learn`` must leave each hook quiet with exit 0, which never
    blocks a Claude session."""
    scripts = Path(sysconfig.get_path("scripts"))
    program = scripts / "self-learn-hook.exe"
    base = {k: v for k, v in os.environ.items() if k.upper() not in ("PATH",)}
    base.update(SELF_LEARN_HOME=str(tmp_path / "h"), XDG_CACHE_HOME=str(tmp_path / "c"))
    read = json.dumps({"session_id": "s", "tool_input": {"file_path": "C:\\x\\references\\a.md"}}).encode()
    system = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32")
    for path, expect in ((f"{scripts};{system}", b""), (system, b"self-learn is not on PATH")):
        env = {**base, "PATH": path}
        start = subprocess.run([str(program), "session-start"], env=env, capture_output=True, timeout=60,
                               cwd=tmp_path)
        assert start.returncode == 0, start
        assert (expect in start.stdout) if expect else start.stdout == b"", start.stdout
        observed = subprocess.run([str(program), "read-observed"], env=env, input=read, capture_output=True,
                                  timeout=60, cwd=tmp_path)
        assert observed.returncode == 0 and observed.stdout == b"", observed


@windows
@ci_only
def test_windows_add_to_path_writes_the_registry_and_uninstall_restores_it(profile):
    import winreg

    key = f"Software\\self-learn-test-{uuid4().hex[:12]}"
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as handle:
            winreg.SetValueEx(handle, "Path", 0, winreg.REG_EXPAND_SZ, "C:\\Tools;%SystemRoot%")
        registry = install_windows.RegistryEnvironment(key=key)
        assert registry.machine_length() > 0
        assert profile.run("--add-to-path", user_env=registry) == 0, profile.out
        assert registry.read() == (f"C:\\Tools;%SystemRoot%;{profile.scripts}", winreg.REG_EXPAND_SZ)
        assert profile.run("--uninstall", user_env=registry) == 0, profile.out
        assert registry.read() == ("C:\\Tools;%SystemRoot%", winreg.REG_EXPAND_SZ)
        events = [w for w in profile.writes if w[0] in _REGISTRY_EVENTS]
        leaf = key.split("\\")[-1]
        opened = [w for w in events if w[0] == "winreg.CreateKey"]
        assert opened and all(leaf in w[1] for w in opened), events
        assert not any("Environment" in w[1] for w in events), events
    finally:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)


@windows
@ci_only
def test_windows_register_host_creates_the_task_and_uninstall_removes_only_its_own(profile, monkeypatch):
    from self_learn.primitives import _supervisor_tasks as tasks

    _open_host_gate(monkeypatch)
    # A launcher that exists: the CI venv's (register checks it); the checkout is scratch.
    real_cli = Path(sysconfig.get_path("scripts"))
    monkeypatch.setattr(install_windows, "host_command",
                        lambda ctx: [str(real_cli / "self-learn.exe"), "serve"])
    real = install_windows.SupervisorTasks()
    name = supervisor.host_name(profile.ledger)
    assert tasks.query(name) is None, f"{name} exists before the test; refusing to touch it"
    created = False
    try:
        assert profile.run("--register-host", tasks=real) == 0, profile.out
        created = True
        assert isinstance(tasks.query(name), tuple)
        assert supervisor.status(name).state == "stopped"
        live = real.definition(name)
        assert live is not None and live == real.expected(name, [str(real_cli / "self-learn.exe"), "serve"],
                                                          profile.ledger)
        assert profile.run("--uninstall", tasks=real) == 0, profile.out
        assert tasks.query(name) is None
        created = False
    finally:
        if created and isinstance(tasks.query(name), tuple):
            tasks._schtasks("/Delete", name, ["/TN", name, "/F"], 30)
            assert tasks.query(name) is None, f"cleanup: {name} is still registered"
