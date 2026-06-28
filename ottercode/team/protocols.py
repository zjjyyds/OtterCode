from __future__ import annotations
import random
from dataclasses import dataclass, field
from ottercode.team.mailbox import MessageBus


def _new_request_id() -> str:
    return f"req_{random.randint(0, 999999):06d}"


@dataclass
class ProtocolState:
    request_id: str
    type: str          # shutdown | plan_approval
    sender: str
    target: str
    status: str = "pending"   # pending | approved | rejected
    payload: str = ""


class ProtocolManager:
    def __init__(self, bus: MessageBus):
        self.bus = bus
        self.pending: dict[str, ProtocolState] = {}

    def request_shutdown(self, teammate: str) -> str:
        req_id = _new_request_id()
        self.pending[req_id] = ProtocolState(req_id, "shutdown", "lead", teammate)
        self.bus.send("lead", teammate, "Please shut down gracefully.",
                      "shutdown_request", {"request_id": req_id})
        return req_id

    def request_plan(self, teammate: str, task: str) -> None:
        self.bus.send("lead", teammate, f"Please submit a plan for: {task}", "message")

    def submit_plan(self, sender: str, plan: str) -> str:
        req_id = _new_request_id()
        self.pending[req_id] = ProtocolState(req_id, "plan_approval", sender, "lead", payload=plan)
        self.bus.send(sender, "lead", plan, "plan_approval_request",
                      {"request_id": req_id})
        return req_id

    def review_plan(self, request_id: str, approve: bool, feedback: str = "") -> str:
        state = self.pending.get(request_id)
        if not state or state.type != "plan_approval":
            return f"No pending plan_approval {request_id}"
        state.status = "approved" if approve else "rejected"
        self.bus.send("lead", state.sender, feedback, "plan_approval_response",
                      {"request_id": request_id, "approve": approve})
        return f"Plan {request_id} {'approved' if approve else 'rejected'}"

    def route_response(self, msg: dict) -> bool:
        meta = msg.get("metadata", {}) or {}
        req_id = meta.get("request_id", "")
        msg_type = msg.get("type", "")
        if not req_id or not msg_type.endswith("_response"):
            return False
        state = self.pending.get(req_id)
        if not state or state.status != "pending":
            return False
        state.status = "approved" if meta.get("approve") else "rejected"
        return True
