"""TLS-only, single-worker campus entry point for the physician reader."""
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs

from starlette.datastructures import MutableHeaders
from starlette.requests import ClientDisconnect, Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response

from review_app import app as reader
from scripts.campus_account import link_expiry


COOKIE = "__Host-bzk_session"
SESSION_SECONDS = 12 * 3600
FAILURE_WINDOW = 5 * 60
SIGN_IN_LIMIT = 12
MAX_FORM_BYTES = 2048
MAX_ACCOUNT_BYTES = 128 * 1024
USERNAME = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
HEX_DIGEST = re.compile(r"[0-9a-f]{64}\Z")

LOGIN_PAGE = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>医生登录 · 逐眼阅片</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#eff5f2;color:#173638;font:16px/1.6 system-ui,sans-serif}
main{width:min(25rem,calc(100% - 2rem));margin:12vh auto;padding:2rem;background:white;border:1px solid #cbdad6;border-radius:12px}
h1{font-size:1.5rem;margin:0 0 1.5rem}label{display:block;margin-top:1rem}
input,button{width:100%;border:1px solid #96afa8;border-radius:5px;padding:.55rem;font:inherit}
button{margin-top:1.5rem;background:#15554f;color:white;cursor:pointer}
input:focus-visible,button:focus-visible{outline:3px solid #2e8279;outline-offset:2px}
p[role="alert"]{color:#9d3321}
</style></head><body><main><h1>逐眼阅片 · 医生登录</h1>MESSAGE
<form method="post" action="/login"><label for="username">医生账号</label>
<input id="username" name="username" type="text" autocomplete="username" maxlength="64" required>
<label for="password">密码</label><input id="password" name="password" type="password" autocomplete="current-password" required>
<button type="submit">登录阅片</button></form></main></body></html>"""


ACCESS_PAGE = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>个人阅片链接</title>
<style>body{margin:12vh auto;width:min(28rem,90%);font:16px/1.6 system-ui,sans-serif;color:#173638}
a{color:#15554f}</style></head><body><main><h1>逐眼阅片</h1>
<p id="status" role="status">正在打开阅片界面…</p><noscript>请启用 JavaScript，或使用医生账号登录。</noscript>
<a href="/login">使用医生账号登录</a></main><script>
(async () => {
  const token = location.hash.slice(1);
  history.replaceState(null, '', '/access');
  const status = document.getElementById('status');
  try {
    if (/^[A-Za-z0-9_-]{43}$/.test(token)) {
      const response = await fetch('/access', {method:'POST', credentials:'same-origin', redirect:'error',
        body:new URLSearchParams({token})});
      if (response.status === 204) { location.replace('/'); return; }
      if (response.status === 429) { status.textContent = '尝试次数过多，请稍后重新打开个人链接。'; return; }
      if (response.status >= 500) throw new Error();
    }
    status.textContent = '个人链接无效或已过期，请向负责人领取新链接。';
  } catch {
    status.textContent = '暂时无法打开，请稍后重新点击负责人发给您的链接。';
  }
})();
</script></body></html>"""


def login_page(message="", status=200, headers=None):
    alert = f'<p role="alert">{message}</p>' if message else ""
    return HTMLResponse(LOGIN_PAGE.replace("MESSAGE", alert), status, headers=headers)


def read_private_records(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)):
            raise ValueError("医生账户文件必须由服务账号持有且权限为 0600 或 0400")
        raw = stream.read(MAX_ACCOUNT_BYTES + 1)
    if len(raw) > MAX_ACCOUNT_BYTES:
        raise ValueError("医生账户文件过大")
    records = json.loads(raw)
    if not isinstance(records, dict) or any(not USERNAME.fullmatch(name) for name in records):
        raise ValueError("无效的医生账户文件")
    return records


def is_digest(value):
    return isinstance(value, str) and HEX_DIGEST.fullmatch(value) is not None


def read_accounts(path):
    records = read_private_records(path)
    if not all(is_digest(digest) for digest in records.values()):
        raise ValueError("无效的医生账户摘要")
    return records


def read_links(path):
    try:
        records = read_private_records(path)
    except FileNotFoundError:
        return {}
    for record in records.values():
        if not isinstance(record, dict) or not is_digest(record.get("digest")) or not is_digest(
                record.get("account")) or type(record.get("expires")) is not int:
            raise ValueError("无效的个人链接记录")
    return records


async def read_form(request, names):
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/x-www-form-urlencoded":
        raise ValueError
    body = bytearray()
    async for chunk in request.stream():
        if len(chunk) > MAX_FORM_BYTES - len(body):
            raise ValueError
        body.extend(chunk)
    fields = parse_qs(body.decode("ascii"), strict_parsing=True, max_num_fields=len(names), errors="strict")
    if fields.keys() != names:
        raise ValueError
    return {key: values[0] for key, values in fields.items()}


class CampusAccess:
    def __init__(self, application, accounts_file, authority, *, shared_until=None, public=False):
        self.application = application
        self.shared_until = shared_until
        self.public = public
        self.accounts_file = accounts_file
        self.authority = authority
        self.links_file = Path(accounts_file).with_name("links.json")
        if not public and shared_until is None:
            read_accounts(accounts_file)
        self.sessions = {}  # token -> (username, account digest at login, monotonic session expiry, optional link digest)
        self.failures = {}  # client address -> (attempts, window end)
        self.cleanup_at = 0

    def expire(self, now):
        if now >= self.cleanup_at:
            self.sessions = {k: v for k, v in self.sessions.items() if v[2] > now}
            self.failures = {k: v for k, v in self.failures.items() if v[1] > now}
            self.cleanup_at = now + 30

    async def login(self, request, accounts, *, by_link=False):
        ip = request.client.host if request.client else ""
        now = time.monotonic()
        attempts, end = self.failures.get(ip, (0, now + FAILURE_WINDOW))
        if end <= now:
            attempts, end = 0, now + FAILURE_WINDOW
        if attempts >= SIGN_IN_LIMIT or (ip not in self.failures and len(self.failures) >= 4096):
            return login_page("登录尝试次数过多，请稍后重试。", 429,
                              {"Retry-After": str(max(1, int(end - now) + 1))})
        # Reserve the attempt before awaiting the body so concurrent requests share a limit.
        self.failures[ip] = attempts + 1, end
        try:
            fields = await read_form(request, {"token"} if by_link else {"username", "password"})
        except (ValueError, ClientDisconnect):
            return JSONResponse({"error": "个人链接格式有误。"}, 400) if by_link else login_page("请填写医生账号和密码。", 400)
        link_digest = None
        if by_link:
            raw = fields["token"]
            if not re.fullmatch(r"[A-Za-z0-9_-]{43}", raw):
                return JSONResponse({"error": "无效的个人链接。"}, 401)
            link_digest = hashlib.sha256(raw.encode("ascii")).hexdigest()
            try:
                links = read_links(self.links_file)
            except (OSError, ValueError):
                return JSONResponse({"error": "个人链接暂不可用。"}, 503)
            name = next((user for user, record in links.items()
                         if hmac.compare_digest(link_digest, record["digest"])
                         and record["expires"] > time.time() and accounts.get(user) == record["account"]), None)
            if name is None:
                return JSONResponse({"error": "个人链接无效或已过期。"}, 401)
        else:
            name = fields["username"]
            digest = hashlib.sha256(fields["password"].encode("utf-8")).hexdigest()
            if not hmac.compare_digest(accounts.get(name, "0" * 64), digest) or name not in accounts:
                return login_page("账号或密码有误。", 401)
        self.failures.pop(ip, None)
        now = time.monotonic()
        # Bound parallel browser sessions per doctor; renewals never evict another doctor.
        owned = [key for key, value in self.sessions.items() if value[0] == name]
        if len(owned) >= 16:
            del self.sessions[owned[0]]
        token = secrets.token_urlsafe(32)
        self.sessions[token] = name, accounts[name], now + SESSION_SECONDS, link_digest
        response = Response(status_code=204) if by_link else RedirectResponse("/", 303)
        response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, path="/", httponly=True,
                            secure=True, samesite="strict")
        return response

    def valid_session(self, session, accounts, now):
        if not session:
            return False
        name, account_digest, expires, link_digest = session
        if expires <= now or accounts.get(name) != account_digest:
            return False
        if link_digest is None:
            return True
        try:
            link = read_links(self.links_file).get(name)
        except (OSError, ValueError):
            return False
        return bool(link and link["account"] == account_digest and link["digest"] == link_digest
                    and link["expires"] > time.time())

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.application(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})

        async def protected_send(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store"
                headers["X-Content-Type-Options"] = "nosniff"
                headers["X-Frame-Options"] = "DENY"
                headers["Referrer-Policy"] = "same-origin"
            await send(message)

        request = Request(scope, receive)
        method = request.method
        path = scope["path"]
        if scope["scheme"] != "https" or request.headers.getlist("host") != [self.authority]:
            response = JSONResponse({"error": "请使用正式 HTTPS 阅片地址。"}, 400)
        elif method not in {"GET", "HEAD", "OPTIONS"} and request.headers.getlist("origin") != ["https://" + self.authority]:
            response = JSONResponse({"error": "请从阅片页面提交。"}, 403)
        elif self.public:
            # Only the dedicated tunnel origin trusts this header. The gateway
            # replaces it after authentication, including on static and image requests.
            users = request.headers.getlist("x-bzk-user")
            if len(users) != 1 or not USERNAME.fullmatch(users[0]):
                response = JSONResponse({"error": "请先通过个人链接授权浏览器。"}, 403)
            elif path == "/healthz" and method in {"GET", "HEAD"}:
                response = PlainTextResponse("OK\n")
            else:
                # Unlike campus_doctor, this identity still requires name confirmation.
                return await self.application(dict(scope, gateway_user=users[0]), receive, protected_send)
        elif self.shared_until is not None:
            if time.time() >= self.shared_until:
                response = JSONResponse({"error": "本批校园网标注链接已到期。"}, 410)
            elif path in {"/access", "/login", "/logout"}:
                response = RedirectResponse("/#", 303)
            else:
                return await self.application(scope, receive, protected_send)
        elif path == "/access" and method == "GET":
            response = HTMLResponse(ACCESS_PAGE, headers={
                "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                                           "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"
            })
        elif path == "/login" and method == "GET":
            response = login_page()
        else:
            try:
                accounts = read_accounts(self.accounts_file)
            except (OSError, ValueError):
                accounts = None
            now = time.monotonic()
            self.expire(now)
            token = request.cookies.get(COOKIE)
            session = self.sessions.get(token)
            if accounts is None:
                response = JSONResponse({"error": "医生账户服务暂不可用。"}, 503)
            elif path in {"/login", "/access"} and method == "POST":
                response = await self.login(request, accounts, by_link=(path == "/access"))
            elif path == "/logout" and method == "POST":
                self.sessions.pop(token, None)
                response = RedirectResponse("/login", 303, headers={"Clear-Site-Data": '"cache", "storage"'})
                response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
            elif self.valid_session(session, accounts, now):
                scope["campus_doctor"] = session[0]
                return await self.application(scope, receive, protected_send)
            elif path in {"/", "/research"} and method in {"GET", "HEAD"}:
                response = RedirectResponse("/login", 303)
            else:
                response = JSONResponse({"error": "请登录后继续阅片。"}, 401)
        return await response(scope, receive, protected_send)


def configured_shared_expiry():
    if os.environ.get("BZK_CAMPUS_ENTRY") != "shared":
        return None
    issued_at = datetime.fromisoformat(os.environ["BZK_CAMPUS_SHARED_ISSUED_AT"])
    if issued_at.utcoffset() is None:
        raise ValueError("共用链接的签发时间须包含时区")
    return link_expiry(issued_at.timestamp())


def configured_access():
    public = os.environ.get("BZK_CAMPUS_ENTRY") == "public"
    if public:
        # Never fall back to the campus-only blank reader or its database.
        for setting in ("BZK_CAMPUS_AUTHORITY", "BZK_INITIAL_REVIEWS", "BZK_REVIEW_DB"):
            if not os.environ.get(setting):
                raise ValueError(f"公网预填入口缺少配置 {setting}")
    return CampusAccess(reader, os.environ.get("BZK_CAMPUS_ACCOUNTS", Path.home() / ".config/bzk-reader/accounts.json"),
                        os.environ.get("BZK_CAMPUS_AUTHORITY", "10.77.110.126:10089"),
                        shared_until=configured_shared_expiry(), public=public)


app = configured_access()
