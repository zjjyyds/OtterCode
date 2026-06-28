from __future__ import annotations
import json
import time
from pathlib import Path
from ottercode.paths import workdir


class MessageBus:
    def __init__(self, mailbox_dir: Path | None = None):
        self.dir = Path(mailbox_dir) if mailbox_dir else workdir() / ".mailboxes"
        self.dir.mkdir(parents=True, exist_ok=True)

    def _inbox(self, agent: str) -> Path:
        return self.dir / f"{agent}.jsonl"

    def send(self, from_agent: str, to_agent: str, content: str,
             msg_type: str = "message", metadata: dict | None = None) -> None:
        msg = {"from": from_agent, "to": to_agent, "content": content,
               "type": msg_type, "ts": time.time()}
        if metadata:
            msg["metadata"] = metadata
        with self._inbox(to_agent).open("a", encoding="utf-8") as f:
            f.write(json.dumps(msg, ensure_ascii=False) + "\n")

    def read_inbox(self, agent: str) -> list[dict]:
        inbox = self._inbox(agent)
        if not inbox.exists():
            return []
        lines = inbox.read_text(encoding="utf-8").splitlines()
        inbox.unlink()
        return [json.loads(l) for l in lines if l.strip()]

    def peek(self, agent: str) -> bool:
        inbox = self._inbox(agent)
        return inbox.exists() and inbox.stat().st_size > 0
