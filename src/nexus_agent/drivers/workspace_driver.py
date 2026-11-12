"""Workspace file-based driver for IDE agents (e.g. Qoder, Cursor)."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator

from nexus_agent.drivers.base import BaseAgentDriver
from nexus_agent.models.envelope import (
    AgentEvent,
    AgentManifest,
    Artifact,
    EventType,
    TaskEnvelope,
)


class WorkspaceDriver(BaseAgentDriver):
    """Driver that interacts with IDE agents via workspace task injection & file listening."""

    def __init__(
        self,
        manifest: AgentManifest,
        workspace_dir: str,
        spec_filename: str = "task_spec.json",
        poll_interval: float = 0.5,
    ) -> None:
        super().__init__(manifest)
        self.workspace_dir = workspace_dir
        self.spec_filename = spec_filename
        self.poll_interval = poll_interval
        self._interrupted_tasks = set()

    async def dispatch(self, task: TaskEnvelope) -> AsyncIterator[AgentEvent]:
        """Write task envelope to the workspace directory and poll for outputs."""
        os.makedirs(self.workspace_dir, exist_ok=True)
        spec_path = os.path.join(self.workspace_dir, self.spec_filename)

        spec_data = {
            "task_id": task.task_id,
            "goal": task.goal,
            "input_artifacts": [a.model_dump() for a in task.input_artifacts],
            "parameters": task.parameters,
            "output_contract": task.output_contract,
        }

        with open(spec_path, "w", encoding="utf-8") as f:
            json.dump(spec_data, f, indent=2, ensure_ascii=False)

        yield AgentEvent(
            task_id=task.task_id,
            event_type=EventType.PROGRESS,
            raw_payload=f"Injected task spec into {spec_path}",
        )

        expected_file = task.output_contract.get("expected_file")
        if not expected_file:
            # If no specific output file is required, treat injection as completed
            yield AgentEvent(
                task_id=task.task_id,
                event_type=EventType.COMPLETED,
                raw_payload="Workspace task dispatched successfully",
            )
            return

        expected_path = os.path.join(self.workspace_dir, expected_file)
        loop = asyncio.get_running_loop()
        start_time = loop.time()
        timeout = task.timeout_seconds

        while True:
            if task.task_id in self._interrupted_tasks:
                self._interrupted_tasks.remove(task.task_id)
                yield AgentEvent(
                    task_id=task.task_id,
                    event_type=EventType.ERROR,
                    raw_payload="Workspace task execution cancelled",
                )
                return

            if os.path.exists(expected_path):
                artifact = Artifact(
                    artifact_id=f"art_{task.task_id}",
                    name=expected_file,
                    artifact_type="workspace_file",
                    uri=expected_path,
                )
                yield AgentEvent(
                    task_id=task.task_id,
                    event_type=EventType.ARTIFACT_PRODUCED,
                    raw_payload=f"Expected artifact detected: {expected_path}",
                    metadata={"artifact": artifact.model_dump()},
                )
                yield AgentEvent(
                    task_id=task.task_id,
                    event_type=EventType.COMPLETED,
                    raw_payload=f"Workspace agent completed with output {expected_file}",
                )
                return

            if loop.time() - start_time > timeout:
                yield AgentEvent(
                    task_id=task.task_id,
                    event_type=EventType.ERROR,
                    raw_payload=f"Timed out waiting for {expected_file} after {timeout}s",
                )
                return

            await asyncio.sleep(self.poll_interval)

    async def interrupt(self, task_id: str) -> bool:
        """Mark task as interrupted to cancel polling."""
        self._interrupted_tasks.add(task_id)
        return True
