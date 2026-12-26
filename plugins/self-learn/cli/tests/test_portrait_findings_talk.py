"""A finding can be discussed without becoming evidence for itself."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from self_learn import user_model
from self_learn.portrait import challenge, discuss, distil, misses, moments, page, view
from self_learn.portrait.findings_types import Stock
from test_portrait import home, model  # noqa: F401
from test_portrait_challenge import case, later, night
from test_portrait_discuss import drafted, learned, line, standing  # noqa: F401

FIXTURE = Path(__file__).resolve().parents[4] / "docs/specs/self-learn/fixtures/user-findings.json"


@pytest.fixture
def finding(learned, monkeypatch):
    home, entry, ids = learned
    shown = json.loads(FIXTURE.read_text())["page"]["open"]
    question = view.portrait(home)["unsure"][0]
    shown["settle"]["text"] = question["text"]
    row = {"op": "finding", "id": shown["id"], "version": 1,
           "rests_on": {entry: {"title": standing(home)[0]}},
           "question": {"key": misses.name_of(question), "text": question["text"], "beliefs": [entry]},
           "exhibits": [{"kind": "cases", "sets": ["p"]}],
           "sets": {"p": {"kind": "predictions", "ids": [ids[0]]}}}
    moments.append(home, home / "user-findings.jsonl", [row], subject="finding")
    current = user_model.show(home)["containers"]["F"][0]
    stock = Stock({entry: {**current, "moments": ids[:3], "against": ids[3:]}}, moments.load(home).moments,
                  {"case-12345678": {"from": [entry], "result": "reversed"}},
                  {ids[0]: {"outcome": {"text": "The repair was withdrawn."}}}, [question], frozenset(), "stock")
    store = SimpleNamespace(page=lambda home, open_id: {"open": shown if open_id == shown["id"] else None},
                            stock=lambda home: stock, changes=lambda stock, row: ([], ["Another book arrived."]))
    monkeypatch.setitem(sys.modules, "self_learn.portrait.findings", store)
    return shown


def rethink(home):
    return distil._prompt(home, user_model.show(home)["containers"], moments.load(home).moments, None)


@pytest.mark.parametrize("case", ["quote", "agreement", "old draft"])
def test_rethink_does_not_learn_from_a_finding(learned, finding, monkeypatch, case):
    home, entry, _ = learned
    now = "2099-01-01T00:00:00Z"
    monkeypatch.setattr(discuss.chrono, "now_iso", lambda: now)
    before = rethink(home)
    disc = discuss.start(home, "finding", finding["id"])["discussion"]
    words = {"quote": f'Why say “{finding["headline"]}”?', "agreement": "yes, that's exactly it",
             "old draft": "That only goes for my atlases."}[case]
    model(monkeypatch, drafted("Drafted.", entries=[line("a", [entry], "You mend atlases")])
          if case == "old draft" else "What about the binding?")
    discuss.say(home, disc, words)
    now = "2099-01-16T00:00:00Z"
    assert discuss.data(home, disc)["said"][0]["text"] == words
    prompt = rethink(home)
    assert "bind it properly 1" in prompt
    assert words not in prompt and finding["headline"] not in prompt
    assert not discuss.talked_since(home, "2098-12-31T00:00:00Z")
    if case == "old draft":
        assert entry in discuss.on_the_table(home) and f"leave them as they are)\n- {entry}" in prompt
    else:
        assert prompt == before

    monkeypatch.setattr(discuss, "teaches", lambda about: True)
    prompt = rethink(home)
    assert discuss.talked_since(home, "2098-12-31T00:00:00Z")
    talk = prompt.split("THEIR SIDE OF CONVERSATIONS ABOUT THIS MODEL\n")[1].split("\n\n")[0]
    assert standing(home)[0] in talk and "What about the binding?" not in talk
    assert finding["headline"] not in talk
    assert ("Why say" if case == "quote" else words) in talk


def test_changed_question_during_reply_keeps_only_the_other_change(learned, monkeypatch):
    home, entry, _ = learned
    disc = discuss.start(home, "unsure", "0")["discussion"]
    doc = view.portrait(home)
    question = doc["unsure"][0]

    def replace_question(*args, **kwargs):
        question["id"] = "ask-12345678"
        view.portrait_path(home).write_text(json.dumps(doc))
        return drafted("Just books.", entries=[line("a", [entry], "You mend books")],
                       settled=[{"text": question["text"], "answer": "No."}])

    monkeypatch.setattr(discuss, "answer", replace_question)
    said = discuss.say(home, disc, "No, just books.")
    draft = discuss.data(home, disc)["draft"]
    assert [c["kind"] for c in draft["cards"]] == ["reword"]
    assert "question" in said["problem"] and discuss.data(home, disc)["said"][-1]["problem"] == said["problem"]
    discuss.apply(home, disc, draft["n"])
    assert view.portrait(home)["unsure"] == [question]


def test_question_without_id_acquiring_one_before_apply_is_a_new_question(learned, monkeypatch):
    home, _, _ = learned
    doc = view.portrait(home)
    question = doc["unsure"][0]
    question.pop("id")
    view.portrait_path(home).write_text(json.dumps(doc))
    disc = discuss.start(home, "unsure", "0")["discussion"]
    model(monkeypatch, drafted("No.", settled=[{"text": question["text"], "answer": "No."}]))
    discuss.say(home, disc, "No.")
    assert discuss.data(home, disc)["draft"]["fits"]
    question["id"] = "ask-12345678"
    view.portrait_path(home).write_text(json.dumps(doc))
    with pytest.raises(discuss.Stale):
        discuss.apply(home, disc, 1)


def test_rewritten_headline_keeps_the_thread_and_pins_the_new_version(learned, finding, monkeypatch):
    home, _, _ = learned
    ref = finding["id"]
    disc = discuss.start(home, "finding", ref)["discussion"]
    model(monkeypatch, "Let's see.")
    discuss.say(home, disc, "Why?")
    first = moments.jsonl(home / "user-findings.jsonl")[0]
    moments.append(home, home / "user-findings.jsonl", [{**first, "version": 2}], subject="updated")
    finding.update(version=2, headline="A different reading.", lead="Long. " * 12_000)
    assert discuss.start(home, "finding", ref) == {"discussion": disc, "resumed": True}
    discuss.start(home, "finding", ref)
    rows = moments.jsonl(discuss.folder(home) / f"{disc}.jsonl")
    assert [r["op"] for r in rows] == ["start", "said", "said", "pinned"]
    assert rows[0]["version"] == 1 and rows[-1]["finding"] == finding
    for shown in (discuss.data(home, disc), discuss.recent(home)[0]):
        assert shown["version"] == 2 and "finding" not in shown
        assert shown["about"] == {"kind": "finding", "ref": ref, "text": finding["headline"]}
    prompts = model(monkeypatch, "The page changed.")
    discuss.say(home, disc, "And now?")
    behind = prompts[0].split("THE FINDING AS SHOWN")[1].split("The finding is self-learn")[0]
    assert finding["headline"] in behind and "Another book arrived." in behind
    assert len("THE FINDING AS SHOWN" + behind.rstrip()) <= 60_000
    for i in range(13):
        path = discuss.folder(home) / f"disc-{i:08x}.jsonl"
        path.write_text(moments.with_rows(path, [{"op": "start", "about": {"kind": "all"}},
                                                 {"op": "said", "at": "2099-01-01T00:00:00Z"}]))
    assert len(discuss.recent(home)) == 12 and all(r["id"] != disc for r in discuss.recent(home))
    assert discuss.finding_threads(home)[ref].version == 2


@pytest.mark.parametrize("change", ["replace", "answer", "unrelated"])
def test_two_turns_apply_and_undo(learned, finding, monkeypatch, change):
    home, entry, _ = learned
    question = view.portrait(home)["unsure"][0]
    ref = finding["id"]
    disc = discuss.start(home, "finding", ref)["discussion"]
    if change == "unrelated":
        user_model.revise(home, lambda cs: user_model.fresh_entry(cs, "D", title="You label jars", because="Jars look alike."),
                          by="human", message="another conclusion")
        other = user_model.show(home)["containers"]["D"][-1]["id"]
        draft = {"drop": [{"id": other, "why": "Just once."}]}
    elif change == "answer":
        draft = {"settled": [{"text": question["text"], "answer": "Only for books."}]}
    else:
        draft = {"entries": [line("a", [entry], "You mend books")]}
    before = rethink(home)
    prompts = model(monkeypatch, "Which part?", drafted("All right.", **draft))
    discuss.say(home, disc, "Can we change this?")
    assert rethink(home) == before
    discuss.say(home, disc, "Only for books.")
    assert discuss.data(home, disc)["draft"]["fits"]
    if change == "answer":
        stored = moments.jsonl(discuss.folder(home) / f"{disc}.jsonl")[-1]["draft"]
        assert stored["settled"][0]["key"] == misses.name_of(question)
    thread = discuss.finding_threads(home)[ref]
    assert thread.draft_open and not thread.settled
    discuss.apply(home, disc, 1)
    assert discuss.start(home, "finding", ref)["discussion"] == disc
    applied = discuss.finding_threads(home)[ref]
    assert not applied.draft_open and applied.last_said == thread.last_said
    rows = moments.jsonl(discuss.folder(home) / f"{disc}.jsonl")
    # A later clear with the same number cannot erase what Apply read.
    assert discuss.settlement([*rows, {"op": "draft", "n": 1, "draft": None}])["summary"] == "It would change."
    if change == "unrelated":
        assert applied.settled is None
    else:
        assert applied.settled["draft"] == 1
        assert applied.settled["touched"] == ([entry] if change == "replace" else [])
        assert applied.settled["answered"] == ([misses.name_of(question)] if change == "answer" else [])
    discuss.undo(home, disc)
    assert discuss.finding_threads(home)[ref].settled is None
    assert standing(home) == ["You would rather water deeply"]
    for piece in (finding["headline"], finding["lead"], "bind it properly 1", "bind it properly 4",
                  "reversed", "The repair was withdrawn.", "Another book arrived."):
        assert piece in prompts[0]


def test_reworded_question_cannot_be_answered_from_the_old_finding(learned, finding, monkeypatch):
    home, _, _ = learned
    disc = discuss.start(home, "finding", finding["id"])["discussion"]
    doc = view.portrait(home)
    doc["unsure"][0]["text"] = "Does that hold for books too?"
    view.portrait_path(home).write_text(json.dumps(doc))
    model(monkeypatch, drafted("Yes.", settled=[{"text": doc["unsure"][0]["text"], "answer": "Yes."}]))
    said = discuss.say(home, disc, "Yes.")
    assert said["draft"] is None and "question" in said["problem"]
    assert view.portrait(home)["unsure"] == doc["unsure"]


@pytest.mark.parametrize("second", ["refine", "unrelated", "undo"])
def test_a_later_apply_does_not_erase_settlement(learned, finding, monkeypatch, second):
    home, entry, _ = learned
    ref = finding["id"]
    disc = discuss.start(home, "finding", ref)["discussion"]
    model(monkeypatch, drafted("Books.", entries=[line("a", [entry], "You mend books"), line("b", [], "You label jars")]))
    discuss.say(home, disc, "I mend books and label jars.")
    discuss.apply(home, disc, 1)
    first = discuss.finding_threads(home)[ref].settled
    assert first["touched"] == [entry]
    books, jars = (p["id"] for p in page.data(home)["principles"])
    draft = ({"drop": [{"id": jars, "why": "Only once."}]} if second == "unrelated" else
             {"entries": [line("c", [books], "You mend atlases")]})
    model(monkeypatch, drafted("Narrower.", **draft))
    discuss.say(home, disc, "Only once." if second == "unrelated" else "Only atlases.")
    discuss.apply(home, disc, 2)
    if second == "undo":
        discuss.undo(home, disc)
        assert "You mend books" in standing(home)
    latest = discuss.finding_threads(home)[ref].settled
    if second == "refine":
        assert latest["draft"] == 2 and entry in latest["touched"] and books in latest["touched"]
    else:
        assert latest == first


@pytest.mark.parametrize("repair", [True, False])
def test_misspelt_question_gets_a_second_try(learned, monkeypatch, repair):
    home, _, _ = learned
    disc = discuss.start(home, "all")["discussion"]
    text = view.portrait(home)["unsure"][0]["text"]
    good = {"settled": [{"text": text, "answer": "No."}]}
    bad = {"settled": [{"text": text[:-1], "answer": "No."}]}
    prompts = model(monkeypatch, drafted("No.", **good), drafted("Just books.", **bad), good if repair else bad)
    discuss.say(home, disc, "No.")
    said = discuss.say(home, disc, "Just books.")
    assert len(prompts) == 3 and "settled: give a question" in prompts[-1]
    assert bool(said["problem"]) != repair
    assert discuss.data(home, disc)["draft"]["n"] == (2 if repair else 1)


@pytest.mark.parametrize("size", [2, 12])
def test_long_context_keeps_whole_rows_from_both_sides(learned, finding, size):
    home, _, _ = learned
    stock = sys.modules["self_learn.portrait.findings"].stock(home)
    source = moments.jsonl(home / "user-findings.jsonl")[0]
    source["rests_on"] = {}
    newest = set()
    for n in range(size):
        key = f"um-{n:04x}"
        source["rests_on"][key] = {}
        entry = {"id": key, "title": f"Conclusion {n}.", "because": "Reason. " * 240}
        stock.entries[key] = entry
        support = 28 if n == 0 else 25
        for side, count in (("moments", support), ("against", 30 - support)):
            entry[side] = []
            for j in range(count):
                mid = f"mo-{len(stock.moments) + 100:08x}"
                entry[side].append(mid)
                stock.moments[mid] = {"id": mid, "at": f"2026-01-{j+1:02d}", "quote": f"{mid} " + "z" * 1000 + f" end-{mid}"}
            newest.add(mid)
    stock.predictions.clear()
    for j in range(61):
        stock.predictions[f"p{j}"] = {"at": "2026-01-10", "verdict": "different", "did": "x" * 1000}
    source["sets"]["p"]["ids"] = list(stock.predictions)
    source["exhibits"] = [{"kind": "pie", "sets": ["p"]}]
    for j in range(40):
        stock.decisions[str(j)] = {"from": ["um-0000"], "result": "not known", "because": "d" * 1000}
    text, shown, whole = discuss._finding_context(home, finding, source)
    assert len(text) <= 60_000 and all(f"Conclusion {n}." in text for n in range(size))
    assert newest <= shown and len(shown) < 30 * size
    assert shown == {i for i in stock.moments if f"end-{i}" in text}
    assert "x" * 1000 not in text
    for key in source["rests_on"]:
        for side, label in (("moments", "for"), ("against", "against")):
            ids = stock.entries[key][side]
            left = len(set(ids) - shown)
            assert f"{key} {label} ({left} left out)" in text
            assert [i for i in ids if i in shown] == ids[left:]
        # What is recorded as shown is a conclusion with both its lists in full, as they stand, and no other.
        lists = {"for": stock.entries[key]["moments"], "against": stock.entries[key]["against"]}
        assert whole.get(key) == (lists if {*lists["for"], *lists["against"]} <= shown else None)


def test_only_displayed_cases_get_full_predictions(learned, finding):
    home, _, ids = learned
    stock = sys.modules["self_learn.portrait.findings"].stock(home)
    source = moments.jsonl(home / "user-findings.jsonl")[0]
    source["sets"]["p"]["ids"].append(ids[1])
    source["exhibits"][0]["ids"] = [ids[0]]
    stock.predictions[ids[1]] = {"at": "2026-03-10T15:00:00Z", "verdict": "partly", "did": "An unshown choice."}
    text, _shown, _whole = discuss._finding_context(home, finding, source)
    assert "The repair was withdrawn." in text and "partly" in text and "2026-03-10" in text
    assert "An unshown choice." not in text


def test_hearing_stops_at_the_apply_that_made_this_conclusion(learned, finding, monkeypatch):
    home, entry, _ = learned
    disc = discuss.start(home, "finding", finding["id"])["discussion"]
    model(monkeypatch, drafted("Books.", entries=[line("a", [entry], "You mend books")]), "Maybe.")
    discuss.say(home, disc, "I mend books.")
    discuss.apply(home, disc, 1)
    made = page.data(home)["principles"][0]["id"]
    discuss.say(home, disc, "Maybe that is no longer me.")
    ids = later(home, 6, 50)
    prompts = model(monkeypatch, {"verdict": "stays", "why": "You still mend books."})
    challenge.hear(home, night(made, case(made, ids)), user_model.show(home)["containers"], moments.load(home).moments, "stamp")
    assert "I mend books." in prompts[0]
    assert "Maybe that is no longer me." not in prompts[0]


def test_say_picks_up_the_new_finding_without_start(learned, finding, monkeypatch):
    home, _, _ = learned
    disc = discuss.start(home, "finding", finding["id"])["discussion"]
    first = moments.jsonl(home / "user-findings.jsonl")[0]
    moments.append(home, home / "user-findings.jsonl", [{**first, "version": 2}], subject="updated")
    finding.update(version=2, headline="The books have changed.")
    prompts = model(monkeypatch, "Yes.")
    discuss.say(home, disc, "Why?")
    assert finding["headline"] in prompts[0] and discuss.data(home, disc)["version"] == 2


def test_reopened_question_can_be_answered_here(learned, finding, monkeypatch):
    home, _, _ = learned
    text = finding["settle"]["text"]
    other = discuss.start(home, "all")["discussion"]
    reply = drafted("No.", settled=[{"text": text, "answer": "No."}])
    model(monkeypatch, reply, reply)
    discuss.say(home, other, "No.")
    discuss.apply(home, other, 1)
    finding["settle"]["question"] = "answered"
    disc = discuss.start(home, "finding", finding["id"])["discussion"]
    discuss.undo(home, other)
    finding["settle"]["question"] = "open"
    said = discuss.say(home, disc, "No.")
    assert said["draft"] == 1 and not said["problem"]


@pytest.mark.parametrize("where", ["unsure", "earlier draft", "finding", "ambiguous"])
def test_same_words_cannot_answer_a_different_question(learned, finding, monkeypatch, where):
    home, _, _ = learned
    kind, ref = {"unsure": ("unsure", "0"), "finding": ("finding", finding["id"])}.get(where, ("all", None))
    disc = discuss.start(home, kind, ref)["discussion"]
    doc = view.portrait(home)
    question = doc["unsure"][0]
    reply = drafted("No.", settled=[{"text": question["text"], "answer": "No."}])
    model(monkeypatch, reply, reply)
    if where == "earlier draft":
        assert discuss.say(home, disc, "No.")["draft"] == 1
    if where == "ambiguous":
        doc["unsure"].append({**question, "id": "ask-24681357"})
    else:
        question["id"] = "ask-24681357"
    view.portrait_path(home).write_text(json.dumps(doc))
    if where == "ambiguous":
        assert discuss.check({"settled": [{"text": question["text"], "answer": "No."}]}, home)
    said = discuss.say(home, disc, "No, just books.")
    assert said["draft"] is None and "question" in said["problem"]


def test_missing_finding_cannot_start_a_conversation(learned, finding):
    home, _, _ = learned
    with pytest.raises(page.PageError, match="finding"):
        discuss.start(home, "finding", "find-ffffffff")


def test_the_session_is_told_the_names_the_owner_knows(learned, monkeypatch):
    home, _, _ = learned
    prompts = model(monkeypatch, "Which part?")
    discuss.say(home, discuss.start(home, "all")["discussion"], "Why?")
    told = " ".join((discuss.DOCTRINE + prompts[0]).split())
    assert "In every sentence they read, the reply and all the texts of the draft, self-learn is named and never called \"it\"" in told
    assert 'an entry of the model is "a conclusion", and a principle is "a perspective"' in told
