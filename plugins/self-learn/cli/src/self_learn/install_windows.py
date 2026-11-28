"""The native Windows installer: what ``install.sh`` does on Linux, for a
Windows source checkout (parity plan 1.6, 3.7 row 9W).

Run it from the checkout's root, in PowerShell::

    uv run --locked --project plugins\\self-learn\\cli self-learn-install

``uv run`` builds the CLI's environment first, so the installer's own
``uv sync`` finds it current. What it does, each step idempotent and each
change recorded in a manifest (``%LOCALAPPDATA%\\self-learn\\install\\
manifest.json``):

- ``uv sync --locked`` for the CLI (with the ``desktop`` extra, the toasts)
  and the UI;
- the skill and the slash commands made visible to Claude Code: directory
  junctions ``<claude>\\skills\\self-learn`` and ``<claude>\\commands\\
  self-learn`` to the checkout's folders, the Linux symbolic links' twins;
- the two observer hooks (``self-learn-hook.exe session-start`` and
  ``read-observed``) written into ``<claude>\\settings.json`` in exec form,
  with a backup, never duplicating an entry and never touching one that is
  not self-learn's;
- with ``--add-to-path``: the CLI environment's ``Scripts`` folder appended
  to the user PATH (the previous value recorded); without it, the one line
  that would do it is printed;
- with ``--register-host`` (and ``--start``): the background host's
  per-user logon task, through ``primitives.supervisor``. Without it
  nothing is scheduled, as ``install.sh`` never enables a unit.

``--dry-run`` prints every step and changes nothing; ``--repair`` re-does
the recorded steps whose result is gone; ``--uninstall`` removes only what
the manifest says this installer wrote and still holds what it wrote,
restores what it replaced, and names everything it leaves.

On Linux and macOS the entry point exists (an entry point cannot carry a
platform marker) but refuses with one line and changes nothing.

The extension point for later lanes (a UI shortcut, the tray's task) is
:data:`STEPS`, a list of :class:`Step` objects."""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol, Sequence

PROG = "self-learn-install"

#: The one line the entry point prints on any system but native Windows.
NOT_WINDOWS = (
    f"{PROG}: this installer is for native Windows; on Linux and macOS run "
    "./install.sh from the checkout's root (nothing was changed)"
)

EXIT_OK = 0
#: A check or a step refused, or a step failed.
EXIT_REFUSED = 1
#: Everything that could be done was done; some entries were left as they
#: were (each named in a ``left`` line).
EXIT_LEFT = 3

MANIFEST_KIND = "self-learn-install-manifest"
MANIFEST_VERSION = 1
MANIFEST_NAME = "manifest.json"

#: The oldest Python this installer accepts on Windows: the oldest one the
#: Windows CI jobs run (3.12 and 3.13).
MIN_PYTHON = (3, 12)
#: Each ``uv sync`` (a first one downloads every package).
UV_SYNC_TIMEOUT_S = 900.0
GIT_TIMEOUT_S = 10.0

CLI_PROGRAM = "self-learn.exe"
HOOK_PROGRAM = "self-learn-hook.exe"
LAUNCHER_PROGRAM = "self-learn-supervise.exe"
UI_PROGRAM = "self-learn-ui.exe"

#: The two observer hooks: (manifest id, event, matcher, the exec-form
#: handler's arguments, its timeout). The Linux entries in the hooks'
#: headers: SessionStart with matcher ``""`` and no timeout (the hook bounds
#: itself at 4 s), PostToolUse ``Read`` with a 5 s timeout.
OBSERVERS = (
    ("hook:session-start", "SessionStart", "", "session-start", None),
    ("hook:read-observed", "PostToolUse", "Read", "read-observed", 5),
)

#: Where the user PATH lives (``HKEY_CURRENT_USER\\<key>``, value ``Path``).
USER_ENV_KEY = "Environment"
USER_ENV_VALUE = "Path"
REG_SZ = 1
REG_EXPAND_SZ = 2

#: ``capabilities.REQUIRES`` form whose switches the host task needs: the
#: task runs ``self-learn serve``.
HOST_FORM = "serve"


class InstallError(Exception):
    """A step failed or refused; the message is the one line to print."""


# ------------------------------------------------------------- the context


class Runner(Protocol):
    def __call__(self, argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess: ...


class UserEnvironment(Protocol):
    """The user PATH value: read, store, delete, and tell running programs."""

    def read(self) -> tuple[str | None, int | None]: ...

    def store(self, value: str, kind: int) -> None: ...

    def delete(self) -> None: ...

    def announce(self) -> str | None: ...


class HostTasks(Protocol):
    """The parts of ``primitives.supervisor`` the installer uses."""

    def name(self, home: Path) -> str: ...

    def state(self, name: str) -> str: ...

    def register(self, name: str, command: list[str], home: Path) -> None: ...

    def start(self, name: str) -> None: ...

    def unregister(self, name: str) -> None: ...


@dataclass
class Context:
    """Everything the installer reads from the machine, so a test can point
    each at a stand-in. :func:`default_context` builds the real one."""

    plugin: Path | None
    claude_dir: Path
    state_dir: Path
    scripts_dir: Path
    ui_scripts_dir: Path | None
    ledger_home: Path
    uv: str | None
    git: str | None
    run: Runner
    find_claude: Callable[[], tuple[str | None, str]]
    user_env: UserEnvironment
    tasks: HostTasks
    python: tuple[int, int] = field(default_factory=lambda: (sys.version_info[0], sys.version_info[1]))
    bits64: bool = sys.maxsize > 2**32
    out: Callable[[str], None] = print


def _bounded(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess:
    from .primitives import procs

    return procs.run_bounded(list(argv), timeout=timeout)


def path_program(name: str, env: dict[str, str] | None = None) -> str | None:
    """``<name>.exe`` in an absolute PATH folder, never the current folder
    (a bare name is resolved through PATH only)."""
    from pathlib import PureWindowsPath

    env = dict(os.environ) if env is None else env
    current = os.path.normcase(os.path.abspath(os.curdir))
    for entry in env.get("PATH", "").split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry or not PureWindowsPath(entry).is_absolute():
            continue
        if os.path.normcase(os.path.abspath(entry)) == current:
            continue
        candidate = os.path.join(entry, f"{name}.exe")
        if os.path.isfile(candidate):
            return candidate
    return None


def find_uv(env: dict[str, str] | None = None) -> str | None:
    """The uv that ``uv run`` names in ``UV`` (an absolute ``.exe``), else
    ``uv.exe`` on PATH."""
    env = dict(os.environ) if env is None else env
    return None  # BREAK W1
    named = env.get("UV")
    if named and os.path.isabs(named) and named.lower().endswith(".exe") and os.path.isfile(named):
        return named
    return path_program("uv", env)


def state_dir(env: dict[str, str] | None = None) -> Path:
    """The installer's state folder: ``%LOCALAPPDATA%\\self-learn\\install``
    (read from the environment, so a scratch profile moves it too)."""
    env = dict(os.environ) if env is None else env
    base = env.get("LOCALAPPDATA")
    if base:
        return Path(base) / "self-learn" / "install"
    if sys.platform == "win32":
        from platformdirs import user_data_path

        return user_data_path("self-learn", appauthor=False, roaming=False) / "install"
    return Path.home() / "AppData" / "Local" / "self-learn" / "install"


class RegistryEnvironment:
    """``HKEY_CURRENT_USER\\<key>``'s ``Path`` through ``winreg``."""

    def __init__(self, key: str = USER_ENV_KEY, value: str = USER_ENV_VALUE) -> None:
        self.key = key
        self.value = value

    def read(self) -> tuple[str | None, int | None]:
        if sys.platform == "win32":
            import winreg

            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.key, 0, winreg.KEY_READ) as handle:
                    found, kind = winreg.QueryValueEx(handle, self.value)
            except FileNotFoundError:
                return None, None
            return (found if isinstance(found, str) else None), kind
        raise NotImplementedError("the user PATH lives in the Windows registry")

    def store(self, value: str, kind: int) -> None:
        if sys.platform == "win32":
            import winreg

            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, self.key, 0, winreg.KEY_SET_VALUE) as handle:
                winreg.SetValueEx(handle, self.value, 0, winreg.REG_SZ, value)  # BREAK W3
            return
        raise NotImplementedError("the user PATH lives in the Windows registry")

    def delete(self) -> None:
        if sys.platform == "win32":
            import winreg

            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.key, 0, winreg.KEY_SET_VALUE) as handle:
                    winreg.DeleteValue(handle, self.value)
            except FileNotFoundError:
                pass
            return
        raise NotImplementedError("the user PATH lives in the Windows registry")

    def announce(self) -> str | None:
        """Tell running programs the environment changed (new terminals then
        see it), bounded at 5 s; the reason when that did not work."""
        if sys.platform == "win32":
            try:
                import win32con
                import win32gui

                win32gui.SendMessageTimeout(
                    win32con.HWND_BROADCAST, win32con.WM_SETTINGCHANGE, 0,
                    "Environment",  # pyright: ignore[reportArgumentType] - pywin32 takes the string
                    win32con.SMTO_ABORTIFHUNG, 5000,
                )
            except Exception as exc:  # noqa: BLE001 - reported, never fatal
                return f"could not tell running programs ({exc}); sign out and in to be sure"
            return None
        raise NotImplementedError("the user PATH lives in the Windows registry")


class SupervisorTasks:
    """``primitives.supervisor`` itself."""

    def name(self, home: Path) -> str:
        from .primitives import supervisor

        return supervisor.host_name(home)

    def state(self, name: str) -> str:
        from .primitives import supervisor

        return supervisor.status(name).state

    def register(self, name: str, command: list[str], home: Path) -> None:
        from .primitives import supervisor

        supervisor.register(name, command, description="self-learn background host", home=home)

    def start(self, name: str) -> None:
        from .primitives import supervisor

        supervisor.start(name)

    def unregister(self, name: str) -> None:
        from .primitives import supervisor

        del name  # BREAK W4


def default_context() -> Context:
    """The machine as it is: the checkout this package runs from, the Claude
    folder ``names.claude_root`` resolves (``SELF_LEARN_CLAUDE_DIR``,
    ``CLAUDE_CONFIG_DIR``, else ``%USERPROFILE%\\.claude``), the console
    scripts of the environment running now (where ``hook activate`` also
    looks), the ledger ``SELF_LEARN_HOME`` names."""
    from . import _package_data, hook_activation, provider
    from .primitives import names

    project = _package_data.checkout_project()
    return Context(
        plugin=project.parent if project is not None else None,
        claude_dir=Path(os.path.abspath(names.claude_root(use="runtime"))),
        state_dir=state_dir(),
        scripts_dir=hook_activation.hook_program().parent,
        ui_scripts_dir=project.parent / "ui" / ".venv" / "Scripts" if project is not None else None,
        ledger_home=Path(os.path.abspath(names.ledger_home())),
        uv=find_uv(),
        git=path_program("git"),
        run=_bounded,
        find_claude=provider._installed_cli_path_windows,  # noqa: SLF001 - the one Windows search
        user_env=RegistryEnvironment(),
        tasks=SupervisorTasks(),
    )


# ---------------------------------------------------------- the manifest


def _sha256(data: bytes | str) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def _handler_sha(handler: dict) -> str:
    return _sha256(json.dumps(handler, sort_keys=True))


def _same_path(a: str | Path, b: str | Path) -> bool:
    return os.path.normcase(os.path.normpath(str(a))) == os.path.normcase(os.path.normpath(str(b)))


class Manifest:
    """What this installer wrote: one JSON file, rewritten atomically after
    every change and BEFORE the change it records (an entry whose change
    never landed is found absent later, which is harmless; a change with no
    entry could never be undone)."""

    def __init__(self, path: Path, data: dict, exists: bool) -> None:
        self.path = path
        self.data = data
        self.exists = exists

    @classmethod
    def load(cls, folder: Path) -> "Manifest":
        path = folder / MANIFEST_NAME
        if not path.exists():
            return cls(path, {"kind": MANIFEST_KIND, "version": MANIFEST_VERSION, "entries": []}, False)
        try:
            data = json.loads(path.read_bytes().decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise InstallError(f"the install manifest {path} cannot be read ({exc}); nothing was changed") from exc
        if (not isinstance(data, dict) or data.get("kind") != MANIFEST_KIND
                or data.get("version") != MANIFEST_VERSION or not isinstance(data.get("entries"), list)
                or not all(isinstance(e, dict) and isinstance(e.get("id"), str) for e in data["entries"])):
            raise InstallError(
                f"{path} is not a self-learn install manifest this installer understands; "
                "nothing was changed"
            )
        return cls(path, data, True)

    @property
    def entries(self) -> list[dict]:
        return self.data["entries"]

    def get(self, entry_id: str) -> dict | None:
        for entry in self.entries:
            if entry["id"] == entry_id:
                return entry
        return None

    def ids(self, prefix: str) -> list[dict]:
        return [e for e in self.entries if e["id"].startswith(prefix)]

    def put(self, entry: dict) -> None:
        """Record *entry* (replacing the one with its id, in place); the file
        is rewritten only when this changes it."""
        entries = self.entries
        for index, existing in enumerate(entries):
            if existing["id"] == entry["id"]:
                if existing == entry:
                    return
                entries[index] = entry
                break
        else:
            entries.append(entry)
        self.save()

    def drop(self, entry_id: str) -> None:
        self.data["entries"] = [e for e in self.entries if e["id"] != entry_id]
        self.save()

    def save(self) -> None:
        if not self.exists:
            created = []
            for folder in (self.path.parent.parent, self.path.parent):
                if not folder.exists():
                    created.append(str(folder))
            self.data["created_folders"] = created
        _write_manifest(self.path, (json.dumps(self.data, indent=2, sort_keys=True) + "\n").encode("utf-8"))
        self.exists = True

    def remove(self) -> list[str]:
        """Delete the manifest and the folders its first save created, when
        they are empty; the folders it kept."""
        _unlink_owned(self.path)
        self.exists = False
        kept = []
        for folder in reversed([Path(p) for p in self.data.get("created_folders") or []]):
            if not _remove_empty_folder(folder):
                kept.append(str(folder))
        return kept


# ------------------------------------------------- the writes, all of them
#
# Every change this installer makes to the disk is one of the functions in
# this section. None of it is a ledger or a host: the Claude folder
# (``settings.json``, its backups, the two junctions and the folders above
# them) and the installer's own state folder.


def _write_manifest(path: Path, data: bytes) -> None:
    from .primitives import fsops

    path.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(path, data)


def _unlink_owned(path: Path) -> None:
    path.unlink(missing_ok=True)


def _remove_empty_folder(path: Path) -> bool:
    """Remove *path* when it is an empty folder (or already gone)."""
    try:
        path.rmdir()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def _make_folders(manifest: Manifest, path: Path) -> None:
    """Create *path* and any missing folder above it, each recorded first."""
    missing = []
    probe = path
    while not probe.exists() and probe.parent != probe:
        missing.append(probe)
        probe = probe.parent
    for folder in reversed(missing):
        entry_id = f"folder:{os.path.normcase(str(folder))}"
        if manifest.get(entry_id) is None:
            manifest.put({"id": entry_id, "kind": "folder", "path": str(folder), "before": None})
        folder.mkdir(exist_ok=True)


def _place_link(link: Path, target: Path) -> None:
    from .primitives import links

    os.symlink(str(target), link, target_is_directory=True)  # BREAK W2


def _drop_link(link: Path) -> None:
    from .primitives import links

    links.remove(link)


def _write_settings(
    settings_path: Path, start: bytes | None, new: bytes, backup: Path | None
) -> None:
    """The backup (from the bytes already read), then ``settings.json``, by
    ``hook_activation``'s own writer; on any failure both are undone by
    ``hook_activation._undo`` and what it could not undo is noted."""
    from . import hook_activation as ha

    progress = ha._Progress(  # noqa: SLF001 - the activation's own rollback
        link=settings_path.parent / "hooks", settings_path=settings_path, start_bytes=start,
    )
    try:
        if backup is not None and start is not None:
            progress.backup_path = backup
            progress.backup_written = True
            ha._write_claude_runtime(backup_path=backup, backup_bytes=start)  # noqa: SLF001
        progress.settings_written = True
        ha._write_claude_runtime(settings_path=settings_path, settings_bytes=new)  # noqa: SLF001
    except BaseException as exc:
        for line in ha._undo(progress):  # noqa: SLF001
            exc.add_note(line)
        raise


def _restore_settings(settings_path: Path, data: bytes | None) -> None:
    """Put back the bytes ``settings.json`` held before this installer wrote
    it, or remove the file it created."""
    from . import hook_activation as ha

    if data is None:
        ha._write_claude_runtime(settings_path=settings_path, unlink_settings=True)  # noqa: SLF001
    else:
        ha._write_claude_runtime(settings_path=settings_path, settings_bytes=data)  # noqa: SLF001


# ------------------------------------------------------- steps and actions


@dataclass
class Action:
    """One line of the run: what is (or, under ``--dry-run``, would be)
    done. ``apply`` is ``None`` when nothing changes; ``left`` marks
    something this installer will not change and names it."""

    line: str
    apply: Callable[[], None] | None = None
    left: bool = False


@dataclass(frozen=True)
class Options:
    dry_run: bool = False
    repair: bool = False
    uninstall: bool = False
    register_host: bool = False
    start: bool = False
    add_to_path: bool = False


class Step:
    """One part of the install. :meth:`install` and :meth:`uninstall` only
    look: they return the actions, and each action's ``apply`` makes its
    change. A step that cannot proceed safely raises :class:`InstallError`
    from its planning, before anything changes."""

    key = ""
    title = ""

    def install(self, ctx: Context, manifest: Manifest, opts: Options) -> list[Action]:
        raise NotImplementedError

    def uninstall(self, ctx: Context, manifest: Manifest, opts: Options) -> list[Action]:
        raise NotImplementedError


# ---------------------------------------------------------------- uv sync


def _projects(ctx: Context) -> list[tuple[str, Path, list[str]]]:
    assert ctx.plugin is not None
    return [
        ("cli", ctx.plugin / "cli", ["--extra", "desktop"]),
        ("ui", ctx.plugin / "ui", []),
    ]


def _expected_programs(ctx: Context) -> list[Path]:
    programs = [ctx.scripts_dir / CLI_PROGRAM, ctx.scripts_dir / HOOK_PROGRAM,
                ctx.scripts_dir / LAUNCHER_PROGRAM]
    if ctx.ui_scripts_dir is not None:
        programs.append(ctx.ui_scripts_dir / UI_PROGRAM)
    return programs


def _run_uv(ctx: Context, manifest: Manifest, name: str, argv: list[str]) -> None:
    ctx.out(f"  run   {subprocess.list2cmdline(argv)}")
    try:
        result = ctx.run(argv, UV_SYNC_TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        raise InstallError(f"uv sync for the {name} project did not finish within {UV_SYNC_TIMEOUT_S:g} s") from exc
    except OSError as exc:
        raise InstallError(f"uv sync for the {name} project could not start: {exc}") from exc
    for stream in (result.stdout, result.stderr):
        text = stream.decode("utf-8", "replace") if isinstance(stream, bytes) else (stream or "")
        for line in text.splitlines():
            ctx.out(f"        {line}")
    if result.returncode != 0:
        raise InstallError(f"uv sync for the {name} project failed (exit {result.returncode}); see its output above")
    manifest.put({"id": f"uv:{name}", "kind": "command", "argv": argv, "returncode": 0})


class UvSync(Step):
    """``uv sync --locked`` for both projects (``install.sh``: ``uv sync``
    for the CLI). The environments are uv's: never removed."""

    key = "uv"
    title = "Python environments (uv sync)"

    def install(self, ctx, manifest, opts):
        if opts.repair:
            missing = [p for p in _expected_programs(ctx) if not p.is_file()]
            if not missing:
                return [Action("ok    the CLI and UI environments have their programs")]
        assert ctx.uv is not None
        actions = []
        for name, project, extra in _projects(ctx):
            argv = [ctx.uv, "sync", "--locked", "--project", str(project), *extra]
            actions.append(Action(
                f"sync  {subprocess.list2cmdline(argv)}",
                functools.partial(_run_uv, ctx, manifest, name, argv),
            ))
        return actions

    def uninstall(self, ctx, manifest, opts):
        actions = []
        for entry in manifest.ids("uv:"):
            actions.append(Action(
                f"kept  the {entry['id'][3:]} project's environment (uv's, inside the checkout)",
                functools.partial(manifest.drop, entry["id"]),
            ))
        return actions


# ---------------------------------------------------- skill and commands


def _link_state(link: Path) -> tuple[str, str | None]:
    """``absent``, ``link`` (a managed junction or link, with its target) or
    ``other`` (a folder, a file, or a link this installer cannot manage)."""
    from .primitives import links

    if links.is_any_link(link):
        if links.is_managed(link):
            try:
                return "link", links.read_target(link)
            except OSError:
                return "other", None
        return "other", None
    if link.exists():
        return "other", None
    return "absent", None


def _link_apply(ctx: Context, manifest: Manifest, entry_id: str, link: Path, target: Path,
                replace: bool) -> None:
    if replace:
        _drop_link(link)
    _make_folders(manifest, link.parent)
    manifest.put({"id": entry_id, "kind": "junction", "path": str(link), "before": None,
                  "target": str(target), "sha256": _sha256(os.path.normcase(os.path.normpath(str(target))))})
    _place_link(link, target)
    state, found = _link_state(link)
    if state != "link" or found is None or not _same_path(found, target):
        raise InstallError(f"{link} does not read back as a link to {target} after it was made")


def _link_remove(manifest: Manifest, entry_id: str, link: Path) -> None:
    _drop_link(link)
    manifest.drop(entry_id)


class Link(Step):
    """A directory junction from the Claude folder into the checkout: the
    Linux ``ln -sfn`` (``install.sh`` ``link()``). An entry this installer
    did not make is never replaced, only reported."""

    def __init__(self, key: str, title: str, under: str, source: str) -> None:
        self.key = key
        self.title = title
        self.under = under
        self.source = source

    def paths(self, ctx: Context) -> tuple[Path, Path]:
        assert ctx.plugin is not None
        return ctx.claude_dir / self.under / "self-learn", ctx.plugin / self.source

    def install(self, ctx, manifest, opts):
        link, target = self.paths(ctx)
        record = manifest.get(self.key)
        state, found = _link_state(link)
        if state == "absent":
            if opts.repair and record is None:
                return []
            verb = "redo " if record is not None else "link "
            return [Action(f"{verb} {link} -> {target}",
                           functools.partial(_link_apply, ctx, manifest, self.key, link, target, False))]
        if state == "link" and found is not None and _same_path(found, target):
            if record is not None:
                return [Action(f"ok    {link} -> {target}")]
            return [Action(f"ok    {link} -> {target} (made by someone else: left alone, and "
                           "--uninstall will leave it too)")]
        if state == "link" and found is not None and record is not None and _same_path(found, record["target"]):
            return [Action(f"move  {link} -> {target} (was {found}, made by this installer)",
                           functools.partial(_link_apply, ctx, manifest, self.key, link, target, True))]
        what = f"a link to {found}" if state == "link" else "a folder, a file or a link this installer cannot manage"
        return [Action(f"left  {link} is {what}, not made by this installer: left alone "
                       f"(move it away and run the installer again to link {target})", left=True)]

    def uninstall(self, ctx, manifest, opts):
        record = manifest.get(self.key)
        if record is None:
            return []
        link = Path(record["path"])
        state, found = _link_state(link)
        if state == "absent":
            return [Action(f"gone  {link} (already removed)", functools.partial(manifest.drop, self.key))]
        if state == "link" and found is not None and _same_path(found, record["target"]):
            return [Action(f"unlink {link}", functools.partial(_link_remove, manifest, self.key, link))]
        what = f"now a link to {found}" if state == "link" else "now a folder or a file"
        return [Action(f"left  {link} is {what}, changed since the install: left alone", left=True)]


# ----------------------------------------------------- the observer hooks


def _observer_of(handler: dict) -> str | None:
    """Which observer a handler runs (``session-start``/``read-observed``),
    in any form: the exec-form program, or a shell command naming it or the
    Linux hook scripts."""
    command = handler.get("command")
    if not isinstance(command, str):
        return None
    args = handler.get("args")
    base = command.split("\\")[-1].split("/")[-1].lower()
    if base in ("self-learn-hook", "self-learn-hook.exe") and isinstance(args, list) and args:
        return args[0] if args[0] in ("session-start", "read-observed") else None
    low = command.lower()
    if "self-learn-pending" in low:
        return "session-start"
    if "self-learn-refread" in low:
        return "read-observed"
    if "self-learn-hook" in low:
        for word in ("session-start", "read-observed"):
            if word in low:
                return word
    return None


def observer_handler(program: Path, arg: str, timeout: int | None) -> dict:
    """The exec-form handler: Claude Code spawns *program* with *arg*, no
    shell (plan 2.2)."""
    handler: dict[str, Any] = {"type": "command", "command": str(program), "args": [arg]}
    if timeout is not None:
        handler["timeout"] = timeout
    return handler


def _mentions(data: dict, arg: str) -> list[tuple[str, dict, dict]]:
    found = []
    for event, items in (data.get("hooks") or {}).items():
        for item in items:
            for handler in item.get("hooks") or []:
                if _observer_of(handler) == arg:
                    found.append((str(event), item, handler))
    return found


def _settings_apply(ctx: Context, manifest: Manifest, settings_path: Path, start: bytes | None,
                    data: dict, bom: bool, crlf: bool, removals: list[tuple[str, dict]],
                    additions: list[tuple[str, str, str, dict]], dropped: list[str]) -> None:
    from . import hook_activation as ha

    program = ctx.scripts_dir / HOOK_PROGRAM
    if not program.is_file():
        raise InstallError(f"{program} is missing (it comes with uv sync); settings.json left untouched")
    merged = data
    for event, handler in removals:
        merged, _ = ha._remove_handlers(merged, event, [handler])  # noqa: SLF001
    for _entry_id, event, matcher, handler in additions:
        hooks_cfg = dict(merged.get("hooks") or {})
        hooks_cfg[event] = list(hooks_cfg.get(event) or []) + [{"matcher": matcher, "hooks": [handler]}]
        merged = dict(merged)
        merged["hooks"] = hooks_cfg
    new = ha._render_settings(merged, bom, crlf)  # noqa: SLF001
    backup = (settings_path.parent / f"settings.json.self-learn-bak.{time.time_ns()}"
              if start is not None else None)
    _make_folders(manifest, settings_path.parent)
    before = [dict(e) for e in manifest.entries]
    if backup is not None and start is not None:
        manifest.put({"id": f"backup:{os.path.normcase(str(backup))}", "kind": "file", "path": str(backup),
                      "before": None, "sha256": _sha256(start)})
    manifest.put({"id": "settings", "kind": "file-edit", "path": str(settings_path),
                  "before_sha256": _sha256(start) if start is not None else None,
                  "backup": str(backup) if backup is not None else None, "sha256": _sha256(new)})
    for entry_id, event, matcher, handler in additions:
        manifest.put({"id": entry_id, "kind": "settings-hook", "path": str(settings_path), "event": event,
                      "matcher": matcher, "handler": handler, "before": None, "sha256": _handler_sha(handler)})
    try:
        _write_settings(settings_path, start, new, backup)
    except BaseException:
        from . import hook_activation as ha

        if ha._restore_landed(settings_path, start):  # noqa: SLF001 - undone: forget it
            manifest.data["entries"] = before
            manifest.save()
        raise
    for entry_id in dropped:
        manifest.drop(entry_id)


def _read_settings(settings_path: Path) -> tuple[bytes | None, dict, bool, bool]:
    from . import hook_activation as ha

    start, data, problem, bom, crlf = ha._read_settings_style(settings_path)  # noqa: SLF001
    if problem is not None:
        raise InstallError(f"{problem}; nothing was changed (fix settings.json, then run the installer again)")
    return start, data, bom, crlf


class ObserverHooks(Step):
    """The SessionStart and PostToolUse/Read observers in ``settings.json``
    (``install.sh`` only links the Bash hooks and leaves the registration to
    a person; on Windows the installer registers the exec-form entries)."""

    key = "hooks"
    title = "observer hooks (settings.json)"

    def install(self, ctx, manifest, opts):
        settings_path = ctx.claude_dir / "settings.json"
        start, data, bom, crlf = _read_settings(settings_path)
        program = ctx.scripts_dir / HOOK_PROGRAM
        actions: list[Action] = []
        removals: list[tuple[str, dict]] = []
        additions: list[tuple[str, str, str, dict]] = []
        dropped: list[str] = []
        for entry_id, event, matcher, arg, timeout in OBSERVERS:
            want = observer_handler(program, arg, timeout)
            record = manifest.get(entry_id)
            mentions = _mentions(data, arg)
            exact = [m for m in mentions if m[0] == event and m[1].get("matcher") == matcher and m[2] == want]
            others = [m for m in mentions if not any(m[2] is e[2] for e in exact)]
            ours = [m for m in others if record is not None and m[0] == record["event"]
                    and m[1].get("matcher") == record["matcher"] and m[2] == record["handler"]]
            foreign = [m for m in others if not any(m[2] is o[2] for o in ours)]
            if exact:
                whose = "" if record is not None and record["handler"] == want else \
                    " (written by someone else: left alone, and --uninstall will leave it too)"
                actions.append(Action(f"ok    {event} {arg} -> {program}{whose}"))
                removals.extend((m[0], m[2]) for m in ours)
                if ours:
                    dropped.append(entry_id)
                    actions.append(Action(f"drop  this installer's older {arg} entry ({ours[0][2].get('command')})"))
                for m in foreign:
                    actions.append(Action(f"left  another {arg} entry under {m[0]} "
                                          f"({m[2].get('command')}): left alone", left=True))
                continue
            if foreign:
                actions.append(Action(
                    f"left  a {arg} hook this installer did not write is registered under {foreign[0][0]} "
                    f"({foreign[0][2].get('command')}): not adding a second one (remove it from "
                    "settings.json and run the installer again to register "
                    f"{program} {arg})", left=True))
                continue
            if opts.repair and record is None:
                continue
            if ours:
                removals.extend((m[0], m[2]) for m in ours)
                actions.append(Action(f"move  {event} {arg} -> {program} (was {ours[0][2].get('command')}, "
                                      "written by this installer)"))
            else:
                actions.append(Action(f"add   {event} {arg} -> {program}"))
            additions.append((entry_id, event, matcher, want))
        if removals or additions:
            backup = "a backup beside it first" if start is not None else "a new file"
            actions.append(Action(
                f"write {settings_path} ({backup})",
                functools.partial(_settings_apply, ctx, manifest, settings_path, start, data, bom, crlf,
                                  removals, additions, dropped),
            ))
        return actions

    def uninstall(self, ctx, manifest, opts):
        records = [manifest.get(entry_id) for entry_id, *_ in OBSERVERS]
        records = [r for r in records if r is not None]
        settings_record = manifest.get("settings")
        backups = manifest.ids("backup:")
        if not records and settings_record is None and not backups:
            return []
        first = records[0] if records else settings_record
        settings_path = Path(first["path"]) if first is not None else ctx.claude_dir / "settings.json"
        actions: list[Action] = []
        try:
            start, data, bom, crlf = _read_settings(settings_path)
        except InstallError as exc:
            return [Action(f"left  {exc} -- the observer entries stay", left=True)]
        restore: bytes | None | str = "surgical"
        if settings_record is not None and start is not None and _sha256(start) == settings_record["sha256"]:
            if settings_record["before_sha256"] is None:
                restore = None
            else:
                backup = Path(settings_record["backup"]) if settings_record.get("backup") else None
                try:
                    held = backup.read_bytes() if backup is not None else None
                except OSError:
                    held = None
                if held is not None and _sha256(held) == settings_record["before_sha256"]:
                    restore = held
        if restore != "surgical":
            what = "remove it (this installer created it)" if restore is None else \
                "put back the bytes it held before the install (unchanged since)"
            actions.append(Action(
                f"write {settings_path}: {what}",
                functools.partial(_settings_restore, manifest, settings_path, restore if isinstance(restore, bytes) else None),
            ))
        else:
            removals: list[tuple[str, dict]] = []
            for record in records:
                found = [m for m in _mentions(data, record["handler"]["args"][0])]
                exact = [m for m in found if m[0] == record["event"]
                         and m[1].get("matcher") == record["matcher"] and m[2] == record["handler"]]
                if exact:
                    removals.extend((m[0], m[2]) for m in exact)
                    actions.append(Action(f"drop  {record['event']} {record['handler']['args'][0]} entry"))
                elif found:
                    actions.append(Action(
                        f"left  the {record['handler']['args'][0]} entry was changed since the install "
                        f"(now {found[0][2]}): left alone", left=True))
                else:
                    actions.append(Action(f"gone  the {record['handler']['args'][0]} entry (already removed)"))
            if removals:
                actions.append(Action(
                    f"write {settings_path} (only this installer's entries removed)",
                    functools.partial(_settings_surgical, manifest, settings_path, start, data, bom, crlf,
                                      removals, [r["id"] for r in records]),
                ))
            else:
                actions.append(Action(
                    f"clear the observer entries' records ({settings_path} unchanged)",
                    functools.partial(_settings_forget, manifest,
                                      [r["id"] for r in records if not any(
                                          m for m in _mentions(data, r["handler"]["args"][0]))]),
                ))
        for entry in backups:
            path = Path(entry["path"])
            try:
                held = path.read_bytes()
            except FileNotFoundError:
                actions.append(Action(f"gone  {path} (already removed)", functools.partial(manifest.drop, entry["id"])))
                continue
            except OSError:
                held = None
            if held is not None and _sha256(held) == entry["sha256"]:
                actions.append(Action(f"remove {path} (this installer's backup)",
                                      functools.partial(_file_remove, manifest, entry["id"], path)))
            else:
                actions.append(Action(f"left  {path} was changed since the install: left alone", left=True))
        return actions


def _settings_restore(manifest: Manifest, settings_path: Path, data: bytes | None) -> None:
    _restore_settings(settings_path, data)
    for entry_id in ["settings", *[o[0] for o in OBSERVERS]]:
        manifest.drop(entry_id)


def _settings_surgical(manifest: Manifest, settings_path: Path, start: bytes | None, data: dict,
                       bom: bool, crlf: bool, removals: list[tuple[str, dict]], ids: list[str]) -> None:
    from . import hook_activation as ha

    merged = data
    for event, handler in removals:
        merged, _ = ha._remove_handlers(merged, event, [handler])  # noqa: SLF001
    _write_settings(settings_path, start, ha._render_settings(merged, bom, crlf), None)  # noqa: SLF001
    removed = {json.dumps(h, sort_keys=True) for _e, h in removals}
    for entry_id in ids:
        record = manifest.get(entry_id)
        if record is not None and json.dumps(record["handler"], sort_keys=True) in removed:
            manifest.drop(entry_id)
    if not any(manifest.get(o[0]) for o in OBSERVERS):
        manifest.drop("settings")


def _settings_forget(manifest: Manifest, ids: list[str]) -> None:
    for entry_id in ids:
        manifest.drop(entry_id)
    if not any(manifest.get(o[0]) for o in OBSERVERS):
        manifest.drop("settings")


def _file_remove(manifest: Manifest, entry_id: str, path: Path) -> None:
    _unlink_owned(path)
    manifest.drop(entry_id)


# --------------------------------------------------------- the user PATH


def _segments(value: str | None) -> list[str]:
    return [s for s in (value or "").split(";") if s.strip()]


def _on_path(value: str | None, folder: Path) -> bool:
    for segment in _segments(value):
        expanded = os.path.expandvars(segment.strip().strip('"'))
        if _same_path(expanded, folder):
            return True
    return False


def _with(value: str | None, folder: Path) -> str:
    """*value* with *folder* appended, every byte of *value* kept."""
    if not value:
        return str(folder)
    return f"{value}{'' if value.endswith(';') else ';'}{folder}"


def _path_apply(ctx: Context, manifest: Manifest, before: str | None, before_kind: int | None,
                new: str) -> None:
    kind = before_kind if before_kind in (REG_SZ, REG_EXPAND_SZ) else REG_EXPAND_SZ
    manifest.put({"id": "path", "kind": "user-env", "path": f"HKCU\\{USER_ENV_KEY}\\{USER_ENV_VALUE}",
                  "before": before, "before_kind": before_kind, "written": new, "written_kind": kind,
                  "sha256": _sha256(new)})
    ctx.user_env.store(new, kind)
    problem = ctx.user_env.announce()
    if problem:
        ctx.out(f"  note  {problem}")


def _path_restore(ctx: Context, manifest: Manifest, record: dict) -> None:
    if record["before"] is None:
        ctx.user_env.delete()
    else:
        ctx.user_env.store(record["before"], record["before_kind"] or REG_EXPAND_SZ)
    problem = ctx.user_env.announce()
    if problem:
        ctx.out(f"  note  {problem}")
    manifest.drop("path")


class UserPath(Step):
    """The ``self-learn`` commands on PATH. ``uv sync`` leaves them in the
    CLI environment's ``Scripts`` folder; ``install.sh`` links them into
    ``~/.local/bin``. Here the user PATH is edited only with
    ``--add-to-path`` (the previous value recorded); otherwise the one
    command that does it is printed."""

    key = "path"
    title = "self-learn commands on PATH"

    def install(self, ctx, manifest, opts):
        folder = ctx.scripts_dir
        record = manifest.get("path")
        current, kind = ctx.user_env.read()
        if _on_path(current, folder):
            whose = "" if record is not None and record["written"] == current else " (already there)"
            return [Action(f"ok    {folder} is on the user PATH{whose}")]
        if not opts.add_to_path and record is None:
            command = (f"[Environment]::SetEnvironmentVariable('Path', "
                       f"[Environment]::GetEnvironmentVariable('Path', 'User') + ';{folder}', 'User')")
            return [Action(
                f"note  {folder} holds self-learn.exe and is not on your user PATH; the observer "
                "hooks and the skill need it there. Run the installer again with --add-to-path, "
                f"or run this in PowerShell, then open a new terminal: {command}")]
        if record is not None and record["written"] == current:
            new, before, before_kind = _with(record["before"], folder), record["before"], record["before_kind"]
            line = f"redo  {folder} on the user PATH (this installer's entry, unchanged since)"
        else:
            new, before, before_kind = _with(current, folder), current, kind
            line = f"add   {folder} to the end of the user PATH (the previous value is recorded)"
        return [Action(line, functools.partial(_path_apply, ctx, manifest, before, before_kind, new))]

    def uninstall(self, ctx, manifest, opts):
        record = manifest.get("path")
        if record is None:
            return []
        current, _kind = ctx.user_env.read()
        if current == record["written"]:
            what = "remove it (it did not exist before)" if record["before"] is None else \
                "put back the value it held before the install"
            return [Action(f"path  the user PATH is as this installer left it: {what}",
                           functools.partial(_path_restore, ctx, manifest, record))]
        return [Action(
            f"left  the user PATH changed since the install: left alone (remove {ctx.scripts_dir} "
            "from it by hand if you want)", left=True)]


# ---------------------------------------------------------- the host task


def _host_command(ctx: Context) -> list[str]:
    return [str(ctx.scripts_dir / CLI_PROGRAM), "serve"]


def _host_register(ctx: Context, manifest: Manifest, name: str, command: list[str], start: bool) -> None:
    program = Path(command[0])
    if not program.is_file():
        raise InstallError(f"{program} is missing (it comes with uv sync); no task was registered")
    manifest.put({"id": "host", "kind": "task", "path": name, "before": None, "command": command,
                  "home": str(ctx.ledger_home), "sha256": _sha256(json.dumps(command))})
    ctx.tasks.register(name, command, ctx.ledger_home)
    if start:
        ctx.tasks.start(name)


def _host_start(ctx: Context, name: str) -> None:
    ctx.tasks.start(name)


def _host_unregister(ctx: Context, manifest: Manifest, name: str) -> None:
    ctx.tasks.unregister(name)
    manifest.drop("host")


class HostTask(Step):
    """Opt-in (``--register-host``): the background host's per-user logon
    task for this ledger. ``install.sh`` links the unit and never enables
    it; without the option nothing is scheduled here either."""

    key = "host"
    title = "background host task (opt-in)"

    def install(self, ctx, manifest, opts):
        record = manifest.get("host")
        if not opts.register_host and record is None:
            return [Action("skip  no task registered (opt-in: --register-host)")]
        name = ctx.tasks.name(ctx.ledger_home)
        command = _host_command(ctx)
        state = ctx.tasks.state(name)
        if state == "unknown":
            return [Action(f"left  Task Scheduler did not answer about {name}: nothing registered", left=True)]
        if state == "missing":
            if opts.repair and record is None:
                return []
            verb = "redo " if record is not None else "task "
            then = " and start it" if opts.start else " (not started: --start starts it)"
            return [Action(f"{verb} register {name}: {subprocess.list2cmdline(command)}{then}",
                           functools.partial(_host_register, ctx, manifest, name, command, opts.start))]
        if record is None or record["path"] != name:
            return [Action(f"left  {name} is already registered and was not registered by this "
                           "installer: left alone", left=True)]
        if record["command"] != command:
            return [Action(f"task  register {name} again: {subprocess.list2cmdline(command)} (was "
                           f"{subprocess.list2cmdline(record['command'])})",
                           functools.partial(_host_register, ctx, manifest, name, command, opts.start))]
        if opts.start and state != "running":
            return [Action(f"start {name}", functools.partial(_host_start, ctx, name))]
        return [Action(f"ok    {name} is registered ({state})")]

    def uninstall(self, ctx, manifest, opts):
        record = manifest.get("host")
        if record is None:
            return []
        return [Action(f"task  unregister {record['path']} (stops it if it runs)",
                       functools.partial(_host_unregister, ctx, manifest, record["path"]))]


#: THE extension point: every step the installer runs, in order (an
#: uninstall runs them in reverse). A later lane adds its own Step here
#: (the UI's Start menu shortcut, the tray's logon task).
STEPS: list[Step] = [
    UvSync(),
    Link("skill", "skill (junction)", "skills", "skills/self-learn"),
    Link("commands", "slash commands (junction)", "commands", "commands"),
    ObserverHooks(),
    UserPath(),
    HostTask(),
]


class Folders(Step):
    """The folders the junctions and ``settings.json`` needed, removed at
    uninstall when they are empty (``install.sh``'s ``mkdir -p``)."""

    key = "folders"
    title = "folders"

    def install(self, ctx, manifest, opts):
        return []

    def uninstall(self, ctx, manifest, opts):
        actions = []
        entries = sorted(manifest.ids("folder:"), key=lambda e: len(e["path"]), reverse=True)
        for entry in entries:
            actions.append(Action(f"rmdir {entry['path']} (if empty)",
                                  functools.partial(_folder_remove, ctx, manifest, entry["id"], Path(entry["path"]))))
        return actions


def _folder_remove(ctx: Context, manifest: Manifest, entry_id: str, path: Path) -> None:
    if not _remove_empty_folder(path):
        ctx.out(f"  kept  {path} (not empty)")
    manifest.drop(entry_id)


# ------------------------------------------------------------------ checks


def preflight(ctx: Context, opts: Options) -> list[str]:
    """Every reason not to start, one line each; empty when all is well.
    Nothing here changes anything."""
    from .primitives import capabilities

    problems = []
    if ctx.plugin is None:
        problems.append(
            "not running from a self-learn source checkout; run it from the checkout's root with: "
            "uv run --locked --project plugins\\self-learn\\cli self-learn-install")
    else:
        for need in ("skills/self-learn/SKILL.md", "commands", "cli/pyproject.toml", "ui/pyproject.toml"):
            if not (ctx.plugin / need).exists():
                problems.append(f"the checkout at {ctx.plugin} has no {need}; is it complete?")
    if ctx.python < MIN_PYTHON or not ctx.bits64:
        shown = ".".join(str(n) for n in ctx.python)
        problems.append(f"Python {shown} ({'64' if ctx.bits64 else '32'}-bit) is not supported: "
                        f"self-learn on Windows needs a 64-bit Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer")
    if ctx.uv is None:
        problems.append("uv not found (no UV variable naming uv.exe, and no uv.exe on PATH); "
                        "install it from https://docs.astral.sh/uv/")
    if ctx.git is None:
        problems.append("Git for Windows not found (no git.exe on PATH); install it from https://git-scm.com/")
    else:
        try:
            result = ctx.run([ctx.git, "--version"], GIT_TIMEOUT_S)
            version = result.stdout.decode("utf-8", "replace") if isinstance(result.stdout, bytes) else (result.stdout or "")
        except (OSError, subprocess.TimeoutExpired) as exc:
            problems.append(f"{ctx.git} --version did not answer ({exc})")
        else:
            if result.returncode != 0 or ".windows." not in version:
                problems.append(f"{ctx.git} is not Git for Windows (it says {version.strip()!r}); "
                                "install it from https://git-scm.com/")
    claude, why = ctx.find_claude()
    if claude is None:
        problems.append(f"Claude Code not found ({why}); install it: irm https://claude.ai/install.ps1 | iex")
    if opts.register_host and not opts.uninstall and not all(
            capabilities.AVAILABLE[cap] for cap in capabilities.REQUIRES[HOST_FORM]):
        problems.append("--register-host: the background host (self-learn serve) is not available on "
                        "Windows yet, so no task would run; leave the option out for now")
    return problems


# ---------------------------------------------------------------- the run


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description=("Install self-learn from this Windows source checkout: uv sync, the skill and "
                     "commands for Claude Code, the observer hooks, and (opt-in) PATH and the host task."),
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--repair", action="store_true",
                      help="re-do the recorded steps whose result is gone")
    mode.add_argument("--uninstall", action="store_true",
                      help="remove what this installer wrote and still holds what it wrote")
    parser.add_argument("--dry-run", action="store_true", help="print every step; change nothing")
    parser.add_argument("--add-to-path", action="store_true",
                        help="append the CLI's Scripts folder to the user PATH")
    parser.add_argument("--register-host", action="store_true",
                        help="register the background host's logon task (never started without --start)")
    parser.add_argument("--start", action="store_true", help="with --register-host: start the task now")
    return parser


def _options(argv: Sequence[str] | None) -> Options:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.start and not args.register_host:
        parser.error("--start needs --register-host")
    if args.uninstall and (args.add_to_path or args.register_host):
        parser.error("--uninstall takes no other step option")
    return Options(dry_run=args.dry_run, repair=args.repair, uninstall=args.uninstall,
                   register_host=args.register_host, start=args.start, add_to_path=args.add_to_path)


def execute(argv: Sequence[str] | None, ctx: Context) -> int:
    """The installer against *ctx*, on any system (the tests' way in)."""
    opts = _options(argv)
    say = ctx.out
    if not opts.uninstall:
        problems = preflight(ctx, opts)
        if problems:
            for problem in problems:
                say(f"{PROG}: {problem}")
            say(f"{PROG}: nothing was changed")
            return EXIT_REFUSED
    try:
        manifest = Manifest.load(ctx.state_dir)
    except InstallError as exc:
        say(f"{PROG}: {exc}")
        return EXIT_REFUSED
    if opts.uninstall and not manifest.exists:
        say(f"{PROG}: nothing to uninstall (no manifest at {manifest.path})")
        return EXIT_OK
    if opts.repair and not manifest.exists:
        say(f"{PROG}: nothing recorded to repair (no manifest at {manifest.path}); run it without --repair")
        return EXIT_REFUSED

    steps = [*reversed(STEPS), Folders()] if opts.uninstall else list(STEPS)
    try:
        plans = [(step, step.uninstall(ctx, manifest, opts) if opts.uninstall
                  else step.install(ctx, manifest, opts)) for step in steps]
    except InstallError as exc:
        say(f"{PROG}: {exc}")
        return EXIT_REFUSED
    except OSError as exc:
        say(f"{PROG}: {exc}; nothing was changed")
        return EXIT_REFUSED

    left = 0
    for step, actions in plans:
        if not actions:
            continue
        say(f"== {step.title} ==")
        for action in actions:
            left += action.left
            if action.apply is None or opts.dry_run:
                say(f"  {'[dry] ' if opts.dry_run and action.apply else ''}{action.line}")
                continue
            say(f"  {action.line}")
            try:
                action.apply()
            except InstallError as exc:
                say(f"{PROG}: {exc}")
                return EXIT_REFUSED
            except Exception as exc:  # noqa: BLE001 - one line, then stop
                notes = "; ".join(getattr(exc, "__notes__", []) or [])
                say(f"{PROG}: {step.title}: {type(exc).__name__}: {exc}{' (' + notes + ')' if notes else ''}")
                say(f"{PROG}: stopped; what was done so far is recorded in {manifest.path}")
                return EXIT_REFUSED

    if opts.uninstall and not opts.dry_run:
        if manifest.entries:
            manifest.save()
            say(f"kept {manifest.path}: it still names what was left")
        else:
            for folder in manifest.remove():
                say(f"  kept  {folder} (not empty)")
    if opts.dry_run:
        say("dry run: nothing was changed")
    else:
        say("done." if not left else f"done; {left} item(s) left as they were (see the 'left' lines)")
    return EXIT_LEFT if left else EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    if os.name != "nt":
        print(NOT_WINDOWS, file=sys.stderr)
        return EXIT_REFUSED
    try:
        sys.stdout.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass
    return execute(argv, default_context())


if __name__ == "__main__":
    raise SystemExit(main())
