"""Daily removal of empty S-89 marker pairs. The current checkout is the
only source of candidates. Nothing here creates or clears a ledger entry."""

from __future__ import annotations

import re
from contextlib import nullcontext
from pathlib import Path

from . import compiled, gitops, hosts, verbs
from .compilers import BEGIN_MARKER, END_MARKER
from .primitives import fsops
from .skill_scaffold import SKILL_NAME_RE


_PAIR = re.compile(
    rb"^" + re.escape(BEGIN_MARKER.encode()) + rb"\r?\n"
    rb"((?:[ \t]*\r?\n)*)" + re.escape(END_MARKER.encode()) + rb"(?:\r?\n|\Z)",
    re.MULTILINE,
)


def _without_pair(data: bytes) -> bytes:
    """Remove exactly two whole lines. Keep even interior blanks byte for byte."""
    data.decode("utf-8")
    if data.count(b"self-learn:begin") != 1 or data.count(b"self-learn:end") != 1:
        raise ValueError("expected exactly one marker pair")
    match = _PAIR.search(data)
    if match is None:
        raise ValueError("changed marker lines or nonblank text between them")
    return data[:match.start()] + match[1] + data[match.end():]


def _files(host: Path, registration: str):
    yield host / "CLAUDE.md"
    if registration == "project":
        yield host / "CLAUDE.local.md"
        for path in (host / ".claude/rules").glob("*.md"):
            if SKILL_NAME_RE.fullmatch(path.stem):
                yield path
    else:
        for folder in host.glob("plugins/*/skills/*"):
            if folder.is_dir():
                yield folder / "SKILL.md"


def _require_receipt(home: Path, host: Path, real: Path) -> None:
    # Evidence of a past placement, not a prediction of today's bytes.
    try:
        record = compiled.load_record(home, hosts.host_slug(home, host))
    except compiled.CompiledRecordError as exc:
        raise ValueError(f"cannot read the compile receipt ({exc})") from exc
    entry = compiled.entry_for(record, compiled.region_key(host, real), region="managed")
    if (record.get("host") != str(host) or not entry or entry.get("region") != "managed"
            or not re.fullmatch("[0-9a-f]{64}", str(entry.get("sha256")))):
        raise ValueError("no valid managed compile receipt for this file")


# Windows can also die while staging the replacement via atomic_write.
_TEMP_SUFFIX = r"\.[0-9]+\.[0-9a-f]{8}\.tmp"
_COPY = re.compile(r"\.self-learn-empty-markers" + _TEMP_SUFFIX +
                   r"|\.\.self-learn-empty-markers" + _TEMP_SUFFIX * 2)


def _report_copies(folder: Path, messages: list[str]) -> None:
    for path in folder.glob(".*self-learn-empty-markers.*.tmp"):
        if _COPY.fullmatch(path.name):
            messages.append(f"check marker cleanup copy {path}, it may contain a competing save")


def _check_file(home: Path, host: Path, registration: str, target: Path, *,
                roots: set[Path], mixed: bool, remove: bool) -> str | None:
    real = target.resolve()
    if not real.is_file():
        return None
    before = fsops.FileVersion.read(real)
    markers = b"self-learn:begin" in before.data or b"self-learn:end" in before.data
    owner = next((parent for parent in real.parents if parent in roots), None)
    if owner != host:
        if not markers:
            return None
        if owner is None:
            raise ValueError("link leads outside the registered host")
        raise ValueError(f"the real file belongs to another registered host at {owner}")
    snapshot = verbs._snapshot_tracked_removals([real])
    if not snapshot:
        return None
    repo = gitops.work_tree_of(real)
    if repo is None or not host.is_relative_to(repo):
        raise ValueError("file belongs to another git work tree")
    if not markers:
        # Even if the job died immediately after the swap, git still
        # shows the change. No notice cache or previous run is needed.
        if not remove:
            head = gitops._git(repo, "show", "HEAD:" + real.relative_to(repo).as_posix(), binary=True)
            if head.returncode == 0 and BEGIN_MARKER.encode() in head.stdout:
                return f"marker lines removed from {target}, change uncommitted"
        return None
    if verbs._target_matched_records(home, real, verbs._MANAGED_DESTINATIONS, user_claude_md=None):
        return None  # live placements belong to ordinary drift and repair
    other = "skills-root" if registration == "project" else "project"
    if mixed and any(real == path.resolve() for path in _files(host, other)):
        raise ValueError("the project and skills root use different modes for this file")
    verbs._gate_host(home, host, registration)
    if fsops.is_link(hosts.host_marker_path(host)):
        raise ValueError("the host marker is a link")
    after = _without_pair(before.data)
    _require_receipt(home, host, real)
    if not remove:
        return f"daily maintenance will remove the empty marker lines in {target}"
    if target.resolve() != real:
        raise ValueError("the link changed during the check")
    if not verbs._only_lines_removed(snapshot[real][0], after):
        raise ValueError("the edit would change other lines")
    fsops.atomic_write(real, after, expected=before)
    # A racing editor's later save must never be rolled back to our snapshot.
    try:
        verbs._settle_tracked_removals(snapshot, [], restore={})
        changed_again = real.read_bytes() != after
    except verbs.NeedsPerson:
        # S-89's standard message assumes a rollback. Here restore is empty.
        changed_again = True
    if changed_again:
        return f"{target} changed again after the marker write. Self-learn kept the later change"
    return f"removed empty marker lines from {target}, change unstaged and uncommitted"


def check(home: Path, *, remove: bool = False) -> list[str]:
    """One pass. For maintenance, acquire ledger then host lock before
    inspecting the file or looking for live lessons. Self-check is read-only."""
    messages: list[str] = []
    try:
        with gitops.commit_lock(home) if remove else nullcontext():
            _walk(home, messages, remove=remove)
    except (OSError, RuntimeError, hosts.HostsError, gitops.GitOpsError) as exc:
        messages.append(f"could not check marker lines in registered hosts ({exc})")
    return messages


def _walk(home: Path, messages: list[str], *, remove: bool) -> None:
    registry = hosts.load_hosts(home)
    registrations = [(p, "project") for p in registry.projects]
    if registry.skills_root is not None:
        registrations.append((registry.skills_root, "skills-root"))
    roots = {path.resolve() for path, _ in registrations}
    seen: set[Path] = set()
    scanned: set[Path] = set()
    for host, kind in registrations:
        if hosts.host_mode(home, host, registration=kind) != "plain":
            continue
        mixed = (host in registry.projects and host == registry.skills_root and
                 hosts.host_mode(home, host, registration="project") !=
                 hosts.host_mode(home, host, registration="skills-root"))
        try:
            with gitops.host_lock(host, "plain") if remove else nullcontext():
                folders = {host}
                if kind == "project":
                    folders.add((host / ".claude/rules").resolve())
                for target in _files(host, kind):
                    if target in seen:
                        continue
                    seen.add(target)
                    try:
                        folders.add(target.resolve().parent)
                        message = _check_file(home, host, kind, target, roots=roots, mixed=mixed, remove=remove)
                    except (OSError, ValueError, RuntimeError, hosts.HostsError, gitops.GitOpsError,
                            verbs.VerbError) as exc:
                        message = f"left {target} alone because {exc}"
                    if message:
                        messages.append(message)
                for folder in folders - scanned:
                    if folder.is_relative_to(host):
                        _report_copies(folder, messages)
                        scanned.add(folder)
        except (OSError, RuntimeError, gitops.GitOpsError) as exc:
            messages.append(f"left marker lines in {host} alone because {exc}")
