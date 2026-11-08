# 🤖 ZCODE_TASK.md: NexusAgent 核心实现任务卡

## 🎯 任务定位
实现 **NexusAgent (Universal Heterogeneous Agent OS)** 的完整核心代码库与单测套件。
严格遵循**“黑盒自治（保原生能力） + 双环工件黑板（促协同） + 虚拟驱动矩阵（保兼容）”**原则，代码风格严谨、强类型注解（Pydantic v2）、异步高效（asyncio + httpx）、测试覆盖率 100%。

---

## 📁 待实现文件清单与规范要求

### 1. 模型层 (`src/nexus_agent/models/`)
* **`src/nexus_agent/models/__init__.py`**: 导出所有模型类。
* **`src/nexus_agent/models/envelope.py`**:
  * `EventType(str, Enum)`: `THINKING`, `TOOL_CALL`, `PROGRESS`, `ARTIFACT_PRODUCED`, `ERROR`, `COMPLETED`
  * `AgentEvent(BaseModel)`: `task_id: str`, `event_type: EventType`, `raw_payload: str`, `timestamp: float = Field(default_factory=time.time)`, `metadata: dict = Field(default_factory=dict)`
  * `Artifact(BaseModel)`: `artifact_id: str`, `name: str`, `artifact_type: str`, `uri: str`, `content_hash: Optional[str] = None`, `metadata: dict = Field(default_factory=dict)`
  * `TaskEnvelope(BaseModel)`: `task_id: str`, `goal: str`, `input_artifacts: List[Artifact] = Field(default_factory=list)`, `parameters: dict = Field(default_factory=dict)`, `output_contract: dict = Field(default_factory=dict)`, `timeout_seconds: int = 300`
  * `AgentManifest(BaseModel)`: `agent_id: str`, `name: str`, `driver_type: str`, `capabilities: List[str] = Field(default_factory=list)`, `metadata: dict = Field(default_factory=dict)`
* **`src/nexus_agent/models/ledger.py`**:
  * `TaskStatus(str, Enum)`: `PENDING`, `RUNNING`, `COMPLETED`, `FAILED`, `CANCELLED`
  * `FactRecord(BaseModel)`: `fact_id: str`, `content: str`, `source_agent: str`, `timestamp: float = Field(default_factory=time.time)`
  * `TaskNode(BaseModel)`: `task_id: str`, `assigned_agent_id: str`, `envelope: TaskEnvelope`, `dependencies: List[str] = Field(default_factory=list)`, `status: TaskStatus = TaskStatus.PENDING`, `result_artifacts: List[Artifact] = Field(default_factory=list)`, `error_message: Optional[str] = None`
  * `TaskLedger(BaseModel)`: 动态任务账本
    * `ledger_id: str`, `tasks: Dict[str, TaskNode] = Field(default_factory=dict)`, `facts: List[FactRecord] = Field(default_factory=list)`
    * 方法:
      - `add_task(self, task: TaskNode) -> None`
      - `get_ready_tasks(self) -> List[TaskNode]`: 返回所有 dependencies 均为 COMPLETED 且自身为 PENDING 的任务
      - `record_fact(self, content: str, source_agent: str) -> FactRecord`
      - `update_task_status(self, task_id: str, status: TaskStatus, artifacts: Optional[List[Artifact]] = None, error: Optional[str] = None) -> None`
      - `is_finished(self) -> bool`: 所有任务均为 COMPLETED / FAILED / CANCELLED

### 2. 虚拟驱动层 (`src/nexus_agent/drivers/`)
* **`src/nexus_agent/drivers/__init__.py`**: 导出所有 Driver。
* **`src/nexus_agent/drivers/base.py`**:
  * `BaseAgentDriver(ABC)`:
    * `__init__(self, manifest: AgentManifest)`
    * `@abstractmethod async def dispatch(self, task: TaskEnvelope) -> AsyncIterator[AgentEvent]`
    * `@abstractmethod async def interrupt(self, task_id: str) -> bool`
* **`src/nexus_agent/drivers/cli_driver.py`**:
  * `CLIDriver(BaseAgentDriver)`:
    * 支持在命令模板（如 `python worker.py {goal}` 或 `zcode -p "{goal}"`）中注入变量。
    * 采用 `asyncio.create_subprocess_shell` 执行，异步逐行流式读取 stdout/stderr，发射 `AgentEvent(EventType.PROGRESS)`。
    * 检测退出码：0 发射 `COMPLETED`，非 0 发射 `ERROR`。
    * 实现 `interrupt(task_id)`：安全终止进程。
* **`src/nexus_agent/drivers/http_driver.py`**:
  * `HTTPDriver(BaseAgentDriver)`:
    * 适配 AutoClaw 本地端口、Dify、Coze 等 REST/SSE 接口。
    * 采用 `httpx.AsyncClient` 发送 POST 请求，处理响应结果并提取工件。
    * 实现 `interrupt(task_id)`。
* **`src/nexus_agent/drivers/workspace_driver.py`**:
  * `WorkspaceDriver(BaseAgentDriver)`:
    * 适配 Qoder 或文件触发型 IDE Agent。
    * 在指定的 `workspace_dir` 下写入任务规范文件（如 `task_spec.json`）。
    * 轮询监听产出工件（通过检查目标工件文件是否存在或超时）。
* **`src/nexus_agent/drivers/win32_driver.py`**:
  * `Win32SilentDriver(BaseAgentDriver)`:
    * 适配 Windows 桌面客户端（如 Workbuddy）。
    * 内部使用 `ctypes.windll.user32` 查找窗口句柄并发送消息（`PostMessageW`）。
    * **关键防御**：在非 Windows 系统或无图形环境时，必须优雅降级为模拟模式（Mock Mode），严禁抛出 ImportError 或崩溃。

### 3. 调度与黑板中枢 (`src/nexus_agent/core/`)
* **`src/nexus_agent/core/__init__.py`**: 导出核心组件。
* **`src/nexus_agent/core/blackboard.py`**:
  * `ArtifactBlackboard`:
    * 内存与文件结合的工件总线。
    * `register_artifact(self, artifact: Artifact) -> None`
    * `get_artifact(self, artifact_id: str) -> Optional[Artifact]`
    * `list_artifacts(self) -> List[Artifact]`
    * `save_text_artifact(self, name: str, text: str, artifact_type: str = "text") -> Artifact`：自动将文本存入工作区并计算 SHA-256 哈希。
* **`src/nexus_agent/core/orchestrator.py`**:
  * `NexusOrchestrator`:
    * 构造函数接收 `blackboard: Optional[ArtifactBlackboard] = None`, `ledger: Optional[TaskLedger] = None`
    * `register_driver(self, driver: BaseAgentDriver) -> None`
    * `submit_task(self, task: TaskNode) -> None`
    * `run_until_complete(self) -> TaskLedger`:
      * 异步轮询调度循环。提取就绪任务，并发调用对应的 `driver.dispatch(task)`。
      * 收集产出的工件注册到 `blackboard`，并在任务完成后更新 `TaskLedger` 触发依赖链的下游任务。
      * 当所有任务结束时返回最终 `TaskLedger`。

### 4. 命令行入口 (`src/nexus_agent/cli.py`)
* 提供一个标准的 CLI 入口 `main()`，支持展示 NexusAgent 版本、查看可用驱动与基本诊断信息。

### 5. 单元测试套件 (`tests/`)
编写覆盖率极高的 pytest 单元测试套件：
* `tests/test_models.py`: 测试 `TaskEnvelope`, `Artifact`, `AgentEvent`, `AgentManifest` 序列化与校验。
* `tests/test_ledger.py`: 测试依赖拓扑调度（如 Task A -> Task B，A 未完成前 B 不在 ready 队列；A 完成后 B 变为 ready）。
* `tests/test_blackboard.py`: 测试工件注册、哈希计算、文本保存与检索。
* `tests/test_cli_driver.py`: 测试异步 CLI 命令调用、流式事件发射与中断。
* `tests/test_http_driver.py`: 测试 HTTP 驱动与异常处理（可用 unittest.mock 或 Mock transport）。
* `tests/test_workspace_driver.py`: 测试工作区任务规范写入与文件工件产出监听。
* `tests/test_win32_driver.py`: 测试 Win32 静默驱动的降级与模拟执行。
* `tests/test_orchestrator.py`: 测试完整的端到端编排：
  * 创建包含 2 个串联任务的 TaskLedger（任务 1 由 Mock CLI 产出工件，任务 2 由 Mock HTTP 读取该工件并完成），验证 `run_until_complete` 能完美串联所有 Agent 并将账本置为全部 COMPLETED。

---

## ⚡ 验收门禁 (Guardrails)
1. 运行 `uv run pytest -v`：**100% 测试通过**。
2. 运行 `uv run ruff check .`：**零警告、零报错**。
