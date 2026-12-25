"""Targeted staging, pinned commits, per-verb push with rebase-retry (T7).

Pins implemented (08 §1 Resolution-verbs + Push rows; §5 playbooks):

- Staging is TARGETED: ``git add -- <touched paths that still exist>``,
  never ``-A``. Deletions among a verb's touched paths are pre-staged by
  ledger_ops (``git mv`` / ``git rm``) or were untracked — see its
  docstring — so filtering to still-existing paths is exact.
- Commit: pinned message as the subject; the optional note becomes the
  commit BODY (02 §2: ``resolution_note`` → commit body).
- Push policy (the pinned retry): ``git push``; on failure try
  ``git pull --rebase --autostash`` then retry the push ONCE.
  * rebase conflict → ``git rebase --abort``, LOUD stderr message, local
    commit kept, distinct failure (:data:`EXIT_REBASE_CONFLICT`) — mirror
    of ``claude-skills-sync``'s never-auto-resolve policy.
  * any other push failure → LOUD stderr warning, local commit kept,
    :data:`EXIT_PUSH_FAILED`; ``self-learn push`` retries later.
- :func:`push_pending` is the bare ``self-learn push`` verb's behavior:
  re-attempt publishing whatever local commits exist, same retry policy.

Concurrency — TWO layers, both here so no caller can forget either:

- :func:`commit` takes ``paths``: with a pathspec, ``git commit -- <paths>``
  carries only its own files. This is the layer that closes the
  index-sweep interleave (a racing index-wide ``git commit`` absorbing
  someone else's staged work), and it is the one doing most of the work.
- :func:`commit_lock` serializes the one hazard a pathspec CANNOT survive:
  ``git pull --rebase --autostash`` (:func:`push_with_retry`'s non-FF
  fallback) rewrites the index AND the worktree out from under whoever
  else is mid-write. H-5 ("producers commit their own writes") silently
  assumed a single writer; M3 broke that by adding two BACKGROUND
  committers to the ledger — the worker (Popen-detached, kicked by every
  teach/import) and the nightly miner — alongside the foreground verbs.
  ``sentinel.hold()`` does not serialize them (it is advisory: a
  pre-existing hold returns ``owned=False`` and the caller CONTINUES), and
  ``worker.lock`` excludes worker-vs-worker only.

**The lock's scope, re-derived from a probe (audit 2026-07-16, round 3).**
The lock used to be held across the WHOLE verb including the push, which
protected nothing there (``git push`` touches no index) while the thing
that DOES rewrite the index — the rebase — ran unlocked in host repos.
Probed in a real sandbox (bare remote + third clone pushing a conflicting
edit, /tmp probe p3):

1. Inside a pathspec ``git commit`` git holds ``index.lock``, so a racing
   autostash there merely FAILS ("fatal: Cannot autostash"). Not the
   hazard.
2. The real window is between a verb's first ledger mutation (``git mv``
   / a record rewrite) and its ``commit`` — no git process holds the
   index there. A racer entering ``pull --rebase --autostash`` in that
   window stashed the staged rename; the autostash restore CONFLICTED, so
   the work was left in an orphaned stash, and the victim's pathspec
   commit then landed only half the rename: **HEAD ended with the record
   in BOTH pending/ and resolved/, `git status` clean, exit 0** — the
   record silently both pending and resolved forever, the rewrite lost.

Hence the scope implemented here: the lock covers [first mutation →
commit] (short, local, no network) and [pull --rebase --autostash →
re-push] in the repo being rebased (:func:`push_with_retry` takes it
itself, so ledger and HOST are both covered and no caller can forget).
The ordinary ``git push`` is OUTSIDE the lock.

Every git subprocess carries a ``timeout`` (:data:`GIT_LOCAL_TIMEOUT` /
:data:`GIT_NETWORK_TIMEOUT`); a timeout raises :class:`GitOpsError`
rather than hanging — before this, ``subprocess.run`` had no timeout at
all and a wedged push blocked a ``teach`` indefinitely (probed
2026-07-16: 120 s and counting).

Nothing here decides WHAT to commit — verbs.py owns sequences; this module
owns the git mechanics.
"""

from __future__ import annotations

import contextlib
from contextvars import ContextVar
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator

from . import attribution
from .primitives import fsops, locks, names, procs

__all__ = [
    "EXCLUDE_BEGIN",
    "EXCLUDE_END",
    "EXIT_GIT_FAILED",
    "head_sha",
    "EXIT_HALF_WRITTEN",
    "EXIT_PUSH_FAILED",
    "EXIT_REBASE_CONFLICT",
    "COMMIT_LOCK_TIMEOUT",
    "GIT_LOCAL_TIMEOUT",
    "GIT_NETWORK_TIMEOUT",
    "GitOpsError",
    "HalfWrittenError",
    "PushResult",
    "check_ignore",
    "commit",
    "commit_lock",
    "commit_lock_path",
    "dirty_paths",
    "drop_excluded",
    "ensure_excluded",
    "exclude_pattern",
    "git_path",
    "has_remote",
    "host_lock",
    "host_lock_path",
    "ignored_with_line",
    "in_index_or_head",
    "is_tracked",
    "known_paths",
    "paths_dirty",
    "porcelain_paths",
    "push_if_remote",
    "push_pending",
    "push_with_retry",
    "remove",
    "unpushed_commits",
    "stage",
    "stage_and_commit",
    "staged_diff",
    "toplevel",
    "work_tree_of",
]

#: Distinct non-zero exits (08 §1 Push pin: failures are loud AND distinct).
EXIT_PUSH_FAILED = 3
EXIT_REBASE_CONFLICT = 4

#: A git operation FAILED or timed out — a :class:`GitOpsError` reached a
#: dispatch surface (lock timeout, wedged git, unwritable repo). Distinct
#: from a push failure (3): there, the commit landed and `self-learn push`
#: republishes it; here, the write itself may not have happened.
#: Added 2026-07-16 (audit BLOCKER B) — before it, every one of these was
#: an uncaught traceback, and a `teach` whose commit failed exited 0.
#:
#: **6 means NOTHING WAS WRITTEN** — that is the whole content of the code,
#: and it is a promise every surface returning it must be able to keep
#: (audit 2026-07-16 round 7 BLOCKER 2). It is therefore the code for a
#: failure that happened BEFORE the first mutation: a lock timeout taken
#: ahead of the write, a home that is not a repo. A git failure AFTER a
#: mutation is a DIFFERENT fact and gets :data:`EXIT_HALF_WRITTEN`.
EXIT_GIT_FAILED = 6

#: A git failure struck AFTER the repo was mutated: the write landed on
#: disk / in the index but its commit did not. The surface that returns
#: this MUST print the exact repair command — the state is recoverable but
#: only by hand, and a blind retry is NOT safe (audit 2026-07-16 round 7
#: BLOCKER 2, the probe: `reject` with a commit-failing git exited 6 while
#: the record had ALREADY moved pending→resolved, so the documented "safe
#: to retry" then failed with 64 "record not found" — one code, two
#: opposite states, and the doc could only describe one of them).
EXIT_HALF_WRITTEN = 7


#: Wall-clock ceiling on a LOCAL git call (add/commit/mv/rev-parse/…).
#: Generous by orders of magnitude for the sizes involved; its only job is
#: to convert "wedged forever" into a loud error.
GIT_LOCAL_TIMEOUT = 30.0

#: Wall-clock ceiling on a git call that talks to a remote (push/pull).
#: The ledger's remote is a small private repo — a minute is already
#: pathological, and hanging is strictly worse than failing (a kept commit
#: is republished by `self-learn push`; a hung `teach` blocks the session).
GIT_NETWORK_TIMEOUT = 60.0


class GitOpsError(Exception):
    """A local git operation (stage/commit/lock) failed, OR any git call
    exceeded its timeout — always an error. Ordinary push FAILURES are not
    exceptions (commit kept, loud result instead); a push TIMEOUT is one,
    because a hang is not a result.

    Every CLI dispatch surface maps this to ``EXIT_GIT_FAILED`` and never
    lets it reach a traceback (audit 2026-07-16 BLOCKER B: a second
    process merely holding the lock made reject/push/recompile and the
    detached worker die with a stack dump).

    This class carries NO claim about what was written — see
    :class:`HalfWrittenError` for the subclass that does. Raising the base
    class means "the git op failed"; whether the repo was already mutated
    is the VERB's fact, and only the verb may state it."""


class HalfWrittenError(GitOpsError):
    """A git failure that struck AFTER this repo was already mutated: the
    write is on disk / staged, its commit is not (audit 2026-07-16 round 7
    BLOCKER 2).

    Constructed by the VERB, never by this module — the module cannot know
    where a caller's first mutation was, and the round-3 fix that made
    `commit_lock`'s error text stop claiming "nothing was written" was
    exactly that lesson. What the module CAN own is the type and the
    shape: a distinct class so dispatch maps it to
    :data:`EXIT_HALF_WRITTEN` instead of :data:`EXIT_GIT_FAILED`, and a
    mandatory ``repair`` string so no surface can report this state
    without also saying how to fix it.

    ``repair`` is the literal command a human can paste."""

    def __init__(self, message: str, *, repair: str) -> None:
        super().__init__(message)
        self.repair = repair

    @staticmethod
    def for_commit(
        repo: Path,
        message: str,
        paths: Iterable[Path | str],
        cause: Exception,
    ) -> "HalfWrittenError":
        """The standard shape: <repo> was mutated for the commit
        ``message``, and the commit failed with ``cause``. The repair is
        the same pathspec commit the verb was about to make."""
        spec = " ".join(str(p) for p in paths)
        return HalfWrittenError(
            f"{cause}",
            repair=f"git -C {repo} add -- {spec} && "
            f"git -C {repo} commit -m {message!r} -- {spec}",
        )


# A hook removal must scope its rm, path-limited commit and any rollback alike.
_literal_paths = ContextVar("git_literal_paths", default=False)


@contextlib.contextmanager
def literal_pathspecs() -> Iterator[None]:
    token = _literal_paths.set(True)
    try:
        yield
    finally:
        _literal_paths.reset(token)


def _windows_push_env(repo: Path) -> dict[str, str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never",
           "GIT_ASKPASS": "true", "SSH_ASKPASS": "true", "SSH_ASKPASS_REQUIRE": "never"}
    if "GIT_SSH_COMMAND" not in env:
        configured = _git(repo, "config", "--get", "core.sshCommand")
        if configured.returncode == 1:  # no value in any config scope
            env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"
        elif configured.returncode:
            raise GitOpsError(f"cannot read core.sshCommand: {configured.stderr.strip()}")
    return env


def _git(
    repo: Path, *args: str, timeout: float = GIT_LOCAL_TIMEOUT, binary: bool = False
) -> subprocess.CompletedProcess:
    """One git call, always bounded. ``subprocess.run`` with no timeout is
    why "blocking with a sane timeout" was fiction (audit 2026-07-16)."""
    try:
        if os.name == "nt":
            from .primitives._capture_windows import git_argv

            remote = args[:1] in (("push",), ("pull",))
            if _literal_paths.get():
                args = ("--literal-pathspecs", *args)
            try:
                argv = git_argv(repo, args)
            except ValueError as exc:
                raise GitOpsError(f"invalid Git arguments in {repo}: {exc}") from exc
            if binary:
                return procs.run_bounded(argv, timeout=timeout, binary=True)
            if remote:
                return procs.run_bounded(argv, timeout=timeout, env=_windows_push_env(repo))
            return procs.run_command(argv, timeout=timeout)
        if binary:
            return procs.run_bounded(["git", "-C", str(repo), *args], timeout=timeout, binary=True)
        return procs.run_command(
            ["git", "-C", str(repo), *args],
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitOpsError(
            f"git {' '.join(args)} in {repo} exceeded {timeout:g}s and was "
            f"killed{_index_lock_note(repo)}; nothing further was attempted"
        ) from exc


def log_entries(repo: Path, *args: str) -> list[str]:
    """The entries of one read-only ``git log``, tried three times. Raises
    :class:`GitOpsError` when git still cannot say, so that a caller never
    takes "could not read" for "there is none"."""
    failure = GitOpsError("git log did not run")
    for wait in (0.0, 0.2, 0.5):
        if wait:
            time.sleep(wait)
        try:
            out = _git(repo, "log", "-z", "--no-merges", *args)
        except (OSError, GitOpsError) as exc:
            failure = exc if isinstance(exc, GitOpsError) else GitOpsError(f"git log in {repo}: {exc}")
            continue
        if out.returncode == 0:
            return [entry for entry in out.stdout.split("\0") if entry]
        failure = GitOpsError(f"git log in {repo} failed: {out.stderr.strip()}")
    raise failure


def _index_lock_note(repo: Path) -> str:
    """Name the stranded ``index.lock`` precisely, if there is one.

    **Judged, not overlooked (audit 2026-07-16 round 7 MINOR).** Killing a
    git that blew its timeout can strand ``.git/index.lock``, and nothing
    cleans it: every subsequent git in that repo then fails until a human
    removes it. The tempting fix — delete it when it looks stale and ours
    — is REFUSED here, and the asymmetry is the reason:

    - the benefit is self-healing a rare wedge whose manual repair is one
      obvious ``rm``;
    - the cost of getting it wrong is deleting a LIVE git's lock and
      corrupting the index — and we cannot reliably tell. We do not own
      the repo (a human's own ``git commit`` in a host takes no lock of
      ours, and hosts are repos people work in), git spawns children we
      never see, and mtime is a guess, not evidence. "Clearly stale and
      clearly ours" is not a state this process can establish.

    So: never delete, but never be vague either. The old text said the
    tree "may hold a stale index.lock" — a hedge the reader has to go
    check. This looks, and either names the exact path with the exact
    command or says nothing at all. Reading is free; guessing is not."""
    try:
        proc = _git_nolock(repo, "rev-parse", "--git-dir")
        if proc.returncode != 0:
            return ""
        gitdir = Path(proc.stdout.strip())
        if not gitdir.is_absolute():
            gitdir = Path(repo) / gitdir
        lock = gitdir / "index.lock"
        if not lock.exists():
            return ""
        return (
            f" and left {lock} behind — every later git in this repo will "
            f"fail until it is removed. If no other git is running here: "
            f"rm {lock}"
        )
    except (OSError, subprocess.SubprocessError):
        return ""


def _git_nolock(repo: Path, *args: str) -> subprocess.CompletedProcess:
    """A short git call for error-reporting only — never raises, so a
    diagnostic can never become the exception it is describing."""
    return procs.run_command(
        ["git", "-C", str(repo), *args],
        timeout=5,
    )


def _git_ok(repo: Path, *args: str) -> subprocess.CompletedProcess:
    proc = _git(repo, *args)
    if proc.returncode != 0:
        raise GitOpsError(
            f"git {' '.join(args)} failed: {(proc.stderr or proc.stdout).strip()}"
        )
    return proc


#: S-203: the two commands a person runs to give Git a name and
#: email. self-learn prints them and never runs them (or any other way of
#: setting an identity): the choice of name and email is the person's.
IDENTITY_COMMANDS = (
    'git config --global user.name "Your Name"',
    'git config --global user.email "you@example.com"',
)


def identity_missing(repo: Path | str) -> bool:
    """True when Git has no author or committer identity for a commit in
    *repo*, asked without committing: ``git var GIT_AUTHOR_IDENT`` and
    ``GIT_COMMITTER_IDENT`` read the environment variables and the local,
    global and system configuration exactly as ``git commit`` does, and fail
    exactly when it would refuse for want of a name or email (git 2.56,
    probed 2026-11-29). Through the same bounded runner as every other git
    call here. Anything that stops the question being asked (no such
    folder, a timeout) answers False: only a known missing identity is ever
    named as the cause of a failure."""
    repo = Path(repo)
    if not repo.is_dir():
        return False
    try:
        return any(
            _git(repo, "var", name).returncode != 0
            for name in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT")
        )
    except (GitOpsError, OSError, subprocess.SubprocessError):
        return False


def identity_commands_text(indent: str = "  ") -> str:
    """The two commands of :data:`IDENTITY_COMMANDS`, one per line."""
    return "\n".join(indent + cmd for cmd in IDENTITY_COMMANDS)


def stage(repo: Path, paths: Iterable[Path | str]) -> list[Path]:
    """``git add -- <existing touched paths>`` — targeted staging, never
    ``-A``. Vanished paths (deletions pre-staged by git mv/rm, or
    untracked-and-gone) are skipped. Returns what was actually staged."""
    if os.name == "nt":
        from .primitives._capture_windows import git_operand

        paths = [repo / git_operand(repo, path) for path in paths]
    existing = [Path(p) for p in paths if Path(p).exists()]
    if existing:
        _git_ok(repo, "add", "--", *[names.git_arg(repo, p) for p in existing])
    return existing


def unstage(repo: Path, paths: Iterable[Path | str]) -> None:
    """Put *paths*' index entries back to ``HEAD`` (``git reset -q --
    <paths>``) -- the inverse of :func:`stage` for a commit that was then
    refused. Never touches the worktree. A repo with no ``HEAD`` yet falls
    back to dropping the entries (``git rm --cached``), the same "not
    staged" end state."""
    given = [names.git_arg(repo, p) for p in paths]
    if not given:
        return
    proc = _git(repo, "reset", "-q", "--", *given)
    if proc.returncode != 0:
        _git_ok(repo, "rm", "-q", "--cached", "--ignore-unmatch", "--", *given)


def _git_bytes(repo: Path, *args: str) -> bytes:
    """Read a blob or machine-delimited records without text conversion."""
    proc = _git(repo, *args, binary=True)
    if proc.returncode:
        raise GitOpsError(f"git {' '.join(args)} failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
    return proc.stdout


def decode_git_path(data: bytes) -> str:
    """Decode native Git names, including POSIX bytes in a Windows clone."""
    if os.name == "nt":
        # Windows fsdecode uses surrogatepass. Git tree names can instead
        # contain arbitrary POSIX bytes, even in a Windows clone.
        return data.decode("utf-8", "surrogateescape")
    return os.fsdecode(data)


def git_path_list(repo: Path, *args: str) -> list[str]:
    """Read a Git -z name list. A failed lookup yields no candidates."""
    proc = _git(repo, *args, binary=True)
    if proc.returncode:
        return []
    return [decode_git_path(name) for name in proc.stdout.split(b"\0") if name]


def staged_diff(repo: Path, paths: Iterable[Path | str] = ()) -> str:
    """``git diff --cached [-- <paths>]`` — the pre-commit diff of what a
    verb staged. T8's ``teach --route`` prints this (08 §1 `teach --route`
    pin: prints the diff as it applies)."""
    args = ["diff", "--cached"]
    path_args = [names.git_arg(repo, p) for p in paths]
    if path_args:
        args += ["--", *path_args]
    return _git_ok(repo, *args).stdout


#: Seconds :func:`commit_lock` waits before giving up. Sized from the
#: LONGEST legitimate hold, which is the rebase path in
#: :func:`push_with_retry`: ``pull --rebase --autostash`` + the re-push =
#: 2 × :data:`GIT_NETWORK_TIMEOUT`, both now bounded. 150 > 120 leaves
#: slack, so a timeout here means a holder is genuinely wedged rather than
#: merely busy. (The COMMON path — [mutation → commit] — is local and
#: measured in milliseconds; nobody waits on that.)
#:
#: **It does NOT cover three-deep contention, deliberately** (audit
#: 2026-07-16 round 7 MINOR — judged: leave it, and say why). Two stacked
#: rebase holders can legitimately hold 240 s > 150, and flock does not
#: queue fairly, so a third waiter can time out while everyone is merely
#: busy. Raising the ceiling to cover it was rejected on the trade:
#:
#: - a spurious timeout costs a CLEAN REFUSAL — nothing written, one
#:   sentence, re-run it. That is only true because of the round-7
#:   invariant (the lock precedes the first mutation); before it, this
#:   number was a correctness parameter and under-sizing it stranded
#:   records. Now it is a LATENCY parameter.
#: - a longer ceiling costs a human's foreground `teach`/`reject` hanging
#:   for that many seconds — and 150 s is already at the edge of what an
#:   interactive verb may take.
#:
#: So the bet is deliberate: prefer an occasional "try again" over a
#: guaranteed multi-minute hang. Three producers rebasing at once is also
#: not a state to accommodate quietly — it means three non-fast-forward
#: pushes are racing, and the question to ask is why, not how to wait
#: longer.
#:
#: flock is released by the kernel on process death, so a crashed holder
#: can never leave a stale lock — there is nothing to break, only to
#: report.
#:
#: A timeout here is safe for every caller that obeys the invariant (the
#: lock opens before the first mutation, so nothing was written) — but
#: this module still does not SAY so, and that is deliberate. It cannot
#: know: it has no idea what its caller did before calling. The claim is
#: the caller's to make, and callers get it wrong — `teach` used to write
#: the record BEFORE committing it, so "nothing was written" was a lie
#: there (audit 2026-07-16 BLOCKER B — the sentence used to live in the
#: error text below, where it was attached to every caller
#: indiscriminately; round 7 moved teach's lock ahead of its write, which
#: is what finally made the sentence TRUE for teach — by changing the
#: code, not the text).
#:
#: The invariant is enforced structurally, not by this comment:
#: tests/test_lock_invariant.py walks the package's call graph and fails
#: when any entrypoint can reach a mutation without passing through here.
COMMIT_LOCK_TIMEOUT = 150.0

#: Lock paths this PROCESS already holds. flock() associates a lock with an
#: open file *description*, so a nested acquire on a second fd would block
#: on ourselves forever; nesting is a pass-through instead (audit
#: 2026-07-16 BLOCKER 4: verbs commit to the ledger and then to a host, and
#: future callers must not be able to self-deadlock by composing).
_held_locks = locks._held_locks


def commit_lock_path(repo: Path) -> Path:
    """Where the commit lock for *repo* lives: ``<git-dir>/self-learn.
    commit.lock``, derived from the repo itself (never from the ledger
    home) so the SAME rule covers ledger and host repos — the contended
    resource is a repo's index, so the lock belongs to the repo.

    ``--git-common-dir`` (not ``--git-dir``) so every linked worktree of
    one repo shares a single lock: worktrees have separate indexes but the
    commits land in one object store and one branch namespace.

    For host repos the guarantee is partial by design: it serializes
    self-learn's own writers (a route's host phase vs. recompile), but a
    human's ``git add`` in their own repo takes no lock of ours. That is
    exactly why :func:`commit` also scopes by pathspec — layer (b) is what
    holds when layer (a) cannot."""
    proc = _git(repo, "rev-parse", "--git-common-dir")
    if proc.returncode != 0:
        raise GitOpsError(f"{repo} is not a git repository")
    gitdir = Path(proc.stdout.strip())
    if not gitdir.is_absolute():
        gitdir = Path(repo) / gitdir
    # Gate r1 NIT-1: `.resolve()` HERE, not at each caller -- both
    # `_flock_lock`'s own `_held_locks` bookkeeping and
    # `intents.ledger_write`'s `already_held` re-entrancy check key off
    # this return value by `str(path)`. Two differently-spelled *repo*
    # arguments in one nesting chain (a trailing slash, a relative vs.
    # absolute spelling, a symlinked worktree) used to key differently,
    # so an inner acquire could read as outermost. Resolving once here
    # keeps every caller's key identical for the same real file.
    if os.name == "nt":
        from .primitives._capture_windows import checked_path

        lock = checked_path(gitdir, gitdir / "self-learn.commit.lock")
        checked_path(gitdir, lock.with_name(lock.name + ".lck"))
    return (gitdir / "self-learn.commit.lock").resolve()


@contextlib.contextmanager
def _flock_lock(path: Path, timeout: float, wedged_by: str) -> Iterator[None]:
    """The shared flock body behind both :func:`commit_lock` and
    :func:`host_lock` — one implementation, one :data:`_held_locks`
    bookkeeping (U-hostmode §4.3: a plain host's lock is a REAL flock,
    not an omission, so it shares this exactly rather than reimplementing
    it). ``wedged_by`` names what a timeout blames, in the caller's own
    words."""
    with locks.repo_section(path, timeout, wedged_by, timeout_error=GitOpsError):
        yield


@contextlib.contextmanager
def commit_lock(repo: Path, *, timeout: float | None = None) -> Iterator[None]:
    """Serialize a repo's INDEX-AND-WORKTREE-mutating critical sections
    against every other self-learn producer writing *repo*.

    Two — and only two — sections take this lock (see the module docstring
    for the probe that fixed the scope; audit 2026-07-16 round 3):

    1. **[first mutation → commit]**, held by each producer. It must open
       BEFORE the first mutation, not at ``commit()``: ``resolve_record``
       ``git mv``s (staging a rename instantly) and rewrites record files
       in the worktree, and BOTH are things a racing autostash sweeps
       away. Short, local, no network.
    2. **[pull --rebase --autostash → re-push]**, taken by
       :func:`push_with_retry` itself, in the repo being rebased — the
       ledger for a ledger push, the HOST for a host push. That is where
       the index actually gets rewritten, so that is what needs exclusion.

    Explicitly NOT covered: the ordinary ``git push``, which touches no
    index and no worktree, and the compile/host phase of a verb, which
    touches a different repo. Holding those was the old whole-verb scope:
    it serialized the network (making a wedged remote block every other
    producer for the length of a TCP timeout) while leaving the actual
    hazard — a HOST rebase — unlocked.

    Blocking with a bounded wait; on timeout raises :class:`GitOpsError`
    rather than proceeding, because proceeding IS the race this closes.
    Re-entrant within one process (see :data:`_held_locks`), so a verb may
    hold it across a helper that acquires it again.

    ``timeout=None`` reads :data:`COMMIT_LOCK_TIMEOUT` at CALL time, not at
    def time — a default argument would freeze the value at import and make
    the constant unadjustable by anything (including a test that wants to
    prove the timeout path without sitting for 150 s)."""
    if timeout is None:
        timeout = COMMIT_LOCK_TIMEOUT
    with _flock_lock(commit_lock_path(repo), timeout, "commit"):
        yield


def host_lock_path(path: Path, mode: str) -> Path:
    """U-hostmode §4.3: where a HOST's commit lock lives, by mode.

    ``mode == "git"`` — byte-identical to :func:`commit_lock_path` (UN8):
    ``<git-common-dir>/self-learn.commit.lock``, derived from the repo
    itself.

    ``mode == "plain"`` — a plain host OUTSIDE any git work tree has no
    ``.git`` to hold a lock file, so the lock moves to the global cache
    dir, keyed by the SAME slug shape ``hosts.slug_for`` uses (the
    sentinel's own reasoning, ``sentinel.py``: global and NOT
    ledger-home-namespaced, because a host can be registered by more than
    one ledger home and the contended resource is the HOST's file, not
    any one home's view of it):
    ``${XDG_CACHE_HOME:-~/.cache}/self-learn/host-<slug>.commit.lock``.

    A plain host INSIDE a git work tree (every live plain host, G1
    2026-10-07) locks at :func:`commit_lock_path` -- the same file a
    git-mode registration of that repo uses. Keyed by the old slug path,
    one repo registered twice in two modes (claude-skills: the skills root
    and a project host), or as a main checkout plus a linked worktree,
    held two different locks, so two self-learn writers into one repo
    (and into its one shared ``info/exclude``) shared none. The mode is
    not read from here: this only chooses where the lock FILE lives. A
    path with no ``.git`` above it never runs git at all (PLAIN4)."""
    if os.name == "nt" and mode == "plain":
        from .primitives._capture_windows import verify_project

        verify_project(names.ledger_home(), path)
    if mode == "git":
        return commit_lock_path(Path(path))
    if mode == "plain":
        if _git_marker_above(Path(path).expanduser().resolve()) is not None:
            with contextlib.suppress(GitOpsError):
                return commit_lock_path(Path(path))
        # N-1 (code gate r1 fold): `hosts.slug_for` used to be
        # duplicated here verbatim (as `_plain_host_cache_key`) to dodge
        # a `gitops`<->`hosts` import cycle (`hosts.py` already imports
        # `gitops`) — the SAME dodge `hosts.host_remove` and
        # `reconcile._is_reconcilable` already use elsewhere in this
        # codebase: a function-LOCAL import, resolved only once both
        # modules are fully loaded, instead of a module-level one two
        # copies of one slug, free to drift.
        from .hosts import slug_for

        app_root = names.cache_root()
        slug = slug_for(path)
        if os.name == "nt":
            from .primitives._capture_windows import checked_path

            metadata = checked_path(app_root, app_root / f"host-{slug}.commit.lock")
            checked_path(app_root, metadata.with_name(metadata.name + ".lck"))
        return app_root / f"host-{slug}.commit.lock"
    raise GitOpsError(f"unknown host mode {mode!r} — expected 'git' or 'plain'")


@contextlib.contextmanager
def host_lock(path: Path, mode: str, *, timeout: float | None = None) -> Iterator[None]:
    """U-hostmode §4.3/§4.5b: THE host-side lock, real in both modes —
    a mode DISPATCH, never an omission for plain hosts. Shares
    :func:`commit_lock`'s exact flock body (:func:`_flock_lock`) so a
    plain host's serialization guarantee is the same primitive a git
    host's always had, not a weaker cousin of it.

    Callers take this in the CALLEE, at entry, BEFORE the first ledger
    mutation of the resolution it is protecting (REC12) — never
    caller-side, which would leave some host-write paths (``supersede``,
    ``graduate``) writing the host unlocked. Re-entrant within one
    process via the SAME :data:`_held_locks` set :func:`commit_lock`
    uses, keyed by the resolved lock PATH — so a git-mode host's
    ``host_lock`` and its ``commit_lock`` (git host, same repo) name the
    SAME file and correctly pass through one another."""
    if timeout is None:
        timeout = COMMIT_LOCK_TIMEOUT
    with _flock_lock(host_lock_path(path, mode), timeout, "host"):
        yield


def known_paths(repo: Path, paths: Iterable[Path | str]) -> list[str]:
    """The subset of *paths* a pathspec commit may name: those that exist
    in the worktree, OR that git knows (index or HEAD).

    The HEAD half is load-bearing and non-obvious — verified by probe
    (2026-07-16): after ``git mv old new`` the OLD path is gone from the
    worktree AND from the index, surviving only in HEAD, yet it MUST ride
    the pathspec. Naming only the new half commits the addition and orphans
    the deletion in the index (probed: leftover ``D old``) — a rename split
    across two commits. Conversely a pathspec naming a never-tracked absent
    path makes git fail the whole commit ("did not match any file(s) known
    to git"), so unknown paths are dropped rather than passed through."""
    if os.name == "nt":
        from .primitives._capture_windows import git_operand

        paths = [repo / git_operand(repo, path) for path in paths]
    out: list[str] = []
    for raw in paths:
        p = Path(raw)
        if p.exists():
            out.append(names.git_arg(repo, p))
            continue
        # --with-tree=HEAD widens ls-files from the index to the index UNION
        # HEAD, which is what catches the git-mv'd / git-rm'd old path.
        probe = _git(
            repo, "ls-files", "--error-unmatch", "--with-tree=HEAD", "--", names.git_arg(repo, p)
        )
        if probe.returncode == 0:
            out.append(names.git_arg(repo, p))
    return out


def is_tracked(repo: Path, path: Path | str) -> bool:
    """Whether *path* is known to git in *repo* — the INDEX only (plain
    ``ls-files --error-unmatch``, no ``--with-tree=HEAD``). Right after a
    ``git mv`` of it, the OLD path reads as untracked HERE: it is gone
    from the index (the new path is what is staged), even though it
    still lives in HEAD until the mv is committed. :func:`known_paths` is
    the HEAD-widened variant — use that one where an old, git-mv'd path
    must still count."""
    if os.name == "nt":
        return _git(repo, "--literal-pathspecs", "ls-files", "--error-unmatch",
                    "--", names.git_arg(repo, path, literal=True)).returncode == 0
    return _git(repo, "ls-files", "--error-unmatch", "--", names.git_arg(repo, path)).returncode == 0


def remove(repo: Path, path: Path | str) -> None:
    """``git rm --quiet`` *path* out of the index and the worktree. A thin
    wrapper, not a forgiving one: no ``--ignore-unmatch`` (an untracked
    *path* raises — callers guard with :func:`is_tracked` first) and no
    ``-f`` (a tracked *path* modified since its last commit also raises;
    see M-D's report for whether either caller here can reach that shape)."""
    _git_ok(repo, "rm", "--quiet", "--", names.git_arg(repo, path))


def commit(
    repo: Path,
    message: str,
    body: str | None = None,
    paths: Iterable[Path | str] | None = None,
) -> str:
    """Commit with the pinned subject; ``body`` (the resolution note)
    becomes the commit body. Returns the new commit's sha.

    A LEDGER commit's body says who made it: every call that commits the
    ledger home passes ``body=attribution.stamp(...)`` (S-109;
    ``tests/test_attribution.py`` checks each call site), and
    :func:`stage_and_commit`, which only ever commits the ledger, always
    does. Host-repo commits are never stamped.

    ``paths`` scopes the commit to its OWN files via ``git commit --
    <paths>`` (audit 2026-07-16 BLOCKER 4, layer b): with two background
    committers now sharing the ledger, a bare index-wide ``git commit``
    lets whoever fires first absorb everyone else's staged work. Pass the
    paths the caller staged; they are filtered through :func:`known_paths`
    (see it for the git-mv rename subtlety). Omitting ``paths`` keeps the
    legacy index-wide behavior — correct only under :func:`commit_lock`.

    Note ``git commit -- <paths>`` commits those paths' WORKTREE content,
    bypassing the index, and leaves everyone else's staged entries staged
    (probed 2026-07-16) — which is precisely the isolation wanted here."""
    args = ["commit", "-q", "-m", message]
    if body:
        args += ["-m", body]
    if paths is not None:
        scoped = known_paths(repo, paths)
        if not scoped:
            raise GitOpsError(
                f"commit {message!r}: none of the given paths are known to git"
            )
        args += ["--", *scoped]
    _git_ok(repo, *args)
    return _git_ok(repo, "rev-parse", "HEAD").stdout.strip()


def commit_empty(repo: Path, message: str) -> str:
    """Record a directory-only ledger change without taking staged files."""
    body = attribution.stamp(None)
    _git_ok(repo, "commit", "--only", "--allow-empty", "-q", "-m", message,
            *(("-m", body) if body else ()))
    return head_sha(repo)


def stage_and_commit(
    root: Path,
    paths: Iterable[Path | str],
    subject: str,
    body: str | None = None,
    *,
    allow_empty: bool = False,
) -> str | None:
    """Stage → pinned commit, with the state fact attached to a failure —
    the one seam under :func:`hosts._commit_or_half_written`,
    :func:`settings._commit_or_half_written`, and :func:`verbs.
    _commit_ledger` (audit 2026-09-02 sprint-1 plan v2 §2, move M-O).
    **Lock-agnostic**: it neither takes nor assumes a lock. Every one of
    its callers already held one before this move (or, for
    :func:`verbs._stage_and_commit`, opens one itself before delegating)
    and keeps doing exactly that after it — this function only
    consolidates what used to run INSIDE that lock, never the lock
    itself.

    Everything here is post-mutation by construction: callers only reach
    this after their own registry/ledger write already landed on disk, so
    a :class:`GitOpsError` from either :func:`stage` or :func:`commit`
    means the write happened and the commit did NOT — exactly
    :class:`HalfWrittenError`'s state (never raised by ``stage``/
    ``commit`` themselves; whether a repo was already mutated is the
    CALLER's fact to state, not this module's — see
    :class:`HalfWrittenError`'s own docstring).

    ``allow_empty`` (default ``False``) is the union of the three
    replaced copies' behaviour on "nothing to commit": none of them
    special-cased it — each instead guards with its OWN idempotent
    pre-check before ever reaching a commit call (``hosts.host_add``'s
    unchanged-registration return, ``settings.config_set``'s
    ``type(...) is type(...)`` compare, ``settings.config_unset``'s
    ``config.present`` check) — so the default reproduces that
    byte-for-byte: a byte-identical rewrite still lets ``git commit``
    fail "nothing to commit" and still becomes ``HalfWrittenError``.
    ``allow_empty=True`` is the other half of the union, for a future
    caller with no pre-check of its own: skip the commit and return
    ``None`` when staging *paths* produced no staged diff, instead of
    surfacing a false half-written state.

    **Fold r1, BLOCKER 1**: ``stage`` (and the ``allow_empty`` check that
    reads what it staged) must run INSIDE this same ``try`` — a failing
    ``git add`` is exactly as post-mutation as a failing ``git commit``
    (the caller's own write already landed before either is called), so
    it gets the identical conversion to :class:`HalfWrittenError`. All
    three former copies had ``stage`` inside their ``try`` (hosts.py:766,
    settings.py:1083, verbs.py:999 at 77e6078); the first draft of this
    seam moved it above the ``try`` by mistake, which downgraded a
    stage failure to a bare :class:`GitOpsError` (exit 6, "nothing was
    written") over paths that were, in fact, on disk."""
    touched = list(paths)
    try:
        stage(root, touched)
        if allow_empty and not staged_diff(root, touched):
            return None
        # S-109: every commit made here is a ledger commit.
        return commit(root, subject, body=attribution.stamp(body), paths=touched)
    except HalfWrittenError:
        raise
    except GitOpsError as exc:
        raise HalfWrittenError.for_commit(root, subject, touched, exc) from exc


def head_sha(repo: Path) -> str:
    """The repo's current ``HEAD`` sha — U-verbs' `note --key`
    already-applied leg reads this to report a no-op success without
    opening the commit lock (nothing changed, so nothing to stage)."""
    return _git_ok(repo, "rev-parse", "HEAD").stdout.strip()


def has_remote(repo: Path) -> bool:
    """True iff the repo has any configured remote — the best-effort-push
    gate for producer commits (doc 13 H-5: producers push their own
    writes; a remoteless sandbox/bootstrap ledger simply keeps them)."""
    proc = _git(repo, "remote")
    return proc.returncode == 0 and bool(proc.stdout.strip())


def toplevel(path: Path | str) -> Path | None:
    """``git rev-parse --show-toplevel`` for *path*'s repo, or None when
    outside any repo — the project-path resolver teach/import use
    (doc 13 §3: producers know the path; teach uses cwd's toplevel)."""
    proc = _git(Path(path), "rev-parse", "--show-toplevel")
    if proc.returncode != 0:
        return None
    out = proc.stdout.strip()
    return Path(out) if out else None


def porcelain_paths(repo: Path) -> list[tuple[str, Path]]:
    """``git status --porcelain -uall`` → [(XY, path)]. ``-uall`` so a
    wholly-untracked BUCKET reports its files rather than the directory
    (the miner's very first landing into a new project bucket is exactly
    that case, and a directory pathspec would over-commit)."""
    if os.name == "nt":
        from .primitives._capture_windows import status_paths

        return status_paths(repo, timeout=GIT_LOCAL_TIMEOUT)
    proc = _git(repo, "status", "--porcelain", "-uall")
    if proc.returncode != 0:
        raise GitOpsError(
            f"git status in {repo} failed: {(proc.stderr or proc.stdout).strip()}"
        )
    out: list[tuple[str, Path]] = []
    for line in proc.stdout.splitlines():
        if len(line) < 4:
            continue
        xy, rest = line[:2], line[3:]
        if " -> " in rest:  # rename: both halves, kept whole for the report
            rest = rest.split(" -> ", 1)[1]
        out.append((xy, repo / rest.strip('"')))
    return out


def paths_dirty(repo: Path, target: Path | str) -> bool:
    """True iff ``target`` has uncommitted changes (tracked-modified OR
    untracked) — the dirty-compile-target abort predicate."""
    if os.name == "nt":
        return bool(dirty_paths(repo, target))
    proc = _git_ok(repo, "status", "--porcelain", "--", names.git_arg(repo, target))
    return bool(proc.stdout.strip())


def _dirty_path_names(data: bytes) -> list[str]:
    """Keep the Git spelling (including a directory's trailing slash)."""
    fields = iter(data.split(b"\0")[:-1])
    paths = []
    for record in fields:
        if len(record) < 4 or record[2:3] != b" ":
            continue
        if (b"R" in record[:2] or b"C" in record[:2]) and not next(fields, None):
            continue
        paths.append(decode_git_path(record[3:]))
    return paths


def dirty_paths(repo: Path, target: Path | str) -> list[str]:
    """The porcelain-reported paths under ``target`` — the file-list
    companion to :func:`paths_dirty` (U20: the commit-drift verb's
    ``--dry-run --json`` mode has no other data source, gate m6)."""
    if os.name == "nt":
        arg = names.git_arg(repo, target, literal=True)
        data = _git_bytes(repo, "--literal-pathspecs", "status", "--porcelain", "-z", "--", arg)
        return _dirty_path_names(data)
    proc = _git_ok(repo, "status", "--porcelain", "--", names.git_arg(repo, target))
    return [line[3:] for line in proc.stdout.splitlines() if line.strip()]


def check_ignore(repo: Path, target: Path | str) -> bool:
    """True iff ``git`` reports ``target`` ignored in ``repo`` (A2 §6,
    P-A3: the ``CLAUDE.local.md`` privacy guard). ``git check-ignore``
    exits 0 when the path IS ignored, 1 when it is not (an ordinary,
    non-error outcome — never raised), and >1 on a real usage error, which
    DOES raise via :func:`_git_ok`. Deliberately not a substring scan of
    ``.gitignore`` (P-A3 mechanism pin): this honors nested
    ``.gitignore`` files, negations, and the user's global excludes."""
    proc = _git(repo, "check-ignore", "-q", "--", names.git_arg(repo, target))
    if proc.returncode in (0, 1):
        return proc.returncode == 0
    raise GitOpsError(
        f"git check-ignore failed: {(proc.stderr or proc.stdout).strip()}"
    )


# ------------------------------------------- G1: plain hosts get ignored files
#
# D-DEPLOY §1.1 (2026-10-06): "self-learn writes a file in a repo only after
# git ignores that file." The probes below are read-only; the one writer,
# :func:`ensure_excluded`, touches only the repo's PRIVATE ignore file
# (``$(git rev-parse --git-path info/exclude)``, never committed, shared by
# every worktree of the repo).

#: The managed block in a repo's ``info/exclude``. Lines outside it are the
#: operator's and are never touched.
EXCLUDE_BEGIN = "# self-learn:begin (managed by self-learn; one line per file it writes in this repo)"
EXCLUDE_END = "# self-learn:end"
_EXCLUDE_BEGIN_PREFIX = "# self-learn:begin"


def _git_marker_above(path: Path) -> Path | None:
    """The nearest directory at or above *path* holding a ``.git`` entry
    (a repo's ``.git`` dir, or a linked worktree's/submodule's ``.git``
    file), or ``None``. A pure filesystem walk: it is the cheap
    pre-filter that keeps a path outside every repo from costing (or
    showing) a single git subprocess (PLAIN4). Its answer is never the
    final word on a work tree -- :func:`work_tree_of` asks git for that."""
    for d in (path, *path.parents):
        if (d / ".git").exists():
            return d
    return None


def work_tree_of(path: Path | str) -> Path | None:
    """The top of the git work tree the REAL (symlink-resolved) *path*
    lives in, resolved, or ``None`` when it lives in none. *path* need not
    exist yet: the nearest existing directory above it is asked. Asked of
    git (``rev-parse --show-toplevel``), never inferred from ``.git``
    presence alone; a path with no ``.git`` above it is ``None`` without a
    git call."""
    real = Path(os.path.realpath(Path(path).expanduser()))
    probe = real.parent
    while not probe.is_dir() and probe != probe.parent:
        probe = probe.parent
    if _git_marker_above(probe) is None:
        return None
    proc = _git(probe, "rev-parse", "--show-toplevel")
    if proc.returncode != 0:
        return None  # e.g. inside a .git directory: no work tree there
    top = proc.stdout.strip()
    return Path(top).resolve() if top else None


def in_index_or_head(repo: Path, rel: str) -> bool:
    """Whether git knows *rel* (relative to *repo*'s work-tree root) in
    the INDEX or in ``HEAD`` -- what "tracked" means for the plain-host
    write guard. The ``HEAD`` half is :func:`known_paths`'s own lesson: a
    ``git mv``'d or ``git rm --cached``'d path is gone from the index but
    still in ``HEAD`` until the change is committed, and must still count.
    (``known_paths`` itself also admits any path that merely EXISTS, so it
    cannot answer "tracked".) Pathspec magic is off: a file name is a
    name, never a glob. A repo with no commit yet has no ``HEAD``; the
    index alone answers then."""
    proc = _git(
        repo, "--literal-pathspecs", "ls-files", "--error-unmatch",
        "--with-tree=HEAD", "--", rel,
    )
    if proc.returncode == 0:
        return True
    if proc.returncode == 1:
        return False
    if _git(repo, "rev-parse", "-q", "--verify", "HEAD").returncode != 0:
        return (
            _git(
                repo, "--literal-pathspecs", "ls-files", "--error-unmatch", "--", rel
            ).returncode
            == 0
        )
    raise GitOpsError(
        f"git ls-files in {repo} failed: {(proc.stderr or proc.stdout).strip()}"
    )


def exclude_pattern(rel: str) -> str:
    """The one ignore line naming exactly *rel*: anchored at the work-tree
    root (``/<rel>``, so a leading ``!`` or ``#`` in a name is never read
    as a negation or a comment) with the glob characters and trailing
    spaces escaped (gitignore(5))."""
    out = []
    for ch in rel:
        out.append("\\" + ch if ch in "\\*?[" else ch)
    text = "".join(out)
    stripped = text.rstrip(" ")
    return "/" + stripped + "\\ " * (len(text) - len(stripped))


def ignored_with_line(repo: Path, rel: str, line: str) -> bool:
    """D-DEPLOY §0.5's probe: would git ignore *rel* if *line* were in the
    repo's private ignore file? The line is put in a throwaway file outside
    every repo and handed to git as ``core.excludesFile`` -- the LOWEST
    ranked ignore source -- so a yes here is a yes from ``info/exclude``
    too, which ranks above it (gitignore(5) precedence). ``--no-index``
    answers for the pattern alone, tracked or not; tracking is
    :func:`in_index_or_head`'s question. ``-q`` without ``-v``: with
    ``-v``, a path matched only by a NEGATION also exits 0 (measured,
    git 2.56.0). Nothing in the host or the ledger is written."""
    with fsops.reopenable_text(line + "\n", prefix="self-learn-exclude-probe-", suffix=".txt") as probe:
        # No `--literal-pathspecs` here: check-ignore refuses that magic
        # (exit 128, measured); it reads its arguments as plain names.
        proc = _git(
            repo, "-c", f"core.excludesFile={probe}",
            "check-ignore", "-q", "--no-index", "--", rel,
        )
    if proc.returncode in (0, 1):
        return proc.returncode == 0
    raise GitOpsError(
        f"git check-ignore in {repo} failed: {(proc.stderr or proc.stdout).strip()}"
    )


def git_path(repo: Path, name: str) -> Path:
    """``git rev-parse --git-path <name>``, absolute. For ``info/exclude``
    this is the COMMON dir's file, so every linked worktree of a repo
    names the same one."""
    out = Path(_git_ok(repo, "rev-parse", "--git-path", name).stdout.strip())
    return out if out.is_absolute() else Path(repo) / out


def _is_exclude_begin(line: str) -> bool:
    """Whether *line* opens the self-learn block: exactly
    :data:`EXCLUDE_BEGIN`, or ``# self-learn:begin`` alone or followed by
    a space (gate G1 N4). An operator's ``# self-learn:beginning notes``
    is just a comment."""
    bare = line.rstrip("\r\n")
    return (
        bare == EXCLUDE_BEGIN
        or bare == _EXCLUDE_BEGIN_PREFIX
        or bare.startswith(_EXCLUDE_BEGIN_PREFIX + " ")
    )


def _exclude_text_with(text: str, patterns: set[str], where: Path) -> str:
    """*text* (an ``info/exclude`` file) with every one of *patterns* in
    the self-learn block -- appended at the end, as a new block, when there
    is none. Lines outside the block are kept byte for byte; the block's
    lines are kept and the new ones merged in, sorted. Returns *text*
    itself when nothing is missing."""
    lines = text.splitlines(keepends=True)
    begins = [i for i, line in enumerate(lines) if _is_exclude_begin(line)]
    ends = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == EXCLUDE_END]
    if not begins and not ends:
        body = "".join(f"{p}\n" for p in sorted(patterns))
        head = text if not text or text.endswith("\n") else text + "\n"
        return f"{head}{EXCLUDE_BEGIN}\n{body}{EXCLUDE_END}\n"
    if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
        raise GitOpsError(
            f"{where}: the self-learn block is malformed (one '{_EXCLUDE_BEGIN_PREFIX}' "
            f"line and one '{EXCLUDE_END}' line after it are expected) -- fix it by hand"
        )
    begin, end = begins[0], ends[0]
    current = [line.rstrip("\r\n") for line in lines[begin + 1 : end]]
    if patterns <= set(current):
        return text
    merged = sorted({c for c in current if c.strip()} | patterns)
    return "".join(
        [*lines[: begin + 1], *(f"{p}\n" for p in merged), *lines[end:]]
    )


def ensure_excluded(repo: Path, patterns: Iterable[str]) -> bool:
    """Put each of *patterns* (from :func:`exclude_pattern`) in the
    self-learn block of *repo*'s private ignore file, creating the file or
    the block when absent. Never removes a line, in or out of the block.
    Returns whether the file changed.

    Takes *repo*'s :func:`commit_lock` itself: the file is shared by every
    registration and every worktree of the repo, so this is the one lock
    every writer of it agrees on. A caller holding :func:`host_lock` for a
    plain host in the same repo already holds that very file
    (:func:`host_lock_path`), so this is a re-entrant pass-through."""
    wanted = set(patterns)
    if not wanted:
        return False
    with commit_lock(repo):
        if os.name == "nt":
            from .primitives._capture_windows import checked_path

            common = commit_lock_path(repo).parent
            checked_path(common, common / "info" / "exclude")
        exclude = git_path(repo, "info/exclude")
        try:
            text = exclude.read_text(encoding="utf-8")
        except FileNotFoundError:
            text = ""
        except UnicodeDecodeError as exc:
            # Gate G1 N2: a GitOpsError, so every host-phase caller handles
            # it like any other failure; the file is never rewritten.
            raise GitOpsError(
                f"{exclude} is not UTF-8 text ({exc.reason} at byte {exc.start}) -- "
                "self-learn will not rewrite it; fix its encoding by hand"
            ) from exc
        new_text = _exclude_text_with(text, wanted, exclude)
        if new_text == text:
            return False
        exclude.parent.mkdir(parents=True, exist_ok=True)
        fsops.atomic_write(
            exclude, new_text, preserve_mode=True, fsync=True, follow_symlinks=True
        )
        return True


def drop_excluded(
    repo: Path, prefix: str, keep_names: Iterable[str], keep_prefixes: Iterable[str] = ()
) -> list[str]:
    """Take out of *repo*'s self-learn ``info/exclude`` block every line
    under *prefix* (an anchored ``/<rel>/`` the lines start with, ``/`` for
    the whole repo) whose file name is not in *keep_names*; return the
    lines removed (S-109, cures CU-1 part B: a host switched
    to git mode commits the files it writes, and git refuses to stage a
    file its ignore rules match). Lines outside the block, the block's own
    marker lines, and a malformed block are never touched (the last raises,
    like :func:`ensure_excluded`). A line under any of *keep_prefixes* (the
    anchored ``/<rel>/`` of another registration nested under *prefix* that
    is still plain, gate r1 finding 5) is kept: those files stay private.
    Takes *repo*'s :func:`commit_lock`."""
    keep = set(keep_names)
    others = tuple(keep_prefixes)
    with commit_lock(repo):
        exclude = git_path(repo, "info/exclude")
        try:
            text = exclude.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except UnicodeDecodeError as exc:
            raise GitOpsError(
                f"{exclude} is not UTF-8 text ({exc.reason} at byte {exc.start}) -- "
                "self-learn will not rewrite it; fix its encoding by hand"
            ) from exc
        lines = text.splitlines(keepends=True)
        begins = [i for i, line in enumerate(lines) if _is_exclude_begin(line)]
        ends = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == EXCLUDE_END]
        if not begins and not ends:
            return []
        if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
            raise GitOpsError(
                f"{exclude}: the self-learn block is malformed (one '{_EXCLUDE_BEGIN_PREFIX}' "
                f"line and one '{EXCLUDE_END}' line after it are expected) -- fix it by hand"
            )
        begin, end = begins[0], ends[0]
        kept: list[str] = []
        removed: list[str] = []
        for line in lines[begin + 1 : end]:
            bare = line.rstrip("\r\n")
            name = bare.rstrip("/").rsplit("/", 1)[-1]
            if (
                bare.startswith(prefix)
                and bare.strip()
                and name not in keep
                and not any(bare.startswith(other) for other in others)
            ):
                removed.append(bare)
            else:
                kept.append(line)
        if not removed:
            return []
        fsops.atomic_write(
            exclude, "".join([*lines[: begin + 1], *kept, *lines[end:]]),
            preserve_mode=True, fsync=True, follow_symlinks=True,
        )
        return removed


@dataclass(frozen=True)
class PushResult:
    """Outcome of one push attempt (with the pinned retry). ``skipped``
    marks the no-remote case (:func:`push_if_remote`): nothing to publish
    to, which is success-shaped but must never render as "pushed"."""

    ok: bool
    retried: bool = False  # the pull-rebase-retry path was taken
    rebase_conflict: bool = False
    detail: str = ""
    skipped: bool = False
    #: S-62 (§7.2a.5(5)): true iff the LEDGER's rebase leg met a live
    #: intent STOP — a DISTINCT shape from an ordinary push failure.
    #: ``ok`` stays False (nothing was published), but ``exit_code``
    #: stays 0 (the deliberate asymmetry with the verbs, ruled at the
    #: 02:45 addendum: a refused reconcile is informational on push —
    #: what IS committed republishes, and the stderr line names the
    #: intent).
    intent_stopped: bool = False

    @property
    def exit_code(self) -> int:
        if self.ok or self.intent_stopped:
            return 0
        return EXIT_REBASE_CONFLICT if self.rebase_conflict else EXIT_PUSH_FAILED


def _rebase_in_progress(repo: Path) -> bool:
    gitdir = Path(_git_ok(repo, "rev-parse", "--git-dir").stdout.strip())
    if not gitdir.is_absolute():
        gitdir = Path(repo) / gitdir
    return (gitdir / "rebase-merge").exists() or (gitdir / "rebase-apply").exists()


def push_with_retry(repo: Path, *, is_ledger: bool = False) -> PushResult:
    """The pinned per-verb push. Never raises for push FAILURES — the
    commit is kept and the result says loudly what happened. A push
    TIMEOUT does raise :class:`GitOpsError` (a hang is not a result).

    Lock discipline (audit 2026-07-16 round 3 — the re-scope):

    - The first ``git push`` runs with NO lock. It touches neither index
      nor worktree, so serializing it only made a slow remote everybody
      else's problem.
    - The rebase fallback runs UNDER ``commit_lock(repo)`` — ``pull
      --rebase --autostash`` rewrites this repo's index and worktree, and
      probing showed an unlocked one silently splitting a racing verb's
      ``git mv`` rename in half (module docstring). Taking the lock HERE
      rather than at the call sites is what finally covers HOST pushes:
      every host rebase used to run with no host lock at all, which is the
      exact hazard the lock was justified by.

    ``is_ledger`` (S-62, §7.2a.5(1)): true iff *repo* IS the ledger home
    -- the one fact that decides which lock the rebase leg takes. A
    ledger rebase converts to :func:`intents.ledger_write` (imported
    locally: :mod:`intents` already imports this module, so a
    module-level import here would cycle) and, on a live intent STOP,
    prints the refusal and returns ``intent_stopped=True`` rather than
    raising — no prior recovery covers THIS acquisition (`teach` pushes
    via `push_if_remote` with no `reconcile` on its path; `batch` pushes
    at sheet end likewise; even `push`'s own `reconcile()` ran under an
    earlier, released span), and the push surface's own contract keeps
    exit 0 on a STOP regardless (§7.2a.5(5), the 02:45 addendum). A HOST
    rebase (``is_ledger=False``) is unaffected — its bare
    ``commit_lock(repo)`` stays exactly as it was, outside this
    contract."""
    from . import intents  # local: dodges the intents<->gitops cycle

    first = _git(repo, "push", "-q", timeout=GIT_NETWORK_TIMEOUT)
    if first.returncode == 0:
        return PushResult(ok=True)

    # Non-FF (or any push failure): pull --rebase --autostash, retry ONCE.
    # Re-entrant if the caller already holds it (e.g. `self-learn push`
    # taking it for a repo it is also committing to).
    #
    # `lock` is a NAME bound to whichever lock `is_ledger` selects --
    # test_lock_invariant.py's own recognized idiom (`_is_lock`'s
    # docstring: "lock = commit_lock(r) if r else nullcontext()" is
    # `verbs._host_phase`'s real shape) -- the walker resolves a guarded
    # span through this assignment, so the pull itself stays inlined
    # under ONE `with lock:` rather than split into a closure the walker
    # cannot see is called from inside either branch's lock.
    lock = intents.ledger_write(repo) if is_ledger else commit_lock(repo)
    try:
        with lock:
            if _rebase_in_progress(repo):
                detail = f"rebase already in progress in {repo}. Finish it before retrying."
                print(f"self-learn: PUSH BLOCKED — {detail}", file=sys.stderr)
                return PushResult(ok=False, rebase_conflict=True, detail=detail)
            pull = _git(
                repo, "pull", "--rebase", "--autostash", "-q",
                timeout=GIT_NETWORK_TIMEOUT,
            )
            if pull.returncode == 0:
                pulled_ok, rebase_conflict, detail = True, False, ""
            elif _rebase_in_progress(repo):
                abort = _git(repo, "rebase", "--abort")
                if abort.returncode or _rebase_in_progress(repo):
                    reason = (abort.stderr or abort.stdout).strip() or "rebase still in progress"
                    detail = f"rebase abort failed in {repo}: {reason}"
                    print(f"self-learn: PUSH BLOCKED — {detail}", file=sys.stderr)
                    return PushResult(ok=False, retried=True, rebase_conflict=True, detail=detail)
                pulled_ok, rebase_conflict, detail = (
                    False, True, (pull.stderr or pull.stdout).strip(),
                )
            else:
                pulled_ok, rebase_conflict, detail = (
                    False, False, (pull.stderr or first.stderr).strip(),
                )
            # H-7 clause 2: the re-push is part of THIS span too --
            # `pull --rebase --autostash + re-push`, together, in the repo
            # being rebased, is what the module docstring and
            # `COMMIT_LOCK_TIMEOUT`'s own 2x sizing rationale both name.
            # Returning here (not after the `with`) keeps every exit of a
            # successful pull under the same acquisition the pull itself
            # ran under.
            if not pulled_ok:
                if rebase_conflict:
                    print(
                        "self-learn: PUSH BLOCKED — rebase conflict while syncing "
                        "with the remote. The rebase was aborted and your commit is "
                        "KEPT locally. Resolve the divergence manually (git pull "
                        "--rebase), then run `self-learn push`.",
                        file=sys.stderr,
                    )
                    return PushResult(ok=False, retried=True, rebase_conflict=True, detail=detail)
                print(
                    "self-learn: PUSH FAILED — could not reach/sync the remote. Your "
                    "commit is KEPT locally; run `self-learn push` to retry.",
                    file=sys.stderr,
                )
                return PushResult(ok=False, retried=True, detail=detail)
            second = _git(repo, "push", "-q", timeout=GIT_NETWORK_TIMEOUT)
    except intents.LedgerStoppedError as exc:
        print(str(exc), file=sys.stderr)
        return PushResult(ok=False, retried=True, intent_stopped=True, detail=str(exc))

    if second.returncode == 0:
        return PushResult(ok=True, retried=True)
    print(
        "self-learn: PUSH FAILED after rebase-retry. Your commit is KEPT "
        "locally; run `self-learn push` to retry.",
        file=sys.stderr,
    )
    return PushResult(ok=False, retried=True, detail=second.stderr.strip())


def push_if_remote(repo: Path, *, is_ledger: bool = False) -> PushResult:
    """:func:`push_with_retry` behind the :func:`has_remote` guard — the
    policy every producer uses (audit 2026-07-16 MINOR 7: route /
    route_direct / supersede pushed unguarded, so on a remote-less ledger
    every route exited 3 with a loud PUSH FAILED despite perfect
    commits)."""
    if not has_remote(repo):
        return PushResult(ok=True, skipped=True, detail="no remote configured")
    return push_with_retry(repo, is_ledger=is_ledger)


def unpushed_commits(repo: Path) -> int | None:
    """How many local commits the current branch has beyond its upstream.
    None = unanswerable (no remote, no upstream, detached HEAD) — the
    caller treats that as "nothing to retry here"."""
    if not has_remote(repo):
        return None
    proc = _git(repo, "rev-list", "--count", "@{upstream}..HEAD")
    if proc.returncode != 0:
        return None
    try:
        return int(proc.stdout.strip())
    except ValueError:
        return None


def push_pending(repo: Path) -> PushResult:
    """The bare ``self-learn push`` verb: publish whatever local commits
    exist, with the same pinned retry policy — behind the same no-remote
    guard as every producer (audit 2026-07-16 MAJOR E's class: on the
    remote-less ledger doc 13 §7.1 step 5 creates on purpose, this
    reported a loud "PUSH FAILED" for the entirely normal state of having
    nowhere to publish to yet).

    ``verbs.push_pending``'s only call site for this function passes the
    LEDGER home (`verbs.py`'s own ``entries: [(home, gitops.push_pending
    (home))]``, ahead of every host entry, which reaches
    :func:`push_if_remote` unmodified) — so this always means
    ``is_ledger=True`` (S-62, §7.2a.5(1)); every OTHER ledger-push call
    site in this tree (``teach``, ``reconcile``, ``telemetry``,
    ``miner``, ``worker``, ``verbs._push_ledger``, ``verbs.route``/
    ``supersede``'s own ledger leg) calls THIS function too, rather than
    ``push_if_remote`` directly, for the same reason."""
    return push_if_remote(repo, is_ledger=True)
