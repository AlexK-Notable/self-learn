"""Change stamps for transcript lines and the Hermes sender cache."""

import os
import sqlite3
import time
from contextlib import closing
from types import SimpleNamespace

from self_learn import provenance, refs
from test_provenance_senders import harness


def test_ordinary_lines_refresh_after_a_later_tick_with_mtime_restored(tmp_path):
    transcript = tmp_path / "session.jsonl"
    transcript.write_bytes(b"one\n")
    reader = refs.TranscriptRead([tmp_path])
    assert reader.lines(transcript) == ("one",)
    before = provenance._path_stat(transcript)
    time.sleep(0.06)
    transcript.write_bytes(b"two\n")
    os.utime(transcript, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = provenance._path_stat(transcript)
    assert (after.st_ino, after.st_size, after.st_mtime_ns) == (
        before.st_ino, before.st_size, before.st_mtime_ns,
    )
    assert after.st_ctime_ns != before.st_ctime_ns
    assert reader.lines(transcript) == ("two",)


def test_lines_cache_includes_device_and_file_id(tmp_path, monkeypatch):
    path = tmp_path / "session.jsonl"
    path.write_bytes(b"one\n")
    stamp = SimpleNamespace(st_mtime_ns=1, st_ctime_ns=1, st_size=4, st_mode=0,
                            st_dev=1, st_ino=1)
    monkeypatch.setattr(provenance, "_path_stat", lambda _: stamp)
    reader = refs.TranscriptRead([tmp_path])
    assert reader.lines(path) == ("one",)

    for field, message in (("st_ino", b"two\n"), ("st_dev", b"six\n")):
        path.write_bytes(message)
        setattr(stamp, field, 2)
        assert reader.lines(path) == (message.decode().strip(),)


def test_hermes_cache_refreshes_after_database_edit_with_mtime_restored(tmp_path):
    root = harness(tmp_path, "hermes", 'hc send worker "alpha"', tmp_path)
    database = root / "state.db"
    generation = provenance._DISK.generation

    def sends():
        return [send.raw for send in provenance._hermes_sends(database, generation)]

    assert sends() == ['hc send worker "alpha"']
    before = provenance._path_stat(database)
    time.sleep(0.06)
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE messages SET tool_calls = replace(tool_calls, 'alpha', 'bravo')")
    os.utime(database, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = provenance._path_stat(database)
    assert (after.st_ino, after.st_size, after.st_mtime_ns) == (
        before.st_ino, before.st_size, before.st_mtime_ns,
    )
    assert after.st_ctime_ns != before.st_ctime_ns
    assert sends() == ['hc send worker "bravo"']
