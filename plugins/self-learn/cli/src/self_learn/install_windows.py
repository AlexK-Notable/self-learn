"""The native Windows installer: what ``install.sh`` does on Linux, for a
Windows source checkout (parity plan 1.6, 3.7 row 9W).

Two steps, from the checkout's root, in PowerShell::

    uv sync --locked --project plugins\\self-learn\\cli --extra desktop
    uv run --no-sync --project plugins\\self-learn\\cli self-learn-install

The first builds the CLI's own environment (``plugins\\self-learn\\cli\\.venv``)
and changes nothing else; the installer then runs FROM that environment and
never syncs it: it only checks, with ``uv sync --locked --check``, that it
matches the lock, and refuses a real install when it does not or cannot
tell. What it does, each step idempotent:

- ``uv sync --locked`` for the UI project only (its own ``.venv``);
- the skill and the slash commands made visible to Claude Code: directory
  junctions ``<claude>\\skills\\self-learn`` and ``<claude>\\commands\\
  self-learn`` to the checkout's folders, the Linux symbolic links' twins;
- the two observer hooks (``self-learn-hook.exe session-start`` and
  ``read-observed``) written into ``<claude>\\settings.json`` in exec form;
- with ``--add-to-path``: the CLI environment's ``Scripts`` folder appended
  to the user PATH;
- with ``--register-host`` (and ``--start``): the background host's per-user
  logon task, through ``primitives.supervisor``. Without it nothing is
  scheduled, as ``install.sh`` never enables a unit.

``--dry-run`` prints every step and changes nothing (it runs no ``uv sync``
of any kind and takes no lock); ``--repair`` finishes and re-does what the
manifest planned and what is gone; ``--uninstall`` removes only what this
installer wrote and still holds what it wrote, and names everything it
leaves.

How it stays safe on a person's profile:

- **One manifest per checkout and user**, ``%LOCALAPPDATA%\\self-learn\\
  install\\checkout-<digest>.json``, validated strictly on load (kind,
  version, the checkout, the user, the Claude folder, every entry's kind and
  fields). Every path a recorded entry names must be one this installer can
  create for this user and this checkout (:meth:`Manifest.validate`); a file
  that says otherwise is refused and nothing changes.
- **One installer at a time** for this user (a lock held for the whole run).
- **Write-ahead records**: each change is recorded as ``pending`` before it
  is made and ``done`` after it is read back, so ``--repair`` knows what an
  interrupted run left.
- **Read-modify-write** for ``settings.json`` and PATH: the long step (the
  UI sync) runs first; each of the two is then read again, changed, compared
  once more just before the atomic replace, and started over (at most
  :data:`WRITE_ATTEMPTS` times) if it changed in between.
- ``settings.json`` is written only when it round-trips through the shared
  parser and renderer without loss (no duplicate keys, no number that would
  change, bounded size and depth); otherwise the installer refuses and prints
  the two entries for the person to add by hand. Backups keep the original's
  access and are pruned to the first one plus :data:`KEEP_ROLLBACK_BACKUPS`.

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
import re
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path, PureWindowsPath
from typing import Any, Callable, Protocol, Sequence

PROG = "self-learn-install"

#: The one line the entry point prints on any system but native Windows.
NOT_WINDOWS = (
    f"{PROG}: this installer is for native Windows; on Linux and macOS run "
    "./install.sh from the checkout's root (nothing was changed)"
)

#: The two commands a person runs, in order (printed by the refusals).
SYNC_COMMAND = "uv sync --locked --project plugins\\self-learn\\cli --extra desktop"
RUN_COMMAND = "uv run --no-sync --project plugins\\self-learn\\cli self-learn-install"

EXIT_OK = 0
#: A check or a step refused, or a step failed.
EXIT_REFUSED = 1
#: Everything that could be done was done; some entries were left as they
#: were (each named in a ``left`` line).
EXIT_LEFT = 3

MANIFEST_KIND = "self-learn-install-manifest"
MANIFEST_VERSION = 1

#: The oldest Python this installer accepts on Windows: the oldest one the
#: Windows CI jobs run (3.12 and 3.13).
MIN_PYTHON = (3, 12)
UV_SYNC_TIMEOUT_S = 900.0
UV_CHECK_TIMEOUT_S = 120.0
GIT_TIMEOUT_S = 10.0
SCHTASKS_TIMEOUT_S = 15.0

#: How many times a read-modify-write of settings.json or PATH starts over
#: when the value changed between its read and its replace.
WRITE_ATTEMPTS = 3
#: Settings backups kept besides the first one (the pre-install bytes).
KEEP_ROLLBACK_BACKUPS = 2
#: settings.json limits: larger or deeper files are refused, never parsed
#: into a rewrite (Claude Code's own file is a few kilobytes).
MAX_SETTINGS_BYTES = 1024 * 1024
MAX_SETTINGS_DEPTH = 64
#: The largest environment-variable value Windows carries, in UTF-16 code
#: units including the terminator (``SetEnvironmentVariable``,
#: ``CreateProcess``'s environment block). A process's PATH is the machine
#: PATH, ``;`` and the user PATH, so the installer refuses an addition that
#: would make that combination longer than this.
MAX_ENV_VALUE = 32767

CLI_PROGRAM = "self-learn.exe"
HOOK_PROGRAM = "self-learn-hook.exe"
LAUNCHER_PROGRAM = "self-learn-supervise.exe"
UI_PROGRAM = "self-learn-ui.exe"

#: The two observer hooks: (manifest id, event, matcher, the exec-form
#: handler's argument, its timeout). The Linux entries in the hooks'
#: headers: SessionStart with matcher ``""`` and no timeout (the hook bounds
#: itself at 4 s), PostToolUse ``Read`` with a 5 s timeout.
OBSERVERS = (
    ("hook:session-start", "SessionStart", "", "session-start", None),
    ("hook:read-observed", "PostToolUse", "Read", "read-observed", 5),
)

#: Where the user PATH lives (``HKEY_CURRENT_USER\\<key>``, value ``Path``).
USER_ENV_KEY = "Environment"
USER_ENV_VALUE = "Path"
MACHINE_ENV_KEY = "SYSTEM\\CurrentControlSet\\Control\\Session Manager\\Environment"
REG_SZ = 1
REG_EXPAND_SZ = 2

#: ``capabilities.REQUIRES`` form whose switches the host task needs: the
#: task runs ``self-learn serve``.
HOST_FORM = "serve"

#: Variables that would send a uv child to another environment than the
#: project's own ``.venv``; removed from every uv child's environment.
UV_REDIRECTS = ("UV_PROJECT_ENVIRONMENT", "UV_PROJECT", "VIRTUAL_ENV")

_BACKUP_NAME = re.compile(r"settings\.json\.self-learn-bak\.[0-9]{1,24}")


class InstallError(Exception):
    """A step failed or refused; the message is the one line to print."""


# ------------------------------------------------------------- the context


class Runner(Protocol):
    def __call__(self, argv: Sequence[str], timeout: float,
                 env: dict[str, str] | None = None) -> subprocess.CompletedProcess: ...


class UserEnvironment(Protocol):
    """The user PATH value: read, store, delete, tell running programs, and
    the machine PATH's length."""

    def read(self) -> tuple[object, int | None]: ...

    def store(self, value: str, kind: int) -> None: ...

    def delete(self) -> None: ...

    def announce(self) -> str | None: ...

    def machine_length(self) -> int: ...


class HostTasks(Protocol):
    """The parts of ``primitives.supervisor`` the installer uses, plus the
    live task's action (to tell this installer's task from a changed one)."""

    def name(self, home: Path) -> str: ...

    def definition(self, name: str) -> tuple[str, str] | None: ...

    def expected(self, name: str, command: list[str], home: Path) -> tuple[str, str]: ...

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
    lock_path: Path
    ledger_home: Path
    user: str
    running_prefix: Path
    uv: str | None
    uv_problem: str | None
    git: str | None
    git_problem: str | None
    run: Runner
    find_claude: Callable[[], tuple[str | None, str]]
    user_env: UserEnvironment
    tasks: HostTasks
    check_volume: Callable[[Path], str | None]
    #: Called at named points of a write (tests change a file there).
    checkpoint: Callable[[str], None] = lambda _where: None
    python: tuple[int, int] = field(default_factory=lambda: (sys.version_info[0], sys.version_info[1]))
    bits64: bool = sys.maxsize > 2**32
    out: Callable[[str], None] = print

    # Every place the installer writes, derived from the checkout and the
    # Claude folder, never from a file.

    @property
    def cli_project(self) -> Path:
        assert self.plugin is not None
        return self.plugin / "cli"

    @property
    def ui_project(self) -> Path:
        assert self.plugin is not None
        return self.plugin / "ui"

    @property
    def cli_env(self) -> Path:
        return self.cli_project / ".venv"

    @property
    def scripts_dir(self) -> Path:
        return self.cli_env / "Scripts"

    @property
    def ui_scripts_dir(self) -> Path:
        return self.ui_project / ".venv" / "Scripts"

    @property
    def settings_path(self) -> Path:
        return self.claude_dir / "settings.json"

    @property
    def hook_program(self) -> Path:
        return self.scripts_dir / HOOK_PROGRAM


def _canon(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(str(path))))


def _same_path(a: str | Path, b: str | Path) -> bool:
    return _canon(a) == _canon(b)


def _inside(path: str | Path, root: str | Path) -> bool:
    here, top = _canon(path), _canon(root)
    return here == top or here.startswith(top.rstrip(os.sep) + os.sep)


def _bounded(argv: Sequence[str], timeout: float,
             env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    from .primitives import procs

    if os.name == "nt" and "--check" in argv:
        raise OSError("probe W7")
    return procs.run_bounded(list(argv), timeout=timeout, env=env)


def _absolute_entry(entry: str) -> bool:
    if os.name == "nt":
        pure = PureWindowsPath(entry)
        return bool(pure.drive) and bool(pure.root)
    return os.path.isabs(entry)


def _same_file(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def path_program(name: str, *, env: dict[str, str] | None = None,
                 checkout: Path | None = None) -> str | None:
    """``<name>.exe`` in a fully qualified PATH folder, never the current
    folder (compared by file identity, so a junction to it does not count)
    and never inside the checkout: the rule the rest of the Windows code
    uses, ``.exe`` only."""
    env = dict(os.environ) if env is None else env
    current = os.path.abspath(os.curdir)
    for entry in env.get("PATH", "").split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry or not _absolute_entry(entry) or _same_file(entry, current):
            continue
        candidate = os.path.join(entry, f"{name}.exe")
        if not os.path.isfile(candidate):
            continue
        resolved = os.path.realpath(candidate)
        if checkout is not None and (_inside(candidate, checkout) or _inside(resolved, checkout)):
            continue
        if _same_file(os.path.dirname(resolved), current):
            continue
        return candidate
    return None


def find_uv(*, env: dict[str, str] | None = None,
            checkout: Path | None = None) -> tuple[str | None, str | None]:
    """``(uv, None)``, or ``(None, why)``. ``UV`` (which ``uv run`` sets) is
    used only when it is an absolute path to an existing ``uv.exe`` outside
    the checkout; any other ``UV`` is refused, not passed over."""
    env = dict(os.environ) if env is None else env
    named = env.get("UV")
    if named:
        if not _absolute_entry(named) or os.path.basename(named).lower() != "uv.exe":
            return None, f"UV={named} is not an absolute path to uv.exe; unset it or fix it"
        if not os.path.isfile(named):
            return None, f"UV={named} does not exist; unset it or fix it"
        resolved = os.path.realpath(named)
        if checkout is not None and (_inside(named, checkout) or _inside(resolved, checkout)):
            return None, f"UV={named} is inside the checkout; it must name uv's own uv.exe"
        return named, None
    found = path_program("uv", env=env, checkout=checkout)
    if found is None:
        return None, "uv not found (no uv.exe on PATH); install it from https://docs.astral.sh/uv/"
    return found, None


def find_git(*, env: dict[str, str] | None = None, checkout: Path | None = None) -> tuple[str | None, str | None]:
    found = path_program("git", env=env, checkout=checkout)
    if found is None:
        return None, "Git for Windows not found (no git.exe on PATH); install it from https://git-scm.com/"
    return found, None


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


def uv_environment(env: dict[str, str] | None = None) -> dict[str, str]:
    """A uv child's environment: this one without :data:`UV_REDIRECTS`."""
    env = dict(os.environ) if env is None else dict(env)
    for name in list(env):
        if name.upper() in UV_REDIRECTS:
            del env[name]
    return env


def _os_error(exc: BaseException) -> OSError:
    return OSError(0, getattr(exc, "strerror", str(exc)), None, getattr(exc, "winerror", None))


class RegistryEnvironment:
    """``HKEY_CURRENT_USER\\<key>``'s ``Path`` through ``winreg``."""

    def __init__(self, key: str = USER_ENV_KEY, value: str = USER_ENV_VALUE) -> None:
        self.key = key
        self.value = value

    def read(self) -> tuple[object, int | None]:
        if sys.platform == "win32":
            import winreg

            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.key, 0, winreg.KEY_READ) as handle:
                    found, kind = winreg.QueryValueEx(handle, self.value)
            except FileNotFoundError:
                return None, None
            return found, kind
        raise NotImplementedError("the user PATH lives in the Windows registry")

    def store(self, value: str, kind: int) -> None:
        if sys.platform == "win32":
            import winreg

            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, self.key, 0, winreg.KEY_SET_VALUE) as handle:
                winreg.SetValueEx(handle, self.value, 0, kind, value)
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

    def machine_length(self) -> int:
        if sys.platform == "win32":
            import winreg

            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, MACHINE_ENV_KEY, 0, winreg.KEY_READ) as handle:
                    found, kind = winreg.QueryValueEx(handle, "Path")
            except FileNotFoundError:
                return 0
            if not isinstance(found, str):
                return 0
            return _utf16_len(os.path.expandvars(found) if kind == REG_EXPAND_SZ else found)
        raise NotImplementedError("the machine PATH lives in the Windows registry")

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


def _decode_task_xml(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    if b"\x00" in data[:200]:
        return data.decode("utf-16-le")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("mbcs" if sys.platform == "win32" else "latin-1")


def task_action(xml_text: str) -> tuple[str, str] | None:
    """The one ``Exec`` action of a Task Scheduler definition, as
    ``(command, arguments)``; ``None`` for any other shape."""
    from xml.etree import ElementTree

    text = re.sub(r"^\s*<\?xml[^>]*\?>", "", xml_text.lstrip("\ufeff"))
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError:
        return None
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    actions = root.findall("t:Actions/*", ns)
    if len(actions) != 1 or not actions[0].tag.endswith("}Exec"):
        return None
    return (actions[0].findtext("t:Command", "", ns) or "", actions[0].findtext("t:Arguments", "", ns) or "")


class SupervisorTasks:
    """``primitives.supervisor`` itself; the live action is read with
    ``schtasks /Query /XML`` from the system folder."""

    def name(self, home: Path) -> str:
        from .primitives import supervisor

        return supervisor.host_name(home)

    def definition(self, name: str) -> tuple[str, str] | None:
        from .primitives import _supervisor_tasks as tasks

        found = tasks.query(name)
        if found is None:
            return None
        if isinstance(found, tasks.QueryFailed):
            raise InstallError(f"Task Scheduler did not answer about {name} ({found.detail}); nothing was changed for it")
        result = _bounded([tasks.schtasks_exe(), "/Query", "/TN", name, "/XML"], SCHTASKS_TIMEOUT_S)
        if result.returncode != 0:
            raise InstallError(f"schtasks /Query {name} failed (exit {result.returncode}); nothing was changed for it")
        raw = result.stdout if isinstance(result.stdout, bytes) else str(result.stdout).encode("utf-8")
        action = task_action(_decode_task_xml(raw))
        return action if action is not None else ("?", "?")

    def expected(self, name: str, command: list[str], home: Path) -> tuple[str, str]:
        from .primitives import _supervisor_tasks as tasks

        program, arguments, _folder = tasks.action_for(name, command, Path(os.path.abspath(home.expanduser())))
        return program, arguments

    def register(self, name: str, command: list[str], home: Path) -> None:
        from .primitives import supervisor

        supervisor.register(name, command, description="self-learn background host", home=home)

    def start(self, name: str) -> None:
        from .primitives import supervisor

        supervisor.start(name)

    def unregister(self, name: str) -> None:
        from .primitives import supervisor

        supervisor.unregister(name)


def _windows_volume(path: Path) -> str | None:
    """Why a junction cannot live at or point into *path* (the nearest
    existing folder of it is checked), or ``None``."""
    if sys.platform == "win32":
        from .primitives import _links_windows
        from .primitives.links import LinkTargetUnsupported

        probe = Path(os.path.abspath(path))
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        try:
            _links_windows._local_ntfs(probe)  # noqa: SLF001 - the junction backend's own rule
        except LinkTargetUnsupported as exc:
            return f"{path}: {exc.strerror}"
        except OSError as exc:
            return f"{path}: {exc}"
        return None
    return None


def _current_user() -> str:
    if sys.platform == "win32":
        from .primitives import _supervisor_tasks

        return _supervisor_tasks.current_sid()
    return f"uid-{os.getuid()}"


def default_context() -> Context:
    """The machine as it is: the checkout this package runs from, the Claude
    folder ``names.claude_root`` resolves (``SELF_LEARN_CLAUDE_DIR``,
    ``CLAUDE_CONFIG_DIR``, else ``%USERPROFILE%\\.claude``), the ledger
    ``SELF_LEARN_HOME`` names, and the environment running now."""
    from . import _package_data, provider
    from .primitives import names

    project = _package_data.checkout_project()
    plugin = project.parent if project is not None else None
    uv, uv_problem = find_uv(checkout=plugin)
    git, git_problem = find_git(checkout=plugin)
    return Context(
        plugin=plugin,
        claude_dir=Path(os.path.abspath(names.claude_root(use="runtime"))),
        state_dir=state_dir(),
        lock_path=names.cache_root() / "installer" / "install.lock",
        ledger_home=Path(os.path.abspath(names.ledger_home())),
        user=_current_user(),
        running_prefix=Path(sys.prefix),
        uv=uv,
        uv_problem=uv_problem,
        git=git,
        git_problem=git_problem,
        run=_bounded,
        find_claude=provider._installed_cli_path_windows,  # noqa: SLF001 - the one Windows search
        user_env=RegistryEnvironment(),
        tasks=SupervisorTasks(),
        check_volume=_windows_volume,
    )


# ------------------------------------------------- the writes, all of them
#
# Every change this installer makes to the disk is one of the functions in
# this section, and each is called only with a path the manifest validation
# or the context derived. None of it is a ledger or a host: the Claude
# folder (settings.json, its backups, the two junctions and the folders
# for them) and the installer's own state folder.


def _write_manifest(path: Path, data: bytes) -> None:
    from .primitives import fsops

    path.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(path, data)


def _unlink_owned(path: Path) -> None:
    path.unlink(missing_ok=True)


def _copy_access(like: Path | None, path: Path) -> None:
    """Give *path* (still empty) the access *like* has: on Windows its DACL
    with the same protection (an inherited DACL is inherited again in the
    same folder), elsewhere its mode bits; a new file (no *like*) gets the
    folder's default."""
    if like is None:
        if os.name != "nt":
            os.chmod(path, 0o644)
        return
    if sys.platform == "win32":
        import pywintypes
        import win32security

        try:
            sd = win32security.GetFileSecurity(str(like), win32security.DACL_SECURITY_INFORMATION)
            control, _revision = sd.GetSecurityDescriptorControl()
            protected = bool(control & win32security.SE_DACL_PROTECTED)
            info = win32security.DACL_SECURITY_INFORMATION | (
                win32security.PROTECTED_DACL_SECURITY_INFORMATION if protected
                else win32security.UNPROTECTED_DACL_SECURITY_INFORMATION)
            win32security.SetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT, info,
                                               None, None, sd.GetSecurityDescriptorDacl(), None)
        except pywintypes.error as exc:
            raise _os_error(exc) from exc
        return
    os.chmod(path, stat.S_IMODE(os.stat(like).st_mode))


def _write_file_like(path: Path, data: bytes, like: Path | None, *, replace: bool) -> None:
    """Write *data* to *path* through a temporary in the same folder that
    gets *like*'s access BEFORE its first byte, then either replace *path*
    atomically (``replace``) or publish it under the new name *path* without
    ever overwriting one."""
    from .primitives import fsops

    tmp = path.parent / f".{path.name}.self-learn-{os.getpid()}-{time.time_ns()}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            _copy_access(like, tmp)
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if replace:
            fsops.replace_staged(tmp, path)
        elif os.name == "nt":
            os.rename(tmp, path)  # never replaces an existing name on Windows
        else:
            os.link(tmp, path)  # fails on an existing name
            tmp.unlink()
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _place_link(link: Path, target: Path, staging: Path) -> None:
    """A junction (POSIX: a symbolic link) made under *staging*, an owned
    temporary name, then published at *link* by a rename that never
    replaces an occupied name."""
    from .primitives import links

    links.create(staging, target, directory=True)
    try:
        if os.name == "nt":
            os.rename(staging, link)
        else:
            os.link(staging, link, follow_symlinks=False)
            staging.unlink()
    except BaseException:
        if links.is_any_link(staging):
            _drop_link(staging)
        raise


def _drop_link(link: Path) -> None:
    """Remove the link entry itself (never what it points to)."""
    from .primitives import links

    links.remove(link)


# ---------------------------------------------------------- the manifest


def _sha256(data: bytes | str) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def _handler_sha(handler: dict) -> str:
    return _sha256(json.dumps(handler, sort_keys=True))


def manifest_path(ctx: Context) -> Path:
    assert ctx.plugin is not None
    return ctx.state_dir / f"checkout-{_sha256(_canon(ctx.plugin))[:16]}.json"


_FIXED_IDS = {"uv:ui": "command", "skill": "junction", "commands": "junction", "settings": "file-edit",
              "path": "user-env", "host": "task", **{o[0]: "settings-hook" for o in OBSERVERS}}
_STATUSES = ("pending", "done")


def link_paths(ctx: Context) -> dict[str, tuple[Path, Path]]:
    """``{id: (link, target)}`` for the two junctions this installer makes."""
    assert ctx.plugin is not None
    return {
        "skill": (ctx.claude_dir / "skills" / "self-learn", ctx.plugin / "skills" / "self-learn"),
        "commands": (ctx.claude_dir / "commands" / "self-learn", ctx.plugin / "commands"),
    }


def observer_handler(program: Path, arg: str, timeout: int | None) -> dict:
    """The exec-form handler: Claude Code spawns *program* with *arg*, no
    shell (plan 2.2)."""
    handler: dict[str, Any] = {"type": "command", "command": str(program), "args": [arg]}
    if timeout is not None:
        handler["timeout"] = timeout
    return handler


def expected_observers(ctx: Context) -> dict[str, tuple[str, str, dict]]:
    return {entry_id: (event, matcher, observer_handler(ctx.hook_program, arg, timeout))
            for entry_id, event, matcher, arg, timeout in OBSERVERS}


def host_command(ctx: Context) -> list[str]:
    return [str(ctx.scripts_dir / CLI_PROGRAM), "serve"]


class Manifest:
    """What this installer wrote for this checkout and user. Rewritten
    atomically after every change, and BEFORE the change it records."""

    def __init__(self, path: Path, data: dict, exists: bool) -> None:
        self.path = path
        self.data = data
        self.exists = exists

    @classmethod
    def fresh(cls, ctx: Context) -> "Manifest":
        assert ctx.plugin is not None
        return cls(manifest_path(ctx), {
            "kind": MANIFEST_KIND, "version": MANIFEST_VERSION, "checkout": str(ctx.plugin),
            "user": ctx.user, "claude_dir": str(ctx.claude_dir), "ledger_home": str(ctx.ledger_home),
            "plan": {"add_to_path": False, "register_host": False}, "created_folders": [], "entries": [],
        }, False)

    @classmethod
    def load(cls, ctx: Context) -> "Manifest":
        path = manifest_path(ctx)
        if not path.exists():
            return cls.fresh(ctx)
        try:
            raw = path.read_bytes()
            if len(raw) > MAX_SETTINGS_BYTES:
                raise ValueError("larger than any manifest this installer writes")
            data = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise InstallError(f"the install manifest {path} cannot be read ({exc}); nothing was changed") from exc
        problem = cls.validate(data, ctx)
        if problem is not None:
            raise InstallError(f"the install manifest {path} {problem}; nothing was changed")
        return cls(path, data, True)

    @staticmethod
    def validate(data: object, ctx: Context) -> str | None:
        """Why *data* is not a manifest this installer may act on for *ctx*,
        or ``None``. Every recorded path must be one this installer can
        create for this user and this checkout."""
        if not isinstance(data, dict) or data.get("kind") != MANIFEST_KIND:
            return "is not a self-learn install manifest"
        version = data.get("version")
        if not isinstance(version, int) or isinstance(version, bool):
            return "has no version"
        if version > MANIFEST_VERSION:
            return f"was written by a newer installer (version {version}); use that installer"
        if version != MANIFEST_VERSION:
            return f"has version {version}, which this installer does not read"
        want = {"kind", "version", "checkout", "user", "claude_dir", "ledger_home", "plan",
                "created_folders", "entries"}
        if set(data) != want:
            return f"has the fields {sorted(data)}, not {sorted(want)}"
        assert ctx.plugin is not None
        if not isinstance(data["checkout"], str) or not _same_path(data["checkout"], ctx.plugin):
            return f"belongs to the checkout {data['checkout']!r}, not {ctx.plugin}"
        if data["user"] != ctx.user:
            return "belongs to another user"
        if not isinstance(data["claude_dir"], str) or not _same_path(data["claude_dir"], ctx.claude_dir):
            return (f"was written for the Claude folder {data['claude_dir']!r}, not {ctx.claude_dir} "
                    "(set CLAUDE_CONFIG_DIR as it was, or uninstall with it first)")
        if not isinstance(data["ledger_home"], str):
            return "has no ledger"
        plan = data["plan"]
        if (not isinstance(plan, dict) or set(plan) != {"add_to_path", "register_host"}
                or not all(isinstance(v, bool) for v in plan.values())):
            return "has a malformed plan"
        allowed_state = {_canon(ctx.state_dir), _canon(ctx.state_dir.parent)}
        folders = data["created_folders"]
        if not isinstance(folders, list) or not all(isinstance(f, str) and _canon(f) in allowed_state for f in folders):
            return "names state folders this installer does not create"
        entries = data["entries"]
        if not isinstance(entries, list):
            return "has no entry list"
        seen: set[str] = set()
        links = link_paths(ctx)
        observers = expected_observers(ctx)
        allowed_folders = {_canon(ctx.claude_dir), _canon(ctx.claude_dir / "skills"), _canon(ctx.claude_dir / "commands")}
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                return "has an entry without an id"
            entry_id = entry["id"]
            if entry_id in seen:
                return f"names {entry_id} twice"
            seen.add(entry_id)
            kind = entry.get("kind")
            if entry_id.startswith("folder:"):
                expected_kind = "folder"
            elif entry_id.startswith("backup:"):
                expected_kind = "file"
            else:
                expected_kind = _FIXED_IDS.get(entry_id)
            if expected_kind is None:
                return f"has an entry this installer does not write ({entry_id})"
            if kind != expected_kind:
                return f"has {entry_id} of kind {kind!r}"
            problem = _validate_entry(entry, expected_kind, ctx, links, observers, allowed_folders, data)
            if problem is not None:
                return f"has {entry_id} that {problem}"
        return None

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

    def mark(self, entry_id: str, status: str) -> None:
        entry = self.get(entry_id)
        if entry is not None and entry.get("status") != status:
            self.put({**entry, "status": status})

    def drop(self, entry_id: str) -> None:
        if self.get(entry_id) is None:
            return
        self.data["entries"] = [e for e in self.entries if e["id"] != entry_id]
        self.save()

    def save(self) -> None:
        if not self.exists:
            self.data["created_folders"] = [str(f) for f in (self.path.parent.parent, self.path.parent)
                                            if not f.exists()]
        _write_manifest(self.path, (json.dumps(self.data, indent=2, sort_keys=True) + "\n").encode("utf-8"))
        self.exists = True

    def remove(self) -> list[str]:
        """Delete the manifest, then the state folders its first save
        created when they are empty; the folders it kept."""
        _unlink_owned(self.path)
        self.exists = False
        kept = []
        for folder in reversed([Path(p) for p in self.data.get("created_folders") or []]):
            if _rmdir_if_empty(folder) == "kept":
                kept.append(str(folder))
        return kept


def _is_str_or_none(value: object) -> bool:
    return value is None or isinstance(value, str)


def _validate_entry(entry: dict, kind: str, ctx: Context, links: dict, observers: dict,
                    allowed_folders: set[str], data: dict) -> str | None:
    """One entry's fields, and that its paths are this installer's own."""
    status_ok = entry.get("status") in _STATUSES
    if kind == "folder":
        if set(entry) != {"id", "kind", "path"} or not isinstance(entry["path"], str):
            return "is malformed"
        if entry["id"] != f"folder:{_canon(entry['path'])}" or _canon(entry["path"]) not in allowed_folders:
            return "names a folder this installer does not create"
        return None
    if kind == "file":
        if set(entry) != {"id", "kind", "path", "sha256", "role"} or not isinstance(entry["path"], str):
            return "is malformed"
        path = Path(entry["path"])
        if (not _same_path(path.parent, ctx.claude_dir) or not _BACKUP_NAME.fullmatch(path.name)
                or entry["id"] != f"backup:{path.name}" or entry["role"] not in ("baseline", "rollback")
                or not isinstance(entry["sha256"], str)):
            return "names a file that is not one of this installer's settings backups"
        return None
    if not status_ok:
        return "has no status"
    if kind == "command":
        if set(entry) != {"id", "kind", "status", "args"} or entry["args"] != ui_sync_args(ctx):
            return "is not this installer's UI sync"
        return None
    if kind == "junction":
        link, target = links[entry["id"]]
        if set(entry) != {"id", "kind", "status", "path", "target", "staging"}:
            return "is malformed"
        if not _same_path(entry["path"], link) or not _same_path(entry["target"], target):
            return f"names a link other than {link} -> {target}"
        staging = entry["staging"]
        if not _is_str_or_none(staging) or (staging is not None and (
                not _same_path(Path(staging).parent, link.parent)
                or not Path(staging).name.startswith(f".self-learn-{entry['id']}.staging-"))):
            return "names a staging entry this installer does not make"
        return None
    if kind == "file-edit":
        if set(entry) != {"id", "kind", "status", "path", "baseline_absent", "before_sha256", "sha256", "backup"}:
            return "is malformed"
        if not _same_path(entry["path"], ctx.settings_path):
            return f"names a settings file other than {ctx.settings_path}"
        if (not isinstance(entry["baseline_absent"], bool) or not _is_str_or_none(entry["before_sha256"])
                or not isinstance(entry["sha256"], str) or not _is_str_or_none(entry["backup"])):
            return "is malformed"
        if entry["backup"] is not None and not any(e.get("id") == f"backup:{Path(entry['backup']).name}"
                                                   for e in data["entries"] if isinstance(e, dict)):
            return "names a backup the manifest does not record"
        return None
    if kind == "settings-hook":
        event, matcher, handler = observers[entry["id"]]
        if set(entry) != {"id", "kind", "status", "path", "event", "matcher", "handler", "sha256"}:
            return "is malformed"
        if (not _same_path(entry["path"], ctx.settings_path) or entry["event"] != event
                or entry["matcher"] != matcher or entry["handler"] != handler
                or entry["sha256"] != _handler_sha(handler)):
            return "is not the entry this installer writes for this checkout"
        return None
    if kind == "user-env":
        if set(entry) != {"id", "kind", "status", "folder", "before", "before_kind", "written", "written_kind"}:
            return "is malformed"
        if not _same_path(entry["folder"], ctx.scripts_dir):
            return f"names a folder other than {ctx.scripts_dir}"
        if (not _is_str_or_none(entry["before"]) or not isinstance(entry["written"], str)
                or entry["before_kind"] not in (None, REG_SZ, REG_EXPAND_SZ)
                or entry["written_kind"] not in (REG_SZ, REG_EXPAND_SZ)):
            return "is malformed"
        return None
    if kind == "task":
        if set(entry) != {"id", "kind", "status", "name", "command"}:
            return "is malformed"
        if entry["command"] != host_command(ctx):
            return "is not this checkout's host command"
        if not _same_path(data["ledger_home"], ctx.ledger_home):
            return (f"was registered for the ledger {data['ledger_home']!r}, not {ctx.ledger_home} "
                    "(set SELF_LEARN_HOME as it was)")
        try:
            name = ctx.tasks.name(ctx.ledger_home)
        except Exception as exc:  # noqa: BLE001 - a name that cannot be derived is a refusal
            return f"cannot be checked ({exc})"
        if entry["name"] != name:
            return f"names the task {entry['name']!r}, not this ledger's {name}"
        return None
    return "is of an unknown kind"


# ------------------------------------------------------- steps and actions


@dataclass
class Action:
    """One line of the run: what is (or, under ``--dry-run``, would be)
    done. ``apply`` is ``None`` when nothing changes; ``left`` marks
    something this installer will not change and names it. An ``apply``
    may return extra lines, and a count of things it left."""

    line: str
    apply: Callable[[], "Outcome | None"] | None = None
    left: bool = False


@dataclass
class Outcome:
    lines: list[str] = field(default_factory=list)
    left: int = 0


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
    change, re-reading what it changes first. A step that cannot proceed
    safely raises :class:`InstallError` from its planning, before anything
    changes."""

    key = ""
    title = ""

    def install(self, ctx: Context, manifest: Manifest, opts: Options) -> list[Action]:
        raise NotImplementedError

    def uninstall(self, ctx: Context, manifest: Manifest, opts: Options) -> list[Action]:
        raise NotImplementedError


def _uv_check(ctx: Context, project: Path, extra: list[str]) -> tuple[bool | None, str]:
    """Whether *project*'s environment matches its lock (uv's check mode,
    which changes nothing): ``True``, ``False``, or ``None`` when uv could
    not tell; the last line uv printed."""
    assert ctx.uv is not None
    argv = [ctx.uv, "sync", "--locked", "--check", "--project", str(project), *extra]
    try:
        result = ctx.run(argv, UV_CHECK_TIMEOUT_S, uv_environment())
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, str(exc)
    text = "\n".join(_text(s) for s in (result.stdout, result.stderr)).strip()
    last = text.splitlines()[-1] if text else ""
    if result.returncode == 0:
        return True, last
    if "outdated" in text.lower() or "would " in text.lower():
        return False, last
    return None, last


def _text(stream: object) -> str:
    if isinstance(stream, bytes):
        return stream.decode("utf-8", "replace")
    return stream if isinstance(stream, str) else ""


# --------------------------------------------------------- the UI project


def ui_sync_args(ctx: Context) -> list[str]:
    return ["sync", "--locked", "--project", str(ctx.ui_project)]


def _ui_sync(ctx: Context, manifest: Manifest) -> Outcome:
    assert ctx.uv is not None
    if _same_path(ctx.ui_project / ".venv", ctx.running_prefix):
        raise InstallError("the UI environment is the one running this installer; refusing to sync it")
    manifest.put({"id": "uv:ui", "kind": "command", "status": "pending", "args": ui_sync_args(ctx)})
    argv = [ctx.uv, *ui_sync_args(ctx)]
    try:
        result = ctx.run(argv, UV_SYNC_TIMEOUT_S, uv_environment())
    except subprocess.TimeoutExpired as exc:
        raise InstallError(f"uv sync for the UI project did not finish within {UV_SYNC_TIMEOUT_S:g} s") from exc
    except OSError as exc:
        raise InstallError(f"uv sync for the UI project could not start: {exc}") from exc
    outcome = Outcome([f"        {line}" for s in (result.stdout, result.stderr) for line in _text(s).splitlines()])
    if result.returncode != 0:
        for line in outcome.lines:
            ctx.out(line)
        raise InstallError(f"uv sync for the UI project failed (exit {result.returncode}); see its output "
                           "above; --repair runs it again")
    manifest.mark("uv:ui", "done")
    return outcome


class UiSync(Step):
    """``uv sync --locked`` for the UI project (``install.sh`` syncs the CLI;
    here the person syncs the CLI first, and the installer never touches
    the environment it runs from). The environment is uv's: never removed."""

    key = "uv"
    title = "UI environment (uv sync)"

    def install(self, ctx, manifest, opts):
        assert ctx.uv is not None
        record = manifest.get("uv:ui")
        line = f"sync  {subprocess.list2cmdline([ctx.uv, *ui_sync_args(ctx)])}"
        if opts.dry_run:
            return [Action(line, functools.partial(_ui_sync, ctx, manifest))]
        if opts.repair and (record is None or record["status"] == "done"):
            program = ctx.ui_scripts_dir / UI_PROGRAM
            current, _why = _uv_check(ctx, ctx.ui_project, [])
            if program.is_file() and current:
                return [Action("ok    the UI environment matches its lock")]
        return [Action(line, functools.partial(_ui_sync, ctx, manifest))]

    def uninstall(self, ctx, manifest, opts):
        if manifest.get("uv:ui") is None:
            return []
        return [Action("kept  the UI project's environment (uv's, inside the checkout)",
                       functools.partial(_drop_only, manifest, "uv:ui"))]


def _drop_only(manifest: Manifest, entry_id: str) -> None:
    manifest.drop(entry_id)


# ---------------------------------------------------- skill and commands


def _is_junction(path: Path) -> bool:
    """A junction on Windows (not a symbolic link); a symbolic link elsewhere."""
    if os.name == "nt":
        try:
            return path.lstat().st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
        except OSError:
            return False
    return path.is_symlink()


def _link_state(link: Path, target: Path) -> str:
    """``absent``; ``ours`` (a junction to *target*); ``other`` (anything
    else at the name: a folder, a file, another link or reparse point)."""
    from .primitives import fsops, links

    if fsops.is_link(link):
        try:
            if _is_junction(link) and links.is_managed(link) and _same_path(links.read_target(link), target):
                return "ours"
        except OSError:
            pass
        return "other"
    if link.exists():
        return "other"
    return "absent"


def _parent_problem(ctx: Context, link: Path) -> str | None:
    """Why the folder for *link* cannot hold it: it is itself a link (a
    redirected parent), or it would need folders above the Claude folder."""
    from .primitives import fsops

    parent = link.parent
    if fsops.is_link(parent):
        return f"{parent} is a link; a junction is never made through a redirected folder"
    if parent.exists() and not parent.is_dir():
        return f"{parent} is not a folder"
    if not ctx.claude_dir.parent.is_dir():
        return f"{ctx.claude_dir.parent} does not exist; this installer creates no folder above the Claude folder"
    return None


def _make_folders(ctx: Context, manifest: Manifest, folder: Path) -> None:
    """Create the Claude folder and *folder* (one of its children) when
    missing, each recorded first. They inherit the Claude folder's access;
    nothing above the Claude folder is created."""
    from .primitives import fsops

    for path in (ctx.claude_dir, folder):
        if path.exists():
            if fsops.is_link(path) and path != ctx.claude_dir:
                raise InstallError(f"{path} became a link; nothing was made through it")
            continue
        manifest.put({"id": f"folder:{_canon(path)}", "kind": "folder", "path": str(path)})
        path.mkdir()


def _staging_name(link: Path, entry_id: str) -> Path:
    return link.parent / f".self-learn-{entry_id}.staging-{os.getpid()}-{time.time_ns()}"


def _link_apply(ctx: Context, manifest: Manifest, entry_id: str, link: Path, target: Path) -> Outcome | None:
    problem = _parent_problem(ctx, link)
    if problem is not None:
        return Outcome([f"  left  {problem}"], 1)
    record = manifest.get(entry_id)
    lines = _clean_staging(record, target)
    state = _link_state(link, target)
    if state == "ours":
        if record is not None:  # this installer's own run made it
            manifest.put({**record, "status": "done", "staging": None})
            return Outcome(lines)
        return Outcome(lines + [f"  ok    {link} was made by someone else meanwhile: left alone"])
    if state == "other":
        return Outcome([f"  left  {link} appeared while the installer ran: left alone"], 1)
    _make_folders(ctx, manifest, link.parent)
    staging = _staging_name(link, entry_id)
    manifest.put({"id": entry_id, "kind": "junction", "status": "pending", "path": str(link),
                  "target": str(target), "staging": str(staging)})
    try:
        _place_link(link, target, staging)
    except FileExistsError:
        return Outcome([f"  left  {link} appeared while the installer ran: left alone"], 1)
    if _link_state(link, target) != "ours":
        raise InstallError(f"{link} does not read back as a junction to {target} after it was made")
    manifest.put({"id": entry_id, "kind": "junction", "status": "done", "path": str(link),
                  "target": str(target), "staging": None})
    return Outcome(lines) if lines else None


def _clean_staging(entry: dict | None, target: Path) -> list[str]:
    """Remove the staging entry an interrupted run left: this installer's
    junction to *target* there, or the empty folder a cut-short junction
    creation leaves. Anything else at that name is left."""
    if entry is None or not entry.get("staging"):
        return []
    path = Path(entry["staging"])
    if _link_state(path, target) == "ours":
        _drop_link(path)
        return [f"  unlink {path} (an interrupted run's staging entry)"]
    from .primitives import fsops

    if not fsops.is_link(path) and path.is_dir() and not any(path.iterdir()):
        if _rmdir_if_empty(path) == "removed":
            return [f"  rmdir {path} (an interrupted run's staging entry)"]
    return []


def _link_remove(ctx: Context, manifest: Manifest, entry_id: str, link: Path, target: Path) -> Outcome | None:
    lines = _clean_staging(manifest.get(entry_id), target)
    # Verified on the path itself immediately before removing it: a junction
    # whose target is this checkout's folder. Only the link entry is removed.
    state = _link_state(link, target)
    if state == "absent":
        manifest.drop(entry_id)
        return Outcome(lines + [f"  gone  {link} (already removed)"])
    if state != "ours":
        return Outcome(lines + [f"  left  {link} is no longer this installer's junction to {target}: left alone"], 1)
    _drop_link(link)
    manifest.drop(entry_id)
    return Outcome(lines) if lines else None


class Link(Step):
    """A directory junction from the Claude folder into the checkout: the
    Linux ``ln -sfn`` (``install.sh`` ``link()``). An entry this installer
    did not make is never replaced, only reported."""

    def __init__(self, key: str, title: str) -> None:
        self.key = key
        self.title = title

    def install(self, ctx, manifest, opts):
        link, target = link_paths(ctx)[self.key]
        record = manifest.get(self.key)
        problem = _parent_problem(ctx, link)
        if problem is not None:
            return [Action(f"left  {problem}", left=True)]
        state = _link_state(link, target)
        if state == "absent":
            verb = "redo " if record is not None else "link "
            return [Action(f"{verb} {link} -> {target}",
                           functools.partial(_link_apply, ctx, manifest, self.key, link, target))]
        if state == "ours":
            if record is not None:
                if record["status"] == "pending":
                    return [Action(f"done  {link} -> {target} (an interrupted run made it)",
                                   functools.partial(_link_apply, ctx, manifest, self.key, link, target))]
                return [Action(f"ok    {link} -> {target}")]
            return [Action(f"ok    {link} -> {target} (made by someone else: left alone, and "
                           "--uninstall will leave it too)")]
        return [Action(f"left  {link} is a folder, a file or a link this installer did not make: left "
                       f"alone (move it away and run the installer again to link {target})", left=True)]

    def uninstall(self, ctx, manifest, opts):
        record = manifest.get(self.key)
        if record is None:
            return []
        link, target = link_paths(ctx)[self.key]
        return [Action(f"unlink {link} (if it is still this installer's junction)",
                       functools.partial(_link_remove, ctx, manifest, self.key, link, target))]


# ----------------------------------------------------- the observer hooks


class _Duplicate(ValueError):
    pass


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict:
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        dup = next(k for k in keys if keys.count(k) > 1)
        raise _Duplicate(f"the key {dup!r} appears twice in one object")
    return dict(pairs)


def _reject_constant(name: str) -> object:
    raise ValueError(f"{name} is not JSON")


def _depth(text: str) -> int:
    """The deepest nesting of objects and arrays, outside strings."""
    depth = deepest = 0
    in_string = escape = False
    for ch in text:
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "[{":
            depth += 1
            deepest = max(deepest, depth)
        elif ch in "]}":
            depth -= 1
    return deepest


def settings_fidelity(raw: bytes, bom: bool, crlf: bool) -> tuple[str | None, bool]:
    """Whether settings.json survives the shared parser and renderer
    (``hook_activation``'s) without loss: ``(problem, layout_changes)``.
    A problem is a duplicate key, a number the renderer would change, a
    non-JSON constant, or a file over :data:`MAX_SETTINGS_BYTES` or deeper
    than :data:`MAX_SETTINGS_DEPTH`. ``layout_changes`` says the rewrite
    will change indentation, escaping or line endings."""
    from . import hook_activation as ha

    if len(raw) > MAX_SETTINGS_BYTES:
        return f"it is larger than {MAX_SETTINGS_BYTES} bytes", False
    try:
        text = (raw[3:] if bom else raw).decode("utf-8")
    except UnicodeDecodeError:
        return "it is not UTF-8", False
    if _depth(text) > MAX_SETTINGS_DEPTH:
        return f"it nests deeper than {MAX_SETTINGS_DEPTH} levels", False
    try:
        exact = json.loads(text, object_pairs_hook=_no_duplicates, parse_float=Decimal,
                           parse_constant=_reject_constant)
        rendered = ha._render_settings(json.loads(text), bom, crlf)  # noqa: SLF001 - the shared renderer
        back_text = (rendered[3:] if bom else rendered).decode("utf-8")
        back = json.loads(back_text, object_pairs_hook=_no_duplicates, parse_float=Decimal,
                          parse_constant=_reject_constant)
    except _Duplicate as exc:
        return str(exc), False
    except (ValueError, RecursionError) as exc:
        return f"a value would not be written back as it is ({exc})", False
    if back != exact:
        return "a number would change when the file is written back", False
    return None, rendered != raw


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


def _mentions(data: dict, arg: str) -> list[tuple[str, dict, dict]]:
    found = []
    for event, items in (data.get("hooks") or {}).items():
        for item in items:
            for handler in item.get("hooks") or []:
                if _observer_of(handler) == arg:
                    found.append((str(event), item, handler))
    return found


def _read_settings(settings_path: Path) -> tuple[bytes | None, dict, bool, bool]:
    """Read once: ``(bytes or None, data, bom, crlf)``; any reason it cannot
    be changed safely raises :class:`InstallError`."""
    from . import hook_activation as ha

    start, data, problem, bom, crlf = ha._read_settings_style(settings_path)  # noqa: SLF001
    if problem is not None:
        raise InstallError(f"{problem}; nothing was changed (fix settings.json, then run the installer again)")
    return start, data, bom, crlf


def _by_hand(ctx: Context) -> str:
    entries = {"hooks": {event: [{"matcher": matcher, "hooks": [handler]}]
                         for event, matcher, handler in expected_observers(ctx).values()}}
    return json.dumps(entries, indent=2)


def _check_fidelity(ctx: Context, start: bytes | None, bom: bool, crlf: bool) -> bool:
    """Raise when *start* cannot be rewritten without loss; whether the
    rewrite changes the file's layout."""
    if start is None:
        return False
    problem, layout = settings_fidelity(start, bom, crlf)
    if problem is not None:
        raise InstallError(
            f"{ctx.settings_path} cannot be rewritten without changing it: {problem}; nothing was changed. "
            "Add these two entries to it by hand, then run the installer again:\n" + _by_hand(ctx))
    return layout


@dataclass
class _HookPlan:
    lines: list[tuple[str, bool]]  # (line, left)
    removals: list[tuple[str, dict]]
    additions: list[tuple[str, str, str, dict]]
    adopt: list[str]  # entry ids whose exact handler is already there and recorded


def _plan_hooks(ctx: Context, manifest: Manifest, data: dict, opts: Options) -> _HookPlan:
    plan = _HookPlan([], [], [], [])
    for entry_id, (event, matcher, want) in expected_observers(ctx).items():
        arg = want["args"][0]
        record = manifest.get(entry_id)
        mentions = _mentions(data, arg)
        exact = [m for m in mentions if m[0] == event and m[1].get("matcher") == matcher and m[2] == want]
        others = [m for m in mentions if not any(m[2] is e[2] for e in exact)]
        if exact:
            if record is not None:
                plan.lines.append((f"ok    {event} {arg} -> {ctx.hook_program}", False))
                if record["status"] == "pending":
                    plan.adopt.append(entry_id)
            else:
                plan.lines.append((f"ok    {event} {arg} -> {ctx.hook_program} (written by someone else: "
                                   "left alone, and --uninstall will leave it too)", False))
            if len(exact) > 1:
                plan.lines.append((f"left  {len(exact) - 1} more identical {arg} entry(ies): left alone", True))
            for m in others:
                plan.lines.append((f"left  another {arg} entry under {m[0]} ({m[2].get('command')}): left alone", True))
            continue
        if others:
            plan.lines.append((
                f"left  a {arg} hook this installer did not write is registered under {others[0][0]} "
                f"({others[0][2].get('command')}): not adding a second one (remove it from settings.json "
                f"and run the installer again to register {ctx.hook_program} {arg})", True))
            continue
        plan.lines.append((f"{'redo ' if record is not None else 'add  '} {event} {arg} -> {ctx.hook_program}", False))
        plan.additions.append((entry_id, event, matcher, want))
    return plan


def _merged(data: dict, additions: list[tuple[str, str, str, dict]]) -> dict:
    merged = data
    for _entry_id, event, matcher, handler in additions:
        hooks_cfg = dict(merged.get("hooks") or {})
        hooks_cfg[event] = list(hooks_cfg.get(event) or []) + [{"matcher": matcher, "hooks": [handler]}]
        merged = dict(merged)
        merged["hooks"] = hooks_cfg
    return merged


def _backup_path(ctx: Context) -> Path:
    return ctx.claude_dir / f"settings.json.self-learn-bak.{time.time_ns()}"


def _replace_settings(ctx: Context, path: Path, fresh: bytes | None, new: bytes | None,
                      backup: Path | None) -> None:
    """Back up *fresh* (the bytes being replaced) and put *new* in place (or
    remove the file when *new* is ``None``), each keeping the original's
    access; if the replace fails, undo only what this call landed."""
    if backup is not None and fresh is not None:
        _write_file_like(backup, fresh, path, replace=False)
    try:
        if new is None:
            _unlink_owned(path)
        else:
            _write_file_like(path, new, path if fresh is not None else None, replace=True)
    except BaseException as exc:
        try:
            landed = path.read_bytes() if path.exists() else None
        except OSError:
            landed = b"?"
        if landed == fresh and backup is not None:
            _unlink_owned(backup)  # nothing changed: the backup is not needed
        else:
            exc.add_note(f"{path} may hold the installer's change; the backup {backup} is kept")
        raise


def _current_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _prune_backups(manifest: Manifest) -> list[str]:
    """Keep the baseline and the newest :data:`KEEP_ROLLBACK_BACKUPS`
    rollback copies; remove older ones whose bytes are still what was
    written."""
    lines = []
    rollback = sorted(manifest.ids("backup:"), key=lambda e: int(e["path"].rsplit(".", 1)[-1]))
    rollback = [e for e in rollback if e["role"] == "rollback"]
    current = manifest.get("settings")
    keep = {current["backup"]} if current is not None and current["backup"] else set()
    for entry in rollback[:-KEEP_ROLLBACK_BACKUPS] if len(rollback) > KEEP_ROLLBACK_BACKUPS else []:
        if entry["path"] in keep:
            continue
        path = Path(entry["path"])
        held = _current_bytes(path)
        if held is not None and _sha256(held) != entry["sha256"]:
            continue
        _unlink_owned(path)
        manifest.drop(entry["id"])
        lines.append(f"  prune {path}")
    return lines


def _settings_apply(ctx: Context, manifest: Manifest, opts: Options) -> Outcome:
    """Read settings.json again, decide again, compare once more just
    before the replace, and start over when it changed in between."""
    outcome = Outcome()
    for _attempt in range(WRITE_ATTEMPTS):
        fresh, data, bom, crlf = _read_settings(ctx.settings_path)
        layout = _check_fidelity(ctx, fresh, bom, crlf)
        plan = _plan_hooks(ctx, manifest, data, opts)
        for entry_id in plan.adopt:
            manifest.mark(entry_id, "done")
        if not plan.additions:
            return outcome
        from . import hook_activation as ha

        new = ha._render_settings(_merged(data, plan.additions), bom, crlf)  # noqa: SLF001
        if layout:
            outcome.lines.append(f"  note  {ctx.settings_path} is rewritten in the shared layout "
                                 "(two-space indentation, ASCII escapes, one final newline)")
        _make_folders(ctx, manifest, ctx.claude_dir)
        backup = _backup_path(ctx) if fresh is not None else None
        prior = manifest.get("settings")
        baseline_absent = prior["baseline_absent"] if prior is not None else fresh is None
        role = "baseline" if prior is None else "rollback"
        if backup is not None and fresh is not None:
            manifest.put({"id": f"backup:{backup.name}", "kind": "file", "path": str(backup),
                          "sha256": _sha256(fresh), "role": role})
        manifest.put({"id": "settings", "kind": "file-edit", "status": "pending", "path": str(ctx.settings_path),
                      "baseline_absent": baseline_absent,
                      "before_sha256": _sha256(fresh) if fresh is not None else None,
                      "sha256": _sha256(new), "backup": str(backup) if backup is not None else None})
        for entry_id, event, matcher, handler in plan.additions:
            manifest.put({"id": entry_id, "kind": "settings-hook", "status": "pending",
                          "path": str(ctx.settings_path), "event": event, "matcher": matcher,
                          "handler": handler, "sha256": _handler_sha(handler)})
        ctx.checkpoint("settings-before-compare")
        if _current_bytes(ctx.settings_path) != fresh:
            outcome.lines.append(f"  again {ctx.settings_path} changed while the installer worked: reading it again")
            if backup is not None:
                manifest.drop(f"backup:{backup.name}")
            continue
        _replace_settings(ctx, ctx.settings_path, fresh, new, backup)
        if _current_bytes(ctx.settings_path) != new:
            raise InstallError(f"{ctx.settings_path} does not read back as written")
        manifest.mark("settings", "done")
        for entry_id, *_rest in plan.additions:
            manifest.mark(entry_id, "done")
        outcome.lines.extend(_prune_backups(manifest))
        return outcome
    raise InstallError(f"{ctx.settings_path} kept changing while the installer worked ({WRITE_ATTEMPTS} "
                       "attempts); nothing more was changed in it; run the installer again")


def _owned_removal(data: dict, record: dict) -> tuple[list[tuple[str, dict, dict]], list[str]]:
    """Exactly one occurrence of this record's handler to remove from the
    current data, and lines for anything left: an identical extra copy, a
    changed wrapper, or a changed handler."""
    arg = record["handler"]["args"][0]
    found = _mentions(data, arg)
    exact = [m for m in found if m[0] == record["event"] and m[2] == record["handler"]]
    plain = [m for m in exact if m[1].get("matcher") == record["matcher"] and set(m[1]) <= {"matcher", "hooks"}]
    lines = []
    if plain:
        take = plain[:1]
        if len(exact) > 1:
            lines.append(f"  left  {len(exact) - 1} more identical {arg} entry(ies) (not written by this installer)")
        return take, lines
    if exact:
        lines.append(f"  left  the {arg} entry's surrounding item was changed since the install: left alone")
    elif found:
        lines.append(f"  left  the {arg} entry was changed since the install (now {found[0][2]}): left alone")
    return [], lines


def _remove_one(data: dict, event: str, item: dict, handler: dict) -> dict:
    """*data* without that one handler object; the item goes only when it
    empties, the event only when it empties."""
    hooks_cfg = dict(data.get("hooks") or {})
    new_items = []
    for existing in hooks_cfg.get(event) or []:
        if existing is item:
            survivors = [h for h in existing["hooks"] if h is not handler]
            if survivors:
                new_items.append({**existing, "hooks": survivors})
            continue
        new_items.append(existing)
    if new_items:
        hooks_cfg[event] = new_items
    else:
        hooks_cfg.pop(event, None)
    merged = dict(data)
    if hooks_cfg:
        merged["hooks"] = hooks_cfg
    else:
        merged.pop("hooks", None)
    return merged


def _without_owned(data: dict, records: list[dict]) -> bool:
    """Whether no owned handler is in *data*."""
    return not any(m[2] == r["handler"] for r in records for m in _mentions(data, r["handler"]["args"][0]))


def _settings_uninstall(ctx: Context, manifest: Manifest) -> Outcome:
    from . import hook_activation as ha

    outcome = Outcome()
    for _attempt in range(WRITE_ATTEMPTS):
        records = [r for r in (manifest.get(o[0]) for o in OBSERVERS) if r is not None]
        settings = manifest.get("settings")
        fresh, data, bom, crlf = _read_settings(ctx.settings_path)
        if not records:
            break
        # The recorded bytes go back only when the file is exactly what this
        # installer last wrote AND those bytes hold none of its entries.
        restore: bytes | None | str = "surgical"
        if settings is not None and fresh is not None and _sha256(fresh) == settings["sha256"]:
            if settings["before_sha256"] is None:
                restore = None if settings["baseline_absent"] else "surgical"
            elif settings["backup"]:
                held = _current_bytes(Path(settings["backup"]))
                if held is not None and _sha256(held) == settings["before_sha256"]:
                    try:
                        _b, before_data, _p, _bm, _cr = ha._read_settings_style(Path(settings["backup"]))  # noqa: SLF001
                    except Exception:  # noqa: BLE001
                        before_data = None
                    if before_data is not None and _without_owned(before_data, records):
                        restore = held
        dropped: list[str] = []
        if restore == "surgical":
            if fresh is None:
                for record in records:
                    outcome.lines.append(f"  gone  the {record['handler']['args'][0]} entry (settings.json is gone)")
                    dropped.append(record["id"])
                new: bytes | None | str = "keep"
            else:
                problem, _layout = settings_fidelity(fresh, bom, crlf)
                if problem is not None:
                    outcome.lines.append(
                        f"  left  {ctx.settings_path} cannot be rewritten without changing it ({problem}); "
                        "remove these entries from it by hand:\n" + _by_hand(ctx))
                    outcome.left += 1
                    return outcome
                merged = data
                for record in records:
                    take, lines = _owned_removal(merged, record)
                    outcome.lines.extend(lines)
                    if take:
                        event, item, handler = take[0]
                        merged = _remove_one(merged, event, item, handler)
                        outcome.lines.append(f"  drop  {record['event']} {record['handler']['args'][0]} entry")
                        dropped.append(record["id"])
                    elif not lines:
                        outcome.lines.append(f"  gone  the {record['handler']['args'][0]} entry (already removed)")
                        dropped.append(record["id"])
                    else:
                        outcome.left += 1
                if merged == data:
                    new = "keep"
                elif merged == {} and settings is not None and settings["baseline_absent"]:
                    new = None  # it was created by the installer and holds nothing else
                else:
                    new = ha._render_settings(merged, bom, crlf)  # noqa: SLF001
        else:
            new = restore
            dropped = [r["id"] for r in records]
            what = "removed (this installer created it)" if restore is None else \
                "put back as it was before the install (unchanged since)"
            outcome.lines.append(f"  write {ctx.settings_path}: {what}")
        if new != "keep":
            ctx.checkpoint("settings-before-compare")
            if _current_bytes(ctx.settings_path) != fresh:
                outcome.lines.append(f"  again {ctx.settings_path} changed while the installer worked: reading it again")
                outcome.lines = [line for line in outcome.lines if "again" in line]
                outcome.left = 0
                continue
            assert not isinstance(new, str)
            _replace_settings(ctx, ctx.settings_path, fresh, new, None)
        for entry_id in dropped:
            manifest.drop(entry_id)
        break
    else:
        raise InstallError(f"{ctx.settings_path} kept changing while the installer worked ({WRITE_ATTEMPTS} "
                           "attempts); nothing more was changed in it; run --uninstall again")
    if not any(manifest.get(o[0]) for o in OBSERVERS):
        manifest.drop("settings")
        for entry in manifest.ids("backup:"):
            path = Path(entry["path"])
            held = _current_bytes(path)
            if held is None:
                manifest.drop(entry["id"])
            elif _sha256(held) == entry["sha256"]:
                _unlink_owned(path)
                manifest.drop(entry["id"])
                outcome.lines.append(f"  remove {path} (this installer's backup)")
            else:
                outcome.lines.append(f"  left  {path} was changed since the install: left alone")
                outcome.left += 1
    else:
        outcome.lines.append("  kept  the settings backups, while an observer entry is left")
    return outcome


class ObserverHooks(Step):
    """The SessionStart and PostToolUse/Read observers in ``settings.json``
    (``install.sh`` only links the Bash hooks and leaves the registration to
    a person; on Windows the installer registers the exec-form entries)."""

    key = "hooks"
    title = "observer hooks (settings.json)"

    def install(self, ctx, manifest, opts):
        start, data, bom, crlf = _read_settings(ctx.settings_path)
        layout = _check_fidelity(ctx, start, bom, crlf)
        plan = _plan_hooks(ctx, manifest, data, opts)
        actions = [Action(line, left=left) for line, left in plan.lines]
        if plan.additions or plan.adopt:
            what = "a backup beside it first" if start is not None else "a new file"
            note = "; its layout is normalised (two-space indentation, ASCII escapes)" if layout else ""
            actions.append(Action(f"write {ctx.settings_path} ({what}; read again just before writing){note}",
                                  functools.partial(_settings_apply, ctx, manifest, opts)))
        return actions

    def uninstall(self, ctx, manifest, opts):
        if not any(manifest.get(o[0]) for o in OBSERVERS) and manifest.get("settings") is None \
                and not manifest.ids("backup:"):
            return []
        try:
            _read_settings(ctx.settings_path)
        except InstallError as exc:
            return [Action(f"left  {exc} -- the observer entries stay", left=True)]
        return [Action(f"write {ctx.settings_path}: remove this installer's two entries (read again just "
                       "before writing)", functools.partial(_settings_uninstall, ctx, manifest))]


# --------------------------------------------------------- the user PATH


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _folder_problem(folder: Path) -> str | None:
    text = str(folder)
    if ";" in text or "%" in text or text != text.strip() or '"' in text:
        return (f"{folder} cannot be one PATH entry (it holds ';', '%', '\"' or edge spaces); "
                "move the checkout, or add the folder to PATH by hand")
    return None


def _read_path(ctx: Context) -> tuple[str | None, int | None]:
    value, kind = ctx.user_env.read()
    if value is None and kind is None:
        return None, None
    if not isinstance(value, str) or kind not in (REG_SZ, REG_EXPAND_SZ):
        raise InstallError(f"the user PATH is not a string value (registry type {kind}); it was left untouched")
    return value, kind


def _on_path(value: str | None, kind: int | None, folder: Path) -> bool:
    for segment in (value or "").split(";"):
        segment = segment.strip().strip('"')
        if not segment:
            continue
        if kind == REG_EXPAND_SZ:
            segment = os.path.expandvars(segment)
        if _same_path(segment, folder):
            return True
    return False


def _with(value: str | None, folder: Path) -> str:
    """*value* with *folder* appended, every byte of *value* kept."""
    if not value:
        return str(folder)
    return f"{value}{'' if value.endswith(';') else ';'}{folder}"


def _check_length(ctx: Context, value: str, kind: int) -> None:
    measured = _utf16_len(os.path.expandvars(value) if kind == REG_EXPAND_SZ else value)
    combined = ctx.user_env.machine_length() + 1 + measured + 1
    if combined > MAX_ENV_VALUE:
        raise InstallError(f"adding the folder would make PATH {combined} characters, over Windows' "
                           f"{MAX_ENV_VALUE}; the user PATH was left untouched")


def _path_apply(ctx: Context, manifest: Manifest) -> Outcome | None:
    folder = ctx.scripts_dir
    problem = _folder_problem(folder)
    if problem is not None:
        raise InstallError(problem)
    outcome = Outcome()
    for _attempt in range(WRITE_ATTEMPTS):
        value, kind = _read_path(ctx)
        if _on_path(value, kind, folder):
            record = manifest.get("path")
            if record is not None:
                manifest.mark("path", "done")
            return outcome
        new_kind = kind if kind is not None else REG_EXPAND_SZ
        new = _with(value, folder)
        _check_length(ctx, new, new_kind)
        manifest.put({"id": "path", "kind": "user-env", "status": "pending", "folder": str(folder),
                      "before": value, "before_kind": kind, "written": new, "written_kind": new_kind})
        ctx.checkpoint("path-before-compare")
        if _read_path(ctx) != (value, kind):
            outcome.lines.append("  again the user PATH changed while the installer worked: reading it again")
            continue
        ctx.user_env.store(new, new_kind)
        if _read_path(ctx) != (new, new_kind):
            raise InstallError("the user PATH does not read back as written")
        manifest.mark("path", "done")
        problem = ctx.user_env.announce()
        if problem:
            outcome.lines.append(f"  note  {problem}")
        outcome.lines.append("  note  open a new terminal to use the self-learn commands")
        return outcome
    raise InstallError(f"the user PATH kept changing while the installer worked ({WRITE_ATTEMPTS} attempts); "
                       "it was left as it is")


def _path_uninstall(ctx: Context, manifest: Manifest) -> Outcome:
    outcome = Outcome()
    for _attempt in range(WRITE_ATTEMPTS):
        record = manifest.get("path")
        if record is None:
            return outcome
        value, kind = _read_path(ctx)
        folder = record["folder"]
        if (value, kind) == (record["written"], record["written_kind"]):
            target: tuple[str, int] | None = (
                None if record["before"] is None else (record["before"], record["before_kind"] or REG_EXPAND_SZ))
            line = "  path  the user PATH is as this installer left it: " + (
                "removed (it did not exist before)" if target is None else "put back as it was before the install")
        elif (value, kind) == (record["before"], record["before_kind"]):
            manifest.drop("path")
            outcome.lines.append("  gone  the user PATH is already as it was before the install")
            return outcome
        else:
            segments = (value or "").split(";")
            mine = [i for i, s in enumerate(segments) if s == folder]
            if not mine:
                manifest.drop("path")
                outcome.lines.append(f"  gone  {folder} is no longer on the user PATH")
                return outcome
            if len(mine) > 1:
                outcome.lines.append(f"  left  {folder} is on the user PATH {len(mine)} times: left alone "
                                     "(remove the copies you do not want by hand)")
                outcome.left += 1
                return outcome
            kept = segments[:mine[0]] + segments[mine[0] + 1:]
            assert kind is not None
            target = (";".join(kept), kind)
            line = f"  path  removed {folder} from the user PATH (everything else as you left it)"
        ctx.checkpoint("path-before-compare")
        if _read_path(ctx) != (value, kind):
            outcome.lines.append("  again the user PATH changed while the installer worked: reading it again")
            continue
        if target is None:
            ctx.user_env.delete()
        else:
            ctx.user_env.store(*target)
        outcome.lines.append(line)
        problem = ctx.user_env.announce()
        if problem:
            outcome.lines.append(f"  note  {problem}")
        manifest.drop("path")
        return outcome
    raise InstallError(f"the user PATH kept changing while the installer worked ({WRITE_ATTEMPTS} attempts); "
                       "it was left as it is")


def _other_cli(ctx: Context, value: str | None, kind: int | None) -> list[str]:
    """Folders other than this checkout's Scripts folder that hold a
    ``self-learn.exe``, on the user PATH or on this process's PATH: the
    observer hooks run the first ``self-learn.exe`` PATH gives them, which
    may then be another checkout's or another install's."""
    found: list[str] = []
    segments = [(s, kind) for s in (value or "").split(";")]
    segments += [(s, REG_EXPAND_SZ) for s in os.environ.get("PATH", "").split(os.pathsep)]
    for segment, segment_kind in segments:
        segment = segment.strip().strip('"')
        if not segment:
            continue
        if segment_kind == REG_EXPAND_SZ:
            segment = os.path.expandvars(segment)
        if not _absolute_entry(segment) or _same_path(segment, ctx.scripts_dir):
            continue
        if os.path.isfile(os.path.join(segment, f"{CLI_PROGRAM}")) and not any(_same_path(segment, f) for f in found):
            found.append(segment)
    return found


def _other_cli_notes(ctx: Context, value: str | None, kind: int | None) -> list[Action]:
    return [Action(f"note  {folder} also holds {CLI_PROGRAM}; the observer hooks run the first one on PATH, "
                   f"which may be that one: take {folder} off PATH if it is not this checkout's")
            for folder in _other_cli(ctx, value, kind)]


class UserPath(Step):
    """The ``self-learn`` commands on PATH. They stay in the CLI
    environment's ``Scripts`` folder; ``install.sh`` links them into
    ``~/.local/bin``. Here the user PATH is edited only with
    ``--add-to-path`` (the previous value recorded); otherwise the installer
    says to re-run with it."""

    key = "path"
    title = "self-learn commands on PATH"

    def install(self, ctx, manifest, opts):
        folder = ctx.scripts_dir
        record = manifest.get("path")
        wanted = opts.add_to_path or manifest.data["plan"]["add_to_path"]
        value, kind = _read_path(ctx)
        others = _other_cli_notes(ctx, value, kind)
        if _on_path(value, kind, folder):
            if record is not None and record["status"] == "pending":
                return [Action(f"done  {folder} is on the user PATH (an interrupted run added it)",
                               functools.partial(_path_apply, ctx, manifest)), *others]
            whose = "" if record is not None else " (already there)"
            return [Action(f"ok    {folder} is on the user PATH{whose}"), *others]
        if not wanted:
            return [Action(
                f"note  {folder} holds self-learn.exe and is not on your user PATH; the observer hooks and "
                "the skill need it there: run the installer again with --add-to-path, then open a new "
                "terminal"), *others]
        problem = _folder_problem(folder)
        if problem is not None:
            raise InstallError(problem)
        _check_length(ctx, _with(value, folder), kind if kind is not None else REG_EXPAND_SZ)
        verb = "redo " if record is not None else "add  "
        return [Action(f"{verb} {folder} to the end of the user PATH (the previous value is recorded; "
                       "read again just before writing)", functools.partial(_path_apply, ctx, manifest)),
                *others]

    def uninstall(self, ctx, manifest, opts):
        if manifest.get("path") is None:
            return []
        try:
            _read_path(ctx)
        except InstallError as exc:
            return [Action(f"left  {exc}", left=True)]
        return [Action("path  undo this installer's change to the user PATH (read again just before writing)",
                       functools.partial(_path_uninstall, ctx, manifest))]


# ---------------------------------------------------------- the host task


def _host_allowed() -> bool:
    from .primitives import capabilities

    return all(capabilities.AVAILABLE[cap] for cap in capabilities.REQUIRES[HOST_FORM])


_HOST_OFF = "the background host (self-learn serve) is not available on Windows yet"


def _ours(ctx: Context, name: str, command: list[str], live: tuple[str, str] | None) -> bool:
    if live is None:
        return False
    program, arguments = ctx.tasks.expected(name, command, ctx.ledger_home)
    return _same_path(live[0], program) and live[1] == arguments


def _host_register(ctx: Context, manifest: Manifest, name: str, start: bool) -> Outcome | None:
    if not _host_allowed():
        raise InstallError(f"--register-host: {_HOST_OFF}; no task was registered")
    command = host_command(ctx)
    program = Path(command[0])
    if not program.is_file():
        raise InstallError(f"{program} is missing (run {SYNC_COMMAND}); no task was registered")
    if ctx.tasks.definition(name) is not None:
        return Outcome([f"  left  {name} appeared while the installer ran: left alone"], 1)
    manifest.put({"id": "host", "kind": "task", "status": "pending", "name": name, "command": command})
    ctx.tasks.register(name, command, ctx.ledger_home)
    if not _ours(ctx, name, command, ctx.tasks.definition(name)):
        raise InstallError(f"{name} does not read back as the task this installer registered")
    manifest.mark("host", "done")
    if start:
        ctx.tasks.start(name)
    return None


def _host_start(ctx: Context, name: str) -> None:
    if not _host_allowed():
        raise InstallError(f"--start: {_HOST_OFF}")
    ctx.tasks.start(name)


def _host_unregister(ctx: Context, manifest: Manifest, name: str) -> Outcome | None:
    if not _host_allowed():
        return Outcome([f"  left  {name}: {_HOST_OFF}, so the installer does not touch the task"], 1)
    live = ctx.tasks.definition(name)
    if live is None:
        manifest.drop("host")
        return Outcome([f"  gone  {name} (already removed)"])
    if not _ours(ctx, name, host_command(ctx), live):
        return Outcome([f"  left  {name} was changed since the install (it now runs {live[0]}): left alone"], 1)
    ctx.tasks.unregister(name)
    manifest.drop("host")
    return None


class HostTask(Step):
    """Opt-in (``--register-host``): the background host's per-user logon
    task for this ledger. ``install.sh`` links the unit and never enables
    it; without the option nothing is scheduled here either. Every path that
    registers, starts or removes it checks the capability switches first."""

    key = "host"
    title = "background host task (opt-in)"

    def install(self, ctx, manifest, opts):
        record = manifest.get("host")
        wanted = opts.register_host or manifest.data["plan"]["register_host"]
        if not wanted and record is None:
            return [Action("skip  no task registered (opt-in: --register-host)")]
        if not _host_allowed():
            return [Action(f"left  {_HOST_OFF}; nothing was registered or changed", left=True)]
        name = ctx.tasks.name(ctx.ledger_home)
        command = host_command(ctx)
        live = ctx.tasks.definition(name)
        if live is None:
            then = " and start it" if opts.start else " (not started: --start starts it)"
            verb = "redo " if record is not None else "task "
            return [Action(f"{verb} register {name}: {subprocess.list2cmdline(command)}{then}",
                           functools.partial(_host_register, ctx, manifest, name, opts.start))]
        if record is None or not _ours(ctx, name, command, live):
            what = "was not registered by this installer" if record is None else "was changed since the install"
            return [Action(f"left  {name} {what}: left alone", left=True)]
        actions = []
        if record["status"] == "pending":
            actions.append(Action(f"done  {name} (an interrupted run registered it)",
                                  functools.partial(_mark_only, manifest, "host")))
        if opts.start:
            actions.append(Action(f"start {name}", functools.partial(_host_start, ctx, name)))
        return actions or [Action(f"ok    {name} is registered")]

    def uninstall(self, ctx, manifest, opts):
        record = manifest.get("host")
        if record is None:
            return []
        return [Action(f"task  unregister {record['name']} (if it is still this installer's; stops it if it runs)",
                       functools.partial(_host_unregister, ctx, manifest, record["name"]))]


def _mark_only(manifest: Manifest, entry_id: str) -> None:
    manifest.mark(entry_id, "done")


#: THE extension point: every step the installer runs, in order (an
#: uninstall runs them in reverse). A later lane adds its own Step here
#: (the UI's Start menu shortcut, the tray's logon task).
STEPS: list[Step] = [
    UiSync(),
    Link("skill", "skill (junction)"),
    Link("commands", "slash commands (junction)"),
    ObserverHooks(),
    UserPath(),
    HostTask(),
]


def _rmdir_if_empty(path: Path) -> str:
    """``removed`` (or already gone), ``kept`` (not empty), or ``failed``."""
    try:
        path.rmdir()
    except FileNotFoundError:
        return "removed"
    except OSError as exc:
        if exc.errno in (39, 66) or getattr(exc, "winerror", None) == 145:  # ENOTEMPTY / ERROR_DIR_NOT_EMPTY
            return "kept"
        if path.is_dir() and any(path.iterdir()):
            return "kept"
        return "failed"
    return "removed"


def _folder_remove(manifest: Manifest, entry_id: str, path: Path) -> Outcome | None:
    from .primitives import fsops

    if fsops.is_link(path):
        return Outcome([f"  left  {path} is now a link: left alone"], 1)
    result = _rmdir_if_empty(path)
    if result == "failed":
        return Outcome([f"  left  {path} could not be removed (it is empty; try again later)"], 1)
    manifest.drop(entry_id)
    return Outcome([f"  kept  {path} (not empty)"]) if result == "kept" else None


class Folders(Step):
    """The folders the junctions and ``settings.json`` needed, removed at
    uninstall when they are empty (``install.sh``'s ``mkdir -p``)."""

    key = "folders"
    title = "folders"

    def install(self, ctx, manifest, opts):
        return []

    def uninstall(self, ctx, manifest, opts):
        entries = sorted(manifest.ids("folder:"), key=lambda e: len(e["path"]), reverse=True)
        return [Action(f"rmdir {entry['path']} (if empty)",
                       functools.partial(_folder_remove, manifest, entry["id"], Path(entry["path"])))
                for entry in entries]


# ------------------------------------------------------------------ checks


def preflight(ctx: Context, opts: Options) -> list[str]:
    """Every reason not to start, one line each; empty when all is well.
    Nothing here changes anything."""
    problems = []
    if ctx.plugin is None:
        problems.append(f"not running from a self-learn source checkout; from the checkout's root run: "
                        f"{SYNC_COMMAND}, then {RUN_COMMAND}")
        return problems
    for need, is_dir in (("skills/self-learn", True), ("skills/self-learn/SKILL.md", False), ("commands", True),
                         ("cli/pyproject.toml", False), ("cli/uv.lock", False),
                         ("ui/pyproject.toml", False), ("ui/uv.lock", False)):
        path = ctx.plugin / need
        if not (path.is_dir() if is_dir else path.is_file()):
            problems.append(f"the checkout at {ctx.plugin} has no {need} {'folder' if is_dir else 'file'}; is it complete?")
    if not _same_path(ctx.running_prefix, ctx.cli_env):
        problems.append(f"the installer runs from {ctx.running_prefix}, not the checkout's own environment "
                        f"{ctx.cli_env}; run {SYNC_COMMAND}, then {RUN_COMMAND}")
    if ctx.python < MIN_PYTHON or not ctx.bits64:
        shown = ".".join(str(n) for n in ctx.python)
        problems.append(f"Python {shown} ({'64' if ctx.bits64 else '32'}-bit) is not supported: "
                        f"self-learn on Windows needs a 64-bit Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer")
    if ctx.uv is None:
        problems.append(ctx.uv_problem or "uv not found")
    if ctx.git is None:
        problems.append(ctx.git_problem or "Git for Windows not found")
    else:
        try:
            result = ctx.run([ctx.git, "--version"], GIT_TIMEOUT_S)
            version = _text(result.stdout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            problems.append(f"{ctx.git} --version did not answer ({exc})")
        else:
            if result.returncode != 0 or ".windows." not in version:
                problems.append(f"{ctx.git} is not Git for Windows (it says {version.strip()!r}); "
                                "install it from https://git-scm.com/")
    claude, why = ctx.find_claude()
    if claude is None:
        problems.append(f"Claude Code not found ({why}); install it: irm https://claude.ai/install.ps1 | iex")
    if not ctx.claude_dir.parent.is_dir():
        problems.append(f"{ctx.claude_dir.parent} does not exist; this installer creates no folder above the "
                        "Claude folder")
    for path in (ctx.claude_dir, ctx.plugin):
        why_not = ctx.check_volume(path)
        if why_not is not None:
            problems.append(f"a junction cannot be made there: {why_not}")
    if opts.register_host and not _host_allowed():
        problems.append(f"--register-host: {_HOST_OFF}, so no task would run; leave the option out for now")
    if not problems and not opts.dry_run and ctx.uv is not None:
        current, why_uv = _uv_check(ctx, ctx.cli_project, ["--extra", "desktop"])
        if current is False:
            problems.append(f"the CLI environment {ctx.cli_env} does not match uv.lock ({why_uv}); run "
                            f"{SYNC_COMMAND} first")
        elif current is None:
            problems.append(f"cannot verify the CLI environment against uv.lock with uv sync --check ({why_uv}); "
                            "update uv, or run --dry-run to see the plan")
    return problems


# ---------------------------------------------------------------- the run


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description=("Install self-learn from this Windows source checkout. First run "
                     f"`{SYNC_COMMAND}`, then `{RUN_COMMAND}`."),
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--repair", action="store_true",
                      help="finish what the manifest planned and re-do what is gone")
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
    if (args.uninstall or args.repair) and (args.add_to_path or args.register_host):
        parser.error("--uninstall and --repair take no step option (repair uses what was installed)")
    return Options(dry_run=args.dry_run, repair=args.repair, uninstall=args.uninstall,
                   register_host=args.register_host, start=args.start, add_to_path=args.add_to_path)


class _Lock:
    """The one installer at a time for this user: held for the whole run."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._holder: Any = None
        self._lease: Any = None

    def __enter__(self) -> "_Lock":
        from .primitives import locks

        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._holder = locks.open_lock(self.path, purpose="private")
        try:
            self._lease = locks.acquire(self._holder.fileno(), path=self.path, wait=0.0)
        except BlockingIOError as exc:
            self._holder.close()
            raise InstallError("another self-learn-install is running for this user; nothing was changed") from exc
        return self

    def __exit__(self, *exc_info: object) -> None:
        if self._lease is not None:
            self._lease.release()
        if self._holder is not None:
            self._holder.close()


def execute(argv: Sequence[str] | None, ctx: Context) -> int:
    """The installer against *ctx*, on any system (the tests' way in)."""
    opts = _options(argv)
    say = ctx.out
    if ctx.plugin is None and opts.uninstall:
        say(f"{PROG}: not running from a self-learn source checkout; nothing was changed")
        return EXIT_REFUSED
    if not opts.uninstall:
        problems = preflight(ctx, opts)
        if problems:
            for problem in problems:
                say(f"{PROG}: {problem}")
            say(f"{PROG}: nothing was changed")
            return EXIT_REFUSED
    try:
        if opts.dry_run:
            return _run(ctx, opts)
        with _Lock(ctx.lock_path):
            return _run(ctx, opts)
    except InstallError as exc:
        say(f"{PROG}: {exc}")
        return EXIT_REFUSED


def _run(ctx: Context, opts: Options) -> int:
    say = ctx.out
    manifest = Manifest.load(ctx)
    if opts.uninstall and not manifest.exists:
        say(f"{PROG}: nothing to uninstall for this checkout (no manifest at {manifest.path})")
        return EXIT_OK
    if opts.repair and not manifest.exists:
        say(f"{PROG}: nothing recorded to repair (no manifest at {manifest.path}); run it without --repair")
        return EXIT_REFUSED

    steps = [*reversed(STEPS), Folders()] if opts.uninstall else list(STEPS)
    try:
        plans = [(step, step.uninstall(ctx, manifest, opts) if opts.uninstall
                  else step.install(ctx, manifest, opts)) for step in steps]
    except OSError as exc:
        say(f"{PROG}: {exc}; nothing was changed")
        return EXIT_REFUSED

    if not opts.dry_run and not opts.uninstall and not opts.repair:
        plan = manifest.data["plan"]
        wanted = {"add_to_path": plan["add_to_path"] or opts.add_to_path,
                  "register_host": plan["register_host"] or opts.register_host}
        if wanted != plan or not manifest.exists:
            manifest.data["plan"] = wanted
            manifest.save()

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
                outcome = action.apply()
            except InstallError as exc:
                say(f"{PROG}: {exc}")
                say(f"{PROG}: stopped; what was done so far is recorded in {manifest.path} (--repair finishes it)")
                return EXIT_REFUSED
            except Exception as exc:  # noqa: BLE001 - one line, then stop
                notes = "; ".join(getattr(exc, "__notes__", []) or [])
                say(f"{PROG}: {step.title}: {type(exc).__name__}: {exc}{' (' + notes + ')' if notes else ''}")
                say(f"{PROG}: stopped; what was done so far is recorded in {manifest.path} (--repair finishes it)")
                return EXIT_REFUSED
            if outcome is not None:
                for line in outcome.lines:
                    say(line)
                left += outcome.left

    if opts.uninstall and not opts.dry_run:
        try:
            if manifest.entries:
                manifest.save()
                say(f"kept {manifest.path}: it still names what was left")
            else:
                for folder in manifest.remove():
                    say(f"  kept  {folder} (not empty)")
        except OSError as exc:
            say(f"{PROG}: the manifest {manifest.path} could not be updated ({exc}); run --uninstall again")
            return EXIT_REFUSED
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
