# 在校园网验收新加坡测试入口

从项目根目录运行。只用独立测试库和两个全新的临时用户名。完整检查会为甲、乙各初始化 256 项草稿，甲原样审核第一项。脚本不删除数据库记录，也不签发或撤销网关授权。

## 浏览器环境

使用项目测试环境中的 Python 3.10+、Playwright、Chromium 和 openpyxl。可按[浏览器验收说明](../../README.md#首版阅片功能的验收病例)准备，也可用 `BZK_TEST_CHROMIUM` 指定兼容的浏览器。当前校园网主机可使用以下环境。若项目环境自带的 Node 已可执行，则无需另设 `PLAYWRIGHT_NODEJS_PATH`。

```bash
reader_python=/data4/lhy/dataset/BeiZiKeData/BZK260824/4_ManualLabel/FrameWorkCode/.venv/bin/python
export PLAYWRIGHT_BROWSERS_PATH=/tmp/bzk-quality-playwright
export PLAYWRIGHT_NODEJS_PATH="$(find "$HOME/.vscode-server/cli/servers" -name node -type f -executable -print -quit)"
```

## 先检查匿名访问

```bash
"$reader_python" -B deploy/sg-accept/accept.py \
  --origin https://43.156.9.172 --address 240d:c000:f020:1d00:6aea:812a:a204:0 \
  --anonymous-only
```

`--origin` 与网关签发的链接同源，使用 HTTPS、小写域名或 IP，可带非默认端口，末尾不加斜杠。`--address` 只映射这个测试浏览器的连接地址，IPv6 不加方括号。脚本核对实际对端 IP，浏览器仍按原入口验证 TLS。省略此参数可单独检查原入口的常规解析和路由。两种方式都让测试浏览器直连，清除其代理环境变量。浏览器默认使用正常证书信任。仅在本地演练时可用 `--ca /path/to/public.pem` 将一份公开证书导入临时 Linux NSS 信任库，需 libnss3 和 libsmime3。不会修改系统或本人浏览器的证书库。

激活页须可访问。首页、健康检查、静态文件、任务、影像、研究结果、保存和导出均须返回 403。匿名检查通过仅说明外层访问限制符合预期。

## 双用户与撤销

核对[校园网服务](../sg-campus/bzk-reader-sg.service)实际进度库为 `.local/sg-test/reviews.sqlite3` 后再使用 `--confirm-test-db`。该选项是操作者确认，浏览器无法核对远端数据库路径。将示例用户名改为本次新签发的两位测试用户。

```bash
"$reader_python" -B deploy/sg-accept/accept.py \
  --origin https://43.156.9.172 --address 240d:c000:f020:1d00:6aea:812a:a204:0 \
  --confirm-test-db --users sg_trial_a sg_trial_b --wait-revoke
```

1. 依次输入甲、乙完整的一次性链接，终端不回显。也可用标准输入管道逐行传入，或指定 `--links-file` 读取仅本人持有的常规文件，权限 0400 或 0600，每行一条。切勿将链接写入命令行、源码或日志。
2. 脚本在隔离的 Chromium 会话中点击兑换，在新会话尝试重放，检查错名拒绝、两人的初始进度、预览与原图解码。甲原样审核后刷新，须为 255 项标注中、1 项已标注，乙仍为 256 项标注中。核对已审核导出、结果页全量 Excel 的归属和行数、498 眼、1,213 张影像质量（1,200 张过关、13 张差）和只读回看。交叉切换设备授权，旧会话的读取、影像、写入及导出均须返回 403。写入拒绝检查只发送空 JSON 对象。Excel 在内存核对，不保存下载文件、截图、浏览器状态或网络跟踪。
3. 出现“等待撤销甲的设备授权”后，由网关管理端仅撤销甲的测试授权，再向原进程输入一行 `revoked`。使用管道时需保持标准输入打开。检查原会话的下一次请求即被拒，乙仍能读取任务。省略 `--wait-revoke` 会明确跳过撤销检查。
4. 无论检查成功或失败，在管理端撤销剩余测试授权。重新完整验收时使用新名字和新链接。退出码 0 表示所选检查通过，失败时仅输出检查阶段、错误类别或网络错误码和脚本行号。校园网指定地址测试不涵盖校外网络的实际可达性。
