from __future__ import annotations
import os


def make_client(config) -> "object":
    """Build an LLMClient from a Config. Imports backend lazily."""
    backend = config.llm_backend
    if backend == "anthropic":
        from ottercode.llm.anthropic import AnthropicLLM
        return AnthropicLLM(model=config.model)
    if backend == "openai":
        from ottercode.llm.openai_compat import OpenAILLM
        return OpenAILLM(model=config.model)
    raise ValueError(f"unknown llm_backend: {backend}")
