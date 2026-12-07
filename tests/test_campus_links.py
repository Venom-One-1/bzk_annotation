"""Exercise the campus access boundary with throwaway credentials and an in-memory reader."""

import asyncio
import hashlib
import importlib.util
import json
import os
import secrets
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime
from http.cookies import SimpleCookie
from pathlib import Path
from runpy import run_path
from urllib.parse import urlencode, urlsplit
from unittest.mock import patch

from starlette.responses import PlainTextResponse


ROOT = Path(os.environ.get("BZK_LINK_TEST_ROOT", Path(__file__).resolve().parents[1]))
AUTHORITY = "reader.example.test:10089"
ORIGIN = "https://" + AUTHORITY
link_expiry = run_path(str(ROOT / "scripts/campus_account.py"))["link_expiry"]


async def dummy_reader(scope, receive, send):
    await PlainTextResponse(scope["campus_doctor"])(scope, receive, send)


class LinkExpiry(unittest.TestCase):
    def test_two_calendar_months_in_beijing_time(self):
        cases = (
            ("2026-12-07 18:22:46", "2027-02-07 18:22:46"),
            ("2026-12-31 23:59:59", "2027-02-28 23:59:59"),
            ("2027-12-31 16:49:13", "2028-02-29 16:49:13"),
            ("2026-07-31 12:00:00", "2026-09-30 12:00:00"),
            ("2027-03-01 00:00:00", "2027-05-01 00:00:00"),
        )
        for start, end in cases:
            with self.subTest(start=start):
                issued_at = int(datetime.fromisoformat(start + "+08:00").timestamp())
                expected = int(datetime.fromisoformat(end + "+08:00").timestamp())
                self.assertEqual(link_expiry(issued_at), expected)


class CampusLinks(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.accounts = self.directory / "accounts.json"
        self.links = self.directory / "links.json"
        self.env = {"BZK_CAMPUS_AUTHORITY": AUTHORITY, "BZK_CAMPUS_ACCOUNTS": str(self.accounts)}
        self.admin("issue")
        spec = importlib.util.spec_from_file_location("test_campus_app_local", ROOT / "campus_app.py")
        module = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, self.env), patch.dict(sys.modules, {module.__name__: module, "review_app": types.SimpleNamespace(app=dummy_reader)}):
            spec.loader.exec_module(module)
        self.app = module.app

    def admin(self, action, username="testdoctor"):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "scripts/campus_account.py"), action, username],
            env={**os.environ, **self.env}, check=True, capture_output=True, text=True,
        )

    def issue_link(self):
        started = int(time.time())
        proc = self.admin("link")
        link_file = self.directory / "handoff/testdoctor.link.txt"
        self.assertEqual(stat.S_IMODE(link_file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.links.stat().st_mode), 0o600)
        lines = link_file.read_text().splitlines()
        self.assertEqual(len(lines), 1)
        link = urlsplit(lines[0])
        self.assertEqual((link.scheme, link.netloc, link.path, link.query), ("https", AUTHORITY, "/access", ""))
        token = link.fragment
        self.assertTrue(len(token) >= 40)
        self.assertNotIn(token, proc.stdout + proc.stderr + self.links.read_text())
        receipt = json.loads(self.links.read_text())["testdoctor"]
        self.assertEqual(receipt["digest"], hashlib.sha256(token.encode()).hexdigest())
        self.assertLessEqual(started, receipt["issued_at"])
        self.assertLessEqual(receipt["issued_at"], int(time.time()))
        self.assertEqual(receipt["expires"], link_expiry(receipt["issued_at"]))
        return token

    def request(self, path, fields=None, cookie=None, origin=ORIGIN):
        method = "GET" if fields is None else "POST"
        body = urlencode(fields or {}).encode()
        headers = [(b"host", AUTHORITY.encode())]
        if fields is not None:
            headers.extend([(b"origin", origin.encode()), (b"content-type", b"application/x-www-form-urlencoded")])
        if cookie:
            headers.append((b"cookie", cookie.encode()))
        scope = {"type": "http", "scheme": "https", "method": method, "path": path, "query_string": b"",
                 "headers": headers, "client": ("127.0.0.1", 12345), "server": ("reader.example.test", 10089),
                 "http_version": "1.1", "asgi": {"version": "3.0"}}
        messages = []

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            messages.append(message)

        asyncio.run(self.app(scope, receive, send))
        start = messages[0]
        response_headers = {k.decode().lower(): v.decode() for k, v in start["headers"]}
        return start["status"], response_headers, b"".join(x.get("body", b"") for x in messages[1:])

    def cookie_from(self, path, fields, status):
        got, headers, _ = self.request(path, fields)
        self.assertEqual(got, status)
        cookies = SimpleCookie(headers["set-cookie"])
        morsel = cookies["__Host-bzk_session"]
        self.assertTrue(morsel["secure"] and morsel["httponly"])
        self.assertEqual(morsel["samesite"].lower(), "strict")
        return morsel.key + "=" + morsel.value

    def test_entry_link_and_logout(self):
        token = self.issue_link()
        status, headers, page = self.request("/access")
        self.assertEqual(status, 200)
        self.assertNotIn("set-cookie", headers)
        self.assertIn("no-store", headers.get("cache-control", ""))
        self.assertNotIn(token.encode(), page)
        self.assertEqual(self.request("/api/tasks")[0], 401)
        self.assertEqual(self.request("/access", {"token": token}, origin="https://foreign.example")[0], 403)
        self.assertIn(self.request("/access", {"token": secrets.token_urlsafe(32)})[0], (400, 401, 403, 410))
        first = self.cookie_from("/access", {"token": token}, 204)
        second = self.cookie_from("/access", {"token": token}, 204)
        self.assertEqual(self.request("/api/tasks", cookie=first)[2], b"testdoctor")
        self.assertEqual(self.request("/logout", {}, cookie=first)[0], 303)
        self.assertEqual(self.request("/api/tasks", cookie=first)[0], 401)
        self.assertEqual(self.request("/api/tasks", cookie=second)[0], 200)

    def test_reissue_and_unlink_preserve_password_login(self):
        name, pw = (self.directory / "handoff/testdoctor.txt").read_text().splitlines()
        password_session = self.cookie_from("/login", {"username": name, "password": pw}, 303)
        token = self.issue_link()
        previous_session = self.cookie_from("/access", {"token": token}, 204)
        new_token = self.issue_link()
        self.assertNotEqual(token, new_token)
        self.assertEqual(self.request("/api/tasks", cookie=previous_session)[0], 401)
        self.assertIn(self.request("/access", {"token": token})[0], (400, 401, 403, 410))
        current_session = self.cookie_from("/access", {"token": new_token}, 204)
        self.admin("unlink")
        self.assertIn(self.request("/access", {"token": new_token})[0], (400, 401, 403, 410))
        self.assertEqual(self.request("/api/tasks", cookie=current_session)[0], 401)
        self.assertEqual(self.request("/api/tasks", cookie=password_session)[0], 200)

    def test_account_rotate_and_revoke_cancel_links(self):
        for action in ("rotate", "revoke"):
            with self.subTest(action=action):
                token = self.issue_link()
                cookie = self.cookie_from("/access", {"token": token}, 204)
                self.admin(action)
                self.assertEqual(self.request("/api/tasks", cookie=cookie)[0], 401)
                self.assertIn(self.request("/access", {"token": token})[0], (400, 401, 403, 410))

    def test_expired_link_and_cookie_are_rejected(self):
        token = self.issue_link()
        cookie = self.cookie_from("/access", {"token": token}, 204)
        data = json.loads(self.links.read_text())
        data["testdoctor"]["expires"] = int(time.time()) - 1
        self.links.write_text(json.dumps(data))
        self.assertIn(self.request("/access", {"token": token})[0], (400, 401, 403, 410))
        self.assertEqual(self.request("/api/tasks", cookie=cookie)[0], 401)


if __name__ == "__main__":
    unittest.main()
