"""C1 §1 / §3 — portability defect repair: doc/manifest content
(docs/specs/self-learn/drafts/c1-portability-defects-spec.md rev 7).

Obligations O-6 through O-9 and O-11. O-1..O-5/O-10/O-12/O-13/O-16 (the
`init` verb's own behavior) live in test_init.py.
"""

from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
PLUGIN_DIR = REPO_ROOT / "plugins" / "self-learn"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# ------------------------------------------------------------------- O-8


def test_o8_plugin_json_names_self_learn_repo():
    data = json.loads(_read(PLUGIN_DIR / ".claude-plugin" / "plugin.json"))
    assert data["homepage"] == "https://github.com/AlexK-Notable/self-learn"
    assert data["repository"] == "https://github.com/AlexK-Notable/self-learn.git"
    # P-C1.3: the author block is untouched — out of scope, never a target
    assert data["author"]["name"] == "Alex Kechichian"
    assert data["author"]["email"] == "alexkechichian1@gmail.com"


# ------------------------------------------------------------------ O-11


def test_home_state_error_messages_name_init():
    """`ledger.py`'s `missing` / `not-a-repo` refusals gain a mention of
    `self-learn init` (C1 §2.2 P-C1.7)."""
    from self_learn.ledger import home_state_message

    missing = home_state_message("missing", "/nonexistent/wherever")
    not_a_repo = home_state_message("not-a-repo", "/nonexistent/wherever")
    assert "self-learn init" in missing
    assert "self-learn init" in not_a_repo


# ------------------------------------------------------- O-P1..O-P5 (public release)


def test_plugin_manifest_declares_fsl_and_no_pinned_version():
    data = json.loads(_read(PLUGIN_DIR / ".claude-plugin" / "plugin.json"))
    assert data["license"] == "FSL-1.1-MIT"
    assert "version" not in data


def test_both_pyprojects_use_pep639_license_string():
    for path in (
        PLUGIN_DIR / "cli" / "pyproject.toml",
        PLUGIN_DIR / "ui" / "pyproject.toml",
    ):
        text = _read(path)
        assert 'license = "FSL-1.1-MIT"' in text, path
        assert "license = { text =" not in text, path


def test_root_marketplace_manifest_is_schema_valid():
    data = json.loads(_read(REPO_ROOT / ".claude-plugin" / "marketplace.json"))
    assert data["name"] == "self-learn"
    assert isinstance(data["owner"]["name"], str) and data["owner"]["name"]
    assert isinstance(data["plugins"], list) and len(data["plugins"]) >= 1
    entry = next(p for p in data["plugins"] if p["name"] == "self-learn")
    assert entry["source"] == "./plugins/self-learn"
    assert "version" not in entry
