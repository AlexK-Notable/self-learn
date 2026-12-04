"""`record_cache`: parsed lesson headers kept between processes (S-205).

`Record.from_path` serves reads from a plain copy of the header, keyed on
the lesson file's exact text, and parses the text in full only when
something needs the real round-trip header. These tests pin the rules that
keep that from ever giving a wrong answer, or changing a byte of a write.

Every test here starts with no file and nothing in memory, under a cache
root of its own (`_own_cache`). Each test names the mutation it was checked
against.
"""

from __future__ import annotations

import copy
import json
import os
import pickle
import time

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
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache-records"))
    monkeypatch.delenv("SELF_LEARN_RECORDS_DISK_CACHE", raising=False)
    record_cache.reset()
    records._cached_parse.cache_clear()  # noqa: SLF001
    yield
    record_cache.reset()


def _rich_record(record_id: str = "lrn-0000aaaa") -> Record:
    """A lesson with every optional field filled in, built by the record's
    own mutators, so it is written the way self-learn writes a lesson."""
    record = make_behavior(scope="user", record_id=record_id, created_at="2026-10-30T09:00:00Z")
    record.set_routing({"destination": "claude-md", "variant": "rules", "by": "human",
                        "routed_at": "2026-11-01T10:00:00Z"})
    record.set_status("routed")
    record.append_note("a note", by="human", key="k1")
    record.append_history("routing", {"from": "skill-md"})
    record.append_evidence({"session": "s-1", "quote": "the words", "at": "2026-11-01T10:00:00Z"})
    record.set_env({"os": "linux", "git": "2.47"})
    record.append_recurrence({"ts": "2026-11-02T10:00:00Z", "origin": "session s-2"})
    record.append_dismissed_suspect({"ref": "s-3#4", "ts": "2026-11-02T11:00:00Z", "why": "a false match"})
    record.append_confirmation_key("ck-1")
    record.append_contradicts("lrn-0000bbbb")
    record.set_verified(True, "ran it")
    record.set_display_title("Review the recorded evidence", origin="model", actor="serve")
    record.set_incident_cost("high")
    record.set_generality("general-practice")
    record.set_last_confirmed("2026-11-03T10:00:00Z")
    record.set_resolution_by("human")
    record.set_premises([])
    record.set_follow_up("check the hook still fires", note="after the next release")
    record.set_deferred_count(2)
    record.validate()
    return record


def _rich_text() -> str:
    return _rich_record().to_text()


STYLES = {
    "a comment": ("source: teach", "source: teach  # where it came from"),
    "a quoting the writer would not choose": ("source: teach", "source: 'teach'"),
    "a block": ("    text: a note", "    text: |\n      a note\n      on two lines"),
}


def _styled_text(style: str) -> str:
    """The same lesson with one piece of hand-made styling."""
    old, new = STYLES[style]
    text = _rich_text()
    assert text.count(old) == 1
    text = text.replace(old, new)
    Record.from_text(text)  # control: it is a valid lesson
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


def _read_all(record: Record) -> dict:
    out = {name: getattr(record, name) for name in ACCESSORS}
    out["note_has_key"] = (record.note_has_key("k1"), record.note_has_key("absent"))
    out["confirmation_has_key"] = (record.confirmation_has_key("ck-1"), record.confirmation_has_key("absent"))
    return out


# ------------------------------------------------------------ reads


def test_the_second_read_of_a_text_needs_no_parse_and_reads_the_same(tmp_path, monkeypatch):
    """Every accessor of a record read from the copy equals the same
    accessor of the fully parsed record, on a lesson with every optional
    field filled in. Mutations: skip the lookup in `from_path` -> red (not a
    view); drop a key in `_plain` -> red; make `note_has_key` read a
    different field -> red."""
    path = _write(tmp_path, _rich_text())
    full = Record.from_path(path)
    assert not _is_view(full)  # control: the first read of a text parses it
    want = _read_all(full)
    # control: the fixture really fills the fields in
    empty = [name for name in ACCESSORS if want[name] in (None, (), [], {}, False)
             and name not in ("supersedes", "superseded_by", "resolution_note", "redacted",
                              "deferred_until", "premises", "substance_frozen", "follow_up_done")]
    assert empty == [], empty
    assert want["note_has_key"] == (True, False) and want["confirmation_has_key"] == (True, False)

    records._cached_parse.cache_clear()  # noqa: SLF001
    _no_parse(monkeypatch)
    view = Record.from_path(path)
    assert _is_view(view)
    assert _read_all(view) == want
    assert view.body == full.body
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
    assert two.routing["destination"] == "claude-md"
    assert Record.from_path(path).routing["destination"] == "claude-md"


def test_a_knowledge_lesson_reads_the_same_from_the_copy(tmp_path, monkeypatch):
    record = make_knowledge(scope="project", record_id="lrn-0000bbbb")
    path = _write(tmp_path, record.to_text(), "lrn-0000bbbb.md")
    want = {name: getattr(Record.from_path(path), name) for name in ACCESSORS}
    records._cached_parse.cache_clear()  # noqa: SLF001
    _no_parse(monkeypatch)
    view = Record.from_path(path)
    assert _is_view(view) and {name: getattr(view, name) for name in ACCESSORS} == want


# ------------------------------------------------------------ writes


def test_a_record_read_from_the_copy_writes_what_a_parsed_one_writes(tmp_path):
    """A setter on a view parses the text in full first. Mutations: make
    `_fm` return the plain copy -> red (`to_text` differs, or raises); skip
    clearing `_view` on the switch -> red (the old value reads)."""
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
        record.append_note("second note", by="human")
    assert view.sightings == 4 and not _is_view(view)
    assert view.to_text().replace(view.notes[-1]["at"], "T") == full.to_text().replace(full.notes[-1]["at"], "T")


@pytest.mark.parametrize("field", ["routing", "env", "evidence"])
def test_a_value_read_from_a_copy_and_written_back_is_written_the_same(tmp_path, field):
    """The verbs that reroute, merge evidence or carry `env` to a new lesson
    read a value through an accessor and write it back. From a copy that
    value is plain; a copy is kept only for a header whose plain values are
    written exactly as the parser's own. Mutation: drop the `dumps`
    comparison in `offer` -> the styled-lesson test below is red; this one
    pins the kept case."""
    text = _rich_text()
    path = _write(tmp_path, text)
    Record.from_path(path)
    view, full = Record.from_path(path), Record.from_text(text)
    assert _is_view(view)
    out = []
    for source in (view, full):
        target = make_behavior(scope="user", record_id="lrn-0000cccc", created_at="2026-10-30T09:00:00Z")
        if field == "routing":
            target.set_routing(source.routing)
        elif field == "env":
            target.set_env(dict(source.env))
        else:
            for entry in source.evidence:
                target.append_evidence(entry)
        out.append(target.to_text())
    assert out[0] == out[1] and field in out[0]


@pytest.mark.parametrize("style", sorted(STYLES))
def test_a_lesson_with_hand_made_styling_is_never_read_from_a_copy(tmp_path, style):
    """A comment, a quoting style or a `|` block rides on the parser's own
    values and a plain copy would lose it on a write-back, so such a lesson
    is parsed in full every time, in this process and the next. Mutations:
    drop the comparison in `_examine` -> all three red; refuse only headers
    with a comment -> the other two red."""
    text = _styled_text(style)
    path = _write(tmp_path, text)
    first = Record.from_path(path)
    again = Record.from_path(path)
    assert not _is_view(first) and not _is_view(again)
    assert again.to_text() == text
    record_cache.save()
    record_cache.reset()
    assert not _is_view(Record.from_path(path))
    # ... and it is remembered as not kept, so the next process does not
    # examine it again.
    examined = []
    record_cache.offer(text, {"a": "b"}, lambda v: examined.append(1) or "x")
    assert examined == []


def test_a_lesson_as_self_learn_writes_it_is_examined_with_one_write_out(tmp_path, monkeypatch):
    """The first read of a text costs a parse and one write-out of the plain
    copy, compared with the header as it stands in the file; the real header
    is written out only when that differs. Mutation: always write both out
    -> red."""
    dumped: list[type] = []
    real = records._dump_header  # noqa: SLF001
    monkeypatch.setattr(records, "_dump_header", lambda header: dumped.append(type(header)) or real(header))
    path = _write(tmp_path, _rich_text())
    Record.from_path(path)
    assert dumped == [dict]
    assert _is_view(Record.from_path(path))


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
    """A YAML timestamp or date is not plain. Mutation: let `_plain` pass
    any value through `str` -> red."""
    text = _rich_text().replace("last_confirmed: '2026-11-03T10:00:00Z'", line)
    assert line in text
    path = _write(tmp_path, text)
    first = Record.from_path(path)
    assert not isinstance(first.last_confirmed, str)  # control: the parser made a date of it
    again = Record.from_path(path)
    assert not _is_view(again) and again.last_confirmed == first.last_confirmed
    assert record_cache.lookup(text) is None


def test_only_plain_values_are_plain():
    """Mutation: accept floats, or the parser's own number class -> red."""
    from ruamel.yaml.scalarint import HexInt

    for value in (1.5, {1: "a"}, ("a",), b"x", HexInt(16)):
        with pytest.raises(record_cache.NotPlain):
            record_cache._plain({"k": value})  # noqa: SLF001
    assert record_cache._plain({"k": ["a", 1, True, None, {"b": "c"}]}) == {  # noqa: SLF001
        "k": ["a", 1, True, None, {"b": "c"}]}
    record_cache.offer("some text", {"k": 1.5}, json.dumps)
    assert record_cache.lookup("some text") is None
    record_cache.offer("other text", {"k": ["a", 1]}, json.dumps)
    assert record_cache.lookup("other text") == {"k": ["a", 1]}


def test_a_lesson_that_does_not_validate_fails_every_time(tmp_path):
    """Mutation: offer the header before validating -> red (no raise)."""
    path = _write(tmp_path, _rich_text().replace("status: routed", "status: nonsense"))
    for _ in range(3):
        with pytest.raises(RecordError):
            Record.from_path(path)
    assert record_cache.lookup(path.read_text(encoding="utf-8")) is None


# ------------------------------------------------------------ the file


def test_off_neither_reads_nor_writes_the_file(tmp_path, monkeypatch):
    """`records.disk_cache` off is the rollback switch. Mutation: ignore
    the setting -> red (a view, and a changed file)."""
    path = _write(tmp_path, _rich_text())
    Record.from_path(path)
    record_cache.save()
    assert record_cache.disk_path().is_file()  # control: on, there is a file to ignore
    before = record_cache.disk_path().read_bytes()

    monkeypatch.setenv("SELF_LEARN_RECORDS_DISK_CACHE", "0")
    record_cache.reset()
    assert not _is_view(Record.from_path(path))
    assert not _is_view(Record.from_path(path))
    other = _write(tmp_path, _rich_record("lrn-0000cccc").to_text(), "lrn-0000cccc.md")
    Record.from_path(other)
    record_cache.save()
    assert record_cache.disk_path().read_bytes() == before


def test_a_running_process_obeys_the_switch_without_a_restart(tmp_path, monkeypatch):
    """The host and the web UI read lessons for hours: they ask the setting
    again. Mutation: ask it only when the file is first read -> red."""
    monkeypatch.setattr(record_cache, "_SWITCH_EVERY_SECS", 0.0)
    path = _write(tmp_path, _rich_text())
    Record.from_path(path)
    assert _is_view(Record.from_path(path))  # control
    monkeypatch.setenv("SELF_LEARN_RECORDS_DISK_CACHE", "0")
    assert not _is_view(Record.from_path(path))
    monkeypatch.delenv("SELF_LEARN_RECORDS_DISK_CACHE")
    Record.from_path(path)
    assert _is_view(Record.from_path(path))


def _saved(text: str) -> tuple:
    record_cache.offer(text, {"a": "1"}, json.dumps)
    record_cache.save()
    file = record_cache.disk_path()
    return file, json.loads(file.read_text())


@pytest.mark.parametrize("damage", ["not-json", "bad-row", "old-version", "edited-entry", "not-a-mapping"])
def test_a_file_that_is_not_exactly_ours_is_ignored_whole(damage):
    """A damaged file is a miss, never a wrong answer and never an error.
    Mutations: skip the checksum -> `edited-entry` is red; let a decoded
    non-mapping through `lookup` -> `not-a-mapping` is red."""
    file, data = _saved("ours")
    assert record_cache.lookup("ours") == {"a": "1"}  # control
    (key, row), = data["headers"].items()
    if damage == "bad-row":
        data["headers"]["f" * 64] = {"not": "a row"}
    elif damage == "old-version":
        data["version"] = 0
    elif damage == "edited-entry":
        row[1] = json.dumps({"a": "2"})
    elif damage == "not-a-mapping":
        row[1] = "[1, 2]"
        data["sum"] = record_cache._checksum(data["headers"])  # noqa: SLF001 -- a well-formed file
    file.write_text("{" if damage == "not-json" else json.dumps(data))
    record_cache.reset()
    assert record_cache.lookup("ours") is None


def test_other_code_reads_and_writes_another_file(monkeypatch):
    """A running process on old code and a command on new code never undo
    each other's work. Mutation: one file name for every code -> red."""
    ours, _data = _saved("ours")
    monkeypatch.setattr(record_cache, "_SIGNATURE", "0" * 20)
    record_cache.reset()
    assert record_cache.lookup("ours") is None
    theirs, _data = _saved("theirs")
    assert theirs != ours and ours.is_file() and theirs.is_file()
    assert len(json.loads(ours.read_text())["headers"]) == 1


def test_a_save_keeps_what_another_process_saved_meanwhile():
    """Mutation: write only this process's entries -> red."""
    file, data = _saved("ours")
    data["headers"]["e" * 64] = [record_cache._today(), json.dumps({"theirs": "2"})]  # noqa: SLF001
    data["sum"] = record_cache._checksum(data["headers"])  # noqa: SLF001
    file.write_text(json.dumps(data))
    record_cache.offer("ours too", {"b": "3"}, json.dumps)
    record_cache.save()
    saved = json.loads(file.read_text())["headers"]
    assert len(saved) == 3 and "e" * 64 in saved


def test_what_nothing_used_for_a_week_is_dropped_and_a_use_keeps_it(monkeypatch):
    """Each edit of a lesson leaves an entry for its old text behind.
    Mutations: never prune -> red; never record a use -> red."""
    day = [1000]
    monkeypatch.setattr(record_cache, "_today", lambda: day[0])
    record_cache.offer("old text", {"a": "1"}, json.dumps)
    record_cache.offer("kept text", {"b": "2"}, json.dumps)
    record_cache.save()
    day[0] += record_cache._KEEP_DAYS + 1  # noqa: SLF001
    record_cache.reset()
    assert record_cache.lookup("kept text") == {"b": "2"}  # used today
    record_cache.save()
    record_cache.reset()
    assert record_cache.lookup("kept text") == {"b": "2"}
    assert record_cache.lookup("old text") is None
    assert len(json.loads(record_cache.disk_path().read_text())["headers"]) == 1


def test_another_code_s_file_goes_after_a_week(monkeypatch):
    """Mutation: never remove old files -> red."""
    ours, _data = _saved("ours")
    stale = ours.with_name("headers-" + "1" * 20 + ".json")
    fresh = ours.with_name("headers-" + "2" * 20 + ".json")
    unrelated = ours.with_name("notes.txt")
    for path in (stale, fresh, unrelated):
        path.write_text("{}")
    week_ago = time.time() - 8 * 86400
    os.utime(stale, (week_ago, week_ago))
    os.utime(unrelated, (week_ago, week_ago))
    record_cache.offer("more", {"c": "3"}, json.dumps)
    record_cache.save()
    assert not stale.exists() and fresh.exists() and unrelated.exists() and ours.exists()


def test_nothing_is_written_to_a_cache_the_environment_no_longer_names(tmp_path, monkeypatch):
    """What a process learned under one cache root is never written under
    another (the exit hook runs after a test's root is gone). Mutation:
    drop the path check in `save` -> red."""
    record_cache.offer("ours", {"a": "1"}, json.dumps)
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


# ------------------------------------------------------------ the code's name


def test_the_code_s_signature_covers_every_source_file(tmp_path):
    """What a lesson validates as can depend on any module (the heading
    rule lives in `primitives/text.py`), so a change to any source file
    names another file. Mutations: sign only a fixed list of modules ->
    red; leave the modification time out -> red."""
    from pathlib import Path

    root = Path(record_cache.__file__).parent
    names = {p.relative_to(root).as_posix() for p in record_cache._source_files(root)}  # noqa: SLF001
    assert {"records.py", "premises.py", "record_cache.py", "primitives/text.py",
            "primitives/yamlio.py", "cli.py"} <= names

    (tmp_path / "pkg" / "sub").mkdir(parents=True)
    one, two = tmp_path / "pkg" / "a.py", tmp_path / "pkg" / "sub" / "b.py"
    one.write_text("x = 1\n")
    two.write_text("y = 2\n")
    before = record_cache._signature(tmp_path / "pkg")  # noqa: SLF001
    assert before and before == record_cache._signature(tmp_path / "pkg")  # noqa: SLF001
    stat = two.stat()
    os.utime(two, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    touched = record_cache._signature(tmp_path / "pkg")  # noqa: SLF001
    two.write_text("y = 22\n")
    assert len({before, touched, record_cache._signature(tmp_path / "pkg")}) == 3  # noqa: SLF001
    assert record_cache._SIGNATURE in record_cache.disk_path().name  # noqa: SLF001
