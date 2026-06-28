from __future__ import annotations
import json
from pathlib import Path
from ottercode.core.tools import ToolSpec, ToolResult
from ottercode.paths import workdir

CONTEXT_LIMIT = 50000
PERSIST_THRESHOLD = 30000
KEEP_RECENT = 3
COMPACT_PLACEHOLDER = "[Earlier tool result compacted. Re-run if needed.]"


def estimate_size(messages) -> int:
    try:
        return len(json.dumps(messages, default=str))
    except Exception:
        return sum(len(str(m)) for m in messages)


def _is_tool_result_message(msg) -> bool:
    c = msg.get("content")
    return isinstance(c, list) and any(
        isinstance(b, dict) and b.get("type") == "tool_result" for b in c)


def _has_tool_use(msg) -> bool:
    c = msg.get("content")
    return isinstance(c, list) and any(
        isinstance(b, dict) and b.get("type") == "tool_use" for b in c)


def _collect_tool_results(messages):
    out = []
    for i, m in enumerate(messages):
        if _is_tool_result_message(m):
            for j, b in enumerate(m["content"]):
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    out.append((i, j, b))
    return out


def snip_compact(messages, max_messages=50) -> list:
    if len(messages) <= max_messages:
        return list(messages)
    head = 3
    tail = max_messages - head - 1
    head_end = head
    tail_start = len(messages) - tail
    # Tail side: if the tail begins with an orphan tool_result whose matching
    # tool_use was discarded into the snipped middle, walk left so the pair's
    # origin (the tool_use-bearing assistant turn) is kept in the tail. A run of
    # consecutive tool_result messages from one assistant turn is handled by
    # decrementing past all of them before landing on the tool_use.
    while tail_start > head_end and _is_tool_result_message(messages[tail_start]):
        tail_start -= 1
    # After the loop the tool_use-bearing assistant turn (if any) sits at
    # tail_start and is therefore included in the tail; nothing more to do.
    # Head side: if the head ends with an assistant tool_use whose tool_result
    # would be snipped, drop that orphaned tool_use into the snipped region too.
    if head_end > 1 and _has_tool_use(messages[head_end - 1]):
        head_end -= 1
    snipped = tail_start - head_end
    return (list(messages[:head_end]) +
            [{"role": "user", "content": f"[snipped {snipped} messages]"}] +
            list(messages[tail_start:]))


def micro_compact(messages, keep_recent=KEEP_RECENT) -> list:
    results = _collect_tool_results(messages)
    if len(results) <= keep_recent:
        return list(messages)
    to_compact = results[:-keep_recent]
    out = [json.loads(json.dumps(m, default=str)) for m in messages]
    for i, j, _ in to_compact:
        content = out[i]["content"][j].get("content", "")
        if isinstance(content, str) and len(content) > 120:
            out[i]["content"][j]["content"] = COMPACT_PLACEHOLDER
    return out


def tool_result_budget(messages, max_bytes=200_000) -> list:
    results = _collect_tool_results(messages)
    total = sum(len(str(b.get("content", ""))) for _, _, b in results)
    if total <= max_bytes:
        return list(messages)
    out_dir = workdir() / ".task_outputs" / "tool-results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = [json.loads(json.dumps(m, default=str)) for m in messages]
    for i, j, b in sorted(results, key=lambda t: -len(str(t[2].get("content", "")))):
        if total <= max_bytes:
            break
        content = b.get("content", "")
        size = len(str(content))
        if size > PERSIST_THRESHOLD:
            tid = b.get("tool_use_id", "unknown")
            p = out_dir / f"{tid}.txt"
            p.write_text(str(content), encoding="utf-8")
            preview = str(content)[:2000]
            out[i]["content"][j]["content"] = (
                f"<persisted-output path={p}>\n{preview}\n</persisted-output>")
            total -= (size - len(out[i]["content"][j]["content"]))
    return out


def compact_history(messages, client) -> list:
    import time
    transcript_dir = workdir() / ".transcripts"
    transcript_dir.mkdir(parents=True, exist_ok=True)
    (transcript_dir / f"transcript_{int(time.time())}.jsonl").write_text(
        "\n".join(json.dumps(m, default=str) for m in messages), encoding="utf-8")
    blob = json.dumps(messages, default=str)[:80000]
    summary = client.create(
        [{"role": "user", "content": f"Summarize this conversation, keeping key decisions and file paths:\n{blob}"}],
        "You summarize agent conversations concisely.", [])
    text = ""
    for b in summary.content:
        if b.type == "text" and b.text:
            text = b.text
            break
    return [{"role": "user", "content": f"[Compacted]\n\n{text}"}]


def reactive_compact(messages, client) -> list:
    return compact_history(messages, client)


def compact_spec() -> ToolSpec:
    return ToolSpec(
        "compact",
        "Summarize earlier conversation to free context space.",
        {"type": "object",
         "properties": {"focus": {"type": "string"}}},
        lambda focus="": ToolResult("[use pre_turn compaction]"),
    )


def make_pre_turn(client, enabled: bool = True):
    def pre_turn(messages):
        if not enabled:
            return
        messages[:] = tool_result_budget(messages)
        messages[:] = snip_compact(messages)
        messages[:] = micro_compact(messages)
        if estimate_size(messages) > CONTEXT_LIMIT:
            messages[:] = compact_history(messages, client)
    return pre_turn