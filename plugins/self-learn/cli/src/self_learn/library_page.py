"""Scoped library directory and short record rows. A sighting points at an active row."""
from __future__ import annotations

from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

from . import decision_page, domain, hosts, page_slice, placement_counts, places, record_page
from .ledger import Bucket, discover_buckets
from .ledger_ops import record_title
from .records import is_retirement
from .telemetry import read_events

VIEWS = ("place", "active", "postponed", "seen", "retired", "replaced", "rejected", "pending")
CATEGORIES = ("active", "pending", "postponed", "retired", "replaced", "rejected", "seen", "unreadable")


def category(record):
    if domain.is_canon_live(record):
        return "active"
    if record.status == "superseded":
        return "retired" if is_retirement(record.superseded_by) else "replaced"
    return "postponed" if record.status == "deferred" else record.status


def _directory(home: Path):
    buckets = {(b.scope, b.name): b for b in discover_buckets(home)}
    buckets.setdefault(("user", "user"), Bucket(home / "user", "user", "user"))
    registry = hosts.load_hosts(home)
    registered = {hosts.slug_for(path): Path(path) for path in registry.projects}
    skill_paths: dict[str, list[Path]] = {}
    if registry.skills_root:
        for path in sorted(registry.skills_root.glob("plugins/*/skills/*")):
            if path.is_dir():
                skill_paths.setdefault(path.name, []).append(path)
                buckets.setdefault(("skill", path.name), Bucket(home / "skills" / path.name, "skill", path.name))
    for slug in registered:
        buckets.setdefault(("project", slug), Bucket(home / "projects" / slug, "project", slug))
    labels = places.bucket_places(list(buckets.values()))
    directory = {}
    for key, b in buckets.items():
        info = labels[key]
        full_path = info["path"]
        exists = info["path_exists"]
        label = info["label"]
        registered_here = registry.skills_root is not None
        if b.scope == "project":
            path = record_page.project_path(b.path) or registered.get(b.name)
            registered_here = bool(path and hosts.is_project_host(registry, path))
            if path and not full_path:
                full_path = places.display_path(path)
                label, exists = Path(path).name, Path(path).is_dir()
        if b.scope == "skill" and (b.path / "meta.yaml").exists():
            from . import project_skills

            try:
                skill = project_skills.read(b.path / "meta.yaml")
                full_path = places.display_path(skill.entry.parent)
                exists = skill.entry.is_file()
                registered_here = hosts.is_project_host(registry, skill.host)
            except hosts.HostsError:
                registered_here = exists = False
        elif b.scope == "skill":
            paths = skill_paths.get(b.name, [])
            registered_here = bool(registry.skills_root)
            if len(paths) == 1:
                full_path, exists = places.display_path(paths[0]), True
            elif registry.skills_root and not paths:
                exists = False
        directory[key] = dict(scope=b.scope, name=b.name, label=label, full_path=full_path,
                              parent=str(Path(full_path).parent) if full_path else None,
                              registered=registered_here, folder_state=(
                                  "present" if exists else "missing" if exists is False and (full_path or b.scope == "skill")
                                  else "unknown"), counts=dict.fromkeys(CATEGORIES, 0), kinds={})
    return buckets, directory


def _whole_row(record, bucket: Bucket, group: str, row_kind: str, seen: list[dict]) -> dict:
    """One lesson in an answer that carries a whole set: the facts a page
    groups, plots or filters by, without the lesson's own text or quotes."""
    routing = record.routing or {}
    placed = [e["routing"]["routed_at"] for e in record.history
              if e.get("event") == "routing" and isinstance(e.get("routing"), dict) and e["routing"].get("routed_at")]
    placed += [routing["routed_at"]] if routing.get("routed_at") else []
    times = sorted(str(r["ts"]) for r in seen if r.get("ts"))
    first = next(iter(record.evidence), {})
    return record_page.plain(dict(
        id=record.id, scope=bucket.scope, name=bucket.name, status=record.status, category=group,
        kind=row_kind, type=record.type, source=record.source, created_at=record.created_at,
        destination=routing.get("destination"), variant=routing.get("variant"),
        placement_class=placement_counts._class_of(record, routing), rules_topic=routing.get("rules_topic"),
        first_routed_at=next(iter(placed), None), routed_at=routing.get("routed_at"),
        sightings=record.sightings, seen_open=len(seen), first_seen=next(iter(times), None),
        last_seen=next(reversed(times), None), confirmed=len(record.recurrences),
        origin=dict(session=first.get("session"), at=first.get("ts")),
        supersedes=record.supersedes, superseded_by=record.superseded_by, **record_page.title_fields(record)))


def library(home: Path, *, scope: str | None = "user", name: str | None = "user", view: str | None = "place",
            kind: str | None = None, cursor: str | None = None, limit: int = 50,
            overview: bool = False, whole: bool = False) -> dict:
    """The directory of places and one page of lesson rows. With *whole*,
    every matching row (:func:`_whole_row`) in one answer: *scope* and *name*
    ``None`` take every place, *view* ``None`` every state."""
    buckets, directory = _directory(home)
    sightings: dict[str, list[dict]] = {}
    for event in read_events(home):
        if (event.get("kind") == "recurrence-suspect" and isinstance(event.get("nonce"), str)
                and isinstance(event.get("record"), str)):
            sightings.setdefault(event["record"], []).append(event)
    rows = []
    for key, bucket in buckets.items():
        counts, kinds = directory[key]["counts"], directory[key]["kinds"]
        for sub in ("pending", "resolved"):
            for path in (bucket.path / sub).glob("lrn-*.md"):
                record = record_page._read_record(path)
                if record is None:
                    counts["unreadable"] += 1
                    continue
                group = category(record)
                counts[group] = counts.get(group, 0) + 1
                row_kind = record.kind or record.type
                kinds[row_kind] = kinds.get(row_kind, 0) + 1
                seen = []
                if group == "active" and record.id in sightings:
                    settled = {r.get("ref") for r in (*record.recurrences, *record.dismissed_suspects)}
                    seen = [r for r in sightings[record.id] if r["nonce"] not in settled]
                    counts["seen"] += int(bool(seen))
                selected = ((key == (scope, name) and group == "active") if view == "place"
                            else bool(seen) if view == "seen" else group == view)
                if whole:
                    selected = ((scope is None or key == (scope, name))
                                and (view is None or selected or (view == "place" and group == "active")))
                if overview or not selected or (kind and row_kind != kind):
                    continue
                if whole:
                    rows.append(_whole_row(record, bucket, group, row_kind, seen))
                    continue
                rows.append(dict(id=record.id, scope=bucket.scope, name=bucket.name,
                                 status=record.status, kind=row_kind, category=group,
                                 **record_page.title_fields(record),
                                 original_excerpt=record_title(record)[:240],
                                 created_at=str(record.created_at), destination=(record.routing or {}).get("destination"),
                                 last_seen=max((str(r["ts"]) for r in seen if r.get("ts")), default=None),
                                 reason_ref=None))
    ordered = sorted(directory.values(), key=lambda p: (p["scope"] != "user", p["scope"], p["label"], p["name"]))
    totals = Counter()
    kind_totals = Counter()
    for place in ordered:
        totals.update(place["counts"])
        kind_totals.update(place["kinds"])
    if overview:
        ordered = ordered[:1] + sorted(ordered[1:], key=lambda p: -p["counts"]["active"])[:3]
    rows.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
    selection: dict[str, Any] = dict(scope=scope, name=name, view=view, kind=kind)
    if whole:
        visible, after, restarted = rows, None, False
        selection["all"] = True
    else:
        visible, after, restarted = page_slice.page(home, rows, selection, cursor, limit,
                                                    keys=[r["id"] for r in rows])
        links = decision_page.lesson_links(home, {r["id"] for r in visible if r["destination"]})
        for row in visible:
            row["reason_ref"] = links.get(row["id"], {}).get("placement")
    return dict(as_of=date.today().isoformat(), places=ordered, place_count=len(directory), totals=dict(totals),
                kind_totals=dict(kind_totals),
                selection=selection, matching=len(rows), next_cursor=after, restarted=restarted, rows=visible)


def host_add_info(home: Path, scope: str, name: str) -> dict:
    bucket = next((b for b in discover_buckets(home) if (b.scope, b.name) == (scope, name)), None)
    path = record_page.project_path(bucket.path) if bucket and scope == "project" else None
    return hosts.project_registration_info(home, path)
