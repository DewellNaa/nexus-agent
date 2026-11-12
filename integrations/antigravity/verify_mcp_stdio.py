"""Smoke-test NexusAgent's stdio MCP server from a neutral working directory."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

EXPECTED_TOOLS = {
    "nexus_doctor",
    "nexus_plan",
    "nexus_verify_audit",
    "nexus_run_cli_task",
}


def resolve_server_command(mcp_config: Path | None, server_name: str) -> list[str]:
    """Resolve [command, *args] either from an mcp_config.json file or local repo venv."""
    if mcp_config is not None:
        config_path = mcp_config.expanduser()
        raw = json.loads(config_path.read_text(encoding="utf-8"))
        servers = raw.get("mcpServers") or {}
        entry = servers.get(server_name)
        if not entry or not entry.get("command"):
            raise ValueError(f"Server '{server_name}' not found in {config_path}")
        return [str(entry["command"]), *[str(a) for a in entry.get("args", [])]]

    repo_root = Path(__file__).resolve().parents[2]
    win_py = repo_root / ".venv" / "Scripts" / "python.exe"
    nix_py = repo_root / ".venv" / "bin" / "python"
    python_exec = win_py if win_py.exists() else nix_py if nix_py.exists() else Path(sys.executable)
    return [str(python_exec), "-m", "nexus_agent.cli", "mcp"]


def run_stdio_smoke(cmd: list[str], cwd: Path) -> dict[str, Any]:
    """Run JSON-RPC 2.0 initialize, notification, tools/list, and nexus_doctor over stdio."""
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

    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")

    proc = subprocess.run(
        cmd,
        cwd=str(cwd),
        input=payload,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=30,
        env=env,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"MCP server exited with {proc.returncode}; stderr={proc.stderr!r}")
    if proc.stderr:
        raise RuntimeError(f"Expected empty stderr on stdio transport, got {len(proc.stderr)} chars: {proc.stderr!r}")

    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    if len(lines) != 3:
        raise RuntimeError(f"Expected 3 JSON-RPC responses (notification omitted), got {len(lines)}: {lines!r}")

    responses = [json.loads(line) for line in lines]
    init_res = responses[0].get("result") or {}
    list_res = responses[1].get("result") or {}
    doctor_res = responses[2].get("result") or {}

    if init_res.get("serverInfo", {}).get("name") != "nexus-agent":
        raise RuntimeError(f"Unexpected serverInfo: {init_res!r}")

    exposed_tools = {tool["name"] for tool in list_res.get("tools", [])}
    missing_tools = EXPECTED_TOOLS - exposed_tools
    if missing_tools:
        raise RuntimeError(f"Missing expected MCP tools: {sorted(missing_tools)}")

    if doctor_res.get("isError"):
        raise RuntimeError(f"nexus_doctor returned error: {doctor_res!r}")

    doctor_payload = json.loads(doctor_res["content"][0]["text"])
    ready_agents = [a["name"] for a in doctor_payload.get("agents", []) if a.get("status") == "ready"]
    missing_agents = [a["name"] for a in doctor_payload.get("agents", []) if a.get("status") != "ready"]

    return {
        "command": cmd,
        "cwd": str(cwd),
        "stderr_len": len(proc.stderr),
        "protocol_version": init_res.get("protocolVersion"),
        "server_info": init_res.get("serverInfo"),
        "tools": sorted(exposed_tools),
        "ready_agents": ready_agents,
        "missing_agents": missing_agents,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify NexusAgent MCP stdio server from a neutral CWD.")
    parser.add_argument(
        "--mcp-config",
        type=Path,
        default=None,
        help="Optional path to ~/.gemini/config/mcp_config.json to verify the exact registered command.",
    )
    parser.add_argument("--server-name", default="nexus-agent", help="Server key in mcpServers.")
    args = parser.parse_args()

    cmd = resolve_server_command(args.mcp_config, args.server_name)
    with tempfile.TemporaryDirectory(prefix="nexus_mcp_neutral_") as neutral_dir:
        summary = run_stdio_smoke(cmd, Path(neutral_dir))

    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
