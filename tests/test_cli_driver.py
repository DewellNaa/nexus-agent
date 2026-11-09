"""Unit tests for CLI driver with task cards, failover recovery, and safety guardrails."""

import os
import sys

import pytest

from nexus_agent.drivers.cli_driver import CLIDriver
from nexus_agent.models.envelope import AgentManifest, EventType, TaskEnvelope


@pytest.mark.asyncio
async def test_cli_driver_execution_success():
    manifest = AgentManifest(
        agent_id="test_cli",
        name="Test CLI",
        driver_type="cli",
    )
    py_exec = sys.executable
    cmd_template = f'"{py_exec}" -c "print(\'Step 1: start\'); print(\'Step 2: done\')"'

    driver = CLIDriver(manifest=manifest, command_template=cmd_template)
    task = TaskEnvelope(task_id="t_cli_1", goal="Test python command")

    events = [e async for e in driver.dispatch(task)]
    event_types = [e.event_type for e in events]
    assert EventType.PROGRESS in event_types
    assert EventType.COMPLETED in event_types


@pytest.mark.asyncio
async def test_cli_driver_task_card_mode(tmp_path):
    target_dir = str(tmp_path / "workspace")
    os.makedirs(target_dir, exist_ok=True)

    manifest = AgentManifest(agent_id="task_card_cli", name="Card CLI", driver_type="cli")
    py_exec = sys.executable
    cmd_template = f'"{py_exec}" -c "print(\'Reading task card\')"'

    driver = CLIDriver(
        manifest=manifest,
        command_template=cmd_template,
        working_dir=target_dir,
        task_card_mode=True,
        task_card_filename="CUSTOM_TASK.md",
    )

    task = TaskEnvelope(
        task_id="t_card_1",
        goal="Verify task card generation",
        parameters={"skills_context": "Use AST skeletonization"},
    )
    events = [e async for e in driver.dispatch(task)]

    card_path = os.path.join(target_dir, "CUSTOM_TASK.md")
    assert os.path.exists(card_path)
    with open(card_path, "r", encoding="utf-8") as f:
        content = f.read()
    assert "Verify task card generation" in content
    assert "Mounted Skill Packs" in content
    assert "Use AST skeletonization" in content
    assert EventType.COMPLETED in [e.event_type for e in events]


@pytest.mark.asyncio
async def test_cli_driver_failover_recovery():
    primary_manifest = AgentManifest(agent_id="faulty_cli", name="Faulty CLI", driver_type="cli")
    fallback_manifest = AgentManifest(agent_id="backup_cli", name="Backup CLI", driver_type="cli")

    py_exec = sys.executable
    faulty_cmd = f'"{py_exec}" -c "print(\'[1113] 余额不足或无可用资源包\'); sys.exit(1)"'
    backup_cmd = f'"{py_exec}" -c "print(\'Backup successfully took over\')"'

    backup_driver = CLIDriver(manifest=fallback_manifest, command_template=backup_cmd)
    primary_driver = CLIDriver(
        manifest=primary_manifest,
        command_template=faulty_cmd,
        fallback_driver=backup_driver,
    )

    task = TaskEnvelope(task_id="t_failover_1", goal="Run with failover protection")
    events = [e async for e in primary_driver.dispatch(task)]

    event_payloads = [e.raw_payload for e in events]
    assert any("Activating Failover Driver" in p for p in event_payloads)
    assert any("Backup successfully took over" in p for p in event_payloads)
    assert events[-1].event_type == EventType.COMPLETED


@pytest.mark.asyncio
async def test_cli_driver_guardrail_interception():
    manifest = AgentManifest(agent_id="rogue_cli", name="Rogue CLI", driver_type="cli")
    # Dangerous command attempting to delete root
    cmd_template = "rm -rf / {goal}"

    driver = CLIDriver(manifest=manifest, command_template=cmd_template)
    task = TaskEnvelope(task_id="t_danger", goal="do harm")

    events = [e async for e in driver.dispatch(task)]
    assert len(events) == 1
    assert events[0].event_type == EventType.ERROR
    assert "PreFlightGuardrail" in events[0].raw_payload
