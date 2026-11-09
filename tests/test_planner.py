"""Unit tests for Natural Language Macro Planner."""

import json

from nexus_agent.core.planner import NLPlanner
from nexus_agent.models.envelope import AgentManifest


def test_heuristic_planner():
    agents = [
        AgentManifest(agent_id="web_bot", name="Scraper", driver_type="http", capabilities=["scrape", "web"]),
        AgentManifest(agent_id="code_bot", name="Coder", driver_type="cli", capabilities=["code", "python"]),
        AgentManifest(agent_id="doc_bot", name="Reporter", driver_type="win32", capabilities=["doc", "report"]),
    ]

    planner = NLPlanner(registered_agents=agents)
    objective = "帮我先爬取竞品接口数据，再开发Python代码SDK，最后生成总结报告"

    ledger = planner.plan(objective)

    assert len(ledger.tasks) == 3
    task_keys = list(ledger.tasks.keys())
    assert "web_bot" in task_keys[0]
    assert "code_bot" in task_keys[1]
    assert "doc_bot" in task_keys[2]

    # Verify dependency chain
    t2 = ledger.tasks[task_keys[1]]
    assert task_keys[0] in t2.dependencies

    t3 = ledger.tasks[task_keys[2]]
    assert task_keys[1] in t3.dependencies


def test_llm_engine_planner():
    agents = [
        AgentManifest(agent_id="agent_alpha", name="Alpha", driver_type="cli", capabilities=["analyze"]),
        AgentManifest(agent_id="agent_beta", name="Beta", driver_type="cli", capabilities=["summarize"]),
    ]

    def mock_llm_response(prompt: str) -> str:
        return json.dumps([
            {"task_id": "step_1", "assigned_agent_id": "agent_alpha", "goal": "Analyze input", "dependencies": []},
            {"task_id": "step_2", "assigned_agent_id": "agent_beta", "goal": "Summarize analysis", "dependencies": ["step_1"]}
        ])

    planner = NLPlanner(registered_agents=agents, llm_engine=mock_llm_response)
    ledger = planner.plan("Analyze and summarize")

    assert len(ledger.tasks) == 2
    assert "step_1" in ledger.tasks
    assert "step_2" in ledger.tasks
    assert ledger.tasks["step_2"].dependencies == ["step_1"]
