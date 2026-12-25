"""Replay ready findings through the miner's durable spool."""

from .. import miner, telemetry, transcript_lines


def _seen(home, events, lessons):
    origins, moments = set(), set()
    index = miner._OriginIndex(home)
    for event in events:
        lesson = event.get("record")
        if event.get("kind") != "fire" or not isinstance(lesson, str) or lesson not in lessons:
            continue
        if isinstance(event.get("origin"), str):
            origins.add((lesson, event["origin"]))
            origins.add((lesson, index.event(event, legacy_only=True)))
        if isinstance(event.get("moment"), str) and event["moment"]:
            moments.add((lesson, event["moment"]))
    return origins, moments


def run(home, store, now) -> int:
    # Serialize competing landers, but never hold the ledger lock across
    # spool writes. Read spool first: a concurrent flush moves only forward.
    with store.db:
        store.db.execute("BEGIN IMMEDIATE")
        ready = store.occasions(status="ready")
        if not ready:
            return 0
        lessons = {row.lesson for row in ready}
        events = telemetry.read_spooled(("fire",), strict=True)
        events.extend(telemetry.read_events(home, strict=True))
        origins, moments = _seen(home, events, lessons)
        places = {piece_id: (session, agent) for piece_id, session, agent in store.db.execute(
            "SELECT piece_id,session,agent FROM occasions WHERE status='ready'")}
        count = 0
        pending = []
        for row in ready:
            session, agent = places[row.piece_id]
            try:
                found = miner._find_record_path(home, row.lesson)
            except miner._LandingHeld:
                continue  # Retry just this ready row after the lesson is repaired.
            if not found or found[0].status != "routed":
                store.db.execute("UPDATE occasions SET status='refuted' WHERE lesson=? AND piece_id=?",
                                 (row.lesson, row.piece_id))
                continue
            origin = miner._ref_origin(dict(session=session, subagent_file=agent, line=row.line))
            key = (row.lesson, origin)
            moment = (row.lesson, row.uuid)
            if key not in origins and moment not in moments:
                try:
                    miner._spool_output(
                        "fire", now=now, record=row.lesson, origin=origin, moment=row.uuid,
                        line_format=transcript_lines.FORMAT, presence=row.presence,
                        result=row.result, found_by=row.found_by,
                        checked=row.checked, hook_silent=row.hook_silent, occurred_at=row.at,
                    )
                except telemetry.TelemetryError:
                    # No event can be made of it, today or later. Drop it alone.
                    store.db.execute("UPDATE occasions SET status='refuted' WHERE lesson=? AND piece_id=?",
                                     (row.lesson, row.piece_id))
                    continue
                origins.add(key)
                if row.uuid:
                    moments.add(moment)
                count += 1
            pending.append((row, key, moment))
        if pending:
            telemetry.flush(home)
            # A deferred or refused flush is not an acknowledgement. After
            # any crash replay against both planes, even with zero new fires.
            tracked, times = _seen(home, telemetry.read_events(home, strict=True), lessons)
            for row, key, moment in pending:
                if key in tracked or moment in times:
                    store.db.execute("UPDATE occasions SET status='landed' WHERE lesson=? AND piece_id=?",
                                     (row.lesson, row.piece_id))
        return count
