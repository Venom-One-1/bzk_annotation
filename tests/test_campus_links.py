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
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Route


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
        self.gateway = module.CampusAccess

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

    def request(self, path, fields=None, cookie=None, origin=None, *, json_body=None, authorization=None,
                expected_account=None, scheme="https"):
        method = "GET" if fields is None else "POST"
        body = urlencode(fields or {}).encode()
        authority = self.app.authority
        host, port = authority.rsplit(":", 1)
        if origin is None:
            origin = "https://" + authority
        headers = [(b"host", authority.encode())]
        if fields is not None:
            headers.extend([(b"origin", origin.encode()), (b"content-type", b"application/x-www-form-urlencoded")])
        if json_body is not None:
            method = "POST"
            body = json.dumps(json_body).encode()
            headers.extend([(b"origin", origin.encode()), (b"content-type", b"application/json")])
        if expected_account:
            headers.append((b"x-bzk-expected-account", expected_account.encode()))
        if authorization:
            headers.append((b"authorization", authorization.encode()))
        if cookie:
            headers.append((b"cookie", cookie.encode()))
        scope = {"type": "http", "scheme": scheme, "method": method, "path": path, "query_string": b"",
                 "headers": headers, "client": ("127.0.0.1", 12345), "server": (host, int(port)),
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

    def test_shared_entry_binds_review_to_tab_and_grants_images_separately(self):
        from annotator_access import AnnotatorAccess, IMAGE_COOKIE, signing_key

        async def view(request):
            return PlainTextResponse(request.scope.get("annotator", "shared"))

        paths = ("/", "/api/tasks", "/api/research", "/api/research/export.xlsx", "/api/images/example")
        reader = Starlette(routes=[Route(path, view) for path in paths], middleware=[Middleware(AnnotatorAccess)])
        db = self.directory / "isolated.sqlite3"
        reader.state.annotator_key = signing_key(db)
        self.app = self.gateway(reader, self.directory / "absent.json", AUTHORITY, shared_until=int(time.time()) + 3600)
        self.assertEqual(self.request("/")[0], 200)
        self.assertEqual(self.request("/", scheme="http")[0], 400)
        self.assertEqual(self.request("/api/annotator", json_body={"username": "医生甲"}, origin="https://foreign.example")[0], 403)
        for name in ("  ", " 历史未署名 "):
            self.assertEqual(self.request("/api/annotator", json_body={"username": name})[0], 422)
        status, headers, body = self.request("/api/annotator", json_body={"username": " 医生甲 "})
        self.assertEqual(status, 200)
        self.assertIn("no-store", headers["cache-control"])
        identity = json.loads(body)
        self.assertEqual(identity["username"], "医生甲")
        first = "Bearer " + identity["token"]
        image_access = SimpleCookie(headers["set-cookie"])[IMAGE_COOKIE]
        self.assertTrue(image_access["secure"] and image_access["httponly"])
        cookie = IMAGE_COOKIE + "=" + image_access.value
        _, _, body = self.request("/api/annotator", json_body={"username": "医生乙"})
        second = "Bearer " + json.loads(body)["token"]
        for path in paths[1:-1]:
            self.assertEqual(self.request(path)[0], 401)
            self.assertEqual(self.request(path, cookie=cookie)[0], 401)
            self.assertEqual(self.request(path, authorization="Bearer " + image_access.value)[0], 401)
            self.assertEqual(self.request(path, authorization=first + "x")[0], 401)
            self.assertEqual(self.request(path, authorization=first)[2].decode(), "医生甲")
            self.assertEqual(self.request(path, authorization=second, cookie=cookie)[2].decode(), "医生乙")
        self.assertEqual(self.request(paths[-1])[0], 401)
        self.assertEqual(self.request(paths[-1], cookie=cookie)[0], 200)
        self.assertEqual(signing_key(db), reader.state.annotator_key)
        with patch("time.time", return_value=self.app.shared_until):
            self.assertEqual(self.request("/")[0], 410)
            self.assertEqual(self.request("/api/annotator", json_body={"username": "医生甲"})[0], 410)
            self.assertEqual(self.request("/api/tasks", authorization=first)[0], 410)
            self.assertEqual(self.request(paths[-1], cookie=cookie)[0], 410)

    def test_shared_readers_on_two_ports_keep_both_image_cookies(self):
        from annotator_access import AnnotatorAccess, signing_key

        async def view(request):
            return PlainTextResponse("ok")

        image = "/api/images/example"
        initialized = []
        cookies = SimpleCookie()
        apps = []
        for port in (10089, 10091):
            reader = Starlette(routes=[Route(image, view)], middleware=[Middleware(AnnotatorAccess)])
            reader.state.annotator_key = signing_key(self.directory / f"{port}.sqlite3")
            if port == 10091:
                reader.state.image_cookie = "bzk_image_access_initial"
                reader.state.initialize_reviews = initialized.append
            self.app = self.gateway(reader, self.accounts, f"reader.example.test:{port}",
                                    shared_until=int(time.time()) + 3600)
            apps.append(self.app)
            if port == 10091:
                self.assertEqual(self.request("/api/annotator", json_body={"username": " "})[0], 422)
                self.assertEqual(self.request("/api/annotator", json_body={"username": "乙"}, origin=ORIGIN)[0], 403)
            status, headers, _ = self.request("/api/annotator", json_body={"username": " 医生甲 "})
            self.assertEqual(status, 200)
            cookies.load(headers["set-cookie"])
        self.assertEqual(initialized, ["医生甲"])
        self.assertEqual(set(cookies), {"bzk_image_access", "bzk_image_access_initial"})
        shared = "; ".join(f"{key}={c.value}" for key, c in cookies.items())
        for app, other in zip(apps, ("bzk_image_access_initial", "bzk_image_access")):
            self.app = app
            self.assertEqual(self.request(image, cookie=shared)[0], 200)
            self.assertEqual(self.request(image, cookie=other + "=" + cookies[other].value)[0], 401)

    def test_legacy_account_binds_reader_pages_and_requests(self):
        from annotator_access import issue_token, signing_key
        from review_app import create_app, init_db

        reader = create_app()
        reader.state.db_path = self.directory / "legacy-reader.sqlite3"
        init_db(reader.state.db_path)
        reader.state.annotator_key = signing_key(reader.state.db_path)
        reader.state.catalog = {"task": {"id": "task", "number": 1, "patient_id": "test", "disease": "DR",
                                         "final_group": "眼底组", "final_patient_id": "test",
                                         "eyes": {"OD": {}}, "research_eyes": {"OD": {"images": []}}}}
        reader.state.disease_vocabulary = {}
        self.app = self.gateway(reader, self.accounts, AUTHORITY)
        cookie = self.cookie_from("/access", {"token": self.issue_link()}, 204)

        for path in ("/", "/research"):
            status, _, page = self.request(path, cookie=cookie)
            self.assertEqual(status, 200)
            self.assertIn(b'data-campus-doctor="testdoctor"', page)
        self.assertEqual(self.request("/api/tasks", cookie=cookie)[0], 200)
        status, _, page = self.request("/api/research", cookie=cookie, expected_account="testdoctor")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(page)["rows"][0]["annotator"], "testdoctor")

        self.assertEqual(self.request("/api/annotator", cookie=cookie, json_body={"username": "testdoctor"})[0], 200)
        self.assertEqual(self.request("/api/annotator", cookie=cookie, json_body={"username": "doctor2"})[0], 403)
        other = issue_token(reader.state.annotator_key, "review", "doctor2")
        for path in ("/api/tasks", "/api/research", "/api/research/export.xlsx"):
            self.assertEqual(self.request(path, cookie=cookie, expected_account="doctor2")[0], 403)
            self.assertEqual(self.request(path, cookie=cookie, authorization="Bearer " + other)[0], 403)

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
