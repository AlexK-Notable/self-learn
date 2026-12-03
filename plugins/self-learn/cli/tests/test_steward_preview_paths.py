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
