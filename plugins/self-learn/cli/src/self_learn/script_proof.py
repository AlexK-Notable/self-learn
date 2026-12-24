"""S-160 observed review transcript corroboration, not local-forger resistance.

The SDK records init and every assistant message, including tool use. The caller
stores those observations while holding the ledger lock, independent of cache
retention. Neither a model-request flag nor an index-only stamp is evidence.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
from typing import TypeGuard

from .primitives import names

MODEL = "fable"


def is_fable_model(model: object, *, observed: bool = False) -> TypeGuard[str]:
    """Configuration can use the alias. Evidence needs a concrete model ID."""
    return isinstance(model, str) and (
        (not observed and model == MODEL)
        or (model.startswith("claude-fable-") and len(model) > len("claude-fable-"))
    )


def verdict(text: str) -> dict:
    text = text.strip()
    if text.startswith("```json\n") and text.endswith("\n```"):
        text = text[8:-4].strip()
    data = json.loads(text)
    if not isinstance(data, dict) or data.get("verdict") not in {"approve", "reject"}:
        raise ValueError("invalid review verdict")
    if set(data) != {"verdict", "reasons", "changes", "version"}:
        raise ValueError("unexpected review fields; session metadata is backend-owned")
    for name in ("reasons", "changes"):
        if not isinstance(data.get(name), list) or any(not isinstance(x, str) or not x.strip() for x in data[name]):
            raise ValueError("invalid review " + name)
    if not data["reasons"] or data["verdict"] == "reject" and not data["changes"]:
        raise ValueError("review reasons/required changes missing")
    return data


def inspect(messages: list[dict] | tuple[dict, ...], *, session: str, version: str,
            expected_model: str | None = None) -> dict:
    init = [m for m in messages if m.get("type") == "init"]
    assistants = [m for m in messages if m.get("type") == "assistant"]
    if not session or not init or not assistants:
        raise ValueError("review transcript lacks init/assistant/session evidence")
    model = assistants[-1].get("model")
    if not is_fable_model(model, observed=True):
        raise ValueError("review transcript model is missing or not Fable")
    if (expected_model is not None and model != expected_model) or any(
        m.get("model") != model for m in (*init, *assistants)
    ):
        raise ValueError("review transcript model observations are inconsistent")
    if any(m.get("session") != session for m in init):
        raise ValueError("review transcript session mismatch")
    if any(m.get("tool_use") is not False for m in assistants):
        raise ValueError("review transcript has tool use or lacks tool evidence")
    result = verdict(assistants[-1].get("text", ""))
    if result.get("version") != version:
        raise ValueError("review verdict does not name this exact version")
    return result


def encode(messages: tuple[dict, ...]) -> bytes:
    return ("".join(json.dumps(m, sort_keys=True, ensure_ascii=False) + "\n" for m in messages)).encode()


def verify(home: Path, row: dict, *, notices: list[str] | None = None) -> str | None:
    """Read-only; returns an explanation instead of vouching for a broken row."""
    from .skill_scripts import _held, _safe, version
    try:
        review = row.get("review") or {}
        model = review.get("model")
        if review.get("verdict") != "approve" or not is_fable_model(model, observed=True) or review.get("version") != row["version"]:
            raise ValueError("approval stamp is missing or inconsistent")
        proof = review.get("proof") or {}
        if not proof.get("init") or not proof.get("assistant") or any(m != model for values in proof.values() for m in values):
            raise ValueError("approval model observations are missing or inconsistent")
        source = _held(home, row)
        _safe(home, source)
        raw = source.read_bytes()
        if hashlib.sha256(raw).hexdigest() != row["script_sha256"] or version(raw.decode(), row["usage"]) != row["version"]:
            raise ValueError("held bytes do not match approval")
        from .script_screen import screen
        checked = screen(raw.decode())
        if not checked.ok:
            raise ValueError("screen refused: " + "; ".join(checked.rules))
        # Never accept an arbitrary path supplied by an edited index.
        path = source.parent / "review.jsonl"
        if review.get("transcript") != names.relative_key(home, path):
            raise ValueError("approval transcript location mismatch")
        _safe(home, path)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != review.get("transcript_sha256"):
            raise ValueError("approval transcript hash mismatch")
        result = inspect([json.loads(line) for line in data.splitlines()], session=review["session"],
                         version=row["version"], expected_model=model)
        if result["verdict"] != "approve" or result["reasons"] != review["reasons"]:
            raise ValueError("approval transcript verdict mismatch")
        # The review commit is mandatory, even when native evidence exists.
        verify_commit(home, row, raw, data)
        evidence = review.get("corroboration") or {}
        if evidence.get("kind") == "native":
            path = native_path(home, review["session"])
            try:
                if str(path) != evidence.get("path"):
                    # The review cwd/config moved: read neither transcript path.
                    raise FileNotFoundError("native transcript location changed")
                digest = native_digest(path, review["session"], row["version"], result, model=model)
            except OSError:
                if notices is not None:
                    notices.append("review transcript no longer present; verified from the ledger review commit")
            else:
                if digest != evidence["sha256"]:
                    raise ValueError("native transcript evidence changed")
        elif evidence.get("kind") != "git":
            raise ValueError("approval lacks independent corroboration")
    except Exception as exc:
        return f"unverified: {type(exc).__name__}: {exc}"
    return None


def native_digest(path: Path, session: str, version: str, expected: dict, *, model: str) -> str:
    """Hash actual CLI assistant lines, not self-learn's reconstructed messages."""
    lines = []
    # Native JSONL contains assistant messages. Match them to the model
    # already observed in the SDK's init and assistant messages.
    messages: list[dict] = [{"type": "init", "model": model, "session": session}]
    for line in path.read_bytes().splitlines(keepends=True):
        entry = json.loads(line)
        if entry.get("type") != "assistant":
            continue
        if entry.get("sessionId") != session:
            raise ValueError("native transcript session mismatch")
        message = entry["message"]
        content = message["content"]
        messages.append({"type": "assistant", "model": message.get("model"),
            "text": "".join(b.get("text", "") for b in content if b.get("type") == "text"),
            "tool_use": any(b.get("type") == "tool_use" for b in content)})
        lines.append(line)
    if inspect(messages, session=session, version=version, expected_model=model) != expected:
        raise ValueError("native transcript verdict mismatch")
    return hashlib.sha256(b"".join(lines)).hexdigest()


def native_path(home: Path, session: str) -> Path:
    """Only the review cwd's transcript; never scan other projects."""
    from . import session_copies
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}", session):
        raise ValueError("invalid review session id")
    slug = names.claude_folder_hint(home.resolve(), style="transcript")
    return session_copies.claude_projects_dir().resolve() / slug / (session + ".jsonl")


def corroboration(home: Path, row: dict, result: dict) -> dict:
    session = result["session"]
    path = native_path(home, session)
    try:
        expected = {key: result[key] for key in ("verdict", "reasons", "changes", "version")}
        digest = native_digest(path, session, row["version"], expected, model=result["model"])
        return {"kind": "native", "path": str(path), "sha256": digest}
    except OSError:
        return {"kind": "git"}


def verify_commit(home: Path, row: dict, raw: bytes, transcript: bytes) -> None:
    from . import gitops
    from .skill_scripts import INDEX, _held
    review = row["review"]
    subject = f"self-learn: script review {row['id']}: approve"
    held_path = _held(home, row)
    held = names.git_arg(home, held_path) if os.name == "nt" else held_path.relative_to(home).as_posix()
    objects = (
        (held, raw, row.get("script_sha256")),
        (PurePosixPath(held).with_name("review.jsonl").as_posix(), transcript, review.get("transcript_sha256")),
    )
    candidates = gitops._git_ok(home, "log", "--format=%H", "--fixed-strings", "--grep=" + subject, "--", INDEX).stdout.splitlines()
    for commit in candidates:
        message = gitops._git_ok(home, "show", "-s", "--format=%B", commit).stdout
        if message.splitlines()[0] != subject or not all(t in message.splitlines() for t in (
            "Script-Version: " + row["version"], "Script-Session: " + review["session"])):
            continue
        stored = json.loads(gitops._git_ok(home, "show", commit + ":" + INDEX).stdout)
        saved = next((r for r in stored["scripts"] if r["id"] == row["id"]), {})
        if any(saved.get(k) != row.get(k) for k in ("skill", "name", "version", "script_sha256", "usage", "review")) or saved.get("state") != "approved":
            continue
        previous = gitops._git(home, "show", commit + "^:" + INDEX)
        if previous.returncode == 0 and any(r.get("id") == row["id"] and (r.get("review") or {}).get("verdict") == "approve" for r in json.loads(previous.stdout)["scripts"]):
            continue
        for key, data, digest in objects:
            if digest is not None and hashlib.sha256(data).hexdigest() != digest:
                break
            blob = gitops._git_bytes(home, "cat-file", "blob", f"{commit}:{key}")
            # Git may clean CRLF on add. Only the original digest from the
            # matched approval row can vouch for the lost carriage returns.
            if blob != data and (digest is None or blob != data.replace(b"\r\n", b"\n")):
                break
        else:
            return
    raise ValueError("approval absent from a matching self-learn review commit")
