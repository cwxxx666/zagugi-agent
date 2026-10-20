# 0.1.0 交付与验收

2026-09-23。本次完成的是 Phase 2 已确认的 **Python 优先、本机单用户、CLI + FastAPI、Docker 隔离** MVP；不是原始愿景中的所有语言/云平台/网页前端。

## 阶段验收

| 阶段 | 交付与证据 |
|---|---|
| Phase 1–3 | 需求、架构、技术选型，保留历史文档 |
| Phase 4 | config、Provider、状态、Controller、文件工具、Docker、审批应用、CLI/API |
| Phase 5 | 五类固定样例，真实文件/Docker/独立 oracle，澄清等待与恢复，API 审批→应用→回滚 |
| Phase 6 | 190 单元测试通过，1 项 Windows symlink 权限跳过；8 项真实 Docker 测试通过；5/5 样例、10 项独立验收测试通过 |
| Phase 7 | 静态安全审查与越权/路径/鉴权/容器/预算回归，详见 security-review.md |
| Phase 8 | 上下文增量预算优化、预算与搜索界限、事件与执行产物、可重复评估报告 |

另验证：Ruff lint/format、pip check、CLI 两种入口、真实 CLI/Uvicorn 环回服务的 200/401 鉴权。GitHub Actions 已配置 Windows/Linux、Python 3.12/3.13 和 Docker 作业；未推送或声称远程 CI 已运行。本地只验证 Windows / Python 3.13.5，执行镜像 Python 3.12。

## 立即使用

1. README 中完成环境变量和虚拟环境配置。
2. 无模型密钥可先运行 `scripts/run-demo.ps1`，结果保留在 D 盘项目的 `.zagugi/demo-*`。
3. 真正处理自己的项目需配置兼容模型地址、模型名及服务要求的密钥，再 workspace-add / run。
4. 需要写入/执行时显式加 --write / --execute；审批、原项目应用和回滚按具体 Diff 操作。
5. API 与独立 CLI 共享独占锁，API 运行时用 HTTP 交互。

## 交付文件

- README.md：安装、环境变量、CLI/API、架构、安全与限制。
- src/zagugi：可运行模块；tests：自动回归；docker：隔离执行镜像。
- benchmark/cases.json：固定样例及独立验收。
- scripts/run-demo.ps1：无密钥或显式 Live 的一键入口。
- docs/evaluation-result.json：最近五类样例结果。
- docs/context-performance.json：上下文合成计时原始数据。
- .github/workflows/tests.yml：跨平台 CI 配置。
- .zagugi/release：本机构建的 wheel 和源码 zip；不含密钥、虚拟环境、安装器或任务工作副本。

源码包包含 docs/docker/benchmark/tests/scripts；wheel 用于安装 Python CLI/API，独立演示还需源码包中的 benchmark 与镜像构建文件。

## 未冒充完成的外部验证与范围

真实 Provider 尚未配置，未产生真实模型评分或计费 Token。`--live` 已接线并拒绝缺少配置时运行；该联调与人工需求理解/解释准确度评分仍需实际模型服务。安全审查不是实时 CVE 扫描或对抗内核逃逸认证。

自动依赖安装、联网执行、其他语言镜像、网页 UI、多用户、Git 克隆、跨库存储原子恢复、全局磁盘配额不在此次可交付能力中。默认禁止能力不会由自然语言回答自动开启。失败、等待审批/输入或预算耗尽会明确保留状态，不会被包装成任务成功。

单元测试语句覆盖率：85.81%（1917/2234）；不含另行运行的真实 Docker/演示覆盖率，不是安全完整性指标。
