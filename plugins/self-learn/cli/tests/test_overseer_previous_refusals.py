"""The next review sees only the runner's refused decisions."""
import json

from ruamel.yaml import YAML

from self_learn.overseer import run
from support import commit_all, make_home
from test_overseer_phase_b_facts import A, B, SWEEP_1, SWEEP_2, SWEEP_3


def test_only_the_second_look_is_told_to_read_previous_refusals(tmp_path):
    prompt = run._phase_b_prompt(tmp_path, (), ())
    assert "previous-refusals.yaml" in prompt and "Do not repeat a refused move unchanged" in prompt
    assert "previous-refusals.yaml" not in run._phase_a_prompt(tmp_path, 0, 0)


def test_previous_refusals_come_from_last_committed_review_only(tmp_path):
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
    save("cccc3333", SWEEP_3, cases={}, runner_notes=[])
    run._full_inputs(home, stage, (), [], answers_since=None)
    latest = YAML(typ="safe").load(stage / "previous-refusals.yaml")
    assert latest["run"] == "cccc3333" and latest["refusals"] == []
