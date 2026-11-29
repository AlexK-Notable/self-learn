"""Plan row 8I: the tray and the opener against the real programs on Windows,
with the ``desktop`` capability switched on (S-NEXT-w12-desktop).

- Both systems: the web UI task the installer registers keeps the Linux
  unit's idle window, and its programs are this package's.
- Windows only: the tray's poll reads each of its four states (idle, new,
  needs-you, broken) from the REAL ``self-learn attention --json`` of the
  installed CLI on a scratch ledger; the opener starts the real
  ``self-learn-ui serve`` (no UI task registered) and an open page, here an
  event-stream client holding the cookie, receives the ``/navigate`` a second
  opener sends.

No model call: none of these reach one. Every process the opener starts is
ended through the identity it recorded (``_UiSetup.end_recorded``).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path

import pytest

from self_learn import install_windows
from self_learn_ui import env as ui_env
from self_learn_ui import open_windows, tray_windows

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop end to end")
_SCRIPTS = Path(sys.executable).parent
_UI = Path(__file__).resolve().parents[1]
_REPO = _UI.parents[2]


def test_the_ui_task_keeps_the_linux_units_idle_window_and_runs_this_packages_programs():
    unit = (_REPO / "systemd" / "self-learn-ui.service").read_text(encoding="utf-8")
    assert "SELF_LEARN_UI_IDLE_EXIT_SECONDS" not in unit  # so the server's default applies under systemd
    assert install_windows.UI_IDLE_EXIT_SECONDS == open_windows.UNIT_IDLE_EXIT_SECONDS \
        == ui_env.DEFAULT_UI_IDLE_EXIT_SECONDS == 600
    scripts = tomllib.loads((_UI / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert install_windows.TRAY_PROGRAM == "self-learn-trayicon.exe"
    assert scripts["gui-scripts"]["self-learn-trayicon"] == "self_learn_ui.tray_windows:main"
    assert install_windows.UI_PROGRAM == "self-learn-ui.exe" and "self-learn-ui" in scripts["scripts"]


# ==========================================================================
# Windows: the tray's poll against the real CLI
# ==========================================================================


def _env(tmp_path: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("XDG_RUNTIME_DIR", "INVOCATION_ID")}
    env.update(SELF_LEARN_HOME=str(tmp_path / "ledger"), XDG_CACHE_HOME=str(tmp_path / "cache"),
               SELF_LEARN_WORKER_AUTOKICK="0", SELF_LEARN_MINER_AUTOKICK="0", SELF_LEARN_NO_NOTIFY="1",
               GIT_AUTHOR_NAME="UI Test", GIT_COMMITTER_NAME="UI Test",
               GIT_AUTHOR_EMAIL="ui-test@example.invalid", GIT_COMMITTER_EMAIL="ui-test@example.invalid")
    return env


def _git(home: Path, env: dict, *args: str) -> None:
    done = subprocess.run(["git", "-C", str(home), *args], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


def _commit(home: Path, env: dict, *paths: str) -> None:
    _git(home, env, "add", "--", *paths)
    _git(home, env, "commit", "-q", "-m", "seed " + " ".join(paths))


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_ASK = {
    "id": "q-restart-daemon", "kind": "ask", "cases": [], "text": "Restart the daemon now?",
    "why": "It changes how your desktop runs a service, outside self-learn.",
    "needs": "user", "because": "system-change", "default": "leave it as it is",
    "options": [{"id": "opt-yes", "label": "Yes, restart it", "effect": "approve"},
                {"id": "opt-no", "label": "No, leave it", "effect": "decline"}],
    "recommend": {"option": "opt-yes", "reasoning": "it is stale"},
    "plan": {"summary": "Restart the daemon.", "cwd": None,
             "checks": [{"say": "It is installed", "command": "sc query d"}],
             "steps": [{"say": "Restart it", "command": "sc stop d", "sudo": False}], "files": []},
}


def _cli_json(env: dict) -> dict:
    done = subprocess.run([str(_SCRIPTS / "self-learn.exe"), "attention", "--json"], env=env, capture_output=True,
                          text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _poll(monkeypatch, capsys, env: dict) -> dict:
    with monkeypatch.context() as m:
        for key, value in env.items():
            if os.environ.get(key) != value:
                m.setenv(key, value)
        m.setenv("SELF_LEARN_UI_CLI_BIN", str(_SCRIPTS / "self-learn.exe"))
        capsys.readouterr()
        rc = tray_windows.pure_main(["--pure", "poll"])
        out = capsys.readouterr().out
    assert rc == 0, out
    return json.loads(out)


@windows
def test_windows_the_tray_reads_each_state_from_the_real_cli(tmp_path, monkeypatch, capsys):
    """The installed CLI answers ``attention --json`` (the desktop switch is
    on); the tray shows what it says, state by state, on one scratch
    ledger: fresh (idle); a weekly report just completed (new); an ask that
    needs the person (needs-you); a job that keeps failing (broken)."""
    from ruamel.yaml import YAML

    from self_learn import attention

    env = _env(tmp_path)
    home = Path(env["SELF_LEARN_HOME"])
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    monkeypatch.setenv("XDG_CACHE_HOME", env["XDG_CACHE_HOME"])
    done = subprocess.run([sys.executable, "-c", "import sys; from pathlib import Path; from self_learn import "
                           "ledger; ledger.init_home(Path(sys.argv[1]))", str(home)], env=env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr

    def seen(state: str) -> None:
        direct = _cli_json(env)
        out = _poll(monkeypatch, capsys, env)
        view = out["view"]
        assert direct["state"] == state and out["error"] is None, (state, direct["tooltip"], out["error"])
        assert view["state"] == state and view["icon_name"] == f"self-learn-tray-{state}", (state, view)
        assert view["tooltip"] == direct["tooltip"], (view["tooltip"], direct["tooltip"])
        assert Path(view["icon_file"]).is_file()
        print(f"{state}: {view['tooltip']}")

    seen("idle")

    runs = home / "cases" / "runs"
    runs.mkdir(parents=True)
    (runs / "run-0123456789ab.json").write_text(json.dumps({
        "version": 1, "actor": "overseer", "run_id": "run-0123456789ab", "status": "complete",
        "started": _now(), "progress_at": _now(), "week": "2026-W48", "decided": [], "cases": {},
    }), encoding="utf-8")
    _commit(home, env, "cases/runs/run-0123456789ab.json")
    seen("new")

    overseer = home / "overseer"
    overseer.mkdir(exist_ok=True)
    (overseer / "latest-report.md").write_text(
        "# Overseer report\n\n## Examined\n- one\n\n## Questions for you\n- q-restart-daemon: a question\n\n"
        "## Refused / could not do\n- none\n", encoding="utf-8")
    with open(overseer / "open-questions.yaml", "w", encoding="utf-8") as fh:
        YAML().dump({"questions": [_ASK]}, fh)
    _commit(home, env, "overseer/latest-report.md", "overseer/open-questions.yaml")
    seen("needs-you")

    journal = attention.cache_dir(home) / "miner" / "journal.jsonl"
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text(json.dumps({"ts": "2026-11-20T00:00:00Z", "status": "failed",
                                   "reason": "a stand-in failure"}) + "\n", encoding="utf-8")
    seen("broken")


# ==========================================================================
# Windows: the opener, the real server and /navigate
# ==========================================================================


@windows
def test_windows_the_opener_starts_the_real_server_and_an_open_page_receives_navigate(tmp_path):
    """No UI task is registered: the opener starts the installed
    ``self-learn-ui serve`` detached. A page connects (an event-stream
    client with the cookie); a second opener with ``--page`` POSTs
    ``/navigate`` and the page receives that path."""
    from test_windows_desktop import _UiSetup
    from test_windows_ui import _collect, _next, _Secret

    ui = _UiSetup(tmp_path)
    stop = None
    try:
        first = ui.opener("--page", "/inbox")
        assert first.returncode == 0, "the first opener failed; output in opener.out"
        assert ui.recorded() is not None, "the opener started and recorded the real server"
        token = _Secret(ui.token_path.read_text(encoding="utf-8").strip())
        sink, stop = _collect(f"http://127.0.0.1:{ui.port}", token)
        second = ui.opener("--page", "/overseer-report", name="second")
        assert second.returncode == 0, "the second opener failed; output in second.out"
        event = _next(sink, lambda e: e.get("type") == "navigate", timeout=30)
        assert event == {"type": "navigate", "path": "/overseer-report"}, event
        quiet = token not in first.stdout + first.stderr + second.stdout + second.stderr
        assert quiet, "the token reached an opener's output"
    finally:
        if stop is not None:
            stop.set()
        ui.end_recorded()
