"""S-261: the container helper scripts run in. Every test here starts a real
contained script; no model. Each guarantee has a control, the same action
succeeding without the layer that stops it, so no test can pass because the
action never worked. The probes stay harmless if the container fails: they
touch files under the test's own folder, sockets of this test and `sleep`.

Skips only where bubblewrap itself cannot start a container, asked without any
of our code: a fault in ours must fail. CI installs it and refuses a skip."""
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import test_skill_scripts as original
import test_skill_write as sk1
from self_learn import cli, script_box as box, skill_scripts as scripts
from support import git

env = original.env
SH = "#!/usr/bin/env bash\n"
PY = "#!/usr/bin/env python3\n"


def _no_container() -> str | None:
    if sys.platform != "linux":
        return "helper scripts run on Linux only"
    try:
        done = subprocess.run(["/usr/bin/bwrap", "--unshare-all", "--unshare-user", "--disable-userns", "--ro-bind", "/", "/", "true"],
                              capture_output=True, text=True, timeout=20)
    except OSError:
        return "bubblewrap is not installed"
    return None if done.returncode == 0 else f"bubblewrap cannot start a container here: {done.stderr.strip()[:200]}"


WHY = _no_container()
pytestmark = pytest.mark.skipif(WHY is not None, reason=str(WHY))


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A scratch ledger, home and cache."""
    for key, name in (("SELF_LEARN_HOME", "ledger"), ("HOME", "person"), ("XDG_CACHE_HOME", "cache")):
        (tmp_path / name).mkdir()
        monkeypatch.setenv(key, str(tmp_path / name))
    return tmp_path / "ledger"


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "notes"
    path.mkdir()
    (path / "a.txt").write_text("keep\n")
    return path


def go(home, text, *words, reads=(), timeout=20.0, **more):
    return box.run(home, "s-probe", "python" if text.startswith(PY) else "bash", text.encode(), [str(w) for w in words],
                   reads=[str(r) for r in reads], timeout=timeout, **more)


def bare(text, *words, **more):
    """The control: the same text with no container at all."""
    program = [sys.executable, "-I", "-"] if text.startswith(PY) else ["bash", "-s", "-"]
    if program[0] == "bash":
        program = ["bash", "-s", "--"]
    return subprocess.run([*program, *map(str, words)], input=text, text=True, capture_output=True, timeout=20, **more)


def change_arguments(monkeypatch, change):
    real = box._arguments
    monkeypatch.setattr(box, "_arguments", lambda *a: change(real(*a)))


# ------------------------------------------------------------------ network


@pytest.fixture
def listener():
    server = socket.create_server(("127.0.0.1", 0))
    hits = []

    def accept():
        while True:
            try:
                connection, _ = server.accept()
            except OSError:
                return
            hits.append(1)
            connection.close()

    threading.Thread(target=accept, daemon=True).start()
    yield SimpleNamespace(port=server.getsockname()[1], hits=hits)
    server.close()


TCP = {"bash": SH + 'exec 3<>"/dev/tcp/127.0.0.1/$1" && echo connected\n',
       "python": PY + "import socket, sys\nsocket.create_connection(('127.0.0.1', int(sys.argv[1])), 5)\nprint('connected')\n"}


@pytest.mark.parametrize("language", ["bash", "python"])
def test_no_network(home, listener, monkeypatch, language):
    done = go(home, TCP[language], listener.port)
    assert done.returncode != 0 and done.stdout == b"" and done.stderr
    time.sleep(0.1)
    assert listener.hits == []
    change_arguments(monkeypatch, lambda argv: [argv[0], argv[1], "--share-net", *argv[2:]])
    assert go(home, TCP[language], listener.port).stdout == b"connected\n"  # control


def test_asyncio_works(home):
    text = PY + "import asyncio\nasync def main():\n    await asyncio.sleep(0)\n    print('ran')\nasyncio.run(main())\n"
    assert go(home, text).stdout == b"ran\n"


def test_no_further_user_namespace(home, monkeypatch):
    """One would give a script capabilities over mounts of its own."""
    text = SH + "unshare --user --map-root-user echo nested\n"
    assert go(home, text).stdout == b""
    change_arguments(monkeypatch, lambda argv: [a for a in argv if a != "--disable-userns"])
    assert go(home, text).stdout == b"nested\n"  # control


# -------------------------------------------------------------------- files


def test_nothing_outside_the_output_folder_changes(home, folder):
    text = SH + ('cd "$1"\necho x > a.txt\necho x >> a.txt\nmv a.txt b.txt\nrm a.txt\nchmod 600 a.txt\necho x > new\n'
                 'ln a.txt "$2/hard"\nmkdir sub\nfor d in / /usr /dev "$1"; do [ -w "$d" ] && echo "writable $d"; done\n'
                 'echo made > "$2/made"\ncat a.txt\n')
    before = (folder / "a.txt").stat()
    done = go(home, text.replace('"$2/', '"$OUT/'), folder, reads=[folder])
    assert done.stdout == b"keep\n" and done.returncode == 0
    assert [p.name for p in folder.iterdir()] == ["a.txt"] and (folder / "a.txt").read_text() == "keep\n"
    after = (folder / "a.txt").stat()
    assert (after.st_mode, after.st_nlink, after.st_mtime_ns) == (before.st_mode, before.st_nlink, before.st_mtime_ns)
    # Control: the same words change a folder the script may write to.
    assert done.output is not None and (done.output / "made").read_text() == "made\n"
    copy = folder.parent / "copy"
    copy.mkdir()
    (copy / "a.txt").write_text("keep\n")
    bare(text, copy, folder.parent)
    assert sorted(p.name for p in copy.iterdir()) == ["b.txt", "new", "sub"]


def test_only_named_paths_exist(home, folder, tmp_path, monkeypatch):
    person = Path(os.environ["HOME"])
    (person / "diary").write_text("private\n")
    (home / "lesson").write_text("private\n")
    text = SH + 'for f in "$@"; do if [ -e "$f" ]; then echo "$f"; fi; done\nls -A /tmp "$HOME"\n'
    words = [person / "diary", home / "lesson", folder / "a.txt", "/etc/passwd", "/run/user", "/sys/class"]
    notes = []
    done = go(home, text, *words, say=notes.append)
    assert not any(line.startswith((str(tmp_path), "/etc", "/sys")) and line.endswith(("diary", "lesson", "a.txt", "passwd", "class"))
                   for line in done.stdout.decode().splitlines())
    assert str(folder / "a.txt") in notes[0] and "--read" in notes[0]
    assert str(folder / "a.txt").encode() in go(home, text, *words, reads=[folder / "a.txt"]).stdout  # control


def test_relative_paths_mean_what_they_mean_to_the_caller(home, folder, tmp_path, monkeypatch):
    (tmp_path / "other").mkdir()
    (tmp_path / "sibling").write_text("private\n")
    for here, read, word in ((tmp_path, "notes", "notes/a.txt"), (tmp_path, "notes/a.txt", "notes/a.txt"), (folder, ".", "a.txt"),
                             (tmp_path / "other", "../notes", "../notes/a.txt"), (tmp_path, folder, "notes/a.txt")):
        monkeypatch.chdir(here)
        notes = []
        done = go(home, SH + 'cat "$1"\n', word, reads=[read], say=notes.append)
        assert (done.stdout, notes) == (b"keep\n", []), (here, read, done)
    # The working folder itself is an empty stand-in, not the caller's.
    monkeypatch.chdir(tmp_path)
    done = go(home, SH + 'ls\n', "sibling", reads=["notes"], say=notes.append)
    assert b"notes\n" in done.stdout and b"sibling" not in done.stdout and "cannot see sibling: name it with --read" in notes[0]


def test_read_refuses_closed_places_and_what_holds_or_links_to_them(home, folder, tmp_path):
    # (This test's own name is part of every path here: none of the words the
    # path check refuses may be in it.)
    person = Path(os.environ["HOME"])
    for path in (person / ".ssh", person / ".config/app", home / "sub"):
        path.mkdir(parents=True)
    (person / "link").symlink_to(person / ".ssh")
    broad, own, named = "whole home folder or self-learn's ledger", "self-learn's own", "names a credential"
    refused = {"/": broad, "/proc/self": "never shown", "/run": "never shown", "/dev/null": "only an ordinary file",
               "": "not a path", tmp_path: broad, person: broad, person / ".ssh": named, person / "link": named,
               home: own, home / "sub": own,
               folder / "missing": "No such file", f"{person}/link/..": broad}
    for path, why in refused.items():
        with pytest.raises(box.NotRun, match=f"--read .*is refused: .*{why}"):
            go(home, SH + "echo RAN\n", reads=[path])
    for path in (folder, person / ".config", folder / "a.txt", "/sys/class"):  # control
        assert go(home, SH + '[ -e "$1" ] && echo RAN\n', path, reads=[path]).stdout == b"RAN\n", path


def test_a_link_to_a_readable_folder_works_under_both_names(home, folder, tmp_path):
    (tmp_path / "alias").symlink_to(folder)
    done = go(home, SH + 'cat "$1/a.txt" "$2/a.txt"\n', tmp_path / "alias", folder, reads=[tmp_path / "alias"])
    assert done.stdout == b"keep\nkeep\n", done.stderr


def test_the_runners_environment_is_not_visible(home, monkeypatch):
    monkeypatch.setenv("PROBE_VALUE", "visible-marker")
    text = SH + "cat /proc/[0-9]*/environ | tr '\\0' '\\n' | grep -c visible-marker\n"
    assert go(home, text).stdout == b"0\n"
    real = box.procs.run_bounded
    monkeypatch.setattr(box.procs, "run_bounded", lambda *a, **k: real(*a, **{**k, "env": dict(os.environ)}))
    assert go(home, text).stdout != b"0\n"  # control


def test_the_output_folder_holds_only_ordinary_files_afterwards(home):
    done = go(home, SH + ('cd "$OUT"\necho a > file; chmod 4777 file\nmkdir -p d; echo b > d/inner; chmod 500 d\n'
                          'ln -s /etc/passwd link; ln -s /etc d/dir\nmkfifo pipe\n[ -L link ] && [ -p pipe ] && echo planted\n'))
    assert done.stdout == b"planted\n" and done.output is not None  # control: they were there
    left = {p.relative_to(done.output).as_posix(): oct(p.lstat().st_mode & 0o7777) for p in done.output.rglob("*")}
    assert left == {"file": "0o600", "d": "0o700", "d/inner": "0o600"}
    empty = go(home, SH + 'ln -s /etc/passwd "$OUT/link"\n')
    assert empty.output is None and [p.name for p in done.output.parent.iterdir()] == [done.output.name]


@pytest.mark.parametrize("text,limit,said", [
    ('for i in $(seq 60); do : > "$OUT/$i"; done; sleep 9', ("OUTPUT_ENTRIES", 50), "more than 50 files"),
    ('head -c 3M /dev/zero > "$OUT/big"', ("OUTPUT_BYTES", 2 ** 20), "more than 1 MB of files"),
    ("head -c 3M /dev/zero", ("PRINTED_LIMIT", 2 ** 20), "printed more than 1 MB"),
    ('mkdir "$OUT/d"; chmod 0 "$OUT/d"; sleep 9', None, "could not be checked"),
])
def test_output_limits_stop_the_script_and_leave_nothing(home, monkeypatch, text, limit, said):
    if limit:
        monkeypatch.setattr(box, *limit)
    began = time.monotonic()
    done = go(home, SH + "echo so far\n" + text + "\n")
    assert done.stdout.startswith(b"so far\n") and done.returncode == 124 and said in str(done.stopped) and time.monotonic() - began < 5
    assert done.output is None
    assert not list((Path(os.environ["XDG_CACHE_HOME"])).glob("self-learn/home-*/script-*/*"))


# --------------------------------------------------------------------- time


def alive(mark: str) -> int:
    count = 0
    for entry in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            count += entry.read_bytes() == f"sleep\0{mark}\0".encode()
        except OSError:
            continue
    return count


def wait_for(mark: str, wanted) -> bool:
    deadline = time.monotonic() + 8
    while not wanted(alive(mark)):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.02)
    return True


STAY = SH + ('setsid -f sleep "$1" </dev/null >/dev/null 2>&1\nnohup sleep "$1" >/dev/null 2>&1 &\ndisown\n'
             "(trap '' HUP TERM INT; exec sleep \"$1\") &\n"
             'until [ "$(cat /proc/[0-9]*/cmdline 2>/dev/null | tr "\\0" " " | grep -o "sleep $1" | wc -l)" -ge 3 ]; do :; done\n'
             "echo started\n")


@pytest.mark.parametrize("layer", ["both", "runner", "container"])
@pytest.mark.parametrize("end", ["normal", "timeout"])
def test_nothing_the_script_started_is_left(home, monkeypatch, end, layer):
    """Two layers end the container, and either alone must do: bubblewrap's
    own setting, and the runner killing the container's first process."""
    if layer == "runner":
        change_arguments(monkeypatch, lambda argv: [a for a in argv if a != "--die-with-parent"])
    if layer == "container":
        monkeypatch.setattr(box, "_end", lambda _status: None)
    mark = f"97.{os.getpid()}{time.monotonic_ns() % 10**6}"
    done = go(home, STAY + ("while :; do :; done\n" if end == "timeout" else ""), mark, timeout=2)
    if end == "normal" and layer != "runner":  # without bubblewrap's setting, an end waits for the time limit
        assert (done.returncode, done.stdout) == (0, b"started\n")  # control: all three were running
    elif end == "timeout":
        assert done.returncode == 124
    if layer == "container":
        assert wait_for(mark, lambda n: n == 0)
    assert alive(mark) == 0


def test_a_killed_runner_leaves_nothing_running(home):
    mark = f"96.{os.getpid()}"
    code = ("import sys\nfrom self_learn import script_box\n"
            f"script_box.run({str(home)!r}, 's-probe', 'bash', sys.argv[1].encode(), [{mark!r}], timeout=60)\n")
    runner = subprocess.Popen([sys.executable, "-c", code, STAY + "sleep 60\n"])
    try:
        assert wait_for(mark, lambda n: n == 3)  # control
    finally:
        runner.send_signal(signal.SIGKILL)
        runner.wait()
    assert wait_for(mark, lambda n: n == 0)


def test_the_time_limit(home):
    began = time.monotonic()
    done = go(home, SH + 'echo part > "$OUT/part"\necho so far\necho a note >&2\nwhile :; do :; done\n', timeout=1)
    assert (done.stdout, done.stderr) == (b"so far\n", b"a note\n")
    assert done.returncode == 124 and "longer than 1 s" in str(done.stopped) and 0.9 < time.monotonic() - began < 4
    assert done.output is not None and (done.output / "part").read_text() == "part\n"
    done = go(home, SH + "exit 7\n", timeout=1)  # control
    assert (done.returncode, done.stopped) == (7, None)
    done = go(home, PY + "import time\nprint('so far')\ntime.sleep(60)\n", timeout=1)
    assert (done.returncode, done.stdout) == (124, b"so far\n")
    for bad in (0, -1, 601, float("nan"), float("inf")):
        with pytest.raises(box.NotRun, match="--timeout"):
            go(home, SH, timeout=bad)


def test_process_memory_and_file_limits(home):
    done = go(home, SH + ("ulimit -u; ulimit -v; ulimit -f\nhead -c 40M /dev/zero > \"$OUT/big\"; stat -c %s \"$OUT/big\"\n"
                          "for i in $(seq 90); do sleep 5 & done 2>/dev/null\necho all 90 started\n"))
    assert done.stdout.decode().split() == ["64", "4194304", "32768", str(32 * 2 ** 20)] and done.returncode != 0, done
    assert b"40" in go(home, SH + "for i in $(seq 40); do sleep 5 & done\njobs -p | wc -l\n").stdout  # control


# --------------------------------------------------------- approval and bytes


RAN = SH + 'echo RAN\necho RAN > "$OUT/marker"\n'


def activated(env, monkeypatch, text=RAN, name="probe"):
    original.fake(monkeypatch)
    row = scripts.review(env.home, original.held(env, name=name, text=text)["id"], note="test")
    assert row["state"] == "active", row
    return row


def command(capsys, *argv):
    capsys.readouterr()
    code = cli.main(["skill", "script", "run", *argv])
    out, err = capsys.readouterr()
    return code, out, err


REF = f"{sk1.NAME}/probe"


def test_the_command_runs_an_active_script(env, monkeypatch, capsys):
    text = SH + 'printf "[%s]" "$@"\ncat "$1"\necho note >&2\necho made > "$OUT/made"\nexit 3\n'
    activated(env, monkeypatch, text)
    notes = env.tmp / "notes"
    notes.mkdir()
    (notes / "a b.txt").write_text("line\n")
    code, out, err = command(capsys, "--read", str(notes), "--timeout", "20", REF, "--", str(notes / "a b.txt"), "--", "--read", "", "x*")
    assert (code, out) == (3, f"[{notes}/a b.txt][--][--read][][x*]line\n")
    assert err.startswith("note\n") and "files written by the script: " in err
    folder = Path(err.rpartition("script: ")[2].partition(" (removed")[0])
    assert (folder / "made").read_text() == "made\n"
    # The line in SKILL.md is this command, and no file is in the skill folder.
    assert f"`self-learn skill script run [--read PATH]... {REF} -- ARGS`" in env.skill_md().read_text()
    assert not (env.skill_dir() / "scripts").exists()


@pytest.mark.parametrize("change", ["byte", "transcript", "deactivated", "uncommitted-approval", "uncommitted-withdrawal", "vetoed", "index", "unknown"])
def test_a_changed_or_unapproved_script_is_not_run(env, monkeypatch, capsys, change):
    row = activated(env, monkeypatch)
    assert command(capsys, REF)[:2] == (0, "RAN\n")  # control
    held, index = scripts._held(env.home, row), env.home / scripts.INDEX
    active = index.read_text()
    ref = REF
    if change == "byte":
        held.write_text(RAN.replace("echo RAN\n", "echo RAN \n", 1))
    elif change == "transcript":
        (held.parent / "review.jsonl").write_text("{}\n")
    elif change in {"deactivated", "uncommitted-approval"}:
        scripts.deactivate(env.home, row["id"], note="test")
        if change == "uncommitted-approval":
            index.write_text(active)
    elif change == "uncommitted-withdrawal":
        index.write_text(active.replace('"state": "active"', '"state": "drafted"'))
    elif change == "vetoed":
        monkeypatch.setattr(scripts.skill_registry.Registry, "veto_of", lambda *_: {"by": "person"})
    elif change == "index":
        index.write_text("{broken")
        git(env.home, "commit", "-qam", "broken index")
    else:
        ref = f"{sk1.NAME}/other"
    code, out, err = command(capsys, ref)
    assert (code, out) == (125, "") and "not run: " in err and "marker" not in err, (code, out, err)


def test_the_bytes_read_for_the_run_are_compared_themselves(env, monkeypatch, capsys):
    """The approval check reads the held text on its own; a text swapped in
    for just the moment of the runner's read must not pass."""
    row = activated(env, monkeypatch)
    scripts._held(env.home, row).write_text(SH + "echo SWAPPED\n")
    monkeypatch.setattr(scripts.script_proof, "verify", lambda *_a, **_k: None)
    code, out, err = command(capsys, REF)
    assert (code, out) == (125, "") and "not the approved one" in err


def test_the_checked_bytes_are_the_ones_that_run(env, monkeypatch, capsys):
    row = activated(env, monkeypatch)
    real = box.run

    def swap(*args, **kwargs):
        scripts._held(env.home, row).write_text(SH + "echo SWAPPED\n")
        return real(*args, **kwargs)

    monkeypatch.setattr(box, "run", swap)
    assert command(capsys, REF)[:2] == (0, "RAN\n")
    assert command(capsys, REF)[0] == 125


def test_a_run_shows_what_was_printed_before_the_limit_and_starts_no_mining(env, monkeypatch, capsys):
    from self_learn import miner
    activated(env, monkeypatch, SH + "echo so far\nsleep 60\n")
    ticks = []
    monkeypatch.setattr(miner, "maybe_kick", lambda *_a, **_k: ticks.append(1))
    code, out, err = command(capsys, "--timeout", "1", REF)
    assert (code, out) == (124, "so far\n") and "ran longer than 1 s" in err and ticks == []
    assert cli.main(["skill", "script", "list"]) == 0 and ticks == [1]  # control


def test_a_stop_signal_leaves_no_process_and_no_folder(env, monkeypatch):
    mark = f"95.{os.getpid()}"
    activated(env, monkeypatch, SH + f"sleep {mark}\n")
    runner = subprocess.Popen([sys.executable, "-c", "import sys; from self_learn import cli; sys.exit(cli.main(sys.argv[1:]))",
                               "skill", "script", "run", REF])
    try:
        assert wait_for(mark, lambda n: n == 1)  # control
        runner.terminate()
        assert runner.wait(20) == 128 + signal.SIGTERM
    finally:
        runner.kill()
        runner.wait()
    assert alive(mark) == 0
    assert not list(Path(os.environ["XDG_CACHE_HOME"]).glob("self-learn/home-*/script-*/*"))


# ----------------------------------------------------------------- refusing


@pytest.mark.parametrize("says,hint", [
    (None, "bubblewrap is not installed"),
    ("bwrap: Unknown option --disable-userns", "too old"),
    ("bwrap: No permissions to create new namespace", "sandbox-troubleshooting"),
    ("bwrap: something else", "did not start (bwrap: something else)"),
])
def test_without_a_working_bubblewrap_nothing_runs(env, monkeypatch, capsys, says, hint):
    activated(env, monkeypatch)
    fake = env.tmp / "bwrap"
    if says:
        fake.write_text(f"#!/bin/bash\necho '{says}' >&2\nexit 1\n")
        fake.chmod(0o755)
    monkeypatch.setattr(box, "_BWRAP", (str(fake),))
    monkeypatch.setenv("PATH", f"{env.tmp}:{os.environ['PATH']}")
    code, out, err = command(capsys, REF)
    assert (code, out) == (125, "") and hint in err, err
    assert hint in str(box.check(env.home))


def test_a_part_of_the_container_that_cannot_be_set_up_stops_the_run(home, monkeypatch, tmp_path):
    for option in (["--no-such-option"], ["--ro-bind", str(tmp_path / "absent"), "/x"]):
        with monkeypatch.context() as patch:
            change_arguments(patch, lambda argv: [*argv, *option])
            with pytest.raises(box.NotRun):
                go(home, SH + "echo RAN\n")


def test_the_self_check_sees_a_missing_layer(home, monkeypatch):
    assert box.check(home) is None
    with monkeypatch.context() as patch:
        change_arguments(patch, lambda argv: [argv[0], argv[1], "--share-net", *argv[2:]])
        assert "did not hold" in str(box.check(home))
    change_arguments(monkeypatch, lambda argv: argv[:-2])  # the last --remount-ro
    assert "did not hold" in str(box.check(home))


def test_old_run_folders_are_removed(home):
    done = go(home, SH + 'mkdir -p "$OUT/d"; echo a > "$OUT/d/a"; touch -d 2099-01-01 "$OUT"\n')
    assert done.output is not None
    cache = done.output.parent.parent
    assert box.prune(cache) == 0 and done.output.exists()
    assert box.prune(cache, now=time.time() + 15 * 86400) == 1 and not done.output.exists()
