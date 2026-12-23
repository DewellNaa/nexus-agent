"""NexusAgent command-line interface."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import inspect
import json
import os
import shutil
import sqlite3
import sys
import uuid

from nexus_agent import __version__
from nexus_agent.config import load_nexus_config
from nexus_agent.core.blackboard import ArtifactBlackboard
from nexus_agent.core.orchestrator import NexusOrchestrator
from nexus_agent.core.planner import NLPlanner
from nexus_agent.drivers.base import BaseAgentDriver
from nexus_agent.drivers.cli_driver import CLIDriver
from nexus_agent.drivers.presets import (
    create_agy_driver,
    create_autoclaw2_driver,
    create_autoclaw_driver,
    create_claude_driver,
    create_codex_driver,
    create_driver_from_config,
    create_gemini_driver,
    create_hermes_driver,
    create_opencode_driver,
    create_qianwen_driver,
    create_qoder_driver,
    create_workbuddy_driver,
    create_zcode_driver,
)
from nexus_agent.models.envelope import AgentEvent, AgentManifest, TaskEnvelope
from nexus_agent.models.ledger import TaskLedger, TaskNode, TaskStatus
from nexus_agent.sandbox.worktree import GitWorktreeSandbox

KNOWN_CLI_PROBES: tuple[tuple[str, str], ...] = (
    ("agy", "Google Antigravity CLI (agy)"),
    ("zcode", "Zhipu ZCode CLI"),
    ("codebuddy", "Tencent Workbuddy / CodeBuddy CLI"),
    ("qodercli", "Alibaba QoderCLI"),
    ("autoclaw", "Zhipu AutoClaw / OpenClaw"),
    ("autoclaw2", "AutoClaw2 (Office Bridge)"),
    ("hermes", "Hermes Agent CLI"),
    ("opencode", "OpenCode CLI"),
    ("qianwen", "Alibaba QianWen CLI"),
    ("claude", "Anthropic Claude Code"),
    ("codex", "OpenAI Codex CLI"),
    ("gemini", "Google Gemini CLI"),
)


def discover_local_agents(extra_bin_dirs: list[str] | None = None) -> list[dict[str, str]]:
    """Discover installed local agent CLIs on PATH and common desktop wrapper directories."""
    search_dirs: list[str] = list(extra_bin_dirs or [])
    gemini_home_bin = os.path.join(os.path.expanduser("~"), ".gemini", "bin")
    if os.path.isdir(gemini_home_bin):
        search_dirs.append(gemini_home_bin)
    hermes_home_bin = os.path.join(os.path.expanduser("~"), ".hermes", "bin")
    if os.path.isdir(hermes_home_bin):
        search_dirs.append(hermes_home_bin)

    path_env = os.environ.get("PATH", "")
    if search_dirs:
        path_env = os.pathsep.join([*search_dirs, path_env])

    results: list[dict[str, str]] = []
    for exe_name, label in KNOWN_CLI_PROBES:
        found = shutil.which(exe_name, path=path_env)
        results.append(
            {
                "name": exe_name,
                "label": label,
                "status": "ready" if found else "missing",
                "path": found or "",
            }
        )
    return results


def build_driver_preset(
    preset: str,
    agent_id: str | None = None,
    executable: str | None = None,
    command_template: str | None = None,
    working_dir: str | None = None,
    artifact_dir: str | None = None,
    fallback_driver: BaseAgentDriver | None = None,
    config_path: str | None = None,
    model: str | None = None,
) -> CLIDriver:
    """Construct a configured CLIDriver from nexus.toml, a built-in preset, or a custom template."""
    target_id = agent_id or preset
    config = load_nexus_config(working_dir=working_dir or os.getcwd(), config_path=config_path)

    factories = {
        "agy": create_agy_driver,
        "zcode": create_zcode_driver,
        "workbuddy": create_workbuddy_driver,
        "qoder": create_qoder_driver,
        "autoclaw": create_autoclaw_driver,
        "autoclaw2": create_autoclaw2_driver,
        "hermes": create_hermes_driver,
        "opencode": create_opencode_driver,
        "qianwen": create_qianwen_driver,
        "gemini": create_gemini_driver,
        "claude": create_claude_driver,
        "codex": create_codex_driver,
    }

    if preset in config.agents:
        cfg = config.agents[preset]
        if cfg.command_template:
            driver = create_driver_from_config(
                agent_id=target_id,
                cfg=cfg,
                working_dir=working_dir,
                executable=executable,
                fallback_driver=fallback_driver,
            )
            driver.artifact_dir = artifact_dir
            return driver
        if preset in factories:
            factory = factories[preset]
            resolved_model = model or cfg.model
            kwargs: dict[str, object] = {
                "agent_id": target_id,
                "executable": executable or cfg.executable,
                "working_dir": working_dir,
                "fallback_driver": fallback_driver,
            }
            if resolved_model and "model" in inspect.signature(factory).parameters:
                kwargs["model"] = resolved_model
            driver = factory(**kwargs)
            if cfg.label:
                driver.manifest.name = cfg.label
            if cfg.capabilities is not None:
                driver.manifest.capabilities = list(cfg.capabilities)
            if cfg.env:
                driver.env = {**driver.env, **cfg.env}
            driver.artifact_dir = artifact_dir
            return driver
        raise ValueError(f"Custom agent '{preset}' requires 'command_template' in nexus.toml")

    if preset in factories:
        factory = factories[preset]
        kwargs = {
            "agent_id": target_id,
            "executable": executable,
            "working_dir": working_dir,
            "fallback_driver": fallback_driver,
        }
        if model and "model" in inspect.signature(factory).parameters:
            kwargs["model"] = model
        driver = factory(**kwargs)
        driver.artifact_dir = artifact_dir
        return driver

    if preset == "custom":
        if not command_template:
            raise ValueError("'command_template' is required when preset='custom'")
        return CLIDriver(
            manifest=AgentManifest(agent_id=target_id, name="Custom CLI", driver_type="cli"),
            command_template=command_template,
            working_dir=working_dir,
            fallback_driver=fallback_driver,
            artifact_dir=artifact_dir,
        )

    available = ", ".join(sorted([*factories, "custom", *config.agents.keys()]))
    raise ValueError(f"Unsupported agent preset: '{preset}'. Available presets: {available}")


def _print_event(event: AgentEvent) -> None:
    print(f"[{event.task_id}][{event.event_type.value}] {event.raw_payload}")


async def _cmd_run(args: argparse.Namespace) -> int:
    fallback = (
        build_driver_preset(
            preset=args.fallback,
            agent_id=f"{args.fallback}_fallback",
            working_dir=args.working_dir,
            artifact_dir=args.artifact_dir,
            config_path=args.config,
        )
        if args.fallback
        else None
    )
    driver = build_driver_preset(
        preset=args.agent,
        agent_id=args.agent,
        executable=args.exe,
        command_template=args.cmd,
        working_dir=args.working_dir,
        artifact_dir=args.artifact_dir,
        fallback_driver=fallback,
        config_path=args.config,
        model=args.model,
    )

    sandbox = GitWorktreeSandbox(repo_dir=args.working_dir) if args.worktree else None
    ledger_id = args.ledger_id or f"run_{str(uuid.uuid4())[:8]}"
    ledger = TaskLedger(ledger_id=ledger_id, db_path=args.db)
    orch = NexusOrchestrator(
        blackboard=ArtifactBlackboard(storage_dir=args.artifact_dir),
        ledger=ledger,
        event_listener=_print_event,
        worktree_sandbox=sandbox,
    )
    orch.register_driver(driver)

    task_id = "task_1"
    orch.submit_task(
        TaskNode(
            task_id=task_id,
            assigned_agent_id=driver.agent_id,
            envelope=TaskEnvelope(
                task_id=task_id,
                goal=args.objective,
                timeout_seconds=args.timeout,
            ),
            max_retries=args.retries,
            requires_approval=args.require_approval,
            approval_prompt=f"Approve execution of '{args.agent}' on goal: {args.objective}" if args.require_approval else None,
            use_worktree=args.worktree,
            gate_commands=args.gate or [],
        )
    )

    final_ledger = await orch.run_until_complete()
    valid_chain, audit_detail = final_ledger.verify_audit_chain()
    print(f"\nLedger ID: {final_ledger.ledger_id}")
    print(f"Audit Chain: {'OK' if valid_chain else 'FAILED'} ({audit_detail})")

    if final_ledger.has_waiting_approvals():
        print("Status: PAUSED waiting for human approval.")
        if args.db:
            print(f"Resume with: nexus-agent resume --db {args.db} --ledger-id {final_ledger.ledger_id} --approve {task_id}")
        return 2

    node = final_ledger.tasks[task_id]
    print(f"Final Task Status: {node.status.value}")
    if node.error_message:
        print(f"Error: {node.error_message}")
    return 0 if node.status == TaskStatus.COMPLETED else 1


async def _cmd_resume(args: argparse.Namespace) -> int:
    ledger = TaskLedger.load_from_db(args.db, args.ledger_id)
    valid_chain, audit_detail = ledger.verify_audit_chain()
    print(f"Loaded Ledger: {ledger.ledger_id} ({len(ledger.tasks)} tasks)")
    print(f"Audit Chain: {'OK' if valid_chain else 'FAILED'} ({audit_detail})")
    if not valid_chain:
        return 1

    if args.approve:
        ledger.resume_task(args.approve, approved=True, comment=args.comment)
        print(f"Approved task: {args.approve}")
    elif args.reject:
        ledger.resume_task(args.reject, approved=False, comment=args.comment)
        print(f"Rejected task: {args.reject}")

    if args.verify_only or ledger.is_finished():
        for tid, node in ledger.tasks.items():
            print(f"  - {tid} [{node.assigned_agent_id}]: {node.status.value}")
        if args.verify_only:
            return 0
        return 0 if all(t.status == TaskStatus.COMPLETED for t in ledger.tasks.values()) else 1

    driver = build_driver_preset(
        preset=args.agent,
        agent_id=args.agent_id or args.agent,
        executable=args.exe,
        command_template=args.cmd,
        working_dir=args.working_dir,
        artifact_dir=args.artifact_dir,
        config_path=args.config,
        model=args.model,
    )
    sandbox = GitWorktreeSandbox(repo_dir=args.working_dir) if args.worktree else None
    orch = NexusOrchestrator(
        blackboard=ArtifactBlackboard(storage_dir=args.artifact_dir),
        ledger=ledger,
        event_listener=_print_event,
        worktree_sandbox=sandbox,
    )
    orch.register_driver(driver)

    final_ledger = await orch.run_until_complete()
    if final_ledger.has_waiting_approvals():
        return 2
    return 0 if all(t.status == TaskStatus.COMPLETED for t in final_ledger.tasks.values()) else 1


async def _cmd_workflow(args: argparse.Namespace) -> int:
    from nexus_agent.workflow import execute_workflow, load_workflow_spec, validate_workflow_spec

    spec = load_workflow_spec(args.file)
    wf_working_dir = getattr(args, "working_dir", None)
    errors = validate_workflow_spec(spec, config_path=args.config, working_dir=wf_working_dir)
    if errors:
        print("Workflow validation FAILED:")
        for error in errors:
            print(f"  - {error}")
        return 1
    if args.workflow_action == "validate":
        count = len(spec.tasks) if spec.mode == "dag" else len(spec.agents)
        print(f"Workflow '{spec.name}' ({spec.mode}) is valid: {count} task(s)/agent(s)")
        return 0
    if args.dry_run:
        dry = {
            "valid": True,
            "name": spec.name,
            "mode": spec.mode,
            "tasks": [t.id for t in spec.tasks] if spec.mode == "dag" else spec.agents,
        }
        print(json.dumps(dry, indent=2, ensure_ascii=False))
        return 0

    summary = await execute_workflow(
        spec,
        working_dir=args.working_dir,
        db_path=args.db,
        config_path=args.config,
    )
    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        print(f"Workflow: {summary['name']} ({summary['mode']}) | Ledger: {summary['ledger_id']}")
        print(f"Status: {summary['status']} | Audit Chain: {'OK' if summary['audit_valid'] else 'FAILED'}")
        for tid, detail in summary["tasks"].items():
            suffix = f" ({detail['error']})" if detail["error"] else ""
            print(f"  - {tid} [{detail['agent']}]: {detail['status']}{suffix}")
        if "rankings" in summary:
            print("\nArena Rankings:")
            for rank in summary["rankings"]:
                print(f"  {rank['agent']}: gate_passed={rank['gate_passed']} branch={rank['branch']}")
            if summary.get("suggested_merge_command"):
                print(f"Suggested merge: {summary['suggested_merge_command']}")
    return 0 if summary["status"] == "completed" else 1


def main() -> None:
    """CLI entry point for NexusAgent."""
    parser = argparse.ArgumentParser(
        prog="nexus-agent",
        description="NexusAgent: The Universal Heterogeneous Agent OS",
    )
    parser.add_argument(
        "--version",
        "-v",
        action="version",
        version=f"nexus-agent {__version__}",
    )
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # Command: status
    subparsers.add_parser("status", help="Show system status and available drivers")

    # Command: doctor
    doctor_parser = subparsers.add_parser("doctor", help="Check runtime health and installed agent CLIs")
    doctor_parser.add_argument(
        "--bin-dir",
        action="append",
        default=[],
        help="Additional directory to scan for desktop/CLI agent wrappers",
    )
    doctor_parser.add_argument("--probe", action="store_true", help="Enable four-state deep probing")
    doctor_parser.add_argument(
        "--probe-timeout",
        type=float,
        default=8.0,
        help="Per-CLI timeout in seconds when --probe is enabled (default 8.0)",
    )
    doctor_parser.add_argument("--json", action="store_true", help="Output JSON diagnostic report")
    doctor_parser.add_argument("--config", type=str, default=None, help="Explicit nexus.toml configuration path")

    # Command: plan
    plan_parser = subparsers.add_parser("plan", help="Compile a natural language objective into a task DAG")
    plan_parser.add_argument("objective", type=str, help="Natural language objective")

    # Command: run
    run_parser = subparsers.add_parser("run", help="Execute a goal through NexusOrchestrator")
    run_parser.add_argument("objective", type=str, help="Task goal or prompt")
    run_parser.add_argument(
        "--agent",
        type=str,
        default="hermes",
        help="Built-in preset, 'custom', or agent name declared in nexus.toml",
    )
    run_parser.add_argument("--cmd", type=str, default=None, help="Command template when --agent=custom")
    run_parser.add_argument("--exe", type=str, default=None, help="Explicit path to agent executable")
    run_parser.add_argument(
        "--fallback",
        type=str,
        default=None,
        help="Optional fallback preset if primary fails",
    )
    run_parser.add_argument("--config", type=str, default=None, help="Explicit nexus.toml configuration path")
    run_parser.add_argument("--model", type=str, default=None, help="Model override for supported presets")
    run_parser.add_argument("--working-dir", type=str, default=os.getcwd(), help="Target repository or working directory")
    run_parser.add_argument("--artifact-dir", type=str, default=os.path.join(os.getcwd(), ".artifacts"))
    run_parser.add_argument("--db", type=str, default=None, help="SQLite ledger file path for persistence & audit")
    run_parser.add_argument("--ledger-id", type=str, default=None)
    run_parser.add_argument("--timeout", type=int, default=180)
    run_parser.add_argument("--retries", type=int, default=0)
    run_parser.add_argument("--worktree", action="store_true", help="Isolate task inside a temporary Git worktree")
    run_parser.add_argument("--gate", action="append", default=[], help="Merge gate verification command (repeatable)")
    run_parser.add_argument("--require-approval", action="store_true", help="Pause in WAITING_APPROVAL before executing")

    # Command: resume
    resume_parser = subparsers.add_parser("resume", help="Verify audit chain, approve/reject HITL tasks, or resume SQLite ledger")
    resume_parser.add_argument("--db", required=True, type=str, help="SQLite ledger database path")
    resume_parser.add_argument("--ledger-id", required=True, type=str, help="Ledger session ID")
    resume_parser.add_argument("--approve", type=str, default=None, help="Task ID to approve")
    resume_parser.add_argument("--reject", type=str, default=None, help="Task ID to reject")
    resume_parser.add_argument("--comment", type=str, default=None, help="Approval/rejection note")
    resume_parser.add_argument("--verify-only", action="store_true", help="Only verify audit chain and show statuses")
    resume_parser.add_argument("--agent", type=str, default="custom")
    resume_parser.add_argument("--agent-id", type=str, default=None)
    resume_parser.add_argument("--cmd", type=str, default=None)
    resume_parser.add_argument("--exe", type=str, default=None)
    resume_parser.add_argument("--config", type=str, default=None, help="Explicit nexus.toml configuration path")
    resume_parser.add_argument("--model", type=str, default=None, help="Model override for supported presets")
    resume_parser.add_argument("--working-dir", type=str, default=os.getcwd())
    resume_parser.add_argument("--artifact-dir", type=str, default=os.path.join(os.getcwd(), ".artifacts"))
    resume_parser.add_argument("--worktree", action="store_true")

    # Command: board
    board_parser = subparsers.add_parser("board", help="Launch the NexusAgent Central Mission Control Web Dashboard")
    board_parser.add_argument("--host", type=str, default="127.0.0.1", help="Bind host (default 127.0.0.1)")
    board_parser.add_argument("--port", type=int, default=8765, help="Bind port (default 8765)")
    board_parser.add_argument("--db", type=str, default="nexus_board.db", help="SQLite ledger database path")
    board_parser.add_argument("--working-dir", type=str, default=os.getcwd(), help="Default working directory for tasks")

    # Command: workflow
    workflow_parser = subparsers.add_parser("workflow", help="Validate and execute DAG/Arena workflows")
    workflow_sub = workflow_parser.add_subparsers(dest="workflow_action", required=True)
    wf_validate = workflow_sub.add_parser("validate", help="Validate a workflow TOML/JSON file")
    wf_validate.add_argument("file", type=str, help="Path to workflow .toml or .json")
    wf_validate.add_argument("--config", type=str, default=None, help="Explicit nexus.toml configuration path")
    wf_run = workflow_sub.add_parser("run", help="Execute a workflow TOML/JSON file")
    wf_run.add_argument("file", type=str, help="Path to workflow .toml or .json")
    wf_run.add_argument("--working-dir", type=str, default=None, help="Override working directory")
    wf_run.add_argument("--db", type=str, default=None, help="SQLite ledger database path")
    wf_run.add_argument("--config", type=str, default=None, help="Explicit nexus.toml configuration path")
    wf_run.add_argument("--dry-run", action="store_true", help="Validate and show plan without executing")
    wf_run.add_argument("--json", action="store_true", help="Print structured JSON summary")

    # Command: mcp
    subparsers.add_parser("mcp", help="Run NexusAgent as an MCP stdio server (JSON-RPC 2.0)")

    args = parser.parse_args()

    if args.command == "plan":
        sample_agents = [
            AgentManifest(agent_id="web_scraper", name="AutoClaw Web", driver_type="http", capabilities=["scrape", "web"]),
            AgentManifest(agent_id="code_generator", name="ZCode Coder", driver_type="cli", capabilities=["code", "python"]),
            AgentManifest(agent_id="office_reporter", name="Workbuddy Office", driver_type="win32", capabilities=["doc", "report"]),
        ]
        planner = NLPlanner(registered_agents=sample_agents)
        ledger = planner.plan(args.objective)

        print(f"Generated Task Topology for Objective: '{args.objective}'")
        print(f"Ledger ID: {ledger.ledger_id}\n")
        for idx, (task_id, node) in enumerate(ledger.tasks.items(), start=1):
            deps_str = f" (Depends on: {', '.join(node.dependencies)})" if node.dependencies else " (No dependencies)"
            print(f"  {idx}. [{node.assigned_agent_id}] {task_id}{deps_str}")
            print(f"     Goal: {node.envelope.goal}")
        sys.exit(0)

    if args.command == "doctor":
        from nexus_agent.diagnostics import (
            STATUS_MARKERS,
            build_doctor_report,
            discover_agents_with_probe,
        )

        entries = asyncio.run(
            discover_agents_with_probe(
                extra_bin_dirs=args.bin_dir,
                config_path=args.config,
                probe=args.probe,
                timeout_seconds=args.probe_timeout,
            )
        )
        if args.json:
            print(json.dumps(build_doctor_report(entries), indent=2, ensure_ascii=False))
            sys.exit(0)
        print(f"NexusAgent Doctor v{__version__}")
        print(f"Python: {sys.version.split()[0]} ({sys.executable})")
        print(f"SQLite: {sqlite3.sqlite_version}")
        print("\nLocal Agent CLI Discovery:")
        for item in entries:
            marker = STATUS_MARKERS.get(item["status"], "[--]")
            loc = item["path"] or "not found in PATH"
            extras = []
            if item.get("version"):
                raw_ver = item["version"]
                extras.append(f"v{raw_ver}" if raw_ver[0].isdigit() else raw_ver)
            if item.get("detail"):
                extras.append(item["detail"])
            if item.get("hint"):
                extras.append(f"Hint: {item['hint']}")
            suffix = " | " + " | ".join(extras) if extras else ""
            print(f"  {marker} {item['name']:10s} ({item['label']}): {loc}{suffix}")
        sys.exit(0)

    if args.command == "run":
        sys.exit(asyncio.run(_cmd_run(args)))

    if args.command == "resume":
        sys.exit(asyncio.run(_cmd_resume(args)))

    if args.command == "board":
        from nexus_agent.dashboard import NexusBoardServer, NexusBoardState

        async def _serve_board() -> None:
            state = NexusBoardState(db_path=args.db, working_dir=args.working_dir)
            server = NexusBoardServer(state=state, host=args.host, port=args.port)
            await server.start()
            print(f"NexusAgent Central Mission Control running at {server.base_url}", flush=True)
            print(f"Working Dir: {state.working_dir} | DB: {args.db}", flush=True)
            try:
                await server.serve_forever()
            finally:
                await server.stop()

        with contextlib.suppress(KeyboardInterrupt):
            asyncio.run(_serve_board())
        sys.exit(0)

    if args.command == "workflow":
        sys.exit(asyncio.run(_cmd_workflow(args)))

    if args.command == "mcp":
        from nexus_agent.mcp_server import serve_stdio

        asyncio.run(serve_stdio())
        sys.exit(0)

    # Default: status
    print(f"NexusAgent Engine v{__version__}")
    print("Architecture: Black-Box Autonomy + Blackboard Bus + Universal Driver Matrix")
    print("Safety & Governance: SHA-256 Hash-Chained Audit Trail + HITL Approval + Git Worktree Sandbox")
    print("Ecosystem: Native Stdio MCP Server (`nexus-agent mcp`) & Direct Runner (`nexus-agent run`)")
    sys.exit(0)


if __name__ == "__main__":
    main()
