"""Dual-loop Task Ledger models for managing state, facts, and task topology.

Enhanced with SQLite persistent durability & checkpoint resumption.
"""

from __future__ import annotations

import json
import sqlite3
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
    attempts: int = 0
    max_retries: int = 0


class TaskLedger(BaseModel):
    """Dynamic task ledger maintaining global state, facts, and dependency progression.

    Optionally backed by SQLite for zero-loss checkpointing & crash resumption.
    """

    ledger_id: str = Field(default_factory=lambda: f"ledger_{str(uuid.uuid4())[:8]}")
    tasks: dict[str, TaskNode] = Field(default_factory=dict)
    facts: list[FactRecord] = Field(default_factory=list)
    db_path: str | None = None

    def model_post_init(self, context: object) -> None:
        """Initialize SQLite schema if db_path is provided."""
        if self.db_path:
            self._init_sqlite_db()

    def _init_sqlite_db(self) -> None:
        """Create sqlite tables for durable task logging (with additive column migration)."""
        if not self.db_path:
            return
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    ledger_id TEXT,
                    assigned_agent_id TEXT,
                    dependencies TEXT,
                    status TEXT,
                    envelope_json TEXT,
                    result_artifacts_json TEXT,
                    error_message TEXT,
                    attempts INTEGER DEFAULT 0,
                    max_retries INTEGER DEFAULT 0,
                    updated_at REAL
                )
            """)
            existing_cols = {
                row[1] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()
            }
            if "attempts" not in existing_cols:
                conn.execute("ALTER TABLE tasks ADD COLUMN attempts INTEGER DEFAULT 0")
            if "max_retries" not in existing_cols:
                conn.execute("ALTER TABLE tasks ADD COLUMN max_retries INTEGER DEFAULT 0")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS facts (
                    fact_id TEXT PRIMARY KEY,
                    ledger_id TEXT,
                    content TEXT,
                    source_agent TEXT,
                    timestamp REAL
                )
            """)
            conn.commit()

    def _persist_task(self, task: TaskNode) -> None:
        """Persist or update single task in SQLite."""
        if not self.db_path:
            return
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO tasks (
                    task_id, ledger_id, assigned_agent_id, dependencies,
                    status, envelope_json, result_artifacts_json, error_message,
                    attempts, max_retries, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task.task_id,
                    self.ledger_id,
                    task.assigned_agent_id,
                    json.dumps(task.dependencies),
                    task.status.value,
                    task.envelope.model_dump_json(),
                    json.dumps([a.model_dump() for a in task.result_artifacts]),
                    task.error_message,
                    task.attempts,
                    task.max_retries,
                    time.time(),
                ),
            )
            conn.commit()

    def _persist_fact(self, fact: FactRecord) -> None:
        """Persist fact record into SQLite."""
        if not self.db_path:
            return
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO facts (
                    fact_id, ledger_id, content, source_agent, timestamp
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    fact.fact_id,
                    self.ledger_id,
                    fact.content,
                    fact.source_agent,
                    fact.timestamp,
                ),
            )
            conn.commit()

    @classmethod
    def load_from_db(
        cls,
        db_path: str,
        ledger_id: str,
        recover_interrupted: bool = True,
    ) -> TaskLedger:
        """Reconstruct a task ledger from SQLite database for crash resumption.

        When ``recover_interrupted`` is True, any tasks left in ``RUNNING`` state from an
        unexpected crash are automatically requeued to ``PENDING`` so the orchestrator
        can resume cleanly instead of hanging.
        """
        ledger = cls(ledger_id=ledger_id, db_path=db_path)
        interrupted_tasks: list[TaskNode] = []
        with sqlite3.connect(db_path) as conn:
            # Load tasks
            cursor = conn.execute(
                """
                SELECT task_id, assigned_agent_id, dependencies, status, envelope_json,
                       result_artifacts_json, error_message,
                       COALESCE(attempts, 0), COALESCE(max_retries, 0)
                FROM tasks WHERE ledger_id = ?
                """,
                (ledger_id,),
            )
            for row in cursor.fetchall():
                (
                    t_id,
                    agent_id,
                    deps_json,
                    status_str,
                    env_json,
                    arts_json,
                    err,
                    attempts,
                    max_retries,
                ) = row
                envelope = TaskEnvelope.model_validate_json(env_json)
                artifacts = [Artifact(**a) for a in json.loads(arts_json)] if arts_json else []
                status = TaskStatus(status_str)
                recovered = False
                if recover_interrupted and status == TaskStatus.RUNNING:
                    status = TaskStatus.PENDING
                    recovered = True
                node = TaskNode(
                    task_id=t_id,
                    assigned_agent_id=agent_id,
                    envelope=envelope,
                    dependencies=json.loads(deps_json),
                    status=status,
                    result_artifacts=artifacts,
                    error_message=err,
                    attempts=int(attempts or 0),
                    max_retries=int(max_retries or 0),
                )
                ledger.tasks[t_id] = node
                if recovered:
                    interrupted_tasks.append(node)

            # Load facts
            fact_cursor = conn.execute(
                "SELECT fact_id, content, source_agent, timestamp FROM facts WHERE ledger_id = ?",
                (ledger_id,),
            )
            for f_row in fact_cursor.fetchall():
                f_id, content, src, ts = f_row
                ledger.facts.append(
                    FactRecord(
                        fact_id=f_id,
                        content=content,
                        source_agent=src,
                        timestamp=ts,
                    )
                )

        for node in interrupted_tasks:
            ledger._persist_task(node)

        return ledger

    def add_task(self, task: TaskNode) -> None:
        """Register a task node into the ledger and persist."""
        self.tasks[task.task_id] = task
        self._persist_task(task)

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
        """Record an established fact discovered during execution and persist."""
        fact = FactRecord(content=content, source_agent=source_agent)
        self.facts.append(fact)
        self._persist_fact(fact)
        return fact

    def update_task_status(
        self,
        task_id: str,
        status: TaskStatus,
        artifacts: list[Artifact] | None = None,
        error: str | None = None,
    ) -> None:
        """Update a task's status, artifacts, error, and persist to SQLite."""
        if task_id in self.tasks:
            task = self.tasks[task_id]
            task.status = status
            if artifacts:
                task.result_artifacts.extend(artifacts)
            if error:
                task.error_message = error
            elif status == TaskStatus.COMPLETED:
                task.error_message = None
            self._persist_task(task)

    def is_finished(self) -> bool:
        """Check if all tasks are in terminal states (COMPLETED, FAILED, or CANCELLED)."""
        if not self.tasks:
            return True
        terminal = {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
        return all(t.status in terminal for t in self.tasks.values())
