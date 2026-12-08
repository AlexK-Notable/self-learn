# Routing doctrine §5.1 on native Windows

On native Windows, `/self-learn:review` reads this section in place of
`routing-doctrine.md`'s §5.1, which is written for Linux; every other
section of the doctrine applies as it is. It is the §5.1 the analyst on
Windows is sent, and a test keeps the two identical.

### 5.1 Hook proposals carry the compile input (M3 — 02 §1 hook extension; native Windows)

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
- **A hook may watch a file read (S-HC-C3).** `Read` is one of the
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

