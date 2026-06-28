from __future__ import annotations
from pathlib import Path
import yaml
from ottercode.core.tools import ToolSpec, ToolResult
from ottercode.paths import workdir


def skills_dir_default() -> Path:
    return workdir() / "skills"


def _parse_frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    try:
        end = text.index("\n---", 3)
    except ValueError:
        return {}, text
    meta = yaml.safe_load(text[3:end]) or {}
    body = text[end + 4:].lstrip("\n")
    return meta if isinstance(meta, dict) else {}, body


class SkillRegistry:
    def __init__(self):
        self.skills: dict[str, dict] = {}

    def scan(self, skills_dir: Path) -> None:
        skills_dir = Path(skills_dir)
        if not skills_dir.is_dir():
            return
        for d in skills_dir.iterdir():
            manifest = d / "SKILL.md"
            if not manifest.is_file():
                continue
            raw = manifest.read_text(encoding="utf-8")
            meta, body = _parse_frontmatter(raw)
            name = meta.get("name", d.name)
            desc = meta.get("description", raw.split("\n")[0].lstrip("#").strip())
            self.skills[name] = {"name": name, "description": desc, "content": body}

    def list_catalog(self) -> str:
        if not self.skills:
            return "(no skills available)"
        lines = [f"- **{s['name']}**: {s['description']}" for s in self.skills.values()]
        return "\n".join(lines)

    def load(self, name: str) -> str:
        skill = self.skills.get(name)
        if not skill:
            return f"Skill not found: {name}"
        return skill["content"]


def load_skill_spec(reg: SkillRegistry) -> ToolSpec:
    return ToolSpec(
        "load_skill",
        "Load the full content of a skill by name.",
        {"type": "object",
         "properties": {"name": {"type": "string"}},
         "required": ["name"]},
        lambda name: ToolResult(reg.load(name)),
    )
