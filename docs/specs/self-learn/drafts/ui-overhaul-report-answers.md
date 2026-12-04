# S-216 — Report question identity, durable answers, later use and display receipt

## Stage 1

A report keeps its published prompt, date and counts. The current question state comes from the same indexed subject, statement, choice and approval records the CLI uses. A question may remain open with a receipt for words already sent. A click can settle a question without creating a statement. A draft accepted or edited by the owner keeps its agent origin. A later answer changes what the report shows when opened again.

Host-side entry point in `self_learn.report_answers`:

```python
project_questions(home, report_id, questions, *, items=None, bindings=True, published=None)
```

Pass the report date as `report_id` and the published questions in order as mappings with `subject_id` and `prompt`. When the run manifest supplies its original indexed rows, pass them as `published`. A changed published question or plan loses its binding. For a legacy dated report without that snapshot, a mismatch between its prompt and the indexed text also disables the form. An unidentified historic question can supply just its prompt. The owner of the weekly read parses the published questions once and keeps any unstructured text and original evidence. Pass the existing full attention collection as `items` when available. Without it the producer collects once for the batch. Use `bindings=False` for counts or for the compatible `weekly_facts.question_states` read. This skips the attention collection. All reads are non-consuming and perform no upkeep.

Each result contains `subject_id, item_id, report_id, prompt, kind, options, state, receipt, can_change, successor_id, revision, question_version, unavailable_reason`. Absent identifiers and version fields are null. The kind is the real attention kind (for example `ask.conflict` or `decided.reading`). An actionable row has an `item_id` and `question_version`. Display options in order using `id, label, effect, note_required, disabled, confirm`. The item workspace provides the recommendation, plan, and downstream controls. A successor opens its own workspace. `can_change` applies to an answered, still writable binding. A closed or unknown row can still display the original prompt.

`receipt` is null or contains `answer_ref, revision, option_id, option_label, exact_text, at, origin, recorded_as, effect`. The reference is the committed choice or statement ID. For a choice with freshly typed words, both source rows represent one revision. An option reusing a previous note creates a new revision and cites the existing statement. The timestamp is the source row's time. The display uses `recorded_as` for attribution, `option_label` for a choice and `exact_text` for the words sent. A click alone has null text. The reporter may present old records of unknown provenance as such.

Both surfaces pass three additional options to `attention answer ID` alongside the existing option, text-file, draft, words-from, provenance and confirm options:

```
--expected-revision N --question-version VERSION --submission-token TOKEN --json
```

Copy the nonnegative revision and opaque version from the displayed binding. Zero means no previous answer. Generate a fresh opaque submission token (16–128 ASCII letters, digits, underscores or hyphens) for each new submission and retain it for retries of those exact fields. The token is scoped to the ledger and item. The CLI stores a hash of it and a digest of the request, including actor, on the workspace rows. Under the normal recovery-aware ledger lock, a completed duplicate returns its original result even after an edit, withdrawal or rotation. A different payload under the same key or a stale binding exits 3. Preserve the draft while reloading. The JSON success result retains its existing fields and adds `receipt`. Older callers may omit all three flags. A client sending the guards must preserve them on retry.

New question writes stamp the answer ordinal on the choice or statement source under the same lock. An answer with both a choice and a statement uses one ordinal. Statement provenance retains its original evidence reference. An additional workspace reference and question ID preserve the link for relayed and conflict answers. Older answers use their committed timestamps, journal order and, when both came from the same workspace, transcript row numbers. A cross-store tie without enough evidence to order the answers is unavailable. A missing optional journal is empty. Damage or a read failure yields an unknown state.

A sealed reply (or the pre-registration workspace marker) records that a guarded submission started. The completion row records its verb result and revision. Replay reads the original answer from the cited source. If the process stops partway through a multi-commit operation, the same token reports an incomplete submission. It cannot launch an approval again. Inspect the committed workspace and actual receipt before making a new decision.

## Stage 2

Phase B reads `answers.yaml.report_receipts`. A finding may carry one `acted_on` object. Copy `source_date`, `source_edition` (one for the first edition), `question_id`, `answer_ref` and positive integer `revision` from the offered receipt. For a decision to uphold the examined case, add `result: kept`. For an applied change, add the exact `sheet` filename and one-based `item` number. The prepared manifest retains this reference through resume. Existing publications acquire no citations.

Under the finalize lock, the publisher checks the original dated question and committed answer journals. The upheld case must carry the run's own matching examined observation and a true verdict. A sheet item must have an applied disposition and a matching committed mutation whose record establishes the change. Compound changes use the runner’s existing compound proof. The completed report, run facts and answer-use index share the recovery intent and Git commit. Readers read the committed index. Earlier wording, provenance, revision and both dated destinations survive amendments and same-day publication.

The stable finding anchor comes from the run and observation ordinal. Each published finding keeps its use in history. The first use in publication order owns the delivery key for that question, reference and revision. Reading a page or preview leaves it pending. A visible Today document claims it with its own random client ID. The CLI serializes claims and acknowledgements in the per-ledger host cache, using a 30-second lease and an atomic durable write. The client acknowledges after a visible paint. Today holds automatic page reloads while the notice is displayed so the reader can follow the link or dismiss it. Closing a tab before acknowledgement releases the opportunity when its lease expires. A crash between paint and durable acknowledgement can repeat the notice. After acknowledgement both links remain in the dated readers.

An older report that has no corresponding run workspace opens a conversation keyed to its dated edition and recorded run ID when available. Its packet supplies the exact publication as bounded evidence. The existing Ask and Stop operations retain their login, billing, origin and availability checks. Sending a question here creates a conversation turn.
