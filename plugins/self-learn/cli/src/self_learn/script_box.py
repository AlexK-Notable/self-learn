"""S-261: the container a skill helper script runs in (Linux, bubblewrap).

The owner's rule for helper scripts is "nothing that can delete data from my
computer or my backups, and nothing that starts long running processes", with
no network. Three reviews showed that reading a script cannot enforce it, so
this module does, at the moment one runs. Inside the container there is

- no network;
- a read-only view of ``/usr`` and of the paths the caller named, nothing else;
- one writable folder, made for this run, with a size limit;
- a time limit, after which (or at a normal end) nothing it started is alive.

These are common-sense guards around scripts the owner's own agents write, not
a prison for hostile ones (his words, 2026-12-24: "Common sense guards should
be enough"). When any part of the setup fails the script does not run, and
:class:`NotRun` says why. Deciding WHICH bytes may run is ``skill_scripts``'
work; this module runs the bytes it is given.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import signal
import stat
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .primitives import names, procs

DEFAULT_TIMEOUT = 60.0
MAX_TIMEOUT = 600.0
PRINTED_LIMIT = 64 * 1024 * 1024
OUTPUT_BYTES = 256 * 1024 * 1024
OUTPUT_ENTRIES = 10_000
KEEP_DAYS = 14
OUTPUT_DIR = "script-output"
PRIVATE_DIR = "script-runs"
#: Where the checked bytes appear inside. No caller path can collide: `/run`
#: is refused as a readable path (`premises.credential_path_problem`).
INSIDE_SCRIPT = "/run/self-learn-script"

_MEMORY_KIB = 4 * 1024 * 1024
_FILE_KIB = 32 * 1024
_PROCESSES = 64
_BWRAP = ("/usr/bin/bwrap", "/bin/bwrap")
#: `-u`: what a script printed is passed on even when it is stopped.
_INTERPRETER = {"bash": ("bash", "--noprofile", "--norc"), "python": ("python3", "-I", "-B", "-u")}
_HELP = "https://code.claude.com/docs/en/sandbox-troubleshooting"

# Limits first, then the container. File descriptors, not options, carry the
# script and the status report.
_OUTER = ('ulimit -c 0 && ulimit -f "$1" && ulimit -v "$2" || exit 125; '
          'exec 8>"$3" 7<"$4" || exit 125; shift 4; exec "$@"')
# Counted inside the container's own user namespace, so the person's other
# processes do not use it up.
_INNER = 'ulimit -u "$1" || { echo "could not set the process limit" >&2; exit 125; }; shift; exec "$@"'


class NotRun(ValueError):
    """The script was not started. The message is a sentence for a person."""


@dataclass(frozen=True)
class Finished:
    returncode: int
    stdout: bytes
    stderr: bytes
    #: The run's output folder when it holds files, else None (removed).
    output: Path | None
    #: Why the runner stopped the script, or None when it ended by itself.
    stopped: str | None = None


# ------------------------------------------------------------- can it run here


def platform_problem() -> str | None:
    """Why no helper script can run on this kind of machine, or None."""
    if sys.platform == "win32":
        return ("helper scripts do not run on Windows: nothing here can keep a script off the network and away "
                "from your files. Follow the skill's written steps, or use self-learn inside WSL2")
    if sys.platform != "linux":
        return (f"helper scripts do not run on {'macOS' if sys.platform == 'darwin' else sys.platform}: self-learn "
                "can contain a script only on Linux. Follow the skill's written steps")
    return None


def _bwrap() -> str:
    """bubblewrap from the system folders, never from the caller's PATH."""
    for path in _BWRAP:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    raise NotRun("bubblewrap is not installed, and helper scripts run only inside it. Install the package "
                 "`bubblewrap` (0.8.0 or later), or follow the skill's written steps")


def missing() -> str | None:
    """What this machine plainly lacks, or None. Starts and writes nothing,
    for `doctor`; only :func:`check` finds out whether a container works."""
    if (problem := platform_problem()) is not None:
        return problem
    try:
        _bwrap()
    except NotRun as exc:
        return str(exc)
    return None


def _why_not_started(stderr: str) -> str:
    line = next((text.strip() for text in stderr.splitlines() if text.strip()), "no message")
    if "nknown option" in line:
        return f"this bubblewrap is too old; 0.8.0 or later is needed ({line})"
    if re.search(r"namespace|uid map|gid map|RTM_NEWADDR|max_user_namespaces|not permitted|[Pp]ermission denied", line):
        return (f"this system does not let bubblewrap start a container ({line}). On Ubuntu 24.04 it needs an "
                f"AppArmor profile, see {_HELP}; inside another sandbox it cannot start")
    return f"the container did not start ({line})"


# --------------------------------------------------------------- what it may read


def _within(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def readable(home: Path, paths: Iterable[str]) -> list[tuple[str, str]]:
    """``(path inside, real path)`` for each path the caller named, or
    :class:`NotRun`. Both the path as typed and the real one behind it are
    judged, so a link cannot rename a refused place."""
    from . import premises

    ledger, person = ({os.path.abspath(place), os.path.realpath(place)} for place in (Path(home).expanduser(), os.path.expanduser("~")))
    mounts: list[tuple[str, str]] = []
    for typed in paths:
        def refuse(why: str) -> NotRun:
            return NotRun(f"--read {typed} is refused: {why}")

        if not typed or "\0" in typed:
            raise refuse("it is not a path")
        full = os.path.join(os.getcwd(), os.path.expanduser(typed))
        real = os.path.realpath(full)
        named = os.path.normpath(full)
        if named.startswith("//"):
            named = named[1:]
        if os.path.realpath(named) != real:
            named = real  # `link/..` means another folder than it spells
        try:
            mode = os.stat(real).st_mode
        except OSError as exc:
            raise refuse(exc.strerror or "it cannot be read") from exc
        if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
            raise refuse("only an ordinary file or folder can be named")
        if all(_within(path, "/sys") for path in (named, real)):
            mounts.append(("/sys", "/sys"))  # its entries are links to each other
            continue
        for path in dict.fromkeys((named, real)):
            if any(_within(path, place) for place in ledger):
                raise refuse("self-learn's own ledger is not shown to scripts; copy the file elsewhere first")
            if (problem := premises.credential_path_problem(path)) is not None:
                raise refuse(problem.replace("are never probed", "are never shown to scripts"))
            if any(_within(place, path) for place in (*ledger, *person)):
                raise refuse("it holds your whole home folder or self-learn's ledger; name the folder or file the script needs")
        mounts.append((named, real))
        if named != real:
            mounts.append((real, real))
    return list(dict.fromkeys(mounts))


def _unseen(words: Sequence[str], mounts: Sequence[tuple[str, str]]) -> list[str]:
    """Arguments that name an existing path the script will not find."""
    shown = [inside for inside, _real in mounts] + ["/usr", "/bin", "/sbin", "/lib", "/lib64"]
    return [word for word in words if word and "\0" not in word and not word.startswith("-")
            and os.path.lexists(word) and not any(_within(os.path.abspath(word), place) for place in shown)]


# ----------------------------------------------------------------- the output folder


def _over_limit(folder: Path) -> str | None:
    """Why the output folder has grown too large, or None. Runs beside the
    script, so an entry may vanish between two reads."""
    count = size = 0
    unread: list[OSError] = []
    try:
        for place, folders, files in os.walk(folder, onerror=unread.append):
            for name in (*folders, *files):
                count += 1
                if count > OUTPUT_ENTRIES:
                    return f"it made more than {OUTPUT_ENTRIES} files"
                try:
                    size += os.lstat(os.path.join(place, name)).st_blocks * 512
                except FileNotFoundError:
                    continue
                if size > OUTPUT_BYTES:
                    return f"it wrote more than {OUTPUT_BYTES // 2**20} MB of files"
    except OSError as exc:
        unread.append(exc)
    trouble = next((exc for exc in unread if not isinstance(exc, (FileNotFoundError, NotADirectoryError))), None)
    return f"its output folder could not be checked ({trouble.strerror})" if trouble is not None else None


def _tidy(folder: Path) -> int:
    """Leave only ordinary files (0600) and folders (0700) in *folder*, and
    answer how many files there are. A script can leave a link to any path, or
    a pipe that blocks its reader. Only called when nothing of the run is alive."""
    kept = 0
    os.chmod(folder, 0o700)
    for place, folders, files in os.walk(folder):
        for name in (*folders, *files):
            path = os.path.join(place, name)
            mode = os.lstat(path).st_mode
            if stat.S_ISDIR(mode):
                os.chmod(path, 0o700)  # before the walk opens it
            elif stat.S_ISREG(mode):
                os.chmod(path, 0o600)
                kept += 1
            else:
                os.unlink(path)
    return kept


def _remove(folder: Path) -> bool:
    """Whether *folder* is gone. What cannot be removed now, :func:`prune`
    tries again every day."""
    try:
        _tidy(folder)
        shutil.rmtree(folder)
        return True
    except (OSError, RecursionError) as exc:
        print(f"self-learn: could not remove the script folder {folder}: {exc}", file=sys.stderr)
        return False


def prune(cache: Path, *, now: float | None = None) -> int:
    """Remove run folders older than :data:`KEEP_DAYS` days. Their age is the
    change time, which a script cannot set."""
    before = (time.time() if now is None else now) - KEEP_DAYS * 86400
    removed = 0
    for parent in (OUTPUT_DIR, PRIVATE_DIR):
        try:
            folders = [Path(entry.path) for entry in os.scandir(Path(cache) / parent)
                       if entry.is_dir(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_ctime < before]
        except OSError:
            continue
        removed += sum(_remove(folder) for folder in folders)
    return removed


# ------------------------------------------------------------------- one run


def _reports(status: Path) -> dict:
    """bubblewrap's status lines, merged; the script cannot write there."""
    found: dict = {}
    try:
        for line in status.read_text(encoding="utf-8").splitlines():
            found.update(json.loads(line))
    except (OSError, ValueError):
        pass
    return found


def _alive(pid: int, namespace: object) -> bool:
    """Whether *pid* is still the first process of that container. A number
    can be reused, so its namespace is compared. A zombie is the end: the
    kernel makes it one only after every other process in there is gone."""
    try:
        if os.stat(f"/proc/{pid}/ns/pid").st_ino != namespace:
            return False
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace").rpartition(")")[2].split()[0] not in "ZX"
    except (FileNotFoundError, ProcessLookupError):
        return False


def _end(status: Path) -> None:
    """Return only when every process of the container is gone.

    bubblewrap ends the container when it exits or is killed, a moment after
    the runner sees it go. The container's first process is killed here as
    well, so the promise does not rest on a setting inside the container; the
    kernel then ends all the others with it."""
    report = _reports(status)
    pid, namespace = report.get("child-pid"), report.get("pid-namespace")
    if not isinstance(pid, int):
        return
    deadline = time.monotonic() + 10
    while _alive(pid, namespace):
        if time.monotonic() > deadline:
            raise OSError(f"process {pid} of the helper script could not be stopped")
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            return
        time.sleep(0.005)


def _printed(exc: procs.BoundedTimeout | procs.OutputLimitExceeded | procs.BoundedStopped) -> tuple[bytes, bytes]:
    return exc.output or b"", exc.stderr or b""


def _limit(which: int, wanted: int, unit: int = 1024) -> str:
    """*wanted*, or the hard limit already in force when that is lower."""
    import resource

    hard = resource.getrlimit(which)[1]
    return str(wanted if hard == resource.RLIM_INFINITY else min(wanted, hard // unit))


def _arguments(bwrap: str, mounts: Sequence[tuple[str, str]], output: Path, workdir: str) -> list[str]:
    """The container. Later mounts lie over earlier ones."""
    argv = [bwrap, "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent", "--new-session",
            "--clearenv", "--json-status-fd", "8", "--ro-bind", "/usr", "/usr"]
    for path in ("/bin", "/sbin", "/lib", "/lib64"):
        if os.path.islink(path):
            argv += ["--symlink", os.readlink(path), path]
        elif os.path.isdir(path):
            argv += ["--ro-bind", path, path]
    for path in ("/etc/ld.so.cache", "/etc/alternatives", "/etc/localtime"):
        argv += ["--ro-bind-try", path, path]
    size = str(64 * 1024 * 1024)
    argv += ["--proc", "/proc", "--dev", "/dev", "--size", size, "--tmpfs", "/dev/shm", "--size", size, "--tmpfs", "/tmp"]
    # The caller's folder exists inside, empty unless a mount below fills it,
    # so that relative names mean what they mean to the caller.
    argv += ["--dir", workdir]
    for inside, real in mounts:
        argv += ["--ro-bind", real, inside]
    argv += ["--bind", str(output), str(output), "--ro-bind-data", "7", INSIDE_SCRIPT]
    for name, value in (("PATH", "/usr/bin:/bin"), ("HOME", "/tmp"), ("LANG", "C.UTF-8"), ("OUT", str(output))):
        argv += ["--setenv", name, value]
    # `--dev` is a memory file system of its own, without a size: close it.
    return [*argv, "--chdir", workdir, "--remount-ro", "/dev", "--remount-ro", "/"]


def run(home: Path | str, label: str, language: str, data: bytes, words: Sequence[str], *,
        reads: Iterable[str] = (), timeout: float = DEFAULT_TIMEOUT,
        say: Callable[[str], object] = lambda _line: None) -> Finished:
    """Run *data* in the container. *say* receives a note for the caller
    before the start. Raises :class:`NotRun` when nothing was started."""
    from . import worker

    if (problem := platform_problem()) is not None:
        raise NotRun(problem)
    if not 0 < timeout <= MAX_TIMEOUT:
        raise NotRun(f"--timeout must be more than 0 and at most {MAX_TIMEOUT:g} seconds")
    import resource  # POSIX only, like everything from here on

    bwrap = _bwrap()
    mounts = readable(Path(home), reads)
    if hidden := _unseen(words, mounts):
        say(f"the script cannot see {', '.join(hidden)}: name it with --read before the script's name")
    workdir = os.getcwd() if mounts else "/tmp"

    cache = Path(os.path.realpath(worker.cache_dir(Path(home))))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = cache / OUTPUT_DIR / f"{label}-{stamp}-{secrets.token_hex(3)}"
    private = cache / PRIVATE_DIR / secrets.token_hex(16)
    for folder in (output, private):
        folder.parent.mkdir(mode=0o700, exist_ok=True)
        folder.mkdir(mode=0o700)
    status = private / "status"
    stopped: str | None = None
    finished = None
    printed = (b"", b"")
    kept = 0
    gone = True
    try:
        with open(private / "script", "xb") as fh:
            fh.write(data)
        argv = ["/bin/bash", "--noprofile", "--norc", "-c", _OUTER, "bash",
                _limit(resource.RLIMIT_FSIZE, _FILE_KIB), _limit(resource.RLIMIT_AS, _MEMORY_KIB),
                str(status), str(private / "script"),
                *_arguments(bwrap, mounts, output, workdir), "--",
                "bash", "--noprofile", "--norc", "-c", _INNER, "bash", _limit(resource.RLIMIT_NPROC, _PROCESSES, 1),
                *_INTERPRETER[language], INSIDE_SCRIPT, *words]
        full = None
        gone = False
        try:
            # A clean environment for bubblewrap itself: the script can read
            # it in /proc/1/environ, whatever --clearenv does.
            finished = procs.run_bounded(argv, timeout=timeout, env={"PATH": "/usr/bin:/bin"}, cwd="/", binary=True,
                                         max_output_bytes=PRINTED_LIMIT, watch=lambda: _over_limit(output))
        except procs.BoundedTimeout as exc:
            stopped, printed = f"it ran longer than {timeout:g} s", _printed(exc)
        except procs.OutputLimitExceeded as exc:
            stopped, printed = f"it printed more than {PRINTED_LIMIT // 2**20} MB", _printed(exc)
        except procs.BoundedStopped as exc:
            stopped, printed = str(exc), _printed(exc)
            full = stopped
        except (OSError, ValueError) as exc:
            raise NotRun(f"the container could not be started: {exc}") from exc
        finally:
            _end(status)
            gone = True
        if finished is not None:
            if "exit-code" not in _reports(status):
                raise NotRun(_why_not_started(finished.stderr.decode("utf-8", "replace")))
            printed = (finished.stdout, finished.stderr)
        if full is None and (full := _over_limit(output)) is not None:
            stopped = full
        if full is None:
            kept = _tidy(output)
    finally:
        if gone:  # else a process of the run may still write there; `prune` removes both
            if not kept:
                _remove(output)
            _remove(private)
    return Finished(finished.returncode if finished is not None and stopped is None else 124,
                    *printed, output if kept else None, stopped)


#: Asks whether there is a network besides the container's own loopback, and
#: whether it could write where nothing may. It changes nothing anywhere.
_PROBE = b"""#!/bin/bash
if [ "$(grep -c : /proc/net/dev)" != 1 ]; then echo connected; fi
if [ -w /usr ] || [ -w / ] || [ -w /dev ]; then echo writable; fi
echo ran
"""


def check(home: Path | str) -> str | None:
    """Run one harmless script in the container: None when helper scripts can
    run here and are contained, else why not."""
    try:
        done = run(home, "self-check", "bash", _PROBE, (), timeout=20)
    except NotRun as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001 -- a health view says what went wrong, never raises
        return f"the check could not be completed ({type(exc).__name__}: {exc})"
    lines = done.stdout.decode("utf-8", "replace").splitlines()
    if done.stopped or lines[-1:] != ["ran"]:
        return f"the check script did not finish ({done.stopped or 'no output'})"
    if "connected" in lines or "writable" in lines:
        return "the container did not hold: the check script saw a network or a folder it could write to"
    return None
