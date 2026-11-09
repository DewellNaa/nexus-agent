"""Skill definition and metadata models."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class SkillDefinition(BaseModel):
    """Modular, on-demand skill pack loaded into agent execution context."""

    skill_id: str
    name: str
    description: str
    instructions: str
    triggers: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
