"""Screen projections through the same v1 dispatch used by the service and the CLI."""
from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from self_learn import attention, attention_packet, cases, cli, health_page, inbox_page, premise_sweep
from self_learn import lesson_titles, reads, reads_wire, report_answers, serve
from self_learn.primitives import fsops
from support import make_behavior, make_env
from test_humane_inbox import _run_world


@pytest.fixture
def home(tmp_path, monkeypatch):
    ledger = make_env(tmp_path).ledger
    monkeypatch.setenv("SELF_LEARN_HOME", str(ledger))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    return ledger


def answer(home, read, **args):
    reply = reads.answer_without_upkeep(home, dict(v=1, home=str(home), read=read, args=args))
    assert reply["ok"], reply
    return reply["data"]


def refused(home, read, **args):
    reply = reads.answer_without_upkeep(home, dict(v=1, home=str(home), read=read, args=args))
    assert reply["kind"] == reads_wire.KIND_BAD_REQUEST, reply
    return reply["error"]


def seed(home, index, scope="user", status="routed", replaced=None):
    folder = home / ("user" if scope == "user" else "skills/s" if scope == "skill:s" else "projects/s")
    directory = folder / ("pending" if status in ("pending", "deferred") else "resolved")
    directory.mkdir(exist_ok=True, parents=True)
    rid = f"lrn-{index:08x}"
    record = make_behavior(scope=scope, record_id=rid, created_at="2026-10-01T03:00:00Z",
                           trigger=f"Before opening sample {index}.")
    record.set_status(status)
    if status == "routed":
        record.set_routing({"destination": "claude-md", "by": "human", "routed_at": "2026-10-02T03:00:00Z"})
    if replaced:
        record.set_superseded_by(replaced)
    if status == "deferred":
        record.set_deferred_until("2030-01-01T00:00:00Z")
    record.write(directory / f"{rid}.md")
    return rid


def test_library_pages_one_walk_per_request_and_scoped_counts(home, monkeypatch):
    ids = {seed(home, i) for i in range(81)}
    project = seed(home, 90, "project")
    skill = seed(home, 91, "skill:s")
    seed(home, 92, status="pending")
    seed(home, 93, status="superseded", replaced="canon")
    seed(home, 94, status="superseded", replaced=skill)
    seed(home, 95, status="rejected")
    seed(home, 96, status="deferred")
    (home / "user/pending/lrn-fffffffe.md").write_bytes(b"\xff")
    from self_learn import library_page
    n = 0
    old = library_page.discover_buckets
    def counted(where):
        nonlocal n
        n += 1
        return old(where)
    monkeypatch.setattr(library_page, "discover_buckets", counted)
    monkeypatch.setattr(library_page, "read_events", lambda _: [
        {"record": skill, "kind": "recurrence-suspect", "nonce": nonce, "ts": "2026-10-03"}
        for nonce in ("one", "two")])
    first = answer(home, "library")
    from support import commit_all
    from self_learn import ledger_ops
    commit_all(home, "seed library")
    ledger_ops.update_lesson_title(home, first["rows"][0]["id"], 0, "Keep the signed copy")
    second = answer(home, "library", cursor=first["next_cursor"])
    assert second["restarted"] is False
    assert n == 2
    assert [len(first["rows"]), len(second["rows"])] == [50, 31]
    assert {r["id"] for r in first["rows"] + second["rows"]} == ids
    assert first["totals"] == dict(active=83, pending=1, postponed=1, replaced=1, retired=1,
                                   rejected=1, seen=1, unreadable=1)
    assert first["rows"][0]["original_excerpt"].startswith("Before opening sample")
    for scope, rid in (("skill", skill), ("project", project)):
        assert [r["id"] for r in answer(home, "library", scope=scope, name="s")["rows"]] == [rid]
    assert answer(home, "library", view="seen")["rows"][0]["id"] == skill
    assert answer(home, "library", view="retired")["rows"][0]["category"] == "retired"
    assert answer(home, "library", kind="other")["matching"] == 0
    overview = answer(home, "library", overview=True)
    assert overview["places"][0]["scope"] == "user" and len(overview["places"]) == 4
    assert overview["rows"] == []
    seed(home, 100)
    reset = answer(home, "library", cursor=first["next_cursor"])
    assert reset["restarted"] and reset["rows"][0]["id"] == "lrn-00000064"


def test_library_all_returns_every_lesson_in_one_answer(home, monkeypatch):
    active = [seed(home, i) for i in range(60)]
    project = seed(home, 90, "project")
    pending = seed(home, 91, status="pending")
    retired = seed(home, 92, status="superseded", replaced="canon")
    from self_learn import library_page
    monkeypatch.setattr(library_page, "read_events", lambda _: [
        {"record": active[0], "kind": "recurrence-suspect", "nonce": nonce, "ts": ts}
        for nonce, ts in (("one", "2026-10-05"), ("two", "2026-10-03"))])
    whole = answer(home, "library", all=True)
    rows = {r["id"]: r for r in whole["rows"]}
    assert set(rows) == {*active, project, pending, retired} and whole["matching"] == 63
    assert whole["next_cursor"] is None
    row = rows[active[0]]
    assert (row["category"], row["placement_class"], row["type"], row["source"]) == (
        "active", "always", "behavior", "teach")
    assert row["routed_at"] == row["first_routed_at"] == "2026-10-02T03:00:00Z"
    assert (row["seen_open"], row["first_seen"], row["last_seen"]) == (2, "2026-10-03", "2026-10-05")
    assert rows[retired]["superseded_by"] == "canon" and rows[pending]["placement_class"] is None
    assert "original_excerpt" not in row and row["display_title"] == "Before opening sample 0."
    # One place, all states; then one state of it.
    assert len(answer(home, "library", all=True, scope="user", name="user")["rows"]) == 62
    assert [r["id"] for r in answer(home, "library", all=True, scope="user", name="user", view="pending")["rows"]] == [pending]
    assert [r["id"] for r in answer(home, "library", all=True, scope="project", name="s", view="place")["rows"]] == [project]
    for extra in ({"limit": 5}, {"overview": True}, {"cursor": "a" * 24 + ":50"}):
        assert "all takes no cursor, limit or overview" in refused(home, "library", all=True, **extra)
    assert "unknown library view" in refused(home, "library", all=True, view="nowhere")
    # The kinds are counted over every readable lesson, on a paged call too.
    paged = answer(home, "library")
    assert paged["kind_totals"] == whole["kind_totals"] == {"anti-pattern": 63}
    assert {(p["scope"], p["name"]): p["kinds"] for p in paged["places"]}["project", "s"] == {"anti-pattern": 1}


def test_library_all_dates_a_moved_lesson_by_its_first_placement(home):
    from self_learn.records import Record
    path = home / "user/resolved" / (seed(home, 1) + ".md")
    record = Record.from_path(path)
    record._fm["history"] = [{"event": "routing", "at": "2026-10-02T03:00:00Z", "by": "steward",
                              "routing": {"destination": "hook", "routed_at": "2026-09-01T03:00:00Z"}}]
    record.write(path)
    row = answer(home, "library", all=True)["rows"][0]
    assert (row["first_routed_at"], row["routed_at"]) == ("2026-09-01T03:00:00Z", "2026-10-02T03:00:00Z")


def test_host_add_info_checks_only_the_registered_bucket_target(home, tmp_path):
    target = tmp_path / "host-repo"
    bucket = home / "projects" / "s"
    bucket.mkdir()
    meta = bucket / "meta.yaml"
    meta.write_text(f"path: {target}\n", encoding="utf-8", newline="\n")
    assert answer(home, "host-add-info", scope="project", name="s") == {
        "default_mode": "git", "error": None, "needs_init": False, "path": str(target), "registered": True}
    plain = tmp_path / "plain"
    plain.mkdir()
    meta.write_text(f"path: {plain}\n", encoding="utf-8", newline="\n")
    assert answer(home, "host-add-info", scope="project", name="s")["needs_init"]
    plain.rmdir()
    assert answer(home, "host-add-info", scope="project", name="s")["error"]
    assert answer(home, "host-add-info", scope="skill", name="s")["path"] is None


def test_history_seeks_beyond_packet_and_verifies_the_case(tmp_path, monkeypatch):
    home, ids = _run_world(tmp_path, monkeypatch, ("route", "reject", "defer"),
                           phases={1: {"phase": "refused"}})
    run = "run-cccccccccccc"
    path = home / "cases/runs" / f"{run}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    donor = cases._case_path_for_id(home, ids[0])
    for i in range(70):
        cid = f"case-{i:08x}"
        data["cases"][cid] = {"phase": "complete"}
        if i:
            # Same frozen decision, different fixture case identity.
            donor.with_name(cid + ".md").write_text(donor.read_text(encoding="utf-8").replace(ids[0], cid, 1), encoding="utf-8", newline="\n")
    path.write_text(json.dumps(data), encoding="utf-8", newline="\n")
    monkeypatch.setattr(attention_packet, "MAX_RUN_BYTES", 1200)
    item = {"kind": "decided.steward-run", "_manifest_path": str(path)}
    assert attention_packet._run_decisions(home, item, attention_packet._Limits())["omitted"] > 0
    first = answer(home, "nightly-run", run_id=run)
    assert first["total"] == 73 and len(first["rows"]) == first["next"] == 8
    assert first["outcomes"]["unknown"] == 1 and first["outcomes"]["refused"] == 1
    last = answer(home, "nightly-run", run_id=run, cursor=72)
    target = last["rows"][0]["case_id"]
    assert answer(home, "nightly-run", run_id=run, case_id=target) == last
    real_target = "case-00000042"
    sought = answer(home, "nightly-run", run_id=run, case_id=real_target)
    assert sought["offset"] >= 8
    assert real_target in {r["case_id"] for r in sought["rows"]}
    assert answer(home, "case-reason", case_id=real_target)["because"].startswith("Reason 0")
    assert answer(home, "case-reason", case_id=ids[0])["because"].startswith("Reason 0")
    case_path = cases._case_path_for_id(home, ids[0])
    case_path.write_text(case_path.read_text(encoding="utf-8").replace("Reason 0", "Changed reason"), encoding="utf-8", newline="\n")
    denied = answer(home, "case-reason", case_id=ids[0])
    assert "freeze" in denied["error"] and "because" not in denied
    changed = answer(home, "nightly-run", run_id=run)
    assert changed["outcomes"]["unknown"] == 2
    week = answer(home, "nightly-week", end=first["day"])
    assert len(week["rows"]) == 7 and week["rows"][-1]["total"] == 73
    assert week["rows"][0]["total"] is None
    assert answer(home, "nightly-week", end=str(date.fromisoformat(first["day"]) - timedelta(days=7)))["rows"][-1]["runs"] == 0


def test_a_whole_nights_decisions_come_in_one_read_with_full_reasons(tmp_path, monkeypatch):
    home, ids = _run_world(tmp_path, monkeypatch, ("route",) * 6 + ("reject",) * 5,
                           lessons=tuple(f"lrn-0000bb{i:02}" for i in range(11)),
                           because="The shelf record matches the placement this lesson names, word for word.\n"
                                   "The signed receipt confirms it.")
    first = answer(home, "nightly-run", run_id="run-cccccccccccc")
    assert len(first["rows"]) == 8 and first["next"] == 8
    assert "because" not in first["rows"][0]  # a second read of every case, so only when asked for
    assert "between 1 and 200" in refused(home, "nightly-run", run_id="run-cccccccccccc", limit=201)
    whole = answer(home, "nightly-run", run_id="run-cccccccccccc", limit=200, reasons=True)
    assert {r["case_id"] for r in whole["rows"]} == set(ids) and whole["next"] is None
    row = whole["rows"][0]
    # the excerpt is the opening sentence, long enough to stand alone; the whole reason is asked for
    assert row["reason_excerpt"] == "The shelf record matches the placement this lesson names, word for word."
    reason = answer(home, "case-reason", case_id=row["case_id"])
    assert "signed receipt confirms it" in row["because"]
    assert all(row[key] == reason[key] for key in ("because", "question", "confidence"))
    found = answer(home, "decisions", outcomes=True)
    assert found["by_outcome"] == {"use": 6, "no": 5} and found["by_kind"] == {"decided.steward-run": 1}
    from self_learn import series
    monkeypatch.setattr(series, "_cases", lambda *a: pytest.fail("an ordinary page read every case file"))
    assert answer(home, "decisions")["by_kind"] == found["by_kind"]


def test_decisions_counts_deduplicate_digest_and_keep_effects(home, monkeypatch):
    day = str(date.today())
    run = "aabbccdd"
    runs = home / "cases/runs"
    runs.mkdir(parents=True)
    (runs / f"{run}.json").write_text(json.dumps({"actor": "overseer", "run_id": run, "status": "complete",
        "date": day, "progress_at": day + "T12:00:00+00:00",
        "attention_effects": [{"lesson": "lrn-aabbcccc", "always_loaded": True}]}), encoding="utf-8", newline="\n")
    folder = home / "overseer"
    folder.mkdir()
    (folder / f"{day}-report.md").write_text(f"# Overseer report — {day}   run {run}   actor overseer   model testing\n", encoding="utf-8", newline="\n")
    def denied(*args, **kwargs):
        pytest.fail("a directory read tried to write or gather an evidence packet")
    monkeypatch.setattr(fsops, "atomic_write", denied)
    monkeypatch.setattr(cases, "rebuild_index", denied)
    monkeypatch.setattr(attention_packet, "build", denied)
    result = answer(home, "decisions")
    assert result["days"] == [{"date": day, "total": 2}]
    assert {r["kind"] for r in result["rows"]} == {"decided.overseer-run", "decided.always-loaded"}
    filtered = answer(home, "decisions", kind="decided.overseer-run")
    assert filtered["days"] == result["days"] and filtered["rows"][0]["report_date"] == day
    assert filtered["matching"] == 1


def test_refusal_moved_to_decided_appears_in_history(home, monkeypatch):
    kind = "host.commit-refused"
    item = attention._new_item(kind, "/example", title="Project refused the commit", since=attention._iso(attention._now()))
    monkeypatch.setattr(attention, "_src_host_refusals", lambda *_: [item])
    monkeypatch.setattr(attention, "_class_overrides", lambda _: {kind: "decided"})
    assert [row["item_id"] for row in answer(home, "decisions", kind=kind)["rows"]] == [item["id"]]


def test_weekly_archive_and_detail_sources(home, monkeypatch):
    folder = home / "overseer"
    folder.mkdir()
    run = "1234abcd"
    day = "2026-10-04"
    text = f"# Overseer report — {day}   run {run}   actor overseer   model testing\n\n## In short\nA counted result.\n\n## Questions for you\n- q-sample: Keep the sample?\n"
    (folder / f"{day}-report.md").write_text(text, encoding="utf-8", newline="\n")
    (folder / "latest-report.md").write_text(text, encoding="utf-8", newline="\n")
    (folder / "2026-09-27-report.md").write_text("# Older format\n", encoding="utf-8", newline="\n")
    runs = home / "cases/runs"
    runs.mkdir(parents=True)
    (runs / f"{run}.json").write_text(json.dumps({"date": day, "actor": "overseer", "population_count": 15,
                                                 "findings": [], "status": "complete"}), encoding="utf-8", newline="\n")
    with monkeypatch.context() as m:
        m.setattr(inbox_page, "weekly_report", lambda *a: pytest.fail("archive fetched a full report"))
        head = answer(home, "weekly-archive", limit=1)
        assert head["rows"][0]["closed"] == 1 and head["next"] == day
        older = answer(home, "weekly-archive", before=head["next"])
        assert older["rows"][0]["open"] is None and older["next"] is None
    doc = answer(home, "weekly-report", detail=True)
    assert doc["text"] == text and doc["published_facts"]["population"] == 15
    assert doc["questions"][0]["subject_id"] == "q-sample"
    assert doc["summary"]["source_hash"] == hashlib.sha256(text.encode()).hexdigest()
    assert answer(home, "summary-state", kind="overseer-report", ref=day) == doc["summary"]
    assert answer(home, "summary-state", kind="inbox-item", ref="att-000000000000")["availability"] == "unavailable"
    projected = {"questions": [{"subject_id": "q-sample", "receipt": {"revision": 2}}], "impacts": []}
    monkeypatch.setattr(report_answers, "project_questions",
                        lambda where, day_arg, rows, items: projected["questions"]
                        if where == home and day_arg == day and rows[0]["subject_id"] == "q-sample" else [])
    assert answer(home, "weekly-report", detail=True)["questions"] == projected["questions"]


def test_jobs_and_checks_are_observations(home, monkeypatch):
    cache = attention.cache_dir(home)
    rec = serve.run_one_job(cache, serve.Job("example", "local", lambda: SimpleNamespace(status="partial")))
    monkeypatch.setattr(premise_sweep, "run", lambda *a: pytest.fail("the read started a sweep"))
    monkeypatch.setattr(serve, "run_one_job", lambda *a: pytest.fail("the read started a job"))
    stamp = "2026-10-02T10:30:00Z"
    premise_sweep._store_state(cache, dict(last_finished_at=stamp, probes=2, placement=1))
    rows = [{"sweep": stamp, "record": "lrn-aa000001", "premise": f"p-{i}", "state": state,
             "failing": failing, "shown": "synthetic observation"} for i, (state, failing) in
            enumerate([("ok", True), ("ok", False), ("unavailable", None)])]
    premise_sweep._store_history(cache, {(r["record"], r["premise"]): [r] for r in rows})
    got = answer(home, "health-detail")
    job = got["jobs"][0]
    assert job["result"] == "partial" and job["state"] == "finished"
    assert job["started_at"] == health_page._stamp(rec.started_at)
    assert job["finished_at"] == health_page._stamp(rec.finished_at)
    assert job["expected_at"] is None and got["budgets"][0]["unit"] == "words"
    checks = got["checks"]
    assert [checks[k] for k in ("pass", "fail", "unavailable")] == [1, 1, 1]
    assert {"kind": "checks", "count": 1, "target": "#checks"} in got["warnings"]
    premise_sweep.observations_path(cache).unlink()
    assert answer(home, "health-detail")["checks"]["pass"] is None


def test_each_check_says_what_it_expected_and_of_which_lesson(home):
    from self_learn.records import Record
    cache = attention.cache_dir(home)
    path = home / "user/resolved" / (seed(home, 1) + ".md")
    record = Record.from_path(path)
    record.set_premises([{"id": "p1", "claim": "the sample unit stays installed", "source": "case-0000000a",
                          "probe": {"kind": "package", "name": "sample"}, "holds_if": "changed",
                          "on_change": "re-decide", "decided_at": "2026-10-02"}])
    record.write(path)
    sig = premise_sweep._premise_sig(record.premises[0])
    old, stamp = "2026-10-01T10:30:00Z", "2026-10-02T10:30:00Z"
    premise_sweep._store_state(cache, dict(last_finished_at=stamp, probes=2, placement=1))
    def row(premise, **extra):
        return {"sweep": stamp, "record": record.id, "premise": premise, "kind": "probe", "state": "ok",
                "claim": "holds", "shown": "1.2", "observed_at": stamp, "psha": sig, **extra}
    history = {"p1": [row("p1", sweep=old, observed_at=old, claim="contradicted", shown="1.1"), row("p1")],
               "p2": [row("p2", psha="a probe the lesson no longer has")],
               "@reach": [row("@reach", kind="placement", psha="", failing=True, shown="600 words, rank 9",
                              detail="met 2 times in 1 session")]}
    premise_sweep._store_history(cache, {(record.id, k): v for k, v in history.items()})
    plain = {c["label"]: c for c in answer(home, "health-detail")["checks"]["rows"]}
    assert plain["p1"] == {"lesson_id": record.id, "label": "p1", "expected": "the sample unit stays installed",
                           "observed": "1.2", "state": "pass"}
    checks = {c["label"]: c for c in answer(home, "health-detail", details=True)["checks"]["rows"]}
    assert all({**checks[label], **row} == checks[label] for label, row in plain.items())
    one = checks["p1"]
    assert one["expected"] == "the sample unit stays installed" and one["observed"] == "1.2"
    assert (one["lesson_title"], one["scope"], one["bucket"], one["kind"]) == (
        "Before opening sample 1.", "user", "user", "probe")
    assert one["place"] and one["observed_at"] == stamp
    assert one["recent"] == [{"at": stamp, "state": "pass", "observed": "1.2"},
                             {"at": old, "state": "fail", "observed": "1.1"}]
    assert checks["@reach"]["expected"] == "a session loads the file this lesson was placed in"
    assert (checks["@reach"]["state"], checks["@reach"]["observed"], checks["@reach"]["reason"]) == (
        "fail", "600 words, rank 9", "met 2 times in 1 session")
    assert checks["p2"]["expected"] is None


@pytest.mark.parametrize("read,args", [
    ("library", {"scope": "user"}), ("library", {"limit": True}), ("library", {"cursor": "raw"}),
    ("decisions", {"from": "2026-13-10"}), ("nightly-run", {"run_id": "../sample"}),
    ("nightly-run", {"run_id": "aaaaaa", "cursor": 0, "case_id": "case-ffffffff"}),
    ("weekly-archive", {"limit": 100}), ("summary-state", {"kind": "overseer-report", "ref": "../outside"}),
    ("case-reason", {"case_id": "../../x"}), ("nightly-week", {"end": "invalid"}),
])
def test_bad_input_is_a_usage_error(home, read, args):
    got = reads.answer_without_upkeep(home, dict(v=1, home=str(home), read=read, args=args))
    assert got["kind"] == reads_wire.KIND_BAD_REQUEST


def test_read_command_and_socket_share_a_real_library(home, capsys, monkeypatch):
    seed(home, 1)
    monkeypatch.setattr(reads, "_run_flush", lambda *_: pytest.fail("fallback ran upkeep"))
    listener = reads.start(home)
    assert listener is not None
    try:
        found = reads_wire.ask(home, "library")
        assert found and found.data["matching"] == 1
    finally:
        listener.close()
    assert reads_wire.ask(home, "library") is None
    capsys.readouterr()
    assert cli.main(["read", "library", "--args", "{}"]) == 0
    assert json.loads(capsys.readouterr().out) == found.data


def test_rendering_health_never_requests_usage_filing(home, monkeypatch):
    monkeypatch.setattr(reads, "_file_usage_if_due", lambda *_: pytest.fail("page requested upkeep"))
    got = reads.answer(home, {"v": 1, "home": str(home), "read": "report", "args": {"no_upkeep": True}})
    assert got["ok"] and got["data"]["telemetry_filing"]["flush_state"] == "not-attempted"
    health = reads.answer(home, {"v": 1, "home": str(home), "read": "health-detail", "args": {}})
    assert health["ok"] and "checks" in health["data"]


def test_placement_and_rechecks_use_the_actual_lesson_id(tmp_path, monkeypatch):
    home, ids = _run_world(tmp_path, monkeypatch, ("route", "route"), trigger="Identical trigger.",
                           because="The shelf record matches.\nThe signed receipt confirms it.")
    cid, other = ids
    lesson = cases.show(home, cid, evidence_only=True).frontmatter["records"][0]
    other_lesson = cases.show(home, other, evidence_only=True).frontmatter["records"][0]
    run = "run-cccccccccccc"
    folder = home / "cases/runs"
    path = folder / f"{run}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["cases"][cid]["result"] = {"items": [{"verb": "route", "state": "applied", "id": lesson}]}
    path.write_text(json.dumps(data), encoding="utf-8", newline="\n")
    day = "2026-10-04"
    (home / "overseer").mkdir(exist_ok=True)
    (home / "overseer" / f"{day}-report.md").write_text(f"# Report\n## Findings\n{lesson}\n", encoding="utf-8", newline="\n")
    (folder / "1234abcd.json").write_text(json.dumps({"actor": "overseer", "date": day, "status": "complete",
                                                       "findings": [{"case": cid, "kind": "examined"}]}), encoding="utf-8", newline="\n")
    title = dict(display_title="A checked title", title_origin="owner", title_revision=2)
    monkeypatch.setattr(lesson_titles, "resolve_title", lambda r: title)
    read = answer(home, "record", record_id=lesson)
    assert read["record"]["display_title"] == title["display_title"]
    assert "signed receipt confirms it" in read["links"]["placement"]["reason_excerpt"]
    assert read["links"]["placement"] == dict(run_id=run, case_id=cid, reason_excerpt=answer(
        home, "case-reason", case_id=cid)["because"])
    assert read["links"]["rechecks"][0]["date"] == day
    from self_learn import decision_page
    from support import commit_all
    commit_all(home, "commit review fixtures")
    walks = []
    walk = decision_page._link_index
    def counted(where):
        walks.append(where)
        return walk(where)
    monkeypatch.setattr(decision_page, "_link_index", counted)
    assert decision_page.lesson_links(home, {lesson})[lesson]["placement"]["case_id"] == cid
    unlinked = answer(home, "record", record_id=other_lesson)["links"]
    assert walks == [home]
    assert unlinked["placement"] is None and unlinked["rechecks"] == []
    assert answer(home, "weekly-report", detail=True, date=day)["sections"][0]["refs"] == [
        {"id": lesson, "available": True, **title}]


def test_report_question_inbox_and_dated_report_use_one_receipt(home, monkeypatch):
    item = {"id": "att-aaaaaaaaaaaa", "subject": "q-example", "kind": "ask.sudo"}
    day = "2026-10-04"
    (home / "overseer").mkdir()
    (home / "overseer" / f"{day}-report.md").write_text("# Report\n## Questions for you\n- q-example: Go ahead?\n", encoding="utf-8", newline="\n")
    monkeypatch.setattr(attention, "read_with_items", lambda h: ({"items": [item]}, [item]))
    monkeypatch.setattr(attention, "_src_asks", lambda *a: [item])
    def project(h, d, rows, *, items):
        assert h == home and d == day and items == [item]
        return [{**rows[0], "receipt": {"revision": 3}, "item_id": item["id"]}]
    monkeypatch.setattr(report_answers, "project_questions", project)
    inbox = answer(home, "inbox-item", item_id=item["id"], list=True, report_question=True)
    week = answer(home, "weekly-report", date=day, detail=True)
    assert inbox["report_question"] == week["questions"][0]
    assert inbox["report_question"]["receipt"] == {"revision": 3}


def test_direct_summary_marks_a_command_only_packet(home, monkeypatch):
    monkeypatch.setattr(inbox_page, "packet", lambda *a, **k: (inbox_page.PACKET_BY_COMMAND, None, "size"))
    result = answer(home, "summary-state", kind="inbox-item", ref="att-abcdefabcdef")
    assert result["availability"] == "packet-required" and result["error"] == "size"


def test_existing_runner_observations_keep_timestamp_and_outcome_separate(home):
    journal = attention.cache_dir(home) / "steward" / "journal.jsonl"
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text(json.dumps({"ts": "2026-10-01T05:00:00Z", "status": "held-environment"}) + "\n", encoding="utf-8", newline="\n")
    job = answer(home, "health-detail")["jobs"][0]
    assert job["state"] == "held" and job["observed_at"] == "2026-10-01T05:00:00Z"
    assert job["started_at"] is None and job["finished_at"] is None


def test_health_lists_refused_decisions_written_before_the_push_row(home):
    """A steward run appends its push row after its summary, and one night
    can drive two runs; the held decisions come from each run's summary."""
    def row(minute, run, status, **extra):
        return {"ts": f"2026-10-01T05:{minute:02}:00Z", "run_id": run, "status": status, **extra}
    held = row(1, "run-aaaaaaaaaaaa", "partial", coverage={}, ledger_held=["lrn-aa000001: held"])
    rows = [held, row(2, "run-bbbbbbbbbbbb", "applied", coverage={}), row(3, "run-bbbbbbbbbbbb", "push", ok=True)]
    journal = attention.cache_dir(home) / "steward" / "journal.jsonl"
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8", newline="\n")
    job = answer(home, "health-detail")["jobs"][0]
    assert job["result"] == "push" and job["notes"] == ["lrn-aa000001: held"]
    # The run that held it finished later: nothing is held any more.
    rows += [row(4, "run-aaaaaaaaaaaa", "applied", coverage={}), row(5, "run-aaaaaaaaaaaa", "push", ok=True)]
    journal.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8", newline="\n")
    job = answer(home, "health-detail")["jobs"][0]
    assert (job["job"], job["result"], job["observed_at"]) == ("steward", "push", "2026-10-01T05:05:00Z")
    assert "notes" not in job


def test_older_route_effect_requires_one_matching_frozen_case(tmp_path, monkeypatch):
    home, ids = _run_world(tmp_path, monkeypatch, ("route", "route"))
    lesson = cases.show(home, ids[0], evidence_only=True).frontmatter["records"][0]
    path = home / "cases/runs/run-cccccccccccc.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["attention_effects"] = [{"verb": "route", "lesson": lesson, "always_loaded": True}]
    path.write_text(json.dumps(data), encoding="utf-8", newline="\n")
    assert answer(home, "record", record_id=lesson)["links"]["placement"]["case_id"] == ids[0]
    data["cases"][ids[0]]["phase"] = "refused"
    path.write_text(json.dumps(data), encoding="utf-8", newline="\n")
    assert answer(home, "record", record_id=lesson)["links"]["placement"] is None


def test_unreadable_question_index_leaves_archive_state_unknown(home):
    folder = home / "overseer"
    folder.mkdir()
    (folder / "2026-10-04-report.md").write_text("# Report\n## Questions for you\n- q-paper: Keep it?\n", encoding="utf-8", newline="\n")
    (folder / "open-questions.yaml").write_text("bad: data", encoding="utf-8", newline="\n")
    row = answer(home, "weekly-archive")["rows"][0]
    assert row["unknown"] == 1 and row["closed"] == 0


def test_report_hash_matches_the_summary_verb_for_crlf_bytes(home):
    from self_learn import summarise
    folder = home / "overseer"
    folder.mkdir()
    source = b"# Handover\r\n\r\nKeep the signed receipt.\r\n"
    day = "2026-10-04"
    (folder / f"{day}-report.md").write_bytes(source)
    detail = answer(home, "weekly-report", detail=True, date=day)
    assert detail["summary"]["source_hash"] == summarise.source(home, "overseer-report", day).sha256
    assert detail["text"].encode() == source


def test_legacy_missing_cases_cannot_claim_a_measured_zero(home):
    folder = home / "cases/runs"
    folder.mkdir(parents=True)
    run = "run-decade123456"
    path = folder / f"{run}.json"
    data = {"actor": "steward", "completed_at": "2026-10-04T12:00:00Z", "cases": {}}
    path.write_text(json.dumps(data), encoding="utf-8", newline="\n")
    assert answer(home, "nightly-run", run_id=run)["total"] == 0
    del data["cases"]
    path.write_text(json.dumps(data), encoding="utf-8", newline="\n")
    reply = reads.answer_without_upkeep(home, dict(v=1, home=str(home), read="nightly-run", args={"run_id": run}))
    assert reply["kind"] == reads_wire.KIND_FAILED
    assert answer(home, "nightly-week", end="2026-10-04")["rows"][-1]["total"] is None


def test_open_inbox_item_can_find_a_question_outside_the_archive_excerpt(home, monkeypatch):
    folder = home / "overseer"
    folder.mkdir()
    day = "2026-10-04"
    doc = "# Report\n## Questions for you\n- q-shift: Keep the note?\n## Notes\n" + "Filed.\n" * 2000
    (folder / f"{day}-report.md").write_text(doc, encoding="utf-8", newline="\n")
    item = {"id": "att-aaaaaaaaaaaa", "kind": "ask.sudo", "subject": "q-shift"}
    monkeypatch.setattr(attention, "read_with_items", lambda h: ({"items": [item]}, [item]))
    assert answer(home, "weekly-archive")["rows"][0]["open"] is None
    resolved = answer(home, "inbox-item", item_id=item["id"], report_question=True)["report_question"]
    assert resolved["report_id"] == day and resolved["prompt"] == "Keep the note?"


def test_record_source_links_keep_session_and_origin_without_a_synthetic_line(home):
    from self_learn import decision_page
    lesson = SimpleNamespace(id="lrn-abcdefaa", evidence=(
        {"session": "sample-session", "quote": "Sample words"},
        {"origin": "transcript:sample-session#L12"}))
    assert decision_page.record_links(home, lesson)["source_refs"] == [
        {"kind": "session", "value": "sample-session"},
        {"kind": "origin", "value": "transcript:sample-session#L12"}]


def test_dashboard_fallback_reads_bypass_the_watchdog(home, monkeypatch, capsys):
    from self_learn import miner
    kicks = []
    monkeypatch.setattr(miner, "maybe_kick", lambda *args, **kw: kicks.append(True) or "disabled")
    # Positive control: same registry, ordinary command.
    assert cli.main(["config", "get", "--json"]) == 0
    assert kicks == [True]
    capsys.readouterr()
    for name in ("config", "list", "status", "report"):
        assert cli.main(["read", name, "--args", "{}"]) == 0
        assert json.loads(capsys.readouterr().out) is not None
    assert kicks == [True]


def test_window_metrics_count_only_dated_pairs_and_bound_the_cohort(home, monkeypatch):
    seed(home, 1)
    seed(home, 2, replaced="lrn-00000001")
    result = health_page.nightly_week(home, date(2026, 10, 5))
    metrics = result["metrics"]
    assert metrics["triage"]["hours"] == 24 and metrics["triage"]["pairs"] == 2
    assert metrics["replacement"]["eligible"] == 2
    assert metrics["replacement"]["percent"] is None and metrics["replacement"]["reason"]
    older = health_page.nightly_week(home, date(2025, 1, 5))
    assert older["metrics"]["triage"]["hours"] is None
    assert older["metrics"]["replacement"]["eligible"] == 0

    from support import commit_all
    monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-10-07T18:00:00Z")
    commit_all(home, "self-learn: supersede lrn-00000002 with lrn-00000001")
    before = health_page.nightly_week(home, date(2026, 10, 5))["metrics"]["replacement"]
    after = health_page.nightly_week(home, date(2026, 10, 8))["metrics"]["replacement"]
    assert (before["percent"], before["known"]) == (0, 2)
    assert (after["replaced"], after["eligible"], after["percent"]) == (1, 2, 50)


def test_a_lesson_removed_before_its_current_placement_keeps_a_known_outcome(home, monkeypatch):
    from support import commit_all
    rid = seed(home, 2)
    monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-10-01T18:00:00Z")
    commit_all(home, f"self-learn: retire {rid}")
    # Reopened, placed again on 2 October, then replaced on 7 October.
    seed(home, 2, replaced="lrn-00000001")
    monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-10-07T18:00:00Z")
    commit_all(home, f"self-learn: supersede {rid} with lrn-00000001")
    before = health_page.nightly_week(home, date(2026, 10, 5))["metrics"]["replacement"]
    after = health_page.nightly_week(home, date(2026, 10, 8))["metrics"]["replacement"]
    assert (before["replaced"], before["percent"]) == (0, 0)
    assert (after["replaced"], after["percent"]) == (1, 100)


def test_a_nightly_review_that_never_completed_is_unfinished_not_absent(home):
    folder = home / "cases/runs"
    folder.mkdir(parents=True)
    (folder / "run-aaaaaaaaaaaa.json").write_text(json.dumps({
        "actor": "steward", "run_id": "run-aaaaaaaaaaaa", "status": "running", "cases": {},
        "started_at": "2026-10-04T12:00:00Z", "completed_at": None}), encoding="utf-8", newline="\n")
    nights = {r["date"]: r for r in answer(home, "nightly-week", end="2026-10-05")["rows"]}
    assert (nights["2026-10-04"]["state"], nights["2026-10-04"]["unfinished"]) == ("unfinished", 1)
    assert nights["2026-10-04"]["runs"] == 0 and nights["2026-10-04"]["total"] is None
    assert (nights["2026-10-05"]["state"], nights["2026-10-05"]["unfinished"]) == ("no-run", 0)
    # A later week offers the way back to it.
    assert answer(home, "nightly-week", end="2026-11-05")["earliest"] == "2026-10-04"


def test_inbox_run_selects_its_own_edition_or_reports_it_missing(home):
    day = str(date.today())
    runs = home / "cases/runs"
    runs.mkdir(parents=True)
    folder = home / "overseer"
    folder.mkdir()
    for number, run in enumerate(["11111111", "22222222"], 1):
        (runs / f"{run}.json").write_text(json.dumps({
            "date": day, "actor": "overseer", "run_id": run, "status": "complete",
            "progress_at": day + "T12:00:00Z"}), encoding="utf-8", newline="\n")
        text = f"# Overseer report — {day}   run {run}   actor overseer   model testing\n\n## Hooks\nEdition {number}\n"
        name = f"{day}-report" + ("" if number == 1 else "-2") + ".md"
        (folder / name).write_text(text, encoding="utf-8", newline="\n")
        if number == 1:
            (folder / "latest-report.md").write_text(text, encoding="utf-8", newline="\n")
    from self_learn import attention
    item = attention.item_id("decided.overseer-run", "22222222")
    page = inbox_page.item_page(home, item, with_packet=True, with_report=True)
    assert "Edition 2" in page["report"]["text"]
    assert "Edition 2" in next(e["excerpt"] for e in page["packet"]["evidence"] if e["kind"] == "report")
    (folder / f"{day}-report-2.md").unlink()
    page = inbox_page.item_page(home, item, with_packet=True, with_report=True)
    assert page["report"]["error"] and page["report"]["text"] is None
    assert all(e["kind"] != "report" for e in page["packet"]["evidence"])
