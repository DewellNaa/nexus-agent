# NexusAgent：轻量级异构多 Agent 编排器与 MCP Server

[English README](./README.md) · [MIT License](./LICENSE)

> **项目说明**：轻量级、Windows 友好、可审计的多 CLI 编排器（实验性 / 社区协作欢迎 PR）。核心运行时依赖仅 `pydantic` 与 `httpx`，按 MIT 协议原样提供，欢迎提交新 CLI 预设与改进。

![NexusAgent 中央操控看板](./docs/images/dashboard.png)

> **核心哲学**：**黑盒自治（保原生能力） + 双环工件黑板（促协同） + 虚拟驱动矩阵（保兼容） + 沙箱与审计护栏（保安全可溯）**

NexusAgent 将 **LangGraph（人机审批/不可变快照）**、**微软 UFO³（运行时动态图扩展）**、**Bernstein（Git Worktree 隔离/合并闸门/加密审计链）** 与 **OpenClaw（Skills + MCP 标准生态）** 四类最佳实践融为一体，不侵入各家 Agent 内部 Prompt 与执行循环即可统筹终端 CLI、IDE、桌面窗口与 HTTP API Agent 协同完成复杂工程交付。

---

## 与主流开源方案的定位对比

| 项目 | 核心定位 | 系统侧重 | 内置国产 CLI 预设 | 依赖体量 |
| :--- | :--- | :--- | :--- | :--- |
| **NexusAgent** | 轻量编排器 + 防篡改账本 + MCP Server | **Windows 友好** / 跨平台 | **是**（`ZCode`、`WorkBuddy/CodeBuddy`、`QoderCLI`、`QianWen`、`AutoClaw`、`Hermes` 及 `agy`/`opencode`/`gemini`） | 仅 `pydantic` + `httpx` |
| **Orca / Emdash** | 桌面 GUI 工作台、可视 Diff 与 PR 审阅 | macOS / Windows / Linux | 需自行配置 wrapper | 桌面端（Node/TS/Rust） |
| **Paperclip** | “AI 公司”角色架构、预算与汇报链治理 | 跨平台 | 需自行编写 adapter 包 | Node.js + React |
| **AWS Labs CAO** | 主从 CLI 会话委派 | Linux / macOS（强依赖 `tmux`） | 需自行编写 provider | Python + `tmux` |

---

## 核心能力矩阵（v0.6.0）

1. **防篡改持久账本与 HITL 审批 (`nexus_agent.models`)**
   - `TaskEnvelope` / `Artifact`（SHA-256 校验）/ `TaskLedger`（SQLite 原子持久化）。
   - **崩溃恢复**：`TaskLedger.load_from_db()` 自动重排队意外中断的 `RUNNING` 任务。
   - **人机卡点 (`WAITING_APPROVAL`)**：`TaskNode(requires_approval=True)` 挂起等待人工 `resume_task()` / `nexus-agent resume --approve` 放行，下游任务自动等待不误判死锁。
   - **SHA-256 哈希链式审计**：每次状态迁移落盘 `task_checkpoints` 链，`verify_audit_chain()` 可检验是否遭遇篡改。

2. **Git Worktree 沙箱与测试合并闸门 (`nexus_agent.sandbox`)**
   - `GitWorktreeSandbox` 为每个 `use_worktree=True` 任务拉出独立 `git worktree` 与临时分支；
   - 完成后先在隔离目录执行 `gate_commands`（如单测/Lint），**闸门全绿才串行 `--no-ff` 合入主分支**，失败或冲突则干净中止并清理，杜绝并发 Agent 互相踩代码。

3. **虚拟驱动与桌面预设矩阵 (`nexus_agent.drivers`)**
   - `CLIDriver`：双协程管道防死锁、假退出码 0 / 假 `success` JSON 鉴权额度拦截、Hermes & Claude 风格 NDJSON 流解析、`stdin` 安全透传、Windows `taskkill /F /T` 超时强杀、多级 `fallback_driver` 自动切换、任务级并发隔离 `working_dir`。
   - `presets`：开箱即用预设 `create_zcode_driver`、`create_workbuddy_driver`、`create_qoder_driver`、`create_autoclaw_driver`、`create_hermes_driver`、`create_opencode_driver`、`create_qianwen_driver`。
   - `HTTPDriver`（Loopback 免代理干扰）、`WorkspaceDriver`、`Win32SilentDriver`。

4. **动态 DAG 扩展、技能与安全护栏 (`nexus_agent.core`, `skills`, `guardrails`)**
   - `NexusOrchestrator` 支持 `on_task_completed` 回调（按运行期新发现的 `FactRecord` / `Artifact` 动态追加并行子任务）、`TaskNode.max_retries` 自动重试、上游工件 SHA-256 核验与 `BudgetCircuitBreaker` 预算熔断。
   - `PreFlightScanner` 同时校验渲染命令与 `task.goal` 文本。

5. **CLI 直跑、零依赖 Web 看板与原生 MCP Server (`nexus_agent.cli`, `nexus_agent.dashboard`, `nexus_agent.mcp_server`)**
   - `nexus-agent doctor`：探测本机已安装终端 Agent。
   - `nexus-agent run` / `nexus-agent resume`：终端直跑任务、Worktree 隔离、HITL 审批恢复与审计校验。
   - `nexus-agent board`：零依赖 HTTP/SSE 中央操控看板（共享黑板、Diff 审阅、产物预览、定时/Webhook、交互终端）。
   - `nexus-agent mcp`：标准 JSON-RPC 2.0 Stdio MCP Server，向 Claude / Cursor / Antigravity / OpenClaw 暴露 `nexus_doctor`、`nexus_plan`、`nexus_verify_audit`、`nexus_run_cli_task` 工具。

---

## 快速开始

```bash
# 安装依赖（Python >= 3.10）
uv sync --extra dev

# 1. 探测本机已安装的桌面/终端 Agent
uv run nexus-agent doctor

# 2. 使用隔离 Worktree + 测试闸门 + 人工卡点运行并落盘审计
uv run nexus-agent run "Refactor auth module" --agent zcode --worktree --gate "uv run pytest -q" --db nexus.db --require-approval

# 3. 人工审批放行并继续跑完工作流
uv run nexus-agent resume --db nexus.db --ledger-id <ledger_id> --approve task_1 --agent zcode

# 4. 启动零依赖中央看板 (http://127.0.0.1:8765)
uv run nexus-agent board --host 127.0.0.1 --port 8765 --db nexus_board.db

# 5. 作为 MCP Server 接入支持 MCP 的主控客户端
uv run nexus-agent mcp

# 6. 运行规范检查与全量测试
uv run ruff check .
uv run pytest -v
```

Windows 下也可直接通过 `launch_board.bat` / `launch_board.ps1` 启动看板。

---

## 可选环境变量

| 变量名 | 用途 |
| :--- | :--- |
| `NEXUS_SKILL_DB_PATH` | 可选的只读 SQLite 技能库路径（如 `skills_vault.db`），用于在看板展示技能列表。 |
| `NEXUS_WORKSPACE_PRESETS` | 额外的工作区预设目录，使用系统分隔符分隔（Windows 为 `;`，POSIX 为 `:`）。 |
| `NEXUS_ALLOWED_ARTIFACT_ROOTS` | 看板图片产物预览允许读取的额外根目录（使用系统分隔符分隔）。 |

---

## Antigravity 两层混合编排接入（Option C）

仓库提供完整的 Antigravity 原生工具 + NexusAgent 混合协同接入包与避坑指南（保留浏览器、生图与原生 IDE 能力，将外部桌面 CLI、Git Worktree 并发隔离与长程审计链交由 NexusAgent）：

- **落地指南**：[docs/antigravity-hybrid-integration.md](docs/antigravity-hybrid-integration.md)
- **标准模板**：[integrations/antigravity/mcp_config.example.json](integrations/antigravity/mcp_config.example.json) 与 [integrations/antigravity/skills/nexus-agent-orchestrator/SKILL.md](integrations/antigravity/skills/nexus-agent-orchestrator/SKILL.md)
- **中立目录 Stdio 冒烟验收**：

```bash
python integrations/antigravity/verify_mcp_stdio.py --mcp-config ~/.gemini/config/mcp_config.json
```

---

## 开源协议

[MIT License](./LICENSE)
