# zagugi Agent

本地单用户 Python Coding Agent · Tool Calling · Docker · FastAPI

本页提供通用安装步骤。[中文使用指南](docs/使用指南.md) 保留开发机操作示例，目录和工作区 ID 需要替换为你自己的值。

面向本地 Python 项目的 Coding Agent：理解需求、规划、修改工作副本、在 Docker 中测试，并依据失败结果继续修复。

**交付版本：0.1.0，本地单用户 Python MVP。** CLI、本地鉴权 API、澄清输入、审批暂停/恢复、原项目应用与回滚、固定评估样例已接通。Phase 5–8 的集成、测试、安全审查和基础优化已完成；真实模型质量需要配置 Provider 后另行评估。

## 安装

支持 Python 3.12/3.13；本机验证 Windows / Python 3.13.5。执行代码需要 Docker，解释代码不需要。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[dev]'
```

请先安装并启动 Docker；执行用户代码不会回退到宿主运行。Windows 可使用 Docker Desktop + WSL2。[安装记录](docs/environment-setup.md) 是开发机历史，不是安装路径要求。

## 配置与运行

PowerShell 中设置环境变量；程序不会自动加载 `.env`。模型服务需要支持 Chat Completions 工具调用。替换以下占位值，按服务要求设置 `ZAGUGI_LLM_API_KEY`，不要将真实密钥提交到仓库。

```powershell
$env:ZAGUGI_DATA_DIR='D:/zagugi-data'
$env:ZAGUGI_LLM_BASE_URL='https://YOUR-PROVIDER/v1'
$env:ZAGUGI_LLM_MODEL='YOUR-MODEL'
$env:ZAGUGI_DOCKER_EXECUTABLE='docker' # 或本机 Docker CLI 的绝对路径
$env:ZAGUGI_EXECUTION_IMAGE='zagugi-python:0.1'
.\.venv\Scripts\zagugi.exe workspace-add D:/your-python-project
# 将输出的 id 填到下一行。
.\.venv\Scripts\zagugi.exe run WORKSPACE_ID '解释项目结构'
.\.venv\Scripts\zagugi.exe run WORKSPACE_ID '修复失败测试并验证' --write --execute
```

首次执行前，在仓库根目录显式构建镜像：

```powershell
& $env:ZAGUGI_DOCKER_EXECUTABLE build -t zagugi-python:0.1 docker
```

`--write` 只允许修改工作副本，删除和大范围修改需要审批，原项目应用需另行预览与批准。

```powershell
.\.venv\Scripts\zagugi.exe status TASK_ID
.\.venv\Scripts\zagugi.exe diff TASK_ID
.\.venv\Scripts\zagugi.exe approval TASK_ID
# 审阅输出，用其中 approval.id 和 approval.digest 批准；省略 --approve 则拒绝。
.\.venv\Scripts\zagugi.exe decide TASK_ID APPROVAL_ID DIGEST --approve
.\.venv\Scripts\zagugi.exe apply-preview TASK_ID
# 审阅本次预览，再用其 approval.id 和 approval.digest 应用到原项目。
.\.venv\Scripts\zagugi.exe apply TASK_ID APPROVAL_ID DIGEST
```

[完整 CLI/API、恢复与回滚说明](docs/service-api-cli.md)。同一数据目录只允许一个进程，API 运行期间请通过 HTTP 操作。

## 验证

```powershell
.\.venv\Scripts\python.exe -m pytest tests/unit -W error
.\.venv\Scripts\ruff.exe check src tests
.\.venv\Scripts\ruff.exe format --check src tests
$env:ZAGUGI_DOCKER_TESTS='1'
.\.venv\Scripts\python.exe -m pytest tests/integration/test_docker.py -W error
```

2026-10-20 上传前复验：196 项单元测试通过、1 项因 Windows 符号链接权限跳过（junction 已验证）。此前 8 项真实 Docker 集成测试通过，本次未重跑容器测试。容器为 Python 3.12，不代表宿主代码已在 Linux 全量测试。模型决策使用 ScriptedProvider，不代表真实模型成功率。

## 结构与限制

`src/zagugi` 包含 config、llm、agent、storage、workspace、tools、execution、security、service、api 和 cli；`tests` 保存单元与 Docker 测试；`docker` 保存固定基础镜像和执行依赖。

当前是单用户 MVP：单 worker、有界队列，复制和部分存储会阻塞事件循环。执行容器禁网、非 root、工作副本只读挂载，修改经宿主受限工具完成；不自动安装项目依赖。路径竞态、跨库事务、崩溃后人工复核仍有限制，不宣称可安全运行任意敌对代码。尚无网页前端；已提供五类固定评估和显式 live 模式，但没有真实模型评分。

设计与边界：[Phase 2](docs/phase-2-architecture.md)、[Phase 3](docs/phase-3-technology.md)、[开发记录](docs/phase-4-progress.md)、[Provider](docs/provider.md)、[存储](docs/state-storage.md)、[Controller](docs/controller.md)、[文件工具](docs/workspace.md)、[Docker](docs/execution.md)、[审批应用](docs/approvals-apply.md)。验收记录见 [交付清单](docs/delivery.md)。后续扩展包括更多语言镜像、可审批的依赖安装、真实模型评测、更强隔离和多用户支持。

## 功能与架构

- 代码生成、解释、调试、重构、测试生成：由 Provider 规划并调用工具。
- 复制项目 → 受控编辑 → Docker 执行 → 失败修复 → 当前版本验证。
- `ask_user` 暂停提问，`zagugi input TASK_ID '回答'` 恢复；回答不扩大写入/执行权限。
- 审批绑定具体操作；原项目仅通过审阅后的 apply/rollback 变更。
- 事件、SSE、状态与执行产物可查询；轮次、时间、Token 估算和资源均有上限。

```mermaid
flowchart LR
    U[CLI / API] --> S[Task Service]
    S --> C[Controller / Planner]
    C <--> L[LLM Provider]
    C <--> T[受限文件工具 / Docker]
    T --> V[版本验证]
    V -->|失败修复| C
    C <--> D[(SQLite / 事件 / 产物)]
    U --> A[审批 / Diff / 应用 / 回滚]
    A --> W[原项目]
```

## API 启动

设置至少 32 字符的随机 token，监听仅环回地址：

```powershell
$env:ZAGUGI_API_TOKEN = & .\.venv\Scripts\python.exe -c 'import secrets; print(secrets.token_urlsafe(32))'
.\.venv\Scripts\zagugi.exe serve --port 8765
```

客户端携带 `Authorization: Bearer TOKEN`。POST /workspaces 注册，POST /tasks 提交，GET /tasks/{id} 查询，GET /tasks/{id}/stream 接收 SSE，POST /tasks/{id}/input 回答澄清。完整 JSON 契约见 [API 文档](docs/service-api-cli.md)。同一数据目录的独立 CLI 与 API 互斥。

## 无密钥演示与评估

```powershell
.\scripts\run-demo.ps1
```

五类固定样例使用模拟决策、真实文件和 Docker，输出目录每次新建。最近验证 5/5 通过、10 项独立验收测试通过。配置真实模型后可加 `-Live`，会实际调用服务并消耗 Token。详见 [评估说明](docs/evaluation.md) 与 [结果 JSON](docs/evaluation-result.json)。

## 安全与运维

见 [安全审查](docs/security-review.md) 和 [优化/可观测性](docs/optimization.md)。不要将 API 公开暴露或运行未经评估的敌对项目。任务副本、提示词和日志可能含私有代码；密钥应通过环境变量传入。遇到 pending 写入、版本冲突或审批执行失败时保留现场审阅，不删除标记强行继续。

支持范围是已确认的 Python 优先 MVP。其他语言文本可读写，但其编译/测试镜像未交付。执行禁网，不自动安装依赖，不自动克隆仓库。通过 ZAGUGI_DATA_DIR 设置工作副本与运行产物目录；清理历史数据前应先关闭服务并确认不再需要对应副本/审批记录。

## 开发与版本

当前为 0.1.0 MVP，迭代计划见 [更新记录](CHANGELOG.md)。源码含 AI 辅助开发成果，测试范围与已知限制按实际记录披露。CI 配置已提供，运行状态请查看仓库 Actions，不将本机测试结果等同于跨平台 CI 已通过。
