"""S-HC-B4 (health check 2026-12-07): a lesson's notes name who wrote them.

The live symptom: the `notes:` entries the nightly steward wrote on a placed
lesson ("@budget: kept. ...") and the one the weekly overseer wrote
("overseer: re-examined ...") were recorded `by: human`. `verbs.note`
received the runner's `by` for its commit trailer but never passed it to
`Record.append_note`, whose default is `human`, and the sheet runner's
`note` leg passed no `by` at all. History events and `routing.by` already
named the steward and the overseer.

Pinned here: a sheet `note` line names the sheet's runner; the single verb
names its `by`; with none given, the job or shell actor that is running;
and only with nothing set at all, `human`. `reclassify`'s automatic note
follows the same rule. Synthetic ids and texts; no model call.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from self_learn import attribution, batch, verbs
from self_learn.ledger_ops import create_record, find_record_path
from self_learn.records import Record
from support import commit_all, make_behavior, make_env
from test_steward import _dump_yaml

RID = "lrn-ab000001"


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setenv("HOME", str(tmp_path / "fake-home"))


@pytest.fixture
def home(tmp_path) -> Path:
    home = make_env(tmp_path).ledger
    create_record(home, make_behavior(record_id=RID))
    commit_all(home, f"seed {RID}")
    return home


def _notes(home: Path) -> list[dict]:
    return [dict(n) for n in Record.from_path(find_record_path(home, RID)).notes]


def _sheet(tmp_path: Path, items: list[dict]) -> batch.Sheet:
    path = tmp_path / "sheet.yaml"
    _dump_yaml(path, {"version": 1, "items": items})
    return batch.load_sheet(path)


@pytest.mark.parametrize("actor", ["steward", "overseer", "agent"])
def test_a_sheet_note_names_the_sheet_s_runner(home, tmp_path, actor):
    item = {"id": RID, "verb": "note", "append": f"an invented note by the {actor}",
            "key": f"k-{actor}"}
    result = batch.run(home, _sheet(tmp_path, [item]), no_push=True, actor=actor)
    assert [i.state for i in result.items] == ["applied"]  # positive control: it landed
    notes = _notes(home)
    assert [n["text"] for n in notes] == [item["append"]]
    assert notes[0]["by"] == actor


def test_a_person_s_sheet_note_names_the_person(home, tmp_path):
    with attribution.process("human"):
        batch.run(home, _sheet(tmp_path, [{"id": RID, "verb": "note", "append": "mine"}]),
                  no_push=True, actor="human")
    assert [n["by"] for n in _notes(home)] == ["human"]


def test_the_verb_names_its_by_then_the_running_actor_then_human(home):
    verbs.note(home, RID, append="first, an explicit by", by="overseer", no_push=True)
    with attribution.job("steward"):
        verbs.note(home, RID, append="second, inside the steward's job", no_push=True)
    with attribution.process("agent"):
        verbs.note(home, RID, append="third, an agent's shell", no_push=True)
    verbs.note(home, RID, append="fourth, a library call", no_push=True)
    assert [n["by"] for n in _notes(home)] == ["overseer", "steward", "agent", "human"]


def test_reclassify_s_own_note_names_who_ran_it(tmp_path):
    home = make_env(tmp_path).ledger
    record = make_behavior(record_id=RID)  # kind anti-pattern
    record.set_body("## Trigger\nt1.\n\n## Instruction\ni1.\n\n## Fact\nf1.")
    create_record(home, record)
    commit_all(home, f"seed {RID}")
    verbs.reclassify(home, RID, type="knowledge", by="agent", no_push=True)
    notes = _notes(home)
    assert notes and "reclassify cleared kind" in notes[-1]["text"]  # positive control
    assert notes[-1]["by"] == "agent"
