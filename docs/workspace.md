# 工作副本与文件工具

当前实现真实本地文件操作，不执行用户代码，也不应用回原项目。

模块 6 更新：已接入独立 Docker 执行器，使用只读工作副本和 execution_manifest 前后扫描；原项目应用仍未实现。详见 execution.md。下文保留文件模块自身的能力边界。

## 基本用法

```python
from pathlib import Path
from zagugi.config import Settings
from zagugi.workspace.manager import Workspace

# 原项目与任务目录不能互相包含；task_dir 必须不存在。
workspace = Workspace.create(
    Path("D:/example-project"), Path("D:/zagugi-data/tasks/example"), Settings()
)
file = workspace.read_file("main.py")
change = workspace.edit_file("main.py", file["hash"], "a - b", "a + b")
print(change["diff"])
workspace.rollback_latest(change["revision"])
```

目录结构：task_dir/code 是代码副本，metadata/state.json 保存基线及变更日志，metadata/blobs 保存按哈希寻址的快照，workspace.lock 提供文件锁。只有 code 可以在后续挂载进容器，metadata 和锁不能挂载。

## 已实现

- 有界复制项目文件，保留字节内容；忽略 .git、虚拟环境、依赖与构建目录，排除已知秘密路径、超大文件和链接。summary.excluded 提供被排除项及原因。
- list_files 返回已登记的文件清单；read_file 返回有界 UTF-8 行范围及哈希；search_code 是有界字面量搜索，不运行正则。
- write_file 只创建新文件；edit_file 必须提供当前哈希和唯一匹配的旧片段。
- 创建/修改保留前后快照、unified diff、revision；无结尾换行的片段有标准标记。
- rollback_latest 仅供宿主调用，要求当前 revision 匹配。回滚产生新的 revision，不覆盖外部修改，也不回滚原项目；连续调用会反转最新操作，不是历史撤销栈。
- 跨实例写操作使用 filelock 串行化；提交前再次检查文件内容。
- 写入前保存 pending.json，随后原子替换文件、更新状态，再清除 pending。若中间崩溃或失败，拒绝继续操作并要求人工/后续恢复模块核对。不是跨文件原子事务。
- FileRuntime 提供严格工具 Schema，与 Controller 接口匹配。默认 allow_writes=False；用户授权的宿主必须显式允许写入，模型分类不能自行获得写权限。
- delete_file 和超阈值修改返回 approval_required，不执行；批准及恢复接口尚未实现。文件工具本身无法完成测试验证，verify 始终返回未满足，避免把修改成功误报为任务完成。

## 安全与当前边界

- 拒绝绝对路径、上级目录、ADS、Windows 设备名、尾随点/空格、符号链接、junction/reparse point 和硬链接；检查根目录祖先及路径组件。
- 文件工具不应与不可信容器/进程同时操作同一个副本。路径检查与实际打开之间仍有竞态，filelock 只能协调遵守锁的宿主操作，不能当作抵御恶意并发文件系统操作的完整隔离。
- 读取或修改的文件如果与登记哈希不符，返回 external_change。list_files 使用登记清单，不主动发现容器生成的文件；容器后扫描和 revision 对账是后续执行模块的前置要求。
- 快照和日志分别有软大小限制，文件数、单文件大小、工作副本体积、累计改写行数均受配置约束。不是操作系统强磁盘配额；被拒绝的操作可能留下未引用快照，清理由后续产物管理处理。
- 复制源不作为事务快照，不保存 ACL/执行权限。复制中超出配额会留下不可用的任务目录，调用方不能将其当作成功的工作副本。
- 原文件可为二进制并原样复制，文本读取/编辑要求 UTF-8。秘密文件规则无法识别任意源码中嵌入的密码，用户仍需检查允许提交给模型的内容。
- 原项目应用、删除批准、历史任意版本回滚、自动处理中断日志、Docker 执行尚未实现。

## 验证

本模块新增 36 项测试：35 项通过，1 项符号链接测试因 Windows 当前权限不足跳过。Windows junction 和硬链接拒绝测试通过，另验证并发冲突、原项目未修改、CRLF 保留、Diff、快照回滚、写入中断、秘密排除、参数和权限检查。

累计 146 项通过、1 项跳过；pytest -W error、Ruff、pip check 通过。当前未完成真实模型 + 文件 + 容器的完整端到端闭环。
