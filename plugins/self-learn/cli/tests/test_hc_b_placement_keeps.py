"""S-241 / S-242 (health check 2026-12-07): a kept placement holds.

The live symptoms, read from the ledger's run records and cases:

* B1 (`@canon`): the steward compared a placed lesson with text the user
  wrote by hand and kept it (outcome `no-action`, a note). The decision was
  remembered only as a decided input version; the daily sweep went on
  deriving the same failing `@canon` fact, so the overseer's packet listed
  the kept pair as a failing placement every week, and any later move of
  another placement premise of the lesson would carry the pair back to the
  steward inside a new combined input.
* B2 (`@budget`): lrn-fefa56c1 was kept over the word budget on 11-30
  (case-8f64d5bc) and asked again on 12-03 (case-b4b4b1c3) with nothing
  changed: the failing value carried the calendar month, so 2026-12 was a
  new input version (live run records: the same "1664 of 1500 words; this
  line 88 words, rank 17 of 18" both times, value hashes differing).

Pinned here: a keep is read from the committed steward run records (the
structured `marks` new movers carry, and the words older ones carry); a
kept fact holds while nothing it was kept on changed, and fails again with
a new value when either side changes; `@budget`'s value no longer moves
with the month; a kept pair is not a failing placement for the overseer
nor a mover for the steward; the overseer is handed a kept budget line
once. Through a real steward run (fake session) the keep the run records
is the one the next sweep reads. Synthetic ids and texts; no model call.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from self_learn import (
    always_budget,
    ledger_ops,
    placement_keeps,
    premise_sweep,
    premises,
    steward,
    steward_inputs,
    telemetry,
    verbs,
)
from self_learn.always_budget import Line
from self_learn.invocation.contract import Outcome
from self_learn.ledger import Bucket
from self_learn.overseer import health
from self_learn.placement_keeps import Keep
from support import commit_all, make_behavior, make_env, proposal_dict
from test_steward import _configure_steward, _dump_yaml, _stage_dir

A = "lrn-ab100001"
B = "lrn-ab100002"
CHANGE = "c0de0000c0de"
OTHER_CHANGE = "9c0ffee00d11"
BODY = "## Trigger\nAbout to do an invented thing.\n\n## Instruction\nDo it the invented way.\n"
KEPT_AT = "2026-11-30T12:00:42Z"
PLACED = "2026-11-14T22:41:23Z"


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setenv("HOME", str(tmp_path / "fake-home"))
    monkeypatch.setenv("SELF_LEARN_EMBED_PROVIDER", "none")
    monkeypatch.setenv("SELF_LEARN_ACTOR", "testhost")


def _canon_fact(rid: str = A, change: str = CHANGE, body: str = BODY) -> premise_sweep._Fact:
    return premise_sweep._Fact(
        rid, "@canon", "failing", f"canon:{change}",
        f"CLAUDE.md change:{change} first seen 2026-11-16",
        "text the user wrote by hand in CLAUDE.md resembles this lesson (match 0.28)",
        marks=placement_keeps.canon_marks(change, body),
    )


def _budget_fact(rid: str = A, *, total: int = 1664, words: int = 88, budget: int = 1500,
                 line: str = "- an invented line *(lrn-ab100001)*", placed: str = PLACED,
                 today: date = date(2026, 12, 3)) -> premise_sweep._Fact:
    return premise_sweep._Fact(
        rid, "@budget", "failing", always_budget.failing_value(budget, today),
        f"{total} of {budget} words; this line {words} words, rank 17 of 18", "detail",
        marks=placement_keeps.budget_marks(
            budget=budget, total=total, words=words, line=line, placed=placed,
        ),
    )


def _keep(fact: premise_sweep._Fact, case: str = "case-aaaa0001", at: str = KEPT_AT) -> Keep:
    return Keep(fact.record_id, fact.premise_id, case, at, dict(fact.marks or {}))


def _found(*keeps: Keep) -> dict:
    out: dict = {}
    for keep in keeps:
        out.setdefault((keep.record_id, keep.premise_id), []).append(keep)
    return out


# ------------------------------------------------- 1. @canon (B1)


def test_a_kept_canon_pair_holds_until_either_side_changes(tmp_path):
    fact = _canon_fact()
    found = _found(_keep(fact))
    (kept,) = premise_sweep._apply_keeps(tmp_path, [fact], found=found)
    assert (kept.state, kept.value) == ("holds", "kept:case-aaaa0001")
    assert "kept by case-aaaa0001" in kept.shown
    # the lesson's text changed: asked again, with a value never decided
    (rewritten,) = premise_sweep._apply_keeps(tmp_path, [_canon_fact(body=BODY + "More.\n")], found=found)
    assert rewritten.state == "failing" and rewritten.value == f"canon:{CHANGE}:after:case-aaaa0001"
    assert "the lesson's text changed" in rewritten.detail
    # a different hand-written change: asked again
    (new_text,) = premise_sweep._apply_keeps(tmp_path, [_canon_fact(change=OTHER_CHANGE)], found=found)
    assert new_text.state == "failing" and "different change" in new_text.detail
    # control: no keep at all leaves the fact exactly as derived
    assert premise_sweep._apply_keeps(tmp_path, [fact], found={}) == [fact]
    # an older keep of the first change still covers it after a newer keep of another
    later = _keep(_canon_fact(change=OTHER_CHANGE), case="case-aaaa0002", at="2026-12-04T12:00:00Z")
    (still,) = premise_sweep._apply_keeps(tmp_path, [fact], found=_found(_keep(fact), later))
    assert still.state == "holds"


def _manifest(rid: str, mover: dict, *, outcome: str = "no-action", state: str = "applied",
              kind: str = "premise-moved", at: str = KEPT_AT, case: str = "case-aaaa0001") -> dict:
    """A committed steward run record in the live shape (`cases/runs/run-*.json`)."""
    version = "premise:0123456789ab"
    row = {"record": rid, "kind": kind, "version": version, "moved": [mover]}
    return {
        "actor": "steward", "started_at": at, "inputs": [row],
        "cases": {case: {"case": f"kind: reconsider\noutcome: {outcome}\nrecords:\n- {rid}\n"}},
        "packets": [{
            "inputs": [row],
            "dispositions": {rid: {"case": case, "input_version": version, "state": state}},
        }],
    }


def _legacy_canon_mover() -> dict:
    """A mover as run records before S-241 carry it: no `marks`."""
    return {
        "source": "placement", "premise": "@canon", "basis": "routed:2026-11-30T12:05:54Z",
        "now": f"CLAUDE.md change:{CHANGE} first seen 2026-11-16", "value_sha": "00aa11bb",
    }


def test_a_keep_is_read_from_the_committed_run_records_old_and_new(tmp_path):
    found = placement_keeps.keeps(tmp_path, manifests=[_manifest(A, _legacy_canon_mover())])
    (keep,) = found[(A, "@canon")]
    assert (keep.case, keep.at, keep.marks) == ("case-aaaa0001", KEPT_AT, {"change": CHANGE})
    # an older record cannot tell the lesson's text: taken as unchanged
    (kept,) = premise_sweep._apply_keeps(tmp_path, [_canon_fact()], found=found)
    assert kept.state == "holds"
    # a new mover carries its marks, and they are what is compared
    marked = {**_legacy_canon_mover(), "marks": placement_keeps.canon_marks(CHANGE, BODY)}
    (keep,) = placement_keeps.keeps(tmp_path, manifests=[_manifest(A, marked)])[(A, "@canon")]
    assert keep.marks == placement_keeps.canon_marks(CHANGE, BODY)
    # controls: a park, a refusal, a rewrite and a lesson input keep nothing
    for manifest in (
        _manifest(A, marked, state="parked"),
        _manifest(A, marked, state="refused"),
        _manifest(A, marked, outcome="replaced"),
        _manifest(A, marked, outcome="retire"),
        _manifest(A, marked, kind="lesson"),
        {**_manifest(A, marked), "packets": []},
    ):
        assert placement_keeps.keeps(tmp_path, manifests=[manifest]) == {}, manifest
    # a written premise's mover is not a content premise
    written = {"source": "premise", "premise": "p1"}
    assert placement_keeps.keeps(tmp_path, manifests=[_manifest(A, written)]) == {}


# ------------------------------------------------- 2. @budget (B2)


def test_the_budget_value_no_longer_moves_with_the_month():
    assert always_budget.failing_value(1500, date(2026, 11, 30)) == always_budget.failing_value(
        1500, date(2026, 12, 3)
    )
    assert always_budget.failing_value(1400) != always_budget.failing_value(1500)  # control


def test_the_fefa56c1_shape_a_line_kept_on_the_30th_is_not_asked_on_the_3rd(tmp_path):
    """The live pair, from its run records' own words: kept at 1664 of 1500
    words, 88 words, rank 17 of 18; three days later the same numbers."""
    legacy = {
        "source": "placement", "premise": "@budget", "basis": f"routed:{PLACED}",
        "now": "1664 of 1500 words; this line 88 words, rank 17 of 18",
        "value_sha": "00cc22dd",
    }
    found = placement_keeps.keeps(tmp_path, manifests=[_manifest(A, legacy)])
    assert found[(A, "@budget")][0].marks == {
        "total": "1664", "budget": "1500", "words": "88", "placed": PLACED,
    }
    nov = _budget_fact(today=date(2026, 11, 30))
    dec = _budget_fact(today=date(2026, 12, 3))
    assert nov.value == dec.value  # the month is gone from the value
    (kept,) = premise_sweep._apply_keeps(tmp_path, [dec], found=found)
    assert kept.state == "holds" and kept.value == "kept:case-aaaa0001"
    assert "1664 words" in kept.detail
    # the file shrank: still kept
    (shrunk,) = premise_sweep._apply_keeps(tmp_path, [_budget_fact(total=1590)], found=found)
    assert shrunk.state == "holds"
    # asked again when something it was kept on changed
    for changed, words in (
        (_budget_fact(total=1700), "grew from 1664 to 1700"),
        (_budget_fact(budget=1400), "budget changed"),
        (_budget_fact(placed="2026-12-01T00:00:00Z"), "placed again"),
        (_budget_fact(words=60), "its line changed"),
    ):
        (again,) = premise_sweep._apply_keeps(tmp_path, [changed], found=found)
        assert again.state == "failing", words
        assert again.value.endswith(":after:case-aaaa0001")
        assert words in again.detail


def test_a_new_keep_carries_the_line_s_text_and_only_the_newest_budget_keep_counts(tmp_path):
    fact = _budget_fact()
    older = _keep(_budget_fact(total=2000), case="case-aaaa0001", at="2026-11-01T00:00:00Z")
    newer = _keep(fact, case="case-aaaa0002", at="2026-12-01T00:00:00Z")
    (kept,) = premise_sweep._apply_keeps(tmp_path, [fact], found=_found(older, newer))
    assert kept.value == "kept:case-aaaa0002"
    # the same word count with other words on the line: asked again
    (reworded,) = premise_sweep._apply_keeps(
        tmp_path, [_budget_fact(line="- other invented words *(lrn-ab100001)*")],
        found=_found(older, newer),
    )
    assert reworded.state == "failing" and "its line changed" in reworded.detail
    # the ratchet is the newest keep's count, not the older, larger one
    (grown,) = premise_sweep._apply_keeps(
        tmp_path, [_budget_fact(total=1800)], found=_found(older, newer)
    )
    assert grown.state == "failing"


def test_the_sweep_s_budget_fact_carries_its_marks(tmp_path, monkeypatch):
    claude = tmp_path / "claude"
    monkeypatch.setattr(always_budget, "budget_words", lambda home: 150)
    monkeypatch.setattr(
        always_budget, "user_lines",
        lambda home, text, records, now=None, events=None: [
            Line(rid, words, placed_at=datetime(2026, 9, 1, tzinfo=timezone.utc))
            for rid, words in always_budget.entry_words(text).items()
        ],
    )
    record = SimpleNamespace(id=B, recurrences=[], routing={
        "destination": "claude-md", "variant": None, "routed_at": PLACED})
    text = "- " + " ".join(["word"] * 198) + f" *({B})*\n"
    regions = [premise_sweep._Region(record, claude / "CLAUDE.md", "clean", text.encode(), None)]
    (fact,) = premise_sweep._budget_facts(
        tmp_path / "ledger", [(Bucket(tmp_path / "user", "user", "user"), record)],
        regions, claude, "2026-12-03T12:00:00Z",
    )
    assert fact.state == "failing" and fact.value == "over:150"
    assert fact.marks == placement_keeps.budget_marks(
        budget=150, total=200, words=200, line=text.strip(), placed=PLACED,
    )
    row = premise_sweep._fact_row(fact, "2026-12-03T12:00:00Z")
    assert row["marks"] == dict(fact.marks)
    assert text.strip() not in str(row)  # only hashes and counts travel


def test_the_overseer_is_handed_a_kept_budget_line_once(tmp_path):
    legacy = {
        "source": "placement", "premise": "@budget", "basis": f"routed:{PLACED}",
        "now": "1664 of 1500 words; this line 88 words, rank 17 of 18",
    }
    manifests = [
        _manifest(A, legacy, at="2026-11-30T12:00:00Z", case="case-aaaa0001"),
        _manifest(B, {**legacy}, at="2026-12-03T12:00:00Z", case="case-aaaa0002"),
    ]
    got = placement_keeps.kept_since(tmp_path, "2026-12-01T00:00:00Z", manifests=manifests)
    assert [(k.record_id, k.case) for k in got] == [(B, "case-aaaa0002")]
    every = placement_keeps.kept_since(tmp_path, "", manifests=manifests)
    assert [k.record_id for k in every] == [A, B]  # control: both are keeps


# ------------------------------------ 3. the readers: overseer and steward


def _routed(home: Path, rid: str) -> None:
    ledger_ops.create_record(home, make_behavior(record_id=rid, scope="skill:s"))
    ledger_ops.write_proposal(home, rid, proposal_dict(scope="skill:s"))
    commit_all(home, f"seed {rid}")
    verbs.route(home, rid, dest="skill-md", no_push=True)
    telemetry.flush(home, push=False)


def _rows(fact: premise_sweep._Fact, *days: int) -> list[dict]:
    return [premise_sweep._fact_row(fact, f"2026-12-0{d}T12:00:00Z") for d in days]


def _store(home: Path, history: dict) -> Path:
    cache = premise_sweep.default_cache_dir(home)
    premise_sweep._store_history(cache, history)
    return cache


def test_a_kept_pair_is_not_a_failing_placement_nor_a_mover(tmp_path, monkeypatch):
    home = make_env(tmp_path).ledger
    monkeypatch.setattr(verbs, "_now_iso", lambda: "2026-11-30T12:00:00Z")
    _routed(home, A)
    fact = _canon_fact()
    (kept,) = premise_sweep._apply_keeps(home, [fact], found=_found(_keep(fact)))
    # positive control: the same rows failing ARE a failing placement and a mover
    cache = _store(home, {(A, "@canon"): _rows(fact, 1, 2)})
    failure, = health.premise_facts(home, cache_dir=cache)["failing_placements"]
    assert failure["placement"] == f"{A}@canon"
    assert A in steward_inputs.placement_moves(home)
    # after the keep: the next two sweeps say it holds
    cache = _store(home, {(A, "@canon"): _rows(fact, 1, 2) + _rows(kept, 3, 4)})
    facts = health.premise_facts(home, cache_dir=cache)
    assert facts["state"] == "ok" and facts["failing_placements"] == []
    assert A not in steward_inputs.placement_moves(home)
    reading = premise_sweep.judge_placement(_rows(kept, 3, 4))
    assert reading.verdict == premises.VERDICT_HOLDS


# ------------------------------------------- 4. through a real steward run


def test_the_keep_a_steward_run_records_is_the_one_the_next_sweep_reads(tmp_path, monkeypatch):
    home = make_env(tmp_path).ledger
    _routed(home, A)
    body = ledger_ops.read_record_or_refuse(ledger_ops.find_record_path(home, A)).body
    fact = _canon_fact(body=str(body))
    now = datetime.now(timezone.utc)
    stamps = [(now - timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%SZ") for d in (2, 1)]
    _store(home, {(A, "@canon"): [premise_sweep._fact_row(fact, at) for at in stamps]})
    _configure_steward(home)
    seen: list[str] = []

    def fake(spec):
        seen.append(spec.prompt)
        stage = _stage_dir(spec)
        for rid in re.findall(r"^### brief: (lrn-[0-9a-f]{8})$", spec.prompt, re.M):
            _dump_yaml(stage / "cases" / f"{rid}.yaml", {
                "kind": "resolution", "trigger": "nightly", "outcome": "no-action",
                "records": [rid], "scope": "skill:s",
                "question": "does the user's hand-written text cover this lesson?",
                "evidence": [{"ref": "transcript:fake#L1", "quote": "status: pending"}],
                "decision": {"verb": "note", "because": "the words overlap; the rule differs",
                             "confidence": "settled"},
                "dependencies": {"statements": [], "user_model": [], "conditions": [],
                                 "capabilities": []},
            })
            _dump_yaml(stage / "sheets" / f"{rid}.yaml", {
                "version": 1, "case": "$CASE_ID",
                "items": [{"id": rid, "verb": "note", "key": "canon-kept",
                           "append": "@canon: kept; the hand-written text does not cover it"}],
            })
        return Outcome(ok=True, rc=0, stdout="", detail="", failure=None)

    monkeypatch.setattr(steward.invocation, "write_session", fake)
    result = steward.run(home)
    assert result.status == "applied", result
    assert len(seen) == 1 and "[input] premise-moved" in seen[0]  # positive control
    (keep,) = placement_keeps.keeps(home)[(A, "@canon")]
    assert keep.marks == dict(fact.marks or {})  # the structured marks rode the run record
    # the next sweep: the kept pair holds, read from the committed run records
    (after,) = premise_sweep._apply_keeps(home, [fact])
    assert after.state == "holds" and after.value == f"kept:{keep.case}"
    # the steward's note names the steward (S-244)
    notes = ledger_ops.read_record_or_refuse(ledger_ops.find_record_path(home, A)).notes
    assert [n["by"] for n in notes] == ["steward"]
