# 🌐 NexusAgent: Universal Heterogeneous Agent OS

> **核心哲学**：**黑盒自治（保原生能力） + 双环工件黑板（促协同） + 虚拟驱动矩阵（保兼容） + 动态技能与前置护栏（保质量与安全）**

NexusAgent 旨在打破各厂商与各框架 Agent 的数据孤岛，提供一套不侵入内部 Prompt 与执行循环、同时纳管终端 CLI、IDE 工作区、Windows 桌面客户端与 HTTP API Agent 的统一协同操作系统。

---

## 🏛️ 核心架构体系

1. **统一模型与持久账本 (`nexus_agent.models`)**
   - `TaskEnvelope`: 结构化任务目标、上游工件指针、输出契约、超时与参数隔离（绝不拼接冗长聊天历史）。
   - `Artifact`: 结构化交付物，自带 SHA-256 哈希并在上下游交接时自动核验完整性。
   - `TaskLedger`: 支持依赖拓扑调度与 SQLite 原子落盘；崩溃重启加载（`load_from_db`）时自动将中断的 `RUNNING` 任务恢复为 `PENDING` 断点续跑。

2. **虚拟驱动矩阵 (`nexus_agent.drivers`)**
   - `CLIDriver`: 专为终端 Agent 打造的生产级进程驱动：
     - 双协程队列并发排空 `stdout`/`stderr`（彻底规避 Windows 64KB 管道死锁）；
     - 识别“假退出码 0 / 假 success”下的鉴权、登录与额度耗尽（如 Workbuddy、QoderCLI、`[1113]`、HTTP 429）；
     - 兼容 Hermes 与 Claude Code / Workbuddy / Qoder `stream-json` (NDJSON) 流式事件、`assistant` 消息与 Token 统计提取；
     - 安全 `stdin` 管道与无头任务卡（`TASK_CARD.md`）模式、超时 Windows 进程树级强杀（`taskkill /F /T`）、以及多级 `fallback_driver` 自动故障转移；
     - 支持目标命令与 `TaskEnvelope.goal` 双重 `PreFlightScanner` 拦截。
   - `presets`: 开箱即用桌面/CLI 驱动工厂（`create_zcode_driver`, `create_workbuddy_driver`, `create_qoder_driver`, `create_autoclaw_driver`, `create_hermes_driver`）。
   - `HTTPDriver`: 适配云端及本地 Loopback 服务（对 `127.0.0.1` / `localhost` / `::1` 自动禁用系统代理干扰）。
   - `WorkspaceDriver`: 基于工作区文件规范注入与产物文件监听适配 IDE Agent。
   - `Win32SilentDriver`: 基于 Win32 消息投递的非劫持桌面控制（无 GUI 环境优雅降级）。

3. **动态技能与安全熔断 (`nexus_agent.skills`, `nexus_agent.guardrails`)**
   - `SkillRegistry`: 按任务目标动态解析并挂载 `SKILL.md` 规范。
   - `PreFlightScanner`: 毫秒级拦截高危破坏性命令。
   - `BudgetCircuitBreaker`: 限制最大子任务数、单任务重试上限与总耗时。

4. **规划与调度中枢 (`nexus_agent.core`)**
   - `NLPlanner`: 自然语言目标到 DAG 账本编译（启发式与 LLM 双模式）。
   - `NexusOrchestrator`: 并发拓扑调度、自动技能挂载、上游产物 SHA-256 核验、重试治理（`TaskNode.max_retries`）、链式上游失败穿透与真环路死锁识别。

---

## 🚀 快速开始

```bash
# 安装开发环境依赖
uv sync --extra dev

# 检查本机已安装的终端 Agent 生态
uv run nexus-agent doctor

# 查看代码质量与测试
uv run ruff check .
uv run pytest -v
```

### 多级 Failover 与异构 DAG 示例

```python
from nexus_agent import (
    ArtifactBlackboard,
    NexusOrchestrator,
    TaskEnvelope,
    TaskLedger,
    TaskNode,
    create_hermes_driver,
    create_workbuddy_driver,
    create_zcode_driver,
)

hermes = create_hermes_driver()
workbuddy = create_workbuddy_driver(fallback_driver=hermes)
zcode = create_zcode_driver(working_dir="./repo")

orch = NexusOrchestrator(
    blackboard=ArtifactBlackboard("./artifacts"),
    ledger=TaskLedger(db_path="./ledger.db"),
)
orch.register_driver(workbuddy)
orch.register_driver(zcode)
orch.submit_task(TaskNode(task_id="t1", assigned_agent_id="workbuddy", envelope=TaskEnvelope(task_id="t1", goal="Draft spec")))
```
