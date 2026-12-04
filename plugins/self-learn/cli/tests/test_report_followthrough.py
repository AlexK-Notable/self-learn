"""Real publication, receipt revisions, committed reads and host delivery. No model."""
from concurrent.futures import ThreadPoolExecutor
import pytest

from self_learn import answer_delivery, attention_packet, cases, gitops, inbox_page, report_impacts
from self_learn.overseer import run
from support import commit_all, make_home
from test_overseer_run import _seed_decided_case
from test_report_answer_impact import statement, write_rows


def test_revisions_commit_atomically_and_share_one_local_delivery(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    earlier = "2026-04-05"
    folder = home / "overseer"
    folder.mkdir(exist_ok=True)
    source = folder / f"{earlier}-report.md"
    source.write_text("## Questions for you\n- q-index: Keep the index?\n")
    journal = home / "user-statements.jsonl"
    first = statement(1, "Keep the printed index.", 1, answer_revision=1)
    write_rows(journal, [first])
    _, cid = _seed_decided_case(home, tmp_path)
    staged = report_impacts.staged_answers(home)
    assert len(staged) == 1 and staged[0]["exact_text"] == first["verbatim"]
    ref = {k: staged[0][k] for k in report_impacts.SOURCE_KEYS}
    ref["result"] = "kept"
    second = statement(2, "Keep the annotated copy.", 2, answer_revision=2)
    write_rows(journal, [first, second])
    commit_all(home, "answer amended")
    day = "2026-04-12"
    finding = {"case": cid, "kind": "examined", "holds": True,
               "text": "The printed index stays with the collection.", "acted_on": ref}
    findings = [finding, finding, {**finding, "acted_on": {**ref, "revision": 2}},
                {**finding, "acted_on": {**ref, "revision": 2, "answer_ref": second["id"]}},
                {**finding, "holds": False}, {**finding, "acted_on": {**ref, "source_date": day}}]
    offered = {tuple(staged[0][k] for k in report_impacts.SOURCE_KEYS)}
    checked, _, drops = run._validate_findings({"findings": findings}, (cid,), offered_receipts=offered)
    assert checked[0]["acted_on"] == ref and "acted_on" not in checked[3] and drops

    def publish(run_id, complete=True):
        record = dict(date=day, run_id=run_id, actor="overseer", findings=findings, questions={"questions": []})
        text = f"# Overseer report — {day}   run {run_id}   actor overseer   model fixture\n"
        return run._write_manifest_truth(home, record, report_text=text, complete=complete)
    def observe(run_id):
        for n, f in enumerate(findings, 1):
            cases.observe(home, cid, "examined", text=f["text"], by="overseer", reserved_id=run._observation_id(run_id, n))
    observe("aaaa1234")
    publish("aaaa1234", False)
    assert report_impacts.history(home) == []
    def inspect_before_commit(*args, **kwargs):
        assert (home / report_impacts.INDEX).is_file()
        assert answer_delivery.pending(home) == []
        raise InterruptedError("simulated process exit before publish commit")
    with monkeypatch.context() as patch:
        patch.setattr(gitops, "stage_and_commit", inspect_before_commit)
        with pytest.raises(InterruptedError):
            publish("aaaa1234")
    assert report_impacts.history(home) == []
    publish("aaaa1234")  # recovery rolls the completed intent forward
    publish("aaaa1234")
    observe("bbbb1234")
    publish("bbbb1234")
    rows = report_impacts.history(home)
    assert len(rows) == 6 and [r["first_use"] for r in rows] == [True, False, True, False, False, False]
    assert [r["edition"] for r in rows] == [1, 1, 1, 2, 2, 2]
    q = inbox_page.weekly_detail(home, earlier, {"text": source.read_text()})["questions"][0]
    assert q["receipt"]["revision"] == 2 and q["later_uses"][0]["receipt"]["exact_text"] == first["verbatim"]
    key, other = answer_delivery.pending(home)
    clients = ["a" * 32, "b" * 32]
    def claim(client):
        return answer_delivery.deliver(home, "claim", key, client)["state"]
    with ThreadPoolExecutor(2) as pool:
        states = list(pool.map(claim, clients))
    assert sorted(states) == ["busy", "claimed"]
    winner = clients[states.index("claimed")]
    loser = clients[states.index("busy")]
    assert answer_delivery.deliver(home, "ack", key, loser)["state"] == "expired"
    import time
    now = time.time()
    monkeypatch.setattr(answer_delivery.time, "time", lambda: now + 45)
    assert claim(loser) == "claimed"
    assert answer_delivery.deliver(home, "ack", key, winner)["state"] == "expired"
    for _ in range(2):
        assert answer_delivery.deliver(home, "ack", key, loser)["state"] == "seen"
    assert answer_delivery.pending(home) == [other]
    assert len(report_impacts.history(home)) == 6


def test_applied_item_requires_matching_result_and_committed_effect(tmp_path):
    ref = dict(source_date="2026-04-05", source_edition=1, question_id="q-index",
               answer_ref="stmt-00000001", revision=1, sheet="sheet-index.yaml", item=1)
    assert report_impacts.valid_reference(ref)
    assert not report_impacts.valid_reference({**ref, "revision": True})
    import json
    from self_learn import batch, execution_evidence, verbs
    from self_learn.ledger_ops import create_record
    from support import make_behavior

    home = make_home(tmp_path)
    case, lesson = "case-00000001", "lrn-00000001"
    create_record(home, make_behavior(record_id=lesson))
    case_file = tmp_path / "case.yaml"
    case_file.write_text(json.dumps(dict(
        kind="resolution", trigger="weekly", outcome="reject", records=[lesson], scope="skill:s",
        question="Keep the old index?", evidence=[{"ref": f"record:{lesson}", "quote": "pending"}],
        decision={"verb": "reject", "because": "The index was retired.", "confidence": "settled"},
        run_id="feedface",
    )))
    cases.record(home, case_file, actor="overseer", reserved_id=case)
    sheet_path = tmp_path / ref["sheet"]
    sheet_path.write_text(f"version: 1\ncase: {case}\nitems:\n- id: {lesson}\n  verb: reject\n")
    sheet = batch.load_sheet(sheet_path, home=home)
    disposition = {"n": 1, "state": "applied"}
    recipe = dict(sheet_name=ref["sheet"], sheet=sheet_path.read_text(), sheet_sha=sheet.sheet_sha,
                  sheet_digest=sheet.sheet_digest, items=[dict(n=1, id=lesson, verb="reject")],
                  dispositions=[disposition])
    record = dict(version=1, run_id="feedface", actor="overseer", cases={case: recipe}, ledger_effects=[])
    manifest = execution_evidence.manifest_path(home, record["run_id"])
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps(record))
    commit_all(home, "prepare rejection")
    assert report_impacts._result(home, record, {}, ref, "") is None
    proof = execution_evidence.ExecutionRef(record["run_id"], case, sheet.sheet_sha, sheet.sheet_digest,
                                            1, lesson, "reject", "overseer")
    verbs.reject(home, lesson, by="overseer", execution=proof, no_push=True)
    assert report_impacts._result(home, record, {}, ref, "") == dict(
        case_id=case, lesson_id=lesson, action_text="Applied reject")
    disposition["state"] = "refused"
    assert report_impacts._result(home, record, {}, ref, "") is None


def test_archive_packet_uses_the_exact_edition_and_has_no_answer_options(tmp_path):
    home = make_home(tmp_path)
    folder = home / "overseer"
    folder.mkdir(exist_ok=True)
    day = "2026-03-08"
    (folder / f"{day}-report.md").write_text("First report text.")
    (folder / f"{day}-report-2.md").write_text("Second report text.")
    (folder / "latest-report.md").write_text("Different latest report.")
    ids = []
    for edition in (1, 2):
        data = inbox_page.weekly_report(home, day, edition=None if edition == 1 else 2)
        detail = inbox_page.weekly_detail(home, day, {**data, "edition": edition if edition > 1 else None})
        item = detail["ask_item_id"]
        packet = attention_packet.build(home, item, items=[])
        assert packet["options"] == [] and packet["answer"] is None
        assert packet["evidence"][-1]["excerpt"] == data["text"]
        assert packet["pointers"][-1]["path"].endswith(f"{day}-report" + ("-2.md" if edition == 2 else ".md"))
        ids.append(item)
    assert len(set(ids)) == 2


def test_phase_b_with_receipts_teaches_the_exact_output_contract(tmp_path):
    from self_learn.overseer import formats

    prompt = run._phase_b_prompt(tmp_path, (), (), report_receipts=True)
    root = formats.write(tmp_path, "B", report_receipts=True)
    for text in (prompt, (root / "README.md").read_text()):
        assert all(word in text for word in (*report_impacts.SOURCE_KEYS, "acted_on", "result: kept", "sheet", "item"))
    assert "acted_on" in formats.closed_sets()["findings"]["entry_keys"]
