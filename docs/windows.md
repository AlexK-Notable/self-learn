# self-learn on Windows 11

self-learn started as a Linux product. It now runs natively on Windows 11:
the command-line tool (`self-learn`), the local web UI, the Claude Code hooks,
the background host, the tray icon and the inbox. This page is for a person
installing it on a Windows 11 machine from a source checkout. It covers what
you need, how to install, what each installer option changes and how to undo
it, how each feature differs from Linux, and what has not yet been proved on
a real desktop.

The revision log records the design decisions in
[`docs/specs/self-learn/README.md`](specs/self-learn/README.md). Its entries
are numbered `S-<n>`, and the notes below cite them. A tester's walk-through
for one evening at a real desktop is in
[`docs/windows-tester-checklist.md`](windows-tester-checklist.md).

Some words used throughout:

- **Ledger**: the git repository where your lessons live
  (`%USERPROFILE%\.self-learn` unless `SELF_LEARN_HOME` says otherwise).
- **Host**: the background process (`self-learn serve`) that runs the nightly
  transcript mine, the worker, and the steward and overseer jobs.
- **Guard**: a lesson turned into a Claude Code hook that blocks (deny) or
  warns before a matching tool call.
- **Task Scheduler**: the Windows service that starts programs at logon. On
  Windows it takes the place of Linux's `systemd --user` units.
- **Junction**: a Windows directory link. The installer uses junctions where
  Linux uses symbolic links.

## Requirements

The installer checks all of these before it changes anything, and stops with
one line per problem (`install_windows.preflight`):

- **Windows 11, 64-bit, with a 64-bit Python 3.12 or 3.13.** The Windows CI
  jobs run those two. An older or 32-bit Python is refused: "self-learn
  on Windows needs a 64-bit Python 3.12 or newer". With no Python on the
  machine, uv downloads the newest one by itself, and on a version newer
  than the dependencies have ready-made builds for (3.15 on a fresh Windows
  11 in November 2026) the first `uv sync` fails trying to compile
  `pydantic-core`. Run `uv python install 3.13` first; if a newer one was
  already downloaded, `uv python uninstall 3.15` as well.
- **uv**, found as `uv.exe` on PATH (or an absolute `UV` variable naming a
  `uv.exe` outside the checkout and outside the current folder). Install it
  from <https://docs.astral.sh/uv/>.
- **Git for Windows**, found as `git.exe` on PATH, whose `git --version`
  says `.windows.`. Install it from <https://git-scm.com/>. A fresh Git has no name or
  email, and the ledger is a git repository. self-learn never sets one: the
  choice is yours. Without one, `self-learn init` stops and says so in its
  own words, with the two commands to run
  (`git config --global user.name "Your Name"`,
  `git config --global user.email "you@example.com"`); run `self-learn init`
  again afterwards. A capture made in between is written but not committed,
  and says so; `self-learn reconcile` commits it once the name and email are
  set (a later capture commits only its own lesson). `--selftest` and
  `self-learn doctor` name a missing identity as the cause (S-203).
- **Claude Code**, a native `claude.exe` on PATH or at
  `%USERPROFILE%\.local\bin\claude.exe` (S-180). A `.cmd` or `.bat` shim is
  not used. The installer's hint is `irm https://claude.ai/install.ps1 | iex`.
  Deny guards need Claude Code 2.1.295 or later, for the `onFailure: "block"`
  setting (S-185).
- **A local NTFS drive** for both the checkout and the Claude folder
  (`%USERPROFILE%\.claude`, or `CLAUDE_CONFIG_DIR`). Junctions cannot be made
  on network, relative-path or non-NTFS locations (S-172). The Claude folder
  and its parent must already exist and must not themselves be links.
- **A complete checkout**: the installer refuses to run from anywhere but the
  checkout's own CLI environment, `plugins\self-learn\cli\.venv`.

## Install

From the checkout's root, in PowerShell, two steps (S-194):

```powershell
uv sync --locked --project plugins\self-learn\cli --extra desktop
uv run --no-sync --project plugins\self-learn\cli self-learn-install
```

The first command builds the CLI's own environment and changes nothing else.
The `desktop` extra brings the packages the login popup needs (S-184). The
second command is the installer. It never syncs the environment it runs from:
it checks it against `uv.lock` with `uv sync --locked --check`, and if the
environment is out of date it refuses and prints the first command again.

Then create the ledger once, if you do not have one, and check the result:

```powershell
self-learn init
self-learn --selftest
```

(`self-learn` is found by name only once its folder is on PATH; see
`--add-to-path` below. Until then, prefix commands with
`uv run --no-sync --project plugins\self-learn\cli`.)

### What a plain install changes

With no options, the installer does what `install.sh` does on Linux, and it
schedules nothing (S-194):

| Change | Where | Undone by |
|---|---|---|
| Syncs the web UI's environment, with the `desktop` extra | `plugins\self-learn\ui\.venv` | (left in the checkout) |
| Makes the skill visible to Claude Code: a junction | `<claude>\skills\self-learn` → the checkout's `plugins\self-learn\skills\self-learn` | `--uninstall` |
| Makes the slash commands visible: a junction | `<claude>\commands\self-learn` → the checkout's `plugins\self-learn\commands` | `--uninstall` |
| Adds two observer hooks to `settings.json`, in exec form: `self-learn-hook.exe session-start` (SessionStart) and `self-learn-hook.exe read-observed` (PostToolUse, `Read`, 5 s timeout) | `<claude>\settings.json`, with a backup `settings.json.self-learn-bak.<number>` beside it | `--uninstall` |
| Records every step before making it | `%LOCALAPPDATA%\self-learn\install\checkout-<hash>.json` (one per checkout and user) | `--uninstall` removes it when nothing is left |

`<claude>` is your Claude folder. The skill is `self-learn` and the commands
are `/self-learn:teach`, `/self-learn:review` and `/self-learn:overseer`, as
on Linux. Edits in the checkout show at once, because the installed copy is
the checkout.

A few safety rules hold for every run (S-194):

- An entry the installer did not make (a folder at a junction's name, a hook
  someone else added, a task already registered) is never replaced. It is
  reported on a `left` line, and the run exits with status 3.
- `settings.json` is written only if it can be read and written back without
  loss. Otherwise the installer prints the two entries for you to add by
  hand and changes nothing. A `settings.json` that is a link, read-only,
  empty or unparseable is refused before anything is written.
- Only one installer runs at a time per user. A second one says "another
  self-learn-install is running for this user; nothing was changed".

### The options

Each option comes from the installer's argument parser
(`install_windows._parser`).

| Option | What it changes | How to undo it |
|---|---|---|
| `--dry-run` | Nothing. Prints every step it would take. It runs no `uv` at all and takes no lock. | (nothing to undo) |
| `--add-to-path` | Appends the CLI environment's `Scripts` folder (`plugins\self-learn\cli\.venv\Scripts`, which holds `self-learn.exe`, `self-learn-hook.exe` and `self-learn-supervise.exe`) to the end of your **user** PATH (`HKCU\Environment\Path`), recording the previous value. Open a new terminal afterwards. Without this option the installer says the folder is not on PATH and that the hooks and the skill need it there. That folder also holds the environment's `python.exe` and other tools; being last on PATH, they are found only when nothing earlier has the same name. | `--uninstall` removes only that one PATH segment. |
| `--register-host` | Registers the background host as a per-user Task Scheduler task, `\self-learn\host-<hex>`, which starts `self-learn.exe serve` through the windowless launcher `self-learn-supervise` at logon (S-181, S-196). It is not started now unless you add `--start`. | `--uninstall` unregisters it, if its action is still the one the installer registered. |
| `--register-desktop` | Registers two more per-user tasks for the same ledger (S-197): the web UI, `\self-learn\ui-<hex>` (`self-learn-ui serve`; no logon trigger, so it runs only when the opener or the tray starts it, and exits after 10 minutes idle), and the tray icon, `\self-learn\tray-<hex>` (`self-learn-trayicon`, at logon). Nothing is registered until the `desktop` extra imports in both environments; otherwise the installer prints the `uv sync --locked --project ... --extra desktop` commands to run. | `--uninstall` unregisters both, each only while its action is still the one registered. |
| `--start` | With `--register-host` or `--register-desktop`: starts the logon tasks now (the host and the tray; the web UI stays on demand). Given alone it is an error: "--start needs --register-host or --register-desktop". | Stop the task in Task Scheduler, or `self-learn serve --stop` for the host. |
| `--repair` | Finishes an interrupted run and re-creates whatever the manifest records that has gone (a deleted junction, a removed hook entry). It uses the options of the original install and takes no step option (`--dry-run` still works). With no manifest it refuses. | (repair only restores what was installed) |
| `--uninstall` | Removes only what this installer wrote and still holds what it wrote. It puts `settings.json` back byte for byte when nothing else changed it; otherwise it removes only its own two entries. It removes a junction only after checking it is a junction into this checkout, removes only empty folders it created, and names everything it leaves. It takes no step option (`--dry-run` still works). | Install again. |

`--repair` and `--uninstall` cannot be combined with each other or with
`--add-to-path`, `--register-host` or `--register-desktop`.

If the manifest itself is damaged, every mode refuses and prints how to undo
the install by hand: remove the two junctions, remove the hook entries that
run `self-learn-hook.exe` from `settings.json` (the backups are the
`settings.json.self-learn-bak.*` files beside it), take the `Scripts` folder
off your user PATH, unregister any `\self-learn\host-*`, `ui-*` or `tray-*`
task you registered, then delete the manifest (S-194).

### A full desktop install

To get everything Linux's `install.sh` plus the three `systemctl --user
enable` lines give you:

```powershell
uv sync --locked --project plugins\self-learn\cli --extra desktop
uv run --no-sync --project plugins\self-learn\cli self-learn-install --add-to-path --register-host --register-desktop --start
```

Then open a new terminal so it sees the PATH change.

## Support table

"Linux" describes how the feature works there today; "Windows" says whether
it works natively. Every feature is available on Windows: the capability
table in `plugins/self-learn/cli/src/self_learn/primitives/capabilities.py`
has every switch on and no Linux-only command forms (S-197). The notes are
the differences you will meet.

| Feature | Linux | Windows | Notes (Windows) |
|---|---|---|---|
| Capture (`teach`, `import`, `show`, `list`, `init`, `host add`) | Yes | Yes | The ledger is created with `core.autocrlf=false`, `core.longpaths=true` and `core.eol=lf`, so lessons stay LF (S-169). A lesson written into an instruction file (`CLAUDE.md`, rules files, reference shelves, `MEMORY.md`) keeps that file's own line endings: CRLF files stay CRLF, and only the changed lines are touched (S-175). |
| Review and routing (`route`, `batch`, `retire`, `replace`, `reroute`, `recompile`, the review sheets, `status`, `report`, `select`, `push`) | Yes | Yes | Released in S-191. A `rules_paths` glob must be relative with forward slashes (S-175). A command that rewrites `hosts.yaml` (`host add`, `host set-mode`, `host rebind`, `host remove`) is refused, before any write, while the registry holds a path spelled for the other system: **a host registry shared between Linux and Windows cannot be rewritten** from either side. Reads still work (S-191). Unattended `push` turns off credential prompts and uses SSH batch mode (S-173). |
| Skills (`skill write`, `register`, `rename`, `retire`, `veto`) | Yes, installed through symbolic links | Yes, installed through directory junctions | Junctions need a local NTFS drive; network, relative and non-NTFS paths are refused (S-172). `marketplace.json` keeps each line's own ending (S-191). |
| Skill scripts | Yes, through `self-learn skill script run`, in a container (needs bubblewrap 0.8.0 or later) | **No** | A helper script may run only where nothing it does can reach the network or change your files, and Windows offers no such container without an administrator's setup. `run`, `review` and `activate` refuse with that reason; `draft`, `list`, `show` and `deactivate` work. A skill's written steps are always complete without its helper. Under WSL2 self-learn is a Linux install, and helpers run there (S-261). |
| Guards (hook lessons) | Yes, a generated Bash script run by Claude Code | Yes, a JSON rule file run by `self-learn-hook.exe evaluate` | No Bash, grep or jq is needed: one evaluator gives the Bash script's answer (S-177, S-185, S-193). The rule file lives under `<claude>\hooks\` and the `settings.json` entry is in exec form; a deny guard uses `onFailure: "block"` (Claude Code 2.1.295 or later). A guard on Claude Code's Bash tool also watches its **PowerShell** tool, with one pattern; an earlier Bash-only registration is brought forward by `recompile` and `hook activate` (S-198). A guard activated on another machine of a shared ledger shows in the doctor as "not active on this machine" (S-193); one the ledger records as activated on Linux only reads "inactive on this machine — activated on Linux only", never as unreachable (S-203). A Linux shell-form entry in this machine's `settings.json` fails the doctor and blocks activation (S-193). |
| Observer hooks (SessionStart pending count, Read telemetry) | Yes, Bash hook files | Yes, `self-learn-hook.exe session-start` and `read-observed` | Same output and exit status as the Bash files (S-170); the installer registers them (S-194). They find `self-learn.exe` through PATH, so use `--add-to-path`. |
| The worker and the lesson analyst (`worker run`, `teach --route`) | Yes | Yes | Released in S-192. Needs a native `claude.exe` (S-180). Every Claude Code child is held in a Windows job object, so a killed self-learn takes its Claude Code processes with it, and a later run clears any leftover (S-180). The analyst is given a Windows version of its instructions (S-198). |
| `ask` and `summarise` | Yes, stopped by SIGTERM | Yes, stopped by a stop request | Windows has no SIGTERM between processes, so a stop writes a small stop file the running command watches for; Ctrl+Break works too (S-178). **The ask agent's `probe` tool looks at self-learn's own Task Scheduler tasks** instead of running `systemctl`, `journalctl` and `pacman`: `task status` with `host`, `ui` or `tray` gives the task's state and last result, and `task log` the last lines of its launcher log (the program's own output), redacted and cut at 8,000 characters like the Linux probe's; it runs no other command (S-200). |
| Steward and overseer | Yes | Yes | Released in S-192; run nightly and weekly inside the host (S-196). Both get Windows versions of their instructions (S-198). |
| Mining (`mine run`, `mine kick`, `mine status`, `mine backfill-tasks`) | Yes | Yes | Transcripts are found by the session id recorded inside each file, never by their folder's name, because Claude Code's folder-naming rule on Windows is not documented. Linked folders are skipped (S-176). |
| Premises (`premises`, `premises check`) | Yes | Yes | A premise path is a drive path (`C:\x`) or a home path (`~\x`). **Network (UNC) paths, mapped network drives and `subst` letters onto a share are refused**, because opening one sends your Windows sign-in to the server (S-186). `systemd-show` and `package` probes are "unavailable" with cause `platform` and never count as broken (S-178). **`git-file` probes run**: the repository is a drive or `~\` path under the same rules, a repository folder that is a junction or symbolic link is refused, and the path inside it is written with `/`, as git stores it; git is the `git.exe` on PATH (S-200). A premise written on Linux loads on Windows and reads "unavailable", and the reverse holds on Linux (S-186). |
| The background host (`serve`) | Yes, `self-learn-host.service` under `systemd --user` | Yes, a Task Scheduler task | **Task Scheduler instead of systemd** (S-181). Registered by `self-learn-install --register-host`. The launcher relaunches the host 5 s after a crash, and gives up after five starts in 300 s, systemd's rule for the host unit. Exit 75 (restart on new code) relaunches at once (S-181, S-188). `serve --stop` is Windows-only and lets a running job finish; the launcher waits 90 s before forcing a stop (S-188). Logoff and shutdown events do not reach the host; ending the task ends it (S-188). A second host started by hand is not refused, on either system (S-188). |
| Kicks (`worker kick`, `mine kick` with no host running, the kicks after `teach` and `import`, the miner's watchdog) | Yes | Yes | They start detached work that outlives the command, as on Linux (S-188, S-196). If the starting process sits in a job that forbids leaving it, the detached run ends with that job, and one log line says so; `self-learn doctor invocation` shows whether this is possible in its `jobs` row (S-183, S-192). |
| The web UI (`self-learn-ui serve`) | Yes, `self-learn-ui.service` | Yes, an on-demand Task Scheduler task | Listens on `127.0.0.1` only, as on Linux (S-189). **The web UI exits when idle**: the registered task sets a 600-second idle window, the Linux unit's (S-197). Started by hand, it exits on idle only when `SELF_LEARN_UI_IDLE_EXIT_SECONDS` is set (S-189). Its login token sits in a private folder whose access list allows only you, SYSTEM and the administrators (S-189). |
| The opener (`self-learn-open`) | Yes, `self-learn-ui-open` | Yes, `self-learn-open` | Opens the inbox in an Edge or Chrome app window, or `SELF_LEARN_UI_BROWSER`, else the default browser. It starts the web UI first when needed. A record id must be letters, digits, `.`, `_`, `~`, `-` (S-195). |
| The tray icon | Yes, `self-learn-tray` (needs a tray host) | Yes, `self-learn-trayicon` | Same states, tooltips and menu as the Linux tray (S-195). Registered by `--register-desktop`; starts at logon (S-197). **No middle click**: "Mark everything decided as seen" is in the right-click menu (S-195). Quit stays quit until the next sign-in. One tray per sign-in and ledger. |
| The login popup | Yes, `self-learn-notify` | Yes, a Windows toast | When Claude Code is signed out and a job is held, a toast appears; clicking it or its "Open" button opens the inbox in the default browser, even after the helper has exited. It needs the `desktop` extra; without it the popup is skipped and logged (S-184). |
| Attention sessions (`attention run`, `stop`, `claim`, `fix`, the inbox) | Yes | Yes | `attention run` opens Claude Code in a Windows Terminal tab when `wt.exe` is available, else in a console window of its own. The session and everything it starts sit in one job, which "Stop it" ends (S-190). `attention fix` restarts the host task; with none registered it says to run `self-learn-install --register-host` (S-190). Released in S-197. |
| The installer | `install.sh` (symbolic links, never enables a unit) | `self-learn-install` | See [Install](#install) above (S-194, S-197). On Linux the `self-learn-install` command exists and refuses with one line naming `install.sh`. |
| The doctor and the selftest (`self-learn doctor`, `--selftest`) | Yes | Yes | The `serve` row reads the host task's registration: SKIP when none is registered, FAIL when one is registered but no heartbeat was seen (S-196). The `ui` row reads both desktop tasks, and `--selftest` has a Windows-only `desktop` row (S-197). The hooks row names guards that watch only Bash (S-193). `doctor invocation` shows which `claude.exe` was chosen, and a Windows-only `jobs` row (S-180, S-192). |

## What the Windows 11 VM run showed

On 29 November 2026, a tester ran parts of the
[checklist](windows-tester-checklist.md) on a Windows 11 Enterprise virtual
machine using a local administrator account and Claude Code 2.1.332.

- **Desktop.** Clicking the tray icon opened the inbox in an Edge app
  window. The **Open** button on a test toast launched Edge. With Do Not
  Disturb on, the toast went to the notification list without popping up.
  After the host had been stopped for 18 minutes, the tray icon was red
  with a slash. Choosing “Restart the background service” brought it back
  online.
- **Reboots.** After one reboot, one host was running, its heartbeat was
  fresh, the tray was back and no records showed an interruption. With a
  fix for a false shutdown warning in place, the tester rebooted again
  with the web UI running. The doctor's UI check and the desktop self-test
  both passed.
- **Signed-in Claude Code.** The SessionStart hook ran. A guard blocked
  matching Bash and PowerShell commands and allowed a nonmatching command.
  It still blocked the command when its executable was missing. Switching
  the guard off let the command run. The analyst wrote proposals for two
  captures, and mining an interactive session saved one lesson.
- **Host recovery.** The ask agent reported the stopped host task's state
  and last result and quoted the launcher log. After 16 minutes the inbox
  reported the stopped host. Running the inbox item's restart action from
  the command line brought the host back and cleared the item.

## Known limits

- **Desktop checks still open.** The tester did not open an inbox session
  in Windows Terminal or test the automatic reminder that appears when
  Claude Code needs a sign-in. Sleep and resume on real hardware and a run
  on another person's machine remain untested.
- **Claude Code integration.** The run did not establish whether Claude Code
  loads skills and commands through junctions, enforces hook timeouts,
  picks up a newly activated guard in an existing session, or cleans up
  every process started by a tool or MCP server.
- **uv's program launchers as task commands.** The tasks start
  `self-learn.exe`, `self-learn-ui.exe` and `self-learn-trayicon.exe`, which
  are small launchers uv writes. Whether they pass the exit status through
  and die with the launcher's job was not tested.
- **`uv sync` while self-learn is running.** Windows may refuse to replace a
  program that is in use. When the host updates itself and the sync fails,
  it stays on its old code and retries hourly; the exact message uv gives on
  Windows was not seen.
- **Installing over SSH or another remote session.** `--start` confirms the
  host by looking for its launcher, and a launcher in the desktop's login
  session cannot be seen from a remote one: the installer exits 1 with "no
  running host confirmed in time" although the task did start. Run the
  installer in a terminal on the desktop itself.
- **Installing and uninstalling from different kinds of terminal.** A task
  registered from an elevated terminal ("Run as administrator", or an SSH
  session of an administrator) cannot be removed from a normal one:
  `--uninstall` reports `schtasks /Delete ... Access is denied`, exits 1 and
  keeps that step on record. Run `--uninstall` again from an elevated
  terminal and it finishes. Using a normal terminal for both avoids it.
- **A standard (non-administrator) account** running the tasks, and
  **non-English Windows**, were not exercised.
- **Python 3.13** was run only for some parts; most Windows tests ran on
  3.12.
- **A ledger shared between a Linux and a Windows machine** works for
  lessons and premises (each side reads the other's premises as
  "unavailable"), but host changes are refused while the registry holds the
  other system's paths, and a real push-and-pull round trip between two
  machines was not run. What belongs to the other system is "inactive on
  this machine", never a failure: a guard the ledger records as activated
  only there, a lesson whose host is a path spelled for it, a premise probe
  only it can run, and on Windows every active skill script.
  `self-learn doctor` counts them in one `inactive-here` row,
  `self-learn report --json` lists them (`inactive_here`), and the web UI's
  Health page shows the list. A guard that was switched off, or activated
  only on another machine of the same system or by another account of this
  one, is listed there too. The
  ledger can tell another system's or machine's entry from this machine's
  only since the entries record them; a guard with older entries and nothing
  registered here still fails (S-203), and `self-learn hook deactivate`
  settles one that was switched off.
- **Task history.** GitHub's Windows runner tested `git-file` probes and
  the ask agent's `probe` with scratch repositories, a temporary task and
  a stand-in log (S-200). The VM run covered the actual host task and its
  launcher log. It did not cover the task logs over several days of use.
- **Network paths.** A symbolic link that leads to a network share may
  contact the server before the premise check refuses it. A third-party
  network file system that reports itself as a fixed drive is not detected.
- **The web UI's token.** One narrow window is left in which another account
  able to change an enclosing folder could swap it before the token file is
  created; the server's check then removes the file and refuses to start.
- **The real-model acceptance run.** After a fix to Windows write
  permissions, the steward decided all three cases and the overseer
  produced a report. The cleanup check found no `claude.exe` left running.
  The check in step 3 of `scripts/liveness-acceptance-windows` was later
  corrected. The corrected check passed in CI without a model and remains
  unverified with a real model on Windows.
