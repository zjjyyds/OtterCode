from __future__ import annotations
import json
from ottercode.llm.base import Response, Block, ToolCall


class OpenAILLM:
    def __init__(self, model: str):
        self.model = model
        self._client = None

    def _ensure_client(self):
        if self._client is None:
            import os
            from openai import OpenAI
            self._client = OpenAI(
                base_url=os.getenv("OPENAI_BASE_URL") or None,
                api_key=os.getenv("OPENAI_API_KEY") or "dummy")
        return self._client

    def _convert_messages(self, messages):
        out = []
        for m in messages:
            role = m["role"]
            content = m["content"]
            if isinstance(content, str):
                out.append({"role": role, "content": content})
                continue
            # list content
            if role == "assistant":
                texts = [b.get("text", "") for b in content
                         if isinstance(b, dict) and b.get("type") == "text"]
                tool_calls = []
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_use":
                        tool_calls.append({"id": b["id"], "type": "function",
                                           "function": {"name": b["name"],
                                                        "arguments": json.dumps(b.get("input", {}))}})
                entry = {"role": "assistant", "content": "\n".join(t for t in texts if t) or None}
                if tool_calls:
                    entry["tool_calls"] = tool_calls
                out.append(entry)
            elif role == "user":
                # tool_result blocks -> role "tool" messages
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        out.append({"role": "tool", "tool_call_id": b.get("tool_use_id"),
                                    "content": b.get("content", "")})
                    elif isinstance(b, dict) and b.get("type") == "text":
                        out.append({"role": "user", "content": b.get("text", "")})
        return out

    def _convert_tools(self, tools):
        if not tools:
            return None
        return [{"type": "function",
                 "function": {"name": t["name"], "description": t.get("description", ""),
                              "parameters": t.get("input_schema", {"type": "object"})}}
                for t in tools]

    def create(self, messages, system, tools) -> Response:
        client = self._ensure_client()
        oai_messages = [{"role": "system", "content": system}] + self._convert_messages(messages)
        response = client.chat.completions.create(
            model=self.model, messages=oai_messages,
            tools=self._convert_tools(tools), max_tokens=8000)
        msg = response.choices[0].message
        blocks = []
        tool_calls = []
        if getattr(msg, "content", None):
            blocks.append(Block(type="text", text=msg.content, tool_call=None))
        for tc in (getattr(msg, "tool_calls", None) or []):
            # Tolerate both the OpenAI SDK's Pydantic objects and plain dicts
            # (the latter are used by lightweight test fakes).
            func = tc["function"] if isinstance(tc, dict) else tc.function
            tc_id = tc["id"] if isinstance(tc, dict) else tc.id
            fname = func["name"] if isinstance(func, dict) else func.name
            fargs = func["arguments"] if isinstance(func, dict) else func.arguments
            try:
                inp = json.loads(fargs)
            except Exception:
                inp = {}
            call = ToolCall(id=tc_id, name=fname, input=inp)
            blocks.append(Block(type="tool_use", text=None, tool_call=call))
            tool_calls.append(call)
        stop = "tool_use" if tool_calls else "end_turn"
        return Response(content=blocks, stop_reason=stop, tool_calls=tool_calls)
