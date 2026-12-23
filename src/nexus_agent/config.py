"""Declarative TOML configuration registry for NexusAgent agents and defaults."""

from __future__ import annotations

import os
import sys
from typing import Any

from pydantic import BaseModel, Field

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib


class CustomAgentConfig(BaseModel):
    """Declarative definition of a CLI agent driver or partial override of a built-in preset.

    ``command_template`` supports the ``{goal}``, ``{task_card}``, ``{task_id}``
    and ``{exe}`` placeholders. When omitted for a built-in preset name (e.g.
    ``[agents.claude]``), only the specified fields (such as ``model`` or
    ``executable``) override the built-in preset.
    """

    label: str = ""
    executable: str | None = None
    command_template: str | None = None
    capabilities: list[str] | None = None
    task_card_mode: bool = False
    task_card_filename: str = "TASK_CARD.md"
    prompt_via_stdin: bool = False
    parse_stream_json: bool = False
    env: dict[str, str] = Field(default_factory=dict)
    model: str | None = None


class NexusDefaultsConfig(BaseModel):
    """Global defaults applied when no explicit override is provided."""

    agent: str = "hermes"
    fallback: str | None = None
    timeout_seconds: int = 180
    env_file: str | None = None


class NexusConfig(BaseModel):
    """Merged NexusAgent configuration from global, project, and explicit TOML files."""

    defaults: NexusDefaultsConfig = Field(default_factory=NexusDefaultsConfig)
    agents: dict[str, CustomAgentConfig] = Field(default_factory=dict)


def _load_toml_file(path: str) -> dict[str, Any]:
    """Read a single TOML file into a plain dictionary."""
    with open(path, "rb") as f:
        return tomllib.load(f)


def _merge_layer(base: dict[str, Any], layer: dict[str, Any]) -> dict[str, Any]:
    """Merge a later configuration layer over an earlier one without mutating inputs."""
    merged = {k: v for k, v in base.items()}
    for key, value in layer.items():
        if key == "agents" and isinstance(value, dict) and isinstance(merged.get("agents"), dict):
            agents = dict(merged["agents"])
            for agent_id, agent_cfg in value.items():
                existing = agents.get(agent_id, {})
                if isinstance(existing, dict) and isinstance(agent_cfg, dict):
                    agents[agent_id] = {**existing, **agent_cfg}
                else:
                    agents[agent_id] = agent_cfg
            merged["agents"] = agents
        elif key == "defaults" and isinstance(value, dict) and isinstance(merged.get("defaults"), dict):
            merged["defaults"] = {**merged["defaults"], **value}
        else:
            merged[key] = value
    return merged


def load_nexus_config(
    working_dir: str | None = None,
    config_path: str | None = None,
) -> NexusConfig:
    """Load and merge configuration layers: global -> project -> explicit.

    Priority (later layers override earlier ones):
    1. ``~/.nexus-agent/agents.toml``
    2. ``<working_dir or cwd>/nexus.toml``
    3. ``config_path`` or ``NEXUS_CONFIG_PATH`` (explicit missing path raises FileNotFoundError)
    """
    merged: dict[str, Any] = {}

    global_path = os.path.join(os.path.expanduser("~"), ".nexus-agent", "agents.toml")
    if os.path.isfile(global_path):
        merged = _merge_layer(merged, _load_toml_file(global_path))

    project_path = os.path.join(os.path.abspath(working_dir or os.getcwd()), "nexus.toml")
    if os.path.isfile(project_path):
        merged = _merge_layer(merged, _load_toml_file(project_path))

    explicit = config_path or os.environ.get("NEXUS_CONFIG_PATH")
    if explicit:
        if not os.path.isfile(explicit):
            raise FileNotFoundError(f"NexusAgent config file not found: {explicit}")
        merged = _merge_layer(merged, _load_toml_file(explicit))

    return NexusConfig(**merged)


def read_env_file_key(env_file: str | None, *keys: str) -> str | None:
    """Return the first non-empty value for ``keys`` from a KEY=VALUE env file.

    Never mutates ``os.environ`` and never echoes the value to stdout/logs.
    """
    if not env_file or not os.path.isfile(env_file):
        return None
    wanted = {k.upper(): k for k in keys}
    found: dict[str, str] = {}
    with open(env_file, encoding="utf-8", errors="ignore") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            ku = k.strip().upper()
            if ku in wanted:
                val = v.strip().strip('"').strip("'")
                if val:
                    found[ku] = val
    for key in keys:
        if key.upper() in found:
            return found[key.upper()]
    return None
