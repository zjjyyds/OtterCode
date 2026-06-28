from __future__ import annotations
import threading
from itertools import count

SLOW_KEYWORDS = ("install", "build", "test", "deploy", "compile",
                 "docker build", "pip install", "npm install",
                 "cargo build", "pytest", "make")


class BackgroundRunner:
    def __init__(self):
        self._tasks: dict[str, dict] = {}
        self._results: dict[str, str] = {}
        self._lock = threading.Lock()
        self._counter = count(1)

    def should_run_background(self, tool_name: str, tool_input: dict) -> bool:
        if tool_input.get("run_in_background"):
            return True
        if tool_name != "bash":
            return False
        cmd = str(tool_input.get("command", "")).lower()
        return any(k in cmd for k in SLOW_KEYWORDS)

    def start(self, tool_name: str, tool_input: dict, dispatch_fn) -> str:
        with self._lock:
            bg_id = f"bg_{next(self._counter):04d}"
            self._tasks[bg_id] = {
                "tool": tool_name,
                "command": tool_input.get("command", ""),
                "status": "running",
            }
        t = threading.Thread(target=self._worker,
                             args=(bg_id, tool_name, tool_input, dispatch_fn),
                             daemon=True)
        t.start()
        return bg_id

    def _worker(self, bg_id, tool_name, tool_input, dispatch_fn):
        try:
            output = dispatch_fn(tool_name, tool_input)
        except Exception as e:
            output = f"Error: {e}"
        with self._lock:
            self._tasks[bg_id]["status"] = "completed"
            self._results[bg_id] = output

    def collect(self) -> list[str]:
        out = []
        with self._lock:
            for bg_id, task in list(self._tasks.items()):
                if task["status"] == "completed":
                    summary = self._results.get(bg_id, "")[:2000]
                    out.append(
                        f"<task_notification>\n"
                        f"  <task_id>{bg_id}</task_id>\n"
                        f"  <status>completed</status>\n"
                        f"  <command>{task['command']}</command>\n"
                        f"  <summary>{summary}</summary>\n"
                        f"</task_notification>")
                    del self._tasks[bg_id]
                    self._results.pop(bg_id, None)
        return out

    def has_pending(self) -> bool:
        with self._lock:
            return any(t["status"] == "running" for t in self._tasks.values())
