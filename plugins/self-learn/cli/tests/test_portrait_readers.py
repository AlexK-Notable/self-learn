"""What the nightly calls actually see, under pressure from long conversations."""

import pytest

from self_learn.portrait import distil, foresight, framing, misses, reader, words
from test_portrait import S1, home, linked, model, predicting, proposal, said, seed, typed, write  # noqa: F401
from test_portrait_framing import AT, decision, learned
from test_portrait_misses import ruled, ruling

SECRET = "ghp_" + "a1B2" * 9


@pytest.mark.parametrize("step", ["compare", "misses"])
def test_judges_get_the_reply_beyond_the_quote(home, monkeypatch, step):
    learned(home, monkeypatch)
    mid = decision(home, 10, quote="Sew.")
    write(home, S1, *linked(said("Glue it?"), typed("Sew. Keep the cover. " + SECRET, "2026-01-10T10:00:00.000Z", "u10"),
                            said("AFTER")))
    sent = predicting(monkeypatch, guesses=[{"guess": "Glue"}], verdicts=[{"verdict": "different"}])
    assert foresight.guess(home, limit=5) == 1
    assert "Glue it?" in sent["frame"][1] and "Keep the cover" not in sent["frame"][1] + sent["guess"][1]
    prompt = sent["compare"][1]
    if step == "misses":
        prompts = model(monkeypatch, ruling(ruled(mid)))
        assert misses.look(home)["looked_at"] == 1
        prompt = prompts[0]
    assert "Sew. Keep the cover." in prompt and SECRET not in prompt and "AFTER" not in prompt


def test_reader_looks_past_updates_but_stops_at_the_previous_reply(home, monkeypatch):
    write(home, S1, *linked(said("Previous topic"), typed("done", AT, "u1"),
                            said("Saffron or indigo? " + "sample " * 450 + SECRET),
                            *(said("Still working. " + "working " * 44) for _ in range(25)),
                            typed("Choose indigo", AT, "u2")))
    prompts = model(monkeypatch, {"moments": []})
    assert reader.read(home)["turns"] == 2
    last = prompts[0].split("T2 ")[1]
    assert "Saffron or indigo?" in last and "Previous topic" not in last and SECRET not in last
    assert len(words.turns(home, after="", until="2027")[-1].before) <= words.BEFORE_CHARS


def test_frame_spends_its_space_on_the_person_before_progress_notes(home, monkeypatch):
    earlier = [typed(f"Request {n}", AT, f"early{n}") for n in range(60)]
    write(home, S1, *linked(*earlier, said("I recommend linen. " + "cloth " * 300),
                            *(said("Still working. " + "working " * 44) for _ in range(90)),
                            said("Proceed?"), typed("HIDDEN", AT, "answer")))
    sent = predicting(monkeypatch)
    m = {"ref": f"transcript:{S1}#L1", "uuid": "answer", "id": "m"}
    assert framing.frame(home, [m], "today")[0]["m"].text
    text = sent["frame"][1].split("changes your task.\n\n")[1].split("\n\n" + framing.FRAME)[0]
    assert text.count("Request ") == 60 and "I recommend linen" in text and "Proceed?" in text
    assert len(text) <= words.LEAD_CHARS and "HIDDEN" not in text


def test_rethink_shortens_old_uncited_moments_first(home, monkeypatch):
    ids = seed(home, situation="old setting " * 40)
    sent = model(monkeypatch, proposal(ids))
    monkeypatch.setattr(distil, "EVIDENCE_CHARS", 970)
    distil.distil(home)
    evidence = sent[0].split("THE MOMENTS (")[1].split("\n", 1)[1].split("\n\nAll of the above")[0]
    assert all(i in evidence for i in ids) and len(evidence) <= 970
    assert "bind it properly 1" in evidence and "old setting" not in evidence.splitlines()[0]
    assert "old setting" in evidence.splitlines()[-1]


def test_frames_keep_earlier_recommendations_among_substantial_updates(home, monkeypatch):
    write(home, S1, *linked(typed("Cloth or vellum?", AT, "first"), said("I recommend vellum."),
                            *(said("Still working. " + "checking " * 42) for _ in range(80)),
                            *(said("Checking.") for _ in range(30)),
                            said("What do you think?"), typed("HIDDEN", AT, "answer")))
    sent = predicting(monkeypatch)
    m = {"ref": f"transcript:{S1}#L1", "uuid": "answer", "id": "m"}
    assert framing.frame(home, [m], "today")[0]["m"].text
    assert "I recommend vellum." in sent["frame"][1]
