"""Display-title rules shared by storage, title jobs and host projections."""

from __future__ import annotations

import hashlib
import json
import re
from typing import TYPE_CHECKING

from .primitives.text import HEADING_RE
from .scan import scan

if TYPE_CHECKING:
    from .records import Record

MAX_LENGTH = 160
ORIGINS = ("model", "owner")


def title_error(value: object, *, model: bool = False) -> str | None:
    if (not isinstance(value, str) or not value.strip() or len(value) > MAX_LENGTH
            or not value.isprintable()):
        return f"Enter a title on one line, up to {MAX_LENGTH} characters."
    if any(not part.strip() for part in value.split("`")[1::2]) or value.count("`") % 2:
        return "Use one pair of backticks around each literal."
    if scan(value):
        return "The title matched the secret scan."
    if model:
        # A multiword code span counts as one literal.
        words = re.findall(r"`[^`]+`|[^\s`]+", value)
        prose = " ".join(value.split("`")[::2])
        if (not 3 <= len(words) <= 8 or not re.match(r"[^\W\d_]|`", value)
                or re.match(r"When\b|Title\s*:", value, re.IGNORECASE)
                or value.endswith(".") or any(c in prose for c in '"“”‘*')
                or re.search(r"(?:^|\s)'[^']+'(?:\s|$)", prose)
                or any(not any(c.isalnum() for c in word) for word in words)):
            return "Write a three-to-eight-word phrase without quotes, a final period, or a When clause."
    return None


def source_fields(record: Record) -> dict[str, str | None]:
    headings = list(HEADING_RE.finditer(record.body))
    want = {"Trigger", "Instruction"} if record.type == "behavior" else {"Fact"}
    result = {"type": record.type, "kind": record.kind, "scope": record.scope}
    for i, heading in enumerate(headings):
        if heading[1] in want:
            end = headings[i + 1].start() if i + 1 < len(headings) else len(record.body)
            result[heading[1]] = record.body[heading.end():end].strip()
    return result


def source_digest(record: Record) -> str:
    encoded = json.dumps(source_fields(record), ensure_ascii=False, sort_keys=True)
    # A 160-bit prefix is plenty for a staleness check and fits under
    # the ledger's secret scanner's 48-hex threshold for full files.
    return hashlib.sha256(encoded.encode()).hexdigest()[:40]


def fallback_title(body: str) -> str:
    headings = list(HEADING_RE.finditer(body))
    for i, heading in enumerate(headings):
        if heading[1] not in ("Trigger", "Fact"):
            continue
        end = headings[i + 1].start() if i + 1 < len(headings) else len(body)
        wording = body[heading.end():end].strip().splitlines()
        if wording:
            line = wording[0].strip()
            if len(line) <= 120:
                return line
            end = 0
            for word in re.finditer(r"(?:`[^`]+`|[^\s`]|`)+", line):
                if word.end() >= 120:
                    break
                end = word.end()
            return line[:end] + "…" if end else "Original wording"
    return ""


def resolve_title(record: Record) -> dict[str, str | int]:
    """Display-ready projection. A stale model title keeps its revision for CAS."""
    title = record.display_title
    return {
        "display_title": title or fallback_title(record.body),
        "title_revision": record.title_revision,
        "title_origin": (record.title_origin or "fallback") if title else "fallback",
    }
