"""What a job or a second click may not end (S-NEXT-model-guards).

What would hurt: a conclusion in the person's own words, or one they have open
in a draft, that a job folds into another; or an old answer to a case that is
carried out again after they said otherwise."""

from __future__ import annotations

import json

import pytest

from self_learn import execution_evidence, steward, user_model
from self_learn.overseer import run as overseer_run
from self_learn.portrait import challenge, discuss, distil, page
from support import commit_all
from test_portrait import home, model, seed  # noqa: F401  (home is a fixture)
from test_portrait_challenge import case, confirmed, later, night  # noqa: F401  (confirmed is a fixture)
from test_portrait_fit import add, held
from test_portrait_misses_guards import draft

#: The two ways an update can say that one conclusion goes into another.
SPELLINGS = [lambda into: {"consolidated_into": into}, lambda into: {"changed_condition": f"consolidated-into:{into}"},
             lambda into: {"contrary": f" consolidated-into:{into}"}, lambda into: {"consolidated_into": f"{into} "},
             lambda into: {"changed_condition": f"consolidated-into: {into}"}]
IDS = ["its own field", "as a changed condition", "as contrary evidence", "a space after it", "a space before it"]


@pytest.mark.parametrize("by", ["overseer", "steward"])
@pytest.mark.parametrize("spelled", SPELLINGS, ids=IDS)
def test_no_job_folds_a_line_they_have_in_a_draft_into_another(home, by, spelled):  # noqa: F811
    mine, other = (user_model.add_entry(home, container="C", title=title, because="x", source="system-reading", ref="x", statements=["stmt-1"], by="steward")
                   for title in ("You sew", "You bind"))
    draft(home, mine, days=30)  # however old it is
    with pytest.raises(user_model.UserModelError, match="open draft"):
        user_model.lapse_entry(home, mine, by=by, **spelled(other))
    assert held(home, mine)["status"] == "CURRENT"
    user_model.lapse_entry(home, other, by=by, **spelled(mine))  # what nobody has open goes as before
    assert held(home, other)["changed_condition"] == f"consolidated-into:{mine}"


@pytest.mark.parametrize("by", ["overseer", "steward"])
@pytest.mark.parametrize("why", ["changed_condition", "contrary"])
def test_no_job_ends_a_line_they_have_in_a_draft_for_a_reason_either(home, by, why):  # noqa: F811
    mine = user_model.add_entry(home, container="C", title="You sew", because="x", source="system-reading", ref="x", statements=["stmt-1"], by="steward")
    draft(home, mine, days=30)
    with pytest.raises(user_model.UserModelError, match="open draft"):
        user_model.lapse_entry(home, mine, by=by, **{why: "They glue every book now."})
    assert held(home, mine)["status"] == "CURRENT"
    (disc,) = [d["id"] for d in page.data(home)["discussions"]]
    discuss.clear(home, disc)  # they let the draft go
    user_model.lapse_entry(home, mine, by=by, **{why: "They glue every book now."})
    assert held(home, mine)["status"] == "LAPSED"


@pytest.mark.parametrize("spelled", SPELLINGS, ids=IDS)
def test_a_put_back_does_not_end_what_another_line_went_into(home, spelled):  # noqa: F811
    """The free spelling left ``rewrote`` standing, so the put-back took the other line with it."""
    a, b = seed(home, 2)
    old, new, other = add(home, a, title="You sew"), add(home, a, title="You sew by hand"), add(home, b, title="You tape")

    def reworded(containers):
        user_model.lapsed(user_model._find(containers, old)[1], f"consolidated-into:{new}")
        user_model._find(containers, new)[1]["rewrote"] = old

    user_model.revise(home, reworded, by="distiller", message="seed")
    user_model.lapse_entry(home, other, by="overseer", **spelled(new))
    page.restore(home, old)
    assert held(home, new)["status"] == held(home, old)["status"] == "CURRENT"


@pytest.mark.parametrize("another", [True, False])
def test_a_put_back_reads_older_records_for_what_went_in(home, another):  # noqa: F811
    """A line folded into the newer one before that cleared ``rewrote``. Without such a line the newer one ends."""
    a, b = seed(home, 2)
    old, new, other = add(home, a, title="You sew"), add(home, a, title="You sew by hand"), add(home, b, title="You tape")

    def as_it_was(containers):
        user_model.lapsed(user_model._find(containers, old)[1], f"consolidated-into:{new}")
        user_model._find(containers, new)[1]["rewrote"] = old
        user_model.lapsed(user_model._find(containers, other)[1], f"consolidated-into:{new}" if another else "You stopped.")

    user_model.revise(home, as_it_was, by="distiller", message="seed")
    said = page.restore(home, old)["message"]
    assert held(home, old)["status"] == "CURRENT"
    assert (held(home, new)["status"], "still stands" in said) == (("CURRENT", True) if another else ("LAPSED", False))


@pytest.mark.parametrize("writer", ["steward", "agent", None])
@pytest.mark.parametrize("by", ["overseer", "steward"])
@pytest.mark.parametrize("spelled", SPELLINGS, ids=IDS)
def test_no_job_folds_their_own_words_into_another_whoever_wrote_them_down(home, by, writer, spelled):  # noqa: F811
    own = user_model.add_entry(home, container="A", title="I sew every book", because="they said so", source="own-words", ref="stmt-1",
                               recorded_by=writer, by="steward")
    other = add(home, *seed(home, 1), title="You bind")
    with pytest.raises(user_model.UserModelError, match="own words"):
        user_model.lapse_entry(home, own, by=by, **spelled(other))
    assert held(home, own)["status"] == "CURRENT"
    user_model.lapse_entry(home, own, by=by, contrary="They glue every book now.")  # a reason of its own, as §3a.4 allows
    assert held(home, own)["status"] == "LAPSED"


@pytest.fixture
def reopened(confirmed, monkeypatch):  # noqa: F811
    """They said a line was not them, and a case brought it back in other words: the ledger, the case, that line."""
    home, entry = confirmed  # noqa: F811
    page.answer(home, entry, verdict="not-me")
    model(monkeypatch, night(None, case(entry, later(home, 6, 50))), {"verdict": "changes", "why": "You do, now."})
    distil.distil(home)
    (row,) = page.data(home)["argued"]
    return home, row["id"], held(home, entry)["changed_condition"].removeprefix("consolidated-into:")


@pytest.mark.parametrize("killed", [True, False])
def test_an_answer_to_a_case_counts_once(reopened, monkeypatch, killed):
    """Killed after its first commit, or sent twice from an old page: either way what they said since stands."""
    home, chal, line = reopened  # noqa: F811
    commit = user_model.commit_files

    def once(*a, **kw):
        commit(*a, **kw)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        if killed:
            patch.setattr(user_model, "commit_files", once)
            with pytest.raises(KeyboardInterrupt):
                page.restore(home, chal)
        else:
            page.restore(home, chal)
    assert held(home, line)["status"] == "LAPSED"
    page.restore(home, line)  # and then they thought better of it
    with pytest.raises(page.PageError, match="Reload the page"):
        page.restore(home, chal)
    assert held(home, line)["status"] == "CURRENT" and [r["answered"] for r in challenge.rows(home)] == ["put back"]


@pytest.mark.parametrize("fair", [True, False])
@pytest.mark.parametrize("instead", [True, False])
def test_an_answer_and_what_it_does_are_one_commit(confirmed, monkeypatch, fair, instead):  # noqa: F811
    home, entry = confirmed  # noqa: F811
    model(monkeypatch, night(entry, case(entry, later(home, 6, 50), **({} if instead else {"instead": None}))),
          {"verdict": "changes", "why": "You do, now."})
    distil.distil(home)
    (row,) = page.data(home)["argued"]
    commits, commit = [], user_model.commit_files
    monkeypatch.setattr(user_model, "commit_files", lambda home, writes, **kw: commits.append(set(writes)) or commit(home, writes, **kw))
    page.answer(home, row["id"], verdict="right") if fair else page.restore(home, row["id"])
    assert len(commits) == 1 and challenge.path(home) in commits[0]
    assert [r["answered"] for r in challenge.rows(home)] == ["fair" if fair else "put back"]
    assert held(home, entry)["status"] == ("LAPSED" if fair else "CURRENT")


# ------------------------------------------- what an update may say, and how it is refused


def reading(home, title="You sew"):  # noqa: F811
    return user_model.add_entry(home, container="C", title=title, because="x", source="system-reading", ref="x", statements=["stmt-1"], by="steward")


def updates(home, by, *payloads):  # noqa: F811
    """What became of each update in a run of the job *by*, done the way a run does it."""
    ops = [{"id": f"op-{n:012x}", "kind": "model", "payload": p, "state": "pending", "baseline": None, "result": None}
           for n, p in enumerate(payloads)]
    path = execution_evidence.manifest_path(home, "d2400006")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "run_id": "d2400006", "maintenance": ops, "packets": [{"maintenance": ops}]}) + "\n")
    commit_all(home, "self-learn: prepare maintenance")
    if by == "overseer":
        overseer_run._maintain_manifest(home, "d2400006")
    else:
        steward._maintain_manifest(home, "d2400006", 1)
    found = execution_evidence.read_manifest(home, "d2400006", at="HEAD")
    return [op["state"] for op in (found["maintenance"] if by == "overseer" else found["packets"][0]["maintenance"])]


@pytest.mark.parametrize("by", ["overseer", "steward"])
@pytest.mark.parametrize("field", ["contrary", "changed_condition", "consolidated_into"])
def test_a_cause_that_is_not_text_is_refused_and_the_rest_goes_on(home, by, field):  # noqa: F811
    mine, other = reading(home), reading(home, "You bind")
    assert updates(home, by, {"action": "lapse", "id": mine, field: ["They glue."]},
                   {"action": "lapse", "id": other, "contrary": "They glue."}) == ["refused", "applied"]
    assert held(home, mine)["status"] == "CURRENT" and held(home, other)["status"] == "LAPSED"
    with pytest.raises(user_model.UserModelUsageError, match="must be text"):
        user_model.lapse_entry(home, mine, by=by, **{field: ["They glue."]})


@pytest.mark.parametrize("field", ["contrary", "changed_condition", "consolidated_into"])
def test_a_line_break_is_refused_wherever_it_stands(home, field):  # noqa: F811
    """Also where the trimming of a free spelling would take it off."""
    mine, other = reading(home), reading(home, "You bind")
    with pytest.raises(user_model.UserModelError, match="structural refusal"):
        user_model.lapse_entry(home, mine, by="steward", **{field: ("" if field == "consolidated_into" else "consolidated-into:") + other + "\n"})
    assert held(home, mine)["status"] == "CURRENT"


#: Every character the reader ends a line at.
BREAKS = [chr(n) for n in range(0x110000) if len(f"a{chr(n)}b".splitlines()) > 1]


@pytest.mark.parametrize("mark", BREAKS, ids=lambda c: f"U+{ord(c):04X}")
def test_no_reason_carries_a_second_line(home, mark):  # noqa: F811
    """The second one read back as the cause, so a reason of its own became a consolidation."""
    mine, other = reading(home), reading(home, "You bind")
    with pytest.raises(user_model.UserModelError, match="structural refusal"):
        user_model.lapse_entry(home, mine, by="steward", contrary=f"They glue.{mark}- changed_condition: consolidated-into:{other}")
    assert held(home, mine)["status"] == "CURRENT"


@pytest.mark.parametrize("cause", [{"contrary": "   "}, {"changed_condition": " \t"}, {"consolidated_into": " "},
                                   {"changed_condition": "consolidated-into: "}], ids=str)
def test_a_blank_cause_is_none(home, cause):  # noqa: F811
    mine = reading(home)
    with pytest.raises(user_model.UserModelUsageError, match="blank"):
        user_model.lapse_entry(home, mine, by="steward", **cause)
    assert held(home, mine)["status"] == "CURRENT"


@pytest.mark.parametrize("field", ["changed_condition", "lapsed_at"])
def test_an_ended_record_that_lacks_its_cause_does_not_stop_the_next_write(home, field):  # noqa: F811
    mine = reading(home)
    user_model.lapse_entry(home, mine, by="steward", contrary="They glue.")
    file = home / "user-model.md"
    text = file.read_text()
    line = next(x for x in text.splitlines() if x.startswith(f"- {field}: "))
    file.write_text(text.replace(line, f"- {field}:    "))
    commit_all(home, "seed: as it was once written")
    assert field not in held(home, mine)
    other = reading(home, "You bind")
    kept = held(home, mine)
    assert kept["status"] == "LAPSED" and field not in kept and held(home, other)["status"] == "CURRENT"
