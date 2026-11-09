"""CLI and Process driver for terminal-based agents (e.g. ZCode, Claude Code, Aider).

Enhanced with Headless Task Card decoupling and Failover Recovery from agentic-oss-forge.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator

from nexus_agent.drivers.base import BaseAgentDriver
from nexus_agent.models.envelope import AgentEvent, AgentManifest, EventType, TaskEnvelope


class CLIDriver(BaseAgentDriver):
    """Driver for executing headless CLI-based agents via subshells with Task Card & Failover."""

    def __init__(
        self,
        manifest: AgentManifest,
        command_template: str,
        working_dir: str | None = None,
        env: dict[str, str] | None = None,
        task_card_mode: bool = False,
        task_card_filename: str = "TASK_CARD.md",
        fallback_driver: BaseAgentDriver | None = None,
    ) -> None:
        super().__init__(manifest)
        self.command_template = command_template
        self.working_dir = working_dir
        self.env = env or {}
        self.task_card_mode = task_card_mode
        self.task_card_filename = task_card_filename
        self.fallback_driver = fallback_driver
        self._active_processes: dict[str, asyncio.subprocess.Process] = {}

    def _generate_task_card(self, task: TaskEnvelope, target_dir: str) -> str:
        """Generate a decoupled Markdown task card to prevent CLI escaping bugs."""
        card_path = os.path.join(target_dir, self.task_card_filename)
        inputs_summary = "\n".join([f"- **{a.name}** ({a.artifact_type}): `{a.uri}`" for a in task.input_artifacts]) or "None"
        output_summary = "\n".join([f"- **{k}**: `{v}`" for k, v in task.output_contract.items()]) or "None"

        content = f"""# 📋 Task Card: {task.task_id}

## 🎯 Goal
{task.goal}

## 📥 Input Artifacts
{inputs_summary}

## 📤 Output Contract
{output_summary}

## ⚙️ Parameters & Constraints
- Timeout: {task.timeout_seconds}s
{chr(10).join([f"- {k}: {v}" for k, v in task.parameters.items()])}
"""
        with open(card_path, "w", encoding="utf-8") as f:
            f.write(content)
        return card_path

    def _render_command(self, task: TaskEnvelope) -> str:
        """Format the command template with task envelope variables."""
        return self.command_template.format(
            goal=task.goal,
            task_id=task.task_id,
            timeout=task.timeout_seconds,
            task_card=self.task_card_filename,
            **task.parameters,
        )

    async def dispatch(self, task: TaskEnvelope) -> AsyncIterator[AgentEvent]:
        """Execute the CLI agent process and yield streaming output events with failover."""
        target_dir = self.working_dir or os.getcwd()

        if self.task_card_mode:
            card_path = self._generate_task_card(task, target_dir)
            yield AgentEvent(
                task_id=task.task_id,
                event_type=EventType.PROGRESS,
                raw_payload=f"Generated headless task card at: {card_path}",
            )

        cmd = self._render_command(task)
        yield AgentEvent(
            task_id=task.task_id,
            event_type=EventType.PROGRESS,
            raw_payload=f"Spawning CLI process: {cmd}",
        )

        has_failed = False
        fail_reason = ""

        try:
            proc = await asyncio.create_subprocess_shell(
                cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self.working_dir,
                env=self.env if self.env else None,
            )
            self._active_processes[task.task_id] = proc

            assert proc.stdout is not None
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                decoded = line.decode("utf-8", errors="replace").rstrip()
                if decoded:
                    # Detect common quota or auth business errors in output
                    if any(err in decoded for err in ["[1113]", "余额不足", "rate_limit_error", "quota_exceeded"]):
                        fail_reason = f"Quota/Provider business error detected: {decoded}"
                    yield AgentEvent(
                        task_id=task.task_id,
                        event_type=EventType.PROGRESS,
                        raw_payload=decoded,
                    )

            returncode = await proc.wait()
            self._active_processes.pop(task.task_id, None)

            if returncode == 0 and not fail_reason:
                yield AgentEvent(
                    task_id=task.task_id,
                    event_type=EventType.COMPLETED,
                    raw_payload="Process exited successfully with code 0",
                )
                return
            else:
                has_failed = True
                stderr_output = ""
                if proc.stderr:
                    err_bytes = await proc.stderr.read()
                    stderr_output = err_bytes.decode("utf-8", errors="replace").strip()
                fail_reason = fail_reason or f"Process exited with error code {returncode}. {stderr_output}"

        except Exception as e:
            self._active_processes.pop(task.task_id, None)
            has_failed = True
            fail_reason = f"Execution failed: {e!s}"

        # Failover Recovery Mechanism (from agentic-oss-forge protocol)
        if has_failed:
            if self.fallback_driver:
                yield AgentEvent(
                    task_id=task.task_id,
                    event_type=EventType.PROGRESS,
                    raw_payload=f"⚠️ Primary CLI driver failed ({fail_reason}). Activating Failover Driver: '{self.fallback_driver.agent_id}'...",
                )
                async for fallback_event in self.fallback_driver.dispatch(task):
                    yield fallback_event
            else:
                yield AgentEvent(
                    task_id=task.task_id,
                    event_type=EventType.ERROR,
                    raw_payload=fail_reason,
                )

    async def interrupt(self, task_id: str) -> bool:
        """Interrupt an active CLI process by task ID."""
        proc = self._active_processes.get(task_id)
        if proc and proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.sleep(0.1)
                if proc.returncode is None:
                    proc.kill()
                self._active_processes.pop(task_id, None)
                return True
            except ProcessLookupError:
                self._active_processes.pop(task_id, None)
                return True
        return False
