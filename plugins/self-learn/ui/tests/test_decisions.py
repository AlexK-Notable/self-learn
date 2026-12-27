"""Decisions uses bounded host reads and the existing, explicit seen verb."""
from datetime import date, timedelta

import pytest

from self_learn_ui import ledger
from self_learn_ui.runner import FakeRunner, RunResult
from test_inbox import HX, Reads, _doc, make_client

# One reading of the clock for the whole file: a run that passes midnight
# must not give the fake reads a range whose two ends are a day apart.
_TODAY = date.today()
TODAY = str(_TODAY)
YESTERDAY = str(_TODAY - timedelta(days=1))
RUN = "run-000000ad0000"
RUN_KIND = "decided.steward-run"
EVENT = "att-000000000001"
LAST_CASE = "case-00000049"
LAST_LINK = f"/decisions?run={RUN}&case={LAST_CASE}#case-{LAST_CASE}"
DAILY = [
    (RUN_KIND, "Nightly review: 73 decisions"),
    ("decided.hook-activated", "Enabled the sample hook"),
    ("decided.always-loaded", "Changed the handover sheet"),
    ("decided.registration", "Registered the catalog"),
    ("decided.skill", "Edited the proofing skill"),
    ("decided.notice", "A notice"),
    ("decided.grant-use", "Used a permission"),
    ("decided.withdrawn", "Withdrew a question"),
    ("decided.reading", "Revised a reading"),
    ("decided.future-shape", "Recorded a future event"),
]


def event(kind, title, index, *, day=TODAY):
    return dict(item_id=f"att-{index + 1:012x}", day=day, at=day, kind=kind, title=title,
                seen=False, run_id=RUN if kind == RUN_KIND else None,
                available_actions=["workspace"], lesson_id=None, report_date=None)


class DecisionReads:
    def __init__(self):
        self.calls = []
        self.rows = [event(kind, title, i) for i, (kind, title) in enumerate(DAILY)]
        self.rows.append(dict(event("weekly-report", "Sunday paper proof", 10, day=YESTERDAY),
                              item_id=None, seen=None, report_date=YESTERDAY, available_actions=["report"]))
        self.fail_page = False
        self.restarted = False

    def decisions(self, home, *, start=None, end=None, day=None, kind=None, cursor=None):
        self.calls.append(("decisions", day, kind, cursor))
        if self.fail_page:
            raise ledger.ReadFailed("sample read failed")
        rows = [r for r in self.rows if (day == "all" or r["day"] == (day or TODAY))
                and (not kind or r["kind"] == kind)]
        return dict(range={"from": start or str(_TODAY - timedelta(days=20)), "to": end or TODAY},
                    day=day or TODAY, days=[dict(date=d, total=sum(r["day"] == d for r in self.rows))
                                              for d in dict.fromkeys(r["day"] for r in self.rows)],
                    kinds=list(dict.fromkeys(r["kind"] for r in self.rows)),
                    rows=rows, matching=len(rows), next_cursor="sample-cursor" if day == "all" else None,
                    restarted=self.restarted)

    def nightly_run(self, home, run_id, *, case_id=None, cursor=None):
        self.calls.append(("nightly-run", run_id, case_id, cursor))
        if run_id != RUN or case_id not in (None, LAST_CASE):
            raise ledger.ReadFailed("the case does not belong to this run")
        offset = 72 if case_id else cursor or 0
        rows = [
            dict(case_id=f"case-{i:08x}", lesson_ids=["lrn-00000001"] if i != 2 else [],
                 display_title="Keep `raw.wav`" if i != 2 else None,
                 title_origin="fallback" if i == 3 else "owner", title_revision=1,
                 group={1: "refused", 2: "unknown"}.get(i, "kept"),
                 not_done="refused" if i == 1 else None, reason_excerpt="A short excerpt",
                 verb="route" if i == 1 else ("no-action" if i != 2 else None))
            for i in range(offset + 1, min(offset + 9, 74))
        ]
        return dict(run_id=run_id, day=TODAY, total=73, outcomes={"kept": 71, "refused": 1, "unknown": 1},
                    offset=offset, next=offset + 8 if offset + 8 < 73 else None, rows=rows)

    def case_reason(self, home, case_id):
        self.calls.append(("case-reason", case_id))
        if case_id == "case-00000002":
            return dict(id=case_id, error="case is missing")
        return dict(id=case_id, question="Keep the sample?", verb="no-action", confidence="settled",
                    because="The paper proof agrees.\n\nThe sample uses `raw.wav`.", excerpt="<case text>")


@pytest.fixture
def decision_client(tmp_path, monkeypatch):
    reads = DecisionReads()
    for name in ("decisions", "case_reason", "nightly_run"):
        monkeypatch.setattr(ledger, name, getattr(reads, name))
    runner = FakeRunner()
    client, *_ = make_client(tmp_path, monkeypatch, Reads(_doc()), runner=runner)
    return client, reads, runner


def test_directory_filters_use_real_kinds_counts_and_destinations(decision_client, monkeypatch):
    client, reads, runner = decision_client

    async def deny_writes(argv):
        pytest.fail(f"GET called a verb: {argv}")

    monkeypatch.setattr(runner, "run", deny_writes)
    response = client.get("/decisions")
    assert response.status_code == 200
    body = response.text
    assert "11 records over 21 days" in body and 'aria-label="10 matching records"' in body
    for kind, label in DAILY:
        assert f'data-decision-kind-row="{kind}"' in body and label in body
    assert "Future shape" in body and '<a class="decision-title" href="/inbox/att-000000000002">' in body
    assert reads.calls == [("decisions", None, None, None)]

    all_days = client.get("/decisions?day=all&kind=weekly-report").text
    assert 'aria-label="1 matching record"' in all_days and "11 records over 21 days" in all_days
    assert f'href="/overseer-report/{YESTERDAY}">Sunday paper proof' in all_days
    assert DAILY[0][1] not in all_days
    assert "Next page" in all_days

    history = client.get(f"/decisions?from={_TODAY - timedelta(days=29)}&to={TODAY}").text
    assert "11 records over 30 days" in history and "Latest 21 days" in history

    reads.restarted = True
    restarted = client.get("/decisions?day=all&cursor=sample-cursor").text
    assert "The history changed" in restarted and "Next page" not in restarted and "First page" in restarted
    assert "data-decision-kind-row" not in restarted


def test_reclassified_project_refusal_has_a_plain_name(decision_client):
    client, reads, _ = decision_client
    reads.rows = [event("host.commit-refused", "Example refused the commit", 0)]
    page = client.get("/decisions").text
    assert "Example refused the commit" in page
    assert "Project refused a commit" in page


def test_empty_and_failed_reads_have_distinct_states(decision_client):
    client, reads, _ = decision_client
    body = client.get("/decisions?kind=unknown").text
    assert "11 records over 21 days" in body and "No records match this day and kind." in body
    reads.rows = []
    body = client.get("/decisions").text
    assert "0 records over 21 days" in body and "There are no decisions in this date range." in body
    reads.fail_page = True
    broken = client.get("/decisions")
    assert broken.status_code == 503 and "sample read failed" in broken.text and "Retry" in broken.text
    assert "There are no decisions" not in broken.text


def test_last_case_overrides_day_and_kind_and_seeks_once(decision_client):
    client, reads, runner = decision_client
    response = client.get(f"/decisions?day={YESTERDAY}&kind=decided.notice&run={RUN}&case={LAST_CASE}")
    assert response.status_code == 200
    assert reads.calls == [("nightly-run", RUN, LAST_CASE, None), ("case-reason", LAST_CASE),
                           ("decisions", TODAY, RUN_KIND, None)]
    body = response.text
    assert 'id="run-' + RUN + '" class="decision-run" open' in body
    last = body.split(f'id="case-{LAST_CASE}"', 1)[1]
    assert f'data-run-case="{LAST_CASE}"' in last and "Decisions 73–73 of 73" in body
    assert "The paper proof agrees." in last and "<code>raw.wav</code>" in last
    assert "&lt;case text&gt;" in last and "<case text>" not in last
    assert runner.calls == []


def test_group_paging_and_refused_or_missing_cases(decision_client):
    client, reads, _ = decision_client
    body = client.get(f"/decisions/run/{RUN}").text
    assert body.count('class="decision-case"') == 8 and "Decisions 1–8 of 73" in body
    assert 'data-outcome="refused">Not carried out, nothing changed <strong>1' in body
    assert 'data-outcome="unknown">Outcome unknown <strong>1' in body
    assert "Original wording" in body and "<code>raw.wav</code>" in body
    assert "Refused by the ledger" in body and "The paper proof agrees." not in body
    assert reads.calls == [("nightly-run", RUN, None, None)]
    body = client.get(f"/decisions/run/{RUN}?offset=8").text
    assert "Decisions 9–16 of 73" in body and "Previous eight" in body and "Next eight" in body
    case = client.get("/inbox/case/case-00000002")
    assert case.status_code == 404 and "The case could not be opened" in case.text
    assert "case is missing" in case.text and "Because:" not in case.text
    assert client.get("/inbox/case/case-00000002", headers=HX).status_code == 200
    wrong = client.get(f"/decisions?run={RUN}&case=case-00000002")
    assert "the case does not belong" in wrong.text
    assert reads.calls.count(("case-reason", "case-00000002")) == 2


def test_shared_case_fragment_preserves_recorded_outcome_and_retry(decision_client, monkeypatch):
    client, reads, _ = decision_client
    url = f"/inbox/case/{LAST_CASE}"
    monkeypatch.setattr(ledger, "case_reason", lambda home, case_id: {
        **reads.case_reason(home, case_id), "outcome": "replaced"})
    assert "Replaced with a new version (held firmly)" in client.get(url).text

    def fail(home, case_id):
        raise ledger.ReadFailed("connection failed")

    monkeypatch.setattr(ledger, "case_reason", fail)
    direct = client.get(url)
    assert direct.status_code == 503
    inline = client.get(url, headers=HX)
    assert inline.status_code == 200 and "Retry case" in inline.text
    assert "The case could not be opened" in inline.text and "Because:" not in inline.text


def test_mark_seen_uses_existing_verbs_and_keeps_receipt_after_read_failure(decision_client):
    client, reads, runner = decision_client
    bad = client.post("/decisions/seen", headers=HX, data={"item_id": "--all-decided"})
    assert "could not be identified" in bad.text and runner.calls == []
    runner.queue_result(RunResult(1, stderr="No such item"))
    refused = client.post("/decisions/seen", headers=HX, data={"item_id": EVENT})
    assert "No such item" in refused.text and "Decision marked seen." not in refused.text
    import re
    kind = "decided.notice"
    reads.rows.extend([dict(event(kind, "Another notice", 40), seen=True), event(kind, "Yesterday", 41, day=YESTERDAY)])
    path = f"?day={TODAY}&kind={kind}"
    body = client.get("/decisions" + path).text
    ids = re.findall(r'<input type="hidden" name="item_id" value="([^"]+)"', body)
    assert ids == [reads.rows[5]["item_id"], reads.rows[-2]["item_id"]]
    assert "Mark these 2 seen" in body
    reads.fail_page = True
    saved = client.post("/decisions/seen" + path, headers=HX, data={"item_id": ids})
    assert saved.status_code == 200 and "Decisions marked seen." in saved.text
    assert "sample read failed" in saved.text and f"day={TODAY}&amp;kind={kind}" in saved.text
    assert runner.calls == [["attention", "seen", EVENT], ["attention", "seen", *ids]]


def test_native_seen_post_is_protected_by_the_existing_middleware(decision_client):
    client, _, runner = decision_client
    saved = client.post("/decisions/seen?day=all&kind=decided.notice", data={"item_id": EVENT},
                        follow_redirects=False)
    assert saved.status_code == 403 and runner.calls == []
    body = client.get("/decisions").text
    assert "Marking decisions seen requires JavaScript." in body
    assert "data-decision-seen disabled" in body


@pytest.mark.parametrize("field", ["run_id", "day", "rows", "case_id", "offset", "outcomes", "total"])
def test_incomplete_nightly_group_offers_a_read_error(decision_client, monkeypatch, field):
    client, reads, _ = decision_client
    night = reads.nightly_run(None, RUN)
    if field == "case_id":
        del night["rows"][0]["case_id"]
    else:
        del night[field]
    monkeypatch.setattr(ledger, "nightly_run", lambda *a, **kw: night)
    page = client.get(f"/decisions?run={RUN}")
    assert page.status_code == 200 and "The linked nightly review could not be opened" in page.text
    assert "The history changed" not in page.text
