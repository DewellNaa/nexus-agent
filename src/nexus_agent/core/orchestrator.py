"""NexusOrchestrator: dynamic dual-loop heterogeneous agent coordinator.

Integrated with SkillRegistry on-demand mounting and BudgetCircuitBreaker limits.
"""

from __future__ import annotations

import asyncio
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

        # Inject input artifacts from completed dependencies
        resolved_artifacts: list[Artifact] = list(task_node.envelope.input_artifacts)
        for dep_id in task_node.dependencies:
            dep_task = self.ledger.tasks.get(dep_id)
            if dep_task and dep_task.result_artifacts:
                for art in dep_task.result_artifacts:
                    if art.artifact_id not in {a.artifact_id for a in resolved_artifacts}:
                        resolved_artifacts.append(art)
        task_node.envelope.input_artifacts = resolved_artifacts

        self.ledger.update_task_status(task_node.task_id, TaskStatus.RUNNING)

        produced_artifacts: list[Artifact] = []
        last_error: str | None = None
        has_completed = False

        try:
            async for event in driver.dispatch(task_node.envelope):
                if self.event_listener:
                    self.event_listener(event)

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
                self.ledger.update_task_status(
                    task_node.task_id,
                    TaskStatus.FAILED,
                    artifacts=produced_artifacts,
                    error=last_error or "Task failed without explicit error payload",
                )

        except Exception as e:
            self.ledger.update_task_status(
                task_node.task_id,
                TaskStatus.FAILED,
                error=f"Driver unhandled exception: {e!s}",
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
                unfinished = [t for t in self.ledger.tasks.values() if t.status == TaskStatus.PENDING]
                if unfinished:
                    for t in unfinished:
                        self.ledger.update_task_status(
                            t.task_id,
                            TaskStatus.FAILED,
                            error="Deadlock detected: unresolved dependencies or cyclic wait",
                        )
                break

            await asyncio.gather(*(self._execute_single_task(task) for task in ready_tasks))

        return self.ledger
