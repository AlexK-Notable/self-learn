"""Unfinished work found in sessions (S-155): the session call's optional
``tasks`` list, its checks, the cache store, the nightly check-and-file step,
and the bounded backfill.

No model is called (the engine tests' backend stands in for the seam) and no
znote daemon is reached: an autouse fixture points the tracker client at a
port nothing listens on, and every test that files passes a fake tracker.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

import _test_platform as requires
from _test_platform import PRIVATE_MODE
from self_learn import miner
from self_learn.mining import contract, engine
from self_learn.mining import tasks as mt
from self_learn.mining.tracker import Project, Tracker, TrackerError, TrackerRefused
from test_mining_engine import (  # noqa: F401 -- fixtures
    PROJECT,
    FakeOutcome,
    Backend,
    asst,
    backend,
    home,
    host,
    lesson,
    pending,
    root,
    run,
    typed,
    write_session,
)

NOW = datetime(2026, 11, 12, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def no_live_znote(monkeypatch):
    monkeypatch.setenv("ZNOTE_HTTP_HOST", "127.0.0.1")
    monkeypatch.setenv("ZNOTE_HTTP_PORT", "9")


# ------------------------------------------------------------------ helpers


@dataclass
class FakeTracker:
    projects_list: list[Project] = field(default_factory=lambda: [Project("host-repo", "host-repo", "the export tool")])
    existing: dict[str, list[dict]] = field(default_factory=dict)
    created: list[dict] = field(default_factory=list)
    fail_projects: bool = False
    fail_create: bool = False
    refuse_projects: set = field(default_factory=set)
    full_titles: dict[str, str] = field(default_factory=dict)
    titles_read: list[str] = field(default_factory=list)

    def projects(self):
        if self.fail_projects:
            raise TrackerError("the znote daemon did not answer (URLError)")
        return list(self.projects_list)

    def items(self, project, include_closed=True, limit=150):
        return list(self.existing.get(project, [])) + [
            {"id": c["id"], "stage": "idea", "status": "open", "title": c["title"], "owner": "self-learn"}
            for c in self.created if c["project"] == project
        ]

    def full_title(self, ident):
        self.titles_read.append(ident)
        if ident not in self.full_titles:
            raise TrackerError("the znote daemon did not answer (URLError)")
        return self.full_titles[ident]

    def search_notes(self, query, project=None, limit=5):
        return "Searched notes\n\n## Notes (0)\n"

    def create_idea(self, *, project, title, why, quote=None):
        if self.fail_create:
            raise TrackerError("the znote daemon did not answer (URLError)")
        if project in self.refuse_projects:
            raise TrackerRefused(f"znote refused zk_work: no project {project!r}")
        wid = f"W-{900 + len(self.created)}"
        self.created.append({"id": wid, "project": project, "title": title, "why": why, "quote": quote})
        return wid


def task_rows(sid: str, cwd: str) -> list[dict]:
    return [
        typed(sid, 1, "add a --dry-run flag to export.sh and update the README", cwd),          # L1 T1
        asst(sid, 2, "I added --dry-run to export.sh. I'll update the README next.", cwd),      # L2
        typed(sid, 3, "stop. you never ran make check, the log is empty", cwd),                  # L3 T2
        asst(sid, 4, "You're right. The README still does not mention --dry-run.", cwd),        # L4
    ]


def task(**over) -> dict:
    out = {
        "title": "Document the --dry-run flag in the export README",
        "left_undone": "The session added --dry-run to export.sh but never updated the README to mention it.",
        "evidence": {"line": 4, "quote": "The README still does not mention --dry-run."},
    }
    out.update(over)
    return out


def answer(lessons=(), tasks=None) -> str:
    doc: dict[str, Any] = {"contract": contract.MODEL_CONTRACT, "lessons": list(lessons), "sightings": [],
                           "rule_checks": []}
    if tasks is not None:
        doc["tasks"] = tasks
    return json.dumps(doc)


def decisions(*ds) -> str:
    return json.dumps({"decisions": list(ds)})


def file_it(tid="T1", project="host-repo", title="Document the --dry-run flag in the export README") -> dict:
    return {"id": tid, "file": True, "reason": "still-open", "project": project, "title": title,
            "why": "export.sh gained a --dry-run flag that the README never mentions.", "note": "no later session"}


def searched_reply(toolset, stdout, cost=0.05):
    import asyncio

    tools = {tool.name: tool for tool in toolset.tools}
    for decision in json.loads(stdout or '{"decisions": []}')["decisions"]:
        if not decision.get("file"):
            continue
        tid, project = decision["id"], decision["project"]
        for name, args in [
            ("search_later_sessions", {"words": "README"}),
            ("search_later_sessions", {"words": "export.sh"}),
            ("tracker_items", {"project": project}),
            ("search_notes", {"project": project, "query": decision["title"]}),
        ]:
            reply = asyncio.run(tools[name].handler({"item": tid, **args}))
            assert not reply.is_error, reply.text
    return FakeOutcome(ok=True, stdout=stdout, cost_usd=cost)


class CheckBackend(Backend):
    """The engine tests' backend, which also answers the unfinished-work
    check (its prompt has no SESSION header) with ``check_answer``."""

    check_answer: str = ""
    check_prompts: list

    def text_session(self, spec):
        if "self-learn unfinished-work check." in spec.prompt:
            self.check_prompts.append(spec)
            return searched_reply(spec.mcp_toolset, self.check_answer)
        return super().text_session(spec)


@pytest.fixture()
def cbackend(monkeypatch):
    from self_learn import invocation

    b = CheckBackend()
    b.check_prompts = []
    monkeypatch.setattr(invocation.registry, "backend_for", lambda *a, **k: b)
    return b


@pytest.fixture()
def fake_tracker(monkeypatch):
    from self_learn.mining import tracker as tracker_mod

    t = FakeTracker()
    monkeypatch.setattr(tracker_mod, "Tracker", lambda *a, **k: t)
    return t


def store() -> mt.Store:
    return mt.Store.load(mt.store_path(miner.miner_dir()))


def item(key="s1#L4", *, when="2026-11-01T10:00:00Z", role="assistant", status="held", **over) -> dict:
    out = {"key": key, "session": key.split("#")[0], "transcript": "/nowhere/s1.jsonl", "project_dir": PROJECT,
           "cwd": "/work/host-repo", "line": 4, "uuid": None, "entry_ts": when, "role": role,
           "quote": "The README still does not mention --dry-run.",
           "title": "Document the --dry-run flag", "left_undone": "The README was never updated.",
           "found_run": "r0", "found_at": when, "status": status, "checks": 0, "decision": None,
           "item": None, "filed_at": None}
    out.update(over)
    return out


# ============================================================ the contract


def test_a_task_item_is_validated_on_its_own():
    assert contract.validate_model_task(task()) == []
    assert contract.validate_model_task(task(title="short"))  # under 8 characters
    assert contract.validate_model_task(task(evidence={"line": 4}))  # no quote
    assert contract.validate_model_task(task(evidence={"line": 4, "quote": "x", "subagent": "a1"}))  # main file only
    assert contract.validate_model_task({**task(), "extra": 1})


def test_the_schema_and_the_method_carry_tasks_only_while_it_is_on():
    assert "tasks" in contract.model_output_json_schema()["properties"]
    assert "tasks" not in contract.model_output_json_schema(tasks=False)["properties"]
    on, version = engine.shared_instructions(tasks=True)
    off, _ = engine.shared_instructions(tasks=False)
    assert version == "5"
    assert "## Unfinished work" in on and "## Unfinished work" not in off
    assert "<!-- tasks:" not in on and "<!-- tasks:" not in off
    # off, the method reads exactly as it did before the section existed
    method = (Path(miner.worker.package_skill_refs()) / "miner-method.md").read_text(encoding="utf-8")
    before = re.sub(r"\n*<!-- tasks:begin -->.*?<!-- tasks:end -->\n*", "\n\n", method, flags=re.S)
    assert off.startswith(before.rstrip("\n"))
    assert "\n\n\n## Subagent causes" not in off and "\n\n## Subagent causes" in off


# ================================================= the session call's tasks


def test_task_handoff_retries_after_store_write_failure(home, root, cbackend, fake_tracker, tmp_path, monkeypatch):
    sid = "s1handoff-0000"
    write_session(root, sid, task_rows(sid, host(tmp_path)))
    cbackend.answers[sid] = answer(tasks=[task()])
    def fault(self):
        raise OSError("synthetic write failure")

    with monkeypatch.context() as mp:
        mp.setattr(mt.Store, "save", fault)
        assert run(home).status == "ok"
    run(home)
    assert len(cbackend.specs) == 1
    assert list(store().items) == [f"{sid}#L4"]


def test_a_found_task_is_kept_in_the_store_and_lessons_land_as_before(home, root, cbackend, fake_tracker, tmp_path):
    sid = "s1aaaaaa-0000"
    write_session(root, sid, task_rows(sid, host(tmp_path)))
    cbackend.answers[sid] = answer(
        lessons=[lesson(evidence=[{"line": 3, "quote": "you never ran make check"}], steps=[],
                        verification=None, incident_cost=None)],
        tasks=[task()],
    )
    cbackend.check_answer = decisions({"id": "T1", "file": False, "reason": "unsure", "project": None,
                                       "title": None, "why": None, "note": "not sure"})
    result = run(home)
    assert result.status == "ok", result.engine
    assert len(pending(home)) == 1
    items = list(store().items.values())
    assert [i["key"] for i in items] == [f"{sid}#L4"]
    it = items[0]
    assert it["role"] == "assistant" and it["quote"] == "The README still does not mention --dry-run."
    assert it["title"] == task()["title"] and it["session"] == sid
    # the transcript's dates are old, so tonight's check already decided it
    assert it["status"] == "skipped" and it["decision"]["reason"] == "unsure"
    assert result.engine["tasks_found"] == 1
    assert result.engine["tasks"]["checked"] == 1


def test_a_bad_task_is_dropped_and_never_costs_the_session_its_lessons(home, root, cbackend, tmp_path):
    sid = "s1aaaaaa-0000"
    write_session(root, sid, task_rows(sid, host(tmp_path)))
    cbackend.answers[sid] = answer(
        lessons=[lesson(evidence=[{"line": 3, "quote": "you never ran make check"}], steps=[],
                        verification=None, incident_cost=None)],
        tasks=[task(title="x"), task(evidence={"line": 4, "quote": "words that are not there"}), "nonsense",
               task(evidence={"line": 2, "quote": "I'll update the README next."})],
    )
    result = run(home)
    assert result.status == "ok", result.engine
    assert len(pending(home)) == 1
    folder = miner.miner_dir() / "runs" / result.run_id
    out = json.loads((folder / "tasks" / f"{sid}.json").read_text())
    # the run folder's out/ keeps one checked document per session, nothing else
    assert sorted(x.name for x in (folder / "out").iterdir()) == [f"{sid}.json"]
    reasons = [d["reason"] for d in out["drops"]]
    assert reasons == ["bad-output", "quote-not-found", "bad-output", "over-count"]
    assert out["tasks"] == []
    assert store().items == {}


def test_tasks_that_are_not_a_list_drop_only_themselves(home, root, cbackend, tmp_path):
    sid = "s1aaaaaa-0000"
    write_session(root, sid, task_rows(sid, host(tmp_path)))
    cbackend.answers[sid] = answer(
        lessons=[lesson(evidence=[{"line": 3, "quote": "you never ran make check"}], steps=[],
                        verification=None, incident_cost=None)],
        tasks={"not": "a list"},
    )
    result = run(home)
    assert result.status == "ok" and len(pending(home)) == 1


def test_with_tasks_off_the_section_is_not_sent_and_nothing_is_kept(home, root, cbackend, tmp_path, monkeypatch):
    monkeypatch.setenv("SELF_LEARN_MINER_TASKS_ENABLED", "0")
    sid = "s1aaaaaa-0000"
    write_session(root, sid, task_rows(sid, host(tmp_path)))
    cbackend.answers[sid] = answer(tasks=[task()])
    result = run(home)
    assert result.status == "ok", result.engine
    shared = Path(cbackend.specs[0].append_system_prompt_file).read_text(encoding="utf-8")
    assert "## Unfinished work" not in shared
    assert store().items == {}
    assert cbackend.check_prompts == []
    assert "tasks" not in result.engine


# ================================================================ the store


def test_the_store_keeps_one_item_per_line_and_per_title(tmp_path):
    s = mt.Store(tmp_path / "t.json", {})
    ref = {"line": 4, "project_dir": PROJECT, "cwd": "/w", "uuid": "u4", "entry_ts": "2026-11-01T10:00:00Z",
           "role": "assistant"}
    found = [{"title": "Document the flag", "left_undone": "x" * 30, "evidence": {"ref": ref, "quote": "q"}}]
    assert s.add(found, session="s1", transcript="/t", cwd="/w", run_id="r1", now=NOW) == 1
    assert s.add(found, session="s1", transcript="/t", cwd="/w", run_id="r2", now=NOW) == 0
    other_line = [{**found[0], "title": "document  the FLAG!", "evidence": {"ref": {**ref, "line": 9}, "quote": "q"}}]
    assert s.add(other_line, session="s1", transcript="/t", cwd="/w", run_id="r2", now=NOW) == 0
    s.save()
    assert oct(s.path.stat().st_mode & 0o777) == oct(PRIVATE_MODE)
    assert mt.Store.load(s.path).items.keys() == {"s1#L4"}


def test_store_read_fault_preserves_queue_and_damage_recovers_latest_snapshot(tmp_path, monkeypatch):
    path = tmp_path / "tasks.json"
    queue = mt.Store(path, {"s1#L4": item()})
    queue.save()
    original = path.read_bytes()
    read = Path.read_text

    def fault(p, *args, **kw):
        if p == path:
            raise PermissionError("transient fault")
        return read(p, *args, **kw)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "read_text", fault)
        with pytest.raises(PermissionError):
            mt.Store.load(path).save()
    assert path.read_bytes() == original
    path.write_text('{"items":[]}')
    assert mt.Store.load(path).items == queue.items


def test_an_item_waits_two_days_and_expires_after_thirty(tmp_path):
    s = mt.Store(tmp_path / "t.json", {
        "a#L1": item("a#L1", when=(NOW - timedelta(days=1)).isoformat()),
        "b#L1": item("b#L1", when=(NOW - timedelta(days=3)).isoformat()),
        "c#L1": item("c#L1", when=(NOW - timedelta(days=40)).isoformat()),
        # an old session found today is not stale
        "d#L1": item("d#L1", when=(NOW - timedelta(days=60)).isoformat(), found_at=NOW.isoformat()),
    })
    assert s.expire(NOW) == 1
    assert [i["key"] for i in s.ripe(NOW)] == ["d#L1", "b#L1"]
    assert s.items["c#L1"]["status"] == "expired"


# =============================================================== the check


def test_parse_decisions_keeps_only_valid_ones():
    good = file_it()
    text = "prose first " + decisions(
        good,
        {**file_it("T2"), "reason": "done-later"},          # file but not still-open
        {**file_it("T3"), "project": "elsewhere"},          # project not listed
        {**file_it("T4"), "title": "short"},                # title too short
        {"id": "T5", "file": False, "reason": "set-aside", "note": "declined in a later session"},
        {"id": "T9", "file": False, "reason": "unsure"},    # not in the batch
        {**file_it("T1"), "title": "a second decision for T1"},
    )
    out = mt.parse_decisions(text, ["T1", "T2", "T3", "T4", "T5"], ["host-repo"])
    assert sorted(out) == ["T1", "T5"]
    assert out["T1"]["project"] == "host-repo" and out["T5"]["reason"] == "set-aside"
    assert mt.parse_decisions("not json", ["T1"], ["host-repo"]) == {}


def _spec_maker(calls):
    def make(prompt, toolset, k):
        calls.append((prompt, toolset, k))
        return {"prompt": prompt, "toolset": toolset}
    return make


def test_the_check_prompt_opens_as_a_miner_session_and_lists_items_and_projects():
    prompt = mt.check_prompt({"T1": item()}, [Project("host-repo", "Host", "the export tool")])
    assert any(prompt.startswith(h) for h in miner.SELF_PROMPT_HEADERS)
    assert "T1: session s1" in prompt and "“The README still does not mention --dry-run.”" in prompt
    assert "- host-repo: Host — the export tool" in prompt


def test_night_checks_ripe_items_files_approved_ones_and_respects_the_cap(tmp_path):
    s = mt.Store(tmp_path / "t.json", {
        "s1#L4": item("s1#L4", role="user"),
        "s2#L4": item("s2#L4", title="Fix the export path check"),
        "s3#L4": item("s3#L4", title="Add a changelog entry"),
        "s4#L4": item("s4#L4", when=(NOW - timedelta(hours=5)).isoformat()),  # not ripe yet
    })
    tr = FakeTracker()
    made: list = []
    answer_text = decisions(
        file_it("T1"),
        file_it("T2", title="Fix the export path check in export.sh"),
        {"id": "T3", "file": False, "reason": "done-later", "project": None, "title": None, "why": None,
         "note": "session s9 added it"},
    )
    rep = mt.night(s, tracker=tr, root=tmp_path, make_spec=_spec_maker(made),
                   call=lambda spec: searched_reply(spec["toolset"], answer_text, 0.1),
                   run_id="r1", cap=1, now=NOW)
    assert rep.ripe == 3 and rep.checked == 3 and rep.approved == 2 and rep.skipped == 1
    assert rep.filed == ["W-900"]
    assert s.items["s1#L4"]["status"] == "filed" and s.items["s1#L4"]["item"] == "W-900"
    assert s.items["s2#L4"]["status"] == "approved"  # over tonight's cap: filed next night
    assert s.items["s3#L4"]["status"] == "skipped" and s.items["s3#L4"]["decision"]["reason"] == "done-later"
    assert s.items["s4#L4"]["status"] == "held"
    created = tr.created[0]
    assert created["project"] == "host-repo"
    assert "Found by self-learn in session s1 (/work/host-repo, 2026-11-01), line 4" in created["why"]
    assert "“The README still does not mention --dry-run.”" in created["why"]
    assert created["quote"] == "The README still does not mention --dry-run."  # a line the person typed
    toolset = made[0][1]
    assert toolset.qualified_names == ("mcp__tasks__search_later_sessions", "mcp__tasks__tracker_items",
                                       "mcp__tasks__search_notes", "mcp__tasks__repository")
    # the next night files the one left over first, without a check call
    made.clear()
    rep2 = mt.night(s, tracker=tr, root=tmp_path, make_spec=_spec_maker(made),
                    call=lambda spec: pytest.fail("no ripe item: no call"), run_id="r2", cap=5, now=NOW)
    assert rep2.filed == ["W-901"] and made == []
    assert tr.created[1]["quote"] is None  # the assistant's words are never stored as the person's


@pytest.mark.parametrize("fault", ["same-query", "notes-for-other-item", "wrong-project", "notes-unavailable", "partial-search"])
def test_search_receipts_belong_to_the_approved_item_and_project(tmp_path, fault):
    import asyncio

    class TrackerWithFault(FakeTracker):
        def search_notes(self, query, project=None, limit=5):
            if fault == "notes-unavailable":
                raise TrackerError("synthetic note outage")
            return super().search_notes(query, project, limit)

    tracker = TrackerWithFault(projects_list=[Project(p, p, "") for p in ("host-repo", "other")])
    queue = mt.Store(tmp_path / "tasks.json", {k: item(k) for k in ("s1#L4", "s2#L4")})
    def check(spec):
        tools = {t.name: t for t in spec["toolset"].tools}
        # review B m7 (2026-12-04): a search with a bad argument no longer
        # poisons the item, so "partial" is one real search and one refused
        good = ["README"] if fault == "partial-search" else ["README", "readme" if fault == "same-query" else "export.sh"]
        for words in good:
            assert not asyncio.run(tools["search_later_sessions"].handler({"item": "T1", "words": words})).is_error
        if fault == "partial-search":
            assert asyncio.run(tools["search_later_sessions"].handler({"item": "T1", "words": ""})).is_error
        project = "other" if fault == "wrong-project" else "host-repo"
        assert not asyncio.run(tools["tracker_items"].handler({"item": "T1", "project": project})).is_error
        reply = asyncio.run(tools["search_notes"].handler({
            "item": "T2" if fault == "notes-for-other-item" else "T1", "project": "host-repo",
            "query": "where is the export flag documented"}))
        assert reply.is_error == (fault == "notes-unavailable")
        return FakeOutcome(ok=True, stdout=decisions(file_it()))
    rep = mt.night(queue, tracker=tracker, root=tmp_path, make_spec=_spec_maker([]), call=check,
                   run_id="missing-search", cap=2, now=NOW)
    assert rep.ripe == 2 and not tracker.created and queue.items["s1#L4"]["status"] == "held"


def test_approval_without_searches_is_held_for_retry(tmp_path):
    queue = mt.Store(tmp_path / "tasks.json", {"s1#L4": item()})
    tracker = FakeTracker()
    for _ in range(mt.MAX_CHECKS):
        rep = mt.night(queue, tracker=tracker, root=tmp_path, make_spec=_spec_maker([]),
                       call=lambda spec: FakeOutcome(ok=True, stdout=decisions(file_it())),
                       run_id="unsearched", cap=1, now=NOW)
        assert rep.ripe == 1 and queue.items["s1#L4"]["status"] == "held"
        assert not tracker.created


def test_a_title_the_project_already_has_is_skipped_not_filed(tmp_path):
    s = mt.Store(tmp_path / "t.json", {"s1#L4": item()})
    tr = FakeTracker(existing={"host-repo": [{"id": "W-5", "stage": "task", "status": "accepted",
                                              "title": "Document the --dry-run flag in the export README"}]})
    rep = mt.night(s, tracker=tr, root=tmp_path, make_spec=_spec_maker([]),
                   call=lambda spec: searched_reply(spec["toolset"], decisions(file_it())), run_id="r1", cap=5, now=NOW)
    assert rep.filed == [] and rep.duplicates == 1 and tr.created == []
    assert s.items["s1#L4"]["status"] == "skipped" and s.items["s1#L4"]["decision"]["reason"] == "already-tracked"


def test_a_tracker_that_does_not_answer_leaves_every_item_waiting(tmp_path):
    s = mt.Store(tmp_path / "t.json", {"s1#L4": item()})
    rep = mt.night(s, tracker=FakeTracker(fail_projects=True), root=tmp_path, make_spec=_spec_maker([]),
                   call=lambda spec: pytest.fail("no check without the tracker"), run_id="r1", cap=5, now=NOW)
    assert rep.failure and s.items["s1#L4"]["status"] == "held"
    # approved but the create fails: it stays approved
    s.items["s1#L4"].update(status="approved", decision={"file": True, "reason": "still-open", "project": "host-repo",
                                                         "title": "Document the flag", "why": "w" * 30, "note": ""})
    rep = mt.night(s, tracker=FakeTracker(fail_create=True), root=tmp_path, make_spec=_spec_maker([]),
                   call=lambda spec: pytest.fail("nothing ripe"), run_id="r2", cap=5, now=NOW)
    assert rep.filed == [] and rep.failure and s.items["s1#L4"]["status"] == "approved"


def test_a_failed_check_call_is_not_counted_against_its_items(tmp_path):
    s = mt.Store(tmp_path / "t.json", {"s1#L4": item()})
    rep = mt.night(s, tracker=FakeTracker(), root=tmp_path, make_spec=_spec_maker([]),
                   call=lambda spec: FakeOutcome(ok=False, failure="timed out"), run_id="r1", cap=5, now=NOW)
    assert rep.failure and s.items["s1#L4"]["status"] == "held" and s.items["s1#L4"]["checks"] == 0
    for n in range(3):  # three answers with no decision for it: given up on
        rep = mt.night(s, tracker=FakeTracker(), root=tmp_path, make_spec=_spec_maker([]),
                       call=lambda spec: FakeOutcome(ok=True, stdout=decisions()), run_id=f"r{n}", cap=5, now=NOW)
        assert rep.skipped == int(n == 2)
    assert s.items["s1#L4"]["status"] == "skipped" and s.items["s1#L4"]["decision"]["reason"] == "unchecked"


def test_dry_run_checks_and_files_nothing(tmp_path):
    s = mt.Store(tmp_path / "t.json", {"s1#L4": item()})
    tr = FakeTracker()
    rep = mt.night(s, tracker=tr, root=tmp_path, make_spec=_spec_maker([]),
                   call=lambda spec: searched_reply(spec["toolset"], decisions(file_it())), run_id="r1", cap=5,
                   dry_run=True, now=NOW)
    assert rep.approved == 1 and rep.filed == [] and tr.created == []


# ============================================================ search tool


def _line(kind, ts, text, n, **extra):
    if kind == "user":
        msg = {"role": "user", "content": text}
    else:
        msg = {"role": "assistant", "content": [{"type": "text", "text": text}]}
    return json.dumps({"type": kind, "uuid": f"u{n}", "timestamp": ts, "message": msg, **extra})


@requires.transcript_folders
def test_later_session_search_identifies_the_agent_who_sent_a_brief(tmp_path, monkeypatch):
    from test_provenance_hc import ORDER, ORCH, bash, typed as delivery, write
    from self_learn import provenance

    rootdir = tmp_path / "projects"
    write(rootdir, ORCH, [bash(f'hc send worker "{ORDER}"', 8)])
    recipient = write(rootdir, "recipient", [delivery(ORDER, 10)])
    monkeypatch.setattr(provenance, "sender_dirs", lambda roots: [rootdir])
    found = item(transcript=str(recipient), project_dir=recipient.parent.name, line=0, entry_ts=None)
    tools = mt.CheckTools({"T1": found}, rootdir, FakeTracker(), frozenset({"host-repo"}))
    assert "AGENT-WRITTEN: " + ORDER in tools.search_later_sessions("T1", "lockfile")


@requires.transcript_folders
def test_search_later_sessions_reads_only_after_the_item_and_in_its_folders(tmp_path):
    rootdir = tmp_path / "projects"
    own = rootdir / "-w-repo" / "s1.jsonl"
    own.parent.mkdir(parents=True)
    own.write_text("\n".join([
        _line("assistant", "2026-11-01T10:00:00Z", "the README needs the dry-run flag", 1),
        _line("assistant", "2026-11-01T10:05:00Z", "I will document dry-run in the README", 2),
        _line("assistant", "2026-11-01T11:00:00Z", "README now documents dry-run", 3),
    ]) + "\n")
    wt = rootdir / "-w-repo--claude-worktrees-x" / "s2.jsonl"
    wt.parent.mkdir(parents=True)
    wt.write_text(_line("user", "2026-11-03T09:00:00Z", "did the README dry-run section land?", 1) + "\n"
                  + _line("assistant", "2026-10-01T09:00:00Z", "README dry-run old talk", 2) + "\n")
    longer = rootdir / "-w-repo-two" / "s5.jsonl"  # shares the name's start, is another folder
    longer.parent.mkdir(parents=True)
    longer.write_text(_line("assistant", "2026-11-04T09:00:00Z", "README dry-run next door", 1) + "\n")
    other = rootdir / "-w-other" / "s3.jsonl"
    other.parent.mkdir(parents=True)
    other.write_text(_line("assistant", "2026-11-04T09:00:00Z", "README dry-run elsewhere", 1) + "\n")
    worker = rootdir / "-home-x--cache-self-learn-stage" / "s4.jsonl"
    worker.parent.mkdir(parents=True)
    worker.write_text(_line("assistant", "2026-11-04T09:00:00Z", "README dry-run in a worker", 1) + "\n")
    it = item(transcript=str(own), project_dir="-w-repo", line=2, entry_ts="2026-11-01T10:05:00Z")
    tools = mt.CheckTools({"T1": it}, rootdir, FakeTracker(), frozenset({"host-repo"}),
                          skip_prefix="-home-x--cache-self-learn")
    text = tools.search_later_sessions("T1", "README dry-run")
    assert "same session" in text and "L3, AGENT: README now documents dry-run" in text
    assert "I will document" not in text and "needs the dry-run" not in text
    assert "session s2" in text and "YOU: did the README" in text and "old talk" not in text
    assert "elsewhere" not in text and "worker" not in text and "next door" not in text
    wide = tools.search_later_sessions("T1", "README dry-run", all_folders=True)
    assert "elsewhere" in wide and "in a worker" not in wide
    assert tools.dispatch("search_later_sessions", {"item": "T7", "words": "x y z"}).is_error
    assert tools.dispatch("tracker_items", {"project": "nope"}).is_error
    assert "No tracker items" in tools.tracker_items("host-repo")


# ================================================================ backfill


def test_backfill_dry_run_reads_whole_sessions_and_writes_nothing_live(home, root, cbackend, fake_tracker, tmp_path):
    sid = "s1aaaaaa-0000"
    path = write_session(root, sid, task_rows(sid, host(tmp_path)))
    cursors_before = miner._load_cursors()  # pyright: ignore[reportPrivateUsage]
    cbackend.answers[sid] = answer(tasks=[task()])
    cbackend.check_answer = decisions(file_it())
    report = miner.backfill_tasks(home, 14, dry_run=True)
    assert report["status"] == "ok" and report["sessions_read"] == 1 and report["found"] == 1
    assert report["check"]["approved"] == 1 and report["check"]["filed"] == []
    assert fake_tracker.created == []
    assert store().items == {}  # the live store is untouched
    assert miner._load_cursors() == cursors_before  # pyright: ignore[reportPrivateUsage]
    assert pending(home) == []
    assert Path(report["run_folder"], "tasks-report.json").is_file()
    assert path.is_file()


@pytest.mark.parametrize("stage", ["read", "check"])
def test_backfill_reports_failed_reads_or_check(home, root, cbackend, fake_tracker, tmp_path, monkeypatch, capsys, stage):
    from self_learn import cli

    sid = "s1failed-0000"
    write_session(root, sid, task_rows(sid, host(tmp_path)))
    if stage == "read":
        cbackend.answers[sid] = [FakeOutcome(ok=False, failure="exit", rc=1)]
    else:
        cbackend.answers[sid] = answer(tasks=[task()])

        def broken_check(*args, **kwargs):
            raise RuntimeError("synthetic check failure")

        monkeypatch.setattr(mt, "night", broken_check)
    assert cli.main(["mine", "backfill-tasks", "--days", "14", "--dry-run"]) == cli.EXIT_HELD
    text = capsys.readouterr().out
    if stage == "read":
        assert "1 failed" in text and "all session reads failed" in text
    else:
        assert "0 failed" in text and "the check step raised RuntimeError" in text


def test_backfill_files_into_the_live_store_and_respects_its_cap(home, root, cbackend, fake_tracker, tmp_path):
    sid = "s1aaaaaa-0000"
    write_session(root, sid, task_rows(sid, host(tmp_path)))
    cbackend.answers[sid] = answer(tasks=[task()])
    cbackend.check_answer = decisions(file_it())
    report = miner.backfill_tasks(home, 14, file_cap=0)
    assert report["check"]["filed"] == [] and store().items[f"{sid}#L4"]["status"] == "approved"
    report = miner.backfill_tasks(home, 14)
    assert report["found"] == 0  # already in the store
    assert report["check"]["filed"] == ["W-900"]
    assert fake_tracker.created[0]["title"] == "Document the --dry-run flag in the export README"


def test_backfill_refuses_days_out_of_range_and_runs_nothing_when_off(home, monkeypatch):
    with pytest.raises(ValueError):
        miner.backfill_tasks(home, 0)
    with pytest.raises(ValueError):
        miner.backfill_tasks(home, 31)
    monkeypatch.setenv("SELF_LEARN_MINER_TASKS_ENABLED", "0")
    assert miner.backfill_tasks(home, 3)["status"] == "disabled"


def test_file_from_files_exactly_what_the_dry_run_approved(home, root, cbackend, fake_tracker, tmp_path, capsys):
    from self_learn import cli

    sid = "s1aaaaaa-0000"
    write_session(root, sid, task_rows(sid, host(tmp_path)))
    cbackend.answers[sid] = answer(tasks=[task()])
    cbackend.check_answer = decisions(file_it())
    dry = miner.backfill_tasks(home, 14, dry_run=True)
    assert fake_tracker.created == []
    calls_before = len(cbackend.specs) + len(cbackend.check_prompts)
    assert cli.main(["mine", "backfill-tasks", "--file-from", dry["run_id"], "--max-file", "5"]) == 0
    assert "took 1, filed 1" in capsys.readouterr().out
    assert len(cbackend.specs) + len(cbackend.check_prompts) == calls_before  # no model call
    assert [c["title"] for c in fake_tracker.created] == ["Document the --dry-run flag in the export README"]
    it = store().items[f"{sid}#L4"]
    assert it["status"] == "filed" and it["reviewed_run"] == dry["run_id"]
    # again: nothing new to take, nothing filed twice
    assert cli.main(["mine", "backfill-tasks", "--file-from", dry["run_id"]]) == 0
    assert len(fake_tracker.created) == 1
    assert cli.main(["mine", "backfill-tasks", "--file-from", "../etc"]) == cli.EXIT_USAGE
    assert cli.main(["mine", "tasks"]) == 0
    assert "1 filed" in capsys.readouterr().out


# ============================================================ gate fixes


def test_parse_decisions_never_raises_on_odd_shapes():
    deep = "[" * 5000 + "]" * 5000
    for text in (
        decisions({**file_it(), "id": ["T1"]}),
        decisions({**file_it(), "project": ["host-repo"]}),
        decisions({**file_it(), "reason": ["still-open"]}),
        '{"decisions": ' + deep + "}",
    ):
        assert mt.parse_decisions(text, ["T1"], ["host-repo"]) == {}


def test_a_refused_item_is_skipped_alone_and_given_up_after_three_refusals(tmp_path):
    dec = {"file": True, "reason": "still-open", "title": "Document the flag", "why": "w" * 30, "note": ""}
    s = mt.Store(tmp_path / "t.json", {
        "a#L1": item("a#L1", when="2026-11-01T10:00:00Z", status="approved", decision={**dec, "project": "gone"}),
        "b#L1": item("b#L1", when="2026-11-02T10:00:00Z", status="approved",
                     decision={**dec, "project": "host-repo", "title": "Fix the export path check"}),
    })
    tr = FakeTracker(refuse_projects={"gone"})
    f = mt.file_approved(s, tr, 5, run_id="r1", now=NOW)
    assert f.filed == ["W-900"] and f.refused == 1 and f.failure is None
    assert s.items["a#L1"]["status"] == "approved" and s.items["a#L1"]["refusals"] == 1
    for _ in range(2):
        mt.file_approved(s, tr, 5, run_id="r2", now=NOW)
    assert s.items["a#L1"]["status"] == "skipped" and s.items["a#L1"]["decision"]["reason"] == "refused"


def test_a_create_whose_reply_was_lost_is_recorded_under_the_existing_id(tmp_path):
    s = mt.Store(tmp_path / "t.json", {"s1#L4": item(status="approved", decision={
        "file": True, "reason": "still-open", "project": "host-repo", "title": "Document the flag",
        "why": "w" * 30, "note": ""})})
    tr = FakeTracker(existing={"host-repo": [{"id": "W-77", "stage": "idea", "status": "open",
                                              "title": "Document the flag", "owner": "self-learn"}]})
    f = mt.file_approved(s, tr, 5, run_id="r1", now=NOW)
    assert f.filed == ["W-77"] and tr.created == []
    assert s.items["s1#L4"]["status"] == "filed" and s.items["s1#L4"]["item"] == "W-77"


def test_a_busy_tracker_is_not_a_refusal_and_an_id_is_recovered_once(tmp_path, monkeypatch):
    from self_learn.mining import tracker as tracker_mod

    busy = tracker_mod._refusal("the create", {"code": "unavailable", "message": "store busy"})  # pyright: ignore[reportPrivateUsage]
    gone = tracker_mod._refusal("the create", {"code": "not_found", "message": "no project"})  # pyright: ignore[reportPrivateUsage]
    assert type(busy) is TrackerError and isinstance(gone, TrackerRefused)
    dec = {"file": True, "reason": "still-open", "project": "host-repo", "title": "Document the flag",
           "why": "w" * 30, "note": ""}
    s = mt.Store(tmp_path / "t.json", {
        "a#L1": item("a#L1", status="filed", item="W-77"),
        "b#L1": item("b#L1", status="approved", decision=dict(dec)),
    })
    tr = FakeTracker(existing={"host-repo": [{"id": "W-77", "stage": "idea", "status": "open",
                                              "title": "Document the flag", "owner": "self-learn"}]})
    f = mt.file_approved(s, tr, 5, run_id="r1", now=NOW)
    assert f.filed == [] and f.duplicates == 1
    assert s.items["b#L1"]["status"] == "skipped" and s.items["b#L1"]["decision"]["reason"] == "already-tracked"


def test_the_cap_counts_what_was_filed_in_the_last_day(tmp_path):
    recent = (NOW - timedelta(hours=3)).isoformat()
    old = (NOW - timedelta(hours=21)).isoformat()
    s = mt.Store(tmp_path / "t.json", {
        f"f{n}#L1": item(f"f{n}#L1", status="filed", filed_at=recent) for n in range(4)
    } | {"g#L1": item("g#L1", status="filed", filed_at=old)})
    assert s.remaining(5, NOW) == 1 and s.remaining(3, NOW) == 0


def test_retry_reviewed_run_after_tracker_outage(home, root, fake_tracker):
    run_id = "0000abcd"
    path = miner.miner_dir() / "runs" / run_id / mt.STORE_NAME
    mt.Store(path, {"s1#L4": item(status="approved", decision=file_it())}).save()
    fake_tracker.fail_create = True
    assert miner.file_reviewed_run(home, run_id)["status"] == "failed"
    assert store().items["s1#L4"]["status"] == "approved"
    fake_tracker.fail_create = False
    retry = miner.file_reviewed_run(home, run_id)
    assert retry["taken"] == 0 and len(retry["filed"]) == 1


def test_file_from_files_only_the_items_of_its_own_run(home, root, cbackend, fake_tracker, tmp_path):
    sid = "s1aaaaaa-0000"
    write_session(root, sid, task_rows(sid, host(tmp_path)))
    cbackend.answers[sid] = answer(tasks=[task()])
    cbackend.check_answer = decisions(file_it())
    dry = miner.backfill_tasks(home, 14, dry_run=True)
    live = store()
    live.items["other#L9"] = item("other#L9", status="approved", decision={
        "file": True, "reason": "still-open", "project": "host-repo", "title": "Some other approved work",
        "why": "w" * 30, "note": ""})
    live.save()
    done = miner.file_reviewed_run(home, dry["run_id"], file_cap=5)
    assert done["taken"] == 1 and len(done["filed"]) == 1
    assert [c["title"] for c in fake_tracker.created] == ["Document the --dry-run flag in the export README"]
    assert store().items["other#L9"]["status"] == "approved"


@requires.transcript_folders
def test_the_own_folder_is_searched_even_under_the_skip_prefix_and_others_there_never(tmp_path):
    rootdir = tmp_path / "projects"
    own = rootdir / "-c-self-learn-stage" / "s1.jsonl"
    own.parent.mkdir(parents=True)
    own.write_text(_line("assistant", "2026-11-01T10:00:00Z", "start", 1) + "\n"
                   + _line("assistant", "2026-11-01T11:00:00Z", "README dry-run done", 2) + "\n")
    sibling = rootdir / "-c-self-learn-other" / "s2.jsonl"
    sibling.parent.mkdir(parents=True)
    sibling.write_text(_line("assistant", "2026-11-02T11:00:00Z", "README dry-run in my own prompt", 1) + "\n")
    tmpdir = rootdir / "-home-x-tmp-work" / "s3.jsonl"
    tmpdir.parent.mkdir(parents=True)
    tmpdir.write_text(_line("assistant", "2026-11-02T11:00:00Z", "README dry-run in a tmp folder", 1) + "\n")
    it = item(transcript=str(own), project_dir="-c-self-learn-stage", line=1, entry_ts="2026-11-01T10:00:00Z")
    tools = mt.CheckTools({"T1": it}, rootdir, FakeTracker(), frozenset({"host-repo"}), skip_prefix="-c-self-learn")
    text = tools.search_later_sessions("T1", "README dry-run", all_folders=True)
    assert "same session" in text and "README dry-run done" in text
    assert "own prompt" not in text and "tmp folder" in text
    assert mt.folder_slug("/home/user/.cache/self-learn") == "-home-user--cache-self-learn"


class _PagedTracker(Tracker):
    def __init__(self, pages, projects_text=""):
        super().__init__("http://127.0.0.1:9/mcp")
        self.pages, self.projects_text = pages, projects_text

    def call(self, tool, arguments):
        if tool == "zk_manage_projects":
            return {"content": [{"type": "text", "text": self.projects_text}]}
        off = arguments["offset"]
        page = self.pages[off // 100] if off // 100 < len(self.pages) else []
        return {"structuredContent": {"ok": True, "items": page, "total": sum(len(p) for p in self.pages)}}


def test_tracker_items_come_newest_first_and_sub_projects_keep_their_own_words():
    pages = [[{"id": f"W-{n}", "title": f"t{n}"} for n in range(k, k + 100)] for k in (1, 101)]
    pages.append([{"id": "W-201", "title": "newest"}])
    items = _PagedTracker(pages).items("p")
    assert items[0]["id"] == "W-201" and items[-1]["id"] == "W-1" and len(items) == 201
    text = ("Projects (2):\n\n* repo\n  Name: Repo\n  Description: the repo\n\n"
            "  * repo/sub\n    Name: Sub\n    Description: the sub thing\n\n* other\n  Name: Other\n")
    got = _PagedTracker([], text).projects()
    assert got == [Project("repo", "Repo", "the repo"), Project("repo/sub", "Sub", "the sub thing"),
                   Project("other", "Other", "")]


def _approved_store(tmp_path, title: str) -> mt.Store:
    return mt.Store(tmp_path / "t.json", {"s1#L4": item(status="approved", decision={
        "file": True, "reason": "still-open", "project": "p", "title": title, "why": "w" * 30, "note": ""})})


def test_a_lost_create_is_recovered_past_the_first_five_thousand_items(tmp_path):
    pages = [[{"id": f"W-{n}", "title": f"t{n}"} for n in range(k, k + 100)] for k in range(1, 5001, 100)]
    pages.append([{"id": "W-5001", "title": "Document the flag", "owner": "self-learn", "stage": "idea"}])
    s = _approved_store(tmp_path, "Document the flag")
    f = mt.file_approved(s, _PagedTracker(pages), 5, run_id="r1", now=NOW)
    assert f.filed == ["W-5001"] and f.failure is None
    assert s.items["s1#L4"]["item"] == "W-5001"


@pytest.mark.parametrize("later", [
    {"content": [{"type": "text", "text": "101 items"}]},  # no structured data
    {"structuredContent": {"ok": True, "items": [], "total": 101}},  # ends early
    {"structuredContent": {"ok": True, "items": [{"id": "W-101"}], "total": 101}},  # a row without its title
    {"structuredContent": {"ok": True, "items": [], "total": 100}},  # an item left between the pages
    {"structuredContent": {"ok": True, "items": [{"id": "W-1", "title": "t1"}], "total": 101}},  # a repeated item
    {"structuredContent": {"ok": True, "items": [
        {"id": "W-101", "title": "x"}, {"id": "W-102", "title": "y"}], "total": 101}},  # past the total
])
def test_an_incomplete_title_list_files_nothing_and_keeps_the_item_approved(tmp_path, later):
    class Partial(_PagedTracker):
        created = 0

        def call(self, tool, arguments):
            if arguments["action"] == "create":
                self.created += 1
                return {"structuredContent": {"ok": True, "item": {"id": "W-900"}}}
            return super().call(tool, arguments) if arguments["offset"] == 0 else later

    pages = [[{"id": f"W-{n}", "title": f"t{n}"} for n in range(1, 101)], [{"id": "W-101", "title": "other"}]]
    s = _approved_store(tmp_path, "Document the flag")
    tr = Partial(pages)
    f = mt.file_approved(s, tr, 5, run_id="r1", now=NOW)
    assert f.failure and f.filed == [] and tr.created == 0
    assert s.items["s1#L4"]["status"] == "approved"


def test_a_repeated_page_that_fills_the_count_files_nothing(tmp_path):
    first = [{"id": f"W-{n}", "title": f"t{n}"} for n in range(1, 101)]
    s = _approved_store(tmp_path, "Document the flag")
    f = mt.file_approved(s, _PagedTracker([first, first]), 5, run_id="r1", now=NOW)
    assert f.failure and "repeated" in f.failure and s.items["s1#L4"]["status"] == "approved"


def test_a_total_that_is_a_boolean_files_nothing(tmp_path):
    class Boolean(_PagedTracker):
        def call(self, tool, arguments):
            if arguments["action"] == "create":
                return {"structuredContent": {"ok": True, "item": {"id": "W-900"}}}
            return {"structuredContent": {"ok": True, "items": [{"id": "W-1", "title": "other"}], "total": True}}

    s = _approved_store(tmp_path, "Document the flag")
    f = mt.file_approved(s, Boolean([]), 5, run_id="r1", now=NOW)
    assert f.failure and f.filed == [] and s.items["s1#L4"]["status"] == "approved"


_STEM = "Document the dry-run flag of the export script in the README and in the man page on "
_LINUX, _WINDOWS = _STEM + "Linux", _STEM + "Windows"
#: znote's list shows 80 characters of a title; ours may have 120.
_CUT = {"id": "W-7", "title": _LINUX[:79] + "…", "owner": "self-learn", "stage": "idea"}


def _two_long_ideas(tmp_path) -> mt.Store:
    return mt.Store(tmp_path / "t.json", {
        f"s{n}#L4": item(f"s{n}#L4", status="approved", when=f"2026-11-0{n}T10:00:00Z", decision={
            "file": True, "reason": "still-open", "project": "p", "title": title, "why": "w" * 30, "note": ""})
        for n, title in enumerate((_LINUX, _WINDOWS), 1)})


def test_a_cut_title_is_read_whole_to_tell_a_lost_create_from_another_idea(tmp_path):
    assert _LINUX[:79] == _WINDOWS[:79]
    s = _two_long_ideas(tmp_path)
    other = {**_CUT, "id": "W-8", "title": "Remove" + _CUT["title"][6:]}  # cannot match: never read
    tr = FakeTracker(existing={"p": [_CUT, other]}, full_titles={"W-7": _LINUX})
    f = mt.file_approved(s, tr, 5, run_id="r1", now=NOW)
    assert f.failure is None and f.filed == ["W-7", "W-900"]
    assert s.items["s1#L4"]["item"] == "W-7" and s.items["s1#L4"]["recovered"]  # not filed twice
    assert [c["title"] for c in tr.created] == [_WINDOWS]
    assert tr.titles_read == ["W-7"]  # once, though both candidates begin like it


def test_a_cut_title_that_cannot_be_read_files_nothing_until_it_can(tmp_path):
    s = _two_long_ideas(tmp_path)
    tr = FakeTracker(existing={"p": [_CUT]})
    f = mt.file_approved(s, tr, 5, run_id="r1", now=NOW)
    assert f.failure and f.filed == [] and tr.created == [] and tr.titles_read == ["W-7"]
    assert {i["status"] for i in s.items.values()} == {"approved"}
    tr.full_titles["W-7"] = _LINUX  # znote answers the next night
    assert mt.file_approved(s, tr, 5, run_id="r2", now=NOW).filed == ["W-7", "W-900"]


@pytest.mark.parametrize("reply", [
    {"ok": False, "error": {"code": "not_found", "message": "no item"}},
    {"ok": True},
    {"ok": True, "item": {"id": "W-7", "title": " "}},
    {"ok": True, "item": {"id": "W-8", "title": "Another item"}},
])
def test_a_full_title_reply_that_does_not_give_it_is_no_refusal_of_the_idea(reply):
    class Odd(Tracker):
        def call(self, tool, arguments):
            assert (tool, arguments) == ("zk_work", {"action": "get", "id": "W-7"})
            return {"structuredContent": reply}

    with pytest.raises(TrackerError) as err:
        Odd("http://127.0.0.1:9/mcp").full_title("W-7")
    assert not isinstance(err.value, TrackerRefused)
    reply = {"ok": True, "item": {"id": "W-7", "title": _LINUX}}  # control
    assert Odd("http://127.0.0.1:9/mcp").full_title("W-7") == _LINUX
