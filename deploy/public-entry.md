# 逐眼标注公网入口 · 校园网侧运维

对应 [README 的公网部署方案](../README.md#逐眼标注程序公网部署方案)。使用 `sqw` 的 systemd 用户服务。两项服务配置安装在 `~/.config/systemd/user/`。公网域名为 `bzk.aimclab.cn`，当前处于 SSH 联调阶段。

| 服务 | 用途 | 初始部署状态 |
|---|---|---|
| [bzk-reader-public.service](./bzk-reader-public.service) | 仅在 `127.0.0.1:8000` 提供 HTTP，接收隧道送来的代理请求 | 已启动，已自启，独立测试库 `.local/public-test/reviews.sqlite3` |
| [bzk-tunnel.service](./bzk-tunnel.service) | 通过 OpenSSH 把公网机回环端口转至本机 8000 | IPv6 连接参数已配置，主机公钥核验通过。业务隧道未启动、未自启 |

应用与 10091 使用相同的只读复核版和原批次截止时间。两个数据库的进度在联调阶段分开。独立库仍引用真实影像，启用公网业务访问前须落实数据授权及整站访问限制。

## 1. 本机检查

```bash
systemctl --user status bzk-reader-public
curl -sS -o /dev/null -w '%{http_code}\n' \
  -H 'Host: bzk.aimclab.cn' -H 'X-Forwarded-Proto: https' \
  http://127.0.0.1:8000/
```

正确代理头下预期返回 200，裸 HTTP 返回 400。保留公网 Host 和浏览器 Origin 校验，不可清空影像 Cookie。仅信任来自回环地址的代理头。不要改动校园网 10089、10091 的监听、证书或服务配置。

## 2. 第一阶段只检查隧道和应用状态

管理员已确认专用账号 `tunnel-bzk` 和公网机回环端口 `18511`。使用 IPv6 连接 SSH 端口 22。校园网侧已验证公钥认证及短时转发请求，仍需管理员在公网服务器本机核对实际监听地址和响应。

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

仅应监听 `127.0.0.1:18511`。临时检查程序自行请求本机 8000 的固定首页并核对标题，正常返回 `200 OK` 和正文 `OK`，应用不可用时返回 503。外部请求和应用页面内容均不透传。需要关闭或切换到标注服务时，用 `systemctl --user stop bzk-stage1-check` 手动停止。业务隧道没有该临时路径，业务联调时按第 1 节的代理头检查首页。

## 3. 配置业务隧道

1. 专用目录为 `~/.config/bzk-reader/tunnel/`，目录权限 0700。只交付 `id_ed25519.pub`。私钥 `id_ed25519` 权限 0600，留在本机。不要复用项目 Git 密钥。
2. 公网管理员确认专用 SSH 账号、SSH 地址及端口、公网机回环端口。按[示例](./bzk-tunnel.env.example)在专用目录创建权限 0600 的 `connection.env`，填写全部四个值。IPv6 地址在 `SSH_HOST` 中不带方括号。若 `REMOTE_PORT` 更改，需同步核对公网 SSH 授权和 Nginx 上游。
3. 通过可信渠道取得服务器主机公钥和 SHA-256 指纹。核对匹配后才写入专用 `known_hosts`。默认 SSH 端口的记录使用主机名或 IP，非默认端口使用 `[主机]:端口`。用 `ssh-keygen -lf ~/.config/bzk-reader/tunnel/known_hosts` 复核。客户端公钥指纹与服务器主机指纹用途不同，禁止关闭严格校验。
4. 待公网管理员确认域名、证书和整站访问限制生效，核对获准和未获准来源的测试结果后，先确认 `bzk-stage1-check` 已停止，释放 18511，再用 `systemctl --user start bzk-tunnel` 手动联调。用 `journalctl --user -u bzk-tunnel -n 30 --no-pager` 查看日志。由管理员核对远端仅监听回环和站点身份。服务由 systemd 直接托管 SSH，断开后等待 8 秒重连，无需另跑模板的循环脚本。如认证失败，先停止本次隧道再核对配置。
5. 通过获准的校外网络验证域名、TLS、影像、逐眼标注、回看、Excel 和断线重连，核对 demo2 未串站。联调时用临时校内入口共用独立测试库，避免将测试记录写进 10091。联调通过后用 `systemctl --user enable bzk-tunnel` 启用隧道自启动。

## 4. 联合验收通过后切换正式进度

仅为新增服务创建 `~/.config/systemd/user/bzk-reader-public.service.d/production.conf`，内容如下。保持 10091 的库文件原位，不拷贝、合并或覆盖数据库。

```ini
[Service]
Environment=BZK_REVIEW_DB=%h/Projects/bzk_annotation/.local/initial-reviews.sqlite3
```

在约定的切换时段停止隧道，执行 `systemctl --user daemon-reload` 和 `systemctl --user restart bzk-reader-public`。用 `systemctl --user show bzk-reader-public -p Environment` 核对数据库路径并复测本机响应，再启动隧道。确认公网与校园网 10091 同名进度一致、10089 保持独立。测试库的记录不转入正式库。

## 5. 回退

协调公网管理员停用新增站点并恢复 DNS。校园网侧用 `systemctl --user disable --now bzk-tunnel bzk-reader-public` 停止新增服务及自启动。保留已有服务和所有数据库。
