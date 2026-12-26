"""The findings are the last step of a night. A night that never gets to them
says so, and only the findings' own run may say anything else."""

import json
import os

import pytest

from self_learn.portrait import findings_write, job
from self_learn.primitives import locks
from support import make_home


@pytest.fixture
def night(tmp_path, monkeypatch):
    """One nightly run in which every step does nothing, or what a test says."""
    home = make_home(tmp_path)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    ran = []
    ok = {"problem": None, "stopped": False}
    steps = {"read": ok, "looked": {**ok, "calls": 0}, "words": ok, "links": ok}

    def step(name):
        def run(*_args, **_kw):
            if isinstance(steps[name], Exception):
                raise steps[name]
            return dict(steps[name])
        return run

    monkeypatch.setattr(job.reader, "read", step("read"))
    monkeypatch.setattr(job.foresight, "guess", lambda *_a, **_kw: 0)
    monkeypatch.setattr(job.misses, "look", step("looked"))
    monkeypatch.setattr(job.fit, "refresh", step("words"))
    monkeypatch.setattr(job.links, "refresh", step("links"))
    monkeypatch.setattr(job, "worth_distilling", lambda *_a: False)
    monkeypatch.setattr(findings_write, "run", lambda home, **kw: ran.append(kw["kind"]) or {"problem": None})

    def go(nightly=True, say=lambda _line: None, **changed):
        steps.update(changed)
        try:
            go.done = job.run(home, now=1e9, nightly=nightly, say=say)
        except ZeroDivisionError:
            pass
        state = findings_write.cache_dir(home) / "findings-state.json"
        return ran, json.loads(state.read_text())["reason"] if state.exists() else None

    go.home, go.ran = home, ran
    return go


def test_a_whole_night_ends_with_the_findings(night):
    assert night() == (["night"], None)


def test_a_run_by_hand_leaves_them_alone(night):
    assert night(nightly=False) == ([], None)


@pytest.mark.parametrize("changed", [
    {"read": {"problem": "The reading failed."}},
    {"read": ZeroDivisionError()},
    {"read": {"problem": None, "skipped": 3}},
    {"looked": {"problem": "No login.", "stopped": True, "calls": 0}},
    {"words": {"problem": "No quota.", "stopped": True}},
    {"links": {"problem": "No login.", "stopped": True}},
], ids=["reading-failed", "error", "part-passed-over", "no-login", "no-quota", "sorting-stopped"])
def test_a_night_cut_short_says_it_did_not_get_to_them(night, changed):
    assert night(**changed) == ([], "earlier_step")


def _raises(*_args, **_kw):
    raise RuntimeError("the findings broke")


@pytest.mark.parametrize("goes", [_raises, lambda *_a, **_kw: {"problem": "The model was unavailable."}], ids=["an error", "a problem"])
def test_trouble_with_the_findings_is_none_of_the_nights(night, monkeypatch, goes):
    monkeypatch.setattr(findings_write, "run", goes)
    _ran, reason = night()
    assert (night.done["status"], night.done["problem"], "reason" in night.done) == ("ok", None, False)
    assert json.loads((job.cache_dir(night.home) / "state.json").read_text())["problem"] is None
    assert reason == ("error" if goes is _raises else None)  # its own run notes what it comes back with
    assert night.done["findings"]["problem"]


@pytest.mark.parametrize("skips", [False, True], ids=["the state noted", "the state not noted"])
def test_a_listener_who_is_gone_does_not_make_it_the_nights_trouble(night, monkeypatch, skips):
    def say(line):
        if "findings" in line:
            raise BrokenPipeError
    monkeypatch.setattr(findings_write, "run", _raises)
    if skips:
        monkeypatch.setattr(findings_write, "skipped", _raises)
    _ran, reason = night(say=say)
    assert (night.done["status"], reason) == ("ok", None if skips else "error")
    assert json.loads((job.cache_dir(night.home) / "state.json").read_text())["problem"] is None


def test_a_night_that_cannot_note_its_skipping_still_ends(night, monkeypatch):
    monkeypatch.setattr(findings_write, "skipped", _raises)
    night(links={"problem": "No login.", "stopped": True})
    assert night.done["problem"] == "No login."


@pytest.mark.parametrize("held", [True, False])
@pytest.mark.parametrize("starts", [job.run, job.refresh_words], ids=["a night", "by hand"])
def test_one_reading_at_a_time_under_any_name_of_the_ledger(night, monkeypatch, tmp_path, starts, held):
    called = []
    for module, name in ((job.reader, "read"), (job.misses, "look")):
        monkeypatch.setattr(module, name, lambda *_a, **_kw: called.append(1) or {"problem": None, "stopped": False, "calls": 0})
    monkeypatch.setattr(job.misses, "waiting", lambda _home: [])
    monkeypatch.setattr(job.misses, "describe", lambda *_a: "")
    monkeypatch.setattr(job.fit, "describe", lambda *_a: "")
    alias = tmp_path / "alias"
    alias.symlink_to(night.home, target_is_directory=True)
    lock = findings_write.pass_lock(night.home)
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if held:
            with locks.acquire(fd, path=lock.with_name("elsewhere"), wait=0), pytest.raises(job.Busy):
                starts(alias)
            assert called == []
        else:
            starts(alias)
            assert called
    finally:
        os.close(fd)
