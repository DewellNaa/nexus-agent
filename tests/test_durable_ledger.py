"""Unit tests for durable SQLite ledger & checkpoint recovery."""

import os

from nexus_agent.models.envelope import Artifact, TaskEnvelope
from nexus_agent.models.ledger import TaskLedger, TaskNode, TaskStatus


def test_sqlite_persistence_and_resumption(tmp_path):
    db_file = str(tmp_path / "test_nexus.db")
    ledger = TaskLedger(ledger_id="session_101", db_path=db_file)

    t1 = TaskNode(
        task_id="t1_scrape",
        assigned_agent_id="scraper",
        envelope=TaskEnvelope(task_id="t1_scrape", goal="Scrape spec"),
        dependencies=[],
    )
    t2 = TaskNode(
        task_id="t2_code",
        assigned_agent_id="coder",
        envelope=TaskEnvelope(task_id="t2_code", goal="Generate code"),
        dependencies=["t1_scrape"],
    )

    ledger.add_task(t1)
    ledger.add_task(t2)
    ledger.record_fact("Found endpoint /v1/users", source_agent="scraper")

    # Complete t1 with an artifact
    art = Artifact(artifact_id="art_1", name="users.json", uri="/tmp/users.json")
    ledger.update_task_status("t1_scrape", TaskStatus.COMPLETED, artifacts=[art])

    assert os.path.exists(db_file)

    # Simulate crash and resume by loading from SQLite
    resumed_ledger = TaskLedger.load_from_db(db_file, "session_101")

    assert resumed_ledger.ledger_id == "session_101"
    assert len(resumed_ledger.tasks) == 2
    assert resumed_ledger.tasks["t1_scrape"].status == TaskStatus.COMPLETED
    assert len(resumed_ledger.tasks["t1_scrape"].result_artifacts) == 1
    assert resumed_ledger.tasks["t1_scrape"].result_artifacts[0].name == "users.json"

    # t2 should be ready in the resumed ledger
    ready = resumed_ledger.get_ready_tasks()
    assert len(ready) == 1
    assert ready[0].task_id == "t2_code"

    # Facts should be preserved
    assert len(resumed_ledger.facts) == 1
    assert resumed_ledger.facts[0].content == "Found endpoint /v1/users"
