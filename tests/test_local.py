"""ローカル表示の鍵と、名前(Host ヘッダー)の確認のテスト。"""

import http.client
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from history_parser import HistoryStore  # noqa: E402
from local_key import load_or_create_key  # noqa: E402
from server import LOOPBACK, TICKET_SEC, Auth, Broadcaster, LocalSource, QuietServer, make_handler  # noqa: E402

KEY = "k" * 32


class LocalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        bus = Broadcaster()
        self.auth = Auth(None, None, KEY)
        source = LocalSource(HistoryStore(Path(self.tmp.name)), bus, 1.5)
        self.httpd = QuietServer(("127.0.0.1", 0), make_handler(source, bus, self.auth, False, {*LOOPBACK, "viewer.example"}))
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def req(self, path, host=None, cookie=None, method="GET", body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Host": host or f"127.0.0.1:{self.port}"}
        if cookie:
            headers["Cookie"] = f"ccp_session={cookie}"
        c.request(method, path, body=body, headers=headers)
        r = c.getresponse()
        r.read()
        c.close()
        return r

    def test_host_check(self):
        cookie = self.auth.make_cookie()
        for host in ("127.0.0.1:8765", "localhost:1", "[::1]:8765", "LOCALHOST", "viewer.example"):
            self.assertEqual(self.req("/api/state", host, cookie).status, 200, host)
        for host in ("attacker.example:8765", "127.0.0.1.attacker.example", "localhost.attacker.example"):
            self.assertEqual(self.req("/api/state", host, cookie).status, 403, host)
            self.assertEqual(self.req("/login", host, method="POST", body="password=" + KEY).status, 403, host)

    def test_key_is_required(self):
        for path in ("/api/state", "/api/events", "/api/viewers", "/api/session/x/log"):
            self.assertEqual(self.req(path).status, 401, path)
        self.assertEqual(self.req("/").getheader("Location"), "/login")
        self.assertEqual(self.req("/login", method="POST", body="password=wrong").status, 401)
        r = self.req("/login", method="POST", body="password=" + KEY)
        cookie = r.getheader("Set-Cookie").split(";")[0].split("=", 1)[1]
        self.assertEqual(self.req("/api/state", cookie=cookie).status, 200)

    def test_ticket(self):
        ticket = self.auth.make_ticket()
        self.assertIsNone(self.req("/?ticket=" + ticket[:-1] + ("0" if ticket[-1] != "0" else "1")).getheader("Set-Cookie"))
        self.assertIsNone(self.req("/?ticket=%E3%81%82.x").getheader("Set-Cookie"))
        r = self.req("/?ticket=" + ticket)
        self.assertEqual((r.status, r.getheader("Location")), (303, "/"))
        cookie = r.getheader("Set-Cookie").split(";")[0].split("=", 1)[1]
        self.assertEqual(self.req("/api/state", cookie=cookie).status, 200)
        self.assertIsNone(self.req("/?ticket=" + ticket).getheader("Set-Cookie"))  # 2回目は使えない
        self.assertEqual(self.req("/api/state", cookie=ticket).status, 401)  # Cookie としては使えない
        old = self.auth.make_ticket()
        with mock.patch("server.time.time", return_value=time.time() + TICKET_SEC + 1):
            self.assertFalse(self.auth.use_ticket(old))
        self.assertFalse(Auth("password", None).use_ticket(Auth("password", None).make_ticket()))  # パスワード設定時は無効

    def test_key_file(self):
        path = Path(self.tmp.name) / "app" / "local_key"
        key = load_or_create_key(path)
        self.assertGreaterEqual(len(key), 32)
        self.assertEqual(load_or_create_key(path), key)
        if sys.platform != "win32":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
