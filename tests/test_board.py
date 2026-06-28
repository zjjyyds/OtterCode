from __future__ import annotations
import time
from ottercode.team.mailbox import MessageBus
from ottercode.team.board import scan_unclaimed_tasks, idle_poll
from ottercode.persistence.tasks import create_task


def test_scan_finds_claimable(workspace):
    t = create_task("do thing")
    found = scan_unclaimed_tasks()
    assert any(f["id"] == t.id for f in found)


def test_idle_poll_timeout(workspace):
    bus = MessageBus()
    result = idle_poll("worker", bus, interval=0.01, timeout=0.05)
    assert result == "timeout"


def test_idle_poll_shutdown(workspace):
    bus = MessageBus()
    bus.send("lead", "worker", "bye", "shutdown_request", {"request_id": "r1"})
    result = idle_poll("worker", bus, interval=0.01, timeout=0.5)
    assert result == "shutdown"
