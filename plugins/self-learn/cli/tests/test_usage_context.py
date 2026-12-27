"""S-291: every model call says which step of which run it is."""

from __future__ import annotations

from drafting_rollback import drafting_enabled  # noqa: F401
import ast
import dataclasses
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from self_learn import attribution, ask, invocation, job_days, lesson_title_job, miner, script_box, serve, skill_scripts, steward, summarise, usage, worker
from self_learn.index import cli as index_cli
from self_learn.index import textquery
from self_learn.index.gemini import GeminiEmbedder
from self_learn.mining import engine
from self_learn.occasions import answers
from self_learn.occasions import job as occasions_job
from self_learn.overseer import run as overseer_run
from self_learn.portrait import call as portrait_call
from self_learn.portrait import discuss, findings_write, fit, framing, page
from self_learn.portrait import job as portrait_job
from self_learn.portrait import reader as portrait_reader

CLI = Path(usage.__file__).resolve().parents[1]
UI = CLI.parents[2] / "ui" / "src" / "self_learn_ui"
SPECS = {"SessionSpec", "TextOnlySpec"}


def _name(call: ast.Call) -> str:
    return call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")


def _calls(*roots: Path):
    for root in roots:
        files = sorted(root.rglob("*.py"))
        assert files, root
        for path in files:
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Call):
                    yield path.relative_to(root).as_posix(), node


def _untagged(call: ast.Call) -> str | None:
    """What is wrong with the tag of a session built here, if anything."""
    tag = next((k.value for k in call.keywords if k.arg == "usage"), None)
    if not isinstance(tag, ast.Call):
        return "it has no usage="
    if _name(tag) == "tag_for":  # the You page's, checked below
        return None
    steps = [n.value for n in ast.walk(tag) if isinstance(n, ast.Constant) and isinstance(n.value, str) and "." in n.value]
    if _name(tag) not in ("Tag", "tag") or not steps:
        return "its usage= is no Tag that names a step"
    return next((f"{s} is no known step" for s in steps if s not in usage.STEPS), None)


def test_every_session_names_the_step_it_is_for():
    specs = [(where, node) for where, node in _calls(CLI, UI) if _name(node) in SPECS]
    assert len(specs) >= 14  # the ones there were when this was written
    assert {f"{where}:{node.lineno}": why for where, node in specs if (why := _untagged(node))} == {}


@pytest.mark.parametrize("source", [
    "SessionSpec(surface='ask')", "SessionSpec(usage=None)", "SessionSpec(usage=Tag(step))",
    "SessionSpec(usage=usage.Tag('steward.dream'))", "TextOnlySpec(usage='steward.decide')",
])
def test_the_check_above_sees_a_session_without_a_step(source):
    assert _untagged(next(n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call)))


def test_a_model_session_starts_in_two_places_only():
    """A third would go unrecorded."""
    assert [where for where, node in _calls(CLI, UI) if _name(node) == "ClaudeSDKClient"] == [
        "invocation_sdk/backend.py", "engine/sdk.py"]


def test_every_step_belongs_to_a_job():
    assert {s.job for s in usage.STEPS.values()} <= set(usage.JOBS)
    assert set(job_days.JOBS) <= set(usage.JOBS)  # the names the host gives them


# ------------------------------------------------- the You page's names


def _portrait_names() -> list[str]:
    """How each name given to the You page's model call begins."""
    found = []
    for where, node in _calls(CLI / "portrait"):
        if _name(node) not in ("answer", "model_answer") or not any(k.arg == "task" for k in node.keywords):
            continue
        value = next(k.value for k in node.keywords if k.arg == "name")
        text = ast.unparse(value)
        if where == "reader.py":
            assert text == "name"
            found.append("read-1-0")
        elif where == "fit.py":
            found += [f"{s.name}-1-1" for s in fit._STEPS]
        elif where == "findings_write.py":
            found += [f"findings-{which}-1-1" for which in findings_write.TASKS]
        elif text.startswith("f'{name}"):
            found.append("discuss-ab-1-fix")
        elif where == "discuss.py" and text == "name":
            found.append("discuss-ab-1")
        else:
            assert isinstance(value, ast.JoinedStr) and isinstance(value.values[0], ast.Constant), (where, text)
            found.append(f"{value.values[0].value}1-1")
    return found


def test_every_name_on_the_you_page_has_a_step():
    names = _portrait_names()
    assert len(names) >= 20
    steps = {n: portrait_call.tag_for(n).step for n in names}
    assert {n: s for n, s in steps.items() if s not in usage.STEPS} == {}
    assert len(set(steps.values())) == len(set(names))  # no two of them fall together


def test_a_name_on_the_you_page_says_which_attempt():
    assert portrait_call.tag_for("distil-ab-3") == usage.Tag("user-model.distil", 3)
    assert portrait_call.tag_for("guess-ab-3") == usage.Tag("user-model.guess", 1)
    assert portrait_call.tag_for("dream-1").step == "dream"  # kept for the recorder to notice


# ------------------------------------------------------------------ runs


def test_a_run_ends_with_what_the_job_returned():
    with usage.run("steward", started_by="agent") as run:
        assert usage.current() is run and run.ended_at is None
        run.result(SimpleNamespace(status="applied", run_id="ab12"))
    assert usage.current() is None and run.ended_at >= run.started_at
    assert (run.status, run.own_id, run.raised) == ("applied", "ab12", None)


@pytest.mark.parametrize("value, status", [(0, "ok"), (3, "exit-3"), ((1, object()), "exit-1"), ({"status": "held"}, "held"),
                                           (None, None), ("text", None), (True, None)])
def test_the_status_is_read_from_every_kind_of_result(value, status):
    with usage.run("ask", started_by="person") as run:
        run.result(value)
    assert run.status == status


def test_a_crash_ends_the_run_and_goes_on():
    with pytest.raises(KeyboardInterrupt):
        with usage.run("ask", started_by="person") as run:
            raise KeyboardInterrupt
    assert run.raised == "KeyboardInterrupt" and run.ended_at and usage.current() is None


def test_a_job_the_host_started_is_one_run_and_may_say_who_asked():
    with usage.run("mine", started_by="host") as outer:
        with usage.run("mine", started_by="person") as inner:
            assert inner is outer
        assert outer.ended_at is None
    assert outer.started_by == "person"


def test_another_job_inside_is_a_run_of_its_own_unless_it_is_only_a_step():
    with usage.run("overseer", started_by="host") as outer:
        with usage.run("worker", started_by="chain") as inner:
            assert inner is not outer and inner.parent_id == outer.id
        with usage.run("scripts", alone=False) as step:
            assert step is outer
    assert outer.job == "overseer"


def test_a_step_inside_another_run_does_not_end_it_its_own_way():
    @usage.as_run("scripts", alone=False)
    def review():
        return {"status": "reviewed"}

    with usage.run("overseer", started_by="host") as outer:
        review()
    assert outer.status is None


@pytest.mark.parametrize("marked, who", [(True, "agent"), (False, "person")])
def test_a_run_nobody_scheduled_is_by_hand(monkeypatch, marked, who):
    monkeypatch.setattr("self_learn.settings.agent_caller", lambda: marked)
    with usage.run("ask") as run:
        pass
    assert run.started_by == who and usage.STARTERS[who][0] is True


# --------------------------------------------------- where each job opens one


class _Reached(Exception):
    pass


def _entry(module, inner, call):
    return pytest.param(module, inner, call, id=f"{module.__name__.split('self_learn.')[-1]}.{inner}")


@pytest.mark.parametrize("module, inner, call", [
    _entry(miner, "_run_job", lambda h: ("mine", lambda: miner.run(h))),
    _entry(miner, "tasks_enabled", lambda h: ("mine", lambda: miner.backfill_tasks(h, days=1))),
    _entry(worker, "_run_job", lambda h: ("worker", lambda: worker.run(h))),
    _entry(steward, "_run", lambda h: ("steward", lambda: steward.run(h, dry_run=True))),
    _entry(overseer_run, "_run_exclusive", lambda h: ("overseer", lambda: overseer_run.run(h, dry_run=True))),
    _entry(portrait_job, "_alone", lambda h: ("user-model", lambda: portrait_job.run(h))),
    _entry(portrait_job, "_alone", lambda h: ("user-model", lambda: portrait_job.refresh_words(h))),
    _entry(findings_write, "_pass", lambda h: ("user-model", lambda: findings_write.run(h, kind="night"))),
    _entry(occasions_job, "_alone", lambda h: ("occasions", lambda: occasions_job.run(h))),
    _entry(lesson_title_job, "_inventory", lambda h: ("titles", lambda: lesson_title_job._only_pass(
        h, limit=1, automatic=False, reports=False, now=0.0))),
    _entry(ask, "_clock", lambda h: ("ask", lambda: ask.run_ask(h, "att-1", "why"))),
    _entry(ask, "_resolve_timeout", lambda h: ("login", lambda: ask.check_login(h))),
    _entry(summarise, "parse_target", lambda h: ("summaries", lambda: summarise.run_summarise(h, "x"))),
    _entry(page, "_words", lambda h: ("talk", lambda: page.ask(h, "why"))),
    _entry(page, "_person_only", lambda h: ("talk", lambda: discuss.say(h, "disc-1", "why"))),
    _entry(discuss, "_path", lambda h: ("talk", lambda: discuss.outcomes(h, "disc-1"))),
    _entry(script_box, "platform_problem", lambda h: ("scripts", lambda: skill_scripts.review(h, "s-1", note="n"))),
    _entry(index_cli.LessonIndex, "open", lambda h: ("index", lambda: index_cli._build(h, SimpleNamespace(no_embed=True)))),
])
def test_each_job_opens_its_run(drafting_enabled, tmp_path, monkeypatch, module, inner, call):
    seen = []

    def stop(*_a, **_k):
        seen.append(usage.current())
        raise _Reached

    monkeypatch.setattr(module, inner, stop)
    job, go = call(tmp_path)
    with pytest.raises(_Reached):
        go()
    assert [run and run.job for run in seen] == [job]
    assert seen[0].raised == "_Reached"


@pytest.mark.parametrize("trigger, who", [("timer", "timer"), ("kick", "chain"), ("serve", "host")])
def test_the_mine_says_who_started_it(tmp_path, monkeypatch, trigger, who):
    seen = []
    monkeypatch.setattr(miner, "_run_job", lambda *_a, **_k: seen.append(usage.current()) or miner.MineResult("idle", "r1"))
    miner.run(tmp_path, trigger=trigger)
    assert (seen[0].started_by, seen[0].status, seen[0].own_id) == (who, "idle", "r1")


def test_a_worker_that_waits_for_a_window_was_started_by_other_work(drafting_enabled, tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(worker, "_run_job", lambda *_a, **_k: seen.append(usage.current()) or worker.RunResult("idle"))
    worker.run(tmp_path, coalesce=True)
    assert (seen[0].started_by, seen[0].status) == ("chain", "idle")


def test_the_host_opens_the_run_of_every_job_it_starts(tmp_path):
    seen = []
    serve.run_one_job(tmp_path, serve.Job("premises", "premises", lambda: seen.append(usage.current())))
    assert (seen[0].job, seen[0].started_by) == ("premises", "host") and seen[0].ended_at


# ---------------------------------------------------------------- threads


def _in_a_run(work):
    """What :func:`usage.current` gave wherever *work* called the function it
    is handed, beside the run it was called in."""
    seen: list = []
    lock = threading.Lock()

    def look():
        with lock:
            seen.append((usage.current(), usage.current_step()[0], threading.get_ident()))

    with usage.run("mine", started_by="host") as run, usage.step("mine.embed-stretches"):
        work(look)
    assert seen and all(ident != threading.get_ident() for *_x, ident in seen), "it did not run in a thread"
    return run, [(r, s) for r, s, _i in seen]


def test_carry_takes_the_run_into_threads_that_run_at_once_and_nothing_else():
    together, actors = threading.Barrier(3, timeout=10), []

    def work(look):
        def one(_n):
            together.wait()  # all three are inside at the same moment
            look()
            actors.append(attribution.current_actor())

        with attribution.job("miner"), ThreadPoolExecutor(3) as pool:
            list(pool.map(usage.carry(one), range(3)))

    run, seen = _in_a_run(work)
    assert seen == [(run, "mine.embed-stretches")] * 3
    assert actors == [None] * 3


def test_the_occasions_calls_keep_the_run_and_count_their_tries(monkeypatch):
    monkeypatch.setattr(answers, "PAUSE_SECS", 0)
    tries = []

    def work(look):
        def ask(_task):
            look()
            tries.append(usage.tag("occasions.read").attempt)
            raise answers.CallFailed("busy", transient=True)

        answers.ask_all([1], ask, lambda *_a: True, parallel=2)

    run, seen = _in_a_run(work)
    assert [r for r, _s in seen] == [run, run] and tries == [1, 2]


def test_the_predictions_keep_the_run():
    run, seen = _in_a_run(lambda look: framing.side_by_side(lambda _n, _m: look(), [{}, {}]))
    assert [r for r, _s in seen] == [run, run]


def test_the_reading_of_conversations_keeps_the_run(tmp_path, monkeypatch):
    def work(look):
        def read(*_a):
            look()
            raise portrait_call.CallFailed("no login", environment=True)

        monkeypatch.setattr(portrait_reader, "read_chunk", read)
        monkeypatch.setattr(portrait_reader, "_tries_path", lambda _home: tmp_path / "tries.json")
        portrait_reader._read_chunks(tmp_path, [[SimpleNamespace(uuid="u1")]], {}, print, track_ids=False)

    run, seen = _in_a_run(work)
    assert [r for r, _s in seen] == [run]


def test_the_reading_of_sessions_keeps_the_run():
    def work(look):
        def call(_spec):
            look()
            return SimpleNamespace(ok=True, stdout="", cost_usd=0.0)

        plans = [SimpleNamespace(session_id=f"s{n}") for n in range(3)]
        # The first is called where it stands, the others in threads.
        with ThreadPoolExecutor(1) as pool:
            pool.submit(usage.carry(lambda: engine.call_sessions(
                plans, make_spec=lambda _p, _k: _spec(), call=call, parallel=2, max_usd=100.0))).result()

    run, seen = _in_a_run(work)
    assert [r for r, _s in seen] == [run] * 3


def test_embedding_requests_keep_the_run_and_the_step():
    def work(look):
        def transport(_action, body, timeout):
            look()
            return {"embeddings": [{"values": [1.0, 0.0]} for _r in body["requests"]]}

        provider = GeminiEmbedder("m", dim=2, api_key="k", transport=transport)
        provider.embed(["a"] * 150)  # two requests, in the provider's own threads
        textquery.embed_documents(provider, ["a"], interactive=True)  # one, behind a time limit

    run, seen = _in_a_run(work)
    assert seen == [(run, "mine.embed-stretches")] * 3


# ---------------------------------------------------------------- attempts


def _spec(**more) -> invocation.SessionSpec:
    return invocation.SessionSpec(
        surface="ask", prompt="p", cwd=Path("/nowhere"), timeout=1, log=lambda _m: None,
        containment=invocation.containment_for("ask", allowed_tools=""), usage=usage.Tag("mine.read-session", items=1), **more)


def test_a_repeated_session_is_the_next_attempt():
    spec = usage.again(_spec())
    assert spec.usage == usage.Tag("mine.read-session", 2, 1)
    assert usage.again(usage.again(spec)).usage.attempt == 4
    assert usage.again(dataclasses.replace(spec, usage=None)).usage is None


def test_a_session_read_again_after_an_overload_is_the_second_attempt():
    specs = []

    def call(spec):
        specs.append(spec)
        return SimpleNamespace(ok=False, failure="exit", failure_class="transient", detail="overloaded", cost_usd=None)

    engine._one_call(SimpleNamespace(session_id="s1"), 0, lambda _p, _k: _spec(), call)
    assert [s.usage.attempt for s in specs] == [1, 2]


def test_the_worker_counts_its_tries_and_its_lessons(tmp_path, monkeypatch):
    specs = []
    monkeypatch.setattr(worker.invocation, "write_session", specs.append)
    with usage.trying(2, 7):
        worker._invoke_claude("p", 1, tmp_path, label="")
    worker._invoke_claude("p", 1, tmp_path, label="repair ")
    assert [s.usage for s in specs] == [usage.Tag("worker.draft", 2, 7), usage.Tag("worker.repair")]


def test_a_steward_repair_is_a_step_of_its_own():
    spec = dataclasses.replace(_spec(), usage=usage.Tag("steward.decide", 2, 7))
    assert steward._repair_spec(spec, "wrong").usage == usage.Tag("steward.repair", 1, 7)


def test_other_retries_count_too():
    """Each place that sends a session again does it through ``again``."""
    def sent_again(path: str) -> int:
        tree = ast.parse((CLI / path).read_text(encoding="utf-8"))
        return sum(_name(n) == "again" for n in ast.walk(tree) if isinstance(n, ast.Call))

    assert {p: sent_again(p) for p in ("ask.py", "steward.py", "overseer/run.py", "lesson_title_job.py", "mining/engine.py")} == {
        "ask.py": 2, "steward.py": 2, "overseer/run.py": 1, "lesson_title_job.py": 1, "mining/engine.py": 1}
