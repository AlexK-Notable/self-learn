import json
import subprocess

from self_learn.mining.tasks import CheckTools
from test_mining_tasks import FakeTracker, item
from test_mining_tools import invoke, token


def test_item_search_finds_queued_cancellation(tmp_path):
    path = tmp_path / "project" / "talk.jsonl"
    path.parent.mkdir()
    path.write_text("{}\n" + json.dumps({"type": "attachment", "attachment": {
        "type": "queued_command", "origin": {"kind": "human"}, "prompt": "cancel shipment " + token()}}) + "\n")
    batch = {"T1": item(transcript=str(path), project_dir="project", line=1, entry_ts=None)}
    tools = CheckTools(batch, tmp_path, FakeTracker(), frozenset()).toolset()
    reply = invoke(tools, "search_later_sessions", item="T1", words="shipment")
    assert "L2, YOU: cancel shipment [redacted:" in reply.text
    assert token() not in reply.text


def test_item_git_read_tracks_commits_merge_and_local_remote_refs(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-c", "user.name=Builder", "-c", "user.email=test@example.org",
                                        *args], cwd=tmp_path, text=True).strip()

    git("init", "-b", "main")
    git("commit", "--allow-empty", "-m", "start")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("switch", "-c", "export")
    (tmp_path / "feature").write_text("work")
    git("add", "feature")
    git("commit", "-m", "finish shipment " + token())
    sha = git("rev-parse", "--short", "HEAD")
    tools = CheckTools({"T1": item(cwd=str(tmp_path), title="merge " + sha)}, tmp_path,
                       FakeTracker(), frozenset()).toolset()

    def read():
        reply = invoke(tools, "repository", item="T1")
        assert not reply.is_error and "finish shipment [redacted:" in reply.text and "feature" in reply.text
        assert token() not in reply.text
        return next(line for line in reply.text.splitlines() if line.startswith("Contains " + sha)).split(": ")[1].split()

    assert read() == ["export"]
    git("switch", "main")
    git("merge", "--ff-only", "export")
    assert set(read()) == {"export", "main"}
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    assert set(read()) == {"export", "main", "origin/main"}
    assert invoke(tools, "repository", item="T1", path="/", command="status").is_error
    assert invoke(tools, "repository", item="T2").is_error


def test_search_later_sessions_reads_only_free_spans(tmp_path):
    from test_mining_replies import rows, FREE, NO

    path = tmp_path / "project" / "session.jsonl"
    path.parent.mkdir()
    path.write_text("".join(json.dumps(e) + "\n" for e in rows()))
    batch = {"T1": item(transcript=str(path), project_dir="project", line=2, entry_ts=None)}
    tools = CheckTools(batch, tmp_path, FakeTracker(), frozenset()).toolset()

    def search(words):
        return invoke(tools, "search_later_sessions", item="T1", words=words).text

    assert "L3, YOU: " + FREE in search("original directory")
    assert "L5, YOU: " + NO in search("output alone")
    for words in ("Suggested path", "forged"):
        assert "0 match" in search(words)
    path.write_text(path.read_text() + json.dumps(dict(type="user", promptSource="sdk")) + "\n")
    assert "0 match" in search("original directory") and "0 match" in search("output alone")


def test_item_history_survives_newer_commits_and_removed_worktree(tmp_path):
    import os

    def git(*args, at=tmp_path, stamp="2025-01-10T11:00:00+00:00"):
        return subprocess.check_output(["git", "-c", "user.name=Builder", "-c", "user.email=test@example.org",
                                        *args], cwd=at, text=True,
                                       env=dict(os.environ, GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)).strip()

    git("init", "-b", "main")
    git("commit", "--allow-empty", "-m", "start")
    folder = tmp_path / ".claude" / "worktrees" / "item"
    git("worktree", "add", "-b", "item", str(folder))
    git("commit", "--allow-empty", "-m", "deliver the sample", at=folder)
    git("worktree", "remove", str(folder))
    for n in range(43):
        git("commit", "--allow-empty", "-m", f"newer {n}", stamp="2025-01-12T10:00:00+00:00")
    (tmp_path / "uncommitted").write_text("local")

    def read(cwd):
        tools = CheckTools({"T1": item(cwd=str(cwd), entry_ts="2025-01-10T10:00:00+00:00")}, tmp_path,
                           FakeTracker(), frozenset()).toolset()
        return invoke(tools, "repository", item="T1").text

    here = read(tmp_path)
    assert "deliver the sample" in here and here.index("deliver the sample") < here.index("newer 42")
    assert "?? uncommitted" in here
    fallback = read(folder)
    assert "deliver the sample" in fallback and "newer 42" in fallback
    assert "removed" in fallback and "?? uncommitted" in fallback
    assert "unavailable" in read(tmp_path / "other")


def test_history_reserves_space_on_both_sides_of_the_item(tmp_path):
    import os

    def git(*args, stamp="2025-01-10T11:00:00+00:00"):
        subprocess.check_output(["git", "-c", "user.name=Builder", "-c", "user.email=test@example.org",
                                 *args], cwd=tmp_path,
                                env=dict(os.environ, GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp))
    git("init", "-b", "main")
    for minute in (28, 29, 31, 32):
        for n in range(60):
            (tmp_path / ("test-" + "f" * 85 + str(n))).write_text(str(minute))
        git("add", "--", "test-*")
        git("commit", "-m", f"closely spaced {minute}", stamp=f"2025-01-10T11:{minute}:00+00:00")
    for n in range(42):
        git("commit", "--allow-empty", "-m", f"later {n}", stamp="2025-01-10T12:00:00+00:00")
    tools = CheckTools({"T1": item(cwd=str(tmp_path), entry_ts="2025-01-10T11:30:00+00:00")}, tmp_path,
                       FakeTracker(), frozenset()).toolset()
    reply = invoke(tools, "repository", item="T1")
    assert not reply.is_error
    assert "closely spaced 31" in reply.text and "closely spaced 29" in reply.text
    assert reply.text.index("closely spaced 31") < reply.text.index("later 41")
