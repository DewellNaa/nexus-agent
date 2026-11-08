"""CLI and Process driver for terminal-based agents (e.g. ZCode, Claude Code, Aider)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from nexus_agent.drivers.base import BaseAgentDriver
from nexus_agent.models.envelope import AgentEvent, AgentManifest, EventType, TaskEnvelope


class CLIDriver(BaseAgentDriver):
    """Driver for executing headless CLI-based agents via subshells."""

    def __init__(
        self,
        manifest: AgentManifest,
        command_template: str,
        working_dir: str | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        super().__init__(manifest)
        self.command_template = command_template
        self.working_dir = working_dir
        self.env = env or {}
        self._active_processes: dict[str, asyncio.subprocess.Process] = {}

    def _render_command(self, task: TaskEnvelope) -> str:
        """Format the command template with task envelope variables."""
        return self.command_template.format(
            goal=task.goal,
            task_id=task.task_id,
            timeout=task.timeout_seconds,
            **task.parameters,
        )

    async def dispatch(self, task: TaskEnvelope) -> AsyncIterator[AgentEvent]:
        """Execute the CLI agent process and yield streaming output events."""
        cmd = self._render_command(task)
        yield AgentEvent(
            task_id=task.task_id,
            event_type=EventType.PROGRESS,
            raw_payload=f"Spawning CLI process: {cmd}",
        )

        try:
            proc = await asyncio.create_subprocess_shell(
                cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self.working_dir,
                env=self.env if self.env else None,
            )
            self._active_processes[task.task_id] = proc

            # Read stdout streamingly
            assert proc.stdout is not None
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                decoded = line.decode("utf-8", errors="replace").rstrip()
                if decoded:
                    yield AgentEvent(
                        task_id=task.task_id,
                        event_type=EventType.PROGRESS,
                        raw_payload=decoded,
                    )

            # Wait for exit code
            returncode = await proc.wait()
            self._active_processes.pop(task.task_id, None)

            if returncode == 0:
                yield AgentEvent(
                    task_id=task.task_id,
                    event_type=EventType.COMPLETED,
                    raw_payload="Process exited successfully with code 0",
                )
            else:
                stderr_output = ""
                if proc.stderr:
                    err_bytes = await proc.stderr.read()
                    stderr_output = err_bytes.decode("utf-8", errors="replace").strip()
                yield AgentEvent(
                    task_id=task.task_id,
                    event_type=EventType.ERROR,
                    raw_payload=f"Process exited with error code {returncode}. {stderr_output}",
                )

        except Exception as e:
            self._active_processes.pop(task.task_id, None)
            yield AgentEvent(
                task_id=task.task_id,
                event_type=EventType.ERROR,
                raw_payload=f"Execution failed: {e!s}",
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
