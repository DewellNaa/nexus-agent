"""Antigravity Desktop Brain Bridge & Dual-Mode Driver (`agy` CLI + `~/.gemini/antigravity/brain` telemetry)."""

from __future__ import annotations

import glob
import json
import os
import re
from collections.abc import AsyncIterator
from typing import Any

from nexus_agent.drivers.base import BaseAgentDriver
from nexus_agent.drivers.cli_driver import CLIDriver
from nexus_agent.drivers.presets import create_agy_driver
from nexus_agent.drivers.win32_driver import Win32SilentDriver
from nexus_agent.models.envelope import AgentEvent, EventType, TaskEnvelope

_SAFE_CONV_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_META_TAG_RE = re.compile(
    r"<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>.*?</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>",
    re.DOTALL,
)


def _clean_user_content(raw: str) -> str:
    """Strip Antigravity envelope XML tags to reveal readable user prompt text."""
    if not raw:
        return ""
    match = _USER_REQ_RE.search(raw)
    if match:
        return match.group(1).strip()
    cleaned = _META_TAG_RE.sub("", raw)
    return cleaned.strip()


class AgyBrainBridge:
    """Reads and tails Antigravity desktop session logs from `~/.gemini/antigravity/brain/`."""

    def __init__(self, brain_root: str | None = None) -> None:
        self.brain_root = brain_root or self.default_brain_root()

    @staticmethod
    def default_brain_root() -> str:
        """Return default Antigravity brain directory."""
        return os.path.expanduser("~/.gemini/antigravity/brain")

    def _transcript_path(self, conversation_id: str, brain_root: str | None = None) -> str:
        if not conversation_id or not _SAFE_CONV_ID_RE.match(conversation_id):
            raise ValueError(f"Invalid conversation_id: {conversation_id!r}")
        root = brain_root or self.brain_root
        return os.path.join(root, conversation_id, ".system_generated", "logs", "transcript.jsonl")

    def list_brain_sessions(
        self,
        brain_root: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Discover recent Antigravity sessions sorted by transcript mtime descending."""
        root = brain_root or self.brain_root
        if not os.path.isdir(root):
            return []

        pattern = os.path.join(root, "*", ".system_generated", "logs", "transcript.jsonl")
        paths = glob.glob(pattern)
        paths.sort(key=lambda p: os.path.getmtime(p), reverse=True)

        sessions: list[dict[str, Any]] = []
        for path in paths[:limit]:
            conv_id = os.path.basename(
                os.path.dirname(os.path.dirname(os.path.dirname(path)))
            )
            title = conv_id
            step_count = 0
            last_step_index = -1
            last_type = ""
            last_status = ""
            updated_at = ""
            total_input_tokens = 0
            total_output_tokens = 0

            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    for raw_line in f:
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            rec = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(rec, dict):
                            continue
                        step_count += 1
                        last_step_index = int(rec.get("step_index", last_step_index))
                        last_type = str(rec.get("type", last_type))
                        last_status = str(rec.get("status", last_status))
                        updated_at = str(rec.get("created_at", updated_at))
                        total_input_tokens += int(rec.get("input_tokens") or 0)
                        total_output_tokens += int(rec.get("output_tokens") or 0)

                        if title == conv_id and rec.get("type") == "USER_INPUT":
                            cleaned = _clean_user_content(str(rec.get("content") or ""))
                            if cleaned:
                                first_line = " ".join(cleaned.splitlines()).strip()
                                title = first_line[:80] + ("..." if len(first_line) > 80 else "")
            except OSError:
                continue

            sessions.append(
                {
                    "conversation_id": conv_id,
                    "title": title,
                    "step_count": step_count,
                    "last_step_index": last_step_index,
                    "last_type": last_type,
                    "last_status": last_status,
                    "updated_at": updated_at,
                    "total_input_tokens": total_input_tokens,
                    "total_output_tokens": total_output_tokens,
                    "mtime": os.path.getmtime(path),
                    "transcript_path": path,
                }
            )
        return sessions

    def read_brain_transcript(
        self,
        conversation_id: str,
        brain_root: str | None = None,
        since_step: int = -1,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Read normalized transcript steps for a given Antigravity conversation ID."""
        path = self._transcript_path(conversation_id, brain_root=brain_root)
        if not os.path.isfile(path):
            return []

        steps: list[dict[str, Any]] = []
        with open(path, encoding="utf-8", errors="replace") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(rec, dict):
                    continue

                step_idx = int(rec.get("step_index", -1))
                if step_idx <= since_step:
                    continue

                raw_content = str(rec.get("content") or "")
                content = (
                    _clean_user_content(raw_content)
                    if rec.get("type") == "USER_INPUT"
                    else raw_content
                )
                steps.append(
                    {
                        "step_index": step_idx,
                        "source": str(rec.get("source") or ""),
                        "type": str(rec.get("type") or ""),
                        "status": str(rec.get("status") or ""),
                        "created_at": str(rec.get("created_at") or ""),
                        "content": content,
                        "thinking": str(rec.get("thinking") or ""),
                        "tool_calls": rec.get("tool_calls") or [],
                        "input_tokens": int(rec.get("input_tokens") or 0),
                        "output_tokens": int(rec.get("output_tokens") or 0),
                    }
                )

        if limit > 0 and len(steps) > limit:
            steps = steps[-limit:]
        return steps


class AgyDualDriver(BaseAgentDriver):
    """Dual-mode Antigravity driver: headless `agy` CLI execution + desktop brain session watch/resume."""

    def __init__(
        self,
        agent_id: str = "agy",
        cli_driver: CLIDriver | None = None,
        brain_bridge: AgyBrainBridge | None = None,
        win32_driver: Win32SilentDriver | None = None,
        working_dir: str | None = None,
        artifact_dir: str | None = None,
        fallback_driver: BaseAgentDriver | None = None,
    ) -> None:
        self.cli_driver = cli_driver or create_agy_driver(
            agent_id=agent_id,
            working_dir=working_dir,
            fallback_driver=fallback_driver,
        )
        if artifact_dir:
            self.cli_driver.artifact_dir = artifact_dir
        self.brain_bridge = brain_bridge or AgyBrainBridge()
        self.win32_driver = win32_driver
        super().__init__(self.cli_driver.manifest)

    @property
    def artifact_dir(self) -> str | None:
        return self.cli_driver.artifact_dir

    @artifact_dir.setter
    def artifact_dir(self, value: str | None) -> None:
        self.cli_driver.artifact_dir = value

    async def dispatch(self, task: TaskEnvelope) -> AsyncIterator[AgentEvent]:
        """Dispatch task via headless `agy` CLI or desktop brain session bridge."""
        agy_mode = str(task.parameters.get("agy_mode") or "headless").lower()

        if agy_mode == "desktop_watch":
            conv_id = str(task.parameters.get("conversation_id") or "").strip()
            if not conv_id:
                recent = self.brain_bridge.list_brain_sessions(limit=1)
                if not recent:
                    yield AgentEvent(
                        task_id=task.task_id,
                        event_type=EventType.ERROR,
                        raw_payload="No Antigravity desktop brain sessions found.",
                    )
                    return
                conv_id = recent[0]["conversation_id"]

            yield AgentEvent(
                task_id=task.task_id,
                event_type=EventType.PROGRESS,
                raw_payload=f"Attached to Antigravity desktop session: {conv_id}",
                metadata={"conversation_id": conv_id},
            )

            since_step = int(task.parameters.get("since_step", -1))
            step_limit = int(task.parameters.get("step_limit", 25))
            try:
                steps = self.brain_bridge.read_brain_transcript(
                    conv_id,
                    since_step=since_step,
                    limit=step_limit,
                )
            except Exception as exc:
                yield AgentEvent(
                    task_id=task.task_id,
                    event_type=EventType.ERROR,
                    raw_payload=f"Failed to read desktop transcript '{conv_id}': {exc}",
                )
                return

            latest_model_reply = ""
            for step in steps:
                if step["thinking"]:
                    yield AgentEvent(
                        task_id=task.task_id,
                        event_type=EventType.THINKING,
                        raw_payload=step["thinking"][:800],
                        metadata={"step_index": step["step_index"], "conversation_id": conv_id},
                    )
                for tc in step["tool_calls"]:
                    t_name = tc.get("name", "unknown") if isinstance(tc, dict) else str(tc)
                    yield AgentEvent(
                        task_id=task.task_id,
                        event_type=EventType.TOOL_CALL,
                        raw_payload=f"Desktop tool call: {t_name}",
                        metadata={"step_index": step["step_index"], "tool_call": tc},
                    )
                if step["content"]:
                    if step["source"] == "MODEL":
                        latest_model_reply = step["content"]
                    yield AgentEvent(
                        task_id=task.task_id,
                        event_type=EventType.PROGRESS,
                        raw_payload=f"[{step['source']}] {step['content'][:800]}",
                        metadata={"step_index": step["step_index"], "conversation_id": conv_id},
                    )

            summary = latest_model_reply or f"Observed {len(steps)} transcript steps from session {conv_id}."
            artifact = self.cli_driver._save_response_artifact(task, summary)
            yield AgentEvent(
                task_id=task.task_id,
                event_type=EventType.ARTIFACT_PRODUCED,
                raw_payload=f"Captured desktop brain snapshot: {artifact.name}",
                metadata={"artifact": artifact.model_dump()},
            )
            yield AgentEvent(
                task_id=task.task_id,
                event_type=EventType.COMPLETED,
                raw_payload=summary[:500],
                metadata={"conversation_id": conv_id, "steps_observed": len(steps)},
            )
            return

        if agy_mode == "win32_silent" and self.win32_driver is not None:
            async for event in self.win32_driver.dispatch(task):
                yield event
            return

        async for event in self.cli_driver.dispatch(task):
            yield event

    async def interrupt(self, task_id: str) -> bool:
        """Interrupt active `agy` CLI subprocess if running."""
        return await self.cli_driver.interrupt(task_id)
