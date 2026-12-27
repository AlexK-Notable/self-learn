"""The default reading budget and priority order."""

from datetime import timedelta

from self_learn import settings, settings_plain
from self_learn.occasions import reader, store
from test_occasions_reader import NOW, cut, desk, settle  # noqa: F401


def test_default_queue_reads_busy_days_and_expires_only_over_a_week(desk):
    settle(desk, pieces_per_call=1)
    desk.log("new", *(f"piece {n}" for n in range(46)))
    desk.log("expired", "too old", at=NOW - timedelta(days=7, seconds=1, minutes=1))
    desk.model(lambda spec: {"occasions": []})
    with store.Store.open(desk.home) as db:
        cut(desk, db)
        done = reader.run(desk.home, db, NOW)
        assert done["calls"] == done["read"] == 45
        assert [p.start for p in db.pieces(states=["waiting"])] == [1]
        assert [p.session for p in db.pieces(states=["expired"])] == ["expired"]
    for text in (settings.by_name("occasions.calls_per_night").description,
                 settings_plain.plain_for("occasions.calls_per_night").plain):
        assert "1,800" in text and "busy" in text
        assert "480" in text and "7 days" in text and "higher" in text
    plain = settings_plain.plain_for("occasions.calls_per_night").plain
    assert plain.startswith("Each night self-learn reads what your agents did and notes where one of your lessons applied")
