"""Check the disposable worlds through the same readers and routes used by the UI."""

import json
import os
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from self_learn import attention_answers, cases, premise_sweep, reads, reads_wire, summarise, weekly_facts
from self_learn.overseer.health import premise_facts
from self_learn_ui.app import create_app
from self_learn_ui.env import EnvConfig

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import sandbox_ui as sandbox
from sandbox_scale import seed_weekly

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX sandbox shims")


@pytest.fixture
def isolated(tmp_path):
    with patch.dict(os.environ):
        sandbox.apply_redirects(tmp_path)
        sandbox.assert_isolated(tmp_path)
        host = sandbox.build_host(tmp_path)
        yield tmp_path, host, sandbox.build_ledger(tmp_path, host)


def test_redirects_override_inherited_git_and_transcript_paths(tmp_path):
    stray = tmp_path / "outside" / "projects"
    with patch.dict(os.environ, {"GIT_DIR": str(stray), "SELF_LEARN_TRANSCRIPT_ROOTS": str(stray)}):
        sandbox.apply_redirects(tmp_path)
        assert "GIT_DIR" not in os.environ
        checks = dict(sandbox.assert_isolated(tmp_path))
        assert checks["source transcripts"] == tmp_path / "live/home/.claude/projects"
        os.environ["SELF_LEARN_TRANSCRIPT_ROOTS"] = str(stray)
        with pytest.raises(sandbox.NotIsolated, match="source transcripts"):
            sandbox.assert_isolated(tmp_path)


def public(home, verb, **args):
    result = reads.answer_without_upkeep(home, {"v": 1, "home": str(home),
                                                "read": verb, "args": args})
    assert result["ok"], result
    return result["data"]


def client(home):
    env = EnvConfig(self_learn_home=home, ui_port=7432, ui_browser=None,
                    pane_model="sandbox-model",
                    pane_engine="sdk", ui_idle_exit_seconds=0)
    app = create_app(env=env, token="sandbox-test-token", start_watcher=False)
    return TestClient(app, base_url="http://127.0.0.1:7432",
                      cookies={"slu_token": "sandbox-test-token"})


def test_the_launcher_builds_its_own_configuration(isolated):
    """The one `up` serves with, and not a copy of it made here."""
    _state, _host, home = isolated
    env = sandbox.server_env(7432)
    assert (env.self_learn_home, env.ui_port, env.ui_idle_exit_seconds) == (home, 7432, 0)


def test_analysed_approves_directly_into_dirty_target_refusal(isolated):
    state, host, home = isolated
    sandbox.prepare_world_env(state, ["analysed", "dirty-target"])
    ids = sandbox.seed_corpus(home, host, len(sandbox.CORPUS))
    sandbox.apply_worlds(state, host, home, ["analysed", "dirty-target"])
    rows = public(home, "list")
    assert rows
    assert Counter(r["destination"] for r in rows if r["proposal_fresh"]) == {
        "skill-md": 7, "claude-md": 4,
    }
    assert {r["scope"].split(":")[0] for r in rows if r["proposal_fresh"]} == {
        "user", "project", "skill",
    }
    manifest = json.loads((sandbox.live_dir(state) / "seed-manifest.json").read_text())
    assert manifest["world"] == "analysed,dirty-target"
    assert manifest["urls"]["first_pending"] == f"/record/{ids[0]}"
    pending = manifest["urls"]["dirty_target"]
    assert pending == f"/record/{ids[1]}"
    with client(home) as browser:
        page = browser.get(pending)
        assert page.status_code == 200 and "force-push" in page.text
        assert "Sandbox proposal" in page.text
        assert 'name="dest" value="skill-md"' in page.text
        arm = browser.post(f"{pending}/action/arm",
                           data={"verb": "route", "kind": "detail", "dest": "skill-md"},
                           headers={"HX-Request": "true"})
        assert arm.status_code == 200 and "action/confirm" in arm.text
        assert 'name="dest" value="skill-md"' in arm.text
        result = browser.post(
            f"{pending}/action/confirm", data={"verb": "route", "kind": "detail", "dest": "skill-md"},
            headers={"HX-Request": "true"},
        )
        assert result.status_code == 200 and 'data-verb-error="true"' in result.text
        assert "commit-drift/arm" in result.text


def test_sunday_evening_report_still_offers_its_question(isolated):
    state, _, home = isolated
    sandbox.prepare_world_env(state, ["owner-scale"])
    # The report is dated Sunday locally, but the question timestamp is Monday UTC.
    sunday = datetime.fromisoformat("2025-01-05T21:00:00-08:00")
    items, dates = seed_weekly(home, sunday, "lrn-12345678", clear=False)
    report = public(home, "weekly-report", date=dates[0], detail=True)
    question = next(q for q in report["questions"] if q["subject_id"] == "q-original-recording")
    assert question["state"] == "open", question["unavailable_reason"]
    assert question["item_id"] == items["q-original-recording"]["id"]


@pytest.fixture(params=["owner-scale", "owner-clear"])
def owner_world(isolated, request):
    state, host, home = isolated
    world = request.param
    sandbox.prepare_world_env(state, [world])
    sandbox.apply_worlds(state, host, home, [world])
    sandbox.snapshot(state)
    manifest = json.loads((sandbox.live_dir(state) / "seed-manifest.json").read_text())
    assert manifest["world"] == world
    return state, home, manifest


def test_world_reads_and_serves_the_owner_corpus(owner_world):
    state, home, manifest = owner_world
    clear = manifest["world"] == "owner-clear"
    urls = manifest["urls"]
    inbox = public(home, "attention")
    assert inbox["state"] == ("idle" if clear else "needs-you"), inbox["error"]
    assert inbox["counts"]["needs_you"] == (0 if clear else 4)
    assert inbox["counts"]["approved"] == 1
    choices = ["choice_inbox", "words_inbox", "conflict_inbox", "login_inbox"]
    assert len({urls[k] for k in choices}) == 4
    if not clear:
        assert {f"/inbox/{r['id']}" for r in inbox["items"] if r["class"] == "needs-you"} == {
            urls[k] for k in choices
        }

    report = public(home, "report")
    assert Counter(r["scope"] for r in report["buckets"]) == {"user": 1, "project": 30, "skill": 14}
    project_slugs = {r["bucket"] for r in report["buckets"] if r["scope"] == "project"}
    skill_slugs = {r["bucket"] for r in report["buckets"] if r["scope"] == "skill"}
    shared, = project_slugs & skill_slugs
    counts = {(r["scope"], r["bucket"]): r["counts"] for r in report["buckets"]}
    assert counts[("project", shared)]["routed"] == 6
    assert counts[("skill", shared)]["routed"] == 4
    assert counts[("user", "user")]["routed"] == 81
    assert sum((Counter(v) for v in counts.values()), Counter()) == {
        "routed": 230, "pending": 14, "deferred": 20, "superseded": 62, "rejected": 2,
    }
    assert report["graduated"] == 60

    def record_at(key):
        return public(home, "record", record_id=urls[key].split("/")[-1], queue=False)["record"]

    def directory_rows(verb, **args):
        first = public(home, verb, **args)
        assert first["next_cursor"]
        second = public(home, verb, cursor=first["next_cursor"], **args)
        assert second["next_cursor"] is None
        return first["rows"] + second["rows"]

    library = {r["id"]: r for r in directory_rows("library", view="place")}
    effects = {r["lesson_id"]: r for r in directory_rows(
        "decisions", day="all", kind="decided.always-loaded")}
    for label, origin, revision in (("legacy_title", "fallback", 0), ("model_title", "model", 1),
                                    ("owner_title", "owner", 1)):
        record = record_at(label)
        assert record["title_origin"] == origin and record["title_revision"] == revision
        ref = next(r for r in report["routed_live"] if r["id"] == record["id"])
        fields = {k: record[k] for k in ("display_title", "title_origin", "title_revision")}
        assert all(ref[k] == library[record["id"]][k] == v for k, v in fields.items())
        if record["id"] in effects:
            assert effects[record["id"]]["lesson_title"] == fields
    assert {r["lesson_title"]["title_origin"] for r in effects.values() if r["lesson_title"]} == {
        "fallback", "model", "owner",
    }
    report_detail = public(home, "weekly-report", date=manifest["report_dates"][0], detail=True)
    model = record_at("model_title")
    lesson_ref = next(r for section in report_detail["sections"] for r in section["refs"]
                      if r["id"] == model["id"])
    assert lesson_ref["display_title"] == model["display_title"] and lesson_ref["title_origin"] == "model"
    assert record_at("deferred")["status"] == "deferred"
    assert record_at("rejected")["status"] == "rejected"
    assert record_at("retired")["superseded_by"].startswith("covered_by:claude-md:")
    assert record_at("replaced")["superseded_by"] in {r["id"] for r in report["routed_live"]}
    active = {r["id"] for r in report["routed_live"]}
    assert len(active) == 230
    assert len({r["id"] for r in report["recurrence_suspects"]} & active) == 18
    follow_up, = report["open_followups"]
    assert follow_up["action"] == "Check the paper proof"
    assert report["series"]["error"] is None
    today = date.fromisoformat(manifest["today"])
    week = report["series"]["rows"][-7:]
    assert [date.fromisoformat(r["date"]) for r in week] == [
        today - timedelta(days=d) for d in range(6, -1, -1)
    ]
    assert sum(week[0]["decided"].values()) == 0
    assert sum(week[-1]["decided"].values()) == 72  # one manifest member has no case file
    measurements = premise_sweep.read_history(premise_sweep.default_cache_dir(home))
    assert Counter(premise_sweep.judge_placement(rows).verdict for rows in measurements.values()) == {
        "holds": 28, "moved": 2, "unavailable": 1,
    }
    health_facts = premise_facts(home)
    assert health_facts["sweep"]["last_status"] == "ok"
    assert len(health_facts["failing_placements"]) == 2 and health_facts["unmeasurable_placements"] == 1

    decided = [r for r in inbox["items"] if r["class"] == "decided"
               and (today - datetime.fromisoformat(r["updated_at"]).astimezone().date()).days < 21]
    assert len(decided) == 101
    item_id = urls["nightly_compat"].split("/")[-1]
    packet = public(home, "packet", item_id=item_id)
    night = packet["run"]
    assert sum(night["counts"].values()) + night["other"] == 73
    assert night["counts"]["refused"] == night["other"] == 1
    assert night["omitted"] > 0
    assert manifest["case_id"] not in {r["case"] for r in night["decisions"]}
    case = cases.show(home, manifest["case_id"], evidence_only=False)
    assert "signed handover sheet" in case.sections["Decision"]
    sought = public(home, "nightly-run", run_id=manifest["run_id"], case_id=manifest["case_id"])
    case_row = next(r for r in sought["rows"] if r["case_id"] == manifest["case_id"])
    lesson = public(home, "record", record_id=case_row["lesson_ids"][0], queue=False)["record"]
    assert (case_row["display_title"], case_row["title_origin"]) == (lesson["display_title"], lesson["title_origin"])
    assert public(home, "case-reason", case_id=manifest["case_id"])["outcome"] == case.frontmatter["outcome"]
    with pytest.raises(cases.CaseError, match="no such case"):
        cases.show(home, urls["missing_case"].split("/")[-1])

    latest = public(home, "weekly-report")
    dated = public(home, "weekly-report", date=manifest["report_dates"][0])
    assert latest == dated and latest["error"] is None
    assert len(latest["dates"]) == 12 and all(date.fromisoformat(d).weekday() == 6 for d in latest["dates"])
    prior = public(home, "weekly-report", date=manifest["report_dates"][1])
    assert "signed shelf list" in summarise.scheduled_in_short(prior["text"])
    assert summarise.scheduled_in_short(latest["text"]) is None
    heading = weekly_facts.parse_heading(latest["text"])
    assert weekly_facts.run_facts(home, heading["run"])["examined"] == 1
    states = weekly_facts.question_states(home, [
        "q-original-recording", "q-proof-owner", "q-older-transcript", "q-closed-catalog",
    ])
    assert states["q-original-recording"]["state"] == ("answered" if clear else "open")
    assert states["q-proof-owner"]["state"] == ("answered" if clear else "open")
    assert states["q-older-transcript"]["answer"] == "File the transcript beside the original intake register."
    assert states["q-closed-catalog"]["state"] == "closed"
    qid = urls["choice_inbox"].split("/")[-1]
    choice_page = public(home, "inbox-item", item_id=qid, rows=True, packet=True, answered=True)
    assert sum(row.get("role") in ("user", "agent") for row in choice_page["rows"]) >= 40
    if not clear:
        assert len(choice_page["packet"]["plan"]["steps"]) == 30
    config = {row["name"]: row for row in public(home, "config")}
    assert config["worker.coalesce_secs"]["value"] == 75
    assert config["worker.coalesce_secs"]["tier"] == "A"
    assert config["worker.autokick"]["tier"] == "C"
    assert config["serve.tick_secs"]["source"] == "default"

    # Read parity on the short-lived listener, followed by real UI command fallback.
    listener = reads.start(home)
    assert listener is not None
    try:
        got = reads_wire.ask(home, "weekly-report")
        assert got is not None and got.error is None and got.data == latest
    finally:
        listener.close()
    assert reads_wire.ask(home, "weekly-report") is None

    with client(home) as browser:
        for key, words in {
            "today": "Check the paper proof", "inbox": "Inbox", "global": "user",
            "pending": "About to update", "resolved": "site_id",
            "nightly_compat": "73 decisions", "latest": "paper proof",
            "prior": "paper proof", "health": "Health", "settings": "Settings",
        }.items():
            page = browser.get(urlsplit(urls[key]).path)
            assert page.status_code == 200 and words in page.text, key
        health = browser.get("/report/body")
        assert health.status_code == 200 and "230" in health.text

    token = sandbox.live_dir(state) / "runtime" / "self-learn" / "ui-token"
    token.parent.mkdir(parents=True)
    token.write_text("sandbox-test-token")
    if not clear:
        def binding(item_id=qid, subject="q-original-recording"):
            report = public(home, "weekly-report", date=manifest["report_dates"][0], detail=True)
            published = next(q for q in report["questions"] if q["subject_id"] == subject)
            opened = public(home, "inbox-item", item_id=item_id, answered=True, report_question=True)
            assert opened["report_question"] == published
            return published

        question = binding()
        assert question["item_id"] == qid and question["state"] == "open"
        guards = dict(expected_revision=question["revision"], question_version=question["question_version"],
                      submission_token="sandbox-choice-submission")
        first = attention_answers.answer(home, qid, option="opt-no", launch=False, **guards)
        replay = attention_answers.answer(home, qid, option="opt-no", launch=False, **guards)
        assert binding()["receipt"] == first.receipt == replay.receipt
        assert public(home, "attention")["counts"]["needs_you"] == 3

        words_id = urls["words_inbox"].split("/")[-1]
        with client(home) as browser:
            for rev, (instance, words) in enumerate((
                ("qa-proof", "Retain the signed proof."),
                ("ws-answer", "Retain the proof with the intake register."),
            ), start=1):
                current = binding(words_id, "q-proof-owner")
                reply = browser.post(urls["words_inbox"] + "/answer", headers={"HX-Request": "true"}, data={
                    "instance_id": instance, "intent": "words", "text": words,
                    "subject_id": current["subject_id"], "report_id": current["report_id"],
                    "expected_revision": current["revision"], "question_version": current["question_version"],
                    "submission_token": f"sandbox-typed-submission-{rev}",
                })
                assert reply.status_code == 200 and f"Revision {rev}" in reply.text and words in reply.text
                receipt = binding(words_id, "q-proof-owner")["receipt"]
                assert (receipt["revision"], receipt["origin"], receipt["exact_text"]) == (rev, "typed", words)
        assert public(home, "attention")["counts"]["needs_you"] == 2
    latest_file = home / "overseer" / "latest-report.md"
    latest_file.write_text("Disposable edit before reset.")
    assert public(home, "weekly-report")["text"] != latest["text"]
    sandbox.restore(state)
    assert token.read_text() == "sandbox-test-token"
    assert public(home, "weekly-report") == latest
    restored = public(home, "inbox-item", item_id=qid, rows=True, packet=True, answered=True)
    assert restored["rows"] == choice_page["rows"]
    assert public(home, "attention")["counts"] == inbox["counts"]
