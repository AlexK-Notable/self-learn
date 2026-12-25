# Windows 11 tester checklist

One evening at a real Windows 11 desktop, in the order a session goes:
install, a first capture, guards in a real Claude Code session, the worker
against a real model, the background host across sign-out, sleep and reboot,
the web UI, opener and tray, an inbox session, and uninstall. It covers what
the automated Windows tests could not: a person looking at the screen, a
real sign-in, and a real logged-in Claude Code. What each feature does is in
[`docs/windows.md`](windows.md).

Each step says what to do, the command where there is one (PowerShell), what
you should see, and one **evidence** command whose output you can paste. No
evidence command prints lesson text, transcript content or the web UI's
token. Steps marked **[spends usage]** make real model calls on your Claude
account. Only a person runs those; an agent never does.

Write down, for each step: pass, fail (with the evidence output), or "could
not do" (with why).

## Before you start

- Use a fresh local Windows user account if you can, or a profile you can
  restore. The install writes to `%USERPROFILE%\.claude` and the user PATH.
- Have installed: 64-bit Python 3.12 or 3.13 (with none installed, run
  `uv python install 3.13` before the first `uv sync`), uv, Git for Windows
  with a name and email set (`git config --global user.name`, `user.email`;
  without them `self-learn init` stops and names the two commands, and
  self-learn never sets them for you),
  Claude Code 2.1.295 or later (`claude --version`), signed in. Windows
  Terminal helps for step 8 but is optional.
- Work in a terminal on the desktop itself, not over SSH: the installer's
  `--start` cannot confirm a host from a remote session.
- Put the checkout on a local NTFS drive, for example `C:\src\self-learn`.
  In every PowerShell window you open, set:

  ```powershell
  $CO = 'C:\src\self-learn'            # your checkout
  $CACHE = "$env:LOCALAPPDATA\self-learn\Cache"
  $SETTINGS = "$env:USERPROFILE\.claude\settings.json"
  ```

- Make a scratch project folder: `New-Item -ItemType Directory C:\sl-test`.

## 1. Install

1.1 **Dry run.** From `$CO`:

```powershell
cd $CO
uv sync --locked --project plugins\self-learn\cli --extra desktop
uv run --no-sync --project plugins\self-learn\cli self-learn-install --dry-run
```

Expected: a list of steps, each marked `[dry]` where it would change
something, ending `dry run: nothing was changed`.
Evidence: `Test-Path "$env:LOCALAPPDATA\self-learn\install"` prints `False`
(on a fresh account).

1.2 **Two installers at once.** Start
`uv run --no-sync --project plugins\self-learn\cli self-learn-install` in
two windows at the same moment.
Expected: one of them says `another self-learn-install is running for this
user; nothing was changed`.
Evidence: that window's `$LASTEXITCODE` is `1`.

1.3 **Install with PATH.** Save the settings file's hash first, then install:

```powershell
if (Test-Path $SETTINGS) { (Get-FileHash $SETTINGS).Hash | Set-Content "$env:TEMP\sl-settings-before.txt" }
[Environment]::GetEnvironmentVariable('Path','User') | Set-Content "$env:TEMP\sl-path-before.txt"
uv run --no-sync --project plugins\self-learn\cli self-learn-install --add-to-path
```

Expected: `done.` and exit 0. Open a **new** terminal (and set the variables
again).
Evidence: `$LASTEXITCODE` is `0`; in the new terminal,
`(Get-Command self-learn).Source` ends in
`plugins\self-learn\cli\.venv\Scripts\self-learn.exe`.

1.4 **A refusal that changes nothing.** Make `settings.json` read-only, run the
installer, then undo:

```powershell
Set-ItemProperty $SETTINGS IsReadOnly $true
$h1 = (Get-FileHash $SETTINGS).Hash
uv run --no-sync --project $CO\plugins\self-learn\cli self-learn-install
(Get-FileHash $SETTINGS).Hash -eq $h1
Set-ItemProperty $SETTINGS IsReadOnly $false
```

Expected: a refusal that prints the two hook entries to add by hand.
Evidence: the comparison prints `True`.

1.5 **Ledger and health check.**

```powershell
self-learn init
self-learn --selftest
```

Expected: no FAIL rows. A `desktop` row is PASS (not registered yet).
Evidence: `self-learn --selftest | Select-String '^(PASS|FAIL|WARN|UNMEASURED)' | ForEach-Object { ($_ -split ' ')[0] } | Group-Object | Format-Table Name,Count`

## 2. Claude Code sees self-learn

2.1 **Skill and commands.** Start `claude` in `C:\sl-test`. Type `/`.
Expected: `/self-learn:teach`, `/self-learn:review` and
`/self-learn:overseer` are listed, and asking "what skills do you have?"
names `self-learn`.
Evidence: `Get-Item $env:USERPROFILE\.claude\skills\self-learn | Select-Object LinkType, Target`
shows `Junction` and the checkout's `plugins\self-learn\skills\self-learn`.

2.2 **Session-start hook.** In that session, look at the start.
Expected: no hook error. The pending-count lines show when something is
pending, otherwise nothing; never "self-learn is not on PATH".
Evidence: `(Get-Content -Raw $SETTINGS | ConvertFrom-Json).hooks.SessionStart.hooks | Where-Object command -like '*self-learn-hook.exe' | Format-List command,args`

2.3 **Read hook never blocks a read.** Ask Claude to read
`$CO\plugins\self-learn\skills\self-learn\references\routing-doctrine.md`.
Expected: the read succeeds with no hook message.
Evidence: Claude's reply quotes the file's first heading, and the session
shows no hook error or "blocked" message for the read. (The read observer
records only reads of the reference files self-learn manages in a registered
host, on Linux too, so a read of this plugin file adds nothing under
`$CACHE`; a cache count that does not grow here is expected.)

## 3. A first capture

3.1 In a plain PowerShell window:

```powershell
$before = git -C "$env:USERPROFILE\.self-learn" rev-list --count HEAD
self-learn teach --user --fact "Windows checklist test fact." --json
```

Expected: a JSON object with an `id`, `status` `pending`, and on stderr no
error.
Evidence: `(git -C "$env:USERPROFILE\.self-learn" rev-list --count HEAD) - $before`
prints `1` or more.

**[spends usage]**: since the host is not registered yet, the kick after
`teach` starts a detached worker that analyses this fact with a real model
call, and the miner's watchdog may start a catch-up mine as well.

## 4. Guards in a real Claude Code session

A guard is a lesson that becomes a hook. These steps make a test guard that
blocks any shell command containing `sl-guard-test`.

4.1 **Allow one-step hook routes and register a skills root.** Hook scripts
are kept in a skills root (a git repository self-learn owns):

```powershell
Add-Content "$env:USERPROFILE\.self-learn\config.yaml" "one_motion_route:`n  hook: true"
git -C "$env:USERPROFILE\.self-learn" add config.yaml
git -C "$env:USERPROFILE\.self-learn" commit -m "allow one-motion hook routes for the checklist"
git init C:\sl-skills; git -C C:\sl-skills commit --allow-empty -m init
self-learn host add C:\sl-skills --skills-root
```

Evidence: `self-learn host list | Select-String sl-skills | Measure-Object | ForEach-Object Count` prints `1`.

4.2 **Route and activate the test guard.** Write the guard's input and route it:

```powershell
@'
rationale: a test guard for the Windows checklist
hook:
  tools: [Bash]
  path_regex: 'sl-guard-test'
  deny_message: "self-learn test guard: this command is blocked"
examples:
  allow:
    - {tool_name: Bash, tool_input: {command: "echo hello"}}
    - {tool_name: Bash, tool_input: {command: "git status"}}
  deny:
    - {tool_name: Bash, tool_input: {command: "echo sl-guard-test"}}
    - {tool_name: Bash, tool_input: {command: "ls sl-guard-test"}}
'@ | Set-Content -Encoding utf8 C:\sl-test\guard.yaml
self-learn teach --user --trigger "About to run a command containing sl-guard-test" --instruction "Do not run it; this is a test guard." --route --dest hook --hook-input C:\sl-test\guard.yaml --json
self-learn hook activate <id from the line above>
```

Expected: the route and the activation succeed.
Evidence: `(Get-Content -Raw $SETTINGS | ConvertFrom-Json).hooks.PreToolUse | Where-Object { $_.hooks.command -like '*self-learn-hook.exe' } | Format-List matcher, @{n='args';e={$_.hooks.args -join ' '}}, @{n='onFailure';e={$_.hooks.onFailure}}`
shows matcher `Bash|PowerShell`, args starting `evaluate --rule`, and
`onFailure` `block`.

4.3 **Blocked through the Bash tool.** In a **new** Claude Code session in
`C:\sl-test`, ask Claude to run, with its Bash tool,
`echo sl-guard-test > bash-guard.txt`.
Expected: the call is blocked with "self-learn test guard: this command is
blocked".
Evidence: `Test-Path C:\sl-test\bash-guard.txt` prints `False`.

4.4 **Blocked through the PowerShell tool.** In the same session, ask Claude
to run, with its PowerShell tool,
`Set-Content C:\sl-test\ps-guard.txt sl-guard-test`.
Expected: blocked with the same message.
Evidence: `Test-Path C:\sl-test\ps-guard.txt` prints `False`.

4.5 **A command it does not match goes through.** Ask Claude to run
`echo hello > ok.txt`.
Expected: the file is written.
Evidence: `Test-Path C:\sl-test\ok.txt` prints `True`.

4.6 **A guard that cannot start still blocks.** Copy `settings.json` aside,
edit the guard entry's `command` to `C:\missing\self-learn-hook.exe`, start a
new session and repeat 4.3. Put the copy back afterwards.
Expected: blocked (Claude Code's `onFailure: "block"`).
Evidence: `Test-Path C:\sl-test\bash-guard.txt` prints `False`.

4.7 **Does activation need a session restart?** Deactivate the guard
(`self-learn hook deactivate <id>`), start a session, activate it again while
that session is open, then repeat 4.3 in the same session.
Expected: record whether it blocks without a restart (unknown today).
Evidence: `Test-Path C:\sl-test\bash-guard.txt`.

4.8 **Deactivate.** `self-learn hook deactivate <id>`, new session, repeat 4.3.
Expected: the file is written.
Evidence: step 4.2's evidence command prints nothing.

4.9 **The doctor's view.** `self-learn doctor`.
Expected: the hooks row passes and lists no Bash-only guard.
Evidence: `self-learn doctor | Select-String 'hooks' | ForEach-Object { ($_ -split ' — ')[0] }`

## 5. The worker and a real model

5.1 **The acceptance script's plan (no usage).** From `$CO`:

```powershell
uv run --no-sync --project plugins\self-learn\cli python plugins\self-learn\cli\scripts\liveness-acceptance-windows --dry-run
```

Expected: the plan, `DRY RUN — nothing has run, nothing was created.`, a
scratch path under `%TEMP%`, and the `claude.exe` it would use, with the rule
"installed (PATH)" or "installed (…\.local\bin\claude.exe)".
Evidence: the line naming the `claude.exe`.

5.2 **The real run. [spends usage: about 4 to 17 model calls]**

```powershell
uv run --no-sync --project plugins\self-learn\cli python plugins\self-learn\cli\scripts\liveness-acceptance-windows --i-understand-this-calls-the-real-model --keep
```

It works only in a scratch ledger it creates, never your own. Expected:
step 1 PASS or SKIPPED, steps 2 to 4 PASS, step 5 PASS with "children still
running: none", and a final line `PASS=… FAIL=0`.
Evidence: paste only the `STEP` and `PASS=` summary lines.

5.3 **No leftover Claude Code after Ctrl+C or a closed window.
[spends usage]** Open Task Manager. Run
`self-learn teach --user --fact "Ctrl+C test fact."`, then
`self-learn worker run`, and press Ctrl+C while it works. Repeat, closing
the console window with its X instead.
Expected: about 5 s later no `claude.exe` started by it remains.
Evidence: `(Get-Process claude -ErrorAction SilentlyContinue | Measure-Object).Count`
is the same as before the run.

5.4 **Which Claude Code, and can detached work leave its job?** Run
`self-learn doctor invocation` once in a plain PowerShell window and once
from inside a Claude Code session (ask Claude to run it).
Expected: the sdk row names your `claude.exe` and its version; note the
`jobs` row in both places.
Evidence: `self-learn doctor invocation | Select-String ' sdk | jobs '`
(paste both `jobs` lines).

5.5 **Transcript folders and mining. [spends usage]** List the names only:
`Get-ChildItem $env:USERPROFILE\.claude\projects -Name`. Then run
`self-learn mine run`, have a short Claude Code session, and run
`self-learn mine run` again.
Expected: the second run's outcome is not `initialized`.
Evidence: `self-learn mine status` (it shows outcomes and counts), and one
folder name for a test project.

## 6. The background host

6.1 **Before registering.** `self-learn doctor`.
Expected: `SKIP serve — no host task is registered for this ledger on this
machine`.
Evidence: `self-learn doctor | Select-String ' serve '`

6.2 **Register and start.**

```powershell
uv run --no-sync --project $CO\plugins\self-learn\cli self-learn-install --register-host --start
```

Expected: `done.`; Task Scheduler → Task Scheduler Library → `self-learn`
holds `host-<hex>`, running.
Evidence: `Get-ScheduledTask -TaskPath '\self-learn\' | Format-Table TaskName,State`

6.3 **Running with no window.** Expected: no console window appeared; the
doctor's serve row reads PASS with a fresh heartbeat.
Evidence: `self-learn doctor | Select-String ' serve '` and
`(Get-Date) - (Get-Item "$CACHE\home-*\serve.heartbeat").LastWriteTime`
(under about a minute).

6.4 **A stopped task is reported.** In Task Scheduler, End the host task,
then run the doctor.
Expected: for up to a minute the row still reads PASS (the last heartbeat
is fresh); after that, FAIL "heartbeat is stale" naming the host task as
stopped with its last result. Start the task again afterwards (Task
Scheduler → Run).
Evidence: `self-learn doctor | Select-String ' serve '`

6.5 **A crash is relaunched.** In Task Manager, end the host's `python.exe`
(the child under `self-learn-supervise`, not the launcher).
Expected: a new host about 5 s later.
Evidence: `Select-String -Path "$CACHE\home-*\supervisor\*.log" -Pattern 'exit' | Select-Object -Last 3 | ForEach-Object Line`

6.6 **Stop and restart by command.**

```powershell
self-learn serve --stop
self-learn serve --restart --stop
```

Expected: the first stops the host between jobs (last result 0). The second
prints `--restart and --stop cannot be used together` and changes nothing.
Start the task again, then run `self-learn serve --restart`: one new host,
and the launcher log says "asked to be restarted; relaunching now".
Evidence: `Get-ScheduledTask -TaskPath '\self-learn\' | Get-ScheduledTaskInfo | Format-Table TaskName,LastTaskResult`
and `Select-String -Path "$CACHE\home-*\supervisor\*.log" -Pattern 'relaunching' | Measure-Object | ForEach-Object Count`

6.7 **Restart on new code.** While the host is idle, `git pull` a change that
touches only `.py` files (or edit a comment in one and save).
Expected: within about two minutes the log says "the self-learn code
changed ... restarting the host process between jobs", then one new host.
Evidence: `Select-String -Path "$CACHE\home-*\supervisor\*.log" -Pattern 'code changed' | Measure-Object | ForEach-Object Count`

6.8 **`uv sync` while programs are open.** After a pull that changes
`plugins\self-learn\cli\uv.lock` or `pyproject.toml`, run
`uv sync --locked --project plugins\self-learn\cli --extra desktop` while a
Claude Code session with the hooks is open and the host runs.
Expected: record whether it fails with "Access is denied" or "being used by
another process" on a `Scripts\*.exe`. If the host tried to sync itself, it
stays up on its old code and its log names the likely cause.
Evidence: the last line of the `uv sync` output.

6.9 **A kick from inside a Claude Code session.** Ask Claude to run
`self-learn teach --user --fact "kick test fact."`, then close the session.
**[spends usage]**
Expected: the worker it started keeps running and finishes; with the host
running, no `mine run --trigger kick` process appears.
Evidence: `Get-Content "$CACHE\home-*\worker.window"` (a process number) and
`Get-CimInstance Win32_Process | Where-Object CommandLine -like '*--trigger kick*' | Measure-Object | ForEach-Object Count`

6.10 **Sign out and back in.**
Expected: one host starts at logon, with no console window, and no
leftover from the old session.
Evidence: `(Get-CimInstance Win32_Process | Where-Object CommandLine -like '*self-learn*serve*').Count`
and step 6.3's heartbeat age.

6.11 **Sleep ten minutes, then wake.**
Expected: within a minute the heartbeat is fresh again, there is still one
host, and a mine that was due while asleep runs once.
Evidence: step 6.3's heartbeat age and step 6.10's count.

6.12 **Reboot.**
Expected: the same as 6.10, and no `restarting` record left interrupted.
Evidence: `Select-String -Path "$CACHE\home-*\serve.journal.jsonl" -Pattern 'interrupted' | Measure-Object | ForEach-Object Count`
prints `0`.

## 7. The web UI, the opener and the tray

7.1 **Register the desktop tasks.**

```powershell
uv run --no-sync --project $CO\plugins\self-learn\cli self-learn-install --register-desktop --start
```

Expected: the `self-learn` folder in Task Scheduler holds `host-<hex>`,
`ui-<hex>` and `tray-<hex>` with the same hex. The UI task's Triggers tab is
empty; the host's and the tray's say "At log on".
Evidence: `Get-ScheduledTask -TaskPath '\self-learn\' | Format-Table TaskName,State,@{n='Triggers';e={$_.Triggers.Count}}`

7.2 **The tray icon.** Expected: the icon appears in the notification area
(or the `^` overflow), with no console window flashing, now or at each
2-minute poll or menu action.
Evidence: `self-learn doctor | Select-String ' ui '` reads PASS, the tray task
running; `self-learn --selftest | Select-String ' desktop '` reads PASS.

7.3 **The menu.** Right-click.
Expected: the state line, then "Open the inbox" (bold), "Open self-learn",
"Check now", "Mark everything decided as seen", "Restart the web UI",
"Restart the background service", "Force restart now" (only while a
restart waits) and "Quit". There is no middle-click action.
Evidence: a screenshot of the menu.

7.4 **Open on demand.** Left-click the icon.
Expected: within a few seconds the inbox opens in an Edge or Chrome app
window (no address bar, no tabs), with no login prompt, its title starting
`self-learn — `; the UI task now shows Running. Click again: the same window
comes to the front, no second one. Minimise it and click: it is restored.
Evidence: `Get-ScheduledTask -TaskPath '\self-learn\' -TaskName 'ui-*' | Format-Table TaskName,State`

7.5 **The opener navigates an open window.** `self-learn-open --page /overseer-report`
(from `$CO\plugins\self-learn\ui\.venv\Scripts`).
Expected: the open window moves to that page; no second window.
Evidence: the window's page heading (no URL).

7.6 **The token's folder is private.** `& "$CO\plugins\self-learn\ui\.venv\Scripts\self-learn-ui.exe" paths --json`
prints a `token_path` ending `\ui\ui-token`. In Explorer open that folder's
Properties → Security → Advanced.
Expected: the owner is you, inheritance is off, and only you, SYSTEM and
Administrators are listed.
Evidence: `(Get-Acl (Split-Path ((& "$CO\plugins\self-learn\ui\.venv\Scripts\self-learn-ui.exe" paths --json | ConvertFrom-Json).token_path))).Access | Format-Table IdentityReference,FileSystemRights`

7.7 **An action from the page.** Click "Force run" on the worker.
**[spends usage, when lessons are waiting]**
Expected: the "applying" strip appears and clears; no console window opens.
Evidence: your note on whether any window flashed.

7.8 **Restart the web UI.** Right-click → "Restart the web UI".
Expected: within about 10 s the page reloads by itself; the UI task is
Running again.
Evidence: as 7.4.

7.9 **Idle exit.** Close every self-learn window and wait 12 minutes.
Expected: the UI task shows Ready again and no `self-learn-ui.exe` runs.
Evidence: `(Get-Process self-learn-ui -ErrorAction SilentlyContinue | Measure-Object).Count` prints `0`.

7.10 **The four faces.** Hover the icon in each state. A fresh ledger: grey,
"nothing needs you". After a weekly report or a finished change: the "new"
face. With an overseer question waiting: the needs-you face naming it. With
the host task ended and the heartbeat past its bound: the broken face, "the
host service has stopped".
Expected: each matches the Linux tray.
Evidence: `self-learn attention --json | ConvertFrom-Json | Select-Object state, counts`

7.11 **One tray only.** Run `self-learn-trayicon` (from the UI's `Scripts`)
while the tray is up.
Expected: no second icon.
Evidence: `(Get-Process self-learn-trayicon -ErrorAction SilentlyContinue | Measure-Object).Count` prints `1`.

7.12 **Explorer restart.** Task Manager → restart "Windows Explorer".
Expected: the icon comes back, or note that it does not.
Evidence: your note.

7.13 **The login popup.** Send a test toast directly (no usage):

```powershell
& "$CO\plugins\self-learn\cli\.venv\Scripts\pythonw.exe" -I -m self_learn.notify_desktop --title self-learn --body "--body that starts with dashes, `"quotes`" and Grüße" --open http://127.0.0.1:7357/inbox
```

Expected: no console window; a toast from "self-learn" with that exact body
and an "Open" button. Clicking the body, or "Open" on a second toast, opens
`http://127.0.0.1:7357/inbox` in the default browser. Send a third, wait
until it slides away (about 25 s), check that no `pythonw.exe` is left, open
Action Center (Win+N) and click it: the browser opens the inbox.
Evidence: `Select-String -Path "$CACHE\home-*\notify.log" -Pattern 'notify: shown' | Measure-Object | ForEach-Object Count`

7.14 **A refused link and switched-off toasts.** Repeat 7.13 with
`--open file:///C:/Windows/System32/calc.exe`: no toast, no Calculator.
Then turn "self-learn" off under Settings → System → Notifications and send
7.13 again: no toast. Turn it back on.
Evidence: `Select-String -Path "$CACHE\home-*\notify.log" -Pattern 'refused|skipped' | Select-Object -Last 2 | ForEach-Object Line`

7.15 **A real login hold. [spends usage]** Sign Claude Code out
(`claude /logout` in a terminal), then run `self-learn overseer run` (or wait
for the host's next job).
Expected: one toast "self-learn ... To fix it: ..."; clicking it opens the
inbox at the login item. Sign Claude Code back in.
Evidence: as 7.13.

7.16 **Quit stays quit.** Right-click → Quit.
Expected: the icon goes and does not come back until the next sign-in; the
tray task's last result is 0.
Evidence: `Get-ScheduledTask -TaskPath '\self-learn\' -TaskName 'tray-*' | Get-ScheduledTaskInfo | Format-Table LastTaskResult`

7.17 **After sleep and after a reboot.** Sleep and wake, then reboot.
Expected: after waking the icon is there and a click opens the inbox; after
a reboot 7.2 and 7.4 hold again.
Evidence: as 7.2.

## 8. An inbox session (attention)

An approved change in the inbox can be handed to a Claude Code session that
self-learn opens in a terminal. **[spends usage]**: the session starts with
the change's brief as its first message.

8.1 **Open a session in Windows Terminal.** With Windows Terminal installed,
approve a change in the inbox, or run `self-learn attention run <approved id>`.
Expected: a Windows Terminal window or tab opens running Claude Code; its
first message shows every character of the item's title.
Evidence: `(Get-Process claude -ErrorAction SilentlyContinue | Measure-Object).Count` grew by one.

8.2 **Without Windows Terminal.** With `wt.exe` not on PATH, repeat 8.1.
Expected: a classic console window opens instead.
Evidence: as 8.1.

8.3 **Ctrl+C interrupts, the session stays.** Press Ctrl+C once in the session.
Expected: Claude Code interrupts its turn; the window stays open.
Evidence: as 8.1 (the count unchanged).

8.4 **Claim, then stop.** The session claims the item by its brief
(`self-learn attention claim <id> --session $CLAUDE_CODE_SESSION_ID`); the
inbox then shows "Stop it". Click it.
Expected: the window or tab closes by itself, and the item is "approved"
again with its other options on.
Evidence: `(Get-Process claude -ErrorAction SilentlyContinue | Measure-Object).Count` is back to its earlier value.

8.5 **Closing with the X.** Open a session again and close its window with
its X. Within a few seconds run `self-learn attention run <id>`.
Expected: a new one opens (not "a terminal for this is already open").
Evidence: as 8.1.

8.6 **A login terminal.** On a log-in item, choose "Open a login terminal".
Expected: a terminal opens running `claude` with no message, in your home
folder.
Evidence: your note.

8.7 **A stopped host in the inbox.** End the host task in Task Scheduler and
wait past the heartbeat bound.
Expected: the inbox shows "self-learn's host service has stopped" naming the
task; "Restart self-learn" restarts it and the item clears once the
heartbeat is fresh.
Evidence: `Get-ScheduledTask -TaskPath '\self-learn\' -TaskName 'host-*' | Format-Table State`

8.8 **A session across a reboot.** Restart Windows with a session open.
Expected: afterwards the item is not "running", and `attention run` opens a
new terminal.
Evidence: as 8.1.

## 9. Uninstall

9.1 **Repair first.** Delete the skill junction only and repair:

```powershell
(Get-Item $env:USERPROFILE\.claude\skills\self-learn).Delete()
uv run --no-sync --project $CO\plugins\self-learn\cli self-learn-install --repair
```

Expected: the junction is back.
Evidence: step 2.1's evidence command.

9.2 **Uninstall.** Remove the test guard's skills root registration if you
like (`self-learn host remove C:\sl-skills`), then:

```powershell
uv run --no-sync --project $CO\plugins\self-learn\cli self-learn-install --uninstall
```

Expected: exit 0; the three tasks are gone from the `self-learn` folder (a
task you made there yourself is left); `~\.claude\skills\self-learn` and
`~\.claude\commands\self-learn` are gone while the checkout's folders stay;
`settings.json` and the user PATH are as before the install.
Evidence:

```powershell
Get-ScheduledTask -TaskPath '\self-learn\' -ErrorAction SilentlyContinue | Measure-Object | ForEach-Object Count
Test-Path $env:USERPROFILE\.claude\skills\self-learn, $env:USERPROFILE\.claude\commands\self-learn
if (Test-Path "$env:TEMP\sl-settings-before.txt") { (Get-FileHash $SETTINGS).Hash -eq (Get-Content "$env:TEMP\sl-settings-before.txt") }
[Environment]::GetEnvironmentVariable('Path','User') -eq (Get-Content "$env:TEMP\sl-path-before.txt")
```

The first prints `0`, the second `False False`, the last two `True` (the
settings comparison is only exact if you changed nothing in `settings.json`
yourself in between; a guard you left active also keeps its own entry).

9.3 **Leftovers you may remove by hand.** The ledger
(`%USERPROFILE%\.self-learn`) and the cache (`$CACHE`) are your data and are
not removed. The toast's registration can be removed with
`Remove-Item HKCU:\Software\Classes\AppUserModelId\self-learn.notify`.

## 10. Further checks, if the evening allows

These are the remaining checks the individual pieces asked for. Do them
before 9.2 if you can (most need the install in place).

10.1 **A settings edit during an install.** Start the installer and, while
its UI `uv sync` runs, change a value in `settings.json` in an editor and
save. Expected: your edit is kept and the two entries are added; the newest
`settings.json.self-learn-bak.*` holds your edited version.
Evidence: `Get-ChildItem "$env:USERPROFILE\.claude\settings.json.self-learn-bak.*" | Sort-Object LastWriteTime | Select-Object -Last 1 Name,LastWriteTime`

10.2 **A held settings file.** Hold it open from PowerShell
(`$h=[IO.File]::Open($SETTINGS,'Open','Read','None')`) during an install
that has entries to add. Expected: "could not be written … nothing was
changed in it"; after `$h.Close()`, a second run finishes.
Evidence: the second run's `$LASTEXITCODE` is `0`.

10.3 **A redirected state folder.** Make `%LOCALAPPDATA%\self-learn` a
junction to another folder (`cmd /c mklink /J`). Expected: every installer
mode refuses at start and the folder it points to is untouched. Remove the
junction afterwards.
Evidence: `$LASTEXITCODE` is `1`, and `Get-ChildItem <the target folder>` lists nothing new.

10.4 **`--register-desktop` without the extra.** In a second checkout, sync the
UI without it (`uv sync --locked --project plugins\self-learn\ui`) and run the
installer with `--register-desktop`, so that its own UI sync fails or is
skipped. Expected: no task is registered and the message names
`uv sync --locked --project plugins\self-learn\ui --extra desktop`.
Evidence: `Get-ScheduledTask -TaskPath '\self-learn\' | Measure-Object | ForEach-Object Count` is unchanged.

10.5 **Graceful versus forced stop.** Start a long job (`self-learn mine run`
inside the host, **[spends usage]**), then End the host task in Task
Scheduler. Expected: the launcher log says "graceful stop" when the job ended
within 90 s, "forced stop" otherwise.
Evidence: `Select-String -Path "$CACHE\home-*\supervisor\*.log" -Pattern 'graceful stop|forced stop' | Select-Object -Last 1 | ForEach-Object Line`

10.6 **A host started by hand.** Run `self-learn serve` in a terminal and close
its window with the X; repeat with Ctrl+Break and with Ctrl+C. Expected: the
host stops between jobs, never mid-job. Then sign out while a by-hand
`serve` runs and note what happens (expected: it is ended with the session).
Evidence: `Select-String -Path "$CACHE\home-*\serve.journal.jsonl" -Pattern 'stop' | Select-Object -Last 3 | Measure-Object | ForEach-Object Count`

10.7 **A by-hand host with the task's variables.** Copy the task's
`SELF_LEARN_SUPERVISOR_*` variables into a new terminal and run
`self-learn serve`. Expected: it logs that its launcher is not its parent,
refuses `serve --restart`, and keeps running when the task stops.
Evidence: `self-learn serve --restart; $LASTEXITCODE` (non-zero).

10.8 **The embedding key.** `setx GEMINI_API_KEY <key>`, then stop and start
the host task. Expected: the "no SELF_LEARN_GEMINI_API_KEY or
GEMINI_API_KEY" line no longer appears at the next start.
Evidence: `Select-String -Path "$CACHE\home-*\supervisor\*.log" -Pattern 'GEMINI_API_KEY' | Measure-Object | ForEach-Object Count` stays the same after the restart.

10.9 **`localhost` and Defender.** Open the inbox at `http://localhost:7357/`
after `127.0.0.1` has worked (log in through the tray first). Expected: the
same page with no delay of a second or more (a delay would mean `localhost`
tries `::1` first). Also note any Defender prompt or slow first start.
Evidence: your note.

10.10 **Toasts under Do Not Disturb and without the extra.** With Do Not
Disturb on, send 7.13's toast: note what Windows does (no popup is
expected; it waits in Action Center). Then, in a checkout synced without the
extra (`uv sync` in `plugins\self-learn\cli`), send it again: no toast, exit 0.
Evidence: `Select-String -Path "$CACHE\home-*\notify.log" -Pattern 'desktop extra is not installed' | Measure-Object | ForEach-Object Count`

10.11 **A skill script from inside a session.** If you have an approved skill
script, ask Claude to run `self-learn skill script run <skill>/<name> -- a b`.
Expected: no output from the script, one line saying that helper scripts do not
run on Windows, and exit status 125 (S-261).
Evidence: `$LASTEXITCODE` in the same shell afterwards.

10.12 **`closeOnExit` in Windows Terminal.** With `"closeOnExit": "never"` in
Windows Terminal's settings, stop an inbox session (8.4). Expected: the
stopped tab stays open showing its exit; that is Windows Terminal honouring
the setting.
Evidence: your note.

10.13 **A premise that reads a committed file.** In a lesson's premises, write
`{kind: git-file, repo: C:\path\to\repo, path: README.md, contains: <a word in it>}`
on a real repository and run `self-learn premises check <lesson>`. Expected:
an observation that is not "unavailable", with `present`. Delete `README.md`
in the work tree without committing and run it again: the same answer,
because the probe reads the last commit. Restore the file.
Evidence: the two observation lines.

10.14 **The same premise through a junction and a network drive.** Make a
junction to the repository
(`New-Item -ItemType Junction -Path C:\tmp\jr -Target C:\path\to\repo`) and
probe `repo: C:\tmp\jr`. Expected: "unavailable", naming "the repository
folder is a junction or symbolic link". If a network drive is mapped, probe a
repository on it: "unavailable", and nothing should reach the share.
Evidence: the observation lines.

10.15 **Asking an agent about the host.** With the host registered (6.1),
open an inbox item, choose "Ask about this" **[spends usage]** and ask "is
the background host running?", then "what did the host last log?", then ask
it to run `systemctl status`. Expected: an answer quoting `task status host`
with its state; the last lines of the host's launcher log with no token
visible; and a one-sentence refusal that names `task status` and `task log`.
Evidence: your note of the three answers.
