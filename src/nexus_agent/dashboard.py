"""NexusAgent Central Mission Control Web Dashboard (HTTP + SSE server using pure Python asyncio)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shlex
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from nexus_agent import __version__
from nexus_agent.cli import build_driver_preset, discover_local_agents
from nexus_agent.core.blackboard import ArtifactBlackboard
from nexus_agent.core.orchestrator import NexusOrchestrator
from nexus_agent.core.planner import NLPlanner
from nexus_agent.drivers.agy_session_bridge import AgyBrainBridge, AgyDualDriver
from nexus_agent.drivers.base import BaseAgentDriver
from nexus_agent.drivers.presets import (
    create_autoclaw2_driver,
    create_autoclaw_driver,
    create_gemini_driver,
    create_hermes_driver,
    create_opencode_driver,
    create_qianwen_driver,
    create_qoder_driver,
    create_workbuddy_driver,
    create_zcode_driver,
)
from nexus_agent.models.envelope import AgentEvent, AgentManifest, Artifact, EventType, TaskEnvelope
from nexus_agent.models.ledger import TaskLedger, TaskNode, TaskStatus
from nexus_agent.sandbox.worktree import GitWorktreeSandbox

_UI_HTML_PATH = os.path.join(os.path.dirname(__file__), "ui", "index.html")
_DEFAULT_SKILL_DB_PATH = os.environ.get("NEXUS_SKILL_DB_PATH", "")
DEFAULT_AGY_MODELS: list[dict[str, str]] = [
    {"id": "gemini-pro-orchestrator-g1-pro", "label": "Orchestrator (Argon)"},
    {"id": "gemini-4-argon-high", "label": "Gemini 4 Argon (High)"},
    {"id": "gemini-4-argon-medium", "label": "Gemini 4 Argon (Medium)"},
    {"id": "gemini-4-argon-low", "label": "Gemini 4 Argon (Low)"},
    {"id": "gemini-4-hydrogen-xhigh", "label": "Gemini 4 Hydrogen (XHigh)"},
    {"id": "gemini-4-hydrogen-high", "label": "Gemini 4 Hydrogen (High)"},
    {"id": "gemini-4-hydrogen-medium", "label": "Gemini 4 Hydrogen (Medium)"},
    {"id": "gemini-4-hydrogen-low", "label": "Gemini 4 Hydrogen (Low)"},
    {"id": "gemini-3.8-flash-high", "label": "Gemini 3.8 Flash (High)"},
    {"id": "gemini-3.8-flash-medium", "label": "Gemini 3.8 Flash (Medium)"},
    {"id": "gemini-3.8-flash-low", "label": "Gemini 3.8 Flash (Low)"},
    {"id": "claude-opus-5-5-high", "label": "Claude Opus 5.5 (High)"},
    {"id": "claude-opus-5-5-medium", "label": "Claude Opus 5.5 (Medium)"},
    {"id": "claude-opus-5-5-low", "label": "Claude Opus 5.5 (Low)"},
    {"id": "claude-sonnet-5-5-high", "label": "Claude Sonnet 5.5 (High)"},
    {"id": "claude-sonnet-5-5-medium", "label": "Claude Sonnet 5.5 (Medium)"},
    {"id": "claude-sonnet-5-5-low", "label": "Claude Sonnet 5.5 (Low)"},
    {"id": "gpt-oss-120b-medium", "label": "GPT-OSS 120B (Medium)"},
]
DEFAULT_QODER_MODELS: list[dict[str, str]] = [
    {"id": "Auto", "label": "Auto (Qoder 默认路由)"},
    {"id": "Qwen4-Max", "label": "Qwen4-Max"},
    {"id": "Qwen4-Max-Preview", "label": "Qwen4-Max-Preview"},
    {"id": "Qwen3.8-Max", "label": "Qwen3.8-Max"},
    {"id": "Qwen3.8-Flash", "label": "Qwen3.8-Flash"},
    {"id": "DeepSeek-V4-Pro", "label": "DeepSeek-V4-Pro"},
    {"id": "DeepSeek-Flash", "label": "DeepSeek-Flash"},
    {"id": "GLM-5.3", "label": "GLM-5.3"},
    {"id": "GLM-5.3-Flash", "label": "GLM-5.3-Flash"},
    {"id": "Kimi-K3.1-Pro", "label": "Kimi-K3.1-Pro"},
    {"id": "Kimi-K2.8-Preview", "label": "Kimi-K2.8-Preview"},
    {"id": "Step-5-Preview", "label": "Step-5-Preview"},
    {"id": "MiniMax-M3.1-Flash", "label": "MiniMax-M3.1-Flash"},
    {"id": "a9dcaccc-e955-4c14-8642-4aa421bb6c1a", "label": "Qwen-3.8-Flash (Custom ID)"},
]
_PRESET_NAMES = ("agy", "hermes", "zcode", "workbuddy", "qoder", "autoclaw", "autoclaw2", "opencode", "qianwen", "gemini")
_CLI_PROBE_ALIAS = {
    "agy": "agy",
    "hermes": "hermes",
    "zcode": "zcode",
    "workbuddy": "codebuddy",
    "qoder": "qodercli",
    "autoclaw": "autoclaw",
    "autoclaw2": "autoclaw2",
    "opencode": "opencode",
    "qianwen": "qianwen",
    "gemini": "gemini",
}
_IMAGE_MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
}
_IMAGE_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[/\\]|/)[^\s\"'<>|]+?\.(?:png|jpe?g|webp|gif|svg)",
    re.IGNORECASE,
)


class _FallbackRoutingDriver(BaseAgentDriver):
    """Wraps a preset driver so per-task `fallback_agent` overrides do not mutate shared drivers."""

    def __init__(
        self,
        preset: str,
        base_driver: BaseAgentDriver,
        working_dir: str | None = None,
        artifact_dir: str | None = None,
    ) -> None:
        super().__init__(base_driver.manifest)
        self.preset = preset
        self.base_driver = base_driver
        self.working_dir = working_dir
        self.artifact_dir = artifact_dir
        self._task_overrides: dict[str, BaseAgentDriver] = {}

    async def dispatch(self, task: TaskEnvelope):
        fb_name = str(task.parameters.get("fallback_agent") or "").strip()
        if fb_name and fb_name != self.agent_id and fb_name in _PRESET_NAMES:
            fb_driver = build_driver_preset(
                preset=fb_name,
                agent_id=f"{fb_name}_fallback",
                working_dir=self.working_dir,
                artifact_dir=self.artifact_dir,
            )
            scoped_driver = build_driver_preset(
                preset=self.preset,
                agent_id=self.agent_id,
                working_dir=self.working_dir,
                artifact_dir=self.artifact_dir,
                fallback_driver=fb_driver,
            )
            self._task_overrides[task.task_id] = scoped_driver
            try:
                async for ev in scoped_driver.dispatch(task):
                    yield ev
            finally:
                self._task_overrides.pop(task.task_id, None)
            return

        async for ev in self.base_driver.dispatch(task):
            yield ev

    async def interrupt(self, task_id: str) -> bool:
        override = self._task_overrides.get(task_id)
        if override is not None:
            return await override.interrupt(task_id)
        return await self.base_driver.interrupt(task_id)


class NexusBoardState:
    """Shared state, driver fleet, event bus, and non-blocking DAG runner for the Central Dashboard."""

    def __init__(
        self,
        db_path: str | None = "nexus_board.db",
        ledger_id: str = "board_main",
        working_dir: str | None = None,
        artifact_dir: str | None = None,
        brain_root: str | None = None,
        skill_db_path: str | None = None,
        max_events: int = 500,
    ) -> None:
        self.working_dir = working_dir or os.getcwd()
        self.artifact_dir = artifact_dir or os.path.join(self.working_dir, ".artifacts")
        self.db_path = db_path
        self.skill_db_path = skill_db_path or _DEFAULT_SKILL_DB_PATH
        self.max_events = max_events
        self.brain_bridge = AgyBrainBridge(brain_root=brain_root)
        self.blackboard = ArtifactBlackboard(storage_dir=self.artifact_dir)

        if db_path:
            parent = os.path.dirname(os.path.abspath(db_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            self.ledger = TaskLedger.load_from_db(db_path, ledger_id)
        else:
            self.ledger = TaskLedger(ledger_id=ledger_id)

        self.worktree_sandbox: GitWorktreeSandbox | None = None
        if os.path.isdir(os.path.join(self.working_dir, ".git")):
            self.worktree_sandbox = GitWorktreeSandbox(repo_dir=self.working_dir)

        self.events: list[dict[str, Any]] = []
        self.sse_subscribers: set[asyncio.Queue[tuple[str, dict[str, Any]]]] = set()
        self._running_tasks: dict[str, asyncio.Task[None]] = {}
        self._schedule_lock = asyncio.Lock()
        self.schedules: dict[str, dict[str, Any]] = {}
        self._scheduler_task: asyncio.Task[None] | None = None
        self._qoder_models_cache: list[dict[str, str]] | None = None
        self._model_probe_task: asyncio.Task[None] | None = None
        self.terminals: dict[str, dict[str, Any]] = {}
        self._init_schedules_table()
        self._load_schedules()

        self.orchestrator = NexusOrchestrator(
            blackboard=self.blackboard,
            ledger=self.ledger,
            event_listener=self._on_agent_event,
            worktree_sandbox=self.worktree_sandbox,
        )
        self._register_default_drivers()

    def _register_default_drivers(self) -> None:
        agy_driver = AgyDualDriver(
            agent_id="agy",
            brain_bridge=self.brain_bridge,
            working_dir=self.working_dir,
            artifact_dir=self.artifact_dir,
        )
        raw_drivers: dict[str, BaseAgentDriver] = {
            "agy": agy_driver,
            "hermes": create_hermes_driver(agent_id="hermes", working_dir=self.working_dir),
            "zcode": create_zcode_driver(agent_id="zcode", working_dir=self.working_dir),
            "workbuddy": create_workbuddy_driver(agent_id="workbuddy", working_dir=self.working_dir),
            "qoder": create_qoder_driver(agent_id="qoder", working_dir=self.working_dir),
            "autoclaw": create_autoclaw_driver(agent_id="autoclaw", working_dir=self.working_dir),
            "autoclaw2": create_autoclaw2_driver(agent_id="autoclaw2", working_dir=self.working_dir),
            "opencode": create_opencode_driver(agent_id="opencode", working_dir=self.working_dir),
            "qianwen": create_qianwen_driver(agent_id="qianwen", working_dir=self.working_dir),
            "gemini": create_gemini_driver(agent_id="gemini", working_dir=self.working_dir),
        }
        for preset, drv in raw_drivers.items():
            if hasattr(drv, "artifact_dir"):
                drv.artifact_dir = self.artifact_dir
            wrapped = _FallbackRoutingDriver(
                preset=preset,
                base_driver=drv,
                working_dir=self.working_dir,
                artifact_dir=self.artifact_dir,
            )
            self.orchestrator.register_driver(wrapped)

    def _on_agent_event(self, event: AgentEvent) -> None:
        node = self.ledger.tasks.get(event.task_id)
        payload = {
            "task_id": event.task_id,
            "agent_id": node.assigned_agent_id if node else event.metadata.get("agent_id", "system"),
            "event_type": event.event_type.value,
            "raw_payload": event.raw_payload,
            "timestamp": event.timestamp,
            "metadata": event.metadata,
        }
        self.events.append(payload)
        if len(self.events) > self.max_events:
            self.events = self.events[-self.max_events :]
        self._broadcast_sse("agent_event", payload)

    def _broadcast_sse(self, event_name: str, data: dict[str, Any]) -> None:
        for queue in list(self.sse_subscribers):
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait((event_name, data))

    @staticmethod
    def serialize_task(node: TaskNode) -> dict[str, Any]:
        return {
            "task_id": node.task_id,
            "assigned_agent_id": node.assigned_agent_id,
            "goal": node.envelope.goal,
            "status": node.status.value,
            "dependencies": list(node.dependencies),
            "attempts": node.attempts,
            "max_retries": node.max_retries,
            "requires_approval": node.requires_approval,
            "approval_prompt": node.approval_prompt,
            "approval_decision": node.approval_decision,
            "use_worktree": node.use_worktree,
            "gate_commands": list(node.gate_commands),
            "error_message": node.error_message,
            "artifacts": [a.model_dump() for a in node.result_artifacts],
            "parameters": dict(node.envelope.parameters),
            "timeout_seconds": node.envelope.timeout_seconds,
        }

    def get_agents_snapshot(self) -> list[dict[str, Any]]:
        """Combine CLI discovery health with registered driver capabilities."""
        discovered = {item["name"]: item for item in discover_local_agents()}
        fleet: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        for agent_id, driver in self.orchestrator.drivers.items():
            seen_ids.add(agent_id)
            probe_name = _CLI_PROBE_ALIAS.get(agent_id, agent_id)
            probe = discovered.get(probe_name, {})
            fleet.append(
                {
                    "agent_id": agent_id,
                    "name": driver.manifest.name,
                    "driver_type": driver.manifest.driver_type,
                    "capabilities": list(driver.manifest.capabilities),
                    "status": probe.get("status", "registered"),
                    "path": probe.get("path", ""),
                }
            )

        for probe_name, item in discovered.items():
            if probe_name not in seen_ids and probe_name not in _CLI_PROBE_ALIAS.values():
                fleet.append(
                    {
                        "agent_id": probe_name,
                        "name": item["label"],
                        "driver_type": "cli",
                        "capabilities": [],
                        "status": item["status"],
                        "path": item["path"],
                    }
                )
        return fleet

    @staticmethod
    def _parse_qoder_models_output(raw: str) -> list[dict[str, str]]:
        items: list[dict[str, str]] = []
        for line in raw.splitlines():
            txt = line.strip()
            if not txt or txt.upper() == "MODEL":
                continue
            m = re.match(r"^(.+?)\s*\(([0-9a-fA-F-]{8,})\)$", txt)
            if m:
                name, mid = m.group(1).strip(), m.group(2).strip()
                items.append({"id": mid, "label": f"{name} (Custom)"})
            else:
                label = "Auto (Qoder 默认路由)" if txt.lower() == "auto" else txt
                items.append({"id": txt, "label": label})
        return items

    def _get_qoder_models(self) -> list[dict[str, str]]:
        return self._qoder_models_cache or DEFAULT_QODER_MODELS

    async def _probe_qoder_models_bg(self) -> None:
        with contextlib.suppress(Exception):
            proc = await asyncio.create_subprocess_exec(
                "qodercli",
                "--list-models",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=8.0)
            if proc.returncode == 0:
                parsed = self._parse_qoder_models_output(out.decode("utf-8", errors="replace"))
                if parsed:
                    self._qoder_models_cache = parsed
                    self._broadcast_sse("state_sync", {"action": "models_refreshed"})

    def get_models_catalog(self) -> dict[str, Any]:
        """Return available models, efforts, modes, and workspace presets for the UI."""
        env_presets = [
            item.strip()
            for item in os.environ.get("NEXUS_WORKSPACE_PRESETS", "").split(os.pathsep)
            if item.strip()
        ]
        raw_presets = [self.working_dir, *env_presets]
        presets: list[str] = []
        for p in raw_presets:
            if p and p not in presets:
                presets.append(p)
        return {
            "agy": DEFAULT_AGY_MODELS,
            "workbuddy": [
                {"id": "auto", "label": "auto (默认路由)"},
                {"id": "glm-5v-turbo", "label": "GLM-5V-Turbo"},
                {"id": "glm-5.1", "label": "GLM-5.1"},
                {"id": "glm-5.0-turbo", "label": "GLM-5.0-Turbo"},
                {"id": "glm-5.0", "label": "GLM-5.0"},
                {"id": "glm-4.7", "label": "GLM-4.7"},
                {"id": "kimi-k2.5", "label": "Kimi K2.5"},
                {"id": "minimax-m2.7", "label": "MiniMax M2.7"},
                {"id": "deepseek-v3-2-volc", "label": "DeepSeek V3.2 Volc"},
            ],
            "qoder": self._get_qoder_models(),
            "gemini": [
                {"id": "gemini-2.5-pro", "label": "Gemini 2.5 Pro"},
                {"id": "gemini-2.5-flash", "label": "Gemini 2.5 Flash"},
                {"id": "gemini-2.5-flash-lite", "label": "Gemini 2.5 Flash Lite"},
            ],
            "hermes": [
                {"id": "anthropic/claude-sonnet-4", "label": "anthropic/claude-sonnet-4"},
                {"id": "anthropic/claude-opus-4", "label": "anthropic/claude-opus-4"},
                {"id": "openai/gpt-5", "label": "openai/gpt-5"},
                {"id": "google/gemini-2.5-pro", "label": "google/gemini-2.5-pro"},
            ],
            "efforts": ["minimal", "low", "medium", "high", "xhigh", "max"],
            "agy_modes": ["auto", "plan", "accept-edits"],
            "zcode_modes": ["yolo", "build", "edit", "plan", "guarded"],
            "workbuddy_modes": ["bypassPermissions", "auto", "acceptEdits", "plan", "default", "dontAsk"],
            "qoder_modes": ["bypass_permissions", "auto", "accept_edits", "default", "dont_ask"],
            "gemini_modes": ["default", "yolo", "sandbox"],
            "workspace_presets": presets,
        }

    def search_skill_vault(self, query: str = "", limit: int = 12) -> list[dict[str, str]]:
        """Query local skill-vault-router SQLite index in read-only mode."""
        if not self.skill_db_path or not os.path.isfile(self.skill_db_path):
            return []
        db_uri = Path(self.skill_db_path).resolve().as_uri() + "?mode=ro"
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(db_uri, uri=True)
            has_skills = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='skills'"
            ).fetchone()
            if not has_skills:
                return []

            rows: list[tuple[Any, ...]] = []
            q_clean = query.strip()
            if q_clean:
                has_fts = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='skills_fts'"
                ).fetchone()
                terms = re.findall(r"[a-zA-Z0-9_\u4e00-\u9fa5]+", q_clean)
                if has_fts and terms:
                    fts_query = " OR ".join(f'"{t}"*' for t in terms)
                    with contextlib.suppress(sqlite3.Error):
                        rows = conn.execute(
                            """
                            SELECT s.name, s.domain, s.blast_radius, s.skill_path, s.description
                            FROM skills_fts
                            JOIN skills s ON skills_fts.rowid = s.rowid
                            WHERE skills_fts MATCH ? AND s.tier = 'active'
                            ORDER BY bm25(skills_fts)
                            LIMIT ?
                            """,
                            (fts_query, limit),
                        ).fetchall()
                if not rows:
                    like = f"%{q_clean}%"
                    rows = conn.execute(
                        """
                        SELECT name, domain, blast_radius, skill_path, description
                        FROM skills
                        WHERE tier = 'active'
                          AND (name LIKE ? OR description LIKE ? OR domain LIKE ?)
                        ORDER BY name
                        LIMIT ?
                        """,
                        (like, like, like, limit),
                    ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT name, domain, blast_radius, skill_path, description
                    FROM skills
                    WHERE tier = 'active'
                    ORDER BY name
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()

            return [
                {
                    "name": str(r[0] or ""),
                    "category": str(r[1] or ""),
                    "safety_tier": str(r[2] or ""),
                    "path": str(r[3] or ""),
                    "description": str(r[4] or ""),
                }
                for r in rows
            ]
        except sqlite3.Error:
            return []
        finally:
            if conn is not None:
                conn.close()

    def _collect_task_media(self, node: TaskNode) -> list[str]:
        """Collect existing image artifact paths from task artifacts and live events."""
        candidates: list[str] = [a.uri for a in node.result_artifacts if a.uri]
        for ev in self.events:
            if ev.get("task_id") != node.task_id:
                continue
            payload = str(ev.get("raw_payload") or "")
            if payload:
                candidates.extend(_IMAGE_PATH_RE.findall(payload))
            meta = ev.get("metadata")
            if isinstance(meta, dict):
                candidates.extend(_IMAGE_PATH_RE.findall(json.dumps(meta, ensure_ascii=False)))

        seen: set[str] = set()
        resolved_media: list[str] = []
        for raw in candidates:
            cleaned = raw.replace("\\\\", "\\").strip().strip("\"'")
            ext = Path(cleaned).suffix.lower()
            if ext not in _IMAGE_MIME_TYPES:
                continue
            p = Path(cleaned)
            if not p.is_file():
                continue
            key = str(p.resolve()).lower()
            if key in seen:
                continue
            seen.add(key)
            resolved_media.append(str(p))
        return resolved_media

    def compute_metrics(self) -> dict[str, Any]:
        """Aggregate task counts, success rate, and per-agent breakdown."""
        total = len(self.ledger.tasks)
        counts = {"pending": 0, "waiting_approval": 0, "running": 0, "completed": 0, "failed": 0}
        by_agent: dict[str, dict[str, int]] = {}
        for node in self.ledger.tasks.values():
            st = node.status.value
            if st in counts:
                counts[st] += 1
            ag = node.assigned_agent_id or "unknown"
            bucket = by_agent.setdefault(ag, {"total": 0, "completed": 0, "failed": 0, "running": 0})
            bucket["total"] += 1
            if st in ("completed", "failed", "running"):
                bucket[st] += 1
        finished = counts["completed"] + counts["failed"]
        success_rate = round((counts["completed"] / finished) * 100, 1) if finished else 100.0
        return {
            "total": total,
            **counts,
            "success_rate": success_rate,
            "by_agent": by_agent,
        }

    def read_artifact_file(self, raw_path: str) -> tuple[bytes, str]:
        """Safely read an image artifact from allowed workspace/artifact directories."""
        if not raw_path:
            raise ValueError("Missing path parameter")
        target = Path(raw_path).expanduser().resolve()
        ext = target.suffix.lower()
        if ext not in _IMAGE_MIME_TYPES:
            raise ValueError(f"Unsupported media extension: {ext or '(none)'}")

        allowed_roots: list[Path] = [
            Path(self.working_dir).resolve(),
            Path(self.artifact_dir).resolve(),
            Path.cwd().resolve(),
        ]
        for extra_root in os.environ.get("NEXUS_ALLOWED_ARTIFACT_ROOTS", "").split(os.pathsep):
            if extra_root.strip():
                with contextlib.suppress(OSError):
                    allowed_roots.append(Path(extra_root.strip()).expanduser().resolve())
        for node in self.ledger.tasks.values():
            wd = node.envelope.parameters.get("working_dir")
            if wd:
                with contextlib.suppress(OSError):
                    allowed_roots.append(Path(str(wd)).resolve())

        if not any(target == root or root in target.parents for root in allowed_roots):
            raise ValueError("Path is outside allowed workspace directories")
        if not target.is_file():
            raise FileNotFoundError(f"Artifact file not found: {target}")
        return target.read_bytes(), _IMAGE_MIME_TYPES[ext]

    async def get_git_diff(self, working_dir: str | None = None) -> dict[str, Any]:
        """Return git branch, short status, and unified diff for a workspace."""
        target_dir = str(Path(working_dir or self.working_dir).expanduser())
        if not Path(target_dir).is_dir():
            raise ValueError(f"Working directory does not exist: {target_dir}")

        async def _run_git(*args: str) -> tuple[int, str]:
            proc = await asyncio.create_subprocess_exec(
                "git",
                "-C",
                target_dir,
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), timeout=5.0)
            except asyncio.TimeoutError:
                proc.kill()
                return 124, "git command timed out"
            return proc.returncode or 0, out.decode("utf-8", errors="replace")

        rc_branch, branch_out = await _run_git("rev-parse", "--abbrev-ref", "HEAD")
        if rc_branch != 0:
            return {
                "working_dir": target_dir,
                "is_git_repo": False,
                "branch": "",
                "status_lines": [],
                "diff": branch_out.strip(),
                "truncated": False,
            }
        _, status_out = await _run_git("status", "--short")
        _, diff_out = await _run_git("diff", "--no-color")
        max_chars = 60_000
        truncated = len(diff_out) > max_chars
        return {
            "working_dir": target_dir,
            "is_git_repo": True,
            "branch": branch_out.strip(),
            "status_lines": [line for line in status_out.splitlines() if line.strip()],
            "diff": diff_out[:max_chars] if truncated else diff_out,
            "truncated": truncated,
        }

    def _init_schedules_table(self) -> None:
        if not self.db_path:
            return
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schedules (
                    schedule_id TEXT PRIMARY KEY,
                    ledger_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    goal TEXT NOT NULL,
                    interval_seconds INTEGER NOT NULL,
                    working_dir TEXT,
                    parameters_json TEXT,
                    enabled INTEGER DEFAULT 1,
                    last_run_at REAL,
                    next_run_at REAL,
                    run_count INTEGER DEFAULT 0
                )
                """
            )
            conn.commit()

    def _load_schedules(self) -> None:
        if not self.db_path:
            return
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT schedule_id, name, agent_id, goal, interval_seconds, working_dir,
                       parameters_json, enabled, last_run_at, next_run_at, run_count
                FROM schedules WHERE ledger_id = ?
                """,
                (self.ledger.ledger_id,),
            ).fetchall()
            for r in rows:
                self.schedules[r[0]] = {
                    "schedule_id": r[0],
                    "name": r[1],
                    "agent_id": r[2],
                    "goal": r[3],
                    "interval_seconds": int(r[4]),
                    "working_dir": r[5] or self.working_dir,
                    "parameters": json.loads(r[6]) if r[6] else {},
                    "enabled": bool(r[7]),
                    "last_run_at": r[8],
                    "next_run_at": r[9],
                    "run_count": int(r[10] or 0),
                }

    def _persist_schedule(self, rec: dict[str, Any]) -> None:
        if not self.db_path:
            return
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO schedules (
                    schedule_id, ledger_id, name, agent_id, goal, interval_seconds,
                    working_dir, parameters_json, enabled, last_run_at, next_run_at, run_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["schedule_id"],
                    self.ledger.ledger_id,
                    rec["name"],
                    rec["agent_id"],
                    rec["goal"],
                    int(rec["interval_seconds"]),
                    rec.get("working_dir") or self.working_dir,
                    json.dumps(rec.get("parameters") or {}),
                    1 if rec.get("enabled", True) else 0,
                    rec.get("last_run_at"),
                    rec.get("next_run_at"),
                    int(rec.get("run_count") or 0),
                ),
            )
            conn.commit()

    def create_fact(self, content: str, source_agent: str = "human") -> dict[str, Any]:
        text = str(content or "").strip()
        if not text:
            raise ValueError("'content' is required")
        fact = self.ledger.record_fact(content=text, source_agent=source_agent or "human")
        self._broadcast_sse("state_sync", {"action": "fact_created", "fact_id": fact.fact_id})
        return fact.model_dump()

    def update_fact(self, fact_id: str, content: str) -> dict[str, Any]:
        text = str(content or "").strip()
        if not text:
            raise ValueError("'content' is required")
        fact = self.ledger.update_fact(fact_id=fact_id, content=text)
        self._broadcast_sse("state_sync", {"action": "fact_updated", "fact_id": fact_id})
        return fact.model_dump()

    def delete_fact(self, fact_id: str) -> bool:
        removed = self.ledger.delete_fact(fact_id)
        if removed:
            self._broadcast_sse("state_sync", {"action": "fact_deleted", "fact_id": fact_id})
        return removed

    def create_schedule(self, payload: dict[str, Any]) -> dict[str, Any]:
        goal = str(payload.get("goal") or "").strip()
        if not goal:
            raise ValueError("'goal' is required")
        interval = max(10, int(payload.get("interval_seconds") or 300))
        sid = f"sched_{str(uuid.uuid4())[:6]}"
        now = time.time()
        rec = {
            "schedule_id": sid,
            "name": str(payload.get("name") or goal[:28]).strip(),
            "agent_id": str(payload.get("agent_id") or "hermes").strip(),
            "goal": goal,
            "interval_seconds": interval,
            "working_dir": str(payload.get("working_dir") or self.working_dir).strip(),
            "parameters": dict(payload.get("parameters") or {}),
            "enabled": bool(payload.get("enabled", True)),
            "last_run_at": None,
            "next_run_at": now + interval,
            "run_count": 0,
        }
        self.schedules[sid] = rec
        self._persist_schedule(rec)
        self._broadcast_sse("state_sync", {"action": "schedule_created", "schedule_id": sid})
        return rec

    def toggle_schedule(self, schedule_id: str, enabled: bool | None = None) -> dict[str, Any]:
        rec = self.schedules.get(schedule_id)
        if rec is None:
            raise KeyError(f"Schedule '{schedule_id}' not found")
        rec["enabled"] = (not rec["enabled"]) if enabled is None else bool(enabled)
        if rec["enabled"]:
            rec["next_run_at"] = time.time() + int(rec["interval_seconds"])
        self._persist_schedule(rec)
        self._broadcast_sse("state_sync", {"action": "schedule_toggled", "schedule_id": schedule_id})
        return rec

    def delete_schedule(self, schedule_id: str) -> bool:
        if schedule_id not in self.schedules:
            return False
        self.schedules.pop(schedule_id, None)
        if self.db_path:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "DELETE FROM schedules WHERE schedule_id = ? AND ledger_id = ?",
                    (schedule_id, self.ledger.ledger_id),
                )
                conn.commit()
        self._broadcast_sse("state_sync", {"action": "schedule_deleted", "schedule_id": schedule_id})
        return True

    async def run_schedule_now(self, schedule_id: str) -> dict[str, Any]:
        rec = self.schedules.get(schedule_id)
        if rec is None:
            raise KeyError(f"Schedule '{schedule_id}' not found")
        now = time.time()
        rec["last_run_at"] = now
        rec["next_run_at"] = now + int(rec["interval_seconds"])
        rec["run_count"] = int(rec.get("run_count") or 0) + 1
        self._persist_schedule(rec)
        task_dict = await self.submit_direct_task(
            {
                "task_id": f"{schedule_id}_{rec['run_count']}",
                "assigned_agent_id": rec["agent_id"],
                "goal": rec["goal"],
                "working_dir": rec.get("working_dir") or self.working_dir,
                "parameters": dict(rec.get("parameters") or {}),
                "auto_run": True,
            }
        )
        return {"schedule": rec, "task": task_dict}

    async def trigger_webhook(self, payload: dict[str, Any]) -> dict[str, Any]:
        goal = str(payload.get("goal") or "").strip()
        if not goal:
            raise ValueError("'goal' is required")
        source = str(payload.get("source") or "webhook").strip()
        params = dict(payload.get("parameters") or {})
        params["trigger_source"] = source
        return await self.submit_direct_task(
            {
                "task_id": str(payload.get("task_id") or f"wh_{str(uuid.uuid4())[:6]}"),
                "assigned_agent_id": str(payload.get("agent_id") or payload.get("assigned_agent_id") or "agy"),
                "goal": f"[Webhook:{source}] {goal}",
                "working_dir": payload.get("working_dir") or self.working_dir,
                "parameters": params,
                "requires_approval": bool(payload.get("requires_approval", False)),
                "auto_run": bool(payload.get("auto_run", True)),
            }
        )

    def _serialize_terminals(self) -> list[dict[str, Any]]:
        out = []
        for sid, info in self.terminals.items():
            proc = info.get("proc")
            running = proc is not None and proc.returncode is None
            out.append(
                {
                    "session_id": sid,
                    "shell": info["shell"],
                    "working_dir": info["working_dir"],
                    "running": running,
                    "output": "".join(info["chunks"]),
                }
            )
        return out

    async def start_terminal(self, payload: dict[str, Any]) -> dict[str, Any]:
        default_shell = "powershell" if os.name == "nt" else "bash"
        shell_kind = str(payload.get("shell") or default_shell).strip()
        work_dir = str(payload.get("working_dir") or self.working_dir).strip()
        if not os.path.isdir(work_dir):
            raise ValueError(f"Working directory does not exist: {work_dir}")
        custom_cmd = str(payload.get("command") or "").strip()

        if custom_cmd:
            argv = shlex.split(custom_cmd, posix=(os.name != "nt"))
        elif shell_kind == "cmd":
            argv = ["cmd.exe", "/Q", "/K"]
        elif shell_kind == "bash":
            argv = ["bash"]
        elif shell_kind == "sh":
            argv = ["sh"]
        else:
            shell_kind = "powershell"
            argv = ["powershell.exe", "-NoLogo", "-NoProfile", "-NoExit", "-Command", "-"]

        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=work_dir,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        sid = f"term_{str(uuid.uuid4())[:6]}"
        info: dict[str, Any] = {
            "session_id": sid,
            "shell": custom_cmd or shell_kind,
            "working_dir": work_dir,
            "proc": proc,
            "chunks": [f"[{sid}] Started `{ ' '.join(argv) }` in {work_dir}\n"],
            "reader_task": None,
        }

        async def _pump() -> None:
            assert proc.stdout is not None
            try:
                while True:
                    raw = await proc.stdout.read(2048)
                    if not raw:
                        break
                    text = raw.decode("utf-8", errors="replace")
                    info["chunks"].append(text)
                    if len(info["chunks"]) > 300:
                        info["chunks"] = info["chunks"][-300:]
                    self._broadcast_sse("terminal_output", {"session_id": sid, "chunk": text})
            finally:
                rc = await proc.wait()
                end_msg = f"\n[{sid}] Process exited with code {rc}\n"
                info["chunks"].append(end_msg)
                self._broadcast_sse("terminal_output", {"session_id": sid, "chunk": end_msg, "exited": True})

        info["reader_task"] = asyncio.create_task(_pump())
        self.terminals[sid] = info
        self._broadcast_sse("state_sync", {"action": "terminal_started", "session_id": sid})
        return {
            "session_id": sid,
            "shell": info["shell"],
            "working_dir": work_dir,
            "running": True,
            "output": "".join(info["chunks"]),
        }

    async def send_terminal_input(self, session_id: str, text: str, append_newline: bool = True) -> dict[str, Any]:
        info = self.terminals.get(session_id)
        if info is None:
            raise KeyError(f"Terminal '{session_id}' not found")
        proc = info["proc"]
        if proc.returncode is not None or proc.stdin is None:
            raise ValueError(f"Terminal '{session_id}' is not running")
        payload = text + ("\r\n" if (append_newline and os.name == "nt") else ("\n" if append_newline else ""))
        proc.stdin.write(payload.encode("utf-8"))
        await proc.stdin.drain()
        return {"session_id": session_id, "sent": len(payload)}

    async def stop_terminal(self, session_id: str) -> dict[str, Any]:
        info = self.terminals.get(session_id)
        if info is None:
            raise KeyError(f"Terminal '{session_id}' not found")
        proc = info["proc"]
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
        reader_task = info.get("reader_task")
        if reader_task is not None and not reader_task.done():
            reader_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader_task
        self._broadcast_sse("state_sync", {"action": "terminal_stopped", "session_id": session_id})
        return {"session_id": session_id, "running": False}

    def start_background_loops(self) -> None:
        if self._scheduler_task is None or self._scheduler_task.done():
            self._scheduler_task = asyncio.create_task(self._scheduler_loop())
        if self._qoder_models_cache is None and (self._model_probe_task is None or self._model_probe_task.done()):
            self._model_probe_task = asyncio.create_task(self._probe_qoder_models_bg())

    async def _scheduler_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(2.0)
                now = time.time()
                due_ids = [
                    sid
                    for sid, rec in list(self.schedules.items())
                    if rec.get("enabled") and float(rec.get("next_run_at") or 0) <= now
                ]
                for sid in due_ids:
                    with contextlib.suppress(Exception):
                        await self.run_schedule_now(sid)
            except asyncio.CancelledError:
                break

    def get_state_snapshot(self) -> dict[str, Any]:
        valid_chain, audit_detail = self.ledger.verify_audit_chain()
        tasks_payload = []
        for n in self.ledger.tasks.values():
            item = self.serialize_task(n)
            item["media_files"] = self._collect_task_media(n)
            tasks_payload.append(item)
        return {
            "version": __version__,
            "working_dir": self.working_dir,
            "ledger_id": self.ledger.ledger_id,
            "audit": {
                "valid": valid_chain,
                "detail": audit_detail,
                "checkpoints": len(self.ledger.checkpoints),
            },
            "metrics": self.compute_metrics(),
            "models_catalog": self.get_models_catalog(),
            "agents": self.get_agents_snapshot(),
            "tasks": tasks_payload,
            "facts": [f.model_dump() for f in self.ledger.facts[-50:]],
            "schedules": list(self.schedules.values()),
            "terminals": self._serialize_terminals(),
            "events": list(self.events[-120:]),
            "brain_sessions": self.brain_bridge.list_brain_sessions(limit=15),
        }

    async def schedule_ready_tasks(self) -> list[str]:
        """Launch any ready PENDING tasks in background without blocking HTTP requests."""
        launched: list[str] = []
        async with self._schedule_lock:
            ready = self.ledger.get_ready_tasks()
            for node in ready:
                if node.task_id in self._running_tasks:
                    continue
                bg_task = asyncio.create_task(self._execute_task_bg(node))
                self._running_tasks[node.task_id] = bg_task
                launched.append(node.task_id)
        return launched

    async def _execute_task_bg(self, node: TaskNode) -> None:
        try:
            await self.orchestrator._execute_single_task(node)
        finally:
            self._running_tasks.pop(node.task_id, None)
            self._broadcast_sse("state_sync", {"task_id": node.task_id, "status": node.status.value})
            # Chain any newly unblocked downstream tasks if this node completed
            if node.status == TaskStatus.COMPLETED:
                await self.schedule_ready_tasks()

    def _resolve_skill_context(self, mounted_skills: list[Any]) -> tuple[list[str], str]:
        """Resolve skill names and inject up to 1500 chars of each matching SKILL.md."""
        names: list[str] = []
        blocks: list[str] = []
        for item in mounted_skills:
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip()
                path = str(item.get("path") or "").strip()
            else:
                name = str(item).strip()
                path = ""
            if not name:
                continue
            names.append(name)
            if not path:
                for hit in self.search_skill_vault(name, limit=3):
                    if hit["name"] == name:
                        path = hit["path"]
                        break
            if path and os.path.isfile(path):
                with contextlib.suppress(OSError), open(path, encoding="utf-8", errors="replace") as f:
                    blocks.append(f"### Skill: {name}\n{f.read(1500)}")
        return names, "\n\n".join(blocks)

    async def submit_direct_task(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create and submit a single TaskNode from dashboard API input."""
        goal = str(payload.get("goal") or "").strip()
        if not goal:
            raise ValueError("'goal' is required")

        assigned_agent_id = str(payload.get("assigned_agent_id") or "agy").strip()
        task_id = str(payload.get("task_id") or f"task_{str(uuid.uuid4())[:6]}").strip()
        if task_id in self.ledger.tasks:
            task_id = f"{task_id}_{str(uuid.uuid4())[:4]}"

        params = dict(payload.get("parameters") or {})
        fallback_agent = str(payload.get("fallback_agent") or "").strip()
        if fallback_agent:
            params["fallback_agent"] = fallback_agent
        if payload.get("working_dir"):
            params["working_dir"] = str(payload["working_dir"]).strip()
        elif "working_dir" not in params:
            params["working_dir"] = self.working_dir

        raw_att = payload.get("attachments") or params.get("attachments") or []
        if isinstance(raw_att, str):
            raw_att = [p.strip() for p in re.split(r"[\r\n,]+", raw_att) if p.strip()]
        clean_att = [str(p).strip() for p in raw_att if str(p).strip()]
        input_artifacts: list[Artifact] = []
        if clean_att:
            params["attachments"] = clean_att
            for idx, att_path in enumerate(clean_att, start=1):
                input_artifacts.append(
                    Artifact(
                        artifact_id=f"att_{idx}_{str(uuid.uuid4())[:6]}",
                        name=os.path.basename(att_path) or f"attachment_{idx}",
                        artifact_type="attachment",
                        uri=att_path,
                    )
                )

        raw_skills = payload.get("mounted_skills") or params.get("mounted_skills") or []
        if isinstance(raw_skills, list) and raw_skills:
            skill_names, skill_ctx = self._resolve_skill_context(raw_skills)
            if skill_names:
                params["mounted_skills"] = skill_names
            if skill_ctx:
                params["skills_context"] = skill_ctx

        if payload.get("inject_facts", True) and self.ledger.facts and "facts_context" not in params:
            recent_facts = self.ledger.facts[-15:]
            params["facts_context"] = "\n".join(
                f"- [{f.source_agent}] {f.content}" for f in recent_facts
            )

        node = TaskNode(
            task_id=task_id,
            assigned_agent_id=assigned_agent_id,
            envelope=TaskEnvelope(
                task_id=task_id,
                goal=goal,
                input_artifacts=input_artifacts,
                parameters=params,
                timeout_seconds=int(payload.get("timeout_seconds") or 180),
            ),
            dependencies=[str(d) for d in (payload.get("dependencies") or []) if str(d).strip()],
            max_retries=int(payload.get("max_retries") or 0),
            requires_approval=bool(payload.get("requires_approval", False)),
            approval_prompt=payload.get("approval_prompt")
            or (f"Approve '{assigned_agent_id}' to execute: {goal}" if payload.get("requires_approval") else None),
            use_worktree=bool(payload.get("use_worktree", False)),
            gate_commands=[str(g) for g in (payload.get("gate_commands") or []) if str(g).strip()],
        )
        self.orchestrator.submit_task(node)
        self._broadcast_sse("state_sync", {"task_id": node.task_id, "status": node.status.value})

        if payload.get("auto_run", True):
            await self.schedule_ready_tasks()

        return self.serialize_task(self.ledger.tasks[node.task_id])

    async def _run_foreman_llm(self, foreman_agent: str, objective: str, manifests: list[AgentManifest]) -> list[dict[str, Any]] | None:
        """Invoke a chosen agent driver once as a Foreman to decompose objective into JSON DAG tasks."""
        driver = self.orchestrator.drivers.get(foreman_agent)
        if not driver:
            return None

        agents_info = [
            {"agent_id": m.agent_id, "name": m.name, "capabilities": m.capabilities}
            for m in manifests
        ]
        prompt = (
            "You are the Foreman multi-agent planner. Decompose the user objective into a clean DAG of tasks "
            "assigned across the available agents below. Return ONLY a valid JSON array (no markdown outside JSON).\n\n"
            f"Available agents:\n{json.dumps(agents_info, ensure_ascii=False, indent=2)}\n\n"
            f"Objective: {objective}\n\n"
            'JSON format:\n[{"task_id": "t1", "assigned_agent_id": "agent_id", "goal": "...", "dependencies": []}]'
        )
        foreman_task_id = f"foreman_{str(uuid.uuid4())[:6]}"
        env = TaskEnvelope(
            task_id=foreman_task_id,
            goal=prompt,
            parameters={"working_dir": self.working_dir, "agy_mode": "headless"},
            timeout_seconds=90,
        )

        self._on_agent_event(
            AgentEvent(
                task_id=foreman_task_id,
                event_type=EventType.PROGRESS,
                raw_payload=f"Foreman '{foreman_agent}' compiling DAG for objective: {objective}",
                metadata={"agent_id": foreman_agent},
            )
        )

        completed_payload = ""
        artifact_text = ""
        try:
            async for ev in driver.dispatch(env):
                self._on_agent_event(
                    AgentEvent(
                        task_id=foreman_task_id,
                        event_type=ev.event_type,
                        raw_payload=ev.raw_payload,
                        metadata={**ev.metadata, "agent_id": foreman_agent},
                    )
                )
                if ev.event_type == EventType.ARTIFACT_PRODUCED:
                    art_meta = ev.metadata.get("artifact", {}).get("metadata", {})
                    artifact_text = str(art_meta.get("text") or "")
                elif ev.event_type == EventType.COMPLETED:
                    completed_payload = ev.raw_payload
                elif ev.event_type == EventType.ERROR:
                    return None
        except Exception:
            return None

        raw_text = artifact_text or completed_payload
        start = raw_text.find("[")
        end = raw_text.rfind("]") + 1
        if start == -1 or end <= start:
            return None
        try:
            parsed = json.loads(raw_text[start:end])
        except json.JSONDecodeError:
            return None
        if not isinstance(parsed, list) or not parsed:
            return None
        return [item for item in parsed if isinstance(item, dict) and item.get("goal")]

    async def compile_and_submit_plan(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Use heuristic or Foreman agent to decompose an objective into DAG tasks and submit to ledger."""
        objective = str(payload.get("objective") or "").strip()
        if not objective:
            raise ValueError("'objective' is required")

        foreman_agent = str(payload.get("foreman_agent") or "heuristic").strip()
        requires_approval = bool(payload.get("requires_approval", False))
        use_worktree = bool(payload.get("use_worktree", False))
        auto_run = bool(payload.get("auto_run", True))
        target_work_dir = str(payload.get("working_dir") or self.working_dir).strip()
        manifests = [drv.manifest for drv in self.orchestrator.drivers.values()]
        valid_agent_ids = {m.agent_id for m in manifests}

        planned_items: list[dict[str, Any]] | None = None
        planner_used = "heuristic"
        if foreman_agent != "heuristic" and foreman_agent in self.orchestrator.drivers:
            planned_items = await self._run_foreman_llm(foreman_agent, objective, manifests)
            if planned_items:
                planner_used = foreman_agent
            else:
                self._on_agent_event(
                    AgentEvent(
                        task_id="foreman",
                        event_type=EventType.PROGRESS,
                        raw_payload=f"Foreman '{foreman_agent}' unavailable or non-JSON; falling back to heuristic DAG planner.",
                        metadata={"agent_id": "system"},
                    )
                )

        submitted: list[TaskNode] = []
        if planned_items:
            id_map: dict[str, str] = {}
            prefix = f"dag_{str(uuid.uuid4())[:4]}"
            for idx, item in enumerate(planned_items, start=1):
                orig_id = str(item.get("task_id") or f"step_{idx}")
                new_id = f"{prefix}_{orig_id}"
                while new_id in self.ledger.tasks:
                    new_id = f"{new_id}_{str(uuid.uuid4())[:3]}"
                id_map[orig_id] = new_id

            for idx, item in enumerate(planned_items, start=1):
                orig_id = str(item.get("task_id") or f"step_{idx}")
                new_id = id_map[orig_id]
                assigned = str(item.get("assigned_agent_id") or "agy")
                if assigned not in valid_agent_ids:
                    assigned = "agy" if "agy" in valid_agent_ids else next(iter(valid_agent_ids))
                deps = [id_map.get(str(d), str(d)) for d in (item.get("dependencies") or [])]
                goal = str(item["goal"])
                node = TaskNode(
                    task_id=new_id,
                    assigned_agent_id=assigned,
                    envelope=TaskEnvelope(
                        task_id=new_id,
                        goal=goal,
                        parameters={"working_dir": target_work_dir, "foreman": planner_used},
                    ),
                    dependencies=deps,
                    requires_approval=requires_approval,
                    approval_prompt=f"Approve Foreman '{planner_used}' plan task '{new_id}' ({assigned}): {goal}"
                    if requires_approval
                    else None,
                    use_worktree=use_worktree,
                )
                self.orchestrator.submit_task(node)
                submitted.append(node)
        else:
            planner = NLPlanner(registered_agents=manifests)
            temp_ledger = planner.plan(objective)
            prefix = f"dag_{str(uuid.uuid4())[:4]}"
            id_map = {}
            for orig_id in temp_ledger.tasks:
                new_id = f"{prefix}_{orig_id}"
                while new_id in self.ledger.tasks:
                    new_id = f"{new_id}_{str(uuid.uuid4())[:3]}"
                id_map[orig_id] = new_id

            for orig_id, temp_node in temp_ledger.tasks.items():
                new_id = id_map[orig_id]
                deps = [id_map.get(d, d) for d in temp_node.dependencies]
                node = TaskNode(
                    task_id=new_id,
                    assigned_agent_id=temp_node.assigned_agent_id,
                    envelope=TaskEnvelope(
                        task_id=new_id,
                        goal=temp_node.envelope.goal,
                        parameters={"working_dir": target_work_dir, "foreman": planner_used},
                    ),
                    dependencies=deps,
                    requires_approval=requires_approval,
                    approval_prompt=f"Approve planned task '{new_id}' ({temp_node.assigned_agent_id}): {temp_node.envelope.goal}"
                    if requires_approval
                    else None,
                    use_worktree=use_worktree,
                )
                self.orchestrator.submit_task(node)
                submitted.append(node)

        self._broadcast_sse("state_sync", {"action": "plan_submitted", "count": len(submitted)})
        if auto_run:
            await self.schedule_ready_tasks()

        return {
            "planner_used": planner_used,
            "tasks": [self.serialize_task(self.ledger.tasks[n.task_id]) for n in submitted],
        }

    async def approve_task(self, task_id: str, approved: bool = True, comment: str | None = None, auto_run: bool = True) -> dict[str, Any]:
        node = self.orchestrator.approve_and_resume(task_id=task_id, approved=approved, comment=comment)
        self._broadcast_sse("state_sync", {"task_id": task_id, "status": node.status.value})
        if approved and auto_run:
            await self.schedule_ready_tasks()
        return self.serialize_task(self.ledger.tasks[task_id])

    async def interrupt_task(self, task_id: str) -> dict[str, Any]:
        node = self.ledger.tasks.get(task_id)
        if not node:
            raise KeyError(f"Task '{task_id}' not found")
        driver = self.orchestrator.drivers.get(node.assigned_agent_id)
        if driver:
            await driver.interrupt(task_id)
        bg = self._running_tasks.pop(task_id, None)
        if bg and not bg.done():
            bg.cancel()
        self.ledger.update_task_status(task_id, TaskStatus.CANCELLED, error="Interrupted from Central Dashboard")
        self._broadcast_sse("state_sync", {"task_id": task_id, "status": TaskStatus.CANCELLED.value})
        return self.serialize_task(self.ledger.tasks[task_id])

    def read_task_output(self, task_id: str) -> dict[str, Any]:
        node = self.ledger.tasks.get(task_id)
        if not node:
            raise KeyError(f"Task '{task_id}' not found")
        outputs: list[dict[str, Any]] = []
        for art in node.result_artifacts:
            content = str(art.metadata.get("text") or "")
            if not content and art.uri and os.path.isfile(art.uri):
                with contextlib.suppress(OSError), open(art.uri, encoding="utf-8", errors="replace") as f:
                    content = f.read(65536)
            outputs.append(
                {
                    "artifact_id": art.artifact_id,
                    "name": art.name,
                    "uri": art.uri,
                    "content_hash": art.content_hash,
                    "content": content,
                }
            )
        return {"task_id": task_id, "status": node.status.value, "error_message": node.error_message, "outputs": outputs}

    def clear_finished_tasks(self) -> int:
        """Remove COMPLETED, FAILED, and CANCELLED tasks from active board view without altering audit checkpoints."""
        terminal = {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
        finished_ids = [tid for tid, node in self.ledger.tasks.items() if node.status in terminal]
        if not finished_ids:
            return 0
        for tid in finished_ids:
            self.ledger.tasks.pop(tid, None)
        if self.db_path:
            with sqlite3.connect(self.db_path) as conn:
                conn.executemany(
                    "DELETE FROM tasks WHERE ledger_id = ? AND task_id = ?",
                    [(self.ledger.ledger_id, tid) for tid in finished_ids],
                )
                conn.commit()
        self._broadcast_sse("state_sync", {"action": "tasks_cleared", "count": len(finished_ids)})
        return len(finished_ids)

    async def shutdown(self) -> None:
        """Cancel active background tasks, scheduler, and terminals cleanly on server shutdown."""
        for task_attr in ("_scheduler_task", "_model_probe_task"):
            t = getattr(self, task_attr, None)
            if t is not None and not t.done():
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await t
                setattr(self, task_attr, None)
        for sid in list(self.terminals.keys()):
            with contextlib.suppress(Exception):
                await self.stop_terminal(sid)
        for bg in list(self._running_tasks.values()):
            bg.cancel()
        if self._running_tasks:
            await asyncio.gather(*self._running_tasks.values(), return_exceptions=True)
        self._running_tasks.clear()


class NexusBoardServer:
    """Zero-dependency HTTP/1.1 + SSE server hosting the NexusAgent Central Mission Control UI."""

    def __init__(
        self,
        state: NexusBoardState | None = None,
        host: str = "127.0.0.1",
        port: int = 8765,
    ) -> None:
        self.state = state or NexusBoardState()
        self.host = host
        self.port = port
        self._server: asyncio.AbstractServer | None = None

    @property
    def bound_port(self) -> int:
        if self._server and self._server.sockets:
            return int(self._server.sockets[0].getsockname()[1])
        return self.port

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.bound_port}"

    async def start(self) -> None:
        self.state.start_background_loops()
        self._server = await asyncio.start_server(self._handle_client, self.host, self.port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        await self.state.shutdown()

    async def serve_forever(self) -> None:
        if self._server is None:
            await self.start()
        assert self._server is not None
        async with self._server:
            await self._server.serve_forever()

    @staticmethod
    def _load_ui_html() -> bytes:
        if os.path.isfile(_UI_HTML_PATH):
            with open(_UI_HTML_PATH, "rb") as f:
                return f.read()
        return b"<html><body><h1>NexusAgent Dashboard UI missing</h1></body></html>"

    @staticmethod
    async def _write_response(
        writer: asyncio.StreamWriter,
        status_code: int,
        reason: str,
        body: bytes,
        content_type: str = "application/json; charset=utf-8",
    ) -> None:
        headers = (
            f"HTTP/1.1 {status_code} {reason}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("ascii")
        writer.write(headers + body)
        await writer.drain()

    async def _write_json(
        self,
        writer: asyncio.StreamWriter,
        status_code: int,
        reason: str,
        payload: Any,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        await self._write_response(writer, status_code, reason, body, "application/json; charset=utf-8")

    async def _handle_sse(self, writer: asyncio.StreamWriter) -> None:
        headers = (
            "HTTP/1.1 200 OK\r\n"
            "Content-Type: text/event-stream; charset=utf-8\r\n"
            "Cache-Control: no-cache\r\n"
            "Connection: keep-alive\r\n"
            "X-Accel-Buffering: no\r\n"
            "\r\n"
        ).encode("ascii")
        writer.write(headers)
        writer.write(b"retry: 3000\n\n")
        await writer.drain()

        queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue(maxsize=200)
        self.state.sse_subscribers.add(queue)
        try:
            while True:
                try:
                    event_name, payload = await asyncio.wait_for(queue.get(), timeout=15.0)
                    chunk = f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                except (TimeoutError, asyncio.TimeoutError):
                    chunk = ": keepalive\n\n"
                writer.write(chunk.encode("utf-8"))
                await writer.drain()
        except (ConnectionResetError, BrokenPipeError, OSError, asyncio.CancelledError):
            pass
        finally:
            self.state.sse_subscribers.discard(queue)

    async def _read_request(
        self,
        reader: asyncio.StreamReader,
    ) -> tuple[str, str, dict[str, str], bytes] | None:
        raw_head = bytearray()
        while b"\r\n\r\n" not in raw_head:
            chunk = await asyncio.wait_for(reader.readuntil(b"\n"), timeout=15.0)
            raw_head.extend(chunk)
            if len(raw_head) > 65536:
                raise ValueError("HTTP headers too large")
            if chunk == b"\r\n" or chunk == b"\n":
                break

        head_text = raw_head.decode("utf-8", errors="replace")
        lines = [line.rstrip("\r") for line in head_text.split("\n") if line.strip()]
        if not lines:
            return None

        parts = lines[0].split(" ", 2)
        if len(parts) < 2:
            return None
        method, target = parts[0].upper(), parts[1]

        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        content_length = int(headers.get("content-length") or 0)
        body = b""
        if content_length > 0:
            body = await asyncio.wait_for(reader.readexactly(content_length), timeout=15.0)

        return method, target, headers, body

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        close_writer = True
        try:
            req = await self._read_request(reader)
            if req is None:
                return
            method, target, _headers, body = req
            parsed = urlsplit(target)
            path = parsed.path

            if method == "GET" and path in ("/", "/index.html"):
                await self._write_response(writer, 200, "OK", self._load_ui_html(), "text/html; charset=utf-8")
                return

            if method == "GET" and path == "/api/events":
                close_writer = False
                await self._handle_sse(writer)
                close_writer = True
                return

            if method == "GET" and path == "/api/state":
                await self._write_json(writer, 200, "OK", self.state.get_state_snapshot())
                return

            if method == "GET" and path == "/api/skills":
                q = parse_qs(parsed.query).get("q", [""])[0]
                skills = self.state.search_skill_vault(query=q, limit=15)
                await self._write_json(writer, 200, "OK", {"skills": skills})
                return

            if method == "GET" and path == "/api/artifact-file":
                file_path = parse_qs(parsed.query).get("path", [""])[0]
                try:
                    data, content_type = self.state.read_artifact_file(file_path)
                except FileNotFoundError as err:
                    await self._write_json(writer, 404, "Not Found", {"error": str(err)})
                    return
                except ValueError as err:
                    await self._write_json(writer, 400, "Bad Request", {"error": str(err)})
                    return
                await self._write_response(writer, 200, "OK", data, content_type)
                return

            if method == "GET" and path == "/api/git-diff":
                wd = parse_qs(parsed.query).get("working_dir", [""])[0] or None
                try:
                    diff_payload = await self.state.get_git_diff(wd)
                except ValueError as err:
                    await self._write_json(writer, 400, "Bad Request", {"error": str(err)})
                    return
                await self._write_json(writer, 200, "OK", diff_payload)
                return

            if method == "POST" and path == "/api/tasks/clear":
                cleared = self.state.clear_finished_tasks()
                await self._write_json(writer, 200, "OK", {"cleared": cleared})
                return

            if method == "POST" and path == "/api/facts":
                payload = json.loads(body.decode("utf-8")) if body else {}
                try:
                    fact = self.state.create_fact(
                        content=str(payload.get("content") or ""),
                        source_agent=str(payload.get("source_agent") or "human"),
                    )
                except ValueError as err:
                    await self._write_json(writer, 400, "Bad Request", {"error": str(err)})
                    return
                await self._write_json(writer, 201, "Created", {"fact": fact})
                return

            if method in ("PUT", "POST") and path.startswith("/api/facts/") and path.count("/") == 3:
                fact_id = unquote(path[len("/api/facts/") :]).strip("/")
                payload = json.loads(body.decode("utf-8")) if body else {}
                try:
                    fact = self.state.update_fact(fact_id=fact_id, content=str(payload.get("content") or ""))
                except KeyError as err:
                    await self._write_json(writer, 404, "Not Found", {"error": str(err)})
                    return
                except ValueError as err:
                    await self._write_json(writer, 400, "Bad Request", {"error": str(err)})
                    return
                await self._write_json(writer, 200, "OK", {"fact": fact})
                return

            if method == "DELETE" and path.startswith("/api/facts/") and path.count("/") == 3:
                fact_id = unquote(path[len("/api/facts/") :]).strip("/")
                removed = self.state.delete_fact(fact_id)
                await self._write_json(writer, 200 if removed else 404, "OK" if removed else "Not Found", {"deleted": removed})
                return

            if method == "GET" and path == "/api/schedules":
                await self._write_json(writer, 200, "OK", {"schedules": list(self.state.schedules.values())})
                return

            if method == "POST" and path == "/api/schedules":
                payload = json.loads(body.decode("utf-8")) if body else {}
                try:
                    sched = self.state.create_schedule(payload)
                except ValueError as err:
                    await self._write_json(writer, 400, "Bad Request", {"error": str(err)})
                    return
                await self._write_json(writer, 201, "Created", {"schedule": sched})
                return

            if method == "POST" and path.startswith("/api/schedules/") and path.endswith("/toggle"):
                sid = unquote(path[len("/api/schedules/") : -len("/toggle")]).strip("/")
                payload = json.loads(body.decode("utf-8")) if body else {}
                try:
                    sched = self.state.toggle_schedule(sid, enabled=payload.get("enabled"))
                except KeyError as err:
                    await self._write_json(writer, 404, "Not Found", {"error": str(err)})
                    return
                await self._write_json(writer, 200, "OK", {"schedule": sched})
                return

            if method == "POST" and path.startswith("/api/schedules/") and path.endswith("/run"):
                sid = unquote(path[len("/api/schedules/") : -len("/run")]).strip("/")
                try:
                    res = await self.state.run_schedule_now(sid)
                except KeyError as err:
                    await self._write_json(writer, 404, "Not Found", {"error": str(err)})
                    return
                await self._write_json(writer, 200, "OK", res)
                return

            if method == "DELETE" and path.startswith("/api/schedules/") and path.count("/") == 3:
                sid = unquote(path[len("/api/schedules/") :]).strip("/")
                removed = self.state.delete_schedule(sid)
                await self._write_json(writer, 200 if removed else 404, "OK" if removed else "Not Found", {"deleted": removed})
                return

            if method == "POST" and path == "/api/webhooks/trigger":
                payload = json.loads(body.decode("utf-8")) if body else {}
                try:
                    task_dict = await self.state.trigger_webhook(payload)
                except ValueError as err:
                    await self._write_json(writer, 400, "Bad Request", {"error": str(err)})
                    return
                await self._write_json(writer, 201, "Created", {"task": task_dict})
                return

            if method == "GET" and path == "/api/terminal":
                await self._write_json(writer, 200, "OK", {"terminals": self.state._serialize_terminals()})
                return

            if method == "POST" and path == "/api/terminal/start":
                payload = json.loads(body.decode("utf-8")) if body else {}
                try:
                    term = await self.state.start_terminal(payload)
                except (ValueError, FileNotFoundError) as err:
                    await self._write_json(writer, 400, "Bad Request", {"error": str(err)})
                    return
                await self._write_json(writer, 201, "Created", {"terminal": term})
                return

            if method == "POST" and path.startswith("/api/terminal/") and path.endswith("/input"):
                sid = unquote(path[len("/api/terminal/") : -len("/input")]).strip("/")
                payload = json.loads(body.decode("utf-8")) if body else {}
                try:
                    res = await self.state.send_terminal_input(
                        session_id=sid,
                        text=str(payload.get("text") or ""),
                        append_newline=bool(payload.get("append_newline", True)),
                    )
                except KeyError as err:
                    await self._write_json(writer, 404, "Not Found", {"error": str(err)})
                    return
                except ValueError as err:
                    await self._write_json(writer, 400, "Bad Request", {"error": str(err)})
                    return
                await self._write_json(writer, 200, "OK", res)
                return

            if method == "POST" and path.startswith("/api/terminal/") and path.endswith("/stop"):
                sid = unquote(path[len("/api/terminal/") : -len("/stop")]).strip("/")
                try:
                    res = await self.state.stop_terminal(sid)
                except KeyError as err:
                    await self._write_json(writer, 404, "Not Found", {"error": str(err)})
                    return
                await self._write_json(writer, 200, "OK", res)
                return

            if method == "GET" and path.startswith("/api/brain/"):
                conv_id = unquote(path[len("/api/brain/") :]).strip("/")
                try:
                    steps = self.state.brain_bridge.read_brain_transcript(conv_id)
                except ValueError as err:
                    await self._write_json(writer, 400, "Bad Request", {"error": str(err)})
                    return
                await self._write_json(writer, 200, "OK", {"conversation_id": conv_id, "steps": steps})
                return

            if method == "GET" and path.startswith("/api/tasks/") and path.endswith("/output"):
                task_id = unquote(path[len("/api/tasks/") : -len("/output")]).strip("/")
                try:
                    out = self.state.read_task_output(task_id)
                except KeyError as err:
                    await self._write_json(writer, 404, "Not Found", {"error": str(err)})
                    return
                await self._write_json(writer, 200, "OK", out)
                return

            if method == "POST" and path == "/api/tasks":
                payload = json.loads(body.decode("utf-8")) if body else {}
                try:
                    task_dict = await self.state.submit_direct_task(payload)
                except ValueError as err:
                    await self._write_json(writer, 400, "Bad Request", {"error": str(err)})
                    return
                await self._write_json(writer, 201, "Created", {"task": task_dict})
                return

            if method == "POST" and path == "/api/plan":
                payload = json.loads(body.decode("utf-8")) if body else {}
                try:
                    plan_result = await self.state.compile_and_submit_plan(payload)
                except ValueError as err:
                    await self._write_json(writer, 400, "Bad Request", {"error": str(err)})
                    return
                await self._write_json(writer, 201, "Created", plan_result)
                return

            if method == "POST" and path.startswith("/api/tasks/") and path.endswith("/approve"):
                task_id = unquote(path[len("/api/tasks/") : -len("/approve")]).strip("/")
                payload = json.loads(body.decode("utf-8")) if body else {}
                try:
                    task_dict = await self.state.approve_task(
                        task_id=task_id,
                        approved=bool(payload.get("approved", True)),
                        comment=payload.get("comment"),
                        auto_run=bool(payload.get("auto_run", True)),
                    )
                except KeyError as err:
                    await self._write_json(writer, 404, "Not Found", {"error": str(err)})
                    return
                except ValueError as err:
                    await self._write_json(writer, 400, "Bad Request", {"error": str(err)})
                    return
                await self._write_json(writer, 200, "OK", {"task": task_dict})
                return

            if method == "POST" and path.startswith("/api/tasks/") and path.endswith("/interrupt"):
                task_id = unquote(path[len("/api/tasks/") : -len("/interrupt")]).strip("/")
                try:
                    task_dict = await self.state.interrupt_task(task_id)
                except KeyError as err:
                    await self._write_json(writer, 404, "Not Found", {"error": str(err)})
                    return
                await self._write_json(writer, 200, "OK", {"task": task_dict})
                return

            if method == "POST" and path == "/api/run":
                launched = await self.state.schedule_ready_tasks()
                await self._write_json(writer, 200, "OK", {"launched": launched})
                return

            await self._write_json(writer, 404, "Not Found", {"error": f"Route not found: {method} {path}"})
        except (asyncio.IncompleteReadError, TimeoutError, asyncio.TimeoutError, ConnectionResetError):
            pass
        except Exception as exc:
            with contextlib.suppress(Exception):
                await self._write_json(writer, 500, "Internal Server Error", {"error": str(exc)})
        finally:
            if close_writer:
                writer.close()
                with contextlib.suppress(Exception):
                    await writer.wait_closed()
