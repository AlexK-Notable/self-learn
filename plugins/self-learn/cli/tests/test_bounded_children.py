"""M-G: bounded synchronous children (sprint 1 plan v2 §2, lane L1
ledger-git). `primitives.procs.run_bounded` replaces the six raw
`subprocess.run(...)` sites that had no `timeout=` (closes C12b/C12c,
C22's Python half): `hook_compiler.py` (validate_ere, replay_examples),
`hosts.py` (the `--init` leg's `git init` / empty root commit),
`verbs.py` (`_show_lifecycle`'s `git log`), `worker.py` (`_digest`'s
`git log`) — plus a seventh: `ledger_ops.py`'s three `git mv` call sites,
migrated off `_git_ok` onto a new `_git_mv` helper.

Two halves:

1. **P3 timeout gate** — a structural scanner (same shape as
   `test_lock_invariant.py`'s fixpoint walker: parse the source, don't
   hand-enumerate) over `src/self_learn/**/*.py` for the three violation
   shapes P3 forbids: a `subprocess.run(` with no `timeout=` (outside
   `primitives/_procs_posix.py`, the backend exempt from this rule); a bare `.communicate()` (no `input=`, no
   `timeout=`); a `subprocess.Popen(` with no literal
   `start_new_session=True`. An allowlist entry suppresses a violation
   ONLY when it carries all three disposition fields the standing rule
   requires (what bounds it instead, the caller's behaviour on a hang, a
   review trigger) — an incomplete entry is debt, not a ratchet, and
   stays a violation.

2. **`run_bounded` behavior** — pass-through, `check=True`, and the
   timeout path: the WHOLE process group dies (not just the immediate
   child), proven against a child that ignores SIGTERM and spawns its
   own grandchild.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

import self_learn
from self_learn.primitives import procs

SRC = Path(self_learn.__file__).parent


# ======================================================== the P3 scanner


@dataclass(frozen=True)
class Violation:
    path: str
    lineno: int
    kind: str  # "run-no-timeout" | "bare-communicate" | "popen-no-new-session"


#: The three disposition fields the standing rule requires of every
#: allowlist entry (BRIEF-ledger-git.md's P3 gate paragraph, verbatim):
#: "what bounds it instead (or why unbounded is acceptable), the
#: caller's behaviour on a hang, and a review trigger."
DISPOSITION_FIELDS = ("bounds", "on_hang", "review_trigger")


def _callee_name(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _is_subprocess_dot(call: ast.Call, attr: str) -> bool:
    func = call.func
    return (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "subprocess"
        and func.attr == attr
    )


def _kw_true(call: ast.Call, name: str) -> bool:
    for kw in call.keywords:
        if kw.arg == name:
            return isinstance(kw.value, ast.Constant) and kw.value.value is True
    return False


def _has_kw(call: ast.Call, name: str) -> bool:
    return any(kw.arg == name for kw in call.keywords)


def _launch_imports(tree):
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    aliases[alias.asname] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return aliases


def _native_launch(call, aliases):
    func = call.func
    if not isinstance(func, (ast.Name, ast.Attribute)):
        return False
    root, dot, tail = ast.unparse(func).partition(".")
    qualified = aliases.get(root, root) + dot + tail
    name = qualified.rsplit(".", 1)[-1]
    if name.startswith("CreateProcess") or name in {"ShellExecute", "ShellExecuteEx"}:
        return True
    return (qualified == f"os.{name}" and
            (name in {"startfile", "system"} or name.startswith(("spawn", "exec"))))


def _own_calls(fn):
    """The calls in *fn*'s own body, not in a function, lambda or class nested
    inside it."""
    pending = list(ast.iter_child_nodes(fn))
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        if isinstance(node, ast.Call):
            yield node
        pending.extend(ast.iter_child_nodes(node))


def _forwards_the_flags(call, fn):
    """Whether *call* passes *fn*'s own ``flags`` parameter, unchanged, as
    ``creationflags=`` (not another parameter, not an expression of it)."""
    parameters = {a.arg for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs}
    return "flags" in parameters and isinstance(call, ast.Call) and any(
        k.arg == "creationflags" and isinstance(k.value, ast.Name) and k.value.id == "flags"
        for k in call.keywords)


#: (module, top-level function) pairs whose own Popen forwards the
#: function's ``flags`` parameter as ``creationflags=`` (Windows has no
#: ``start_new_session``; the flags carry the process group or console).
WINDOWS_FLAG_FORWARDERS = frozenset({
    ("primitives/_procs_windows.py", "_popen"),
    ("attention_windows.py", "_start"),
})


def _scan_module(path: Path, rel: str) -> list[Violation]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    aliases = _launch_imports(tree)
    # Only the backend owns the run-without-timeout exemption.
    exempt_run_timeout = rel in ("primitives/_procs_posix.py", "primitives\\_procs_posix.py")
    # serve._reexec replaces the service itself with one os.execve call. The
    # exemption names the enclosing top-level function, never a line number:
    # an unrelated edit above it must not move the call out of its exemption.
    reexec_calls = {
        id(call)
        for fn in tree.body
        if Path(rel).as_posix() == "serve.py" and isinstance(fn, ast.FunctionDef) and fn.name == "_reexec"
        for call in ast.walk(fn)
        if isinstance(call, ast.Call) and ast.unparse(call.func) == "os.execve"
    }
    # S-183: the Windows backend's one Popen, `_popen`, starts its
    # child with the creation flags its caller passes (`start_new_session`
    # means nothing on Windows). The exemption names the module and its
    # top-level function, and covers only a Popen in that function's own body
    # (not in a function nested inside it) that forwards `_popen`'s own
    # `flags` parameter, unchanged, as `creationflags=`. That the detached launch
    # passes a new process group is checked at its call site
    # (`test_windows_detached_launch_passes_a_new_process_group`).
    # S-190: the same shape, one more owner. The inbox's
    # Windows terminal launch (`attention_windows._start`) starts the
    # session holder in a console of its own, and the holder starts Claude
    # Code in that console inside the session's job; neither may redirect a
    # standard handle or take a detached flag set, so it cannot go through
    # `_popen`'s callers. It is exempt by module and function exactly as
    # `_popen` is (`test_windows_attention_exemption_covers_only_its_start`).
    windows_group_calls = {
        id(call)
        for fn in tree.body
        if (Path(rel).as_posix(), getattr(fn, "name", None)) in WINDOWS_FLAG_FORWARDERS
        and isinstance(fn, ast.FunctionDef)
        for call in _own_calls(fn)
        if _forwards_the_flags(call, fn)
    }
    hits: list[Violation] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _callee_name(node)
        if name == "run" and (
            _is_subprocess_dot(node, "run")
            or (isinstance(node.func, ast.Name) and node.func.id == "run")
        ):
            # M-G fold r1 MINOR 3: mirrors the Popen arm below exactly.
            # `subprocess.run(` alone was asymmetric with the Popen check
            # — bypassable by `from subprocess import run; run(...)`, an
            # import style the scanner would silently miss while still
            # catching the same bypass on Popen.
            if not exempt_run_timeout and not _has_kw(node, "timeout"):
                hits.append(Violation(rel, node.lineno, "run-no-timeout"))
        elif name == "Popen" and (
            _is_subprocess_dot(node, "Popen")
            or (isinstance(node.func, ast.Name) and node.func.id == "Popen")
        ):
            if not _kw_true(node, "start_new_session") and id(node) not in windows_group_calls:
                hits.append(Violation(rel, node.lineno, "popen-no-new-session"))
        elif _native_launch(node, aliases):
            if Path(rel).as_posix() in {"primitives/_procs_windows.py", "primitives/_procs_posix.py"}:
                continue
            if id(node) in reexec_calls:
                continue
            hits.append(Violation(rel, node.lineno, "native-launch-outside-backend"))
        elif name == "communicate":
            bare = not node.args and not _has_kw(node, "input") and not _has_kw(node, "timeout")
            if bare:
                hits.append(Violation(rel, node.lineno, "bare-communicate"))
    return hits


def scan(root: Path) -> list[Violation]:
    """Every violation in every ``*.py`` under *root*, walked
    recursively (mirrors ``rglob`` — the real tree has subpackages:
    ``invocation/``, ``invocation_sdk/``, ``sdksession/``)."""
    out: list[Violation] = []
    for path in sorted(root.rglob("*.py")):
        rel = str(path.relative_to(root))
        out.extend(_scan_module(path, rel))
    return out


def _disposition_complete(entry: dict) -> bool:
    return all(
        isinstance(entry.get(field), str) and entry[field].strip()
        for field in DISPOSITION_FIELDS
    )


def unallowed(
    violations: list[Violation], allowlist: dict[tuple[str, int], dict]
) -> list[Violation]:
    """Violations the allowlist does NOT excuse: absent from it, or
    present with an incomplete disposition (debt, not a ratchet — the
    standing rule's own words)."""
    out = []
    for v in violations:
        entry = allowlist.get((v.path, v.lineno))
        if entry is not None and _disposition_complete(entry):
            continue
        out.append(v)
    return out


#: Production allowlist for `src/self_learn`. Measured empty: the
#: PRE-migration census (report's "Brief statements found false") found
#: 18 `subprocess`-invoking call sites across 9 modules, not the brief's
#: claimed 20 across ten -- 7 `subprocess.run(` lacked `timeout=` (the
#: six file sites the brief names plus `ledger_ops.py`'s own `_git`,
#: retired whole by this move), and the 3 pre-existing `Popen` sites
#: already carried `start_new_session=True`. After the migrations every
#: site either lives in `primitives/procs.py`, already carried
#: `timeout=`, or already carried `start_new_session=True` -- zero
#: violations, so zero allowlist entries are needed. An empty dict is a
#: claim the tests below prove is checkable, not just asserted:
#: `test_p3_gate_...` fails loudly the moment a real violation appears,
#: and the synthetic tests below prove the accept/reject machinery
#: around a NON-empty allowlist actually works.
PRODUCTION_ALLOWLIST: dict[tuple[str, int], dict[str, str]] = {}


@pytest.fixture(scope="module")
def source_violations():
    return scan(SRC)


@pytest.fixture(scope="module")
def source_sites():
    return census(SRC)


def test_p3_gate_src_has_no_unallowed_bounded_children_violations(source_violations):
    bad = unallowed(source_violations, PRODUCTION_ALLOWLIST)
    assert not bad, "\n".join(f"{v.path}:{v.lineno} {v.kind}" for v in bad)


# ---------------------------------------------------------- the census


@dataclass(frozen=True)
class Site:
    """One subprocess-invoking call site, regardless of compliance --
    the census counts ALL of `run`/`Popen`/`.communicate()`, not just
    violations (which is what `test_p3_gate_...` above already pins at
    zero). Two counts answer two different questions: violations answers
    "is anything unbounded"; the census answers "did the SHAPE of
    src's subprocess usage change at all" -- a brand-new, perfectly
    bounded call site changes the second without moving the first, and a
    test that only watches violations cannot see it land."""

    path: str
    lineno: int
    kind: str  # "run" | "Popen" | "communicate"


def _census_module(path: Path, rel: str) -> list[Site]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    hits: list[Site] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _callee_name(node)
        if name == "run" and (
            _is_subprocess_dot(node, "run")
            or (isinstance(node.func, ast.Name) and node.func.id == "run")
        ):
            hits.append(Site(rel, node.lineno, "run"))
        elif name == "Popen" and (
            _is_subprocess_dot(node, "Popen")
            or (isinstance(node.func, ast.Name) and node.func.id == "Popen")
        ):
            hits.append(Site(rel, node.lineno, "Popen"))
        elif name == "communicate":
            hits.append(Site(rel, node.lineno, "communicate"))
    return hits


def census(root: Path) -> list[Site]:
    """Every `run`/`Popen`/`.communicate()` call site under *root*,
    compliant or not (mirrors `scan`'s traversal and callee-matching
    exactly, minus the compliance filter)."""
    out: list[Site] = []
    for path in sorted(root.rglob("*.py")):
        out.extend(_census_module(path, str(path.relative_to(root))))
    return out


#: M-G fold r1 MAJOR 1: pins what the gate's own independent AST count
#: measured at HEAD (post-migration) -- 15 sites across 7 modules. This
#: is NOT the same number as the pre-migration 18/9 in
#: `PRODUCTION_ALLOWLIST`'s comment above (that census answers "how much
#: was unbounded before this lane started"; this one answers "how much
#: subprocess-invoking surface does `src` have RIGHT NOW, compliant
#: sites included"). A single new call site anywhere in `src` --
#: bounded or not -- changes this number and reddens the test below,
#: forcing a human to look at it and consciously re-pin; the positive
#: control after it proves the census function actually is that
#: sensitive, not just asserted to be.
#: POSIX form only — `_census_module`'s `rel` (like `_scan_module`'s own
#: `rel`, which is why `exempt_run_timeout` above checks BOTH separator
#: forms) is `str(path.relative_to(root))`, native-separated. The
#: comparison below normalizes a backslash-separated hit back to POSIX
#: first, so this frozenset never needs a second, Windows-only literal.
#: M-W (Sprint 2 lane L7, D7) re-measure, then S3 ITEM 2 re-measure:
#: `intents.py`'s `_head_show` originally carried a bespoke
#: `subprocess.run(..., timeout=...)` call (its own byte-exact
#: `git show HEAD:<relpath>`, kept off `gitops._git` because that forces
#: `text=True`). `primitives.procs.run_bounded` gained a `binary=` seam
#: expressly so this call could move onto it without losing byte
#: exactness, and it now does — `intents.py` drops out of this census
#: entirely (its only site was this one `subprocess.run`, and the module
#: calls no other `run`/`Popen`/`.communicate()`), while
#: `primitives/procs.py`'s own count is unchanged (it already called
#: `subprocess.Popen`/`.communicate()` for every caller, `_head_show`
#: included). Net: one fewer site, one fewer module — exactly the "a
#: removed site is a visible diff here too" case this pin's own
#: docstring names, not just a growth case.
MEASURED_CENSUS_MODULES = frozenset(
    {
        "ask.py",  # S-124: `ask._run_probe`, `ask._git_log`
        "attention.py",  # S-121: `attention._systemctl_active`
        "attention_answers.py",  # S-123: `_launch` (systemd-run), `fix` (systemctl)
        "attention_windows.py",  # S-190: `_start` (the session holder's console)
        "miner.py",
        "notices.py",  # S-106: `git status` of a notice's file
        "overseer/notify.py",
        "primitives/_procs_posix.py",
        "primitives/_procs_windows.py",  # S-183: `_popen`
        "provider.py",
        "skill_writer.py",  # S-107: `git show HEAD:<file>`
        "worker.py",
    }
)
# O-6 (16): detached overseer companion notification. 2026-10-31 (18): two
# bounded `subprocess.run` sites, `notices.condition_holds` (S-106) and
# `skill_writer._head_file_text` (S-107), both with `timeout=`.
# 2026-11-01 (attention round, measured at the integration branch, 21):
# five bounded `subprocess.run` sites, each with `timeout=` --
# `ask._run_probe` (PROBE_TIMEOUT_SECS) and `ask._git_log` (10 s), the
# ask agent's read-only probes (S-124; design r2 §3.3);
# `attention._systemctl_active` (SYSTEMCTL_TIMEOUT_SECS), the inbox
# reader's host check (S-121); `attention_answers._launch`
# (LAUNCH_TIMEOUT_SECS, systemd-run) and `attention_answers.fix`
# (FIX_TIMEOUT_SECS, systemctl --user reset-failed/restart), the inbox's
# answers (S-123; design r2 §3.4.7). `attention_answers`' own `run(` is
# no site: its in-module callers use `_run_item`, so the bare name never
# reads as `from subprocess import run`.
# 2026-11-01 (follow-ups 2 of the attention round, 23): two bounded
# `subprocess.run` sites, both with `timeout=STOP_TIMEOUT_SECS` --
# `attention_answers._unit_state` (`systemctl --user is-active` of the
# run's own `self-learn-run-<12 hex>` unit) and `attention_answers.stop`
# (`systemctl --user stop` of that unit), the inbox's "Stop it"
# (S-129). No new module.
# S-165: six Git runs now share one backend run.
# S-183 (21): `_procs_posix.spawn_detached`'s two Popen copies (the
# worker/miner shape with a log, the notifier's shape without) and
# `_procs_windows._popen`. When the worker, miner and notifier switch to
# `procs.spawn_detached`, their three sites leave and the count returns to 18.
# S-190 (22): `attention_windows._start`, the one Popen of the
# inbox's Windows terminal launch and its session holder.
MEASURED_CENSUS_SITE_COUNT = 22


def test_p3_gate_census_matches_the_measured_count(source_sites):
    """Pins the TOTAL subprocess-invoking site count (run + Popen +
    `.communicate()`, compliant sites included) so a future call site --
    even a correctly-bounded one -- is a visible diff here, not a silent
    drift of what "measured" means. `test_p3_gate_...violations` above
    already covers "is anything unbounded" at zero; this covers "did the
    census move at all"."""
    sites = source_sites
    assert len(sites) == MEASURED_CENSUS_SITE_COUNT, sites
    modules = {s.path.replace("\\", "/") for s in sites}  # no POSIX-only literal
    assert modules == MEASURED_CENSUS_MODULES, sorted(modules)


def _create_process_sites(root):
    """``(module, qualified name of the nearest enclosing function)`` of
    every ``CreateProcess`` call, so moving a permitted call into a nested
    helper changes the answer."""
    sites = []

    def visit(node, rel, stack):
        for child in ast.iter_child_nodes(node):
            inner = stack
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inner = stack + [child.name]
            if isinstance(child, ast.Call) and _callee_name(child) == "CreateProcess":
                sites.append((rel, ".".join(stack) or "<module>"))
            visit(child, rel, inner)

    for path in root.rglob("*.py"):
        visit(ast.parse(path.read_text(encoding="utf-8")), path.relative_to(root).as_posix(), [])
    return sorted(sites)


def test_native_launch_has_one_owner_and_rejects_a_second(tmp_path, source_violations):
    # Count the native API separately from the stdlib subprocess census.
    # One owner module; inside it, each launching function is named, so a
    # new CreateProcess there is as visible as one anywhere else.
    sites = _create_process_sites(SRC)
    assert sites == [("primitives/_procs_windows.py", "_launch"),
                     ("primitives/_procs_windows.py", "start_supervised")], sites
    # Control: the same call moved into a nested helper is a different site.
    (tmp_path / "moved.py").write_text(
        "def start_supervised():\n    def helper():\n        win32process.CreateProcess()\n",
        encoding="utf-8")
    assert _create_process_sites(tmp_path) == [("moved.py", "start_supervised.helper")]
    (tmp_path / "moved.py").unlink()
    assert not [v for v in source_violations if v.kind == "native-launch-outside-backend"]
    calls = [
        "CreateProcess()", "native.CreateProcessW()", "native.CreateProcessA()",
        "native.CreateProcessAsUser()", "shell.ShellExecute()", "shell.ShellExecuteEx()",
        "os.startfile()", "os.system()", "os.spawnv()", "os.execve()", "replace_image()",
    ]
    source = ["from os import execve as replace_image", *calls]
    (tmp_path / "offender.py").write_text("\n".join(source), encoding="utf-8")
    assert scan(tmp_path) == [Violation("offender.py", line, "native-launch-outside-backend")
                              for line in range(2, len(source) + 1)]
    # The serve exemption follows `_reexec` wherever it sits in the file, and
    # covers nothing else: not another function, not a nested one, not another
    # module's `_reexec`.
    (tmp_path / "offender.py").unlink()
    body = "def _reexec(argv, env):\n    os.execve(sys.executable, argv, env)\n"
    other = "def elsewhere(argv, env):\n    os.execve(sys.executable, argv, env)\n"
    nested = "def outer():\n    def _reexec(argv, env):\n        os.execve(sys.executable, argv, env)\n"
    (tmp_path / "serve.py").write_text("import os, sys\n\n\n\n" + body + other + nested, encoding="utf-8")
    (tmp_path / "other.py").write_text("import os, sys\n" + body, encoding="utf-8")
    assert scan(tmp_path) == [
        Violation("other.py", 3, "native-launch-outside-backend"),
        Violation("serve.py", 8, "native-launch-outside-backend"),
        Violation("serve.py", 11, "native-launch-outside-backend"),
    ]


def test_positive_control_census_count_changes_when_a_new_site_lands(tmp_path):
    """The census is only worth pinning if adding a site actually moves
    it -- proven directly, independent of `src`'s own current state."""
    (tmp_path / "a.py").write_text(
        "import subprocess\n\ndef f():\n    subprocess.run(['true'], timeout=5)\n",
        encoding="utf-8",
    )
    before = len(census(tmp_path))
    assert before == 1
    (tmp_path / "b.py").write_text(
        "import subprocess\n\ndef g():\n    subprocess.run(['true'], timeout=5)\n",
        encoding="utf-8",
    )
    after = len(census(tmp_path))
    assert after == before + 1, (
        "a brand-new, perfectly-bounded call site did not move the census "
        "count -- the census is blind to exactly what it exists to see"
    )


# -------------------------------------------------- positive controls


OFFENDING_RUN = "import subprocess\n\ndef f():\n    subprocess.run(['true'])\n"
OFFENDING_POPEN = "import subprocess\n\ndef f():\n    subprocess.Popen(['true'])\n"
OFFENDING_COMMUNICATE = (
    "import subprocess\n\ndef f(proc):\n    proc.communicate()\n"
)


@pytest.mark.parametrize(
    "snippet, kind",
    [
        (OFFENDING_RUN, "run-no-timeout"),
        (OFFENDING_POPEN, "popen-no-new-session"),
        (OFFENDING_COMMUNICATE, "bare-communicate"),
    ],
)
def test_positive_control_the_scanner_catches_each_violation_shape(
    tmp_path, snippet, kind
):
    """The gate is only worth its runtime if it FAILS on the bug it
    exists to catch — a structural test that cannot be shown catching
    its own bug class is one that passes because it looks at nothing
    (same discipline as test_lock_invariant.py's planted-violation
    tests)."""
    (tmp_path / "offender.py").write_text(snippet, encoding="utf-8")
    violations = scan(tmp_path)
    assert violations, f"the scanner missed a planted {kind} violation"
    assert violations[0].kind == kind


def test_positive_control_a_complete_allowlist_entry_suppresses_it(tmp_path):
    (tmp_path / "offender.py").write_text(OFFENDING_RUN, encoding="utf-8")
    violations = scan(tmp_path)
    assert len(violations) == 1
    allowlist = {
        (violations[0].path, violations[0].lineno): {
            "bounds": "test double: no real child spawned",
            "on_hang": "test double: n/a",
            "review_trigger": "test double: n/a",
        }
    }
    assert unallowed(violations, allowlist) == []


@pytest.mark.parametrize("missing_field", DISPOSITION_FIELDS)
def test_positive_control_an_incomplete_allowlist_entry_still_flags(
    tmp_path, missing_field
):
    """'An allowlist entry without those is debt, not a ratchet' —
    dropping ANY ONE of the three required fields must still count as
    unallowed, not just a missing entry entirely."""
    (tmp_path / "offender.py").write_text(OFFENDING_RUN, encoding="utf-8")
    violations = scan(tmp_path)
    entry = {f: f"present:{f}" for f in DISPOSITION_FIELDS}
    del entry[missing_field]
    allowlist = {(violations[0].path, violations[0].lineno): entry}
    assert unallowed(violations, allowlist) == violations


def test_positive_control_an_allowlist_entry_with_blank_field_still_flags(tmp_path):
    (tmp_path / "offender.py").write_text(OFFENDING_RUN, encoding="utf-8")
    violations = scan(tmp_path)
    entry = {f: "present" for f in DISPOSITION_FIELDS}
    entry["on_hang"] = "   "  # whitespace-only: not a real disposition
    allowlist = {(violations[0].path, violations[0].lineno): entry}
    assert unallowed(violations, allowlist) == violations


def test_scanner_does_not_flag_a_compliant_run_call(tmp_path):
    (tmp_path / "clean.py").write_text(
        "import subprocess\n\ndef f():\n    subprocess.run(['true'], timeout=5)\n",
        encoding="utf-8",
    )
    assert scan(tmp_path) == []


def test_scanner_does_not_flag_a_compliant_popen_call(tmp_path):
    (tmp_path / "clean.py").write_text(
        "import subprocess\n\n"
        "def f():\n"
        "    subprocess.Popen(['true'], start_new_session=True)\n",
        encoding="utf-8",
    )
    assert scan(tmp_path) == []


def test_scanner_does_not_flag_a_non_bare_communicate_call(tmp_path):
    (tmp_path / "clean.py").write_text(
        "import subprocess\n\ndef f(proc):\n    proc.communicate(timeout=5)\n",
        encoding="utf-8",
    )
    assert scan(tmp_path) == []


def test_scanner_exempts_a_bare_run_call_inside_primitives_posix_backend(tmp_path):
    procs_dir = tmp_path / "primitives"
    procs_dir.mkdir()
    (procs_dir / "_procs_posix.py").write_text(OFFENDING_RUN, encoding="utf-8")
    facade = procs_dir / "procs.py"
    facade.write_text(OFFENDING_RUN, encoding="utf-8")
    assert scan(tmp_path) == [Violation(str(facade.relative_to(tmp_path)), 4, "run-no-timeout")]


def test_positive_control_catches_run_imported_by_name(tmp_path):
    """M-G fold r1 MINOR 3: `from subprocess import run; run(...)` used to
    be a bypass — the Popen arm already matched a bare `Popen(...)` name
    call, but the run arm required the `subprocess.run(` attribute form
    literally, so this exact import style evaded detection entirely."""
    (tmp_path / "offender.py").write_text(
        "from subprocess import run\n\ndef f():\n    run(['true'])\n",
        encoding="utf-8",
    )
    violations = scan(tmp_path)
    assert violations and violations[0].kind == "run-no-timeout", violations


def test_scanner_does_not_flag_a_bounded_run_imported_by_name(tmp_path):
    (tmp_path / "clean.py").write_text(
        "from subprocess import run\n\ndef f():\n    run(['true'], timeout=5)\n",
        encoding="utf-8",
    )
    assert scan(tmp_path) == []


# ============================================================ run_bounded


def test_pass_through_returns_a_completed_process_with_text_output():
    result = procs.run_bounded(
        [sys.executable, "-c", "import sys; print('hi'); sys.exit(0)"],
        timeout=10,
    )
    assert isinstance(result, subprocess.CompletedProcess)
    assert result.returncode == 0
    assert result.stdout.strip() == "hi"


def test_nonzero_exit_is_reported_not_raised_by_default():
    result = procs.run_bounded(
        [sys.executable, "-c", "import sys; sys.exit(3)"], timeout=10
    )
    assert result.returncode == 3


def test_check_true_raises_on_nonzero_exit():
    with pytest.raises(subprocess.CalledProcessError):
        procs.run_bounded(
            [sys.executable, "-c", "import sys; sys.exit(3)"], timeout=10, check=True
        )


def test_input_is_delivered_to_stdin():
    result = procs.run_bounded(
        [sys.executable, "-c", "import sys; print(sys.stdin.read().strip())"],
        timeout=10,
        input="echo-me",
    )
    assert result.stdout.strip() == "echo-me"


def test_cwd_is_honored(tmp_path):
    (tmp_path / "marker.txt").write_text("x", encoding="utf-8")
    result = procs.run_bounded(
        [sys.executable, "-c", "import os; print(sorted(os.listdir('.')))"],
        timeout=10,
        cwd=str(tmp_path),
    )
    assert "marker.txt" in result.stdout


def test_env_is_honored():
    result = procs.run_bounded(
        [sys.executable, "-c", "import os; print(os.environ.get('PROBE_VAR', ''))"],
        timeout=10,
        env={"PROBE_VAR": "seen", "PATH": os.environ.get("PATH", "")},
    )
    assert result.stdout.strip() == "seen"


def test_timeout_raises_bounded_timeout_naming_argv():
    """M-G fold r1 NIT 1: exact text, not a disjunctive 'either shape is
    fine' assertion — pins the precise message a human reads on a real
    timeout, and would catch a change to either `argv`'s own value or how
    it gets rendered."""
    argv = [sys.executable, "-c", "import time; time.sleep(30)"]
    with pytest.raises(procs.BoundedTimeout) as excinfo:
        procs.run_bounded(argv, timeout=0.3)
    assert excinfo.value.cmd == argv
    assert str(excinfo.value) == f"Command '{argv}' timed out after 0.3 seconds"


def test_bounded_timeout_is_a_subprocess_timeout_expired():
    """So an existing `except subprocess.TimeoutExpired:` handler
    elsewhere in the codebase (e.g. `hosts.py`'s already-bounded
    `_is_git_repo`/`is_repo_root` probes) would still catch this."""
    assert issubclass(procs.BoundedTimeout, subprocess.TimeoutExpired)


_IGNORES_SIGTERM_AND_SLEEPS = (
    "import signal, time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "time.sleep(30)\n"
)


def test_timeout_kills_a_child_that_ignores_sigterm():
    start = time.monotonic()
    with pytest.raises(procs.BoundedTimeout):
        procs.run_bounded(
            [sys.executable, "-c", _IGNORES_SIGTERM_AND_SLEEPS], timeout=0.5
        )
    elapsed = time.monotonic() - start
    assert elapsed < 10, (
        f"run_bounded took {elapsed:.1f}s to return past a 0.5s timeout — a "
        "SIGTERM-ignoring child was not force-killed"
    )


def _proc_is_dead(pid: int) -> bool:
    """Absent, or a zombie, both mean dead — `os.kill(pid, 0)` alone is
    NOT enough: if this test process (or pytest) is a subreaper, a
    killed grandchild becomes ITS zombie and `kill(pid, 0)` keeps
    succeeding until someone waits on it."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except (FileNotFoundError, ProcessLookupError):
        return True
    # format: "pid (comm) STATE ..." — comm may itself contain ')', so
    # split on the LAST ')'
    state = stat.rsplit(")", 1)[1].split()[0]
    return state == "Z"


_SPAWNS_A_GRANDCHILD_SCRIPT = """
import signal, subprocess, sys, time

signal.signal(signal.SIGTERM, signal.SIG_IGN)
grandchild = subprocess.Popen(
    [sys.executable, "-c",
     "import signal, time\\n"
     "signal.signal(signal.SIGTERM, signal.SIG_IGN)\\n"
     "time.sleep(60)\\n"],
)
with open(sys.argv[1], "w", encoding="utf-8") as f:
    f.write(str(grandchild.pid))
    f.flush()
time.sleep(60)
"""


def test_timeout_kills_the_whole_process_group_a_grandchild_dies_too(tmp_path):
    """The defect this whole module exists to close: killing only the
    immediate child (`proc.terminate()`/`proc.kill()`) leaves a
    grandchild the child spawned (without its own new session) running
    forever, because it never belonged to `proc` in the first place —
    it belongs to the process GROUP. `run_bounded` must kill that
    whole group."""
    pidfile = tmp_path / "gpid.txt"
    script = tmp_path / "child.py"
    script.write_text(_SPAWNS_A_GRANDCHILD_SCRIPT, encoding="utf-8")

    with pytest.raises(procs.BoundedTimeout):
        procs.run_bounded(
            [sys.executable, str(script), str(pidfile)], timeout=1.5
        )

    deadline = time.monotonic() + 10
    while not pidfile.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert pidfile.exists(), "the child never got to spawn+record its grandchild"
    gpid = int(pidfile.read_text(encoding="utf-8").strip())

    deadline = time.monotonic() + 10
    dead = False
    while time.monotonic() < deadline:
        if _proc_is_dead(gpid):
            dead = True
            break
        time.sleep(0.05)
    assert dead, (
        f"grandchild pid {gpid} was still alive after run_bounded's timeout — "
        "killing only the immediate child leaves orphaned descendants running"
    )


# ============================================ M-G fold r1 NIT 2 / MINOR 2


def test_validate_ere_rejects_a_genuinely_broken_pattern():
    """M-G fold r1 NIT 2: `validate_ere`'s `>= 2` branch (grep -E itself
    rejects the pattern, as opposed to a plain "no match", exit 1) had no
    test at all before this fold. `[` is an unterminated bracket
    expression — grep -E always rejects it, exit 2, on every grep
    implementation on this host."""
    from self_learn import hook_compiler

    problem = hook_compiler.validate_ere("[")
    assert problem is not None
    assert problem != ""


def test_validate_ere_accepts_a_usable_pattern():
    from self_learn import hook_compiler

    assert hook_compiler.validate_ere("abc") is None


#: M-G fold r1 MINOR 2: seven new `except procs.BoundedTimeout:` branches
#: landed with this move and none had a test driving them — this table
#: drives each one and asserts its DOCUMENTED fallback (the behavior
#: named in that site's own comment/docstring in the production code).
#: Every case patches the SAME shared `primitives.procs.run_bounded` --
#: whether a call site imports it at module level (`ledger_ops.py`,
#: M-G fold r1 MINOR 1) or locally inside the function (`hosts.py`,
#: `verbs.py`, `worker.py`, `hook_compiler.py`), `from .primitives import
#: procs` always binds to the ONE cached module object, so patching
#: `procs.run_bounded` here reaches every call site regardless of import
#: style or timing.
def _always_bounded_timeout(argv, *, timeout, **kwargs):
    raise procs.BoundedTimeout(list(argv), timeout)


def _bounded_timeout_only_for(needle: str):
    """Real `run_bounded` for everything except an argv containing
    *needle*, which times out — lets a two-call sequence (git init THEN
    commit) have its FIRST call really succeed and its SECOND time out,
    isolating that one branch."""
    real = procs.run_bounded

    def fake(argv, *, timeout, **kwargs):
        if needle in argv:
            raise procs.BoundedTimeout(list(argv), timeout)
        return real(argv, timeout=timeout, **kwargs)

    return fake


def _case_validate_ere(monkeypatch, tmp_path):
    from self_learn import hook_compiler

    monkeypatch.setattr(procs, "run_bounded", _always_bounded_timeout)
    result = hook_compiler.validate_ere("a")
    assert result is not None and "did not finish" in result, result


def _case_replay_examples(monkeypatch, tmp_path):
    from self_learn import hook_compiler

    monkeypatch.setattr(procs, "run_bounded", _always_bounded_timeout)
    script = tmp_path / "guard.sh"
    script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)
    mismatches = hook_compiler.replay_examples(script, {"allow": [{"tool_input": {}}]})
    assert mismatches and "did not finish" in mismatches[0], mismatches


def _case_hosts_init_git_init_timeout(monkeypatch, tmp_path):
    from self_learn import hosts

    monkeypatch.setattr(procs, "run_bounded", _always_bounded_timeout)
    target = tmp_path / "host_init_case"
    target.mkdir()
    with pytest.raises(hosts.HostsError) as excinfo:
        hosts._init_for_registration(target)
    assert "did not finish" in str(excinfo.value)


def _case_hosts_init_git_commit_timeout(monkeypatch, tmp_path):
    # git init runs for REAL (needs an actual repo for commit to fail
    # against); only the commit call times out.
    from self_learn import hosts

    monkeypatch.setattr(procs, "run_bounded", _bounded_timeout_only_for("commit"))
    target = tmp_path / "host_commit_case"
    target.mkdir()
    with pytest.raises(hosts.HostsError) as excinfo:
        hosts._init_for_registration(target)
    assert "did not finish" in str(excinfo.value)


def _case_show_lifecycle(monkeypatch, tmp_path):
    from self_learn import verbs
    from support import init_repo

    repo = tmp_path / "repo"
    init_repo(repo)
    monkeypatch.setattr(procs, "run_bounded", _always_bounded_timeout)
    result = verbs._show_lifecycle(repo, "lrn-00000001")
    assert result == []


def _case_worker_digest(monkeypatch, tmp_path):
    from self_learn import worker
    from support import init_repo

    repo = tmp_path / "repo"
    init_repo(repo)
    monkeypatch.setattr(procs, "run_bounded", _always_bounded_timeout)
    result = worker._digest(repo)
    assert result == "(no rejected-proposal history available)"


def _case_ledger_ops_git_mv(monkeypatch, tmp_path):
    from self_learn import ledger_ops
    from support import init_repo

    repo = tmp_path / "repo"
    init_repo(repo)
    monkeypatch.setattr(procs, "run_bounded", _always_bounded_timeout)
    with pytest.raises(ledger_ops.LedgerOpsError) as excinfo:
        ledger_ops._git_mv(repo, repo / "a.txt", repo / "b.txt")
    assert "did not finish" in str(excinfo.value)


def _case_hosts_capture_host_path(monkeypatch, tmp_path):
    # FW-162: a capture's git calls time out -> the path comes back
    # unchanged, never a BoundedTimeout out of the miner's landing loop
    # (which holds the ledger lock).
    from self_learn import hosts
    from support import git, make_env

    env = make_env(tmp_path)  # a registered project host
    wt = tmp_path / "wt"
    git(env.host, "worktree", "add", "-q", str(wt), "-b", "wt")
    # positive control: with git answering, the worktree maps to its host
    assert hosts.capture_host_path(env.ledger, wt) == env.host.resolve()
    calls: list[list[str]] = []

    def timing_out(argv, *, timeout, **kwargs):
        calls.append(list(argv))
        raise procs.BoundedTimeout(list(argv), timeout)

    monkeypatch.setattr(procs, "run_bounded", timing_out)
    assert hosts.capture_host_path(env.ledger, wt) == wt
    assert calls and all(c[0] == "git" for c in calls)  # the timeout was really hit


_BOUNDED_TIMEOUT_CASES = [
    pytest.param(_case_validate_ere, id="hook_compiler.validate_ere"),
    pytest.param(_case_replay_examples, id="hook_compiler.replay_examples"),
    pytest.param(_case_hosts_init_git_init_timeout, id="hosts._init_for_registration:git-init"),
    pytest.param(_case_hosts_init_git_commit_timeout, id="hosts._init_for_registration:git-commit"),
    pytest.param(_case_show_lifecycle, id="verbs._show_lifecycle"),
    pytest.param(_case_worker_digest, id="worker._digest"),
    pytest.param(_case_ledger_ops_git_mv, id="ledger_ops._git_mv"),
    pytest.param(_case_hosts_capture_host_path, id="hosts.capture_host_path"),
]


@pytest.mark.parametrize("case", _BOUNDED_TIMEOUT_CASES)
def test_bounded_timeout_fallback_at_each_migrated_call_site(case, monkeypatch, tmp_path):
    case(monkeypatch, tmp_path)


# ================================================== M-G fold r1 MAJOR 2


def test_lock_invariant_walker_flags_a_planted_unlocked_git_mv(tmp_path):
    """`test_lock_invariant.py`'s `_git_primitive` was blind to `git mv`
    once `ledger_ops._git_mv` replaced `_git_ok(repo, "mv", ...)` — its
    callee has no constant subcommand argument (the OLD shape
    `_git_ok(repo, "mv", ...)` matched on `args[1] == "mv"`; `_git_mv`'s
    args are `(home, src, dest)`, no string literal anywhere). Fixed
    there with the minimal, gate-authorized edit: recognize the callee
    NAME `_git_mv` directly as `git mv`, nothing else in that file
    touched (another lane widened a different part of the same walker).

    Proven HERE, not by adding to that file's own diff: plant an
    unlocked call to the (module-private, name-only) `_git_mv` primitive
    into a COPY of `ledger_ops.py` — same "plant into a COPY, assert the
    walker flags it" discipline `test_lock_invariant.py`'s OWN
    `test_it_catches_a_planted_violation` uses — and assert the fixpoint
    flags it. A `_git_mv`-named function whose only body is a call to
    something that isn't `ledger_ops._git_mv` would NOT trip this
    (`_git_primitive` matches by literal callee name, not by target
    resolution), so this is a real exercise of the fix, not a tautology."""
    import shutil

    import test_lock_invariant as tli

    sandbox = tmp_path / "src" / "self_learn"
    shutil.copytree(tli.SRC, sandbox)
    planted = (
        "\n\ndef _planted_git_mv_violation(home, src, dest):\n"
        "    _git_mv(home, src, dest)\n"
    )
    (sandbox / "ledger_ops.py").write_text(
        (sandbox / "ledger_ops.py").read_text(encoding="utf-8") + planted,
        encoding="utf-8",
    )
    requires = tli._Analysis(sandbox).requires_lock()
    assert "ledger_ops._planted_git_mv_violation" in requires, (
        "the walker did not flag a planted unlocked _git_mv call — it is "
        "blind to the exact primitive it was just taught to recognize"
    )


def test_windows_group_exemption_covers_only_the_backend_popen_with_creationflags(tmp_path):
    """S-183: the exemption follows `_popen` in the Windows backend
    and nothing else: not a Popen there without `creationflags=`, not one
    whose flags are a constant instead of `_popen`'s parameter, not one in a
    helper nested inside `_popen`, not another function of that module, not a
    `_popen` nested in another function, not another module's."""
    flagged = "def _popen(argv, flags):\n    return subprocess.Popen(argv, creationflags=flags)\n"
    bare = "def _popen(argv, flags):\n    return subprocess.Popen(argv)\n"
    constant = "def _popen(argv, flags):\n    return subprocess.Popen(argv, creationflags=0)\n"
    local = "def _popen(argv, flags):\n    other = 0\n    return subprocess.Popen(argv, creationflags=other)\n"
    wrong = "def _popen(argv, flags, stdin):\n    return subprocess.Popen(argv, creationflags=stdin)\n"
    masked = "def _popen(argv, flags):\n    return subprocess.Popen(argv, creationflags=flags & 1)\n"
    inner = ("def _popen(argv, flags):\n    def helper():\n"
             "        return subprocess.Popen(argv, creationflags=flags)\n    return helper()\n")
    other = "def other(argv, flags):\n    return subprocess.Popen(argv, creationflags=flags)\n"
    nested = ("def outer():\n    def _popen(argv, flags):\n"
              "        return subprocess.Popen(argv, creationflags=flags)\n")
    backend = tmp_path / "primitives"
    backend.mkdir()
    module = backend / "_procs_windows.py"
    (tmp_path / "elsewhere.py").write_text("import subprocess\n" + flagged, encoding="utf-8")
    rel = str(Path("primitives") / "_procs_windows.py")
    elsewhere = Violation("elsewhere.py", 3, "popen-no-new-session")
    module.write_text("import subprocess\n" + flagged + other + nested, encoding="utf-8")
    assert scan(tmp_path) == [elsewhere, Violation(rel, 5, "popen-no-new-session"),
                              Violation(rel, 8, "popen-no-new-session")]
    for body, line in ((bare, 3), (constant, 3), (local, 4), (inner, 4), (wrong, 3), (masked, 3)):
        module.write_text("import subprocess\n" + body, encoding="utf-8")
        assert scan(tmp_path) == [elsewhere, Violation(rel, line, "popen-no-new-session")], body


def test_windows_attention_exemption_covers_only_its_start(tmp_path, source_violations, source_sites):
    """S-190: the second owner of the flags exemption is
    `attention_windows._start` and nothing else: not another function of that
    module, not a `_start` in another module, not a `_start` that passes a
    constant, not one nested elsewhere; and `_popen` named in that module is
    not exempt there (the pairs are exact). Red control first: the real module
    carries exactly one Popen, in `_start`, and it is not flagged."""
    real = [v for v in source_violations if v.path.replace("\\", "/") == "attention_windows.py"]
    assert real == []
    sites = [s for s in source_sites if s.path.replace("\\", "/") == "attention_windows.py"]
    assert [s.kind for s in sites] == ["Popen"]
    flagged = "def _start(argv, *, flags, cwd):\n    return subprocess.Popen(argv, creationflags=flags)\n"
    constant = "def _start(argv, *, flags, cwd):\n    return subprocess.Popen(argv, creationflags=16)\n"
    other = "def launch(argv, flags):\n    return subprocess.Popen(argv, creationflags=flags)\n"
    popen = "def _popen(argv, flags):\n    return subprocess.Popen(argv, creationflags=flags)\n"
    (tmp_path / "attention_windows.py").write_text("import subprocess\n" + flagged, encoding="utf-8")
    (tmp_path / "attention.py").write_text("import subprocess\n" + flagged, encoding="utf-8")
    assert scan(tmp_path) == [Violation("attention.py", 3, "popen-no-new-session")]
    for body in (constant, other, popen):
        (tmp_path / "attention_windows.py").write_text("import subprocess\n" + body, encoding="utf-8")
        assert scan(tmp_path) == [Violation("attention.py", 3, "popen-no-new-session"),
                                  Violation("attention_windows.py", 3, "popen-no-new-session")], body


def test_windows_detached_launch_passes_a_new_process_group():
    """S-183: `_popen` forwards whatever flags it is given, so the
    group is checked where the detached launch chooses them: `_DETACHED_FLAGS`
    includes `CREATE_NEW_PROCESS_GROUP`, and every flags argument
    `spawn_detached` hands its launch is built from `_DETACHED_FLAGS`. (The
    doctor's trial child is suspended and never runs, so it needs no group.)"""
    tree = ast.parse((SRC / "primitives" / "_procs_windows.py").read_text(encoding="utf-8"))
    assert _detached_group_violations(tree) == []


def _or_of_names(node):
    """The leaves of *node* when it is a name, an attribute, or an ``|`` of
    them (the only forms that cannot clear a bit); otherwise ``None``."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        left, right = _or_of_names(node.left), _or_of_names(node.right)
        return None if left is None or right is None else left + right
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.Attribute):
        return [node.attr]
    return None


def _detached_group_violations(tree):
    problems = []
    assigned = [node.value for node in tree.body if isinstance(node, ast.Assign)
                and [ast.unparse(t) for t in node.targets] == ["_DETACHED_FLAGS"]]
    leaves = _or_of_names(assigned[0]) if len(assigned) == 1 else None
    if leaves is None or "CREATE_NEW_PROCESS_GROUP" not in leaves:
        problems.append("_DETACHED_FLAGS is not an | of flags that includes CREATE_NEW_PROCESS_GROUP")
    spawn = [fn for fn in tree.body if isinstance(fn, ast.FunctionDef) and fn.name == "spawn_detached"]
    launches = [call for fn in spawn for call in ast.walk(fn)
                if isinstance(call, ast.Call) and ast.unparse(call.func) == "launch"]
    if not launches:
        problems.append("spawn_detached makes no launch")
    for call in launches:
        given = _or_of_names(call.args[0]) if len(call.args) == 1 and not call.keywords else None
        if given is None or "_DETACHED_FLAGS" not in given:
            problems.append(f"launch at line {call.lineno} is not given _DETACHED_FLAGS (alone or with |)")
    return problems


def test_detached_group_check_catches_a_missing_group():
    """The red controls for the check above, on edited copies of the real
    backend: the group taken out of `_DETACHED_FLAGS`, or masked out there; one
    launch given other flags, or `_DETACHED_FLAGS` with the group bit cleared
    or toggled."""
    source = (SRC / "primitives" / "_procs_windows.py").read_text(encoding="utf-8")
    group = "_DETACHED_FLAGS = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW"
    plain = "proc, broke_away = launch(_DETACHED_FLAGS), False"
    assert source.count(group) == 1 and source.count(plain) == 1
    flag_problem = ["_DETACHED_FLAGS is not an | of flags that includes CREATE_NEW_PROCESS_GROUP"]
    for edited in ("_DETACHED_FLAGS = subprocess.CREATE_NO_WINDOW",
                   group + " & ~subprocess.CREATE_NEW_PROCESS_GROUP"):
        assert _detached_group_violations(ast.parse(source.replace(group, edited))) == flag_problem, edited
    for edited in ("launch(subprocess.CREATE_NO_WINDOW)",
                   "launch(_DETACHED_FLAGS & ~subprocess.CREATE_NEW_PROCESS_GROUP)",
                   "launch(_DETACHED_FLAGS ^ subprocess.CREATE_NEW_PROCESS_GROUP)"):
        found = _detached_group_violations(ast.parse(source.replace(plain, f"proc, broke_away = {edited}, False")))
        assert len(found) == 1 and "is not given _DETACHED_FLAGS" in found[0], (edited, found)


def test_sender_index_rebuild_uses_bounded_child(tmp_path, monkeypatch):
    from self_learn import reads

    calls = []

    from threading import Event

    def hangs(argv, *, timeout, env, cancel):
        calls.append((argv, timeout, env))
        raise subprocess.TimeoutExpired(argv, timeout)

    monkeypatch.setattr(procs, "run_bounded", hangs)
    monkeypatch.setenv("SELF_LEARN_TRANSCRIPT_ROOTS", str(tmp_path / "sessions"))
    assert reads._run_warm(tmp_path, Event()) == "stopped after 180s"
    [(argv, seconds, env)] = calls
    assert argv == [sys.executable, "-m", "self_learn.cli", "provenance", "warm", "--json"]
    assert seconds == 180 and env == dict(os.environ, SELF_LEARN_HOME=str(tmp_path))
