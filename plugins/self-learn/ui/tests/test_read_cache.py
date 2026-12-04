"""Speed batch 2: the pages' shared read cache, concurrent reads, and the
sections that load after the page appears."""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from self_learn_ui import ledger, models, readcache
from self_learn_ui.models import CliRead
from support import commit_all, make_behavior, make_env, seed_record
from test_humane_home import _client


# ------------------------------------------------------------ the cache itself


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _cache(ttl=30.0):
    clock = Clock()
    return readcache.ReadCache(ttl=ttl, clock=clock), clock


def test_a_cached_read_is_reused_inside_the_expiry_and_dropped_after_it():
    cache, clock = _cache()
    calls = []

    def produce():
        calls.append(1)
        return CliRead(data={"n": len(calls)})

    assert cache.get("report", "s1", produce).data == {"n": 1}
    clock.now += 29
    assert cache.get("report", "s1", produce).data == {"n": 1}
    assert len(calls) == 1
    clock.now += 2  # 31 s after the read
    assert cache.get("report", "s1", produce).data == {"n": 2}
    assert len(calls) == 2


def test_a_ledger_change_invalidates_at_once():
    cache, _clock = _cache()
    calls = []

    def produce():
        calls.append(1)
        return CliRead(data=len(calls))

    assert cache.get("status", (1, "abc"), produce).data == 1
    assert cache.get("status", (1, "abc"), produce).data == 1
    # the refresh generation moved (a verb finished or the watcher fired)
    assert cache.get("status", (2, "abc"), produce).data == 2
    # git HEAD moved with no event at all (a commit made elsewhere)
    assert cache.get("status", (2, "def"), produce).data == 3
    # and the old state does not come back from the dead
    assert cache.get("status", (1, "abc"), produce).data == 4


def test_a_failed_read_is_never_kept():
    cache, _clock = _cache()
    results = [CliRead(data=None, error="boom"), CliRead(data={"ok": True})]
    calls = []

    def produce():
        calls.append(1)
        return results[len(calls) - 1]

    first = cache.get("report", "s", produce)
    assert not first.ok
    second = cache.get("report", "s", produce)
    assert second.ok and second.data == {"ok": True}
    assert len(calls) == 2
    assert cache.get("report", "s", produce).data == {"ok": True}
    assert len(calls) == 2  # the success is kept


def test_concurrent_requests_share_one_read():
    cache, _clock = _cache()
    started = threading.Event()
    release = threading.Event()
    calls = []

    def produce():
        calls.append(1)
        started.set()
        assert release.wait(5)
        return CliRead(data="answer")

    out = []
    threads = [threading.Thread(target=lambda: out.append(cache.get("report", "s", produce))) for _ in range(4)]
    threads[0].start()
    assert started.wait(5)
    for t in threads[1:]:
        t.start()
    time.sleep(0.2)  # the other three are now waiting on the read in flight
    release.set()
    for t in threads:
        t.join(5)
    assert len(calls) == 1
    assert [r.data for r in out] == ["answer"] * 4


def test_a_read_in_flight_is_shared_even_with_nothing_kept():
    cache, _clock = _cache()
    started, release, calls = threading.Event(), threading.Event(), []

    def produce():
        calls.append(1)
        started.set()
        assert release.wait(5)
        return CliRead(data="x")

    out = []
    first = threading.Thread(target=lambda: out.append(cache.get("attention", "s", produce, ttl=0)))
    first.start()
    assert started.wait(5)
    second = threading.Thread(target=lambda: out.append(cache.get("attention", "s", produce, ttl=0)))
    second.start()
    time.sleep(0.2)
    release.set()
    first.join(5)
    second.join(5)
    assert len(calls) == 1 and len(out) == 2
    cache.get("attention", "s", produce, ttl=0)  # nothing was stored
    assert len(calls) == 2


def test_a_failure_in_flight_reaches_every_waiter_and_is_not_kept():
    cache, _clock = _cache()
    started, release = threading.Event(), threading.Event()

    def produce():
        started.set()
        assert release.wait(5)
        return CliRead(data=None, error="down")

    out = []
    threads = [threading.Thread(target=lambda: out.append(cache.get("r", "s", produce))) for _ in range(2)]
    threads[0].start()
    assert started.wait(5)
    threads[1].start()
    time.sleep(0.2)
    release.set()
    for t in threads:
        t.join(5)
    assert [r.error for r in out] == ["down", "down"]
    assert cache.get("r", "s", lambda: CliRead(data=1)).data == 1


def test_what_a_caller_edits_does_not_reach_the_next_caller():
    cache, _clock = _cache()
    a = cache.get("r", "s", lambda: CliRead(data={"rows": [1]}))
    a.data["rows"].append(2)
    b = cache.get("r", "s", lambda: CliRead(data={"rows": ["fresh"]}))
    assert b.data == {"rows": [1]}


def test_head_signature_follows_the_ledgers_commits(tmp_path):
    sb = make_env(tmp_path)
    before = readcache.head_signature(sb.ledger)
    assert before and len(before) >= 40
    (sb.ledger / "note.txt").write_text("x")
    commit_all(sb.ledger, "another commit")
    after = readcache.head_signature(sb.ledger)
    assert after and after != before
    assert readcache.head_signature(tmp_path / "not-a-repo") is None


@pytest.mark.parametrize("packed", [False, True], ids=["loose", "packed"])
def test_head_signature_reads_utf8_git_metadata_under_an_ansi_locale(tmp_path, monkeypatch, packed):
    home = tmp_path / "ledger"
    git_dir = tmp_path / "git-metadata-”"
    home.mkdir()
    git_dir.mkdir()
    (home / ".git").write_text(f"gitdir: ../{git_dir.name}\n", encoding="utf-8")
    ref = "refs/heads/review-”"
    commit = "a" * 40
    (git_dir / "HEAD").write_text(f"ref: {ref}\n", encoding="utf-8")
    if packed:
        (git_dir / "packed-refs").write_text(f"{commit} {ref}\n", encoding="utf-8")
    else:
        loose = git_dir / ref
        loose.parent.mkdir(parents=True)
        loose.write_text(f"{commit}\n", encoding="utf-8")
    read_text = Path.read_text

    def ansi_default(path, encoding=None, *args, **kwargs):
        if path.is_relative_to(tmp_path):
            encoding = encoding or "cp1252"
        return read_text(path, encoding, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", ansi_default)
    assert readcache.head_signature(home) == commit


@pytest.mark.parametrize("metadata", ["HEAD", "loose-ref", "packed-refs"])
def test_page_reads_when_git_metadata_cannot_supply_a_head_signature(tmp_path, reads, metadata):
    sb = make_env(tmp_path)
    git_dir = sb.ledger / ".git"
    with _client(sb) as client:
        ref = "refs/heads/unborn"
        head = git_dir / "HEAD"
        head.write_text(f"ref: {ref}\n", encoding="utf-8")
        broken = git_dir / ref if metadata == "loose-ref" else git_dir / metadata
        broken.parent.mkdir(parents=True, exist_ok=True)
        broken.write_bytes(b"\xff\x9d\n")
        assert client.get("/report/body").status_code == 200
        assert reads.calls["report"] >= 1
        assert readcache.head_signature(sb.ledger) is None


# -------------------------------------------------------------------- pages


class Reads:
    """Count (and optionally gate) the page reads the routes make."""

    def __init__(self, monkeypatch):
        self.calls: dict[str, int] = {}
        self.fail: set[str] = set()
        self.gate = None
        self.report_data = {"buckets": [], "routed_live": [], "series": None}
        for name, attr in (("list", "list_items"), ("status", "status"), ("status-fast", "status_fast"),
                           ("report", "report"), ("mine", "mine_status")):
            monkeypatch.setattr(ledger, attr, self._make(name))

    def _make(self, name):
        def read(home, **kw):
            self.calls[name] = self.calls.get(name, 0) + 1
            if self.gate is not None:
                self.gate(name)
            if name in self.fail:
                return CliRead(data=None, error=f"the {name} read failed")
            return CliRead(data=self._data(name))
        return read

    def _data(self, name):
        if name == "list":
            return []
        if name == "report":
            return self.report_data
        if name == "mine":
            return {"last_run": None, "stale": False, "runs": []}
        return {"buckets": [], "total_pending": 0, "open_followups": 0, "worker_last_run": None,
                "home_state": "ok"}


@pytest.fixture
def reads(monkeypatch):
    return Reads(monkeypatch)


def _bucket_env(tmp_path):
    sb = make_env(tmp_path, skills=("s",))
    seed_record(sb.ledger, make_behavior(scope="skill:s"))
    return sb


def test_pages_share_reads_and_a_ledger_change_drops_them(tmp_path, reads):
    sb = _bucket_env(tmp_path)
    with _client(sb) as client:
        assert client.get("/").status_code == 200
        assert client.get("/report/body").status_code == 200
        assert client.get("/bucket/skill/s/later").status_code == 200
        # Home, Health and the bucket page asked for report and status once between them
        assert reads.calls["report"] == 1 and reads.calls["status"] == 1
        # a finished verb or a watcher event: the next page reads afresh
        client.app.state.refresh_hub.force_refresh("front")
        assert client.get("/report/body").status_code == 200
        assert reads.calls["report"] == 2 and reads.calls["status"] == 2
        # a commit made by anything else, with no event at all
        (sb.ledger / "note.txt").write_text("x")
        commit_all(sb.ledger, "outside write")
        assert client.get("/report/body").status_code == 200
        assert reads.calls["report"] == 3 and reads.calls["status"] == 3


def test_a_page_after_a_write_shows_the_new_state(tmp_path, reads):
    sb = _bucket_env(tmp_path)
    with _client(sb) as client:
        reads.report_data = {"buckets": [], "routed_live": [], "series": None,
                             "counters": {"marker": "old-state"}}
        old = client.get("/report/body")
        assert old.status_code == 200
        reads.report_data = {"buckets": [], "routed_live": [], "series": None,
                             "counters": {"marker": "new-state"}}
        # still inside the expiry and nothing changed: the remembered read is served
        assert client.get("/report/body").text == old.text
        # the runner's refresh callback fires after every verb
        client.app.state.refresh_hub.force_refresh("record:lrn-x")
        fresh = client.get("/report/body")
        assert fresh.text != old.text
        assert "new-state" in fresh.text and "old-state" not in fresh.text


def test_a_browser_reload_forgets_the_remembered_reads(tmp_path, reads):
    sb = _bucket_env(tmp_path)
    with _client(sb) as client:
        client.get("/report/body")
        client.get("/report/body")
        assert reads.calls["report"] == 1
        assert client.get("/report", headers={"Cache-Control": "max-age=0"}).status_code == 200
        client.get("/report/body")
        assert reads.calls["report"] == 2


def test_a_failed_page_read_is_shown_and_not_kept(tmp_path, reads):
    sb = _bucket_env(tmp_path)
    with _client(sb) as client:
        reads.fail.add("report")
        broken = client.get("/report/body")
        assert broken.status_code == 200
        assert "the report read failed" in broken.text and 'role="alert"' in broken.text
        reads.fail.clear()
        healed = client.get("/report/body")
        assert "the report read failed" not in healed.text and 'class="health-tile' in healed.text
        assert reads.calls["report"] == 2  # the failure was not remembered


def test_the_bucket_section_that_loads_late_shows_its_error_state(tmp_path, reads):
    sb = _bucket_env(tmp_path)
    with _client(sb) as client:
        reads.fail.add("report")
        late = client.get("/bucket/skill/s/later")
        assert late.status_code == 200
        assert "Routed here (unavailable)" in late.text
        assert "the report read failed" in late.text
        # a body for a place that is not there is an error status, not a blank
        assert client.get("/bucket/skill/nope/later").status_code == 404


def test_shells_answer_without_waiting_for_the_slow_reads(tmp_path, reads):
    sb = _bucket_env(tmp_path)
    with _client(sb) as client:
        health = client.get("/report")
        assert health.status_code == 200
        assert 'hx-get="/report/body"' in health.text and "Counting the ledger" in health.text
        assert 'data-lazy-section' in health.text and 'data-background-read' in health.text
        bucket = client.get("/bucket/skill/s?queue=1")
        assert bucket.status_code == 200
        assert 'hx-get="/bucket/skill/s/later' in bucket.text and "Reading what was routed" in bucket.text
        assert "report" not in reads.calls and "status" not in reads.calls
        # the query carries over to the body request
        assert 'hx-get="/report/body?q=pkill"' in client.get("/report?q=pkill").text


def test_a_page_runs_its_reads_at_the_same_time(tmp_path, reads):
    sb = _bucket_env(tmp_path)
    barrier = threading.Barrier(4, timeout=5)
    reads.gate = lambda name: barrier.wait() if name in ("list", "status", "report", "mine") else None
    with _client(sb) as client:
        started = time.monotonic()
        # four reads that can only all finish if all four are running at once
        response = client.get("/")
        assert response.status_code == 200, response.text[:300]
    assert time.monotonic() - started < 4.5


def test_concurrent_page_requests_start_one_read(tmp_path, reads):
    sb = _bucket_env(tmp_path)
    release = threading.Event()
    reads.gate = lambda name: release.wait(5) if name == "report" else None
    with _client(sb) as client:
        statuses = []
        threads = [threading.Thread(target=lambda: statuses.append(client.get("/report/body").status_code))
                   for _ in range(2)]
        threads[0].start()
        deadline = time.monotonic() + 5
        while reads.calls.get("report", 0) < 1 and time.monotonic() < deadline:
            time.sleep(0.02)
        threads[1].start()
        time.sleep(0.4)
        release.set()
        for t in threads:
            t.join(10)
    assert statuses == [200, 200]
    assert reads.calls["report"] == 1


def test_health_filter_reuses_the_page_reads_but_not_across_a_change(tmp_path, reads):
    sb = _bucket_env(tmp_path)
    hx = {"HX-Request": "true"}
    with _client(sb) as client:
        client.get("/report/body")
        client.get("/report", params={"q": "x"}, headers=hx)
        client.get("/report", params={"all": "1"}, headers=hx)
        assert reads.calls["report"] == 1
        client.app.state.refresh_hub.force_refresh("front")
        client.get("/report", params={"q": "y"}, headers=hx)
        assert reads.calls["report"] == 2


# ------------------------------------------- lesson reads (S-210)


class Counted:
    """Wrap one real `ledger` read, counting its calls (and the keyword
    arguments of each); `fail` makes that many next calls raise
    `ReadFailed` instead."""

    def __init__(self, monkeypatch, name):
        self.calls: list[dict] = []
        self.fail = 0
        real = getattr(ledger, name)

        def read(*args, **kw):
            self.calls.append(kw)
            if self.fail:
                self.fail -= 1
                raise ledger.ReadFailed(f"the {name} read failed")
            return real(*args, **kw)

        monkeypatch.setattr(ledger, name, read)


def test_a_bucket_page_viewed_again_reads_its_bucket_once_until_the_ledger_changes(
    tmp_path, reads, monkeypatch
):
    """Mutation: call `ledger.bucket_page` directly in `bucket_page` -> the
    second view reads again, red."""
    sb = _bucket_env(tmp_path)
    bucket = Counted(monkeypatch, "bucket_page")
    with _client(sb) as client:
        first = client.get("/bucket/skill/s?queue=1")
        assert first.status_code == 200
        assert client.get("/bucket/skill/s?queue=1").status_code == 200
        assert len(bucket.calls) == 1
        client.app.state.refresh_hub.force_refresh("front")  # a verb finished, or the watcher
        client.get("/bucket/skill/s?queue=1")
        assert len(bucket.calls) == 2
        (sb.ledger / "note.txt").write_text("x")
        commit_all(sb.ledger, "outside write")  # a commit nobody announced
        client.get("/bucket/skill/s?queue=1")
        assert len(bucket.calls) == 3
        client.get("/bucket/skill/s?queue=1")
        assert len(bucket.calls) == 3  # control: remembered again under the new state


def test_a_bucket_read_that_could_not_be_made_is_not_kept(tmp_path, reads, monkeypatch):
    """Mutation: keep a failed read -> the second view repeats the failure
    without reading, red."""
    sb = _bucket_env(tmp_path)
    bucket = Counted(monkeypatch, "bucket_page")
    bucket.fail = 1
    with _client(sb) as client:
        assert client.get("/bucket/skill/s?queue=1").status_code == 503
        assert client.get("/bucket/skill/s?queue=1").status_code == 200
        assert len(bucket.calls) == 2


def test_a_bucket_page_whose_list_failed_inside_is_not_kept(tmp_path, reads, monkeypatch):
    """Gate 8 MINOR 7: the `bucket` read gives a failed queue list as data,
    not as a raise. Mutation: keep every answer -> the second view repeats
    the failure without reading, red."""
    import dataclasses

    sb = _bucket_env(tmp_path)
    calls: list[int] = []
    real = ledger.bucket_page

    def bucket_page(*args, **kw):
        calls.append(1)
        found = real(*args, **kw)
        if len(calls) == 1 and found is not None and found.queue is not None:
            return dataclasses.replace(found, queue=dataclasses.replace(
                found.queue, rows=CliRead(data=None, error="the lesson list could not be read")))
        return found

    monkeypatch.setattr(ledger, "bucket_page", bucket_page)
    with _client(sb) as client:
        first = client.get("/bucket/skill/s?queue=1")
        assert "the lesson list could not be read" in first.text  # control: the failure was shown
        client.get("/bucket/skill/s?queue=1")
        assert len(calls) == 2
        client.get("/bucket/skill/s?queue=1")
        assert len(calls) == 2  # the good answer is kept


def test_a_weekly_report_that_could_not_be_read_from_its_file_is_not_kept(tmp_path, reads, monkeypatch):
    """Gate 8 MINOR 7: the read was made, but the report file could not be
    read (an OSError in the service). Mutation: keep any `read=True`
    answer -> the second view repeats the error without reading, red."""
    sb = _bucket_env(tmp_path)
    found = [ledger.WeeklyReport(text=None, error="the report could not be read: OSError: busy")]
    calls: list = []

    def weekly(home, date=None, *, detail):
        assert detail is True
        calls.append(date)
        return found.pop(0) if found else ledger.WeeklyReport(text=None, error="no weekly report has been written yet")

    monkeypatch.setattr(ledger, "weekly_report", weekly)
    with _client(sb) as client:
        assert "OSError: busy" in client.get("/overseer-report").text  # control
        client.get("/overseer-report")
        assert len(calls) == 2
        client.get("/overseer-report")
        assert len(calls) == 3  # the detailed projection includes current receipts


def test_the_bucket_s_archive_is_read_once_per_ledger_state(tmp_path, reads, monkeypatch):
    """The later-loading section's bucket read with the archive's lessons.
    Mutations: read it directly -> 2 calls, red; key it without the lesson
    ids -> the second set is served the first set's answer, red."""
    sb = _bucket_env(tmp_path)
    bucket = Counted(monkeypatch, "bucket_page")
    reads.report_data = {"buckets": [], "routed_live": [{"id": "lrn-aa000001", "bucket": "s"}],
                         "series": None}
    with _client(sb) as client:
        assert client.get("/bucket/skill/s/later").status_code == 200
        assert client.get("/bucket/skill/s/later").status_code == 200
        assert [c.get("lesson_ids") for c in bucket.calls] == [["lrn-aa000001"]]
        reads.report_data = {"buckets": [], "routed_live": [{"id": "lrn-aa000002", "bucket": "s"}],
                             "series": None}
        # The report itself is remembered too: forget only it, so the bucket
        # read is still held under the same ledger state.
        held = client.app.state.read_cache._entries  # noqa: SLF001
        for key in [k for k in held if k[0] == "report"]:
            del held[key]
        reads.calls.clear()
        client.get("/bucket/skill/s/later")
        assert reads.calls["report"] == 1  # control: the new archive rows were read
        assert [c.get("lesson_ids") for c in bucket.calls] == [["lrn-aa000001"], ["lrn-aa000002"]]


def test_health_reads_the_deferred_lessons_words_once_per_ledger_state(tmp_path, reads, monkeypatch):
    """Mutation: call `ledger.lessons` directly in `_deferred_titles` ->
    the filter's view reads again, red."""
    sb = _bucket_env(tmp_path)
    lessons = Counted(monkeypatch, "lessons")
    reads.report_data = {"buckets": [], "routed_live": [], "series": None,
                         "deferred": [{"id": "lrn-aa000001", "bucket": "s"}]}
    with _client(sb) as client:
        assert client.get("/report/body").status_code == 200
        client.get("/report", params={"q": "x"}, headers={"HX-Request": "true"})
        assert len(lessons.calls) == 1
        client.app.state.refresh_hub.force_refresh("front")
        client.get("/report/body")
        assert len(lessons.calls) == 2


def test_home_reads_the_host_state_once_per_ledger_state(tmp_path, reads, monkeypatch):
    """Mutations: read `ledger.host_state` directly on Home -> 3 calls,
    red; keep a failed one -> the second view still says "could not be
    read" without asking again, red."""
    sb = _bucket_env(tmp_path)
    calls: list[bool] = []
    answers = [ledger.HostState(ok=False), ledger.HostState(ok=True)]

    def host_state(home):
        calls.append(True)
        return answers.pop(0) if answers else ledger.HostState(ok=True)

    monkeypatch.setattr(ledger, "host_state", host_state)
    with _client(sb) as client:
        assert "could not be read just now" in client.get("/").text
        assert "Background syncing is running normally." in client.get("/").text
        client.get("/")
        assert len(calls) == 2


def test_the_weekly_reader_refreshes_receipts_on_every_view(tmp_path, reads, monkeypatch):
    """Mutations: read it directly -> more calls, red; keep a failed read
    -> the second view is 503 without asking, red."""
    sb = _bucket_env(tmp_path)
    found: list = [ledger.WeeklyReport(text=None, error="down", read=False)]
    calls: list = []

    def weekly(home, date=None, *, detail):
        assert detail is True
        calls.append(date)
        return found.pop(0) if found else ledger.WeeklyReport(text="# r\n", error=None, dates=())

    monkeypatch.setattr(ledger, "weekly_report", weekly)
    with _client(sb) as client:
        assert client.get("/overseer-report").status_code == 503
        assert client.get("/overseer-report").status_code == 200
        assert client.get("/overseer-report").status_code == 200
        assert calls == [None, None, None]
        client.get("/overseer-report/2026-10-25")
        assert calls == [None, None, None, "2026-10-25"]  # each date is its own read


def test_an_entry_past_every_expiry_is_dropped_when_anything_is_stored():
    """Keys that name a set of lessons change as the lessons do. Mutation:
    never drop old entries -> the first key is still held, red."""
    cache, clock = _cache(ttl=30.0)
    cache.get(("lessons", ("lrn-1",)), "s1", lambda: CliRead(data=1))
    clock.now += 31
    cache.get(("lessons", ("lrn-2",)), "s1", lambda: CliRead(data=2))
    assert list(cache._entries) == [("lessons", ("lrn-2",))]  # noqa: SLF001
    # A longer expiry asked for by any caller keeps entries that long.
    cache.get("report", "s1", lambda: CliRead(data=3), ttl=300.0)
    clock.now += 100
    cache.get("other", "s1", lambda: CliRead(data=4))
    assert "report" in cache._entries  # noqa: SLF001
