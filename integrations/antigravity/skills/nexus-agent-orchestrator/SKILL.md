---
name: nexus-agent-orchestrator
description: >-
  Hybrid multi-agent orchestration router combining Antigravity native tools with the NexusAgent OS runtime (MCP server and CLI). Use this skill when dispatching external desktop or CLI agents (ZCode, Workbuddy, QoderCLI, AutoClaw, Hermes, Claude, Codex), running concurrent repo edits with Git Worktree isolation and Merge Gates, requiring multi-tier failover recovery, or executing SQLite-persisted DAG/Arena workflows with async background jobs, HITL approvals and SHA-256 audit chains.
---

# NexusAgent Hybrid Orchestration Router

Adopt a **two-tier hybrid architecture** rather than replacing every native tool indiscriminately:

## 1. Routing Matrix (Native vs. NexusAgent)

| Scenario | Recommended Execution Path | Why |
| :--- | :--- | :--- |
| Browser UI workflows, image generation, existing IDE MCP lookups, quick single-repo pair edits | **Antigravity Native** (`browser`, `image-generator`, `invoke_subagent`, `swarm`) | Lowest latency, native IDE permissions, zero CLI serialization overhead. |
| External desktop/CLI delegation (`zcode`, `workbuddy`, `qoder`, `autoclaw`, `hermes`, `claude`, `codex`, or `nexus.toml` custom agents) | **NexusAgent** (`nexus-agent` MCP or `NexusOrchestrator` SDK) | Built-in concurrent stdout/stderr pipe pumping, false-exit-0/429 detection, and multi-tier `fallback_driver` failover. |
| Concurrent coding tasks modifying the same Git repository | **NexusAgent** (`--worktree --gate ...` or `GitWorktreeSandbox`) | Isolates each worker in its own branch/worktree and runs test/lint Merge Gates before serialized merge. |
| Long-running / auditable / approval-gated workflows | **NexusAgent** (`--db ... --require-approval`, `nexus_submit_task` / `nexus_task_status` / `nexus_approve_task`) | Non-blocking background jobs, SQLite crash resumption, `WAITING_APPROVAL` HITL checkpoints, and SHA-256 hash-chained `task_checkpoints`. |
| Multi-agent DAG pipelines or Arena competitions | **NexusAgent** (`nexus-agent workflow run` or `nexus_run_workflow`) | Declarative TOML/JSON definitions, fan-out dependencies, shared test gates, and retained Arena branches with diff stats. |

## 2. Standard Execution Procedures

### A. Quick External Check & Single Task Dispatch (via `nexus-agent` MCP)

The stdio MCP server exposes 8 tools:

| Tool | Purpose |
| :--- | :--- |
| `nexus_doctor` | Discover agents; optional `probe: true` returns four-state health (`ready`/`unconfigured`/`broken`/`missing`) and `config_path` for custom agents. |
| `nexus_plan` | Preview capability-matched DAG decomposition. |
| `nexus_verify_audit` | Verify SHA-256 checkpoint chain of a persisted ledger. |
| `nexus_run_cli_task` | Synchronous guarded task; supports `use_worktree`, `gate_commands`, `fallback_preset`, `model`, `config_path`, `requires_approval`. |
| `nexus_submit_task` | Submit a task asynchronously and return `job_id` immediately. |
| `nexus_task_status` | Poll status, `recent_events`, `artifacts`, `merge_gate`, `error`, and `audit_valid`. |
| `nexus_approve_task` | Approve/reject `waiting_approval` jobs and resume execution. |
| `nexus_run_workflow` | Execute a DAG or Arena workflow from `workflow_path` or inline `workflow`. |

1. Call `nexus_doctor` (optionally `probe: true`) to verify which external CLI agents are currently reachable and configured.
2. Call `nexus_plan` to preview capability-matched DAG decomposition when compiling a multi-step objective.
3. Call `nexus_run_cli_task` (`preset`: built-ins incl. `claude` / `codex`, `custom`, or a `nexus.toml` agent name) for a synchronous guarded task, or `nexus_submit_task` for long-running jobs followed by `nexus_task_status` polling and `nexus_approve_task` when HITL is required.
4. Call `nexus_run_workflow` for declarative DAG/Arena pipelines, and `nexus_verify_audit` (`db_path`, `ledger_id`) when auditing persisted runs.

### B. Full Isolated Coding Workflows (via CLI or Python SDK)
Run from the target project or your local `<nexus-agent-root>` environment:

```bash
# Run with Git Worktree isolation, Merge Gate, SQLite durability, and approval gate
uv --directory "<nexus-agent-root>" run nexus-agent run "<goal>" \
  --agent zcode --fallback hermes --working-dir "<repo_dir>" \
  --worktree --gate "uv run pytest -q" --db "<db_path>" --require-approval

# Resume after human sign-off
uv --directory "<nexus-agent-root>" run nexus-agent resume \
  --db "<db_path>" --ledger-id "<ledger_id>" --approve task_1 --agent zcode
```

## 3. Token & Quality Discipline
- Pair external worker briefs with AST skeletonization (`agentic-oss-forge`) when codebase context is large, keeping `TaskEnvelope` payloads concise and goal-focused.
- Always configure a `fallback_driver` when delegating to external cloud-backed CLIs so quota/auth limits (`[1113]`, HTTP 429, `/login` prompts) fail over automatically.
