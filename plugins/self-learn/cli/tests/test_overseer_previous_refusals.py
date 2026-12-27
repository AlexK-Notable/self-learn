"""The next review sees only the runner's refused decisions."""
import json

from ruamel.yaml import YAML

from self_learn import ledger_ops
from self_learn.overseer import discovery, run
from support import commit_all, make_behavior, make_env, make_home
from test_overseer_phase_b_facts import A, B, SWEEP_1, SWEEP_2, SWEEP_3, _seed
from test_overseer_run import _seed_parked_reject


def _review(home, rid, stamp, *notes):
    runs = home / "cases" / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    path = runs / f"{rid}.json"
    path.write_text(json.dumps({"version": 1, "run_id": rid, "started": stamp, "actor": "overseer",
                                "status": "complete", "runner_notes": notes}), encoding="utf-8")
    commit_all(home, "finished review")
    return path


def _refusals(home, stage):
    run._full_inputs(home, stage, (), [], answers_since=None)
    return YAML(typ="safe").load(stage / "previous-refusals.yaml")


def _search_history(home, workspace):
    discovery.stage_inputs(home, workspace, run._write_stage, answers=[])
    return YAML(typ="safe").load(workspace / "history.yaml")


def test_damaged_older_review_and_newer_steward_do_not_hide_readable_runs(tmp_path):
    home = make_home(tmp_path)
    old = _review(home, "ffff9999", SWEEP_1)
    drop = "skill-candidates.yaml: candidate build dropped — name missing"
    _review(home, "aaaa1111", SWEEP_2, drop)
    steward = home / "cases" / "runs" / "bbbb2222.json"
    steward.write_text(json.dumps({"version": 1, "run_id": steward.stem, "started": SWEEP_3,
                                   "actor": "steward", "status": "complete"}), encoding="utf-8")
    commit_all(home, "later steward")
    for path in (old, steward):
        path.write_text("{", encoding="utf-8")
    commit_all(home, "damage two records after the latest review")
    prior = _refusals(home, tmp_path / "second")
    assert prior["run"] == "aaaa1111" and drop in prior["refusals"]
    assert set(prior["unreadable_runs"]) == {old.stem, steward.stem}
    past = _search_history(home, tmp_path / "search")
    assert set(past["unreadable_runs"]) == {old.stem, steward.stem}
    assert drop in past["refused_candidates"][0]["refusals"]


def test_unreadable_lesson_does_not_erase_other_refusals(tmp_path):
    env = make_env(tmp_path)
    home = env.ledger
    _seed(env, A)
    _seed(env, B)
    move = f"sheet-ok.yaml item 1 (reroute {A}): not applied — missing file"
    _review(home, "aaaa1111", SWEEP_1, f"case-b.yaml: dropped — cannot place {B}", move)
    _review(home, "bbbb2222", SWEEP_2, "case-next.yaml: dropped — missing sheet")
    ledger_ops.find_record_path(home, B).write_text("broken", encoding="utf-8")
    commit_all(home, "damage one lesson")
    prior = _refusals(home, tmp_path / "second")
    assert prior["run"] == "bbbb2222" and prior["refusals"]
    assert move in prior["earlier"][0]["refusals"] and prior["unreadable_lessons"] == [B]


def test_record_damaged_from_creation_is_ordered_by_git_introduction(tmp_path):
    home = make_home(tmp_path)
    runs = home / "cases" / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    (runs / "ffff9999.json").write_text("{", encoding="utf-8")
    commit_all(home, "old run missing even its first header")
    _review(home, "aaaa1111", SWEEP_2, "case-b.yaml: dropped — bad pair")
    prior = _refusals(home, tmp_path / "second")
    assert prior["run"] == "aaaa1111" and prior["unreadable_runs"] == ["ffff9999"]
    (runs / "00001111.json").write_text("{", encoding="utf-8")
    commit_all(home, "new run missing even its first header")
    newest = _refusals(home, tmp_path / "third")
    assert newest["state"] == "unavailable" and newest.get("run") is None
    assert set(newest["unreadable_runs"]) == {"ffff9999", "00001111"}


def test_quiet_review_does_not_erase_unresolved_lesson_or_parked_case(tmp_path):
    env = make_env(tmp_path)
    home = env.ledger
    _seed(env, A)
    ledger_ops.create_record(home, make_behavior(record_id=B))
    commit_all(home, "waiting for a decision")
    _, parked = _seed_parked_reject(home, tmp_path)
    move = f"case-fix.yaml: dropped with sheet-fix.yaml — item 1 (reroute {A}) would be refused: no file"
    waiting = f"sheet-b.yaml item 1 (route {B}): not applied — destination unavailable"
    case = f"case-retry.yaml: dropped — missing predecessor {parked}"
    gone = "case-done.yaml: dropped — missing predecessor case-abcdef01"
    _review(home, "dddd1111", SWEEP_1, move, waiting, case, gone, "case-test.yaml: dropped — obsolete")
    _review(home, "eeee2222", SWEEP_2)
    prior = _refusals(home, tmp_path / "second")
    assert prior["run"] == "eeee2222" and prior["refusals"] == []
    assert prior["earlier"] == [{"run": "dddd1111", "date": SWEEP_1[:10], "refusals": [move, waiting, case]}]
    path = ledger_ops.find_record_path(home, A)
    record = ledger_ops.read_record_or_refuse(path)
    record.set_routing({**record.routing, "routed_at": SWEEP_3})
    record.write(path)
    commit_all(home, "moved since the refusal")
    assert _refusals(home, tmp_path / "third")["earlier"][0]["refusals"] == [waiting, case]


def test_unreadable_newest_review_does_not_pass_off_an_older_one_as_latest(tmp_path):
    home = make_home(tmp_path)
    drop = "skill-candidates.yaml: candidate earlier dropped — missing name"
    _review(home, "dddd1111", SWEEP_1, drop)
    path = _review(home, "eeee2222", SWEEP_2)
    path.write_text("{", encoding="utf-8")
    commit_all(home, "damaged record")
    prior = _refusals(home, tmp_path / "second")
    assert prior["state"] == "unavailable" and prior.get("run") is None
    assert prior["unreadable_runs"] == ["eeee2222"]
    assert prior["earlier"][0]["run"] == "dddd1111" and drop in prior["earlier"][0]["refusals"]
    past = _search_history(home, tmp_path / "search")
    assert past["unreadable_runs"] == ["eeee2222"]
    assert drop in str(past["refused_candidates"])


def test_review_gets_both_skill_drops(tmp_path):
    home = make_home(tmp_path)
    candidate = "skill-candidates.yaml: candidate build dropped — unknown skill tools in skills-index.yaml"
    disposition = "skill-dispositions.yaml: disposition build dropped — unknown decision"
    held = "skill-candidates.yaml: candidate extra kept for phase B"
    _review(home, "eeee2222", SWEEP_2, candidate, disposition, held, "case-x.yaml: dropped — bad pair")
    latest = _refusals(home, tmp_path / "second")
    assert candidate in latest["refusals"] and disposition in latest["refusals"]
    assert held not in str(latest)


def test_search_gets_both_skill_candidate_drops_but_no_other_decisions(tmp_path):
    home = make_home(tmp_path)
    candidate = "skill-candidates.yaml: candidate build dropped — unknown skill tools in skills-index.yaml"
    disposition = "skill-dispositions.yaml: disposition build dropped — unknown decision"
    held = "skill-candidates.yaml: candidate extra kept for phase B"
    _review(home, "dddd1111", SWEEP_1, candidate + " steward proposal case-abcdef01")
    _review(home, "eeee2222", SWEEP_2, candidate, disposition, held, "case-x.yaml: dropped — bad pair")
    workspace = tmp_path / "search"
    inputs = discovery.stage_inputs(home, workspace, run._write_stage, answers=[])
    history = YAML(typ="safe").load(workspace / "history.yaml")
    refused = history["refused_candidates"]
    assert {row["run"] for row in refused} == {"dddd1111", "eeee2222"}
    assert all(candidate in str(row) for row in refused)
    for other in (held, disposition, "bad pair", "case-abcdef01", "steward", "proposal"):
        assert other not in str(refused)
    assert "refused_candidates" in discovery.phase_s_prompt(workspace, inputs)


def test_only_the_second_look_is_told_to_read_previous_refusals(tmp_path):
    prompt = run._phase_b_prompt(tmp_path, (), ())
    assert "previous-refusals.yaml" in prompt and "Do not repeat a refused move unchanged" in prompt
    assert "previous-refusals.yaml" not in run._phase_a_prompt(tmp_path, 0, 0)


def test_previous_refusals_come_from_committed_reviews_only(tmp_path):
    home = make_home(tmp_path)
    runs = home / "cases" / "runs"
    runs.mkdir(parents=True, exist_ok=True)

    def save(rid, stamp, **fields):
        path = runs / f"{rid}.json"
        path.write_text(json.dumps({"version": 1, "run_id": rid, "started": stamp, "actor": "overseer",
                                    "status": "complete", **fields}), encoding="utf-8")
        commit_all(home, "save review")
        return path

    save("eeee3333", SWEEP_1, runner_notes=["case-old.yaml: dropped with sheet-old.yaml — obsolete"])
    line = f"sheet-change.yaml item 2 (route {B}): not applied — its preview said it would be refused: no file"
    pair = f"case-move.yaml: dropped with sheet-move.yaml — item 1 (route {A}) would be refused: no trigger"
    current = save("aaaa1111", SWEEP_2, runner_notes=[pair, line, "question dropped"],
                   registrations=[{"result": "refused", "path": "/project", "reason": "missing checkout"}],
                   maintenance=[{"id": "op-1", "state": "refused", "result": {"error": "unknown entry"},
                                 "payload": {"action": "lapse", "id": "um-abc1"}}],
                   journal="private journal", report="unverified model prose",
                   cases={"case-1234abcd": {
                       "sheet_name": "sheet-label.yaml",
                       "items": [{"n": 1, "verb": "replace", "id": A}, {"n": 2, "verb": "note", "id": B}],
                       "dispositions": [{"n": 1, "state": "refused", "detail": "destination unavailable"},
                                        {"n": 2, "state": "applied", "detail": "accepted label"}]}})
    save("bbbb2222", SWEEP_3, actor="steward", runner_notes=["case-other.yaml: dropped — other review"])
    committed = current.read_text(encoding="utf-8")
    current.write_text("{}", encoding="utf-8")
    stage = tmp_path / "second"
    run._full_inputs(home, stage, (), [], answers_since=None)
    prior = YAML(typ="safe").load(stage / "previous-refusals.yaml")
    assert prior["run"] == "aaaa1111"
    assert pair in prior["refusals"] and line in prior["refusals"]
    assert any("/project" in item and "missing checkout" in item for item in prior["refusals"])
    assert any("lapse" in item and "um-abc1" in item and "unknown entry" in item for item in prior["refusals"])
    assert any(f"replace {A}" in item and "destination unavailable" in item for item in prior["refusals"])
    for unrelated in ("obsolete", "other review", "question dropped", "accepted label", "private journal", "model prose"):
        assert unrelated not in str(prior)
    current.write_text(committed, encoding="utf-8")
    save("cccc3333", SWEEP_3, cases={}, runner_notes=[])
    run._full_inputs(home, stage, (), [], answers_since=None)
    latest = YAML(typ="safe").load(stage / "previous-refusals.yaml")
    assert latest["run"] == "cccc3333" and latest["refusals"] == []
