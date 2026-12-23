"""Declarative multi-agent workflow runner supporting DAG pipelines and Arena competitions."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import uuid
from collections import deque
from typing import Any, Literal

from pydantic import BaseModel, Field

from nexus_agent.cli import build_driver_preset
from nexus_agent.core.blackboard import ArtifactBlackboard
from nexus_agent.core.orchestrator import NexusOrchestrator
from nexus_agent.models.envelope import TaskEnvelope
from nexus_agent.models.ledger import TaskLedger, TaskNode, TaskStatus
from nexus_agent.sandbox.worktree import GitWorktreeSandbox

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib


class WorkflowTaskSpec(BaseModel):
    """A single node in a declarative DAG workflow."""

    id: str
    agent: str
    goal: str
    depends_on: list[str] = Field(default_factory=list)
    fallback: str | None = None
    model: str | None = None
    command_template: str | None = None
    executable: str | None = None
    timeout_seconds: int = 180
    max_retries: int = 0
    use_worktree: bool | None = None
    gate_commands: list[str] | None = None
    requires_approval: bool = False
    approval_prompt: str | None = None
    system_prompt: str | None = None


class WorkflowSpec(BaseModel):
    """Workflow definition loaded from a TOML or JSON file."""

    name: str = "nexus_workflow"
    mode: Literal["dag", "arena"] = "dag"
    working_dir: str | None = None
    db_path: str | None = None
    ledger_id: str | None = None
    use_worktree: bool = False
    default_gate_commands: list[str] = Field(default_factory=list)
    tasks: list[WorkflowTaskSpec] = Field(default_factory=list)

    # Arena-specific options
    goal: str | None = None
    agents: list[str] = Field(default_factory=list)
    gate_commands: list[str] = Field(default_factory=list)
    timeout_seconds: int = 180


def load_workflow_spec(path: str) -> WorkflowSpec:
    """Load a WorkflowSpec from a ``.toml`` or ``.json`` file."""
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Workflow file not found: {path}")
    lower = path.lower()
    if lower.endswith(".toml"):
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    elif lower.endswith(".json"):
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    else:
        raise ValueError(f"Unsupported workflow file extension: '{path}' (expected .toml or .json)")
    return WorkflowSpec(**raw)


def _detect_cycle(task_ids: list[str], edges: dict[str, list[str]]) -> list[str]:
    """Return the list of nodes participating in a cycle using Kahn's topological sort."""
    indegree = {tid: 0 for tid in task_ids}
    for tid, deps in edges.items():
        for dep in deps:
            if dep in indegree:
                indegree[tid] += 1
    queue = deque(sorted(tid for tid, deg in indegree.items() if deg == 0))
    processed = 0
    while queue:
        tid = queue.popleft()
        processed += 1
        for dependent, deps in edges.items():
            if tid in deps:
                indegree[dependent] -= 1
                if indegree[dependent] == 0:
                    queue.append(dependent)
    return [] if processed == len(task_ids) else [tid for tid, deg in indegree.items() if deg > 0]


def validate_workflow_spec(
    spec: WorkflowSpec,
    config_path: str | None = None,
    working_dir: str | None = None,
) -> list[str]:
    """Validate IDs, dependencies, DAG acyclicity, arena requirements, and agent resolution."""
    errors: list[str] = []
    agents_to_check: set[str] = set()
    resolved_working_dir = spec.working_dir or working_dir

    if spec.mode == "arena":
        if not (spec.goal or "").strip():
            errors.append("Arena mode requires a non-empty 'goal'")
        if not spec.agents:
            errors.append("Arena mode requires at least one agent in 'agents'")
        if len(set(spec.agents)) != len(spec.agents):
            errors.append("Arena mode contains duplicate agent names")
        agents_to_check.update(spec.agents)
    else:
        if not spec.tasks:
            errors.append("DAG mode requires at least one task in 'tasks'")
        ids = [task.id for task in spec.tasks]
        if len(set(ids)) != len(ids):
            errors.append("Duplicate task id detected in DAG tasks")
        id_set = set(ids)
        for task in spec.tasks:
            for dep in task.depends_on:
                if dep not in id_set:
                    errors.append(f"Task '{task.id}' depends on unknown task '{dep}'")
            agents_to_check.add(task.agent)
            if task.fallback:
                agents_to_check.add(task.fallback)
        cycle = _detect_cycle(ids, {task.id: list(task.depends_on) for task in spec.tasks})
        if cycle:
            errors.append(f"Cyclic dependency detected in DAG: {', '.join(sorted(cycle))}")

    for agent_name in sorted(agents_to_check):
        template = next(
            (t.command_template for t in spec.tasks if t.agent == agent_name and t.command_template),
            None,
        )
        try:
            build_driver_preset(
                agent_name,
                command_template=template,
                working_dir=resolved_working_dir,
                config_path=config_path,
            )
        except (ValueError, OSError) as exc:
            errors.append(f"Agent '{agent_name}' cannot be resolved: {exc}")

    return errors


def _build_agent_driver(
    agent_name: str,
    *,
    working_dir: str,
    artifact_dir: str,
    config_path: str | None = None,
    command_template: str | None = None,
    executable: str | None = None,
    model: str | None = None,
    fallback: str | None = None,
) -> Any:
    """Build primary driver and optional fallback driver for a workflow task."""
    fallback_driver = None
    if fallback:
        fallback_driver = build_driver_preset(
            preset=fallback,
            agent_id=f"{fallback}_fallback",
            working_dir=working_dir,
            artifact_dir=artifact_dir,
            config_path=config_path,
        )
    return build_driver_preset(
        preset=agent_name,
        agent_id=agent_name,
        executable=executable,
        command_template=command_template,
        working_dir=working_dir,
        artifact_dir=artifact_dir,
        fallback_driver=fallback_driver,
        config_path=config_path,
        model=model,
    )


async def execute_workflow(
    spec: WorkflowSpec,
    *,
    working_dir: str | None = None,
    db_path: str | None = None,
    config_path: str | None = None,
    artifact_dir: str | None = None,
) -> dict[str, Any]:
    """Execute a DAG or Arena workflow and return a structured summary."""
    work_dir = os.path.abspath(spec.working_dir or working_dir or os.getcwd())
    errors = validate_workflow_spec(spec, config_path=config_path, working_dir=work_dir)
    if errors:
        raise ValueError("Invalid workflow specification: " + "; ".join(errors))

    resolved_db = db_path or spec.db_path
    art_dir = artifact_dir or os.path.join(tempfile.gettempdir(), "nexus_workflow_artifacts")
    ledger_id = spec.ledger_id or f"wf_{spec.mode}_{str(uuid.uuid4())[:8]}"
    ledger = TaskLedger(ledger_id=ledger_id, db_path=resolved_db)

    merge_gates: dict[str, dict[str, Any]] = {}
    first_seen: dict[str, float] = {}
    last_seen: dict[str, float] = {}

    def _collect_event(event: Any) -> None:
        now = time.monotonic()
        first_seen.setdefault(event.task_id, now)
        last_seen[event.task_id] = now
        gate = event.metadata.get("merge_gate")
        if isinstance(gate, dict):
            merge_gates[event.task_id] = gate

    nodes: list[TaskNode] = []
    agent_labels: dict[str, str] = {}
    driver_cache: dict[tuple[Any, ...], Any] = {}
    drivers_to_register: dict[str, Any] = {}

    if spec.mode == "dag":
        for task in spec.tasks:
            cache_key = (task.agent, task.command_template, task.executable, task.model, task.fallback)
            if cache_key not in driver_cache:
                driver_cache[cache_key] = _build_agent_driver(
                    task.agent,
                    working_dir=work_dir,
                    artifact_dir=art_dir,
                    config_path=config_path,
                    command_template=task.command_template,
                    executable=task.executable,
                    model=task.model,
                    fallback=task.fallback,
                )
            driver = driver_cache[cache_key]
            driver_key = driver.agent_id
            if driver_key in drivers_to_register and drivers_to_register[driver_key] is not driver:
                driver_key = f"{task.agent}__{task.id}"
            drivers_to_register[driver_key] = driver
            agent_labels[task.id] = task.agent
            gate_cmds = task.gate_commands if task.gate_commands is not None else list(spec.default_gate_commands)
            use_wt = bool(task.use_worktree if task.use_worktree is not None else spec.use_worktree)
            params: dict[str, Any] = {"working_dir": work_dir}
            if gate_cmds:
                params["gate_commands"] = gate_cmds
            if task.system_prompt:
                params["system_prompt"] = task.system_prompt
            nodes.append(
                TaskNode(
                    task_id=task.id,
                    assigned_agent_id=driver_key,
                    envelope=TaskEnvelope(
                        task_id=task.id,
                        goal=task.goal,
                        parameters=params,
                        timeout_seconds=task.timeout_seconds,
                    ),
                    dependencies=list(task.depends_on),
                    max_retries=task.max_retries,
                    requires_approval=task.requires_approval,
                    approval_prompt=task.approval_prompt,
                    use_worktree=use_wt,
                    gate_commands=gate_cmds,
                )
            )
    else:
        goal = spec.goal or ""
        gate_cmds = spec.gate_commands or list(spec.default_gate_commands)
        for idx, agent_name in enumerate(spec.agents):
            task_id = f"arena_{idx}_{agent_name}"
            driver = _build_agent_driver(
                agent_name,
                working_dir=work_dir,
                artifact_dir=art_dir,
                config_path=config_path,
            )
            drivers_to_register[driver.agent_id] = driver
            agent_labels[task_id] = agent_name
            params = {
                "working_dir": work_dir,
                "auto_merge": False,
                "use_worktree": True,
                "gate_commands": gate_cmds,
            }
            nodes.append(
                TaskNode(
                    task_id=task_id,
                    assigned_agent_id=driver.agent_id,
                    envelope=TaskEnvelope(
                        task_id=task_id,
                        goal=goal,
                        parameters=params,
                        timeout_seconds=spec.timeout_seconds,
                    ),
                    use_worktree=True,
                    gate_commands=gate_cmds,
                )
            )

    sandbox = GitWorktreeSandbox(repo_dir=work_dir) if any(node.use_worktree for node in nodes) else None
    orch = NexusOrchestrator(
        blackboard=ArtifactBlackboard(storage_dir=art_dir),
        ledger=ledger,
        event_listener=_collect_event,
        worktree_sandbox=sandbox,
    )
    for key, driver in drivers_to_register.items():
        orch.drivers[key] = driver
    for node in nodes:
        orch.submit_task(node)

    final_ledger = await orch.run_until_complete()
    audit_valid, audit_detail = final_ledger.verify_audit_chain()

    if final_ledger.has_waiting_approvals():
        status = "waiting_approval"
    elif all(n.status == TaskStatus.COMPLETED for n in final_ledger.tasks.values()):
        status = "completed"
    else:
        status = "failed"

    task_details: dict[str, Any] = {}
    for tid, node in final_ledger.tasks.items():
        duration = max(0.0, last_seen.get(tid, 0.0) - first_seen.get(tid, 0.0))
        task_details[tid] = {
            "agent": agent_labels.get(tid, node.assigned_agent_id),
            "status": node.status.value,
            "error": node.error_message,
            "duration_seconds": round(duration, 3),
            "artifacts": [a.model_dump() for a in node.result_artifacts],
            "merge_gate": merge_gates.get(tid),
        }

    summary: dict[str, Any] = {
        "name": spec.name,
        "ledger_id": final_ledger.ledger_id,
        "mode": spec.mode,
        "audit_valid": audit_valid,
        "audit_detail": audit_detail,
        "status": status,
        "tasks": task_details,
    }

    if spec.mode == "arena":
        rankings = []
        for tid, detail in task_details.items():
            gate = detail.get("merge_gate") or {}
            branch = str(gate.get("branch", ""))
            rankings.append(
                {
                    "task_id": tid,
                    "agent": detail["agent"],
                    "branch": branch,
                    "status": detail["status"],
                    "gate_passed": bool(gate.get("gate_passed", False)),
                    "duration_seconds": detail["duration_seconds"],
                    "diff_stat": str(gate.get("diff_stat", "")),
                    "error": detail["error"],
                    "suggested_merge_command": f"git merge --no-ff {branch}" if branch else "",
                }
            )
        rankings.sort(key=lambda r: (not r["gate_passed"], r["status"] != "completed", r["duration_seconds"]))
        winner = next((r for r in rankings if r["gate_passed"]), None)
        summary["rankings"] = rankings
        summary["suggested_merge_command"] = winner["suggested_merge_command"] if winner else ""
        if winner is not None:
            summary["status"] = "completed"

    return summary
