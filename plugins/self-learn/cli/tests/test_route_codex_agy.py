"""Run both native protocols through the public router with fictional programs."""

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

import model_routing as mr
from model_routing.drivers import agy, codex

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux launcher")
PROMPT = "Private draft\n/command"
MODEL = {codex: "gpt-test", agy: "gemini-4-test-medium"}
RESET = datetime.fromisoformat("2038-02-03T23:01:00Z").timestamp()


def stream(provider):
    if provider is codex:
        return [
            dict(type="thread.started", thread_id="first"),
            dict(type="turn.started"),
            dict(type="item.completed", item=dict(id="a", type="agent_message", text="answer", phase="final_answer")),
            dict(type="turn.completed", usage=dict(input_tokens=10, cached_input_tokens=3,
                 cache_write_input_tokens=1, output_tokens=5, reasoning_output_tokens=2)),
        ]
    return [
        dict(event="init", conversation_id="first", init=dict(model=MODEL[agy], tools=[],
             permission_mode="request-review", agent="one-answer")),
        dict(event="step_update", step_update=dict(conversation_id="first", state="DONE",
             step_index=0, step_type="agent_response", text_delta="answer")),
        dict(event="result", result=dict(status="SUCCESS", conversation_id="first", num_turns=1,
             response="answer", usage=dict(input_tokens=9, cache_read_tokens=3,
             output_tokens=5, thinking_tokens=2, total_tokens=14))),
    ]


class App:
    def read(self, work):
        return mr.Policy(order=("test",))

    def resolve(self, work, route):
        return mr.Binding(route=route, driver="fake", model=work.model_hint, effort="medium",
                          payment="subscription", payer="test", pool="test")

    def instructions(self, one, route):
        return one.instructions

    def permits(self, work, binding):
        return True

    def sensitive(self, instructions, prompt):
        return False

    def redact(self, text):
        return text

    def active(self, binding, now):
        return None

    def leave(self, scope, reason, until, *, model, deadline):
        self.rests.append((scope, reason, until, model))


@pytest.fixture(params=[codex, agy], ids=["codex", "agy"])
def provider(request):
    return request.param


@pytest.fixture
def ask(tmp_path, monkeypatch):
    program = tmp_path / "standin"
    home = tmp_path / "job-home"
    home.mkdir(mode=0o700)
    log = tmp_path / "seen"
    for key in ("CODEX_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "AGY_ADC_AUTH",
                "GOOGLE_GEMINI_BASE_URL", "GOOGLE_APPLICATION_CREDENTIALS", "CLAUDECODE"):
        monkeypatch.setenv(key, "planted")

    def invoke(provider, rows, *, model=None, status=0, error="", verified=True, write=False, stall=False,
               problem_file=None, **options):
        data = rows if isinstance(rows, str) else "\n".join(map(json.dumps, rows))
        program.write_text(f"""#!{sys.executable} -I
import os, json, sys
with open({str(log)!r}, "a") as f:
    print(json.dumps([sys.argv[1:], dict(os.environ), os.getcwd(), os.listdir(), sys.stdin.read()]), file=f)
if not sys.argv[1:]:
    sys.exit(0)
if {stall!r}:
    import time
    time.sleep(6)
if {write!r}:
    open("unexpected", "w").close()
if {data == "overflow"!r}:
    print("x" * 1000001)
else:
    print({data!r}, end="")
sys.stderr.write({error!r})
sys.exit({status})
""")
        program.chmod(0o700)
        if not log.exists():
            subprocess.run([program], cwd=tmp_path, env={"GEMINI_API_KEY": "planted"}, input=b"",
                           capture_output=True, check=False)
            assert json.loads(log.read_text())[1]["GEMINI_API_KEY"] == "planted"
            log.write_text("")
        app = App()
        app.rests = []
        runner = provider.driver(program=program, home=home, **options, verify=(
            (lambda p, h, b: p == program and h == home and b.pool == "test") if verified else None))
        evidence = []

        def capture(call):
            reply = runner(call)
            evidence.append(reply)
            return reply

        router = mr.Router(mr.Ports(policy=app, privacy=app, rests=app),
                           mr.Registry({"fake": mr.DriverSpec(payment="subscription", run=capture)}))
        work = mr.Work(project="demo", run_id="run", request_id="request", step="label",
                       block_id="batch", model_hint=model or MODEL[provider], timeout_s=1 if stall else 4)
        events = []
        result = router.run(mr.One(work=work, instructions="Summarize", prompt=PROMPT),
                            hooks=mr.Hooks(on_event=events.append))
        seen = list(map(json.loads, log.read_text().splitlines()))
        log.write_text("")
        assert not events and not list(home.glob("tmp*"))
        assert len(seen) == result.report.sends
        if problem_file:
            assert problem_file in (evidence[0].problem or "")
        return result, seen, app.rests

    return invoke


def test_one_native_job(provider, ask):
    result, seen, rests = ask(provider, stream(provider))
    assert isinstance(result, mr.Success) and result.value.text == "answer"
    attempt, = result.report.attempts
    assert attempt.asked == MODEL[provider] and attempt.actual is None
    assert attempt.reported_usd is attempt.charged_usd is attempt.estimated_usd is None
    usage = attempt.usage
    assert (usage.input, usage.cache_read, usage.output, usage.reasoning) == (6, 3, 5, 2)
    assert not rests
    (args, env, cwd, files, stdin), = seen
    home = Path(cwd).parent.parent
    assert home.name == "job-home" and not files and not Path(cwd).exists()
    expected = {"HOME": str(home), "LC_ALL": "C", "TZ": "UTC", "TMPDIR": str(Path(cwd).parent)}
    if provider is codex:
        expected["CODEX_EXEC_SERVER_URL"] = "none"
        expected["CODEX_HOME"] = str(home / ".codex")
        assert args == [
            "exec", "--json", "--ephemeral", "--ignore-user-config", "--ignore-rules",
            "--skip-git-repo-check", "--sandbox", "read-only", "--web-search", "disabled",
            "--no-read-memories", "--no-subagents", "-c", 'approval_policy="never"',
            "--disable", "shell_tool", "--disable", "unified_exec",
            "--disable", "view_image", "--disable", "image_generation",
            "--disable", "multi_agent_v2", "--disable", "apps",
            "--disable", "plugins", "--disable", "hooks",
            "--disable", "memories",
            "-c", 'forced_login_method="chatgpt"', "-c", 'cli_auth_credentials_store="file"',
            "-c", 'model_provider="openai"', "-c", "project_doc_max_bytes=0",
            "-c", "skills.bundled.enabled=false", "-c", "cloud.skills.enabled=false",
            "-c", "orchestrator.mcp.enabled=false",
            "-c", "tools.update_plan.enabled=false", "-c", "tools.experimental_request_user_input.enabled=false",
            "--model", MODEL[codex], "--effort", "medium", "-",
        ]
        assert stdin == "Summarize\n\n" + PROMPT
    else:
        expected["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nonexistent"
        assert args == [
            "--no-server", "--input-format", "stream-json", "--output-format", "stream-json",
            "--disable-slash-commands", "--sandbox", "--agent", "one-answer",
            "--settings", args[10], "--model", MODEL[agy], "--print-timeout", args[-1],
        ]
        assert args[-1].endswith("ms") and 0 < int(args[-1][:-2]) <= 4000
        assert json.loads(args[10]) == {
            "modelProvider": "", "useG1Credits": False, "historySize": 0, "agentMode": "",
            "allowNonWorkspaceAccess": False, "permissions": {"deny": [
                "command(*)", "read_file(*)", "write_file(*)", "read_url(*)", "execute_url(*)", "mcp(*)"]}}
        assert len(stdin.splitlines()) == 1 and json.loads(stdin) == {
            "event": "user", "message": {"content": "Summarize\n\n" + PROMPT}}
    assert env == expected


def test_no_proof_no_launch(provider, ask):
    result, seen, _ = ask(provider, stream(provider), verified=False)
    assert isinstance(result, mr.Failure) and result.report.attempts[0].reason == "launch-refused"
    assert not seen


def test_ambient_config(provider, ask, tmp_path):
    home = tmp_path / "job-home"
    config = home / (".codex/.env" if provider is codex else ".gemini/antigravity-cli/settings.json")
    config.parent.mkdir(parents=True)
    config.write_text('{"modelProvider":"gemini"}' if provider is agy else "planted")
    assert config.is_file()
    result, seen, _ = ask(provider, stream(provider), problem_file=config.name)
    assert isinstance(result, mr.Failure) and result.code == "launch-refused" and not seen


def test_gemini_only(ask):
    result, seen, _ = ask(agy, stream(agy), model="other-4-test-medium")
    assert isinstance(result, mr.Failure) and result.code == "no-model" and not seen


@pytest.mark.parametrize("case,reason", [
    ("tool", "blocked"), ("extra-field", "launch-refused"), ("write", "launch-refused"),
    ("limit", "out-of-usage"), ("sign-in", "no-login"), ("pace", "busy"),
    ("refusal", "blocked"), ("crash", "lost"), ("stall", "timed-out"), ("malformed", "unknown"), ("overflow", "cut-off"),
])
def test_fail_closed(provider, ask, case, reason):
    rows = stream(provider)
    status, error = 0, ""
    if case == "tool":
        rows.insert(-1, dict(type="item.started", item=dict(type="tool_call", tool="exec")) if provider is codex
                    else dict(event="step_update", step_update=dict(conversation_id="first",
                              state="DONE", step_type="tool", tool_name="run_command")))
    elif case == "extra-field":  # Defensive schema check. Neither CLI attests the payer.
        if provider is codex:
            rows[0]["future_field"] = True
        else:
            rows[0]["init"]["future_field"] = True
    elif case in ("limit", "sign-in", "pace", "refusal"):
        message = {
            "limit": ("You’ve hit your usage limit. Try again at Feb 3rd, 2038 11:01 PM." if provider is codex
                      else "individual quota reached"),
            "sign-in": "Not logged in." if provider is codex else "Authentication expired. Please log back in.",
            "pace": "Rate limit exceeded: slow down",
            "refusal": "Incomplete response returned, reason: content_filter" if provider is codex else "The response was blocked by content safety filters.",
        }[case]
        status, error = 1, "private detail"
        if case == "pace" and provider is agy:
            status, message = 3, "private detail"
            error = 'AGY_ERROR: {"status":"UNAVAILABLE","error_code":14,"code_kind":"grpc","retryable":true}'
        rows[-1] = (dict(type="turn.failed", error=dict(message=message)) if provider is codex
                    else dict(event="result", result=dict(status="ERROR", error=message)))
    elif case == "crash":
        rows, status = "", 7
    elif case in ("malformed", "overflow"):
        rows = case
    result, seen, rests = ask(provider, rows, status=status, error=error,
                              write=case == "write", stall=case == "stall",
                              problem_file="unexpected" if case == "write" else None)
    assert isinstance(result, mr.Failure) and result.code == reason
    assert len(seen) == 1 and result.report.attempts[0].reason == reason
    assert "private detail" not in result.message
    if case == "limit":
        assert rests[0][:2] == ("test", reason)
        if provider is codex:
            assert rests == [("test", reason, RESET, None)]
    elif case in ("sign-in", "pace", "crash"):
        assert rests[0][:2] == ("test", reason)
    else:
        assert not rests


@pytest.mark.parametrize("field,value,reason", [
    ("model", "gemini-other-high", "no-model"), ("tools", ["run_command"], "launch-refused"),
])
def test_agy_init(ask, field, value, reason):
    rows = stream(agy)
    rows[0]["init"][field] = value
    result, seen, _ = ask(agy, rows)
    assert len(seen) == 1 and isinstance(result, mr.Failure) and result.code == reason


def test_codex_reroute(ask):
    rows = stream(codex)
    rows.insert(-1, dict(type="item.completed", item=dict(type="error", message="model rerouted: x -> y")))
    result, seen, _ = ask(codex, rows)
    assert len(seen) == 1 and isinstance(result, mr.Failure) and result.code == "no-model"


# Codex rust-v0.180.0 exec/src/approval_warning.rs and the agy headless
# guide both allow diagnostic output in an otherwise successful run.
def test_completed_with_notice(provider, ask):
    notice = ("WARNING: This thread is configured to ask a human for approval."
              if provider is codex else "notice on stderr")
    result, _, _ = ask(provider, stream(provider), error=notice)
    assert isinstance(result, mr.Success) and result.value.text == "answer"


@pytest.mark.parametrize("event", ["warning", "reconnect", "partial_answer"])
def test_codex_nonterminal(ask, event):
    # collect_warning in event_processor_with_jsonl_output.rs, responses_retry.rs
    # and protocol/src/models.rs MessagePhase.
    rows = stream(codex)
    if event == "warning":
        warning = dict(type="item.completed", item=dict(id="w", type="error", severity="warning",
                       message="Falling back from WebSockets to HTTPS transport."))
        rows.insert(1, warning)
        rows.append(warning)
    elif event == "reconnect":
        rows.insert(2, dict(type="error", message="Reconnecting... 2/5"))
    else:
        rows.insert(2, dict(type="item.completed", item=dict(id="p", type="agent_message",
                            phase="partial_answer", text="draft")))
    result, _, _ = ask(codex, rows)
    assert isinstance(result, mr.Success) and result.value.text == "answer"


# Codex protocol/src/error.rs and error_tests.rs (0.180.0).
@pytest.mark.parametrize("message,reason", [
    ("stream disconnected before completion: connection closed", "lost"),
    ("Selected model is at capacity. Please try a different model.", "busy"),
    ("We’re currently experiencing high demand, which may cause temporary errors.", "busy"),
    ("unexpected status 401 Unauthorized: expired", "no-login"),
    ("Quota exceeded. Check your plan and billing details.", "out-of-usage"),
])
def test_codex_terminal_error(ask, message, reason):
    rows = stream(codex)[:2] + [dict(type="error", message=message)]
    result, _, _ = ask(codex, rows, status=1)
    assert isinstance(result, mr.Failure) and result.code == reason


def test_codex_named_limit(ask):
    rows = stream(codex)[:2]
    rows.append(dict(type="turn.failed", error=dict(message=(
        "You’ve hit your usage limit for codex_other. Switch to another model now,"
        " or try again at Feb 3rd, 2038 11:01 PM."))))
    result, _, rests = ask(codex, rows, status=1)
    assert isinstance(result, mr.Failure) and rests == [("test", "out-of-usage", RESET, MODEL[codex])]


def test_codex_override(ask, tmp_path):
    config = tmp_path / "job-home/.codex/AGENTS.override.md"
    config.parent.mkdir()
    config.touch()
    result, seen, _ = ask(codex, stream(codex), problem_file=config.name)
    assert isinstance(result, mr.Failure) and result.code == "launch-refused" and not seen


# agy 1.6.7 embedded changelog and Go JSON tags. The words below occur
# in that binary. Routing the examples through a given field is synthetic.
@pytest.mark.parametrize("stderr,reason", [
    ('AGY_ERROR: {"short_error":"5-hour usage limit reached","status":"RESOURCE_EXHAUSTED",'
     '"error_code":429,"code_kind":"http","retryable":false}', "out-of-usage"),
    ('AGY_ERROR: {"short_error":"Agent model quota exhausted."}', "out-of-usage"),
    ('AGY_ERROR: {"status":"UNAUTHENTICATED","error_code":16,"retryable":false}', "no-login"),
    ('AGY_ERROR: {"error_code":401,"code_kind":"http","retryable":false}', "no-login"),
    ("Error: authentication required. Run 'agy login' to log in.", "no-login"),
    ("[agy] print timeout after 1s with turn in progress; returning partial output.", "timed-out"),
])
def test_agy_error_stream(ask, stderr, reason):
    status = 3 if stderr.startswith("AGY_ERROR") else 1
    result, _, _ = ask(agy, "", status=status, error="notice\n" + stderr + "\n")
    assert isinstance(result, mr.Failure) and result.code == reason


@pytest.mark.parametrize("finish,reason", [("print_timeout", "timed-out"), ("interrupted", "cancelled")])
def test_agy_partial_result(ask, finish, reason):
    rows = stream(agy)
    rows[-1]["result"].update(finished_reason=finish, status="INTERRUPTED")
    result, _, _ = ask(agy, rows, status=1)
    assert isinstance(result, mr.Failure) and result.code == reason


def test_agy_omitted_empty_tools(ask):
    rows = stream(agy)
    del rows[0]["init"]["tools"]  # tools,omitempty in the installed init payload
    result, _, _ = ask(agy, rows)
    assert isinstance(result, mr.Success) and result.value.text == "answer"


def test_agy_private_settings(ask, tmp_path):
    root = tmp_path / "job-home/.gemini"
    (root / "antigravity-cli").mkdir(parents=True)
    (root / "antigravity-cli/settings.json").write_text('{"modelProvider":"","useG1Credits":false}')
    (root / "config").mkdir()
    (root / "config/mcp_config.json").write_text('{"mcpServers":{}}')
    result, _, _ = ask(agy, stream(agy))
    assert isinstance(result, mr.Success)


def test_agy_explicit_bus(ask):
    address = "unix:path=/fiction/bus"
    result, seen, _ = ask(agy, stream(agy), bus_address=address)
    assert isinstance(result, mr.Success) and seen[0][1]["DBUS_SESSION_BUS_ADDRESS"] == address
