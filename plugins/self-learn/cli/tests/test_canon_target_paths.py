"""A proposal may say which file and line already covers its lesson
(`gates.g0.canon.target`, `<absolute path>:<line>`). Two checks read it:
CARD4 (a `references/` file is a shelf, never loaded canon; from the path
alone) and HW-1 (a hand-written line needs a card and a flag; reads the file).

Here: what they do with a path spelled for either system. A Windows path is
judged on Windows only, and only a local path of this machine is ever opened.
`ledger_ops.WINDOWS` stands for the machine, so both sides run everywhere.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import _test_platform as requires
from self_learn import analyst, invocation, ledger_ops, premises, worker
from self_learn.invocation.contract import Outcome
from self_learn.normalize import sha_anchor
from support import make_behavior, make_env, proposal_dict

RID = "lrn-0000ca17"
LOCAL = r"C:\Users\ann\app\CLAUDE.md"


def _proposal(target: str, *, roster_sha: str | None = None) -> dict:
    """A complete proposal that says *target* covers the lesson."""
    data = proposal_dict(scope="skill:s")
    data["gates"]["g0"]["canon"] = {"answer": "yes", "evidence": "stop the container first", "target": target}
    data["gates"]["outcome"] = "GRADUATE"
    data["recommendation"] = "retire"
    data["already_canon"] = True
    if roster_sha is not None and isinstance(data["gates"].get("t3"), dict):
        data["gates"]["t3"]["roster_sha"] = roster_sha
    return data


@pytest.fixture
def opened(monkeypatch) -> list[str]:
    """Every cited file that is read; each says one hand-written line."""
    seen: list[str] = []
    real = Path.read_text

    def read(self, *args, **kwargs):
        # By the whole text: on Linux a backslash path is one name.
        if not re.search(r"[\\/](app|share|pipe)[\\/](.*[\\/])?(claude|memo)\.md$", str(self), re.I):
            return real(self, *args, **kwargs)
        seen.append(str(self))
        return "by hand\n"

    monkeypatch.setattr(ledger_ops.Path, "read_text", read)
    return seen


@pytest.fixture
def windows(monkeypatch, opened) -> list[str]:
    """This machine is a Windows one and `C:` is its own disk."""
    monkeypatch.setattr(ledger_ops, "WINDOWS", True, raising=False)
    monkeypatch.setattr(premises, "_windows_local_problem", lambda path, depth=0: None)
    return opened


def test_a_local_windows_file_is_read_and_checked(windows, tmp_path):
    with pytest.raises(ledger_ops.ProposalError, match="HW-1"):
        ledger_ops.validate_proposal(_proposal(f"{LOCAL}:1"), home=tmp_path)
    assert windows == [str(Path(LOCAL))]


@pytest.mark.parametrize("target", [
    r"\\server\share\app\CLAUDE.md:1", "//server/share/app/CLAUDE.md:1",
    r"\\?\UNC\server\share\app\CLAUDE.md:1", r"\\.\pipe\CLAUDE.md:1", "/home/user/app/CLAUDE.md:1",
])
def test_windows_opens_no_path_that_is_not_its_own(windows, tmp_path, target):
    """Opening a network path sends this machine's sign-in to the server."""
    ledger_ops.validate_proposal(_proposal(target), home=tmp_path)
    assert windows == []


def test_windows_opens_no_drive_that_leads_off_the_machine(windows, monkeypatch, tmp_path):
    asked = []
    monkeypatch.setattr(premises, "_windows_local_problem",
                        lambda path, depth=0: asked.append(path) or "a mapped network drive")
    ledger_ops.validate_proposal(_proposal(f"{LOCAL}:1"), home=tmp_path)
    assert asked == [LOCAL] and windows == []


@pytest.mark.parametrize("target", [
    r"C:\app\references\memo.md:1", r"C:\app\References\memo.md:1", "C:/app/REFERENCES/memo.md:1",
    r"C:\app\references.\memo.md:1", r"\\server\share\References\memo.md:1",
])
def test_windows_finds_a_shelf_in_any_case(windows, target):
    """Even a card and a flag never turn a shelf into loaded canon (S-52)."""
    data = _proposal(target)
    data["flags"], data["card"] = ["canon-hand-written"], {"already_kept": "It loads."}
    with pytest.raises(ledger_ops.ProposalError, match="CARD4"):
        ledger_ops.validate_proposal(data)
    assert windows == []


def test_a_linux_path_keeps_its_case(windows):
    ledger_ops.validate_proposal(_proposal("/app/References/memo.md:1"))
    with pytest.raises(ledger_ops.ProposalError, match="CARD4"):
        ledger_ops.validate_proposal(_proposal("/app/references/memo.md:1"))


@requires.posix_filename
@pytest.mark.parametrize("path", [r"C:\app\CLAUDE.md", "C:/app/CLAUDE.md"])
def test_linux_never_takes_a_windows_path_for_a_file_beside_it(tmp_path, monkeypatch, path):
    """The answer may not depend on the folder the command runs in."""
    monkeypatch.chdir(tmp_path)
    ledger_ops.validate_proposal(_proposal(f"{path}:1"), home=tmp_path)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text("by hand\n", encoding="utf-8")
    ledger_ops.validate_proposal(_proposal(f"{path}:1"), home=tmp_path)


def _pending(tmp_path):
    env = make_env(tmp_path)
    record = make_behavior(scope="skill:s", record_id=RID)
    path = ledger_ops.create_record(env.ledger, record)
    return env.ledger, record, path


@pytest.mark.parametrize("on_windows", [False, True], ids=["linux", "windows"])
def test_a_stored_proposal_with_a_windows_shelf_stays_fresh_on_linux(tmp_path, monkeypatch, on_windows):
    """A stamped proposal already in the ledger is analysed again only where
    the new rule applies, on Windows; on Linux its answer is as it was."""
    home, record, path = _pending(tmp_path)
    data = _proposal(r"C:\app\references\memo.md:1")
    data["record_sha"] = sha_anchor(record.body)
    stored = path.parent.parent / "proposals" / f"{RID}.yaml"
    stored.parent.mkdir(exist_ok=True)
    _write(stored, data)
    monkeypatch.setattr(ledger_ops, "WINDOWS", on_windows, raising=False)
    entry = ledger_ops.QueueEntry(path=path, record=record)
    assert ledger_ops.proposal_info(entry)["proposal_fresh"] is not on_windows
    assert ledger_ops.is_unanalyzed(entry) is on_windows


def _check(home, tmp_path, target):
    staged = worker.stage_dir() / f"{RID}.yaml"
    staged.parent.mkdir(parents=True, exist_ok=True)
    _write(staged, _proposal(target))
    dest = next((home / "skills" / "s").glob("pending")).parent / "proposals" / staged.name
    return worker._check_proposal_file(home, staged, None, {}, dest).error


def _write(path, data):
    from ruamel.yaml import YAML

    with path.open("w", encoding="utf-8", newline="\n") as fh:
        YAML(typ="safe").dump(data, fh)


def test_the_worker_checks_a_hand_written_line_on_windows(tmp_path, windows):
    home, _record, _path = _pending(tmp_path)
    error = _check(home, tmp_path, f"{LOCAL}:1")
    assert error is not None and "HW-1" in error
    assert windows == [str(Path(LOCAL))]


def test_the_one_shot_analyst_checks_a_hand_written_line_on_windows(tmp_path, windows, monkeypatch):
    home, record, _path = _pending(tmp_path)
    import io

    from ruamel.yaml import YAML

    def answer(spec):
        out = io.StringIO()
        YAML(typ="safe").dump(_proposal(f"{LOCAL}:1", roster_sha=worker.skill_roster(home).sha), out)
        return Outcome(ok=True, rc=0, stdout=f"```yaml\n{out.getvalue()}```\n", detail="", failure=None)

    monkeypatch.setattr(invocation, "text_session", answer)
    with pytest.raises(analyst.AnalystError, match="HW-1"):
        analyst.analyze(home, record)


@requires.posix_filename
def test_the_worker_on_linux_answers_as_before(tmp_path):
    """The gap is older than this rule and stays on Linux: closing it there
    would refuse proposals self-learn takes today."""
    home, _record, _path = _pending(tmp_path)
    cited = tmp_path / "CLAUDE.md"
    cited.write_text("by hand\n", encoding="utf-8")
    assert _check(home, tmp_path, f"{cited}:1") is None
    with pytest.raises(ledger_ops.ProposalError, match="HW-1"):  # control: the rule itself reads it
        ledger_ops.validate_proposal(_proposal(f"{cited}:1"), home=home)
