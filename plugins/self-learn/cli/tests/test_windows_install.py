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
#
# What the audit sees, each kind with a positive control in
# test_the_write_audit_catches_each_kind_of_write: file-system writes made
# through the standard library (open for writing, mkdir, rmdir, remove,
# rename/replace, links, chmod), every child process (subprocess.Popen, so
# a real schtasks or uv), registry keys opened or created for writing and
# registry values set or deleted (winreg), and on Windows the two pywin32
# calls that name a path to write: win32file.CreateFile with write, delete
# or create access, and win32security.SetNamedSecurityInfo. Writes made
# through a handle (DeviceIoControl, SetFileInformationByHandle) are seen
# through the CreateFile that opened it. Nothing else is claimed.

_RECORDERS: list[list] = []
_FILE_EVENTS = {"os.mkdir": 0, "os.rmdir": 0, "os.remove": 0, "os.rename": (0, 1), "os.symlink": 1,
                "os.link": (0, 1), "os.chmod": 0, "os.truncate": 0, "os.utime": 0, "shutil.rmtree": 0,
                "shutil.move": (0, 1), "shutil.copyfile": 1}
_KEY_EVENTS = ("winreg.OpenKey", "winreg.CreateKey", "winreg.DeleteKey")
_VALUE_EVENTS = ("winreg.SetValue", "winreg.DeleteValue")
#: KEY_SET_VALUE, KEY_CREATE_SUB_KEY, DELETE, WRITE_DAC, WRITE_OWNER
_KEY_WRITE = 0x0002 | 0x0004 | 0x00010000 | 0x00040000 | 0x00080000
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
_REGISTRY = ("registry-key", "registry-value")


def _record(entry):
    for recorder in _RECORDERS:
        recorder.append(entry)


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
        elif event in _KEY_EVENTS:
            access = args[2] if len(args) > 2 else 0
            if event != "winreg.OpenKey" or (isinstance(access, int) and access & _KEY_WRITE):
                _record(("registry-key", str(args[1])))
            return
        elif event in _VALUE_EVENTS:
            _record(("registry-value", str(args[1])))
            return
        elif event == "subprocess.Popen":
            _record(("process", repr(args[1])))
            return
        for path in paths:
            # Bytecode the interpreter caches beside a module it imports for
            # the first time is not the installer's write.
            if isinstance(path, (str, bytes, os.PathLike)) and "__pycache__" not in os.fsdecode(path):
                _record((event, os.path.abspath(os.fsdecode(path))))
    except Exception:  # noqa: BLE001 - an audit hook must never raise
        pass


sys.addaudithook(_audit)


def _inside(path: str, root: Path) -> bool:
    here = os.path.normcase(os.path.abspath(path))
    top = os.path.normcase(os.path.abspath(root))
    return here == top or here.startswith(top + os.sep)


@pytest.fixture(autouse=True)
def _win32_audit(monkeypatch):
    """Windows: the pywin32 calls that name a path to write, recorded."""
    if not WINDOWS:
        return
    import win32con
    import win32file
    import win32security

    create, secure = win32file.CreateFile, win32security.SetNamedSecurityInfo
    writes = win32con.GENERIC_WRITE | win32con.GENERIC_ALL | 0x00010000 | 0x00040000 | 0x00080000 | 0x0100 | 0x0002

    def recording_create(name, access, *rest):
        disposition = rest[2] if len(rest) > 2 else win32con.OPEN_EXISTING
        if _RECORDERS and (access & writes or disposition != win32con.OPEN_EXISTING):
            _record(("win32file.CreateFile", os.path.abspath(str(name))))
        return create(name, access, *rest)

    def recording_secure(name, *rest):
        if _RECORDERS:
            _record(("win32security.SetNamedSecurityInfo", os.path.abspath(str(name))))
        return secure(name, *rest)

    monkeypatch.setattr(win32file, "CreateFile", recording_create)
    monkeypatch.setattr(win32security, "SetNamedSecurityInfo", recording_secure)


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
        self.unreadable = False

    def name(self, home):
        return "\\self-learn\\host-" + hashlib.sha256(str(home).encode()).hexdigest()[:16]

    def definition(self, name):
        if self.unreadable:
            raise install_windows.InstallError(f"Task Scheduler did not answer about {name} (stand-in)")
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
        #: A registry key the run may write (the CI registry test's scratch
        #: key); child processes are allowed only where a test says so.
        self.registry_ok: str | None = None
        self.processes_ok = False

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
        ctx = self.ctx(**changes)
        # Guard: never run against anything outside the scratch profile (a
        # test that restored the real environment fails here, before the
        # installer looks at anything).
        for where in (ctx.claude_dir, ctx.state_dir, ctx.lock_path, ctx.ledger_home):
            assert _inside(str(where), self.root), f"the context escapes the scratch profile: {where}"
        recorder: list = []
        _RECORDERS.append(recorder)
        try:
            code = install_windows.execute(list(argv), ctx)
        finally:
            _RECORDERS.remove(recorder)
        self.writes.extend(recorder)
        outside = [w for w in recorder if w[0] not in (*_REGISTRY, "process") and not _inside(w[1], self.root)]
        assert not outside, f"writes outside the scratch profile: {outside}"
        keys = [w for w in recorder if w[0] == "registry-key"]
        values = [w for w in recorder if w[0] == "registry-value"]
        allowed = self.registry_ok
        stray = [w for w in keys if allowed is None or not (w[1] == allowed or w[1].startswith(allowed + "\\"))]
        assert not stray and (allowed is not None or not values), f"registry writes outside the scratch key: {keys + values}"
        processes = [w for w in recorder if w[0] == "process"]
        assert self.processes_ok or not processes, f"processes started by the run: {processes}"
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
                    try:
                        found[rel] = ("file", hashlib.sha256(path.read_bytes()).hexdigest())
                    except PermissionError:
                        # Windows: a lock sidecar someone holds cannot be read.
                        if not path.name.endswith(".lck"):
                            raise
                        found[rel] = ("file", "held")

        walk(self.root)
        return found

    def settings_data(self):
        return json.loads(self.settings.read_bytes().decode("utf-8-sig"))

    def write_settings(self, data):
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        self.settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


@pytest.fixture
def profile(tmp_path, monkeypatch):
    return _new_profile(tmp_path / "Prof ilé", monkeypatch)


def _new_profile(root: Path, monkeypatch) -> Profile:
    """A scratch profile at *root*, with the environment pointing at it."""
    root.mkdir(parents=True)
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
    assert not (profile.local / "self-learn").exists(), "a dry run takes no lock and makes no state folder"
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
    assert {"uv:ui", "skill", "commands", "settings"} <= ids
    assert all(e.get("status", "done") == "done" for e in data["entries"])
    settings = next(e for e in data["entries"] if e["id"] == "settings")
    assert settings["baseline"] == {"absent": True} and settings["pending"] is None
    assert settings["hooks"] == ["hook:session-start", "hook:read-observed"]
    assert settings["written_sha256"] == hashlib.sha256(profile.settings.read_bytes()).hexdigest()
    assert data["version"] == install_windows.MANIFEST_VERSION
    # Positive control for the write audit on a real run: the settings
    # write and the junctions are recorded (inside the profile).
    assert any(w[0] == "os.rename" and _inside(w[1], profile.claude) for w in profile.writes), profile.writes
    assert (profile.state / install_windows.LOCK_NAME).is_file()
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
    own = (profile.state,)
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
    left = {e["id"]: e for e in profile.manifest_data()["entries"]}
    assert left["settings"]["hooks"] == ["hook:read-observed"]
    assert "commands" in left and "skill" not in left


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
def test_a_failed_check_is_one_line_and_changes_nothing(profile, broken, monkeypatch):
    changes: dict = {}
    argv = []
    if broken == "checkout":
        changes["plugin"] = None
    elif broken == "uv":
        changes.update(uv=None, uv_problem="uv not found (no uv.exe on PATH)")
    elif broken == "uv-override":
        found, why = install_windows.find_uv(env={"UV": "uv.exe", "PATH": ""}, checkout=profile.plugin)
        changes.update(uv=found, uv_problem=why)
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
        # The gate itself: with the host's capabilities off (they are on
        # since S-196), --register-host is refused before anything changes.
        from self_learn.primitives import capabilities

        monkeypatch.setitem(capabilities.AVAILABLE, "background", False)
        monkeypatch.setitem(capabilities.AVAILABLE, "supervisor", False)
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
        changes["check_volume"] = lambda path: (f"{path}: junction requires a local NTFS volume"
                                                if install_windows._same_path(path, profile.plugin) else None)
    before = profile.snapshot()
    code = profile.run(*argv, **changes)
    assert code == install_windows.EXIT_REFUSED
    problems = [line for line in profile.lines if line.startswith("self-learn-install: ")]
    assert len(problems) == 2 and CHECKS[broken] in problems[0], profile.lines  # one line, then the verdict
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


def test_a_lock_whose_file_was_removed_meanwhile_is_not_the_lock(profile, monkeypatch):
    """The last installer out removes the lock file while it holds it; one
    that opened the old file just before and locks it after the release
    holds nothing, so it stops with nothing changed."""
    from self_learn.primitives import locks as lock_module

    real_acquire = lock_module.acquire

    def finishing_installer_left(fd, *, path, **kw):
        lease = real_acquire(fd, path=path, **kw)
        path.unlink()  # the one finishing removed it, and a third made a new one
        path.write_bytes(b"")
        return lease

    monkeypatch.setattr(lock_module, "acquire", finishing_installer_left)
    assert profile.run() == install_windows.EXIT_REFUSED, profile.out
    assert "was finishing as this one started" in profile.out
    assert not any(profile.ctx().state_dir.glob("checkout-*.json"))
    assert not os.path.lexists(profile.claude / "skills" / "self-learn")
    assert profile.runner.syncs == []
    monkeypatch.setattr(lock_module, "acquire", real_acquire)
    assert profile.run() == 0, profile.out


def test_uninstall_removes_the_lock_files_while_it_holds_the_lock(profile, monkeypatch):
    """The lock file (and on Windows the primitive's ``.lck`` sidecar) go
    before the lock is released, never after, when the last manifest goes."""
    assert profile.run() == 0, profile.out
    lock = profile.ctx().lock_path
    seen = {}
    real_exit = install_windows._Lock.__exit__

    def recording_exit(self, *exc):
        if self._lease is not None:
            seen["at release"] = os.path.lexists(lock) or os.path.lexists(lock.with_name(lock.name + ".lck"))
        return real_exit(self, *exc)

    monkeypatch.setattr(install_windows._Lock, "__exit__", recording_exit)
    assert profile.run("--uninstall") == 0, profile.out
    assert seen == {"at release": False}
    assert not os.path.lexists(profile.ctx().state_dir)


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


def _without_baseline(data):
    """A record that names hooks but no state before them (and no baseline
    backup left to give it away): wrong in that one way only."""
    data["entries"] = [e for e in data["entries"] if e.get("role") != "baseline"]
    next(e for e in data["entries"] if e["id"] == "settings").update(baseline=None, written_sha256=None)


FORGERIES = {
    "other-checkout": lambda d, p: d.update(checkout=str(p.root / "another checkout")),
    "other-user": lambda d, p: d.update(user="S-1-5-21-0-0-0-9999"),
    "newer-version": lambda d, p: d.update(version=install_windows.MANIFEST_VERSION + 1),
    "older-version": lambda d, p: d.update(version=1),
    "baseline-backup-elsewhere": lambda d, p: next(e for e in d["entries"] if e.get("role") == "baseline").update(
        path=str(p.root / Path(next(e for e in d["entries"] if e.get("role") == "baseline")["path"]).name)),
    "baseline-digest-mismatch": lambda d, p: next(e for e in d["entries"] if e["id"] == "settings")["baseline"].update(
        sha256="0" * 64),
    "attempt-without-its-backup": lambda d, p: next(e for e in d["entries"] if e["id"] == "settings").update(
        hooks=["hook:read-observed"],
        pending={"before_sha256": "a" * 64, "backup": None, "sha256": "b" * 64, "adds": ["hook:session-start"]}),
    "hooks-without-baseline": lambda d, p: _without_baseline(d),
    "path-written-is-not-before-plus-folder": lambda d, p: d["entries"].append(
        {"id": "path", "kind": "user-env", "status": "done", "folder": str(p.scripts), "before": "C:\\A",
         "before_kind": install_windows.REG_SZ, "written": "C:\\B", "written_kind": install_windows.REG_SZ}),
    "path-type-without-value": lambda d, p: d["entries"].append(
        {"id": "path", "kind": "user-env", "status": "done", "folder": str(p.scripts), "before": None,
         "before_kind": install_windows.REG_SZ, "written": str(p.scripts), "written_kind": install_windows.REG_SZ}),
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


@pytest.mark.parametrize("forgery", list(FORGERIES) + ["corrupt", "truncated"])
def test_a_manifest_this_installer_cannot_trust_is_refused_and_nothing_changes(profile, forgery):
    profile.write_settings({"model": "opus"})  # so the settings record has a baseline backup
    profile.env = FakeEnv("C:\\B", install_windows.REG_SZ)  # what a bad PATH record could delete
    assert profile.run() == 0
    (profile.root / "victim").mkdir()
    (profile.root / "victim.txt").write_text("keep me\n", encoding="utf-8")
    (profile.root / VICTIM_BACKUP).write_text("keep me\n", encoding="utf-8")
    if forgery == "corrupt":
        profile.manifest.write_bytes(b"{not json")
    elif forgery == "truncated":
        raw = profile.manifest.read_bytes()
        profile.manifest.write_bytes(raw[: len(raw) // 2])
    else:
        _forge(profile, lambda d: FORGERIES[forgery](d, profile))
    before = profile.snapshot()
    for argv in (["--uninstall"], ["--repair"], []):
        assert profile.run(*argv) == install_windows.EXIT_REFUSED, (argv, profile.out)
        assert "nothing was changed" in profile.out
        assert "To recover by hand:" in profile.out and str(profile.manifest) in profile.out
        assert profile.snapshot() == before, argv
    assert profile.env.writes == []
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


@pytest.mark.parametrize("dangling", [False, True])
def test_a_redirected_parent_is_never_written_through(profile, tmp_path, dangling):
    elsewhere = tmp_path / "elsewhere skills"
    elsewhere.mkdir()
    profile.claude.mkdir()
    links.create(profile.claude / "skills", elsewhere, directory=True)
    if dangling:
        elsewhere.rmdir()
    assert profile.run() == install_windows.EXIT_LEFT, profile.out
    assert "is a link; a junction is never made through a redirected folder" in profile.out
    assert dangling or list(elsewhere.iterdir()) == []
    skills = f"folder:{install_windows._canon(profile.claude / 'skills')}"
    assert skills not in {e["id"] for e in profile.manifest_data()["entries"]}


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
    shims = profile.root / "shims"
    shims.mkdir()
    for shim in ("uv.cmd", "uv.bat", "uv.ps1", "uv"):
        (shims / shim).write_bytes(b"")
    monkeypatch.chdir(here)
    path = os.pathsep.join([str(inside), str(here), str(to_here), "relative", str(shims), str(good)])
    assert install_windows.path_program("uv", env={"PATH": path}, checkout=profile.plugin) == str(good / "uv.exe")
    (good / "other.exe").write_bytes(b"")
    disguised = profile.root / "disguised"
    disguised.mkdir()
    os.symlink(good / "other.exe", disguised / "uv.exe")
    for override, why in ((str(inside / "uv.exe"), "inside the checkout"), ("uv.exe", "not an absolute path"),
                          (str(good / "uvx.exe"), "not an absolute path to uv.exe"),
                          (str(profile.root / "gone" / "uv.exe"), "does not exist"),
                          (str(here / "uv.exe"), "in the current folder"),
                          (str(disguised / "uv.exe"), "does not lead to a regular uv.exe")):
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
    home = tmp_path / "user"
    for name, value in (("SELF_LEARN_HOME", tmp_path / "h"), ("XDG_CACHE_HOME", tmp_path / "c"),
                        ("USERPROFILE", home), ("HOME", home), ("APPDATA", home / "AppData" / "Roaming"),
                        ("LOCALAPPDATA", home / "AppData" / "Local"), ("CLAUDE_CONFIG_DIR", home / ".claude"),
                        ("SELF_LEARN_CLAUDE_DIR", home / ".claude"), ("TEMP", tmp_path / "t"), ("TMP", tmp_path / "t")):
        Path(value).mkdir(parents=True, exist_ok=True)
        base[name] = str(value)  # hermetic even under --noconftest
    read = json.dumps({"session_id": "s", "tool_input": {"file_path": "C:\\x\\references\\a.md"}}).encode()
    system = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32")
    for path, expect in ((f"{scripts};{system}", None), (system, b"self-learn is not on PATH")):
        env = {**base, "PATH": path}
        start = subprocess.run([str(program), "session-start"], env=env, capture_output=True, timeout=60,
                               cwd=tmp_path)
        assert start.returncode == 0, start
        assert b"Traceback" not in start.stderr, start.stderr
        # With the ledger switch on, status answers (pending lines or
        # nothing); a missing CLI is said once, never an error.
        if expect is not None:
            assert expect in start.stdout, start.stdout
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
        profile.registry_ok = key
        assert profile.run("--add-to-path", user_env=registry) == 0, profile.out
        assert registry.read() == (f"C:\\Tools;%SystemRoot%;{profile.scripts}", winreg.REG_EXPAND_SZ)
        assert profile.run("--uninstall", user_env=registry) == 0, profile.out
        assert registry.read() == ("C:\\Tools;%SystemRoot%", winreg.REG_EXPAND_SZ)
        # Positive control: the writes were seen, and every key opened for
        # writing was the scratch one (Profile.run refuses any other).
        keys = [w for w in profile.writes if w[0] == "registry-key"]
        assert keys and all(w[1] == key for w in keys), keys
        assert any(w[0] == "registry-value" and w[1] == "Path" for w in profile.writes), profile.writes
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
    profile.processes_ok = True  # supervisor.register runs the system's schtasks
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


# ============================================== fix round 2 (second review)


SETTINGS_STATES = ["symlink", "claude-folder-link", "directory", "read-only", "empty", "not-json"]


@pytest.mark.parametrize("state", SETTINGS_STATES)
def test_a_settings_file_that_cannot_be_written_safely_is_refused_with_the_entries(profile, state):
    """BLOCKER-1: a link (at settings.json or the Claude folder), a folder,
    a read-only file, an empty or unparseable file are refused before
    anything is written, with the two entries printed for adding by hand;
    a link is never replaced by a regular file."""
    dotfiles = profile.root / "dotfiles"
    dotfiles.mkdir()
    (dotfiles / "settings.json").write_text('{"model": "opus"}\n', encoding="utf-8")
    profile.claude.mkdir()
    if state == "symlink":
        os.symlink(dotfiles / "settings.json", profile.settings)
    elif state == "claude-folder-link":
        profile.claude.rmdir()
        os.symlink(dotfiles, profile.claude, target_is_directory=True)
    elif state == "directory":
        profile.settings.mkdir()
    elif state == "read-only":
        profile.settings.write_text('{"model": "opus"}\n', encoding="utf-8")
        os.chmod(profile.settings, stat.S_IREAD)
    elif state == "empty":
        profile.settings.write_bytes(b"")
    else:
        profile.settings.write_bytes(b"{nope")
    before = profile.snapshot()
    try:
        assert profile.run() == install_windows.EXIT_REFUSED, profile.out
        assert profile.snapshot() == before
        assert "nothing was changed" in profile.out
        if state == "claude-folder-link":
            assert "is a link, which self-learn's own writers refuse" in profile.out
        else:
            assert '"session-start"' in profile.out and '"read-observed"' in profile.out, profile.out
        if state == "symlink":
            assert profile.settings.is_symlink()
            assert "never replaces it with a file" in profile.out
        assert (dotfiles / "settings.json").read_text(encoding="utf-8") == '{"model": "opus"}\n'
        assert profile.runner.syncs == []
    finally:
        if state == "read-only":
            os.chmod(profile.settings, stat.S_IREAD | stat.S_IWRITE)


def test_a_settings_file_another_program_holds_is_left_unchanged_and_the_next_run_finishes(profile, monkeypatch):
    """BLOCKER-1 (locked) and BLOCKER-2: a replace that fails leaves the file
    and the profile as they were and a manifest the next run accepts."""
    profile.write_settings({"model": "opus"})
    original = profile.settings.read_bytes()
    real = install_windows._replace_once

    def held(src, dst):
        if install_windows._same_path(dst, profile.settings):
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return real(src, dst)

    monkeypatch.setattr(install_windows, "_replace_once", held)
    assert profile.run() == install_windows.EXIT_REFUSED, profile.out
    assert "could not be written" in profile.out and "nothing was changed in it" in profile.out
    assert profile.settings.read_bytes() == original
    assert not list(profile.claude.glob("settings.json.self-learn-bak.*"))
    settings = next((e for e in profile.manifest_data()["entries"] if e["id"] == "settings"), None)
    assert settings is None or settings["pending"] is None
    monkeypatch.setattr(install_windows, "_replace_once", real)
    assert profile.run() == 0, profile.out
    assert len(_observers(profile.settings_data())) == 2
    assert profile.run("--uninstall") == 0, profile.out
    assert profile.settings.read_bytes() == original


def test_retries_exhausted_leave_a_manifest_the_next_install_and_uninstall_accept(profile):
    """BLOCKER-2: three edits in a row exhaust the retries; the next install
    succeeds and uninstall puts back what the person had."""
    profile.write_settings({"model": "a"})
    profile.checkpoints["settings-before-compare"] = lambda: profile.write_settings({"model": str(uuid4())})
    assert profile.run() == install_windows.EXIT_REFUSED, profile.out
    assert "kept changing" in profile.out
    profile.checkpoints.clear()
    theirs = profile.settings.read_bytes()
    assert profile.run() == 0, profile.out
    assert len(_observers(profile.settings_data())) == 2
    assert profile.run("--repair") == 0, profile.out
    assert profile.run("--uninstall") == 0, profile.out
    assert profile.settings.read_bytes() == theirs
    assert not list(profile.claude.glob("settings.json.self-learn-bak.*"))
    assert not profile.manifest.exists()


@pytest.mark.parametrize("where", ["settings-before-compare", "settings-after-replace"])
@pytest.mark.parametrize("then", ["install", "repair", "uninstall"])
def test_an_interrupted_settings_write_is_settled_by_the_next_run(profile, where, then):
    """MAJOR-1/BLOCKER-2: a run stopped after recording its attempt (before
    or after the replace) leaves it pending; the next install, repair or
    uninstall settles it by comparing the file with what would have been
    written, and uninstall then restores the original bytes."""
    profile.write_settings({"model": "opus"})
    original = profile.settings.read_bytes()

    def killed():
        raise RuntimeError("the run was stopped here")

    profile.checkpoints[where] = killed
    assert profile.run() == install_windows.EXIT_REFUSED, profile.out
    settings = next(e for e in profile.manifest_data()["entries"] if e["id"] == "settings")
    assert settings["pending"] is not None
    profile.checkpoints.clear()
    argv = {"install": [], "repair": ["--repair"], "uninstall": ["--uninstall"]}[then]
    assert profile.run(*argv) == 0, profile.out
    assert ("had landed" if where == "settings-after-replace" else "had not landed") in profile.out
    if then != "uninstall":
        assert len(_observers(profile.settings_data())) == 2
        assert profile.run("--uninstall") == 0, profile.out
    assert profile.settings.read_bytes() == original
    assert not list(profile.claude.glob("settings.json.self-learn-bak.*"))


def test_a_settings_file_created_during_the_first_attempt_becomes_the_baseline(profile):
    """MAJOR-1: Claude Code creates settings.json while the first attempt
    runs; the retry records that file as the baseline, so uninstall never
    deletes it, even when only the installer's entries remain."""
    done = []

    def claude_starts():
        if not done:
            profile.write_settings({"model": "sonnet"})
            done.append(1)

    profile.checkpoints["settings-before-compare"] = claude_starts
    assert profile.run() == 0, profile.out
    settings = next(e for e in profile.manifest_data()["entries"] if e["id"] == "settings")
    assert settings["baseline"]["absent"] is False
    data = profile.settings_data()
    del data["model"]
    profile.write_settings(data)
    assert profile.run("--uninstall") == 0, profile.out
    assert profile.settings.exists() and profile.settings_data() == {}


def test_the_baseline_backup_survives_a_retried_first_write_and_repairs(profile):
    """MAJOR-1: a retry of the first write keeps the pre-install backup as
    the baseline (the bytes actually replaced); repairs never prune it."""
    profile.write_settings({"model": "opus"})
    done: list[bytes] = []

    def edit_once():
        if not done:
            profile.write_settings({"model": "sonnet"})
            done.append(profile.settings.read_bytes())  # CRLF on Windows

    profile.checkpoints["settings-before-compare"] = edit_once
    assert profile.run() == 0, profile.out
    profile.checkpoints.clear()
    replaced = done[0]
    assert b'"sonnet"' in replaced
    for _ in range(3):
        _drop_session_start(profile)
        assert profile.run("--repair") == 0, profile.out
    entries = profile.manifest_data()["entries"]
    baseline = [e for e in entries if e.get("role") == "baseline"]
    assert len(baseline) == 1 and Path(baseline[0]["path"]).read_bytes() == replaced
    assert profile.run("--uninstall") == 0, profile.out
    assert profile.settings.read_bytes() == replaced


def test_uninstall_restores_bytes_only_when_they_lose_nothing(profile):
    """BLOCKER-3: the pre-install bytes go back only when they equal what
    removing this installer's entries leaves; a later edit is kept, and a
    file the installer created is removed only when it holds nothing else."""
    profile.write_settings({"model": "opus"})
    assert profile.run() == 0
    data = profile.settings_data()
    data["permissions"] = {"allow": ["Bash(ls)"]}
    profile.write_settings(data)
    assert profile.run("--uninstall") == 0, profile.out
    assert profile.settings_data() == {"model": "opus", "permissions": {"allow": ["Bash(ls)"]}}
    profile.settings.unlink()
    assert profile.run() == 0
    data = profile.settings_data()
    data["model"] = "haiku"
    profile.write_settings(data)
    assert profile.run("--uninstall") == 0, profile.out
    assert profile.settings_data() == {"model": "haiku"}


def test_an_unreadable_task_never_wedges_uninstall(profile, monkeypatch):
    """MAJOR-2: when Task Scheduler cannot be read, uninstall still undoes
    every other step, keeps the task on record, and finishes on a later run."""
    _open_host_gate(monkeypatch)
    fresh = profile.snapshot()
    assert profile.run("--register-host") == 0, profile.out
    profile.tasks.unreadable = True
    assert profile.run("--uninstall") == install_windows.EXIT_REFUSED, profile.out
    assert "left  that step failed" in profile.out
    assert not os.path.lexists(profile.claude / "skills" / "self-learn")
    assert not profile.settings.exists()
    assert [e["id"] for e in profile.manifest_data()["entries"]] == ["host"]
    profile.tasks.unreadable = False
    assert profile.run("--uninstall") == 0, profile.out
    assert profile.tasks.definitions == {}
    assert profile.snapshot() == fresh


@pytest.mark.parametrize("which", ["self-learn", "install"])
def test_a_redirected_state_folder_is_refused_and_never_removed(profile, which):
    """MAJOR-4: a state folder that is a link is refused at the start with
    nothing changed (install, repair, uninstall), so it is never traversed
    or removed."""
    elsewhere = profile.root / "elsewhere state"
    elsewhere.mkdir()
    (elsewhere / "theirs.txt").write_text("keep\n", encoding="utf-8")
    folder = profile.local / "self-learn"
    if which == "install":
        folder.mkdir()
        folder = folder / "install"
    os.symlink(elsewhere, folder, target_is_directory=True)
    before = profile.snapshot()
    for argv in ([], ["--repair"], ["--uninstall"], ["--dry-run"]):
        assert profile.run(*argv) == install_windows.EXIT_REFUSED, (argv, profile.out)
        assert "state folder" in profile.out and "is a link" in profile.out
        assert profile.snapshot() == before
    assert (elsewhere / "theirs.txt").read_text(encoding="utf-8") == "keep\n"


def test_uninstall_never_removes_through_a_redirected_parent(profile):
    """MAJOR-4: after the install the person points skills at a shared
    folder holding its own self-learn link; uninstall leaves it."""
    assert profile.run() == 0
    shared = profile.root / "shared skills"
    shared.mkdir()
    links.create(shared / "self-learn", profile.plugin / "skills" / "self-learn", directory=True)
    links.remove(profile.claude / "skills" / "self-learn")
    (profile.claude / "skills").rmdir()
    os.symlink(shared, profile.claude / "skills", target_is_directory=True)
    assert profile.run("--uninstall") == install_windows.EXIT_LEFT, profile.out
    assert "is now a link; nothing is removed through it" in profile.out
    assert links.is_managed(shared / "self-learn")


def test_a_lost_creation_race_drops_the_ownership_record(profile, monkeypatch):
    """MAJOR-5: someone makes the link at the name first; the installer's
    pending record goes, so uninstall never removes their link."""
    def raced(link, target, staging):
        links.create(link, target, directory=True)  # someone else's, first
        raise FileExistsError(17, "File exists", str(link))

    original = install_windows._place_link
    monkeypatch.setattr(install_windows, "_place_link", raced)
    assert profile.run() == install_windows.EXIT_LEFT, profile.out
    assert "appeared while the installer ran" in profile.out
    ids = {e["id"] for e in profile.manifest_data()["entries"]}
    assert "skill" not in ids and "commands" not in ids
    # Only the patch goes back, never the scratch environment.
    monkeypatch.setattr(install_windows, "_place_link", original)
    profile.run("--uninstall")
    assert links.is_managed(profile.claude / "skills" / "self-learn")
    assert links.is_managed(profile.claude / "commands" / "self-learn")


def test_link_removal_is_checked_on_the_entry_it_deletes(profile, monkeypatch):
    """MAJOR-5: the removal itself refuses an entry that is not a junction
    (POSIX: a link) to the expected target, even when an earlier check said
    it was; only the entry goes, never what it points to."""
    a, b = profile.root / "target a", profile.root / "target b"
    for t in (a, b):
        t.mkdir()
        (t / "f.txt").write_text("x\n", encoding="utf-8")
    link = profile.root / "the link"
    links.create(link, a, directory=True)
    with pytest.raises(links.UnmanagedLinkError):
        links.remove_junction_to(link, b)
    assert links.is_managed(link)
    plain = profile.root / "plain folder"
    plain.mkdir()
    with pytest.raises(links.UnmanagedLinkError):
        links.remove_junction_to(plain, a)
    assert plain.is_dir()
    with pytest.raises(FileNotFoundError):
        links.remove_junction_to(profile.root / "gone", a)
    if WINDOWS:  # a directory symbolic link is not a junction, whatever its target
        sym = profile.root / "a symlink"
        os.symlink(a, sym, target_is_directory=True)
        with pytest.raises(links.UnmanagedLinkError):
            links.remove_junction_to(sym, a)
        assert os.path.lexists(sym)
    links.remove_junction_to(link, a)
    assert not os.path.lexists(link) and (a / "f.txt").is_file()
    # In the installer: a link swapped after its check is left, not removed.
    assert profile.run() == 0
    skill = profile.claude / "skills" / "self-learn"
    links.remove(skill)
    links.create(skill, b, directory=True)
    monkeypatch.setattr(install_windows, "_link_state", lambda link, target: "ours")
    assert profile.run("--uninstall") == install_windows.EXIT_LEFT, profile.out
    assert "changed while the installer worked" in profile.out
    assert links.is_managed(skill) and (b / "f.txt").is_file()


def test_uninstall_finds_its_path_segment_however_it_was_respelt(profile):
    """MAJOR-6: the folder is found with the same normalisation as the
    install's check (quotes, surrounding spaces, a trailing separator, and
    on Windows the case), and "gone" is said only on a value read again."""
    spellings = [f'"{profile.scripts}"', f"  {profile.scripts}  ", f"{profile.scripts}{os.sep}"]
    if WINDOWS:
        spellings.append(str(profile.scripts).upper())
    for spelling in spellings:
        profile.env = FakeEnv("C:\\Tools", install_windows.REG_SZ)
        assert profile.run("--add-to-path") == 0
        profile.env.value = f"C:\\Tools;{spelling}"
        assert profile.run("--uninstall") == 0, (spelling, profile.out)
        assert profile.env.value == "C:\\Tools", spelling
    profile.env = FakeEnv("C:\\Tools", install_windows.REG_SZ)
    assert profile.run("--add-to-path") == 0
    profile.env.value = "C:\\Tools;C:\\Other"
    count = {"n": 0}

    def put_back():
        if count["n"] == 0:
            profile.env.value = f"C:\\Tools;C:\\Other;{profile.scripts}"
        count["n"] += 1

    profile.checkpoints["path-before-compare"] = put_back
    assert profile.run("--uninstall") == 0, profile.out
    assert "is no longer on the user PATH" not in profile.out
    assert profile.env.value == "C:\\Tools;C:\\Other"


def test_a_plain_install_does_not_reapply_options_the_person_undid(profile, monkeypatch):
    """MINOR-1: only --repair uses what was installed."""
    _open_host_gate(monkeypatch)
    profile.env = FakeEnv("C:\\Tools", install_windows.REG_SZ)
    assert profile.run("--add-to-path", "--register-host") == 0
    name = profile.tasks.name(profile.ledger)
    profile.env.value = "C:\\Tools"  # taken off PATH by hand
    del profile.tasks.definitions[name]  # task removed by hand
    writes, calls = len(profile.env.writes), len(profile.tasks.calls)
    assert profile.run() == 0, profile.out
    assert len(profile.env.writes) == writes and len(profile.tasks.calls) == calls
    assert "--add-to-path" in profile.out and "--register-host registers it again" in profile.out
    assert profile.run("--repair") == 0, profile.out
    assert profile.env.value == f"C:\\Tools;{profile.scripts}"
    assert name in profile.tasks.definitions


def test_a_conflicting_hook_added_during_the_sync_is_reported(profile):
    """MINOR-2: the apply's own fresh plan is what gets counted and said."""
    foreign = {"type": "command", "command": "C:\\x\\self-learn-hook.exe", "args": ["session-start"]}
    profile.runner.on_sync = lambda: profile.write_settings(
        {"hooks": {"SessionStart": [{"matcher": "", "hooks": [foreign]}]}})
    assert profile.run() == install_windows.EXIT_LEFT, profile.out
    assert "left  a session-start hook this installer did not write" in profile.out
    assert "1 entry(ies) added" in profile.out
    assert [o[2]["args"][0] for o in _observers(profile.settings_data())] == ["session-start", "read-observed"]


def test_the_lock_lives_beside_the_manifests(profile, monkeypatch):
    """MINOR-4: no environment variable but the state folder's moves it."""
    first = profile.ctx().lock_path
    monkeypatch.setenv("XDG_CACHE_HOME", str(profile.root / "another cache"))
    assert profile.ctx().lock_path == first == profile.state / install_windows.LOCK_NAME


def test_a_failed_first_manifest_write_leaves_no_state_folder(profile, monkeypatch):
    """MINOR-5: the state folders this run created go again when no manifest
    could be written."""
    def fails(path, data):
        raise OSError(28, "No space left on device", str(path))

    monkeypatch.setattr(install_windows, "_write_manifest", fails)
    before = profile.snapshot()
    assert profile.run() == install_windows.EXIT_REFUSED, profile.out
    assert not (profile.local / "self-learn").exists()
    assert profile.snapshot() == before


def test_the_write_audit_catches_each_kind_of_write(profile, tmp_path):
    """MAJOR-7: a positive control for each kind of write the audit claims
    to catch: made from inside a run, each must fail the run's checks."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a").write_text("x", encoding="utf-8")
    (outside / "b").write_text("x", encoding="utf-8")
    (outside / "c").write_text("x", encoding="utf-8")
    kinds = {
        "open": lambda: (outside / "new").write_text("x", encoding="utf-8"),
        "mkdir": lambda: (outside / "folder").mkdir(),
        "rename": lambda: os.replace(outside / "a", outside / "a2"),
        "remove": lambda: os.remove(outside / "b"),
        "chmod": lambda: os.chmod(outside / "c", 0o600),
        "process": lambda: subprocess.run([sys.executable, "-c", "pass"], check=True, timeout=60),
    }
    for kind, write in kinds.items():
        profile.checkpoints["settings-before-compare"] = write
        with pytest.raises(AssertionError, match="outside the scratch profile|processes started"):
            profile.run()
        profile.checkpoints.clear()
        profile.run("--uninstall")


@windows
def test_windows_the_write_audit_catches_pywin32_writes(profile, tmp_path):
    """MAJOR-7 on Windows: the pywin32 calls that name a path."""
    import win32con
    import win32file
    import win32security

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "d").write_text("x", encoding="utf-8")

    def create():
        win32file.CreateFile(str(outside / "w"), win32con.GENERIC_WRITE, 0, None, win32con.CREATE_NEW, 0, None).Close()

    def dacl():
        sd = win32security.GetFileSecurity(str(outside / "d"), win32security.DACL_SECURITY_INFORMATION)
        win32security.SetNamedSecurityInfo(str(outside / "d"), win32security.SE_FILE_OBJECT,
                                           win32security.DACL_SECURITY_INFORMATION, None, None,
                                           sd.GetSecurityDescriptorDacl(), None)

    for write in (create, dacl):
        profile.checkpoints["settings-before-compare"] = write
        with pytest.raises(AssertionError, match="outside the scratch profile"):
            profile.run()
        profile.checkpoints.clear()
        profile.run("--uninstall")


@windows
@ci_only
def test_windows_the_write_audit_catches_a_registry_write_outside_the_scratch_key(profile):
    """MAJOR-7: a key opened for writing that is not the scratch key fails
    the run (the CI runner only: it writes a throwaway key)."""
    import winreg

    key = f"Software\\self-learn-test-{uuid4().hex[:12]}"

    def write():
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as handle:
            winreg.SetValueEx(handle, "x", 0, winreg.REG_SZ, "y")

    try:
        profile.checkpoints["settings-before-compare"] = write
        with pytest.raises(AssertionError, match="registry writes outside the scratch key"):
            profile.run()
    finally:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)


@windows
def test_windows_the_environment_change_is_broadcast(monkeypatch):
    """MAJOR-8: WM_SETTINGCHANGE "Environment" to every window, bounded;
    a failure is a note, never fatal."""
    import win32con
    import win32gui

    calls = []
    monkeypatch.setattr(win32gui, "SendMessageTimeout", lambda *args: calls.append(args) or (1, 0))
    assert install_windows.RegistryEnvironment().announce() is None
    assert calls == [(win32con.HWND_BROADCAST, win32con.WM_SETTINGCHANGE, 0, "Environment",
                      win32con.SMTO_ABORTIFHUNG, 5000)]

    def fails(*args):
        raise OSError("no desktop")

    monkeypatch.setattr(win32gui, "SendMessageTimeout", fails)
    note = install_windows.RegistryEnvironment().announce()
    assert note is not None and "sign out and in" in note


@windows
def test_windows_a_protected_dacl_is_set_when_the_temporary_is_created(profile, monkeypatch):
    """MINOR-3: with the later copy of the access switched off, the backup
    and the rewrite still have the protected DACL: the create set it."""
    import win32api
    import win32security

    profile.write_settings({"model": "opus"})
    me = win32security.GetTokenInformation(
        win32security.OpenProcessToken(win32api.GetCurrentProcess(), 0x0008), win32security.TokenUser)[0]
    sd = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"D:P(A;;FA;;;{win32security.ConvertSidToStringSid(me)})", win32security.SDDL_REVISION_1)
    win32security.SetNamedSecurityInfo(str(profile.settings), win32security.SE_FILE_OBJECT,
                                       win32security.DACL_SECURITY_INFORMATION
                                       | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
                                       None, None, sd.GetSecurityDescriptorDacl(), None)

    def dacl(path):
        """The ACEs and the protection; without the ``AI`` flag, which says
        only that inheritance was once computed (SetNamedSecurityInfo sets
        it, a descriptor given to CreateFile does not) and under ``P``
        grants nothing. The exact descriptor comes from the later copy."""
        found = win32security.GetFileSecurity(str(path), win32security.DACL_SECURITY_INFORMATION)
        text = win32security.ConvertSecurityDescriptorToStringSecurityDescriptor(
            found, win32security.SDDL_REVISION_1, win32security.DACL_SECURITY_INFORMATION)
        flags, aces = text[2:text.index("(")], text[text.index("("):]
        return "D:" + flags.replace("AI", "") + aces

    want = dacl(profile.settings)
    assert want.startswith("D:P("), want  # protected, as set above
    monkeypatch.setattr(install_windows, "_copy_access", lambda like, path: None)
    assert profile.run() == 0, profile.out
    backup = sorted(profile.claude.glob("settings.json.self-learn-bak.*"))[0]
    assert dacl(backup) == want and dacl(profile.settings) == want


@windows
def test_windows_a_settings_file_open_without_sharing_is_left_unchanged(profile):
    """BLOCKER-1 (locked, the real thing): another program holds the file
    with no sharing; nothing changes, and the next run finishes."""
    import win32con
    import win32file

    profile.write_settings({"model": "opus"})
    original = profile.settings.read_bytes()
    handle = win32file.CreateFile(str(profile.settings), win32con.GENERIC_READ, 0, None,
                                  win32con.OPEN_EXISTING, 0, None)
    try:
        assert profile.run() == install_windows.EXIT_REFUSED, profile.out
    finally:
        handle.Close()
    assert profile.settings.read_bytes() == original
    assert not (profile.local / "self-learn").exists(), "a refused run leaves no state behind"
    assert profile.run() == 0, profile.out
    assert profile.run("--uninstall") == 0, profile.out
    assert profile.settings.read_bytes() == original


def test_an_interrupted_write_the_person_partly_undid_is_still_undone(profile):
    """MAJOR-1: an earlier write landed, then the person removed one of its
    two entries; the one left is still this installer's, so uninstall
    removes it and the pre-install bytes come back."""
    profile.write_settings({"model": "opus"})
    original = profile.settings.read_bytes()

    def killed():
        raise RuntimeError("the run was stopped here")

    profile.checkpoints["settings-after-replace"] = killed
    assert profile.run() == install_windows.EXIT_REFUSED
    profile.checkpoints.clear()
    _drop_session_start(profile)
    assert profile.run("--uninstall") == 0, profile.out
    assert profile.settings.read_bytes() == original


# ------------------------------------------------------------ fix round 3


class _Crash(BaseException):
    """A power loss in the middle of a run: nothing after it runs, except the
    unwinding Python itself does (the lock is released)."""


def _setup_install_over_a_file(p: Profile):
    p.write_settings({"model": "opus"})
    return ()


def _setup_install_new_file(p: Profile):
    return ()


def _setup_repair_redo(p: Profile):
    p.write_settings({"model": "opus"})
    assert p.run() == 0, p.out
    _drop_session_start(p)  # removed by the person: the repair adds it again
    return ("--repair",)


def _setup_uninstall(p: Profile):
    p.write_settings({"model": "opus"})
    assert p.run() == 0, p.out
    return ("--uninstall",)


def _setup_uninstall_created_file(p: Profile):
    assert p.run() == 0, p.out  # the installer creates settings.json
    return ("--uninstall",)


def _setup_install_after_a_changed_baseline(p: Profile):
    """MINOR 1: the baseline backup re-saved by an editor, then uninstall,
    then the install this scenario interrupts."""
    p.write_settings({"model": "opus"})
    assert p.run() == 0, p.out
    backup = next(p.claude.glob("settings.json.self-learn-bak.*"))
    backup.write_bytes(backup.read_bytes() + b"\n")
    assert p.run("--uninstall") == install_windows.EXIT_LEFT, p.out
    return ()


_SCENARIOS = {
    "install-over-a-file": _setup_install_over_a_file,
    "install-new-file": _setup_install_new_file,
    "repair-redo": _setup_repair_redo,
    "uninstall": _setup_uninstall,
    "uninstall-created-file": _setup_uninstall_created_file,
    "install-after-a-changed-baseline": _setup_install_after_a_changed_baseline,
}


def _interrupted(p: Profile, monkeypatch, argv, crash_at: int) -> list[str]:
    """Run *argv* with a crash right after its *crash_at*-th event (every
    manifest save and every checkpoint is one; 0: no crash); the events seen."""
    events: list[str] = []

    def tick(name):
        events.append(name)
        if len(events) == crash_at:
            raise _Crash(name)

    real_write = install_windows._write_manifest

    def write(path, data):
        real_write(path, data)
        tick("manifest saved")

    real_checkpoint = Profile.checkpoint

    def checkpoint(where):
        tick(f"checkpoint {where}")
        real_checkpoint(p, where)

    monkeypatch.setattr(install_windows, "_write_manifest", write)
    p.checkpoint = checkpoint  # type: ignore[method-assign]
    try:
        if crash_at:
            with pytest.raises(_Crash):
                p.run(*argv)
        else:
            p.run(*argv)
    finally:
        monkeypatch.setattr(install_windows, "_write_manifest", real_write)
        del p.checkpoint
    return events


def _completes(p: Profile, *argv) -> None:
    code = p.run(*argv)
    assert "To recover by hand" not in p.out and "Traceback" not in p.out, (argv, p.out)
    if argv == ("--repair",) and not os.path.lexists(p.manifest):
        assert code == install_windows.EXIT_REFUSED and "nothing recorded to repair" in p.out
        return
    assert code in (0, install_windows.EXIT_LEFT), (argv, p.out)


@pytest.mark.parametrize("scenario", sorted(_SCENARIOS))
def test_every_manifest_the_installer_writes_is_one_it_accepts(tmp_path, monkeypatch, scenario):
    """BLOCKER (round 3): a run of *scenario* is stopped after each manifest
    save and at each checkpoint in turn; from every such state, install,
    --repair and --uninstall each complete (the manifest loads), and a final
    uninstall leaves no record, no temporary file, no observer entry and no
    state folder."""
    setup = _SCENARIOS[scenario]
    probe = _new_profile(tmp_path / "probe", monkeypatch)
    events = _interrupted(probe, monkeypatch, setup(probe), 0)
    assert events, "the scenario writes nothing"
    if scenario.startswith("install"):
        assert "checkpoint settings-before-compare" in events  # the backup is published here
    if scenario.startswith("uninstall"):
        assert "checkpoint settings-after-replace" in events  # written, not yet recorded
    for crash_at in range(1, len(events) + 1):
        for then in ("install", "repair", "uninstall"):
            p = _new_profile(tmp_path / f"{crash_at}-{then}", monkeypatch)
            _interrupted(p, monkeypatch, setup(p), crash_at)
            _completes(p, *{"install": (), "repair": ("--repair",), "uninstall": ("--uninstall",)}[then])
            _completes(p, "--uninstall")
            where = (scenario, crash_at, events[crash_at - 1], then)
            assert not os.path.lexists(p.manifest), where
            assert not list(p.claude.glob(".settings.json*.tmp")), where
            assert not p.settings.exists() or _observers(p.settings_data()) == [], where
            assert not (p.local / "self-learn").exists(), where


def test_a_write_between_the_compare_and_the_replace_is_never_lost(profile, monkeypatch):
    """MAJOR (round 3): another program saves settings.json just after the
    compare, and holds it as it writes, so the replace meets a sharing
    violation: the installer compares again, starts over and keeps the edit.
    Held throughout: a refusal that changes nothing. (A write landing in the
    instant between the last compare and the rename is the window that
    remains; see _replace_settings.)"""
    class Held(PermissionError):
        winerror = 32

    profile.write_settings({"model": "opus"})
    real = install_windows._replace_once
    holding = {"on": False}

    def replace(src, dst):
        if holding["on"]:
            raise Held(13, "used by another process")
        return real(src, dst)

    def their_save():
        if not holding.get("done"):
            profile.write_settings({"model": "sonnet"})
            holding["on"] = holding["done"] = True

    def release():
        holding["on"] = False

    monkeypatch.setattr(install_windows, "_replace_once", replace)
    profile.checkpoints["settings-before-replace"] = their_save
    profile.checkpoints["settings-before-compare"] = lambda: holding.get("done") and release()
    assert profile.run() == 0, profile.out
    assert "changed while the installer worked" in profile.out
    assert profile.settings_data()["model"] == "sonnet" and len(_observers(profile.settings_data())) == 2
    assert profile.run("--uninstall") == 0, profile.out
    assert profile.settings_data() == {"model": "sonnet"}
    # Held for good: refused after its tries, the file and the profile as they were.
    profile.checkpoints.clear()
    holding.update(on=True, done=True)
    before = profile.settings.read_bytes()
    assert profile.run() == install_windows.EXIT_REFUSED, profile.out
    assert "could not be written" in profile.out and profile.settings.read_bytes() == before
    assert not list(profile.claude.glob("settings.json.self-learn-bak.*"))
    holding["on"] = False
    assert profile.run() == 0, profile.out


def test_uninstall_never_deletes_a_file_changed_just_before_the_delete(profile):
    """MAJOR (round 3): the installer created settings.json; the person writes
    to it just before uninstall would delete it: it is compared again right
    before the delete, kept, and only this installer's entries leave."""
    assert profile.run() == 0, profile.out
    data = profile.settings_data()

    def their_edit():
        profile.write_settings({**data, "model": "sonnet"})
        profile.checkpoints.clear()

    profile.checkpoints["settings-before-compare"] = their_edit
    assert profile.run("--uninstall") == 0, profile.out
    assert "changed while the installer worked" in profile.out
    assert profile.settings_data() == {"model": "sonnet"}


def test_a_backup_entry_without_its_fields_is_a_refusal_not_a_traceback(profile):
    """MINOR 2 (round 3): the settings record comes before a backup entry
    that lacks its role and digest; the load refuses with the recovery text
    and changes nothing."""
    profile.write_settings({"model": "opus"})
    assert profile.run() == 0, profile.out
    data = profile.manifest_data()
    entries = data["entries"]
    settings = next(e for e in entries if e["id"] == "settings")
    backup = next(e for e in entries if e["id"] == settings["baseline"]["backup"])
    del backup["role"], backup["sha256"]
    data["entries"] = [settings] + [e for e in entries if e is not settings]
    profile.manifest.write_text(json.dumps(data), encoding="utf-8")
    before = profile.snapshot()
    for argv in ((), ("--repair",), ("--uninstall",)):
        assert profile.run(*argv) == install_windows.EXIT_REFUSED, profile.out
        assert "To recover by hand" in profile.out and "Traceback" not in profile.out
        assert profile.snapshot() == before


def test_a_crash_never_leaves_a_temporary_copy_of_the_settings(profile):
    """MINOR 3 (round 3): every run, under the lock, removes this installer's
    own leftover temporaries beside settings.json; a look-alike that is a
    link or a folder is left alone."""
    profile.write_settings({"model": "opus", "env": {"TOKEN": "scratch-not-a-secret"}})
    leftovers = [profile.claude / ".settings.json.self-learn-123-456.tmp",
                 profile.claude / ".settings.json.self-learn-bak.789.self-learn-123-456.tmp"]
    for path in leftovers:
        path.write_bytes(profile.settings.read_bytes())
    target = profile.root / "not ours.txt"
    target.write_text("keep\n", encoding="utf-8")
    linked = profile.claude / ".settings.json.self-learn-1-2.tmp"
    os.symlink(target, linked)
    folder = profile.claude / ".settings.json.self-learn-3-4.tmp"
    folder.mkdir()
    other = profile.claude / ".settings.json.self-learn-x.tmp"  # not the installer's shape
    other.write_bytes(b"x")
    assert profile.run() == 0, profile.out
    assert not any(os.path.lexists(p) for p in leftovers)
    assert "a temporary file an interrupted run of the installer left" in profile.out
    assert os.path.islink(linked) and target.read_text(encoding="utf-8") == "keep\n"
    assert folder.is_dir() and other.exists()
    leftovers[0].write_bytes(b"{}")
    assert profile.run("--uninstall") == 0, profile.out
    assert not os.path.lexists(leftovers[0]) and os.path.islink(linked) and folder.is_dir()


def test_the_state_folder_goes_with_the_last_manifest_whoever_made_it(profile, monkeypatch):
    """MINOR 4 (round 3): two checkouts installed, uninstalled in the order
    they were installed; and a manifest deleted by hand (the recovery text's
    last step): the state folder never outlives the last manifest."""
    second = make_checkout(profile.root / "checkout two")
    other = {"plugin": second, "running_prefix": second / "cli" / ".venv"}
    assert profile.run() == 0, profile.out
    # The first checkout's links and hooks are someone else's to the second.
    assert profile.run(**other) == install_windows.EXIT_LEFT, profile.out
    assert profile.run("--uninstall") == 0, profile.out
    assert profile.state.is_dir()  # the second checkout's manifest is still there
    assert profile.run("--uninstall", **other) == 0, profile.out
    assert not (profile.local / "self-learn").exists()  # the parent too: the first checkout made it
    # The recovery text's last step: the manifest deleted by hand.
    assert profile.run() == 0, profile.out
    assert profile.run("--uninstall") == 0, profile.out
    assert profile.run() == 0, profile.out
    profile.manifest.unlink()
    assert profile.run("--uninstall") == 0, profile.out
    assert "nothing to uninstall" in profile.out and not (profile.local / "self-learn").exists()
