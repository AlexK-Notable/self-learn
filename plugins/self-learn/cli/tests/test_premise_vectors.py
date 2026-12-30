"""The hand-written side is stable. The lessons it covers can change."""
import json

import pytest

from self_learn import canon_watch, premise_sweep
from self_learn.index import textquery
from self_learn.index.fake import FakeEmbeddingProvider
from self_learn.index.store import LessonIndex, lesson_text
from test_mining_tools import home, put  # noqa: F401


@pytest.mark.parametrize("legacy", [{}, {"lrn-00000001": 0.83}])
def test_change_reuses_only_its_vector(home, tmp_path, monkeypatch, legacy):
    provider = FakeEmbeddingProvider()
    monkeypatch.setattr(textquery, "load_provider", lambda: (provider, ""))
    original = put(home, status="routed")
    change = canon_watch.Change("rules.md", "2026-01-01", "0123456789ab", lesson_text(original))
    kept = canon_watch.watch_dir(tmp_path) / f"semantic-{change.sha}.json"
    kept.parent.mkdir()
    kept.write_text(json.dumps(legacy))

    def sweep(*ids):
        return premise_sweep._canon_semantic(home, tmp_path, change, set(ids))

    def build():
        index = LessonIndex.open(home)
        try:
            assert not index.build(provider).embed_error
        finally:
            index.close()
        provider.calls.clear()

    build()
    assert sweep(original.id) == {original.id: 1.0}
    assert provider.calls == [change.text]
    put(home, status="routed", trigger="publish recipes", instruction="check ingredients")
    build()
    assert sweep(original.id) == {}
    added = put(home, "lrn-00000002", status="routed")
    build()
    assert sweep(original.id, added.id) == {added.id: 1.0}
    assert sweep(original.id) == {}
    assert provider.calls == []

    provider = FakeEmbeddingProvider(seed=1)
    build()
    assert sweep(added.id) == {added.id: 1.0}
    assert provider.calls == [change.text]
