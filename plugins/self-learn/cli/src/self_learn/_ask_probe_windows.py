"""The ask agent's ``probe`` tool on native Windows (S-NEXT-w15-gaps).

Imported only inside ``os.name == "nt"`` branches of :mod:`ask`; Linux
never loads it, and the Linux tool (``systemctl``, ``journalctl``,
``pacman -Q``) is unchanged.

On Linux the ask agent uses ``probe`` to see whether self-learn's own units
run and what they last said. The faithful Windows counterpart is limited to
self-learn's own background pieces for this ledger, the Task Scheduler
tasks ``primitives.supervisor`` names (the host, the web UI, the tray). It
runs no program the model names and no command line at all:

- ``task status <target>``: :func:`primitives.supervisor.status` of that
  task (its state, Task Scheduler's own word for it and its last result),
  inside the probe's one time bound; a query that does not answer in time
  is ``unknown``, never a hang.
- ``task log <target>``: the last lines of that task's launcher log
  (``<cache>/supervisor/<task>.log``, where ``self-learn-supervise`` copies
  the program's own output, the Windows counterpart of the unit's journal),
  read from at most the file's last :data:`TAIL_BYTES` and cut to whole
  lines that fit the Linux probe's 8,000-character cap, newest kept.

The caller (``AskTools.probe``) applies the Linux probe's cap and secret
redaction to what this returns. Anything else is refused with one plain
sentence (:class:`ProbeRefused`) before anything is read.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from .primitives import _supervisor_tasks, supervisor

#: The Windows probe's commands, in the tool's ``enum``.
COMMANDS = ("task log", "task status")
#: The background pieces a probe may name, and the task name of each.
TARGETS = ("host", "tray", "ui")
#: What registers each piece's task (said when it is missing).
REGISTERS = {"host": "self-learn-install --register-host",
             "ui": "self-learn-install --register-desktop",
             "tray": "self-learn-install --register-desktop"}
#: ``journalctl -n 200`` on Linux.
LOG_LINES = 200
#: The most of a log's end that is read.
TAIL_BYTES = 64 * 1024

DESCRIPTION = (
    "One read-only look at self-learn's own background pieces on this Windows machine: "
    "'task status' (whether its Task Scheduler task is running, and its last result) or "
    "'task log' (the last lines of its launcher log, which holds the program's own output), "
    "with the target host, ui or tray."
)


class ProbeRefused(ValueError):
    """A probe this tool does not answer on Windows; the message is the
    one plain sentence the model is shown."""


def tool_row(schema) -> tuple[str, str, dict, str]:
    """The ``probe`` row of ``AskTools._TOOLS`` on Windows: the same name,
    arguments and handler, the Windows commands and description."""
    return ("probe", DESCRIPTION,
            schema({"command": {"type": "string", "enum": list(COMMANDS)},
                    "target": {"type": "string"}}, ("command", "target")),
            "probe")


def task_name(home: Path, target: str) -> str:
    if target == "host":
        return supervisor.host_name(home)
    if target == "ui":
        return _supervisor_tasks.ui_name(Path(home))
    return _supervisor_tasks.tray_name(Path(home))


def _check(command: object, target: object) -> tuple[str, str]:
    if not isinstance(command, str) or command not in COMMANDS:
        raise ProbeRefused(
            f"{command!r} is not something probe can answer on Windows, which has no systemctl, "
            "journalctl or pacman; here it answers 'task status' or 'task log' with host, ui or tray")
    if not isinstance(target, str) or target not in TARGETS:
        raise ProbeRefused(f"{target!r} is not one of self-learn's background pieces; "
                           f"{command} takes host, ui or tray")
    return command, target


def _status(home: Path, target: str, deadline: float) -> str:
    name = task_name(home, target)
    found = supervisor.status(name, timeout=max(0.0, deadline - time.monotonic()))
    if found.state == "missing":
        return (f"task {name}: not registered for this ledger "
                f"({REGISTERS[target]} registers it)")
    result = "none recorded" if found.last_result is None else (
        f"{found.last_result} (0x{found.last_result & 0xFFFFFFFF:08X})")
    return f"task {name}: {found.state} (Task Scheduler says {found.raw}; last result {result})"


def _tail(data: bytes, whole: bool, budget: int) -> tuple[list[str], bool]:
    """The newest whole lines of *data* (the file's end; *whole* when it is
    the whole file), at most :data:`LOG_LINES` and *budget* characters, and
    whether older lines were left out."""
    lines = data.decode("utf-8", errors="replace").replace("\r\n", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    cut = not whole
    if cut and lines:
        lines.pop(0)  # the first line read may be the end of a longer one
    kept: list[str] = []
    used = 0
    for line in reversed(lines):
        if len(kept) >= LOG_LINES or used + len(line) + 1 > budget:
            cut = True
            break
        kept.append(line)
        used += len(line) + 1
    return kept[::-1], cut


def _log(home: Path, target: str, budget: int) -> str:
    name = task_name(home, target)
    path = supervisor.state_dir(home) / f"{_supervisor_tasks.leaf(name)}.log"
    try:
        with open(path, "rb") as fh:
            size = os.fstat(fh.fileno()).st_size
            start = max(0, size - TAIL_BYTES)
            fh.seek(start)
            data = fh.read(TAIL_BYTES)
    except FileNotFoundError:
        return f"no log at {path} (the task {name} has not run with this ledger)"
    except OSError as exc:
        return f"the log at {path} could not be read ({type(exc).__name__})"
    head = f"{path}, the last lines:"
    lines, cut = _tail(data, start == 0, max(0, budget - len(head) - 64))
    if not lines:
        return f"{path} is empty"
    more = "\n(older lines left out)" if cut else ""
    return head + more + "\n" + "\n".join(lines)


def probe(home: Path, command: object, target: object, *, timeout: float,
          budget: int) -> tuple[str, str]:
    """``(what was asked, the answer)`` for one Windows probe, within
    *timeout* seconds in all; the answer's lines fit *budget* characters.
    Raises :class:`ProbeRefused` for anything else."""
    deadline = time.monotonic() + timeout
    command, target = _check(command, target)
    shown = f"{command} {target}"
    try:
        if command == "task status":
            return shown, _status(Path(home), target, deadline)
        return shown, _log(Path(home), target, budget)
    except Exception as exc:  # noqa: BLE001 -- a probe answers, it never raises
        return shown, f"could not be answered here ({type(exc).__name__})"
