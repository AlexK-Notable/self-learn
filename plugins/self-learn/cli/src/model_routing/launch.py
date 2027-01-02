"""One bounded native invocation. No shell, inherited settings or retries."""

from __future__ import annotations

import math
import os
import selectors
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, repr=False)
class Result:
    status: int | None
    stdout: bytes = b""
    stderr: bytes = b""
    timed_out: bool = False
    oversized: bool = False


def _supervise() -> None:
    """Adopt orphans here, never in the hosting application. The caller owns
    the three data pipes. Its control socket closes on cancellation or death.
    """
    import ctypes
    import select

    control = socket.socket(fileno=int(sys.argv[1]))
    deadline = float(sys.argv[2])
    children = Path(f"/proc/self/task/{os.getpid()}/children")
    if not children.is_file() or ctypes.CDLL(None).prctl(36, 1, 0, 0, 0):  # PR_SET_CHILD_SUBREAPER
        return
    # Python startup can add LC_CTYPE. Restore just the caller's allow-list.
    env = {k: os.environ[k] for k in sys.argv[3].split()}
    if time.monotonic() >= deadline:
        return
    child = subprocess.Popen(sys.argv[4:], start_new_session=True, env=env)
    try:
        for fd in (0, 1, 2):
            os.close(fd)
        control.sendall(b"+")
        while (left := deadline - time.monotonic()) > 0:
            if os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
                break
            if select.select([control], [], [], min(left, 0.02))[0]:
                break
    finally:
        # The leader is still ours (even on normal exit), so its group ID
        # cannot have been recycled. Also clean up descendants that used setsid.
        os.killpg(child.pid, signal.SIGKILL)
        status = child.wait()
        while adopted := children.read_text().split():
            for pid in map(int, adopted):
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
    control.sendall(str(status).encode() if left > 0 else b"timeout")


if __name__ == "__main__":
    try:
        _supervise()
    except OSError:
        sys.exit(1)
    sys.exit(0)


def run(program: Path, args: Sequence[str], *, cwd: Path, env: Mapping[str, str],
        prompt: bytes, deadline: float, on_send: Callable[[], None], limit: int = 1_000_000) -> Result:
    """Limit combined raw output. A missing status without a limit means no launch."""
    if (not program.is_absolute() or not cwd.is_absolute() or isinstance(args, (str, bytes))
            or not math.isfinite(deadline) or limit < 1 or any(not k.isidentifier() for k in env)):
        raise ValueError("Invalid launch parameters.")
    if sys.platform != "linux":
        return Result(None)
    if time.monotonic() >= deadline:
        return Result(None, timed_out=True)

    out, err = bytearray(), bytearray()
    control, peer = socket.socketpair(type=socket.SOCK_SEQPACKET)
    with control, peer, selectors.DefaultSelector() as poll:
        command = [sys.executable, "-IS", __file__, str(peer.fileno()), str(deadline),
                   " ".join(env), str(program), *args]
        with subprocess.Popen(command, cwd=cwd, env=env, pass_fds=(peer.fileno(),),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              start_new_session=True) as proc:
            peer.close()
            assert proc.stdin and proc.stdout and proc.stderr
            try:
                control.settimeout(max(0.001, deadline - time.monotonic()))
                if control.recv(1) != b"+":
                    return Result(None, timed_out=time.monotonic() >= deadline)
                if time.monotonic() >= deadline:
                    return Result(None, timed_out=True)
                on_send()
                data = memoryview(prompt)
                if data:
                    poll.register(proc.stdin, selectors.EVENT_WRITE)
                else:
                    proc.stdin.close()
                poll.register(proc.stdout, selectors.EVENT_READ, out)
                poll.register(proc.stderr, selectors.EVENT_READ, err)
                while poll.get_map():
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return Result(None, timed_out=True)
                    for key, mask in poll.select(left):
                        if mask & selectors.EVENT_WRITE:
                            try:
                                data = data[os.write(key.fd, data[:4096]):]
                            except BrokenPipeError:
                                data = data[:0]
                            if not data:
                                poll.unregister(key.fd)
                                proc.stdin.close()
                        else:
                            room = limit - len(out) - len(err)
                            chunk = os.read(key.fd, min(room + 1, 65536))
                            if len(chunk) > room:
                                return Result(None, oversized=True)
                            if not chunk:
                                poll.unregister(key.fd)
                            key.data.extend(chunk)
                control.settimeout(max(0.001, deadline - time.monotonic()))
                status = control.recv(32)
                if not status or status == b"timeout" or time.monotonic() >= deadline:
                    return Result(None, timed_out=True)
                return Result(int(status), bytes(out), bytes(err))
            except TimeoutError:
                return Result(None, timed_out=True)
            finally:
                control.close()
                proc.wait()
