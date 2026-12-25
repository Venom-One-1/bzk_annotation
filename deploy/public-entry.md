# 逐眼标注公网入口 · 校园网侧运维

对应 [README 的公网部署方案](../README.md#逐眼标注程序公网部署方案)。使用 `sqw` 的 systemd 用户服务。两项服务配置安装在 `~/.config/systemd/user/`。公网域名为 `bzk.aimclab.cn`，当前处于本机验收阶段。

| 服务 | 用途 | 初始部署状态 |
|---|---|---|
| [bzk-reader-public.service](./bzk-reader-public.service) | 仅在 `127.0.0.1:8000` 提供 HTTP，接收隧道送来的代理请求 | 已启动，已自启，独立测试库 `.local/public-test/reviews.sqlite3` |
| [bzk-tunnel.service](./bzk-tunnel.service) | 通过 OpenSSH 把公网机回环端口转至本机 8000 | 已安装，未启动，未自启，等待连接信息及主机公钥核验 |

应用与 10091 使用相同的只读复核版和原批次截止时间。两个数据库的进度在联调阶段分开。独立库仍引用真实影像，启用公网业务访问前须落实数据授权及整站访问限制。

## 1. 本机检查

```bash
systemctl --user status bzk-reader-public
curl -sS -o /dev/null -w '%{http_code}\n' \
  -H 'Host: bzk.aimclab.cn' -H 'X-Forwarded-Proto: https' \
  http://127.0.0.1:8000/
```

正确代理头下预期返回 200，裸 HTTP 返回 400。保留公网 Host 和浏览器 Origin 校验，不可清空影像 Cookie。仅信任来自回环地址的代理头。不要改动校园网 10089、10091 的监听、证书或服务配置。

## 2. 收到管理员回复后建立隧道

1. 专用目录为 `~/.config/bzk-reader/tunnel/`，目录权限 0700。只交付 `id_ed25519.pub`。私钥 `id_ed25519` 权限 0600，留在本机。不要复用项目 Git 密钥。
2. 公网管理员确认专用 SSH 账号、SSH 地址及端口、公网机回环端口。按[示例](./bzk-tunnel.env.example)在专用目录创建权限 0600 的 `connection.env`，填写全部四个值。IPv6 地址在 `SSH_HOST` 中不带方括号。若 `REMOTE_PORT` 更改，需同步核对公网 SSH 授权和 Nginx 上游。
3. 通过可信渠道取得服务器主机公钥和 SHA-256 指纹。核对匹配后才写入专用 `known_hosts`。默认 SSH 端口的记录使用主机名或 IP，非默认端口使用 `[主机]:端口`。用 `ssh-keygen -lf ~/.config/bzk-reader/tunnel/known_hosts` 复核。客户端公钥指纹与服务器主机指纹用途不同，禁止关闭严格校验。
4. 确认公网侧访问限制已就绪后，用 `systemctl --user start bzk-tunnel` 手动联调。用 `journalctl --user -u bzk-tunnel -n 30 --no-pager` 查看日志。由管理员核对远端仅监听回环和站点身份。服务由 systemd 直接托管 SSH，断开后等待 8 秒重连，无需另跑模板的循环脚本。如认证失败，先停止本次隧道再核对配置。
5. 通过获准的校外网络验证域名、TLS、影像、逐眼标注、回看、Excel 和断线重连，核对 demo2 未串站。联调时用临时校内入口共用独立测试库，避免将测试记录写进 10091。联调通过后用 `systemctl --user enable bzk-tunnel` 启用隧道自启动。

## 3. 联合验收通过后切换正式进度

仅为新增服务创建 `~/.config/systemd/user/bzk-reader-public.service.d/production.conf`，内容如下。保持 10091 的库文件原位，不拷贝、合并或覆盖数据库。

```ini
[Service]
Environment=BZK_REVIEW_DB=%h/Projects/bzk_annotation/.local/initial-reviews.sqlite3
```

在约定的切换时段停止隧道，执行 `systemctl --user daemon-reload` 和 `systemctl --user restart bzk-reader-public`。用 `systemctl --user show bzk-reader-public -p Environment` 核对数据库路径并复测本机响应，再启动隧道。确认公网与校园网 10091 同名进度一致、10089 保持独立。测试库的记录不转入正式库。

## 4. 回退

协调公网管理员停用新增站点并恢复 DNS。校园网侧用 `systemctl --user disable --now bzk-tunnel bzk-reader-public` 停止新增服务及自启动。保留已有服务和所有数据库。
