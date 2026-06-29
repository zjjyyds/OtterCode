from __future__ import annotations
import time
from dataclasses import dataclass

PROMPT_TOO_LONG_MARKERS = ("prompt", "too long", "context_length_exceeded",
                            "context window", "maximum context")


@dataclass
class RecoveryState:
    has_escalated: bool = False
    recovery_count: int = 0
    current_model: str | None = None


def is_prompt_too_long_error(e: Exception) -> bool:
    msg = str(e).lower()
    return ("too long" in msg or "context_length_exceeded" in msg
            or "context window" in msg)


def reactive_compact(messages: list) -> list:
    tail = messages[-5:]
    return [{"role": "user", "content": "[Reactive compact] earlier history trimmed."}] + list(tail)


def make_llm_call_wrapper(state: RecoveryState, primary_model: str | None = None,
                          fallback_model: str | None = None, max_retries: int = 3):
    """Return an llm_call_wrapper(call_fn, messages) -> Response with retry + reactive compact."""
    state.current_model = primary_model

    def llm_call_wrapper(call_fn, messages):
        attempts = 0
        compacted = False
        while True:
            try:
                return call_fn(messages)
            except Exception as e:
                attempts += 1
                state.recovery_count += 1
                if is_prompt_too_long_error(e) and not compacted:
                    messages[:] = reactive_compact(messages)
                    compacted = True
                    continue
                if attempts > max_retries:
                    if fallback_model and state.current_model != fallback_model:
                        state.current_model = fallback_model
                        state.has_escalated = True
                        attempts = 0
                        continue
                    raise
                time.sleep(0.01 * attempts)
    return llm_call_wrapper