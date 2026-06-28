from __future__ import annotations
from ottercode.core.config import Config, load_config


def test_defaults():
    c = Config(llm_backend="anthropic", model="m")
    assert c.enable_planning is True
    assert c.enable_team is True
    assert c.enable_compact is True


def test_load_config_from_env(monkeypatch):
    monkeypatch.setenv("OTTER_LLM_BACKEND", "openai")
    monkeypatch.setenv("OTTER_MODEL", "glm-4.6")
    c = load_config()
    assert c.llm_backend == "openai"
    assert c.model == "glm-4.6"
