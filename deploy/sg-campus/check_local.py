"""Check the SG reader configuration or run an in-process, disposable acceptance test."""
import argparse
import asyncio
import hashlib
import io
import json
import os
import re
import sqlite3
import stat
import sys
import tempfile
from collections import Counter
from contextlib import closing
from http.cookies import SimpleCookie
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent.parent
DATABASE = PROJECT / ".local/sg-test/reviews.sqlite3"
SEED = Path.home() / ".config/bzk-reader/initial/xirong-20261225.sqlite3"
DIGEST = "c39f3e11d759c2cd0420a78803f737e57e94977c1cc278a3603fc86af0e8a62d"


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def preflight(env):
    require(env.get("BZK_CAMPUS_ENTRY") == "public", "新加坡入口必须采用 public 身份校验")
    host = env.get("BZK_CAMPUS_AUTHORITY", "")
    require(host != "bzk.aimclab.cn" and re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host),
            "请配置独立的小写域名，不带协议或路径")
    require(env.get("BZK_INITIAL_REVIEWS") == str(SEED)
            and env.get("BZK_INITIAL_REVIEWS_SHA256") == DIGEST
            and hashlib.sha256(SEED.read_bytes()).hexdigest() == DIGEST, "xirong 复核版路径或校验值不匹配")
    require(Path(env.get("BZK_REVIEW_DB", "")).resolve() == DATABASE and DATABASE.resolve() == DATABASE,
            "仅允许 .local/sg-test/reviews.sqlite3，禁止目录或数据库重定向")
    if DATABASE.parent.exists():
        info = DATABASE.parent.stat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
                "sg-test 必须是服务账号的私有目录")
    for suffix in ("", "-wal", "-shm", "-journal"):
        path = DATABASE.with_name(DATABASE.name + suffix)
        if os.path.lexists(path):
            info = path.lstat()
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.geteuid()
                    and not info.st_mode & 0o077, "拒绝非私有文件或链接 " + path.name)


def template_environment(host):
    env = {}
    for line in (HERE / "bzk-reader-sg.service").read_text().splitlines():
        if line.startswith("Environment=BZK_"):
            key, value = line.removeprefix("Environment=").split("=", 1)
            env[key] = value.replace("%h", str(Path.home()))
    if host is not None:
        env["BZK_CAMPUS_AUTHORITY"] = host
    preflight(env)
    return env


async def exercise(directory, env):
    # No socket, SSH, running service or external HTTP client is involved.
    from openpyxl import load_workbook
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    sys.path.insert(0, str(PROJECT))
    db = directory / "test.sqlite3"
    os.environ.pop("BZK_MANIFEST_DIR", None)
    os.environ.update(env, BZK_REVIEW_DB=str(db))
    from campus_app import app

    host = app.authority
    proxy = ProxyHeadersMiddleware(app, trusted_hosts="127.0.0.1")
    user = "sg_test_a"
    other = "sg_test_b"
    export = "/api/research/export.xlsx"

    async def request(url, status=200, *, name=user, token=None, cookie=None, data=None,
                      domain=host, origin=host, https=True, extra=()):
        path, _, query = url.partition("?")
        headers = [(b"host", domain.encode()), *extra]
        if https:
            headers.append((b"x-forwarded-proto", b"https"))
        if name:
            headers.append((b"x-bzk-user", name.encode()))
        if token:
            headers.append((b"authorization", b"Bearer " + token.encode()))
        if cookie:
            headers.append((b"cookie", cookie.encode()))
        body, method = b"", "GET"
        if data is not None:
            method = "PUT" if path.endswith("/review") else "POST"
            headers.extend([(b"content-type", b"application/json"), (b"origin", b"https://" + origin.encode())])
            body = json.dumps(data).encode()
        scope = {"type": "http", "http_version": "1.1", "scheme": "http", "path": path,
                 "query_string": query.encode(), "method": method, "headers": headers,
                 "client": ("127.0.0.1", 12345), "server": ("127.0.0.1", 8011)}
        messages = []

        async def receive():
            return {"type": "http.request", "body": body}

        async def send(message):
            messages.append(message)

        await proxy(scope, receive, send)
        start = messages[0]
        require(start["status"] == status, f"{method} {path} 预期 {status}，收到 {start['status']}")
        return dict(start["headers"]), b"".join(m.get("body", b"") for m in messages[1:])

    async def enter(name):
        headers, result = await request("/api/annotator", name=name, data={"username": name})
        image = SimpleCookie(headers[b"set-cookie"].decode())[app.application.state.image_cookie]
        require(image["secure"] and image["httponly"] and image["path"] == "/api/images/", "影像 Cookie 异常")
        return json.loads(result)["token"], image.key + "=" + image.value

    async def tasks(name, token, done):
        _, body = await request("/api/tasks", name=name, token=token)
        rows = json.loads(body)["tasks"]
        expected = Counter(draft=256 - done, done=done)
        require(Counter(row["status"] for row in rows) == expected, "任务计数不匹配")
        return rows

    async with app.application.router.lifespan_context(app.application):
        require(app.public and app.application.state.db_path == db, "必须在独立临时库验收 public 模式")
        for path in ("/", "/healthz", "/api/tasks", "/api/images/test", export):
            await request(path, 403, name=None)
        await request("/healthz", 403, extra=[(b"x-bzk-user", other.encode())])
        await request("/healthz", 400, https=False)
        await request("/healthz", 400, domain="bzk.aimclab.cn")
        _, body = await request("/healthz")
        require(body == b"OK\n", "健康检查正文错误")
        await request("/api/annotator", 403, data={"username": other})
        await request("/api/annotator", 403, data={"username": user}, origin="bzk.aimclab.cn")
        with closing(sqlite3.connect(db)) as conn:
            require(not conn.execute("SELECT 1 FROM reviews").fetchone(), "拒绝请求产生了草稿")

        token, cookie = await enter(user)
        second, _ = await enter(other)
        rows = await tasks(user, token, 0)
        await tasks(other, second, 0)
        path = "/api/tasks/" + rows[0]["id"]
        _, body = await request(path, token=token)
        detail = json.loads(body)
        image = next(iter(detail["eyes"].values()))["top"]["candidates"][0]
        for url in (image["url"], image["original_url"]):
            await request(url, 403, name=other, cookie=cookie)
            headers, content = await request(url, cookie=cookie)
            require(content and headers[b"content-type"].startswith(b"image/"), "影像加载失败")

        update = {"revision": detail["revision"], "answers": detail["answers"], "complete": True}
        await request(path + "/review", 403, name=other, token=token, data=update)
        await request(path + "/review", token=token, data=update)
        await request(export, 403, name=other, token=token)
        await tasks(other, second, 0)
        token, _ = await enter(user)
        await tasks(user, token, 1)
        image_count = sum(len(answer["image_quality"]) for answer in detail["answers"].values())
        for query, expected in (("", [498, 1213]), ("?status=done", [len(detail["eyes"]), image_count])):
            _, body = await request(export + query, token=token)
            with closing(load_workbook(io.BytesIO(body), read_only=True)) as book:
                require([sheet.max_row - 1 for sheet in book] == expected, "导出数量错误")
                for sheet in book:
                    labels, *results = sheet.values
                    require(all(row[labels.index("标注者")] == user for row in results), "导出混入其他标注者")

    # A second disposable public DB must reject even the same user's first credentials.
    os.environ["BZK_REVIEW_DB"] = str(directory / "second.sqlite3")
    async with app.application.router.lifespan_context(app.application):
        await request("/api/tasks", 401, token=token)
        await request(image["url"], 401, cookie=cookie)
    require(hashlib.sha256(SEED.read_bytes()).hexdigest() == DIGEST, "复核版校验失败")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--preflight", action="store_true", help="仅检查用户服务传入的环境与路径")
    group.add_argument("--host", help="模拟覆盖模板中的新加坡域名")
    args = parser.parse_args()
    if args.preflight:
        preflight(os.environ)
        return
    env = template_environment(args.host)
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="bzk-sg-") as directory:
        tempfile.tempdir = directory
        asyncio.run(asyncio.wait_for(exercise(Path(directory).resolve(), env), timeout=60))
    print("本机临时库验收通过。身份校验、独立签名、双用户 256 项草稿、审核、影像及两种导出均正常。")


if __name__ == "__main__":
    main()
