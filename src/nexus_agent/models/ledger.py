"""Dual-loop Task Ledger models for managing state, facts, and task topology."""

from __future__ import annotations

import time
import uuid
from enum import Enum

from pydantic import BaseModel, Field

from nexus_agent.models.envelope import Artifact, TaskEnvelope


class TaskStatus(str, Enum):
    """Execution status of a task node."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class FactRecord(BaseModel):
    """An established, confirmed fact discovered by any agent in the ledger."""

    fact_id: str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    content: str
    source_agent: str
    timestamp: float = Field(default_factory=time.time)


class TaskNode(BaseModel):
    """A node in the task execution graph."""

    task_id: str
    assigned_agent_id: str
    envelope: TaskEnvelope
    dependencies: list[str] = Field(default_factory=list)
    status: TaskStatus = TaskStatus.PENDING
    result_artifacts: list[Artifact] = Field(default_factory=list)
    error_message: str | None = None


class TaskLedger(BaseModel):
    """Dynamic task ledger maintaining global state, facts, and dependency progression."""

    ledger_id: str = Field(default_factory=lambda: f"ledger_{str(uuid.uuid4())[:8]}")
    tasks: dict[str, TaskNode] = Field(default_factory=dict)
    facts: list[FactRecord] = Field(default_factory=list)

    def add_task(self, task: TaskNode) -> None:
        """Register a task node into the ledger."""
        self.tasks[task.task_id] = task

    def get_ready_tasks(self) -> list[TaskNode]:
        """Return tasks that are PENDING and all their dependencies are COMPLETED."""
        ready: list[TaskNode] = []
        for task in self.tasks.values():
            if task.status != TaskStatus.PENDING:
                continue
            deps_met = True
            for dep_id in task.dependencies:
                dep_task = self.tasks.get(dep_id)
                if not dep_task or dep_task.status != TaskStatus.COMPLETED:
                    deps_met = False
                    break
            if deps_met:
                ready.append(task)
        return ready

    def record_fact(self, content: str, source_agent: str) -> FactRecord:
        """Record an established fact discovered during execution."""
        fact = FactRecord(content=content, source_agent=source_agent)
        self.facts.append(fact)
        return fact

    def update_task_status(
        self,
        task_id: str,
        status: TaskStatus,
        artifacts: list[Artifact] | None = None,
        error: str | None = None,
    ) -> None:
        """Update a task's status and its produced artifacts or error."""
        if task_id in self.tasks:
            task = self.tasks[task_id]
            task.status = status
            if artifacts:
                task.result_artifacts.extend(artifacts)
            if error:
                task.error_message = error

    def is_finished(self) -> bool:
        """Check if all tasks are in terminal states (COMPLETED, FAILED, or CANCELLED)."""
        if not self.tasks:
            return True
        terminal = {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
        return all(t.status in terminal for t in self.tasks.values())
