# AutoSign

在自己的电脑或 NAS 上管理多个站点的签到。打开网页就能登录账号、设置每日计划、查看签到记录，还可以用 Bark 接收异常提醒和每日简报。

**1.0.0 正在准备发布。** 目前可以[从源码运行](docs/development.md)。[已发布的 v0.18.3](https://github.com/Adrenaline036/AutoSign/releases/tag/v0.18.3) 使用旧数据格式。1.0.0 的镜像和部署包尚未开放下载。

> **管理页面没有管理员密码。** 能连上服务的设备可能操作所有账号。请仅供可信设备使用，勿转发到公网。升级前请先看[数据兼容与回退](docs/install.md#升级与回退)。

| 我想做什么 | 入口 | 所需环境 |
| --- | --- | --- |
| 安装到能访问 GHCR 的主机 | [在线部署](docs/install.md#在线部署)，发布后首选 Online 包 | Linux amd64、Docker、Compose v2 |
| 给不方便拉取镜像的 NAS 安装 | [离线安装](docs/install.md#离线安装)，NAS 包自带镜像 | 同上，签到时仍需访问目标站点 |
| 运行源码、测试或增加站点 | [开发环境](docs/development.md) · [架构](docs/architecture.md) · [插件示例](docs/plugins.md) | Python 3.11、Chromium，前端无需编译 |

## 日常使用

![桌面总览，四个演示账号中三个今天已签到](docs/images/overview-1440.png)

1. 在「今日总览」添加账号。支持百度贴吧、百合会、ACGRip、科研通。
2. 点「去登录」，在工作区完成站点要求的登录与验证。等待页面跳回站点，再点「完成并保存」。
3. 在「编辑」里设置时间、时区、随机延迟和重试。需要临时执行时点「立即签到」。
4. 打开「签到记录」查看结果及尝试轨迹。遇到「结果不确定」时先到站点核实，避免重复提交。

只使用自己有权操作的账号，并遵守各站点规则。站点调整页面或要求人工验证时，任务可能暂停或失败。科研通固定直连。贴吧会按顺序处理关注的吧，记录中只展示统计。

## 界面预览

截图来自实际运行的程序，全部使用合成数据。登录工作区中展示的是离线示例站点。点击图片可查看原尺寸。

| 页面 | 桌面 | 手机 |
| --- | --- | --- |
| 今日总览 | [桌面大图](docs/images/overview-1440.png) | [手机大图](docs/images/overview-390.png) |
| 登录工作区 | [桌面大图](docs/images/login-1440.png) | [手机大图](docs/images/login-390.png) |
| 签到记录 | [桌面大图](docs/images/history-1440.png) | [手机大图](docs/images/history-390.png) |

<p>
  <img width="30%" src="docs/images/overview-390.png" alt="手机上的账号与计划">
  <img width="30%" src="docs/images/login-390.png" alt="手机上的登录工作区">
  <img width="30%" src="docs/images/history-390.png" alt="手机上的签到记录">
</p>

## 帮助与参与

- [安装、网络配置、备份和故障排查](docs/install.md) · [版本变化](CHANGELOG.md)
- [贡献指南](CONTRIBUTING.md) · [普通问题](https://github.com/Adrenaline036/AutoSign/issues) · [安全问题](SECURITY.md)
- [MIT 许可证](LICENSE) · [第三方声明](THIRD_PARTY_NOTICES.md) · [发布检查清单](docs/release.md)
