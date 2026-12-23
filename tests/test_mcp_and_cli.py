"""Tests for MCP stdio JSON-RPC server and nexus-agent run/resume CLI commands."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time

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


async def _call_tool(name: str, arguments: dict) -> dict:
    resp = await handle_mcp_request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )
    assert resp is not None
    return resp["result"]


def _payload(result: dict) -> dict:
    return json.loads(result["content"][0]["text"])


async def _poll_job(job_id: str, wanted: tuple[str, ...], timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = _payload(await _call_tool("nexus_task_status", {"job_id": job_id, "tail_events": 5}))
        if status["status"] in wanted:
            return status
        await asyncio.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not reach {wanted} within {timeout}s")


@pytest.mark.asyncio
async def test_mcp_tools_list_contains_all_eight_tools():
    resp = await handle_mcp_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert resp is not None
    names = {tool["name"] for tool in resp["result"]["tools"]}
    assert names == {
        "nexus_doctor",
        "nexus_plan",
        "nexus_verify_audit",
        "nexus_run_cli_task",
        "nexus_submit_task",
        "nexus_task_status",
        "nexus_approve_task",
        "nexus_run_workflow",
    }


def _init_git_repo(repo) -> None:
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@local.dev"], cwd=repo, check=True)
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


@pytest.mark.asyncio
async def test_mcp_run_cli_task_with_worktree_and_gate(tmp_path):
    repo = tmp_path / "mcp_repo"
    repo.mkdir()
    _init_git_repo(repo)

    py_exec = sys.executable
    cmd = f'"{py_exec}" -c "from pathlib import Path; Path(\'mcp_feature.txt\').write_text(\'ok\')"'
    gate = f'"{py_exec}" -c "from pathlib import Path; assert Path(\'mcp_feature.txt\').read_text() == \'ok\'"'
    result = await _call_tool(
        "nexus_run_cli_task",
        {
            "preset": "custom",
            "goal": "Create isolated feature file",
            "command_template": cmd,
            "working_dir": str(repo),
            "use_worktree": True,
            "gate_commands": [gate],
        },
    )
    assert result["isError"] is False
    data = _payload(result)
    assert data["status"] == "completed"
    assert data["audit_valid"] is True
    assert data["merge_gate"]["merged"] is True
    assert data["merge_gate"]["gate_passed"] is True
    assert data["merge_gate"]["diff_stat"]
    assert (repo / "mcp_feature.txt").read_text(encoding="utf-8") == "ok"


@pytest.mark.asyncio
async def test_mcp_submit_task_and_poll_until_completed():
    py_exec = sys.executable
    submitted = _payload(
        await _call_tool(
            "nexus_submit_task",
            {
                "preset": "custom",
                "goal": "Async background job",
                "command_template": f'"{py_exec}" -c "print(\'ASYNC_JOB_OK\')"',
            },
        )
    )
    assert submitted["status"] == "submitted"
    assert submitted["job_id"].startswith("job_")
    final = await _poll_job(submitted["job_id"], ("completed", "failed"))
    assert final["status"] == "completed"
    assert final["audit_valid"] is True
    assert final["recent_events"]
    assert any("ASYNC_JOB_OK" in e["payload"] for e in final["recent_events"])


@pytest.mark.asyncio
async def test_mcp_submit_task_hitl_then_approve():
    py_exec = sys.executable
    submitted = _payload(
        await _call_tool(
            "nexus_submit_task",
            {
                "preset": "custom",
                "goal": "Approval-gated async job",
                "command_template": f'"{py_exec}" -c "print(\'APPROVED_JOB_OK\')"',
                "requires_approval": True,
            },
        )
    )
    waiting = await _poll_job(submitted["job_id"], ("waiting_approval", "completed", "failed"))
    assert waiting["status"] == "waiting_approval"

    approved = _payload(
        await _call_tool(
            "nexus_approve_task",
            {"job_id": submitted["job_id"], "approved": True, "comment": "sign-off"},
        )
    )
    assert approved["status"] in ("running", "completed")

    final = await _poll_job(submitted["job_id"], ("completed", "failed"))
    assert final["status"] == "completed"
    assert final["audit_valid"] is True
    assert any("APPROVED_JOB_OK" in e["payload"] for e in final["recent_events"])


@pytest.mark.asyncio
async def test_mcp_run_workflow_inline_two_step_dag():
    py_exec = sys.executable
    result = await _call_tool(
        "nexus_run_workflow",
        {
            "workflow": {
                "name": "inline_mcp_dag",
                "mode": "dag",
                "tasks": [
                    {
                        "id": "step1",
                        "agent": "custom",
                        "goal": "First step",
                        "command_template": f'"{py_exec}" -c "print(\'MCP_STEP1_OK\')"',
                    },
                    {
                        "id": "step2",
                        "agent": "custom",
                        "goal": "Second step",
                        "depends_on": ["step1"],
                        "command_template": f'"{py_exec}" -c "print(\'MCP_STEP2_OK\')"',
                    },
                ],
            }
        },
    )
    assert result["isError"] is False
    data = _payload(result)
    assert data["status"] == "completed"
    assert data["audit_valid"] is True
    assert set(data["tasks"]) == {"step1", "step2"}


@pytest.mark.asyncio
async def test_mcp_doctor_includes_config_agents_without_probe(tmp_path):
    cfg = tmp_path / "custom_agents.toml"
    cfg.write_text(
        '[agents.mcp_cfg_agent]\nlabel = "MCP Config Agent"\ncommand_template = "{exe} --ok"\n',
        encoding="utf-8",
    )
    result = await _call_tool("nexus_doctor", {"probe": False, "config_path": str(cfg)})
    assert result["isError"] is False
    data = _payload(result)
    assert any(agent["name"] == "mcp_cfg_agent" for agent in data["agents"])
