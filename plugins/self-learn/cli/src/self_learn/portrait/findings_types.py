"""What the findings' modules hand each other: a conversation about a finding,
as the store needs to know of it, and one look at everything a finding can rest
on. Only the types are here, so ``findings`` and ``discuss`` can both name them
without importing each other.

What the read ``user-findings`` answers is in
``docs/specs/self-learn/fixtures/user-findings.json``, both views of it in one
file, and the tests of the CLI and of the UI read that same file."""

from __future__ import annotations

from typing import NamedTuple


class Thread(NamedTuple):
    """The one conversation about a finding."""
    disc: str
    finding: str
    version: int            #: the finding's version the conversation is held to
    last_said: str | None   #: when the owner last wrote there
    draft_open: bool
    #: What applying a draft there settled, None while nothing is applied:
    #: ``{"at", "draft", "touched": [um-…], "answered": [question key], "summary"}``.
    settled: dict | None


class Stock(NamedTuple):
    """One consistent look at everything a finding can rest on."""
    entries: dict[str, dict]
    moments: dict[str, dict]
    decisions: dict[str, dict]
    predictions: dict[str, dict]
    questions: list[dict]
    held: frozenset[str]    #: the conclusions an open draft would change
    digest: str
