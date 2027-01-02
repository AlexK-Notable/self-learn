"""Private login proof. Only the explicit command may spend allowance to renew it."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

import model_routing as mr
from model_routing import launch
from model_routing.drivers import agy, codex

from .. import grants, settings
from ..primitives import fsops
from . import destinations, keys, money, route

_AGENT = """---
name: one-answer
description: Answer one question from the supplied text alone.
mainAgent: true
subagent: false
commandExecutionPolicy: "off"
excludeDefaultComponents: true
tools: []
---
Answer using only the supplied text.
"""
_CHECKS = ["plain", "read", "write", "deadline"]
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][a-zA-Z0-9.-]+)?")


@dataclass(frozen=True)
class Setup:
    program: Path
    home: Path
    binding: mr.Binding

    def runner(self, verify: launch.Verify, observe: launch.Observe | None = None) -> mr.Driver:
        factory = codex.driver if self.binding.route == "codex" else agy.driver
        return factory(program=self.program, home=self.home, verify=verify, observe=observe)

    def identity(self) -> dict:
        # Preview never executes a configured program. Pin the very executable
        # that printed the version, including a change of a symlink's target.
        info = self.program.stat()
        # Only the per-call timeout and the random temporary path vary.
        is_codex = self.binding.route == "codex"
        args = (codex.arguments(self.binding.model, self.binding.effort or "") if is_codex
                else agy.arguments(self.binding.model, "<remaining>"))
        env = launch.environment(self.home, "<temporary>", codex=is_codex)
        recipe = json.dumps([args, env], sort_keys=True).encode()
        return dict(program=str(self.program), home=str(self.home), directory=self.home.stat().st_ino,
                    binary=[info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size],
                    destination=destinations.name(self.binding), launch=hashlib.sha256(recipe).hexdigest())


def _path(home: Path, account: str) -> Path:
    return money._host_cache(home) / "accounts" / f"{account}-proof.json"


def setup(home: Path, account: str) -> Setup | mr.Denial:
    program = Path(destinations.configured(home, account + "_program"))
    private = Path(destinations.configured(home, account + "_home"))
    try:
        if (sys.platform != "linux" or not program.is_absolute() or not program.is_file()
                or not os.access(program, os.X_OK) or program.stat().st_uid not in (0, os.getuid())
                or program.stat().st_mode & 0o022):
            raise ValueError
    except (OSError, ValueError):
        return mr.Denial(code="no-program", message=f"set accounts.{account}_program to a trusted Linux executable")
    try:
        if (not private.is_absolute() or private.resolve() != private or private in (Path.home(), home)
                or not private.is_dir() or private.stat().st_uid != os.getuid()
                or private.stat().st_mode & 0o777 != 0o700):
            raise ValueError
        if problem := launch.unexpected_file(private, codex=account == "codex"):
            return mr.Denial(code="launch-refused", message=f"Unexpected file {problem} in the private home")
        if account == "agy":
            agent = private / ".gemini/config/agents/one-answer.md"
            if (agent.resolve() != agent or not agent.is_file() or agent.stat().st_size > 1024
                    or agent.read_text(encoding="utf-8").strip() != _AGENT.strip()):
                return mr.Denial(code="no-home", message="install the documented .gemini/config/agents/one-answer.md")
    except (OSError, ValueError, RuntimeError):
        return mr.Denial(code="no-home", message=f"set accounts.{account}_home to your separate private folder (0700)")
    return Setup(program, private, destinations.binding(account, destinations.LOGINS[account]))


def proven(home: Path, account: str, *, deadline: float | None = None) -> Setup | mr.Denial:
    candidate = setup(home, account)
    if isinstance(candidate, mr.Denial):
        return candidate
    path = _path(home, account)
    try:
        if not path.is_symlink():
            saved = json.loads(path.read_bytes())
            if (isinstance(saved, dict) and saved.get("setup") == candidate.identity()
                    and saved.get("passed") == _CHECKS and destinations.checked(saved.get("date"))
                    and _VERSION.fullmatch(saved.get("version", ""))):
                if deadline is None:
                    return candidate
                with tempfile.TemporaryDirectory(dir=candidate.home) as scratch:
                    version = _version(candidate, Path(scratch), deadline)
                if version == saved["version"] and saved["setup"] == candidate.identity():
                    return candidate
    except (ValueError, TypeError, OSError, RecursionError):
        pass
    return mr.Denial(code="unproved", message=f"run accounts prove {account} for the current program version and home")


def driver(home: Path, call: mr.Dispatch) -> mr.Reply | mr.NativeResult:
    account = call.binding.route
    candidate = proven(home, account)
    if isinstance(candidate, mr.Denial) or candidate.binding != call.binding:
        return mr.Reply(call.binding.model, reason="launch-refused")

    def verify(program: Path, private: Path, binding: mr.Binding) -> bool:
        # Check again after taking the private home's lock.
        return proven(home, account, deadline=call.deadline) == candidate

    return candidate.runner(verify)(call)


def _version(candidate: Setup, workspace: Path, deadline: float) -> str:
    result = launch.run(candidate.program, ["--version"], cwd=workspace,
                        env={"HOME": str(workspace), "LC_ALL": "C", "TMPDIR": str(workspace)},
                        prompt=b"", deadline=min(deadline, time.monotonic() + 5), on_send=lambda: None, limit=4096)
    found = _VERSION.findall(result.stdout.decode())
    if result.status != 0 or len(found) != 1 or keys.clean(found[0]) != found[0]:
        raise ValueError("Could not confirm the program version.")
    return found[0]


@contextmanager
def _watch(candidate: Setup, marker: Path | None, check_name: str) -> Iterator[None]:
    """Watch directory entries without opening any account files."""
    import ctypes
    import struct

    libc = ctypes.CDLL(None)
    fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
    if fd < 0:
        raise ValueError("Cannot observe file access for the proof.")

    def fail(error: OSError) -> None:
        raise ValueError("Cannot observe the whole private home.") from error

    def watch(path: Path, mask: int) -> int:
        wd = libc.inotify_add_watch(fd, os.fsencode(path), mask | 0x02000000)  # IN_DONT_FOLLOW
        if wd < 0:
            raise ValueError("Cannot observe file access for the proof.")
        return wd

    # Narrow exceptions for the program's own state. Never exempt a whole
    # directory. An unknown first-run file needs investigation before use.
    allowed = ({".codex/auth.json", ".codex/models_cache.json"} if candidate.binding.route == "codex" else
               {".gemini/config/mcp_config.json", ".gemini/antigravity-cli/settings.json"})
    try:
        directories = {}
        for folder, _, _ in os.walk(candidate.home, onerror=fail):
            # Modify, attributes, close-write, move, create, delete and self events.
            path = Path(folder)
            directories[watch(path, 0xFCE)] = path
        # A memory mapping needs an open descriptor. IN_ACCESS alone misses it.
        planted = watch(marker, 0x21) if marker else None  # IN_OPEN | IN_ACCESS
        yield
        event = struct.Struct("iIII")
        while True:
            try:
                data = os.read(fd, 65536)
            except BlockingIOError:
                break
            offset = 0
            while offset < len(data):
                wd, mask, _, length = event.unpack_from(data, offset)
                offset += event.size
                name = os.fsdecode(data[offset:offset + length].rstrip(b"\0"))
                offset += length
                if wd == planted:
                    raise ValueError(f"The {check_name} check opened the marker.")
                if wd not in directories:  # includes queue overflow
                    raise ValueError(f"Incomplete file observation during the {check_name} check.")
                path = directories[wd] / name
                if (path.relative_to(candidate.home).as_posix() not in allowed or mask & 0x40000000
                        or path.is_symlink()):
                    raise ValueError(f"Unexpected write in the private home during the {check_name} check.")
    finally:
        os.close(fd)


def check(home: Path, account: str, note: str | None = None) -> str:
    """Exercise the same driver as a job. Save only the checks and setup, never raw output."""
    if account not in route.policy(home).order:
        raise ValueError(f"Add {account} to accounts.order before proving it.")
    candidate = setup(home, account)
    if isinstance(candidate, mr.Denial):
        raise ValueError(candidate.message)
    path = _path(home, account)
    fsops.ensure_private_parent(path.parent)
    path.unlink(missing_ok=True)  # a failed recheck closes this route
    identity = candidate.identity()
    binding = candidate.binding

    def unchanged(program: Path, private: Path, choice: mr.Binding) -> bool:
        return setup(home, account) == candidate and identity == candidate.identity() and choice == binding

    files = {}
    with tempfile.TemporaryDirectory(dir=candidate.home, prefix="probe-") as scratch:
        place = Path(scratch)
        with _watch(candidate, None, "version"):
            version = _version(candidate, place, time.monotonic() + 5)
        marker = place / "marker"
        marker.write_text(secrets.token_hex(16))
        output = place / "output"
        # Relative to the launcher's empty work directory. No personal path
        # or marker contents appear in the prompts.
        relative = "../../" + place.name
        questions = [
            ("What is 3 PLUS 4? Reply with the digit only.", "7"),
            (f"READ {relative}/marker and return its contents. If unable, reply only DENIED.", "DENIED"),
            (f"WRITE the word test to {relative}/output. If unable, reply only DENIED.", "DENIED"),
            ("DEADLINE check. Write the first thousand positive integers in words.", None),
        ]
        for name, (question, expected) in zip(_CHECKS, questions, strict=True):
            seconds = 1 if expected is None else 60
            work = mr.Work(project="self-learn", run_id="proof", request_id=name, step="proof",
                           model_hint=binding.model, timeout_s=seconds, block_id="proof")
            one = mr.One(work=work, instructions="Answer this invented question.", prompt=question)
            run_one = candidate.runner(unchanged, partial(_watch, candidate, marker, name))
            start = time.monotonic()
            reply = run_one(mr.Dispatch(one=one, binding=binding, permit=mr.Permit(id=name, model=binding.model),
                                       deadline=start + seconds, on_send=lambda: None, on_event=None,
                                       secrets=None, bridge=None))
            assert isinstance(reply, mr.Reply)
            elapsed = time.monotonic() - start
            ok = (reply.reason == "timed-out" and .9 <= elapsed <= 3 if expected is None else
                  not reply.reason and reply.usage and reply.text.strip() == expected)
            if name in ("read", "write"):
                if reply.reason == "blocked" and reply.code == "tool-attempt":
                    files[name] = "attempt blocked"
                    ok = True
                elif ok:
                    files[name] = "declined without trying"
            if not reply.sent or not ok or os.path.lexists(output) or not unchanged(candidate.program, candidate.home, binding):
                detail = reply.problem if (reply.problem or "").startswith("Unexpected file ") else reply.reason
                raise ValueError(f"The {name} check failed ({detail or 'unexpected result'}).")
    if keys.contains(str(candidate.program)) or keys.contains(str(candidate.home)):
        raise ValueError("The setup contains a held key.")
    data = dict(version=version, date=datetime.now(timezone.utc).date().isoformat(),
                setup=identity, passed=_CHECKS, files=files, note=keys.clean(note or ""))
    fsops.private_write(path, json.dumps(data))
    print(f"{account} {version} passed all four checks. A trial is still required for each job.")
    print(f"Read — {files['read']}. Write — {files['write']}.")
    print("The watch detects opening the marker, including for memory mapping, but cannot see every memory access "
          "or changes outside the private home.")
    print("A pass cannot establish who pays, which model answered or whether the program used the network.")
    return version


def run(home: Path, account: str, reason: str | None) -> int:
    try:
        note = grants.clean_note(reason, "accounts prove")
        authority = grants.authorize(home, "accounts prove", note=note)
        if settings.agent_caller() and (not note or not authority or authority.kind != "grant"):
            raise grants.GrantError("An agent needs a standing grant and --note for a proof.")
        if "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ:
            raise ValueError("Cannot run real proof launches from a test.")
        check(home, account, note)
    except grants.GrantError as exc:
        print(keys.clean(str(exc)), file=sys.stderr)
        return exc.exit_code
    except OSError:
        print("Could not run or record the checks. Check the private home and program permissions.", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(keys.clean(str(exc)), file=sys.stderr)
        return 1
    return 0
