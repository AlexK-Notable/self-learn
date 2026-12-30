"""Long inputs through the same paths as the miner, index and weekly search."""
from contextlib import closing
import hashlib
import math

import pytest

from self_learn import select
from self_learn.accounts import keys
from self_learn.index import gemini, textquery
from self_learn.index.fake import FakeEmbeddingProvider
from self_learn.index.store import LessonIndex, lesson_text
from self_learn.mining import flags, tools
from self_learn.occasions import search, spend, store
from test_mining_tools import home, put  # noqa: F401
from test_occasions_search import NOW


def client(sent, total, each=None):
    def transport(action, body, timeout):
        sent.append(body["requests"])
        rows = [{"values": [1., 0.]} for _ in body["requests"]]
        if each:
            rows[0]["usageMetadata"] = {"promptTokenCount": each}
        return {"embeddings": rows, "usageMetadata": {"promptTokenCount": total}}

    return gemini.GeminiEmbedder(dim=2, api_key="offline", rpm=0, transport=transport)


def test_aggregate_cannot_locate_truncation():
    sent = []
    provider = client(sent, 20228)
    assert len(provider.embed(["word " * 1500] * 4)) == 4
    assert len(sent) == 1 and len(sent[0]) == 4
    for req in sent[0]:
        assert req["embedContentConfig"] == {"autoTruncate": False, "outputDimensionality": 2}
    assert provider.stats["prompt_tokens"] == 20228
    assert provider.stats["truncation_unknown"] == 4
    assert provider.stats["truncated_inputs"] == 0


@pytest.mark.parametrize("method", ["embed", "embed_query", "embed_batch"])
def test_client_refuses_oversize_before_sending_or_booking(method):
    sent = []
    provider = client(sent, 20228)
    kwargs = dict(query=False, before_attempt=lambda: pytest.fail("booked")) if method == "embed_batch" else {}
    with pytest.raises(gemini.GeminiEmbedError):
        getattr(provider, method)(["short", "🙂" * 2048], **kwargs)
    assert provider.stats["requests"] == 0 and sent == []


@pytest.mark.parametrize("texts,each", [(["one"], None), (["one", "two"], 8500)])
def test_known_overflow_is_charged_but_never_returned(texts, each):
    provider = client([], 9000, each)
    with pytest.raises(gemini.GeminiEmbedError):
        provider.embed(texts)
    assert provider.stats["prompt_tokens"] == 9000
    assert provider.stats["truncated_inputs"] == 1


@pytest.mark.parametrize("query", [False, True])
def test_long_interactive_input_preserves_order_and_unicode(query, monkeypatch):
    provider = FakeEmbeddingProvider(2)
    sent = []

    def embed(texts):
        sent.extend(texts)
        return [[0., 1.] if "tail" in part else [1., 0.] for part in texts]

    monkeypatch.setattr(provider, "embed_query" if query else "embed", embed, raising=False)
    body = "🙂" * 4100 + "\ntail"
    first, second = textquery.embed_documents(provider, [body, "next"], interactive=True, query=query)
    assert "".join(sent) == body + "next" and sent[-1] == "next"
    assert max(len(part.encode()) for part in sent) <= 8000
    assert first[0] > first[1] > 0 and math.hypot(*first) == pytest.approx(1)
    assert second == [1., 0.]


def test_key_crossing_split_blocks_the_whole_input(monkeypatch):
    provider = FakeEmbeddingProvider(2)
    monkeypatch.setattr(keys, "_held", {keys.OPENAI: "synthetic-value"})
    with pytest.raises(gemini.GeminiEmbedError, match="held"):
        textquery.embed_documents(provider, ["!" * 7995 + "synthetic-value"])
    assert provider.calls == []


def test_index_replaces_a_legacy_long_vector_once(home, monkeypatch):
    record = put(home, instruction="inspect logs\n" * 800 + "final note")
    text = lesson_text(record)
    provider = FakeEmbeddingProvider(4)
    with closing(LessonIndex.open(home)) as index:
        index.build(None)
        index.vectors.upsert_many([(record.id, hashlib.sha256(text.encode()).hexdigest(), [1.] * 4)],
                                  provider.model_id, "2026-01-01")
        assert index.build(provider).embedded == [record.id]
        assert "".join(provider.calls) == text and all(len(p.encode()) <= 8000 for p in provider.calls)
        assert math.hypot(*index.current_vectors()[record.id]) == pytest.approx(1)
        assert index.build(provider).embedded == []

    monkeypatch.setitem(select.TASK_COSINE_THRESHOLDS, provider.model_id, .70)
    provider.calls.clear()
    query = "review " * 1300
    scores, _, note = select._semantic(home, {record.id: text}, query, provider, context="sample")
    assert not note and record.id in scores and record.id in scores.context
    assert "".join(provider.calls) == query * 2 + "\nTask context:\nsample"
    assert all(len(part.encode()) <= 8000 for part in provider.calls)


def test_rule_sees_only_the_tail_match_at_original_lines(home, monkeypatch):
    record = put(home, status="routed")
    provider = FakeEmbeddingProvider(2)
    with closing(LessonIndex.open(home)) as index:
        index.build(provider)
        rule = index.current_vectors()[record.id]
        sent = []

        def embed(parts):
            sent.extend(parts)
            return [rule if p.startswith("tail") else [-v for v in rule] for p in parts]

        monkeypatch.setattr(provider, "embed", embed)
        work = "ordinary work\n" * 4500 + "tail " * 1400
        stretches = [tools.Stretch(1, 1, 3, "other"), tools.Stretch(4, 51, 300, work)]
        result = flags.flag_rules(index, stretches, cwd=home, provider=provider)
        assert result.mode == "hybrid"
        flag, = result.flags
        assert (flag.after_turn, flag.start_line, flag.end_line, flag.cosine) == (4, 51, 300, pytest.approx(1.))
        assert "".join(sent) == "other" + work and all(len(p.encode()) <= 8000 for p in sent)


def test_weekly_split_pays_for_every_wrapper_and_reuses_whole_pieces(home, monkeypatch):
    from types import SimpleNamespace

    provider = FakeEmbeddingProvider(4)
    monkeypatch.setattr(search.registry, "load_provider", lambda **kw: (provider, ""))
    pieces = [SimpleNamespace(id=str(i), text="語" * 4500) for i in range(100)]
    lessons = {"rule": SimpleNamespace(query="search " * 1400, sha="s", clue=None, eligible={"99"})}
    result = dict(note="", embedding_usd=0.)
    batches = []
    embed = provider.embed

    def send(parts):
        batches.append(len(parts))
        return embed(parts)

    monkeypatch.setattr(provider, "embed", send)
    with store.Store.open(home) as db:
        db.save_vectors(provider.model_id, {"99": [0.] * 4})
        scores = search._semantic(home, db, NOW, lessons, pieces, result)
        assert batches == [2, 100, 100]
        assert "".join(provider.calls) == lessons["rule"].query + "語" * 450000
        assert max(len(p.encode()) for p in provider.calls) <= 8000
        assert scores["rule", "trigger"][99] != 0 and scores["rule", "trigger"][0] == 0
        bound = sum(len((gemini.format_query_text if i < 2 else gemini.format_document_text)(t).encode())
                    for i, t in enumerate(provider.calls))
        assert spend.status(home, NOW)["usd"] == pytest.approx(bound * search._PRICE)
        provider.calls.clear()
        again = search._semantic(home, db, NOW, lessons, pieces, result)
        assert again["rule", "trigger"][99] == pytest.approx(scores["rule", "trigger"][99])
        assert not provider.calls


def test_weekly_stop_between_parts_never_saves_a_prefix(home, monkeypatch):
    from types import SimpleNamespace

    provider = FakeEmbeddingProvider(4)
    monkeypatch.setattr(search.registry, "load_provider", lambda **kw: (provider, ""))
    pieces = [SimpleNamespace(id=str(i), text="short") for i in range(99)]
    pieces.append(SimpleNamespace(id="last", text="語" * 4000))
    lessons = {"rule": SimpleNamespace(query="query", sha="s", clue=None, eligible={"last", "0"})}
    result = dict(note="", embedding_usd=0.)
    budget = iter([1., 1., 0.])
    with store.Store.open(home) as db:
        with monkeypatch.context() as patch:
            patch.setattr(spend, "remaining", lambda *_: next(budget))
            scores = search._semantic(home, db, NOW, lessons, pieces, result)
        assert result["limit_reached"] and len(provider.calls) == 101
        assert scores["rule", "trigger"][0] != 0 and scores["rule", "trigger"][-1] == 0
        provider.calls.clear()
        scores = search._semantic(home, db, NOW, lessons, pieces, dict(note="", embedding_usd=0.))
        assert len(provider.calls) == 2 and "".join(provider.calls) == pieces[-1].text
        assert scores["rule", "trigger"][-1] != 0
