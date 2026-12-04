"""A preview validates a staged sheet without publishing a second file."""

import pytest

from self_learn import batch, steward


@pytest.mark.parametrize("valid", [True, False], ids=["valid", "invalid"])
def test_steward_preview_validates_deep_sheet_in_memory(tmp_path, monkeypatch, valid):
    root = tmp_path / ("d" * (238 - len(str(tmp_path))))
    stage = root / "s"
    stage.mkdir(parents=True)
    sheet_path = stage / "a.yaml"
    assert len(str(root)) == 239 and len(str(sheet_path)) < 260
    verb = "reject" if valid else "not-a-verb"
    sheet_path.write_text(
        f"version: 1\ncase: $CASE_ID\nitems:\n- id: lrn-a1000000\n  verb: {verb}\n",
        encoding="utf-8",
    )
    original = sheet_path.read_bytes()

    def unexpected_write(*args, **kwargs):
        pytest.fail("validating a preview tried to publish a scratch file")

    monkeypatch.setattr(steward.fsops, "atomic_write", unexpected_write)
    if valid:
        sheet = steward._sheet_without_case(sheet_path)
        assert sheet.case is None
        assert [(item.id, item.verb) for item in sheet] == [("lrn-a1000000", "reject")]
        assert sheet.sheet_digest.startswith(sheet.sheet_sha)
    else:
        with pytest.raises(batch.BatchError, match=r"a\.yaml: item 1.*unknown/unpermitted verb"):
            steward._sheet_without_case(sheet_path)
    assert sheet_path.read_bytes() == original
    assert list(root.iterdir()) == [stage]


def test_steward_checks_the_deep_case_and_sheet_pair_in_memory(tmp_path, monkeypatch):
    root = tmp_path / ("d" * (237 - len(str(tmp_path))))
    stage = root / "s"
    case = stage / "cases" / "cc.yaml"
    sheet = stage / "sheets" / case.name
    case.parent.mkdir(parents=True)
    sheet.parent.mkdir()
    assert len(str(sheet)) == 255
    case.write_text("kind: resolution\nrecords: [lrn-a1000000]\n", encoding="utf-8")
    sheet.write_text(
        "version: 1\ncase: $CASE_ID\nitems:\n- id: lrn-a1000000\n  verb: reject\n",
        encoding="utf-8",
    )
    originals = {path: path.read_bytes() for path in (case, sheet)}

    def unexpected_write(*args, **kwargs):
        pytest.fail("checking a case/sheet pair tried to publish a scratch file")

    monkeypatch.setattr(steward.fsops, "atomic_write", unexpected_write)
    assert steward._pair_problem(stage, case) is None
    assert {path: path.read_bytes() for path in originals} == originals
    assert list(root.iterdir()) == [stage]


@pytest.mark.parametrize("phase", ["prepare", "apply"])
def test_preview_exception_parks_only_its_case(tmp_path, monkeypatch, phase):
    from test_steward_refusals import _seed, _writer, _one_line_each, _notifications
    from test_steward import _enable_steward, _head_manifest
    from support import make_env

    home = make_env(tmp_path).ledger
    broken = _seed(home, "lrn-acdc0001")
    other = _seed(home, "lrn-acdc0002")
    _enable_steward(home)
    _notifications(monkeypatch)
    monkeypatch.setattr(steward.invocation, "write_session", _writer(_one_line_each("reject", "reject")))
    real = steward.batch.dry_run

    def preview(home_, sheet, **kwargs):
        if sheet and sheet[0].id == broken and (phase == "prepare" or sheet.case):
            raise RuntimeError("unexpected preview failure")
        return real(home_, sheet, **kwargs)

    monkeypatch.setattr(steward.batch, "dry_run", preview)
    result = steward.run(home)
    assert other in result.decided
    manifest = _head_manifest(home, result.run_id)
    assert manifest["status"] == "complete"
    row = manifest["packets"][0]["dispositions"][broken]
    assert row["state"] == "abandoned" and row["kind"] == "unclassified"
    assert bool(row.get("case")) == (phase == "apply")
    assert any("unexpected preview failure" in cause for cause in steward._crashes_since(home, None))
