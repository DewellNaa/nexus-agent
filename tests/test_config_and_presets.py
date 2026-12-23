"""Tests for M1: claude/codex presets, nexus.toml registry and config-driven drivers."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from nexus_agent.cli import build_driver_preset
from nexus_agent.config import load_nexus_config, read_env_file_key
from nexus_agent.core.blackboard import ArtifactBlackboard
from nexus_agent.core.orchestrator import NexusOrchestrator
from nexus_agent.drivers.presets import (
    create_claude_driver,
    create_codex_driver,
    create_qianwen_driver,
)
from nexus_agent.models.envelope import AgentEvent, EventType, TaskEnvelope
from nexus_agent.models.ledger import TaskLedger, TaskNode, TaskStatus


def _isolate_home(monkeypatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("NEXUS_CONFIG_PATH", raising=False)
    return home


def test_claude_driver_template_and_modes():
    driver = create_claude_driver(executable="claude-bin", model="claude-sonnet-4-5")
    assert driver.command_template == (
        '"claude-bin" -p --output-format stream-json --verbose '
        "--permission-mode bypassPermissions --model claude-sonnet-4-5"
    )
    assert driver.prompt_via_stdin is True
    assert driver.parse_stream_json is True
    assert driver.task_card_mode is False
    assert set(driver.manifest.capabilities) == {
        "code", "python", "refactor", "review", "analysis", "general"
    }


def test_codex_driver_template_and_modes():
    driver = create_codex_driver(executable="codex-bin", model="gpt-5")
    assert driver.command_template == (
        '"codex-bin" exec --json --full-auto -m gpt-5 "Read and execute {task_card}"'
    )
    assert driver.task_card_mode is True
    assert driver.task_card_filename == "CODEX_TASK.md"
    assert driver.prompt_via_stdin is False
    assert driver.parse_stream_json is True
    assert set(driver.manifest.capabilities) == {
        "code", "python", "refactor", "testing", "general"
    }


@pytest.mark.parametrize("preset", ["claude", "codex"])
def test_build_driver_preset_for_builtin_claude_codex(monkeypatch, tmp_path, preset):
    _isolate_home(monkeypatch, tmp_path)
    driver = build_driver_preset(preset, model="test-model", working_dir=str(tmp_path))
    assert driver.manifest.agent_id == preset
    assert "test-model" in driver.command_template


def test_load_nexus_config_three_layer_override(monkeypatch, tmp_path):
    home = _isolate_home(monkeypatch, tmp_path)
    global_dir = home / ".nexus-agent"
    global_dir.mkdir()
    (global_dir / "agents.toml").write_text(
        '[defaults]\nagent = "hermes"\ntimeout_seconds = 90\n\n'
        '[agents.alpha]\nlabel = "Global Alpha"\ncommand_template = "{exe} --global"\n',
        encoding="utf-8",
    )

    project = tmp_path / "project"
    project.mkdir()
    (project / "nexus.toml").write_text(
        '[defaults]\ntimeout_seconds = 120\n\n'
        '[agents.alpha]\nlabel = "Project Alpha"\n\n'
        '[agents.beta]\ncommand_template = "{exe} --project"\n',
        encoding="utf-8",
    )

    explicit = tmp_path / "explicit.toml"
    explicit.write_text(
        '[defaults]\nagent = "codex"\n\n'
        '[agents.alpha]\nlabel = "Explicit Alpha"\n',
        encoding="utf-8",
    )

    cfg = load_nexus_config(working_dir=str(project), config_path=str(explicit))
    assert cfg.defaults.agent == "codex"
    assert cfg.defaults.timeout_seconds == 120
    assert cfg.agents["alpha"].label == "Explicit Alpha"
    assert cfg.agents["alpha"].command_template == "{exe} --global"
    assert cfg.agents["beta"].command_template == "{exe} --project"

    # Explicit path via environment variable
    monkeypatch.setenv("NEXUS_CONFIG_PATH", str(explicit))
    cfg_env = load_nexus_config(working_dir=str(project))
    assert cfg_env == cfg

    with pytest.raises(FileNotFoundError):
        load_nexus_config(working_dir=str(project), config_path=str(tmp_path / "missing.toml"))


def test_read_env_file_key_does_not_mutate_environ(monkeypatch, tmp_path):
    env_file = tmp_path / "agent.env"
    env_file.write_text(
        '# comment\nDASHSCOPE_API_KEY = "dummy-not-a-real-key"\nQIANWEN_API_KEY=\'secondary\'\n',
        encoding="utf-8",
    )
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    assert read_env_file_key(str(env_file), "DASHSCOPE_API_KEY", "QIANWEN_API_KEY") == "dummy-not-a-real-key"
    assert "DASHSCOPE_API_KEY" not in os.environ
    assert read_env_file_key(str(tmp_path / "missing.env"), "DASHSCOPE_API_KEY") is None


def test_qianwen_driver_respects_env_file_and_os_environ(monkeypatch, tmp_path):
    _isolate_home(monkeypatch, tmp_path)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("QIANWEN_API_KEY", raising=False)
    env_file = tmp_path / "qwen.env"
    env_file.write_text("DASHSCOPE_API_KEY=from-env-file\n", encoding="utf-8")
    monkeypatch.setenv("NEXUS_ENV_FILE", str(env_file))
    driver = create_qianwen_driver(working_dir=str(tmp_path))
    assert driver.env == {"DASHSCOPE_API_KEY": "from-env-file"}

    monkeypatch.setenv("DASHSCOPE_API_KEY", "from-os-environ")
    driver2 = create_qianwen_driver(working_dir=str(tmp_path))
    assert driver2.env == {}


@pytest.mark.asyncio
async def test_custom_toml_agent_end_to_end(monkeypatch, tmp_path):
    _isolate_home(monkeypatch, tmp_path)
    cfg_file = tmp_path / "nexus.toml"
    cfg_file.write_text(
        '[agents.custom_toml]\nlabel = "Custom TOML Agent"\n'
        f"executable = '{sys.executable}'\n"
        "command_template = \"{exe} -c \\\"print('CUSTOM_TOML_OK')\\\"\"\n"
        'capabilities = ["general"]\n',
        encoding="utf-8",
    )

    driver = build_driver_preset("custom_toml", config_path=str(cfg_file), working_dir=str(tmp_path))
    assert driver.manifest.name == "Custom TOML Agent"
    assert sys.executable in driver.command_template

    events: list[AgentEvent] = []
    orch = NexusOrchestrator(
        blackboard=ArtifactBlackboard(storage_dir=str(tmp_path / "arts")),
        ledger=TaskLedger(ledger_id="custom_toml_run"),
        event_listener=events.append,
    )
    orch.register_driver(driver)
    orch.submit_task(
        TaskNode(
            task_id="t_custom",
            assigned_agent_id=driver.agent_id,
            envelope=TaskEnvelope(task_id="t_custom", goal="Verify custom TOML agent"),
        )
    )
    final = await orch.run_until_complete()
    assert final.tasks["t_custom"].status == TaskStatus.COMPLETED
    assert final.verify_audit_chain()[0] is True
    assert any(e.event_type == EventType.COMPLETED for e in events)
    assert any("CUSTOM_TOML_OK" in e.raw_payload for e in events)


def test_unknown_preset_error_lists_available(monkeypatch, tmp_path):
    _isolate_home(monkeypatch, tmp_path)
    cfg_file = tmp_path / "nexus.toml"
    cfg_file.write_text(
        '[agents.my_agent]\ncommand_template = "{exe} --ok"\n', encoding="utf-8"
    )
    with pytest.raises(ValueError, match="my_agent") as exc_info:
        build_driver_preset("does_not_exist", config_path=str(cfg_file))
    assert "claude" in str(exc_info.value)
    assert "codex" in str(exc_info.value)


def test_builtin_preset_partial_override_and_example_toml(monkeypatch, tmp_path):
    _isolate_home(monkeypatch, tmp_path)
    example_toml = Path(__file__).resolve().parents[1] / "examples" / "nexus.example.toml"
    cfg = load_nexus_config(working_dir=str(tmp_path), config_path=str(example_toml))
    assert cfg.agents["claude"].model == "claude-sonnet-4-5"
    assert cfg.agents["claude"].command_template is None

    driver = build_driver_preset("claude", config_path=str(example_toml), working_dir=str(tmp_path))
    assert driver.manifest.name == "Claude Code (custom default model)"
    assert "--model claude-sonnet-4-5" in driver.command_template
    assert driver.prompt_via_stdin is True
    assert driver.parse_stream_json is True

    # Non-builtin agent without command_template still fails cleanly
    bad_cfg = tmp_path / "bad.toml"
    bad_cfg.write_text('[agents.ghost_agent]\nlabel = "No template"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="command_template"):
        build_driver_preset("ghost_agent", config_path=str(bad_cfg), working_dir=str(tmp_path))
