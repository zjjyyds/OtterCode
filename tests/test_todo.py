from __future__ import annotations
from ottercode.planning.todo import TodoState, run_todo_write, todo_spec


def test_run_todo_write_updates_state():
    state = TodoState()
    out = run_todo_write([{"content": "a", "status": "pending"}], state)
    assert "Updated" in out or "1" in out
    assert state.current[0]["content"] == "a"


def test_reset_and_nag():
    state = TodoState()
    for _ in range(4):
        state.bump_rounds()
    assert state.should_nag()
    state.reset_rounds()
    assert not state.should_nag()


def test_todo_spec_dispatches():
    state = TodoState()
    spec = todo_spec(state)
    result = spec.handler(todos=[{"content": "x", "status": "pending"}])
    assert state.current[0]["content"] == "x"
