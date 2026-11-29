"""The ``git-file`` premise probe on native Windows (S-NEXT-w15-gaps).

Imported only inside ``os.name == "nt"`` branches of :mod:`premises`
(``_probe_git_file`` and ``_check_argv``); Linux never loads it.

A ``git-file`` probe reads a file as committed at ``HEAD`` of a
repository. On Windows the repository path goes through the rules every
other file-reading probe already obeys there, in this order, before git
runs:

1. the drive classification and the link walk
   (:func:`premises._windows_local_problem`): a network (UNC) path, a
   device path, a path off a drive letter, a network or ``subst``-onto-a-
   share drive, and a link on the way that leads off this machine are
   refused before anything is opened or resolved;
2. the home check (a ``~\\`` or ``~/`` repository with the profile folder
   gone is ``unavailable``, never "no such file");
3. the link refusal at the repository root: a repository folder that is
   itself a junction or symbolic link is refused (name the folder it points
   to), the rule the skills root and a host's own entry follow;
4. the resolved path against the Windows credential rules and the
   caller's read fence (:func:`premises._resolved_problem`).

git is then run the way the rest of the Windows port runs it: through the
bounded process interface (``procs.run_bounded`` via the probe's runner),
``git.exe`` named explicitly so the PATH search never picks a ``git.cmd``
or ``git.bat`` shim (the process backend refuses those anyway), found on
PATH only and never in the current folder, ``-C <repo>`` with
``--literal-pathspecs``, never a shell. The three commands share one
probe bound, as on Linux, and every argv passes :func:`check_argv` before
any runner sees it. The path inside the repository stays repository-
relative with ``/``, as git stores it.
"""

from __future__ import annotations

import ntpath
import os
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from . import premises as P
from .primitives import fsops, procs

GIT_EXE = "git.exe"
#: Linux's prefix (``premises._GIT_PREFIX``) with ``--literal-pathspecs``
#: before ``-C``: the Windows port's git readers never let a name glob.
PREFIX = ("--no-pager", "--no-optional-locks", "--literal-pathspecs", "-c", "core.fsmonitor=false", "-C")


def resolve_argv(repo: str, path: str) -> list[str]:
    return [GIT_EXE, *PREFIX, repo, "rev-parse", "--verify", "--quiet", f"HEAD:{path}"]


def size_argv(repo: str, oid: str) -> list[str]:
    return [GIT_EXE, *PREFIX, repo, "cat-file", "-s", oid]


def blob_argv(repo: str, oid: str) -> list[str]:
    return [GIT_EXE, *PREFIX, repo, "cat-file", "blob", oid]


def repo_problem(repo: str) -> str | None:
    """Why *repo* may not be named to git here, or ``None``: a drive-rooted
    path (never ``\\\\?\\``, a share or a device) whose every component
    Windows opens as typed, outside every credential location."""
    if not isinstance(repo, str) or not repo.isprintable() or not P._WINDOWS_DRIVE_RE.match(repo):
        return "the repository must be a drive path"
    native = P._windows_native_problem(repo, "the repository")
    if native is not None:
        return native
    return P._windows_credential_problem(repo, reads_content=True)


def inside_problem(path: str) -> str | None:
    """Why *path* (inside the repository) is not one git names, or
    ``None``: :func:`premises._repo_relative_problem` (relative, no ``.``,
    ``..`` or empty segment, not a credential location), and no backslash,
    which git reads as part of a name, never a separator, so it could hide
    a ``..`` from the segment rule."""
    if isinstance(path, str) and "\\" in path:
        return f"the path inside the repository must use / between folders, as git stores it (got {path!r})"
    return P._repo_relative_problem(path, "the path inside the repository")


def check_argv(args: Sequence[str]) -> None:
    """The Windows gate (``premises._check_argv`` on Windows): the only
    argv any probe runner may receive here is one of the three git shapes
    above. Raises :class:`premises.ProbeRefused` for anything else."""
    args = list(args)
    program = args[0] if args else None
    ok = False
    if program == GIT_EXE and len(args) >= 9 and tuple(args[1:7]) == PREFIX:
        repo, tail = args[7], args[8:]
        if repo_problem(repo) is None:
            if len(tail) == 4 and tail[:3] == ["rev-parse", "--verify", "--quiet"]:
                inside = tail[3][len("HEAD:"):]
                ok = tail[3].startswith("HEAD:") and inside_problem(inside) is None
            elif len(tail) == 3 and tail[0] == "cat-file" and tail[1] in ("-s", "blob"):
                ok = bool(P._OID_RE.match(tail[2]))
    if not ok:
        raise P.ProbeRefused(
            f"{program!r} argv is not a probe command on Windows (only {GIT_EXE}'s read-only "
            f"rev-parse and cat-file shapes run here): {args!r}"
        )


def child_env(env: "P.ProbeEnv") -> dict[str, str]:
    """:func:`premises._child_env` for ``git.exe``: nothing else inherited,
    plus the system folder variables a Windows program expects
    (``SYSTEMROOT``, ``WINDIR``) when they name a drive path."""
    out = {k: v for k, v in P._child_env(env).items() if k != "XDG_RUNTIME_DIR"}
    for key in ("SYSTEMROOT", "WINDIR"):
        value = os.environ.get(key)
        if value and value.isprintable() and P._WINDOWS_DRIVE_RE.match(value):
            out[key] = value
    return out


def git_step(argv: list[str], env: "P.ProbeEnv", deadline: float) -> "P.CommandResult | P._Unavailable":
    """Gate, then run one git command with what is left of the probe's
    bound (:func:`premises._run_command`'s answers, Windows' errors)."""
    check_argv(argv)
    left = min(env.bounded_timeout(), deadline - time.monotonic())
    if left <= 0:
        return P._Unavailable("timed out")
    try:
        result = env.runner(list(argv), child_env(env), left)
    except subprocess.TimeoutExpired:
        return P._Unavailable("timed out")
    except procs.OutputLimitExceeded:
        return P._Unavailable("output too large")
    except FileNotFoundError:
        return P._Unavailable(f"{GIT_EXE} is not installed (Git for Windows is not on PATH)")
    except OSError as exc:
        return P._Unavailable(f"{GIT_EXE} could not run ({type(exc).__name__})")
    if len(result.stdout) > P.READ_LIMIT:
        return P._Unavailable("output too large")
    return result


def default_runner(argv: list[str], env: dict[str, str], timeout: float) -> "P.CommandResult":
    """``premises.default_runner`` on Windows: the bounded process
    interface with no ``/`` folder to start in (``-C`` names git's folder)
    and the output capped just past :data:`premises.READ_LIMIT`."""
    proc = procs.run_bounded(argv, timeout=timeout, env=env, binary=True,
                             max_output_bytes=P.READ_LIMIT + 1)
    return P.CommandResult(proc.returncode, proc.stdout or b"", proc.stderr or b"")


def _repository(raw: str, env: "P.ProbeEnv") -> str | P._Unavailable:
    """The checked, resolved repository folder for a probe's ``repo``."""
    expanded = ntpath.normpath(P._expand(raw, env.home))
    remote = P._windows_local_problem(expanded)
    if remote is not None:
        return P._Unavailable(f"refused: {remote}")
    home = P._home_problem(raw, env)
    if home is not None:
        return home
    try:
        linked = fsops.is_link(Path(expanded))
    except FileNotFoundError:
        linked = False
    except OSError as exc:
        return P._Unavailable(f"cannot inspect the repository folder ({type(exc).__name__})")
    if linked:
        return P._Unavailable(
            "refused: the repository folder is a junction or symbolic link; name the folder it points to"
        )
    try:
        real = P._windows_strip_long(os.path.realpath(expanded))
    except (OSError, ValueError) as exc:
        return P._Unavailable(f"cannot resolve the repository path ({type(exc).__name__})")
    refused = P._resolved_problem(real, reads_content=True, env=env)
    if refused is not None:
        return refused
    if not os.path.isdir(real):
        return P._Unavailable("the repository path is not a directory")
    problem = repo_problem(real)
    if problem is not None:
        return P._Unavailable(f"refused: {problem}")
    return real


def probe_git_file(probe: Mapping, env: "P.ProbeEnv") -> "str | P._Unavailable":
    """``premises._probe_git_file`` on Windows: the same three commands
    under one bound and the same answers, after the repository rules in
    the module docstring."""
    deadline = time.monotonic() + env.bounded_timeout()
    inside = inside_problem(str(probe["path"]))
    if inside is not None:
        return P._Unavailable(f"refused: {inside}")
    repo = _repository(str(probe["repo"]), env)
    if isinstance(repo, P._Unavailable):
        return repo
    resolved = git_step(resolve_argv(repo, str(probe["path"])), env, deadline)
    if isinstance(resolved, P._Unavailable):
        return resolved
    if resolved.returncode == 1:
        return P._Unavailable("the file is not in HEAD")
    if resolved.returncode != 0:
        return P._Unavailable(f"git rev-parse exited {resolved.returncode}")
    oid = resolved.stdout.decode("ascii", errors="replace").strip()
    if not P._OID_RE.match(oid):
        return P._Unavailable("git rev-parse printed something other than an object id")
    sized = git_step(size_argv(repo, oid), env, deadline)
    if isinstance(sized, P._Unavailable):
        return sized
    if sized.returncode != 0:
        return P._Unavailable(f"git cat-file -s exited {sized.returncode}")
    size = sized.stdout.decode("ascii", errors="replace").strip()
    if not size.isdigit():
        return P._Unavailable("git cat-file -s printed something other than a size")
    if int(size) > P.READ_LIMIT:
        return P._Unavailable("file larger than the read limit")
    blob = git_step(blob_argv(repo, oid), env, deadline)
    if isinstance(blob, P._Unavailable):
        return blob
    if blob.returncode != 0:
        return P._Unavailable(f"git cat-file blob exited {blob.returncode} (not a file?)")
    if len(blob.stdout) > P.READ_LIMIT:
        return P._Unavailable("file larger than the read limit")
    return P._match_bytes(blob.stdout, probe)
