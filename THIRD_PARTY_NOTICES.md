# 第三方软件声明

AutoSign 自有代码和界面资源按 [MIT](LICENSE) 提供。依赖组件沿用各自的许可。以下清单区分仓库内随附的材料与构建镜像时获取的组件。

## Moby seccomp

[默认策略](deploy/seccomp/default.json) 来自 [moby/profiles 的 seccomp/v0.2.3](https://github.com/moby/profiles/tree/seccomp/v0.2.3)，按 [Apache License 2.0 原文](deploy/seccomp/LICENSE) 分发。版本、上游来源和 SHA-256 见 [sources.json](deploy/seccomp/sources.json)。

[AutoSign 派生策略](deploy/seccomp/check-chroot-pid-user-zygote.json) 由 AutoSign 项目修改。为 Chromium 沙箱增加四条限定参数的 clone / unshare 规则和一条 chroot 规则，保留默认动作、clone3 和其他既有规则。差异生成与核对见 [seccomp_profile.py](tests/next/container/seccomp_profile.py)。策略适用于整个容器，不授予额外容器能力。随部署模板提供时请保留原文、来源与本修改声明。

## Python 依赖

运行时版本见 [锁定清单](requirements.docker.lock)。以下名称按上游包元数据列出。分发时保留对应版本的许可及必要的第三方声明。

| 组件 | 上游许可标识 |
| --- | --- |
| cffi | MIT-0 |
| click、pycparser、uvicorn、websockets | BSD-3-Clause |
| cryptography | Apache-2.0 或 BSD-3-Clause |
| greenlet | MIT 和 PSF-2.0 |
| h11、pyee | MIT |
| playwright、tzdata | Apache-2.0 |
| typing_extensions | PSF-2.0 |

Python 解释器、基础镜像、安装工具、Playwright 随附的驱动及其嵌套依赖需单独核对。保留 wheel 内的 `*.dist-info/licenses`、LICENSE、NOTICE 及第三方清单。开发测试依赖见 [pyproject.toml](pyproject.toml)。

## Linux 镜像

[Dockerfile](Dockerfile) 使用固定摘要的 Python Debian 镜像，并从 Debian 软件源安装浏览器、图形环境、字体及依赖。以下是核对入口，实际组件以最终 Linux amd64 镜像为准。

| 组件 | 需要随版本核实的材料 |
| --- | --- |
| Chromium、chromium-sandbox | 浏览器与内嵌第三方代码的版权、通知、源码和补丁 |
| TigerVNC、Matchbox | GPL 等适用条款、完整对应源码和构建文件 |
| noVNC | 核心、vendor 模块、随附资源及复制到 `/opt/novnc` 的文件，含 MPL 等许可 |
| Noto CJK | 字体许可、版权说明和随包工具 |
| Debian 基础包及共享库 | 二进制与源包对应、架构、版本、版权、再分发条件 |

镜像内可查 `/opt/with-wm.tsv`、`/var/lib/dpkg/status` 和 `/usr/share/doc/<包名>/copyright`，部分目录链接到共享版权文件。通用许可证在 `/usr/share/common-licenses`。检查实际分发文件，包括嵌套包及镜像层中仍可取得的内容。

## 对应源码

1.0.0 镜像尚未正式发布。发布前依照[发布检查清单](docs/release.md)冻结二进制包到源包的映射，保留许可证、上游源、发行版补丁和必要的构建文件。涉及提供源码的组件，须在分发前备妥完整对应版本、校验值和可持续访问的获取入口，并与镜像及离线包的说明同步。未核清的组件暂停分发。

可从 [Debian Sources](https://sources.debian.org/)、[Debian Snapshot](https://snapshot.debian.org/) 查找实际版本。参见 [Debian 的再分发说明](https://www.debian.org/CD/vendors/legal)。通用主页和上游最新版无法替代与具体二进制相匹配的源码。
