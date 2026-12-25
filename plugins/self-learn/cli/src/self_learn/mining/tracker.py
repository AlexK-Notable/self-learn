"""The znote tracker, as the unfinished-work filer reaches it (S-155).

znote serves its MCP tools from a local daemon over plain HTTP (``POST
/mcp``, stateless, JSON replies); its stdio front end only forwards each
JSON-RPC line there. A program that is not a Claude Code session has no
caller stamp (the stamp is made by znote's own Claude Code hook, keyed by a
file only that hook may read), so the daemon gives it the rights of an
unverified caller: it may read, and it may create an ``idea``, which it owns
through its worker label (``as_worker``). That is all this module does. It
never reads the daemon's ``admin.token`` or ``caller.key`` and never calls an
``/admin/`` route.

The address follows znote's own variables, ``ZNOTE_HTTP_HOST`` (default
127.0.0.1) and ``ZNOTE_HTTP_PORT`` (default 8742). A daemon that is not
running is not started from here: the caller keeps its work for the next
night.
"""

from __future__ import annotations

import http.client
import itertools
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

__all__ = ["WORKER_LABEL", "Project", "Tracker", "TrackerError", "TrackerRefused", "default_url"]

#: The worker label every item self-learn files carries, and so its owner.
WORKER_LABEL = "self-learn"
_ITEM_ID_RE = re.compile(r"\bW-\d+\b")
_ids = itertools.count(1)


class TrackerError(RuntimeError):
    """The tracker could not be reached, or refused the call."""


class TrackerRefused(TrackerError):
    """The tracker answered and refused this one call (a project that is
    gone, a title it will not take): the next item may still go through."""


#: The daemon is on this machine: never send its traffic through a proxy
#: the environment names (``http_proxy`` would otherwise apply to 127.0.0.1).
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
#: Codes znote answers with when the store, not the request, is the trouble
#: (busy, not ready, maintenance, a gate timeout): retry later, count nothing.
_RETRY_CODES = frozenset({"unavailable"})


def _refusal(what: str, err: object) -> TrackerError:
    """An ``ok: false`` answer: :class:`TrackerRefused` when znote refused the
    request itself, a plain :class:`TrackerError` when it could not serve it
    now."""
    code = err.get("code") if isinstance(err, dict) else None
    msg = str(err.get("message", "") if isinstance(err, dict) else "")[:300]
    if code in _RETRY_CODES or not isinstance(code, str):
        return TrackerError(f"znote could not take {what} now ({code}): {msg}")
    return TrackerRefused(f"znote refused {what} ({code}): {msg}")


_PROJECT_RE = re.compile(r"^(\s*)\* (\S+)\s*$")
_FIELD_RE = re.compile(r"^(\s+)([A-Za-z][A-Za-z ]*):\s?(.*)$")


def default_url() -> str:
    host = os.environ.get("ZNOTE_HTTP_HOST") or "127.0.0.1"
    port = os.environ.get("ZNOTE_HTTP_PORT") or "8742"
    return f"http://{host}:{port}/mcp"


@dataclass(frozen=True)
class Project:
    id: str
    name: str
    description: str


class Tracker:
    """A small client for the tools the filer needs."""

    def __init__(self, url: str | None = None, *, timeout: float = 30.0) -> None:
        self.url = url or default_url()
        self.timeout = timeout

    # ---- transport

    def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """``tools/call`` of ``tool``: the result object (``content``,
        ``structuredContent``, ``isError``). Raises :class:`TrackerError` on
        any transport failure, a JSON-RPC error, or ``isError``."""
        body = json.dumps(
            {"jsonrpc": "2.0", "id": next(_ids), "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
        ).encode("utf-8")
        req = urllib.request.Request(
            self.url,
            data=body,
            headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
        )
        try:
            with _OPENER.open(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
            raise TrackerError(f"the znote daemon did not answer ({type(exc).__name__})") from None
        try:
            doc = json.loads(raw)
        except (ValueError, RecursionError):
            raise TrackerError("the znote daemon's reply is not JSON") from None
        if not isinstance(doc, dict) or "error" in doc:
            err = doc.get("error") if isinstance(doc, dict) else None
            msg = err.get("message") if isinstance(err, dict) else None
            raise TrackerError(f"znote could not take {tool}: {str(msg)[:200]}")
        result = doc.get("result")
        if not isinstance(result, dict):
            raise TrackerError(f"znote's reply to {tool} has no result")
        if result.get("isError"):
            raise TrackerError(f"znote could not take {tool}: {self.text(result)[:300]}")
        return result

    @staticmethod
    def text(result: dict[str, Any]) -> str:
        parts = result.get("content") or []
        return "\n".join(p.get("text", "") for p in parts if isinstance(p, dict))

    @staticmethod
    def structured(result: dict[str, Any]) -> dict[str, Any]:
        s = result.get("structuredContent")
        return s if isinstance(s, dict) else {}

    # ---- reads

    def projects(self) -> list[Project]:
        """The active projects, sub-projects included, parsed from
        ``zk_manage_projects list``: each ``* <id>`` line opens one (a
        sub-project's is indented two spaces per level), and the field lines
        under it, indented deeper than it, are its own."""
        text = self.text(self.call("zk_manage_projects", {"action": "list", "include_note_counts": False}))
        out: list[Project] = []
        cur: dict[str, str] | None = None
        depth = 0
        for line in text.splitlines():
            m = _PROJECT_RE.match(line)
            if m:
                if cur:
                    out.append(Project(cur["id"], cur.get("name", cur["id"]), cur.get("description", "")))
                cur, depth = {"id": m.group(2)}, len(m.group(1))
                continue
            f = _FIELD_RE.match(line)
            if cur is not None and f and len(f.group(1)) > depth:
                cur.setdefault(f.group(2).strip().lower(), f.group(3).strip())
        if cur:
            out.append(Project(cur["id"], cur.get("name", cur["id"]), cur.get("description", "")))
        return [p for p in out if p.id]

    def items(self, project: str, *, include_closed: bool = True) -> list[dict[str, Any]]:
        """Every tracker item of a project, newest first (znote lists them
        oldest first, by id, so every page is read and the order turned
        round). The filer looks titles up in this list to recognise an idea
        whose create lost its reply, so a list that may be incomplete raises
        :class:`TrackerError` and is never returned: every page has a total
        and items with an id and a title, no id comes twice, the total never
        shrinks (an item that left may have made a later page skip one), and
        the items count up to the last total exactly."""
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        known = 0
        while True:
            s = self.structured(
                self.call(
                    "zk_work",
                    {"action": "list", "project": project, "include_closed": include_closed, "limit": 100, "offset": len(out)},
                )
            )
            if s.get("ok") is False:
                raise _refusal("the list", s.get("error"))
            page, total = s.get("items"), s.get("total")
            if type(total) is not int or total < known or not isinstance(page, list):  # `True` is an int
                raise TrackerError("znote's list of the project's items has no usable total or items")
            for i in page:
                ident, title = (i.get("id"), i.get("title")) if isinstance(i, dict) else (None, None)
                if (
                    not isinstance(ident, str) or not _ITEM_ID_RE.fullmatch(ident) or ident in seen
                    or not isinstance(title, str) or not title.strip()
                ):
                    raise TrackerError("znote's list of the project's items has a malformed or repeated item")
                seen.add(ident)
                out.append(i)
            known = total
            if len(out) > total or (not page and len(out) < total):
                raise TrackerError(f"znote's list of the project's items is inconsistent ({len(out)} of {total})")
            if len(out) == total:
                return list(reversed(out))

    def full_title(self, ident: str) -> str:
        """The whole title of one item: the list cuts a long one short. Any
        reply that does not give it raises a plain :class:`TrackerError`: a
        refusal here says nothing about the item being filed."""
        s = self.structured(self.call("zk_work", {"action": "get", "id": ident}))
        item = s.get("item")
        title = item.get("title") if isinstance(item, dict) and item.get("id") == ident else None
        if s.get("ok") is False or not isinstance(title, str) or not title.strip():
            raise TrackerError(f"znote did not give the full title of {ident}")
        return title

    def search_notes(self, query: str, project: str | None = None, limit: int = 5) -> str:
        args: dict[str, Any] = {"query": query, "limit": limit, "sources": "notes", "output": "full"}
        if project:
            args["project"] = project
        return self.text(self.call("zk_search_notes", args))

    # ---- the one write

    def create_idea(self, *, project: str, title: str, why: str, quote: str | None = None) -> str:
        """Create an ``idea`` in ``project`` under the worker label; returns
        its id (``W-<n>``). Raises :class:`TrackerError` on a refusal."""
        args: dict[str, Any] = {
            "action": "create",
            "project": project,
            "stage": "idea",
            "title": title,
            "why": why,
            "as_worker": WORKER_LABEL,
        }
        if quote:
            args["quote"] = quote
        result = self.call("zk_work", args)
        s = self.structured(result)
        if s.get("ok") is False:
            raise _refusal("the create", s.get("error"))
        for candidate in (s.get("item") or {}).get("id") if isinstance(s.get("item"), dict) else None, s.get("summary"):
            if isinstance(candidate, str):
                m = _ITEM_ID_RE.search(candidate)
                if m:
                    return m.group(0)
        m = _ITEM_ID_RE.search(self.text(result))
        if m:
            return m.group(0)
        raise TrackerError("znote created the item but its reply names no id")
