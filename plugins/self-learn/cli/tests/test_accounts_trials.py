"""The only way a kept conversation may leave this machine is an explicit trial."""

# ruff: noqa: F401,F811
import copy
import json
import io
import os
import time
from pathlib import Path
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from test_accounts_route import ask_one, rows, Sessions, said, failed, home, private, OK, OA, OPEN, GOOGLE, BUSY, config

from self_learn import cli, settings, usage
from self_learn.accounts import additions, keys, money, https, prices

STEP = "occasions.read"
SECRET = "ghp_" + "uR7PtB4x2" * 4


def folder(home):
    return money._host_cache(home) / "accounts"


def capture(home, monkeypatch, count=1):
    Sessions(home, monkeypatch, *(said("Earlier answer " + str(i)) for i in range(count)))
    for i in range(count):
        ask_one(home, prompt=f"Question {i}")


def test_kept_newest_private_cleaned_and_expiring(home, monkeypatch):
    capture(home, monkeypatch, 31)
    samples = folder(home) / "samples" / STEP
    files = sorted(samples.glob("*.json"))
    assert len(files) == 30
    assert {json.loads(p.read_text())["prompt"] for p in files} == {f"Question {n}" for n in range(1, 31)}
    if os.name != "nt":
        assert not samples.stat().st_mode & 0o077
        assert all(not p.stat().st_mode & 0o077 for p in files)
    monkeypatch.setenv(keys.OPENAI, "synthetic-value")
    Sessions(home, monkeypatch, said("echo synth"))
    ask_one(home)
    assert "synth" not in "".join(p.read_text() for p in samples.glob("*.json"))
    from self_learn.accounts import exchanges

    now = time.time()
    exchanges.prune(home, now=now + 30 * 86400 + 1)
    assert not list(samples.glob("*.json"))


def test_no_sensitive_sample_or_capture_when_off(home, monkeypatch):
    session = Sessions(home, monkeypatch, said(), said(), said(SECRET))
    ask_one(home, prompt=SECRET)
    ask_one(home, instructions=SECRET)
    ask_one(home)
    assert session.specs[0].prompt == SECRET
    monkeypatch.setenv("SELF_LEARN_SDK_CAPTURE_SESSIONS", "0")
    ask_one_disabled = Sessions(home, monkeypatch, said())
    ask_one(home)
    assert ask_one_disabled.specs and not list((folder(home) / "samples").rglob("*.json"))


def test_sample_readers_are_confined_to_trial():
    import ast
    from self_learn import accounts

    root = Path(accounts.__file__).parent.parent
    ui = root.parents[2] / "ui/src/self_learn_ui"
    assert ui.is_dir()
    paths, callers, readers = set(), set(), set()
    for package in (root, ui):
        for file in package.rglob("*.py"):
            tree = ast.parse(file.read_bytes())
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and node.value == "samples":
                    paths.add(file)
                if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("exchanges"):
                    if any(name.name in {"select", "*"} for name in node.names):
                        callers.add(file)
                if isinstance(node, ast.Attribute) and node.attr == "select":
                    if ast.unparse(node.value).split(".")[-1] == "exchanges":
                        callers.add(file)
            if file == root / "accounts/exchanges.py":
                for func in tree.body:
                    if isinstance(func, ast.FunctionDef):
                        for node in ast.walk(func):
                            if isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] in {
                                "open",
                                "open_regular",
                                "read_text",
                                "read_bytes",
                            }:
                                readers.add(func.name)
    assert paths == {root / "accounts/exchanges.py"}
    assert callers == {root / "accounts/trials.py"}
    assert readers == {"select"}


@pytest.fixture
def web(home, monkeypatch):
    monkeypatch.setattr(settings, "agent_caller", lambda: False)
    monkeypatch.setenv(keys.OPENAI, "madeup-api-credential")
    monkeypatch.setenv(keys.GEMINI, "madeup-gemini-credential")
    from self_learn.accounts import route

    monkeypatch.setattr(route, "_sleep", lambda _: None)
    responses, requests = [], []

    @contextmanager
    def send(url, headers, body, deadline, reply):
        requests.append(body)
        reply.on_send()  # as `https._post` does, once connected
        reply.sent = True
        status, events, headers = responses.pop(0)
        stream = io.BytesIO(
            (
                "".join("data: " + json.dumps(e) + "\n\n" for e in events) if status == 200 else json.dumps(events)
            ).encode()
        )
        yield SimpleNamespace(status=status, headers=headers, read=stream.read, readline=stream.readline)

    monkeypatch.setattr(https, "open_response", send)
    return responses, requests


def trial(*args, on="openai:" + OPEN):
    return cli.main(["accounts", "trial", STEP, "--on", on, *args])


def test_trial_defaults_to_five_only_named_model_no_reference_in_prompt(home, monkeypatch, web, capsys):
    capture(home, monkeypatch, 6)
    web[0].extend([OK] * 5)
    assert trial() == 0
    assert [body["input"][1]["content"] for body in web[1]] == [f"Question {i}" for i in range(5, 0, -1)]
    assert "Earlier answer" not in json.dumps(web[1])
    assert all(
        b["model"] == OPEN and b["input"][0] == dict(role="developer", content=additions.told(STEP, "openai", "return JSON")) and "tools" not in b
        for b in web[1]
    )
    assert (
        rows(home, "job,step,payer,ending FROM calls WHERE job='trials'")
        == [("trials", STEP, "openai", "answered")] * 5
    )
    (run,) = rows(home, "id FROM runs WHERE job='trials'")
    file = folder(home) / "trials" / f"{run[0]}.json"
    assert "Earlier answer 5" in file.read_text() and "hello" in file.read_text()
    if os.name != "nt":
        assert file.stat().st_mode & 0o077 == 0
    assert not (home / "config.yaml").exists() and not (folder(home) / "approved.json").exists()
    assert "5 answered" in capsys.readouterr().out
    from self_learn.accounts import exchanges

    exchanges.prune(home, now=time.time() + 31 * 86400)
    assert not file.exists()


@pytest.mark.parametrize("why", ["outside", "off", "limit", "blocked", "unknown", "rest", "subscription"])
def test_trial_never_falls_back(home, monkeypatch, web, why):
    capture(home, monkeypatch)
    sentinel = Sessions(home, monkeypatch, said())
    if why == "outside":
        config(home, "plan")
    if why == "subscription":
        (home / "config.yaml").write_text("occasions:\n  route: subscription\n")
    if why == "limit":
        config(home, "openai,plan", openai_monthly_usd=0)
    if why == "rest":
        from self_learn.accounts import rests

        rests.leave(home, "openai", "busy", time.time() + 60)
    if why == "blocked":
        web[0].append((200, [{"type": "response.refusal.delta"}], {}))
    if why == "unknown":
        web[0].append((400, {"error": {"code": "new-code"}}, {}))
    assert trial(on=("gemini:" + GOOGLE if why == "off" else "openai:" + OPEN)) != 0
    assert not sentinel.specs and len(web[1]) == int(why in ("blocked", "unknown"))
    assert not (folder(home) / "approved.json").exists()
    assert rows(home, "ending FROM calls WHERE job='trials'") == [("failed" if web[1] else "not-started",)]


@pytest.mark.parametrize("retry", [True, False])
def test_trial_ceiling_counts_what_a_call_cost_or_the_most_it_could_have(home, monkeypatch, web, capsys, retry):
    """The ceiling fits one call and not a cent more. A call that failed without saying what it cost fills it too."""
    capture(home, monkeypatch, 2)
    web[0].extend([BUSY if retry else OK, OK])
    amount = prices.worst(OPEN, len(additions.told(STEP, "openai", "return JSON") + "Question 1"))
    assert trial("--max-usd", str(amount)) != 0
    assert len(web[1]) == 1 and "--max-usd" in capsys.readouterr().out


def test_trial_goes_on_while_the_real_cost_leaves_room(home, monkeypatch, web, capsys):
    """Five calls whose worst cases come to far more than the ceiling, and whose real cost does not."""
    capture(home, monkeypatch, 5)
    web[0].extend([OK] * 5)
    worst = prices.worst(OPEN, len(additions.told(STEP, "openai", "return JSON") + "Question 1"))
    assert trial("--max-usd", str(1.5 * worst)) == 0
    assert len(web[1]) == 5 and "5 answered" in capsys.readouterr().out
    (path,) = (folder(home) / "trials").glob("*.json")
    saved = json.loads(path.read_text())
    (month,) = json.loads((folder(home) / "openai-spend.json").read_text()).values()
    assert 0 < float(saved["spent"]) == pytest.approx(month["api"]["usd"]) and float(saved["held"]) == 0


def test_trial_stops_when_the_real_cost_reaches_the_ceiling(home, monkeypatch, web, capsys):
    capture(home, monkeypatch, 5)
    dear = copy.deepcopy(OK)
    dear[1][-1]["response"]["usage"].update(output_tokens=30_000, total_tokens=30_000 + OA["input_tokens"])
    web[0].extend([dear] * 5)
    worst = prices.worst(OPEN, len(additions.told(STEP, "openai", "return JSON") + "Question 1"))
    assert trial("--max-usd", str(2.2 * worst)) != 0
    (path,) = (folder(home) / "trials").glob("*.json")
    assert len(web[1]) == 3 and 0 < float(json.loads(path.read_text())["spent"]) <= 2.2 * worst
    assert "--max-usd" in capsys.readouterr().out


@pytest.mark.parametrize("cap", [True, False])
def test_a_call_dearer_than_its_booking_ends_the_trial_as_failed(home, monkeypatch, web, capsys, cap):
    """The provider reports far more input than the text can hold. The charge is kept whole, answer or not."""
    capture(home, monkeypatch, 2)
    beyond = copy.deepcopy(OK)
    beyond[1][-1]["response"]["usage"].update(output_tokens=59_000, total_tokens=59_000 + OA["input_tokens"])
    web[0].extend([beyond, OK])
    worst = prices.worst(OPEN, len(additions.told(STEP, "openai", "return JSON") + "Question 1"))
    assert trial("--count", "1" if cap else "2", *(["--max-usd", str(worst)] if cap else [])) == 1
    out = capsys.readouterr().out
    assert len(web[1]) == 1 and "1 answered" in out and "more than the most" in out
    (path,) = (folder(home) / "trials").glob("*.json")
    saved = json.loads(path.read_text())
    (month,) = json.loads((folder(home) / "openai-spend.json").read_text()).values()
    assert float(saved["spent"]) == pytest.approx(month["api"]["usd"]) and float(saved["spent"]) > worst
    assert saved["over_booking"] and rows(home, "job_status FROM runs WHERE job='trials'") == [("failed",)]


def test_which_steps_have_an_addition():
    assert set(additions._TEXT) == {("occasions.read", "openai"), ("occasions.judge", "openai")}
    for (step, account), text in additions._TEXT.items():
        assert text.strip() and additions.told(step, account, "Rules") == "Rules\n\n" + text


@pytest.mark.parametrize("own", ["return JSON", "return JSON\n\n"])
def test_an_addition_reaches_only_its_step_and_account(home, monkeypatch, web, own):
    """After the instructions, once, booked with them, and never in a Claude session or a kept exchange.
    The comparison keeps the step's own text to the last byte, whether or not the file had the addition."""
    monkeypatch.setattr(additions, "_TEXT", {(STEP, "openai"): "Hold back."})
    session = Sessions(home, monkeypatch, said())
    ask_one(home, instructions=own)
    assert session.specs[0].doctrine == own
    (kept,) = (folder(home) / "samples" / STEP).glob("*.json")
    sample = json.loads(kept.read_text())
    assert sample["instructions"] == own
    booked, real = [], money.reserve
    monkeypatch.setattr(money, "reserve", lambda *a, **k: booked.append(a[3]) or real(*a, **k))
    web[0].extend([OK, OK])
    assert trial() == 0
    sent = own + "\n\nHold back."
    kept.write_text(json.dumps(dict(sample, instructions=sent)))
    assert trial() == 0
    assert [body["input"][0]["content"] for body in web[1]] == [sent] * 2
    assert booked == [len(sent + "question")] * 2
    saved = [json.loads(p.read_text())["exchanges"][0] for p in (folder(home) / "trials").glob("*.json")]
    assert [(x["instructions"], x["addition"]) for x in saved] == [(own, "Hold back.")] * 2
    assert additions.told("occasions.check", "openai", "x") == additions.told(STEP, "gemini", "x") == "x"


def test_agent_requires_standing_grant_note_and_bound(home, monkeypatch, web):
    from self_learn import grants

    capture(home, monkeypatch)
    monkeypatch.setattr(settings, "agent_caller", lambda: True)
    note = ["--note", "Compare two readings"]
    cap = ["--max-usd", "1"]
    assert trial(*note, *cap) != 0
    monkeypatch.setattr(grants, "active", lambda _: SimpleNamespace(statement="stmt-fiction", verbatim="A grant"))
    assert trial(*note) != 0 and trial(*cap) != 0
    assert not web[1]
    web[0].append(OK)
    assert trial(*note, *cap) == 0 and len(web[1]) == 1


def test_trial_file_validates_all_before_send_and_rescans(home, monkeypatch, web, tmp_path):
    capture(home, monkeypatch)
    saved = json.loads(next((folder(home) / "samples" / STEP).glob("*.json")).read_text())
    p = tmp_path / "trial"
    for bad in [
        dict(saved, step="talk.fix"),
        dict(saved, tier="none"),
        dict(saved, prompt=SECRET),
        dict(saved, instructions=keys.get(keys.OPENAI)),
        dict(saved, options={"wants_json": "yes"}),
    ]:
        p.write_text(json.dumps([saved, bad]))
        assert trial("--file", str(p)) != 0
        assert not web[1]
    for value in [saved, [saved]]:
        p.write_text(json.dumps(value))
        web[0].append(OK)
        assert trial("--file", str(p)) == 0
    assert len(web[1]) == 2


@pytest.mark.parametrize(
    "flags", [("--max-usd", "nan"), ("--max-usd", "inf"), ("--max-usd", "-1"), ("--count", "31"), ("--count", "0")]
)
def test_invalid_bounds_never_send(home, monkeypatch, web, flags):
    capture(home, monkeypatch)
    assert trial(*flags) != 0 and not web[1]


def set_open(value, *args):
    return cli.main(["config", "set", "accounts.opened", value, *args])


def trial_id(home):
    return rows(home, "id FROM runs WHERE job='trials'")[-1][0]


def entry(run, step=STEP, level="standard", model=OPEN):
    return f"{step}:{level}=openai:{model}@{run}"


NOTE = ["--note", "I compared both answers and accepted this model."]


def test_opening_requires_judgement_and_exact_evidence(home, monkeypatch, web, capsys):
    capture(home, monkeypatch, 2)
    web[0].extend([OK, (400, {"error": {"code": "invalid_request"}}, {})])
    assert trial() != 0
    run = trial_id(home)
    text = capsys.readouterr().out
    assert "1 answered, 1 failed" in text and "bad-request" in text
    assert "bad-request" in (folder(home) / "trials" / f"{run}.json").read_text()
    yes = entry(run)
    assert set_open(yes) != 0
    for bad in [
        entry("b" * 32),
        entry(run, step="talk.question"),
        entry(run, level="small"),
        entry(run, model="gpt-6-luna"),
        entry(run, step="mine.read"),
        yes + "," + yes,
        yes + ",bogus",
        yes.replace("openai", "gemini"),
    ]:
        assert set_open(bad, *NOTE) != 0
        assert not (home / "config.yaml").exists() and not (folder(home) / "approved.json").exists()
    assert set_open(yes, *NOTE) == 0
    text = capsys.readouterr().out
    assert "1 answered, 1 failed" in text and "bad-request" in text
    proof = folder(home) / "approved.json"
    if os.name != "nt":
        assert not proof.stat().st_mode & 0o077
    web[0].append(OK)
    assert ask_one(home).account == "openai"
    original = proof.read_bytes()
    for altered in [b"{}", original.replace(run.encode(), b"0" * 32), b"broken"]:
        proof.write_bytes(altered)
        Sessions(home, monkeypatch, said())
        assert ask_one(home).account == "plan"
    proof.unlink()
    assert set_open(yes, *NOTE) == 0
    assert proof.exists()
    assert cli.main(["config", "unset", "accounts.opened"]) == 0
    config(home, "openai,plan", opened=yes)
    Sessions(home, monkeypatch, said())
    assert ask_one(home).account == "plan"


def test_failed_or_wrong_model_alone_never_proves_a_route(home, monkeypatch, web):
    capture(home, monkeypatch)
    wrong = copy.deepcopy(OK)
    wrong[1][-1]["response"]["model"] = "gpt-6-luna"
    for response in [wrong, (400, {}, {})]:
        web[0].append(response)
        assert trial() != 0 and set_open(entry(trial_id(home)), *NOTE) != 0
    assert not (home / "config.yaml").exists() and not (folder(home) / "approved.json").exists()


def test_sample_bodies_opened_only_by_explicit_trial(home, monkeypatch, web):
    import builtins
    from self_learn.accounts import exchanges

    capture(home, monkeypatch)
    root = folder(home) / "samples"
    reads = []

    def watch(opener):
        def watched(path, *args, **kwargs):
            mode = args[0] if args else kwargs.get("flags", kwargs.get("mode", "r"))
            if isinstance(path, (str, Path)) and root in Path(path).parents and Path(path).suffix == ".json":
                reading = mode & os.O_ACCMODE != os.O_WRONLY if isinstance(mode, int) else "r" in mode or "+" in mode
                if reading:
                    reads.append(Path(path))
            return opener(path, *args, **kwargs)

        return watched

    for module in (io, builtins, os):
        monkeypatch.setattr(module, "open", watch(module.open))
    capture(home, monkeypatch)
    exchanges.prune(home)
    assert cli.main(["doctor", "accounts"]) == 0
    assert cli.main(["usage", "status"]) == 0
    assert cli.config_rows(home)
    assert not reads
    web[0].append(OK)
    assert trial("--count", "1") == 0
    assert reads == [max((root / STEP).glob("*.json"))]


def test_gemini_trial_only_sends_the_question_to_the_named_model(home, monkeypatch, web):
    from test_accounts_clients import start, complete, GG

    capture(home, monkeypatch)
    config(home, "gemini,plan", gemini_paid_project=True)
    web[0].append((200, [start("New reply"), complete("gemini", GG)], {}))
    assert trial(on="gemini:" + GOOGLE) == 0
    (request,) = web[1]
    assert request["model"] == GOOGLE and request["input"] == "Question 0"
    assert request["system_instruction"] == "return JSON" and request["store"] is False
    assert "Earlier answer" not in json.dumps(request)
    assert rows(home, "payer,ending FROM calls WHERE job='trials'") == [("gemini", "answered")]
    assert not (folder(home) / "approved.json").exists()


def test_reissuing_an_approval_keeps_the_judgement_even_if_setting_is_unchanged(home, monkeypatch, web):
    capture(home, monkeypatch)
    web[0].append(OK)
    assert trial() == 0
    setting = entry(trial_id(home))
    assert set_open(setting, *NOTE) == 0
    proof = folder(home) / "approved.json"
    proof.unlink()
    why = "After another comparison I accept both readings."
    assert set_open(setting, "--note", why) == 0
    assert why in proof.read_text()


def test_real_trial_survives_a_waiting_file_but_no_other_job_can_try(home, monkeypatch, web):
    from self_learn.accounts import route
    from self_learn.accounts.errors import CallFailed
    from self_learn.usage import db
    from test_usage_db import _busy

    capture(home, monkeypatch)
    with usage.run("occasions", home=home), pytest.raises(CallFailed, match="Only an accounts trial"):
        ask_one(home, trial=route.Trial("openai", OPEN, None))
    assert not web[1]
    web[0].append(OK)
    monkeypatch.setattr(db, "DEADLINE_SECS", 0.15)
    with _busy(home):
        assert trial() == 0
        assert db.waiting(home)
    db.drain(home)
    assert not db.waiting(home)
    assert rows(home, "step,payer,ending FROM calls WHERE job='trials'") == [(STEP, "openai", "answered")]
    assert set_open(entry(trial_id(home)), *NOTE) == 0


def test_empty_opened_closes_without_a_judgement(home, monkeypatch, web):
    capture(home, monkeypatch)
    web[0].append(OK)
    assert trial() == 0
    assert set_open(entry(trial_id(home)), *NOTE) == 0
    assert set_open("") == 0
    assert not (folder(home) / "approved.json").exists()
    Sessions(home, monkeypatch, said())
    assert ask_one(home).account == "plan"


@pytest.mark.parametrize("sent", [False, True])
@pytest.mark.parametrize("which", ["SIGINT", "SIGTERM"])
def test_stopped_trial_keeps_completed_answers(home, monkeypatch, web, capsys, which, sent):
    import signal

    capture(home, monkeypatch, 3)
    web[0].extend([OK, OK, OK])
    previous = signal.getsignal(getattr(signal, which))
    snapshots = []
    real = https.open_response

    def stop():
        snapshots.extend(json.loads(p.read_text()) for p in (folder(home) / "trials").glob("*.json"))
        # Never deliver a terminating signal to pytest without the product handler.
        handler = signal.getsignal(getattr(signal, which))
        assert callable(handler) and handler is not previous
        signal.raise_signal(getattr(signal, which))

    @contextmanager
    def interrupt(*args):
        third = len(web[1]) == 2
        if third and not sent:
            stop()
        with real(*args) as response:
            if third:
                stop()
            yield response

    monkeypatch.setattr(https, "open_response", interrupt)
    assert trial() == (130 if which == "SIGINT" else 143)
    assert signal.getsignal(getattr(signal, which)) is previous
    assert len(snapshots) == 1 and [x["reply"] for x in snapshots[0]["exchanges"]] == ["hello", "hello"]
    run, ending, ended = rows(home, "id,ending,ended_at FROM runs WHERE job='trials'")[0]
    assert ending == "interrupted" and ended
    saved = json.loads((folder(home) / "trials" / f"{run}.json").read_text())
    assert saved["exchanges"][2]["failure"] == "interrupted" and saved["interrupted"]
    text = additions._TEXT[STEP, "openai"]
    assert [x.get("addition") for x in saved["exchanges"]] == [text, text, text if sent else None]
    assert "cut short" in capsys.readouterr().out
    assert set_open(entry(run), *NOTE) == 0
    assert "cut short" in capsys.readouterr().out


def test_unknown_family_cannot_spoil_the_batch(home, monkeypatch, web):
    capture(home, monkeypatch)
    Sessions(home, monkeypatch, said())
    assert ask_one(home, model="unlisted", prompt="No tier").account == "plan"
    web[0].append(OK)
    assert trial() == 0
    assert len(web[1]) == 1 and "No tier" not in json.dumps(web[1])


def test_stop_during_save_finishes_it_and_prevents_the_next_send(home, monkeypatch, web):
    import signal
    from self_learn.accounts import exchanges

    capture(home, monkeypatch, 2)
    web[0].extend([OK, OK])
    real = exchanges.save
    original = signal.getsignal(signal.SIGTERM)

    def stopped(*args):
        if signal.getsignal(signal.SIGTERM) is not original:
            signal.raise_signal(signal.SIGTERM)
        return real(*args)

    monkeypatch.setattr(exchanges, "save", stopped)
    assert trial() == 143 and len(web[1]) == 1
    run, ending = rows(home, "id,ending FROM runs WHERE job='trials'")[0]
    assert ending == "interrupted"
    saved = json.loads((folder(home) / "trials" / f"{run}.json").read_text())
    assert saved["interrupted"] and saved["exchanges"][0]["reply"] == "hello"


def test_trial_reuses_only_matching_instructions_and_prices_the_returned_counts(home, web):
    shared = "Report JSON. " * 1800
    samples = [dict(step=STEP, tier="standard", instructions=instructions, prompt=f"Question {n}",
                    options=dict(wants_json=True, timeout=30), answer="reference")
               for n, instructions in enumerate([shared, shared, "Different instructions. " * 1000])]
    path = home / "batch.json"
    path.write_text(json.dumps(samples))
    for read, write in [(0, 6000), (6000, 0), (0, 0)]:
        reply = copy.deepcopy(OK)
        reply[1][-1]["response"]["usage"]["input_tokens_details"] = dict(cached_tokens=read, cache_write_tokens=write)
        web[0].append(reply)
    assert trial("--file", str(path)) == 0
    assert len(web[1]) == 3
    for body in web[1][:2]:
        assert body["prompt_cache_options"] == {"mode": "explicit"}
        assert body["input"][0] == dict(role="developer", content=[
            dict(type="input_text", text=additions.told(STEP, "openai", shared), prompt_cache_breakpoint={"mode": "explicit"})
        ])
    assert web[1][2]["input"][0]["content"] == additions.told(STEP, "openai", samples[2]["instructions"])
    assert [b["input"][1] for b in web[1]] == [dict(role="user", content=s["prompt"]) for s in samples]
    (saved,) = (folder(home) / "trials").glob("*.json")
    expected = (24000 * 2 + 6000 * 2.5 + 6000 * .1 + 3 * 1186 * 10) / 1e6
    assert float(json.loads(saved.read_text())["spent"]) == pytest.approx(expected)
    (month,) = json.loads((folder(home) / "openai-spend.json").read_text()).values()
    assert month["api"]["usd"] == pytest.approx(expected)


def test_trial_marks_only_the_repeated_project_list(home, web):
    from self_learn.occasions import READER_OPENING

    opening = READER_OPENING + "\nRead the pieces.\n\n=== LESSONS OF ONE PROJECT, only for P1\n"
    samples = [dict(step=STEP, tier="standard", instructions="Shared. " * 1200,
                    prompt=opening + project + f"\n\n=== PIECE P1\nwork {n}",
                    options=dict(wants_json=True, timeout=30), answer="reference")
               for n, project in enumerate(["door", "door", "window"])]
    path = home / "batch.json"
    path.write_text(json.dumps(samples))
    web[0].extend([OK] * 3)
    assert trial("--file", str(path)) == 0
    for body in web[1][:2]:
        prefix, rest = body["input"][1]["content"]
        assert prefix == dict(type="input_text", text=opening + "door", prompt_cache_breakpoint={"mode": "explicit"})
        assert "=== PIECE" in rest["text"] and "prompt_cache_breakpoint" not in rest
    assert web[1][-1]["input"][1]["content"] == samples[-1]["prompt"]


def test_accounts_has_no_import_from_occasions():
    import ast
    from self_learn import accounts

    files = list(Path(accounts.__file__).parent.rglob("*.py"))
    assert any(p.name == "trials.py" for p in files)
    for path in files:
        for node in ast.walk(ast.parse(path.read_bytes())):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [alias.name for alias in node.names]
                if isinstance(node, ast.ImportFrom) and node.module:
                    names.append(node.module)
                assert all("occasions" not in name.split(".") for name in names), path


@pytest.mark.parametrize("later", [False, True])
@pytest.mark.parametrize("short", [False, True])
def test_trial_splits_the_prompt_the_reader_actually_builds(home, web, later, short):
    from self_learn.occasions import reader

    lessons = SimpleNamespace(scope=lambda _: {"shop"}, of_project={"shop": ["local"]},
                              row=lambda _: "Check the till.", placed_after=lambda _: {"late"} if later else set())
    pieces = [SimpleNamespace(id=str(n), cwd="shop", kind="typed", text=f"work {n}") for n in range(2)]
    opening = reader._opening([pieces[0]], lessons)
    samples = [dict(step=STEP, tier="standard", instructions="Shared. " * 1200,
                    prompt=reader._prompt([piece], lessons, opened={piece.id: ["local"]} if short else None),
                    options=dict(wants_json=True, timeout=30),
                    answer="reference") for piece in pieces]
    path = home / "batch.json"
    path.write_text(json.dumps(samples))
    web[0].extend([OK, OK])
    assert trial("--file", str(path)) == 0
    assert len(web[1]) == 2 and "Check the till." in opening
    for body, sample in zip(web[1], samples, strict=True):
        prefix, rest = body["input"][1]["content"]
        assert prefix == dict(type="input_text", text=opening, prompt_cache_breakpoint={"mode": "explicit"})
        assert prefix["text"] + rest["text"] == sample["prompt"]
        assert ("late" in rest["text"]) == later
        assert ("STILL OPEN" in rest["text"]) == short
