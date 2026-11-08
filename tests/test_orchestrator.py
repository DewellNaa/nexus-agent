"""End-to-end multi-agent orchestration test."""

import sys

import httpx
import pytest

from nexus_agent.core.blackboard import ArtifactBlackboard
from nexus_agent.core.orchestrator import NexusOrchestrator
from nexus_agent.drivers.cli_driver import CLIDriver
from nexus_agent.drivers.http_driver import HTTPDriver
from nexus_agent.models.envelope import AgentManifest, TaskEnvelope
from nexus_agent.models.ledger import TaskLedger, TaskNode, TaskStatus


@pytest.mark.asyncio
async def test_end_to_end_heterogeneous_orchestration(tmp_path):
    storage_dir = str(tmp_path / "artifacts")
    blackboard = ArtifactBlackboard(storage_dir=storage_dir)
    ledger = TaskLedger(ledger_id="test_workflow")
    orchestrator = NexusOrchestrator(blackboard=blackboard, ledger=ledger)

    # 1. Setup Agent 1: AutoClaw Scraper (HTTP Driver)
    def scraper_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "result": "Scraped competitor OpenAPI spec",
                "artifacts": [
                    {
                        "artifact_id": "art_openapi_spec",
                        "name": "openapi.json",
                        "artifact_type": "json_spec",
                        "uri": "/tmp/openapi.json",
                    }
                ],
            },
            headers={"content-type": "application/json"},
        )

    scraper_manifest = AgentManifest(
        agent_id="autoclaw_scraper",
        name="AutoClaw Web Scraper",
        driver_type="http",
    )
    scraper_driver = HTTPDriver(
        manifest=scraper_manifest,
        endpoint_url="http://127.0.0.1:8080/scrape",
        client=httpx.AsyncClient(transport=httpx.MockTransport(scraper_handler)),
    )
    orchestrator.register_driver(scraper_driver)

    # 2. Setup Agent 2: ZCode Coder (CLI Driver)
    coder_manifest = AgentManifest(
        agent_id="zcode_coder",
        name="ZCode GLM-5.3 Coder",
        driver_type="cli",
    )
    py_exec = sys.executable
    cmd_template = f'"{py_exec}" -c "print(\'ZCode reading input artifacts...\'); print(\'Code generation finished successfully\')"'
    coder_driver = CLIDriver(
        manifest=coder_manifest,
        command_template=cmd_template,
    )
    orchestrator.register_driver(coder_driver)

    # 3. Create dependent workflow tasks
    task_scrape = TaskNode(
        task_id="task_scrape_spec",
        assigned_agent_id="autoclaw_scraper",
        envelope=TaskEnvelope(task_id="task_scrape_spec", goal="Scrape latest API specification"),
        dependencies=[],
    )

    task_code = TaskNode(
        task_id="task_refactor_code",
        assigned_agent_id="zcode_coder",
        envelope=TaskEnvelope(task_id="task_refactor_code", goal="Refactor backend to async based on spec"),
        dependencies=["task_scrape_spec"],
    )

    orchestrator.submit_task(task_scrape)
    orchestrator.submit_task(task_code)

    # 4. Run orchestration until completion
    final_ledger = await orchestrator.run_until_complete()

    assert final_ledger.is_finished() is True
    assert final_ledger.tasks["task_scrape_spec"].status == TaskStatus.COMPLETED
    assert final_ledger.tasks["task_refactor_code"].status == TaskStatus.COMPLETED

    # Verify artifact was propagated to blackboard and downstream task
    scraped_art = blackboard.get_artifact("art_openapi_spec")
    assert scraped_art is not None
    assert scraped_art.name == "openapi.json"

    # Downstream task should have received scraped artifact in its envelope
    code_task_inputs = [a.name for a in final_ledger.tasks["task_refactor_code"].envelope.input_artifacts]
    assert "openapi.json" in code_task_inputs


@pytest.mark.asyncio
async def test_deadlock_detection():
    orchestrator = NexusOrchestrator()
    # Cyclic dependency: A depends on B, B depends on A
    task_a = TaskNode(
        task_id="task_a",
        assigned_agent_id="unknown_agent",
        envelope=TaskEnvelope(task_id="task_a", goal="Goal A"),
        dependencies=["task_b"],
    )
    task_b = TaskNode(
        task_id="task_b",
        assigned_agent_id="unknown_agent",
        envelope=TaskEnvelope(task_id="task_b", goal="Goal B"),
        dependencies=["task_a"],
    )
    orchestrator.submit_task(task_a)
    orchestrator.submit_task(task_b)

    final_ledger = await orchestrator.run_until_complete()
    assert final_ledger.is_finished() is True
    assert final_ledger.tasks["task_a"].status == TaskStatus.FAILED
    assert "Deadlock detected" in (final_ledger.tasks["task_a"].error_message or "")
