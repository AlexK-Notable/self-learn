"""Only the host restart gets all five names. No import of the model stack."""

from __future__ import annotations

import os
from typing import Any

from model_routing import redaction

ANTHROPIC = "SELF_LEARN_ANTHROPIC_API_KEY"
OPENAI = "SELF_LEARN_OPENAI_API_KEY"
GEMINI = "SELF_LEARN_GEMINI_API_KEY"
EMBED = "GEMINI_API_KEY"
EXPORTED = "ANTHROPIC_API_KEY"
NAMES = (ANTHROPIC, OPENAI, GEMINI, EMBED, EXPORTED)
ACCOUNT = {"anthropic-key": ANTHROPIC, "openai": OPENAI, "gemini": GEMINI}
_held: dict[str, str] = {}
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
    return redaction.contains(text, map(get, NAMES))


class Stream(redaction.Stream):
    def __init__(self) -> None:
        super().__init__(map(get, NAMES))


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
