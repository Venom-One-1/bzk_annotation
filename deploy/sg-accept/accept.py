"""Campus-side Chromium acceptance for the independent Singapore test entry."""
import argparse
from base64 import b64decode
from collections import Counter
from contextlib import closing
from getpass import GetPassWarning, getpass
from io import BytesIO
from ipaddress import ip_address
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from urllib.parse import quote, urlsplit
import warnings

from openpyxl import load_workbook
from playwright.sync_api import expect, sync_playwright

ACTIVATE = "/_bzk/activate"
DEVICE = "__Host-bzk_sg"
EXPORT = "/api/research/export.xlsx"
PROTECTED = ["/", "/healthz", "/research", "/static/annotator.js", "/api/tasks", "/api/research", EXPORT]
TIMEOUT = 60000


def check(condition):
    if not condition:
        raise ValueError("acceptance check failed")


def stage(message):
    print(message, flush=True)


def credentials(args):
    if args.links_file:
        fd = os.open(args.links_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "r", encoding="ascii") as source:
            info = os.fstat(fd)
            check(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and
                  stat.S_IMODE(info.st_mode) in (0o400, 0o600) and info.st_size < 2048)
            links = source.read(2048).splitlines()
    elif sys.stdin.isatty():
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            links = [getpass(f"输入{name}的完整链接（不回显） ") for name in "甲乙"]
    else:
        links = [sys.stdin.readline(1024).rstrip("\r\n") for _ in range(2)]
    check(len(links) == 2 and links[0] != links[1])
    for link in links:
        check(re.fullmatch(re.escape(args.origin + ACTIVATE) + r"#[A-Za-z0-9_-]{43}", link))
    return links


def tab(browser, origin):
    context = browser.new_context(viewport={"width": 1440, "height": 960}, accept_downloads=False,
                                  service_workers="block")
    context.set_default_timeout(TIMEOUT)
    context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/")
                  else route.abort())
    # Let the application fetch and construct each workbook but suppress file output.
    context.add_init_script("""document.addEventListener('click', e => {
        if (!e.target.matches?.('a[download][href^="blob:"]')) return;
        e.preventDefault();
        const reader = new FileReader();
        reader.onload = () => { window.__sgWorkbook = reader.result.split(',')[1]; };
        fetch(e.target.href).then(r => r.blob()).then(blob => reader.readAsDataURL(blob));
    }, true)""")
    return context.new_page()


def status(page, path, expected, *, method="GET", session=False):
    # An empty body cannot edit a task even if an access check regresses.
    result = page.evaluate("""async ([path, method, session]) => {
        const headers = {};
        if (session) headers.Authorization = 'Bearer ' +
            JSON.parse(sessionStorage.getItem('bzk-annotator-session-v1')).token;
        if (method !== 'GET') headers['Content-Type'] = 'application/json';
        const r = await fetch(path, {headers, method, redirect:'error', cache:'no-store',
            body: method === 'GET' ? undefined : '{}', signal:AbortSignal.timeout(60000)});
        return r.status;
    }""", [path, method, session])
    if result != expected:
        stage(f"预期 HTTP {expected}，实际为 {result}")
        raise ValueError("unexpected response")


def anonymous(browser, origin, address):
    page = tab(browser, origin)
    response = page.goto(origin + ACTIVATE)
    check(response.status == 200 and response.url == origin + ACTIVATE)
    if address:
        peer = response.server_addr()
        check(peer and ip_address(peer["ipAddress"].strip("[]")) == address)
    expect(page.locator("#activate")).to_be_disabled()
    expect(page.locator("#status")).to_contain_text("没有授权码")
    expect(page.locator("#home")).to_be_hidden()
    page.evaluate("location.hash = 'incomplete'")
    expect(page.locator("h1")).to_contain_text("格式不正确")
    check(page.url == origin + ACTIVATE)
    expect(page.locator("#activate")).to_be_disabled()
    for path in PROTECTED + ["/api/images/example", "/api/images/example/preview"]:
        status(page, path, 403)
    status(page, "/api/annotator", 403, method="POST")
    status(page, "/api/tasks/example/review", 403, method="PUT")
    page.context.close()


def device(page):
    cookie, = [item for item in page.context.cookies() if item["name"] == DEVICE]
    check(cookie["secure"] and cookie["httpOnly"] and cookie["path"] == "/" and
          cookie["sameSite"] in ("Lax", "Strict") and cookie["expires"] > 0)
    return cookie


def activate(browser, origin, link, replay=False):
    page = tab(browser, origin)
    response = page.goto(link)
    check(response.status == 200 and "no-store" in response.headers.get("cache-control", ""))
    expect(page.locator("#activate")).to_be_enabled()
    check(page.url == origin + ACTIVATE)
    with page.expect_response(lambda r: r.request.method == "POST" and r.url == origin + ACTIVATE) as sent:
        page.locator("#activate").click()
    check(sent.value.status == (403 if replay else 204))
    if replay:
        expect(page.locator("#status")).to_contain_text("已使用或已过期")
        expect(page.locator("#home")).to_be_hidden()
        status(page, "/", 403)
        page.context.close()
        return
    page.wait_for_url(origin + "/")
    expect(page.locator("#annotator-dialog")).to_be_visible()
    device(page)
    status(page, "/healthz", 200)
    status(page, "/api/tasks", 401)
    # Returning to a scrubbed URL should reuse this browser's existing grant.
    returning = page.context.new_page()
    returning.goto(origin + ACTIVATE)
    expect(returning.locator("#home")).to_be_visible()
    expect(returning.locator("#activate")).to_be_disabled()
    returning.locator("#home").click()
    returning.wait_for_url(origin + "/")
    expect(returning.locator("#annotator-dialog")).to_be_visible()
    returning.close()
    activate(browser, origin, link, replay=True)
    return page


def progress(page, completed):
    expect(page.locator(".task-row")).to_have_count(256)
    for selector, count in (("unannotated", 0), ("in-progress", 256 - completed), ("completed", completed)):
        expect(page.locator("#count-" + selector)).to_have_text(str(count))
    expect(page.locator("#task-detail")).to_be_visible()


def enter(page, username, other):
    for name, expected in ((other, 403), (username, 200)):
        page.locator("#annotator-name").fill(name)
        with page.expect_response("**/api/annotator") as response:
            page.locator("#annotator-enter").click()
        check(response.value.status == expected)
        if name == other:
            expect(page.locator("#annotator-error")).to_be_visible()
            expect(page.locator(".task-row")).to_have_count(0)
    expect(page.locator("#current-annotator")).to_have_text("标注者：" + username)
    progress(page, 0)
    expect(page.locator("#complete-task")).to_be_enabled()
    task = page.locator('.task-row[aria-current=true]').get_attribute("data-task")
    check(task and page.evaluate("() => state.tasks.every(t => t.status === 'draft' && !t.updated_at)"))
    return task


def images(page, enlarge=False):
    cards = page.locator(".eye-card").count()
    check(cards in (1, 2))
    slots = page.locator(".slot-image")
    expect(slots).to_have_count(2 * cards)
    for image in slots.all():
        expect(image).to_be_visible()
        check(image.evaluate("async img => { await img.decode(); return img.naturalWidth > 0; }"))
    if enlarge:
        preview = page.locator('[data-slot="top"] img.slot-image').first
        url = preview.get_attribute("src")
        check(re.fullmatch(r"/api/images/[A-Za-z0-9_-]+/preview", url))
        preview.click()
        original = page.locator("#viewer-image")
        expect(original).to_be_visible()
        check(original.evaluate("async img => { await img.decode(); return img.naturalWidth > 0; }"))
        expect(page.locator("#viewer-error")).to_be_hidden()
        expect(original).to_have_attribute("src", url.removesuffix("/preview"))
        page.locator("#viewer-close").click()
        return url


def export(page, username, task, *, full):
    with page.expect_response(lambda r: urlsplit(r.url).path == EXPORT) as response:
        page.locator("#export-results" if full else "#export-reviewed").click()
    check(response.value.status == 200 and "no-store" in response.value.headers.get("cache-control", ""))
    page.wait_for_function("() => Boolean(window.__sgWorkbook)")
    encoded = page.evaluate("() => {const b = window.__sgWorkbook; delete window.__sgWorkbook; return b}")
    with closing(load_workbook(BytesIO(b64decode(encoded, validate=True)), read_only=True)) as book:
        results = {}
        for name in ("逐眼审核结果", "图像质量明细"):
            rows = book[name].values
            headers = next(rows)
            data = [dict(zip(headers, row)) for row in rows]
            check(all(row["标注者"] == username for row in data))
            if name == "逐眼审核结果":
                check(all(row["任务审核状态"] == ("已标注" if row["任务标识"] == task else "标注中")
                          for row in data))
                if full:
                    check(len(data) == 498 and len({row["任务标识"] for row in data}) == 256)
            elif full:
                check(Counter(row["图像质量"] for row in data) == {"过关": 1200, "差": 13})
            selected = [row for row in data if row["任务标识"] == task]
            check(bool(selected) == bool(task) and (full or selected == data))
            results[name] = selected
    return results


def research(page, username, task):
    reviewed = export(page, username, task, full=False)
    page.locator("#research-link").click()
    expect(page.locator(".result-row")).to_have_count(498)
    check(reviewed == export(page, username, task, full=True))
    if task:
        page.locator("#status-filter").select_option("done")
        rows = page.locator(".result-row")
        expect(rows).to_have_count(len(reviewed["逐眼审核结果"]))
        rows.first.locator(".task-review-link").click()
        expect(page.locator("#readonly-label")).to_be_visible()
        expect(page.locator("#task-status")).to_have_text("已标注")
        check(page.evaluate("() => new URLSearchParams(location.search).get('task')") == task)
        images(page)
        for row in reviewed["逐眼审核结果"]:
            check(row["眼别"] in ("OD", "OS"))
            card = page.locator(f'.eye-card[data-eye="{row["眼别"]}"]')
            expect(card.locator(".review-conclusion")).to_have_text(row["医生结论"])
            for slot, label in (("top", "上排默认图质量"), ("bottom", "下排默认图质量")):
                button = card.locator(f'[data-slot="{slot}"] .quality-toggle')
                expect(button).to_be_disabled()
                expect(button).to_have_attribute("aria-pressed", "true" if row[label] == "差" else "false")


def denied(page, task, preview):
    path = "/api/tasks/" + quote(task, safe="")
    for url in ("/api/tasks", path, "/api/research", EXPORT):
        status(page, url, 403, session=True)
    status(page, path + "/review", 403, session=True, method="PUT")
    for url in (preview, preview.removesuffix("/preview")):
        status(page, url, 403)


def run(browser, args, links):
    stage("检查 HTTPS、激活页和匿名请求拒绝")
    anonymous(browser, args.origin, args.address)
    if args.anonymous_only:
        stage("匿名检查通过，未执行授权和业务验收")
        return
    stage("检查一次性兑换、重放拒绝和两人错名拒绝")
    a, b = [activate(browser, args.origin, link) for link in links]
    first, second = args.users
    task = enter(a, first, second)
    check(task == enter(b, second, first))
    stage("检查两人各 256 项初始草稿、预览、原图和初始导出")
    preview = images(a, enlarge=True)
    images(b)
    export(a, first, None, full=False)
    stage("甲原样审核一项，检查刷新续标和乙的独立进度")
    with a.expect_response(lambda r: r.request.method == "PUT" and r.url.endswith("/review")) as saved:
        a.locator("#complete-task").click()
    check(saved.value.status == 200 and saved.value.json()["status"] == "done")
    expect(a.locator(".task-row").first).to_have_attribute("aria-current", "false")
    a.locator(".task-row").first.click()
    expect(a.locator("#task-status")).to_have_text("已标注")
    for page, count in ((a, 1), (b, 0)):
        page.reload()
        progress(page, count)
        expect(page.locator("#task-status")).to_have_text("已标注" if count else "标注中")
        expect(page.locator('.task-row[aria-current=true]')).to_have_attribute("data-task", task)
    stage("检查两处 Excel、498 条逐眼记录、1213 条图像质量及只读回看")
    research(a, first, task)
    research(b, second, None)
    stage("检查旧标签页切换设备授权后拒绝跨人读写、影像和导出")
    for current, other in ((a, b), (b, a)):
        own = device(current)
        try:
            current.context.add_cookies([device(other)])
            denied(current, task, preview)
        finally:
            current.context.add_cookies([own])
        status(current, "/api/tasks", 200, session=True)
    if args.wait_revoke:
        stage("等待撤销甲的设备授权。完成后从标准输入发送一行 revoked")
        check(sys.stdin.readline(32).strip() == "revoked")
        denied(a, task, preview)
        for url in ("/", "/healthz", "/static/annotator.js"):
            status(a, url, 403)
        status(b, "/api/tasks", 200, session=True)
        stage("通过。撤销后甲被拒，乙仍可访问")
    else:
        stage("业务检查通过，未检查设备撤销")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True, help="https://host[:port]")
    parser.add_argument("--address", type=ip_address, help="IPv4 or IPv6 for the browser's DNS mapping")
    parser.add_argument("--ca", type=Path, help="single trusted public PEM certificate for this run")
    parser.add_argument("--users", nargs=2, metavar=("A", "B"))
    parser.add_argument("--links-file", type=Path)
    parser.add_argument("--wait-revoke", action="store_true")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--anonymous-only", action="store_true")
    mode.add_argument("--confirm-test-db", action="store_true")
    args = parser.parse_args()
    target = urlsplit(args.origin)
    check(re.fullmatch(r"https://(?:[a-z0-9.-]+|\[[0-9a-f:]+\])(?::[1-9][0-9]{0,4})?", args.origin))
    check(target.hostname and target.port != 443)
    if args.anonymous_only:
        check(not (args.users or args.links_file or args.wait_revoke))
        links = []
    else:
        check(args.users and args.users[0] != args.users[1] and
              all(re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", name) for name in args.users))
        stage("核对两条临时授权链接和入口")
        links = credentials(args)
    flags = ["--no-proxy-server"]
    if args.address:
        check("%" not in str(args.address))
        address = str(args.address) if args.address.version == 4 else f"[{args.address}]"
        flags.append(f"--host-resolver-rules=MAP {target.hostname} {address}")
    for key in ("DEBUG", "PWDEBUG", "NODE_DEBUG", "SSLKEYLOGFILE", "CHROME_LOG_FILE"):
        os.environ.pop(key, None)
    expect.set_options(timeout=TIMEOUT)
    with tempfile.TemporaryDirectory(prefix="sg-accept-") as directory:
        home = Path(directory)
        if args.ca:
            from trust import import_certificate

            stage("配置临时浏览器证书信任")
            import_certificate(home, args.ca)
        with sync_playwright() as playwright:
            env = dict(os.environ, HOME=directory, XDG_DATA_HOME=str(home / ".local/share"),
                       XDG_CONFIG_HOME=str(home / ".config"), XDG_CACHE_HOME=str(home / ".cache"))
            # Linux Chromium can still pick up environment proxies despite --no-proxy-server.
            for key in ("http_proxy", "https_proxy", "all_proxy"):
                env.pop(key, None)
                env.pop(key.upper(), None)
            with playwright.chromium.launch(executable_path=os.environ.get("BZK_TEST_CHROMIUM"),
                                            env=env, args=flags) as browser:
                run(browser, args, links)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (Exception, KeyboardInterrupt) as error:
        # Playwright diagnostics can contain the activation link or DOM text.
        line = error.__traceback__
        while line.tb_next and line.tb_next.tb_frame.f_code.co_filename == __file__:
            line = line.tb_next
        code = re.search(r"\bnet::ERR_[A-Z0-9_]+\b", str(error))
        kind = code.group() if code else type(error).__name__
        print(f"检查未通过（{kind}，accept.py 第 {line.tb_lineno} 行）。请核对上一步。", file=sys.stderr)
        sys.exit(1)
