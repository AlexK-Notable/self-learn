"""What the agent at the cited line had already been shown."""

from .. import rule_evidence


def judge(home, piece, record, at) -> tuple[str, bool]:
    seen = rule_evidence.delivered(home, piece.source, piece.session, record.id, at)
    destination = (record.routing or {}).get("destination")
    inventory = None if seen is None else {record.id} if seen else set()
    return rule_evidence.lesson_presence(inventory, record.id, destination), seen is False and destination == "hook"
