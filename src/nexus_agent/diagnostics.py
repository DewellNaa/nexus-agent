"""Four-state health diagnostics for local agent CLIs (ready / unconfigured / broken / missing)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import signal
import sqlite3
import sys
from typing import Any

from nexus_agent import __version__
from nexus_agent.cli import KNOWN_CLI_PROBES, discover_local_agents
from nexus_agent.config import load_nexus_config

STATUS_MARKERS: dict[str, str] = {
    "ready": "[OK]",
    "unconfigured": "[CFG]",
    "broken": "[ERR]",
    "missing": "[--]",
}

_CRASH_MARKERS: tuple[str, ...] = (
    "not found",
    "cannot find",
    "no such file",
    "is not recognized",
    "access is denied",
    "fatal",
    "traceback",
    "crash",
    "无法找到",
    "不是内部或外部命令",
)

# Match quoted absolute exe/com paths or explicit drive-letter paths without unexpanded %VAR% segments.
_EXE_PATH_RE = re.compile(
    r'(?:"([^"%\r\n]*?\.(?:exe|com))"|([A-Za-z]:[\\/][^"%\r\n<>]+\.(?:exe|com)))',
    re.IGNORECASE,
)


def inspect_windows_wrapper(wrapper_path: str) -> tuple[bool, str | None]:
    """Check a .cmd/.bat wrapper for a broken absolute .exe/.com target.

    Returns ``(True, None)`` when the wrapper is healthy or not a Windows wrapper,
    and ``(False, missing_target_path)`` when a referenced absolute target is absent.
    """
    if not wrapper_path.lower().endswith((".cmd", ".bat")):
        return True, None
    if not os.path.isfile(wrapper_path):
        return True, None
    with open(wrapper_path, "rb") as f:
        head = f.read(4096).decode("utf-8", errors="ignore")

    for match in _EXE_PATH_RE.finditer(head):
        target = (match.group(1) or match.group(2) or "").strip()
        is_absolute = os.path.isabs(target) or bool(re.match(r"^[A-Za-z]:[\\/]", target))
        if is_absolute and not os.path.isfile(target):
            return False, target
    return True, None


async def _terminate_probe_process(proc: asyncio.subprocess.Process) -> None:
    """Kill a probe process and its children on both Windows and POSIX."""
    if proc.returncode is not None:
        return
    if os.name == "nt" and proc.pid:
        with contextlib.suppress(Exception):
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/F",
                "/T",
                "/PID",
                str(proc.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(killer.wait(), timeout=5.0)
        return
    if hasattr(os, "killpg") and proc.pid:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError):
        proc.kill()


def _first_nonempty_line(*texts: str) -> str:
    for text in texts:
        for line in text.splitlines():
            cleaned = line.strip()
            if cleaned:
                return cleaned[:160]
    return ""


def _config_hint(entry: dict[str, str]) -> None:
    """Apply lightweight config readiness checks without reading or echoing secrets."""
    if entry["status"] != "ready":
        return
    name = entry["name"]
    if name == "zcode":
        cfg_path = os.path.join(os.path.expanduser("~"), ".zcode", "cli", "config.json")
        has_key = bool(os.environ.get("ZCODE_API_KEY") or os.environ.get("OPENAI_API_KEY"))
        if not os.path.isfile(cfg_path) and not has_key:
            entry["status"] = "unconfigured"
            entry["hint"] = "Run 'zcode login' or create ~/.zcode/cli/config.json"
    elif name == "qianwen":
        env_file = os.environ.get("NEXUS_ENV_FILE")
        if not env_file:
            with contextlib.suppress(OSError, ValueError):
                env_file = load_nexus_config().defaults.env_file
        has_env_file = bool(env_file and os.path.isfile(env_file))
        has_key = bool(os.environ.get("DASHSCOPE_API_KEY") or os.environ.get("QIANWEN_API_KEY"))
        if not has_key and not has_env_file:
            entry["status"] = "unconfigured"
            entry["hint"] = "Set DASHSCOPE_API_KEY"


async def probe_agent_cli(
    entry: dict[str, str],
    timeout_seconds: float = 8.0,
) -> dict[str, str]:
    """Probe a discovered CLI entry for wrapper health, version response, and config readiness."""
    result: dict[str, str] = dict(entry)
    if result.get("status") == "missing":
        return result

    name = result.get("name", "")
    exe_path = result.get("path") or shutil.which(name)
    if not exe_path:
        result["status"] = "missing"
        result["path"] = ""
        return result
    result["path"] = exe_path

    if exe_path.lower().endswith((".cmd", ".bat")):
        wrapper_ok, missing_target = inspect_windows_wrapper(exe_path)
        if not wrapper_ok:
            result["status"] = "broken"
            result["detail"] = f"Wrapper target missing: {missing_target}"
            return result

    cmd = f'"{exe_path}" --version' if os.name == "nt" or " " in exe_path else f"{exe_path} --version"
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_shell(
            cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=(os.name != "nt"),
        )
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
    except (asyncio.TimeoutError, TimeoutError):
        if proc is not None:
            await _terminate_probe_process(proc)
        result["status"] = "broken"
        result["detail"] = f"Version probe timed out after {timeout_seconds:g}s"
        return result
    except OSError as exc:
        if proc is not None:
            await _terminate_probe_process(proc)
        result["status"] = "broken"
        result["detail"] = f"Version probe failed to start: {exc}"
        return result

    stdout = out_b.decode("utf-8", errors="replace")
    stderr = err_b.decode("utf-8", errors="replace")
    version_line = _first_nonempty_line(stdout, stderr)
    if proc.returncode == 0:
        result["version"] = version_line or "0.0.0"
    else:
        combined = f"{stdout}\n{stderr}"
        crash_line = next(
            (line.strip()[:160] for line in combined.splitlines() if any(m in line.lower() for m in _CRASH_MARKERS)),
            "",
        )
        result["status"] = "broken"
        result["detail"] = (
            crash_line
            or f"Version probe exited with code {proc.returncode}"
            + (f": {version_line}" if version_line else "")
        )
        return result

    _config_hint(result)
    return result


def _extra_search_dirs(extra_bin_dirs: list[str] | None) -> list[str]:
    dirs: list[str] = list(extra_bin_dirs or [])
    home = os.path.expanduser("~")
    for sub in (".gemini", "bin"), (".hermes", "bin"):
        folder = os.path.join(home, *sub)
        if os.path.isdir(folder):
            dirs.append(folder)
    return dirs


async def discover_agents_with_probe(
    extra_bin_dirs: list[str] | None = None,
    config_path: str | None = None,
    working_dir: str | None = None,
    probe: bool = False,
    timeout_seconds: float = 8.0,
) -> list[dict[str, str]]:
    """Discover known CLIs plus nexus.toml custom agents, optionally running deep probes."""
    entries = discover_local_agents(extra_bin_dirs=extra_bin_dirs)
    known_names = {name for name, _ in KNOWN_CLI_PROBES}
    config = load_nexus_config(working_dir=working_dir or os.getcwd(), config_path=config_path)

    search_dirs = _extra_search_dirs(extra_bin_dirs)
    path_env = os.pathsep.join([*search_dirs, os.environ.get("PATH", "")]) if search_dirs else os.environ.get("PATH", "")
    exts = (".exe", ".cmd", ".bat", "") if os.name == "nt" else ("",)

    for agent_id, cfg in config.agents.items():
        if agent_id in known_names:
            continue
        found = shutil.which(cfg.executable or agent_id, path=path_env)
        if not found:
            exe_base = cfg.executable or agent_id
            for folder in search_dirs:
                for ext in exts:
                    candidate = os.path.join(folder, f"{exe_base}{ext}")
                    if os.path.isfile(candidate):
                        found = candidate
                        break
                if found:
                    break
        entries.append(
            {
                "name": agent_id,
                "label": cfg.label or agent_id,
                "status": "ready" if found else "missing",
                "path": found or "",
            }
        )

    if not probe:
        return entries
    return list(
        await asyncio.gather(
            *(probe_agent_cli(entry, timeout_seconds=timeout_seconds) for entry in entries)
        )
    )


def build_doctor_report(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Build a structured JSON-serializable doctor report."""
    return {
        "version": __version__,
        "python": sys.version.split()[0],
        "python_executable": sys.executable,
        "sqlite": sqlite3.sqlite_version,
        "summary": {
            status: sum(1 for item in entries if item.get("status") == status)
            for status in STATUS_MARKERS
        },
        "agents": entries,
    }
