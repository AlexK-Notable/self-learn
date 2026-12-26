"""The Windows variants of what self-learn's agents are sent (S-198).

The owner's ruling, 2026-11-28: "windows gets its own prompt for the lesson
analyst, and any other agent that requires windows specific instruction".
Each function here takes the text the Linux composer made and returns the
Windows text: a delta over the shared text, so a change to the shared text
reaches both systems, and Linux, which never imports this module
(:func:`prompt_platform.windows` is false there), keeps its bytes.

A delta replaces exact passages. When a passage it expects is gone (the
shared text was edited), the function still returns a usable prompt, with
the Windows passage appended instead of swapped in, and the suite fails
(``tests/test_windows_prompts.py`` checks every passage is found), so an
edit cannot silently leave Linux advice in a Windows prompt.

Agents with a variant: the lesson analyst (the routing doctrine's §5.1,
which the worker inlines and the one-shot analyst appends as its system
prompt), the steward (its output contract's hook and premise lines, and the
``premise_probe`` tool's description), and the overseer (its phase-B
prompt's helper rule and the format files it reads). The inventory of every
agent, with the reason each other one needs nothing, is in the lane report.
"""

from __future__ import annotations

import re

__all__ = [
    "DOCTRINE_51",
    "REFERENCE_51",
    "windows_reference_51",
    "missing_passages",
    "overseer_formats",
    "overseer_phase_b",
    "premise_tool_description",
    "routing_doctrine",
    "steward_contract",
    "windows_unavailable",
]

# ----------------------------------------------------------- the analyst

_DOCTRINE_51_START = "### 5.1 Hook proposals carry the compile input"
_DOCTRINE_51_END = "### 5.2 "

#: The routing doctrine's §5.1 as the analyst reads it on native Windows:
#: every sentence of the Linux §5.1 that still applies, word for word, with
#: the Windows passages inserted (marked "On this Windows machine"). The
#: Linux sentences left out, and why, are listed in the lane report.
DOCTRINE_51 = r"""### 5.1 Hook proposals carry the compile input (M3 — 02 §1 hook extension; native Windows)

A `destination: hook` proposal additionally carries the **structured
compile input** and the **replay examples** — the CLI generates the guard
script from them (you never write executable bytes; any `script:` you
emit is overwritten at stamping, like `record_sha`): the examples below
show the shape. On this Windows machine the guard is decided by
self-learn's own rule evaluator, which reads the same block.

**On this Windows machine: how commands reach a guard.** Claude Code on
Windows runs shell commands through its **PowerShell** tool by default, and
through its Bash tool only when Git for Windows' Bash is installed. A guard
on `Bash` is registered for both tools here and matches its pattern against
the command either tool runs, so write `tools: [Bash]` (never `PowerShell`:
the validator refuses it, and the lesson must stay readable by a Linux
machine sharing the ledger, where the same record guards Bash alone). Write
the pattern so it matches the command as either shell would spell it:

- **An external program** (`git`, `gh`, `docker`, `npm`, `python`) is
  spelled the same in both shells: match its own command line, as on Linux.
- **A shell built-in** is spelled differently: match the Unix spelling AND
  the PowerShell cmdlet with its common aliases. A recursive delete is
  `rm -rf x` in Bash and `Remove-Item -Recurse x` (aliases `rm`, `ri`,
  `del`, `erase`, `rd`, `rmdir`; `-r` abbreviates `-Recurse`) in PowerShell;
  copying is `cp`/`Copy-Item`, moving `mv`/`Move-Item`, listing
  `ls`/`Get-ChildItem`, reading `cat`/`Get-Content`, writing a file
  `echo … >`/`Set-Content`/`Out-File`, killing `kill`/`pkill`/`Stop-Process`.
- **PowerShell reads names without regard to case** and the matcher does
  not: write the letters agents vary as bracket pairs (`[Rr]emove-[Ii]tem`).

**On this Windows machine: the matcher.** `path_regex` is a GNU extended
regular expression (the dialect of `grep -E`) matched against each line of
the field's text under the C.UTF-8 locale. It accepts literals, `.`,
bracket expressions with POSIX classes (`[[:space:]]`, `[[:alpha:]]`,
`[a-z]`, `[^ ]`), groups and `|`, `*` `+` `?` and `{m,n}`, the anchors `^`
`$`, and the GNU escapes `\b` `\B` `\<` `\>` `\w` `\W` `\s` `\S` and a
backslash before a special character (`\.`). It has no case-insensitive
flag, and there is no lazy matching: `.*?` is accepted but read as `.*`
followed by `?`, which matches the same lines. It refuses, when the
proposal is checked: any `(?…)` group (`(?i)`, `(?:…)`, lookahead and
lookbehind), `\d` (write `[0-9]`), `\t`, `\n` and every other backslash
escape not listed above, back-references (`\1`), a range with a non-ASCII
end, and an anchor or word boundary inside a repeated group.

**On this Windows machine: paths.** An Edit, Write or Read `file_path` is an
absolute Windows path: a drive letter, backslashes
(`C:\Users\you\ha\.storage\auth`), sometimes forward slashes, in any letter
case (NTFS names are case-insensitive). Match a folder as `[\\/]name[\\/]`
and spell its letters as bracket pairs where the case may vary. In the
YAML, put a Windows path or a pattern with a backslash in single quotes,
which keep every backslash as written.

```yaml
destination: hook
alternates: [skill-md]     # always include a non-hook alternate
hook:
  tools: [Edit, Write]     # subset of Edit | Write | Read | Bash; on Windows a
                           #   guard on Bash also watches the PowerShell tool,
                           #   and no guard can watch an MCP tool
  path_regex: '[\\/]\.[Ss]torage[\\/]'  # ERE, applied to Edit/Write/Read
                           #   .tool_input.file_path or the command — never the raw JSON
  deny_message: "stop the HA container first — .storage is rewritten on shutdown"
examples:                  # 2–3 each; replayed against the generated script
  allow:                   #   at route time — any mismatch aborts the route
    - {tool_name: Edit, tool_input: {file_path: 'C:\Users\you\ha\configuration.yaml'}}
    - {tool_name: Write, tool_input: {file_path: 'D:\ha\notes.md'}}
  deny:
    - {tool_name: Edit, tool_input: {file_path: 'C:\Users\you\ha\.storage\core.config'}}
    - {tool_name: Write, tool_input: {file_path: 'D:/ha/.Storage/auth'}}
```

A guard on a shell built-in, with both spellings in its pattern and in its
examples (the over-block, stated in `rationale`: `git rm -r --cached`
is refused too):

```yaml
hook:
  tools: [Bash]
  path_regex: '(^|[;&|({[:space:]])(rm[[:space:]].*-[a-z]*r|(rm|ri|del|erase|rd|rmdir|[Rr]emove-[Ii]tem)[[:space:]].*-[Rr]([Ee][Cc][a-zA-Z]*)?([[:space:]:]|$))'
  deny_message: "no recursive delete here; remove the files you named one by one"
examples:
  allow:
    - {tool_name: Bash, tool_input: {command: rm -i notes.txt}}
    - {tool_name: Bash, tool_input: {command: 'Remove-Item C:\x\a.txt'}}
  deny:
    - {tool_name: Bash, tool_input: {command: rm -rf build}}
    - {tool_name: Bash, tool_input: {command: 'Remove-Item -Recurse -Force C:\build'}}
    - {tool_name: Bash, tool_input: {command: ri build -r}}
```

Rules for the hook block:

- **Only behavior records route to hooks** — the guard's firing condition
  IS the `## Trigger` (its first ≤4 words also name the script file).
- **State the over-block explicitly in `rationale`** (08 §4): a
  deterministic guard usually over-blocks its conditional rule — a
  path-only `.storage` guard also denies legitimate stopped-container
  edits. Name what legitimate work the guard will refuse; the human
  accepts or narrows it. Never leave the over-block implicit.
- `deny_message` is one line, shown to the blocked model as
  `self-learn lrn-…: <deny_message>` — carry the *why* so the model can
  explain the refusal and pick the sanctioned alternative.
- **A hook may watch a file read (S-247).** `Read` is one of the
  tools, and its `file_path` is matched exactly as an Edit's or a
  Write's is.
- **On this Windows machine a hook cannot watch an MCP tool.** The rule
  evaluator that decides a hook here models the built-in tools only, so
  a block naming an `mcp__…` tool is refused before it is placed; deliver
  such a lesson another way.
- Every example's `tool_name` must be in `hook.tools` (an example naming
  an unguarded tool is vacuous — guards allow unguarded tools by design).
  Make the allow examples REALISTIC near-misses, not strawmen: the
  closest legitimate calls you expect the guard to let through.
- **On this Windows machine, every example of a command names
  `tool_name: Bash`, whichever shell would run it**, and its `command` is
  the text that shell would receive: give both spellings among the
  examples, so the replay proves the pattern catches each. Here each such
  example is also replayed as a PowerShell call; on Linux the replay runs
  the Bash guard, which lets an example naming `PowerShell` through unseen.
  Give the allow examples in both spellings where both exist.
- **A hook may warn instead of deny (S-73).** Add `mode: warn` and write
  `warn_message` (up to 2,000 characters, newlines allowed) in place of
  `deny_message`; the examples become `{allow, warn}`. A warning hook
  lets the call run and hands the model the message (as
  `self-learn lrn-…: <warn_message>`, like a deny message); with
  `event: PostToolUse` it runs after the call instead of before (a deny
  guard is `PreToolUse` only). It never blocks: on any error it stays
  silent. Choose `warn` when the lesson is advice the model may rightly
  override; choose `deny` when the call is always wrong — a warning
  carries no over-block, so its `rationale` names what it warns on and
  what it stays quiet for.
- **A warning hook on Bash ignores a commit message and a file written by
  a heredoc (S-133).** Before its regex runs, exactly two shapes are
  blanked: the message of `git commit -m|-am|--message` or of `gh
  pr|issue create|comment -t|-b|--title|--body` (single-quoted, plain
  double-quoted, or `"$(cat <<'EOF'` … `EOF` … `)"`), and the body of
  `cat > FILE <<'EOF'`, `cat >> FILE <<'EOF'` or `tee [-a] FILE <<'EOF'`.
  Everything else, including every other quoted string and heredoc, is
  matched as written, so write the regex against the command and expect
  it to fire on quoted mentions elsewhere. A deny guard matches the raw
  command: quoting must never get a call past a guard.
- **On this Windows machine, a warning hook under the PowerShell tool**
  matches the command as written and, when that does not match, the
  command as the view above presents it. The view's shapes are Bash's
  quoting, applied to PowerShell text only as this second chance, so a
  warning is never quieter under PowerShell than under Bash, and it may
  fire there on a quoted mention the view hides under Bash. A deny guard
  matches the raw command under both tools.

```yaml
hook:
  mode: warn
  event: PreToolUse        # or PostToolUse (after the call)
  tools: [Bash]
  path_regex: 'git[[:space:]]+push[[:space:]].*(--force|-f)([[:space:]]|$)'
  warn_message: "a plain force push can drop a teammate's commits; prefer --force-with-lease"
examples:
  allow:
    - {tool_name: Bash, tool_input: {command: git push origin main}}
    - {tool_name: Bash, tool_input: {command: git push --force-with-lease}}
  warn:
    - {tool_name: Bash, tool_input: {command: git push --force origin main}}
    - {tool_name: Bash, tool_input: {command: git push -f}}
```

**On this Windows machine: what a guard cannot see.** Only the tool call's
own text: not the commands inside a script it runs (`.\cleanup.ps1`,
`bash build.sh`), not a command built from a variable (`& $cmd`,
`Invoke-Expression $text`), not an encoded command
(`powershell -EncodedCommand …`), and not an alias or function a profile
defines. A file written by a shell command (`Set-Content`, `Out-File`,
`>`) is a Bash/PowerShell call, never an Edit or Write: a guard meant to
protect a file from both needs `Bash` in its tools and a command pattern.
When the lesson's risk lives mostly in such places, propose a non-hook
destination instead and say why.

"""


def routing_doctrine(text: str) -> str:
    """The routing doctrine with its §5.1 (hook proposals) replaced by
    :data:`DOCTRINE_51`. When the section's heading or the next one's is
    missing, :data:`DOCTRINE_51` is appended instead."""
    start = text.find(_DOCTRINE_51_START)
    end = text.find(_DOCTRINE_51_END, start + 1) if start >= 0 else -1
    if start < 0 or end < 0:
        return text.rstrip("\n") + "\n\n" + DOCTRINE_51
    return text[:start] + DOCTRINE_51 + text[end:]



#: The file beside the routing doctrine that carries :data:`DOCTRINE_51`
#: for an agent that reads the doctrine from disk on Windows
#: (``/self-learn:review``), since the deployed doctrine's §5.1 is Linux's.
REFERENCE_51 = "routing-doctrine-windows.md"
_REFERENCE_51_HEAD = (
    "# Routing doctrine §5.1 on native Windows\n\n"
    "On native Windows, `/self-learn:review` reads this section in place of\n"
    "`routing-doctrine.md`'s §5.1, which is written for Linux; every other\n"
    "section of the doctrine applies as it is. It is the §5.1 the analyst on\n"
    "Windows is sent, and a test keeps the two identical.\n\n")


def windows_reference_51() -> str:
    """The text of :data:`REFERENCE_51`: a short head, then :data:`DOCTRINE_51`."""
    return _REFERENCE_51_HEAD + DOCTRINE_51

# ----------------------------------------------------------- the steward

def windows_unavailable() -> dict[str, str]:
    """The probe kinds the prober never runs on Windows, and why, from the
    prober's own table (:data:`premises.WINDOWS_UNAVAILABLE`), so a kind
    added there is marked in every Windows prompt without an edit here."""
    from . import premises

    return dict(premises.WINDOWS_UNAVAILABLE)


#: What works on Windows instead of an unavailable kind, where something does.
_INSTEAD = {
    "package": "use which for whether a program is on PATH",
}


def _unavailable_note(kind: str, reason: str) -> str:
    instead = _INSTEAD.get(kind)
    return f"({reason}; never write it here" + (f"; {instead})" if instead else ")")


#: The steward contract's hook-block lines (Linux) and their Windows lines.
_STEWARD_HOOK_LINUX = [
    "                tools from Edit, Write, Bash, Read, or MCP tools by name:",
    "                mcp__<server>__<tool>, or mcp__<server>__.* for every tool of one server",
    "                (a Claude in Chrome call, a znote search);",
    "                field (optional, MCP tools only) the one tool_input key the regex reads",
    "                for them; without it the regex reads the MCP tool's own name;",
    "                path_regex an extended regular expression matched against the file path",
    "                (Edit, Write, Read) or the command (Bash); a warning hook matches a Bash command's",
    "                raw text with only a commit or gh message and the body of a heredoc",
    "                written to a file (cat > FILE, tee FILE) blanked, a deny hook the raw",
    "                command;",
]
#: S-247: the native rule evaluator decides the built-in tools only, so
#: the Windows contract offers Read and no MCP tool.
_STEWARD_HOOK_WINDOWS = [
    "                tools from Edit, Write, Bash, Read (on this Windows machine a hook",
    "                cannot watch an MCP tool, so never name one);",
    "                path_regex an extended regular expression (GNU grep -E; no (?...) groups,",
    "                no \\d, no back-references) matched against the file path (Edit, Write, Read;",
    "                on this Windows machine C:\\...\\name, any letter case: match a folder as",
    "                [\\\\/]name[\\\\/]) or the command (Bash; here a guard on Bash also watches",
    "                Claude Code's PowerShell tool, so match the command as either shell spells",
    "                it: rm -rf and Remove-Item -Recurse, with the aliases ri, del, rd; [Rr]",
    "                pairs for letters whose case varies, since PowerShell ignores case). A",
    "                warning hook matches a Bash command's raw text with only a commit or gh",
    "                message and the body of a heredoc written to a file (cat > FILE, tee FILE)",
    "                blanked, and a PowerShell command as written or, when that does not match,",
    "                as that blanked view (Bash's quoting, so under PowerShell it may also warn",
    "                on a quoted mention Bash hides). A deny hook matches the raw command under",
    "                both tools;",
]
_STEWARD_EXAMPLE_LINUX = (
    "                {tool_name: <one of the tools>, tool_input: {file_path: ...} or {command: ...}}"
)
_STEWARD_EXAMPLE_WINDOWS = [
    "                {tool_name: <one of the tools>, tool_input: {file_path: ...} or {command: ...}};",
    "                a command example names Bash whichever shell would run it (never",
    "                PowerShell: Linux replays it with the Bash guard; here it is also replayed",
    "                as a PowerShell call), and the examples give both spellings so the replay",
    "                proves the pattern catches each",
]
_KIND_LINE = re.compile(r"^      ([a-z][a-z-]*) +\S")


def _kind_of(line: str) -> str | None:
    """The probe kind a contract line lists, or None: the line must be
    one of the prober's own kinds, not prose that happens to be indented."""
    from . import premises

    m = _KIND_LINE.match(line)
    return m.group(1) if m and m.group(1) in premises.PROBE_KINDS else None


def _steward_note(unavailable: dict[str, str]) -> list[str]:
    kinds = ", ".join(sorted(unavailable))
    return [
        "  ON THIS WINDOWS MACHINE: the probe kinds marked unavailable above never run here",
        f"  ({kinds}): a line with one is refused, so never write one, whatever the method",
        "  section says. A probe path, a git-file's repo included, starts with a drive letter",
        "  (C:\\...) or with ~\\ (the user's profile folder); ~/ with forward slashes only is",
        "  the spelling Linux reads too. A path with no drive letter (/etc/x) is refused here.",
        "  A git-file's path is inside its repository, with / between folders as git stores it",
        "  (src/app.py); a repo that is a junction or a symbolic link is refused.",
    ]


def steward_contract(lines: list[str]) -> list[str]:
    """The steward's output contract lines for native Windows: the hook
    block's matching lines replaced as one group, each probe kind the
    prober cannot run here marked unavailable on its own line, and the
    Windows probe note after the last kind line (appended at the end when
    no kind line is found)."""
    unavailable = windows_unavailable()
    out: list[str] = []
    i, last_kind = 0, -1
    n = len(_STEWARD_HOOK_LINUX)
    while i < len(lines):
        if lines[i:i + n] == _STEWARD_HOOK_LINUX:
            out.extend(_STEWARD_HOOK_WINDOWS)
            i += n
            continue
        line = lines[i]
        i += 1
        if line == _STEWARD_EXAMPLE_LINUX:
            out.extend(_STEWARD_EXAMPLE_WINDOWS)
            continue
        kind = _kind_of(line)
        if kind in unavailable:
            out.append(f"{line} {_unavailable_note(kind, unavailable[kind])}")
        else:
            out.append(line)
        if kind:
            last_kind = len(out)
    at = last_kind if last_kind >= 0 else len(out)
    return out[:at] + _steward_note(unavailable) + out[at:]


_PATHS_LINUX = ("Paths are absolute or "
                "start with ~/; credential and key locations are refused.")
_PATHS_WINDOWS = ("Paths on this Windows machine, a git-file's repo included, start with a "
                  "drive letter (C:\\...) or with ~\\ (the user's profile folder); one with no "
                  "drive letter (/etc/x) is refused; a git-file's path is inside its "
                  "repository, with / between folders as git stores it; credential and key "
                  "locations are refused.")


def _kind_segment(kind: str):
    """A kind's passage in the tool description: ``<kind> {fields}`` and
    its parenthesis, up to the ``; `` that ends it."""
    return re.compile(re.escape(kind) + r" \{[^}]*\}(?: \([^)]*\))?; ")


def premise_tool_description(text: str) -> str:
    """The ``premise_probe`` tool's description for native Windows: every
    kind the prober cannot run here (:func:`windows_unavailable`) marked
    unavailable in place of its fields, and the Windows path rule."""
    for kind, reason in sorted(windows_unavailable().items()):
        pattern = _kind_segment(kind)
        note = f"{kind} {_unavailable_note(kind, reason)}; "
        text = pattern.sub(lambda _m, note=note: note, text, count=1) if pattern.search(text) \
            else text + " " + note.strip()
    return text.replace(_PATHS_LINUX, _PATHS_WINDOWS) if _PATHS_LINUX in text \
        else text + " " + _PATHS_WINDOWS


# ----------------------------------------------------------- the overseer

_HELPER_LINE = "A helper is a Bash or Python script (system python3, standard library), named without an extension, under\n"
_HELPER_WINDOWS = (
    "Do not draft a helper on this machine: it runs Windows, where self-learn refuses to run them,\n"
    "so the written procedure must be enough. For a helper drafted elsewhere: it is a Bash or Python\n"
    "script (system python3, standard library), named without an extension, under\n"
)

_FORMATS_GUARD_NOTE = """
On this Windows machine a guard (a `hook` line) on Bash also watches Claude Code's
PowerShell tool, which runs commands by default: match the command as either shell
spells it (rm -rf and Remove-Item -Recurse, with the aliases ri, del, rd; [Rr] pairs
for letters whose case varies), name Bash as every command example's tool_name, and
give both spellings among the examples. A file_path here is C:\\...\\name in any
letter case: match a folder as [\\\\/]name[\\\\/]. The pattern is GNU grep -E: no (?...)
groups, no \\d, no back-references. A warning hook under PowerShell matches the command as
written or, when that does not match, with Bash's commit-message and heredoc view: it may
warn on a quoted mention Bash hides, never less.
"""


def overseer_phase_b(prompt: str) -> str:
    """The overseer's phase-B prompt for native Windows: no helper can run
    here."""
    if _HELPER_LINE in prompt:
        return prompt.replace(_HELPER_LINE, _HELPER_WINDOWS)
    return prompt.rstrip("\n") + "\n" + _HELPER_WINDOWS.replace("\n", " ").strip() + ".\n"


#: Stands for ``overseer.formats.EXAMPLE_PROJECT``.
_EXAMPLE_PROJECT = r"C:\work\example-project"


def overseer_formats(files: dict[str, str]) -> dict[str, str]:
    """The overseer's format files for native Windows: the README's helper
    rule as in :func:`overseer_phase_b`, and the guard note after it. The
    examples name a project on a drive: without one a path is not absolute
    here, and an entry that copies it is dropped."""
    from .overseer.formats import EXAMPLE_PROJECT

    out = {name: text.replace(EXAMPLE_PROJECT, _EXAMPLE_PROJECT) for name, text in files.items()}
    readme = out.get("README.md")
    if readme is not None:
        out["README.md"] = overseer_phase_b(readme).rstrip("\n") + "\n" + _FORMATS_GUARD_NOTE
    return out


# ----------------------------------------------------------- checks


def missing_passages(doctrine: str, contract: list[str], premise_text: str,
                     phase_b: str, readme: str) -> list[str]:
    """Every passage a delta expects and does not find in the Linux text it
    is given; the suite requires none (an edit of the shared text must
    update the delta)."""
    missing: list[str] = []
    if doctrine.find(_DOCTRINE_51_START) < 0 or doctrine.find(_DOCTRINE_51_END) < 0:
        missing.append("routing doctrine §5.1 or §5.2 heading")
    n = len(_STEWARD_HOOK_LINUX)
    if not any(contract[i:i + n] == _STEWARD_HOOK_LINUX for i in range(len(contract))):
        missing.append("steward contract hook-block lines")
    if _STEWARD_EXAMPLE_LINUX not in contract:
        missing.append(f"steward contract line {_STEWARD_EXAMPLE_LINUX.strip()!r}")
    kinds = {_kind_of(line) for line in contract}
    for kind in sorted(windows_unavailable()):
        if kind not in kinds:
            missing.append(f"steward contract probe line for {kind}")
        if not _kind_segment(kind).search(premise_text):
            missing.append(f"premise tool passage for {kind}")
    if _PATHS_LINUX not in premise_text:
        missing.append("premise tool path rule")
    for name, text in (("phase-B prompt", phase_b), ("formats README", readme)):
        if _HELPER_LINE not in text:
            missing.append(f"{name} helper line")
    return missing
