# Settings

Every switch and limit in self-learn is one entry in one table, in
`plugins/self-learn/cli/src/self_learn/settings.py`. Each entry has a
name such as `steward.enabled`, a default, a description, and a rule for
where its value comes from. The command line, the health checks and the
web UI's settings page all read that table, so they cannot disagree
about what a setting is or what it is set to.

## Where a value comes from

Settings are stored in `config.yaml` in the ledger, so a change is a
commit with a reason. For most settings the order is:

1. a one-off override in the environment of the command being run;
2. `config.yaml`;
3. the setting's own environment variable, where it has one;
4. the default.

A few settings that choose the provider or the model (`provider.name`,
`sdk.cli_path`, `models.*`) put the environment variable ahead of
`config.yaml`. They are the switches used to recover from a bad state,
and you must be able to flip one from a shell without waiting for a
commit.

Every resolved value carries its source: `default`, `config:<key>`,
`env:<NAME>` or `override:<NAME>`. `self-learn doctor settings` prints
each setting with its value and that source, and warns about a key in
`config.yaml` it does not recognise.

## Changing one

```
self-learn config get <name>
self-learn config set <name> <value> --note "<why>"
self-learn config unset <name>
```

The web UI's settings page does the same, with a description beside each
setting.

## Two tiers

- **Tier A** is the default. Anyone may change it, an agent included.
- **Tier C** marks the settings that change what self-learn does on its
  own, or what it may spend: about thirty of them. Examples are
  `steward.enabled`, `overseer.enabled`, `overseer.hook_activation`,
  `worker.enabled`, the `premises.*` limits, `user_model.enabled`, and
  the `occasions.*` and `accounts.*` settings that involve money.

A tier-C change is yours to make. From an agent's shell, `config set`
and `config unset` on a tier-C setting run only when your standing grant
is in force and a reason is given with `--note`; the commit then records
that an agent made the change, and under which grant. Without the grant
the command refuses. The agent's shell is recognised by markers in its
environment.

Most tier-C settings cannot be overridden for one command, and many have
no environment variable either. Their value comes from `config.yaml`, so
changing one leaves a record.

## The one-off override

`SELF_LEARN_OVERRIDE_<NAME>` (dots and hyphens become underscores,
upper case) sets a value for one command only. It exists so a read-only
command can be run against a live ledger without starting background
work, for example `SELF_LEARN_OVERRIDE_MINER_AUTOKICK=0`. Do not run the
test suite with any of these exported.

## Adding a setting

Add one entry to the table. It then appears in `config get|set`, in
`doctor settings` and on the settings page without further work. A new
limit on model calls belongs on the settings page with a description
that says what the call does for the system.

## Where the design is written down

Decision S-58 in `docs/specs/self-learn/03-decisions.md` and
`docs/specs/self-learn/drafts/settings-surface-spec.md`. The root
`CLAUDE.md` lists which tier-C settings an agent may set and under what
conditions.
