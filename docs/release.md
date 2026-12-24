# 1.0.0 发布检查清单

当前只准备源码、部署模板和[版本说明](release-notes.md)。以下各项须在相应阶段取得真实证据后勾选。每次只推进已授权的操作。

## 1. 确定目标

- [ ] 确认 GitHub 仓库 `Adrenaline036/AutoSign`、分支、可见性和本次渠道。核对推送与打标签的自动化影响。检查 `v1.0.0`、GHCR 同名标签和附件冲突。
- [ ] 从公开文件清单核对实际差异、暂存区、历史、分支、标签、工作流及既有附件。保留 `tests/` 和 `tools/`。排除开发记录、临时目录、账号、数据库、Cookie、密钥、私有网络配置和本机路径。
- [ ] 复核六张合成截图的像素、元数据和来源。核实安全反馈渠道及页面链接可用性。检查 [MIT](../LICENSE)、[第三方声明](../THIRD_PARTY_NOTICES.md)和全部再分发条件。

## 2. 验证源码

- [ ] 在无私有工具和配置的独立目录，按[开发说明](development.md)安装、运行示例、静态检查、完整回归和空库启动。确认原测试全部保留，排除新增跳过。
- [ ] 推送获准后，核对远端完整 SHA 和同一提交上的 CI。Linux 原生双次采集独立跑三次再跑全量。合并导致提交变化时重新确认。
- [ ] 核对源码、应用自报、Dockerfile、部署模板和文档版本。检查同版源码归档和必要文件。若安装源码依赖未发布的本机材料则停止发布。

## 3. 构建与验收

仅从最终提交的独立干净检出根目录构建。先核对远端和完整 SHA，再运行下面的检查。`RELEASE_COMMIT` 应由已验提交记录提供。不要从测试工具复制出的临时上下文构建正式镜像。

```sh
set -eu
test "$(git remote get-url origin)" = https://github.com/Adrenaline036/AutoSign.git
test "$(git rev-parse HEAD)" = "${RELEASE_COMMIT:?missing approved commit}"
test -z "$(git status --porcelain --untracked-files=all)"
git ls-files --error-unmatch Dockerfile LICENSE requirements.docker.lock
python -m pytest tests/next/container/test_container_contract.py tests/next/test_release.py
```

- [ ] 逐项比对 50 份输入与同一提交的内容和权限，排除忽略文件、软链接和换行转换造成的差异。核对原始基础镜像摘要及工具链。正式构建使用新的隔离标签空间，先排除同名镜像覆盖风险。
- [ ] 使用保留 OCI 索引和证明的 BuildKit / containerd 镜像存储。下面只构建 Linux amd64 一次。若本机加载丢失证明，停止该候选的分发。

```sh
docker buildx build --platform linux/amd64 --provenance=mode=min \
  --build-arg VCS_REF="$RELEASE_COMMIT" \
  --tag ghcr.io/adrenaline036/autosign:1.0.0 --load .
```

- [ ] 核对实际 [BuildKit provenance](https://docs.docker.com/build/metadata/attestations/slsa-provenance/) 和镜像配置。证明须指向批准的仓库和完整提交，OCI 的 source、revision、version 对应一致。逐层核对路径、构建参数、历史、内容及元数据。缺证明、旧提交或私有路径均阻断。
- [ ] 记录平台清单、配置 ID、层内容摘要和基础镜像，导出 Python 和 Debian 实装清单，复核许可证、字体、浏览器内嵌组件及修改声明。为需提供源码的包保存匹配版本、补丁和构建脚本，提供可持续访问、实测可下载的对应源码及校验信息。
- [ ] 隔离容器验证使用已核验镜像 ID、全新卷、非 root、沙箱、最小权限和离线合成站点。记录引擎与内核。现有容器辅助程序限定 desktop-linux 和 29.8.2，普通 CI 的 Docker 版本不能替代独立验收。
- [ ] 验证空库、运行状态、图标、可信名称、同源拒绝、缺组件降级、双会话与断开、保存重读、重启持久化、合成签到与记录、桌面和手机画布。确认不同设备访问范围。
- [ ] 用隔离合成卷演练 0.19.6 升级、重启读回、恢复及回退。验证 0.18.x 旧库、错误密钥和不完整初始化拒绝启动且未被改写。NAS 和真实站点另记结果，未测试的平台明确标注。

## 4. 两个部署包

线上线下须使用同一份已验镜像。获准后执行镜像上传，登记 GHCR 返回的仓库摘要，核对平台清单、层及配置身份。公开前单独核对包与仓库的关联、可见性及匿名拉取安排。

| 外层文件 | 目录内容 |
| --- | --- |
| `AutoSign-1.0.0-linux-amd64-Online.zip` | 共同文件和已固定真实摘要的在线 Compose |
| `AutoSign-1.0.0-linux-amd64-NAS.zip` | 共同文件、离线 Compose、`autosign-1.0.0-linux-amd64.tar` |
| `AutoSign-1.0.0-SHA256SUMS.txt` | 两个最终 ZIP 的 SHA-256，各占一行 |

每个 ZIP 直接以以下文件为根，不嵌套额外项目目录。镜像 TAR 只随 NAS 包分发。

```text
compose.yaml
README.md
IMAGE_ID.txt
LICENSE
THIRD_PARTY_NOTICES.md
deploy/seccomp/LICENSE
deploy/seccomp/default.json
deploy/seccomp/sources.json
deploy/seccomp/check-chroot-pid-user-zygote.json
SHA256SUMS.txt
```

- [ ] 部署说明取自[安装指南](install.md)。制作包内 README 时将仓库相对链接换为同版可访问链接，并补入实测适用范围。更新第三方声明及对应源码位置。附件内引用不得指向开发目录。
- [ ] [在线模板](../compose.online.yaml)须将摘要占位表达式整体替换为已核实的 64 位小写十六进制摘要，保留 `@sha256:`。发布包不得依赖用户设置摘要环境变量。检查解析后的服务无 build 且仅绑定回环地址。
- [ ] [离线模板](../compose.nas.yaml)使用 `pull_policy: never`。导出前确认完整标签指向已验镜像，执行 `docker save -o autosign-1.0.0-linux-amd64.tar ghcr.io/adrenaline036/autosign:1.0.0`。核对 TAR 内的完整标签与 Compose 一致。
- [ ] `IMAGE_ID.txt` 写清源码提交、版本、平台、完整标签、仓库摘要、平台清单摘要、配置 ID、层摘要。NAS 包另列 TAR SHA-256。不同种类的摘要分别核对。
- [ ] 逐包从上述白名单生成内部 `SHA256SUMS.txt`，覆盖除自身外的所有文件。检查归档内路径、权限、重复项、额外文件及校验值。在最终封装完成后执行以下命令。

```sh
sha256sum AutoSign-1.0.0-linux-amd64-Online.zip AutoSign-1.0.0-linux-amd64-NAS.zip > AutoSign-1.0.0-SHA256SUMS.txt
sha256sum -c AutoSign-1.0.0-SHA256SUMS.txt
```

- [ ] 在两个空环境按实际包内说明安装，分别验证无凭据在线拉取、离线导入、健康检查、核心流程、升级和回退。核对相同平台配置 ID、文件系统层及应用版本。

## 5. 发布与回读

- [ ] Git 操作、标签、正式构建、上传、草稿、可见性、发布和部署均已逐项确认。打标前核对提交、自动化和对外可见时间。
- [ ] 版本、目标 SHA、CI、审查与成品验收完整。附件校验、隐私、许可及升级提示无阻断项。
- [ ] 核对标签、同版源码、[发布正文](release-notes.md)、三个附件及真实链接。发布时移除准备期提示，将正文相对链接替换为同版标签下的完整链接，补入实际验证矩阵和已核实的下载地址。
- [ ] 正式发布后从未登录视角回读首页、Latest、下载、反馈与 GHCR。重新校验下载文件，并从实际分发文件验证启动和核心功能。
- [ ] 如发现问题，暂停扩大分发，记录影响、公告及可回退版本。保留现场，使用配套旧镜像、配置、密钥和快照恢复并读回。发布修正使用新版本，保留原标签和原件。
