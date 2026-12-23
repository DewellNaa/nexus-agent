"""In-memory registry for asynchronous MCP background jobs with a bounded event ring buffer."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any


@dataclass
class MCPJob:
    """Track a submitted async MCP task together with its orchestrator and live event buffer."""

    job_id: str
    ledger_id: str
    task_id: str
    db_path: str | None = None
    status: str = "submitted"
    events: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=100))
    asyncio_task: asyncio.Task[Any] | None = None
    orchestrator: Any = None
    driver_params: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    merge_gate: dict[str, Any] | None = None
    audit_valid: bool | None = None
    created_at: float = field(default_factory=time.time)

    def append_event(self, event: Any) -> None:
        """Record an AgentEvent in the ring buffer and capture merge gate metadata."""
        payload = {
            "type": getattr(event.event_type, "value", str(event.event_type)),
            "task_id": event.task_id,
            "payload": event.raw_payload,
        }
        gate = event.metadata.get("merge_gate") if hasattr(event, "metadata") else None
        if isinstance(gate, dict):
            self.merge_gate = gate
        self.events.append(payload)


class _MCPJobRegistry:
    """Hold strong references to active asyncio tasks so background jobs cannot be garbage-collected."""

    def __init__(self) -> None:
        self._jobs: dict[str, MCPJob] = {}

    def create(
        self,
        *,
        job_id: str,
        ledger_id: str,
        task_id: str,
        db_path: str | None = None,
        orchestrator: Any = None,
        driver_params: dict[str, Any] | None = None,
    ) -> MCPJob:
        job = MCPJob(
            job_id=job_id,
            ledger_id=ledger_id,
            task_id=task_id,
            db_path=db_path,
            orchestrator=orchestrator,
            driver_params=dict(driver_params or {}),
        )
        self._jobs[job_id] = job
        return job

    def register(self, job: MCPJob) -> MCPJob:
        self._jobs[job.job_id] = job
        return job

    def get(self, job_id: str) -> MCPJob | None:
        return self._jobs.get(job_id)

    def find_by_ledger(self, db_path: str, ledger_id: str) -> MCPJob | None:
        for job in self._jobs.values():
            if job.ledger_id == ledger_id and (job.db_path or "") == (db_path or ""):
                return job
        return None

    def all(self) -> dict[str, MCPJob]:
        return dict(self._jobs)
