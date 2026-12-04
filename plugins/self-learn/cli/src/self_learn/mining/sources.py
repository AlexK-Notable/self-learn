"""Sender sources the sweep could not read, run after run (review B MAJOR 1,
2026-12-04).

The sender sweep (:mod:`self_learn.provenance`) exists so that a message an
agent typed into a session is never recorded as the person's own words. A
source it cannot read (a brief file it cannot open or decode, a folder it
cannot list, a Hermes database whose layout changed) leaves that question
open for any typed turn, so the miner puts those sessions off. A lasting
cause would put them off for ever, so this module counts, in the miner's
cache (never the ledger), how many runs in a row each source has been
unreadable:

- while a source is new (fewer than :data:`SKIP_AFTER` runs), sessions that
  depend on it wait, as before;
- once it has been unreadable on :data:`SKIP_AFTER` runs in a row, the mine
  goes on without it and every run says so in one plain line (the run's
  result, the miner log, the journal and ``self-learn doctor miner``);
- a source that reads again is dropped, and its count starts from zero if
  it fails again.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping

from ..primitives import chrono, fsops

STATE_NAME = "sender-sources.json"
#: The run on which a source unreadable on every run so far is skipped.
SKIP_AFTER = 3


def _display(source: str) -> str:
    """The source's name as a person reads it: the home folder as ``~``."""
    home = os.path.expanduser("~")
    if home and home != "~" and (source == home or source.startswith(home + os.sep)):
        return "~" + source[len(home):]
    return source


def _load(path: Path) -> dict[str, dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        # A counter, never evidence: a damaged file starts the counts again,
        # which only holds sessions a little longer.
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items()
            if isinstance(k, str) and isinstance(v, dict) and isinstance(v.get("runs"), int)}


@dataclass
class Settled:
    """One run's verdict over its unreadable sources."""

    #: Sources new enough that sessions wait for them: ``(name, reason, runs)``.
    held: list[tuple[str, str, int]] = field(default_factory=list)
    #: Sources the run goes on without: ``(name, reason, runs)``.
    skipped: list[tuple[str, str, int]] = field(default_factory=list)

    def notices(self) -> list[str]:
        """One plain line per skipped source."""
        return [
            f"sender source {_display(name)} is being skipped: it has been unreadable for {runs} runs "
            f"in a row ({reason}). Mining goes on without it until it can be read again, so a message "
            "an agent sent through it could be read as yours"
            for name, reason, runs in self.skipped
        ]

    def held_text(self) -> str:
        """Why sessions wait this run, naming each new source."""
        return "; ".join(
            f"{_display(name)} ({reason}; run {runs} of {SKIP_AFTER})" for name, reason, runs in self.held
        )


def settle(miner_dir: Path, unread: Mapping[str, str], *, now: str | None = None) -> Settled:
    """Count this run's unreadable sources and save the counts. A source not
    in ``unread`` read this time: its count is dropped."""
    path = Path(miner_dir) / STATE_NAME
    old = _load(path)
    new: dict[str, dict] = {}
    out = Settled()
    stamp = now or chrono.now_iso()
    for name, reason in sorted(unread.items()):
        prior = old.get(name)
        runs = (prior["runs"] + 1) if prior else 1
        new[name] = {"runs": runs, "reason": reason, "since": (prior or {}).get("since") or stamp}
        (out.skipped if runs >= SKIP_AFTER else out.held).append((name, reason, runs))
    if new != old:
        try:
            fsops.private_write(path, json.dumps(new, indent=1, sort_keys=True) + "\n")
        except OSError:
            pass  # the counts are retried next run; holding is the safe side
    return out


def current(miner_dir: Path) -> Settled:
    """The last counted verdict, unchanged: what a run that did not sweep
    (nothing new to read) still says about the sources it would skip."""
    out = Settled()
    for name, e in sorted(_load(Path(miner_dir) / STATE_NAME).items()):
        row = (name, str(e.get("reason") or "no reason recorded"), e["runs"])
        (out.skipped if e["runs"] >= SKIP_AFTER else out.held).append(row)
    return out


def tolerated(miner_dir: Path) -> set[str]:
    """The sources a run already goes on without (read only: a manual
    backfill applies the night's verdict, never counts a run)."""
    return {name for name, e in _load(Path(miner_dir) / STATE_NAME).items() if e["runs"] >= SKIP_AFTER}


def preflight(miner_dir: Path) -> list:
    """``self-learn doctor miner`` rows: one WARN per unreadable source."""
    from .waiting import Row

    rows = []
    for name, e in sorted(_load(Path(miner_dir) / STATE_NAME).items()):
        runs, reason = e["runs"], str(e.get("reason") or "no reason recorded")
        if runs >= SKIP_AFTER:
            rows.append(Row("WARN", "sender-source-skipped",
                            f"{_display(name)} has been unreadable for {runs} runs in a row ({reason}); "
                            "mining goes on without it until it can be read again"))
        else:
            rows.append(Row("WARN", "sender-source-unreadable",
                            f"{_display(name)} could not be read ({reason}); sessions that need it wait "
                            f"(run {runs} of {SKIP_AFTER}, after which mining goes on without it)"))
    return rows


def names(items: Iterable[tuple[str, str, int]]) -> list[str]:
    return [name for name, _reason, _runs in items]
