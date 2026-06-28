from __future__ import annotations
from ottercode.team.mailbox import MessageBus


def test_send_and_read(workspace):
    bus = MessageBus()
    bus.send("lead", "worker", "do x")
    msgs = bus.read_inbox("worker")
    assert len(msgs) == 1
    assert msgs[0]["content"] == "do x"
    assert msgs[0]["from"] == "lead"
    # destructive read
    assert bus.read_inbox("worker") == []


def test_peek(workspace):
    bus = MessageBus()
    assert not bus.peek("worker")
    bus.send("lead", "worker", "hi")
    assert bus.peek("worker")
    bus.read_inbox("worker")
    assert not bus.peek("worker")
