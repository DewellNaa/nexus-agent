"""Dual-loop Task Ledger models for managing state, facts, and task topology.

Enhanced with SQLite persistent durability & checkpoint resumption.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from nexus_agent.models.envelope import Artifact, TaskEnvelope


class TaskStatus(str, Enum):
    """Execution status of a task node."""

    PENDING = "pending"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class FactRecord(BaseModel):
    """An established, confirmed fact discovered by any agent in the ledger."""

    fact_id: str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    content: str
    source_agent: str
    timestamp: float = Field(default_factory=time.time)


class CheckpointEntry(BaseModel):
    """Immutable hash-chained ledger checkpoint (LangGraph history + Bernstein audit trail)."""

    checkpoint_id: str = Field(default_factory=lambda: f"ckpt_{str(uuid.uuid4())[:8]}")
    seq: int
    ledger_id: str
    task_id: str
    status: str
    error_message: str | None = None
    snapshot_json: str = "{}"
    prev_hash: str
    entry_hash: str
    timestamp: float = Field(default_factory=time.time)

    @staticmethod
    def compute_hash(
        seq: int,
        ledger_id: str,
        task_id: str,
        status: str,
        error_message: str | None,
        snapshot_json: str,
        prev_hash: str,
    ) -> str:
        """Compute canonical SHA-256 hash linking this checkpoint to its predecessor."""
        payload = f"{seq}|{ledger_id}|{task_id}|{status}|{error_message or ''}|{snapshot_json}|{prev_hash}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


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
    requires_approval: bool = False
    approval_prompt: str | None = None
    approval_decision: dict[str, Any] | None = None
    use_worktree: bool = False
    gate_commands: list[str] = Field(default_factory=list)


class TaskLedger(BaseModel):
    """Dynamic task ledger maintaining global state, facts, checkpoints, and dependency progression.

    Optionally backed by SQLite for zero-loss checkpointing, hash-chained audit logs, & crash resumption.
    """

    ledger_id: str = Field(default_factory=lambda: f"ledger_{str(uuid.uuid4())[:8]}")
    tasks: dict[str, TaskNode] = Field(default_factory=dict)
    facts: list[FactRecord] = Field(default_factory=list)
    checkpoints: list[CheckpointEntry] = Field(default_factory=list)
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
                    node_meta_json TEXT DEFAULT '{}',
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
            if "node_meta_json" not in existing_cols:
                conn.execute("ALTER TABLE tasks ADD COLUMN node_meta_json TEXT DEFAULT '{}'")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS facts (
                    fact_id TEXT PRIMARY KEY,
                    ledger_id TEXT,
                    content TEXT,
                    source_agent TEXT,
                    timestamp REAL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS task_checkpoints (
                    checkpoint_id TEXT PRIMARY KEY,
                    seq INTEGER,
                    ledger_id TEXT,
                    task_id TEXT,
                    status TEXT,
                    error_message TEXT,
                    snapshot_json TEXT,
                    prev_hash TEXT,
                    entry_hash TEXT,
                    timestamp REAL
                )
            """)
            conn.commit()

    @staticmethod
    def _serialize_node_meta(task: TaskNode) -> str:
        return json.dumps(
            {
                "requires_approval": task.requires_approval,
                "approval_prompt": task.approval_prompt,
                "approval_decision": task.approval_decision,
                "use_worktree": task.use_worktree,
                "gate_commands": task.gate_commands,
            },
            sort_keys=True,
        )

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
                    attempts, max_retries, node_meta_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    self._serialize_node_meta(task),
                    time.time(),
                ),
            )
            conn.commit()

    def _record_checkpoint(self, task: TaskNode) -> CheckpointEntry:
        """Append an immutable SHA-256 hash-chained checkpoint snapshot for audit & replay."""
        seq = len(self.checkpoints) + 1
        prev_hash = self.checkpoints[-1].entry_hash if self.checkpoints else "GENESIS"
        snapshot_json = json.dumps(
            {
                "assigned_agent_id": task.assigned_agent_id,
                "attempts": task.attempts,
                "goal": task.envelope.goal,
                "parameters": task.envelope.parameters,
                "artifact_ids": [a.artifact_id for a in task.result_artifacts],
                "approval_decision": task.approval_decision,
            },
            sort_keys=True,
        )
        entry_hash = CheckpointEntry.compute_hash(
            seq=seq,
            ledger_id=self.ledger_id,
            task_id=task.task_id,
            status=task.status.value,
            error_message=task.error_message,
            snapshot_json=snapshot_json,
            prev_hash=prev_hash,
        )
        entry = CheckpointEntry(
            seq=seq,
            ledger_id=self.ledger_id,
            task_id=task.task_id,
            status=task.status.value,
            error_message=task.error_message,
            snapshot_json=snapshot_json,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
        )
        self.checkpoints.append(entry)
        if self.db_path:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO task_checkpoints (
                        checkpoint_id, seq, ledger_id, task_id, status,
                        error_message, snapshot_json, prev_hash, entry_hash, timestamp
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        entry.checkpoint_id,
                        entry.seq,
                        entry.ledger_id,
                        entry.task_id,
                        entry.status,
                        entry.error_message,
                        entry.snapshot_json,
                        entry.prev_hash,
                        entry.entry_hash,
                        entry.timestamp,
                    ),
                )
                conn.commit()
        return entry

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
                       COALESCE(attempts, 0), COALESCE(max_retries, 0),
                       COALESCE(node_meta_json, '{}')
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
                    meta_json,
                ) = row
                envelope = TaskEnvelope.model_validate_json(env_json)
                artifacts = [Artifact(**a) for a in json.loads(arts_json)] if arts_json else []
                meta = json.loads(meta_json) if meta_json else {}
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
                    requires_approval=bool(meta.get("requires_approval", False)),
                    approval_prompt=meta.get("approval_prompt"),
                    approval_decision=meta.get("approval_decision"),
                    use_worktree=bool(meta.get("use_worktree", False)),
                    gate_commands=list(meta.get("gate_commands", [])),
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

            # Load immutable checkpoints if table exists
            has_ckpt = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='task_checkpoints'"
            ).fetchone()
            if has_ckpt:
                ckpt_cursor = conn.execute(
                    """
                    SELECT checkpoint_id, seq, ledger_id, task_id, status, error_message,
                           snapshot_json, prev_hash, entry_hash, timestamp
                    FROM task_checkpoints WHERE ledger_id = ? ORDER BY seq ASC
                    """,
                    (ledger_id,),
                )
                for c_row in ckpt_cursor.fetchall():
                    c_id, seq, l_id, t_id, st, err_m, snap, p_hash, e_hash, ts = c_row
                    ledger.checkpoints.append(
                        CheckpointEntry(
                            checkpoint_id=c_id,
                            seq=seq,
                            ledger_id=l_id,
                            task_id=t_id,
                            status=st,
                            error_message=err_m,
                            snapshot_json=snap,
                            prev_hash=p_hash,
                            entry_hash=e_hash,
                            timestamp=ts,
                        )
                    )

        for node in interrupted_tasks:
            ledger._persist_task(node)
            ledger._record_checkpoint(node)

        return ledger

    def add_task(self, task: TaskNode) -> None:
        """Register a task node into the ledger, persist, and append checkpoint."""
        self.tasks[task.task_id] = task
        self._persist_task(task)
        self._record_checkpoint(task)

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

    def update_fact(self, fact_id: str, content: str) -> FactRecord:
        """Update an existing shared fact in memory and SQLite."""
        for fact in self.facts:
            if fact.fact_id == fact_id:
                fact.content = content
                fact.timestamp = time.time()
                self._persist_fact(fact)
                return fact
        raise KeyError(f"Fact '{fact_id}' not found")

    def delete_fact(self, fact_id: str) -> bool:
        """Remove a fact record from memory and SQLite."""
        before = len(self.facts)
        self.facts = [f for f in self.facts if f.fact_id != fact_id]
        if len(self.facts) == before:
            return False
        if self.db_path:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "DELETE FROM facts WHERE fact_id = ? AND ledger_id = ?",
                    (fact_id, self.ledger_id),
                )
                conn.commit()
        return True

    def update_task_status(
        self,
        task_id: str,
        status: TaskStatus,
        artifacts: list[Artifact] | None = None,
        error: str | None = None,
    ) -> None:
        """Update a task's status, artifacts, error, persist to SQLite, and append hash-chained checkpoint."""
        if task_id in self.tasks:
            task = self.tasks[task_id]
            task.status = status
            if artifacts:
                task.result_artifacts.extend(artifacts)
            if error:
                task.error_message = error
            elif status in (TaskStatus.COMPLETED, TaskStatus.PENDING):
                task.error_message = None
            self._persist_task(task)
            self._record_checkpoint(task)

    def resume_task(
        self,
        task_id: str,
        approved: bool = True,
        comment: str | None = None,
    ) -> TaskNode:
        """Resolve a task suspended at WAITING_APPROVAL and mark ready or cancelled."""
        task = self.tasks.get(task_id)
        if not task:
            raise KeyError(f"Task '{task_id}' not found in ledger '{self.ledger_id}'")
        if task.status != TaskStatus.WAITING_APPROVAL:
            raise ValueError(
                f"Task '{task_id}' is in status '{task.status.value}', expected 'waiting_approval'"
            )

        task.approval_decision = {
            "approved": approved,
            "comment": comment or "",
            "timestamp": time.time(),
        }
        if comment:
            task.envelope.parameters["approval_comment"] = comment

        if approved:
            task.envelope.parameters["approval_granted"] = True
            self.update_task_status(task_id, TaskStatus.PENDING)
        else:
            reason = f"Approval rejected: {comment}" if comment else "Approval rejected by human operator"
            self.update_task_status(task_id, TaskStatus.CANCELLED, error=reason)
        return task

    def has_waiting_approvals(self) -> bool:
        """Return True if any task is paused waiting for human approval."""
        return any(t.status == TaskStatus.WAITING_APPROVAL for t in self.tasks.values())

    def verify_audit_chain(self) -> tuple[bool, str]:
        """Verify cryptographic continuity across all recorded immutable checkpoints."""
        expected_prev = "GENESIS"
        for idx, ckpt in enumerate(self.checkpoints, start=1):
            if ckpt.seq != idx or ckpt.prev_hash != expected_prev:
                return False, f"Audit chain broken at seq {ckpt.seq} (expected seq {idx})"
            recomputed = CheckpointEntry.compute_hash(
                seq=ckpt.seq,
                ledger_id=ckpt.ledger_id,
                task_id=ckpt.task_id,
                status=ckpt.status,
                error_message=ckpt.error_message,
                snapshot_json=ckpt.snapshot_json,
                prev_hash=ckpt.prev_hash,
            )
            if recomputed != ckpt.entry_hash:
                return False, f"Hash mismatch / tampering detected at seq {ckpt.seq}"
            expected_prev = ckpt.entry_hash
        return True, f"Verified {len(self.checkpoints)} tamper-evident checkpoints"

    def is_finished(self) -> bool:
        """Check if all tasks are in terminal states (COMPLETED, FAILED, or CANCELLED)."""
        if not self.tasks:
            return True
        terminal = {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
        return all(t.status in terminal for t in self.tasks.values())
