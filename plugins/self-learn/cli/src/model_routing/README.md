# Ask for one answer

`model_routing` tries the routes a program permits, in the order the program supplies.
It returns the text and a receipt for every route considered, including skips and failures.
It uses the Python 3.11 standard library. The CLI distribution includes it alongside
`self_learn`. Importing it needs no CLI, SDK, settings file or credentials.

## Try a local driver

Run this in the CLI Python environment. It spends nothing and needs no network.

```python
import model_routing as mr

class Labels:
    def read(self, work):
        return mr.Policy(order=("desk",))

    def resolve(self, work, route):
        return mr.Binding(route=route, driver="uppercase", model="letters",
                          payer="demo", pool="free", payment="local")

    def instructions(self, one, route):
        return one.instructions

    def permits(self, work, binding):
        return binding.route == "desk" and binding.driver == "uppercase"

    def sensitive(self, instructions, prompt):
        return False  # Local example only

    def redact(self, text):
        return text

def uppercase(call):
    call.on_send()
    return mr.Reply(call.binding.model, sent=True, text=call.one.prompt.upper())

app = Labels()
ports = mr.Ports(policy=app, privacy=app)
registry = mr.Registry({"uppercase": mr.DriverSpec(payment="local", run=uppercase)})
router = mr.Router(ports, registry)
work = mr.Work(project="labels", run_id="run-1", request_id="label-1", step="title",
               model_hint="letters", timeout_s=5, block_id="batch-1")
result = router.run(mr.One(work=work, instructions="Capitalize", prompt="draft"))
if isinstance(result, mr.Success):
    print(result.value.text)  # DRAFT
else:
    print(result.code, result.message)
```

Give each run and logical request a fresh opaque ID. Reuse the same router and
request ID across corrections. Attempt and send numbers continue, while
`report.sends` counts only this invocation. Scope the router to a job or batch
so its request IDs and counters can be released when the work ends.
Keep prompts, paths and personal details out of IDs. The caller parses
the text and decides whether it was usable. `output="json_object"` asks for the
provider's JSON option where available. The library never repairs a reply.
For OpenAI, omit `cache_prefix` for a one-off, pass `""` to reuse instructions
or give the exact repeated start of the prompt.

`Tools` and `Decision` describe tool jobs and batches of rank, score or choose
requests. They return `tools-not-installed` and `decision-not-installed` before
reading keys or starting work. Invalid requests return `invalid-request`.

## Connect a program

* Read the protocols in `ports.py`. A route names the choice, a driver runs one
  attempt, a payer names the login or key and a pool names the credit it draws on.
  Use local aliases for payers and pools. Never put a key in a binding.
* Supply the current order from `read`. Resolve each permitted route to the
  approved driver, model and destination for this step or return a `Denial`.
  The order is read again after a retry delay. `allowed_routes` can only narrow
  it. An empty tuple allows none. Check the destination in `permits` even for
  text that passes the sensitive text scan.
* For paid work supply secrets and a funds backend. Under its own lock the backend
  must verify the payer, model, byte bound and current cap, reserve the worst
  price, and issue a unique permit. Take it once before dispatch. Replace the
  reservation only with proven usage or an allowed refund. A missing cost can
  leave the entire booking outstanding. Keep the same authority for all users
  of a pool. This package ships no shared store.
* Supply a recorder for durable receipts and a rests backend for holds between
  calls. `Hooks` can take a send allowance, receive deltas or report cancellation.
  A stop raised by the allowance callback propagates. The router calls the
  returned undo function only for a proven unsent attempt.
* Read `result.report.attempts` in sequence. Check `reason` on skips and
  `sent` on failures. A missing actual model means the provider did not identify
  it. A missing dollar value means unknown. A hold counts against the limit,
  separately from settled charges. A subscription estimate is for comparison.

Self-learn supplies its own host in `self_learn/accounts/bridge.py`. Use
`self-learn doctor accounts` to check order, approvals, keys, limits and rests.
The private host cache still holds `occasions/api-spend.json`,
`accounts/openai-spend.json`, `accounts/gemini-spend.json`,
`accounts/openrouter-spend.json` and
`accounts/rests.json`. Use the host's own settings to correct a closed account.
Never start another spending counter against the same money.

`Invocation.preview` lists every route a request may take at this moment, with the
bytes of the instructions it would send there. It asks the same questions as a real run and books, sends
and records nothing. Use a separate invocation for it. Self-learn uses it to write down
where a share-out of the night's work would have sent a request.

## Add a driver

For an application driver pass a new ID and `DriverSpec` to `Registry` as above.
For a built-in, add one file under `drivers/` with a `run(call: Dispatch)`
function. Give the module its own import line in `registry.py` and set the
entry's `run`. For an HTTPS driver also set `hosts` on that same entry,
for example `DriverSpec(payment="api", run=example.run, hosts=("api.example.org",))`.
Use exact hostnames without schemes or paths. The built-in `openrouter-chat` declares only
`openrouter.ai`. Pass configured runners to `Registry(codex=..., agy=...)`
for the two subscription slots. Build them with the [Codex](drivers/codex/README.md)
and [agy](drivers/agy/README.md) factories and enforce each proof in the host.
Omitted slots cannot run. Installing a runner grants no permission.
Keep optional imports inside the selected driver.

Use `transport.send(stream, url, headers, body, call.deadline, call.on_send)`
inside the runner. The shared client accepts HTTPS to the active driver's
declared hosts only. It returns `undeclared-host` without dispatch for other
destinations and follows no redirects. The default host list is empty.

Send once, honor `call.deadline`, call `on_send` at dispatch and pass only
scrubbed deltas to `on_event` when present. Return a `Reply` with the observed
model in `actual_model` if known, counts and any failure reason. Keep raw errors,
keys and private content out of diagnostic fields. The router owns retries.
The Claude drivers delegate to the host's native launcher, which consumes its
own permit and returns a `NativeResult` with the settlement already made.
