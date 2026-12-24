# 架构与数据流

AutoSign 用一个 Python 进程提供同源网页、HTTP API、登录画面和调度服务。生产启动入口为 `src/autosign/__main__.py`。首次阅读可从以下三条路径入手。

## 打开总览

1. `config.py` 校验目录、监听地址和来源模式。`database.py` 校验数据库、独占锁和主密钥。每个库只运行一个服务实例。
2. `registry.py` 发现内置站点。`app.py` 组装运行时和路由，`security.py` 按白名单提供 `frontend/`，检查 Host、Origin、请求长度和 JSON。
3. `frontend/js/app.js` 通过 `api.js` 请求 `/api/v1/bootstrap`。`accounts.py` 按账号时区计算今日状态。`history.py` 按任务分页，点开详情后再取尝试记录。

## 交互登录

浏览器请求登录会话，`login.py` 管理占位、连接、保存和过期。`login_runtime.py` 和 `login_process.py` 隔离每个会话的显示、浏览器进程、临时目录和调试端口。

前端通过 `novnc.py` 提供的模块连接 WebSocket，`vnc_bridge.py` 双向转发 RFB 数据。只有保存时，`login_capture.py` 才短时连接 CDP，另开验证页。`browser_state.py` 按站点授权范围过滤状态，`crypto.py` 使用 AES-GCM 加密后存库。断线、空态和采集异常不能强存。

## 执行与通知

- `schedules.py` 计算本地计划日期与随机延迟。`runtime.py` 调度任务，手动与定时执行都进入 `executions.py`。同一账号互斥，执行并发上限为四。
- `browser.py` 按 `browser_routing.py` 的分流规则启动浏览器，各任务独立上下文。网络操作期间不持有数据库事务。
- 提交前标记请求可能已发出。只允许明确未发出的瞬时错误进入重试。重启时恢复持久化的等待项，已发而未确认的任务记为结果不确定。成功或已签才尝试更新登录状态。
- `notifications.py` 登记最终异常及每日简报，`bark.py` 负责发送。保留历史和计划去重分别处理，清理历史不会触发重复计划。

## 变更入口

[新增站点](plugins.md) 从 `plugins/` 开始。新增静态资源要同时核对前端引用、生产资源白名单、预览服务、wheel 和镜像输入。改动配置或数据时先设计升级、拒绝启动和恢复测试。接口错误只返回固定类别，不携带原始站点响应。
