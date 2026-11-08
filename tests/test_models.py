"""Unit tests for models."""

from nexus_agent.models.envelope import (
    AgentEvent,
    AgentManifest,
    Artifact,
    EventType,
    TaskEnvelope,
)


def test_artifact_serialization():
    art = Artifact(
        artifact_id="art_1",
        name="sales_report.csv",
        artifact_type="dataset",
        uri="/path/to/sales.csv",
        content_hash="abc123hash",
        metadata={"rows": 100},
    )
    dumped = art.model_dump()
    assert dumped["artifact_id"] == "art_1"
    assert dumped["name"] == "sales_report.csv"
    assert dumped["content_hash"] == "abc123hash"

    loaded = Artifact(**dumped)
    assert loaded == art


def test_task_envelope_defaults():
    task = TaskEnvelope(task_id="t1", goal="Perform analysis")
    assert task.task_id == "t1"
    assert task.goal == "Perform analysis"
    assert task.timeout_seconds == 300
    assert task.input_artifacts == []
    assert task.parameters == {}


def test_agent_event():
    evt = AgentEvent(
        task_id="t1",
        event_type=EventType.THINKING,
        raw_payload="Analyzing customer records...",
    )
    assert evt.event_type == EventType.THINKING
    assert evt.task_id == "t1"
    assert evt.timestamp > 0


def test_agent_manifest():
    manifest = AgentManifest(
        agent_id="zcode_coder",
        name="ZCode GLM-5.3",
        driver_type="cli",
        capabilities=["python", "fastapi", "pytest"],
    )
    assert manifest.agent_id == "zcode_coder"
    assert "python" in manifest.capabilities
