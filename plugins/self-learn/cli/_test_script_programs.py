"""Let the tests' stand-in programs start on Windows.

Many tests put a Python script where a program is looked up: a `claude` that
speaks Claude Code's protocol, a `git` that fails one subcommand, a link to
the real `git` in an otherwise empty PATH folder. Unix starts such a file by
its first line; Windows starts only .exe files, so those tests failed there
before reaching what they check.

`install()` (Windows only, called by conftest.py) rewrites such a command to
the interpreter and the script, where a test process starts programs. The
Windows contract tests (`test_windows_*`, `test_platform_*`) are left alone:
they check what the product itself can start.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

__all__ = ["install", "runnable"]


def runnable(argv, path: str) -> list | None:
    """*argv* as Windows can start it, or None when it needs no change.
    *path* is the PATH the program is looked up on."""
    program = os.fspath(argv[0])
    if os.path.dirname(program):
        found = Path(program)
        if not found.is_file():
            return None
    else:
        name = program[:-4] if program.lower().endswith(".exe") else program
        for entry in filter(None, path.split(os.pathsep)):
            if (Path(entry) / f"{name}.exe").is_file():
                return None  # the one Windows starts by itself
            found = Path(entry) / name
            if found.is_file():
                break
        else:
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
    current = os.environ.get("PYTEST_CURRENT_TEST", "").replace("\\", "/").rpartition("/")[2]
    return not current.startswith(("test_windows_", "test_platform_"))


def install() -> None:
    """Rewrite commands at the two places a Windows test process starts one:
    `subprocess.Popen` and the product's own launcher."""
    from self_learn.primitives import _procs_windows

    popen_init, launch = subprocess.Popen.__init__, _procs_windows._launch  # noqa: SLF001

    def rewrite(argv, env):
        source = os.environ if env is None else env
        return (_wanted() and runnable(argv, source.get("PATH", ""))) or argv

    def init(self, args, *rest, **kwargs):
        if isinstance(args, (list, tuple)) and args and not kwargs.get("shell") and not kwargs.get("executable"):
            args = rewrite(args, kwargs.get("env"))
        popen_init(self, args, *rest, **kwargs)

    def launch_script(handles, argv, cwd, env, *rest):
        return launch(handles, rewrite(argv, env), cwd, env, *rest)

    subprocess.Popen.__init__ = init
    _procs_windows._launch = launch_script  # noqa: SLF001
