"""record_cache -- parsed lesson headers kept between processes (S-205).

Every command that walks the ledger parsed every lesson's YAML header with
the round-trip parser, about 2 ms a lesson, in every process (measured
2026-11-30 on 512 lessons: 1.2 s of `status --json`'s 2.0 s, and as much
again in `report --json`, which the web UI runs beside it). A parsed header
was remembered only inside the process that parsed it
(``records._cached_parse``).

This module keeps a READ-ONLY copy of each header in one file under the
cache root, so a process parses only the lessons whose text it has not seen
before. :meth:`records.Record.from_path` is its one caller.

The rules that keep it from ever giving a wrong answer:

* **Keyed on the lesson's exact text.** The lesson file is still read every
  time; the key is the SHA-256 of what was read. An edited lesson is a
  different key. Nothing here looks at a path, a size or a timestamp.
* **Only plain headers.** A header is kept only when every value in it is a
  string, a whole number, true/false, null, a list or a mapping with string
  keys (:func:`_plain`). For those, the JSON copy holds the same values the
  parser gave. Anything else (a YAML timestamp, a float, a tagged value) is
  not kept: that lesson is parsed in full every time, as before.
* **Only lessons that parsed and validated.** A copy is offered only after
  ``Record.from_text`` accepted the text, so a hit means the same text
  validated under the same code. A lesson that fails to parse is never
  kept, and fails again on every read.
* **Reads only.** The copy has none of the comments, quoting or key
  spacing the round-trip parser keeps for writing a lesson back. A record
  built from it parses its text in full the first time anything reaches for
  the real header (every setter, ``validate``, ``to_text``, ``write``):
  see ``Record._fm``.
* **One version of the code.** The file names the code that wrote it: this
  module, ``records``, ``premises`` and ``primitives.yamlio``, the YAML
  library's version and the interpreter. A file from other code is ignored
  and replaced.
* **Never trusted for more than data.** The file is JSON, never a pickle,
  and a file that is malformed anywhere is ignored whole.

``records.disk_cache`` (on by default) is the rollback switch: off, the file
is neither read nor written. The file is cache only, never ledger truth:
deleting it costs one slow read.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import sys
import threading
import time
from pathlib import Path

from .primitives import fsops, names

__all__ = ["lookup", "offer", "save", "reset", "disk_path"]

_VERSION = 1
#: Entries kept in the file. Each edit of a lesson adds one; the oldest go
#: first, never one this process used.
_MAX_ENTRIES = 16384
#: A long-lived process (the host, the web UI) saves what it learned at most
#: this often; a command saves once, as it exits.
_SAVE_EVERY_SECS = 60.0
_TMP_PREFIX = ".headers-"
_TMP_SUFFIX = ".tmp"
_ERRORS = (OSError, ValueError, TypeError, KeyError, RecursionError, UnicodeError)

_LOCK = threading.RLock()


class _State:
    path: Path | None = None
    enabled: bool = True
    #: digest -> the header as JSON text (decoded afresh for every reader,
    #: so no two records ever share a value).
    entries: dict[str, str] = {}
    used: set[str] = set()
    dirty: bool = False
    saved_at: float = 0.0
    exit_hook: bool = False


class NotPlain(ValueError):
    """The header holds a value the JSON copy could not give back exactly."""


def _hash_code() -> str:
    """The hash of the code a copy depends on. Empty when a source cannot be
    read: unknown code never matches a stored hash."""
    try:
        import ruamel.yaml

        here = Path(__file__).parent
        digest = hashlib.sha256()
        for name in ("record_cache.py", "records.py", "premises.py", "primitives/yamlio.py"):
            digest.update((here / name).read_bytes() + b"\0")
        digest.update(f"{ruamel.yaml.__version__}\0{sys.version}".encode())
        return digest.hexdigest()
    except Exception:  # noqa: BLE001 - unknown code matches nothing
        return ""


#: Taken at import: a long-lived process whose source changed on disk since
#: it started must not file what its old code parsed under the new hash.
_CODE_HASH = _hash_code()


def disk_path() -> Path:
    return names.cache_root() / "records" / "headers.json"


def _switch_on() -> bool:
    """The ``records.disk_cache`` setting. A setting that cannot be read
    leaves the file in use, as the default does."""
    try:
        from . import settings
        from .ledger import resolve_home

        value, _source = settings.resolve_setting(resolve_home(), settings.by_name("records.disk_cache"))
        return bool(value)
    except Exception:  # noqa: BLE001 - a read never fails over a setting
        return True


def _read_file(path: Path) -> dict[str, str]:
    """The file's entries; {} when it is absent, from other code, or
    malformed anywhere (one bad row discards the file, never a row)."""
    try:
        with path.open("rb") as fh:
            data = json.load(fh)
        if (not isinstance(data, dict) or data.get("version") != _VERSION
                or not _CODE_HASH or data.get("code") != _CODE_HASH
                or not isinstance(data.get("headers"), dict)):
            return {}
        headers = data["headers"]
        for key, value in headers.items():
            if not isinstance(value, str) or len(key) != 64:
                raise ValueError("not a cached header")
        return headers
    except _ERRORS:
        return {}


def _entries() -> dict[str, str]:
    """The entries for the file the environment names now (a test, or a run
    pointed at a scratch cache, gets its own and never another's). Call
    with the lock held."""
    path = disk_path()
    if _State.path != path:
        _State.path = path
        _State.enabled = _switch_on()
        _State.entries = _read_file(path) if _State.enabled else {}
        _State.used = set()
        _State.dirty = False
        _State.saved_at = time.monotonic()
    return _State.entries


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _plain(value: object) -> object:
    """*value* as plain data, or :class:`NotPlain`. ``bool`` and ``int`` are
    matched by exact type (the YAML library's own number classes carry how
    the number was written, and a float does not survive JSON exactly); a
    string of any of the library's quoting classes is its text."""
    if value is None or type(value) is bool or type(value) is int:
        return value
    if isinstance(value, str):
        return str(value)
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise NotPlain("a key that is not a string")
            out[str(key)] = _plain(item)
        return out
    if isinstance(value, list):
        return [_plain(item) for item in value]
    raise NotPlain(type(value).__name__)


def lookup(text: str) -> dict | None:
    """The header of the lesson whose file text is *text*, as a fresh plain
    mapping, or ``None`` when no copy is held."""
    digest = _digest(text)
    with _LOCK:
        raw = _entries().get(digest)
        if raw is None:
            return None
        _State.used.add(digest)
    try:
        header = json.loads(raw)
    except ValueError:
        return None
    return header if isinstance(header, dict) else None


def offer(text: str, header: object) -> None:
    """Keep a copy of *header*, the parsed and validated header of the
    lesson whose file text is *text*, when it is plain. Never raises."""
    digest = _digest(text)
    with _LOCK:
        entries = _entries()
        if not _State.enabled or digest in entries:
            return
        try:
            plain = _plain(header)
            raw = json.dumps(plain, ensure_ascii=False, separators=(",", ":"))
            if json.loads(raw) != plain:  # the copy must read back equal
                return
        except _ERRORS:
            return
        entries[digest] = raw
        _State.used.add(digest)
        _State.dirty = True
        if not _State.exit_hook:
            _State.exit_hook = True
            atexit.register(save)
        due = time.monotonic() - _State.saved_at >= _SAVE_EVERY_SECS
    if due:
        save()


def save() -> None:
    """Write what this process learned, merged with what the file holds now
    (another process may have saved since this one read it). Only to the
    file the environment still names. Never raises."""
    with _LOCK:
        path = _State.path
        if not _State.dirty or not _State.enabled or path is None or path != disk_path():
            return
        _State.saved_at = time.monotonic()
        tmp: str | None = None
        fd: int | None = None
        try:
            fsops.ensure_private_parent(path.parent)
            merged = _read_file(path)
            merged.update(_State.entries)
            if len(merged) > _MAX_ENTRIES:
                for key in list(merged):
                    if len(merged) <= _MAX_ENTRIES:
                        break
                    if key not in _State.used:
                        del merged[key]
            fd, tmp = fsops.private_temp(path.parent, prefix=_TMP_PREFIX, suffix=_TMP_SUFFIX)
            with os.fdopen(fd, "w", encoding="ascii") as fh:
                fd = None
                json.dump({"version": _VERSION, "code": _CODE_HASH, "headers": merged}, fh)
            fsops.replace_staged(tmp, path)
            tmp = None
            _State.entries = merged
            _State.dirty = False
        except _ERRORS + (RuntimeError,):
            pass
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass


def reset() -> None:
    """Forget everything held in memory (tests; the next call reads the
    file and the setting again)."""
    with _LOCK:
        _State.path = None
        _State.entries = {}
        _State.used = set()
        _State.dirty = False
