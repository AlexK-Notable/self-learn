"""S-NEXT-w15-gaps: the last two things the code refused on Windows.

- A ``git-file`` premise probe runs on Windows. Its repository is a drive or
  ``~\\`` path judged by the rules every file-reading probe obeys there
  (drive classification and the link walk before anything is touched, the
  home check, a repository root that is a link refused, the credential
  rules and the read fence on the resolved path); git is ``git.exe`` on
  PATH through the bounded process interface, ``-C <repo>`` and
  ``--literal-pathspecs``, never a shell; the three commands share one
  bound. A Linux repository (``/x``) stays ``unavailable`` (platform) on
  Windows, and a drive repository on Linux, as before.
- The ask agent's ``probe`` tool answers on Windows about self-learn's own
  scheduled tasks (``task status``) and their launcher logs (``task log``)
  for the host, the web UI and the tray; everything else is refused with
  one sentence and nothing is run. On Linux the tool, its schema and its
  doctrine are unchanged.

Real scratch repositories and a real (scratch-ledger) Task Scheduler task
on Windows; no model is called anywhere.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from self_learn import ask, premises
from self_learn.primitives import procs

windows = pytest.mark.skipif(os.name != "nt", reason="native Windows gaps contract")
linux = pytest.mark.skipif(os.name == "nt", reason="Linux gaps contract")
SCHEDULER_OPT_IN = os.environ.get("GITHUB_ACTIONS") == "true" or \
    os.environ.get("SELF_LEARN_TEST_TASK_SCHEDULER") == "1"
scheduler = pytest.mark.skipif(
    os.name != "nt" or not SCHEDULER_OPT_IN,
    reason="registers a real Task Scheduler task: CI only (or SELF_LEARN_TEST_TASK_SCHEDULER=1)")

TEXT = b"alpha\nbeta line\ngamma\n"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "user.name=t",
                    "-c", "user.email=t@example.invalid", "-C", str(repo), *args],
                   check=True, capture_output=True, timeout=60)


def _repo(root: Path, files: dict[str, bytes]) -> Path:
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    for name, data in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_bytes(data)
    _git(repo, "add", "--", *files)
    _git(repo, "commit", "-q", "-m", "seed")
    return repo


def _probe(repo: str, path: str = "notes.md", **match) -> dict:
    return {"kind": "git-file", "repo": repo, "path": path, **(match or {"contains": "x"})}


def _sha(value: str) -> str:
    return premises.value_sha(premises.normalize_value(value))


class _Recorder:
    """A probe runner that records each argv and runs the real one."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv, env, timeout):
        self.calls.append(list(argv))
        return premises.default_runner(argv, env, timeout)


def _refuse(*_a, **_k):
    raise AssertionError("this path must not reach the filesystem or git")


@pytest.fixture
def base(tmp_path):
    """The temporary folder by its long name (a runner's TEMP can be an 8.3
    alias, which the premise rules refuse by design)."""
    return tmp_path.resolve()


# ============================================== pure: both platforms


_REPO = "C:\\work\\repo"
_OID = "0" * 40


def test_windows_git_gate_takes_only_the_three_read_shapes():
    from self_learn import _premises_windows as pw

    for argv in (pw.resolve_argv(_REPO, "src/a.py"), pw.size_argv(_REPO, _OID),
                 pw.blob_argv(_REPO, _OID)):
        pw.check_argv(argv)  # accepted
    assert pw.resolve_argv(_REPO, "a")[:8] == [
        "git.exe", "--no-pager", "--no-optional-locks", "--literal-pathspecs",
        "-c", "core.fsmonitor=false", "-C", _REPO]
    good = pw.resolve_argv(_REPO, "a")
    refused = [
        ["git", *good[1:]],  # a bare name could find git.cmd first
        [*good[:7], "/srv/repo", *good[8:]],
        [*good[:7], "\\\\srv\\share\\repo", *good[8:]],
        [*good[:7], "\\\\?\\C:\\work\\repo", *good[8:]],
        [*good[:7], "C:work\\repo", *good[8:]],
        [*good[:7], "C:\\Users\\me\\.ssh", *good[8:]],
        [*good[:7], "C:\\work\\NUL", *good[8:]],
        pw.resolve_argv(_REPO, "../x"),
        pw.resolve_argv(_REPO, "a\\..\\..\\x"),
        pw.resolve_argv(_REPO, ".git/config"),
        pw.resolve_argv(_REPO, "-x"),
        [*good, "--upload-pack=x"],
        [*pw.size_argv(_REPO, _OID)[:-2], "-p", _OID],
        [*pw.blob_argv(_REPO, _OID)[:-1], "HEAD"],
        [good[0], *good[1:3], *good[4:]],  # --literal-pathspecs missing
        ["systemctl", "--user", "show"],
        [],
    ]
    for argv in refused:
        with pytest.raises(premises.ProbeRefused):
            pw.check_argv(argv)


def test_windows_git_inside_path_rule():
    from self_learn import _premises_windows as pw

    assert pw.inside_problem("src/app.py") is None
    assert "must use /" in (pw.inside_problem("src\\app.py") or "")
    assert "must use /" in (pw.inside_problem("a\\..\\x") or "")
    assert "'..'" in (pw.inside_problem("a/../x") or "")
    assert pw.inside_problem("config/.ssh/id") is not None


def test_windows_ask_probe_refusals_are_one_sentence():
    from self_learn import _ask_probe_windows as wp

    for command, target in (("systemctl show", "self-learn-host.service"), ("journalctl", "host"),
                            ("pacman -Q", "git"), ("task delete", "host"), (None, "host"),
                            ("task status", "../x"), ("task log", "host; del x"),
                            ("task status", ""), ("task log", "self-learn-ui.service")):
        with pytest.raises(wp.ProbeRefused) as refused:
            wp._check(command, target)  # noqa: SLF001
        message = str(refused.value)
        assert "\n" not in message and message.count(". ") == 0, message
    assert wp._check("task log", "tray") == ("task log", "tray")  # noqa: SLF001


def test_windows_ask_probe_log_tail_keeps_whole_newest_lines():
    from self_learn import _ask_probe_windows as wp

    data = "".join(f"line {n}\n" for n in range(1, 501)).encode()
    lines, cut = wp._tail(data, True, 10_000)  # noqa: SLF001
    assert cut and len(lines) == wp.LOG_LINES and lines[-1] == "line 500" and lines[0] == "line 301"
    lines, cut = wp._tail(b"one\r\ntwo\n", True, 10_000)  # noqa: SLF001
    assert (lines, cut) == (["one", "two"], False)
    lines, cut = wp._tail(b"tail of an older line\nkept\n", False, 10_000)  # noqa: SLF001
    assert (lines, cut) == (["kept"], True)  # the partial first line is dropped
    lines, cut = wp._tail((b"x" * 50 + b"\n") * 10, True, 120)  # noqa: SLF001
    assert cut and lines == ["x" * 50, "x" * 50]  # whole lines inside the budget, never half


# =========================================== git-file: Windows, real git


@windows
def test_windows_git_file_reads_head_contains_line_and_lines(base):
    repo = _repo(base, {"notes.md": TEXT, "src/app.py": b"print('hi')\n"})
    runner = _Recorder()
    env = premises.ProbeEnv(home=base, runner=runner)
    cases = [
        (_probe(str(repo), contains="beta"), "present"),
        (_probe(str(repo), contains="zeta"), "absent"),
        (_probe(str(repo), line="gamma"), "present"),
        (_probe(str(repo), line="beta"), "absent"),
        (_probe(str(repo).replace("\\", "/"), path="src/app.py", contains="print"), "present"),
        (_probe("~\\repo", contains="alpha"), "present"),
        (_probe("~/repo", contains="alpha"), "present"),
    ]
    for probe, want in cases:
        obs = premises.run_probe(probe, env)
        assert (obs.state, obs.shown) == (premises.OBS_OK, want), (probe, obs)
    lines = premises.run_probe(_probe(str(repo), lines="1-2"), env)
    assert lines.state == premises.OBS_OK
    assert lines.value_sha == _sha(premises._match_bytes(TEXT, {"lines": "1-2"}))  # noqa: SLF001
    out_of_range = premises.run_probe(_probe(str(repo), lines="7"), env)
    assert out_of_range.value_sha == _sha(premises.OUT_OF_RANGE)
    (repo / "notes.md").write_bytes(b"alpha\nCHANGED\ngamma\n")
    _git(repo, "commit", "-q", "-am", "change")
    moved = premises.run_probe(_probe(str(repo), lines="1-2"), env)
    assert moved.state == premises.OBS_OK and moved.value_sha != lines.value_sha
    assert premises.run_probe(_probe(str(repo), contains="beta"), env).shown == "absent"
    assert runner.calls and all(argv[0] == "git.exe" and "--literal-pathspecs" in argv
                                for argv in runner.calls)
    assert {argv[7] for argv in runner.calls} == {str(repo)}


@windows
def test_windows_git_file_reads_head_not_the_work_tree(base):
    repo = _repo(base, {"notes.md": TEXT})
    env = premises.ProbeEnv(home=base)
    (repo / "notes.md").unlink()  # deleted in the work tree, still in HEAD
    assert premises.run_probe(_probe(str(repo), contains="beta"), env).shown == "present"
    (repo / "other.md").write_text("beta", encoding="utf-8")  # never committed
    gone = premises.run_probe(_probe(str(repo), path="other.md", contains="beta"), env)
    assert (gone.state, gone.reason) == (premises.OBS_UNAVAILABLE, "the file is not in HEAD")
    folder = premises.run_probe(_probe(str(repo.parent), contains="beta"), env)
    assert folder.state == premises.OBS_UNAVAILABLE and "rev-parse exited" in folder.reason


@windows
def test_windows_git_file_refuses_a_junction_repo_before_git_runs(base):
    import _winapi  # type: ignore[import-not-found]

    repo = _repo(base, {"notes.md": TEXT})
    link = base / "linked"
    _winapi.CreateJunction(str(repo), str(link))
    runner = _Recorder()
    env = premises.ProbeEnv(home=base, runner=runner)
    obs = premises.run_probe(_probe(str(link), contains="beta"), env)
    assert obs.state == premises.OBS_UNAVAILABLE and "junction or symbolic link" in obs.reason, obs
    assert runner.calls == []
    # control: the folder it points to is read
    assert premises.run_probe(_probe(str(repo), contains="beta"), env).shown == "present"
    assert runner.calls


@windows
def test_windows_git_file_refuses_unc_mapped_drive_and_dotdot_before_git_runs(base, monkeypatch):
    import ctypes

    from self_learn import _premises_windows as pw

    runner = _Recorder()
    env = premises.ProbeEnv(home=base, runner=runner)
    unc = _probe("\\\\self-learn-test.invalid\\share\\repo", contains="x")
    with monkeypatch.context() as patch:
        for owner, name in ((premises.os.path, "realpath"), (premises.os.path, "isdir"),
                            (premises.os, "lstat"), (premises.fsops, "is_link")):
            patch.setattr(owner, name, _refuse)
        obs = premises.observe({"id": "p1", "claim": "c", "probe": unc}, env)
        assert obs is not None and "network (UNC) path" in obs.reason, obs
        direct = pw.probe_git_file(unc, env)  # the executor's own rule, past validation
        assert isinstance(direct, premises._Unavailable) and "network share" in direct.reason  # noqa: SLF001
        dotdot = premises.observe({"id": "p1", "claim": "c", "probe": _probe("C:\\r", path="../x")}, env)
        assert dotdot is not None and "'..'" in dotdot.reason, dotdot
        hidden = premises.run_probe(_probe("C:\\r", path="a\\..\\..\\x"), env)
        assert "must use / between folders" in hidden.reason, hidden
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    taken = kernel32.GetLogicalDrives()
    letter = next(c for c in "QRSTUVWXYZ"[::-1] if not taken & (1 << (ord(c) - ord("A"))))
    raw, remove = 1, 1 | 2 | 4  # DDD_RAW_TARGET_PATH, | REMOVE_DEFINITION | EXACT_MATCH
    share = "\\??\\UNC\\self-learn-test.invalid\\share"
    assert kernel32.DefineDosDeviceW(raw, letter + ":", share)
    try:
        with monkeypatch.context() as patch:
            for owner, name in ((premises.os.path, "realpath"), (premises.os.path, "isdir")):
                patch.setattr(owner, name, _refuse)
            mapped = premises.run_probe(_probe(letter + ":\\repo", contains="x"), env)
        assert mapped.state == premises.OBS_UNAVAILABLE and "sign-in" in mapped.reason, mapped
    finally:
        assert kernel32.DefineDosDeviceW(remove, letter + ":", share)
    assert runner.calls == []
    # control: a letter mapped onto a local folder holding a repository is read
    _repo(base, {"notes.md": TEXT})
    local = "\\??\\" + str(base)
    assert kernel32.DefineDosDeviceW(raw, letter + ":", local)
    try:
        mapped_local = premises.run_probe(_probe(letter + ":\\repo", contains="beta"), env)
        assert (mapped_local.state, mapped_local.shown) == (premises.OBS_OK, "present"), mapped_local
    finally:
        assert kernel32.DefineDosDeviceW(remove, letter + ":", local)


@windows
def test_windows_git_file_bounds_a_huge_file_and_a_slow_git(base):
    big = b"".join(b"%06d padding to make the file large\n" % n for n in range(9000))
    assert len(big) > premises.READ_LIMIT
    repo = _repo(base, {"big.txt": big})
    runner = _Recorder()
    env = premises.ProbeEnv(home=base, runner=runner)
    for match in ({"line": "000001 padding"}, {"contains": "padding"}, {"lines": "1-2"}):
        obs = premises.run_probe(_probe(str(repo), path="big.txt", **match), env)
        assert (obs.state, obs.reason) == (premises.OBS_UNAVAILABLE, "file larger than the read limit")
    assert runner.calls and not [argv for argv in runner.calls if "blob" in argv]

    bounds: list[float] = []

    def slow(argv, env_, timeout):
        bounds.append(timeout)
        proc = procs.run_bounded([sys.executable, "-c", "import time; time.sleep(60)"],
                                 timeout=timeout, binary=True)
        return premises.CommandResult(proc.returncode, proc.stdout, proc.stderr)

    started = time.monotonic()
    obs = premises.run_probe(_probe(str(repo), path="big.txt", contains="x"),
                             premises.ProbeEnv(home=base, runner=slow, timeout=2.0))
    assert obs.state == premises.OBS_UNAVAILABLE and "timed out" in obs.reason, obs
    assert time.monotonic() - started < 10
    assert bounds and max(bounds) <= 2.0
    deadline = time.monotonic() + 20
    while premises.blocked_probe_count() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert premises.blocked_probe_count() == 0  # the child was ended, its thread returned


@windows
def test_windows_git_file_platform_rules_and_the_windows_spelling(base):
    runner = _Recorder()
    env = premises.ProbeEnv(home=base, runner=runner)
    linux_repo = _probe("/srv/repo", contains="x")
    obs = premises.run_probe(linux_repo, env)
    assert (obs.state, obs.cause) == (premises.OBS_UNAVAILABLE, premises.CAUSE_PLATFORM)
    assert obs.reason == "unavailable on Windows: the path names a file on Linux (it starts with /)"
    assert runner.calls == []
    assert premises.platform_label(linux_repo) == "a path on Linux"
    assert premises.platform_label(_probe("C:\\repo")) is None
    assert premises.platform_label(_probe("~/repo")) is None
    assert "git-file" not in premises.WINDOWS_UNAVAILABLE
    stored = premises.normalize_premises(
        [{"id": "p1", "claim": "c", "probe": _probe("c:/work/repo", path="src/a.py")}])
    assert stored[0]["probe"]["repo"] == "C:\\work\\repo" and stored[0]["probe"]["path"] == "src/a.py"


# ======================================== the ask probe: Windows


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    home = tmp_path.resolve() / "ledger"
    home.mkdir()
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path.resolve() / "cache"))
    return home


def _tools(home: Path):
    return ask.AskTools(home, {"id": "att-0"}, roots=(), denied=(), cwd=home)


@windows
@scheduler
def test_windows_ask_probe_task_status_of_a_stand_in_task(ledger):
    from self_learn.primitives import _supervisor_tasks as tasks
    from self_learn.primitives import supervisor

    tools = _tools(ledger)
    name = supervisor.host_name(ledger)
    supervisor.register(name, [sys.executable, "-c", "pass"],
                        description="self-learn w15 probe stand-in", home=ledger)
    try:
        said = tools.probe({"command": "task status", "target": "host"})
        assert said.startswith("$ task status host\n"), said
        assert f"task {name}: stopped (Task Scheduler says Ready;" in said, said
        missing = tools.probe({"command": "task status", "target": "ui"})
        assert "not registered for this ledger (self-learn-install --register-desktop" in missing
    finally:
        errors = []
        found = tasks.query(name)
        if not isinstance(found, tasks.QueryFailed) and found is not None:
            if found[0] in tasks.RUNNING_STATES:
                tasks.end(name, timeout=30)
            tasks._schtasks("/Delete", name, ["/TN", name, "/F"], 30)  # noqa: SLF001
        if tasks.query(name) is not None:
            errors.append(f"{name} is still registered")
        assert not errors, errors
    gone = tools.probe({"command": "task status", "target": "host"})
    assert "not registered for this ledger (self-learn-install --register-host" in gone


@windows
def test_windows_ask_probe_task_log_tails_redacts_and_caps(ledger):
    from self_learn.primitives import _supervisor_tasks as tasks
    from self_learn.primitives import supervisor

    tools = _tools(ledger)
    name = tasks.tray_name(ledger)
    folder = supervisor.state_dir(ledger)
    log = folder / f"{tasks.leaf(name)}.log"
    assert str(log).startswith(str(ledger.parent / "cache")), log  # never the real profile
    missing = tools.probe({"command": "task log", "target": "tray"})
    assert "no log at" in missing and str(log) in missing
    folder.mkdir(parents=True)
    token = "gh" + "p_" + "Q7" * 18  # a GitHub token's shape, built here
    lines = [f"2026-11-29T00:00:{n % 60:02d} self-learn-supervise[1]: line {n}" for n in range(1, 400)]
    lines[-3] = f"the program printed {token}"
    lines[-1] = "the newest line"
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    said = tools.probe({"command": "task log", "target": "tray"})
    assert said.startswith("$ task log tray\n") and said.rstrip().endswith("the newest line"), said
    assert token not in said and "[redacted:" in said
    assert "line 1\n" not in said and "(older lines left out)" in said
    assert len(said) <= ask.PROBE_MAX_CHARS + 200
    words = "the host wrote an ordinary line of its log " * 4  # long, and nothing secret-shaped
    huge = "".join(f"{words}{n}\n" for n in range(2000))
    log.write_text(huge, encoding="utf-8")
    said = tools.probe({"command": "task log", "target": "tray"})
    assert len(said) <= ask.PROBE_MAX_CHARS + 200 and "cut at 8,000" not in said
    assert said.rstrip().endswith(" 1999") and "[redacted:" not in said
    body = said.split("\n")[3:]
    assert len(body) > 10 and all(line.startswith(words) for line in body)  # whole lines only


@windows
def test_windows_ask_probe_refuses_everything_else_and_runs_nothing(ledger, monkeypatch):
    from self_learn import _ask_probe_windows as wp

    tools = _tools(ledger)
    spawned: list = []
    monkeypatch.setattr(procs, "run_bounded", lambda *a, **k: spawned.append(a) or _refuse())
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: spawned.append(a) or _refuse())
    asked: list = []
    monkeypatch.setattr(wp.supervisor, "status", lambda name, timeout: asked.append(name) or
                        wp.supervisor.ServiceStatus("running", "Running", 0))
    for args in ({"command": "systemctl show", "target": "self-learn-host.service"},
                 {"command": "journalctl", "target": "self-learn-host.service"},
                 {"command": "pacman -Q", "target": "git"},
                 {"command": "task status", "target": "C:\\Windows"},
                 {"command": "task log", "target": "..\\..\\x"}, {}):
        with pytest.raises(ask._Refused) as refused:  # noqa: SLF001
            tools.probe(args)
        assert str(refused.value).startswith("probe: ") and "\n" not in str(refused.value)
    assert spawned == [] and asked == []
    said = tools.probe({"command": "task status", "target": "host"})  # control
    assert asked and "running (Task Scheduler says Running; last result 0 (0x00000000))" in said
    assert spawned == []
    # Through the tool's own handler, as the model calls it.
    toolset = tools.toolset()
    (handler,) = [t.handler for t in toolset.tools if t.name == "probe"]
    reply = asyncio.run(handler({"command": "systemctl show", "target": "x.service"}))
    assert reply.is_error and "not something probe can answer on Windows" in reply.text


@windows
def test_windows_ask_probe_is_bounded_on_a_hung_scheduler_query(ledger, monkeypatch):
    from self_learn.primitives import _supervisor_tasks as tasks

    release = threading.Event()
    entered = threading.Event()

    def hung(name):
        entered.set()
        release.wait(60)
        return None

    monkeypatch.setattr(tasks, "_com_lookup", hung)
    tools = _tools(ledger)
    started = time.monotonic()
    try:
        said = tools.probe({"command": "task status", "target": "host"})
    finally:
        release.set()
    assert entered.is_set()
    assert time.monotonic() - started <= ask.PROBE_TIMEOUT_SECS + 2
    assert ": unknown (Task Scheduler says query failed: no answer within" in said, said


# ============================================================ Linux


_LINUX_AFTER = textwrap.dedent("""
    import json, sys
    from pathlib import Path
    from self_learn import ask, premises
    repo = Path(sys.argv[1])
    env = premises.ProbeEnv(home=repo.parent)
    obs = premises.run_probe({"kind": "git-file", "repo": str(repo), "path": "notes.md",
                              "contains": "beta"}, env)
    tools = ask.AskTools(repo.parent, {"id": "att-0"}, roots=(), denied=(), cwd=repo.parent)
    row = [t for t in tools._TOOLS if t[0] == "probe"][0]
    print(json.dumps({"shown": obs.shown, "row": row[1],
                      "loaded": sorted(m for m in sys.modules if m.endswith(
                          ("_premises_windows", "_ask_probe_windows")))}))
""")


@linux
def test_linux_git_file_argv_is_byte_identical_and_the_gate_unchanged():
    assert premises._git_resolve_argv("/r/repo", "a/b.md") == [  # noqa: SLF001
        "git", "--no-pager", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C",
        "/r/repo", "rev-parse", "--verify", "--quiet", "HEAD:a/b.md"]
    assert premises._git_size_argv("/r/repo", _OID) == [  # noqa: SLF001
        "git", "--no-pager", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C",
        "/r/repo", "cat-file", "-s", _OID]
    assert premises._git_blob_argv("/r/repo", _OID) == [  # noqa: SLF001
        "git", "--no-pager", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C",
        "/r/repo", "cat-file", "blob", _OID]
    premises._check_argv(premises._git_resolve_argv("/r/repo", "a/b.md"))  # noqa: SLF001
    from self_learn import _premises_windows as pw  # pure: imported here only by this test

    with pytest.raises(premises.ProbeRefused):
        premises._check_argv(pw.resolve_argv(_REPO, "a"))  # noqa: SLF001
    assert premises.WINDOWS_UNAVAILABLE == {
        "systemd-show": "unavailable on Windows: systemd-show reads systemd, which Windows does not have",
        "package": "unavailable on Windows: package asks pacman, which does not manage Windows"}
    drive = premises.run_probe(_probe("C:\\repo"), premises.ProbeEnv(runner=_refuse))
    assert drive.reason.startswith("unavailable on Linux: ") and drive.cause == premises.CAUSE_PLATFORM


@linux
def test_linux_git_file_and_ask_probe_never_load_the_windows_modules(tmp_path):
    repo = _repo(tmp_path, {"notes.md": TEXT})
    env = {k: v for k, v in os.environ.items() if not k.startswith("SELF_LEARN_OVERRIDE_")}
    env.update(SELF_LEARN_HOME=str(tmp_path / "h"), XDG_CACHE_HOME=str(tmp_path / "c"))
    done = subprocess.run([sys.executable, "-c", _LINUX_AFTER, str(repo)], capture_output=True,
                          text=True, timeout=120, env=env, check=False)
    assert done.returncode == 0, done.stderr
    import json

    result = json.loads(done.stdout.strip().splitlines()[-1])
    assert result["shown"] == "present"  # control: the probe ran
    assert result["row"].startswith("One read-only system command: 'systemctl show'")
    assert result["loaded"] == []
