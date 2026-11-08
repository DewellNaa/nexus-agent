"""Base abstract driver for heterogeneous agents."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from nexus_agent.models.envelope import AgentEvent, AgentManifest, TaskEnvelope


class BaseAgentDriver(ABC):
    """Abstract interface that all agent drivers must implement."""

    def __init__(self, manifest: AgentManifest) -> None:
        self.manifest = manifest
        self.agent_id = manifest.agent_id

    @abstractmethod
    async def dispatch(self, task: TaskEnvelope) -> AsyncIterator[AgentEvent]:
        """Dispatch a task to the native agent and yield normalized streaming events."""

    @abstractmethod
    async def interrupt(self, task_id: str) -> bool:
        """Interrupt or abort an ongoing task execution safely."""
