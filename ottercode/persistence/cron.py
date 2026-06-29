from __future__ import annotations
import random
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from ottercode.core.tools import ToolSpec, ToolResult


@dataclass
class CronJob:
    id: str
    cron: str
    prompt: str
    recurring: bool = True
    durable: bool = True


def cron_matches(cron_expr: str, dt: datetime) -> bool:
    parts = cron_expr.split()
    if len(parts) != 5:
        return False
    minute, hour, dom, month, dow = parts
    values = [dt.minute, dt.hour, dt.day, dt.month, dt.weekday()]

    def match(field, value):
        if field == "*":
            return True
        if field.startswith("*/"):
            try:
                step = int(field[2:])
                return step > 0 and (value % step) == 0
            except ValueError:
                return False
        try:
            return int(field) == value
        except ValueError:
            return False

    # dow in cron is 0-6 (Sunday=0); datetime.weekday() is 0-6 (Monday=0)
    cron_dow = (dt.weekday() + 1) % 7
    return (match(minute, dt.minute) and match(hour, dt.hour)
            and match(dom, dt.day) and match(month, dt.month)
            and match(dow, cron_dow))


class CronScheduler:
    def __init__(self):
        self.scheduled_jobs: dict[str, CronJob] = {}
        self.cron_queue: list[CronJob] = []
        self._lock = threading.Lock()
        self._last_fired: dict[str, str] = {}
        self._running = False
        self._thread = None

    def schedule(self, cron: str, prompt: str, recurring: bool = True,
                 durable: bool = True) -> CronJob:
        job = CronJob(id=f"cron_{random.randint(0, 99999999):08d}",
                      cron=cron, prompt=prompt, recurring=recurring, durable=durable)
        with self._lock:
            self.scheduled_jobs[job.id] = job
        return job

    def cancel(self, job_id: str) -> str:
        with self._lock:
            if job_id in self.scheduled_jobs:
                del self.scheduled_jobs[job_id]
                return f"Cancelled {job_id}"
            return f"Unknown job {job_id}"

    def list_jobs(self) -> list:
        with self._lock:
            return list(self.scheduled_jobs.values())

    def _fire(self, job: CronJob) -> None:
        with self._lock:
            self.cron_queue.append(job)

    def consume(self) -> list:
        with self._lock:
            out = list(self.cron_queue)
            self.cron_queue.clear()
            return out

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def _loop(self):
        while self._running:
            time.sleep(1)
            now = datetime.now()
            marker = now.strftime("%Y-%m-%d %H:%M")
            with self._lock:
                for job in list(self.scheduled_jobs.values()):
                    if cron_matches(job.cron, now) and self._last_fired.get(job.id) != marker:
                        self.cron_queue.append(job)
                        self._last_fired[job.id] = marker
                        if not job.recurring:
                            del self.scheduled_jobs[job.id]

    def make_pre_turn(self):
        def pre_turn(messages):
            for job in self.consume():
                messages.append({"role": "user", "content": f"[Scheduled] {job.prompt}"})
        return pre_turn


def cron_specs(scheduler: CronScheduler) -> list[ToolSpec]:
    return [
        ToolSpec("schedule_cron", "Schedule a cron job that injects a prompt when it fires.",
                 {"type": "object",
                  "properties": {"cron": {"type": "string"},
                                 "prompt": {"type": "string"},
                                 "recurring": {"type": "boolean"},
                                 "durable": {"type": "boolean"}},
                  "required": ["cron", "prompt"]},
                 lambda cron, prompt, recurring=True, durable=True:
                     ToolResult(scheduler.schedule(cron, prompt, recurring, durable).id)),
        ToolSpec("list_crons", "List scheduled cron jobs.",
                 {"type": "object", "properties": {}},
                 lambda: ToolResult("\n".join(f"{j.id} {j.cron} {j.prompt}"
                                              for j in scheduler.list_jobs()) or "(none)")),
        ToolSpec("cancel_cron", "Cancel a scheduled cron job.",
                 {"type": "object", "properties": {"job_id": {"type": "string"}},
                  "required": ["job_id"]},
                 lambda job_id: ToolResult(scheduler.cancel(job_id))),
    ]
