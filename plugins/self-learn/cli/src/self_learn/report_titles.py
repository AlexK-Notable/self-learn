"""Headline and gist for a published report, stored with its run facts."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from . import gitops, intents, ledger_ops, weekly_facts
from .lesson_titles import Rejection, model_title
from .primitives import chrono, fsops
from .scan import scan

TASK = 'Return only a JSON object with "headline" and "gist".'
DOCTRINE = """Name what this review found. Write a three-to-ten-word headline
and a short, complete sentence for the gist. Use concrete subjects, preserve
important literals in backticks, and finish the gist with punctuation.

Check the runner's note and "Refused / could not do" against each claimed
change, matching case, sheet and lesson. The review was written before
application. The runner's outcomes override earlier claims in both headline
and gist. Never say a dropped, refused or proposed change happened. If text
is missing or the outcome is unclear, describe a finding you can verify.

Examples (review gist followed by the JSON answer):
Stop copying forms! The audit found duplicate slips. -> {"headline":"Duplicate slips in intake forms","gist":"The audit found duplicate slips in intake."}
A trial of `folio check` found two missing leaves. -> {"headline":"Missing leaves flagged by `folio check`","gist":"The trial found two missing leaves."}
The seed count agreed with the spring ledger. -> {"headline":"Spring seed counts agree","gist":"The count matched the spring ledger."}
A torn seal delayed the morning delivery. -> {"headline":"Torn seal delayed delivery","gist":"The morning delivery waited for a replacement seal."}
"""


def check_answer(raw: str) -> tuple[str, str] | Rejection:
    try:
        data = json.loads(raw)
    except ValueError:
        return Rejection("report-json", "Supply a valid JSON object.")
    if not isinstance(data, dict) or set(data) != {"headline", "gist"}:
        return Rejection("report-fields", "Include exactly the headline and gist fields.")
    title, gist = data["headline"], data["gist"]
    title = model_title(title)
    if isinstance(title, Rejection):
        return title
    if not isinstance(gist, str) or not gist.strip():
        return Rejection("gist-empty", "Supply a nonempty gist sentence.")
    if len(gist) > 480:
        return Rejection("gist-length", f"The gist contains {len(gist)} characters. Use at most 480.")
    if not gist.isprintable():
        return Rejection("gist-line", "Write the gist on one printable line.")
    if gist[-1] not in ".!?":
        return Rejection("gist-punctuation", "Put a sentence-ending punctuation mark at the end of the gist.")
    if re.search(r"[.!?]\s+[A-Z]", gist):
        return Rejection("gist-sentences", "Write just one sentence for the gist.")
    if scan(gist):
        return Rejection("gist-secret", "The gist matched the secret scan. Omit sensitive material.")
    return title.strip(), gist.strip()


def parse_answer(raw: str) -> tuple[str, str] | None:
    answer = check_answer(raw)
    return None if isinstance(answer, Rejection) else answer


def local_path(home: Path, path: Path) -> bool:
    return path.resolve() == home.resolve() / path.relative_to(home)


def facts_path(home: Path, day: str, run: str | None) -> Path:
    # Older publications predate run manifests. Keep their dated metadata
    # beside the report without changing its original published markdown.
    if run and re.fullmatch(r"[0-9a-f]{6,16}", run):
        path = home / "cases" / "runs" / f"{run}.json"
        if path.exists():
            return path
        return home / "overseer" / f"{day}-{run}-facts.json"
    return home / "overseer" / f"{day}-facts.json"


def publication_facts(facts: dict, text: str) -> dict:
    """Queue this version in its publication commit. Re-publishing identical bytes keeps its title."""
    # Match the lesson source digest length accepted by the ledger secret scan.
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:40]
    if facts.get("report_title_source") == digest:
        return facts
    return {**facts, "headline": None, "gist": None, "report_title_source": digest, "published_at": chrono.now_iso()}


def read_facts(path: Path, day: str, run: str | None) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if (not isinstance(data, dict) or data.get("date", day) != day
            or data.get("actor", "overseer") != "overseer" or data.get("run_id", run) != run):
        raise ValueError("Invalid report facts")
    return data


def labels(home: Path, day: str | None, run: str | None) -> dict:
    data = {}
    if day and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        try:
            data = read_facts(facts_path(home, day, run), day, run)
        except (OSError, ValueError):
            pass
    return {key: data.get(key) for key in ("headline", "gist")}


@dataclass(frozen=True)
class ReportCandidate:
    home: Path
    day: str
    path: Path
    run: str | None
    key: str
    id: str

    @cached_property
    def text(self) -> str:
        if not local_path(self.home, self.path):
            raise ValueError("The report path changed.")
        text = self.path.read_text(encoding="utf-8")
        heading = weekly_facts.parse_heading(text) or {}
        linked_run = heading.get("run") if heading.get("date") == self.day else None
        if self.run != linked_run or (self.path.name == "latest-report.md" and heading.get("date") != self.day):
            raise ValueError("The publication changed.")
        return text

    def save(self, home: Path, raw: str) -> dict:
        answer = parse_answer(raw)
        if not answer:
            raise ledger_ops.LedgerOpsError("Invalid report headline or gist.")
        with intents.ledger_write(home) as recovered:
            intents.announce_recovered(recovered)
            source = self.path
            path = facts_path(home, self.day, self.run)
            if (not local_path(home, path) or not local_path(home, source)
                    or source.read_text(encoding="utf-8") != self.text):
                raise ledger_ops.LedgerOpsError("The publication changed during title generation.")
            data = read_facts(path, self.day, self.run)
            if data.get("headline") and data.get("gist"):
                raise ledger_ops.LedgerOpsError("The publication already has a headline and gist.")
            data.update(headline=answer[0], gist=answer[1])
            subject = f"self-learn: title weekly report {self.day}"
            intent = intents.begin(home, "title", [path], subject)
            try:
                fsops.atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
                intents.complete(intent)
                gitops.stage_and_commit(home, [path], subject)
            except (OSError, gitops.GitOpsError) as exc:
                raise gitops.HalfWrittenError("Interrupted report title write.", repair="self-learn reconcile") from exc
            intents.finish(intent)
            return {"id": self.id, "title": answer[0], "gist": answer[1]}


def publication_paths(home: Path) -> dict[str, dict[int, Path]]:
    """Index filenames once. Report bodies and run facts stay on disk."""
    dates: dict[str, dict[int, Path]] = {}
    for path in (home / "overseer").glob("*-report*.md"):
        match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})-report(?:-([2-9]|[1-9][0-9]))?\.md", path.name)
        if match:
            dates.setdefault(match[1], {})[int(match[2] or 1)] = path
    return dates


def inventory(home: Path, *, automatic: bool = False) -> tuple[list[ReportCandidate], list[str]]:
    candidates, damaged = [], []
    directory = home / "overseer"
    dates = publication_paths(home)
    sources = [(day, n, path) for day, editions in dates.items() for n, path in editions.items()]
    published = set()
    latest = directory / "latest-report.md"
    if latest.is_file() and local_path(home, latest):
        try:
            with latest.open("rb") as stream:
                heading = weekly_facts.parse_heading(stream.readline(1024).decode()) or {}
            day = heading.get("date")
            if day:
                sources.append((day, 100, latest))
        except (ValueError, OSError):
            damaged.append("report-latest")
    for day, edition, source in sorted(sources):
        ref = f"report-{day}"
        if source == latest and day in dates:
            ref += "-latest"
        elif 1 < edition < 100:
            ref += f"-{edition}"
        try:
            if not local_path(home, source):
                raise ValueError
            with source.open("rb") as stream:
                heading = weekly_facts.parse_heading(stream.readline(1024).decode()) or {}
            run = heading.get("run") if heading.get("date") == day else None
            if source == latest and (day, run) in published:
                continue
            published.add((day, run))
            if 1 < edition < 100 and not run:
                raise ValueError  # A numbered edition needs its own run to bind its facts.
            path = facts_path(home, day, run)
            if not local_path(home, path):
                raise ValueError
            data = read_facts(path, day, run)
            if automatic and not data.get("report_title_source"):
                continue
            if not (data.get("headline") and data.get("gist")):
                stat = source.stat()
                key = f"{stat.st_mtime_ns}:{stat.st_size}:{stat.st_ino}"
                candidates.append(ReportCandidate(home, day, source, run, key, ref))
        except (ValueError, OSError):
            damaged.append(ref)
    return candidates, damaged
