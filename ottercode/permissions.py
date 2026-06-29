from __future__ import annotations
from pathlib import Path
from ottercode.paths import workdir

DENY_LIST = ["rm -rf /", "sudo", "shutdown", "reboot", "mkfs", "dd if=", "> /dev/sda"]


def _escapes_workspace(path_str: str) -> bool:
    base = workdir().resolve()
    try:
        resolved = (base / path_str).resolve()
    except Exception:
        return True
    return not resolved.is_relative_to(base)


RULES = [
    {"tools": ["write_file", "edit_file", "read_file"],
     "check": lambda args: _escapes_workspace(args.get("path", "")),
     "message": "Path escapes workspace"},
    {"tools": ["bash"],
     "check": lambda args: any(k in " ".join(args.get("command", "").split())
                                for k in [" rm -rf", " > /etc/", "chmod 777 /"]),
     "message": "Destructive command"},
]


class PermissionChecker:
    """A PreToolUse hook that gates tool calls by a deny list and rules."""

    def check(self, tool_name: str, args: dict) -> str | None:
        if tool_name == "bash":
            cmd = args.get("command", "")
            # Collapse all whitespace runs to single spaces so the deny list
            # can't be bypassed with extra spacing (e.g. "rm  -rf /").
            normalized = " ".join(cmd.split())
            for bad in DENY_LIST:
                if bad in normalized:
                    return f"Permission denied: blocked command ({bad})"
        for rule in RULES:
            if tool_name in rule["tools"] and rule["check"](args):
                return f"Permission denied: {rule['message']}"
        return None

    def as_pre_tool_use(self):
        def pre_tool_use(tool_call):
            return self.check(tool_call.name, tool_call.input)
        return pre_tool_use