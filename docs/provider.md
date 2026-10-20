# Provider 模块

统一接口：`LLMProvider.complete(ProviderRequest) -> AssistantTurn`，异步调用；通过 `aclose()` 关闭资源。Provider 只生成文本和结构化工具调用，不执行任何工具。

## 真实适配器调用

配置环境变量 ZAGUGI_LLM_BASE_URL（包含服务要求的 /v1 等前缀）、ZAGUGI_LLM_MODEL，以及服务所需的 ZAGUGI_LLM_API_KEY。示例只展示接口，尚未进行真实服务联调：

```python
import asyncio
from zagugi.config import Settings
from zagugi.llm.base import Message, ProviderRequest
from zagugi.llm.compatible import CompatibleProvider


async def main():
    async with CompatibleProvider(Settings()) as provider:
        turn = await provider.complete(
            ProviderRequest(
                messages=(Message(role="user", content="解释 Python 列表推导式"),),
                timeout_seconds=60.0,
            )
        )
        print(turn.content)


asyncio.run(main())
```

适配器向配置地址追加 `/chat/completions`，使用非流式文本和函数工具调用。当前协议发送 `max_tokens`；要求其他字段或专属 API 的模型需要独立适配，不宣称兼容所有厂商或模型。工具参数定义是 JSON Schema 对象，具体工具参数校验将在 Tool Manager 实现。

ProviderRequest 校验历史工具调用和结果的对应关系；未知工具、重复调用 ID、非法参数 JSON、重复 JSON 键、不完整输出均不转化为可执行动作。后续控制器还必须执行权限和预算校验。

## 边界与错误

- 请求和解压后的响应分别限制 2 MiB；输出按块接收，响应结束后统一解析。
- 总调用超时覆盖 HTTP 请求、重试和退避；调用方应传入任务剩余时间。
- 429、部分临时 5xx 和传输错误有限重试；401/403、其他永久错误和重定向直接失败。
- Retry-After 最多等待 10 秒，超过则返回可重试错误，不提前重发。调用次数保存在 attempts。
- usage 仅表示最终成功响应报告的用量；缺失字段为 None。失败/超时请求可能产生费用，不能将最终 usage 当作包括失败尝试的完整账单。
- 不跟随重定向，不读取环境代理配置；需要代理的网络环境需后续添加明确配置。
- 适配器不记录请求/响应日志；异常不包含响应原文、URL 或 Authorization。上层也不应启用会暴露消息内容的调试日志。
- `asyncio.CancelledError` 原样传播，允许控制器取消任务。

ScriptedProvider 仅用于离线编排测试；结果始终标记 simulated=True，脚本耗尽时报错，绝不自动替代真实 Provider。

当前验证使用 HTTPX MockTransport，不进行外部模型请求。尚未验证具体服务的工具协议、模型质量和真实 Token 消费。Linux / Python 3.12 兼容性仍待实际运行。

## 显式本地代理

设置 `ZAGUGI_LLM_PROXY_URL=http://127.0.0.1:7890` 可使用本机 HTTP 代理。系统代理环境变量仍不自动继承。本机已配置服务的使用方法和验证结果见 [本机模型服务](local-model.md)。
