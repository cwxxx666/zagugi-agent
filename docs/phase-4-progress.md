# Phase 4 开发记录

## 模块 1：项目骨架与 Config（已完成）

- src 布局、pyproject.toml、独立 .venv、安装和测试说明。
- Pydantic Settings 配置模型，ZAGUGI_ 环境变量、显式 dotenv、不可变配置。
- Provider URL 规则、执行预算、资源参数及跨字段一致性校验。
- SecretStr 密钥字段排除于 repr 和默认序列化，safe_summary 仅返回运行元数据。
- 忽略安装包、虚拟环境、密钥文件和测试缓存。
- requirements/dev-win-py313.txt 保存已验证环境的精确依赖版本，不冒充跨平台或带哈希锁文件。

验证环境：Windows / Python 3.13.5。33 项配置测试通过；当前 106 条可执行语句覆盖率 100%；pip check、ruff check、ruff format --check 通过。覆盖率仅对应当前配置模块，不代表 Agent 或安全系统已完成验证。Python 3.12/Linux 尚未验证。

尚未实现：Provider、State、Planner、Controller、文件工具、Execution Manager、Debug Loop、审批、CLI/API 和 Benchmark。Docker/WSL 的 hello-world 验证属于环境验证。

下一模块：Provider 抽象、模拟 Provider、HTTP 适配器及限流/超时/非法响应测试。无需真实 API Key 即可先验证协议和编排契约，真实模型联调另行报告。

## 模块 2：LLM Provider（已完成离线验证）

- 定义 ProviderRequest、Message、ToolDefinition、ToolCall、AssistantTurn、TokenUsage 和 LLMProvider 协议。
- ScriptedProvider 明确标记模拟结果，支持失败脚本和耗尽错误。
- HTTPX 异步适配器支持非流式工具调用、结果往返、资源关闭和取消。
- 有界请求/响应、严格 JSON、有限重试、Retry-After 和总 deadline；不跟随重定向、不自动使用环境代理。
- 不执行模型工具；未知工具、畸形参数与截断响应直接拒绝；具体 Schema、权限和任务预算交由后续控制器/工具管理器。
- 新增 39 项 Provider 测试，加上原有 33 项，合计 72 项通过。Ruff 和 pip check 通过，依赖快照已更新。

验证仅为 Windows / Python 3.13.5 离线协议测试，未调用真实模型。下一模块为 State、SQLite 和事件存储。

## 模块 3：Agent State 与 SQLite（已完成）

- 不可变状态模型、计划与用量字段、集中式状态转换和验证版本约束。
- tasks/events schema v1，原子写入、版本冲突保护、事件分页、重读与状态查询。
- 显式中断恢复，不自动重放动作；服务独占锁和容器清理仍由后续模块实现。
- 20 项新增测试，包括真实事务回滚和两个线程竞争同一版本。修复测试连接未关闭的问题后，使用 `pytest -W error` 验证全部 92 项通过。
- 无新增外部依赖。工具、审批和验证详情表将在对应模块通过迁移添加。文档见 state-storage.md。

下一模块：Controller 的有界调度基础、Planner 和上下文管理；先使用模拟 Provider 和工具执行接口验证循环，不将其当作完整真实编码闭环。

## 模块 4：Controller / Planner / Context（编排基础已完成）

- 结构化 submit_plan 控制工具、类型化宿主工具接口、有界执行与验证失败反馈。
- 保留原始目标并按完整工具交换裁剪上下文；记录模拟标识和估算 Token。
- 代码任务需要当前版本证据；工具清单外动作不执行；异常持久化为安全状态。
- 新增 19 项测试；全部 111 项在 `pytest -W error` 下通过，Ruff 检查通过。
- 当前测试使用模拟工具，真实文件/容器操作、工具审批、恢复、服务锁和完整产物审计仍未实现。具体接口边界见 controller.md。

下一模块：工作副本、路径安全、文件读写与搜索、局部修改和 Diff。

## 模块 5：工作副本与文件工具（已完成当前范围）

- 真实工作副本复制、秘密/链接排除、文件哈希、跨实例文件锁。
- list/read/search/write/edit 工具；只创建新文件，精确局部修改，Diff、快照和带冲突校验的最近一次回滚。
- pending 写入标记用于中断后阻止盲目继续，原项目不写入。
- FileRuntime 对接 Controller 协议，默认只读，模型不能自行授权写入。删除/大规模写入因审批模块尚未实现而明确阻止。
- filelock 已加入项目虚拟环境及精确版本快照。
- 新增 36 项测试，35 通过、1 因 Windows symlink 权限跳过；junction、硬链接、并发版本冲突、原项目保护、Diff 和回滚通过。
- 全项目 146 通过、1 跳过，pytest -W error、Ruff、pip check 通过。路径竞态等边界明确记录于 workspace.md，不宣称完整安全沙箱。

下一模块：Execution Manager / Docker 与命令/测试工具；容器修改后必须扫描并对账工作区，然后再认定验证证据有效。

## 模块 6：Docker 执行与测试（已完成当前范围）

- DockerExecutor 参数数组启动、固定镜像身份、隔离限制、有界输出、超时/取消强制清理。
- 首版工作副本只读挂载，修改继续通过文件工具；执行前后完整清单校验，不接收容器直接改写源码。
- CodingRuntime 接入 run_command / run_tests，pytest 统计与版本化产物，普通命令成功和未收集测试均不能形成通过证据。
- 固定 Python 3.12 镜像摘要及 Linux 测试依赖版本，构建不包含用户代码和密钥。
- 单元测试累计 154 通过、1 跳过；6 项真实 Docker 集成测试通过，其中模型决策模拟、文件和测试真实。没有调用真实模型或宣称需求正确率。
- 尚未实现宿主崩溃后的残留清理、可写容器对账、依赖安装、审批、CLI/API；详见 execution.md。

下一模块：审批绑定、原项目 Diff 审阅与应用/回滚，随后服务入口和端到端交付。

## 模块 7：审批与原项目应用（宿主接口已完成）

- 独立审批数据库，绑定任务/工作副本 revision/动作/参数/变更集，带 TTL、拒绝和一次性消费。
- WorkspaceActions 支持批准后的删除与大范围修改，不把批准能力暴露给模型。
- ApplyService 支持生成具体 Diff、应用前检查原项目基线、内容寻址备份、逐文件日志与版本校验回滚。
- 部分失败时尽力恢复本次输出，跳过用户新编辑，保留人工复核标记。
- 新增 16 项临时目录测试；累计 170 通过、1 跳过，Ruff 检查通过。无新增依赖。
- 尚未接入 Controller 等待/恢复与用户身份验证；跨库原子性、自动崩溃恢复和 ACL 边界见 approvals-apply.md。

下一模块：统一 Task Service、CLI/API 入口和审批暂停/恢复，再完成整体集成与评估。

## 模块 8：Task Service / CLI / API（已完成当前范围）

- 统一任务服务：持久化工作区与任务副本、独占进程锁、32 位排队容量和单 worker。
- Typer/Rich CLI 支持运行、事件、状态、Diff、审批、恢复、应用与回滚。
- FastAPI 提供环回地址服务、Bearer token、Host/Origin 检查、严格能力布尔值、请求体限制、分页事件与可续接 SSE。
- Controller 接入 waiting_approval；审批跨服务重启保留。批准/拒绝后以新上下文恢复，保留预算；变更后重新验证。
- 显式中断恢复先验证工作副本；执行任务按 owner/task 标签清理残留 Docker 容器。
- 单元测试累计 184 通过、1 因 Windows symlink 权限跳过；7 项真实 Docker 测试通过，包含服务入口 fail/edit/pass 闭环。Ruff、pip check、两种 CLI help 入口通过。
- 模型决策仍使用模拟 Provider，没有真实模型成功率结论。跨存储事务、澄清输入、前端、幂等提交及完整崩溃自动恢复仍未实现。

运行说明见 [服务与 CLI/API](service-api-cli.md)。本节取代前面各模块历史记录中的“尚未接入 CLI/API、审批恢复、服务锁、残留清理”进度；历史测试数字仅对应当时阶段。

下一步：Phase 5 整体集成与评估集，完善演示、失败场景与交付说明；真实模型联调需配置兼容服务。

## 最终交付更新

Phase 5–8 已完成本地 MVP 范围内的集成、测试、安全审查与基础优化，详见 [交付验收](delivery.md)。新增 ask_user / CLI input / API input；固定样例和实测结果见 [评估](evaluation.md)，安全边界见 [安全审查](security-review.md)。历史章节保留当时状态，不作为当前缺失功能清单。
