"""The git configuration the tests run under (tests/gitconfig.test).

`git commit` ends by starting `git maintenance run --auto` in the
background, which holds `.git/objects/maintenance.lock` for a moment after
the commit has returned. A test that lists a repository's files before and
after a read saw that lock come or go: CI failed on it in
test_provider_review.py and test_provider_review2.py. The tests' git
configuration turns background maintenance off.
"""

from __future__ import annotations

import os
import subprocess

from support import init_repo


def test_a_commit_in_a_test_starts_no_background_maintenance(tmp_path):
    repo = tmp_path / "repo"
    init_repo(repo)

    def commands_run_by_a_commit(name: str, *config: str) -> str:
        trace = tmp_path / name
        subprocess.run(["git", "-C", str(repo), *config, "commit", "-q", "--allow-empty", "-m", name],
                       check=True, capture_output=True, env={**os.environ, "GIT_TRACE": str(trace)})
        return trace.read_text(encoding="utf-8")

    # Control: with maintenance on, the trace shows the command.
    assert "git maintenance run" in commands_run_by_a_commit("on", "-c", "maintenance.auto=true")
    plain = commands_run_by_a_commit("plain")
    assert "commit" in plain
    assert "maintenance" not in plain
