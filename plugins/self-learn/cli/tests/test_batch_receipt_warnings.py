"""Structured receipt warnings from the real reconsideration batch dispatcher."""

import json

import pytest

from self_learn import batch, cases, compiled, hosts, verbs
from self_learn.ledger_ops import create_record, find_record_path
from self_learn.records import Record
from support import commit_all, make_behavior, make_env

RID = "lrn-5e1f0001"


def _record_case(home, folder, outcome, supersedes=None):
    data = {
        "kind": "reconsider" if supersedes else "resolution",
        "trigger": "nightly",
        "outcome": outcome,
        "records": [RID],
        "scope": "project",
        "question": "where should this lesson live?",
        "evidence": [{"ref": "transcript:fake#L1", "quote": "status: pending"}],
        "decision": {"verb": outcome, "because": "the evidence settles it", "confidence": "settled"},
        "dependencies": {"statements": [], "user_model": [], "conditions": [], "capabilities": []},
    }
    if supersedes:
        data["supersedes"] = supersedes
    path = folder / ("second-case.yaml" if supersedes else "first-case.yaml")
    path.write_text(json.dumps(data), encoding="utf-8")
    return cases.record(home, path, actor="steward")


@pytest.mark.parametrize("fault", ["new-target", "retirement", "reject"])
def test_reconsider_reports_a_persistent_compile_receipt_failure(
    tmp_path, monkeypatch, capsys, fault,
):
    env = make_env(tmp_path)
    home, host = env.ledger, env.host
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    (host / "README.md").write_text("project files\n", encoding="utf-8")
    commit_all(host, "seed project docs")
    create_record(home, make_behavior(scope="project", record_id=RID), project_path=host)
    commit_all(home, "seed lesson")
    prior = _record_case(home, tmp_path, "route")
    verbs.route(home, RID, dest="reference" if fault == "new-target" else "claude-md",
                by="steward", no_push=True)
    shelf = host / "references" / "LEARNINGS.md"
    if fault == "new-target":
        assert RID in shelf.read_text(encoding="utf-8")
    rule = host / ".claude" / "rules" / "receipt-test.md"
    target = rule if fault == "new-target" else host / "CLAUDE.md"
    rc = _record_case(home, tmp_path, "reject" if fault == "reject" else "route", prior)
    fields = {"id": RID, "verb": "reject"} if fault == "reject" else {
        "id": RID, "verb": "route", "dest": "claude-md:rules:receipt-test", "rules_paths": ["README.md"],
    }
    path = tmp_path / "move.yaml"
    path.write_text(json.dumps({"version": 1, "case": rc, "items": [fields]}), encoding="utf-8")
    sheet = batch.load_sheet(path, home=home)
    real_predict = verbs._expected_managed_region
    real_resync = verbs._resync_region_entry
    attempts = []

    def predict(home, spec, **kwargs):
        if spec.target == target:
            attempts.append("prediction")
            raise hosts.HostsError("registry unavailable during prediction")
        return real_predict(home, spec, **kwargs)

    def resync(home, **kwargs):
        if kwargs["target"] == target and kwargs.get("strict"):
            attempts.append("resync")
            raise OSError("receipt storage unavailable")
        return real_resync(home, **kwargs)

    monkeypatch.setattr(verbs, "_expected_managed_region", predict)
    monkeypatch.setattr(verbs, "_resync_region_entry", resync)
    (item,) = batch.run(home, sheet, no_push=True, actor="steward").items

    assert item.state == "applied", item.detail
    if fault == "reject":
        assert Record.from_path(find_record_path(home, RID)).status == "rejected"
    else:
        assert "rerouted (reconsider)" in (item.detail or "")
        assert compiled.region_bytes(rule.read_text(encoding="utf-8"), "managed")
    if fault == "new-target":
        assert not shelf.exists()
    warning = next((msg for msg in item.warnings if "compile receipt" in msg), "")
    assert str(target) in warning and "self-learn recompile --adopt" in warning
    assert "receipt storage unavailable" in warning
    assert attempts == ["prediction", "resync"]
    assert warning in capsys.readouterr().err
