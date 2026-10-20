# Docker 执行与测试工具

当前执行链：Controller → CodingRuntime → DockerExecutor → 短生命周期 Linux 容器 → 结果/测试产物 → 版本验证。没有主机执行用户代码的降级路径。

## 构建与配置

```powershell
docker build -t zagugi-python:0.1 docker
$env:ZAGUGI_EXECUTION_IMAGE='zagugi-python:0.1'
# 如果当前终端 PATH 尚未更新：
$env:ZAGUGI_DOCKER_EXECUTABLE='D:\Docker\resources\bin\docker.exe'
```

Dockerfile 固定 Python 3.12 基础镜像摘要，docker/requirements.txt 保存 Linux 环境的精确依赖版本。构建联网下载依赖；任务执行不自动下载镜像，也不联网。每次执行将宿主配置的镜像解析为不可变 image ID，并写入运行产物。

本次最终镜像身份：sha256:ccdc2b5389e9a8e0340eca6345fd7539a6c0ffa5588e05c4b1749cb2b72a9a98。固定依赖重新构建后，6 项真实集成测试再次通过；测试结束后 zagugi.managed 标签下无残留容器。

## 执行接口

- DockerExecutor.run(root, ExecutionRequest)：接收 argv、相对 cwd 和超时，返回退出码、stdout/stderr、耗时、超时/OOM/截断标记及镜像 ID。
- CodingRuntime(workspace, executor, allow_writes=True, allow_execution=True)：宿主显式授权写入与执行，模型无法自行打开权限。
- run_command：在容器中执行参数数组，不能提供 Docker 参数、镜像、网络或挂载路径。命令本身即使是 Shell，也只能在容器内执行。
- run_tests：通过镜像内固定 runner 执行 pytest，生成通过/失败/跳过/错误统计。目标可为工作区内文件或目录，不支持任意 pytest 参数、node ID 和联网依赖安装。

## 当前隔离配置

非 root UID/GID 65534、network=none、只读根文件系统、只读工作副本、drop ALL capabilities、no-new-privileges、CPU/内存/PID 限制、64 MiB 临时 tmpfs。不给容器传模型密钥，不挂载状态库、原项目、Docker Socket 或宿主用户目录。关闭 Docker 日志落盘，输出由宿主有界捕获。

首版比架构中的可写挂载更保守：代码修改全部走文件工具，执行时 /workspace 只读。需要临时写入的代码应使用 /tmp；要求在项目内生成文件的测试目前不兼容。未来可写执行必须先实现完整扫描、审批与对账，不能仅去掉 readonly。

执行期间持有独立工作区文件锁，执行前后扫描所有文件并比较登记哈希。发现新文件、保护路径、链接、删除或内容漂移即拒绝认可结果。外部不遵守锁的进程仍可产生竞态；前后哈希不是对恶意宿主并发攻击的完整防护。

## 验证证据

测试报告写入工作副本之外的 metadata/runs/<id>.json，包含镜像、命令、退出码、统计、当前 revision 和文件清单。只有 run_tests 可以形成验证证据；普通命令退出 0 不会被当作测试通过。

通过条件：容器与 pytest 退出码均为 0，至少一项 passed，没有失败或错误，没有超时/OOM/输出截断，文件清单保持一致。无测试、仅跳过或无法解析报告均不算通过。

最终验证重新读取产物、核对 revision 和实际文件清单。它证明选定测试通过，不证明所有用户需求正确；报告中明确保留该范围。项目测试本身也是用户代码，能够影响同进程 pytest 或伪造输出，因此不能将该机制当作防恶意评测作弊的独立裁判。后续 Benchmark 必须使用 Agent 不可修改的独立验收用例。

runner 禁用自动第三方 pytest 插件加载和项目 pytest 配置，避免工作区配置隐式改变测试策略；conftest 和测试代码仍在容器内执行。实际项目若依赖额外插件/配置，需要后续受控配置能力。

## 超时与清理

超时会终止 Docker CLI，随后强制删除具名容器；取消等待清理结束后传播。容器创建失败也尝试清理，并确认不存在。stdout/stderr 共享大小预算；超时结果不保留部分输出。

Docker 控制操作单次最多 20 秒；命令超时限制附着执行阶段，总任务预算由 Controller 管理。异常时清理会占用额外时间。宿主崩溃、Docker daemon 失联或强制终止进程仍可能留下容器；启动时按标签恢复/清理尚未实现，不能声称所有崩溃情形都已覆盖。

## 真实测试

```powershell
$env:ZAGUGI_DOCKER_TESTS='1'
$env:ZAGUGI_DOCKER_EXECUTABLE='D:\Docker\resources\bin\docker.exe'
.\.venv\Scripts\python.exe -m pytest tests/integration/test_docker.py -v -W error
```

Docker 测试默认跳过，以免普通单元测试隐式启动容器；显式启用后，镜像缺失/引擎不可用会失败，不伪装成功。

已验证：真实 Bug 复现、局部修复、pytest 回归通过、Controller 完整模拟决策闭环、非 root、断网、只读挂载、超时、输出上限、取消清理和无测试拒绝。模型由 ScriptedProvider 提供，文件和容器执行均真实；尚未调用真实 LLM。

暂无：安装依赖工具、网络批准、原项目应用、API/CLI、进程重启残留清理和完整独立 Benchmark。纯解释任务的最终验收适配器也尚未实现。


## 模块 8 更新

服务锁、CLI/API、审批等待与恢复现已接入；显式恢复执行任务时会按任务标签清理残留容器。本文中尚未接入的表述属于对应模块的历史边界，当前入口与限制以 [服务与 CLI/API](service-api-cli.md) 为准。

