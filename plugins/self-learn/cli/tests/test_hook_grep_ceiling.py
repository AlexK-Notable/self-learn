"""The guard pattern that previously consumed gigabytes is refused."""
import os
import shutil
import subprocess
import sys

import pytest

from self_learn import hook_compiler, hook_rules


EXPENSIVE_ERE = r"^((){100}){100}a$"
MEMORY_REFUSAL = "the pattern needs more memory than a guard may use"


@pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("grep"),
                    reason="checks real GNU grep and POSIX child reaping")
def test_validation_refuses_excess_memory_and_reaps_grep(monkeypatch):
    assert hook_compiler.validate_ere(r"^[[:alpha:]]+$") is None
    children = []
    popen = subprocess.Popen

    def track(argv, **kwargs):
        proc = popen(argv, **kwargs)
        if EXPENSIVE_ERE in argv:
            children.append(proc)
        return proc

    monkeypatch.setattr(subprocess, "Popen", track)
    assert hook_compiler.validate_ere(EXPENSIVE_ERE) == MEMORY_REFUSAL
    assert len(children) == 1
    assert children[0].returncode == 2
    with pytest.raises(ProcessLookupError):
        os.kill(children[0].pid, 0)


def test_native_evaluator_refuses_the_same_expansion():
    assert hook_rules.compile_pattern(r"^[[:alpha:]]+$").search("abc")
    with pytest.raises(hook_rules.RuleError, match="compiling it takes more"):
        hook_rules.compile_pattern(EXPENSIVE_ERE)


@pytest.mark.skipif(not sys.platform.startswith("linux") or
                    any(not shutil.which(tool) for tool in ("bash", "grep", "jq")),
                    reason="checks the limit inherited by Bash guard processes")
def test_empty_check_and_guard_processes_inherit_the_same_ceiling(monkeypatch, tmp_path):
    import json
    import shlex

    real_grep = shutil.which("grep")
    seen = tmp_path / "limits"
    shim = tmp_path / "grep"
    shim.write_text(
        '#!/usr/bin/env bash\n'
        'ulimit -Sv >> "$GREP_LIMIT_LOG"\n'
        f'exec {shlex.quote(real_grep)} "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("GREP_LIMIT_LOG", str(seen))
    expected = str(hook_compiler.GREP_MEMORY_KIB)
    assert hook_compiler.matches_empty(r"^$")
    assert seen.read_text().splitlines() == [expected, expected]

    rid = "lrn-12345678"
    example = {"tool_name": "Edit", "tool_input": {"file_path": "blocked"}}
    for mode, rc, count in (("deny", 2, 3), ("warn", 0, 2)):
        script = hook_compiler.generate_script(rid, "Guard test", ["Edit"], "^blocked$", "m",
                                              mode=mode)
        path = tmp_path / "guard.sh"
        path.write_text(script, encoding="utf-8")
        path.chmod(0o755)
        seen.write_text("")
        result = subprocess.run([str(path)], input=json.dumps(example), text=True,
                                capture_output=True, timeout=5)
        assert result.returncode == rc
        assert f"self-learn {rid}: m" in result.stdout + result.stderr
        assert seen.read_text().splitlines() == [expected] * count

        uncapped, *_ = hook_compiler.earlier_emitter_scripts(script, rid, mode)
        path.write_text(uncapped, encoding="utf-8")
        seen.write_text("")
        assert hook_compiler.replay_examples(path, {mode: [example]}, {"mode": mode,
                                             "warn_message": "m"}, rid) == []
        assert seen.read_text().splitlines() == [expected] * count
