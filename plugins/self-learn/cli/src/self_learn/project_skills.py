"""Skill lesson destinations in registered projects. Never author or adopt a skill."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path
import re

from . import gitops
from .hosts import Hosts, HostsError, host_mode, is_project_host, load_hosts, validate_host_path
from .primitives import names

READ = "Read [SKILL.local.md](SKILL.local.md) beside this file if present. Report any error reading it."
LOCAL = "SKILL.local.md"


@dataclass(frozen=True)
class Binding:
    host: Path
    plugin: str
    name: str
    mode: str

    @property
    def entry(self) -> Path:
        return self.host / "plugins" / self.plugin / "skills" / self.name / "SKILL.md"

    @property
    def target(self) -> Path:
        return self.entry.with_name(LOCAL) if self.mode == "plain" else self.entry

    def data(self) -> dict:
        return {"path": str(self.host), "plugin": self.plugin, "mode": self.mode}


def _literal(name: str) -> bool:
    return bool(name and name not in (".", "..") and not re.search(r"[\\/:*?\[\]\x00-\x1f]", name))


def read(meta: Path) -> Binding:
    from .ledger_ops import ProposalError, _load_yaml_map

    try:
        data = _load_yaml_map(meta)
        path, plugin, mode = data.get("path"), data.get("plugin"), data.get("mode")
        if (not meta.is_symlink() and isinstance(path, str) and Path(path).is_absolute()
                and isinstance(plugin, str) and _literal(plugin) and mode in ("git", "plain")
                and _literal(meta.parent.name) and set(data) == {"path", "plugin", "mode"}):
            return Binding(Path(path), plugin, meta.parent.name, mode)
    except (OSError, ValueError, ProposalError) as exc:
        raise HostsError(f"Cannot read project skill binding {meta}: {exc}") from exc
    raise HostsError(f"Invalid project skill binding in {meta}")


def bindings(home: Path, host: Path, *, changing_mode: bool = False):
    from pathlib import PurePosixPath, PureWindowsPath

    from . import os_fit

    for meta in sorted((home / "skills").glob("*/meta.yaml")):
        raw = os_fit._bucket_recorded_path(meta.parent)
        # Without an absolute path we cannot rule out this project's own
        # lessons. Keep malformed empty buckets visible in self-check.
        if not isinstance(raw, str) or not (PurePosixPath(raw).is_absolute() or PureWindowsPath(raw).is_absolute()):
            if changing_mode and any(meta.parent.glob("*/lrn-*.md")):
                raise HostsError(f"Cannot change mode until the project path in {meta} is repaired")
            continue
        if os_fit._other_system_of(raw) or Path(raw) != host:
            continue
        binding = read(meta)
        if binding.host == host:
            yield meta, binding


def has_live(meta: Path) -> bool:
    from . import domain
    from .records import Record

    return any(domain.is_canon_live(Record.from_path(p))
               for p in (meta.parent / "resolved").glob("lrn-*.md"))


def mode_updates(home: Path, host: Path, old_mode: str, mode: str) -> dict[Path, Binding]:
    """Only a dormant bucket can change its publication boundary."""
    from . import compilers
    from .records import RecordError

    changes = {}
    for meta, skill in bindings(home, host, changing_mode=True):
        if skill.mode != old_mode or any((meta.parent / "pending").glob("lrn-*.md")):
            raise HostsError(f"Project skill {skill.name} still needs {skill.mode} mode")
        try:
            if has_live(meta):
                raise HostsError(f"Retire or move lessons in project skill {skill.name} before changing mode")
            if skill.target.exists():
                check_write(skill, removal=True)
                text = skill.target.read_text(encoding="utf-8")
                if compilers.BEGIN_MARKER in text and compilers.compile_managed_text(text, []).changed:
                    raise HostsError(f"Recompile {skill.name} to clear its lessons before changing mode")
        except (OSError, ValueError, RecordError, compilers.CompileError, gitops.GitOpsError) as exc:
            raise HostsError(f"Cannot verify cleanup of {skill.name}: {exc}") from exc
        changes[meta] = Binding(host, skill.plugin, skill.name, mode)
    return changes


def _check_files(skill: Binding, *, missing_ok: bool = False) -> None:
    # A link or a nested checkout would bypass the selected registration.
    host = skill.host
    if host.resolve() != host:
        raise HostsError(f"Project moved or linked: {host}")
    for path in (skill.entry, skill.target, *skill.entry.parents):
        if path == host:
            break
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise HostsError(f"Refusing a linked project skill path: {path}")
        if path.is_dir() and (path / ".git").exists():
            raise HostsError(f"Nested repository at {path}")
    if not missing_ok and not skill.entry.is_file():
        raise HostsError(f"Missing project skill {skill.entry}")
    if skill.target.exists() and (not skill.target.is_file() or skill.target.stat().st_nlink != 1):
        raise HostsError(f"Expected an unlinked regular file at {skill.target}")


def _validate(home: Path, hosts: Hosts, skill: Binding, *, missing_ok: bool = False) -> None:
    if not is_project_host(hosts, skill.host):
        raise HostsError(f"Skill {skill.name} belongs to unregistered project {skill.host}")
    if host_mode(home, skill.host, registration="project") != skill.mode:
        raise HostsError(f"Skill {skill.name} needs its original {skill.mode} registration at {skill.host}")
    validate_host_path(home, skill.host, "project")
    _check_files(skill, missing_ok=missing_ok)


def dormant(meta: Path, skill: Binding) -> bool:
    """A retired skill owes neither a missing file nor an empty private block."""
    from .compilers import BEGIN_MARKER, END_MARKER

    if has_live(meta):
        return False
    if not skill.target.exists():
        return True
    if skill.mode != "plain" or skill.entry.exists():
        return False
    check_write(skill, removal=True, writing=True)
    return skill.target.read_text(encoding="utf-8") == f"{BEGIN_MARKER}\n{END_MARKER}\n"


def nothing_to_remove(home: Path, meta: Path, record_id: str) -> bool:
    """A missing entry can still have a private block needing normal cleanup.
    When both files disappeared, first rule out a moved lesson."""
    skill = read(meta)
    if skill.entry.exists() or skill.target.exists():
        return False
    hosts = load_hosts(home)
    _validate(home, hosts, skill, missing_ok=True)
    for host in dict.fromkeys([skill.host, hosts.skills_root]):
        if host is None:
            continue
        for path in host.glob(f"plugins/*/skills/*/{skill.target.name}"):
            # An unrelated linked skill is neither a move nor ours to read.
            if any(p.is_symlink() or getattr(p, "is_junction", lambda: False)()
                   for p in (path, *path.parents[:4])):
                continue
            candidate = Binding(host, path.parents[2].name, path.parent.name, skill.mode)
            _check_files(candidate, missing_ok=True)
            if record_id in path.read_text(encoding="utf-8"):
                raise HostsError(f"{record_id} remains at {path}. Rebind the renamed plugin or restore the skill first.")
    return True


def renamed_plugin(skill: Binding) -> Binding | None:
    """Only an explicit same-project rebind can change the recorded plugin."""
    if skill.entry.exists():
        return None
    _check_files(skill, missing_ok=True)
    if skill.mode == "plain" and skill.target.exists():
        check_write(skill, removal=True, writing=True)
    matches = list(skill.host.glob(f"plugins/*/skills/{skill.name}/SKILL.md"))
    if not matches:
        return None
    if len(matches) != 1 or not _literal(matches[0].parents[2].name):
        raise HostsError(f"Cannot identify a unique new plugin for {skill.name}")
    moved = Binding(skill.host, matches[0].parents[2].name, skill.name, skill.mode)
    check_write(moved, removal=False)
    return moved


def finish_plugin_move(old: Binding, new: Binding) -> None:
    """After the binding commit, remove only an empty or fully rebuilt copy."""
    from .compilers import BEGIN_MARKER, END_MARKER

    if old.mode != "plain" or not old.target.exists():
        return
    check_write(old, removal=True, writing=True)
    if old.entry.exists():
        raise HostsError(f"Original entry reappeared at {old.entry}")
    text = old.target.read_text(encoding="utf-8")
    if text != f"{BEGIN_MARKER}\n{END_MARKER}\n":
        check_write(new, removal=False, writing=True)
        if text != new.target.read_text(encoding="utf-8"):
            raise HostsError(f"Rebuilt {new.target} differs from the original")
    old.target.unlink()


def resolve(home: Path, name: str, *, capture: bool = False, removal: bool = False) -> Binding | None:
    try:
        return _resolve(home, name, capture=capture, removal=removal)
    except (OSError, ValueError, gitops.GitOpsError) as exc:
        raise HostsError(f"Cannot resolve skill {name!r}: {exc}") from exc


@lru_cache(maxsize=512)
def _tracked_meta(home: Path, relative: str, index_stamp: tuple[int, int]) -> bool:
    # One probe per legacy bucket per index revision, even when compiling
    # the union of every skill lesson for several targets.
    return gitops.in_index_or_head(home, relative)


def _missing_meta(home: Path, meta: Path) -> bool:
    relative = meta.relative_to(home).as_posix()
    try:
        index = (home / ".git/index").stat()
    except OSError:
        return gitops.in_index_or_head(home, relative)
    return _tracked_meta(home, relative, (index.st_ino, index.st_ctime_ns))


def _resolve(home: Path, name: str, *, capture: bool, removal: bool) -> Binding | None:
    """None leaves the original root resolver in charge. Only unclaimed names and
    empty buckets search other hosts. Never migrate an existing bucket."""
    if not _literal(name):
        raise HostsError(f"Invalid skill name {name!r}")
    bucket = names.component_path(home / "skills", name)
    meta = bucket / "meta.yaml"
    if bucket.parent.is_symlink() or bucket.is_symlink() or meta.is_symlink():
        raise HostsError(f"Linked skill bucket or binding at {bucket}")
    bound = read(meta) if meta.exists() else None
    populated = bucket.is_dir() and any(bucket.glob("*/lrn-*.md"))
    if populated and not bound:
        if _missing_meta(home, meta):
            raise HostsError(f"Missing recorded project skill binding {meta}")
        return None
    hosts = load_hosts(home)
    if bound:
        _validate(home, hosts, bound, missing_ok=removal and bound.mode == "plain" and bound.target.is_file())
        if populated or not capture:
            return bound

    projects = sorted({p for p in hosts.projects if p != hosts.skills_root})
    matches = []
    for host in projects:
        plugins = host / "plugins"
        if not plugins.is_dir():
            continue
        for plugin in sorted(plugins.iterdir()):
            entry = plugin / "skills" / name / "SKILL.md"
            if entry.is_file():
                if not _literal(plugin.name):
                    raise HostsError(f"Invalid plugin directory {plugin}")
                matches.append(Binding(host, plugin.name, name, host_mode(home, host, registration="project")))
    if not matches:
        if bound:
            raise HostsError(f"Cannot capture into project skill {bound.entry}")
        return None
    root = hosts.skills_root
    others = [p for p in root.glob(f"plugins/*/skills/{name}") if p.is_dir()] if root else []
    if others or len(matches) != 1:
        paths = sorted([str(p) for p in others] + [str(m.entry) for m in matches])
        raise HostsError(f"Skill name {name!r} is ambiguous across registered hosts: " + ", ".join(paths))
    skill, = matches
    if bound and bound != skill:
        raise HostsError(f"Skill bucket {name!r} already belongs to a different skill")
    if not bound:
        from . import skill_registry

        try:
            if skill_registry.load(home).may_edit(name):
                raise HostsError(f"{name} already belongs to an editable skill in the skills root")
        except skill_registry.SkillRegistryError as exc:
            raise HostsError(str(exc)) from exc
    _validate(home, hosts, skill)
    return skill


def ensure(home: Path, name: str, *, expected: Binding | None = None) -> Path | None:
    from .ledger_ops import LedgerOpsError, _dump_yaml

    try:
        skill = resolve(home, name, capture=True)
    except (HostsError, OSError, gitops.GitOpsError) as exc:
        raise LedgerOpsError(str(exc)) from exc
    if expected is not None and skill != expected:
        raise LedgerOpsError(f"Project skill {name} changed during capture")
    if skill is None:
        return None
    meta = home / "skills" / name / "meta.yaml"
    if not meta.exists():
        meta.parent.mkdir(parents=True, exist_ok=True)
        _dump_yaml(skill.data(), meta)
    return meta


def instructed(skill: Binding) -> bool:
    from .compilers import surface_names_target

    text = skill.entry.read_text(encoding="utf-8")
    text = re.sub(r"<!-- self-learn[^>]*:begin.*?<!-- self-learn[^>]*:end[^>]*-->", "", text, flags=re.S)
    text = re.sub(r"<!--.*?(?:-->|\Z)", "", text, flags=re.S)
    fence = ""
    for line in text.splitlines():
        if fence:
            if line.strip().startswith(fence):
                fence = ""
        elif match := re.match(r"^\s*(`{3,}|~{3,})", line):
            fence = match[1]
        elif line == READ:
            return surface_names_target(skill.entry, skill.target)
    return False


def _has_private_marker(repo: Path, rel: str, *, has_head: bool) -> bool:
    """An unrelated file may share the name. Check each publishable copy."""
    from .compilers import BEGIN_MARKER

    target = repo / rel
    if not target.is_file() or target.resolve() != target:
        raise HostsError("Cannot safely read the private file candidate")
    marker = BEGIN_MARKER.encode()
    with target.open("rb") as stream:
        if any(marker in line for line in stream):
            return True
    # Editing the worktree does not remove a lesson staged or committed earlier.
    for source in (["--cached", "HEAD"] if has_head else ["--cached"]):
        match = gitops._git(repo, "--literal-pathspecs", "grep", "-q", "-F", "-e",
                            BEGIN_MARKER, source, "--", rel)
        if match.returncode == 0:
            return True
        if match.returncode != 1:
            raise HostsError(f"Cannot check the lesson marker in Git ({source})")
    return False


def check_private_files(hosts: Hosts) -> list[str]:
    """Ask Git about private files even after a move broke their binding."""
    problems = []
    seen = set()
    for host in [*hosts.projects, hosts.skills_root]:
        if host is None:
            continue
        repo = gitops.work_tree_of(host / LOCAL)
        if repo is None:
            continue
        if repo in seen:
            continue
        seen.add(repo)
        # Skip ignored trees but keep exposed copies after a folder move.
        # Include HEAD even if the file has since left the index.
        head = gitops._git(repo, "rev-parse", "-q", "--verify", "HEAD")
        if head.returncode not in (0, 1):
            raise gitops.GitOpsError(f"Cannot check HEAD in {repo}")
        tree = ["--with-tree=HEAD"] if head.returncode == 0 else []
        # This fixed Git pattern must stay outside the Windows wrapper's
        # literal filename list (everything after --). Never put user paths here.
        separator = () if os.name == "nt" else ("--",)
        paths = gitops._git_ok(repo, "ls-files", "--cached", "--others", "--exclude-standard",
                               *tree, "-z", *separator, f":(glob)**/{LOCAL}").stdout
        for rel in sorted(set(paths.split("\0")) - {""}):
            target = repo / rel
            try:
                if _has_private_marker(repo, rel, has_head=bool(tree)):
                    _check_private_git(repo, target, writing=True)
            except (HostsError, OSError, ValueError, gitops.GitOpsError) as exc:
                problems.append(f"{target}: {exc}")
    return problems


def _check_private_git(repo: Path, target: Path, *, writing: bool) -> None:
    if gitops.in_index_or_head(repo, target.relative_to(repo).as_posix()):
        raise HostsError(f"{target} is tracked by git. Check for exposed private lessons.")
    if writing and not gitops.check_ignore(repo, target):
        raise HostsError(f"Git does not ignore {target}")


def check_write(skill: Binding, *, removal: bool, writing: bool = False) -> None:
    """Run at preflight and again inside the host lock, after exclusion."""
    from .compilers import BEGIN_MARKER, END_MARKER

    _check_files(skill, missing_ok=removal and skill.mode == "plain" and skill.target.is_file())
    if skill.mode != "plain":
        return
    target = skill.target
    if not removal and not instructed(skill):
        raise HostsError(f"Add this line to {skill.entry} before routing lessons: {READ}")
    if target.is_file():
        text = target.read_text(encoding="utf-8")
        if (not text.startswith(BEGIN_MARKER + "\n") or not text.endswith(END_MARKER + "\n")
                or text.count(BEGIN_MARKER) != 1 or text.count(END_MARKER) != 1):
            raise HostsError(f"{target} must contain only the managed lesson block")
    repo = gitops.work_tree_of(target)
    if repo is None:
        if gitops._git_marker_above(target.parent) is not None:
            raise HostsError(f"Cannot check git tracking for {target}")
        return
    _check_private_git(repo, target, writing=writing)


def guidance(home: Path) -> str:
    """Only the installed self-learn skill's live ledger lines, never host prose."""
    from .compilers import compile_managed_text
    from .records import Record, RecordError
    from .selfcheck import claude_runtime_dir

    bucket = home / "skills/self-learn"
    if not (bucket / "meta.yaml").is_file():
        return ""
    try:
        skill = resolve(home, "self-learn")
        installed = claude_runtime_dir() / "skills/self-learn/SKILL.md"
        if skill is None or installed.resolve() != skill.entry:
            return "\nSelf-learn skill guidance unavailable. Check the installed skill link.\n"
        records = []
        for path in (bucket / "resolved").glob("lrn-*.md"):
            record = Record.from_path(path)
            if (record.status == "routed" and record.scope == "skill:self-learn"
                    and (record.routing or {}).get("destination") == "skill-md"):
                records.append(record)
        section = compile_managed_text("", records)
        if section.entry_count:
            return "\nUser guidance for routing, subject to the rules above\n" + section.text
    except (HostsError, RecordError, OSError, ValueError):
        return "\nSelf-learn skill guidance unavailable. Check the skill registration and ledger.\n"
    return ""
