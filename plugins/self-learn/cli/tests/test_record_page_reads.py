"""The lesson page's reads and the `read` command (S-209,
02 §3a.10b): the host service gathers what a lesson's page shows
(`self_learn.record_page`, served as the `locate`, `record`, `lessons`,
`buckets` and `bucket` reads), and `self-learn read NAME --args JSON`
prints exactly what the listener answers, for the web UI to start when
the service gives no answer.

Each test names the mutation it was checked against.
"""

from __future__ import annotations

import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

import _test_platform as requires
from self_learn import cli, miner, reads, record_page
from self_learn import reads_wire as wire
from self_learn.ledger_ops import create_record, resolve_record

from support import make_behavior, make_env, make_knowledge, merge_proposal_text

A, B, C = "lrn-aa000001", "lrn-aa000002", "lrn-aa000003"


@pytest.fixture
def env(tmp_path, monkeypatch):
    env = make_env(tmp_path)
    create_record(env.ledger, make_behavior(record_id=A, trigger="About to edit the store."))
    create_record(env.ledger, make_behavior(record_id=B))
    monkeypatch.setenv("SELF_LEARN_HOME", str(env.ledger))
    monkeypatch.setattr(reads, "_run_flush", lambda home: None)
    monkeypatch.setattr(reads, "_usage_last_started", {})
    return env


@pytest.fixture
def home(env):
    return env.ledger


def _bucket(home):
    return home / "skills" / "s"


def _request(home, read, args=None):
    return {"v": wire.VERSION, "home": str(home), "read": read, "args": args or {}}


def _answered(home, read, args=None):
    got = reads.answer(home, _request(home, read, args))
    assert got["ok"] is True, got
    return got["data"]


def _command(capsys, *argv):
    capsys.readouterr()
    code = cli.main(["read", *argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_record_occasions_are_optional_and_only_for_a_lesson_in_use(home, monkeypatch):
    sentence = "Came up 6 times in 30 days. In front of the agent 5 times, followed 4."
    older_fire = {"kind": "fire", "record": A, "ts": "2026-12-23T01:00:00Z", "outcome": "cannot-tell"}
    occasion = {**older_fire, "ts": "2026-12-24T01:00:00Z", "result": "followed"}
    other = {**occasion, "record": B}
    rows = [older_fire, occasion, {**occasion, "kind": "route"}, occasion, other]
    (home / "telemetry/2026-12.test.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    calls = []

    def summary(ledger, *, events):
        calls.append((ledger, events))
        return SimpleNamespace(lesson=lambda record: {"sentence": sentence, "came_up": 6}
                               if record.id == A else pytest.fail("Read occasions for a pending lesson"))

    module = "self_learn.occasions.states"
    monkeypatch.setitem(sys.modules, module, SimpleNamespace(summary=summary))
    resolve_record(home, A, "routed", destination="skill-md")
    page = _answered(home, "record", {"record_id": A})
    assert page["record"]["status"] == "routed"
    assert page["occasions"] == {"sentence": sentence, "came_up": 6}
    pending = _answered(home, "record", {"record_id": B})
    assert pending["record"]["status"] == "pending"
    assert "occasions" not in pending
    assert calls == [(home, [occasion])]

    def failed(*args, **kwargs):
        raise RuntimeError("summary unavailable")

    for states in (SimpleNamespace(summary=failed),
                   SimpleNamespace(summary=lambda *a, **kw: SimpleNamespace(lesson=lambda record: {})),
                   None):
        monkeypatch.setitem(sys.modules, module, states)
        page = _answered(home, "record", {"record_id": A})
        assert page["record"]["id"] == A
        assert "occasions" not in page


PROPOSAL = (
    "destination: claude-md\n"
    "recommendation: route\n"
    "contradicts: [lrn-bb000001]\n"
    "card:\n  why: it keeps happening\n"
)


# ------------------------------------------------------------ the command


@pytest.mark.parametrize("read, args", [
    ("locate", {"record_id": A}),
    ("record", {"record_id": A}),
    ("record", {"record_id": A, "queue": False}),
    ("lessons", {"record_ids": [A, "lrn-ffffffff"], "records": True, "proposals": True}),
    ("lessons", {"record_ids": [A], "next": True}),
    ("buckets", {}),
    ("bucket", {"scope": "skill", "name": "s"}),
    ("bucket", {"scope": "skill", "name": "s", "clusters": False, "queue": True, "lesson_ids": [B]}),
    ("list", {"include_deferred": True}),
])
def test_the_command_prints_what_the_listener_answers(home, capsys, read, args):
    """The command goes through `reads.answer`, so the two cannot differ.
    Mutations: print the reader's value without the JSON round trip, or
    drop `--args` on the way -> red."""
    (_bucket(home) / "proposals").mkdir(exist_ok=True)
    (_bucket(home) / "proposals" / f"{A}.yaml").write_text(PROPOSAL, encoding="utf-8")
    code, out, err = _command(capsys, read, "--args", json.dumps(args))
    assert code == 0, err
    printed = json.loads(out)
    assert printed  # control: the read found something
    assert printed == _answered(home, read, args)


def test_the_command_with_no_args_is_an_empty_object(home, capsys):
    """Mutation: require `--args` -> red."""
    code, out, _err = _command(capsys, "buckets")
    assert code == 0 and [b["name"] for b in json.loads(out)] == ["s", "user"]


@pytest.mark.parametrize("argv, code", [
    (["packet"], cli.EXIT_USAGE),
    (["record", "--args", "{not json"], cli.EXIT_USAGE),
    (["record", "--args", "[1, 2]"], cli.EXIT_USAGE),
    (["record", "--args", "{}"], cli.EXIT_USAGE),
    (["record", "--args", '{"record_id": 7}'], cli.EXIT_USAGE),
    (["lessons", "--args", '{"record_ids": "lrn-aa000001"}'], cli.EXIT_USAGE),
    (["locate", "--args", '{"record_id": "lrn-aa000001", "extra": 1}'], cli.EXIT_USAGE),
    (["bucket", "--args", '{"scope": "skill", "name": "s", "lesson_ids": "lrn-aa000001"}'], cli.EXIT_USAGE),
    (["lessons", "--args", '{"record_ids": ["lrn-aa000001"], "next": "yes"}'], cli.EXIT_USAGE),
])
def test_a_read_it_cannot_make_is_a_usage_error_on_stderr(home, capsys, argv, code):
    """Mutation: exit 1 for every refusal -> red; print the error on stdout
    -> red."""
    got, out, err = _command(capsys, *argv)
    assert got == code
    assert out == "" and err.strip()


def test_a_ledger_folder_that_is_gone_is_the_no_home_code(tmp_path, monkeypatch, capsys):
    """Mutation: map `no-home` onto 1 -> red."""
    gone = tmp_path / "no-ledger-here"
    monkeypatch.setenv("SELF_LEARN_HOME", str(gone))
    capsys.readouterr()
    list_code = cli.main(["list", "--json"])
    list_err = capsys.readouterr().err
    code, out, err = _command(capsys, "list")
    assert list_code == code == cli.EXIT_NO_HOME
    assert out == "" and err == list_err


def test_a_read_that_fails_exits_one_with_its_error(home, capsys, monkeypatch):
    """Mutation: let the exception out (a traceback) -> red."""
    monkeypatch.setattr(record_page, "location", lambda *_a: (_ for _ in ()).throw(OSError("gone")))
    code, out, err = _command(capsys, "locate", "--args", json.dumps({"record_id": A}))
    assert code == 1 and out == ""
    assert err.strip() == "the read failed: OSError: gone"


def test_the_command_writes_nothing_and_starts_nothing(home, capsys, monkeypatch):
    """No filing of waiting usage events (the listener's upkeep), no
    mining tick, no commit. Mutations: answer through `reads.answer`
    (upkeep on) -> the flush is started, red; leave `read` out of the
    tick's exclusions -> red."""
    from self_learn import telemetry

    started, ticked = [], []
    monkeypatch.setattr(reads, "_run_flush", lambda h: started.append(h))
    monkeypatch.setattr(miner, "maybe_kick", lambda *a, **k: ticked.append(a))
    telemetry.spool_event("offer-made")
    head = subprocess.run(["git", "-C", str(home), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
    code, out, _err = _command(capsys, "report")
    assert code == 0 and json.loads(out)["telemetry_filing"]["waiting"] == 1  # control: events wait
    code, _out, _err = _command(capsys, "record", "--args", json.dumps({"record_id": A}))
    assert code == 0
    assert reads.settle_filing(10.0)  # a filing thread, had one started, has run by now
    assert started == [] and ticked == []
    assert subprocess.run(["git", "-C", str(home), "rev-parse", "HEAD"],
                          capture_output=True, text=True).stdout == head
    # Positive control: the listener's own path does start the filing.
    reads.answer(home, _request(home, "report"))
    assert reads.settle_filing(10.0)
    assert started == [home]


def test_long_arguments_come_on_standard_input(home, capsys, monkeypatch):
    """`--args -` reads the JSON object from standard input (a list of
    lesson ids can outgrow a command line). Mutations: read `-` as JSON
    -> usage error, red; ignore stdin -> red."""
    import io

    args = {"record_ids": [A, B] + [f"lrn-{i:08x}" for i in range(2000)], "records": True}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(args)))
    code, out, err = _command(capsys, "lessons", "--args", "-")
    assert code == 0, err
    printed = json.loads(out)
    assert printed[A]["record"]["id"] == A and printed["lrn-000007cf"] is None
    assert printed == _answered(home, "lessons", args)


# ----------------------------------------------------------------- locate


def test_locate_says_where_a_lesson_lives(home):
    """Mutations: give the bucket's parent as the bucket -> red; call a
    pending lesson resolved -> red."""
    got = _answered(home, "locate", {"record_id": A})
    assert got == {
        "path": str(_bucket(home) / "pending" / f"{A}.md"),
        "bucket_dir": str(_bucket(home)),
        "bucket_name": "s",
        "scope": "skill",
        "resolved": False,
    }


def test_locate_finds_a_resolved_lesson_and_names_each_scope(env, home):
    """Mutation: drop the scope cases -> red."""
    create_record(home, make_knowledge(scope="project", record_id=C), project_path=env.host)
    create_record(home, make_behavior(scope="user", record_id="lrn-aa000004"))
    resolved = _bucket(home) / "resolved"
    resolved.mkdir()
    (_bucket(home) / "pending" / f"{B}.md").rename(resolved / f"{B}.md")
    assert _answered(home, "locate", {"record_id": B})["resolved"] is True
    assert _answered(home, "locate", {"record_id": C})["scope"] == "project"
    assert _answered(home, "locate", {"record_id": "lrn-aa000004"})["scope"] == "user"


@pytest.mark.parametrize("record_id", ["lrn-ffffffff", "not-an-id", ""])
def test_an_unknown_or_malformed_id_is_null_never_an_error(home, record_id):
    """Mutation: let `find_record_path`'s refusal out -> red."""
    assert _answered(home, "locate", {"record_id": A}) is not None  # control
    assert _answered(home, "locate", {"record_id": record_id}) is None
    assert _answered(home, "record", {"record_id": record_id}) is None


# ----------------------------------------------------------------- record


def test_the_record_read_is_the_whole_page_in_one_answer(home):
    """Mutations: leave out any part -> red; give the queue's surface
    fill to every row -> red; parse the bucket's cluster files for a
    lesson page (MINOR-4) -> red."""
    proposals = _bucket(home) / "proposals"
    proposals.mkdir()
    (proposals / f"{A}.yaml").write_text(PROPOSAL, encoding="utf-8")
    (proposals / f"{A}.diff").write_text("--- a\n+++ b\n", encoding="utf-8")
    (proposals / "merge-aa000001.yaml").write_text(merge_proposal_text("merge-aa000001", [A, B], A),
                                                   encoding="utf-8")
    got = _answered(home, "record", {"record_id": A})
    assert got["location"]["path"].endswith(f"{A}.md")
    assert got["salvage"] is None
    record = got["record"]
    assert record["id"] == A and record["status"] == "pending" and record["type"] == "behavior"
    assert record["title"] == "About to edit the store."
    assert "## Trigger" in record["body"]
    assert record["sightings"] == 1 and record["source"] == "teach"
    assert isinstance(record["created_at"], str) and record["created_at"]
    assert set(record_page.RECORD_FIELDS) <= set(record)
    assert got["proposal"]["contradicts"] == ["lrn-bb000001"]
    assert got["proposal"]["card"] == {"why": "it keeps happening"}
    assert got["proposal_error"] is None
    assert got["proposal_text"] == PROPOSAL
    assert got["diff"] == "--- a\n+++ b\n"
    assert "clusters" not in got
    assert _answered(home, "bucket", {"scope": "skill", "name": "s"})["clusters"]  # control
    assert got["project_path"] is None
    assert got["place"] == {"label": "s", "path": None, "path_exists": None}
    rows = {r["id"]: r for r in got["queue"]["rows"]}
    assert set(rows) == {A, B}
    assert "surface_fill" in rows[A] and "surface_fill" not in rows[B]
    assert got["queue"]["rows"] == json.loads(json.dumps(
        cli.list_json(home, include_deferred=True, surface_fill_id=A)))
    assert got["queue"]["next_id"] == B


@pytest.fixture
def user_skill_home(tmp_path, monkeypatch):
    """A ledger whose skills root holds a skill literally named `user`,
    beside the user bucket."""
    home = make_env(tmp_path / "with-user-skill", skills=("s", "user")).ledger
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    return home


def test_the_next_pick_stays_in_the_bucket_named_by_scope_and_name(user_skill_home):
    """A skill and the user bucket can both be called `user`: the next
    lesson is the first waiting one, oldest first, that lives in THIS
    (scope, name) bucket. Mutations: match on the name alone -> the
    user-scope lesson, red; drop the waiting-now test -> the deferred
    one, red."""
    home = user_skill_home
    older = make_behavior(scope="skill:user", record_id="lrn-cc000001", created_at="2026-01-01T00:00:00Z")
    wrong = make_behavior(scope="user", record_id="lrn-cc000002", created_at="2026-01-02T00:00:00Z")
    later = make_behavior(scope="skill:user", record_id="lrn-cc000003", created_at="2026-01-03T00:00:00Z")
    newer = make_behavior(scope="skill:user", record_id="lrn-cc000004", created_at="2026-01-04T00:00:00Z")
    for record in (older, wrong, later, newer):
        create_record(home, record)
    from self_learn import verbs

    verbs.defer(home, later.id, until="2099-01-01", no_push=True)
    got = _answered(home, "record", {"record_id": older.id})
    assert got["location"]["scope"] == "skill"  # control: the skill bucket named `user`
    assert later.id in {r["id"] for r in got["queue"]["rows"]}  # control: deferred rows ride along
    assert got["queue"]["next_id"] == newer.id
    # After a verb (the lessons read): deferred ones are not in the list.
    after = _answered(home, "lessons", {"record_ids": [older.id], "next": True})
    assert after[older.id]["next_id"] == newer.id


def test_the_next_pick_from_a_superset_skips_what_does_not_wait(home, monkeypatch):
    """The lesson page's rows include deferred and resolved ones: the pick
    takes the first that waits now and lives here (moved from the web
    UI's test_perf_reads). Mutations: drop the waiting-now test -> the
    deferred row, red; drop the location test -> `other`, red."""
    monkeypatch.setattr(record_page, "location", lambda h, rid: None if rid == "other" else {
        "scope": "skill", "bucket_name": "same"})
    rows = [
        {"id": "current", "bucket": "same", "status": "pending"},
        {"id": "deferred", "bucket": "same", "status": "pending", "deferred_until": "2099-01-01T00:00:00Z"},
        {"id": "routed", "bucket": "same", "status": "routed"},
        {"id": "other", "bucket": "same", "status": "pending"},
        {"id": "next", "bucket": "same", "status": "pending"},
    ]
    assert record_page.next_in_bucket(home, rows, scope="skill", bucket_name="same",
                                      exclude_id="current", queued_only=True) == "next"


def test_the_next_pick_locates_only_until_the_first_match(home, monkeypatch):
    """MINOR-4: not every same-named row is placed, only rows up to the
    first that lives here. Mutation: locate every row first -> red."""
    for n in range(3, 9):
        create_record(home, make_behavior(record_id=f"lrn-aa00000{n}"))
    placed = []
    real = record_page.location
    monkeypatch.setattr(record_page, "location",
                        lambda h, rid: placed.append(rid) or real(h, rid))
    got = record_page.lessons(home, [A], next_in=True)
    assert got[A]["next_id"] == B
    assert placed == [A, B]


def test_the_next_pick_says_when_the_list_could_not_be_read(home, monkeypatch):
    """A failed list is not "nothing waits". Mutation: give next_id None
    for a failed list -> red."""
    monkeypatch.setattr(cli, "list_json", lambda *a, **k: (_ for _ in ()).throw(OSError("busy")))
    got = _answered(home, "lessons", {"record_ids": [A], "next": True})
    assert "next_id" not in got[A]
    assert got[A]["queue_error"] == "the lesson list could not be read: OSError: busy"


def test_the_record_read_can_leave_the_queue_out(home):
    """Mutation: ignore `queue: false` -> red."""
    assert "queue" in _answered(home, "record", {"record_id": A})  # control
    assert "queue" not in _answered(home, "record", {"record_id": A, "queue": False})


def test_a_lesson_with_no_proposal_has_none_of_its_parts(home):
    """Mutation: read a missing file as an empty proposal -> red."""
    got = _answered(home, "record", {"record_id": A})
    assert got["record"]["id"] == A  # control: the lesson read
    assert (got["proposal"], got["proposal_error"], got["proposal_text"], got["diff"]) == (None,) * 4


def test_a_proposal_that_does_not_parse_gives_its_error_and_its_text(home):
    """Mutation: drop the error string -> red."""
    proposals = _bucket(home) / "proposals"
    proposals.mkdir()
    broken = "destination: [unclosed\n"
    (proposals / f"{A}.yaml").write_text(broken, encoding="utf-8")
    got = _answered(home, "record", {"record_id": A})
    assert got["proposal"] is None
    assert "unparseable YAML" in got["proposal_error"]
    assert got["proposal_text"] == broken


def test_a_damaged_cluster_file_is_skipped_and_the_others_kept(home):
    """Mutations: raise on the bad file -> the read fails, red; keep a
    schema-invalid one -> red."""
    proposals = _bucket(home) / "proposals"
    proposals.mkdir()
    (proposals / "merge-aa000001.yaml").write_text("cluster_id: [unclosed\n", encoding="utf-8")
    (proposals / "merge-aa000002.yaml").write_text("cluster_id: merge-aa000002\n", encoding="utf-8")
    (proposals / "merge-aa000003.yaml").write_text("- a list\n", encoding="utf-8")
    (proposals / "merge-aa000004.yaml").write_bytes(b"\xff\xfe not text")
    (proposals / "merge-aa000005.yaml").write_text(merge_proposal_text("merge-aa000005", [A, B], B),
                                                   encoding="utf-8")
    got = _answered(home, "bucket", {"scope": "skill", "name": "s"})
    assert [c["cluster_id"] for c in got["clusters"]] == ["merge-aa000005"]
    assert got["clusters"][0]["analyzed_at"]  # a timestamp arrives as text


def test_a_repeated_key_keeps_the_last_value(home):
    """MINOR-5: a header with a repeated key is exactly a lesson that does
    not read (the record parser refuses it); its salvage still shows the
    header, last value winning as PyYAML did; a cluster file with one is
    kept. Mutation: drop `allow_duplicate_keys` -> no header, no cluster,
    red."""
    path = _bucket(home) / "pending" / f"{A}.md"
    path.write_text("---\nid: lrn-aa000001\nstatus: pending\nstatus: routed\n---\nbody\n", encoding="utf-8")
    got = _answered(home, "record", {"record_id": A})
    assert got["record"] is None  # control: the parser refuses it
    assert got["salvage"]["frontmatter"] == {"id": "lrn-aa000001", "status": "routed"}
    proposals = _bucket(home) / "proposals"
    proposals.mkdir()
    text = merge_proposal_text("merge-aa000006", [A, B], B)
    (proposals / "merge-aa000006.yaml").write_text(text + "cluster_id: merge-aa000006\n", encoding="utf-8")
    clusters = _answered(home, "bucket", {"scope": "skill", "name": "s"})["clusters"]
    assert [c["cluster_id"] for c in clusters] == ["merge-aa000006"]


@pytest.mark.parametrize("content, frontmatter, body", [
    ("---\nid: lrn-aa000001\nstatus: pending\n---\n\nno sections here\n",
     {"id": "lrn-aa000001", "status": "pending"}, "\nno sections here\n"),
    ("---\n- not\n- a map\n---\nbody\n", None, "body\n"),
    ("---\nid: [unclosed\n---\nbody\n", None, "body\n"),
    ("no header at all\n", None, "no header at all\n"),
    ("---\nid: x\nnever closed\n", None, "---\nid: x\nnever closed\n"),
])
def test_a_lesson_that_does_not_read_gives_its_salvage_layers(home, content, frontmatter, body):
    """09 §5: a degraded page, never an error. Mutations: section-parse
    the body -> red; give a header that is not a mapping -> red."""
    path = _bucket(home) / "pending" / f"{A}.md"
    path.write_text(content, encoding="utf-8")
    got = _answered(home, "record", {"record_id": A})
    assert got["record"] is None
    assert got["salvage"] == {"record_id": A, "path": str(path), "frontmatter": frontmatter, "raw_body": body}
    assert got["location"]["path"] == str(path) and got["place"]["label"] == "s"
    assert "queue" not in got and "proposal" not in got


def test_undecodable_bytes_give_a_best_effort_body_and_no_header(home):
    """Mutation: give the garbled header too -> red."""
    path = _bucket(home) / "pending" / f"{A}.md"
    path.write_bytes(b"---\nid: x\n---\n\xff body\n")
    got = _answered(home, "record", {"record_id": A})
    assert got["salvage"]["frontmatter"] is None
    assert got["salvage"]["raw_body"] == "---\nid: x\n---\n� body\n"


def test_a_header_date_arrives_as_the_text_the_page_showed(home):
    """A YAML date is not JSON: it arrives as its `str()`, which is what
    the page printed for it before. Mutation: drop the conversion -> the
    read fails, red."""
    path = _bucket(home) / "pending" / f"{A}.md"
    path.write_text("---\nid: lrn-aa000001\ncreated_at: 2026-07-01\n7: seven\n---\nbody\n", encoding="utf-8")
    got = _answered(home, "record", {"record_id": A})
    assert got["salvage"]["frontmatter"] == {"id": "lrn-aa000001", "created_at": "2026-07-01", "7": "seven"}


def test_the_queue_carries_the_list_command_s_refusal(tmp_path, monkeypatch, capsys):
    """A folder that is not a repository still holds lessons: the page
    shows the lesson and builds its row itself, as it did when `list
    --json` refused. Mutation: drop the queue's own gate -> red."""
    folder = tmp_path / "plain-folder"
    pending = folder / "skills" / "s" / "pending"
    pending.mkdir(parents=True)
    from self_learn.records import Record

    make_behavior(record_id=A).write(pending / f"{A}.md")
    Record.from_path(pending / f"{A}.md")  # control: the lesson reads
    monkeypatch.setenv("SELF_LEARN_HOME", str(folder))
    capsys.readouterr()
    assert cli.main(["list", "--json"]) == cli.EXIT_NO_HOME
    list_err = capsys.readouterr().err.strip()
    got = _answered(folder, "record", {"record_id": A})
    assert got["record"]["id"] == A
    assert got["queue"] == {"error": list_err}


# ---------------------------------------------------------------- lessons


def test_lessons_answers_many_at_once_with_what_was_asked(home):
    """Mutations: read the lesson when only its place was asked -> red;
    drop the unknown id -> red."""
    (_bucket(home) / "proposals").mkdir()
    (_bucket(home) / "proposals" / f"{A}.yaml").write_text(PROPOSAL, encoding="utf-8")
    bare = _answered(home, "lessons", {"record_ids": [A, "lrn-ffffffff"]})
    assert bare == {A: {"location": _answered(home, "locate", {"record_id": A})}, "lrn-ffffffff": None}
    full = _answered(home, "lessons", {"record_ids": [A, B], "records": True, "proposals": True})
    assert full[A]["record"]["title"] == "About to edit the store."
    assert full[A]["proposal"]["destination"] == "claude-md" and full[A]["proposal_error"] is None
    assert full[B]["proposal"] is None and full[B]["record"]["id"] == B


def test_lessons_gives_null_for_a_lesson_that_does_not_read(home):
    """Mutation: fail the whole read for one bad lesson -> red."""
    (_bucket(home) / "pending" / f"{A}.md").write_text("garbage", encoding="utf-8")
    got = _answered(home, "lessons", {"record_ids": [A, B], "records": True})
    assert got[A]["record"] is None and got[A]["location"]["bucket_name"] == "s"
    assert got[B]["record"]["id"] == B


# ---------------------------------------------------------------- buckets


def test_buckets_lists_each_with_its_place_and_project_folder(env, home):
    """Mutation: leave out `project_path` -> red."""
    create_record(home, make_knowledge(scope="project", record_id=C), project_path=env.host)
    rows = _answered(home, "buckets")
    assert [(r["scope"], r["name"]) for r in rows] == [
        ("skill", "s"), ("project", rows[1]["name"]), ("user", "user")]
    project = rows[1]
    assert project["project_path"] == str(env.host)
    assert project["place"]["label"] == "host-repo"
    assert rows[2]["place"]["label"] == "Your instructions" and rows[2]["project_path"] is None
    assert rows[0]["path"] == str(_bucket(home))


def test_a_bucket_is_named_by_scope_and_name(home):
    """A skill may be called `user`. Mutation: match on the name alone
    -> the skill answers for the user bucket, red."""
    (home / "skills" / "user").mkdir()
    (home / "skills" / "user" / "proposals").mkdir()
    (home / "skills" / "user" / "proposals" / "merge-aa000009.yaml").write_text(
        merge_proposal_text("merge-aa000009", [A, B], A), encoding="utf-8")
    skill = _answered(home, "bucket", {"scope": "skill", "name": "user"})
    assert skill["path"] == str(home / "skills" / "user") and len(skill["clusters"]) == 1
    user = _answered(home, "bucket", {"scope": "user", "name": "user"})
    assert user["path"] == str(home / "user") and user["clusters"] == []
    assert _answered(home, "bucket", {"scope": "project", "name": "user"}) is None


def test_the_bucket_read_gives_what_its_page_lists(user_skill_home):
    """One read for the bucket page: the same-named rows of `list --json
    --include-deferred`, which of them live in THIS (scope, name) bucket,
    and each member's proposal. Mutations: count a same-named skill's
    lesson as a member -> red; read a proposal for a row without one ->
    red."""
    home = user_skill_home
    create_record(home, make_behavior(scope="skill:user", record_id="lrn-dd000001"))
    create_record(home, make_behavior(scope="user", record_id="lrn-dd000002"))
    create_record(home, make_behavior(scope="user", record_id="lrn-dd000003"))
    (home / "user" / "proposals").mkdir(exist_ok=True)
    (home / "user" / "proposals" / "lrn-dd000002.yaml").write_text(PROPOSAL, encoding="utf-8")
    got = _answered(home, "bucket", {"scope": "user", "name": "user", "queue": True, "clusters": False})
    assert "clusters" not in got
    queue = got["queue"]
    assert {r["id"] for r in queue["rows"]} == {"lrn-dd000001", "lrn-dd000002", "lrn-dd000003"}
    assert sorted(queue["members"]) == ["lrn-dd000002", "lrn-dd000003"]
    assert queue["proposals"] == {"lrn-dd000002": _answered(
        home, "lessons", {"record_ids": ["lrn-dd000002"], "proposals": True})["lrn-dd000002"]["proposal"]}


def test_the_bucket_read_places_and_reads_lessons_asked_for(home):
    """`bucket_later`'s archive: existence and the lessons in one read.
    Mutation: drop `lesson_ids` -> red."""
    got = _answered(home, "bucket", {"scope": "skill", "name": "s", "clusters": False,
                                     "lesson_ids": [A, "lrn-ffffffff"]})
    assert got["lessons"] == _answered(home, "lessons", {"record_ids": [A, "lrn-ffffffff"], "records": True})
    assert got["lessons"][A]["record"]["id"] == A  # control


# ------------------------------------------------------------ the listener


@requires.unix_socket
def test_the_listener_answers_the_new_reads(home, monkeypatch):
    """The whole way over the socket. Mutation: leave a read out of
    `READS` -> no answer, red. Independent of whether this checkout's
    code changed since the session imported it (the listener refuses on
    stale code): the stale-code state is pinned fresh."""
    monkeypatch.setattr(reads, "_stale_state", {"at": None, "stale": False, "loaded": None, "seen": None})
    listener = reads.start(home)
    assert listener is not None
    try:
        got = wire.ask(home, "record", {"record_id": A})
        assert got is not None and got.error is None
        assert got.data == _answered(home, "record", {"record_id": A})
        assert wire.ask(home, "locate", {"record_id": "lrn-ffffffff"}) == wire.Answer(data=None)
    finally:
        listener.close()
