"""Match held values supplied by the caller, even across stream boundaries."""

from collections.abc import Iterable

_PUBLIC = ("sk-ant-api03-", "sk-proj-", "sk-or-v1-", "sk-svcacct-", "sk-admin-", "AIzaSy")


def contains(text: str, values: Iterable[str]) -> bool:
    return any(key and key in text for key in values)


class Stream:
    """Mark overlapping runs before emitting anything. Keep four raw
    characters and their marks so even the end of a long match is hidden."""

    def __init__(self, values: Iterable[str]) -> None:
        self._whole: set[str] = set()
        self._parts: set[str] = set()
        for key in values:
            if key:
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
