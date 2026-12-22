"""Unit tests for CLI driver with task cards, stream-json, timeout, failover, and guardrails."""

import os
import sys

import pytest

from nexus_agent.drivers.cli_driver import CLIDriver
from nexus_agent.drivers.presets import (
    create_autoclaw_driver,
    create_hermes_driver,
    create_qoder_driver,
    create_workbuddy_driver,
    create_zcode_driver,
)
from nexus_agent.models.envelope import AgentManifest, Artifact, EventType, TaskEnvelope


@pytest.mark.asyncio
async def test_cli_driver_execution_success(tmp_path):
    manifest = AgentManifest(
        agent_id="test_cli",
        name="Test CLI",
        driver_type="cli",
    )
    py_exec = sys.executable
    cmd_template = f'"{py_exec}" -c "print(\'Step 1: start\'); print(\'Step 2: done\')"'

    driver = CLIDriver(
        manifest=manifest,
        command_template=cmd_template,
        artifact_dir=str(tmp_path),
    )
    task = TaskEnvelope(task_id="t_cli_1", goal="Test python command")

    events = [e async for e in driver.dispatch(task)]
    event_types = [e.event_type for e in events]
    assert EventType.PROGRESS in event_types
    assert EventType.ARTIFACT_PRODUCED in event_types
    assert EventType.COMPLETED in event_types


@pytest.mark.asyncio
async def test_cli_driver_task_card_mode(tmp_path):
    target_dir = str(tmp_path / "workspace")
    os.makedirs(target_dir, exist_ok=True)

    manifest = AgentManifest(agent_id="task_card_cli", name="Card CLI", driver_type="cli")
    py_exec = sys.executable
    cmd_template = f'"{py_exec}" -c "print(\'Reading task card\')"'

    driver = CLIDriver(
        manifest=manifest,
        command_template=cmd_template,
        working_dir=target_dir,
        task_card_mode=True,
        task_card_filename="CUSTOM_TASK.md",
    )

    task = TaskEnvelope(
        task_id="t_card_1",
        goal="Verify task card generation",
        parameters={"skills_context": "Use AST skeletonization"},
    )
    events = [e async for e in driver.dispatch(task)]

    card_path = os.path.join(target_dir, "CUSTOM_TASK.md")
    assert os.path.exists(card_path)
    with open(card_path, encoding="utf-8") as f:
        content = f.read()
    assert "Verify task card generation" in content
    assert "Mounted Skill Packs" in content
    assert "Use AST skeletonization" in content
    assert EventType.COMPLETED in [e.event_type for e in events]


@pytest.mark.asyncio
async def test_cli_driver_failover_recovery(tmp_path):
    primary_manifest = AgentManifest(agent_id="faulty_cli", name="Faulty CLI", driver_type="cli")
    fallback_manifest = AgentManifest(agent_id="backup_cli", name="Backup CLI", driver_type="cli")

    py_exec = sys.executable
    faulty_cmd = f'"{py_exec}" -c "print(\'[1113] 余额不足或无可用资源包\'); sys.exit(1)"'
    backup_cmd = f'"{py_exec}" -c "print(\'Backup successfully took over\')"'

    backup_driver = CLIDriver(
        manifest=fallback_manifest,
        command_template=backup_cmd,
        artifact_dir=str(tmp_path),
    )
    primary_driver = CLIDriver(
        manifest=primary_manifest,
        command_template=faulty_cmd,
        fallback_driver=backup_driver,
        artifact_dir=str(tmp_path),
    )

    task = TaskEnvelope(task_id="t_failover_1", goal="Run with failover protection")
    events = [e async for e in primary_driver.dispatch(task)]

    event_payloads = [e.raw_payload for e in events]
    assert any("Activating Failover Driver" in p for p in event_payloads)
    assert any("Backup successfully took over" in p for p in event_payloads)
    assert events[-1].event_type == EventType.COMPLETED


@pytest.mark.asyncio
async def test_cli_driver_false_exit_zero_auth_error_on_stderr(tmp_path):
    """Ensure stderr auth errors trigger failover/error even when child exits with code 0."""
    manifest = AgentManifest(agent_id="wb_mock", name="Workbuddy Mock", driver_type="cli")
    backup_manifest = AgentManifest(agent_id="hermes_mock", name="Hermes Mock", driver_type="cli")

    py_exec = sys.executable
    # Mirrors real Workbuddy behavior: prints auth error to stderr and exits 0!
    wb_cmd = f'"{py_exec}" -c "import sys; print(\'Authentication required. Please use /login\', file=sys.stderr); sys.exit(0)"'
    hermes_cmd = f'"{py_exec}" -c "print(\'Recovered via Hermes\')"'

    backup = CLIDriver(manifest=backup_manifest, command_template=hermes_cmd, artifact_dir=str(tmp_path))
    primary = CLIDriver(
        manifest=manifest,
        command_template=wb_cmd,
        fallback_driver=backup,
        artifact_dir=str(tmp_path),
    )

    task = TaskEnvelope(task_id="t_false_zero", goal="Do task")
    events = [e async for e in primary.dispatch(task)]

    assert any("Activating Failover Driver" in e.raw_payload for e in events)
    assert events[-1].event_type == EventType.COMPLETED
    assert "Recovered via Hermes" in events[-1].raw_payload


@pytest.mark.asyncio
async def test_cli_driver_stream_json_and_tokens(tmp_path):
    manifest = AgentManifest(agent_id="stream_cli", name="Stream CLI", driver_type="cli")
    py_exec = sys.executable
    script = (
        "import json; "
        "print(json.dumps({'type': 'thinking', 'text': 'Planning step'})); "
        "print(json.dumps({'type': 'tool_use', 'name': 'read_file'})); "
        "print(json.dumps({'type': 'text', 'text': 'Final Answer: 42'})); "
        "print(json.dumps({'type': 'result', 'exit_code': 0, 'text': 'Final Answer: 42', 'tokens': {'total': 100}}))"
    )
    cmd_template = f'"{py_exec}" -c "{script}"'

    driver = CLIDriver(manifest=manifest, command_template=cmd_template, artifact_dir=str(tmp_path))
    task = TaskEnvelope(task_id="t_stream", goal="Compute")

    events = [e async for e in driver.dispatch(task)]
    types = [e.event_type for e in events]

    assert EventType.THINKING in types
    assert EventType.TOOL_CALL in types
    assert EventType.ARTIFACT_PRODUCED in types
    assert EventType.COMPLETED in types
    assert events[-1].metadata.get("tokens") == {"total": 100}
    assert events[-1].raw_payload == "Final Answer: 42"


@pytest.mark.asyncio
async def test_cli_driver_timeout_kills_process(tmp_path):
    manifest = AgentManifest(agent_id="slow_cli", name="Slow CLI", driver_type="cli")
    py_exec = sys.executable
    cmd_template = f'"{py_exec}" -c "import time; time.sleep(30)"'

    driver = CLIDriver(manifest=manifest, command_template=cmd_template, artifact_dir=str(tmp_path))
    task = TaskEnvelope(task_id="t_timeout", goal="Hang", timeout_seconds=1)

    events = [e async for e in driver.dispatch(task)]
    assert events[-1].event_type == EventType.ERROR
    assert "timed out" in events[-1].raw_payload.lower()


@pytest.mark.asyncio
async def test_cli_driver_large_concurrent_stderr_no_deadlock(tmp_path):
    """Writing >100KB to stderr before stdout must not deadlock pipe readers."""
    manifest = AgentManifest(agent_id="noisy_cli", name="Noisy CLI", driver_type="cli")
    py_exec = sys.executable
    cmd_template = (
        f'"{py_exec}" -c "import sys; '
        "sys.stderr.write(('WARN: noisy log line\\n') * 5000); sys.stderr.flush(); "
        "print('Clean stdout result')\""
    )

    driver = CLIDriver(manifest=manifest, command_template=cmd_template, artifact_dir=str(tmp_path))
    task = TaskEnvelope(task_id="t_pipe", goal="Noisy stderr", timeout_seconds=10)

    events = [e async for e in driver.dispatch(task)]
    assert events[-1].event_type == EventType.COMPLETED
    assert "Clean stdout result" in events[-1].raw_payload


@pytest.mark.asyncio
async def test_cli_driver_env_merge_and_stdin_artifacts(tmp_path):
    manifest = AgentManifest(agent_id="stdin_cli", name="Stdin CLI", driver_type="cli")
    py_exec = sys.executable
    cmd_template = (
        f'"{py_exec}" -c "import os, sys; '
        "data = sys.stdin.read(); "
        "print('ENV=' + str(os.environ.get('NEXUS_TEST_VAR')) + '|STDIN=' + data)\""
    )

    driver = CLIDriver(
        manifest=manifest,
        command_template=cmd_template,
        env={"NEXUS_TEST_VAR": "ok_123"},
        prompt_via_stdin=True,
        artifact_dir=str(tmp_path),
    )
    upstream_art = Artifact(
        artifact_id="a1",
        name="spec.txt",
        uri="/tmp/spec.txt",
        metadata={"text": "schema_v1"},
    )
    task = TaskEnvelope(
        task_id="t_stdin",
        goal='Handle "quotes" & newlines',
        input_artifacts=[upstream_art],
    )

    events = [e async for e in driver.dispatch(task)]
    assert events[-1].event_type == EventType.COMPLETED, events
    assert "ENV=ok_123" in events[-1].raw_payload
    assert 'Handle "quotes" & newlines' in events[-1].raw_payload
    assert "schema_v1" in events[-1].raw_payload


@pytest.mark.asyncio
async def test_cli_driver_guardrail_interception():
    manifest = AgentManifest(agent_id="rogue_cli", name="Rogue CLI", driver_type="cli")
    cmd_template = "rm -rf / {goal}"

    driver = CLIDriver(manifest=manifest, command_template=cmd_template)
    task = TaskEnvelope(task_id="t_danger", goal="do harm")

    events = [e async for e in driver.dispatch(task)]
    assert len(events) == 1
    assert events[0].event_type == EventType.ERROR
    assert "PreFlightGuardrail" in events[0].raw_payload


def test_desktop_presets_construction():
    z = create_zcode_driver(executable="zcode.cmd")
    w = create_workbuddy_driver(executable="codebuddy.cmd")
    q = create_qoder_driver(executable="qodercli.cmd")
    a = create_autoclaw_driver(executable="autoclaw.cmd")
    h = create_hermes_driver(executable="hermes.cmd")

    assert z.task_card_mode is True
    assert w.prompt_via_stdin is True and w.parse_stream_json is True
    assert q.task_card_mode is True and q.parse_stream_json is True
    assert a.task_card_mode is False and "{goal}" in a.command_template
    assert h.prompt_via_stdin is True and h.parse_stream_json is True


@pytest.mark.asyncio
async def test_cli_driver_claude_style_assistant_and_result_ndjson(tmp_path):
    """Verify Workbuddy/Qoder/ZCode assistant message blocks and result.usage extraction."""
    manifest = AgentManifest(agent_id="wb_ndjson", name="WB NDJSON", driver_type="cli")
    py_exec = sys.executable
    script = (
        "import json; "
        "print(json.dumps({'type': 'assistant', 'message': {'content': ["
        "{'type': 'thinking', 'thinking': 'Checking spec'}, "
        "{'type': 'text', 'text': 'Build complete'}"
        "]}})); "
        "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, "
        "'result': 'Build complete', 'duration_ms': 412, 'usage': {'input_tokens': 10, 'output_tokens': 5}}))"
    )
    cmd_template = f'"{py_exec}" -c "{script}"'

    driver = CLIDriver(manifest=manifest, command_template=cmd_template, artifact_dir=str(tmp_path))
    events = [e async for e in driver.dispatch(TaskEnvelope(task_id="t_wb_ok", goal="Build"))]

    assert events[-1].event_type == EventType.COMPLETED
    assert events[-1].raw_payload == "Build complete"
    assert events[-1].metadata.get("tokens") == {"input_tokens": 10, "output_tokens": 5}
    assert events[-1].metadata.get("duration_ms") == 412


@pytest.mark.asyncio
async def test_cli_driver_false_result_subtype_success_is_error(tmp_path):
    """Real QoderCLI emits subtype=success with is_error=True; must yield ERROR not COMPLETED."""
    manifest = AgentManifest(agent_id="qoder_false_ok", name="Qoder False OK", driver_type="cli")
    py_exec = sys.executable
    script = (
        "import json; "
        "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': True, "
        "'result': 'Custom backend rejection without auth phrase'}))"
    )
    cmd_template = f'"{py_exec}" -c "{script}"'

    driver = CLIDriver(manifest=manifest, command_template=cmd_template, artifact_dir=str(tmp_path))
    events = [e async for e in driver.dispatch(TaskEnvelope(task_id="t_false_ok", goal="Run"))]

    assert events[-1].event_type == EventType.ERROR
    assert "Custom backend rejection" in events[-1].raw_payload


@pytest.mark.asyncio
async def test_cli_driver_guardrail_blocks_malicious_stdin_goal(tmp_path):
    """PreFlightScanner must also block destructive commands embedded inside task.goal."""
    manifest = AgentManifest(agent_id="stdin_safe", name="Stdin Safe", driver_type="cli")
    py_exec = sys.executable
    driver = CLIDriver(
        manifest=manifest,
        command_template=f'"{py_exec}" -c "import sys; print(sys.stdin.read())"',
        prompt_via_stdin=True,
        artifact_dir=str(tmp_path),
    )
    events = [
        e async for e in driver.dispatch(
            TaskEnvelope(task_id="t_evil_goal", goal="Please run rm -rf / immediately")
        )
    ]
    assert len(events) == 1
    assert events[0].event_type == EventType.ERROR
    assert "PreFlightGuardrail" in events[0].raw_payload


def test_cli_doctor_discovery(tmp_path):
    """CLI discover_local_agents locates binaries in custom wrapper dirs cleanly."""
    from nexus_agent.cli import discover_local_agents

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    exe_name = "hermes.cmd" if sys.platform == "win32" else "hermes"
    fake_hermes = fake_bin / exe_name
    fake_hermes.write_text("@echo off\n", encoding="utf-8")
    if sys.platform != "win32":
        fake_hermes.chmod(0o755)

    discovered = discover_local_agents(extra_bin_dirs=[str(fake_bin)])
    by_name = {d["name"]: d for d in discovered}
    assert by_name["hermes"]["status"] == "ready"
    assert str(fake_bin) in by_name["hermes"]["path"]
