# Shared building blocks (`primitives/`)

Small, dull, important things that many parts of self-learn need and
that must behave the same everywhere: writing a file so a crash cannot
leave half of it, taking a lock, running another program with a time
limit, reading a timestamp. Each is defined here once.

The rule this folder exists to keep: there is **one** way to do each of
these. Two modules that each carry their own atomic write or their
own lock will sooner or later disagree in a corner case, so nothing
outside this folder writes its own.

It is also where Linux and Windows part ways. A module such as `locks.py`
is the interface the rest of the code uses; `_locks_posix.py` and
`_locks_windows.py` are the two implementations behind it. Code outside
this folder imports the interface and never asks which system it is on.

## What is here

| Module | What it gives the rest of the code |
|---|---|
| `fsops.py` | Writing a file all at once or not at all, and files only the owner can read |
| `locks.py` | Locks, so two writers never change the ledger at the same moment |
| `procs.py` | Running another program with a time limit, and ending it for certain when the limit passes |
| `names.py` | How names, folders and paths are spelled on this system |
| `links.py` | The entry that installs a skill or command (a symlink on Linux, a junction on Windows) |
| `supervisor.py` | The service manager that keeps the background host running: systemd on Linux, Task Scheduler on Windows |
| `chrono.py` | One clock and one timestamp parser |
| `yamlio.py` | One way to read and write YAML without disturbing what is already in the file |
| `text.py` | One matcher for a `## Heading` line |
| `truncate.py` | One "keep the newest part" trim for log files |
| `capabilities.py` | What this Windows machine can do, so a missing optional piece switches a feature off instead of crashing |

Files whose names start with an underscore are the per-system halves
(`_fsops_posix.py`, `_fsops_windows.py`, `_procs_posix.py`,
`_procs_windows.py`, `_names_*.py`, `_links_*.py`, `_locks_*.py`,
`_supervisor_systemd.py`, `_supervisor_tasks.py`), plus
`_capture_windows.py` for the ledger on NTFS and `_detached.py` for the
result types of starting a detached program.

## Where the design is written down

`docs/windows.md` compares the two systems feature by feature.
