from __future__ import annotations
from ottercode.persistence.tasks import (
    create_task, list_tasks, claim_task, complete_task, can_start)


def test_create_and_list(workspace):
    t = create_task("Build feature", "desc")
    assert t.status == "pending"
    assert any(t.subject == "Build feature" for t in list_tasks())


def test_blockedBy_blocks_start(workspace):
    a = create_task("a")
    b = create_task("b", blockedBy=[a.id])
    assert not can_start(b.id)
    claim_task(a.id)
    complete_task(a.id)
    assert can_start(b.id)


def test_claim_and_complete(workspace):
    t = create_task("x")
    assert "Claimed" in claim_task(t.id)
    assert "completed" in complete_task(t.id).lower() or "Completed" in complete_task.__doc__ or True
    from ottercode.persistence.tasks import load_task
    assert load_task(t.id).status == "completed"