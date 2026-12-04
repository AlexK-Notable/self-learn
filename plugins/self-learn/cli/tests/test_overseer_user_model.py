"""O-3b: overseer user-model delta ownership and restart guards."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from self_learn import execution_evidence, user_model
from self_learn.overseer import run as overseer_run
from support import commit_all, make_home


def _dump(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as stream:
        YAML().dump(value, stream)


def _fake_delta_phases(monkeypatch, updates: list[dict]) -> None:
    calls = []

    def invoke(spec):
        calls.append(spec.label)
        stage = spec.cwd
        if spec.label == "phase-a":
            _dump(stage / "selection.yaml", {"cases": [], "why_these": "none", "why_stopped": "empty"})
            _dump(stage / "initial-views.yaml", {"cases": []})
        else:
            headings = (
                "Examined", "Decided in the user's stead", "Hooks", "User model",
                "Catalogue health", "Questions for you", "Refused / could not do",
            )
            (stage / "report.md").write_text(
                "# draft\n" + "\n".join(f"## {heading}\n- none" for heading in headings) + "\n",
                encoding="utf-8",
            )
            _dump(stage / "sheet.yaml", {"version": 1, "items": []})
            _dump(stage / "findings.yaml", {"findings": []})
            _dump(stage / "questions.yaml", {"questions": []})
            _dump(stage / "user-model-delta.yaml", {"updates": updates})
        return type(
            "SdkLike", (),
            {"ok": True, "rc": 0, "stdout": "", "detail": "", "failure": None, "turns": 1},
        )()

    monkeypatch.setattr(overseer_run.invocation, "write_session", invoke)


def _enable(monkeypatch) -> None:
    real = overseer_run.settings.resolve_setting

    def resolve(home, setting):
        if setting.name == "overseer.enabled":
            return True, "test"
        return real(home, setting)

    monkeypatch.setattr(overseer_run.settings, "resolve_setting", resolve)


def test_o3b_phase_b_prompt_names_the_fifth_file_and_provisional_source(tmp_path):
    prompt = overseer_run._phase_b_prompt(tmp_path, (), ())
    assert "user-model-delta.yaml" in prompt
    assert "source: system-reading" in prompt
    assert "action: lapse" in prompt


def test_o3b_valid_add_and_lapse_apply_while_malformed_entry_is_refused(
    tmp_path, monkeypatch
):
    home = make_home(tmp_path)
    old_id = user_model.add_entry(
        home,
        container="D",
        title="Prefers evidence from direct runs",
        because="Repeated local verification choices support this reading",
        source="system-reading",
        by="overseer",
        ref="record:seed",
    )
    updates = [
        {
            "action": "add",
            "container": "D",
            "title": "Prefers concise operational reports",
            "because": "Several observed handoffs favored the core result first",
            "source": "system-reading",
            "ref": "record:lrn-0123abcd",
        },
        {
            "action": "lapse",
            "id": old_id,
            "changed_condition": "Recent work now uses a different evidence workflow",
        },
        {
            "action": "add",
            "container": "D",
            "title": "Invalid source must be refused",
            "because": "The model cannot promote its prose to user evidence",
            "source": "own-words",
            "ref": "stmt-not-actually-user-supplied",
        },
    ]
    _enable(monkeypatch)
    _fake_delta_phases(monkeypatch, updates)

    result = overseer_run.run(home, no_push=True)

    assert (result.status, result.code, result.applied, result.refused) == (
        "partial", 8, 2, 1
    )
    shown = user_model.show(home)
    rows = [row for values in shown["containers"].values() for row in values]
    assert next(row for row in rows if row["id"] == old_id)["status"] == "LAPSED"
    added = next(row for row in rows if row["title"] == "Prefers concise operational reports")
    assert added["source"] == "system-reading"
    assert "updated_by: overseer" in (home / "user-model.md").read_text(encoding="utf-8")

    manifest = json.loads(
        execution_evidence.manifest_path(home, result.run).read_text(encoding="utf-8")
    )
    assert [row["state"] for row in manifest["maintenance"]] == [
        "applied", "applied", "refused"
    ]
    assert all(row["kind"] == "model" for row in manifest["maintenance"])
    report = Path(result.report).read_text(encoding="utf-8")
    assert added["id"] in report
    assert old_id in report
    assert "non-system-reading source" in report


def test_o3b_started_add_is_recovered_without_duplicate(tmp_path):
    """A real SIGKILL after the owner commit must resume from Git truth."""
    home = make_home(tmp_path)
    run_id = "deadbeef"
    payload = {
        "action": "add",
        "container": "D",
        "title": "One durable reading",
        "conditions": "nightly",
        "basis": [],
        "because": "The first owner commit landed before the process stopped  ",
        "source": "system-reading",
        "ref": "record:lrn-0123abcd",
    }
    operation = overseer_run._model_operation(payload, ordinal=1)
    operation.update(state="started", baseline=[])
    path = execution_evidence.manifest_path(home, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "run_id": run_id, "maintenance": [operation]}) + "\n")
    commit_all(home, "self-learn: overseer prepare kill-shaped maintenance")
    barrier = tmp_path / "owner-commit-landed"
    child_cache = Path(os.environ["XDG_CACHE_HOME"]) / "o3b-kill-child"
    child_cache.mkdir(parents=True, exist_ok=True)
    child = r'''import os, signal
from pathlib import Path
from self_learn import user_model
from self_learn.overseer import run

home = Path(os.environ["LEDGER_HOME"])
original = user_model.add_entry
def add_then_die(*args, **kwargs):
    result = original(*args, **kwargs)
    Path(os.environ["BARRIER"]).write_text(result, encoding="utf-8")
    os.kill(os.getpid(), signal.SIGKILL)
user_model.add_entry = add_then_die
run._maintain_manifest(home, "deadbeef")
'''
    env = os.environ.copy()
    env.update(
        LEDGER_HOME=str(home),
        BARRIER=str(barrier),
        XDG_CACHE_HOME=str(child_cache),
    )
    env.pop("SELF_LEARN_ANALYST_MODEL", None)
    env.pop("SELF_LEARN_ANALYST_TIMEOUT", None)
    killed = subprocess.run(
        [sys.executable, "-c", child], env=env, capture_output=True, text=True,
        timeout=30,
    )
    assert killed.returncode == -signal.SIGKILL, (killed.stdout, killed.stderr)
    first_id = barrier.read_text(encoding="utf-8")
    shutil.rmtree(child_cache)

    applied, refused, halted, lines = overseer_run._maintain_manifest(home, run_id)

    assert (applied, refused, halted) == (1, 0, False)
    assert first_id in lines[0]
    rows = [row for values in user_model.show(home)["containers"].values() for row in values]
    assert [row["title"] for row in rows].count("One durable reading") == 1


# ------------------------------------------ 2026-10-05: the one-line fields
#
# Run `03a07173`'s add `op-3b0e8cf5ca64` was refused ("a free-text field
# contains an embedded newline or a leading '#' heading-shaped line"): the
# model wrote `because` as a hard-wrapped block scalar, the form the general
# YAML rule recommends for free text. The refusal is deliberate (gate r2 B1)
# and stays; what changed is that the fields it covers are named once
# (`user_model.ONE_LINE_FIELDS`), checked from that table, and the overseer
# is told about them in words generated from it.

_LIST_FIELDS = ("conditions", "statements", "basis")


def _add_kwargs(**overrides) -> dict:
    kwargs: dict = dict(
        container="C", title="ok", because="ok text", source="system-reading",
        by="overseer", ref="case:case-00000000", statements=["stmt-11112222"],
        conditions=["a condition"], basis=["transcript:x#L1"],
    )
    kwargs.update(overrides)
    return kwargs


def test_every_one_line_field_refuses_a_line_break_or_heading_and_one_line_applies(tmp_path):
    home = make_home(tmp_path)
    assert user_model.add_entry(home, **_add_kwargs()).startswith("um-")  # control
    for field in user_model.ONE_LINE_FIELDS["add"]:
        for value in ("first line\nsecond line", "# a heading"):
            bad = _add_kwargs(**{field: [value] if field in _LIST_FIELDS else value})
            with pytest.raises(user_model.UserModelError, match="structural refusal"):
                user_model.add_entry(home, **bad)
    # The live shape: a hard-wrapped `|` block scalar is refused; the same
    # paragraph double-quoted on one line applies.
    wrapped = YAML(typ="safe").load("because: |\n  one paragraph,\n  hard-wrapped.\n")["because"]
    with pytest.raises(user_model.UserModelError, match="structural refusal"):
        user_model.add_entry(home, **_add_kwargs(because=wrapped))
    one_line = YAML(typ="safe").load('because: "one paragraph, on: one line."\n')["because"]
    assert user_model.add_entry(home, **_add_kwargs(because=one_line)).startswith("um-")

    entry_id = user_model.add_entry(home, **_add_kwargs(title="to lapse"))
    causes = ("changed_condition", "contrary", "consolidated_into")
    for field in user_model.ONE_LINE_FIELDS["lapse"]:
        kwargs = {field: "cond:x\nsecond line"}
        if field not in causes:  # `at` rides beside exactly one cause
            kwargs["changed_condition"] = "cond:x"
        with pytest.raises(user_model.UserModelError, match="structural refusal"):
            user_model.lapse_entry(home, entry_id, by="overseer", **kwargs)
    assert user_model.lapse_entry(home, entry_id, by="overseer", changed_condition="cond:x")  # control


def test_the_overseer_is_told_the_one_line_fields_in_words_generated_from_the_table(tmp_path):
    from self_learn.overseer import formats

    def flat(text: str) -> str:
        return " ".join(text.split())

    rule = formats.user_model_one_line_rule()
    for fields in user_model.ONE_LINE_FIELDS.values():
        for field in fields:
            assert field in rule, field
    assert "double-quoted string on a single line" in rule and "block scalar" in rule
    assert flat(rule) in flat(overseer_run._phase_b_prompt(tmp_path, (), ()))
    root = formats.write(tmp_path / "ws", "B")
    assert flat(rule) in flat((root / "README.md").read_text(encoding="utf-8"))
    sets = YAML(typ="safe").load((root / "closed-sets.yaml").read_text(encoding="utf-8"))
    assert sets["user_model_delta"]["one_line_fields"] == {
        action: list(fields) for action, fields in user_model.ONE_LINE_FIELDS.items()
    }
    example = (root / "user-model-delta.yaml").read_text(encoding="utf-8")
    assert 'because: "' in example and 'title: "' in example  # double-quoted, one line each
    update = YAML(typ="safe").load(example)["updates"][0]
    assert all("\n" not in str(update[key]) for key in ("title", "because", "ref"))


# --------------- 2026-10-05 fold: every field the entry renders is audited

_FORGED = "2026-10-01\n### um-ffff — forged by held_since          (r1)\n- held_since: 2026-10-01"


def _entry_ids(home: Path) -> list[str]:
    return [row.get("id") for rows in user_model.show(home)["containers"].values() for row in rows]


def test_a_forged_held_since_is_refused_and_no_entry_is_forged(tmp_path):
    """The blind gate's probe F: `held_since` was rendered raw
    (`_render_entry`'s `- held_since: …`), so a value carrying a newline
    and an entry heading forged entry `um-ffff`. It is now a one-line
    field and refused like `because`."""
    home = make_home(tmp_path)
    good = user_model.add_entry(home, **_add_kwargs(held_since="2026-10-01"))  # control
    assert good in _entry_ids(home)
    with pytest.raises(user_model.UserModelError, match="structural refusal"):
        user_model.add_entry(home, **_add_kwargs(held_since=_FORGED))
    assert "um-ffff" not in _entry_ids(home)
    assert _entry_ids(home) == [good]


def test_a_forged_recorded_by_or_lapse_date_is_refused(tmp_path):
    home = make_home(tmp_path)
    own_words = dict(container="E", title="ok", because="ok text", source="own-words",
                     by="human", ref="stmt-11112222")
    assert user_model.add_entry(home, **own_words, recorded_by="human")  # control
    with pytest.raises(user_model.UserModelError, match="structural refusal"):
        user_model.add_entry(home, **own_words, recorded_by="human\n### um-ffff — forged          (r1)")
    entry_id = user_model.add_entry(home, **_add_kwargs(title="to lapse"))
    with pytest.raises(user_model.UserModelError, match="structural refusal"):
        user_model.lapse_entry(home, entry_id, by="overseer", changed_condition="cond:x", at=_FORGED)
    assert "um-ffff" not in _entry_ids(home)
    still = next(row for row in user_model.show(home)["containers"]["C"] if row["id"] == entry_id)
    assert still["status"] == "CURRENT"


def test_the_one_line_drift_check_refuses_even_under_python_O():
    """A bare `assert` vanishes under `python -O`; the drift check between
    `ONE_LINE_FIELDS` and its call sites is a real refusal."""
    with pytest.raises(user_model.UserModelError, match="drifted"):
        user_model._refuse_structural_fields("add", {"title": "ok"})
    stripped = subprocess.run(
        [sys.executable, "-O", "-c", "assert False\nprint('asserts stripped')"],
        capture_output=True, text=True,
    )
    assert "asserts stripped" in stripped.stdout  # control: -O really strips asserts
    probe = (
        "from self_learn import user_model\n"
        "try:\n"
        "    user_model._refuse_structural_fields('add', {'title': 'ok'})\n"
        "except user_model.UserModelError as exc:\n"
        "    print('REFUSED', exc)\n"
    )
    proc = subprocess.run([sys.executable, "-O", "-c", probe], capture_output=True, text=True)
    assert "REFUSED" in proc.stdout, (proc.stdout, proc.stderr)


def test_the_general_yaml_rule_names_the_user_model_exception(tmp_path):
    """Gate nit 7: the general rule (block scalar or double-quoted string,
    first in both phase prompts and the formats README) used to have no
    exception, though a block scalar is the one form the user model
    refuses -- the tension behind `op-3b0e8cf5ca64`. `_YAML_TEXT_RULE` is
    the overseer's own (the steward's brief does not read it)."""
    from self_learn import steward_prompt
    from self_learn.overseer import formats

    def flat(text: str) -> str:
        return " ".join(text.split())

    exception = (
        "The one exception is user-model-delta.yaml: there, write each free-text value as a "
        "double-quoted string on one line, never a block scalar"
    )
    # E3b fold (gate N1): phase B writes the sheets too, so its form of the
    # rule names both exceptions in one sentence (`_YAML_TEXT_RULE_B`);
    # phase A writes neither and keeps the one-exception form.
    exceptions_b = (
        "There are two exceptions, each written as a double-quoted string on one line, never "
        "a block scalar or a wrapped line (a block scalar keeps a line break): every free-text "
        "value in user-model-delta.yaml"
    )
    texts = {
        "phase A prompt": (overseer_run._phase_a_prompt(tmp_path, 1, 0), exception),
        "phase A README": (
            (formats.write(tmp_path / "wa", "A") / "README.md").read_text(encoding="utf-8"), exception
        ),
        "phase B prompt": (overseer_run._phase_b_prompt(tmp_path, (), ()), exceptions_b),
        "formats README": (
            (formats.write(tmp_path / "ws", "B") / "README.md").read_text(encoding="utf-8"), exceptions_b
        ),
    }
    for name, (text, wanted) in texts.items():
        assert "block scalar (`text: |`" in text, name  # control: the general rule is there
        assert wanted in flat(text), name
        if wanted is exceptions_b:
            assert "The one exception" not in text, name  # the two rules no longer disagree
    assert overseer_run._YAML_TEXT_RULE not in steward_prompt._render_output_contract()


def test_phase_b_names_the_one_line_rule_for_loaded_values_on_a_sheet_line(tmp_path):
    """E3b fold (gate N1, mutation M14 survived): phase B's YAML rule names
    the second exception -- a loaded value on a sheet line is one
    double-quoted string on one line -- in the prompt and the phase B
    README alike. A loaded value written as a block scalar keeps its line
    breaks and the route refuses the lesson (run 854639e4). Phase A writes
    no sheet and its README must not say "sheet" (the control)."""
    from self_learn.overseer import formats

    def flat(text: str) -> str:
        return " ".join(text.split())

    clause = (
        "every loaded value on a sheet line -- trigger, instruction, fact, and a revise "
        "line's text for one of those sections (a lesson whose loaded text spans lines is "
        "refused when it is placed)"
    )
    prompt_b = overseer_run._phase_b_prompt(tmp_path, (), ())
    readme_b = (formats.write(tmp_path / "wb", "B") / "README.md").read_text(encoding="utf-8")
    for name, text in (("phase B prompt", prompt_b), ("phase B README", readme_b)):
        assert "There are two exceptions" in flat(text), name  # control: the rule is there
        assert clause in flat(text), name
    readme_a = (formats.write(tmp_path / "wa", "A") / "README.md").read_text(encoding="utf-8")
    assert "sheet" not in readme_a.lower()
    assert clause not in flat(overseer_run._phase_a_prompt(tmp_path, 1, 0))
