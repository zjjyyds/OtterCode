from __future__ import annotations
from ottercode.context.compact import (
    estimate_size, snip_compact, micro_compact, tool_result_budget)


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