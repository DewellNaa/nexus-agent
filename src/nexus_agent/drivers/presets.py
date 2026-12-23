"""Prebuilt driver factories for real-world desktop and CLI agents (Antigravity, ZCode, Workbuddy, Qoder, AutoClaw, Hermes, Gemini)."""

from __future__ import annotations

import os
import shutil

from nexus_agent.config import CustomAgentConfig, load_nexus_config, read_env_file_key
from nexus_agent.drivers.base import BaseAgentDriver
from nexus_agent.drivers.cli_driver import CLIDriver
from nexus_agent.models.envelope import AgentManifest


def _resolve_cmd(name: str, explicit_path: str | None = None) -> str:
    """Resolve executable path via explicit path, shutil.which, known agent bin dirs, or bare name."""
    if explicit_path:
        return f'"{explicit_path}"'
    found = shutil.which(name)
    if found:
        return f'"{found}"'

    home = os.path.expanduser("~")
    candidate_dirs = [
        os.path.join(home, ".gemini", "bin"),
        os.path.join(home, ".hermes", "bin"),
    ]
    exts = (".exe", ".cmd", ".bat", "") if os.name == "nt" else ("",)
    for folder in candidate_dirs:
        for ext in exts:
            candidate = os.path.join(folder, f"{name}{ext}")
            if os.path.isfile(candidate):
                return f'"{candidate}"'
    return name


def create_agy_driver(
    agent_id: str = "agy",
    executable: str | None = None,
    working_dir: str | None = None,
    mode: str = "auto",
    model: str | None = None,
    effort: str | None = None,
    conversation_id: str | None = None,
    continue_last: bool = False,
    fallback_driver: BaseAgentDriver | None = None,
) -> CLIDriver:
    """Build a CLIDriver configured for Google Antigravity CLI (`agy`) in headless stream-json mode."""
    exe = _resolve_cmd("agy", executable)
    mode_flag = f" --mode {mode}" if mode else ""
    model_flag = f" --model {model}" if model else ""
    effort_flag = f" --effort {effort}" if effort else ""
    if conversation_id:
        conv_flag = f' --conversation "{conversation_id}"'
    elif continue_last:
        conv_flag = " --continue"
    else:
        conv_flag = ""

    return CLIDriver(
        manifest=AgentManifest(
            agent_id=agent_id,
            name="Google Antigravity (agy)",
            driver_type="cli",
            capabilities=[
                "code",
                "python",
                "refactor",
                "browser",
                "design",
                "orchestrate",
                "analysis",
                "general",
            ],
        ),
        command_template=(
            f"{exe} --output-format stream-json --dangerously-skip-permissions"
            f"{mode_flag}{model_flag}{effort_flag}{conv_flag}"
            ' -p "Please read and strictly execute {task_card}."'
        ),
        working_dir=working_dir,
        task_card_mode=True,
        task_card_filename="AGY_TASK.md",
        prompt_via_stdin=False,
        parse_stream_json=True,
        fallback_driver=fallback_driver,
    )


def create_gemini_driver(
    agent_id: str = "gemini",
    executable: str | None = None,
    working_dir: str | None = None,
    fallback_driver: BaseAgentDriver | None = None,
) -> CLIDriver:
    """Build a CLIDriver configured for Google Gemini CLI."""
    exe = _resolve_cmd("gemini", executable)
    return CLIDriver(
        manifest=AgentManifest(
            agent_id=agent_id,
            name="Google Gemini CLI",
            driver_type="cli",
            capabilities=["code", "analysis", "search", "general"],
        ),
        command_template=f'{exe} -y -o text -p "{{goal}}"',
        working_dir=working_dir,
        prompt_via_stdin=False,
        parse_stream_json=False,
        fallback_driver=fallback_driver,
    )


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
    """Build a CLIDriver configured for Zhipu AutoClaw / OpenClaw local gateway agent."""
    exe = _resolve_cmd("autoclaw", executable)
    return CLIDriver(
        manifest=AgentManifest(
            agent_id=agent_id,
            name=f"AutoClaw ({target_agent})",
            driver_type="cli",
            capabilities=["web", "scrape", "browser", "automation"],
        ),
        command_template=f'{exe} agent --agent {target_agent} --session-id "{{task_id}}" -m "{{goal}}" --json',
        working_dir=working_dir,
        task_card_mode=False,
        prompt_via_stdin=False,
        parse_stream_json=False,
        fallback_driver=fallback_driver,
    )


def create_autoclaw2_driver(
    agent_id: str = "autoclaw2",
    executable: str | None = None,
    working_dir: str | None = None,
    fallback_driver: BaseAgentDriver | None = None,
) -> CLIDriver:
    """Build a CLIDriver configured for AutoClaw2 via office-plugin bridge (`autoclaw2 chat --stdin --auto`)."""
    exe = _resolve_cmd("autoclaw2", executable)
    return CLIDriver(
        manifest=AgentManifest(
            agent_id=agent_id,
            name="AutoClaw2 (Office Bridge)",
            driver_type="cli",
            capabilities=["doc", "office", "analysis", "report", "general"],
        ),
        command_template=f"{exe} chat --stdin --auto",
        working_dir=working_dir,
        task_card_mode=False,
        prompt_via_stdin=True,
        parse_stream_json=False,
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


def create_opencode_driver(
    agent_id: str = "opencode",
    executable: str | None = None,
    working_dir: str | None = None,
    model: str | None = "opencode/deepseek-v4.1-flash-free",
    fallback_driver: BaseAgentDriver | None = None,
) -> CLIDriver:
    """Build a CLIDriver configured for OpenCode CLI (`opencode run --format json --auto`)."""
    exe = _resolve_cmd("opencode", executable)
    model_flag = f" -m {model}" if model else ""
    return CLIDriver(
        manifest=AgentManifest(
            agent_id=agent_id,
            name="OpenCode CLI",
            driver_type="cli",
            capabilities=["code", "python", "refactor", "testing", "analysis", "general"],
        ),
        command_template=f'{exe} run --pure --format json --auto{model_flag} "Read and execute {{task_card}}"',
        working_dir=working_dir,
        task_card_mode=True,
        task_card_filename="OPENCODE_TASK.md",
        prompt_via_stdin=False,
        parse_stream_json=True,
        fallback_driver=fallback_driver,
    )


def create_claude_driver(
    agent_id: str = "claude",
    executable: str | None = None,
    working_dir: str | None = None,
    model: str | None = None,
    fallback_driver: BaseAgentDriver | None = None,
) -> CLIDriver:
    """Build a CLIDriver configured for Anthropic Claude Code (stream-json via stdin)."""
    exe = _resolve_cmd("claude", executable)
    model_flag = f" --model {model}" if model else ""
    return CLIDriver(
        manifest=AgentManifest(
            agent_id=agent_id,
            name="Anthropic Claude Code",
            driver_type="cli",
            capabilities=["code", "python", "refactor", "review", "analysis", "general"],
        ),
        command_template=(
            f"{exe} -p --output-format stream-json --verbose --permission-mode bypassPermissions"
            f"{model_flag}"
        ),
        working_dir=working_dir,
        prompt_via_stdin=True,
        parse_stream_json=True,
        fallback_driver=fallback_driver,
    )


def create_codex_driver(
    agent_id: str = "codex",
    executable: str | None = None,
    working_dir: str | None = None,
    model: str | None = None,
    fallback_driver: BaseAgentDriver | None = None,
) -> CLIDriver:
    """Build a CLIDriver configured for OpenAI Codex CLI (headless task-card mode)."""
    exe = _resolve_cmd("codex", executable)
    model_flag = f" -m {model}" if model else ""
    return CLIDriver(
        manifest=AgentManifest(
            agent_id=agent_id,
            name="OpenAI Codex CLI",
            driver_type="cli",
            capabilities=["code", "python", "refactor", "testing", "general"],
        ),
        command_template=f'{exe} exec --json --full-auto{model_flag} "Read and execute {{task_card}}"',
        working_dir=working_dir,
        task_card_mode=True,
        task_card_filename="CODEX_TASK.md",
        prompt_via_stdin=False,
        parse_stream_json=True,
        fallback_driver=fallback_driver,
    )


def create_driver_from_config(
    agent_id: str,
    cfg: CustomAgentConfig,
    working_dir: str | None = None,
    executable: str | None = None,
    fallback_driver: BaseAgentDriver | None = None,
) -> CLIDriver:
    """Build a CLIDriver from a declarative ``[agents.<id>]`` configuration section."""
    if not cfg.command_template:
        raise ValueError(f"Custom agent '{agent_id}' requires 'command_template' in nexus.toml")
    cmd_template = cfg.command_template
    if "{exe}" in cmd_template:
        resolved_exe = _resolve_cmd(cfg.executable or agent_id, executable)
        cmd_template = cmd_template.replace("{exe}", resolved_exe)
    return CLIDriver(
        manifest=AgentManifest(
            agent_id=agent_id,
            name=cfg.label or agent_id,
            driver_type="cli",
            capabilities=list(cfg.capabilities) if cfg.capabilities is not None else ["general"],
        ),
        command_template=cmd_template,
        working_dir=working_dir,
        env=dict(cfg.env),
        task_card_mode=cfg.task_card_mode,
        task_card_filename=cfg.task_card_filename,
        prompt_via_stdin=cfg.prompt_via_stdin,
        parse_stream_json=cfg.parse_stream_json,
        fallback_driver=fallback_driver,
    )


def _read_hermes_env_key(*keys: str) -> str | None:
    """Read the first matching non-empty key from ~/.gemini/config/hermes.env without mutating os.environ."""
    env_path = os.path.join(os.path.expanduser("~"), ".gemini", "config", "hermes.env")
    return read_env_file_key(env_path, *keys)


def create_qianwen_driver(
    agent_id: str = "qianwen",
    executable: str | None = None,
    working_dir: str | None = None,
    model: str | None = None,
    fallback_driver: BaseAgentDriver | None = None,
) -> CLIDriver:
    """Build a CLIDriver configured for Alibaba QianWen CLI (`qianwen chat create`)."""
    exe = _resolve_cmd("qianwen", executable)
    model_flag = f" --model {model}" if model else ""
    env: dict[str, str] | None = None
    if not os.environ.get("DASHSCOPE_API_KEY") and not os.environ.get("QIANWEN_API_KEY"):
        env_file = os.environ.get("NEXUS_ENV_FILE")
        if not env_file:
            try:
                env_file = load_nexus_config(working_dir=working_dir).defaults.env_file
            except (OSError, ValueError):
                env_file = None
        key = read_env_file_key(
            env_file,
            "DASHSCOPE_API_KEY",
            "QIANWEN_API_KEY",
            "QWEN_API_KEY",
        )
        if not key:
            key = _read_hermes_env_key("DASHSCOPE_API_KEY", "QIANWEN_API_KEY", "QWEN_API_KEY")
        if key:
            env = {"DASHSCOPE_API_KEY": key}
    return CLIDriver(
        manifest=AgentManifest(
            agent_id=agent_id,
            name="Alibaba QianWen CLI",
            driver_type="cli",
            capabilities=["analysis", "doc", "report", "general"],
        ),
        command_template=f'{exe} chat create --format text{model_flag} "{{goal}}"',
        working_dir=working_dir,
        env=env,
        prompt_via_stdin=False,
        parse_stream_json=False,
        fallback_driver=fallback_driver,
    )
