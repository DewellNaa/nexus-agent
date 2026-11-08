"""Unit tests for HTTP driver."""

import httpx
import pytest

from nexus_agent.drivers.http_driver import HTTPDriver
from nexus_agent.models.envelope import AgentManifest, EventType, TaskEnvelope


@pytest.mark.asyncio
async def test_http_driver_success_with_artifacts():
    manifest = AgentManifest(
        agent_id="test_http",
        name="AutoClaw Mock",
        driver_type="http",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        content = {
            "result": "Browser scraping completed",
            "artifacts": [
                {
                    "artifact_id": "art_spec_1",
                    "name": "spec.json",
                    "artifact_type": "json_schema",
                    "uri": "/tmp/spec.json",
                }
            ],
        }
        return httpx.Response(
            200,
            json=content,
            headers={"content-type": "application/json"},
        )

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    driver = HTTPDriver(
        manifest=manifest,
        endpoint_url="http://127.0.0.1:8080/task",
        client=mock_client,
    )

    task = TaskEnvelope(task_id="t_http_1", goal="Scrape spec")
    events = []
    async for evt in driver.dispatch(task):
        events.append(evt)

    event_types = [e.event_type for e in events]
    assert EventType.ARTIFACT_PRODUCED in event_types
    assert EventType.COMPLETED in event_types

    art_event = next(e for e in events if e.event_type == EventType.ARTIFACT_PRODUCED)
    assert art_event.metadata["artifact"]["name"] == "spec.json"


@pytest.mark.asyncio
async def test_http_driver_server_error():
    manifest = AgentManifest(
        agent_id="test_http_err",
        name="Error Agent",
        driver_type="http",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="Internal Server Error")

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    driver = HTTPDriver(
        manifest=manifest,
        endpoint_url="http://127.0.0.1:8080/task",
        client=mock_client,
    )

    task = TaskEnvelope(task_id="t_http_err", goal="Trigger 500")
    events = [e async for e in driver.dispatch(task)]

    event_types = [e.event_type for e in events]
    assert EventType.ERROR in event_types
    assert any("500" in e.raw_payload for e in events)
