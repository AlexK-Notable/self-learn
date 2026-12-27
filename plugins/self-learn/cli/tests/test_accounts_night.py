"""A limit on one part of the night never becomes a lost login."""

# ruff: noqa: F401,F811
import time
import pytest
from test_portrait import home, write, S1, typed
from test_portrait_links import principle, P, add, C
from test_portrait_misses import missed, line, rethink, ruled, ruling
from test_occasions_billing import Sessions, failed
from test_attention import _by_kind
from self_learn import attention, serve
from self_learn.accounts import keys, route
from self_learn.invocation import failure_class as failures
from self_learn.portrait import job, misses, links, fit, foresight


@pytest.mark.parametrize("part", ["misses", "links", "fit"])
def test_budget_exhaustion_leaves_the_rest_of_the_night(home, monkeypatch, part):
    monkeypatch.setattr(foresight, "guess", lambda *a, **k: 0)
    monkeypatch.setattr(job, "distil", lambda *a, **k: {"rethought": True})
    monkeypatch.setattr(job, "_findings", lambda *a, **k: {"reached": True})
    monkeypatch.setattr(route, "_sleep", lambda _: None)
    if part == "misses":
        missed(home)
        monkeypatch.setattr(misses, "a_night", lambda _: 1)
    elif part == "links":
        principle(home, P)
        add(home, title=C)
        monkeypatch.setattr(links, "_calls", lambda _: 1)
    else:
        add(home, title=C)
        monkeypatch.setattr(fit, "a_night", lambda _: 1)
    if part != "fit":
        monkeypatch.setattr(fit, "refresh", lambda *a, **k: dict(problem=None, stopped=False, calls=0))
    session = Sessions(home, monkeypatch, failed("API Error: 529 overloaded"))
    done = job.run(home, distilling=True, nightly=True)
    assert len(session.specs) == 1
    assert done["links"] is not None and not done["links"]["stopped"] and done["findings"]["reached"]
    assert done["distilled"]["rethought"]
    assert done["status"] == "failed" and "service was busy" in done["reason"]


@pytest.mark.parametrize(
    "why,fix",
    [
        ("Not logged in · Please run /login", failures.LOGIN_FIX),
        ("You've hit your weekly limit", "wait for the account quota to reset"),
        ("invalid x-api-key", failures.API_KEY_FIX),
    ],
)
def test_failure_from_night_to_attention(home, monkeypatch, why, fix):
    if fix == failures.API_KEY_FIX:
        monkeypatch.setenv(keys.ANTHROPIC, "trial-fiction")
        with (home / "config.yaml").open("a") as file:
            file.write("accounts:\n  order: anthropic-key\n")
    write(home, S1, typed("Please mend that.", "2026-01-01T10:00:00.000Z", "u1"))
    Sessions(home, monkeypatch, failed(why))
    cache = attention.cache_dir(home)
    result = serve.run_one_job(
        cache, serve.Job("user-model", "ask", lambda: serve._run_user_model_job(home, time.time())), home=home
    )
    if fix == failures.API_KEY_FIX:
        fix = result.result["fix"]
        assert keys.ANTHROPIC in fix and "host service" in fix and "/login" not in fix
    assert result.ok and result.result["fix"] == fix
    assert why not in (cache / serve.SERVE_JOURNAL_FILENAME).read_text()
    items = _by_kind(home, "hold.credentials")
    if fix == failures.LOGIN_FIX or keys.ANTHROPIC in fix:
        assert len(items) == 1
        item = attention.find(home, items[0]["id"])
        if fix == failures.DEDICATED_KEY_FIX:
            assert "Anthropic key" in item["title"] and "login" not in item["title"].lower()
            assert not any(o["via"] in {"run --login", "check-login"} for o in item["options"])
        held = item["_hold"]
        assert held["fix"] == fix and "You page" in held["surfaces"]
    else:
        assert not items and not _by_kind(home, "hold.money")
        assert fix in result.result["problem"]


@pytest.mark.parametrize("source", ["misses", "distil"])
def test_hearing_out_of_calls_reports_failure_and_continues(home, line, monkeypatch, source):
    import json
    from test_occasions_billing import said
    from test_portrait_challenge import case, later
    from self_learn.portrait import challenge, page

    page.answer(home, line, verdict="right")
    proposed = case(line, later(home, 6, 50))
    if source == "misses":
        (moment,) = missed(home, went_by=[line])
        reply = ruling(ruled(moment, "asked", "Self-learn challenged a conclusion you confirmed.", case=proposed))
        monkeypatch.setattr(job, "distil", lambda *a, **k: {})
        monkeypatch.setattr(misses, "a_night", lambda _: 2)
    else:
        reply = dict(rethink(), cases=[proposed])
    monkeypatch.setattr(challenge, "left_tonight", lambda h: int(not challenge._sent(h)))
    monkeypatch.setattr(foresight, "guess", lambda *a, **k: 0)
    monkeypatch.setattr(fit, "refresh", lambda *a, **k: dict(problem=None, stopped=False, calls=0))
    monkeypatch.setattr(links, "refresh", lambda *a, **k: dict(problem=None, stopped=False))
    monkeypatch.setattr(job, "_findings", lambda *a, **k: {"reached": True})
    monkeypatch.setattr(route, "_sleep", lambda _: None)
    session = Sessions(home, monkeypatch, said(json.dumps(reply)), failed("API Error: 529 overloaded"))
    done = job.run(home, distilling=True, nightly=True)
    assert len(session.specs) == 2 and session.specs[1].usage.step == "user-model.case"
    assert done["findings"]["reached"]
    assert done["status"] == "failed" and "service was busy" in done["reason"]
