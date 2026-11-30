"""`record_cache`: parsed lesson headers kept between processes (S-205).

`Record.from_path` serves reads from a plain copy of the header, keyed on
the lesson file's exact text, and parses the text in full only when
something needs the real round-trip header. These tests pin the rules that
keep that from ever giving a wrong answer, or losing a byte on a write.

Every test here starts with no file and nothing in memory, under a cache
root of its own (`_own_cache`). Each test names the mutation it was checked
against.
"""

from __future__ import annotations

import copy
import json
import pickle

import pytest

from self_learn import record_cache, records
from self_learn.records import Record, RecordError
from support import make_behavior, make_knowledge

#: Every read-only accessor of a record (a property that is not `body`).
ACCESSORS = sorted(
    name for name, value in vars(Record).items()
    if isinstance(value, property) and not name.startswith("_")
)


@pytest.fixture(autouse=True)
def _own_cache(tmp_path, monkeypatch):
    """Each test here starts with no file and nothing in memory, under a
    cache root of its own."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache-records"))
    monkeypatch.delenv("SELF_LEARN_RECORDS_DISK_CACHE", raising=False)
    record_cache.reset()
    records._cached_parse.cache_clear()  # noqa: SLF001
    yield
    record_cache.reset()


def _rich_text() -> str:
    """A lesson file with the things a round trip must keep: comments,
    both quoting styles, nested maps and lists, and a routing block."""
    record = make_behavior(scope="user", record_id="lrn-0000aaaa")
    record._fm["routing"] = {  # noqa: SLF001 -- a test record
        "destination": "hook", "by": "overseer", "routed_at": "2026-11-01T10:00:00Z",
        "hook": {"script_path": "hooks/self-learn/guard.sh", "event": "PreToolUse", "matcher": "Edit"},
    }
    record._fm["status"] = "routed"  # noqa: SLF001
    text = record.to_text()
    text = text.replace("source: teach", "source: 'teach'  # where it came from")
    text = text.replace("sightings: 1", 'sightings: 1\nresolution_by: "overseer"')
    assert "# where it came from" in text and "'teach'" in text
    return text


def _write(tmp_path, text: str, name: str = "lrn-0000aaaa.md"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _no_parse(monkeypatch):
    def boom(_text):
        raise AssertionError("the lesson's header was parsed")

    monkeypatch.setattr(records, "_cached_parse", boom)


def _is_view(record: Record) -> bool:
    return record._view is not None and record._rt is None  # noqa: SLF001


# ------------------------------------------------------------ reads


def test_the_second_read_of_a_text_needs_no_parse_and_reads_the_same(tmp_path, monkeypatch):
    """Every accessor of a record read from the copy equals the same
    accessor of the fully parsed record. Mutations: skip the lookup in
    `from_path` -> red (not a view); drop a key in `_plain` -> red."""
    path = _write(tmp_path, _rich_text())
    full = Record.from_path(path)
    assert not _is_view(full)  # control: the first read of a text parses it
    assert "routing" in ACCESSORS and "status" in ACCESSORS and len(ACCESSORS) >= 30
    want = {name: getattr(full, name) for name in ACCESSORS}

    records._cached_parse.cache_clear()  # noqa: SLF001
    _no_parse(monkeypatch)
    view = Record.from_path(path)
    assert _is_view(view)
    assert {name: getattr(view, name) for name in ACCESSORS} == want
    assert view.body == full.body
    assert want["status"] == "routed" and want["routing"]["hook"]["matcher"] == "Edit"
    assert _is_view(view)  # reading never parsed


def test_the_copy_is_kept_between_processes(tmp_path, monkeypatch):
    """What one process learned is in the file for the next. Mutation: make
    `save` a no-op -> red."""
    path = _write(tmp_path, _rich_text())
    Record.from_path(path)
    record_cache.save()
    assert record_cache.disk_path().is_file()
    record_cache.reset()  # a new process: nothing in memory
    records._cached_parse.cache_clear()  # noqa: SLF001
    _no_parse(monkeypatch)
    assert Record.from_path(path).status == "routed"


def test_two_readers_never_share_a_value(tmp_path):
    """Mutation: hand every reader the one decoded header -> red."""
    path = _write(tmp_path, _rich_text())
    Record.from_path(path)
    one, two = Record.from_path(path), Record.from_path(path)
    assert _is_view(one) and _is_view(two)
    one._view["routing"]["destination"] = "elsewhere"  # noqa: SLF001
    assert two.routing["destination"] == "hook"
    assert Record.from_path(path).routing["destination"] == "hook"


# ------------------------------------------------------------ writes


def test_a_record_read_from_the_copy_writes_back_every_byte(tmp_path):
    """A setter on a view parses the text in full first, so the comment and
    the quoting survive exactly as they do for a record that never used the
    copy. Mutations: make `_fm` return the plain copy -> red (the comment is
    gone); skip clearing `_view` on the switch -> red (the old status reads)."""
    text = _rich_text()
    path = _write(tmp_path, text)
    Record.from_path(path)
    view = Record.from_path(path)
    assert _is_view(view)
    assert view.to_text() == text  # untouched, it writes back what was read
    assert not _is_view(view)

    view = Record.from_path(path)
    full = Record.from_text(text)
    for record in (view, full):
        record.set_sightings(4)
    assert view.sightings == 4 and not _is_view(view)
    assert view.to_text() == full.to_text()
    assert "# where it came from" in view.to_text() and "'teach'" in view.to_text()


def test_validate_and_a_poke_at_the_header_see_the_real_one(tmp_path):
    """Mutation: let `validate` read the plain copy -> red (still a view)."""
    path = _write(tmp_path, _rich_text())
    Record.from_path(path)
    view = Record.from_path(path)
    view.validate()
    assert not _is_view(view)
    other = Record.from_path(path)
    other._fm["sightings"] = 9  # noqa: SLF001 -- what older tests and one caller do
    assert other.sightings == 9


def test_a_view_survives_a_copy_and_a_pickle(tmp_path):
    path = _write(tmp_path, _rich_text())
    Record.from_path(path)
    view = Record.from_path(path)
    for clone in (copy.deepcopy(view), pickle.loads(pickle.dumps(view))):
        assert clone.status == "routed" and clone.to_text() == view.to_text()


# ------------------------------------------------------------ what is kept


def test_an_edited_lesson_is_read_afresh(tmp_path):
    """The key is the text. Mutation: key the copy on the path -> red."""
    path = _write(tmp_path, _rich_text())
    assert Record.from_path(path).sightings == 1
    assert Record.from_path(path).sightings == 1
    path.write_text(_rich_text().replace("sightings: 1", "sightings: 7"), encoding="utf-8")
    assert Record.from_path(path).sightings == 7


@pytest.mark.parametrize("line", ["last_confirmed: 2026-11-01T10:00:00Z", "last_confirmed: 2026-11-01"])
def test_a_header_with_a_value_json_cannot_give_back_is_never_kept(tmp_path, line):
    """A YAML timestamp or date is not plain: that lesson parses in full
    every time, and reads what it always read. Mutation: let `_plain` pass
    any value through `str` -> red."""
    text = _rich_text().replace("sightings: 1", f"sightings: 1\n{line}")
    path = _write(tmp_path, text)
    first = Record.from_path(path)
    assert not isinstance(first.last_confirmed, str)  # control: the parser made a date of it
    again = Record.from_path(path)
    assert not _is_view(again) and again.last_confirmed == first.last_confirmed
    assert record_cache.lookup(text) is None


@pytest.mark.parametrize("value", [1.5, {1: "a"}, ("a",), b"x"])
def test_only_plain_values_are_plain(value):
    """Mutation: accept floats -> red."""
    record_cache.offer("some text", {"k": value})
    assert record_cache.lookup("some text") is None
    record_cache.offer("some text", {"k": ["a", 1, True, None, {"b": "c"}]})
    assert record_cache.lookup("some text") == {"k": ["a", 1, True, None, {"b": "c"}]}


def test_a_lesson_that_does_not_validate_fails_every_time(tmp_path):
    """Mutation: offer the header before validating -> red (no raise)."""
    path = _write(tmp_path, _rich_text().replace("status: routed", "status: nonsense"))
    for _ in range(3):
        with pytest.raises(RecordError):
            Record.from_path(path)
    assert record_cache.lookup(path.read_text(encoding="utf-8")) is None


def test_a_knowledge_lesson_reads_the_same_from_the_copy(tmp_path, monkeypatch):
    record = make_knowledge(scope="project", record_id="lrn-0000bbbb")
    path = _write(tmp_path, record.to_text(), "lrn-0000bbbb.md")
    want = {name: getattr(Record.from_path(path), name) for name in ACCESSORS}
    records._cached_parse.cache_clear()  # noqa: SLF001
    _no_parse(monkeypatch)
    assert {name: getattr(Record.from_path(path), name) for name in ACCESSORS} == want


# ------------------------------------------------------------ the file


def test_off_neither_reads_nor_writes_the_file(tmp_path, monkeypatch):
    """`records.disk_cache` off is the rollback switch. Mutation: ignore
    the setting -> red (a view, and a file)."""
    path = _write(tmp_path, _rich_text())
    Record.from_path(path)
    record_cache.save()
    assert record_cache.disk_path().is_file()  # control: on, there is a file to ignore
    before = record_cache.disk_path().read_bytes()

    monkeypatch.setenv("SELF_LEARN_RECORDS_DISK_CACHE", "0")
    record_cache.reset()
    assert not _is_view(Record.from_path(path))
    assert not _is_view(Record.from_path(path))
    other = _write(tmp_path, make_behavior(scope="user", record_id="lrn-0000cccc").to_text(), "lrn-0000cccc.md")
    Record.from_path(other)
    record_cache.save()
    assert record_cache.disk_path().read_bytes() == before


@pytest.mark.parametrize("damage", ["other-code", "not-json", "bad-row", "old-version"])
def test_a_file_that_is_not_exactly_ours_is_ignored_whole(tmp_path, monkeypatch, damage):
    """Mutation: skip the code check -> the `other-code` case is red."""
    text = _rich_text()
    path = _write(tmp_path, text)
    Record.from_path(path)
    record_cache.save()
    file = record_cache.disk_path()
    data = json.loads(file.read_text())
    assert len(data["headers"]) == 1  # control
    if damage == "other-code":
        data["code"] = "0" * 64
    elif damage == "bad-row":
        data["headers"]["f" * 64] = {"not": "text"}
    elif damage == "old-version":
        data["version"] = 0
    file.write_text("{" if damage == "not-json" else json.dumps(data))
    record_cache.reset()
    assert record_cache.lookup(text) is None
    assert not _is_view(Record.from_path(path)) and Record.from_path(path).status == "routed"


def test_a_save_keeps_what_another_process_saved_meanwhile(tmp_path):
    """Mutation: write only this process's entries -> red."""
    record_cache.offer("ours", {"a": "1"})
    record_cache.save()
    file = record_cache.disk_path()
    data = json.loads(file.read_text())
    data["headers"]["e" * 64] = json.dumps({"theirs": "2"})
    file.write_text(json.dumps(data))
    record_cache.offer("ours too", {"b": "3"})
    record_cache.save()
    saved = json.loads(file.read_text())["headers"]
    assert len(saved) == 3 and "e" * 64 in saved


def test_nothing_is_written_to_a_cache_the_environment_no_longer_names(tmp_path, monkeypatch):
    """What a process learned under one cache root is never written under
    another (the exit hook runs after a test's root is gone). Mutation:
    drop the path check in `save` -> red."""
    record_cache.offer("ours", {"a": "1"})
    old = record_cache.disk_path()
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "another-root"))
    record_cache.save()
    assert not old.exists() and not record_cache.disk_path().exists()


# ------------------------------------------------- report: plugin roots once


def test_a_plugin_s_root_is_worked_out_once_per_reachability_pass(tmp_path, monkeypatch):
    """Every skill lesson asks where every enabled plugin lives; the answer
    read and parsed that marketplace's file each time (3,784 reads for 86
    lessons). One instrument answers each (plugin, marketplace) once, the
    undecidable ones too. Mutation: drop the memo -> red."""
    from self_learn import reachability

    install = tmp_path / "mp"
    (install / ".claude-plugin").mkdir(parents=True)
    (install / "plugins" / "p").mkdir(parents=True)
    (install / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"plugins": [{"name": "p", "source": "./plugins/p"}]}), encoding="utf-8")
    instrument = reachability.Instrument(
        state="ok", claude_dir_usable=True, settings_usable=True, claude_dir=tmp_path,
        enabled_plugins={"p@mp": True}, skill_overrides={}, marketplaces={"mp": str(install)},
        hook_registrations=(), problem=None,
    )
    reads: list[str] = []
    real = reachability._plugin_root  # noqa: SLF001
    monkeypatch.setattr(reachability, "_plugin_root", lambda *a: reads.append(a[1]) or real(*a))
    want = (install / "plugins" / "p").resolve()
    for _ in range(3):
        assert reachability._resolve_plugin_root(instrument, "p", "mp") == want  # noqa: SLF001
        assert reachability._resolve_plugin_root(instrument, "absent", "mp") is None  # noqa: SLF001
    assert sorted(reads) == ["absent", "p"]
    other = reachability.Instrument(
        state="ok", claude_dir_usable=True, settings_usable=True, claude_dir=tmp_path,
        enabled_plugins={}, skill_overrides={}, marketplaces={}, hook_registrations=(), problem=None,
    )
    assert reachability._resolve_plugin_root(other, "p", "mp") is None  # noqa: SLF001 -- no shared memo
