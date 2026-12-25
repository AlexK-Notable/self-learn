"""Machine-local hook placement journal beside the ledger commit lock.

One entry per (lesson, registered host, relative script). Write the whole
batch before changing any record. Completion and failure updates compare
the exact entry, including its nonce, so a late confirmation cannot
remove another run's work. Never infer permission from repository history.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from . import gitops
from .primitives import fsops

Key = tuple[str, str, str]
Entry = dict[str, Any]
Entries = dict[Key, Entry]


def path_for(home: Path | str) -> Path:
    """Local to the checkout, outside the tracked ledger and XDG cache."""
    root = Path(home) / ".git"
    if root.is_file():  # linked worktrees share a lock but have distinct records
        root = Path(gitops._git_ok(Path(home), "rev-parse", "--absolute-git-dir").stdout.strip())
    return root / "self-learn-hook-placements.json"


def read(home: Path | str) -> Entries:
    """Never treat a damaged journal as an empty one. Legacy entries
    have no host identity and convey no permission to replace a file."""
    path = path_for(home)
    try:
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            from .serve import cache_dir_readonly

            path = cache_dir_readonly(Path(home)) / "hooks" / "pending-placements.json"
            try:
                legacy = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return {}
            return {(rid, "", entry.get("script_path", "")): entry
                    for rid, entry in legacy.items()}
        rows = json.loads(raw)
        if not isinstance(rows, list):
            raise ValueError("expected a list")
        entries: Entries = {}
        for rid, host, rel, entry in rows:
            key = rid, host, rel
            if (key in entries or not all(isinstance(v, str) for v in key)
                    or not isinstance(entry, dict)):
                raise ValueError("invalid placement entry")
            if host and not (
                isinstance(entry.get("attempt"), str)
                and all(isinstance(entry.get(name), str) and len(entry[name]) == 64
                        for name in ("target", "source"))
                and (entry.get("missing") is True and entry.get("placed_sha256") is None
                     or entry.get("missing") is False and isinstance(entry.get("placed_sha256"), str))
            ):
                raise ValueError("incomplete placement entry")
            entries[key] = entry
        return entries
    except (ValueError, TypeError, AttributeError, OSError) as exc:
        raise OSError(
            f"cannot read hook placements at {path}. Inspect and repair this file. "
            f"Until then, self-learn recompile can only restore missing scripts ({exc})"
        ) from exc


def problems(home: Path) -> list[str]:
    """Read-only diagnostics for doctor, including attempts needing attention."""
    try:
        entries = read(home)
    except (OSError, gitops.GitOpsError) as exc:
        return [str(exc)]
    issues = []
    for (rid, _, _), entry in entries.items():
        detail = str(entry.get("why") or "hook placement unconfirmed")
        if "--repair-hook" not in detail:
            detail += f". Inspect the file before running self-learn recompile --repair-hook {rid}"
        issues.append(f"{rid}: {detail}")
    return issues


def _store(home: Path, data: Entries) -> None:
    # Even an empty list is significant. Do not reimport the old cache.
    rows = [[*key, entry] for key, entry in sorted(data.items())]
    fsops.atomic_write(path_for(home), json.dumps(rows, sort_keys=True) + "\n",
                       fsync=True, preserve_mode=False, mode=0o600)


def _locked_update(home: Path, change: Callable[[Entries], None],
                   earlier_commits: list[str] | None) -> None:
    from . import intents

    with intents.ledger_write(home, earlier_commits=earlier_commits) as recovered:
        intents.announce_recovered(recovered)
        data = read(home)
        change(data)
        _store(home, data)


def prepare(home: Path, before: Entries, planned: Entries) -> None:
    """Called inside the refresh commit lock, before the first record write."""
    if planned:
        if read(home) != before:
            raise OSError("hook placements changed during planning")
        _store(home, {**before, **planned})


def record(home: Path, key: Key, expected: Entry, *, why: str, refused: bool,
           earlier_commits: list[str] | None = None) -> None:
    """Update only the diagnostic and refusal state of this exact attempt."""
    def change(data: Entries) -> None:
        if data.get(key) == expected:
            data[key] = dict(expected, why=why, refused=refused)

    _locked_update(home, change, earlier_commits)


def drop(home: Path, completed: Entries, *, earlier_commits: list[str] | None = None) -> None:
    """Compare and remove only the entries this caller verified."""
    if not completed:
        return

    def change(data: Entries) -> None:
        for key, expected in completed.items():
            if data.get(key) == expected:
                data.pop(key)

    _locked_update(home, change, earlier_commits)
