"""NexusAgent command-line interface."""

from __future__ import annotations

import argparse
import sys

from nexus_agent import __version__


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
    parser.add_argument(
        "command",
        nargs="?",
        default="status",
        choices=["status", "info"],
        help="Command to run (default: status)",
    )

    args = parser.parse_args()

    if args.command in ["status", "info"]:
        print(f"🌐 NexusAgent Engine v{__version__}")
        print("Architecture: Black-Box Autonomy + Blackboard Bus + Universal Driver Matrix")
        print("Available Drivers: CLIDriver, HTTPDriver, WorkspaceDriver, Win32SilentDriver")
        sys.exit(0)


if __name__ == "__main__":
    main()
