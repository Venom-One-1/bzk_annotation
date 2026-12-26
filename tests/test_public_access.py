"""The public gateway and reader, in process with synthetic images and disposable databases."""

import asyncio
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from http.cookies import SimpleCookie
from pathlib import Path
from runpy import run_path
from unittest.mock import patch

from openpyxl import load_workbook
from PIL import Image

import review_app
from research_results import default_sources


HOST = "bzk.aimclab.cn"
ISSUED = "2026-12-08T19:09:58+08:00"
EARLY = datetime.fromisoformat(ISSUED).timestamp() + 60
LATER = datetime.fromisoformat("2030-01-01T00:00:00+08:00").timestamp()
IMAGE = "/api/images/CFP"
EXPORT = "/api/research/export.xlsx"
REVIEW = "/api/tasks/sample/review"


def review(choice):
    answer = {"choice": choice, "disease_tags": [], "image_quality": {IMAGE: False, "/api/images/OCT": False}}
    return {"revision": 0, "complete": True, "answers": {"OD": answer}}


class PublicAccess(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        directory = Path(temp.name)
        self.reader = review_app.create_app()
        state = self.reader.state
        state.disease_vocabulary = {}
        state.files = {}
        eye = {}
        for slot, name in (("top", "CFP"), ("bottom", "OCT")):
            path = directory / f"{name}.png"
            Image.new("RGB", (2, 2)).save(path)
            state.files[name] = path, ("example", "OD", name)
            candidate = {"modality": name, "original_url": f"/api/images/{name}", "path": path.name,
                         "capture_date": None, "frame_index": None}
            eye[slot] = {"default_index": 0, "candidates": [candidate]}
        task = {"id": "sample", "number": 1, "patient_id": "example", "disease": "DR",
                "final_group": "眼底组", "final_patient_id": "example", "eyes": {"OD": eye},
                "research_eyes": {"OD": default_sources(eye, eye)}}
        state.catalog = {"sample": task}
        source = directory / "seed.sqlite3"
        review_app.init_db(source)
        review_app.write_review(source, task, review("negative"), "xirong")
        self.env = {"BZK_CAMPUS_AUTHORITY": HOST, "BZK_CAMPUS_SHARED_ISSUED_AT": ISSUED,
                    "BZK_REVIEW_DB": str(directory / "personal.sqlite3"), "BZK_INITIAL_REVIEWS": str(source),
                    "BZK_CAMPUS_ACCOUNTS": str(directory / "unused.json")}
        with patch.dict(os.environ, self.env, clear=True):
            review_app.configure_reviews(state)
        self.app = self.gateway("public")

    def gateway(self, entry):
        env = {**self.env, "BZK_CAMPUS_ENTRY": entry}
        if entry == "public":
            env.pop("BZK_CAMPUS_SHARED_ISSUED_AT")
        with patch.dict(os.environ, env, clear=True), patch.object(review_app, "app", self.reader):
            return run_path(str(review_app.PROJECT / "campus_app.py"))["app"]

    def request(self, path, status=200, *, user="alice", token=None, cookie=None, payload=None,
                host=HOST, scheme="https", origin="https://" + HOST, extra=()):
        headers = [(b"host", host.encode()), *extra]
        if user is not None:
            headers.append((b"x-bzk-user", user.encode()))
        if token:
            headers.append((b"authorization", b"Bearer " + token.encode()))
        if cookie:
            headers.append((b"cookie", cookie.encode()))
        method, body = "GET", b""
        if payload is not None:
            method = "PUT" if path == REVIEW else "POST"
            headers.extend([(b"content-type", b"application/json"), (b"origin", origin.encode())])
            body = json.dumps(payload).encode()
        scope = {"type": "http", "method": method, "scheme": scheme, "path": path, "query_string": b"",
                 "headers": headers, "client": ("127.0.0.1", 12345), "server": (host, 443), "http_version": "1.1"}
        messages = []

        async def receive():
            return {"type": "http.request", "body": body}

        async def send(message):
            messages.append(message)

        asyncio.run(self.app(scope, receive, send))
        start = messages[0]
        self.assertEqual(start["status"], status, path)
        return dict(start["headers"]), b"".join(m.get("body", b"") for m in messages[1:])

    def enter(self, user="alice"):
        headers, body = self.request("/api/annotator", user=user, payload={"username": user})
        result = json.loads(body)
        self.assertEqual(result["username"], user)
        cookies = SimpleCookie(headers[b"set-cookie"].decode())
        image = cookies[self.reader.state.image_cookie]
        self.assertTrue(image["secure"] and image["httponly"])
        self.assertEqual(image["path"], "/api/images/")
        return result["token"], image.key + "=" + image.value

    def test_public_entry_does_not_fall_back_to_the_blank_reader(self):
        for setting in ("BZK_CAMPUS_AUTHORITY", "BZK_INITIAL_REVIEWS", "BZK_REVIEW_DB"):
            with self.subTest(setting=setting), patch.dict(self.env, {setting: ""}):
                with self.assertRaisesRegex(ValueError, setting):
                    self.gateway("public")

    def test_identity_is_required_across_the_site(self):
        for path in ("/", "/research", "/static/annotator.js", "/healthz", "/api/tasks",
                     "/api/research", EXPORT, IMAGE, IMAGE + "/preview"):
            with self.subTest(path=path):
                self.request(path, 403, user=None)
        for user in ("", "  ", "alice,bob", "ali/ce", "ali ce"):
            with self.subTest(user=user):
                self.request("/healthz", 403, user=user)
        self.request("/healthz", 403, extra=[(b"x-bzk-user", b"alice")])
        self.request("/healthz", 400, scheme="http")
        self.request("/healthz", 400, host="other.example")
        _, body = self.request("/healthz")
        self.assertEqual(body.strip(), b"OK")
        for path in ("/", "/research"):
            headers, body = self.request(path)
            self.assertIn(b"no-store", headers[b"cache-control"])
            self.assertIn(b'data-campus-doctor=""', body)

    def test_invalid_entry_creates_no_personal_drafts(self):
        for fields in ({"user": None}, {"user": "bob"}, {"user": "Alice"}, {"origin": "https://other.example"},
                       {"extra": [(b"x-bzk-user", b"bob")]}):
            with self.subTest(fields=fields):
                headers, _ = self.request("/api/annotator", 403, payload={"username": "alice"}, **fields)
                self.assertNotIn(b"set-cookie", headers)
        with closing(sqlite3.connect(self.reader.state.db_path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM reviews").fetchone()[0], 0)

    def test_review_credentials_cannot_cross_identities(self):
        token, cookie = self.enter()
        self.enter("bob")
        for path in ("/api/tasks", "/api/tasks/sample", "/api/research", EXPORT):
            with self.subTest(path=path):
                self.request(path, 401, cookie=cookie)
                self.request(path, 403, user=None, token=token)
                self.request(path, 403, user="bob", token=token)
        self.request(REVIEW, 403, user="bob", token=token, payload=review("positive"))
        for user in ("alice", "bob"):
            own_token, _ = self.enter(user)
            _, body = self.request("/api/tasks/sample", user=user, token=own_token)
            self.assertEqual(json.loads(body)["revision"], 0)

    def test_tokens_and_image_cookies_are_scoped_to_the_entry_even_for_the_same_name(self):
        # Deliberately use the same SQLite key for the campus and public readers.
        public = self.app
        shared = self.gateway("shared")
        with patch("time.time", return_value=EARLY):
            for issuing, receiving in ((shared, public), (public, shared)):
                self.app = issuing
                token, cookie = self.enter()
                self.request("/api/tasks", token=token)
                self.request(IMAGE, cookie=cookie)
                self.app = receiving
                self.request("/api/tasks", 401, token=token)
                self.request(IMAGE, 401, cookie=cookie)

    def test_ambiguous_authorization_is_rejected(self):
        alice, _ = self.enter()
        bob, _ = self.enter("bob")
        for first, second in ((alice, bob), (bob, alice), (alice, alice)):
            duplicate = [(b"authorization", b"Bearer " + first.encode())]
            self.request("/api/tasks", 403, token=second, extra=duplicate)

    def test_images_require_own_identity_and_credentials(self):
        _, cookie = self.enter()
        other, _ = self.enter("bob")
        for path in (IMAGE, IMAGE + "/preview"):
            with self.subTest(path=path):
                self.request(path, 401)
                self.request(path, 403, user=None, cookie=cookie)
                self.request(path, 403, user="bob", cookie=cookie)
                self.request(path, 403, token=other, cookie=cookie)
                self.request(path, 401, token="invalid", cookie=cookie)
                headers, body = self.request(path, cookie=cookie)
                self.assertTrue(headers[b"content-type"].startswith(b"image/") and body)

    def test_return_after_shared_deadline_keeps_personal_results(self):
        with patch("time.time", return_value=EARLY):
            token, old_cookie = self.enter()
            _, body = self.request(REVIEW, token=token, payload=review("positive"))
            self.assertEqual(json.loads(body)["status"], "done")
        with patch("time.time", return_value=LATER):
            self.request("/")
            self.request("/healthz")
            self.request("/api/tasks", 401, token=token)
            self.request(IMAGE, 401, cookie=old_cookie)
            self.request("/api/annotator", 403, user="bob", payload={"username": "alice"})
            for user, expected, result in (("alice", "done", "DR阳性"), ("bob", "draft", "DR阴性")):
                with self.subTest(user=user):
                    token, cookie = self.enter(user)
                    self.request(IMAGE, user=user, cookie=cookie)
                    _, body = self.request("/api/tasks", user=user, token=token)
                    self.assertEqual(json.loads(body)["tasks"][0]["status"], expected)
                    _, body = self.request(EXPORT, user=user, token=token)
                    with closing(load_workbook(io.BytesIO(body))) as book:
                        labels, row = book["逐眼审核结果"].values
                        self.assertEqual(row[labels.index("医生结论")], result)
                        for sheet in book:
                            labels, *rows = sheet.values
                            self.assertEqual({r[labels.index("标注者")] for r in rows}, {user})

    def test_shared_entry_keeps_existing_rules(self):
        self.app = self.gateway("shared")
        with patch("time.time", return_value=EARLY):
            self.request("/", user=None)
            self.request("/api/annotator", user="alice", payload={"username": "bob"})
        with patch("time.time", return_value=LATER):
            self.request("/", 410)
