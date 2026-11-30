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
  different key. Nothing here looks at a lesson's path, size or timestamp.
* **Only plain headers.** A header is kept only when every value in it is a
  string, a whole number, true/false, null, a list or a mapping with string
  keys (:func:`_plain`). Anything else (a YAML timestamp, a float, a tagged
  value) is not kept.
* **Only headers the writer cannot tell from their copy.** The round-trip
  parser's values also carry how they were written: a quoting style, a
  ``|`` block, a comment. A verb that reads a value through an accessor and
  writes it back would write a plain copy's value differently. So a header
  is kept only when writing the plain copy out gives, byte for byte, what
  writing the real header gives (:func:`offer`'s *dumps*): then nothing the
  copy hands out can be written differently from what the real header
  would hand out. A lesson with hand-made styling is not kept (9 of 524 on
  the ledger this was measured on).
* **Only lessons that parsed and validated.** A copy is offered only after
  ``Record.from_text`` accepted the text, so a hit means the same text
  validated under the same code. A lesson that fails to parse is never
  kept, and fails again on every read.
* **Reads only.** A record built from a copy parses its text in full the
  first time anything reaches for the real header (every setter,
  ``validate``, ``to_text``, ``write``): see ``Record._fm``.
* **One version of the code.** The file's name carries a signature of every
  source file of this package (its relative path, size and modification
  time), the YAML library's version and the interpreter, taken when this
  module is imported. Other code reads and writes another file, so a
  running process on old code and a command on new code never undo each
  other's work; files nothing has written for a week are removed.
* **Never trusted for more than data.** The file is JSON, never a pickle.
  It carries a checksum of its entries; a file that is malformed anywhere,
  or whose checksum does not match, is ignored whole, and an entry that does
  not decode to a mapping is a miss.

A lesson that cannot be kept is remembered as such (an empty entry), so it
is not examined again in every process. An entry no process has used for
:data:`_KEEP_DAYS` days is dropped at the next save.

``records.disk_cache`` (on by default) is the rollback switch: off, the file
is neither read nor written. A running process asks the setting again every
:data:`_SWITCH_EVERY_SECS` seconds. The file is cache only, never ledger
truth: deleting it costs one slow read.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .primitives import fsops, names

__all__ = ["lookup", "offer", "save", "reset", "disk_path"]

_VERSION = 2
#: An entry unused for this many days is dropped at the next save, and so is
#: another code version's file nothing has written for as long.
_KEEP_DAYS = 7
#: A long-lived process (the host, the web UI) saves what it learned at most
#: this often; a command saves once, as it exits.
_SAVE_EVERY_SECS = 60.0
#: How often a running process asks the setting again.
_SWITCH_EVERY_SECS = 5.0
_NAME_PREFIX = "headers-"
_NAME_SUFFIX = ".json"
_TMP_PREFIX = ".headers-"
_TMP_SUFFIX = ".tmp"
_ERRORS = (OSError, ValueError, TypeError, KeyError, RecursionError, UnicodeError)

_LOCK = threading.RLock()


class _State:
    path: Path | None = None
    enabled: bool = True
    switch_at: float = 0.0
    #: digest -> [the day it was last used, the header as JSON text]. The
    #: text is decoded afresh for every reader, so no two records ever share
    #: a value. Empty text: this lesson cannot be kept.
    entries: dict[str, list] = {}
    dirty: bool = False
    saved_at: float = 0.0
    exit_hook: bool = False


class NotPlain(ValueError):
    """The header holds a value the JSON copy could not give back exactly."""


def _source_files(root: Path) -> list[Path]:
    """Every source file of the package under *root*: what a lesson parses
    and validates as can depend on any of them."""
    return sorted(root.rglob("*.py"))


def _signature(root: Path | None = None) -> str:
    """What identifies the code a copy depends on: every source file of
    this package by relative path, size and modification time, the YAML
    library's version and the interpreter. Empty when it cannot be worked
    out: unknown code keeps nothing."""
    try:
        import ruamel.yaml

        root = Path(__file__).parent if root is None else root
        digest = hashlib.sha256()
        for path in _source_files(root):
            stat = path.stat()
            digest.update(f"{path.relative_to(root).as_posix()}\0{stat.st_size}\0{stat.st_mtime_ns}\n".encode())
        digest.update(f"{ruamel.yaml.__version__}\0{sys.version}\0{_VERSION}".encode())
        return digest.hexdigest()[:20]
    except Exception:  # noqa: BLE001 - unknown code keeps nothing
        return ""


#: Taken at import: a long-lived process whose source changed on disk since
#: it started must go on using the file of the code it is running.
_SIGNATURE = _signature()


def disk_path() -> Path:
    return names.cache_root() / "records" / f"{_NAME_PREFIX}{_SIGNATURE}{_NAME_SUFFIX}"


def _today() -> int:
    return int(time.time() // 86400)


def _switch_on() -> bool:
    """The ``records.disk_cache`` setting. A setting that cannot be read
    leaves the file in use, as the default does."""
    if not _SIGNATURE:
        return False
    try:
        from . import settings
        from .ledger import resolve_home

        value, _source = settings.resolve_setting(resolve_home(), settings.by_name("records.disk_cache"))
        return bool(value)
    except Exception:  # noqa: BLE001 - a read never fails over a setting
        return True


def _checksum(headers: dict[str, list]) -> str:
    digest = hashlib.sha256()
    for key in sorted(headers):
        day, raw = headers[key]
        digest.update(f"{key}\0{day}\0".encode())
        digest.update(raw.encode("utf-8", "surrogatepass"))
        digest.update(b"\n")
    return digest.hexdigest()


def _read_file(path: Path) -> dict[str, list]:
    """The file's entries; {} when it is absent or malformed anywhere (one
    bad row, or a checksum that does not match, discards the file)."""
    try:
        with path.open("rb") as fh:
            data = json.load(fh)
        if (not isinstance(data, dict) or data.get("version") != _VERSION
                or not isinstance(data.get("headers"), dict)):
            return {}
        headers = data["headers"]
        for key, row in headers.items():
            if (len(key) != 64 or not isinstance(row, list) or len(row) != 2
                    or type(row[0]) is not int or not isinstance(row[1], str)):
                raise ValueError("not a cached header")
        if data.get("sum") != _checksum(headers):
            return {}
        return headers
    except _ERRORS:
        return {}


def _entries() -> dict[str, list]:
    """The entries for the file the environment names now (a test, or a run
    pointed at a scratch cache, gets its own and never another's), with the
    setting asked again when it was last asked long enough ago. Call with
    the lock held."""
    path = disk_path()
    now = time.monotonic()
    if _State.path != path:
        _State.path = path
        _State.enabled = _switch_on()
        _State.switch_at = now
        _State.entries = _read_file(path) if _State.enabled else {}
        _State.dirty = False
        _State.saved_at = now
    elif now - _State.switch_at >= _SWITCH_EVERY_SECS:
        _State.switch_at = now
        enabled = _switch_on()
        if enabled != _State.enabled:
            # Off: forget everything, the file's entries included. On again:
            # start from the file as it is now.
            _State.enabled = enabled
            _State.entries = _read_file(path) if enabled else {}
            _State.dirty = False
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


def _arm_exit_hook() -> None:
    if not _State.exit_hook:
        _State.exit_hook = True
        atexit.register(save)


def lookup(text: str) -> dict | None:
    """The header of the lesson whose file text is *text*, as a fresh plain
    mapping, or ``None`` when no copy is held. Never raises."""
    digest = _digest(text)
    with _LOCK:
        row = _entries().get(digest)
        if row is None:
            return None
        today = _today()
        if row[0] != today:  # used today: it is kept another week
            row[0] = today
            _State.dirty = True
            _arm_exit_hook()
        raw = row[1]
    if not raw:
        return None
    try:
        header = json.loads(raw)
    except _ERRORS:
        return None
    return header if isinstance(header, dict) else None


def _examine(header: object, dumps: Callable[[object], str], written: str | None) -> str:
    """The JSON text of *header*'s plain copy when it may be kept, else "".
    *written* is the header as it stands in the lesson file: when the plain
    copy writes out as exactly that, the real header does too (a lesson
    self-learn wrote is in that form), and the real header need not be
    written out to compare. Never raises."""
    try:
        plain = _plain(header)
        encoded = json.dumps(plain, ensure_ascii=False, separators=(",", ":"))
        if json.loads(encoded) != plain:
            return ""
        out = dumps(plain)
        if out == written or out == dumps(header):
            return encoded
    except Exception:  # noqa: BLE001 - whatever went wrong, this text is not kept
        pass
    return ""


def offer(text: str, header: object, dumps: Callable[[object], str],
          written: str | None = None) -> None:
    """Keep a copy of *header*, the parsed and validated header of the
    lesson whose file text is *text*, when it is plain and when *dumps* (the
    function that writes a header out) writes the plain copy exactly as it
    writes *header* (:func:`_examine`). Otherwise remember that this text
    cannot be kept. Never raises."""
    digest = _digest(text)
    with _LOCK:
        if digest in _entries() or not _State.enabled:
            return
    raw = _examine(header, dumps, written)  # outside the lock: it writes YAML out
    with _LOCK:
        entries = _entries()
        if not _State.enabled or digest in entries:
            return
        entries[digest] = [_today(), raw]
        _State.dirty = True
        _arm_exit_hook()
        due = time.monotonic() - _State.saved_at >= _SAVE_EVERY_SECS
    if due:
        save()


def _drop_old_files(folder: Path, keep: Path) -> None:
    """Other code versions' files, and temporaries a killed save left,
    that nothing has written for :data:`_KEEP_DAYS` days."""
    cutoff = time.time() - _KEEP_DAYS * 86400
    try:
        for entry in os.scandir(folder):
            name = entry.name
            ours = (name.startswith(_NAME_PREFIX) and name.endswith(_NAME_SUFFIX)) or (
                name.startswith(_TMP_PREFIX) and name.endswith(_TMP_SUFFIX))
            if not ours or entry.path == str(keep):
                continue
            try:
                if entry.is_file(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_mtime < cutoff:
                    os.unlink(entry.path)
            except OSError:
                continue
    except OSError:
        pass


def save() -> None:
    """Write what this process learned, merged with what the file holds now
    (another process may have saved since this one read it), without the
    entries nothing has used for :data:`_KEEP_DAYS` days. Only to the file
    the environment still names. Never raises."""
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
            for key, row in _State.entries.items():
                theirs = merged.get(key)
                if theirs is None or theirs[0] < row[0]:
                    merged[key] = row
            oldest = _today() - _KEEP_DAYS
            merged = {key: row for key, row in merged.items() if row[0] >= oldest}
            fd, tmp = fsops.private_temp(path.parent, prefix=_TMP_PREFIX, suffix=_TMP_SUFFIX)  # 0600
            with os.fdopen(fd, "w", encoding="ascii") as fh:
                fd = None
                json.dump({"version": _VERSION, "sum": _checksum(merged), "headers": merged}, fh)
            fsops.replace_staged(tmp, path)
            tmp = None
            _State.entries = merged
            _State.dirty = False
            _drop_old_files(path.parent, path)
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
        _State.dirty = False
