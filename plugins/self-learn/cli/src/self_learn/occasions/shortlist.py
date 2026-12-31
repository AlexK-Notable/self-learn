"""Optional lesson rankings. Only ids from this piece's own request can survive."""

from __future__ import annotations

import hashlib
import json
import shlex
import shutil
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import settings, usage
from ..primitives import fsops, procs
from .pieces import Piece
from .store import Store, cache_dir

if TYPE_CHECKING:
    from .reader import Lessons


@dataclass
class Lists:
    """The prompt and the saved answer use the very same decision."""
    opened: dict[str, list[str]] = field(default_factory=dict)
    held: set[str] = field(default_factory=set)
    full: dict[str, str] = field(default_factory=dict)
    default: str = "no program was set"

    def evidence(self, ids: list[str], items: list[dict]) -> dict[str, dict]:
        outside = Counter(item["piece_id"] for item in items
                          if (ids_open := self.opened.get(item["piece_id"])) and item["lesson"] not in ids_open)
        return {key: ({"kind": "short", "outside": outside[key]} if key in self.opened else
                      {"kind": "held"} if key in self.held else
                      {"kind": "full", "why": self.full.get(key, self.default)}) for key in ids}


def prune(home: Path) -> None:
    """Under job.lock. Also clear a request left by a hard stop."""
    cutoff = time.time() - 30 * 86400
    for folder in (cache_dir(home) / "shortlist").glob("run-*"):
        if folder.is_dir() and not folder.is_symlink():
            old = folder.stat().st_mtime < cutoff
            (folder / "request.json").unlink(missing_ok=True)
            if old:
                shutil.rmtree(folder)


def _exchange(home: Path, command: str, request: dict, report: dict) -> dict:
    """Keep program text (including the answer's note) out of the run journal."""
    argv = shlex.split(command)
    if not argv:
        raise ValueError
    root = cache_dir(home) / "shortlist"
    fsops.ensure_private_parent(root)
    folder = Path(tempfile.mkdtemp(dir=root, prefix="run-"))
    source, answer = folder / "request.json", folder / "answer.json"
    try:
        fsops.private_write(source, json.dumps(request, ensure_ascii=False))
        start = time.monotonic()
        try:
            result = procs.run_bounded([*argv, str(source), str(answer)], cwd=str(folder),
                                       timeout=request["deadline_secs"], binary=True, max_output_bytes=16 << 20)
            report["exit"] = result.returncode
            log = result.stderr
        except (procs.BoundedTimeout, procs.OutputLimitExceeded) as exc:
            report["stop"] = "time" if isinstance(exc, procs.BoundedTimeout) else "output"
            log = exc.stderr
        finally:
            report["seconds"] = round(time.monotonic() - start, 2)
    finally:
        source.unlink(missing_ok=True)
    fsops.private_write(folder / "stderr.log", log or b"")
    if report.get("exit") == 75:
        return {}
    if answer.is_file() and not answer.is_symlink():
        data = json.loads(answer.read_text(encoding="utf-8"))
        if (isinstance(data, dict) and type(data.get("v")) is int and data["v"] == 1
                and isinstance(data.get("pieces"), dict)):
            return data["pieces"]
    raise ValueError


def _ranking(row: Any, sent: set[str]) -> list[str] | None:
    """An incomplete ranking could rule out a lesson nobody scored."""
    if not isinstance(row, dict) or not isinstance(row.get("ranked"), list):
        return None
    ranked = []
    for pair in row["ranked"]:
        if not isinstance(pair, list) or len(pair) != 2 or not isinstance(pair[0], str):
            return None
        rid, score = pair
        if rid in sent:
            if type(score) not in (int, float) or not 0 <= score <= 1:
                return None
            ranked.append(rid)
    return ranked if len(ranked) == len(sent) and set(ranked) == sent else None


def prepare(home: Path, store: Store, lessons: Lessons, batches: list[list[Piece]], report: dict) -> Lists:
    command = settings.resolve_setting(home, settings.by_name("occasions.shortlist_command"))[0]
    if not isinstance(command, str) or not command.strip():
        return Lists()

    from . import questions

    current = questions.current(store, lessons)
    keep = settings.resolve_int(home, "occasions.shortlist_keep")
    seconds = settings.resolve_int(home, "occasions.shortlist_secs")
    share = settings.resolve_int(home, "occasions.shortlist_hold_back")
    lists = Lists()
    pieces = []
    always = {}
    for batch in batches:
        for piece in batch:
            possible = lessons.for_piece(piece)
            sent = sorted(possible.intersection(current))
            if not sent:
                lists.full[piece.id] = "no applicable lesson had a question"
            elif int(hashlib.sha256(piece.id.encode()).hexdigest(), 16) % 100 < share:
                lists.held.add(piece.id)
            else:
                always[piece.id] = sorted(possible.difference(current))
                pieces.append({"id": piece.id, "text": piece.text, "lessons": sent})
    eligible = len(lists.held) + len(pieces)
    if eligible:
        usage.limit("occasions.shortlist_hold_back", 0, 100 * len(lists.held) / eligible, value=share,
                    left=len(lists.held), left_as="dropped", home=home)
    if not pieces:
        report["skipped"] = "all eligible pieces were held back" if eligible else "no applicable lesson had a question"
        return lists

    request = {"v": 1, "deadline_secs": seconds, "lessons": current, "pieces": pieces}
    try:
        rows = _exchange(home, command, request, report)
    except (OSError, ValueError, RecursionError, OverflowError):
        rows = {}
        report["error"] = "the answer file was missing or invalid" if "exit" in report or "stop" in report else (
            "the program could not be run")
    code = report.get("exit")
    if code == 75:
        lists.default = "the program declined to run"
    elif report.get("stop") == "time":
        lists.default = "the program ran out of time"
    elif report.get("stop"):
        lists.default = "the program printed too much output"
    elif code:
        lists.default = "the program failed"
    else:
        lists.default = report.get("error", "the program returned no ranking for the piece")
    for piece in pieces:
        key = piece["id"]
        if key not in rows:
            continue
        ranked = _ranking(rows[key], set(piece["lessons"]))
        if ranked is None:
            lists.full[key] = "the ranking was incomplete or invalid"
            report["invalid"] = report.get("invalid", 0) + 1
            continue
        lists.opened[key] = ranked[:keep] + always[key]
        usage.limit("occasions.shortlist_keep", 0, min(len(ranked), keep), value=keep, item=key,
                    left=max(0, len(ranked) - keep), left_as="dropped", home=home)
    timed_out = report.get("stop") == "time"
    usage.limit("occasions.shortlist_secs", 0, report.get("seconds", 0), value=seconds, reached=timed_out,
                left=len(pieces) - len(lists.opened) if timed_out else 0, left_as="dropped", home=home)
    # A night without a single ranking supplies no comparison group.
    if not lists.opened and lists.held:
        lists.full.update(dict.fromkeys(lists.held, "there were no usable rankings to compare"))
        lists.held.clear()
    return lists


def program(report: dict) -> str:
    if "skipped" in report:
        return f"The ranking program did not run because {report['skipped']}."
    if "seconds" not in report:
        return "The ranking step failed before the program could run."
    seconds = report["seconds"]
    code = report.get("exit")
    if code == 75:
        end = "declined to run"
    elif report.get("stop") == "time":
        end = "reached its time limit and was stopped"
    elif report.get("stop"):
        end = "was stopped after printing too much output"
    elif code:
        end = f"failed with exit code {code}"
    elif report.get("error"):
        end = "failed because " + report["error"]
    elif report.get("invalid"):
        end = "returned incomplete or invalid rankings"
    else:
        end = "finished"
    return f"The ranking program {end} after {seconds:g} second{'s' if seconds != 1 else ''}."


def _pieces(count: int) -> str:
    return f"{count} piece" + ("s" if count != 1 else "")


def _full(count: int, reasons: dict, *, month: bool = False) -> str:
    why = ", ".join(f"{n} because {reason}" for reason, n in sorted(reasons.items()))
    when = "Over those 30 days the reader" if month else "The reader"
    return f"{when} used the full list for {_pieces(count)} outside the comparison" + (f" ({why})." if why else ".")


def tonight(read: dict) -> list[str]:
    counts = read["lists"]
    return [f"The reader used a short list for {_pieces(counts.get('short', 0))} and the full list for "
            f"{_pieces(counts.get('held', 0))} held back for comparison.",
            _full(counts.get("full", 0), read["reasons"])]


def describe(comparison: dict) -> list[str]:
    lines = []
    for kind, label in (("short", "with short lists"), ("held", "held back for comparison with all lessons open")):
        row = comparison[kind]
        n, checks = row["pieces"], row["checked"]
        line = f"In the last 30 days self-learn read {_pieces(n)} {label}."
        if n:
            line += f" It recorded {100 * row['recorded'] / n:.1f} moments per 100 pieces."
            if checks:
                line += (f" A second look at {checks} finding{'s' if checks != 1 else ''} confirmed "
                         f"{100 * row['confirmed'] / checks:.1f}% and called {100 * row['mistaken'] / checks:.1f}% mistaken.")
            else:
                line += " No findings have had a second look."
            if kind == "short":
                line += f" The reader made {row['outside']} report{'s' if row['outside'] != 1 else ''} about lessons outside the lists."
        lines.append(line)
    lines.append(_full(comparison["full"], comparison["reasons"], month=True))
    return lines
