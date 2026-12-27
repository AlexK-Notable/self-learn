"""The tables of the usage database, version by version (S-291).

``VERSIONS[n - 1]`` is what brings a file from version ``n - 1`` to ``n``, one
statement at a time: a statement that fails then leaves nothing of its version
behind, which ``executescript`` would not. A version that has shipped is never
edited; a change is a new one at the end.
"""

from __future__ import annotations

import re

__all__ = ["VERSION", "VERSIONS"]


def _time(column: str, *, needed: bool = False) -> str:
    """A UTC time of one fixed width, ``2026-12-26T03:37:24.123Z``, or none."""
    check = f"strftime('%Y-%m-%dT%H:%M:%fZ', {column}) IS {column}"
    return f"{column} TEXT{' NOT NULL' if needed else ''} CHECK ({check if needed else f'{column} IS NULL OR {check}'})"


def _flag(column: str, *, needed: bool = True) -> str:
    return f"{column} INTEGER{' NOT NULL' if needed else ''} CHECK ({column} IN (0, 1))"


def _count(column: str) -> str:
    return f"{column} INTEGER CHECK ({column} >= 0)"


_V1 = f"""
-- Lists that may grow, filled from the code.
CREATE TABLE jobs (
  job   TEXT PRIMARY KEY,
  words TEXT NOT NULL                    -- what it does
) STRICT, WITHOUT ROWID;

CREATE TABLE steps (
  step  TEXT PRIMARY KEY,
  words TEXT NOT NULL                    -- what it is for
) STRICT, WITHOUT ROWID;

-- Which steps may happen in a run of which job.
CREATE TABLE job_steps (
  job  TEXT NOT NULL REFERENCES jobs,
  step TEXT NOT NULL REFERENCES steps,
  PRIMARY KEY (job, step)
) STRICT, WITHOUT ROWID;

CREATE TABLE starters (
  started_by TEXT PRIMARY KEY,           -- host timer person agent chain unknown
  {_flag('by_hand', needed=False)},      -- NULL: not known
  words      TEXT NOT NULL
) STRICT, WITHOUT ROWID;

CREATE TABLE payers (
  payer      TEXT PRIMARY KEY,           -- plan api-key auth-token header bedrock vertex foundry gemini unknown
  {_flag('real_money', needed=False)},   -- NULL: not known
  words      TEXT NOT NULL
) STRICT, WITHOUT ROWID;

CREATE TABLE endings (
  ending TEXT PRIMARY KEY,               -- runs: ok partial failed held idle busy interrupted
  words  TEXT NOT NULL                   -- calls: answered failed timed-out not-started interrupted
) STRICT, WITHOUT ROWID;

CREATE TABLE limits (
  limit_name TEXT PRIMARY KEY,           -- the setting's own name
  unit       TEXT NOT NULL,              -- what is counted: calls usd sessions lessons steps tries seconds ...
  per        TEXT NOT NULL,              -- call session run night day week month item, or
                                         -- moment: at one time
  words      TEXT NOT NULL
) STRICT, WITHOUT ROWID;

-- One row for each source the import read. A row recorded live has no import_id.
CREATE TABLE imports (
  id           INTEGER PRIMARY KEY,
  source       TEXT NOT NULL UNIQUE,     -- a name from the importer's list
  {_time('imported_at', needed=True)},
  {_time('before', needed=True)},        -- only what ended before this was taken
  rows_read    INTEGER NOT NULL,
  rows_added   INTEGER NOT NULL,
  rows_left    INTEGER NOT NULL,         -- could not be matched, or were not of use
  left_because TEXT                      -- the commonest reason, from the importer's list
) STRICT;

-- One row for each start of a job, also one that a limit or a lock ended at once.
CREATE TABLE runs (
  id            TEXT PRIMARY KEY,
  job           TEXT NOT NULL REFERENCES jobs,
  own_id        TEXT,                    -- the job's own id of the run
  parent_run_id TEXT REFERENCES runs,    -- the run that started this one
  started_by    TEXT NOT NULL REFERENCES starters,
  work_date     TEXT NOT NULL CHECK (date(work_date) IS work_date),
                                         -- the night or day it was meant for, by the owner's clock
  {_time('started_at', needed=True)},
  {_time('ended_at')},                   -- NULL: still going, or killed before it could say
  ending        TEXT REFERENCES endings,
  job_status    TEXT,                    -- the job's own word for it, from a list
  pid           INTEGER,
  import_id     INTEGER REFERENCES imports,
  UNIQUE (id, job),
  CHECK ((ended_at IS NULL) = (ending IS NULL))
) STRICT;
CREATE INDEX runs_by_job ON runs (job, started_at);
CREATE INDEX runs_by_date ON runs (work_date);
CREATE INDEX runs_by_parent ON runs (parent_run_id) WHERE parent_run_id IS NOT NULL;

-- One row for each session with a model and each embedding request, made
-- before anything is sent.
CREATE TABLE calls (
  id                TEXT PRIMARY KEY,
  run_id            TEXT NOT NULL,
  job               TEXT NOT NULL,       -- the run's, so that the step can be checked against it
  step              TEXT NOT NULL,
  kind              TEXT NOT NULL CHECK (kind IN ('session', 'embedding')),
  request_id        TEXT NOT NULL,       -- the same for every attempt at one piece of work
  attempt           INTEGER NOT NULL DEFAULT 1 CHECK (attempt >= 1),
  model_asked       TEXT,                -- as sent: an alias or a full id. NULL: not said, or not the shape of one
  payer             TEXT NOT NULL REFERENCES payers,
  key_source        TEXT,                -- where Claude Code itself says the key came from, from a list
  {_time('started_at', needed=True)},    -- of a mined session that was imported: its run's times
  {_time('ended_at')},                   -- NULL: still going, or killed
  {_count('duration_ms')},               -- by a clock that cannot jump
  {_count('api_ms')},                    -- the part spent waiting for the provider
  ending            TEXT REFERENCES endings,
  failure           TEXT,                -- exit timeout not-found os-error unavailable http network
  failure_class     TEXT,                -- transient safeguard environment content unclassified
  result_subtype    TEXT,                -- Claude Code's word, from a list
  http_status       INTEGER,
  {_flag('usable', needed=False)},       -- whether the job could use the answer. NULL: it did not say
  claude_session_id TEXT,
  {_flag('resumed')} DEFAULT 0,          -- it went on with an earlier turn
  goes_on_with      TEXT,                -- that turn's session. NULL: none, or its id is not known
  session_total_usd REAL,                -- the running total Claude Code gave, earlier turns of the session included
  reported_usd      REAL,                -- this call's own part of it. NULL: not known, or not worked out yet
  cost_known        TEXT NOT NULL DEFAULT 'none' CHECK (cost_known IN ('complete', 'partial', 'none')),
  tokens_known      TEXT NOT NULL DEFAULT 'none' CHECK (tokens_known IN ('complete', 'partial', 'none')),
  usage_from        TEXT NOT NULL DEFAULT 'none'
                    CHECK (usage_from IN ('result', 'messages', 'response', 'journal', 'none')),
  {_count('turns')},
  {_count('tool_calls')},
  {_count('tool_denials')},
  {_count('items')},                     -- lessons, sessions, reports or texts it was given
  {_count('prompt_chars')},
  covers            INTEGER DEFAULT 1 CHECK (covers IS NULL OR covers >= 1),
                                         -- calls an imported row stands for. NULL: unknown
  import_id         INTEGER REFERENCES imports,
  UNIQUE (run_id, id),
  UNIQUE (request_id, attempt),
  FOREIGN KEY (run_id, job) REFERENCES runs (id, job),
  FOREIGN KEY (job, step) REFERENCES job_steps (job, step),
  CHECK ((ended_at IS NULL) = (ending IS NULL)),
  CHECK (import_id IS NOT NULL OR covers IS 1),
  CHECK (cost_known = 'none' OR reported_usd IS NOT NULL),
  CHECK ((import_id IS NOT NULL) = (usage_from = 'journal'))
) STRICT;
CREATE INDEX calls_by_time ON calls (started_at);
CREATE INDEX calls_by_step ON calls (step, started_at);
CREATE INDEX calls_by_session ON calls (claude_session_id, started_at) WHERE claude_session_id IS NOT NULL;

-- What one call used of each model that did work in it. NULL: not reported.
CREATE TABLE call_models (
  call_id           TEXT NOT NULL REFERENCES calls ON DELETE CASCADE,
  slot              INTEGER NOT NULL,    -- 0, 1, 2 ... in the order reported
  model             TEXT,                -- NULL: the name given was not the shape of one
  role              TEXT NOT NULL CHECK (role IN ('answer', 'side', 'unknown')),
                                         -- side: it answered nothing; Claude Code used it for work of its own
  {_count('input_tokens')},              -- not from the cache
  {_count('cache_write_5m')},
  {_count('cache_write_1h')},
  {_count('cache_write_other')},         -- written to the cache, for how long not said
  {_count('cache_read')},
  {_count('output_tokens')},
  {_count('web_searches')},
  reported_usd      REAL,                -- the provider's split of the call's cost. Never added to calls.reported_usd
  estimated_usd     REAL,                -- by self-learn's own price list. NULL: no price, or a count is missing
  price_list        TEXT CHECK (price_list IS NULL OR date(price_list) IS price_list),
  PRIMARY KEY (call_id, slot)
) STRICT, WITHOUT ROWID;
CREATE INDEX call_models_by_model ON call_models (model);

-- One row for each place in a run where a limit was compared with its count.
-- Asking again about the same thing in the same run changes its row.
CREATE TABLE limit_checks (
  id           TEXT PRIMARY KEY,
  run_id       TEXT NOT NULL REFERENCES runs,
  limit_name   TEXT NOT NULL REFERENCES limits,
  step         TEXT REFERENCES steps,    -- for a limit that several kinds of work have: which of them
  call_id      TEXT,                     -- for a limit on one call
  item_id      TEXT,                     -- for a limit on one lesson, finding or stretch: its id, never its words
  {_time('at', needed=True)},
  {_time('period_start')},               -- what the count belongs to. NULL: the run, or one call or item
  {_time('period_end')},                 -- the first moment after it
  value        REAL,                     -- the limit then. NULL: none was set, or it is worked out
  value_from   TEXT NOT NULL CHECK (value_from IN ('config', 'env', 'override', 'default', 'fixed')),
                                         -- fixed: not the setting's own; the command said another, or a tighter one held
  used_before  REAL,
  used_after   REAL,
  {_flag('filled')},                     -- the count stood at the limit
  {_flag('reached')},                    -- it stopped, refused, shortened or put off something
  {_count('left_undone')},               -- NULL: not known
  left_unit    TEXT,                     -- what left_undone counts
  left_as      TEXT CHECK (left_as IN ('waits', 'dropped', 'shortened')),
  import_id    INTEGER REFERENCES imports,
  FOREIGN KEY (run_id, call_id) REFERENCES calls (run_id, id),
  CHECK ((period_start IS NULL) = (period_end IS NULL)),
  CHECK (period_start IS NULL OR period_start < period_end),
  CHECK (left_undone IS NULL OR left_unit IS NOT NULL)
) STRICT;
CREATE INDEX limit_checks_by_limit ON limit_checks (limit_name, at);
CREATE INDEX limit_checks_by_run ON limit_checks (run_id);

-- What Claude Code said of the plan's own limits during a call. The figures are
-- the whole account's: other work on the plan is in them, and no sum or
-- difference of them says how much of it was self-learn's.
CREATE TABLE plan_windows (
  id             TEXT PRIMARY KEY,
  call_id        TEXT NOT NULL REFERENCES calls ON DELETE CASCADE,
  {_time('at', needed=True)},
  plan_window    TEXT,                   -- five_hour seven_day seven_day_opus seven_day_sonnet overage
  status         TEXT NOT NULL,          -- allowed allowed_warning rejected
  used_fraction  REAL,                   -- NULL: not said
  {_time('resets_at')},
  overage_status TEXT
) STRICT;
CREATE INDEX plan_windows_by_time ON plan_windows (plan_window, at);
CREATE INDEX plan_windows_by_call ON plan_windows (call_id);

-- Amounts known only as a total. They are not calls, and are never added to
-- the calls of the same period.
CREATE TABLE period_totals (
  id            TEXT PRIMARY KEY,
  job           TEXT NOT NULL,
  step          TEXT NOT NULL,
  payer         TEXT NOT NULL REFERENCES payers,
  {_time('period_start', needed=True)},
  {_time('period_end', needed=True)},
  reported_usd  REAL,
  estimated_usd REAL,
  {_count('input_tokens')},
  {_count('covers')},                    -- calls behind it. NULL: unknown
  import_id     INTEGER NOT NULL REFERENCES imports,
  FOREIGN KEY (job, step) REFERENCES job_steps (job, step),
  CHECK (period_start < period_end)
) STRICT;

-- What is missing from this file. One row for each spell of trouble.
CREATE TABLE gaps (
  id         TEXT PRIMARY KEY,
  {_time('first_at')},                   -- NULL: since when is not known
  {_time('last_at', needed=True)},
  {_time('noticed_at', needed=True)},
  reason     TEXT NOT NULL CHECK (reason IN ('not-saved', 'refused-row', 'damaged-file', 'missing-file', 'linked-file')),
  {_count('runs_lost')},                 -- NULL: how many is not known
  {_count('calls_lost')},
  {_count('other_lost')}
) STRICT;

-- Waiting files that were added and may still lie there.
CREATE TABLE taken_up (
  name TEXT PRIMARY KEY
) STRICT, WITHOUT ROWID;

-- Sessions the import counted, also where only a total holds their cost.
CREATE TABLE imported_sessions (
  claude_session_id TEXT PRIMARY KEY,
  import_id         INTEGER NOT NULL REFERENCES imports
) STRICT, WITHOUT ROWID;

-- Values left out because they were not of the shape their column takes.
CREATE TABLE refused_values (
  column_name TEXT PRIMARY KEY,
  times       INTEGER NOT NULL,
  {_time('last_at', needed=True)}
) STRICT, WITHOUT ROWID;

CREATE TABLE schema_history (
  version INTEGER PRIMARY KEY,
  {_time('applied_at', needed=True)}     -- version 1's: when this file began
) STRICT;

-- A call with its sums. A sum with a part missing is NULL, and the known_
-- column beside it says what is known of it.
CREATE VIEW call_totals AS
  SELECT c.id, c.run_id, c.job, c.step, c.kind, c.request_id, c.attempt, c.payer, r.work_date, c.started_at,
         c.ending, c.usable, c.covers, c.import_id, c.cost_known, c.tokens_known,
         CASE WHEN c.cost_known = 'complete' THEN c.reported_usd END AS reported_usd,
         c.reported_usd AS known_usd,
         CASE WHEN c.tokens_known = 'complete' AND count(m.estimated_usd) = count(m.call_id)
              THEN sum(m.estimated_usd) END AS estimated_usd,
         sum(m.estimated_usd) AS known_estimate,
         CASE WHEN c.tokens_known = 'complete' AND count(m.input_tokens) = count(m.call_id)
              THEN sum(m.input_tokens) END AS input_tokens,
         sum(m.input_tokens) AS known_input_tokens,
         CASE WHEN c.tokens_known = 'complete' AND count(m.cache_read) = count(m.call_id)
              THEN sum(m.cache_read) END AS cache_read,
         sum(m.cache_read) AS known_cache_read,
         CASE WHEN c.tokens_known = 'complete' AND count(m.written) = count(m.call_id)
              THEN sum(m.written) END AS cache_write,
         sum(m.written) AS known_cache_write,
         CASE WHEN c.tokens_known = 'complete' AND count(m.output_tokens) = count(m.call_id)
              THEN sum(m.output_tokens) END AS output_tokens,
         sum(m.output_tokens) AS known_output_tokens
  FROM calls c JOIN runs r ON r.id = c.run_id
  LEFT JOIN (SELECT *, CASE WHEN coalesce(cache_write_5m, cache_write_1h, cache_write_other) IS NOT NULL
                       THEN ifnull(cache_write_5m, 0) + ifnull(cache_write_1h, 0) + ifnull(cache_write_other, 0) END AS written
             FROM call_models) m ON m.call_id = c.id
  GROUP BY c.id;
"""


def _statements(text: str) -> tuple[str, ...]:
    """The statements of *text*, each with the comment above it. SQLite keeps
    a table's comments in the file, for who opens it with another tool."""
    out = []
    for part in re.split(r";[ \t]*\n", text):
        if part.strip():
            lead, _, rest = part.strip().partition("CREATE ")
            kind, _, body = rest.partition("(") if rest.startswith("TABLE") else (rest, "", "")
            note = "".join(f"  {line}\n" for line in lead.splitlines() if line.strip())
            out.append(f"CREATE {kind}(\n{note}{body.lstrip(chr(10))}" if body and note else f"CREATE {rest}")
    return tuple(out)


_V2 = f"""
CREATE TABLE call_routes (
  request_id TEXT NOT NULL,
  seq INTEGER NOT NULL CHECK(seq >= 1),
  run_id TEXT NOT NULL REFERENCES runs,
  step TEXT NOT NULL REFERENCES steps,
  {_time('at', needed=True)},
  account TEXT NOT NULL,
  tier TEXT,
  model TEXT,
  result TEXT NOT NULL CHECK(result IN ('answered', 'failed', 'skipped')),
  reason TEXT,
  call_id TEXT,
  PRIMARY KEY(request_id, seq),
  FOREIGN KEY (run_id, call_id) REFERENCES calls (run_id, id),
  CHECK((result = 'skipped') = (call_id IS NULL)),
  CHECK((result = 'answered') = (reason IS NULL))
) STRICT, WITHOUT ROWID;
CREATE INDEX routes_by_account ON call_routes (account, at);
"""

VERSIONS: tuple[tuple[str, ...], ...] = (_statements(_V1), _statements(_V2))
VERSION = len(VERSIONS)
