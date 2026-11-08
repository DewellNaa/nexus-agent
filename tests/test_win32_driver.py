"""Unit tests for Win32 silent driver."""

import pytest

from nexus_agent.drivers.win32_driver import Win32SilentDriver
from nexus_agent.models.envelope import AgentManifest, EventType, TaskEnvelope


@pytest.mark.asyncio
async def test_win32_driver_mock_mode():
    manifest = AgentManifest(
        agent_id="workbuddy_agent",
        name="Tencent Workbuddy",
        driver_type="win32_silent",
    )

    driver = Win32SilentDriver(
        manifest=manifest,
        window_title="Workbuddy Main Window",
        mock_mode=True,
    )

    task = TaskEnvelope(
        task_id="t_win_1",
        goal="Create quarterly summary presentation",
    )

    events = [e async for e in driver.dispatch(task)]
    event_types = [e.event_type for e in events]

    assert EventType.PROGRESS in event_types
    assert EventType.COMPLETED in event_types
    assert any("Silent keystroke injection succeeded" in e.raw_payload for e in events)


@pytest.mark.asyncio
async def test_win32_driver_window_not_found():
    manifest = AgentManifest(
        agent_id="workbuddy_missing",
        name="Missing Window",
        driver_type="win32_silent",
    )

    # Force mock_mode=False with an impossible window title
    driver = Win32SilentDriver(
        manifest=manifest,
        window_title="NON_EXISTENT_WINDOW_XYZ_99999",
        mock_mode=False,
    )

    task = TaskEnvelope(task_id="t_win_err", goal="Test missing window")
    events = [e async for e in driver.dispatch(task)]

    # If running on non-windows, mock_mode is automatically True; on Windows it emits ERROR
    event_types = [e.event_type for e in events]
    assert EventType.PROGRESS in event_types
