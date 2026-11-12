"""Tests for HITL pause/resume, SHA-256 tamper-evident audit chain, and runtime DAG expansion."""

from __future__ import annotations

import sqlite3
import sys

import pytest

from nexus_agent.core.blackboard import ArtifactBlackboard
from nexus_agent.core.orchestrator import NexusOrchestrator
from nexus_agent.drivers.cli_driver import CLIDriver
from nexus_agent.models.envelope import AgentManifest, TaskEnvelope
from nexus_agent.models.ledger import TaskLedger, TaskNode, TaskStatus


@pytest.mark.asyncio
async def test_hitl_approval_pause_resume_and_audit_chain(tmp_path):
    db_path = str(tmp_path / "hitl.db")
    py_exec = sys.executable

    orch = NexusOrchestrator(
        blackboard=ArtifactBlackboard(storage_dir=str(tmp_path / "arts")),
        ledger=TaskLedger(ledger_id="hitl_session", db_path=db_path),
    )
    orch.register_driver(
        CLIDriver(
            manifest=AgentManifest(agent_id="worker", name="Worker", driver_type="cli"),
            command_template=f'"{py_exec}" -c "print(\'EXECUTED:{{task_id}}\')"',
            artifact_dir=str(tmp_path / "arts"),
        )
    )

    orch.submit_task(
        TaskNode(
            task_id="t_prepare",
            assigned_agent_id="worker",
            envelope=TaskEnvelope(task_id="t_prepare", goal="Prepare release notes"),
        )
    )
    orch.submit_task(
        TaskNode(
            task_id="t_publish",
            assigned_agent_id="worker",
            envelope=TaskEnvelope(task_id="t_publish", goal="Publish release"),
            dependencies=["t_prepare"],
            requires_approval=True,
            approval_prompt="Confirm production publish?",
        )
    )
    orch.submit_task(
        TaskNode(
            task_id="t_announce",
            assigned_agent_id="worker",
            envelope=TaskEnvelope(task_id="t_announce", goal="Send announcement"),
            dependencies=["t_publish"],
        )
    )

    # Phase 1: executes t_prepare, pauses at t_publish, leaves t_announce PENDING (NOT deadlocked!)
    mid = await orch.run_until_complete()
    assert mid.tasks["t_prepare"].status == TaskStatus.COMPLETED
    assert mid.tasks["t_publish"].status == TaskStatus.WAITING_APPROVAL
    assert mid.tasks["t_announce"].status == TaskStatus.PENDING
    assert mid.has_waiting_approvals() is True
    assert mid.verify_audit_chain()[0] is True

    # Reload from SQLite and verify state & audit chain survived reload
    reloaded = TaskLedger.load_from_db(db_path, "hitl_session")
    assert reloaded.tasks["t_publish"].status == TaskStatus.WAITING_APPROVAL
    assert reloaded.verify_audit_chain()[0] is True

    orch2 = NexusOrchestrator(
        blackboard=ArtifactBlackboard(storage_dir=str(tmp_path / "arts")),
        ledger=reloaded,
    )
    orch2.register_driver(
        CLIDriver(
            manifest=AgentManifest(agent_id="worker", name="Worker", driver_type="cli"),
            command_template=f'"{py_exec}" -c "print(\'RESUMED:{{task_id}}\')"',
            artifact_dir=str(tmp_path / "arts"),
        )
    )
    orch2.approve_and_resume("t_publish", approved=True, comment="Ship it!")
    final = await orch2.run_until_complete()

    assert final.is_finished() is True
    assert final.tasks["t_publish"].status == TaskStatus.COMPLETED
    assert final.tasks["t_announce"].status == TaskStatus.COMPLETED
    assert final.tasks["t_publish"].envelope.parameters.get("approval_comment") == "Ship it!"
    assert final.verify_audit_chain()[0] is True

    # Tamper with persisted checkpoint status in SQLite -> audit verification MUST detect it!
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE task_checkpoints SET status = 'fake_tampered' WHERE seq = 1")
        conn.commit()
    tampered = TaskLedger.load_from_db(db_path, "hitl_session", recover_interrupted=False)
    ok, msg = tampered.verify_audit_chain()
    assert ok is False
    assert "tampering detected" in msg.lower()


@pytest.mark.asyncio
async def test_hitl_rejection_cascades_cleanly(tmp_path):
    py_exec = sys.executable
    orch = NexusOrchestrator(ledger=TaskLedger(ledger_id="hitl_reject"))
    orch.register_driver(
        CLIDriver(
            manifest=AgentManifest(agent_id="worker", name="Worker", driver_type="cli"),
            command_template=f'"{py_exec}" -c "print(\'run\')"',
        )
    )
    orch.submit_task(
        TaskNode(
            task_id="t_risky",
            assigned_agent_id="worker",
            envelope=TaskEnvelope(task_id="t_risky", goal="Drop table"),
            requires_approval=True,
        )
    )
    orch.submit_task(
        TaskNode(
            task_id="t_after",
            assigned_agent_id="worker",
            envelope=TaskEnvelope(task_id="t_after", goal="Followup"),
            dependencies=["t_risky"],
        )
    )

    await orch.run_until_complete()
    orch.approve_and_resume("t_risky", approved=False, comment="Too dangerous")
    final = await orch.run_until_complete()

    assert final.tasks["t_risky"].status == TaskStatus.CANCELLED
    assert final.tasks["t_after"].status == TaskStatus.FAILED
    assert "Blocked by failed or missing upstream dependencies" in (final.tasks["t_after"].error_message or "")


@pytest.mark.asyncio
async def test_runtime_dynamic_dag_expansion_hook(tmp_path):
    """Tasks can dynamically spawn new parallel child tasks upon completion (UFO3 pattern)."""
    py_exec = sys.executable

    def expand_after_probe(node: TaskNode, _ledger: TaskLedger) -> list[TaskNode]:
        if node.task_id != "t_probe":
            return []
        return [
            TaskNode(
                task_id=f"dyn_{shard}",
                assigned_agent_id="worker",
                envelope=TaskEnvelope(task_id=f"dyn_{shard}", goal=f"Process {shard}"),
                dependencies=["t_probe"],
            )
            for shard in ("shard_1", "shard_2")
        ]

    orch = NexusOrchestrator(
        blackboard=ArtifactBlackboard(storage_dir=str(tmp_path / "arts")),
        ledger=TaskLedger(ledger_id="dyn_dag"),
        on_task_completed=expand_after_probe,
    )
    orch.register_driver(
        CLIDriver(
            manifest=AgentManifest(agent_id="worker", name="Worker", driver_type="cli"),
            command_template=f'"{py_exec}" -c "print(\'OK:{{task_id}}\')"',
            artifact_dir=str(tmp_path / "arts"),
        )
    )
    orch.submit_task(
        TaskNode(
            task_id="t_probe",
            assigned_agent_id="worker",
            envelope=TaskEnvelope(task_id="t_probe", goal="Discover shards"),
        )
    )

    final = await orch.run_until_complete()
    assert len(final.tasks) == 3
    assert final.tasks["t_probe"].status == TaskStatus.COMPLETED
    assert final.tasks["dyn_shard_1"].status == TaskStatus.COMPLETED
    assert final.tasks["dyn_shard_2"].status == TaskStatus.COMPLETED
