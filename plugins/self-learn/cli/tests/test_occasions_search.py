"""The weekly queue, what the judge actually sees and what survives a stop."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from self_learn import ask, hosts, miner, occasions
from self_learn.index import gemini, registry
from self_learn.index.fake import FakeEmbeddingProvider
from self_learn.invocation.fake import Exits, FakeBackend, Text, TimesOut
from self_learn.occasions import call, job, presence, reader, search, spend, states, store
from self_learn.primitives import chrono
from test_usage_limits import noted  # noqa: F401
from support import make_home
from test_mining_tools import put
from test_skill_loads import _tracked

NOW = datetime(2026, 1, 20, tzinfo=timezone.utc)
WEEK = timedelta(days=7)
RID = "lrn-00000001"


@pytest.fixture
def home(tmp_path, monkeypatch):
    ledger = make_home(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(ledger))
    monkeypatch.setattr("self_learn.accounts.route._sleep", lambda _: None)
    return ledger


@pytest.fixture
def db(home, monkeypatch):
    for name in ("SELF_LEARN_PROVIDER", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
                 "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "SELF_LEARN_ANTHROPIC_API_KEY",
                 *gemini.KEY_ENV_VARS):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SELF_LEARN_EMBED_PROVIDER", "gemini")
    with store.Store.open(home) as db:
        yield db


def _piece(db, key, text="docker", state="new", cwd=None, ago=1, line_at=None):
    at = chrono.now_iso(NOW - timedelta(hours=ago))
    with db.db:
        db.db.execute("INSERT INTO pieces VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (key, key, "missing", key, None, "worker", 1, 1, at, str(cwd) if cwd else None,
                       "L1 AGENT " + text, json.dumps({"1": [line_at or at, None]}), state, at))


def _clues(ids):
    return Text(json.dumps({"clues": {rid: "inspect service logs" for rid in ids}}))


def _no(ids, count=5):
    return Text(json.dumps({"items": [dict(lesson=rid, piece=f"P{i + 1}", real="no")
                                      for rid in ids for i in range(count)]}))


def test_empty_then_scoped_month_with_no_key(home, db, monkeypatch):
    (home / "config.yaml").write_text("occasions:\n  route: api\n")
    fake = FakeBackend([_clues([RID]), _no([RID], 4)])
    monkeypatch.setattr(ask, "_backend", fake)
    assert search.is_due(home, db, NOW)
    assert search.run(home, db, NOW)["searched"] == 0
    project = home.parent / "sample"
    monkeypatch.setattr(hosts, "load_hosts", lambda home: hosts.Hosts(projects=[project]))
    for state in ("skipped", "failed", "expired", "read", "duplicate"):
        _piece(db, state, state + " docker", state, project / "sub")
    _piece(db, "outside", "outside docker", cwd=home.parent / "sample-extra")
    _piece(db, "before", "before docker", cwd=project, ago=500)
    _piece(db, "stale", "stale docker", cwd=project, ago=750)
    assert search.run(home, db, NOW)["searched"] == 0
    put(home, scope="project", bucket=f"projects/{hosts.slug_for(project)}", status="routed")
    put(home, "lrn-00000002", status="pending")
    result = search.run(home, db, NOW)
    assert result["searched"] == 1 and db.searches()[RID].pieces == 4
    said = job._say(dict(search=result, landed=0, waiting=0, errors=[]))
    assert any("key" in line and "keywords alone" in line and "miss" in line for line in said)
    clues, judge = fake.prompts
    assert clues.startswith(occasions.SEARCH_CLUE_OPENING) and judge.startswith(occasions.SEARCH_JUDGE_OPENING)
    method = (reader.worker.package_skill_refs() / reader.METHOD).read_text(encoding="utf-8")
    parts = dict(part.split("\n", 1) for part in method.split("\n## ")[1:])
    for shared in ("What counts", "How it went"):
        assert len(parts[shared].strip()) > 200 and parts[shared].strip() in fake.doctrines[1]
    assert "PLACED LATER" in parts["What to report"] and "PLACED LATER" not in fake.doctrines[1]
    assert all(miner._is_self_prompt(text) for text in fake.prompts + fake.doctrines)
    assert all(word + " docker" in judge for word in ("skipped", "failed", "expired", "read"))
    assert all(word + " docker" not in judge for word in ("duplicate", "before", "stale", "outside"))
    assert not search.is_due(home, db, NOW + timedelta(days=6))
    assert search.is_due(home, db, NOW + WEEK)
    (home / "config.yaml").write_text("occasions:\n  search_enabled: false\n")
    assert not search.is_due(home, db, NOW + WEEK)


def test_rotation_after_failure_and_rewording(home, db, monkeypatch, noted):  # noqa: F811
    ids = [f"lrn-{i:08x}" for i in range(1, 123)]
    hashes = {rid: states.text_sha(put(home, rid, status="routed")) for rid in ids}
    _tracked(home, [dict(kind="fire", record=ids[0], result="followed", occurred_at=chrono.now_iso(NOW))])
    for i in range(5):
        _piece(db, str(i))
    (home / "config.yaml").write_text("occasions:\n  parallel: 1\n")
    fake = FakeBackend([_clues(ids[1:101]), _clues(ids[101:121]), _no(ids[1:21]), Exits(1, "Not logged in"),
                        _clues([ids[1]]), _no([ids[1]] + ids[21:40]),
                        _clues([ids[-1]]), _no([ids[-1]] + ids[2:21])])
    monkeypatch.setattr(ask, "_backend", fake)
    result = search.run(home, db, NOW)
    assert result["stopped"] and result["searched"] == 20 and (result["calls"], result["usable"], result["failed_calls"]) == (4, 3, 1)
    assert not search.is_due(home, db, NOW + timedelta(days=1))
    assert ids[100] in fake.prompts[0] and ids[101] not in fake.prompts[0]
    assert ids[120] in fake.prompts[1] and ids[-1] not in fake.prompts[1]
    from self_learn.accounts import rests
    rests.clear(home, account="plan")  # simulated next week, after the login rest
    changed = put(home, ids[1], status="routed", trigger="docker reworded")
    (home / "config.yaml").write_text("occasions:\n  search_calls: 1\n")
    result = search.run(home, db, NOW + WEEK)
    assert result["calls"] == 2 and result["searched"] == 20
    assert ids[1] in fake.prompts[4] and ids[21] not in fake.prompts[4]
    assert db.searches()[ids[1]].text_sha == states.text_sha(changed)
    assert {k for k, v in db.searches().items() if v.at == chrono.now_iso(NOW + WEEK)} == {ids[1], *ids[21:40]}

    # Once every lesson has had a turn, the oldest search wins even at the end of the list.
    for rid in ids[40:]:
        at = NOW - WEEK if rid == ids[-1] else NOW + WEEK
        db.save_search(store.Search(rid, chrono.now_iso(at), 5, 0, hashes[rid]))
    assert search.run(home, db, NOW + 2 * WEEK)["searched"] == 20
    assert db.searches()[ids[-1]].at == chrono.now_iso(NOW + 2 * WEEK)
    assert (True, 101, "lessons", "waits") in [n[3:] for n in noted["occasions.search_calls"]]


def test_bad_evidence_and_missing_pairs_never_finish_a_lesson(home, db, monkeypatch):
    ids = [put(home, f"lrn-{i:08x}", status="routed").id for i in range(1, 7)]
    _piece(db, "read", "docker " * 16, "read")
    monkeypatch.setattr(presence, "judge", lambda *args: ("present", False))
    items = [dict(piece="P1", lesson=rid, real="yes", line=1, quote=quote, result=result, what="a restart")
             for rid, quote, result in zip(ids, ["docker", "docker", "invented", "docker " * 16],
                                           ["followed", "problem", "followed", "ignored"])]
    items.append(dict(piece="P1", lesson=ids[4], real="no"))
    fake = FakeBackend([_clues(ids), Text(json.dumps(dict(items=items))), Exits(1, "Not logged in")])
    monkeypatch.setattr(ask, "_backend", fake)

    def interrupt(row):
        raise OSError("simulated stop")

    with monkeypatch.context() as crash:
        crash.setattr(db, "save_search", interrupt)
        with pytest.raises(OSError, match="simulated stop"):
            search.run(home, db, NOW)
    pending, = db.answers(landed=False)
    assert len(pending["answer"]["hits"]) == 2
    result = search.run(home, db, NOW)
    assert result["searched"] == 0 and len(fake.prompts) == 3 and result["stopped"] and not db.answers(landed=False)
    assert set(db.searches()) == {ids[0], ids[1], ids[4]}
    assert {(o.lesson, o.status, o.presence, o.found_by) for o in db.occasions()} == {
        (ids[0], "ready", "present", "search"), (ids[1], "needs-check", "present", "search")}
    assert db.coverage(now=NOW).reader_missed == 1


def test_partial_embedding_response_charged_and_limit_stops_next_batch(home, db, monkeypatch):
    put(home, status="routed")
    for i in range(101):
        _piece(db, str(i), f"docker work{i} password=" + "placeholder", ago=i + 1)
    requests = []

    def transport(action, body, **kwargs):
        texts = [req["content"]["parts"][0]["text"] for req in body["requests"]]
        requests.append(texts)
        return dict(embeddings=[dict(values=[1., 0.])], usageMetadata={"promptTokenCount": 10})

    provider = gemini.GeminiEmbedder(dim=2, api_key="test", transport=transport, rpm=0)
    monkeypatch.setattr(registry, "load_provider", lambda **kw: (provider, ""))
    fake = FakeBackend([_clues([RID]), _no([RID]), _no([RID])])
    monkeypatch.setattr(ask, "_backend", fake)
    result = search.run(home, db, NOW)
    assert result["searched"] == 1 and "keywords alone" in result["note"]
    assert [len(r) for r in requests] == [1, 1, 100]
    assert "work0 " in requests[2][0] and "work99 " in requests[2][-1] and "placeholder" not in str(requests)
    assert spend.status(home, NOW)["usd"] == pytest.approx(30 * 0.20 / 1e6)
    (home / "config.yaml").write_text("occasions:\n  embed_monthly_usd: 0.000007\n")
    again = search.run(home, db, NOW + WEEK)
    assert again["limit_reached"] and again["searched"] == 1 and len(requests) == 3


def test_fused_ranks_and_cached_semantic_search_without_key(home, db, monkeypatch):
    put(home, status="routed")
    for i in range(6):
        _piece(db, str(i), "docker" if i < 4 else "unrelated", ago=i + 1)
    provider = FakeEmbeddingProvider(2)
    monkeypatch.setattr(registry, "load_provider", lambda **kw: (provider, ""))
    monkeypatch.setattr(provider, "embed_query", lambda texts: [[1., 0.]], raising=False)
    monkeypatch.setattr(provider, "embed", lambda texts: [[0., 1.]] if len(texts) == 1 else
                        [[1., 0.], [1., 0.], [0., 1.], [-1., 0.], [-1., 0.], [.8, .6]])
    fake = FakeBackend([_clues([RID]), _no([RID]), _no([RID]), _no([RID])])
    monkeypatch.setattr(ask, "_backend", fake)
    search.run(home, db, NOW)
    monkeypatch.setattr(provider, "embed", lambda _: pytest.fail("already embedded"))
    monkeypatch.setattr(provider, "embed_query", lambda _: pytest.fail("already embedded"))
    assert search.run(home, db, NOW + WEEK)["searched"] == 1
    monkeypatch.setattr(registry, "load_provider", lambda **kw: (None, "no Gemini API key"))
    again = search.run(home, db, NOW + WEEK * 2)
    assert "saved embeddings" in again["note"]
    assert [a["piece_ids"] for a in db.answers() if a["piece_ids"]] == [["0", "2", "1", "5", "3"]] * 3


def test_missing_description_only_loses_one_ranking_and_is_asked_for_again(home, db, monkeypatch):
    other = "lrn-00000002"
    for rid in (RID, other):
        put(home, rid, status="routed")
    _piece(db, "work")
    provider = FakeEmbeddingProvider(2)
    monkeypatch.setattr(registry, "load_provider", lambda **kw: (provider, ""))
    fake = FakeBackend([_clues([RID]), _no([RID, other], 1), _clues([other]), _no([RID, other], 1)])
    monkeypatch.setattr(ask, "_backend", fake)
    result = search.run(home, db, NOW)
    assert result["searched"] == 2 and not result["stopped"]
    assert provider.calls.count("docker restart container") == 2
    assert provider.calls.count("inspect service logs") == 1
    assert search.run(home, db, NOW + WEEK)["searched"] == 2
    assert other in fake.prompts[2] and RID not in fake.prompts[2]
    assert provider.calls.count("inspect service logs") == 2


@pytest.mark.parametrize("bad", [Text("no JSON here"), TimesOut()])
def test_a_bad_group_cannot_block_the_next_or_lead_twice(home, db, monkeypatch, bad):
    (home / "config.yaml").write_text("occasions:\n  parallel: 1\n")
    ids = [put(home, f"lrn-{i:08x}", status="routed").id for i in range(1, 42)]
    for i in range(5):
        _piece(db, str(i))
    fake = FakeBackend([_clues(ids[:40]), bad, _no(ids[20:40]),
                        _clues(ids[40:]), _no([ids[40], *ids[:19]])])
    monkeypatch.setattr(ask, "_backend", fake)
    result = search.run(home, db, NOW, calls=2)
    assert set(db.searches()) == set(ids[20:40]) and not result["stopped"]
    assert (result["calls"], result["usable"], result["failed_calls"]) == (3, 2, 1)
    assert fake.prompts[1] != fake.prompts[2]
    again = search.run(home, db, NOW + WEEK, calls=1)
    assert ids[40] in fake.prompts[3] and again["searched"] == 20
    assert db.searches()[ids[40]].at == chrono.now_iso(NOW + WEEK)


@pytest.mark.parametrize("empty", [True, False])
def test_an_empty_or_held_night_does_not_cost_a_week(home, db, monkeypatch, empty):
    put(home, status="routed")
    if not empty:
        _piece(db, "work")
    fake = FakeBackend([Exits(1, "Not logged in")])
    monkeypatch.setattr(ask, "_backend", fake)
    result = search.run(home, db, NOW)
    assert result["usable"] == 0 and bool(result["stopped"]) != empty
    assert search.is_due(home, db, NOW + timedelta(days=1))


def test_job_distinguishes_a_lost_login_from_a_keyword_search(home, db, monkeypatch):
    put(home, status="routed")
    db.save_clue(RID, search._clue_key(reader.Lessons(home).row(RID)), "review")
    _piece(db, "work")
    fake = FakeBackend([Exits(1, "Not logged in"), _no([RID], 1)])
    monkeypatch.setattr(ask, "_backend", fake)
    first = search.run(home, db, NOW)
    assert job._ending(dict(search=first, errors=[]))["status"] == "held"
    again = search.run(home, db, NOW + timedelta(days=1))
    said = job._say(dict(search=again, landed=0, waiting=0, errors=[]))
    assert any("key" in line and "keywords alone" in line and "miss" in line for line in said)


@pytest.mark.parametrize("failures", [1, 2])
def test_bulk_query_retries_are_paid_for(home, db, monkeypatch, failures):
    put(home, status="routed")
    _piece(db, "work")
    requests = []

    def transport(action, body, timeout):
        requests.append((body["requests"][0]["content"]["parts"][0]["text"], timeout))
        if len(requests) <= failures:
            raise TimeoutError
        return dict(embeddings=[dict(values=[1., 0.])], usageMetadata={"promptTokenCount": 10})

    provider = gemini.GeminiEmbedder(dim=2, api_key="test", transport=transport, rpm=0, sleep=lambda _: None)
    monkeypatch.setattr(registry, "load_provider", lambda **kw: (provider, ""))
    monkeypatch.setattr(ask, "_backend", FakeBackend([_clues([RID]), _no([RID], 1)]))
    assert search.run(home, db, NOW)["searched"] == 1
    assert len(requests) == 3 + failures
    query = gemini.format_query_text("docker restart container")
    expected = 30 + failures * len(query.encode())
    assert spend.status(home, NOW)["usd"] == pytest.approx(expected * 0.2 / 1e6)
    assert requests[0] == (query, provider.bulk.timeout)


@pytest.mark.parametrize("stop", ["limit", "write", "crash"])
def test_each_attempt_requires_a_durable_charge(home, db, monkeypatch, stop):
    put(home, status="routed")
    _piece(db, "work")
    sent = []
    price = len(gemini.format_query_text("docker restart container").encode()) * 0.2 / 1e6
    (home / "config.yaml").write_text(f"occasions:\n  embed_monthly_usd: {price * 1.5:.9f}\n")

    def transport(*args, **kwargs):
        sent.append(spend.status(home, NOW)["usd"])
        if stop == "crash":
            raise KeyboardInterrupt
        raise TimeoutError

    provider = gemini.GeminiEmbedder(dim=2, api_key="test", transport=transport, rpm=0, sleep=lambda _: None)
    monkeypatch.setattr(registry, "load_provider", lambda **kw: (provider, ""))
    monkeypatch.setattr(ask, "_backend", FakeBackend([_clues([RID]), _no([RID], 1)]))
    if stop == "write":
        def broken(*args):
            raise OSError
        monkeypatch.setattr(spend, "record", broken)
    if stop == "crash":
        with pytest.raises(KeyboardInterrupt):
            search.run(home, db, NOW)
    else:
        result = search.run(home, db, NOW)
        assert result["searched"] == 1
    assert sent == ([] if stop == "write" else [pytest.approx(price)])
    if stop == "limit":
        assert result["limit_reached"]


def test_judge_sees_each_rule_beside_the_work_and_knows_the_line_format(home, db, monkeypatch):
    put(home, status="routed")
    _piece(db, "work", cwd=home / "sample")
    fake = FakeBackend([_clues([RID]), _no([RID], 1)])
    monkeypatch.setattr(ask, "_backend", fake)
    assert search.run(home, db, NOW)["searched"] == 1
    piece = fake.prompts[-1].split("=== PIECE P1")[1]
    assert "sample" in piece and "docker restart container" in piece.split("CANDIDATES")[1]
    assert all(word in fake.doctrines[-1] for word in ("left out", "L<n>", "USER", "BRIEF", "FAILED", "RESULT"))


def _yes():
    return Text(json.dumps(dict(items=[dict(piece="P1", lesson=RID, real="yes", line=1,
                                           quote="docker", result="followed", what="a restart")])))


def test_wayward_line_is_judged_but_not_a_hit(home, db, monkeypatch):
    put(home, status="routed")
    _piece(db, "work", line_at="2025-12-31T23:59:00Z")
    monkeypatch.setattr(ask, "_backend", FakeBackend([_clues([RID]), _yes()]))
    done = search.run(home, db, NOW)
    assert done["searched"] == 1 and db.searches()[RID].found == 0 and not db.occasions()


def test_a_slightly_earlier_night_is_still_weekly(home, db, monkeypatch):
    put(home, status="routed")
    _piece(db, "work")
    monkeypatch.setattr(ask, "_backend", FakeBackend([_clues([RID]), _no([RID], 1)]))
    assert search.run(home, db, NOW)["searched"] == 1
    assert search.is_due(home, db, NOW + WEEK - timedelta(minutes=1))


def test_save_before_presence_and_replay_without_a_second_call(home, db, monkeypatch):
    put(home, status="routed")
    _piece(db, "work")
    fake = FakeBackend([_clues([RID]), _yes()])
    monkeypatch.setattr(ask, "_backend", fake)

    def crash(*args):
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(presence, "judge", crash)
        with pytest.raises(OSError, match="interrupted"):
            search.run(home, db, NOW)
    pending, = db.answers(landed=False)
    assert pending["answer"]["part"] == "search"
    assert search.run(home, db, NOW)["found"] == 1 and len(fake.prompts) == 2
    assert not db.answers(landed=False) and db.occasions()[0].found_by == "search"


def test_no_clear_answer_cannot_establish_a_lesson_was_not_needed(home, db, monkeypatch):
    put(home, status="routed")
    _piece(db, "work")
    reply = Text(json.dumps({"items": [dict(lesson=RID, piece="P1", real="cannot-tell")]}))
    monkeypatch.setattr(ask, "_backend", FakeBackend([_clues([RID]), reply]))
    result = search.run(home, db, NOW)
    assert result["calls"] and not db.searches()


def test_unregistered_project_is_not_a_reader_miss(home, db, monkeypatch):
    project = home.parent / "former"
    folder = f"projects/{hosts.slug_for(project)}"
    put(home, scope="project", bucket=folder, status="routed")
    (home / folder / "meta.yaml").write_text(json.dumps(dict(path=str(project))))
    _piece(db, "work", state="read", cwd=project)
    fake = FakeBackend([_clues([RID]), _yes()])
    monkeypatch.setattr(ask, "_backend", fake)
    search.run(home, db, NOW)
    assert db.coverage(now=NOW).read == 1
    assert not fake.prompts and not db.coverage(now=NOW).reader_missed


def _broken(home):
    """The lesson's file, unreadable for now, and what puts it right."""
    path, = home.rglob(f"{RID}.md")
    text = path.read_text()
    path.write_text("---\n[broken")
    return lambda: path.write_text(text)


def test_a_lesson_that_cannot_be_read_now_keeps_its_saved_answer(home, db):
    other = put(home, "lrn-00000002", status="routed").id
    lesson = put(home, status="routed")
    _piece(db, "work")
    at = chrono.now_iso(NOW)
    db.save_answer("saved", ["work"], {
        "part": "search", "hits": [dict(piece_id="work", lesson=rid, line=1, at=at, uuid=None, result="followed", what="")
                                   for rid in (RID, other)],
        "finished": [dict(lesson=rid, at=at, pieces=1, found=1, text_sha=states.text_sha(lesson)) for rid in (RID, other)],
    }, now=NOW)
    repair = _broken(home)
    assert search.finish(home, db, NOW) == {"found": 1, "set_aside": 0}
    assert set(db.searches()) == {other} and db.answers(landed=False)
    repair()
    assert search.finish(home, db, NOW)["found"] == 1
    assert set(db.searches()) == {RID, other} and not db.answers(landed=False)


def test_a_search_cut_off_is_finished_the_next_night_though_none_is_due(home, monkeypatch, db):
    put(home, status="routed")
    _piece(db, "work")
    fake = FakeBackend([_clues([RID]), _yes()])
    monkeypatch.setattr(ask, "_backend", fake)

    def crash(*args):
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(presence, "judge", crash)
        assert job.run(home, NOW.timestamp())["status"] == "failed"
    done = job.run(home, (NOW + timedelta(days=2)).timestamp())
    assert done["search"] is None and done["left_search"]["found"] == 1 and done["landed"] == 1 and len(fake.prompts) == 2
    assert "Finished what an earlier run had left: 1 possible moment." in done["said"]


def test_a_refused_search_is_held_and_still_says_how_it_ranked(home, db, monkeypatch):
    put(home, status="routed")
    db.save_clue(RID, search._clue_key(reader.Lessons(home).row(RID)), "review")
    _piece(db, "work")
    (home / "config.yaml").write_text("occasions:\n  embed_monthly_usd: 0.000001\n")
    monkeypatch.setattr(registry, "load_provider", lambda **kw: (FakeEmbeddingProvider(2), ""))
    monkeypatch.setattr(ask, "_backend", FakeBackend([Exits(1, "Not logged in")]))
    done = job.run(home, NOW.timestamp())
    assert done["status"] == "held" and done["search"]["limit_reached"] and done["search"]["usable"] == 0
    assert any("keywords alone" in line for line in done["said"])


@pytest.mark.parametrize("only", [None, "search"])
def test_the_search_says_whether_a_person_asked(home, db, monkeypatch, only):
    put(home, status="routed")
    _piece(db, "work")
    asked = []

    def answer(*args, by_hand=False, **kwargs):
        asked.append(by_hand)
        return call.Answer('Here it is: {"clues": {}, "items": []}', "m", None, 1.0)

    monkeypatch.setattr(call, "answer", answer)
    done = job.run(home, NOW.timestamp(), only=only)
    assert asked == [bool(only)] * 2 and done["status"] == "failed" and done["search"]["searched"] == 0


def test_both_search_steps_spend_their_own_second_send_and_rotate(home, db, monkeypatch):
    (home / "config.yaml").write_text("occasions:\n  parallel: 1\n  search_calls: 2\n")
    ids = [put(home, f"lrn-{i:08x}", status="routed").id for i in range(1, 41)]
    for i in range(5):
        _piece(db, str(i))
    busy = Exits(1, "API Error: 529 overloaded")
    fake = FakeBackend([busy, _clues(ids), busy, _no(ids[:20]), _no(ids[20:])])
    monkeypatch.setattr(ask, "_backend", fake)
    chart = search.run(home, db, NOW)
    assert (chart["clue_calls"], chart["calls"], chart["failed_calls"], chart["searched"]) == (2, 4, 2, 20)
    assert [s.usage.step for s in fake.specs] == ["occasions.search"] * 2 + ["occasions.judge"] * 2
    assert fake.prompts[0] == fake.prompts[1] and fake.prompts[2] == fake.prompts[3]
    assert set(db.searches()) == set(ids[:20])
    again = search.run(home, db, NOW + WEEK, calls=1)
    assert again["calls"] == 1 and again["searched"] == 20
    assert {k for k, v in db.searches().items() if v.at == chrono.now_iso(NOW + WEEK)} == set(ids[20:])


def test_only_repeated_weekly_judge_instructions_are_marked(home, db, monkeypatch):
    asked = []
    def answer(home, req):
        asked.append(req)
        return call.Answer('{"items":[]}', "test", 0, 0)
    monkeypatch.setattr(call.route, "answer", answer)
    for count in (1, 2):
        result = dict(calls=0, usable=0, failed_calls=0, cost_usd=0, usage={})
        search._ask_all(home, db, NOW, list(range(count)), search.judge_doctrine(), str,
                        lambda *_: True, result, False, count)
    assert [req.cache_prefix for req in asked] == [None, "", ""]


@pytest.mark.parametrize("change", ["instruction", "prompt", "context", "replacement"])
def test_weekly_clue_tracks_writer_input_and_actual_answer(home, db, monkeypatch, change):
    kwargs = dict(fact="service location", context="lookup") if change == "context" else {}
    record = put(home, status="routed", **kwargs)
    _piece(db, "work")
    provider = FakeEmbeddingProvider(4)
    monkeypatch.setattr(registry, "load_provider", lambda **kw: (provider, ""))
    replies = [_clues([RID]), _no([RID], 1), _no([RID], 1)]
    if change != "replacement":
        replies.append(Text(json.dumps({"clues": {RID: "read service settings"}})))
    replies.append(_no([RID], 1))
    fake = FakeBackend(replies)
    monkeypatch.setattr(ask, "_backend", fake)
    assert search.run(home, db, NOW)["searched"] == 1
    assert "inspect service logs" in provider.calls
    provider.calls.clear()
    assert search.run(home, db, NOW + WEEK)["clue_calls"] == 0
    assert provider.calls == []
    if change == "instruction":
        edited = put(home, status="routed", instruction="check the service settings")
    elif change == "context":
        edited = put(home, status="routed", fact=kwargs["fact"], context="settings")
    elif change == "prompt":
        monkeypatch.setattr(search, "_CLUES", search._CLUES + "\nPrefer short commands.")
    else:
        # Recovery may apply a different answer for the exact same input.
        saved, = [a["answer"]["clues"] for a in db.answers() if "clues" in a["answer"]]
        db.save_clue(RID, saved[0][1], "read service settings")
    if change in ("instruction", "context"):
        assert states.summary(home, now=NOW + WEEK).lesson(edited)["searched_at"] is None
        assert states.text_sha(edited) != states.text_sha(record)
    result = search.run(home, db, NOW + WEEK * 2)
    assert result["clue_calls"] == int(change != "replacement")
    assert result["searched"] == 1
    assert provider.calls == ["read service settings"]


# Like clues, questions are written in groups. Their lifetime and allowance are independent.
def test_questions_survive_an_upgrade_and_follow_both_sections(home, monkeypatch):
    from self_learn.occasions import questions

    with store.Store.open(home) as old:
        old.save_clue(RID, "old", "keep this clue")
        old.db.execute("DROP TABLE questions")  # cache from before question writing
    fact = "lrn-00000002"
    put(home, status="routed")
    put(home, fact, status="routed", fact="The kiln needs cooling", context="After glazing")
    put(home, "lrn-00000003", status="pending")
    first = {RID: "Is the agent restarting a container?", fact: "Is the agent using the kiln after glazing?"}
    second = {RID: "Is the agent preparing a restart?", fact: "Is the agent firing clay?"}
    fake = FakeBackend([Text(json.dumps({"questions": q})) for q in (first, second)])
    monkeypatch.setattr(ask, "_backend", fake)
    with store.Store.open(home) as db:
        assert db.clue(RID, "old") == "keep this clue"
        questions.write(home, db)
        before = reader.Lessons(home)
        assert questions.current(db, before) == first
        assert questions.write(home, db)["calls"] == 0
        put(home, status="routed", instruction="Check the image first")
        put(home, fact, status="routed", fact="The kiln needs cooling", context="After firing")
        after = reader.Lessons(home)
        assert questions.current(db, after) == {}
        questions.write(home, db)
        assert questions.current(db, after) == second
        assert questions.current(db, before) == first
        del after.records[RID]
        assert questions.current(db, after) == {fact: second[fact]}
    assert len(fake.specs) == 2 and all(s.usage.step == "occasions.questions" for s in fake.specs)
    assert all(miner._is_self_prompt(t) for t in fake.prompts + fake.doctrines)
    assert all(s in fake.prompts[0] for s in ("inspect docker logs", "The kiln needs cooling", "After glazing"))
    assert "lrn-00000003" not in fake.prompts[0] and "original observation" not in fake.prompts[0]


def test_questions_keep_only_good_lines_and_retry_the_rest(home, db, monkeypatch):
    from self_learn.occasions import questions

    good = "Is the agent updating " + "a" * 273 + ".ini?"
    assert len(good) == 300
    bad = ["", "   ", None, "?", "What. Is this?", "One? Two?", "Check! Ready?", "One\ntwo?",
           "No ending", "Is LRN-abcdef12 in use?", good.replace(".ini", ".conf"),
           "DOCKER restart container?", "Inspect docker logs?", "Bad \ud800?"]
    ids = [put(home, f"lrn-{i:08x}", status="routed").id for i in range(1, len(bad) + 2)]
    reply = dict(zip(ids, [good, *bad]))
    reply["lrn-eeeeeeee"] = good
    fake = FakeBackend([Text(json.dumps({"questions": reply})), Text("unusable"), Exits(1, "Not logged in")])
    monkeypatch.setattr(ask, "_backend", fake)
    result = questions.write(home, db)
    assert result["usable"] == 1 and result["left"] == len(bad)
    assert db.db.execute("SELECT lesson, question FROM questions").fetchall() == [(RID, good)]
    assert questions.write(home, db)["failed_calls"] == 1
    assert all(rid in fake.prompts[1] for rid in ids[1:]) and RID not in fake.prompts[1]
    assert questions.write(home, db)["stopped"]
    assert questions.current(db, reader.Lessons(home)) == {RID: good}


def test_question_limit_leaves_a_turn_for_later_lessons(home, db, monkeypatch, noted):  # noqa: F811
    from self_learn import settings
    from self_learn.occasions import questions

    assert settings.resolve_int(home, "occasions.question_calls") == 4
    (home / "config.yaml").write_text("occasions:\n  question_calls: 1\n")
    ids = [put(home, f"lrn-{i:08x}", status="routed").id for i in range(1, 26)]
    fake = FakeBackend([Text("{}"), Text(json.dumps({"questions": {ids[-1]: "Is the agent opening the kiln?"}}))])
    monkeypatch.setattr(ask, "_backend", fake)
    assert questions.write(home, db)["calls"] == 1
    assert len(fake.specs) == 1 and ids[-2] in fake.prompts[0] and ids[-1] not in fake.prompts[0]
    assert (1, 0, 1, True, 1, "lessons", "waits") in noted["occasions.question_calls"]
    assert questions.write(home, db)["usable"] == 1
    assert ids[-1] in fake.prompts[1]


def test_questions_only_before_a_scheduled_reader_with_a_command(home, monkeypatch):
    from self_learn.occasions import questions

    put(home, status="routed")
    fake = FakeBackend([Text(json.dumps({"questions": {RID: "Is the agent restarting a container?"}}))])
    monkeypatch.setattr(ask, "_backend", fake)
    monkeypatch.setattr(job, "_sweep", lambda home: None)
    seen = []

    def read(home, store, *args):
        seen.append(questions.current(store, reader.Lessons(home)))
        return None

    monkeypatch.setattr(reader, "run", read)
    config = home / "config.yaml"
    config.write_text("occasions:\n  reader_enabled: true\n  search_enabled: false\n")
    assert job.run(home)["status"] == "ok"
    config.write_text("occasions:\n  shortlist_command: sample\n  search_enabled: false\n")
    assert job.run(home)["status"] == "ok"
    config.write_text("occasions:\n  reader_enabled: true\n  shortlist_command: sample\n  search_enabled: false\n")
    assert job.run(home, only="read")["status"] == "ok"
    assert seen == [{}, {}] and not fake.specs
    result = job.run(home)
    assert result["status"] == "ok" and result["questions"]["calls"] == 1
    assert seen[-1] == {RID: "Is the agent restarting a container?"}


def test_question_rewrite_keeps_old_rows_until_each_replacement_is_valid(home, monkeypatch):
    from self_learn.occasions import questions, shortlist

    ids = [put(home, f"lrn-{i:08x}", status="routed").id for i in range(1, 26)]
    lessons = reader.Lessons(home)
    old = {rid: "Is the agent painting a wall?" for rid in ids}
    with store.Store.open(home) as db, db.db:
        db.db.executemany("INSERT INTO questions VALUES (?,?,?)",
                          [(rid, states.text_sha(rec), old[rid]) for rid, rec in lessons.records.items()])
        db.db.execute("DROP TABLE question_methods")  # pre-upgrade cache
        _piece(db, "wall")
    (home / "config.yaml").write_text("occasions:\n  question_calls: 1\n")
    fresh = {rid: "Is the agent choosing a paint?" for rid in ids}
    fake = FakeBackend([Text(json.dumps({"questions": fresh | {RID: "Invalid"}})),
                        Text(json.dumps({"questions": fresh}))])
    monkeypatch.setattr(ask, "_backend", fake)
    sent = []
    monkeypatch.setattr(shortlist, "_exchange", lambda home, cmd, req, report: sent.append(req) or {})
    with store.Store.open(home) as db:
        assert questions.write(home, db)["left"] == 2
        shortlist.prepare(home, db, lessons, [db.pieces()], {}, "rank", 20)
        request, = sent
        assert request["lessons"] == fresh | {rid: old[rid] for rid in (RID, ids[-1])}
    with store.Store.open(home) as db:
        assert questions.write(home, db)["written"] == 2
        assert questions.current(db, lessons) == fresh
        assert questions.write(home, db)["calls"] == 0
    assert len(fake.specs) == 2 and fake.doctrines == [questions._METHOD] * 2


def test_question_method_change_retries_failed_rewrites_without_losing_coverage(home, db, monkeypatch):
    from self_learn.occasions import questions

    put(home, status="routed")
    lessons = reader.Lessons(home)
    old = {RID: "Is the agent painting a wall?"}
    new = {RID: "Is the agent repainting the door?"}
    fake = FakeBackend([Text(json.dumps({"questions": old})), *[Text("{}") for _ in range(3)],
                        Text(json.dumps({"questions": new}))])
    monkeypatch.setattr(ask, "_backend", fake)
    assert questions.write(home, db)["written"] == 1
    monkeypatch.setattr(questions, "_METHOD", questions._METHOD + " First revision.")
    for _ in range(3):
        assert questions.write(home, db)["calls"] == 1
        assert questions.current(db, lessons) == old
    assert questions.write(home, db)["calls"] == 0
    assert not questions.set_aside(db, lessons)
    monkeypatch.setattr(questions, "_METHOD", questions._METHOD + " Next revision.")
    assert questions.write(home, db)["written"] == 1
    assert questions.current(db, lessons) == new
