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
