# 新加坡独立测试入口 · 校园网侧

[阅片服务](./bzk-reader-sg.service) 仅使用私有 Unix 套接字 `%t/bzk-sg/reader.sock`。[SSH 隧道](./bzk-tunnel-sg.service) 把**新加坡主机**的 `127.0.0.1:18511` 转到该套接字。北京主机使用同一端口号，两边的主机、账号、密钥和用户单元相互独立。不要停止北京隧道或改动北京和校内的用户单元。

新加坡服务使用 `public` 模式，模板预留域名 `bzk-sg.aimclab.cn`，当前按 [新加坡网关](../sg-edge/README.md) 使用下方主机名覆盖配置。每个新用户从只读的 xirong 复核版获得 256 项草稿。应用首次启动时在空库 `.local/sg-test/reviews.sqlite3` 内生成独立的会话签名密钥。保留该库即可在同一站点续标。**不要复制其他入口的数据库、配置目录或私钥。** 测试库仍引用真实影像，影像和数据库留在校园网主机。

## 1. 本机验收

在校园网服务器上使用项目现有的 Python 环境。以下命令不连接 SSH、不监听端口、不请求任何在线站点。验收脚本在两个私有临时库中模拟来自回环代理的 ASGI 请求，正常退出后清理临时文件。它只读核对初始副本和本地影像，不写入正式库、北京库或新加坡运行库。

```bash
cd "$HOME/Projects/bzk_annotation"
python_bzk=/data4/lhy/dataset/BeiZiKeData/BZK260824/4_ManualLabel/FrameWorkCode/.venv/bin/python
"$python_bzk" -B deploy/sg-campus/check_local.py
```

[验收脚本](./check_local.py) 检查缺少身份、重复身份、错误域名、错误来源、用户名不符及跨用户访问，核对原图和预览、原样审核一项、重新确认用户名、两人进度、已审核及完整 Excel（498 眼、1,213 张图），并验证第二个临时库拒绝第一个库签发的令牌和影像 Cookie。用户单元启动前调用同一脚本的 `--preflight`，只检查运行环境、独立数据库路径和初始副本校验值。

## 2. 首次部署前准备

确认安装位置为 `~/Projects/bzk_annotation`，新加坡服务器可使用专用 IPv6 地址和 SSH 端口 22。以下是首次部署命令，已有密钥时保留原文件。

```bash
sg="$HOME/.config/bzk-reader/sg"
install -d -m 0700 "$sg"
if [ ! -e "$sg/id_ed25519" ] && [ ! -e "$sg/id_ed25519.pub" ]; then
    ssh-keygen -t ed25519 -N '' -C bzk-sg-campus -f "$sg/id_ed25519"
fi
ssh-keygen -lf "$sg/id_ed25519.pub" -E sha256
```

仅向新加坡服务器交付 `id_ed25519.pub`。请管理员为 `tunnel-bzk-sg` 限制远程转发到 `127.0.0.1:18511`，关闭外部监听和交互式登录。通过受信渠道取得该服务器的 Ed25519 **主机公钥**，保存为 `$sg/host_ed25519.pub`。用下列命令显示其指纹，与管理员通过独立渠道提供的指纹逐字核对。

```bash
ssh-keygen -lf "$sg/host_ed25519.pub" -E sha256
```

仅在指纹一致后首次写入专用 `known_hosts`。IPv6 使用端口 22，主机字段不加方括号。若已有记录，先复核，勿覆盖。

```bash
(
    set -euC
    umask 077
    key=$(awk 'NR == 1 && $1 == "ssh-ed25519" && NF >= 2 {print $1, $2}' "$sg/host_ed25519.pub")
    test -n "$key"
    printf '%s %s\n' '240d:c000:f020:1d00:6aea:812a:a204:0' "$key" > "$sg/known_hosts"
    ssh-keygen -lf "$sg/known_hosts" -E sha256
)
```

## 3. 仅安装新加坡单元

首次安装时核对没有同名单元或遗留覆盖配置。首次安装时先手动检查。当前已验收并开启自启动。

```bash
cd "$HOME/Projects/bzk_annotation"
units="$HOME/.config/systemd/user"
mkdir -p "$units"
install -m 0644 deploy/sg-campus/bzk-reader-sg.service deploy/sg-campus/bzk-tunnel-sg.service "$units/"
systemctl --user daemon-reload
systemctl --user cat bzk-reader-sg bzk-tunnel-sg
```

当前主机名覆盖配置位于 `~/.config/systemd/user/bzk-reader-sg.service.d/host.conf`。网关核对两种 IP 的请求来源后向后端发送统一的 HTTPS 主机名。覆盖配置变更后需重载用户单元。

```ini
[Service]
Environment=BZK_CAMPUS_AUTHORITY=43.156.9.172
```

先启动阅片服务，检查实际的环境和监听地址。若更改过域名，替换下面的 `host`。等待 Uvicorn 完成初始化后执行两次本机检查，预期分别为 403 和 200，第二次正文为 `OK`。

```bash
systemctl --user start bzk-reader-sg
systemctl --user show bzk-reader-sg -p Environment -p ActiveState
sock="$XDG_RUNTIME_DIR/bzk-sg/reader.sock"
namei -l "$sock"
host=43.156.9.172
curl --noproxy '*' --unix-socket "$sock" -sSi -H "Host: $host" -H 'X-Forwarded-Proto: https' http://localhost/healthz
curl --noproxy '*' --unix-socket "$sock" -sSi -H "Host: $host" -H 'X-Forwarded-Proto: https' \
  -H 'X-BZK-User: sg_check' http://localhost/healthz
```

仅在确认真实影像可经新加坡链路访问、网关已启用整站授权和 HTTPS、两台主机限制了非授权进程直连回环端口后启动业务隧道。网关必须覆盖 `X-BZK-User`，设置 `X-Forwarded-Proto: https`，先验证 Host 与 Origin 同源，再映射到后端地址，传递应用的 Authorization 和影像 Cookie。后端仅能监听专用套接字，其父目录权限为 0700。信任代理头的配置不可直接用于 TCP 监听。未授权请求必须在网关被拦截，包括健康检查、静态资源、任务、影像和导出。

```bash
systemctl --user start bzk-tunnel-sg
systemctl --user status bzk-reader-sg bzk-tunnel-sg --no-pager
journalctl --user -u bzk-tunnel-sg -n 15 --no-pager
```

由新加坡管理员核对 `ss -ltn 'sport = :18511'` 只显示 `127.0.0.1:18511`。随后在实际授权浏览器验证影像、审核、续标、导出和撤销授权。验收后执行 `systemctl --user enable bzk-reader-sg bzk-tunnel-sg`。故障时仅执行 `systemctl --user stop bzk-tunnel-sg bzk-reader-sg`，保留新加坡测试库。
