"""Explicit answer citations, published atomically with the later report."""
from __future__ import annotations

import json
import re
from datetime import date, timezone
from pathlib import Path

from ruamel.yaml import YAML

from . import cases, execution_evidence, gitops, report_answers, report_titles, weekly_facts
from .scan import scan

INDEX = "overseer/answer-uses.json"
SOURCE_KEYS = ("source_date", "source_edition", "question_id", "answer_ref", "revision")


def valid_reference(ref: object) -> bool:
    if not isinstance(ref, dict):
        return False
    try:
        day = date.fromisoformat(ref["source_date"]).isoformat()
    except (KeyError, ValueError, TypeError):
        return False
    return (day == ref["source_date"] and type(ref.get("source_edition")) is int
            and 1 <= ref["source_edition"] <= 99
            and bool(weekly_facts.QUESTION_ID_RE.fullmatch(str(ref.get("question_id"))))
            and bool(re.fullmatch(r"(?:stmt|chc)-[0-9a-f]{8}", str(ref.get("answer_ref"))))
            and type(ref.get("revision")) is int and ref["revision"] > 0
            and (set(ref) == {*SOURCE_KEYS, "result"} and ref["result"] == "kept"
                 or set(ref) == {*SOURCE_KEYS, "sheet", "item"}
                 and bool(re.fullmatch(r"sheet(?:-[a-zA-Z0-9_-]+)?\.yaml", str(ref["sheet"])))
                 and type(ref["item"]) is int and ref["item"] >= 1))


def _after_publication(receipt: dict, day: str, published: str | None = None) -> bool:
    from .overseer.conversation import _utc
    when, instant = _utc(receipt.get("at")), _utc(published)
    return bool(when and (when >= instant if instant else when.astimezone(timezone.utc).date().isoformat() >= day))


def staged_answers(home: Path) -> list[dict]:
    """Offer attributable, effective receipts attached to dated publications."""
    from .inbox_page import _published_prompts, _weekly_manifest

    rows = []
    seen = set()
    for day, editions in sorted(report_titles.publication_paths(home).items(), reverse=True):
        for edition, path in sorted(editions.items(), reverse=True):
            if not report_titles.local_path(home, path):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            prompts = _published_prompts(text)
            if not prompts:
                continue
            heading = weekly_facts.parse_heading(text) or {}
            manifest = _weekly_manifest(home, heading.get("run"), day)
            snapshot = manifest.get("questions")
            snapshots = snapshot.get("questions") if isinstance(snapshot, dict) else None
            instant = manifest.get("published_at") or manifest.get("completed_at")
            questions = report_answers.project_questions(
                home, day, [dict(subject_id=k, prompt=v) for k, v in prompts.items()],
                bindings=False, published=[r for r in snapshots if isinstance(r, dict)] if isinstance(snapshots, list) else None,
                published_at=instant)
            for q in questions:
                receipt = q.get("receipt")
                if (not receipt or receipt["answer_ref"] in seen or q["state"] == "unknown"
                        or not _after_publication(receipt, day, instant)):
                    continue
                seen.add(receipt["answer_ref"])
                rows.append(dict(source_date=day, source_edition=edition, question_id=q["subject_id"],
                                 **{k: receipt[k] for k in ("answer_ref", "revision", "option_label",
                                                           "exact_text", "recorded_as")}))
    return rows


def history(home: Path) -> list[dict]:
    """Read one committed blob. A finalize interrupted before commit is invisible."""
    if not (home / ".git").exists():
        return []
    listed = gitops._git(home, "ls-tree", "HEAD", "--", INDEX)
    if listed.returncode:
        if not (home / INDEX).exists():
            return []
        raise ValueError("The committed answer-use history is unavailable.")
    if not listed.stdout:
        return []
    blob = listed.stdout.split()[2]
    result = gitops._git(home, "cat-file", "blob", blob)
    if result.returncode:
        raise ValueError("The committed answer-use history could not be read.")
    rows = json.loads(result.stdout)
    if not isinstance(rows, list):
        raise ValueError("Invalid answer-use history.")
    return rows


def for_answer(rows: list[dict], day: str | None, edition: int, subject: str) -> list[dict]:
    return [r for r in rows if r["source_date"] == day and r["source_edition"] == edition and r["question_id"] == subject]


def _receipt(home: Path, ref: dict, record: dict, destination: Path) -> dict | None:
    from .inbox_page import _published_prompts
    from .overseer.conversation import ConversationError

    suffix = "" if ref["source_edition"] == 1 else f"-{ref['source_edition']}"
    source = home / "overseer" / f"{ref['source_date']}-report{suffix}.md"
    if source == destination or ref["source_date"] > record["date"] or not report_titles.local_path(home, source):
        return None
    committed = gitops._git(home, "show", "HEAD:" + source.relative_to(home).as_posix())
    if committed.returncode or ref["question_id"] not in _published_prompts(committed.stdout):
        return None
    heading = weekly_facts.parse_heading(committed.stdout) or {}
    if heading and heading["date"] != ref["source_date"]:
        return None
    instant = None
    run_id = heading.get("run")
    if run_id:
        try:
            manifest = execution_evidence.read_manifest(home, run_id, at="HEAD")
        except execution_evidence.ExecutionEvidenceError:
            manifest = {}  # A dated publication can predate run manifests.
        if manifest and (manifest.get("actor") != "overseer" or manifest.get("date", ref["source_date"]) != ref["source_date"]):
            return None
        instant = manifest.get("published_at") or manifest.get("completed_at")
    # history() joins choices, statements and the original conflict binding.
    # Never certify an uncommitted edit to those inputs.
    paths = ["attention/choices.jsonl", "user-statements.jsonl", "overseer/open-questions.yaml",
             "overseer/withdrawn.yaml"]
    status = gitops._git(home, "--no-optional-locks", "status", "--porcelain", "--untracked-files=all", "--", *paths)
    if status.returncode or status.stdout or any(
        (home / path).exists() and (not report_titles.local_path(home, home / path)
                                    or not gitops.is_tracked(home, home / path)) for path in paths
    ):
        return None
    try:
        sources = report_answers._Sources(home)
        subject = ref["question_id"]
        index = sources.index.get(subject) or (sources.withdrawn.get(subject) or {}).get("row") or {}
        rows = sources.history(subject, index)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ConversationError):
        return None
    receipt = next((r for r in rows if r["answer_ref"] == ref["answer_ref"] and r["revision"] == ref["revision"]), None)
    if not receipt or not _after_publication(receipt, ref["source_date"], instant) or scan(json.dumps(receipt, ensure_ascii=False)):
        return None
    return receipt


def _result(home: Path, record: dict, finding: dict, ref: dict, anchor: str) -> dict | None:
    from .overseer import run

    if ref.get("result") == "kept":
        if finding.get("kind") != "examined" or finding.get("holds") is not True:
            return None
        committed = cases._committed_case_for_id(home, finding["case"])
        if not committed:
            return None
        _, body = cases._split_frontmatter(committed[1])
        observations = cases._parse_sections(body).get("Later observations", "")
        suffix = "overseer examined: " + finding["text"]
        if finding.get("ref") is not None:
            suffix += f" (ref: {finding['ref']})"
        if any(line.startswith(f"- {anchor} ") and line.split(" ", 3)[-1] == suffix
               for line in observations.splitlines()):
            return {"case_id": finding["case"], "action_text": "Kept the earlier decision"}
        return None
    for cid, recipe in (record.get("cases") or {}).items():
        if recipe.get("sheet_name") != ref["sheet"]:
            continue
        n = ref["item"]
        applied = any(row["n"] == n and row["state"] in ("applied", "already-applied")
                      for row in recipe.get("dispositions", []))
        if not applied:
            continue
        for item in recipe.get("items", []):
            if item["n"] != n:
                continue
            try:
                after = run._manifest_introduction(home, record["run_id"])
                fields = YAML(typ="safe").load(recipe["sheet"])["items"][n - 1]
                sha = run._verified_item_commit(home, record["run_id"], cid, recipe, item, fields, after)
            except (run.OverseerError, execution_evidence.ExecutionEvidenceError):
                return None
            if sha:
                return {"case_id": cid, "lesson_id": item["id"], "action_text": f"Applied {item['verb']}"}
    return None


def publication(home: Path, record: dict, destination: Path) -> tuple[list[dict], list[dict]]:
    """Under the existing finalize lock. The first successful use wins in commit order."""
    from .overseer.run import _observation_id

    path = home / INDEX
    status = gitops._git(home, "--no-optional-locks", "status", "--porcelain", "--untracked-files=all", "--", INDEX)
    if status.returncode or status.stdout or not report_titles.local_path(home, path):
        raise ValueError("The answer-use index has unpublished changes.")
    prior = history(home)
    rows = []
    keys = {r["delivery_key"] for r in prior}
    for n, finding in enumerate(record.get("findings", []), 1):
        ref = finding.get("acted_on")
        if not valid_reference(ref):
            continue
        anchor = _observation_id(record["run_id"], n)
        impact_id = report_answers.digest([record["run_id"], anchor, ref["question_id"],
                                           ref["answer_ref"], ref["revision"]])[:24]
        if any(row["id"] == impact_id for row in prior):
            continue
        result = _result(home, record, finding, ref, anchor)
        if not result:
            continue
        receipt = _receipt(home, ref, record, destination)
        if not receipt:
            continue
        key = report_answers.digest([ref["question_id"], ref["answer_ref"], ref["revision"]])[:24]
        edition = destination.stem.partition("-report-")[2]
        rows.append(dict(id=impact_id, delivery_key=key, first_use=key not in keys,
                         run_id=record["run_id"], report_date=record["date"], edition=int(edition or 1),
                         finding_anchor=anchor, finding_text=finding["text"], receipt=receipt,
                         **{k: ref[k] for k in SOURCE_KEYS}, **result))
        keys.add(key)
    return prior, rows
