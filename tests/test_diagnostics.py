"""Tests for M2: four-state CLI diagnostics (doctor --probe / --json)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from nexus_agent.diagnostics import (
    discover_agents_with_probe,
    inspect_windows_wrapper,
    probe_agent_cli,
)
from nexus_agent.mcp_server import handle_mcp_request


def _make_fake_cli(
    tmp_path: Path,
    name: str,
    *,
    version: str | None = None,
    sleep_seconds: float = 0.0,
    exit_code: int = 0,
    marker_after_sleep: Path | None = None,
) -> str:
    """Build an offline stub CLI executable that works on Windows and POSIX."""
    runner = tmp_path / f"{name}_runner.py"
    marker_line = (
        f"from pathlib import Path\nPath({str(marker_after_sleep)!r}).write_text('orphan')\n"
        if marker_after_sleep is not None
        else ""
    )
    runner.write_text(
        "import sys\n"
        "import time\n"
        f"time.sleep({sleep_seconds})\n"
        f"{marker_line}"
        f"print({version!r})\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        wrapper = tmp_path / f"{name}.cmd"
        wrapper.write_text(
            f'@echo off\r\n"{sys.executable}" "{runner}" %*\r\n',
            encoding="utf-8",
        )
        return str(wrapper)
    script = tmp_path / name
    script.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" "{runner}" "$@"\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    return str(script)


def test_inspect_windows_wrapper(tmp_path):
    broken = tmp_path / "broken_probe_wrapper.cmd"
    healthy = tmp_path / "healthy_probe_wrapper.cmd"
    dynamic = tmp_path / "dynamic_probe_wrapper.cmd"

    broken.write_text('@echo off\n"C:\\nonexistent_probe_dir\\gone_agent.exe" %*\n', encoding="utf-8")
    ok, missing = inspect_windows_wrapper(str(broken))
    assert ok is False
    assert missing and missing.endswith("gone_agent.exe")

    healthy.write_text(f'@echo off\n"{sys.executable}" %*\n', encoding="utf-8")
    assert inspect_windows_wrapper(str(healthy)) == (True, None)

    dynamic.write_text('@echo off\n"%PROGRAMFILES%\\missing\\agent.exe" %*\n', encoding="utf-8")
    assert inspect_windows_wrapper(str(dynamic)) == (True, None)
    assert inspect_windows_wrapper(str(sys.executable)) == (True, None)


@pytest.mark.asyncio
async def test_probe_broken_wrapper(tmp_path):
    cmd = tmp_path / "broken.cmd"
    cmd.write_text('@echo off\n"C:\\nonexistent_probe_dir\\missing_binary.exe" %*\n', encoding="utf-8")
    res = await probe_agent_cli({"name": "stub", "label": "Stub", "status": "ready", "path": str(cmd)})
    assert res["status"] == "broken"
    assert res["detail"].startswith("Wrapper target missing:")
    assert "missing_binary.exe" in res["detail"]


@pytest.mark.asyncio
async def test_probe_ready_with_version(tmp_path):
    exe = _make_fake_cli(tmp_path, "good_cli", version="nexus-fake 1.2.3")
    res = await probe_agent_cli({"name": "stub", "label": "Stub", "status": "ready", "path": exe})
    assert res["status"] == "ready"
    assert res["version"] == "nexus-fake 1.2.3"


@pytest.mark.asyncio
async def test_probe_timeout_marks_broken_without_orphan(tmp_path):
    marker = tmp_path / "orphan_marker.txt"
    exe = _make_fake_cli(tmp_path, "slow_cli", sleep_seconds=5.0, marker_after_sleep=marker)
    started = time.monotonic()
    res = await probe_agent_cli(
        {"name": "stub", "label": "Stub", "status": "ready", "path": exe},
        timeout_seconds=0.3,
    )
    assert res["status"] == "broken"
    assert "timed out" in res["detail"]
    assert time.monotonic() - started < 3.0
    await asyncio.sleep(0.6)
    assert not marker.exists(), "Timed-out probe left an orphan process running"


@pytest.mark.asyncio
async def test_probe_zcode_unconfigured_checks_only_existence(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("ZCODE_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    exe = _make_fake_cli(tmp_path, "zcode_stub", version="zcode 2.0.0")
    entry = {"name": "zcode", "label": "ZCode", "status": "ready", "path": exe}

    res = await probe_agent_cli(entry)
    assert res["status"] == "unconfigured"
    assert "zcode login" in res["hint"]
    assert "2.0.0" in res["version"]
    assert "token" not in json.dumps(res).lower()

    cfg_dir = home / ".zcode" / "cli"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config.json").write_text("{}", encoding="utf-8")
    res2 = await probe_agent_cli(entry)
    assert res2["status"] == "ready"


@pytest.mark.asyncio
async def test_discover_agents_with_probe_includes_custom_toml_agent(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    exe = _make_fake_cli(tmp_path, "custom_probe", version="stub 3.1.4")
    cfg = tmp_path / "nexus.toml"
    cfg.write_text(
        "[agents.my_stub]\n"
        'label = "My Stub CLI"\n'
        f"executable = '{exe}'\n"
        'command_template = "{exe} --ok"\n',
        encoding="utf-8",
    )
    entries = await discover_agents_with_probe(config_path=str(cfg), working_dir=str(tmp_path), probe=True)
    mine = next(item for item in entries if item["name"] == "my_stub")
    assert mine["label"] == "My Stub CLI"
    assert mine["status"] == "ready"
    assert mine["version"] == "stub 3.1.4"


def test_doctor_json_cli_output_and_probe(tmp_path):
    _make_fake_cli(tmp_path, "doctor_stub", version="doctor-cli 0.9")
    proc = subprocess.run(
        [sys.executable, "-m", "nexus_agent.cli", "doctor", "--probe", "--json", "--bin-dir", str(tmp_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0
    report = json.loads(proc.stdout)
    from nexus_agent import __version__

    assert report["version"] == __version__
    assert report["python"] == sys.version.split()[0]
    assert report["python_executable"]
    assert "agents" in report
    assert "summary" in report
    assert isinstance(report["agents"], list)
    assert any("status" in item for item in report["agents"])

    # Non-JSON probe output still prints four-state markers
    proc2 = subprocess.run(
        [sys.executable, "-m", "nexus_agent.cli", "doctor", "--probe", "--bin-dir", str(tmp_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc2.returncode == 0
    assert "NexusAgent Doctor" in proc2.stdout
    assert any(marker in proc2.stdout for marker in ("[OK]", "[CFG]", "[ERR]", "[--]"))


@pytest.mark.asyncio
async def test_mcp_doctor_probe_option(tmp_path):
    resp = await handle_mcp_request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "nexus_doctor", "arguments": {"probe": True}},
        }
    )
    assert resp is not None
    assert resp["result"]["isError"] is False
    payload = json.loads(resp["result"]["content"][0]["text"])
    assert isinstance(payload["agents"], list)
