"""Completing approved work beside an uncommitted outcome row (review B m8,
2026-12-04).

`attention/outcomes.jsonl` with any uncommitted change used to refuse every
completion of every item, until someone committed the file by hand. Now an
uncommitted change made only of whole outcome rows for OTHER items is
committed together with the new row; one for the same item still refuses;
a change that is not rows (a hand edit) is waited on a few times, then
refused with what to do.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from self_learn import attention_answers as answers
from support import git, make_home
from test_attention_answers import _approved, _iso, person, shims  # noqa: F401 -- fixtures


def _legacy_row(item: str, rid: str = "out-0f0f0f0f") -> str:
    row = {"id": rid, "at": _iso(), "item": item, "subject": "q-other", "result": "done",
           "note": "finished elsewhere", "session": "theirs", "by": "agent"}
    return json.dumps(row, sort_keys=True) + "\n"


def test_another_items_uncommitted_row_is_committed_with_the_new_one(tmp_path):
    home = make_home(tmp_path)
    item = _approved(home, tmp_path)
    answers.claim(home, item, "ours")
    path = answers.outcomes_path(home)
    path.parent.mkdir(exist_ok=True)
    other = _legacy_row("att-00000000aaaa")
    path.write_text(other)  # an older writer's receipt, never committed
    receipt = answers.done(home, item, session="ours", note="finished")
    rows = [json.loads(r) for r in git(home, "show", "HEAD:attention/outcomes.jsonl").stdout.splitlines()]
    assert [r["id"] for r in rows] == ["out-0f0f0f0f", receipt]
    assert git(home, "status", "--porcelain", "--", "attention/outcomes.jsonl").stdout == ""


def test_an_uncommitted_row_for_the_same_item_still_refuses(tmp_path):
    home = make_home(tmp_path)
    item = _approved(home, tmp_path)
    answers.claim(home, item, "ours")
    path = answers.outcomes_path(home)
    path.parent.mkdir(exist_ok=True)
    path.write_text(_legacy_row(item))
    with pytest.raises(answers.AnswerError) as refused:
        answers.done(home, item, session="ours", note="finished")
    assert "this item" in str(refused.value)


def test_a_hand_edit_is_waited_on_a_bounded_number_of_times(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    item = _approved(home, tmp_path)
    answers.claim(home, item, "ours")
    path = answers.outcomes_path(home)
    path.parent.mkdir(exist_ok=True)
    path.write_text("unrelated edit\n")
    waits: list[float] = []
    clock = SimpleNamespace(**vars(answers.time))  # a copy: subprocess waits on the real one
    monkeypatch.setattr(answers, "time", clock)
    clock.sleep = waits.append
    with pytest.raises(answers.AnswerError) as refused:
        answers.done(home, item, session="ours", note="finished")
    assert len(waits) == answers.OUTCOME_DIRTY_RETRIES
    assert "commit or undo" in str(refused.value)

    def cleared(seconds):  # the edit is undone while the writer waits
        waits.append(seconds)
        path.unlink()

    clock.sleep = cleared
    waits.clear()
    receipt = answers.done(home, item, session="ours", note="finished")
    assert len(waits) == 1 and receipt.startswith("out-")
