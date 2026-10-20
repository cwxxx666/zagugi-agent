# Docker / WSL 安装记录

日期：2026-09-23。用户已授权安装 Docker 与 WSL，并要求尽可能放在 C 盘以外。

最新状态：用户重启后，WSL2、Docker Engine 与真实容器运行验证均已通过。下文“当前验证边界”保留初次安装时的记录，重启后的结果见末节。

## 安装结果

| 项目 | 版本 | 路径 / 状态 |
|---|---|---|
| Docker Desktop | 4.92.0.240144 | D:\Docker |
| Docker CLI | 29.8.0 | D:\Docker\resources\bin\docker.exe；--version 通过 |
| Docker WSL 数据根 | — | D:\DockerData；已核对 install-settings.json |
| WSL 运行时 | 2.7.14.0 | D:\WSL；--version 退出码 0 |
| WSL Linux 内核 | 6.18.33.2-2 | 随 WSL 运行时安装 |
| WSL 服务 | — | 注册路径 D:\WSL\wslservice.exe |
| WSL 交换磁盘 | — | 配置为 D:\WSLData\swap.vhdx；尚未启动生成 |

Docker 安装器来自 desktop.docker.com，Docker Inc Authenticode 签名 Valid。WSL 使用完整的官方 MSI，Microsoft Corporation 签名 Valid。

首次 WSL 默认安装至 C 盘，收到用户路径要求后，通过官方 MSI 的 INSTALLDIR 参数卸载并重新安装至 D:\WSL。卸载和重装退出码均为 0；重装前已确认没有注册的 Linux 发行版；旧路径 C:\Program Files\WSL\wsl.exe 已不存在。没有直接搬动系统文件或用 junction 替换系统目录。

## C 盘仍保留的必要内容

Windows 可选系统组件、Windows Installer 缓存、注册表、快捷方式、少量 Docker 配置和日志仍位于系统盘，不能把“程序及大容量数据在 D 盘”表述为 C 盘零占用。

用户目录中的 .wslconfig 仅保存交换磁盘位置配置。Docker 的 install-settings.json 位于 C:\ProgramData\DockerDesktop，已验证 wslDefaultDataRoot 为 D:\DockerData。

未安装独立 Ubuntu 等发行版，Docker Desktop 不需要用户额外安装 Ubuntu。未来若需独立 Linux 开发环境，必须显式指定 D 盘安装位置，不使用默认 C 盘位置。WSL 后续更新后应重新检查运行时安装位置，不能假设自定义目录永远被更新器保留。

## 当前验证边界

安装程序已报告 Windows 功能启用成功，但需重新启动系统才能生效。没有自动重启，没有启动 Docker 创建虚拟磁盘，也尚未完成容器运行测试。

用户保存工作并重启后：

1. 启动 D:\Docker\Docker Desktop.exe，等待引擎就绪。
2. 检查 docker version 的 Client 与 Server 均可返回。
3. 检查 docker info，确认 Linux / WSL2 后端。
4. 核对实际生成的容器虚拟磁盘位于 D:\DockerData。
5. 运行官方 hello-world 容器验证；首次需从镜像仓库下载镜像。
6. 继续 zagugi Agent 开发及 Python 执行镜像验证。

安装日志及官方安装包保留在 D:\agent\.installers，方便重启后追踪问题。项目尚未加入版本管理；后续 .gitignore 必须排除 .installers，避免提交大型安装包和机器相关日志。

本记录更新了 phase-3-technology.md 中的最初环境快照；技术选型不变，Docker/WSL 已安装，运行环境仍待重启验证。

## 重启后验证结果

- WSL --status 退出码 0，默认版本 2。受限沙箱中出现的 E_ACCESSDENIED 在沙箱外检查时未出现。
- Docker Desktop 已启动；首次初始化期间曾短暂返回服务端 500，初始化结束后再次检查服务端正常。
- Docker Engine 29.8.0、API 1.56；操作系统 linux；内核 6.18.33.2-microsoft-standard-WSL2。
- 实际磁盘为 D:\DockerData\disk\docker_data.vhdx 和 D:\DockerData\main\ext4.vhdx。
- D:\WSLData\swap.vhdx 已实际生成，验证时约 36 MiB。
- 官方 hello-world 镜像拉取成功，容器输出 Hello from Docker!，退出码 0。
- 测试使用 --rm、--network none、--memory 64m、--cpus 1、--pids-limit 32、--read-only、--cap-drop ALL、--security-opt no-new-privileges。镜像拉取由主机 Docker 引擎联网完成，容器执行禁用网络。
- 镜像 digest：sha256:5e23090353324d887c48ad5e5c56d294eab81588df9605b07d1afe895f9cc8f8。
- docker ps -a 返回空，测试容器已自动清理，保留已下载镜像。

上述验证证明本机 Docker/WSL2 基础执行环境可用，不代表 zagugi Agent 项目闭环或全部资源隔离安全测试已经完成。
