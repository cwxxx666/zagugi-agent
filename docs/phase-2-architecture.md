# zagugi Agent — Phase 2 架构设计

状态：设计交付，尚未实现。日期：2026-09-23。

依据：`agent.txt`；用户已确认 Phase 1 推荐方案。本阶段定义系统边界、模块职责、接口契约和验收方式，不编写项目实现。具体依赖版本与模型服务在 Phase 3 确定。

## 1. 已确认的边界

- Python 优先；本地单用户；CLI + FastAPI；暂不开发 Web UI。
- 单 Agent + 原生工具调用；Provider 可替换。
- Docker 执行用户代码；不可用时不回退到主机执行。
- 默认操作任务工作副本，原项目的更新通过独立、可审查的应用流程完成。
- 删除、依赖安装、网络访问和大范围覆盖需要批准具体操作。
- SQLite 保存任务元数据和事件，本地任务目录保存工作副本、快照和执行产物。
- 不实现自动 Git 克隆、在线搜索、多租户托管和多 Agent。

设计原则：模型提出动作，应用程序决定权限；测试工具提供事实，控制器决定任务状态；模型结束回答不等于任务成功。

## 2. 系统架构

```mermaid
flowchart TD
    User[用户] --> Entry[CLI / FastAPI]
    Entry --> Service[Task Service]
    Service --> Controller[Agent Controller]
    Controller --> Planner[Classifier / Planner]
    Controller <--> Provider[LLMProvider]
    Controller <--> Store[State Store / Event Store]
    Store --> SQLite[(SQLite)]
    Store --> Artifacts[任务产物目录]
    Controller --> Manager[Tool Manager]
    Manager --> Policy[参数校验 / 权限 / 预算]
    Policy --> Approval[Approval Service]
    Approval --> Dispatcher[Tool Dispatcher]
    Policy -->|无需批准| Dispatcher
    Dispatcher --> Files[文件与静态分析工具]
    Files <--> Workspace[工作副本 / Change Journal]
    Dispatcher --> Execution[Execution Manager]
    Execution --> Docker[受限 Docker 容器]
    Workspace -->|只挂载任务代码目录| Docker
    Files --> Observation[结构化工具结果]
    Docker --> Observation
    Observation --> Controller
    Controller --> Verify[Verification Gate]
    Verify -->|修复| Controller
    Verify -->|结束| Report[结果与验证报告]
    Report --> Entry
    Entry --> Apply[Review / Apply Service]
    Apply -->|校验基线并应用| Original[原项目]
```

CLI 和 API 使用相同的 Task Service，不分别实现 Agent 循环。单机一个服务进程、一个有界 worker，默认一次执行一个任务。API 提交任务后立即返回任务 ID；耗时执行不占用请求处理逻辑。

CLI 独立运行时复用服务层，使用同一个跨进程运行锁；若另一个实例已持锁，明确拒绝启动执行并提示使用已有 API。MVP 不配置多个 Uvicorn worker。

## 3. 模块职责与依赖方向

| 模块 | 职责 | 不负责 |
|---|---|---|
| Config | 环境变量、预算、模型配置、执行镜像、数据路径 | 保存密钥到任务状态 |
| Task Service | 创建、排队、查询、取消、批准、应用修改 | 模型推理 |
| Controller | 状态转换、调度、退出条件、错误恢复 | 直接读写项目文件或启动命令 |
| Classifier / Planner | 任务类型、验收标准、执行计划、重规划 | 授权危险操作 |
| Context Builder | 组织模型输入、裁剪与摘要 | 修改原始用户需求 |
| LLMProvider | 模型协议转换、工具调用标准化、用量统计 | 工具执行 |
| Tool Manager | Schema、策略、预算、执行记录、错误封装 | 自行扩大授权 |
| Workspace Manager | 安全路径、工作副本、快照、Diff、版本 | 修改系统配置 |
| Execution Manager | 容器运行、限额、取消、清理、输出捕获 | 在主机运行用户代码 |
| Verification Gate | 检查最新版本验证证据与验收条件 | 相信模型自报测试通过 |
| State / Event Store | 状态事务、事件序号、可恢复历史 | 持久化完整 Provider 请求头 |
| Review / Apply Service | 原项目冲突检查、应用、回滚 | 接受模型绕过审查 |

依赖方向：入口层 → 服务/编排层 → 领域接口 → 基础设施适配器。工具和执行适配器不依赖 API 层；Provider 不依赖具体工具实现。

## 4. Agent 编排

### 4.1 启动与规划

1. 校验请求和工作区，建立任务工作副本与基线清单。
2. 分配预算，检查执行环境可用性。
3. 结合用户需求及有限项目清单分类；分类结果只是路由建议。
4. 解释任务采用只读工具集；生成、Debug、重构采用写入和验证工具集。
5. 输出简短计划和验收标准。用户明确约束保留为不可被模型摘要覆盖的字段。

规划输出是结构化结果：任务类型、目标、步骤、预期产物、验证方式、关键缺失信息。无需索取或持久化模型私有思维链。

### 4.2 Act → Observe → Verify → Repair

每轮构建受预算控制的上下文，调用 Provider，验证工具调用，再顺序执行。MVP 即使收到一轮多个工具调用也顺序处理，防止读取、修改和测试间发生竞态。

工具结果按调用 ID 回传；外部内容附带来源和不可信标识。模型请求结束时，控制器检查验收条件。代码有修改但缺少最新验证证据时，要求补充验证；预算耗尽则返回未完成，而不是强行成功。

没有测试的项目先由 Agent 生成或提出有意义的测试；仅通过语法检查不能表述为功能已验证。解释类任务无需伪造测试步骤。

### 4.3 停止条件

| 条件 | 行为 |
|---|---|
| 验收条件满足 | succeeded，报告验证范围 |
| 需要关键输入 | waiting_input，保存明确问题 |
| 高风险工具等待批准 | waiting_approval，保存待执行动作 |
| Docker 或必要依赖不可用 | blocked，保留修改及受阻原因 |
| 达到任务预算 | exhausted，输出已尝试内容与剩余事项 |
| 不可恢复内部/Provider 错误 | failed，返回错误摘要 |
| 用户取消 | cancelling → cancelled，终止当前容器 |

## 5. State 与持久化

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> planning
    planning --> running
    planning --> waiting_input
    running --> waiting_input
    waiting_input --> planning: 收到补充信息
    running --> waiting_approval
    waiting_approval --> running: 批准或拒绝的观察结果
    running --> verifying
    verifying --> running: 验证失败且预算剩余
    verifying --> succeeded
    running --> blocked
    verifying --> blocked
    planning --> failed
    running --> failed
    verifying --> exhausted
    running --> exhausted
    running --> cancelling
    cancelling --> cancelled
```

图展示主路径；实现时使用集中式转换表，所有活动状态均允许取消或因服务中断进入 interrupted。不能通过 API 任意写入状态。

TaskState 契约：

| 字段组 | 主要字段 |
|---|---|
| 身份 | id、schema_version、created_at、updated_at |
| 请求 | user_request、constraints、task_type、acceptance_criteria |
| 工作区 | workspace_id、baseline_manifest、revision、changed_files |
| 进度 | status、plan、current_step、last_event_sequence |
| 行为 | tool_call_refs、observation_refs、error_refs |
| 验证 | verification_records、last_verified_revision |
| 等待 | pending_approval_id、pending_question |
| 预算 | model_rounds、tool_calls、repair_stalls、active_elapsed、token_usage |
| 结束 | outcome、final_result、limitations |

SQLite 表：tasks、events、tool_runs、approvals、verification_runs、changes。状态更新及对应事件在同一事务提交；工具结果较大时保存产物引用而非塞入状态 JSON。

事件字段：task_id、sequence、timestamp、type、summary、payload_ref。事件可用于 CLI 展示和 SSE 重连，不包含私有思维链。

重启恢复：将未结束任务标记 interrupted，按任务标签清理残留容器。只读操作可重新执行；不确定是否完成的写入、安装和命令不自动重放。用户显式恢复后重新检查文件清单与已有证据。

## 6. Provider 与上下文契约

Provider 输入：系统指令、消息列表、工具定义、调用超时和输出预算。输出统一为 AssistantTurn：用户可见文本、tool_calls、finish_reason、usage、provider_request_id。

ToolCall 统一为 id、name、arguments；各厂商适配器负责转换工具调用格式。第一个适配器接入支持工具调用的 OpenAI-compatible 服务，但不假设所有兼容服务支持相同字段。离线测试使用 ScriptedProvider，必须标记为模拟测试。

- 认证失败及不支持的功能立即返回配置错误。
- 限流、临时服务故障和网络超时有限重试，遵守服务端重试提示，并受总预算约束。
- 无效响应返回结构化错误；参数错误可让模型修正，不执行不合法调用。
- 记录供应商返回的用量；没有用量数据时标记 unavailable，估算值单独标记，不能当实际值。

上下文组成：固定系统规则、原始用户目标、当前计划、状态摘要、最近工具结果、按需读取的代码片段。为下一次输出预留空间；长结果截断后附产物引用和继续读取方式。摘要不能覆盖用户约束、待批准操作或验证事实。

## 7. Tool 架构与安全修改

工具注册项：名称、描述、参数模型、结果模型、权限类型、是否改变工作区、超时上限、执行器。初始实现可使用静态注册表，无需插件发现系统。

ToolResult：call_id、success、data、error_code、message、retryable、duration_ms、artifact_refs、workspace_revision。所有大小限制同时作用于持久化输出与模型输入，完整产物仍有单任务磁盘配额。

| 工具 | 核心参数 | 语义 |
|---|---|---|
| list_files | path、depth、limit | 有界遍历，不跟随链接 |
| read_file | path、start_line、end_line | 返回内容、版本哈希和截断信息 |
| search_code | query、paths、limit | MVP 默认字面量搜索，避免不受限正则 |
| write_file | path、content | 只创建新文件，限制大小 |
| edit_file | path、expected_hash、old_text、new_text | 旧片段必须唯一匹配，版本必须一致 |
| delete_file | path、expected_hash | 批准后删除并保留快照 |
| run_command | argv、cwd、timeout | 参数数组，仅在容器运行 |
| run_tests | targets、timeout | 固定 pytest runner，结构化测试结果 |
| analyze_code | path | Python AST 分析，限制文件大小 |
| lint_code / format_code | paths | 固定工具和配置；格式化记录 Diff |
| install_dependency | packages、versions | 独立安装动作，批准确切包与版本 |

修改顺序：校验路径 → 校验大小和版本 → 生成新内容及 Diff → 写快照 → 原子替换 → 更新修改记录和 revision。重复旧版本修改返回 conflict，要求重新读取。

文件工具拒绝绝对路径、上级越界、符号链接、Windows junction/reparse point、备用数据流及保留设备名。禁止访问 .git、.env、私钥等保护路径；.env.example 等例外由固定规则控制。保护规则是降低泄漏风险，不能替代用户检查提交给模型的源码内容。

大范围修改按单次与任务累计的文件数、变更行数判断，阈值在 Phase 3 固定。模型拆分多个小调用不能绕过累计阈值。

### 工作副本与原项目应用

创建工作副本时忽略 .git、虚拟环境、node_modules、构建产物及敏感路径，不跟随链接，限制文件数与总体积。显式告知被排除的必要文件；缺少凭据时测试可被标记受阻。

原项目不挂载给容器。每次测试结束和最终报告前重新扫描工作副本，捕获容器直接修改、创建和删除的文件，并拒绝异常链接及保护路径。验证记录同时保存运行前后清单；测试期间改写源码时，不能使用该结果证明新源码已通过验证。

应用修改是用户入口层操作，不暴露给模型作为普通工具。用户审阅 Diff 后批准最终变更集摘要；应用前重新验证原项目基线哈希。如果原项目已被外部修改，返回冲突，不覆盖。

应用采用锁、备份、逐文件原子替换及应用日志；多文件应用不是文件系统级原子事务。部分失败时尝试恢复并明确报告残留状态。回滚也校验当前版本，避免覆盖应用后用户的新修改。

## 8. Execution 设计

Executor 接口包含 capabilities、run、cancel、cleanup。ExecutionRequest 包含 task_id、run_id、argv、cwd、image、timeout、resource_limits、network_policy；ExecutionResult 包含 exit_code、stdout_ref、stderr_ref、duration、timed_out、cancelled、resource_error。

默认容器配置：非 root、只读根文件系统、受限临时目录、任务代码目录可写、network=none、CPU/内存/PID 限额、drop capabilities、no-new-privileges。禁止 privileged、host network 和 Docker Socket 挂载。

宿主机仅调用固定 Docker 管理程序，不执行来自模型的主机命令。镜像来自允许清单，使用固定版本或摘要；启动前检查镜像是否存在，缺失时给出明确安装步骤，不隐式下载任意镜像。

执行输出按流读取并有界写盘，达到上限时标记截断；超时、取消或任务预算耗尽均触发容器强制终止与清理。任务目录设置大小检查，并说明普通 Docker bind mount 不提供严格磁盘配额；因此 MVP 只面向本地受控项目，不声称能安全托管蓄意攻击的任意代码。

依赖安装批准与普通执行隔离。Python 包安装可能执行第三方构建代码；安装阶段也在受限容器内、不含凭据。默认批准表示允许该安装阶段联网，不宣称仅凭 Docker 网络开关可实现域名白名单。安装产物放入任务依赖目录，后续测试恢复断网。

run_command 不提供任意联网参数，网络能力由策略层控制。项目自带配置、测试插件、格式化器配置可能执行代码，所以 lint、format、test 均在容器运行。

## 9. 验证与 Debug Loop

```mermaid
sequenceDiagram
    participant C as Controller
    participant L as LLMProvider
    participant T as Tool Manager
    participant E as Execution Manager
    participant V as Verification Gate
    C->>L: 目标、报错、项目上下文
    L-->>C: 读取与复现工具调用
    C->>T: 校验并执行
    T->>E: 运行复现或现有测试
    E-->>C: 失败结果及产物
    C->>L: 失败观察
    L-->>C: 局部修复与测试请求
    C->>T: 应用修改并执行测试
    T->>E: 在最新工作副本验证
    E-->>C: 退出码与测试报告
    C->>V: 验收条件与版本化证据
    alt 通过
        V-->>C: 可完成，注明验证范围
    else 失败且预算充足
        V-->>C: 继续修复
        C->>L: 新失败结果
    else 受阻或预算耗尽
        V-->>C: 未完成及原因
    end
```

VerificationRecord：工作区 revision、输入/输出代码清单、命令、工具版本、退出码、测试数量、通过/失败/跳过数、耗时、报告引用、验证范围。pytest 未收集到测试不能算通过。

自动完成检查：必要产物存在、没有未处理的执行失败、最新验证与当前代码匹配、验收方式与任务相符。模型生成的测试只作为可见证据，不保证需求已完全满足。

测试文件变更纳入 Diff；禁止将删测试、放宽断言和跳过失败用例当作修复捷径。这类语义问题不能完全依靠简单规则识别，因此评估使用工作区外的独立验收用例，并将测试修改作为审查重点。

失败恢复区分四类：工具参数错误交回模型纠正；可重试模型故障有限重试；代码失败进入修复；环境故障明确受阻。不得无差别重试所有错误。

## 10. 权限与批准契约

批准记录绑定 task_id、tool_call_id、工具名、规范化参数哈希、工作区版本、具体 Diff 或安装包清单、有效期及决定。参数或目标版本改变后批准失效；批准只能消费一次。

拒绝操作产生结构化观察，Agent 可寻找权限范围内的替代方案，不反复提交相同动作。等待输入/批准期间不运行工具；暂停活动执行计时，另设等待保留期限。

本地 API 默认绑定 127.0.0.1；不启用宽泛 CORS，校验 Host/Origin，并使用本地访问令牌保护任务、批准和产物端点。CLI 直接服务调用不经 HTTP。工作区先由用户登记，模型不能选择任意主机路径。

API 密钥仅由 Provider 适配器读取，不出现在容器环境、日志或任务 JSON。源码送往远程模型是显式产品行为；日志脱敏无法保证删除源码中所有未知秘密，README 必须说明这一边界。

## 11. API 与 CLI 契约

以下为待实现接口设计，不表示目前已有可运行命令。

| API | 功能 |
|---|---|
| POST /workspaces | 用户登记允许的本地目录 |
| POST /tasks | 请求、workspace_id、预算；返回 202 和 task_id |
| GET /tasks/{id} | 状态、计划、修改摘要、验证结果 |
| GET /tasks/{id}/events | SSE；通过事件序号支持重连 |
| POST /tasks/{id}/input | 补充缺失信息 |
| POST /tasks/{id}/approvals/{approval_id} | 批准或拒绝指定操作 |
| POST /tasks/{id}/cancel | 请求取消；清理完成后 cancelled |
| POST /tasks/{id}/resume | interrupted 任务重新检查后显式恢复 |
| GET /tasks/{id}/diff | 获取当前变更与变更集摘要 |
| POST /tasks/{id}/apply | 提交已审阅的变更集摘要并应用 |
| POST /tasks/{id}/rollback | 按应用记录执行有版本校验的回滚 |
| GET /tasks/{id}/artifacts/{artifact_id} | 通过受控 ID 读取产物，禁止任意路径 |

CLI 命令族：workspace add、run、status、events、diff、approve、reject、input、cancel、resume、apply、rollback。默认 run 跟随事件显示；API 用同一服务逻辑。最终 CLI 退出码区分成功、未完成、取消和配置错误。

事件类型包括 task.created、plan.updated、tool.started、tool.completed、approval.required、verification.completed、task.finished。前端显示“正在读取文件”“测试失败，继续修复”等简短事实。

最终报告固定包含：完成状态、修改文件、核心修改、测试结果和版本、运行方式、未验证事项、原项目是否已应用。成功发生在工作副本时必须明确标注。

## 12. 项目目录规划

```text
zagugi-agent/
├── agent.txt
├── pyproject.toml
├── .env.example
├── .gitignore
├── README.md
├── src/zagugi/
│   ├── config.py
│   ├── agent/
│   │   ├── controller.py
│   │   ├── planner.py
│   │   ├── state.py
│   │   ├── context.py
│   │   ├── verification.py
│   │   └── prompts.py
│   ├── llm/
│   │   ├── base.py
│   │   ├── compatible.py
│   │   └── scripted.py
│   ├── tools/
│   │   ├── registry.py
│   │   ├── filesystem.py
│   │   ├── terminal.py
│   │   ├── testing.py
│   │   └── code.py
│   ├── execution/
│   │   ├── base.py
│   │   ├── manager.py
│   │   └── docker.py
│   ├── workspace/
│   │   ├── manager.py
│   │   ├── paths.py
│   │   ├── changes.py
│   │   └── apply.py
│   ├── security/
│   │   ├── policy.py
│   │   ├── approvals.py
│   │   └── redaction.py
│   ├── storage/
│   │   ├── sqlite.py
│   │   └── artifacts.py
│   ├── service.py
│   ├── api/
│   │   ├── app.py
│   │   └── routes.py
│   └── cli.py
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── security/
│   └── e2e/
├── benchmark/
│   ├── code_generation/
│   ├── debugging/
│   ├── refactoring/
│   ├── code_explanation/
│   └── project_tasks/
├── examples/
├── docker/
├── scripts/
└── docs/
    └── phase-2-architecture.md
```

运行数据默认放入项目外的用户应用数据目录，位置可配置；不放入模型可访问的工作副本。目录名称 zagugi-agent 表示项目逻辑根，本次实际工作根仍为 D:\agent，无需为了名称迁移已有材料。

## 13. 测试与架构验收

| 层级 | 必须覆盖的案例 |
|---|---|
| 单元 | 状态转换、预算、唯一片段修改、版本冲突、上下文截断、审批失效 |
| 工具 | 读写搜索、容器命令成功/失败/超时、pytest 无测试及失败报告 |
| 安全 | ../、绝对路径、链接/junction、秘密路径、Shell 元字符、批准参数篡改 |
| 集成 | Provider → 工具 → 工作区 → 执行 → 观察 → 修复 → 最新版本验证 |
| 故障恢复 | 服务限流、无效响应、取消、容器残留、运行中崩溃、应用中断 |
| 端到端 | 快排生成、逻辑 Bug 修复、解释不改文件、失败有界退出 |
| 应用修改 | 原项目漂移、用户新修改、部分应用失败、回滚冲突 |

Benchmark 保存任务描述、初始项目、公开测试、独立验收测试、约束和期望产物。记录实际模型、版本、参数、工具预算、镜像和依赖以支持复现。模拟 Provider 测试与真实模型评估分别出报告。

指标定义：工具准确率以合法且符合工具契约的调用数/总调用数计算；任务完成率以独立验收通过任务数/总任务数计算；Bug 修复率只统计 Debug 子集；恢复率只统计注入可恢复故障的任务。耗时区分活动执行与人工等待。需求理解和解释质量使用预定义评分规则，不能仅由 Agent 自评。

## 14. 默认预算与 Phase 3 输入

初始建议：20 次模型轮次、50 次工具调用、3 次连续无进展修复、单命令 60 秒、活动任务 10 分钟。Provider 重试计入时间和用量；相同调用在相同文件版本上反复返回相同失败视为无进展。具体 Token、磁盘、内存、PID 和大范围修改阈值在技术选型时根据环境确定。

Phase 3 需完成：确认 Python 与依赖版本、Provider 配置及能力、Docker Desktop/WSL2 可用性、执行镜像、资源阈值、跨平台文件锁方案、SQLite 初始化/迁移方式、测试矩阵和依赖锁定。

用户尚未提供具体模型服务和 Docker 情况，不影响本架构；这些不是已完成的环境验证。下一阶段先检查本机公开环境信息，不读取或展示 API Key；缺失的模型配置可在真正接入时补齐。

本阶段交付只有架构文档。没有项目实现、已运行测试或真实模型成功率，不能将设计描述为已经具备的功能。
