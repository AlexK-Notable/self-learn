"""The stand-in program support in ``_test_script_programs.py``. Only a
Windows test run installs it; what it decides is checked on both systems,
through the two launchers it wraps."""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import _test_script_programs as programs
import support
from self_learn import primitives

INTERPRETER = getattr(sys, "_base_executable", None) or sys.executable


def _script(path: Path, first: str = "#!/usr/bin/env python3") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{first}\nprint('hello')\n", encoding="utf-8")
    return path


@pytest.fixture(params=["subprocess", "product"])
def started(request, monkeypatch):
    """What reaches the launcher under the installed wrapper, for a command
    given to `subprocess` and for one given to the product's own launcher."""
    seen = []
    launcher = SimpleNamespace(_launch=lambda handles, argv, *rest: seen.append(argv))
    monkeypatch.setattr(primitives, "_procs_windows", launcher, raising=False)
    monkeypatch.setattr(subprocess.Popen, "__init__", lambda self, args, *rest, **kwargs: seen.append(args))
    monkeypatch.setattr(subprocess.Popen, "__del__", lambda self: None)
    monkeypatch.setattr(support, "failing_git_shim", support.failing_git_shim)
    programs.install()

    def start(argv, path="", cwd=None):
        env = {"PATH": os.pathsep.join(map(str, path)) if isinstance(path, list) else str(path)}
        if request.param == "subprocess":
            subprocess.Popen(argv, env=env, cwd=cwd)
        else:
            launcher._launch(None, argv, cwd, env, None, False)
        return seen.pop()

    return start


def test_a_registered_stand_in_starts_through_the_interpreter(tmp_path, started):
    script = programs.register(_script(tmp_path / "claude"))
    assert started([str(script), "-p", "hi"]) == [INTERPRETER, str(script), "-p", "hi"]


@pytest.mark.parametrize("name", ["git", "git.exe"])
def test_a_bare_name_is_looked_up_on_the_commands_own_path(tmp_path, started, name):
    script = programs.register(_script(tmp_path / "shim" / "git"))
    path = [tmp_path / "empty", script.parent]
    assert started([name, "status"], path) == [INTERPRETER, str(script), "status"]


def test_the_first_program_on_the_path_wins(tmp_path, started):
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "git.exe").write_bytes(b"MZ")
    script = programs.register(_script(tmp_path / "shim" / "git"))
    assert started(["git"], [tmp_path / "real", script.parent]) == ["git"]
    assert started(["git"], [script.parent, tmp_path / "real"]) == [INTERPRETER, str(script)]


def test_a_registered_link_to_a_program_starts_its_target(tmp_path, started):
    real = tmp_path / "real" / "git.exe"
    real.parent.mkdir()
    real.write_bytes(b"MZ")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "git").symlink_to(real)
    programs.register(tmp_path / "bin" / "git")
    assert started(["git", "log"], tmp_path / "bin") == [str(real.resolve()), "log"]


def test_a_program_no_test_registered_is_left_as_it_is(tmp_path, started):
    script = _script(tmp_path / "shim" / "git")
    for argv in (["git", "status"], ["git.exe", "status"], [str(script), "status"]):
        assert started(argv, script.parent) == argv


def test_a_registered_file_windows_could_not_start_is_left_as_it_is(tmp_path, started):
    shell = programs.register(_script(tmp_path / "hook", "#!/usr/bin/env bash"))
    program = programs.register(Path(shutil.copy(__file__, tmp_path / "tool.exe")))
    for argv in ([str(shell)], [str(program)], [str(tmp_path / "missing")], ["missing"]):
        assert started(argv, tmp_path) == argv


@pytest.mark.parametrize("whose", ["the test's", "the child's", "a link to the child's"])
def test_a_working_folder_on_the_path_is_never_searched(tmp_path, monkeypatch, started, whose):
    """The product's launcher leaves both working folders out of its search
    (`primitives/_procs_windows.py`), so a stand-in there must stay unfound."""
    script = programs.register(_script(tmp_path / "work" / "git"))
    folder, cwd = script.parent, None
    if whose == "the test's":
        monkeypatch.chdir(script.parent)
    else:
        cwd = script.parent
    if whose == "a link to the child's":
        folder = tmp_path / "alias"
        folder.symlink_to(script.parent, target_is_directory=True)
        programs.register(folder / "git")
    assert started(["git", "status"], folder, cwd) == ["git", "status"]
    for entry in (".", ""):
        assert started(["git", "status"], [entry, tmp_path], cwd) == ["git", "status"]


@pytest.mark.parametrize("module", ["test_windows_paths.py", "test_platform_procs.py"])
@pytest.mark.parametrize("name", ["test_x", "test_x[C:/work]", "test_x[a::b/c.py]", r"test_x[C:\\work\\app]"])
def test_a_windows_contract_test_gets_no_help(tmp_path, monkeypatch, started, module, name):
    script = programs.register(_script(tmp_path / "claude"))
    monkeypatch.setenv("PYTEST_CURRENT_TEST", f"tests/{module}::{name} (call)")
    assert started([str(script)]) == [str(script)]
    monkeypatch.setenv("PYTEST_CURRENT_TEST", f"tests/test_other.py::{name} (call)")
    assert started([str(script)]) == [INTERPRETER, str(script)]


def test_the_shared_stand_ins_are_registered(tmp_path, monkeypatch, started):
    fake = Path(__file__).parent / "fixtures" / "fake_claude.py"
    assert started([str(fake), "-p"]) == [INTERPRETER, str(fake), "-p"]
    support.failing_git_shim(tmp_path, monkeypatch, sub="push")
    shim = tmp_path / "git-shim-push" / "git"
    assert started(["git", "push"], shim.parent) == [INTERPRETER, str(shim), "push"]
