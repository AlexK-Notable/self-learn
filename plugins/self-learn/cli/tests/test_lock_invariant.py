"""THE INVARIANT, enforced mechanically (audit 2026-07-16 round 7).

    **No ledger/host mutation may precede its ``commit_lock``.** The lock
    must open BEFORE the first filesystem/git mutation of a repo and stay
    held through that repo's commit.

Round 3 established this correctly for ``verbs.py`` — ``resolve_record``
mutates before ``stage``, so a stage+commit-scoped lock misses the window
— and proved the damage by probe: a racing ``pull --rebase --autostash``
in that window stashes the staged rename, the restore conflicts, and the
victim's pathspec commit lands conflict markers (or half a rename) with
``git status`` clean and **exit 0**.

Round 7 found the same round applying its own correct insight to 2 of the
4 files that needed it — ``hosts.py`` (three verbs, one of them ``git
mv``-ing an entire project bucket before locking), ``verbs.recompile``'s
reference path, and the miner's fold. The lesson is not "patch two more
files". It is that a rule enforced by human diligence is enforced until
the next person is in a hurry.

**Why this test is STRUCTURAL, and what that means concretely.** A test
that hardcodes a list of surfaces cannot fail for the code it does not
know about — it is a memo, and the failure being fixed *is* an incomplete
memo. So nothing here is enumerated by hand:

- the functions are enumerated by parsing ``src/self_learn/`` (every
  ``def``, every module, no list);
- the mutating primitives are the leaves (``Path.write_text`` / ``.rename``
  / ``.unlink`` / ``shutil.move`` / ``os.replace`` / ``Record.write`` /
  ``fsops.atomic_write`` / ``fsops.private_write`` (Sprint 2 M-I: the
  ``Path.write_text`` + ``os.replace`` couplet's drop-in replacement,
  recognized by the same fixed-name rule as ``os.replace`` itself — see
  :func:`_primitive`'s own comment for why this could not instead be a
  resolve-through-the-subpackage fix) /
  ``git mv|rm|add|commit`` / ``gitops.stage`` / ``gitops.commit`` / the
  "open(a+) append" leaf — P7 (M-M, plan v2 §5; widened fold r1 NIT n-2):
  ``.write``/``.writelines`` on the bound name, ``print(..., file=name)``,
  and ``json.dump(obj, name)``/``json.dump(obj, fp=name)`` on ANY name
  bound by ``open(path, "a"/"a+"/…)`` (or ``path.open(...)``) — a
  tracked-plane append is a mutation exactly like ``Record.write``, but
  was INVISIBLE to the ``Record.write`` check above whenever the bound
  name happened to sit in :data:`_STREAMS` (``out``/``fh``/…) — this leaf
  is keyed on the ``open`` call's OWN append mode and the call SHAPE, not
  the receiver's name, precisely so it cannot be dodged the same way),
  and every function that reaches one
  is derived by fixpoint over the call graph;
- the ENTRYPOINTS are derived too: a "root" is any function with no
  in-package caller. Nobody declares them.

The obligation propagates: a function with an unguarded mutation REQUIRES
a lock from its callers; a caller that does not take one inherits the
obligation. A violation is an obligation that reaches a ROOT — a chain
from an entrypoint to a mutation with no lock anywhere on it. That is
exactly the bug, stated as a graph property.

**The one declared list, and why it is safe.** :data:`NOT_REPO_TRUTH`
names functions whose writes are never a repo's truth — they land outside
every git repo (the XDG cache, the sentinel, the model spool, ``~/.claude``
memory files), or they are transient scratch created and deleted without
ever being committed. It is FAIL-CLOSED, and that is the whole difference
from the list this round is fixing: the default classification is "this
mutates a repo", so new code that writes the ledger and forgets the lock
FAILS this test. Escaping requires a human to add an explicit entry saying
where it writes instead — a claim a reviewer can check against the
function. A missing entry costs a false alarm; a missing surface in a
hand-written surface list costs a silent data-loss bug. Only one of those
two failure modes is acceptable, and this is the one.

(The list earns its keep immediately: written fail-closed, it made the
analysis flag ``selfcheck._check_capture`` — a site no review round had
named — and forced the judgement to be recorded rather than assumed.)

Companion runtime test at the bottom: every ``_cmd_*`` in ``cli.py``, by
introspection, driven against a REAL held lock.
"""

from __future__ import annotations

import ast
import inspect
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from self_learn import cli, gitops
from support import commit_all, git, init_repo, make_env

SRC = Path(gitops.__file__).parent
# Parse the nested package and root modules.  `_Analysis` keys them by their
# path relative to SRC, so same-basename modules remain distinct.
SOURCE_ROOTS = (SRC / "overseer", SRC)
MODULES = {p.stem for root in SOURCE_ROOTS for p in root.glob("*.py")}
CLI_SRC = str(Path(__file__).resolve().parents[1] / "src")


# ------------------------------------------------------------ the primitives

#: pathlib/shutil/os leaves that put bytes on disk or move them.
_FS_PRIMITIVES = ("write_text", "rename", "unlink")

#: git subcommands that mutate the worktree or the INDEX — the two things
#: a racing ``pull --rebase --autostash`` rewrites. (``pull`` is here for
#: completeness; ``push`` is deliberately absent — it touches neither, and
#: locking it was the round-3 mistake.)
_GIT_MUTATING = ("mv", "rm", "add", "commit", "apply", "checkout", "reset", "pull")

#: Names that open the critical section. U-hostmode PLAIN13: "host_lock"
#: is a DETECTOR CONSTANT, not a NOT_REPO_TRUTH exemption — it tells the
#: walker how to recognise gitops.host_lock(path, mode) as a guard (real
#: in both modes, §4.3), it does not excuse a write from needing one.
#: S-62: "ledger_write" is `intents.ledger_write` — the promoted ledger-
#: write wrapper `verbs._ledger_write` now delegates to (still in the
#: tuple too: a callee's lock never discharges a caller's obligation,
#: and every existing `with _ledger_write(home):` call site stays a
#: bare `Name` the walker must still recognise).
_LOCKS = ("commit_lock", "_ledger_write", "ledger_write", "host_lock")

#: Receivers whose ``.write()`` is a byte stream, not ``Record.write``.
_STREAMS = ("buf", "fh", "f", "sys", "stderr", "stdout", "out", "handle", "proc")

#: Functions whose filesystem writes are never a repo's truth, each with
#: WHY. FAIL-CLOSED (see the module docstring): the default is "this
#: mutates a repo", so an entry here is a CLAIM, checkable against the
#: function, that it cannot corrupt a ledger or a host.
#: Every entry must still exist (see
#: :func:`test_the_exemption_list_cannot_rot`), so a rename or a deletion
#: cannot leave a stale exemption quietly widening the hole.
NOT_REPO_TRUTH = {
    "answer_delivery.deliver": "per-ledger XDG cache: leased and acknowledged Today notices under a private host lock",
    "brief_file.write": "XDG cache: <cache>/doctrine/ and <cache>/occasions/, a session's standing instructions as a file; removed after a day",
    "lesson_title_job._journal": "XDG cache: lesson-titles/journal.jsonl, cost and duration for title model calls",
    "lesson_title_job._save_retry_state": "XDG cache: lesson-titles/retry.json, cooldown and refusal records",
    # S-194: the native Windows installer's writers. Each lands in
    # the user's Claude folder (settings.json and its backups, the skill and
    # commands junctions and the folders above them) or the installer's own
    # state folder (%LOCALAPPDATA%\self-learn\install); never a ledger or a
    # host. The red control is
    # `test_the_installer_exemptions_each_cover_a_real_write`.
    "install_windows._write_manifest": "installer state folder: %LOCALAPPDATA%/self-learn/install/checkout-<digest>.json, what the installer wrote for one checkout",
    "install_windows._unlink_owned": "Claude folder or installer state folder: unlinks the manifest or a settings.json backup the installer wrote",
    "install_windows._place_link": "Claude folder: the <claude>/skills/self-learn and <claude>/commands/self-learn junctions into the checkout",
    "install_windows._drop_link": "Claude folder: removes a junction the installer made, checked on the deleting handle to be a junction to the checkout",
    "install_windows._write_file_like": "Claude folder: the settings.json.self-learn-bak.<n> backups, published under a new name with the original's access",
    "install_windows._replace_once": "Claude folder: <claude>/settings.json (the two observer entries, read-modify-write), one atomic replace by its staged temporary, compared again just before",
    # S-181: the Windows launcher's own log, under the ledger's
    # cache folder (`supervisor.state_dir`), outside every ledger and host.
    "supervisor_launcher._Log._open": "XDG cache: opens <cache>/home-<digest>/supervisor/<name>.log for append, the launcher's log",
    "supervisor_launcher._Log._rotate": "XDG cache: moves <cache>/home-<digest>/supervisor/<name>.log to <name>.log.1 before it passes its size cap",
    "supervisor_launcher._note_refused": "XDG cache: writes <cache>/home-<digest>/supervisor/<name>.refused, a second launcher's one line",
    # S-261: one helper-script run's own folders in the per-ledger cache.
    "script_box._tidy": "XDG cache: <cache>/script-output/<run>/, what one helper script left in its own output folder",
    "script_box._remove": "XDG cache: <cache>/script-output/<run>/ and script-runs/<run>/, removed when the run ends or two weeks later",
    # 2026-11-23 S-163, 02-schema §3a.6: what the sweep of the harness stores
    # read, kept between processes. Under $XDG_CACHE_HOME/self-learn/provenance/,
    # outside every ledger and host; rebuilt from the transcripts when absent.
    "provenance._disk_save": "XDG cache: <cache>/self-learn/provenance/sends.json and its temporary file, the sweep's disposable copy of what each transcript sent",
    # S-205 (2026-11-30): the plain copies of the lesson headers, kept between
    # processes. Under $XDG_CACHE_HOME/self-learn/records/, never in a repo;
    # rebuildable from the lesson files, and never read as ledger truth.
    "record_cache.save": "XDG cache: <cache>/self-learn/records/headers-<code>.json and its temporary file, the disposable plain copy of each lesson's parsed header",
    "record_cache._drop_old_files": "XDG cache: unlinks other code versions' headers-*.json and .headers-*.tmp files a week old under <cache>/self-learn/records/",
    # S-207: the host service's read listener. Its socket lives in the
    # ledger's cache folder, never in a repo.
    "reads.start": "XDG cache: unlinks a dead process's <cache>/self-learn/home-<fp>/reads.sock before binding its own",
    "reads.Listener._close_socket": "XDG cache: unlinks this process's own <cache>/self-learn/home-<fp>/reads.sock",
    "provenance.forget":"XDG cache: unlinks <cache>/self-learn/provenance/sends.json",
    "provenance._drop_stale_temporaries": "XDG cache: unlinks .sends-*.tmp files a killed save left beside <cache>/self-learn/provenance/sends.json",
    # 2026-11-15 S-159, 02-schema skill reference: disposable HTTP status, never ledger truth.
    "skill_reference.record_status": "XDG cache: per-home skill-reference-status.json; source drift observation only",
    # $XDG_CACHE_HOME/self-learn/autosync-pause — global, cross-repo pause
    # contract (doc 13 §4.4). Never in a repo.
    "sentinel.hold": "XDG cache: the autosync-pause sentinel",
    "sentinel.heartbeat": "XDG cache: the autosync-pause sentinel",
    "sentinel.SentinelHold.release": "XDG cache: the autosync-pause sentinel",
    # $XDG_CACHE_HOME/self-learn/home-<sha>/… — the per-home worker cache
    # (doc 13 §6, H-4): windows, logs, settings, the run's own bookkeeping.
    "worker.cache_dir": "XDG cache: the per-home cache namespace itself",
    "worker._migrate_cache": "XDG cache: the H-4 cache-path migration shim",
    "worker._open_window": "XDG cache: worker.window",
    "worker._register_running_pid": "XDG cache: worker.window — the spawned child's own pid at startup, written before the coalesce sleep and before worker.lock; cache-only, not repo truth",
    "worker._truncate_oldest": "XDG cache: worker.log rotation",
    "worker._log_to": "XDG cache: worker.log",
    "worker.log": "XDG cache: worker.log",
    # S-99: the per-home cache's own back-pointer, and the unlink of
    # an idle host lock file in the same cache root -- never in a repo.
    "cache_gc.record_home": "XDG cache: <cache>/home-<digest>/.home, the path of the home that directory belongs to",
    "cache_gc._remove_if_unheld": "XDG cache: unlinks an idle host-<slug>.commit.lock under the cache root",
    # perf batch 1 (2026-11-01): the glob reachability witness cache and its
    # expiry, both under <cache>/glob-witness-v1/ -- disposable, never a repo.
    "ledger_ops.glob_reaches": "XDG cache: <cache>/glob-witness-v1/<sha256>.json, a disposable reachability witness",
    "cache_gc._prune_glob_witnesses": "XDG cache: unlinks expired glob-witness-v1 files and their crash temps",
    # 2026-11-12 (S-144, S-148): three cache-only writers, none of them repo truth.
    "steward._note_crash": "XDG cache: <cache>/steward/crashes.jsonl, the causes of crashed steward jobs",
    "canon_watch._write": "XDG cache: <cache>/premises/canon-watch/, snapshots of the user's hand-written text and the changes seen",
    "rule_evidence._discard_broken": "XDG cache: <cache>/skill-loads/rule-evidence.sqlite3, rebuilt from transcripts only on confirmed damage",
    "skill_loads._save_state": "XDG cache: <cache>/skill-loads/state.json, the skill-load sweep's per-transcript byte offsets and observed_since (S-248); never ledger truth",
    "premise_sweep._canon_semantic": "XDG cache: <cache>/premises/canon-watch/semantic-<sha>.json, one change's embedding vector (S-306)",
    # U-cleanup-B (§8.1): worker.write_settings_file is DELETED — the batch
    # round no longer writes a settings file at all (settings=None for the
    # real sdk seam; see WS1 in test_worker_contract.py). No exemption
    # needed for a function that no longer exists.
    # FW-117 (2026-08-28): worker.write_repair_settings_file is DELETED
    # too — the repair round's NARROWED settings file was a dead write,
    # same cache namespace and same shape as write_settings_file above,
    # but nothing under the sdk backend ever read it back
    # (`options_kwargs()` passes settings=None unconditionally, `A-2`).
    # No exemption needed for a function that no longer exists.
    # U-attrib §3.1/§3.4: the exclusive stage and its bookkeeping — never
    # a ledger path (Stage-1's whole thesis).
    "worker.stage_reset": "XDG cache: the worker's exclusive stage (Stage-1)",
    "worker._stage_discard": "XDG cache: unlinking a staged (never-landed) proposal",
    "worker.append_event": "XDG cache: the worker's event spool",
    "worker._cache_clear": "XDG cache: the worker's flag files",
    "worker._save_resume": "XDG cache: worker.resume.json holds scheduled retry counts for unfinished lessons",
    # U-repair §3.10: worker.failures — the consecutive-failed-run
    # counter the follow-on backoff reads/resets. Same cache namespace as
    # worker.dirty/worker.last-run (already implicitly untracked — those
    # are read via _p()/_cache_clear, never staged/committed).
    "worker._write_failure_count": "XDG cache: the follow-on backoff counter",
    "worker._increment_failure_count": "XDG cache: the follow-on backoff counter",
    "worker._reset_failure_count": "XDG cache: the follow-on backoff counter",
    # 2026-09-14, O-3: `_journal` computes its own cache-only path;
    # `_write_stage` rejects any path outside its supplied nested stage.
    "overseer/run._journal": "XDG cache: the overseer JSONL run journal",
    "overseer/run._write_stage": "XDG cache: the overseer's exclusive nested stage",
    "overseer/population.write_blind_views": "XDG cache: blind case views in the overseer's exclusive nested stage; the function refuses a ledger-contained target",
    # …/miner/ — cursors, journal, the model's spool. The reader is pointed
    # at the spool precisely so the model cannot touch the repo (M-5).
    "miner.miner_dir": "XDG cache: the miner cache dir itself",
    "miner.spool_dir": "XDG cache: the model's spool",
    "miner.log": "XDG cache: miner.log",
    "miner._journal": "XDG cache: the run journal (JSONL)",
    "miner._save_cursors": "XDG cache: cursors.json",
    "miner._advance_cursors": "XDG cache: cursors.json",
    "miner.initialize_cursors": "XDG cache: cursors.json",
    # review B MAJOR 2 (2026-12-04): how many runs tonight had every model
    # call fail, so the night's mine is retried once and then waits.
    "miner._night_failed": "XDG cache: night-failures.json (and miner.last-run on the night's last try)",
    "miner._night_failures_clear": "XDG cache: night-failures.json",
    # U-cleanup-B (§8.1): miner.write_reader_settings is DELETED along with
    # the rest of the CLI settings-writer path — the reader round drives
    # the sdk seam directly now (options_kwargs(spec)["settings"] is None;
    # see test_reader_contract.py). No exemption needed for a function
    # that no longer exists.
    "miner._invoke_reader": "XDG cache: the model's spool + its transcript",
    "miner._rejected_counter_bump": "XDG cache: the rejected-resurface counter",
    "miner._rejected_mark_landed": "XDG cache: the rejected-resurface counter",
    # FW-34 §3: canaries.json — cache-local like cursors.json/journal.jsonl;
    # `canary plant` never touches the ledger (t-h: no transcript, no repo).
    "miner._save_canaries": "XDG cache: canaries.json",
    "miner.plant_canary": "XDG cache: canaries.json",
    "cli._cmd_canary": "XDG cache: canaries.json (see miner.plant_canary)",
    "telemetry.spool_quiet": "XDG cache: the telemetry spool (flush commits it)",
    # P7 widening (M-M): the new open(a+).write leaf now sees
    # `spool_event`'s own append — same spool file `spool_quiet` wraps,
    # same XDG cache namespace, never the tracked plane (flush is the
    # only writer of THAT, and `flush` is deliberately NOT in this list).
    "telemetry.spool_event": "XDG cache: the telemetry spool (flush moves it)",
    # 2026-09-28 (fail-state audit finding 13): a line the scan refuses at
    # flush goes to the cache's spool-rejected/ and the spool is rewritten
    # without it -- both cache files, never the tracked plane.
    "telemetry._hold_back": "XDG cache: spool-rejected/ and the spool it rewrites",
    # `sentinel hold|release` is the CLI face of the same cache file.
    "cli._cmd_sentinel": "XDG cache: the autosync-pause sentinel",
    # ~/.claude/projects/<slug>/memory/* — Claude Code's auto-memory. Not
    # a repo, and not ours: `import --memory` READS it and prune-memory
    # rewrites it in place, by explicit user command (08 §3).
    "import_memory._drop_index_line": "~/.claude auto-memory (not a repo)",
    "import_memory.prune_memory": "~/.claude auto-memory (not a repo)",
    # INSIDE the ledger home, and still not its truth: --selftest's
    # round-trip probe writes a scratch record into a TemporaryDirectory
    # under the home and deletes it in the same breath. It is never staged,
    # never committed, and untracked files are the half an autostash leaves
    # alone — there is nothing here for a lock to protect. (Surfaced by
    # THIS check, 2026-07-16: no review round had named it. Judged, not
    # assumed — which is what a fail-closed list is for.)
    "selfcheck._check_capture": "transient scratch under the home, never committed",
    # T17 (M3): the guard-replay probe writes the proposal's script bytes
    # into a TemporaryDirectory, executes the analyst's examples against
    # it, and the directory is deleted on exit. Nothing under any repo;
    # the REAL script write (the host phase / recompile) goes through
    # _write_hook_script under the host's commit_lock and is checked by
    # the main analysis like every other host mutation.
    "verbs._replay_hook_examples": "transient scratch: replay copy in a TemporaryDirectory, executed then deleted",
    # U-engine Phase 2 (spec Sec 5.5/5.6): `serve` becomes a derived
    # entrypoint (`cli.entrypoint` -> `cli.main` -> `cli._main` ->
    # `cli._cmd_serve` -> `serve.run_forever`), and its own writes are
    # the ONE thing this list must say something about -- every mutation
    # it reaches by CALLING OUT (`miner.run`/`worker.run`) is a producer
    # committing its own writes under its own lock, unaffected by this
    # list. `serve`'s OWN four writes are all XDG-cache scheduler
    # bookkeeping -- never a repo's truth, exactly like `worker.window`/
    # `worker.log` above -- and never staged, never committed:
    "serve.write_heartbeat": "XDG cache: cache_dir()/serve.heartbeat (SUP1's heartbeat; one of H-5 Sec 5.5's FOUR exemptions for THREE cache-dir-only files, gate r2 N-5')",
    "serve.request_restart": "XDG cache: serve.restart, atomic request receipt; never ledger truth",
    "serve._restart_result": "XDG cache: per-request serve.restart-results/*.json outcomes and one-day result pruning",
    "serve._finish_restart": "XDG cache: removes only the completed serve.restart.claimed file",
    "serve._recover_restart": "XDG cache: removes the recovered serve.restart.claimed file at startup",
    "serve._consider_restart": "XDG cache: atomically renames serve.restart to serve.restart.claimed",
    "serve.request_poke": "XDG cache: cache_dir()/serve.poke (Sec 5.3's verb-to-daemon poke request)",
    "serve._consume_poke": "XDG cache: cache_dir()/serve.poke, unlinked once the tick has read it",
    # `mine kick`: a person's request to mine now, and the detached run's pid
    # when no host is up to take one.
    "serve.request_mine": "XDG cache: cache_dir()/serve.mine-request, one waiting request to mine now; never ledger truth",
    "serve.take_mine_request": "XDG cache: unlinks cache_dir()/serve.mine-request before the run it asks for",
    "miner.kick": "XDG cache: touches miner.last-attempt under miner.spawn.lock; never ledger truth",
    "miner._note_spawned": "XDG cache: miner.spawned, the detached run's pid; never ledger truth",
    # S-188: Windows only. `serve --stop`'s request in the
    # per-user control folder, the host's claim and removal of it, and the
    # restart id a host hands to its launcher before it exits 75.
    "_serve_windows.request_stop": "runtime root: <runtime>/self-learn/serve-control/stop-<digest>.json, one private stop request written only while a host's heartbeat is fresh; never ledger truth",
    "_serve_windows.StopRequests.take": "runtime root: renames <runtime>/self-learn/serve-control/stop-<digest>.json to a unique claim name before reading it",
    "_serve_windows._discard": "runtime root and launcher state: unlinks a claimed or stale stop request, or the launcher's <cache>/home-<digest>/supervisor/<name>.handoff",
    "_serve_windows.WindowsHost.relaunch_now": "XDG cache: writes the restart request's id to the launcher's <cache>/home-<digest>/supervisor/<name>.handoff before the host exits 75",
    "serve._today_mine_target": "XDG cache: cache_dir()/serve.schedule (the day's jittered mine-pass target, Sec 5.2/5.8.1 Persistent=true parity)",
    "serve._log_job_crash": "XDG cache: cache_dir()/serve.journal.jsonl, one row per crashed job with no journal of its own (2026-09-27, fail-state audit finding 6)",
    "serve._write_holds": "XDG cache: cache_dir()/serve.holds.json (U1/A13 -- which job a failing due check is currently holding, and its cause, so the heartbeat and `doctor`'s serve row can name it and the notification fires once per cause; no ledger path, no commit)",
    "serve._write_stranded": "XDG cache: cache_dir()/steward/stranded.json (S-115 -- the last stranded-lesson census, read by the session-start status; rebuildable by the next census, no ledger path, no commit)",
    "serve._attempt_epoch": "XDG cache: first-seen timestamp of an invalid attempt, scoped to its source and row",
    "serve._store_review_overdue": "XDG cache: cache_dir()/steward/review-overdue.json (S-120 -- the last answer to 'is a premise review overdue', keyed with the ledger HEAD and UTC day, read by the heartbeat preview so it never walks the ledger; rebuildable by the next due check or premise sweep, no ledger path, no commit)",
    # L6 (2026-10-31): serve's re-exec rows (`reexec`, `reexec-refused`,
    # `reexec-failed`) in the same serve.journal.jsonl `_log_job_crash`
    # writes, and the daily maintenance recompile's last-run record. Both
    # cache only; the maintenance job's ledger write is `verbs.recompile`,
    # which takes its own locks.
    "serve._append_serve_journal": "XDG cache: cache_dir()/serve.journal.jsonl, one row per re-exec on new code (L6); never ledger truth",
    "maintenance._store_state": "XDG cache: <cache>/maintenance/recompile.json, the daily maintenance recompile's last-run record (L6); never ledger truth",
    # S-133 gate r2 (G2): the warning hooks whose regenerated bytes a failed
    # host write left unplaced. Per-machine host state, written under the
    # commit lock (taken through `intents.ledger_write`, H-8's census) by
    # `hook_pending._locked_update` or the ledger refresh span.
    "hook_pending._store": "Local Git metadata: .git/self-learn-hook-placements.json, host-specific writes pending before ledger refresh, never tracked ledger truth",
    "steward._journal": "XDG cache: steward/journal.jsonl, never ledger truth",
    # S-104: the premise sweep's two cache files, written by this ONE
    # function -- <cache>/premises/observations.jsonl (the last three
    # observations per probe) and <cache>/premises/sweep.json (when the sweep
    # last ran). A cache that is lost costs a day, never a lesson; the sweep's
    # only ledger write (the `on_change: refresh` re-baseline) is
    # `premise_sweep._refresh_record`, which takes the commit lock itself.
    # S-112: the daily host policy's attempt marker. The policy's
    # ledger commits go through `hosts._host_set_mode`, which takes the
    # commit lock itself.
    "serve._write_hosts_policy_marker": "XDG cache: cache_dir()/hosts-policy.json, the daily host policy's last-attempt marker; never ledger truth",
    "premise_sweep._write_cache_file": "XDG cache: <cache>/premises/observations.jsonl and sweep.json, the premise sweep's history and last-run marker; never ledger truth",
    # S-106: project notices, one JSON file each under
    # <cache>/notices/ -- `_store` writes one (atomic), `_discard` deletes one
    # past its 30 days. A hint about one project that ends by itself, never
    # ledger truth: a lost cache loses the hint and nothing the ledger holds.
    "notices._store": "XDG cache: <cache>/notices/<id>.json, one project notice per file (S-106); a hint that ends by itself, never ledger truth",
    "notices._discard": "XDG cache: unlinks one expired <cache>/notices/<id>.json (S-106)",
    "steward._write_json": "XDG cache: steward run recovery records and batch-result replay files",
    "steward._dump_yaml": "XDG cache: model stage normalization below steward/runs/<run_id>",
    # 2026-09-27 (fail-state audit finding 3): the per-pair stage check
    # writes and unlinks a sheet validation copy beside the stage, and is
    # reachable on its own through the strict whole-stage form the brief's
    # examples are held to.
    "steward._pair_problem": "XDG cache: a sheet validation copy beside the stage, below steward/runs/<run_id>, unlinked at once",
    "steward.run": "XDG cache: steward run directory and last-run marker; ledger writes delegate to lock-owning cases/batch/user-model/statements verbs",
    "overseer/run._keep_phase_a": "XDG cache: overseer/phase-a/<week>/, a validated phase A kept for the same week's next attempt (2026-09-27, fail-state audit finding 7)",
    "overseer/run._write_last_run_marker": "XDG cache: overseer/overseer.last-run, a disposable fast-status marker; never ledger truth",
    # SK4 (S-107, 2026-10-31): phase S's kept copy, as phase A's above.
    "overseer/discovery.keep": "XDG cache: overseer/phase-s/<week>/, a validated phase S kept for the same week's next attempt",
    # U2 (S-65, 02-schema.md §3a.2 §1.8): <cache>/cases/index.json is a
    # NOT_REPO_TRUTH index over the case files -- rebuildable from them,
    # never itself the ledger's truth. `cases._write_index` is the one
    # function whose write reaches `fsops.atomic_write`; every caller
    # (`_update_index`, `rebuild_index`, `list_cases`) is the SAME cache
    # write, exempted here once rather than at each wrapper.
    # N3 (fold-u2-r1): was mis-cited "S-65 §1.8" — S-65 is a decisions-
    # table row with no subsections; §1.8 is the interface draft's own.
    "cases._write_index": "cache-only, rebuildable (interface draft §1.8): <cache>/cases/index.json, never the ledger",
    # Attention round (design r2 §3.1, §3.4.2, §4.4): the inbox reader's
    # and the workspace's cache files.
    "attention._write_seen": "XDG cache: <cache>/attention/seen.json, which items the person has seen (a lost cache only shows items once more); never ledger truth",
    "attention._write_registration_snapshot": "XDG cache: <cache>/attention/registrations.json, the plain registrations the inbox has seen and when each first appeared; rebuildable, never ledger truth",
    "ask._write_cache": "XDG cache: <cache>/workspace/<item-id>/{packet.json,packet.md,state.json,stop-requested}, the ask agent's working copy of an item's packet, its session id and the person's Stop marker, and <cache>/attention/login-ok.json, the last check-login success; rebuildable, never ledger truth (the conversation's record is the ledger's workspace transcript)",
    "ask._drop_cache": "XDG cache: unlinks <cache>/workspace/<item-id>/stop-requested, the person's Stop marker, once a turn has read it or before a turn starts; never ledger truth",
    # Humane UI lane 5 (S-140): the summary verb's cache files.
    "summarise._write_cache": "XDG cache: <cache>/summaries/pending/<kind>/<sha256>.json, a summary written while the ledger is STOPPED (summarise.save moves it into the ledger under the lock and removes it), and <cache>/summaries/journal.jsonl, one row per model call with its cost; never ledger truth (the saved summary is the ledger's summaries/<kind>/<sha256>.json)",
    "summarise._drop_cache": "XDG cache: unlinks <cache>/summaries/pending/<kind>/<sha256>.json once summarise.save has committed it into the ledger; never ledger truth",
    # Parity plan 6C (Windows cancel): the stop files of `ask` and `summarise`.
    "stop_request._write_stop": "runtime root (XDG_RUNTIME_DIR/self-learn, else the XDG cache root): stop-requests/<pid>-<creation>.{stop,watch}, a Windows request that the running ask or summarise with that process id stop, and the marker saying that process is watching for one; never ledger truth",
    "stop_request._drop_stop": "runtime root (XDG_RUNTIME_DIR/self-learn, else the XDG cache root): unlinks stop-requests/<pid>-<creation>.{stop,watch} when the watched command ends, or a stale one named for a process that no longer runs under that creation time; never ledger truth",
    "workspace._keep_pending": "XDG cache: <cache>/workspace/<item-id>/pending.jsonl, workspace rows kept while the ledger is STOPPED; workspace.append seals them into the ledger under the lock and removes the file",
    # Attention round, answers lane (design r2 §3.4.7, §4.4): approved
    # work's cache files. The approval and its outcome are ledger rows
    # (choices.jsonl, outcomes.jsonl, under the lock); these only say which
    # terminal was launched and which session claimed it, and a lost cache
    # only allows a second claim.
    "attention_answers._write_brief": "XDG cache: <cache>/attention/runs/<id>/brief.md, the filled-in RUN_BRIEF a launched session reads; never ledger truth",
    "attention_answers._write_run_record": "XDG cache: <cache>/attention/runs/<id>.json {unit, at}, which systemd unit a launch started; never ledger truth",
    "attention_answers._write_claim": "XDG cache: <cache>/attention/claims/<id>.json {session, at}, the carrying-out session's 2-hour claim; never ledger truth",
    "attention_answers._clear_claim": "XDG cache: removes <cache>/attention/claims/<id>.json once its work is done; never ledger truth",
    # Follow-ups 2 (S-129): "Stop it" marks the launch stopped.
    "attention_answers._mark_run_stopped": "XDG cache: rewrites <cache>/attention/runs/<id>.json with stopped_at after `attention stop` closed the launched unit; never ledger truth",
    "attention_answers._write_held_approval": "XDG cache: <cache>/attention/held-approvals/<id>.json, a broken.stopped approval clicked while the ledger is STOPPED; `done` commits it under the lock once the intent is cleared",
    "attention_answers._clear_held_approval": "XDG cache: removes a held approval once `done` committed it; never ledger truth",
    # S-190: the inbox's Windows terminal launch. Every file is
    # under <cache>/attention/, rewritten or ignored when lost, never ledger
    # truth -- the Windows forms of the run record and the claim above, and
    # one launch attempt's handshake files (description, two reports, go,
    # cancel) beside them.
    "attention_windows.write_run_record": "XDG cache: <cache>/attention/runs/<id>.json {unit, at, job, holder, session, terminal, ledger, windows_session}, which job a Windows launch made and who is in it; never ledger truth",
    "attention_windows.write_claim": "XDG cache: <cache>/attention/claims/<id>.json {session, at, unit, job}, the Windows claim and the launch it was made in; never ledger truth",
    "attention_windows._write_file": "XDG cache: <cache>/attention/runs/<id>/{launch,first,second,go,cancel}-<nonce>[.json], one launch attempt's handshake files between attention run and the session holder; never ledger truth",
    "attention_windows._remove": "XDG cache: unlinks one launch attempt's handshake file under <cache>/attention/runs/<id>/ once the attempt is recorded or abandoned; never ledger truth",
    "attention_windows._drop_run_record": "XDG cache: unlinks <cache>/attention/runs/<id>.json when it is still the record of a launch that started nothing; never ledger truth",
    "attention_windows._clear_claim": "XDG cache: unlinks <cache>/attention/claims/<id>.json when it is the claim made in the stopped launch; never ledger truth",
    # S-66 / 13 §7.4 (O-2a): `hook_activation._write_claude_runtime` had
    # an entry here through the build and fold r1 (its raw writes sat
    # OUTSIDE `verbs.hook_activate`/`hook_deactivate`'s ledger lock).
    # Fold r1, D-b moved both callers' writes INSIDE `_ledger_write`, and
    # this file's own walker (below) independently confirmed the
    # function is now lock-REACHABLE from both entrypoints (fold r2
    # gate's own dump: `verbs.hook_activate @L… -> hook_activation.
    # activate -> hook_activation._write_claude_runtime -> Path.unlink`)
    # -- so the entry was removed rather than left stale, and no
    # replacement is needed (N5, fold r2 nit).
}


# ---------------------------------------------------------------- the parser


def _dotted(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


class _Collector(ast.NodeVisitor):
    """Every ``def`` in one module, qualified ``module.Class.func``."""

    def __init__(self, module: str) -> None:
        self.module, self._stack, self.funcs = module, [], {}

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._stack.append(node.name)
        self.generic_visit(node)
        self._stack.pop()

    def _fn(self, node) -> None:
        self.funcs[".".join([self.module, *self._stack, node.name])] = node
        self._stack.append(node.name)
        self.generic_visit(node)
        self._stack.pop()

    visit_FunctionDef = _fn
    visit_AsyncFunctionDef = _fn


def _primitive(call: ast.Call) -> str | None:
    """The mutating primitive this call IS, or None."""
    func = call.func
    if not isinstance(func, ast.Attribute):
        # Fold r1, Finding 4 (nit, pre-existing shape -- not new with
        # fsops): this whole function only ever recognizes the ATTRIBUTE
        # call form (`fsops.atomic_write(...)`, `os.replace(...)`).
        # A future site written `from .primitives.fsops import
        # atomic_write` and called bare as `atomic_write(path, ...)` is
        # an `ast.Name` here and would be invisible to this walker, same
        # as a hypothetical bare `replace(...)` always would be -- keep
        # importing fsops as `from .primitives import fsops` and calling
        # `fsops.atomic_write`/`fsops.private_write` (the form every
        # current call site uses), not the direct-name-import form.
        return None
    if func.attr in _FS_PRIMITIVES:
        return f"Path.{func.attr}"
    if func.attr == "move" and _dotted(func) == "shutil.move":
        return "shutil.move"
    if func.attr == "replace" and isinstance(func.value, ast.Name):
        if func.value.id == "os":
            return "os.replace"
        return None
    # Sprint 2 M-I (fsops): `primitives/fsops.py` lives in a subpackage
    # this walker's own `SRC.glob("*.py")` never parses (non-recursive,
    # by design -- module resolution below is per-top-level-file), so a
    # migrated call like `fsops.atomic_write(path, ...)` would otherwise
    # be COMPLETELY INVISIBLE: `_resolve()` cannot follow it either (the
    # `from .primitives import fsops` import is not in `MODULES`, same
    # as every OTHER primitives.* submodule already in use). Measured
    # before this line existed: a probe migrating `Record.write` onto a
    # stub `fsops.atomic_write` made `test_the_analysis_actually_sees_
    # the_code` fail outright ("records.Record.write is not seen as a
    # repo mutation") -- silent loss of the very enforcement this file
    # exists for, not a new NOT_REPO_TRUTH case (the write is still real
    # repo truth; the walker just went blind to it). This is the same
    # kind of fixed-name recognition `os.replace`/`shutil.move` above
    # already get, extended to the two names that are now a drop-in
    # replacement for the `Path.write_text` + `os.replace` couplet
    # everywhere in this tree -- never a resolve-through-the-subpackage
    # fix, since that would need `MODULES`/`_resolve` to understand
    # dotted submodule imports generally, far more surface than this
    # migration needs.
    if func.attr in ("atomic_write", "private_write", "replace_staged", "open_for_mode", "finish_mode") and _dotted(func) == f"fsops.{func.attr}":
        return f"fsops.{func.attr}"
    if func.attr in ("create", "replace_staged", "remove", "remove_junction_to") and _dotted(func) == f"links.{func.attr}":
        return f"links.{func.attr}"
    return None


def _record_write(func: ast.Attribute) -> bool:
    """``x.write(...)`` where x is not an obvious byte stream."""
    recv = func.value
    name = recv.id if isinstance(recv, ast.Name) else getattr(recv, "attr", None)
    return name not in _STREAMS


def _git_primitive(call: ast.Call) -> str | None:
    """``_git(repo, "<mutating subcmd>", …)`` — either module's ``_git``;
    ``_git_mv(repo, src, dest)`` (M-G: ``ledger_ops``'s replacement for
    ``_git_ok(repo, "mv", …)``) — always ``git mv``, no constant
    subcommand argument to read since the function's NAME is the one
    operation it ever performs."""
    func = call.func
    name = (
        func.attr
        if isinstance(func, ast.Attribute)
        else func.id if isinstance(func, ast.Name) else None
    )
    if name == "_git_mv":
        return "git mv"
    if name not in ("_git", "_git_ok"):
        return None
    if len(call.args) >= 2 and isinstance(call.args[1], ast.Constant):
        if call.args[1].value in _GIT_MUTATING:
            return f"git {call.args[1].value}"
    return None


def _is_lock(expr: ast.expr) -> bool:
    """Does this expression subtree open the critical section? (Walks the
    whole subtree so ``lock = commit_lock(r) if r else nullcontext()`` —
    ``verbs._host_phase``'s real shape — counts.)"""
    for node in ast.walk(expr):
        if isinstance(node, ast.Call):
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else func.id if isinstance(func, ast.Name) else None
            )
            if name in _LOCKS:
                return True
    return False


def _is_append_open(call: ast.Call) -> bool:
    """``open(path, "a"/"a+"/…)`` or ``path.open("a"/"a+"/…)`` — checked
    positionally (``args[1]``) AND by the ``mode=`` keyword, so neither
    calling convention dodges it. Any mode string CONTAINING ``"a"``
    counts (``"a"``, ``"a+"``, ``"ab"``, ``"a+b"``): all of them append,
    which is the property this leaf cares about."""
    func = call.func
    is_open_call = (isinstance(func, ast.Name) and func.id == "open") or (
        isinstance(func, ast.Attribute) and func.attr == "open"
    )
    if not is_open_call:
        return False
    mode_arg = call.args[1] if len(call.args) >= 2 else None
    if mode_arg is None:
        for kw in call.keywords:
            if kw.arg == "mode":
                mode_arg = kw.value
                break
    return (
        isinstance(mode_arg, ast.Constant)
        and isinstance(mode_arg.value, str)
        and "a" in mode_arg.value
    )


def _append_mutation_calls(node) -> set[int]:
    """``id()`` of every mutating Call inside a ``with`` block that opened
    its bound name via :func:`_is_append_open` — the P7 leaf (M-M): an
    append-mode append is a tracked-or-cache mutation regardless of
    whether the receiver's bare NAME sits in :data:`_STREAMS` (``out``,
    ``fh``, …), which is precisely the gap that made ``telemetry.flush``'s
    tracked-plane append invisible before M-M.

    Three call SHAPES on the bound name all count (fold r1 NIT n-2: a
    ``.write``-only leaf dodges every one of these on the SAME
    append-opened stream):

    - ``<name>.write(...)`` / ``<name>.writelines(...)`` — the receiver-
      attribute shape ``.write`` already covered;
    - ``print(..., file=<name>)`` — the builtin, matched only by its
      ``file=`` keyword (never ``stdout=``/other keywords, which is
      exactly what keeps ``subprocess.Popen(..., stdout=out)`` — worker.py
      ``_spawn_window`` / miner.py ``_spawn_run``'s real shape — unflagged:
      neither passes ``out`` to ``print`` at all);
    - ``json.dump(obj, <name>)`` / ``json.dump(obj, fp=<name>)`` — checked
      by dotted ``json.dump`` specifically, positional OR ``fp=`` keyword.

    Keyed on ``id(call)`` (the SAME ast.Call objects are walked again in
    :meth:`_Analysis.mutations`, since the tree is parsed once and
    re-walked, never re-parsed) rather than line number, so two calls
    sharing one physical line can never be confused for each other."""
    hits: set[int] = set()
    for stmt in ast.walk(node):
        if not isinstance(stmt, ast.With):
            continue
        names = {
            item.optional_vars.id
            for item in stmt.items
            if isinstance(item.context_expr, ast.Call)
            and _is_append_open(item.context_expr)
            and isinstance(item.optional_vars, ast.Name)
        }
        if not names:
            continue
        for body_stmt in stmt.body:
            for inner in ast.walk(body_stmt):
                if not isinstance(inner, ast.Call):
                    continue
                func = inner.func
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr in ("write", "writelines")
                    and isinstance(func.value, ast.Name)
                    and func.value.id in names
                ):
                    hits.add(id(inner))
                elif isinstance(func, ast.Name) and func.id == "print":
                    if any(
                        kw.arg == "file"
                        and isinstance(kw.value, ast.Name)
                        and kw.value.id in names
                        for kw in inner.keywords
                    ):
                        hits.add(id(inner))
                elif (
                    isinstance(func, ast.Attribute)
                    and func.attr == "dump"
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "json"
                ):
                    target = inner.args[1] if len(inner.args) >= 2 else None
                    if target is None:
                        target = next(
                            (kw.value for kw in inner.keywords if kw.arg == "fp"),
                            None,
                        )
                    if isinstance(target, ast.Name) and target.id in names:
                        hits.add(id(inner))
    return hits


class _Analysis:
    """The whole package, parsed once from injectable source roots."""

    def __init__(self, roots: tuple[Path, ...] | Path = SOURCE_ROOTS) -> None:
        self.funcs: dict[str, ast.AST] = {}
        self.aliases: dict[str, dict[str, str]] = {}
        self.imported: dict[str, dict[str, str]] = {}
        if isinstance(roots, Path):
            roots = (roots,)
        module_root = roots[-1]
        known_modules = {
            path.relative_to(module_root).with_suffix("").as_posix()
            for source_root in roots
            for path in source_root.glob("*.py")
        }
        for source_root in roots:
            for path in sorted(source_root.glob("*.py")):
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                module = path.relative_to(module_root).with_suffix("").as_posix()
                collector = _Collector(module)
                collector.visit(tree)
                self.funcs.update(collector.funcs)
                # `from . import gitops` → module alias; `from .compilers
                # import compile_reference` → a bare NAME that must still
                # resolve to compilers.compile_reference (teach and verbs call
                # create_record / compile_reference exactly that way, and the
                # planted-violation test proves the analysis would be blind
                # without this).
                alias: dict[str, str] = {}
                imported: dict[str, str] = {}
                for node in ast.walk(tree):
                    if not isinstance(node, ast.ImportFrom) or (node.level or 0) < 1:
                        continue
                    package = module.split("/")[:-1]
                    base = package[:len(package) - (node.level - 1)]
                    imported_module = "/".join(
                        base + (node.module.split(".") if node.module else [])
                    )
                    for name in node.names:
                        if node.module is None:
                            target = "/".join([*base, name.name])
                            if target in known_modules:
                                alias[name.asname or name.name] = target
                        elif imported_module in known_modules:
                            imported[name.asname or name.name] = (
                                f"{imported_module}.{name.name}"
                            )
                self.aliases[module] = alias
                self.imported[module] = imported
        self._guarded = {q: self._guarded_lines(n) for q, n in self.funcs.items()}
        self._appends = {q: _append_mutation_calls(n) for q, n in self.funcs.items()}

    # -- guarding

    @staticmethod
    def _guarded_lines(node) -> set[int]:
        """Line numbers lexically inside a lock-opening ``with`` block.

        A ``with`` whose context manager is a NAME gets resolved through
        the assignments in the same function, so the nullcontext-or-lock
        shape is not a blind spot."""
        lock_names = {
            target.id
            for stmt in ast.walk(node)
            if isinstance(stmt, ast.Assign) and _is_lock(stmt.value)
            for target in stmt.targets
            if isinstance(target, ast.Name)
        }
        guarded: set[int] = set()
        for stmt in ast.walk(node):
            if not isinstance(stmt, ast.With):
                continue
            opens = any(
                _is_lock(item.context_expr)
                or (
                    isinstance(item.context_expr, ast.Name)
                    and item.context_expr.id in lock_names
                )
                for item in stmt.items
            )
            if not opens:
                continue
            for body_stmt in stmt.body:
                for inner in ast.walk(body_stmt):
                    if hasattr(inner, "lineno"):
                        guarded.add(inner.lineno)
        return guarded

    def _module(self, qual: str) -> str:
        return qual.split(".")[0]

    def _resolve(self, call: ast.Call, qual: str) -> list[str]:
        """The package function(s) a call may reach — resolved precisely
        (same-module ``Name``, or ``<imported module>.<func>``). Method
        calls on arbitrary receivers resolve to nothing: guessing there
        turns ``buf.write`` into ``Record.write`` and the whole analysis
        into noise."""
        module = self._module(qual)
        func = call.func
        if isinstance(func, ast.Name):
            for target in (
                f"{module}.{func.id}",  # same module
                self.imported[module].get(func.id),  # from .x import f
            ):
                if target and target in self.funcs:
                    return [target]
            return []
        if isinstance(func, ast.Attribute):
            if isinstance(func.value, ast.Name):
                alias = self.aliases[module].get(func.value.id)
                if alias:
                    target = f"{alias}.{func.attr}"
                    return [target] if target in self.funcs else []
            if func.attr == "write" and _record_write(func):
                # `record.write(path)` — the ONE method call resolved on a
                # bare receiver, because Record.write IS a ledger mutation
                # and every resolution verb reaches the ledger through it.
                # Resolving it as a call EDGE (rather than treating it as an
                # opaque primitive) is what gives records.Record.write real
                # callers — otherwise it reads as an entrypoint that mutates
                # with no lock, i.e. a false alarm on the most-called
                # mutator in the package.
                return ["records.Record.write"]
        return []

    def mutations(self, qual: str, requires: set[str]) -> list[tuple[int, str]]:
        """Every repo-mutating call site in *qual*: (lineno, what)."""
        node = self.funcs[qual]
        if qual in NOT_REPO_TRUTH:
            return []
        found: list[tuple[int, str]] = []
        appends = self._appends[qual]
        for call in [n for n in ast.walk(node) if isinstance(n, ast.Call)]:
            what = _primitive(call) or _git_primitive(call)
            if what is None and id(call) in appends:
                what = "open(a+) append"
            if what is None:
                targets = [
                    t
                    for t in self._resolve(call, qual)
                    if t in requires and t != qual
                ]
                if not targets:
                    continue
                what = targets[0]
            found.append((call.lineno, what))
        return found

    def unguarded(self, qual: str, requires: set[str]) -> list[tuple[int, str]]:
        guarded = self._guarded[qual]
        return [m for m in self.mutations(qual, requires) if m[0] not in guarded]

    def requires_lock(self) -> dict[str, tuple[int, str]]:
        """Fixpoint: functions carrying an UNDISCHARGED lock obligation,
        mapped to the first unguarded mutation that creates it."""
        requires: dict[str, tuple[int, str]] = {}
        changed = True
        while changed:
            changed = False
            for qual in self.funcs:
                hits = self.unguarded(qual, set(requires))
                if hits and qual not in requires:
                    requires[qual] = sorted(hits)[0]
                    changed = True
        return requires

    def callers(self) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {q: set() for q in self.funcs}
        for qual, node in self.funcs.items():
            for call in [n for n in ast.walk(node) if isinstance(n, ast.Call)]:
                for target in self._resolve(call, qual):
                    if target != qual:
                        out[target].add(qual)
        return out


@pytest.fixture(scope="module")
def analysis() -> _Analysis:
    return _Analysis()


# ================================================================ the check


@pytest.fixture(scope="module")
def lock_requirements(analysis):
    # Compute this for the unmodified package. The installer test removes
    # exemptions only while querying individual sites with mutations().
    return analysis.requires_lock()


def test_skill_installation_mutators_require_the_host_lock(analysis, lock_requirements):
    for function, operations in (
        ("skill_writer._place_link", {"links.create", "links.replace_staged", "links.remove"}),
        ("skill_writer._drop_link", {"links.remove"}),
    ):
        assert function in lock_requirements
        assert operations <= {name for _, name in analysis.mutations(function, set())}


def test_the_installer_exemptions_each_cover_a_real_write(analysis, lock_requirements, monkeypatch):
    """Red control for the installer's NOT_REPO_TRUTH entries: without its
    entry, each writer carries exactly the lock obligations listed (the
    operation and how many call sites), so each entry is load-bearing, says
    why, and covers no write it does not name."""
    expected = {
        "install_windows._write_manifest": ["fsops.atomic_write"],
        "install_windows._unlink_owned": ["Path.unlink"],
        "install_windows._place_link": ["links.create", "Path.rename", "Path.unlink"],
        "install_windows._drop_link": ["links.remove_junction_to"],
        "install_windows._write_file_like": ["Path.rename"],
        "install_windows._replace_once": ["os.replace"],
    }
    assert sorted(k for k in NOT_REPO_TRUTH if k.startswith("install_windows.")) == sorted(expected)
    required = set(lock_requirements)
    for function, operations in expected.items():
        assert analysis.mutations(function, required) == []
        monkeypatch.delitem(NOT_REPO_TRUTH, function)
        found = sorted(name for _, name in analysis.mutations(function, required))
        assert found == sorted(operations), (function, found)


class TestNoMutationPrecedesItsLock:
    def test_no_entrypoint_reaches_a_mutation_without_a_lock(self, analysis, lock_requirements):
        """THE test. A "root" is a function no other package function
        calls — an entrypoint, derived, not declared. If a root carries an
        undischarged lock obligation, there is a path from a program
        entrypoint to a repo mutation with no ``commit_lock`` anywhere on
        it. That is the bug, and it is the same bug in ``hosts.host_add``,
        in ``verbs.recompile``'s reference path and in the miner's fold —
        which is the point of asserting the graph property instead of the
        three sites."""
        requires = lock_requirements
        callers = analysis.callers()
        roots = [q for q in analysis.funcs if not callers[q]]
        violations = []
        for root in sorted(roots):
            if root not in requires:
                continue
            chain, cursor = [], root
            # walk down to the primitive so the failure names the whole path
            for _ in range(20):
                line, what = requires[cursor]
                chain.append(f"{cursor} @L{line} → {what}")
                if what not in requires:
                    break
                cursor = what
            violations.append("\n    ".join(chain))
        assert not violations, (
            "THE INVARIANT IS BROKEN — a mutation is reachable from an "
            "entrypoint with no commit_lock on the path.\n\n"
            "The lock must open BEFORE the first filesystem/git mutation of "
            "a repo and stay held through that repo's commit: a racing "
            "`pull --rebase --autostash` in that window stashes the staged "
            "work, the restore conflicts, and the pathspec commit lands the "
            "wreckage with `git status` clean and exit 0.\n\n"
            "Each chain below runs entrypoint → … → primitive:\n\n  "
            + "\n\n  ".join(violations)
            + "\n\nIf the function writes OUTSIDE every git repo (the XDG "
            "cache, the sentinel, ~/.claude), say so in NOT_REPO_TRUTH "
            "with the root it writes under."
        )

    def test_the_analysis_actually_sees_the_code(self, analysis, lock_requirements):
        """A structural check that silently parses nothing passes forever.
        Pin the shape it depends on: the modules are found, the known
        primitives are found, and the known locks are found."""
        assert len(analysis.funcs) > 200, len(analysis.funcs)
        assert {"verbs.route", "hosts.host_rebind", "miner._run_locked"} <= set(
            analysis.funcs
        )
        overseer_modules = {
            path.relative_to(SRC).with_suffix("").as_posix()
            for path in (SRC / "overseer").glob("*.py")
        }
        assert overseer_modules <= set(analysis.aliases), (
            "every nested overseer module needs its own alias table"
        )
        assert overseer_modules <= set(analysis.imported), (
            "every nested overseer module needs its own imported-name table"
        )
        assert {"overseer/cli.add_parser", "cli._build_parser"} <= set(analysis.funcs)
        assert analysis.aliases["overseer/cli"]["runner"] == "overseer/run"
        assert analysis._resolve(
            ast.parse("runner.run(None)").body[0].value, "overseer/cli"  # type: ignore[attr-defined]
        ) == ["overseer/run.run"]
        requires = lock_requirements
        # the leaves REALLY are classified as needing a lock — if these
        # ever come out clean, the primitive detector has gone blind and
        # every assertion above it is vacuous
        for leaf in ("records.Record.write", "hosts.save_hosts", "gitops.stage"):
            assert leaf in requires, f"{leaf} is not seen as a repo mutation"
        # and the guard detector really sees a lock
        assert "verbs.route" not in requires, (
            "verbs.route reads as unguarded — the lock detector is broken, "
            "which would make the main test vacuous"
        )
        # P7 / M-M positive witness: `flush`'s tracked-plane append (the
        # NEW `open(a+).write` leaf) is only invisible-as-a-violation
        # because it sits inside `commit_lock` — moving that lock back
        # (the build report's inverse-edit proof) turns this line red and
        # reddens `test_no_entrypoint_reaches_a_mutation_without_a_lock`
        # right alongside it.
        assert "telemetry.flush" not in requires, (
            "telemetry.flush's tracked-plane append reads as unguarded — "
            "the M-M commit_lock around Phase 2 came out or moved"
        )

    def test_nested_same_basename_write_is_not_hidden(self, tmp_path):
        """A nested ``cli.py`` must not overwrite root ``cli.py`` analysis."""
        (tmp_path / "overseer").mkdir()
        (tmp_path / "cli.py").write_text(
            "def _build_parser():\n    return None\n", encoding="utf-8"
        )
        (tmp_path / "overseer" / "cli.py").write_text(
            "from pathlib import Path\n\n"
            "def _build_parser():\n"
            "    Path('unlocked').write_text('write')\n",
            encoding="utf-8",
        )
        synthetic = _Analysis((tmp_path / "overseer", tmp_path))
        nested = synthetic.requires_lock().get("overseer/cli._build_parser")
        assert nested is not None
        assert nested[1] == "Path.write_text"

    def test_the_exemption_list_cannot_rot(self, analysis):
        """Every NOT_REPO_TRUTH entry must still name a real function.
        A stale entry (renamed/deleted function) is a hole that widens in
        silence — the exemption stops matching what it exempted, but keeps
        looking like a considered decision."""
        stale = sorted(set(NOT_REPO_TRUTH) - set(analysis.funcs))
        assert not stale, (
            f"NOT_REPO_TRUTH names functions that no longer exist: {stale}"
        )

    def test_it_catches_a_planted_violation(self, tmp_path):
        """Each independent function mutates before locking. Parse the
        package once and require every one of the eight distinct callers
        to be flagged, including all four telemetry append forms."""
        import shutil

        sandbox = tmp_path / "src" / "self_learn"
        shutil.copytree(SRC, sandbox)
        snippets = [
            # the four files round 7 found — each one's real shape
            ("hosts", "    save_hosts(home, hosts)\n    with gitops.commit_lock(home):\n        gitops.commit(home, 'm', paths=[])\n"),
            ("verbs", "    compile_reference(a, b)\n    with gitops.commit_lock(home):\n        gitops.commit(home, 'm', paths=[])\n"),
            ("miner", "    _write_lesson(home, p, r)\n    with gitops.commit_lock(home):\n        gitops.commit(home, 'm', paths=[])\n"),
            ("teach", "    create_record(home, record)\n    with gitops.commit_lock(home):\n        gitops.commit(home, 'm', paths=[])\n"),
            # P7 widening (M-M): the new open(a+) append leaf's own bug
            # class — an append BEFORE the lock, exactly the shape moving
            # M-M's lock back would recreate in `flush` itself.
            ("telemetry", "    with open(home / 'x.jsonl', 'a+') as out:\n        out.write('x')\n    with gitops.commit_lock(home):\n        gitops.commit(home, 'm', paths=[])\n"),
            # fold r1 NIT n-2: the SAME bug class through the three call
            # shapes a `.write`-only leaf would dodge — one planted case
            # per shape, each a positive control that the widened leaf
            # actually fires on it (not just on `.write`).
            ("telemetry", "    with open(home / 'x.jsonl', 'a+') as out:\n        out.writelines(['x'])\n    with gitops.commit_lock(home):\n        gitops.commit(home, 'm', paths=[])\n"),
            ("telemetry", "    with open(home / 'x.jsonl', 'a+') as out:\n        print('x', file=out)\n    with gitops.commit_lock(home):\n        gitops.commit(home, 'm', paths=[])\n"),
            ("telemetry", "    with open(home / 'x.jsonl', 'a+') as out:\n        json.dump({'a': 1}, out)\n    with gitops.commit_lock(home):\n        gitops.commit(home, 'm', paths=[])\n"),
        ]
        planted = set()
        for index, (module, snippet) in enumerate(snippets):
            name = f"_planted_violation_{index}"
            planted.add(f"{module}.{name}")
            with (sandbox / f"{module}.py").open("a", encoding="utf-8") as out:
                out.write(f"\n\ndef {name}(home):\n{snippet}")
        requires = _Analysis(sandbox).requires_lock()
        missing = planted.difference(requires)
        assert not missing, f"missed unlocked writes: {sorted(missing)}"


# ====================================== the runtime half: every _cmd_*, live


def _cmd_functions() -> list[str]:
    """Every dispatch surface in cli.py, BY INTROSPECTION. A hardcoded
    list is exactly the failure this round exists to fix: ``_cmd_host``
    was the surface the last round's list did not have."""
    return sorted(
        name
        for name, obj in vars(cli).items()
        if name.startswith("_cmd_") and inspect.isfunction(obj)
    )


#: cli.py's own map from a `_cmd_*` to the argv(s) that reach it. Derived
#: names, hand-written argv — the ENUMERATION is what must not be hand-
#: written (a missed surface is the bug); the arguments cannot be guessed.
#: :func:`test_every_cmd_surface_is_covered` fails when a new `_cmd_*`
#: appears without an entry here, so the two cannot drift.
#:
#: A surface may carry SEVERAL argvs — `host` earns three: `rebind` is the
#: one that was probed into a traceback plus a staged bucket-wide rename,
#: and a single argv per surface would have driven only `add`. One argv per
#: dispatch function is the same too-coarse granularity that let this class
#: hide in the first place.
_ARGV_FOR = {
    "_cmd_title": [
        ["title", "rename", "lrn-eeee0001", "--expected-revision", "0", "--", "Keep the original recording"],
        ["title", "backfill", "--dry-run"],
    ],
    "_cmd_bucket": [["bucket", "prune", "--dry-run"]],  # U-verbs Phase 2:
    # --dry-run so this held-lock probe never depends on there being an
    # actual empty bucket to remove in the fixture.
    "_cmd_canary": None,  # writes canaries.json (cache-local), not the ledger
    "_cmd_case": [["case", "record", "{stage}", "--actor", "human"]],  # U2
    # S-109: `revoke` reaches the lock before it reads the store.
    "_cmd_grant": [["grant", "revoke", "grant-0000aaaa"]],
    "_cmd_statement": [
        ["statement", "add", "--verbatim", "held-lock statement",
         "--ref", "transcript:heldlock#L1", "--recorded-by", "human"],
    ],  # U2
    "_cmd_user_model": [
        ["user-model", "add", "--container", "A", "--title", "held lock title",
         "--because", "held lock because", "--source", "own-words",
         "--by", "human", "--ref", "stmt-11112222"],
        # S-277: the fixture model holds both, and an agent's shell is not what is asked about here.
        # The test itself checks that these get as far as the lock.
        ["user-model", "place", "{conclusion}", "--under", "{principle}"],
        ["user-model", "take-off", "{conclusion}", "--under", "{principle}"],
        # Whether the finding is there is looked at under the lock too, so it need not be.
        ["user-model", "put-away", "find-00000000"],
    ],  # U2
    # The transcripts folder is empty here, so nothing asks a model.
    "_cmd_occasions": [["occasions", "status"], ["occasions", "read"]],
    "_cmd_config": [
        # U-settings Phase 2: `get` never mutates (ungated, like `doctor`);
        # `set`/`unset` ARE ledger-mutating and must take the lock -- the
        # bool value is "1" (the registry's own env-rung spelling,
        # `_parse_env_value`'s vocabulary, NOT config.yaml's "true"/
        # "false" -- `config set` parses argv strings with that same
        # function).
        ["config", "get"],
        ["config", "set", "worker.no_notify", "1"],
        ["config", "unset", "worker.no_notify"],
    ],
    "_cmd_config_get": None,  # driven through _cmd_config
    "_cmd_config_inner": None,  # driven through _cmd_config
    "_cmd_config_set": None,  # driven through _cmd_config
    "_cmd_config_unset": None,  # driven through _cmd_config
    "_cmd_doctor": [["doctor", "invocation"]],
    "_cmd_doctor_settings": None,  # driven through _cmd_doctor (U-settings
    # Phase 1's `doctor settings` verb) -- same precedent as
    # `_cmd_host_inner` below: a read-only helper, never a direct
    # dispatch target, and (like `_cmd_doctor` itself) never touches the
    # ledger's commit_lock at all.
    "_cmd_doctor_premises": None,  # driven through _cmd_doctor (S-104's
    # `doctor premises`): reads the sweep's cache and the ledger, writes
    # nothing, never touches the ledger's commit_lock.
    "_cmd_notice": None,  # S-106's `notice list|done`: reads and
    # marks the cache's project notices only; never the ledger, never its
    # commit_lock.
    "_cmd_premises": None,  # S-104's `premises check`: a read verb --
    # it runs the probes and prints; it writes nothing at all, not even the
    # sweep's cache, and never touches the ledger's commit_lock.
    "_cmd_doctor_miner": None,  # driven through _cmd_doctor (new miner R2
    # fix round 4's `doctor miner` verb): reads the cache's waiting
    # answers only, never the ledger, never its commit_lock.
    "_cmd_followup": [["followup", "done", "lrn-eeee0001"]],
    "_cmd_host": [
        ["host", "add", "{host}"],
        ["host", "rebind", "{project_slug}", "{host2}"],
        ["host", "remove", "{host}"],
        # S-103: the fixture registers the host both ways, so the
        # registration is named; without it the command refuses before the
        # lock and this case would pass vacuously.
        ["host", "set-mode", "{host}", "plain", "--project"],
    ],
    "_cmd_host_inner": None,  # driven through _cmd_host
    "_cmd_hook": [
        ["hook", "activate", "lrn-eeee0001"],
        ["hook", "deactivate", "lrn-eeee0001"],
    ],
    "_cmd_import": [["import", "--backlog", "{empty}"]],
    "_cmd_init": [["init"]],
    "_cmd_link": [["link", "contradicts", "lrn-eeee0001", "lrn-eeee0002"]],
    "_cmd_list": [["list"]],
    "_cmd_mine": [["mine", "status"]],
    # S-155: both write only the XDG cache (tasks.json, a run folder) and the
    # znote tracker, never the ledger; `mine tasks` only reads.
    "_cmd_mine_tasks": None,
    # `mine kick` writes a request (or starts a detached run) in the cache
    # only, never the ledger.
    "_cmd_mine_kick": None,
    "_cmd_mine_backfill_tasks": None,
    "_cmd_proposal": [["proposal", "validate", "lrn-eeee0001"]],
    "_cmd_prune_memory": None,  # rewrites ~/.claude memory, not the ledger
    "_cmd_push": [["push"]],
    "_cmd_reconcile": [["reconcile"]],
    "_cmd_recompile": [["recompile"]],
    "_cmd_report": [["report"]],
    # S-209: a pure read; takes no lock, writes nothing.
    "_cmd_provenance_warm": [["provenance", "warm", "--json"]],
    "_cmd_read": [["read", "record", "--args", '{{"record_id": "lrn-eeee0001"}}']],  # braces doubled: filled by str.format
    "_cmd_batch": [["batch", "{sheet}"]],
    "_cmd_show": [["show", "lrn-eeee0001"]],
    "_cmd_serve": [["serve", "--max-ticks", "1"]],  # U-engine Phase 2:
    # `--max-ticks 1` bounds the scheduler loop to one tick so it fits
    # this held-lock harness (an unbounded `serve` would hang it). HP3:
    # `serve` never stages/commits/pushes the ledger itself, so one tick
    # against a HELD commit_lock must complete cleanly regardless --
    # this is a real, live exercise of that property, not a stub. Its
    # own fuller behaviour is covered by cli/tests/test_serve.py.
    "_cmd_sentinel": [["sentinel", "hold"]],
    "_cmd_status": [["status"]],
    "_cmd_status_fast": [["status", "--fast"]],
    "_cmd_steward": [["steward", "run"]],
    "_cmd_telemetry": [["telemetry", "flush"]],
    "_cmd_telemetry_read_observed": None,  # U-readref: spools via
    # `spool_quiet` (cache-only spool write), never touches the ledger's
    # git repo or its commit lock — same reasoning as _cmd_canary.
    "_cmd_verb": [["reject", "lrn-eeee0001"]],
    "_cmd_worker": [["worker", "run"]],
}


def _cases() -> list:
    out = []
    for cmd in _cmd_functions():
        for argv in _ARGV_FOR.get(cmd) or [None]:
            out.append(pytest.param(cmd, argv, id=f"{cmd}:{' '.join(argv or ['-'])}"))
    return out


def test_every_cmd_surface_is_covered():
    """The introspected surfaces and the argv table must agree — this is
    what makes the live test below unable to quietly skip a new command."""
    missing = sorted(set(_cmd_functions()) - set(_ARGV_FOR))
    assert not missing, (
        f"new dispatch surface(s) with no argv in _ARGV_FOR: {missing} — "
        "add one (or None with a reason) so they are driven against a held "
        "lock like every other surface"
    )


class TestEveryCommandSurvivesAHeldLock:
    """Drive EVERY ``_cmd_*`` against a real second process holding the
    ledger's commit lock. Three properties, all of which ``host rebind``
    failed when probed (round 7 BLOCKER 1):

    1. a clean non-zero exit (or 0 — a read surface may legitimately not
       care), never a traceback;
    2. no stranded staged/uncommitted state left in the ledger;
    3. and (1) without any surface having been listed by hand.
    """

    @staticmethod
    def _holder(tmp_path, repo, monkeypatch):
        monkeypatch.setattr(gitops, "COMMIT_LOCK_TIMEOUT", 0.3)
        ready, release = tmp_path / "lk-ready", tmp_path / "lk-release"
        proc = subprocess.Popen(
            [
                sys.executable,
                "-c",
                textwrap.dedent(f"""
                    import sys, time
                    sys.path.insert(0, {CLI_SRC!r})
                    from pathlib import Path
                    from self_learn import gitops
                    with gitops.commit_lock(Path({str(repo)!r})):
                        Path({str(ready)!r}).touch()
                        deadline = time.monotonic() + 60
                        while (not Path({str(release)!r}).exists()
                               and time.monotonic() < deadline):
                            time.sleep(0.01)
                """),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        deadline = __import__("time").monotonic() + 30
        while not ready.exists() and __import__("time").monotonic() < deadline:
            __import__("time").sleep(0.005)
        assert ready.exists(), "the lock holder never started"
        return proc, release

    @pytest.mark.parametrize("cmd, argv", _cases())
    def test_a_held_lock_is_a_clean_exit_and_strands_nothing(
        self, cmd, argv, tmp_path, monkeypatch, capsys
    ):
        if argv is None:
            pytest.skip(f"{cmd}: not a ledger-mutating surface")
        env = make_env(tmp_path)
        home = env.ledger
        monkeypatch.setenv("SELF_LEARN_HOME", str(home))
        monkeypatch.setenv("SELF_LEARN_MINER_AUTOKICK", "0")
        monkeypatch.setenv("SELF_LEARN_MINER", "0")
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        monkeypatch.setenv("SELF_LEARN_MEMORY_DIR", str(tmp_path / "memory"))
        (tmp_path / "empty").mkdir()
        # a SECOND real repo for `host rebind` to re-point at, plus the
        # project bucket that makes the rebind move a real tracked bucket
        # (the probed shape: a bucket-wide `git mv` before the lock)
        host2 = tmp_path / "host-repo-moved"
        init_repo(host2)
        (host2 / "CLAUDE.md").write_text("# moved\n", encoding="utf-8")
        commit_all(host2, "moved host seed")
        _no_model_on_path(tmp_path, monkeypatch)
        from self_learn.ledger_ops import create_record

        for rid in ("lrn-eeee0001", "lrn-eeee0002"):
            create_record(home, make_behavior_local(rid))
        # a real, TRACKED project bucket for `host rebind` to git-mv
        create_record(
            home,
            _project_record("lrn-eeee0003"),
            project_path=env.host,
        )
        if cmd == "_cmd_worker":
            # Exercise the rollback, otherwise the retirement notice exits before the lock.
            (home / "config.yaml").write_text("worker:\n  enabled: true\n", encoding="utf-8")
        if cmd == "_cmd_provenance_warm":
            monkeypatch.setenv("SELF_LEARN_TRANSCRIPT_ROOTS", str(tmp_path / "empty"))
        if cmd == "_cmd_config" and argv[:2] == ["config", "unset"]:
            # U-settings Phase 2: `config_unset`'s pre-lock idempotent
            # check (`config.settings_leaf` -> None when the key is
            # already absent) returns BEFORE ever opening `commit_lock`
            # -- against a fresh ledger with no config.yaml at all, this
            # case would pass vacuously, the same `_cmd_init`-class gap
            # the comment a few lines below names for a different
            # surface. Seed the key it is about to remove, committed, so
            # this case actually reaches the lock.
            (home / "config.yaml").write_text("worker:\n  no_notify: true\n", encoding="utf-8")
        ties = argv[:2] in (["user-model", "place"], ["user-model", "take-off"])
        entries = {"conclusion": "D", "principle": "F"} if ties else {}
        putting_away = argv[:2] == ["user-model", "put-away"]
        if putting_away:  # an agent's shell is refused before the lock
            from self_learn import settings

            monkeypatch.setattr(settings, "agent_caller", lambda: False)
        if ties:
            # An agent's shell is refused before the lock, and an unknown entry once under it, so the calls after it need both.
            from self_learn import settings, user_model

            monkeypatch.setattr(settings, "agent_caller", lambda: False)
            entries = {name: user_model.revise(home, lambda c, letter=letter: user_model.fresh_entry(
                c, letter, title=f"a {name}", because="seed", ref="x"), by="distiller", message="seed")["id"] for name, letter in entries.items()}
        commit_all_local(home)
        clean_before = git(home, "status", "--porcelain").stdout

        # U-verbs `_cmd_batch`: a minimal one-item sheet reusing this
        # fixture's own `lrn-eeee0001` — `batch` must survive a held lock
        # exactly like every single-verb surface (BAT4's sentinel-hold
        # discipline is orthogonal to this invariant; this only asserts
        # the commit_lock leg).
        sheet_path = tmp_path / "sheet.yaml"
        sheet_path.write_text(
            "version: 1\n"
            "items:\n"
            '  - {id: lrn-eeee0001, verb: reject, note: "held-lock invariant sheet"}\n',
            encoding="utf-8",
        )
        # U2 (S-65): `case record`'s stage-file input — the six-part
        # shape `cases.record` validates (this module's own contract;
        # 02-schema.md §3a.2 fixes the CASE FILE it produces, not this
        # input format). Content only needs to be valid enough to reach
        # the ledger lock; the held-lock probe never checks what landed.
        stage_path = tmp_path / "held-lock-stage.yaml"
        stage_path.write_text(
            "kind: resolution\n"
            "trigger: human\n"
            "outcome: reject\n"
            "records: [lrn-eeee0001]\n"
            "scope: user\n"
            "question: held-lock invariant probe\n"
            "evidence:\n"
            '  - {ref: "transcript:heldlock#L1", quote: "probe evidence"}\n'
            "decision:\n"
            "  because: held-lock invariant probe\n"
            "  confidence: settled\n",
            encoding="utf-8",
        )

        argv = [
            a.format(
                host=str(env.host),
                host2=str(host2),
                empty=str(tmp_path / "empty"),
                project_slug=str(env.host),
                sheet=str(sheet_path),
                stage=str(stage_path),
                **entries,
            )
            for a in argv
        ]
        if cmd == "_cmd_init":
            # Delta code gate: `make_env`'s ledger is already COMPLETE, so
            # `init_home` hit its `already_complete` early return and never
            # reached the lock — the case passed while asserting nothing.
            # (Proven by the reviewer: replacing the `with` body with a
            # raise still passed.) Remove one layout dir so step 6 — the
            # only init path that mutates a pre-existing repo — actually
            # runs under the invariant.
            import shutil

            shutil.rmtree(home / "telemetry", ignore_errors=True)
            # No commit here: an empty layout dir is untracked, so its
            # removal leaves `git status` byte-identical and the earlier
            # `clean_before` snapshot stays valid.

        holder, release = self._holder(tmp_path, home, monkeypatch)
        try:
            code = cli.main(argv)  # must not raise
        finally:
            release.touch()
            holder.wait(timeout=60)
        out = capsys.readouterr()

        assert "Traceback" not in out.err, (
            f"{cmd} ({argv}) died with a stack dump on a merely-held lock:\n"
            f"{out.err}"
        )
        assert isinstance(code, int)
        if cmd == "_cmd_worker":
            from self_learn import worker

            assert "worker run: failed" in out.out, out
            log = (worker.cache_dir(home) / "worker.log").read_text(encoding="utf-8")
            assert "could not take the ledger lock" in log
        if putting_away:  # it was the lock that stopped it, not the missing finding
            assert code == gitops.EXIT_GIT_FAILED and "lock" in out.err, out.err
        if ties:  # it was the lock that stopped it: the same call goes through without
            assert code == gitops.EXIT_GIT_FAILED and "lock" in out.err, out.err
            assert not (home / "user-challenges.jsonl").exists()
            assert cli.main(argv) == 0 and (home / "user-challenges.jsonl").exists()
            capsys.readouterr()
        assert code not in (gitops.EXIT_HALF_WRITTEN,) or "Repair:" in out.err, (
            f"{cmd} reported the half-written state without naming a repair"
        )
        # (2) Nothing STRANDED. "Stranded" is precisely: state that no
        # producer will ever commit — each pathspec-commits only its own
        # paths — so the first non-FF push's `pull --rebase --autostash`
        # destroys it. That is the documented corruption, and `host
        # rebind` walked right through it (probed: exit 1 + traceback,
        # ledger left holding a staged bucket-wide rename and a modified
        # hosts.yaml).
        #
        # The bar is "recoverable", not "byte-identical", and the
        # difference is load-bearing rather than a hedge: `worker run`'s
        # writes are made by the MODEL, in another process, which no lock
        # of ours can hold — its untracked proposal can outlive a refusal
        # no matter what this code does. So the property asserted is the
        # one that actually means "not lost": after the round-7 recovery
        # verb runs, the ledger is back exactly where it started. A staged
        # rename fails this (reconcile refuses to commit half a `git mv`,
        # by design) — which is what keeps this assertion sharp against
        # the very bug it was written for.
        from self_learn import reconcile as reconcile_mod

        dirty = git(home, "status", "--porcelain").stdout
        if dirty != clean_before:
            reconcile_mod.reconcile(home, no_push=True)
        after = git(home, "status", "--porcelain").stdout
        assert after == clean_before, (
            f"{cmd} ({argv}) left STRANDED uncommitted state behind after "
            "failing on a held lock, and `self-learn reconcile` could not "
            "heal it — no other producer will ever commit it, and the "
            "first non-FF push's `pull --rebase --autostash` destroys it. "
            f"This is the documented corruption, through {cmd}'s door.\n"
            f"  before:      {clean_before!r}\n"
            f"  after cmd:   {dirty!r}\n"
            f"  after heal:  {after!r}\n{out.err}"
        )


def _no_model_on_path(tmp_path: Path, monkeypatch) -> None:
    """A `claude` that writes nothing and exits 0 (U-cleanup-A: routed
    through `SdkBackend` -> `fake_claude.py`'s `shim_script` scenario with
    no `CLAUDE_SHIM_SCRIPT` set, which is exactly "no ops, exit 0" per
    that scenario's own default -- see `_scenario_shim_script`'s
    docstring in `fixtures/fake_claude.py`).

    Without it `worker run` (sdk by default post-`AG3`) has no
    `SELF_LEARN_SDK_CLI_PATH` and falls through to `_find_cli()`'s real,
    credentialed-binary resolution, which `_no_real_sdk_spawn_tripwire`
    hard-blocks — tests never touch the real anything (conftest holds
    that line for the home, the cache and the transcripts) — the model
    is the same rule, just enforced by a different tripwire than before
    this migration."""
    monkeypatch.setenv("SELF_LEARN_BACKEND_WORKER", "sdk")
    monkeypatch.setenv(
        "SELF_LEARN_SDK_CLI_PATH",
        str(Path(__file__).parent / "fixtures" / "fake_claude.py"),
    )
    monkeypatch.setenv("CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK", "1")
    monkeypatch.setenv("FAKE_CLAUDE_FORCE_SCENARIO", "shim_script")


def _project_record(rid: str):
    from support import make_knowledge

    return make_knowledge(record_id=rid)


def make_behavior_local(rid: str):
    from support import make_behavior

    return make_behavior(record_id=rid)


def commit_all_local(home: Path) -> None:
    from support import commit_all

    commit_all(home, "seed records")


def test_guarded_report_answer_waits_for_the_ledger_lock(tmp_path, monkeypatch, capsys):
    from test_attention_answers import _index, _report_question, _sudo_ask

    home = make_env(tmp_path).ledger
    monkeypatch.setenv("SELF_LEARN_HOME", str(home))
    _index(home, [_sudo_ask("q-held-report", [])])
    q = _report_question(home, "q-held-report")
    assert q["item_id"] and q["revision"] == 0
    argv = ["attention", "answer", q["item_id"], "--option", "opt-no",
            "--expected-revision", "0", "--question-version", q["question_version"],
            "--submission-token", "held-report-submit", "--json"]
    head = git(home, "rev-parse", "HEAD").stdout
    before = git(home, "status", "--porcelain").stdout
    holder, release = TestEveryCommandSurvivesAHeldLock._holder(tmp_path, home, monkeypatch)
    try:
        assert cli.main(argv) == gitops.EXIT_GIT_FAILED
        assert "lock" in capsys.readouterr().err
        assert git(home, "status", "--porcelain").stdout == before
        assert git(home, "rev-parse", "HEAD").stdout == head
    finally:
        release.touch()
        assert holder.wait() == 0
