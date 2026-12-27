"""What reaches the second look, after the packet has been written."""

from ruamel.yaml import YAML

from self_learn import conditions, premise_sweep
from self_learn.overseer import run
from support import make_behavior, make_env, make_home
from test_overseer_phase_b_facts import A, B, SWEEP_1, SWEEP_2, SWEEP_3, _seed, _store


def _packet(home, stage):
    run._full_inputs(home, stage, (), [], answers_since=None)
    return YAML(typ="safe").load(stage / "health.yaml")


def _rows(packet):
    return {row["kind"]: row for row in packet["catalogue_health"]}


def test_confirmed_failures_explain_the_observation_place_and_first_matching_sweep(tmp_path):
    env = make_env(tmp_path)
    _seed(env, A)
    _seed(env, B)
    secret = "ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789"
    detail = "Handwritten text in NOTES.md first seen in April resembles the lesson."
    first = premise_sweep._Fact(A, "@canon", "failing", "old", "old match", "obsolete reason")
    now = premise_sweep._Fact(A, "@canon", "failing", "new", "fresh match", detail)
    missing = premise_sweep._Fact(B, "@intact", "failing", "missing", "missing block",
                                  "managed block gone", "/example/SKILL.md")
    hidden = premise_sweep._Fact(B, "@reach", "failing", "missing", "missing", secret)
    _store(premise_sweep.default_cache_dir(env.ledger), [
        premise_sweep._fact_row(first, SWEEP_1),
        *(premise_sweep._fact_row(fact, sweep) for sweep in (SWEEP_2, SWEEP_3) for fact in (now, missing, hidden)),
    ])
    packet = _packet(env.ledger, tmp_path / "second")
    failures = _rows(packet)["premise-check"]["failing_placements"]
    assert detail in str(failures)
    by_id = {f["placement"]: f for f in failures}
    canon = by_id[f"{A}@canon"]
    assert canon["since"] == "at least since " + SWEEP_2 and "obsolete" not in str(canon)
    assert "skill:s" in canon["where"] and "SKILL.md" in canon["where"]
    intact = by_id[f"{B}@intact"]
    assert "/example/SKILL.md" in intact["where"] and "managed block gone" in intact["reason"]
    assert "withheld" in by_id[f"{B}@reach"]["reason"] and secret not in str(packet)


def _project_failure(tmp_path, routed_at):
    home = make_home(tmp_path)
    resolved = home / "projects" / "demo-compiler" / "resolved"
    resolved.mkdir(parents=True)
    record = make_behavior(scope="project", record_id=A)
    record.set_routing({"routed_at": routed_at, "destination": "claude-md", "by": "human"})
    record.set_status("routed")
    record.write(resolved / f"{A}.md")
    fact = premise_sweep._Fact(A, "@reach", "failing", "missing", "missing")
    _store(premise_sweep.default_cache_dir(home), [
        premise_sweep._fact_row(fact, stamp) for stamp in (SWEEP_1, SWEEP_2)
    ])
    row = _rows(_packet(home, tmp_path / "second"))["premise-check"]
    assert row["state"] == "ok" and row["placed_lessons"] == 1
    return row["failing_placements"]


def test_where_names_the_project(tmp_path):
    failure, = _project_failure(tmp_path, SWEEP_1)
    assert "demo-compiler" in failure["where"] and "CLAUDE.md" in failure["where"]


def test_readings_before_another_route_do_not_describe_the_new_file(tmp_path):
    assert _project_failure(tmp_path, SWEEP_3) == []


def _large_packet(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    rows = [
        {"record_id": f"lrn-{i:08x}", "state": "reachable", "destination": "claude-md",
         "scope": "project", "bucket": f"projects/demo-{i:08x}", "variant": "rules",
         "target": f"/work/demo-{i:08x}/.claude/rules/compilation.md", "reason": "loaded",
         "detail": "The file contains the managed entry.", "observed_sessions": 2, "delivery_gap": False}
        for i in range(360)
    ]
    rows[0].update(state="unreachable", reason="missing")
    rows[1].update(state="unmeasurable", reason="not-readable")
    rows[2].update(delivery_gap=True, observed_sessions=0)
    gathered = {
        "surface_reach": {"checked": None, "reachable": None, "unreachable": None,
                          "unmeasurable": None, "by_destination": {"claude-md:rules": {}}, "rows": rows},
        "routed_live": [{"id": r["record_id"], "target": r["target"], "bucket": r["bucket"],
                         "routed_at": "2026-10-20", "destination": "claude-md"} for r in rows],
        "open_followups": [{"id": A, "what": "Check after the next compiler release"}],
        "context_budget": {"files": [{"file": r["target"], "words": 120, "lesson": r["record_id"]}
                                     for r in rows]},
        "recurrence_suspects": [{"id": r["record_id"], "basis": "failed after changing libraries",
                                 "example": "Rebuild the object files. " * 5} for r in rows[:80]],
    }
    monkeypatch.setattr(run.health.report, "gather", lambda home: gathered)
    packet = _packet(home, tmp_path / "second")
    # A consumer of the ordinary feed still gets the complete lists.
    full = {item.key: item.value for item in conditions.feed(home)}
    assert len(full["report.surface_reach"]["rows"]) == len(full["report.routed_live"]) == len(rows)
    return packet, rows


def test_only_reach_exceptions_and_open_followups_in_catalogue_health(tmp_path, monkeypatch):
    packet, rows = _large_packet(tmp_path, monkeypatch)
    health = _rows(packet)
    reach = health["surface-reach"]["value"]
    assert reach["rows"] == rows[:3]
    assert reach["checked"] is None and "claude-md:rules" in reach["by_destination"]
    assert health["open-followups"]["value"][0]["id"] == A
    keys = {item["key"] for item in packet["facts"]}
    assert "report.context_budget" in keys
    assert not keys & {"report.routed_live", "report.surface_reach", "report.open_followups"}


def test_large_health_file_fits_one_read(tmp_path, monkeypatch):
    packet, rows = _large_packet(tmp_path, monkeypatch)
    path = tmp_path / "second" / "health.yaml"
    assert len(_rows(packet)["recurrence-suspects"]["value"]) == 80
    assert rows[-1]["target"] in path.read_text(encoding="utf-8")
    assert path.stat().st_size < 256 * 1024
    assert len(path.read_bytes().splitlines()) <= 2000


def test_review_instructions_name_the_actual_health_inputs(tmp_path):
    prompt = run._phase_b_prompt(tmp_path, (), ())
    assert "open-followups" in prompt and "surface-reach" in prompt and "delivery_gap" in prompt
