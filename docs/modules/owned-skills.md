# Skills self-learn owns

Some knowledge is too large for a line in a file: a procedure, a format,
several steps of judgment. For that, self-learn writes a whole skill. It
keeps a list of the skills it wrote, and those are the only skills it
will ever rewrite, rename or remove. A skill you wrote by hand is never
touched as a whole; self-learn only keeps its own marked section inside
it.

Code: `plugins/self-learn/cli/src/self_learn/skill_writer.py` (creates,
rewrites, renames and removes a skill), `skill_scaffold.py` (the
template a skill must fit), `skill_registry.py` (the list of owned
skills), `skill_scripts.py` with `script_box.py` (helper scripts), and
`skill_cli.py` (the commands).

## Where a skill lives

The skill's files live in the skills root, the folder registered with
`self-learn host add <path> --skills-root`. Each owned skill is an
ordinary plugin there, `plugins/<name>/skills/<name>/`, linked into
Claude's skills directory so sessions load it.

The ledger holds one row per skill in `owned-skills.yaml`: whether it is
live or retired, who created it and for which decision, and a
fingerprint of its files as self-learn last wrote them. A skill is
self-learn's own when that file has a live row for it.

## Who writes one

The weekly overseer. Its run includes a search for groups of lessons
that would work better as one skill; it drafts the skill and, when
`overseer.skill_writing` is `on`, deploys it. With that setting `off`,
drafts are kept and nothing is deployed, which is the rollback.
`overseer.skill_discovery` switches the search itself.

A person can do the same by hand: `self-learn skill write <name> --from
<dir>`, `skill rename`, `skill retire`, `skill veto` and `skill list`.
The four that change anything are yours alone. From an agent's shell
they run only under your standing grant, with a reason, and are recorded
as the agent's act.

## Checks before a skill is written

All of these run before anything is written, and again once the locks
are held:

- the draft fits the template;
- the name is not used by any skill Claude Code already loads on this
  machine, by anything in the skills root, or by a name you have vetoed;
- no file contains a secret;
- the deployed files are still what self-learn last wrote. If someone
  edited the skill since, the write is refused and the edit is not
  overwritten;
- nothing else has uncommitted changes in the skill's folder.

## What stays stable across rewrites

A skill file has three parts self-learn keeps apart: the skill's own
text, which a rewrite replaces; one managed section where individual
lessons routed to that skill are listed, carried over byte for byte; and
the record of who created the skill and when, which never changes.

## Renaming, retiring, vetoing

- **Rename** moves the plugin folder and the link and keeps the old name
  on the row.
- **Retire** removes the skill and keeps its row marked retired. If
  lessons are still routed into it, the request is recorded and the next
  overseer run moves them out first.
- **Veto** bans a name for good. A live skill under that name is renamed
  at once.

## Helper scripts

A skill may come with a helper script. An active script is never a file
in the skill folder. Its approved text is kept in the ledger, and the
only way to run it checks the approval and the exact bytes first, then
runs it in a container (`script_box.py`, Linux, using bubblewrap) with
no network, a read-only view of the system and of the paths it was
given, one writable folder with a size limit, and a time limit after
which nothing it started is left alive.

A new or changed script is held until a model review approves it. An
automatic screen refuses obvious mistakes, but only the review approves.
`scripts.reviews_per_day` and `overseer.script_reviews_per_run` limit
how many reviews are made.

## Where the design is written down

Decisions S-107 (skill writing) and S-160 (scripts) in
`docs/specs/self-learn/03-decisions.md`, and `08-build-plan.md` §8.1 for
the template.
