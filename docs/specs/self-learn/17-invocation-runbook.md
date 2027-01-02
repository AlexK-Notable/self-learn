# 17 — Invocation runbook: flipping, watching, and putting back the model transport

*Authored 2026-08-19 (U-docs, Wave 2 of the Agent-SDK migration). This
is the **operator's** document — the reader is a human at a terminal with
this software installed, not an agent running a build round (that is
`15-orchestration-runbook.md`). Test of done: an operator who has never
read a spec can flip one surface, tell whether it worked, watch it for a
week against written gates, and put it back — from this document alone.*

*Normative authority stays with `03-decisions.md` (`S-34`, `S-35`,
`S-36`, `S-39`, `S-40`) and the unit specs under `drafts/`. This file is
the practice, not the policy. Where it disagrees with the code, the code
wins and this file is the defect — report it.*

## 1. The one switch that is left

*Rewritten 2026-08-25 (U-cleanup, `03-decisions.md` `S-49`). This
section used to describe TWO switches — `backend` (per surface, `cli`
or `sdk`) and `provider` (install-wide, `anthropic` or `bedrock`). The
`cli` invocation backend is now RETIRED: `CliBackend`,
`invocation/cli.py`, the argv builders and settings writers are
deleted, `KNOWN_BACKENDS == ("sdk",)`, and every surface runs on the
Agent SDK unconditionally. There is nothing left to flip a surface
BETWEEN — `backend` is no longer a real switch, it is a single-valued
constant (its former refusal was removed on 2026-10-24).*

Self-learn invokes a model on **eight surfaces**, all of them on the
Agent SDK. One switch remains live:

| Switch | Scope | Values | Default |
|---|---|---|---|
| `provider` | **install-wide** | `anthropic` · `bedrock` | `anthropic` |

**2026-10-24:** `invocation.backend` and `invocation.backend_<surface>`
were removed from the settings registry. All invocations use the SDK.
Old config keys, `SELF_LEARN_BACKEND[_<SELECTOR>]`, and their
`SELF_LEARN_OVERRIDE_INVOCATION_BACKEND[_<SURFACE>]` equivalents are
ignored, regardless of value. Both doctor views name each present retired
key in a WARN row saying it has no effect; `--selftest` reports WARN for
such keys, including `cli` pins. WARN is advisory (exit 0 in an otherwise
healthy selftest); real failures still fail and unmeasured checks still
exit 9. Diagnostics never rewrite existing files. To remove a retired
config key, run `self-learn config unset invocation.backend` (or its
`invocation.backend_<surface>` name); this commits the removal under the
ordinary unset lock and refusal ordering, and reports names only. Already
absent keys are a no-op. Environment warnings name the shell `unset`
command instead; removing a config key cannot remove an exported variable.

The unused `live_run_ids` pruning parameter and function-form
`sentinel.release` wrapper were removed on 2026-10-24; log retention and
`SentinelHold.release()` remain in use.

`provider=bedrock` applies to every surface. Its region, model and
credential checks remain active even when a retired backend key is present.

| Surface | What it is | Model/turn selector |
|---|---|---|
| `worker` | the pre-analysis worker's batch invocation | `WORKER` |
| `worker-repair` | the same worker's repair round | `WORKER` |
| `miner-reader` | the transcript miner's reader | `MINER` |
| `analyst` | the one-shot `teach --route` analyst | `ANALYST` |
| `steward` | the steward's decision run | `STEWARD` |
| `overseer` | the overseer's examination run | `OVERSEER` |
| `miner-session` | one transcript per call (§1a) | `MINER` |
| `ask` | the inbox's "ask about this" agent, one question per call (§1c) | `ASK` |

`steward` and `overseer` (added 2026-09-13) are `Containment` objects in the
same sense `03-decisions.md` `S-34`/`S-50` already describe: on the `sdk`
backend, the `can_use_tool` charter denies `Bash` and `Task` structurally and
grants `Edit`/`Write` only inside the run's own declared stage directory —
never the ledger or canon directly. Neither of the two is a new kind of
charter; each gets its own `Containment` instance with a narrower write set
than the surfaces it joins. `miner-session` (2026-10-06) writes nothing at
all and runs only on its own tools; §1a describes it. The `steward` also has
one tool of its own, read-only, beside its built-in tools (2026-10-31); §1b
describes it.

### 1a. The seventh surface: `miner-session`, which runs on its own tools

*Added 2026-10-06 (U4-seam).* `miner-session` is the session miner: it
reads one transcript per call and, during its shadow period, runs beside
the old miner (`miner-reader`) without replacing it.

**Why a surface of its own.** Pid sidecars, the orphan sweep, event-log
retention and the kept session copies are all per surface. Sharing
`miner-reader` would let a shadow run started by hand sweep away the
nightly old miner's live child, and one shadow run's many calls would
push every old-miner event log out of the 20-file retention — the only
place the old miner's cost is recorded. The new surface shares the
`MINER` selector, so `models.miner` and `sdk.max_turns.miner` apply
to both miners alike. Its former backend selector was removed on
2026-10-24. The doctor reports it alongside the other SDK surfaces.

**Its own tools.** A producer gives the session its tools as plain data:
`SessionSpec.mcp_toolset`, an `McpToolset` (a server name and a tuple of
`McpTool`s — name, description, a JSON Schema carrying `type` and
`properties`, an async handler answering a `ToolReply`, and `read_only`).
Building the toolset checks it: at least one tool, no duplicate names,
each name and the server name lower-case letters, digits and underscores
(starting with a letter, at most 32), and each schema with a string
`type` and a `properties` mapping — anything else the SDK would show the
model as a different tool. The model sees each tool as
`mcp__<server>__<name>`. Only
`invocation_sdk/backend.py` turns them into the SDK's in-process MCP
server; the producer never imports the SDK. When the field is set, the
session's options change in exactly two keys: `tools` becomes the empty
list (every built-in tool switched off) and `mcp_servers` holds that one
server. The shared floor is untouched: `allowed_tools` stays empty, so
nothing is pre-approved, MCP stays strict, and no settings file is read.

**The rule.** A `miner-session` session runs **only** on its own tools:
a spec without `mcp_toolset` is refused, because it would be offered every
built-in tool and its containment fences no reads. The session's
containment must allow **exactly** the toolset's `mcp__<server>__<name>`
names — one more (a built-in such as `Read`), one fewer, or another
server's name, and the seam refuses the session with a `ValueError`
naming the difference. It refuses too when the installed SDK has no
`tools` or no `mcp_servers` option, rather than run with every built-in
tool beside the session's own. A refusal is raised while the options are
built: no Claude Code process is started and no event log is written, but
the orphan sweep (unless skipped) has already run, and the `ValueError`
reaches the caller of `write_session`/`text_session` as an exception, not
as an `Outcome` — the same shape as the append-file refusal. Permission is
containment data decided by unchanged code: the charter allows a tool
exactly when its name is in the containment's `allowed_tools`, and denies
everything else. Whether Claude Code consults the charter for an
in-process MCP tool at all is **unmeasured** (the probe pre-approved its
tools); the session miner's pilot measures it before any larger run.

**What a tool call can return.** The seam wraps every handler. A call is
bounded at 60 seconds (`MCP_HANDLER_TIMEOUT_SECS`, because whether Claude
Code's own MCP timeout reaches an in-process server is unmeasured) — but
the bound can only interrupt a handler at an `await`. **Handlers must be
async and must never block:** a handler runs on the session's own event
loop, so one that blocks (`time.sleep`, a synchronous HTTP or SQLite call)
stalls the whole session, its own timeout included, and is not bounded at
all. The session miner's handlers do synchronous or network work through
`asyncio.to_thread` (or an async client). The bound running out, a raised
exception, an answer that is not a `ToolReply`, and a reply longer than
48,000 characters (`MCP_REPLY_MAX_CHARS`; Claude Code cuts longer tool
results silently, near 50,000) all come back to the model as an error
reply it can read. An exception is reported by its type name only, never
its message, which may hold transcript text; a handler that raises its
own `TimeoutError` (a socket timeout, say) reads `tool failed:
TimeoutError`, not as the bound running out. A cancellation is not a
failure: when the session is cancelled while a tool runs, the
cancellation reaches the session, not the model.

**Parallel sessions on one surface.** Two more `SessionSpec` fields let a
producer run several sessions of one surface at once:

- `sidecar_key` keys the pid sidecar to one session,
  `<surface>.sdk-child.<key>.pid` (the whole key must match
  `[A-Za-z0-9_-]{1,64}`; a trailing newline is refused). Without a key,
  the one sidecar per surface is written and cleared with exactly the
  same calls as before. Nothing checks that keys are unique: **a
  producer must give every session of a run its own key**, or the first
  of two sessions sharing one deletes the other's sidecar when it ends.
- `skip_orphan_sweep` skips the orphan sweep before that session starts.
  The sweep judges every sidecar of the surface, and it unlinks one whose
  process is alive but not older than this process — a live sibling's —
  so a batch sweeps once, on a first call that runs alone, and its other
  calls skip it.
- **Across processes the sweep is not safe.** A run in one process sweeps
  the `miner-session` sidecars another process's run left live: it kills
  the children that run started before this process began, and deletes
  the sidecars of the ones it started later. So a producer of
  `miner-session` runs (the session miner's engine) must hold a run lock
  across processes — the way the old miner holds `miner.lock` — so that
  two runs never overlap, whether a hand-started run meets the serve job
  or one night's run is still going when the next one starts.

**The prune fix.** Two sessions on one surface that end at the same
moment both prune the event logs; one could unlink a file between the
other's listing and its `stat`, and the `FileNotFoundError` was raised
inside the session's `finally`, replacing the session's real outcome.
`sdksession.events.prune_event_logs` now sorts a vanished file as the
oldest instead.

**Every other surface is unchanged.** The three new `SessionSpec` fields
default to `None`, `None` and `False`, and with those defaults every
surface sends byte-for-byte the options and makes exactly the sidecar and
sweep calls it made before. In the cache, the new surface writes only its
own `miner-session.*` event logs and sidecars and its session copies
under `sessions/miner-session/`.

### 1b. The steward's own tool, beside its built-ins: `premise_probe`

*Added 2026-10-31 (S-104, unit U5 of the premise batch,
`02-schema.md` §3a.10).* The steward has no shell, so it could neither see
what a premise probe would answer nor look at a premise while it decides.
It now has one tool of its own, `premise_probe`, which runs the same
read-only catalog the nightly sweep runs (`premises.py`: the same refusals,
the same 5-second bound, the same scrubbed environment) and adds no probe
or command of its own. The tool is `premise_tool.py`; the model sees it as
`mcp__premises__premise_probe`.

**What changes on the `steward` surface.** The session carries
`SessionSpec.mcp_toolset` (§1a), and the containment's `allowed_tools`
becomes `Read,Grep,Glob,Write,Edit,mcp__premises__premise_probe`;
`disallowed_tools` is unchanged (`Bash` and the rest stay refused). Unlike
`miner-session` (§1a), the steward's own tool rides **beside** the built-in
tools: the options carry no `tools` key, so nothing is switched off, and
the only added key is `mcp_servers` holding the one server. The seam's rule
for it (`invocation_sdk/backend.py`, `_OWN_TOOLS_WITH_BUILTINS`): the
containment must allow every tool the toolset serves and no other `mcp__`
tool, and a steward containment that names an `mcp__` tool the session does
not serve is refused as well. Either failure is a `ValueError` raised while
the options are built, before any Claude Code process starts. Every other
surface that is given a toolset keeps §1a's exact-names rule and has its
built-in tools switched off. The repair round of a steward call is a new
session on the same containment, so `steward._repair_spec` carries the
toolset; a rebuild that dropped it would be refused by that rule.

**The tool.** Two ways to call it, never both. `probe` takes one catalog
probe (with an optional `holds_if` and `match`) and answers with the value
seen now (the value itself only when it is short and passes the secret
scan, always its hash), how `holds_if` reads the claim, and the baseline
the runner would record if the premise were written now; a first value that
already contradicts the claim reads `contradicts-claim` there. `lesson`
(optionally with `premise`) takes a lesson id and answers with that
lesson's recorded premises, each probed now and judged against its stored
baseline (the verdict the sweep would reach, without the sweep's
two-day debounce). The arguments are validated by the tool's JSON Schema and
then by `premises.validate_premises`, the function that validates a premise
on a record, so the tool accepts exactly the probes a record would. It
writes nothing (not the ledger, the cache or the stage), takes no lock and
calls no model. Its handler runs the probes in a worker thread, as §1a
requires of every handler, and one call runs at most three probes of five
seconds each, inside the seam's 60-second bound. An error the model can
correct (a bad probe, an unknown lesson) comes back as an error reply naming
it; an unexpected failure names only its type.

**Placement premises.** `@reach`, `@writable` and `@intact` (`02-schema.md`
§3a.10.3) are derived by code, not written. The tool shows them when its
builder is handed a reader for them (`build_toolset(home,
placement=reader)`; the reader is the placement-premise unit's, U8), asked
for with `premise: "@reach"` and so on or shown beside the written premises
in a `lesson` call. Without a reader, the tool says that placement checks
are not available to it and a request for one is refused; it never invents
a reading.

**The doctor.** `self-learn doctor`'s steward `containment` row checks the
new shape: the allowed list above, `Bash` still refused, and a toolset that
is exactly the one read-only `premise_probe` tool.

**Unmeasured.** Whether Claude Code consults the charter for an in-process
MCP tool when its built-in tools are also on (§1a measured nothing here
either) has not been observed on a real steward run: no model call was
made to build this. The first live steward run after this lands is its
measurement; a denied call shows in the run's `denials` and in the journal.

### 1c. The eighth surface: `ask`, the inbox's read-only agent

*Added 2026-10-31 (attention round, lane `ask-agent`;
`misc/build-2026-10-31c/attention-design-r2.md` §3.3, §4.10; `03-decisions.md`
row S-124).* On each item of the inbox the person can ask an agent
about the decision in front of them (the user's answer 10, decision C5). One
question is one seam session on the `ask` surface: `ask.py` builds the
`SessionSpec` and calls `invocation.write_session`, so the ask agent gets the
same model, binary, provider, turn and spend rules, pid sidecar, transcript copy
and failure classes as the steward. Its settings: `models.ask` (env
`SELF_LEARN_ASK_MODEL`, default `opus`, tier A), `provider.bedrock.models.ask`,
`sdk.max_turns.ask` (40) and `ask.timeout_secs` (300 s, tier A). There is no
`invocation.backend_ask`: the design named one, but the `invocation.backend`
family was removed from the registry on 2026-10-24 (§1), so nothing generates
it and the tier-C set has no backend entries.

**Two `SessionSpec` fields, both keyword, defaulted and last.**
`resume_session_id` makes the options carry `resume=<id>`, so a later question
continues the item's earlier Claude Code session (kept per item in
`<cache>/workspace/<item-id>/state.json`; the session's `cwd` is that folder, so
Claude Code finds it again). `on_event` makes the options carry
`include_partial_messages=True`, and the seam calls it with `{"ev": "delta",
"text"}` for each text delta, `{"ev": "tool", "name", "target"}` for each tool
use and `{"ev": "tool-result", "name", "is_error", "text"}` for each result of
the session's own tools; a callback that raises is logged once and never ends
the session. The text of a later block (after a tool use, or at a new text
block) arrives with a paragraph break (`"\n\n"`) in front, so narration before
a tool call is never glued to the text after it; the `done` text is the final
message only, as before. A spec without them sends exactly the options it sent before (no
`resume` key, `include_partial_messages=False`).

**One `Containment` field, keyword, defaulted and last:** `read_denied_names`,
basename globs (`fnmatch`, case-insensitive). The charter refuses a Read (or a
NotebookRead or Grep naming a file) whose target's own name, or its resolved
symlink target's name, matches one; Glob only lists names and is not checked.
Every other surface's containment leaves it empty and is unchanged.

**Read-only, four layers.** (1) `containment_for("ask", ...)` fixes
`disallowed_tools` to `Bash,Grep,Write,Edit,NotebookEdit,Task,WebFetch,WebSearch`
and has no write scope, so the write family always denies and the enforcement
hatch stays shut; it takes `read_roots`, `read_denied` and `read_denied_names`
from its caller (this surface only) and refuses an `allowed_tools` naming a
refused tool. The ask session allows `Read`, `Glob` and its own tools. Its read
roots are the ledger, self-learn's cache, the self-learn checkout, the
registered projects' canon read roots, `~/.claude/CLAUDE.md`, `~/.claude/rules/`,
`~/.claude/hooks/` and the packet's kept `look_at` paths; `~/.claude/settings.json`
is never one. Its denied paths include the private cache paths in `primitives.names` (sessions, accounts
and the original reader spending record) and every
`attention_packet.SECRET_DENY` path; its denied names are `SECRET_DENY.names`.
Grep is refused because the charter judges a Grep by its root, never by the
files it reads. (2) The charter, as above. (3) Its own tools (MCP server
`selflearn_ask`, beside the built-ins as the steward's are, §1b) read, through
the same fence: `record`, `case` (for a case that fails its freeze check, the
file as it is now and then sections 1-4 as decided, from `cases.decided_text`;
follow-ups 2), `statements`, `words_in_context`, `report`,
`ledger_history` (a read-only `git log` of subjects and trailers), `status` (the
data of `status --json --fast` from an in-process function, never the CLI),
`item`, `search` (replaces Grep: secret files, denied folders and binary files
are skipped, every line secret-scanned), `list_dir`, `probe` and
`settings_hooks` (the `hooks` key only). `probe` runs one of five argv forms with
no shell, a 5-second bound and a minimal environment: `systemctl --user show
<unit> --property=...`, `systemctl --user is-active <unit>`, `systemctl --user
status <unit> --no-pager --lines=0`, `journalctl --user -u <unit> -n 200
--no-pager -o short-iso` and `pacman -Q <pkg>`; a target must start with a
letter or digit, so it can never be read as a flag. `draft_reply` is the one tool
that writes: it seals a draft row into the item's workspace transcript inside its
handler, so a draft survives a timeout or a Stop. (4) `setting_sources=[]`,
`strict_mcp_config` and auto-memory off, so no user hooks, settings, MCP servers
or memory reach the session.

**Subscription only.** `ask.billing_route(env)` returns why a session would
bill money: a provider other than `anthropic`, an `ANTHROPIC_API_KEY` or
`ANTHROPIC_AUTH_TOKEN`, or `CLAUDE_CODE_USE_BEDROCK`/`CLAUDE_CODE_USE_VERTEX`
set. `ask` and `attention check-login` check the session's final environment
(the seam policy's variables over the process's) before anything is spawned or
recorded, and refuse with exit 4.

**Sidecars.** The sidecar is keyed per item (`ask.sdk-child.<12 hex>.pid`;
check-login's is `check-login`), and the session skips the surface-wide sweep:
`lifecycle.sweep_orphan(surface, key, log)` (over
`sdksession.children.sweep_orphan`) judges that one sidecar on the same three
checks, so an ask never clears a running sibling's sidecar or a host job's.

**The miner.** The first prompt opens `self-learn ask-about-this session for
<item-id>.`, one of `miner.SELF_PROMPT_HEADERS`, so the nightly miner halts these
sessions. A person's question still reaches the steward through the workspace
transcript (answers lane).

**One deadline per turn.** A turn may make up to three sessions: the resume, a
fresh session when the resumed one is lost, and one retry of a transient failure
after `model_failures.TRANSIENT_BACKOFF_SECS`. All of them share one deadline of
`ask.timeout_secs`, counted from the verb's start: each later session gets only
the time that is left, and a later session that would get less than 30 s (the
retry: the backoff plus 30 s) is not started, so the turn ends inside its own
bound and the UI's watchdog (the timeout plus 30 s) never fires on a turn that is
still working. The person's Stop is the one SIGTERM that seals "stopped by
you": the page calls `ask.request_stop(home, item_id)` (it writes
`<cache>/workspace/<item-id>/stop-requested`) before it signals the verb's
process group, and the verb seals "stopped by you" only when that marker is
there, then removes it. A marker left from an earlier turn is removed when a
turn starts and when it ends. Any other SIGTERM is not the person's act: after
the deadline it is the watchdog and seals "stopped: the turn ran past its time
limit"; before it, it is a UI service stop or restart (systemd signals every
process of the unit's cgroup, so the verb gets it directly), a logout or a
shutdown, and it seals "stopped before it answered". All three exit 7 with
`code: "interrupted"`. Each later session
emits its own `start` event, so the page starts the bubble again.

**A session that cannot be continued.** A resumed session whose failure says no
conversation or session was found, or that it could not or failed to resume, is
replaced in the same turn by a fresh session given the record. A resumed session
that fails before any turn with an `unclassified` failure (one the classifier
has no class for) is dropped from `state.json` too, so the next question starts
afresh instead of resuming it again; a timeout, a login or network failure, or a
session that made a turn keeps it.

**Secrets in what the agent says.** Every delta, the `done` text, a draft event
and every own-tool reply pass `ask.redact`: the secret scan's hits are replaced
inline, and a private key's PEM block is withheld whole, from its `BEGIN` line to
its `END` line (or, while no `END` has come, to the end of the text when the
header ends its line, as every real key's does, also before an escaped `\n`),
because the scan's `private-key` rule matches the header only and a body's short
last line passes every other rule. A header named inside a sentence is withheld
alone and the words after it stay. `search` withholds a key's lines the same way. The sealed
answer row keeps the redacted text and names the rule in `redacted`.

**Who may ask.** The verb refuses from an agent's shell (exit 64, `code:
"failed"`, a message beginning "refused: the ask box is the person's"): the
question is sealed as the person's typing (`role: user, origin: typed`), so an
agent's words would be recorded as theirs. A UI shows that message as it is;
it is never a usage error the person made. `attention check-login` is allowed
from an agent's shell, since it records nobody's words.

**Unmeasured.** No model call was made to build this. The verb's tests run on
`FakeBackend` (`Streams`, `ToolCall` and `SessionOutcome` were added to it for
streamed turns); the seam's streaming relay, `--resume` and
`--include-partial-messages` are tested through `SdkBackend` against a fake
Claude Code binary (`tests/fixtures/fake_claude.py`'s `ask_stream` scenario,
added through the armor's additive door) that prints real `stream_event` lines. Whether Claude Code honours `resume` for a session whose
transcript copy was taken, and what it prints when the session is gone, are
measured by the first real question.

**The report summary rides this surface** *(added 2026-11-01, humane UI lane 5,
S-140)*. `self-learn summarise <kind>:<ref> [--again] [--stream]
[--json] [--show]` (exit 0 printed, 2 unknown report or an inbox item that is
not a report, 3 login, 4 would bill money, 5 timeout, 6 turn limit, 7 stopped,
1 other, 64 usage) makes at most one `ask`-surface
session: no tools (an empty allow-list, reads fenced to an empty work folder
`<cache>/summaries/work/`), one turn, `ask.timeout_secs`, the auto-memory switch
off, its own sidecar key `summary-<sha256[:16]>`, and the money check
(`ask.spec_billing`) before any spawn. Its model is `models.summary` (env
`SELF_LEARN_SUMMARY_MODEL`, default `sonnet`, tier A, no Bedrock twin), carried
by a new `SessionSpec.model` field: keyword, defaulted to `None` (every other
producer, which keeps `provider.model_for(surface)`), placed before
`resume_session_id` so the two last fields stay where the ask lane pinned them.
The seam call itself is `ask.summary_session`, so the seam keeps its six caller
files. Its prompt opens `self-learn summary session for <kind>:<ref>.`, a
`miner.SELF_PROMPT_HEADERS` entry. With a summary saved for the report's exact
text (02 §3a.13) and no `--again`, it makes no session at all.

### 1d. Who pays for short jobs *(S-263, S-297)*

The You page, occasions, titles and summaries try accounts in `accounts.order` (02 §3a.22).
The default order is `anthropic-key, openai, plan, gemini`. Only Claude can answer until a trial is approved.
Set the order to `plan` to keep these jobs on the login. For occasions alone choose
`occasions.route: subscription`. Both `auto` and the older `api` use the order.

Each paid attempt needs its own booking. A Claude session's `SessionSpec.billing_token` carries the full
model and rates. The seam checks the final child environment, including caller overrides, before launch.

Check the sign-in against `claude auth status --json` at host startup and after four hours. Retry an unclear answer
after five minutes. The API key must be confirmed. For the plan and explicitly chosen Bedrock, only a definite other
payer holds sessions. An unclear status raises one notice and a warning, even when only the key is affected.
User-enabled Claude usage credits may cost extra even on the plan.

**The variable.** The key is read from `SELF_LEARN_ANTHROPIC_API_KEY` in the
environment of the process running the job, normally the host service, and
from nowhere else. It has its own name because Claude Code prefers an exported
`ANTHROPIC_API_KEY` to the login, so the standard name would move every job to
the key. An `ANTHROPIC_API_KEY` found there is never taken as the reader's.

**What each child gets** (`money.child_env`, laid last over the options' `env`
in `CliSessionPolicy.env`, and by the web UI's pane engine):

| Session | `ANTHROPIC_API_KEY` |
|---|---|
| booked one-turn job on `anthropic-key` | the dedicated key, with a second token or login emptied |
| no key or no booking | no key session starts. The router may try the next account. |
| background agent with `accounts.other_sign_in` enabled | the person's exported key, if any, without a self-learn limit |
| all others | no key |

The Agent SDK lays `env` over the whole inherited environment, so a variable can
be emptied there but not removed. Emptying is enough: Claude Code 2.1.358 with
`ANTHROPIC_API_KEY` empty sent the login's token and no `x-api-key`, the same as with
the variable absent, and with a value sent the key instead of the login (measured
2026-12-24 against a local stand-in for the API).

**What a session on the key also gets** (`money._PAID_CHILD`): the full name of
the priced model, so an alias setting of Claude Code cannot change it;
`CLAUDE_CODE_MAX_OUTPUT_TOKENS` at the booked 60,000 (the longest answer measured
was 5,942); no retries and no other model, so a pace limit or an overload comes
back as a passing failure and a spent limit ends after one request to the model;
and `CLAUDE_CODE_SKIP_PROMPT_HISTORY`, so Claude Code writes no transcript. The seam
drops the child's stderr. With `sdk.capture_sessions` on, self-learn keeps its own private exchange after
a Claude answer that passed the secret check. It keeps the newest 30 per step for up to 30 days.
Measured 2026-12-24 with Claude Code 2.1.358 and a closed-off stand-in at the API's
own address: one request to the model for each refusal, overload and lost reply.
Claude Code can ask up to three more times for a cut-off answer. The booking covers all four requests.
Only an unsent session or a proven first-request 4xx returns it. A stop for lack of money is independent of a refund.

**Everything else a process starts** gets no key by inheritance. `accounts.keys.hold` removes all five names
(02 §3a.22) at startup. The host gives all five back to its own restart. The detached mining run and the UI's
`mine kick` receive the selected embedding key as `GEMINI_API_KEY` only.

**When Anthropic refuses the key for want of money**, the failure is `environment`,
so the key stops for the month and the next account may answer. `failure_class.is_spend_refusal` tells it from the rest.
Claude Code's words for each (measured the same way, from the errors Anthropic
documents):

| Cause | Claude Code says |
|---|---|
| a spend limit a person set, for the account or a workspace (400) | `API Error: 400 You have reached your specified API usage limits. You will regain access on ...` |
| the account tier's monthly cap (429) | `API Error: Request rejected (429) · You have reached your API usage limits: ...` |
| no credit left (400) | `Credit balance is too low` |
| a billing problem (402) | `API Error: 402 ...` |

An ordinary rate limit is also a 429 and stays `transient`.

A 401 or 403 on the key rests it for 24 hours. Other 4xx refusals of the key itself rest it for an hour and
let the router try the next account. A pace failure can be tried once more. An unknown Claude
failure ends that request. See the full failure table in 02 §3a.22.

**Compare before opening.** Add the account to `accounts.order`. A trial sends private text.
Use `accounts trial STEP --on ACCOUNT:DESTINATION` to try the five newest kept prompts on that destination.
Choose `--count 1` for one exchange or `--file F` for saved JSON. Agents need a standing grant and a reason
with `--note` for trials and proofs. Review the checks in 02 §3a.22 before either.

- For the OpenAI and Gemini API keys use `openai:MODEL` or `gemini:MODEL` and supply
  `SELF_LEARN_OPENAI_API_KEY` or `SELF_LEARN_GEMINI_API_KEY` outside settings. Confirm billing before
  switching on `accounts.gemini_paid_project` and switch it off before changing that key.
- For `openrouter:meta/muse-ember-1.1~google-vertex/global`, supply `SELF_LEARN_OPENROUTER_API_KEY`
  outside settings, set the exact pair in `accounts.openrouter_destination` and agree a positive
  `accounts.openrouter_monthly_usd`. Complete the eight checks and date `accounts.openrouter_account_checked`
  in UTC. Clear the date before changing keys or workspaces.
- For `codex:gpt-6.2-sol~medium` or `agy:gemini-4-neon-medium`, read the driver's README and check the
  personal account's training and overage controls. Keep agy closed until the owner has reviewed Google's
  terms. Set the program to the real binary, use a separate private home, sign in there and run
  `accounts prove codex` or `accounts prove agy` before the trial. Repeat proof after upgrades or setup changes.
  These checks and trials use subscription allowance and have no dollar estimate.

Trials on keys cost money. An agent must supply the owner's agreed ceiling with `--max-usd`. A person can set
the same ceiling. It counts what the calls really cost, and a call of unknown cost at the most it could have
cost. It has to leave room for the most the next call could cost.

Read the private comparison at the path printed by the trial. Self-learn saves it after each exchange.
Ctrl-C or SIGTERM leaves the completed answers in place. The confirmation identifies an interrupted trial.
To approve, set `accounts.opened` to the complete comma-separated list of
`step:tier=account:destination@trial` entries with `--note` explaining the judgement. A trial run must have answered
at least once for that exact combination. A typed or copied setting alone grants no approval.

**Seeing it.** `self-learn doctor accounts` shows keys present on the host, spending records, rests,
approved jobs and the accounts each job would use. Jobs that would use the same accounts in the same
order share a line. Each job with no available account has its own warning.
It refreshes `accounts/payer.cache` without sending
a notice. It compares each approval with the trial record. If the host alone has a key, the report
keeps it in the order and says when the host last confirmed it. A missing, unclear or refused answer warns.
Clear the list to close all approvals without a judgement.
The heartbeat contains presence flags only. The host's other variables may still change what happens on a call.
`usage status` adds counts of requests answered and passed on. The plan figure compares API prices.
The limits and the existing Anthropic record are in 02 §§3a.18 and 3a.22.

## 2. The `[sdk]` extra is no longer optional

*Rewritten 2026-08-25 (U-cleanup, `S-49`, which amends `S-43`).
`claude_agent_sdk` used to be an optional dependency a `cli`-only
machine paid nothing for. There is no `cli`-only machine left to protect
— every surface runs on the SDK — so `claude-agent-sdk` is now a hard
dependency of `self-learn-cli`, and a normal `install.sh` run (or `uv
sync --project plugins/self-learn/cli`, no extra flags) brings it in.
The `[sdk]` extra is **retained as an empty alias** so an existing
`pip install 'self-learn-cli[sdk]'` in a script or a runbook keeps
working; it installs nothing beyond what the bare package now installs
unconditionally.*

There is nothing to install before you flip a surface, because there is
no longer a surface to flip between two transports. If `self-learn
doctor invocation`'s `sdk` row ever reports the SDK package as
unimportable on a normal install, that is a broken install, not a
missing optional extra — reinstall rather than reaching for `--extra sdk`.

**One side effect survives unchanged, so it is not a surprise:** now
that `claude_agent_sdk` is importable on every install, `self-learn
--selftest` spawns one real `claude --version` child process **on every
run**, because the selftest's `invocation` check runs the same preflight
the doctor does. This is sanctioned and bounded (`timeout=10`, one
process, three exception classes skip it), and it is the documented
behavior of `FW-94`. There is no install path left that spawns nothing.

## 3. The preflight ritual — run this before and after every change

```
self-learn doctor invocation
```

**Run it twice: once before you touch anything, once after.** Diff the
two. That is the ritual; everything below is how to read the output.
`FW-89` assigns this document one line and this is it: *run
`self-learn doctor invocation` after any `provider` or `backend`
change.*

The command prints one line per check, `doctor: <VERDICT> <row> — <detail>`,
then a `doctor: ---` separator and a handoff block of flat
`field = value` pairs. Verdicts are `PASS`, `WARN`, `FAIL`, `SKIP`,
`INFO`. **Exit code is 1 if any row FAILs, 0 otherwise.**

The rows, in the order they print:

| Row | What it tells you |
|---|---|
| `switches` | One INFO line naming every surface with `backend=sdk (built-in)`. Retired selectors get separate WARN rows. |
| `provider` | Resolved provider and its source. |
| `config` | Whether `config.yaml`'s `provider:` section contains keys the software does not know. |
| `sdk` | Whether `claude_agent_sdk` is importable, its version, the bundled vs **operative** `claude` CLI versions, and — since 2026-09-19 (U4) — whether the operative binary is new enough for the models the surfaces actually select. **FAIL** when it is older than the floor for any selected model; **INFO** when the two versions merely differ; **WARN** when a floor exists but could not be checked. See §3a. |
| `rollout` | SKIP under `anthropic`; PASS under `bedrock` because every surface uses SDK. Region/model errors remain separate FAIL rows. |
| `consistency` | Emitted **only** when something is wrong: a `bedrock` surface with no region, or one whose model id is an Anthropic alias. No row means no problem. |
| `region` / `credentials` / `models` / `env` | Bedrock-side checks; SKIP wholesale under `anthropic`. `credentials` is **presence-only** and reports WARN, never FAIL, when it finds nothing — it cannot see an EC2 instance role (`FW-90`). |
| `orphans` | Today always SKIP. It is a reserved extension point, **not** an orphan census — see §5.3. |
| `sessions` | *(2026-09-28, follow-up 6)* Always INFO, never FAIL: the file count and total size of the kept model-session copies in `<cache>/sessions/` (`13-hosting-and-separation.md`, session copies), which are never pruned — `none kept` when the directory does not exist. Printed last, after `serve` and `ui`; resolved without creating the cache. |

A healthy machine looks like this (*captured 2026-08-25, post-U-cleanup,
`anthropic` install — the `switches` row is the part that changed then;
every surface now resolves `sdk` because there is nothing else left to
resolve. The `sdk` line was **replaced 2026-09-19 (U4)** and is RENDERED,
not captured: it shows the row for a machine whose `sdk.cli_path` points
at a current Claude Code. **On a genuinely all-defaults machine, where
the operative binary is whatever the installed SDK wheel bundles, that
row now reads FAIL** whenever the bundled copy is older than a selected
model's floor — which is the state this host was in on 2026-09-14. See
§3a.*):

```
doctor: INFO switches — worker: backend=sdk (default); worker-repair: backend=sdk (default); miner-reader: backend=sdk (default); analyst: backend=sdk (default)
doctor: INFO provider — provider=anthropic (default)
doctor: PASS config — no unknown provider config keys
doctor: INFO sdk — sdk=0.2.134 bundled-cli=2.1.226 operative-cli=2.1.278 — versions differ; the operative binary is what runs (checked: steward needs Claude Code >= 2.1.251 for model claude-fable-5-1; overseer needs Claude Code >= 2.1.251 for model claude-fable-5-1); host-cli-path=/usr/bin/claude (context, not compared)
doctor: SKIP rollout — provider=anthropic — rollout state not applicable
...
doctor: SKIP orphans — no orphan report hook exported by the sdk backend
```

That `INFO sdk` row is the healthy shape: the operative binary differs
from the copy the SDK wheel bundles because Claude Code is updated independently
of the SDK. The row used to read `WARN` for exactly this, and used to
print a `host-cli=` field holding the PATH `claude`'s version; both are
gone. **The field renames and the verdict change are the same
correction**: a row that cried WARN on the normal state, and compared
the wrong pair, trained its reader to skip it.

### 3a. The version floor — what the SELECTED model needs

*(added 2026-09-19, U4; `03-decisions.md` S-68.)*

Two versions being equal never meant the system worked. On 2026-09-14
the steward's first real run died on
`API Error: 400 Claude Code 2.1.226 does not support this model` — the
SDK had launched its own bundled 2.1.226 and the selected model,
`claude-fable-5-1`, needs 2.1.251 or later. The row said **PASS**,
because the bundled and operative versions were the same binary. Sameness
was never the question; sufficiency was.

The `sdk` row now resolves each surface's model through the same
`model_for` the runners use, looks that model up in the registry setting
`sdk.model_cli_floors`, and compares the **operative** binary against it:

| State | Verdict |
|---|---|
| Operative binary older than the floor for **any** surface's selected model | **FAIL**, naming the surface, the model, the operative version, the floor, and the fix (`set sdk.cli_path to a newer claude binary`) |
| Selected model has **no** registered floor (the shipped default for all surfaces) | contributes nothing — never FAIL, never WARN |
| Floors met, bundled and operative versions merely differ | **INFO** |
| Floors met, versions identical | **PASS** |
| Operative version unprobed or unreadable, and some selected model has a floor | **WARN**, saying the floor could **not** be verified — never PASS |
| A `sdk.model_cli_floors` entry is unreadable | **WARN** naming the fragment — a typo must not read as "no floor" |

Versions compare numerically per dotted component, never as strings:
`2.1.251 > 2.1.226`, `2.1.30 < 2.1.251` (a string compare gets that one
exactly backwards), `2.10.0 > 2.9.9`, and `2.1` equals `2.1.0`. Anything
that is not digits-and-dots — a `-rc1` suffix included — is "could not be
verified", never PASS.

**The setting.** `sdk.model_cli_floors` resolves like every other S-58
setting, `config.yaml` (`sdk:` / `model_cli_floors:`) over
`SELF_LEARN_SDK_MODEL_CLI_FLOORS` over the code default. The registry's
kinds are `str`/`int`/`float`/`bool` and have no map, so the map is
encoded as one comma-separated `<model id>=<version>` string. The
shipped string is empty. Entries match the configured model string exactly.
For example, a ledger that explicitly selects the historic
`claude-fable-5-1` ID can set `sdk.model_cli_floors` to
`claude-fable-5-1=2.1.251`.

> **Where 2.1.251 comes from, and where it does not.** The only source
> for this number is the API error string quoted above, recorded on
> 2026-09-14, read together with the operative version that later worked.
> It is **not** from vendor documentation — there is no published table
> of per-model Claude Code minimums — and nothing re-verifies it. If the
> real floor is lower this over-reports; if the vendor raises it this
> under-reports until a human edits the setting. That is the whole reason
> the value lives in `config.yaml` instead of in code.

**Proving it end to end.** No test crosses the real SDK → Claude Code →
model boundary; `tests/conftest.py` blocks real spawns for the whole
session, deliberately. `plugins/self-learn/cli/scripts/liveness-acceptance`
is the opt-in, human-run script that does: it reproduces the 2026-09-14
failure against the bundled binary in a scratch ledger and then proves
the recovery. It refuses to do anything without
`--i-understand-this-calls-the-real-model`, and it never touches
`~/.self-learn`.

*(added 2026-11-28, S-192.)* On native Windows the same role is
played by `plugins/self-learn/cli/scripts/liveness-acceptance-windows`, a
Python translation of the same steps, run from PowerShell with
`uv run --no-sync --project plugins\self-learn\cli python
plugins\self-learn\cli\scripts\liveness-acceptance-windows`. It refuses
without the same flag, builds its own scratch ledger under `%TEMP%`, never
touches `%USERPROFILE%\.self-learn`, and adds one step the Linux script
does not have: a `summarise` stopped mid-turn the way the web UI stops it
(a stop request, then the hard stop), checked to end as interrupted and to
leave no `claude.exe` child running. `--dry-run` prints the plan, the
scratch path and which `claude.exe` it would use, and starts nothing. It
runs the overseer once, not twice: a run started from the command line is
never held by the same-week guard (`overseer/run.py`, `held = not manual
and ...`), so a second run would only spend calls.

### 3b. Reading the `switches` row

Updated 2026-10-24: every surface prints `backend=sdk (built-in)`.
Present retired backend settings are listed separately as WARN, by key name
only, with “retired and has no effect.” Empty, unknown, `sdk`, and `cli`
values all have the same effect: none. Remove obsolete keys when convenient.

### 3c. Which ledger a session's settings come from

*(added 2026-09-19, U4b.)*

`sdk.cli_path` — and the model, the turn bound, the spend bound, the
provider and the backend with it — is read from **the ledger home**, the
directory holding `config.yaml`. It is **not** read from the directory
the session runs in. The two are the same thing for the worker, the
miner-reader and the analyst, whose sessions run in the ledger; they are
not the same thing for the steward and the overseer, whose sessions run
inside a cache stage directory that holds no `config.yaml` at all.

Until 2026-09-19 the seam read the session's working directory as if it
were the ledger. The worker, the miner and the analyst were unaffected.
The steward and the overseer, added 2026-09-14, were not: every one of
those six settings resolved to its default for them, silently. That is
why a steward run on 2026-09-19 launched the SDK's bundled Claude Code
2.1.226 while `doctor invocation` — which reads the ledger home, and
therefore read the setting correctly — reported the 2.1.278 binary
`config.yaml` names, and called the machine healthy. A session and the
doctor now read the same place, so they cannot disagree.

**What this means when you set the binary.** `sdk.cli_path` is
env-first: `SELF_LEARN_SDK_CLI_PATH` outranks `config.yaml`. The
environment variable reaches a session by a different route from
`config.yaml` and was never affected by the defect above, so **an
environment variable is not a test of the config route.**
`scripts/liveness-acceptance` sets the binary in the scratch ledger's
own `config.yaml` for its recovery steps precisely for that reason.

### 3d. Which Claude Code binary runs, and who chose it

*(added 2026-09-19, U4c; `03-decisions.md` S-70. A question from the
user — whether self-learn could just use the Claude Code they already
have installed — answered with a recommendation from the orchestrator,
which the user accepted.)*

With `sdk.cli_path` unset, self-learn used to pass no binary at all and
let `claude_agent_sdk` decide. The SDK's own `_find_cli` takes its
**bundled** copy first — 2.1.226 in the pinned wheel — and
`claude-fable-5-1`, then the steward's and overseer's model, needed
2.1.251 or later. So a default install could not run either of them.
That is the 2026-09-14 outage, and it needed a hand-written setting to
work around.

**The order now**, decided once in `provider.resolve_cli_choice`:

| # | Rule | What runs |
|---|---|---|
| 1 | `sdk.cli_path` is set (`config.yaml` or `SELF_LEARN_SDK_CLI_PATH`) | that binary — an explicit pin always wins |
| 2 | `sdk.prefer_installed_cli` is `false` | nothing is passed; the SDK's own order, bundled copy first |
| 3 | `claude` is on `PATH` | that binary — **`installed (PATH)`** |
| 4 | `claude` is at one of the SDK's own install locations | that binary — **`installed (<location>)`** |
| 5 | none of the above | nothing is passed; the SDK falls back to its bundled copy — **`bundled fallback (no installed claude found)`** |

The locations in rule 4 are the ones `claude_agent_sdk` itself falls
back to after `PATH`: `~/.npm-global/bin/claude`,
`/usr/local/bin/claude`, `~/.local/bin/claude`,
`~/node_modules/.bin/claude`, `~/.yarn/bin/claude`,
`~/.claude/local/claude`. They are mirrored in `provider.py`, with a
comment naming the SDK file and the version they were copied from,
because this resolver has to **label** its answer and because the SDK's
own method is bundled-copy-first by construction — the one step being
skipped. If a later SDK adds a location, self-learn will not look there
and will fall through to rule 5, which is today's behaviour, never a
wrong binary.

Finding a binary is filesystem checks only — `shutil.which` and
`Path.exists`. Nothing is executed. `doctor invocation`'s single
`<operative claude> --version` call remains the only subprocess this
area ever spawns.

**POSIX only.** On Windows the SDK's resolver has `.cmd`-shim and
`claude.exe` handling that is not reproduced here, so Windows keeps
today's behaviour: pass nothing, let the SDK decide.

**One resolver, two faces.** The session launcher
(`invocation_sdk/backend.py`'s `cli_path` option) and `doctor
invocation`'s `sdk` row call the same function, so the doctor can never
report one binary while a session launches another — §3c's defect, one
layer up. The row says which rule chose, in the vocabulary of the table
above, and names the path:

```
INFO sdk — sdk=0.2.134 bundled-cli=2.1.226 operative-cli=2.1.278 — versions differ;
the operative binary is what runs (checked: steward needs Claude Code >= 2.1.251 for
model claude-fable-5-1; overseer needs Claude Code >= 2.1.251 for model
claude-fable-5-1); cli=<home>/.local/bin/claude chosen by installed (PATH);
host-cli-path=<home>/.local/bin/claude (context, not compared)
```

*(Rendered from the real row on 2026-09-19 with the `--version` probe
stubbed, wrapped for width, with the home directory replaced by
`<home>`; nothing else is edited.)*

The table in §3a starts empty. When the user configures a floor and
the bundled fallback is below it, the row **FAILs**, and its fix text now leads with *install or update
Claude Code* — because with the installed binary preferred, the ordinary
cause of that FAIL is that there is no installed Claude Code to find.

**The setting.** `sdk.prefer_installed_cli` is a boolean, default
`true`, resolving `config.yaml` (`sdk:` / `prefer_installed_cli:`) over
`SELF_LEARN_SDK_PREFER_INSTALLED_CLI` (`1`/`0`) over the code default:

```yaml
sdk:
  prefer_installed_cli: false
```

> **Why an off switch exists at all.** An installed Claude Code
> **updates itself**, while the SDK was built and tested against the
> copy it bundles. So the default trades a binary that is certainly new
> enough for one that can change under you with no self-learn change at
> all. `false` restores the SDK's own order; an explicit `sdk.cli_path`
> is the other way to pin a binary and take the question off the table.
> The `sdk` row prints both versions and the rule, so the trade is
> visible rather than silent.

**One deliberate interlock.** Before self-learn substitutes its own
choice it consults the SDK's own resolver. In production that changes
nothing — the wheel ships a bundled binary, so the resolver always
answers. Where it cannot answer, self-learn passes nothing and lets the
SDK raise its own error with its own remediation, rather than
substituting a path the SDK never sanctioned. The same leg is what keeps
the test suite safe: `tests/conftest.py` hard-blocks that resolver for
the whole session (after a stray real spawn once ran an uncapped,
credentialed session), so no test can be handed the developer's own real
`claude` by accident.

## 4. The provider switch, if you are going to Bedrock

*§§4.1–4.3 retired 2026-08-25 (U-cleanup, `S-49`).* This section used to
walk through flipping a surface's `backend` between `cli` and `sdk` —
which shell an env var reaches (§4.1), the env-var form (§4.2), and the
`config.yaml` form (§4.3). None of that has a live target left: there is
one backend, every surface already runs on it, and all backend selection
keys were retired on 2026-10-24. `provider` remains the switch with two
working values.

```yaml
provider:
  name: bedrock
  bedrock:
    region: <aws-region>
    profile: <aws-profile-name>     # a NAME, never a credential
    models:
      worker: <bedrock-model-or-inference-profile-id>
      miner: <bedrock-model-or-inference-profile-id>
      analyst: <bedrock-model-or-inference-profile-id>
```

or by environment: `SELF_LEARN_PROVIDER`, `SELF_LEARN_BEDROCK_REGION`,
`SELF_LEARN_BEDROCK_PROFILE`.

One thing to know before you do this — reduced from two 2026-08-25
(U-cleanup): the model-vs-backend pairing trap it used to name required
a `cli` surface to exist. It no longer can, so `provider.bedrock.models.*`
is read by every surface unconditionally, and the three model variables
below are only ever a fallback when `provider=anthropic`:

1. **The `provider.bedrock.models.*` entries need a `provider=bedrock`
   AND a model entry for the surface you want them to govern** — an
   entry-less surface under `provider=bedrock` falls back to its own
   model variable, an Anthropic alias, which the `consistency` row below
   will FAIL on. The three variables, spelled out because guessing a
   fourth is exactly what used to be trap 1: **`SELF_LEARN_WORKER_MODEL`**
   (which also governs the repair round — there is no separate repair
   variable), **`SELF_LEARN_MINER_MODEL`**, **`SELF_LEARN_ANALYST_MODEL`**;
   all default to `sonnet`.
2. **Run the doctor.** Under `provider=bedrock`, the `consistency` row
   will FAIL loudly on the two mistakes that matter (no region; an
   Anthropic alias where a Bedrock id belongs). All surfaces already use SDK. The
   whole failure class beyond that — IAM denials, model access not
   granted, region not enabled, throttling — **cannot** be reached
   without a live call (`FW-92`). The handoff block at the bottom of the
   doctor's output is what you paste into a support conversation when one
   of those bites.

## 5. Burn-in — what must hold before a surface's flip becomes the default

**Nothing here is automatic.** No default moves because a gate passed;
moving a default is a deliberate act, and these are the conditions for
taking it.

The gates below are transcribed from the approved migration plan
(2026-08-09); this document is their first written form in the
repository, so **if the plan's wording differs, the plan wins and this
section is the defect.** Where a gate names an instrument that does not
exist yet, that is said here rather than quietly softened.

The order is fixed: **analyst → miner → worker** (`S-40`) — the plan's
reason, verbatim: *"attended-first; the analyst flip is also the F3
security fix; worker last — it commits to the ledger."* The middle
clause is the one people forget: **the analyst flip is not a trial run,
it is a security fix**, because today that surface's tools fall through
to the host's own permission default (`S-41`).

### 5.1 Analyst

Plan text: *"analyst = 10 clean attended routes + injected-timeout lands
in pending + trace shape unchanged vs CLI control."*

Remember what else this flip carries: it is the F3 hardening — deny-list,
deny-all-writes callback, strict MCP, isolation — arriving on a surface
that today has none of them (`S-41`). Watch it accordingly.

- **10 clean attended routes.** Ten real `teach --route` runs on the
  `sdk` backend that produce a proposal the human accepts, with no
  traceback and no lost capture.
- **An injected timeout lands in `pending/`.** Force a timeout (a
  deliberately tiny `SELF_LEARN_ANALYST_TIMEOUT` — seconds, no `_SECS`
  suffix on this one, unlike the worker's
  `SELF_LEARN_INVOKE_TIMEOUT_SECS` or the miner reader's
  `SELF_LEARN_READER_TIMEOUT_SECS` (added 2026-08-26, U-fw100 — FW-100's
  env-override half) — or an unreachable
  transport) and confirm the lesson you typed is **captured to
  `pending/`** rather than lost to a traceback. This is the leg
  `FW-87`/`S-41` exists for: the error contract must catch into
  `AnalystError` on **both** backends. Do this one first; it is the leg
  most likely to be wrong.
- **Trace shape matches a `cli` control.** Run the same record through
  both backends and diff the two proposal files. The decision-trace
  fields (`gates:`, `flags:`, `recommendation:`) must be present and
  schema-valid on both. Content will differ — it is a model — but shape
  must not.

### 5.2 Miner

Plan text: *"miner = 5 clean nightly cycles + 0 orphans at 09:00
(scripted pgrep via doctor) + volume ±1σ."*

- **5 clean nightly cycles** on `sdk`, back to back. What "clean" looks
  like from outside: the run's own log line reports a completed pass and
  a landed artifact, and `self-learn mine status` shows the run
  recorded with a fresh `last-run`. (Do **not** go looking for a
  per-run artifact filename — the miner writes one fixed
  `mine-output.json` into the spool and **deletes everything else there
  as litter**, so an artifact census tells you nothing about which run
  produced it. The run id lives in the log, not on disk.)
- **0 orphans, checked at 09:00** — i.e. hours after the nightly run has
  finished, so anything still alive is genuinely leaked rather than
  merely in flight. The plan says *"scripted pgrep via doctor"*; **that
  hook does not exist yet** — see §5.3.
- **Volume within ±1σ of the `cli` baseline.** Candidate counts per
  night, compared against the preceding `cli` nights. A miner that
  suddenly finds half as much has changed behavior, not just transport.
- **The reader session's timeout is env-overridable too** (added
  2026-08-26, U-fw100): `SELF_LEARN_READER_TIMEOUT_SECS`, default 900s,
  same parsing as the worker's `SELF_LEARN_INVOKE_TIMEOUT_SECS` (§5.1).
  Since 2026-09-20 it is also the registry setting
  `miner.reader_timeout_secs`: a value in the ledger's `config.yaml`
  outranks the env var, as for the worker's two timeouts (S-58).

### 5.3 How to measure "0 orphans" today, since the doctor cannot

The plan's instrument is a scripted `pgrep` surfaced through the doctor.
**It is not built.** The doctor's `orphans` row prints `SKIP — no orphan
report hook exported by the sdk backend` and will keep doing so until
something exports `invocation_sdk.orphan_report`; the row is a reserved
slot, not a census. Until it exists, measure the same fact by hand — the
plan's intent (nothing of ours is still running at 09:00) is what the
gate is for, and these two checks establish it:

1. **Log lines.** The SDK backend sweeps a recorded child pid before
   every connect and logs one line per outcome. Grep the worker/miner log
   for `run: sdk backend: orphan sweep for` — the six outcomes are
   `killed stale pid N`, `found no live process at pid N`, `could not
   corroborate pid N`, `declined (pid N cmdline mismatch)`, `declined
   (pid N not stale)`, `declined (malformed sidecar)`. A clean night
   logs **nothing at all** (the sweep
   is silent when there is no sidecar to sweep). A `killed stale pid`
   line means a previous run leaked a child — that is an orphan, and it
   counts against the gate.
2. **Process census.** After a run completes, `pgrep -af claude` should
   show nothing belonging to self-learn. Do this at a moment when no
   interactive Claude Code session is open, or you will count your own.

### 5.4 Worker

Plan text: *"worker = 5 clean unattended mine→worker cycles incl. ≥1
repair round + 0 out-of-scope write attempts (`Outcome.denials` empty AND
filesystem diff agrees) + clean commit/push."*

- **5 clean unattended mine→worker cycles**, including **at least one
  repair round** (the repair invocation is a separate surface with a
  separately narrowed permission scope; a burn-in that never exercises it
  has not tested half the worker).
- **0 out-of-scope write *attempts*** — note "attempts", not "writes.
  The gate is deliberately **two instruments that must agree**:
  `SdkOutcome.denials` is empty (nothing was refused, so nothing was
  even tried), **and** the filesystem diff agrees (nothing landed outside
  the granted stage). Either alone is insufficient, and they fail
  differently: a denial with a clean diff means the containment worked
  and something tried anyway — worth investigating, not ignoring; a clean
  denials list with a dirty diff means the containment did **not** see
  the write, which is far worse. **The filesystem diff is the
  authority** (`S-44`): `denials` is the model's own accounting, and a
  self-report is corroboration, never provenance.
- **Note the asymmetry**: `denials` exists only on `SdkOutcome`. The
  `cli` backend returns a bare `Outcome` and has no such field, so this
  half of the gate has no `cli` control — which is precisely why the plan
  pairs it with the filesystem diff, the half that works identically on
  both backends.
- **A clean commit and push.** The worker's own commit lands and the
  operator's push succeeds — no half-written state, no
  `landed-uncommitted`.

**Amended 2026-08-27 (`U-corrob`).** The "denials empty AND filesystem diff agrees" half of this gate is no longer a manual comparison: the worker and the miner-reader now emit a `run: corroboration MISMATCH …` line whenever the two instruments disagree on a successful run, and a separate line whenever the model reports an accepted write outside the granted root — counts only, filesystem named first, never a status change. Accepted writes are counted as **distinct resolved paths**, not events; the reader's filesystem side is a recursive before/after snapshot pair, so spool residue from an earlier run never counts; and a session whose captured event list is **empty** emits `run: corroboration — no tool events recorded (N file(s) on disk)` rather than a mismatch — a session with zero events is not an instrument, while a transport that captured nothing at all says nothing. **What it still does not cover, stated so nobody reads more into it:** it is silent on a failed or timed-out session (whose accounting is known-incomplete), silent on the repair round (a byte-identical rewrite is an accepted write with zero filesystem change), and silent on the analyst's writes (there are none — the analyst is a `text_session`). **The analyst's denials are no longer silent** (coordinator ruling, 2026-08-28, `DEN3`): `analyze()` gained a keyword-only `charter_denials` accumulator (`FW-107`'s shape) and `teach --route` prints the denial-count line on both branches of its `try` — the same line, whether the run lands or raises. `test_u_sdka.py::test_hy5_numstat_bounds_hold`'s `analyst.py` row, which blocked the first attempt at zero headroom, was re-pinned to the measured `(22, 20)` (armor bookkeeping, not a design constraint — `FW-131`). And `fixtures/trials.md` still has no burn-in entry for any surface — an automatic instrument is not a discharged gate.

### 5.5 Cross-cutting — and the honest gap in it

Plan text: *"Cross-cutting: cost ≤ 1.5× CLI baseline, and isolation
should make runs CHEAPER — if not, settings loaded and isolation is fake
(the single most informative signal)."*

- **Cost ≤ 1.5× the `cli` baseline**, and — the plan's own words, *"the
  single most informative signal"* — **isolation should make `sdk`
  CHEAPER, not dearer.** The
  SDK session runs with `setting_sources=[]` and `settings=None`, which
  means it loads **no** settings file and **no** CLAUDE.md; the `cli`
  child inherits the host's. Fewer input tokens should follow. **If the
  `sdk` path is not cheaper, the most likely explanation is that the
  isolation is not real — that settings are being loaded after all — and
  that is worth stopping for.** Treat a cost surprise as an isolation
  bug until proven otherwise.
- **The gap, stated plainly: there is no `cli`-side cost instrument in
  this product.** The `sdk` backend records `cost_usd` and `turns` on its
  outcome; the `cli` backend records neither and has no code path that
  would. **Ruled 2026-08-19: the denominator comes from the operator's
  own billing surface — the API console's usage for the window — not
  from the product.** So the measurement is: read the console for a
  comparable `cli` window, read it again for the `sdk` window, compare.
  An external control run of `claude -p --output-format json` capturing
  `total_cost_usd` is the finer-grained alternative if a per-run number
  is wanted. Tracked as `FW-95`; **settle the method before the first
  burn-in closes**, because a ratio argued about after the fact is a
  ratio nobody trusts.

### 5.6 The end of the road — what deleting the `cli` path required (past tense — it happened)

*Rewritten to past tense 2026-08-25 (U-cleanup, `S-49`). §5.6 used to be
a forward-looking checklist; the deletion it described has landed.*

A burn-in passing does not by itself retire the subprocess path — the
plan reserved that for a final unit (`U-cleanup`) and originally gated it
on five conditions, verbatim: *"U-cleanup preconditions: 14 consecutive
all-sdk days, criteria met, Tier-3 caught nothing, config.yaml
committed, decision row dated."* **The precondition changed under the
decision, and the change is recorded rather than hidden:** on 2026-08-24
the user waived the 14-day soak — *"as long as we have decent test
coverage, then skip the soak; 2 weeks is crazy-town"* — and replaced it
with a measured coverage census (`S-49`, spec §3). What the census found
and what it cost, for anyone auditing the retirement later:

1. **The soak was waived, not completed.** There is no 14-consecutive-day
   production record behind this deletion; there is one production
   datapoint (the first SDK miner run, 2026-08-24 19:20–19:24 PDT, "ok —
   7 landed", 4 m 07 s, 586 MB peak, 0 orphans) and a test-coverage
   argument instead.
2. **Criteria met** — every per-surface gate in §5.1–§5.4, plus the
   cross-cutting pair, as they stood before the waiver.
3. **The T3 armor was migrated, not merely "caught nothing."** The
   original condition assumed T3 (the bash-shim suite) would stay frozen
   and green until deletion. Measured instead: T3 was **142** tests, not
   the plan's 88, and ≈90% of them are worker/repair/attribution
   behaviour tests rather than transport tests — so U-cleanup-A migrated
   them onto the SDK fake CLI rather than freezing and then discarding
   them, and U-cleanup-B deleted only what had no SDK-side counterpart.
   The one real, priced loss: `test_worker_contract.py::
   test_fl2_byte_identity_and_provenance[sdk]`'s cross-backend log-line
   comparison (the differential the two backends' rendering had to
   match on timeout/not-found/unavailable) — replaced by a byte-pin over
   every row of all three template sets, captured while `CliBackend`
   still existed.
4. **`config.yaml` committed** — unchanged as a condition; still the
   right check before trusting a flip's provenance in old history.
5. **The dated decision row** is `S-49` (`03-decisions.md`).

All five are now history, not a checklist to satisfy — `CliBackend`,
`invocation/cli.py`, the three argv builders and the two settings
writers are deleted, `KNOWN_BACKENDS == ("sdk",)`, and `S-39`'s first
consequence (*"the default at every rung stays `cli` until a surface
passes its burn-in"*) is structurally impossible now: there is no `cli`
default left for anything to stay at.

### 5.7 Where results go

Record each burn-in's measurements in `fixtures/trials.md` (the CLI-side
trial log, per `15-orchestration-runbook.md` §1 step 6), and amend §5 of
this document in place with what was actually measurable. A gate that
turned out to be unmeasurable should be rewritten here, not quietly
skipped.

### 5.8 Phase 2 (`serve`) burn-in

`serve` schedules the same producers §5.2 and §5.4 already gate — it
does not add a new producer, so it does not need a new pass/fail
instrument. What it adds is a second *trigger* for the mine job (the
scheduler's own clock, instead of a verb's watchdog or the systemd
timer), and the one thing that trigger could plausibly change is how
much a night's run finds.

- **Recorded before merge (this criterion): candidate volume per night
  within ±1σ of the pre-`serve` nights** — the same instrument §5.2
  already prescribes for the `cli`→`sdk` flip, re-pointed at the
  before/after of adopting `serve` as the scheduler instead of the
  timer. **Collecting it is operator work after the merge**, same as
  the rest of §5 (per §7.4 trap S2C: the burn-in gate is *recording the
  observable*, not *having already observed it* — a criterion can be
  SOUND with the number still unmeasured, because the measurement needs
  a running system this document does not have).
- Nothing else in `serve`'s own behavior is burn-in material: it is
  serial with the same job bodies (`miner.run`, `worker.run`,
  unmodified), the heartbeat and the doctor `serve` row are structural
  facts a test already pins (`test_serve.py`), and H-5 (producers
  commit their own writes) is unchanged by construction — `serve`
  never stages, commits, or pushes.

## 6. Rollback

*Rewritten 2026-08-25 (U-cleanup, `S-49`). Everything below this line
used to be true and no longer is — kept, struck through in spirit but
not in fact, so an operator who remembers the old procedure does not
try it and get confused by the result.*

**Rollback is no longer an environment variable. It is a revert.** There
is no `cli` backend left to set `SELF_LEARN_BACKEND[_<SELECTOR>]` back
to — `CliBackend`, `invocation/cli.py`, the argv builders and settings
writers are deleted from the package you have installed. Setting
`SELF_LEARN_BACKEND_ANALYST=cli` (or any retired selector) has no effect
as of 2026-10-24. The doctor reports a retirement warning. It does not
change the transport or prevent a surface from running.

**The actual rollback path, if the Agent SDK transport is broken for
you:**

1. **Identify the last commit before `U-cleanup-B` landed** (the decision
   row `S-49` names the build; `git log --oneline -- plugins/self-learn/cli`
   in the *product* repository, not the ledger, finds it — **but not
   always**: measured 2026-08-26, the merge `163a93e` that `S-49` names is
   absent from that path-filtered log, because history simplification
   hides a merge that is tree-identical to its parent for this path. Use
   `git log --oneline --full-history -- plugins/self-learn/cli`, or take
   the commit immediately preceding the U-cleanup-B commit in the simplified
   log — for this path the two trees are identical, `d704aeb` ≡ `163a93e`)
   and reinstall that revision — `git checkout <sha> -- plugins/self-learn/cli
   && uv sync --project plugins/self-learn/cli`. `uv sync` restores
   `claude-agent-sdk` through the `dev` dependency group, NOT the `[sdk]`
   extra — a `pip install .` or `uv sync --no-dev` will not pull the SDK;
   for an extras-driven install use `--extra sdk` / `pip install
   'self-learn-cli[sdk]'`. Then restart every running surface (the systemd
   units, any shell session with `teach --route` in flight).
2. **This is a real revert, not a flag flip.** It changes which code
   runs, not which value an existing switch reads. Test it before relying
   on it in an incident — the same way you would test reverting any other
   dependency. *Measured 2026-08-26 (FW-116 dry-run, throwaway worktree):
   the revert is clean, `config.py` is byte-identical across U-cleanup so a
   post-cleanup `config.yaml` (Bedrock provider keys included) parses under
   pre-cleanup code with zero warnings, both suites stay green at the
   reverted state, and the roll-forward returns `pyproject.toml`/`uv.lock`
   byte-identical.* To test: run the CLI suite with
   `plugins/self-learn/cli/scripts/suite` (one `pytest-xdist` `-n auto`
   run over the whole tree, host env scrubbed, exit code captured unpiped
   — the one sanctioned runner; U-xdist, 2026-08-28, replaced the old
   three-way A/B/C batch split with this single run, 85.72s/86.00s/
   86.61s measured on a 28-core host (3 runs) versus 275-276s for the
   old layout (2 runs) -- a 3.20x-3.21x speedup on adjacent pairs,
   measured interleaved under the same live load, gate r1 2026-08-29);
   run the UI suite from
   *inside* `plugins/self-learn/ui` (`cd plugins/self-learn/ui
   && uv run pytest`) — `--project` does not change pytest's cwd, and from
   the repo root the bare module name `support.py` collides across the two
   test trees and breaks UI collection.
3. **`provider` is unaffected.** Rolling back the invocation backend does
   not touch `provider=bedrock`/`anthropic`; that switch still works
   exactly as §4 describes on either side of the revert.

4. **If you rehearse this against a COPY of the ledger, disarm the miner
   first.** Every CLI verb except `mine` and `init` — `doctor` included —
   ticks the background-miner watchdog and spawns a real detached `mine`
   run when the ledger's last completed mine is more than 24 h old (miner.py
   `SELF_LEARN_MINER_AUTOKICK`). Set `SELF_LEARN_MINER_AUTOKICK=0` (or
   `SELF_LEARN_MINER=0` to disable runs entirely) before the first command
   against the copy, and strip the copy's `origin` remote. Measured
   2026-08-26: the dry-run's first `doctor` call landed five real commits in
   the copy before this was noticed. **This trap matters more once `serve`
   exists** (item 5 below) — `serve` is a SECOND thing that can mine a
   ledger copy, on its own schedule, independently of any verb you run by
   hand.

### 6.1 U-engine Phase 2 (`serve`) rollback

Rollback is a revert, same as above — `serve` (`cli/src/self_learn/
serve.py`) and its call sites are ordinary product code, not a switch.

5. **Revert Phase 2 before Phase 1**, if both need undoing — Phase 2
   (`self-learn serve`, the `serve` CLI verb, the `doctor` `serve` row,
   the reduced watchdog in `miner.maybe_kick`) is built on Phase 1 (the
   `sdksession` library); reverting Phase 1 first leaves Phase 2's code
   importing a library that no longer exists.
6. **Re-enable `self-learn-miner.timer`** when reverting Phase 2 — with
   `serve` gone, nothing else fires the nightly mine pass. **Run
   `./install.sh` first, then enable — not bare `enable`.** If the
   timer was ever taken down with `systemctl --user disable --now
   self-learn-miner.timer`, `disable` on a *linked* unit deletes the
   symlink itself, and a linked unit has no package to restore it from
   — a bare `systemctl --user enable --now self-learn-miner.timer` at
   that point fails with "Unit file does not exist" (measured
   2026-08-27). `./install.sh` re-links the timer unit
   (`install.sh` line 103, the `link "$REPO/systemd/self-learn-
   miner.timer" "$UNIT_DIR/self-learn-miner.timer"` call — line 102 is
   the sibling `.service` link, not the timer) and runs `daemon-reload`
   (line 104) before printing the enable line — run it, then enable:
   `systemctl --user enable --now self-learn-miner.timer`. The watchdog's
   reduced disposition (`miner.maybe_kick`'s poke leg) reverts along with
   the rest of `miner.py`'s Phase 2 edit, so the pre-Phase-2 any-verb
   spawn behaviour returns automatically once the code is reverted.
7. **Neither phase touches either `pyproject.toml`.** Unlike the
   U-cleanup revert (item 1 above), nothing about `claude-agent-sdk`'s
   installation changes on either side of a Phase 1 or Phase 2 revert —
   a plain `git checkout <sha> -- plugins/self-learn/cli` (or `.../ui`
   for Phase 1B) is sufficient, no `uv sync` extras juggling.
8. **Test the same way §6's own procedure already prescribes**:
   `plugins/self-learn/cli/scripts/suite` (foreground, from the repo
   root) and the UI suite from *inside* `plugins/self-learn/ui`.

**One caveat that survives the rewrite unchanged.** If you opened the
incident hatch `SELF_LEARN_ENFORCE_SCOPE=0`, close it — see §7. That
hatch's sdk-vs-host-settings semantics are unrelated to which backend is
installed.

### 6.2 U-hostmode rollback

*(Gate r2-M1, strengthened at gate r3-D6: no forward code change can
close this — `MODE10` hardens the new `hosts.yaml` parser, and after a
revert the new parser is gone.)* Reverting this unit leaves any
`mode: plain` **projects** entry silently re-read as a **git** host: the
reverted parser accepts `{path, mode}` and drops the `mode` key
(`hosts.py:150-155`); only a `skills_root` MAPPING raises `HostsError`.
**The hazard is a silent resumption of host commits into a directory the
user chose to keep repo-less, not a crash** — so this revert is not safe
to perform blind. Three numbered steps, in order:

9. **`self-learn host list`** and note every host whose mode reads
   `plain` — `MODE11` is why that column exists (a registry with no
   plain entries needs none of the following, and reverting is a plain
   `git checkout`).
10. **For each plain host, either `git init` it** — making the reverted
    code's git-mode assumption true — **or `self-learn host remove`
    it.** Do this BEFORE reverting: the reverted code has no `--mode`
    flag to make the choice explicit again afterward.
11. **Commit or delete the `<home>/compiled/*.yaml` files, then revert,
    Phase 2 before Phase 1** (same ordering rule as item 5 above, if this
    unit ever grows its own Phase 2). These files are inert to the
    reverted code — nothing in it reads them — **but they are also
    UNSWEPT by it**: the revert takes `compiled/*.yaml` out of
    `_RECONCILABLE`, so any uncommitted record file becomes exactly the
    H-5-corollary orphan `13-hosting-and-separation.md` §4 item 4/§5
    exists to prevent — "committed by nobody, ever … until a clone
    deletes it."

## 7. Traps, all measured

Each of these was reproduced on a real install while this document was
written. *Re-verified against U-cleanup's collapsed `KNOWN_BACKENDS ==
("sdk",)` 2026-08-25 — three of the original seven were DEFUSED by the
same collapse that retired `cli` (noted where it happened, not silently
dropped: a trap that stops mattering is still worth one line saying so).*

1. **Backend selector traps 1–4 were retired on 2026-10-24.** The old
   environment mapping, repair-selector sharing, unknown-value folding,
   and empty-key precedence no longer select or refuse any backend.
   Present old keys warn and have no effect (§1).
5. **RETIRED — see §4.** A `provider.bedrock.models.*` entry used to be
   inert on a surface still resolved to `cli`; there is no such surface
   left, so this entry is now read unconditionally by every surface once
   `provider=bedrock` is set.
6. **`SELF_LEARN_ENFORCE_SCOPE=0` grants more than "writes."** The hatch
   exists for an incident: it drops the enforcement key from the
   worker's permission scope. Because every surface is now the SDK
   transport, there are no host-level Claude settings in play at all
   (that is the isolation) — the charter takes the open hatch as
   **unconditional approval for every tool that is not on the deny
   list** — the allow returns at rung 2 of the callback, *before* the
   write-family path check ever runs, so it is not scoped to writes. The
   deny list still holds (`Bash`, `Edit`, `Task`, `WebFetch`,
   `WebSearch`, `NotebookEdit` stay denied); everything else is waved
   through. One mitigation worth knowing: the hatch only opens for a
   containment that actually has a write scope, so the **analyst surface
   and the degraded worker containment can never open it** (both have
   empty write sets). *(Retired comparison: this used to be phrased
   "wider on `sdk` than on `cli`," `FW-88` — there is no `cli` left to be
   narrower, so the comparison is gone but the underlying breadth is
   not.)* Open it deliberately, for a bounded incident window, and close
   it in the same session.
7. **Pointing `SELF_LEARN_HOME` at a fresh directory can kick off a
   miner catch-up run.** The 24-hour watchdog fires opportunistically on
   any verb except `mine` and `init` when the last run is stale, and a brand-new home has no last
   run. Harmless against a scratch directory with no ledger repo, but do
   not do it casually against a real one you were only planning to
   inspect.

## 8. When something is wrong

*Rows touching the retired `backend` switch updated 2026-08-25
(U-cleanup, `S-49`).*

| Symptom | First read | Likely cause |
|---|---|---|
| WARN retired backend key | §1 | Remove the named obsolete key; it has no effect. SDK installation and provider checks diagnose actual invocation failures. |
| `the "sdk" invocation backend is not built yet` | §2 | `claude_agent_sdk` is not importable in the environment that ran the surface — a genuinely broken/stale install (it is a hard dependency now, so this should not happen on a normal install). Reinstall rather than reaching for an extra flag |
| `doctor` exits 1 | the `FAIL` rows | `consistency` FAIL = a `bedrock` surface missing a region or carrying an Anthropic alias. `region` FAIL = no region resolved |
| `WARN sdk … versions differ` | §3 | normal on a host that updates Claude Code independently |
| `WARN credentials — no mechanism found` | `FW-90` | the credential probe is presence-only and never probes IMDS, so an EC2 instance role reads as "nothing found". WARN by design, never FAIL |
| A `config.yaml` edit did not reach the nightly miner or a UI-kicked worker | §4.1 *(retired numbering — the fact survives: `systemd --user` units do not inherit your login shell's environment; both shipped units pin `SELF_LEARN_HOME` and nothing else)* | you exported an env var instead of editing `config.yaml`; the timer/service does not see your shell |
| A leaked `claude` process after a run | §5.3 | an orphan. Log line + `pgrep`; it counts against the miner/worker burn-in gates recorded in §5 |

## 9. Change control

This file follows `forward/platform-drift.md` §4: an engine swap, a
default move, or a new switch gets its dated note here **and** in
`03-decisions.md`. A flip performed without updating §5's measured
results is a flip nobody can audit later. The corpus has already paid
once for a migration that shipped without its documentation
(`drafts/u-docs-truth-sweep-spec.md` §3.1 counts the cost: 42 sites
swept, 12 measured false); this file exists so the flips do not repeat
it.

**2026-08-25 (U-cleanup-B, `03-decisions.md` `S-49`):** the `cli`
invocation backend is retired — `CliBackend`, `invocation/cli.py`, the
argv builders, the settings writers and the `SessionSpec` cli closures
are deleted from the package; `KNOWN_BACKENDS == ("sdk",)`. This is an
engine-removal, not a default move — there was no "other" default left
to move to. Sections §1, §2, §4 (former §§4.1–4.3), §5.6, §6, and §7
traps 1/3/4/5/6 are updated in this same commit to describe the
one-backend world; §5.1–§5.5, §5.7, and §7 traps 2/7 are unchanged
because their subject (per-surface burn-in gates, the systemd-env fact,
the miner catch-up watchdog) never depended on a second transport
existing.

**2026-08-27 (U-engine Phase 2, `03-decisions.md` `S-50` / `14-forward-
work-map.md` `FW-118`–`FW-121`):** a new switch — `self-learn serve`,
a long-lived host process that schedules the nightly mine and its
worker follow-on in place of the per-verb any-command watchdog and (on
hosts that adopt it) `self-learn-miner.timer`. §5.8, §6.1, and §10 are
added in this same commit; §5.2's watchdog description and §3 of
`12-transcript-miner.md` describe the two supported topologies (`serve`-
scheduled and timer-scheduled) rather than picking one, since adopting
`serve` is a per-host deployment choice, not a code default.

**2026-09-13 (steward and overseer build, `03-decisions.md` `S-29` as
amended / `S-65` / `S-66`):** two new invocation surfaces — `steward` and
`overseer` — join the four this file already documents (§1); `serve`
gains their two jobs in the same tick (§10). §1 and §10 are updated in
this same commit to describe the six-surface, four-job world.

## 10. `serve`

`self-learn serve` is a long-lived scheduler, not a new producer. It
starts the same `miner.run` / `worker.run` your terminal already calls
by hand or `self-learn-miner.timer` already calls nightly — on its own
clock, in-process, one job at a time. It never stages, commits, or
pushes on a producer's behalf (H-5 unchanged); each job it starts still
takes its own lock and commits under its own pinned subject.

*Amended 2026-09-13 (U10 + O-4, S-29/S-66 as amended):* `serve`'s tick
gains two more jobs on the same "one job at a time" rule this section
already states — a nightly steward job after the worker job, and a weekly
overseer job after the steward job. Neither is a new producer in any sense
this section doesn't already cover: each takes its own lock and commits
under its own pinned subject, same as the mine and worker jobs. Full
mechanics: `13-hosting-and-separation.md` §5.

**Starting and stopping it.** `self-learn serve` runs in the foreground
until it receives `SIGTERM`/`SIGINT`, at which point it finishes its
current tick and exits 0 — there is no separate "stop" verb. Three
supervisor shapes are supported:

- **systemd (Linux, the primary shape):** `systemd/self-learn-host.service`
  (`Type=simple`, `Restart=on-failure`, `RestartSec=5`,
  `ExecStart=%h/bin/self-learn serve`). `install.sh` links the unit
  file into `~/.config/systemd/user/` (or `$XDG_CONFIG_HOME/systemd/user/`
  if that variable is set — U-servehermetic, 2026-08-27, aligning
  `install.sh`'s `UNIT_DIR` with `serve.unit_dir()`'s own resolution) and
  reloads the daemon, but does
  **not** enable or start it — enabling a long-lived host process on a
  live ledger is a deployment decision the installer does not make for
  you. Enable it yourself when you're ready:
  `systemctl --user enable --now self-learn-host.service`.
- **launchd (macOS) or another init system:** no shipped unit yet —
  wrap `self-learn serve` the way you would any other long-lived
  foreground process for that supervisor (a `launchd` plist with
  `KeepAlive`, a `runit`/`s6` service directory, etc.); the process
  itself has no systemd dependency.
- **A plain terminal / `tmux`/`screen` session:** `self-learn serve`
  with no supervisor at all — fine for trying it out, not for unattended
  operation (nothing restarts it if it dies or the terminal closes).

**The human's one-time steps for the two new jobs.** After this build
lands and the working tree is the installed checkout: run `./install.sh`
(links `self-learn-overseer.service`/`.timer`; enables nothing),
`systemctl --user daemon-reload`, and
`systemctl --user restart self-learn-host.service` so the running `serve`
process picks up the two new jobs; optionally,
`systemctl --user enable --now self-learn-overseer.timer` on a timer-topology
host. Separately, after the steward's supervised maiden run: set
`overseer.enabled: true` in `config.yaml`, and decide `overseer.hook_activation`
on its own. `self-learn doctor serve` then shows the fourth job's next
scheduled time. Agents perform none of these steps.

**The heartbeat and doctor's four verdicts.** `serve` writes into its
cache directory (`XDG_CACHE_HOME`-namespaced by ledger, never the ledger
repo itself: `NOT_REPO_TRUTH` in `test_lock_invariant.py`) and nowhere
else — three files, corrected 2026-08-27 (gate r1 M-1): the heartbeat
itself (`serve.heartbeat`: tick time, pid, next scheduled job), a poke
flag (`serve.poke`, §5.3's watchdog handoff — a separate file so a
verb's write and `serve`'s own tick never race each other), and the
day's jittered mine-target (`serve.schedule`, so a restart mid-day does
not recompute a different one; with a `miner.schedule_time` later than
23:45 the jitter can pass midnight, so yesterday's target still counts today
until the mine has run). `doctor`'s `serve` row reads the
heartbeat and never calls `systemctl`; it reports one of four verdicts:

| Configured (unit linked)? | Heartbeat state | Verdict |
|---|---|---|
| No | — (no heartbeat expected) | `SKIP` |
| Yes | No heartbeat file | `FAIL` |
| Yes | Fresh (within the tick interval, or within two while the host's own process exists) | `PASS` |
| Yes | Stale (older than that) | `FAIL` |

**(AMENDED 2026-08-27, U-servehermetic):** "unit linked" is checked by
looking for `self-learn-host.service` under `serve.unit_dir()`, resolved
`SELF_LEARN_SERVE_UNIT_DIR` (explicit override) -> else
`$XDG_CONFIG_HOME/systemd/user` if `XDG_CONFIG_HOME` is set -> else the
real `~/.config/systemd/user`. The `XDG_CONFIG_HOME` leg is new: before
it existed, a test session on any host that had linked the reference
unit read that REAL unit as "configured" with no heartbeat ever written
into the (correctly hermetic) test cache — 18 tests failed the day this
host's unit was linked, none of them touching `serve` on purpose.
`install.sh` evaluates the same `XDG_CONFIG_HOME` rule in the INVOKING
shell's environment at link time, while the systemd user manager
evaluates it independently, in its own environment, whenever it later
reads the unit search path — normally identical, since both usually
inherit the same login environment, but `systemctl --user show-
environment` is what shows the manager's actual view if the two ever
diverge.

The stale-heartbeat `FAIL` is deliberately **LOUD even when `serve` is
dead** — `doctor` is reading a file `serve` last wrote while it was
alive, so a crashed or hung `serve` shows up the next time anyone runs
`doctor`, without needing `serve` itself to still be running to report
its own death.

**Do not run the timer and `serve` as rival schedulers** unless you
mean the timer as a poke. If both `self-learn-miner.timer` and
`self-learn serve` are enabled at once, `doctor` downgrades a would-be
`PASS` on the `serve` row to `WARN` (corrected 2026-08-27, gate r1
D-6: only a `PASS` downgrades — a stale or absent heartbeat with both
enabled still reports `FAIL`, exactly as it would with only `serve`
enabled; a dead `serve` is not made less dead by the timer also being
on). The `WARN` reads: a redundant-but-harmless configuration, not a
broken one — `miner.maybe_kick`'s watchdog checks `serve`'s heartbeat
LAST (corrected 2026-08-27, gate r2 B-1': the disabled/staleness/
cooldown/busy checks all run first, unchanged from before this unit —
a poke fires only where a spawn would have), and when it is fresh, that
would-be spawn turns into a poke (`serve.request_poke`) that makes
`serve` run its next job immediately on its own next tick, instead of
the verb spawning a second detached `mine` process. So a stray timer
firing next to a healthy `serve` degrades to "ran a little earlier than
`serve` would have", not a race between two real miners.

**Mining now, on request.** `self-learn mine kick` (the web UI's "Run
now" on the overnight read; 12 §8 R2) leaves `serve.mine-request` in the
same cache directory when `serve` is alive. Unlike the poke it is a
command: `serve` mines whatever the last run's age or the attempt cooldown
say, unless `miner.enabled` is off or the mine job is on hold. An idle
`serve` starts within about a second, a busy one as soon as the jobs of its
current tick are all done. One that comes to nothing is named, with the
reason, by `self-learn mine status` and on Home.

**The reduced watchdog's two legs.** Every CLI verb except `mine` and
`init` still ticks `miner.maybe_kick` on a stale ledger, but its
disposition now has exactly two shapes: **poke** `serve` when its
heartbeat is fresh (above), or **fall back to today's behavior**
(`SELF_LEARN_MINER_AUTOKICK`-gated detached spawn) when it is not — i.e.
no `serve` configured, or `serve` configured but its heartbeat is
stale or absent. The watchdog never blocks on `serve`'s liveness or
tries to start it; a dead `serve` is `doctor`'s problem to surface
loudly, not a verb's problem to route around silently.

## 11. Host modes

*(Added by `U-hostmode`, Phase 1. See `03-decisions.md` `S-51` and
`13-hosting-and-separation.md` §4 item 5 for the full decision text and
mechanism; this section is the operator-facing summary.)*

**What `--mode plain` does and does not do.** A registered host's mode
is chosen at `self-learn host add --mode git|plain <path>` and changed
afterwards only by a person's `self-learn host set-mode` (see "How to change
a host's mode" below), never by a second `host add`. A
**`plain`** host gets NO commit, NO push, and NO off-machine backup of
its own file, ever, from self-learn — every write lands on disk
uncommitted, and publishing it (or not) is entirely the operator's own
call. It still gets everything else: the managed section compiles and
writes exactly like a `git` host, `--selftest` and `recompile` both work
identically on it (see below), and the compile record still protects it
against a silent regeneration over a hand edit. A **`git`** host (the
default, and every host registered before this unit) is unchanged:
self-learn commits and pushes canon there exactly as it always has.

`host add --mode plain` prints the consent line naming what plain mode
does NOT do, at registration time — read it once; it does not repeat on
every route.

**How to change a host's mode.** `host add` never changes a mode. Run
`self-learn host set-mode <path> git|plain` (add `--skills-root` or
`--project` for a path registered both ways) in your own terminal: one ledger
commit, the records and compile records untouched, and an agent's shell is
refused (S-103; 13 §4 item 5). Before that command existed the only
route was `self-learn host remove <path>` then `self-learn host add --mode
<new-mode> <path>`, which still works.

**The `.self-learn-host` marker.** A plain host is gated at registration
and at every route by a `.self-learn-host` marker file the registering
verb writes at the host's root — the structural analogue of `.git` for a
host that has none. `host remove` leaves this marker in place (removing
it would silently invalidate a re-add): the bucket and its records are
untouched by `host remove`, only the compile gate closes.

**`recompile --adopt`, and when to reach for it.** When the compile
record's region verdict for a target reads `edited` (a hand edit inside
the managed markers, on either mode) the next route or recompile against
that target REFUSES, naming this repair: `self-learn recompile --adopt
<target>` re-records the on-disk region as authoritative — it changes no
bytes on disk, only the ledger's own record of what is "clean" going
forward. There is no `--force` anywhere in this path, by design:
adopting is the one human decision the refusal names, never a way to
skip it. A reference shelf is adopted by its path (`recompile --adopt
<shelf>`, or `<shelf>#reference`); that is also the repair a failed
shelf retirement's warning names (S-75 (2) as amended, S-77 (5)).
Adopting a region the record already accepts as it stands says so and
commits nothing. An adopt run does only that: one ledger commit per
named region, pushed as any single-commit verb's commit is (`--no-push`
skips the push), and then it stops. No other target is recompiled,
nothing is committed to or pushed in any host, and the output ends with
a line saying so. Run a plain `self-learn recompile` afterwards (or
re-run the route the refusal stopped) for the rest; a shelf adopted
without a live lesson's entry gets that entry back on that run (S-83).

`unknown provenance` (a plain host's target already carries content with
no compile record yet) is now split in two, not a blanket refusal: when
the on-disk region is byte-for-byte what self-learn's own compiler would
currently render for that target — the ordinary shape of every host
routed to before this unit's compile records existed — the route or
recompile **adopts it automatically**: one notice line to stderr naming
the target, the record entry gets written by that same call, and the
write proceeds with no operator action at all. Only when the bytes
genuinely diverge (real foreign content, not merely a missing receipt)
does it still refuse and name `recompile --adopt <target>`, exactly as
above.

**Migration note, first contact after this unit lands.** Every host
routed to before compile records existed has `unknown provenance` on its
FIRST post-upgrade route or recompile — there is no separate migration
step to run. If the on-disk content is still exactly what self-learn
last compiled (the normal case), that first call self-heals silently
(the one stderr notice line above) and every later call against that
target reads `clean`. Only a host whose managed section was hand-edited
sometime between then and now needs the human `recompile --adopt` — the
refusal message names it, so there is nothing to pre-empt or remember.

**`--selftest` and `recompile` work identically on both modes** — this
is the first thing an operator will assume they do not, and it is worth
stating explicitly: the drift check (`(lrn-…)` entry markers vs. the
ledger's routed records) was never a git check, and `recompile`'s repair
is the same compile, byte for byte, whichever mode the target host is
in. Only the *gate* differs by mode — `git status` for a `git` host, the
compile record for a `plain` one.

**One sentence on user scope, because it is easy to conflate with a
different repo that happens to share a name:** `~/.claude/CLAUDE.md` —
the user-scope canon target — is not in any git repository and has not
been since chezmoi's retirement (measured 2026-08-27:
`git -C ~/.claude rev-parse` exits 128). The local git repo in
`~/.config` is a different thing: `~/.config` is a registered
**project** host, and its `CLAUDE.md` is project-scope canon. Both
statements are true; they are about different files.
