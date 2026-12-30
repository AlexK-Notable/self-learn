# The background service

self-learn does its work at night without being asked. One long-lived
process, `self-learn serve`, is responsible for that. It wakes once a
minute, sees which jobs are due, and runs them one at a time in a fixed
order.

On Linux it runs as the `self-learn-host` systemd user service; on
Windows, as a Task Scheduler task. Without either, run `self-learn
serve` in a terminal.

Code: `plugins/self-learn/cli/src/self_learn/serve.py`, with
`_serve_windows.py` for Windows.

## The order of a night

| Order | Job | Uses a model |
|---|---|---|
| 1 | **Miner**, at about 03:30: reads the day's sessions and writes pending lessons | yes |
| 2 | Title comparison: notes a new lesson whose title closely matches a placed one | no |
| 3 | Registered projects: gives a folder that is registered both as the skills root and as a project one mode, the skills root's | no |
| 4 | **Premise check**: looks at whether the facts placed lessons rest on still hold | embeddings only |
| 5 | Maintenance: small daily repairs to what self-learn has placed | no |
| 6 | **User model**: reads what you typed and updates the model of how you decide | yes |
| 7 | **Occasions**: finds when placed lessons applied and whether they were followed | yes |
| 8 | **Steward**: decides every waiting lesson | yes |
| 9 | **Overseer**, from Sunday 04:15, once a week | yes |
| 10 | Titles: writes display titles, one at a time, at any time of day | yes |

The order is deliberate. The premise check and the user model run before
the steward so that the steward decides with that day's information. The
steward waits for the miner to finish, or for three hours after the
miner was due, whichever comes first.

## What happens when something goes wrong

- A job that was due while the machine was off runs at the next check
  after it comes back.
- A job that fails is tried again after two hours. One job's failure
  does not stop the others.
- A job that cannot run because the Claude login has expired is held,
  and you are told once in the inbox. It is retried every two hours and
  the hold does not count as a failed attempt.
- If the ledger was left half-way through a change, jobs that write to
  it stop before doing anything until that change is repaired.

## Picking up new code

The service runs straight from the checkout it was installed from.
Between jobs it notices when the code has changed and restarts itself on
the new code (`serve.restart_on_new_code`), so landing a change needs no
manual restart. Only a change to the service's unit file needs a reload
of the service manager.

## Seeing what it did

`self-learn mine status` shows the miner's recent runs. The web UI's
Today page shows what each job did on each day (`job_days.py`), and
anything that needs you appears in the inbox.

The service also answers the web UI's requests for data (`reads.py`), so
a page never reads the ledger itself.

## Settings that steer it

`serve.tick_secs` is how often it checks (60 seconds).
`miner.schedule_time` sets the start of the night. Each job has its own
switch: `miner.enabled`, `premises.enabled`, `user_model.enabled`,
`occasions.reader_enabled`, `occasions.search_enabled`,
`steward.enabled`, `overseer.enabled` and `titles.enabled`.

## Where the design is written down

`docs/specs/self-learn/13-hosting-and-separation.md` §5.
