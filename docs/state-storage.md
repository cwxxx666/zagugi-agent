# 任务状态与 SQLite 存储

当前模块提供 TaskState、TaskEvent、集中式状态转换表与 SQLiteStore；不启动 Agent worker，不执行或重放工具。

## 使用

```python
from pathlib import Path
from uuid import uuid4
from zagugi.storage.sqlite import SQLiteStore

store = SQLiteStore(Path("D:/zagugi-data/tasks.db"))
store.initialize()
task = store.create("解释当前项目", workspace_id=uuid4())
task = store.update(
    task.id,
    expected_version=task.version,
    changes={"status": "planning"},
    event_type="task.status",
    summary="正在规划任务",
)
events = store.events(task.id, after=0, limit=100)
```

示例工作区 UUID 仅展示存储接口；真实工作区登记由后续服务层实现。数据库建议放在本机磁盘，不能放在待分析项目或容器挂载目录。

## 保证与限制

- 状态快照和对应事件在同一事务提交。事件序号从 1 开始，按任务递增；after 游标是排他边界。
- 每次 update 必须提供 expected_version。过期写入返回 VersionConflict，调用方应重新读取并重新判断，不盲目覆盖。
- 任务身份、原始需求、创建时间和版本由存储层管理。终态任务不可修改；blocked/exhausted 需要新建任务，interrupted 可以显式返回 planning。
- 修改代码后，成功状态要求当前 revision 的验证引用；这是状态一致性检查，不是对测试内容真实性的证明。后续 Verification Gate 必须检查真实工具产物，模型不能直接调用存储写入成功状态。
- 累计调用数、运行时间与 Token 不允许倒退；repair_stalls 可因取得进展重置。状态快照限制 1 MiB，长输出应使用产物引用。
- 当前仅建立 tasks 和 events 两张表。工具运行、审批、变更、验证详情表将在对应模块确定契约后通过版本化迁移添加，不创建无法使用的空接口。
- 初始化支持从空数据库建立 schema v1；拒绝未知高版本或已有表的无版本数据库。尚无 v1→v2 迁移；未来迁移必须先备份。
- 每次操作独立连接，foreign_keys 开启、busy_timeout 为 5 秒，新建数据库启用 WAL。API 后续必须在线程池调用同步数据库操作，避免阻塞异步请求。
- recover_interrupted 必须在服务层取得独占运行锁后、worker 启动前调用；锁本身尚未实现。它标记未结束任务为 interrupted、清空待批准/待输入引用，不自动执行工具，不清理容器。容器清理由后续执行管理器负责。
- SQLite 包含用户请求和结果，未进行加密。这里不能保存 API Key，也不能把整个任务 JSON 直接写入公共日志；日志脱敏和数据库访问授权由后续安全/服务层完成。
- 损坏数据库、文件系统异常和磁盘耗尽尚未完成全量故障测试；不宣称该模块已具备完整生产级灾难恢复。

验证：Windows / Python 3.13.5；状态和存储新增 20 项测试，覆盖实际 SQL 事务回滚、并发版本冲突、持久化重读、分页、非法转换、审批失效及有界快照。全项目共 92 项测试通过。


## 模块 8 更新

服务锁、CLI/API、审批等待与恢复现已接入；显式恢复执行任务时会按任务标签清理残留容器。本文中尚未接入的表述属于对应模块的历史边界，当前入口与限制以 [服务与 CLI/API](service-api-cli.md) 为准。

