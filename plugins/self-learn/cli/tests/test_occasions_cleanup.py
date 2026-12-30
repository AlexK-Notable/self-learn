"""The search repairs its own old candidates, within its ordinary limits."""

from dataclasses import asdict
from datetime import timedelta

from self_learn import lesson_title_job, occasions
from self_learn.index import registry
from self_learn.occasions import job, pieces, reader, search, states, store
from self_learn.primitives import chrono
from test_occasions_reader import NOW, RULE, desk  # noqa: F401


def test_weekly_replaces_old_title_candidates_with_real_work(desk, monkeypatch):
    monkeypatch.setattr(registry, "load_provider", lambda **kw: (None, "off"))
    desk.log("real", "paint a real door")
    desk.log("old", "Lesson fields: old title", typed=False, cwd=lesson_title_job.cache_dir(desk.home) / "work")
    with store.Store.open(desk.home) as db:
        # An old, unchanged transcript was cut before the exclusions existed.
        pieces.refresh(desk.home, db, NOW)
        rec = reader.Lessons(desk.home).records[RULE]
        at = chrono.now_iso(NOW - timedelta(days=1))
        old = store.Search(RULE, at, 1, 0, states.text_sha(rec))
        db.save_search(old)
        with db.db:
            db.db.execute("INSERT OR REPLACE INTO pieces VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          ("legacy", "stale", "gone", "old", None, "worker", 1, 1, at,
                           str(lesson_title_job.cache_dir(desk.home) / "work"), "L1 BRIEF Lesson fields: old title",
                           "{}", "expired", at))
        db.save_answer("search-judge-old", ["legacy"], dict(part="search", hits=[], finished=[asdict(old)]), now=NOW)
        db.mark_answer_landed("search-judge-old")
        db.set_meta("search_attempt", NOW - timedelta(days=1))
        model = desk.model(lambda spec: {"clues": {RULE: "paint"}} if spec.prompt.startswith(occasions.SEARCH_CLUE_OPENING)
                           else {"items": [{"lesson": RULE, "piece": "P1", "real": "no"}]})
        done = job.run(desk.home, NOW.timestamp())
        assert not done["errors"] and done["search"] and done["search"]["searched"] == 1
        judge, = model.of(occasions.SEARCH_JUDGE_OPENING)
        assert "real door" in judge.prompt and "old title" not in judge.prompt
        assert db.searches()[RULE].pieces == 1 and db.searches()[RULE].at != at
        assert all(p.session != "old" for p in db.pieces())
        assert all("legacy" not in a["piece_ids"] for a in db.answers())
        assert not search.is_due(desk.home, db, NOW)


def test_cached_header_and_title_folder_are_excluded_even_after_source_loss(desk, monkeypatch):
    from self_learn import miner

    monkeypatch.setattr(registry, "load_provider", lambda **kw: (None, "off"))
    title = lesson_title_job.SESSION_OPENING
    assert miner._is_self_prompt(title)
    desk.log("actual", "Please discuss " + title)
    desk.log("legacy", lesson_title_job.TASK, cwd=lesson_title_job.cache_dir(desk.home) / "work", typed=False)
    with store.Store.open(desk.home) as db:
        pieces.refresh(desk.home, db, NOW)
        at = chrono.now_iso(NOW - timedelta(days=1))
        with db.db:
            db.db.execute("INSERT INTO pieces VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          ("cached", "source", "gone", "mine", None, "worker", 1, 1, at, None,
                           "L1 BRIEF " + title, "{}", "read", at))
        model = desk.model(lambda spec: {"clues": {RULE: "paint"}} if spec.prompt.startswith(occasions.SEARCH_CLUE_OPENING)
                           else {"items": [{"lesson": RULE, "piece": "P1", "real": "no"}]})
        search.run(desk.home, db, NOW)
        judge, = model.of(occasions.SEARCH_JUDGE_OPENING)
        assert "Please discuss" in judge.prompt and "P2" not in judge.prompt
        assert {p.session for p in db.pieces()} == {"actual"}
        pieces.refresh(desk.home, db, NOW)
        assert {p.session for p in db.pieces()} == {"actual"}


def test_title_jobs_in_another_private_cache_are_not_projects_named_work(desk):
    root = desk.tmp / "another" / "self-learn" / "home-12345678"
    desk.log("alternate", "Lesson fields: note", cwd=root / "lesson-titles" / "work", typed=False)
    desk.log("project", "Lesson fields: ours", cwd=desk.shop / "lesson-titles" / "work")
    with store.Store.open(desk.home) as db:
        pieces.refresh(desk.home, db, NOW)
        assert [p.session for p in db.pieces()] == ["project"]


def test_one_turn_calls_sent_through_an_account_are_not_read_as_agent_work(desk):
    root = desk.tmp / "another" / "self-learn" / "home-12345678"
    desk.log("trial", "Strike the lessons that cannot have come up", cwd=root / "accounts" / "work", typed=False)
    desk.log("project", "Strike the lessons that cannot have come up", cwd=desk.shop / "accounts" / "work")
    with store.Store.open(desk.home) as db:
        pieces.refresh(desk.home, db, NOW)
        assert [p.session for p in db.pieces()] == ["project"]
