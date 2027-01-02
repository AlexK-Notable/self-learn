"""The native public command boundary and its independent-shell release gate."""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from self_learn import cli, miner, worker
from self_learn.primitives import capabilities

windows = pytest.mark.skipif(os.name != "nt", reason="native Windows capture")
linux = pytest.mark.skipif(os.name == "nt", reason="Linux capture contract")
BASIC = {"init", "list", "show", "teach", "host"}
LEDGER = set("""
accounts bucket canary case config confirm-held confirm-recurrence defer dismiss-suspect
followup grant index link note notice occasions proposal provenance push read reclassify reconcile reconsider rehome
reject reopen report rescope revise select sentinel statement status supersede telemetry title undefer usage user-model
""".split())
CANON = set("batch import prune-memory recompile replace reroute retire route skill".split())
JOBS = {"mine", "overseer", "steward", "worker"}


def subcommands(parser):
    return next(a.choices for a in parser._actions if isinstance(a, argparse._SubParsersAction))


L, C, H, S, B, V, D = "ledger", "canon", "hooks", "sdk", "background", "supervisor", "desktop"
# Every subcommand path and what it needs, spelled out independently of the table.
SUBFORMS = {
    **dict.fromkeys(("host add", "host list"), set()),
    **dict.fromkeys(("host rebind", "host remove", "host set-mode"), {L}),
    "host commit-drift": {L, C},
    "title rename": {L}, "title backfill": {L, S},
    "link contradicts": {L},
    **dict.fromkeys(("hook activate", "hook deactivate"), {C, H}),
    **dict.fromkeys(("followup done", "followup add"), {L}),
    "provenance warm": {L},
    "premises check": {S},
    **dict.fromkeys(("notice list", "notice done"), {L}),
    **dict.fromkeys(("telemetry note", "telemetry flush", "telemetry read-observed"), {L}),
    "worker kick": {L, B}, "worker run": {L, S}, "overseer run": {L, S},
    **dict.fromkeys(("overseer status", "overseer report", "overseer open", "overseer respond"), {L}),
    **dict.fromkeys(("index status", "index build", "index related", "index groups"), {L}),
    **dict.fromkeys(("skill write", "skill retire", "skill rename", "skill veto", "skill register",
                     "skill unregister"), {L, C}),
    "skill list": {L},
    **dict.fromkeys(("skill request build", "skill request change", "skill request withdraw"), {L}),
    **dict.fromkeys(("skill reference show", "skill reference check", "skill reference status"), {L}),
    **dict.fromkeys(("skill script list", "skill script show", "skill script draft"), {L}),
    **dict.fromkeys(("skill script activate", "skill script deactivate"), {L, C}),
    "skill script review": {L, C, S},
    "skill script run": {L},
    # The inbox (S-197): what each subcommand touches.
    **dict.fromkeys(("attention seen", "attention answer-notice", "attention packet", "attention feedback"), {L, D}),
    **dict.fromkeys(("attention answer", "attention undo"), {L, C, D}),
    **dict.fromkeys(("attention run", "attention stop", "attention claim", "attention done"), {L, B, D}),
    "attention fix": {L, B, V, D},
    "attention check-login": {L, S, D},
    "steward run": {L, S},
    "mine kick": {L, S, B},
    **dict.fromkeys(("mine run", "mine status", "mine tasks", "mine backfill-tasks"), {L, S}),
    "canary plant": {L},
    **dict.fromkeys(("case record", "case show", "case list", "case observe", "case receipt", "case index",
                     "case refreeze"), {L}),
    **dict.fromkeys(("usage status", "usage import", "doctor usage", "accounts trial", "accounts prove"), {L}),
    **dict.fromkeys(("statement add", "statement list"), {L}),
    **dict.fromkeys(("grant add", "grant revoke", "grant list"), {L}),
    **dict.fromkeys(("user-model show", "user-model add", "user-model lapse", "user-model tell",
                     "user-model answer", "user-model restore", "user-model place", "user-model take-off",
                     "user-model put-away"), {L}),
    **dict.fromkeys(("user-model learn", "user-model refresh-words", "user-model ask", "user-model discuss",
                     "user-model findings"), {L, S}),
    "occasions status": {L}, **dict.fromkeys(("occasions read", "occasions search"), {L, S}),
    "doctor accounts": {L, S},
    "doctor settings": {L},
    **dict.fromkeys(("doctor invocation", "doctor miner", "doctor premises"), {S}),
    **dict.fromkeys(("config get", "config set", "config unset"), {L}),
    "bucket prune": {L}, "proposal validate": {L},
}
# Which top-level verbs need each capability, spelled out independently of the table.
NEEDED_BY = {
    "ledger": LEDGER | CANON | JOBS | {"doctor", "attention"},
    "canon": CANON | {"hook"},
    "hooks": {"doctor", "hook"},
    "sdk": JOBS | {"doctor", "ask", "premises", "summarise"},
    "background": JOBS | {"serve"},
    "supervisor": {"serve", "doctor", "attention"},
    "desktop": {"attention"},
}
VERBS = BASIC | LEDGER | CANON | JOBS | {"hook", "doctor", "ask", "premises", "summarise", "serve", "attention"}
VERB_NEEDS = {verb: {cap for cap, verbs in NEEDED_BY.items() if verb in verbs} for verb in VERBS}
#: The capabilities switched on for Windows: the one place this is pinned
#: (S-192 sdk, the hooks switch-on, background and supervisor, then the
#: desktop: every capability).
SWITCHED_ON = {L, C, H, S, B, V, D}
#: Forms the parser knows that stay refused on Windows, each with why. None:
#: since the desktop switch-on every command form runs on native Windows.
LINUX_ONLY: dict[str, str] = {}


def released_forms():
    """Every top-level verb, bare verb and subcommand path that runs on
    Windows with the switches the table has on now, from the needs spelled
    out above, among the forms the parser accepts (`index`, `overseer` and
    `skill` have no bare form: argparse requires their subcommand)."""
    from self_learn.primitives import capabilities as cap

    on = {name for name, switched in cap.AVAILABLE.items() if switched}
    needs = {**VERB_NEEDS, **SUBFORMS}
    parsed = {form for _, form, _ in all_forms(cli._build_parser())}
    return {form for form, need in needs.items() if need <= on} & parsed


def test_capability_table_matches_parser():
    from self_learn.primitives import capabilities as cap

    choices = subcommands(cli._build_parser())
    verbs = {v for v in cap.REQUIRES if " " not in v and not v.startswith("-")}
    assert verbs == set(choices)
    expected = NEEDED_BY
    assert verbs == VERBS
    assert set(cap.AVAILABLE) == set(expected)
    assert {k for k, on in cap.AVAILABLE.items() if on} == SWITCHED_ON
    for capability, needs_it in expected.items():
        assert {v for v in verbs if capability in cap.REQUIRES[v]} == needs_it
    assert {v for v in verbs if not cap.REQUIRES[v]} == BASIC
    assert {k for k in cap.REQUIRES if k.startswith("teach ")} == {
        "teach --route", "teach --dest", "teach --note", "teach --hook-input", "teach --allow-empty-glob",
        "teach --rules-path", "teach --allow-unpathed", "teach --follow-up", "teach --unblocks-on",
        "teach --follow-up-note",
    }
    assert set(subcommands(choices["host"])) == {"add", "list", "rebind", "commit-drift", "remove", "set-mode"}
    # Every subcommand path is listed, with exactly the needs spelled out above.
    paths = {form for _, form, _ in all_forms(cli._build_parser()) if " " in form}
    listed = {k: set(v) for k, v in cap.REQUIRES.items() if " " in k and not k.startswith("teach ")}
    assert set(listed) == paths == set(SUBFORMS)
    assert listed == SUBFORMS
    # The path a parsed command names is read from the parser itself.
    parser = cli._build_parser()
    defaulted = set()
    for argv, form, _verb in all_forms(parser):
        path = cap.command_path(parser.parse_args(argv), parser)
        assert path == form or path.startswith(form + " "), argv
        if path != form:
            defaulted.add(path)
    assert defaulted == {"doctor invocation"}  # bare `doctor` runs `doctor invocation`


def all_forms(parser):
    """(argv, form, verb) for every top-level verb, bare verb whose
    subcommand is optional, and subcommand path the real parser accepts."""
    out = []

    def walk(node, path):
        sub = next((a for a in node._actions if isinstance(a, argparse._SubParsersAction)), None)
        if sub is None or not sub.required:
            out.append(([*path, *required_arguments(node)], " ".join(path), path[0]))
        if sub is not None:
            for name, child in sub.choices.items():
                walk(child, [*path, name])

    for verb, child in subcommands(parser).items():
        walk(child, [verb])
    return out


def required_arguments(parser):
    """The required arguments of *parser* itself, its subcommands left out."""
    args = []
    grouped = {g._group_actions[0] for g in parser._mutually_exclusive_groups if g.required}
    for a in parser._actions:
        if isinstance(a, argparse._SubParsersAction):
            continue
        if a.required or a in grouped:
            if a.option_strings:
                args.append(a.option_strings[0])
            if a.nargs != 0:
                args.append(str(next(iter(a.choices))) if a.choices else "1")
    return args


def test_released_forms_are_exactly_the_switched_on_rows(monkeypatch):
    from self_learn.primitives import capabilities as cap

    parser = cli._build_parser()
    released = set()
    for argv, form, verb in all_forms(parser):
        args = parser.parse_args(argv)
        outcome = cap.refused(args, parser)
        assert outcome in (None, verb), (argv, outcome)
        if outcome is None:
            released.add(form)
    assert released == released_forms()
    # Every form the parser knows is released on Windows, or is on the
    # justified Linux-only list (empty since the desktop switch-on).
    parsed = {form for _, form, _ in all_forms(parser)}
    assert parsed - released == set(LINUX_ONLY), parsed - released
    assert len(parsed) > 100 and {"attention", "attention run", "attention check-login", "serve"} <= released
    # teach: an explicit destination, a hook one included, releases the route
    # options and hook input; the analyst (no destination) needs sdk, which is on.
    assert cap.refused(parser.parse_args(["teach", "--dest", "claude-md", "--route", "--note", "x"]), parser) is None
    assert cap.refused(parser.parse_args(["teach", "--route"]), parser) is None
    for argv in (["teach", "--dest", "hook"], ["teach", "--hook-input", "x"]):
        assert cap.refused(parser.parse_args(argv), parser) is None, argv
    assert cap.refused(parser.parse_args(["--selftest"]), parser) is None
    # The login check also needs the desktop capability (the inbox's page):
    # released with it, refused in a profile without it.
    assert cap.refused(parser.parse_args(["attention", "check-login"]), parser) is None
    monkeypatch.setitem(cap.AVAILABLE, "desktop", False)
    assert cap.refused(parser.parse_args(["attention", "check-login"]), parser) == "attention"
    monkeypatch.setitem(cap.AVAILABLE, "desktop", True)
    # Fail closed: an unlisted verb or subcommand is refused.
    assert cap.refused(argparse.Namespace(command="unlisted", selftest=False), parser) == "unlisted"
    monkeypatch.delitem(cap.REQUIRES, "doctor settings")
    assert cap.refused(parser.parse_args(["doctor", "settings"]), parser) == "doctor"
    assert cap.hook_destination_refusal("lrn-00000000") is None
    monkeypatch.setitem(cap.AVAILABLE, "hooks", False)  # a profile with hooks off
    assert cap.hook_destination_refusal("lrn-00000000") == (
        "lrn-00000000: the hook destination is unavailable in Windows capture mode")
    for argv in (["teach", "--dest", "hook"], ["teach", "--hook-input", "x"]):
        assert cap.refused(parser.parse_args(argv), parser) == "teach", argv



def test_a_new_subcommand_at_any_depth_stays_refused():
    """Fail closed for a parser extended later (gate MINOR 2): the path is
    read from the parser, so a child added under a released leaf, or a new
    child of a nested parent, names a form with no row."""
    from self_learn.primitives import capabilities as cap

    parser = cli._build_parser()
    status = subcommands(parser)["status"]
    status.add_subparsers(dest="status_extra").add_parser("later")
    args = parser.parse_args(["status", "later"])
    assert cap.command_path(args, parser) == "status later"
    assert cap.refused(args, parser) == "status"
    assert cap.refused(parser.parse_args(["status"]), parser) is None  # control: the leaf itself runs
    script = subcommands(subcommands(subcommands(parser)["skill"])["script"])
    script["list"].add_subparsers(dest="list_extra").add_parser("deeper")
    args = parser.parse_args(["skill", "script", "list", "deeper"])
    assert cap.refused(args, parser) == "skill"
    assert cap.refused(parser.parse_args(["skill", "script", "list"]), parser) is None


#: Every parser node's own options, pinned (gate MINOR 2): an option added on
#: Linux can change what a released form needs, so it must be judged for the
#: Windows table (a row, a teach option rule or a runtime refusal) and then
#: pinned here.
OPTION_INVENTORY = """
(root): --selftest
title:
title rename: --expected-revision --json
title backfill: --apply --dry-run --json --limit --reports
status: --fast --json
list: --id --include-deferred --json --surface-fill --surface-fill-id
show: --json
teach: --allow-empty-glob --allow-unpathed --context --dest --env --evidence-session --fact --follow-up --follow-up-note --generality --hook-input --incident-cost --instruction --json --kind --no-push --note --project --quote --redact --route --rules-path --session --skill --statement --supersedes --trigger --type --unblocks-on --user --verified --verified-how
init:
route: --allow-empty-glob --allow-unpathed --by --collapse --dest --dry-run --follow-up --follow-up-note --json --no-push --note --rules-path --unblocks-on
reject: --json --no-push --note
defer: --json --no-push --note --note-by --until
retire: --covered-by --json --no-push --note
rehome: --no-push --note --to
rescope: --no-push --note --to
undefer: --no-push --note
reopen: --no-push --note
reconsider: --by --case --json --no-push --note
reroute: --allow-empty-glob --allow-unpathed --by --dest --json --no-push --note --rules-path
reclassify: --kind --no-push --note --type
revise: --because --by --no-push --section --text
note: --append --json --key --no-push
replace: --also --because --by --context --dest --fact --instruction --json --kind --no-push --note --rules-path --text-from --to --trigger --type
supersede: --json --no-push --note
confirm-recurrence: --event --no-push --note --tolerate
confirm-held: --json --key --no-push --note
dismiss-suspect: --event --no-push --note --why
link:
link contradicts: --no-push --note
hook:
hook activate: --json --no-push --note
hook deactivate: --json --no-push --note
followup:
followup done: --no-push --note
followup add: --action --no-push --note --unblocks-on
premises:
premises check: --id --json
notice:
notice list: --all --json
notice done:
telemetry:
telemetry note: --reason
telemetry flush:
telemetry read-observed: --path --session --subagent
report: --json --no-flush
provenance:
provenance warm: --json
read: --args
worker:
worker kick: --json
worker run: --coalesce --json
overseer:
overseer run: --dry-run --json
overseer status: --json
overseer report: --date
overseer open:
overseer respond: --as-asked --decline --proposition --scope --session --text
index:
index status: --json
index build: --json --no-embed
index related: --json --limit
index groups: --json
select: --exclude --json --limit --literal-path --no-embed --path --project --query --skill --tier
skill:
skill write: --by --case --check --expect --from --json --no-push --note
skill retire: --by --case --json --no-push --note
skill rename: --case --expect --json --no-push --note
skill veto: --json --no-push --note --rename-to
skill list: --json
skill register: --json --note
skill unregister: --json --note
skill request:
skill request build: --json --lessons --name --note
skill request change: --json --note
skill request withdraw: --json --note
skill reference:
skill reference show: --path
skill reference check: --draft --installed
skill reference status: --fetch
skill script:
skill script list:
skill script show:
skill script draft: --file --name --note --usage
skill script review: --note
skill script deactivate: --note
skill script activate: --note
skill script run: --read --timeout
attention: --all --json
attention answer-notice:
attention seen: --all-decided
attention packet: --json
attention feedback: --note --wanted
attention answer: --confirm --draft --expected-revision --json --note --option --question-version --ref --session --submission-token --text-file --words-from
attention undo: --no-push --note --redo
attention run: --json --login
attention fix: --option
attention stop:
attention claim: --session
attention done: --failed --note --session
attention check-login:
ask: --json --message-file --stream
summarise: --again --json --show --stream
steward:
steward run: --dry-run --json
mine:
mine kick: --json
mine run: --engine --json --preview --session --since --trigger
mine status: --json
mine tasks: --all --json
mine backfill-tasks: --days --dry-run --file-from --json --max-file --max-sessions --max-usd
canary:
canary plant: --expect --lesson
batch: --dry-run --json --no-push
case:
case record: --actor --json
case show: --evidence-only --json
case list: --json --parked-for --parked-reason --provisional --record --since
case observe: --by --covering --entries --json --kind --presented-outcome --ref --text --to --via
case receipt: --from-batch --json
case index: --json --rebuild
case refreeze: --keep --note --restore
statement:
statement add: --amends --answers-kind --answers-ref --answers-text --json --recorded-by --ref --scope-host --scope-level --uncertainty --verbatim
statement list: --answers-ref --json --recorded-by --scope-level --since
grant:
grant add: --json --note --statement
grant revoke: --note
grant list: --json
user-model:
user-model show: --json
user-model add: --basis --because --by --conditions --container --held-since --json --recorded-by --ref --source --statements --title
user-model lapse: --at --by --changed-condition --consolidated-into --contrary --json
user-model learn: --chunks --json --no-distil
user-model refresh-words: --json
user-model tell: --json --words
user-model answer: --json --verdict --words
user-model restore: --json --undo-reword
user-model place: --how --instead-of --json --under --words
user-model take-off: --json --under
user-model findings: --check-only --dry-run --json
user-model put-away: --back --json
accounts:
accounts prove: --note
accounts trial: --count --file --max-usd --note --on
doctor accounts:
usage:
usage import: --dry-run --json --session-copies
usage status: --json
doctor usage:
user-model ask: --about --json --question
user-model discuss: --about --draft --json --ref --stream --words
occasions:
occasions status: --json
occasions read: --calls --json
occasions search: --calls --json
push:
serve: --max-ticks --restart
doctor:
doctor invocation:
doctor settings:
doctor miner:
doctor premises:
config:
config get: --json
config set: --json --note
config unset: --note
reconcile: --clear-intent --json --no-push
host:
host add: --init --mode --note --skills-root
host rebind: --note
host remove: --gate-only --note --project --skills-root
host set-mode: --note --project --skills-root
host list:
host commit-drift: --dest --dry-run --json
bucket:
bucket prune: --dry-run --no-push
recompile: --adopt --no-push --repair-hook
sentinel:
import: --backlog --memory
prune-memory: --dry-run
proposal:
proposal validate:
"""


def test_option_inventory_is_pinned():
    def options(node):
        return sorted(o for a in node._actions if not isinstance(a, argparse._SubParsersAction)
                      for o in a.option_strings if o not in ("-h", "--help"))

    seen = {}

    def walk(node, path):
        seen[" ".join(path) or "(root)"] = " ".join(options(node))
        sub = next((a for a in node._actions if isinstance(a, argparse._SubParsersAction)), None)
        for name, child in (sub.choices.items() if sub else ()):
            walk(child, [*path, name])

    walk(cli._build_parser(), [])
    pinned = dict(line.partition(":")[::2] for line in OPTION_INVENTORY.strip().splitlines())
    pinned = {k: v.strip() for k, v in pinned.items()}
    if os.name == "nt":
        pinned["serve"] = "--max-ticks --restart --stop"  # S-187: Windows' stop request
    assert seen == pinned

@windows
def test_refusal_profile_precedes_dispatch(tmp_path, monkeypatch, capsys):
    for key, value in scratch_env(tmp_path).items():
        if os.environ.get(key) != value:
            monkeypatch.setenv(key, value)

    def forbidden(*args, **kwargs):
        pytest.fail("refusal reached watchdog, provider, child process or selfcheck")

    for module, attr in [(miner, "maybe_kick"), (worker, "kick"), (cli.selfcheck, "run_selftest"),
                         (cli.gitops.procs, "run_command"), (cli.gitops.procs, "run_bounded")]:
        monkeypatch.setattr(module, attr, forbidden)
    # Every capability is on (S-197): the refusal path is
    # proved in the desktop's rollback profile.
    if all(capabilities.AVAILABLE.values()):
        monkeypatch.setitem(capabilities.AVAILABLE, "desktop", False)
    parser = cli._build_parser()
    released = released_forms()
    forms = [(argv, verb) for argv, form, verb in all_forms(parser) if form not in released]
    parsed = {form for _, form, _ in all_forms(parser)}
    assert {verb for _, verb in forms} == {
        form.split()[0] for form in {*VERB_NEEDS, *SUBFORMS} & parsed if form not in released}
    assert forms, "positive control: some form is still refused"
    sentinel = tmp_path / "visible"
    sentinel.write_bytes(b"baseline")
    baseline = set(tmp_path.rglob("*"))
    for argv, verb in forms:
        assert cli.main(argv) == 1, argv
        captured = capsys.readouterr()
        assert (captured.out, captured.err) == ("", f"self-learn {verb}: unavailable in Windows capture mode\n"), argv
    assert cli.main(["mine", "--unknown-option"]) == cli.EXIT_USAGE == 64
    assert "unrecognized" in capsys.readouterr().err
    assert cli.main(["mine", "--help"]) == 0
    assert "usage:" in capsys.readouterr().out
    assert set(tmp_path.rglob("*")) == baseline and sentinel.read_bytes() == b"baseline"


@windows
def test_background_kicks_refuse_before_settings(monkeypatch, tmp_path):
    """A profile with background off (the switch is the rollback): both
    kicks refuse before any setting or cache is read."""
    from self_learn.primitives import capabilities as cap

    monkeypatch.setitem(cap.AVAILABLE, "background", False)

    def forbidden(*args, **kwargs):
        pytest.fail("kick reached settings or cache")
    monkeypatch.setattr(worker, "_autokick_disabled", forbidden)
    monkeypatch.setattr(miner.settings, "resolve_setting", forbidden)
    assert worker.kick(tmp_path) == miner.maybe_kick(tmp_path) == "disabled"


def git(repo, *args, env=None):
    return subprocess.run(["git", "-C", str(repo), *args], env=env, check=True,
                          stdout=subprocess.PIPE, timeout=30).stdout


def scratch_env(root):
    profile = root / "profile"
    env = os.environ.copy()
    paths = {
        "HOME": profile, "USERPROFILE": profile, "XDG_CACHE_HOME": root / "cache",
        "SELF_LEARN_HOME": root / "ledger", "CODEX_HOME": profile / ".codex",
        "SELF_LEARN_CLAUDE_DIR": profile / ".claude", "SELF_LEARN_AGENTS_DIR": profile / ".agents",
        "APPDATA": profile / "roaming", "LOCALAPPDATA": profile / "local",
        "WIN_PD_OVERRIDE_APPDATA": profile / "roaming", "WIN_PD_OVERRIDE_LOCAL_APPDATA": profile / "local",
        "GIT_CONFIG_GLOBAL": profile / "gitconfig",
    }
    env.update({k: str(v) for k, v in paths.items()})
    for key in ("HOME", "XDG_CACHE_HOME", "APPDATA", "LOCALAPPDATA", "SELF_LEARN_CLAUDE_DIR",
                "CODEX_HOME", "SELF_LEARN_AGENTS_DIR"):
        paths[key].mkdir(exist_ok=True, parents=True)
    env.update(GIT_AUTHOR_NAME="Capture Test", GIT_COMMITTER_NAME="Capture Test",
               GIT_AUTHOR_EMAIL="capture@example.invalid", GIT_COMMITTER_EMAIL="capture@example.invalid",
               GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", SELF_LEARN_ACTOR="capture-test")
    if os.name == "nt":
        env["HOMEDRIVE"], env["HOMEPATH"] = os.path.splitdrive(str(profile))
    return env


@linux
def test_linux_teach_never_imports_capabilities(tmp_path):
    env = scratch_env(tmp_path)
    code = """
import os, sys
from pathlib import Path
from self_learn.cli import main
from self_learn import gitops, hosts, intents, ledger
from unittest.mock import patch
with patch.object(gitops, '_git', wraps=gitops._git) as commands:
    assert main(['init']) == 0
    assert main(['init']) == 0
    assert all('config' not in call.args[1:] for call in commands.call_args_list)
assert ledger.resolve_home() == Path(os.environ['SELF_LEARN_HOME'])
with patch.object(hosts, '_host_add') as add, patch.object(intents, 'ledger_write') as lock:
    assert hosts.host_add(ledger.resolve_home(), 'target', 'project', mode='plain') is add.return_value
    add.assert_called_once_with(ledger.resolve_home(), 'target', 'project', init=False, mode='plain', note=None)
    lock.assert_not_called()
assert main(['teach','--user','--no-push','--fact','synthetic capture']) == 0
assert 'self_learn.primitives.capabilities' not in sys.modules
assert 'self_learn.primitives._capture_windows' not in sys.modules
assert 'self_learn._windows_integration' not in sys.modules
assert 'self_learn._serve_windows' not in sys.modules
from self_learn import cli
with patch.object(cli.miner, 'maybe_kick', return_value='disabled') as watchdog:
    assert main(['status', '--unexpected']) == cli.EXIT_USAGE
    watchdog.assert_called_once_with(ledger.resolve_home(), no_push=False)
"""
    subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env, check=True, timeout=60)


# Loaded by the *actual CLI interpreter* in both shells. Observe the selected
# image before native creation, and also catch subprocess.Popen (SDK/workers).
OBSERVER = """
import os, sys, win32process
from pathlib import Path
def observe(program):
    name = Path(program).name.lower()
    with open(os.environ['CAPTURE_OBSERVED'], 'a', encoding='utf-8') as stream:
        print(name, file=stream)
    if name not in ('git.exe', 'git'):
        raise RuntimeError('unexpected child ' + name)
original = win32process.CreateProcess
def create(program, *args):
    observe(program)
    return original(program, *args)
def audit(event, args):
    if event == 'subprocess.Popen':
        # Windows supplies a command line when lpApplicationName is NULL.
        import win32api
        observe(args[0] or win32api.CommandLineToArgv(args[1])[0])
win32process.CreateProcess = create
sys.addaudithook(audit)
"""


@windows
@pytest.mark.parametrize("utf8", [False, True], ids=["default", "utf8"])
def test_two_powershell_processes_share_committed_capture(tmp_path, utf8):
    env = scratch_env(tmp_path)
    if utf8:
        env["PYTHONUTF8"] = "1"
    else:
        env.pop("PYTHONUTF8", None)
        env.pop("PYTHONIOENCODING", None)
    host = tmp_path / "projet été [1]"
    host.mkdir()
    ledger = Path(env["SELF_LEARN_HOME"])
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", str(remote), env=env)
    git(tmp_path, "config", "--global", "core.autocrlf", "true", env=env)
    git(host, "init", env=env)
    git(host, "config", "core.longpaths", "false", env=env)
    dirty = host / "unrelated"
    dirty.write_bytes(b"original\n")
    git(host, "add", "unrelated", env=env)
    git(host, "commit", "-m", "seed", env=env)
    dirty.write_bytes(b"dirty host\n")
    host_status = git(host, "status", "--porcelain", "-z", env=env)
    assert host_status == b" M unrelated\0"
    host_entries = set(host.iterdir())
    guard = Path(env["XDG_CACHE_HOME"]) / "guard"
    guard.write_bytes(b"cache guard")
    observer = tmp_path / "observer"
    observer.mkdir()
    (observer / "sitecustomize.py").write_text(OBSERVER, encoding="utf-8")
    log = tmp_path / "observed"
    env.update(PYTHONPATH=str(observer), CAPTURE_OBSERVED=str(log),
               CAPTURE_CLI=str(Path(sys.executable).with_name("self-learn.exe")),
               CAPTURE_ROOT=str(tmp_path), CAPTURE_REMOTE=str(remote))
    from self_learn.primitives import capabilities

    # With `background` off the capability alone stops both kicks, so they are
    # asked for; with it on they start real work (test_windows_background_e2e.py),
    # so their own settings stay off and capture itself still starts only git.
    kicks = "0" if capabilities.AVAILABLE["background"] else "1"
    env.update(SELF_LEARN_WORKER_AUTOKICK=kicks, SELF_LEARN_MINER_AUTOKICK=kicks)
    probe = subprocess.run([sys.executable, "-c", "import subprocess; subprocess.run(['synthetic-worker-sdk.exe'])"],
                           env=env, capture_output=True, timeout=20)
    assert probe.returncode and b"unexpected child synthetic-worker-sdk.exe" in probe.stderr
    assert log.read_text().splitlines() == ["synthetic-worker-sdk.exe"]

    def shell(body):
        # Throw immediately at the native command that failed.
        prelude = "$ErrorActionPreference='Stop'\n$PSNativeCommandUseErrorActionPreference=$true\n"
        result = subprocess.run(["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", prelude + body],
                                cwd=host, env=env, capture_output=True, timeout=120)
        assert result.returncode == 0, (result.stdout, result.stderr)
        return json.loads(result.stdout.decode("utf-8-sig"))

    a = shell("""
& $env:CAPTURE_CLI init | Out-Null
& $env:CAPTURE_CLI host add (Get-Location).Path | Out-Null
$h = $env:SELF_LEARN_HOME
git -C $h remote add origin $env:CAPTURE_REMOTE
git -C $h push --quiet origin HEAD:refs/heads/seed
$before = git -C $h rev-parse HEAD
[IO.File]::WriteAllText((Join-Path $h sentinel), 'index sentinel')
git -C $h add -- sentinel
$receipt = & $env:CAPTURE_CLI teach --project --no-push --json --fact 'Synthetic café evidence' | ConvertFrom-Json
@{pid=$PID; receipt=$receipt; rel=[IO.Path]::GetRelativePath($h,$receipt.path); before=$before} | ConvertTo-Json -Compress
""")
    assert (a["receipt"]["status"], a["receipt"]["scope"]) == ("pending", "project")
    record_id = a["receipt"]["id"]
    env.update(CAPTURE_ID=record_id, CAPTURE_REL=a["rel"].replace("\\", "/"))
    b = shell("""
$h = $env:SELF_LEARN_HOME
$show = & $env:CAPTURE_CLI show $env:CAPTURE_ID --json | ConvertFrom-Json
$list = & $env:CAPTURE_CLI list --json | ConvertFrom-Json
$hostsText = & $env:CAPTURE_CLI host list
$blob = git -C $h show "HEAD:$env:CAPTURE_REL"
@{pid=$PID; shown=$show.id; ids=@($list | ForEach-Object {$_.id}); hosts=($hostsText -join ' '); blob=($blob -join [char]10)} | ConvertTo-Json -Compress
""")
    assert a["pid"] != b["pid"] and b["shown"] == record_id and b["ids"] == [record_id]
    assert str(host) in b["hosts"] and "Synthetic café evidence" in b["blob"]
    record = ledger / a["rel"]
    stored = git(ledger, "show", "HEAD:" + env["CAPTURE_REL"], env=env)
    assert stored == record.read_bytes() and b"Synthetic caf\xc3\xa9 evidence" in stored
    from ruamel.yaml import YAML
    assert Path(YAML(typ="safe").load((record.parents[1] / "meta.yaml").read_bytes())["path"]) == host
    assert git(remote, "rev-parse", "refs/heads/seed", env=env).decode().strip() == a["before"]
    assert git(ledger, "rev-parse", "HEAD", env=env).decode().strip() != a["before"]
    assert git(ledger, "diff", "--cached", "--name-only", "-z", env=env) == b"sentinel\0"
    assert git(ledger, "show", ":sentinel", env=env) == (ledger / "sentinel").read_bytes() == b"index sentinel"
    assert set(host.iterdir()) == host_entries and dirty.read_bytes() == b"dirty host\n"
    assert git(host, "status", "--porcelain", "-z", env=env) == host_status
    observed = log.read_text().splitlines()
    assert "git.exe" in observed and set(observed[1:]) <= {"git", "git.exe"}
    assert guard.read_bytes() == b"cache guard"
    assert not list(guard.parent.rglob("worker.dirty")) and not list(guard.parent.rglob("miner.spawn.lock"))
    assert git(host, "config", "--local", "core.longpaths", env=env).strip() == b"false"
    assert git(host, "config", "--global", "core.autocrlf", env=env).strip() == b"true"


@windows
def test_windows_init_and_capture_name_a_missing_git_identity(tmp_path):
    """S-203 (VM finding 2): on a fresh Git for Windows with no
    name or email, `init` and a capture say so in self-learn's words, with
    the two commands, never Git's own block, keep their exit codes, and never
    set an identity; the remedies they name work."""
    env = scratch_env(tmp_path)
    for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME", "GIT_AUTHOR_EMAIL",
                "GIT_COMMITTER_EMAIL", "GIT_CONFIG_NOSYSTEM", "EMAIL"):
        env.pop(key, None)
    system = tmp_path / "system-config"
    system.write_text("[user]\n\tuseConfigOnly = true\n", encoding="utf-8")
    env["GIT_CONFIG_SYSTEM"] = str(system)
    global_config = Path(env["GIT_CONFIG_GLOBAL"])
    global_config.write_text("", encoding="utf-8")
    entry = "import sys\nfrom self_learn.cli import main\nsys.exit(main(sys.argv[1:]))\n"

    def run(*argv):
        return subprocess.run([sys.executable, "-c", entry, *argv], cwd=tmp_path, env=env,
                              capture_output=True, text=True, encoding="utf-8", timeout=120)

    commands = ('git config --global user.name "Your Name"',
                'git config --global user.email "you@example.com"')
    init = run("init")
    assert init.returncode == 64, (init.stdout, init.stderr)
    assert "Git has no name or email set" in init.stderr and all(c in init.stderr for c in commands)
    assert "Please tell me who you are" not in init.stderr
    ledger = Path(env["SELF_LEARN_HOME"])
    assert subprocess.run(["git", "-C", str(ledger), "config", "--local", "--get-regexp", "^user[.]"],
                          env=env, capture_output=True).stdout == b""  # never set by self-learn
    global_config.write_text("[user]\n\tname = T\n\temail = t@example.invalid\n", encoding="utf-8")
    assert run("init").returncode == 0
    global_config.write_text("", encoding="utf-8")
    teach = run("teach", "--user", "--no-push", "--fact", "synthetic capture without an identity")
    assert teach.returncode == 7, (teach.stdout, teach.stderr)
    assert "lesson NOT COMMITTED — Git has no name or email set" in teach.stderr
    assert all(c in teach.stderr for c in commands) and "self-learn reconcile" in teach.stderr
    assert "Please tell me who you are" not in teach.stderr
    global_config.write_text("[user]\n\tname = T\n\temail = t@example.invalid\n", encoding="utf-8")
    assert run("reconcile").returncode == 0
    status = subprocess.run(["git", "-C", str(ledger), "status", "--porcelain", "--", "user"],
                            env=env, capture_output=True, text=True)
    assert status.stdout == "", status.stdout
