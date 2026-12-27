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
_PUBLIC = ("sk-ant-api03-", "sk-proj-", "sk-svcacct-", "sk-admin-", "AIzaSy")
HELD = "The text contains a held API key. Nothing was sent."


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
        self._whole: set[str] = set()
        self._parts: set[str] = set()
        for name in NAMES:
            if key := get(name):
                self._whole.add(key)
                prefix = next((p for p in _PUBLIC if key.startswith(p)), "")
                self._parts.update(key[i : i + 5] for i in range(len(prefix), len(key) - 4))
        self._tail = ""
        self._marks = bytearray()
        self._hidden = False

    def feed(self, text: str, *, final: bool = False) -> str:
        if not self._whole:
            return text
        raw = self._tail + text
        marks = self._marks + bytearray(len(text))
        stop = len(raw) if final else max(0, len(raw) - 4)
        for i in range(len(raw) - 4):
            if raw[i : i + 5] in self._parts:
                marks[i : i + 5] = b"\1" * 5
        for key in self._whole:
            i = raw.find(key)
            while i >= 0:
                marks[i : i + len(key)] = b"\1" * len(key)
                i = raw.find(key, i + 1)
            # Keep a possible whole key including its public beginning.
            # Ordinary deltas still need only four characters of lookbehind.
            if not final:
                for n in range(min(len(raw), len(key) - 1), 4, -1):
                    if raw.endswith(key[:n]):
                        stop = min(stop, len(raw) - n)
                        break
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
