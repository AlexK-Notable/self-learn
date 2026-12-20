"""self-learn-notify (Bug A, incident 2026-08-09): the bash script itself,
exercised directly via subprocess with a PATH-shimmed FAKE notify-send —
same idiom as test_wrapper_symlink.py (real script, real subprocess, no
mocking of the interpreter).

HARD SAFETY: every notify-send here is a PATH shim this file writes.
NEVER the real notify-send, NEVER an unbounded -A --wait client. The
REAL script is COPIED into a per-test tmp dir (never invoked from its
repo location) alongside a FAKE self-learn-ui-open in the SAME
directory — the script resolves its sibling via `readlink -f "$0")`'s
OWN dirname (P3-1, load-bearing, NOT a PATH lookup), so this is the only
way to keep the "open" action branch from ever reaching the real
self-learn-ui-open.
"""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

import _test_platform as requires

#: <repo>/plugins — tests/ → cli/ → self-learn/ → plugins/
PLUGINS_ROOT = Path(__file__).resolve().parents[3]
REAL_SCRIPT = PLUGINS_ROOT / "self-learn" / "scripts" / "self-learn-notify"


def _make_copy(tmp_path: Path) -> Path:
    """Copy the REAL script (never a rewrite) into an isolated
    ``scripts/`` dir, plus a fake ``self-learn-ui-open`` sibling — the
    directory `readlink -f "$0")` will resolve to when the copy runs."""
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    copy = scripts_dir / "self-learn-notify"
    copy.write_bytes(REAL_SCRIPT.read_bytes())
    copy.chmod(copy.stat().st_mode | stat.S_IEXEC)
    return copy


def _make_fake_ui_open(scripts_dir: Path, log: Path) -> None:
    fake = scripts_dir / "self-learn-ui-open"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        f'printf \'%s\\0\' "$@" > "{log}"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)


def _shim_dir_with_notify_send(tmp_path: Path, script_body: str) -> Path:
    shims = tmp_path / "shims"
    shims.mkdir()
    fake = shims / "notify-send"
    fake.write_text(script_body, encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    return shims


def _check_blocked_leg(tmp_path: Path, *, blocked: str) -> None:
    """Keep the script intact and shorten the wait only at the timeout executable.

    Record the real exit status of timeout(1). A missing invocation, a client
    that exits early or a fallback skipped after a timeout must fail too.
    """
    copy = _make_copy(tmp_path)
    log = tmp_path / "ui-open.log"
    _make_fake_ui_open(copy.parent, log)
    shims = _shim_dir_with_notify_send(
        tmp_path,
        """#!/usr/bin/env bash
leg=fallback
for arg in "$@"; do [[ "$arg" == -A ]] && leg=primary; done
echo "$leg" >> "$TRACE"
if [[ "$leg" == "$BLOCKED" ]]; then exec sleep 3; fi
[[ "$leg" == fallback ]]
""",
    )
    real_timeout = shutil.which("timeout")
    assert real_timeout
    timer = shims / "timeout"
    timer.write_text(
        """#!/usr/bin/env bash
[[ "$1" == --kill-after=5 && "$2" == 40 && "$3" == notify-send ]] || exit 125
"$REAL_TIMEOUT" "$1" 0.3 "${@:3}"
rc=$?
echo "$rc" >> "$TRACE"
exit "$rc"
""",
        encoding="utf-8",
    )
    timer.chmod(0o755)
    trace = tmp_path / "trace"
    result = subprocess.run(
        [str(copy), "--line", "hello", "--ids", "lrn-aaaaaaaa"],
        env={**os.environ, "PATH": f"{shims}:{os.environ['PATH']}",
             "REAL_TIMEOUT": real_timeout, "TRACE": str(trace), "BLOCKED": blocked},
        capture_output=True,
        text=True,
        timeout=8,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert trace.read_text().splitlines() == [
        "primary", "124" if blocked == "primary" else "1",
        "fallback", "124" if blocked == "fallback" else "0",
    ]
    assert not log.exists(), "must not have taken the 'open' action branch"


@requires.posix_shell
@pytest.mark.skipif(not REAL_SCRIPT.is_file(), reason="script not found")
def test_blocking_daemon_is_bounded_and_takes_the_no_action_branch(tmp_path):
    """A daemon can hang before the popup expiry timer even starts."""
    _check_blocked_leg(tmp_path, blocked="primary")


@requires.posix_shell
@pytest.mark.skipif(not REAL_SCRIPT.is_file(), reason="script not found")
def test_blocking_fallback_leg_is_independently_bounded(tmp_path):
    """A fast failure of the action-capable call leaves the plain call to hang."""
    _check_blocked_leg(tmp_path, blocked="fallback")


@pytest.mark.skipif(not REAL_SCRIPT.is_file(), reason="script not found")
def test_every_notify_send_invocation_is_timeout_bounded():
    """FOLD 3 (gate NOTE 1, cheap belt-and-braces) — static check: every
    LINE in the real script that actually invokes `notify-send` (never
    the `command -v notify-send` probe, which is not an invocation) also
    names `timeout` on the same line. A future edit that adds a bare
    notify-send call (primary, fallback, or any new leg) fails this
    immediately, without needing a slow subprocess-timing test to notice."""
    src = REAL_SCRIPT.read_text(encoding="utf-8")
    invocation_lines = [
        ln
        for ln in src.splitlines()
        if "notify-send" in ln
        and not ln.strip().startswith("#")
        and "command -v notify-send" not in ln
    ]
    assert invocation_lines, "no notify-send invocation line found — nothing to pin"
    for ln in invocation_lines:
        assert "timeout" in ln, (
            f"a notify-send invocation is not timeout-wrapped: {ln!r}"
        )


@requires.posix_shell
@pytest.mark.skipif(not REAL_SCRIPT.is_file(), reason="script not found")
def test_open_action_fires_self_learn_ui_open_with_the_first_id(tmp_path):
    """The action-output branching survives the timeout wrap: a
    notify-send that prints "open" (the pinned NAME=open action id,
    BUILD FINDING in the script's own header) still execs the sibling
    self-learn-ui-open with the FIRST id in the --ids csv — the SAME
    behavior the pre-Bug-A script had, now reached through `timeout
    ... notify-send` rather than a bare one."""
    copy = _make_copy(tmp_path)
    log = tmp_path / "ui-open.log"
    _make_fake_ui_open(copy.parent, log)
    shims = _shim_dir_with_notify_send(
        tmp_path,
        "#!/usr/bin/env bash\n"
        'echo "open"\n'
        "exit 0\n",
    )

    result = subprocess.run(
        [str(copy), "--line", "hello", "--ids", "lrn-bbbbbbbb,lrn-cccccccc"],
        env={**os.environ, "PATH": f"{shims}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert log.exists(), "self-learn-ui-open (the shim) was never invoked"
    argv = log.read_text(encoding="utf-8").split("\0")[:-1]
    # the pinned deep-link rule: the FIRST id in the csv, never the rest.
    assert argv == ["--record", "lrn-bbbbbbbb"]


@requires.posix_shell
@pytest.mark.skipif(not REAL_SCRIPT.is_file(), reason="script not found")
def test_missing_daemon_exits_silently(tmp_path):
    """Degradation ladder, unchanged by Bug A: no notify-send on PATH at
    all -> exit 0, nothing attempted, no hang (this leg was never the
    incident's shape, but it must survive the timeout-wrapping edit).

    On THIS host notify-send is installed system-wide at
    /usr/bin/notify-send — the SAME directory bash/readlink/dirname live
    in, so excluding "/usr/bin" from PATH is not an option (the script
    would fail to even start). Build a PATH of ONLY the essentials
    (symlinks, never notify-send) instead."""
    copy = _make_copy(tmp_path)
    log = tmp_path / "ui-open.log"
    _make_fake_ui_open(copy.parent, log)
    essential_bin = tmp_path / "essential-bin"
    essential_bin.mkdir()
    for name in ("bash", "readlink", "dirname"):
        real = shutil.which(name)
        assert real, f"{name} not found on the host PATH — cannot build the test env"
        (essential_bin / name).symlink_to(real)

    result = subprocess.run(
        [str(copy), "--line", "hello", "--ids", "lrn-dddddddd"],
        env={**os.environ, "PATH": str(essential_bin)},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert not log.exists()


@requires.posix_shell
@pytest.mark.skipif(not REAL_SCRIPT.is_file(), reason="script not found")
def test_open_action_with_page_opens_that_inbox_page(tmp_path):
    """Attention round (design r2 §3.9, answer 1): the one popup left, a
    login hold, passes `--page /inbox`; its "open" action execs the sibling
    `self-learn-ui-open --page /inbox`, never a record deep link."""
    copy = _make_copy(tmp_path)
    log = tmp_path / "ui-open.log"
    _make_fake_ui_open(copy.parent, log)
    shims = _shim_dir_with_notify_send(
        tmp_path, "#!/usr/bin/env bash\n" 'echo "open"\n' "exit 0\n",
    )
    result = subprocess.run(
        [str(copy), "--line", "log in again", "--page", "/inbox"],
        env={**os.environ, "PATH": f"{shims}:{os.environ['PATH']}"},
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    argv = log.read_text(encoding="utf-8").split("\0")[:-1]
    assert argv == ["--page", "/inbox"]


@requires.posix_shell
@pytest.mark.skipif(not REAL_SCRIPT.is_file(), reason="script not found")
@pytest.mark.parametrize("args", [["--line", "x"], ["--line", "x", "--ids", "lrn-1", "--page", "/inbox"]])
def test_exactly_one_of_ids_or_page_is_required(tmp_path, args):
    copy = _make_copy(tmp_path)
    result = subprocess.run([str(copy), *args], capture_output=True, text=True, timeout=15)
    assert result.returncode == 2
    assert "exactly one of --ids or --page" in result.stderr
