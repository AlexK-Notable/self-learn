"""The inbox read's cost (docs/ui-data-flow.md, 2026-11-29).

Opening one inbox item took 3 s because the reader looked every named
lesson up by searching every bucket, and parsed each one's whole header for
a title that needs only its body; and one read command parsed `config.yaml`
and `hosts.yaml` once per question it asked of them. These tests pin what
replaced that: one listing of the lesson files per read, the body read
without the header, and one parse per distinct file text.

Each test names the mutation it was checked against.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from self_learn import attention, config, hosts, records
from self_learn.ledger_ops import create_record, find_record_path
from self_learn.primitives import yamlio
from support import commit_all, make_behavior
from test_attention_answers import _iso, person, shims  # noqa: F401 -- autouse fixtures
from test_walkfix import _hook_world

# ------------------------------------------------------------ lesson words


def test_the_lesson_listing_finds_what_the_one_by_one_search_finds(tmp_path, monkeypatch):
    """Every lesson id resolves to the file `find_record_path` returns,
    pending or resolved, in any bucket. Mutation: list only `pending` ->
    red (the resolved lesson is missing)."""
    home, lesson, _hook = _hook_world(tmp_path, monkeypatch)
    other = "lrn-0000cccc"
    create_record(home, make_behavior(scope="user", record_id=other, trigger="A second one."))
    resolved = home / "user" / "resolved"
    resolved.mkdir(parents=True, exist_ok=True)
    moved = find_record_path(home, other)
    moved.rename(resolved / moved.name)
    (resolved / "notes.md").write_text("not a lesson", encoding="utf-8")
    commit_all(home, "one resolved lesson")

    paths = attention._lesson_paths(home)  # noqa: SLF001
    assert set(paths) == {lesson, other}  # control: both are listed, the stray file is not
    for record_id in (lesson, other):
        assert paths[record_id] == find_record_path(home, record_id)


def test_a_read_lists_the_lessons_once_and_reads_each_named_lesson_once(tmp_path, monkeypatch):
    """A run that names the same lesson in two effects lists the lesson
    files once and works its words out once, and never parses its header.
    Mutations: drop the `ctx` argument at the call site -> red (two
    listings); parse the record again -> red (the parse raises here)."""
    home, lesson, hook = _hook_world(tmp_path, monkeypatch)
    words = "About to edit Home Assistant's .storage files."
    assert hook["title"].endswith(words)  # control: the title is in the lesson's words
    at = _iso(-timedelta(minutes=30))
    (home / "cases" / "runs" / "run-cccccccccccc.json").write_text(json.dumps({
        "version": 1, "actor": "overseer", "run_id": "run-cccccccccccc", "ledger_effects": [],
        "status": "complete", "last_attempt_at": at, "week": at[:10],
        "attention_effects": [
            {"lesson": lesson, "verb": "route", "destination": "hook",
             "always_loaded": False, "hook_activated": True, "at": at},
            {"lesson": lesson, "verb": "route", "destination": "claude-md",
             "always_loaded": True, "hook_activated": False, "at": at},
            {"lesson": "lrn-0000dddd", "verb": "route", "destination": "hook",
             "always_loaded": False, "hook_activated": True, "at": at},
        ],
    }), encoding="utf-8")

    listings: list[int] = []
    real_paths = attention._lesson_paths  # noqa: SLF001
    monkeypatch.setattr(attention, "_lesson_paths", lambda h: listings.append(1) or real_paths(h))
    reads: list[str] = []
    real_body = records.body_text
    monkeypatch.setattr(records, "body_text", lambda text: reads.append(text) or real_body(text))

    def no_parse(*_a, **_k):
        raise AssertionError("the inbox parsed a lesson's header for its title")

    monkeypatch.setattr(records.Record, "from_path", classmethod(no_parse))
    items = [i for i in attention._src_runs(home, _ctx(home))]  # noqa: SLF001
    titles = [i["title"] for i in items if i.get("_lesson") == lesson or lesson in (i.get("refs") or [])]
    assert len([t for t in titles if t.endswith(words)]) == 3  # two runs' hook items, one line item
    unknown = [i["title"] for i in items if "lrn-0000dddd" in (i.get("refs") or [])]
    assert unknown == ["The overseer turned on a hook for lrn-0000dddd"]  # an unknown lesson keeps its id
    assert listings == [1]
    assert len(reads) == 1


def test_a_damaged_lesson_named_by_a_run_never_breaks_the_inbox(tmp_path, monkeypatch):
    """A named lesson with no header block gives no words (its item's title
    falls back to the id) and the inbox still reads; before 2026-11-29 the
    record's error escaped the reader and the whole inbox read as broken.
    Mutations: return the whole text as the body -> red (words appear);
    catch only OSError around the read -> red (state: broken)."""
    home, lesson, _hook = _hook_world(tmp_path, monkeypatch)
    assert attention._lesson_words(home, lesson)  # noqa: SLF001 -- control
    find_record_path(home, lesson).write_text("## Trigger\n\nNo header here.\n", encoding="utf-8")
    assert attention._lesson_words(home, lesson) is None  # noqa: SLF001
    document = attention.read(home, all_items=True)
    assert document["state"] != "broken" and not document.get("error")
    assert f"The overseer turned on a hook for {lesson}" in [i["title"] for i in document["items"]]


def test_a_lesson_in_two_places_resolves_as_the_one_by_one_search_does(tmp_path, monkeypatch):
    """Pending before resolved, across buckets: the same id in `user/resolved`
    and in a project's `pending` is the project's pending file. Mutation:
    loop buckets outside statuses in `_lesson_paths` -> red."""
    home, lesson, _hook = _hook_world(tmp_path, monkeypatch)
    here = find_record_path(home, lesson)
    resolved = home / "user" / "resolved"
    resolved.mkdir(parents=True, exist_ok=True)
    here.rename(resolved / here.name)
    pending = home / "projects" / "zz-other" / "pending"
    pending.mkdir(parents=True)
    (pending / here.name).write_text((resolved / here.name).read_text(encoding="utf-8"), encoding="utf-8")
    want = find_record_path(home, lesson)
    assert want == pending / here.name  # control: the search prefers pending
    assert attention._lesson_paths(home)[lesson] == want  # noqa: SLF001


def _ctx(home):
    return attention._Ctx(  # noqa: SLF001
        home=home, cache=attention.cache_dir(home), now=attention._now(), all_items=True,  # noqa: SLF001
        statements=[], choices=[], outcomes=[], withdrawn=[], grant_uses=[],
    )


# ------------------------------------------------------------ parse once


def test_a_text_is_parsed_once_and_every_caller_gets_its_own_object(monkeypatch):
    """Mutations: return the cached object itself -> red (the edit leaks);
    key the memo on nothing -> red (the second text reads as the first)."""
    parses: list[str] = []
    real = yamlio._parse  # noqa: SLF001
    monkeypatch.setattr(yamlio, "_parse", lambda kind, text: parses.append(text) or real(kind, text))
    yamlio._parsed.cache_clear()  # noqa: SLF001
    text = "a:\n  b: [1, 2]\n"
    first = yamlio.load_text(text)
    second = yamlio.load_text(text)
    assert first == second == {"a": {"b": [1, 2]}} and len(parses) == 1
    first["a"]["b"].append(3)
    assert yamlio.load_text(text) == {"a": {"b": [1, 2]}}
    assert yamlio.load_text("a:\n  b: [9]\n") == {"a": {"b": [9]}} and len(parses) == 2


def test_a_failed_parse_raises_the_parser_s_error_every_time():
    """Mutation: cache the failure as a value -> red (no raise)."""
    from ruamel.yaml.error import YAMLError

    for _ in range(2):
        with pytest.raises(YAMLError):
            yamlio.load_text("a: [unclosed\n")


def test_a_changed_settings_or_hosts_file_is_seen_at_once(tmp_path, monkeypatch):
    """The file is read every time; only an already-parsed text is reused.
    Mutation: memoise on the path instead of the text -> red."""
    from support import make_env

    home = make_env(tmp_path).ledger
    cfg = config.config_path(home)
    cfg.write_text("attention:\n  x: one\n", encoding="utf-8")
    assert config.settings_leaf(home, "attention", "x") == ("x", "one")
    assert config.settings_leaf(home, "attention", "x") == ("x", "one")
    cfg.write_text("attention:\n  x: two\n", encoding="utf-8")
    assert config.settings_leaf(home, "attention", "x") == ("x", "two")

    path = hosts.hosts_path(home)
    path.write_text(f"skills_root: {tmp_path / 'a'}\n", encoding="utf-8")
    assert hosts.load_hosts(home).skills_root == tmp_path / "a"
    assert hosts.load_hosts(home).skills_root == tmp_path / "a"
    path.write_text(f"skills_root: {tmp_path / 'b'}\n", encoding="utf-8")
    assert hosts.load_hosts(home).skills_root == tmp_path / "b"
