"""Bind each reader tab to the name its annotator entered at the shared link."""
import base64
import binascii
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
import unicodedata
from contextlib import closing

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse

from research_results import HISTORICAL_ANNOTATOR


SESSION_SECONDS = 12 * 3600
IMAGE_COOKIE = "bzk_image_access"


def signing_key(db_path):
    # Persist across restarts, and share the key only within this review database.
    with closing(sqlite3.connect(db_path, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS reader_session_key (id INTEGER PRIMARY KEY CHECK(id=1), key BLOB NOT NULL)")
        db.execute("INSERT OR IGNORE INTO reader_session_key VALUES (1, ?)", (secrets.token_bytes(32),))
        return db.execute("SELECT key FROM reader_session_key WHERE id=1").fetchone()[0]


def issue_token(key, purpose, value):
    encoded = base64.urlsafe_b64encode(value.encode()).decode("ascii")
    message = f"{int(time.time()) + SESSION_SECONDS}.{encoded}"
    signature = hmac.new(key, (purpose + ":" + message).encode("ascii"), hashlib.sha256).hexdigest()
    return message + "." + signature


def token_value(key, purpose, token):
    if not token or len(token) > 1024 or not token.isascii():
        return None
    try:
        message, signature = token.rsplit(".", 1)
        expected = hmac.new(key, (purpose + ":" + message).encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            return None
        expires, value = message.split(".", 1)
        if int(expires) <= time.time():
            return None
        return base64.urlsafe_b64decode(value).decode("utf-8")
    except (ValueError, binascii.Error):
        return None


def image_cookie(request):
    # Browsers share cookies across ports on one host, but each reader has its own signing key.
    return getattr(request.app.state, "image_cookie", IMAGE_COOKIE)


async def enter(request, key):
    if request.method != "POST":
        return JSONResponse({"error": "请提交标注用户名。"}, 405, headers={"Allow": "POST"})
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        return JSONResponse({"error": "请使用 JSON 提交用户名。"}, 415)
    try:
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 4096:
                return JSONResponse({"error": "用户名过长。"}, 413)
            body.extend(chunk)
        payload = json.loads(body)
    except (ValueError, ClientDisconnect, RecursionError):
        return JSONResponse({"error": "用户名格式无效。"}, 400)
    raw = payload.get("username") if isinstance(payload, dict) else None
    name = raw.strip() if isinstance(raw, str) else ""
    if not name:
        return JSONResponse({"error": "请输入用户名"}, 422)
    if (len(name) > 128 or any(unicodedata.category(c) in {"Cc", "Cs"} or c in "\ufffe\uffff" for c in name)):
        return JSONResponse({"error": "请输入 128 字以内的单行用户名。"}, 422)
    if name == HISTORICAL_ANNOTATOR:
        return JSONResponse({"error": "“历史未署名”是保留名称，请输入自己的用户名。"}, 422)
    gateway_user = request.scope.get("gateway_user")
    if gateway_user is not None and name != gateway_user:
        return JSONResponse({"error": "用户名与此浏览器的授权不一致，请输入自己的用户名。"}, 403)
    campus_doctor = request.scope.get("campus_doctor")
    if campus_doctor is not None and name != campus_doctor:
        return JSONResponse({"error": "请选择当前校园网账号。"}, 403)
    if (initialize := getattr(request.app.state, "initialize_reviews", None)) is not None:
        try:
            await run_in_threadpool(initialize, name)
        except sqlite3.Error:
            return JSONResponse({"error": "暂时无法加载个人草稿，请重试。"}, 503)
    response = JSONResponse({"username": name, "token": issue_token(key, "review", name)})
    # <img> cannot set Authorization. Its cookie grants shared images only, never review data.
    response.set_cookie(image_cookie(request), issue_token(key, "image", gateway_user or "images"), max_age=SESSION_SECONDS,
                        path="/api/images/", httponly=True, secure=request.url.scheme == "https", samesite="strict")
    return response


class AnnotatorAccess:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            return await self.app(scope, receive, send)

        async def private_send(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "private, no-store"
            await send(message)

        request = Request(scope, receive)
        key = request.app.state.annotator_key
        gateway_user = scope.get("gateway_user")
        if gateway_user is not None:
            # Public and campus processes can share a review DB, never credentials.
            key = hmac.digest(key, b"bzk-public-v1", "sha256")
        credentials = request.headers.getlist("authorization")
        kind, _, token = credentials[0].partition(" ") if credentials else ("", "", "")
        name = token_value(key, "review", token) if kind.lower() == "bearer" else None
        path = scope["path"]
        if gateway_user is not None and credentials and (len(credentials) != 1 or name != gateway_user):
            # Never fall back to a cookie or attribute a stale tab's write to a new user.
            if name is None and len(credentials) == 1:
                response = JSONResponse({"error": "请重新确认标注用户名。"}, 401)
            else:
                response = JSONResponse({"error": "浏览器授权与标注身份不一致，请重新打开阅片页。"}, 403)
        elif path == "/api/annotator":
            response = await enter(request, key)
        else:
            campus_doctor = scope.get("campus_doctor")
            if campus_doctor is not None:
                # A second tab can replace the legacy account cookie. Reject that
                # tab's stale requests instead of storing them under the new account.
                expected = request.headers.get("x-bzk-expected-account", campus_doctor)
                if expected != campus_doctor or ("authorization" in request.headers and name != campus_doctor):
                    response = JSONResponse({"error": "校园网账号已切换，请重新打开阅片页。"}, 403)
                    return await response(scope, receive, private_send)
                return await self.app(dict(scope, annotator=campus_doctor), receive, private_send)
            if name:
                return await self.app(dict(scope, annotator=name), receive, private_send)
            response = JSONResponse({"error": "请先输入标注用户名。"}, 401)
            if path.startswith("/api/images/") and request.method in {"GET", "HEAD"}:
                owner = token_value(key, "image", request.cookies.get(image_cookie(request)))
                if owner == (gateway_user or "images"):
                    return await self.app(scope, receive, private_send)
                if gateway_user is not None and owner is not None:
                    response = JSONResponse({"error": "影像会话与浏览器授权不一致。"}, 403)
        return await response(scope, receive, private_send)
