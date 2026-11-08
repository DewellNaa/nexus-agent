"""Unit tests for CLI driver."""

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
    # Use python executable to run cross-platform echo
    py_exec = sys.executable
    cmd_template = f'"{py_exec}" -c "print(\'Step 1: start\'); print(\'Step 2: done\')"'

    driver = CLIDriver(manifest=manifest, command_template=cmd_template)
    task = TaskEnvelope(task_id="t_cli_1", goal="Test python command")

    events = []
    async for evt in driver.dispatch(task):
        events.append(evt)

    event_types = [e.event_type for e in events]
    assert EventType.PROGRESS in event_types
    assert EventType.COMPLETED in event_types

    payloads = [e.raw_payload for e in events]
    assert any("Step 1: start" in p for p in payloads)
    assert any("Step 2: done" in p for p in payloads)


@pytest.mark.asyncio
async def test_cli_driver_error_handling():
    manifest = AgentManifest(
        agent_id="test_cli_err",
        name="Test CLI Error",
        driver_type="cli",
    )
    py_exec = sys.executable
    cmd_template = f'"{py_exec}" -c "import sys; print(\'fatal failure\', file=sys.stderr); sys.exit(2)"'

    driver = CLIDriver(manifest=manifest, command_template=cmd_template)
    task = TaskEnvelope(task_id="t_cli_err", goal="Trigger error")

    events = []
    async for evt in driver.dispatch(task):
        events.append(evt)

    event_types = [e.event_type for e in events]
    assert EventType.ERROR in event_types
    assert any("fatal failure" in e.raw_payload for e in events if e.event_type == EventType.ERROR)
