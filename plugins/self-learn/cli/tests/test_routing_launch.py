"""Stand-ins only. Inspect the actual child and its descendants."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from model_routing.launch import run

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux subreaper")


def launch(tmp_path, source, *, sends, seconds=4, limit=1024, program=Path(sys.executable)):
    return run(program, ["-IS", "-c", source, "one literal ; $arg"], cwd=tmp_path,
               env={"LC_ALL": "C", "EXPLICIT": "value"}, prompt=b"private" * 30000,
               deadline=time.monotonic() + seconds, on_send=lambda: sends.append(1), limit=limit)


def test_real_pipes(tmp_path, monkeypatch):
    source = """
import sys, json, os
print(json.dumps([sys.argv, dict(os.environ), os.getcwd(), os.getpid() == os.getpgrp()]))
print('private error', file=sys.stderr)
assert sys.stdin.buffer.read() == b'private' * 30000
sys.exit(7)
"""
    monkeypatch.setenv("CODEX_API_KEY", "planted")
    # Control uses only the planted variable, never the live environment.
    control = subprocess.run([sys.executable, "-IS", "-c", source], env={"CODEX_API_KEY": "planted"},
                             input=b"private" * 30000, capture_output=True)
    assert json.loads(control.stdout)[1]["CODEX_API_KEY"] == "planted"
    sends = []
    result = launch(tmp_path, source, sends=sends)
    assert sends == [1] and result.status == 7
    assert json.loads(result.stdout) == [
        ["-c", "one literal ; $arg"], {"EXPLICIT": "value", "LC_ALL": "C"}, str(tmp_path), True
    ]
    assert result.stderr == b"private error\n" and "private" not in repr(result)
    with pytest.raises(ValueError):
        launch(tmp_path, source, sends=sends, program=Path("relative"))
    assert launch(tmp_path, source, sends=sends, program=tmp_path / "missing").status is None
    assert sends == [1]


@pytest.mark.parametrize("kind", ["deadline", "orphan", "overflow"])
def test_reaped(tmp_path, kind):
    source = f"""
import os, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
if {kind!r} == "orphan":
    if os.fork():
        while not os.path.exists("pid"):
            time.sleep(.001)
        os._exit(0)
    os.setsid()
with open("pid", "w") as f:
    print(os.getpid(), file=f)
if {kind!r} == "overflow":
    os.write(1, b"x" * 513)
    os.write(2, b"y" * 512)
time.sleep(6)
"""
    sends = []
    start = time.monotonic()
    result = launch(tmp_path, source, sends=sends, seconds=1)
    assert sends == [1] and time.monotonic() - start < 4
    assert (result.timed_out, result.oversized) == (kind == "deadline", kind == "overflow")
    if kind == "orphan":
        assert result.status == 0
    pid = int((tmp_path / "pid").read_text())
    os.kill(os.getpid(), 0)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)  # Even a zombie would still be visible.


def test_deadline_allows_refresh_cleanup(tmp_path):
    source = """
import signal, time, sys
from pathlib import Path
def finish(*args):
    time.sleep(.35)
    Path("finished").touch()
    sys.exit()
signal.signal(signal.SIGTERM, finish)
Path("running").touch()
time.sleep(6)
"""
    result = launch(tmp_path, source, sends=[], seconds=1)
    assert result.timed_out and (tmp_path / "running").exists()
    assert (tmp_path / "finished").exists()


def test_program_dies_with_supervisor(tmp_path):
    source = """
import os, signal, time
from pathlib import Path
parent = os.getppid()
assert any(arg.endswith(b"/model_routing/launch.py")
           for arg in Path(f"/proc/{parent}/cmdline").read_bytes().split(b"\\0"))
Path("started").touch()
os.kill(parent, signal.SIGKILL)
time.sleep(.4)
Path("survived").touch()
"""
    result = launch(tmp_path, source, sends=[])
    assert (tmp_path / "started").exists() and result.status is None
    assert not (tmp_path / "survived").exists()


def test_private_login_lock(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    import model_routing as mr
    from model_routing.launch import subscription

    home = tmp_path / "private"
    home.mkdir(mode=0o700)
    active = home / "active"
    release = home / "release"
    source = """
from pathlib import Path
import time
home = Path.home()
active = home / "active"
if active.exists():
    print("overlap")
else:
    active.touch()
    stop = time.monotonic() + 4
    while not (home / "release").exists() and time.monotonic() < stop:
        time.sleep(.01)
    active.unlink()
    print("alone")
"""
    binding = mr.Binding(route="test", driver="fake", payer="p", pool="p", payment="subscription", model="m")

    def attempt(seconds):
        call = mr.Dispatch(one=None, binding=binding, permit=mr.Permit(id="one", model="m"),
                           deadline=time.monotonic() + seconds, on_send=lambda: None,
                           on_event=None, secrets=None, bridge=None)
        return subscription(call, Path(sys.executable), home, lambda *_: True,
                            ["-IS", "-c", source], b"",
                            lambda model, raw: mr.Reply(model, sent=True, text=raw.stdout.decode().strip()),
                            codex=True)

    # Prove the stand-in detects a second user of this home.
    active.touch()
    assert attempt(2).text == "overlap"
    active.unlink()
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(attempt, 6)
        try:
            stop = time.monotonic() + 2
            while not active.exists() and time.monotonic() < stop:
                time.sleep(.01)
            assert active.exists()
            waiting = attempt(.5)
            assert waiting.reason == "timed-out" and not waiting.sent
            assert active.exists()
        finally:
            release.touch()
        assert first.result().text == "alone"
    assert attempt(2).text == "alone"
