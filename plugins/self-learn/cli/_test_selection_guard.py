"""Fail a pytest run whose tests did not really run (CI's selection guard).

Load it with ``-p _test_selection_guard`` and switch it on with
``--selection-guard``. ``python -m pytest`` run from this folder finds it on
``sys.path``; the UI package has a ``_test_selection_guard.py`` of its own
that loads this one. Loaded but not switched on, it does nothing.

Switched on, the run fails, after every test has run and reported, when:

- a test was skipped (or xfailed) for a reason that is not on this
  platform's list in ``test-skip-reasons.toml`` beside this file, or given
  for this run with ``--selection-guard-accept REASON``;
- a test file named on the command line ran none of its tests (a file
  found by searching a folder may hold only the other platform's tests); or
- no test ran at all.

It replaces the lists of exact test names and counts the CI workflow used to
keep: adding a test never turns CI red, and a test that skips silently still
does. Reasons are compared exactly, as pytest reports them (the text after
``Skipped: ``). Under pytest-xdist it judges on the controller, from the
reports the workers send back.
"""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path

import pytest

REASONS_FILE = Path(__file__).with_name("test-skip-reasons.toml")
PLATFORMS = {"win32": "windows", "linux": "linux"}
_SHOWN = 40


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("selection guard")
    group.addoption(
        "--selection-guard", action="store_true", default=False,
        help="fail the run if a test skipped for a reason not on the accepted list, "
             "if a test file ran none of its tests, or if no test ran",
    )
    group.addoption(
        "--selection-guard-accept", action="append", default=[], metavar="REASON",
        help="also accept this skip reason, for this run only (repeatable)",
    )


def pytest_configure(config: pytest.Config) -> None:
    if config.getoption("selection_guard") and not hasattr(config, "workerinput"):
        accepted = accepted_reasons() | frozenset(config.getoption("selection_guard_accept"))
        guard = SelectionGuard(accepted, config.rootpath, named_files(config))
        config.pluginmanager.register(guard, "selection-guard")


def named_files(config: pytest.Config) -> frozenset[Path]:
    """The test files the command line names, with or without a test id."""
    here = config.invocation_params.dir
    paths = ((here / arg.split("::", 1)[0]).resolve() for arg in config.args)
    return frozenset(path for path in paths if path.is_file())


def accepted_reasons(platform: str = sys.platform, path: Path = REASONS_FILE) -> frozenset[str]:
    """The skip reasons this platform accepts, from the list beside this file."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    key = PLATFORMS.get(platform)
    if key is None or key not in data:
        raise pytest.UsageError(f"selection guard: {path.name} has no list for platform {platform!r}")
    reasons = data[key].get("reasons")
    if not isinstance(reasons, list) or not all(isinstance(r, str) and r for r in reasons):
        raise pytest.UsageError(f"selection guard: [{key}] reasons in {path.name} must be a list of text")
    return frozenset(reasons)


def skip_reason(report: pytest.TestReport | pytest.CollectReport) -> str:
    """The reason a skipped or xfailed report gives, without pytest's prefix."""
    wasxfail = getattr(report, "wasxfail", None)
    if wasxfail is not None:
        return wasxfail.removeprefix("reason: ")
    longrepr = report.longrepr
    reason = longrepr[2] if isinstance(longrepr, tuple) else str(longrepr)
    return "" if reason == "Skipped" else reason.removeprefix("Skipped: ")


class SelectionGuard:
    def __init__(self, accepted: frozenset[str], root: Path, named: frozenset[Path] = frozenset()) -> None:
        self.accepted = accepted
        self.root = root
        self.named = named  # resolved paths
        self.ran: dict[str, int] = {}  # test file -> how many of its tests ran
        self.skipped: dict[str, int] = {}  # accepted reason -> how many skipped for it
        self.refused: list[tuple[str, str]] = []  # (node id, reason)
        self.lines: list[str] = []
        self.failed = False

    def _skip(self, nodeid: str, reason: str) -> None:
        if reason in self.accepted:
            self.skipped[reason] = self.skipped.get(reason, 0) + 1
        else:
            self.refused.append((nodeid, reason))

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.skipped:  # a module-level pytest.skip()
            self._skip(report.nodeid, skip_reason(report))

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        path = report.nodeid.split("::", 1)[0]
        self.ran.setdefault(path, 0)
        if report.skipped:
            self._skip(report.nodeid, skip_reason(report))
        elif report.when == "call":
            self.ran[path] += 1

    def judge(self) -> None:
        problems = []
        if self.refused:
            problems.append(f"{len(self.refused)} test(s) skipped for a reason not on the accepted list "
                            f"({REASONS_FILE.name}, or --selection-guard-accept):")
            problems += [f"  {nodeid}  -- {reason!r}" for nodeid, reason in self.refused[:_SHOWN]]
            if len(self.refused) > _SHOWN:
                problems.append(f"  ... and {len(self.refused) - _SHOWN} more")
        ran_in: dict[Path, int] = {}
        for path, ran in self.ran.items():
            resolved = (self.root / path).resolve()
            ran_in[resolved] = ran_in.get(resolved, 0) + ran
        idle = sorted(path for path in self.named if not ran_in.get(path))
        if idle:
            problems.append(f"{len(idle)} test file(s) named on the command line ran none of their tests:")
            problems += [f"  {os.path.relpath(path, self.root)}" for path in idle]
        ran = sum(self.ran.values())
        if not ran:
            problems.append("no test ran")
        accepted = ", ".join(f"{n} {r!r}" for r, n in sorted(self.skipped.items()))
        self.lines = [f"{ran} test(s) ran in {len(self.ran)} file(s); "
                      f"skipped for accepted reasons: {accepted or 'none'}"]
        self.failed = bool(problems)
        if self.failed:
            self.lines += [*problems, "selection guard FAILED (the lines above say why)"]
        else:
            self.lines.append("selection guard passed")

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        self.judge()
        if self.failed and session.exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED

    # Outermost wrapper, so these lines come after pytest's short summary.
    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_terminal_summary(self, terminalreporter):
        result = yield
        terminalreporter.section("selection guard", red=self.failed, green=not self.failed)
        for line in self.lines:
            terminalreporter.line(line, red=self.failed and line.startswith("selection guard"))
        return result
