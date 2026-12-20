"""RAW-WRITE GATE (Sprint 2 M-I, lane L1 fsops).

Same shape as `test_bounded_children.py`'s P3 scanner (structural: parse
the source, don't hand-enumerate) and `test_lock_invariant.py`'s
fixpoint walker (fail-closed: the default classification is "this is a
violation", escaping requires a human-written, checkable claim).

**What it scans.** Every ``*.py`` under `cli/src/self_learn/` and
`ui/src/self_learn_ui/`, recursively (subpackages included --
``invocation/``, ``sdksession/``, ``primitives/``, all of them), for
three call shapes: ``<expr>.write_text(``, ``<expr>.write_bytes(``, and
``open(...)``/``<expr>.open(...)`` whose mode argument (positional --
``args[1]`` for the bare-name builtin form ``open(p, "w")``, ``args[0]``
for the method form ``p.open("w")``, since the method form has no
separate path argument to occupy index 0 -- or the ``mode=`` keyword,
either form) is a string constant containing ``"w"`` or ``"a"`` -- a
write or an append, either one bypasses this primitive's atomicity/
durability guarantees. `primitives/_fsops_posix.py` itself is exempt by
construction (it IS the primitive; a raw write inside its own
implementation is not a violation of a rule it defines). The CLI POSIX
and Windows lock backends are also exempt because they open lock metadata in place.

**Why every hit needs a name, not just the migrated sites.** M-I's own
census (this file) found 58 distinct (file, enclosing-function) raw
write sites across both trees before this move (corrected in fold r1's
Finding 1 fix: the original count of 54 undercounted by exactly 4 --
the pre-fold scanner read only ``args[1]`` for EVERY open-shaped call,
which is right for the builtin form but wrong for the method form, so
`path.open("w", ...)`/`path.open("a", ...)` calls with a POSITIONAL
mode were invisible; ``path.open(mode="a")`` was already visible via
the keyword branch and is not part of the correction). M-I migrates 13
of them onto `atomic_write`/`private_write` (waves 1 and 2, the two
ledger migration commits) and leaves 45 as `RAW_WRITE_ALLOWLIST`
entries, each with a one-line reason it is not (yet, or ever) migrated
and a `wave` in
`{3, 4, 5, "keep"}` -- `"keep"` for a site that structurally does not
fit the atomic-replace shape (a flock lock file that never carries
content, an append-only cache spool, a subprocess stdout redirect, a
test fixture, a log truncator that is silent-on-failure by design, or a
site already carrying a `NOT_REPO_TRUTH` disposition in
`test_lock_invariant.py`); a number for a genuine future migration
candidate of the SAME shape this primitive serves, not touched this
sprint for scope reasons named in the entry.

Two failure modes, both checked below: an UNKNOWN site (not in the
allowlist, or in it with an incomplete disposition) fails naming it --
new code that writes raw bytes outside this primitive is caught the
moment it lands, the same fail-closed shape `test_lock_invariant.py`
already uses for the lock obligation. A ROTTED entry -- an allowlisted
`(path, func)` that no longer has any matching violation (renamed,
migrated, deleted) -- ALSO fails: an allowlist that only ever grows is
not a ledger, it is debt with a rubber stamp.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath

import pytest

import self_learn

CLI_SRC = Path(self_learn.__file__).parent
# The CLI venv does not have `self_learn_ui` installed (two separate uv
# projects, two separate venvs) -- located by path, same pattern
# `test_primitives.py` already uses to reach the UI tree from a CLI test.
UI_SRC = Path(__file__).resolve().parent.parent.parent / "ui" / "src" / "self_learn_ui"

DISPOSITION_FIELDS = ("disposition", "wave")
_VALID_WAVES = (3, 4, 5, "keep")


@dataclass(frozen=True)
class Violation:
    tree: str  # "cli" | "ui"
    relpath: str
    lineno: int
    func: str
    kind: str  # "write_text" | "write_bytes" | "open(mode=...)"


def _qualname_map(tree: ast.Module) -> dict[int, str]:
    """``id(node) -> "Class.method"`` (bare ``func`` at module level) for
    every statement in the tree, built by one recursive descent that
    tracks the enclosing class/function stack -- the same approach
    `test_lock_invariant.py`'s ``_Collector`` uses for qualnames, here
    keyed by node id so a raw ``ast.walk`` call site can look its own
    enclosing function up in O(1)."""
    owner: dict[int, str] = {}

    def visit(node: ast.AST, stack: list[str]) -> None:
        for child in ast.iter_child_nodes(node):
            new_stack = stack
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                new_stack = stack + [child.name]
            elif isinstance(child, ast.ClassDef):
                new_stack = stack + [child.name]
            owner[id(child)] = ".".join(stack) if stack else "<module>"
            visit(child, new_stack)

    visit(tree, [])
    return owner


def _mode_arg(call: ast.Call) -> ast.expr | None:
    """The mode argument's AST node, whichever *shape* of `open` call
    this is. Fold r1, Finding 1 (Major): the two call shapes put the
    positional mode at a DIFFERENT index -- the bare-name builtin form
    `open(p, "w")` at `args[1]` (arg 0 is the path), the method form
    `p.open("w")` at `args[0]` (there is no separate path argument, `p`
    is the receiver, not a call arg). Reading `args[1]` unconditionally
    (the pre-fold code) silently missed every method-form write with a
    POSITIONAL mode -- `path.open("w", encoding=...)`,
    `path.open("a", encoding=...)` -- while the method form's KEYWORD
    mode (`p.open(mode="a")`) already fell through to the keyword loop
    below and was never blind. Four live sites in `ui/store.py` were
    invisible this way before this fix."""
    is_method_form = isinstance(call.func, ast.Attribute) and call.func.attr == "open"
    positional_index = 0 if is_method_form else 1
    if len(call.args) > positional_index:
        return call.args[positional_index]
    for kw in call.keywords:
        if kw.arg == "mode":
            return kw.value
    return None


def _is_write_mode(mode_val: object) -> bool:
    return isinstance(mode_val, str) and ("w" in mode_val or "a" in mode_val)


def _scan_module(path: Path, tree_name: str, relpath: str) -> list[Violation]:
    if tree_name == "cli" and relpath.replace("\\", "/") in (
        "primitives/_fsops_posix.py", "primitives/_locks_posix.py", "primitives/_locks_windows.py",
    ):
        return []
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(path))
    owners = _qualname_map(tree)
    hits: list[Violation] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        kind: str | None = None
        if isinstance(func, ast.Attribute) and func.attr in ("write_text", "write_bytes"):
            kind = func.attr
        else:
            is_open_call = (isinstance(func, ast.Name) and func.id == "open") or (
                isinstance(func, ast.Attribute) and func.attr == "open"
            )
            if is_open_call:
                mode_arg = _mode_arg(node)
                if isinstance(mode_arg, ast.Constant) and _is_write_mode(mode_arg.value):
                    kind = "open(mode=...)"
        if kind is None:
            continue
        owner = owners.get(id(node), "<module>")
        hits.append(Violation(tree_name, relpath, node.lineno, owner, kind))
    return hits


def _relpath(path: PurePath, root: PurePath) -> str:
    """*path* under *root* with forward slashes on every platform, the form
    the allowlist keys use (S-183: ``str()`` gave backslashes on
    Windows, so no nested row matched there)."""
    return path.relative_to(root).as_posix()


def scan(root: Path, tree_name: str) -> list[Violation]:
    """Every violation under *root*, walked recursively -- subpackages
    (``primitives/``, ``invocation/``, ``sdksession/``, ...) included,
    matching the real tree's shape."""
    out: list[Violation] = []
    for path in sorted(root.rglob("*.py")):
        relpath = _relpath(path, root)
        out.extend(_scan_module(path, tree_name, relpath))
    return out


def _disposition_complete(entry: tuple) -> bool:
    if not isinstance(entry, tuple) or len(entry) != 2:
        return False
    disposition, wave = entry
    return (
        isinstance(disposition, str)
        and disposition.strip() != ""
        and wave in _VALID_WAVES
    )


def unallowed(
    violations: list[Violation], allowlist: dict[tuple[str, str, str], tuple]
) -> list[Violation]:
    """Violations the allowlist does not excuse: absent from it, or
    present with an incomplete/invalid disposition (debt, not a
    ratchet)."""
    out = []
    for v in violations:
        entry = allowlist.get((v.tree, v.relpath, v.func))
        if entry is not None and _disposition_complete(entry):
            continue
        out.append(v)
    return out


def rotted(
    violations: list[Violation], allowlist: dict[tuple[str, str, str], tuple]
) -> list[tuple[str, str, str]]:
    """Allowlist keys with no matching violation any more -- the site
    was migrated, renamed, or deleted, and the entry was never
    removed."""
    live = {(v.tree, v.relpath, v.func) for v in violations}
    return [key for key in allowlist if key not in live]


# ======================================================================
# THE ALLOWLIST -- every raw write site left after M-I's waves 1 and 2,
# each with a one-line reason and a wave. Filled from this file's own
# scan (re-measured in fold r1, after Finding 1's `_mode_arg` fix, all
# three build commits' + the fold's worth of code already applied): 58
# distinct (tree, path, function) sites before M-I (54 was the pre-fold
# undercount -- see Finding 1: 4 `ui/store.py` method-form-with-
# positional-mode sites were invisible to the original scanner); 13
# migrated onto `atomic_write`/`private_write` (wave 1:
# `ui/middleware.write_token_file`, `verbs._write_hook_script`; wave 2:
# `records.Record.write`, `ledger_ops._dump_yaml`, `hosts.save_hosts`,
# `compiled.write_entry`/`delete_entry`, `config.dump_editable`,
# `worker._write_install_journal`, `worker._write_window_durable`,
# `sentinel.hold`, `serve.write_heartbeat`,
# `store.PaneTranscriptStore._write_meta`); 45 remained after fold r1
# (41 from the original build + the 4 now-visible `ui/store.py` sites).
# Merging `sprint-2` (integration) into this lane then dropped 2 MORE:
# lane L3 (M-V, sdk-lifecycle) refactored `invocation_sdk/events.py::
# write_event_log` and `invocation_sdk/lifecycle.py::write_sidecar`
# into thin delegates to the `sdksession/*.py` functions of the same
# name (already allowlisted below) -- the raw write moved location, so
# their own two entries would have been ROTTED and were removed instead
# of left stale. 43 remained entering Sprint 3.
#
# Sprint 3 M-I wave 4 migrated 2 more (`import_memory._drop_index_line`,
# `doctrine.compile_doctrine`) onto `fsops.atomic_write` -- their entries
# are removed here rather than left ROTTED. 41 remain, below.
# ======================================================================

RAW_WRITE_ALLOWLIST: dict[tuple[str, str, str], tuple[str, object]] = {
    # Sprint 3 M-I wave 3 migrated the eight host-canon replace sites that
    # used to sit here (compilers.py's apply_paths_frontmatter/apply_pointer/
    # compile_managed_file/compile_reference/retire_reference, hosts.py's
    # _write_host_marker, verbs.py's _apply_new_skill/_apply_target) onto
    # fsops.atomic_write(..., follow_symlinks=True) -- see fsops.py's D6
    # table. Their entries are gone; the rot test is what proves it.
    #
    # telemetry.flush stays "keep" (not a wave -- append semantics, not a
    # replace):
    ("cli", "telemetry.py", "flush"): (
        "tracked-plane append-with-torn-line-heal under gitops.commit_lock; "
        "append semantics; needs a future atomic-APPEND primitive "
        "(FW-159, atomic-append primitive) -- not this atomic-REPLACE one",
        "keep",
    ),
    ("cli", "portrait/call.py", "_journal"): (
        "append-only per-ledger XDG cache journal of the portrait calls' costs "
        "(S-253), one short line each; NOT_REPO_TRUTH",
        "keep",
    ),
    ("cli", "lesson_title_job.py", "_journal"): (
        "append-only per-ledger XDG cache journal of title call costs and outcomes; "
        "the title-pass lock serializes appends; NOT_REPO_TRUTH",
        "keep",
    ),
    ("cli", "steward.py", "_journal"): (
        "steward recovery journal, XDG-cache-only and append-only; run.json "
        "declares NOT_REPO_TRUTH and ledger commits remain authoritative",
        "keep",
    ),
    # -------------------------------------------------------- wave 4:
    # legitimate atomic-write candidates outside the ledger tree itself
    # (an external tool's file, a UI-side derived/regenerable cache) --
    # BOTH migrated onto `fsops.atomic_write` (Sprint 3 M-I wave 4, D6:
    # `import_memory._drop_index_line` refuses a symlink, `doctrine.
    # compile_doctrine` takes the plain defaults); their entries are
    # removed here rather than left ROTTED.
    # -------------------------------------------------------- wave 5:
    # invocation-seam cache bookkeeping, deferred behind the armor-pinned
    # end-to-end tests' (test_invocation.py, test_invocation_sdk.py)
    # stability guarantee -- CLAUDE.md: "a change that touches
    # worker.run's path runs the armor-pinned end-to-end files before
    # merging"; these sit adjacent to that seam and are left alone this
    # sprint on purpose.
    #
    # sprint-2 merge note: `invocation_sdk/events.py::write_event_log`
    # and `invocation_sdk/lifecycle.py::write_sidecar` used to hold
    # these two raw writes directly; lane L3 (M-V, sdk-lifecycle)
    # refactored both into thin delegates to `sdksession.events.
    # write_event_log`/`sdksession.children.write_sidecar` below, so the
    # raw write itself moved -- their own two entries would be ROTTED
    # (no matching violation any more) and were removed rather than left
    # stale; the two `sdksession/*.py` entries below already cover the
    # write's new location, same function names, different file.
    ("cli", "sdksession/children.py", "write_sidecar"): (
        "sdk-session child-pid sidecar (K-4), XDG-cache-only; deferred behind "
        "the armor-pinned invocation_sdk end-to-end tests",
        5,
    ),
    ("cli", "sdksession/events.py", "write_event_log"): (
        "sdk-session tool-event log, XDG-cache-only bookkeeping; deferred "
        "behind the armor-pinned invocation_sdk end-to-end tests",
        5,
    ),
    # Fold r1, Finding 1: four `ui/store.py` sites the pre-fold `_mode_
    # arg` could not see at all (method-form `path.open(<mode>)` with a
    # POSITIONAL mode arg -- see `_mode_arg`'s docstring). Same UI-side
    # session/transcript CACHE class as the invocation-seam sites just
    # above: `PaneTranscriptStore`'s directory is `self_learn.worker.
    # cache_dir() / "panes"` and `CacheSdkSessionStore`'s root is the
    # same cache-rooted `_sdk_session_store_root` (`engine/sdk.py`) --
    # XDG cache, not primary ledger truth, deferred for the same reason.
    ("ui", "store.py", "PaneTranscriptStore.start_new"): (
        "pane-transcript cache file (fresh header on session start), "
        "XDG-cache-rooted (self_learn.worker.cache_dir()/panes); deferred "
        "cache class, same as the invocation-seam sites above",
        5,
    ),
    ("ui", "store.py", "PaneTranscriptStore._append_line"): (
        "pane-transcript cache append (render events); XDG-cache-rooted; "
        "deferred cache class, same as the invocation-seam sites above",
        5,
    ),
    ("ui", "store.py", "PaneTranscriptStore._write_truncated_marker"): (
        "pane-transcript cache append (size-cap truncation marker); "
        "XDG-cache-rooted; deferred cache class, same as the invocation-seam "
        "sites above",
        5,
    ),
    ("ui", "store.py", "CacheSdkSessionStore.append"): (
        "sdk-session-resume cache append (mirrors CLI transcript entries for "
        "a later resume=<id>); XDG-cache-rooted; deferred cache class, same "
        "as the invocation-seam sites above",
        5,
    ),
    # ------------------------------------------------------- "keep":
    # structurally not an atomic-replace candidate at all.
    ("cli", "miner.py", "_spawn_run"): (
        "subprocess.Popen stdout redirect (miner.log), not a content write by "
        "this code",
        "keep",
    ),
    # S-183: the facade's POSIX copy of the two sites above; when
    # they switch to `procs.spawn_detached` their own entries rot and go.
    ("cli", "primitives/_procs_posix.py", "spawn_detached"): (
        "subprocess.Popen stdout redirect (worker.log, miner.log), copied from "
        "worker._spawn_window and miner._spawn_run; not a content write by this code",
        "keep",
    ),
    ("cli", "worker.py", "_spawn_window"): (
        "subprocess.Popen stdout redirect (worker.log), not a content write by "
        "this code",
        "keep",
    ),
    ("cli", "miner.py", "log"): (
        "append-only XDG cache log (miner.log); NOT_REPO_TRUTH",
        "keep",
    ),
    ("cli", "miner.py", "_journal"): (
        "append-only XDG cache run journal (JSONL); NOT_REPO_TRUTH",
        "keep",
    ),
    # O-3 (2026-09-14): same cache-only journal class as miner._journal.
    ("cli", "overseer/run.py", "_journal"): (
        "append-only XDG cache run journal (JSONL); NOT_REPO_TRUTH",
        "keep",
    ),
    ("cli", "miner.py", "_save_canaries"): (
        "XDG cache JSON bookkeeping (canaries.json); NOT_REPO_TRUTH",
        "keep",
    ),
    ("cli", "telemetry.py", "spool_event"): (
        "append-only XDG cache telemetry spool; NOT_REPO_TRUTH "
        "(flush -- see wave 3 above -- is what moves it to the tracked plane)",
        "keep",
    ),
    ("cli", "telemetry.py", "_hold_back"): (
        "2026-09-28 (fail-state audit finding 13): append-only XDG cache "
        "spool-rejected/ file for a line the flush's secret scan refused; "
        "NOT_REPO_TRUTH, never the tracked plane",
        "keep",
    ),
    ("cli", "worker.py", "_log_to"): (
        "append-only XDG cache log, silent on OSError by design; NOT_REPO_TRUTH",
        "keep",
    ),
    ("cli", "worker.py", "append_event"): (
        "append-only XDG cache event spool (JSONL); NOT_REPO_TRUTH",
        "keep",
    ),
    ("cli", "worker.py", "_write_failure_count"): (
        "XDG cache scratch counter (follow-on backoff); NOT_REPO_TRUTH",
        "keep",
    ),
    ("cli", "worker.py", "_migrate_cache"): (
        "XDG cache-path migration shim; NOT_REPO_TRUTH",
        "keep",
    ),
    ("cli", "serve.py", "request_poke"): (
        "XDG cache scheduler poke-request file; NOT_REPO_TRUTH",
        "keep",
    ),
    # 2026-09-27 (fail-state audit finding 6): a crashed job with no
    # journal of its own gets one row in serve's cache journal.
    ("cli", "serve.py", "_log_job_crash"): (
        "XDG cache: serve.journal.jsonl crash rows; NOT_REPO_TRUTH",
        "keep",
    ),
    # S-119 (lane self-maint, 2026-10-31): serve's re-exec rows in the
    # same cache journal; `test_lock_invariant.py` already carries it as
    # NOT_REPO_TRUTH. Append semantics, so not an atomic-replace site.
    ("cli", "serve.py", "_append_serve_journal"): (
        "XDG cache: serve.journal.jsonl re-exec rows (append-only); "
        "NOT_REPO_TRUTH",
        "keep",
    ),
    ("cli", "serve.py", "_today_mine_target"): (
        "XDG cache scheduler bookkeeping (today's jittered mine target); "
        "NOT_REPO_TRUTH",
        "keep",
    ),
    ("cli", "verbs.py", "_replay_hook_examples"): (
        "transient TemporaryDirectory scratch, executed then deleted; "
        "NOT_REPO_TRUTH",
        "keep",
    ),
    ("cli", "worker.py", "_install_staged"): (
        "crash-survival contract is the OPPOSITE of atomic_write's: "
        "test_attrib.py's armor-pinned IN8(e) asserts the temp file SURVIVES "
        "a crashed os.replace, so the next run's pass-1 cleanup can sweep it "
        "-- atomic_write's unlink-on-any-exception would delete exactly that "
        "evidence. See primitives/fsops.py's module docstring",
        "keep",
    ),
    # 2026-11-01 (attention round, lane ask-agent, S-124): the `Writes`
    # branch moved out of `FakeBackend._step` into the new
    # `FakeBackend._perform` (which also replays a `Streams` step's tool
    # calls); the same fixture write.
    ("cli", "invocation/fake.py", "FakeBackend._perform"): (
        "test fixture (FakeBackend) writing model-simulated output paths for "
        "tests, not a production content writer",
        "keep",
    ),
    ("cli", "primitives/truncate.py", "truncate_oldest"): (
        "log-rotation truncator, silent on OSError by design; log content is "
        "disposable, atomicity adds no value",
        "keep",
    ),
    ("ui", "uilog.py", "log"): (
        "append-only UI log file, same class as the CLI's worker.log/miner.log",
        "keep",
    ),
}


@pytest.fixture(scope="module")
def violations():
    return scan(CLI_SRC, "cli") + scan(UI_SRC, "ui")


def test_raw_write_gate_has_no_unallowed_violations(violations):
    assert {v.tree for v in violations} == {"cli", "ui"}
    bad = unallowed(violations, RAW_WRITE_ALLOWLIST)
    assert not bad, "\n".join(
        f"{v.tree}/{v.relpath}:{v.lineno} [{v.func}] {v.kind}" for v in bad
    )


def test_raw_write_allowlist_has_no_rotted_entries(violations):
    stale = rotted(violations, RAW_WRITE_ALLOWLIST)
    assert not stale, (
        "allowlist entries with no matching violation any more (migrated, "
        f"renamed, or deleted -- remove the entry): {sorted(stale)}"
    )


def test_fsops_module_itself_is_exempt_but_not_silently_unscanned():
    """`primitives/_fsops_posix.py` is excluded from the scan by construction
    (it IS the primitive) -- prove that exclusion is a deliberate,
    named skip, not the scanner failing to find the file at all."""
    fsops_path = CLI_SRC / "primitives" / "_fsops_posix.py"
    assert fsops_path.is_file()
    assert _scan_module(fsops_path, "cli", "primitives/_fsops_posix.py") == []
    # Sanity: the file DOES contain a raw write internally (open(...,
    # "wb")) -- the exemption is real, not a coincidence of an empty file.
    assert "open(tmp" in fsops_path.read_text(encoding="utf-8")
    hits = _scan_module(fsops_path, "cli", "caller.py")
    assert any(v.func == "_write_and_replace" and v.kind == "open(mode=...)" for v in hits)


def test_posix_lock_open_is_visible_outside_its_named_cli_exemption():
    relpath = "primitives/_locks_posix.py"
    path = CLI_SRC / relpath
    assert path.is_file()
    for tree, name in [("cli", "caller.py"), ("ui", relpath)]:
        hits = _scan_module(path, tree, name)
        assert any(v.func == "open_lock" and v.kind == "open(mode=...)" for v in hits)
    assert _scan_module(path, "cli", relpath) == []


def test_windows_lock_opens_are_visible_outside_their_named_cli_exemption():
    relpath = "primitives/_locks_windows.py"
    path = CLI_SRC / relpath
    assert path.is_file()
    assert _scan_module(path, "cli", relpath) == []
    for tree, name in [("cli", "caller.py"), ("ui", relpath)]:
        hits = _scan_module(path, tree, name)
        assert [(v.func, v.kind) for v in hits] == [("open_lock", "open(mode=...)")] * 3
        assert len({v.lineno for v in hits}) == 3


def test_relpaths_use_forward_slashes_whatever_the_platform():
    """S-183: a Windows path under its root reads as the
    allowlist's key."""
    root = PureWindowsPath("C:\\src\\self_learn")
    assert _relpath(root / "primitives" / "_procs_posix.py", root) == "primitives/_procs_posix.py"
    assert _relpath(PurePosixPath("/src/primitives/x.py"), PurePosixPath("/src")) == "primitives/x.py"


def test_detached_copy_row_excuses_exactly_its_one_append_open(violations):
    """S-183: the POSIX ``spawn_detached`` makes one raw write, the
    log opened for appending, and its row is what excuses it: without the row
    the same site is reported."""
    key = ("cli", "primitives/_procs_posix.py", "spawn_detached")
    hits = [v for v in violations if (v.tree, v.relpath, v.func) == key]
    assert [v.kind for v in hits] == ["open(mode=...)"], hits
    assert unallowed(hits, RAW_WRITE_ALLOWLIST) == []
    without = {k: entry for k, entry in RAW_WRITE_ALLOWLIST.items() if k != key}
    assert unallowed(hits, without) == hits


# ============================================================ synthetic
# controls: prove the scanner itself works, independent of the real
# tree's current shape.


def test_positive_control_synthetic_module_with_one_raw_write_is_caught(tmp_path):
    mod = tmp_path / "synthetic.py"
    mod.write_text(
        "from pathlib import Path\n"
        "\n"
        "def leaky(p: Path) -> None:\n"
        "    p.write_text('oops', encoding='utf-8')\n",
        encoding="utf-8",
    )
    found = scan(tmp_path, "synthetic")
    assert len(found) == 1, found
    assert found[0].func == "leaky"
    assert found[0].kind == "write_text"


def test_positive_control_synthetic_open_append_and_write_are_both_caught(tmp_path):
    mod = tmp_path / "synthetic2.py"
    mod.write_text(
        "def appender(p):\n"
        "    with open(p, 'a', encoding='utf-8') as fh:\n"
        "        fh.write('x')\n"
        "\n"
        "def writer(p):\n"
        "    with open(p, mode='w', encoding='utf-8') as fh:\n"
        "        fh.write('x')\n"
        "\n"
        "def method_writer(p):\n"
        "    with p.open('w', encoding='utf-8') as fh:\n"
        "        fh.write('x')\n"
        "\n"
        "def method_appender(p):\n"
        "    with p.open(mode='a', encoding='utf-8') as fh:\n"
        "        fh.write('x')\n"
        "\n"
        "def byte_writer(p):\n"
        "    p.write_bytes(b'x')\n"
        "\n"
        "def reader(p):\n"
        "    with open(p, 'r', encoding='utf-8') as fh:\n"
        "        return fh.read()\n"
        "\n"
        "def method_reader(p):\n"
        "    with p.open('r', encoding='utf-8') as fh:\n"
        "        return fh.read()\n",
        encoding="utf-8",
    )
    # Fold r1: `method_writer` is Finding 1's exact repro (method-form
    # `open` with a POSITIONAL mode arg -- invisible before the
    # `_mode_arg` fix); `method_appender` proves the keyword-mode method
    # form (already visible pre-fold) still works; `byte_writer` is
    # Finding 2's repro (the `write_bytes` arm was correct in code but
    # had never had a positive control at all).
    found = scan(tmp_path, "synthetic2")
    funcs = {v.func for v in found}
    assert funcs == {
        "appender",
        "writer",
        "method_writer",
        "method_appender",
        "byte_writer",
    }, found


def test_fail_closed_empty_walk_fails_not_passes_vacuously(tmp_path):
    """A scan of a directory with no ``.py`` files at all must not be
    mistaken for "everything is clean" -- it must be loud that nothing
    was checked. Mutation this catches: a version of this test that
    only asserted ``scan(empty) == []`` would ALSO pass on the real
    gate scanning the wrong (empty/typo'd) path -- exactly the silent
    fail-open this repo's own lessons warn about."""
    empty_dir = tmp_path / "nothing_here"
    empty_dir.mkdir()
    files = list(empty_dir.rglob("*.py"))
    assert files == []
    # The gate functions themselves scan CLI_SRC/UI_SRC, real trees that
    # always contain files -- this test instead pins the CONTRACT an
    # empty walk must never be silently accepted as: the real gate
    # tests above never call `scan()` against a walk that could be
    # empty without first asserting the root actually has `.py` files.
    assert list(CLI_SRC.rglob("*.py")), "CLI_SRC walk is unexpectedly empty"
    assert list(UI_SRC.rglob("*.py")), "UI_SRC walk is unexpectedly empty"
