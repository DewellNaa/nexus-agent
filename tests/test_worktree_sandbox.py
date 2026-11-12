"""Tests for GitWorktreeSandbox and Merge Gate orchestration integration."""

from __future__ import annotations

import subprocess
import sys

import pytest

from nexus_agent.core.blackboard import ArtifactBlackboard
from nexus_agent.core.orchestrator import NexusOrchestrator
from nexus_agent.drivers.cli_driver import CLIDriver
from nexus_agent.models.envelope import AgentManifest, TaskEnvelope
from nexus_agent.models.ledger import TaskLedger, TaskNode, TaskStatus
from nexus_agent.sandbox.worktree import GitWorktreeSandbox


def _init_temp_git_repo(repo_dir) -> None:
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@local.dev"], cwd=repo_dir, check=True)
    (repo_dir / "README.md").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)


@pytest.mark.asyncio
async def test_worktree_sandbox_parallel_isolated_merge_and_gate(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_temp_git_repo(repo)

    sandbox = GitWorktreeSandbox(repo_dir=str(repo))
    py_exec = sys.executable

    orch = NexusOrchestrator(
        blackboard=ArtifactBlackboard(storage_dir=str(tmp_path / "arts")),
        ledger=TaskLedger(ledger_id="wt_parallel"),
        worktree_sandbox=sandbox,
    )
    orch.register_driver(
        CLIDriver(
            manifest=AgentManifest(agent_id="coder", name="Coder", driver_type="cli"),
            command_template=(
                f'"{py_exec}" -c "from pathlib import Path; '
                "Path('{target_file}').write_text('{content}\\n', encoding='utf-8'); "
                "print('wrote {target_file}')\""
            ),
            artifact_dir=str(tmp_path / "arts"),
        )
    )

    orch.submit_task(
        TaskNode(
            task_id="wt_task_a",
            assigned_agent_id="coder",
            envelope=TaskEnvelope(
                task_id="wt_task_a",
                goal="Create feature A",
                parameters={"target_file": "feat_a.txt", "content": "alpha"},
            ),
            use_worktree=True,
            gate_commands=[f'"{py_exec}" -c "from pathlib import Path; assert Path(\'feat_a.txt\').exists()"'],
        )
    )
    orch.submit_task(
        TaskNode(
            task_id="wt_task_b",
            assigned_agent_id="coder",
            envelope=TaskEnvelope(
                task_id="wt_task_b",
                goal="Create feature B",
                parameters={"target_file": "feat_b.txt", "content": "beta"},
            ),
            use_worktree=True,
            gate_commands=[f'"{py_exec}" -c "from pathlib import Path; assert Path(\'feat_b.txt\').exists()"'],
        )
    )

    final_ledger = await orch.run_until_complete()
    assert final_ledger.tasks["wt_task_a"].status == TaskStatus.COMPLETED
    assert final_ledger.tasks["wt_task_b"].status == TaskStatus.COMPLETED
    assert (repo / "feat_a.txt").read_text(encoding="utf-8").strip() == "alpha"
    assert (repo / "feat_b.txt").read_text(encoding="utf-8").strip() == "beta"
    assert not (repo / ".nexus_worktrees" / "wt_task_a").exists()


@pytest.mark.asyncio
async def test_worktree_merge_gate_failure_blocks_bad_changes(tmp_path):
    repo = tmp_path / "repo_bad"
    repo.mkdir()
    _init_temp_git_repo(repo)

    sandbox = GitWorktreeSandbox(repo_dir=str(repo))
    py_exec = sys.executable

    orch = NexusOrchestrator(
        blackboard=ArtifactBlackboard(storage_dir=str(tmp_path / "arts")),
        ledger=TaskLedger(ledger_id="wt_gate_fail"),
        worktree_sandbox=sandbox,
    )
    orch.register_driver(
        CLIDriver(
            manifest=AgentManifest(agent_id="coder", name="Coder", driver_type="cli"),
            command_template=f'"{py_exec}" -c "from pathlib import Path; Path(\'broken.py\').write_text(\'x=1\')"',
        )
    )
    orch.submit_task(
        TaskNode(
            task_id="t_bad",
            assigned_agent_id="coder",
            envelope=TaskEnvelope(task_id="t_bad", goal="Write untested code"),
            use_worktree=True,
            gate_commands=[f'"{py_exec}" -c "import sys; print(\'TEST_FAILED\'); sys.exit(1)"'],
        )
    )

    final = await orch.run_until_complete()
    assert final.tasks["t_bad"].status == TaskStatus.FAILED
    assert "Merge Gate verification failed" in (final.tasks["t_bad"].error_message or "")
    assert not (repo / "broken.py").exists()
