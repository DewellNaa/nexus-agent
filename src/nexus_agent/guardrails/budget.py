"""Budget circuit breaker: prevents runaway loops, thread explosion, and token exhaustion."""

from __future__ import annotations

import time


class BudgetExceededError(Exception):
    """Raised when execution limits, loop counts, or budget thresholds are breached."""



class BudgetCircuitBreaker:
    """Monitors resource boundaries and trips circuit breaker when limits are exceeded."""

    def __init__(
        self,
        max_subtasks: int = 30,
        max_execution_time_seconds: float = 1800.0,
        max_retries_per_task: int = 3,
    ) -> None:
        self.max_subtasks = max_subtasks
        self.max_execution_time_seconds = max_execution_time_seconds
        self.max_retries_per_task = max_retries_per_task
        self.start_time = time.time()
        self._task_attempt_counts: dict[str, int] = {}

    def check_task_limit(self, current_task_count: int) -> None:
        """Verify that total spawned tasks does not exceed circuit breaker limit."""
        if current_task_count > self.max_subtasks:
            raise BudgetExceededError(
                f"Circuit breaker tripped: task count {current_task_count} exceeds maximum allowed limit {self.max_subtasks}"
            )

    def record_and_check_attempt(self, task_id: str) -> int:
        """Record a task attempt and verify retry threshold."""
        attempts = self._task_attempt_counts.get(task_id, 0) + 1
        self._task_attempt_counts[task_id] = attempts
        if attempts > self.max_retries_per_task:
            raise BudgetExceededError(
                f"Circuit breaker tripped: task '{task_id}' exceeded maximum retry threshold ({attempts}/{self.max_retries_per_task})"
            )
        return attempts

    def check_elapsed_time(self) -> None:
        """Verify that session execution time has not timed out."""
        elapsed = time.time() - self.start_time
        if elapsed > self.max_execution_time_seconds:
            raise BudgetExceededError(
                f"Circuit breaker tripped: total session elapsed time {elapsed:.1f}s exceeded limit {self.max_execution_time_seconds}s"
            )
