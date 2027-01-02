# Which account answers a model call (`accounts/`)

Some of self-learn's jobs ask a model one question and take one answer,
with no tools: the occasions reader and its second look, the reading
behind the "You" page, titles, and summaries. Those calls do not have to
run on your Claude Code login. This module decides which account each
one goes to, keeps each account inside a monthly limit, and moves to the
next account when one is used up or fails.

The jobs that work over many turns with tools (the miner, the steward,
the overseer) do not come through here. They run as Claude Code sessions
through `../invocation/`.

## The accounts

| Account | What it is | Key it needs |
|---|---|---|
| `plan` | Claude Code on your login | none |
| `anthropic-key` | Claude through an Anthropic API key | `SELF_LEARN_ANTHROPIC_API_KEY` |
| `openai` | OpenAI's API | `SELF_LEARN_OPENAI_API_KEY` |
| `gemini` | Google's Gemini API | `SELF_LEARN_GEMINI_API_KEY` |
| `openrouter` | One specific model at one company | `SELF_LEARN_OPENROUTER_API_KEY` |
| `codex` | ChatGPT through Codex | private login |
| `agy` | Gemini through Antigravity | private login |

The last three are outside the shipped order. See 02 §3a.22 (S-319)
for exact trial names, the OpenRouter checklist and the login proofs.

`accounts.order` says which is tried first. With the shipped order and no keys set, everything
runs on the login.

A job never moves to OpenAI or Gemini just because a key is present. It
has to be **opened** to a named model first, and that takes a trial:
`self-learn accounts trial` replays recent real requests of that job on
the other model so the answers can be compared (`trials.py`,
`exchanges.py`), and only then can the job be listed in
`accounts.opened` (`approvals.py`). A trial sends private session text
to the provider you name and uses money or subscription allowance, so it is never run without
your say.

## How one call is routed

`route.answer` passes each request through `bridge.py` to the
[shared router](../../model_routing/README.md). Its loop owns retries.

1. Take the accounts in order and skip any that cannot be used: no key,
   month's limit reached, resting after a refusal (`rests.py`), or the
   job not opened to it.
2. Reserve the call's worst-case cost against the month before sending,
   and settle it afterwards from the real usage (`money.py`,
   `prices.py`). A model with no known price is refused.
3. Send. A lost connection or an overloaded service gets one more try,
   then the next account. An account that is out of quota or refuses the
   key is rested and the call moves on. A fault in the request itself is
   not retried anywhere.
4. Record the attempt, including the ones that failed over, in the usage
   database (`../usage/`).

Keys are read from the environment, never stored, logged or shown
(`keys.py`). A request that would carry one of the held keys in its text
is not sent.

## Files

| File | What it does |
|---|---|
| `route.py` | Accepts the job and returns its answer or refusal |
| `bridge.py` | Supplies settings, approval checks, credentials, spending records, usage and Claude sessions to the router |
| `claude.py` | One attempt on Claude, by login or by key |
| `openai.py` | One attempt on OpenAI's API, text only |
| `gemini.py` | One attempt on Gemini's API, text only |
| `https.py` | The one way a request leaves: a single streaming POST, no proxies, no hidden retries |
| `keys.py` | Holds the keys out of every other process's reach |
| `money.py` | The month's spending per account, reserved before a call and settled after |
| `prices.py` | What each model costs |
| `rests.py` | Temporary holds on an account or a model after a refusal |
| `payer.py` | Checks who a Claude call would bill before it is made |
| `additions.py` | What a job adds to its instructions for one provider's models |
| `observe.py` | Writes down where a nightly share-out would have sent each request; decides nothing |
| `exchanges.py` | Real requests kept privately so a trial has something to replay |
| `trials.py` | Replays those requests on one named model |
| `destinations.py` | Exact trial targets, efforts and OpenRouter checks |
| `proof.py` | Checks private login programs with invented requests |
| `approvals.py` | Opens a job to a model once a trial is complete |
| `display.py` | What `self-learn doctor accounts` shows |
| `errors.py` | The error a failed call raises |

## Settings that steer it

`accounts.order` and `accounts.opened` are described above.
`occasions.api_monthly_usd`, `accounts.openai_monthly_usd`, `accounts.openrouter_monthly_usd` and
`accounts.gemini_monthly_usd` are the monthly limits per key.
`accounts.gemini_paid_project` and `accounts.other_sign_in` cover two
special cases. All of them concern real money, so an agent changes them
only under the owner's standing permission, with a reason.

`self-learn doctor accounts` shows which keys are present, what each
account has spent this month, which accounts are resting, which jobs
may use which model, and whether the record of the share-out has the last
night.

## Where the design is written down

`docs/specs/self-learn/02-schema.md` §3a.22 (accounts and routing) and
§3a.18 (the monthly limit); `docs/specs/self-learn/17-invocation-runbook.md`
§1d for how a key reaches a call.
