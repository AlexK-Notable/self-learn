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


def test_hand_edit_refuses_before_a_checkpointed_route_would_halt(placed, tmp_path):
    home, settings, case = placed
    sheet = _correction(tmp_path, home, case)
    before = settings.read_bytes().replace(OLD.encode(), b"Write")
    settings.write_bytes(before)
    head = gitops.head_sha(home)
    result = _run(home, sheet)
    assert result.state == "refused" and "matcher" in result.detail
    assert gitops.head_sha(home) == head and settings.read_bytes() == before


@pytest.mark.parametrize("edit", ["matcher", "handler", "duplicate", "event", "disabled", "missing"])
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
    elif edit == "missing":
        items.clear()
    before = json.dumps(data).encode()
    settings.write_bytes(before)
    head = gitops.head_sha(home)
    cache = tmp_path / "job"
    result = maintenance.run(home, cache)
    assert settings.read_bytes() == before and gitops.head_sha(home) == head
    if edit != "missing":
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
    with pytest.raises(verbs.NeedsPerson, match="matcher"):
        _interrupted(home)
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
