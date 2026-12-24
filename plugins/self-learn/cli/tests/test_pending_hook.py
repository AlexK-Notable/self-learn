"""The SessionStart hook's rendering over `status --fast` (08 §7.1; attention
round, design r2 §3.9: only what the session must act on)."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import _test_platform as requires
import pytest


HOOK = Path(__file__).resolve().parents[2] / "hooks" / "self-learn-pending.sh"
_MODE = stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH


def _run_hook(
    tmp_path: Path,
    payload: dict[str, object] | None,
    *,
    rc: int = 0,
    entrypoint: str = "cli",
    ancestor: tuple[str, ...] = (),
    proc_read_fails: bool = False,
) -> subprocess.CompletedProcess[str]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("bash", "env", "jq", "timeout", "cat"):
        resolved = shutil.which(name)
        assert resolved is not None, f"required harness binary missing: {name}"
        (bindir / name).symlink_to(resolved)
    fake = bindir / "self-learn"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        + (f"cat <<'STATUS_JSON'\n{json.dumps(payload)}\nSTATUS_JSON\n" if payload is not None else "")
        + f"exit {rc}\n",
        encoding="utf-8",
    )
    fake.chmod(_MODE)
    env = {
        "PATH": str(bindir),
        "HOME": str(tmp_path / "home"),
        "SELF_LEARN_HOME": str(tmp_path / "ledger"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "SELF_LEARN_CLAUDE_DIR": str(tmp_path / "claude"),
        "CLAUDE_CODE_ENTRYPOINT": entrypoint,
    }
    if proc_read_fails:
        startup = tmp_path / "bash-env"
        startup.write_text("mapfile() { return 1; }\n", encoding="utf-8")
        env["BASH_ENV"] = str(startup)
    command = [str(HOOK)]
    executable = None
    if ancestor:
        # Give Bash the client's argv[0]. Keep an intervening shell so the
        # hook has to walk past its direct parent to find the client.
        client, *args = ancestor
        command = [
            client, "-c", """bash -c '"$1"; exit "$?"' wrapper "$1"; exit "$?" """, "launcher",
            str(HOOK), *args,
        ]
        executable = str(bindir / "bash")
    return subprocess.run(
        command, executable=executable, env=env, text=True, capture_output=True, timeout=10
    )


def _base_payload() -> dict[str, object]:
    return {
        "home_state": "ok",
        "total_pending": 0,
        "oldest_days": 0,
        "staleness_alarm": False,
        "escalate": False,
        "unanalyzed_total": 0,
        "miner_stale": False,
        "intents_probe": "clear",
        "intents_stopped_count": 0,
    }


NOTICE_HEADER = (
    "self-learn notices for this project — yours to carry out in this session "
    "(no sudo needed): do it, then `self-learn notice done <id>`"
)


def _loud_payload() -> dict[str, object]:
    """Every field the hook used to print a line for, set to print: open
    overseer questions, a pending backlog over threshold, a worker staleness
    alarm, a stale miner, and a stale, held steward with stranded lessons."""
    payload = _base_payload()
    payload.update(
        overseer_open_questions=3,
        total_pending=19,
        oldest_days=55,
        escalate=True,
        staleness_alarm=True,
        unanalyzed_total=4,
        miner_stale=True,
        steward_enabled=True,
        steward_stale=True,
        steward_stale_hours=72,
        steward_hold="OAuth session expired",
        steward_hold_fix="run `claude`, then `/login`",
        stranded_count=2,
    )
    return payload


@requires.posix_shell
def test_hook_prints_only_what_the_session_must_act_on(tmp_path: Path) -> None:
    """Attention round test 3 (design r2 §3.9, §5.7): with every old line's
    field set, the hook prints a project notice under the M9 header and the
    STOPPED intent (the controls, asserted first) and nothing else: no
    overseer questions, pending, backlog, worker, miner or steward line, and
    nothing about approved inbox work."""
    payload = _loud_payload()
    payload.update(
        intents_stopped_count=1,
        intents_stopped=["int-0001"],
        project_notices=[{"id": "ntc-1", "line": "self-learn: commit CLAUDE.md here"}],
    )
    result = _run_hook(tmp_path, payload)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    # controls: the kept lines print
    assert any("STOPPED transaction intent" in line and "int-0001" in line for line in lines)
    assert lines[-2:] == [NOTICE_HEADER, "self-learn: commit CLAUDE.md here"]
    # and nothing else does
    assert len(lines) == 3, result.stdout
    for gone in ("overseer", "waiting", "pending", "backlog", "review", "await analysis",
                 "miner", "steward", "held", "never selects", "approved", "inbox"):
        assert gone not in result.stdout.lower().replace("self-learn notice done", ""), gone


@requires.posix_shell
def test_hook_is_silent_on_a_healthy_ledger_whatever_the_queue(tmp_path: Path) -> None:
    """The same loud payload with no notice, no STOPPED intent and nothing
    unreadable prints nothing at all. Positive control first: adding an
    unreadable count to the very same payload does print."""
    (tmp_path / "control").mkdir()
    (tmp_path / "quiet").mkdir()
    control = _run_hook(tmp_path / "control", {**_loud_payload(), "total_unreadable": 1})
    assert "1 unreadable record(s)" in control.stdout, control.stdout
    result = _run_hook(tmp_path / "quiet", _loud_payload())
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


@requires.posix_shell
@pytest.mark.parametrize(
    ("entrypoint", "ancestor", "proc_read_fails", "show_notices"),
    [
        ("cli", ("claude",), False, True),
        ("sdk-cli", (), False, False),
        ("", ("codex", "exec"), False, False),
        ("", ("claude", "-p"), False, False),
        ("", ("claude", "--print"), False, False),
        ("", ("codex", "exec"), True, True),
    ],
    ids=["attended", "claude-entrypoint", "codex-exec", "claude-p", "claude-print", "proc-unreadable"],
)
def test_notices_print_only_for_attended_sessions(
    tmp_path: Path,
    entrypoint: str,
    ancestor: tuple[str, ...],
    proc_read_fails: bool,
    show_notices: bool,
) -> None:
    if ancestor and not proc_read_fails and not Path("/proc/self/cmdline").is_file():
        pytest.skip("requires /proc process identity")
    payload = _base_payload()
    payload.update(
        project_notices=[{"line": "self-learn: first"}, {"line": "self-learn: second"}],
        project_notices_more=2,
        total_unreadable=1,
    )
    result = _run_hook(
        tmp_path, payload, entrypoint=entrypoint, ancestor=ancestor, proc_read_fails=proc_read_fails
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    warning, remaining = result.stdout.split("\n", 1)
    assert "1 unreadable record(s)" in warning
    expected = (
        f"{NOTICE_HEADER}\n"
        "self-learn: first\n"
        "self-learn: second\n"
        "self-learn: 2 more notice(s) for this project — self-learn notice list\n"
    )
    assert remaining == (expected if show_notices else "")


def test_hook_is_executable() -> None:
    assert HOOK.is_file()
    assert os.access(HOOK, os.X_OK)


@requires.posix_shell
def test_failed_status_without_output_is_reported(tmp_path):
    result = _run_hook(tmp_path, None, rc=1)
    assert result.returncode == 0
    assert "status --fast failed (exit 1)" in result.stdout
