"""Unit tests for workspace file driver."""

import asyncio
import json
import os

import pytest

from nexus_agent.drivers.workspace_driver import WorkspaceDriver
from nexus_agent.models.envelope import AgentManifest, EventType, TaskEnvelope


@pytest.mark.asyncio
async def test_workspace_driver_spec_injection_and_detection(tmp_path):
    ws_dir = str(tmp_path / "qoder_project")
    manifest = AgentManifest(
        agent_id="qoder_ide",
        name="Qoder IDE Agent",
        driver_type="workspace",
    )

    driver = WorkspaceDriver(
        manifest=manifest,
        workspace_dir=ws_dir,
        poll_interval=0.1,
    )

    task = TaskEnvelope(
        task_id="t_ws_1",
        goal="Generate module",
        output_contract={"expected_file": "generated.py"},
        timeout_seconds=5,
    )

    async def simulate_ide_agent():
        # Wait for task_spec.json to be written, then write generated.py
        await asyncio.sleep(0.3)
        gen_path = os.path.join(ws_dir, "generated.py")
        with open(gen_path, "w", encoding="utf-8") as f:
            f.write("# Generated code by Qoder")

    events = []

    async def consume_driver():
        async for evt in driver.dispatch(task):
            events.append(evt)

    await asyncio.gather(simulate_ide_agent(), consume_driver())

    # Verify task_spec.json was written
    spec_path = os.path.join(ws_dir, "task_spec.json")
    assert os.path.exists(spec_path)
    with open(spec_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    assert data["task_id"] == "t_ws_1"

    # Verify event flow
    event_types = [e.event_type for e in events]
    assert EventType.PROGRESS in event_types
    assert EventType.ARTIFACT_PRODUCED in event_types
    assert EventType.COMPLETED in event_types
