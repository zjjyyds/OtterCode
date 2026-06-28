from __future__ import annotations
import pytest
from ottercode import paths


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """Isolated workspace dir for each test."""
    monkeypatch.chdir(tmp_path)
    paths.set_workdir(tmp_path)
    return tmp_path
