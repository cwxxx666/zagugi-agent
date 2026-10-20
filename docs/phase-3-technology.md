# zagugi Agent — Phase 3 技术选型与环境核查

日期：2026-09-23。状态：技术方案确定；尚未安装依赖、实现功能或验证真实模型/容器。

后续环境更新：同日已按用户授权安装 Docker Desktop 和 WSL 到 D 盘，用户重启后已通过真实 hello-world 容器验证，并确认虚拟磁盘与交换文件位于 D 盘；详见 [environment-setup.md](environment-setup.md)。以下环境表保留本阶段开始时的核查快照。

依据：agent.txt、Phase 1 用户确认及 docs/phase-2-architecture.md。继承 Python、本地单用户、CLI + API、单 Agent、Docker 隔离、工作副本修改和 SQLite 的既有决策。

## 1. 本机核查结果

| 项目 | 实际结果 | 对项目的影响 |
|---|---|---|
| 系统 | Windows 11，build 26200 | 开发需覆盖 Windows 路径和进程行为 |
| Python | 3.13.5，D:\Anaconda\python.exe | 可作为创建项目独立 venv 的解释器 |
| Python Launcher / uv | 当前 PATH 中未找到 | 不依赖这两个工具启动开发 |
| Git | 2.54.0.windows.1 | 可以用于后续版本管理 |
| Docker | PATH 未找到；标准安装路径未发现程序 | 不能进行真实容器执行验证 |
| WSL | wsl.exe 存在，--status 返回 50，输出提示未安装 | WSL2 执行环境未就绪 |
| SQLite | Python sqlite3 链接版本 3.45.3 | 支持本地状态存储 |
| FastAPI / Uvicorn / Ruff | 当前解释器未安装 | 需要在项目虚拟环境安装 |
| Pydantic / HTTPX / pytest | 2.10.3 / 0.28.1 / 8.3.4 | 已存在于 Anaconda；不以全局包作为项目依赖 |

本次只进行了命令定位、版本和包元数据检查，没有读取 API Key，没有安装或修改系统组件。Docker 的非标准安装目录未作全盘搜索，不能据此断言机器上绝无安装。

## 2. 技术决策

| 领域 | 选择 | 原因与替代方案边界 |
|---|---|---|
| Python | 3.12 为基线，支持 >=3.12,<3.14 | 保持 Phase 1 目标，同时利用本机 3.13；CI 验证两者 |
| 包与构建 | pyproject.toml + setuptools；venv + pip | 降低 Windows 开发启动门槛；暂不要求 uv/Poetry |
| Agent | 原生单 Agent、显式状态机和工具注册表 | 当前流程不需要引入 LangChain/LangGraph 的额外抽象 |
| 类型校验 | Pydantic v2 + pydantic-settings | 工具、状态、配置、API 使用明确 Schema |
| Provider | 自有 LLMProvider 接口 + HTTPX 适配器 | 不把内部状态和工具模型绑定到某厂商 SDK |
| 首个服务协议 | 支持原生工具调用的 OpenAI-compatible Chat Completions 协议 | 服务商和模型可配置；兼容能力需实际探测，不能假设等价 |
| Backend | FastAPI + Uvicorn 单进程 | 请求处理、状态查询和 SSE；不使用多 worker |
| CLI | Typer + Rich | 结构化命令、进度、Diff 和表格输出 |
| 数据库 | 标准库 sqlite3 | 单用户状态与事件足够，不引入 ORM/PostgreSQL |
| 文件锁 | filelock | 跨平台服务运行锁和原项目应用锁 |
| 数据目录 | platformdirs | 数据放入用户应用目录，支持环境变量覆盖 |
| Execution | Docker CLI 适配器，Linux 容器 | 主机仅调用固定 Docker 管理命令；用户代码不在主机执行 |
| Testing | pytest + pytest-asyncio + pytest-cov | 覆盖异步 Provider、工具、状态和集成行为 |
| 质量工具 | Ruff | 统一 lint 与格式化，规则先从基础错误和导入排序开始 |
| 日志 | 标准 logging + JSON 事件封装 | 不增加日志框架；事件和状态共享任务 ID |
| Web UI / 检索 / Multi-Agent | 暂不引入 | 本阶段集中验证编码与修复闭环 |

Provider 适配器先支持非流式模型响应；用户进度使用独立事件流。后续增加模型流式输出不需要改变工具执行契约。解释任务只获得只读工具集。

## 3. 依赖版本策略

以下为开发起始版本范围，不宣称已完成依赖解析，也不声称是最新版本。Phase 4 必须在干净 venv 中解析、运行 pip check 和测试后生成带精确版本的锁定产物；解析冲突以实测修正并记录。

| 依赖 | 初始约束 |
|---|---|
| setuptools（构建） | >=75,<83 |
| fastapi | >=0.115,<1 |
| uvicorn | >=0.34,<1 |
| pydantic | >=2.10,<3 |
| pydantic-settings | >=2.6,<3 |
| httpx | >=0.28,<1 |
| typer | >=0.15,<1 |
| rich | >=13.9,<15 |
| filelock | >=3.17,<4 |
| platformdirs | >=4.3,<5 |
| pytest | >=8.3,<9 |
| pytest-asyncio | >=0.25,<1 |
| pytest-cov | >=6,<7 |
| ruff | >=0.11,<1 |

运行依赖和开发依赖分别维护。直接依赖范围写入 pyproject.toml；锁文件包含传递依赖与精确版本，Windows 开发环境和 Linux 执行镜像分别验证，不能将 Windows 环境的 pip freeze 当作跨平台锁。

首次可运行版本优先用已经通过测试的解析结果固定版本；之后单独更新依赖并重新验证。无需追求最新版本，也不继承 Anaconda 的完整依赖集。

## 4. Provider 配置与错误策略

配置接口：ZAGUGI_LLM_BASE_URL、ZAGUGI_LLM_MODEL、ZAGUGI_LLM_API_KEY。BASE_URL 和 MODEL 不提供一个未经用户选择的收费服务默认值。真实运行缺少配置时返回明确错误；模拟 Provider 仅供测试，不在生产失败时偷偷替换。

所需能力：文本对话、JSON Schema 工具定义、原生工具调用、工具结果回传。每个服务需要最小契约测试确认；usage 可缺失，必须如实标记。支持传回多工具调用，但执行端顺序执行。

不要求服务支持额外的结构化响应模式：规划可以通过受 Schema 校验的控制动作返回。厂商不支持的参数不得盲目发送；未来 Anthropic/Gemini 使用独立适配器，不假设兼容同一 HTTP 协议。

HTTPX 使用明确的 connect/read/write/pool 超时，不自动跨域跟随重定向，防止携带 Authorization 跳转到其他地址。API Key 不记录到日志；非本机服务默认要求 HTTPS。仅用户配置能决定服务地址，文件内容和模型工具不能改配置。

认证/模型不存在等配置错误立即停止。网络超时、429、暂时性 5xx 最多额外重试 2 次；退避有上限，仍受任务活动时间限制。重试前不执行任何尚未完整接收、校验的模型动作。

## 5. 默认限制

| 限制项 | MVP 默认值 |
|---|---|
| 单任务模型轮次 | 20；额外 API 重试另记请求数，但同样消耗时间和费用预算 |
| 工具调用 | 50 |
| 连续无进展修复 | 3 次 |
| 活动任务时间 | 600 秒；等待用户输入不计入 |
| 单命令时间 | 60 秒，且不得超过任务剩余时间 |
| 单次依赖安装 | 最多 180 秒，仍受任务总预算限制 |
| Provider 超时 | connect 10 秒、read 60 秒、write 30 秒、pool 10 秒 |
| 等待批准保留时间 | 24 小时，过期批准不可用 |
| 模型输入上下文 | 适配器配置上限，初始按 24,000 估算 Token 控制 |
| 单次模型输出 | 请求上限 4,096 Token，服务兼容时设置 |
| 已报告 Token 总预算 | 100,000；服务不提供 usage 时使用独立估算并标记 |
| CPU / 内存 / PID | 1 CPU / 512 MiB / 64 |
| 容器临时文件目录 | 64 MiB tmpfs |
| 工作副本初始体积 | 100 MiB，最多 5,000 个文件 |
| 单个文本文件 | 1 MiB；大文件只返回受限预览或明确拒绝 |
| 单次文件读取 | 最多 200 行，同时最多 16 KiB |
| 单次代码搜索 | 最多 100 条结果，同时最多 16 KiB |
| 命令输出 | stdout 与 stderr 合计最多 1 MiB 落盘；模型只接收摘要 |
| 单任务产物软限制 | 200 MiB |
| 大范围修改确认 | 累计涉及超过 10 个文件或新增/删除合计超过 500 行 |
| 删除 / 安装 / 联网 | 每次绑定具体动作批准 |

Token 估算不是精确计费；使用保守估算、请求输出上限、字符上限和调用次数共同控制。若服务未报告用量，不能展示为实际消费。

修改阈值按相对基线的最终变更集和累计改写量双重统计，格式化也计入。工作副本中的大量生成同样应形成批量预览；批准某批文件不等于批准后续任意写入。

容器执行可能直接写入工作副本：运行后扫描并隔离异常修改，不能声称文件工具审批可以事前阻止任意用户代码删改工作副本。原项目始终不挂载，应用原项目必须由用户批准具体 Diff。

文件体积检查与磁盘软限制无法完全阻止恶意程序瞬间写满宿主磁盘；MVP 不面向公网恶意多租户。未来需要具备强磁盘配额的执行存储，而不是把软检查包装成完整 Sandbox。

## 6. Docker 与 Python 执行镜像

选择 python:3.12-slim-bookworm 作为初始基础镜像系列。Phase 4 构建前解析并记录实际 digest，再固定测试过的基础镜像和测试工具依赖；当前不虚构 digest。

项目维护 zagugi-python 执行镜像，内置 pytest 和 Ruff，避免每次任务联网安装基础工具。镜像构建属于部署步骤，Agent 不能指定任意镜像或自行构建 Dockerfile。

每条命令使用短生命周期容器，工作目录 /workspace，非 root UID，默认断网、只读根文件系统、cap-drop ALL、no-new-privileges、CPU/内存/PID 限制。提供必要的 /tmp tmpfs；不挂载宿主 home、源码原项目、状态库和模型凭据。

用户依赖采用任务独立目录：批准安装时由受限联网容器写入，后续执行只读挂载并通过固定 Python 路径加载。包内构建脚本仍视为不可信代码。依赖目录、工作目录与 Agent 状态目录严格分离。

Windows 使用 Docker Desktop 的 WSL2 Linux 容器后端；安装和启用系统组件可能需要管理员权限或重启，不在当前设计阶段自动执行。Docker 缺失时提供环境诊断，代码执行任务明确 blocked；单元测试可使用假 Executor 验证调度，不能当成真实隔离验证。

## 7. SQLite、锁和恢复

- 标准 sqlite3 连接按操作建立，不跨线程共享连接。
- 启用 foreign_keys、WAL 和 busy_timeout=5000；数据库必须位于本机磁盘，不放在同步盘/网络共享。
- 事务保持短小，不在数据库事务中等待模型、容器或用户。
- 使用 PRAGMA user_version 和顺序编号 SQL 迁移。迁移前备份，成功后更新版本；遇到更高未知版本拒绝写入。
- filelock 管理服务运行锁、工作区锁和原项目应用锁；锁路径使用规范化工作区身份哈希，防止不同路径别名绕过。
- 服务崩溃后 OS 释放锁；重启将未完成任务标记 interrupted，检查已有日志、容器和文件版本，再等待显式恢复。
- 多文件应用采用日志和备份；不会把逐文件原子替换宣称为多文件原子事务。

本机默认数据目录由 platformdirs 获取，独立于代码工作副本；测试使用临时目录。日志和数据库不保存密钥、不保存私有思维链；产物提供显式清理入口，不能自动删除正在运行或等待恢复的任务。

## 8. 测试矩阵与质量门槛

| 测试层 | 环境 | 验证目标 |
|---|---|---|
| 单元 / API 契约 | Windows + Linux；Python 3.12 和 3.13 | 状态、路径、权限、预算、Provider 响应解析、入口一致性 |
| 模拟 Agent 集成 | 无外部网络、ScriptedProvider + FakeExecutor | 确定性验证工具调度和失败恢复；结果标记模拟 |
| 容器集成 | Linux Docker；Windows Docker Desktop 冒烟测试 | 真正运行 Python、pytest、超时、取消、断网和非 root |
| Provider 契约 | 用户配置的真实服务 | 工具调用往返、错误处理、usage、超时行为 |
| 端到端 Benchmark | 固定模型配置与镜像 | 生成、Debug、重构、解释和项目任务独立验收 |

质量命令规划：ruff check、ruff format --check、pytest。关键安全和状态分支必须有针对性测试；总体覆盖率不是正确性的替代品。Docker 和模型测试设置独立标记，在缺失环境时显示明确 skip 原因，报告分别列出运行、失败和跳过数量。

CI 默认执行无需密钥的测试，不让外部 PR 获得 Provider 凭据。真实模型评估手动触发、使用独立预算；固定 benchmark 的验收测试不提供给修改代码的 Agent。

## 9. Phase 4 实施顺序

每次实现一个模块并验证其契约，不一次性生成全部项目：

1. 项目骨架、Config、独立 venv、依赖解析及基础质量检查。
2. LLMProvider 抽象、ScriptedProvider、HTTPX 适配器及错误测试。
3. State、SQLite、事件记录和转换测试。
4. Controller 的有界调度基础，再接 Planner 和上下文管理。
5. Workspace / File Tools：路径约束、局部修改、Diff 和快照。
6. Execution Manager / Docker、Terminal 和 Test Tool；依赖关系决定这些模块的接线顺序。
7. 验证门禁和 Debug Loop，打通模拟闭环与真实容器闭环。
8. 审批、应用原项目、取消及恢复机制。
9. FastAPI 和 CLI，复用同一服务。
10. 示例、Benchmark、README；再进入 Phase 5 集成和后续测试、安全审查、优化。

测试随模块建立，Phase 6 再运行完整测试矩阵。Phase 4 中不把缺失 Docker/真实模型的演示标为已完成端到端验证。

## 10. 未完成的外部条件与阶段结论

技术选型已经明确，不需要重新确认既有推荐方案。后续编码可使用本机 Python 3.13 独立 venv；3.12 兼容性必须在目标解释器或 CI 中实际验证。

真实执行前需要 Docker Desktop / WSL2 就绪；真实模型联调前需要用户选择服务地址和模型，并在本机环境变量中配置凭据，不需要把密钥发到聊天中。缺少这些条件时，继续完成不依赖它们的模块与测试。

本轮交付：环境核查记录、技术选择、依赖约束策略、资源配置、持久化与锁方案、测试矩阵和实施顺序。尚未生成依赖锁文件、拉取镜像、安装系统组件或运行项目功能测试。
