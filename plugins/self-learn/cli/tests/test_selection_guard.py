"""The selection guard CI loads into its Windows and UI runs.

`_test_selection_guard.py` (package root) fails a run with
`--selection-guard` when a test skips for a reason off the accepted list in
`test-skip-reasons.toml`, when a test file named on the command line runs
none of its tests, or when no test runs. Each case runs a small scratch suite in a child pytest.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path

import pytest
from ruamel.yaml import YAML

CLI = Path(__file__).resolve().parents[1]
PLUGIN = CLI.parent
REASONS = CLI / "test-skip-reasons.toml"
WORKFLOWS = PLUGIN.parents[1] / ".github" / "workflows"

PLATFORM = "Linux widget contract"  # accepted in each run through --selection-guard-accept
SUITE = {
    "test_a.py": f"""
        import pytest

        def test_runs():
            pass

        @pytest.mark.skipif(True, reason={PLATFORM!r})
        def test_other_platform():
            pass
    """,
}


def _run(tmp_path, files, *args, guard=True, accept=(PLATFORM,)):
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    for name, body in files.items():
        (tmp_path / name).write_text(textwrap.dedent(body), encoding="utf-8")
    argv = [sys.executable, "-m", "pytest", "-p", "_test_selection_guard", "-p", "no:cacheprovider", "-q"]
    if guard:
        argv.append("--selection-guard")
    argv += [f"--selection-guard-accept={reason}" for reason in accept]
    env = dict(os.environ, PYTHONPATH=str(CLI))
    proc = subprocess.run([*argv, *args], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    return proc.returncode, proc.stdout + proc.stderr


def _tail(out):
    """The guard's section: the last lines before pytest's own stats line."""
    return out[out.index("selection guard ="):]


def test_a_run_with_only_accepted_skips_passes_and_says_so(tmp_path):
    code, out = _run(tmp_path, SUITE)
    assert code == 0, out
    assert "1 test(s) ran in 1 file(s); skipped for accepted reasons: 1 'Linux widget contract'" in _tail(out)
    assert "selection guard passed" in _tail(out)


def test_a_skip_for_any_other_reason_fails_the_run_and_names_the_test(tmp_path):
    files = dict(SUITE, **{"test_b.py": """
        import pytest

        def test_runs():
            pass

        def test_needs_a_tool():
            pytest.skip("jq not on PATH")

        @pytest.mark.xfail(reason="flaky on this machine")
        def test_expected_to_fail():
            assert False
    """})
    code, out = _run(tmp_path, files)
    assert code == 1, out
    tail = _tail(out)
    assert "2 test(s) skipped for a reason not on the accepted list" in tail
    assert "test_b.py::test_needs_a_tool  -- 'jq not on PATH'" in tail
    assert "test_b.py::test_expected_to_fail  -- 'flaky on this machine'" in tail
    assert "test_other_platform" not in tail  # its reason is accepted
    assert "selection guard FAILED" in tail
    # Control: the same suite, guard loaded but not switched on, passes.
    assert _run(tmp_path, files, guard=False)[0] == 0


def test_a_module_skipped_at_collection_for_another_reason_fails(tmp_path):
    files = dict(SUITE, **{"test_c.py": """
        import pytest
        pytest.skip("no winreg here", allow_module_level=True)
    """})
    code, out = _run(tmp_path, files)
    assert code == 1, out
    assert "test_c.py  -- 'no winreg here'" in _tail(out)


def test_a_named_file_that_runs_none_of_its_tests_fails_even_for_accepted_reasons(tmp_path):
    files = dict(SUITE, **{"test_d.py": f"""
        import pytest

        pytestmark = pytest.mark.skipif(True, reason={PLATFORM!r})

        def test_one():
            pass

        def test_two():
            pass
    """})
    code, out = _run(tmp_path, files, "test_a.py", "test_d.py::test_one", "test_d.py::test_two")
    assert code == 1, out
    tail = _tail(out)
    assert re.search(r"1 test file\(s\) named on the command line ran none of their tests:\n\s+test_d\.py\n", tail), tail
    assert "test_a.py" not in tail.split("ran none")[1]
    # A file found by searching the folder may hold only the other platform's tests.
    code, out = _run(tmp_path, files)
    assert code == 0, out
    assert "selection guard passed" in _tail(out)


def test_a_run_where_no_test_ran_fails(tmp_path):
    code, out = _run(tmp_path, SUITE, "-k", "other_platform")
    assert code == 1, out
    assert "no test ran" in _tail(out)


def test_a_failing_test_still_counts_as_run_and_keeps_its_exit_code(tmp_path):
    files = {"test_e.py": "def test_fails():\n    assert False\n"}
    code, out = _run(tmp_path, files)
    assert code == 1, out
    assert "selection guard passed" in _tail(out)


def test_under_xdist_the_controller_judges_once(tmp_path):
    pytest.importorskip("xdist")
    files = dict(SUITE, **{"test_b.py": "import pytest\n\ndef test_x():\n    pytest.skip('jq not on PATH')\n"})
    code, out = _run(tmp_path, files, "-n", "2")
    assert code == 1, out
    assert out.count("selection guard FAILED") == 1, out
    assert "test_b.py::test_x  -- 'jq not on PATH'" in _tail(out)


def test_each_listed_reason_is_one_a_test_gives():
    """The list stays short and current: a reason no test gives any more is
    removed, so the guard never accepts a skip nothing should make."""
    data = tomllib.loads(REASONS.read_text(encoding="utf-8"))
    assert set(data) == {"windows", "linux"}
    # The shared platform marks (`_test_platform.py`) hold the reasons of the
    # tests that carry them, so that module counts as a place a test gives one.
    files = [path for package in ("cli", "ui") for path in (PLUGIN / package / "tests").rglob("test_*.py")]
    files.append(PLUGIN / "cli" / "_test_platform.py")
    sources = "\n".join(path.read_text(encoding="utf-8", errors="replace") for path in files)
    for platform, table in data.items():
        reasons = table["reasons"]
        assert reasons and len(reasons) == len(set(reasons)), platform
        stale = [r for r in reasons if repr(r) not in sources and f'"{r}"' not in sources]
        assert not stale, f"[{platform}] reasons no test gives: {stale}"


def test_no_ci_job_is_green_while_one_of_its_steps_failed():
    """`continue-on-error` lets a job report success over failed tests: the
    Linux suite failed on 25 of 27 master runs in November 2026 behind green
    runs, and the full Windows run reported success with 912 failures."""
    parts = {}
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        for job, body in YAML(typ="safe").load(path.read_text(encoding="utf-8"))["jobs"].items():
            parts[f"{path.name}: {job}"] = body
            for number, step in enumerate(body["steps"], 1):
                parts[f"{path.name}: {job}, step {step.get('name', number)}"] = step
    assert "ci.yml: linux-cli, step Run CLI test suite" in parts  # control: the steps were read
    assert [name for name, part in parts.items() if "continue-on-error" in part] == []
