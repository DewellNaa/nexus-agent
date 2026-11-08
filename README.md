# 🌐 NexusAgent: 异构智能体操作系统 (Universal Heterogeneous Agent OS)

> **核心哲学**：**黑盒自治（保原生能力） + 双环工件黑板（促协同） + 虚拟驱动矩阵（保兼容）**

NexusAgent 旨在打破各厂商与各框架 Agent 的数据孤岛，提供一套不侵入内部 Prompt 与执行循环、同时纳管 CLI、桌面 GUI 与网络 API Agent 的统一协同操作系统。

---

## 🏛️ 核心架构

1. **统一模型层 (`nexus_agent.models`)**:
   - `TaskEnvelope`: 目标、输入工件指针、输出契约定义（绝不拼接无关聊天历史）。
   - `Artifact`: 结构化交付物（文件、Patch、JSON 报告、指标），以工件为核心交互实体。
   - `TaskLedger`: 双环动态任务账本（已知事实 Facts、子任务队列 Tasks、依赖拓扑）。

2. **虚拟驱动矩阵 (`nexus_agent.drivers`)**:
   - `CLIDriver`: 无头操控终端 Agent（如 ZCode、Claude Code、Aider），实时捕获流式输出。
   - `HTTPDriver`: 操控本地端口或云端 API（如 AutoClaw 本地 Loopback、Dify、Coze）。
   - `WorkspaceDriver`: 操控 IDE 类 Agent（如 Qoder、Cursor），基于工作区任务规范注入与 Git Worktree 隔离。
   - `Win32SilentDriver`: 操控 Windows 桌面客户端（如 Workbuddy），基于 UIA 树与 Win32 后台静默消息投递（支持无 GUI 环境优雅降级）。

3. **调度中枢与黑板 (`nexus_agent.core`)**:
   - `ArtifactBlackboard`: 工件总线，负责工件注册、提取、校验与分发。
   - `NexusOrchestrator`: 统一调度官，基于工件依赖拓扑动态唤醒下一个专精 Agent，实现确定性自愈与闭环。
