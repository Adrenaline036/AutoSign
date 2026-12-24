# 安装与维护

本文面向 Linux amd64 的 AutoSign 1.0.0。两个部署包均待发布，以下安装命令供取得正式文件后使用。现在可先按[开发说明](development.md)运行源码。

## 安装前

- 需要 Docker Engine、Compose v2、seccomp 和可用的非特权用户命名空间。请先检查 NAS 的处理器架构和系统能力。仅能导入镜像不能保证浏览器可运行。
- **管理页没有管理员密码。** 两个部署包默认只监听主机的 `127.0.0.1:18080`。从其他设备访问前，先按下文限制网络。仓库根 `compose.yaml` 供自建镜像，沿用全网卡绑定。
- 已有服务请先读[升级与回退](#升级与回退)。新安装前检查项目、端口、标签和卷是否冲突。同名 Compose 项目可能直接接管原有部署。

```sh
uname -m
docker version
docker compose version
docker compose ls
docker volume ls
docker image ls
```

架构应为 `x86_64`。安装前在宿主机确认 18080 没有其他监听。请在新的私有目录操作，只选择一种部署包。下例使用 Linux 的 `sha256sum` 和 `unzip`。

## 在线部署

适合能从 GHCR 拉取镜像的机器。下载 Online 包和同版外层校验清单，先校验选中的 ZIP。校验输出必须是对应文件名和 `OK`。任何一步失败都请停止。

```sh
grep -E '^[0-9a-f]{64}  AutoSign-1[.]0[.]0-linux-amd64-Online[.]zip$' AutoSign-1.0.0-SHA256SUMS.txt | sha256sum -c -
unzip AutoSign-1.0.0-linux-amd64-Online.zip -d autosign-online
cd autosign-online
sha256sum -c SHA256SUMS.txt
docker compose config --quiet
docker compose pull
```

正式包的 `compose.yaml` 会固定 GHCR 的版本和已核验摘要。仓库中的 [在线模板](../compose.online.yaml) 缺省拒绝启动，发布前没有可填的正式摘要。完成下方网络检查再启动。

## 离线安装

下载 NAS 包和同版外层校验清单。将以下命令放在 Docker 所在主机上执行。NAS 管理界面也可以导入 TAR，再用解压目录中的 Compose 创建项目。

```sh
grep -E '^[0-9a-f]{64}  AutoSign-1[.]0[.]0-linux-amd64-NAS[.]zip$' AutoSign-1.0.0-SHA256SUMS.txt | sha256sum -c -
unzip AutoSign-1.0.0-linux-amd64-NAS.zip -d autosign-nas
cd autosign-nas
sha256sum -c SHA256SUMS.txt
docker compose config --quiet
docker image ls ghcr.io/adrenaline036/autosign:1.0.0
```

若已有同名镜像，先核对其 ID 并保留回退副本。确认不会覆盖需要保留的标签后，导入并核对结果与包内 `IMAGE_ID.txt` 一致。

```sh
docker load -i autosign-1.0.0-linux-amd64.tar
docker image inspect ghcr.io/adrenaline036/autosign:1.0.0 --format '{{.Id}} {{.Os}}/{{.Architecture}}'
```

[离线模板](../compose.nas.yaml) 按完整镜像名取用本机镜像，禁用拉取。请保留 `deploy/seccomp/` 的相对路径。离线仅指镜像安装，登录、签到和可选的 Bark 仍需要网络。

## 网络与登录

**先限制访问，再启动。** 其他机器上的 `127.0.0.1` 指向那台机器自己。建议保留回环绑定，在能 SSH 到 NAS 的设备上通过隧道访问。将下例的 `nas-host` 替换为实际 SSH 目标。

```sh
ssh -N -L 127.0.0.1:18080:127.0.0.1:18080 nas-host
```

如需局域网直连，先在主机和组网防火墙中仅允许自己的设备访问，并确认规则对 Docker 发布端口有效。把 Compose 的端口映射改为具体网卡地址，例如 `"192.168.1.20:18080:8000"`，地址须属于宿主机，管理入口随之变为 `http://192.168.1.20:18080/`。可为其他受控接口分别增加映射。用可信和非可信设备分别核验允许与拒绝。直连走 HTTP，跨不可信网络请使用加密隧道。

- 服务按请求中的主机名和来源检查同源，客户端身份由网络边界控制。直连仅接受规范 IPv4 的 127/8、10/8、172.16/12、192.168/16 和 100.64/10 地址，外部端口固定 18080。Tailscale 或 EasyTier 上仍需配置实际可达的监听地址。
- 需要按名称访问时，在服务的 `environment` 中把 `AUTOSIGN_TRUSTED_HOSTS` 设为例如 `"nas-home,nas-home.example.internal"`。短名与完整名分别填写，客户端须能解析。不要填写协议、端口、尾点或通配符。原私网 IP 仍可用。
- 使用反代时，清空可信主机名，显式添加 `PUBLIC_ORIGIN`（如 `https://sign.example.org`，无路径或末尾斜杠）和 `AUTOSIGN_TRUSTED_PROXY`（服务看到的代理 IP）。由代理执行鉴权，覆盖 Host、X-Forwarded-Host、X-Forwarded-Proto，保留浏览器 Origin，支持 WebSocket。限制后端仅允许代理访问。此模式仅接受指定来源。
- 浏览器出站代理可选 `AUTOSIGN_BROWSER_PROXY`，直连域名用 `AUTOSIGN_DIRECT_DOMAINS` 以逗号分隔。交互登录不支持认证代理。科研通固定直连。
- 仅开放应用端口。保留 UID 10001、能力全部移除、no-new-privileges、随包 seccomp 和 Chromium 沙箱。不要把调试或 VNC 端口映射出来。

## 启动与验证

在解压目录运行，确认校验、镜像和访问范围均正确。

```sh
docker compose up -d --no-build --pull never
docker compose ps
curl -fsS http://127.0.0.1:18080/healthz
```

若改绑网卡或反代，请使用配置的来源。健康接口应返回 `{"ok":true}`。打开 [本机首页](http://127.0.0.1:18080/)，确认运行状态为 AutoSign 1.0.0，新库零账号、添加账号时可选择四个站点。

登录页同时最多两个工作区，空闲 15 分钟后过期。点击远端输入框后再粘贴。验证未完成请继续登录，保存为待验证的状态仍需确认。贴吧登录后请等浏览器跳回贴吧再保存。退出时用「放弃返回」结束会话。底层进程遭强制终止时，临时目录可能残留。

### 可选通知

Bark 官方服务地址只填 `https://api.day.app`，设备 Key 单独填写。自建服务须先加入服务端允许列表。启用后，最终异常会即时单独提醒。

简报按设定时区每日结算，等待在途、待重试和已到点的延迟任务结束，跨午夜归原日。第一项计现有账号，第二项计账号和定时都开启的任务。后两项取启用任务各自当日截止前最后结果，成功和已签合计为成功。未到点且无结果的任务不算异常，因此两项相加可能小于启用数。

## 备份与恢复

1. 在原项目目录记下实际项目名、镜像 ID、配置和挂载卷。使用 `docker compose ps -aq autosign` 查容器 ID，再用 `docker inspect --format '{{json .Mounts}}' 容器ID` 查看挂载。妥善保管配置，不要公开检查输出。
2. 用 `docker compose stop` 停止写入，核对容器已停。通过 NAS 或存储系统对整个 `/work` 卷做一致性快照，备份存放在独立受限位置。记录日期、版本及校验值。
3. 默认卷键为 `state0190`，项目名 `autosign-0190`。保留 `db/autosign019.sqlite`、`db/master.key`、`db/.autosign-next.lock` 及其余配套文件，包括可能存在的 `db/autosign019.sqlite-journal`。空库首次启动会生成密钥。主密钥与库同卷，泄露卷也可能泄露凭据。旧外置密钥部署应另行安全保留并注入同一个 `AUTOSIGN_MASTER_KEY`，不要再加入文件密钥。
4. 在隔离环境把快照恢复到**新卷**，保留原属主与权限。切断外网避免重复签到，使用原镜像和匹配密钥，核对原账号、计划、健康状态和重启读回。确认无误后再切换。

## 升级与回退

| 来源 | 操作 |
| --- | --- |
| 0.18.x | 停旧服务，备份并保留旧项目、旧库和密钥。使用独立空卷启动 1.0.0，重新添加账号并登录。旧库无法直接挂载。 |
| 0.19.6 | 停机备份，保留实际 Compose 项目名、原卷、主密钥来源、端口和可信主机配置。换用同版部署文件，先比对配置和实际挂载，再启动并核对账号、历史和计划。 |
| 需要回退 | 停新版，保留新版卷。用旧镜像、旧配置和升级前的配套快照恢复。确认账号和计划后再恢复调度。不要同时运行两套调度。 |

## 故障排查

| 现象 | 先检查 |
| --- | --- |
| 无法访问或返回 403 | 核对绑定地址、18080、浏览器使用的完整来源与允许名称。直连不能带代理转发头。 |
| 镜像找不到 | 核对 Linux amd64、完整仓库名、标签和实际导入结果。离线模式不会补拉镜像。 |
| 首页正常但登录不可用 | 核对 noVNC、TigerVNC、Chromium、用户命名空间、seccomp 兼容性和 WebSocket。缺少登录组件时可返回 503。 |
| 账号突然为空 | 先停机，核对项目名及卷是否指向原位置。保留两个卷，不要重新初始化旧库。 |
| 启动拒绝或卷权限报错 | 检查原密钥、文件完整性、独占锁和属主。密钥文件应为普通单链接文件，Linux 权限 0600。不要覆盖密钥或放宽目录权限。 |
| 结果不确定 | 先到站点查看当日状态。网络中断可能发生在提交之后。 |

请只反馈版本、环境、脱敏后的错误类别和复现步骤。参见[安全说明](../SECURITY.md)。
