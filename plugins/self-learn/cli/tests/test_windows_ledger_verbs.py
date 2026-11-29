"""The model-free commands on Windows (Stage 4 integration, batches B1-B3).

Each batch drives the real ``self-learn`` console script against a scratch
profile, ledger and host whose paths carry a space, a non-ASCII letter and,
for the host, brackets. On Windows every batch runs as PowerShell scripts in
separate ``pwsh`` processes, one command per step; on Linux the same steps
run as one process each, so the sequence is checked on both systems. A
``sitecustomize`` observer loaded by every CLI interpreter fails any child
process other than git, which is what "no model, no spawn, no systemd, no
desktop program" means here. After each script the ledger's status is
clean, ``git fsck`` passes and every committed file is LF.

The ledger write helpers are checked separately on Windows: a name with
brackets is a literal path, so a sibling the brackets would match as a
pattern is never staged or committed.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from test_windows_capture import git, scratch_env

windows = pytest.mark.skipif(os.name != "nt", reason="native Windows ledger verbs")

CLI = Path(sys.executable).with_name("self-learn.exe" if os.name == "nt" else "self-learn")

# Loaded by every CLI interpreter through PYTHONPATH. Any child other than
# git raises inside the CLI (the step then fails); the fake embedder stands
# in for Gemini so `index build` embeds without a network or a key.
OBSERVER = r"""
import os, sys
from pathlib import Path

def observe(program):
    name = Path(str(program)).name.lower()
    with open(os.environ['W4_OBSERVED'], 'a', encoding='utf-8') as stream:
        print(name, file=stream)
    if name not in ('git', 'git.exe'):
        raise RuntimeError('unexpected child ' + name)

if os.name == 'nt':
    import win32process
    original = win32process.CreateProcess
    def create(program, *args):
        observe(program)
        return original(program, *args)
    win32process.CreateProcess = create

def audit(event, args):
    if event != 'subprocess.Popen':
        return
    program, argv = args[0], args[1]
    if program is None:
        if isinstance(argv, (list, tuple)):
            program = argv[0]
        elif os.name == 'nt':
            import win32api
            program = win32api.CommandLineToArgv(argv)[0]
        else:
            program = argv
    observe(os.fsdecode(program) if isinstance(program, bytes) else program)

sys.addaudithook(audit)

# In these CLI children no command may reach a real embedding provider:
# the real client and any urllib request are refused, and each attempt is
# written to the observed file first, so a command that catches the error
# still fails the test (check_ledger and the hook test accept only git
# there). This is local to this file's children; under pytest the product's
# own guard (index/gemini.py, the PYTEST_MARKER check) protects the real
# transport everywhere else.
import urllib.request

def _attempt(what):
    with open(os.environ['W4_OBSERVED'], 'a', encoding='utf-8') as stream:
        print('attempt:' + what, file=stream)

def _no_network(*args, **kwargs):
    _attempt('urlopen')
    raise RuntimeError('a network request was made')

urllib.request.urlopen = _no_network
from self_learn.index import gemini

def _no_client(self, *args, **kwargs):
    _attempt('gemini-client')
    raise RuntimeError('the real embedding client was constructed')

gemini.GeminiEmbedder.__init__ = _no_client

if os.environ.get('W4_FAKE_EMBED'):
    from self_learn.index import fake, registry
    registry.load_provider = lambda name=None, *, dim=None: (fake.FakeEmbeddingProvider(), '')

# W4_TRACE: record each sentinel hold or heartbeat, spool flush and pending
# capture, so a refusal can be shown to have done none of them.
if os.environ.get('W4_TRACE'):
    from self_learn import cli, sentinel, teach

    def _traced(module, name):
        original = getattr(module, name)
        def wrapped(*args, **kwargs):
            with open(os.environ['W4_TRACE'], 'a', encoding='utf-8') as stream:
                print(name, file=stream)
            return original(*args, **kwargs)
        setattr(module, name, wrapped)

    for module, name in ((sentinel, 'hold'), (sentinel, 'heartbeat'), (cli, '_flush_spool_best_effort'),
                         (teach, '_capture_to_pending')):
        _traced(module, name)

# W4_POISON_AUDIT: the global skill-script audit (which can write) fails
# the command if it is reached at all.
if os.environ.get('W4_POISON_AUDIT'):
    from self_learn import skill_scripts

    def _audit(*args, **kwargs):
        raise RuntimeError('the global script audit ran')

    skill_scripts.audit = _audit

# W4_HOOKS_OFF: the profile as it shipped before the hooks capability was
# switched on (S-193): the refusals these tests pin stay in the
# product for a profile that switches hooks off, so they are still proved.
if os.environ.get('W4_HOOKS_OFF'):
    from self_learn.primitives import capabilities

    capabilities.AVAILABLE['hooks'] = False

# W4_POISON_HOOKS: the warning-hook pipeline (refresh, replay, pending
# placements) fails the command if it is reached at all.
if os.environ.get('W4_POISON_HOOKS'):
    from self_learn import hook_pending, verbs

    def _poisoned(*args, **kwargs):
        raise RuntimeError('the warning-hook pipeline was reached')

    for name in ('_plan_warn_hook_refresh', '_replay_hook_examples', 'script_for_hook'):
        setattr(verbs, name, _poisoned)
    hook_pending.read = _poisoned
    hook_pending.record = _poisoned
    _drop = hook_pending.drop
    hook_pending.drop = lambda home, rids, **kwargs: _poisoned() if rids else _drop(home, rids, **kwargs)
"""

# One PowerShell process runs every step of one script: the CLI as a native
# command, its stdout and stderr captured separately, its exit code kept.
PWSH = r"""
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Text.UTF8Encoding]::new($false)
$steps = Get-Content -Raw -Encoding utf8 $env:W4_STEPS | ConvertFrom-Json
$errFile = Join-Path $env:W4_ROOT 'step-stderr.txt'
$results = [Collections.ArrayList]::new()
foreach ($step in $steps) {
  Set-Location -LiteralPath $step.cwd
  $argv = @($step.argv)
  $out = & $env:W4_CLI @argv 2> $errFile
  $rc = $LASTEXITCODE
  $err = if (Test-Path -LiteralPath $errFile) { Get-Content -Raw -Encoding utf8 -LiteralPath $errFile } else { '' }
  [void]$results.Add(@{argv = $argv; rc = $rc; out = (@($out) -join "`n"); err = "$err"})
}
@{pid = $PID; results = $results} | ConvertTo-Json -Depth 6 -Compress |
  Set-Content -Encoding utf8 -LiteralPath $env:W4_RESULTS
"""

FORBIDDEN = ("CLAUDE", "CODEX", "HERMES", "AI_AGENT", "SELF_LEARN_OVERRIDE", "SELF_LEARN_ANALYST", "GEMINI", "SELF_LEARN_GEMINI")


class Session:
    """A scratch profile, ledger, cache and one registered project host."""

    def __init__(self, tmp_path: Path, **extra: str):
        self.root = tmp_path / "w4 été"
        self.root.mkdir()
        env = scratch_env(self.root)
        for key in list(env):
            if key.startswith(FORBIDDEN):
                del env[key]
        self.ledger = self.root / "lédger home"
        env["SELF_LEARN_HOME"] = str(self.ledger)
        observer = self.root / "observer"
        observer.mkdir()
        (observer / "sitecustomize.py").write_text(OBSERVER, encoding="utf-8")
        self.observed = self.root / "observed.txt"
        env.update(PYTHONPATH=str(observer), W4_OBSERVED=str(self.observed), W4_ROOT=str(self.root),
                   W4_CLI=str(CLI), W4_FAKE_EMBED="1", PYTHONUTF8="1",
                   SELF_LEARN_WORKER_AUTOKICK="0", SELF_LEARN_MINER_AUTOKICK="0",
                   SELF_LEARN_EMBED_PROVIDER="gemini")
        env.update(extra)
        env = {k: v for k, v in env.items() if v != ""}  # extra={"W4_FAKE_EMBED": ""} removes it
        from self_learn.primitives import capabilities

        if os.name == "nt" and not capabilities.AVAILABLE["background"]:
            # With `background` off the kicks are disabled inside worker.kick
            # and miner.maybe_kick on Windows; asking for them shows the switch
            # is not what stops them. With it on, the kicks' own settings stay
            # off here (the observer allows git only); the kicks themselves are
            # test_windows_background_e2e.py's.
            env.update(SELF_LEARN_WORKER_AUTOKICK="1", SELF_LEARN_MINER_AUTOKICK="1")
        self.env = env
        self.profile = Path(env["USERPROFILE"])
        self.claude = Path(env["SELF_LEARN_CLAUDE_DIR"])
        git(self.root, "config", "--global", "core.autocrlf", "true", env=env)
        self.proj = self.root / "projet été [1]"
        self.proj.mkdir()
        git(self.proj, "init", "-q", env=env)
        git(self.proj, "config", "core.autocrlf", "false", env=env)
        (self.proj / "CLAUDE.md").write_bytes("# Projet été\r\n\r\nTeam notes.\r\n".encode())
        (self.proj / ".gitignore").write_bytes(b"CLAUDE.local.md\r\n")
        git(self.proj, "add", "--", "CLAUDE.md", ".gitignore", env=env)
        git(self.proj, "commit", "-q", "-m", "seed", env=env)
        self.processes: set[int] = set()

    def git(self, repo: Path, *args: str) -> bytes:
        return git(repo, *args, env=self.env)

    def script(self, *steps, cwd: Path | None = None) -> list[dict]:
        """Run *steps* (each an argv list, or ``(argv, expected_rc)``) and
        return each result; a step with an unexpected exit code fails."""
        plan = []
        for step in steps:
            argv, rc = (step, 0) if isinstance(step, list) else step
            plan.append({"argv": [str(a) for a in argv], "rc": rc, "cwd": str(cwd or self.proj)})
        if os.name == "nt":
            steps_file, results_file = self.root / "steps.json", self.root / "results.json"
            steps_file.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
            results_file.unlink(missing_ok=True)
            env = {**self.env, "W4_STEPS": str(steps_file), "W4_RESULTS": str(results_file)}
            proc = subprocess.run(["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", PWSH],
                                  cwd=self.root, env=env, capture_output=True, timeout=900)
            assert proc.returncode == 0, (proc.stdout, proc.stderr)
            payload = json.loads(results_file.read_text(encoding="utf-8-sig"))
            self.processes.add(payload["pid"])
            results = payload["results"]
            if isinstance(results, dict):
                results = [results]
            for result in results:  # PowerShell ends each captured line with CRLF
                result["out"] = (result["out"] or "").replace("\r\n", "\n")
                result["err"] = (result["err"] or "").replace("\r\n", "\n")
        else:
            results = []
            for item in plan:
                proc = subprocess.run([str(CLI), *item["argv"]], cwd=item["cwd"], env=self.env,
                                      capture_output=True, timeout=300)
                results.append({"argv": item["argv"], "rc": proc.returncode,
                                "out": proc.stdout.decode("utf-8").rstrip("\n"),
                                "err": proc.stderr.decode("utf-8")})
                self.processes.add(-len(self.processes) - 1)
        assert len(results) == len(plan)
        for item, result in zip(plan, results):
            if item["rc"] is not None and result["rc"] != item["rc"]:
                pytest.fail(f"expected exit {item['rc']}: " + json.dumps(result, ensure_ascii=True, indent=1))
        return results

    def json(self, result: dict):
        return json.loads(result["out"])

    def check_ledger(self):
        """The ledger after a script: clean, sound, every committed file LF,
        and no child process but git."""
        assert self.git(self.ledger, "status", "--porcelain", "-z", "--untracked-files=all") == b""
        self.git(self.ledger, "fsck", "--strict", "--no-progress")
        eol = self.git(self.ledger, "ls-files", "--eol", "-z").split(b"\0")
        rows = [row for row in eol if row]
        assert rows  # positive control: the ledger has committed files
        bad = [row for row in rows if not row.split()[0] in (b"i/lf", b"i/none", b"i/")]
        assert bad == []
        observed = set(self.observed.read_text(encoding="utf-8").split()) if self.observed.exists() else set()
        assert observed and observed <= {"git", "git.exe"}, observed

    def setup_lessons(self, n: int = 3, scope: str = "project") -> list[str]:
        results = self.script(
            ["init"], ["host", "add", str(self.proj)],
            *[["teach", f"--{scope}", "--no-push", "--json", "--fact", f"Synthetic fact {i} café"]
              for i in range(n)],
        )
        return [self.json(r)["id"] for r in results[2:]]


@pytest.fixture
def session(tmp_path):
    return Session(tmp_path.resolve())


# ----------------------------------------------------------------- B1 read-only

STAGE = """kind: resolution
trigger: nightly
outcome: reject
records: [{rid}]
scope: project
question: what should become of this pending lesson?
evidence:
  - ref: transcript:0f0f0f0f#L1
    quote: An invented sentence for the Windows ledger fixture.
decision:
  verb: reject
  because: the evidence settles it
  confidence: settled
dependencies: {{statements: [], user_model: [], conditions: [], capabilities: []}}
"""


def test_b1_read_only_commands(session):
    s = session
    # Positive control: the observer fails a child that is not git.
    probe = subprocess.run([sys.executable, "-c", "import subprocess; subprocess.run(['synthetic-sdk.exe'])"],
                           env=s.env, capture_output=True, timeout=60)
    assert probe.returncode and b"unexpected child synthetic-sdk.exe" in probe.stderr
    assert s.observed.read_text(encoding="utf-8").split() == ["synthetic-sdk.exe"]
    s.observed.unlink()
    ids = s.setup_lessons(3)
    stage = s.root / "stage été.yaml"
    stage.write_text(STAGE.format(rid=ids[2]), encoding="utf-8")
    setup = s.script(
        ["teach", "--user", "--no-push", "--json", "--fact", "User fact über"],
        ["route", ids[0], "--dest", "claude-md", "--no-push", "--json"],
        ["case", "record", str(stage), "--actor", "human", "--json"],
        ["statement", "add", "--verbatim", "Keep it small.", "--ref", "transcript:synthetic#L1",
         "--recorded-by", "human", "--json"],
    )
    user_id, case_id = s.json(setup[0])["id"], s.json(setup[2])["case"]
    statement_id = s.json(setup[3])["statement"]
    s.check_ledger()
    head = s.git(s.ledger, "rev-parse", "HEAD")
    r = s.script(
        ["status", "--json"], ["status"], ["status", "--fast"],
        ["report", "--json"], ["report"],
        ["case", "list", "--json"], ["case", "show", case_id, "--json"],
        ["statement", "list", "--json"], ["grant", "list", "--json"],
        ["notice", "list", "--json"], ["notice", "list", "--all"],
        ["index", "status", "--json"],
        ["select", "--query", "synthetic fact café", "--project", str(s.proj), "--no-embed", "--json"],
        ["skill", "list", "--json"], ["skill", "script", "list"],
        ["doctor", "settings"],
        ["config", "get"], ["config", "get", "worker.coalesce_secs", "--json"],
        ["overseer", "status", "--json"],
        (["overseer", "open"], 1), (["proposal", "validate", ids[1]], 1),
        ["host", "list"], ["show", user_id, "--json"], ["list", "--json"],
    )
    status = s.json(r[0])
    assert status["total_pending"] == 3 and status["total_unreadable"] == 0
    assert any(b["label"] == s.proj.name and Path(b["path"]) == s.proj for b in status["buckets"]), status
    assert "pending" in r[1]["out"] and r[2]["out"]
    assert s.json(r[3])["routed_ever"] == 1 and r[4]["out"]
    assert [row["case"] for row in s.json(r[5])] == [case_id]
    assert case_id in r[6]["out"] and ids[2] in r[6]["out"]
    assert [row["id"] for row in s.json(r[7])] == [statement_id]
    assert s.json(r[8])["rows"] == [] and s.json(r[9]) == []
    assert "none" in r[10]["out"]
    assert s.json(r[11])["built"] is False
    selected = s.json(r[12])
    assert [row["id"] for row in selected["lessons"]] == [ids[0]], selected
    assert "registrations" in r[13]["out"]
    assert "worker.coalesce_secs" in r[15]["out"] and "doctor: " in r[15]["out"]
    assert "worker.coalesce_secs" in r[16]["out"]
    assert s.json(r[17])[0]["name"] == "worker.coalesce_secs"
    assert s.json(r[18])["last"] is None
    assert "no latest report" in r[19]["err"] and "no proposal sibling" in r[20]["err"]
    assert str(s.proj) in r[21]["out"]
    assert s.json(r[22])["id"] == user_id
    assert {row["id"] for row in s.json(r[23])} == {ids[1], ids[2], user_id}
    assert s.git(s.ledger, "rev-parse", "HEAD") == head  # nothing read-only moved HEAD
    s.check_ledger()


# ---------------------------------------------------------- B2 ledger mutations


def show(s: Session, rid: str) -> dict:
    return s.json(s.script(["show", rid, "--json"])[0])


def record_path(s: Session, rid: str) -> Path:
    (path,) = [p for p in s.ledger.rglob(f"{rid}.md") if ".git" not in p.parts]
    return path


def test_b2_a_lessons_life_without_a_model(session):
    s = session
    remote = s.root / "remote été.git"
    s.git(s.root, "init", "-q", "--bare", str(remote))
    ids = s.setup_lessons(6)
    a, b, c, d, e, f = ids
    s.git(s.ledger, "remote", "add", "origin", str(remote))
    branch = s.git(s.ledger, "branch", "--show-current").decode().strip()
    s.git(s.ledger, "push", "-q", "-u", "origin", branch)
    transcript = s.claude / "projects" / "w4 projet" / "synthetic.jsonl"
    transcript.parent.mkdir(parents=True)
    rows = [{"type": "user", "message": {"content": "Keep it small."}},
            {"type": "user", "message": {"content": "You may record lessons for me."}}]
    transcript.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    s.check_ledger()
    r = s.script(
        ["note", a, "--append", "Extra context é", "--no-push", "--json"],
        ["revise", a, "--section", "Fact", "--text", "Synthetic fact zero, reworded", "--because",
         "clearer wording", "--no-push"],
        ["defer", b, "--until", "2099-01-01", "--no-push", "--json"],
        ["undefer", b, "--no-push"],
        ["reject", c, "--note", "not durable", "--no-push", "--json"],
        ["reopen", c, "--no-push"],
        ["supersede", d, e, "--no-push", "--json"],
        ["link", "contradicts", a, f, "--no-push"],
        ["route", f, "--dest", "claude-md", "--no-push"],
        ["followup", "add", f, "--action", "Check the wording", "--no-push"],
        ["followup", "done", f, "--note", "checked", "--no-push"],
        ["statement", "add", "--verbatim", "You may record lessons for me.", "--ref",
         "transcript:synthetic#L2", "--recorded-by", "human", "--json"],
    )
    statement_id = s.json(r[-1])["statement"]
    s.check_ledger()
    assert show(s, b)["status"] == "pending" and show(s, c)["status"] == "pending"
    assert show(s, d)["status"] == "superseded"
    second = s.root / "second host"
    second.mkdir()
    s.git(second, "init", "-q")
    moved = s.root / "moved host"
    r = s.script(
        ["grant", "add", "--statement", statement_id, "--note", "a standing grant", "--json"],
        ["grant", "list", "--json"],
        ["config", "set", "worker.coalesce_secs", "300", "--note", "shorter window"],
        ["config", "get", "worker.coalesce_secs", "--json"],
        ["config", "unset", "worker.coalesce_secs", "--note", "back to the default"],
        ["host", "add", str(second)],
        ["host", "set-mode", str(second), "plain", "--note", "plain host"],
        ["reconcile", "--no-push", "--json"],
        ["index", "build", "--json"], ["index", "status", "--json"],
        ["index", "related", a, "--json"], ["index", "groups", "--json"],
        ["canary", "plant", "--lesson", "Synthetic canary lesson"],
        ["telemetry", "note", "offer-made"], ["telemetry", "flush"],
        ["bucket", "prune", "--dry-run", "--no-push"],
        ["push"],
    )
    grant_id = s.json(r[0])["grant"]
    assert [row["id"] for row in s.json(r[1])["rows"]] == [grant_id]
    assert s.json(r[1])["in_force"] == grant_id
    assert [(row["name"], row["value"]) for row in s.json(r[3])] == [("worker.coalesce_secs", 300)]
    built = s.json(r[8])
    assert built["embedded"], built  # the fake embedder ran (the real client is poisoned)
    assert s.json(r[9])["built"] is True
    assert s.git(remote, "rev-parse", branch) == s.git(s.ledger, "rev-parse", "HEAD")
    s.check_ledger()
    # A lesson in the second host gives it a bucket the rebind must move.
    kept = s.json(s.script(["teach", "--project", "--no-push", "--json", "--fact", "Second host fact"],
                           cwd=second)[0])["id"]
    old_bucket = record_path(s, kept).parent.parent
    assert old_bucket.is_dir() and old_bucket.parent.name == "projects"
    second.rename(moved)
    r = s.script(
        ["grant", "revoke", grant_id, "--note", "no longer needed"],
        ["grant", "list", "--json"],
        ["host", "rebind", str(second), str(moved), "--note", "the folder moved"],
        ["host", "list"],
        ["status", "--json"],
    )
    assert s.json(r[1])["in_force"] is None
    assert str(moved) in r[3]["out"]
    buckets = {Path(b["path"]) for b in s.json(r[4])["buckets"] if b.get("path")}
    assert moved in buckets and second not in buckets, buckets
    new_bucket = record_path(s, kept).parent.parent
    assert new_bucket != old_bucket and not old_bucket.exists() and new_bucket.is_dir()
    s.check_ledger()
    r = s.script(["host", "remove", str(moved), "--note", "not a project any more"], ["host", "list"])
    assert str(moved) not in r[-1]["out"] and str(s.proj) in r[-1]["out"]
    s.check_ledger()


NO_KEY = "no Gemini API key in the environment (SELF_LEARN_GEMINI_API_KEY or GEMINI_API_KEY)"


def test_index_and_select_without_a_provider_key(tmp_path):
    """Gate BLOCKER 1, as ruled: with no key configured, `index build` and
    `select` fall back to the lexical index with the same message on both
    systems, and the real client is never constructed (the observer fails
    the command if it is, or if any HTTP request is made)."""
    s = Session(tmp_path.resolve(), W4_FAKE_EMBED="")
    assert "W4_FAKE_EMBED" not in s.env and not any(k.endswith("API_KEY") for k in s.env)
    # Positive control: an attempt that the caller swallows is still recorded.
    control = s.root / "control.txt"
    swallow = ("import urllib.request\nfrom self_learn.index import gemini\n"
               "for attempt in (lambda: gemini.GeminiEmbedder(), lambda: urllib.request.urlopen('https://example.invalid')):\n"
               "    try:\n        attempt()\n    except Exception:\n        pass\n")
    subprocess.run([sys.executable, "-c", swallow], env={**s.env, "W4_OBSERVED": str(control)},
                   check=True, timeout=120)
    assert control.read_text(encoding="utf-8").split() == ["attempt:gemini-client", "attempt:urlopen"]
    ids = s.setup_lessons(2)
    s.script(["route", ids[0], "--dest", "claude-md", "--no-push"])
    r = s.script(["index", "build", "--json"], ["index", "build"], ["index", "status", "--json"],
                 ["select", "--query", "synthetic fact café", "--project", str(s.proj), "--json"])
    built = s.json(r[0])
    assert (built["mode"], built["mode_reason"], built["embedded"]) == ("lexical-only", NO_KEY, 0), built
    assert f"self-learn index: lexical-only ({NO_KEY})" in r[1]["out"]
    assert s.json(r[2])["built"] is True
    selected = s.json(r[3])
    assert [row["id"] for row in selected["lessons"]] == [ids[0]], selected
    s.check_ledger()


# ------------------------------------------------------------- B3 canon writes

BEGIN = b"<!-- self-learn:begin"
USER_SEED = b"# Mine\r\n\r\nKeep this line.\r\n"
LOCAL_SEED = b"# Local\r\n\r\nMy own note.\r\n"
RULES_SEED = b"---\r\ndescription: Windows rules\r\n---\r\n# Windows rules\r\n"
NOTES_SEED = b"# Notes\r\n\r\nOld entry.\r\n"
SKILL = "w4-skill"
SKILL_MD = ("---\nname: {name}\ndescription: \"Use when checking the Windows port of the ledger verbs end to end.\"\n"
            "---\n\n# Windows port\n\nHow the pieces fit; the steps are in [the list](references/steps.md).\n")


def only_crlf(data: bytes) -> bool:
    """Windows keeps each file's CRLF; Linux writes the compiler's LF text."""
    if not data or not data.endswith(b"\n"):
        return False
    if os.name != "nt":
        return b"\r" not in data
    return b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"") and b"\r" not in data.replace(b"\r\n", b"")


def starts(data: bytes, seed: bytes) -> bool:
    return data.startswith(seed if os.name == "nt" else seed.replace(b"\r\n", b"\n"))


def is_link(path: Path) -> bool:
    if os.name == "nt":
        return os.path.isjunction(path)
    return path.is_symlink()


def write_draft(folder: Path, name: str) -> Path:
    (folder / "references").mkdir(parents=True)
    (folder / "SKILL.md").write_text(SKILL_MD.format(name=name), encoding="utf-8")
    (folder / "references" / "steps.md").write_text("# Steps\n\nOne row per step.\n", encoding="utf-8")
    return folder


def test_b3_canon_writes_in_a_crlf_profile(session):
    s = session
    p = s.proj
    (p / ".claude" / "rules").mkdir(parents=True)
    (p / "references").mkdir()
    (p / ".claude" / "rules" / "windows.md").write_bytes(RULES_SEED)
    (p / "references" / "notes.md").write_bytes(NOTES_SEED)
    s.git(p, "add", "--", ".claude/rules/windows.md", "references/notes.md")
    s.git(p, "commit", "-q", "-m", "rules and notes")
    (p / "CLAUDE.local.md").write_bytes(LOCAL_SEED)
    user_md = s.claude / "CLAUDE.md"
    user_md.write_bytes(USER_SEED)
    skills_root = s.root / "skills root"
    skills_root.mkdir()
    s.git(skills_root, "init", "-q")
    s.git(skills_root, "config", "core.autocrlf", "false")
    (skills_root / ".claude-plugin").mkdir()
    (skills_root / ".claude-plugin" / "marketplace.json").write_bytes(
        b'{\r\n  "name": "w4-skills",\r\n  "plugins": []\r\n}\r\n')
    s.git(skills_root, "add", "--", ".claude-plugin/marketplace.json")
    s.git(skills_root, "commit", "-q", "-m", "marketplace")
    (s.claude / "skills").mkdir()
    lessons = s.setup_lessons(5)
    user = s.json(s.script(["teach", "--user", "--no-push", "--json", "--fact", "User fact ö"])[0])["id"]
    project, local, rules, shelf, moved = lessons
    r = s.script(
        ["route", user, "--dest", "claude-md", "--no-push"],
        ["route", project, "--dest", "claude-md", "--no-push"],
        ["route", local, "--dest", "claude-md:local", "--no-push"],
        ["route", rules, "--dest", "claude-md:rules:windows", "--no-push"],
        ["route", shelf, "--dest", "reference:notes.md", "--no-push"],
        ["route", moved, "--dest", "claude-md", "--no-push"],
    )
    for path in (user_md, p / "CLAUDE.md", p / "CLAUDE.local.md", p / ".claude" / "rules" / "windows.md",
                 p / "references" / "notes.md"):
        data = path.read_bytes()
        assert only_crlf(data), path
    assert starts(user_md.read_bytes(), USER_SEED) and BEGIN in user_md.read_bytes()
    assert starts((p / "CLAUDE.local.md").read_bytes(), LOCAL_SEED)
    assert starts((p / "references" / "notes.md").read_bytes(), NOTES_SEED)
    assert s.git(p, "status", "--porcelain", "-z") == b""
    for rel in ("CLAUDE.md", ".claude/rules/windows.md", "references/notes.md"):  # the committed blob too
        assert s.git(p, "show", f"HEAD:{rel}") == (p / rel).read_bytes(), rel
    s.check_ledger()
    files = [user_md, *(p / n for n in ("CLAUDE.md", "CLAUDE.local.md", ".claude/rules/windows.md",
                                         "references/notes.md"))]
    before = {f: f.read_bytes() for f in files}
    # A hand edit takes the shelf's entry out (committed): recompile repairs it.
    notes = p / "references" / "notes.md"
    assert shelf.encode() in notes.read_bytes()
    notes.write_bytes(NOTES_SEED)
    s.git(p, "add", "--", "references/notes.md")
    s.git(p, "commit", "-q", "-m", "a hand edit dropped the entry")
    s.script(["recompile", "--no-push"])
    assert {f: f.read_bytes() for f in files} == before
    assert s.git(p, "show", "HEAD:references/notes.md") == before[notes]
    assert s.git(p, "status", "--porcelain", "-z") == b""
    # A second run has nothing to do.
    head, host_head = s.git(s.ledger, "rev-parse", "HEAD"), s.git(p, "rev-parse", "HEAD")
    s.script(["recompile", "--no-push"])
    assert {f: f.read_bytes() for f in files} == before
    assert s.git(s.ledger, "rev-parse", "HEAD") == head and s.git(p, "rev-parse", "HEAD") == host_head

    draft = write_draft(s.root / "draft", SKILL)
    loose = write_draft(s.claude / "skills" / "w4-loose", "w4-loose")
    r = s.script(
        ["host", "add", str(skills_root), "--skills-root"],
        ["skill", "write", SKILL, "--from", str(draft), "--no-push", "--json"],
        ["skill", "register", "w4-loose", "--note", "keep this skill current", "--json"],
        ["skill", "list", "--json"],
    )
    link = s.claude / "skills" / SKILL
    assert is_link(link) and (link / "SKILL.md").is_file()
    assert is_link(s.claude / "skills" / "w4-loose")
    market = (skills_root / ".claude-plugin" / "marketplace.json").read_bytes()
    assert SKILL.encode() in market and only_crlf(market)
    assert s.git(skills_root, "show", "HEAD:.claude-plugin/marketplace.json") == market
    r = s.script(
        ["skill", "rename", SKILL, "w4-renamed", "--no-push", "--json"],
        ["skill", "retire", "w4-renamed", "--no-push", "--json"],
        ["skill", "list", "--json"],
    )
    assert not os.path.lexists(link)
    market = (skills_root / ".claude-plugin" / "marketplace.json").read_bytes()
    assert b"w4-loose" in market and b"w4-renamed" not in market and only_crlf(market)
    assert s.git(skills_root, "show", "HEAD:.claude-plugin/marketplace.json") == market
    assert s.git(skills_root, "status", "--porcelain", "-z") == b""
    s.check_ledger()

    memory = s.root / "memory été"
    memory.mkdir()
    (memory / "MEMORY.md").write_bytes("- [One](one.md) — first\r\n- [Two](two.md) — second\r\n".encode())
    for name in ("one", "two"):
        (memory / f"{name}.md").write_bytes(
            f"---\r\nname: {name}\r\ndescription: Memory {name}\r\nmetadata:\r\n  type: project\r\n---\r\n"
            f"\r\nBody {name}.\r\n".encode())
    assert project.encode() in (p / "CLAUDE.md").read_bytes()  # precondition of the retire below
    sheet = s.root / "sheet.yaml"
    pending = s.json(s.script(["teach", "--project", "--no-push", "--json", "--fact", "Batch fact"])[0])["id"]
    hooked = s.json(s.script(["teach", "--project", "--no-push", "--json", "--fact", "Hook fact"])[0])["id"]
    sheet.write_text(f"version: 1\nitems:\n  - id: {pending}\n    verb: route\n    dest: claude-md\n"
                     f"  - id: {hooked}\n    verb: route\n    dest: hook\n", encoding="utf-8")
    r = s.script(
        ["replace", user, "--fact", "Rewritten user fact", "--because", "clearer wording", "--no-push"],
        ["retire", project, "--covered-by", "claude-md:team-notes", "--no-push"],
        ["reroute", moved, "--dest", "claude-md:local", "--no-push"],
        (["batch", str(sheet), "--no-push", "--json"], 8),  # EXIT_BATCH_PARTIAL
        ["import", "--memory", str(memory)],
        ["list", "--json"],
    )
    batch = r[3]
    # With hooks switched on (S-193) a person's batch refuses a
    # hook route line with S-29's sentence on both systems.
    hook_refusal = f"{hooked}: a hook route is refused inside a batch (S-29)"
    assert hook_refusal in batch["out"] + batch["err"], batch
    assert show(s, pending)["status"] == "routed" and show(s, hooked)["status"] == "pending"
    assert b"Rewritten user fact" in user_md.read_bytes() and only_crlf(user_md.read_bytes())
    assert starts((p / "CLAUDE.md").read_bytes(), "# Projet été\r\n".encode())
    assert project.encode() not in (p / "CLAUDE.md").read_bytes()
    assert moved.encode() in (p / "CLAUDE.local.md").read_bytes()
    one = next(row["id"] for row in s.json(r[-1]) if "Memory one" in row["title"])
    two = next(row["id"] for row in s.json(r[-1]) if "Memory two" in row["title"])
    # A record whose origin names a file outside the memory folder on Windows
    # (a backslash is an ordinary character in a Linux file name), with an
    # identical copy there: prune must never reach it.
    outside = memory.parent / "two-outside.md"
    outside.write_bytes((memory / "two.md").read_bytes())
    two_record = record_path(s, two)
    text = two_record.read_bytes()
    assert b"memory/two.md#" in text
    two_record.write_bytes(text.replace(b"memory/two.md#", b"memory/..\\two-outside.md#"))
    s.git(s.ledger, "add", "--", two_record.relative_to(s.ledger).as_posix())
    s.git(s.ledger, "commit", "-q", "-m", "an origin from another machine")
    index_before = (memory / "MEMORY.md").read_bytes()
    s.script(["reject", one, "--no-push"], ["reject", two, "--no-push"], ["prune-memory", str(memory)])
    assert not (memory / "one.md").exists() and (memory / "two.md").exists()
    assert outside.read_bytes() == (memory / "two.md").read_bytes()
    assert index_before.startswith("- [One](one.md) — first\r\n".encode())
    assert starts((memory / "MEMORY.md").read_bytes(), "- [Two](two.md) — second\r\n".encode())
    assert s.git(p, "status", "--porcelain", "-z") == b""
    s.check_ledger()


# ------------------------------------------------- hook destinations, Windows


HOOK_PROPOSAL = """destination: hook
rationale: an invented guard for the Windows fixture
model: invented-model
analyzed_at: 2026-11-01T00:00:00Z
hook:
  tools: [Edit, Write]
  path_regex: '\\.storage/'
  deny_message: stop the service first
examples:
  allow:
    - {tool_name: Edit, tool_input: {file_path: /x/config.yaml}}
  deny:
    - {tool_name: Edit, tool_input: {file_path: /x/.storage/a}}
"""
GUARD = b"#!/usr/bin/env bash\n# an invented guard placed on another machine\nexit 0\n"
REFUSED = "the hook destination is unavailable in Windows capture mode"


def as_hook(s: Session, rid: str, script_path: str, *, warn: bool = False) -> bytes:
    """Rewrite routed *rid* as a hook lesson routed on another machine (a
    ledger cloned from Linux), committed; returns the record's bytes."""
    record = record_path(s, rid)
    text = record.read_bytes()
    assert b"  destination: claude-md\n" in text
    mode = b"    mode: warn\n    event: PreToolUse\n    warn_message: check first\n" if warn else b""
    text = text.replace(
        b"  destination: claude-md\n",
        b"  destination: hook\n  hook:\n" + mode + b"    script_path: " + script_path.encode()
        + b"\n    script: 'exit 0'\n", 1)
    record.write_bytes(text)
    s.git(s.ledger, "add", "--", record.relative_to(s.ledger).as_posix())
    s.git(s.ledger, "commit", "-q", "-m", f"{rid} is a hook lesson from another machine")
    return text


@windows
def test_windows_hook_destinations_refuse_before_writing(tmp_path):
    trace = tmp_path / "trace.txt"
    s = Session(tmp_path.resolve(), W4_TRACE=str(trace), W4_POISON_HOOKS="1", W4_HOOKS_OFF="1")
    skills_root = s.root / "skills root"
    skills_root.mkdir()
    s.git(skills_root, "init", "-q")
    (skills_root / ".claude-plugin").mkdir()
    (skills_root / ".claude-plugin" / "marketplace.json").write_bytes(b'{\n  "name": "w4",\n  "plugins": []\n}\n')
    (skills_root / "hooks" / "self-learn").mkdir(parents=True)
    (skills_root / "hooks" / "self-learn" / "guard.sh").write_bytes(GUARD)
    s.git(skills_root, "add", "--", ".")
    s.git(skills_root, "commit", "-q", "-m", "a placed guard")
    fresh, hooked, plain, proposed, extra, held, retiring, superseding, rerouting = s.setup_lessons(9)
    movers = (held, retiring, superseding, rerouting)  # hook lessons a sheet line moves
    s.script(["host", "add", str(skills_root), "--skills-root"],
             ["route", hooked, "--dest", "claude-md", "--no-push"],
             *[["route", rid, "--dest", "claude-md", "--no-push"] for rid in movers],
             ["route", plain, "--dest", "claude-md:local", "--no-push"],
             ["route", extra, "--dest", "claude-md:local", "--no-push"])
    # `plain` and `extra` go to another file than `hooked` did, so recompile has
    # no claude-md block of `hooked`'s old target to rebuild once it is a hook.
    hooked_bytes = as_hook(s, hooked, "hooks/self-learn/guard.sh", warn=True)
    mover_bytes = {rid: as_hook(s, rid, f"hooks/self-learn/{rid}.sh") for rid in movers}
    sibling = record_path(s, proposed).parent.parent / "proposals" / f"{proposed}.yaml"
    sibling.parent.mkdir(exist_ok=True)
    sibling.write_bytes(HOOK_PROPOSAL.encode("utf-8"))
    s.git(s.ledger, "add", "--", sibling.relative_to(s.ledger).as_posix())
    s.git(s.ledger, "commit", "-q", "-m", "a hook proposal written on Linux")
    # A recorded pending placement of the warning hook (this machine's cache).
    locate = subprocess.run([sys.executable, "-c", "import sys; from self_learn import hook_pending; "
                             "print(hook_pending.path_for(sys.argv[1]))", str(s.ledger)],
                            env={k: v for k, v in s.env.items() if not k.startswith("W4_")},
                            capture_output=True, text=True, timeout=60, check=True)
    pending_file = Path(locate.stdout.strip())
    pending_file.parent.mkdir(parents=True, exist_ok=True)
    pending_file.write_text(json.dumps({hooked: {"placed_sha256": None, "missing": True}}), encoding="utf-8")
    pending_bytes = pending_file.read_bytes()
    s.script(["telemetry", "note", "offer-made"])  # a nonempty spool a refusal must not flush
    s.check_ledger()
    # A live sentinel, which a heartbeat would touch.
    held_out = s.script(["sentinel", "hold"])[0]["out"]
    assert held_out.startswith("sentinel held: "), held_out
    sentinel = Path(held_out.split(": ", 1)[1].strip())
    sentinel_state = (sentinel.stat().st_mtime_ns, sentinel.read_bytes())
    trace.unlink(missing_ok=True)
    head = s.git(s.ledger, "rev-parse", "HEAD")
    host_head, root_head = s.git(s.proj, "rev-parse", "HEAD"), s.git(skills_root, "rev-parse", "HEAD")
    lessons_before = {row["id"] for row in s.json(s.script(["list", "--json"])[0])}
    trace.unlink(missing_ok=True)
    # Every guard is checked on its own (no early stop), so one run shows each.
    replacing = ["--fact", "A replacement fact", "--because", "clearer wording", "--no-push"]
    refusals = [
        ("route to a hook", fresh, ["route", fresh, "--dest", "hook", "--no-push"]),
        ("route inferred from a hook proposal", proposed, ["route", proposed, "--no-push"]),
        ("retire a hook lesson", hooked, ["retire", hooked, "--covered-by", "claude-md:team-notes", "--no-push"]),
        ("reroute from a hook", hooked, ["reroute", hooked, "--dest", "claude-md:local", "--no-push"]),
        ("reroute to a hook", plain, ["reroute", plain, "--dest", "hook", "--no-push"]),
        ("supersede a hook lesson", hooked, ["supersede", hooked, plain, "--no-push"]),
        ("teach superseding a hook lesson", hooked,
         ["teach", "--project", "--route", "--dest", "claude-md", "--supersedes", hooked, "--no-push",
          "--fact", "Replacement of the hook lesson"]),
        ("replace a hook lesson", hooked, ["replace", hooked, *replacing]),
        ("replace merging a hook lesson", held, ["replace", plain, "--also", extra, "--also", held, *replacing]),
        ("replace into a hook", plain, ["replace", plain, "--dest", "hook", *replacing]),
        ("validate a hook proposal", proposed, ["proposal", "validate", proposed]),
    ]
    r = s.script(*[(argv, None) for _, _, argv in refusals],
                 (["teach", "--project", "--dest", "hook", "--fact", "Hook by teach"], None),
                 (["hook", "activate", hooked], None))
    problems = []
    for (label, rid, argv), result in zip(refusals, r):
        why = f"{rid}: a hook proposal is not validated on this platform: {REFUSED}" if argv[0] == "proposal" \
            else f"{rid}: {REFUSED}"
        if result["rc"] != 1 or why not in result["err"]:
            problems.append(f"{label}: " + json.dumps(result, ensure_ascii=True))
    for result, verb in ((r[-2], "teach"), (r[-1], "hook")):
        if (result["rc"], result["err"]) != (1, f"self-learn {verb}: unavailable in Windows capture mode\n"):
            problems.append(f"{verb}: " + json.dumps(result, ensure_ascii=True))
    # Decided before any write: no sentinel hold or heartbeat, no spool flush,
    # no pending capture, nothing committed, nothing new in the ledger.
    traced = trace.read_text(encoding="utf-8").split() if trace.exists() else []
    if traced:
        problems.append(f"a refusal reached {sorted(set(traced))}")
    if (sentinel.stat().st_mtime_ns, sentinel.read_bytes()) != sentinel_state:
        problems.append("a refusal touched the live sentinel")
    if sibling.read_bytes() != HOOK_PROPOSAL.encode("utf-8"):
        problems.append("proposal validate stamped the hook proposal")
    if s.git(s.ledger, "rev-parse", "HEAD") != head:
        problems.append("a refusal moved the ledger's HEAD")
    if {row["id"] for row in s.json(s.script(["list", "--json"])[0])} != lessons_before:
        problems.append("a refusal captured a lesson")
    # Positive control: the spool was not empty, so the flush commits.
    s.script(["telemetry", "flush"], ["sentinel", "release"])
    if s.git(s.ledger, "rev-parse", "HEAD") == head:
        problems.append("control: the telemetry flush committed nothing")
    head = s.git(s.ledger, "rev-parse", "HEAD")

    # Reads of the hook proposal report it unvalidated without running grep;
    # a batch never reports a hook line as applied; premise probes Windows
    # cannot run refuse their line; recompile leaves the warning hook alone.
    sheet = s.root / "sheet.yaml"
    sheet.write_text(
        f"version: 1\nitems:\n"
        f"  - id: {extra}\n    verb: premises\n    action: set\n    premises:\n"
        f"      - {{id: p1, claim: the lesson is written down, probe: null}}\n"
        f"  - id: {plain}\n    verb: premises\n    action: set\n    premises:\n"
        f"      - id: p1\n        claim: the agent unit is not bound to the bus\n"
        f"        probe: {{kind: systemd-show, scope: user, unit: example-agent.service, property: BindsTo}}\n"
        f"        holds_if: absent\n        match: example-bus.service\n"
        f"  - id: {hooked}\n    verb: route\n    dest: hook\n"
        f"  - id: {held}\n    verb: defer\n", encoding="utf-8")  # a hook lesson's correction line
    plain_before = record_path(s, plain).read_bytes()
    r = s.script(
        (["show", proposed, "--json"], None), (["list", "--json"], None), (["status", "--json"], None),
        (["status", "--fast"], None),
        (["route", proposed, "--dry-run"], None),
        (["batch", str(sheet), "--dry-run", "--json"], None),
        ["telemetry", "note", "offer-made"],  # the batch's own flush commits this
    )
    batch_head = s.git(s.ledger, "rev-parse", "HEAD")
    r = [*r, *s.script((["batch", str(sheet), "--no-push", "--json"], None))]
    flushed = s.git(s.ledger, "diff", "--name-only", "-z", batch_head.decode().strip(), "HEAD").split(b"\0")
    if not any(path.startswith(b"telemetry/") for path in flushed):
        problems.append(f"the batch with a refused line did not flush the spool: {flushed}")
    # Fix round 3: lines that retire, supersede or reroute a hook lesson, a
    # hook lesson's reconsider defer and a route to a hook, alone in a sheet,
    # are each refused before its verb runs: the batch's own hold is the only
    # one taken.
    movers_sheet = s.root / "movers.yaml"
    movers_sheet.write_text(
        f"version: 1\nitems:\n"
        f"  - id: {retiring}\n    verb: retire\n    covered_by: claude-md:team-notes\n"
        f"  - id: {superseding}\n    verb: supersede\n    new_id: {fresh}\n"
        f"  - id: {rerouting}\n    verb: route\n    dest: claude-md:local\n"
        f"  - id: {held}\n    verb: defer\n"
        f"  - id: {hooked}\n    verb: route\n    dest: hook\n", encoding="utf-8")
    movers_ids = {retiring, superseding, rerouting, held, hooked}
    (preview,) = s.script((["batch", str(movers_sheet), "--dry-run", "--json"], None))
    trace.unlink(missing_ok=True)
    (applied,) = s.script((["batch", str(movers_sheet), "--no-push", "--json"], None))
    holds = trace.read_text(encoding="utf-8").split().count("hold") if trace.exists() else 0
    for label, result, state in (("movers --dry-run", preview, "would-refuse"), ("movers", applied, "refused")):
        try:
            items = s.json(result)["items"]
        except (ValueError, KeyError):
            problems.append(f"{label}: " + json.dumps(result, ensure_ascii=True))
            continue
        if {(i["id"], i["state"]) for i in items} != {(rid, state) for rid in movers_ids}:
            problems.append(f"{label}: states {sorted((i['id'], i['state']) for i in items)}")
        for item in items:
            if f"{item['id']}: {REFUSED}" not in str(item.get("detail")):
                problems.append(f"{label}: {item}")
    if holds != 1:
        problems.append(f"movers: {holds} sentinel holds, so a line reached its verb's hold")
    r = [*r, *s.script((["recompile", "--no-push"], None))]
    del r[6]  # the telemetry note
    for result in r[:4]:
        if result["rc"] != 0:
            problems.append("a read of the hook proposal: " + json.dumps(result, ensure_ascii=True))
    if sibling.read_bytes() != HOOK_PROPOSAL.encode("utf-8"):
        problems.append("the hook proposal was stamped or changed")
    if REFUSED not in r[4]["out"] + r[4]["err"]:
        problems.append("route --dry-run: " + json.dumps(r[4], ensure_ascii=True))
    for label, result, done in (("batch --dry-run", r[5], "would-apply"), ("batch", r[6], "applied")):
        try:
            states = {(i["id"], i["state"]): i for i in s.json(result)["items"]}
        except (ValueError, KeyError):
            problems.append(f"{label}: " + json.dumps(result, ensure_ascii=True))
            continue
        refused_state = "would-refuse" if done == "would-apply" else "refused"
        wanted = {(extra, done), (plain, refused_state), (hooked, refused_state), (held, refused_state)}
        if set(states) != wanted:
            problems.append(f"{label}: states {sorted(states)}")
        for (rid, state), item in states.items():
            if rid == plain and "unavailable on Windows: systemd-show" not in str(item.get("detail")):
                problems.append(f"{label}: the systemd premise line: {item}")
            if rid in (hooked, held) and f"{rid}: {REFUSED}" not in str(item.get("detail")):
                problems.append(f"{label}: the hook line: {item}")
    if record_path(s, plain).read_bytes() != plain_before:
        problems.append("the refused premise line changed its lesson")
    recompiled = r[7]
    if recompiled["rc"] != 0 or f"{hooked}: {REFUSED}" not in recompiled["out"] + recompiled["err"]:
        problems.append("recompile: " + json.dumps(recompiled, ensure_ascii=True))
    if record_path(s, hooked).read_bytes() != hooked_bytes or any(
            record_path(s, rid).read_bytes() != data for rid, data in mover_bytes.items()):
        problems.append("a hook lesson's stored bytes changed")
    if pending_file.read_bytes() != pending_bytes:
        problems.append("the pending placement changed")
    if (skills_root / "hooks" / "self-learn" / "guard.sh").read_bytes() != GUARD:
        problems.append("the placed guard changed")
    if s.git(s.proj, "rev-parse", "HEAD") != host_head or s.git(skills_root, "rev-parse", "HEAD") != root_head:
        problems.append("a host repository moved")
    observed = s.observed.read_text(encoding="utf-8").split()
    if set(observed) - {"git", "git.exe"}:
        problems.append(f"children: {sorted(set(observed))}")
    assert problems == []
    # Only the premises line on `extra` (and its telemetry) reached the ledger.
    changed = s.git(s.ledger, "diff", "--name-only", "-z", head.decode().strip(), "HEAD").split(b"\0")
    assert {path for path in changed if path and not path.startswith(b"telemetry/")} == {
        record_path(s, extra).relative_to(s.ledger).as_posix().encode()}, changed
    assert show(s, fresh)["status"] == "pending" and show(s, hooked)["status"] == "routed"
    assert all(show(s, rid)["status"] == "routed" for rid in movers)
    s.check_ledger()


IN_PROCESS = """import json, subprocess, sys
from self_learn import cli
from self_learn import _windows_integration as win

fresh, other, third, home = sys.argv[1:5]

def head():
    return subprocess.run(["git", "-C", home, "rev-parse", "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()

def changed(a, b):
    out = subprocess.run(["git", "-C", home, "diff", "--name-only", a, b], capture_output=True, text=True,
                         check=True).stdout
    return out.split()

early = win.runtime_refusal
win.runtime_refusal = lambda args, home: None  # the verb's own refusal decides
h0 = head()
refused = cli.main(["route", fresh, "--dest", "hook", "--no-push"])
h1 = head()
win.runtime_refusal = early
shown = cli.main(["show", other, "--json"])  # reads the hook proposal: not validated here
routed = cli.main(["route", other, "--dest", "claude-md:rules:w4", "--no-push"])
h2 = head()
# A route inferring its destination from a hook proposal, refused inside
# the verb (the proposal check raises while the sibling is read).
win.runtime_refusal = lambda args, home: None
cli.main(["telemetry", "note", "offer-made"])
h5 = head()
inferred = cli.main(["route", third, "--no-push"])
h6 = head()
win.runtime_refusal = early
# A proposal that was no hook when validated and is one when stamped (the
# race the lock does not bind): the stamp refuses, and nothing is flushed.
from self_learn import selfcheck
selfcheck.validate_proposal = lambda *args, **kwargs: None
win.runtime_refusal = lambda args, home: None
cli.main(["telemetry", "note", "offer-made"])
h3 = head()
raced = cli.main(["proposal", "validate", third])
h4 = head()
print(json.dumps({"refused": refused, "refused_flushed": h1 != h0, "shown": shown, "routed": routed,
                  "routed_changed": changed(h1, h2), "raced": raced, "raced_flushed": h4 != h3,
                  "inferred": inferred, "inferred_flushed": h6 != h5}))
"""


@windows
def test_windows_refusal_state_belongs_to_one_command(tmp_path):
    """Round 2's MAJOR and MINOR: a platform refusal keeps its own command's
    epilogue from flushing; a later command in the same interpreter,
    including one whose proposal read met a hook proposal, flushes as usual;
    a proposal that becomes a hook between validation and stamping is
    refused at the stamp, unstamped and unflushed."""
    s = Session(tmp_path.resolve(), W4_HOOKS_OFF="1")
    (s.proj / ".claude" / "rules").mkdir(parents=True)
    (s.proj / ".claude" / "rules" / "w4.md").write_bytes(b"# W4 rules\n")
    s.git(s.proj, "add", "--", ".claude/rules/w4.md")
    s.git(s.proj, "commit", "-q", "-m", "rules")
    fresh, other, third = s.setup_lessons(3)
    siblings = [record_path(s, rid).parent.parent / "proposals" / f"{rid}.yaml" for rid in (other, third)]
    for sibling in siblings:
        sibling.parent.mkdir(exist_ok=True)
        sibling.write_bytes(HOOK_PROPOSAL.encode("utf-8"))
        s.git(s.ledger, "add", "--", sibling.relative_to(s.ledger).as_posix())
    s.git(s.ledger, "commit", "-q", "-m", "hook proposals written on Linux")
    s.script(["telemetry", "note", "offer-made"])  # a nonempty spool
    proc = subprocess.run([sys.executable, "-c", IN_PROCESS, fresh, other, third, str(s.ledger)], cwd=s.proj,
                          env=s.env, capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert (result["refused"], result["refused_flushed"]) == (1, False), (result, proc.stderr)
    assert f"{fresh}: {REFUSED}" in proc.stderr
    assert (result["shown"], result["routed"]) == (0, 0), (result, proc.stderr)
    assert any(path.startswith("telemetry/") for path in result["routed_changed"]), result
    assert result["inferred"] != 0 and result["inferred_flushed"] is False, (result, proc.stderr)
    assert result["raced"] != 0 and result["raced_flushed"] is False, (result, proc.stderr)
    assert "self-learn proposal validate: a hook proposal is not validated on this platform" in proc.stderr, \
        proc.stderr
    assert siblings[1].read_bytes() == HOOK_PROPOSAL.encode("utf-8")  # not stamped
    assert show(s, other)["status"] == "routed" and show(s, fresh)["status"] == "pending"
    s.check_ledger()


def registry_text(s: Session) -> bytes:
    return (s.ledger / "hosts.yaml").read_bytes()


SHARED = "a registry shared between platforms is not supported for host changes yet"
REGISTER = """import sys
from pathlib import Path
from self_learn import hosts
hosts.names.user_home = lambda: Path(sys.argv[1])
try:
    hosts.register_plain_project(sys.argv[2], sys.argv[3], note="self-learn registers a plain project")
except hosts.HostsError as exc:
    print(exc, file=sys.stderr)
    sys.exit(1)
"""


@windows
def test_windows_registry_refuses_a_registry_shared_with_linux(session):
    """Fix round 2 (gate BLOCKER and the registry MAJORs, as re-ruled): every
    command that rewrites the registry refuses, before any write, while it
    holds a path spelled for Linux; reads keep the local view. On a registry
    with no such path, a rebind still needs a bucket recording the old path
    or a registered old path (round 1's MAJOR 7)."""
    s = session
    s.setup_lessons(1)
    local = registry_text(s)
    text = local.decode("utf-8")
    assert text.startswith("skills_root:") and "\nprojects:\n" in text, text
    local_block = text.split("\nprojects:\n", 1)[1]
    indent = local_block[: local_block.index("- ")]
    seeded = (b"skills_root: /srv/linux/skills\nprojects:\n" + local_block.encode("utf-8")
              + f"{indent}- path: /srv/linux/beta\n{indent}  mode: plain\n".encode())
    (s.ledger / "hosts.yaml").write_bytes(seeded)
    s.git(s.ledger, "add", "--", "hosts.yaml")
    s.git(s.ledger, "commit", "-q", "-m", "a registry shared with a Linux machine")
    folders = {name: s.root / name for name in ("plain", "unborn", "skills root", "moved", "spare")}
    for name, folder in folders.items():
        folder.mkdir()
        if name in ("skills root", "moved"):
            s.git(folder, "init", "-q")
    head = s.git(s.ledger, "rev-parse", "HEAD")
    problems = []  # each writer is checked on its own, so one run shows each
    writers = [
        ("host add, plain project", ["host", "add", str(folders["plain"]), "--mode", "plain"]),
        ("host add --init", ["host", "add", str(folders["unborn"]), "--init"]),
        ("host add, skills root", ["host", "add", str(folders["skills root"]), "--skills-root"]),
        ("host set-mode", ["host", "set-mode", str(s.proj), "plain", "--note", "plain host"]),
        ("host rebind", ["host", "rebind", str(s.proj), str(folders["moved"]), "--note", "moved"]),
        ("host remove", ["host", "remove", str(s.proj), "--note", "not a project any more"]),
    ]
    results = s.script(*[(argv, None) for _, argv in writers])
    for (label, _), result in zip(writers, results):
        if result["rc"] == 0 or SHARED not in result["err"] or "/srv/linux/skills" not in result["err"]:
            problems.append(f"{label}: " + json.dumps(result, ensure_ascii=True))
    registered = subprocess.run([sys.executable, "-c", REGISTER, str(s.root), str(s.ledger), str(folders["plain"])],
                                env=s.env, capture_output=True, text=True, timeout=120)
    if registered.returncode == 0 or SHARED not in registered.stderr:
        problems.append(f"plain registration: {registered.returncode} {registered.stderr!r}")
    if registry_text(s) != seeded or s.git(s.ledger, "rev-parse", "HEAD") != head:
        problems.append("a refused writer changed the registry or the ledger")
    for folder in (*folders.values(), s.proj):
        if (folder / ".self-learn-host").exists():
            problems.append(f"a marker was written in {folder.name}")
    if (folders["unborn"] / ".git").exists():
        problems.append("--init initialized a repository")
    # Reads keep the local view.
    listed = s.script(["host", "list"])[0]["out"]
    if str(s.proj) not in listed:
        problems.append("host list: " + listed)
    assert problems == []

    # Round 1's MAJOR 7, on a registry with no Linux path.
    (s.ledger / "hosts.yaml").write_bytes(local)
    s.git(s.ledger, "add", "--", "hosts.yaml")
    s.git(s.ledger, "commit", "-q", "-m", "this machine's registry only")
    hosts = {name: s.root / name for name in ("third", "fourth", "third moved", "fourth moved")}
    for name in ("third", "fourth"):
        hosts[name].mkdir()
        s.git(hosts[name], "init", "-q")
    s.script(["host", "add", str(folders["plain"]), "--mode", "plain"],  # control: writers work again
             ["host", "add", str(hosts["third"])], ["host", "add", str(hosts["fourth"])])
    for name in ("third", "fourth"):
        s.script(["teach", "--project", "--no-push", "--fact", f"Fact in {name}"], cwd=hosts[name])
    hosts["third"].rename(hosts["third moved"])
    s.script(["host", "rebind", str(hosts["third"]), str(hosts["third moved"]), "--note", "moved"])
    listed = s.script(["host", "list"])[0]["out"]
    assert str(hosts["third moved"]) in listed and str(hosts["third"]) + "\n" not in listed + "\n"

    def refused(label, step, why):
        before, head = registry_text(s), s.git(s.ledger, "rev-parse", "HEAD")
        (result,) = s.script((step, None))
        if result["rc"] == 0 or why not in result["err"]:
            problems.append(f"{label}: " + json.dumps(result, ensure_ascii=True))
        if registry_text(s) != before or s.git(s.ledger, "rev-parse", "HEAD") != head:
            problems.append(f"{label}: the registry or the ledger changed")

    # An old path with no bucket that was never registered.
    refused("rebind of an unknown path",
            ["host", "rebind", str(s.root / "never here"), str(folders["spare"]), "--note", "x"],
            "no registered project at that path")
    # A bucket whose metadata records another project than its path.
    metas = [m for m in (s.ledger / "projects").glob("*/meta.yaml")
             if hosts["fourth"].name.encode() in m.read_bytes()]
    assert len(metas) == 1, metas
    meta = metas[0]
    data = meta.read_bytes()
    lines_b = [b"path: 'C:\\elsewhere\\project'" if line.startswith(b"path:") else line for line in data.split(b"\n")]
    assert lines_b != data.split(b"\n")
    meta.write_bytes(b"\n".join(lines_b))
    s.git(s.ledger, "add", "--", meta.relative_to(s.ledger).as_posix())
    s.git(s.ledger, "commit", "-q", "-m", "a bucket copied from another project")
    hosts["fourth"].rename(hosts["fourth moved"])
    refused("rebind through mismatched metadata",
            ["host", "rebind", str(hosts["fourth"]), str(hosts["fourth moved"]), "--note", "x"],
            "records another project path")
    assert problems == []
    s.check_ledger()


@windows
def test_windows_skill_operations_keep_hook_files(session):
    """Gate BLOCKER 2 and round 2's MAJOR: retire, rename and veto
    --rename-to refuse before the global script audit and their first write
    when the plugin holds hook files (in any letter case) or a hook lesson's
    recorded script; a loose skill that registers hooks is not adopted; a
    write never redeploys or relinks a skill whose SKILL.md now declares
    hooks."""
    s = session
    s.env["W4_HOOKS_OFF"] = "1"
    skills_root = s.root / "skills root"
    skills_root.mkdir()
    s.git(skills_root, "init", "-q")
    (skills_root / ".claude-plugin").mkdir()
    (skills_root / ".claude-plugin" / "marketplace.json").write_bytes(b'{\n  "name": "w4",\n  "plugins": []\n}\n')
    s.git(skills_root, "add", "--", ".")
    s.git(skills_root, "commit", "-q", "-m", "marketplace")
    (s.claude / "skills").mkdir()
    (lesson,) = s.setup_lessons(1)
    s.script(["host", "add", str(skills_root), "--skills-root"])
    for name in ("w4-hooked", "w4-recorded", "w4-cased", "w4-declared"):
        draft = write_draft(s.root / f"draft {name}", name)
        s.script(["skill", "write", name, "--from", str(draft), "--no-push", "--json"])
    (skills_root / "plugins" / "w4-hooked" / "hooks").mkdir()
    (skills_root / "plugins" / "w4-hooked" / "hooks" / "guard.sh").write_bytes(GUARD)
    (skills_root / "plugins" / "w4-cased" / "Hooks").mkdir()
    (skills_root / "plugins" / "w4-cased" / "Hooks" / "guard.sh").write_bytes(GUARD)
    # The maintainer declares hooks in a deployed skill, and its link is gone.
    declared = skills_root / "plugins" / "w4-declared" / "skills" / "w4-declared" / "SKILL.md"
    data = declared.read_bytes()
    close = re.compile(rb"\r?\n---\r?\n").search(data, 3)  # the line that closes the frontmatter
    assert close is not None, data
    eol = close.group(0)[: close.group(0).index(b"-")]
    at = close.start() + len(eol)
    declared.write_bytes(data[:at] + b"hooks:" + eol + b"  PreToolUse: []" + eol + data[at:])
    assert b"hooks:" in declared.read_bytes()
    link = s.claude / "skills" / "w4-declared"
    assert is_link(link)
    os.rmdir(link) if os.name == "nt" else link.unlink()
    (skills_root / "plugins" / "w4-recorded" / "bin").mkdir()
    (skills_root / "plugins" / "w4-recorded" / "bin" / "guard.sh").write_bytes(GUARD)
    s.git(skills_root, "add", "--", ".")
    s.git(skills_root, "commit", "-q", "-m", "guards placed on another machine")
    s.script(["route", lesson, "--dest", "claude-md:local", "--no-push"])
    as_hook(s, lesson, "plugins/w4-recorded/bin/guard.sh")
    loose = s.claude / "skills" / "w4-hooky"
    write_draft(loose, "w4-hooky")
    (loose / "SKILL.md").write_text(SKILL_MD.format(name="w4-hooky").replace(
        "---\n\n#", "hooks:\n  PreToolUse: []\n---\n\n#", 1), encoding="utf-8")
    loose_before = {p.relative_to(loose): p.read_bytes() for p in loose.rglob("*") if p.is_file()}
    s.check_ledger()
    head, root_head = s.git(s.ledger, "rev-parse", "HEAD"), s.git(skills_root, "rev-parse", "HEAD")
    s.env["W4_POISON_AUDIT"] = "1"  # the refusal comes before the global script audit
    r = s.script(
        (["skill", "retire", "w4-hooked", "--no-push"], None),
        (["skill", "rename", "w4-hooked", "w4-other", "--no-push"], None),
        (["skill", "veto", "w4-hooked", "--rename-to", "w4-other", "--note", "a better name", "--no-push"], None),
        (["skill", "retire", "w4-recorded", "--no-push"], None),
        (["skill", "retire", "w4-cased", "--no-push"], None),
        (["skill", "rename", "w4-cased", "w4-cased-two", "--no-push"], None),
        (["skill", "retire", "w4-declared", "--no-push"], None),
        (["skill", "write", "w4-declared", "--from", str(s.root / "draft w4-declared"), "--no-push"], None),
        (["skill", "register", "w4-hooky", "--note", "keep it current"], None),
    )
    del s.env["W4_POISON_AUDIT"]
    problems = [json.dumps(result, ensure_ascii=True) for result in r
                if result["rc"] == 0 or REFUSED not in result["out"] + result["err"]]
    assert problems == []
    assert not os.path.lexists(link)  # the write did not relink it
    assert s.git(s.ledger, "rev-parse", "HEAD") == head
    assert s.git(skills_root, "rev-parse", "HEAD") == root_head
    assert s.git(skills_root, "status", "--porcelain", "-z") == b""
    for rel in ("plugins/w4-hooked/hooks/guard.sh", "plugins/w4-recorded/bin/guard.sh",
                "plugins/w4-cased/Hooks/guard.sh"):
        assert (skills_root / rel).read_bytes() == GUARD
    assert {p.relative_to(loose): p.read_bytes() for p in loose.rglob("*") if p.is_file()} == loose_before
    assert not is_link(loose)
    s.check_ledger()


# ------------------------------------------- marketplace bytes, in process


def test_marketplace_text_keeps_each_lines_own_ending(tmp_path):
    """Gate MINOR 1: a rename changes the name and source lines; the line
    between them keeps its own ending, whatever the file's majority."""
    from self_learn._windows_integration import marketplace_text

    path = tmp_path / "marketplace.json"
    mixed = (b'{\r\n  "plugins": [\r\n    {\r\n      "name": "old",\r\n      "description": "kept",\n'
             b'      "source": "./plugins/old"\r\n    }\r\n  ]\r\n}\r\n')
    for original in (mixed, mixed.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")):
        path.write_bytes(original)
        renamed = original.replace(b'"old"', b'"new"').replace(b"plugins/old", b"plugins/new")
        text = renamed.decode().replace("\r\n", "\n")
        assert marketplace_text(path, text).encode() == renamed
        assert marketplace_text(path, original.decode()).encode() == original  # nothing changed
    path.write_bytes(b'{\r\n  "a": 1\n}\r\n')  # an added line takes the majority ending
    assert marketplace_text(path, '{\n  "a": 1,\n  "b": 2\n}\n') == '{\r\n  "a": 1,\n  "b": 2\r\n}\r\n'
    assert marketplace_text(tmp_path / "missing.json", "{\r\n}\r\n") == "{\n}\n"


def _skill_env(tmp_path, monkeypatch, autocrlf: str, marketplace: bytes | None = None):
    import test_skill_write as sk1

    tmp_path.mkdir(parents=True, exist_ok=True)
    env = sk1.Env(tmp_path, monkeypatch)
    git(env.root, "config", "core.autocrlf", autocrlf)
    # (write_text already wrote the seed with CRLF on Windows: normalize first)
    seed = env.marketplace.read_bytes().replace(b"\r\n", b"\n")
    data = seed.replace(b"\n", b"\r\n") if marketplace is None else marketplace
    env.marketplace.write_bytes(data)
    git(env.root, "add", "--renormalize", "--", ".claude-plugin/marketplace.json")
    git(env.root, "commit", "-q", "--allow-empty", "-m", "marketplace as a Windows editor saved it")
    return sk1, env


@windows
def test_windows_identical_marketplace_bytes_are_not_a_change(tmp_path, monkeypatch):
    """Gate MAJOR 8: a repeated write is a no-op, and a retry after an
    interrupted write accepts its own CRLF bytes already on disk."""
    from self_learn import skill_writer

    sk1, env = _skill_env(tmp_path, monkeypatch, "false")
    first = skill_writer.write(env.home, sk1.NAME, sk1.draft(), case=None, by="human", no_push=True)
    assert first.ok, first
    market = env.marketplace.read_bytes()
    assert only_crlf(market) and git(env.root, "show", "HEAD:.claude-plugin/marketplace.json") == market
    count = env.count(env.root)
    again = skill_writer.write(env.home, sk1.NAME, sk1.draft(), case=None, by="human", no_push=True)
    assert again.ok, again
    assert env.count(env.root) == count and env.marketplace.read_bytes() == market
    # The state an interruption after the files and before the commit leaves.
    git(env.root, "reset", "-q", "--soft", "HEAD~1")
    git(env.root, "reset", "-q")
    assert b".claude-plugin/marketplace.json" in git(env.root, "status", "--porcelain")
    retry = skill_writer.write(env.home, sk1.NAME, sk1.draft(), case=None, by="human", no_push=True)
    assert retry.ok, retry
    assert env.marketplace.read_bytes() == market
    assert git(env.root, "show", "HEAD:.claude-plugin/marketplace.json") == market
    assert git(env.root, "status", "--porcelain") == b""


@windows
def test_windows_other_skill_files_compare_as_text(tmp_path, monkeypatch):
    """Round 2's MAJOR: only marketplace.json compares as raw bytes. A clean
    CRLF checkout of an LF blob is the same file, so a repeated write is a
    no-op that leaves the checkout's bytes alone."""
    from self_learn import skill_writer

    sk1, env = _skill_env(tmp_path, monkeypatch, "true")
    assert skill_writer.write(env.home, sk1.NAME, sk1.draft(), case=None, by="human", no_push=True).ok
    plugin = env.root / "plugins" / sk1.NAME
    files = sorted(p for p in plugin.rglob("*") if p.is_file())
    assert files
    for path in files:  # check them out again under core.autocrlf=true
        path.unlink()
    git(env.root, "checkout", "--", f"plugins/{sk1.NAME}")
    checkout = {path: path.read_bytes() for path in files}
    rel = files[0].relative_to(env.root).as_posix()
    assert b"\r\n" in checkout[files[0]] and b"\r\n" not in git(env.root, "show", f"HEAD:{rel}")
    count = env.count(env.root)
    again = skill_writer.write(env.home, sk1.NAME, sk1.draft(), case=None, by="human", no_push=True)
    assert again.ok, again
    assert env.count(env.root) == count
    assert {path: path.read_bytes() for path in files} == checkout
    assert git(env.root, "status", "--porcelain") == b""


def _crlf_draft(folder: Path, files: dict) -> dict:
    """*files* written as a Windows editor saves them (CRLF), read back the
    way `skill write --from` reads a draft folder."""
    from self_learn import skill_writer

    for rel, body in files.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text(body, encoding="utf-8", newline="\r\n")
    read = skill_writer.read_draft_dir(folder)
    assert all("\r\n" in text for text in read.values() if isinstance(text, str))  # really CRLF
    return read


@windows
def test_windows_a_crlf_draft_is_the_same_skill_as_its_lf_text(tmp_path, monkeypatch):
    """Fix round 3 M1: a CRLF draft is written as its LF text, so the hash
    recorded for it is the one every later read measures. Written twice it
    is a no-op, an LF draft after it is a no-op, a changed CRLF draft is an
    update, none needing --expect; a real hand edit of a deployed file is
    still refused (only line endings are read away)."""
    from self_learn import skill_writer

    sk1, env = _skill_env(tmp_path / "w", monkeypatch, "false")

    def write(files):
        return skill_writer.write(env.home, sk1.NAME, files, case=None, by="human", no_push=True)

    crlf = _crlf_draft(tmp_path / "draft", sk1.draft())
    first = write(crlf)
    assert first.ok, first
    folder = skill_writer.skill_dir(env.root, sk1.NAME)
    deployed = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    assert deployed and not any(b"\r" in data for data in deployed.values())  # written as LF
    count = env.count(env.root)
    for label, files in (("the same CRLF draft", crlf), ("its LF text", sk1.draft())):
        again = write(files)
        assert again.ok, (label, again)
        assert env.count(env.root) == count, label
        assert {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()} == deployed, label
    updated = write(_crlf_draft(tmp_path / "draft 2", sk1.draft(extra="\nOne more line.\n")))
    assert updated.ok, updated
    assert env.count(env.root) == count + 1
    assert b"One more line." in (folder / "SKILL.md").read_bytes()
    assert git(env.root, "status", "--porcelain") == b""
    # Positive control: a person's edit of a deployed reference is refused.
    ref = folder / sk1.REF
    ref.write_bytes(ref.read_bytes() + b"A hand edit.\n")
    git(env.root, "add", "--", ref.relative_to(env.root).as_posix())
    git(env.root, "commit", "-q", "-m", "a person edits the reference")
    refused = write(_crlf_draft(tmp_path / "draft 3", sk1.draft(extra="\nOne more line.\n")))
    assert not refused.ok and refused.kind == skill_writer.KIND_TARGET_BUSY, refused
    assert any("was changed since self-learn last wrote it" in p for p in refused.problems), refused


@windows
def test_windows_a_crlf_draft_renames_under_autocrlf(tmp_path, monkeypatch):
    """Fix round 3 M1: under core.autocrlf=true (HEAD holds LF blobs, the
    checkout CRLF), a skill written from a CRLF draft renames."""
    from self_learn import skill_writer

    sk1, env = _skill_env(tmp_path, monkeypatch, "true")
    first = skill_writer.write(env.home, sk1.NAME, _crlf_draft(tmp_path / "draft", sk1.draft()),
                               case=None, by="human", no_push=True)
    assert first.ok, first
    plugin = env.root / "plugins" / sk1.NAME
    for path in [p for p in plugin.rglob("*") if p.is_file()]:
        path.unlink()
    git(env.root, "checkout", "--", f"plugins/{sk1.NAME}")
    assert b"\r\n" in (skill_writer.skill_dir(env.root, sk1.NAME) / "SKILL.md").read_bytes()
    renamed = skill_writer.rename(env.home, sk1.NAME, "mouse-care-two", case=None, by="human", no_push=True)
    assert renamed.ok, renamed
    assert (skill_writer.skill_dir(env.root, "mouse-care-two") / "SKILL.md").is_file()
    assert git(env.root, "status", "--porcelain") == b""


@windows
def test_windows_a_bare_carriage_return_marketplace_is_refused(tmp_path, monkeypatch):
    """Round 2's MINOR: a marketplace.json with a lone CR line ending is
    refused before any write, by a skill write and by an adoption."""
    from self_learn import skill_registration, skill_writer

    legacy = b'{\r  "name": "w4",\n  "plugins": []\r\n}\n'
    sk1, env = _skill_env(tmp_path, monkeypatch, "false", marketplace=legacy)
    head = env.head(env.root)
    result = skill_writer.write(env.home, sk1.NAME, sk1.draft(), case=None, by="human", no_push=True)
    assert not result.ok and "lone carriage return" in " ".join(result.problems), result
    assert env.marketplace.read_bytes() == legacy and env.head(env.root) == head
    assert not (env.root / "plugins" / sk1.NAME).exists()
    loose = env.claude / "skills" / "w4-loose"
    loose.mkdir(parents=True)
    for rel, body in sk1.draft("w4-loose").items():
        (loose / rel).parent.mkdir(parents=True, exist_ok=True)
        (loose / rel).write_bytes(body.encode("utf-8"))
    with pytest.raises(skill_registration.RegistrationError, match="lone carriage return"):
        skill_registration.register(env.home, "w4-loose", note="keep it current", by="human")
    assert env.marketplace.read_bytes() == legacy and env.head(env.root) == head
    assert git(env.root, "status", "--porcelain") == b""


@windows
def test_windows_rollbacks_restore_the_marketplace_bytes(tmp_path, monkeypatch):
    """Gate MAJOR 9: a failed rename restores the worktree's own bytes (HEAD
    holds LF under core.autocrlf), and a failed adoption restores mixed
    endings exactly."""
    from self_learn import gitops, skill_registration, skill_writer

    sk1, env = _skill_env(tmp_path / "rename", monkeypatch, "true")
    assert skill_writer.write(env.home, sk1.NAME, sk1.draft(), case=None, by="human", no_push=True).ok
    before = env.marketplace.read_bytes()
    assert b"\r\n" in before and b"\r\n" not in git(env.root, "show", "HEAD:.claude-plugin/marketplace.json")
    head = env.head(env.root)
    commit = gitops.commit

    def failing(repo, *args, **kwargs):
        if Path(repo) == env.root:
            raise gitops.GitOpsError("simulated: the skills-root commit failed")
        return commit(repo, *args, **kwargs)

    monkeypatch.setattr(gitops, "commit", failing)
    result = skill_writer.rename(env.home, sk1.NAME, "mouse-care-two", case=None, by="human", no_push=True)
    assert not result.ok, result
    assert env.marketplace.read_bytes() == before
    assert env.head(env.root) == head and git(env.root, "status", "--porcelain") == b""
    monkeypatch.setattr(gitops, "commit", commit)

    mixed = b'{\r\n  "name": "w4",\n  "plugins": []\r\n}\n'
    sk1, env = _skill_env(tmp_path / "adopt", monkeypatch, "false", marketplace=mixed)
    loose = env.claude / "skills" / "w4-loose"
    loose.mkdir(parents=True)
    for rel, body in sk1.draft("w4-loose").items():
        (loose / rel).parent.mkdir(parents=True, exist_ok=True)
        (loose / rel).write_bytes(body.encode("utf-8"))
    head = env.head(env.root)

    def refused(*args, **kwargs):
        raise gitops.GitOpsError("simulated: the adoption commit failed")

    monkeypatch.setattr(gitops, "stage_and_commit", refused)
    with pytest.raises(skill_registration.RegistrationError):
        skill_registration.register(env.home, "w4-loose", note="keep it current", by="human")
    assert env.marketplace.read_bytes() == mixed
    assert env.head(env.root) == head and git(env.root, "status", "--porcelain") == b""
    assert (loose / "SKILL.md").is_file()


@windows
def test_windows_script_audit_enforces_only_where_the_lifecycle_runs(tmp_path, monkeypatch):
    """Gate MAJOR 2: with activate and deactivate refused, the global audit
    run by recompile, retire and rename is the read-only inspection."""
    import contextlib

    from self_learn import skill_scripts
    from self_learn.primitives import capabilities

    (tmp_path / "skill-scripts").mkdir()
    monkeypatch.setattr(skill_scripts, "inspect", lambda home: ["inspected"])
    monkeypatch.setattr(skill_scripts, "_integrity", lambda home, enforce: ["enforced"])
    monkeypatch.setattr(skill_scripts.intents, "ledger_write", lambda home: contextlib.nullcontext())
    monkeypatch.setattr(skill_scripts.gitops, "host_lock", lambda root, mode: contextlib.nullcontext())
    monkeypatch.setattr(skill_scripts.skill_writer, "_skills_root", lambda home: tmp_path)
    assert skill_scripts.audit(tmp_path) == ["enforced"]  # control: released, so it enforces
    monkeypatch.setitem(capabilities.REQUIRES, "skill script activate", frozenset({"ledger", "hooks"}))
    monkeypatch.setitem(capabilities.AVAILABLE, "hooks", False)  # switched on since S-193
    assert skill_scripts.audit(tmp_path) == ["inspected"]


# ------------------------------------------- literal ledger writers, Windows


@windows
def test_windows_ledger_writers_take_brackets_literally(tmp_path, monkeypatch):
    from self_learn import gitops, ledger, worker

    for key, value in scratch_env(tmp_path).items():
        if os.environ.get(key) != value:
            monkeypatch.setenv(key, value)
    home = Path(os.environ["SELF_LEARN_HOME"])
    ledger.init_home(home)
    named, sibling = home / "skills" / "x [1]", home / "skills" / "x 1"
    files = {}
    for folder in (named, sibling):
        (folder / "pending").mkdir(parents=True)
        for name in ("a.md", "b.md", "c.md", "d.md"):
            path = folder / "pending" / name
            path.write_bytes(b"seed\n")
            files[folder, name] = path
    (sibling / "pending" / "gone.md").write_bytes(b"only the sibling\n")
    git(home, "add", "--", "skills")
    git(home, "commit", "-q", "-m", "seed both buckets")
    for path in files.values():
        path.write_bytes(b"changed\n")

    def staged():
        return set(git(home, "diff", "--cached", "--name-only", "-z").split(b"\0")) - {b""}

    def rel(folder, name):
        return f"skills/{folder.name}/pending/{name}".encode()

    # stage and unstage name only the bracketed file: a staged sibling the
    # pattern would match stays staged.
    assert gitops.stage(home, [files[named, "a.md"]]) == [files[named, "a.md"]]
    assert staged() == {rel(named, "a.md")}
    git(home, "add", "--", rel(sibling, "a.md").decode())
    assert staged() == {rel(named, "a.md"), rel(sibling, "a.md")}
    gitops.unstage(home, [files[named, "a.md"]])
    assert staged() == {rel(sibling, "a.md")}
    git(home, "reset", "-q", "--", rel(sibling, "a.md").decode())
    assert staged() == set()
    # known_paths: the bracketed absent path is unknown, though the pattern
    # matches the sibling's committed file.
    assert gitops.known_paths(home, [named / "pending" / "gone.md"]) == []
    assert gitops.known_paths(home, [sibling / "pending" / "gone.md"]) == ["skills/x 1/pending/gone.md"]
    # commit with paths commits the bracketed file only.
    before = git(home, "show", "HEAD:skills/x 1/pending/b.md")
    gitops.commit(home, "self-learn: literal commit", paths=[files[named, "b.md"]])
    shown = git(home, "show", "--name-only", "--format=", "HEAD").split(b"\n")
    assert [line for line in shown if line] == [rel(named, "b.md")]
    assert git(home, "show", "HEAD:skills/x 1/pending/b.md") == before
    # remove takes the bracketed file out, never the sibling (whose local
    # edit would make a pattern match refuse the whole removal).
    files[named, "c.md"].write_bytes(b"seed\n")
    gitops.remove(home, named / "pending" / "c.md")
    assert not (named / "pending" / "c.md").exists() and (sibling / "pending" / "c.md").exists()
    assert staged() == {rel(named, "c.md")}
    gitops.commit(home, "self-learn: literal remove", paths=[named / "pending" / "c.md"])
    assert staged() == set()
    # the worker's own run-end commit: its tracked check, add and diff.
    assert not worker._tracked(home, named / "pending" / "gone.md")
    assert worker._tracked(home, sibling / "pending" / "gone.md")
    result = worker.RunResult(status="ok", touched=[files[named, "d.md"], named / "pending" / "gone.md"])
    assert worker._commit_locked(home, result)
    shown = git(home, "show", "--name-only", "--format=", "HEAD").split(b"\n")
    assert [line for line in shown if line] == [rel(named, "d.md")]
    assert staged() == set()
    # Positive control: the sibling's edits are still only in the worktree.
    status = git(home, "status", "--porcelain", "-z").split(b"\0")
    assert {line[3:] for line in status if line} == {
        rel(named, "a.md"), *(rel(sibling, n) for n in ("a.md", "b.md", "c.md", "d.md"))}
