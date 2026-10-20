# 本机模型服务

已配置 `https://api.sudocode.chat/v1`，模型 `gpt-5.6-luna`。代理为本机 Clash HTTP 端口 `http://127.0.0.1:7890`；使用时保持 Clash 开启且节点可用。2026-09-23 已实际通过鉴权、原生工具调用和工具结果回传测试，未据此评估代码质量。

地址、模型和代理保存在 `.zagugi/config/model.json`。密钥由 `scripts/set-model-key.ps1` 隐藏输入，Windows DPAPI 加密后保存在 `.zagugi/config/model-key.dpapi`，绑定当前 Windows 用户和电脑；不要把该文件复制当作跨机器密钥配置。目录已被 Git 忽略。

以后通过启动脚本运行，它会只在子进程执行期间设置模型环境变量，随后恢复原环境：

```powershell
.\scripts\zagugi.ps1 --check-model
.\scripts\zagugi.ps1 workspace-add D:/your-python-project
.\scripts\zagugi.ps1 run WORKSPACE_ID '解释项目结构'
.\scripts\zagugi.ps1 run WORKSPACE_ID '修复失败测试并验证' --write --execute
```

该脚本不加载被分析项目的 .env。直接运行 zagugi.exe 不会自动读取这份本机配置。API serve 仍需另行设置 ZAGUGI_API_TOKEN。密钥更新运行 set-model-key.ps1。不要在聊天或日志中粘贴密钥。

通用 Provider 新增可选 ZAGUGI_LLM_PROXY_URL，仅允许带端口、不含凭据的环回 HTTP 代理，不读取系统代理、不关闭 TLS 证书验证。此处 HTTP 指本机代理入口；到远程模型端点的 HTTPS 仍使用 TLS。
