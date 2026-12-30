# The lesson index (`index/`)

Several parts of self-learn need to find lessons by what they say: the
steward is shown the lessons closest to the one it is deciding, the
weekly search looks for work that resembles a lesson, and
`self-learn select` hands another tool the lessons that bear on a task.
This module is the search behind all of them.

## What it is

One SQLite file in the cache, with a row for every lesson in the ledger
whatever its status (`store.py`). It is a cache: deleting it loses
nothing, because it can be rebuilt from the ledger. Nothing in this
module writes to the ledger.

Lessons can be found two ways, and the two are combined:

- **By words.** A full-text search with word stemming and common words
  left out (`fts5.py`, `tokenize.py`).
- **By meaning.** Each lesson's text is turned into a list of numbers
  (an embedding) by Google's `gemini-embedding-2` model, and lessons
  whose numbers are close are close in meaning (`gemini.py`,
  `vectors.py`). This needs a Gemini key in the environment.

The two rankings are merged into one (`rrf.py`, `hybrid.py`). Without a
key, or when the embedding service fails, search carries on by words
alone and says that it did.

## What is built on it

- `related.py` answers "are these two lessons related?" and groups the
  lessons waiting for the steward into batches of at most ten, with at
  most five unrelated ones together.
- `textquery.py` looks lessons up from free text.
- `../select.py` (the `self-learn select` command) returns the placed
  lessons that fit a task another tool describes. It never writes and
  never starts background work.

## Files

| File | What it does |
|---|---|
| `store.py` | The index file and its tables |
| `fts5.py` | Search by words |
| `tokenize.py` | What counts as a word in a query |
| `gemini.py` | Gets embeddings from Gemini |
| `vectors.py` | Stores the embeddings |
| `inputs.py` | Splits long text for embedding without losing where each part came from |
| `protocol.py`, `registry.py` | The interface an embedding provider meets, and the one place that picks the provider |
| `fake.py` | A stand-in provider for tests |
| `rrf.py`, `hybrid.py` | Merge the word ranking and the meaning ranking |
| `related.py` | Related lessons, and the steward's batches |
| `textquery.py` | Lookup from free text |
| `cli.py` | `self-learn index status`, `build`, `related` and `groups` |

## Where the design is written down

`docs/specs/self-learn/02-schema.md` §3a.7 for the index, and
`docs/specs/self-learn/22-lessons-provider.md` for `self-learn select`.
