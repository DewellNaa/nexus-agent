"""Win32 silent message injection driver for Windows desktop GUI clients (e.g. Workbuddy)."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator

from nexus_agent.drivers.base import BaseAgentDriver
from nexus_agent.models.envelope import (
    AgentEvent,
    AgentManifest,
    EventType,
    TaskEnvelope,
)


class Win32SilentDriver(BaseAgentDriver):
    """Driver for non-invasive background control of Windows desktop agents via Win32 messages."""

    def __init__(
        self,
        manifest: AgentManifest,
        window_title: str,
        mock_mode: bool = False,
    ) -> None:
        super().__init__(manifest)
        self.window_title = window_title
        self.mock_mode = mock_mode or sys.platform != "win32"

    def _find_window_handle(self) -> int | None:
        """Find window handle without stealing focus or moving cursor."""
        if self.mock_mode:
            return 12345
        try:
            import ctypes

            hwnd = ctypes.windll.user32.FindWindowW(None, self.window_title)
            return hwnd if hwnd != 0 else None
        except Exception:
            return None

    def _post_silent_text(self, hwnd: int, text: str) -> bool:
        """Inject keystrokes silently via PostMessage without moving the physical mouse."""
        if self.mock_mode:
            return True
        try:
            import ctypes

            WM_CHAR = 0x0102
            WM_KEYDOWN = 0x0100
            WM_KEYUP = 0x0101
            VK_RETURN = 0x0D

            for ch in text:
                ctypes.windll.user32.PostMessageW(hwnd, WM_CHAR, ord(ch), 0)

            # Post Enter
            ctypes.windll.user32.PostMessageW(hwnd, WM_KEYDOWN, VK_RETURN, 0)
            ctypes.windll.user32.PostMessageW(hwnd, WM_KEYUP, VK_RETURN, 0)
            return True
        except Exception:
            return False

    async def dispatch(self, task: TaskEnvelope) -> AsyncIterator[AgentEvent]:
        """Send message silently to target desktop window."""
        yield AgentEvent(
            task_id=task.task_id,
            event_type=EventType.PROGRESS,
            raw_payload=f"Searching for desktop window: '{self.window_title}'",
        )

        hwnd = self._find_window_handle()
        if not hwnd and not self.mock_mode:
            yield AgentEvent(
                task_id=task.task_id,
                event_type=EventType.ERROR,
                raw_payload=f"Target window '{self.window_title}' not found on desktop",
            )
            return

        yield AgentEvent(
            task_id=task.task_id,
            event_type=EventType.PROGRESS,
            raw_payload=f"Window located (hwnd={hwnd}). Posting task silently...",
        )

        success = self._post_silent_text(hwnd or 12345, task.goal)
        if success:
            # Simulate processing time
            await asyncio.sleep(0.1)
            yield AgentEvent(
                task_id=task.task_id,
                event_type=EventType.COMPLETED,
                raw_payload=f"Silent keystroke injection succeeded for task '{task.task_id}'",
                metadata={"hwnd": hwnd, "mock": self.mock_mode},
            )
        else:
            yield AgentEvent(
                task_id=task.task_id,
                event_type=EventType.ERROR,
                raw_payload=f"Failed to post Win32 message to window hwnd={hwnd}",
            )

    async def interrupt(self, task_id: str) -> bool:
        """Interrupt desktop execution."""
        return True
