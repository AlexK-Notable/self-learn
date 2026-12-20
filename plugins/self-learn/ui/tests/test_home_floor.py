"""Home-floor checks for this package.

On Windows, run from the package root with
`uv run python -m pytest --noconftest -p conftest tests/test_home_floor.py -q`.
This loads the package-root floor while the nested conftest still needs fcntl.
"""

import json
import ntpath
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(os.name != "nt", reason="requires native Windows home expansion")
def test_windows_session_home_and_child(windows_session_profile, monkeypatch, tmp_path):
    profile = windows_session_profile
    assert profile is not None and profile.is_dir()
    assert Path.home() == profile
    assert Path(os.path.expanduser("~")) == profile
    target = Path("~/.claude/CLAUDE.md")
    assert target.expanduser() == profile / ".claude" / "CLAUDE.md"

    monkeypatch.setenv("HOME", str(tmp_path))
    assert Path.home() == tmp_path
    assert Path(os.path.expanduser("~")) == tmp_path
    assert Path(ntpath.expanduser("~")) == tmp_path
    assert target.expanduser() == tmp_path / ".claude" / "CLAUDE.md"

    child_home = subprocess.check_output(
        [
            sys.executable,
            "-c",
            "import json; from pathlib import Path; print(json.dumps(str(Path.home())))",
        ]
    )
    assert Path(json.loads(child_home)) == profile
