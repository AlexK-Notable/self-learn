"""Partition redacted embedding inputs without losing their source positions."""
from __future__ import annotations

import math

from . import gemini, protocol


def parts(text: str) -> list[str]:
    """Prefer complete lines, then words, then a UTF-8 character boundary."""
    data = text.encode()
    if len(data) <= gemini.MAX_TEXT_BYTES:
        return [text]
    # A key could straddle two requests. Check before making any cuts.
    gemini.check_input(text)
    out = []
    start = 0
    while start < len(data):
        end = start + gemini.MAX_TEXT_BYTES
        if end < len(data):
            cut = data.rfind(b"\n", start, end)
            if cut < start:
                cut = data.rfind(b" ", start, end)
            if cut >= start:
                end = cut + 1
            else:
                while data[end] & 0xC0 == 0x80:
                    end -= 1
        piece = data[start:end].decode()
        if piece.strip():
            out.append(piece)
        start = end
    if not out:
        raise ValueError("Cannot embed blank text")
    return out


def combine(group: list[str], vectors: list[list[float]]) -> list[float]:
    """One unit vector per original input. A short tail gets proportional weight."""
    if len(group) != len(vectors):
        raise ValueError("Missing embedding parts")
    if len(group) == 1:
        return vectors[0]
    total = [0.] * len(vectors[0])
    for text, vector in zip(group, vectors):
        weight = len(text.encode())
        for i, value in enumerate(vector):
            total[i] += value * weight
    norm = math.hypot(*total) or 1.
    return [x / norm for x in total]


def embed(provider: protocol.EmbedProvider, texts: list[str], *, query: bool = False) -> list[list[float]]:
    """Preserve batch order and the provider's one-vector-per-text contract."""
    groups = [parts(text) for text in texts]
    flat = [part for group in groups for part in group]
    vectors = protocol.embed_query(provider, flat) if query else provider.embed(flat)
    if len(vectors) != len(flat) or any(len(v) != provider.dim for v in vectors):
        raise ValueError("Invalid embedding response")
    out = []
    start = 0
    for group in groups:
        end = start + len(group)
        out.append(combine(group, vectors[start:end]))
        start = end
    return out
