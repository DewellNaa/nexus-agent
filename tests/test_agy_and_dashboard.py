"""Tests for Antigravity (`agy`) driver, Brain Session Bridge, and Central Mission Control Dashboard."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from collections.abc import AsyncIterator

import httpx
import pytest

from nexus_agent.cli import build_driver_preset, discover_local_agents
from nexus_agent.dashboard import NexusBoardServer, NexusBoardState
from nexus_agent.drivers.agy_session_bridge import AgyBrainBridge, AgyDualDriver
from nexus_agent.drivers.base import BaseAgentDriver
from nexus_agent.drivers.presets import (
    create_agy_driver,
    create_gemini_driver,
    create_hermes_driver,
    create_qoder_driver,
    create_workbuddy_driver,
    create_zcode_driver,
)
from nexus_agent.models.envelope import (
    AgentEvent,
    AgentManifest,
    Artifact,
    EventType,
    TaskEnvelope,
)


class _StubEchoDriver(BaseAgentDriver):
    """Deterministic stub driver for testing dashboard execution & Foreman DAG compilation."""

    def __init__(self, agent_id: str = "agy", reply_text: str = "STUB_OK") -> None:
        super().__init__(
            AgentManifest(
                agent_id=agent_id,
                name=f"Stub {agent_id}",
                driver_type="cli",
                capabilities=["code", "python", "orchestrate"],
            )
        )
        self.reply_text = reply_text
        self.received_tasks: list[TaskEnvelope] = []

    async def dispatch(self, task: TaskEnvelope) -> AsyncIterator[AgentEvent]:
        self.received_tasks.append(task)
        yield AgentEvent(
            task_id=task.task_id,
            event_type=EventType.THINKING,
            raw_payload="Planning step...",
        )
        yield AgentEvent(
            task_id=task.task_id,
            event_type=EventType.ARTIFACT_PRODUCED,
            raw_payload="Produced stub artifact",
            metadata={
                "artifact": Artifact(
                    artifact_id=f"art_{task.task_id}",
                    name=f"{task.task_id}_out.txt",
                    artifact_type="agent_output",
                    uri="",
                    metadata={"text": self.reply_text},
                ).model_dump()
            },
        )
        yield AgentEvent(
            task_id=task.task_id,
            event_type=EventType.COMPLETED,
            raw_payload=self.reply_text,
        )

    async def interrupt(self, task_id: str) -> bool:
        return True


def _write_sample_brain(tmp_path) -> tuple[str, str]:
    brain_root = tmp_path / "brain"
    conv_id = "conv-demo-001"
    log_dir = brain_root / conv_id / ".system_generated" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    transcript = log_dir / "transcript.jsonl"
    rows = [
        {
            "step_index": 0,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "status": "DONE",
            "created_at": "2026-11-15T07:00:00Z",
            "content": "<USER_REQUEST>\n分析本地多 Agent 中央看板架构\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\ntime=now\n</ADDITIONAL_METADATA>",
        },
        {
            "step_index": 1,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "created_at": "2026-11-15T07:00:05Z",
            "input_tokens": 1200,
            "output_tokens": 350,
            "thinking": "Inspecting nexus-agent drivers and dashboard requirements.",
            "tool_calls": [{"name": "read_file", "args": {"Path": "cli.py"}}],
            "content": "已完成架构分析，建议采用双模 agy 驱动 + 中央看板。",
        },
    ]
    transcript.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    return str(brain_root), conv_id


def test_discover_local_agents_includes_agy(tmp_path):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    agy_exe = fake_bin / ("agy.exe" if sys.platform == "win32" else "agy")
    agy_exe.write_text("#!/bin/sh\n", encoding="utf-8")
    if sys.platform != "win32":
        agy_exe.chmod(0o755)

    discovered = {item["name"]: item for item in discover_local_agents(extra_bin_dirs=[str(fake_bin)])}
    assert "agy" in discovered
    assert discovered["agy"]["status"] == "ready"
    assert discovered["agy"]["path"]


def test_create_agy_driver_and_render_conversation_flags():
    drv = create_agy_driver(executable="agy", mode="auto", model="pro")
    assert drv.agent_id == "agy"
    assert drv.task_card_mode is True
    assert drv.task_card_filename == "AGY_TASK.md"
    assert drv.parse_stream_json is True

    cmd_new = drv._render_command(TaskEnvelope(task_id="t1", goal="hello"))
    assert "--output-format stream-json" in cmd_new
    assert "--dangerously-skip-permissions" in cmd_new
    assert "--mode auto" in cmd_new
    assert "--model pro" in cmd_new
    assert "--conversation" not in cmd_new

    cmd_resume = drv._render_command(
        TaskEnvelope(task_id="t2", goal="follow up", parameters={"conversation_id": "abc-123"})
    )
    assert '--conversation "abc-123"' in cmd_resume

    cmd_cont = drv._render_command(
        TaskEnvelope(task_id="t3", goal="continue", parameters={"continue_last": True})
    )
    assert "--continue" in cmd_cont

    built = build_driver_preset("agy")
    assert built.agent_id == "agy"


@pytest.mark.asyncio
async def test_agy_brain_bridge_and_desktop_watch_driver(tmp_path):
    brain_root, conv_id = _write_sample_brain(tmp_path)
    bridge = AgyBrainBridge(brain_root=brain_root)

    sessions = bridge.list_brain_sessions(limit=5)
    assert len(sessions) == 1
    assert sessions[0]["conversation_id"] == conv_id
    assert sessions[0]["title"] == "分析本地多 Agent 中央看板架构"
    assert sessions[0]["step_count"] == 2
    assert sessions[0]["total_input_tokens"] == 1200
    assert sessions[0]["total_output_tokens"] == 350

    steps = bridge.read_brain_transcript(conv_id)
    assert len(steps) == 2
    assert steps[0]["content"] == "分析本地多 Agent 中央看板架构"
    assert steps[1]["tool_calls"][0]["name"] == "read_file"

    with pytest.raises(ValueError):
        bridge.read_brain_transcript("../escape")

    dual = AgyDualDriver(
        brain_bridge=bridge,
        working_dir=str(tmp_path),
        artifact_dir=str(tmp_path / "arts"),
    )
    events = [
        ev
        async for ev in dual.dispatch(
            TaskEnvelope(
                task_id="watch_1",
                goal="Inspect desktop session",
                parameters={"agy_mode": "desktop_watch", "conversation_id": conv_id},
            )
        )
    ]
    ev_types = [e.event_type for e in events]
    assert EventType.THINKING in ev_types
    assert EventType.TOOL_CALL in ev_types
    assert EventType.ARTIFACT_PRODUCED in ev_types
    assert EventType.COMPLETED in ev_types


@pytest.mark.asyncio
async def test_dashboard_http_lifecycle_and_foreman_plan(tmp_path):
    brain_root, conv_id = _write_sample_brain(tmp_path)
    db_file = str(tmp_path / "board_test.db")
    state = NexusBoardState(
        db_path=db_file,
        working_dir=str(tmp_path),
        artifact_dir=str(tmp_path / "arts"),
        brain_root=brain_root,
    )

    agy_stub = _StubEchoDriver(
        agent_id="agy",
        reply_text=json.dumps(
            [
                {
                    "task_id": "step_a",
                    "assigned_agent_id": "agy",
                    "goal": "Analyze codebase",
                    "dependencies": [],
                },
                {
                    "task_id": "step_b",
                    "assigned_agent_id": "hermes",
                    "goal": "Summarize findings",
                    "dependencies": ["step_a"],
                },
            ]
        ),
    )
    hermes_stub = _StubEchoDriver(agent_id="hermes", reply_text="HERMES_SUMMARY_OK")
    state.orchestrator.register_driver(agy_stub)
    state.orchestrator.register_driver(hermes_stub)

    server = NexusBoardServer(state=state, host="127.0.0.1", port=0)
    await server.start()

    try:
        async with httpx.AsyncClient(base_url=server.base_url, trust_env=False, timeout=10.0) as client:
            # 1. HTML UI loads
            html_resp = await client.get("/")
            assert html_resp.status_code == 200
            assert "NexusAgent" in html_resp.text

            # 2. Initial state includes agents and brain session radar
            st_resp = await client.get("/api/state")
            assert st_resp.status_code == 200
            st_data = st_resp.json()
            assert any(a["agent_id"] == "agy" for a in st_data["agents"])
            assert st_data["brain_sessions"][0]["conversation_id"] == conv_id

            # 3. Brain transcript endpoint works
            br_resp = await client.get(f"/api/brain/{conv_id}")
            assert br_resp.status_code == 200
            assert len(br_resp.json()["steps"]) == 2

            # 4. Direct task with HITL approval pauses at waiting_approval, then runs on approve
            create_resp = await client.post(
                "/api/tasks",
                json={
                    "task_id": "direct_agy_1",
                    "assigned_agent_id": "agy",
                    "goal": "Run controlled task",
                    "requires_approval": True,
                    "auto_run": True,
                    "parameters": {"conversation_id": conv_id},
                },
            )
            assert create_resp.status_code == 201
            await asyncio.sleep(0.1)

            mid_state = (await client.get("/api/state")).json()
            t_map = {t["task_id"]: t for t in mid_state["tasks"]}
            assert t_map["direct_agy_1"]["status"] == "waiting_approval"

            app_resp = await client.post(
                "/api/tasks/direct_agy_1/approve",
                json={"approved": True, "comment": "Go ahead", "auto_run": True},
            )
            assert app_resp.status_code == 200
            await asyncio.sleep(0.15)

            done_state = (await client.get("/api/state")).json()
            t_map = {t["task_id"]: t for t in done_state["tasks"]}
            assert t_map["direct_agy_1"]["status"] == "completed"

            out_resp = await client.get("/api/tasks/direct_agy_1/output")
            assert out_resp.status_code == 200
            assert out_resp.json()["outputs"][0]["content"]

            # 5. Foreman DAG plan using agy as Foreman executes chained agy -> hermes tasks
            plan_resp = await client.post(
                "/api/plan",
                json={
                    "objective": "Audit architecture and write summary",
                    "foreman_agent": "agy",
                    "requires_approval": False,
                    "auto_run": True,
                },
            )
            assert plan_resp.status_code == 201
            plan_data = plan_resp.json()
            assert plan_data["planner_used"] == "agy"
            assert len(plan_data["tasks"]) == 2

            await asyncio.sleep(0.25)
            final_state = (await client.get("/api/state")).json()
            assert final_state["audit"]["valid"] is True
            for planned in plan_data["tasks"]:
                matched = next(t for t in final_state["tasks"] if t["task_id"] == planned["task_id"])
                assert matched["status"] == "completed"
    finally:
        await server.stop()


def test_dynamic_per_task_cli_flags_across_agy_hermes_zcode():
    agy_drv = create_agy_driver(executable="agy")
    agy_cmd = agy_drv._render_command(
        TaskEnvelope(
            task_id="t_agy",
            goal="Inspect repo",
            parameters={
                "model": "claude-opus-5-5-high",
                "effort": "xhigh",
                "agy_exec_mode": "plan",
                "add_dirs": ["D:\\extra_dir"],
                "conversation_id": "conv-999",
            },
        )
    )
    assert '--model "claude-opus-5-5-high"' in agy_cmd
    assert "--effort xhigh" in agy_cmd
    assert "--mode plan" in agy_cmd
    assert '--add-dir "D:\\extra_dir"' in agy_cmd
    assert '--conversation "conv-999"' in agy_cmd

    hermes_drv = create_hermes_driver(executable="hermes")
    hermes_cmd = hermes_drv._render_command(
        TaskEnvelope(
            task_id="t_hermes",
            goal="Analyze chart",
            parameters={
                "model": "anthropic/claude-sonnet-4",
                "effort": "high",
                "conversation_id": "sess_h1",
                "mounted_skills": ["klaviyo-auditor"],
                "attachments": ["D:\\chart.png"],
            },
        )
    )
    assert '-m "anthropic/claude-sonnet-4"' in hermes_cmd
    assert "--reasoning high" in hermes_cmd
    assert '--resume "sess_h1"' in hermes_cmd
    assert '-s "klaviyo-auditor"' in hermes_cmd
    assert '--image "D:\\chart.png"' in hermes_cmd
    assert "--yolo" in hermes_cmd

    zcode_drv = create_zcode_driver(executable="zcode")
    zcode_cmd = zcode_drv._render_command(
        TaskEnvelope(
            task_id="t_zcode",
            goal="Refactor code",
            parameters={
                "zcode_mode": "edit",
                "conversation_id": "sess_z1",
                "attachments": ["D:\\spec.md"],
            },
        )
    )
    assert "--mode edit" in zcode_cmd
    assert '--resume "sess_z1"' in zcode_cmd
    assert '--attach "D:\\spec.md"' in zcode_cmd


@pytest.mark.asyncio
async def test_dashboard_v2_catalog_skills_attachments_and_clear(tmp_path):
    brain_root, _conv_id = _write_sample_brain(tmp_path)
    skill_md = tmp_path / "SKILL.md"
    skill_md.write_text("# Demo Skill\nAlways validate inputs cleanly.", encoding="utf-8")

    skill_db = tmp_path / "skills_vault.db"
    with sqlite3.connect(skill_db) as conn:
        conn.execute(
            """
            CREATE TABLE skills (
                name TEXT, domain TEXT, tier TEXT, blast_radius TEXT,
                status TEXT, preflight TEXT, description TEXT,
                scripts TEXT, skill_path TEXT, rel_path TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO skills VALUES (
                'demo-validator', 'multi_agent', 'active', 'tier_1_idempotent',
                'active', '', 'Validate multi-agent pipelines', '', ?, 'skills/demo/SKILL.md'
            )
            """,
            (str(skill_md),),
        )
        conn.commit()

    state = NexusBoardState(
        db_path=str(tmp_path / "v2_board.db"),
        working_dir=str(tmp_path),
        artifact_dir=str(tmp_path / "arts"),
        brain_root=brain_root,
        skill_db_path=str(skill_db),
    )
    stub = _StubEchoDriver(agent_id="agy", reply_text="V2_OK")
    state.orchestrator.register_driver(stub)

    server = NexusBoardServer(state=state, host="127.0.0.1", port=0)
    await server.start()
    try:
        async with httpx.AsyncClient(base_url=server.base_url, trust_env=False, timeout=10.0) as client:
            st = (await client.get("/api/state")).json()
            assert len(st["models_catalog"]["agy"]) == 18

            sk_resp = await client.get("/api/skills?q=demo")
            assert sk_resp.status_code == 200
            skills = sk_resp.json()["skills"]
            assert len(skills) == 1
            assert skills[0]["name"] == "demo-validator"

            att_file = tmp_path / "design.png"
            att_file.write_bytes(b"png")

            post_resp = await client.post(
                "/api/tasks",
                json={
                    "task_id": "v2_task_1",
                    "assigned_agent_id": "agy",
                    "goal": "Check attachments and skills",
                    "working_dir": str(tmp_path),
                    "attachments": [str(att_file)],
                    "mounted_skills": [{"name": "demo-validator", "path": str(skill_md)}],
                    "parameters": {"model": "claude-opus-5-5-high", "effort": "high"},
                    "auto_run": True,
                },
            )
            assert post_resp.status_code == 201
            await asyncio.sleep(0.15)

            assert len(stub.received_tasks) == 1
            env = stub.received_tasks[0]
            assert env.input_artifacts[0].uri == str(att_file)
            assert "Always validate inputs cleanly." in env.parameters["skills_context"]
            assert env.parameters["model"] == "claude-opus-5-5-high"

            clr_resp = await client.post("/api/tasks/clear", json={})
            assert clr_resp.status_code == 200
            assert clr_resp.json()["cleared"] == 1

            after = (await client.get("/api/state")).json()
            assert len(after["tasks"]) == 0
            assert after["audit"]["valid"] is True
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_dashboard_v3_media_metrics_and_git_diff(tmp_path):
    brain_root, _ = _write_sample_brain(tmp_path)
    img_file = tmp_path / "preview.png"
    img_file.write_bytes(b"\x89PNG\r\n\x1a\nfake_png_bytes")

    state = NexusBoardState(
        db_path=str(tmp_path / "v3_board.db"),
        working_dir=str(tmp_path),
        artifact_dir=str(tmp_path / "arts"),
        brain_root=brain_root,
        skill_db_path="",
    )
    stub = _StubEchoDriver(agent_id="agy", reply_text="V3_OK")
    state.orchestrator.register_driver(stub)

    server = NexusBoardServer(state=state, host="127.0.0.1", port=0)
    await server.start()
    try:
        async with httpx.AsyncClient(base_url=server.base_url, trust_env=False, timeout=10.0) as client:
            post_resp = await client.post(
                "/api/tasks",
                json={
                    "task_id": "v3_media_1",
                    "assigned_agent_id": "agy",
                    "goal": "Render preview",
                    "working_dir": str(tmp_path),
                    "auto_run": True,
                },
            )
            assert post_resp.status_code == 201
            await asyncio.sleep(0.15)

            # Simulate an event emitting an image path like qoder artifacts_update
            state.events.append(
                {
                    "task_id": "v3_media_1",
                    "agent_id": "agy",
                    "event_type": "progress",
                    "raw_payload": json.dumps({"artifacts": [{"path": str(img_file)}]}),
                }
            )

            st = (await client.get("/api/state")).json()
            assert st["metrics"]["total"] == 1
            assert st["metrics"]["completed"] == 1
            assert st["metrics"]["success_rate"] == 100.0
            task_item = next(t for t in st["tasks"] if t["task_id"] == "v3_media_1")
            assert len(task_item["media_files"]) == 1

            art_resp = await client.get("/api/artifact-file", params={"path": str(img_file)})
            assert art_resp.status_code == 200
            assert art_resp.headers["content-type"].startswith("image/png")
            assert art_resp.content.startswith(b"\x89PNG")

            bad_resp = await client.get("/api/artifact-file", params={"path": str(tmp_path / "v3_board.db")})
            assert bad_resp.status_code == 400

            diff_resp = await client.get("/api/git-diff", params={"working_dir": str(tmp_path)})
            assert diff_resp.status_code == 200
            assert diff_resp.json()["is_git_repo"] is False
    finally:
        await server.stop()


def test_dynamic_cli_flags_for_workbuddy_qoder_gemini():
    wb_drv = create_workbuddy_driver(executable="codebuddy")
    wb_cmd = wb_drv._render_command(
        TaskEnvelope(
            task_id="t_wb",
            goal="Draft spec",
            parameters={
                "model": "glm-5.1",
                "effort": "high",
                "permission_mode": "acceptEdits",
                "max_turns": 12,
                "system_prompt": "Be concise",
                "add_dirs": ["D:\\docs"],
                "conversation_id": "wb_sess_1",
            },
        )
    )
    assert '--model "glm-5.1"' in wb_cmd
    assert "--effort high" in wb_cmd
    assert "--permission-mode acceptEdits" in wb_cmd
    assert "--max-turns 12" in wb_cmd
    assert '--system-prompt "Be concise"' in wb_cmd
    assert '--add-dir "D:\\docs"' in wb_cmd
    assert '--resume "wb_sess_1"' in wb_cmd

    qd_drv = create_qoder_driver(executable="qodercli")
    qd_cmd = qd_drv._render_command(
        TaskEnvelope(
            task_id="t_qd",
            goal="Refactor module",
            parameters={
                "model": "ultimate",
                "effort": "high",
                "thinking": "adaptive",
                "permission_mode": "accept_edits",
                "system_prompt": "Follow PEP8",
                "attachments": ["D:\\spec.png"],
                "conversation_id": "qd_sess_1",
            },
        )
    )
    assert '-m "ultimate"' in qd_cmd
    assert "--reasoning-effort high" in qd_cmd
    assert "--thinking adaptive" in qd_cmd
    assert "--permission-mode accept_edits" in qd_cmd
    assert '--system-prompt "Follow PEP8"' in qd_cmd
    assert '--attachment "D:\\spec.png"' in qd_cmd
    assert '-r "qd_sess_1"' in qd_cmd
    assert qd_cmd.index('-m "ultimate"') < qd_cmd.index('"Read and execute')

    gm_drv = create_gemini_driver(executable="gemini")
    gm_cmd = gm_drv._render_command(
        TaskEnvelope(
            task_id="t_gm",
            goal="Analyze logs",
            parameters={
                "model": "gemini-2.5-pro",
                "gemini_mode": "yolo",
                "conversation_id": "latest",
            },
        )
    )
    assert '-m "gemini-2.5-pro"' in gm_cmd
    assert " -y" in gm_cmd
    assert '-r "latest"' in gm_cmd

    parsed_qoder = NexusBoardState._parse_qoder_models_output(
        "MODEL\nAuto\nQwen4-Max\nQwen-3.8-Flash (a9dcaccc-e955-4c14-8642-4aa421bb6c1a)\n"
    )
    assert parsed_qoder == [
        {"id": "Auto", "label": "Auto (Qoder 默认路由)"},
        {"id": "Qwen4-Max", "label": "Qwen4-Max"},
        {"id": "a9dcaccc-e955-4c14-8642-4aa421bb6c1a", "label": "Qwen-3.8-Flash (Custom)"},
    ]


@pytest.mark.asyncio
async def test_dashboard_v4_facts_schedules_webhooks_and_terminal(tmp_path):
    brain_root, _ = _write_sample_brain(tmp_path)
    state = NexusBoardState(
        db_path=str(tmp_path / "v4_board.db"),
        working_dir=str(tmp_path),
        artifact_dir=str(tmp_path / "arts"),
        brain_root=brain_root,
        skill_db_path="",
    )
    stub = _StubEchoDriver(agent_id="agy", reply_text="V4_OK")
    state.orchestrator.register_driver(stub)

    server = NexusBoardServer(state=state, host="127.0.0.1", port=0)
    await server.start()
    try:
        async with httpx.AsyncClient(base_url=server.base_url, trust_env=False, timeout=15.0) as client:
            # 1. Shared Blackboard Facts CRUD + injection
            f_resp = await client.post("/api/facts", json={"content": "Never edit prod.env", "source_agent": "human"})
            assert f_resp.status_code == 201
            fid = f_resp.json()["fact"]["fact_id"]

            u_resp = await client.put(f"/api/facts/{fid}", json={"content": "Never edit prod.env or secrets.json"})
            assert u_resp.status_code == 200
            assert "secrets.json" in u_resp.json()["fact"]["content"]

            t_resp = await client.post(
                "/api/tasks",
                json={"task_id": "v4_fact_task", "assigned_agent_id": "agy", "goal": "Check facts", "auto_run": True},
            )
            assert t_resp.status_code == 201
            await asyncio.sleep(0.15)
            assert "secrets.json" in stub.received_tasks[0].parameters["facts_context"]

            d_resp = await client.delete(f"/api/facts/{fid}")
            assert d_resp.status_code == 200
            assert d_resp.json()["deleted"] is True

            # 2. Schedules & Webhooks
            s_resp = await client.post(
                "/api/schedules",
                json={"name": "Nightly Audit", "agent_id": "agy", "goal": "Audit repo", "interval_seconds": 3600},
            )
            assert s_resp.status_code == 201
            sid = s_resp.json()["schedule"]["schedule_id"]

            tog_resp = await client.post(f"/api/schedules/{sid}/toggle", json={"enabled": False})
            assert tog_resp.status_code == 200
            assert tog_resp.json()["schedule"]["enabled"] is False

            run_resp = await client.post(f"/api/schedules/{sid}/run", json={})
            assert run_resp.status_code == 200
            assert run_resp.json()["schedule"]["run_count"] == 1
            await asyncio.sleep(0.15)

            wh_resp = await client.post(
                "/api/webhooks/trigger",
                json={"agent_id": "agy", "source": "ci", "goal": "Fix build", "auto_run": True},
            )
            assert wh_resp.status_code == 201
            assert "[Webhook:ci] Fix build" in wh_resp.json()["task"]["goal"]
            await asyncio.sleep(0.15)

            del_s = await client.delete(f"/api/schedules/{sid}")
            assert del_s.status_code == 200

            # 3. Interactive Terminal session
            term_shell = "cmd" if sys.platform == "win32" else "bash"
            term_start = await client.post(
                "/api/terminal/start",
                json={"shell": term_shell, "working_dir": str(tmp_path)},
            )
            assert term_start.status_code == 201
            term_id = term_start.json()["terminal"]["session_id"]

            inp_resp = await client.post(
                f"/api/terminal/{term_id}/input",
                json={"text": "echo NEXUS_TERM_OK", "append_newline": True},
            )
            assert inp_resp.status_code == 200

            found_ok = False
            for _ in range(30):
                await asyncio.sleep(0.2)
                terms = (await client.get("/api/terminal")).json()["terminals"]
                cur = next(t for t in terms if t["session_id"] == term_id)
                if "NEXUS_TERM_OK" in cur["output"]:
                    found_ok = True
                    break
            assert found_ok

            stop_resp = await client.post(f"/api/terminal/{term_id}/stop", json={})
            assert stop_resp.status_code == 200
            assert stop_resp.json()["running"] is False
    finally:
        await server.stop()
