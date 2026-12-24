# 参与 AutoSign

请先查阅[开发说明](docs/development.md)和[架构](docs/architecture.md)。站点适配请从[离线插件示例](docs/plugins.md)开始。

## 报告问题

先搜索[现有问题](https://github.com/Adrenaline036/AutoSign/issues)，说明版本、操作系统、架构、部署方式和最小复现步骤。请使用虚构数据。敏感问题请阅读[安全说明](SECURITY.md)。

## 提交改动

1. Fork 仓库，在独立分支聚焦一个问题。复现错误时先用合成页面或本地替身构造用例。
2. 使用 Python 3.11 安装开发依赖。保留浏览器沙箱、同源检查、账号隔离和提交前的防重放标记。
3. 运行相关测试，再执行以下检查。记录实际环境和未验证范围。

```sh
python -m ruff check src tests tools
python -m pytest --tb=short
git diff --check
```

4. 逐项核对差异和新增文件。排除私有配置、浏览器资料、数据库、证据目录和构建缓存。用到第三方材料时附来源、许可和改动说明。
5. 在 PR 中写明问题、行为变化、验证结果与兼容影响。界面改动附脱敏的合成截图。变更有持久化影响时说明恢复方式。

源码检查与容器验收分开进行。请勿在公共工作流中加入真实凭据或触发真实签到。
