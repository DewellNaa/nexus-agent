---
name: nexus-agent-orchestrator
description: >-
  Hybrid multi-agent orchestration router combining Antigravity native tools with the NexusAgent OS runtime (MCP server and CLI). Use this skill when dispatching external desktop or CLI agents (ZCode, Workbuddy, QoderCLI, AutoClaw, Hermes), running concurrent repo edits with Git Worktree isolation and Merge Gates, requiring multi-tier failover recovery, or executing SQLite-persisted DAG workflows with HITL approvals and SHA-256 audit chains.
---

# NexusAgent Hybrid Orchestration Router

Adopt a **two-tier hybrid architecture** rather than replacing every native tool indiscriminately:

## 1. Routing Matrix (Native vs. NexusAgent)

| Scenario | Recommended Execution Path | Why |
| :--- | :--- | :--- |
| Browser UI workflows, image generation, existing IDE MCP lookups, quick single-repo pair edits | **Antigravity Native** (`browser`, `image-generator`, `invoke_subagent`, `swarm`) | Lowest latency, native IDE permissions, zero CLI serialization overhead. |
| External desktop/CLI delegation (`zcode`, `workbuddy`, `qoder`, `autoclaw`, `hermes`) | **NexusAgent** (`nexus-agent` MCP or `NexusOrchestrator` SDK) | Built-in concurrent stdout/stderr pipe pumping, false-exit-0/429 detection, and multi-tier `fallback_driver` failover. |
| Concurrent coding tasks modifying the same Git repository | **NexusAgent** (`--worktree --gate ...` or `GitWorktreeSandbox`) | Isolates each worker in its own branch/worktree and runs test/lint Merge Gates before serialized merge. |
| Long-running / auditable / approval-gated workflows | **NexusAgent** (`--db ... --require-approval`) | SQLite crash resumption, `WAITING_APPROVAL` HITL checkpoints, and SHA-256 hash-chained `task_checkpoints`. |

## 2. Standard Execution Procedures

### A. Quick External Check & Single Task Dispatch (via `nexus-agent` MCP)
1. Call `nexus_doctor` to verify which external CLI agents are currently reachable on PATH.
2. Call `nexus_plan` to preview capability-matched DAG decomposition when compiling a multi-step objective.
3. Call `nexus_run_cli_task` (`preset`: `zcode` | `workbuddy` | `qoder` | `autoclaw` | `hermes` | `custom`) to run a guarded task with PreFlight scanning and SHA-256 artifact capture.
4. Call `nexus_verify_audit` (`db_path`, `ledger_id`) when auditing persisted runs.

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
