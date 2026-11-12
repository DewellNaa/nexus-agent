# Antigravity 两层混合编排接入方案（Option C 完整落地过程）

> 本文档沉淀了 **Antigravity + NexusAgent 两层混合编排（Option C）** 的架构决策、安装配置步骤、工程避坑要点与端到端 Stdio MCP 验收流程。配套可复用资产位于 [integrations/antigravity/](../integrations/antigravity/)。

---

## 1. 架构决策：为什么采用两层混合（Option C）？

在已有本地多 Agent 体系（Antigravity 原生子智能体/Swarm、外部终端 CLI、IDE 专属 MCP 工具）中，最稳妥高效的方式**不是**“一刀切全部替换为 CLI”，也**不是**仅靠单一提示词手写终端命令，而是分层分工：

| 任务特征 | 建议路由层 | 核心依据 |
| :--- | :--- | :--- |
| 浏览器 UI 操作（`browser`）、生图（`image-generator`）、商店/本地文件 MCP 查询（如 `shopify-dev`、`everything-search`）、单仓日常结对改写 | **Antigravity 原生层**（`invoke_subagent` / `swarm` / 原生工具） | 最低延迟、直接复用原生沙箱/浏览器权限，无需额外进程序列化开销。 |
| 调度外部桌面或 CLI Agent（`zcode`、`workbuddy`、`qoder`、`autoclaw`、`hermes`） | **NexusAgent 编排层**（`nexus-agent` MCP 或 CLI） | 内置双协程管道防死锁、假退出码 0 / `429` 拦截与多级 `fallback_driver` 自动容灾切换。 |
| 多个并发任务修改**同一个 Git 仓库** | **NexusAgent 编排层**（`--worktree --gate` / `GitWorktreeSandbox`） | 为每个任务自动拉出独立 `git worktree` + 分支，测试/Lint 闸门通过后再串行 `--no-ff` 合入。 |
| 长程断点恢复、人机卡点审批与可验证审计 | **NexusAgent 编排层**（`--db ... --require-approval`） | SQLite 原子落盘、`WAITING_APPROVAL` 人工放行以及 SHA-256 链式防篡改检查点。 |

**兼容性原则**：接入 Option C 时，保留原有技能（如 `agentic-oss-forge`、`zcode-orchestrator`、`native_swarm`）与现有 MCP 服务不动；同时让外部 CLI 任务继续复用 `agentic-oss-forge` 的 AST 骨架压缩与行为等价性验证规范，控制上下文 Token 成本。

---

## 2. 落地实施四步法

### 步骤 1：在 Antigravity 全局配置中注册 Stdio MCP Server

打开用户级 MCP 配置文件 `~/.gemini/config/mcp_config.json`（Windows 下通常为 `%USERPROFILE%\.gemini\config\mcp_config.json`），保留原有 `mcpServers` 条目并追加 `"nexus-agent"`（示例模板见 [mcp_config.example.json](../integrations/antigravity/mcp_config.example.json)）：

```json
{
  "mcpServers": {
    "nexus-agent": {
      "command": "<path-to-nexus-agent>\\.venv\\Scripts\\python.exe",
      "args": [
        "-m",
        "nexus_agent.cli",
        "mcp"
      ]
    }
  }
}
```

> **为什么直接指向虚拟环境 Python，而不是 `uv run`？**
> 1. **消除工作目录敏感性**：MCP Host 拉起子进程时默认 cwd 往往在用户目录而非仓库目录，直接运行 `.venv` 解释器不依赖 `--directory` 或环境同步。
> 2. **保证 Stdio 通道纯净（`STDERR == ""`）**：避免包管理器检查环境时往 `stderr` 输出诊断或提示文本，导致部分严格型 MCP 客户端误判或产生噪声，同时省去每次启动的冷开销。

### 步骤 2：安装全局混合路由 Skill

将 [integrations/antigravity/skills/nexus-agent-orchestrator/SKILL.md](../integrations/antigravity/skills/nexus-agent-orchestrator/SKILL.md) 复制到 Antigravity 的全局技能目录：

```text
~/.gemini/config/skills/nexus-agent-orchestrator/SKILL.md
```

按实际本机路径替换其中的 `<nexus-agent-root>` 占位符即可。安装后：
- 涉及浏览器/生图/原生 IDE 协作时继续走原生工具；
- 涉及外部 CLI 派发、Worktree 隔离合并、Failover 切换或 HITL 审计链时，Skill 会自动引导调用 `nexus_doctor` / `nexus_plan` / `nexus_run_cli_task` / `nexus_verify_audit` 或对应 CLI 命令。

### 步骤 3：从“中立工作目录”执行真实 Stdio JSON-RPC 验收

切勿只在仓库根目录或单测内校验——MCP 客户端平时会在**仓库外部的中立工作目录**拉起服务器进程。仓库内置了零第三方依赖的验收脚本 [verify_mcp_stdio.py](../integrations/antigravity/verify_mcp_stdio.py)：

```bash
# 方式 A：直接验证当前仓库 .venv 中的 nexus-agent MCP
python integrations/antigravity/verify_mcp_stdio.py

# 方式 B：严格读取并验证 Antigravity 真实全局 mcp_config.json 中的命令
python integrations/antigravity/verify_mcp_stdio.py --mcp-config ~/.gemini/config/mcp_config.json
```

该脚本会在 `tempfile.TemporaryDirectory()`（仓库外中立目录）中拉起子进程，依次向 `stdin` 写入：
1. `initialize`
2. `notifications/initialized`（通知类型，校验服务端**不会**误发响应）
3. `tools/list`（校验完整暴露 4 个工具：`nexus_doctor`、`nexus_plan`、`nexus_verify_audit`、`nexus_run_cli_task`）
4. `tools/call`（调用 `nexus_doctor` 探测本机可执行外部 CLI）

并强制断言：
- 子进程退出码 `returncode == 0`
- 标准错误流长度 `stderr_len == 0`
- 返回整好 3 条有效 JSON-RPC 2.0 响应且 `nexus_doctor` 无错误。

### 步骤 4：重载生效与外部 CLI 运行前提

1. **重载会话配置**：Antigravity 会话启动时会锁定当次的 MCP 与 Skill 清单；新增配置写入磁盘后，需在界面通过 **Additional Options (...) > MCP Servers** 重新加载（或开启新会话）使 `nexus-agent` 工具与路由 Skill 生效。
2. **外部客户端前提**：`nexus_doctor` 返回 `ready` 仅表示相应可执行文件已位于系统 `PATH`；实际通过各外部桌面 CLI 发起真实 LLM 调用时，仍需对应客户端已登录且账号额度/余额可用（发生额度或 `429` 异常时，`CLIDriver` 会配合 `fallback_driver` 自动触发容灾切换）。
