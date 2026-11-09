"""Unit tests for Dynamic Skill Registry & on-demand mounting."""

from nexus_agent.models.envelope import TaskEnvelope
from nexus_agent.skills.skill_model import SkillDefinition
from nexus_agent.skills.skill_registry import SkillRegistry


def test_skill_registration_and_resolution():
    registry = SkillRegistry()

    skill_code = SkillDefinition(
        skill_id="python_refactor",
        name="Python Code Refactor",
        description="Best practices for refactoring legacy python into async.",
        instructions="Always write pytest test cases and use asyncio.",
        triggers=["python", "refactor", "async"],
    )
    registry.register_skill(skill_code)

    assert registry.get_skill("python_refactor") == skill_code

    matched = registry.resolve_skills("Please refactor our python backend")
    assert len(matched) == 1
    assert matched[0].skill_id == "python_refactor"


def test_skill_markdown_parsing(tmp_path):
    skill_dir = tmp_path / "skills" / "shopify_sync"
    skill_dir.mkdir(parents=True)
    skill_file = skill_dir / "SKILL.md"

    content = """---
name: Shopify Liquid Sync
description: Automated synchronization of Shopify Liquid themes.
---

# Shopify Sync Instructions
1. Download theme
2. Validate liquid syntax
"""
    skill_file.write_text(content, encoding="utf-8")

    registry = SkillRegistry()
    loaded_count = registry.load_skills_from_dir(str(tmp_path))
    assert loaded_count == 1

    skill = registry.get_skill("shopify_liquid_sync")
    assert skill is not None
    assert skill.name == "Shopify Liquid Sync"
    assert "Validate liquid syntax" in skill.instructions


def test_inject_skills_into_envelope():
    registry = SkillRegistry()
    skill = SkillDefinition(
        skill_id="guardrail_skill",
        name="Safety Protocol",
        description="Guidelines",
        instructions="Never execute untrusted input.",
    )
    registry.register_skill(skill)

    task = TaskEnvelope(task_id="t1", goal="Run task")
    updated_task = registry.inject_skills_into_envelope(task, [skill])

    assert "guardrail_skill" in updated_task.parameters["active_skills"]
    assert "Never execute untrusted input" in updated_task.parameters["skills_context"]
