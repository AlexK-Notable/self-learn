"""The native Windows installer, ``self-learn-install`` (lane w9-install).

Every run here points at a scratch profile: ``USERPROFILE``/``HOME``,
``APPDATA``, ``LOCALAPPDATA``, ``SELF_LEARN_HOME``, ``XDG_CACHE_HOME`` and
the Claude folder (``CLAUDE_CONFIG_DIR`` and ``SELF_LEARN_CLAUDE_DIR``), all
under one root whose name has a space and a non-ASCII letter. An audit hook
records every file-system and registry write the installer makes, and each
test asserts that every one lands inside that root. The junction targets
are this checkout's own skill and commands folders (read, never written).

``uv`` is a stand-in runner (``uv sync`` is not the subject), ``claude.exe``
an empty stand-in file (the search only looks), and the PATH and the task
scheduler are fakes, except in three Windows tests that use the real
ones: the checks against the runner's real Git and uv, the registry under a
scratch key, and a real Task Scheduler task (CI only, removed afterwards,
as ``test_platform_supervisor.py`` does).

On Linux the same steps run (the links facade makes symbolic links where
Windows makes junctions); only the entry point refuses there.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import sysconfig
import tempfile
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

from self_learn import hook_activation, install_windows, provider  # noqa: F401 - imported before any audit
from self_learn.primitives import capabilities, fsops, links, supervisor  # noqa: F401

if os.name == "nt":  # every module a run loads lazily, loaded before the audit starts
    from self_learn.primitives import _fsops_windows, _links_windows  # noqa: F401

WINDOWS = os.name == "nt"
LINUX = sys.platform.startswith("linux")
windows = pytest.mark.skipif(not WINDOWS, reason="native Windows installer")
linux = pytest.mark.skipif(not LINUX, reason="Linux entry point")
ON_CI = os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("SELF_LEARN_TEST_TASK_SCHEDULER") == "1"
ci_only = pytest.mark.skipif(not (WINDOWS and ON_CI),
                             reason="changes the real registry or Task Scheduler: CI only")

PLUGIN = Path(__file__).resolve().parents[2]
REPO = PLUGIN.parents[1]


# ======================================================= the write audit

_RECORDERS: list[list] = []
_FILE_EVENTS = {"os.mkdir": 0, "os.rmdir": 0, "os.remove": 0, "os.rename": (0, 1), "os.symlink": 1,
                "os.link": 1, "os.chmod": 0, "os.truncate": 0, "os.utime": 0, "shutil.rmtree": 0,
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
    """Answers ``git --version`` and ``uv sync``; records every call."""

    def __init__(self, git_version="git version 2.47.1.windows.1\n", uv_code=0):
        self.calls: list[list[str]] = []
        self.git_version = git_version
        self.uv_code = uv_code

    def __call__(self, argv, timeout):
        self.calls.append(list(argv))
        if list(argv[1:]) == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, self.git_version, "")
        return subprocess.CompletedProcess(argv, self.uv_code, "Resolved 41 packages\nAudited 39 packages\n", "")

    @property
    def syncs(self):
        return [c for c in self.calls if c[1:2] == ["sync"]]


class FakeEnv:
    def __init__(self, value=None, kind=None):
        self.value, self.kind = value, kind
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


class FakeTasks:
    def __init__(self):
        self.tasks: dict[str, str] = {}
        self.calls: list = []

    def name(self, home):
        return "\\self-learn\\host-" + hashlib.sha256(str(home).encode()).hexdigest()[:16]

    def state(self, name):
        return self.tasks.get(name, "missing")

    def register(self, name, command, home):
        self.calls.append(("register", name, command, home))
        self.tasks[name] = "stopped"

    def start(self, name):
        self.calls.append(("start", name))
        self.tasks[name] = "running"

    def unregister(self, name):
        self.calls.append(("unregister", name))
        self.tasks.pop(name, None)


class Profile:
    def __init__(self, root: Path):
        self.root = root
        self.user = root / "user"
        self.claude = self.user / ".claude"
        self.settings = self.claude / "settings.json"
        self.local = self.user / "AppData" / "Local"
        self.manifest = self.local / "self-learn" / "install" / "manifest.json"
        self.ledger = root / "ledger"
        self.tools = root / "tools"
        self.lines: list[str] = []
        self.runner = FakeRunner()
        self.env = FakeEnv()
        self.tasks = FakeTasks()
        self.writes: list = []
        if WINDOWS:
            self.scripts = Path(sysconfig.get_path("scripts"))
            self.ui_scripts = PLUGIN / "ui" / ".venv" / "Scripts"
        else:
            self.scripts = root / "venv" / "Scripts"
            self.ui_scripts = root / "uivenv" / "Scripts"

    def ctx(self, **changes):
        base = install_windows.default_context()
        fields = dict(
            scripts_dir=self.scripts, ui_scripts_dir=self.ui_scripts, uv=str(self.tools / "uv.exe"),
            git=str(self.tools / "git.exe"), run=self.runner, user_env=self.env, tasks=self.tasks,
            out=self.lines.append,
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

    def snapshot(self):
        """Every entry under the root: links with their stored target,
        folders, and files with their bytes' digest."""
        found = {}

        def walk(folder: Path):
            for entry in sorted(os.scandir(folder), key=lambda e: e.name):
                path = Path(entry.path)
                rel = path.relative_to(self.root).as_posix()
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
        raw = self.settings.read_bytes()
        return json.loads(raw.decode("utf-8-sig"))

    def manifest_data(self):
        return json.loads(self.manifest.read_text(encoding="utf-8"))


@pytest.fixture
def profile(tmp_path, monkeypatch):
    root = tmp_path / "Prof ilé"
    p = Profile(root)
    for name, value in (("USERPROFILE", p.user), ("HOME", p.user), ("APPDATA", p.user / "AppData" / "Roaming"),
                        ("LOCALAPPDATA", p.local), ("SELF_LEARN_HOME", p.ledger),
                        ("XDG_CACHE_HOME", root / "cache"), ("CLAUDE_CONFIG_DIR", p.claude),
                        ("SELF_LEARN_CLAUDE_DIR", p.claude), ("TEMP", root / "temp"), ("TMP", root / "temp")):
        monkeypatch.setenv(name, str(value))
    (root / "temp").mkdir(parents=True)
    monkeypatch.setattr(tempfile, "tempdir", str(root / "temp"))  # the temporary folder is the profile's too
    (p.user / ".local" / "bin").mkdir(parents=True)
    (p.user / ".local" / "bin" / "claude.exe").write_bytes(b"")
    (p.user / "AppData" / "Roaming").mkdir(parents=True)
    p.local.mkdir(parents=True)
    p.tools.mkdir()
    for tool in ("uv.exe", "git.exe"):
        (p.tools / tool).write_bytes(b"")
    if not WINDOWS:
        p.scripts.mkdir(parents=True)
        for program in ("self-learn.exe", "self-learn-hook.exe", "self-learn-supervise.exe"):
            (p.scripts / program).write_bytes(b"")
        p.ui_scripts.mkdir(parents=True)
        (p.ui_scripts / "self-learn-ui.exe").write_bytes(b"")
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
    text = json.dumps(UNRELATED, indent=4) + "\n"
    if crlf:
        text = text.replace("\n", "\r\n")
    return (b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8")


# ================================================ both systems: the steps


def test_dry_run_prints_every_step_and_changes_nothing(profile):
    profile.claude.mkdir()
    profile.settings.write_bytes(_unrelated_bytes())
    before = profile.snapshot()
    code = profile.run("--dry-run", "--add-to-path")
    assert code == 0, profile.out
    assert profile.snapshot() == before
    assert not profile.writes, profile.writes
    assert profile.runner.syncs == [] and profile.env.writes == [] and profile.tasks.calls == []
    out = profile.out
    for line in ("[dry] sync", "[dry] link  ", f"skills{os.sep}self-learn", f"commands{os.sep}self-learn",
                 "add   SessionStart session-start", "add   PostToolUse read-observed",
                 "[dry] write", "[dry] add   ", "skip  no task registered", "dry run: nothing was changed"):
        assert line in out, (line, out)


def test_install_places_the_links_the_hooks_and_the_manifest(profile):
    code = profile.run()
    assert code == 0, profile.out
    for link, target in ((profile.claude / "skills" / "self-learn", PLUGIN / "skills" / "self-learn"),
                         (profile.claude / "commands" / "self-learn", PLUGIN / "commands")):
        assert links.is_managed(link) and install_windows._same_path(links.read_target(link), target)
        assert fsops.is_link(link)
    assert (profile.claude / "skills" / "self-learn" / "SKILL.md").is_file()
    assert (profile.claude / "commands" / "self-learn" / "teach.md").is_file()
    assert _observers(profile.settings_data()) == _expected(profile)
    assert [c[1:] for c in profile.runner.syncs] == [
        ["sync", "--locked", "--project", str(PLUGIN / "cli"), "--extra", "desktop"],
        ["sync", "--locked", "--project", str(PLUGIN / "ui")],
    ]
    assert "Audited 39 packages" in profile.out  # uv's output is shown
    manifest = profile.manifest_data()
    ids = {e["id"] for e in manifest["entries"]}
    assert {"uv:cli", "uv:ui", "skill", "commands", "settings", "hook:session-start", "hook:read-observed"} <= ids
    for entry in manifest["entries"]:
        assert "before" in entry or entry["kind"] in ("command", "file-edit")
        if entry["kind"] in ("junction", "file", "settings-hook", "file-edit"):
            assert entry.get("sha256"), entry
            assert _inside(entry["path"], profile.root)
    hooks = {e["id"]: e for e in manifest["entries"] if e["kind"] == "settings-hook"}
    assert hooks["hook:session-start"]["sha256"] == install_windows._handler_sha(_expected(profile)[0][2])
    settings = next(e for e in manifest["entries"] if e["id"] == "settings")
    assert settings["before_sha256"] is None and settings["backup"] is None  # it created the file
    assert settings["sha256"] == hashlib.sha256(profile.settings.read_bytes()).hexdigest()
    assert "note  " in profile.out and "--add-to-path" in profile.out  # the PATH line, printed only
    assert profile.env.writes == [] and profile.tasks.calls == []


def test_a_second_install_changes_nothing(profile):
    assert profile.run() == 0
    after_first = profile.snapshot()
    profile.writes.clear()
    assert profile.run() == 0, profile.out
    assert profile.snapshot() == after_first
    assert not profile.writes, profile.writes
    assert "ok    " in profile.out and "write" not in profile.out


def test_unrelated_hooks_survive_and_uninstall_puts_the_bytes_back(profile):
    profile.claude.mkdir()
    original = _unrelated_bytes(crlf=True, bom=True)
    profile.settings.write_bytes(original)
    assert profile.run() == 0, profile.out
    raw = profile.settings.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") and b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")
    data = profile.settings_data()
    assert _observers(data) == _expected(profile)  # exactly the two, once each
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
    assert "kept  the cli project's environment" in profile.out
    assert PLUGIN.joinpath("skills", "self-learn", "SKILL.md").is_file()  # the target is untouched


def test_what_the_user_changed_survives_uninstall_and_is_reported(profile):
    assert profile.run() == 0
    data = profile.settings_data()
    for item in data["hooks"]["PostToolUse"]:
        for handler in item["hooks"]:
            if handler.get("args") == ["read-observed"]:
                handler["timeout"] = 9  # the user's edit of self-learn's entry
    data["hooks"]["Stop"] = [{"matcher": "", "hooks": [{"type": "command", "command": "C:\\tools\\bye.exe"}]}]
    profile.settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    commands = profile.claude / "commands" / "self-learn"
    links.remove(commands)
    commands.mkdir()
    (commands / "mine.md").write_text("my own command\n", encoding="utf-8")

    code = profile.run("--uninstall")
    assert code == install_windows.EXIT_LEFT, profile.out
    out = profile.out
    assert "left  the read-observed entry was changed since the install" in out
    assert f"left  {commands} is now a folder or a file" in out
    after = profile.settings_data()
    assert [o[2]["args"] for o in _observers(after)] == [["read-observed"]]
    assert _observers(after)[0][2]["timeout"] == 9
    assert after["hooks"]["Stop"][0]["hooks"][0]["command"] == "C:\\tools\\bye.exe"
    assert (commands / "mine.md").read_text(encoding="utf-8") == "my own command\n"
    assert not (profile.claude / "skills" / "self-learn").exists()
    left = {e["id"] for e in profile.manifest_data()["entries"]}
    assert "hook:read-observed" in left and "commands" in left and "skill" not in left
    assert "kept " in out and str(profile.manifest) in out


def test_entries_it_did_not_make_are_reported_and_never_replaced(profile):
    skill = profile.claude / "skills" / "self-learn"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("someone's own skill\n", encoding="utf-8")
    foreign = {"type": "command", "command": "C:\\old checkout\\Scripts\\self-learn-hook.exe",
               "args": ["session-start"]}
    profile.settings.write_text(json.dumps(
        {"hooks": {"SessionStart": [{"matcher": "", "hooks": [foreign]}]}}, indent=2) + "\n", encoding="utf-8")
    code = profile.run()
    assert code == install_windows.EXIT_LEFT, profile.out
    assert f"left  {skill} is a folder, a file or a link" in profile.out
    assert "left  a session-start hook this installer did not write" in profile.out
    assert (skill / "SKILL.md").read_text(encoding="utf-8") == "someone's own skill\n"
    data = profile.settings_data()
    assert [o[2] for o in _observers(data) if o[2]["args"] == ["session-start"]] == [foreign]  # no second one
    assert [o[2]["args"] for o in _observers(data)].count(["read-observed"]) == 1
    profile.run("--uninstall")
    assert (skill / "SKILL.md").is_file()
    assert [o[2] for o in _observers(profile.settings_data())] == [foreign]


def test_a_link_someone_else_made_to_the_same_place_is_left_alone(profile):
    skill = profile.claude / "skills" / "self-learn"
    skill.parent.mkdir(parents=True)
    links.create(skill, PLUGIN / "skills" / "self-learn", directory=True)
    assert profile.run() == 0, profile.out
    assert "made by someone else" in profile.out
    assert "skill" not in {e["id"] for e in profile.manifest_data()["entries"]}
    assert profile.run("--uninstall") == 0
    assert links.is_managed(skill)


@pytest.mark.parametrize("broken", ["checkout", "uv", "git", "git-not-windows", "claude", "python", "host-gate"])
def test_a_failed_check_is_one_line_and_changes_nothing(profile, broken):
    before = profile.snapshot()
    changes: dict = {}
    argv = []
    expect = {
        "checkout": "not running from a self-learn source checkout",
        "uv": "uv not found",
        "git": "Git for Windows not found",
        "git-not-windows": "is not Git for Windows",
        "claude": "Claude Code not found",
        "python": "Python 3.11 (64-bit) is not supported",
        "host-gate": "--register-host: the background host (self-learn serve) is not available",
    }[broken]
    if broken == "checkout":
        changes["plugin"] = None
    elif broken == "uv":
        changes["uv"] = None
    elif broken == "git":
        changes["git"] = None
    elif broken == "git-not-windows":
        profile.runner.git_version = "git version 2.47.1\n"
    elif broken == "claude":
        (profile.user / ".local" / "bin" / "claude.exe").unlink()
        before = profile.snapshot()
        changes["find_claude"] = lambda: (None, "no native claude.exe on PATH or at X")
    elif broken == "python":
        changes["python"] = (3, 11)
    elif broken == "host-gate":
        argv = ["--register-host"]
    code = profile.run(*argv, **changes)
    assert code == install_windows.EXIT_REFUSED
    problems = [line for line in profile.lines if line.startswith("self-learn-install: ")]
    assert len(problems) == 2 and expect in problems[0] and problems[1].endswith("nothing was changed"), profile.lines
    assert profile.snapshot() == before and not profile.writes
    assert profile.runner.syncs == [] and profile.tasks.calls == []


def test_an_unreadable_settings_file_refuses_before_anything_changes(profile):
    profile.claude.mkdir()
    profile.settings.write_bytes(b'{"hooks": ')
    before = profile.snapshot()
    assert profile.run() == install_windows.EXIT_REFUSED
    assert "unparseable" in profile.out and "nothing was changed" in profile.out
    assert profile.snapshot() == before and profile.runner.syncs == []


def test_repair_redoes_what_is_gone_and_only_that(profile):
    assert profile.run("--repair") == install_windows.EXIT_REFUSED  # nothing recorded yet
    assert "nothing recorded to repair" in profile.out
    assert profile.run() == 0
    installed = profile.snapshot()
    links.remove(profile.claude / "skills" / "self-learn")
    data = profile.settings_data()
    data["hooks"].pop("SessionStart")
    profile.settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    syncs = len(profile.runner.syncs)
    assert profile.run("--repair") == 0, profile.out
    assert "redo " in profile.out
    assert len(profile.runner.syncs) == syncs  # the programs are there: no uv sync
    assert links.is_managed(profile.claude / "skills" / "self-learn")
    assert _observers(profile.settings_data()) == [_expected(profile)[1], _expected(profile)[0]]
    assert profile.snapshot().keys() == installed.keys() | {
        k for k in profile.snapshot() if "settings.json.self-learn-bak." in k}
    if not WINDOWS:  # on Windows the programs are the runner's real ones
        (profile.scripts / "self-learn-supervise.exe").unlink()
        assert profile.run("--repair") == 0
        assert len(profile.runner.syncs) == syncs + 2  # a program is gone: uv sync again


def test_add_to_path_records_the_previous_value_and_uninstall_restores_it(profile):
    profile.env = FakeEnv("C:\\Tools;%USERPROFILE%\\bin", install_windows.REG_EXPAND_SZ)
    assert profile.run("--add-to-path") == 0, profile.out
    folder = str(profile.scripts)
    assert profile.env.value == f"C:\\Tools;%USERPROFILE%\\bin;{folder}"
    assert profile.env.kind == install_windows.REG_EXPAND_SZ
    entry = next(e for e in profile.manifest_data()["entries"] if e["id"] == "path")
    assert entry["before"] == "C:\\Tools;%USERPROFILE%\\bin" and entry["written"] == profile.env.value
    writes = len(profile.env.writes)
    assert profile.run() == 0 and len(profile.env.writes) == writes  # recorded: kept, not added twice
    assert profile.run("--uninstall") == 0, profile.out
    assert (profile.env.value, profile.env.kind) == ("C:\\Tools;%USERPROFILE%\\bin", install_windows.REG_EXPAND_SZ)


def test_a_path_the_user_changed_after_the_install_is_left(profile):
    assert profile.run("--add-to-path") == 0
    assert profile.env.value == str(profile.scripts) and profile.env.kind == install_windows.REG_EXPAND_SZ
    profile.env.value += ";C:\\Mine"
    assert profile.run("--uninstall") == install_windows.EXIT_LEFT
    assert "left  the user PATH changed since the install" in profile.out
    assert profile.env.value == f"{profile.scripts};C:\\Mine"


def test_the_host_task_is_opt_in_and_only_its_own_is_removed(profile, monkeypatch):
    assert profile.run() == 0
    assert profile.tasks.calls == []  # nothing scheduled without the option
    monkeypatch.setitem(capabilities.AVAILABLE, "background", True)
    monkeypatch.setitem(capabilities.AVAILABLE, "supervisor", True)
    other = "\\self-learn\\host-someone-else"
    profile.tasks.tasks[other] = "running"
    assert profile.run("--register-host") == 0, profile.out
    name = profile.tasks.name(profile.ledger)
    assert profile.tasks.calls == [("register", name, [str(profile.scripts / "self-learn.exe"), "serve"],
                                    profile.ledger)]
    assert profile.tasks.state(name) == "stopped"  # registered, never started
    assert profile.run("--register-host", "--start") == 0
    assert profile.tasks.calls[-1] == ("start", name)
    assert profile.run("--uninstall") == 0, profile.out
    assert profile.tasks.calls[-1] == ("unregister", name)
    assert profile.tasks.tasks == {other: "running"}


def test_a_host_task_it_did_not_register_is_left(profile, monkeypatch):
    monkeypatch.setitem(capabilities.AVAILABLE, "background", True)
    monkeypatch.setitem(capabilities.AVAILABLE, "supervisor", True)
    name = profile.tasks.name(profile.ledger)
    profile.tasks.tasks[name] = "running"
    assert profile.run("--register-host") == install_windows.EXIT_LEFT
    assert "was not registered by this installer" in profile.out
    assert profile.tasks.calls == []
    profile.run("--uninstall")
    assert profile.tasks.tasks == {name: "running"}


def test_options_that_do_not_go_together_are_usage_errors(profile):
    for argv in (["--start"], ["--uninstall", "--repair"], ["--uninstall", "--add-to-path"]):
        with pytest.raises(SystemExit) as exc:
            profile.run(*argv)
        assert exc.value.code == 2
    assert not profile.writes


def test_the_extension_point_is_a_list_of_steps():
    keys = [step.key for step in install_windows.STEPS]
    assert keys == ["uv", "skill", "commands", "hooks", "path", "host"]
    assert all(isinstance(step, install_windows.Step) for step in install_windows.STEPS)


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
def test_windows_main_does_not_refuse_and_checks_the_real_machine(profile):
    """The real checks on the runner: its Git for Windows (``git --version``
    through the process facade) and its uv; claude.exe is the stand-in."""
    ctx = replace(install_windows.default_context(), out=profile.lines.append)
    assert ctx.plugin == PLUGIN
    assert install_windows._same_path(ctx.claude_dir, profile.claude)
    assert install_windows._same_path(ctx.state_dir, profile.manifest.parent)
    assert ctx.uv is not None and ctx.git is not None
    assert install_windows.preflight(ctx, install_windows.Options()) == []
    assert install_windows.main(["--dry-run"]) == 0


@windows
def test_windows_the_links_are_junctions(profile):
    assert profile.run() == 0, profile.out
    for link in (profile.claude / "skills" / "self-learn", profile.claude / "commands" / "self-learn"):
        import stat

        assert link.lstat().st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
    assert profile.run("--uninstall") == 0
    assert not (profile.claude / "skills" / "self-learn").exists()
    assert (PLUGIN / "skills" / "self-learn" / "SKILL.md").is_file()


@windows
@ci_only
def test_windows_add_to_path_writes_the_registry_and_uninstall_restores_it(profile):
    import winreg

    key = f"Software\\self-learn-test-{uuid4().hex[:12]}"
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as handle:
            winreg.SetValueEx(handle, "Path", 0, winreg.REG_EXPAND_SZ, "C:\\Tools;%SystemRoot%")
        registry = install_windows.RegistryEnvironment(key=key)
        assert profile.run("--add-to-path", user_env=registry) == 0, profile.out
        assert registry.read() == (f"C:\\Tools;%SystemRoot%;{profile.scripts}", winreg.REG_EXPAND_SZ)
        assert profile.run("--uninstall", user_env=registry) == 0, profile.out
        assert registry.read() == ("C:\\Tools;%SystemRoot%", winreg.REG_EXPAND_SZ)
        events = [w for w in profile.writes if w[0] in _REGISTRY_EVENTS]
        leaf = key.split("\\")[-1]
        opened = [w for w in events if w[0] == "winreg.CreateKey"]
        assert opened and all(leaf in w[1] for w in opened), events  # only the scratch key was opened to write
        assert not any("Environment" in w[1] for w in events), events
    finally:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)


@windows
@ci_only
def test_windows_register_host_creates_the_task_and_uninstall_removes_it(profile, monkeypatch):
    from self_learn.primitives import _supervisor_tasks as tasks

    monkeypatch.setitem(capabilities.AVAILABLE, "background", True)
    monkeypatch.setitem(capabilities.AVAILABLE, "supervisor", True)
    real = install_windows.SupervisorTasks()
    name = supervisor.host_name(profile.ledger)
    try:
        assert profile.run("--register-host", tasks=real) == 0, profile.out
        found = tasks.query(name)
        assert isinstance(found, tuple), found
        assert supervisor.status(name).state == "stopped"  # registered, not started
        assert profile.run("--uninstall", tasks=real) == 0, profile.out
        assert tasks.query(name) is None
    finally:
        found = tasks.query(name)
        if isinstance(found, tuple):
            if found[0] in tasks.RUNNING_STATES:
                tasks.end(name, timeout=30)
            tasks._schtasks("/Delete", name, ["/TN", name, "/F"], 30)
        assert tasks.query(name) is None, f"cleanup: {name} is still registered"
