"""NexusAgent command-line interface."""

from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import sys

from nexus_agent import __version__
from nexus_agent.core.planner import NLPlanner
from nexus_agent.models.envelope import AgentManifest

KNOWN_CLI_PROBES: tuple[tuple[str, str], ...] = (
    ("zcode", "Zhipu ZCode CLI"),
    ("codebuddy", "Tencent Workbuddy / CodeBuddy CLI"),
    ("qodercli", "Alibaba QoderCLI"),
    ("autoclaw", "Zhipu AutoClaw / OpenClaw"),
    ("hermes", "Hermes Agent CLI"),
    ("claude", "Anthropic Claude Code"),
    ("codex", "OpenAI Codex CLI"),
    ("gemini", "Google Gemini CLI"),
)


def discover_local_agents(extra_bin_dirs: list[str] | None = None) -> list[dict[str, str]]:
    """Discover installed local agent CLIs on PATH and common desktop wrapper directories."""
    search_dirs: list[str] = list(extra_bin_dirs or [])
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

        print(f"Generated Task Topology for Objective: '{args.objective}'")
        print(f"Ledger ID: {ledger.ledger_id}\n")
        for idx, (task_id, node) in enumerate(ledger.tasks.items(), start=1):
            deps_str = f" (Depends on: {', '.join(node.dependencies)})" if node.dependencies else " (No dependencies)"
            print(f"  {idx}. [{node.assigned_agent_id}] {task_id}{deps_str}")
            print(f"     Goal: {node.envelope.goal}")
        sys.exit(0)

    if args.command == "doctor":
        print(f"NexusAgent Doctor v{__version__}")
        print(f"Python: {sys.version.split()[0]} ({sys.executable})")
        print(f"SQLite: {sqlite3.sqlite_version}")
        print("\nLocal Agent CLI Discovery:")
        for item in discover_local_agents(extra_bin_dirs=args.bin_dir):
            marker = "[OK]" if item["status"] == "ready" else "[--]"
            loc = item["path"] or "not found in PATH"
            print(f"  {marker} {item['name']:10s} ({item['label']}): {loc}")
        sys.exit(0)

    # Default: status
    print(f"NexusAgent Engine v{__version__}")
    print("Architecture: Black-Box Autonomy + Blackboard Bus + Universal Driver Matrix")
    print("Durable Persistence: SQLite-backed checkpoint resumption & crash recovery")
    print("Available Drivers: CLIDriver (TaskCard, NDJSON & Failover), HTTPDriver, WorkspaceDriver, Win32SilentDriver")
    sys.exit(0)


if __name__ == "__main__":
    main()
