"""Only the host restart gets all five names. No import of the model stack."""

from __future__ import annotations

import os
from typing import Any

ANTHROPIC = "SELF_LEARN_ANTHROPIC_API_KEY"
OPENAI = "SELF_LEARN_OPENAI_API_KEY"
GEMINI = "SELF_LEARN_GEMINI_API_KEY"
EMBED = "GEMINI_API_KEY"
EXPORTED = "ANTHROPIC_API_KEY"
NAMES = (ANTHROPIC, OPENAI, GEMINI, EMBED, EXPORTED)
ACCOUNT = {"anthropic-key": ANTHROPIC, "openai": OPENAI, "gemini": GEMINI}
_held: dict[str, str] = {}


def hold() -> None:
    for name in NAMES:
        value = os.environ.pop(name, "").strip()
        if value:
            _held[name] = value


def get(name: str) -> str:
    return _held.get(name) or os.environ.get(name, "").strip()


def presence() -> dict[str, bool]:
    return {name: bool(get(name)) for name in NAMES}


def restart(env: dict[str, str]) -> None:
    env.update(_held)


def embedding() -> str:
    return get(GEMINI) or get(EMBED)


def child(env: dict[str, str], *, embed: bool) -> dict[str, str]:
    """A self-learn child may embed, but cannot answer on that key."""
    for name in NAMES:
        env.pop(name, None)
    if embed and (key := embedding()):
        env[EMBED] = key
    return env


def contains(text: str) -> bool:
    return any(key in text for name in NAMES if (key := get(name)))


class Stream:
    """Mark overlapping runs before emitting anything. Keep four raw
    characters and their marks so even the end of a long match is hidden."""

    def __init__(self) -> None:
        self._parts: dict[int, set[str]] = {}
        self._wait = 4
        for name in NAMES:
            if key := get(name):
                width = min(5, len(key))
                # A public prefix alone identifies a provider. With even
                # one following key character, conceal it as a single run.
                prefix = next(
                    (p for p in ("sk-ant-", "sk-proj-", "AIza") if key.startswith(p) and len(key) > len(p)), ""
                )
                if prefix:
                    self._wait = max(self._wait, len(prefix))
                    self._parts.setdefault(len(prefix) + 1, set()).add(key[: len(prefix) + 1])
                self._parts.setdefault(width, set()).update(
                    key[i : i + width] for i in range(len(key) - width + 1) if i + width > len(prefix)
                )
        self._tail = ""
        self._marks = bytearray()
        self._hidden = False

    def feed(self, text: str, *, final: bool = False) -> str:
        if not self._parts:
            return text
        raw = self._tail + text
        marks = self._marks + bytearray(len(text))
        for width, parts in self._parts.items():
            for i in range(len(raw) - width + 1):
                if raw[i : i + width] in parts:
                    marks[i : i + width] = b"\1" * width
        stop = len(raw) if final else max(0, len(raw) - self._wait)
        self._tail, self._marks = raw[stop:], marks[stop:]
        out = []
        for ch, mark in zip(raw[:stop], marks[:stop]):
            if not mark:
                out.append(ch)
            elif not self._hidden:
                out.append("[key]")
            self._hidden = bool(mark)
        if final:
            self._hidden = False
        return "".join(out)


def clean(text: str) -> str:
    return Stream().feed(text, final=True)


def cleaned(value: Any) -> Any:
    """Nested SDK metadata can include provider text in names and values."""
    stream = Stream()

    def visit(item: Any) -> Any:
        if isinstance(item, str):
            return stream.feed(item, final=True)
        if isinstance(item, dict):
            return {visit(k): visit(v) for k, v in item.items()}
        if isinstance(item, (list, tuple)):
            return type(item)(visit(v) for v in item)
        return item

    return visit(value)
