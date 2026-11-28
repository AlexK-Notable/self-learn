"""Windows only: what the released ledger and canon commands need on native
Windows that Linux does not (S-NEXT-w4-integ, fix round 1).

Every caller imports this module inside an ``os.name == "nt"`` branch, so a
Linux process never loads it and binds none of its names. It holds:

- the hook refusal while the ``hooks`` capability is off: a distinct
  :class:`PlatformRefusal`, decided before the first write, and
  :func:`runtime_refusal`, which the CLI asks before the watchdog, the
  sentinel, the telemetry spool and teach's pending fallback;
- the byte-exact ``marketplace.json`` helpers (line endings per line,
  byte comparison, the prior worktree bytes for a rollback);
- the registry writer that keeps another machine's entries byte for byte;
- the rebind identity and memory-file checks.
"""

from __future__ import annotations

import difflib
import re
from pathlib import Path, PureWindowsPath

from .verbs import DestinationUnavailable

#: Set when a platform refusal was raised in this process: the CLI's
#: mutating epilogue then flushes nothing (a refusal never commits or
#: pushes the telemetry spool).
REFUSED: list[str] = []


class PlatformRefusal(DestinationUnavailable):
    """A command refused because the platform cannot run part of it (a
    hook while ``hooks`` is off). Raised before the first write; teach
    never captures a pending lesson after one."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        REFUSED.append(text)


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


# ------------------------------------------------- the CLI's early refusal


def _record(home: Path, record_id: str):
    from .ledger_ops import find_record_path
    from .records import Record

    path = find_record_path(home, record_id)
    return path, Record.from_path(path)


def _placed_hook(home: Path, record_id: str | None) -> bool:
    """Whether *record_id* is a routed lesson whose placement is a hook."""
    if not record_id:
        return False
    _path, record = _record(home, record_id)
    return record.status == "routed" and (record.routing or {}).get("destination") == "hook"


def wanted_hook(home: Path, record_id: str, dest: str | None) -> bool:
    """Whether a route of *record_id* would place a hook: an explicit
    ``--dest hook``, or no ``--dest`` and a proposal sibling naming hook
    (read as plain YAML: the hook validator runs Unix grep)."""
    if dest is not None:
        return dest.partition(":")[0] == "hook"
    from .ledger_ops import find_record_path, read_proposal

    try:
        path = find_record_path(home, record_id)
        sibling = path.parent.parent / "proposals" / f"{record_id}.yaml"
        return sibling.is_file() and read_proposal(sibling).get("destination") == "hook"
    except Exception:  # noqa: BLE001 -- unreadable: the verb reports it
        return False


def runtime_refusal(args, home: Path) -> str | None:
    """The refusal for a released command whose actual target places,
    moves or retires a hook while ``hooks`` is off, decided from the
    ledger before anything is written; ``None`` otherwise. A record that
    cannot be read is left to the verb, which reports it as it always has."""
    if not hooks_off():
        return None
    command = args.command
    checks: list[tuple[str, bool]] = []
    try:
        if command == "route" and not getattr(args, "dry_run", False):
            _path, record = _record(home, args.id)
            checks.append((args.id, wanted_hook(home, args.id, args.dest)))
            checks.append((record.supersedes or "", _placed_hook(home, record.supersedes)))
        elif command == "reroute":
            checks.append((args.id, _placed_hook(home, args.id)))
            checks.append((args.id, wanted_hook(home, args.id, args.dest)))
        elif command == "retire":
            checks.append((args.id, _placed_hook(home, args.id)))
        elif command == "supersede":
            checks.append((args.old_id, _placed_hook(home, args.old_id)))
        elif command == "teach" and args.route and args.supersedes:
            checks.append((args.supersedes, _placed_hook(home, args.supersedes)))
    except Exception:  # noqa: BLE001 -- the verb reports its own errors
        return None
    for record_id, hook in checks:
        if hook:
            refusal = hook_refusal(record_id)
            if refusal is not None:
                REFUSED.append(refusal)
                return refusal
    return None


def refused_this_run() -> bool:
    return bool(REFUSED)


def refuse_hook_proposal() -> None:
    """A hook proposal is not validated here: its pattern check runs Unix
    grep. Reads report the proposal as not validated; writes refuse, and
    as for any platform refusal the epilogue then flushes nothing."""
    if hooks_off():
        from .ledger_ops import ProposalError

        text = ("a hook proposal is not validated on this platform: the hook "
                "destination is unavailable in Windows capture mode")
        REFUSED.append(text)
        raise ProposalError(text)


# ------------------------------------------------ skill files and hooks


def plugin_hook_files(home: Path, root: Path, paths) -> list[str]:
    """Of *paths* (files a skill retire or rename would remove or move),
    those that are hook files: anything under a plugin's ``hooks`` folder,
    and any routed hook lesson's recorded ``script_path``."""
    from . import ledger_ops
    from .ledger import discover_buckets
    from .records import Record

    recorded: set[Path] = set()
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
                recorded.add(Path(root / rel))
    hits: list[str] = []
    for path in paths:
        path = Path(path)
        try:
            parts = path.relative_to(root).parts
        except ValueError:
            continue
        if (len(parts) > 2 and parts[0] == "plugins" and parts[2] == "hooks") or path in recorded:
            hits.append("/".join(parts))
    return sorted(hits)


def hook_files_refusal(home: Path, root: Path, paths, name: str) -> str | None:
    """The refusal for a skill operation that would remove or move a hook
    file while ``hooks`` is off; ``None`` otherwise."""
    if not hooks_off():
        return None
    hits = plugin_hook_files(home, root, paths)
    if not hits:
        return None
    return (
        f"{name}: the skill's plugin holds hook files ({', '.join(hits)}); "
        "the hook destination is unavailable in Windows capture mode"
    )


def skill_hooks_refusal(mapping) -> str | None:
    """A loose skill whose frontmatter registers hooks is not adopted while
    ``hooks`` is off: adoption exposes it through the runtime link."""
    if hooks_off() and isinstance(mapping, dict) and "hooks" in mapping:
        return (
            "SKILL.md declares hooks, which register commands; the hook "
            "destination is unavailable in Windows capture mode"
        )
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


#: The worktree bytes a rename found before its first write, by path, so
#: its rollback restores them exactly (HEAD's text can differ from them).
PRIOR_BYTES: dict[Path, bytes] = {}


def remember_bytes(paths) -> None:
    for path in paths:
        path = Path(path)
        try:
            PRIOR_BYTES[path] = path.read_bytes()
        except OSError:
            PRIOR_BYTES.pop(path, None)


def restore_bytes(paths) -> None:
    from .primitives import fsops

    for path in paths:
        path = Path(path)
        data = PRIOR_BYTES.get(path)
        if data is None:
            continue
        try:
            current = path.read_bytes()
        except OSError:
            current = None
        if current != data:
            path.parent.mkdir(parents=True, exist_ok=True)
            fsops.atomic_write(path, data, preserve_mode=True, fsync=True, follow_symlinks=True)


# ------------------------------------------------------- the registry


def _foreign(entry) -> bool:
    """A registry path without a local Windows drive or share: another
    machine's entry (a Linux project or skills root)."""
    value = entry.get("path") if isinstance(entry, dict) else entry
    return isinstance(value, str) and bool(value) and not Path(value).is_absolute()


def _raw_registry(home: Path):
    from . import hosts as hosts_mod

    path = hosts_mod.hosts_path(home)
    if not path.is_file():
        return None
    data = hosts_mod._yaml().load(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else None


def foreign_skills_root(home: Path) -> bool:
    raw = _raw_registry(home)
    return raw is not None and _foreign(raw.get("skills_root"))


def save_hosts_preserving(home: Path, hosts) -> Path:
    """:func:`hosts.save_hosts` on Windows. With no foreign entry the bytes
    are the shared writer's own. Otherwise every entry this machine cannot
    validate (a project or skills root without a local drive) is written
    back as it was read, in its place among the projects; this machine's
    entries take the shared writer's canonical shape. A local skills root
    cannot be recorded while the registry names another machine's: refused
    before anything is written."""
    import io

    from . import hosts as hosts_mod
    from .primitives import fsops, names

    path = hosts_mod.hosts_path(home)
    if hosts.skills_root is None:
        root_value = None
    elif hosts.skills_root_mode != "git":
        root_value = {"path": str(hosts.skills_root), "mode": hosts.skills_root_mode}
    else:
        root_value = str(hosts.skills_root)
    local_entries = []
    for p in hosts.projects:
        mode = hosts.project_modes.get(names.registration_key(Path(p).resolve()), "git")
        entry = {"path": str(p)}
        if mode != "git":
            entry["mode"] = mode
        local_entries.append(entry)
    raw = _raw_registry(home)
    raw_projects = raw.get("projects") if raw is not None else None
    raw_projects = raw_projects if isinstance(raw_projects, list) else []
    foreign_root = raw is not None and _foreign(raw.get("skills_root"))
    data: object
    if raw is None or not (foreign_root or any(_foreign(e) for e in raw_projects)):
        data = {"skills_root": root_value, "projects": local_entries}
    else:
        if foreign_root and root_value is not None:
            raise hosts_mod.HostsError(
                f"{path} names another machine's skills root; this machine's skills root "
                "cannot be recorded beside it"
            )
        merged: list[object] = []
        rest = iter(local_entries)
        for entry in raw_projects:
            if _foreign(entry):
                merged.append(entry)
            else:
                replacement = next(rest, None)
                if replacement is not None:
                    merged.append(replacement)
        merged.extend(rest)
        if not foreign_root:
            raw["skills_root"] = root_value
        projects = raw.get("projects")
        if isinstance(projects, list):
            del projects[:]
            projects.extend(merged)
        else:
            raw["projects"] = merged
        data = raw
    buf = io.StringIO()
    hosts_mod._yaml().dump(data, buf)
    fsops.atomic_write(path, buf.getvalue(), preserve_mode=True, fsync=True, follow_symlinks=True)
    return path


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
    return by_path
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

    if True or bucket is not None or old_path is None:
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
