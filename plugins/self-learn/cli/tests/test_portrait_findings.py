"""A finding is a dated, checked sentence. Its facts cannot drift underneath it."""

import json
import time
from pathlib import Path

import pytest

from self_learn import cli, gitops, settings, user_model
from self_learn.portrait import call, discuss, findings, foresight, moments, outcomes, page, view, voice
from self_learn.portrait.findings_types import Thread
from self_learn.primitives import chrono, locks
from support import make_home

A, B = "um-1a2b", "um-2a3b"
F = "find-1111aaaa"
NOW = "2026-12-26T12:00:00Z"
IDS = [f"mo-{n:08x}" for n in range(5)]
FIXTURE = json.loads((Path(__file__).resolve().parents[4] /
                      "docs/specs/self-learn/fixtures/user-findings.json").read_text())


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    actual = chrono.now_iso
    monkeypatch.setattr(chrono, "now_iso", lambda now=None: actual(now) if now else NOW)
    entry = dict(id=A, status="CURRENT", title="You repair books.", moments=IDS[:3],
                 against=[IDS[3]], acted_on="repaired a book", acted_against="bought a copy")
    other = dict(id=B, status="CURRENT", title="You buy paperbacks.")
    monkeypatch.setattr(user_model, "show", lambda home: {"containers": {"B": [entry], "F": [other]}})
    moments.append(home, moments.path(home), [
        dict(op="moment", id=i, at="2026-12-07T04:16:00Z", quote="Bind it again.")
        for i in IDS], subject="Read the moments")
    decisions = [{"case": f"case-{n:08x}", "actor": "steward", "from": [key],
                  "at": f"2026-11-{day}T12:00:00Z", "result": result}
                 for n, (day, key, result) in enumerate([(10, A, "stood"), (12, A, "not known"),
                                                        (14, B, "stood"), (15, B, "stood"), (16, B, "stood")])]
    monkeypatch.setattr(outcomes, "decisions", lambda home: decisions)
    prediction = dict(moment=IDS[0], at=NOW, verdict="different", guessed="You would glue it.",
                      did="You sewed it.", topic="the binding",
                      outcome=dict(kind="kept", at=NOW, counted={}, text="You already said so."))
    monkeypatch.setattr(foresight, "rows", lambda home: [prediction])
    return home, entry, decisions, prediction


def offer():
    return dict(id=F, version=1, at=NOW, first_at=NOW, run="frun-1234abcd",
                issue="Repairs", text=dict(headline="You repair books.", consequence="The steward waited in {count:d} decisions.",
                                           lead="{count:a} moments since {first:a}.", settle=None),
                sets={"a": dict(kind="moments", rule=dict(of=A, side="for")),
                      "b": dict(kind="moments", rule=dict(of=A, side="against")),
                      "d": dict(kind="decisions", rule=dict(of=A)),
                      "p": dict(kind="predictions", rule=dict(verdict="different"))},
                exhibits=[dict(kind="pie", of=A, sets=["a", "b"]),
                          dict(kind="cases", sets=["p"])], readings={}, ranks={})


def pie_offer():
    spec = offer()
    spec["sets"] = {k: spec["sets"][k] for k in ("a", "b")}
    spec["text"]["consequence"] = "The steward waited."
    spec["exhibits"] = spec["exhibits"][:1]
    return spec


def finished(home, **kw):
    row, faults = findings.resolve(findings.stock(home), {**offer(), **kw})
    assert not faults, faults
    return findings.compose(row)


def test_rank_is_over_the_named_days(world):
    home, *_ = world
    def rank(day):
        return finished(home, ranks={"p": dict(subject=A, measure="decisions", actor="steward",
                                               window=["2026-11-01", f"2026-11-{day}"])},
                        text={**offer()["text"], "lead": "The steward went by this {rank:p}."})["shown"]["lead"]
    assert "more than" in rank(13) and "between 1 November and 13 November" in rank(13)
    assert "second" in rank(17) and "17 November" in rank(17)


def test_local_day(world, monkeypatch):
    home, *_ = world
    if hasattr(time, "tzset"):
        with monkeypatch.context() as patch:
            patch.setenv("TZ", "PST8")
            time.tzset()
            try:
                assert finished(home)["shown"]["lead"] == "3 moments since 6 December."
            finally:
                patch.undo()
                time.tzset()
    else:
        assert moments.day_words("2026-12-07T04:16:00Z") in finished(home)["shown"]["lead"]


def test_check_and_commit(world):
    home, entry, decisions, _ = world
    before = findings.stock(home)
    row = finished(home)
    assert "not known" in findings.rows_for_check(before, row)
    assert findings.changes(before, row) == ([], [])
    decisions[0]["result"] = "reversed"

    def make(book, fresh):
        assert locks.held_here(gitops.commit_lock_path(home))
        assert fresh.digest != before.digest and findings.sort_changes(fresh, row)[1] == [decisions[0]["case"]]
        return [finished(home)]

    stored = findings.commit(home, make, subject="Write a finding")
    assert moments.jsonl(home / "user-findings.jsonl") == stored
    assert stored[0]["shown"]["exhibits"][1]["cases"][0]["now"] == "You already said so."


def test_chosen_examples_and_reading(world):
    home, entry, _, _ = world
    reading = dict(set="a", text="you asked for a repair", yes=IDS[:2], no=[], unclear=[IDS[2]])
    spec = offer()
    spec["exhibits"][0]["reading"] = "r"
    spec["text"]["lead"] = "{share:r}."
    row = finished(home, **{**spec, "readings": {"r": reading}})
    assert row["shown"]["lead"] == "two of the three."
    assert len(row["shown"]["exhibits"][0]["reading"]["exceptions"]) == 1
    entry.update(against=[], moments=IDS)
    spec = offer()
    spec["sets"]["a"].update(rule={"chosen": True, "from": dict(of=A, side="for")}, ids=IDS[:2])
    row = finished(home, sets={"a": spec["sets"]["a"], "d": spec["sets"]["d"]},
                   exhibits=[dict(kind="one_side", of=A, sets=["a"])])
    side, = row["shown"]["exhibits"]
    assert side["examples"] and side["of"] == 5 and len(side["quotes"]) == 2
    assert row["shown"]["lead"].startswith("5 moments")
    assert "2 of 5, picked by the writer" in findings.rows_for_check(findings.stock(home), row)


def test_refusals(world):
    home, entry, decisions, prediction = world
    stock = findings.stock(home)
    assert findings.resolve(stock, offer())[0]
    assert findings.resolve(stock._replace(held=frozenset([A])), offer())[1]
    for bad in ('"Bind it."', "{count:missing}", "{quote:mo-00000004}", "x" * 40_001):
        assert findings.resolve(stock, dict(offer(), text={**offer()["text"], "lead": bad}))[1]
    prediction.pop("outcome")
    assert findings.resolve(findings.stock(home), offer())[1]
    pie = pie_offer()
    assert findings.resolve(findings.stock(home), pie)[0]
    entry["moments"].pop()
    assert findings.resolve(findings.stock(home), pie)[1]
    entry.update(moments=IDS, against=[])
    assert findings.resolve(findings.stock(home), pie)[1]
    entry.update(moments=IDS[:3], against=IDS[3:])
    stock = findings.stock(home)
    assert findings.resolve(stock, pie)[0]
    for m in stock.moments.values():
        m["at"] = "2025-01-01"
    row, faults = findings.resolve(stock, pie)
    assert row is None and faults and "last 30 days" in faults[0]


def write(home, *rows):
    return findings.commit(home, lambda b, s: list(rows), subject="Record findings")


def run(at=NOW):
    return dict(op="run", at=at, run="frun-1234abcd", kind="night", wrote=True, checked={},
                stock="a" * 64, calls=1, offered=0, refused=0, kept=0, chars={})


@pytest.mark.parametrize("event", ["side", "off", "void"])
def test_gone_while_the_conclusion_reads_the_same(world, event):
    home, entry, decisions, prediction = world
    write(home, finished(home))
    assert findings.page(home)["open"]["id"] == F
    if event == "side":
        entry["against"].append(entry["moments"].pop())
    elif event == "off":
        decisions[0]["from"] = []
    else:
        del prediction["outcome"]["counted"]  # already learned from, so "kept" is void
    result = findings.page(home, F)
    assert result["open"]["state"] == "withdrawn" and not result["findings"]
    assert findings.earlier(home)["rows"][0]["id"] == F


def test_addition_does_not_recompose(world):
    home, entry, *_ = world
    write(home, finished(home))
    before = findings.page(home)["open"]
    entry["moments"].append(IDS[4])
    after = findings.page(home)["open"]
    assert after["changed"] and after["lead"] == before["lead"]
    assert after["exhibits"][0]["slices"][0]["n"] == 3
    write(home, finished(home, version=2))
    assert findings.page(home)["open"]["exhibits"][0]["slices"][0]["n"] == 4


def test_back_is_for_one_ending(world, monkeypatch):
    home, *_ = world
    monkeypatch.setattr(settings, "agent_caller", lambda: False)
    write(home, finished(home))
    findings.put_away(home, F)
    assert findings.page(home, F)["open"]["can"]["back"]
    assert findings.resolve(findings.stock(home), offer())[1]
    findings.back(home, F)
    assert findings.page(home)["open"]["id"] == F
    findings.put_away(home, F)
    rows = moments.jsonl(findings.path(home))
    assert rows[-1]["end"] != rows[-2]["end"] == rows[-3]["end"]
    write(home, rows[-2])
    assert findings.page(home, F)["open"]["state"] == "put_away"
    assert not findings.page(home)["findings"]


@pytest.mark.parametrize("act", ["put_away", "back"])
def test_agent_refused(world, monkeypatch, act):
    home, *_ = world
    write(home, finished(home))
    monkeypatch.setattr(settings, "agent_caller", lambda: True)
    with pytest.raises(page.PageError, match="Only the person"):
        getattr(findings, act)(home, F)


def test_undo_after_another_took_the_place(world, monkeypatch):
    home, entry, *_ = world
    row = finished(home)
    others = [finished(home, id=f"find-{n:08x}", first_at=NOW) for n in range(4)]
    write(home, row)
    applied = dict(at=NOW, draft=1, touched=[A], answered=[], summary="You changed the conclusion.")
    threads = {F: Thread("disc-1234abcd", F, 1, NOW, False, applied)}
    monkeypatch.setattr(discuss, "finding_threads", lambda _: threads, raising=False)
    entry["status"] = "LAPSED"
    assert findings.page(home)["open"]["state"] == "settled"
    write(home, dict(op="ended", id=F, end="fend-1234abcd", at=NOW, why="settled", version=1,
                     by="self-learn", detail=None), *others, run("2026-12-26T12:01:00Z"))
    assert findings.earlier(home)["rows"][0]["state"] == "settled"
    threads[F] = threads[F]._replace(settled=None)
    entry.update(status="CURRENT", r=3)
    result = findings.page(home, F)
    assert len(result["findings"]) == 4 and not result["open"]["on_page"]
    assert result["open"]["state"] == "standing"
    assert findings.earlier(home)["rows"][0]["id"] == F


def test_thread_protects_snapshot_and_question_has_two_keys(world, monkeypatch):
    home, entry, *_ = world
    q = {"id": "ask-1234abcd", "text": "For toys too?", "beliefs": [A]}
    doc = dict(unsure=[q])
    monkeypatch.setattr(view, "portrait", lambda _: doc)
    write(home, finished(home, question=findings.stock(home).questions[0]))
    threads = {F: Thread("disc-1234abcd", F, 1, "2026-11-01T00:00:00Z", True, None)}
    monkeypatch.setattr(discuss, "finding_threads", lambda _: threads, raising=False)
    assert findings.page(home)["open"]["settle"]["question"] == "open"
    entry["against"].clear()
    doc["unsure"] = [dict(q, id="ask-00000000")]
    opened = findings.page(home)["open"]
    assert opened["changed"] and opened["settle"]["question"] == "changed"
    doc.update(unsure=[], settled=[q])
    assert findings.page(home)["open"]["settle"]["question"] == "answered"
    threads[F] = threads[F]._replace(draft_open=False)
    assert findings.page(home, F)["open"]["state"] == "withdrawn"


def test_command_in_all_five_states(world, monkeypatch, capsys):
    home, *_ = world
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))

    def read(expected, **args):
        capsys.readouterr()
        rc = cli.main(["read", "user-findings", "--args", json.dumps(args)])
        captured = capsys.readouterr()
        assert rc == 0, captured.err
        got = json.loads(captured.out)
        assert got["state"] == expected
        assert got.keys() == FIXTURE[args.get("view", "page")].keys()
        if expected != "ok":
            assert got["message"] and got["open"] is None and not got["findings"]
        return got

    read("waiting")
    config = home / "config.yaml"
    config.write_text("user_model:\n  enabled: false\n")
    read("off")
    config.write_text("user_model:\n  enabled: true\n")
    folder = call.cache_dir(home)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "state.json").write_text(json.dumps(dict(attempt=1, problem="Reading stopped.")))
    read("failed")
    write(home, run())
    read("nothing")
    (folder / "findings-state.json").write_text(json.dumps(dict(at=NOW, reason="no_model")))
    read("failed")
    write(home, finished(home))
    result = read("ok")
    assert result["notice"] and result["open"].keys() == FIXTURE["page"]["open"].keys()
    assert result["findings"][0].keys() == FIXTURE["page"]["findings"][0].keys()
    assert read("ok", open="find-00000000")["open"] is None
    assert voice.named(F, {}) == "a finding"
    monkeypatch.setattr(settings, "agent_caller", lambda: False)
    findings.put_away(home, F)
    assert read("ok", view="earlier")["rows"][0].keys() == FIXTURE["earlier"]["rows"][0].keys()


def test_prediction_pie_counts_waiting_cases_and_warns_about_prior_knowledge(world, monkeypatch):
    home, _, _, prediction = world
    guesses = [dict(prediction, moment=i, verdict=v, outcome=None) for i, v in
               zip(IDS, ("same", "partly", "partly", "different", "different"))]
    monkeypatch.setattr(foresight, "rows", lambda home: guesses)
    row = finished(home, sets={"a": dict(kind="predictions", rule={})}, text=pie_offer()["text"],
                   exhibits=[dict(kind="pie", sets=["a"])])
    pie, = row["shown"]["exhibits"]
    assert pie.keys() == FIXTURE["page"]["open"]["exhibits"][2].keys()
    assert [(s["key"], s["n"]) for s in pie["slices"]] == [("same", 1), ("partly", 2), ("different", 2)]
    assert pie["note"].startswith("All 5 were")


@pytest.mark.parametrize("side, group", [("for", "a"), ("against", "b")])
def test_a_reading_beside_a_pie_names_the_side_it_was_judged_on(world, side, group):
    home, entry, _, _ = world
    entry.update(moments=IDS[:2], against=IDS[2:])
    spec = pie_offer()
    spec["text"]["lead"] = "The steward waited then."
    spec["exhibits"][0]["reading"] = "r"
    judged = entry["moments" if side == "for" else "against"]
    row = finished(home, **{**spec, "readings": {"r": dict(set=group, text="you asked for a repair", yes=judged, no=[], unclear=[])}})
    pie, = row["shown"]["exhibits"]
    example = next(e["reading"] for e in FIXTURE["page"]["open"]["exhibits"] if e["reading"] is not None)
    assert pie["reading"]["side"] == side and pie["reading"].keys() == example.keys()
    entry.update(moments=IDS, against=[])
    spec = dict(spec, sets={"a": spec["sets"]["a"]}, exhibits=[dict(kind="one_side", of=A, sets=["a"], reading="r")])
    row = finished(home, **{**spec, "readings": {"r": dict(set="a", text="you asked for a repair", yes=IDS, no=[], unclear=[])}})
    assert row["shown"]["exhibits"][0]["reading"].keys() == {"text", "exceptions"}


def test_cases_name_their_result_only_when_they_share_it(world, monkeypatch):
    home, _, _, prediction = world
    verdicts = ("same", "partly", "different", "different")
    monkeypatch.setattr(foresight, "rows", lambda home: [dict(prediction, moment=i, verdict=v) for i, v in zip(IDS, verdicts)])

    def cases(rule, ids=None):
        row = finished(home, sets={"p": dict(kind="predictions", rule=rule)}, text=pie_offer()["text"] | {"lead": "The steward waited."},
                       exhibits=[dict(kind="cases", sets=["p"], **({"ids": ids} if ids else {}))])
        return row["shown"]["exhibits"][0]

    for verdict in ("same", "partly", "different"):
        shown = cases(dict(verdict=verdict))
        assert (shown["result"], shown["of"]) == (verdict, verdicts.count(verdict))
        assert shown.keys() == next(e for e in FIXTURE["page"]["open"]["exhibits"] if e["kind"] == "cases").keys()
    mixed = cases({}, IDS[1:3])
    assert "result" not in mixed and len(mixed["cases"]) == 2
    alike = cases({}, IDS[2:4])  # of all four predictions, so what they are "of" is not that result's count
    assert (alike["result"], alike["of"]) == ("different", 4)


def test_places_and_history(world, monkeypatch):
    home, *_ = world
    monkeypatch.setattr(settings, "agent_caller", lambda: False)
    first = finished(home, first_at="2026-11-01T12:00:00Z")
    second = finished(home, id="find-aaaa1111", first_at="2026-11-02T12:00:00Z")
    others = [finished(home, id=f"find-{i:08x}") for i in range(3)]
    write(home, first, second, *others[:2])
    fresh = findings.stock(home)
    assert not findings.make_way(fresh.book, fresh, 0)
    assert [r["id"] for r in findings.make_way(fresh.book, fresh, 1)] == [F]
    findings.put_away(home, F)
    write(home, others[-1])
    result = findings.back(home, F)
    assert not result["on_page"] and "full" in result["message"]
    findings.put_away(home, second["id"])
    assert findings.page(home, F)["open"]["on_page"]
    findings.put_away(home, F)
    history = findings.earlier(home, limit=1)
    assert history["next"] and len(history["rows"]) == 1
    more = findings.earlier(home, before=history["next"], limit=1)
    assert more["next"] is None and {history["rows"][0]["id"], more["rows"][0]["id"]} == {F, second["id"]}


@pytest.mark.parametrize("odd", ["kind", "rule", "rank", "marks", "basis", "question"])
def test_future_row_cannot_break_other_findings(world, odd):
    home, *_ = world
    bad = finished(home, version=2)
    spec = bad["sets"]["a"]
    if odd == "kind":
        spec["kind"] = "sessions"
    elif odd == "rule":
        spec["rule"]["extra"] = True
    elif odd == "rank":
        bad["ranks"]["r"] = dict(subject=A, measure="sessions", values={A: 1}, window=["2026-11-01", "2026-11-30"])
    elif odd == "marks":
        del spec["marks"]
    elif odd == "basis":
        bad["rests_on"][A] = "earlier"
    else:
        bad["question"] = {"key": "ask-1234abcd"}
        bad["shown"]["settle"] = {"text": "For toys too?"}
    bad["inputs"] = findings._digest([bad[k] for k in ("sets", "ranks", "rests_on", "question")])
    good = finished(home, id="find-aaaaaaaa")
    write(home, good, bad)
    assert [h["id"] for h in findings.page(home)["findings"]] == [good["id"]]
    assert findings.page(home, F)["open"] is None
    assert findings.earlier(home)["rows"] == []


@pytest.mark.parametrize("why,state", [("evidence", "withdrawn"), ("made_way", "made_way")])
def test_back_preserves_earlier_ending(world, monkeypatch, why, state):
    home, *_ = world
    monkeypatch.setattr(settings, "agent_caller", lambda: False)
    row = finished(home)
    write(home, row, findings.ended(row, why))
    assert findings.page(home, F)["open"]["state"] == state
    threads = {F: Thread("disc-1234abcd", F, 1, NOW, False, None)}
    monkeypatch.setattr(discuss, "finding_threads", lambda _: threads, raising=False)
    findings.put_away(home, F)
    findings.back(home, F)
    assert findings.page(home)["open"]["id"] == F
    threads.clear()
    assert findings.page(home, F)["open"]["state"] == state


def test_put_away_wins_then_back_reveals_failed_check(world, monkeypatch):
    home, entry, *_ = world
    monkeypatch.setattr(settings, "agent_caller", lambda: False)
    row = finished(home)
    write(home, row)
    findings.put_away(home, F)
    write(home, findings.ended(row, "evidence"))
    assert findings.page(home, F)["open"]["state"] == "put_away"
    assert findings.resolve(findings.stock(home), offer())[1]
    entry["moments"].append(IDS[4])
    thread = Thread("disc-1234abcd", F, 1, NOW, False, None)
    monkeypatch.setattr(discuss, "finding_threads", lambda _: {F: thread}, raising=False)
    findings.back(home, F)
    assert "could no longer confirm" in findings.page(home)["open"]["changed"]


@pytest.mark.parametrize("change", [dict(result="stood"), dict(answer=dict(at=NOW, by="overseer", result="not known"))], ids=["its result", "only its judge"])
def test_unused_decision_waits_for_check(world, change):
    """What is stored of it does not tell which of these it was, so the page does not either."""
    home, _, decisions, _ = world
    row = finished(home, **pie_offer())
    write(home, row)
    decisions[1].update(change)
    assert findings.changes(findings.stock(home), row) == ([], [decisions[1]["case"]])
    opened = findings.page(home)["open"]
    assert opened["state"] == "standing"
    assert opened["changed"] == f"What is recorded of a decision made from this conclusion has changed since {moments.day_words(NOW)}."


def test_old_rows_cannot_revive_a_dismissed_finding(world):
    home, _, decisions, _ = world
    row = finished(home, **pie_offer())
    write(home, row, findings.ended(row, "put_away"))
    spec = pie_offer()
    spec["sets"]["d"] = offer()["sets"]["d"]
    spec["text"]["lead"] += " The steward made {count:d} decisions."
    assert findings.resolve(findings.stock(home), spec)[1]
    decisions.append(dict(decisions[0], case="case-aaaaaaaa", at="2026-12-26T12:01:00Z"))
    assert findings.resolve(findings.stock(home), spec)[0]


def test_late_read_of_an_older_moment_counts_as_new(world):
    home, entry, *_ = world
    row = finished(home, **pie_offer())
    write(home, row, findings.ended(row, "put_away"))
    entry["moments"].append(IDS[4])
    assert findings.resolve(findings.stock(home), pie_offer())[0]


def test_refuse_unused_set(world):
    home, *_ = world
    spec = pie_offer()
    spec["sets"]["d"] = offer()["sets"]["d"]
    row, faults = findings.resolve(findings.stock(home), spec)
    assert row and not faults
    with pytest.raises(ValueError, match="unused sets"):
        findings.compose(row)
    row["text"]["lead"] = "The steward made {count:d} decisions."
    assert findings.compose(row)["shown"]["lead"] == "The steward made 2 decisions."


def test_last_kept_finding_has_left(world):
    home, *_ = world
    row = finished(home)
    write(home, row, dict(run(), kept=1), findings.ended(row, "put_away"))
    answer = findings.page(home)
    assert answer["state"] == "nothing" and answer["message"] == "No finding is on the page now."
    assert answer["has_earlier"] is True


def test_title_ends_the_sentence_once(world):
    home, *_ = world
    text = dict(offer()["text"], lead="The conclusion is {title:um-1a2b}. The steward waited.")
    assert finished(home, text=text)["shown"]["lead"] == "The conclusion is “You repair books.” The steward waited."


def test_reopening_a_conversation_waits_for_a_place(world, monkeypatch):
    home, *_ = world
    row = finished(home, first_at="2026-10-01T12:00:00Z")
    others = [finished(home, id=f"find-{i:08x}") for i in range(4)]
    write(home, row, findings.ended(row, "made_way"), *others)
    thread = Thread("disc-1234abcd", F, 1, NOW, False, None)
    monkeypatch.setattr(discuss, "finding_threads", lambda _: {F: thread}, raising=False)
    answer = findings.page(home, F)
    assert {h["id"] for h in answer["findings"]} == {r["id"] for r in others}
    assert not answer["open"]["on_page"] and answer["open"]["conversation"]["id"] == thread.disc


def test_earlier_orders_by_known_change(world):
    home, entry, *_ = world
    old = finished(home, at="2026-12-21T12:00:00Z")
    second = finished(home, **dict(pie_offer(), id="find-aaaaaaaa"))
    write(home, old, second, findings.ended(second, "made_way"))
    changed = "2026-12-27T12:00:00Z"
    entry.update(status="LAPSED", lapsed_at=changed)
    rows = findings.earlier(home)["rows"]
    assert [(r["id"], r["ended_at"]) for r in rows] == [(F, changed), (second["id"], NOW)]


def test_a_decision_that_left_its_set_dates_the_loss(world):
    home, _, decisions, _ = world
    spec = offer()
    spec["sets"]["d"]["rule"]["result"] = "stood"
    write(home, finished(home, **spec))
    changed = "2026-12-27T12:00:00Z"
    decisions[0].update(result="reversed", answer={"result": "reversed", "at": changed})
    assert [(r["id"], r["ended_at"]) for r in findings.earlier(home)["rows"]] == [(F, changed)]


def test_later_reversal_cannot_date_an_earlier_missing_moment(world):
    home, entry, decisions, _ = world
    write(home, finished(home))
    entry["against"].clear()
    assert findings.earlier(home)["rows"][0]["ended_at"] is None
    decisions[0].update(result="reversed", answer={"result": "reversed", "at": "2026-12-27T12:00:00Z"})
    assert findings.earlier(home)["rows"][0]["ended_at"] is None


def test_declared_conditions_do_not_compete(world, monkeypatch):
    home, *_ = world
    containers = user_model.show(home)["containers"]
    containers["E"] = [dict(id="um-cccc", status="CURRENT", title="You have a book press.")]
    monkeypatch.setattr(user_model, "show", lambda _: {"containers": containers})
    row = finished(home, ranks={"r": dict(subject=A, measure="decisions", window=["2026-11-01", "2026-11-13"])},
                   text=dict(offer()["text"], lead="{rank:r}."))
    assert "other 1 " in row["shown"]["lead"] and row["ranks"]["r"]["among"] == 2


def test_typed_quote_precedes_clicked_option(world):
    home, *_ = world
    m = dict(moments.load(home).moments[IDS[0]], quote="Not the glue, sew it.", picked="Use glue")
    moments.append(home, moments.path(home), [m], subject="Record typed words and option")
    shown = finished(home, text=dict(offer()["text"], lead="{quote:mo-00000000}"))["shown"]
    assert shown["lead"] == "“Not the glue, sew it.”"
    assert dict(at=moments.local_day(m["at"]).isoformat(), text=m["quote"], picked=False) in (
        shown["exhibits"][0]["slices"][0]["quotes"])


def test_compact_days_rank_the_same_decisions(world):
    home, *_ = world
    rank = dict(subject=A, measure="decisions", window=["20261101", "20261113"])
    row = finished(home, ranks={"r": rank}, text=dict(offer()["text"], lead="{rank:r}."))
    assert "more than" in row["shown"]["lead"]
    assert row["ranks"]["r"]["window"] == ["2026-11-01", "2026-11-13"]


@pytest.mark.parametrize("change", [{"status": "LAPSED"}, {"title": "You replace books."}])
def test_a_lost_conclusion_withdraws_and_a_reworded_one_waits_for_the_check(world, change):
    home, entry, *_ = world
    write(home, finished(home))
    entry.update(change)
    opened = findings.page(home, F)["open"]
    assert (opened["state"], opened["on_page"]) == (("standing", True) if "title" in change else ("withdrawn", False))
    assert opened["changed"]


def test_joint_rank_then_rival_pulls_ahead(world):
    home, _, decisions, _ = world
    decisions.pop()
    rank = dict(subject=A, measure="decisions", window=["2026-11-01", "2026-11-30"])
    row = finished(home, ranks={"r": rank}, text=dict(offer()["text"], lead="{rank:r}."))
    assert "joint first" in row["shown"]["lead"]
    decisions.append(dict(decisions[-1], case="case-ffffffff"))
    assert findings.changes(findings.stock(home), row) == ([], ["r"])


@pytest.mark.parametrize("unclear", [[], IDS[1:3]])
def test_share_needs_one_verdict_per_member(world, unclear):
    home, *_ = world
    spec = offer()
    spec["text"]["lead"] = "{share:r}"
    spec["readings"]["r"] = dict(set="a", text="you asked for a repair", yes=IDS[:2], no=[], unclear=unclear)
    row, faults = findings.resolve(findings.stock(home), spec)
    assert not faults
    with pytest.raises(ValueError, match="exactly once"):
        findings.compose(row)


def test_same_moment_cannot_count_on_both_sides(world):
    home, entry, *_ = world
    entry["against"].append(IDS[0])
    assert "both sides" in findings.resolve(findings.stock(home), offer())[1][0]


def test_settled_does_not_repeat_and_put_away_wins(world, monkeypatch):
    home, *_ = world
    row = finished(home)
    write(home, row)
    thread = Thread("disc-1234abcd", F, 1, NOW, False, dict(at=NOW, touched=[A], answered=[]))
    monkeypatch.setattr(discuss, "finding_threads", lambda _: {F: thread}, raising=False)
    assert findings.page(home)["open"]["state"] == "settled"
    assert "Already settled" in findings.resolve(findings.stock(home), offer())[1][0]
    write(home, findings.ended(row, "put_away"))
    assert findings.page(home, F)["open"]["state"] == "put_away"


def test_offer_cannot_substitute_a_changed_question(world, monkeypatch):
    home, *_ = world
    q = {"id": "ask-1234abcd", "text": "For toys too?"}
    monkeypatch.setattr(view, "portrait", lambda _: dict(unsure=[q]))
    old = findings.stock(home).questions[0]
    q["text"] = "For games?"
    assert "question has changed" in findings.resolve(findings.stock(home), dict(offer(), question=old))[1][0]


def test_protected_first_until_fourteen_days(world, monkeypatch):
    home, *_ = world
    first = finished(home, id="find-11111111", first_at="2026-11-01T00:00:00Z")
    write(home, first, finished(home))
    threads = {F: Thread("disc-1234abcd", F, 1, "2026-12-12T12:00:01Z", False, None)}
    monkeypatch.setattr(discuss, "finding_threads", lambda _: threads, raising=False)
    assert findings.page(home)["open"]["id"] == F
    threads[F] = threads[F]._replace(last_said="2026-12-12T12:00:00Z")
    answer = findings.page(home)
    assert answer["open"]["id"] == first["id"] and not answer["findings"][1]["talking"]


def test_make_way_only_if_old_enough_and_unprotected(world, monkeypatch):
    home, *_ = world
    write(home, finished(home, first_at="2026-12-12T12:00:00Z"),
          *(finished(home, id=f"find-{i:08x}", first_at="2026-12-12T12:00:01Z") for i in range(3)))
    thread = Thread("disc-1234abcd", F, 1, NOW, False, None)
    monkeypatch.setattr(discuss, "finding_threads", lambda _: {F: thread}, raising=False)
    fresh = findings.stock(home)
    assert findings.make_way(fresh.book, fresh, 1) == []
    fresh.book.threads.clear()
    assert [e["id"] for e in findings.make_way(fresh.book, fresh, 2)] == [F]


@pytest.mark.parametrize("by,why", [("self-learn", "put_away"), ("you", "evidence")])
def test_back_requires_owner_and_put_away(world, by, why):
    home, *_ = world
    row = finished(home)
    end = findings.ended(row, why)
    write(home, row, end, dict(op="back", id=F, end=end["end"], at=NOW, by=by))
    assert findings.book(home).closed(row) == why


def test_off_hides_stored_findings(world):
    home, *_ = world
    write(home, finished(home))
    assert findings.page(home)["open"]["id"] == F
    (home / "config.yaml").write_text("user_model:\n  enabled: false\n")
    answer = findings.page(home, F)
    assert answer["state"] == "off" and answer["open"] is None and not answer["findings"]


@pytest.mark.parametrize("filled", [["unknown"], "unknown", None, {"{count:a}": 3}])
def test_a_version_whose_slots_cannot_be_read_is_passed_over(world, filled):
    home, *_ = world
    good, bad = finished(home), finished(home, version=2)
    write(home, good, {**bad, "filled": filled})
    opened = findings.page(home)["open"]
    assert opened["version"] == 1 and findings.changes(findings.stock(home), findings.book(home).findings[F]) == ([], [])


def _slice(e, **change):
    e["slices"][0].update(change)


@pytest.mark.parametrize("damage", [
    lambda e: _slice(e, n=999), lambda e: _slice(e, key="against"), lambda e: e["slices"].reverse(), lambda e: e["slices"].pop(),
    lambda e: e.update(kind="one_side"), lambda e: _slice(e, examples=True), lambda e: _slice(e, quotes=[]), lambda e: e.pop("slices")],
    ids=["a count", "a side", "the order", "one missing", "another kind", "examples of all", "no quotes", "no slices"])
def test_a_version_whose_pie_is_not_what_its_sets_hold_is_passed_over(world, damage):
    home, entry, *_ = world
    entry.update(moments=IDS[:2], against=IDS[2:])
    good, bad = finished(home, **pie_offer()), json.loads(json.dumps(finished(home, **{**pie_offer(), "version": 2})))
    damage(bad["shown"]["exhibits"][0])
    write(home, good, bad)
    opened = findings.page(home)["open"]
    assert opened["version"] == 1 and [s["n"] for s in opened["exhibits"][0]["slices"]] == [2, len(IDS) - 2]


@pytest.mark.parametrize("damage", [
    lambda e: e.update(of=999), lambda e: e.update(words="All 999 moments speak for this. None speaks against it.")], ids=["the number", "the words"])
def test_a_version_whose_one_side_is_not_what_its_set_holds_is_passed_over(world, damage):
    home, entry, *_ = world
    entry.update(against=[], moments=IDS)
    spec = offer()
    more = dict(sets={k: spec["sets"][k] for k in ("a", "d")}, exhibits=[dict(kind="one_side", of=A, sets=["a"])])
    good, bad = finished(home, **more), json.loads(json.dumps(finished(home, **more, version=2)))
    damage(bad["shown"]["exhibits"][0])
    write(home, good, bad)
    assert findings.page(home)["open"]["version"] == 1


@pytest.mark.parametrize("damage", [
    lambda r: r.pop("exhibits"), lambda r: r.update(exhibits=[]), lambda r: r.update(exhibits=["pie"]), lambda r: r["exhibits"].append(r["exhibits"][0]),
    lambda r: r["exhibits"][0].update(sets=["nothing"]), lambda r: r["exhibits"][0].update(sets=[]), lambda r: r["exhibits"][0].pop("kind"),
    lambda r: r["text"].pop("headline"), lambda r: r["text"].update(lead=None), lambda r: r["text"].update(consequence=" "),
    lambda r: r["text"].update(settle=3), *(lambda r, ids=ids: r["exhibits"][1].update(ids=ids) for ids in ([{}], ["mo-ffffffff"], [7], IDS[0][:1]))])
def test_a_version_that_cannot_be_renewed_is_passed_over(world, damage):
    home, *_ = world
    bad = json.loads(json.dumps(finished(home, version=2)))
    damage(bad)
    write(home, finished(home), bad)
    assert findings.page(home)["open"]["version"] == 1


def test_highest_sound_version_wins(world):
    home, *_ = world
    damaged = finished(home, version=3)
    del damaged["shown"]["headline"]
    write(home, finished(home, version=2), finished(home), damaged)
    assert findings.page(home)["open"]["version"] == 2


def test_an_empty_page_says_when_writing_is_switched_off(world, monkeypatch):
    home, *_ = world
    assert findings.page(home)["message"] == "Self-learn has not written any findings yet."
    monkeypatch.setenv("SELF_LEARN_OVERRIDE_USER_MODEL_FINDINGS_RUNS_PER_WEEK", "0")
    assert findings.page(home)["message"].startswith("Writing findings is switched off")


def test_writer_hold_and_finished_failure_sentence(world):
    home, *_ = world
    cache = call.cache_dir(home) / "findings-state.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    held = dict(at=NOW, kind="night", reason=None, problem=None, held="write_limit")
    cache.write_text(json.dumps(held))
    assert findings.page(home)["state"] == "waiting"
    problem = "The model's answers about a finding on your page could not be used."
    cache.write_text(json.dumps(dict(held, reason="unusable", problem=problem, held=None)))
    failure = findings.page(home)
    message = f"Self-learn could not write or check findings on {moments.day_words(NOW)}. {problem}"
    assert failure["state"] == "failed" and failure["message"] == message
    write(home, finished(home))
    assert findings.page(home)["notice"] == message
    cache.write_text(json.dumps(held))
    assert findings.page(home)["notice"] is None


def test_judge_is_evidence_for_a_counted_decision(world):
    home, _, decisions, _ = world
    d = decisions[0]
    d["answer"] = {"at": NOW, "by": "overseer", "result": "stood"}
    d["events"] = [d["answer"]]
    row = finished(home)
    checked = json.loads(findings.rows_for_check(findings.stock(home), row))["evidence"][A]["decisions"]
    assert checked[d["case"]]["actor"] == "steward"
    assert checked[d["case"]]["answer"] == {"by": "overseer", "result": "stood"}
    assert checked[decisions[1]["case"]]["answer"] is None
    d["answer"]["by"] = "human"
    assert findings.sort_changes(findings.stock(home), row) == ([], [d["case"]], [])


def test_repeated_ruling_leaves_decision_unchanged(world):
    home, _, decisions, _ = world
    d = decisions[0]
    d["answer"] = dict(at=NOW, by="overseer", result="stood")
    d["events"] = [d["answer"]]
    row = finished(home)
    d["answer"] = dict(d["answer"], at="2026-12-27T12:00:00Z")
    d["events"].append(d["answer"])
    assert findings.changes(findings.stock(home), row) == ([], [])
