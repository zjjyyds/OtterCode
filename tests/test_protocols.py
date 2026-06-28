from __future__ import annotations
from ottercode.team.mailbox import MessageBus
from ottercode.team.protocols import ProtocolManager


def test_shutdown_round_trip(workspace):
    bus = MessageBus()
    pm = ProtocolManager(bus)
    req_id = pm.request_shutdown("worker")
    # worker reads, sends response
    msgs = bus.read_inbox("worker")
    assert msgs[0]["type"] == "shutdown_request"
    bus.send("worker", "lead", "ok", "shutdown_response",
             {"request_id": req_id, "approve": True})
    # lead routes response
    lead_msgs = bus.read_inbox("lead")
    matched = pm.route_response(lead_msgs[0])
    assert matched
    assert pm.pending[req_id].status == "approved"


def test_plan_approval_flow(workspace):
    bus = MessageBus()
    pm = ProtocolManager(bus)
    pm.request_plan("worker", "build it")
    # worker submits plan
    req_id = pm.submit_plan("worker", "step 1, step 2")
    bus.read_inbox("lead")  # lead got the plan_request message
    out = pm.review_plan(req_id, True, "go")
    assert "approved" in out.lower() or "Approved" in out
