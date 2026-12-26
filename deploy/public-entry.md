# 逐眼标注公网入口 · 校园网侧运维

对应 [README 的公网部署方案](../README.md#逐眼标注程序公网部署方案)。服务配置在 `~/.config/systemd/user/`。**2026 年 12 月 26 日已切入独立库联调。** `18511` 由业务隧道使用，`bzk-stage1-check` 已停止。切勿同时运行两个通道。

| 服务 | 用途 | 当前运行状态 |
|---|---|---|
| [bzk-reader-public.service](./bzk-reader-public.service) | 仅在 `127.0.0.1:8000` 提供 HTTP，接收隧道送来的代理请求 | `public` 已启动，已自启，独立测试库 `.local/public-test/reviews.sqlite3` |
| [bzk-tunnel.service](./bzk-tunnel.service) | 通过 OpenSSH 把公网机回环端口转至本机 8000 | 已手动启动，异常断线自动重连，未开启开机自启 |

## 1. 新版配置与本机验收

仓库模板使用 `BZK_CAMPUS_ENTRY=public`，保留 10091 的只读复核版及其校验值，进度写入独立库。启动时须显式配置 `BZK_CAMPUS_AUTHORITY`、`BZK_INITIAL_REVIEWS` 和 `BZK_REVIEW_DB`。公网应用不再使用 `BZK_CAMPUS_SHARED_ISSUED_AT`。校内共享入口仍按原签发时间计算有效期。

- 所有请求先核对 HTTPS、Host、写入时的 Origin，再校验网关覆盖的单个 `X-BZK-User`。沿用项目账号格式，允许 1 至 64 个英文字母、数字、下划线、点或连字符，区分大小写。输入用户名去掉首尾空白后核对，核对失败不创建草稿。
- 应用保留 12 小时标注会话，过期可重新确认授权名。网关授权与应用会话分别校验。影像 Cookie 仅用于原图和预览，绑定本人。校内、公网入口即使共用同一份进度库也不互认凭据。
- 信任范围包括公网机的隧道回环端口和校园网主机的回环服务。能直连这两个端口的本机进程可自行构造代理头。联调前核实两台主机的本机访问权限，限制非授权进程直连。不得把 8000 或 18511 直接暴露给浏览器。校内 10091 仍按输入名访问，接入同库时须考虑校内同名访问的影响。

可在代码副本中运行 `python -B -m unittest discover -s tests -p 'test_public_access.py'`，使用临时库和合成影像，不依赖在线服务。

**本轮已完成配置。** 需要重新部署时先停用占用 18511 的通道，使用仓库中的服务模板更新同名用户服务，检查没有指向正式库的覆盖配置。执行 `systemctl --user daemon-reload` 后只重启 `bzk-reader-public`。核对运行模式与独立库路径。以下本机检查不会创建标注用户。

```bash
systemctl --user show bzk-reader-public -p Environment
curl --noproxy '*' -sS -i -H 'Host: bzk.aimclab.cn' -H 'X-Forwarded-Proto: https' \
  http://127.0.0.1:8000/healthz
curl --noproxy '*' -sS -i -H 'Host: bzk.aimclab.cn' -H 'X-Forwarded-Proto: https' \
  -H 'X-BZK-User: local_check' http://127.0.0.1:8000/healthz
```

第一条请求须返回 403，第二条须返回 200 和 `OK`。无正确 Host 或 HTTPS 代理头时返回 400。若缺少身份仍返回 200，先核查是否仍在运行旧模式，保持业务隧道关闭。

## 2. 第一阶段健康检查专用通道（已停用，仅适用于旧配置）

管理员已确认专用账号 `tunnel-bzk` 和公网机回环端口 `18511`。使用 IPv6 连接 SSH 端口 22。管理员已确认公网机只在回环地址监听，健康检查返回 200。

检查期间只启动用户服务 `bzk-stage1-check.service`。本机 `~/.config/bzk-reader/tunnel/stage1_window.py` 调用同目录下的 `stage1_health.py`，通过专用 SSH 账号把公网机的 `127.0.0.1:18511` 转发至私有 Unix 套接字 `stage1.sock`。服务使用严格主机校验，连接中断时自动重试，不设运行时长上限，服务器重启后需手动启动。此阶段保持 `bzk-tunnel.service` 停止，不直接转发至 8000。

校园网维护者可以用 `systemctl --user status bzk-stage1-check` 查看状态，用 `journalctl --user -u bzk-stage1-check -n 15 --no-pager` 核对转发和响应记录。日志只记录事件和状态码，需结合公网管理员的检查时间核对。如需重新启动，先确认两项隧道服务均已停止且原套接字已释放，再执行以下命令。

```bash
systemd-run --user --unit=bzk-stage1-check --property=RuntimeMaxSec=infinity \
  --property=TimeoutStopSec=10s --property=NoNewPrivileges=yes --property=UMask=0077 \
  /usr/bin/python3 -B -u "$HOME/.config/bzk-reader/tunnel/stage1_window.py"
```

公网管理员在收到检查开始通知后，在公网服务器本机执行以下两项检查。

```bash
ss -ltn 'sport = :18511'
curl --noproxy '*' -sS -i --max-time 8 http://127.0.0.1:18511/healthz
```

仅应监听 `127.0.0.1:18511`。临时检查程序自行请求本机 8000 的固定首页并核对标题，正常返回 `200 OK` 和正文 `OK`，应用不可用时返回 503。外部请求和应用页面内容均不透传。需要关闭或切换到标注服务时，用 `systemctl --user stop bzk-stage1-check` 手动停止。临时检查程序探测旧服务时不携带授权身份。切换新版后改用第 1 节的检查方法，公网域名下的 /healthz 也必须经过网关授权。

## 3. 配置业务隧道

1. 专用目录为 `~/.config/bzk-reader/tunnel/`，目录权限 0700。只交付 `id_ed25519.pub`。私钥 `id_ed25519` 权限 0600，留在本机。不要复用项目 Git 密钥。
2. 公网管理员确认专用 SSH 账号、SSH 地址及端口、公网机回环端口。按[示例](./bzk-tunnel.env.example)在专用目录创建权限 0600 的 `connection.env`，填写全部四个值。IPv6 地址在 `SSH_HOST` 中不带方括号。若 `REMOTE_PORT` 更改，需同步核对公网 SSH 授权和 Nginx 上游。
3. 通过可信渠道取得服务器主机公钥和 SHA-256 指纹。核对匹配后才写入专用 `known_hosts`。默认 SSH 端口的记录使用主机名或 IP，非默认端口使用 `[主机]:端口`。用 `ssh-keygen -lf ~/.config/bzk-reader/tunnel/known_hosts` 复核。客户端公钥指纹与服务器主机指纹用途不同，禁止关闭严格校验。
4. 本轮已获项目方确认。若需重新启动，先确认 `bzk-stage1-check` 已停止、18511 已释放且第 1 节检查通过，再用 `systemctl --user start bzk-tunnel` 手动联调。用 `journalctl --user -u bzk-tunnel -n 30 --no-pager` 查看日志。由管理员核对远端仅监听回环和站点身份。服务由 systemd 直接托管 SSH，断开后等待 8 秒重连。如认证失败，先停止本次隧道再核对配置。
5. 在标注者实际网络用两个临时身份分别验证首次授权、再次访问、影像、逐眼标注、回看、Excel 和断线重连。交叉检查错名登录、旧标签页写入、跨人导出均被拒绝，撤销后下一次请求被拒绝。核对 demo2 未串站。联调时用临时校内入口共用独立测试库，避免将测试记录写进 10091。联调通过后用 `systemctl --user enable bzk-tunnel` 启用隧道自启动。

## 4. 联合验收通过后切换正式进度

仅为新增服务创建 `~/.config/systemd/user/bzk-reader-public.service.d/production.conf`，内容如下。保持 10091 的库文件原位，不拷贝、合并或覆盖数据库。

```ini
[Service]
Environment=BZK_REVIEW_DB=%h/Projects/bzk_annotation/.local/initial-reviews.sqlite3
```

在约定的切换时段停止隧道，执行 `systemctl --user daemon-reload` 和 `systemctl --user restart bzk-reader-public`。用 `systemctl --user show bzk-reader-public -p Environment` 核对数据库路径并复测本机响应，再启动隧道。确认公网与校园网 10091 同名进度一致、10089 保持独立。测试库的记录不转入正式库。

## 5. 回退

暂停本次公网标注联调可用 `systemctl --user stop bzk-tunnel`。若需恢复旧版健康检查通道，须先确认业务隧道已停，再从 `~/.config/bzk-reader/tunnel/pre-business.5TgoCFlh/` 恢复旧版公网应用单元，重载用户配置并重启 `bzk-reader-public`，按第 2 节操作。旧版缺少逐请求身份校验，切勿接入业务隧道。保留校内两项服务和所有数据库。
