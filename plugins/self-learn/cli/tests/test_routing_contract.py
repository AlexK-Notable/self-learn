"""Only the standard library, the router and a fictional application."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import model_routing as mr

WORK = mr.Work(project="fiction", run_id="run", request_id="request", step="label",
               model_hint="small", block_id="block", timeout_s=10)


def test_standalone(tmp_path):
    src = Path(mr.__file__).parent
    shutil.copytree(src, tmp_path / "model_routing", ignore=shutil.ignore_patterns("__pycache__"))
    subprocess.run([sys.executable, "-IS", "-c", """
import importlib.util, sys
sys.path.insert(0, sys.argv[1])
assert importlib.util.find_spec("self_learn") is None
import model_routing as mr
assert mr.Router and mr.Registry and mr.One
""", str(tmp_path)], check=True)


def test_second_program():
    class App:
        def read(self, work):
            return mr.Policy(order=("desk",))

        def resolve(self, work, route):
            return mr.Binding(route=route, driver="echo", payer="test", pool="free",
                              payment="local", model="small-1")

        def instructions(self, one, route):
            return one.instructions

        def sensitive(self, instructions, prompt):
            return False

        def permits(self, work, binding):
            return binding.route == "desk"

    def echo(call):
        call.on_send()
        return mr.Reply(call.binding.model, sent=True, text=call.one.prompt.upper())

    app = App()
    router = mr.Router(mr.Ports(policy=app, privacy=app),
                       mr.Registry({"echo": mr.DriverSpec(payment="local", run=echo)}))
    result = router.run(mr.One(work=WORK, instructions="Capitalize", prompt="draft"))
    assert isinstance(result, mr.Success) and result.value.text == "DRAFT"
    assert result.report.sends == 1 and result.report.last_route == "desk"
    attempt, = result.report.attempts
    assert attempt.asked == "small-1" and attempt.actual is None
    correction = router.run(mr.One(work=WORK, instructions="Capitalize", prompt="revised"))
    again, = correction.report.attempts
    assert (again.seq, again.send_no, correction.report.sends) == (2, 2, 1)


def forbidden(*args):
    pytest.fail("unsupported request reached the host")


@pytest.mark.parametrize("request_value,code", [
    (mr.Tools(work=WORK, instructions="", prompt="read", output_schema=None,
              tools=(mr.Tool(name="read", description="", input_schema={}, effect="read", invoke=forbidden),),
              max_turns=1, max_tool_calls=1, max_result_bytes=100), "tools-not-installed"),
    (mr.Decision(work=WORK, op="score", candidates=(mr.Candidate(id="a", text="draft"),),
                 cases=(mr.Case(id="first", input="label", candidates=("a",)),)), "decision-not-installed"),
])
def test_not_installed(request_value, code):
    class NoAccess:
        __getattr__ = forbidden

    result = mr.Router(NoAccess()).run(request_value, hooks=mr.Hooks(before_send=forbidden))
    assert isinstance(result, mr.Failure) and result.code == code and "not installed" in result.message
    assert result.report.sends == 0 and result.report.attempts == ()
    assert result.report.last_route is result.report.last_model is result.retry_at is None
