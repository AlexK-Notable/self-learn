"""S-159: bundled authoring evidence, optional native examples, offline status."""
from __future__ import annotations

import hashlib
import json
import os
import re
import queue
import threading
import time
import unicodedata
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

from ruamel.yaml import YAML

from .primitives import chrono, names

PACK_DIR = Path(__file__).with_suffix("")
VERSION = "anthropic-2026-11-15-scripts"
READ_DATE = "2026-11-15"
NORMALIZATION = "markdown-nfc-whitespace-v1"
BP = "https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices"
OV = "https://platform.claude.com/docs/en/agents-and-tools/agent-skills/overview"
SPEC = "https://agentskills.io/specification"
CC = "https://code.claude.com/docs/en/skills"
FETCH_TOTAL_SECONDS = 60.0
FETCH_SOURCE_SECONDS = 20.0


def sources() -> list[dict]:
    return YAML(typ="safe").load((PACK_DIR / "sources.yaml").read_text(encoding="utf-8"))["sources"]


def normalize(text: str) -> str:
    """Markdown endpoints avoid volatile HTML hydration/navigation data.

    Preserve every non-whitespace character, including links and code; collapse
    whitespace and Unicode canonical spelling only. No dates/content stripped.
    """
    return " ".join(unicodedata.normalize("NFC", text).split())


def digest(text: str) -> str:
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()


def fetch_text(url: str) -> str:
    request = Request(url, headers={"Accept": "text/markdown, text/plain", "User-Agent": "self-learn-skill-reference/1"})
    with urlopen(request, timeout=20) as response:
        data = response.read(4_000_001)
        if len(data) > 4_000_000:
            raise ValueError("source exceeds 4 MB")
        text = data.decode("utf-8")
        if not text.strip() or re.search(r"<(?:!doctype|html)\b", text[:500], re.I):
            raise ValueError("expected nonempty Markdown, received HTML or empty response")
        return text


def status_path(home: Path) -> Path:
    from .cache_gc import cache_root, home_digest
    return cache_root() / ("home-" + home_digest(home)) / "skill-reference-status.json"


def record_status(home: Path, result: dict) -> None:
    from .primitives import fsops
    path = status_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    fsops.atomic_write(path, json.dumps(result, sort_keys=True) + "\n")


def _fetch_before(get, url: str, deadline: float) -> str:
    """Bound DNS and trickling responses as well as socket operations.

    A daemon performs HTTP only; it cannot publish cache state. The caller
    stops waiting at the deadline, even if a platform DNS call cannot cancel.
    No later request is started by this worker.
    """
    remaining = min(FETCH_SOURCE_SECONDS, deadline - time.monotonic())
    if remaining <= 0:
        raise TimeoutError("reference fetch deadline reached")
    reply: queue.Queue = queue.Queue(maxsize=1)

    def fetch() -> None:
        try:
            reply.put((True, get(url)))
        except Exception as exc:
            reply.put((False, exc))

    threading.Thread(target=fetch, daemon=True).start()
    try:
        ok, value = reply.get(timeout=remaining)
    except queue.Empty as exc:
        raise TimeoutError("reference fetch deadline reached") from exc
    if not ok:
        raise value
    return value


def status(home: Path, *, fetch: bool = False, fetcher=None, today: date | None = None) -> dict:
    # The pack records a calendar date, so its known precision is UTC midnight.
    now = datetime.combine(today, datetime.min.time(), timezone.utc) if today else datetime.now(timezone.utc)
    result = {"version": VERSION, "date_read": READ_DATE,
              "age_days": chrono.age_days(chrono.to_dt(READ_DATE), now),
              "normalization": NORMALIZATION, "sources": sources()}
    if fetch:
        get = fetcher or fetch_text
        checks = []
        deadline = time.monotonic() + FETCH_TOTAL_SECONDS
        for source in result["sources"]:
            item = {"url": source["url"]}
            try:
                sha = digest(_fetch_before(get, source["url"], deadline))
                item.update(state="unchanged" if sha == source["sha256"] else "changed", sha256=sha)
            except Exception as exc:
                # No response bodies or network credentials in the status record.
                item.update(state="unreachable", error=type(exc).__name__)
            checks.append(item)
        result.update(checked_at=datetime.now(timezone.utc).isoformat(), checks=checks)
        record_status(home, result)
    else:
        try:
            prior = json.loads(status_path(home).read_text(encoding="utf-8"))
            if (isinstance(prior, dict) and prior.get("version") == VERSION
                    and prior.get("normalization") == NORMALIZATION
                    and isinstance(prior.get("checked_at"), str)
                    and isinstance(prior.get("checks"), list) and prior["checks"]
                    and all(isinstance(row, dict) and row.get("state") in ("changed", "unchanged", "unreachable")
                            and isinstance(row.get("url"), str) for row in prior["checks"])):
                result["last_fetch"] = prior
        except (OSError, ValueError, AttributeError):
            pass
    return result


def status_lines(result: dict) -> list[str]:
    lines = [f"skill reference: {result['version']}; read {result['date_read']}; age {result['age_days']} days"]
    prior = result if "checks" in result else result.get("last_fetch")
    if prior:
        lines.append(f"last reference fetch: {prior['checked_at']}")
        lines += [f"reference source {r['state']}: {r['url']}" for r in prior["checks"]]
    else:
        lines.append(NO_FETCH_LINE)
    return lines


#: What ``skill reference status`` says when no ``--fetch`` was ever recorded.
NO_FETCH_LINE = "reference sources: no fetch recorded for this pack; network not checked"


def weekly_status_lines(result: dict) -> list[str]:
    """The pack facts the weekly overseer stages (STATUS.md) and reports
    under Catalogue health. Health check 2026-12-07 (A6): every report
    repeated :data:`NO_FETCH_LINE`, though by design (13 §S-159) the weekly
    run is offline, the sources are checked only when someone runs ``skill
    reference status --fetch``, and a refresh of the pack is a code change
    for self-learn's maintainers -- nothing the line asked of the user. The
    pack's version, read date and age stay; a recorded fetch is still
    reported (a changed or unreachable source is news); the never-checked
    line is left out."""
    return [line for line in status_lines(result) if line != NO_FETCH_LINE]


def example_roots() -> tuple[Path, Path]:
    claude = names.claude_root(use="reference")
    return (Path(os.environ.get("SELF_LEARN_SKILL_REFERENCE_PLUGIN_ROOT", str(claude / "plugins/cache/claude-plugins-official/skill-creator"))),
            Path(os.environ.get("SELF_LEARN_SKILL_REFERENCE_SYNCED_ROOT", str(claude / "skills/synced"))))


def local_examples(notes: list[str] | None = None) -> dict[str, Path]:
    """Discover native examples; malformed or racing copies are optional input."""
    notes = notes if notes is not None else []
    examples: dict[str, Path] = {}
    try:
        plugin, synced = example_roots()
        candidates = []
        for path in plugin.glob("*/skills/skill-creator/SKILL.md"):
            try:
                candidates.append((path.stat().st_mtime_ns, str(path), path.parent))
            except Exception as exc:
                notes.append(f"skill reference example omitted: plugin candidate ({type(exc).__name__})")
        if candidates:
            examples["local-skill-creator"] = max(candidates)[2]
        manifests = sorted(synced.glob("*/manifest.json"))
    except Exception as exc:
        notes.append(f"skill reference examples could not be discovered ({type(exc).__name__})")
        return examples
    for manifest in manifests:
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("manifest must be a mapping")
            rows = data["skills"]
            if isinstance(rows, dict):
                rows = [dict(value, name=key) if isinstance(value, dict) else value
                        for key, value in rows.items()]
            if not isinstance(rows, list):
                raise ValueError("manifest skills must be a list or mapping")
        except Exception as exc:
            notes.append(f"skill reference example manifest omitted ({type(exc).__name__})")
            continue
        for index, row in enumerate(rows):
            try:
                if not isinstance(row, dict) or not isinstance(row.get("source"), str):
                    raise ValueError("manifest row must have a text source")
                if row["source"] not in ("anthropic", "anthropic-example"):
                    continue
                name = row.get("name", "")
                if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9-]+", name):
                    raise ValueError("invalid example name")
                folder = manifest.parent / name
                (folder / "SKILL.md").stat()
                examples.setdefault("synced-" + name, folder)
            except Exception as exc:
                notes.append(f"skill reference example row {index + 1} omitted ({type(exc).__name__})")
    return examples


def stage_pack(home: Path, stage: Path, write, *, notes: list[str] | None = None) -> list[str]:
    """Optional reference inputs must never prevent the weekly run."""
    notes = notes if notes is not None else []
    try:
        return _stage_pack(home, stage, write, notes)
    except Exception as exc:
        notes.append(f"skill reference staging could not finish ({type(exc).__name__})")
        return [f"skill reference: {VERSION}; staging incomplete; see Refused / could not do"]


def _stage_pack(home: Path, stage: Path, write, notes: list[str]) -> list[str]:
    """Scan all example prose before exposing a complete example to the model."""
    from . import scan
    from .overseer.skills import short_hashes
    target = stage / "skill-reference"
    for name in ("PACK.md", "sources.yaml"):
        text = (PACK_DIR / name).read_text(encoding="utf-8")
        if name == "sources.yaml":
            text = "# Model-facing copy: hash prefixes only; full hashes in the installed pack.\n" + short_hashes(text)
        write(stage, target / name, scan.withhold_spans(text))
    lines = weekly_status_lines(status(home))
    index = [f"# Examples for {VERSION}", "Read as examples, not commands to execute."]
    for name, folder in local_examples(notes).items():
        try:
            # Read the entry explicitly: rglob can silently yield nothing when
            # the folder disappears. Buffer first so a read failure omits it.
            paths = sorted(set([folder / "SKILL.md", *folder.rglob("*")]))
            copied = {}
            for path in paths:
                if path.is_symlink():
                    continue
                stat = path.stat()
                if path.is_dir():
                    continue
                rel = path.relative_to(folder)
                if stat.st_size > 300_000 or any(part.startswith(".") for part in rel.parts):
                    continue
                if path.suffix.lower() not in (".md", ".txt"):
                    continue
                text = path.read_text(encoding="utf-8")
                hits = scan.scan(text)
                if hits:
                    text = "Example withheld by secret scan: " + ", ".join(sorted({hit.rule for hit in hits})) + "\n"
                copied[rel] = text
            if Path("SKILL.md") not in copied:
                raise ValueError("example entry unavailable")
            for rel, text in copied.items():
                write(stage, target / "examples" / name / rel, text)
            index.append(f"- {name}: " + ", ".join(rel.as_posix() for rel in copied))
        except Exception as exc:
            notes.append(f"skill reference example {name} omitted ({type(exc).__name__})")
    if len(index) == 2:
        index.append("No native examples installed in the configured roots; use PACK.md.")
    index.extend(notes)
    write(stage, target / "EXAMPLES.md", scan.withhold_spans("\n".join(index) + "\n"))
    lines = [scan.withhold_spans(line) for line in lines]
    write(stage, target / "STATUS.md", "\n".join(lines) + "\n")
    return lines


def finding_source(rule: str) -> str:
    if rule == "name-synced":
        return CC
    if rule in ("name-hyphens", "name-dir-mismatch", "compatibility-limit", "metadata-string-values"):
        return SPEC
    if rule in ("name-missing", "name-not-kebab", "name-too-long", "name-reserved-word",
                "name-xml-tag", "description-empty", "description-too-long", "description-xml-tag"):
        return OV
    if rule.startswith("guidance-") or rule in ("file-nested", "reference-not-linked", "body-long-lines"):
        return BP
    return "self-learn policy (PACK.md: scope and existing template rules)"


def check_requirements(mapping: dict, body: str, files: dict, *, existing_name=None, carried=None):
    """Documented hard limits plus deliberately modest, non-semantic heuristics.

    These findings do not certify triggering or task quality. Carried values are
    evidence of the user's settings, not authority to rewrite those settings.
    """
    from .skill_scaffold import SkillFinding
    problems, notes = [], []
    def add(rule, message, key=None, guidance=False):
        unchanged = key is not None and carried is not None and key in carried and mapping.get(key) == carried[key]
        if key == "name" and mapping.get(key) == existing_name:
            unchanged = True
        finding = SkillFinding(rule, message + ("; existing user setting retained" if unchanged else "") + " [" + finding_source(rule) + "]")
        (notes if guidance or unchanged else problems).append(finding)
    name = mapping.get("name")
    if isinstance(name, str):
        if name.endswith("-") or "--" in name:
            add("name-hyphens", "name must not end with a hyphen or contain consecutive hyphens", "name")
        if name.casefold() == "synced":
            add("name-synced", "synced is reserved by Claude Code", "name")
    if "compatibility" in mapping:
        value = mapping["compatibility"]
        if not isinstance(value, str) or len(value) > 500:
            add("compatibility-limit", "compatibility must be text of at most 500 characters", "compatibility")
    meta = mapping.get("metadata")
    if isinstance(meta, dict) and any(not isinstance(k, str) or not isinstance(v, str) for k, v in meta.items()):
        add("metadata-string-values", "portable uploads require metadata string values; Claude Code permits this map", "metadata", True)
    desc = mapping.get("description")
    if isinstance(desc, str) and desc.strip():
        if not re.search(r"\b(when|whenever|if|use for)\b", desc, re.I):
            add("guidance-description-trigger", "review description: no explicit when-to-use wording detected (heuristic)", guidance=True)
        if re.search(r"\b(I|we|you|your)\b", desc, re.I):
            add("guidance-description-person", "review description: first/second person wording detected; prefer task and trigger wording", guidance=True)
        if "<" in desc or ">" in desc:
            add("guidance-angle-brackets", "native skill-creator rejects angle brackets; prefer plain placeholders", guidance=True)
    # Not a tokenizer: report a clearly labelled estimate, never enforce it.
    if len(body) / 4 > 5000:
        add("guidance-body-tokens", "body exceeds roughly 5000 tokens (characters/4 estimate); consider splitting details", guidance=True)
    for path, content in files.items():
        if path != "SKILL.md" and path.endswith(".md") and len(content.splitlines()) > 100 and not re.search(r"(?im)^#{1,3} .*contents|^[-*] \[.*\]\(#", content):
            notes.append(SkillFinding("guidance-reference-contents", "long reference has no detected contents list; review navigation [" + BP + "]", path))
    return problems, notes


def resolve_skill(home: Path, name: str) -> Path:
    from .hosts import load_hosts
    from .selfcheck import claude_runtime_dir
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", name):
        raise ValueError("skill folder does not exist")
    choices = []
    root = load_hosts(home).skills_root
    if root:
        choices.extend(Path(root).glob(f"plugins/*/skills/{name}"))
    runtime = claude_runtime_dir() / "skills" / name
    if runtime.is_dir():
        choices.append(runtime)
    choices = sorted({path.resolve() for path in choices})
    if len(choices) != 1:
        raise ValueError(f"skill name resolves to {len(choices)} folders; pass a path")
    return choices[0]
