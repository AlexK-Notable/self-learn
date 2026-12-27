"""What the model is told to read, what the tool returns and what really got read."""
import re

from self_learn.mining import spine
from test_mining_tools import entry, home, invoke, kit, token, transcript


def work():
    result = [dict(type="tool_result", tool_use_id="build", content="file not found", is_error=True)]
    return [entry("user", "start", origin={"kind": "human"}),
            entry("assistant", "check the old build output"),
            entry("assistant", [dict(type="tool_use", id="build", name="Bash", input={"command": "make"})]),
            entry("user", result), entry("api-request-blob", result),
            entry("assistant", "finished")]


def test_outline_counts_omissions_once_even_when_read_before(tmp_path):
    data = work() + [entry("user", "carry on"), entry("assistant", "still working"), entry("assistant", "ready")]
    session = spine.read_session(transcript(tmp_path / "main.jsonl", data))
    text = spine.build_spine(session, 7, len(data)).text
    assert re.search(r"HIDDEN T1: 1 messages, 1 calls, 1 results, ~\d+ chars", text)
    assert "OPEN T2: 1 messages, 0 calls, 0 results" in text
    assert "YOU: start" in text and "YOU: carry on" in text


def test_replayed_requests_never_supply_result_numbers(tmp_path, home):
    result = invoke(kit(tmp_path, home, work()), "open_stretch", after_turn=1)
    assert "FAILED (L4 TOOL_RESULT): file not found" in result.text


def test_shortened_messages_can_be_read_whole_even_across_pages(tmp_path, home):
    data = work()
    for label, role in [("AGENT-WRITTEN", "user"), ("AGENT", "assistant")]:
        data.append(entry(role, "<agent-message>" + ("several words " * 4000) + token() + " tail</agent-message>"))
    tools = kit(tmp_path, home, data)
    sp = spine.build_spine(spine.read_session(tmp_path / "main.jsonl"), 1, len(data), spine_tokens=2000)
    assert sp.text.count("shows it whole") == 2
    pages = []
    for page in range(1, 12):
        reply = invoke(tools, "open_stretch", after_turn=1, page=page)
        assert not reply.is_error and len(reply.text) <= 24000
        pages.append(reply.text)
        if "end of stretch" in reply.text:
            break
    for n, label in [(7, "AGENT-WRITTEN"), (8, "AGENT")]:
        text = "".join(line.split(": ", 1)[1] for page in pages for line in page.splitlines()
                       if line.startswith(f"L{n} {label}: "))
        assert text == "<agent-message>" + ("several words " * 4000) + "[redacted:github-token] tail</agent-message>"
