"""Win32 silent message injection driver for Windows desktop GUI clients (e.g. Workbuddy).

Enhanced with Non-Invasive Window Traversal and Unicode PostMessage from windows-os-agent-craft.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from typing import Literal

from nexus_agent.drivers.base import BaseAgentDriver
from nexus_agent.models.envelope import (
    AgentEvent,
    AgentManifest,
    EventType,
    TaskEnvelope,
)


class Win32SilentDriver(BaseAgentDriver):
    """Driver for non-invasive background control of Windows desktop agents via Win32 messages.

    Implements true zero-hijack input: does not move physical mouse or steal window focus.
    """

    def __init__(
        self,
        manifest: AgentManifest,
        window_title: str,
        input_mode: Literal["post_message", "set_text"] = "post_message",
        mock_mode: bool = False,
    ) -> None:
        super().__init__(manifest)
        self.window_title = window_title
        self.input_mode = input_mode
        self.mock_mode = mock_mode or sys.platform != "win32"

    def _find_window_handle(self) -> int | None:
        """Find main window handle by title."""
        if self.mock_mode:
            return 12345
        try:
            import ctypes

            hwnd = ctypes.windll.user32.FindWindowW(None, self.window_title)
            return hwnd if hwnd != 0 else None
        except Exception:
            return None

    def _find_target_input_handle(self, main_hwnd: int) -> int:
        """Search child controls for a dedicated input/edit control, or fallback to main window."""
        if self.mock_mode or sys.platform != "win32":
            return main_hwnd

        try:
            import ctypes
            from ctypes import wintypes

            child_candidates: list[int] = []

            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            def enum_proc(hwnd, lparam):
                length = ctypes.windll.user32.GetClassNameW(hwnd, None, 0)
                if length > 0:
                    buff = ctypes.create_unicode_buffer(length + 1)
                    ctypes.windll.user32.GetClassNameW(hwnd, buff, length + 1)
                    class_name = buff.value.lower()
                    if any(key in class_name for key in ["edit", "rich", "input", "chrome_renderwidget"]):
                        child_candidates.append(hwnd)
                return True

            ctypes.windll.user32.EnumChildWindows(main_hwnd, enum_proc, 0)
            if child_candidates:
                return child_candidates[0]
        except Exception:
            return main_hwnd

        return main_hwnd

    def _post_silent_text(self, hwnd: int, text: str) -> bool:
        """Inject text silently via PostMessage/SetText without moving physical mouse."""
        if self.mock_mode:
            return True

        try:
            import ctypes

            WM_SETTEXT = 0x000C
            WM_CHAR = 0x0102
            WM_KEYDOWN = 0x0100
            WM_KEYUP = 0x0101
            VK_RETURN = 0x0D

            target_hwnd = self._find_target_input_handle(hwnd)

            if self.input_mode == "set_text":
                # Instant text injection via WM_SETTEXT
                ctypes.windll.user32.SendMessageW(target_hwnd, WM_SETTEXT, 0, text)
            else:
                # Keystroke-level injection with Unicode protection
                for ch in text:
                    ctypes.windll.user32.PostMessageW(target_hwnd, WM_CHAR, ord(ch), 0)

            # Post Enter to trigger execution/submission
            ctypes.windll.user32.PostMessageW(target_hwnd, WM_KEYDOWN, VK_RETURN, 0)
            ctypes.windll.user32.PostMessageW(target_hwnd, WM_KEYUP, VK_RETURN, 0)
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
            raw_payload=f"Window located (hwnd={hwnd}, mode={self.input_mode}). Posting task silently...",
        )

        success = self._post_silent_text(hwnd or 12345, task.goal)
        if success:
            await asyncio.sleep(0.1)
            yield AgentEvent(
                task_id=task.task_id,
                event_type=EventType.COMPLETED,
                raw_payload=f"Silent keystroke injection succeeded for task '{task.task_id}'",
                metadata={"hwnd": hwnd, "mock": self.mock_mode, "mode": self.input_mode},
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
