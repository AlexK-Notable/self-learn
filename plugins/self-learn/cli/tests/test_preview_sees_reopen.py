"""W-316: the batch preview sees a `reopen` earlier in the same sheet.

``[reopen X, route X]`` corrects a wrong reject or retirement. `batch.run`
applies both lines, but `batch.dry_run` previewed the route against the
lesson as it is on disk, still closed, and called it refused. The overseer
does not record a correction whose preview refuses a line, so it lost the
whole decision. Each preview here is compared with the run of the same
sheet. Sandbox ledgers only; no model is called.
"""

from __future__ import annotations

import pytest

from self_learn import batch, steward, verbs
from self_learn.ledger_ops import find_record_path
from self_learn.overseer import run as overseer_run
from self_learn.records import Record
from support import git, last_verb_sha

from test_preview_sees_revise import (  # noqa: F401 -- `env` is a fixture
    ACTORS,
    ONE,
    TRIGGER_TWO,
    TWO,
    X,
    Y,
    _as_run,
    _ran,
    _revise,
    _route,
    _seed,
    _sheet,
    _shown,
    env,
)

REOPEN = {"id": X, "verb": "reopen"}
NEW_WORDS = {"trigger": "About to do X.", "instruction": "Another way.", "because": "clearer"}


def _reject(env):
    verbs.reject(env.ledger, X, no_push=True, by="steward")


def _retire(env):
    verbs.retire(env.ledger, X, covered_by="skill-md:s", no_push=True)


def _status(env, rid=X):
    return Record.from_path(find_record_path(env.ledger, rid)).status


@pytest.mark.parametrize("actor", ACTORS)
@pytest.mark.parametrize("close", [_reject, _retire], ids=["rejected", "retired"])
def test_a_route_after_a_reopen_previews_as_it_runs(env, tmp_path, monkeypatch, actor, close):
    monkeypatch.setattr(verbs, "person_reject_case", lambda *a, **k: "")
    _seed(env, X)
    close(env)
    closed = _status(env)
    (alone,) = batch.dry_run(env.ledger, _sheet(tmp_path, [_route(X)]), actor=actor).items
    assert (alone.state, alone.kind) == ("would-refuse", "status")  # control: it is closed
    sheet = _sheet(tmp_path, [REOPEN, _route(X)])
    head = last_verb_sha(env.ledger)

    preview = batch.dry_run(env.ledger, sheet, actor=actor)

    assert _shown(preview) == [("reopen", "would-apply", None), ("route", "would-apply", None)]
    assert "+" in preview.items[1].route_preview["diff"]["unified"]  # the line it would write
    # nothing was written, and the next preview starts from the disk again
    assert (_status(env), last_verb_sha(env.ledger)) == (closed, head)
    assert git(env.ledger, "status", "--porcelain").stdout == ""
    (alone,) = batch.dry_run(env.ledger, _sheet(tmp_path, [_route(X)]), actor=actor).items
    assert alone.kind == "status"

    result = batch.run(env.ledger, sheet, no_push=True, actor=actor)
    assert _ran(result) == _as_run(_shown(preview))
    assert _status(env) == "routed"


@pytest.mark.parametrize(
    "after, shown",
    [
        ([{"id": X, "verb": "reject"}], [("would-apply", None)]),
        ([{"id": X, "verb": "defer"}], [("would-apply", None)]),
        ([{"id": X, "verb": "retire", "covered_by": "skill-md:s"}], [("would-apply", None)]),
        ([{"id": X, "verb": "supersede", "new_id": Y}], [("would-apply", None)]),
        ([{"id": Y, "verb": "supersede", "new_id": X}], [("would-apply", None)]),
        ([{"id": X, "verb": "rescope", "to": "user"}], [("would-apply", None)]),
        ([{"id": X, "verb": "replace", **NEW_WORDS}],
         [("would-apply", None)]),
        ([_revise(X, "Instruction", ONE), _route(X)], [("would-apply", None), ("would-apply", None)]),
        ([REOPEN], [("already-applied", None)]),
        # real refusals, which the reopen does not lift
        ([_route(X)], [("would-refuse", "bad-line")]),  # its two-line Instruction (S-79)
        ([_route(X, "claude-md:bogus")], [("would-refuse", "bad-line")]),
        ([_revise(X, "Instruction", ONE), _revise(X, "Trigger", TRIGGER_TWO), _route(X)],
         [("would-apply", None), ("would-apply", None), ("would-refuse", "bad-line")]),
        ([{"id": X, "verb": "undefer"}], [("would-refuse", "status")]),
        ([{"id": X, "verb": "restate", **NEW_WORDS}],
         [("would-refuse", "bad-line")]),
    ],
    ids=["reject", "defer", "retire", "supersede", "superseded-by-it", "rescope", "replace",
         "revise-route", "reopen-again", "route-cut", "route-bad-dest", "revise-route-cut", "undefer", "restate"],
)
@pytest.mark.parametrize("close", [_reject, _retire], ids=["rejected", "retired"])
def test_every_verb_after_a_reopen_previews_as_it_runs(env, tmp_path, close, after, shown):
    _seed(env, X, instruction=TWO)
    _seed(env, Y)
    close(env)
    sheet = _sheet(tmp_path, [REOPEN, *after])

    preview = batch.dry_run(env.ledger, sheet)
    result = batch.run(env.ledger, sheet, no_push=True)

    assert [(i.state, i.kind) for i in preview.items] == [("would-apply", None), *shown], preview.items
    assert _ran(result) == _as_run(_shown(preview))


def test_a_refused_reopen_lifts_nothing(env, tmp_path):
    """A placed lesson cannot be reopened, so the line after it is previewed
    against the lesson as it is."""
    _seed(env, X)
    verbs.route(env.ledger, X, dest="skill-md", no_push=True)
    preview = batch.dry_run(env.ledger, _sheet(tmp_path, [REOPEN, {"id": X, "verb": "reject"}]))
    assert [(i.state, i.kind) for i in preview.items] == [("would-refuse", "status")] * 2


def test_the_runners_read_the_pair_as_the_ledger_will(env, tmp_path):
    """The steward used to excuse any status refusal after a reopen, and the
    overseer dropped the whole correction for it. Both now take the preview
    at its word: the good pair stands, a pair with a bad second line does
    not reopen the lesson alone."""
    _seed(env, X)
    verbs.reject(env.ledger, X, no_push=True, by="steward")
    case = tmp_path / "case.yaml"
    case.write_text("kind: reconsider\n", encoding="utf-8")
    good = _sheet(tmp_path, [REOPEN, _route(X)])
    bad = _sheet(tmp_path, [REOPEN, _route(X, "claude-md:bogus")], "bad.yaml")

    shown = batch.dry_run(env.ledger, good, actor="overseer")
    overseer_run._refuse_doomed_reconsider(case, "case-0000aaaa", shown)  # does not raise
    assert steward._held_refusals(shown) == []

    shown = batch.dry_run(env.ledger, bad, actor="overseer")
    assert [i.n for i in overseer_run._preview_refusals(shown)] == [2]
    with pytest.raises(overseer_run.OverseerError, match="item 2"):
        overseer_run._refuse_doomed_reconsider(case, "case-0000aaaa", shown)
    assert [row["n"] for row in steward._held_refusals(shown)] == [2]
