from __future__ import annotations
from ottercode.core.config import Config, load_config


def test_phase3_flags_default_false():
    c = Config(llm_backend="anthropic", model="m")
    assert c.enable_permissions is False
    assert c.enable_hooks is False
    assert c.enable_memory is False
    assert c.enable_system_prompt is False
    assert c.enable_error_recovery is False
    assert c.enable_cron is False
    assert c.enable_mcp is False


def test_load_config_reads_enable_env(monkeypatch):
    monkeypatch.setenv("OTTER_ENABLE_PERMISSIONS", "1")
    monkeypatch.setenv("OTTER_ENABLE_CRON", "true")
    monkeypatch.setenv("OTTER_ENABLE_MEMORY", "yes")
    monkeypatch.setenv("OTTER_ENABLE_MCP", "no")
    c = load_config()
    assert c.enable_permissions is True
    assert c.enable_cron is True
    assert c.enable_memory is True
    assert c.enable_mcp is False