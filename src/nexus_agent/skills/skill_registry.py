"""Dynamic skill registry: on-demand skill discovery, mounting, and context injection."""

from __future__ import annotations

import os
import re

from nexus_agent.models.envelope import TaskEnvelope
from nexus_agent.skills.skill_model import SkillDefinition


class SkillRegistry:
    """Central repository for portable on-demand agent skills."""

    def __init__(self) -> None:
        self._skills: dict[str, SkillDefinition] = {}

    def register_skill(self, skill: SkillDefinition) -> None:
        """Register a skill definition into the registry."""
        self._skills[skill.skill_id] = skill

    def get_skill(self, skill_id: str) -> SkillDefinition | None:
        """Retrieve a skill definition by ID."""
        return self._skills.get(skill_id)

    def list_skills(self) -> list[SkillDefinition]:
        """List all registered skills."""
        return list(self._skills.values())

    def load_skill_from_markdown(self, file_path: str) -> SkillDefinition | None:
        """Parse a standard SKILL.md file with YAML frontmatter."""
        if not os.path.exists(file_path):
            return None

        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()

        name = os.path.basename(os.path.dirname(file_path)) or "custom_skill"
        desc = ""
        instructions = content

        # Simple YAML frontmatter parser
        if content.startswith("---"):
            parts = content.split("---", 2)
            if len(parts) >= 3:
                frontmatter = parts[1]
                instructions = parts[2].strip()

                name_match = re.search(r"name:\s*(.+)", frontmatter)
                if name_match:
                    name = name_match.group(1).strip().strip("\"'")

                desc_match = re.search(r"description:\s*(.+)", frontmatter)
                if desc_match:
                    desc = desc_match.group(1).strip().strip("\"'")

        skill = SkillDefinition(
            skill_id=name.lower().replace(" ", "_"),
            name=name,
            description=desc,
            instructions=instructions,
            triggers=[w.lower() for w in name.split() if len(w) > 2],
        )
        self.register_skill(skill)
        return skill

    def load_skills_from_dir(self, directory: str) -> int:
        """Recursively scan a directory for SKILL.md files and register them."""
        loaded_count = 0
        if not os.path.exists(directory):
            return 0

        for root, _, files in os.walk(directory):
            for file in files:
                if file.lower() == "skill.md":
                    full_path = os.path.join(root, file)
                    skill = self.load_skill_from_markdown(full_path)
                    if skill:
                        loaded_count += 1
        return loaded_count

    def resolve_skills(self, objective: str) -> list[SkillDefinition]:
        """Match and resolve applicable skills based on objective text."""
        obj_lower = objective.lower()
        matched: list[SkillDefinition] = []

        for skill in self._skills.values():
            # Check skill_id and non-empty triggers
            if (
                skill.skill_id.lower() in obj_lower
                or skill.name.lower() in obj_lower
                or any(t.lower() in obj_lower for t in skill.triggers if t and t.strip())
            ):
                matched.append(skill)

        return matched

    def inject_skills_into_envelope(
        self,
        task: TaskEnvelope,
        skills: list[SkillDefinition],
    ) -> TaskEnvelope:
        """Inject resolved skills into the task envelope without mutating global prompt."""
        if not skills:
            return task

        skills_markdown = "\n\n".join(
            [f"### 📦 Skill Pack: {s.name}\n{s.instructions}" for s in skills]
        )

        # Append skills instructions to parameters under 'active_skills'
        task.parameters["active_skills"] = [s.skill_id for s in skills]
        task.parameters["skills_context"] = skills_markdown
        return task
