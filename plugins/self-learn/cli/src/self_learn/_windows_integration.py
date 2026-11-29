"""Windows only: what the released ledger and canon commands need on native
Windows that Linux does not (S-191, fix rounds 1 and 2).

Every caller imports this module inside an ``os.name == "nt"`` branch, so a
Linux process never loads it and binds none of its names. It holds:

- the hook refusal while the ``hooks`` capability is off: a distinct
  :class:`PlatformRefusal`, and :func:`runtime_refusal`, which the CLI asks
  before the watchdog, the sentinel, the telemetry spool and teach's
  pending fallback. Whether the top-level command ended in a platform
  refusal is :data:`PLATFORM_REFUSED`, a context variable: each
  ``cli.main`` call runs in its own context copy, so the state never
  outlives one invocation, and only the command's own top-level handler
  sets it (a proposal read or a refused sheet line stays local);
- one side-effect-free hook preflight shared by skill retire, rename,
  veto ``--rename-to`` and skill write (deployment and relink);
- the ``marketplace.json`` helpers (line endings per line, a bare-CR
  refusal, byte comparison, the rename rollback with its own snapshot);
- the rebind identity and memory-file checks.
"""

from __future__ import annotations

import contextvars
import difflib
import re
from pathlib import Path, PureWindowsPath

from .ledger_ops import ProposalError
from .verbs import DestinationUnavailable

#: True once this invocation's top-level command ended in a platform
#: refusal: its mutating epilogue then flushes (commits, pushes) nothing.
PLATFORM_REFUSED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "w4_platform_refused", default=False
)

HOOKS_UNAVAILABLE = "the hook destination is unavailable in Windows capture mode"


class PlatformRefusal(DestinationUnavailable):
    """A command refused because the platform cannot run part of it (a
    hook while ``hooks`` is off). Teach never captures a pending lesson
    after one."""


class PlatformProposalError(ProposalError):
    """A hook proposal, not validated here (its check runs Unix grep)."""


def mark_refused(exc: BaseException) -> None:
    """Called by a command's top-level handler with the exception that
    ended it: a platform refusal keeps the epilogue from flushing."""
    if isinstance(exc, (PlatformRefusal, PlatformProposalError)):
        PLATFORM_REFUSED.set(True)


def hooks_off() -> bool:
    from .primitives import capabilities

    return not capabilities.AVAILABLE["hooks"]


def hook_refusal(record_id: str) -> str | None:
    from .primitives.capabilities import hook_destination_refusal

    return hook_destination_refusal(record_id)


def refuse_hook(record_id: str) -> None:
    refusal = hook_refusal(record_id)
    if refusal is not None:
        raise PlatformRefusal(refusal)


#: Sheet verbs whose line moves, retires or replaces the lesson it names.
_SHEET_MOVES = frozenset({"reject", "defer", "retire", "supersede", "route", "replace"})


def sheet_line_refusal(home: Path, verb: str, record_id: str, fields) -> str | None:
    """The refusal for a sheet line that moves, retires or replaces a hook
    lesson (a reconsider correction, a retire or supersede, a replace
    merging one, a route of a routed one) while ``hooks`` is off, decided
    before the line's verb and its hold; ``None`` otherwise. A route line
    *to* a hook is refused by the route dispatch itself."""
    if not hooks_off() or verb not in _SHEET_MOVES:
        return None
    ids = [record_id]
    if verb == "replace":
        also = fields.get("also")
        ids += [also] if isinstance(also, str) else [a for a in also or () if isinstance(a, str)]
        dest = fields.get("dest")
        if isinstance(dest, str) and dest.partition(":")[0] == "hook":
            return hook_refusal(record_id)
    for rid in ids:
        if placed_hook(home, rid):
            return hook_refusal(rid)
    return None


def refuse_sheet_line(home: Path, verb: str, record_id: str, fields) -> None:
    refusal = sheet_line_refusal(home, verb, record_id, fields)
    if refusal is not None:
        raise PlatformRefusal(refusal)


# ------------------------------------------------- the CLI's early refusal


def _record(home: Path, record_id: str):
    from .ledger_ops import find_record_path
    from .records import Record

    path = find_record_path(home, record_id)
    return path, Record.from_path(path)


def placed_hook(home: Path, record_id: str | None) -> bool:
    """Whether *record_id* is a routed lesson whose placement is a hook
    (``False`` when it cannot be read: the verb reports that itself)."""
    if not record_id:
        return False
    try:
        _path, record = _record(home, record_id)
    except Exception:  # noqa: BLE001
        return False
    return record.status == "routed" and (record.routing or {}).get("destination") == "hook"


def wanted_hook(home: Path, record_id: str, dest: str | None) -> bool:
    """Whether a route of *record_id* would place a hook: an explicit
    ``--dest hook``, or no ``--dest`` and a proposal sibling naming hook
    (read as plain YAML: the hook validator runs Unix grep)."""
    if dest is not None:
        return dest.partition(":")[0] == "hook"
    return hook_proposal(home, record_id)


def hook_proposal(home: Path, record_id: str) -> bool:
    """Whether *record_id*'s proposal sibling names the hook destination."""
    from .ledger_ops import find_record_path, read_proposal

    try:
        path = find_record_path(home, record_id)
        sibling = path.parent.parent / "proposals" / f"{record_id}.yaml"
        return sibling.is_file() and read_proposal(sibling).get("destination") == "hook"
    except Exception:  # noqa: BLE001 -- unreadable: the verb reports it
        return False


def runtime_refusal(args, home: Path) -> str | None:
    """The refusal for a released command whose actual target places,
    moves, retires or stamps a hook while ``hooks`` is off, decided from
    the ledger before anything is written; ``None`` otherwise. A record
    that cannot be read is left to the verb, which reports it as it always
    has."""
    if not hooks_off():
        return None
    command = args.command
    checks: list[tuple[str, bool]] = []

    def record_supersedes(record_id: str) -> str | None:
        try:
            return _record(home, record_id)[1].supersedes
        except Exception:  # noqa: BLE001
            return None

    if command == "route" and not getattr(args, "dry_run", False):
        checks.append((args.id, wanted_hook(home, args.id, args.dest)))
        old = record_supersedes(args.id)
        checks.append((old or "", placed_hook(home, old)))
    elif command == "reroute":
        checks.append((args.id, placed_hook(home, args.id)))
        checks.append((args.id, wanted_hook(home, args.id, args.dest)))
    elif command == "retire":
        checks.append((args.id, placed_hook(home, args.id)))
    elif command == "supersede":
        checks.append((args.old_id, placed_hook(home, args.old_id)))
    elif command == "replace":
        for record_id in (args.id, *(args.also or ())):
            checks.append((record_id, placed_hook(home, record_id)))
        if args.dest is not None:
            checks.append((args.id, args.dest.partition(":")[0] == "hook"))
    elif command == "teach" and args.route and args.supersedes:
        checks.append((args.supersedes, placed_hook(home, args.supersedes)))
    elif command == "proposal" and getattr(args, "proposal_command", None) == "validate":
        if hook_proposal(home, args.id):
            return f"{args.id}: {PROPOSAL_UNVALIDATED}"
    for record_id, hook in checks:
        if hook:
            refusal = hook_refusal(record_id)
            if refusal is not None:
                return refusal
    return None


PROPOSAL_UNVALIDATED = f"a hook proposal is not validated on this platform: {HOOKS_UNAVAILABLE}"


def refuse_hook_proposal() -> None:
    """A hook proposal is not validated here: its pattern check runs Unix
    grep. Reads report the proposal as not validated; a command that ends
    on it is a platform refusal (:func:`mark_refused`)."""
    if hooks_off():
        raise PlatformProposalError(PROPOSAL_UNVALIDATED)


# ------------------------------------------------ skill files and hooks


def _declares_hooks(text: str | None) -> bool:
    from .skill_scaffold import _read_frontmatter

    if not text:
        return False
    front = _read_frontmatter(text)
    return isinstance(front.mapping, dict) and "hooks" in front.mapping


def skill_hook_refusal(home: Path, name: str, *, exposing: str | None = None,
                       moving: bool = True) -> str | None:
    hooks_off = lambda: True  # noqa: E731 -- MUTANT M8
    """The one hook preflight for skill retire, rename, veto ``--rename-to``
    and skill write, while ``hooks`` is off; side-effect free (it reads the
    skills root's files and the ledger's records, nothing else), so it runs
    before the global script audit, a veto commit and any registry or host
    write. Refused when the skill's SKILL.md frontmatter, or *exposing*
    (the SKILL.md text a write is about to deploy), declares ``hooks``;
    and, when *moving* (retire, rename), when the plugin folder holds a
    ``hooks`` folder or a routed hook lesson's recorded ``script_path``.
    Path components compare case-insensitively, as Windows resolves them."""
    if not hooks_off():
        return None
    from . import skill_writer

    root = skill_writer._skills_root_or_none(home)
    reasons: list[str] = []
    if root is not None and skill_writer._valid_name(name):
        md = skill_writer.skill_dir(root, name) / skill_writer.SKILL_ENTRY_FILE
        try:
            current = md.read_text(encoding="utf-8") if md.is_file() else None
        except (OSError, UnicodeError):
            current = None
        if _declares_hooks(current):
            reasons.append(f"its {skill_writer.SKILL_ENTRY_FILE} declares hooks")
        if moving:
            hits = _plugin_hook_files(home, root, name)
            if hits:
                reasons.append(f"its plugin holds hook files ({', '.join(hits)})")
    if _declares_hooks(exposing):
        reasons.append(f"the {skill_writer.SKILL_ENTRY_FILE} to deploy declares hooks")
    if not reasons:
        return None
    return f"{name}: {'; '.join(reasons)}; {HOOKS_UNAVAILABLE}"


def _plugin_hook_files(home: Path, root: Path, name: str) -> list[str]:
    from . import ledger_ops
    from .ledger import discover_buckets
    from .records import Record

    prefix = f"plugins/{name}/".casefold()
    hits: set[str] = set()
    plugin = root / "plugins" / name
    if plugin.is_dir():
        for path in plugin.rglob("*"):
            rel = path.relative_to(plugin)
            if rel.parts and rel.parts[0].casefold() == "hooks" and not path.is_dir():
                hits.add(f"plugins/{name}/{rel.as_posix()}")
    for bucket in discover_buckets(home):
        resolved = bucket.path / "resolved"
        if not resolved.is_dir():
            continue
        for path in sorted(resolved.glob("lrn-*.md")):
            try:
                record = Record.from_path(path)
            except ledger_ops.UNREADABLE_RECORD_ERRORS:
                continue
            routing = record.routing or {}
            meta = routing.get("hook") if isinstance(routing.get("hook"), dict) else {}
            rel = meta.get("script_path") if isinstance(meta, dict) else None
            if routing.get("destination") == "hook" and isinstance(rel, str) and rel:
                spelled = PureWindowsPath(rel).as_posix()
                if spelled.casefold().startswith(prefix):
                    hits.add(spelled)
    return sorted(hits)


def skill_hooks_refusal(mapping) -> str | None:
    """A loose skill whose frontmatter registers hooks is not adopted while
    ``hooks`` is off: adoption exposes it through the runtime link."""
    if hooks_off() and isinstance(mapping, dict) and "hooks" in mapping:
        return f"SKILL.md declares hooks, which register commands; {HOOKS_UNAVAILABLE}"
    return None


# ---------------------------------------------------- marketplace bytes

_LINE = re.compile(r"[^\n]*\n|[^\n]+$")


def marketplace_text(path: Path, text: str) -> str:
    """*text* (the new content, any line endings) spelled with *path*'s own
    line endings, line by line: every line the change leaves keeps its own
    terminator, a changed line takes the terminator of the line at its place
    in the run it replaces, and a line beyond that run takes the file's
    majority ending (CRLF on a tie with at least one CRLF). A missing file gets *text* with LF."""
    text = text.replace("\r\n", "\n")
    try:
        raw = path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return text
    old = _LINE.findall(raw)
    old_body = [line[:-2] if line.endswith("\r\n") else line.rstrip("\n") for line in old]
    old_end = [line[len(body):] for line, body in zip(old, old_body)]
    new = _LINE.findall(text)
    new_body = [line.rstrip("\n") for line in new]
    crlf = raw.count("\r\n")
    eol = "\r\n" if crlf and crlf >= raw.count("\n") - crlf else "\n"
    out: list[str] = []
    matcher = difflib.SequenceMatcher(a=old_body, b=new_body, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        for k, j in enumerate(range(j1, j2)):
            if not new[j].endswith("\n"):
                out.append(new_body[j])
                continue
            end = eol
            if tag in ("equal", "replace") and k < i2 - i1:
                end = old_end[i1 + k] or eol
            out.append(new_body[j] + end)
    return "".join(out)


def holds_bytes(path: Path, text: str) -> bool:
    """Whether *path* is a file holding exactly *text*'s UTF-8 bytes."""
    try:
        return path.is_file() and path.read_bytes() == text.encode("utf-8")
    except OSError:
        return False


def bare_cr(path: Path) -> bool:
    """Whether *path* ends a line with a lone carriage return, which the
    per-line ending helper does not keep: such a file is refused, unwritten."""
    try:
        return b"\r" in path.read_bytes().replace(b"\r\n", b"")
    except OSError:
        return False


BARE_CR = ("marketplace.json ends a line with a lone carriage return; self-learn "
           "cannot keep its line endings, so a person must normalize it first")


def snapshot(plan, paths) -> None:
    """Keep *paths*' worktree bytes on the rename *plan* itself (its own
    rollback snapshot, taken under the lock by the run that applies it)."""
    saved = {}
    for path in paths:
        path = Path(path)
        try:
            saved[path] = path.read_bytes()
        except OSError:
            pass
    setattr(plan, "_w4_prior", saved)


def _write_once(path: Path, data: bytes) -> None:
    """*data* at *path*, written only when the file does not hold it."""
    from .primitives import fsops

    try:
        if path.is_file() and path.read_bytes() == data:
            return
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(path, data, preserve_mode=True, fsync=True, follow_symlinks=True)


def undo_move(plan) -> str:
    """:func:`skill_writer._undo_move` on Windows: the same steps, each
    file restored once to the bytes the plan's snapshot holds (HEAD's text
    when the snapshot has none)."""
    from . import gitops
    from .skill_writer import _MARKETPLACE_REL, _make_executable, _prune_empty_dirs

    prior: dict[Path, bytes] = getattr(plan, "_w4_prior", {})
    root = plan.root
    marketplace = root / _MARKETPLACE_REL
    for path in plan.writes:
        if path.is_file() or path.is_symlink():
            path.unlink()
    for path, text in plan.removals.items():
        _write_once(path, prior[path] if path in prior else text.encode("utf-8"))
        if path in plan.executable:
            _make_executable(path)
    _write_once(marketplace, prior[marketplace] if marketplace in prior else plan.marketplace_head.encode("utf-8"))
    touched = [*plan.writes, *plan.removals, marketplace]
    try:
        gitops.unstage(root, [p for p in touched if p.exists() or gitops.known_paths(root, [p])])
    except gitops.GitOpsError as exc:
        return f"the files were put back but could not be unstaged ({exc})"
    _prune_empty_dirs(root / "plugins" / plan.new)
    return "the skills root was put back as it was"


def _is_path(ref: str) -> bool:
    pure = PureWindowsPath(ref)
    return bool(pure.drive or pure.root) or "/" in ref or "\\" in ref or ref.startswith("~")


def project_bucket_for(home: Path, ref: str) -> Path | None:
    """:func:`hosts._project_bucket_for` on Windows: a slug is one valid
    component naming a bucket; a path finds the bucket hashed from it,
    which must record that same path. Anything else is refused."""
    from .hosts import HostsError, slug_for
    from .ledger_ops import bucket_project_path
    from .primitives import names

    projects = home / "projects"
    if not _is_path(ref):
        try:
            by_slug = names.component_path(projects, ref)
        except ValueError as exc:
            raise HostsError(f"{ref!r} is neither a bucket name nor an absolute path: {exc}") from exc
        return by_slug if by_slug.is_dir() and by_slug.parent == projects else None
    try:
        by_path = names.component_path(projects, slug_for(ref))
    except ValueError as exc:
        raise HostsError(f"{ref!r}: {exc}") from exc
    if not by_path.is_dir():
        return None
    recorded = bucket_project_path(by_path)
    if recorded is None or names.registration_key(recorded) != names.registration_key(
        Path(ref).expanduser()
    ):
        raise HostsError(
            f"the bucket for {ref!r} ({by_path.name}) records another project path; "
            "name the bucket by its slug (see `self-learn status`)"
        )
    return by_path


def check_rebind(hosts, bucket: Path | None, old_path: Path | None, ref: str) -> None:
    """With no bucket, the old path must be a registered project: a rebind
    moves a registration, it never invents one for a host never added."""
    from .hosts import HostsError
    from .primitives import names

    if bucket is not None or old_path is None:
        return
    key = names.registration_key(old_path)
    if not any(names.registration_key(Path(p)) == key for p in hosts.projects):
        raise HostsError(
            f"no project bucket for {ref!r} and no registered project at that path — "
            "name its slug (see `self-learn status`) or its old registered path"
        )


# ------------------------------------------------------------- memory


def memory_child(memory_dir: Path, filename: str) -> Path | None:
    """*memory_dir*'s direct child *filename*, or ``None`` when the name is
    not one valid local file name (a drive, a separator, a reserved name)
    or the child, or the folder, is a link or reparse point."""
    from .primitives import links, names

    try:
        target = names.component_path(memory_dir, filename)
        if links.is_any_link(target):
            return None
        if target.exists() and target.resolve().parent != memory_dir.resolve():
            return None
    except (ValueError, OSError):
        return None
    return target
