"""Optional lesson rankings. Only ids from this piece's own request can survive."""

from __future__ import annotations

import hashlib
import json
import shlex
import shutil
import signal
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import settings, usage
from ..mining import tools
from ..primitives import fsops, procs
from .pieces import Piece
from .store import Store, cache_dir

if TYPE_CHECKING:
    from .reader import Lessons


_MAX_ANSWER = 64 << 20


def command(home: Path) -> str:
    value = settings.resolve_setting(home, settings.by_name("occasions.shortlist_command"))[0]
    return value.strip() if isinstance(value, str) else ""


def setup(command: str, keep: int, hold_back: int) -> dict:
    return {"keep": keep, "hold_back": hold_back, "command_hash": hashlib.sha256(command.encode()).hexdigest()[:12] if command else None}


@dataclass
class Lists:
    """The prompt and the saved answer use the very same decision."""
    opened: dict[str, list[str]] = field(default_factory=dict)
    held: dict[str, list[str]] = field(default_factory=dict)
    setup: dict | None = None
    full: dict[str, str] = field(default_factory=dict)
    default: str = "no program was set"

    def evidence(self, ids: list[str], items: list[dict]) -> dict[str, dict]:
        outside = Counter()
        for item in items:
            key = item["piece_id"]
            kept = self.opened.get(key) or self.held.get(key)
            if kept and item["lesson"] not in kept:
                outside[key] += 1
        return {key: ({"kind": "short", "outside": outside[key]} if key in self.opened else
                      {"kind": "held", "would_open": self.held[key], "outside": outside[key]} if key in self.held else
                      {"kind": "full", "why": self.full.get(key, self.default)}) for key in ids}


def prune(home: Path) -> int:
    """Under job.lock. Also clear a request left by a hard stop."""
    cutoff = time.time() - 30 * 86400
    failed = 0
    for folder in (cache_dir(home) / "shortlist").glob("run-*"):
        try:
            if folder.is_dir() and not folder.is_symlink():
                old = folder.stat().st_mtime < cutoff
                (folder / "request.json").unlink(missing_ok=True)
                if old:
                    shutil.rmtree(folder)
        except OSError:
            failed += 1
    return failed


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
        with answer.open("rb") as stream:
            raw = stream.read(_MAX_ANSWER + 1)
        if len(raw) > _MAX_ANSWER:
            raise ValueError
        data = json.loads(raw.decode("utf-8"))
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


def _ranking_text(piece: Piece) -> str:
    role = {
        "typed": "Main agent. Replies go to the human user.",
        "worker": "Delegated worker. Replies go to the assigning agent.",
        "subagent": "Subagent. Replies go to its parent agent.",
    }.get(piece.kind)
    if not role:
        return piece.text
    project = tools.clip(Path(piece.cwd or "").name, 80)
    prefix = f"Project {project}. " if project else ""
    return f"{prefix}{role}\n\n{piece.text}"


def prepare(home: Path, store: Store, lessons: Lessons, batches: list[list[Piece]], report: dict,
            command: str, keep: int) -> Lists:
    if not command:
        return Lists()

    from . import questions

    current = questions.current(store, lessons)
    eligible = len(lessons.records) - len(questions.set_aside(store, lessons))
    if 10 * len(current) < 9 * eligible:
        missing = eligible - len(current)
        reason = ("1 lesson question still needs to be written" if missing == 1 else
                  f"{missing} lesson questions still need to be written")
        report["skipped"] = reason
        return Lists(default=reason)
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
            else:
                always[piece.id] = sorted(possible.difference(current))
                pieces.append({"id": piece.id, "text": _ranking_text(piece), "lessons": sent})
    if not pieces:
        report["skipped"] = "no applicable lesson had a question"
        return lists

    request = {"v": 1, "deadline_secs": seconds, "lessons": current, "pieces": pieces}
    try:
        rows = _exchange(home, command, request, report)
    except (OSError, ValueError, RecursionError, OverflowError):
        rows = {}
        report["error"] = "the answer file was missing or invalid" if "exit" in report or "stop" in report else (
            "the program could not be started")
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
    kept = cut = 0
    for piece in pieces:
        key = piece["id"]
        if key not in rows:
            continue
        ranked = _ranking(rows[key], set(piece["lessons"]))
        if ranked is None:
            lists.full[key] = "the ranking was incomplete or invalid"
            report["invalid"] = report.get("invalid", 0) + 1
            continue
        # Both groups must get past the same deadline and ranking checks.
        selected = ranked[:keep]
        group = lists.held if int(hashlib.sha256(key.encode()).hexdigest(), 16) % 100 < share else lists.opened
        group[key] = selected + always[key]
        kept += len(selected)
        cut += len(ranked) - len(selected)
    valid = len(lists.held) + len(lists.opened)
    if valid:
        usage.limit("occasions.shortlist_keep", 0, kept, value=keep * valid, left=cut, left_as="dropped", home=home)
        usage.limit("occasions.shortlist_hold_back", 0, 100 * len(lists.held) / valid, value=share,
                    left=len(lists.held), left_as="dropped", home=home)
    timed_out = report.get("stop") == "time"
    usage.limit("occasions.shortlist_secs", 0, report.get("seconds", 0), value=seconds, reached=timed_out,
                left=len(pieces) - valid if timed_out else 0, left_as="dropped", home=home)
    return lists


def program(report: dict) -> str:
    if "skipped" in report:
        return f"The ranking program did not run because {report['skipped']}."
    if "exit" not in report and "stop" not in report:
        return "The ranking program could not be started."
    seconds = report["seconds"]
    code = report.get("exit")
    if code == 75:
        end = "declined to run"
    elif report.get("stop") == "time":
        end = "reached its time limit and was stopped"
    elif report.get("stop"):
        end = "was stopped after printing too much output"
    elif code and code < 0:
        try:
            name = signal.Signals(-code).name
        except ValueError:
            name = str(-code)
        end = f"was ended by signal {name}"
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


def visible(configured: bool, comparison: dict | None) -> bool:
    return configured or bool(comparison and any(comparison[kind]["pieces"] for kind in ("short", "held", "trial")))


def describe(comparison: dict) -> list[str]:
    lines = []
    if comparison.get("setups", 0) > 1:
        lines.append("The last 30 days combine different ranking setups because the command, the number of lessons kept "
                     "or the share held back changed.")
    for kind, label in (("short", "with short lists"), ("held", "held back for comparison with all lessons open")):
        row = comparison[kind]
        n, checks = row["pieces"], row["checked"]
        line = f"In the last 30 days self-learn read {_pieces(n)} {label}."
        if n:
            line += f" It recorded {100 * row['recorded'] / n:.1f} moments per 100 pieces."
            if checks:
                line += (f" A second look at {checks} finding{'s' if checks != 1 else ''} confirmed "
                         f"{100 * row['confirmed'] / checks:.1f}% and called {100 * row['mistaken'] / checks:.1f}% mistaken")
                if row["confirmed"] + row["mistaken"] < checks:
                    line += ", and the others were judged differently or could not be settled"
                line += "."
            else:
                line += " No findings have had a second look."
            if kind == "short":
                line += f" The reader made {row['outside']} report{'s' if row['outside'] != 1 else ''} about lessons outside the lists."
            else:
                reports = "1 report about a lesson" if row["outside"] == 1 else f"{row['outside']} reports about lessons"
                line += f" The reader made {reports} the short list would have ruled out."
        lines.append(line)
    trial = comparison["trial"]
    if n := trial["pieces"]:
        reports = "1 report about a lesson" if trial["outside"] == 1 else f"{trial['outside']} reports about lessons"
        lines.append(f"On nights set to hide no lessons self-learn ranked and read {_pieces(n)} with all lessons open. "
                     "They are left out of the comparison, because no piece read on those nights had a short list. "
                     f"It recorded {100 * trial['recorded'] / n:.1f} moments per 100 pieces, and the reader made "
                     f"{reports} the short list would have ruled out.")
    lines.append(_full(comparison["full"], comparison["reasons"], month=True))
    return lines
