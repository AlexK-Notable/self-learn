"""Compile-host registry (doc 13 §3, T-H3): hosts.yaml in the ledger home.

The ledger home holds ONLY ledger data; canon is compiled into HOST repos
that must be registered here first (invariant H-3: compile targets come
from hosts.yaml only — capture is open, canon is registered; no autonomous
process ever writes to an unregistered repo). One file to read to know
where canon may land:

    skills_root: /home/user/repos/claude-skills   # plugins/*/skills/* live here
    projects:
      - path: /home/user/repos/claude-skills      # CLAUDE.md targets

Registration is a CLI verb (``self-learn host add <path> [--skills-root]
[--mode git|plain]``, ``host rebind <slug-or-old-path> <new-path>``,
``host remove <path> [--skills-root | --project]``), never a hand edit
the compilers trust blindly —
:func:`host_add` validates the path (must exist; must be a git repo when
``mode == "git"``, the default), rewrites hosts.yaml, and commits it in
the ledger repo with the pinned subject
``self-learn: host add <kind> <path>``.

Validation is at the GATE, not only at registration (audit 2026-07-16:
``load_hosts`` trusted a hand-edited hosts.yaml blindly, so a typo'd
``skills_root: /home/user/repos`` would CREATE ``/home/user/repos/
CLAUDE.md`` — canon written outside any repo — and only then fail its
commit). :func:`validate_host_path` is the one gate predicate; every
canon-writing path runs it (``verbs._resolve_target``), while
:func:`load_hosts` stays lenient about MISSING/BROKEN entries (so
``host list`` can SHOW a broken entry marked broken instead of exploding)
while being STRICT about unknown shape — an unrecognized key in a project
entry or a ``skills_root`` mapping raises (U-hostmode MODE10): silently
dropping it is a rollback hazard (§4.13), not a crash.

Slugs: :func:`slug_for` keeps Claude Code's ``~/.claude/projects``
readable shape — ``str(resolved path).replace("/", "-")`` — and appends
``-<sha256(resolved)[:8]>`` (audit 2026-07-16 BLOCKER: the readable shape
ALONE is ambiguous — ``/w/a-b`` and ``/w/a/b`` both slug to ``-w-a-b``,
cross-homing one project's lessons into another project's canon). The
hash is taken over the resolved path string, so the slug is stable per
path and collision-free in practice; the readable prefix survives for
humans reading ``projects/``.

**U-hostmode (git-optional canon hosts, §4.1-§4.4).** A registered host
now carries a MODE — ``"git"`` (default; today's behaviour, byte-for-byte)
or ``"plain"`` (no repo required; nothing staged, committed, or pushed
there). :func:`host_mode` is the ONE place a posture is decided — no
other site may infer a posture from repo presence, and no site may infer
user scope from a missing path (MODE9). A plain host is gated by a
``.self-learn-host`` marker file (:data:`MARKER_FILENAME`) the registering
verb writes — the structural analogue of ``.git`` — never by being
writable.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from . import config as _config
from . import attribution, gitops, intents
from .primitives import chrono, fsops, names, procs, yamlio

if TYPE_CHECKING:
    from .records import Record
    from .verbs import TargetSpec

__all__ = [
    "HOST_KINDS",
    "HOST_MODES",
    "INIT_COMMIT_SUBJECT",
    "MARKER_FILENAME",
    "Hosts",
    "HostAddResult",
    "HostModeAgentRefusal",
    "HostSetModeResult",
    "HostsError",
    "MAX_REGISTRATIONS_PER_RUN",
    "POLICY_ACTOR",
    "POLICY_RULE",
    "POLICY_STATEMENT",
    "PolicyChange",
    "PolicyResult",
    "RegistrationRefused",
    "UNDO_ROUTED_CLAUSE",
    "ancestors_of",
    "apply_policy",
    "canon_read_roots",
    "capture_host_path",
    "effective_default_mode",
    "host_add",
    "host_marker_path",
    "host_mode",
    "host_rebind",
    "host_remove",
    "host_path_problem",
    "host_set_mode",
    "host_slug",
    "hosts_path",
    "is_project_host",
    "is_repo_root",
    "load_hosts",
    "policy_changes",
    "policy_commits",
    "policy_mode",
    "policy_undo",
    "removed_hosts",
    "register_plain_project",
    "registration_problem",
    "save_hosts",
    "skill_dir_for",
    "slug_for",
    "unregistered_ancestor_dirs",
    "validate_host_path",
]

#: 13 §7.3/D1: the guard-canon dir for project/user-scope hook records,
#: relative to the registered skills root.
HOOK_CANON_USER_DIR = "hooks/self-learn"

HOST_KINDS = ("skills-root", "project")

#: U-hostmode §4.1/§4.2: the two version-control postures a host may
#: carry. Absent in hosts.yaml == "git" (MODE1) — every entry written
#: before this unit means "git".
HOST_MODES = ("git", "plain")

#: U-hostmode §4.4: the H-3 replacement guard for a plain host — a marker
#: file at the EXACT registered path, written by ``host add --mode
#: plain``, the structural analogue of ``.git``. A hand edit of
#: hosts.yaml naming a plain path cannot conjure this file.
MARKER_FILENAME = ".self-learn-host"


class HostsError(Exception):
    """hosts.yaml is malformed, or a registration was refused."""


class SkillNotFound(HostsError):
    """No matching root skill. Ambiguity and registry errors stay distinct."""


class HostRemoveRefused(HostsError):
    """U-verbs S-54 / HOST1: ``host remove`` refused because >= 1 ROUTED
    record still compiles into the target host. A :class:`HostsError`
    subclass (every existing ``except HostsError`` catch still works),
    distinguished so the CLI can map THIS refusal to exit 1 ("refused,
    nothing written") rather than the 64 every other ``HostsError`` (a
    usage mistake — an unknown/malformed host argument) maps to."""


class HostModeAgentRefusal(HostsError):
    """S-103, as widened by S-109: ``host add``, ``host
    remove``, ``host rebind`` or ``host set-mode`` called from an agent's
    shell with no authority in force. Registration is disclosed consent
    (S-29 / Y-17) and a mode change or a removal is the same kind of act,
    so an agent runs these only under the user's standing grant
    (:func:`grants.authorize`, with ``--note``) or, for an overseer
    question's registration, a proved typed yes. Exit 1, before the lock,
    before any write. Distinguished from the other :class:`HostsError`
    refusals, which are usage mistakes (64)."""


@dataclass(frozen=True)
class Hosts:
    """The parsed registry: one optional skills root + registered
    projects, each carrying a mode (U-hostmode MODE7: the SHAPE of
    ``skills_root``/``projects`` is unchanged — every existing consumer
    that reads them as ``Path | None`` / ``list[Path]`` keeps working
    unedited; the mode rides two NEW, parallel fields nobody pre-existing
    reads)."""

    skills_root: Path | None = None
    projects: list[Path] = field(default_factory=list)
    #: MODE1/MODE2: absent from hosts.yaml == "git".
    skills_root_mode: str = "git"
    #: Keyed by ``str(<resolved project path>)``. Only non-"git" entries
    #: are ever stored (MODE2's byte-identical round-trip for a mode-free
    #: registry falls out of that for free — nothing to look up, nothing
    #: to re-serialize).
    project_modes: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class HostAddResult:
    """N-3 (code gate r3 fold): what `host_add` returns — the updated
    registry, PLUS a structured signal for whether this call repaired a
    missing marker on an already-registered plain host (M-4, code gate
    r2 fold). Previously `host_add` printed "marker restored" directly,
    from inside this LIBRARY function — the one place in this module
    that talked to a terminal. The CLI layer (`cli.py::_cmd_host_inner`)
    now owns that print, keyed off `marker_restored`; every existing
    caller that only reads `.hosts` (the common case) is unaffected."""

    hosts: Hosts
    marker_restored: bool = False


@dataclass(frozen=True)
class HostSetModeResult:
    """What :func:`host_set_mode` did: the updated registry, which
    registration it changed, the mode before and after, whether anything was
    written (``changed`` is False when the host already carried the mode), the
    plain marker repair signal (the same one :class:`HostAddResult` carries),
    and the routed records that compile into this registration (named so the
    CLI can say what the new mode means for them; the records themselves are
    never touched)."""

    hosts: Hosts
    kind: str
    old_mode: str
    new_mode: str
    changed: bool
    marker_restored: bool = False
    routed: tuple[str, ...] = ()
    #: S-109: the lines a switch to git mode took out of
    #: self-learn's own ``info/exclude`` block (files git mode now commits).
    unexcluded: tuple[str, ...] = ()
    #: Gate r1 finding 5: why that cleanup failed, when it did. The mode
    #: switch is committed by then and stands; the CLI warns and exits 0.
    unexclude_error: str | None = None


def slug_for(path: Path | str) -> str:
    """The project bucket's directory name: Claude Code's readable
    projects-dir shape (resolved path, ``/`` → ``-``; the leading ``-``
    from the root slash is deliberate) PLUS a short digest of the resolved
    path.

    The digest is not decoration (audit 2026-07-16 BLOCKER 1): the
    readable shape alone is many-to-one — ``/w/a-b`` and ``/w/a/b`` both
    render ``-w-a-b`` — so two different projects shared one bucket and
    project B's records compiled into project A's CLAUDE.md. Slug =
    ``<readable>-<sha256(resolved)[:8]>``: still greppable by eye, stable
    per path, and injective for any pair of paths that do not also
    collide on SHA-256."""
    return names.project_slug(path)


def host_slug(home: Path | str, path: Path | str, *, scope_kind: str | None = None) -> str:
    """U-hostmode §4.2: the compile record's key — :func:`slug_for` for a
    registered host, and the literal ``"user"`` for the user-scope host
    (``scope_kind == "user"``, which is never registered in hosts.yaml —
    §4.8, USER3). ``home`` is accepted for signature symmetry with
    :func:`host_mode` (a future keying scheme might need it); the current
    implementation does not read the registry."""
    del home
    if scope_kind == "user":
        return "user"
    return slug_for(path)


def hosts_path(home: Path | str) -> Path:
    return Path(home) / "hosts.yaml"


def host_marker_path(path: Path | str) -> Path:
    """U-hostmode §4.4: where the plain-host marker lives for *path*."""
    return Path(path).expanduser().resolve() / MARKER_FILENAME


def _yaml() -> YAML:
    return yamlio.rt_yaml(default_flow_style=False)


def _parse_mode(path: Path, where: str, raw: object) -> str:
    """Shared shape check for a ``mode:`` value found at *where* (a
    project entry or the ``skills_root`` mapping)."""
    if raw is None:
        return "git"
    if not isinstance(raw, str) or raw not in HOST_MODES:
        raise HostsError(
            f"{path}: {where} must be one of {list(HOST_MODES)}, got {raw!r}"
        )
    return raw


def _registry_entry(entry):
    """Ignore surrounding padding that hides an absolute path. An absolute
    name starting at column one may legitimately end in a space on POSIX."""
    value = entry.get("path") if isinstance(entry, dict) else entry
    if isinstance(value, str) and value[:1].isspace():
        trimmed = value.strip()
        if Path(trimmed).is_absolute() or _WINDOWS_SPELLED.match(trimmed) or trimmed.startswith("~/"):
            return {**entry, "path": trimmed} if isinstance(entry, dict) else trimmed
    return entry


def _registry_path(registry: Path, where: str, value: str) -> Path:
    try:
        if "\0" in value:
            raise ValueError("embedded null character")
        return Path(value).expanduser()
    except (ValueError, RuntimeError) as exc:
        raise HostsError(f"{registry}: invalid {where} path {value!r}: {exc}") from exc


def load_hosts(home: Path | str, *, for_write: bool = False) -> Hosts:
    """Parse ``<home>/hosts.yaml``. A missing file is an EMPTY registry
    (nothing registered — every compile gate refuses), never an error;
    a malformed file raises :class:`HostsError` with the exact complaint.

    U-hostmode MODE10: an unrecognized key in a project entry mapping or
    the ``skills_root`` mapping REFUSES — the shipped (pre-unit) parser
    silently dropped one, which is a rollback hazard (§4.13), not merely
    a courtesy here."""
    path = hosts_path(home)
    try:
        if not path.is_file():
            return Hosts()
        # The same parse as `_yaml().load`, done once per text per process
        # (one read command places many hosts); this function only reads it.
        data = yamlio.load_text(path.read_text(encoding="utf-8"), kind="rt-block")
    except (YAMLError, OSError, UnicodeDecodeError) as exc:
        raise HostsError(f"unparseable hosts.yaml at {path}: {exc}") from exc
    if data is None:
        return Hosts()
    if not isinstance(data, dict):
        raise HostsError(f"{path} must be a YAML mapping, got {type(data).__name__}")

    data = dict(data)  # the parsed YAML object may be shared by the read cache
    data["skills_root"] = _registry_entry(data.get("skills_root"))
    if isinstance(data.get("projects"), list):
        data["projects"] = [_registry_entry(entry) for entry in data["projects"]]

    if os.name == "nt":
        from .primitives._capture_windows import local_registry

        data = local_registry(data, for_write=for_write)
    raw_root = data.get("skills_root")
    skills_root: Path | None = None
    skills_root_mode = "git"
    if raw_root is not None:
        if isinstance(raw_root, str):
            skills_root = _registry_path(path, "skills_root", raw_root)
        elif isinstance(raw_root, dict):
            unknown = sorted(set(raw_root) - {"path", "mode"}, key=repr)
            if unknown:
                raise HostsError(
                    f"{path}: skills_root has unrecognized key(s) {unknown} "
                    "— only 'path' and 'mode' are known"
                )
            raw_path = raw_root.get("path")
            if not isinstance(raw_path, str):
                raise HostsError(
                    f"{path}: skills_root.path must be a path string, got {raw_path!r}"
                )
            skills_root = _registry_path(path, "skills_root", raw_path)
            skills_root_mode = _parse_mode(path, "skills_root.mode", raw_root.get("mode"))
        else:
            raise HostsError(
                f"{path}: skills_root must be a path string or a "
                f"{{path: <str>, mode?: <str>}} mapping, got {raw_root!r}"
            )

    projects: list[Path] = []
    project_modes: dict[str, str] = {}
    raw_projects = data.get("projects")
    if raw_projects is not None:
        if not isinstance(raw_projects, list):
            raise HostsError(f"{path}: projects must be a list, got {raw_projects!r}")
        for i, entry in enumerate(raw_projects):
            if isinstance(entry, str) and entry.strip():
                projects.append(_registry_path(path, f"projects[{i}]", entry))
            elif isinstance(entry, dict) and isinstance(entry.get("path"), str):
                unknown = sorted(set(entry) - {"path", "mode"}, key=repr)
                if unknown:
                    raise HostsError(
                        f"{path}: projects[{i}] has unrecognized key(s) "
                        f"{unknown} — only 'path' and 'mode' are known"
                    )
                p = _registry_path(path, f"projects[{i}]", entry["path"])
                projects.append(p)
                mode = _parse_mode(path, f"projects[{i}].mode", entry.get("mode"))
                if mode != "git":
                    try:
                        key = names.registration_key(p.resolve())
                    except (OSError, ValueError, RuntimeError) as exc:
                        raise HostsError(f"{path}: invalid projects[{i}] path {p}: {exc}") from exc
                    project_modes[key] = mode
            else:
                raise HostsError(
                    f"{path}: projects[{i}] must be a path string or a "
                    f"{{path: <str>, mode?: <str>}} mapping, got {entry!r}"
                )
    return Hosts(
        skills_root=skills_root,
        projects=projects,
        skills_root_mode=skills_root_mode,
        project_modes=project_modes,
    )


#: A registry path spelled for Windows: a drive letter and a separator, or a
#: backslash UNC share.
_WINDOWS_SPELLED = re.compile(r"[A-Za-z]:[\\/]|\\\\")


def _other_platform_path(value: str) -> bool:
    """Whether a registry path is spelled for the other platform: on Linux
    a Windows drive or backslash UNC path; on Windows a path with no drive
    or share (the capture profile's own test, ``local_registry``). A pure
    string test: nothing on disk is consulted."""
    if os.name == "nt":
        return not Path(value).is_absolute()
    return _WINDOWS_SPELLED.match(value) is not None


def refuse_shared_registry(home: Path | str) -> None:
    """Fix round 2 (S-191): a command that rewrites the host
    registry refuses, before any write, while the registry holds an entry
    spelled for the other platform. The registry has one skills-root slot
    and no machine identity, so a write could not keep the other system's
    entries faithfully. Reads keep their local view. A file that cannot be
    parsed is left to :func:`load_hosts`, which reports it as before."""
    path = hosts_path(home)
    if not path.is_file():
        return
    try:
        data = _yaml().load(path.read_text(encoding="utf-8"))
    except (YAMLError, OSError, UnicodeDecodeError):
        return
    if not isinstance(data, dict):
        return
    entries = [("skills_root", data.get("skills_root"))]
    projects = data.get("projects")
    if isinstance(projects, list):
        entries += [(f"projects[{i}]", entry) for i, entry in enumerate(projects)]
    for where, entry in entries:
        entry = _registry_entry(entry)
        value = entry.get("path") if isinstance(entry, dict) else entry
        if isinstance(value, str) and value and _other_platform_path(value):
            raise HostsError(
                f"{path}: {where} is {value!r}, a path from another platform; a "
                "registry shared between platforms is not supported for host "
                "changes yet"
            )


def save_hosts(home: Path | str, hosts: Hosts) -> Path:
    """Serialize the registry back to ``<home>/hosts.yaml`` (canonical
    shape: ``skills_root`` scalar + ``projects`` list of path mappings).

    U-hostmode MODE2: ``mode`` is emitted ONLY when it is not the default
    ("git") — so a registry with every host in git mode round-trips
    byte-identically to what this function produced before this unit."""
    path = hosts_path(home)
    if hosts.skills_root is None:
        root_value = None
    elif hosts.skills_root_mode != "git":
        root_value = {"path": str(hosts.skills_root), "mode": hosts.skills_root_mode}
    else:
        root_value = str(hosts.skills_root)
    projects_value = []
    for p in hosts.projects:
        mode = hosts.project_modes.get(names.registration_key(Path(p).resolve()), "git")
        entry = {"path": str(p)}
        if mode != "git":
            entry["mode"] = mode
        projects_value.append(entry)
    data = {"skills_root": root_value, "projects": projects_value}
    buf = io.StringIO()
    _yaml().dump(data, buf)
    # Sprint 2 M-I (D6): hosts.yaml is a config-file class -- people
    # symlink config files into dotfile repos, so follow_symlinks=True
    # (writes through the link to its real target, never refuses it).
    fsops.atomic_write(path, buf.getvalue(), preserve_mode=True, fsync=True, follow_symlinks=True)
    return path


def is_project_host(hosts: Hosts, path: Path | str) -> bool:
    """True iff *path* (resolved) is a registered project host."""
    target = names.registration_key(Path(path).resolve())
    return any(names.registration_key(Path(p).resolve()) == target for p in hosts.projects)


def _check_registration(registration: str | None) -> None:
    """S-82: a named registration is one of :data:`HOST_KINDS`."""
    if registration is not None and registration not in HOST_KINDS:
        raise HostsError(
            f"registration must be one of {list(HOST_KINDS)}, got {registration!r}"
        )


def host_mode(
    home: Path | str, path: Path | str, *, registration: str | None = None
) -> str:
    """U-hostmode §4.1: THE ONE resolver for a registered host's posture.
    Returns ``"git"`` for a registered git-mode host, an UNREGISTERED
    path (the pre-existing, safe default), or a path that fails to
    resolve; returns ``"plain"`` only for a path this registry names as
    plain (project entry or ``skills_root``, exact resolved-path match).

    ``registration`` (S-82, 2026-10-08): the registration the write goes
    through -- ``"skills-root"`` or ``"project"`` (:data:`HOST_KINDS`).
    One repository may be registered twice, as the skills root and as a
    project host, each in its own mode (claude-skills: the root ``git``,
    the project ``plain``), so a path alone does not name a mode. Named,
    the answer is that registration's own mode; a path with no entry of
    that kind falls back to the path-only answer below, so the keyword
    changes the result only for a path registered both ways. Every
    caller in ``src`` names one (pinned by
    ``tests/test_double_registration.py``); ``None`` keeps the path-only
    answer, which checks the skills root first.

    No other site may decide a posture (MODE9) — a caller with a
    :class:`~self_learn.verbs.TargetSpec` reads ``spec.mode`` (computed
    HERE, once, at resolve time), never re-derives one from ``.git``
    presence."""
    _check_registration(registration)
    hosts = load_hosts(home)
    try:
        target = Path(path).expanduser().resolve()
    except OSError:
        return "git"
    root_mode: str | None = None
    if hosts.skills_root is not None:
        try:
            if names.registration_key(Path(hosts.skills_root).expanduser().resolve()) == names.registration_key(target):
                root_mode = hosts.skills_root_mode
        except OSError:
            pass
    project_mode: str | None = None
    for p in hosts.projects:
        try:
            resolved = Path(p).expanduser().resolve()
        except OSError:
            continue
        if names.registration_key(resolved) == names.registration_key(target):
            project_mode = hosts.project_modes.get(names.registration_key(resolved), "git")
            break
    if registration == "project" and project_mode is not None:
        return project_mode
    if root_mode is not None:
        return root_mode
    if project_mode is not None:
        return project_mode
    return "git"


def effective_default_mode(home: Path | str) -> str:
    """U-hostmode MODE3: the default mode for a NEWLY registered host —
    a thin re-export of :func:`config.effective_default_mode`, kept here
    too so a caller resolving hosts-registry concerns never needs a
    second import."""
    return _config.effective_default_mode(home)


def _is_git_repo(path: Path) -> bool:
    try:
        proc = procs.run_command(
            ["git", "-C", str(path), "rev-parse", "--is-inside-work-tree"],
            timeout=gitops.GIT_LOCAL_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return False
    return proc.returncode == 0 and proc.stdout.strip() == "true"


#: 09 §11 Y-17 / 13 §3: the pinned subject of the ``--init`` leg's empty
#: root commit. Best-effort-ONCE (F7): a zero-commit repo already counts
#: as a root, so after a failed empty commit the retry skips the init leg
#: entirely and this subject may never exist for that host.
INIT_COMMIT_SUBJECT = "self-learn: init for host registration"


def is_repo_root(path: Path | str) -> bool:
    """The Y-17 predicate (09 §11 Y-17 decision 2 / 13 §3): is the EXACT
    resolved path itself a git repository ROOT — i.e. its own ``git -C
    <path> rev-parse --show-toplevel``? The existing is-inside-work-tree
    check cannot carry this decision: it answers TRUE for a path
    swallowed by a PARENT repo's work tree. A ZERO-COMMIT repo counts as
    a root (F7 — ``--show-toplevel`` resolves before the first commit).

    CLI-owned and IMPORTED by the ui server for its ``needs_init``
    derivation at arm and confirm (the ``canon_read_roots()`` posture —
    one implementation, both sides of the seam, never a second)."""
    target = Path(path).expanduser()
    if not target.is_dir():
        return False
    target = target.resolve()
    try:
        proc = procs.run_command(
            ["git", "-C", str(target), "rev-parse", "--show-toplevel"],
            timeout=gitops.GIT_LOCAL_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return False
    if proc.returncode != 0:
        return False
    toplevel = proc.stdout.strip()
    return bool(toplevel) and Path(toplevel).resolve() == target


def project_registration_info(home: Path, path: str | None) -> dict:
    """Registration choices for a recorded project, before the owner selects a mode."""
    out = dict(path=path, registered=False, default_mode=effective_default_mode(home),
               needs_init=None, error=None)
    if not path:
        return {**out, "error": "No recorded project folder for this bucket"}
    registry = load_hosts(home)
    registered = is_project_host(registry, path)
    problem = host_path_problem(home, path, "project", mode="plain", check_marker=False)
    return {**out, "registered": registered, "error": problem,
            "needs_init": None if problem else not is_repo_root(path)}


def _identity_missing_message(target: Path) -> str:
    """``host add --init``'s refusal when Git has no name or email
    (S-203): nothing was registered, and a retry skips the
    ``git init`` it already did."""
    return (
        f"Git has no name or email set, so {target} was initialized but its "
        "first commit could not be made; nothing was registered.\nself-learn "
        "leaves that choice to you. Set them once, then run the same "
        "self-learn host add again:\n" + gitops.identity_commands_text()
    )


def _init_for_registration(path: Path | str) -> None:
    """The ``--init`` leg (09 §11 Y-17 semantics matrix; 13 §3 mirror):
    make the exact path a committable repo BEFORE the standard
    validation runs. Callers run this AFTER the pure-argument refusals
    (kind validity, ledger-home existence, ``--mode plain --init`` —
    F6: an invalid invocation must never leave an initialized repo
    behind) and BEFORE :func:`validate_host_path`. ``--init`` is a
    GIT-mode-only convenience (U-hostmode §4.2) — callers refuse the
    combination ``--mode plain --init`` before this ever runs.

    Matrix rows realized here:

    - path IS already a repo root (zero-commit included — F7): no-op;
      preserves ``host add``'s idempotency and absorbs the arm→confirm
      becomes-repo race instead of failing the confirm;
    - path is a directory and NOT a root — including inside a parent
      repo's work tree (nested repos are acceptable and intended):
      ``git init`` at the exact path + an empty root commit with
      :data:`INIT_COMMIT_SUBJECT`;
    - path missing OR a regular file: clean refusal in this verb's own
      words, never a fall-through to raw git stderr (F8) — ``--init``
      initializes existing directories only, it creates nothing;
    - root-commit failure (unset git identity is the realistic case):
      raise with git's stderr and NO hosts.yaml mutation. Honesty pin:
      init is not transactional with the add — the path stays an
      initialized zero-commit repo (harmless), and the retry no-ops
      this leg entirely (best-effort-ONCE, F7)."""
    target = Path(path).expanduser()
    if is_repo_root(target):
        return
    if not target.is_dir():
        what = "is a regular file, not a directory" if target.exists() else "does not exist on disk"
        raise HostsError(
            f"--init initializes existing directories only — {target} "
            f"{what}; create the project directory first, then re-run"
        )
    target = target.resolve()
    # M-G: LOCAL git calls (init/commit --allow-empty) — same bound as
    # every other local git call in this module (:func:`_is_git_repo`,
    # :func:`is_repo_root`), now routed through the bounded primitive
    # instead of a bare, unbounded `subprocess.run`.
    from .primitives import procs

    try:
        init = procs.run_bounded(
            ["git", "init", str(target)], timeout=gitops.GIT_LOCAL_TIMEOUT
        )
    except procs.BoundedTimeout as exc:
        raise HostsError(f"git init {target} did not finish: {exc}") from exc
    if init.returncode != 0:
        raise HostsError(f"git init {target} failed: {init.stderr.strip()}")
    # S-203: asked after `git init` (the new repository's own
    # config is what the commit reads) and again after a failed commit.
    if gitops.identity_missing(target):
        raise HostsError(_identity_missing_message(target))
    try:
        commit = procs.run_bounded(
            ["git", "-C", str(target), "commit", "--allow-empty", "-m", INIT_COMMIT_SUBJECT],
            timeout=gitops.GIT_LOCAL_TIMEOUT,
        )
    except procs.BoundedTimeout as exc:
        raise HostsError(
            f"{target} was initialized (git init) but the empty root "
            f"commit did not finish: {exc} — nothing was registered; the "
            "path stays a zero-commit repo and a retry skips the init "
            "step (inspect the repo by hand, then re-run)"
        ) from exc
    if commit.returncode != 0:
        if gitops.identity_missing(target):
            raise HostsError(_identity_missing_message(target))
        raise HostsError(
            f"{target} was initialized (git init) but the empty root "
            f"commit failed: {commit.stderr.strip()} — nothing was "
            "registered; the path stays a zero-commit repo and a retry "
            "skips the init step (fix your git identity or commit in "
            "the repo yourself, then re-run)"
        )


def host_path_problem(
    home: Path | str,
    path: Path | str,
    kind: str,
    *,
    mode: str | None = None,
    check_marker: bool = True,
) -> str | None:
    """The ONE host-path predicate (audit 2026-07-16 MAJOR 6): a host path
    must exist on disk, be SOUND for its registered mode, and MUST NOT be
    the ledger home itself (the ledger holds ledger data; canon compiled
    into it would make the source of truth its own host — doc 13 §2's
    three layers). Returns a human sentence naming the offending entry and
    the verb that fixes it, or None when the entry is sound.

    U-hostmode §4.4: "sound for its mode" means a git work tree for a
    ``git``-mode entry (unchanged) or the :data:`MARKER_FILENAME` marker
    for a ``plain``-mode entry — the H-3 replacement guard: a hand-edited
    hosts.yaml naming a plain path with no marker is refused here, before
    any commit (GATE2), exactly as a typo'd git entry always was.

    Used at registration (:func:`host_add`, BOTH modes — N-2, code gate
    r2 fold: `mode=` plus `check_marker=` below closes the LAST reason
    this function "cannot be reused" for that leg's own validation) AND
    at every canon-writing gate (``verbs._resolve_target``) — hosts.yaml
    is data, and data that only gets checked when it is written is data
    nobody checks.

    ``mode`` supplies the mode chosen by a caller. Rebind carries the
    source registration's mode to an unregistered destination and checks
    it against any existing destination registration. Without an explicit
    mode, validation reads the registration at the supplied path.

    ``check_marker`` (N-2, code gate r2 fold): ``False`` skips the PLAIN-
    mode marker-presence check — :func:`host_add`'s own case for a NEW
    plain registration, whose marker does not exist yet BY DESIGN (this
    call runs BEFORE :func:`_write_host_marker`, not after; demanding the
    marker here would refuse every first-time plain registration).
    ``True`` (the default) is every other caller's byte-identical
    behaviour — route-time gates and an already-registered host's
    idempotent re-add (M-4) both need the real check."""
    target = Path(path).expanduser()
    label = f"{kind} host {target}"
    if os.name == "nt":
        problem = _windows_host_link_problem(target, label)
        if problem is not None:
            return problem
    if not target.is_dir():
        return (
            f"{label} does not exist on disk — the repo moved or was "
            f"removed; re-point it with `self-learn host rebind {target} "
            "<new-path>` (or `self-learn host remove` it)"
        )
    target = target.resolve()
    resolved_mode = mode if mode is not None else host_mode(home, target, registration=kind)
    if resolved_mode == "plain":
        if check_marker and not (target / MARKER_FILENAME).is_file():
            return (
                f"{label} is registered plain but carries no "
                f"{MARKER_FILENAME} marker — a hand-edited hosts.yaml "
                "entry, or the marker was removed; re-register it with "
                "`self-learn host add --mode plain`"
            )
    elif not _is_git_repo(target):
        return (
            f"{label} is not a git repo — canon hosts must be committable "
            "in git mode (doc 13 §4 two-phase routing; or register it "
            "`--mode plain`); fix hosts.yaml via `self-learn host add` / "
            "`host rebind`"
        )
    if Path(home).expanduser().resolve() == target:
        return (
            f"{label} IS the ledger home — the ledger is the source of "
            "truth, never a canon host (doc 13 §2); re-point it with "
            "`self-learn host rebind` or remove the entry"
        )
    return None


def _windows_host_link_problem(target: Path, label: str) -> str | None:
    """Windows: a junction or symbolic link (any name-surrogate reparse
    point, ``fsops.is_link``) AT a host's own entry, before anything
    resolves it. Every level below a skills root is already checked for
    links on the way to a write (``skill_scripts._safe``) and ``host
    add`` refuses one at registration (``_capture_windows.checked_path``),
    but the gates read the registered path through ``resolve()``, which
    follows a link swapped in at the entry itself. Only the entry is
    inspected, never a folder above it."""
    try:
        linked = fsops.is_link(target)
    except OSError as exc:
        return f"{label} cannot be checked for a link ({exc})"
    if not linked:
        return None
    return (
        f"{label} is a junction or symbolic link — on Windows a host is "
        "registered by its real folder, so a write never follows a link "
        "at its root; `self-learn host remove` this entry and `self-learn "
        "host add` the folder the link points at"
    )


def _windows_registered_link_problem(hosts: Hosts, target: Path) -> str | None:
    """Windows, ``host set-mode``: the registered entries that name
    *target* (the skills root and the project entries, compared as
    :func:`is_project_host` compares them) are checked for a link at their
    own stored, unresolved path before anything is written. A user who
    names the real folder behind a registered junction would otherwise
    match that entry through the junction and get a marker written for a
    registration that every gate refuses."""
    key = names.registration_key(target)
    entries = [Path(p) for p in hosts.projects]
    if hosts.skills_root is not None:
        entries.append(Path(hosts.skills_root))
    for entry in entries:
        stored = entry.expanduser()
        problem = _windows_host_link_problem(stored, f"registered host {stored}")
        if problem is None:
            continue
        try:
            same = names.registration_key(stored.resolve()) == key
        except (OSError, ValueError):
            same = False
        if same:
            return problem
    return None


def validate_host_path(
    home: Path | str, path: Path | str, kind: str, *, mode: str | None = None
) -> Path:
    """:func:`host_path_problem` as a gate: raise :class:`HostsError` on a
    bad entry, else return the resolved path. ``mode`` (M-12) threads
    straight through — see :func:`host_path_problem`'s own docstring."""
    problem = host_path_problem(home, path, kind, mode=mode)
    if problem is not None:
        raise HostsError(problem)
    return Path(path).expanduser().resolve()


def _now_iso() -> str:
    return chrono.now_iso()


def _exclude_host_marker(marker: Path) -> None:
    """S-97: a plain host never has its tracked files edited, so
    the marker must not show in the repo's ``git status``. When the marker
    sits in a git work tree, is not tracked, and git does not already
    ignore it (a committed ``.gitignore`` may), put its one line in the
    repo's private ``info/exclude`` block (:func:`gitops.ensure_excluded`,
    idempotent, only self-learn's own block). Outside every work tree
    nothing is done. A TRACKED marker is left alone (a tracked file cannot
    be hidden by an ignore line). Runs BEFORE the marker is written."""
    real = Path(os.path.realpath(marker))
    repo = gitops.work_tree_of(real)
    if repo is None:
        return
    rel = real.relative_to(repo).as_posix()
    if gitops.in_index_or_head(repo, rel):
        return
    if gitops.check_ignore(repo, real):
        return
    gitops.ensure_excluded(repo, [gitops.exclude_pattern(rel)])


def _write_host_marker(home: Path, target: Path) -> Path:
    """U-hostmode §4.4: one line naming the registering ledger home and
    an ISO timestamp — the structural analogue of ``.git``. Written
    BEFORE the ledger commit (mirrors ``--init``'s own honesty caveat:
    not transactional with the hosts.yaml write; a failed commit leaves
    an orphan marker, which is harmless and idempotent to re-register
    over). Guarded by the SAME plain-host lock a route/recompile would
    take against this exact path (``test_lock_invariant``'s structural
    walker: every repo-truth write needs a recognised lock on its path,
    and a fresh registration is no exception)."""
    marker = host_marker_path(target)
    with gitops.host_lock(target, "plain"):
        _exclude_host_marker(marker)
        # Sprint 3 M-I wave 3 (D6): host canon -- follow_symlinks=True,
        # same reasoning as compilers.py's host-canon writes.
        fsops.atomic_write(
            marker,
            f"home={Path(home).expanduser().resolve()} at={_now_iso()}\n",
            preserve_mode=True,
            fsync=True,
            follow_symlinks=True,
        )
    return marker


def _validate_add_arguments(home: Path, kind: str, mode: str, init: bool) -> None:
    if kind not in HOST_KINDS:
        raise HostsError(f"kind must be one of {list(HOST_KINDS)}, got {kind!r}")
    if mode not in HOST_MODES:
        raise HostsError(f"mode must be one of {list(HOST_MODES)}, got {mode!r}")
    if mode == "plain" and init:
        raise HostsError(
            "--mode plain --init makes no sense — --init only initializes "
            "a GIT repo (a plain host needs no repo at all); drop one flag"
        )
    if not home.is_dir():
        raise HostsError(f"ledger home {home} does not exist")


def host_add(
    home: Path | str,
    path: Path | str,
    kind: str,
    *,
    init: bool = False,
    mode: str = "git",
    note: str | None = None,
) -> HostAddResult:
    """The ``host add`` verb's backing function (doc 13 §3): validate the
    path (must exist; must be a git repo when ``mode == "git"``), rewrite
    hosts.yaml, and commit it in the LEDGER repo — pinned subject
    ``self-learn: host add <kind> <path>``. Idempotent: re-adding an
    already-registered host with the SAME mode changes nothing and
    commits nothing; re-adding with a DIFFERENT mode REFUSES (MODE6,
    U-hostmode R-f: ``host add`` never changes a mode; a person changes
    one in place with ``host set-mode``, S-103, or by ``host
    remove`` + ``host add --mode``).

    ``init`` (09 §11 Y-17, 2026-07-18): run the ``--init`` leg
    (:func:`_init_for_registration`) between the pure-argument refusals
    and the path validation — validation ordering is normative (F6): the
    read-only kind/ledger-home/mode refusals FIRST (an invalid kind or an
    incoherent ``--mode plain --init`` must never leave an initialized
    repo behind), then init, then the path validation + idempotency
    exactly as they run today. Without ``init``, behavior is
    byte-unchanged for ``mode == "git"``.

    ``mode`` (U-hostmode MODE4): ``"plain"`` skips the git-repo
    requirement entirely and writes :data:`MARKER_FILENAME` instead. Its
    soundness check DOES reuse :func:`host_path_problem` now (N-2, code
    gate r2 fold: passing ``mode=`` explicitly sidesteps hosts.yaml not
    carrying the entry yet — its ``host_mode`` lookup would otherwise
    read "unregistered ⇒ git", the wrong answer mid-registration — and
    ``check_marker=False`` skips the one check that genuinely cannot fire
    here: a NEW plain registration's marker does not exist until AFTER
    this validation passes).

    Lock discipline (audit 2026-07-16 round 7 BLOCKER 1): the lock opens
    BEFORE :func:`save_hosts`, not at the commit. hosts.yaml is TRACKED,
    so a rewrite of it is exactly what a racing ``pull --rebase
    --autostash`` stashes and then restores into a conflict — the same
    window round 3 closed in ``verbs.py`` and left open here.

    From an agent's shell it runs only with an authority in force
    (:func:`attribution.refuse_unless_authorized`; S-109)."""
    attribution.refuse_unless_authorized("host add", HostModeAgentRefusal)
    return _host_add(home, path, kind, init=init, mode=mode, note=note)


def _host_add(
    home: Path | str,
    path: Path | str,
    kind: str,
    *,
    init: bool = False,
    mode: str = "git",
    note: str | None = None,
) -> HostAddResult:
    """:func:`host_add` without the agent-shell check (S-112). Its
    other caller is :func:`register_plain_project`, self-learn's own plain
    registration (decision 5): an act of the overseer's, not of whatever
    shell started the run, so the shell's markers are not asked."""
    home = Path(home)
    _validate_add_arguments(home, kind, mode, init)
    refuse_shared_registry(home)
    with intents.ledger_write(home) as recovered:
        intents.announce_recovered(recovered)
        refuse_shared_registry(home)
        return _add_locked(home, path, kind, init, mode, note)


def _add_locked(
    home: Path, path: Path | str, kind: str, init: bool, mode: str, note: str | None,
) -> HostAddResult:
    if os.name == "nt":
        from .primitives._capture_windows import checked_path, verify_project

        try:
            checked_path(home, hosts_path(home))
            load_hosts(home, for_write=True)
            if kind == "project":
                verify_project(home, Path(path).expanduser())
            host = Path(path).expanduser()
            checked_path(host, host / ".git")
            if mode == "plain":
                checked_path(host, host / MARKER_FILENAME)
        except ValueError as exc:
            raise HostsError(str(exc)) from exc
    if init:
        _init_for_registration(path)

    target = Path(path).expanduser()
    if not target.is_dir():
        raise HostsError(
            f"{kind} host {target} does not exist on disk — the repo "
            f"moved or was removed; re-point it with `self-learn host "
            f"rebind {target} <new-path>` (or `self-learn host remove` it)"
        )
    target = target.resolve()

    # U-hostmode M-11 (code gate r1 fold): the mode-flip/already-
    # registered refusal (MODE6) must run BEFORE the git-repo-soundness
    # check, in BOTH directions. Pre-fold this ran AFTER it, so a
    # PLAIN-registered host re-added with `mode="git"` hit the git-repo
    # check first — it is not (and was never expected to be) a git
    # repo, so THAT refusal fired instead of MODE6's, masking the repair
    # it names (`host remove` + `host add --mode`). The git→plain
    # direction never showed this: the git-repo check only RUNS for
    # `mode == "git"`, so a plain re-add skipped straight past it to the
    # (correctly ordered, even before this fix) mode-flip check below —
    # which is exactly why only that one direction had a test.
    hosts = load_hosts(home)
    existing_mode: str | None = None
    if kind == "skills-root":
        if (hosts.skills_root is not None
                and names.registration_key(hosts.skills_root.resolve()) == names.registration_key(target)):
            existing_mode = hosts.skills_root_mode
    else:
        if is_project_host(hosts, target):
            existing_mode = host_mode(home, target, registration="project")

    if existing_mode is not None and existing_mode != mode:
        # S-82: name the registration on both commands. A bare `host
        # remove` drops EVERY registration of the path (claude-skills is
        # the skills root and a project host), and an `add` without
        # `--skills-root` registers a project.
        which = "--skills-root" if kind == "skills-root" else "--project"
        add_flag = " --skills-root" if kind == "skills-root" else ""
        raise HostsError(
            f"{kind} host {target} is already registered as "
            f"{existing_mode!r}; `host add` never changes a mode. Run "
            f"`self-learn host set-mode {target} {mode} {which}` in your own "
            "terminal to change it in place (S-103), or `self-learn "
            f"host remove {target} {which}` then `self-learn host add "
            f"{target}{add_flag} --mode {mode}`"
        )

    # N-2 (code gate r2 fold): the git-repo-soundness and ledger-home
    # checks are exactly `host_path_problem`'s own (`check_marker=False`
    # — a NEW plain registration's marker does not exist yet BY DESIGN,
    # see its own docstring); MUST run here, AFTER the mode-flip check
    # above (M-11's pinned ordering — a mode flip must never be masked
    # by the git-repo check firing first), never before it. Existence
    # was already confirmed at the top of this function; `target` is
    # already resolved, so this re-checks it (harmlessly) on the way to
    # the two checks that matter here.
    problem = host_path_problem(home, target, kind, mode=mode, check_marker=False)
    if problem is not None:
        raise HostsError(problem)

    if existing_mode is not None:
        # U-hostmode M-4 (code gate r2 fold): idempotent re-registration
        # of an ALREADY-registered same-mode plain host repairs a
        # missing marker instead of silently returning "nothing to do".
        # The marker is the artifact THIS registration owns (§4.4's
        # ".git" analogue), and `host_path_problem`'s own refusal
        # (hosts.py, "carries no {MARKER_FILENAME} marker") names this
        # EXACT command as the repair. Before this fix, running the
        # named repair returned rc 0 with a success line and left the
        # host broken (gate r2 M-4's probe: "MARKER RESTORED BY THE
        # NAMED REPAIR: False") — the named repair must repair.
        marker_restored = False
        if mode == "plain" and not (target / MARKER_FILENAME).is_file():
            _write_host_marker(home, target)
            marker_restored = True
        elif mode == "plain":
            # S-97: a plain host registered before the exclude
            # line existed gets it on re-registration (idempotent).
            _exclude_host_marker(target / MARKER_FILENAME)
        # already registered, same mode — nothing else to do
        return HostAddResult(hosts=hosts, marker_restored=marker_restored)

    if kind == "project":
        from . import project_skills
        for _, skill in project_skills.bindings(home, target):
            if mode != skill.mode:
                raise HostsError(f"Project skill {skill.name} requires its original {skill.mode} mode")

    if mode == "plain":
        _write_host_marker(home, target)

    if kind == "skills-root":
        hosts = Hosts(
            skills_root=target,
            projects=hosts.projects,
            skills_root_mode=mode,
            project_modes=hosts.project_modes,
        )
    else:
        new_modes = dict(hosts.project_modes)
        if mode != "git":
            new_modes[names.registration_key(target)] = mode
        hosts = Hosts(
            skills_root=hosts.skills_root,
            projects=[*hosts.projects, target],
            skills_root_mode=hosts.skills_root_mode,
            project_modes=new_modes,
        )

    message = f"self-learn: host add {kind} {target}"
    # BLOCKER 4: scoped like every producer. Round 7 BLOCKER 1: and the
    # lock now opens before the FIRST mutation (save_hosts), not at stage.
    # M-W (D7): hosts.yaml's write has NO path-shape match in
    # `reconcile._RECONCILABLE_HOME` at all (closed by this same move —
    # see reconcile.py) but the intent still brackets it: a crash here
    # can catch hosts.yaml mid-write (fsops.atomic_write is itself
    # atomic, so that specific window is already safe) OR, more to the
    # point, between the write landing and the commit — exactly the
    # ordinary orphan shape, just with a recorded subject that survives
    # the round-trip instead of reconcile's generic one.
    intent = intents.begin(home, "host_add", [hosts_path(home)], message)
    yaml_path = save_hosts(home, hosts)
    intents.complete(intent)
    _commit_or_half_written(home, [yaml_path], message, note)
    intents.finish(intent)
    return HostAddResult(hosts=hosts, marker_restored=False)


def host_set_mode(
    home: Path | str,
    path: Path | str,
    mode: str,
    *,
    registration: str | None = None,
    note: str | None = None,
) -> HostSetModeResult:
    """``host set-mode <path> <mode>`` (S-103, cures M6.1): change a
    registered host's mode in place, in one ledger commit (pinned subject
    ``self-learn: host set-mode <kind> <path> <old> → <new>``). Before this,
    the only route was ``host remove`` then ``host add --mode``, two commits
    with the compile gate shut between them.

    It is a PERSON-ONLY command. From an agent's shell
    (:func:`settings.agent_caller`, the detection S-92 uses for tier-C
    settings) with no authority in force it raises
    :class:`HostModeAgentRefusal` before anything else: before the lock,
    before a marker is written, and also for a request that would change
    nothing. Registration is disclosed consent (S-29 / Y-17) and changing
    the mode is the same kind of act. The authority is the user's standing
    grant (the CLI's ``--note``, :func:`grants.authorize`) or a typed yes
    the overseer proved for a ``register: {action: set-mode}`` question
    (S-109); the commit then says ``By: agent``. Never part of
    a sheet (``batch`` refuses every ``host`` verb).

    What it changes: the registration's ``mode`` in ``hosts.yaml``, and, going
    to ``plain``, the :data:`MARKER_FILENAME` marker (with its private
    ``info/exclude`` line, exactly as ``host add --mode plain`` writes it,
    BEFORE the ledger commit). What it never touches: the bucket, the
    records, the compile records, and, going to ``git``, the marker, which is
    left in place like ``host remove`` leaves it (a later flip back needs
    it). Going to ``git`` needs a git work tree at the path, the same check
    ``host add`` makes.

    *registration* names which of a path's registrations changes
    (``"skills-root"`` or ``"project"``); it is required only when the path
    is registered both ways (S-82), because each carries its own mode.
    Idempotent: a host already in *mode* writes nothing (a plain host's
    missing marker is restored, as ``host add`` does). Lock discipline is
    ``host_add``'s: the ledger lock opens before ``hosts.yaml`` is rewritten."""
    attribution.refuse_unless_authorized("host set-mode", HostModeAgentRefusal)
    return _host_set_mode(home, path, mode, registration=registration, note=note)


def _host_set_mode(
    home: Path | str,
    path: Path | str,
    mode: str,
    *,
    registration: str | None = None,
    note: str | None = None,
    subject_suffix: str = "",
) -> HostSetModeResult:
    """:func:`host_set_mode` without the agent-shell check (S-112).
    Its other caller is :func:`apply_policy`, which runs in code (the serve
    daemon's daily step) and applies a rule the user typed, so no shell's
    markers are asked. *subject_suffix* is appended to the pinned subject
    (the policy's `` (policy)``)."""
    _check_registration(registration)
    home = Path(home)
    if mode not in HOST_MODES:
        raise HostsError(f"mode must be one of {list(HOST_MODES)}, got {mode!r}")
    if not home.is_dir():
        raise HostsError(f"ledger home {home} does not exist")
    refuse_shared_registry(home)
    with intents.ledger_write(home) as recovered:
        intents.announce_recovered(recovered)
        refuse_shared_registry(home)
        return _set_mode_locked(home, path, mode, registration, note, subject_suffix)


def _set_mode_locked(
    home: Path, path: Path | str, mode: str, registration: str | None,
    note: str | None, subject_suffix: str,
) -> HostSetModeResult:
    target = Path(path).expanduser()
    if os.name == "nt":
        linked = _windows_host_link_problem(target, f"host {target}")
        if linked is not None:
            raise HostsError(linked)
    if not target.is_dir():
        raise HostsError(
            f"host {target} does not exist on disk — the repo moved or was "
            f"removed; re-point it with `self-learn host rebind {target} "
            "<new-path>` (or `self-learn host remove` it)"
        )
    target = target.resolve()

    hosts = load_hosts(home)
    root_hit = (
        hosts.skills_root is not None
        and names.registration_key(Path(hosts.skills_root).expanduser().resolve()) == names.registration_key(target)
    )
    project_hit = is_project_host(hosts, target)
    if os.name == "nt":
        linked = _windows_registered_link_problem(hosts, target)
        if linked is not None:
            raise HostsError(linked)
    if not root_hit and not project_hit:
        raise HostsError(
            f"{target} is not a registered host — `self-learn host add {target} "
            f"--mode {mode}` registers it (set-mode changes a registered host only)"
        )
    if registration is None:
        if root_hit and project_hit:
            raise HostsError(
                f"{target} is registered twice (the skills root and a project "
                "host, each with its own mode, S-82) — name the one to change: "
                "--skills-root or --project"
            )
        kind = "skills-root" if root_hit else "project"
    else:
        kind = registration
        if not (root_hit if kind == "skills-root" else project_hit):
            raise HostsError(f"{target} has no {kind} registration — nothing to change")
    old_mode = (hosts.skills_root_mode if kind == "skills-root"
                else hosts.project_modes.get(names.registration_key(target), "git"))

    problem = host_path_problem(home, target, kind, mode=mode, check_marker=False)
    if problem is not None:
        raise HostsError(problem)
    updates = {}
    if kind == "project" and old_mode != mode:
        from . import project_skills
        updates = project_skills.mode_updates(home, target, old_mode, mode)
    routed = tuple(records_targeting(home, target, registration=kind))

    if old_mode == mode:
        marker_restored = False
        if mode == "plain" and not (target / MARKER_FILENAME).is_file():
            _write_host_marker(home, target)
            marker_restored = True
        elif mode == "plain":
            _exclude_host_marker(target / MARKER_FILENAME)
        return HostSetModeResult(
            hosts=hosts, kind=kind, old_mode=old_mode, new_mode=mode,
            changed=False, marker_restored=marker_restored, routed=routed,
        )

    if mode == "plain":
        _write_host_marker(home, target)

    new_modes = dict(hosts.project_modes)
    if kind == "skills-root":
        hosts = Hosts(
            skills_root=hosts.skills_root,
            projects=hosts.projects,
            skills_root_mode=mode,
            project_modes=new_modes,
        )
    else:
        if mode == "git":
            new_modes.pop(names.registration_key(target), None)
        else:
            new_modes[names.registration_key(target)] = mode
        hosts = Hosts(
            skills_root=hosts.skills_root,
            projects=hosts.projects,
            skills_root_mode=hosts.skills_root_mode,
            project_modes=new_modes,
        )

    message = f"self-learn: host set-mode {kind} {target} {old_mode} → {mode}{subject_suffix}"
    from .ledger_ops import _dump_yaml

    intent = intents.begin(home, "host_set_mode", [hosts_path(home), *updates], message)
    yaml_path = save_hosts(home, hosts)
    for meta, skill in updates.items():
        _dump_yaml(skill.data(), meta)
    intents.complete(intent)
    _commit_or_half_written(home, [yaml_path, *updates], message, note)
    intents.finish(intent)
    unexcluded: tuple[str, ...] = ()
    unexclude_error: str | None = None
    if mode == "git":
        # After the commit: the switch stands whatever happens here, so a
        # failure (a malformed block, the host lock timing out) is reported
        # as that, never as "nothing was written" (gate r1 finding 5).
        try:
            unexcluded = _unexclude_for_git(hosts, target)
        except gitops.GitOpsError as exc:
            unexclude_error = str(exc)
    return HostSetModeResult(
        hosts=hosts, kind=kind, old_mode=old_mode, new_mode=mode,
        changed=True, routed=routed, unexcluded=unexcluded,
        unexclude_error=unexclude_error,
    )


#: Files a git-mode host still keeps out of git: the private
#: ``CLAUDE.local.md`` (claude-md:local is never committed) and the marker.
_KEEP_EXCLUDED = ("CLAUDE.local.md", "SKILL.local.md", MARKER_FILENAME)


def _unexclude_for_git(hosts: Hosts, target: Path) -> tuple[str, ...]:
    """After a switch to git mode (S-109, cures CU-1 part B):
    take out of self-learn's own ``info/exclude`` block the lines under
    *target* for files git mode now commits, keeping ``CLAUDE.local.md`` and
    the marker. Nothing when another registration of the same path is still
    plain (its files stay private) or the path is in no work tree. Lines
    outside the block are never touched (:func:`gitops.drop_excluded`)."""
    still_plain = (
        hosts.skills_root is not None
        and names.registration_key(Path(hosts.skills_root).expanduser().resolve()) == names.registration_key(target)
        and hosts.skills_root_mode == "plain"
    ) or hosts.project_modes.get(names.registration_key(target)) == "plain"
    if still_plain:
        return ()
    repo = gitops.work_tree_of(target / MARKER_FILENAME)
    if repo is None:
        return ()
    rel = Path(os.path.realpath(target)).relative_to(repo).as_posix()
    prefix = "/" if rel in ("", ".") else f"/{rel}/"
    return tuple(gitops.drop_excluded(
        repo, prefix, _KEEP_EXCLUDED, keep_prefixes=_nested_plain_prefixes(hosts, target, repo, prefix),
    ))


def _nested_plain_prefixes(hosts: Hosts, target: Path, repo: Path, prefix: str) -> tuple[str, ...]:
    """The anchored ``/<rel>/`` of every OTHER registration still in plain
    mode whose path lies under *target* in the same work tree (gate r1
    finding 5): its exclude lines are its own and stay, though *prefix*
    covers them. A plain registration above *target* is not listed: its own
    lines are not under *prefix* deeper than *target*'s."""
    plain: list[Path] = [
        Path(path) for path, mode in hosts.project_modes.items() if mode == "plain"
    ]
    if hosts.skills_root is not None and hosts.skills_root_mode == "plain":
        plain.append(Path(hosts.skills_root).expanduser())
    out: list[str] = []
    for path in plain:
        real = Path(os.path.realpath(path))
        if real == Path(os.path.realpath(target)):
            continue
        try:
            rel = real.relative_to(repo).as_posix()
        except ValueError:
            continue
        other = "/" if rel in ("", ".") else f"/{rel}/"
        if other != prefix and other.startswith(prefix):
            out.append(other)
    return tuple(out)


# ------------------------------------------------- the host policy (S-112)

#: The user's typed policy the host policy applies (2026-10-08: skill repos
#: are written directly). Cited in every commit the policy makes.
POLICY_STATEMENT = "stmt-60e41e67"
#: The rule, in the words the commits and the doctor use.
POLICY_RULE = "one repo, one mode"
#: The actor the policy's commits carry (``By: policy``).
POLICY_ACTOR = "policy"


@dataclass(frozen=True)
class PolicyChange:
    """One registration the policy would change: its *kind* (always
    ``project`` today), its resolved *path*, and the mode before and after."""

    kind: str
    path: Path
    old_mode: str
    new_mode: str

    def text(self) -> str:
        return f"{self.kind} {self.path} {self.old_mode} → {self.new_mode}"


@dataclass
class PolicyResult:
    """What one :func:`apply_policy` pass did: the changes it committed, the
    records it recompiled for each, and a line for each change it could not
    make (or whose recompile failed), naming the path and why."""

    changed: list[PolicyChange] = field(default_factory=list)
    recompiled: dict[str, tuple[str, ...]] = field(default_factory=dict)
    failed: list[str] = field(default_factory=list)


def _same_path(a: Path | str, b: Path | str) -> bool:
    try:
        return (names.registration_key(Path(a).expanduser().resolve())
                == names.registration_key(Path(b).expanduser().resolve()))
    except (OSError, ValueError):
        return False


def policy_mode(hosts: Hosts, path: Path | str, kind: str = "project") -> str | None:
    """The mode the host policy gives *path*'s *kind* registration, or
    ``None`` when the policy says nothing about it (S-112, decision
    5, interventions L5). The one rule: a project registration whose real
    path is the skills root's real path takes the skills root's mode (one
    repo, one mode: self-learn already writes that repository as the skills
    root, so its project registration adds no new kind of write). Nothing
    else is decided here; the skills root's own mode is never changed."""
    if kind != "project" or hosts.skills_root is None:
        return None
    if not _same_path(hosts.skills_root, path):
        return None
    return hosts.skills_root_mode


def policy_changes(hosts: Hosts) -> list[PolicyChange]:
    """Every registration whose mode differs from :func:`policy_mode`'s
    answer, in registry order. Reads *hosts* only (the doctor's ``hosts``
    row names these)."""
    out: list[PolicyChange] = []
    for p in hosts.projects:
        try:
            resolved = Path(p).expanduser().resolve()
        except OSError:
            continue
        wanted = policy_mode(hosts, resolved)
        current = hosts.project_modes.get(names.registration_key(resolved), "git")
        if wanted is not None and wanted != current:
            out.append(PolicyChange("project", resolved, current, wanted))
    return out


#: What ``host remove`` needs once lessons are routed into the registration
#: it removes (it refuses, naming the routed records, :class:`HostsError`
#: from :func:`host_remove`). Every printed undo that is a ``host remove``
#: carries it (gate r2 NIT 1).
UNDO_ROUTED_CLAUSE = (
    "once lessons are routed there it refuses until each is moved "
    "(`self-learn rehome <id> --to <target>`) or `--gate-only` is added"
)


def policy_undo(path: Path | str, old_mode: str) -> str:
    """The undo of one policy switch of *path*'s project registration away
    from *old_mode*, in the words the commit body and the overseer's report
    both use. Setting the project back by hand would be switched again the
    next day (the rule stands), so the undo changes what the rule reads."""
    return (
        f"`self-learn host remove {path} --project` (the skills root "
        f"registration stays; {UNDO_ROUTED_CLAUSE}), or set the skills root itself to "
        f"{old_mode} with `self-learn host set-mode {path} {old_mode} "
        "--skills-root`, which the project then follows"
    )


def _policy_note(change: PolicyChange) -> str:
    return (
        f"Applied by the host policy ({POLICY_RULE}): {change.path} is "
        f"registered as the skills root in {change.new_mode} mode and as a "
        f"project, so the project registration takes the skills root's mode. "
        f"The user's policy for skill repos ({POLICY_STATEMENT}): they are "
        f"written directly. Undo: {policy_undo(change.path, change.old_mode)}."
    )


#: Whether this machine's own paths are Windows paths.
WINDOWS = os.name == "nt"
#: The absolute path in a commit subject, as this machine's system writes
#: one. A ledger is shared: a path of the other system names a folder on
#: another machine, and read here it would name an unrelated one.
_UNIX_SUBJECT_PATH = r"(/.*)"
_WINDOWS_SUBJECT_PATH = r"((?:[A-Za-z]:[\\/]|\\\\).*)"


def _match_subject(pattern: str, subject: str) -> re.Match[str] | None:
    """*subject* against *pattern*, whose ``PATH`` is one of this machine's."""
    return re.match(pattern.replace("PATH", _WINDOWS_SUBJECT_PATH if WINDOWS else _UNIX_SUBJECT_PATH), subject)


_POLICY_SUBJECT = r"^self-learn: host set-mode (project|skills-root) PATH (git|plain) → (git|plain) \(policy\)$"


def _ledger_log(home: Path, *args: str) -> list[tuple[str, str, str, dict[str, str]]]:
    """``(short sha, author date, subject, final trailer block)`` for each
    ledger commit touching hosts.yaml, newest first. Raises
    :class:`HostsError` when git cannot read the history (a reader that
    decides from it must never read an unreadable history as an empty one)."""
    try:
        proc = gitops._git(  # noqa: SLF001 -- same package
            home, "log", "--no-merges", *args,
            "--format=%x1e%h%x1f%aI%x1f%s%x1f%b", "--", "hosts.yaml",
        )
    except (gitops.GitOpsError, OSError, UnicodeDecodeError) as exc:
        raise HostsError(f"the ledger's history could not be read: {exc}") from exc
    if proc.returncode != 0:
        detail = " ".join((proc.stderr or proc.stdout or "git log failed").split())[:200]
        raise HostsError(f"the ledger's history could not be read: {detail}")
    out: list[tuple[str, str, str, dict[str, str]]] = []
    for chunk in proc.stdout.split("\x1e"):
        if not chunk.strip():
            continue
        short, _, rest = chunk.partition("\x1f")
        stamp, _, rest = rest.partition("\x1f")
        subject, _, body = rest.partition("\x1f")
        out.append((short.strip(), stamp.strip(), subject.strip(), attribution._final_block(body)[1]))  # noqa: SLF001
    return out


def policy_commits(home: Path | str, since: str | None = None) -> list[dict[str, str]]:
    """The host policy's own ledger commits (subject ``… (policy)`` and
    ``By: policy``), oldest first, made at or after *since* (an ISO time;
    ``None`` is all of them). Each is ``{commit, at, kind, path, old, new,
    undo}``. The overseer lists them in its report as decided in the user's
    stead (S-112, gate r1 MINOR 1). Raises :class:`HostsError` when
    the history cannot be read."""
    cut: datetime | None = None
    if since:
        try:
            cut = datetime.fromisoformat(since.replace("Z", "+00:00")).astimezone(timezone.utc)
        except ValueError:
            cut = None
    out: list[dict[str, str]] = []
    for short, stamp, subject, trailers in _ledger_log(Path(home)):
        match = _match_subject(_POLICY_SUBJECT, subject)
        if match is None or trailers.get("By") != POLICY_ACTOR:
            continue
        if cut is not None:
            try:
                when = datetime.fromisoformat(stamp).astimezone(timezone.utc)
            except ValueError:
                continue
            if when < cut:
                continue
        kind, path, old, new = match.groups()
        out.append({
            "commit": short, "at": stamp, "kind": kind, "path": path,
            "old": old, "new": new, "undo": policy_undo(path, old),
        })
    out.reverse()
    return out


_REMOVE_SUBJECT = r"^self-learn: host remove (?:(?:skills-root|project) )?PATH$"


def _removed_key(path: str) -> str:
    """The registration key of a removed *path*. ``host remove`` records the
    resolved path, so on Windows its spelling is enough and nothing is
    opened: it may be a network path (docs/windows.md, Premises)."""
    if not WINDOWS:
        return names.registration_key(os.path.realpath(path))
    import ntpath

    from .premises import _windows_strip_long

    return ntpath.normcase(ntpath.normpath(_windows_strip_long(path)))


def removed_hosts(home: Path | str) -> dict[str, tuple[str, str]]:
    """Every path a ``host remove`` commit took out of the registry (either
    registration), with the most recent such commit's short sha and its
    ``By:`` actor (``""`` when the commit records none): registration key ->
    ``(sha, actor)``. Raises :class:`HostsError` when the history cannot be
    read. A removal is the user's undo of a registration (S-112, gate
    r1 MAJOR 1); :func:`registration_problem` reads it so self-learn never
    registers that path again on its own."""
    out: dict[str, tuple[str, str]] = {}
    for short, _stamp, subject, trailers in _ledger_log(Path(home)):
        match = _match_subject(_REMOVE_SUBJECT, subject)
        if match is None:
            continue
        out.setdefault(_removed_key(match.group(1)), (short, trailers.get("By", "")))  # newest first: the first wins
    return out


def apply_policy(home: Path | str) -> PolicyResult:
    """Apply :func:`policy_mode` to every registration (S-112). Code
    applies a rule the user typed, so this calls the set-mode core
    (:func:`_host_set_mode`) without the agent-shell check; ``host set-mode``
    typed in an agent's shell is still refused without the grant. One
    ledger commit per change, subject ``self-learn: host set-mode project
    <path> <old> → <new> (policy)``, body citing the statement and the rule,
    trailer ``By: policy``; under the ledger lock exactly as ``host
    set-mode`` takes it (a switch to git also takes self-learn's own
    ``info/exclude`` lines for the files git mode commits). Each changed
    registration's routed records are then recompiled, so the compile
    record of its targets is written (interventions I10).

    Never raises for one registration: a change it cannot make (the path is
    gone, not a git work tree for git mode) or a recompile that fails is a
    line in ``failed`` and the next change is still tried. Run once a day by
    ``serve`` (:func:`serve._run_hosts_policy_job`); idempotent, a registry
    that already follows the policy writes nothing."""
    from . import verbs  # lazy: verbs imports this module

    home = Path(home)
    result = PolicyResult()
    with attribution.job(POLICY_ACTOR):
        try:
            pending = policy_changes(load_hosts(home))
        except HostsError as exc:
            result.failed.append(f"hosts.yaml unreadable: {exc}")
            return result
        for change in pending:
            try:
                refuse_shared_registry(home)
                with intents.ledger_write(home) as recovered:
                    intents.announce_recovered(recovered)
                    if change not in policy_changes(load_hosts(home)):
                        continue
                    done = _host_set_mode(
                        home, change.path, change.new_mode, registration=change.kind,
                        note=_policy_note(change), subject_suffix=" (policy)",
                    )
            except (HostsError, gitops.GitOpsError) as exc:
                result.failed.append(f"{change.text()}: not changed — {exc}")
                continue
            if not done.changed:
                continue
            result.changed.append(change)
            if done.unexclude_error:
                result.failed.append(
                    f"{change.text()}: changed, but self-learn's info/exclude lines "
                    f"were not taken out — {done.unexclude_error}"
                )
            if done.routed:
                try:
                    verbs.recompile(home, only_records=list(done.routed))
                except Exception as exc:  # noqa: BLE001 -- the switch stands; say so
                    result.failed.append(
                        f"{change.text()}: changed, but the recompile of its "
                        f"{len(done.routed)} routed record(s) failed — {exc}"
                    )
                    continue
            result.recompiled[str(change.path)] = done.routed
    return result


# ------------------------------------- self-learn's own plain registration

#: At most this many registrations from one overseer run.
MAX_REGISTRATIONS_PER_RUN = 5


class RegistrationRefused(HostsError):
    """:func:`register_plain_project` refused a path: the reason is the
    message. Nothing was written."""


def _cache_root() -> Path:
    return names.cache_root()


def _under(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def registration_problem(home: Path | str, raw_path: object) -> str | None:
    """Why self-learn may not register *raw_path* as a plain project on its
    own (S-112, decision 5), or ``None``. The checks, in order: an
    absolute path; an existing directory; strictly under the user's home
    directory or under a root the setting ``hosts.extra_roots`` lists (``$HOME``
    and a listed root themselves are refused); not the ledger, inside it or
    above it; not inside self-learn's cache (or above it); not registered
    already, in either registration or either mode; never taken out of the
    registry by a ``host remove`` (gate r1 MAJOR 1: the removal is the
    user's undo, and it stands; an unreadable ledger history refuses too).
    Every removal counts, whoever made it: nothing in self-learn removes a
    host on its own (gate r2 NIT 3)."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        return "a registration needs a path"
    text = raw_path.strip()
    if not os.path.isabs(text):
        return f"{text} is not an absolute path"
    target = Path(text)
    if not target.is_dir():
        return f"{text} is not an existing directory"
    real = Path(os.path.realpath(target))
    user_home = Path(os.path.realpath(names.user_home()))
    from . import settings as _settings  # lazy: settings does not import hosts

    extra, _ignored = _settings.host_extra_roots(home)
    if not any(root in real.parents for root in [user_home, *extra]):
        return (
            f"{real} is not inside the user's home directory {user_home} or under a root listed in "
            "the setting hosts.extra_roots (`self-learn config set hosts.extra_roots <dir>`)"
        )
    ledger = Path(os.path.realpath(Path(home).expanduser()))
    if _under(real, ledger) or ledger in real.parents or real in ledger.parents:
        return f"{real} is the ledger, inside it or above it"
    cache = Path(os.path.realpath(_cache_root()))
    if _under(real, cache) or real in cache.parents:
        return f"{real} is self-learn's cache, inside it or above it"
    hosts = load_hosts(home)
    if hosts.skills_root is not None and _same_path(hosts.skills_root, real):
        return f"{real} is already registered (the skills root)"
    if is_project_host(hosts, real):
        mode = hosts.project_modes.get(names.registration_key(real), "git")
        return f"{real} is already registered (a {mode} project)"
    try:
        removed = removed_hosts(home)
    except HostsError as exc:
        return f"{real}: the ledger's record of removed hosts could not be read ({exc})"
    hit = removed.get(names.registration_key(real))
    if hit is not None:
        sha, actor = hit
        return (
            f"{real} was taken out of the registry (ledger commit {sha}, By: "
            f"{actor or 'not recorded'}); a removal undoes a registration and "
            "stands, so self-learn never registers it again on its own"
        )
    return None


def register_plain_project(home: Path | str, path: str, *, note: str) -> HostAddResult:
    """Register *path* as a PLAIN project host as self-learn's own act
    (S-112; decision 5; interventions D1, the overseer's runner
    action). Plain only: a plain registration writes only files git ignores
    (the marker and its private ``info/exclude`` line now, compiled lines
    later) and never commits or pushes in that repository, which is the
    deployment the user described (stmt-7364bdbe). Git mode for a new
    repository stays a person's act and is never reached from here.

    Refuses with :class:`RegistrationRefused` (nothing written) whatever
    :func:`registration_problem` names. Calls the ``host add`` core without
    the agent-shell check: the act is the overseer's (its commit says ``By:
    overseer``), whatever shell started the run. *note* is the commit body
    (the case, the reason, and the undo command)."""
    refuse_shared_registry(home)
    with intents.ledger_write(home) as recovered:
        intents.announce_recovered(recovered)
        problem = registration_problem(home, path)
        if problem is not None:
            raise RegistrationRefused(problem)
        return _host_add(home, os.path.realpath(path.strip()), "project", mode="plain", note=note)


def _commit_or_half_written(
    home: Path, touched: list[Path], message: str, note: str | None = None
) -> None:
    """stage → pinned commit, with the state fact attached to the
    failure — now the thin `hosts` face of :func:`gitops.stage_and_commit`
    (audit 2026-09-02 sprint-1 M-O): the try/except this docstring used to
    describe moved there verbatim, so every one of `hosts`'s three call
    sites keeps behaving exactly as before.

    **Callers must already hold** ``gitops.commit_lock(home)``: everything
    here is post-mutation by construction, so a :class:`gitops.GitOpsError`
    from either call means the registry was rewritten and NOT committed —
    :class:`gitops.HalfWrittenError` is the type that says so, and it
    carries the repair (audit 2026-07-16 round 7 BLOCKER 2: the ``host``
    verbs raised the bare class, which dispatch would have rendered as
    "nothing was written").

    *note* (S-109) is the commit body: the ``--note`` a person
    or an agent gave, or what an overseer question's yes answered. The
    subject stays pinned."""
    gitops.stage_and_commit(home, touched, message, note)


def _project_bucket_for(home: Path, ref: str) -> Path | None:
    """Locate a project bucket by slug OR by (old) project path — the two
    things a human can still name once the repo itself has moved."""
    projects = home / "projects"
    if os.name == "nt":  # a slug or a path, told apart; a path's bucket must record it
        from ._windows_integration import project_bucket_for

        return project_bucket_for(home, ref)
    by_slug = names.component_path(projects, ref)
    if by_slug.is_dir() and by_slug.parent == projects:
        return by_slug
    by_path = names.component_path(projects, slug_for(ref))
    return by_path if by_path.is_dir() else None


def _bucket_merge_files(source: Path, destination: Path, target: Path) -> list[Path]:
    """Preflight the whole merge before moving even the first lesson."""
    from .ledger_ops import bucket_project_path

    recorded = bucket_project_path(destination)
    if recorded is None or not _same_path(recorded, target):
        raise HostsError(f"{destination} does not record {target} as its project")
    existing_ids = {p.name for folder in ("pending", "resolved")
                    for p in (destination / folder).glob("lrn-*.md")}
    files = []
    for directory in (destination, source):
        for path in [directory, *directory.rglob("*")]:
            if fsops.is_link(path) or not (path.is_file() or path.is_dir()):
                raise HostsError(f"cannot merge a linked or special bucket entry: {path}")
    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source)
        other = destination / relative
        if relative == Path("meta.yaml"):
            continue
        if path.is_dir() and not other.is_file():
            continue
        if other.exists() or (relative.parent in (Path("pending"), Path("resolved"))
                              and path.name in existing_ids):
            raise HostsError(f"bucket merge conflict at {relative}; both histories were kept")
        files.append(path)
    return files


def _merge_bucket(source: Path, destination: Path, files: list[Path]) -> None:
    # The scoped commit records both ends of each rename, including tracked
    # deletions. A pending file that was never staged moves the same way.
    for path in files:
        new = destination / path.relative_to(source)
        new.parent.mkdir(parents=True, exist_ok=True)
        path.rename(new)
    (source / "meta.yaml").unlink(missing_ok=True)
    for directory in sorted(source.rglob("*"), reverse=True):
        directory.rmdir()
    source.rmdir()


def _rebind_receipts(home: Path, old: Path, target: Path, mode: str) -> None:
    from . import compiled
    from .ledger_ops import _dump_yaml

    source = compiled.compiled_record_path(home, slug_for(old))
    if not source.is_file():
        return
    destination = compiled.compiled_record_path(home, slug_for(target))
    prior = compiled.load_record(home, slug_for(old))
    current = compiled.load_record(home, slug_for(target))
    # A receipt written at the new path is the later observation. Keep old
    # entries for regions that no writer has visited there yet.
    data = {**prior, **current, "host": str(target), "mode": mode}
    data["targets"] = {**(prior.get("targets") or {}), **(current.get("targets") or {})}
    _dump_yaml(data, destination)
    source.unlink()


def _rebind_skip_line(target: Path, exc: Exception) -> str:
    """The owner's line for a target the rebind left as it was, with the
    exact command that settles it."""
    from . import verbs

    cause = getattr(exc, "cause", None)
    if cause == "region":
        return (
            f"{target}: not rebuilt — self-learn's region there was edited by hand; "
            f"run `self-learn recompile --adopt {target}` to keep the edit, then "
            "`self-learn recompile`"
        )
    if isinstance(exc, verbs.DirtyTargetError):
        return (
            f"{target}: not rebuilt — it has uncommitted changes; commit them, then "
            "run `self-learn recompile`"
        )
    return f"{target}: not rebuilt ({exc}); run `self-learn recompile`"


def _rebind_compile_plan(home: Path, bucket: Path, target: Path, mode: str,
                         intent: intents.Intent, old_path: Path | None,
                         skipped: list[str]) -> list[tuple[TargetSpec, Record]]:
    """Predict the merged project regions for the ledger commit, then return
    the same host operations for its post-commit phase. The caller holds
    the project lock across both. Hooks and skill scaffolds live elsewhere.

    A target the write-time gate refuses -- a CLAUDE.md with uncommitted
    edits, a region edited by hand -- or a named shelf that is gone is left
    as it is and named in *skipped*, as ``recompile`` skips one: the ledger
    half of the rebind still lands (general review 2026-12-04 m2). Before,
    any such target rolled the whole rebind back, and a hand-edited region
    could not be adopted first, since ``recompile --adopt`` finds a region
    through the bucket's recorded path, the one the rebind is there to fix.
    The target is adoptable at its new path once the rebind lands."""
    from . import compiled, compilers, domain, verbs
    from .records import Record

    work = []
    refused: set[Path] = set()
    managed: set[Path] = set()
    shelves: dict[Path, str] = {}
    pointers: dict[Path, str] = {}
    regions: dict[tuple[Path, str], bytes | None] = {}
    for path in sorted((bucket / "resolved").glob("lrn-*.md")):
        record = Record.from_path(path)
        routing = record.routing or {}
        dest = routing.get("destination")
        if dest == "skill-md" and record.scope == f"skill:{bucket.name}":
            if not domain.is_canon_live(record):
                continue
        elif dest not in ("claude-md", "reference") or record.scope != "project":
            continue
        ref_name = routing.get("reference_file")
        if dest == "reference" and ref_name and old_path is not None:
            old_ref = Path(ref_name)
            if old_ref.is_absolute() and old_ref.is_relative_to(old_path):
                ref_name = str(target / old_ref.relative_to(old_path))
                intents.add_step(intent, path)
                record.set_routing({**routing, "reference_file": ref_name})
                record.write(path)
        if dest == "reference" and not domain.is_canon_live(record):
            continue
        unchecked = verbs._resolve_target(
            home, bucket, record.scope, dest, ref_name, check_dirty=False,
            variant=routing.get("variant"), rules_topic=routing.get("rules_topic"),
        )
        if unchecked.target is not None and unchecked.target in refused:
            continue
        try:
            spec = verbs._resolve_target(
                home, bucket, record.scope, dest, ref_name,
                variant=routing.get("variant"), rules_topic=routing.get("rules_topic"),
            )
        except verbs.DirtyTargetError as exc:
            # Only the write-time soundness gate is skipped; every other
            # refusal (registry, plain-host guard) still refuses the rebind.
            if unchecked.target is not None:
                refused.add(unchecked.target)
            skipped.append(_rebind_skip_line(
                unchecked.target or unchecked.pointer_surface or unchecked.host_path, exc
            ))
            continue
        if spec.target is not None:
            if spec.target in managed:
                continue
            managed.add(spec.target)
            regions[spec.target, "managed"] = (
                None if verbs._rules_file_goes(home, spec) else verbs._expected_managed_region(home, spec)
            )
        else:
            assert spec.refs_dir is not None and spec.pointer_surface is not None
            shelf = compilers.reference_target_path(spec.refs_dir, spec.ref_name)
            if shelf.name == compilers.FORBIDDEN_REFERENCE_BASENAME:
                raise HostsError(f"cannot rebuild reference shelf {shelf}")
            if spec.ref_name and not shelf.is_file():
                skipped.append(
                    f"{shelf}: not rebuilt — the reference shelf {record.id} names is not "
                    "on disk; restore it, then run `self-learn recompile`"
                )
                continue
            if shelf not in shelves:
                shelves[shelf] = shelf.read_text(encoding="utf-8") if shelf.is_file() else compilers._LEARNINGS_HEADER
            if record.id not in shelves[shelf]:
                shelves[shelf] = shelves[shelf].rstrip("\n") + "\n\n" + compilers._reference_block(record) + "\n"
            surface = spec.pointer_surface
            if surface not in pointers:
                pointers[surface] = verbs._read_text_or_none(surface) or ""
            pointers[surface] = verbs._predicted_pointer_text(home, spec, shelf, pointers[surface])
        work.append((spec, record))

    regions.update({(p, "reference"): t.encode("utf-8") for p, t in shelves.items()})
    regions.update({(p, "pointer"): compiled.region_bytes(t, "pointer") for p, t in pointers.items()})
    for (path, kind), expected in regions.items():
        verbs._resync_region_entry(
            home, host_path=target, scope_kind="project", mode=mode, target=path,
            region_kind=kind, expected=expected, observed_hash=verbs._observe_region_hash_at(path, kind),
            by="host rebind", delete=expected is None, intent=intent, strict=True,
        )
    return work


def host_rebind(
    home: Path | str, ref: str, new_path: Path | str, *, note: str | None = None,
    warnings: list[str] | None = None,
) -> Path:
    """``host rebind <slug-or-old-path> <new-path>`` (audit 2026-07-16
    MAJOR 5): a moved/renamed project used to strand its bucket behind an
    impossible command — the route refused with ``host not registered —
    self-learn host add /old/path``, and ``host add`` then refused because
    /old/path no longer exists. Rebind is the repair: it rewrites the
    bucket's ``meta.yaml``, moves its records into the new path's bucket
    (including when capture already created that bucket), and rewrites the matching hosts.yaml entries — all in ONE ledger
    commit, pinned subject ``self-learn: host rebind <old> → <new>``.

    The MODE carries over from the old entry unchanged — rebind is a path
    move, never a mode change (that is ``host set-mode``, a person's
    command; ``host add`` never changes a mode).

    Returns the bucket's new directory. The new path is gate-validated
    (:func:`validate_host_path`, mode-aware); the OLD path is deliberately
    not — it is gone, that is the whole point.

    Lock discipline (audit 2026-07-16 round 7 BLOCKER 1 — the worst of the
    three): this verb ``git mv``s an ENTIRE project bucket, rewrites the
    moved bucket's meta.yaml and rewrites hosts.yaml, and it used to do
    all three BEFORE taking the lock. Probed: against a merely-held lock
    it exited 1 with a traceback and left the ledger holding a staged
    bucket-wide rename plus a modified hosts.yaml, uncommitted — which no
    other producer ever commits (every one of them pathspec-commits only
    its own paths), so the first non-FF push's ``pull --rebase
    --autostash`` destroys it. The lock now spans [git mv → commit]:
    every mutation of this verb is inside it.

    From an agent's shell it runs only with an authority in force
    (S-109).

    *warnings*, when given, receives one line for each project file the
    rebind could not rebuild after its ledger commit (a target it skipped,
    or a host write that failed), each naming the command that settles it.
    The rebind itself landed; the caller must not report plain success
    while the list is not empty (general review 2026-12-04 m1)."""
    attribution.refuse_unless_authorized("host rebind", HostModeAgentRefusal)
    home = Path(home)
    if not home.is_dir():
        raise HostsError(f"ledger home {home} does not exist")
    refuse_shared_registry(home)
    with intents.ledger_write(home) as recovered:
        intents.announce_recovered(recovered)
        refuse_shared_registry(home)
        return _rebind_locked(home, ref, new_path, note,
                              warnings if warnings is not None else [])


def _rebind_locked(
    home: Path, ref: str, new_path: Path | str, note: str | None, warnings: list[str],
) -> Path:
    bucket = _project_bucket_for(home, ref)
    hosts = load_hosts(home)
    old_path: Path | None = None
    if bucket is not None:
        from .ledger_ops import bucket_project_path

        old_path = bucket_project_path(bucket)
    if old_path is None and not str(ref).startswith("-"):
        old_path = Path(ref).expanduser()
    if os.name == "nt":  # no bucket: the old path must be a registered project
        from ._windows_integration import check_rebind

        check_rebind(hosts, bucket, old_path, ref)
    if bucket is None and old_path is None:
        raise HostsError(
            f"no project bucket for {ref!r} — name its slug (see "
            "`self-learn status`) or its old absolute path"
        )
    old_mode = (
        host_mode(home, old_path, registration="project") if old_path is not None else "git"
    )
    target = Path(new_path).expanduser().resolve()
    if is_project_host(hosts, target):
        target_mode = hosts.project_modes.get(names.registration_key(target), "git")
        if old_path is not None and is_project_host(hosts, old_path) and target_mode != old_mode:
            raise HostsError(
                f"{target} is already registered in {target_mode} mode; the moved project "
                f"is registered in {old_mode} mode. Resolve the mode with `host set-mode`."
            )
        old_mode = target_mode  # an unregistered source carries no mode
    target = validate_host_path(home, new_path, "project", mode=old_mode)
    same_host = old_path is not None and names.registration_key(old_path.resolve()) == names.registration_key(target)
    if (
        old_path is not None
        and hosts.skills_root is not None
        and names.registration_key(Path(hosts.skills_root).expanduser().resolve())
        == names.registration_key(old_path.resolve())
    ):
        # S-82: the skills root moves with this path too (below), so the
        # new path must also be sound for the ROOT's registration and
        # mode -- a git skills root needs a git repo there -- or the
        # rebind would leave the root broken.
        validate_host_path(home, target, "skills-root", mode=hosts.skills_root_mode)

    # Everything above this line is READ-ONLY (validation + lookups); the
    # refusals above are therefore honest "nothing was written" refusals.
    # The registry snapshot and all subsequent writes share the ledger lock.
    merge_files: list[Path] | None = None
    new_bucket = bucket
    if bucket is not None:
        new_bucket = names.component_path(home / "projects", slug_for(target))
        if new_bucket != bucket and new_bucket.exists():
            merge_files = _bucket_merge_files(bucket, new_bucket, target)
    message = f"self-learn: host rebind {old_path or ref} → {target}"
    # M-W (D7): this verb `git mv`s an ENTIRE project bucket, rewrites
    # its meta.yaml, and rewrites hosts.yaml — a SIGKILL between any
    # two of those leaves a staged rename `reconcile._BLOCKING_CODES`
    # refuses to touch, exactly like collapse's rename (see
    # `_execute_route`'s own comment). Per-FILE steps, not one
    # directory-level step: `git mv <dir> <newdir>` is not guaranteed
    # to be a single atomic filesystem rename for every git version/
    # filesystem pairing, and a per-file `{path, old_sha, new_sha}`
    # check is correct regardless of how git happened to shape the
    # partial state a crash left behind. An UNTRACKED bucket (the
    # `bucket.rename` fallback below) has its per-file old bytes
    # captured inline by `intents.begin` itself (untracked content is
    # not in git's object store for `recover()` to fall back to).
    intent_paths: list[Path] = [] if same_host else [hosts_path(home)]
    if bucket is not None and not same_host:
        assert new_bucket is not None
        if new_bucket != bucket:
            bucket_files = [p for p in bucket.rglob("*") if p.is_file()]
            intent_paths += bucket_files
            intent_paths += [new_bucket / p.relative_to(bucket) for p in bucket_files]
        intent_paths.append(new_bucket / "meta.yaml")
    from . import compiled, verbs
    from .ledger_ops import UNREADABLE_RECORD_ERRORS

    from . import project_skills
    from .ledger_ops import _dump_yaml

    rebound = {}
    renamed = {}
    if old_path is not None:
        for meta, skill in project_skills.bindings(home, old_path.resolve()):
            if same_host:
                if not is_project_host(hosts, target) or skill.mode != old_mode:
                    raise HostsError(f"Project skill {skill.name} needs its original registration")
                moved = project_skills.renamed_plugin(skill)
                if moved is not None:
                    renamed[meta] = skill
                    rebound[meta] = moved
                continue
            if skill.entry.exists() or skill.target.exists():
                raise HostsError(f"Project skill {skill.name} is still at {skill.entry}. Move the checkout first.")
            if skill.mode != old_mode:
                raise HostsError(f"Project skill {skill.name} must stay in {skill.mode} mode")
            moved = project_skills.Binding(target, skill.plugin, skill.name, old_mode)
            try:
                if not project_skills.dormant(meta, moved):
                    project_skills.check_write(moved, removal=False)
            except UNREADABLE_RECORD_ERRORS as exc:
                raise HostsError(f"Cannot verify lessons for {skill.name}: {exc}") from exc
            rebound[meta] = moved
    if same_host and not renamed:
        raise HostsError(f"{target} is already this bucket's path — nothing to rebind")
    intent_paths.extend(rebound)
    receipts: list[Path] = []
    if old_path is not None and (bucket != new_bucket or rebound):
        receipts = [compiled.compiled_record_path(home, slug_for(p)) for p in (old_path, target)]
        intent_paths.extend(receipts)
    intent_paths = list(dict.fromkeys(intent_paths))
    with gitops.host_lock(target, old_mode):
        intent = intents.begin(home, "host_rebind", intent_paths, message)

        if bucket is not None and not same_host:
            # `new_bucket` was reassigned to a real `Path` above, under
            # this SAME `bucket is not None` condition on the SAME
            # never-reassigned `bucket` — provably not None here, but
            # pyright cannot correlate two variables' narrowing across
            # the statements in between; the assert documents the
            # invariant instead of leaving a live false-positive.
            assert new_bucket is not None
            if merge_files is not None:
                _merge_bucket(bucket, new_bucket, merge_files)
            elif new_bucket != bucket:
                proc = gitops._git(  # noqa: SLF001 — same module family
                    home, "mv", names.git_arg(home, bucket), names.git_arg(home, new_bucket)
                )
                if proc.returncode != 0:  # untracked bucket: a plain move is fine
                    bucket.rename(new_bucket)
            _dump_meta(new_bucket, target)

        projects = [p for p in hosts.projects if not _same_path(p, target)
                    and (old_path is None or not _same_path(p, old_path))]
        if old_path is not None or is_project_host(hosts, target):
            projects.append(target)
        skills_root = hosts.skills_root
        skills_root_mode = hosts.skills_root_mode
        new_modes = dict(hosts.project_modes)
        # S-82: one repo may be the skills root AND a project host, each
        # in its own mode. The root moves with its path and keeps its own
        # mode; the project entry keeps ITS mode (`old_mode`, read from
        # the project registration above). Before, a repo registered both
        # ways lost the project's mode on a rebind: the project came out
        # `git` while the root kept its own.
        old_was_project = old_path is not None and is_project_host(hosts, old_path)
        root_moves = (
            skills_root is not None
            and old_path is not None
            and names.registration_key(Path(skills_root).resolve()) == names.registration_key(old_path.resolve())
        )
        if old_path is not None:
            new_modes.pop(names.registration_key(old_path.resolve()), None)
        if root_moves:
            skills_root = target
        if old_mode != "git" and (old_was_project or not root_moves):
            new_modes[names.registration_key(target.resolve())] = old_mode
        if not same_host:
            save_hosts(
                home,
                Hosts(
                    skills_root=skills_root,
                    projects=projects,
                    skills_root_mode=skills_root_mode,
                    project_modes=new_modes,
                ),
            )
        try:
            for meta, moved in rebound.items():
                _dump_yaml(moved.data(), meta)
            for meta, previous in renamed.items():
                compiled.rekey_prefix(
                    home, slug_for(target),
                    previous.entry.parent.relative_to(target).as_posix() + "/",
                    rebound[meta].entry.parent.relative_to(target).as_posix() + "/",
                )
            if receipts and old_path is not None and not same_host:
                _rebind_receipts(home, old_path, target, old_mode)
            skipped: list[str] = []
            work = (_rebind_compile_plan(home, new_bucket, target, old_mode, intent, old_path,
                                         skipped)
                    if new_bucket is not None and bucket != new_bucket else [])
            for meta in rebound:
                work.extend(_rebind_compile_plan(home, meta.parent, target, old_mode, intent, old_path, skipped))
        except (HostsError, verbs.VerbError, compiled.CompiledRecordError, OSError, ValueError,
                verbs.CompileError, *UNREADABLE_RECORD_ERRORS) as exc:
            # No host writes yet. Restore the intent's pre-images now so a
            # refusal also leaves both ledger histories in their prior places.
            intents.recover_or_raise(home)
            raise HostsError(f"cannot rebuild the rebound project: {exc}") from exc
        intents.complete(intent)
        _commit_or_half_written(home, [home / step["path"] for step in intent.steps], message, note)
        intents.finish(intent)
        warnings.extend(dict.fromkeys(skipped))
        for spec, record in work:
            phase_notes: list[str] = []
            verbs._host_phase(home, spec, record.id, routed_record=record, note=note,
                              message=message, warnings=phase_notes, user_push=False)
            # `_host_phase` swallows a failed host write into its notes (and
            # prints it); a rebind used to pass a throwaway list and report
            # success over a CLAUDE.md or shelf it never rebuilt.
            warnings.extend(
                f"{spec.target or spec.host_path}: {line}" for line in phase_notes
                if line.startswith("HOST PHASE FAILED")
            )
        for meta, previous in renamed.items():
            try:
                project_skills.finish_plugin_move(previous, rebound[meta])
            except (HostsError, gitops.GitOpsError, OSError, ValueError) as exc:
                warnings.append(f"Kept the old private file {previous.target}: {exc}")
    return new_bucket if new_bucket is not None else target


def records_targeting(
    home: Path | str, path: Path | str, *, registration: str | None = None
) -> list[str]:
    """Every ROUTED record whose bucket compiles into *path* (U-verbs
    S-54 / HOST1/HOST5): a project bucket whose OWN recorded host
    (``meta.yaml``, via ``ledger_ops.bucket_project_path``) resolves to
    *path*, or any skill bucket's record when *path* resolves to the
    registered skills root. **Pending records are never counted** — they
    compile nothing yet, so ``host remove`` must still deregister a host
    whose only waiters are pending (M48's own witness, ``host_pending_
    only``).

    Resolves through ``hosts.yaml`` + each bucket's own ``meta.yaml``
    (HOST5) — ``Path.resolve()`` on both sides, never a bare string
    compare, so a host reached through a symlink still matches. Local
    imports: :mod:`ledger`/:mod:`ledger_ops` both import THIS module at
    their own top level, so importing either of them back at hosts.py's
    top level would cycle.

    ``registration`` (S-82): count only the records that compile through
    that one registration -- skill buckets for ``"skills-root"``, project
    buckets for ``"project"`` -- for a repo registered both ways, whose
    two registrations are removed one at a time. ``None`` counts both."""
    from .ledger import discover_buckets
    from .ledger_ops import bucket_project_path
    from .records import Record, RecordError

    _check_registration(registration)
    home = Path(home)
    target = Path(path).expanduser().resolve()
    hosts = load_hosts(home)
    skills_root = (
        Path(hosts.skills_root).expanduser().resolve()
        if hosts.skills_root is not None
        else None
    )
    ids: list[str] = []
    for bucket in discover_buckets(home):
        project_bound = bucket.scope == "project" or (
            bucket.scope == "skill" and (bucket.path / "meta.yaml").exists()
        )
        if registration is not None and project_bound != (registration == "project"):
            continue
        if project_bound:
            project_path = bucket_project_path(bucket.path)
            if project_path is None:
                continue
            if names.registration_key(Path(project_path).expanduser().resolve()) != names.registration_key(target):
                continue
        elif bucket.scope == "skill":
            if skills_root is None or skills_root != target:
                continue
        else:
            continue  # user scope never targets a project/skills-root host
        resolved_dir = bucket.path / "resolved"
        if not resolved_dir.is_dir():
            continue
        for record_path in sorted(resolved_dir.glob("lrn-*.md")):
            try:
                record = Record.from_path(record_path)
            except RecordError:
                continue  # unparseable resolved file: never counted
            if record.status == "routed":
                ids.append(record.id)
    return ids


def host_remove(
    home: Path | str,
    path: Path | str,
    *,
    gate_only: bool = False,
    registration: str | None = None,
    note: str | None = None,
) -> Hosts:
    """``host remove <path>``: drop a registered host from hosts.yaml (one
    ledger commit, pinned subject ``self-learn: host remove <path>``). The
    bucket and its records are NEVER touched — deregistering a host closes
    the compile gate (H-3), it does not delete truth. Unlike ``host add``,
    the path is not gate-validated: removing an entry whose repo is GONE
    is exactly the case this serves.

    U-verbs S-54 §3.6 (HOST1-HOST3): refuses (raises :class:`HostsError`)
    when >= 1 ROUTED record still compiles into *path*
    (:func:`records_targeting`), naming the count, up to five ids, and
    both repairs — move them first (``self-learn rehome <id> --to
    <target>``), or pass ``gate_only=True`` to close the compile gate
    anyway. **No bulk retirement is offered** (HOST3): ``graduate``
    ("canon already covers it") and ``supersede`` ("another record
    replaces it") are both FALSE statements about every record in the
    set, and writing false resolutions to make a deregistration
    convenient is the FW-51 inversion this refusal exists to prevent.
    Pending records never block — they compile nothing yet.

    U-hostmode GATE5: for a plain host, the :data:`MARKER_FILENAME`
    marker is deliberately LEFT IN PLACE — deleting it would silently
    invalidate a re-add (the marker is the H-3 replacement guard, and
    ``host remove`` documents that only the compile gate closes, never
    the truth on disk).

    ``registration`` (S-82, ``host remove --skills-root | --project``):
    drop only that one registration of *path* -- the skills root, or the
    project entry -- and keep the other with its own mode. One repo may be
    registered both ways in two modes, and ``host add`` never changes a
    registration's mode (MODE6), so changing one is ``host set-mode``
    (S-103), or this call followed by ``host add``; without it, a bare ``host remove``
    dropped both. The routed-record refusal then counts only the records
    that registration compiles (:func:`records_targeting`). ``None`` (the
    bare verb) drops every registration of *path*, unchanged.

    Lock before the first mutation (audit 2026-07-16 round 7 BLOCKER 1),
    like the other two: hosts.yaml is tracked."""
    attribution.refuse_unless_authorized("host remove", HostModeAgentRefusal)
    _check_registration(registration)
    home = Path(home)
    if not home.is_dir():
        raise HostsError(f"ledger home {home} does not exist")
    refuse_shared_registry(home)
    with intents.ledger_write(home) as recovered:
        intents.announce_recovered(recovered)
        refuse_shared_registry(home)
        return _remove_locked(home, path, registration, gate_only, note)


def _remove_locked(
    home: Path, path: Path | str, registration: str | None, gate_only: bool, note: str | None,
) -> Hosts:
    target = Path(path).expanduser().resolve()
    hosts = load_hosts(home)
    projects = [p for p in hosts.projects
                if names.registration_key(Path(p).expanduser().resolve()) != names.registration_key(target)]
    root = hosts.skills_root
    root_hit = (
        root is not None
        and names.registration_key(Path(root).expanduser().resolve()) == names.registration_key(target)
    )
    project_hit = len(projects) != len(hosts.projects)
    if not project_hit and not root_hit:
        raise HostsError(f"{target} is not a registered host — nothing to remove")
    if registration == "skills-root":
        if not root_hit:
            raise HostsError(
                f"{target} is not the registered skills root — nothing to "
                "remove (drop --skills-root to remove its project entry)"
            )
        projects = list(hosts.projects)  # the project entry stays
    elif registration == "project":
        if not project_hit:
            raise HostsError(
                f"{target} is not a registered project host — nothing to "
                "remove (drop --project to remove the skills root)"
            )
        root_hit = False  # the skills root stays
    if not gate_only:
        routed = records_targeting(home, target, registration=registration)
        if routed:
            shown = ", ".join(routed[:5])
            more = len(routed) - 5
            more_suffix = f" and {more} more" if more > 0 else ""
            raise HostRemoveRefused(
                f"host remove {target}: {len(routed)} routed record(s) "
                f"still compile into this host ({shown}{more_suffix}). "
                "Deregistering it would leave that canon unmanaged — "
                "`recompile` will WARN and skip it. Repairs: move them "
                "first (`self-learn rehome <id> --to <target>`), or pass "
                "--gate-only to close the compile gate anyway."
            )
    new_modes = (
        dict(hosts.project_modes)
        if registration == "skills-root"
        else {k: v for k, v in hosts.project_modes.items() if k != names.registration_key(target)}
    )
    hosts = Hosts(
        skills_root=None if root_hit else root,
        projects=projects,
        skills_root_mode="git" if root_hit else hosts.skills_root_mode,
        project_modes=new_modes,
    )
    message = (
        f"self-learn: host remove {target}"
        if registration is None
        else f"self-learn: host remove {registration} {target}"
    )
    intent = intents.begin(home, "host_remove", [hosts_path(home)], message)
    yaml_path = save_hosts(home, hosts)
    intents.complete(intent)
    _commit_or_half_written(home, [yaml_path], message, note)
    intents.finish(intent)
    return hosts


def _dump_meta(bucket_dir: Path, project_path: Path) -> Path:
    from .ledger_ops import _dump_yaml

    bucket_dir.mkdir(parents=True, exist_ok=True)
    meta = bucket_dir / "meta.yaml"
    _dump_yaml({"path": str(Path(project_path).expanduser().resolve())}, meta)
    return meta


def skill_dir_for(hosts: Hosts, name: str) -> Path:
    """The HOST-side skill directory for ``skill:<name>`` — resolved by
    globbing ``plugins/*/skills/<name>`` under the registered skills root.
    Raises :class:`HostsError` when no root is registered, the skill is
    missing, or the name is ambiguous across plugins."""
    if hosts.skills_root is None:
        raise SkillNotFound(
            "no skills root registered — self-learn host add <path> --skills-root"
        )
    matches = sorted(
        p for p in hosts.skills_root.glob(f"plugins/*/skills/{name}") if p.is_dir()
    )
    if not matches:
        raise SkillNotFound(
            f"no skill named {name!r} under skills root {hosts.skills_root}"
        )
    if len(matches) > 1:
        raise HostsError(
            f"skill name {name!r} is ambiguous across plugins: "
            + ", ".join(str(m) for m in matches)
        )
    return matches[0]


def canon_read_roots(hosts: Hosts, *, home: Path | None = None) -> list[Path]:
    """The pane charter's read-scope helper (09 §11 Y-2, built at 10 U0):
    given the registered host set, the CANON-SURFACE read prefixes — never
    a whole host repo (H-3's ``host add`` consents to compilers WRITING
    managed sections, not a model session reading an entire tree,
    untracked files included). Every returned path is ``resolve()``d
    (realpath-canonicalized); the pane callback matches candidate reads as
    path prefixes against this list — existence on disk is NOT required
    (a freshly-registered host's ``hooks/self-learn/`` may not exist yet,
    and that is still an allowed prefix for the guard the analyst is about
    to write there).

    Three families, all under the registered hosts (never
    ``SELF_LEARN_HOME`` or the plugin's own ``references/`` dir — those
    are the OTHER two roots of the three-root scope; a caller composes all
    three, this function owns only the host-derived ones):

    - skill trees under ``skills_root`` — ``plugins/*/skills/*/`` (each
      resolved existing skill directory; SKILL.md + its references live
      inside it);
    - the hook-canon dirs (13 §7.3/D1): ``<skills_root>/hooks/self-learn/``
      (project/user-scope guards; included even if not yet created) and
      each existing ``plugins/*/hooks/`` (skill-scope guards, one per
      plugin that has any);
    - each registered PROJECT host's compile-target files — its
      ``CLAUDE.md`` (the literal target ``verbs._resolve_target`` writes
      via ``host / "CLAUDE.md"``) and its whole ``references/`` dir (the
      literal ``host / "references"`` root ``verbs._resolve_target``'s
      ``reference`` branch resolves against — covers ``LEARNINGS.md`` and
      any other named reference file inside it; the compiler's own
      ``"references"`` literal is reused here rather than re-listing
      individual filenames). When given the ledger home, include the
      specific files of recorded project skills, never their directories.

    User scope is deliberately absent: its ``~/.claude/CLAUDE.md`` target
    stays excerpt-only in the pane's first message (Y-2), never a read
    root.
    """
    roots: list[Path] = []
    if hosts.skills_root is not None:
        root = hosts.skills_root.resolve()
        roots.extend(
            sorted(p.resolve() for p in root.glob("plugins/*/skills/*") if p.is_dir())
        )
        roots.append((root / HOOK_CANON_USER_DIR).resolve())
        roots.extend(
            sorted(p.resolve() for p in root.glob("plugins/*/hooks") if p.is_dir())
        )
    for project in hosts.projects:
        host = Path(project).resolve()
        roots.append((host / "CLAUDE.md").resolve())
        roots.append((host / "references").resolve())
    if home is not None:
        from . import project_skills

        for meta in sorted((home / "skills").glob("*/meta.yaml")):
            try:
                skill = project_skills.resolve(home, meta.parent.name)
                if skill is None or skill.host not in hosts.projects:
                    continue
                roots.append(skill.entry)
                if skill.mode == "plain" and skill.target.is_file():
                    roots.append(skill.target)
            except (HostsError, OSError, ValueError):
                continue  # No read permission through a broken binding or link.
    return roots


def ancestors_of(hosts: Hosts, path: Path | str) -> list[Path]:
    """U-ancestry §6.1: the registered project hosts that are PROPER
    resolved-path prefixes of ``path`` — never the target itself, never a
    sibling, never a descendant — ordered NEAREST-first (longest prefix
    first).

    Pure path arithmetic over the registered host set: no filesystem
    consultation beyond ``resolve()`` (no ``is_dir``, no read), no VCS
    boundary (measured, U-ancestry §2.3: Claude Code's ancestor walk
    crosses git roots — a derivation that stopped at one would model a
    rule that does not exist), and **derived, never persisted** — nothing
    here writes a byte anywhere; the relation is recomputed from
    ``hosts.yaml`` on every call, so ``host add``/``host remove`` changes
    it immediately (LOAD6).

    Both sides are ``Path.resolve()``d, matching how the real ancestor
    walk operates on the live cwd it is given (U-ancestry §6.1 note): a
    host reached only through a symlink whose realpath sits elsewhere is
    out of scope — not live on any registered host today."""
    if os.name == "nt":
        return _ancestors_of_windows(hosts, path)
    target = Path(path).resolve()
    target_str = str(target)
    candidates = []
    for project in hosts.projects:
        candidate = Path(project).resolve()
        prefix = str(candidate) + os.sep
        if target_str.startswith(prefix):
            candidates.append(candidate)
    # Nearest-first: the longest matching prefix is the closest ancestor.
    candidates.sort(key=lambda p: len(str(p)), reverse=True)
    return candidates


def windows_strictly_under(root: Path | str, path: Path | str) -> bool:
    """Windows: is *path* strictly below *root*, compared as Windows
    compares names (case-insensitively, either separator,
    ``premises._windows_covers``)? Never *root* itself, never a sibling
    (``C:\\xy`` is not under ``C:\\x``). Pure."""
    import ntpath

    from .premises import _windows_covers

    def key(p: Path | str) -> str:
        text = str(p)
        if text.startswith("\\\\?\\") and text[5:6] == ":":
            text = text[4:]
        return ntpath.normcase(text).rstrip("\\")

    return _windows_covers(str(root), str(path)) and key(root) != key(path)


def _ancestors_of_windows(hosts: Hosts, path: Path | str) -> list[Path]:
    """:func:`ancestors_of` on Windows: the same relation, with the prefix
    test case-insensitive (:func:`windows_strictly_under`)."""
    target = Path(path).resolve()
    candidates = [
        candidate for candidate in (Path(project).resolve() for project in hosts.projects)
        if windows_strictly_under(candidate, target)
    ]
    candidates.sort(key=lambda p: len(str(p)), reverse=True)
    return candidates


def unregistered_ancestor_dirs(hosts: Hosts, path: Path | str) -> list[Path]:
    """U-ancestry §6.1: the content-free probe for doctrine §3's "an
    unregistered ancestor is a fact you tell the human, never something
    you register yourself" — directories strictly between ``path`` and
    its nearest REGISTERED ancestor (or the filesystem root, when there
    is none) that carry a ``CLAUDE.md`` or ``.claude/CLAUDE.md``.

    Returns PATHS ONLY — no caller may read the bytes of anything this
    reports (U-ancestry ANC5); this function itself never opens the
    ``CLAUDE.md``/``.claude/CLAUDE.md`` it detects, only
    :meth:`Path.is_file`s it. Ordered nearest-first, matching
    :func:`ancestors_of`."""
    target = Path(path).resolve()
    nearest = ancestors_of(hosts, target)
    floor = nearest[0] if nearest else Path(target.anchor)

    hits: list[Path] = []
    cur = target.parent
    while cur != floor and cur != cur.parent:
        if (cur / "CLAUDE.md").is_file() or (cur / ".claude" / "CLAUDE.md").is_file():
            hits.append(cur)
        cur = cur.parent
    return hits


def _git_stdout(path: Path, *args: str) -> str | None:
    """stdout of one bounded local ``git -C <path> …`` call, or None when
    git is not installed (``OSError``), the call does not finish in
    :data:`gitops.GIT_LOCAL_TIMEOUT`, or it exits non-zero. Every None is
    "cannot tell", which :func:`capture_host_path` turns into "leave the
    path as it is"."""
    from .primitives import procs

    try:
        proc = procs.run_bounded(
            ["git", "-C", str(path), *args], timeout=gitops.GIT_LOCAL_TIMEOUT
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


#: FW-162: Claude Code's own worktree placement, ``<repo>/.claude/worktrees/
#: <name>`` — read ONLY for a path that no longer exists.
_WORKTREES_PARTS = (".claude", "worktrees")


def _removed_worktree_host(hosts: Hosts, target: Path) -> Path | None:
    """FW-162, for a *target* that does NOT exist as a directory: the
    registered project host ``<P>`` when *target* is ``<P>/.claude/
    worktrees/<name>`` or below it, else None. ``<P>`` must be EXACTLY a
    registered project host (:func:`is_project_host`, never an ancestor
    match); with several ``.claude/worktrees`` segments on the path, the
    innermost is tried first. Path arithmetic only — the caller has
    already established that the directory is gone, which is the only
    case this may ever be asked about."""
    if os.name == "nt":
        return _removed_worktree_host_windows(hosts, target)
    parts = target.parts
    n = len(_WORKTREES_PARTS)
    for i in range(len(parts) - n - 1, 0, -1):
        if parts[i : i + n] != _WORKTREES_PARTS:
            continue
        candidate = Path(*parts[:i])
        if is_project_host(hosts, candidate):
            return candidate.resolve()
    return None


def _worktree_segments_at(parts: tuple[str, ...]) -> list[int]:
    """Windows: the indexes ``i`` (innermost first, never the anchor) where
    *parts* holds ``.claude`` then ``worktrees`` followed by at least one
    more component, compared as Windows compares names: case-insensitively
    (``.Claude\\Worktrees``). Pure, so the Linux suite runs it."""
    folded = tuple(part.casefold() for part in parts)
    n = len(_WORKTREES_PARTS)
    return [
        i for i in range(len(parts) - n - 1, 0, -1)
        if folded[i : i + n] == _WORKTREES_PARTS
    ]


def _removed_worktree_host_windows(hosts: Hosts, target: Path) -> Path | None:
    """:func:`_removed_worktree_host` on Windows. A transcript's recorded
    working directory can differ in case (``c:\\users\\…\\.Claude\\…``) or
    separator from the registered host: ``target`` is a ``WindowsPath``, so
    either separator is already one, and the segments match
    case-insensitively here, and the host part is compared with each
    registered project through ``names.registration_key``, Windows'
    case-folded key. The answer is the registered host's own path (its
    on-disk spelling when it exists, else as registered), never the
    transcript's casing. A prefix the key refuses (``C:\\repo.``,
    ``C:\\NUL``, a rooted path without a drive) or a registered entry that
    cannot be keyed matches nothing: the caller keeps the path unchanged."""
    parts = target.parts
    for i in _worktree_segments_at(parts):
        try:
            key = names.registration_key(Path(*parts[:i]).resolve())
        except (OSError, ValueError):
            continue
        for project in hosts.projects:
            try:
                registered = Path(project).expanduser().resolve()
                if names.registration_key(registered) == key:
                    return registered
            except (OSError, ValueError):
                continue
    return None


def _windows_unkeyable(path: Path) -> bool:
    """Windows: ``names.registration_key`` refuses *path* (not an ordinary
    drive path), so it can match no registered host."""
    try:
        names.registration_key(path.resolve())
    except (OSError, ValueError):
        return True
    return False


def capture_host_path(home: Path | str, path: Path | str) -> Path:
    """FW-162: the project path a CAPTURE files under, given the path its
    producer derived from the session's working directory (teach and
    ``import-memory``: the git toplevel of cwd; the miner: the transcript's
    raw ``cwd``).

    When *path* lies inside a LINKED git worktree (``git worktree add``,
    wherever it sits — under ``.claude/worktrees/`` or anywhere else) and
    that worktree's MAIN working tree is a registered project host, the
    capture belongs to that host: this returns the main working tree, so
    the record lands in the host's bucket and its ``meta.yaml`` names the
    host. A worktree is disposable by construction (its branch merges and
    the directory is removed); a bucket keyed to it is unregistered, so
    ``route`` refused every record in it.

    For a path that EXISTS, detection is git's own answer, never a path
    pattern: ``--git-dir`` differs from ``--git-common-dir`` only inside a
    linked worktree (the same ``--git-common-dir``
    :func:`gitops.commit_lock_path` keys on), and ``git worktree list
    --porcelain`` names the main working tree first.

    For a path that does NOT exist as a directory — the nightly miner reads
    a session after it ends, often after its worktree was removed — git
    has nothing left to answer, so one narrow shape is read from the path
    itself (:func:`_removed_worktree_host`): ``<P>/.claude/worktrees/
    <name>[/…]`` with ``<P>`` exactly a registered project host files under
    ``<P>``. That pattern is never applied to a path that exists.

    Returns *path* UNCHANGED — exactly today's behaviour — when:

    - no project host is registered, or hosts.yaml does not load;
    - *path* does not exist as a directory and is not under a registered
      project host's ``.claude/worktrees/``;
    - git is not installed, does not finish, or *path* is not in a repo;
    - *path* is in a main working tree (a plain repo, a subdirectory of
      one, or a submodule) — only a linked worktree is ever remapped;
    - the worktree's own top level is itself a registered project host
      (that registration is explicit and wins);
    - the main working tree is not a registered project host — an
      unregistered repo's worktree, including one nested under a
      registered umbrella, keeps today's bucket (exact match only, never
      an ancestor match).

    Pure: reads hosts.yaml and asks git; writes nothing anywhere."""
    original = Path(path)
    try:
        hosts = load_hosts(home)
    except HostsError:
        return original
    if not hosts.projects:
        return original
    try:
        target = original.expanduser().resolve()
        if not target.is_dir():
            removed_host = _removed_worktree_host(hosts, target)
            return removed_host if removed_host is not None else original
        out = _git_stdout(
            target, "rev-parse", "--git-dir", "--git-common-dir", "--show-toplevel"
        )
        if out is None:
            return original
        lines = out.splitlines()
        if len(lines) != 3:
            return original
        # Relative answers (``.git``, ``../.git``) are relative to the
        # ``-C`` directory, exactly as :func:`gitops.commit_lock_path`
        # resolves them.
        git_dir = (target / lines[0]).resolve()
        common_dir = (target / lines[1]).resolve()
        if git_dir == common_dir:
            return original  # a main working tree, not a linked worktree
        if os.name == "nt" and _windows_unkeyable(Path(lines[2])):
            return original
        if is_project_host(hosts, Path(lines[2])):
            return original  # the worktree itself is a registered host
        if os.name == "nt":
            from .primitives._capture_windows import git_bytes

            try:
                listing_bytes = git_bytes(target, "worktree", "list", "--porcelain", "-z",
                                          timeout=gitops.GIT_LOCAL_TIMEOUT)
                first = listing_bytes.split(b"\0", 1)[0].decode("utf-8")
            except (gitops.GitOpsError, subprocess.TimeoutExpired, UnicodeDecodeError):
                return original
            if first.startswith("worktree "):
                main = Path(first.removeprefix("worktree "))
                if not _windows_unkeyable(main) and is_project_host(hosts, main):
                    return main.resolve()
            return original
        listing = _git_stdout(target, "worktree", "list", "--porcelain")
        if listing is None:
            return original
        first = listing.splitlines()[0] if listing.strip() else ""
        if not first.startswith("worktree "):
            return original
        main = Path(first[len("worktree "):])
        if not is_project_host(hosts, main):
            return original
        return main.resolve()
    except OSError:
        return original
