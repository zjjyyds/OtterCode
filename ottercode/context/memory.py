from __future__ import annotations
import json
import re
from pathlib import Path
import yaml
from ottercode.paths import workdir

MEMORY_TYPES = ["user", "feedback", "project", "reference"]
CONSOLIDATE_THRESHOLD = 10
_RELEVANT_TAG_OPEN = "<relevant_memories>"
_RELEVANT_TAG_CLOSE = "</relevant_memories>"


def _memory_dir() -> Path:
    d = workdir() / ".memory"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _index_path() -> Path:
    return _memory_dir() / "MEMORY.md"


def _slug(name: str) -> str:
    return re.sub(r'[^a-z0-9-]+', '-', name.lower()).strip('-') or "memory"


def _parse_frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    try:
        end = text.index("\n---", 3)
    except ValueError:
        return {}, text
    try:
        meta = yaml.safe_load(text[3:end]) or {}
    except Exception:
        return {}, text
    body = text[end + 4:].lstrip("\n")
    return (meta if isinstance(meta, dict) else {}), body


def list_memory_files() -> list[dict]:
    out = []
    for p in sorted(_memory_dir().glob("*.md")):
        if p.name == "MEMORY.md":
            continue
        meta, body = _parse_frontmatter(p.read_text(encoding="utf-8"))
        out.append({"filename": p.stem, "name": meta.get("name", p.stem),
                    "description": meta.get("description", ""),
                    "type": meta.get("type", "reference"), "body": body})
    return out


def write_memory_file(name: str, mem_type: str, description: str, body: str) -> Path:
    slug = _slug(name)
    path = _memory_dir() / f"{slug}.md"
    front = ("---\n"
             f"name: {yaml.safe_dump(name, default_style='\"').strip()}\n"
             f"description: {yaml.safe_dump(description, default_style='\"').strip()}\n"
             f"type: {yaml.safe_dump(mem_type, default_style='\"').strip()}\n"
             "---\n")
    path.write_text(front + body + "\n", encoding="utf-8")
    _rebuild_index()
    return path


def read_memory_file(filename: str) -> str | None:
    path = _memory_dir() / f"{_slug(filename)}.md"
    if not path.exists():
        return None
    _, body = _parse_frontmatter(path.read_text(encoding="utf-8"))
    return body


def read_memory_index() -> str:
    p = _index_path()
    if not p.exists():
        return ""
    return p.read_text(encoding="utf-8")


def _rebuild_index() -> None:
    lines = ["# Memory Index", ""]
    for m in list_memory_files():
        lines.append(f"- [{m['name']}]({m['filename']}.md) — {m['description']}")
    _index_path().write_text("\n".join(lines) + "\n", encoding="utf-8")


def _select_filenames(messages, client) -> list[str]:
    recent = " ".join(str(m.get("content", "")) for m in messages[-3:])[:2000]
    catalog = "\n".join(f"{m['filename']}: {m['description']}" for m in list_memory_files())
    if not catalog:
        return []
    resp = client.create(
        [{"role": "user",
          "content": f"Pick relevant memory filenames (JSON string array) for:\n{recent}\n\nCatalog:\n{catalog}"}],
        "Return only a JSON string array of filenames.", [])
    text = ""
    for b in resp.content:
        if b.type == "text" and b.text:
            text = b.text
            break
    try:
        arr = json.loads(text)
        return [str(x) for x in arr][:5] if isinstance(arr, list) else []
    except Exception:
        return []


def load_memories(messages, client) -> str:
    files = list_memory_files()
    if not files:
        return ""
    selected = _select_filenames(messages, client)
    if not selected:
        return ""
    bodies = []
    for fn in selected:
        body = read_memory_file(fn)
        if body:
            bodies.append(body)
    if not bodies:
        return ""
    return f"{_RELEVANT_TAG_OPEN}\n" + "\n\n".join(bodies) + f"\n{_RELEVANT_TAG_CLOSE}"


def extract_memories(messages, client) -> None:
    recent = messages[-10:]
    resp = client.create(
        [{"role": "user",
          "content": f"Extract durable memories from this conversation as a JSON array of "
                     f"{{name,type,description,body}}. If none, return [].\n\n"
                     + json.dumps(recent, default=str)[:8000]}],
        "Return only a JSON array.", [])
    text = ""
    for b in resp.content:
        if b.type == "text" and b.text:
            text = b.text
            break
    try:
        items = json.loads(text)
    except Exception:
        items = []
    if not isinstance(items, list):
        return
    for it in items:
        if not isinstance(it, dict):
            continue
        name = it.get("name")
        if not name:
            continue
        write_memory_file(name, it.get("type", "reference"),
                          it.get("description", ""), it.get("body", ""))


def consolidate_memories(client) -> None:
    files = list_memory_files()
    if len(files) < CONSOLIDATE_THRESHOLD:
        return
    # Minimal consolidation: leave files as-is when below threshold behavior.
    # (Full LLM merge is out of scope for this teaching implementation.)


def make_pre_turn(client):
    def pre_turn(messages):
        if not messages:
            return
        loaded = load_memories(messages, client)
        if loaded and isinstance(messages[-1].get("content"), str):
            messages[-1]["content"] = loaded + "\n\n" + messages[-1]["content"]
    return pre_turn


def make_post_turn(client):
    def post_turn(response, messages):
        try:
            extract_memories(messages, client)
            consolidate_memories(client)
        except Exception:
            pass
    return post_turn
