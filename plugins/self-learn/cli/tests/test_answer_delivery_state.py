"""The Today notice's local state (review B m1, 2026-12-04).

A missing notice file (a fresh host, a cleared cache) used to announce
every first use ever committed; a damaged one broke the Sunday report
section on Today and every claim. Now a file that cannot tell what was
delivered announces nothing old, a damaged file is set aside, and the next
publication starts the file fresh with everything before it counted as
delivered.
"""
import json

import pytest

from self_learn import answer_delivery, attention, report_impacts


def _row(key: str, first: bool = True) -> dict:
    return {"delivery_key": key, "first_use": first, "id": key[::-1]}


KEYS = ["a" * 24, "b" * 24, "c" * 24]
CLIENT = "d" * 32


@pytest.fixture()
def rows(monkeypatch):
    """The committed answer-use history, as ``report_impacts.history`` reads it."""
    found = [_row(KEYS[0]), _row(KEYS[1])]
    monkeypatch.setattr(report_impacts, "history", lambda home: list(found))
    return found


@pytest.fixture()
def home(tmp_path, monkeypatch, rows):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    h = tmp_path / "ledger"
    h.mkdir()
    return h


def _path(home):
    return attention.seen_path(home).with_name("answer-delivery.json")


def test_a_missing_file_announces_nothing_old_and_the_next_publication_starts_it(home, rows):
    assert answer_delivery.pending(home) == []  # cannot tell: nothing old is announced
    assert not _path(home).exists()  # the read wrote nothing
    answer_delivery.ensure_baseline(home, [r["delivery_key"] for r in rows])
    rows.append(_row(KEYS[2]))  # the publication's own new use
    assert answer_delivery.pending(home) == [KEYS[2]]
    assert answer_delivery.deliver(home, "claim", KEYS[0], CLIENT)["state"] == "seen"  # old: never shown
    assert answer_delivery.deliver(home, "claim", KEYS[2], CLIENT)["state"] == "claimed"


def test_a_file_that_exists_keeps_its_answer_after_a_publication(home):
    path = _path(home)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({KEYS[0]: {"seen": True}}))
    assert answer_delivery.pending(home) == [KEYS[1]]  # control: an existing file still counts
    answer_delivery.ensure_baseline(home, KEYS[:2])  # a later publication changes nothing
    assert answer_delivery.pending(home) == [KEYS[1]]


@pytest.mark.parametrize("damage", ["{not json", "[1, 2]", "\"text\""])
def test_a_damaged_file_breaks_nothing_and_is_set_aside(home, rows, damage):
    path = _path(home)
    path.parent.mkdir(parents=True)
    path.write_text(damage)
    assert answer_delivery.pending(home) == []  # the Today section still renders
    assert answer_delivery.deliver(home, "claim", KEYS[1], CLIENT)["state"] == "seen"
    aside = list(path.parent.glob("answer-delivery.json.damaged-*"))
    assert len(aside) == 1 and aside[0].read_text() == damage
    assert json.loads(path.read_text())["baseline"] == KEYS[:2]
    rows.append(_row(KEYS[2]))
    assert answer_delivery.pending(home) == [KEYS[2]]


def test_an_unreadable_history_shows_no_notice(home, monkeypatch):
    def broken(home):
        raise ValueError("The committed answer-use history could not be read.")

    monkeypatch.setattr(report_impacts, "history", broken)
    assert answer_delivery.pending(home) == []
