"""Loopback-only Nginx auth_request backend and local browser grant administration."""
import argparse
import hashlib
import ipaddress
import os
import re
import secrets
import sqlite3
import stat
import time
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


ACTIVATE = "/_bzk/activate"
COOKIE = "__Host-bzk_sg"
LINK_SECONDS = 24 * 3600
REFRESH_SECONDS = 8 * 3600
COOKIE_SECONDS = 400 * 86400
USERNAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")

PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>逐眼阅片 · 浏览器授权</title>
<style nonce="NONCE">
body{margin:12vh auto;width:min(28rem,90%);font:16px/1.65 system-ui,sans-serif;color:#173638}
h1{font-size:1.5rem}button,a{font:inherit;padding:.6rem 1.3rem;color:white;background:#08655c;
border:none;border-radius:.4rem;cursor:pointer}button:disabled{opacity:.6;cursor:default}
a:not([hidden]){display:inline-block;text-decoration:none}
</style></head><body>
<h1>逐眼阅片</h1>
<div id="confirm" hidden>
<p>请确认这是管理员发给你本人的链接。授权后可长期访问逐眼阅片系统，请勿在公共设备上使用。</p>
<button id="activate" type="button" disabled>确认授权并进入</button>
</div>
<p role="status" id="status">请使用支持 JavaScript 的浏览器打开本人完整链接。</p>
<a id="home" href="/" hidden>进入阅片首页</a>
<script nonce="NONCE">
const title = document.querySelector("h1");
const panel = document.getElementById("confirm");
const button = document.getElementById("activate");
const message = document.getElementById("status");
const home = document.getElementById("home");
let revision = 0;

function openLink() {
    const token = location.hash.slice(1);
    history.replaceState(null, "", location.pathname);
    const current = ++revision;
    home.hidden = true;
    button.onclick = null;

    async function notice(heading, text) {
        if (current !== revision) return;
        panel.hidden = true;
        button.disabled = true;
        title.textContent = heading;
        message.textContent = text;
        try {
            const response = await fetch("/healthz", {
                mode: "same-origin", redirect: "error", cache: "no-store"
            });
            if (current !== revision || response.status !== 200) return;
            title.textContent = "此浏览器已获授权";
            message.textContent = token
                ? "本次链接未兑换。你可以使用此浏览器原有的授权进入阅片首页。"
                : "可以直接进入阅片首页。下次请从收藏的首页打开。";
            home.hidden = false;
        } catch {
            // Keep the link instructions if the reader cannot be reached.
        }
    }

    if (!token) return notice("已连接到逐眼阅片服务",
        "当前网址没有授权码。如果只检查网络，到这里就可以了。首次授权请打开收到的完整链接，保留 # 和后面的全部字符。");
    if (!/^[A-Za-z0-9_-]{43}$/.test(token)) return notice("授权链接格式不正确",
        "请从原消息重新复制完整链接，包括 # 和后面的全部字符。");
    title.textContent = "授权这台设备上的浏览器";
    panel.hidden = false;
    button.disabled = false;
    message.textContent = "";
    button.onclick = async () => {
        button.disabled = true;
        message.textContent = "正在授权…";
        try {
            const result = await fetch(location.pathname, {
                method: "POST", headers: {"Content-Type": "application/octet-stream"},
                body: token, mode: "same-origin", redirect: "error", cache: "no-store"
            });
            if (current !== revision) return;
            if (result.status === 204) return location.replace("/");
            if (result.status === 403) return notice("无法兑换此链接",
                "链接无效、已使用或已过期。请在原先授权的浏览器打开首页，或联系管理员获取新链接。");
            throw new Error();
        } catch {
            if (current === revision) message.textContent = "授权请求失败，请重新打开本人链接或联系管理员。";
        }
    };
}
// Pasting a complete link into the current tab may only change the fragment.
window.addEventListener("hashchange", openLink);
openLink();
</script></body></html>"""


def authority(value):
    if not re.fullmatch(r"(?:[a-z0-9.-]+|\[[0-9a-f:]+\])(?::[1-9][0-9]{0,4})?", value):
        raise ValueError("invalid HTTPS host")
    url = urlsplit("https://" + value)
    name = url.hostname
    if url.port == 443 or not name or len(name) > 253:
        raise ValueError("use the exact browser authority, omitting :443")
    if ":" in name or re.fullmatch(r"[0-9.]+", name):
        if str(ipaddress.ip_address(name)) != name:
            raise ValueError("use the canonical IP address")
    elif not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                 for label in name.split(".")):
        raise ValueError("invalid DNS name")
    return value


def digest(token):
    return hashlib.sha256(token.encode("ascii")).digest()


class Grants:
    def __init__(self, path, host):
        self.host = authority(host)
        path = Path(path).absolute()
        folder = path.parent.stat()
        if folder.st_uid != os.geteuid() or folder.st_mode & 0o077:
            raise ValueError("use a private database directory owned by this user (0700)")
        try:
            path.touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            pass
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("use a private database file owned by this user (0600)")
        self.uri = path.as_uri() + "?mode=rw"
        with closing(self.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS grants (
                id INTEGER PRIMARY KEY, host TEXT NOT NULL, username TEXT NOT NULL,
                issued INTEGER NOT NULL, link_hash BLOB UNIQUE,
                activated INTEGER, device_hash BLOB UNIQUE, refreshed INTEGER, revoked INTEGER
            )""")

    def connect(self):
        return sqlite3.connect(self.uri, uri=True, timeout=3)

    def issue(self, user):
        if not USERNAME.fullmatch(user):
            raise ValueError("invalid username")
        token = secrets.token_urlsafe(32)
        with closing(self.connect()) as db, db:
            db.execute("INSERT INTO grants (host, username, issued, link_hash) VALUES (?, ?, ?, ?)",
                       (self.host, user, int(time.time()), digest(token)))
        return f"https://{self.host}{ACTIVATE}#{token}"

    def redeem(self, token):
        if not TOKEN.fullmatch(token):
            return None
        device = secrets.token_urlsafe(32)
        now = int(time.time())
        # A single conditional update consumes the link, including for concurrent requests.
        with closing(self.connect()) as db, db:
            changed = db.execute("""UPDATE grants SET link_hash=NULL, device_hash=?, activated=?, refreshed=?
                                    WHERE host=? AND link_hash=? AND revoked IS NULL
                                      AND issued<=? AND issued>?""",
                                 (digest(device), now, now, self.host, digest(token), now, now - LINK_SECONDS))
            return device if changed.rowcount else None

    def check(self, device):
        if not TOKEN.fullmatch(device):
            return None
        key = digest(device)
        now = int(time.time())
        with closing(self.connect()) as db, db:
            row = db.execute("""SELECT username, refreshed FROM grants
                                WHERE host=? AND device_hash=? AND revoked IS NULL""",
                             (self.host, key)).fetchone()
            if not row or not USERNAME.fullmatch(row[0]):
                return None
            user, refreshed = row
            renew = now - refreshed >= REFRESH_SECONDS
            if renew:
                update = db.execute("""UPDATE grants SET refreshed=?
                                       WHERE host=? AND device_hash=? AND revoked IS NULL""",
                                    (now, self.host, key))
                if not update.rowcount:
                    return None
            return user, renew

    def revoke(self, *, user=None, grant_id=None):
        if (user is None) == (grant_id is None):
            raise ValueError("specify one user or grant ID")
        with closing(self.connect()) as db, db:
            return db.execute("""UPDATE grants SET revoked=?, link_hash=NULL, device_hash=NULL
                                 WHERE host=? AND revoked IS NULL AND (username=? OR id=?)""",
                              (int(time.time()), self.host, user, grant_id)).rowcount

    def records(self):
        now = int(time.time())
        with closing(self.connect()) as db:
            for grant_id, user, issued, activated, revoked in db.execute(
                    "SELECT id, username, issued, activated, revoked FROM grants WHERE host=? ORDER BY id",
                    (self.host,)):
                state = ("revoked" if revoked is not None else "active" if activated is not None
                         else "expired" if now >= issued + LINK_SECONDS else "pending")
                dates = ["-" if t is None else datetime.fromtimestamp(t, timezone.utc).isoformat()
                         for t in (issued, activated, revoked)]
                yield grant_id, user, state, *dates


def device_cookie(token):
    return f"{COOKIE}={token}; Path=/; Max-Age={COOKIE_SECONDS}; Secure; HttpOnly; SameSite=Lax"


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *args):
        # Never record a request target, cookie, activation code or application token.
        pass

    def send_error(self, code, *args, **kwargs):
        self.reply(code)

    def reply(self, status, body=b"", **headers):
        self.send_response(status)
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in headers.items():
            self.send_header(name, value)
        if status != 204:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def dispatch(self):
        hosts = self.headers.get_all("Host", [])
        grants = self.server.grants.get(hosts[0]) if len(hosts) == 1 else None
        if (grants is None or
                self.headers.get_all("X-Forwarded-Proto") != ["https"]):
            return self.reply(403)
        try:
            if self.command == "GET" and self.path == "/check":
                return self.check(grants)
            if self.path != ACTIVATE:
                return self.reply(404)
            if self.command == "GET":
                nonce = secrets.token_urlsafe(24)
                return self.reply(200, PAGE.replace("NONCE", nonce).encode(), **{
                    "Content-Type": "text/html; charset=utf-8",
                    "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}'; "
                                               f"style-src 'nonce-{nonce}'; connect-src 'self'; "
                                               "frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
                })
            if self.headers.get_all("Origin") != ["https://" + grants.host]:
                return self.reply(403)
            if (self.headers.get_all("Content-Type") != ["application/octet-stream"] or
                    self.headers.get_all("Content-Length") != ["43"] or "Transfer-Encoding" in self.headers):
                return self.reply(400)
            token = self.rfile.read(43).decode("ascii", errors="replace")
            device = grants.redeem(token)
            if not device:
                return self.reply(403)
            return self.reply(204, **{"Set-Cookie": device_cookie(device)})
        except sqlite3.Error:
            return self.reply(503)

    do_GET = do_POST = dispatch

    def check(self, grants):
        # Reject duplicate device cookies. Other cookies and Authorization belong to the app.
        values = []
        for header in self.headers.get_all("Cookie", []):
            for field in header.split(";"):
                name, _, value = field.strip().partition("=")
                if name.strip() == COOKIE:
                    values.append(value)
        result = grants.check(values[0]) if len(values) == 1 else None
        if not result:
            return self.reply(403)
        user, renew = result
        headers = {"X-BZK-User": user}
        if renew:
            headers["Set-Cookie"] = device_cookie(values[0])
        self.reply(204, **headers)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--host", required=True, help="HTTPS authority, e.g. reader.example.org")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve")
    serve.add_argument("--port", type=int, default=18512)
    serve.add_argument("--also-host", action="append", default=[])
    commands.add_parser("issue").add_argument("user")
    commands.add_parser("list")
    target = commands.add_parser("revoke").add_mutually_exclusive_group(required=True)
    target.add_argument("--id", type=int)
    target.add_argument("--user")
    args = parser.parse_args(argv)
    try:
        grants = Grants(args.db, args.host)
        if args.command == "serve":
            with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
                server.grants = {grants.host: grants}
                for host in args.also_host:
                    server.grants[host] = Grants(args.db, host)
                server.serve_forever()
        elif args.command == "issue":
            print(grants.issue(args.user))
        elif args.command == "list":
            print("ID\tUser\tStatus\tIssuedUTC\tActivatedUTC\tRevokedUTC")
            for row in grants.records():
                print(*row, sep="\t")
        else:
            print(grants.revoke(user=args.user, grant_id=args.id))
    except (ValueError, OSError, sqlite3.Error, OverflowError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
