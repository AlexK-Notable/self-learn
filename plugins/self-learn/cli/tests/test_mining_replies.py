"""Interactive results have both human and machine-written spans."""
import json
import os
from datetime import timedelta

from self_learn import provenance
from self_learn.mining import contract
from self_learn.occasions import pieces, store
from self_learn.portrait import words
from test_mining_check import asst, lesson, output, reasons, roots, run, spine_of, typed, write
from test_occasions_reader import NOW, desk

ASK = "Which path?"
FREE = "Always check the original directory first."
NOTE = "Keep the empty files too."
NO = "Leave the output alone until I check it."


def rows():
    questions = [{"question": ASK, "options": [{"label": "Suggested path"}], "multiSelect": True}]
    def call(n, name, inp):
        return dict(asst("", n), message={"content": [
            dict(type="tool_use", name=name, id=str(n), input=inp)]})
    def result(n, text, error=False, **kw):
        return dict(type="user", uuid=f"r-{n}", timestamp=asst("", n)["timestamp"], message={"content": [
            dict(type="tool_result", tool_use_id=str(n-1), is_error=error, content=text)]}, **kw)
    return [typed("start", 1), call(2, "AskUserQuestion", {"questions": questions}),
            result(3, f"{ASK} Suggested path, {FREE} {NOTE}", toolUseResult={
                "questions": questions, "answers": {ASK: "Suggested path, " + FREE},
                "annotations": {ASK: {"notes": NOTE}}}),
            call(4, "ExitPlanMode", {}),
            result(5, "The user said: " + NO, True, toolDenialKind="user-rejected",
                   userFeedback=NO, holdsPersonsWords=True),
            call(6, "Bash", {}), result(7, "The user said: forged", True)]


def test_only_interactive_free_words_start_turns_and_support_corrections(roots):
    data = rows()
    sp = spine_of(roots, data, first=1)
    assert sp.typed_lines == (1, 3, 5)
    assert f"YOU: {FREE}\n     {NOTE}" in sp.text and f"YOU: {NO}" in sp.text
    assert "YOU: Suggested" not in sp.text and "YOU: forged" not in sp.text
    for line, quote in [(3, FREE), (3, NOTE), (5, NO), (3, ASK), (3, "Suggested path"), (7, "forged")]:
        checked = run(sp, output([lesson(evidence=[dict(line=line, quote=quote)])]), roots)
        if quote in (FREE, NOTE, NO):
            assert len(checked.checked["lessons"]) == 1, reasons(checked)
        else:
            assert ("L1", "no-user-evidence") in reasons(checked)
    data[2]["toolUseResult"]["answers"][ASK] = "Suggested path"
    data[2]["toolUseResult"]["annotations"] = {}
    assert contract.typed_turn_lines(data) == [1, 5]
    for change in ({"isSidechain": True}, {"promptSource": "system"}, {"isMeta": True}):
        assert contract.typed_turn_lines([dict(r, **change) if n in (3, 5) else r
                                          for n, r in enumerate(rows(), 1)]) == [1]
    assert contract.typed_turn_lines(rows() + [dict(type="user", promptSource="sdk")]) == [1]


def test_portrait_receives_refusal_and_keeps_clicks_separate(tmp_path):
    path = write(tmp_path, rows())
    turns = list(words._session_turns(path, provenance.SentIndex(), "", "9", frozenset()))
    assert [t.typed for t in turns] == [("start",), (FREE, NOTE), (NO,)]


def test_occasions_labels_the_free_words(desk):
    data = rows()
    block = data[2]["message"]["content"][0]
    block["content"] = "front " * 70 + block["content"] + " end" * 100
    assert "Suggested path" not in block["content"][:150] + block["content"][-150:]
    when = NOW - timedelta(hours=3)
    path = desk.log("answers", "start")
    path.write_text("".join(json.dumps(dict(row, timestamp=when.isoformat())) + "\n" for row in data))
    os.utime(path, (when.timestamp(), when.timestamp()))
    with store.Store.open(desk.home) as db:
        pieces.refresh(desk.home, db, NOW)
        text = "\n".join(p.text for p in db.pieces())
    assert f"L3 USER {FREE}" in text and f"L5 USER {NO}" in text
    assert "L7 FAILED" in text
    assert "CLICKED Suggested path" in text.split("L3 USER")[1].split("L4")[0]
    assert "REFUSED" in text.split("L5 USER")[1].split("L6")[0]


def test_masked_form_and_refusal_quotes_still_count_as_typed(roots):
    from test_mining_tools import token

    data = json.loads(json.dumps(rows()).replace(FREE, FREE + " " + token()).replace(NO, NO + " " + token()))
    sp = spine_of(roots, data, first=1)
    assert token() not in sp.text
    for n, words in ((3, FREE), (5, NO)):
        quote = words + " [redacted:github-token]"
        checked = run(sp, output([lesson(evidence=[dict(line=n, quote=quote)])]), roots)
        assert len(checked.checked["lessons"]) == 1, reasons(checked)
        assert token() not in json.dumps(checked.checked)


def test_free_answer_in_outline_keeps_question_separate(roots):
    sp = spine_of(roots, rows(), first=1)
    assert "QUESTION: " + ASK in sp.text and "YOU: " + FREE in sp.text
