"""What a job or a second click may not end (S-276).

What would hurt: a conclusion in the person's own words, or one they have open
in a draft, that a job folds into another; or an old answer to a case that is
carried out again after they said otherwise."""

from __future__ import annotations

import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from self_learn import cli, execution_evidence, gitops, intents, steward, user_model
from self_learn.overseer import run as overseer_run
from self_learn.portrait import challenge, discuss, distil, fit, job, moments, page, view
from support import commit_all
from test_portrait import ACTS, home, model, seed  # noqa: F401  (home is a fixture)
from test_portrait_challenge import NEW, case, confirmed, later, night  # noqa: F401  (confirmed is a fixture)
from test_portrait_fit import add, fits, held
from test_portrait_misses_guards import draft

OVERTAKEN = "settled another way since this page was loaded"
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


@pytest.mark.parametrize("by", ["overseer", "steward", "distiller"])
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


@pytest.mark.parametrize("by", ["human", "agent"])
@pytest.mark.parametrize("cause", [{"contrary": "They glue."}, "into"], ids=["a reason", "into another"])
def test_a_person_or_their_agent_may_still_end_it(home, by, cause):  # noqa: F811
    """The draft is theirs, and so is this: only the jobs have to wait."""
    mine, other = reading(home), reading(home, "You bind")
    draft(home, mine, days=1)
    user_model.lapse_entry(home, mine, by=by, **({"consolidated_into": other} if cause == "into" else cause))
    own = user_model.add_entry(home, container="A", title="I sew every book", because="they said so", source="own-words", ref="stmt-1",
                               recorded_by="human", by="human")
    user_model.lapse_entry(home, own, by=by, consolidated_into=other)
    assert held(home, mine)["status"] == held(home, own)["status"] == "LAPSED"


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
    with pytest.raises(page.PageError, match=OVERTAKEN):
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


# ------------------------------------------------------------ their answer to a case

LINEN, WOOL, OLD = "You like linen.", "You like wool.", "You would rather fix the cause"
KINDS = ["not them", "entry", "dropped entry", "paragraph", "dropped paragraph"]


def won(home, entry, monkeypatch, kind, start=50, month="09"):  # noqa: F811
    """A case of that *kind* that changed what they had settled: its id, as the page has it."""
    if kind == "not them":
        page.answer(home, entry, verdict="not-me")
    if "paragraph" in kind:
        user_model.revise(home, lambda _c: None, by="human", message="seed", also=lambda _n: {view.portrait_path(home): json.dumps(
            {**view.portrait(home), "kept": [LINEN], "kept_at": {LINEN: "2026-02-01"}})})
    about = case(LINEN if "paragraph" in kind else entry, later(home, 6, start, month=month),
                 None if "dropped" in kind else WOOL if "paragraph" in kind else NEW)
    model(monkeypatch, night(None if kind == "not them" else entry, about, portrait=view.portrait(home)["portrait"]),
          {"verdict": "changes", "why": "You do, now."})
    distil.distil(home)
    return page.data(home)["argued"][0]["id"]


def say(home, chal, fair):  # noqa: F811
    return page.answer(home, chal, verdict="right") if fair else page.restore(home, chal)


def stored(home):  # noqa: F811
    return [f.read_text() if f.exists() else None for f in (home / "user-model.md", view.portrait_path(home), challenge.path(home))]


def answers(home):  # noqa: F811
    """Every answer row in the file, also one that belongs to no case."""
    return [(r["id"], r["verdict"]) for r in moments.jsonl(challenge.path(home)) if r["op"] == "answered"]


def stands(home):  # noqa: F811
    return {e["title"] for e in held(home).values() if e["status"] == "CURRENT"} | set(view.portrait(home)["portrait"])


def after(kind, fair):
    """What stands of the thing a case was about, once they have answered it."""
    if fair:
        return set() if "dropped" in kind else {WOOL if kind == "paragraph" else NEW["title"]}
    return set() if kind == "not them" else {LINEN if "paragraph" in kind else OLD}


ABOUT = {LINEN, WOOL, OLD, NEW["title"]}


def about(home, kind):  # noqa: F811
    return stands(home) & ({LINEN, WOOL} if "paragraph" in kind else {OLD, NEW["title"]})


@pytest.mark.parametrize("theirs", [True, False], ids=["the other page fair", "the other page back"])
@pytest.mark.parametrize("fair", [True, False], ids=["fair", "back"])
@pytest.mark.parametrize("kind", KINDS)
def test_two_pages_answer_at_once_and_the_first_counts(confirmed, monkeypatch, kind, fair, theirs):  # noqa: F811
    """The other page's answer lands after this one has found the case and before it has the lock."""
    home, entry = confirmed  # noqa: F811
    chal, real, landed = won(home, entry, monkeypatch, kind), intents.ledger_write, []

    @contextmanager
    def late(where, **kw):
        if not landed:
            landed.append(None)
            say(home, chal, theirs)
            landed[0] = stored(home)
        with real(where, **kw) as recovered:
            yield recovered

    monkeypatch.setattr(intents, "ledger_write", late)
    with pytest.raises(page.PageError, match=OVERTAKEN):
        say(home, chal, fair)
    assert landed == [stored(home)]  # and so it did take the lock
    assert answers(home) == [(chal, "fair" if theirs else "put back")] and about(home, kind) == after(kind, theirs)


@pytest.mark.parametrize("fair", [True, False], ids=["fair", "back"])
@pytest.mark.parametrize("written", [False, True], ids=["before it was whole", "after"])
@pytest.mark.parametrize("kind", KINDS)
def test_an_answer_cut_short_is_made_whole_or_not_at_all(confirmed, monkeypatch, capsys, kind, written, fair):  # noqa: F811
    home, entry = confirmed  # noqa: F811
    chal = won(home, entry, monkeypatch, kind)

    def killed(*_a, **_kw):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(gitops, "stage_and_commit", killed) if written else patch.setattr(intents, "complete", killed)
        with pytest.raises(KeyboardInterrupt):
            say(home, chal, fair)
    capsys.readouterr()
    if written:
        with pytest.raises(page.PageError, match=OVERTAKEN):
            say(home, chal, fair)
    else:
        say(home, chal, fair)
    assert "self-learn: recovered" in capsys.readouterr().err
    assert page.data(home)["argued"] == []
    assert answers(home) == [(chal, "fair" if fair else "put back")] and about(home, kind) == after(kind, fair)


def test_each_case_has_its_own_answer(confirmed, monkeypatch):  # noqa: F811
    home, entry = confirmed  # noqa: F811
    first = won(home, entry, monkeypatch, "paragraph")
    second = won(home, entry, monkeypatch, "entry", start=70, month="11")
    lost = {**challenge.rows(home)[0], "id": "chal-00000001", "upheld": False}
    lost.pop("answered")
    moments.append(home, challenge.path(home), [lost], subject="seed")
    before = stored(home)
    for other in ("chal-00000001", "chal-00000002"):  # one that lost, and none at all
        for fair in (True, False):
            with pytest.raises(page.PageError, match=OVERTAKEN):
                say(home, other, fair)
    assert stored(home) == before
    say(home, first, True)
    assert about(home, "entry") == {NEW["title"]}  # nothing of the other's
    say(home, second, False)
    assert answers(home) == [(first, "fair"), (second, "put back")]
    assert about(home, "paragraph") == {WOOL} and about(home, "entry") == {OLD}


def rethought(home, text):  # noqa: F811
    """An ordinary night, which may say an unsettled paragraph another way."""
    doc = view.portrait(home)
    doc["portrait"] = [text if p == WOOL else p for p in doc["portrait"]]
    user_model.revise(home, lambda _c: None, by="distiller", message="seed", also=lambda _n: {view.portrait_path(home): json.dumps(doc)})


def talked(home, *changes):  # noqa: F811
    """They change paragraphs of the portrait in a conversation of their own."""
    for was, now in changes:
        disc = discuss.start(home, "all")["discussion"]
        discuss._append(home, disc, {"op": "draft", "n": 1, "draft": {"portrait": [{"was": was, "now": now}]}}, subject="seed")
        discuss.apply(home, disc, 1)


def new_line(home):  # noqa: F811
    return next(i for i, e in held(home).items() if e["title"] == NEW["title"])


def ended_again(home, entry):  # noqa: F811
    """Put back beside the case, and ended once more in the very words of the case."""
    page.restore(home, entry)
    user_model.lapse_entry(home, entry, changed_condition="You do, now.", by="human")


#: What can settle each kind of case without an answer to it.
OTHER_WAYS = {
    "right on the new line": ("not them", lambda home, _e: page.answer(home, new_line(home), verdict="right")),
    "right on what it became": ("entry", lambda home, _e: page.answer(home, new_line(home), verdict="right")),
    "not me on what it became": ("entry", lambda home, _e: page.answer(home, new_line(home), verdict="not-me")),
    "said their way": ("entry", lambda home, _e: page.answer(home, new_line(home), words="I patch toys only")),
    "the old line put back": ("entry", lambda home, e: page.restore(home, e)),
    "the dropped line put back": ("dropped entry", lambda home, e: page.restore(home, e)),
    "put back and ended again": ("dropped entry", ended_again),
    "said another way by a night": ("paragraph", lambda home, _e: rethought(home, "You like cotton.")),
    "kept in a conversation": ("paragraph", lambda home, _e: talked(home, (WOOL, WOOL))),
    "put back in a conversation": ("dropped paragraph", lambda home, _e: talked(home, (None, LINEN))),
    "removed in a conversation": ("dropped paragraph", lambda home, _e: talked(home, (None, LINEN), (LINEN, None))),
}


@pytest.mark.parametrize("fair", [True, False], ids=["fair", "back"])
@pytest.mark.parametrize("way", OTHER_WAYS)
def test_a_case_settled_another_way_takes_no_answer(confirmed, monkeypatch, way, fair):  # noqa: F811
    home, entry = confirmed  # noqa: F811
    kind, act = OTHER_WAYS[way]
    chal = won(home, entry, monkeypatch, kind)
    act(home, entry)
    before = stored(home)
    assert page.data(home)["argued"] == []  # the page shows it no more
    with pytest.raises(page.PageError, match=OVERTAKEN):
        say(home, chal, fair)
    assert stored(home) == before and answers(home) == []


def reworked(home, change):  # noqa: F811
    """The stored cases with each row as *change* gives it."""
    path = challenge.path(home)
    path.write_text("".join(json.dumps(change(r)) + "\n" for r in moments.jsonl(path)))
    commit_all(home, "seed: as it was once written")


def of_before(row):
    """A case did not say which version of the line it ended."""
    return {k: v for k, v in row.items() if k != "r"}


@pytest.mark.parametrize("fair", [True, False], ids=["fair", "back"])
@pytest.mark.parametrize("kind", ["entry", "dropped entry"])
def test_a_row_of_before_counts_only_while_the_line_is_ended_by_that_case(confirmed, monkeypatch, kind, fair):  # noqa: F811
    home, entry = confirmed  # noqa: F811
    chal = won(home, entry, monkeypatch, kind)
    if kind == "entry":  # another line went into the new one, so that one stands when the old one is put back
        user_model.lapse_entry(home, add(home, *seed(home, 1), title="You tape"), consolidated_into=new_line(home), by="overseer")
    reworked(home, of_before)
    assert [r["id"] for r in page.data(home)["argued"]] == [chal]
    page.restore(home, entry)
    page.answer(home, entry, verdict="not-me")
    before = stored(home)
    assert page.data(home)["argued"] == [] and (NEW["title"] in stands(home)) == (kind == "entry")
    with pytest.raises(page.PageError, match=OVERTAKEN):
        say(home, chal, fair)
    assert stored(home) == before


@pytest.mark.parametrize("fair", [True, False], ids=["fair", "back"])
def test_a_case_that_lost_is_never_theirs_to_answer(confirmed, monkeypatch, fair):  # noqa: F811
    home, entry = confirmed  # noqa: F811
    chal = won(home, entry, monkeypatch, "entry")
    reworked(home, lambda row: {**row, "upheld": False})
    before = stored(home)
    assert page.data(home)["argued"] == []
    with pytest.raises(page.PageError, match=OVERTAKEN):
        say(home, chal, fair)
    assert stored(home) == before


@pytest.mark.parametrize("fair", [True, False], ids=["fair", "back"])
@pytest.mark.parametrize("old_rows", [True, False], ids=["rows of before", "rows of now"])
@pytest.mark.parametrize("then", ["entry", "dropped entry"])
def test_a_later_case_about_the_same_line_is_the_one_they_answer(confirmed, monkeypatch, then, old_rows, fair):  # noqa: F811
    home, entry = confirmed  # noqa: F811
    first = won(home, entry, monkeypatch, "dropped entry")
    page.restore(home, entry)
    second = won(home, entry, monkeypatch, then, start=70, month="11")
    if old_rows:
        reworked(home, of_before)
    before = stored(home)
    assert [r["id"] for r in page.data(home)["argued"]] == [second] != [first]
    with pytest.raises(page.PageError, match=OVERTAKEN):
        say(home, first, fair)
    assert stored(home) == before
    say(home, second, fair)
    assert answers(home) == [(second, "fair" if fair else "put back")] and about(home, then) == after(then, fair)


@pytest.mark.parametrize("fair", [True, False], ids=["fair", "back"])
@pytest.mark.parametrize("kind", KINDS)
def test_a_case_that_recovery_takes_back_takes_no_answer(confirmed, monkeypatch, kind, fair):  # noqa: F811
    """The night was cut short with everything written and nothing sealed: the page showed a case that never was."""
    home, entry = confirmed  # noqa: F811
    real = intents.complete

    def killed(intent):
        if challenge.path(home).exists():
            raise KeyboardInterrupt
        real(intent)

    with monkeypatch.context() as patch:
        patch.setattr(intents, "complete", killed)
        with pytest.raises(KeyboardInterrupt):
            won(home, entry, monkeypatch, kind)
    (shown,) = page.data(home)["argued"]
    with pytest.raises(page.PageError, match=OVERTAKEN):
        say(home, shown["id"], fair)
    assert not challenge.path(home).exists() and page.data(home)["argued"] == []
    assert about(home, kind) == (set() if kind == "not them" else {LINEN if "paragraph" in kind else OLD})


@pytest.mark.parametrize("said", [["--verdict", "not-me"], ["--words", "I patch toys only"], []], ids=["not me", "their words", "nothing"])
def test_the_command_line_takes_only_right_for_a_case(reopened, monkeypatch, capsys, said):
    home, chal, line = reopened  # noqa: F811
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    before = stored(home)
    assert cli.main(["user-model", "answer", chal, *said]) == 1
    assert f"restore {chal}" in capsys.readouterr().err and stored(home) == before
    assert not list((home / "statements").rglob("*.yaml")) or "toys" not in "".join(p.read_text() for p in (home / "statements").rglob("*.yaml"))
    assert cli.main(["user-model", "restore", chal]) == 0
    assert held(home, line)["status"] == "LAPSED" and answers(home) == [(chal, "put back")]


def test_a_new_case_never_takes_the_id_of_another(confirmed, monkeypatch):  # noqa: F811
    home, entry = confirmed  # noqa: F811
    drawn = [n * 8 for n in ("a", "a", "b", "a", "b", "c")]
    monkeypatch.setattr(challenge, "uuid", SimpleNamespace(uuid4=lambda: SimpleNamespace(hex=drawn.pop(0) + "0" * 24)))
    first = won(home, entry, monkeypatch, "dropped paragraph")
    second = won(home, entry, monkeypatch, "entry", start=70, month="11")
    assert (first, second) == ("chal-" + "a" * 8, "chal-" + "b" * 8)
    page.restore(home, second)
    ids, containers = later(home, 6, 90, month="12"), user_model.show(home)["containers"]
    model(monkeypatch, {"verdict": "stays", "why": "One busy month."})
    drawn.append("d" * 8)
    drawn[:0] = ["c" * 8]  # one of this run that is not in the ledger yet
    (third,) = challenge.hear(home, {"cases": [case(entry, ids)]}, containers, moments.load(home).moments, "x", beside=[{"id": "chal-" + "c" * 8}])
    assert third["id"] == "chal-" + "d" * 8


# ------------------------------------------------------- a draft that cannot be read


def broken(home, about, draft):  # noqa: F811
    """A conversation about *about* whose open draft was damaged on disk."""
    disc = discuss.start(home, "entry", about)["discussion"]
    discuss._append(home, disc, {"op": "said", "who": "you", "text": "not me"}, {"op": "draft", "n": 1, "draft": draft}, subject="seed")
    return disc


#: Each names the line NAMED somewhere, though not all where it belongs.
DAMAGE = [{"drop": [None, {"id": "NAMED"}]}, {"drop": {"id": "NAMED"}}, {"drop": [{"id": None, "why": "NAMED"}]}, ["NAMED"],
          {"entries": [{"key": "a", "from": {"id": "NAMED"}}]}, {"entries": ["NAMED"]}, {"entries": 5, "drop": [{"id": "NAMED"}]},
          {"portrait": [None], "settled": [3], "drop": [{"id": "NAMED"}]}]


@pytest.mark.parametrize("by", ["overseer", "steward"])
@pytest.mark.parametrize("draft_", DAMAGE, ids=json.dumps)
def test_a_damaged_draft_holds_what_it_names_and_nothing_else(home, by, draft_):  # noqa: F811
    talked_of, named, other = reading(home), reading(home, "You bind"), reading(home, "You tape")
    disc = broken(home, talked_of, json.loads(json.dumps(draft_).replace("NAMED", named)))
    gone = {"contrary": "They glue."}
    assert updates(home, by, *({"action": "lapse", "id": i, **gone} for i in (talked_of, named, other))) == ["refused", "refused", "applied"]
    for i in (talked_of, named):
        with pytest.raises(user_model.UserModelError, match="open draft.* cannot be read"):
            user_model.lapse_entry(home, i, by=by, **gone)
    assert discuss.in_hand(home) == ({talked_of, named}, [], set())  # the night asks the same
    assert {i for i, since in discuss.held_entries(home).items() if since} == {talked_of, named}  # and the page
    discuss.clear(home, disc)
    user_model.lapse_entry(home, named, by=by, **gone)
    assert held(home, named)["status"] == "LAPSED"


def test_a_draft_that_can_be_read_holds_only_what_it_changes(home):  # noqa: F811
    talked_of, named, other = reading(home), reading(home, "You bind"), reading(home, "You tape")
    broken(home, talked_of, {"drop": [{"id": named, "why": f"like {other}"}], "summary": other})
    assert discuss.on_the_table(home) == {named} and discuss.unreadable(home) == set()
    with pytest.raises(user_model.UserModelError) as refused:
        user_model.lapse_entry(home, named, by="overseer", contrary="They glue.")
    assert "cannot be read" not in str(refused.value)


# --------------------------------------------------- the night, beside an open draft


@pytest.fixture
def beside(confirmed):  # noqa: F811
    """A line they confirmed, another they have in a draft of a month ago, and a new moment."""
    home, entry = confirmed  # noqa: F811
    line = add(home, *later(home, 2, 30), title="You tape")
    draft(home, line, days=30)
    return home, entry, line, *later(home, 1, 50)


def drop(i):
    return {"do": "drop", "id": i, "why": "You stopped."}


def belief(i, moment, **extra):
    return {"do": "belief", "key": "new", "title": "You tape toys", "because": "It is quick.", "about": "quality", "moments": [moment], "replaces": [i],
            "acted_on": "taped a toy", "acted_against": "glued a toy", **extra}


@pytest.mark.parametrize("forbidden", [lambda i, m: drop(i), lambda i, m: {"do": "evidence", "id": i, "against": [m]}, belief],
                         ids=["drop", "evidence", "rewording"])
def test_a_night_keeps_the_rest_when_only_a_line_in_a_draft_is_in_its_way(beside, monkeypatch, forbidden):
    home, entry, line, new = beside
    reply = night(entry, changes=[{"do": "evidence", "id": entry, "against": [new]}, forbidden(line, new)])
    before = held(home, line)
    prompts = model(monkeypatch, reply, reply, reply)
    done = distil.distil(home)
    assert len(prompts) == 3 and "is changing it now" in prompts[2]  # it was asked to put it right first
    assert new in held(home, entry)["against"] and done["evidence"] == 1
    assert held(home, line) == before and "You tape toys" not in stands(home)
    (said,) = done["left_out"]
    assert line in said and "You tape" in said and "open draft" in said


@pytest.mark.parametrize("wrong", [
    lambda entry, line, new: {"changes": [belief(line, new), {**belief(entry, new, replaces=[], yields_to=["new"]), "key": "b", "title": "You sew"}]},
    lambda entry, line, new: {"changes": [drop(line)], "order": []},
    lambda entry, line, new: {"changes": [drop(line), drop("um-0000")]},
    lambda entry, line, new: {"changes": [drop(line), drop(entry)], "order": []},
], ids=["another change names what is left out", "the order", "a line that is not there", "a line they confirmed"])
def test_a_night_whose_rest_does_not_pass_fails_whole(beside, monkeypatch, wrong):
    home, entry, line, new = beside
    before = stored(home)
    model(monkeypatch, *[night(entry, **wrong(entry, line, new))] * 3)
    with pytest.raises(distil.CallFailed, match="could not be used"):
        distil.distil(home)
    assert stored(home) == before


@pytest.mark.parametrize("change, fault", [
    (lambda entry, line, new: belief(line, new, replaces=[line, "um-0000"], why="Both say so."), "no such entry um-0000"),
    (lambda entry, line, new: belief(line, new, title=""), "title and because are needed"),
    (lambda entry, line, new: belief(line, new, replaces=[line, entry], why="Both say so."), "the person wrote or confirmed it"),
    (lambda entry, line, new: belief(line, "mo-ffffffff"), "no such moment"),
    (lambda entry, line, new: {**drop(line), "why": ""}, "say why"),
], ids=["a line that is not there", "no title", "a line they confirmed", "a moment that is not there", "no reason"])
def test_a_change_with_another_fault_is_not_left_out(beside, monkeypatch, change, fault):
    """It would be refused without the draft too, so the night fails as it did."""
    home, entry, line, new = beside
    before = stored(home)
    model(monkeypatch, *[night(entry, changes=[{"do": "evidence", "id": entry, "against": [new]}, change(entry, line, new)])] * 3)
    with pytest.raises(distil.CallFailed, match="could not be used") as failed:
        distil.distil(home)
    assert stored(home) == before and fault in str(failed.value) and ("say why" in str(failed.value)) == (fault == "say why")


def test_a_line_in_a_draft_that_they_also_confirmed_is_not_left_out(beside, monkeypatch):
    home, entry, line, new = beside
    page.answer(home, line, verdict="right")
    evidence = [{"do": "evidence", "id": i, "against": [new]} for i in (entry, line)]
    model(monkeypatch, *[night(entry, changes=[evidence[0], drop(line)])] * 3)
    with pytest.raises(distil.CallFailed, match="could not be used"):
        distil.distil(home)
    model(monkeypatch, *[night(entry, changes=evidence)] * 3)  # what the draft alone forbids is
    assert len(distil.distil(home)["left_out"]) == 1 and new in held(home, entry)["against"]


def test_a_principle_in_a_draft_stays_in_the_order_or_the_night_fails(beside, monkeypatch):
    home, entry, line, new = beside
    held_too = user_model.revise(home, lambda c: user_model.fresh_entry(
        c, "F", title="You plan first", because="x", about="quality", ref=f"moment:{new}", moments=[new]), by="distiller", message="seed")["id"]
    draft(home, held_too, days=1)
    model(monkeypatch, *[night(entry, changes=[drop(held_too)])] * 3)
    with pytest.raises(distil.CallFailed, match="could not be used"):
        distil.distil(home)
    model(monkeypatch, *[night(entry, changes=[drop(held_too)], order=[entry, held_too])] * 3)
    assert len(distil.distil(home)["left_out"]) == 1 and held(home, held_too)["status"] == "CURRENT"


def test_a_night_with_nothing_in_its_way_leaves_nothing_out(beside, monkeypatch):
    home, entry, _line, new = beside
    model(monkeypatch, night(entry, changes=[{"do": "evidence", "id": entry, "against": [new]}]))
    assert "left_out" not in distil.distil(home)


def test_the_job_says_what_a_night_left_out(beside, monkeypatch):
    home, entry, line, _new = beside
    model(monkeypatch, *[night(entry, changes=[drop(line)])] * 3)
    monkeypatch.setattr(job.reader, "read", lambda *_a, **_kw: {"problem": None})
    monkeypatch.setattr(job, "_catch_up", lambda *_a: None)
    said = []
    done = job.run(home, guesses=0, distilling=True, say=said.append)
    assert done["status"] == "ok" and [f"left out, {x}" for x in done["distilled"]["left_out"]] == [x for x in said if "left out" in x] != []


@pytest.mark.parametrize("opened", ["before", "while it is looked at"])
def test_the_evidence_check_leaves_a_line_in_a_draft_alone(home, monkeypatch, opened):  # noqa: F811
    a, b = seed(home, 2)
    line, other = add(home, a, b, title="You tape", **ACTS), add(home, a, b, title="You sew", **ACTS)
    before, real = held(home, line), fit.answer
    if opened == "before":
        draft(home, line, days=30)

    def looking(*args, **kw):
        if opened != "before" and not list(discuss.folder(home).glob("*")):
            draft(home, line, days=30)
        return real(*args, **kw)

    monkeypatch.setattr(fit, "answer", looking)
    both = [fits(i, acting=[a], neither=[b]) for i in (line, other)]
    prompts = model(monkeypatch, {"conclusions": both if opened != "before" else both[1:]}, fits=False)
    done = fit.refresh(home, only={line, other})
    assert (line in prompts[0]) == (opened != "before") and len(prompts) == 1
    assert held(home, line) == before and held(home, other)["moments"] == [a]
    assert done["taken_off"] == 1 and done["left"] == {"conclusions": 0, "moments": 0} and done["problem"] is None
    (disc,) = [d["id"] for d in page.data(home)["discussions"]]
    discuss.clear(home, disc)  # they let the draft go, and its turn comes
    again = model(monkeypatch, *([{"conclusions": both[:1]}] if opened == "before" else []), fits=False)
    assert fit.refresh(home, only={line})["taken_off"] == 1 and held(home, line)["moments"] == [a]
    assert len(prompts + again) == (2 if opened == "before" else 1)  # what was paid for is used


def test_a_line_in_a_draft_waits_for_its_phrases_too(home, monkeypatch):  # noqa: F811
    line = add(home, *seed(home, 2), title="You tape")
    draft(home, line, days=30)
    before = held(home, line)
    prompts = model(monkeypatch)
    done = fit.refresh(home, only={line})
    assert prompts == [] and done["calls"] == 0 and done["left"] == {"conclusions": 0, "moments": 0} and held(home, line) == before


def test_two_cases_of_one_night_never_share_an_id(confirmed, monkeypatch):  # noqa: F811
    home, entry = confirmed  # noqa: F811
    user_model.revise(home, lambda _c: None, by="human", message="seed", also=lambda _n: {view.portrait_path(home): json.dumps(
        {**view.portrait(home), "kept": [LINEN], "kept_at": {LINEN: "2026-02-01"}})})
    drawn, ids = [n * 8 for n in ("a", "a", "b")], later(home, 6, 50)
    monkeypatch.setattr(challenge, "uuid", SimpleNamespace(uuid4=lambda: SimpleNamespace(hex=drawn.pop(0) + "0" * 24)))
    model(monkeypatch, *[{"verdict": "stays", "why": "One busy month."}] * 2)
    heard = challenge.hear(home, {"cases": [case(entry, ids), case(LINEN, ids, None)]}, user_model.show(home)["containers"],
                           moments.load(home).moments, "x")
    assert [r["id"] for r in heard] == ["chal-" + "a" * 8, "chal-" + "b" * 8]


# ------------------------------------------- what a draft may not cost: calls and tries


def paid(home, monkeypatch, *replies, opened=None):  # noqa: F811
    """The evidence check of one line answers *replies* in turn, and their draft of it opens during call *opened*."""
    a, b = seed(home, 2)
    line, prompts = add(home, a, b, title="You tape", **ACTS), []
    shapes = {"good": {"acting": [a], "neither": [b]}, "partly": {"acting": [a]}, "the rest": {"neither": [b]}, "bad": {"acting": "x"}}
    left = [{"conclusions": [{"id": line, **shapes[r]}] if r != "empty" else []} for r in replies]

    def answered(*_a, prompt, **_kw):
        prompts.append(prompt)
        if len(prompts) == opened:
            draft(home, line, days=30)
        return json.dumps(left.pop(0))

    monkeypatch.setattr(fit, "answer", answered)
    return line, a, prompts


def let_go(home):  # noqa: F811
    for d in page.data(home)["discussions"]:
        discuss.clear(home, d["id"])


def tries(home):  # noqa: F811
    return list(fit._tries(home).values())


@pytest.mark.parametrize("opened", [None, 1, 2], ids=["no draft", "a draft at the first call", "a draft at the last"])
@pytest.mark.parametrize("calls", [None, 4, 1], ids=["by hand", "a night", "a short night"])
@pytest.mark.parametrize("replies", [["good"], ["partly", "the rest"], ["bad", "good"], ["empty", "good"]], ids="-".join)
def test_a_draft_that_opens_meanwhile_costs_no_call(home, monkeypatch, replies, calls, opened):  # noqa: F811
    line, acting, prompts = paid(home, monkeypatch, *replies, opened=min(opened, len(replies)) if opened else None)
    before = held(home, line)
    for _ in range(3):  # the full run, which also cleans up
        fit.refresh(home, calls=calls)
        if discuss.on_the_table(home):
            assert {**held(home, line), "moments": 0, "judged": 0} == {**before, "moments": 0, "judged": 0}
            fit.refresh(home, calls=0)
            let_go(home)
    assert len(prompts) == len(replies) and held(home, line)["moments"] == [acting] and tries(home) == []
    assert not list(fit._answers(home).glob("*"))


@pytest.mark.parametrize("opened", [1, 2])
def test_a_failure_counts_though_a_draft_opened_meanwhile(home, monkeypatch, opened):  # noqa: F811
    line, _acting, prompts = paid(home, monkeypatch, "bad", "bad", opened=opened)
    fit.refresh(home, calls=2)
    fit.refresh(home, calls=0)
    let_go(home)
    fit.refresh(home, calls=2 - len(prompts))
    assert len(prompts) == 2 and tries(home) == [1] and held(home, line)["status"] == "CURRENT"


def test_a_failure_by_hand_takes_two_calls_across_a_draft(home, monkeypatch):  # noqa: F811
    _line, _acting, prompts = paid(home, monkeypatch, *["bad"] * 4, opened=1)
    fit.refresh(home)
    assert len(prompts) == 1
    let_go(home)
    fit.refresh(home)
    assert len(prompts) == 2 and tries(home) == [1]
    fit.refresh(home)  # and the next one asks twice, as ever
    assert len(prompts) == 4 and tries(home) == [2]


def test_an_answer_whose_saving_was_cut_short_outlasts_a_draft(home, monkeypatch):  # noqa: F811
    line, acting, prompts = paid(home, monkeypatch, "good")

    def killed(*_a, **_kw):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(user_model, "revise", killed)
        with pytest.raises(KeyboardInterrupt):
            fit.refresh(home)
    draft(home, line, days=1)
    assert fit.refresh(home, calls=0)["left"] == {"conclusions": 0, "moments": 0, "lines": 0, "situations": 0, "predictions": 0, "retellings": 0}
    assert held(home, line)["moments"] != [acting]
    let_go(home)
    assert fit.refresh(home, calls=0)["taken_off"] == 1 and held(home, line)["moments"] == [acting] and len(prompts) == 1


def test_a_draft_gives_no_new_tries(home, monkeypatch):  # noqa: F811
    line, _acting, prompts = paid(home, monkeypatch, *["bad"] * 8)
    for _ in range(3):
        done = fit.refresh(home)
    assert done["given_up"] == 1 and len(prompts) == 6
    draft(home, line, days=1)
    fit.refresh(home, calls=0)
    assert tries(home) == [3]
    let_go(home)
    assert fit.refresh(home)["given_up"] == 1 and len(prompts) == 6


def test_a_half_finished_try_outlasts_a_draft(home, monkeypatch):  # noqa: F811
    line, acting, prompts = paid(home, monkeypatch, "bad", "good")
    fit.refresh(home, calls=1)
    draft(home, line, days=1)
    fit.refresh(home, calls=0)
    let_go(home)
    fit.refresh(home, calls=1)
    assert held(home, line)["moments"] == [acting] and len(prompts) == 2 and "COULD NOT ALL BE USED" in prompts[1]


@pytest.mark.parametrize("when", ["opened", "let go"])
def test_a_draft_that_moves_as_a_run_ends_loses_nothing(home, monkeypatch, when):  # noqa: F811
    """The run has just seen that there is nothing for it to do, and has yet to clean up."""
    line, _acting, prompts = paid(home, monkeypatch, *["bad"] * 8)
    for _ in range(3):
        fit.refresh(home)
    if when == "let go":
        draft(home, line, days=1)
    look = fit._next

    def then(*args):
        found = look(*args)
        if found is None:
            draft(home, line, days=1) if when == "opened" else let_go(home)
        return found

    with monkeypatch.context() as patch:
        patch.setattr(fit, "_next", then)
        fit.refresh(home, calls=0)
    let_go(home)
    assert tries(home) == [3] and fit.refresh(home)["given_up"] == 1 and len(prompts) == 6


def test_a_paid_answer_survives_a_draft_let_go_as_a_run_ends(home, monkeypatch):  # noqa: F811
    line, acting, prompts = paid(home, monkeypatch, "good", opened=1)
    look = fit._next

    def then(*args):
        found = look(*args)
        if found is None:
            let_go(home)
        return found

    with monkeypatch.context() as patch:
        patch.setattr(fit, "_next", then)
        fit.refresh(home)
    assert held(home, line)["moments"] != [acting]
    fit.refresh(home, calls=0)
    assert held(home, line)["moments"] == [acting] and len(prompts) == 1


def two_lines(home, monkeypatch, drafted, *, together=False):  # noqa: F811
    """Two lines with evidence to look at, one a call or both *together*. The first call says nothing usable about
    either and *drafted* happens during it; every later one is right. The lines, the one that fits, the prompts."""
    a, b = seed(home, 2)
    x, y = (add(home, a, b, title=title, **ACTS) for title in ("You tape", "You sew"))
    prompts = []

    def answered(*_a, prompt, **_kw):
        prompts.append(prompt)
        if len(prompts) == 1 and drafted:
            drafted(x)
            return json.dumps({"conclusions": []})
        return json.dumps({"conclusions": [fits(i, acting=[a], neither=[b]) for i in (x, y) if i in prompt]})

    if not together:
        monkeypatch.setattr(fit, "BATCH_CHARS", 1)
    monkeypatch.setattr(fit, "answer", answered)
    return x, y, a, prompts


@pytest.mark.parametrize("together", [False, True], ids=["one a call", "both in one"])
def test_a_line_is_not_asked_about_again_once_it_is_in_a_draft(home, monkeypatch, together):  # noqa: F811
    x, y, acting, prompts = two_lines(home, monkeypatch, lambda i: draft(home, i, days=1), together=together)
    fit.refresh(home, calls=2)
    assert len(prompts) == 2 and x not in prompts[1] and y in prompts[1]
    assert held(home, y)["moments"] == [acting] != held(home, x)["moments"] and tries(home) == []
    let_go(home)
    fit.refresh(home, calls=1)  # its second answer, with what was wrong with the first
    assert len(prompts) == 3 and "COULD NOT ALL BE USED" in prompts[2] and held(home, x)["moments"] == [acting]


def test_a_draft_opened_before_the_call_is_sent_does_not_waste_it(home, monkeypatch):  # noqa: F811
    x, y, acting, prompts = two_lines(home, monkeypatch, None)
    look = fit._next

    def then(*args):
        found = look(*args)
        if found and not list(discuss.folder(home).glob("*")):
            assert found[1] == [x]
            draft(home, x, days=1)
        return found

    monkeypatch.setattr(fit, "_next", then)
    done = fit.refresh(home, calls=1)
    assert len(prompts) == 1 and x not in prompts[0] and held(home, y)["moments"] == [acting]
    assert tries(home) == [] and done["problem"] is None
    let_go(home)
    fit.refresh(home, calls=1)
    assert len(prompts) == 2 and "COULD NOT" not in prompts[1] and held(home, x)["moments"] == [acting]
