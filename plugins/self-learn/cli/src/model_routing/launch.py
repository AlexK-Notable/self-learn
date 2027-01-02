"""One bounded native invocation. No shell, inherited settings or retries."""

from __future__ import annotations

import json
import math
import os
import selectors
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .ports import Dispatch
    from .transport import Reply
    from .types import Binding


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
    prctl = ctypes.CDLL(None).prctl
    if not children.is_file() or prctl(36, 1, 0, 0, 0):  # PR_SET_CHILD_SUBREAPER
        return
    # Python startup can add LC_CTYPE. Restore just the caller's allow-list.
    env = {k: os.environ[k] for k in sys.argv[3].split()}
    if time.monotonic() >= deadline:
        return
    supervisor = os.getpid()

    # This isolated interpreter has one thread. Arm the signal before exec,
    # checking for death between fork and prctl as well.
    def die_with_supervisor() -> None:
        if prctl(1, signal.SIGKILL, 0, 0, 0) or os.getppid() != supervisor:  # PR_SET_PDEATHSIG
            os._exit(1)

    def exited() -> bool:
        return bool(os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT))

    child = subprocess.Popen(sys.argv[4:], start_new_session=True, env=env, preexec_fn=die_with_supervisor)
    try:
        for fd in (0, 1, 2):
            os.close(fd)
        control.sendall(b"+")
        while (left := deadline - time.monotonic()) > 0:
            if exited():
                break
            if select.select([control], [], [], min(left, 0.02))[0]:
                break
    finally:
        # The leader is still ours (even on normal exit), so its group ID
        # cannot have been recycled. Also clean up descendants that used setsid.
        if time.monotonic() >= deadline and not exited():
            os.killpg(child.pid, signal.SIGTERM)
            grace = time.monotonic() + 1
            while not exited() and time.monotonic() < grace:
                time.sleep(0.02)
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


@contextmanager
def _exclusive(home: Path, deadline: float) -> Iterator[None]:
    """Keep concurrent processes from spending the same refresh token."""
    import fcntl

    fd = os.open(home / ".launch.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        while (left := deadline - time.monotonic()) > 0:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(min(left, 0.05))
        else:
            raise TimeoutError
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


# Check the recorded proof, unchanged version and private home on each call.
# The host runs its harmless probes separately, including after an upgrade.
# Neither settings nor a successful exit are proof of containment or payer.
Verify = Callable[[Path, Path, "Binding"], bool]


Observe = Callable[[], AbstractContextManager[None]]
DEFAULT_BUS = "unix:path=/nonexistent"


def environment(home: Path, tmp: str, *, codex: bool, bus_address: str = DEFAULT_BUS) -> dict[str, str]:
    env = {"HOME": str(home), "TMPDIR": tmp, "TZ": "UTC", "LC_ALL": "C"}
    if codex:
        env["CODEX_HOME"] = str(home / ".codex")
        env["CODEX_EXEC_SERVER_URL"] = "none"
    else:
        env["DBUS_SESSION_BUS_ADDRESS"] = bus_address
    return env


def subscription(call: Dispatch, program: Path, home: Path, verify: Verify | None,
                 args: Sequence[str], prompt: bytes, decode: Callable[[str, Result], Reply],
                 *, codex: bool = False, bus_address: str = DEFAULT_BUS,
                 observe: Observe | None = None) -> Reply:
    from .transport import Reply

    binding, model = call.binding, call.permit.model
    sent = False

    def unexpected(path: str) -> Reply:
        name = call.secrets.clean(path) if call.secrets else path
        return Reply(model, sent=sent, reason="launch-refused", problem=f"Unexpected file {ascii(name)}")

    def begin() -> None:
        nonlocal sent
        call.on_send()
        sent = True

    try:
        if (sys.platform != "linux" or binding.payment != "subscription" or binding.model != model
                or verify is None or not program.is_absolute() or not home.is_absolute()
                or home.resolve() != home or not home.is_dir() or home.stat().st_mode & 0o077
                or home == Path.home()):
            return Reply(model, reason="launch-refused")
        # Leave time for the next account when another job owns this home.
        now = time.monotonic()
        with _exclusive(home, min(now + 1, now + (call.deadline - now) / 4)):
            if verify(program, home, binding) is not True:
                return Reply(model, reason="launch-refused")
            if problem := unexpected_file(home, codex=codex):
                return unexpected(problem)
            with tempfile.TemporaryDirectory(dir=home) as tmp:
                cwd = Path(tmp) / "work"
                cwd.mkdir()
                env = environment(home, tmp, codex=codex, bus_address=bus_address)
                # A host proving this setup can observe just the child run,
                # after our temporary files exist and before cleanup.
                with observe() if observe else nullcontext():
                    raw = run(program, args, cwd=cwd, env=env, prompt=prompt, deadline=call.deadline, on_send=begin)
                if raw.timed_out:
                    return Reply(model, sent=sent, reason="timed-out")
                if raw.oversized:
                    return Reply(model, sent=sent, reason="cut-off")
                if cwd.is_symlink():
                    return unexpected("work")
                if entry := next(cwd.iterdir(), None):
                    return unexpected(entry.name)
                if raw.status is None:
                    return Reply(model, sent=sent, reason="launch-refused")
    except TimeoutError:
        return Reply(model, sent=sent, reason="timed-out", code="home-busy" if not sent else None)
    except OSError:
        return Reply(model, sent=sent, reason="launch-refused")
    try:
        reply = decode(model, raw)
        if not reply.reason:
            if raw.status:
                return Reply(model, sent=True, reason="lost")
            reply.text.encode("utf-8")
            if call.secrets:
                reply.text = call.secrets.clean(reply.text)
        return reply
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError, RecursionError):
        return Reply(model, sent=True, reason="unknown")


def unexpected_file(home: Path, *, codex: bool) -> str | None:
    """Use the same file checks before preview and under the launch lock."""
    return next(unexpected_files(home, codex=codex), None)


def unexpected_files(home: Path, *, codex: bool) -> Iterator[str]:
    root = home / (".codex" if codex else ".gemini")
    if root.is_symlink():
        yield root.name
        return
    if codex:
        for name in (".env", "config.toml", "hooks.json", "AGENTS.md", "AGENTS.override.md"):
            if (root / name).exists():
                yield f".codex/{name}"
    else:
        for problem in _agy_config(root):
            yield f".gemini/{problem}"


def _agy_config(root: Path) -> Iterator[str]:
    """Allow inert first-run preferences and empty MCP configuration."""
    for name in ("config/hooks.json", "config/mcp_config.json", "antigravity-cli/settings.json"):
        path = root / name
        if path.parent.is_symlink() or path.is_symlink():
            yield name
            continue
        if not path.exists():
            continue
        if name.endswith("hooks.json") or not path.is_file():
            yield name
            continue
        try:
            settings = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
        except (OSError, ValueError, RecursionError):
            yield name
            continue
        if name.endswith("mcp_config.json"):
            if settings not in ({}, {"mcpServers": {}}):
                yield name
        elif (not isinstance(settings, dict) or settings.get("modelProvider", "") != ""
              or settings.get("useG1Credits", False) is not False
              or settings.keys() - {"$schema", "modelProvider", "useG1Credits", "historySize",
                                    "colorScheme", "showTips", "showFeedbackSurvey"}):
            yield name


def _unique(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def events(data: bytes) -> list[dict]:
    """Do not let a second JSON field overwrite evidence of a tool call."""
    rows = [json.loads(line.decode(), object_pairs_hook=_unique) for line in data.splitlines()]
    if not all(isinstance(row, dict) for row in rows):
        raise ValueError
    return rows


def answer(model: str, text: str, usage: dict, *, cached: str, thinking: str) -> Reply:
    from .prices import count
    from .transport import Reply

    total, output = count(usage, "input_tokens"), count(usage, "output_tokens")
    read, reasoning = count(usage, cached), count(usage, thinking)
    written = count(usage, "cache_write_input_tokens", 0)
    if (not isinstance(text, str) or read + written > total or reasoning > output
            or count(usage, "total_tokens", total + output) != total + output):
        raise ValueError
    counts = dict(input_tokens=total - read - written, cache_read_input_tokens=read,
                  cache_creation_input_tokens=written, output_tokens=output)
    return Reply(model, sent=True, text=text, usage=counts, reasoning=reasoning)
