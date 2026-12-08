"""S-248 fix round after the blind review (2026-12-07, MINOR-3): the
skill-load sweep skips what it cannot read instead of failing every night.

Before, one row nested deep enough to raise RecursionError in `json.loads`
(the miner guards the same case), or one damaged entry in the cache's
`files` map (not a dict, an offset that is not a number), raised out of
`sweep`; `nightly` logged "sweep failed" and the state was never saved, so
the same row or entry failed every later night and no load was observed
again. Now the row is skipped and the offset moves past it, the entry reads
as a file not read yet, and the state is saved.

Synthetic transcripts and invented session ids; no real transcript.
"""

from __future__ import annotations

import json
from pathlib import Path

from self_learn import skill_loads
from support import make_home
from test_skill_loads import SESSION_A, SESSION_B, _first_turn, _load, _spooled, _write

_MARKER = "Base directory for this skill: /invented/skills/deep"


def _deep_row() -> str:
    depth = 200_000
    return ('{"type": "user", "isMeta": true, "note": "' + _MARKER + '", "x": '
            + "[" * depth + "]" * depth + "}")


def test_a_row_too_deep_to_parse_is_skipped_and_the_sweep_goes_on(tmp_path):
    home = make_home(tmp_path)
    root = tmp_path / "transcripts"
    main = root / "-invented-project" / f"{SESSION_A}.jsonl"
    _write(main, [_first_turn("help me")])
    with main.open("a", encoding="utf-8") as fh:
        fh.write(_deep_row() + "\n")
    _write(main, [_load("alpha")])
    cache = tmp_path / "cache"

    result = skill_loads.sweep(home, root=root, skip=set(), cache_dir=cache)

    assert [e["skill"] for e in _spooled()] == ["alpha"]  # the load after it is still seen
    assert result.events == 1
    state = skill_loads.read_state(cache)
    assert state["files"][str(main)]["offset"] == main.stat().st_size  # moved past it
    # the next sweep reads nothing again
    again = skill_loads.sweep(home, root=root, skip=set(), cache_dir=cache)
    assert (again.files_read, again.events) == (0, 0)


def _seed_state(cache: Path, files: dict) -> None:
    path = skill_loads.state_path(cache)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "version": skill_loads.STATE_VERSION, "first_sweep_at": "2026-12-01T00:00:00Z",
        "observed_since": "2026-12-01T00:00:00Z", "files": files,
    }), encoding="utf-8")


def test_a_damaged_cache_entry_is_read_again_and_the_state_is_saved(tmp_path):
    home = make_home(tmp_path)
    root = tmp_path / "transcripts"
    a = root / "-invented-project" / f"{SESSION_A}.jsonl"
    b = root / "-invented-project" / f"{SESSION_B}.jsonl"
    _write(a, [_first_turn("help me"), _load("alpha")])
    _write(b, [_first_turn("help me", SESSION_B), _load("beta", session=SESSION_B)])
    cache = tmp_path / "cache"
    _seed_state(cache, {
        str(a): "not an entry",
        str(b): {"offset": "twelve", "self": False, "skills": "beta"},
    })

    result = skill_loads.sweep(home, root=root, skip=set(), cache_dir=cache)

    assert sorted(e["skill"] for e in _spooled()) == ["alpha", "beta"]
    assert result.files_read == 2
    files = skill_loads.read_state(cache)["files"]
    assert files[str(a)]["offset"] == a.stat().st_size
    assert files[str(b)]["offset"] == b.stat().st_size
    assert files[str(b)]["skills"] == ["beta"]
    assert skill_loads.read_state(cache)["observed_since"] == "2026-12-01T00:00:00Z"  # kept


def test_nightly_no_longer_fails_on_a_damaged_entry(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    root = tmp_path / "transcripts"
    a = root / "-invented-project" / f"{SESSION_A}.jsonl"
    _write(a, [_first_turn("help me"), _load("alpha")])
    cache = tmp_path / "cache"
    _seed_state(cache, {str(a): ["damaged"]})
    real = skill_loads.sweep
    monkeypatch.setattr(skill_loads, "sweep", lambda h: real(h, root=root, skip=set(), cache_dir=cache))
    lines: list[str] = []
    assert skill_loads.nightly(home, log=lines.append, no_push=True) is not None
    assert not any("sweep failed" in line for line in lines), lines
