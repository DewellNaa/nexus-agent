# NexusAgent

[![CI](https://github.com/DewellNaa/nexus-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/DewellNaa/nexus-agent/actions/workflows/ci.yml)

**A lightweight, Windows-first, auditable multi-CLI agent orchestrator & native MCP server.**

[中文文档](./README.zh-CN.md) · [MIT License](./LICENSE)

> **Status**: Experimental / community-friendly personal engineering tool. Provided as-is under MIT — PRs and adapters for additional CLIs are welcome, though compatibility across fast-moving proprietary CLI versions is best-effort.

![NexusAgent Mission Control dashboard](./docs/images/dashboard.png)

Most multi-agent coding dashboards target macOS/`tmux` and focus exclusively on Claude Code or Codex. **NexusAgent** takes a minimal, zero-bloat approach (`pydantic` + `httpx` + `tomli` on Python 3.10 only) built to coordinate **mixed global and Chinese CLI agents on Windows (and cross-platform)** without invading any agent's native prompt loop.

---

## Why NexusAgent?

| Tool | Primary Focus | OS Strength | Built-in Domestic CLI Presets | Core Stack |
| :--- | :--- | :--- | :--- | :--- |
| **NexusAgent** | Lightweight orchestrator + audit ledger + MCP Server | **Windows-first** / Cross-platform | **Yes** (`ZCode`, `WorkBuddy/CodeBuddy`, `QoderCLI`, `QianWen`, `AutoClaw`, `Hermes`, plus `agy`, `opencode`, `gemini`, `claude`, `codex`) | Python (`pydantic`, `httpx`) |
| **Orca / Emdash** | Desktop GUI workspaces, visual diffs & PR review | macOS / Windows / Linux | Bring-your-own manual wrapper | Desktop App (Node/TS/Rust) |
| **Paperclip** | Autonomous AI org charts, roles & budgets | Cross-platform | Custom adapter package | Node.js + React |
| **AWS Labs CAO** | Supervisor/worker CLI delegation | Linux / macOS (`tmux`) | Custom provider | Python + `tmux` |

Use NexusAgent when you want:
- **Zero-bloat install** with only `pydantic` + `httpx` (plus `tomli` on Python 3.10).
- **Native Windows reliability**: dual-coroutine pipe pumping (no deadlock), `taskkill /F /T` timeout cleanup, loopback proxy bypass, and false-exit-0 / HTTP 429 quota interception with automatic `fallback_driver` failover.
- **Declarative agent registry**: add or override any CLI preset via `~/.nexus-agent/agents.toml` or `<project>/nexus.toml`, including built-in `claude` and `codex` presets.
- **Four-state doctor**: `nexus-agent doctor --probe` catches broken `.cmd` wrappers, version failures, and missing CLI config (`[OK]` / `[CFG]` / `[ERR]` / `[--]`), with `--json` output.
- **Git Worktree isolation + Merge Gate**: parallel agents work on isolated branches and only merge (`--no-ff`) after `gate_commands` pass; Arena mode keeps candidate branches for manual review.
- **Declarative DAG & Arena workflows**: `nexus-agent workflow run` executes multi-agent pipelines or head-to-head competitions from TOML/JSON.
- **Tamper-evident durability**: SQLite atomic ledger, crash recovery (`RUNNING` re-queue), HITL approval gates (`WAITING_APPROVAL`), and SHA-256 hash-chained `task_checkpoints`.
- **Standard MCP integration**: 8 tools including async background jobs and workflow dispatch for any MCP host (Antigravity, Claude Desktop, Cursor, OpenClaw, etc.).

---

## Quick Start

```bash
# 1. Install dependencies (Python >= 3.10)
uv sync --extra dev

# 2. Discover locally installed CLI agents on PATH (--probe adds 4-state health checks)
uv run nexus-agent doctor --probe
uv run nexus-agent doctor --probe --json

# 3. Run a task in an isolated Git worktree with test gate, audit DB, and HITL approval
uv run nexus-agent run "Refactor auth module" \
  --agent zcode \
  --worktree \
  --gate "uv run pytest -q" \
  --db nexus.db \
  --require-approval

# 4. Approve and resume
uv run nexus-agent resume --db nexus.db --ledger-id <ledger_id> --approve task_1 --agent zcode

# 5. Start the built-in zero-dependency web dashboard (http://127.0.0.1:8765)
uv run nexus-agent board --host 127.0.0.1 --port 8765 --db nexus_board.db

# 6. Validate and execute declarative DAG / Arena workflows
uv run nexus-agent workflow validate examples/workflow.example.toml
uv run nexus-agent workflow run examples/workflow.example.toml --working-dir <repo_dir> --db nexus.db
uv run nexus-agent workflow run examples/arena.example.toml --working-dir <repo_dir> --json

# 7. Run as a stdio MCP Server
uv run nexus-agent mcp

# 8. Lint & test
uv run ruff check .
uv run pytest -v
```

On Windows, you can also launch the web dashboard with `launch_board.bat` / `launch_board.ps1`.

---

## Core Architecture (`v0.7.0`)

- **`nexus_agent.config`**: `NexusConfig` merging `~/.nexus-agent/agents.toml` → `<project>/nexus.toml` → explicit `--config` / `NEXUS_CONFIG_PATH`; `read_env_file_key()` reads env files without leaking secrets.
- **`nexus_agent.models`**: `TaskEnvelope`, SHA-256 `Artifact`, SQLite `TaskLedger`, crash recovery, HITL `WAITING_APPROVAL` pausing, and hash-chained `task_checkpoints` verification (`verify_audit_chain()`).
- **`nexus_agent.sandbox`**: `GitWorktreeSandbox` for isolated worktrees/branches, serialized `--no-ff` merges gated by test/lint commands, `diff_stat` collection, and `auto_merge=False` branch retention for Arena review.
- **`nexus_agent.drivers`**:
  - `CLIDriver`: concurrent stdout/stderr pumping, NDJSON streaming parsers, safe `stdin` passthrough, Windows process-tree kill, false-exit-0 / 429 failover.
  - `presets`: `create_zcode_driver`, `create_workbuddy_driver`, `create_qoder_driver`, `create_autoclaw_driver`, `create_hermes_driver`, `create_opencode_driver`, `create_qianwen_driver`, `create_claude_driver`, `create_codex_driver`, `create_driver_from_config`.
  - `HTTPDriver` (loopback proxy-free), `WorkspaceDriver`, `Win32SilentDriver`.
- **`nexus_agent.diagnostics`**: four-state (`ready` / `unconfigured` / `broken` / `missing`) CLI probing with Windows `.cmd` wrapper inspection, concurrent version probing (default 8s timeout + process-tree kill), and secret-free config checks.
- **`nexus_agent.workflow`**: declarative DAG / Arena `WorkflowSpec`, Kahn cycle validation, artifact-passing execution, and ranked Arena comparisons.
- **`nexus_agent.core` / `skills` / `guardrails`**: runtime dynamic DAG expansion (`on_task_completed`), retries, upstream artifact SHA-256 checks, `BudgetCircuitBreaker`, and `PreFlightScanner`.
- **`nexus_agent.dashboard` & `nexus_agent.ui`**: zero-dependency HTTP/SSE mission control board with shared blackboard (`facts`), model selectors, artifact previews, inline git diff review, schedules, webhooks, and terminal streaming.
- **`nexus_agent.mcp_server` & `mcp_jobs`**: standard JSON-RPC 2.0 stdio MCP server with 8 tools and an in-memory background job registry.

---

## Declarative Agent Registry (`nexus.toml`)

Copy [`examples/nexus.example.toml`](./examples/nexus.example.toml) to `~/.nexus-agent/agents.toml` (global) or `<project>/nexus.toml` (project). Later layers override earlier ones; `--config` / `NEXUS_CONFIG_PATH` wins over both.

```toml
[defaults]
agent = "hermes"
timeout_seconds = 180
# env_file = ".env"

# Override a built-in preset (claude, codex, ...) or declare a new agent name
[agents.claude]
model = "claude-sonnet-4-5"

[agents.local_python]
label = "Local Python Stub"
executable = "python3"
command_template = "{exe} -c \"print('HELLO {task_id}')\""
capabilities = ["general", "testing"]
```

Run with `uv run nexus-agent run "Inspect repo" --agent local_python --config ./nexus.toml` or `--model <model>` for supported built-ins.

---

## Declarative Workflows (DAG & Arena)

Validate and run [`examples/workflow.example.toml`](./examples/workflow.example.toml) (3-node implement → parallel test & review DAG) or [`examples/arena.example.toml`](./examples/arena.example.toml) (2-agent isolated competition):

```bash
uv run nexus-agent workflow validate examples/workflow.example.toml
uv run nexus-agent workflow run examples/workflow.example.toml --working-dir <repo_dir> --db nexus.db --json
uv run nexus-agent workflow run examples/arena.example.toml --working-dir <repo_dir> --json
```

Arena mode forces separate worktrees with `auto_merge=False`, runs the same `gate_commands` on each candidate, keeps all branches intact, and prints a `rankings` table (by `gate_passed` then duration) plus a suggested `git merge --no-ff <branch>` command.

---

## MCP Tools (8)

| Tool | Purpose |
| :--- | :--- |
| `nexus_doctor` | Agent discovery; optional `probe` (four-state) and `config_path`. |
| `nexus_plan` | Compile an objective into a dependency-ordered DAG. |
| `nexus_verify_audit` | Verify SHA-256 checkpoint hash chain. |
| `nexus_run_cli_task` | Synchronous task; `use_worktree`, `gate_commands`, `fallback_preset`, `model`, `config_path`, `requires_approval`. |
| `nexus_submit_task` | Submit an async background job; returns `job_id` immediately. |
| `nexus_task_status` | Poll status, recent events, artifacts, merge gate, and audit validity. |
| `nexus_approve_task` | Approve/reject a `waiting_approval` job and resume it. |
| `nexus_run_workflow` | Execute a DAG/Arena workflow from a path or inline dict. |

---

## Optional Environment Variables

| Variable | Purpose |
| :--- | :--- |
| `NEXUS_SKILL_DB_PATH` | Path to an optional read-only SQLite skill catalog (`skills_vault.db`) shown in the dashboard. |
| `NEXUS_WORKSPACE_PRESETS` | Additional workspace preset paths separated by `os.pathsep` (`;` on Windows, `:` on POSIX). |
| `NEXUS_ALLOWED_ARTIFACT_ROOTS` | Extra directories allowed for dashboard image artifact previews (`os.pathsep`-separated). |

---

## Host Integration Pack (Antigravity Option C)

Templates and smoke-test tooling for pairing NexusAgent with Antigravity (keeping native browser/image tools while offloading external CLIs and worktree-isolated runs to NexusAgent):

- Guide: [docs/antigravity-hybrid-integration.md](./docs/antigravity-hybrid-integration.md)
- Templates: [integrations/antigravity/mcp_config.example.json](./integrations/antigravity/mcp_config.example.json) & [integrations/antigravity/skills/nexus-agent-orchestrator/SKILL.md](./integrations/antigravity/skills/nexus-agent-orchestrator/SKILL.md)
- Neutral-cwd MCP verifier:

```bash
python integrations/antigravity/verify_mcp_stdio.py --mcp-config ~/.gemini/config/mcp_config.json
```

---

## Contributing & License

Contributions are welcome — especially updated CLI presets, real-binary checks in `nexus-agent doctor`, and cross-platform terminal improvements.

Licensed under the [MIT License](./LICENSE).
