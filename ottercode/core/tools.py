from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
from ottercode.paths import workdir


@dataclass
class ToolResult:
    content: str
    is_error: bool = False


@dataclass
class ToolSpec:
    name: str
    description: str
    input_schema: dict
    handler: callable  # (input: dict) -> ToolResult | str


@dataclass
class Registry:
    _specs: dict = field(default_factory=dict)

    def register(self, spec: ToolSpec) -> None:
        self._specs[spec.name] = spec

    def specs(self) -> list[dict]:
        return [{"name": s.name, "description": s.description,
                 "input_schema": s.input_schema}
                for s in self._specs.values()]

    def dispatch(self, name: str, input: dict) -> ToolResult:
        spec = self._specs.get(name)
        if spec is None:
            return ToolResult(f"Unknown tool: {name}", is_error=True)
        try:
            out = spec.handler(**input)
            if isinstance(out, ToolResult):
                return out
            return ToolResult(str(out))
        except Exception as e:
            return ToolResult(f"Error: {e}", is_error=True)


def safe_path(p: str, cwd: Path | None = None) -> Path:
    base = Path(cwd) if cwd is not None else workdir()
    path = (base / p).resolve()
    if not path.is_relative_to(base.resolve()):
        raise ValueError(f"Path escapes workspace: {p}")
    return path
