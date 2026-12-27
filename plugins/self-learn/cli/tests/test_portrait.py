"""The model of the user learned from conversations (S-253, 02 §3a.14).

What would hurt: crediting the person with words they did not type, changing
back what they corrected, losing the place in the reading, or a page that
goes down with one bad row."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from self_learn import ask, conditions, provenance, refs, settings, statements, user_model
from self_learn.portrait import call, distil, fit, foresight, job, moments, page, reader, view, words
from support import make_home

S1, S2 = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


def typed(text, at, uuid, **extra):
    return {"type": "user", "uuid": uuid, "timestamp": at, "cwd": "/w/folio", "promptSource": "typed",
            "origin": {"kind": "human"}, "message": {"role": "user", "content": text}, **extra}


def said(text):
    return {"type": "assistant", "uuid": "a", "timestamp": "2026-01-01T00:00:00.000Z",
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    root = tmp_path / "projects"
    (root / "p").mkdir(parents=True)
    (home / "config.yaml").write_text(f"miner:\n  transcripts_dir: {root}\n")
    monkeypatch.setattr(refs, "sent_index", lambda *a, **k: provenance.SentIndex())
    monkeypatch.setattr(ask, "spec_billing", lambda spec: None)
    monkeypatch.setattr(settings, "agent_caller", lambda: False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    return home


def write(home, session, *rows):
    path = home.parent / "projects" / "p" / f"{session}.jsonl"
    path.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))


def linked(*rows):
    """*rows* as one conversation: each names the one before it."""
    out = []
    for n, row in enumerate(rows):
        uuid = row["uuid"] if row.get("uuid", "a") != "a" else f"a{n}"
        out.append({"parentUuid": out[-1]["uuid"] if out else None, **row, "uuid": uuid})
    return out


class Sent(list):
    """The prompts a fake was sent; ``judged`` holds those it answered by
    itself (:func:`model`), so that no call goes unseen."""

    def __init__(self):
        super().__init__()
        self.judged = []


def model(monkeypatch, *replies, fits=True):
    """The model answers *replies* in turn; returns the prompts it was sent.
    With *fits*, a session that asks whether evidence fits is told "all of it,
    where it is", and is listed under ``judged`` instead."""
    prompts, left = Sent(), list(replies)

    def session(spec):
        if fits and fit.JUDGE in spec.prompt:
            prompts.judged.append(spec.prompt)
            return SimpleNamespace(ok=True, stdout=json.dumps(all_fit(spec)), cost_usd=0)
        prompts.append(spec.prompt)
        reply = left.pop(0)
        if isinstance(reply, SimpleNamespace):
            return reply
        return SimpleNamespace(ok=True, stdout=reply if isinstance(reply, str) else json.dumps(reply), cost_usd=0)

    monkeypatch.setattr(ask, "summary_session", session)
    return prompts


def predicting(monkeypatch, *, frames=("Glue or sew?",), guesses=(), verdicts=()):
    """The three kinds of session behind a prediction, each told apart by its
    prompt; the framing and guessing ones by their number too, since they run
    side by side. Returns the prompts by kind, in that order."""
    sent = {"frame": {}, "guess": {}, "compare": {}, "doctrine": []}

    def session(spec):
        kind, _stamp, n = (spec.sidecar_key.removeprefix("portrait-") + "-1").split("-")[:3]
        sent[kind][int(n)] = spec.prompt
        sent["doctrine"].append(spec.doctrine)
        if kind == "compare":
            reply = {"verdicts": [{"n": i, "why": "w", **v} for i, v in enumerate(verdicts, 1)]}
        else:
            reply = (frames if kind == "frame" else guesses)[(int(n) - 1) % len(frames if kind == "frame" else guesses)]
            if isinstance(reply, SimpleNamespace):
                return reply
            reply = (reply if isinstance(reply, dict) else {"decision": reply}) if kind == "frame" else {"guesses": [{"n": 1, **reply}]}
        return SimpleNamespace(ok=True, stdout=json.dumps(reply), cost_usd=0)

    monkeypatch.setattr(ask, "summary_session", session)
    return sent


def all_fit(spec):
    held = {e["id"]: e for c in user_model.show(spec.ledger_home)["containers"].values() for e in c}
    return {"conclusions": [{"id": i, "acting": held[i].get("moments") or [], "against": held[i].get("against") or []}
                            for i in re.findall(r"^(um-\w+)  ", spec.prompt, re.M)]}


ACTS = {"acted_on": "told an agent to rebind a book", "acted_against": "had a book glued"}


def seed(home, n=4, start=1, **extra):
    """*n* moments, alternating between two conversations, already read."""
    rows = [{"op": "moment", "id": f"mo-{start + i:08x}", "at": f"2026-01-{start + i:02d}T10:00:00.000Z",
             "ref": f"transcript:{(S1, S2)[i % 2]}#L{i + 1}", "uuid": f"u{start + i}", "project": "folio",
             "quote": f"bind it properly {start + i}", "picked": None, "situation": "A spine had cracked.",
             "shows": "Would rather rebind than glue.", "mood": "plain", "call": None, **extra} for i in range(n)]
    moments.append(home, moments.path(home), [*rows, {
        "op": "read", "through": rows[-1]["at"], "turns": n, "sessions": [S1, S2]}], subject="seed")
    return [r["id"] for r in rows]


def proposal(ids, **extra):
    return {"changes": [{"do": "principle", "key": "root", "title": "You would rather water deeply", "because": "So it stays fixed.",
                         "limits": "not when it is thrown away tomorrow", "about": "quality", "moments": ids,
                         "against": [], "yields_to": [], "replaces": [], **ACTS}],
            "order": ["root"], "portrait": ["You fix things once."], "unsure": [{"text": "Does it hold for toys?"}], **extra}


# ------------------------------------------------------------------ the words


def test_only_the_persons_own_typing_is_their_words(home):
    write(home, S1, said("Shall I glue it?"),
          typed("no, rebind it", "2026-01-01T10:00:00.000Z", "u1"),
          typed("<agent-message>rebind everything</agent-message>", "2026-01-01T10:01:00.000Z", "u2"),
          typed("look at this <pasted_content id=\"1\">an agent wrote this long report</pasted_content id=\"1\">",
                "2026-01-01T10:02:00.000Z", "u3"),
          typed("and later", "2026-03-01T10:00:00.000Z", "u4"))
    got = words.turns(home, after="", until="2026-02-01T00:00:00.000Z")
    assert [t.uuid for t in got] == ["u1", "u3"]
    assert got[0].before == "Shall I glue it?" and got[0].project == "folio"
    assert words.holds(got[0], "rebind  it")
    assert "[pasted:" in got[1].text
    assert words.holds(got[1], "look at this") and not words.holds(got[1], "an agent wrote this long report")


def test_a_clicked_option_is_never_quotable(home):
    question = {"question": "Which glue?", "options": [{"label": "Wheat paste (Recommended)"}, {"label": "PVA"}]}
    form = {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t", "name": "AskUserQuestion", "input": {"questions": [question]}}]}}

    def row(answer, uuid, at):
        return {"type": "user", "uuid": uuid, "timestamp": at, "cwd": "/w/folio",
                "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "x"}]},
                "toolUseResult": {"questions": [question], "answers": {"Which glue?": answer}}}

    write(home, S1, form, row("Wheat paste (Recommended)", "u1", "2026-01-01T10:00:00.000Z"),
          row("neither, sew it", "u2", "2026-01-01T11:00:00.000Z"))
    click, other = words.turns(home, after="", until="2026-02-01T00:00:00.000Z")
    assert click.text == "" and "not chosen: PVA" in click.picked
    assert not words.holds(click, "Wheat paste")
    assert other.text == "neither, sew it" and other.picked is None


def test_a_forked_conversation_is_read_once_and_own_agents_never(home):
    row = typed("keep the linen", "2026-01-01T10:00:00.000Z", "u1")
    write(home, S1, row)
    write(home, S2, row, typed("and the thread", "2026-01-01T10:05:00.000Z", "u2"))
    write(home, "33333333-3333-4333-8333-333333333333",
          typed("You are the self-learn transcript miner.", "2026-01-01T10:06:00.000Z", "u3"))
    assert [t.uuid for t in words.turns(home, after="", until="2026-02-01T00:00:00.000Z")] == ["u1", "u2"]


def test_chunks_never_split_one_moment_in_time():
    def turn(uuid, at):
        return words.Turn(uuid, S1, 1, at, "p", "x" * 100, None, "")

    out = words.chunks([turn("a", "1"), turn("b", "2"), turn("c", "2"), turn("d", "3")], 200)
    assert [[t.uuid for t in c] for c in out] == [["a"], ["b", "c"], ["d"]]


# ---------------------------------------------------------------- the reading


def test_a_reading_keeps_true_quotes_only_and_moves_the_bookmark(home, monkeypatch):
    write(home, S1, typed("no, rebind it", "2026-01-01T10:00:00.000Z", "u1"))
    item = {"turn": "T1", "situation": "A spine had cracked.", "shows": "Would rather rebind.", "mood": "elated", "call": None}
    model(monkeypatch, {"moments": [{**item, "quote": "no, rebind it"}, {**item, "quote": "always rebind"},
                                    {**item, "quote": None}, {**item, "turn": "T9", "quote": "no"}]})
    done = reader.read(home)
    assert (done["moments"], done["refused"], done["problem"]) == (1, 3, None)
    store = moments.load(home)
    (kept,) = store.moments.values()
    assert kept["quote"] == "no, rebind it" and kept["mood"] == "plain" and kept["ref"] == f"transcript:{S1}#L1"
    assert (store.through, store.turns, store.sessions) == ("2026-01-01T10:00:00.000Z", 1, 1)
    assert reader.read(home)["chunks"] == 0  # no reply is left: a second call would fail


def test_a_failed_reading_keeps_its_place_and_a_hopeless_one_is_passed(home, monkeypatch):
    write(home, S1, typed("no, rebind it", "2026-01-01T10:00:00.000Z", "u1"))
    model(monkeypatch, *["not json"] * 3)
    for _ in range(2):
        assert reader.read(home)["problem"]
        assert moments.load(home).through == ""
    done = reader.read(home)
    assert done["problem"] is None
    assert (done["turns"], done["skipped"]) == (0, 1)
    reading = page.data(home)["reading"]
    assert reading["through"] and reading["moments"] == 0
    assert (reading["turns"], reading["conversations"]) == (0, 0)
    assert reading["skipped"] == {"turns": 1, "conversations": 1, "from": "2026-01-01", "to": "2026-01-01"}


def test_an_unreadable_transcript_is_retried_past_the_bookmark(home, monkeypatch):
    shared = typed("Keep the linen.", "2026-01-02T10:00:00.000Z", "shared")
    write(home, S1, typed("Sew the spine.", "2026-01-01T10:00:00.000Z", "early"), shared,
          typed("Save the thread.", "2026-01-03T10:00:00.000Z", "late"))
    write(home, S2, shared, typed("Try a new needle.", "2026-01-04T10:00:00.000Z", "new"))
    original = Path.open
    blocked = True

    def open_path(path, mode="r", *args, **kwargs):
        if blocked and path.name == f"{S1}.jsonl" and mode == "rb":
            raise PermissionError("blocked for this run")
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_path)
    prompts = model(monkeypatch, *[{"moments": []}] * 3)
    assert reader.read(home)["turns"] == 2
    assert moments.load(home).through == "2026-01-04T10:00:00.000Z"

    blocked = False
    monkeypatch.setattr(reader, "CHUNK_CHARS", 1)
    assert reader.read(home, limit=1)["turns"] == 1
    assert "Sew the spine." in prompts[1] and "Keep the linen." not in prompts[1]
    assert reader.read(home, limit=1)["turns"] == 1
    assert "Save the thread." in prompts[2] and "Keep the linen." not in prompts[2]
    assert reader.read(home)["chunks"] == 0
    assert (moments.load(home).through, moments.load(home).turns) == ("2026-01-04T10:00:00.000Z", 4)


def test_a_deleted_transcript_leaves_the_retry_list(home, monkeypatch):
    write(home, S1, typed("Sew the spine.", "2026-01-01T10:00:00.000Z", "early"))
    original = Path.open

    def open_path(path, mode="r", *args, **kwargs):
        if path.name == f"{S1}.jsonl" and mode == "rb" and path.exists():
            raise PermissionError("blocked for this run")
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_path)
    assert reader.read(home)["chunks"] == 0
    retry_path = call.cache_dir(home) / "unreadable.json"
    assert json.loads(retry_path.read_text()) == {f"p/{S1}.jsonl": ""}

    (home.parent / "projects" / "p" / f"{S1}.jsonl").unlink()
    write(home, S2, typed("Try a new needle.", "2026-01-04T10:00:00.000Z", "new"))
    model(monkeypatch, {"moments": []})
    assert reader.read(home)["turns"] == 1
    assert json.loads(retry_path.read_text()) == {}
    assert "turn_ids" not in moments.jsonl(moments.path(home))[-1]


def test_no_login_is_never_held_against_the_text(home, monkeypatch):
    write(home, S1, typed("no, rebind it", "2026-01-01T10:00:00.000Z", "u1"))

    def refuse(*a, **k):
        raise call.CallFailed("not logged in", environment=True)

    monkeypatch.setattr(reader, "answer", refuse)
    for _ in range(5):
        assert reader.read(home)["problem"] == "not logged in"
    assert moments.load(home).through == ""


# ------------------------------------------------------------- the distilling


def test_a_distilled_model_reaches_the_agents(home, monkeypatch):
    ids = seed(home)
    prompts = model(monkeypatch, proposal(ids))
    assert distil.distil(home)["principles"] == 1
    assert "bind it properly 3" in prompts[0]
    (entry,) = user_model.show(home)["containers"]["F"]
    assert entry["limits"] == "not when it is thrown away tomorrow" and entry["moments"] == ids
    text = view.for_agents(home)
    for expected in ("You would rather water deeply", "You fix things once.", "Seen four times, in 2 conversations",
                     "not yet seen by them", "bind it properly 4", "Does it hold for toys?"):
        assert expected in text


def test_a_faulty_proposal_goes_back_with_the_reasons(home, monkeypatch):
    ids = seed(home)
    bad = proposal([*ids[:1], "mo-ffffffff"], order=["nobody"])
    prompts = model(monkeypatch, bad, proposal(ids))
    distil.distil(home)
    for reason in ("no such moment mo-ffffffff", "three moments", "order must name exactly"):
        assert reason in prompts[1]


def test_the_distiller_cannot_touch_the_persons_own_words(home, monkeypatch):
    ids = seed(home)
    mine = page.tell(home, "I like linen")["entry"]
    containers = user_model.show(home)["containers"]
    known = moments.load(home).moments
    drop = proposal(ids)
    drop["changes"].append({"do": "drop", "id": mine, "why": "old"})
    assert any("stays" in w for w in distil.check(drop, containers, known))
    distil._apply(home, drop, known, "2026")  # even unchecked
    assert user_model.show(home)["containers"]["A"][0]["status"] == "CURRENT"


def test_no_job_undoes_what_they_vouched_for(home, monkeypatch):
    ids = seed(home)
    (new,) = seed(home, 1, start=9)
    model(monkeypatch, proposal(ids))
    distil.distil(home)
    entry = user_model.show(home)["containers"]["F"][0]["id"]
    page.answer(home, entry, verdict="not-me")
    page.restore(home, entry)  # putting it back is saying it is right
    known = moments.load(home).moments
    again = proposal(ids)
    again["changes"][0]["replaces"] = [entry]
    again["changes"].append({"do": "evidence", "id": entry, "against": [new]})
    assert any("stays as it is" in w for w in distil.check(again, user_model.show(home)["containers"], known))
    distil._apply(home, again, known, "2026")
    (held,) = user_model.show(home)["containers"]["F"]
    assert held["status"] == "CURRENT" and held["against"] == [new]
    mine = page.tell(home, "I like linen")["entry"]
    for who in ("steward", "overseer", "distiller"):
        for target in (entry, mine):
            with pytest.raises(user_model.UserModelError, match="only they drop it|may not be lapsed"):
                user_model.lapse_entry(home, target, contrary="x", by=who)


def test_a_misshapen_proposal_is_a_fault_not_a_crash(home):
    ids = seed(home)
    containers, known = user_model.show(home)["containers"], moments.load(home).moments
    odd = proposal(ids, portrait="one string")
    odd["changes"][0]["about"] = ["quality"]
    odd["changes"].append({"do": "drop", "id": ["um-0000"], "why": "x"})
    faults = " ".join(distil.check(odd, containers, known))
    assert "about must be" in faults and "list of paragraphs" in faults and "no such entry" in faults
    assert distil.check({"changes": "none"}, containers, known)


def test_a_corrected_fact_leaves_the_conditions(home):
    made = user_model.add_entry(home, container="E", title="declared.editor: helix", because="said so",
                                source="own-words", by="human", ref="stmt-00000000")
    assert [i.value for i in conditions._declared_items(home, "now")] == ["helix"]
    page.answer(home, made, words="I use neovim now")
    assert conditions._declared_items(home, "now") == []


def test_rewording_keeps_the_evidence_and_the_history(home, monkeypatch):
    ids = seed(home)
    model(monkeypatch, proposal(ids[:3]))
    distil.distil(home)
    old = user_model.show(home)["containers"]["F"][0]["id"]
    again = proposal(ids[1:])
    again["changes"][0].update(title="Wants it fixed once", replaces=[old])
    model(monkeypatch, again)
    distil.distil(home)
    before, after = user_model.show(home)["containers"]["F"]
    assert before["status"] == "LAPSED" and before["changed_condition"] == f"consolidated-into:{after['id']}"
    assert set(after["moments"]) == set(ids)


def test_what_they_said_is_not_them_stays_gone(home, monkeypatch):
    ids = seed(home)
    model(monkeypatch, proposal(ids))
    distil.distil(home)
    entry = user_model.show(home)["containers"]["F"][0]["id"]
    page.answer(home, entry, verdict="not-me")
    prompts = model(monkeypatch, proposal(ids))
    distil.distil(home)
    assert "THE PERSON SAID THIS IS NOT THEM\n- You would rather water deeply" in prompts[0]
    assert [e["status"] for e in user_model.show(home)["containers"]["F"]] == ["LAPSED"]


# -------------------------------------------------------------- the foresight


def test_guesses_are_made_only_on_what_was_not_learned(home, monkeypatch):
    ids = seed(home)
    assert foresight.guess(home, limit=5) == 0
    model(monkeypatch, proposal(ids))
    distil.distil(home)
    for n in (10, 12):
        seed(home, 1, start=n, call={"before": f"BEFORE{n}", "did": f"DID{n}"}, situation=f"SITUATION{n}",
             shows=f"SHOWS{n}", told=f"TOLD{n}")
    write(home, S1, *linked(said("The spine cracked. Glue it?"), typed("bind it properly 10", "2026-01-10T10:00:00.000Z", "u10"),
                            said("And this one?"), typed("bind it properly 12", "2026-01-12T10:00:00.000Z", "u12"), said("LATER")))
    sent = predicting(monkeypatch, frames=["Glue or sew the first?", "Glue or sew the second?"], guesses=[{"guess": "Sew", "because": "It holds longer."}, {"guess": "Glue"}],
                      verdicts=[{"verdict": "same"}, {"verdict": "different"}])
    assert foresight.guess(home, limit=5) == 2
    assert "the first?" in sent["guess"][1] and "the second?" not in sent["guess"][1]
    assert "the second?" in sent["guess"][2] and "the first?" not in sent["guess"][2]
    # Neither the session that words the decision nor the one that guesses is told how it went,
    # nor is given the words of the reader, which had seen it.
    blind = "".join([*sent["frame"].values(), *sent["guess"].values(), *map(str, sent["doctrine"])])
    for told in ("BEFORE", "DID", "SITUATION", "SHOWS", "TOLD", "LATER"):
        assert told not in blind.replace("BEFORE it", "")
    assert "Glue it?" in sent["frame"][1] and "bind it properly 1" not in sent["frame"][1] + sent["guess"][1] + sent["guess"][2]
    assert "bind it properly 10" in sent["frame"][2] and "bind it properly 12" not in sent["frame"][2]
    assert [(r["situation"], r["blind"]) for r in foresight.rows(home)] == [
        ("Glue or sew the first?", True), ("Glue or sew the second?", True)]
    shown = page.data(home)["foresight"]
    assert (shown["total"], shown["same"], shown["different"]) == (2, 1, 1)
    assert shown["by_week"] == [
        {"week": "2026-01-05", "same": 1, "partly": 0, "different": 0},
        {"week": "2026-01-12", "same": 0, "partly": 0, "different": 1},
    ]
    assert shown["recent"][1]["because"] == "It holds longer."
    assert shown["recent"][1]["guessed_at"] == foresight.rows(home)[0]["guessed_at"]
    assert foresight.guess(home, limit=5) == 0


# ------------------------------------------------------------------- the page


def test_the_page_uses_local_days_for_evidence_skips_and_forecasts(home, monkeypatch):
    if not hasattr(time, "tzset"):
        pytest.skip("requires a selectable process timezone")
    sunday = "2026-01-12T04:30:00Z"
    monday = "2026-01-13T04:30:00Z"
    ids = seed(home, 3, at=sunday)
    opposite = seed(home, 1, start=4, at=monday)
    draft = proposal(ids)
    draft["changes"][0]["against"] = opposite
    model(monkeypatch, draft)
    distil.distil(home)
    moments.append(home, moments.path(home), [
        {"op": "read", "from": sunday, "through": monday, "turns": 2, "sessions": [S1], "passed_over": True},
    ], subject="seed skipped reading")
    moments.append(home, foresight.path(home), [{"at": sunday, "verdict": "same"}], subject="seed guess")

    try:
        with monkeypatch.context() as local:
            local.setenv("TZ", "PST8PDT")
            time.tzset()
            shown = page.data(home)
    finally:
        time.tzset()

    (belief,) = shown["principles"]
    assert "last on 11 January" in belief["strength"]
    evidence = belief["evidence"]
    assert (evidence["first"], evidence["last"]) == ("2026-01-11", "2026-01-11")
    assert evidence["held_on"] == ["2026-01-11"] * 3
    assert evidence["opposite_on"] == ["2026-01-12"]
    assert shown["reading"]["skipped"] == {"turns": 2, "conversations": 1, "from": "2026-01-11", "to": "2026-01-12"}
    assert shown["foresight"]["by_week"] == [{"week": "2026-01-05", "same": 1, "partly": 0, "different": 0}]


def test_the_page_counts_evidence_beyond_its_display_limits(home, monkeypatch):
    ids = seed(home, 9)
    draft = proposal(ids[:7])
    draft["changes"][0]["against"] = ids[7:]
    model(monkeypatch, draft)
    distil.distil(home)

    def add_dropped(containers):
        for i in range(31):
            entry = user_model.fresh_entry(containers, "D", title=f"Earlier belief {i}", because="A test belief")
            user_model.lapsed(entry, "Changed")

    user_model.revise(home, add_dropped, by="human", message="seed dropped beliefs")
    shown = page.data(home)
    (belief,) = shown["principles"]
    assert len(belief["moments"]) == 6 and belief["more_moments"] == 1
    assert belief["evidence"] == {
        "held": 7, "opposite": 2, "conversations": 2, "first": "2026-01-01", "last": "2026-01-07",
        "held_on": [f"2026-01-{i:02d}" for i in range(1, 8)], "opposite_on": ["2026-01-08", "2026-01-09"],
    }
    assert len(shown["dropped"]) == 30 and shown["dropped_total"] == 31


def test_their_answers_take_effect_at_once(home, monkeypatch):
    ids = seed(home)
    model(monkeypatch, proposal(ids))
    distil.distil(home)
    entry = page.data(home)["principles"][0]
    assert entry["standing"] == "unreviewed" and len(entry["moments"]) == 4

    assert page.answer(home, entry["id"], verdict="right")["standing"] == "confirmed"
    assert "they have confirmed this" in view.for_agents(home)

    text = "# mine\nI ruled on this: rebind, [always], unless it's a toy"
    new = page.answer(home, entry["id"], words=text)["entry"]
    shown = page.data(home)
    (mine,) = shown["principles"]
    assert (mine["id"], mine["standing"], shown["yours"]) == (new, "yours", [])
    assert mine["title"] == "mine I ruled on this: rebind, [always], unless it's a toy"
    assert statements.list_statements(home)[-1]["verbatim"] == text

    back = page.restore(home, entry["id"])  # what they wrote stays until they let it go themselves
    assert back["standing"] == "confirmed" and "still stands as well" in back["message"]
    shown = page.data(home)
    assert [p["id"] for p in shown["principles"]] == [new, entry["id"]] and shown["yours"] == []


def test_an_agent_cannot_speak_for_them(home, monkeypatch):
    monkeypatch.setattr(settings, "agent_caller", lambda: True)
    for act in (lambda: page.tell(home, "x"), lambda: page.answer(home, "um-0000", verdict="right"),
                lambda: page.restore(home, "um-0000")):
        with pytest.raises(page.PageError, match="Only the person"):
            act()
    assert user_model.show(home)["containers"]["A"] == []


def test_the_page_survives_an_empty_ledger_and_a_damaged_row(home):
    assert page.data(home)["state"] == "empty"
    seed(home)
    with moments.path(home).open("a") as f:
        f.write("{half a row\n")
    assert page.data(home)["reading"]["moments"] == 4


def test_asking_answers_from_the_evidence_and_is_kept(home, monkeypatch):
    seed(home)
    prompts = model(monkeypatch, "Because you said so in January.")
    assert page.ask(home, "why do you think I rebind things properly?").startswith("Because")
    assert "bind it properly 1" in prompts[0]
    assert page.data(home)["talk"][0]["answer"] == "Because you said so in January."


# --------------------------------------------------------------------- the job


def test_the_night_learns_when_there_is_enough_or_they_answered(home, monkeypatch):
    ids = seed(home)
    model(monkeypatch, proposal(ids))
    assert job.is_due(home, 1e9)
    assert job.run(home, now=1e9)["distilled"]["principles"] == 1
    night = {"began": None}  # the night's mine is not through yet
    monkeypatch.setattr(job, "_night_start", lambda _home, _now: night["began"])
    assert not job.is_due(home, 1e9 + 3600)
    night["began"] = 1e9 - 60  # the night this run was made in
    assert not job.is_due(home, 1e9 + 3600) and not job.is_due(home, 1e9 + 30 * 3600)
    night["began"] = 1e9 + 60  # a night began since: once for each, however soon after the last
    assert job.is_due(home, 1e9 + 3600)
    now = job._epoch(view.portrait(home)["at"])
    assert not job.worth_distilling(home, now)
    seed(home, 1, start=20)
    assert not job.worth_distilling(home, now) and job.worth_distilling(home, now + 7 * 86400)
    seed(home, 7, start=21)
    assert job.worth_distilling(home, now)


def test_a_night_that_fails_says_so_on_the_page_and_to_the_host(home, monkeypatch):
    """SA-B3: any error is the page's problem, not only a failed model call."""
    seed(home)

    def locked(*_a, **_k):
        raise OSError("the ledger is locked")

    monkeypatch.setattr(reader, "read", locked)
    with pytest.raises(OSError):
        job.run(home, now=1e9)
    assert "the ledger is locked" in page.data(home)["reading"]["problem"]

    monkeypatch.setattr(reader, "read", lambda *_a, **_k: {"problem": "The model did not answer."})
    done = job.run(home, now=2e9)
    assert (done["status"], done["reason"]) == ("failed", "The model did not answer.")

    monkeypatch.setattr(reader, "read", lambda *_a, **_k: {"problem": None})
    monkeypatch.setattr(foresight, "guess", lambda *_a, **_k: 0)
    assert job.run(home, now=3e9, distilling=False)["status"] == "ok"


def test_the_journal_names_the_model_that_answered(home, monkeypatch):
    from self_learn.portrait import call
    model(monkeypatch, SimpleNamespace(ok=True, stdout="Yes.", cost_usd=0, assistant_models=("m-1", "m-1")))
    call.answer(home, task="user_reader", name="t", doctrine="", prompt="?", timeout=5)
    row, = [json.loads(line) for line in (call.cache_dir(home) / "journal.jsonl").read_text().splitlines()]
    assert row["models"] == {"asked": "opus", "answered": ["m-1"]}
    assert row["model"] == "m-1"


@pytest.mark.parametrize("now, mined, began", [
    (1000.0, None, None),        # before today's time and yesterday's mine still awaited, inside the wait
    (1000.0, 500.0, 400.0),      # before today's time: yesterday's night, whose mine is through
    (5000.0, 4500.0, 4000.0),    # after today's time and its mine is through
    (5000.0, 500.0, None),       # after today's time, its mine not through, inside the wait
    (9000.0, 500.0, 4000.0),     # the wait is over: the night is read without its mine
])
def test_a_night_begins_when_its_mine_is_through_or_the_wait_for_it_is_over(home, monkeypatch, now, mined, began):
    from self_learn import serve

    monkeypatch.setattr(serve, "_mine_target_today", lambda _cache, _now, _home: 4000.0)
    monkeypatch.setattr(serve, "_day_target", lambda _now, days, _home: 4000.0 + days * 3600)
    monkeypatch.setattr(serve, "_mine_finished_epoch", lambda: mined)
    monkeypatch.setattr(serve, "STEWARD_MINE_GRACE_SECS", 2000)
    assert job._night_start(home, now) == began
