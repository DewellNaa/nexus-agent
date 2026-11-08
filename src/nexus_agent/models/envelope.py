"""Envelope and artifact models."""

from __future__ import annotations

import time
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class EventType(str, Enum):
    """Event types emitted during agent execution."""

    THINKING = "thinking"
    TOOL_CALL = "tool_call"
    PROGRESS = "progress"
    ARTIFACT_PRODUCED = "artifact_produced"
    ERROR = "error"
    COMPLETED = "completed"


class AgentEvent(BaseModel):
    """Streaming event emitted by an agent driver."""

    task_id: str
    event_type: EventType
    raw_payload: str
    timestamp: float = Field(default_factory=time.time)
    metadata: dict[str, Any] = Field(default_factory=dict)


class Artifact(BaseModel):
    """A concrete work product produced or consumed by agents."""

    artifact_id: str
    name: str
    artifact_type: str = "generic"
    uri: str
    content_hash: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class TaskEnvelope(BaseModel):
    """Self-contained, goal-driven task payload passed to an agent."""

    task_id: str
    goal: str
    input_artifacts: list[Artifact] = Field(default_factory=list)
    parameters: dict[str, Any] = Field(default_factory=dict)
    output_contract: dict[str, Any] = Field(default_factory=dict)
    timeout_seconds: int = 300


class AgentManifest(BaseModel):
    """Metadata describing an agent's identity, driver, and capabilities."""

    agent_id: str
    name: str
    driver_type: str
    capabilities: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
