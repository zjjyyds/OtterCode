from __future__ import annotations
from pathlib import Path

_workdir: Path = Path.cwd()


def workdir() -> Path:
    return _workdir


def set_workdir(path: Path | str) -> None:
    global _workdir
    _workdir = Path(path).resolve()
