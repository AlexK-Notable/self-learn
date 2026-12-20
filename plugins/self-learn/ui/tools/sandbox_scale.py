"""Invented owner-sized ledger and journals for the disposable UI sandbox."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

import yaml

from self_learn import (
    ask, attention, attention_answers, cases, hosts, lesson_title_job, premise_sweep, serve, statements, workspace,
)
from self_learn.compilers import compile_managed_file
from self_learn.ledger_ops import (
    create_record, defer_record, ensure_project_meta, resolve_record, update_lesson_title,
)
from self_learn.invocation.fake import FakeBackend, Text
from self_learn.records import Record
from self_learn.telemetry import SCHEMA_VERSION

SCALE_WORLDS = frozenset({"owner-scale", "owner-clear"})

TOPICS = (
    "the accession register", "winter bird survey", "seed exchange catalog",
    "paper conservation log", "oral history index", "tide gauge sheet",
    "darkroom inventory", "traveling exhibition list", "mill repair notebook",
    "harbor photograph archive", "observatory plate index", "river sample map",
    "donation register", "garden specimen book", "kiln firing log",
    "field recording library", "ferry route atlas",
)
RULES = (
    ("Retain the original recording", "Save the original before exporting a trimmed copy."),
    ("Preserve the `site_id` column", "Keep `site_id` as text so leading zeroes survive."),
    ("Check the paper proof", "Compare margins on the printed proof at actual size."),
    ("Label the intake shelf", "Put the batch date on the outer shelf label."),
    ("Record the source date", "Use the date on the original sheet in the source column."),
    ("Keep the accession number", "Reuse the accession number when a folder moves."),
    ("Measure before cutting", "Write the measured width beside the cutting line."),
    ("Check the index first", "Search the index for the old label before adding an entry."),
    ("Keep an uncorrected copy", "Store the original beside the corrected scan."),
    ("List the missing pages", "Write the missing page numbers in the handover."),
    ("Check the night shift total", "Count the new entries before filing the shift sheet."),
    ("Write the work order number", "Use the number from the maintenance slip in the log."),
    ("Keep the witness mark", "Photograph the original witness mark before cleaning."),
    ("Confirm the return address", "Copy the approved return address onto the carrier label."),
    ("Use the calibrated ruler", "Take both readings with the same calibrated ruler."),
    ("Separate the uncertain entries", "Place uncertain names in the review column."),
    ("Save the export receipt", "Record the export timestamp and file count in the index."),
    ("Copy the map edition", "Put the map edition beside each coordinate pair."),
    ("Check the recorded units", "Keep a units column for every measured value."),
    ("Record the original spelling", "Keep the source spelling beside the corrected name."),
)


def write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def json_file(path: Path, data: dict) -> None:
    write(path, json.dumps(data, indent=2) + "\n")


def json_lines(path: Path, rows: list[dict]) -> None:
    write(path, "".join(json.dumps(row) + "\n" for row in rows))


def commit(ledger: Path, message: str, when: datetime) -> None:
    env = {**os.environ, "GIT_AUTHOR_DATE": when.isoformat(),
           "GIT_COMMITTER_DATE": when.isoformat()}
    subprocess.run(["git", "add", "--", "."], cwd=ledger, env=env, check=True)
    subprocess.run(["git", "commit", "-qm", message], cwd=ledger, env=env, check=True)


def stamp(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def places(root: Path, host: Path, ledger: Path) -> list[tuple[str, str, Path | None, int]]:
    projects = [host, *[root / "projects" / f"{t.replace(' ', '-')}"
                       for t in TOPICS[1:]]]
    projects.append(host / ".claude" / "worktrees" /
                    "winter-index-migrate-the-photograph-catalog-and-verify-the-paper-proof")
    projects.extend(root / "projects" / f"reading-room-{i:02d}" for i in range(1, 13))
    skills = ["home-assistant", "git-hygiene", "shell-safety", hosts.slug_for(host),
              "archive-intake", "proof-reading", "field-notes", "catalog-export",
              "photo-scanning", "tide-gauges", "paper-repair", "oral-history",
              "map-editing", "seed-exchange"]
    write(ledger / "hosts.yaml", yaml.safe_dump(
        {"skills_root": str(host), "projects": [{"path": str(p)} for p in projects]},
    ))
    rows = [("user", "user", Path.home() / ".claude" / "CLAUDE.md", 81)]
    for i, project in enumerate(projects):
        bucket = hosts.host_slug(ledger, project)
        ensure_project_meta(ledger / "projects" / bucket, project)
        target = project / "CLAUDE.md"
        # Leave a registered quiet place whose folder is missing.
        if i < len(projects) - 1 and not target.is_file():
            write(target, f"# {project.name}\n\nKeep a local handover sheet.\n")
        count = 6 if i < 15 else int(i < 20)
        rows.append(("project", bucket, target, count))
    for i, name in enumerate(skills):
        (ledger / "skills" / name).mkdir(exist_ok=True)
        target = host / "plugins" / f"{name}-plugin" / "skills" / name / "SKILL.md"
        if not target.is_file():
            write(target, f"---\nname: {name}\ndescription: Working notes for {name}.\n---\n")
        rows.append((f"skill:{name}", name, target, 4 if i < 12 else 3))
    return rows


def lesson(ledger: Path, index: int, scope: str, target: Path | None, at: datetime) -> Path:
    title, instruction = RULES[index % len(RULES)]
    topic = TOPICS[index // len(RULES)]
    if index % 7 == 0:
        fields = {"type": "knowledge", "fact": f"{topic.capitalize()} uses the {title.lower()} checklist."}
    else:
        fields = {
            "type": "behavior", "kind": ("surface-rule", "anti-pattern", "reasoning-pattern")[index % 3],
            "trigger": f"About to update {topic}. {title}.",
            "instruction": f"{instruction} Apply it when working on {topic}.",
        }
    record = Record.create(
        **fields, scope=scope, record_id=f"lrn-{index + 1:08x}",
        source=("teach", "session", "backlog")[index % 3], created_at=at.isoformat(),
    )
    path = create_record(ledger, record, project_path=target.parent if scope == "project" else None)
    if index in (1, 2):
        commit(ledger, "sandbox: capture title specimen", at)
    if index == 1:
        # This is the newest capture so the host step selects it first.
        with patch.object(ask, "_backend", FakeBackend([Text(title)])):
            result = lesson_title_job.run_serve_step(ledger)
        if not result or [r["id"] for r in result["updated"]] != [record.id]:
            raise RuntimeError(f"Sandbox title job did not title {record.id}: {result}")
    elif index == 2:
        update_lesson_title(ledger, record.id, 0, title)
    return path


def review_days():
    for age in reversed(range(21)):
        if age != 6:
            yield age, (73 if age == 0 else 5 + age % 4), (4 + (age in (2, 3)) if age else 0)


def seed_lessons(root: Path, host: Path, ledger: Path, now: datetime) -> dict:
    active: list[str] = []
    worktree = ""
    layout = places(root, host, ledger)
    placements = [now - timedelta(days=age) for age, _, routes in review_days()
                  for _ in range(routes)]
    for scope, slug, target, count in layout:
        resolved = []
        for _ in range(count):
            i = len(active)
            began = now - timedelta(days=52 - i % 23)
            rec = Record.from_path(lesson(ledger, i, scope, target, began))
            dest = "skill-md" if scope.startswith("skill:") else "claude-md"
            follow_up = (
                {"action": "Check the paper proof", "unblocks_on": "The printed proof is on the intake shelf"}
                if i == 2 else None
            )
            placed = placements[i] if i < len(placements) else began + timedelta(days=3)
            path = resolve_record(
                ledger, rec.id, "routed", destination=dest,
                routed_at=stamp(placed), follow_up=follow_up,
                note="Placed where the next catalog edit starts.",
            )[-1]
            resolved.append(Record.from_path(path))
            active.append(rec.id)
        if resolved:
            if not target.is_file():
                write(target, "# Reading room instructions\n")
            compile_managed_file(target, resolved)
        if scope == "project" and target.is_relative_to(host / ".claude" / "worktrees"):
            worktree = f"/bucket/project/{quote(slug)}"
    commit(ledger, "sandbox: file the working collection", now - timedelta(days=23))
    history_ids: dict[str, list[str]] = {}
    histories = [("pending", 14), ("deferred", 20), ("retired", 60),
                 ("rejected", 2), ("replaced", 2)]
    index = len(active)
    for step, (state, count) in enumerate(histories):
        history_ids[state] = []
        for j in range(count):
            scope, _, target, _ = layout[0]
            at = now - timedelta(days=19 - j % 10)
            rec = Record.from_path(lesson(ledger, index, scope, target, at))
            index += 1
            history_ids[state].append(rec.id)
            if state == "pending":
                continue
            elif state == "deferred":
                defer_record(ledger, rec.id, (now + timedelta(days=3 + j)).date(), now=at)
            elif state == "rejected":
                resolve_record(ledger, rec.id, "rejected", note="This repeats a one-time request.")
            else:
                cover = f"covered_by:claude-md:{active[j]}" if state == "retired" else active[j]
                resolve_record(ledger, rec.id, "superseded", superseded_by=cover,
                               note=f"Recorded during catalog review as {state}.")
        commit(ledger, f"sandbox: {state} catalog history", now - timedelta(days=19 - 3 * step))
    json_lines(ledger / "telemetry" / "sandbox.jsonl", [
        {"schema": SCHEMA_VERSION, "kind": "recurrence-suspect", "record": rid,
         "nonce": f"{i + 1:08x}", "basis": "fire-violated", "actor": "sandbox",
         "ts": (now - timedelta(days=i % 6)).isoformat()}
        for i, rid in enumerate(active[:18])
    ])
    return {"active": active, "worktree": worktree, **history_ids}


def seed_nights(ledger: Path, now: datetime, lessons: dict) -> tuple[str, str, str]:
    last_run = last_case = missing_case = ""
    serial = 0
    placements = iter(lessons["active"])
    overnight = [
        (lessons["pending"][0], "route"), (None, None),
        *((rid, "retire") for rid in lessons["retired"][:24]),
        *((rid, "defer") for rid in lessons["deferred"][:17]),
        *((rid, "reject") for rid in lessons["rejected"]),
        *((rid, "no-action") for rid in lessons["active"][45:73]),
    ]
    for age, count, routes in review_days():
        at = now - timedelta(days=age)
        run_id = f"run-{0xAD0000 + age:012x}"
        recipes = {}
        effects = []
        for i in range(count):
            serial += 1
            case_id = f"case-{serial:08x}"
            if not age:
                rid, verb = overnight[i]
            elif i < routes:
                rid, verb = next(placements), "route"
            else:
                rid, verb = lessons["active"][(serial - 1) % 81], "no-action"
            if rid is None:
                missing_case = case_id
                recipes[case_id] = {"phase": "done"}
                continue
            scope = "user"
            title, _ = RULES[(serial - 1) % len(RULES)]
            reason = (f"{title} is the step named on the signed handover sheet. "
                      f"The review compared the catalog entry with shelf {serial} "
                      "and checked the paper copy from the preceding shift.")
            data = {
                "run_id": run_id, "kind": "resolution", "trigger": "nightly", "scope": scope,
                "outcome": verb, "records": [rid], "question": f"What should happen after review {serial}?",
                "evidence": [{"ref": rid, "quote": f"The index references shelf {serial}."}],
                "decision": {"verb": verb, "because": reason, "confidence": "settled"},
            }
            frozen_case(ledger, case_id, data, stamp(at))
            recipes[case_id] = {"phase": "refused" if age == 0 and i == 0 else "done"}
            if age and i < routes:
                effects.append({"lesson": rid, "verb": "route", "always_loaded": True,
                                "at": at.isoformat()})
            last_run, last_case = run_id, case_id
        json_file(ledger / "cases" / "runs" / f"{run_id}.json", {
            "version": 1, "run_id": run_id, "actor": "steward", "status": "complete",
            "started_at": (at - timedelta(minutes=14)).isoformat(), "completed_at": at.isoformat(),
            "cases": recipes, "decided": [], "attention_effects": effects,
        })
    return last_run, last_case, missing_case


def frozen_case(ledger: Path, case_id: str, data: dict, at: str) -> None:
    """Validate and render the case exactly as the writer does, then batch seed commits."""
    row = cases.check_case_data(data)
    frozen = cases._render_frozen(row.records, row.scope, row.question, row.trigger,
                                  row.evidence, row.decision, row.deps)
    header = cases._render_frontmatter({
        "case": case_id, "opened_at": at, "actor": "steward", "run_id": data["run_id"],
        "records": row.records, "kind": row.kind, "trigger": row.trigger, "outcome": row.outcome,
        "supersedes": None, "superseded_by": None, "parked_for": None, "parked_reason": None,
        "decided_sha256": cases._hash_frozen(frozen), "presented": [],
    })
    write(ledger / "cases" / at[:7] / f"{case_id}.md",
          header + frozen + cases._FROZEN_MARKER.rstrip("\n") +
          "\n(none)\n\n## Later observations\n(none)\n")


def question(subject: str, prompt: str, at: datetime, **fields) -> dict:
    return {"id": subject, "kind": "ask", "cases": [], "text": prompt,
            "needs": "user", "because": "system-change", "asked_at": stamp(at),
            "why": "It changes the catalog workflow outside this ledger.",
            "default": "The current instructions stay in force.", **fields}


def seed_weekly(ledger: Path, now: datetime, lesson_id: str, clear: bool) -> tuple[dict, list[str]]:
    sunday = now - timedelta(days=(now.weekday() + 1) % 7)
    choice = [{"id": "opt-yes", "label": "Keep the original", "effect": "approve"},
              {"id": "opt-no", "label": "Keep only the export", "effect": "decline"}]
    plan = {
        "summary": "Check the paper receipt for each of the thirty archive shelves.",
        "cwd": None, "checks": [], "files": [],
        "steps": [{"say": f"Compare the catalog receipt for shelf {i} with the handover sheet.",
                   "command": None, "sudo": False} for i in range(1, 31)],
    }
    conflict_text = [
        "Ask me before discarding a source recording.",
        "Keep me out of the review when the source recording is already filed.",
    ]
    refs = []
    for i, words in enumerate(conflict_text):
        session = f"catalog-handover-{i}"
        source = Path.home() / ".claude" / "projects" / "-sandbox-catalog" / f"{session}.jsonl"
        json_lines(source, [
            {"type": role, "uuid": f"{session}-{n:02d}", "sessionId": session,
             "timestamp": now.isoformat(), "message": {"role": role, "content": text}}
            for n in range(1, 41)
            for role, text in [("user", words) if n == 20 else (
                "assistant", f"The handover lists archive shelf {n} and its paper receipt.")]
        ])
        refs.append(statements.add(ledger, verbatim=words,
                                   source={"message_ref": f"transcript:{session}#L20"},
                                   recorded_by="human"))
    qs = [
        question("q-original-recording", "Keep the original recording alongside its export?",
                 sunday, options=choice, plan=plan),
        question("q-proof-owner", "What should the intake worker do when the paper proof is missing?",
                 sunday),
        {**question("q-recording-conflict", "Which of your two instructions about recordings holds?",
                    now - timedelta(minutes=2)),
         "because": "conflict", "statements": refs,
         "options": [{"id": "opt-newer", "label": "Use the newer wording", "effect": "other"}]},
        question("q-check-catalog-index", "Check the incoming catalog index after the handover?",
                 sunday, options=choice, plan=plan),
        question("q-older-transcript", "Where should the old handover transcript live?",
                 sunday - timedelta(days=7)),
    ]
    dates = [(sunday - timedelta(weeks=i)).date().isoformat() for i in range(12)]
    overseer = ledger / "overseer"
    write(overseer / "open-questions.yaml", yaml.safe_dump({"questions": qs}, sort_keys=False))
    for i, day in enumerate(dates):
        at = sunday - timedelta(weeks=i)
        run = f"{0xB70000 + i:012x}"
        current = qs[:2] if i == 0 else [qs[4]] if i == 1 else []
        bullets = "".join(f"- {q['id']}: {q['text']}\n" for q in current)
        if i == 2:
            bullets = "- q-closed-catalog: Do you still need the canceled intake appointment?\n"
        report = (
            f"# Overseer report — {day}   run {run}   actor overseer   model sandbox-seed\n\n"
            "## Examined\n"
            f"- The handover sheet for {TOPICS[i]} still gives the next reader a usable source. "
            f"Related lesson {lesson_id}.\n\n"
            "## Refused / could not do\n- The paper proof was unavailable at publication.\n\n"
            f"## Questions for you\n{bullets or '- None this week.\n'}"
        )
        if i == len(dates) - 1:
            report = "# Catalog notebook\n\nThe older weekly handover was filed as a plain note.\n"
        elif i == 1:
            report += "\n## In short\n\nKeep the signed shelf list beside the source transcript.\n"
        if i == 0:
            write(overseer / "latest-report.md", report)
        write(overseer / f"{day}-report.md", report)
        json_file(ledger / "cases" / "runs" / f"{run}.json", {
            "version": 1, "actor": "overseer", "run_id": run, "status": "complete",
            "model": "sandbox-seed", "week": day, "date": day, "started": at.isoformat(),
            # The local Sunday can already be Monday UTC in the question journal.
            "published_at": stamp(at),
            "progress_at": at.isoformat(), "population_count": 18 + i,
            "findings": [{"kind": "examined", "lesson": lesson_id}],
            "decisions": {"staged": 0, "dropped": 0}, "questions": {"questions": current},
            "review": {"agreed": 1, "disagreed": 0, "no_verdict": 0, "findings_dropped": 0},
        })
    commit(ledger, "sandbox: publish the catalog reviews", now)
    items = {i["subject"]: i for i in attention.collect(ledger, all_items=True)}
    selected = items[qs[0]["id"]]
    workspace.append(ledger, selected["id"], [
        {"kind": "question" if i % 2 else "answer", "role": "user" if i % 2 else "agent",
         "text": f"Which receipt goes with archive shelf {i}?" if i % 2 else
                 f"The signed intake sheet for shelf {i} goes beside the copy.",
         "origin": "typed" if i % 2 else "agent", "at": stamp(now - timedelta(minutes=42 - i))}
        for i in range(1, 41)
    ], header={"item_kind": selected["kind"], "subject": selected["subject"],
               "title": selected["title"]})
    attention_answers.answer(ledger, items[qs[3]["id"]]["id"], option="opt-yes", launch=False)
    attention_answers.answer(ledger, items[qs[4]["id"]]["id"],
                             text="File the transcript beside the original intake register.")
    if clear:
        attention_answers.answer(ledger, items[qs[0]["id"]]["id"], option="opt-no", launch=False)
        attention_answers.answer(ledger, items[qs[1]["id"]]["id"],
                                 text="Leave the proof line open and tell the next shift.")
        attention_answers.answer(ledger, items[qs[2]["id"]]["id"], option="opt-newer")
    return items, dates


def seed_checks(ledger: Path, active: list[str], now: datetime) -> None:
    cache = premise_sweep.default_cache_dir(ledger)
    checked = [
        *(premise_sweep._Fact(rid, "@reach", "holds", "reachable", "The archive instructions are loaded.")
          for rid in active[:28]),
        *(premise_sweep._Fact(rid, "@budget", "failing", "over:700", "Over 700 words",
                              "The catalogue instructions exceed the current word budget.")
          for rid in active[28:30]),
        premise_sweep._Fact(active[30], "@intact", "unavailable",
                            detail="The managed copy was unavailable when the check ran."),
    ]
    latest = stamp(now - timedelta(hours=2))
    json_lines(premise_sweep.observations_path(cache), [
        premise_sweep._fact_row(check, sweep)
        for sweep in (stamp(now - timedelta(days=1, hours=2)), latest)
        for check in checked
    ])
    json_file(premise_sweep.state_path(cache), {
        "last_attempt_at": latest, "last_finished_at": latest, "last_status": "ok",
        "lessons": len(checked), "probes": 0, "placement": len(checked),
        "unavailable": 1, "moved": 2, "refreshed": [], "errors": [],
    })


def seed_owner_world(root: Path, host: Path, ledger: Path, world: str, now: datetime) -> None:
    """Populate the fixture before the sandbox takes its reset snapshot."""
    clear = world == "owner-clear"
    lessons = seed_lessons(root, host, ledger, now)
    run, case, missing = seed_nights(ledger, now, lessons)
    items, dates = seed_weekly(ledger, now, lessons["active"][1], clear)
    cache = attention.cache_dir(ledger)
    holds = cache / "steward" / "journal.jsonl"
    json_lines(holds, [
        {"ts": stamp(now - timedelta(days=1)), "run_id": "run-catalog-check",
         "status": "failed", "error": "The folio index was unavailable."},
        {"ts": stamp(now - timedelta(minutes=15)), "run_id": run,
         "status": "partial", "decided": 71},
        {"ts": stamp(now - timedelta(seconds=5)), "run_id": "run-catalog-hold",
         "status": "held-environment", "cause": "API Error: OAuth token has expired. Please run /login"},
    ])
    login = next(i["id"] for i in attention.collect(ledger) if i["kind"] == "hold.credentials")
    if clear:
        json_file(cache / "attention" / "login-ok.json", {"at": stamp(now)})
    serve.write_heartbeat(cache, pid=os.getpid(), next_job="steward")
    seed_checks(ledger, lessons["active"], now)
    write(ledger / "config.yaml",
          "worker:\n  autokick: false\n  coalesce_secs: 75\n"
          "miner:\n  tasks_enabled: false\nalways_loaded:\n  user_word_budget: 700\n")
    commit(ledger, "sandbox: save fixture settings", now)
    if clear:
        attention.mark_seen(ledger, all_decided=True)
    choice, words, conflict = (items[k]["id"] for k in (
        "q-original-recording", "q-proof-owner", "q-recording-conflict",
    ))
    urls = {
        "today": "/", "inbox": "/inbox", "lessons": "/lessons",
        "global": "/bucket/user/user", "worktree": lessons["worktree"],
        "pending": f"/record/{lessons['pending'][0]}", "resolved": f"/record/{lessons['active'][1]}",
        "model_title": f"/record/{lessons['active'][1]}", "owner_title": f"/record/{lessons['active'][2]}",
        "legacy_title": f"/record/{lessons['active'][0]}",
        "deferred": f"/record/{lessons['deferred'][0]}", "retired": f"/record/{lessons['retired'][0]}",
        "rejected": f"/record/{lessons['rejected'][0]}", "replaced": f"/record/{lessons['replaced'][0]}",
        "decisions": "/decisions",
        "last_case": f"/decisions?run={run}&case={case}#case-{case}",
        "missing_case": f"/inbox/case/{missing}",
        "nightly_compat": f"/inbox/{attention.item_id('decided.steward-run', run)}",
        "archive": "/weekly-reports", "latest": "/overseer-report",
        "prior": f"/overseer-report/{dates[1]}",
        "choice_question": f"/overseer-report/{dates[0]}#question-q-original-recording",
        "words_question": f"/overseer-report/{dates[0]}#question-q-proof-owner",
        "choice_inbox": f"/inbox/{choice}", "words_inbox": f"/inbox/{words}",
        "conflict_inbox": f"/inbox/{conflict}", "login_inbox": f"/inbox/{login}",
        "health": "/report", "previous_health": "/report?week=1#nights",
        "settings": "/settings",
    }
    json_file(root / "seed-manifest.json", {
        "world": world, "today": now.date().isoformat(), "report_dates": dates,
        "run_id": run, "case_id": case, "urls": urls,
    })
