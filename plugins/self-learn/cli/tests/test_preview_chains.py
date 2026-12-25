"""W-316: a sheet with several lines for one lesson previews as it runs.

Each line leaves the ledger changed for the next one: the lesson's status,
its bucket, and the proposal files the verb sweeps. The preview carried only
the lesson a `reopen` or a `revise` left, so a later line could preview clean
and be refused at the run, or the reverse. Every test here previews a sheet,
runs the same sheet, and compares the two line by line: the state, the kind,
and the words of a refusal. Sandbox ledgers only; no model is called.
"""

from __future__ import annotations

import pytest

from self_learn import batch, ledger_ops, verbs
from self_learn.ledger_ops import create_record, find_record_path, write_proposal
from self_learn.records import Record
from support import commit_all, git, last_verb_sha, make_behavior, make_env, merge_proposal_text, proposal_dict

from test_preview_sees_revise import ACTORS, X, Y, _as_run, _ran, _revise, _route, _seed, _sheet, _shown
from test_route_hook import TRIGGER, hook_proposal

REOPEN = {"id": X, "verb": "reopen"}
REJECT = {"id": X, "verb": "reject"}
DEFER = {"id": X, "verb": "defer"}
UNDEFER = {"id": X, "verb": "undefer"}
RETIRE = {"id": X, "verb": "retire", "covered_by": "skill-md:s"}
TO_REF = {"id": X, "verb": "route", "dest": "reference:other.md"}
TO_T = {"id": X, "verb": "rescope", "to": "skill:t"}
NEW_WORDS = {"trigger": "About to do X.", "instruction": "Another way.", "because": "clearer"}
OK, DONE, STATUS = "would-apply", "already-applied", "would-refuse"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    sandbox = make_env(tmp_path, skills=("s", "t"))
    monkeypatch.setenv("SELF_LEARN_HOME", str(sandbox.ledger))
    return sandbox


def _snapshot(home):
    return {
        str(p.relative_to(home)): p.read_bytes()
        for p in sorted(home.rglob("*")) if p.is_file() and ".git" not in p.parts
    }


def _both(env, tmp_path, items, *, actor="human", **kwargs):
    """Preview *items*, check it wrote nothing, run them, compare. Returns
    the preview's items."""
    sheet = _sheet(tmp_path, items)
    before, head = _snapshot(env.ledger), last_verb_sha(env.ledger)
    preview = batch.dry_run(env.ledger, sheet, actor=actor, **kwargs)
    assert (_snapshot(env.ledger), last_verb_sha(env.ledger)) == (before, head)
    result = batch.run(env.ledger, sheet, no_push=True, actor=actor, **kwargs)
    shown = [(i.verb, i.state, i.detail) for i in preview.items]
    ran = [(i.verb, i.state, i.detail) for i in result.items]
    assert _ran(result) == _as_run(_shown(preview)), (shown, ran)
    for line, done in zip(preview.items, result.items):
        if line.state == "would-refuse":
            assert line.detail == done.detail
    return preview.items


def _states(items):
    return [i.state for i in items]


# --------------------------------------------- the lesson each line leaves


@pytest.mark.parametrize(
    "lines, states",
    [
        ([REOPEN, RETIRE, _route(X)], [OK, OK, STATUS]),
        ([REOPEN, DEFER, UNDEFER], [OK, OK, OK]),
        ([REOPEN, DEFER, UNDEFER, _route(X)], [OK, OK, OK, OK]),
        ([REOPEN, DEFER, _route(X)], [OK, OK, OK]),
        ([REOPEN, DEFER, DEFER], [OK, OK, DONE]),
        ([REOPEN, DEFER, UNDEFER, UNDEFER], [OK, OK, OK, DONE]),
        ([REOPEN, REJECT, _route(X)], [OK, OK, STATUS]),
        ([REOPEN, REJECT, REOPEN, _route(X)], [OK, OK, OK, OK]),
        ([REOPEN, RETIRE, REOPEN, _route(X)], [OK, OK, OK, OK]),
        ([REOPEN, {"id": X, "verb": "supersede", "new_id": Y}, _route(X)], [OK, OK, STATUS]),
        ([REOPEN, {"id": X, "verb": "supersede", "new_id": Y}, REOPEN], [OK, OK, STATUS]),
        ([REOPEN, _route(X), REJECT], [OK, OK, STATUS]),
        ([REOPEN, _route(X), _route(X)], [OK, OK, DONE]),
        ([REOPEN, _route(X), RETIRE, _route(X)], [OK, OK, OK, STATUS]),
        ([REOPEN, _route(X), RETIRE, REOPEN, _route(X)], [OK] * 5),
        ([REOPEN, _route(X), _revise(X, "Instruction", "Other words.")], [OK, OK, STATUS]),
        ([REOPEN, {"id": X, "verb": "replace", **NEW_WORDS}, REJECT], [OK, OK, STATUS]),
        ([REOPEN, {"id": X, "verb": "replace", **NEW_WORDS},
          {"id": X, "verb": "replace", **NEW_WORDS}], [OK, OK, DONE]),
        ([{"id": Y, "verb": "reject"}, REOPEN, {"id": X, "verb": "supersede", "new_id": Y}],
         [OK, OK, STATUS]),
        ([REOPEN, {"id": Y, "verb": "replace", "also": [X], **NEW_WORDS}, _route(X)],
         [OK, OK, STATUS]),
        ([REOPEN, RETIRE, {"id": X, "verb": "restate", **NEW_WORDS}], [OK, OK, OK]),
    ],
    ids=lambda v: "-".join(
        f"{i['verb']}{'' if i['id'] == X else 'Y'}" for i in v
    ) if isinstance(v[0], dict) else "",
)
def test_a_chain_of_status_changes_previews_as_it_runs(env, tmp_path, lines, states):
    _seed(env, X)
    _seed(env, Y)
    verbs.reject(env.ledger, X, no_push=True, by="steward")
    assert _states(_both(env, tmp_path, lines)) == states


@pytest.mark.parametrize("actor", ACTORS)
def test_the_two_reported_chains_hold_for_every_runner(env, tmp_path, actor):
    _seed(env, X)
    verbs.reject(env.ledger, X, no_push=True, by="steward")
    items = [REOPEN, DEFER, UNDEFER, RETIRE, _route(X)]
    assert _states(_both(env, tmp_path, items, actor=actor)) == [OK, OK, OK, OK, STATUS]


def test_a_route_that_completes_a_supersession_closes_the_old_lesson(env, tmp_path):
    _seed(env, Y)
    new = make_behavior(record_id=X)
    new.set_supersedes(Y)
    create_record(env.ledger, new)
    commit_all(env.ledger, "seed the successor")
    items = [
        _route(X), {"id": Y, "verb": "supersede", "new_id": X}, {"id": Y, "verb": "reject"},
    ]
    assert _states(_both(env, tmp_path, items)) == [OK, DONE, STATUS]


@pytest.mark.parametrize("staged", [False, True], ids=["recorded", "staged"])
@pytest.mark.parametrize(
    "lines, states",
    [
        ([REJECT, _route(X, "claude-md")], [OK, STATUS]),
        ([REJECT, REOPEN, _route(X, "claude-md")], [OK, OK, OK]),
        ([REJECT, REOPEN, TO_T, _route(X)], [OK] * 4),
        ([DEFER, _route(X)], [OK, OK]),
        ([RETIRE, REOPEN, _route(X)], [OK, OK, OK]),
        ([TO_REF, REJECT, _route(X)], [OK, OK, STATUS]),
        ([TO_REF, TO_REF], [OK, DONE]),
    ],
    ids=lambda v: "-".join(i["verb"] for i in v) if isinstance(v[0], dict) else "",
)
def test_a_placed_lesson_under_a_reconsider_case_previews_as_it_runs(
    env, tmp_path, lines, states, staged
):
    """Under the case a placed lesson may be rejected, deferred or moved; once
    a line has done that, the case no longer changes what the next one may do."""
    from test_u3b_steward_authority import _case, _record_case, _route_through_a_case

    prior = _route_through_a_case(env.ledger, tmp_path, X)
    data = _case([X], "route", "route")
    data.update(kind="reconsider", supersedes=prior)
    case = _record_case(env.ledger, tmp_path, data)
    sheet = _sheet(tmp_path, lines)
    if staged:  # as the steward and the overseer preview: the case is not recorded yet
        early = batch.dry_run(env.ledger, sheet, reconsidered={X})
        assert _states(early.items) == states
    sheet.case = case
    preview = batch.dry_run(env.ledger, sheet)
    result = batch.run(env.ledger, sheet, no_push=True)
    assert _states(preview.items) == states
    assert _ran(result) == _as_run(_shown(preview))


def test_a_moved_lesson_is_previewed_in_its_new_bucket(env, tmp_path):
    _seed(env, X)
    verbs.reject(env.ledger, X, no_push=True, by="steward")
    back = {**TO_T, "to": "skill:s"}
    items = _both(env, tmp_path, [REOPEN, TO_T, TO_T, back, TO_T, _route(X)])
    assert _states(items) == [OK, OK, DONE, OK, OK, OK]
    target = items[-1].route_preview["target"]
    assert X in open(target, encoding="utf-8").read()  # the file the run wrote
    assert "/t/" in target


def test_a_lesson_moved_to_a_new_project_bucket_routes_there(env, tmp_path):
    """The run's move stamps the bucket with its project's path; the route
    after it cannot resolve a file without one."""
    project = env.host
    _seed(env, X)
    items = _both(env, tmp_path, [
        {"id": X, "verb": "rehome", "to": str(project)}, _route(X, "claude-md"),
    ])
    assert _states(items) == [OK, OK]
    assert X in (project / "CLAUDE.md").read_text(encoding="utf-8")


def _annotations(env):
    """X placed with an open follow-up; Y a rejected lesson. Returns a
    suspect event raised against X."""
    from test_u_verbs import spool_suspect

    _seed(env, Y)
    verbs.reject(env.ledger, Y, no_push=True, by="steward")
    _seed(env, X)
    verbs.route(env.ledger, X, dest="skill-md", no_push=True, follow_up={"action": "later"})
    nonce = spool_suspect(env.ledger, X)
    return nonce


NOTE = {"id": X, "verb": "note", "append": "seen again", "key": "k1"}
HELD = {"id": X, "verb": "confirm-held"}
LINK = {"id": X, "verb": "link-contradicts", "target": Y}
FOLLOWED = {"id": X, "verb": "followup-done"}
CONFIRM = {"id": X, "verb": "confirm-recurrence", "event": None}
DISMISS = {"id": X, "verb": "dismiss-suspect", "event": None, "why": "misjudged-match"}
RESTATE_Y = {"id": Y, "verb": "restate", **NEW_WORDS}
NO_PREMISES = {"id": X, "verb": "premises", "action": "set", "premises": [], "because": "none"}


@pytest.mark.parametrize(
    "lines, states",
    [
        ([NOTE, NOTE], [OK, DONE]),
        ([HELD, HELD], [OK, DONE]),
        ([LINK, LINK], [OK, DONE]),
        ([FOLLOWED, FOLLOWED], [OK, DONE]),
        ([CONFIRM, CONFIRM], [OK, DONE]),
        ([DISMISS, DISMISS], [OK, DONE]),
        ([CONFIRM, DISMISS], [OK, STATUS]),
        ([RESTATE_Y, RESTATE_Y], [OK, DONE]),
        ([NO_PREMISES, NO_PREMISES], [OK, DONE]),
        ([RETIRE, HELD], [OK, STATUS]),
    ],
    ids=lambda v: "-".join(i["verb"] for i in v) if isinstance(v[0], dict) else "",
)
def test_a_line_that_only_annotates_a_lesson_is_carried_too(env, tmp_path, lines, states):
    nonce = _annotations(env)
    items = [{**i, "event": nonce} if "event" in i else i for i in lines]
    assert _states(_both(env, tmp_path, items)) == states


def test_a_premise_set_by_one_line_is_there_for_the_next(env, tmp_path):
    """The second line's refusal names the premise the first one wrote."""
    _annotations(env)
    items = _both(env, tmp_path, [
        {**NO_PREMISES, "premises": [{"id": "p1", "claim": "one store", "probe": None}]},
        {"id": X, "verb": "premises", "action": "rebaseline", "ids": ["p1"], "because": "again"},
    ])
    assert _states(items) == [OK, STATUS] and "has no probe" in items[1].detail


# --------------------------------------------- the proposals a line sweeps


def _rejected_with(env, proposal, **seed):
    """X rejected, with a proposal file a later analysis left behind."""
    _seed(env, X, **seed)
    write_proposal(env.ledger, X, proposal)
    path = find_record_path(env.ledger, X).parent.parent / "proposals" / f"{X}.yaml"
    text = path.read_text(encoding="utf-8")
    verbs.reject(env.ledger, X, no_push=True, by="steward")
    assert not path.exists()
    path.write_text(text, encoding="utf-8")
    commit_all(env.ledger, "a stale proposal reappears")
    return path


@pytest.mark.parametrize("actor", ACTORS)
@pytest.mark.parametrize("sweeper", [[], [DEFER, UNDEFER]], ids=["", "deferred"])
def test_a_route_with_no_dest_cannot_use_a_swept_proposal(env, tmp_path, actor, sweeper):
    _rejected_with(env, proposal_dict())
    items = _both(env, tmp_path, [REOPEN, *sweeper, {"id": X, "verb": "route"}], actor=actor)
    assert items[-1].state == STATUS and "no proposal" in items[-1].detail.lower()


def test_a_route_with_no_dest_still_uses_a_proposal_nothing_sweeps(env, tmp_path):
    """The control: a deferral keeps the proposal, and so does a revise."""
    _seed(env, X)
    write_proposal(env.ledger, X, proposal_dict())
    commit_all(env.ledger, "a proposal")
    items = _both(env, tmp_path, [DEFER, UNDEFER, _revise(X, "Instruction", "Other words."),
                                  {"id": X, "verb": "route"}])
    assert _states(items) == [OK] * 4


def test_a_move_sweeps_the_proposal_too(env, tmp_path):
    _seed(env, X)
    write_proposal(env.ledger, X, proposal_dict())
    commit_all(env.ledger, "a proposal")
    items = _both(env, tmp_path, [TO_T, {"id": X, "verb": "route"}])
    assert _states(items) == [OK, STATUS]


def test_a_rules_route_does_not_inherit_the_globs_of_a_swept_proposal(env, tmp_path):
    project = env.host
    (project / "a.py").write_text("x\n", encoding="utf-8")
    commit_all(project, "a file")
    create_record(env.ledger, make_behavior(record_id=X, scope="project"), project_path=project)
    commit_all(env.ledger, "seed a project lesson")
    verbs.reject(env.ledger, X, no_push=True, by="steward")
    bucket = find_record_path(env.ledger, X).parent.parent
    (bucket / "proposals").mkdir(exist_ok=True)
    ledger_ops._dump_yaml(
        proposal_dict(scope="project", destination="claude-md", variant="rules",
                      rules_topic="py", rules_paths=["*.py"]),
        bucket / "proposals" / f"{X}.yaml",
    )
    commit_all(env.ledger, "a stale rules proposal")
    route = _route(X, "claude-md:rules:py")
    with ledger_ops.acting_as("human", env.ledger):
        got = verbs._resolve_destination(bucket, X, "claude-md:rules:py")
    assert got.rules_paths == ["*.py"]  # control: on disk the globs are inherited

    seen = []
    real = verbs._resolve_target

    def spy(*args, **kwargs):
        seen.append(kwargs.get("rules_paths"))
        return real(*args, **kwargs)

    verbs._resolve_target = spy
    try:
        items = _both(env, tmp_path, [REOPEN, route])
    finally:
        verbs._resolve_target = real
    assert _states(items) == [OK, OK]
    assert seen and not any(seen)  # neither the preview nor the run had globs
    assert (Record.from_path(find_record_path(env.ledger, X)).routing or {}).get("rules_paths") is None


@pytest.mark.parametrize("actor", ["steward", "overseer"])
def test_a_hook_route_cannot_use_a_swept_hook_proposal(env, tmp_path, actor):
    _rejected_with(env, hook_proposal(), trigger=TRIGGER)
    items = _both(env, tmp_path, [REOPEN, _route(X, "hook")], actor=actor)
    assert _states(items) == [OK, STATUS]


CLUSTER = "merge-0e0b0000"


def _cluster(env):
    _seed(env, X)
    _seed(env, Y)
    folder = find_record_path(env.ledger, X).parent.parent / "proposals"
    folder.mkdir(exist_ok=True)
    (folder / f"{CLUSTER}.yaml").write_text(
        merge_proposal_text(CLUSTER, [X, Y], X), encoding="utf-8"
    )
    commit_all(env.ledger, "a merge proposal")


MERGE = {**_route(X), "collapse": CLUSTER}


@pytest.mark.parametrize(
    "before, states",
    [
        ([], [OK]),
        ([{"id": Y, "verb": "reject"}], [OK, STATUS]),
        ([REJECT, REOPEN], [OK, OK, STATUS]),
        ([{"id": Y, "verb": "defer"}], [OK, OK]),
        ([{**TO_T, "id": Y}], [OK, STATUS]),
    ],
    ids=["alone", "member-rejected", "reopened", "member-deferred", "member-moved"],
)
def test_a_merge_after_other_lines_previews_as_it_runs(env, tmp_path, before, states):
    _cluster(env)
    assert _states(_both(env, tmp_path, [*before, MERGE])) == states


def test_the_lessons_a_merge_takes_in_are_closed_for_the_next_line(env, tmp_path):
    _cluster(env)
    assert _states(_both(env, tmp_path, [MERGE, _route(Y)])) == [OK, STATUS]


def test_a_merge_that_names_no_proposal_is_refused_in_the_preview(env, tmp_path):
    _seed(env, X)
    assert _states(_both(env, tmp_path, [MERGE])) == [STATUS]


def test_nothing_of_a_preview_is_left_for_the_next_reader(env, tmp_path):
    path = _rejected_with(env, proposal_dict())
    sheet = _sheet(tmp_path, [REOPEN, TO_T, _route(X)])
    assert batch.dry_run(env.ledger, sheet).ok
    assert find_record_path(env.ledger, X) == path.parent.parent / "resolved" / f"{X}.md"
    assert verbs._resolve_destination(path.parent.parent, X, None).destination == "skill-md"
    assert git(env.ledger, "status", "--porcelain").stdout == ""
