"""S-203: what belongs to the other operating system is
"inactive on this machine", never a failure (Linux side; the Windows side is
in ``test_windows_hooks_e2e.py``).

A guard (hook-routed lesson) counts as the other system's only when the
ledger says so: every ``hook-activated``/``hook-deactivated`` entry names its
system and none names this one. W-453: the same goes for one activated on
another machine of this system, and for one switched off. A guard whose
history cannot be attributed (an entry from before the system was recorded),
one this machine switched on and no longer registers, and one nobody ever
switched on keep their verdict: unreachable."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from self_learn import cli, os_fit, premise_sweep, report, selfcheck
from self_learn.primitives import fsops
from self_learn.reachability import reachability_rows
from self_learn.records import Record
from support import commit_all
from test_route_hook import Env as RouteEnv
from test_route_hook import seed_hook
from self_learn import verbs

RID = "lrn-0000f1f1"


@pytest.fixture(autouse=True)
def cache_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = RouteEnv(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(e.home))
    claude = tmp_path / "claude-dir"
    (claude / "hooks").mkdir(parents=True)
    (claude / "settings.json").write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("SELF_LEARN_CLAUDE_DIR", str(claude))
    e.claude = claude
    return e


def _route(env) -> Path:
    seed_hook(env, rid=RID)
    verbs.route(env.home, RID)
    return env.bucket / "resolved" / f"{RID}.md"


def _with_history(env, path: Path, entries: list[dict]) -> None:
    """The record as a ledger shared with another machine holds it."""
    record = Record.from_path(path)
    for entry in entries:
        payload = {k: v for k, v in entry.items() if k != "event"}
        record.append_history(entry["event"], payload)
    record.write(path)
    commit_all(env.home, "history from another machine")


def _surface(env):
    return selfcheck._check_surface(env.home, env.claude)


# ------------------------------------------------------------- the record


def test_activation_and_deactivation_record_this_system(env):
    """The record that makes the distinction possible: each entry names the
    system that wrote it. Mutation: drop the field in verbs -> red."""
    path = _route(env)
    assert cli.main(["hook", "activate", RID, "--no-push"]) == 0
    assert cli.main(["hook", "deactivate", RID, "--no-push"]) == 0
    entries = [h for h in Record.from_path(path).history if h["event"].startswith("hook-")]
    assert [h["event"] for h in entries] == ["hook-activated", "hook-deactivated"]
    assert [h["platform"] for h in entries] == ["linux", "linux"]


# ----------------------------------------------------- guard verdicts on Linux


def test_a_guard_activated_on_windows_only_is_inactive_here_not_unreachable(env):
    path = _route(env)
    # Positive control first: unattributed, the same record is unreachable
    # and the surface row FAILs (today's verdict).
    (row,) = reachability_rows(env.home, env.claude)
    assert (row.state, row.reason) == ("unreachable", "not-registered")
    assert _surface(env)[0] is selfcheck.Verdict.FAIL

    _with_history(env, path, [{"event": "hook-activated", "note": "C:\\x.bak", "platform": "windows"}])
    rows = reachability_rows(env.home, env.claude)
    assert list(rows) == []
    (inactive,) = rows.inactive
    assert inactive.record_id == RID and "activated on Windows only" in inactive.detail
    verdict, message = _surface(env)
    assert verdict is selfcheck.Verdict.PASS, message
    assert f"1 inactive on this machine ({RID}: activated on Windows only" in message
    items = os_fit.inactive_here(env.home)
    assert [(i.id, i.kind) for i in items] == [(RID, "guard")]
    # never something the steward or the overseer is asked to repair:
    # the report's reach rows (what their sheets read) do not hold it.
    facts = report.gather(env.home, claude_dir=env.claude)
    assert RID not in {r["record_id"] for r in facts["surface_reach"]["rows"]}
    assert facts["inactive_here"] == [i.as_dict() for i in items]


def _on(**where):
    return {"event": "hook-activated", "note": "n", **where}


def _off(**where):
    return {"event": "hook-deactivated", "note": "n", **where}


HERE = {"platform": "linux", "machine": "this-pc", "installation": "aaaa"}
OTHER_PC = {"platform": "linux", "machine": "other-pc", "installation": "bbbb"}
UNSIGNED = {"platform": "linux"}  # from before an entry said where it was written
WINDOWS = {"platform": "windows"}
REROUTED = {"event": "routing", "routing": {"destination": "hook"}}


@pytest.mark.parametrize(
    "entries, words",
    [
        ([_on(**HERE), _off(**HERE)], "switched off on "),
        ([_on(**UNSIGNED), _off(**HERE)], "switched off on "),
        ([_on(), _off(**UNSIGNED), _off(**HERE)], "switched off on "),
        ([_on(**WINDOWS), _off(**UNSIGNED)], "switched off on "),
        ([_on(**WINDOWS), _off(**WINDOWS)], "switched off on "),
        ([_on(**HERE), _off(**HERE), _on(**OTHER_PC)], "switched off on "),
        ([_on(**OTHER_PC)], "activated on another machine (other-pc)"),
    ],
    ids=["off-here", "unsigned-then-off-here", "off-again-here", "windows-then-off", "off-on-windows",
         "off-here-on-elsewhere", "on-at-another-linux-machine"],
)
def test_a_guard_switched_off_or_another_machines_is_no_failure(env, monkeypatch, entries, words):
    """W-453: the hooks row passed these guards and the surface row failed
    the whole health check for them."""
    monkeypatch.setattr(os_fit, "this_installation", lambda: "aaaa", raising=False)
    path = _route(env)
    assert _surface(env)[0] is selfcheck.Verdict.FAIL  # positive control: never activated
    _with_history(env, path, entries)
    rows = reachability_rows(env.home, env.claude)
    assert list(rows) == []
    (inactive,) = rows.inactive
    assert inactive.record_id == RID and inactive.detail.startswith(words), inactive.detail
    verdict, message = _surface(env)
    assert verdict is selfcheck.Verdict.PASS, message
    assert f"1 inactive on this machine ({RID}: {words}" in message
    assert selfcheck._check_hooks(env.home, env.claude)[0] is selfcheck.Verdict.PASS
    assert [(i.id, i.kind) for i in os_fit.inactive_here(env.home)] == [(RID, "guard")]


@pytest.mark.parametrize(
    "entries",
    [
        # written before the system was recorded: the ledger cannot tell
        [_on()],
        # this machine switched it on, so its registration was lost
        [_on(**HERE)],
        [_off(**HERE), _on(**HERE)],
        [_on(**HERE), _on(**WINDOWS), _off(**WINDOWS)],
        [_on(**HERE), _off(**OTHER_PC)],
        # switched off, then placed as a guard again and not switched on yet
        [_on(**HERE), _off(**HERE), REROUTED],
        # switched off by an entry that does not say where: this machine may
        # have activated it, and another may have switched its own copy off
        [_on(**UNSIGNED), _off(**UNSIGNED)],
        [_on(), _off()],
        [_on(**HERE), _off(**UNSIGNED)],
        [_on(**UNSIGNED), _off(**OTHER_PC)],
        [_on(**HERE), _off(**UNSIGNED), _on(**OTHER_PC), _off(**OTHER_PC)],
    ],
    ids=["unattributed", "lost", "off-then-lost", "lost-here-off-on-windows",
         "lost-here-off-elsewhere", "placed-again", "two-old-entries", "two-oldest-entries",
         "off-somewhere", "old-on-off-elsewhere", "off-somewhere-then-elsewhere"],
)
def test_a_guard_that_should_run_here_and_does_not_still_fails(env, monkeypatch, entries):
    monkeypatch.setattr(os_fit, "this_installation", lambda: "aaaa", raising=False)
    path = _route(env)
    _with_history(env, path, entries)
    (row,) = reachability_rows(env.home, env.claude)
    assert (row.state, row.reason) == ("unreachable", "not-registered")
    assert _surface(env)[0] is selfcheck.Verdict.FAIL
    assert os_fit.inactive_here(env.home) == []


def test_a_machine_that_cannot_be_told_apart_excuses_nothing(env, monkeypatch):
    """Without an identifier of its own, no entry is known to be another
    machine's, so a guard switched on somewhere is still asked for here."""
    path = _route(env)
    _with_history(env, path, [_on(**OTHER_PC)])
    monkeypatch.setattr(os_fit, "this_installation", lambda: "aaaa", raising=False)
    assert _surface(env)[0] is selfcheck.Verdict.PASS  # control
    monkeypatch.setattr(os_fit, "this_installation", lambda: None)
    assert _surface(env)[0] is selfcheck.Verdict.FAIL


@pytest.mark.parametrize("how", ["renamed", "setting"])
def test_a_new_machine_name_does_not_hide_a_lost_guard(env, monkeypatch, how):
    """Review finding 1: the entry named the machine by telemetry's actor, so
    renaming it made its own guard another machine's, and the guard's lost
    registration passed the health check."""
    monkeypatch.delenv("SELF_LEARN_ACTOR", raising=False)
    monkeypatch.setattr("socket.gethostname", lambda: "old-name")
    _route(env)
    assert cli.main(["hook", "activate", RID, "--no-push"]) == 0
    assert _surface(env)[0] is selfcheck.Verdict.PASS
    (env.claude / "settings.json").write_text("{}\n", encoding="utf-8")  # the registration is lost
    if how == "renamed":
        monkeypatch.setattr("socket.gethostname", lambda: "new-name")
    else:
        monkeypatch.setenv("SELF_LEARN_ACTOR", "new-name")
    from self_learn import telemetry

    if telemetry.actor() != "new-name":  # the default was read at import
        monkeypatch.setattr(telemetry, "actor", lambda: "new-name")
    (row,) = reachability_rows(env.home, env.claude)
    assert (row.state, row.reason) == ("unreachable", "not-registered")
    assert _surface(env)[0] is selfcheck.Verdict.FAIL


def test_switching_a_guard_off_and_on_through_the_command(env, monkeypatch):
    """The same through the door a person uses, without a hand-made history."""
    monkeypatch.setenv("SELF_LEARN_ACTOR", "this-pc")
    path = _route(env)
    assert cli.main(["hook", "activate", RID, "--no-push"]) == 0
    assert _surface(env)[0] is selfcheck.Verdict.PASS
    settings = env.claude / "settings.json"
    registered = settings.read_text(encoding="utf-8")
    settings.write_text("{}\n", encoding="utf-8")  # the registration is lost
    assert _surface(env)[0] is selfcheck.Verdict.FAIL
    settings.write_text(registered, encoding="utf-8")
    assert cli.main(["hook", "deactivate", RID, "--no-push"]) == 0
    verdict, message = _surface(env)
    assert verdict is selfcheck.Verdict.PASS, message
    assert f"`self-learn hook activate {RID}` turns it on" in message
    entries = [h for h in Record.from_path(path).history if h["event"].startswith("hook-")]
    assert [h["machine"] for h in entries] == ["this-pc", "this-pc"]
    assert [h["installation"] for h in entries] == [os_fit.this_installation()] * 2


def test_switching_off_again_settles_entries_that_do_not_say_where(env):
    path = _route(env)
    _with_history(env, path, [_on(**UNSIGNED), _off(**UNSIGNED)])
    assert _surface(env)[0] is selfcheck.Verdict.FAIL
    assert cli.main(["hook", "deactivate", RID, "--no-push"]) == 0
    assert _surface(env)[0] is selfcheck.Verdict.PASS


def test_a_guard_registered_here_is_reachable_whatever_its_history_says(env):
    path = _route(env)
    assert cli.main(["hook", "activate", RID, "--no-push"]) == 0
    _with_history(env, path, [{"event": "hook-activated", "note": "n", "platform": "windows"}])
    (row,) = reachability_rows(env.home, env.claude)
    assert row.state == "reachable"
    assert os_fit.inactive_here(env.home) == []


def test_a_skills_root_spelled_for_windows_makes_its_guards_inactive_not_missing(env):
    _route(env)
    hosts = env.home / "hosts.yaml"
    text = hosts.read_text(encoding="utf-8")
    hosts.write_text(text.replace(f"skills_root: {env.host}", "skills_root: C:\\Users\\a\\skills"),
                     encoding="utf-8")
    commit_all(env.home, "a registry written on Windows")
    verdict, message = selfcheck._check_hooks(env.home, env.claude)
    assert verdict is selfcheck.Verdict.PASS, message
    assert "missing" not in message and "recompile" not in message
    assert f"{RID}: inactive on this machine — the skills root in hosts.yaml is a path on Windows" in message
    assert _surface(env)[0] is selfcheck.Verdict.PASS
    assert [i.id for i in os_fit.inactive_here(env.home)] == [RID]


def test_the_premise_sweep_reads_an_inactive_guard_as_unavailable_not_failing(env):
    path = _route(env)
    sweep = "2026-11-29T00:00:00Z"
    placed, _ = premise_sweep.routed_lessons(env.home)
    rows = premise_sweep._placement_rows(env.home, placed, env.claude, sweep)
    reach = [r for r in rows if r["record"] == RID and r["premise"] == premise_sweep.REACH]
    # positive control: today's verdict is decided (with the overseer's hook
    # switch off, an unactivated guard "holds"), never `unavailable`
    assert [r["state"] for r in reach] == ["ok"]
    _with_history(env, path, [{"event": "hook-activated", "note": "n", "platform": "windows"}])
    placed, _ = premise_sweep.routed_lessons(env.home)
    rows = premise_sweep._placement_rows(env.home, placed, env.claude, sweep)
    reach = [r for r in rows if r["record"] == RID and r["premise"] == premise_sweep.REACH]
    assert [r["state"] for r in reach] == ["unavailable"]


def _doctor_row(home, name):
    (row,) = [r for r in os_fit.doctor_rows(home) if r[1] == name]
    return row


def test_the_doctor_counts_them_in_one_info_row(env, capsys):
    path = _route(env)
    verdict, _name, detail = _doctor_row(env.home, "inactive-here")
    assert verdict == "INFO" and detail.startswith("nothing is inactive on this machine")
    _with_history(env, path, [{"event": "hook-activated", "note": "n", "platform": "windows"}])
    verdict, _name, detail = _doctor_row(env.home, "inactive-here")
    assert verdict == "INFO" and detail.startswith("1 inactive on this machine (Linux)") and RID in detail
    capsys.readouterr()
    cli.main(["doctor"])
    out = capsys.readouterr().out
    assert "doctor: INFO inactive-here — 1 inactive on this machine (Linux)" in out
    assert out.index("inactive-here") < out.index("doctor: ---")


def test_a_premise_probe_for_windows_is_listed_with_its_kind(env):
    path = _route(env)
    record = Record.from_path(path)
    record._fm["premises"] = [  # noqa: SLF001 -- a stored premise, as written on Windows
        {"id": "p1", "claim": "the file is there",
         "probe": {"kind": "path", "path": "C:\\Users\\a\\x.txt"}}]
    record.write(path)
    commit_all(env.home, "a premise written on Windows")
    items = [i for i in os_fit.inactive_here(env.home) if i.kind == "premise probe"]
    assert [i.id for i in items] == [f"{RID}/p1"]
    assert "cannot run on Linux (a path on Windows)" in items[0].reason


def test_the_installation_is_named_without_giving_the_machine_away(monkeypatch, tmp_path):
    """The ledger may be shared, so it holds a digest, never the system's own
    identifier; and an empty or missing one names nothing."""
    machine_id = tmp_path / "machine-id"
    monkeypatch.setattr(os_fit, "MACHINE_ID_FILES", (str(machine_id),))
    assert os_fit.this_installation() is None
    machine_id.write_text("\n", encoding="utf-8")
    assert os_fit.this_installation() is None
    machine_id.write_text("0123456789abcdef0123456789abcdef\n", encoding="utf-8")
    first = os_fit.this_installation()
    assert first and "0123456789" not in first and first == os_fit.this_installation()
    machine_id.write_text("ffffffffffffffffffffffffffffffff\n", encoding="utf-8")
    assert os_fit.this_installation() not in (None, first)


def test_one_wording_for_every_surface():
    assert os_fit.inactive_text("x") == "inactive on this machine — x"
    assert os_fit.system_name("windows") == "Windows" and os_fit.system_name("linux") == "Linux"
    assert os_fit.this_platform() == "linux"


def test_a_lesson_whose_skills_root_is_a_windows_path_is_inactive_not_a_drift_failure(env):
    """A SKILL.md lesson in a ledger whose hosts.yaml was written on Windows:
    drift used to FAIL "target unresolvable — register the host"."""
    from support import make_behavior

    from self_learn.ledger_ops import create_record

    rid = "lrn-00005a11"
    create_record(env.home, make_behavior(scope="skill:s", record_id=rid, trigger="When about to edit the skill"))
    verbs.route(env.home, rid, dest="skill-md")
    assert selfcheck._check_drift(env.home)[0] is selfcheck.Verdict.PASS  # positive control
    hosts = env.home / "hosts.yaml"
    hosts.write_text(hosts.read_text(encoding="utf-8").replace(
        f"skills_root: {env.host}", "skills_root: C:\\Users\\a\\skills"), encoding="utf-8")
    commit_all(env.home, "a registry written on Windows")
    verdict, message = selfcheck._check_drift(env.home)
    assert verdict is selfcheck.Verdict.PASS, message
    assert f"1 inactive on this machine ({rid}: the skills root in hosts.yaml is a path on Windows" in message
    assert "register the host" not in message
    assert _surface(env)[0] is selfcheck.Verdict.PASS
    assert [(i.id, i.kind) for i in os_fit.inactive_here(env.home)] == [(rid, "other")]


# ------------------------------------------------- two accounts on one Windows PC


GUID = "0f0f0f0f-1111-2222-3333-444444444444"


def _digest(account: str) -> str:
    return hashlib.sha256(f"self-learn:{GUID}:{account}".encode()).hexdigest()[:16]


@pytest.fixture
def windows_pc(monkeypatch):
    """This process as a Windows account; the returned call switches to
    another. Every account of the PC reads the same machine identifier."""
    monkeypatch.setattr(os_fit, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(os_fit, "_system_machine_id", lambda: GUID)

    def sign_in(account: str | None) -> None:
        def current() -> str:
            if account is None:
                raise OSError("no account")
            return account

        monkeypatch.setattr(fsops, "current_account", current, raising=False)

    return sign_in


@pytest.mark.parametrize("who_switched_it_off", ["the other account", "this account"])
def test_one_account_switching_its_guard_off_does_not_excuse_anothers(
    env, monkeypatch, tmp_path, windows_pc, who_switched_it_off
):
    """Two people on one PC with one ledger, each with their own Claude
    settings. B switches its own copy off; A's copy is then lost."""
    _route(env)
    other = tmp_path / "claude-dir-b"
    (other / "hooks").mkdir(parents=True)
    (other / "settings.json").write_text("{}\n", encoding="utf-8")

    def as_account(sid: str, claude: Path, verb: str) -> None:
        windows_pc(sid)
        monkeypatch.setenv("SELF_LEARN_CLAUDE_DIR", str(claude))
        assert cli.main(["hook", verb, RID, "--no-push"]) == 0

    as_account("S-1-5-21-1-2-3-1001", env.claude, "activate")
    as_account("S-1-5-21-1-2-3-1002", other, "activate")
    as_account("S-1-5-21-1-2-3-1002", other, "deactivate")
    if who_switched_it_off == "this account":
        as_account("S-1-5-21-1-2-3-1001", env.claude, "deactivate")
    windows_pc("S-1-5-21-1-2-3-1001")
    monkeypatch.setenv("SELF_LEARN_CLAUDE_DIR", str(env.claude))
    if who_switched_it_off == "this account":  # control
        verdict, message = _surface(env)
        assert verdict is selfcheck.Verdict.PASS, message
        assert "switched off on " in message
        return
    assert _surface(env)[0] is selfcheck.Verdict.PASS  # still registered
    (env.claude / "settings.json").write_text("{}\n", encoding="utf-8")
    assert _surface(env)[0] is selfcheck.Verdict.FAIL


@pytest.mark.parametrize(
    "entries, excused",
    [
        (lambda me, pc: [_on(installation=me), _off(installation=pc)], False),
        (lambda me, pc: [_on(installation=pc)], False),
        (lambda me, pc: [_on(installation=pc), _off(installation=me)], True),
    ],
    ids=["off-by-someone-here", "on-by-someone-here", "off-by-me"],
)
def test_an_entry_that_names_only_the_machine_is_nobodys(env, windows_pc, entries, excused):
    """Some account of this PC wrote it: not known to be this one's, so it
    answers nothing, and not known to be another's, so it excuses nothing."""
    windows_pc("S-1-5-21-1-2-3-1001")
    path = _route(env)
    me = os_fit.this_installation()
    assert me == _digest("S-1-5-21-1-2-3-1001")
    _with_history(env, path, [{"platform": "linux", **e} for e in entries(me, _digest(""))])
    assert (_surface(env)[0] is selfcheck.Verdict.PASS) is excused


def test_an_account_that_cannot_be_read_signs_nothing(windows_pc):
    windows_pc(None)
    assert os_fit.this_installation() is None


def test_an_entry_written_on_linux_keeps_its_signature(monkeypatch, tmp_path):
    """Entries already in a ledger carry this digest and must stay known."""
    machine_id = tmp_path / "machine-id"
    machine_id.write_text(GUID + "\n", encoding="utf-8")
    monkeypatch.setattr(os_fit, "MACHINE_ID_FILES", (str(machine_id),))
    assert os_fit.this_installation() == _digest(str(os.getuid()))
