"""The pane permission surface (09 §4.3 / 09 §11 Y-2; 10 §1's pane-engine
construction row): builds the ``can_use_tool`` callback the sdk engine
hands to ``ClaudeAgentOptions``.

**Deny-by-default.** Every branch below either explicitly ALLOWs or falls
through to a DENY with a reason string; there is no code path that grants
access by omission.

**Reads** (``Read``/``Grep``/``Glob``) are allowed under exactly three
roots, each resolved and realpath-canonicalized once at callback-build
time (09 §11 Y-2):

1. the resolved ``SELF_LEARN_HOME`` tree (the ledger),
2. each registered host's **canon surfaces only** — enumerated by the
   CLI-owned ``self_learn.hosts.canon_read_roots()`` helper, imported
   through a thin indirection (:func:`default_canon_read_roots`) so
   tests can inject a fake. If the import ever fails the charter
   **fails closed** (raises :class:`CanonReadRootsUnavailable`), never
   widening scope to compensate,
3. the plugin ``references/`` dir, resolved relative to the ui
   package's own installed location (:func:`self_learn_ui.doctrine.
   plugin_references_dir`) — never via ``SELF_LEARN_HOME``.

Reads inside ``cwd`` (the bucket root) never reach this callback at all —
probe 2's empirical finding, carried in 09 §4.3: the SDK auto-approves
them before the callback runs. Every read that DOES reach this callback
is therefore, by construction, a read the caller wants OUTSIDE the item's
own bucket subtree.

**Writes** are exact-file, id-siblings-only (09 §4.3, P3-7): ``Edit``
(never ``Write`` — the resurrection vector) on the item's own
``pending/lrn-<id>.md``, and ``Write``/``Edit`` on its own
``proposals/lrn-<id>.yaml`` / ``proposals/lrn-<id>.diff``. No wildcards
beyond the id's own siblings; a proposal for a DIFFERENT id in the same
bucket is denied exactly like a file in a different bucket.

Every path — read or write — is canonicalized via ``Path.resolve()``
(which resolves symlinks) BEFORE matching, closing the symlink-escape
vector: a symlink planted at an allowed-looking path but pointing outside
every permitted root resolves to its real target and is judged on that.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    CanUseTool,
    PermissionResultAllow,
    PermissionResultDeny,
    ToolPermissionContext,
)

from self_learn.sdksession.toolpaths import TARGET_PATH_KEYS as _PATH_KEYS
from self_learn.sdksession.toolpaths import ambiguous_path
from self_learn.sdksession.toolpaths import extract_target_path as _extract_target_path

from ..doctrine import plugin_references_dir

__all__ = [
    "CanonReadRootsUnavailable",
    "CharterPaths",
    "build_can_use_tool",
    "default_canon_read_roots",
]

#: Tools whose permission decision is a READ-scope decision (09 §4.3).
_READ_TOOLS = frozenset({"Read", "Grep", "Glob"})

#: `AGR1`/`toolpaths.TARGET_PATH_KEYS` — tool_input keys that may carry
#: the target path, checked in this order (Read/NotebookRead use
#: file_path; Grep/Glob use path when the caller names one explicitly --
#: and only an explicitly-named path ever reaches this callback at all,
#: since a cwd-relative/absent path auto-approves before the callback
#: runs -- probe 2). Now an import from the shared library (`AGR1`'s
#: skeleton-identical pair, ported verbatim into `sdksession.toolpaths`)
#: -- the value and the extraction logic are unchanged; only their home
#: moved.


class CanonReadRootsUnavailable(RuntimeError):
    """``self_learn.hosts.canon_read_roots()`` could not be imported.

    Raised instead of falling back to a wider (or empty-but-silent) read
    scope — 09 §11 Y-2's fail-closed rule. This is the EXPECTED state on
    this branch (``g3-u5``) until ``g3-u0`` lands ``canon_read_roots()``
    in ``self_learn.hosts``; it resolves automatically once the branches
    merge, with no code change required here.
    """


def default_canon_read_roots(self_learn_home: Path) -> list[Path]:
    """Thin indirection over ``self_learn.hosts.canon_read_roots()`` (09
    §11 Y-2 root 2) — imported lazily, at call time. Supply the ledger
    home so the helper can check project skill bindings alongside the
    registrations from hosts.yaml.
    """
    try:
        from self_learn.hosts import (  # type: ignore[attr-defined]
            canon_read_roots,
            load_hosts,
        )
    except ImportError as exc:
        raise CanonReadRootsUnavailable(
            "self_learn.hosts.canon_read_roots() could not be imported — "
            "the pane charter fails CLOSED rather than widen its read "
            "scope to compensate."
        ) from exc
    hosts = load_hosts(self_learn_home)
    return [Path(root).resolve() for root in canon_read_roots(hosts, home=self_learn_home)]


@dataclass(frozen=True)
class CharterPaths:
    """The three canonicalized read roots plus the item's own write
    targets — computed once per session start (09 §11 Y-2: "each
    resolved and realpath-canonicalized at session start")."""

    read_roots: tuple[Path, ...]
    record_path: Path
    proposal_yaml_path: Path
    proposal_diff_path: Path


def _resolve_charter_paths(
    *,
    self_learn_home: Path,
    bucket_root: Path,
    record_id: str,
    canon_read_roots_fn: Callable[[], Iterable[Path | str]],
    plugin_references_dir_fn: Callable[[], Path],
) -> CharterPaths:
    home_root = Path(self_learn_home).resolve()
    canon_roots = tuple(Path(root).resolve() for root in canon_read_roots_fn())
    refs_root = plugin_references_dir_fn().resolve()
    bucket = Path(bucket_root).resolve()

    # Deliberately NOT ``.resolve()``d past the (trusted) bucket root: the
    # write-target paths below are the CANONICAL reference point a
    # request is judged against, and resolving them would follow any
    # symlink an attacker planted AT that exact filename, silently
    # rebasing the "expected" path onto wherever the symlink points —
    # defeating the check for the one case it exists to catch. Only the
    # REQUESTED path (the model-supplied, untrusted ``tool_input``) gets
    # the full symlink-following ``.resolve()``, in the callback below.
    read_roots = (home_root, *canon_roots, refs_root)
    # ``record_id`` is the CANONICAL, already-``lrn-``-prefixed id — it is
    # what ``list --json`` emits, what ``/record/<id>`` carries, and what
    # the resolution verbs receive (routes.py). The on-disk files are
    # ``<record_id>.md`` / ``.yaml`` / ``.diff`` — do NOT prepend another
    # ``lrn-`` (T-B live trial 2026-07-17: the old ``f"lrn-{record_id}"``
    # built ``lrn-lrn-<hex>`` and denied the agent every edit of its own
    # record/proposal — its whole job — because unit tests passed bare
    # ids and never exercised the canonical form).
    stem = record_id if record_id.startswith("lrn-") else f"lrn-{record_id}"
    return CharterPaths(
        read_roots=read_roots,
        record_path=bucket / "pending" / f"{stem}.md",
        proposal_yaml_path=bucket / "proposals" / f"{stem}.yaml",
        proposal_diff_path=bucket / "proposals" / f"{stem}.diff",
    )


def _under_any(target: Path, roots: Iterable[Path]) -> bool:
    for root in roots:
        if target == root or target.is_relative_to(root):
            return True
    return False


def build_can_use_tool(
    *,
    self_learn_home: Path,
    bucket_root: Path,
    record_id: str,
    canon_read_roots_fn: Callable[[], Iterable[Path | str]] | None = None,
    plugin_references_dir_fn: Callable[[], Path] = plugin_references_dir,
    extra_allowed_tools: tuple[str, ...] = (),
    zero_write: bool = False,
) -> CanUseTool:
    """Build the ``can_use_tool`` callback for one pane session.

    Resolves the three read roots and the item's own write-target paths
    ONCE (at build time — "session start" per Y-2), then returns a closure
    that judges every subsequent tool call against that frozen
    :class:`CharterPaths`. Raises :class:`CanonReadRootsUnavailable`
    immediately (before returning a callback) if the canon-surface helper
    can't be resolved — a session that can't establish its read scope
    must never start with a silently narrower (or wider) one.

    ``extra_allowed_tools`` (09 §4.3 as amended for Y-13): fully-qualified
    tool names allowed EXACTLY — in practice only the in-process
    ``propose_verb`` tool (its handler runs in server code and does its
    own validation; the allow here is name-match only, never path logic).
    ``zero_write=True`` is the BUCKET session variant (09 §4.5): every
    ``Edit``/``Write`` denies with a reason naming the record pane as the
    venue — a bucket session binds no single item, so there are no
    "item's own files".
    """
    if canon_read_roots_fn is None:
        home = self_learn_home
        canon_read_roots_fn = lambda: default_canon_read_roots(home)  # noqa: E731

    paths = _resolve_charter_paths(
        self_learn_home=self_learn_home,
        bucket_root=bucket_root,
        record_id=record_id,
        canon_read_roots_fn=canon_read_roots_fn,
        plugin_references_dir_fn=plugin_references_dir_fn,
    )
    from self_learn.primitives import names

    private = tuple(Path(p).resolve() for p in names.private_cache_paths(self_learn_home))
    allowed_exact = frozenset(extra_allowed_tools)

    async def can_use_tool(
        tool_name: str,
        tool_input: dict[str, Any],
        context: ToolPermissionContext,
    ) -> PermissionResultAllow | PermissionResultDeny:
        if tool_name in _READ_TOOLS or tool_name in ("Write", "Edit", "NotebookRead", "NotebookEdit"):
            # Grep's search expression is text. Only its file filter carries a path.
            pattern_key = {"Glob": "pattern", "Grep": "glob"}.get(tool_name)
            if ambiguous_path(tool_input, pattern_key):
                return PermissionResultDeny(
                    message=f"Give {tool_name} a plain absolute path without surrounding whitespace, ~ or variables."
                )
            # The UI process and the chat can start in different directories.
            for key in _PATH_KEYS:
                value = tool_input.get(key)
                if isinstance(value, str) and value and not Path(value).is_absolute():
                    return PermissionResultDeny(message=f"Give {tool_name} an absolute path.")
            if tool_name == "Grep" and isinstance(pattern := tool_input.get("glob"), str):
                if not Path(pattern).is_absolute() and ".." in Path(pattern).parts:
                    return PermissionResultDeny(message="Use a file filter inside the absolute search path.")
        if tool_name in allowed_exact:
            return PermissionResultAllow()
        if zero_write and tool_name in ("Write", "Edit", "NotebookEdit"):
            return PermissionResultDeny(
                message=(
                    "self-learn pane charter: this bucket-level chat cannot "
                    "edit files — record edits belong to the record's own "
                    "pane (open the record and press i). You can still read, "
                    "and you can propose resolutions with propose_verb."
                )
            )
        if tool_name in _READ_TOOLS:
            raw_target = _extract_target_path(tool_input)
            if raw_target is None:
                return PermissionResultDeny(
                    message=(
                        "self-learn pane charter: could not determine a target "
                        f"path for this {tool_name} call — denied by default"
                    )
                )
            target = Path(raw_target).resolve()
            if tool_name == "Glob" and isinstance(pattern := tool_input.get("pattern"), str):
                # A pattern may supply a second path independently of the search root.
                if Path(pattern).is_absolute() or ".." in Path(pattern).parts:
                    return PermissionResultDeny(message="Use a relative pattern inside the search folder.")
            if _under_any(target, private) or (tool_name == "Grep" and any(target in p.parents for p in private)):
                return PermissionResultDeny(message="This chat cannot read private model records.")
            if _under_any(target, paths.read_roots):
                return PermissionResultAllow()
            return PermissionResultDeny(
                message=(
                    "self-learn pane charter: reads are limited to the ledger "
                    "tree, registered hosts' canon surfaces, and the plugin "
                    f"references dir — {target} is outside all three. Ask "
                    "the human if you need this file."
                )
            )

        if tool_name == "Edit" and Path(
            tool_input.get("file_path", "")
        ).resolve() == paths.record_path:
            return PermissionResultAllow()

        if tool_name in ("Write", "Edit"):
            candidate = Path(tool_input.get("file_path", "")).resolve()
            if candidate in (paths.proposal_yaml_path, paths.proposal_diff_path):
                return PermissionResultAllow()

        return PermissionResultDeny(
            message=(
                f"self-learn pane charter: {tool_name} is outside the pane's "
                "permitted surface — it may only edit this record's own "
                "pending record and proposal files. Denied by default."
            )
        )

    return can_use_tool
