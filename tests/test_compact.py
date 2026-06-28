from __future__ import annotations
from ottercode.context.compact import (
    estimate_size, snip_compact, micro_compact, tool_result_budget,
    _is_tool_result_message)


def test_estimate_size():
    msgs = [{"role": "user", "content": "hello"}]
    assert estimate_size(msgs) > 0


def test_micro_compact_shortens_old_results():
    long = "x" * 500
    msgs = [
        {"role": "assistant", "content": [{"type": "tool_use", "id": "1", "name": "bash", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1", "content": long}]},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "2", "name": "bash", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "2", "content": long}]},
    ]
    out = micro_compact(msgs, keep_recent=1)
    # oldest tool_result gets compacted
    first_content = out[1]["content"][0]["content"]
    assert "compacted" in first_content.lower() or len(first_content) < 500


def test_snip_compact_trims_long_history():
    msgs = [{"role": "user", "content": f"msg {i}"} for i in range(60)]
    out = snip_compact(msgs, max_messages=10)
    assert len(out) <= 11  # 10 + snip marker


def test_tool_result_budget_no_crash_without_client(workspace):
    msgs = [{"role": "user", "content": "x"}]
    out = tool_result_budget(msgs)
    assert isinstance(out, list)


def test_snip_compact_preserves_tool_pairs():
    # A tool_use assistant turn + its tool_result user turn straddle the naive
    # tail boundary. A blind head(3) + marker + tail slice would drop the
    # tool_use into the snipped middle, orphaning the tool_result at the start
    # of the tail -- an invalid sequence for the LLM API on the next turn.
    msgs = [
        # head (3 plain messages, indices 0-2)
        {"role": "user", "content": "msg 0"},
        {"role": "assistant", "content": "msg 1"},
        {"role": "user", "content": "msg 2"},
        # middle (snipped under naive slice, indices 3-4)
        {"role": "assistant", "content": "msg 3"},
        {"role": "user", "content": "msg 4"},
        # index 5: tool_use -> snipped by naive slice, orphaning its result
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": "tool-1", "name": "bash", "input": {}}]},
        # index 6: tool_result -> first tail message under naive slice (orphan)
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "tool-1", "content": "result"}]},
    ]
    # remaining tail (indices 7-11) so len > max_messages and the trim triggers
    for i in range(7, 12):
        msgs.append({"role": "user", "content": f"msg {i}"})

    out = snip_compact(msgs, max_messages=10)

    # Locate the snip marker inserted between head and tail.
    marker_idx = next(
        i for i, m in enumerate(out)
        if isinstance(m.get("content"), str)
        and m["content"].startswith("[snipped"))

    # The tail must not begin with an orphan tool_result message: its matching
    # tool_use would have been discarded into the snipped middle.
    assert not _is_tool_result_message(out[marker_idx + 1]), (
        "tail starts with an orphan tool_result whose tool_use was snipped")

    # Forward scan: every tool_result must have a preceding tool_use, and
    # every tool_use must have a following tool_result.
    seen_tool_uses = set()
    for m in out:
        content = m.get("content")
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use":
                seen_tool_uses.add(b.get("id"))
            elif b.get("type") == "tool_result":
                tid = b.get("tool_use_id")
                assert tid in seen_tool_uses, (
                    "tool_result without a preceding matching tool_use")
                seen_tool_uses.discard(tid)
    # Every tool_use we saw got matched (the symmetric check).
    assert not seen_tool_uses, (
        "tool_use(s) without a following matching tool_result")


def test_snip_compact_preserves_head_side_tool_use():
    # The head's last message (index 2 = head_end - 1) is an assistant turn
    # containing a tool_use block, and its matching tool_result user turn sits
    # in the region that the naive snip would discard (the middle). The head-side
    # fix in snip_compact must drop the orphaned tool_use from the head to avoid
    # a dangling tool_use at the snip boundary.
    msgs = [
        # head (indices 0-1: plain messages)
        {"role": "user", "content": "msg 0"},
        {"role": "assistant", "content": "msg 1"},
        # index 2: tool_use -- last head message under naive slice (head_end = 3)
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": "head-tool", "name": "bash", "input": {}}]},
        # index 3: tool_result -- would be snipped, orphaning the tool_use
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "head-tool", "content": "result"}]},
        # remaining to exceed max_messages (total = 12, max_messages = 10)
    ]
    for i in range(4, 12):
        msgs.append({"role": "user", "content": f"msg {i}"})

    out = snip_compact(msgs, max_messages=10)

    # Symmetric invariant: every tool_use must have a following matching
    # tool_result. Scan forward tracking unmatched tool_uses.
    unmatched = set()
    for m in out:
        content = m.get("content")
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use":
                unmatched.add(b.get("id"))
            elif b.get("type") == "tool_result":
                tid = b.get("tool_use_id")
                assert tid in unmatched, (
                    "tool_result without a preceding matching tool_use")
                unmatched.discard(tid)
    # After scanning, no tool_use should remain unmatched.
    assert not unmatched, (
        f"tool_use(s) without following tool_result: {unmatched}")
