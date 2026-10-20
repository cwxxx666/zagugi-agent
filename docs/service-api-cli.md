# 服务与 CLI/API

## 运行方式

TaskService 统一管理工作区注册、任务副本、SQLite 状态和事件、审批与应用。数据目录包含 registry.json、tasks.db、approvals.db、workcopies 和独占锁。每次提交复制工作区，32 个排队位置，一个执行 worker。数据目录与原项目不可互相包含。

CLI 命令启动并关闭同一服务，因此与 API 不能同时访问同一数据目录；CLI 不是 HTTP 客户端。API 运行时使用 HTTP；离线时使用 CLI。锁竞争立即报错，不抢占。

入口读取 ZAGUGI_ 环境变量，不自动加载 dotenv；嵌入 Python 时可显式传入 `Settings(_env_file=...)`。推荐 `ZAGUGI_DATA_DIR=D:/zagugi-data`。

## CLI

执行 `.venv\Scripts\zagugi.exe --help` 或 `.venv\Scripts\python.exe -m zagugi.cli --help`。

| 命令 | 用途 |
|---|---|
| workspace-add PATH | 注册原项目，返回 workspace ID |
| run WORKSPACE_ID REQUEST | 提交并跟随任务，默认只读 |
| run … --write --execute | 授权副本写入及 Docker 执行 |
| status TASK_ID | 状态、预算、验证与结果 |
| events TASK_ID --after N | 事件页 |
| diff TASK_ID | 闲置任务副本 Diff |
| approval TASK_ID | 待审批具体操作 |
| decide TASK_ID APPROVAL_ID DIGEST --approve | 批准并恢复；省略 --approve 则拒绝 |
| resume TASK_ID | 校验后恢复 interrupted 任务 |
| cancel TASK_ID | 取消任务 |
| input TASK_ID TEXT | 回答澄清并恢复，权限保持不变 |
| apply-preview TASK_ID | 原项目应用预览与审批 |
| apply-preview TASK_ID --rollback-application ID | 某次应用的回滚预览与审批 |
| apply TASK_ID APPROVAL_ID DIGEST | 批准并执行对应应用或回滚 |
| serve --port 8765 | 启动环回 API |

run/decide/resume/input 成功返回 0，其他任务状态返回 2（含等待审批），操作异常返回 1，中断返回 130。审批 ID 与 digest 来自对应预览的 approval.id、approval.digest，旧审批不能复用。回滚检查原项目版本，拒绝覆盖用户新编辑。

## API

必须设置至少 32 字符的随机 token。下例保存在当前 PowerShell 会话，不要打印或提交：

```powershell
$env:ZAGUGI_API_TOKEN = & .\.venv\Scripts\python.exe -c 'import secrets; print(secrets.token_urlsafe(32))'
.\.venv\Scripts\zagugi.exe serve
```

监听 127.0.0.1:8765，单 worker，不信任代理头。全部 HTTP 路径（含 health/OpenAPI）要求 `Authorization: Bearer TOKEN`；Host 只允许 localhost/127.0.0.1；拒绝带 Origin 的请求，不支持浏览器前端跨域。请求体上限 1 MiB，错误不回显原请求。

在持有同一 token 的客户端中：

```powershell
$headers = @{Authorization="Bearer $env:ZAGUGI_API_TOKEN"}
Invoke-RestMethod http://127.0.0.1:8765/health -Headers $headers
```

| 方法与路径 | 请求或用途 |
|---|---|
| GET /health | worker 状态 |
| POST /workspaces | `{"path":"D:/your-project"}` |
| POST /tasks | `{"workspace_id":"UUID","request":"…","allow_writes":false,"allow_execution":false}` |
| GET /tasks | limit / offset 分页 |
| GET /tasks/{id} | 状态 |
| GET /tasks/{id}/events | after / limit，JSON 事件页 |
| GET /tasks/{id}/stream | SSE；Last-Event-ID 或 after 游标 |
| POST /tasks/{id}/cancel | 取消 |
| POST /tasks/{id}/resume | 恢复 interrupted 任务 |
| POST /tasks/{id}/input | `{"answer":"用户回答"}`，回答并重新规划 |
| GET /tasks/{id}/diff | 副本 Diff |
| GET /tasks/{id}/approval | 待审批操作 |
| POST /tasks/{id}/approvals/{approval_id} | `{"digest":"SHA256","approved":true}` |
| POST /tasks/{id}/apply/preview | 应用预览 |
| POST /tasks/{id}/rollback/preview | `{"application_id":"32位ID"}` |
| POST /tasks/{id}/apply | `{"approval_id":"UUID","digest":"SHA256"}`，批准应用/回滚 |
| GET /tasks/{id}/artifacts/{artifact_id} | UUID 对应执行 JSON，可能含用户代码 |

能力开关只接受 JSON 布尔值。SSE 在终态、等待或中断且事件发送完毕时结束；恢复后用游标重连。

## 恢复与限制

启动将未完成活跃任务标为 interrupted，不自动重放；waiting_approval 保留供后续 CLI/API 审批。显式 resume 校验副本清单与 revision；允许执行时，先按数据目录身份和 task ID 标签清理该任务残留容器。移动数据目录后标签可能不匹配。

恢复使用新的模型上下文，保留请求、计划、预算、当前修改及审批结论，不重放原工具记录。批准操作后清除旧验证证据，重新验证。拒绝结论进入模型上下文，目前没有跨轮次硬性重复提案去重。

注册表、任务库、审批库、文件不构成跨库事务。审批消费后失败不自动重试；pending 日志、文件状态不一致或应用失败需人工复核。提交无幂等键；超时后先查任务列表，不盲目重发。

本机单用户服务，无多用户身份体系。同步复制和部分数据库操作会影响 API 响应；支持 ask_user 与 /input，等待输入跨重启保留；尚无网页前端、远程部署支持或真实模型质量承诺。

应用/回滚结果的 `id` 是 application ID，可传给 `apply-preview --rollback-application`。
