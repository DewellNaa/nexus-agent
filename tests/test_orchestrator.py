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


@pytest.mark.asyncio
async def test_orchestrator_retry_then_succeed(tmp_path):
    """TaskNode.max_retries automatically requeues transient failures and clears error upon recovery."""
    from nexus_agent.guardrails.budget import BudgetCircuitBreaker

    counter_file = tmp_path / "attempts.txt"
    py_exec = sys.executable
    flaky_script = (
        f"from pathlib import Path; import sys; "
        f"p = Path(r'{counter_file}'); "
        f"n = int(p.read_text()) + 1 if p.exists() else 1; "
        f"p.write_text(str(n)); "
        f"print('Recovered!' if n >= 2 else 'Transient failure'); "
        f"sys.exit(0 if n >= 2 else 1)"
    )

    orchestrator = NexusOrchestrator(
        blackboard=ArtifactBlackboard(storage_dir=str(tmp_path / "arts")),
        ledger=TaskLedger(ledger_id="retry_test", db_path=str(tmp_path / "retry.db")),
        circuit_breaker=BudgetCircuitBreaker(max_retries_per_task=3),
    )
    orchestrator.register_driver(
        CLIDriver(
            manifest=AgentManifest(agent_id="flaky", name="Flaky", driver_type="cli"),
            command_template=f'"{py_exec}" -c "{flaky_script}"',
            artifact_dir=str(tmp_path / "arts"),
        )
    )
    orchestrator.submit_task(
        TaskNode(
            task_id="t_retry",
            assigned_agent_id="flaky",
            envelope=TaskEnvelope(task_id="t_retry", goal="Run with retry"),
            max_retries=2,
        )
    )

    final_ledger = await orchestrator.run_until_complete()
    node = final_ledger.tasks["t_retry"]
    assert node.status == TaskStatus.COMPLETED
    assert node.attempts == 2
    assert node.error_message is None


@pytest.mark.asyncio
async def test_orchestrator_upstream_failure_and_integrity_check(tmp_path):
    """Distinguish upstream dependency failures from cyclic deadlocks and detect tampered artifacts."""
    py_exec = sys.executable
    orchestrator = NexusOrchestrator(
        blackboard=ArtifactBlackboard(storage_dir=str(tmp_path / "arts")),
        ledger=TaskLedger(ledger_id="upstream_fail_test"),
    )
    orchestrator.register_driver(
        CLIDriver(
            manifest=AgentManifest(agent_id="failer", name="Failer", driver_type="cli"),
            command_template=f'"{py_exec}" -c "import sys; sys.exit(1)"',
        )
    )
    orchestrator.register_driver(
        CLIDriver(
            manifest=AgentManifest(agent_id="downstream", name="Downstream", driver_type="cli"),
            command_template=f'"{py_exec}" -c "print(\'ok\')"',
        )
    )

    orchestrator.submit_task(
        TaskNode(
            task_id="t_root",
            assigned_agent_id="failer",
            envelope=TaskEnvelope(task_id="t_root", goal="Fail root"),
        )
    )
    orchestrator.submit_task(
        TaskNode(
            task_id="t_child",
            assigned_agent_id="downstream",
            envelope=TaskEnvelope(task_id="t_child", goal="Child"),
            dependencies=["t_root"],
        )
    )

    final = await orchestrator.run_until_complete()
    assert final.tasks["t_root"].status == TaskStatus.FAILED
    assert final.tasks["t_child"].status == TaskStatus.FAILED
    assert "Blocked by failed or missing upstream dependencies: t_root" in (
        final.tasks["t_child"].error_message or ""
    )

    # Verify artifact tampering stops downstream task cleanly
    bb = ArtifactBlackboard(storage_dir=str(tmp_path / "bb2"))
    art = bb.save_text_artifact("payload.txt", "clean_data")
    with open(art.uri, "w", encoding="utf-8") as f:
        f.write("tampered_data")

    orch2 = NexusOrchestrator(blackboard=bb, ledger=TaskLedger(ledger_id="tamper_test"))
    orch2.register_driver(
        CLIDriver(
            manifest=AgentManifest(agent_id="consumer", name="Consumer", driver_type="cli"),
            command_template=f'"{py_exec}" -c "print(\'should_not_run\')"',
        )
    )
    orch2.ledger.add_task(
        TaskNode(
            task_id="t_up",
            assigned_agent_id="consumer",
            envelope=TaskEnvelope(task_id="t_up", goal="Done"),
            status=TaskStatus.COMPLETED,
            result_artifacts=[art],
        )
    )
    orch2.submit_task(
        TaskNode(
            task_id="t_down",
            assigned_agent_id="consumer",
            envelope=TaskEnvelope(task_id="t_down", goal="Consume"),
            dependencies=["t_up"],
        )
    )
    final2 = await orch2.run_until_complete()
    assert final2.tasks["t_down"].status == TaskStatus.FAILED
    assert "Artifact integrity check failed" in (final2.tasks["t_down"].error_message or "")
