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
from nexus_agent.cli import build_driver_preset
from nexus_agent.core.blackboard import ArtifactBlackboard
from nexus_agent.core.orchestrator import NexusOrchestrator
from nexus_agent.core.planner import NLPlanner
from nexus_agent.mcp_jobs import MCPJob, _MCPJobRegistry
from nexus_agent.models.envelope import AgentManifest, TaskEnvelope
from nexus_agent.models.ledger import TaskLedger, TaskNode, TaskStatus
from nexus_agent.sandbox.worktree import GitWorktreeSandbox

MCP_PROTOCOL_VERSION = "2024-11-05"

_BUILTIN_PRESETS = (
    "agy",
    "zcode",
    "workbuddy",
    "qoder",
    "autoclaw",
    "autoclaw2",
    "hermes",
    "opencode",
    "qianwen",
    "gemini",
    "claude",
    "codex",
    "custom",
)

_TASK_ARGUMENT_PROPERTIES: dict[str, Any] = {
    "preset": {
        "type": "string",
        "description": (
            "Agent preset or custom agent name from nexus.toml. Built-ins: "
            + ", ".join(_BUILTIN_PRESETS)
        ),
    },
    "goal": {"type": "string"},
    "command_template": {"type": "string"},
    "executable": {"type": "string"},
    "working_dir": {"type": "string"},
    "timeout_seconds": {"type": "integer", "default": 120},
    "db_path": {"type": "string"},
    "use_worktree": {"type": "boolean", "default": False},
    "gate_commands": {"type": "array", "items": {"type": "string"}, "default": []},
    "fallback_preset": {"type": "string"},
    "model": {"type": "string"},
    "config_path": {"type": "string"},
    "requires_approval": {"type": "boolean", "default": False},
}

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
            "properties": dict(_TASK_ARGUMENT_PROPERTIES),
            "required": ["preset", "goal"],
        },
    },
    {
        "name": "nexus_submit_task",
        "description": "Submit a guarded CLI task to run asynchronously in the background and return a job_id immediately.",
        "inputSchema": {
            "type": "object",
            "properties": dict(_TASK_ARGUMENT_PROPERTIES),
            "required": ["preset", "goal"],
        },
    },
    {
        "name": "nexus_task_status",
        "description": "Poll a background MCP job or SQLite ledger for status, recent events, artifacts, merge gate, and audit validity.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "db_path": {"type": "string"},
                "ledger_id": {"type": "string"},
                "tail_events": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "nexus_approve_task",
        "description": "Approve or reject a background task paused at WAITING_APPROVAL and let it continue.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "db_path": {"type": "string"},
                "ledger_id": {"type": "string"},
                "task_id": {"type": "string"},
                "approved": {"type": "boolean", "default": True},
                "comment": {"type": "string", "default": ""},
            },
        },
    },
    {
        "name": "nexus_run_workflow",
        "description": "Execute a declarative DAG or Arena workflow from a TOML/JSON path or inline specification.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workflow_path": {"type": "string"},
                "workflow": {"type": "object", "description": "Inline WorkflowSpec dictionary"},
                "working_dir": {"type": "string"},
                "db_path": {"type": "string"},
                "config_path": {"type": "string"},
            },
        },
    },
]

_JOBS = _MCPJobRegistry()


def _tool_result(payload: Any, is_error: bool = False) -> dict[str, Any]:
    text = payload if isinstance(payload, str) else json.dumps(payload, indent=2, ensure_ascii=False)
    return {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }


def _prepare_task_execution(
    arguments: dict[str, Any],
    event_listener: Any = None,
) -> tuple[NexusOrchestrator, TaskNode, TaskLedger, dict[str, Any]]:
    """Build driver, sandbox, ledger, and task node shared by sync and async MCP task tools."""
    preset = str(arguments["preset"])
    goal = str(arguments["goal"])
    work_dir = str(arguments.get("working_dir") or os.getcwd())
    art_dir = os.path.join(tempfile.gettempdir(), "nexus_mcp_artifacts")
    config_path = arguments.get("config_path")

    fallback_preset = arguments.get("fallback_preset")
    fallback_driver = (
        build_driver_preset(
            preset=str(fallback_preset),
            agent_id=f"{fallback_preset}_fallback",
            working_dir=work_dir,
            artifact_dir=art_dir,
            config_path=config_path,
        )
        if fallback_preset
        else None
    )
    driver = build_driver_preset(
        preset=preset,
        executable=arguments.get("executable"),
        command_template=arguments.get("command_template"),
        working_dir=work_dir,
        artifact_dir=art_dir,
        fallback_driver=fallback_driver,
        config_path=config_path,
        model=arguments.get("model"),
    )

    use_worktree = bool(arguments.get("use_worktree", False))
    gate_commands = list(arguments.get("gate_commands") or [])
    requires_approval = bool(arguments.get("requires_approval", False))
    db_path = arguments.get("db_path")
    ledger = TaskLedger(ledger_id=f"mcp_{str(uuid.uuid4())[:8]}", db_path=db_path)
    sandbox = GitWorktreeSandbox(repo_dir=work_dir) if use_worktree else None

    merge_gate_holder: dict[str, Any] = {}

    def _listener(event: Any) -> None:
        gate = event.metadata.get("merge_gate")
        if isinstance(gate, dict):
            merge_gate_holder.update({"merge_gate": gate})
        if event_listener is not None:
            event_listener(event)

    orch = NexusOrchestrator(
        blackboard=ArtifactBlackboard(storage_dir=art_dir),
        ledger=ledger,
        event_listener=_listener,
        worktree_sandbox=sandbox,
    )
    orch.register_driver(driver)
    task_id = f"mcp_task_{str(uuid.uuid4())[:6]}"
    node = TaskNode(
        task_id=task_id,
        assigned_agent_id=driver.agent_id,
        envelope=TaskEnvelope(
            task_id=task_id,
            goal=goal,
            timeout_seconds=int(arguments.get("timeout_seconds", 120)),
            parameters={"working_dir": work_dir},
        ),
        requires_approval=requires_approval,
        approval_prompt=f"Approve execution of '{preset}' on goal: {goal}" if requires_approval else None,
        use_worktree=use_worktree,
        gate_commands=gate_commands,
    )
    orch.submit_task(node)
    return orch, node, ledger, merge_gate_holder


def _finalize_job(job: Any) -> None:
    """Synchronize job status/artifacts/audit validity from its ledger."""
    try:
        final_ledger = job.orchestrator.ledger
        node = final_ledger.tasks.get(job.task_id)
        audit_valid, _ = final_ledger.verify_audit_chain()
        job.audit_valid = audit_valid
        if final_ledger.has_waiting_approvals():
            job.status = "waiting_approval"
            job.error = None
        elif node is not None:
            job.status = node.status.value
            job.error = node.error_message
        else:
            job.status = "completed" if final_ledger.is_finished() else "failed"
    except Exception as exc:
        job.status = "failed"
        job.error = str(exc)
        job.audit_valid = False


async def _run_job(job: Any) -> None:
    """Background coroutine executing a submitted MCP job with exception capture."""
    job.status = "running"
    try:
        await job.orchestrator.run_until_complete()
        _finalize_job(job)
    except asyncio.CancelledError:
        job.status = "cancelled"
        raise
    except Exception as exc:
        job.status = "failed"
        job.error = str(exc)
        job.audit_valid = False


async def _job_status_payload(job: Any, tail_events: int = 20) -> dict[str, Any]:
    ledger = job.orchestrator.ledger if job.orchestrator is not None else None
    node = ledger.tasks.get(job.task_id) if ledger is not None else None
    artifacts = [a.model_dump() for a in node.result_artifacts] if node is not None else []
    return {
        "job_id": job.job_id,
        "ledger_id": job.ledger_id,
        "task_id": job.task_id,
        "status": job.status,
        "recent_events": list(job.events)[-max(0, tail_events):],
        "artifacts": artifacts,
        "merge_gate": job.merge_gate,
        "error": job.error,
        "audit_valid": job.audit_valid,
    }


async def _execute_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name == "nexus_doctor":
        from nexus_agent.diagnostics import discover_agents_with_probe

        extra = arguments.get("extra_bin_dirs") or []
        probe = bool(arguments.get("probe", False))
        config_path = arguments.get("config_path")
        agents = await discover_agents_with_probe(
            extra_bin_dirs=extra,
            config_path=config_path,
            probe=probe,
        )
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
        orch, node, _ledger, gate_holder = _prepare_task_execution(arguments)
        final_ledger = await orch.run_until_complete()
        task_node = final_ledger.tasks[node.task_id]
        audit_valid, _ = final_ledger.verify_audit_chain()
        payload = {
            "ledger_id": final_ledger.ledger_id,
            "task_id": node.task_id,
            "status": task_node.status.value,
            "error": task_node.error_message,
            "artifacts": [a.model_dump() for a in task_node.result_artifacts],
            "audit_valid": audit_valid,
            "merge_gate": gate_holder.get("merge_gate"),
        }
        return _tool_result(
            payload,
            is_error=task_node.status.value not in ("completed", "waiting_approval"),
        )

    if name == "nexus_submit_task":
        job_id = f"job_{uuid.uuid4().hex[:10]}"
        pending_job = MCPJob(
            job_id=job_id,
            ledger_id="",
            task_id="",
            db_path=arguments.get("db_path"),
            driver_params=dict(arguments),
        )
        orch, node, ledger, _holder = _prepare_task_execution(
            arguments, event_listener=pending_job.append_event
        )
        pending_job.ledger_id = ledger.ledger_id
        pending_job.task_id = node.task_id
        pending_job.orchestrator = orch
        _JOBS.register(pending_job)
        pending_job.asyncio_task = asyncio.create_task(
            _run_job(pending_job), name=f"nexus_mcp_{job_id}"
        )
        return _tool_result(
            {
                "job_id": job_id,
                "ledger_id": ledger.ledger_id,
                "task_id": node.task_id,
                "status": "submitted",
            }
        )

    if name == "nexus_task_status":
        job = _JOBS.get(str(arguments["job_id"])) if arguments.get("job_id") else None
        db_path = arguments.get("db_path")
        ledger_id = arguments.get("ledger_id")
        if job is None and db_path and ledger_id:
            job = _JOBS.find_by_ledger(str(db_path), str(ledger_id))
        tail = int(arguments.get("tail_events", 20))
        if job is not None:
            return _tool_result(await _job_status_payload(job, tail_events=tail))
        if db_path and ledger_id and os.path.exists(str(db_path)):
            ledger = TaskLedger.load_from_db(str(db_path), str(ledger_id), recover_interrupted=False)
            valid, _detail = ledger.verify_audit_chain()
            if ledger.has_waiting_approvals():
                status = "waiting_approval"
            elif ledger.is_finished() and all(n.status == TaskStatus.COMPLETED for n in ledger.tasks.values()):
                status = "completed"
            else:
                status = "failed"
            return _tool_result(
                {
                    "job_id": None,
                    "ledger_id": str(ledger_id),
                    "status": status,
                    "recent_events": [],
                    "artifacts": [a.model_dump() for n in ledger.tasks.values() for a in n.result_artifacts],
                    "merge_gate": None,
                    "error": next((n.error_message for n in ledger.tasks.values() if n.error_message), None),
                    "audit_valid": valid,
                }
            )
        return _tool_result({"error": "Job not found; provide job_id or db_path + ledger_id"}, is_error=True)

    if name == "nexus_approve_task":
        job = _JOBS.get(str(arguments["job_id"])) if arguments.get("job_id") else None
        db_path = arguments.get("db_path")
        ledger_id = arguments.get("ledger_id")
        if job is None and db_path and ledger_id:
            job = _JOBS.find_by_ledger(str(db_path), str(ledger_id))
        approved = bool(arguments.get("approved", True))
        comment = str(arguments.get("comment", ""))
        if job is None:
            if not (db_path and ledger_id):
                return _tool_result({"error": "Job not found"}, is_error=True)
            ledger = TaskLedger.load_from_db(str(db_path), str(ledger_id), recover_interrupted=False)
            target_id = str(arguments.get("task_id") or next(iter(ledger.tasks), ""))
            if not target_id or target_id not in ledger.tasks:
                return _tool_result({"error": f"Task '{target_id}' not found in ledger '{ledger_id}'"}, is_error=True)
            ledger.resume_task(target_id, approved=approved, comment=comment)
            return _tool_result({"ledger_id": str(ledger_id), "task_id": target_id, "status": ledger.tasks[target_id].status.value})
        target_id = str(arguments.get("task_id") or job.task_id)
        job.orchestrator.approve_and_resume(target_id, approved=approved, comment=comment)
        if not approved:
            _finalize_job(job)
        else:
            job.status = "running"
            existing = job.asyncio_task
            if existing is None or existing.done():
                async def _resume_job() -> None:
                    try:
                        await job.orchestrator.run_until_complete()
                        _finalize_job(job)
                    except asyncio.CancelledError:
                        job.status = "cancelled"
                        raise
                    except Exception as exc:
                        job.status = "failed"
                        job.error = str(exc)
                        job.audit_valid = False

                job.asyncio_task = asyncio.create_task(_resume_job(), name=f"nexus_mcp_resume_{job.job_id}")
        return _tool_result(await _job_status_payload(job))

    if name == "nexus_run_workflow":
        from nexus_agent.workflow import (
            WorkflowSpec,
            execute_workflow,
            load_workflow_spec,
            validate_workflow_spec,
        )

        workflow_path = arguments.get("workflow_path")
        if workflow_path:
            spec = load_workflow_spec(str(workflow_path))
        elif isinstance(arguments.get("workflow"), dict):
            spec = WorkflowSpec(**arguments["workflow"])
        else:
            return _tool_result({"error": "Either 'workflow_path' or 'workflow' is required"}, is_error=True)
        config_path = arguments.get("config_path")
        work_dir = arguments.get("working_dir")
        errors = validate_workflow_spec(spec, config_path=config_path, working_dir=work_dir)
        if errors:
            return _tool_result({"error": "Invalid workflow specification", "details": errors}, is_error=True)
        summary = await execute_workflow(
            spec,
            working_dir=work_dir,
            db_path=arguments.get("db_path"),
            config_path=config_path,
        )
        return _tool_result(summary, is_error=summary["status"] not in ("completed", "waiting_approval"))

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
