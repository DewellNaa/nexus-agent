"""NexusOrchestrator: dynamic dual-loop heterogeneous agent coordinator.

Integrated with SkillRegistry on-demand mounting and BudgetCircuitBreaker limits.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable

from nexus_agent.core.blackboard import ArtifactBlackboard
from nexus_agent.drivers.base import BaseAgentDriver
from nexus_agent.guardrails.budget import BudgetCircuitBreaker, BudgetExceededError
from nexus_agent.models.envelope import AgentEvent, Artifact, EventType
from nexus_agent.models.ledger import TaskLedger, TaskNode, TaskStatus
from nexus_agent.skills.skill_registry import SkillRegistry


class NexusOrchestrator:
    """Central orchestrator managing heterogeneous agent drivers, blackboard, skills, and budget limits."""

    def __init__(
        self,
        blackboard: ArtifactBlackboard | None = None,
        ledger: TaskLedger | None = None,
        skill_registry: SkillRegistry | None = None,
        circuit_breaker: BudgetCircuitBreaker | None = None,
        event_listener: Callable[[AgentEvent], None] | None = None,
    ) -> None:
        self.blackboard = blackboard or ArtifactBlackboard()
        self.ledger = ledger or TaskLedger()
        self.skill_registry = skill_registry
        self.circuit_breaker = circuit_breaker
        self.drivers: dict[str, BaseAgentDriver] = {}
        self.event_listener = event_listener

    def register_driver(self, driver: BaseAgentDriver) -> None:
        """Register an agent driver to the orchestrator."""
        self.drivers[driver.agent_id] = driver

    def submit_task(self, task: TaskNode) -> None:
        """Submit a task node to the ledger."""
        if self.circuit_breaker:
            self.circuit_breaker.check_task_limit(len(self.ledger.tasks) + 1)
        self.ledger.add_task(task)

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

    async def _execute_single_task(self, task_node: TaskNode) -> None:
        """Execute a single task node via its assigned driver and update state."""
        agent_id = task_node.assigned_agent_id
        driver = self.drivers.get(agent_id)

        if not driver:
            self.ledger.update_task_status(
                task_node.task_id,
                TaskStatus.FAILED,
                error=f"No registered driver found for assigned agent '{agent_id}'",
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
                self.ledger.update_task_status(
                    task_node.task_id,
                    TaskStatus.COMPLETED,
                    artifacts=produced_artifacts,
                )
                self.ledger.record_fact(
                    content=f"Task '{task_node.task_id}' finished successfully with {len(produced_artifacts)} artifacts",
                    source_agent=agent_id,
                )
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

    def _fail_blocked_or_deadlocked_tasks(self) -> None:
        """Cascade upstream dependency failures first, then flag true cyclic deadlocks."""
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
