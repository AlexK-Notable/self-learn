# S-215 — Lesson display titles

## Record schema

A record may store `display_title`, `title_revision`, `title_origin`, and `title_actor` in frontmatter. A positive integer revision starts at 1 and increments only when title metadata changes. Origin is `model` for a generated title or `owner` for an explicit rename. The actor names the shell or service that wrote it. A model title also stores `title_source`, the first 40 hex characters of the SHA-256 of its current Trigger and Instruction or Fact, type, scope, and kind in a canonical JSON object. The shortened digest stays below the full-file secret scanner's threshold. A change to those source fields makes the old model title ineligible for display and makes the lesson eligible for titling again. An explicit rename survives changes to the same record's wording. A replacement is a new record and gets its own title.

Titles are printable, single-line text of at most 160 characters. Single backtick pairs mark literal code. All new titles pass the secret scan. Model titles are three to eight words, with a code span counted as one word. They have no quotes, a final period, or an opening When clause. Historical records without title metadata are valid. When there is no current title, the display resolver clips the first Trigger or Fact line at a word boundary and reports `title_origin: fallback`. Fallbacks exist only in the read response. The original `title` response field still returns the first Trigger or Fact line in full.

## Model calls and ledger writes

For weekly reports (S-NEXT-a3), send the full redacted publication inside the escaped JSON
source. For both headline and gist the runner's recorded outcomes take precedence over the
reviewer's earlier description of intended changes. Omit unverified claims of success.
Only an explicit input-size refusal on the first call spends the one retry on excerpts.
Keep both ends, mark the number of redacted-source characters omitted from the middle, and
bound the escaped retry prompt to 150,000 UTF-8 bytes. There is no third call. The report
prompt version changes independently of existing lesson retry counts. Published titles stay put.

Capture leaves title metadata absent. The host's title step checks after other jobs on a scheduler tick. It processes one eligible lesson per tick, newest first, on the Claude subscription through the same session seam used by `summarise`. It sends redacted source fields and place with one turn and no tools. Provider and final-environment checks run before spawning. A malformed answer permits one fresh attempt. Each invocation records its result, model, duration and reported cost in the per-ledger cache journal. Billing refusals make zero calls. A job retries a failed source up to three passes total with increasing delays of 15 minutes per failed pass. State records the reason against the current source and model. An explicit backfill pass can retry an exhausted entry and gives untried entries priority.

The model runs outside the ledger commit lock. A title transaction re-reads the record, compares title revision and model source, checks for a previous owner rename, respects stopped intents and held-lesson rules, and refuses to absorb a dirty record. It changes only title metadata, writes atomically, and commits the record by path under the existing intent and commit lock. Git history and the record preserve actor and origin. An identical repeat of a successful rename at the same or immediately preceding revision returns the same receipt. Record ID, body bytes, proposal hashes, and compiled instruction text survive a rename.

## Command and read contracts

- `self-learn title rename ID --expected-revision REV [--json] -- TITLE` takes revision zero for an untitled record and the projected revision otherwise. JSON returns `{id,title,revision,origin}`.
- `self-learn title backfill --dry-run [--json]` lists missing titles without invoking a model or writing ledger truth.
- `self-learn title backfill --apply --limit N [--json]` makes calls for up to N records. A malformed result may use its one extra call. JSON returns `{candidates,remaining,damaged,skipped,updated}`. The candidates and remaining count describe readable records without a current title. Damaged entries list IDs separately. Skipped maps IDs to refusal or failure reasons. Updated contains rename-shaped receipts with origin `model`.
- `lesson_titles.resolve_title(record)` returns `{display_title,title_revision,title_origin}`. A stale model title keeps its stored revision even when the resolver shows fallback wording. Project these fields by lesson ID. Attention items for hook activation and always-loaded changes carry the projection under `lesson_title`. Read consumers keep the old `title` and body separately.
- `POST /record/{record_id}/title` accepts form fields `expected_revision` and `title` and swaps `#lesson-title-{record_id}`. On a stale edit the fragment shows the latest title and revision and retains typed text. A reader that lacks the title projection cannot furnish an editable revision.
