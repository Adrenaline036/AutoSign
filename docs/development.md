# 从源码运行

使用 Python 3.11 和 Git。前端是原生 HTML、CSS 和 JavaScript，直接随服务提供。启动管理页面不需要 Docker、Node 构建工具或站点账号。完整交互登录需要 Linux 图形运行环境，推荐用[容器](install.md)。

## 取得代码

```sh
git clone https://github.com/Adrenaline036/AutoSign.git
cd AutoSign
git rev-parse HEAD
```

1.0.0 尚未发布。开发时记下完整提交号，复现已发布版本时选择同版源码和文档。待 `v1.0.0` 正式发布后，可从该标签下载 Source code 并在解压目录操作，或在新克隆中执行 `git switch --detach v1.0.0`。源码归档不含 Docker 镜像。

## 安装

在全新目录中建立虚拟环境。不要覆盖已有环境。安装过程需访问 Python 包源和浏览器下载源。

**Linux**

```sh
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"
python -m playwright install chromium
```

新主机可能缺少浏览器系统库。经机器管理员同意后，可用 `python -m playwright install --with-deps chromium` 安装。请用普通用户运行测试。原生浏览器用例默认直接启动 Playwright 缓存的完整 Chromium。部分系统对不同安装路径有不同的沙箱策略。

**Windows PowerShell**

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m playwright install chromium
```

如果不方便激活环境，把后续命令的 `python` 换成 `.\.venv\Scripts\python.exe`。原生登录测试默认使用 Program Files 下的 Google Chrome。可将 `CHROME_BIN` 显式设为受信任的 Chrome 可执行文件绝对路径，路径无效会失败。其余页面测试仍需要 Playwright 的浏览器。

## 启动与检查

下例从仓库根目录运行。用全新空目录保存独立库，避免旧库所在目录、符号链接、项目的 `data` 目录和已有服务端口。新库不要设置 `AUTOSIGN_MASTER_KEY`，自动密钥和库需要一起保留。

```sh
python -m pip check
python -c "from pathlib import Path; Path('local/demo-db').mkdir(parents=True)"
python -m autosign --directory "$PWD/local/demo-db" --database demo.sqlite --port 18080
```

在 PowerShell 中最后一条命令建议使用以下形式，确保传入规范的绝对路径。

```powershell
python -m autosign --directory (Resolve-Path -LiteralPath .\local\demo-db).Path --database demo.sqlite --port 18080
```

在另一终端检查 `http://127.0.0.1:18080/healthz` 和首页。应看到 `ok` 为真、版本 AutoSign 1.0.0、四个内置站点、新库无账号。浏览器使用 `127.0.0.1` 而非 `localhost`。用 Ctrl+C 正常退出，再次启动时复用同一库，跳过建目录步骤。

没有 Xvnc、合规 noVNC 目录或 Linux 登录运行时时，工作区可能返回 503。管理页面、账号配置和合成测试仍可用。不要在开发环境登录真实账号。

## 验证

在源码根执行。测试使用回环 HTTPS、一次性测试证书和独立的浏览器目录，测试资料保存在被忽略的 `local/` 中。请勿公开这些文件。

```sh
python -m pytest --tb=short -s tests/next/test_login_capture.py::test_real_cdp_twice
python -m ruff check src tests tools
python -m pytest --tb=short
```

- `tests/next/` 覆盖接口、存储、安全、调度、站点、登录和发行契约。`tests/test_ui_preview_*.py` 会用到 `tools/`。源码分发需保留这些目录。
- CI 运行于 Ubuntu 26.04。登录测试直接启动带沙箱的完整浏览器，以原页面存活、两次读取、HttpOnly Cookie、两类网页存储和进程回收为准。
- Linux 对照程序在同一运行器用相同参数和独立目录启动缓存版与系统 Chrome。仅当缓存版提前退出且报告明确沙箱特征、系统版就绪时，才为后续原生测试指定系统版。未知失败保留为失败。探针失败时会尝试只读查询本次进程的内核记录。仅当 `apparmor-userns denied` 匹配该进程的用户命名空间拒绝记录时，才有直接拒绝证据。未匹配或无法读取时仍需排查。
- 本地排查时先检查可执行文件和版本，再看 `spawn`、`early-exit`、`timeout`、退出码或信号、调试端口及页面就绪标记。缺少库时核对浏览器系统依赖。不要关闭沙箱、修改系统策略或公开完整浏览器输出。

## 构建本机开发镜像

需要 Linux amd64 Docker、BuildKit 和访问官方依赖源的网络。进入源码根，先确认目标标签空闲。下例只构建开发镜像。

```sh
docker build --platform linux/amd64 -t autosign:dev .
docker image inspect autosign:dev --format '{{.Id}} {{.Architecture}}'
```

构建读取 `Dockerfile`、`requirements.docker.lock` 和白名单文件，无需私人脚本。仓库根的 `compose.yaml` 使用本机标签并绑定所有 IPv4 接口，运行前先限制网络、隔离卷、核实项目名和镜像标签。请勿在生产部署目录直接试跑。

普通 pytest 不会启动 Docker。独立容器验收工具使用 Docker Desktop 的 `desktop-linux` 和 Engine `29.8.2`、提交 `8af9fe3`。其他引擎须重新核对 seccomp 与浏览器实测。正式构建及来源检查见[发布检查单](release.md)。
