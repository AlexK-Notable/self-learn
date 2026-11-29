"""The Windows variants of what self-learn's agents are sent (lane w13-prompts).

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

__all__ = [
    "DOCTRINE_51",
    "missing_passages",
    "overseer_formats",
    "overseer_phase_b",
    "premise_tool_description",
    "routing_doctrine",
    "steward_contract",
]

# ----------------------------------------------------------- the analyst

_DOCTRINE_51_START = "### 5.1 Hook proposals carry the compile input"
_DOCTRINE_51_END = "### 5.2 "

#: The routing doctrine's §5.1 as the analyst reads it on native Windows.
DOCTRINE_51 = r"""### 5.1 Hook proposals carry the compile input (M3 — 02 §1 hook extension; native Windows)

You are running on native Windows. A `destination: hook` proposal
additionally carries the **structured compile input** and the **replay
examples**; the CLI generates the guard from them (you never write
executable bytes; any `script:` you emit is overwritten at stamping, like
`record_sha`). On this machine the guard is decided by self-learn's own rule
evaluator, which reads the same block.

**How commands reach a guard here.** Claude Code on Windows runs shell
commands through its **PowerShell** tool by default, and through its Bash
tool only when Git for Windows' Bash is installed. A guard on `Bash` is
registered for both tools here and matches its pattern against the command
either tool runs, so write `tools: [Bash]` (never `PowerShell`: the
validator refuses it, and the lesson must stay readable by a Linux machine
sharing the ledger, where the same record guards Bash alone). Write the
pattern so it matches the command as either shell would spell it:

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

**The matcher.** `path_regex` is a GNU extended regular expression (the
dialect of `grep -E`) matched against each line of the field's text under
the C.UTF-8 locale. It supports literals, `.`, bracket expressions with
POSIX classes (`[[:space:]]`, `[[:alpha:]]`, `[a-z]`), groups and `|`,
`*` `+` `?` and `{m,n}`, the anchors `^` `$`, and the GNU escapes `\b`
`\B` `\<` `\>` `\w` `\W` `\s` `\S`. It has no case-insensitive flag, no
`(?i)`, no `\d` (write `[0-9]`), no back-references, no lookaround and no
lazy quantifiers; a pattern using any of them, or an anchor inside a
repeated group, is refused when the proposal is checked.

**Paths.** An Edit or Write `file_path` on this machine is an absolute
Windows path: a drive letter, backslashes (`C:\Users\you\ha\.storage\auth`),
sometimes forward slashes, in any letter case (NTFS names are
case-insensitive). Match a folder as `[\\/]name[\\/]` and spell its letters
as bracket pairs where the case may vary. In the YAML, put a Windows path
or a pattern with a backslash in single quotes, which keep every backslash
as written.

```yaml
destination: hook
alternates: [skill-md]     # always include a non-hook alternate
hook:
  tools: [Edit, Write]     # subset of Edit | Write | Bash; Bash also covers
                           #   the PowerShell tool on Windows
  path_regex: '[\\/]\.[Ss]torage[\\/]'
  deny_message: "stop the HA container first — .storage is rewritten on shutdown"
examples:                  # 2–3 each; replayed against the guard at route
  allow:                   #   time — any mismatch aborts the route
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
  IS the `## Trigger` (its first ≤4 words also name the guard's file).
- **State the over-block explicitly in `rationale`** (08 §4): a
  deterministic guard usually over-blocks its conditional rule. Name what
  legitimate work the guard will refuse; the human accepts or narrows it.
- `deny_message` is one line, shown to the blocked model as
  `self-learn lrn-…: <deny_message>` — carry the *why* so the model can
  explain the refusal and pick the sanctioned alternative.
- **Every example names `tool_name: Bash` for a command, whichever shell
  would run it**, and its `command` is the text that shell would receive:
  give both spellings among the examples, so the replay proves the pattern
  catches each. Here a PowerShell call is decided exactly as the Bash call
  with the same command; on Linux the replay runs the Bash guard, which
  lets an example naming `PowerShell` through unseen. Every example's
  `tool_name` must be in `hook.tools`. Make the allow examples REALISTIC
  near-misses, in both spellings where both exist.
- **A hook may warn instead of deny (S-73).** Add `mode: warn` and write
  `warn_message` (up to 2,000 characters, newlines allowed) in place of
  `deny_message`; the examples become `{allow, warn}`. With
  `event: PostToolUse` it runs after the call instead of before (a deny
  guard is `PreToolUse` only). It never blocks: on any error it stays
  silent. Choose `warn` when the lesson is advice the model may rightly
  override; choose `deny` when the call is always wrong.
- **A warning hook on Bash ignores a commit message and a file written by
  a heredoc (S-133)** in Bash's quoting: the message of `git commit -m` or
  `gh pr|issue create|comment` and the body of `cat > FILE <<'EOF'`. A call
  through the PowerShell tool is always matched raw, so expect a warning
  there on a quoted mention too. A deny guard matches the raw command:
  quoting must never get a call past a guard.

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

**What a guard cannot see.** Only the tool call's own text: not the
commands inside a script it runs (`.\cleanup.ps1`, `bash build.sh`), not a
command built from a variable (`& $cmd`, `Invoke-Expression $text`), not an
encoded command (`powershell -EncodedCommand …`), and not an alias or
function a profile defines. A file written by a shell command
(`Set-Content`, `Out-File`, `>`) is a Bash/PowerShell call, never an Edit
or Write: a guard meant to protect a file from both needs `Bash` in its
tools and a command pattern. When the lesson's risk lives mostly in such
places, propose a non-hook destination instead and say why.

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


# ----------------------------------------------------------- the steward

#: Exact lines of the steward's output contract and their Windows lines.
_STEWARD_LINES = {
    "                path_regex an extended regular expression matched against the file path": [
        "                path_regex an extended regular expression (GNU grep -E; no (?i), no \\d,",
        "                no back-references) matched against the file path",
    ],
    "                (Edit, Write) or the command (Bash); a warning hook matches a Bash command's": [
        "                (Edit, Write; on this Windows machine C:\\...\\name, any letter case: match",
        "                a folder as [\\\\/]name[\\\\/]) or the command (Bash; here a guard on Bash",
        "                also watches Claude Code's PowerShell tool, so match the command as",
        "                either shell spells it: rm -rf and Remove-Item -Recurse, with the",
        "                aliases ri, del, rd; [Rr] pairs for letters whose case varies, since",
        "                PowerShell ignores case); a warning hook matches a Bash command's",
    ],
    "                {tool_name: <one of the tools>, tool_input: {file_path: ...} or {command: ...}}": [
        "                {tool_name: <one of the tools>, tool_input: {file_path: ...} or {command: ...}};",
        "                a command example names Bash whichever shell would run it (never",
        "                PowerShell: Linux replays it with the Bash guard), and the examples",
        "                give both spellings so the replay proves the pattern catches each",
    ],
    "      package       name": [
        "      package       name (unavailable on Windows: pacman does not manage it; never write it here)",
    ],
    "      systemd-show  property, scope, unit": [
        "      systemd-show  property, scope, unit (unavailable on Windows: no systemd; never write it here)",
    ],
}

_STEWARD_WINDOWS_NOTE = [
    "  ON THIS WINDOWS MACHINE: a probe path starts with a drive letter (C:\\...) or with",
    "  ~\\ (the user's profile folder); ~/ with forward slashes only is the spelling Linux",
    "  reads too. A path with no drive letter (/etc/x) is refused here.",
]


def steward_contract(lines: list[str]) -> list[str]:
    """The steward's output contract lines with the Windows lines in place
    of :data:`_STEWARD_LINES`' keys, and the Windows paths note after the
    probe kinds (appended at the end when the kinds are not found)."""
    out: list[str] = []
    noted = False
    for line in lines:
        out.extend(_STEWARD_LINES.get(line, [line]))
        if line == "      which         name":
            out.extend(_STEWARD_WINDOWS_NOTE)
            noted = True
    if not noted:
        out.extend(_STEWARD_WINDOWS_NOTE)
    return out


_PREMISE_TOOL = {
    "systemd-show {scope: user|system, unit, property} (`systemctl show "
    "--value`; an unbound or unset property reads as an empty value); "
    "package {name} (`pacman -Q`: the version, or not-installed); ":
    "systemd-show and package (systemd and pacman: unavailable on this "
    "Windows machine, never write them here); ",
    "Paths are absolute or "
    "start with ~/; credential and key locations are refused.":
    "Paths on this Windows machine start with a drive letter (C:\\...) or "
    "with ~\\ (the user's profile folder); one with no drive letter (/etc/x) "
    "is refused; credential and key locations are refused.",
}


def premise_tool_description(text: str) -> str:
    """The ``premise_probe`` tool's description for native Windows."""
    for old, new in _PREMISE_TOOL.items():
        text = text.replace(old, new) if old in text else text + " " + new
    return text


# ----------------------------------------------------------- the overseer

_HELPER_LINE = "A helper is bash or standard-library Python, named without an extension, under\n"
_HELPER_WINDOWS = (
    "A helper is standard-library Python (this machine runs Windows, where a bash helper\n"
    "runs only if Git for Windows' bash.exe is installed; Python runs on every machine the\n"
    "skills root reaches), named without an extension, under\n"
)

_FORMATS_GUARD_NOTE = """
On this Windows machine a guard (a `hook` line) on Bash also watches Claude Code's
PowerShell tool, which runs commands by default: match the command as either shell
spells it (rm -rf and Remove-Item -Recurse, with the aliases ri, del, rd; [Rr] pairs
for letters whose case varies), name Bash as every command example's tool_name, and
give both spellings among the examples. A file_path here is C:\\...\\name in any
letter case: match a folder as [\\\\/]name[\\\\/]. The pattern is GNU grep -E: no (?i),
no \\d, no back-references.
"""


def overseer_phase_b(prompt: str) -> str:
    """The overseer's phase-B prompt for native Windows: helpers are
    Python."""
    if _HELPER_LINE in prompt:
        return prompt.replace(_HELPER_LINE, _HELPER_WINDOWS)
    return prompt.rstrip("\n") + "\n" + _HELPER_WINDOWS.replace("\n", " ").strip() + ".\n"


def overseer_formats(files: dict[str, str]) -> dict[str, str]:
    """The overseer's format files for native Windows: the README's helper
    rule as in :func:`overseer_phase_b`, and the guard note after it."""
    out = dict(files)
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
    for line in (*_STEWARD_LINES, "      which         name"):
        if line not in contract:
            missing.append(f"steward contract line {line.strip()!r}")
    for old in _PREMISE_TOOL:
        if old not in premise_text:
            missing.append(f"premise tool passage {old[:40]!r}")
    for name, text in (("phase-B prompt", phase_b), ("formats README", readme)):
        if _HELPER_LINE not in text:
            missing.append(f"{name} helper line")
    return missing
