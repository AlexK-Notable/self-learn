"""ledger.py's lesson reads (S-209): where a lesson lives,
its whole page in one read, buckets and their clusters, plus the
registry and the host-state read (the sentinel's time). This server opens no lesson file: with no
host service listening (the suite pins a CLI override, so none is ever
asked), each read is `self-learn read <name>`, run against real
throwaway repos.
"""

from __future__ import annotations

import pytest

from self_learn_ui import ledger

from support import (
    make_behavior,
    make_env,
    merge_proposal_text,
    seed_proposal,
    seed_record,
)


@pytest.fixture
def sandbox(tmp_path):
    return make_env(tmp_path, skills=("s",))


class TestLocateRecord:
    def test_finds_pending_skill_record(self, sandbox):
        seed_record(sandbox.ledger, make_behavior(record_id="lrn-aa000001"))
        loc = ledger.locate_record(sandbox.ledger, "lrn-aa000001")
        assert loc is not None
        assert loc.scope == "skill"
        assert loc.bucket_name == "s"
        assert loc.resolved is False
        assert loc.path.name == "lrn-aa000001.md"
        assert loc.bucket_dir == sandbox.ledger / "skills" / "s"

    def test_unknown_id_returns_none(self, sandbox):
        assert ledger.locate_record(sandbox.ledger, "lrn-ffffffff") is None

    def test_malformed_id_returns_none_never_raises(self, sandbox):
        assert ledger.locate_record(sandbox.ledger, "not-an-id") is None

    def test_many_at_once(self, sandbox):
        seed_record(sandbox.ledger, make_behavior(record_id="lrn-aa000001"))
        found = ledger.lessons(sandbox.ledger, ["lrn-aa000001", "lrn-ffffffff"])
        entry = found["lrn-aa000001"]
        assert entry is not None and entry.location == ledger.locate_record(sandbox.ledger, "lrn-aa000001")
        assert found["lrn-ffffffff"] is None
        assert ledger.lessons(sandbox.ledger, []) == {}

    def test_the_next_lesson_in_its_bucket_comes_with_it(self, sandbox):
        """The next pick after a verb, in the same read (`next_in`).
        Mutation: leave `next` out of the read's arguments -> red."""
        seed_record(sandbox.ledger, make_behavior(record_id="lrn-aa000001", created_at="2026-01-01T00:00:00Z"))
        seed_record(sandbox.ledger, make_behavior(record_id="lrn-aa000002", created_at="2026-01-02T00:00:00Z"))
        entry = ledger.lesson(sandbox.ledger, "lrn-aa000001", next_in=True)
        assert entry is not None and entry.next_id == "lrn-aa000002" and entry.queue_error is None
        bare = ledger.lesson(sandbox.ledger, "lrn-aa000001")
        assert bare is not None and bare.next_id is None  # control: only when asked


class TestRecordPage:
    def test_reads_the_lesson_s_fields_and_body(self, sandbox):
        seed_record(sandbox.ledger, make_behavior(record_id="lrn-aa000002"))
        page = ledger.record_page(sandbox.ledger, "lrn-aa000002")
        assert page is not None and page.salvage is None
        record = page.record
        assert record is not None
        assert record.id == "lrn-aa000002"
        assert record.type == "behavior"
        assert record.status == "pending"
        assert "Stop the container first." in record.body
        assert ledger.record_title(record) == "About to edit .storage while HA is running."
        assert page.place == {"label": "s", "path": None, "path_exists": None}
        assert page.queue is not None and page.queue.ok
        assert [row["id"] for row in page.queue.data] == ["lrn-aa000002"]

    def test_an_unknown_id_has_no_page(self, sandbox):
        assert ledger.record_page(sandbox.ledger, "lrn-ffffffff") is None

    def test_an_unparseable_file_gives_its_salvage(self, sandbox):
        path = seed_record(sandbox.ledger, make_behavior(record_id="lrn-aa000003"))
        path.write_text("not a record at all", encoding="utf-8")
        page = ledger.record_page(sandbox.ledger, "lrn-aa000003")
        assert page is not None and page.record is None
        assert page.salvage == ledger.SalvageRecord("lrn-aa000003", path, None, "not a record at all")

    def test_a_read_that_cannot_be_made_is_loud(self, sandbox, monkeypatch):
        """Never "not found" for a read that failed."""
        monkeypatch.setenv("SELF_LEARN_UI_CLI_BIN", "/nonexistent/self-learn")
        with pytest.raises(ledger.ReadFailed):
            ledger.record_page(sandbox.ledger, "lrn-aa000003")


class TestProposalParts:
    def test_no_sibling_is_none_none(self, sandbox):
        seed_record(sandbox.ledger, make_behavior(record_id="lrn-aa000003"))
        page = ledger.record_page(sandbox.ledger, "lrn-aa000003")
        assert page is not None and page.record is not None  # control
        assert (page.proposal, page.proposal_error, page.proposal_text, page.diff_text) == (None,) * 4

    def test_valid_sibling_parses(self, sandbox):
        seed_record(sandbox.ledger, make_behavior(record_id="lrn-aa000004"))
        seed_proposal(sandbox.ledger, "lrn-aa000004", destination="skill-md")
        page = ledger.record_page(sandbox.ledger, "lrn-aa000004")
        assert page is not None
        assert page.proposal_error is None
        assert page.proposal is not None
        assert page.proposal["destination"] == "skill-md"
        assert page.proposal_text is not None
        assert "destination: skill-md" in page.proposal_text

    def test_unparseable_sibling_surfaces_error_not_a_crash(self, sandbox):
        seed_record(sandbox.ledger, make_behavior(record_id="lrn-aa000005"))
        bucket_dir = sandbox.ledger / "skills" / "s"
        (bucket_dir / "proposals").mkdir(parents=True, exist_ok=True)
        (bucket_dir / "proposals" / "lrn-aa000005.yaml").write_text(
            "{{{not yaml", encoding="utf-8"
        )
        page = ledger.record_page(sandbox.ledger, "lrn-aa000005")
        assert page is not None
        assert page.proposal is None
        assert page.proposal_error is not None
        assert page.proposal_text == "{{{not yaml"

    def test_diff_sibling_read_verbatim(self, sandbox):
        seed_record(sandbox.ledger, make_behavior(record_id="lrn-aa000006"))
        bucket_dir = sandbox.ledger / "skills" / "s"
        (bucket_dir / "proposals").mkdir(parents=True, exist_ok=True)
        text = "--- a/SKILL.md\n+++ b/SKILL.md\n+new line\n"
        (bucket_dir / "proposals" / "lrn-aa000006.diff").write_text(text, encoding="utf-8")
        page = ledger.record_page(sandbox.ledger, "lrn-aa000006")
        assert page is not None and page.diff_text == text


class TestBuckets:
    def test_no_proposals_dir_no_clusters(self, sandbox):
        seed_record(sandbox.ledger, make_behavior(record_id="lrn-aa000001"))  # makes the bucket
        bucket = ledger.find_bucket(sandbox.ledger, "skill", "s")
        assert bucket is not None and bucket.path == sandbox.ledger / "skills" / "s"
        assert bucket.clusters == ()

    def test_valid_cluster_kept_invalid_ones_skipped(self, sandbox):
        seed_record(sandbox.ledger, make_behavior(record_id="lrn-aa000007"))
        seed_record(sandbox.ledger, make_behavior(record_id="lrn-aa000008"))
        proposals = sandbox.ledger / "skills" / "s" / "proposals"
        proposals.mkdir(parents=True, exist_ok=True)
        (proposals / "merge-deadbeef.yaml").write_text(
            merge_proposal_text("merge-deadbeef", ["lrn-aa000007", "lrn-aa000008"], "lrn-aa000007"),
            encoding="utf-8",
        )
        (proposals / "merge-baadf00d.yaml").write_text(
            "cluster_id: merge-baadf00d\nrecords: [lrn-aa000009]\n",  # <2 records: invalid
            encoding="utf-8",
        )
        (proposals / "merge-c0ffee00.yaml").write_text("{{{not yaml", encoding="utf-8")
        bucket = ledger.find_bucket(sandbox.ledger, "skill", "s")
        assert bucket is not None
        assert [c["cluster_id"] for c in bucket.clusters] == ["merge-deadbeef"]
        assert bucket.clusters[0]["suggested_survivor"] == "lrn-aa000007"

    def test_unknown_bucket_is_none(self, sandbox):
        seed_record(sandbox.ledger, make_behavior(record_id="lrn-aa000001"))
        assert ledger.find_bucket(sandbox.ledger, "skill", "s") is not None  # control
        assert ledger.find_bucket(sandbox.ledger, "project", "s") is None

    def test_project_bucket_carries_its_folder(self, sandbox):
        record = make_behavior(scope="project", record_id="lrn-aa00000a")
        seed_record(sandbox.ledger, record, project_path=sandbox.host)
        from self_learn.hosts import slug_for

        bucket = ledger.find_bucket(sandbox.ledger, "project", slug_for(sandbox.host))
        assert bucket is not None and bucket.project_path == str(sandbox.host.resolve())
        seed_record(sandbox.ledger, make_behavior(record_id="lrn-aa000001"))
        assert ledger.find_bucket(sandbox.ledger, "skill", "s").project_path is None
        listed = {(b.scope, b.name): b for b in ledger.discover_buckets(sandbox.ledger)}
        assert listed[("project", slug_for(sandbox.host))].project_path == str(sandbox.host.resolve())
        assert listed[("project", slug_for(sandbox.host))].clusters == ()  # the list carries none


class TestReadRegistry:
    def test_parses_the_real_card_sections_registry(self):
        registry = ledger.read_registry()
        keys = {r["key"] for r in registry}
        assert {"headline", "provenance", "impact", "discuss"} <= keys
        headline = next(r for r in registry if r["key"] == "headline")
        assert headline["label"] == "What this is about"
        assert headline["order"] == 10
        # ascending order — the registry's own render contract
        assert [r["order"] for r in registry] == sorted(r["order"] for r in registry)

    def test_lint_and_conflict_sections_registered_after_discuss(self):
        """FW-31/FW-32 (Y-22/Y-23): both riders register as optional card
        sections ordered strictly after `discuss` (40) — neither may ever
        hijack the Y-9 leading line, which is `cards[0]` in registry
        order."""
        registry = ledger.read_registry()
        by_key = {r["key"]: r for r in registry}
        assert by_key["lint"]["required"] == "optional"
        assert by_key["conflict"]["required"] == "optional"
        assert by_key["lint"]["order"] > by_key["discuss"]["order"]
        assert by_key["conflict"]["order"] > by_key["discuss"]["order"]
        # plain-words labels — no jargon leaking into the conflict label
        for banned in ("canon", "contradiction"):
            assert banned not in by_key["conflict"]["label"].lower()


class TestHostState:
    """The sentinel's time now comes from the `host-state` read (S-NEXT-
    host-reads-4): here `self-learn read host-state`, run for real."""

    def test_no_sentinel_file_is_none(self, sandbox, monkeypatch):
        monkeypatch.setenv("XDG_CACHE_HOME", sandbox.env["XDG_CACHE_HOME"])
        state = ledger.host_state(sandbox.ledger)
        assert state.ok  # control: the read was made
        assert state.sentinel_mtime is None

    def test_existing_sentinel_returns_its_mtime(self, sandbox, monkeypatch, tmp_path):
        """Mutation: `host_state` drops the read's `sentinel_mtime` -> red."""
        monkeypatch.setenv("XDG_CACHE_HOME", sandbox.env["XDG_CACHE_HOME"])
        from self_learn import sentinel as sl_sentinel

        path = sl_sentinel.sentinel_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(sl_sentinel.sentinel_line(), encoding="utf-8")
        mtime = ledger.host_state(sandbox.ledger).sentinel_mtime
        assert mtime is not None
        assert mtime == pytest.approx(path.stat().st_mtime)

    def test_a_read_that_could_not_be_made_is_not_ok(self, sandbox, monkeypatch):
        """Mutation: a failed read answers `ok=True` (the page would then say
        syncing is off when it was never read) -> red."""
        monkeypatch.setattr(ledger, "_read", lambda *a, **k: ledger.CliRead(data=None, error="down"))
        state = ledger.host_state(sandbox.ledger)
        assert state == ledger.HostState(ok=False)
