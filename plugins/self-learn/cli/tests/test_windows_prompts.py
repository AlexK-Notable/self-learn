"""Windows prompts for self-learn's agents (lane w13-prompts, Part 2).

The owner's ruling, 2026-11-28: "windows gets its own prompt for the lesson
analyst, and any other agent that requires windows specific instruction".
Everything Linux sends to a model stays byte for byte what master sent: the
golden digests below were taken from master ``eb6a71a6`` in this lane's first
commit, before any product edit, and every Linux composition is compared
with them. The compositions are normalised only where a run differs by
construction (the scratch folder's path, and digests computed over it).
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import os

import pytest

from support import make_behavior, make_env

GOLDEN = Path(__file__).parent / "fixtures" / "windows_prompts_golden.json"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normalise(text: str, root: Path) -> str:
    text = text.replace(str(root), "<ROOT>")
    text = re.sub(r"/home-[0-9a-f]{8}/", "/home-<HASH>/", text)
    return re.sub(r"\b[0-9a-f]{64}\b", "<SHA256>", text)


def _scratch(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path.resolve()
    monkeypatch.setenv("HOME", str(root / "home"))
    monkeypatch.setenv("SELF_LEARN_CLAUDE_DIR", str(root / "claude-dir-empty"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(root / "xdg-cache"))
    (root / "home").mkdir()
    return root


def linux_compositions(tmp_path: Path, monkeypatch) -> dict[str, str]:
    """What each agent with a Windows variant is sent, composed as on Linux,
    normalised. Keys name the agent and the part of what it is sent."""
    from self_learn import analyst, ask, premise_tool, worker
    from self_learn.ledger import discover_buckets
    from self_learn.ledger_ops import create_record, queue
    from self_learn.overseer import run as overseer_run

    root = _scratch(tmp_path, monkeypatch)
    env = make_env(root, skills=("s",))
    record = make_behavior(scope="skill:s", record_id="lrn-13000000",
                           created_at="2026-11-28T00:00:00Z")
    create_record(env.ledger, record)
    (bucket,) = [b for b in discover_buckets(env.ledger) if b.scope == "skill" and b.name == "s"]
    (entry,) = [e for e in queue(bucket, include_deferred=True) if e.record.id == record.id]
    batch, _roster = worker.compose_batch_prompt(env.ledger, [entry])
    single, _roster = worker.compose_single_prompt(env.ledger, entry)
    out = {
        "analyst.doctrine": analyst.doctrine_path().read_text(encoding="utf-8"),
        "worker.batch_prompt": batch,
        "analyst.single_prompt": single,
        "ask.doctrine": ask.ASK_DOCTRINE,
        "ask.tools": json.dumps([[t[0], t[1]] for t in ask.AskTools._TOOLS], ensure_ascii=False),
        "premise_tool.definition": json.dumps(premise_tool.TOOL_DEFINITION, sort_keys=True,
                                              ensure_ascii=False),
        "overseer.phase_b_prompt": overseer_run._phase_b_prompt(
            root / "stage", ("case-a",), ("case-b",)),
        "overseer.phase_b_prompt_no_discovery": overseer_run._phase_b_prompt(
            root / "stage", (), (), discovery=False),
    }
    return {k: _normalise(v, root) for k, v in out.items()}


@pytest.mark.skipif(os.name == "nt", reason="Linux composition: compared with master's bytes on Linux")
def test_linux_compositions_are_masters_bytes(tmp_path, monkeypatch):
    """Every Linux composition an agent with a Windows variant is sent is
    exactly master's (``eb6a71a6``), digest for digest."""
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    got = {k: _sha(v) for k, v in linux_compositions(tmp_path, monkeypatch).items()}
    assert got == golden["sha256"]
