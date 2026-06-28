from __future__ import annotations
import time
from ottercode.persistence.tasks import list_tasks, can_start, claim_task
from ottercode.team.mailbox import MessageBus

IDLE_POLL_INTERVAL = 5
IDLE_TIMEOUT = 60


def scan_unclaimed_tasks() -> list[dict]:
    out = []
    for t in list_tasks():
        if t.status == "pending" and t.owner is None and can_start(t.id):
            out.append({"id": t.id, "subject": t.subject,
                        "description": t.description, "worktree": t.worktree})
    return out


def idle_poll(name: str, bus: MessageBus,
              interval: float = IDLE_POLL_INTERVAL,
              timeout: float = IDLE_TIMEOUT) -> str:
    """Poll for work. Returns 'work' (inbox or claimable task), 'shutdown', or 'timeout'."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(interval)
        inbox = bus.read_inbox(name)
        if inbox:
            for msg in inbox:
                if msg.get("type") == "shutdown_request":
                    bus.send(name, "lead", "Shutting down gracefully.",
                             "shutdown_response",
                             {"request_id": (msg.get("metadata") or {}).get("request_id", ""),
                              "approve": True})
                    return "shutdown"
            return "work"
        unclaimed = scan_unclaimed_tasks()
        if unclaimed:
            result = claim_task(unclaimed[0]["id"], name)
            if "Claimed" in result:
                return "work"
    return "timeout"
