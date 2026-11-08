"""Unit tests for task ledger and dynamic dependency topology."""

from nexus_agent.models.envelope import TaskEnvelope
from nexus_agent.models.ledger import TaskLedger, TaskNode, TaskStatus


def test_task_ledger_dependency_progression():
    ledger = TaskLedger(ledger_id="test_ledger")

    t1 = TaskNode(
        task_id="t1",
        assigned_agent_id="agent_a",
        envelope=TaskEnvelope(task_id="t1", goal="Fetch data"),
        dependencies=[],
    )

    t2 = TaskNode(
        task_id="t2",
        assigned_agent_id="agent_b",
        envelope=TaskEnvelope(task_id="t2", goal="Analyze data"),
        dependencies=["t1"],
    )

    ledger.add_task(t1)
    ledger.add_task(t2)

    # Initially, only t1 should be ready
    ready = ledger.get_ready_tasks()
    assert len(ready) == 1
    assert ready[0].task_id == "t1"
    assert not ledger.is_finished()

    # Complete t1
    ledger.update_task_status("t1", TaskStatus.COMPLETED)

    # Now t2 should be ready
    ready_after = ledger.get_ready_tasks()
    assert len(ready_after) == 1
    assert ready_after[0].task_id == "t2"

    # Complete t2
    ledger.update_task_status("t2", TaskStatus.COMPLETED)
    assert ledger.is_finished()


def test_task_ledger_facts():
    ledger = TaskLedger()
    fact = ledger.record_fact("Found 5 high-value leads", source_agent="miner")
    assert fact.content == "Found 5 high-value leads"
    assert fact.source_agent == "miner"
    assert len(ledger.facts) == 1
