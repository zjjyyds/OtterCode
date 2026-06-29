from __future__ import annotations
import pytest
from ottercode.errors import (RecoveryState, is_prompt_too_long_error, is_transient,
                              reactive_compact, make_llm_call_wrapper)
from ottercode.llm.base import Response, Block


class FlakyClient:
    """Raises N times then returns a success response."""
    def __init__(self, exc, n_then_success):
        self.exc = exc
        self.n = n_then_success
        self.calls = 0
    def create(self, messages, system, tools):
        self.calls += 1
        if self.calls <= self.n:
            raise self.exc
        return Response(content=[Block(type="text", text="recovered", tool_call=None)],
                        stop_reason="end_turn", tool_calls=[])


def test_is_prompt_too_long_detects_common_phrasings():
    assert is_prompt_too_long_error(RuntimeError("prompt is too long"))
    assert is_prompt_too_long_error(RuntimeError("context_length_exceeded"))
    assert is_prompt_too_long_error(ValueError("maximum context window reached"))
    assert not is_prompt_too_long_error(RuntimeError("network error"))


def test_reactive_compact_keeps_tail(workspace):
    msgs = [{"role": "user", "content": str(i)} for i in range(10)]
    out = reactive_compact(msgs)
    assert len(out) <= 6  # marker + last 5
    assert out[0]["content"].startswith("[Reactive compact]")
    assert out[-1]["content"] == "9"


def test_wrapper_retries_transient_then_succeeds(workspace):
    client = FlakyClient(RuntimeError("429 rate limit exceeded"), 2)
    state = RecoveryState()
    wrapper = make_llm_call_wrapper(state, max_retries=5)
    call_fn = lambda m: client.create(m, "sys", [])
    resp = wrapper(call_fn, [])
    assert resp.content[0].text == "recovered"
    assert client.calls == 3  # 2 failures + 1 success


def test_wrapper_handles_prompt_too_long_via_reactive_compact(workspace):
    client = FlakyClient(RuntimeError("prompt is too long"), 1)
    state = RecoveryState()
    wrapper = make_llm_call_wrapper(state, max_retries=3)
    msgs = [{"role": "user", "content": "x"}]
    call_fn = lambda m: client.create(m, "sys", [])
    resp = wrapper(call_fn, msgs)
    assert resp.content[0].text == "recovered"
    # messages were reactively compacted
    assert any("[Reactive compact]" in str(m.get("content", "")) for m in msgs)


def test_wrapper_raises_after_exhausting_retries(workspace):
    client = FlakyClient(RuntimeError("429 rate limit"), 99)
    state = RecoveryState()
    wrapper = make_llm_call_wrapper(state, max_retries=2)
    call_fn = lambda m: client.create(m, "sys", [])
    with pytest.raises(RuntimeError):
        wrapper(call_fn, [])


def test_is_transient_classifies_errors():
    assert is_transient(RuntimeError("429 rate limit exceeded"))
    assert is_transient(RuntimeError("overloaded"))
    assert is_transient(RuntimeError("request timeout"))
    assert is_transient(RuntimeError("connection reset"))
    assert not is_transient(RuntimeError("401 unauthorized"))
    assert not is_transient(RuntimeError("403 forbidden"))
    assert not is_transient(RuntimeError("400 invalid request"))
    assert not is_transient(RuntimeError("invalid api key"))


def test_wrapper_does_not_retry_non_transient_auth_error(workspace):
    # A 401-style auth error is non-transient: it re-raises immediately without
    # consuming any retries.
    client = FlakyClient(RuntimeError("401 unauthorized"), 99)
    state = RecoveryState()
    wrapper = make_llm_call_wrapper(state, max_retries=5)
    call_fn = lambda m: client.create(m, "sys", [])
    with pytest.raises(RuntimeError):
        wrapper(call_fn, [])
    assert client.calls == 1            # raised on first call, never retried
    assert state.recovery_count == 0    # no recovery attempt recorded