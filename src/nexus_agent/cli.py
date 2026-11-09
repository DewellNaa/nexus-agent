"""NexusAgent command-line interface."""

from __future__ import annotations

import argparse
import sys

from nexus_agent import __version__
from nexus_agent.core.planner import NLPlanner
from nexus_agent.models.envelope import AgentManifest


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

    # Command: plan
    plan_parser = subparsers.add_parser("plan", help="Compile a natural language objective into a task DAG")
    plan_parser.add_argument("objective", type=str, help="Natural language objective")

    args = parser.parse_args()

    if args.command == "plan":
        sample_agents = [
            AgentManifest(agent_id="web_scraper", name="AutoClaw Web", driver_type="http", capabilities=["scrape", "web"]),
            AgentManifest(agent_id="code_generator", name="ZCode Coder", driver_type="cli", capabilities=["code", "python"]),
            AgentManifest(agent_id="office_reporter", name="Workbuddy Office", driver_type="win32", capabilities=["doc", "report"]),
        ]
        planner = NLPlanner(registered_agents=sample_agents)
        ledger = planner.plan(args.objective)

        print(f"📋 Generated Task Topology for Objective: '{args.objective}'")
        print(f"Ledger ID: {ledger.ledger_id}\n")
        for idx, (task_id, node) in enumerate(ledger.tasks.items(), start=1):
            deps_str = f" (Depends on: {', '.join(node.dependencies)})" if node.dependencies else " (No dependencies)"
            print(f"  {idx}. [{node.assigned_agent_id}] {task_id}{deps_str}")
            print(f"     Goal: {node.envelope.goal}")
        sys.exit(0)

    # Default: status
    print(f"🌐 NexusAgent Engine v{__version__}")
    print("Architecture: Black-Box Autonomy + Blackboard Bus + Universal Driver Matrix")
    print("Durable Persistence: SQLite-backed checkpoint resumption")
    print("Available Drivers: CLIDriver (TaskCard & Failover), HTTPDriver, WorkspaceDriver, Win32SilentDriver")
    sys.exit(0)


if __name__ == "__main__":
    main()
