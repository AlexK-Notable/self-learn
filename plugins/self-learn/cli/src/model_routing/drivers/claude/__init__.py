"""Claude Code stays behind the application's launch and accounting checks."""

from ...ports import Dispatch, NativeResult


def run(call: Dispatch) -> NativeResult:
    assert call.bridge is not None
    return call.bridge.launch(call.native, call.permit, call, call.deadline)
