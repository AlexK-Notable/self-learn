# How the web UI loads its pages

This describes where every page of the web UI gets its data, what each step
costs, and what is remembered between page views. The numbers were measured on
2026-11-29 against a ledger of 512 lessons and 99 inbox items, by requesting
each page from the running service twice and reading the CPU time the service
and its child processes used. "Before" is the state at `11ffa6fd`; the changes
made since are in the last section.

## The parts

- **The window.** A browser window opened on `http://127.0.0.1:<port>/`. The
  pages are plain HTML rendered on the server. Three scripts (`static/app.js`,
  `static/inbox.js`, `static/settings.js`) and htmx handle keys, partial swaps
  and live refresh.
  Rendering in the browser takes 20 to 40 ms and was never the slow part.
- **The UI server.** One Python process (`self-learn-ui serve`, FastAPI under
  uvicorn), started by `self-learn-ui.service`. It exits after ten idle
  minutes and is started again when the window is next opened, so anything it
  remembers is lost at that point.
- **The ledger.** The lesson files and everything else under
  `$SELF_LEARN_HOME`, plus a cache directory beside it. The UI server never
  writes to the ledger itself.
- **The CLI.** The `self-learn` command. Every change the UI makes is a
  `self-learn` verb run as a child process, one at a time. Most reads were
  also child processes: `self-learn <command> --json`, with the UI parsing
  the JSON that comes back.
- **The host service.** `self-learn serve`, started by
  `self-learn-host.service` and always running: it runs the nightly jobs,
  and since 2026-11-30 it answers the UI's reads (see "The UI asks, the
  host service gathers" below).

## What a page view does

1. The window asks the UI server for a page (a full page, or with htmx one
   part of it).
2. The handler in `routes.py` or `inbox_routes.py` collects the page's data.
   There are three kinds of read:
   - **A CLI read**: start `self-learn … --json`, wait, parse the JSON
     (`ledger.py`, `_invoke_json` and `_run_cli`). Starting the process and
     importing the CLI costs about 0.2 s before any work is done.
   - **A direct file read**: the UI opens ledger files itself (a lesson's
     file, its proposal, its diff, the weekly report's text) or calls a CLI
     reader function in its own process (the conversation rows of an inbox
     item). *(Since S-209 and S-210 these are reads the host
     service answers; what is still read this way is listed under "Still
     gathered by the UI itself" below.)*
   - **A remembered read**: an earlier CLI read served again from the UI
     server's memory (see "What is remembered").
3. The handler turns the data into a view model (`models.py`, `health.py`,
   `settings_view.py`) and renders a Jinja template. This takes a few
   milliseconds.
4. Once the page is on screen it fetches the pieces that were left out so the
   page would not wait for them: the header's "Inbox (N)" link
   (`/inbox/count`), the header's line about the jobs (`/header/jobs`), and on
   some pages a slow section (`/report/body`, `/bucket/…/later`,
   `/inbox/<id>/evidence`, `/home/needs-you`).

## What each page reads

"Cold" is the first view, "again" is the same page requested straight after.
Time is until the server starts answering; CPU is what the server and its
child processes used.

| Page | Reads | Cold | Again |
|---|---|---|---|
| Inbox (`/inbox`) | `attention --json`, then `attention packet <id> --json` for the item opened first | 3.0 s, 3.0 to 4.5 s CPU | 3.0 s, 3.0 s CPU |
| Open an inbox item (`/inbox/<id>/workspace`) | `attention --json`, then `attention packet <id> --json` | 3.0 s, 3.0 s CPU | 3.0 s, 3.0 s CPU |
| An item's evidence, when the first answer came without it (`/inbox/<id>/evidence`) | both again | 3.0 s, 3.0 s CPU | 3.0 s, 3.0 s CPU |
| Inbox list refresh (`/inbox/list`) | `attention --json` | 1.5 s, 1.5 s CPU | 1.5 s, 1.5 s CPU |
| Home (`/`) | `list`, `status`, `report`, `mine status`, all at once | 4.1 s, 6.0 s CPU | 0.04 s |
| Health (`/report`, then `/report/body`) | `report`, `status`, at once | as Home | 0.03 s |
| A lesson (`/record/<id>`) | the lesson's files directly, plus `list --json` | 0.24 s | 0.23 s |
| A bucket (`/bucket/…`) | `list`, files directly; then `report` and `status` for `/later` | 0.05 s, then 0.5 s | 0.03 s, 0.17 s |
| Settings (`/settings`) | `config get --json` | 0.28 s | 0.27 s |
| Weekly report (`/overseer-report`) | the report's file directly | 0.02 s | 0.01 s |
| Header pieces (`/inbox/count`, `/header/jobs`) | `attention`; `status --fast` and `mine status` | 0 to 0.2 s | 0 s |

Two things also run without a click while a window is open:

- every 30 seconds the server runs `attention --json` to keep the inbox count
  and list current (`attention_ticker`), which was 1.5 s of CPU each time;
- when a file in the ledger changes, the server tells the window, and the
  window reloads the page it is on (the inbox refreshes its list instead).

## What is remembered

- **`report`, `status`, `list`, `mine status`** are kept in the UI server's
  memory (`readcache.py`) and shared by Home, Health and the bucket pages. A
  copy is used only while the ledger has not changed (its git HEAD and the
  server's own change counter) and for at most 30 seconds. A second request
  for a read that is already running waits for it rather than starting
  another.
- **The header's two pieces** are kept for 30 seconds the same way.
- **The next lesson in the queue** is read ahead while a lesson page is open
  (`prefetch.py`), so confirming a decision lands on a page that is ready.
- **The inbox was never remembered.** `attention --json` was run again on
  every inbox request, because its answer also depends on files outside the
  ledger's git history (which items were seen, what a running job is doing).

## Where the time went

Three causes account for nearly all of it.

1. **Opening an inbox item built the whole inbox twice.** The handler ran
   `attention --json` to find the item, then `attention packet <id> --json`
   for its detail, one after the other, and the second command builds the
   whole inbox again before picking out one item. If the detail took longer
   than 1.5 s the page was sent without it and then asked for it again, which
   ran both commands a third and fourth time.
2. **Building the inbox parsed about 300 lesson files to show their first
   line.** The nightly run summaries name lessons, and for each name the
   inbox looked the lesson up by searching every bucket folder (489 lookups,
   about 77,000 file checks), then parsed its whole YAML header with a
   pure-Python parser (about 2 ms a file) although it only needed the text
   under one heading. That was 1.3 s of the 1.5 s.
3. **Each CLI process starts from nothing.** A parsed lesson is remembered
   only inside the process that parsed it, so every `--json` read pays for
   the same parsing again. `report` parses all 512 lessons and re-reads the
   host list 156 times and the settings file 158 times; it takes about 4 s.
   `status` takes about 1.7 s for the same reason.

Not causes: the browser, the templates, git, and `uv`.

## Changes

The entries below are added as the optimisation work lands; each gives the
measured result.

### 2026-11-29: the inbox

Measured on a test server from the branch, against a copy of the same ledger.

| Request | Before | After |
|---|---|---|
| Open an inbox item (`/inbox/<id>/workspace`) | 3.0 s, 3.0 s CPU | 0.35 to 0.46 s, same CPU |
| The inbox page with an item open (`/inbox/<id>`) | 3.0 s | 0.44 s |
| Inbox list refresh, and the 30-second check | 1.5 s | 0.07 s |
| `self-learn attention --json` as a command | 1.53 s | 0.35 s |
| `self-learn attention packet <id> --json` as a command | 1.53 s | 0.35 s |

What changed:

- **The inbox lists the lesson files once per read** and reads only the body
  of each lesson it names, once (`attention._lesson_paths`,
  `records.body_text`). The inbox's content is the same. Two differences:
  the run summaries now finish inside their time budget, so their items are
  no longer marked as coming from a slow source; and a damaged lesson file
  named by a run summary no longer makes the whole inbox read as broken.
- **`config.yaml` and `hosts.yaml` are parsed once per distinct text per
  process** (`primitives.yamlio.load_text`). The file is still read every
  time, so an edit is seen at once.
- **The UI server reads the inbox's list itself** (`ledger.attention`): it
  calls the function `self-learn attention --json` calls, in its own
  process, instead of starting a process for it. It does so only on Linux,
  when its own environment names the same ledger and no CLI override is set;
  otherwise it starts the command as before. One consequence: the server
  runs the list reader's code as it was when the server started, like the
  rest of the server's own code, until its next start.
- **At this stage an item's detail was a separate process**
  (`attention packet <id> --json`, stopped after 15 s). Its evidence can
  sweep every transcript on the machine; in the server that work could not
  be stopped, would compete with every other page for the interpreter, and
  would keep whole transcripts in memory for as long as a window stays open.

### 2026-11-30: Home and Health

Measured with the commands the two pages run, against the same ledger.

| Read | Before | After |
|---|---|---|
| `report --json` (Home, Health, a bucket's later section) | 3.7 s | 1.0 s |
| `status --json` (the same pages) | 1.9 s | 0.6 s |
| Home or Health, first view or after a change to the ledger | 4.1 s, 6 s CPU | about 1.1 s, 1.7 s CPU (the two reads run at once) |

What changed:

- **A plugin's folder is looked up once per read.** `report` works out, for
  every lesson placed in a skill, whether Claude Code would load that skill.
  That asked where each enabled plugin lives, and every answer read and
  parsed the plugin catalogue's file again: 3,784 reads for 86 lessons,
  1.4 s. One read now answers each plugin once
  (`reachability.Instrument.plugin_roots`).
- **A lesson's header is parsed once, not once per process.** Every command
  that walks the ledger parsed every lesson's YAML header, about 2 ms each
  and 1.2 s in all, in every process. `record_cache` keeps a plain,
  read-only copy of each header in one file under the cache folder
  (`self-learn/records/`), keyed on the lesson file's exact text. The
  lesson file is still read every time, so an edit is always seen. Anything
  that changes a lesson, checks it or writes it back parses its text in
  full first, exactly as before. A copy is kept only for a header that is
  written out byte for byte the same from the copy as from the full parse,
  so a value read from a copy and written back is written the same; a
  lesson with hand-made styling (a comment, an unusual quoting, a `|`
  block: 9 of 524 here) is parsed in full every time. The setting
  `records.disk_cache` turns it off, in running processes too. This speeds
  up every command that reads lessons, not only the pages. The copies
  belong to one version of the code: the first command to read the lessons
  after any change to self-learn's own source parses them all again and is
  slower than before for that one read (`status --json` 2.9 s against
  2.1 s).

### 2026-11-30: a page view no longer writes to the ledger

`report --json` filed waiting usage events (telemetry) into the ledger
before counting them: a commit and a push, about 2 s more whenever events
waited, which is most of the time while sessions are running. The commit
also changed the ledger, so every open page threw away what it had read
and read it again.

- **The pages read `report --json --no-flush`**, which counts what is
  already filed and writes nothing (`ledger.report`).
- **Home and Health say how current the counts are**: "12 recent usage
  events are being counted now; the counts here were last brought up to
  date 14 minutes ago", or "All usage so far is counted"
  (`partials/usage_as_of.html`, from the report's `telemetry_filing`).
- *(Replaced the same day: see "the UI asks, the host service gathers"
  below. The host service files now, and the UI starts nothing.)*
  **The server files what waits after the page has been sent**
  (`routes._file_usage_if_due`, `ledger.file_usage`): when a page that
  shows the counts finds events waiting, it starts one
  `self-learn telemetry flush` in a process of its own, at most once every
  ten minutes and never two at once. It does not go through the runner
  that runs a person's decisions: that would make a decision wait while
  the flush pushes, and would tell every open page to reload when it
  finished. Nothing reloads; the flush changes the ledger, so the next
  view of Home or Health reads the report again and counts the events.
- **One visible difference on Health**: the "All counters" fold lists the
  report as the page read it, so it shows the flush as `not-attempted`
  and the reference-read counts as a lower bound, where
  `self-learn report --json` typed in a terminal files first and shows
  `ok`.

### 2026-11-30: the UI asks, the host service gathers

The rule, in the user's words: "web ui is web ui. it handles displaying
and parsing data, not gathering it." Two earlier changes had crossed it:
the UI server had been calling the inbox's reader inside its own process,
and was about to do the same for the lesson list. Both were ways around
the 0.2 s a new `self-learn` process needs before it does any work.

- **The host service answers reads** (`self_learn.reads`, 02 §3a.10b). It
  listens on a socket only this user can open, in the ledger's cache
  folder. A request names a read; the answer is the value the command
  would print as JSON, made by the same function. It offers the inbox's
  list and the lesson list so far.
- **The UI asks it** (`ledger._ask_host`) and holds no reader of its own.
  The in-process inbox read is gone.
- **When nobody answers, the UI starts the command**, as it always did:
  the service is stopped, is restarting itself after new code landed, or
  has `serve.reads` off. Pages are slower then, never broken.
- **At this stage an inbox item's detail still used the command**
  (`attention packet <id> --json`), for the reasons given above.
  *(Since S-210 the service builds ledger-only packets, and since
  S-211 it also builds small transcript-quoting packets:
  see below.)*

Measured against the live ledger with a listener started by hand:

| Read | As a command | Asked of the listener |
|---|---|---|
| The lesson list (`list --json --include-deferred`) | 0.24 s | 0.02 s |
| The inbox's list (`attention --json`) | 0.35 s | 0.08 s |

**Home, Health, the header and Settings are asked for too.** `status`,
`status --fast`, `report`, `mine status` and `config get` are reads the
service answers. Filing waiting usage events moved with `report`: the
service starts the `telemetry flush` when it answers a report read and
events wait, at most once every ten minutes; the UI starts none, and its
usage line reads "12 recent usage events are not counted yet; the counts
here were last brought up to date 14 minutes ago". Settings shows the
settings as the service sees them.

**A lesson's page is asked for too** *(S-209)*. The UI no
longer opens a lesson, its proposal, its diff or its bucket's merge
clusters, and no longer lists the bucket folders itself. The service
answers five more reads (`locate`, `record`, `lessons`, `buckets`,
`bucket`; 02 §3a.10b), and when it gives no answer the UI starts
`self-learn read <name> --args <json>`, which prints the same answer.

- **The lesson page makes one read**, `record`: the lesson, its proposal
  parts, its bucket's place, the queue rows the page used to get from
  `list --json`, and the next lesson to get ready, picked by the service
  (it places same-named rows in queue order and stops at the first that
  lives in this bucket). Before, it was one `list` command and six file
  reads.
- **The bucket page makes one read**, `bucket` with its queue: the
  bucket, its merge clusters, the lesson rows with its name, which of
  them live in this bucket, and each one's proposal. Its slow section
  adds one more `bucket` read (no clusters) for the "Routed here" lessons.
- **Home's suggestions and Health's deferred titles** are one `lessons`
  read each, for all the lessons they show.
- **An action reads the lesson once before its verb, where it needs to,
  and once after.** Approving (`route`) reads the lesson's proposal
  before (for the contradicts offer); every confirm reads once after, for
  where the lesson is now, the next lesson in its bucket, and its scope
  and rules topic. The `async` handlers make these reads on a worker
  thread, so the server keeps answering other pages meanwhile.
- **A read that could not be made is never "not there".** The reads
  raise instead of answering "no such lesson" or "no buckets": an action
  then runs nothing, keeps any pane proposal, and its bar says the
  ledger could not be read and nothing was done; a page says the same
  (503) instead of "not found" or "nothing is waiting". After a verb has
  run, a failed read, or a lesson list the service could not read, only
  drops the next-lesson link: the redirect goes to the lesson itself,
  never to "bucket clear".
- **With no service running** (always on Windows, where the UI does not
  ask it) each read is one `self-learn` process, about 0.2 s. Processes
  per action, against `fc360f0e` (before S-209):

  | Action | Now | Before |
  |---|---|---|
  | Lesson page | 1 (+1 for the next lesson, after the page is sent; +1 when an Iterate conversation is kept for it) | 1 (+1) |
  | Bucket page | 1 | 1 |
  | Bucket page's slow section | report and status at once, then 1 | report and status at once |
  | Approve (`route`) | 2 + the verb | 1 + the verb |
  | Reject, defer, retire, and the other confirms | 1 + the verb | 1 + the verb |
  | A confirm that collapses a cluster, or a bulk retire | 1 more (the check on a waiting pane proposal) | 0 more |
  | A confirm whose verb failed | 1 (2 for `route`) | 0 |
  | Disarm, change destination, arm | 1 each | 0 |
  | Commit-drift: arm / cancel / confirm | 2 (the dry-run, then 1) / 1 / 2 + the commit and the approval | 1 / 0 / 1 + the commit and the approval |
  | Host add: arm / cancel / confirm | 1 / 1 / 1 + the verb | 0 / 0 / 0 + the verb |
  | Pane proposal: arm / confirm | 1 / 2 + the verb | 0 / 1 + the verb |
  | Pane proposal: cancel / dismiss | 0 / 1 on a lesson page, 0 on a bucket page (1 for a cancel that comes too late) | 0 / 0 |
  | Home with suggestions; Health with deferred lessons | 1 more each | 0 |
  | Iterate start; resume; the pane's propose tool | 1; 2; 1 | 0 |

  Arguments longer than 8,000 characters (a long list of lesson ids) go to
  the command on its standard input (`--args -`), since Windows caps a
  command line at 32,767 characters.

**An inbox item's page is asked for too** *(S-210)*. The UI
no longer reads an item's conversation, works out how a reply would be
recorded, looks up an answered ask or the item that took one over, or
opens the weekly report, the autosync-pause sentinel or the service's
heartbeat. The service answers four more reads (`inbox-item`, `packet`,
`weekly-report`, `host-state`; 02 §3a.10b).

- **An action on an item is one read before its verb and one after**,
  `inbox-item`, asking only for the parts it needs: the list, the
  conversation, the packet, the answered ask, how a reply would be
  recorded, the weekly report. When one read asks for the list and the
  packet, both come from one reading of the inbox. After a verb, the same
  read's list is what the `attention` envelope to the other tabs is made
  from, so the inbox is not gathered again for it.
- **An item's page is the item's read and the packet's, side by side.**
  The packet is a read of its own (`packet`), started beside the item's,
  so the page keeps its old promise: it is drawn within 1.5 s of the
  item's read, and when the packet is late the page says "Evidence:
  assembling…" and fetches it afterwards. A packet the service builds is
  held to that budget like one the command builds (review fold: a slow
  ledger-only packet, a hand-edited case's git history or a nightly
  review with many cases, could otherwise hold the page). A packet whose
  ask timed out shows in the packet's own error block, never as a page
  that could not be read.
- **Small transcript quotes come from the host.** Two of its four read
  turns can build packets. One at a time may quote a transcript. A second
  quoting packet waits within its context deadline, then returns `busy` if
  the turn is still occupied. The UI can then start the command.
  The host checks each opened transcript and counts
  every candidate copy it reads against 144 MiB. The sender sweep
  enumerates the stores on each build and reuses current per-file
  results. Reads of changed or uncached files and their referenced briefs
  share 32 reads and 384 MiB. The Hermes DB plus WAL limit is 8 MiB.
  The service refuses a change it observes in the opened descriptor before
  and after a transcript parse, a brief fingerprint, or the database and WAL
  stamps before and after a query. An eligible brief or existing database
  that cannot be read on a miss also goes to the command. A warm label can
  differ from a fresh read during file rewrites or a database lock. These
  context labels are display evidence from live stores. Mining uses full mode.
  The packet's 1.5 s context deadline also applies between reads.
  On a limit, an external transcript link, a special file, or a named
  `look_at` path, the service sends `command-only`. The UI starts
  `attention packet <id> --json` with a 15 s timeout so it can stop the
  process and reclaim its memory. Each bounded build releases its own
  transcript copies when it finishes. The final active packet also clears
  any whole transcripts that full readers left in their shared cache.
- **The late evidence fragment shares the page's packet.** For the same
  ledger and item it joins the build already running. Up to 16 completed
  results remain available for five seconds. A change in ledger HEAD or
  the UI's refresh generation makes the next request start fresh. The UI
  serialises those state samples while packet builds run outside the lock.
- Packet reads make no ledger write and take no commit lock. The sweep
  in the service reads its saved index. On listener startup a missing or
  incompatible header starts a separate `self-learn provenance warm --json`
  process. Either packet read can also start it after a sender scan budget
  refusal. The page gets its usual command fallback while the child fills
  the index for later reads. The listener starts one rebuild at a time,
  at most once per ten minutes, and logs a failed attempt once. The child
  gets 180 s. When the listener closes, it gives the child 5 s to finish,
  then stops its group and waits for its supervising thread. A stale service leaves this work to the restarted listener.
  Turning off `serve.reads` or `provenance.disk_cache` disables automatic
  rebuilding. The packet command and nightly jobs also write the index.
  Inbox collection can update
  `<cache>/attention/registrations.json`. Reading a Hermes WAL database can
  create or update SQLite's WAL and shared-memory files beside it.
  Transcript roots come from the process override
  (`SELF_LEARN_OVERRIDE_REFS_TRANSCRIPT_ROOTS`), then the served ledger's
  `refs.transcript_roots`, then `SELF_LEARN_TRANSCRIPT_ROOTS`, then
  `~/.claude/projects` and `~/.claude/archive/sessions`. Each process
  uses its own home and working directory to interpret paths.
- **A read that could not be made is said.** The item's place says it
  could not be read, with a link to try again (503), never "this item is
  no longer open"; an action whose read failed puts a bar in the answer
  bar's place saying nothing was done, and runs nothing; after a verb has
  run, a failed read leaves the receipt as the verb gave it, the page
  says where the item stands now was not read, and none of the item's old
  controls is drawn again (one more click on an ask would record a second
  answer; an undo's own redo stays). Home says "Whether
  background syncing is running could not be read just now" when the
  host-state read fails; the weekly report page answers 503.
- **Every read runs on a worker thread**, never on the server's event
  loop.
- **With no service running**, processes per inbox action, against
  `c079205f` (before S-210). A page asks for its packet independently.
  Arming an action can ask for the packet's question or sudo steps.
  A compound read after a verb can ask for a packet and return a command
  handoff. Each of those routes can start the packet command.

  | Action | Now | Before |
  |---|---|---|
  | Open an item (`/inbox/<id>`, `/inbox/<id>/workspace`) | 2 (the item, the packet) | 2 |
  | The inbox page with the first item open (`/inbox`) | 3 (the list, the item, the packet) | 2 |
  | An item's late evidence (`/inbox/<id>/evidence`) | 1 item read with a shared packet, otherwise 2 | 2 |
  | The conversation, refreshed (`/inbox/<id>/conversation`) | 1 | 1 |
  | Answer, confirmed | 2 + the verb | 3 + the verb |
  | Answer that arms first (approve, register) | 1 (+1 for the packet's question or sudo steps, asked of the service first) | 1 (+1, always the command) |
  | Answer on a question that has moved on | 1 more | 0 more |
  | Answer whose verb failed | 2 + the verb | 2 + the verb |
  | Change the answer (`/inbox/<id>/change`) | 1 (+1 when it moved on) | 1 |
  | Undo or redo, confirmed | 2 + the verb (+1 packet) | 4 + the verb |
  | Stop it, confirmed | 2 + the verb | 3 + the verb |
  | How a reply would be recorded (each check as the box changes) | 1 | 0 |
  | Weekly report page | 1 | 0 |
  | Check the login | 2 + the check (the list, once now where it was read twice, and host-state) | 2 + the check |
  | Home | 1 more (host-state), remembered like `status` | 0 |

  The ones that went up are what the UI used to work out in its own
  process (the `/inbox` page's third is the item's conversation, which
  the UI read itself); with the service running each is one question on
  its socket.
  Not measured against the real ledger for this change (a builder may not
  run `self-learn` against it); the counts above are from the code and
  the tests (`test_inbox_host_reads.py` counts reads per action).

**Remembered between views of an unchanged page** *(S-210)*.
These reads are now kept by the same rule as `report` and `status` (the
ledger's git HEAD and the server's change counter unchanged, and at most
30 seconds): the bucket page's `bucket` read with its queue, its slow
section's `bucket` read with the "Routed here" lessons, Home's suggestions
and Health's deferred lessons' words (`lessons`), Home's `host-state`, and
the weekly report page. Not kept: a lesson page's `record` read (its
surface fill reads the host's files, outside the ledger), the settings
(the service's environment) and anything of the inbox (which items were
seen, what a job or a terminal is doing). A read that could not be made
is never kept, and neither is an answer that carries a failure inside
it: a bucket page whose lesson list could not be read, or a weekly report
whose file could not be read (a report that is not there, "no weekly
report has been written yet" or "no such report", is an answer and is
kept).

**Still gathered by the UI itself, and to move the same way:**

1. A nightly review's "Why?" (`/inbox/case/<id>`) reads the case file in
   the UI's process (`cases.show`).
2. The weekly report page's run facts beside the report
   (`report_view.build`: `weekly_facts.run_facts` and
   `question_states`) read the run's record and the questions' state in
   the UI's process.
3. `ledger.read_registry` reads the card-sections table shipped with the
   CLI package (not the ledger; left as it is).
4. `ledger.watch_ledger` and `watch_paths` watch the ledger folder for
   changes. For the service to tell the UI instead, it would need a
   second kind of socket message that stays open (a stream of "the
   ledger changed" events, sent from the service's own watcher or after
   each job's commit), and the UI would subscribe to it, falling back to
   its own watcher when nobody answers, as reads fall back to commands.
   The service has no watcher of its own today, so it would see only its
   own commits, not a person's edit or another machine's push.

### Still slow, in order of what it costs

1. **Home and Health, first view or after any change to the ledger: about
   1.1 s.** Of `report --json`'s 1.0 s, 0.17 s is start-up, about 0.5 s is
   working out how much the always-loaded files cost
   (`report.context_budget`), and the rest is reading the lesson files.
2. **Transcript evidence depends on the copies and cache state.** On one
   live item a fresh service reader with a valid 39,758,757-byte saved index
   built the packet in 0.708 s. Ten consecutive warm builds took
   0.526–0.571 s (median 0.548 s). Five reused every sender file and five
   reparsed one file of 7.88–7.90 million bytes. All ten answered in process.
   These direct build times exclude HTTP and socket transport. A cold sender
   scan that exceeds the service budget goes to the command.
3. **Every CLI read still pays 0.17 s to start** when no host service is
   running (or on Windows), most of it importing the whole CLI for one
   command. A lesson page (0.24 s) and Settings (0.28 s) are almost
   entirely this when falling back to commands.
4. **Opening an item can collect the inbox twice.** The page asks for
   item data and evidence independently so it can render while the
   packet is still running. The late fragment shares that packet.

### UI overhaul page reads

The host and the fallback command share nine additional v1 reads. Lessons uses
`library` for the directory and a page of records. Decisions uses `decisions`,
`nightly-run` and `case-reason`. Weekly reports use `weekly-archive`,
the detailed `weekly-report` option and `summary-state`. Health uses
`health-detail` and `nightly-week`. Host registration uses `host-add-info`
at arm and confirm. The Python adapters live in `self_learn_ui.ledger`.

The UI now asks for `report` with `no_upkeep:true` when rendering a screen.
It falls back to `self-learn read report --args {}`. The same generic read
command handles list, status and config fallback without a miner watchdog tick.
Older service clients can
still request their original report behavior. The nightly reader pages the
manifest before packet trimming. A weekly report keeps its original text when
later question state or a summary is unavailable. The UI can reuse the packet
it already opened when requesting summary state.

The [page read contract](specs/self-learn/drafts/ui-overhaul-page-reads.md)
lists the argument names, null and failure behavior, pagination, source joins
and compatibility fields. New page reads bypass the UI cache for data that
can change between ledger commits.
