"""The inbox's list is read in the UI server's own process
(docs/ui-data-flow.md, 2026-11-29): `ledger.attention` calls the CLI's
reader function directly when a child process would have seen exactly what
this process sees, and starts `self-learn` as before otherwise. An item's
packet (`ledger.attention_packet`) is always a child process.

Each test names the mutation it was checked against.
"""

from __future__ import annotations

import pytest

from self_learn import attention as sl_attention
from self_learn import attention_packet as sl_packet
from self_learn_ui import ledger
from support import make_env


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A ledger this process's own environment names, with no CLI override
    (the suite's conftest pins one for every other test)."""
    sb = make_env(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(sb.ledger))
    monkeypatch.delenv("SELF_LEARN_UI_CLI_BIN", raising=False)
    return sb.ledger


@pytest.fixture
def no_child(monkeypatch):
    calls: list[list[str]] = []

    def run_cli(args, **_kw):
        calls.append(list(args))
        return 0, '{"state": "ok", "items": [], "counts": {}}', ""

    monkeypatch.setattr(ledger, "_run_cli", run_cli)
    return calls


def test_the_inbox_is_read_in_process_and_matches_the_command(home, no_child):
    """The real reader on a real (empty) ledger: no child process, and the
    document is the reader's own, as JSON. Mutation: make
    `_reads_in_process` return False -> red (a child ran)."""
    read = ledger.attention(home)
    assert no_child == []
    assert read.error is None and isinstance(read.data, dict)
    want = sl_attention.read(home)
    assert read.data["items"] == want["items"] and read.data["counts"] == want["counts"]
    assert read.data["state"] == want["state"]


def test_the_document_is_what_the_command_s_json_would_parse_to(home, no_child, monkeypatch):
    """A tuple in the reader's document reaches the page as a list, and the
    page's copy shares nothing with the reader's. Mutation: return the
    reader's document as it is -> red."""
    doc = {"state": "ok", "counts": {}, "items": [{"id": "att-1", "refs": ("a", "b")}]}
    monkeypatch.setattr(sl_attention, "read", lambda h: doc)
    read = ledger.attention(home)
    assert read.data["items"][0]["refs"] == ["a", "b"]
    assert read.data["items"][0] is not doc["items"][0]


@pytest.mark.parametrize("why", ["override", "other-home", "env-passed"])
def test_a_child_process_still_runs_when_this_process_would_see_something_else(
    home, no_child, monkeypatch, tmp_path, why
):
    """Mutation: drop any one of the three conditions -> that case is red
    (the reader below must never be called)."""
    def never(*_a, **_k):
        raise AssertionError("read in process")

    monkeypatch.setattr(sl_attention, "read", never)
    env = None
    if why == "override":
        monkeypatch.setenv("SELF_LEARN_UI_CLI_BIN", "/nonexistent/self-learn")
    elif why == "other-home":
        monkeypatch.setenv("SELF_LEARN_HOME", str(tmp_path / "elsewhere"))
    else:
        env = {"PATH": "/usr/bin"}
    ledger.attention(home, env=env)
    assert no_child == [["attention", "--json"]]


def test_a_packet_is_always_built_by_a_child_process(home, no_child, monkeypatch):
    """An item's packet can sweep every transcript: it stays a separate,
    time-limited process even when the list is read here. Mutation: build
    the packet in process -> red."""
    def never(*_a, **_k):
        raise AssertionError("packet built in process")

    monkeypatch.setattr(sl_packet, "build", never)
    ledger.attention_packet(home, "att-1")
    assert no_child == [["attention", "packet", "att-1", "--json"]]


def test_the_inbox_list_route_reads_in_process_as_the_service_does(no_child, tmp_path, monkeypatch):
    """The route the page refreshes its list from, in the service's own
    configuration (no CLI override; every other UI test pins one). Mutation:
    make `_reads_in_process` return False -> red (a child ran)."""
    from test_humane_home import _client

    sb = make_env(tmp_path)
    monkeypatch.setenv("SELF_LEARN_HOME", str(sb.ledger))
    monkeypatch.delenv("SELF_LEARN_UI_CLI_BIN", raising=False)
    with _client(sb) as client:
        page = client.get("/inbox/list")
    assert page.status_code == 200 and 'id="inbox-list"' in page.text
    assert no_child == []


def test_windows_keeps_the_command(home, no_child, monkeypatch):
    """Mutation: drop the `os.name` condition -> red."""
    monkeypatch.setattr(ledger.os, "name", "nt")
    assert ledger._reads_in_process(home, None) is False  # noqa: SLF001


def test_a_reader_that_raises_is_a_failed_read_not_an_error_page(home, no_child, monkeypatch):
    """Mutation: remove the `except` around the in-process read -> red."""
    def boom(_h):
        raise OSError("disk went away")

    monkeypatch.setattr(sl_attention, "read", boom)
    read = ledger.attention(home)
    assert read.data is None and "OSError: disk went away" in read.error
