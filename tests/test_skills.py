from __future__ import annotations
from ottercode.planning.skills import SkillRegistry, load_skill_spec


def _make_skill(workspace, name, desc, body):
    d = workspace / "skills" / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {desc}\n---\n{body}")


def test_scan_and_load(workspace):
    _make_skill(workspace, "pdf", "Extract PDF text", "Full skill body here.")
    reg = SkillRegistry()
    reg.scan(workspace / "skills")
    catalog = reg.list_catalog()
    assert "pdf" in catalog
    assert "Extract PDF text" in catalog
    assert reg.load("pdf") == "Full skill body here."
    assert "not found" in reg.load("nope").lower()


def test_load_skill_spec_dispatches(workspace):
    _make_skill(workspace, "x", "d", "body")
    reg = SkillRegistry()
    reg.scan(workspace / "skills")
    spec = load_skill_spec(reg)
    result = spec.handler(name="x")
    assert "body" in result.content
