"""Tests for M3: DAG workflow runner, cycle validation, and Arena worktree competition."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from nexus_agent.workflow import (
    WorkflowSpec,
    WorkflowTaskSpec,
    execute_workflow,
    load_workflow_spec,
    validate_workflow_spec,
)


def _toml_string(value: str) -> str:
    """Serialize a Python string as a TOML basic string (JSON escaping is compatible)."""
    return json.dumps(value)


def _init_temp_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@local.dev"], cwd=repo, check=True)
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def _write_stub_config(tmp_path: Path, agents: dict[str, str]) -> Path:
    """Write a nexus.toml mapping agent names to command templates."""
    lines = []
    for name, template in agents.items():
        lines.extend(
            [
                f"[agents.{name}]",
                'label = "Stub Agent"',
                f"executable = {_toml_string(sys.executable)}",
                f"command_template = {_toml_string(template)}",
                "prompt_via_stdin = true",
                "parse_stream_json = false",
                "",
            ]
        )
    cfg = tmp_path / "nexus.toml"
    cfg.write_text("\n".join(lines), encoding="utf-8")
    return cfg


def test_load_workflow_spec_toml_and_json(tmp_path):
    toml_file = tmp_path / "wf.toml"
    toml_file.write_text(
        'name = "sample"\nmode = "dag"\n\n'
        "[[tasks]]\nid = \"a\"\nagent = \"hermes\"\ngoal = \"do A\"\n",
        encoding="utf-8",
    )
    spec = load_workflow_spec(str(toml_file))
    assert spec.name == "sample"
    assert len(spec.tasks) == 1

    json_file = tmp_path / "wf.json"
    json_file.write_text(json.dumps({"name": "json_wf", "mode": "arena", "goal": "g", "agents": ["claude"]}), encoding="utf-8")
    spec_json = load_workflow_spec(str(json_file))
    assert spec_json.mode == "arena"
    assert spec_json.agents == ["claude"]

    yaml_file = tmp_path / "wf.yaml"
    yaml_file.write_text("name: unsupported\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_workflow_spec(str(yaml_file))


def test_validate_workflow_spec_detects_cycle_and_missing_dep():
    cyclic = WorkflowSpec(
        tasks=[
            WorkflowTaskSpec(id="a", agent="hermes", goal="A", depends_on=["b"]),
            WorkflowTaskSpec(id="b", agent="hermes", goal="B", depends_on=["a"]),
        ]
    )
    errors = validate_workflow_spec(cyclic)
    assert any("Cyclic dependency" in err for err in errors)

    missing = WorkflowSpec(
        tasks=[
            WorkflowTaskSpec(id="a", agent="hermes", goal="A", depends_on=["ghost"]),
            WorkflowTaskSpec(id="a", agent="hermes", goal="Duplicate"),
        ]
    )
    errors2 = validate_workflow_spec(missing)
    assert any("Duplicate task id" in err for err in errors2)
    assert any("unknown task" in err for err in errors2)

    bad_arena = WorkflowSpec(mode="arena", goal="", agents=[])
    errors3 = validate_workflow_spec(bad_arena)
    assert any("non-empty 'goal'" in err for err in errors3)
    assert any("at least one agent" in err for err in errors3)


@pytest.mark.asyncio
async def test_diamond_dag_dependency_order_artifact_transfer_and_audit(tmp_path):
    trace_dir = tmp_path / "trace"
    trace_dir.mkdir()
    stub = tmp_path / "dag_stub.py"
    stub.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "task_id = sys.argv[1]\n"
        "trace = Path(sys.argv[2])\n"
        "trace.mkdir(exist_ok=True)\n"
        "payload = sys.stdin.read()\n"
        "(trace / f'{task_id}.txt').write_text(f'{task_id}\\n{payload}', encoding='utf-8')\n"
        "print('RESULT_' + task_id)\n",
        encoding="utf-8",
    )
    cmd = f'"{sys.executable}" "{stub}" {{task_id}} "{trace_dir}"'
    cfg = _write_stub_config(tmp_path, {"dag_stub": cmd})

    spec = WorkflowSpec(
        name="diamond_dag",
        mode="dag",
        tasks=[
            WorkflowTaskSpec(id="t1", agent="dag_stub", goal="Implement base"),
            WorkflowTaskSpec(id="t2", agent="dag_stub", goal="Write tests", depends_on=["t1"]),
            WorkflowTaskSpec(id="t3", agent="dag_stub", goal="Review code", depends_on=["t1"]),
            WorkflowTaskSpec(id="t4", agent="dag_stub", goal="Summarize", depends_on=["t2", "t3"]),
        ],
    )
    assert validate_workflow_spec(spec, config_path=str(cfg)) == []
    summary = await execute_workflow(
        spec,
        working_dir=str(tmp_path),
        config_path=str(cfg),
        artifact_dir=str(tmp_path / "arts"),
    )
    assert summary["status"] == "completed"
    assert summary["audit_valid"] is True
    assert set(summary["tasks"]) == {"t1", "t2", "t3", "t4"}

    t1 = (trace_dir / "t1.txt").read_text(encoding="utf-8")
    t2 = (trace_dir / "t2.txt").read_text(encoding="utf-8")
    t3 = (trace_dir / "t3.txt").read_text(encoding="utf-8")
    t4 = (trace_dir / "t4.txt").read_text(encoding="utf-8")
    assert "Implement base" in t1
    assert "RESULT_t1" in t2 and "RESULT_t1" in t3
    assert "RESULT_t2" in t4 and "RESULT_t3" in t4
    assert (trace_dir / "t2.txt").stat().st_mtime >= (trace_dir / "t1.txt").stat().st_mtime
    assert (trace_dir / "t4.txt").stat().st_mtime >= (trace_dir / "t2.txt").stat().st_mtime


@pytest.mark.asyncio
async def test_arena_mode_retains_both_branches_and_ranks_by_gate(tmp_path):
    repo = tmp_path / "arena_repo"
    repo.mkdir()
    _init_temp_git_repo(repo)

    stub = tmp_path / "arena_stub.py"
    stub.write_text(
        "from pathlib import Path\n"
        "import sys\n"
        "mode = sys.argv[2]\n"
        "value = 42 if mode == 'pass' else 0\n"
        "Path('solution.py').write_text(f'ANSWER = {value}\\n', encoding='utf-8')\n"
        "print('wrote solution.py')\n",
        encoding="utf-8",
    )
    cfg = _write_stub_config(
        tmp_path,
        {
            "arena_pass": f'"{sys.executable}" "{stub}" {{task_id}} pass',
            "arena_fail": f'"{sys.executable}" "{stub}" {{task_id}} fail',
        },
    )

    gate = f'"{sys.executable}" -c "import solution; assert solution.ANSWER == 42"'
    spec = WorkflowSpec(
        name="arena_competition",
        mode="arena",
        goal="Implement solution.py with ANSWER = 42",
        agents=["arena_pass", "arena_fail"],
        gate_commands=[gate],
        timeout_seconds=60,
    )
    summary = await execute_workflow(
        spec,
        working_dir=str(repo),
        config_path=str(cfg),
        artifact_dir=str(tmp_path / "arena_arts"),
    )
    assert summary["audit_valid"] is True
    assert summary["status"] == "completed"
    rankings = summary["rankings"]
    assert len(rankings) == 2
    assert rankings[0]["gate_passed"] is True
    assert rankings[1]["gate_passed"] is False
    assert all(r["diff_stat"] for r in rankings)
    assert all(r["branch"].startswith("nexus/arena_") for r in rankings)
    assert rankings[0]["branch"] != rankings[1]["branch"]
    assert summary["suggested_merge_command"] == f"git merge --no-ff {rankings[0]['branch']}"

    # Main branch is untouched and both candidate branches remain for review
    assert not (repo / "solution.py").exists()
    import asyncio

    proc = await asyncio.create_subprocess_exec(
        "git", "branch", "--list", "nexus/arena_*",
        cwd=str(repo),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out_b, _ = await proc.communicate()
    branches = out_b.decode("utf-8", errors="replace")
    assert rankings[0]["branch"] in branches
    assert rankings[1]["branch"] in branches


@pytest.mark.asyncio
async def test_execute_workflow_resolves_project_nexus_toml_from_working_dir(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("NEXUS_CONFIG_PATH", raising=False)

    project = tmp_path / "proj"
    project.mkdir()
    _write_stub_config(project, {"proj_agent": f'"{sys.executable}" -c "print(\'PROJ_OK\')"'})

    spec = WorkflowSpec(
        name="proj_cfg_wf",
        mode="dag",
        tasks=[WorkflowTaskSpec(id="p1", agent="proj_agent", goal="Use project nexus.toml")],
    )
    summary = await execute_workflow(
        spec,
        working_dir=str(project),
        artifact_dir=str(tmp_path / "proj_arts"),
    )
    assert summary["status"] == "completed"
    assert summary["audit_valid"] is True
