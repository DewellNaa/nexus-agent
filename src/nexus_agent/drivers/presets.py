"""Prebuilt driver factories for real-world desktop and CLI agents (ZCode, Workbuddy, Qoder, AutoClaw, Hermes)."""

from __future__ import annotations

import shutil

from nexus_agent.drivers.base import BaseAgentDriver
from nexus_agent.drivers.cli_driver import CLIDriver
from nexus_agent.models.envelope import AgentManifest


def _resolve_cmd(name: str, explicit_path: str | None = None) -> str:
    """Resolve executable path via explicit path, shutil.which, or bare command name."""
    if explicit_path:
        return f'"{explicit_path}"'
    found = shutil.which(name)
    return f'"{found}"' if found else name


def create_zcode_driver(
    agent_id: str = "zcode",
    executable: str | None = None,
    working_dir: str | None = None,
    fallback_driver: BaseAgentDriver | None = None,
) -> CLIDriver:
    """Build a CLIDriver configured for Zhipu ZCode (headless task-card mode)."""
    exe = _resolve_cmd("zcode", executable)
    return CLIDriver(
        manifest=AgentManifest(
            agent_id=agent_id,
            name="ZCode (GLM)",
            driver_type="cli",
            capabilities=["code", "python", "refactor", "pytest"],
        ),
        command_template=f'{exe} -p "请仔细阅读并严格执行 {{task_card}} 中的全部需求。"',
        working_dir=working_dir,
        task_card_mode=True,
        task_card_filename="ZCODE_TASK.md",
        fallback_driver=fallback_driver,
    )


def create_workbuddy_driver(
    agent_id: str = "workbuddy",
    executable: str | None = None,
    working_dir: str | None = None,
    fallback_driver: BaseAgentDriver | None = None,
) -> CLIDriver:
    """Build a CLIDriver configured for Tencent Workbuddy (CodeBuddy CLI stream-json via stdin)."""
    exe = _resolve_cmd("codebuddy", executable)
    return CLIDriver(
        manifest=AgentManifest(
            agent_id=agent_id,
            name="Tencent Workbuddy",
            driver_type="cli",
            capabilities=["doc", "report", "office", "code"],
        ),
        command_template=f"{exe} -p --output-format stream-json --permission-mode bypassPermissions",
        working_dir=working_dir,
        prompt_via_stdin=True,
        parse_stream_json=True,
        fallback_driver=fallback_driver,
    )


def create_qoder_driver(
    agent_id: str = "qoder",
    executable: str | None = None,
    working_dir: str | None = None,
    fallback_driver: BaseAgentDriver | None = None,
) -> CLIDriver:
    """Build a CLIDriver configured for Alibaba QoderCLI (headless task-card mode)."""
    exe = _resolve_cmd("qodercli", executable)
    return CLIDriver(
        manifest=AgentManifest(
            agent_id=agent_id,
            name="Alibaba QoderCLI",
            driver_type="cli",
            capabilities=["code", "refactor", "testing", "wiki"],
        ),
        command_template=f'{exe} -p -o stream-json --permission-mode bypass_permissions "Read and execute {{task_card}}"',
        working_dir=working_dir,
        task_card_mode=True,
        task_card_filename="QODER_TASK.md",
        parse_stream_json=True,
        fallback_driver=fallback_driver,
    )


def create_autoclaw_driver(
    agent_id: str = "autoclaw",
    executable: str | None = None,
    working_dir: str | None = None,
    target_agent: str = "main",
    fallback_driver: BaseAgentDriver | None = None,
) -> CLIDriver:
    """Build a CLIDriver configured for Zhipu AutoClaw / OpenClaw local embedded agent."""
    exe = _resolve_cmd("autoclaw", executable)
    return CLIDriver(
        manifest=AgentManifest(
            agent_id=agent_id,
            name=f"AutoClaw ({target_agent})",
            driver_type="cli",
            capabilities=["web", "scrape", "browser", "automation"],
        ),
        command_template=f'{exe} agent --agent {target_agent} --session-id "{{task_id}}" -m "Read {{task_card}} and execute" --json',
        working_dir=working_dir,
        task_card_mode=True,
        task_card_filename="AUTOCLAW_TASK.md",
        fallback_driver=fallback_driver,
    )


def create_hermes_driver(
    agent_id: str = "hermes",
    executable: str | None = None,
    working_dir: str | None = None,
    toolsets: str | None = None,
    fallback_driver: BaseAgentDriver | None = None,
) -> CLIDriver:
    """Build a CLIDriver configured for Hermes Agent using shell-safe stdin query-file & stream-json."""
    exe = _resolve_cmd("hermes", executable)
    tool_flag = f" -t {toolsets}" if toolsets else ""
    return CLIDriver(
        manifest=AgentManifest(
            agent_id=agent_id,
            name="Hermes Agent",
            driver_type="cli",
            capabilities=["code", "python", "analysis", "report", "general"],
        ),
        command_template=f"{exe} chat --query-file - --oneshot -Q --format stream-json{tool_flag}",
        working_dir=working_dir,
        prompt_via_stdin=True,
        parse_stream_json=True,
        fallback_driver=fallback_driver,
    )
