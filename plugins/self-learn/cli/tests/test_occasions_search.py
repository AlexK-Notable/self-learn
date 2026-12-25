"""The weekly queue, what the judge actually sees and what survives a stop."""

import importlib.util
import json
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from self_learn import ask, hosts, miner, occasions
from self_learn.index import gemini, registry
from self_learn.index.fake import FakeEmbeddingProvider
from self_learn.invocation.fake import Exits, FakeBackend, Text
from self_learn.occasions import presence, search, spend, states, store
from self_learn.primitives import chrono
from support import make_home
from test_mining_tools import put
from test_skill_loads import _tracked

NOW = datetime(2026, 1, 20, tzinfo=timezone.utc)
WEEK = timedelta(days=7)
RID = "lrn-00000001"


def _check(items, pieces, lessons):
    good, dropped = [], []
    for item in items:
        p = pieces[int(item["piece"][1:]) - 1]
        assert item["lesson"] in lessons[p.id]
        if item["quote"] not in p.text:
            dropped.append("wrong quote")
            continue
        good.append(dict(piece_id=p.id, lesson=item["lesson"], line=1, at=p.at, uuid=None,
                         result=item["result"], what=item["what"]))
    return good, dropped


@pytest.fixture
def home(tmp_path, monkeypatch):
    ledger = make_home(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(ledger))
    return ledger


@pytest.fixture
def db(home, monkeypatch):
    for name in ("SELF_LEARN_PROVIDER", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
                 "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "SELF_LEARN_ANTHROPIC_API_KEY",
                 *gemini.KEY_ENV_VARS):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SELF_LEARN_EMBED_PROVIDER", "gemini")
    # Stand in for the reader only until its module is present.
    if importlib.util.find_spec("self_learn.occasions.answers") is None:
        answers = SimpleNamespace(check_items=_check)
        monkeypatch.setitem(sys.modules, "self_learn.occasions.answers", answers)
        monkeypatch.setattr(occasions, "answers", answers, raising=False)
    with store.Store.open(home) as db:
        yield db


def _piece(db, key, text="docker", state="new", cwd=None, ago=1):
    at = chrono.now_iso(NOW - timedelta(hours=ago))
    with db.db:
        db.db.execute("INSERT INTO pieces VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (key, key, "missing", key, None, "worker", 1, 1, at, str(cwd) if cwd else None,
                       "L1 AGENT " + text, state, at))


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
    assert "key" in result["embedding_note"] and "keywords alone" in result["embedding_note"]
    clues, judge = fake.prompts
    assert clues.startswith(search.CLUE_HEADER) and judge.startswith(search.JUDGE_HEADER)
    assert all(miner._is_self_prompt(text) for text in fake.prompts + fake.doctrines)
    assert all(word + " docker" in judge for word in ("skipped", "failed", "expired", "read"))
    assert all(word + " docker" not in judge for word in ("duplicate", "before", "stale", "outside"))
    assert not search.is_due(home, db, NOW + WEEK - timedelta(seconds=1))
    assert search.is_due(home, db, NOW + WEEK)
    (home / "config.yaml").write_text("occasions:\n  search_enabled: false\n")
    assert not search.is_due(home, db, NOW + WEEK)


def test_rotation_after_failure_and_rewording(home, db, monkeypatch):
    ids = [f"lrn-{i:08x}" for i in range(1, 123)]
    hashes = {rid: states.text_sha(put(home, rid, status="routed")) for rid in ids}
    _tracked(home, [dict(kind="fire", record=ids[0], result="followed", occurred_at=chrono.now_iso(NOW))])
    for i in range(5):
        _piece(db, str(i))
    fake = FakeBackend([_clues(ids[1:101]), _clues(ids[101:121]), _no(ids[1:21]), Exits(1, "cannot answer"),
                        _clues([ids[1]]), _no([ids[1]] + ids[21:40]),
                        _clues([ids[-1]]), _no([ids[-1]] + ids[2:21])])
    monkeypatch.setattr(ask, "_backend", fake)
    result = search.run(home, db, NOW)
    assert result["stopped"] and result["searched"] == 20 and result["calls"] == 2
    assert not search.is_due(home, db, NOW + timedelta(days=1))
    assert ids[100] in fake.prompts[0] and ids[101] not in fake.prompts[0]
    assert ids[120] in fake.prompts[1] and ids[-1] not in fake.prompts[1]
    changed = put(home, ids[1], status="routed", trigger="docker reworded")
    (home / "config.yaml").write_text("occasions:\n  search_calls: 1\n")
    result = search.run(home, db, NOW + WEEK)
    assert result["calls"] == 1 and result["searched"] == 20
    assert ids[1] in fake.prompts[4] and ids[21] not in fake.prompts[4]
    assert db.searches()[ids[1]].text_sha == states.text_sha(changed)
    assert {k for k, v in db.searches().items() if v.at == chrono.now_iso(NOW + WEEK)} == {ids[1], *ids[21:40]}

    # Once every lesson has had a turn, the oldest search wins even at the end of the list.
    for rid in ids[40:]:
        at = NOW - WEEK if rid == ids[-1] else NOW + WEEK
        db.save_search(store.Search(rid, chrono.now_iso(at), 5, 0, hashes[rid]))
    assert search.run(home, db, NOW + 2 * WEEK)["searched"] == 20
    assert db.searches()[ids[-1]].at == chrono.now_iso(NOW + 2 * WEEK)


def test_bad_evidence_and_missing_pairs_never_finish_a_lesson(home, db, monkeypatch):
    ids = [put(home, f"lrn-{i:08x}", status="routed").id for i in range(1, 7)]
    _piece(db, "read", "docker " * 16, "read")
    monkeypatch.setattr(presence, "judge", lambda *args: ("present", False))
    items = [dict(piece="P1", lesson=rid, real="yes", line=1, quote=quote, result=result, what="a restart")
             for rid, quote, result in zip(ids, ["docker", "docker", "invented", "docker " * 16],
                                           ["followed", "problem", "followed", "ignored"])]
    items.append(dict(piece="P1", lesson=ids[4], real="no"))
    fake = FakeBackend([_clues(ids), Text(json.dumps(dict(items=items)))])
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
    assert result["searched"] == 3 and len(fake.prompts) == 2 and not db.answers(landed=False)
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
    assert result["searched"] == 1 and "keywords alone" in result["embedding_note"]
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
    assert "saved embeddings" in again["embedding_note"]
    assert [a["piece_ids"] for a in db.answers() if a["piece_ids"]] == [["0", "2", "1", "5", "3"]] * 3
