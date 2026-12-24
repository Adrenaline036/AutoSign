# 添加签到站点

插件是会在服务进程内执行的受信 Python 代码。先在仓库外的空目录验证规则，再把经过审查的实现放到 `src/autosign/plugins/`。启动时自动发现单个 `.py` 文件，文件名应为合法标识符，下划线开头的文件留给辅助代码。

## 一个离线示例

在已安装开发依赖的环境中，将下段保存为 `demo_plugin.py`。它仅用于本地学习，不接入内置站点。`example.invalid` 不会被访问。

```python
from autosign.executions import Outcome

META = dict(id="example", name="示例社区", domain="example.invalid",
            login_url="https://example.invalid/login", force_direct=False)


async def verify(site):
    return await site.goto("/profile") == 200 and await site.has("[data-member]")


async def execute(site):
    if not await verify(site):
        return Outcome("needs_action")
    status, data, _ = await site.payload("/check-in", submit=True, form={})
    if status == 200 and data == {"checked": True}:
        return Outcome("success")
    return Outcome("uncertain")
```

在同一目录保存 `test_demo.py`，执行 `python -m pytest -q test_demo.py`。

```python
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import demo_plugin
from autosign.registry import validate


def test_example():
    plugin = validate(demo_plugin)
    site = SimpleNamespace(goto=AsyncMock(return_value=200),
                           has=AsyncMock(return_value=False),
                           payload=AsyncMock(return_value=(200, {"checked": True}, "")))
    assert asyncio.run(plugin.execute(site)).status == "needs_action"
    site.payload.assert_not_awaited()
    site.has.return_value = True
    assert asyncio.run(plugin.execute(site)).status == "success"
    site.payload.assert_awaited_once_with("/check-in", submit=True, form={})
```

## 接入规则

- 使用唯一小写 `id`。登录地址必须是 HTTPS，主机为站点域或 `login_hosts` 明确列出的登录域。特殊查询参数、固定回跳和状态检查遵循 [registry.py](../src/autosign/registry.py)。`force_direct=True` 会强制直连。
- `verify(site)` 只读并返回布尔值。用可靠身份标志，区分失效、挑战和临时网络错误。验证码由用户处理。不要拿有副作用的请求验证登录。
- `execute(site)` 返回 `Outcome`。示例中 `payload(..., submit=True)` 会先调用 `before_send()`。自行用页面点击或跳转触发提交时，必须在第一次有副作用的操作前同步调用 `site.before_send()`。HTTP GET 也可能产生副作用。
- 结果使用 `success`、`already_signed`、`needs_action`、`failed`、`uncertain`。响应丢失或证据矛盾时保留不确定，禁止重放。只在明确未发出的瞬时故障上使用 `retryable=True`。
- 禁止写入原文、Cookie、令牌和用户资料。测试要覆盖已签、登录失效、频率限制、网络中断和未知响应。正式新增站点时同步更新站点发现断言、镜像白名单及数量、文档和对应离线测试。

完整链路见[架构说明](architecture.md)，提交前执行[本地回归](development.md#验证)。
