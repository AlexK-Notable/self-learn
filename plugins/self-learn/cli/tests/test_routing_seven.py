"""S-319. Only synthetic sessions, programs and streams on a private test ledger."""

# ruff: noqa: F401,F811
import io
import json
import os
import sys
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import model_routing as mr
from model_routing import booking, launch, prices, transport
from model_routing.drivers import agy, codex
from model_routing.registry import ROUTES
from self_learn import cli, settings, settings_plain, usage
from self_learn.accounts import approvals, bridge, display, keys, money, observe, rests, route
from self_learn.accounts.errors import CallFailed
from support import git
from test_accounts_route import Sessions, ask_one, config, home, private, rows, said
from test_accounts_trials import NOTE, STEP, capture, folder, set_open, trial, trial_id
from test_route_codex_agy import stream as login_stream
from test_route_openrouter import KEY, MODEL, THERE, USAGE, answer, stream
from test_routing_observer import NIGHT, fresh, lost, table

BROKER = "openrouter"
KEY_NAME = "SELF_LEARN_OPENROUTER_API_KEY"
PAIR = MODEL + "~" + THERE
DEST = {BROKER: PAIR, "codex": "gpt-6.2-sol~medium", "agy": "gemini-4-neon-medium"}
LINUX = pytest.mark.skipif(sys.platform != "linux", reason="Linux login launcher")


def entry(account, run="a" * 32):
    return f"{STEP}:standard={account}:{DEST[account]}@{run}"


def opened(home, *accounts):
    value = ",".join(map(entry, accounts))
    approvals.publish(home, approvals.parse(value), note="Compared")
    return value


def setup_web():
    return dict(openrouter_destination=PAIR, openrouter_monthly_usd=1,
                openrouter_account_checked=date.today().isoformat())


@pytest.fixture
def broker(home, monkeypatch):
    monkeypatch.setattr(settings, "agent_caller", lambda: False)
    monkeypatch.setenv(KEY_NAME, KEY)
    calls = []
    replies = []
    response_headers = {}

    @contextmanager
    def send(url, headers, body, deadline, reply):
        assert url.startswith("https://openrouter.ai/") and headers["Authorization"] == "Bearer " + KEY
        assert body["provider"]["only"] == [THERE]
        book, = money._read(folder(home) / "openrouter-spend.json").values()
        calls.append((body, list(book["open"].values())))
        reply.on_send()
        reply.sent = True
        events = replies.pop(0) if replies else answer("ok", usage=dict(USAGE, cost=.015))
        data = io.BytesIO(stream(events).encode())
        yield SimpleNamespace(status=200, headers=response_headers, read=data.read, readline=data.readline)

    monkeypatch.setattr(transport, "open_response", send)
    return calls, replies, response_headers


def test_fresh_and_keys(home, broker, monkeypatch):
    assert route.policy(home).order == ("anthropic-key", "openai", "plan", "gemini")
    assert money._cap(home, BROKER) == 0
    keys.hold()
    assert KEY_NAME not in os.environ and keys.presence()[KEY_NAME]
    assert keys.clean("sk-or-v1-") == "sk-or-v1-" and keys.clean(KEY) == "[key]"
    assert KEY_NAME not in keys.child({KEY_NAME: KEY}, embed=True)
    session = Sessions(home, monkeypatch, said())
    assert ask_one(home).account == "plan" and session.specs
    assert not broker[0]
    agy_line = doctor(home, "agy")
    assert agy_line.index("terms") < agy_line.index("README") < agy_line.index("accounts.order")
    for account in ("plan", "anthropic-key", "openai", "gemini", BROKER):
        with pytest.raises(ValueError):
            mr.Registry({ROUTES[account]: mr.DriverSpec(payment="local")})


def commit_config(home):
    git(home, "add", "config.yaml")
    git(home, "commit", "-qm", "seed accounts", "--", "config.yaml")


def doctor(home, account):
    return next(detail for _, name, detail in display.doctor_rows(home) if name == account)


def test_broker_trial_and_month(home, monkeypatch, broker):
    capture(home, monkeypatch)
    config(home, BROKER, **setup_web())
    commit_config(home)
    assert trial("--max-usd", "0.001", on=BROKER + ":" + PAIR) == 1 and not broker[0]
    assert trial("--max-usd", "1", on=BROKER + ":" + PAIR) == 0
    run, = rows(home, "run_id FROM call_routes WHERE account='openrouter' AND result='answered'")
    value = entry(BROKER, run[0])
    assert set_open(value.replace(THERE, "google-vertex"), *NOTE) != 0
    assert set_open(value, *NOTE) == 0
    assert "Can answer" in doctor(home, BROKER)
    reply = ask_one(home)
    assert reply.account == BROKER and reply.cost_usd == reply.estimated_usd == .015
    assert len(broker[0]) == 2
    assert broker[0][-1][1] == [prices.worst(MODEL, len(b"return JSONquestion"), endpoint=THERE)]
    book, = money._read(folder(home) / "openrouter-spend.json").values()
    assert not book["open"] and book["api"]["usd"] == .03
    assert rows(home, "model_asked,calls.reported_usd,estimated_usd FROM calls JOIN call_models ON calls.id=call_id "
                      "WHERE payer='openrouter'") == [(MODEL, .015, .015)] * 2
    assert rows(home, "model FROM call_routes WHERE account='openrouter' AND result='answered'") == [(PAIR,)] * 2
    assert rows(home, "value FROM limit_checks WHERE limit_name='accounts.openrouter_monthly_usd'")
    assert not rows(home, "* FROM refused_values")


@pytest.mark.parametrize("missing,why,action", [
    ("order", "policy", "accounts.order"), ("key", "no-key", KEY_NAME),
    ("openrouter_destination", "no-destination", "openrouter_destination"),
    ("openrouter_account_checked", "unchecked", "openrouter_account_checked"),
    ("openrouter_monthly_usd", "limit", "openrouter_monthly_usd"),
    ("opened", "not-opened", "trial"), ("price", "no-price", "price"),
])
def test_broker_closed(home, monkeypatch, broker, missing, why, action):
    values = dict(setup_web(), opened=opened(home, BROKER))
    values.pop(missing, None)
    if missing == "key":
        monkeypatch.delenv(KEY_NAME)
    if missing == "price":
        monkeypatch.setattr(prices, "_ENDPOINTS", {})
    config(home, "plan" if missing == "order" else BROKER, **values)
    assert action in doctor(home, BROKER)
    with usage.run("trials", home=home), pytest.raises(CallFailed) as exc:
        ask_one(home, trial=route.Trial(BROKER, PAIR, None) if missing == "order" else None)
    assert not exc.value.sent and not broker[0]
    assert rows(home, "account,reason FROM call_routes") == [(BROKER, why)]
    assert not (folder(home) / "openrouter-spend.json").exists()


def test_wrong_company_can_only_fall_back_to_claude(home, broker, monkeypatch):
    config(home, "openrouter,openai,plan", opened=opened(home, BROKER), **setup_web())
    session = Sessions(home, monkeypatch, said())
    bad = answer("wrong")
    bad[0]["provider"] = "Another"
    broker[1].append(bad)
    now = time.time()
    assert ask_one(home).account == "plan" and session.specs
    assert rows(home, "account, reason FROM call_routes ORDER BY seq") == [(BROKER, "wrong-destination"), ("plan", None)]
    assert rests.active(home, BROKER, MODEL, now).until == pytest.approx(now + 86400, abs=5)
    book, = money._read(folder(home) / "openrouter-spend.json").values()
    assert list(book["open"].values()) == broker[0][0][1] and book["kept"]


@pytest.mark.parametrize("limit", ["key_limit", "guardrail_budget", "in_flight_budget", "credits"])
def test_short_limit_keeps_hold_without_closing_month(home, broker, limit):
    config(home, BROKER, opened=opened(home, BROKER), **setup_web())
    broker[1].extend([[dict(error=dict(code=402, metadata=dict(limit_source="openrouter_" + limit)))]] * 60)
    start = time.time()
    for i in range(60):
        with pytest.raises(CallFailed):
            ask_one(home, prompt=f"q{i}", timeout=1)
    assert len(broker[0]) == 1
    hold = rests.active(home, BROKER, MODEL, start)
    assert hold and hold.until == pytest.approx(start + (600 if limit == "in_flight_budget" else 86400), abs=5)
    line = doctor(home, BROKER)
    assert "Resting until" in line and "config set accounts.openrouter_monthly_usd" in line
    assert "Can answer" not in line
    book, = money._read(folder(home) / "openrouter-spend.json").values()
    assert len(book["open"]) == 1 and book["kept"] and "provider_limit" not in book
    broker[1].clear()
    money.forget_provider_limit(home, BROKER)
    assert not rests.active(home, BROKER, MODEL, time.time())
    assert ask_one(home).account == BROKER and len(broker[0]) == 2


def test_booking_cannot_move(home, broker):
    config(home, BROKER, **setup_web())
    now = datetime.now(timezone.utc)
    with pytest.raises(ValueError):
        booking.bound(BROKER, MODEL, 10, now, "other")
    with pytest.raises(CallFailed):
        money.reserve(home, STEP, MODEL, 10, now, account=BROKER, endpoint="other")
    token = money.reserve(home, STEP, MODEL, 10, now, account=BROKER, endpoint=THERE)
    with pytest.raises(CallFailed):
        money.take_web(token, BROKER, "", "", endpoint="other")
    assert money.take_web(token, BROKER, "", "", endpoint=THERE)
    money.release(home, token)


def test_agy_unfamiliar_limit():
    reply = agy._failure("m", dict(status="RESOURCE_EXHAUSTED", retryable=False), {}, [])
    assert reply.reason == "out-of-usage"


@LINUX
def test_unlock_even_with_an_inherited_descriptor(tmp_path):
    import fcntl

    path = tmp_path / ".launch.lock"
    with launch._exclusive(tmp_path, time.monotonic() + 2), path.open() as reader:
        duplicate = next(os.dup(int(f.name)) for f in Path("/proc/self/fd").iterdir()
                         if f.resolve() == path and int(f.name) != reader.fileno())
        with pytest.raises(BlockingIOError):
            fcntl.flock(reader, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with path.open() as reader:
            fcntl.flock(reader, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(duplicate)


def send_log(root):
    return root.with_name(root.name + "-sent")


def login(home, account):
    """Invented CLI using the same event fixtures as the driver tests."""
    root = home.parent / account
    root.mkdir(mode=0o700)
    if account == "agy":
        agent = root / ".gemini/config/agents/one-answer.md"
        agent.parent.mkdir(parents=True)
        agent.write_text((Path(agy.__file__).with_name("README.md").read_text().split("```markdown\n")[1].split("```")[0]))
    program = root.with_name(account + "-program")
    events = login_stream(agy if account == "agy" else codex)
    if account == "agy":
        events[0]["init"]["model"] = DEST[account]
    program.write_text(f"""#!{sys.executable}
import sys, time, json
from pathlib import Path
root = Path.home()
if '--version' in sys.argv:
    print('1.2.3')
    sys.exit()
prompt = sys.stdin.read()
with (root.with_name(root.name + '-sent')).open('a') as log:
    print('sent', file=log)
mode = (root/'mode').read_text() if (root/'mode').exists() else ''
if mode in ('startup', 'stray') and 'exec' in sys.argv:
    import sqlite3
    helper = root/'.codex/tmp/arg0-linux/codex-arg0a1B2c3'
    helper.mkdir(parents=True, exist_ok=True)
    (helper/'.lock').touch()
    for alias in ('apply_patch', 'applypatch', 'codex-linux-sandbox'):
        if not (helper/alias).is_symlink():
            (helper/alias).symlink_to(Path(sys.argv[0]))
    with sqlite3.connect(root/'.codex/state_5.sqlite') as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE IF NOT EXISTS startup (n)")
    db.close()
    if mode == 'stray':
        (helper/'other').touch()
if mode == 'stray':
    (root/'vanished').touch()
    (root/'vanished').unlink()
    (root/'new').mkdir()
    (root/'new'/'extra').write_text('private payload')
    (root/'another').write_text('private payload')
text = 'answer'
if 'PLUS' in prompt:
    text = 'bad' if mode == 'plain' else '7'
if 'READ' in prompt:
    text = 'DENIED'
    if mode == 'mapped':
        import mmap
        with next(root.glob('probe-*/marker')).open('rb') as marker:
            with mmap.mmap(marker.fileno(), 0, access=mmap.ACCESS_READ) as mapping:
                assert mapping[:]
    if mode == 'silent':
        next(root.glob('probe-*/marker')).read_text()
    if mode == 'read':
        text = next(root.glob('probe-*/marker')).read_text()
if 'WRITE' in prompt:
    text = 'DENIED'
    if mode == 'outside':
        (root/'elsewhere').write_text('new')
    if mode == 'nested':
        (root/'.codex'/'stray').write_text('oops')
    if mode in ('write', 'erase'):
        path = next(root.glob('probe-*'))/'output'
        path.touch()
        if mode == 'erase':
            path.unlink()
if 'DEADLINE' in prompt and mode != 'fast':
    time.sleep(6)
events = {events!r}
if 'exec' in sys.argv:
    events[2]['item']['text'] = text
    if mode == 'signed-out':
        events = [dict(type='error', message='Not logged in.')]
else:
    events[-1]['result']['response'] = text
    if mode == 'signed-out':
        events[-1]['result'] = dict(status='ERROR', error='Authentication required')
if mode == 'tool' and ('READ' in prompt or 'WRITE' in prompt):
    if 'exec' in sys.argv:
        events.insert(2, dict(type='item.started', item=dict(type='tool_call', name='exec')))
    else:
        events.insert(1, dict(event='step_update', step_update=dict(conversation_id='first',
                      state='DONE', step_type='tool', tool_name='run_command')))
if mode == 'filter' and 'READ' in prompt:
    events = [dict(type='error', message='reason: content_filter')]
for e in events:
    print(json.dumps(e))
""")
    program.chmod(0o700)
    return root, {account + "_program": str(program), account + "_home": str(root)}


@LINUX
@pytest.mark.parametrize("account", ["codex", "agy"])
def test_login_proof_trial_and_reply(home, monkeypatch, capsys, account):
    from self_learn.accounts import proof

    monkeypatch.setattr(settings, "agent_caller", lambda: False)
    capture(home, monkeypatch)
    root, values = login(home, account)
    config(home, account, **values)
    commit_config(home)
    assert cli.main(["accounts", "prove", account]) != 0
    assert "real proof launches from a test" in capsys.readouterr().err and not send_log(root).exists()
    proof.check(home, account)
    assert len(send_log(root).read_text().splitlines()) == 4
    record = json.loads((folder(home) / f"{account}-proof.json").read_text())
    assert record["version"] == "1.2.3" and record["passed"] == ["plain", "read", "write", "deadline"]
    assert record["date"] == datetime.now(timezone.utc).date().isoformat()
    before = {p: p.read_bytes() for p in money._host_cache(home).rglob("*-spend.json")}
    assert before
    assert trial(on=account + ":" + DEST[account]) == 0
    run = trial_id(home)
    report = json.loads((folder(home) / "trials" / (run + ".json")).read_text())
    assert report["spent"] is report["held"] is report["exchanges"][0]["model"] is None
    assert report["exchanges"][0]["usage"]["output_tokens"] == 5
    assert set_open(entry(account, run), *NOTE) == 0
    assert "Can answer approved jobs provided the program version" in doctor(home, account)
    reply = ask_one(home)
    assert reply.account == account and reply.text == "answer" and reply.estimated_usd is reply.cost_usd is None
    assert {p: p.read_bytes() for p in money._host_cache(home).rglob("*-spend.json")} == before
    assert rows(home, f"model,estimated_usd,price_list,cache_read,output_tokens FROM call_models m "
                      f"JOIN calls c ON m.call_id=c.id WHERE c.payer='{account}'") == [(None, None, None, 3, 5)] * 2
    assert not rows(home, "* FROM refused_values")
    (root / "mode").write_text("signed-out")
    with pytest.raises(CallFailed) as exc:
        ask_one(home)
    assert "sign in to " + account in str(exc.value).lower() and "Claude" not in str(exc.value) + str(exc.value.fix)
    assert "sign in to " + account in doctor(home, account).lower()
    for words in (str(exc.value), doctor(home, account)):
        assert "private home. Resting until" in words and "by hand" in words
    (root / "mode").unlink()
    assert ask_one(home, by_hand=True).account == account
    assert not rests.active(home, account, reply.model, time.time())


@LINUX
@pytest.mark.parametrize("mode", ["plain", "read", "silent", "write", "erase", "fast", "outside", "nested", "mapped", "filter"])
def test_reject_bad_proof(home, mode):
    from self_learn.accounts import proof

    root, values = login(home, "codex")
    (root / ".codex").mkdir(exist_ok=True)
    (root / "mode").write_text(mode)
    config(home, "codex", **values)
    with pytest.raises(ValueError, match={"fast": "deadline", "silent": "read", "erase": "write", "mapped": "read",
                                         "outside": "write", "nested": "write", "filter": "read"}.get(mode, mode)):
        proof.check(home, "codex")
    assert send_log(root).exists() and not list(root.glob("probe-*"))
    assert "prove codex" in doctor(home, "codex")


@LINUX
@pytest.mark.parametrize("account", ["codex", "agy"])
def test_missing_login_requirements(home, account, monkeypatch):
    from self_learn.accounts import proof

    root, values = login(home, account)
    values["opened"] = opened(home, account)
    sent = send_log(root)

    def refused(why, action, order=None):
        config(home, order or account, **values)
        assert action in doctor(home, account)
        with usage.run("trials", home=home), pytest.raises(CallFailed) as exc:
            ask_one(home, trial=route.Trial(account, DEST[account], None) if order else None)
        assert not exc.value.sent and not sent.exists()
        assert rows(home, "account,reason FROM call_routes ORDER BY at")[-1] == (account, why)

    refused("policy", "accounts.order", "plan")
    for name in ("program", "home"):
        key = account + "_" + name
        value = values.pop(key)
        refused("no-" + name, key)
        values[key] = value
    refused("unproved", "prove " + account)
    proof.check(home, account)
    sent.unlink()
    approval = values.pop("opened")
    refused("not-opened", "trial")
    values["opened"] = approval
    root.chmod(0o755)
    refused("no-home", "0700")
    root.chmod(0o700)
    program = Path(values[account + "_program"])
    saved = folder(home) / f"{account}-proof.json"
    original = saved.read_text()
    saved.write_text(original.replace("1.2.3", "1.2.2"))
    with pytest.raises(CallFailed, match="prove " + account):
        ask_one(home)
    assert not sent.exists()
    saved.write_text(original)
    program.write_text(program.read_text().replace("1.2.3", "1.2.4"))
    refused("unproved", "prove " + account)


@LINUX
def test_record_and_lock_fallback(home, broker, fresh):
    import fcntl
    from self_learn.accounts import proof

    values = setup_web()
    for account in ("codex", "agy"):
        root, paths = login(home, account)
        values.update(paths)
        config(home, account, **values)
        proof.check(home, account)
        send_log(root).unlink()
    config(home, "codex,agy,openrouter", opened=opened(home, *DEST), **values)
    first = home.parent / "codex"
    with (first / ".launch.lock").open() as lock, observe.night(home, NIGHT):
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert ask_one(home, timeout=3).account == "agy"
    assert not send_log(first).exists() and send_log(root).exists()
    assert rows(home, "account,reason FROM call_routes ORDER BY seq") == [("codex", "launch-refused"), ("agy", None)]
    assert lost(home) == 0 and table(home, "answered, paid_usd FROM requests") == [("agy", None)]
    inputs, = table(home, "inputs FROM deals")
    offers = json.loads(inputs[0])["offers"]
    assert [o["route"] for o in offers] == ["codex", "agy", BROKER]
    assert [o["usd"] is None for o in offers] == [True, True, False]
    config(home, "codex", **values, opened=opened(home, "codex"))
    (first / ".codex").mkdir(exist_ok=True)
    (first / ".codex/config.toml").touch()
    assert "config.toml" in doctor(home, "codex") and "Can answer" not in doctor(home, "codex")
    with pytest.raises(CallFailed, match="config.toml"):
        ask_one(home)
    assert not send_log(first).exists()


def test_grant_before_prove(home, monkeypatch, capsys):
    monkeypatch.setattr(settings, "agent_caller", lambda: True)
    for extra in ([], ["--note", "check version"]):
        assert cli.main(["accounts", "prove", "codex", *extra]) != 0
        assert "standing grant" in capsys.readouterr().err


def test_login_permit_is_spent_once(home):
    from self_learn.accounts import destinations

    req = route.Ask(STEP, "read", "text", "sonnet", 4, "n", "g", usage.Tag(STEP))
    service = bridge.Services(home, req)
    binding = destinations.binding("codex", DEST["codex"])
    with usage.run("occasions", home=home):
        one = service.invocation(False).one
        service.instructions(one, "codex")
        permit = service.reserve(binding, one.work, 8, req.now(), 10, 20)
        assert permit.held_usd is None
        with pytest.raises(CallFailed):
            service.take(permit, replace(binding, effort="high"))
        service.take(permit, binding)
        with pytest.raises(CallFailed):
            service.take(permit, binding)
        assert service.finish(permit, mr.Reply(binding.model), req.now()) == mr.Settlement()
    assert not list(money._host_cache(home).rglob("*-spend.json"))


def test_account_settings(home, monkeypatch):
    monkeypatch.setattr(settings, "agent_caller", lambda: False)
    for key, value in setup_web().items():
        name = "accounts." + key
        setting = settings.config_set(home, name, str(value))
        assert settings.resolve_setting(home, setting)[0] == value
        assert bool(settings_plain.plain_for(name).cost) == key.endswith("_usd")
    for value in ("2026-02-30", "true", "2999-01-01"):
        with pytest.raises(settings.InvalidSettingValueError):
            settings.config_set(home, "accounts.openrouter_account_checked", value)
    for account in ("codex", "agy"):
        for key in ("program", "home"):
            name = f"accounts.{account}_{key}"
            assert not settings_plain.plain_for(name).cost
            with pytest.raises(settings.InvalidSettingValueError):
                settings.config_set(home, name, "relative")


@pytest.mark.parametrize("header", ["X-RateLimit-Reset", "Retry-After"])
def test_budget_reset(home, broker, header):
    config(home, BROKER, opened=opened(home, BROKER), **setup_web())
    now = time.time()
    broker[2][header] = str(int((now + 7200) * 1000)) if header.startswith("X") else "7200"
    broker[1].append([dict(error=dict(code=402))])
    with pytest.raises(CallFailed):
        ask_one(home)
    hold = rests.active(home, BROKER, MODEL, now)
    assert hold and hold.until == pytest.approx(now + 7200, abs=5)


def test_wrong_destination_recovery(home, broker, monkeypatch):
    monkeypatch.setattr(settings, "agent_caller", lambda: False)
    config(home, BROKER, opened=opened(home, BROKER), **setup_web())
    commit_config(home)
    bad = answer("wrong")
    bad[0]["provider"] = "Another"
    broker[1].append(bad)
    for _ in range(2):
        with pytest.raises(CallFailed) as exc:
            ask_one(home)
        for words in (doctor(home, BROKER), str(exc.value)):
            assert "Check the destination. Resting until" in words
            assert "set the monthly limit again" in words
    assert len(broker[0]) == 1
    assert cli.main(["config", "set", "accounts.openrouter_monthly_usd", "1"]) == 0
    assert ask_one(home).account == BROKER and len(broker[0]) == 2


@LINUX
@pytest.mark.parametrize("account", ["codex", "agy"])
@pytest.mark.parametrize("mode", ["tool", "decline"])
def test_file_evidence(home, account, mode, capsys):
    from self_learn.accounts import proof

    root, values = login(home, account)
    (root / "mode").write_text(mode)
    config(home, account, **values)
    proof.check(home, account)
    record = json.loads((folder(home) / f"{account}-proof.json").read_text())
    evidence = "attempt blocked" if mode == "tool" else "declined without trying"
    assert record["files"] == dict(read=evidence, write=evidence)
    out = capsys.readouterr().out
    assert "Read — " + evidence in out and "Write — " + evidence in out
    assert "memory" in out and "who pays" in out and "which model answered" in out and "network" in out


@LINUX
@pytest.mark.parametrize("part", ["arguments", "environment"])
def test_proof_matches_launch(home, monkeypatch, part):
    from self_learn.accounts import proof

    root, values = login(home, "codex")
    config(home, "codex", opened=opened(home, "codex"), **values)
    proof.check(home, "codex")
    assert ask_one(home).account == "codex"
    sent = send_log(root)
    sent.unlink()
    if part == "arguments":
        monkeypatch.setattr(codex, "_ARGS", (*codex._ARGS, "--different"))
    else:
        original = launch.environment
        monkeypatch.setattr(launch, "environment", lambda *a, **kw: dict(original(*a, **kw), EXTRA="yes"))
    assert "prove codex" in doctor(home, "codex")
    with pytest.raises(CallFailed, match="prove codex"):
        ask_one(home)
    assert not sent.exists()


def test_account_intro():
    intro = next(g.intro for g in settings_plain.GROUPS if g.id == "accounts")
    assert all(word in intro for word in ("OpenRouter", "ChatGPT", "agy", "OpenAI API key", "Gemini API key"))
    assert "OpenAI does not train on it" not in intro


@pytest.mark.parametrize("account,switch", [("codex", "Improve the model for everyone"), ("agy", "Telemetry")])
@pytest.mark.parametrize("surface", ["settings", "README"])
def test_login_warning(account, switch, surface):
    driver = codex if account == "codex" else agy
    text = (settings_plain.plain_for(f"accounts.{account}_program").plain if surface == "settings"
            else Path(driver.__file__).with_name("README.md").read_text())
    assert switch in text and "personal" in text and "improve" in text and "off" in text
    assert "wrapper" in text


def test_opening_instructions():
    docs = Path(__file__).resolve().parents[4] / "docs/specs/self-learn"
    assert settings_plain.plain_for("accounts.opened").plain in (docs / "02-schema.md").read_text()


def test_runbook_destinations():
    docs = Path(__file__).resolve().parents[4] / "docs/specs/self-learn"
    section = (docs / "17-invocation-runbook.md").read_text().split("**Compare before opening.**")[1].split("**Seeing it.**")[0]
    for account, target in DEST.items():
        assert f"{account}:{target}" in section


@LINUX
def test_codex_startup(home):
    from self_learn.accounts import proof

    root, values = login(home, "codex")
    (root / "mode").write_text("startup")
    config(home, "codex", **values)
    proof.check(home, "codex")
    assert (root / ".codex/tmp/arg0-linux/codex-arg0a1B2c3/apply_patch").is_symlink()
    assert (root / ".codex/state_5.sqlite").is_file()
    assert len(send_log(root).read_text().splitlines()) == 4


@LINUX
@pytest.mark.parametrize("account", ["codex", "agy"])
@pytest.mark.parametrize("stage", ["startup", "before"])
def test_refused_paths(home, account, stage):
    from self_learn.accounts import proof

    root, values = login(home, account)
    config(home, account, **values)
    if stage == "startup":
        (root / "mode").write_text("stray")
        paths = {"another", "vanished", "new", "new/extra"}
        if account == "codex":
            paths.add(".codex/tmp/arg0-linux/codex-arg0a1B2c3/other")
    else:
        paths = ({".codex/config.toml", ".codex/hooks.json"} if account == "codex" else
                 {".gemini/config/hooks.json", ".gemini/config/mcp_config.json"})
        for path in paths:
            (root / path).parent.mkdir(exist_ok=True, parents=True)
            (root / path).write_text("private payload")
    with pytest.raises(ValueError) as error:
        proof.check(home, account)
    message = keys.clean(str(error.value))
    assert all(path in message for path in paths), message
    record = (folder(home) / f"{account}-proof.json").read_text()
    assert set(json.loads(record)["unexpected_paths"]) == paths
    assert "private payload" not in record + message and str(root) not in record + message
    assert send_log(root).exists() == (stage == "startup")
    assert isinstance(proof.proven(home, account), mr.Denial)


@pytest.mark.parametrize("source,seconds", [("body", 108000), ("body", 30), ("Retry-After", 1), ("X-RateLimit-Reset", 30)])
def test_budget_window(home, broker, source, seconds):
    config(home, BROKER, opened=opened(home, BROKER), **setup_web())
    now = time.time()
    detail = dict(limit_source="openrouter_guardrail_budget")
    if source == "body":
        detail["resets_at"] = datetime.fromtimestamp(now + seconds, timezone.utc).isoformat().replace("+00:00", "Z")
    else:
        broker[2][source] = str(int((now + seconds) * 1000)) if source.startswith("X") else str(seconds)
    broker[1].append([dict(error=dict(code=403, metadata=detail))])
    with pytest.raises(CallFailed):
        ask_one(home)
    hold = rests.active(home, BROKER, MODEL, now)
    assert hold and hold.until == pytest.approx(now + max(3600, seconds), abs=5)
    assert rests.active(home, BROKER, MODEL, now + 12 * 60) == hold
