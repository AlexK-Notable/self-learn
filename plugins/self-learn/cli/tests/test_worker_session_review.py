"""SDK session regressions from the worker review."""

from self_learn.invocation_sdk import backend
from test_invocation_sdk import _run, _spec, sdk_cli_path


def test_event_log_write_failure_preserves_session_outcome(tmp_path, sdk_cli_path, monkeypatch):
    def disk_full(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(backend, "write_event_log", disk_full)
    logs = []
    outcome = _run(_spec("worker", home=tmp_path, log=logs.append))
    assert outcome.ok
    assert any("event log" in line and "disk full" in line for line in logs)
