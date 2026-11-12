"""CLI and Process driver for terminal-based agents (ZCode, Workbuddy, QoderCLI, AutoClaw, Hermes).

Hardened from live multi-agent integration tests:
- Concurrent stdout/stderr pumping (prevents 64KB Windows pipe buffer deadlocks).
- False-exit-0 auth/quota detection across both stdout & stderr.
- Native NDJSON (stream-json) event parsing & token/duration metadata extraction.
- Enforced task timeout with Windows process-tree termination (taskkill /F /T).
- Safe environment variable merging (preserves Windows PATH / SystemRoot).
- Automatic response Artifact capture & Failover Recovery.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from nexus_agent.drivers.base import BaseAgentDriver
from nexus_agent.guardrails.safety import PreFlightScanner, SecurityViolationError
from nexus_agent.models.envelope import (
    AgentEvent,
    AgentManifest,
    Artifact,
    EventType,
    TaskEnvelope,
)


class CLIDriver(BaseAgentDriver):
    """Driver for executing headless CLI-based agents via subshells with Task Card, Stream-JSON & Failover."""

    AUTH_AND_QUOTA_ERROR_PATTERNS: tuple[str, ...] = (
        "[1113]",
        "余额不足",
        "rate_limit_error",
        "quota_exceeded",
        "ProviderBusinessError",
        "Billing or credits exhausted",
        "insufficient balance",
        "Authentication required",
        "authentication_failed",
        "Not logged in",
        "Please run /login",
        "use /login command",
        "status=401",
        "FailoverError: 401",
        "401 status code",
    )

    def __init__(
        self,
        manifest: AgentManifest,
        command_template: str,
        working_dir: str | None = None,
        env: dict[str, str] | None = None,
        task_card_mode: bool = False,
        task_card_filename: str = "TASK_CARD.md",
        fallback_driver: BaseAgentDriver | None = None,
        scanner: PreFlightScanner | None = None,
        parse_stream_json: bool = True,
        capture_output_artifact: bool = True,
        artifact_dir: str | None = None,
        prompt_via_stdin: bool = False,
    ) -> None:
        super().__init__(manifest)
        self.command_template = command_template
        self.working_dir = working_dir
        self.env = env or {}
        self.task_card_mode = task_card_mode
        self.task_card_filename = task_card_filename
        self.fallback_driver = fallback_driver
        self.scanner = scanner or PreFlightScanner()
        self.parse_stream_json = parse_stream_json
        self.capture_output_artifact = capture_output_artifact
        self.artifact_dir = artifact_dir
        self.prompt_via_stdin = prompt_via_stdin
        self._active_processes: dict[str, asyncio.subprocess.Process] = {}

    def _generate_task_card(self, task: TaskEnvelope, target_dir: str) -> str:
        """Generate a decoupled Markdown task card with dynamic skill packs."""
        os.makedirs(target_dir, exist_ok=True)
        card_path = os.path.join(target_dir, self.task_card_filename)
        inputs_summary = (
            "\n".join(
                [f"- **{a.name}** ({a.artifact_type}): `{a.uri}`" for a in task.input_artifacts]
            )
            or "None"
        )
        output_summary = (
            "\n".join([f"- **{k}**: `{v}`" for k, v in task.output_contract.items()]) or "None"
        )

        skills_section = ""
        if "skills_context" in task.parameters:
            skills_section = f"\n## 📦 Mounted Skill Packs\n{task.parameters['skills_context']}\n"

        params_filtered = {
            k: v
            for k, v in task.parameters.items()
            if k not in ["skills_context", "active_skills"]
        }
        params_summary = "\n".join([f"- {k}: {v}" for k, v in params_filtered.items()])

        content = f"""# 📋 Task Card: {task.task_id}

## 🎯 Goal
{task.goal}
{skills_section}
## 📥 Input Artifacts
{inputs_summary}

## 📤 Output Contract
{output_summary}

## ⚙️ Parameters & Constraints
- Timeout: {task.timeout_seconds}s
{params_summary}
"""
        with open(card_path, "w", encoding="utf-8") as f:
            f.write(content)
        return card_path

    def _render_command(self, task: TaskEnvelope) -> str:
        """Format the command template safely without tripping over literal braces in inline scripts."""
        # Provide safe input_artifacts summary helper if template asks for it
        artifacts_text = "; ".join(f"{a.name}={a.uri}" for a in task.input_artifacts)
        context: dict[str, Any] = dict(task.parameters)
        context.update(
            {
                "goal": task.goal,
                "task_id": task.task_id,
                "timeout": task.timeout_seconds,
                "task_card": self.task_card_filename,
                "input_artifacts": artifacts_text,
            }
        )

        def _replace(match: re.Match[str]) -> str:
            key = match.group(1)
            if key in context:
                return str(context[key])
            return match.group(0)

        return re.sub(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}", _replace, self.command_template)

    def _build_stdin_payload(self, task: TaskEnvelope) -> str:
        """Build shell-safe stdin prompt including goal, mounted skills, and upstream artifacts."""
        parts = [task.goal]
        if "skills_context" in task.parameters:
            parts.append(f"\n[Mounted Skills]\n{task.parameters['skills_context']}")
        if task.input_artifacts:
            art_lines = ["\n[Input Artifacts from Upstream Agents]"]
            for art in task.input_artifacts:
                text_preview = art.metadata.get("text")
                if text_preview:
                    art_lines.append(f"- {art.name} ({art.uri}):\n{text_preview}")
                else:
                    art_lines.append(f"- {art.name} ({art.artifact_type}): {art.uri}")
            parts.append("\n".join(art_lines))
        return "\n".join(parts)

    def _build_env(self) -> dict[str, str] | None:
        """Merge custom env variables into os.environ safely so Windows PATH/SystemRoot stay intact."""
        if not self.env:
            return None
        merged = dict(os.environ)
        merged.update(self.env)
        return merged

    async def _terminate_process_tree(self, proc: asyncio.subprocess.Process) -> None:
        """Terminate process and all spawned children (crucial for Windows .cmd wrappers)."""
        if proc.returncode is not None:
            return

        if sys.platform == "win32" and proc.pid:
            with contextlib.suppress(Exception):
                killer = await asyncio.create_subprocess_exec(
                    "taskkill",
                    "/F",
                    "/T",
                    "/PID",
                    str(proc.pid),
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await asyncio.wait_for(killer.wait(), timeout=5.0)
                return

        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
            await asyncio.sleep(0.1)
            if proc.returncode is None:
                proc.kill()

    def _detect_known_error(self, line: str) -> str | None:
        """Detect known auth, login, or quota errors even when CLI exits with code 0."""
        for marker in self.AUTH_AND_QUOTA_ERROR_PATTERNS:
            if marker in line:
                return f"Agent auth/quota error detected ('{marker}'): {line}"
        return None

    @staticmethod
    def _extract_assistant_content(data: dict[str, Any]) -> tuple[str, str]:
        """Extract text and thinking from Claude/Workbuddy/Qoder assistant NDJSON messages."""
        message = data.get("message")
        if not isinstance(message, dict):
            return "", ""
        content = message.get("content")
        if isinstance(content, str):
            return content, ""
        if not isinstance(content, list):
            return "", ""
        texts: list[str] = []
        thinkings: list[str] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = str(block.get("type", "")).lower()
            if btype == "text" and block.get("text"):
                texts.append(str(block["text"]))
            elif btype == "thinking" and block.get("thinking"):
                thinkings.append(str(block["thinking"]))
        return "\n".join(texts), "\n".join(thinkings)

    def _parse_line_to_event(
        self,
        task_id: str,
        stream_name: str,
        line: str,
    ) -> tuple[AgentEvent, dict[str, Any] | None]:
        """Parse plain text or NDJSON stream-json lines into normalized AgentEvent."""
        if self.parse_stream_json and line.startswith("{"):
            try:
                data = json.loads(line)
                if isinstance(data, dict) and "type" in data:
                    msg_type = str(data.get("type", "")).lower()
                    if msg_type == "thinking":
                        return (
                            AgentEvent(
                                task_id=task_id,
                                event_type=EventType.THINKING,
                                raw_payload=str(data.get("text", data.get("thinking", line))),
                                metadata={"stream": stream_name, "json": data},
                            ),
                            data,
                        )
                    if msg_type in ("tool_use", "tool_call"):
                        tool_name = data.get("name", data.get("tool", "unknown_tool"))
                        return (
                            AgentEvent(
                                task_id=task_id,
                                event_type=EventType.TOOL_CALL,
                                raw_payload=f"Tool call: {tool_name}",
                                metadata={"stream": stream_name, "json": data},
                            ),
                            data,
                        )
                    if msg_type == "assistant":
                        text_part, think_part = self._extract_assistant_content(data)
                        ev_type = EventType.THINKING if (think_part and not text_part) else EventType.PROGRESS
                        payload = text_part or think_part or line
                        return (
                            AgentEvent(
                                task_id=task_id,
                                event_type=ev_type,
                                raw_payload=payload,
                                metadata={"stream": stream_name, "json": data, "text": text_part},
                            ),
                            data,
                        )
                    if msg_type == "error":
                        return (
                            AgentEvent(
                                task_id=task_id,
                                event_type=EventType.PROGRESS,
                                raw_payload=str(data.get("message", data.get("error", line))),
                                metadata={"stream": stream_name, "json": data, "is_error": True},
                            ),
                            data,
                        )
                    return (
                        AgentEvent(
                            task_id=task_id,
                            event_type=EventType.PROGRESS,
                            raw_payload=str(data.get("text") or data.get("result") or line),
                            metadata={"stream": stream_name, "json": data},
                        ),
                        data,
                    )
            except json.JSONDecodeError:
                pass

        return (
            AgentEvent(
                task_id=task_id,
                event_type=EventType.PROGRESS,
                raw_payload=line,
                metadata={"stream": stream_name},
            ),
            None,
        )

    def _save_response_artifact(self, task: TaskEnvelope, content: str) -> Artifact:
        """Persist captured agent text output as a verifiable Artifact on disk."""
        target_dir = self.artifact_dir or self.working_dir or os.path.join(
            tempfile.gettempdir(), "nexus_agent_artifacts"
        )
        os.makedirs(target_dir, exist_ok=True)
        art_id = f"art_{task.task_id}_{str(uuid.uuid4())[:6]}"
        filename = f"{task.task_id}_output.txt"
        file_path = os.path.join(target_dir, f"{art_id}_{filename}")

        encoded = content.encode("utf-8")
        content_hash = hashlib.sha256(encoded).hexdigest()
        with open(file_path, "wb") as f:
            f.write(encoded)

        return Artifact(
            artifact_id=art_id,
            name=filename,
            artifact_type="agent_output",
            uri=file_path,
            content_hash=content_hash,
            metadata={"agent_id": self.agent_id, "task_id": task.task_id, "text": content},
        )

    async def dispatch(self, task: TaskEnvelope) -> AsyncIterator[AgentEvent]:
        """Execute the CLI agent process and yield streaming output events with guardrails and failover."""
        target_dir = str(task.parameters.get("working_dir") or self.working_dir or os.getcwd())

        cmd = self._render_command(task)

        # Pre-flight safety check on both rendered command and task goal
        try:
            self.scanner.scan_command(cmd)
            self.scanner.scan_text(task.goal)
        except SecurityViolationError as sec_err:
            yield AgentEvent(
                task_id=task.task_id,
                event_type=EventType.ERROR,
                raw_payload=str(sec_err),
            )
            return

        if self.task_card_mode:
            card_path = self._generate_task_card(task, target_dir)
            yield AgentEvent(
                task_id=task.task_id,
                event_type=EventType.PROGRESS,
                raw_payload=f"Generated headless task card with mounted skills at: {card_path}",
            )

        yield AgentEvent(
            task_id=task.task_id,
            event_type=EventType.PROGRESS,
            raw_payload=f"Spawning CLI process: {cmd}",
        )

        has_failed = False
        fail_reason = ""
        stderr_lines: list[str] = []
        stdout_text_lines: list[str] = []
        structured_text_chunks: list[str] = []
        result_meta: dict[str, Any] = {}
        proc: asyncio.subprocess.Process | None = None

        try:
            proc = await asyncio.create_subprocess_shell(
                cmd,
                stdin=asyncio.subprocess.PIPE if self.prompt_via_stdin else None,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=target_dir,
                env=self._build_env(),
            )
            self._active_processes[task.task_id] = proc

            if self.prompt_via_stdin and proc.stdin is not None:
                stdin_text = self._build_stdin_payload(task)
                proc.stdin.write(stdin_text.encode("utf-8"))
                await proc.stdin.drain()
                proc.stdin.close()

            queue: asyncio.Queue[tuple[str, str | None]] = asyncio.Queue()

            async def _pump(stream: asyncio.StreamReader | None, name: str) -> None:
                if stream is None:
                    await queue.put((name, None))
                    return
                while True:
                    raw = await stream.readline()
                    if not raw:
                        break
                    await queue.put((name, raw.decode("utf-8", errors="replace").rstrip()))
                await queue.put((name, None))

            pump_tasks = [
                asyncio.create_task(_pump(proc.stdout, "stdout")),
                asyncio.create_task(_pump(proc.stderr, "stderr")),
            ]

            active_streams = 2
            deadline = time.monotonic() + float(task.timeout_seconds)

            while active_streams > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"CLI process timed out after {task.timeout_seconds}s")

                stream_name, line = await asyncio.wait_for(queue.get(), timeout=remaining)
                if line is None:
                    active_streams -= 1
                    continue

                if not line:
                    continue

                known_err = self._detect_known_error(line)
                if known_err and not fail_reason:
                    fail_reason = known_err

                if stream_name == "stderr":
                    stderr_lines.append(line)

                event, parsed_json = self._parse_line_to_event(task.task_id, stream_name, line)
                if parsed_json:
                    msg_type = str(parsed_json.get("type", "")).lower()
                    if msg_type == "text":
                        structured_text_chunks.append(str(parsed_json.get("text", "")))
                    elif msg_type == "assistant":
                        assistant_text = str(event.metadata.get("text", ""))
                        if assistant_text:
                            structured_text_chunks.append(assistant_text)
                        if parsed_json.get("error"):
                            fail_reason = fail_reason or f"Assistant reported error: {parsed_json['error']}"
                    elif msg_type == "result":
                        result_meta = parsed_json
                        if parsed_json.get("is_error") or parsed_json.get("exit_code", 0) != 0:
                            err_detail = (
                                parsed_json.get("error")
                                or parsed_json.get("result")
                                or parsed_json.get("text")
                                or line
                            )
                            fail_reason = fail_reason or f"Stream result reported error: {err_detail}"
                    elif msg_type == "error":
                        fail_reason = fail_reason or event.raw_payload
                elif stream_name == "stdout":
                    stdout_text_lines.append(line)

                yield event

            await asyncio.gather(*pump_tasks, return_exceptions=True)
            remaining = max(1.0, deadline - time.monotonic())
            returncode = await asyncio.wait_for(proc.wait(), timeout=remaining)
            self._active_processes.pop(task.task_id, None)

            if returncode == 0 and not fail_reason:
                final_text = str(
                    result_meta.get("text")
                    or result_meta.get("result")
                    or "".join(structured_text_chunks)
                    or "\n".join(stdout_text_lines)
                ).strip()

                if self.capture_output_artifact and final_text:
                    artifact = self._save_response_artifact(task, final_text)
                    yield AgentEvent(
                        task_id=task.task_id,
                        event_type=EventType.ARTIFACT_PRODUCED,
                        raw_payload=f"Captured CLI output artifact: {artifact.name}",
                        metadata={"artifact": artifact.model_dump()},
                    )

                yield AgentEvent(
                    task_id=task.task_id,
                    event_type=EventType.COMPLETED,
                    raw_payload=final_text or "Process exited successfully with code 0",
                    metadata={
                        "tokens": result_meta.get("tokens") or result_meta.get("usage"),
                        "duration_ms": result_meta.get("duration_ms"),
                        "session_id": result_meta.get("session_id"),
                    },
                )
                return

            has_failed = True
            stderr_summary = "\n".join(stderr_lines[-10:]).strip()
            fail_reason = (
                fail_reason or f"Process exited with error code {returncode}. {stderr_summary}"
            ).strip()

        except (TimeoutError, asyncio.TimeoutError):
            if proc is not None:
                await self._terminate_process_tree(proc)
            self._active_processes.pop(task.task_id, None)
            has_failed = True
            fail_reason = f"CLI process timed out after {task.timeout_seconds}s"
        except Exception as e:
            if proc is not None:
                await self._terminate_process_tree(proc)
            self._active_processes.pop(task.task_id, None)
            has_failed = True
            fail_reason = f"Execution failed: {e!s}"

        # Failover Recovery Mechanism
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
        """Interrupt an active CLI process tree by task ID."""
        proc = self._active_processes.get(task_id)
        if proc and proc.returncode is None:
            await self._terminate_process_tree(proc)
            self._active_processes.pop(task_id, None)
            return True
        return False
