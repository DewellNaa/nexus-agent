"""Tests for MCP stdio JSON-RPC server and nexus-agent run/resume CLI commands."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from nexus_agent.mcp_server import handle_mcp_request
from nexus_agent.models.ledger import TaskLedger, TaskStatus


@pytest.mark.asyncio
async def test_mcp_server_protocol_and_tools(tmp_path):
    init_resp = await handle_mcp_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init_resp is not None
    assert init_resp["result"]["serverInfo"]["name"] == "nexus-agent"

    # Notifications (no id) must return None
    notif_resp = await handle_mcp_request({"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert notif_resp is None

    list_resp = await handle_mcp_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert list_resp is not None
    tool_names = {t["name"] for t in list_resp["result"]["tools"]}
    assert {"nexus_doctor", "nexus_plan", "nexus_verify_audit", "nexus_run_cli_task"} <= tool_names

    plan_resp = await handle_mcp_request(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "nexus_plan", "arguments": {"objective": "scrape docs and generate python SDK"}},
        }
    )
    assert plan_resp is not None
    assert plan_resp["result"]["isError"] is False
    plan_data = json.loads(plan_resp["result"]["content"][0]["text"])
    assert len(plan_data["tasks"]) >= 2

    db_file = str(tmp_path / "mcp_run.db")
    py_exec = sys.executable
    run_resp = await handle_mcp_request(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "nexus_run_cli_task",
                "arguments": {
                    "preset": "custom",
                    "goal": "Compute answer",
                    "command_template": f'"{py_exec}" -c "print(\'MCP_RUN_OK\')"',
                    "db_path": db_file,
                },
            },
        }
    )
    assert run_resp is not None
    assert run_resp["result"]["isError"] is False
    run_payload = json.loads(run_resp["result"]["content"][0]["text"])
    assert run_payload["status"] == "completed"
    assert run_payload["audit_valid"] is True

    unknown_resp = await handle_mcp_request({"jsonrpc": "2.0", "id": 5, "method": "unknown/method"})
    assert unknown_resp is not None
    assert unknown_resp["error"]["code"] == -32601


def test_cli_run_with_approval_and_resume(tmp_path):
    db_file = str(tmp_path / "cli_hitl.db")
    art_dir = str(tmp_path / "cli_arts")
    py_exec = sys.executable
    cmd = f'"{py_exec}" -c "print(\'CLI_EXECUTED_OK\')"'

    # 1. Start with --require-approval -> pauses cleanly with exit code 2
    p1 = subprocess.run(
        [
            sys.executable,
            "-m",
            "nexus_agent.cli",
            "run",
            "Deploy service",
            "--agent",
            "custom",
            "--cmd",
            cmd,
            "--db",
            db_file,
            "--ledger-id",
            "cli_sess",
            "--artifact-dir",
            art_dir,
            "--require-approval",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p1.returncode == 2
    assert "PAUSED" in p1.stdout

    # 2. Approve and resume -> completes with exit code 0
    p2 = subprocess.run(
        [
            sys.executable,
            "-m",
            "nexus_agent.cli",
            "resume",
            "--db",
            db_file,
            "--ledger-id",
            "cli_sess",
            "--approve",
            "task_1",
            "--comment",
            "Approved via CLI",
            "--agent",
            "custom",
            "--cmd",
            cmd,
            "--artifact-dir",
            art_dir,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p2.returncode == 0
    assert "CLI_EXECUTED_OK" in p2.stdout

    ledger = TaskLedger.load_from_db(db_file, "cli_sess")
    assert ledger.tasks["task_1"].status == TaskStatus.COMPLETED
    assert ledger.verify_audit_chain()[0] is True


def test_mcp_stdio_subprocess_from_neutral_cwd(tmp_path):
    """Verify `python -m nexus_agent.cli mcp` speaks clean stdio JSON-RPC from outside the repo."""
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "nexus_doctor", "arguments": {}},
        },
    ]
    payload = "\n".join(json.dumps(item) for item in requests) + "\n"

    proc = subprocess.run(
        [sys.executable, "-m", "nexus_agent.cli", "mcp"],
        cwd=str(tmp_path),
        input=payload,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0
    assert proc.stderr == ""

    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 3

    init_resp, list_resp, doc_resp = (json.loads(line) for line in lines)
    assert init_resp["result"]["serverInfo"]["name"] == "nexus-agent"
    assert init_resp["result"]["protocolVersion"] == "2024-11-05"

    tool_names = {tool["name"] for tool in list_resp["result"]["tools"]}
    assert {"nexus_doctor", "nexus_plan", "nexus_verify_audit", "nexus_run_cli_task"} <= tool_names

    assert doc_resp["result"]["isError"] is False
    doctor_data = json.loads(doc_resp["result"]["content"][0]["text"])
    assert "agents" in doctor_data
    assert isinstance(doctor_data["agents"], list)
