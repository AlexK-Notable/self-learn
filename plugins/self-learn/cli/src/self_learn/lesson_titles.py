"""Display-title rules shared by storage, title jobs and host projections."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .primitives.text import HEADING_RE
from .scan import scan

if TYPE_CHECKING:
    from .records import Record

MAX_LENGTH = 160
MAX_WORDS = 10
CONNECTORS = {"-", "–", "—", "&"}
ORIGINS = ("model", "owner")


@dataclass(frozen=True)
class Rejection:
    rule: str
    feedback: str


def title_rejection(value: object, *, model: bool = False) -> Rejection | None:
    if not isinstance(value, str) or not value.strip():
        return Rejection("empty-title", "Supply a nonempty title.")
    if len(value.splitlines()) > 1:
        return Rejection("multiple-lines", f"You wrote {len(value.splitlines())} lines. Write one title line.")
    if len(value) > MAX_LENGTH:
        return Rejection("character-count", f"You wrote {len(value)} characters. Use at most {MAX_LENGTH}.")
    if not value.isprintable():
        return Rejection("control-character", "Use printable characters on one line.")
    if any(not part.strip() for part in value.split("`")[1::2]) or value.count("`") % 2:
        return Rejection("backticks", "Use one pair of backticks around each literal.")
    if scan(value):
        return Rejection("secret-scan", "The title matched the secret scan. Omit sensitive material.")
    if model:
        # A multiword code span counts as one literal.
        words = re.findall(r"`[^`]+`|[^\s`]+", value)
        prose = " ".join(value.split("`")[::2])
        count = sum(word not in CONNECTORS for word in words)
        if not 3 <= count <= MAX_WORDS:
            return Rejection("word-count", f"You wrote {count} words. Write 3 to {MAX_WORDS}.")
        if re.match(r"When\b", value, re.IGNORECASE):
            return Rejection("when-clause", "Start directly with the subject or action. Omit the When clause.")
        if re.match(r"Title\s*:", value, re.IGNORECASE):
            return Rejection("title-label", "Omit the leading title label.")
        if value.endswith("."):
            return Rejection("final-period", "Omit the final period.")
        if any(c in prose for c in '"“”‘*') or re.search(r"(?:^|\s)'[^']+'(?:\s|$)", prose):
            return Rejection("quoted-title", "Use plain words without quotation marks or markdown emphasis.")
        if not re.match(r"[^\W\d_]|`", value):
            return Rejection("title-start", "Begin with a letter or a backticked literal.")
        for index, word in enumerate(words):
            if any(c.isalnum() for c in word):
                continue
            if (word in CONNECTORS and 0 < index < len(words) - 1
                    and words[index - 1] not in CONNECTORS and words[index + 1] not in CONNECTORS):
                continue
            return Rejection("symbol-word", "Only a single dash or ampersand may stand between words.")
    return None


def model_title(value: object) -> str | Rejection:
    """Repair a model's presentation before validating the complete first nonempty line."""
    if not isinstance(value, str):
        return Rejection("empty-title", "Supply a nonempty title.")
    lines = [line.strip(" ") for line in value.splitlines() if line.strip()]
    title = lines[0] if lines else ""
    # A label, quotes and a period may wrap each other in either order.
    # Remove each at most once, so an ellipsis or doubled label stays invalid.
    quotes = {'"': '"', "'": "'", "“": "”", "‘": "’"}
    label_removed = period_removed = quotes_removed = False
    while title:
        if not label_removed and (label := re.match(r"Title\s*:\s*", title, re.IGNORECASE)):
            title = title[label.end():]
            label_removed = True
        elif not period_removed and title.endswith("."):
            title = title[:-1].rstrip(" ")
            period_removed = True
        elif not quotes_removed and len(title) > 1 and quotes.get(title[0]) == title[-1]:
            title = title[1:-1].strip(" ")
            quotes_removed = True
        else:
            break
    rejection = title_rejection(title, model=True)
    if rejection and len(lines) > 1:
        return Rejection("multiple-lines", f"You wrote {len(lines)} nonempty lines. "
                         f"The first line also failed: {rejection.feedback}")
    return rejection or title


def title_error(value: object, *, model: bool = False) -> str | None:
    rejection = title_rejection(value, model=model)
    return rejection.feedback if rejection else None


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
