# 🌐 NexusAgent: 异构智能体操作系统 (Universal Heterogeneous Agent OS)

> **核心哲学**：**黑盒自治（保原生能力） + 双环工件黑板（促协同） + 虚拟驱动矩阵（保兼容） + 动态技能与前置护栏（保质量与安全）**

NexusAgent 旨在打破各厂商与各框架 Agent 的数据孤岛，提供一套不侵入内部 Prompt 与执行循环、同时纳管 CLI、桌面 GUI 与网络 API Agent 的统一协同操作系统。

---

## 🏛️ 核心架构体系

1. **统一模型层 (`nexus_agent.models`)**:
   - `TaskEnvelope`: 目标、输入工件指针、输出契约定义（绝不拼接无关聊天历史）。
   - `Artifact`: 结构化交付物（文件、Patch、JSON 报告、指标），以工件为核心交互实体（自带 SHA-256 哈希校验）。
   - `TaskLedger`: 双环动态任务账本（支持 SQLite 原子持久化与断点续跑）。

2. **虚拟驱动矩阵 (`nexus_agent.drivers`)**:
   - `CLIDriver`: 无头操控终端 Agent（如 ZCode、Claude Code、Aider），支持流式日志、无头任务卡模式、前置安全扫描与自动容灾自愈（Failover Recovery）。
   - `HTTPDriver`: 操控本地端口或云端 API（如 AutoClaw 本地 Loopback、Dify、Coze）。
   - `WorkspaceDriver`: 操控 IDE 类 Agent（如 Qoder、Cursor），基于工作区任务规范注入与 Git Worktree 隔离。
   - `Win32SilentDriver`: 操控 Windows 桌面客户端（如 Workbuddy），基于 UIA 树与 Win32 后台静默消息投递（支持无 GUI 环境优雅降级）。

3. **动态技能装卸 (`nexus_agent.skills`)**:
   - `SkillRegistry`: 借鉴 ByteDance DeerFlow 思想，Agent 初始只保持轻量灵魂，专业领域技能（`SKILL.md`）按任务意图动态挂载，用完即焚，杜绝上下文膨胀。

4. **企业级安全护栏与预算熔断 (`nexus_agent.guardrails`)**:
   - `PreFlightScanner`: 毫秒级拦截破坏性系统命令（如 `rm -rf`, `format`, 篡改系统核心注册表等）。
   - `BudgetCircuitBreaker`: 监控会话总耗时、子任务上限与重试次数，防止失控死循环与 Token 暴增。

5. **宏观编译器与调度中枢 (`nexus_agent.core`)**:
   - `NLPlanner`: 自然语言宏观规划器（启发式规则或大模型编译），将一句话需求秒级编译为 DAG 账本。
   - `NexusOrchestrator`: 统一调度双环，自动解析就绪节点、注入输入工件，驱动异构 Agent 并行执行。
