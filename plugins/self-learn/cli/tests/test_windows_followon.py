"""The worker's run-end follow-on on Windows with the `background`
capability off (S-188). It runs a real `worker.run` against
`test_worker.py`'s ledger and SDK fixtures, whose stand-in model is a
Bash shim, so it runs where Bash does; its subject is the shared window
opener's Windows branch, reached by an `os` named "nt" for that one call.
"""

from __future__ import annotations

from drafting_rollback import drafting_suite  # noqa: F401
import os
import sys

import pytest

from self_learn import worker
from self_learn.ledger_ops import create_record
from support import commit_all, make_behavior
from test_worker import env, sdk_fake_worker, shim_writes  # noqa: F401 -- fixtures

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the stand-in model is a Bash shim")


def test_windows_follow_on_decision_spawns_nothing_while_background_is_off(
    env, sdk_fake_worker, monkeypatch
):
    """Gate MAJOR 3: the run-end follow-on calls
    `_open_window` directly, past `kick`'s own capability check. The SAME
    leftover batch as `test_batch_cap_leftovers_keep_dirty_and_followon`
    (autokick on, real progress, so the follow-on decision says spawn),
    with the shared opener running its Windows branch (an `os` named "nt"
    for the length of that call only) and `background` off: the opener
    refuses before any marker, and a spawn seam that fails the test is
    never reached."""
    from self_learn.primitives import capabilities, procs

    class _NtOs:
        name = "nt"

        def __getattr__(self, attr):
            return getattr(os, attr)

    monkeypatch.delenv("SELF_LEARN_WORKER_AUTOKICK", raising=False)
    monkeypatch.setitem(capabilities.AVAILABLE, "background", False)
    for i in range(16):
        create_record(
            env.home,
            make_behavior(
                record_id=f"lrn-500000{i:02x}",
                created_at=f"2026-07-{1 + i:02d}T00:00:00Z",
            ),
        )
    commit_all(env.home, "sixteen pending")
    monkeypatch.setenv("CLAUDE_SHIM_SCRIPT", shim_writes(env, "lrn-50000000"))
    monkeypatch.setattr(procs, "spawn_detached", lambda *a, **k: pytest.fail("spawned"))
    monkeypatch.setattr(worker, "_spawn_window", lambda *a, **k: pytest.fail("reached the spawn"))
    opener = worker._open_window
    outcomes = []

    def open_on_windows(home, *, no_push=False):
        monkeypatch.setattr(worker, "os", _NtOs())
        try:
            outcomes.append(opener(home, no_push=no_push))
        finally:
            monkeypatch.setattr(worker, "os", os)
        return outcomes[-1]

    monkeypatch.setattr(worker, "_open_window", open_on_windows)
    result = worker.run(env.home)
    assert result.leftovers == 1 and (worker.cache_dir() / "worker.dirty").is_file()
    assert outcomes == ["disabled"], "the follow-on decision reached the opener"
    assert result.followon is False
    assert not (worker.cache_dir() / "worker.window").exists()
    log_text = (worker.cache_dir() / "worker.log").read_text(encoding="utf-8")
    assert "run: follow-on window: disabled" in log_text
