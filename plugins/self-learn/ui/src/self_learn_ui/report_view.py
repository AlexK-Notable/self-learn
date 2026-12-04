"""Present the host's weekly report, preserving its wording and folding machine text."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import markupsafe
from markdown_it import MarkdownIt

from .rendering import render_markdown

__all__ = ["build", "fold_machine_text", "split_sections"]

_ID = r"(?:case|lrn|stmt|um|op|sc|grant|obs|q)-[0-9a-z][0-9a-z-]*(?:@r\d+)?"
#: Three or more ids in a row, separated by commas (an "and" allowed).
_ID_RUN_RE = re.compile(rf"\b{_ID}(?:,\s*(?:and\s+)?{_ID}){{2,}}")
_ID_ONE_RE = re.compile(rf"\b{_ID}")
#: An absolute path (shown with ``~`` for the home directory).
_PATH_RE = re.compile(r"(?<![\w/~.&;])/(?:home|root|etc|usr|var|tmp|opt)(?:/[^\s<,;()'\"&]+)+")
#: A full SHA-1 or SHA-256 (short commit ids stay: a person can quote them).
_HASH_RE = re.compile(r"\b(?:[0-9a-f]{64}|[0-9a-f]{40})\b")
_TAG_RE = re.compile(r"(<[^>]+>)")
_NOUNS = {"case": "cases", "lrn": "lessons", "stmt": "of your statements", "sc": "skill ideas"}
_QUESTIONS = "Questions for you"
#: Humane UI lane 5: the overseer's own optional summary, drawn in the
#: "In short" box (``summary_view``), never again in the body.
_IN_SHORT = "In short"


def _home_prefix() -> str:
    return str(Path.home())


def _display_path(path: str) -> str:
    home = _home_prefix()
    if home and home != "/" and (path == home or path.startswith(home + "/")):
        return "~" + path[len(home):]
    return path


def _json_spans(text: str) -> list[tuple[int, int]]:
    """``(start, end)`` of each balanced ``{&quot;…}`` in escaped text."""
    spans: list[tuple[int, int]] = []
    start = text.find("{&quot;")
    while start != -1:
        depth, i = 0, start
        while i < len(text):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    spans.append((start, i + 1))
                    break
            i += 1
        else:
            break
        start = text.find("{&quot;", spans[-1][1])
    return spans


_KIND_WORDS = {"ids": "ids", "path": "paths", "hash": "hashes", "json": "settings entries"}


def _token(words: str, original: str, kind: str, seen: set[str]) -> str:
    """A short placeholder for machine text, the original in its tooltip;
    *seen* collects the kinds a bullet replaced, for its fold's summary."""
    seen.add(kind)
    return (f'<span class="rv-token" data-fold="{kind}" title="{original}">'
            f"{words}</span>")


def _fold_text(text: str, seen: set[str]) -> str:
    """One escaped text node with placeholders standing in for its machine text."""
    chunks: list[tuple[bool, str]] = []
    cursor = 0
    for start, end in _json_spans(text):
        chunks.append((False, text[cursor:start]))
        chunks.append((True, _token("a settings entry", text[start:end], "json", seen)))
        cursor = end
    chunks.append((False, text[cursor:]))
    pieces: list[str] = []
    for done, piece in chunks:
        if done:
            pieces.append(piece)
            continue

        def ids(match: re.Match[str]) -> str:
            found = _ID_ONE_RE.findall(match.group(0))
            prefixes = {i.split("-", 1)[0] for i in found}
            noun = _NOUNS.get(prefixes.pop(), "ids") if len(prefixes) == 1 else "ids"
            return _token(f"the {len(found)} {noun}", match.group(0), "ids", seen)

        # Each pass replaces text outside the placeholders the passes before
        # it made, never inside one's title (gate r1 MINOR 4: a path holding
        # a full hash put a <span> inside the path's title attribute).
        piece = _outside_tokens(piece, lambda t: _ID_RUN_RE.sub(ids, t))
        piece = _outside_tokens(piece, lambda t: _PATH_RE.sub(lambda m: _token(
            "a path", str(markupsafe.escape(_display_path(m.group(0)))), "path", seen), t))
        piece = _outside_tokens(piece, lambda t: _HASH_RE.sub(
            lambda m: _token("a hash", m.group(0), "hash", seen), t))
        pieces.append(piece)
    return "".join(pieces)


_TOKEN_SPLIT_RE = re.compile(r'(<span class="rv-token"[^>]*>[^<]*</span>)')


def _outside_tokens(text: str, sub: Any) -> str:
    """*sub* applied to the parts of *text* that are not placeholders."""
    return "".join(part if part.startswith('<span class="rv-token"') else sub(part)
                   for part in _TOKEN_SPLIT_RE.split(text))


def _fold_summary(kinds: set[str]) -> str:
    words = [_KIND_WORDS[k] for k in ("ids", "path", "hash", "json") if k in kinds]
    joined = words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]
    return f"Show the {joined} in full"


def fold_machine_text(html: str) -> str:
    """*html* (markdown-it's escaped output) with the machine text inside
    list items folded: each run of three or more ids, absolute path, full
    hash or JSON object reads as a short placeholder ("the 35 cases", "a
    path"), and the bullet ends with one fold holding its original text.
    Text in ``code`` or ``pre`` and text in a paragraph are left alone."""
    parts = _TAG_RE.split(html)
    out: list[str] = []
    in_code = in_p = 0
    # One entry per open <li>: its original HTML and the kinds it replaced.
    stack: list[tuple[list[str], set[str]]] = []
    for part in parts:
        if part.startswith("<"):
            name = re.match(r"</?([a-zA-Z0-9]+)", part)
            tag = name.group(1).lower() if name else ""
            closing = part.startswith("</")
            step = -1 if closing else 1
            if tag in ("code", "pre"):
                in_code = max(0, in_code + step)
            elif tag == "p":
                in_p = max(0, in_p + step)
            if tag == "li" and closing and stack:
                original, kinds = stack.pop()
                if kinds:
                    out.append(f'<details class="rv-fold"><summary>{_fold_summary(kinds)}'
                               f'</summary><div class="rv-fold-body">{"".join(original)}</div></details>')
                for entry in stack:
                    entry[0].append("".join(original) + part)
                out.append(part)
                continue
            for entry in stack:
                entry[0].append(part)
            if tag == "li" and not closing:
                stack.append(([], set()))
            out.append(part)
            continue
        for entry in stack:
            entry[0].append(part)
        if stack and not in_code and not in_p:
            out.append(_fold_text(part, stack[-1][1]))
        else:
            out.append(part)
    return "".join(out)


def split_sections(text: str) -> tuple[str, list[tuple[str, str]]]:
    """``(preamble, [(heading, body), …])`` by the report's ``## `` headings."""
    lines = text.splitlines()
    heads = [t.map[0] for t in MarkdownIt().parse(text)
             if t.type == "heading_open" and t.tag == "h2" and t.level == 0 and t.map
             and lines[t.map[0]].startswith("## ")]
    bounds = [*heads, len(lines)]
    return "\n".join(lines[:bounds[0]]), [
        (lines[start][3:].strip(), "\n".join(lines[start + 1:end]).strip())
        for start, end in zip(heads, bounds[1:])]


def _top_bullets(body: str) -> int:
    return sum(1 for line in body.splitlines() if re.match(r"^[-*+]\s", line))


def _says_none(body: str) -> bool:
    words = re.sub(r"[-*+\s.]+", " ", body).strip().lower()
    return words in ("", "none", "no questions", "none this week")


_QUESTION_LINE_RE = re.compile(r"^[-*+]\s+(?P<id>q-[a-z0-9-]+|um-[0-9a-z]+@r\d+):\s*(?P<text>.*)$")


SECTION_NAMES = {
    _QUESTIONS: "Your questions",
    "Examined": "What was re-checked",
    "Decided in the user's stead": "What it decided for you",
    "Hooks": "Changes to hooks",
    "User model": "What it learned about you",
    "Hand steps this week": "What needed a manual step",
    "Catalogue health": "How the catalogue is doing",
    "Refused / could not do": "What it could not do",
}


_HEADING = re.compile(
    r"^#\s*Overseer report\s*[—-]\s*(?P<date>\d{4}-\d{2}-\d{2})"
    r"(?:\s+run\s+(?P<run>[0-9a-f]{6,16}))?(?:\s+actor\s+(?P<actor>\S+))?"
    r"(?:\s+model\s+(?P<model>\S+))?\s*$"
)


def build(text: str, detail: dict | Path | None = None, date: str | None = None) -> dict[str, Any]:
    # Older internal callers pass their home path. Only format the supplied text.
    data = detail if isinstance(detail, dict) else {}
    preamble, sections = split_sections(text)
    first, _, rest = preamble.lstrip().partition("\n")
    heading = _HEADING.fullmatch(first)
    if heading:
        preamble = rest
    date = data.get("date") or date or (heading and heading["date"])
    rows = {q["subject_id"]: q for q in data.get("questions", []) if q.get("subject_id")}
    drawn, questions, loose = [], [], []
    seen = set()
    keys = {"questions", "about-run", "ask-report", "original-report", "publication", "in-short-box", "report-finding-links"}
    excerpt = ""
    has_questions = False
    indexed = list(data.get("sections") or [])
    for title, body in sections:
        section = next((s for s in indexed if s.get("title") == title), {})
        if section:
            indexed.remove(section)
        if title == _QUESTIONS:
            if not has_questions:
                drawn.append({"key": "questions", "title": SECTION_NAMES[_QUESTIONS]})
            has_questions = True
            if _says_none(body):
                continue
            for line in body.splitlines():
                match = _QUESTION_LINE_RE.fullmatch(line.strip())
                if not match:
                    loose.append(line)
                    continue
                subject, prompt = match.groups()
                if subject not in seen:
                    questions.append({**rows.get(subject, {"subject_id": subject, "state": "unknown"}),
                                      "prompt": prompt})
                    seen.add(subject)
            continue
        if title == _IN_SHORT and body and body == ((data.get("summary") or {}).get("scheduled") or "").strip():
            continue
        base = section.get("key") or re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "section"
        key, n = base, 1
        while key in keys:
            n += 1
            key = f"{base}-{n}"
        keys.add(key)
        if not excerpt and body and not title.lower().startswith("refused"):
            excerpt = body.splitlines()[0].lstrip("-*+ ")
        display = SECTION_NAMES.get("Examined" if title.startswith("Examined (") else title, title)
        drawn.append({"key": key, "title": display, "refs": section.get("refs", []),
                      "html": markupsafe.Markup(fold_machine_text(render_markdown(body))),
                      "folded": title.lower().startswith("refused"), "count": _top_bullets(body)})
    if not has_questions:
        drawn.append({"key": "questions", "title": SECTION_NAMES[_QUESTIONS]})
    loose_text = "\n".join(loose).strip()
    unknown = bool(loose_text) or not has_questions or any(q["state"] == "unknown" for q in questions)
    opened = sum(q["state"] == "open" for q in questions)
    status = f"{opened} open" if opened or not unknown else "Status unavailable"
    if opened and unknown:
        status += " · other status unavailable"
    facts = data.get("published_facts") or {}
    return {
        "title": data.get("headline") or "Weekly report",
        "date": date, "gist": data.get("gist"),
        "heading": heading.groupdict() if heading else {}, "facts": facts,
        "questions": questions, "has_questions": has_questions, "status": status,
        "loose": markupsafe.Markup(render_markdown(loose_text)) if loose_text else None,
        "preamble": markupsafe.Markup(fold_machine_text(render_markdown(preamble))) if preamble.strip() else None,
        "excerpt": excerpt or next((line for line in preamble.splitlines() if line and not line.startswith("#")), ""),
        "findings": data.get("findings", []), "archive_chat": data.get("archive_chat"),
        "impacts": data.get("impacts", []), "sections": drawn, "ask_item_id": data.get("ask_item_id"),
        # review B m2: the host could not read which later reports used an
        # answer; the page says so in that one place and renders the rest
        "answer_links_error": data.get("answer_links_error"),
    }
