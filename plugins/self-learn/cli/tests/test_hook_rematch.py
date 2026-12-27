"""W-630. A correction changes the tools of an already registered hook."""

import json
import os

import pytest

from self_learn import batch, config, gitops, maintenance, selfcheck, verbs
from support import make_env
from test_advisory_hooks import _sheet_hook_input
from test_batch_2026_11_14 import _reconsider, _record, _sheet
from test_hook_activation import _real_claude_dir_never_touched  # noqa: F401
from test_u3b_steward_authority import _route_through_a_case, claude_dir  # noqa: F401

RID = "lrn-b6300001"
EVENT = "PreToolUse"
OLD = "Edit|Write"
NEW = "Edit|Write|Bash"
pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX symlink and shell command")


def _input(tools):
    data = _sheet_hook_input(EVENT)
    data["hook"]["tools"] = tools.split("|")
    return data


def _line(tools):
    return {"id": RID, "verb": "route", "dest": "hook", "hook": _input(tools)}


def _run(home, sheet):
    return batch.run(home, sheet, actor="steward", hook_activation=True, no_push=True).items[0]


@pytest.fixture
def placed(tmp_path, claude_dir, monkeypatch):
    home = make_env(tmp_path).ledger
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(config, "hook_activation_enabled", lambda home: True)
    first = _route_through_a_case(home, tmp_path, RID)
    case = _reconsider(home, tmp_path, RID, first)
    settings = claude_dir / "settings.json"
    settings.write_text('{"untouched": true}\n', encoding="utf-8")
    result = _run(home, batch.load_sheet(_sheet(tmp_path, [_line(OLD)], case), home=home))
    assert result.state == "applied", result.detail
    assert _items(settings)[0]["matcher"] == OLD
    return home, settings, case


def _items(settings):
    return json.loads(settings.read_bytes())["hooks"][EVENT]


def _correction(tmp_path, home, case):
    second = _reconsider(home, tmp_path, RID, case)
    return batch.load_sheet(_sheet(tmp_path, [_line(NEW)], second), home=home)


def _interrupted(home):
    # Earlier versions committed the reroute but refused its activation.
    verbs.reroute(home, RID, dest="hook", hook_input=_input(NEW), by="steward", no_push=True)
    assert _record(home, RID).routing["hook"]["tools"] == NEW.split("|")


def test_reconsider_moves_only_our_command_and_keeps_the_backup(placed, tmp_path):
    home, settings, case = placed
    data = json.loads(settings.read_bytes())
    old = data["hooks"][EVENT][0]
    own = old["hooks"][0]
    neighbor = {"type": "command", "command": "another-check"}
    old["hooks"].append(neighbor)
    before = (json.dumps(data, indent=4) + "\n").replace("\n", "\r\n").encode()
    settings.write_bytes(before)
    sheet = _correction(tmp_path, home, case)
    result = _run(home, sheet)
    assert result.state == "applied", result.detail
    assert _items(settings) == [{"matcher": OLD, "hooks": [neighbor]},
                                 {"matcher": NEW, "hooks": [own]}]
    assert json.loads(settings.read_bytes())["untouched"]
    assert b'\r\n    "hooks"' in settings.read_bytes()
    assert before in [p.read_bytes() for p in settings.parent.glob("settings.json.self-learn-bak.*")]
    assert selfcheck._check_surface(home, settings.parent)[0] is selfcheck.Verdict.PASS
    assert _run(home, sheet).state == "already-applied"


def test_maintenance_repairs_a_current_script_once(placed, tmp_path):
    home, settings, _ = placed
    _interrupted(home)
    cache = tmp_path / "job"
    result = maintenance.run(home, cache)
    assert _items(settings)[0]["matcher"] == NEW, result
    assert result.status == "ran"
    assert maintenance.read_state(cache)["hooks_rematched"] == [RID]
    head, stamp = gitops.head_sha(home), settings.stat().st_mtime_ns
    assert maintenance.run(home, cache).status == "idle"
    assert (gitops.head_sha(home), settings.stat().st_mtime_ns) == (head, stamp)


def test_surface_names_the_lesson_and_why(placed):
    home, settings, _ = placed
    _interrupted(home)
    verdict, text = selfcheck._check_surface(home, settings.parent)
    assert verdict is selfcheck.Verdict.FAIL and "1 UNREACHABLE" in text
    assert RID in text and "matcher-mismatch" in text and OLD in text and "Bash" in text


@pytest.mark.parametrize("manual", [b"Write", b"*"])
def test_hand_edit_refuses_before_a_checkpointed_route_would_halt(placed, tmp_path, manual):
    home, settings, case = placed
    sheet = _correction(tmp_path, home, case)
    before = settings.read_bytes().replace(OLD.encode(), manual)
    settings.write_bytes(before)
    head = gitops.head_sha(home)
    result = _run(home, sheet)
    assert result.state == "refused" and "matcher" in result.detail
    assert gitops.head_sha(home) == head and settings.read_bytes() == before


@pytest.mark.parametrize("edit", ["matcher", "handler", "duplicate", "event", "disabled"])
def test_maintenance_leaves_and_names_conflicts(placed, tmp_path, monkeypatch, edit):
    home, settings, _ = placed
    _interrupted(home)
    data = json.loads(settings.read_bytes())
    items = data["hooks"][EVENT]
    if edit == "matcher":
        items[0]["matcher"] = "Write"
    elif edit == "handler":
        items[0]["hooks"][0]["timeout"] = 3
    elif edit == "duplicate":
        items.append(items[0])
    elif edit == "event":
        data["hooks"]["PostToolUse"] = data["hooks"].pop(EVENT)
    elif edit == "disabled":
        monkeypatch.setattr(config, "hook_activation_enabled", lambda home: False)
    before = json.dumps(data).encode()
    settings.write_bytes(before)
    head = gitops.head_sha(home)
    cache = tmp_path / "job"
    result = maintenance.run(home, cache)
    assert settings.read_bytes() == before and gitops.head_sha(home) == head
    assert RID in result.hooks_refused
    assert maintenance.read_state(cache)["hooks_refused"][RID]


def test_failed_verification_undoes_the_move_and_retries_next_day(placed, tmp_path, monkeypatch):
    from self_learn import hook_activation

    home, settings, _ = placed
    _interrupted(home)
    before = settings.read_bytes()
    observed = []

    def fail(*args):
        observed.append(_items(settings)[0]["matcher"])
        raise hook_activation.HookActivationError("verification failure")

    cache = tmp_path / "job"
    with monkeypatch.context() as m:
        m.setattr(hook_activation, "_report_hook_health", fail)
        result = maintenance.run(home, cache, now=100000)
    assert observed == [NEW] and "verification failure" in result.hooks_refused[RID]
    assert settings.read_bytes() == before
    assert not maintenance.is_due(home, cache, 100001)
    assert maintenance.is_due(home, cache, 100000 + 86400)
    maintenance.run(home, cache, now=100000 + 86400)
    assert _items(settings)[0]["matcher"] == NEW


def test_maintenance_never_commits_an_unrelated_edit_to_the_record(placed, tmp_path):
    home, settings, _ = placed
    _interrupted(home)
    path = verbs.find_record_path(home, RID)
    before = settings.read_bytes()
    head = gitops.head_sha(home)
    path.write_bytes(path.read_bytes() + b"\nAn unfinished note.\n")
    assert gitops.paths_dirty(home, path)
    result = maintenance.run(home, tmp_path / "job")
    assert RID in result.hooks_refused
    assert gitops.head_sha(home) == head and settings.read_bytes() == before


def test_removed_between_selection_and_write_stays_removed(placed, tmp_path, monkeypatch):
    home, settings, _ = placed
    _interrupted(home)
    activate = verbs.hook_activate
    calls = []

    def remove_then_activate(*args, **kwargs):
        calls.append(args[1])
        settings.write_bytes(b"{}")
        return activate(*args, **kwargs)

    monkeypatch.setattr(verbs, "hook_activate", remove_then_activate)
    head = gitops.head_sha(home)
    result = maintenance.run(home, tmp_path / "job")
    assert calls == [RID] and RID in result.hooks_refused
    assert settings.read_bytes() == b"{}" and gitops.head_sha(home) == head


def test_maintenance_keeps_a_bom_and_the_health_checks_can_read_it(placed, tmp_path):
    home, settings, _ = placed
    _interrupted(home)
    bom = b"\xef\xbb\xbf"
    settings.write_bytes(bom + settings.read_bytes())
    maintenance.run(home, tmp_path / "job")
    assert settings.read_bytes().startswith(bom) and _items(settings)[0]["matcher"] == NEW
    assert selfcheck._check_hooks(home, settings.parent)[0] is selfcheck.Verdict.PASS
    assert selfcheck._check_surface(home, settings.parent)[0] is selfcheck.Verdict.PASS
    verbs.hook_deactivate(home, RID, no_push=True)
    assert settings.read_bytes().startswith(bom) and json.loads(settings.read_bytes())["untouched"]


def test_verifying_a_manual_registration_does_not_make_it_ours(placed, tmp_path):
    home, settings, _ = placed
    manual = settings.read_bytes()
    verbs.hook_deactivate(home, RID, no_push=True)
    settings.write_bytes(manual)
    verbs.hook_activate(home, RID, no_push=True)
    assert "already registered" in _record(home, RID).history[-1]["note"]
    result = _run(home, _correction(tmp_path, home, placed[2]))
    assert result.state == "refused" and "matcher" in result.detail
    assert settings.read_bytes() == manual


def test_narrowing_uses_the_latest_write_even_after_an_idempotent_check(placed, tmp_path):
    home, settings, case = placed
    sheet = _correction(tmp_path, home, case)
    assert _run(home, sheet).state == "applied"
    assert _items(settings)[0]["matcher"] == NEW
    verbs.hook_activate(home, RID, no_push=True)
    third = _reconsider(home, tmp_path, RID, sheet.case)
    narrow = batch.load_sheet(_sheet(tmp_path, [_line(OLD)], third), home=home)
    result = _run(home, narrow)
    assert result.state == "applied", result.detail
    assert [item["matcher"] for item in _items(settings)] == [OLD]


def test_a_disabled_sheet_defers_registration_until_the_switch_is_on(placed, tmp_path, monkeypatch):
    home, settings, case = placed
    sheet = _correction(tmp_path, home, case)
    with monkeypatch.context() as m:
        m.setattr(config, "hook_activation_enabled", lambda home: False)
        result = batch.run(home, sheet, actor="steward", hook_activation=False, no_push=True)
        assert result.items[0].state == "applied", result.items[0].detail
        assert "delegated" in result.items[0].detail
        assert _items(settings)[0]["matcher"] == OLD
        assert RID in maintenance.run(home, tmp_path / "job").hooks_refused
    maintenance.run(home, tmp_path / "job")
    assert _items(settings)[0]["matcher"] == NEW


def test_maintenance_rematches_after_regenerating_the_script(placed, tmp_path, monkeypatch):
    from test_hook_regenerate import _older_compiler

    home, settings, _ = placed
    with monkeypatch.context() as m:
        _older_compiler(m)
        _interrupted(home)
    result = maintenance.run(home, tmp_path / "job")
    assert result.hooks_regenerated == [RID] and result.hooks_rematched == [RID]
    assert _items(settings)[0]["matcher"] == NEW
    assert selfcheck._check_surface(home, settings.parent)[0] is selfcheck.Verdict.PASS


def test_creating_settings_does_not_claim_another_profiles_registration(placed, tmp_path, monkeypatch):
    from self_learn.hook_compiler import command_for

    home, settings, _ = placed
    verbs.hook_deactivate(home, RID, no_push=True)
    settings.unlink()
    verbs.hook_activate(home, RID, no_push=True)
    _interrupted(home)
    other = tmp_path / "second-profile"
    (other / "hooks").mkdir(parents=True)
    link = next((settings.parent / "hooks").glob("*.sh"))
    (other / "hooks" / link.name).symlink_to(link.resolve())
    data = json.loads(settings.read_bytes())
    data["hooks"][EVENT][0]["hooks"][0]["command"] = command_for(link.name, other)
    manual = json.dumps(data).encode()
    (other / "settings.json").write_bytes(manual)
    monkeypatch.setenv("SELF_LEARN_CLAUDE_DIR", str(other))
    result = maintenance.run(home, tmp_path / "job")
    assert RID in result.hooks_refused
    assert (other / "settings.json").read_bytes() == manual


def test_original_created_profile_is_proved_by_the_activation_receipt(placed, tmp_path):
    home, settings, _ = placed
    verbs.hook_deactivate(home, RID, no_push=True)
    settings.unlink()
    verbs.hook_activate(home, RID, no_push=True)
    assert "settings.json created" in _record(home, RID).history[-1]["note"]
    _interrupted(home)
    result = maintenance.run(home, tmp_path / "job")
    assert result.hooks_rematched == [RID], result.hooks_refused
    assert _items(settings)[0]["matcher"] == NEW


def _change_sheet(tmp_path, home, case, *, tools=OLD, event=EVENT):
    line = _line(tools)
    line["hook"]["hook"].update(event=event, warn_message="Check the generated files first")
    second = _reconsider(home, tmp_path, RID, case)
    return batch.load_sheet(_sheet(tmp_path, [line], second), home=home)


@pytest.mark.parametrize("gate,tools,manual", [
    (True, OLD, "Write"), (True, OLD, "*"), (True, OLD, None),
    (False, OLD, None), (False, NEW, None),
])
def test_correction_keeps_settings_and_finishes_the_checkpoint(
        placed, tmp_path, gate, tools, manual):
    home, settings, case = placed
    sheet = _change_sheet(tmp_path, home, case, tools=tools)
    before = settings.read_bytes().replace(OLD.encode(), manual.encode()) if manual else b"{broken"
    settings.write_bytes(before)
    script = next((settings.parent / "hooks").glob("*.sh"))
    original = script.read_bytes()
    preview = batch.dry_run(home, sheet, actor="steward", hook_activation=gate)
    result = batch.run(
        home, sheet, no_push=True, actor="steward", hook_activation=gate,
        continuation=batch.BatchContinuation("fix-round", sheet.case, sheet.sheet_digest, {}),
        checkpoint=lambda partial: {"state": "ok"},
    )
    item = result.items[0]
    assert item.state == "applied" and item.rc == 0, item.detail
    assert preview.items[0].state == "would-apply"
    assert result.preserved_receipt_items == {item.n}
    assert script.read_bytes() != original and b"Check the generated files first" in script.read_bytes()
    assert settings.read_bytes() == before
    if gate:
        assert "left" in item.detail and "registration" in item.detail
    else:
        assert "delegated" in item.detail


def test_event_change_is_explained_before_any_commit(placed, tmp_path):
    home, settings, case = placed
    sheet = _change_sheet(tmp_path, home, case, event="PostToolUse")
    head = gitops.head_sha(home)
    result = _run(home, sheet)
    assert result.state == "refused" and gitops.head_sha(home) == head
    assert "event" in result.detail and EVENT in result.detail and "PostToolUse" in result.detail
    assert "hand edit" not in result.detail


def test_history_records_the_actual_write_and_move_only(placed, tmp_path):
    home, _, case = placed
    result = _run(home, _correction(tmp_path, home, case))
    assert result.state == "applied"
    verbs.hook_activate(home, RID, no_push=True)
    rows = [r for r in _record(home, RID).history if r["event"] == "hook-activated"]
    assert [(r.get("registered_event"), r.get("registered_matcher")) for r in rows] == [
        (EVENT, OLD), (EVENT, NEW), (None, None),
    ]


def _fresh_route(home):
    verbs.retire(home, RID, covered_by="skill-md:s", no_push=True)
    verbs.reopen(home, RID, no_push=True)
    verbs.route(home, RID, dest="hook", hook_input=_input(NEW), no_push=True)
    assert any(row["event"] == "resolution" for row in _record(home, RID).history)


def test_fresh_route_uses_the_stored_matcher_after_reopen(placed, tmp_path):
    home, settings, _ = placed
    _fresh_route(home)
    assert _items(settings)[0]["matcher"] == OLD
    result = maintenance.run(home, tmp_path / "job")
    assert result.hooks_rematched == [RID], result.hooks_refused
    assert _items(settings)[0]["matcher"] == NEW


def _legacy(home):
    from support import commit_all

    path = verbs.find_record_path(home, RID)
    record = _record(home, RID)
    for row in record._fm["history"]:
        row.pop("registered_event", None)
        row.pop("registered_matcher", None)
    record.write(path)
    if gitops.paths_dirty(home, path):
        commit_all(home, "Earlier format")


def test_legacy_activation_cannot_claim_a_new_matcher_after_reopen(placed):
    home, settings, _ = placed
    _legacy(home)
    _fresh_route(home)
    manual = settings.read_bytes().replace(OLD.encode(), NEW.encode())
    settings.write_bytes(manual)
    verbs.reroute(home, RID, dest="hook", hook_input=_input(OLD), no_push=True)
    with pytest.raises(verbs.VerbError, match="matcher"):
        verbs.hook_activate(home, RID, no_push=True)
    assert settings.read_bytes() == manual


def test_legacy_activation_still_proves_an_ordinary_reroute(placed, tmp_path):
    home, settings, _ = placed
    _legacy(home)
    _interrupted(home)
    result = maintenance.run(home, tmp_path / "job")
    assert result.hooks_rematched == [RID]
    assert _items(settings)[0]["matcher"] == NEW


@pytest.mark.parametrize("initial", [b"{}\n", b'{"permissions":{}}'])
def test_settings_without_indentation_get_two_spaces(placed, initial):
    home, settings, _ = placed
    verbs.hook_deactivate(home, RID, no_push=True)
    settings.write_bytes(initial)
    verbs.hook_activate(home, RID, no_push=True)
    assert _items(settings)[0]["matcher"] == OLD
    assert b'\n  "hooks": {' in settings.read_bytes()


def _second_hook(home):
    other = "lrn-b6300002"
    from test_u3b_steward_authority import _behavior_lesson
    from types import SimpleNamespace

    _behavior_lesson(SimpleNamespace(ledger=home), other)
    verbs.route(home, other, dest="hook", hook_input=_input(OLD), no_push=True)
    verbs.hook_activate(home, other, no_push=True)
    return other


def test_broken_settings_reported_once_for_two_hooks(placed, tmp_path, capsys):
    home, settings, _ = placed
    _second_hook(home)
    assert len(_items(settings)) == 2
    settings.write_bytes(b"{broken")
    cache = tmp_path / "job"
    capsys.readouterr()
    maintenance.run(home, cache)
    assert capsys.readouterr().err.count("unparseable") == 1
    assert json.dumps(maintenance.read_state(cache)).count("unparseable") == 1


@pytest.mark.parametrize("matcher", ["*", "Bash|Write|Edit|Read"])
def test_maintenance_leaves_a_covering_manual_matcher_quiet(placed, tmp_path, matcher):
    home, settings, _ = placed
    _interrupted(home)
    manual = settings.read_bytes().replace(OLD.encode(), matcher.encode())
    settings.write_bytes(manual)
    assert selfcheck._check_surface(home, settings.parent)[0] is selfcheck.Verdict.PASS
    result = maintenance.run(home, tmp_path / "job")
    assert not result.hooks_refused and not result.hooks_rematched
    assert settings.read_bytes() == manual


def test_missing_registration_stays_missing_while_its_neighbor_moves(placed, tmp_path):
    home, settings, _ = placed
    other = _second_hook(home)
    _interrupted(home)
    verbs.reroute(home, other, dest="hook", hook_input=_input(NEW), no_push=True)
    data = json.loads(settings.read_bytes())
    items = data["hooks"][EVENT]
    assert len(items) == 2
    del items[1]
    settings.write_text(json.dumps(data), encoding="utf-8")
    result = maintenance.run(home, tmp_path / "job")
    assert result.hooks_rematched == [RID]
    assert _items(settings) == [{"matcher": NEW, "hooks": items[0]["hooks"]}]


@pytest.fixture
def earlier_windows(placed, monkeypatch):
    """Drive the Windows activation code on Linux with a real rule file."""
    from types import SimpleNamespace
    from test_windows_hook_activation import _program
    from self_learn import hook_activation as activation

    home, settings, _ = placed
    _interrupted(home)
    settings.write_bytes(b"{}")
    program = _program()
    monkeypatch.setattr(activation, "os", SimpleNamespace(name="nt", path=os.path))
    monkeypatch.setattr(activation, "hook_program", lambda: program)
    verbs.hook_activate(home, RID, no_push=True)
    data = json.loads(settings.read_bytes())
    item = data["hooks"][EVENT][0]
    assert item["matcher"] == NEW + "|PowerShell"
    item["matcher"] = NEW
    settings.write_bytes(json.dumps(data, indent=4).replace("\n", "\r\n").encode())
    return home, settings


@pytest.mark.parametrize("operation", ["preflight", "maintenance", "recompile"])
def test_windows_bash_only_entry_is_owned_and_keeps_style(earlier_windows, tmp_path, operation):
    from self_learn import hook_activation as activation

    home, settings = earlier_windows
    path = verbs.find_record_path(home, RID)
    record = _record(home, RID)
    meta = record.routing["hook"]
    rule = next((settings.parent / "hooks").glob("*.rule.json"))
    if operation == "preflight":
        activation.check_rematch(path, record, meta, settings.parent)
        return
    if operation == "maintenance":
        result = maintenance.run(home, tmp_path / "job")
        assert result.hooks_rematched == [RID], result.hooks_refused
    else:
        assert activation._bring_forward_settings(record, meta, settings.parent, rule) is None
    assert _items(settings)[0]["matcher"] == NEW + "|PowerShell"
    assert b'\r\n    "hooks"' in settings.read_bytes() and not settings.read_bytes().endswith(b"\n")


def test_windows_legacy_matcher_can_move_when_the_tool_list_also_changes(earlier_windows):
    home, settings = earlier_windows
    _legacy(home)
    assert _items(settings)[0]["matcher"] == NEW
    verbs.reroute(home, RID, dest="hook", hook_input=_input(OLD),
                  register_hook=True, no_push=True)
    verbs.hook_activate(home, RID, no_push=True)
    assert _items(settings)[0]["matcher"] == OLD
    assert _record(home, RID).history[-1]["registered_matcher"] == OLD


@pytest.fixture
def delegated_hook(tmp_path, claude_dir, monkeypatch):
    from test_steward_refusals import _case
    from test_u3b_steward_authority import _behavior_lesson, _record_case

    env = make_env(tmp_path)
    home = env.ledger
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    _behavior_lesson(env, RID)
    case = _record_case(home, tmp_path, _case([RID], "route", "route"))
    sheet = batch.load_sheet(_sheet(tmp_path, [_line(OLD)], case), home=home)
    result = batch.run(home, sheet, no_push=True, actor="steward", hook_activation=False)
    assert result.items[0].state == "applied" and "delegated" in result.items[0].detail
    settings = claude_dir / "settings.json"
    assert not settings.exists()
    return home, settings, case, sheet


def test_never_registered_correction_retries_after_settings_repair(delegated_hook, tmp_path):
    home, settings, case, _ = delegated_hook
    sheet = _change_sheet(tmp_path, home, case)
    settings.write_bytes(b"{broken")
    failed = _run(home, sheet)
    assert failed.state == "refused" and "unparseable" in failed.detail
    assert "delegated" in [r for r in _record(home, RID).history if r["event"] == "hook-activated"][-1]["note"]
    settings.write_bytes(b"{}")
    retry = _run(home, sheet)
    assert retry.state == "applied", retry.detail
    assert _items(settings)[0]["matcher"] == OLD


def test_leftover_warning_does_not_hide_delegated_activation(delegated_hook):
    from support import commit_all

    home, settings, _, sheet = delegated_hook
    record = _record(home, RID)
    record.append_history("hook-activated", {"note": "registration left unchanged — unparseable settings.json"})
    record.write(verbs.find_record_path(home, RID))
    commit_all(home, "Earlier warning receipt")
    settings.write_bytes(b"{}")
    result = _run(home, sheet)
    assert result.state == "applied", result.detail
    assert _items(settings)[0]["matcher"] == OLD


def test_script_correction_moves_our_outdated_entry(placed, tmp_path):
    home, settings, case = placed
    widened = _correction(tmp_path, home, case)
    result = batch.run(home, widened, actor="steward", hook_activation=False, no_push=True)
    assert result.items[0].state == "applied" and _items(settings)[0]["matcher"] == OLD
    item = _run(home, _change_sheet(tmp_path, home, widened.case, tools=NEW))
    assert item.state == "applied" and "moved from matcher" in item.detail, item.detail
    assert _items(settings)[0]["matcher"] == NEW
    assert _record(home, RID).history[-1]["registered_matcher"] == NEW


def test_undone_matcher_cannot_be_committed_by_reconciliation(placed, tmp_path, monkeypatch):
    from self_learn import reconcile

    home, settings, _ = placed
    _interrupted(home)
    path = verbs.find_record_path(home, RID)
    head = gitops.head_sha(home)
    before, entry = path.read_bytes(), settings.read_bytes()
    seen = []

    def fail_commit(repo, message, **kwargs):
        seen.append((_items(settings)[0]["matcher"], _record(home, RID).history[-1]["registered_matcher"],
                     bool(gitops.staged_diff(home, [path]))))
        raise gitops.GitOpsError("simulated commit failure after staging")

    with monkeypatch.context() as m:
        m.setattr(gitops, "commit", fail_commit)
        result = maintenance.run(home, tmp_path / "job")
    assert seen == [(NEW, NEW, True)] and RID in result.hooks_refused
    assert gitops.head_sha(home) == head and settings.read_bytes() == entry
    assert path.read_bytes() == before
    assert not gitops.paths_dirty(home, path) and path not in reconcile.find_orphans(home)[0]
    assert maintenance.run(home, tmp_path / "job").hooks_rematched == [RID]
    assert _items(settings)[0]["matcher"] == NEW


@pytest.mark.parametrize("edit", [False, True])
def test_hook_return_after_time_away_checks_then_moves_only_our_entry(placed, tmp_path, edit):
    home, settings, case = placed
    away = _reconsider(home, tmp_path, RID, case)
    line = {"id": RID, "verb": "route", "dest": "skill-md"}
    result = _run(home, batch.load_sheet(_sheet(tmp_path, [line], away), home=home))
    assert result.state == "applied", result.detail
    assert _record(home, RID).routing["destination"] == "skill-md"
    assert _items(settings)[0]["matcher"] == OLD
    if edit:
        settings.write_bytes(settings.read_bytes().replace(OLD.encode(), b"Write"))
    sheet = _correction(tmp_path, home, away)
    head, before = gitops.head_sha(home), settings.read_bytes()
    preview = batch.dry_run(home, sheet, actor="steward", hook_activation=True)
    result = _run(home, sheet)
    if edit:
        assert preview.items[0].state == "would-refuse" and result.state == "refused"
        assert "matcher" in result.detail and gitops.head_sha(home) == head
        assert settings.read_bytes() == before
    else:
        assert preview.items[0].state == "would-apply" and result.state == "applied", result.detail
        assert _items(settings)[0]["matcher"] == NEW


def test_never_registered_in_this_profile_cannot_assume_unreadable_settings(placed, tmp_path, monkeypatch):
    home, _, case = placed
    other = tmp_path / "other-profile"
    other.mkdir()
    settings = other / "settings.json"
    settings.write_bytes(b"{broken")
    monkeypatch.setenv("SELF_LEARN_CLAUDE_DIR", str(other))
    item = _run(home, _change_sheet(tmp_path, home, case))
    assert item.state == "refused" and "unparseable" in item.detail
