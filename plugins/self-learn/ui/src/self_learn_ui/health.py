"""health.py -- the Health page's view model (humane lane 2, S-137).

``/report`` used to print ``report --json`` field by field and then the raw
JSON. The Health page shows the same facts in a person's words. This module
only ARRANGES what the CLI computed (09 §3: the UI derives no numbers):

* the tiles quote CLI numbers (``status --json`` ``metrics``, ``report
  --json`` counters). The only counting done here is the length of a list
  the CLI sent ("rules in use" is ``len(routed_live)``, "in N places" is the
  number of distinct buckets in that list), which is what the old page did
  too;
* every lesson is listed by its own words (``title``), never by its id; the
  id survives only as the target of the link to the lesson's page;
* the counters keep their CLI names, in a fold, so a number on this page can
  be checked against ``self-learn report`` and ``self-learn status``;
* no raw JSON is built or shown.

A value that is missing or the wrong type shows as "not known", never as a
zero and never as a crash: a half-working CLI still draws a page.
"""

from __future__ import annotations

from . import place_names
from .rendering import calendar_words

from datetime import date, timedelta
from typing import Any

from self_learn.primitives.chrono import calendar_days

__all__ = [
    "BASIS_WORDS",
    "DEFAULT_LIMIT",
    "KIND_WORDS",
    "build_health",
    "days_in_words",
    "place_words",
]

#: How many rules the table shows before "Show all".
DEFAULT_LIMIT = 25

#: A routing destination in words. An unknown destination shows as it was
#: recorded (contract.md §2), never as nothing.
KIND_WORDS: dict[str, str] = {
    "claude-md": "Instructions file",
    "claude-md:local": "Local instructions file",
    "claude-md:rules": "Rules file",
    "skill-md": "Skill",
    "hook": "Warning hook",
    "rules": "Rules file",
    "reference": "Reference file",
    "new-skill": "New skill",
}

#: Why a rule was flagged as seen again, in words. Unknown values show raw.
BASIS_WORDS: dict[str, str] = {
    "miner-match": "A transcript matched the rule's text",
    "origin-match": "A transcript matched the rule's text",
    "title-token-overlap": "A transcript used words close to the rule",
    "fire-violated": "A session broke the rule",
    "fire-suspected-violation": "A session may have broken the rule",
    "hook-silent": "The hook said nothing when it could have",
}

#: The same kinds in the plural, for a count ("42 skills").
KIND_PLURALS: dict[str, str] = {
    "claude-md": "instructions files",
    "claude-md:local": "local instructions files",
    "claude-md:rules": "rules files",
    "skill-md": "skills",
    "hook": "warning hooks",
    "rules": "rules files",
    "reference": "reference files",
    "new-skill": "new skills",
}

#: What a file check's state reads as. Unknown states show as sent.
STATE_WORDS: dict[str, str] = {
    "ok": "measured",
    "absent": "no file",
}

#: Why reads of the reference files are not counted. Unknown values show as sent.
INSTRUMENT_WORDS: dict[str, str] = {
    "script-missing": "the counting script is not installed",
    "not-instrumented": "the counting hook is not registered",
}

#: Why a file's own composition check flagged it (``flagged_by``).
FLAG_WORDS: dict[str, str] = {
    "share": "self-learn's lines are a large share of the file",
    "growth": "self-learn's share of the file grew fast this month",
    "caution": "most of what self-learn wrote there is warnings",
}

#: Why a sighting was dismissed (``verbs.DISMISS_REASONS``), in words.
DISMISS_WORDS: dict[str, str] = {
    "rule-followed": "The rule was followed",
    "unrelated": "Not about this rule",
    "duplicate": "Already counted",
    "misattributed": "Matched to the wrong rule",
    "other": "Another reason",
}

#: What a bucket's lesson counts are called (``report --json`` ``buckets[].counts``
#: keys are lesson statuses, ``records.STATUSES``). Unknown statuses show as
#: recorded. ``superseded`` counts both a lesson a rewrite took the place of and
#: one retired because something else covers it (``records.is_retirement``), so
#: its words name both; the one-lesson phrases are ``records.supersession_display``'s.
STATUS_WORDS: dict[str, str] = {
    "pending": "waiting for a decision",
    "deferred": "put off",
    "routed": "in use",
    "superseded": "replaced or retired",
    "rejected": "turned down",
}

NO_TEXT = "A rule with no recorded text"
NOT_KNOWN = "not known"


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _list(value: Any) -> list[dict]:
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def days_in_words(n: Any) -> str:
    """``0`` -> ``today``, ``1`` -> ``1 day``, ``99`` -> ``99 days``."""
    d = _int(n)
    if d is None:
        return NOT_KNOWN
    if d <= 0:
        return "today"
    return "1 day" if d == 1 else f"{d} days"


def place_words(destination: Any, scope: Any, bucket_label: Any, variant: Any = None,
                topic: Any = None) -> tuple[str, str]:
    """``(what, where)`` for a placed rule: ``("Warning hook", "self-learn")``.
    The user's own instructions file reads as one line. S-246: a rule in
    a path-scoped rules file (``variant: rules``) reads as that file, never
    as the user's instructions, which every session loads."""
    dest = _text(destination)
    label = place_names.short_name(_text(bucket_label))
    if dest == "claude-md" and _text(variant) == "rules":
        kind = f"Rules file {_text(topic)}" if _text(topic) else KIND_WORDS["claude-md:rules"]
        return kind, ("For all your work" if scope == "user" else label)
    if dest == "claude-md" and scope == "user":
        return "Your instructions", ""
    if dest == "claude-md" and _text(variant) == "local":
        dest = "claude-md:local"
    kind = KIND_WORDS.get(dest, dest or "Placed")
    if scope == "user":
        # a user-level hook, skill or rule applies to all your work; the
        # user bucket's label ("Your instructions") would misread as "the
        # hook lives in the instructions file"
        return kind, "For all your work"
    return kind, label


def _fmt_number(name: str, value: float) -> str:
    if name.endswith(("_rate", "_ceiling")):
        pct = value * 100
        rounded = round(pct, 1)
        if pct and not rounded:
            return f"{pct:.2g}%"
        return f"{int(rounded)}%" if rounded == int(rounded) else f"{rounded}%"
    if name.endswith("_pct"):
        return f"{value:g}%"
    if 0 < abs(value) < 0.01:
        return f"{value:.2g}"
    return f"{round(value, 2):g}"


def _entries(n: int) -> str:
    return "1 entry" if n == 1 else f"{n} entries"


def _flatten(prefix: str, value: Any, out: list[tuple[str, str]], depth: int = 0) -> None:
    """Counters as ``(CLI name, value in words)``. Dicts open up (up to
    four levels); a list becomes a count of entries; booleans become
    yes/no."""
    if isinstance(value, dict) and not value:
        out.append((prefix, "empty"))
    elif isinstance(value, dict) and depth < 4:
        for key, inner in value.items():
            _flatten(f"{prefix}.{key}" if prefix else str(key), inner, out, depth + 1)
    elif isinstance(value, bool):
        out.append((prefix, "yes" if value else "no"))
    elif isinstance(value, (int, float)):
        out.append((prefix, _fmt_number(prefix.rsplit(".", 1)[-1], value) if isinstance(value, float) else str(value)))
    elif isinstance(value, (list, tuple)):
        out.append((prefix, _entries(len(value))))
    elif isinstance(value, dict):
        out.append((prefix, _entries(len(value))))
    elif value is None:
        out.append((prefix, "none"))
    else:
        out.append((prefix, str(value)))


def _counters(report: dict, metrics: Any, supply_mix: Any) -> list[tuple[str, str]]:
    """Every key of ``report --json`` (in its own order), then ``status
    --json``'s ``metrics`` and ``supply_mix``, under their CLI names. A
    list of rows (the rule tables, the per-rule reach rows) shows as its
    entry count here; the readable versions sit in the sections above."""
    out: list[tuple[str, str]] = []
    for name, value in report.items():
        _flatten(str(name), value, out)
    if isinstance(metrics, dict):
        _flatten("metrics", metrics, out)
    if isinstance(supply_mix, dict):
        _flatten("supply_mix", supply_mix, out)
    return out


def _tiles(report: dict, metrics: Any, status_buckets: Any) -> list[dict]:
    live_known = isinstance(report.get("routed_live"), list)
    live = _list(report.get("routed_live"))
    places = {(r.get("scope"), r.get("bucket")) for r in live}
    metrics = metrics if isinstance(metrics, dict) else {}

    pending = _int(metrics.get("pending_total"))
    oldest = None
    for b in _list(status_buckets):
        age = _int(b.get("oldest_days"))
        if age is not None and (oldest is None or age > oldest):
            oldest = age
    if pending is None:
        waiting_note = NOT_KNOWN
    elif pending == 0:
        waiting_note = "nothing is waiting"
    elif oldest is None:
        waiting_note = "waiting to be looked at"
    else:
        waiting_note = f"the oldest has waited {days_in_words(oldest)}" if oldest else "the oldest arrived today"

    wait_days = metrics.get("time_to_triage_median_days")
    wait_hours = metrics.get("time_to_triage_median_hours")
    if isinstance(wait_days, (int, float)) and not isinstance(wait_days, bool):
        if isinstance(wait_hours, (int, float)) and not isinstance(wait_hours, bool):
            if wait_hours < 24:
                wait_value = f"{wait_hours:g} {'hour' if wait_hours == 1 else 'hours'}"
            else:
                days = round(wait_days, 1)
                wait_value = f"{days:g} {'day' if days == 1 else 'days'}"
        else:
            # Older payloads only measured whole calendar days.
            wait_value = f"{wait_days:g} {'day' if wait_days == 1 else 'days'}"
        wait_note = "from capture to first decision"
    elif wait_days is None and "time_to_triage_median_days" in metrics:
        wait_value, wait_note = "none yet", "no dated capture and decision pair"
    else:
        wait_value, wait_note = NOT_KNOWN, ""

    ever = _int(report.get("routed_ever"))
    fixed = _int(report.get("superseded_after_routing"))
    rate = report.get("supersede_rate")
    if fixed is None or ever is None:
        corrected_value, corrected_note = NOT_KNOWN, ""
    else:
        corrected_value = f"{fixed}"
        pct = f"{round(rate * 100, 1):g}% of" if isinstance(rate, (int, float)) and not isinstance(rate, bool) else "Of"
        corrected_note = f"{pct} {ever} ever put to use"

    return [
        {
            "label": "Rules in use",
            "value": str(len(live)) if live_known else NOT_KNOWN,
            "note": f"in {len(places)} {'place' if len(places) == 1 else 'places'}" if live else ("none yet" if live_known else ""),
        },
        {
            "label": "Waiting for a decision",
            "value": NOT_KNOWN if pending is None else str(pending),
            "note": waiting_note,
        },
        {"label": "Median time to decision", "value": wait_value, "note": wait_note},
        {"label": "Replaced or retired after placement", "value": corrected_value, "note": corrected_note},
    ]


def _lesson_title(row: dict) -> str:
    return _text(row.get("display_title")) or _text(row.get("title"))


def _rule_rows(report: dict) -> list[dict]:
    rows = []
    for r in _list(report.get("routed_live")):
        what, where = place_words(r.get("destination"), r.get("scope"), r.get("bucket_label") or r.get("bucket"),
                                  r.get("variant"), r.get("rules_topic"))
        seen = _int(r.get("recurrences"))  # None when the CLI sent none: "not known", never 0
        age = _int(r.get("routed_days_ago"))
        rows.append(
            {
                "id": _text(r.get("id")),
                "title": _lesson_title(r) or NO_TEXT,
                "original": _text(r.get("title")),
                "what": what,
                "where": where,
                "age": age,
                "age_words": days_in_words(age),
                "seen": seen,
                "seen_words": NOT_KNOWN if seen is None else str(seen),
            }
        )
    rows.sort(
        key=lambda x: (
            -(x["seen"] if x["seen"] is not None else -1),
            -(x["age"] if x["age"] is not None else -1),
            x["title"],
        )
    )
    return rows


def _seen_again(report: dict) -> list[dict]:
    """One row per rule, however many times it was sighted (the sightings
    arrive one row each; ``id`` groups them, as the front page does)."""
    groups: dict[str, dict] = {}
    for s in _list(report.get("recurrence_suspects")):
        rid = _text(s.get("id"))
        g = groups.setdefault(
            rid,
            {
                "id": rid,
                "title": _lesson_title(s) or NO_TEXT,
                "where": place_names.short_name(_text(s.get("bucket_label"))),
                "count": 0,
                "last": "",
                "basis": [],
            },
        )
        g["count"] += 1
        seen_at = _text(s.get("seen_at"))
        if seen_at > g["last"]:
            g["last"] = seen_at
        basis = _text(s.get("basis"))
        words = BASIS_WORDS.get(basis, basis)
        if words and words not in g["basis"]:
            g["basis"].append(words)
    ordered = sorted(groups.values(), key=lambda g: g["last"], reverse=True)  # newest first
    return sorted(ordered, key=lambda g: -g["count"])  # then most-seen first (stable)


def _followups(report: dict) -> list[dict]:
    return [
        {
            "id": _text(f.get("id")),
            "action": _text(f.get("action")),
            "unblocks_on": f.get("unblocks_on") or "",
            "routed_at": f.get("routed_at") or "",
        }
        for f in _list(report.get("open_followups"))
    ]


def _place_names(report: dict) -> list[dict]:
    return [b for b in _list(report.get("buckets"))]


def _place_label(report: dict, bucket: str) -> str:
    """A place's name in words. ``deferred`` and the context budget name a
    place by its bucket name or by the short key its name ends in; look the
    label up in ``buckets`` (an ambiguous or unknown name shows as sent)."""
    if not bucket:
        return ""
    exact = [b for b in _place_names(report) if b.get("bucket") == bucket]
    if len(exact) == 1:
        return place_names.short_name(_text(exact[0].get("label")) or bucket)
    ends = [b for b in _place_names(report) if _text(b.get("bucket")).endswith(f"-{bucket}")]
    if len(ends) == 1:
        return place_names.short_name(_text(ends[0].get("label")) or bucket)
    return place_names.short_name(bucket)


def _kind_count(key: str, n: int) -> str:
    one = KIND_WORDS.get(key, key).lower()
    return f"{n} {one if n == 1 else KIND_PLURALS.get(key, one + 's')}"


#: S-246: where a rule loads (``report --json`` ``placements`` keys, the
#: CLI's ``always_loaded.PLACEMENT_CLASSES``), in the CLI's order. An unknown
#: key shows as sent.
PLACEMENT_WORDS: dict[str, str] = {
    "always": "your CLAUDE.md (every session)",
    "rules": "path-scoped rules files",
    "project": "projects' own files",
    "hook": "warning or blocking hooks",
    "new-skill": "skills self-learn wrote",
    "skill-md": "skills it adds to",
    "reference": "reference files",
    "other": "elsewhere",
}


def _placement_parts(split: Any) -> list[str]:
    if not isinstance(split, dict):
        return []
    order = [*PLACEMENT_WORDS, *sorted(k for k in split if k not in PLACEMENT_WORDS)]
    return [f"{n} in {PLACEMENT_WORDS.get(k, k)}" for k in order
            if (n := _int(split.get(k))) is not None and n > 0]


def _recent_line(report: dict) -> str:
    """S-246: the last 30 days, as the CLI counted them: what was placed
    where, and how many rules left the always-loaded file and how."""
    recent = report.get("placements_recent")
    if not isinstance(recent, dict):
        return ""
    days = _int(recent.get("days")) or 30
    placed = _placement_parts(recent.get("placed"))
    raw_left = recent.get("left_always")
    left: dict = raw_left if isinstance(raw_left, dict) else {}
    how: list[str] = []
    raw_moved = left.get("moved")
    moved: dict = raw_moved if isinstance(raw_moved, dict) else {}
    for where, n in sorted(((k, _int(v) or 0) for k, v in moved.items()), key=lambda kv: -kv[1]):
        if n and where == "not placed yet":
            how.append(f"{n} rewritten, the new version not placed yet")
        elif n:
            how.append(f"{n} moved to {PLACEMENT_WORDS.get(where, where)}")
    for reason in ("retired", "rejected"):
        n = _int(left.get(reason))
        if n:
            how.append(f"{n} {reason}")
    total = _int(left.get("total")) or 0
    gone = f"{total} left your CLAUDE.md" + (f" ({', '.join(how)})" if how else "")
    return (f"Last {days} days: placed " + (", ".join(placed) or "none") + f"; {gone}.")


def _destinations_line(report: dict) -> str:
    # S-246: the split by where a rule loads, when the CLI sent it; a
    # bare `claude-md` count lumps three different files.
    parts = _placement_parts(report.get("placements"))
    if parts:
        return "Where they load: " + ", ".join(parts) + "."
    d = report.get("destinations")
    if not isinstance(d, dict):
        return ""
    pairs = [(str(k), _int(v)) for k, v in d.items()]
    pairs = sorted(((k, n) for k, n in pairs if n is not None), key=lambda p: -p[1])
    if not pairs:
        return ""
    return "By kind: " + ", ".join(_kind_count(k, n) for k, n in pairs) + "."


def _due_words(overdue: Any) -> str:
    n = _int(overdue)
    if n is None:
        return ""
    if n > 0:
        return f"{n} day overdue" if n == 1 else f"{n} days overdue"
    if n == 0:
        return "due today"
    return "due tomorrow" if n == -1 else f"due in {-n} days"


def _deferred_rows(report: dict, titles: dict[str, str] | None) -> list[dict]:
    """The lessons put off for later. ``deferred[]`` carries no text, so the
    route looks each lesson's own words up and passes them as *titles*; a
    lesson it could not read is shown as "A lesson" with its link."""
    titles = titles or {}
    rows = []
    for r in _list(report.get("deferred")):
        rid = _text(r.get("id"))
        overdue = _int(r.get("overdue_days"))
        rows.append(
            {
                "id": rid,
                "title": _text(titles.get(rid)) or "A lesson (its text could not be read)",
                "where": _place_label(report, _text(r.get("bucket"))),
                "until": r.get("until") or "",
                "due": _due_words(overdue),
                "overdue": (overdue or 0) > 0,
                "overdue_days": overdue,
            }
        )
    # most overdue first; a lesson with no overdue figure last
    rows.sort(key=lambda x: -(x["overdue_days"] if x["overdue_days"] is not None else -10**9))
    return rows


def _dismissed_rows(report: dict) -> list[dict]:
    titles = {_text(r.get("id")): _lesson_title(r) for r in _list(report.get("routed_live"))}
    rows = []
    for r in _list(report.get("suspects_dismissed")):
        rid = _text(r.get("id"))
        basis = _text(r.get("basis"))
        why = _text(r.get("why"))
        rows.append(
            {
                "id": rid,
                "title": titles.get(rid) or "A rule that is no longer in use",
                "linked": bool(titles.get(rid)),
                "on": r.get("dismissed_at") or "",
                "why": DISMISS_WORDS.get(why, why),
                "basis": BASIS_WORDS.get(basis, basis),
            }
        )
    rows.sort(key=lambda x: str(x["on"]), reverse=True)
    return rows


#: S-203: `report --json`'s `inactive_here` kinds, in words.
INACTIVE_KIND_WORDS = {
    "guard": "Warning hook",
    "premise probe": "Premise check",
    "skill script": "Skill script",
    "other": "Other",
}


def _inactive_here(report: dict) -> list[dict]:
    """``inactive_here``: lessons and guards inactive on this machine
    because of the operating system (S-203), read-only. A row
    whose id starts with a lesson id links to that lesson."""
    titles = {_text(r.get("id")): _lesson_title(r) for r in _list(report.get("routed_live"))}
    rows = []
    for r in _list(report.get("inactive_here")):
        ident = _text(r.get("id"))
        lesson = ident.split("/", 1)[0] if ident.startswith("lrn-") else ""
        kind = _text(r.get("kind"))
        rows.append(
            {
                "id": ident,
                "lesson": lesson,
                "title": titles.get(lesson) or ident,
                "kind": INACTIVE_KIND_WORDS.get(kind, kind),
                "reason": _text(r.get("reason")),
            }
        )
    return rows


def _reach(report: dict) -> dict | None:
    """``surface_reach``: whether a placed rule lands where the assistant
    reads it. The headline counts and the per-kind table; the per-rule rows
    stay in the CLI (they show as an entry count in the counters fold)."""
    sr = report.get("surface_reach")
    if not isinstance(sr, dict):
        return None
    by = sr.get("by_destination")
    by = by if isinstance(by, dict) else {}
    kinds = []
    for key, v in by.items():
        if not isinstance(v, dict):
            continue
        kinds.append(
            {
                "what": KIND_WORDS.get(str(key), str(key)),
                "reachable": _int(v.get("reachable")),
                "unreachable": _int(v.get("unreachable")),
                "unmeasurable": _int(v.get("unmeasurable")),
            }
        )
    return {
        "checked": _int(sr.get("checked")),
        "reachable": _int(sr.get("reachable")),
        "unreachable": _int(sr.get("unreachable")),
        "unmeasurable": _int(sr.get("unmeasurable")),
        "kinds": kinds,
    }


def _budget_rows(report: dict) -> list[dict]:
    cb = report.get("context_budget")
    budget = cb.get("budget") if isinstance(cb, dict) else None
    surfaces = budget.get("surfaces") if isinstance(budget, dict) else None
    rows = []
    for sfc in _list(surfaces):
        key = _text(sfc.get("key"))
        kind = _text(sfc.get("surface"))
        if kind == "user-claude-md":
            name = "Your instructions"
        else:
            name = _place_label(report, key) or key
        share = sfc.get("managed_share")
        rows.append(
            {
                "name": name,
                "state": STATE_WORDS.get(_text(sfc.get("state")), _text(sfc.get("state"))),
                "words": _int(sfc.get("file_words")),
                "written": _int(sfc.get("managed_words")),
                "share": f"{round(share * 100)}%" if isinstance(share, (int, float)) and not isinstance(share, bool) else "",
                "flagged": bool(sfc.get("flagged")),
            }
        )
    return rows


def _warnings(report: dict) -> list[str]:
    """One plain line for each file or place the context checks flagged
    (composition, rules that fire together, crowding, growth), so the
    counters fold's "yes" has a name beside it. The per-pair and per-entry
    rows behind these stay in the command-line report."""
    cb = report.get("context_budget")
    if not isinstance(cb, dict):
        return []
    out: list[str] = []

    def file_name(surface: str, key: str) -> str:
        return "Your instructions" if surface == "user-claude-md" else (_place_label(report, key) or key)

    comp = cb.get("composition")
    for sfc in _list(comp.get("surfaces") if isinstance(comp, dict) else None):
        if not sfc.get("flagged"):
            continue
        reasons = sfc.get("flagged_by")
        reasons = reasons if isinstance(reasons, list) else []
        why = "; ".join(FLAG_WORDS.get(str(r), str(r)) for r in reasons) or "flagged"
        out.append(f"{file_name(_text(sfc.get('surface')), _text(sfc.get('key')))}: {why}.")
    cof = (cb.get("conditional") or {}).get("rules_cofire") if isinstance(cb.get("conditional"), dict) else None
    limit = _int(cof.get("threshold_max_fanin")) if isinstance(cof, dict) else None
    for sc in _list(cof.get("scopes") if isinstance(cof, dict) else None):
        if not sc.get("crowded"):
            continue
        name = "Your instructions" if sc.get("scope") == "user" else (_place_label(report, _text(sc.get("key"))) or _text(sc.get("key")))
        fan = _int(sc.get("max_fanin"))
        out.append(
            f"{name}: many rules files are read together (up to {fan if fan is not None else 'an unknown number'} at once"
            + (f"; the limit is {limit}" if limit is not None else "")
            + ")."
        )
    crowd = cb.get("crowding")
    for sfc in _list(crowd.get("surfaces") if isinstance(crowd, dict) else None):
        if sfc.get("flagged"):
            out.append(f"{file_name(_text(sfc.get('surface')), _text(sfc.get('key')))}: some entries say nearly the same thing.")
    growth = cb.get("growth")
    if isinstance(growth, dict) and growth.get("flagged"):
        out.append("The always-on instructions grew fast this month.")
    return out


def _bucket_counts(report: dict) -> list[dict]:
    rows = []
    for b in _place_names(report):
        counts = b.get("counts")
        counts = counts if isinstance(counts, dict) else {}
        pairs = [(str(k), _int(v)) for k, v in counts.items()]
        pairs = [(k, n) for k, n in pairs if n]
        if not pairs:
            continue
        rows.append(
            {
                "name": place_names.short_name(_text(b.get("label")) or _text(b.get("bucket"))),
                "path": _text(b.get("path")),
                "total": sum(n for _k, n in pairs),
                "words": ", ".join(f"{n} {STATUS_WORDS.get(k, k)}" for k, n in sorted(pairs, key=lambda p: -p[1])),
            }
        )
    rows.sort(key=lambda r: -r["total"])
    return rows


def _reference_note(report: dict) -> str:
    rs = report.get("reference_shelf")
    if not isinstance(rs, dict):
        return ""
    total = _int(rs.get("targets_total"))
    tracked = "" if total is None else f"{total} reference files are tracked. "
    if rs.get("instrumented") is False:
        state = _text(rs.get("instrument_state"))
        why = INSTRUMENT_WORDS.get(state, state)
        return tracked + "Reads of them are not being counted yet" + (f": {why}." if why else ".")
    return tracked.strip()


def build_health(
    report: Any,
    metrics: Any,
    supply_mix: Any,
    status_buckets: Any,
    *,
    query: str = "",
    show_all: bool = False,
    titles: dict[str, str] | None = None,
) -> dict:
    """Everything ``report.html`` shows, ready to print. *report* ``None``
    (the CLI failed) gives an empty page model; the route shows the CLI's
    error above it."""
    report = report if isinstance(report, dict) else {}
    series = report.get("series") if isinstance(report.get("series"), dict) else None
    rules = _rule_rows(report)
    total = len(rules)
    q = query.strip().lower()
    if q:
        rules = [r for r in rules if q in f"{r['title']} {r['original']} {r['what']} {r['where']}".lower()]
    matched = len(rules)
    shown = rules if show_all else rules[:DEFAULT_LIMIT]
    return {
        "tiles": _tiles(report, metrics, status_buckets),
        "series": series,
        "supply_mix": supply_mix if isinstance(supply_mix, dict) else None,
        "rules": shown,
        "rules_known": isinstance(report.get("routed_live"), list),
        "rules_total": total,
        "rules_matched": matched,
        "rules_hidden": matched - len(shown),
        "query": query.strip(),
        "show_all": show_all,
        "seen_again": _seen_again(report),
        "followups": _followups(report),
        "counters": _counters(report, metrics, supply_mix),
        "has_report": bool(report),
        "limit": DEFAULT_LIMIT,
        "generated": _text(report.get("generated")),
        "destinations_line": _destinations_line(report),
        "recent_line": _recent_line(report),
        "deferred": _deferred_rows(report, titles),
        "dismissed": _dismissed_rows(report),
        "reach": _reach(report),
        "inactive_here": _inactive_here(report),
        "budget": _budget_rows(report),
        "bucket_counts": _bucket_counts(report),
        "reference_note": _reference_note(report),
        "warnings": _warnings(report),
    }


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(value) if isinstance(value, str) and len(value) == 10 else None
    except ValueError:
        return None


def health_week(series: Any, week: int) -> dict:
    """Select calendar dates from the producer's local history, newest week first."""
    received = series.get("rows") if isinstance(series, dict) else None
    by_date = {day: row for row in _list(received) if (day := _date(row.get("date"))) is not None}
    end = start = None
    rows = []
    earlier = False
    if by_date and week <= calendar_days(date.min, max(by_date)) // 7:
        end = max(by_date) - timedelta(days=7 * week)
        start = end - timedelta(days=min(6, calendar_days(date.min, end)))
        earlier = min(by_date) < start
        rows = [by_date[day] for day in sorted(by_date) if start <= day <= end]
    return {
        "week": week,
        "caption": (
            f"{calendar_words(str(start))} – {calendar_words(str(end))}" if start is not None and end is not None and rows else ""
        ),
        "earlier": earlier,
        "known": isinstance(received, list) and (not received or bool(by_date)),
        "rows": rows,
        "nightly": False,
        "end": end.isoformat() if end else None,
    }


def apply_nightly_week(window: dict, nights: dict) -> None:
    """Use a complete seven-date directory with at least one measured run.
    Unmeasured days stay unknown in both the chart and its exact table."""
    rows = _list(nights.get("rows"))
    end = date.fromisoformat(window["end"])
    expected = [(end - timedelta(days=i)).isoformat() for i in reversed(range(7))]
    if [r.get("date") for r in rows] != expected:
        return
    projected = [{"date": r["date"], "decided": r.get("outcomes") if r.get("state") == "recorded" else None}
                 for r in rows]
    if any(isinstance(r["decided"], dict) for r in projected):
        window.update(rows=projected, nightly=True)


_WARNING_TARGETS = {"budget": "word-limits", "budgets": "word-limits", "checks": "checks", "jobs": "jobs"}


def health_snapshot(data: Any, fallback: dict) -> dict:
    """Project optional health-detail fields. Older reads still supply the dated ledger snapshot."""
    data = data if isinstance(data, dict) else {}
    warnings = []
    for row in _list(data.get("warnings")):
        kind = _text(row.get("kind"))
        target = _text(row.get("target")).lstrip("#")
        target = target if target in _WARNING_TARGETS.values() else _WARNING_TARGETS.get(kind, "")
        if target:
            warnings.append({"target": target, "count": _int(row.get("count"))})
    if not isinstance(data.get("warnings"), list) and fallback["warnings"]:
        warnings.append({"target": "word-limits", "count": len(fallback["warnings"])})
    return {
        "as_of": _text(data.get("as_of")) or fallback["generated"],
        "budgets": _list(data.get("budgets")) if isinstance(data.get("budgets"), list) else None,
        "jobs": _list(data.get("jobs")) if isinstance(data.get("jobs"), list) else None,
        "checks": data.get("checks") if isinstance(data.get("checks"), dict) else None,
        "warnings": warnings,
    }
