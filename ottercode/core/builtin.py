from __future__ import annotations
import glob as _glob
import subprocess
from pathlib import Path
from ottercode.core.tools import safe_path, ToolResult

DANGEROUS = ["rm -rf /", "sudo", "shutdown", "reboot", "> /dev/"]


def run_bash(command: str, cwd: Path | None = None) -> str:
    from ottercode.paths import workdir
    base = Path(cwd) if cwd is not None else workdir()
    if any(d in command for d in DANGEROUS):
        return "Error: Dangerous command blocked"
    try:
        r = subprocess.run(command, shell=True, cwd=base,
                           capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120)
        out = (r.stdout + r.stderr).strip()
        return out[:50000] if out else "(no output)"
    except subprocess.TimeoutExpired:
        return "Error: Timeout (120s)"
    except (FileNotFoundError, OSError) as e:
        return f"Error: {e}"


def run_read(path: str, limit: int | None = None, cwd: Path | None = None) -> str:
    try:
        lines = safe_path(path, cwd).read_text(encoding="utf-8").splitlines()
        if limit and limit < len(lines):
            lines = lines[:limit] + [f"... ({len(lines) - limit} more lines)"]
        return "\n".join(lines)
    except Exception as e:
        return f"Error: {e}"


def run_write(path: str, content: str, cwd: Path | None = None) -> str:
    try:
        file_path = safe_path(path, cwd)
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} bytes to {path}"
    except Exception as e:
        return f"Error: {e}"


def run_edit(path: str, old_text: str, new_text: str, cwd: Path | None = None) -> str:
    try:
        file_path = safe_path(path, cwd)
        text = file_path.read_text(encoding="utf-8")
        if old_text not in text:
            return f"Error: text not found in {path}"
        file_path.write_text(text.replace(old_text, new_text, 1), encoding="utf-8")
        return f"Edited {path}"
    except Exception as e:
        return f"Error: {e}"


def run_glob(pattern: str, cwd: Path | None = None) -> str:
    from ottercode.paths import workdir
    base = Path(cwd) if cwd is not None else workdir()
    try:
        results = []
        for match in _glob.glob(pattern, root_dir=base):
            if (base / match).resolve().is_relative_to(base.resolve()):
                results.append(match)
        return "\n".join(results) if results else "(no matches)"
    except Exception as e:
        return f"Error: {e}"


def builtin_specs() -> list:
    """Return ToolSpecs for the built-in tools."""
    from ottercode.core.tools import ToolSpec
    return [
        ToolSpec("bash", "Run a shell command.",
                 {"type": "object",
                  "properties": {"command": {"type": "string"},
                                 "run_in_background": {"type": "boolean"}},
                  "required": ["command"]},
                 lambda command, run_in_background=False, cwd=None:
                     ToolResult(run_bash(command, cwd))),
        ToolSpec("read_file", "Read file contents.",
                 {"type": "object",
                  "properties": {"path": {"type": "string"},
                                 "limit": {"type": "integer"}},
                  "required": ["path"]},
                 lambda path, limit=None, cwd=None:
                     ToolResult(run_read(path, limit, cwd))),
        ToolSpec("write_file", "Write content to a file.",
                 {"type": "object",
                  "properties": {"path": {"type": "string"},
                                 "content": {"type": "string"}},
                  "required": ["path", "content"]},
                 lambda path, content, cwd=None:
                     ToolResult(run_write(path, content, cwd))),
        ToolSpec("edit_file", "Replace exact text in a file once.",
                 {"type": "object",
                  "properties": {"path": {"type": "string"},
                                 "old_text": {"type": "string"},
                                 "new_text": {"type": "string"}},
                  "required": ["path", "old_text", "new_text"]},
                 lambda path, old_text, new_text, cwd=None:
                     ToolResult(run_edit(path, old_text, new_text, cwd))),
        ToolSpec("glob", "Find files matching a glob pattern.",
                 {"type": "object",
                  "properties": {"pattern": {"type": "string"}},
                  "required": ["pattern"]},
                 lambda pattern, cwd=None:
                     ToolResult(run_glob(pattern, cwd))),
    ]
