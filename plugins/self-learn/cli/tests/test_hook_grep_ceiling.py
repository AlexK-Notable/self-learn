"""The guard pattern that previously consumed gigabytes is refused."""
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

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
    real_grep = shutil.which("grep")
    seen = tmp_path / "limits"
    shim = tmp_path / "grep"
    shim.write_text(
        '#!/usr/bin/env bash\n'
        'ulimit -Sd >> "$GREP_LIMIT_LOG"\n'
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

        if mode == "deny":
            # Lower only the caller's soft limit, so the wrapper could raise
            # it back to 128 MiB if it stopped checking the inherited value.
            seen.write_text("")
            inherited = subprocess.run(
                ["bash", "-c", 'ulimit -Sd 65536 && exec "$@"', "guard-limit", str(path)],
                input=json.dumps(example), text=True, capture_output=True, timeout=5,
            )
            assert (inherited.returncode, inherited.stdout, inherited.stderr) == (
                result.returncode, result.stdout, result.stderr,
            )
            assert seen.read_text().splitlines() == ["65536"] * count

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


@pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("grep"),
                    reason="checks Bash validation with a translated grep diagnostic")
def test_validation_does_not_inherit_language(monkeypatch, tmp_path):
    real_grep = shutil.which("grep")
    shim = tmp_path / "grep"
    shim.write_text(
        '#!/usr/bin/env bash\n'
        'if [[ "$1" == -qE && "$3" == "language-test" ]]; then\n'
        '    if [[ ${LANGUAGE:-} == de ]]; then\n'
        "        printf '%s\\n' 'grep: Hauptspeicher erschöpft' >&2\n"
        '    else\n'
        "        printf '%s\\n' 'grep: Memory exhausted' >&2\n"
        '    fi\n'
        '    exit 2\n'
        'fi\n'
        f'exec {shlex.quote(real_grep)} "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("LANGUAGE", "de")
    assert hook_compiler.validate_ere("language-test") == MEMORY_REFUSAL


@pytest.mark.skipif(not sys.platform.startswith("linux") or
                    any(not shutil.which(tool) for tool in ("bash", "grep", "jq")),
                    reason="checks Linux Bash guards and the GNU grep data limit")
@pytest.mark.parametrize("archive_mib", [None, 122, 126, 230, 512],
                         ids=["refused-limit", "archive-122", "archive-126",
                              "archive-230", "archive-512"])
def test_guards_keep_their_decisions_without_a_limit_or_with_a_large_archive(
        archive_mib, monkeypatch, tmp_path):
    prefix = []
    pattern, matched = r"^blocked$", "blocked"
    if archive_mib is None:
        monkeypatch.setenv("BASH_FUNC_ulimit%%",
                           '() { if [[ "$#" -eq 1 ]]; then builtin ulimit "$@"; else return 1; fi; }')
    else:
        locale_dir = Path("/usr/lib/locale")
        if not locale_dir.is_dir() or any(
                not shutil.which(tool) for tool in ("unshare", "mount", "localedef")):
            pytest.skip("requires glibc and unshare/mount/localedef")
        private_locales = tmp_path / locale_dir.relative_to("/")
        private_locales.mkdir(parents=True)
        built = subprocess.run(
            ["localedef", f"--prefix={tmp_path}", "-i", "C", "-f", "UTF-8", "C.UTF-8"],
            capture_output=True, timeout=10,
        )
        if built.returncode:
            pytest.skip(f"cannot build the C.UTF-8 archive: {built.stderr.decode().strip()}")
        archive = private_locales / "locale-archive"
        with archive.open("r+b") as stream:
            stream.truncate(archive_mib * 1024**2)
        # Hide the host's C.utf8 directory so the locale can load only
        # from the archive. A file-only bind mount leaves a second source.
        prefix = [
            "unshare", "--user", "--map-root-user", "--mount", "bash", "-c",
            'mount --bind "$1" "$2" || exit 125; shift 2; exec "$@"',
            "mount-locales", str(private_locales), str(locale_dir),
        ]
        probe = subprocess.run([*prefix, "true"], capture_output=True, timeout=5)
        if probe.returncode:
            pytest.skip(f"private bind mount unavailable: {probe.stderr.decode().strip()}")
        matched = "x" * 4000
        pattern = f"^{matched}$"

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
        current = hook_compiler.generate_script(rid, "Guard test", ["Edit"], pattern, "m",
                                                mode=mode)
        old, *_ = hook_compiler.earlier_emitter_scripts(current, rid, mode)
        before, after = tmp_path / "before.sh", tmp_path / "after.sh"
        before.write_text(old, encoding="utf-8")
        after.write_text(current, encoding="utf-8")
        assert decide(before, "ordinary") == (0, "", "")
        expected = decide(before, matched)
        assert expected[0] == (2 if mode == "deny" else 0)
        assert f"self-learn {rid}: m" in expected[1] + expected[2]
        assert decide(after, "ordinary") == (0, "", "")
        assert decide(after, matched) == expected

    if archive_mib is None:
        assert hook_compiler.validate_ere(pattern) is None
        assert hook_compiler.matches_empty("^$")
        before.chmod(0o755)
        example = {"tool_name": "Edit", "tool_input": {"file_path": matched}}
        assert hook_compiler.replay_examples(
            before, {"warn": [example]}, {"mode": "warn", "warn_message": "m"}, rid,
        ) == []
    else:
        result = subprocess.run(
            [*prefix, sys.executable, "-c",
             "import sys; from self_learn.hook_compiler import validate_ere\n"
             "for pattern in sys.argv[1:]: print(validate_ere(pattern))",
             "^" + "x" * 2300 + "$", pattern, EXPENSIVE_ERE],
            text=True, capture_output=True, check=True, timeout=10,
        )
        assert result.stderr == ""
        assert result.stdout.splitlines() == ["None", "None", MEMORY_REFUSAL]
