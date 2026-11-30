"""`report --no-flush` (S-206): the read-only form of `report`.

`report` files waiting telemetry events into the ledger before it counts
them: a commit and a push. The web UI's pages read `report --json` on every
first view, so a page view wrote to the ledger, took about 2 s longer
whenever events waited, and made every open page read again. `--no-flush`
counts what is already filed and says, in `telemetry_filing`, how many
events wait and when events were last filed.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timezone

from self_learn import cli, telemetry

from support import make_env


def _head(ledger) -> str:
    return subprocess.run(
        ["git", "-C", str(ledger), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _spool_text() -> dict[str, str]:
    return {p.name: p.read_text() for p in sorted(telemetry.spool_dir().glob("*.jsonl"))}


def _report(capsys, *flags: str) -> dict:
    capsys.readouterr()
    assert cli.main(["report", "--json", *flags]) == 0
    return json.loads(capsys.readouterr().out)


def test_no_flush_leaves_the_spool_and_the_ledger_alone_and_says_what_waits(
    tmp_path, monkeypatch, capsys
):
    """Mutations: make `--no-flush` flush anyway -> the spool, HEAD and
    `waiting` assertions go red; drop `telemetry_filing` -> KeyError."""
    env = make_env(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.ledger))
    telemetry.spool_event("offer-made")
    telemetry.spool_event("offer-made")
    spooled, head = _spool_text(), _head(env.ledger)
    assert sum(text.count("\n") for text in spooled.values()) == 2  # control: two wait

    filing = _report(capsys, "--no-flush")["telemetry_filing"]
    assert filing == {"waiting": 2, "filed_at": None, "flush_state": "not-attempted"}
    assert _spool_text() == spooled
    assert _head(env.ledger) == head
    assert not list(telemetry.telemetry_dir(env.ledger).glob("*.jsonl"))


def test_the_plain_report_still_files_what_waits(tmp_path, monkeypatch, capsys):
    """The default is unchanged: `report` is still a flushing verb, and
    then `telemetry_filing` says nothing waits and when it filed.
    Mutation: default `flush` to False -> red."""
    env = make_env(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.ledger))
    telemetry.spool_event("offer-made")
    head = _head(env.ledger)
    before = datetime.now(timezone.utc).replace(microsecond=0)

    filing = _report(capsys)["telemetry_filing"]
    assert filing["waiting"] == 0 and filing["flush_state"] == "ok"
    assert _head(env.ledger) != head
    filed = datetime.strptime(filing["filed_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    assert (filed - before).total_seconds() >= -2

    # ... and the read-only form afterwards reports the same filing time.
    again = _report(capsys, "--no-flush")["telemetry_filing"]
    assert again == {"waiting": 0, "filed_at": filing["filed_at"], "flush_state": "not-attempted"}


def test_filing_state_is_the_newest_filed_file_and_the_lines_that_wait(tmp_path, monkeypatch):
    """`filed_at` is the newest modification time among the filed files,
    `waiting` the non-blank spool lines over every spool file; a spool file
    that cannot be read counts nothing. Mutations: take the oldest file ->
    red; count blank lines -> red; count one spool file only -> red."""
    env = make_env(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.ledger))
    assert telemetry.filing_state(env.ledger) == {"waiting": 0, "filed_at": None}

    filed = telemetry.telemetry_dir(env.ledger)
    filed.mkdir(parents=True, exist_ok=True)
    old, new = filed / "2026-10.a.jsonl", filed / "2026-11.a.jsonl"
    old.write_text("{}\n")
    new.write_text("{}\n")
    os.utime(old, (1_700_000_000, 1_700_000_000))
    os.utime(new, (1_800_000_000, 1_800_000_000))
    (filed / "notes.txt").write_text("not a telemetry file\n")
    os.utime(filed / "notes.txt", (1_900_000_000, 1_900_000_000))

    spool = telemetry.spool_dir()
    spool.mkdir(parents=True, exist_ok=True)
    (spool / "2026-11.a.jsonl").write_text('{"a":1}\n\n{"a":2}\n')
    (spool / "2026-11.b.jsonl").write_text('{"a":3}\n   \n')
    (spool / "2026-11.c.jsonl").mkdir()  # cannot be read as a file

    assert telemetry.filing_state(env.ledger) == {"waiting": 3, "filed_at": "2027-01-15T08:00:00Z"}
