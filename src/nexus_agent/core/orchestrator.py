"""NexusOrchestrator: dynamic dual-loop heterogeneous agent coordinator.

Integrated with SkillRegistry on-demand mounting and BudgetCircuitBreaker limits.
"""

from __future__ import annotations

import asyncio
import inspect
import os
from collections.abc import Awaitable, Callable

from nexus_agent.core.blackboard import ArtifactBlackboard
from nexus_agent.drivers.base import BaseAgentDriver
from nexus_agent.guardrails.budget import BudgetCircuitBreaker, BudgetExceededError
from nexus_agent.models.envelope import AgentEvent, Artifact, EventType
from nexus_agent.models.ledger import TaskLedger, TaskNode, TaskStatus
from nexus_agent.sandbox.worktree import GitWorktreeSandbox
from nexus_agent.skills.skill_registry import SkillRegistry


class NexusOrchestrator:
    """Central orchestrator managing heterogeneous agent drivers, blackboard, skills, sandboxes, and HITL."""

    def __init__(
        self,
        blackboard: ArtifactBlackboard | None = None,
        ledger: TaskLedger | None = None,
        skill_registry: SkillRegistry | None = None,
        circuit_breaker: BudgetCircuitBreaker | None = None,
        event_listener: Callable[[AgentEvent], None] | None = None,
        worktree_sandbox: GitWorktreeSandbox | None = None,
        on_task_completed: (
            Callable[[TaskNode, TaskLedger], list[TaskNode] | Awaitable[list[TaskNode]]] | None
        ) = None,
    ) -> None:
        self.blackboard = blackboard or ArtifactBlackboard()
        self.ledger = ledger or TaskLedger()
        self.skill_registry = skill_registry
        self.circuit_breaker = circuit_breaker
        self.drivers: dict[str, BaseAgentDriver] = {}
        self.event_listener = event_listener
        self.worktree_sandbox = worktree_sandbox
        self.on_task_completed = on_task_completed

    def register_driver(self, driver: BaseAgentDriver) -> None:
        """Register an agent driver to the orchestrator."""
        self.drivers[driver.agent_id] = driver

    def submit_task(self, task: TaskNode) -> None:
        """Submit a task node to the ledger."""
        if self.circuit_breaker:
            self.circuit_breaker.check_task_limit(len(self.ledger.tasks) + 1)
        self.ledger.add_task(task)

    def approve_and_resume(
        self,
        task_id: str,
        approved: bool = True,
        comment: str | None = None,
    ) -> TaskNode:
        """Record a human approval decision on a paused task before resuming execution."""
        node = self.ledger.resume_task(task_id=task_id, approved=approved, comment=comment)
        decision_word = "APPROVED" if approved else "REJECTED"
        self._emit_event(
            AgentEvent(
                task_id=task_id,
                event_type=EventType.PROGRESS,
                raw_payload=f"Human approval decision: {decision_word}" + (f" ({comment})" if comment else ""),
                metadata={"approval_decision": node.approval_decision},
            )
        )
        return node

    def _emit_event(self, event: AgentEvent) -> None:
        """Safely forward event to registered listener if present."""
        if self.event_listener:
            self.event_listener(event)

    def _handle_task_failure(self, task_node: TaskNode, error_msg: str, artifacts: list[Artifact] | None = None) -> None:
        """Mark task for automatic retry if within max_retries, otherwise mark FAILED."""
        if task_node.attempts <= task_node.max_retries:
            self._emit_event(
                AgentEvent(
                    task_id=task_node.task_id,
                    event_type=EventType.PROGRESS,
                    raw_payload=(
                        f"Task '{task_node.task_id}' failed ({error_msg}); "
                        f"requeueing retry {task_node.attempts}/{task_node.max_retries}"
                    ),
                )
            )
            self.ledger.update_task_status(
                task_node.task_id,
                TaskStatus.PENDING,
                error=error_msg,
            )
            return

        self.ledger.update_task_status(
            task_node.task_id,
            TaskStatus.FAILED,
            artifacts=artifacts,
            error=error_msg,
        )

    async def _run_dynamic_expansion(self, completed_node: TaskNode) -> None:
        """Invoke runtime DAG expansion hook if configured (UFO3 dynamic constellation pattern)."""
        if not self.on_task_completed:
            return
        result = self.on_task_completed(completed_node, self.ledger)
        new_nodes = await result if inspect.isawaitable(result) else result
        if not new_nodes:
            return
        added_ids: list[str] = []
        for new_node in new_nodes:
            self.submit_task(new_node)
            added_ids.append(new_node.task_id)
        self._emit_event(
            AgentEvent(
                task_id=completed_node.task_id,
                event_type=EventType.PROGRESS,
                raw_payload=f"Dynamically expanded DAG with {len(added_ids)} follow-up tasks: {', '.join(added_ids)}",
            )
        )

    async def _execute_single_task(self, task_node: TaskNode) -> None:
        """Execute a single task node via its assigned driver and update state."""
        auto_merge = bool(task_node.envelope.parameters.get("auto_merge", True))
        agent_id = task_node.assigned_agent_id
        driver = self.drivers.get(agent_id)

        if not driver:
            self.ledger.update_task_status(
                task_node.task_id,
                TaskStatus.FAILED,
                error=f"No registered driver found for assigned agent '{agent_id}'",
            )
            return

        # HITL interruption point (LangGraph interrupt pattern)
        if task_node.requires_approval and task_node.approval_decision is None:
            prompt_text = task_node.approval_prompt or f"Approval required before running '{task_node.task_id}': {task_node.envelope.goal}"
            self.ledger.update_task_status(task_node.task_id, TaskStatus.WAITING_APPROVAL)
            self._emit_event(
                AgentEvent(
                    task_id=task_node.task_id,
                    event_type=EventType.PROGRESS,
                    raw_payload=prompt_text,
                    metadata={"approval_required": True, "approval_prompt": prompt_text},
                )
            )
            return

        task_node.attempts += 1

        if self.circuit_breaker:
            try:
                self.circuit_breaker.record_and_check_attempt(task_node.task_id)
            except BudgetExceededError as budget_err:
                self.ledger.update_task_status(
                    task_node.task_id,
                    TaskStatus.FAILED,
                    error=str(budget_err),
                )
                return

        # Dynamically mount applicable skills into envelope
        if self.skill_registry:
            matched_skills = self.skill_registry.resolve_skills(task_node.envelope.goal)
            self.skill_registry.inject_skills_into_envelope(task_node.envelope, matched_skills)

        # Inject and verify input artifacts from completed dependencies
        resolved_artifacts: list[Artifact] = list(task_node.envelope.input_artifacts)
        for dep_id in task_node.dependencies:
            dep_task = self.ledger.tasks.get(dep_id)
            if dep_task and dep_task.result_artifacts:
                for art in dep_task.result_artifacts:
                    if (
                        art.content_hash
                        and os.path.exists(art.uri)
                        and self.blackboard.get_artifact(art.artifact_id)
                        and not self.blackboard.verify_artifact(art.artifact_id)
                    ):
                        self.ledger.update_task_status(
                            task_node.task_id,
                            TaskStatus.FAILED,
                            error=f"Artifact integrity check failed for '{art.name}' ({art.artifact_id})",
                        )
                        return
                    if art.artifact_id not in {a.artifact_id for a in resolved_artifacts}:
                        resolved_artifacts.append(art)
        task_node.envelope.input_artifacts = resolved_artifacts

        use_wt = bool(
            self.worktree_sandbox
            and (task_node.use_worktree or task_node.envelope.parameters.get("use_worktree"))
        )
        prev_working_dir = task_node.envelope.parameters.get("working_dir")
        wt_path: str | None = None
        if use_wt and self.worktree_sandbox:
            try:
                wt_path = await self.worktree_sandbox.prepare(task_node.task_id)
                task_node.envelope.parameters["working_dir"] = wt_path
                self._emit_event(
                    AgentEvent(
                        task_id=task_node.task_id,
                        event_type=EventType.PROGRESS,
                        raw_payload=f"Prepared isolated git worktree at: {wt_path}",
                    )
                )
            except Exception as wt_err:
                self._handle_task_failure(task_node, f"Worktree sandbox preparation failed: {wt_err!s}")
                return

        self.ledger.update_task_status(task_node.task_id, TaskStatus.RUNNING)

        produced_artifacts: list[Artifact] = []
        last_error: str | None = None
        has_completed = False

        try:
            async for event in driver.dispatch(task_node.envelope):
                self._emit_event(event)

                if event.event_type == EventType.ARTIFACT_PRODUCED:
                    art_data = event.metadata.get("artifact")
                    if art_data:
                        artifact = Artifact(**art_data)
                        self.blackboard.register_artifact(artifact)
                        produced_artifacts.append(artifact)

                elif event.event_type == EventType.COMPLETED:
                    has_completed = True

                elif event.event_type == EventType.ERROR:
                    last_error = event.raw_payload

            if has_completed and not last_error:
                if use_wt and self.worktree_sandbox:
                    gate_cmds = task_node.gate_commands or task_node.envelope.parameters.get("gate_commands")
                    merge_res = await self.worktree_sandbox.merge_back(
                        task_node.task_id,
                        verify_commands=gate_cmds,
                        auto_merge=auto_merge,
                    )
                    self._emit_event(
                        AgentEvent(
                            task_id=task_node.task_id,
                            event_type=EventType.PROGRESS,
                            raw_payload=merge_res.summary,
                            metadata={"merge_gate": merge_res.model_dump()},
                        )
                    )
                    if not merge_res.gate_passed or (auto_merge and not merge_res.merged):
                        self._handle_task_failure(
                            task_node,
                            merge_res.summary,
                            artifacts=produced_artifacts,
                        )
                        return
                    if merge_res.merged and merge_res.commit_sha:
                        self.ledger.record_fact(
                            content=f"Merged isolated branch '{merge_res.branch}' at {merge_res.commit_sha[:8]}",
                            source_agent=agent_id,
                        )

                self.ledger.update_task_status(
                    task_node.task_id,
                    TaskStatus.COMPLETED,
                    artifacts=produced_artifacts,
                )
                self.ledger.record_fact(
                    content=f"Task '{task_node.task_id}' finished successfully with {len(produced_artifacts)} artifacts",
                    source_agent=agent_id,
                )
                await self._run_dynamic_expansion(task_node)
            else:
                self._handle_task_failure(
                    task_node,
                    last_error or "Task failed without explicit error payload",
                    artifacts=produced_artifacts,
                )

        except Exception as e:
            self._handle_task_failure(
                task_node,
                f"Driver unhandled exception: {e!s}",
                artifacts=produced_artifacts,
            )
        finally:
            if wt_path and self.worktree_sandbox:
                if prev_working_dir is not None:
                    task_node.envelope.parameters["working_dir"] = prev_working_dir
                else:
                    task_node.envelope.parameters.pop("working_dir", None)
                await self.worktree_sandbox.cleanup(task_node.task_id, delete_branch=auto_merge)

    def _depends_on_waiting_approval(self, task: TaskNode, visited: set[str] | None = None) -> bool:
        """Return True if any transitive dependency is intentionally paused at WAITING_APPROVAL."""
        seen = visited if visited is not None else set()
        if task.task_id in seen:
            return False
        seen.add(task.task_id)
        for dep_id in task.dependencies:
            dep_task = self.ledger.tasks.get(dep_id)
            if not dep_task:
                continue
            if dep_task.status == TaskStatus.WAITING_APPROVAL:
                return True
            if dep_task.status == TaskStatus.PENDING and self._depends_on_waiting_approval(dep_task, seen):
                return True
        return False

    def _fail_blocked_or_deadlocked_tasks(self) -> None:
        """Cascade upstream dependency failures first, preserve paused branches, then flag cyclic deadlocks."""
        terminal_fail = {TaskStatus.FAILED, TaskStatus.CANCELLED}
        while True:
            progressed = False
            for task in self.ledger.tasks.values():
                if task.status != TaskStatus.PENDING:
                    continue
                failed_deps = [
                    dep_id
                    for dep_id in task.dependencies
                    if dep_id not in self.ledger.tasks
                    or self.ledger.tasks[dep_id].status in terminal_fail
                ]
                if failed_deps:
                    self.ledger.update_task_status(
                        task.task_id,
                        TaskStatus.FAILED,
                        error=f"Blocked by failed or missing upstream dependencies: {', '.join(failed_deps)}",
                    )
                    progressed = True
            if not progressed:
                break

        for task in self.ledger.tasks.values():
            if task.status == TaskStatus.PENDING and self._depends_on_waiting_approval(task):
                continue
            if task.status in (TaskStatus.PENDING, TaskStatus.RUNNING):
                self.ledger.update_task_status(
                    task.task_id,
                    TaskStatus.FAILED,
                    error="Deadlock detected: unresolved dependencies or cyclic wait",
                )

    async def run_until_complete(self, max_iterations: int = 100) -> TaskLedger:
        """Run the dual-loop orchestration until all tasks reach terminal state or limits exceeded."""
        iterations = 0

        while not self.ledger.is_finished() and iterations < max_iterations:
            iterations += 1

            if self.circuit_breaker:
                try:
                    self.circuit_breaker.check_elapsed_time()
                except BudgetExceededError as budget_err:
                    for t in self.ledger.tasks.values():
                        if t.status in [TaskStatus.PENDING, TaskStatus.RUNNING]:
                            self.ledger.update_task_status(t.task_id, TaskStatus.FAILED, error=str(budget_err))
                    break

            ready_tasks = self.ledger.get_ready_tasks()

            if not ready_tasks:
                self._fail_blocked_or_deadlocked_tasks()
                break

            await asyncio.gather(*(self._execute_single_task(task) for task in ready_tasks))

        return self.ledger
