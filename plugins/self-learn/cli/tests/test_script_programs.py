"""The stand-in program support in ``_test_script_programs.py``. Only a
Windows test run installs it; what it decides is checked on both systems."""

import os
import shutil
import sys
from pathlib import Path

import pytest

from _test_script_programs import runnable

INTERPRETER = getattr(sys, "_base_executable", None) or sys.executable


def _script(path: Path, first: str = "#!/usr/bin/env python3") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{first}\nprint('hello')\n", encoding="utf-8")
    return path


def test_a_python_stand_in_starts_through_the_interpreter(tmp_path):
    script = _script(tmp_path / "claude")
    assert runnable([str(script), "-p", "hi"], "") == [INTERPRETER, str(script), "-p", "hi"]


@pytest.mark.parametrize("name", ["git", "git.exe"])
def test_a_bare_name_is_looked_up_on_the_commands_own_path(tmp_path, name):
    script = _script(tmp_path / "shim" / "git")
    path = os.pathsep.join([str(tmp_path / "empty"), str(script.parent)])
    assert runnable([name, "status"], path) == [INTERPRETER, str(script), "status"]


def test_the_first_program_on_the_path_wins(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "git.exe").write_bytes(b"MZ")
    script = _script(tmp_path / "shim" / "git")
    first_real = os.pathsep.join([str(tmp_path / "real"), str(script.parent)])
    assert runnable(["git"], first_real) is None
    first_script = os.pathsep.join([str(script.parent), str(tmp_path / "real")])
    assert runnable(["git"], first_script) == [INTERPRETER, str(script)]


def test_a_link_to_a_program_starts_its_target(tmp_path):
    real = tmp_path / "real" / "git.exe"
    real.parent.mkdir()
    real.write_bytes(b"MZ")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "git").symlink_to(real)
    assert runnable(["git", "log"], str(tmp_path / "bin")) == [str(real.resolve()), "log"]


def test_anything_else_is_left_as_it_is(tmp_path):
    shell = _script(tmp_path / "hook", "#!/usr/bin/env bash")
    program = Path(shutil.copy(__file__, tmp_path / "tool.exe"))
    for argv in ([str(shell)], [str(program)], [str(tmp_path / "missing")], ["missing"]):
        assert runnable(argv, str(tmp_path / "empty")) is None
