"""Disposable gateway state and synthetic browser requests, without the reader or a tunnel."""
import io
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from deploy import sg_gateway as gateway


HOST = "reader.example.org"
START = 2_000_000_000


class GatewayTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "gateway.sqlite3"
        self.grants = gateway.Grants(self.path, HOST)
        clock = patch.object(gateway, "time")
        self.now = clock.start().time
        self.addCleanup(clock.stop)
        self.now.return_value = START

    def command(self, *args):
        with redirect_stdout(io.StringIO()) as output:
            gateway.main(["--db", str(self.path), "--host", HOST, *args])
        return output.getvalue().strip()

    def issue(self, user="Alice_1.x-y"):
        link = self.command("issue", user)
        self.assertRegex(link, r"^https://reader\.example\.org/_bzk/activate#[A-Za-z0-9_-]{43}$")
        return urlsplit(link).fragment

    def test_only_digests_persist_and_admin_listing_does_not_reveal_secrets(self):
        code = self.issue()
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(code.encode(), self.path.read_bytes())
        self.assertIn("1\tAlice_1.x-y\tpending\t", self.command("list"))
        self.assertIsNone(self.grants.check(code))
        device = self.grants.redeem(code)
        self.assertNotEqual(code, device)
        self.assertIsNone(self.grants.redeem(device))
        listing = self.command("list")
        self.assertIn("1\tAlice_1.x-y\tactive\t", listing)
        for secret in code, device:
            self.assertNotIn(secret.encode(), self.path.read_bytes())
            self.assertNotIn(secret, listing)
        self.assertEqual(gateway.Grants(self.path, HOST).check(device), ("Alice_1.x-y", False))

    def test_only_one_concurrent_exchange_can_succeed(self):
        code = self.issue()
        barrier = threading.Barrier(8)

        def exchange(_):
            barrier.wait(timeout=5)
            return self.grants.redeem(code)

        with ThreadPoolExecutor(max_workers=8) as pool:
            devices = list(filter(None, pool.map(exchange, range(8))))
        self.assertEqual(len(devices), 1)
        self.assertTrue(self.grants.check(devices[0]))

    def test_link_deadline_and_device_lifetime_are_independent(self):
        first, second = self.issue(), self.issue()
        self.now.return_value = START + 86400 - 1
        device = self.grants.redeem(first)
        self.now.return_value += 1
        self.assertIsNone(self.grants.redeem(second))
        self.assertIn("\texpired\t", self.command("list"))
        self.now.return_value += 5 * 365 * 86400
        self.assertEqual(self.grants.check(device), ("Alice_1.x-y", True))

    def test_revoke_single_device_or_user_including_unspent_links(self):
        a, b, c = [self.grants.redeem(self.issue(user)) for user in ("Alice", "Alice", "alice")]
        pending = self.issue("Alice")
        self.assertEqual(self.command("revoke", "--id", "1"), "1")
        self.assertIsNone(self.grants.check(a))
        self.assertEqual(self.grants.check(b), ("Alice", False))
        self.assertEqual(self.command("revoke", "--user", "Alice"), "2")
        self.assertIsNone(self.grants.check(b))
        self.assertIsNone(self.grants.redeem(pending))
        self.assertEqual(self.command("list").count("\trevoked\t"), 3)
        self.assertEqual(self.grants.check(c), ("alice", False))

    def test_host_scoping_and_input_validation(self):
        code = self.issue()
        other = gateway.Grants(self.path, "[2001:db8::1]:8443")
        self.assertIsNone(other.redeem(code))
        device = self.grants.redeem(code)
        self.assertIsNone(other.check(device))
        self.assertEqual(other.revoke(user="Alice_1.x-y"), 0)
        self.assertEqual(list(other.records()), [])
        self.assertEqual(gateway.authority("192.0.2.1"), "192.0.2.1")
        for bad in ["", "site:443", "https://site", "site?foo", "a@b", "a\n", "a..b", "site:65536"]:
            with self.subTest(host=bad), self.assertRaises(ValueError):
                gateway.authority(bad)
        for user in ["", "A B", "a\nb", "a/b", "a" * 65, "中文"]:
            with self.subTest(user=user), self.assertRaises(ValueError):
                self.grants.issue(user)
        self.path.chmod(0o644)
        with self.assertRaises(ValueError):
            gateway.Grants(self.path, HOST)
        self.path.chmod(0o600)
        self.path.parent.chmod(0o755)
        with self.assertRaises(ValueError):
            gateway.Grants(self.path, HOST)

    def start_server(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), gateway.Handler)
        self.addCleanup(server.server_close)
        server.grants = {HOST: self.grants, "[2001:db8::1]": gateway.Grants(self.path, "[2001:db8::1]")}
        self.address = server.server_address
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def request(self, path, status, *, body=None, extra=(), **headers):
        fields = {"Host": HOST, "X-Forwarded-Proto": "https"}
        if body is not None:
            fields.update({"Origin": "https://" + HOST, "Content-Type": "application/octet-stream",
                           "Content-Length": str(len(body))})
        fields.update(headers)
        with closing(HTTPConnection(*self.address, timeout=5)) as client:
            client.putrequest("GET" if body is None else "POST", path, skip_host=True)
            for name, value in (*fields.items(), *extra):
                if value is not None:
                    client.putheader(name, value)
            client.endheaders(None if body is None else body.encode())
            with client.getresponse() as response:
                self.assertEqual(response.status, status)
                self.assertIn("no-store", response.headers["Cache-Control"])
                if status != 204:
                    self.assertNotIn("Set-Cookie", response.headers)
                    self.assertNotIn("X-BZK-User", response.headers)
                return response.headers, response.read()

    def test_ipv6_grant_and_device_are_origin_specific(self):
        self.start_server()
        host = "[2001:db8::1]"
        grant = gateway.Grants(self.path, host)
        token = urlsplit(grant.issue("Alice")).fragment
        self.request(gateway.ACTIVATE, 403, body=token)
        self.request(gateway.ACTIVATE, 403, body=token, Host=host)
        headers, _ = self.request(gateway.ACTIVATE, 204, body=token, Host=host, Origin="https://" + host)
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.request("/check", 403, Cookie=cookie)
        self.request("/check", 204, Cookie=cookie, Host=host)

    def test_activation_is_explicit_and_accepts_only_same_origin_post(self):
        self.start_server()
        code = self.issue()
        with redirect_stderr(io.StringIO()) as errors:
            headers, page = self.request(gateway.ACTIVATE, 200)
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
            self.assertEqual(headers["Referrer-Policy"], "no-referrer")
            self.assertLess(page.index(b"history.replaceState"), page.index(b"button.onclick"))
            self.assertNotIn(code.encode(), page)
            self.request(gateway.ACTIVATE + "?code=" + code, 404)
            for invalid in [{"Host": "wrong.example"}, {"X-Forwarded-Proto": "http"},
                            {"Origin": None}, {"Origin": "https://other.example"}]:
                self.request(gateway.ACTIVATE, 403, body=code, **invalid)
            self.request(gateway.ACTIVATE, 403, body=code, extra=[("Origin", "https://" + HOST)])
            self.request(gateway.ACTIVATE, 400, body=code, **{"Content-Type": "text/plain"})
            self.request(gateway.ACTIVATE, 400, body=code + "1")
            self.request(gateway.ACTIVATE, 400, body=code, extra=[("Content-Length", "43")])
            self.request(gateway.ACTIVATE, 403, body="!" * 43)
            self.request(gateway.ACTIVATE, 204, body=code)
            self.request(gateway.ACTIVATE, 403, body=code)
        self.assertNotIn(code, errors.getvalue())

    def test_nginx_checks_only_the_device_and_refreshes_its_cookie_after_eight_hours(self):
        self.start_server()
        headers, _ = self.request(gateway.ACTIVATE, 204, body=self.issue("Alice"))
        raw = headers["Set-Cookie"]
        device = SimpleCookie(raw)["__Host-bzk_sg"]
        self.assertTrue(device["secure"] and device["httponly"])
        self.assertEqual((device["domain"], device["path"], device["samesite"]), ("", "/", "Lax"))
        self.assertEqual(device["max-age"], str(400 * 86400))
        cookie = device.key + "=" + device.value
        forged = {"Authorization": "Bearer app-token", "X-BZK-User": "Bob"}
        self.request("/check", 403, **forged)
        self.request("/check", 403, Cookie=cookie + "; " + cookie)
        self.request("/check", 403, Cookie=cookie, extra=[("Cookie", cookie)])
        self.request("/check", 403, Cookie=cookie, extra=[("Host", HOST)])
        self.request("/check", 403, Cookie=cookie, **{"X-Forwarded-Proto": None})
        self.now.return_value += 8 * 3600 - 1
        headers, body = self.request("/check", 204, Cookie="bzk_image_access_initial=app; " + cookie, **forged)
        self.assertEqual(headers.get_all("X-BZK-User"), ["Alice"])
        self.assertNotIn("Set-Cookie", headers)
        self.assertNotIn("Authorization", headers)
        self.assertEqual(body, b"")
        self.now.return_value += 1
        headers, _ = self.request("/check", 204, Cookie=cookie)
        self.assertEqual(headers["Set-Cookie"], raw)
        self.assertNotIn("Set-Cookie", self.request("/check", 204, Cookie=cookie)[0])
        self.command("revoke", "--user", "Alice")
        self.request("/check", 403, Cookie=cookie, **forged)

    def test_missing_database_fails_closed_without_recreating(self):
        self.start_server()
        code = self.issue()
        cookie = gateway.COOKIE + "=" + self.grants.redeem(self.issue("Bob"))
        self.path.rename(self.path.with_suffix(".offline"))
        self.request("/check", 503, Cookie=cookie)
        self.request(gateway.ACTIVATE, 503, body=code)
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
