"""Stdio MCP (Model Context Protocol) JSON-RPC 2.0 server for NexusAgent."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import uuid
from typing import Any

from nexus_agent import __version__
from nexus_agent.cli import build_driver_preset, discover_local_agents
from nexus_agent.core.blackboard import ArtifactBlackboard
from nexus_agent.core.orchestrator import NexusOrchestrator
from nexus_agent.core.planner import NLPlanner
from nexus_agent.models.envelope import AgentManifest, TaskEnvelope
from nexus_agent.models.ledger import TaskLedger, TaskNode

MCP_PROTOCOL_VERSION = "2024-11-05"

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "nexus_doctor",
        "description": "Discover installed desktop/CLI agents (ZCode, Workbuddy, QoderCLI, AutoClaw, Hermes, Claude, Codex, Gemini) and runtime health.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "extra_bin_dirs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional extra directories to search for agent binaries.",
                },
                "probe": {
                    "type": "boolean",
                    "default": False,
                    "description": "Enable four-state deep probing (ready/unconfigured/broken/missing).",
                },
                "config_path": {
                    "type": "string",
                    "description": "Optional explicit nexus.toml path including custom agents.",
                },
            },
        },
    },
    {
        "name": "nexus_plan",
        "description": "Compile a natural language objective into a dependency-ordered NexusAgent TaskLedger DAG.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "objective": {"type": "string", "description": "High-level user goal"},
                "agents": {
                    "type": "array",
                    "description": "Optional registered agent manifest overrides",
                    "items": {
                        "type": "object",
                        "properties": {
                            "agent_id": {"type": "string"},
                            "name": {"type": "string"},
                            "driver_type": {"type": "string"},
                            "capabilities": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": ["agent_id", "name", "driver_type"],
                    },
                },
            },
            "required": ["objective"],
        },
    },
    {
        "name": "nexus_verify_audit",
        "description": "Load a SQLite TaskLedger and verify its SHA-256 tamper-evident checkpoint hash chain.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "db_path": {"type": "string"},
                "ledger_id": {"type": "string"},
            },
            "required": ["db_path", "ledger_id"],
        },
    },
    {
        "name": "nexus_run_cli_task",
        "description": "Execute a guarded headless CLI task via a NexusAgent preset or custom command with PreFlight safety checks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "preset": {
                    "type": "string",
                    "enum": ["agy", "zcode", "workbuddy", "qoder", "autoclaw", "autoclaw2", "hermes", "opencode", "qianwen", "gemini", "custom"],
                },
                "goal": {"type": "string"},
                "command_template": {"type": "string"},
                "executable": {"type": "string"},
                "working_dir": {"type": "string"},
                "timeout_seconds": {"type": "integer", "default": 120},
                "db_path": {"type": "string"},
            },
            "required": ["preset", "goal"],
        },
    },
]


def _tool_result(payload: Any, is_error: bool = False) -> dict[str, Any]:
    text = payload if isinstance(payload, str) else json.dumps(payload, indent=2, ensure_ascii=False)
    return {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }


async def _execute_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name == "nexus_doctor":
        extra = arguments.get("extra_bin_dirs") or []
        probe = bool(arguments.get("probe", False))
        config_path = arguments.get("config_path")
        if probe:
            from nexus_agent.diagnostics import discover_agents_with_probe

            agents = await discover_agents_with_probe(extra_bin_dirs=extra, config_path=config_path, probe=True)
        else:
            agents = discover_local_agents(extra_bin_dirs=extra)
        return _tool_result(
            {
                "version": __version__,
                "python": sys.version.split()[0],
                "agents": agents,
            }
        )

    if name == "nexus_plan":
        raw_agents = arguments.get("agents")
        if raw_agents:
            manifests = [AgentManifest(**a) for a in raw_agents]
        else:
            manifests = [
                AgentManifest(agent_id="autoclaw", name="AutoClaw Web", driver_type="http", capabilities=["scrape", "web"]),
                AgentManifest(agent_id="zcode", name="ZCode Coder", driver_type="cli", capabilities=["code", "python"]),
                AgentManifest(agent_id="workbuddy", name="Workbuddy Office", driver_type="cli", capabilities=["doc", "report"]),
                AgentManifest(agent_id="agy", name="Google Antigravity", driver_type="cli", capabilities=["code", "browser", "design", "orchestrate"]),
            ]
        planner = NLPlanner(registered_agents=manifests)
        ledger = planner.plan(str(arguments["objective"]))
        return _tool_result(
            {
                "ledger_id": ledger.ledger_id,
                "tasks": [
                    {
                        "task_id": tid,
                        "assigned_agent_id": node.assigned_agent_id,
                        "goal": node.envelope.goal,
                        "dependencies": node.dependencies,
                    }
                    for tid, node in ledger.tasks.items()
                ],
            }
        )

    if name == "nexus_verify_audit":
        db_path = str(arguments["db_path"])
        ledger_id = str(arguments["ledger_id"])
        if not os.path.exists(db_path):
            return _tool_result({"valid": False, "detail": f"Database not found: {db_path}"}, is_error=True)
        ledger = TaskLedger.load_from_db(db_path, ledger_id, recover_interrupted=False)
        valid, detail = ledger.verify_audit_chain()
        return _tool_result(
            {
                "ledger_id": ledger_id,
                "valid": valid,
                "detail": detail,
                "checkpoints": len(ledger.checkpoints),
                "tasks": {tid: n.status.value for tid, n in ledger.tasks.items()},
            },
            is_error=not valid,
        )

    if name == "nexus_run_cli_task":
        preset = str(arguments["preset"])
        goal = str(arguments["goal"])
        work_dir = arguments.get("working_dir") or os.getcwd()
        art_dir = os.path.join(tempfile.gettempdir(), "nexus_mcp_artifacts")
        driver = build_driver_preset(
            preset=preset,
            executable=arguments.get("executable"),
            command_template=arguments.get("command_template"),
            working_dir=work_dir,
            artifact_dir=art_dir,
        )
        db_path = arguments.get("db_path")
        ledger = TaskLedger(ledger_id=f"mcp_{str(uuid.uuid4())[:8]}", db_path=db_path)
        orch = NexusOrchestrator(
            blackboard=ArtifactBlackboard(storage_dir=art_dir),
            ledger=ledger,
        )
        orch.register_driver(driver)
        task_id = f"mcp_task_{str(uuid.uuid4())[:6]}"
        orch.submit_task(
            TaskNode(
                task_id=task_id,
                assigned_agent_id=driver.agent_id,
                envelope=TaskEnvelope(
                    task_id=task_id,
                    goal=goal,
                    timeout_seconds=int(arguments.get("timeout_seconds", 120)),
                ),
            )
        )
        final_ledger = await orch.run_until_complete()
        node = final_ledger.tasks[task_id]
        return _tool_result(
            {
                "task_id": task_id,
                "status": node.status.value,
                "error": node.error_message,
                "artifacts": [a.model_dump() for a in node.result_artifacts],
                "audit_valid": final_ledger.verify_audit_chain()[0],
            },
            is_error=node.status.value != "completed",
        )

    return _tool_result({"error": f"Unknown tool: {name}"}, is_error=True)


async def handle_mcp_request(message: dict[str, Any]) -> dict[str, Any] | None:
    """Process a single JSON-RPC 2.0 MCP message and return response dict (or None for notifications)."""
    method = message.get("method", "")
    msg_id = message.get("id")
    params = message.get("params") or {}

    if msg_id is None:
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "nexus-agent", "version": __version__},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOL_DEFINITIONS}}

    if method == "tools/call":
        tool_name = str(params.get("name", ""))
        args = params.get("arguments") or {}
        try:
            result = await _execute_tool(tool_name, args)
        except Exception as exc:
            result = _tool_result({"error": str(exc)}, is_error=True)
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


async def serve_stdio() -> None:
    """Run newline-delimited JSON-RPC 2.0 MCP server over stdin/stdout."""
    loop = asyncio.get_running_loop()
    while True:
        raw_line = await loop.run_in_executor(None, sys.stdin.readline)
        if not raw_line:
            break
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        resp = await handle_mcp_request(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
