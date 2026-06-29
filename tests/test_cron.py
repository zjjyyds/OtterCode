from __future__ import annotations
from datetime import datetime
from ottercode.persistence.cron import CronScheduler, cron_matches, cron_specs


def test_cron_matches_star():
    assert cron_matches("* * * * *", datetime(2026, 6, 28, 9, 5))


def test_cron_matches_exact():
    assert cron_matches("0 9 * * *", datetime(2026, 6, 28, 9, 0))
    assert not cron_matches("0 9 * * *", datetime(2026, 6, 28, 9, 5))


def test_cron_matches_step():
    assert cron_matches("*/15 * * * *", datetime(2026, 6, 28, 9, 30))
    assert not cron_matches("*/15 * * * *", datetime(2026, 6, 28, 9, 7))


def test_schedule_and_consume(workspace):
    sched = CronScheduler()
    job = sched.schedule("* * * * *", "check status")
    assert job.id.startswith("cron_")
    assert sched.consume() == []  # nothing fired yet
    # simulate a fire by pushing directly
    sched._fire(job)
    fired = sched.consume()
    assert len(fired) == 1
    assert fired[0].prompt == "check status"
    assert sched.consume() == []  # drained


def test_cancel(workspace):
    sched = CronScheduler()
    job = sched.schedule("* * * * *", "x")
    out = sched.cancel(job.id)
    assert "cancel" in out.lower()
    assert job.id not in sched.scheduled_jobs


def test_cron_specs_register_three_tools(workspace):
    sched = CronScheduler()
    specs = cron_specs(sched)
    names = {s.name for s in specs}
    assert {"schedule_cron", "list_crons", "cancel_cron"} <= names


def test_make_pre_turn_injects_fired_jobs(workspace):
    sched = CronScheduler()
    job = sched.schedule("* * * * *", "do thing")
    sched._fire(job)
    pre = sched.make_pre_turn()
    msgs = [{"role": "user", "content": "hi"}]
    pre(msgs)
    assert any("[Scheduled]" in str(m.get("content", "")) for m in msgs)


def test_list_crons_safe_during_fire(workspace):
    sched = CronScheduler()
    job = sched.schedule("* * * * *", "x", recurring=False)

    # list_jobs returns a consistent locked snapshot
    snapshot = sched.list_jobs()
    assert len(snapshot) == 1
    assert snapshot[0].id == job.id

    # Mimic the loop's deletion of a non-recurring job after firing
    with sched._lock:
        del sched.scheduled_jobs[job.id]

    snapshot2 = sched.list_jobs()
    assert snapshot2 == []

    # The list_crons tool spec handler also returns a consistent result
    specs = cron_specs(sched)
    lc = next(s for s in specs if s.name == "list_crons")
    assert "(none)" in lc.handler().content
