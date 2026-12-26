"""The guard pattern that previously consumed gigabytes is refused."""
import json
import os
from pathlib import Path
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
    import shlex

    real_grep = shutil.which("grep")
    seen = tmp_path / "limits"
    shim = tmp_path / "grep"
    shim.write_text(
        '#!/usr/bin/env bash\n'
        '[[ "$1" == -qx ]] || ulimit -Sv >> "$GREP_LIMIT_LOG"\n'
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


@pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("grep"),
                    reason="checks GNU grep's real allocation diagnostic")
def test_validation_names_memory_exhaustion_for_either_grep_spelling():
    assert hook_compiler.validate_ere(r"((a|b){1,150}c){1,150}d") == MEMORY_REFUSAL


@pytest.mark.skipif(not sys.platform.startswith("linux") or
                    any(not shutil.which(tool) for tool in ("bash", "grep", "jq")),
                    reason="checks Bash guards with an unusable address-space ceiling")
@pytest.mark.parametrize("fallback", ["refused-limit", "grep-startup", "large-locale-archive"])
def test_guards_match_the_previous_emitter_when_grep_cannot_start(
        fallback, monkeypatch, tmp_path):
    prefix = []
    if fallback == "refused-limit":
        monkeypatch.setenv("BASH_FUNC_ulimit%%",
                           '() { if [[ "$#" -eq 1 ]]; then builtin ulimit "$@"; else return 1; fi; }')
    elif fallback == "grep-startup":
        cc = shutil.which("cc")
        if cc is None:
            pytest.skip("requires a C compiler for the large-address-space grep launcher")
        real_grep = shutil.which("grep")
        # The loader must reserve the BSS segment before reaching main.
        # The same launcher works without the ceiling and executes real grep.
        source = (
            "#include <unistd.h>\n"
            "char startup_reservation[160 * 1024 * 1024];\n"
            f"int main(int argc, char **argv) {{ execv({json.dumps(real_grep)}, argv); return 127; }}"
        )
        subprocess.run([cc, "-x", "c", "-o", str(tmp_path / "grep"), "-"],
                       input=source, text=True, capture_output=True, check=True, timeout=10)
        monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    else:
        archive = Path("/usr/lib/locale/locale-archive")
        if not archive.is_file() or any(
                not shutil.which(tool) for tool in ("unshare", "mount", "localedef")):
            pytest.skip("requires a glibc locale archive and unshare/mount/localedef")
        padded = tmp_path / archive.relative_to("/")
        padded.parent.mkdir(parents=True)
        # Some hosts keep C.UTF-8 outside the archive. Make Bash actually
        # map the padded archive when the guard switches from C to C.UTF-8.
        built = subprocess.run(
            ["localedef", f"--prefix={tmp_path}", "-i", "C", "-f", "UTF-8", "C.UTF-8"],
            capture_output=True, timeout=10,
        )
        if built.returncode:
            pytest.skip(f"cannot build the C.UTF-8 archive: {built.stderr.decode().strip()}")
        with padded.open("ab") as stream:
            stream.truncate(230 * 1024**2)
        prefix = [
            "unshare", "--user", "--map-root-user", "--mount", "bash", "-c",
            'mount --bind "$1" "$2" || exit 125; shift 2; exec "$@"',
            "mount-locale-archive", str(padded), str(archive),
        ]
        # Verify the mount is usable before running the guards in that namespace.
        probe = subprocess.run([*prefix, "true"], capture_output=True, timeout=5)
        if probe.returncode:
            pytest.skip(f"private bind mount unavailable: {probe.stderr.decode().strip()}")
    monkeypatch.setenv("LANG", "C")
    monkeypatch.delenv("LC_ALL", raising=False)
    monkeypatch.delenv("LC_CTYPE", raising=False)
    rid = "lrn-12345678"

    def decide(path, value):
        example = {"tool_name": "Edit", "tool_input": {"file_path": value}}
        proc = subprocess.run([*prefix, "bash", str(path)], input=json.dumps(example),
                              text=True, capture_output=True, timeout=5)
        return proc.returncode, proc.stdout, proc.stderr

    for mode in ("deny", "warn"):
        current = hook_compiler.generate_script(rid, "Guard test", ["Edit"], "^blocked$", "m",
                                                mode=mode)
        old, *_ = hook_compiler.earlier_emitter_scripts(current, rid, mode)
        before, after = tmp_path / "before.sh", tmp_path / "after.sh"
        before.write_text(old, encoding="utf-8")
        after.write_text(current, encoding="utf-8")
        assert decide(before, "ordinary") == (0, "", "")
        expected = decide(before, "blocked")
        assert expected[0] == (2 if mode == "deny" else 0)
        assert f"self-learn {rid}: m" in expected[1] + expected[2]
        assert decide(after, "ordinary") == (0, "", "")
        assert decide(after, "blocked") == expected

    if not prefix:
        assert hook_compiler.validate_ere("^blocked$") is None
        assert hook_compiler.matches_empty("^$")
        before.chmod(0o755)
        example = {"tool_name": "Edit", "tool_input": {"file_path": "blocked"}}
        assert hook_compiler.replay_examples(
            before, {"warn": [example]}, {"mode": "warn", "warn_message": "m"}, rid,
        ) == []
