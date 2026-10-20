# 评估与演示

固定样例位于 `benchmark/cases.json`，覆盖生成、Debug、重构、解释和多文件项目。样例中的 changes 是模拟脚本参考答案，oracle 是独立验收测试。整个文件是可信的开发者配置，不能当成待分析仓库的指令自动加载。

## 一键演示

项目虚拟环境和 Docker 镜像安装完成后，在 PowerShell 执行：

```powershell
.\scripts\run-demo.ps1
```

默认使用 ScriptedProvider，不访问模型服务。脚本自动选择本机 D 盘 Docker 路径（其他机器回退 PATH），每次在 `.zagugi/demo-随机ID` 新建结果目录，不覆盖旧报告。源码原件、副本、SQLite 事件、容器产物和 report.json 都保留在该目录。

跨平台入口：

```shell
python -m zagugi.evaluation --suite benchmark/cases.json --output .zagugi/my-run
```

需要设置 `ZAGUGI_EXECUTION_IMAGE=zagugi-python:0.1`，Docker CLI 可由 `ZAGUGI_DOCKER_EXECUTABLE` 指定。输出目录必须不存在。

## 真实模型

配置 README 中的模型地址、模型名和密钥后，显式使用 `--live`，或 PowerShell `scripts/run-demo.ps1 -Live`。这会将样例请求和工具读取内容发送给已配置服务并消耗 Token。没有自动回退到模拟模型。changes/oracle 不放进模型可读工作副本；不过这些是公开、微型样例，不能作为防训练污染的隐藏评测。

本次交付没有配置真实服务，未运行 live 评测。对于等待输入/审批的模型任务，批量评测不会自动批准，按未完成记分，保留任务供检查。

## 验收与指标

任务结束后，在另一个目录复制候选代码，加入固定 oracle，在真实 Docker 中只运行该 oracle；模型修改的可见测试不作为独立正确率证据。另做 Python AST 语法检查，不声称静态类型或所有依赖均正确。Python 项目代码仍能影响其进程内 pytest 行为，这不是对抗恶意参赛者的可信评测平台。

| 指标 | 定义与限制 |
|---|---|
| integration_passed / total | 状态成功、原项目未改、代码样例语法及独立测试通过；Debug 还要求失败恢复 |
| acceptance.tests | 独立 pytest 的 passed/failed/errors/skipped；测试通过率可从此计算 |
| syntax_passed | AST 解析所有候选 Python 文件成功，非类型检查 |
| failure_recovered | Debug 可见测试曾失败，之后独立 oracle 通过 |
| usage.model_rounds/tool_calls | 控制器调用次数，包括计划/澄清工具 |
| usage.reported_tokens | 服务报告的实际值；未提供则 null |
| usage.estimated_tokens | 保守 UTF-8 字节代理，只用于预算，不是计费 Token |
| usage.active_seconds | Agent 活跃时长，不包括用户等待 |
| wall_seconds | 单样例运行及独立验收总时长 |
| requirement_understanding / explanation_correctness / tool_call_accuracy | 自动化尚无可靠评分，保留 null，需人工审阅 |

2026-09-23：5/5 模拟集成样例通过；四个代码样例共 10 项独立验收测试通过；Debug 失败恢复成立，5 个原项目均未改动。另有负向回归证明“固定返回可见测试答案”的错误实现会被 oracle 拒绝。摘要见 `docs/evaluation-result.json`。这组结果验证框架接线，不代表真实模型质量。
