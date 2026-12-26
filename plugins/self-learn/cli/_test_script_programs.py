"""Let the tests' stand-in programs start on Windows.

Many tests put a Python script where a program is looked up: a `claude` that
speaks Claude Code's protocol, a `git` that fails one subcommand, a link to
the real `git` in an otherwise empty PATH folder. Unix starts such a file by
its first line; Windows starts only .exe files, so those tests failed there
before reaching what they check.

A test names its stand-in with `register()`. `install()` (Windows only,
called by conftest.py) rewrites a command that means a registered file to the
interpreter and the script, where a test process starts programs. Any other
command goes through unchanged, so a program the product must not find stays
unfound. The Windows contract tests (`test_windows_*`, `test_platform_*`) are
left alone: they check what the product itself can start.
"""

from __future__ import annotations

import functools
import os
import subprocess
import sys
from pathlib import Path

__all__ = ["install", "register", "runnable"]

_TESTS = Path(__file__).parent / "tests"
_registered: set[str] = set()


def _spelled(path) -> str:
    return os.path.normcase(os.path.abspath(path))


def register(path: Path) -> Path:
    """Say that *path* is a stand-in a test made. Returns *path*."""
    _registered.add(_spelled(path))
    return path


def _find(program: str, path: str, cwd) -> Path | None:
    """The registered stand-in *program* means. A bare name is searched on
    *path* as the product's launcher does it (`primitives/_procs_windows.py`):
    never in this process's working folder or the child's."""
    if os.path.dirname(program):
        found = Path(cwd or os.curdir, program)
        return found if _spelled(found) in _registered else None
    working = {os.path.normcase(os.path.realpath(folder)) for folder in (os.curdir, cwd or os.curdir)}
    name = program[:-4] if program.lower().endswith(".exe") else program
    for entry in path.split(os.pathsep):
        if not entry or os.path.normcase(os.path.realpath(entry)) in working:
            continue
        if (Path(entry) / f"{name}.exe").is_file():
            return None  # the one Windows starts by itself
        if _spelled(Path(entry) / name) in _registered:
            return Path(entry) / name
    return None


def runnable(argv, path: str, cwd=None) -> list | None:
    """*argv* as Windows can start it, or None when it needs no change.
    *path* is the PATH the program is looked up on, *cwd* the child's folder."""
    found = _find(os.fspath(argv[0]), path, cwd)
    if found is None or not found.is_file():
        return None
    target = found.resolve()
    if target.suffix.lower() == ".exe":
        return None if target.name == found.name else [str(target), *argv[1:]]
    with target.open("rb") as fh:
        first = fh.readline(200)
    if not first.startswith(b"#!") or b"python" not in first:
        return None
    # The interpreter itself: a venv's python.exe starts it as a second process.
    return [getattr(sys, "_base_executable", None) or sys.executable, str(found), *argv[1:]]


def _wanted() -> bool:
    # "tests/test_x.py::test_y[C:/a] (call)": the module comes before "::".
    module = os.environ.get("PYTEST_CURRENT_TEST", "").partition("::")[0]
    return not module.replace("\\", "/").rpartition("/")[2].startswith(("test_windows_", "test_platform_"))


def _register_shared() -> None:
    """The stand-ins several test files share. `support.py` is byte-pinned
    (tests/test_armor.py), so its `git` is registered from here."""
    register(_TESTS / "fixtures" / "fake_claude.py")
    if str(_TESTS) not in sys.path:
        sys.path.insert(0, str(_TESTS))
    import support

    make_shim = support.failing_git_shim

    @functools.wraps(make_shim)
    def failing_git_shim(tmp_path, monkeypatch, *, sub="commit"):
        flag = make_shim(tmp_path, monkeypatch, sub=sub)
        register(tmp_path / f"git-shim-{sub}" / "git")
        return flag

    support.failing_git_shim = failing_git_shim


def install() -> None:
    """Rewrite commands at the two places a Windows test process starts one:
    `subprocess.Popen` and the product's own launcher."""
    from self_learn.primitives import _procs_windows

    _register_shared()
    popen_init, launch = subprocess.Popen.__init__, _procs_windows._launch  # noqa: SLF001

    def rewrite(argv, cwd, env):
        source = os.environ if env is None else env
        return (_wanted() and runnable(argv, source.get("PATH", ""), cwd)) or argv

    def init(self, args, *rest, **kwargs):
        if isinstance(args, (list, tuple)) and args and not kwargs.get("shell") and not kwargs.get("executable"):
            args = rewrite(args, kwargs.get("cwd"), kwargs.get("env"))
        popen_init(self, args, *rest, **kwargs)

    def launch_script(handles, argv, cwd, env, *rest):
        return launch(handles, rewrite(argv, cwd, env), cwd, env, *rest)

    subprocess.Popen.__init__ = init
    _procs_windows._launch = launch_script  # noqa: SLF001
