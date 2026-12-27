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
