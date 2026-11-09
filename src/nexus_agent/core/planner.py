"""Natural Language Macro Planner: compile high-level intent into TaskLedger topology."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable

from nexus_agent.models.envelope import AgentManifest, TaskEnvelope
from nexus_agent.models.ledger import TaskLedger, TaskNode


class NLPlanner:
    """Compiles natural language user objectives into a dependency-ordered TaskLedger."""

    def __init__(
        self,
        registered_agents: list[AgentManifest],
        llm_engine: Callable[[str], str] | None = None,
        db_path: str | None = None,
    ) -> None:
        self.registered_agents = {a.agent_id: a for a in registered_agents}
        self.llm_engine = llm_engine
        self.db_path = db_path

    def plan(self, user_objective: str, ledger_id: str | None = None) -> TaskLedger:
        """Compile a natural language objective into a TaskLedger."""
        ledger_id = ledger_id or f"plan_{str(uuid.uuid4())[:8]}"

        if self.llm_engine:
            return self._plan_with_llm(user_objective, ledger_id)
        else:
            return self._plan_heuristic(user_objective, ledger_id)

    def _plan_heuristic(self, user_objective: str, ledger_id: str) -> TaskLedger:
        """Heuristic zero-cost DAG generator based on capability & keyword matching."""
        ledger = TaskLedger(ledger_id=ledger_id, db_path=self.db_path)
        obj_lower = user_objective.lower()

        matched_chain: list[str] = []

        # Step 1: Detect scraping / web exploration intent
        if any(w in obj_lower for w in ["爬取", "抓取", "scrape", "search", "explore", "api", "spec"]):
            for agent in self.registered_agents.values():
                if any(c in agent.capabilities for c in ["scrape", "web", "browser", "search", "http"]):
                    matched_chain.append(agent.agent_id)
                    break

        # Step 2: Detect coding / refactoring intent
        if any(w in obj_lower for w in ["代码", "重构", "开发", "code", "refactor", "generate", "python", "sdk"]):
            for agent in self.registered_agents.values():
                if any(c in agent.capabilities for c in ["code", "python", "programming", "fastapi", "pytest"]) and agent.agent_id not in matched_chain:
                    matched_chain.append(agent.agent_id)
                    break

        # Step 3: Detect documentation / desktop / report intent
        if any(w in obj_lower for w in ["文档", "报告", "ppt", "总结", "report", "doc", "presentation", "office"]):
            for agent in self.registered_agents.values():
                if any(c in agent.capabilities for c in ["report", "office", "desktop", "doc", "win32"]) and agent.agent_id not in matched_chain:
                    matched_chain.append(agent.agent_id)
                    break

        # Fallback: if no specific keywords matched, assign to first available agent
        if not matched_chain and self.registered_agents:
            matched_chain.append(next(iter(self.registered_agents.keys())))

        # Build dependent tasks in order
        prev_task_id: str | None = None
        for idx, agent_id in enumerate(matched_chain, start=1):
            task_id = f"task_{idx}_{agent_id}"
            task_goal = f"Execute step {idx} for objective: '{user_objective}'"
            envelope = TaskEnvelope(task_id=task_id, goal=task_goal)
            deps = [prev_task_id] if prev_task_id else []

            task_node = TaskNode(
                task_id=task_id,
                assigned_agent_id=agent_id,
                envelope=envelope,
                dependencies=deps,
            )
            ledger.add_task(task_node)
            prev_task_id = task_id

        return ledger

    def _plan_with_llm(self, user_objective: str, ledger_id: str) -> TaskLedger:
        """LLM-powered DAG generation using structured JSON prompts."""
        ledger = TaskLedger(ledger_id=ledger_id, db_path=self.db_path)
        agents_info = [
            {"agent_id": a.agent_id, "name": a.name, "capabilities": a.capabilities}
            for a in self.registered_agents.values()
        ]

        prompt = f"""You are a multi-agent orchestration compiler. Given available agents:
{json.dumps(agents_info, indent=2)}

Compile this objective into a list of dependent tasks:
Objective: "{user_objective}"

Return strictly valid JSON format:
[
  {{
    "task_id": "task_1",
    "assigned_agent_id": "agent_id",
    "goal": "detailed goal description",
    "dependencies": []
  }}
]
"""
        response_text = self.llm_engine(prompt)  # type: ignore[misc]
        # Extract json array
        start = response_text.find("[")
        end = response_text.rfind("]") + 1
        if start != -1 and end != 0:
            tasks_data = json.loads(response_text[start:end])
            for t_item in tasks_data:
                node = TaskNode(
                    task_id=t_item["task_id"],
                    assigned_agent_id=t_item["assigned_agent_id"],
                    envelope=TaskEnvelope(task_id=t_item["task_id"], goal=t_item["goal"]),
                    dependencies=t_item.get("dependencies", []),
                )
                ledger.add_task(node)

        return ledger
