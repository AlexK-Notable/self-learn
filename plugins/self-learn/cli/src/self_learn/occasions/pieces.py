"""Cut settled, redacted work once, keeping physical transcript positions."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat as filemode
from dataclasses import astuple, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import miner, provenance, refs, rule_evidence, skill_loads, transcript_lines
from ..mining import contract, discovery, sources, spine, tools
from ..primitives import chrono, names

_SETTLE_SECONDS = 15 * 60
_PIECE_TARGET = 3600
_PIECE_LIMIT = 5000
_RESULT_ROOM = 1024  # a 1,000-character row plus its line number and separator
_SURROGATE = re.compile(r"[\ud800-\udfff]")
#: What Claude Code writes. Anything else in its place could be anybody's words.
_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


@dataclass(frozen=True)
class Piece:
    id: str
    source: str
    path: str
    session: str
    agent: str | None
    kind: str
    start: int
    end: int
    at: str
    cwd: str | None
    text: str
    #: Line to time, UUID (or null) and, for new pieces, the original
    #: entry's digest. Redaction rules may change before a second look.
    moments: str = "{}"

    def moment(self, line: int) -> tuple[str, str | None] | None:
        found = json.loads(self.moments).get(str(line))
        return None if found is None else (found[0], found[1])


def _text(entry, typed, *, whole=False, tool_limit=2000, include_settings=True):
    def show(text, limit):
        return tools.display(text) if whole else tools.clip(text, limit)

    if entry["type"] == "attachment":
        words = tools.raw(entry).strip()
        return "USER " + show(words, 900) if typed and words else ""
    parts = []
    row_limit = 1000
    for block in tools.blocks(entry):
        kind = block.get("type")
        if kind == "tool_use":
            inputs = block.get("input")
            values = tools.strings(inputs)
            if include_settings and isinstance(inputs, dict):
                settings = [f"{name}={json.dumps(value)}" for name, value in inputs.items()
                            if isinstance(value, (bool, int, float))]
                if settings:
                    values.append("[" + " ".join(settings) + "]")
            text = " ".join(values)
            parts.append(show(f"TOOL {block.get('name')} {text}", tool_limit))
            row_limit = max(row_limit, tool_limit)
        elif kind == "tool_result":
            text = refs._result_text(block)
            parts.append("FAILED " + show(text, 500) if block.get("is_error")
                         else "RESULT " + (tools.display(text) if whole else tools.edges(text, 150)))
        elif kind == "text":
            label = "AGENT" if entry["type"] == "assistant" else "USER" if typed else "BRIEF"
            parts.append(label + " " + show(str(block.get("text", "")), 900))
    return show(" ".join(parts), row_limit)


def _legacy_match(entry, typed, saved, whole):
    # Older caches have only excerpts, including calls cut at 700. A
    # new redaction can change how much fits on either side of a cut.
    def visible(text):
        return re.sub(r"\[redacted:[^\]]+\]", "[redacted]", _SURROGATE.sub("�", text))

    current = visible(tools.display(saved))
    head, cut, tail = current.partition(" ⋯ ")
    # Recreate the old call before clipping. A suffix changes where the cut falls.
    for include_settings in (True, False):
        for cap in (2000, 700):
            excerpt = _text(entry, typed, tool_limit=cap, include_settings=include_settings)
            if visible(excerpt) == current:
                return True
        if cut:
            full = visible(whole if include_settings else _text(entry, typed, whole=True, include_settings=False))
            if full.startswith(head) and full.endswith(tail):
                return True
    return False


def whole_rows(home, db, piece) -> dict[int, str | None]:
    """Expand only original rows. Missing rows are final. None means a
    legacy redaction prevents verification, so a citation must wait."""
    path = Path(piece.path)
    keys = {key for key, in db.execute("SELECT uuid FROM moments WHERE piece_id=?", (piece.id,))}
    saved = {int(line[1:].split(" ", 1)[0]): line.split(" ", 1)[1] for line in piece.text.split("\n")}
    moments = json.loads(piece.moments)
    rows = {}
    try:
        if not discovery.ordinary_below(miner.transcripts_root(home), path):
            # A link or a parent we could not inspect. Never follow it.
            raise OSError("Cannot verify transcript path")
        for n, raw in enumerate(transcript_lines.iter_file(path, end=piece.end, errors="replace"), 1):
            if n not in saved:
                continue
            entry = refs._entry(raw)
            moment = moments.get(str(n))
            if not entry or not moment or spine.epoch(entry.get("timestamp")) != spine.epoch(moment[0]):
                continue
            if _key(entry, piece.source, n) not in keys:
                continue
            if len(moment) > 2 and _digest(entry) != moment[2]:
                continue
            typed = saved[n].startswith("USER ")
            whole = _SURROGATE.sub("�", _text(entry, typed, whole=True))
            if len(moment) > 2 or _legacy_match(entry, typed, saved[n], whole):
                rows[n] = whole
            elif "[redacted:" in saved[n] or "[redacted:" in whole:
                rows[n] = None
    except FileNotFoundError:
        return {}
    return rows


def _key(entry, source, n):
    uid = miner._ref_uuid(entry)
    return uid if uid and not _SURROGATE.search(uid) else _digest([source, n, entry])


def _digest(value):
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()


def _read(path):
    """The rows and the stat they were read at, tried once more when the file
    grew meanwhile; no rows when it grew again."""
    stat = path.stat()
    for _ in range(2):
        with path.open("rb") as stream:
            lines = transcript_lines.split(stream.read().decode("utf-8", "replace"), complete=True)
        after = path.stat()
        if provenance._stat_fingerprint(after) == provenance._stat_fingerprint(stat):
            return lines, stat
        stat = after
    return None, stat


def _cut(db, path, session, agent, source, entries, sent, settled, now):
    cutoff, until = (now - timedelta(days=30)).timestamp(), now.timestamp()
    # Who sent what was written after this run began may not be known yet.
    entries = [None if e and (spine.epoch(e.get("timestamp")) or 0) > until else e for e in entries]
    clicks: dict[int, tuple[str, ...]] = {}
    turns = {} if agent else contract.typed_turns(entries, sent, clicks=clicks)
    kind = "subagent"
    if agent is None:
        if not sent.complete and any(e and refs.needs_sender_retry(e, sent) for e in entries):
            return None
        log = spine.Session(path, session, path.parent.name, (), tuple(entries))
        reason = spine.skip_reason(log, 1, len(entries), sent=sent)
        kind = "worker" if reason in ("no-marker", "no-typed-turns") else "typed"
        # A human queued_command carries its marker inside the attachment.
        if kind == "worker" and any(
            e and e.get("type") == "attachment" and refs.role_of(e, sent=sent) == "user" and tools.raw(e).strip()
            for e in entries
        ):
            kind = "typed"
        if kind == "typed":
            # A first human turn on resume brings earlier skipped work due.
            db.execute("""UPDATE pieces SET kind='typed', state=CASE WHEN state='skipped' THEN 'new' ELSE state END
                WHERE source=? AND kind='worker'""", (source,))

    # A fork can end halfway through an old piece. Split on the boundary
    # between copied and fresh rows, even when neither fills a whole piece.
    lines, keys, moments = [], [], {}
    copied = False
    size = added = 0
    cwd = None

    def flush():
        nonlocal added, size
        if not lines:
            return
        key = _digest([source, keys])
        piece = Piece(key, source, str(path), session, agent, kind, start, end, last, place, "\n".join(lines),
                      json.dumps(moments))
        db.execute("INSERT INTO pieces VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (*astuple(piece), "duplicate" if copied else "new", chrono.now_iso(now)))
        db.executemany("INSERT INTO moments VALUES (?,?,?)", ((uid, source, key) for uid in keys))
        added += int(not copied)
        lines.clear()
        keys.clear()
        moments.clear()
        size = 0

    for n, entry in enumerate(entries, 1):
        if not entry:
            continue
        if isinstance(entry.get("cwd"), str):
            cwd = _SURROGATE.sub("�", entry["cwd"])
        if entry.get("type") != "attachment" and (
            entry.get("type") not in ("user", "assistant") or entry.get("isMeta")
        ):
            continue
        stamp = entry.get("timestamp")
        when = spine.epoch(stamp)
        if when is None or when < cutoff:
            continue
        typed = n in turns
        if entry["type"] == "attachment" and not typed:
            continue
        uid = _key(entry, source, n)
        seen = {r[0] for r in db.execute("SELECT source FROM moments WHERE uuid=?", (uid,))}
        if source in seen or uid in keys:
            flush()
            continue
        if typed and refs.role_of(entry, sent=sent) == "tool_result":
            shown = "USER " + tools.clip(" ".join(turns[n]), 900)
            if contract.refusal_words(entry, sent):
                shown += " · REFUSED"
        else:
            shown = _text(entry, typed)
        if n in clicks:
            shown += " · CLICKED " + tools.clip(", ".join(clicks[n]), 900)
        text = _SURROGATE.sub("�", shown)
        if not text:
            continue
        line = f"L{n} {text}"
        # Leave room for a result when placing its call. A result can
        # carry a nearly full piece past the target, up to the hard limit.
        blocks = [b.get("type") for b in tools.blocks(entry)]
        reserve = _RESULT_ROOM if "tool_use" in blocks else 0
        full = size >= _PIECE_TARGET and "tool_result" not in blocks
        if lines and (typed or copied != bool(seen) or full or size + len(line) + reserve > _PIECE_LIMIT):
            flush()
        if not lines:
            start, copied = n, bool(seen)
        lines.append(line)
        keys.append(uid)
        moments[n] = (datetime.fromtimestamp(when, timezone.utc).isoformat(), uid if _UUID.fullmatch(uid) else None,
                      _digest(entry))
        size += len(line) + 1
        end, last, place = n, stamp, cwd
    if settled:
        flush()
    return added


def _own_work(cwd):
    # Before recognizable openings, these jobs already used private work
    # folders. Scheduled jobs can have their own cache root. One-turn
    # calls sent through an account run in "accounts", and a trial's
    # prompt there has no opening to recognize.
    tail = Path(cwd or "").parts[-4:]
    return (len(tail) == 4 and tail[0] == "self-learn" and re.fullmatch(r"home-[0-9a-f]{8}", tail[1])
            and tail[2] in ("lesson-titles", "portrait", "occasions", "accounts") and tail[3] == "work")


def own_sessions(store):
    """Sessions already cut before their openings were recognized. Only
    the first main piece may supply an opening, never a later quotation."""
    own = set()
    for session, cwd, text, _ in store.db.execute("""
            SELECT session,cwd,substr(text,1,512),min(start) FROM pieces
            WHERE agent IS NULL GROUP BY session"""):
        opening = re.match(r"^L[0-9]+ (?:USER|BRIEF) (.*)", text)
        if _own_work(cwd) or (opening and miner._is_self_prompt(opening[1])):
            own.add(session)
    return own


def _exclude(db, sessions):
    # A new skip entry also applies to yesterday's queued work.
    arg = (json.dumps(list(sessions)),)
    where = "session IN (SELECT value FROM json_each(?))"
    ids = "SELECT id FROM pieces WHERE " + where
    for table, column in (("moments", "piece_id"), ("search_hits", "piece_id"), ("vectors", "id")):
        db.execute(f"DELETE FROM {table} WHERE {column} IN ({ids})", arg)
    for table in ("occasions", "pieces", "files"):
        db.execute(f"DELETE FROM {table} WHERE {where}", arg)


def remove_own(store):
    """Remove old work and its search completions in one transaction.
    A saved judge answer lists all candidate pieces together, without
    saying which lessons were paired with the rejected ones."""
    sessions = own_sessions(store)
    if not sessions:
        return
    db = store.db
    with db:
        ids = {key for key, in db.execute("SELECT id FROM pieces WHERE session IN (SELECT value FROM json_each(?))",
                                         (json.dumps(list(sessions)),))}
        again = set()
        for saved in store.answers():
            answer = saved["answer"]
            if answer.get("part") != "search" or ids.isdisjoint(saved["piece_ids"]):
                continue
            keep = [key for key in saved["piece_ids"] if key not in ids]
            answer["hits"] = [hit for hit in answer.get("hits", []) if hit["piece_id"] not in ids]
            for row in answer.pop("finished", []):
                # A later clean search already repaired this lesson.
                rid = row["lesson"]
                if not db.execute("SELECT 1 FROM searches WHERE lesson=? AND julianday(at)>julianday(?)",
                                  (rid, row["at"])).fetchone():
                    again.add(rid)
            db.execute("UPDATE answers SET piece_ids=?, answer=? WHERE call=?",
                       (json.dumps(keep), json.dumps(answer), saved["call"]))
        if again:
            db.executemany("DELETE FROM searches WHERE lesson=?", ((rid,) for rid in again))
            db.executemany("INSERT OR REPLACE INTO meta VALUES (?, '1')", (("search-again:" + rid,) for rid in again))
            db.execute("DELETE FROM meta WHERE key='search_attempt'")
        _exclude(db, sessions)


def refresh(home, store, now) -> int:
    """Return newly due pieces. Only changed files and newly quiet tails
    need parsing. Keep cut work if its source disappears or shrinks."""
    remove_own(store)
    root = miner.transcripts_root(home)
    db = store.db
    files = {s: (stamp, settled, own) for s, stamp, settled, own in
             db.execute("SELECT source,stamp,settled,own FROM files")}
    own_sessions = {s for (s,) in db.execute("SELECT session FROM files WHERE own")}
    skipped = set(miner.skip_sessions(home))
    headers = miner._headers_fingerprint()

    def stamped(stat):
        """Its stamp, and whether nobody has written to it for a while."""
        return str((headers, provenance._stat_fingerprint(stat))), now.timestamp() - stat.st_mtime >= _SETTLE_SECONDS

    tolerated = sources.tolerated(names.home_cache(home) / "miner")
    held = 0
    changed = []
    with db:
        if skipped:
            _exclude(db, skipped)
        for path, session, sub in skill_loads._transcript_files(root):
            if session in skipped or (sub and session in own_sessions) or not skill_loads._SESSION_RE.fullmatch(session):
                continue
            if not discovery.ordinary_below(root, path):
                continue
            source = rule_evidence.source_key(path)
            try:
                stat = path.stat()
                if not filemode.S_ISREG(stat.st_mode):
                    continue
                stamp, settled = stamped(stat)
                old = files.get(source)
                if old and old[0] == stamp and (old[1] or not settled):
                    if old[2]:
                        skipped.add(session)
                    continue
                if not sub and skill_loads._is_self_session(path):
                    skipped.add(session)
                    _exclude(db, [session])
                    db.execute("INSERT INTO files VALUES (?,?,?,?,1)", (source, session, stamp, True))
                    continue
                agent = Path(*path.relative_to(root).parts[2:]).as_posix() if sub else None
                changed.append((path, session, agent, source))
            except FileNotFoundError:
                continue
            except OSError:
                held += int(str(path) not in tolerated)
    if not changed:
        if held or store.meta("held_files") not in (None, "0"):
            store.set_meta("held_files", str(held))
        return 0
    with provenance.saving():
        sent = refs.sent_index([root])
    sent.tolerate(tolerated)
    added = 0
    with db:
        for path, session, agent, source in changed:
            if session in skipped:
                continue
            try:
                lines, stat = _read(path)
                stamp, settled = stamped(stat)
                if lines is None:
                    # One still being written waits, like any unfinished tail.
                    held += int(settled and str(path) not in tolerated)
                    continue
                if os.name == "nt" and not discovery.proof(lines, session)[0]:
                    continue
                entries = [refs._entry(line) for line in lines]
                folder = next((e["cwd"] for e in entries if e and isinstance(e.get("cwd"), str)), None)
                if not agent and _own_work(folder):
                    skipped.add(session)
                    _exclude(db, [session])
                    db.execute("INSERT INTO files VALUES (?,?,?,?,1)", (source, session, stamp, True))
                    continue
                count = _cut(db, path, session, agent, source, entries, sent, settled, now)
            except FileNotFoundError:
                continue
            except (OSError, RecursionError):
                held += int(str(path) not in tolerated)
                continue
            if count is None:
                # Sender evidence is missing elsewhere. The held session
                # can itself be a previously tolerated, now readable file.
                held += 1
            else:
                db.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?,0)", (source, session, stamp, settled))
                added += count
        db.execute("INSERT OR REPLACE INTO meta VALUES ('held_files', ?)", (str(held),))
    return added
