from __future__ import annotations
import time
from dataclasses import dataclass

@dataclass
class RecoveryState:
    recovery_count: int = 0


def is_prompt_too_long_error(e: Exception) -> bool:
    msg = str(e).lower()
    return ("too long" in msg or "context_length_exceeded" in msg
            or "context window" in msg)


def is_transient(e: Exception) -> bool:
    """Return True for transient errors worth retrying (rate-limit / overloaded /
    timeout-style), False for non-transient 4xx auth/bad-request errors.

    Auth/bad-request markers take precedence: an error mentioning both a rate
    marker and an auth marker is treated as non-transient (not retried).
    """
    msg = str(e).lower()
    non_transient_markers = ["401", "403", "400", "invalid", "auth"]
    if any(m in msg for m in non_transient_markers):
        return False
    transient_markers = ["429", "rate", "overloaded", "529", "timeout",
                         "temporal", "connection"]
    return any(m in msg for m in transient_markers)


def reactive_compact(messages: list) -> list:
    tail = messages[-5:]
    return [{"role": "user", "content": "[Reactive compact] earlier history trimmed."}] + list(tail)


def make_llm_call_wrapper(state: RecoveryState, max_retries: int = 3):
    """Return an llm_call_wrapper(call_fn, messages) -> Response with retry +
    reactive compaction.

    Only transient errors (rate-limit/overloaded/timeout) and prompt-too-long
    errors are retried; non-transient errors (auth, bad request) re-raise
    immediately. prompt_too_long triggers one reactive compaction.
    """

    def llm_call_wrapper(call_fn, messages):
        attempts = 0
        compacted = False
        while True:
            try:
                return call_fn(messages)
            except Exception as e:
                # Non-transient, non-prompt-too-long errors re-raise immediately.
                if not is_transient(e) and not is_prompt_too_long_error(e):
                    raise
                attempts += 1
                state.recovery_count += 1
                if is_prompt_too_long_error(e) and not compacted:
                    messages[:] = reactive_compact(messages)
                    compacted = True
                    continue
                if attempts > max_retries:
                    raise
                time.sleep(0.01 * attempts)
    return llm_call_wrapper
