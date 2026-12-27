"""CLI `list` / `status` wiring (T3): pinned --json shapes (08 §1 `--json`
stubs pin incl. the G-3 hardening), defer hiding, unanalyzed counts."""

from drafting_rollback import drafting_enabled  # noqa: F401
import json

import pytest

from self_learn import cli
from self_learn.ledger_ops import create_record, defer_record, stamp_proposal, write_proposal

from support import hook_proposal_fields, days_ago, force_past_deferred, make_behavior, make_home, make_knowledge, proposal_dict

PINNED_ITEM_KEYS = [
    "id",
    "type",
    "scope",
    "kind",
    "status",
    "created_at",
    "age_days",
    "deferred_until",
    "sightings",
    "has_proposal",
    "title",
    "display_title",
    "title_revision",
    "title_origin",
    "proposal_fresh",
    "destination",
    "already_canon",
    # 09 §11 Y-2/Y-11 substrate (10 U0, 2026-07-17):
    "bucket",
    "host_registered",
    "source",
]


@pytest.fixture
def home(monkeypatch, tmp_path):
    h = make_home(tmp_path, skills=("home-assistant",))
    monkeypatch.setenv("SELF_LEARN_HOME", str(h))
    return h


def _list_json(capsys, *flags):
    rc = cli.main(["list", "--json", *flags])
    assert rc == 0
    return json.loads(capsys.readouterr().out)


def test_list_json_full_pinned_shape(home, capsys):
    rec = make_behavior(
        scope="skill:home-assistant",
        record_id="lrn-aa000001",
        created_at=days_ago(3),
        trigger="About to edit .storage while HA is running.\nSecond line ignored.",
    )
    create_record(home, rec)
    write_proposal(
        home,
        "lrn-aa000001",
        proposal_dict(
            destination="hook",
            already_canon=True,
            already_canon_reason="in canon",
            # 02 §1 hook extension (M3): destination hook now requires
            # the structured compile input + replay examples.
            **hook_proposal_fields(),
        ),
    )
    stamp_proposal(home, "lrn-aa000001")

    (item,) = _list_json(capsys)
    assert list(item.keys()) == PINNED_ITEM_KEYS
    assert item["id"] == "lrn-aa000001"
    assert item["type"] == "behavior"
    assert item["scope"] == "skill:home-assistant"
    assert item["kind"] == "anti-pattern"
    assert item["status"] == "pending"
    assert item["age_days"] == 3
    assert item["deferred_until"] is None
    assert item["sightings"] == 1
    assert item["has_proposal"] is True
    assert item["title"] == "About to edit .storage while HA is running."
    assert item["proposal_fresh"] is True
    assert item["destination"] == "hook"
    assert item["already_canon"] is True
    assert item["bucket"] == "home-assistant"
    assert item["host_registered"] is True  # skills_root registered by make_home
    assert item["source"] == "teach"


def test_list_json_no_proposal_defaults(home, capsys):
    create_record(
        home, make_knowledge(scope="user", record_id="lrn-aa000001", fact="The fact line.")
    )
    (item,) = _list_json(capsys)
    assert item["kind"] is None
    assert item["title"] == "The fact line."
    assert (item["display_title"], item["title_revision"], item["title_origin"]) == ("The fact line.", 0, "fallback")
    assert item["has_proposal"] is False
    assert item["proposal_fresh"] is False
    assert item["destination"] is None
    assert item["already_canon"] is False
    assert item["bucket"] == "user"
    assert item["host_registered"] is True  # skills_root registered by make_home
    assert item["source"] == "teach"


def test_list_json_stale_proposal_not_fresh(home, capsys):
    create_record(home, make_behavior(scope="skill:home-assistant", record_id="lrn-aa000001"))
    write_proposal(
        home,
        "lrn-aa000001",
        proposal_dict(scope="skill:home-assistant", record_sha="sha256:000000000000"),
    )
    (item,) = _list_json(capsys)
    assert item["has_proposal"] is True
    assert item["proposal_fresh"] is False
    assert item["destination"] == "skill-md"  # still surfaced from the sibling


def test_list_json_hides_future_deferred_by_default(home, capsys):
    create_record(home, make_knowledge(scope="user", record_id="lrn-aa000001"))
    create_record(home, make_knowledge(scope="user", record_id="lrn-bb000002"))
    defer_record(home, "lrn-bb000002", "2099-01-01")

    items = _list_json(capsys)
    assert [i["id"] for i in items] == ["lrn-aa000001"]

    superset = _list_json(capsys, "--include-deferred")
    assert [i["id"] for i in superset] == ["lrn-aa000001", "lrn-bb000002"]
    deferred = superset[1]
    assert deferred["status"] == "deferred"
    assert deferred["deferred_until"] == "2099-01-01"


def test_list_json_past_deferred_visible_again(home, capsys):
    create_record(home, make_knowledge(scope="user", record_id="lrn-aa000001"))
    # U-verbs STATE1: `defer_record` refuses a past `--until` directly —
    # simulate a deferral that has already ELAPSED instead.
    force_past_deferred(home, "lrn-aa000001", "2020-01-01")
    items = _list_json(capsys)
    assert [i["id"] for i in items] == ["lrn-aa000001"]


def test_list_json_empty_is_empty_array(home, capsys):
    assert _list_json(capsys) == []


def test_list_human_table(home, capsys):
    create_record(
        home,
        make_behavior(
            scope="skill:home-assistant",
            record_id="lrn-aa000001",
            trigger="Trigger line.",
        ),
    )
    rc = cli.main(["list"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "lrn-aa000001" in out
    assert "Trigger line." in out


def test_list_human_zero_state(home, capsys):
    rc = cli.main(["list"])
    assert rc == 0
    assert "0 records" in capsys.readouterr().out


# ------------------------------------------------------------------ status


def test_status_json_pinned_shape_with_unanalyzed(drafting_enabled, home, capsys):
    # skill bucket: 1 analyzed-fresh + 1 unanalyzed + 1 future-deferred
    create_record(
        home,
        make_behavior(
            scope="skill:home-assistant", record_id="lrn-aa000001", created_at=days_ago(5)
        ),
    )
    write_proposal(home, "lrn-aa000001", proposal_dict(scope="skill:home-assistant"))
    stamp_proposal(home, "lrn-aa000001")
    create_record(
        home,
        make_behavior(
            scope="skill:home-assistant", record_id="lrn-bb000002", created_at=days_ago(2)
        ),
    )
    create_record(
        home, make_behavior(scope="skill:home-assistant", record_id="lrn-cc000003")
    )
    defer_record(home, "lrn-cc000003", "2099-01-01")
    # user bucket: 1 unanalyzed (the "project+user" combined scope is dead;
    # doc 13 §3 splits it into separate project and user buckets)
    create_record(home, make_knowledge(scope="user", record_id="lrn-dd000004"))

    rc = cli.main(["status", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload.pop("overseer_last_run") is None
    assert isinstance(payload.pop("overseer_next"), str)
    assert payload == {
        "buckets": [
            {
                "bucket": "home-assistant",
                "scope": "skill",
                "label": "home-assistant",
                "path": None,
                "path_exists": None,
                "pending": 2,  # future-deferred excluded from all counts
                "oldest_days": 5,
                "unanalyzed": 1,
                "unreadable": 0,
            },
            {
                "bucket": "user",
                "scope": "user",
                "label": "Your instructions",
                "path": "~/.claude",
                "path_exists": True,
                "pending": 1,
                "oldest_days": 0,
                "unanalyzed": 1,
                "unreadable": 0,
            },
        ],
        "total_pending": 3,
        "total_unreadable": 0,
        "open_followups": 0,
        "worker_enabled": True,
        "worker_last_run": None,
        "steward_last_run_at": None,
        "steward_cases_since_overseer": 0,
        # S-136: the steward's own verdicts; off by default.
        "steward_enabled": False,
        # T19: supply mix counts pending+resolved by source (the deferred
        # record still counts — it exists, teach-sourced); the metrics'
        # pending_total is STATUS-pending, so the deferred one drops out.
        "supply_mix": {"teach": 4},
        "metrics": {
            "time_to_triage_median_days": None,
            "time_to_triage_median_hours": None,
            "pending_total": 3,
            "pending_over_30d_pct": 0.0,
            "routed_and_corrected": 0,
        },
    }


def test_status_human_mentions_unanalyzed(drafting_enabled, home, capsys):
    create_record(home, make_knowledge(scope="user", record_id="lrn-aa000001"))
    rc = cli.main(["status"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "1 pending" in out
    assert "1 unanalyzed" in out
