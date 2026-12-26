# 新加坡逐眼标注入口

2026-12-26 部署在新加坡一区 bzk-annotation-sg。公网 HTTPS 入口与北京完全独立。项目方已确认本次允许境外浏览和新加坡转发真实影像。

## 标注者如何访问

仅检查网络时，打开 [IPv4 检测页](https://43.156.9.172/_bzk/activate) 或 [IPv6 检测页](https://[240d:c000:f020:1d00:6aea:812a:a204:0]/_bzk/activate)。看到“已连接”就说明当前网络能访问授权页，无需点击授权。已授权的浏览器可以从这里返回首页。若 IPv6 提示地址不可达，请在已授权的 IPv4 浏览器打开 IPv4 首页。

1. 用正常浏览器打开本人收到的完整一次性授权链接，点击「确认授权并进入」，输入与该链接一致的用户名。设备授权在这个浏览器和这个地址下生效。未授权直接打开首页会返回 403。
2. 首次兑换后收藏对应的首页。已实测 [IPv6 首页](https://[240d:c000:f020:1d00:6aea:812a:a204:0]/)，另有 [IPv4 首页](https://43.156.9.172/)。校园网测试机直连 IPv4 超时。两种地址需分别授权，授权名相同则使用同一份新加坡测试进度。北京的授权和进度独立。
3. 一次性链接须在签发后 24 小时内兑换。首次打开请保留 `#` 及后面的全部字符。页面会自动从地址栏移除授权码，确认前若刷新，请从原消息重新打开完整链接。设备授权可撤销，无项目设置的固定截止日。网关每次请求都检查授权，每隔 8 小时刷新一次 400 天的浏览器 Cookie。应用会话过期可再次确认本人用户名。清除 Cookie、换设备或使用尚未授权的另一入口时要重新授权。

## 管理员维护

在新加坡主机执行以下命令。示例用户名需替换为本人确定的标注者名称。签发时将输出重定向到私有文件，私下交付给对应人员。不要把链接写进工单、Git 或访问日志。新加坡账号库仅保存凭证摘要和授权信息。

```bash
umask 077
sudo /usr/local/sbin/bzk-sg-grants --ipv6 issue example_user > "$HOME/example_user-v6.txt"
sudo /usr/local/sbin/bzk-sg-grants --ipv6 list
sudo /usr/local/sbin/bzk-sg-grants list
```

IPv4 命令省略 `--ipv6`。撤销单个授权时，在对应地址下使用 `revoke --id 编号` 替代 `list`。撤销某标注者全部授权时，两种地址各执行一次 `revoke --user 用户名`。原始链接到期或设备授权撤销不会删除标注进度。

## 运行配置

- [Nginx HTTPS](./bzk-https.conf) 启用 443，精确匹配两个入口，授权页为 `/_bzk/activate`。其余业务经内部子请求验证。按浏览器地址核对 Host 与 Origin，只有完全匹配的 HTTPS 来源才会映射到校园网后端的固定来源。应用只接收网关认证的用户名、应用凭证和影像 Cookie。关闭业务访问日志、代理缓存及响应落盘。
- [网关](../sg_gateway.py) 由 [bzk-sg-gateway](./bzk-sg-gateway.service) 以专用用户运行，监听新加坡本机 18512。配置文件 `/etc/bzk-sg.env` 内的 `BZK_SG_HOST=43.156.9.172` 为主地址。授权库为 `/var/lib/bzk-sg/gateway.sqlite3`，管理工具见 [bzk-sg-grants](./bzk-sg-grants)。
- [隧道账号](./sg-ssh.conf) 仅可远程转发至新加坡本机 18511，禁用交互会话。首次安装脚本为 [install-tunnel.sh](./install-tunnel.sh)，只使用校园网提供的专用公钥。校园网的 [独立用户服务](../sg-campus/README.md) 使用私有 Unix 套接字。医学影像、xirong 初始副本和标注进度库留在校园网。
- [HTTP 80](./00-bzk-http.conf) 仅提供 ACME 校验文件。Certbot 位于 `/opt/bzk-certbot`，双 IP 短期证书名称为 `bzk-sg-ip`。[定时器](./bzk-sg-cert-renew.timer) 每天三次检查续期，[成功后重载 Nginx](./bzk-sg-cert-renew.service)。不能关闭公网 80 或 443。无需向公网开放 18511、18512 或校园网端口。
- [浏览器验收](../sg-accept/README.md) 使用一次性测试身份，按实际入口完成后撤销。停用新加坡访问时，在校园网执行 `systemctl --user disable --now bzk-tunnel-sg bzk-reader-sg`。如需连授权页一起关闭，在新加坡专机停用网关和 Nginx，保留所有数据库。

```bash
sudo nginx -t
sudo systemctl is-active nginx bzk-sg-gateway bzk-sg-cert-renew.timer
sudo systemctl list-timers bzk-sg-cert-renew.timer
sudo ss -lnt '( sport = :18511 or sport = :18512 )'
sudo /opt/bzk-certbot/bin/certbot renew --cert-name bzk-sg-ip --dry-run --no-random-sleep-on-renew
```

## 后续接入域名

请域名管理员在 aimclab.cn 下新增主机记录 `bzk-sg`，A 指向 `43.156.9.172`，建议 TTL 600 秒。可同时新增 AAAA 指向 `240d:c000:f020:1d00:6aea:812a:a204:0` 以支持校园网 IPv6。不要改动北京的 bzk、demo2 或根域名。解析完成后告知项目方。

域名生效后，项目方另为 `bzk-sg.aimclab.cn` 签发证书、配置 Nginx 的新域名和同源映射、网关的授权域名、签发工具与续期，重新验证访问。当前 IP 证书和 Cookie 不覆盖域名。上线前还应由标注者从新加坡常用网络核对连接、切换影像和保存速度，并轮换曾经通过附件上传的服务器管理密钥。
